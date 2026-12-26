"""
PoE2 1.0 Master at Arms Sword — 10-Stage Progression Builder (Official zh-TW),
PoB2 XML Exporter & Hard Legality Gate wired to `sebbuild_poe2.core`.
"""

from __future__ import annotations

import dataclasses
import itertools
import json
import math
import os
import pathlib
import re
import sys
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping, Sequence

from sebbuild_poe2.core import campaign_choices as CC
from sebbuild_poe2.core import export_helpers as exp3
from sebbuild_poe2.core import gem_meta as GM
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as M
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import progression as PR
from sebbuild_poe2.core import stage_export as SE
from sebbuild_poe2.core import tree_audit as TA
from sebbuild_poe2.core import tree_opt_helpers as TOH
from sebbuild_poe2.core import tree_parser as TP
from sebbuild_poe2.core import validators as VAL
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
BLOOD_MAGIC_NODE = "51749"

# Consistent PoE2 in-game guide color palette (matches PoE2 Weapon Set UI colors):
# Red = Weapon Set I, Green = Weapon Set II, Gold = Quest/Spirit/Anoint/Setup,
# Light Blue = Shared (【兩套】), Orange = Important warning.
_CLR_WS1 = "<rgb(255, 105, 105)>"
_CLR_WS2 = "<rgb(105, 220, 135)>"
_CLR_GOLD = "<rgb(255, 220, 110)>"
_CLR_SHARED = "<rgb(170, 205, 235)>"
_CLR_WARN = "<orange>"


def _strip_poe2_markup(text: str) -> str:
    """Strip PoE2 `<tag>{...}` color markup, returning visible plain text."""
    return re.sub(r"<[^>]+>", "", text).replace("{", "").replace("}", "")


def _visual_cols(line: str) -> int:
    """Count display width in Latin columns (CJK/full-width/ambiguous arrows = 2, ASCII = 1)."""
    plain = _strip_poe2_markup(line)
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F", "A") else 1 for ch in plain)


def _wrapped_visual_lines(text: str, width: int = 50) -> int:
    """Count total visual lines after wrapping each explicit line at `width` Latin columns."""
    total = 0
    for ln in text.splitlines():
        cols = _visual_cols(ln)
        total += 1 if cols == 0 else math.ceil(cols / width)
    return total


ASC_STAGES: dict[int, list[str]] = {
    0: [],
    2: ["62386", "34463", "50042", "8478", "49122"],
    4: ["62386", "34463", "50042", "8478", "49122", "45394", "30726"],
    6: ["62386", "34463", "50042", "8478", "49122", "45394", "30726", "1276", "57008"],
    8: [
        "62386",
        "34463",
        "50042",
        "8478",
        "49122",
        "45394",
        "30726",
        "1276",
        "57008",
        "27144",
        "34566",
        "49874",
    ],
}

# ---------------------------------------------------------------------------
# Centralized Gem Metadata & Requirement Delegates (`core.gem_meta`)
# ---------------------------------------------------------------------------

_CORE_GEM_META = GM.load_all_gem_meta()
GEM_META: dict[str, str] = {name: gm.metadata_id for name, gm in _CORE_GEM_META.items()}
GEM_INFO: dict[str, dict] = {
    name: {
        "id": gm.metadata_id,
        "tier": gm.tier,
        "rlv": gm.req_level,
        "req_s": gm.support_req_str,
        "req_d": gm.support_req_dex,
        "req_i": gm.support_req_int,
        "add_res": gm.additional_reservation_spirit,
        "cats": list(gm.categories),
    }
    for name, gm in _CORE_GEM_META.items()
}


def _stage_level_caps(snum: int) -> dict[str, int]:
    caps: dict[str, int] = {
        "Sniper's Mark": {2: 7, 3: 7, 4: 8, 5: 8, 6: 8}.get(snum, 12),
        "Blade Conduit": 9,
        "Charge Regulation": 14,
    }
    if snum <= 6:
        caps["Combat Frenzy"] = 8
        caps["Wind Dancer"] = {1: 4, 2: 6, 3: 8, 4: 9, 5: 10, 6: 10}.get(snum, 10)
        caps["Jagged Edge"] = {1: 4, 2: 5, 3: 6, 4: 7, 5: 8, 6: 8}.get(snum, 8)
    if snum == 2:
        caps["Infernal Cry"] = 7
    if snum == 9:
        # Late (25 Div whole-build target): Uncut Skill Gem Lv20 (2.26 Div) reserved for Worldcutter;
        # keep Cyclone, utility, and spirit gems at Lv19 (0.07-0.10 Div each) matching engine.py 1-to-1!
        for _sk_l19 in (
            "Cyclone",
            "Rending Dash",
            "Infernal Cry",
            "Sandblast",
            "Bloodied Blade",
            "Sand Scour",
            "Herald of Blood",
            "Herald of Ash",
            "Herald of Ice",
            "Herald of Thunder",
            "War Banner",
            "Dread Banner",
            "Defiance Banner",
            "Wind Dancer",
            "Attrition",
            "Blood Rage",
            "Jagged Edge",
            "Charge Regulation",
            "Blink",
            "Echoing Strikes",
            "Shock and Awe",
            "Slicing Winds",
            "Eviscerate",
            "Ancestral Cry",
            "Blasphemy",
            "Cast on Critical",
            "Comet",
            "Berserk",
            "Summon Squire",
            "Liberator's Chariot",
            "Honourbound Blade",
            "Seething Metal",
            "Rain of Steel",
            "Blade Plunge",
            "Gladiator's Prowess",
            "Engage",
            "Vulnerability",
            "Elemental Weakness",
        ):
            caps[_sk_l19] = 19
    if snum == 10:
        caps["Worldcutter"] = 21
        caps["Cyclone"] = 21
    return caps


_ITEM_GRANTED_ZERO_Q_SKILLS: frozenset[str] = frozenset(
    {
        "Infernal Step",
        "Fangs of Agnar",
        "Herald of the Royal Queen",
        "Flamewalker",
        "Lightning Bolt",
        "Valako's Charge",
        "Honourbound Blade",
        "Liberator's Chariot",
        "Summon Squire",
    }
)


def _granted_no_res_skill_levels(items_or_gear: Sequence | None) -> dict[str, int]:
    """Return `{skill_name: granted_level}` for item-granted skills (0-Spirit / fixed granted level, 0% quality).

    Covers `Portent Amulet` (0-Sp Blink), `Lament Amulet` (0-Sp Herald of Blood), `Absent Amulet`
    (0-Sp Cast on Critical), `Oro's Sacrifice` (Lv13 Infernal Step), `Atziri's Acuity` (Lv9 Herald of the
    Royal Queen), and `Birth of Fury` (Lv15 Flamewalker).
    """
    out: dict[str, int] = {}
    if not items_or_gear:
        return out
    for it in items_or_gear:
        if isinstance(it, dict):
            base = str(it.get("base") or "")
            name = str(it.get("name") or "")
            lines = list(it.get("lines") or ())
            bdef = v2items.BASES.get(base)
            if bdef and bdef.implicit_lines:
                lines = list(bdef.implicit_lines) + lines
        else:
            base = str(getattr(it, "base_name", "") or "")
            name = str(getattr(it, "name", "") or "")
            lines = list(getattr(it, "lines", ()) or ())
            bdef = v2items.BASES.get(base)
            if bdef and bdef.implicit_lines:
                lines = list(bdef.implicit_lines) + lines
        if base == "Portent Amulet":
            out.setdefault("Blink", 11)
        elif base == "Lament Amulet":
            out.setdefault("Herald of Blood", 11)
        elif base == "Absent Amulet":
            out.setdefault("Cast on Critical", 14)
        if name == "Oro's Sacrifice":
            out["Infernal Step"] = 13
        elif name == "Agnar":
            out.setdefault("Fangs of Agnar", 15)
        elif name == "Atziri's Acuity":
            out["Herald of the Royal Queen"] = 9
        elif name == "Birth of Fury":
            out["Flamewalker"] = 15
        for ln in lines:
            m = re.match(r"^Grants Skill: Level (\d+) (.+)$", str(ln).strip())
            if m:
                sk_g = m.group(2).strip()
                if sk_g in (
                    "Blink",
                    "Herald of Blood",
                    "Cast on Critical",
                    "Infernal Step",
                    "Fangs of Agnar",
                    "Herald of the Royal Queen",
                    "Flamewalker",
                ):
                    out[sk_g] = int(m.group(1))
    return out


def _stage_gem_quality(snum: int, sk_name: str, *, item_granted_skills: Iterable[str] = ()) -> int:
    """Single-source-of-truth exported gem quality (shared by PoB2 XML export and economy ledger)."""
    if snum < 7:
        return 0
    if sk_name in _ITEM_GRANTED_ZERO_Q_SKILLS or sk_name in set(item_granted_skills):
        return 0  # Item-granted skills (e.g. Oro's Sacrifice Lv13 Infernal Step, Portent/Lament/Absent Amulet) have 0Q
    if sk_name == "Blade Conduit":
        return 0  # Lv9 Blade Conduit utility: 4.29s CD w/ CDR II (< WC cycle); 0Q saves Gemcutter's Prisms
    return 20


def calc_global_support_reqs(sbar: list[tuple[str, list[str], str]]) -> tuple[int, int, int]:
    """Delegate directly to `core.gem_meta.calc_global_support_reqs`."""
    return GM.calc_global_support_reqs(sbar, meta=_CORE_GEM_META)


_EZOMYTE_CURSE_SKILLS: frozenset[str] = frozenset({"Vulnerability", "Elemental Weakness"})


def calc_per_skill_support_reqs(
    sbar: list[tuple[str, list[str], str]],
    char_lv: int,
    snum: int,
    *,
    item_granted_skills: Iterable[str] = (),
) -> tuple[int, int, int]:
    """Delegate directly to `core.gem_meta.calc_per_skill_support_reqs`."""
    # Ezomyte_Standard.txt:46: "Socketed Curse Skills ignore Attribute Requirements."
    # Item-granted skills (Portent/Lament/Absent Amulet, Oro's Sacrifice) have no separate active gem attr reqs,
    # while any active spell socketed inside an item-granted Meta skill (e.g. Comet inside Cast on Critical) STILL counts!
    skip_sk = _EZOMYTE_CURSE_SKILLS | set(item_granted_skills)
    eff_bar: list[tuple[str, list[str], str]] = []
    for sk, sups, note in sbar:
        if sk not in skip_sk:
            eff_bar.append((sk, sups, note))
        elif sk == "Cast on Critical" and "Comet" in sups:
            eff_bar.append(("Comet", [s for s in sups if s != "Comet"], note))
    caps = dict(_stage_level_caps(snum))
    # Reserve lowest legal Blink/Blasphemy levels (Lv8 = 48 Int, Blink.txt:13 / Blasphemy.txt), matching engine.py,
    # so travel planning isn't forced to 157 Int (max_legal_gem_lv still scales them to actual Int).
    caps["Blink"] = min(int(caps.get("Blink", 8)), 8)
    caps["Blasphemy"] = min(int(caps.get("Blasphemy", 8)), 8)
    caps["Comet"] = min(int(caps.get("Comet", 11)), 11)
    return GM.calc_per_skill_support_reqs(eff_bar, char_lv, level_caps=caps, meta=_CORE_GEM_META)


def max_legal_gem_lv(
    gem_name: str,
    char_lv: int,
    tot_s: int,
    tot_d: int,
    tot_i: int,
    allow_corrupt_21: bool = False,
    cap_override: int | None = None,
) -> int:
    """Delegate directly to `core.gem_meta.max_legal_gem_lv`."""
    corrupt_ok = allow_corrupt_21 and gem_name in ("Worldcutter", "Cyclone")
    if gem_name in _EZOMYTE_CURSE_SKILLS:
        tot_s = tot_d = tot_i = 9999
    lv = GM.max_legal_gem_lv(
        gem_name,
        char_lv,
        tot_s,
        tot_d,
        tot_i,
        cap_override=cap_override,
        allow_corrupt_21=corrupt_ok,
        meta=_CORE_GEM_META,
    )
    if gem_name == "Defiance Banner":
        while lv > 8 and v4.DEFIANCE_BANNER_ATTR_REQS.get(min(20, lv), 86) > min(tot_s, tot_d):
            lv -= 1
    return lv


# ---------------------------------------------------------------------------
# Centralized Connectivity, Campaign Growth & Travel Planning (`core.progression`)
# ---------------------------------------------------------------------------


def verify_connected(nodes: list[str], tg: TreeGraph, root: str = DUELIST_ROOT) -> None:
    """Delegate strict connectivity verification to `core.progression.verify_connected`."""
    PR.verify_connected(nodes, root, tg.adj, strict=True)


def build_campaign_jewels(stage_num: int, alloc_nodes: Sequence[str]) -> tuple[je.Jewel, ...]:
    """Build legal 1-desired-mod campaign standard jewels for Act 2–6 sockets (strictly 0 in Act 1).

    Every returned jewel is a `StandardRareJewel` with exactly 1 PoE2DB-verified mod within `"early"` roll caps
    and passes `core.validators.validate_campaign_jewel_socket_legality`.
    """
    alloc_list = [str(n) for n in alloc_nodes]
    if stage_num < VAL.CAMPAIGN_JEWEL_MIN_ACT:
        errs = VAL.validate_campaign_jewel_socket_legality(stage_num, alloc_list, (), nodes_by_id=RAW_NODES)
        assert not errs, f"Act {stage_num} campaign jewel socket violation: {errs}"
        return ()

    alloc_sockets = sorted(
        (nid for nid in set(alloc_list) if RAW_NODES.get(nid, {}).get("isJewelSocket")),
        key=int,
    )
    if not alloc_sockets:
        return ()

    pool = je.load_standard_rare_jewel_pool()
    spec = pool["Ruby"][je.canonical_rare_jewel_stat_key("inc_sword")]
    roll_val = TOH.realistic_roll_value(spec.min_val, spec.max_val, "early", step=1.0)
    rq = v4.compute_rare_mod_roll_quality("Ruby", "inc_sword", roll_val)
    jewels = tuple(
        je.StandardRareJewel(
            "Ruby",
            sid,
            (je.RareJewelMod("inc_sword", roll_val, spec.affix_type, rq),),
        )
        for sid in alloc_sockets
    )
    errs = VAL.validate_campaign_jewel_socket_legality(stage_num, alloc_list, jewels, nodes_by_id=RAW_NODES)
    assert not errs, f"Act {stage_num} campaign jewel validation failed: {errs}"
    return jewels


def _campaign_1mod_jewel_score(stage_lbl: str) -> float:
    """Exact `core.tree_audit` boss+clear score of our legal 1-desired-mod campaign Ruby (`inc_sword`)."""
    prof = dataclasses.replace(TP.MAA_2H_SWORD_PROFILE, uses_blood_magic=False)
    pool = je.load_standard_rare_jewel_pool()
    spec = pool["Ruby"][je.canonical_rare_jewel_stat_key("inc_sword")]
    roll_val = round(TOH.realistic_roll_value(spec.min_val, spec.max_val, "early", step=1.0))
    pnode = TP._parse_single_node_cached(
        "maa_camp_1mod_jewel",
        "small",
        "Campaign 1-Mod Ruby",
        (f"{roll_val}% increased Damage with Swords",),
        prof,
    )
    bd = TA.score_node_boss_clear(pnode, prof)
    w_clear = 1.1 if stage_lbl in ("Act 1", "Act 2", "Act 3") else 0.7
    return bd.boss_score + w_clear * bd.clear_score + 0.5 * bd.defence_score + 0.8 * bd.utility_score - bd.penalty_score


def grow_campaign_inside_early(
    early_nodes: list[str],
    tg: TreeGraph,
    ws1_nodes: list[str] | None = None,
    ws2_nodes: list[str] | None = None,
) -> dict[int, list[str]]:
    """Grow strictly monotonic 0-respec Act 1..6 trees inside `early_nodes` with cluster-aware lookahead.

    Act 1 strictly forbids allocating any jewel socket (`0` sockets, `0` jewels). Acts 2–6 allow jewel sockets
    whenever a realistic 1-desired-mod standard jewel beats competing passives on the 0-respec campaign tree,
    and every Act 1–6 completes whole notable/socket clusters instead of stranding travel stubs in Act 6.
    """
    early_set = set(early_nodes)
    jewel_sockets = {nid for nid in early_set if RAW_NODES.get(nid, {}).get("isJewelSocket")}
    jewel_score_early = _campaign_1mod_jewel_score("Act 2")
    jewel_score_late = _campaign_1mod_jewel_score("Act 4")

    # Build shortest-path parent map inside `early_set` rooted at DUELIST_ROOT
    parent: dict[str, str | None] = {DUELIST_ROOT: None}
    q = [DUELIST_ROOT]
    for u in q:
        for nb in sorted(tg.adj.get(u, ()), key=int):
            if nb in early_set and nb not in parent:
                parent[nb] = u
                q.append(nb)

    def _path_to_root(nid: str) -> list[str]:
        path: list[str] = []
        cur: str | None = nid
        while cur is not None and cur != DUELIST_ROOT:
            path.append(cur)
            cur = parent.get(cur)
        path.reverse()
        return path

    def _node_val(nid: str, stage_lbl: str) -> float:
        nd = RAW_NODES.get(nid, {})
        if nd.get("isJewelSocket"):
            if stage_lbl == "Act 1":
                return -1e6
            return jewel_score_early if stage_lbl in ("Act 2", "Act 3") else jewel_score_late
        bd = v4r._score_maa_passive_node_breakdown(nid, has_blood_magic=False)
        w_clear = 1.1 if stage_lbl in ("Act 1", "Act 2", "Act 3") else 0.7
        return (
            bd.boss_score
            + w_clear * bd.clear_score
            + 0.5 * bd.defence_score
            + 0.8 * bd.utility_score
            - bd.penalty_score
        )

    # Backward branch-aware peeling: Early (97-99p) -> Act 6 (89p) -> Act 5 (80p) -> Act 4 (70p)
    # -> Act 3 (56p) -> Act 2 (36p) -> Act 1 (19p), strictly preserving 0 respec AND 0 Attribute stubs at every Act!
    def _is_attr(nid: str) -> bool:
        return v4r._is_attr_node(nid, RAW_NODES)

    early_rep = v4r.audit_attribute_node_hygiene(early_set, tg.adj, RAW_NODES, root=DUELIST_ROOT)
    assert early_rep.is_clean, f"Early tree failed strict attribute hygiene before campaign peeling: {early_rep}"
    early_ws2_set = {str(n) for n in (ws2_nodes or ())}
    early_shared_set = early_set - early_ws2_set

    def _campaign_hygiene_ok(node_set: set[str]) -> bool:
        """Campaign stage hygiene: 0 redundant/cycle attrs; pre-pathing attrs allowed iff they continue in Early's shared tree."""
        rep = v4r.audit_attribute_node_hygiene(node_set, tg.adj, RAW_NODES, root=DUELIST_ROOT)
        if rep.redundant_attrs:
            return False
        return (set(rep.dead_end_attrs) | set(rep.zero_notable_sub_attrs)).issubset(early_shared_set)

    # Step 1: Grow compact, 0-socket Act 1 (19 pts) directly inside `early_set`
    # (preferring 0-Attribute-stub states, falling back to valid pre-pathing into `early_shared_set`).
    def _build_act1_19() -> set[str]:
        targets = [
            n
            for n in sorted(early_set - jewel_sockets, key=int)
            if RAW_NODES.get(n, {}).get("isNotable") or RAW_NODES.get(n, {}).get("isKeystone")
        ]
        layers: dict[int, dict[frozenset[str], float]] = {0: {frozenset(): 0.0}}
        for k in range(19):
            states = layers.get(k)
            if not states:
                continue
            rem = 19 - k
            for st_fs, st_sc in sorted(states.items(), key=lambda kv: -kv[1])[:24]:
                for t in targets:
                    if t in st_fs:
                        continue
                    sp = [n for n in _path_to_root(t) if n not in st_fs]
                    if not sp or len(sp) > rem or (set(sp) & jewel_sockets):
                        continue
                    nxt = st_fs | frozenset(sp)
                    nsc = st_sc + sum(_node_val(x, "Act 1") for x in sp)
                    d_n = layers.setdefault(len(nxt), {})
                    if nsc > d_n.get(nxt, -1e18):
                        d_n[nxt] = nsc
                for u in st_fs | {DUELIST_ROOT}:
                    for nb in tg.adj.get(u, ()):
                        if nb in early_set and nb not in st_fs and nb not in jewel_sockets and not _is_attr(nb):
                            if RAW_NODES.get(nb, {}).get("isNotable") or RAW_NODES.get(nb, {}).get("isKeystone"):
                                continue
                            nxt = st_fs | {nb}
                            nsc = st_sc + _node_val(nb, "Act 1") - 0.15
                            d_n = layers.setdefault(k + 1, {})
                            if nsc > d_n.get(nxt, -1e18):
                                d_n[nxt] = nsc
        finals = layers.get(19) or {}
        for cand_fs, _ in sorted(finals.items(), key=lambda kv: -kv[1]):
            if v4r.audit_attribute_node_hygiene(cand_fs, tg.adj, RAW_NODES, root=DUELIST_ROOT).is_clean:
                return set(cand_fs)
        # Fallback when `early_set` has no strictly 0-stub 19-pt subset: expand best state with valid
        # connected pre-pathing steps inside `early_shared_set` (0 sockets, 0 redundant attrs).
        seed_fs: set[str] = set()
        for k in range(18, -1, -1):
            st_k = layers.get(k)
            if st_k:
                for cand_fs, _ in sorted(st_k.items(), key=lambda kv: -kv[1]):
                    if _campaign_hygiene_ok(set(cand_fs)):
                        seed_fs = set(cand_fs)
                        break
                if seed_fs:
                    break
        while len(seed_fs) < 19:
            cands = []
            for u in seed_fs | {DUELIST_ROOT}:
                for nb in tg.adj.get(u, ()):
                    if nb in early_shared_set and nb not in seed_fs and nb not in jewel_sockets:
                        nxt = seed_fs | {nb}
                        if _campaign_hygiene_ok(nxt):
                            pen = -5.0 if _is_attr(nb) else 0.0
                            cands.append((_node_val(nb, "Act 1") + pen, -int(nb), nb))
            if not cands:
                break
            cands.sort(reverse=True)
            seed_fs.add(cands[0][2])
        if len(seed_fs) == 19 and _campaign_hygiene_ok(seed_fs):
            return seed_fs
        raise AssertionError("Act 1: could not build 19-pt 0-socket 0-stub tree inside early_set!")

    act1_set = _build_act1_19()

    def _peel_to_budget(
        cur_set: set[str],
        target_budget: int,
        stage_lbl: str,
        act_idx: int,
        *,
        protected: set[str],
    ) -> set[str]:
        """Shrink `cur_set` to exact `target_budget` preserving `protected`, preferring 0-stub states and allowing valid pre-pathing into `early_set`."""
        s = set(cur_set)
        assert protected.issubset(s), f"{stage_lbl}: protected Act 1 nodes missing from cur_set!"

        dist_r: dict[str, int] = {DUELIST_ROOT: 0}
        qd = [DUELIST_ROOT]
        for u in qd:
            for nb in tg.adj.get(u, ()):
                if nb in s and nb not in dist_r:
                    dist_r[nb] = dist_r[u] + 1
                    qd.append(nb)

        overshoot_used = 0
        while len(s) > target_budget:
            rem = len(s) - target_budget
            s_root = s | {DUELIST_ROOT}
            cands: list[tuple[float, list[str]]] = []
            overshoot_cands: list[tuple[float, list[str]]] = []

            for u in sorted(s - protected, key=int):
                if sum(1 for nb in tg.adj.get(u, ()) if nb in s_root) != 1:
                    continue
                nxt = s - {u}
                rep_nxt = v4r.audit_attribute_node_hygiene(nxt, tg.adj, RAW_NODES, root=DUELIST_ROOT)
                if _is_attr(u):
                    # Always peel temporary pre-pathing Attribute leaf first when stepping back a stage!
                    if not rep_nxt.redundant_attrs:
                        cands.append((-1e4 - 0.1 * dist_r.get(u, 0), [u]))
                    continue
                if rep_nxt.is_clean or _campaign_hygiene_ok(nxt):
                    val = _node_val(u, stage_lbl)
                    if not (RAW_NODES.get(u, {}).get("isNotable") or RAW_NODES.get(u, {}).get("isJewelSocket")):
                        val -= 1.0
                    # Strongly prefer strict 0-stub states over creating a pre-pathing Attribute stub.
                    stub_pen = 0.0 if rep_nxt.is_clean else 50.0
                    cands.append((val - 0.08 * dist_r.get(u, 0) + stub_pen, [u]))

            for u in sorted(s - protected, key=int):
                rem_g = s_root - {u}
                vis = {DUELIST_ROOT}
                q = [DUELIST_ROOT]
                for x in q:
                    for nb in tg.adj.get(x, ()):
                        if nb in rem_g and nb not in vis:
                            vis.add(nb)
                            q.append(nb)
                sub = (rem_g - vis) | {u}
                if len(sub) < 2 or len(sub) >= len(s) or (sub & protected):
                    continue
                nxt = s - sub
                rep_nxt = v4r.audit_attribute_node_hygiene(nxt, tg.adj, RAW_NODES, root=DUELIST_ROOT)
                if not (rep_nxt.is_clean or _campaign_hygiene_ok(nxt)):
                    continue
                val_avg = sum(_node_val(x, stage_lbl) for x in sub) / len(sub)
                avg_d = sum(dist_r.get(x, 0) for x in sub) / len(sub)
                # Always peel distant outer-ring wheels first when shrinking backwards so Acts 1-3 take close Duelist
                # clusters & Act 2 jewel socket naturally before expanding outward in Acts 4-6!
                stub_pen = 0.0 if rep_nxt.is_clean else 50.0
                sc = val_avg - 0.55 * avg_d + stub_pen
                if len(sub) <= rem:
                    cands.append((sc, sorted(sub, key=int)))
                else:
                    overshoot_cands.append((sc, sorted(sub, key=int)))

            if cands:
                cands.sort(key=lambda x: (x[0], -len(x[1]), x[1]))
                s -= set(cands[0][1])
                continue

            assert overshoot_cands and overshoot_used < 6, (
                f"{stage_lbl}: no clean removable sub-branch found at len={len(s)} -> target={target_budget}"
            )
            overshoot_used += 1
            overshoot_cands.sort(key=lambda x: (len(x[1]), x[0], x[1]))
            peeled_sub = set(overshoot_cands[0][1])
            s -= peeled_sub
            allowed_pool = cur_set - peeled_sub
            while len(s) < target_budget:
                need = target_budget - len(s)
                best_add: list[str] | None = None
                best_add_sc = -1e18
                for t in sorted(allowed_pool - s, key=int):
                    if RAW_NODES.get(t, {}).get("isNotable") or RAW_NODES.get(t, {}).get("isJewelSocket"):
                        step_p = [n for n in _path_to_root(t) if n not in s]
                        if (
                            step_p
                            and len(step_p) <= need
                            and set(step_p).issubset(allowed_pool)
                            and v4r.audit_attribute_node_hygiene(
                                s | set(step_p), tg.adj, RAW_NODES, root=DUELIST_ROOT
                            ).is_clean
                        ):
                            sc_a = sum(_node_val(x, stage_lbl) for x in step_p) / len(step_p)
                            if sc_a > best_add_sc:
                                best_add_sc = sc_a
                                best_add = step_p
                if best_add is not None:
                    s.update(best_add)
                    continue
                fr = [
                    nb
                    for u in (s | {DUELIST_ROOT})
                    for nb in tg.adj.get(u, ())
                    if nb in allowed_pool and nb not in s and not _is_attr(nb)
                ]
                if fr:
                    best_nb = max(set(fr), key=lambda nb: (_node_val(nb, stage_lbl), -int(nb)))
                    s.add(best_nb)
                    continue
                # Fallback: legitimate campaign pre-pathing along shortest path in cur_set toward the
                # highest-value unallocated notable/socket in cur_set (guaranteed to continue in Act k+1..Early!).
                prepath_step: str | None = None
                best_pp_sc = -1e18
                for t in sorted(cur_set - s, key=int):
                    if RAW_NODES.get(t, {}).get("isNotable") or RAW_NODES.get(t, {}).get("isJewelSocket"):
                        step_p = [n for n in _path_to_root(t) if n not in s]
                        if not step_p:
                            continue
                        first_nb = step_p[0]
                        if first_nb not in cur_set or first_nb in s:
                            continue
                        if not _campaign_hygiene_ok(s | {first_nb}):
                            continue
                        sc_pp = _node_val(t, stage_lbl) / max(1, len(step_p))
                        if sc_pp > best_pp_sc:
                            best_pp_sc = sc_pp
                            prepath_step = first_nb
                if prepath_step is not None:
                    s.add(prepath_step)
                    continue
                # Last-resort: any adjacent node in cur_set that maintains 0 redundant cycles
                any_fr = [
                    nb
                    for u in (s | {DUELIST_ROOT})
                    for nb in tg.adj.get(u, ())
                    if nb in cur_set and nb not in s and _campaign_hygiene_ok(s | {nb})
                ]
                assert any_fr, f"{stage_lbl}: cannot refill overshoot deficit ({len(s)}/{target_budget}) cleanly!"
                best_nb = max(set(any_fr), key=lambda nb: (_node_val(nb, stage_lbl), -int(nb)))
                s.add(best_nb)

        assert len(s) == target_budget, f"{stage_lbl}: expected {target_budget} nodes, got {len(s)}"
        return s

    out: dict[int, list[str]] = {1: sorted(act1_set, key=int)}
    verify_connected(out[1], tg)
    assert _campaign_hygiene_ok(set(out[1]))

    stage_budgets_rev = [("Act 6", 6, 89), ("Act 5", 5, 80), ("Act 4", 4, 70), ("Act 3", 3, 56), ("Act 2", 2, 36)]
    cur_s = set(early_set)
    for stage_lbl, act_idx, budget in stage_budgets_rev:
        cur_s = _peel_to_budget(cur_s, budget, stage_lbl, act_idx, protected=act1_set)
        act_nodes = sorted(cur_s, key=int)
        verify_connected(act_nodes, tg)
        assert _campaign_hygiene_ok(set(act_nodes)), (
            f"{stage_lbl} failed campaign attribute hygiene: "
            f"{v4r.audit_attribute_node_hygiene(act_nodes, tg.adj, RAW_NODES, root=DUELIST_ROOT)}"
        )
        out[act_idx] = act_nodes

    for i in range(1, 7):
        camp_jwls = build_campaign_jewels(i, out[i])
        errs = VAL.validate_campaign_jewel_socket_legality(i, out[i], camp_jwls, nodes_by_id=RAW_NODES)
        assert not errs, f"Act {i} campaign jewel legality error: {errs}"
    for i in range(1, 6):
        M.assert_stage_respec_legal(
            f"Act {i} → Act {i + 1}",
            M.measure_stage_respec(out[i], out[i + 1]),
        )
    M.assert_stage_respec_legal(
        "Act 6 → Early",
        M.measure_stage_respec(out[6], early_nodes),
    )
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
        v4.duelist_passive_nodes(tuple(ASC_STAGES[8])),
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


_STAGE_LABEL_BY_NUM: dict[int, str] = {
    1: "Act 1",
    2: "Act 2",
    3: "Act 3",
    4: "Act 4",
    5: "Act 5",
    6: "Act 6",
    7: "Early",
    8: "Mid",
    9: "Late",
    10: "Chase",
}


def complete_stage_allocation(
    alloc_nodes: Iterable[str],
    *,
    ws1_nodes: Iterable[str] = (),
    disconnected_nodes: Iterable[str] = (),
    root: str = DUELIST_ROOT,
) -> set[str]:
    """Complete distinct non-root passive allocation for a stage: `shared | ws2 | ws1 | disconnected`."""
    return ({str(n) for n in alloc_nodes} | {str(n) for n in ws1_nodes} | {str(n) for n in disconnected_nodes}) - {
        str(root)
    }


def complete_stage_travel_map(
    full_nodes: Iterable[str],
    base_tmap: dict[str, str],
    *,
    ws1_nodes: Iterable[str] = (),
) -> dict[str, str]:
    """Restrict & complete a stage travel map over all allocated generic Attribute nodes (including WS1)."""
    out: dict[str, str] = {}
    full_set = {str(n) for n in full_nodes}
    ws1_set = {str(n) for n in ws1_nodes}
    for nid in sorted(full_set, key=int):
        nd = RAW_NODES.get(nid, {})
        if nd.get("name") == "Attribute" or nd.get("isGenericAttribute"):
            if nid in base_tmap:
                out[nid] = str(base_tmap[nid]).lower()
            elif nid in ws1_set:
                out[nid] = "str"
            else:
                out[nid] = "str"
    return out


def measure_complete_stage_respec(
    prev_alloc: Iterable[str],
    next_alloc: Iterable[str],
    *,
    prev_ws1: Iterable[str] = (),
    next_ws1: Iterable[str] = (),
    prev_disc: Iterable[str] = (),
    next_disc: Iterable[str] = (),
    prev_asc: Iterable[str] = (),
    next_asc: Iterable[str] = (),
    prev_travel: dict[str, str] | None = None,
    next_travel: dict[str, str] | None = None,
    root: str = DUELIST_ROOT,
) -> M.RespecReport:
    """Measure PoE2 1.0 respec cost over COMPLETE stage allocations (`shared | ws1 | ws2 | disc | asc`) + retained travel flips."""
    full_prev = complete_stage_allocation(prev_alloc, ws1_nodes=prev_ws1, disconnected_nodes=prev_disc, root=root)
    full_next = complete_stage_allocation(next_alloc, ws1_nodes=next_ws1, disconnected_nodes=next_disc, root=root)
    asc_start_roots = {"62386", "39383"}
    asc_prev = {str(n) for n in prev_asc} - asc_start_roots
    asc_next = {str(n) for n in next_asc} - asc_start_roots
    pt = complete_stage_travel_map(full_prev, prev_travel, ws1_nodes=prev_ws1) if prev_travel is not None else None
    nt = complete_stage_travel_map(full_next, next_travel, ws1_nodes=next_ws1) if next_travel is not None else None
    return M.measure_stage_respec(full_prev | asc_prev, full_next | asc_next, pt, nt)


# Priority-1 PoE2 1.0+ cumulative Books of Specialisation Weapon Set passive caps (`Quest_us.txt:2245-2420`):
# 12 Books x 2 pts across Acts 1-6 (Act 1 keeps 0 split before 1st Ascendancy; Acts 2-6: 8/12/16/20/24).
# Manifold Master (`50042`) grants +6 additional Weapon Set Passive Skill Points once allocated (`tree-1.0.0.json`).
CAMPAIGN_QUEST_WS_POINT_CAPS: dict[int, int] = {
    1: 0,
    2: 8,
    3: 12,
    4: 16,
    5: 20,
    6: 24,
}


def _plan_campaign_weapon_sets(
    camp_trees: dict[int, list[str]],
    early_alloc: Sequence[str],
    early_ws1: Sequence[str],
    early_ws2: Sequence[str],
    tg: TreeGraph,
    *,
    asc_nodes_by_act: Mapping[int, Sequence[str]] | None = None,
) -> tuple[dict[int, list[str]], dict[int, list[str]]]:
    """Compute strictly monotonic, ZERO-reassignment Act 2..6 `(ws1_by_stage, ws2_by_stage)` inside Early's WS split.

    Guarantees ZERO moves between `shared`, `ws1`, and `ws2` across Acts 1 -> 6 AND Act 6 -> Early:
      - `prev_shared <= next_shared <= early_shared`
      - `prev_ws1 <= next_ws1 <= early_ws1`
      - `prev_ws2 <= next_ws2 <= early_ws2`
    Enforces Priority-1 PoE2 per-Act Weapon Set Passive Skill Point caps (`CAMPAIGN_QUEST_WS_POINT_CAPS` +
    any `weaponPassivePointsGranted` from `asc_nodes_by_act`), Attribute hygiene, and zero open Attribute bridges
    on BOTH Weapon Set I and Weapon Set II.
    """
    ws1_end = sorted({str(n) for n in early_ws1}, key=int)
    ws2_end = sorted({str(n) for n in early_ws2}, key=int)
    ws2_end_set = set(ws2_end)
    all_camp_nids = set(ws1_end) | set(ws2_end) | set().union(*(camp_trees[a] for a in range(1, 7)))
    attr_nids = {
        nid
        for nid in all_camp_nids
        if (RAW_NODES.get(nid) or {}).get("isAttribute")
        or (RAW_NODES.get(nid) or {}).get("name") == "Attribute"
        or any("+5 to any" in s for s in ((RAW_NODES.get(nid) or {}).get("stats") or ()))
    }

    def _ws1_clear_node_score(nid: str) -> float:
        base_sc = float(v4r._score_maa_passive_node(nid, tg.eff_nodes, has_blood_magic=False))
        # Set I is the Clear weapon set (Cyclone AoE scales with w_area=0.45 in evaluate_campaign_act).
        aoe_pct = 0.0
        for st_line in (RAW_NODES.get(nid) or {}).get("stats") or ():
            low = str(st_line).lower()
            if "increased area of effect" in low:
                m_aoe = re.search(r"(\d+(?:\.\d+)?)%", low)
                if m_aoe:
                    aoe_pct += float(m_aoe.group(1))
        return base_sc + 1.5 * aoe_pct

    ws1_node_scores = {n: _ws1_clear_node_score(n) for n in ws1_end}

    def _camp_s1_ok(node_set: set[str], ws1_part: set[str] | None = None) -> bool:
        if not v4r.audit_attribute_node_hygiene(node_set, tg.adj, RAW_NODES, root=DUELIST_ROOT).is_clean:
            return False
        return not (
            ws1_part
            and v4r.has_dead_ws1_leaf(
                node_set - ws1_part, ws1_part, tg.adj, RAW_NODES, root=DUELIST_ROOT, has_blood_magic=False
            )
        )

    def _camp_s2_ok(node_set: set[str]) -> bool:
        return v4r.audit_attribute_node_hygiene(node_set, tg.adj, RAW_NODES, root=DUELIST_ROOT).is_clean

    def _is_connected(node_set: set[str]) -> bool:
        vis = {DUELIST_ROOT}
        q = [DUELIST_ROOT]
        for u in q:
            for nb in tg.adj.get(u, ()):
                if nb in node_set and nb not in vis:
                    vis.add(nb)
                    q.append(nb)
        return len(vis - {DUELIST_ROOT}) == len(node_set - {DUELIST_ROOT})

    def _connected_ws1_prefix(
        base_set: set[str],
        ws1_full_pool: list[str],
        k_want: int,
        *,
        prev_ws1_set: set[str] | None = None,
        sh_set_check: set[str] | None = None,
    ) -> list[str]:
        if k_want <= 0 or not ws1_full_pool:
            return []
        pool_set = set(ws1_full_pool) - base_set
        if len(pool_set) < k_want:
            return []
        prev_w = set(prev_ws1_set or ())
        sh_only = (base_set - prev_w) if sh_set_check is None else set(sh_set_check)
        init_front = frozenset(nb for u in (base_set | {DUELIST_ROOT}) for nb in tg.adj.get(u, ()) if nb in pool_set)
        if not init_front:
            return []
        # Enumerate connected k_want-node additions inside pool_set (bounded to 512 subsets),
        # rank cheaply first (preferring complete Notables over stray small stubs!), then verify hygiene
        # lazily in descending rank order so the #1 candidate succeeds in O(1) checks!
        ranked_cands: list[tuple[tuple[int, float, int, tuple[int, ...]], frozenset[str]]] = []
        visited = 0
        stack: list[tuple[frozenset[str], frozenset[str], frozenset[str]]] = [
            (frozenset(), init_front, frozenset(pool_set))
        ]
        while stack and visited < 512:
            taken, front, rem = stack.pop()
            if len(taken) == k_want:
                visited += 1
                full_s1 = sh_only | prev_w | set(taken) | {DUELIST_ROOT}
                n_notables = sum(1 for x in taken if (RAW_NODES.get(x) or {}).get("isNotable"))
                n_small_leaves = sum(
                    1
                    for x in taken
                    if not (RAW_NODES.get(x) or {}).get("isNotable")
                    and sum(1 for nb in tg.adj.get(x, ()) if nb in full_s1) <= 1
                )
                sc_sum = sum(ws1_node_scores.get(x, 0.0) for x in taken)
                rk = (n_notables, round(sc_sum, 6), -n_small_leaves, tuple(-int(x) for x in sorted(taken, key=int)))
                ranked_cands.append((rk, taken))
                continue
            if not front or len(taken) + len(rem) < k_want:
                continue
            v = min(front, key=int)
            rem2 = rem - {v}
            front2 = front - {v}
            if len(taken) + len(rem2) >= k_want and front2:
                stack.append((taken, front2, rem2))
            new_nbs = frozenset(nb for nb in tg.adj.get(v, ()) if nb in rem2)
            stack.append((taken | {v}, front2 | new_nbs, rem2))
        ranked_cands.sort(key=lambda kv: kv[0], reverse=True)
        for _, taken in ranked_cands:
            cand_w1 = prev_w | set(taken)
            active_s1 = sh_only | cand_w1
            if not _camp_s1_ok(active_s1, cand_w1):
                continue
            return sorted(taken, key=int)
        return []

    ws1_by_stage: dict[int, list[str]] = {}
    ws2_by_stage: dict[int, list[str]] = {}
    prev_shared = set(camp_trees[1])
    prev_ws1: set[str] = set()
    prev_ws2: set[str] = set()

    for s_c in range(2, 7):
        c_set = set(camp_trees[s_c])
        asc_bonus_ws = (
            sum(
                int(RAW_NODES.get(str(n), {}).get("weaponPassivePointsGranted", 0))
                for n in asc_nodes_by_act.get(s_c, ())
            )
            if asc_nodes_by_act is not None
            else 0
        )
        act_ws_cap = int(CAMPAIGN_QUEST_WS_POINT_CAPS[s_c]) + asc_bonus_ws
        # Eligible WS2 nodes in Act s_c: strictly inside Early's WS2, never previously shared, preserving prev_ws2!
        avail_w2 = sorted((c_set & ws2_end_set) - prev_shared, key=int)
        # Peel leaves from avail_w2 (highest dist from root first) so sh_try = c_set - w2_try stays connected!
        dist_r: dict[str, int] = {DUELIST_ROOT: 0}
        q_d = [DUELIST_ROOT]
        for u in q_d:
            for nb in sorted(tg.adj.get(u, ()), key=int):
                if nb in c_set and nb not in dist_r:
                    dist_r[nb] = dist_r[u] + 1
                    q_d.append(nb)
        future_trees = [set(camp_trees[sf]) for sf in range(s_c + 1, 7)]

        def _future_non_ws2_connected(w2_trial: set[str], _ftrees: list[set[str]] = future_trees) -> bool:
            for ft in _ftrees:
                rem_f = ft - w2_trial
                non_w2_f = ft - ws2_end_set
                vis_f = {DUELIST_ROOT}
                qf = [DUELIST_ROOT]
                for uf in qf:
                    for nbf in tg.adj.get(uf, ()):
                        if nbf in rem_f and nbf not in vis_f:
                            vis_f.add(nbf)
                            qf.append(nbf)
                if not non_w2_f.issubset(vis_f):
                    return False
            return True

        # Any new `avail_w2` node whose ONLY path to DUELIST_ROOT passes through `prev_ws2` MUST also be placed in
        # `cur_w2` (mandatory WS2 subtree behind `prev_ws2`, zero reassignments!).
        cur_w2 = set(prev_ws2)
        if cur_w2:
            sh_base = c_set - cur_w2
            vis_sh = {DUELIST_ROOT}
            q_sh = [DUELIST_ROOT]
            for u in q_sh:
                for nb in sorted(tg.adj.get(u, ()), key=int):
                    if nb in sh_base and nb not in vis_sh:
                        vis_sh.add(nb)
                        q_sh.append(nb)
            unreach_sh = sh_base - vis_sh
            if unreach_sh and unreach_sh.issubset(set(avail_w2)):
                cur_w2 |= unreach_sh

        # Group remaining `avail_w2 - cur_w2` into connected components (non-Attribute components first,
        # then Attribute-rooted chains like `58814 -> ... -> 9020` peeled deepest-first as a whole chain so
        # an Attribute root is never orphaned in `shared`!).
        rem_avail = set(avail_w2) - cur_w2
        w2_comps: list[set[str]] = []
        seen_c: set[str] = set()
        for n_s in sorted(rem_avail, key=int):
            if n_s in seen_c:
                continue
            comp: set[str] = {n_s}
            qc = [n_s]
            seen_c.add(n_s)
            for uc in qc:
                for nbc in tg.adj.get(uc, ()):
                    if nbc in rem_avail and nbc not in seen_c:
                        seen_c.add(nbc)
                        comp.add(nbc)
                        qc.append(nbc)
            w2_comps.append(comp)
        w2_comps.sort(key=lambda cp: (1 if (cp & attr_nids) else 0, len(cp), min(int(x) for x in cp)))

        valid_w2_by_k: dict[int, list[str]] = {}
        if _is_connected(c_set - cur_w2) and _future_non_ws2_connected(cur_w2) and _camp_s2_ok(c_set - cur_w2):
            valid_w2_by_k[len(cur_w2)] = sorted(cur_w2, key=int)

        peel_w2 = set(cur_w2)
        for comp in w2_comps:
            comp_rem = set(comp)
            # Iteratively peel leaves from `comp_rem` (deepest first), allowing temporary dangling Attribute
            # nodes inside `comp_rem` while recording every clean intermediate/final state in `valid_w2_by_k`!
            while comp_rem:
                peeled_one = False
                for cand_n in sorted(comp_rem, key=lambda x: (-dist_r.get(x, 0), int(x))):
                    trial_w2 = peel_w2 | {cand_n}
                    sh_trial = c_set - trial_w2
                    if _is_connected(sh_trial) and _future_non_ws2_connected(trial_w2):
                        peel_w2 = trial_w2
                        comp_rem.remove(cand_n)
                        peeled_one = True
                        if _camp_s2_ok(sh_trial):
                            valid_w2_by_k[len(peel_w2)] = sorted(peel_w2, key=int)
                        break
                if not peeled_one:
                    break

        chosen_ws1: list[str] = sorted(prev_ws1, key=int)
        chosen_ws2: list[str] = sorted(prev_ws2, key=int)
        max_k = min(len(ws1_end), act_ws_cap, max(valid_w2_by_k.keys(), default=len(prev_ws2)))
        for k_try in range(max_k, len(prev_ws1) - 1, -1):
            w2_try = valid_w2_by_k.get(k_try)
            if w2_try is None:
                continue
            sh_try = c_set - set(w2_try)
            if k_try == len(prev_ws1):
                w1_try = sorted(prev_ws1, key=int)
            else:
                extra = _connected_ws1_prefix(
                    sh_try | prev_ws1,
                    [n for n in ws1_end if n not in prev_ws1],
                    k_try - len(prev_ws1),
                    prev_ws1_set=prev_ws1,
                    sh_set_check=sh_try,
                )
                w1_try = sorted(prev_ws1 | set(extra), key=int)
            if (
                len(w1_try) == k_try
                and prev_ws1.issubset(set(w1_try))
                and prev_ws2.issubset(set(w2_try))
                and _camp_s2_ok(sh_try)
                and _camp_s1_ok(sh_try | set(w1_try), set(w1_try))
            ):
                chosen_ws1, chosen_ws2 = w1_try, w2_try
                break

        assert len(chosen_ws1) == len(chosen_ws2), (
            f"Act {s_c}: unbalanced WS split {len(chosen_ws1)} vs {len(chosen_ws2)}"
        )
        assert len(chosen_ws1) <= act_ws_cap, f"Act {s_c}: WS split {len(chosen_ws1)} exceeds cap {act_ws_cap}"
        assert prev_ws1.issubset(set(chosen_ws1)) and prev_ws2.issubset(set(chosen_ws2))
        ws1_by_stage[s_c] = chosen_ws1
        ws2_by_stage[s_c] = chosen_ws2
        prev_shared = c_set - set(chosen_ws2)
        prev_ws1 = set(chosen_ws1)
        prev_ws2 = set(chosen_ws2)
    return ws1_by_stage, ws2_by_stage


def optimize_campaign_mapping(trees, acts, early, tg, ws1, ws2, maps, lesson):
    """Maximize mapping damage and speed over nested, legal set I branches.

    Keep the set II route, point count, socket plan and travel attributes
    fixed. Bound the search on unusually large branches and report truncation.
    """
    from sebbuild_poe2.maa_sword import campaign_opt as co

    pool = set(early["weapon_set_1_nodes"])
    if not pool or any(v4r._is_attr_node(n, tg.eff_nodes) or tg.eff_nodes[n].get("isJewelSocket") for n in pool):
        return
    attr_nids = {
        nid
        for nid, nd in RAW_NODES.items()
        if nd.get("isAttribute")
        or nd.get("name") == "Attribute"
        or any("+5 to any" in s for s in (nd.get("stats") or ()))
    }
    layers, scores, evidence = [], [], []
    for stage in range(2, 7):
        row = acts[stage]
        shared = set(trees[stage]) - set(ws2[stage])
        spec = co.CAMPAIGN_STAGE_SPECS[stage]
        choices, values = [], []
        checked = 0
        complete = True
        for nodes in TOH.connected_allocations(
            DUELIST_ROOT, tg.adj, shared | set(ws1[stage]), shared | pool, required=shared
        ):
            if checked >= 1500:
                complete = False
                break
            checked += 1
            branch = nodes - shared
            if (
                branch & set(trees[stage])
                or not v4r.audit_attribute_node_hygiene(nodes, tg.adj, RAW_NODES, root=DUELIST_ROOT).is_clean
                or v4r.has_dead_ws1_leaf(shared, branch, tg.adj, RAW_NODES, root=DUELIST_ROOT, has_blood_magic=False)
                or (
                    branch
                    and TOH.audit_open_attribute_bridges(
                        shared, DUELIST_ROOT, tg.adj, attr_nids, max_k=4, dual_sets=(nodes, set(trees[stage]))
                    )
                )
            ):
                continue
            trial = co.evaluate_campaign_act(
                stage,
                sorted(nodes, key=int),
                row["weapon_base"],
                row["gear_profile"],
                row["skill_setup"],
                row["asc_nodes"],
                travel_map_override={n: maps[stage][n] for n in nodes if n in maps[stage]},
                jewel_loadout=build_campaign_jewels(stage, trees[stage]),
                karui_lesson=lesson,
                _mapping_only=True,
            )
            if trial["legal"]:
                choices.append(branch)
                values.append(
                    float(spec["w_clear"]) * math.log(max(1.0, float(trial["clear"])))
                    + float(spec.get("w_area", 0.45)) * math.log(max(0.1, float(trial.get("eff_clear_reach", 1.0))))
                    + float(spec.get("w_ms_pos", 0.0055)) * float(trial["spin"])
                    - float(spec.get("w_ms_neg", 0.0040)) * max(0.0, -float(trial["spin"]))
                )
        layers.append(choices)
        scores.append(values)
        evidence.append({"checked": checked, "complete": complete, "passed": len(values)})
    path = TOH.best_progression(scores, lambda k, a, b: layers[k - 1][a] <= layers[k][b])
    for stage, idx in enumerate(path.indices, 2):
        ws1[stage] = sorted(layers[stage - 2][idx], key=int)
        acts[stage]["mapping_search"] = dict(
            evidence[stage - 2], ws1=ws1[stage], ws2=ws2[stage], feasible_paths=path.feasible_paths
        )


def plan_per_stage_travel_maps(
    stage_inputs: list[tuple[int, list[str], int, int, int, float, float, float]],
    *,
    preferred_travel: dict[int, dict[str, str]] | None = None,
    stage_ws_splits: dict[int, tuple[Sequence[str], Sequence[str]]] | None = None,
    stage_jewel_extras: dict[int, tuple[Sequence[je.Jewel] | None, Iterable[str] | None, str | None]] | None = None,
    bonus_asc_passives_by_stage: Mapping[str, int] | None = None,
    stage_ws3_reqs: dict[int, tuple[int, int, int, float]] | None = None,
) -> dict[int, dict[str, str]]:
    """Plan per-stage travel Str/Dex/Int maps respecting `core.mechanics.STAGE_RESPEC_LIMITS` after complete removals.

    - Act 1..6: strictly 0 respec (0 node removals + 0 travel flips).
    - Act 6 -> Early and Early -> Mid: <= 10 total respec points across COMPLETE allocation
      (`shared | ws1 | ws2 | disconnected`) + retained-node travel flips!
    - Mid -> Late and Late -> Chase: unlimited respec — each optimizes its own travel map freely (max Str -> Life!).
    - Keeps Dex/Int off Weapon-Set-II-only nodes so Set I never loses required Dex/Int on swap.
    """
    extras = stage_jewel_extras or {}
    ws_splits = stage_ws_splits or {}
    ws3_reqs = stage_ws3_reqs or {}

    stage_nodes: dict[str, list[str]] = {}
    stage_reqs: dict[str, tuple[int, int, int]] = {}
    stage_fixed: dict[str, tuple[int, int, int]] = {}
    stage_mults: dict[str, tuple[float, float, float]] = {}
    stage_jewels: dict[str, Sequence[je.Jewel]] = {}
    stage_disc: dict[str, list[str]] = {}
    all_tr_nids: set[str] = set()
    full_nodes_by_snum: dict[int, set[str]] = {}
    ws1_by_snum: dict[int, set[str]] = {}
    ws2_by_snum: dict[int, set[str]] = {}
    input_by_snum: dict[int, tuple[int, list[str], int, int, int, float, float, float]] = {}

    for row in stage_inputs:
        snum, alloc_nodes, req_s, req_d, req_i, gs, gd, gi = row
        input_by_snum[snum] = row
        lbl = _STAGE_LABEL_BY_NUM.get(snum, f"Stage {snum}")
        j_load, j_disc, j_anoint = extras.get(snum, (None, None, None))
        w1, w2 = ws_splits.get(snum, ((), ()))
        ws1_by_snum[snum] = {str(n) for n in w1}
        ws2_by_snum[snum] = {str(n) for n in w2}
        full_nodes_by_snum[snum] = complete_stage_allocation(
            alloc_nodes, ws1_nodes=ws1_by_snum[snum], disconnected_nodes=j_disc or ()
        )
        tst, tr_nodes, _ = v4.compute_jewel_attr_contributions(
            alloc_nodes,
            v4.duelist_passive_nodes(tuple(ASC_STAGES[8])),
            jewel_loadout=j_load,
            disconnected_nodes=j_disc,
            amulet_anoint=j_anoint,
        )
        all_tr_nids.update(tr_nodes)
        for wn in ws1_by_snum[snum]:
            nd = RAW_NODES.get(wn, {})
            if nd.get("name") == "Attribute" or nd.get("isGenericAttribute"):
                all_tr_nids.add(wn)
        less_attr_m = math.exp(tst.get("less_attr_log", 0.0))
        pm_s = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_str", 0.0)) / 100.0) * less_attr_m)
        pm_d = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_dex", 0.0)) / 100.0) * less_attr_m)
        pm_i = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_int", 0.0)) / 100.0) * less_attr_m)
        stage_nodes[lbl] = list(alloc_nodes)
        stage_reqs[lbl] = (int(req_s), int(req_d), int(req_i))
        stage_fixed[lbl] = (round(tst["str"] + gs), round(tst["dex"] + gd), round(tst["int"] + gi))
        stage_mults[lbl] = (pm_s, pm_d, pm_i)
        if j_load:
            stage_jewels[lbl] = tuple(j_load)
        if j_disc:
            stage_disc[lbl] = [str(n) for n in j_disc]

    # Compute exact per-transition respec limits for PR.plan_stage_travel_attributes subtracting WS1-only removals
    # and WS bucket reassignments (`shared <-> ws1/ws2`) so travel flips NEVER push combined respec over `lim`!
    def _ws_bucket_moves(s_a: int, s_b: int) -> set[str]:
        w1_a, w2_a = ws1_by_snum[s_a], ws2_by_snum[s_a]
        w1_b, w2_b = ws1_by_snum[s_b], ws2_by_snum[s_b]
        bk_a = {n: ("ws1" if n in w1_a else ("ws2" if n in w2_a else "shared")) for n in full_nodes_by_snum[s_a]}
        bk_b = {n: ("ws1" if n in w1_b else ("ws2" if n in w2_b else "shared")) for n in full_nodes_by_snum[s_b]}
        return {n for n in (set(bk_a) & set(bk_b)) if bk_a[n] != bk_b[n]}

    snums = [row[0] for row in stage_inputs]
    pr_respec_limits: dict[str, int | None] = {}
    ws_moves_by_trans: dict[tuple[int, int], set[str]] = {}
    base_non_flip_cost: dict[tuple[int, int], int] = {}
    for idx in range(len(snums) - 1):
        s_a, s_b = snums[idx], snums[idx + 1]
        trans = M.stage_transition_name(_STAGE_LABEL_BY_NUM[s_a], _STAGE_LABEL_BY_NUM[s_b])
        lim = M.STAGE_RESPEC_LIMITS[trans]
        ws_mv = _ws_bucket_moves(s_a, s_b)
        ws_moves_by_trans[(s_a, s_b)] = ws_mv
        base_non_flip_cost[(s_a, s_b)] = len((full_nodes_by_snum[s_a] - full_nodes_by_snum[s_b]) | ws_mv)
        if lim is None:
            pr_respec_limits[trans] = None
        else:
            full_a = full_nodes_by_snum[s_a]
            full_b = full_nodes_by_snum[s_b]
            total_rem = len(full_a - full_b)
            assert total_rem <= lim, (
                f"{trans}: complete-allocation node removals {total_rem} already exceed limit {lim} "
                f"(removed={sorted(full_a - full_b, key=int)})"
            )
            pr_a = ({str(n) for n in input_by_snum[s_a][1]} | set(stage_disc.get(_STAGE_LABEL_BY_NUM[s_a], ()))) - {
                DUELIST_ROOT
            }
            pr_b = ({str(n) for n in input_by_snum[s_b][1]} | set(stage_disc.get(_STAGE_LABEL_BY_NUM[s_b], ()))) - {
                DUELIST_ROOT
            }
            pr_rem = len(pr_a - pr_b)
            ws1_extra_rem = max(0, total_rem - pr_rem)
            ws_extra_mv = len(ws_mv - (full_a - full_b))
            pr_respec_limits[trans] = max(0, lim - ws1_extra_rem - ws_extra_mv)

    res_plan = PR.plan_stage_travel_attributes(
        stage_nodes,
        stage_reqs,
        travel_node_ids=sorted(all_tr_nids, key=int),
        base_attrs=(11, 11, 7),
        stage_fixed_attrs=stage_fixed,
        stage_attr_mults=stage_mults,
        stage_jewels=stage_jewels or None,
        stage_disconnected_nodes=stage_disc or None,
        default_attr="str",
        attr_safety_buffer=(10, 10, 5),
        surplus_attr_weights=(2.0, 1.0, 0.5),
        respec_limits=pr_respec_limits,
        bonus_asc_passives_by_stage=bonus_asc_passives_by_stage,
        strict=False,
    )

    maps_by_snum: dict[int, dict[str, str]] = {}
    for snum in snums:
        lbl = _STAGE_LABEL_BY_NUM[snum]
        tmap = complete_stage_travel_map(
            full_nodes_by_snum[snum],
            dict(res_plan.travel_by_stage.get(lbl, {})),
            ws1_nodes=ws1_by_snum[snum],
        )
        maps_by_snum[snum] = tmap

    def _stage_sets_legal(snum: int, tmap: dict[str, str]) -> bool:
        _, alloc_nodes, req_s, req_d, req_i, gs, gd, gi = input_by_snum[snum]
        j_load, j_disc, j_anoint = extras.get(snum, (None, None, None))
        _, s2, d2, i2 = eval_stage_attrs(
            alloc_nodes, tmap, gs, gd, gi, jewel_loadout=j_load, disconnected_nodes=j_disc, amulet_anoint=j_anoint
        )
        if s2 < req_s or d2 < req_d or i2 < req_i:
            return False
        w1, w2 = ws1_by_snum[snum], ws2_by_snum[snum]
        if w1:
            ws1_full = sorted((set(alloc_nodes) - w2) | w1, key=int)
            _, s1, d1, i1 = eval_stage_attrs(
                ws1_full, tmap, gs, gd, gi, jewel_loadout=j_load, disconnected_nodes=j_disc, amulet_anoint=j_anoint
            )
            if s1 < req_s or d1 < req_d or i1 < req_i:
                return False
        return True

    def _stage_ws3_legal(snum: int, tmap: dict[str, str]) -> bool:
        if snum not in ws3_reqs:
            return True
        req_s3, req_d3, req_i3, bonus_d3 = ws3_reqs[snum]
        _, alloc_nodes, _, _, _, gs, gd, gi = input_by_snum[snum]
        j_load, j_disc, j_anoint = extras.get(snum, (None, None, None))
        w2 = ws2_by_snum[snum]
        ws3_full = sorted(set(alloc_nodes) - w2, key=int)
        _, s3, d3, i3 = eval_stage_attrs(
            ws3_full,
            tmap,
            gs,
            gd + bonus_d3,
            gi,
            jewel_loadout=j_load,
            disconnected_nodes=j_disc,
            amulet_anoint=j_anoint,
        )
        return s3 >= req_s3 and d3 >= req_d3 and i3 >= req_i3

    def _transitions_legal(candidate_maps: dict[int, dict[str, str]]) -> bool:
        for idx in range(len(snums) - 1):
            s_a, s_b = snums[idx], snums[idx + 1]
            trans = M.stage_transition_name(_STAGE_LABEL_BY_NUM[s_a], _STAGE_LABEL_BY_NUM[s_b])
            lim = M.STAGE_RESPEC_LIMITS[trans]
            if lim is None:
                continue
            rep = M.measure_stage_respec(
                full_nodes_by_snum[s_a],
                full_nodes_by_snum[s_b],
                candidate_maps[s_a],
                candidate_maps[s_b],
            )
            if rep.respec_points > lim:
                return False
            if base_non_flip_cost[(s_a, s_b)] <= lim:
                combined_cost = len(set(rep.removed_nodes) | set(rep.travel_flips) | ws_moves_by_trans[(s_a, s_b)])
                if combined_cost > lim:
                    return False
            # Also enforce the exact respec cap on Set II (`alloc_nodes`) so `VAL.validate_stage_progression` passes!
            s2_a = input_by_snum[s_a][1]
            s2_b = input_by_snum[s_b][1]
            rep_s2 = M.measure_stage_respec(
                s2_a,
                s2_b,
                {k: v for k, v in candidate_maps[s_a].items() if k in set(s2_a)},
                {k: v for k, v in candidate_maps[s_b].items() if k in set(s2_b)},
            )
            if rep_s2.respec_points > lim:
                return False
        return True

    # 1. Keep Dex/Int off Weapon-Set-II-only nodes across Acts 1-6 uniformly (0 campaign flips!)
    camp_snums = [s for s in snums if s <= 6]
    camp_ws2_union = {n for s in camp_snums for n in ws2_by_snum[s]}
    for bad_n in sorted(camp_ws2_union, key=int):
        ch_set = {maps_by_snum[s].get(bad_n) for s in camp_snums if bad_n in maps_by_snum[s]}
        ch = next((c for c in ch_set if c in ("dex", "int")), None)
        if ch is None:
            continue
        bad_camp = [s for s in camp_snums if bad_n in maps_by_snum[s]]
        cands = [
            k
            for k in sorted(all_tr_nids, key=int)
            if k not in camp_ws2_union and all(k in maps_by_snum[s] and maps_by_snum[s][k] == "str" for s in bad_camp)
        ]
        for swap_k in cands:
            trial = {s: dict(m) for s, m in maps_by_snum.items()}
            for s in camp_snums:
                if bad_n in trial[s]:
                    trial[s][bad_n] = "str"
                if swap_k in trial[s]:
                    trial[s][swap_k] = ch
            if all(_stage_sets_legal(s, trial[s]) for s in camp_snums) and _transitions_legal(trial):
                maps_by_snum = trial
                break

    # 1b. Repair any Act 1-6 Set I or Set II attribute shortfall uniformly across all campaign acts (strictly 0 flips!).
    if camp_snums:
        camp_ws1_union = {n for s in camp_snums for n in ws1_by_snum[s]}
        for _ in range(24):
            bad_s = next((s for s in camp_snums if not _stage_sets_legal(s, maps_by_snum[s])), None)
            if bad_s is None:
                break
            cur_m = maps_by_snum[bad_s]
            _, alloc_b, req_s, req_d, req_i, gs, gd, gi = input_by_snum[bad_s]
            j_load, j_disc, j_anoint = extras.get(bad_s, (None, None, None))
            w1_b, w2_b = ws1_by_snum[bad_s], ws2_by_snum[bad_s]
            _, s2, d2, i2 = eval_stage_attrs(
                alloc_b, cur_m, gs, gd, gi, jewel_loadout=j_load, disconnected_nodes=j_disc, amulet_anoint=j_anoint
            )
            if w1_b:
                ws1_full_b = sorted((set(alloc_b) - w2_b) | w1_b, key=int)
                _, s1, d1, i1 = eval_stage_attrs(
                    ws1_full_b,
                    cur_m,
                    gs,
                    gd,
                    gi,
                    jewel_loadout=j_load,
                    disconnected_nodes=j_disc,
                    amulet_anoint=j_anoint,
                )
            else:
                s1, d1, i1 = s2, d2, i2
            sh_map = {
                "str": max(0, req_s - min(s1, s2)),
                "dex": max(0, req_d - min(d1, d2)),
                "int": max(0, req_i - min(i1, i2)),
            }
            need_a = max(sh_map, key=lambda a: (sh_map[a], 1 if a == "str" else 0))
            if sh_map[need_a] <= 0:
                break

            # Compute minimum surplus of each attribute across all campaign acts containing candidate node `k`.
            def _camp_min_surplus(k_nid: str, attr_k: str, maps_cur: dict[int, dict[str, str]] = maps_by_snum) -> int:
                ms = 10**9
                for s_i in camp_snums:
                    if k_nid not in maps_cur[s_i]:
                        continue
                    _, an_i, rs_i, rd_i, ri_i, gs_i, gd_i, gi_i = input_by_snum[s_i]
                    jl_i, jd_i, ja_i = extras.get(s_i, (None, None, None))
                    w1_i, w2_i = ws1_by_snum[s_i], ws2_by_snum[s_i]
                    _, ts_i, td_i, ti_i = eval_stage_attrs(
                        an_i,
                        maps_cur[s_i],
                        gs_i,
                        gd_i,
                        gi_i,
                        jewel_loadout=jl_i,
                        disconnected_nodes=jd_i,
                        amulet_anoint=ja_i,
                    )
                    vals_i = {"str": ts_i - rs_i, "dex": td_i - rd_i, "int": ti_i - ri_i}
                    if w1_i:
                        w1f = sorted((set(an_i) - w2_i) | w1_i, key=int)
                        _, s1_i, d1_i, i1_i = eval_stage_attrs(
                            w1f,
                            maps_cur[s_i],
                            gs_i,
                            gd_i,
                            gi_i,
                            jewel_loadout=jl_i,
                            disconnected_nodes=jd_i,
                            amulet_anoint=ja_i,
                        )
                        vals_i = {
                            "str": min(vals_i["str"], s1_i - rs_i),
                            "dex": min(vals_i["dex"], d1_i - rd_i),
                            "int": min(vals_i["int"], i1_i - ri_i),
                        }
                    ms = min(ms, vals_i[attr_k])
                return ms

            donor_pool = [
                k
                for k in sorted(cur_m, key=int)
                if cur_m[k] != need_a
                and (
                    (k not in camp_ws2_union and k not in camp_ws1_union)
                    or (k in w1_b and min(s1, d1, i1) < min(s2, d2, i2))
                )
            ]
            donor_pool.sort(key=lambda k: (_camp_min_surplus(k, cur_m[k]), -int(k)), reverse=True)
            progressed_c = False
            for k in donor_pool:
                old_a = cur_m[k]
                if _camp_min_surplus(k, old_a) >= 5:
                    trial = {s: dict(m) for s, m in maps_by_snum.items()}
                    for s_i in camp_snums:
                        if k in trial[s_i]:
                            trial[s_i][k] = need_a
                    # Also align Stage 7 (and Stage 8 if needed) if flipping `k` stays within respec limit & legal;
                    # if Stage 7 loses a tight attribute `old_a`, compensate on an Early-only surplus travel node!
                    if not _transitions_legal(trial):
                        _fixed_t = False
                        for _prop_s in ((7,), (7, 8)):
                            if all(ps in trial and k in trial[ps] for ps in _prop_s):
                                trial_e = {s: dict(m) for s, m in trial.items()}
                                for ps in _prop_s:
                                    trial_e[ps][k] = need_a
                                if all(_stage_sets_legal(ps, trial_e[ps]) for ps in _prop_s) and _transitions_legal(
                                    trial_e
                                ):
                                    trial = trial_e
                                    _fixed_t = True
                                    break
                                # Compensate `old_a` on an Early-only travel node (not in Act 6!) with surplus!
                                _e_only = [
                                    ke
                                    for ke in sorted(trial_e.get(7, {}), key=int)
                                    if ke != k
                                    and ke not in maps_by_snum.get(6, {})
                                    and ke not in ws2_by_snum.get(7, set())
                                    and trial_e[7][ke] != old_a
                                ]
                                for ke in _e_only:
                                    trial_ec = {s: dict(m) for s, m in trial_e.items()}
                                    for ps in _prop_s:
                                        if ke in trial_ec[ps]:
                                            trial_ec[ps][ke] = old_a
                                    if all(
                                        _stage_sets_legal(ps, trial_ec[ps]) for ps in _prop_s
                                    ) and _transitions_legal(trial_ec):
                                        trial = trial_ec
                                        _fixed_t = True
                                        break
                                if _fixed_t:
                                    break
                    if _transitions_legal(trial):
                        maps_by_snum = trial
                        progressed_c = True
                        break
            if not progressed_c:
                # Paired compensating swap: flip `k` (`old_a -> need_a`) uniformly across Acts 1..6 and restore
                # `old_a` on later acts via a later-act travel node `k2` not present in `s_bad` (0 campaign flips!).
                for k in donor_pool:
                    old_a = cur_m[k]
                    later_nodes = [
                        k2
                        for k2 in sorted(all_tr_nids, key=int)
                        if k2 != k
                        and k2 not in cur_m
                        and k2 not in camp_ws2_union
                        and k2 not in camp_ws1_union
                        and any(k2 in maps_by_snum[s_i] and maps_by_snum[s_i][k2] != old_a for s_i in camp_snums)
                    ]
                    for k2 in later_nodes:
                        trial = {s: dict(m) for s, m in maps_by_snum.items()}
                        for s_i in camp_snums:
                            if k in trial[s_i]:
                                trial[s_i][k] = need_a
                            if k2 in trial[s_i]:
                                trial[s_i][k2] = old_a
                        if not all(_stage_sets_legal(s_i, trial[s_i]) for s_i in camp_snums if s_i != bad_s):
                            continue
                        if not _transitions_legal(trial):
                            for _prop_s in ((7,), (7, 8)):
                                trial_e = {s: dict(m) for s, m in trial.items()}
                                for ps in _prop_s:
                                    if ps in trial_e:
                                        if k in trial_e[ps]:
                                            trial_e[ps][k] = need_a
                                        if k2 in trial_e[ps]:
                                            trial_e[ps][k2] = old_a
                                if all(
                                    _stage_sets_legal(ps, trial_e[ps]) for ps in _prop_s if ps in trial_e
                                ) and _transitions_legal(trial_e):
                                    trial = trial_e
                                    break
                        if _transitions_legal(trial):
                            maps_by_snum = trial
                            progressed_c = True
                            break
                    if progressed_c:
                        break
            if not progressed_c:
                break

    # 1c. Priority-2 0-gear-first campaign travel polish:
    #     Campaign modeled gear includes a Stellar Amulet (+15..+24 All Attributes), which can hide
    #     STR/DEX/INT gem/weapon shortfalls for real players who haven't dropped a high-attribute amulet.
    #     Minimise worst 0-gear shortfall across Acts 1-6 uniformly (0 campaign flips, keeping Priority-1
    #     modeled-gear legality & Act 6 -> Early <= 10 intact!).
    def _camp_0gear_shortfall(candidate_maps: dict[int, dict[str, str]]) -> tuple[int, int]:
        worst = 0
        total = 0
        for s_i in camp_snums:
            _, an_i, rs_i, rd_i, ri_i, _, _, _ = input_by_snum[s_i]
            jl_i, jd_i, ja_i = extras.get(s_i, (None, None, None))
            _, ts_i, td_i, ti_i = eval_stage_attrs(
                an_i,
                candidate_maps[s_i],
                0.0,
                0.0,
                0.0,
                jewel_loadout=jl_i,
                disconnected_nodes=jd_i,
                amulet_anoint=ja_i,
            )
            gaps = (max(0, rs_i - ts_i), max(0, rd_i - td_i), max(0, ri_i - ti_i))
            worst = max(worst, max(gaps))
            total += sum(gaps)
        return (worst, total)

    if camp_snums:
        camp_ws1_union_0g = {n for s in camp_snums for n in ws1_by_snum[s]}
        shared_camp_tr = [
            k
            for k in sorted(all_tr_nids, key=int)
            if k not in camp_ws2_union and k not in camp_ws1_union_0g and any(k in maps_by_snum[s] for s in camp_snums)
        ]
        for _ in range(32):
            cur_obj = _camp_0gear_shortfall(maps_by_snum)
            if cur_obj == (0, 0):
                break
            best_trial: dict[int, dict[str, str]] | None = None
            best_obj = cur_obj
            for k in shared_camp_tr:
                cur_ch = next((maps_by_snum[s][k] for s in camp_snums if k in maps_by_snum[s]), None)
                if cur_ch is None:
                    continue
                for target_a in ("dex", "int", "str"):
                    if target_a == cur_ch:
                        continue
                    trial = {s: dict(m) for s, m in maps_by_snum.items()}
                    for s_i in camp_snums:
                        if k in trial[s_i]:
                            trial[s_i][k] = target_a
                    if not all(_stage_sets_legal(s_i, trial[s_i]) for s_i in camp_snums):
                        continue
                    if not _transitions_legal(trial):
                        if (
                            7 in trial
                            and k in trial[7]
                            and target_a not in ("dex", "int")
                            or (7 in trial and k in trial[7] and k not in ws2_by_snum.get(7, set()))
                        ):
                            trial_e = {s: dict(m) for s, m in trial.items()}
                            trial_e[7][k] = target_a
                            if _stage_sets_legal(7, trial_e[7]) and _transitions_legal(trial_e):
                                trial = trial_e
                            else:
                                continue
                        else:
                            continue
                    cand_obj = _camp_0gear_shortfall(trial)
                    if cand_obj < best_obj:
                        best_obj = cand_obj
                        best_trial = trial
            if best_trial is None:
                break
            maps_by_snum = best_trial

    # 2b. Eliminate unnecessary Early (stage 7) travel flips that are immediately undone at Mid (stage 8)
    # whenever keeping the Act 6 == Mid attribute on Early remains 100% legal on both weapon sets!
    if 6 in maps_by_snum and 7 in maps_by_snum and 8 in maps_by_snum:
        t6, t7, t8 = maps_by_snum[6], maps_by_snum[7], maps_by_snum[8]
        w2_7 = ws2_by_snum.get(7, set())
        for k_rev in sorted(set(t6) & set(t7) & set(t8), key=int):
            if t6[k_rev] == t8[k_rev] and t7[k_rev] != t6[k_rev]:
                if t6[k_rev] in ("dex", "int") and k_rev in w2_7:
                    continue
                trial_maps = {s: dict(m) for s, m in maps_by_snum.items()}
                trial_maps[7][k_rev] = t6[k_rev]
                if _stage_sets_legal(7, trial_maps[7]) and _transitions_legal(trial_maps):
                    maps_by_snum = trial_maps
                    t7 = maps_by_snum[7]

    for snum in snums:
        if snum <= 6:
            continue
        w2 = ws2_by_snum[snum]
        for _ in range(32):
            if _stage_sets_legal(snum, maps_by_snum[snum]) and not any(
                maps_by_snum[snum].get(n) in ("dex", "int") for n in w2
            ):
                break
            cur_m = maps_by_snum[snum]
            _, alloc_nodes, req_s, req_d, req_i, gs, gd, gi = input_by_snum[snum]
            j_load, j_disc, j_anoint = extras.get(snum, (None, None, None))
            ws1_full = sorted((set(alloc_nodes) - w2) | ws1_by_snum[snum], key=int)
            _, s1, d1, i1 = eval_stage_attrs(
                ws1_full, cur_m, gs, gd, gi, jewel_loadout=j_load, disconnected_nodes=j_disc, amulet_anoint=j_anoint
            )
            _, s2, d2, i2 = eval_stage_attrs(
                alloc_nodes, cur_m, gs, gd, gi, jewel_loadout=j_load, disconnected_nodes=j_disc, amulet_anoint=j_anoint
            )
            sh_d = max(0, req_d - min(d1, d2))
            sh_i = max(0, req_i - min(i1, i2))
            sh_s = max(0, req_s - min(s1, s2))
            sur1 = {"str": s1 - req_s, "dex": d1 - req_d, "int": i1 - req_i}
            sur2 = {"str": s2 - req_s, "dex": d2 - req_d, "int": i2 - req_i}
            sur_by_attr = {"str": min(s1, s2) - req_s, "dex": min(d1, d2) - req_d, "int": min(i1, i2) - req_i}
            shared_tr = [k for k in sorted(cur_m, key=int) if k not in w2 and k not in ws1_by_snum[snum]]
            progressed = False
            if sh_d > 0 or sh_i > 0 or sh_s > 0:
                need_a = (
                    "dex" if sh_d >= max(sh_i, sh_s) and sh_d > 0 else ("int" if sh_i >= sh_s and sh_i > 0 else "str")
                )
                donor_cands: list[str] = []
                # Prefer shared travel nodes when they have surplus on both sets; otherwise use set-exclusive WS1/WS2
                # travel nodes so fixing Set I never drains Set II (and vice versa).
                donor_cands.extend(
                    sorted(
                        [k for k in shared_tr if cur_m[k] != need_a and sur_by_attr[cur_m[k]] >= 5],
                        key=lambda k: (sur_by_attr[cur_m[k]], -int(k)),
                        reverse=True,
                    )
                )
                if sur1[need_a] < 0 and sur2[need_a] >= 0:
                    ws1_tr = [k for k in sorted(cur_m, key=int) if k in ws1_by_snum[snum] and cur_m[k] != need_a]
                    donor_cands.extend(
                        sorted(
                            ws1_tr,
                            key=lambda k: (1 if sur1[cur_m[k]] >= 5 else 0, sur1[cur_m[k]], -int(k)),
                            reverse=True,
                        )
                    )
                if sur2[need_a] < 0 and sur1[need_a] >= 0:
                    ws2_tr = [k for k in sorted(cur_m, key=int) if k in w2 and cur_m[k] != need_a]
                    donor_cands.extend(
                        sorted(
                            ws2_tr,
                            key=lambda k: (1 if sur2[cur_m[k]] >= 5 else 0, sur2[cur_m[k]], -int(k)),
                            reverse=True,
                        )
                    )
                donor_cands.extend(
                    sorted(
                        [k for k in shared_tr if cur_m[k] != need_a and k not in donor_cands],
                        key=lambda k: (sur_by_attr[cur_m[k]], -int(k)),
                        reverse=True,
                    )
                )
                # First: if `need_a` is stranded on a WS2-only node `bn` (starving Set I!), swap `bn -> "str"`
                # with a shared `"str"` node `k -> need_a` (conserving Set II totals while giving Set I +5 `need_a`!).
                _ws2_need = [n for n in sorted(w2, key=int) if cur_m.get(n) == need_a]
                for bn in _ws2_need:
                    for k in shared_tr:
                        if cur_m[k] != "str":
                            continue
                        trial = {s: dict(m) for s, m in maps_by_snum.items()}
                        trial[snum][bn] = "str"
                        trial[snum][k] = need_a
                        if _transitions_legal(trial):
                            maps_by_snum = trial
                            progressed = True
                            break
                        if snum == 7 and 8 in trial:
                            trial_78 = {s: dict(m) for s, m in trial.items()}
                            if bn in trial_78[8]:
                                trial_78[8][bn] = "str"
                            if k in trial_78[8]:
                                trial_78[8][k] = need_a
                            if _stage_sets_legal(8, trial_78[8]) and _transitions_legal(trial_78):
                                maps_by_snum = trial_78
                                progressed = True
                                break
                    if progressed:
                        break
                if not progressed:
                    for k in donor_cands:
                        trial = {s: dict(m) for s, m in maps_by_snum.items()}
                        trial[snum][k] = need_a
                        if _transitions_legal(trial):
                            maps_by_snum = trial
                            progressed = True
                            break
                        if snum == 7 and 8 in trial and k in trial[8]:
                            trial_f78 = {s: dict(m) for s, m in trial.items()}
                            trial_f78[8][k] = need_a
                            if _stage_sets_legal(8, trial_f78[8]) and _transitions_legal(trial_f78):
                                maps_by_snum = trial_f78
                                progressed = True
                                break
                        # If flipping only `snum` violates transition respec/0-flip limits (e.g. Early -> Mid),
                        # propagate the same attribute choice backwards onto earlier stages sharing `k` (0 flips!),
                        # falling back to propagating onto (7, 8) only if Acts 1-6 cannot spare the attribute.
                        trial_prop = {s: dict(m) for s, m in maps_by_snum.items()}
                        for s_prev in snums:
                            if s_prev <= snum and k in trial_prop[s_prev]:
                                trial_prop[s_prev][k] = need_a
                        if all(
                            _stage_sets_legal(sp, trial_prop[sp]) for sp in snums if sp < snum
                        ) and _transitions_legal(trial_prop):
                            maps_by_snum = trial_prop
                            progressed = True
                            break
                        if snum == 8 and 7 in maps_by_snum and k in maps_by_snum[7]:
                            trial_78 = {s: dict(m) for s, m in maps_by_snum.items()}
                            trial_78[7][k] = need_a
                            trial_78[8][k] = need_a
                            if _stage_sets_legal(7, trial_78[7]) and _transitions_legal(trial_78):
                                maps_by_snum = trial_78
                                progressed = True
                                break
                            # If flipping `k` on Stage 7 drained `old_a`, compensate `old_a` on a surplus Stage-7 node
                            # (or undo an unnecessary Stage 7->8 flip to free flip budget on Stage 8!).
                            old_k7 = maps_by_snum[7][k]
                            for k_u in sorted(set(maps_by_snum[7]) & set(maps_by_snum[8]), key=int):
                                if k_u == k or maps_by_snum[8][k_u] == maps_by_snum[7][k_u]:
                                    continue
                                trial_u = {s: dict(m) for s, m in maps_by_snum.items()}
                                trial_u[8][k] = need_a
                                trial_u[8][k_u] = maps_by_snum[7][k_u]
                                if _transitions_legal(trial_u) and _stage_sets_legal(8, trial_u[8]):
                                    maps_by_snum = trial_u
                                    progressed = True
                                    break
                            if progressed:
                                break
                            for k_c in sorted(maps_by_snum[7], key=int):
                                if k_c == k or maps_by_snum[7][k_c] == old_k7 or k_c in ws2_by_snum.get(7, set()):
                                    continue
                                trial_c = {s: dict(m) for s, m in trial_78.items()}
                                trial_c[7][k_c] = old_k7
                                if _stage_sets_legal(7, trial_c[7]) and _transitions_legal(trial_c):
                                    maps_by_snum = trial_c
                                    progressed = True
                                    break
                            if progressed:
                                break
            else:
                bad_ws2 = [n for n in sorted(w2, key=int) if cur_m.get(n) in ("dex", "int")]
                if bad_ws2:
                    bn = bad_ws2[0]
                    bch = cur_m[bn]
                    for k in shared_tr:
                        if cur_m[k] != "str":
                            continue
                        trial = {s: dict(m) for s, m in maps_by_snum.items()}
                        trial[snum][bn] = "str"
                        trial[snum][k] = bch
                        if _stage_sets_legal(snum, trial[snum]) and _transitions_legal(trial):
                            maps_by_snum = trial
                            progressed = True
                            break
            if not progressed:
                break

        # 2. Reclaim any surplus Dex/Int travel nodes back to "str" (+2 Life/Str) within remaining respec budget!
        for k in sorted(maps_by_snum[snum], key=int):
            if maps_by_snum[snum][k] not in ("dex", "int"):
                continue
            trial = {s: dict(m) for s, m in maps_by_snum.items()}
            trial[snum][k] = "str"
            if _stage_sets_legal(snum, trial[snum]) and _transitions_legal(trial):
                maps_by_snum = trial

    # The optimizer tested these exact choices for sustain. Swapping two
    # attributes can change earlier acts even if final attributes match.
    if preferred_travel:
        _pref_groups = [snums]
        for _cut in (9, 8):
            _sub = [s for s in snums if s <= _cut]
            if _sub and _sub != snums and _sub not in _pref_groups:
                _pref_groups.append(_sub)
        _end_snums_p = [s for s in snums if s >= 7]
        if _end_snums_p and _end_snums_p != snums and _end_snums_p not in _pref_groups:
            _pref_groups.append(_end_snums_p)
        if camp_snums and camp_snums not in _pref_groups:
            _pref_groups.append(camp_snums)
        for stages in _pref_groups:
            if not stages or not all(
                set(input_by_snum[i][1]).intersection(maps_by_snum[i]) <= preferred_travel.get(i, {}).keys()
                for i in stages
            ):
                continue
            trial = {i: dict(m) for i, m in maps_by_snum.items()}
            for i in stages:
                trial[i].update({n: stat for n, stat in preferred_travel.get(i, {}).items() if n in trial[i]})
            if stages == _end_snums_p and 6 in trial and 7 in trial and camp_snums:
                # Align shared campaign travel nodes (Acts 1..6 uniformly, 0 campaign flips) to Early's exact node IDs
                # via attribute-total-preserving swaps first, then minimal legal single-node alignments.
                camp_sh_tr = [
                    n
                    for n in sorted(trial[6], key=int)
                    if n in trial[7] and n not in camp_ws2_union and n not in ws2_by_snum.get(7, set())
                ]
                for _ in range(16):
                    flips_67 = [n for n in camp_sh_tr if trial[6][n] != trial[7][n]]
                    if not flips_67:
                        break
                    swapped_67 = False
                    for i_a, na in enumerate(flips_67):
                        for nb in flips_67[i_a + 1 :]:
                            if trial[6][na] == trial[7][nb] and trial[6][nb] == trial[7][na]:
                                t_sw = {s: dict(m) for s, m in trial.items()}
                                for sc in camp_snums:
                                    if na in t_sw[sc]:
                                        t_sw[sc][na] = trial[7][na]
                                    if nb in t_sw[sc]:
                                        t_sw[sc][nb] = trial[7][nb]
                                if all(_stage_sets_legal(sc, t_sw[sc]) for sc in camp_snums):
                                    trial = t_sw
                                    swapped_67 = True
                                    break
                        if swapped_67:
                            break
                    if not swapped_67:
                        break
            elif stages != snums:
                # Different endgame gear can require a fresh plan. Preserve its
                # totals while aligning shared nodes to the campaign choices.
                for i, j in itertools.pairwise(snums):
                    if j in stages:
                        continue
                    shared = trial[j].keys() - ws1_by_snum[j] - ws2_by_snum[j]
                    for n in sorted(shared & trial[i].keys(), key=int):
                        want = trial[i][n]
                        if trial[j][n] == want:
                            continue
                        donors = [x for x in shared if trial[j][x] == want and trial[i].get(x) != want]
                        if donors:
                            donor = min(donors, key=lambda x: (trial[i].get(x) != trial[j][n], x in trial[i], int(x)))
                            trial[j][donor], trial[j][n] = trial[j][n], want
            if (
                all(set(m.values()) <= {"str", "dex", "int"} for m in trial.values())
                and _transitions_legal(trial)
                and all(_stage_sets_legal(i, trial[i]) for i in snums)
            ):
                maps_by_snum = trial
                break

    # 3. Eliminate unnecessary Act 6 -> Early (stage 6 -> 7) travel flips while keeping Acts 1-6 strictly 0-flip
    #    and preserving Early -> Mid 0-flip legality (first resolve symmetric swaps like dex<->int, then single nodes).
    if 6 in maps_by_snum and 7 in maps_by_snum and camp_snums:
        for _ in range(16):
            t6, t7 = maps_by_snum[6], maps_by_snum[7]
            flips = [k for k in sorted(set(t6) & set(t7), key=int) if t6[k] != t7[k]]
            if not flips:
                break
            progressed_align = False
            # 3a. Symmetric swap pair (a, b): t6[a] == t7[b] and t6[b] == t7[a] -> align uniformly across Acts 1-6.
            for idx_a, ka in enumerate(flips):
                for kb in flips[idx_a + 1 :]:
                    if t6[ka] == t7[kb] and t6[kb] == t7[ka]:
                        trial = {s: dict(m) for s, m in maps_by_snum.items()}
                        for s_i in camp_snums:
                            if ka in trial[s_i]:
                                trial[s_i][ka] = t7[ka]
                            if kb in trial[s_i]:
                                trial[s_i][kb] = t7[kb]
                        if _transitions_legal(trial) and all(_stage_sets_legal(s_i, trial[s_i]) for s_i in camp_snums):
                            maps_by_snum = trial
                            progressed_align = True
                            break
                        # Fallback: swap on Early (and Mid if matching) to match Act 6.
                        trial2 = {s: dict(m) for s, m in maps_by_snum.items()}
                        if ka in trial2[7] and kb in trial2[7]:
                            trial2[7][ka], trial2[7][kb] = t6[ka], t6[kb]
                            if 8 in trial2 and trial2[8].get(ka) == t7[ka] and trial2[8].get(kb) == t7[kb]:
                                trial2[8][ka], trial2[8][kb] = t6[ka], t6[kb]
                            chk_s = [s for s in (7, 8) if s in trial2]
                            if _transitions_legal(trial2) and all(_stage_sets_legal(s_i, trial2[s_i]) for s_i in chk_s):
                                maps_by_snum = trial2
                                progressed_align = True
                                break
                if progressed_align:
                    break
            if progressed_align:
                continue
            # 3b. Single remaining flip: try aligning uniformly across Acts 1-6 to Early (only if it does not
            #     worsen 0-gear campaign shortfalls!), else Early(+Mid) to Act 6.
            cur_0g_3b = _camp_0gear_shortfall(maps_by_snum)
            for k in flips:
                trial = {s: dict(m) for s, m in maps_by_snum.items()}
                for s_i in camp_snums:
                    if k in trial[s_i]:
                        trial[s_i][k] = t7[k]
                if (
                    _transitions_legal(trial)
                    and all(_stage_sets_legal(s_i, trial[s_i]) for s_i in camp_snums)
                    and _camp_0gear_shortfall(trial) <= cur_0g_3b
                ):
                    maps_by_snum = trial
                    progressed_align = True
                    break
                trial2 = {s: dict(m) for s, m in maps_by_snum.items()}
                trial2[7][k] = t6[k]
                if 8 in trial2 and trial2[8].get(k) == t7[k]:
                    trial2[8][k] = t6[k]
                chk_s = [s for s in (7, 8) if s in trial2]
                if _transitions_legal(trial2) and all(_stage_sets_legal(s_i, trial2[s_i]) for s_i in chk_s):
                    maps_by_snum = trial2
                    progressed_align = True
                    break
            if not progressed_align:
                break

    # 3c. Eliminate unnecessary Early -> Mid (stage 7 -> 8) travel flips while keeping Acts 1-6 -> Early 0-flip!
    if 7 in maps_by_snum and 8 in maps_by_snum:
        pre_mid_snums = [s for s in snums if s <= 7]
        for _ in range(16):
            t7, t8 = maps_by_snum[7], maps_by_snum[8]
            flips_78 = [k for k in sorted(set(t7) & set(t8), key=int) if t7[k] != t8[k]]
            if not flips_78:
                break
            progressed_78 = False
            for idx_a, ka in enumerate(flips_78):
                for kb in flips_78[idx_a + 1 :]:
                    if t7[ka] == t8[kb] and t7[kb] == t8[ka]:
                        trial = {s: dict(m) for s, m in maps_by_snum.items()}
                        for s_i in pre_mid_snums:
                            if ka in trial[s_i]:
                                trial[s_i][ka] = t8[ka]
                            if kb in trial[s_i]:
                                trial[s_i][kb] = t8[kb]
                        if _transitions_legal(trial) and all(
                            _stage_sets_legal(s_i, trial[s_i]) for s_i in pre_mid_snums
                        ):
                            maps_by_snum = trial
                            progressed_78 = True
                            break
                if progressed_78:
                    break
            if progressed_78:
                continue
            for k in flips_78:
                # Option A: align Mid to Early (zero change to Acts 1-7).
                trial_m = {s: dict(m) for s, m in maps_by_snum.items()}
                trial_m[8][k] = t7[k]
                if _transitions_legal(trial_m) and _stage_sets_legal(8, trial_m[8]):
                    maps_by_snum = trial_m
                    progressed_78 = True
                    break
                # Option B: propagate Mid's requirement backward uniformly across Acts 1-7 (0 flips everywhere!).
                trial_p = {s: dict(m) for s, m in maps_by_snum.items()}
                for s_i in pre_mid_snums:
                    if k in trial_p[s_i]:
                        trial_p[s_i][k] = t8[k]
                if _transitions_legal(trial_p) and all(_stage_sets_legal(s_i, trial_p[s_i]) for s_i in pre_mid_snums):
                    maps_by_snum = trial_p
                    progressed_78 = True
                    break
            if not progressed_78:
                break

    # 3c1. Guarantee Weapon Set III (e.g. Dual Greentusk Engage + active Berserk/Herald of Blood) meets its shared
    #      Str/Dex/Int requirements (e.g. Late WS3 144 -> 149 >= 147 Str for Berserk Lv19) by shifting a shared non-Str
    #      travel node to Str paired with WS2/WS1-only Str->Dex/Int compensation, preserving 0 flips with earlier acts!
    for s_w3 in sorted(ws3_reqs):
        if s_w3 not in maps_by_snum or _stage_ws3_legal(s_w3, maps_by_snum[s_w3]):
            continue
        w1_3 = ws1_by_snum.get(s_w3, set())
        w2_3 = ws2_by_snum.get(s_w3, set())
        prev_m = maps_by_snum.get(s_w3 - 1, {})
        next_m = maps_by_snum.get(s_w3 + 1, {})
        for _ in range(12):
            if _stage_ws3_legal(s_w3, maps_by_snum[s_w3]):
                break
            cur_3 = maps_by_snum[s_w3]
            shared_non_str = sorted(
                [k for k in cur_3 if k not in w1_3 and k not in w2_3 and cur_3[k] in ("dex", "int")],
                key=lambda k: (1 if k in prev_m else 0, 1 if k in next_m else 0, int(k)),
            )
            ws2_str_nodes = sorted(
                [k for k in w2_3 if cur_3.get(k) == "str"],
                key=lambda k: (1 if k in prev_m else 0, 1 if k in next_m else 0, int(k)),
            )
            ws1_str_nodes = sorted(
                [k for k in w1_3 if cur_3.get(k) == "str"],
                key=lambda k: (1 if k in prev_m else 0, 1 if k in next_m else 0, int(k)),
            )
            repaired_w3 = False
            for k_sh in shared_non_str:
                moved_attr = cur_3[k_sh]
                for k_w2 in ws2_str_nodes:
                    # Try WS2-only compensation first, then WS2 + WS1 compensation if WS1 needed `moved_attr`.
                    for k_w1 in (None, *ws1_str_nodes):
                        trial = {s: dict(m) for s, m in maps_by_snum.items()}
                        trial[s_w3][k_sh] = "str"
                        trial[s_w3][k_w2] = moved_attr
                        if k_w1 is not None:
                            trial[s_w3][k_w1] = moved_attr
                        if _stage_sets_legal(s_w3, trial[s_w3]) and _transitions_legal(trial):
                            maps_by_snum = trial
                            repaired_w3 = True
                            break
                    if repaired_w3:
                        break
                if repaired_w3:
                    break
            if not repaired_w3:
                break

    # 3c2. Eliminate unnecessary Mid -> Late (stage 8 -> 9) travel flips without perturbing Acts 1-8!
    # Uses general count-preserving donor swaps on Stage 9 (resolving 2-cycles, 3-cycles, and Late-only donors)
    # so Late keeps its exact Str/Dex/Int totals while achieving 0 Mid -> Late travel flips.
    if 8 in maps_by_snum and 9 in maps_by_snum:
        w2_9 = ws2_by_snum.get(9, set())
        w1_9 = ws1_by_snum.get(9, set())
        for _ in range(32):
            t8, t9 = maps_by_snum[8], maps_by_snum[9]
            flips_89 = [k for k in sorted(set(t8) & set(t9), key=int) if t8[k] != t9[k]]
            if not flips_89:
                break
            progressed_89 = False
            for k in flips_89:
                want, have = t8[k], t9[k]
                if want in ("dex", "int") and k in w2_9:
                    continue
                donors = [
                    d
                    for d in sorted(t9, key=int)
                    if d != k
                    and t9[d] == want
                    and not (have in ("dex", "int") and d in w2_9)
                    and (d not in t8 or t8[d] != t9[d])
                ]
                donors.sort(
                    key=lambda d: (
                        0 if (d in t8 and t8[d] == have) else (1 if d not in t8 else 2),
                        1 if (d in w1_9 or d in w2_9) else 0,
                        int(d),
                    )
                )
                for d in donors:
                    trial = {s: dict(m) for s, m in maps_by_snum.items()}
                    trial[9][k] = want
                    trial[9][d] = have
                    if (
                        _transitions_legal(trial)
                        and _stage_sets_legal(9, trial[9])
                        and (not _stage_ws3_legal(9, maps_by_snum[9]) or _stage_ws3_legal(9, trial[9]))
                    ):
                        maps_by_snum = trial
                        progressed_89 = True
                        break
                if progressed_89:
                    break
            if progressed_89:
                continue
            for k in flips_89:
                if t8[k] in ("dex", "int") and k in w2_9:
                    # k is a WS2-only travel node in Late (so Late MUST keep k='str'); swap k's dex/int
                    # uniformly across Acts 1..Mid onto a shared 'str' travel node not in Late's WS2!
                    pre_late_snums = [s for s in snums if s <= 8]
                    k_stages = [s for s in pre_late_snums if k in maps_by_snum[s]]
                    want_k = t8[k]
                    w2_pre_union = {n for s in k_stages for n in ws2_by_snum.get(s, set())}
                    w1_pre_union = {n for s in k_stages for n in ws1_by_snum.get(s, set())}
                    pre_donors = [
                        d
                        for d in sorted(t8, key=int)
                        if d != k
                        and d not in w2_9
                        and d not in w2_pre_union
                        and d not in w1_pre_union
                        and not (1 in maps_by_snum and d in maps_by_snum[1] and k not in maps_by_snum[1])
                        and all((k in maps_by_snum[s]) == (d in maps_by_snum[s]) for s in (7, 8) if s in maps_by_snum)
                        and all(d in maps_by_snum[s] and maps_by_snum[s][d] == "str" for s in k_stages)
                        and all(maps_by_snum[s][d] == "str" for s in pre_late_snums if d in maps_by_snum[s])
                    ]
                    pre_donors.sort(key=lambda d: (0 if d not in t9 else (1 if t9.get(d) == want_k else 2), int(d)))
                    swapped_pre = False
                    for d in pre_donors:
                        trial = {s: dict(m) for s, m in maps_by_snum.items()}
                        for s_i in pre_late_snums:
                            if k in trial[s_i]:
                                trial[s_i][k] = "str"
                            if d in trial[s_i]:
                                trial[s_i][d] = want_k
                        if _transitions_legal(trial) and all(
                            _stage_sets_legal(s_i, trial[s_i]) for s_i in pre_late_snums
                        ):
                            # Preserve Early/Mid Str totals (never dip Early Life below floor via Time-Lost/jewel radius!)
                            _str_ok = True
                            for _s_chk in (7, 8):
                                if _s_chk in trial:
                                    _, _an_c, _, _, _, _gs_c, _gd_c, _gi_c = input_by_snum[_s_chk]
                                    _jl_c, _jd_c, _ja_c = extras.get(_s_chk, (None, None, None))
                                    _, _s_old, _, _ = eval_stage_attrs(
                                        _an_c,
                                        maps_by_snum[_s_chk],
                                        _gs_c,
                                        _gd_c,
                                        _gi_c,
                                        jewel_loadout=_jl_c,
                                        disconnected_nodes=_jd_c,
                                        amulet_anoint=_ja_c,
                                    )
                                    _, _s_new, _, _ = eval_stage_attrs(
                                        _an_c,
                                        trial[_s_chk],
                                        _gs_c,
                                        _gd_c,
                                        _gi_c,
                                        jewel_loadout=_jl_c,
                                        disconnected_nodes=_jd_c,
                                        amulet_anoint=_ja_c,
                                    )
                                    if _s_new < _s_old:
                                        _str_ok = False
                                        break
                            if not _str_ok:
                                continue
                            maps_by_snum = trial
                            progressed_89 = True
                            swapped_pre = True
                            break
                    if swapped_pre:
                        break
                    continue
                trial = {s: dict(m) for s, m in maps_by_snum.items()}
                trial[9][k] = t8[k]
                if (
                    _transitions_legal(trial)
                    and _stage_sets_legal(9, trial[9])
                    and (not _stage_ws3_legal(9, maps_by_snum[9]) or _stage_ws3_legal(9, trial[9]))
                ):
                    maps_by_snum = trial
                    progressed_89 = True
                    break
            if not progressed_89:
                break

    # 3d. Eliminate unnecessary Late -> Chase (stage 9 -> 10) travel flips without perturbing Acts 1-9!
    if 9 in maps_by_snum and 10 in maps_by_snum:
        w2_10 = ws2_by_snum.get(10, set())
        w1_10 = ws1_by_snum.get(10, set())
        t8_pin = maps_by_snum.get(8, {})
        for _ in range(32):
            t9, t10 = maps_by_snum[9], maps_by_snum[10]
            flips_910 = [k for k in sorted(set(t9) & set(t10), key=int) if t9[k] != t10[k]]
            if not flips_910:
                break
            progressed_910 = False
            # Count-preserving donor swap on Stage 10 (resolves 2-cycles, 3-cycles, and Chase-only donors; 0 change to Late!)
            for k in flips_910:
                want, have = t9[k], t10[k]
                if want in ("dex", "int") and k in w2_10:
                    continue
                donors = [
                    d
                    for d in sorted(t10, key=int)
                    if d != k
                    and t10[d] == want
                    and not (have in ("dex", "int") and d in w2_10)
                    and (d not in t9 or t9[d] != t10[d])
                ]
                donors.sort(
                    key=lambda d: (
                        0 if (d in t9 and t9[d] == have) else (1 if d not in t9 else 2),
                        1 if (d in w1_10 or d in w2_10) else 0,
                        int(d),
                    )
                )
                for d in donors:
                    trial = {s: dict(m) for s, m in maps_by_snum.items()}
                    trial[10][k] = want
                    trial[10][d] = have
                    if _transitions_legal(trial) and _stage_sets_legal(10, trial[10]):
                        maps_by_snum = trial
                        progressed_910 = True
                        break
                if progressed_910:
                    break
            if progressed_910:
                continue
            for k in flips_910:
                # Option 0: when Late holds a non-STR node on a shared Late∩Chase node that Chase wants as STR,
                # try a count-preserving donor swap on Late (moving Late's dex/int onto a Late-only STR node with
                # the same WS membership) so neither Late's totals nor Chase's STR/Life are harmed!
                if t9[k] in ("dex", "int") and t10[k] == "str" and not (k in t8_pin and t8_pin[k] == t9[k]):
                    w2_9 = ws2_by_snum.get(9, set())
                    w1_9 = ws1_by_snum.get(9, set())
                    k_in_w2 = k in w2_9
                    k_in_w1 = k in w1_9
                    late_donors = [
                        d
                        for d in sorted(t9, key=int)
                        if d != k
                        and d not in t10
                        and t9[d] == "str"
                        and (d in w2_9) == k_in_w2
                        and (d in w1_9) == k_in_w1
                        and not (d in t8_pin and t8_pin[d] == "str")
                    ]
                    swapped_l = False
                    for d in late_donors:
                        trial_l9 = {s: dict(m) for s, m in maps_by_snum.items()}
                        trial_l9[9][k] = "str"
                        trial_l9[9][d] = t9[k]
                        if _transitions_legal(trial_l9) and _stage_sets_legal(9, trial_l9[9]):
                            maps_by_snum = trial_l9
                            progressed_910 = True
                            swapped_l = True
                            break
                    if swapped_l:
                        break
                # Option 0b: if `k` is pinned across Mid->Late AND also appears in Chase as STR, swap `k` uniformly
                # across Acts 1..Late onto a shared STR node NOT in Chase (keeps 0 flips across ALL 9 transitions!).
                if t9[k] in ("dex", "int") and t10[k] == "str" and (k in t8_pin and t8_pin[k] == t9[k]):
                    pre_c_snums = [s for s in snums if s <= 9]
                    k_st = [s for s in pre_c_snums if k in maps_by_snum[s]]
                    want_k = t9[k]
                    w2_all_pre = {n for s in k_st for n in ws2_by_snum.get(s, set())}
                    w1_all_pre = {n for s in k_st for n in ws1_by_snum.get(s, set())}
                    uni_donors = [
                        d
                        for d in sorted(t9, key=int)
                        if d != k
                        and d not in t10
                        and d not in w2_all_pre
                        and d not in w1_all_pre
                        and all(
                            (k in maps_by_snum[s]) == (d in maps_by_snum[s]) for s in (7, 8, 9) if s in maps_by_snum
                        )
                        and all(d in maps_by_snum[s] and maps_by_snum[s][d] == "str" for s in k_st)
                        and all(maps_by_snum[s][d] == "str" for s in pre_c_snums if d in maps_by_snum[s])
                    ]
                    swapped_u = False
                    for d in uni_donors:
                        trial_u = {s: dict(m) for s, m in maps_by_snum.items()}
                        for s_i in pre_c_snums:
                            if k in trial_u[s_i]:
                                trial_u[s_i][k] = "str"
                            if d in trial_u[s_i]:
                                trial_u[s_i][d] = want_k
                        if (
                            _transitions_legal(trial_u)
                            and all(_stage_sets_legal(s_i, trial_u[s_i]) for s_i in pre_c_snums)
                            and (not _stage_ws3_legal(9, maps_by_snum[9]) or _stage_ws3_legal(9, trial_u[9]))
                        ):
                            _str_ok_u = True
                            for _s_chk in (7, 8, 9):
                                if _s_chk in trial_u:
                                    _, _an_c, _, _, _, _gs_c, _gd_c, _gi_c = input_by_snum[_s_chk]
                                    _jl_c, _jd_c, _ja_c = extras.get(_s_chk, (None, None, None))
                                    _, _s_old, _, _ = eval_stage_attrs(
                                        _an_c,
                                        maps_by_snum[_s_chk],
                                        _gs_c,
                                        _gd_c,
                                        _gi_c,
                                        jewel_loadout=_jl_c,
                                        disconnected_nodes=_jd_c,
                                        amulet_anoint=_ja_c,
                                    )
                                    _, _s_new, _, _ = eval_stage_attrs(
                                        _an_c,
                                        trial_u[_s_chk],
                                        _gs_c,
                                        _gd_c,
                                        _gi_c,
                                        jewel_loadout=_jl_c,
                                        disconnected_nodes=_jd_c,
                                        amulet_anoint=_ja_c,
                                    )
                                    if _s_new < _s_old:
                                        _str_ok_u = False
                                        break
                            if not _str_ok_u:
                                continue
                            maps_by_snum = trial_u
                            progressed_910 = True
                            swapped_u = True
                            break
                    if swapped_u:
                        break
                # Option A: align Chase to Late (0 change to Late).
                trial_c = {s: dict(m) for s, m in maps_by_snum.items()}
                trial_c[10][k] = t9[k]
                if _transitions_legal(trial_c) and _stage_sets_legal(10, trial_c[10]):
                    maps_by_snum = trial_c
                    progressed_910 = True
                    break
                # Option A2: when Chase holds a required non-STR attr `have` on `k` while Late holds `want`,
                # shift `have` onto a surplus Chase-only STR node `d not in t9` so `k` matches Late with 0 flips!
                if t10[k] in ("dex", "int") and not (t9[k] in ("dex", "int") and k in w2_10):
                    c_str_donors = sorted(
                        [d for d in t10 if d != k and d not in t9 and t10[d] == "str" and d not in w2_10],
                        key=lambda d: (1 if d in w1_10 else 0, int(d)),
                    )
                    swapped_a2 = False
                    for d in c_str_donors:
                        trial_a2 = {s: dict(m) for s, m in maps_by_snum.items()}
                        trial_a2[10][k] = t9[k]
                        trial_a2[10][d] = t10[k]
                        if _transitions_legal(trial_a2) and _stage_sets_legal(10, trial_a2[10]):
                            maps_by_snum = trial_a2
                            progressed_910 = True
                            swapped_a2 = True
                            break
                    if swapped_a2:
                        break
                # Option B: align Late to Chase ONLY if `k` is not pinned by Mid (never re-introduce Mid -> Late flips!).
                if k in t8_pin and t8_pin[k] == t9[k]:
                    continue
                trial_l = {s: dict(m) for s, m in maps_by_snum.items()}
                trial_l[9][k] = t10[k]
                if _transitions_legal(trial_l) and _stage_sets_legal(9, trial_l[9]):
                    maps_by_snum = trial_l
                    progressed_910 = True
                    break
            if not progressed_910:
                break

    # Hard verification: EVERY stage satisfies Set I & Set II reqs AND EVERY transition obeys STAGE_RESPEC_LIMITS!
    for snum in snums:
        _, alloc_nodes, req_s, req_d, req_i, gs, gd, gi = input_by_snum[snum]
        j_load, j_disc, j_anoint = extras.get(snum, (None, None, None))
        _, ts, td, ti = eval_stage_attrs(
            alloc_nodes,
            maps_by_snum[snum],
            gs,
            gd,
            gi,
            jewel_loadout=j_load,
            disconnected_nodes=j_disc,
            amulet_anoint=j_anoint,
        )
        assert ts >= req_s and td >= req_d and ti >= req_i, (
            f"Stage {snum} Set II travel shortfall: got {ts}/{td}/{ti} vs req {req_s}/{req_d}/{req_i}"
        )
        w1, w2 = ws1_by_snum[snum], ws2_by_snum[snum]
        if w1:
            ws1_full = sorted((set(alloc_nodes) - w2) | w1, key=int)
            _, s1, d1, i1 = eval_stage_attrs(
                ws1_full,
                maps_by_snum[snum],
                gs,
                gd,
                gi,
                jewel_loadout=j_load,
                disconnected_nodes=j_disc,
                amulet_anoint=j_anoint,
            )
            assert s1 >= req_s and d1 >= req_d and i1 >= req_i, (
                f"Stage {snum} Set I travel shortfall: got {s1}/{d1}/{i1} vs req {req_s}/{req_d}/{req_i}"
            )
    for idx in range(len(snums) - 1):
        s_a, s_b = snums[idx], snums[idx + 1]
        trans = M.stage_transition_name(_STAGE_LABEL_BY_NUM[s_a], _STAGE_LABEL_BY_NUM[s_b])
        rep = M.measure_stage_respec(
            full_nodes_by_snum[s_a],
            full_nodes_by_snum[s_b],
            maps_by_snum[s_a],
            maps_by_snum[s_b],
        )
        M.assert_stage_respec_legal(trans, rep)
    return maps_by_snum


def build_monotonic_travel_plan(
    stage_inputs: list[tuple[int, list[str], int, int, int, float, float, float]],
    late_nodes: list[str],
    *,
    stage_jewel_extras: dict[int, tuple[Sequence[je.Jewel] | None, Iterable[str] | None, str | None]] | None = None,
    prefer_str_nodes: set[str] | None = None,
) -> dict[str, str]:
    """Delegate monotonic Act 1 -> Late travel attribute planning to `core.progression.plan_stage_travel_attributes`."""
    extras = stage_jewel_extras or {}
    stage_labels = {
        1: "Act 1",
        2: "Act 2",
        3: "Act 3",
        4: "Act 4",
        5: "Act 5",
        6: "Act 6",
        7: "Early",
        8: "Mid",
        9: "Late",
    }
    stage_nodes: dict[str, list[str]] = {}
    stage_reqs: dict[str, tuple[int, int, int]] = {}
    stage_fixed: dict[str, tuple[int, int, int]] = {}
    stage_mults: dict[str, tuple[float, float, float]] = {}
    stage_jewels: dict[str, Sequence[je.Jewel]] = {}
    stage_disc: dict[str, list[str]] = {}
    all_tr_nids: set[str] = set()

    for snum, alloc_nodes, req_s, req_d, req_i, gs, gd, gi in stage_inputs:
        lbl = stage_labels.get(snum, f"Stage {snum}")
        j_load, j_disc, j_anoint = extras.get(snum, (None, None, None))
        tst, tr_nodes, _ = v4.compute_jewel_attr_contributions(
            alloc_nodes,
            v4.duelist_passive_nodes(tuple(ASC_STAGES[8])),
            jewel_loadout=j_load,
            disconnected_nodes=j_disc,
            amulet_anoint=j_anoint,
        )
        all_tr_nids.update(tr_nodes)
        less_attr_m = math.exp(tst.get("less_attr_log", 0.0))
        pm_s = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_str", 0.0)) / 100.0) * less_attr_m)
        pm_d = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_dex", 0.0)) / 100.0) * less_attr_m)
        pm_i = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_int", 0.0)) / 100.0) * less_attr_m)
        stage_nodes[lbl] = list(alloc_nodes)
        stage_reqs[lbl] = (int(req_s), int(req_d), int(req_i))
        stage_fixed[lbl] = (round(tst["str"] + gs), round(tst["dex"] + gd), round(tst["int"] + gi))
        stage_mults[lbl] = (pm_s, pm_d, pm_i)
        if j_load:
            stage_jewels[lbl] = tuple(j_load)
        if j_disc:
            stage_disc[lbl] = [str(n) for n in j_disc]

    lbls = [stage_labels.get(snum, f"Stage {snum}") for snum, *_ in stage_inputs]
    zero_flip_limits = {f"{lbls[i]} → {lbls[i + 1]}": 0 for i in range(len(lbls) - 1)}
    res_plan = PR.plan_stage_travel_attributes(
        stage_nodes,
        stage_reqs,
        travel_node_ids=sorted(all_tr_nids, key=int),
        base_attrs=(11, 11, 7),
        stage_fixed_attrs=stage_fixed,
        stage_attr_mults=stage_mults,
        stage_jewels=stage_jewels or None,
        stage_disconnected_nodes=stage_disc or None,
        default_attr="str",
        attr_safety_buffer=(10, 10, 5),
        surplus_attr_weights=(2.0, 1.0, 0.5),
        respec_limits=zero_flip_limits,
        strict=False,
    )
    # Collapse into a single monotonic map (strictly 0 flips across Act 1..6; respecting respec limits!)
    plan: dict[str, str] = {}
    for snum, *_ in stage_inputs:
        lbl = stage_labels.get(snum, f"Stage {snum}")
        for tnid, ch in res_plan.travel_by_stage.get(lbl, {}).items():
            plan.setdefault(tnid, ch)
    late_j = extras.get(9, (None, None, None))
    _, late_tr, _ = v4.compute_jewel_attr_contributions(
        late_nodes,
        v4.duelist_passive_nodes(tuple(ASC_STAGES[8])),
        jewel_loadout=late_j[0],
        disconnected_nodes=late_j[1],
        amulet_anoint=late_j[2],
    )
    for tnid in sorted(late_tr, key=int):
        plan.setdefault(tnid, "str")
    # Keep Dex/Int travel choices off Weapon-Set-II-only nodes so Set I never loses Dex/Int on swap!
    if prefer_str_nodes:
        stage_sets = [set(an) for _, an, *_ in stage_inputs]
        for bad_n in sorted(prefer_str_nodes, key=int):
            ch = plan.get(bad_n)
            if not ch or ch == "str":
                continue
            bad_stages = {idx for idx, sset in enumerate(stage_sets) if bad_n in sset}
            # Find a shared travel node currently set to "str" that covers all of bad_n's stages
            cands = [
                k
                for k in sorted(plan, key=int)
                if plan[k] == "str" and k not in prefer_str_nodes and all(k in stage_sets[idx] for idx in bad_stages)
            ]
            swapped = False
            for swap_k in cands:
                plan[bad_n], plan[swap_k] = "str", ch
                ok_all = True
                for snum, alloc_nodes, req_s, req_d, req_i, gs, gd, gi in stage_inputs:
                    j_load, j_disc, j_anoint = extras.get(snum, (None, None, None))
                    _, ts, td, ti = eval_stage_attrs(
                        alloc_nodes,
                        plan,
                        gs,
                        gd,
                        gi,
                        jewel_loadout=j_load,
                        disconnected_nodes=j_disc,
                        amulet_anoint=j_anoint,
                    )
                    if ts < req_s or td < req_d or ti < req_i:
                        ok_all = False
                        break
                if ok_all:
                    swapped = True
                    break
                plan[bad_n], plan[swap_k] = ch, "str"
            if not swapped:
                # If `bad_n` is required in Act 1..k, promote one shared endgame `"str"` node to `ch` so Set I stays legal.
                end_sets = [set(an) for snum, an, *_ in stage_inputs if snum >= 7 and bad_n in an]
                promo_cands = [
                    k
                    for k in sorted(plan, key=int)
                    if plan[k] == "str" and k not in prefer_str_nodes and all(k in es for es in end_sets)
                ]
                for promo_k in promo_cands:
                    plan[promo_k] = ch
                    ok_all = True
                    for snum, alloc_nodes, req_s, req_d, req_i, gs, gd, gi in stage_inputs:
                        j_load, j_disc, j_anoint = extras.get(snum, (None, None, None))
                        _, ts, td, ti = eval_stage_attrs(
                            alloc_nodes,
                            plan,
                            gs,
                            gd,
                            gi,
                            jewel_loadout=j_load,
                            disconnected_nodes=j_disc,
                            amulet_anoint=j_anoint,
                        )
                        if ts < req_s or td < req_d or ti < req_i:
                            ok_all = False
                            break
                    if ok_all:
                        break
                    plan[promo_k] = "str"
    # Verify final travel plan satisfies EVERY stage requirement with 0 flips!
    for snum, alloc_nodes, req_s, req_d, req_i, gs, gd, gi in stage_inputs:
        j_load, j_disc, j_anoint = extras.get(snum, (None, None, None))
        _, ts, td, ti = eval_stage_attrs(
            alloc_nodes, plan, gs, gd, gi, jewel_loadout=j_load, disconnected_nodes=j_disc, amulet_anoint=j_anoint
        )
        assert ts >= req_s and td >= req_d and ti >= req_i, (
            f"Stage {snum} travel shortfall: got {ts}/{td}/{ti} vs req {req_s}/{req_d}/{req_i}"
        )
    return plan


# ---------------------------------------------------------------------------
# Skill Bar & Official zh-TW Localization
# ---------------------------------------------------------------------------


def stage_skill_bar(
    stage_num: int,
    end_result: dict | None = None,
    campaign_stage: dict | None = None,
) -> list[tuple[str, list[str], str]]:
    """Level-legal, Support-Tier-legal, Spirit-legal, Attribute-legal skill bars across all 10 MAA stages."""
    if stage_num <= 6 and isinstance(campaign_stage, dict) and campaign_stage.get("skill_setup"):
        ss = campaign_stage["skill_setup"]
        out_c: list[tuple[str, list[str], str]] = []
        entries: list[tuple[str, list[str]]] = [
            (str(ss["main_boss"][0]), list(ss["main_boss"][1])),
            (str(ss["main_clear"][0]), list(ss["main_clear"][1])),
            (str(ss["dash"][0]), list(ss["dash"][1])),
        ] + [(str(sk), list(sl)) for sk, sl in ss.get("buffs", ())]
        _c_by_sk = {sk_nm: sup_l for sk_nm, sup_l in entries}
        mark_cap = _stage_level_caps(stage_num)["Sniper's Mark"]
        _c_wc_cf2 = "Combo Finisher II" in _c_by_sk.get("Worldcutter", ())
        _c_wc_parts: list[str] = []
        if _c_wc_cf2 and "Cyclone" in _c_by_sk:
            _c_wc_parts.append("旋風斬疊滿 8 連擊")
        if "Sand Scour" in _c_by_sk and not ss.get("mark_mapping_only"):
            _c_wc_parts.append("沙塵斬")
        if "Infernal Cry" in _c_by_sk:
            _c_wc_parts.append("煉獄戰吼")
        _c_wc_note = (
            (
                f"{_CLR_WS2}{{打王終結（章節免連擊）：}}王停手空檔{' → '.join(_c_wc_parts)}後蓄滿三段釋放，危險先翻滾取消。"
                if (stage_num in (5, 6) and not _c_wc_cf2)
                else f"{_CLR_WS2}{{打王終結：}}{' → '.join(_c_wc_parts)}後施放爆發。"
            )
            if _c_wc_parts
            else f"{_CLR_WS2}{{打王終結：}}免疊連擊，趁空檔蓄滿三段釋放，危險先翻滾取消。"
        )
        _c_cyc_note = (
            f"{_CLR_SHARED}{{清怪／疊連擊：}}刷圖按住清怪，王戰疊 8 連擊並拔穿刺。"
            if _c_wc_cf2
            else f"{_CLR_SHARED}{{主要清怪：}}刷圖按住旋轉清怪。"
        )
        _c_ready_cs = bool(ss.get("ready_stance_chain", False))
        berserk_res = 30 + sum(GEM_INFO[sn]["add_res"] for sn in _c_by_sk.get("Berserk", ()))
        attr_res = 30 + sum(GEM_INFO[sn]["add_res"] for sn in _c_by_sk.get("Attrition", ()))
        wd_res = 30 + sum(GEM_INFO[sn]["add_res"] for sn in _c_by_sk.get("Wind Dancer", ()))
        je_res = 30 + sum(GEM_INFO[sn]["add_res"] for sn in _c_by_sk.get("Jagged Edge", ()))
        cf_res = 30 + sum(GEM_INFO[sn]["add_res"] for sn in _c_by_sk.get("Combat Frenzy", ()))
        cr_res = 30 + sum(GEM_INFO[sn]["add_res"] for sn in _c_by_sk.get("Charge Regulation", ()))
        _c_boss_zh = (
            "滅世天切"
            if "Worldcutter" in _c_by_sk
            else ("裂地刺穿" if "Perforate" in _c_by_sk else ("充能斬" if "Charged Slash" in _c_by_sk else "打王主力"))
        )
        _c_cf_pin_src = (
            "旋風斬"
            if "Pin" in _c_by_sk.get("Cyclone", ())
            else ("風切突刺" if "Pin" in _c_by_sk.get("Rending Dash", ()) else "物理攻擊")
        )
        note_map = {
            "Worldcutter": _c_wc_note,
            "Perforate": f"{_CLR_WS2}{{打王主力：}}接在煉獄戰吼後打出流血鑽擊爆發。",
            "Blade Plunge": f"{_CLR_WS2}{{埋劍爆發：}}插入地面生成裂縫並引爆充能埋劍。",
            "Cyclone": _c_cyc_note,
            "Charged Slash": (
                f"{_CLR_WS1}{{清怪主力：}}小怪群可直接放充能斬；大群按住浴血之刃進準備姿態再放，射出 5 道連鎖投射物。"
                if _c_ready_cs
                else f"{_CLR_WS1}{{清怪主力：}}直接向前揮砍清怪，無需進準備姿態。"
            ),
            "Sword Slash": f"{_CLR_SHARED}{{0 魔力普攻：}}缺魔或空檔時按住普攻補刀。",
            "Rending Dash": (
                f"{_CLR_WS1}{{14 等解鎖位移：}}14 等起裝備風切突刺趕路與穿怪銜接，不必刻意搶尾刀。"
                if stage_num == 1
                else (
                    f"{_CLR_WS1}{{位移＋釘身回球：}}冷卻好即穿怪觸發釘身與戰鬥狂怒回球。"
                    if (
                        "Combat Frenzy" in _c_by_sk
                        and "Pin" in _c_by_sk.get("Rending Dash", ())
                        and "Pin" not in _c_by_sk.get("Cyclone", ())
                    )
                    else (
                        f"{_CLR_WS1}{{位移趕路：}}突刺趕路，冷卻時接浴血之刃→充能斬。"
                        if (stage_num == 2 and "Charged Slash" in _c_by_sk)
                        else f"{_CLR_WS1}{{位移：}}趕路與穿怪銜接，不必刻意搶尾刀。"
                    )
                )
            ),
            "Bloodied Blade": (
                f"{_CLR_SHARED}{{血腥姿態：}}消狂怒球按住進血腥姿態，強化旋風斬 6 秒血波。"
                if "Cyclone" in _c_by_sk
                else (
                    f"{_CLR_SHARED}{{準備姿態：}}按住進準備姿態銜接充能斬連鎖投射物。"
                    if _c_ready_cs
                    else f"{_CLR_WS2}{{準備姿態：}}視王戰空檔補準備姿態與盛怒。"
                )
            ),
            "Sand Scour": f"{_CLR_SHARED}{{沙戮姿態：}}消狂怒球召喚沙盤。",
            "Blood Rage": (
                f"{_CLR_GOLD}{{0 精魂回球：}}消耗盛怒立即換狂怒球，穩定開姿態或風切居合。"
                if "Slicing Winds" in _c_by_sk
                else f"{_CLR_GOLD}{{0 精魂回球：}}消耗盛怒立即換狂怒球，穩定啟動姿態。"
            ),
            "Blade Conduit": (
                f"{_CLR_SHARED}{{感電地面：}}腳下鋪 4 秒感電地面，給旋風斬 +50% 額外閃電傷並感電。"
                if "Cyclone" in _c_by_sk
                else f"{_CLR_SHARED}{{感電地面：}}腳下鋪 4 秒感電地面穩定感電增傷。"
            ),
            "Slicing Winds": f"{_CLR_SHARED}{{風刃增益：}}消狂怒球令劍擊附帶風波與風刃爆發。",
            "Infernal Cry": f"{_CLR_WS2}{{打王賦能：}}強化{_c_boss_zh}並附加火焰傷害。",
            "Sandblast": (
                f"{_CLR_WS1}{{套裝 I 100 榮耀清怪：}}清圖滿榮耀召喚環繞沙盤持續輸出（打王不施放，不搶天切蓄力）。"
                if bool(ss.get("sandblast_mapping_only", False))
                else f"{_CLR_WS2}{{100 榮耀：}}滿榮耀召喚環繞沙盤持續輸出（運作期間不累積榮耀）。"
            ),
            "Sniper's Mark": (
                f"{_CLR_WS2}{{印記回球（上限 {mark_cap} 級，控敏捷）：}}"
                + (
                    "標記耐打怪，旋風斬暴擊消耗印記即獲狂怒球。"
                    if "Cyclone" in _c_by_sk
                    else "標記耐打怪，暴擊消耗印記即獲狂怒球。"
                )
            ),
            "Combat Frenzy": f"{_CLR_GOLD}{{{cf_res} 精魂：}}搭配{_c_cf_pin_src}釘身輔助，清怪釘身自動獲狂怒球。",
            "Attrition": f"{_CLR_GOLD}{{{attr_res} 精魂：}}對稀有／傳奇隨時間累加擊中傷害，長戰斬殺。",
            "Wind Dancer": f"{_CLR_GOLD}{{{wd_res} 精魂：}}疊層提高閃避值，受擊反擊周圍敵人。",
            "Jagged Edge": f"{_CLR_GOLD}{{{je_res} 精魂：}}拔穿刺時覆蓋武器碎片，加近戰物理傷害。",
            "Charge Regulation": f"{_CLR_GOLD}{{{cr_res} 精魂：}}週期消狂怒球換高額技能速度。",
            "Herald of Blood": f"{_CLR_GOLD}{{30 精魂：}}引爆流血目標清怪（單次失血爆炸，不會連鎖）。",
            "Herald of Ash": f"{_CLR_GOLD}{{30 精魂：}}擊殺溢傷點燃周圍怪群加速清圖。",
            "War Banner": f"{_CLR_GOLD}{{30 精魂：}}滿 100 榮耀插旗，+25% 更多攻擊傷害、提高 25% 攻擊速度、提高 50% 命中值。",
            "Berserk": f"{_CLR_GOLD}{{{berserk_res} 精魂：}}強化盛怒增傷。{_CLR_WARN}{{注意：}}未流失盛怒時每層盛怒每秒流失 0.1% 生命。",
        }
        seen_sk: dict[str, list[str]] = {}
        for sk_nm, sup_l in entries:
            if sk_nm in seen_sk:
                assert seen_sk[sk_nm] == sup_l, (
                    f"Stage {stage_num} duplicate skill {sk_nm} has divergent supports: {seen_sk[sk_nm]} vs {sup_l}"
                )
                continue
            seen_sk[sk_nm] = list(sup_l)
            out_c.append((sk_nm, sup_l, note_map.get(sk_nm, "<orange>{章節核心技能。}")))
        return out_c
    if stage_num == 1:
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
                "<orange>{30 精魂：}打王滿 100 榮耀插旗，獲得 +25% 更多攻擊傷害、提高 25% 攻擊速度與提高 50% 命中值。",
            ),
        ]
    if stage_num == 2:
        return [
            (
                "Perforate",
                ["Brutality II", "Rapid Attacks I", "Efficiency I"],
                "<orange>{主要打王技（沿用到 41 等換滅世天切）：}先放浴血之刃再放煉獄戰吼 → 裂地刺穿直出最終鑽擊＋血波浪。",
            ),
            (
                "Cyclone",
                ["Efficiency I", "Momentum"],
                "<green>{清怪與拔穿刺：}按住旋轉清怪；打王僅在裂地刺穿後輕轉半秒抽出惡意穿刺。",
            ),
            (
                "Bloodied Blade",
                ["Rage I", "Rapid Attacks I"],
                "<orange>{血腥姿態與盛怒：}消耗狂怒球進入血腥姿態，強化裂地刺穿與旋風斬。",
            ),
            (
                "Charged Slash",
                ["Lightning Attunement", "Rapid Attacks I"],
                "<green>{前期清怪與感電：}解鎖旋風斬前清怪；打王輕點補感電。",
            ),
            (
                "Infernal Cry",
                ["Raging Cry", "Tireless"],
                "<rgb(110, 195, 255)>{打王賦能：}浴血之刃後施放，套裝 II 惡意附加大量穿刺。",
            ),
            (
                "Rending Dash",
                ["Efficiency I", "Rapid Attacks I"],
                "<green>{位移清怪與狂怒球：}綁套裝 I 吃「武器專精：毀滅」擊殺 +1 榮耀。",
            ),
            (
                "Herald of Blood",
                ["Magnified Area I", "Brutality II"],
                "<orange>{30 精魂：}引爆流血敵人清怪（單次失血爆炸，不會自我連鎖）。",
            ),
        ]
    if stage_num == 3:
        return [
            (
                "Worldcutter",
                ["Brutality II", "Close Combat I", "Efficiency I"],
                "<orange>{41 等起打王終結技：}不串連擊終結 II，貼王直接蓄滿釋放，不用等連擊。",
            ),
            (
                "Perforate",
                ["Close Combat I", "Brutality II", "Rapid Attacks I"],
                "<orange>{41 等前主打王技：}41 等直接 1 換 1 替換成滅世天切。",
            ),
            (
                "Cyclone",
                ["Magnified Area II", "Efficiency I", "Momentum"],
                "<green>{主要清怪與拔穿刺：}按住旋轉清怪，王戰輕轉抽出滅世天切穿刺。",
            ),
            (
                "Bloodied Blade",
                ["Rapid Attacks I", "Efficiency I"],
                "<orange>{血腥姿態：}按住進入血腥姿態，維持旋風斬血波浪。",
            ),
            (
                "Sand Scour",
                ["Rapid Attacks I", "Efficiency I"],
                "<rgb(110, 195, 255)>{沙戮姿態：}蓄力滅世天切前按住進入沙戮姿態，放出 3 個沙盤。",
            ),
            ("Rending Dash", ["Efficiency I", "Rapid Attacks I"], "<green>{位移清怪：}綁套裝 I 吃毀滅擊殺 +1 榮耀。"),
            (
                "Infernal Cry",
                ["Cooldown Recovery I", "Efficiency I"],
                "<orange>{打王賦能：}在沙塵斬後放給滅世天切，串效率 I 省魔。",
            ),
            (
                "Herald of Blood",
                ["Magnified Area II", "Brutality II"],
                "<orange>{30 精魂：}引爆競技場之血與浴血之刃造成的失血爆炸。",
            ),
            (
                "War Banner",
                ["Prolonged Duration II", "Magnified Area I"],
                "<rgb(110, 195, 255)>{30 精魂：}滿 100 榮耀插旗，獲得 +25% 更多攻擊傷害、提高 25% 攻擊速度與提高 50% 命中值。",
            ),
        ]
    if stage_num == 4:
        return [
            (
                "Worldcutter",
                ["Burgeon II", "Brutality II", "Heavy Swing", "Efficiency II"],
                "<orange>{打王終結技（4 輔助）：}狙擊者印記 → 沙塵斬 → 煉獄戰吼 → 滅世天切（無連擊等待）。",
            ),
            (
                "Cyclone",
                ["Magnified Area II", "Efficiency II", "Momentum"],
                "<green>{清怪與拔穿刺（兩套皆開）：}刷圖套裝 I 清怪；王戰輕轉抽出穿刺。",
            ),
            (
                "Bloodied Blade",
                ["Rapid Attacks I", "Efficiency II"],
                "<orange>{血腥姿態：}防禦架勢每 4 秒偏斜給狂怒球，維持姿態。",
            ),
            (
                "Sand Scour",
                ["Rapid Attacks I", "Efficiency II"],
                "<rgb(110, 195, 255)>{沙戮姿態：}滅世天切蓄力前施放。",
            ),
            ("Rending Dash", ["Efficiency II", "Rapid Attacks I"], "<green>{位移清怪：}綁套裝 I 吃毀滅擊殺 +1 榮耀。"),
            (
                "Infernal Cry",
                ["Cooldown Recovery II", "Efficiency II"],
                "<orange>{打王賦能：}觸發惡意穿刺與額外火焰傷害。",
            ),
            ("Sandblast", ["Close Combat I", "Brutality II"], "<orange>{100 榮耀技能：}滿 100 榮耀召喚環繞沙盤。"),
            (
                "Sniper's Mark",
                ["Cooldown Recovery II", "Efficiency II"],
                "<rgb(110, 195, 255)>{打王印記（上限 8 等）：}暴擊獲高暴傷與 3 顆狂怒球。",
            ),
            ("Herald of Blood", ["Magnified Area II", "Brutality II"], "<orange>{30 精魂：}引爆敵人失血清怪。"),
            (
                "War Banner",
                ["Prolonged Duration II", "Magnified Area II"],
                "<rgb(110, 195, 255)>{30 精魂：}滿 100 榮耀插旗，獲得 +25% 更多攻擊傷害、提高 25% 攻擊速度與提高 50% 命中值。",
            ),
        ]
    if stage_num in (5, 6):
        sm_cap = "上限 9 等（57 敏捷）" if stage_num == 5 else "上限 10 等（65 敏捷）"
        return [
            (
                "Worldcutter",
                ["Burgeon II", "Brutality II", "Close Combat II", "Efficiency II"],
                "<orange>{打王終結技（4 輔助）：}不串連擊終結 II，貼王施放吃滿近身戰 II。",
            ),
            (
                "Cyclone",
                ["Magnified Area II", "Efficiency II", "Rage III", "Momentum"],
                "<green>{主要清怪與疊怒：}盛怒 III 邊轉邊疊盛怒並抽出惡意穿刺。",
            ),
            (
                "Bloodied Blade",
                ["Rapid Attacks II", "Efficiency II"],
                "<orange>{血腥姿態：}每 6 秒補一次，維持旋風斬血波浪。",
            ),
            ("Sand Scour", ["Rapid Attacks II", "Heft"], "<rgb(110, 195, 255)>{沙戮姿態：}滅世天切蓄力前施放。"),
            ("Rending Dash", ["Efficiency II", "Rapid Attacks II"], "<green>{位移清怪：}綁套裝 I 吃毀滅擊殺 +1 榮耀。"),
            (
                "Infernal Cry",
                ["Cooldown Recovery II", "Efficiency II"],
                "<orange>{打王賦能：}觸發惡意穿刺與額外火焰傷害。",
            ),
            ("Sandblast", ["Close Combat II", "Heft"], "<orange>{100 榮耀技能：}滿 100 榮耀召喚環繞沙盤。"),
            (
                "Sniper's Mark",
                ["Cooldown Recovery II", "Efficiency II"],
                f"<rgb(110, 195, 255)>{{打王印記（{sm_cap}）：}}暴擊獲暴傷加成與 3 顆狂怒球。",
            ),
            ("Herald of Blood", ["Magnified Area II", "Brutality II", "Heft"], "<orange>{30 精魂：}引爆敵人失血清怪。"),
            (
                "War Banner",
                ["Prolonged Duration II", "Magnified Area II"],
                "<rgb(110, 195, 255)>{30 精魂：}滿 100 榮耀插旗，獲得 +25% 更多攻擊傷害、提高 25% 攻擊速度與提高 50% 命中值。",
            ),
        ]
    if stage_num == 7:
        ss_map = (end_result.get("searched_supports") or {}) if end_result is not None else {}
        e_wc = list(
            ss_map.get("Worldcutter") or ["Combo Finisher II", "Burgeon II", "Close Combat II", "Heft", "Efficiency II"]
        )
        e_sb = list(ss_map.get("Sandblast") or ["Close Combat II", "Heft", "Magnified Area II"])
        e_bb = list(ss_map.get("Bloodied Blade") or ["Rapid Attacks II", "Efficiency II"])
        e_ss = list(ss_map.get("Sand Scour") or ["Rapid Attacks II", "Efficiency II"])
        e_wb = list(ss_map.get("War Banner") or ["Prolonged Duration I", "Magnified Area II"])
        e_cyc = list(
            ss_map.get("Cyclone")
            or (end_result.get("cyc_supports") if end_result else None)
            or ["Magnified Area II", "Momentum", "Efficiency II", "Rage III"]
        )
        e_icry = list(
            ss_map.get("Infernal Cry")
            or (end_result.get("icry_supports") if end_result else None)
            or ["Cooldown Recovery II", "Efficiency II"]
        )
        e_rd = list(
            ss_map.get("Rending Dash")
            or (end_result.get("rd_supports") if end_result else None)
            or ["Efficiency II", "Rapid Attacks II"]
        )
        e_smark = list(
            ss_map.get("Sniper's Mark")
            or (end_result.get("smark_supports") if end_result else None)
            or ["Cooldown Recovery II", "Efficiency II"]
        )
        e_clr_ws1 = bool(end_result.get("clear_cyclone_ws1", False)) if end_result is not None else False
        e_map_stance = (
            str(
                (end_result.get("clearing") or {}).get("map_stance_mode")
                or (end_result.get("manual_actions", {}).get("rotation_flags", {})).get("map_stance_mode")
                or end_result.get("map_stance_mode")
                or "none"
            )
            if end_result is not None
            else "none"
        )
        act_sp_e = set(end_result.get("active_spirit_gems", ())) if end_result is not None else set()
        sp_info_e = end_result.get("spirit", {}) if end_result is not None else {}
        use_prec1_e = bool(sp_info_e.get("use_precision1_on_berserk", False))
        use_clar1_e = bool(sp_info_e.get("use_clarity1", False))
        use_vit1_e = bool(sp_info_e.get("use_vitality1", False))
        use_vit2_e = bool(sp_info_e.get("use_vitality", False))
        hob_sups_e = ["Magnified Area II", "Brutality II", "Heft"]
        if "Maim" in (ss_map.get("Herald of Blood") or ()):
            hob_sups_e.append("Maim")
        if use_vit2_e:
            hob_sups_e.append("Vitality II")
        elif use_vit1_e:
            hob_sups_e.append("Vitality I")
        if use_clar1_e:
            hob_sups_e.append("Clarity I")
        hob_spirit = 30 + sum(GEM_INFO[s]["add_res"] for s in hob_sups_e)
        rot_flags_e = (end_result.get("manual_actions", {}).get("rotation_flags", {})) if end_result is not None else {}
        use_bb_e = bool(rot_flags_e.get("use_bloodied_blade", True))
        use_ss_e = bool(rot_flags_e.get("use_sand_scour", True))
        use_sm_e = bool(rot_flags_e.get("use_smark", True))
        use_sb_e = bool(rot_flags_e.get("use_sandblast", True))
        use_ic_e = bool(rot_flags_e.get("use_icry", True))
        use_bc_e = bool(rot_flags_e.get("use_blade_conduit", False))
        e_bc = list(
            ss_map.get("Blade Conduit")
            or (end_result.get("bc_supports") if end_result else None)
            or ["Cooldown Recovery II", "Rapid Attacks II", "Efficiency II"]
        )
        use_wb_e = ("War Banner" in act_sp_e) if act_sp_e else bool(rot_flags_e.get("use_war_banner", True))
        _e_ws1_m, _ = v4.resolve_weapon_set_masteries(
            (end_result.get("asc_nodes") or ()) if end_result else (), is_maa=True
        )
        _e_clr_mode = str((end_result or {}).get("clear_skill_mode") or "cyclone").strip().lower()
        _e_ws1_m_zh = "毀滅（近戰濺射）" if _e_ws1_m == "32805" else "精確（降移動施放懲罰 20%）"
        _e_wc_has_cf2 = "Combo Finisher II" in e_wc
        _e_wc_has_meg = "Meginord's Pride" in e_wc
        _e_wc_zerphi = (
            f"{_CLR_WARN}{{澤佛伊的惡名：}}需由其他技能耗血 1,000 累積 50 榮耀（不含自身耗血與狂戰）。"
            if "Zerphi's Infamy" in e_wc
            else ""
        )
        _e_cyc_role_zh = (
            "看連擊數滿 8 再放滅世天切並拔出穿刺"
            if _e_wc_has_cf2
            else ("攻擊集滿 30 榮耀並拔出穿刺" if _e_wc_has_meg else "持續輸出並拔出穿刺")
        )
        _e_cyc_note = (
            f"{_CLR_WS2}{{王戰專屬（鎖套裝 II）：}}{_e_cyc_role_zh}（疊連擊切勿切武）。"
            if _e_clr_mode != "cyclone"
            else (
                f"{_CLR_SHARED}{{清怪／王戰銜接：}}刷圖按住旋轉吃套裝 I「{_e_ws1_m_zh}」；王戰鎖套裝 II {_e_cyc_role_zh}。"
                if e_clr_ws1
                else f"{_CLR_SHARED}{{清怪／王戰銜接：}}王戰鎖套裝 II {_e_cyc_role_zh}。"
            )
        )
        _e_wc_rot_zh = (
            "與旋風斬同鎖套裝 II 保 8 連擊後爆發"
            if _e_wc_has_cf2
            else ("以旋風斬與攻擊集滿 30 榮耀後接戰吼爆發" if _e_wc_has_meg else "與旋風斬同鎖套裝 II 接戰吼爆發")
        )
        bar_e: list[tuple[str, list[str], str]] = [
            (
                "Worldcutter",
                e_wc,
                f"{_CLR_WS2}{{打王終結（{len(e_wc)} 輔助）：}}{_e_wc_rot_zh}。{_e_wc_zerphi}",
            ),
            ("Cyclone", e_cyc, _e_cyc_note),
        ]
        if use_bb_e:
            bb_extra_e = []
            if e_map_stance == "blood":
                bb_extra_e.append("清怪獲球按住進血腥姿態，強化旋風斬 6 秒血波")
            else:
                bb_extra_e.append("進血腥姿態維持血波增傷")
            if "Perpetual Charge" in e_bb:
                bb_extra_e.append("串永續充能 25% 不耗球")
            if "Open Wound" in e_bb:
                bb_extra_e.append("串開放性傷口令流血目標承受 +15% 物理傷")
            bar_e.append(
                (
                    "Bloodied Blade",
                    e_bb,
                    f"{_CLR_SHARED if e_map_stance == 'blood' else _CLR_WS2}{{血腥姿態：}}{'；'.join(bb_extra_e)}。",
                )
            )
        if use_ss_e:
            ss_extra_e = []
            if e_map_stance == "sand":
                ss_extra_e.append("清怪獲球按住進沙戮姿態，強化旋風斬 6 秒沙盤")
            else:
                ss_extra_e.append("滅世天切前施放")
            if "Perpetual Charge" in e_ss:
                ss_extra_e.append("串永續充能 25% 不耗球")
            bar_e.append(
                (
                    "Sand Scour",
                    e_ss,
                    f"{_CLR_SHARED if e_map_stance == 'sand' else _CLR_WS2}{{沙戮姿態（3 沙盤）：}}{'；'.join(ss_extra_e)}。",
                )
            )
        bar_e.append(
            (
                "Rending Dash",
                e_rd,
                f"{_CLR_WS1}{{位移清怪＋回球：}}穿怪銜接，斬殺獲狂怒球（普／魔 1、稀有 2）維持循環。"
                if (e_map_stance in ("blood", "sand") or _e_clr_mode == "eviscerate")
                else f"{_CLR_WS1}{{位移清怪：}}快速銜接怪群並切回套裝 I。",
            )
        )
        if use_ic_e:
            bar_e.append(
                (
                    "Infernal Cry",
                    e_icry,
                    f"{_CLR_WS2}{{打王賦能：}}滅世天切前戰吼，冷卻好即放，賦能滅世天切並附額外火焰傷。",
                )
            )
        if use_bc_e:
            bar_e.append(
                (
                    "Blade Conduit",
                    e_bc,
                    f"{_CLR_SHARED}{{9 等感電地面：}}腳下製造 3 公尺感電地面，賦予旋風斬 +50% 額外閃電傷並感電（+20% 易傷）。",
                )
            )
        if use_sb_e:
            bar_e.append(
                (
                    "Sandblast",
                    e_sb,
                    f"{_CLR_WS2}{{100 榮耀：}}滿榮耀召喚環繞沙盤持續輸出（運作期間不累積榮耀）。",
                )
            )
        if use_sm_e:
            _sm_step_e = "再疊 8 連擊" if _e_wc_has_cf2 else ("再以旋風斬集 30 榮耀" if _e_wc_has_meg else "再銜接輸出")
            sm_note_e = (
                f"{_CLR_WS2}{{印記回球（停在 12 等控敏捷）：}}打王第一鍵，施放切套裝 II {_sm_step_e}；暴擊獲球（普 1／稀 2／傳奇 3）"
                + ("，串永恆印記首次觸發不消耗" if "Eternal Mark" in e_smark else "")
                + "。"
            )
            bar_e.append(("Sniper's Mark", e_smark, sm_note_e))
        if "Combat Frenzy" in act_sp_e:
            _ss_e = (end_result.get("searched_supports") or {}) if end_result is not None else {}
            bar_e.append(
                (
                    "Combat Frenzy",
                    list(_ss_e.get("Combat Frenzy") or ("Charge Profusion I",)),
                    f"{_CLR_GOLD}{{30 精魂：}}釘身觸發每 6.1–6.4 秒獲得 1 顆狂怒球。",
                )
            )
        if (not act_sp_e) or ("Herald of Blood" in act_sp_e):
            _hob_vit_txt = (
                "（本體 30＋活力 II 40，每秒回 2% 生命）"
                if use_vit2_e
                else ("（本體 30＋活力 I 20，每秒回 1% 生命）" if use_vit1_e else "")
            )
            bar_e.append(
                (
                    "Herald of Blood",
                    hob_sups_e,
                    f"{_CLR_GOLD}{{{hob_spirit} 精魂{_hob_vit_txt}：}}引爆流血敵人清怪並提升流血幅度，不會連鎖。",
                )
            )
        if use_wb_e:
            bar_e.append(
                (
                    "War Banner",
                    e_wb,
                    f"{_CLR_GOLD}{{27 精魂（20% 品質）：}}滿 100 榮耀插旗，+25% 更多攻擊傷害、提高 25% 攻擊速度、提高 50% 命中值。",
                )
            )
        if "Herald of Ash" in act_sp_e:
            bar_e.append(
                (
                    "Herald of Ash",
                    ["Magnified Area II"],
                    f"{_CLR_GOLD}{{30 精魂：}}擊殺溢傷點燃周圍怪群加速清圖。",
                )
            )
        _append_extra_spirit_and_knight_skills(
            bar_e, act_sp_e, end_result, (end_result.get("searched_supports") or {}) if end_result is not None else {}
        )
        if "Berserk" in act_sp_e:
            max_rage_e = int(end_result["offense"]["max_rage"]) if end_result is not None else 30
            bar_e.append(
                (
                    "Berserk",
                    ["Precision I"] if use_prec1_e else [],
                    f"{_CLR_GOLD}{{{40 if use_prec1_e else 30} 精魂（20% 品質，上限 {max_rage_e} 層盛怒）：}}放大盛怒增傷。{_CLR_WARN}{{注意：}}未流失盛怒時每層盛怒每秒流失 0.1% 生命。",
                )
            )
        return bar_e

    ss_map = (end_result.get("searched_supports") or {}) if end_result is not None else {}
    clr_ws1_end = bool(end_result.get("clear_cyclone_ws1", False)) if end_result is not None else False
    _end_clr_mode = str((end_result or {}).get("clear_skill_mode") or "cyclone").strip().lower()
    _end_ws1_m, _ = v4.resolve_weapon_set_masteries(
        (end_result.get("asc_nodes") or ()) if end_result else (), is_maa=True
    )
    _end_ws1_m_zh = "毀滅（近戰濺射）" if _end_ws1_m == "32805" else "精確（降移動施放懲罰 20%）"
    if stage_num == 8:
        wc_sups = list(
            ss_map.get("Worldcutter") or ["Combo Finisher II", "Burgeon II", "Close Combat II", "Heavy Swing", "Heft"]
        )
        gs_m = (end_result.get("gear_spec") or {}) if end_result is not None else {}
        if gs_m.get("helm_mode") == "blood_price":
            bm_src_zh = "血之代價開啟祭血術後"
        elif gs_m.get("sustain_mode") == "passive_bm":
            bm_src_zh = "點出祭血術後"
        else:
            bm_src_zh = "終局中期"
        wc_note = (
            f"{_CLR_WS2}{{打王終結（{len(wc_sups)} 輔助）：}}{bm_src_zh}配 {len(wc_sups)} 輔助放大物傷並觸發惡意穿刺。"
        )
    elif stage_num == 9:
        wc_sups = list(
            ss_map.get("Worldcutter")
            or ["Combo Finisher II", "Burgeon II", "Close Combat II", "Vorana's Siege", "Atalui's Bloodletting"]
        )
        _z9 = (
            f"{_CLR_WARN}{{澤佛伊的惡名：}}需由其他技能耗血 1,000 累積 50 榮耀（不含自身耗血與狂戰）。"
            if "Zerphi's Infamy" in wc_sups
            else ""
        )
        _wc_rot_9 = (
            "疊滿 8 連擊接戰吼爆發並觸發惡意穿刺"
            if "Combo Finisher II" in wc_sups
            else (
                "以旋風斬等攻擊集滿 30 榮耀接戰吼爆發並觸發惡意穿刺"
                if "Meginord's Pride" in wc_sups
                else "接戰吼爆發並觸發惡意穿刺"
            )
        )
        wc_note = f"{_CLR_WS2}{{打王終結（{len(wc_sups)} 輔助）：}}{_wc_rot_9}。{_z9}"
    else:
        chase_atalui = bool(end_result.get("chase_use_atalui", False)) if end_result is not None else False
        if ss_map.get("Worldcutter"):
            wc_sups = list(ss_map["Worldcutter"])
        elif chase_atalui:
            wc_sups = [
                "Rakiata's Flow",
                "Atalui's Bloodletting",
                "Rigwald's Ferocity",
                "Combo Finisher II",
                "Burgeon II",
            ]
        else:
            wc_sups = ["Rakiata's Flow", "Close Combat II", "Rigwald's Ferocity", "Combo Finisher II", "Burgeon II"]
        _z10 = (
            f"{_CLR_WARN}{{澤佛伊的惡名：}}需由其他技能耗血 1,000 累積 50 榮耀（不含自身耗血與狂戰）。"
            if "Zerphi's Infamy" in wc_sups
            else ""
        )
        _wc_rot_10 = (
            "疊滿 8 連擊接戰吼爆發並觸發惡意穿刺"
            if "Combo Finisher II" in wc_sups
            else (
                "以旋風斬等攻擊集滿 30 榮耀接戰吼爆發並觸發惡意穿刺"
                if "Meginord's Pride" in wc_sups
                else "接戰吼爆發並觸發惡意穿刺"
            )
        )
        wc_note = f"{_CLR_WS2}{{打王終結（21 等 20% 品質，瓦爾腐化）：}}{_wc_rot_10}。{_z10}"

    bb_sups = list(ss_map.get("Bloodied Blade") or ["Rapid Attacks II", "Heft"])
    ss_sups = list(ss_map.get("Sand Scour") or ["Rapid Attacks II", "Heft"])
    sb_sups = list(ss_map.get("Sandblast") or ["Close Combat II", "Heft", "Magnified Area II"])
    wb_sups = list(ss_map.get("War Banner") or ["Prolonged Duration II", "Magnified Area II"])
    cyc_sups = list(
        ss_map.get("Cyclone")
        or (end_result.get("cyc_supports") if end_result else None)
        or ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Heft"]
    )
    icry_sups = list(
        ss_map.get("Infernal Cry")
        or (end_result.get("icry_supports") if end_result else None)
        or ["Cooldown Recovery II", "Tireless"]
    )
    rd_sups = list(
        ss_map.get("Rending Dash")
        or (end_result.get("rd_supports") if end_result else None)
        or ["Rapid Attacks II", "Momentum"]
    )
    smark_sups = list(
        ss_map.get("Sniper's Mark")
        or (end_result.get("smark_supports") if end_result else None)
        or ["Cooldown Recovery II"]
    )
    end_map_stance = (
        str(
            (end_result.get("clearing") or {}).get("map_stance_mode")
            or (end_result.get("manual_actions", {}).get("rotation_flags", {})).get("map_stance_mode")
            or end_result.get("map_stance_mode")
            or "none"
        )
        if end_result is not None
        else "none"
    )

    berserk_max_rage = (
        int(end_result["offense"]["max_rage"]) if (end_result and "max_rage" in end_result.get("offense", {})) else 32
    )
    sp_info = end_result.get("spirit", {}) if end_result is not None else {}
    act_sp_gems = set(end_result.get("active_spirit_gems", ())) if end_result is not None else set()
    include_hob = (not act_sp_gems) or ("Herald of Blood" in act_sp_gems)
    include_berserk = (not act_sp_gems) or ("Berserk" in act_sp_gems)
    include_hoa = "Herald of Ash" in act_sp_gems
    use_prec1 = bool(sp_info.get("use_precision1_on_berserk", int(sp_info.get("total", 100)) >= 97))
    use_clar1 = bool(sp_info.get("use_clarity1", False))
    use_vit1 = bool(sp_info.get("use_vitality1", False))
    use_vit = bool(sp_info.get("use_vitality", False))
    use_cann1 = bool(sp_info.get("use_cannibalism", False))
    hob_sups = ["Magnified Area II", "Brutality II", "Heft"]
    # On the capped tiers, put Vitality on Berserk to save a Perfect
    # Jeweller's Orb. Exodus must be the only support on its host.
    maim = "Maim" in (ss_map.get("Herald of Blood") or ())
    move_vitality = maim and use_vit and include_berserk and not use_prec1 and not ss_map.get("Berserk")
    if maim:
        hob_sups.append("Maim")
    if use_vit and not move_vitality:
        hob_sups.append("Vitality II")
    elif use_vit1:
        hob_sups.append("Vitality I")
    if use_clar1:
        hob_sups.append("Clarity I")
    rot_flags = (end_result.get("manual_actions", {}).get("rotation_flags", {})) if end_result is not None else {}
    use_bb = bool(rot_flags.get("use_bloodied_blade", True))
    use_ss = bool(rot_flags.get("use_sand_scour", True))
    use_sm = bool(rot_flags.get("use_smark", True))
    use_sb = bool(rot_flags.get("use_sandblast", True))
    use_ic = bool(rot_flags.get("use_icry", True))
    use_bc = bool(rot_flags.get("use_blade_conduit", False))
    bc_sups = list(
        ss_map.get("Blade Conduit")
        or (end_result.get("bc_supports") if end_result else None)
        or ["Cooldown Recovery II", "Rapid Attacks II", "Prolonged Duration II"]
    )
    use_wb = ("War Banner" in act_sp_gems) if act_sp_gems else bool(rot_flags.get("use_war_banner", True))
    _wc_has_cf2_end = "Combo Finisher II" in wc_sups
    _wc_has_meg_end = "Meginord's Pride" in wc_sups
    _cyc_boss_role_zh = (
        "看連擊數滿 8 再放滅世天切並拔出穿刺"
        if _wc_has_cf2_end
        else ("攻擊集滿 30 榮耀並拔出穿刺" if _wc_has_meg_end else "持續輸出並拔出穿刺")
    )
    _cyc_end_note = (
        (
            f"{_CLR_WS2}{{王戰專屬（僅套裝 II）：}}III 交鋒命中後切套裝 II 旋風，{_cyc_boss_role_zh}（疊連擊勿切武）。"
            if bool(rot_flags.get("use_ws3_greentusk"))
            else f"{_CLR_WS2}{{王戰專屬（僅套裝 II）：}}鎖套裝 II {_cyc_boss_role_zh}（疊連擊勿切武）。"
        )
        if _end_clr_mode != "cyclone"
        else (
            f"{_CLR_SHARED}{{清怪／王戰銜接：}}刷圖按住旋轉吃套裝 I「{_end_ws1_m_zh}」與清怪天賦；王戰鎖套裝 II {_cyc_boss_role_zh}。"
            + (
                "怪群分散時可將萌發 II 換增幅區域 II 擴大範圍。"
                if {"Burgeon II", "Momentum"} <= set(cyc_sups) and "Magnified Area II" not in cyc_sups
                else ""
            )
            if clr_ws1_end
            else f"{_CLR_SHARED}{{清怪／王戰銜接：}}王戰鎖套裝 II {_cyc_boss_role_zh}。"
        )
    )
    bar_out: list[tuple[str, list[str], str]] = [
        ("Worldcutter", wc_sups, wc_note),
        ("Cyclone", cyc_sups, _cyc_end_note),
    ]
    if use_bb:
        bb_parts = []
        if end_map_stance == "blood":
            bb_parts.append("清怪獲球按住進血腥姿態，強化旋風斬 6 秒血波")
        else:
            bb_parts.append("維持血腥姿態與血波")
        if "Perpetual Charge" in bb_sups:
            bb_parts.append("串永續充能 25% 不耗球")
        if "Open Wound" in bb_sups:
            bb_parts.append("串開放性傷口令流血頭目承受 +15% 全部物理傷")
        bar_out.append(
            (
                "Bloodied Blade",
                bb_sups,
                f"{_CLR_SHARED if end_map_stance == 'blood' else _CLR_WS2}{{血腥姿態：}}{'；'.join(bb_parts)}。",
            )
        )
    if use_ss:
        ss_parts = []
        if end_map_stance == "sand":
            ss_parts.append("清怪獲球按住進沙戮姿態，強化旋風斬 6 秒沙盤")
        else:
            ss_parts.append("滅世天切前施放")
        if "Perpetual Charge" in ss_sups:
            ss_parts.append("串永續充能 25% 不耗球")
        if "Meginord's Pride" in ss_sups:
            ss_parts.append("串梅吉諾德需滿 30 榮耀方可施放")
        if use_sb:
            ss_parts.append("延長沙暴衝擊")
        bar_out.append(
            (
                "Sand Scour",
                ss_sups,
                f"{_CLR_SHARED if end_map_stance == 'sand' else _CLR_WS2}{{沙戮姿態（3 沙盤，20% 品質 +30% 暈眩）：}}{'；'.join(ss_parts)}。",
            )
        )
    if bool(rot_flags.get("use_rending_dash", True)):
        bar_out.append(
            (
                "Rending Dash",
                rd_sups,
                f"{_CLR_WS1}{{位移趕路＋日常補球：}}普通怪群優先用突刺斬殺補球接剔骨；精英與頭目再切套裝 III 雙綠牙交鋒命中補球。"
                if (_end_clr_mode == "eviscerate" and bool(rot_flags.get("use_ws3_greentusk")))
                else (
                    f"{_CLR_WS1}{{位移清怪＋回球：}}穿怪銜接，斬殺獲狂怒球（普／魔 1、稀有 2）維持循環。"
                    if (end_map_stance in ("blood", "sand") or _end_clr_mode == "eviscerate")
                    else f"{_CLR_WS1}{{位移清怪：}}快速銜接怪群並切回套裝 I。"
                ),
            )
        )
    if use_ic:
        bar_out.append(
            (
                "Infernal Cry",
                icry_sups,
                f"{_CLR_WS2}{{打王賦能：}}滅世天切前戰吼，冷卻好即放，賦能滅世天切並附額外火焰傷"
                + ("，串狂怒戰吼補盛怒。" if "Raging Cry" in icry_sups else "。"),
            )
        )
    if use_bc:
        bar_out.append(
            (
                "Blade Conduit",
                bc_sups,
                f"{_CLR_SHARED}{{9 等感電地面：}}腳下製造 3 公尺感電地面，賦予旋風斬 +50% 額外閃電傷並感電（+20% 易傷）。",
            )
        )
    if use_sb:
        sb_has_zerphi_bar = "Zerphi's Infamy" in sb_sups
        sb_note = (
            f"{_CLR_WS2}{{150 榮耀（沙暴 100＋澤佛伊 50）：}}"
            f"攻擊與他技耗血同步集滿榮耀，召環繞沙盤爆發並拔穿刺（運作中不集榮耀；澤佛伊不計自身與狂戰）。"
            if sb_has_zerphi_bar
            else f"{_CLR_WS2}{{100 榮耀（20% 品質 13 秒）：}}滿榮耀召環繞沙盤輸出並拔穿刺（運作期間不累積榮耀）。"
        )
        bar_out.append(("Sandblast", sb_sups, sb_note))
    if use_sm:
        _sm_step_end = (
            "再疊 8 連擊" if _wc_has_cf2_end else ("再以旋風斬集滿 30 榮耀" if _wc_has_meg_end else "再銜接輸出")
        )
        sm_note_end = (
            f"{_CLR_WS2}{{印記回球（停在 12 等控敏捷）：}}打王第一鍵，施放即切套裝 II {_sm_step_end}；暴擊增暴傷並回球（普 1／稀 2／傳奇 3）"
            + ("，串永恆印記首次觸發不消耗" if "Eternal Mark" in smark_sups else "")
            + "。"
        )
        bar_out.append(("Sniper's Mark", smark_sups, sm_note_end))
    if "Combat Frenzy" in act_sp_gems:
        bar_out.append(
            (
                "Combat Frenzy",
                list(ss_map.get("Combat Frenzy") or ("Charge Profusion I",)),
                f"{_CLR_GOLD}{{30 精魂：}}釘身觸發每 6.1–6.4 秒獲得 1 顆狂怒球。",
            )
        )
    if include_hob:
        bar_out.append(
            (
                "Herald of Blood",
                hob_sups,
                f"{_CLR_GOLD}{{30 精魂：}}引爆失血敵人並使周圍癱瘓（降移速與閃避）。"
                if move_vitality
                else f"{_CLR_GOLD}{{70 精魂（本體 30＋活力 II 40）：}}19% 失血爆炸清怪、提流血幅度並每秒回復 2% 最大生命。"
                if use_vit
                else (
                    f"{_CLR_GOLD}{{50 精魂（本體 30＋活力 I 20）：}}19% 失血爆炸清怪並每秒回復 1% 最大生命。"
                    if use_vit1
                    else f"{_CLR_GOLD}{{30 精魂（20% 品質 19% 失血爆炸）：}}清怪補刀並提升流血幅度，不會連鎖。"
                ),
            )
        )
    # When Herald of Blood is not socketed and Berserk carries Uhtred's Exodus (`Supported Skills cannot be
    # Supported by other Support Gems`), socket Vitality/Clarity on War Banner (`War_Banner.txt:175,409`) so
    # Berserk keeps strictly 1 support gem (`Uhtred's Exodus`)!
    _extra_berserk = list(ss_map.get("Berserk") or ())
    _vit_on_wb = (
        (not include_hob)
        and use_wb
        and include_berserk
        and (not move_vitality)
        and (not use_prec1)
        and _extra_berserk == ["Uhtred's Exodus"]
    )
    if _vit_on_wb:
        wb_sups = list(wb_sups)
        if use_vit and "Vitality II" not in wb_sups:
            wb_sups.append("Vitality II")
        elif use_vit1 and "Vitality I" not in wb_sups:
            wb_sups.append("Vitality I")
        if use_clar1 and "Clarity I" not in wb_sups:
            wb_sups.append("Clarity I")
    if use_wb:
        wb_res = 27 + sum(GEM_INFO.get(sn, {}).get("add_res", 0) for sn in wb_sups)
        wb_vit_note = "（含活力 II 40 精魂，每秒回 2% 生命）" if "Vitality II" in wb_sups else ""
        bar_out.append(
            (
                "War Banner",
                wb_sups,
                f"{_CLR_GOLD}{{{wb_res} 精魂（20% 品質）{wb_vit_note}：}}"
                + (
                    "串德瑞索的熱情使榮耀需求減半至 50，插旗獲 +25% 更多攻擊傷害、提高 25% 攻擊速度、提高 50% 命中值。"
                    if "Daresso's Passion" in wb_sups
                    else "滿 100 榮耀插旗，+25% 更多攻擊傷害、提高 25% 攻擊速度、提高 50% 命中值。"
                ),
            )
        )
    if include_hoa:
        bar_out.append(
            (
                "Herald of Ash",
                ["Magnified Area II"],
                f"{_CLR_GOLD}{{30 精魂：}}擊殺溢傷點燃周圍怪群加速清圖。",
            )
        )
    _append_extra_spirit_and_knight_skills(bar_out, act_sp_gems, end_result, ss_map)
    if include_berserk:
        extra = _extra_berserk
        berserk_links = ["Vitality II"] if move_vitality else (["Precision I"] if use_prec1 else list(extra))
        if use_cann1 and "Cannibalism I" not in berserk_links and berserk_links != ["Uhtred's Exodus"]:
            berserk_links.append("Cannibalism I")
        if not include_hob and not _vit_on_wb:
            if use_vit and "Vitality II" not in berserk_links:
                berserk_links.append("Vitality II")
            elif use_vit1 and "Vitality I" not in berserk_links:
                berserk_links.append("Vitality I")
            if use_clar1 and "Clarity I" not in berserk_links:
                berserk_links.append("Clarity I")
        berserk_res = 30 + sum(GEM_INFO[sn]["add_res"] for sn in berserk_links)
        rage_bonus = 68 if stage_num in (8, 9) else 69
        if berserk_links == ["Uhtred's Exodus"]:
            rage_bonus += 3
        vit2_note = "（含活力 II 40 精魂，每秒回 2% 生命）" if "Vitality II" in berserk_links else ""
        cann1_note = "（含食人 I 15 精魂，擊殺回復 2% 最大生命）" if "Cannibalism I" in berserk_links else ""
        bar_out.append(
            (
                "Berserk",
                berserk_links,
                f"{_CLR_GOLD}{{{berserk_res} 精魂{vit2_note}{cann1_note}：}}{berserk_max_rage} 層盛怒提供 +{rage_bonus}% 盛怒效果。"
                + ("只串這顆輔助，加其他會失去技能等級 +3。" if berserk_links == ["Uhtred's Exodus"] else "")
                + f"{_CLR_WARN}{{注意：}}未流失盛怒時每層盛怒每秒流失 0.1% 生命。",
            )
        )
    return bar_out


def _append_extra_spirit_and_knight_skills(
    bar: list[tuple[str, list[str], str]],
    act_sp: set[str],
    end_result: dict | None,
    ss_map: Mapping[str, Sequence[str]],
) -> None:
    """Append simulated Spirit gems, optional flashy skills, and Knight ascendancy skills with legal supports."""
    existing = {sk for sk, _, _ in bar}
    if "Dread Banner" in act_sp and "Dread Banner" not in existing:
        bar.append(
            (
                "Dread Banner",
                list(ss_map.get("Dread Banner") or ("Prolonged Duration I",)),
                "<rgb(110, 195, 255)>{27 精魂（20% 品質）：}滿 100 榮耀插旗，+4% 全元素最大抗性、提高元素異常門檻並每秒回復藥劑充能。",
            )
        )
    if "Defiance Banner" in act_sp and "Defiance Banner" not in existing:
        bar.append(
            (
                "Defiance Banner",
                list(ss_map.get("Defiance Banner") or ("Prolonged Duration I",)),
                "<rgb(110, 195, 255)>{27 精魂（20% 品質）：}滿 100 榮耀插旗，+30% 更多護甲與閃避值、提高 30% 移動速度。",
            )
        )
    if "Wind Dancer" in act_sp and "Wind Dancer" not in existing:
        bar.append(
            (
                "Wind Dancer",
                list(ss_map.get("Wind Dancer") or ("Brutality I",)),
                "<rgb(110, 195, 255)>{30 精魂：}疊層提高閃避值，遭近戰擊中時消耗層數反擊。",
            )
        )
    if "Attrition" in act_sp and "Attrition" not in existing:
        bar.append(
            (
                "Attrition",
                list(ss_map.get("Attrition") or ()),
                f"{_CLR_GOLD}{{30 精魂：}}對稀有與傳奇敵人隨存在時間累加擊中傷害，長戰斬殺。",
            )
        )
    if "Charge Regulation" in act_sp and "Charge Regulation" not in existing:
        bar.append(
            (
                "Charge Regulation",
                list(ss_map.get("Charge Regulation") or ()),
                f"{_CLR_GOLD}{{30 精魂：}}擁有狂怒球時提供最高 +19% 技能速度（每 12.4 秒消耗 1 顆，搭配瓦拉庫的咆哮護符穩定維持）。",
            )
        )
    if "Herald of Ice" in act_sp and "Herald of Ice" not in existing:
        bar.append(
            (
                "Herald of Ice",
                list(ss_map.get("Herald of Ice") or ("Elemental Armament I",)),
                "<rgb(110, 195, 255)>{30 精魂：}粉碎冰凍敵人引發範圍冰霜爆炸。",
            )
        )
    if "Herald of Thunder" in act_sp and "Herald of Thunder" not in existing:
        bar.append(
            (
                "Herald of Thunder",
                list(ss_map.get("Herald of Thunder") or ("Elemental Armament I",)),
                "<rgb(110, 195, 255)>{30 精魂：}擊殺感電敵人後持續落下閃電光束清怪。",
            )
        )
    if "Blink" in act_sp and "Blink" not in existing:
        bar.append(
            (
                "Blink",
                list(ss_map.get("Blink") or ("Cooldown Recovery II",)),
                "<rgb(110, 195, 255)>{60 精魂（須兩套武器皆啟用）：}將翻滾替換為瞬移法術，大幅提升位移手感。",
            )
        )
    if "Seething Metal" in act_sp and "Seething Metal" not in existing:
        bar.append(
            (
                "Seething Metal",
                list(ss_map.get("Seething Metal") or v4.DEFAULT_SEETHING_SUPPORTS),
                "<rgb(110, 195, 255)>{30 精魂（浮空飛劍）：}液化鄰近埋地劍刃為浮空劍並於備戰姿態施放技能時齊射投射物。",
            )
        )
    if "Blasphemy" in act_sp and "Blasphemy" not in existing:
        _bl_curse = str(
            ((end_result or {}).get("optional_skills") or {}).get("Blasphemy", {}).get("curse")
            or ((end_result or {}).get("manual_actions") or {}).get("rotation_flags", {}).get("blasphemy_curse")
            or ""
        ).strip()
        if _bl_curse in v4.LEGAL_BLASPHEMY_CURSES:
            # Per `Blasphemy.txt:68-115`: socket the Curse INSIDE Blasphemy's single `<Skill>` group!
            _bl_sups = [sn for sn in (ss_map.get("Blasphemy") or ("Magnified Area II",)) if sn != _bl_curse]
            bar.append(
                (
                    "Blasphemy",
                    [_bl_curse, *_bl_sups],
                    "<rgb(110, 195, 255)>{60 精魂（單一技能組）：}將鑲嵌於其中的詛咒自動轉化為光環，刷圖無需手動補詛咒。",
                )
            )
    if "Cast on Critical" in act_sp and "Cast on Critical" not in existing:
        # Per `Cast_on_Critical.txt:46-61`: socket `Comet` INSIDE Cast on Critical's single `<Skill>` group!
        _coc_sups = [
            sn
            for sn in (ss_map.get("Cast on Critical") or ("Boundless Energy II", "Magnified Area II"))
            if sn != "Comet"
        ]
        bar.append(
            (
                "Cast on Critical",
                ["Comet", *_coc_sups],
                "<rgb(110, 195, 255)>{虛無護身符（0 精魂、單一技能組）：}暴擊累積能量自動觸發鑲嵌其中的彗星轟炸。",
            )
        )
    if end_result is None:
        return
    _clr_mode_b = str(end_result.get("clear_skill_mode") or "cyclone").strip().lower()
    if _clr_mode_b == "eviscerate" and "Eviscerate" not in existing:
        _ev_sp_note = (
            "搭配套裝 I 武器專精「毀滅」（或部族狂怒）近戰濺射清怪。"
            if bool(((end_result or {}).get("clear_skill_detail") or {}).get("melee_splash"))
            else "單體瞬移打擊。"
        )
        bar.append(
            (
                "Eviscerate",
                list(
                    ss_map.get("Eviscerate") or end_result.get("eviscerate_supports") or v4.DEFAULT_EVISCERATE_SUPPORTS
                ),
                f"{_CLR_WS1}{{清怪主力（消耗全部狂怒球）：}}瞬移連斬（施放期間無法獲球）；基礎 6 公尺範圍每擊殺擴大 10%（上限 +100%），{_ev_sp_note}",
            )
        )
    elif _clr_mode_b == "infernal_step" and "Infernal Step" not in existing:
        bar.append(
            (
                "Infernal Step",
                list(
                    ss_map.get("Infernal Step")
                    or end_result.get("infernal_step_supports")
                    or v4.DEFAULT_INFERNAL_STEP_SUPPORTS
                ),
                f"{_CLR_WS1}{{歐羅的貢品內建技（0 魔力／0 精魂／0 技能格）：}}疊滿 3 層獻祭之焰瞬移連斬 11 次點燃清怪，需配火焰偷取抵消自傷。",
            )
        )
    elif _clr_mode_b == "blade_plunge" and "Blade Plunge" not in existing:
        bar.append(
            (
                "Blade Plunge",
                list(
                    ss_map.get("Blade Plunge")
                    or end_result.get("blade_plunge_supports")
                    or v4.DEFAULT_BLADE_PLUNGE_SUPPORTS
                ),
                "<green>{套裝 I 引導裂隙清怪：}刺地裂出 4 道埋地劍刃並引導充能引爆（+150% 更多爆炸傷害），可同時供給沸騰之鐵。",
            )
        )
    elif _clr_mode_b == "rain_of_steel" and "Rain of Steel" not in existing:
        bar.append(
            (
                "Rain of Steel",
                list(
                    ss_map.get("Rain of Steel")
                    or end_result.get("rain_of_steel_supports")
                    or v4.DEFAULT_RAIN_OF_STEEL_SUPPORTS
                ),
                "<green>{40 榮耀劍雨清怪：}降下 19 把飛劍並於地面生成大量埋地劍刃。",
            )
        )
    elif _clr_mode_b == "fangs_of_agnar" and "Fangs of Agnar" not in existing:
        bar.append(
            (
                "Fangs of Agnar",
                list(
                    ss_map.get("Fangs of Agnar")
                    or end_result.get("fangs_of_agnar_supports")
                    or v4.DEFAULT_FANGS_OF_AGNAR_SUPPORTS
                ),
                "<green>{阿格納爾傳奇雙手劍技能（0 魔力）：}雙側揮砍構築冰晶牆後猛擊引爆 5 公尺冰霜範圍並透過冰冷偷取回復生命。",
            )
        )
    rot_f_ex = (end_result.get("manual_actions") or {}).get("rotation_flags") or {}
    if rot_f_ex.get("use_rain_of_steel") and "Rain of Steel" not in existing:
        bar.append(
            (
                "Rain of Steel",
                list(ss_map.get("Rain of Steel") or v4.DEFAULT_RAIN_OF_STEEL_SUPPORTS),
                "<orange>{40 榮耀爆發與劍刃供給：}重擊暈眩或騎士被動累積榮耀後降下 19 把劍雨並生成埋地劍刃。",
            )
        )
    if rot_f_ex.get("use_gladiators_prowess") and "Gladiator's Prowess" not in existing:
        bar.append(
            (
                "Gladiator's Prowess",
                list(ss_map.get("Gladiator's Prowess") or ()),
                "<green>{雙持雙劍專用（消耗 1 狂怒球）：}單次施放同時進入鮮血與沙塵雙姿態。",
            )
        )
    _gs_bar = end_result.get("gear_spec") or {}
    _use_ws3_gt_bar = (
        bool(_gs_bar["use_ws3_greentusk"])
        if "use_ws3_greentusk" in _gs_bar
        else bool(rot_f_ex.get("use_ws3_greentusk"))
    )
    if str(end_result.get("warband_choice") or "none").strip().lower() not in ("", "none"):
        _use_ws3_gt_bar = False
    if _use_ws3_gt_bar and ("Engage" not in existing):
        bar.append(
            (
                "Engage",
                list(ss_map.get("Engage") or ("Rapid Attacks II",)),
                f"{_CLR_GOLD}{{套裝 III 雙持綠牙（器藝大師第 3 套武器）：}}必須命中敵人，命中即附加招架（+50% 更多攻擊受傷，雙持持續 4 秒）並瞬間獲得 3 顆狂怒球（空揮不觸發）。",
            )
        )
    if rot_f_ex.get("use_ancestral_cry") and "Ancestral Cry" not in existing:
        bar.append(
            (
                "Ancestral Cry",
                list(ss_map.get("Ancestral Cry") or ("Prolonged Duration II",)),
                "<orange>{100 榮耀戰吼：}賦能額外打擊目標並在移動時觸發火山震波。",
            )
        )
    _wb_info_b = end_result.get("warband_summary") or {}
    if isinstance(_wb_info_b, dict) and _wb_info_b.get("active"):
        _wb_sk_b = str(_wb_info_b.get("skill") or "")
        if _wb_sk_b in GEM_META and _wb_sk_b not in existing:
            bar.append(
                (
                    _wb_sk_b,
                    list(ss_map.get(_wb_sk_b) or ("Elemental Armament I",)),
                    "<orange>{戰團昇華技能（套裝 III 投擲武器）：}投擲武器觸發戰團共鳴與連鎖特效。",
                )
            )
    _es_opt_b = (end_result.get("optional_skills") or {}).get("Echoing Strikes") or {}
    if (
        rot_f_ex.get("use_echoing_strikes")
        and bool(_es_opt_b.get("active", True))
        and "Echoing Strikes" not in existing
    ):
        bar.append(
            (
                "Echoing Strikes",
                list(ss_map.get("Echoing Strikes") or ("Cooldown Recovery II",)),
                "<green>{消耗狂怒球（清怪）：}賦能下一次打擊並於額外位置產生殘影迴響（若滅世天切串連終結連擊等條件輔助則無法觸發迴響）。",
            )
        )
    if rot_f_ex.get("use_blood_rage") and "Blood Rage" not in existing:
        _br_target_zh = "剔骨連斬" if _clr_mode_b == "eviscerate" else "姿態與清怪循環"
        bar.append(
            (
                "Blood Rage",
                list(ss_map.get("Blood Rage") or ()),
                f"{_CLR_WS1}{{移動中補球（0 精魂、免切武）：}}跑圖時消耗盛怒換狂怒球，流暢銜接{_br_target_zh}。",
            )
        )
    if rot_f_ex.get("use_shock_and_awe") and "Shock and Awe" not in existing:
        bar.append(
            (
                "Shock and Awe",
                list(ss_map.get("Shock and Awe") or ("Elemental Armament I",)),
                "<rgb(110, 195, 255)>{50 榮耀（感電累積）：}強化武器附加閃電傷害，近戰擊中時觸發連鎖蓄能雷彈。",
            )
        )
    if rot_f_ex.get("use_slicing_winds") and "Slicing Winds" not in existing:
        bar.append(
            (
                "Slicing Winds",
                list(ss_map.get("Slicing Winds") or v4.DEFAULT_SLICING_WINDS_SUPPORTS),
                "<green>{消耗狂怒球：}強化劍類武器附加物理傷害，攻擊時釋放 4 公尺錐形風波並附加風刃。",
            )
        )
    asc_nodes_b = [str(n) for n in (end_result.get("asc_nodes") or ())]
    asc_id_b, _, _ = _resolve_duelist_asc_meta(asc_nodes_b, end_result)
    if asc_id_b != "Duelist2":
        return
    asc_set_b = set(asc_nodes_b)
    if "52006" in asc_set_b and "Summon Squire" not in existing:
        sq_list_b = [str(s) for s in (end_result.get("squire_skills") or ())]
        sq_zh = "、".join(_MAA_SKILL_ZH.get(s, s) for s in sq_list_b if s in _MAA_SKILL_ZH)
        sq_tail = f"（已鑲嵌：{sq_zh}）" if sq_zh else ""
        # Summon Squire is a Meta skill gem; active skills live in separate entries and minion-only non-Lineage
        # supports are absent from the local datamine dump, so keep support_skills empty unless explicitly supplied.
        bar.append(
            (
                "Summon Squire",
                list(ss_map.get("Summon Squire") or ()),
                f"<green>{{0 精魂（昇華技能）：}}召喚侍從並自動施放鑲嵌的輔助技能（不賦能玩家攻擊）{sq_tail}。",
            )
        )
    if "7040" in asc_set_b and "Liberator's Chariot" not in existing:
        bar.append(
            (
                "Liberator's Chariot",
                list(ss_map.get("Liberator's Chariot") or ("Brutality I",)),
                "<orange>{0 精魂（昇華技能，100 榮耀；串連達瑞索的熱情減半為 50 榮耀）：}駕馭解放者戰車衝鋒並於撞擊引爆，衝鋒期間提供戰旗光環並於結束時插下。",
            )
        )
    if "39210" in asc_set_b and "Honourbound Blade" not in existing:
        bar.append(
            (
                "Honourbound Blade",
                list(ss_map.get("Honourbound Blade") or ("Brutality I",)),
                "<orange>{0 精魂（昇華技能）：}累積戰意（上限 40，每層 +1% 更多護甲與閃避；會清除盛怒），達上限後打擊消耗 5 戰意觸發正義之波。",
            )
        )
    k_std = (
        str(end_result.get("knight_standard") or (end_result.get("knight_summary") or {}).get("standard") or "none")
        .strip()
        .lower()
    )
    if "36189" in asc_set_b and k_std == "ezomyte":
        gs_bar = end_result.get("gear_summary") or ()
        w_items = [it for it in gs_bar if it.get("slot") in ("Weapon2", "Offhand2") and it.get("phys_max") is not None]
        all_no_phys = bool(w_items) and all(float(it.get("phys_max", 0.0)) < 1.0 for it in w_items)
        curse_nm = "Elemental Weakness" if all_no_phys else "Vulnerability"
        if curse_nm not in existing:
            bar.append(
                (
                    curse_nm,
                    list(ss_map.get(curse_nm) or ()),
                    "<orange>{0 精魂（旗幟自動施放）：}伊佐麥特戰旗光環自動施放詛咒，並無視能力值需求。",
                )
            )


ZH_BASE_MAP = {
    "Abyssal Cuirass": "深淵護胸",
    "Amber Amulet": "琥珀護身符",
    "Amethyst Ring": "紫晶戒指",
    "Arced Blade": "弧形大劍",
    "Azure Amulet": "蒼藍護身符",
    "Balanced Longsword": "平衡長劍",
    "Bastard Sword": "半手劍",
    "Bold Sabatons": "勇猛戰靴",
    "Bolstered Mitts": "加固手套",
    "Braced Sabatons": "強化戰靴",
    "Broad Longsword": "寬刃長劍",
    "Burnished Gauntlets": "拋光護手",
    "Champion Cuirass": "勇士護胸",
    "Cinched Boots": "繫帶長靴",
    "Claymore": "闊刃巨劍",
    "Cloaked Mail": "披風鎖甲",
    "Colosseum Plate": "鬥技場鎧甲",
    "Corroded Longsword": "腐蝕長劍",
    "Cowled Helm": "兜帽頭盔",
    "Decorated Helm": "華飾頭盔",
    "Destroyer Mitts": "毀滅者手套",
    "Diamond": "鑽石",
    "Doubled Gauntlets": "雙層護手",
    "Dread Longsword": "恐懼長劍",
    "Emerald": "綠寶石",
    "Fierce Greathelm": "兇猛巨盔",
    "Flamberge": "焰形巨劍",
    "Flexile Sabatons": "柔韌戰靴",
    "Flourished Longsword": "華飾長劍",
    "Full Wyrmscale": "龍鱗戰甲",
    "Gallant Helm": "英勇頭盔",
    "Gargantuan Life Flask": "巨大生命藥劑",
    "Gargantuan Mana Flask": "巨大魔力藥劑",
    "Giant Life Flask": "巨人生命藥劑",
    "Giant Mana Flask": "巨人魔力藥劑",
    "Gladiator Armour": "角鬥士護甲",
    "Glorious Plate": "榮耀鎧甲",
    "Goliath Greathelm": "歌利亞巨盔",
    "Grand Life Flask": "宏偉生命藥劑",
    "Grand Mana Flask": "宏偉魔力藥劑",
    "Greathelm": "巨盔",
    "Greatsword": "宏偉巨劍",
    "Guarded Helm": "守護頭盔",
    "Guardian Greathelm": "守衛巨盔",
    "Double Belt": "雙層腰帶",
    "Heavy Belt": "重革腰帶",
    "Ornate Belt": "華麗腰帶",
    "Heroic Armour": "英雄護甲",
    "Holy Longsword": "神聖長劍",
    "Hungering Longsword": "饑渴長劍",
    "Imperial Greathelm": "帝國巨盔",
    "Iron Cuirass": "鐵製護胸",
    "Iron Greaves": "鐵製脛甲",
    "Iron Ring": "鍛鐵戒指",
    "Khanda": "印度長劍",
    "Lamellar Mail": "札甲",
    "Layered Gauntlets": "層疊護手",
    "Linen Belt": "亞麻腰帶",
    "Lithe Blade": "靈動巨劍",
    "Long Belt": "長腰帶",
    "Mail Sabatons": "鎖甲戰靴",
    "Massive Mitts": "巨型長手套",
    "Montante": "雙手重劍",
    "Monument Greaves": "豐碑脛甲",
    "Moulded Mitts": "鑄模手套",
    "Ornate Gauntlets": "華麗護手",
    "Plate Belt": "板甲腰帶",
    "Prismatic Ring": "三相戒指",
    "Rawhide Belt": "生皮腰帶",
    "Regalia Longsword": "王權長劍",
    "Ringmail Gauntlets": "環甲護手",
    "Rippled Longsword": "波紋長劍",
    "Ritual Sword": "祭儀長劍",
    "Riveted Mitts": "鉚釘手套",
    "Rogue Armour": "盜賊護甲",
    "Ruby": "紅寶石",
    "Ruby Ring": "紅玉戒指",
    "Sapphire": "藍寶石",
    "Sapphire Ring": "藍玉戒指",
    "Saw Blade": "鋸齒巨劍",
    "Scale Mail": "鱗甲",
    "Secured Leggings": "防護護腿",
    "Sentinel Greathelm": "哨兵巨盔",
    "Serrated Longsword": "鋸刃長劍",
    "Shielded Helm": "護盾頭盔",
    "Silk Robe": "絲質之袍",
    "Solar Amulet": "太陽護身符",
    "Enriched Bloodstone Amulet": "濃郁血石護身符",
    "Enriched Crimson Amulet": "濃郁赤紅護身符",
    "Soldier Greathelm": "士兵巨盔",
    "Soldier's Longsword": "士兵長劍",
    "Spired Greathelm": "尖頂巨盔",
    "Stacked Sabatons": "疊層戰靴",
    "Steel Plate": "鋼鐵鎧甲",
    "Stellar Amulet": "恆星項鍊",
    "Stone Greaves": "石製脛甲",
    "Tasalian Greaves": "塔薩里奧脛甲",
    "Time-Lost Diamond": "時光遺落鑽石",
    "Time-Lost Emerald": "時光遺落綠寶石",
    "Time-Lost Ruby": "時光遺落紅寶石",
    "Time-Lost Sapphire": "時光遺落藍寶石",
    "Titan Mitts": "泰坦手套",
    "Topaz Ring": "黃玉戒指",
    "Totemic Greaves": "圖騰脛甲",
    "Unset Ring": "潛能之戒",
    "Transcendent Life Flask": "超凡生命藥劑",
    "Transcendent Mana Flask": "超凡魔力藥劑",
    "Tribal Mask": "部落面具",
    "Trimmed Greaves": "鑲邊脛甲",
    "Twilight Longsword": "暮光長劍",
    "Tyrant Blade": "暴君大劍",
    "Ultimate Life Flask": "終極生命藥劑",
    "Ultimate Mana Flask": "終極魔力藥劑",
    "Utility Belt": "實用腰帶",
    "Vaal Cuirass": "瓦爾胸甲",
    "Two-Stone Ring": "雙玉戒指",
    "Vaal Greaves": "瓦爾脛甲",
    "Vaal Mitts": "瓦爾長手套",
    "Blacksteel Tower Shield": "黑鋼塔盾",
    "Covetous Blade": "貪婪之劍",
    "Heraldric Tower Shield": "紋章塔盾",
    "Runemastered Vampiric Longsword": "符文大師吸血長劍",
    "Vampiric Longsword": "吸血長劍",
    "Viper Cap": "毒蛇帽",
    "Warrior Greathelm": "戰士巨盔",
    "Tethering Bands": "解脫纏帶",
    "Ancestral Mail": "先祖鎖甲",
    "Warlord Cuirass": "軍閥胸甲",
    "Portent Amulet": "惡兆護身符",
    "Lament Amulet": "悼亡護身符",
    "Absent Amulet": "虛無護身符",
    "Anemic Flask": "貧血藥劑",
    "Jade Amulet": "翠玉護身符",
}
ZH_UNIQUE_MAP = {
    "Against the Darkness": "力抗黑暗",
    "Agnar": "阿格納爾",
    "Lavianga's Spirits": "拉維安加之泉",
    "Oro's Sacrifice": "歐羅的貢品",
    "Redblade Banner": "紅刃旗幟",
    "Sable Edge": "漆黑之刃",
    "Atziri's Acuity": "阿茲里的捷思",
    "Atziri's Splendour": "阿茲里的光輝",
    "Atziri's Step": "阿茲里的金履",
    "Beacon of Azis": "阿齊茲的燈塔",
    "Belly of the Beast": "巨獸之腹",
    "Berek's Grip": "貝雷克的冰與雷之曲",
    "Berek's Respite": "貝雷克的火與雷之樂",
    "Birth of Fury": "憤怒的誕生",
    "Blood Price": "血之代價",
    "Bijouborne": "珠光之源",
    "Choir of the Storm": "暴風之語",
    "Cloak of Flame": "烈炎之袍",
    "Constricting Command": "束縛指令",
    "Controlled Metamorphosis": "受控蛻變",
    "Cradle of Blood": "鮮血搖籃",
    "Edyrn's Tusks": "埃狄恩的曲牙",
    "Flesh Crucible": "血肉熔爐",
    "From Nothing": "虛空之中",
    "Greentusk": "綠牙",
    "Hateforge": "憎恨熔爐",
    "Headhunter": "獵首",
    "Heart of the Well": "源泉之心",
    "Hinekora's Sight": "悉妮蔻拉之眼",
    "Lightning Coil": "雷語",
    "Mageblood": "魔血",
    "Megalomaniac": "妄想症",
    "Meginord's Girdle": "梅吉諾德的力量泉源",
    "Prism of Belief": "信仰棱鏡",
    "Ryslatha's Coil": "瑞斯拉薩之纏",
    "Soul Tether": "靈魂羈絆",
    "Temporalis": "時空之物",
    "The Taming": "馴服",
    "Wake of Destruction": "毀滅之跡",
    "The Adorned": "奢華珠寶",
    "The Coming Calamity": "降臨災厄",
    "The Master's Reach": "主宰之觸",
    "Trampletoe": "踐踏之鞋",
    "Valako's Roar": "瓦拉庫的咆哮",
    "Venopuncture": "脈絡針刺",
    "Zerphi's Genesis": "澤佛伊的創世紀",
    "Zerphi's Serape": "澤菲的披肩",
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
    "Frantic Fighter": "瘋狂鬥士",
    "Swift Interruption": "迅速打斷",
    "Tempered Defences": "緩和防禦",
    "Unyielding": "屹立不搖",
    "Admonisher": "告誡者",
    "Adrenaline Rush": "腎上腺素激增",
    "Agile Succession": "敏捷演替",
    "Barbaric Strength": "蠻荒之力",
    "Battle Fever": "戰鬥狂熱",
    "Battle Trance": "戰鬥恍惚",
    "Battle-hardened": "固守戰場",
    "Beef": "壯漢",
    "Behemoth": "巨獸",
    "Blade Catcher": "接刃手",
    "Blood Rush": "血脈奔湧",
    "Bloodletting": "放血",
    "Heartstopping": "心寒",
    "Blurred Motion": "無影行蹤",
    "Bolstering Yell": "壯膽咆哮",
    "Bond of the Wolf": "狼之羈絆",
    "Breaking Point": "臨界點",
    "Brinerot Ferocity": "海盜兇殘",
    "Burning Strikes": "灼熱打擊",
    "Chakra of Life": "生命脈輪",
    "Prism Guard": "稜鏡守護",
    "Chakra of Rhythm": "韻律脈輪",
    "Chakra of Thought": "思維脈輪",
    "Champion of Sarn": "薩恩之冠",
    "Champion of Theopolis": "費歐普羅斯之冠",
    "Colossal Weapon": "巨型武器",
    "Combat Prowess": "精準果斷",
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
    "Distilled Power": "精煉的力量",
    "Dizzying Sweep": "眩旋橫掃",
    "Drenched": "浸透",
    "Enhanced Reflexes": "強化反射",
    "Escape Strategy": "脫身策略",
    "Falcon Technique": "獵鷹技法",
    "Fervour": "激情",
    "Finality": "終結",
    "Finish the Job": "斬草除根",
    "Giantslayer": "泰坦殺手",
    "Goring": "刺穿",
    "Grace of the Ancestors": "先祖恩澤",
    "Quick Sand": "流沙",
    "Greatsword": "宏偉巨劍",
    "Hale Heart": "強健之心",
    "Heavy Frost": "重霜",
    "Heavy Weaponry": "重型武器",
    "Honed Blade": "精磨利刃",
    "In Your Face": "面部攻擊",
    "Jack of all Trades": "博學多才",
    "Killer Instinct": "殺手本能",
    "Lightning Rod": "避雷針",
    "Mass Hysteria": "群體癲狂",
    "Master Fletching": "造箭大師",
    "Overwhelm": "鎮壓",
    "Overwhelming Strike": "鎮壓打擊",
    "Patient Barrier": "沉著屏障",
    "Path of the Renegade": "叛徒之路",
    "Mutewind Agility": "啞風敏捷",
    "Redblade Discipline": "紅刃紀律",
    "Polymathy": "通才",
    "Precision Salvo": "精準齊射",
    "Price of Freedom": "自由之代價",
    "Pure Chaos": "純粹混沌",
    "Pure Power": "純粹力量",
    "Rapid Strike": "迅捷打擊",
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
    "Barrier of Venarius": "維納留斯屏障",
    "Coming Calamity": "降臨災厄",
    "Fulmination": "雷霆轟鳴",
    "Hunter": "獵手",
    "Molten Carapace": "熔岩甲殼",
    "Searing Heat": "灼熱高溫",
    "Agonising Calamity": "慘痛災禍",
    "Knight of Tarcus": "塔庫斯騎士",
    "Knight of Izaro": "伊澤洛騎士",
    "Weapon Mastery: Pinpoint": "武器專精：精確",
    "Weapon Mastery: Ruin": "武器專精：毀滅",
    "Temporal Mastery": "時間專精",
    "Tribal Fury": "部族狂怒",
    "Deep Breathing": "深呼吸",
    "Relentless": "無情",
    "Brutal": "殘暴",
    "Heavy Blade": "重刃",
    "Cruel Methods": "殘酷手段",
    "Unbending": "永不屈服",
    "Ingenuity": "獨創",
    "The Molten One's Gift": "熔岩者的禮物",
    "Lust for Carnage": "嗜血渴望",
    "Fast Metabolism": "快速代謝",
    "Juggernaut": "勢不可擋",
    "Blood Magic": "祭血術",
}
ZH_RING_MAP = {
    "Very Small": "極小型",
    "Small": "小型",
    "Medium-Small": "中小型",
    "Medium": "中型",
    "Medium-Large": "中大型",
    "Large": "大型",
    "Very Large": "極大型",
    "Massive": "巨型",
}
ZH_PRISM_SKILL_MAP = {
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
    "Herald of Ash": "灰燼之捷",
    "War Banner": "戰爭之旗",
    "Berserk": "狂戰",
    "Sniper's Mark": "狙擊者印記",
}
ZH_AUG_MAP = {
    "Ancient Rune of Blades": "遠古刀刃符文",
    "Farrul's Rune of the Chase": "費爾羅的追擊符文",
    "Fenumus' Rune of Agony": "費努姆斯的苦痛符文",
    "Greater Body Rune": "高階肉體符文",
    "Greater Iron Rune (Armour)": "高階鍛鐵符文（護甲）",
    "Greater Iron Rune (Weapon)": "高階鍛鐵符文",
    "Idol of Sirrius": "席里斯魔偶",
    "Iron Rune (Weapon)": "鍛鐵符文",
    "Jiquani's Soul Core of Severing": "吉卡尼的斷絕靈魂核心",
    "Legacy of Foxshade": "狐影傳承符文",
    "Legacy of Trampletoe": "踐踏傳承符文",
    "Perfect Body Rune": "完美肉體符文",
    "Perfect Desert Rune": "完美沙漠符文",
    "Perfect Glacial Rune": "完美冰川符文",
    "Perfect Iron Rune (Armour)": "完美鍛鐵符文（護甲）",
    "Perfect Iron Rune (Weapon)": "完美鍛鐵符文",
    "Perfect Storm Rune": "完美風暴符文",
    "Quipolatl's Soul Core of Flow": "克特帕托的流動靈魂核心",
    "Saqawal's Rune of the Sky": "薩卡瓦爾的天空符文",
    "Soul Core of Tacati": "塔卡提靈魂核心",
    "Soul Core of Ticaba": "提卡巴靈魂核心",
}
ZH_SLOT_RARE_NAME = {
    "Weapon1": "稀有雙手巨劍",
    "Weapon2": "稀有雙手巨劍",
    "Weapon3": "稀有套裝 III 投擲雙手劍",
    "Offhand2": "稀有副手雙手劍",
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
    "Jewel4": "稀有紅寶石珠寶",
}


def _rare_slot_display_name_zh(skey: str, base_name: str) -> str:
    """Defence-accurate zh-TW rare item display name (e.g. `Cinched Boots` -> `稀有閃避鞋子`, NEVER `稀有護甲鞋子`!)."""
    if base_name == "Unset Ring":
        return "稀有潛能之戒（+1 技能格）"
    bdef = v2items.BASES.get(base_name)
    if bdef is not None:
        if skey == "Offhand2" and bdef.item_class == "Shields":
            return "稀有副手盾牌"
        if skey in ("Helm1", "BodyArmour1", "Gloves1", "Boots1"):
            slot_noun = {"Helm1": "頭盔", "BodyArmour1": "胸甲", "Gloves1": "手套", "Boots1": "鞋子"}[skey]
            has_ar = float(bdef.base_armour) > 0.0
            has_ev = float(bdef.base_evasion) > 0.0
            has_es = float(bdef.base_es) > 0.0
            if has_ev and not has_ar and not has_es:
                return f"稀有閃避{slot_noun}"
            if has_es and not has_ar and not has_ev:
                return f"稀有護盾{slot_noun}"
            if has_ar and has_ev and not has_es:
                return f"稀有護甲閃避{slot_noun}"
            if has_ar and has_es and not has_ev:
                return f"稀有護甲護盾{slot_noun}"
            if has_ev and has_es and not has_ar:
                return f"稀有閃避護盾{slot_noun}"
            if has_ar:
                return f"稀有護甲{slot_noun}"
            return f"稀有{slot_noun}"
    return ZH_SLOT_RARE_NAME[skey]


def _translate_passive_node_name_zh(name: str) -> str:
    if name in ZH_KEYSTONE_MAP:
        return ZH_KEYSTONE_MAP[name]
    if name in ZH_NOTABLE_MAP:
        return ZH_NOTABLE_MAP[name]
    raise AssertionError(
        f"Missing verified zh-TW translation for passive notable/keystone {name!r} in ZH_NOTABLE_MAP — "
        "verify against poe2db.tw/tw/ and add it before exporting!"
    )


def _jewel_display_name_zh(jw: dict) -> str:
    if jw["rarity"] == "Unique":
        return ZH_UNIQUE_MAP[jw["name"]]
    if jw.get("family") in ("time_lost", "standard_rare"):
        base_zh = ZH_BASE_MAP[jw["base"]]
        return f"稀有{base_zh}珠寶" if jw.get("family") == "standard_rare" else f"{base_zh}珠寶"
    return ZH_SLOT_RARE_NAME.get(jw["slot"], "稀有珠寶")


def translate_mod_zh(line: str) -> str:
    s = line.strip()
    exact = {
        "Blood Magic": "祭血術",
        "Cannot be Blinded": "不會被致盲",
        "50% of Charges consumed by used Charms are granted to your Life Flasks": "使用護符消耗的充能有 50% 給予生命藥劑",
        "50% of Charges consumed by used Life Flasks are granted to your Charms": "使用生命藥劑消耗的充能有 50% 給予護符",
        "Corrupted": "已汙染",
        "Inevitable Attack Critical Hits": "絕對暴擊",
        "Enemies in your Presence have at least 10% of Life Reserved": "在你存在範圍內的敵人至少擁有 10% 生命保留",
        "50% of Physical Damage taken as Fire Damage": "承受的 50% 物理傷害轉為火焰傷害",
        "25 to 35 Fire Thorns damage": "25 至 35 火焰荊棘傷害",
        "40% reduced Ignite Duration on you": "你身上的點燃持續時間縮短 40%",
        "Gain 1 Rage on Melee Hit": "近戰擊中時獲得 1 層盛怒",
        "Has 2 Charm Slots": "擁有 2 個護符欄位",
        "Has 3 Charm Slots": "擁有 3 個護符欄位",
        "Has 1 Charm Slot": "擁有 1 個護符欄位",
        "All Mage's Legacies have 40% increased effect per duplicate Mage's Legacy you have": "每擁有 1 個重複的魔遺，所有魔遺效果提高 40%",
        "Mageblood Legacy (2x Silver): +42% increased Skill Speed": "魔遺（雙白銀）：技能速度提高 42%",
        "Mageblood Legacy (Bismuth): +63% to all Elemental Resistances": "魔遺（鉍晶）：全部元素抗性 +63%",
        "Mageblood Legacy (Quicksilver): +42% increased Movement Speed": "魔遺（水銀）：移動速度提高 42%",
        "20% of Flasks Recovery applied Instantly": "20% 藥劑恢復立即生效",
        "20% of Flask Recovery applied Instantly": "20% 藥劑恢復立即生效",
        "25% increased Melee Strike Range with this weapon": "此武器近戰打擊範圍提高 25%",
        "25% increased Stun Threshold": "暈眩門檻提高 25%",
        "You cannot be Maimed": "你無法被癱瘓",
        "You cannot be Hindered": "你無法被阻礙",
        "Corrupted Blood cannot be inflicted on you": "你不會受到腐化之血影響",
        "Passives in Radius can be Allocated without being connected to your tree": "半徑內的天賦無需連結天賦樹即可配置",
        "Upgrades Radius to Medium": "半徑升級為中型",
        "Upgrades Radius to Large": "半徑升級為大型",
        "Critical Hits ignore Enemy Monster Elemental Resistances": "暴擊無視敵方怪物元素抗性",
        "Excess Life Recovery from Leech is applied to Energy Shield": "生命偷取的溢出生命回復改為套用至能量護盾",
        "Life Regeneration is applied to Energy Shield instead": "生命回復改為套用至能量護盾",
        "Intimidate enemies in your Presence on Kill": "擊殺時威嚇存在範圍內的敵人",
        "Vaal Pact": "瓦爾冥約",
        "Life Leech is Instant": "生命偷取立即生效",
        "Sanctified": "已祝聖",
        "Grants 1 additional Skill Slot": "賦予 1 個額外技能槽",
        "Lose all Rage on reaching Maximum Rage": "達到最大盛怒時失去所有盛怒",
    }
    if s in exact:
        return exact[s]
    if m_sm := re.match(r"^Small Passive Skills in Radius also grant (.+)$", s):
        return f"半徑內小型天賦額外賦予：{translate_mod_zh(m_sm.group(1))}"
    if m_nb := re.match(r"^Notable Passive Skills in Radius also grant (.+)$", s):
        return f"半徑內核心天賦額外賦予：{translate_mod_zh(m_nb.group(1))}"
    if m_fn := re.match(r"^Passives in [Rr]adius of (.+) can be Allocated without being connected to your tree$", s):
        return f"「{_translate_passive_node_name_zh(m_fn.group(1).strip())}」半徑內的天賦無需連結天賦樹即可配置"
    if m_ring := re.match(r"^Only affects Passives in (.+) Ring$", s):
        return f"僅影響{ZH_RING_MAP.get(m_ring.group(1).strip(), '指定')}環狀範圍內的天賦"
    if m_alloc := re.match(r"^Allocates (.+)$", s):
        return f"配置「{_translate_passive_node_name_zh(m_alloc.group(1).strip())}」"
    if (m_prism := re.match(r"^\+(\d+) to Level of all (.+) Skills$", s)) and m_prism.group(2) != "Melee":
        return f"{ZH_PRISM_SKILL_MAP.get(m_prism.group(2).strip(), '指定')}技能等級 +{m_prism.group(1)}"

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
        (r"^Regenerate ([0-9.]+) Life per second$", r"每秒回復 \1 點生命"),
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
        (r"^Small Passive Skills in Radius have ([0-9.]+)% increased [Ee]ffect$", r"半徑內小型天賦效果提高 \1%"),
        (r"^([0-9.]+)% reduced Effect of Small Passive Skills in Radius$", r"半徑內小型天賦效果降低 \1%"),
        (r"^([0-9.]+)% increased Effect of Notable Passive Skills in Radius$", r"半徑內核心天賦效果提高 \1%"),
        (r"^Notable Passive Skills in Radius have ([0-9.]+)% increased [Ee]ffect$", r"半徑內核心天賦效果提高 \1%"),
        (r"^([0-9.]+)% less Damage$", r"傷害總降 \1%"),
        (r"^([0-9.]+)% less (?:Global )?Defences$", r"全域防禦總降 \1%"),
        (r"^([0-9.]+)% less [Mm]aximum Life$", r"最大生命總降 \1%"),
        (r"^([0-9.]+)% less [Mm]aximum Mana$", r"最大魔力總降 \1%"),
        (r"^([0-9.]+)% less [Mm]aximum Energy Shield$", r"最大能量護盾總降 \1%"),
        (r"^([0-9.]+)% less Movement Speed$", r"移動速度總降 \1%"),
        (r"^([0-9.]+)% less (?:[Mm]aximum )?Spirit$", r"最大精魂總降 \1%"),
        (r"^([0-9.]+) Life Regeneration per second$", r"每秒回復 \1 點生命"),
        (r"^Limited to: (\d+)$", r"限制數量：\1"),
        (r"^Mageblood Legacy \(Silver\): ([0-9.]+)% increased Skill Speed$", r"魔遺（白銀）：技能速度提高 \1%"),
        (r"^Mageblood Legacy \(Quicksilver\): ([0-9.]+)% increased Movement Speed$", r"魔遺（水銀）：移動速度提高 \1%"),
        (r"^Mageblood Legacy \(Diamond\): ([0-9.]+)% increased Critical Hit Chance$", r"魔遺（鑽石）：暴擊率提高 \1%"),
        (
            r"^Mageblood Legacy \(Bismuth\): \+([0-9.]+)% to all Elemental Resistances$",
            r"魔遺（鉍晶）：全部元素抗性 +\1%",
        ),
        (r"^Mageblood Legacy \(Ruby\): \+([0-9.]+)% to Fire Resistance$", r"魔遺（紅玉）：火焰抗性 +\1%"),
        (
            r"^Mageblood Legacy \(Ruby MaxRes\): \+([0-9.]+)% to Maximum Fire Resistance$",
            r"魔遺（紅玉上限）：最大火焰抗性 +\1%",
        ),
        (r"^Mageblood Legacy \(Sapphire\): \+([0-9.]+)% to Cold Resistance$", r"魔遺（藍玉）：冰冷抗性 +\1%"),
        (
            r"^Mageblood Legacy \(Sapphire MaxRes\): \+([0-9.]+)% to Maximum Cold Resistance$",
            r"魔遺（藍玉上限）：最大冰冷抗性 +\1%",
        ),
        (r"^Mageblood Legacy \(Topaz\): \+([0-9.]+)% to Lightning Resistance$", r"魔遺（黃玉）：閃電抗性 +\1%"),
        (
            r"^Mageblood Legacy \(Topaz MaxRes\): \+([0-9.]+)% to Maximum Lightning Resistance$",
            r"魔遺（黃玉上限）：最大閃電抗性 +\1%",
        ),
        (r"^Mageblood Legacy \(Jade\): \+([0-9.]+) to Evasion Rating$", r"魔遺（翡翠）：+\1 閃避值"),
        (r"^Mageblood Legacy \(Stibnite\): ([0-9.]+)% increased Evasion Rating$", r"魔遺（輝銻）：閃避值提高 \1%"),
        (r"^Mageblood Legacy \(Granite\): \+([0-9.]+) to Armour$", r"魔遺（花崗）：+\1 護甲"),
        (r"^Mageblood Legacy \(Basalt\): ([0-9.]+)% increased Armour$", r"魔遺（玄武）：護甲提高 \1%"),
        (
            r"^Gain Deflection Rating equal to ([0-9.]+)% of Evasion Rating$",
            r"獲得等同於閃避值 \1% 的偏斜值",
        ),
        (
            r"^(-?[0-9.]+)% to amount of Damage Prevented by Deflection$",
            r"偏斜防止的傷害量 \1%",
        ),
        (r"^Cannot be Light Stunned by Deflected Hits$", r"無法被偏斜的擊中輕微暈眩"),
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
        (r"^Leeches ([0-9.]+)% of Physical Attack Damage as Life$", r"偷取 \1% 物理攻擊傷害作為生命"),
        (r"^Leech ([0-9.]+)% of Physical Attack Damage as Mana$", r"偷取 \1% 物理攻擊傷害作為魔力"),
        (r"^Leeches ([0-9.]+)% of Physical Attack Damage as Mana$", r"偷取 \1% 物理攻擊傷害作為魔力"),
        (r"^(\d+)% increased Area of Effect for Attacks$", r"攻擊範圍效果提高 \1%"),
        (r"^Culling Strike against Unique Enemies$", r"對傳奇敵人具有撲殺效果"),
        (r"^([0-9.]+)% more [Mm]aximum Physical Attack Damage$", r"最大物理攻擊傷害總增 \1%"),
        (r"^([0-9.]+)% less [Mm]inimum Physical Attack Damage$", r"最小物理攻擊傷害總降 \1%"),
        (r"^([0-9.]+)% additional Physical Damage Reduction$", r"額外獲得 \1% 物理傷害減免"),
        (r"^\+(\d+) to Level of all Skills$", r"所有技能等級 +\1"),
        (r"^\+(\d+) to Level of all Strike Skill Gems$", r"所有打擊技能寶石等級 +\1"),
        (r"^([0-9.]+)% increased Light Radius$", r"照亮範圍提高 \1%"),
        (r"^You lose ([0-9.]+)% of (?:maximum )?Energy Shield per second$", r"每秒失去 \1% 最大能量護盾"),
        (r"^([0-9.]+)% increased Energy Shield Recovery rate$", r"能量護盾回復率提高 \1%"),
        (r"^([0-9.]+)% increased Flask Life Recovery rate$", r"藥劑生命回復率提高 \1%"),
        (r"^Adds (\d+) to (\d+) Fire [Dd]amage to Attacks$", r"攻擊附加 \1 至 \2 點火焰傷害"),
        (r"^([0-9.]+)% increased Life Recovery from Flasks$", r"生命藥劑回復量提高 \1%"),
        (r"^([0-9.]+)% increased Charm Effect Duration$", r"護符效果持續時間延長 \1%"),
        (r"^([0-9.]+)% increased Mana Recovery from Flasks$", r"魔力藥劑回復量提高 \1%"),
        (r"^\+(\d+) to Armour$", r"護甲 +\1"),
        (r"^([0-9.]+)% increased Armour and Evasion$", r"護甲與閃避值提高 \1%"),
        (r"^([0-9.]+)% increased Armour$", r"護甲提高 \1%"),
        (r"^([0-9.]+)% increased Evasion Rating$", r"閃避值提高 \1%"),
        (r"^\+(\d+) to Spirit$", r"精魂 +\1"),
        (r"^Breaks (\d+) Armour on Hit$", r"擊中時破壞 \1 點護甲"),
        (r"^Hits have (\d+)% chance to refresh Bleeding Duration$", r"擊中有 \1% 機率刷新流血持續時間"),
        (r"^Intimidate enemies in your Presence on kill$", r"擊殺時威嚇你存在範圍內的敵人"),
        (r"^Leeches ([0-9.]+)% of Physical Damage as Life$", r"偷取 \1% 物理傷害作為生命"),
        (r"^Purifies on Killing Blow$", r"擊殺時淨化自身"),
        (
            r"^Skills used while Readied have (\d+)% increased Area of Effect$",
            r"蓄勢待發時使用的技能範圍效果提高 \1%",
        ),
        (r"^([0-9.]+)% increased Life Recovery rate$", r"生命回復率提高 \1%"),
        (r"^([0-9.]+)% increased Stun Duration$", r"暈眩持續時間延長 \1%"),
        (r"^([0-9.]+)% increased Cost Efficiency$", r"消耗效率提高 \1%"),
        (r"^([0-9.]+)% increased Effect of Socketed Soul Cores$", r"鑲嵌靈魂核心效果提高 \1%"),
        (r"^([0-9.]+)% increased Effect of Corrupted Rare Jewels$", r"已汙染稀有珠寶效果提高 \1%"),
        (r"^Regenerate ([0-9.]+)% of maximum Life per second$", r"每秒回復 \1% 最大生命"),
        (
            r"^Legacy of Silver \(x2, 1\.4x\): ([0-9.]+)% increased Movement Speed$",
            r"魔遺（雙白銀 1.4x）：移動速度提高 \1%",
        ),
        (
            r"^Legacy of Diamond \(x2, 1\.4x\): ([0-9.]+)% increased Critical Hit Chance$",
            r"魔遺（雙鑽石 1.4x）：暴擊率提高 \1%",
        ),
        (r"^\+(\d+) to Dexterity and Intelligence$", r"敏捷與智慧 +\1"),
        (r"^\+(\d+)% to Cold and Lightning Resistances$", r"冰冷與閃電抗性 +\1%"),
        (
            r"^Hits against you have (\d+)% reduced Critical Hit Chance while you are Chilled$",
            r"你處於冰緩狀態時，對你的擊中暴擊率降低 \1%",
        ),
        (
            r"^Wind Skills which can be boosted by Elemental Ground Surfaces count as being boosted by Shocked Ground$",
            r"可受元素地面強化的風屬性技能視為受到感電地面強化",
        ),
        (r"^(\d+)% reduced Charm Charges used$", r"減少 \1% 護符充能使用"),
        (
            r"^All Mage's Legacies have (\d+)% increased effect per duplicate Mage's Legacy you have$",
            r"每擁有 1 個重複的魔遺，所有魔遺效果提高 \1%",
        ),
        (r"^Grants Skill: Level (\d+) Fangs of Agnar$", r"賦予技能：等級 \1 阿格納爾之牙"),
        (r"^Grants Skill: Level (\d+) Infernal Step$", r"賦予技能：等級 \1 煉獄步伐"),
        (r"^Grants Skill: Level (\d+) Feasting Blade$", r"賦予技能：等級 \1 饗宴之刃"),
        (r"^Grants Skill: Level (\d+) Herald of the Royal Queen$", r"賦予技能：等級 \1 皇家女王之捷"),
        (r"^Grants Skill: Level (\d+) Cast on Charm Use$", r"賦予技能：等級 \1 護符使用時施放"),
        (r"^Has \+(\d+) Charm Slots?$", r"擁有 +\1 個護符欄位"),
        (r"^(\d+(?:\.\d+)?)% increased Charm Charges gained$", r"護符充能獲得增加 \1%"),
        (r"^(\d+(?:\.\d+)?)% reduced Charm Effect Duration$", r"護符效果持續時間縮短 \1%"),
        (r"^(\d+(?:\.\d+)?)% increased Corrupted Charms effect duration$", r"已汙染護符效果持續時間增加 \1%"),
        (
            r"^Skills from Corrupted Gems have (\d+(?:\.\d+)?)% increased Cost Efficiency during any Flask Effect$",
            r"任何藥劑效果期間，已汙染寶石技能的消耗效率增加 \1%",
        ),
        (r"^Grants Skill: Level (\d+) Flamewalker$", r"賦予技能：等級 \1 烈焰行者"),
        (r"^Grants Skill: Level (\d+) Lightning Bolt$", r"賦予技能：等級 \1 閃電箭"),
        (r"^Grants Skill: Level (\d+) Untether$", r"賦予技能：等級 \1 釋放束縛"),
        (r"^Grants Skill: Level (\d+) Valako's Charge$", r"賦予技能：等級 \1 瓦拉科的充能"),
        (r"^Grants Skill: Level (\d+) Blink$", r"賦予技能：等級 \1 閃現"),
        (r"^Grants Skill: Level (\d+) Herald of Blood$", r"賦予技能：等級 \1 鮮血之捷"),
        (r"^Grants Skill: Level (\d+) Cast on Critical$", r"賦予技能：等級 \1 暴擊時施放"),
        (r"^-1 Prefix Modifier allowed$", r"允許的前綴詞綴 -1"),
        (r"^-1 Suffix Modifier allowed$", r"允許的後綴詞綴 -1"),
        (r"^Vaal Pact$", r"瓦爾冥約"),
        (
            r"^(\d+(?:\.\d+)?)% of Physical damage dealt by your Hits causes Blood Loss$",
            r"你的擊中造成的物理傷害的 \1% 造成失血",
        ),
        (r"^(\d+(?:\.\d+)?)% increased Attribute Requirements$", r"能力值需求提高 \1%"),
        (
            r"^Deal (\d+(?:\.\d+)?)% of Overkill damage to enemies within 2 metres of the enemy killed$",
            r"將擊殺溢傷的 \1% 傷害施加於被擊殺敵人 2 公尺內的敵人",
        ),
        (r"^Bleeding Enemies you Kill with Hits Shatter$", r"你以擊中擊殺的流血敵人會粉碎"),
        (r"^Critical Hits Ignore Enemy Monster Lightning Resistance$", r"暴擊無視敵人閃電抗性"),
        (r"^Trigger Lightning Bolt Skill on Critical Hit$", r"暴擊時觸發閃電箭技能"),
        (r"^Reveal Weaknesses against Rare and Unique enemies$", r"揭露稀有與傳奇敵人的弱點"),
        (r"^Eat a Soul when you Hit an enemy with an Open Weakness$", r"擊中有暴露弱點的敵人時吞噬靈魂"),
        (
            r"^(\d+(?:\.\d+)?)% of damage taken from enemies with an Open Weakness Recouped as Life$",
            r"承受有暴露弱點敵人傷害的 \1% 轉化為生命恢復",
        ),
        (r"^Possessed by Spirit Of The Boar$", r"受到野豬之靈附體"),
        (r"^Cannot be Heavy Stunned while Sprinting$", r"衝刺時不會受到重度暈眩"),
        (r"^(\d+) to (\d+) Physical Thorns damage$", r"\1 至 \2 點物理荊棘傷害"),
        (r"^Flammability cannot be inflicted on you$", r"你不會受到易燃狀態影響"),
        (r"^\+(\d+(?:\.\d+)?)% of Armour also applies to Fire Damage$", r"+\1% 護甲亦套用於火焰傷害"),
        (r"^\+(\d+(?:\.\d+)?)% of Armour also applies to Elemental Damage$", r"+\1% 護甲亦套用於元素傷害"),
        (
            r"^(\d+(?:\.\d+)?)% of Physical damage from Hits taken as Lightning damage$",
            r"擊中承受的 \1% 物理傷害轉為閃電傷害",
        ),
        (r"^(-?\d+(?:\.\d+)?)% to Lightning Resistance$", r"閃電抗性 \1%"),
        (r"^\+(\d+)% to Fire and Lightning Resistances$", r"火焰與閃電抗性 +\1%"),
        (r"^(\d+(?:\.\d+)?)% increased Critical Damage Bonus while Shocked$", r"處於感電狀態時暴擊傷害加成提高 \1%"),
        (
            r"^Wind Skills which can be boosted by Elemental Ground Surfaces count as being boosted by Ignited Ground$",
            r"可受元素地面強化的風屬性技能視為受到點燃地面強化",
        ),
        (r"^(\d+(?:\.\d+)?)% increased Armour and Energy Shield$", r"護甲與能量護盾提高 \1%"),
        (r"^(\d+(?:\.\d+)?)% increased Magnitude of Bleeding you inflict$", r"你造成的流血強度提高 \1%"),
        (r"^(\d+(?:\.\d+)?)% increased Flask Charges used$", r"藥劑充能消耗提高 \1%"),
        (r"^(\d+(?:\.\d+)?)% increased Flask Charges gained$", r"藥劑充能獲取提高 \1%"),
        (r"^Gain (\d+(?:\.\d+)?) Glory per second during Life Flasks$", r"生命藥劑作用期間每秒獲得 \1 榮耀"),
        (
            r"^Gain (\d+(?:\.\d+)?) Rage when a Life Flask Ends if you have at least 200 Strength$",
            r"力量達 200 以上時，生命藥劑結束時獲得 \1 層盛怒",
        ),
        (r"^When you kill a Rare monster, you gain its Modifiers for 60 seconds$", r"擊殺稀有怪物時獲得其詞綴 60 秒"),
        (r"^Skills have (-?\d+(?:\.\d+)?) seconds to Cooldown$", r"技能冷卻時間 \1 秒"),
        (r"^(\d+(?:\.\d+)?)% of Damage taken Recouped as Mana$", r"承受傷害的 \1% 轉化為魔力恢復"),
        (r"^(\d+(?:\.\d+)?)% reduced Movement Speed Penalty while Readied$", r"蓄勢待發時移動速度懲罰減少 \1%"),
        (r"^(\d+(?:\.\d+)?)% increased Skill Effect Duration$", r"技能效果持續時間延長 \1%"),
        (r"^(\d+(?:\.\d+)?)% increased Cooldown Recovery Rate$", r"冷卻回復速度提高 \1%"),
        (r"^(\d+(?:\.\d+)?)% increased Movement Speed when on Full Life$", r"滿血時移動速度提高 \1%"),
        (r"^(\d+(?:\.\d+)?)% increased Evasion Rating when on Full Life$", r"滿血時閃避值提高 \1%"),
        (r"^Grants Skill: Raise Shield$", r"賦予技能：舉盾"),
        (
            r"^Hits with this Weapon have (\d+(?:\.\d+)?) to (\d+(?:\.\d+)?) Added Cold Damage per Player Level$",
            r"此武器擊中時每級附加 \1 至 \2 冰冷傷害",
        ),
        (
            r"^Hits with this Weapon Penetrate (\d+)% Cold Resistance against Frozen Enemies$",
            r"此武器擊中冰凍敵人時穿透 \1% 冰冷抗性",
        ),
        (r"^(\d+(?:\.\d+)?)% increased Immobilisation Buildup$", r"定身累積提高 \1%"),
        (
            r"^Life Leech recovers based on your Cold damage as well as Physical damage$",
            r"生命偷取同時依據冰冷傷害與物理傷害回復",
        ),
        (r"^Bejewelled$", r"鑲寶"),
        (r"^No Physical Damage$", r"無物理傷害"),
        (r"^Adds (\d+) to (\d+) Fire Damage$", r"附加 \1 至 \2 火焰傷害"),
        (r"^Adds (\d+) to (\d+) Cold Damage$", r"附加 \1 至 \2 冰冷傷害"),
        (r"^Adds (\d+) to (\d+) Lightning Damage$", r"附加 \1 至 \2 閃電傷害"),
        (r"^Adds (\d+) to (\d+) Chaos Damage$", r"附加 \1 至 \2 混沌傷害"),
        (r"^Hits with this Weapon always Ignite targets that are on Full Life$", r"此武器擊中滿血目標時必定點燃"),
        (
            r"^Gain (\d+(?:\.\d+)?)% of Damage as Extra Fire Damage per Sacrificial Flame$",
            r"每層獻祭之焰獲得 \1% 傷害的額外火焰傷害",
        ),
        (
            r"^Gain 1 Frenzy Charge every 1 second while at maximum Sacrificial Flame$",
            r"處於最大獻祭之焰時每秒獲得 1 顆狂怒球",
        ),
        (r"^Bleeding you inflict deals damage (\d+)% faster$", r"你造成的流血傷害加速 \1%"),
        (r"^(\d+(?:\.\d+)?)% increased Attack Speed while Leeching$", r"偷取時攻擊速度提高 \1%"),
        (r"^Life Leech effects are not removed when Unreserved Life is Filled$", r"未保留生命回滿時不移除生命偷取效果"),
        (r"^(\d+(?:\.\d+)?)% increased Block chance$", r"格擋機率提高 \1%"),
        (r"^\+(\d+(?:\.\d+)?)% to maximum Block chance$", r"最大格擋機率 +\1%"),
        (r"^Enemies in your Presence have double Power$", r"你周圍的敵人力量翻倍"),
        (
            r"^Gain Redblade Ferocity for 8 seconds when your Warcry counts at least 20 Power$",
            r"當你的戰吼計數至少 20 力量時，獲得 8 秒紅刃狂暴",
        ),
        (r"^Leeches (\d+(?:\.\d+)?)% of Physical Damage as Life$", r"偷取 \1% 物理傷害作為生命"),
        (r"^\+(\d+(?:\.\d+)?)% to Critical Hit Chance$", r"暴擊率 +\1%"),
        (r"^\+(\d+(?:\.\d+)?)% to Critical Damage Bonus$", r"暴擊傷害加成 +\1%"),
        (r"^\+(\d+) to Strength and Dexterity$", r"力量與敏捷 +\1"),
        (r"^\+(\d+) to Stun Threshold$", r"暈眩門檻 +\1"),
        (
            r"^(\d+(?:\.\d+)?)% increased Damage for each type of Elemental Ailment on Enemy$",
            r"敵人每有一種元素異常狀態，傷害提高 \1%",
        ),
        (
            r"^Wind Skills which can be boosted by Elemental Ground Surfaces have:$",
            r"可受元素地面強化之風類技能獲得：",
        ),
        (
            r"^(\d+(?:\.\d+)?)% chance to count as being boosted by Ignited Ground$",
            r"\1% 機率視為受到點燃地面強化",
        ),
        (
            r"^(\d+(?:\.\d+)?)% chance to count as being boosted by Shocked Ground$",
            r"\1% 機率視為受到感電地面強化",
        ),
        (
            r"^(\d+(?:\.\d+)?)% chance to count as being boosted by Chilled Ground$",
            r"\1% 機率視為受到冰緩地面強化",
        ),
    ]
    for pat, rep in pats:
        if re.match(pat, s):
            return re.sub(pat, rep, s)
    raise AssertionError(f"Untranslated MAA item mod line: {s!r}")


# Only uniques the general Acts 1–6 / Early / Mid guide actually ships, each checked against Priority-1 datamine.
# Any other unique falls back to the neutral default line in `_general_stage_gear_text`.
_GENERAL_UNIQUE_ROLE_ZH: dict[str, str] = {
    # Blood_Price.txt:57-77 and 1.0.0 history (:290-295): Armour, Life, added phys from Life Cost, Presence reservation, Blood Magic.
    "Blood Price": "提供祭血術免耗魔（裝備前務必備好物理生命偷取），並依技能耗血附加物理傷與敵人生命保留；插槽補混沌抗或生命符文。",
    # Cloak_of_Flame.txt:61-77 and 0.4.0 history (:319-320): +30-50% Fire Res, 50% of Physical Damage taken as Fire.
    "Cloak of Flame": "承受的 50% 物理傷轉火焰傷並補火抗，大幅拉高物理生存；插槽插肉體符文撐血。",
    # Hinekoras_Sight.txt:12-31 and 1.0.0 history (:303-308): attributes, 500-1000 Accuracy/Evasion, Cannot be Blinded,
    # Inevitable Attack Critical Hits (Keywords.txt:5660: re-roll Critical Hit chance until it succeeds).
    "Hinekora's Sight": "提供絕對暴擊、免致盲與高額命中／閃避，一次解決雙手劍命中需求。",
}


def _general_stage_gear_text(
    stage_num: int,
    skey: str,
    it: dict,
    tier_tag: str,
    anoint: str,
    *,
    has_blood_magic: bool,
    has_passive_bm: bool = False,
    equipped_skills: frozenset[str] | None = None,
) -> str:
    """Concise, practical zh-TW equipment pointers for Acts 1–6 and Early/Mid Endgame (Stages 1–8)."""
    if it["rarity"] == "Unique":
        name_zh = ZH_UNIQUE_MAP[it["name"]]
        role_zh = _GENERAL_UNIQUE_ROLE_ZH.get(it["name"], "核心傳奇裝備。")
        return f"{_CLR_GOLD}{{{tier_tag}：}}{name_zh}｜{role_zh}{anoint}"

    if skey == "Weapon1":
        return f"{_CLR_WS1}{{{tier_tag}套裝 I 雙手劍：}}高物傷、攻速、暴擊率；插槽插鍛鐵符文。"
    if skey == "Weapon2":
        if stage_num == 1:
            return f"{_CLR_WS2}{{第 1 章雙手劍：}}高物理秒傷（％物傷、附加物傷、攻速）；插槽插鍛鐵符文。"
        if stage_num <= 6:
            return f"{_CLR_WS2}{{第 {stage_num} 章雙手劍：}}高物理秒傷（％物傷、附加物傷、攻速、暴擊率、近戰等級）；插鍛鐵符文。"
        return (
            f"{_CLR_WS2}{{{tier_tag}雙手劍：}}高物理秒傷（％物傷、附加物傷、近戰等級、暴擊率、攻速）；插高階鍛鐵符文。"
        )
    if skey == "Offhand2":
        bdef = v2items.BASES.get(it["base"])
        if bdef and bdef.item_class == "Shields":
            return f"{_CLR_WS2}{{{tier_tag}副手盾牌：}}最大生命 ＞ 元素抗性 ＞ 格擋率 ＞ 護甲。"
        return f"{_CLR_WS2}{{{tier_tag}副手雙手劍：}}高物理秒傷（％物傷、附加物傷、攻速、暴擊率）；插鍛鐵符文。"

    if stage_num <= 6:
        rare_camp = {
            "Helm1": f"{_CLR_SHARED}{{頭盔：}}最大生命 ＞ 元素抗性 ＞ 護甲／閃避 ＞ 最大魔力或回血。",
            "BodyArmour1": f"{_CLR_SHARED}{{胸甲：}}最大生命 ＞ 元素抗性 ＞ 護甲／閃避；插肉體或抗性符文。",
            "Gloves1": f"{_CLR_SHARED}{{手套：}}最大生命 ＞ 元素抗性 ＞ 附加物傷 ＞ 攻速（有物攻偷血更佳）。",
            "Boots1": f"{_CLR_SHARED}{{鞋子：}}移動速度 ＞ 最大生命 ＞ 元素抗性 ＞ 護甲／閃避。",
            "Amulet1": (
                f"{_CLR_GOLD}{{項鍊：}}補力量／敏捷／智慧 ＞ 最大生命 ＞ 元素抗性 ＞ 回魔（有精魂／近戰等級佳）。{anoint}"
            ),
            "Ring1": (
                f"{_CLR_SHARED}{{戒指 1：}}最大生命 ＞ 元素抗性 ＞ 附加物傷 ＞ 回魔或回血。"
                if stage_num == 1
                else f"{_CLR_SHARED}{{戒指 1：}}最大生命 ＞ 元素抗性 ＞ 物攻生命偷取 ＞ 附加物傷 ＞ 補屬性。"
            ),
            "Ring2": (
                f"{_CLR_SHARED}{{戒指 2：}}最大生命 ＞ 元素抗性 ＞ 附加物傷 ＞ 回魔或最大魔力。"
                if stage_num == 1
                else f"{_CLR_SHARED}{{戒指 2：}}最大生命 ＞ 元素抗性 ＞ 最大魔力／回魔 ＞ 附加物傷（有物攻吸魔更好，非必要）。"
            ),
            "Belt1": f"{_CLR_SHARED}{{腰帶：}}最大生命 ＞ 元素抗性 ＞ 護甲／力量／暈眩門檻。",
        }
        return rare_camp[skey]

    # Early (Stage 7) & Mid Endgame (Stage 8) general rare pointers
    bm_helm_warn = (
        f"\n{_CLR_WARN}{{注意：}}換下血之代價前務必先備好物理生命偷取並點出天賦「祭血術」。" if has_passive_bm else ""
    )
    rare_em = {
        "Helm1": f"{_CLR_SHARED}{{頭盔：}}最大生命 ＞ 元素／混沌抗性 ＞ 護甲／閃避 ＞ 暴擊率；插肉體或抗性符文。{bm_helm_warn}",
        "BodyArmour1": f"{_CLR_SHARED}{{胸甲：}}最大生命 ＞ 元素／混沌抗性 ＞ 護甲／閃避；插肉體或抗性符文。",
        "Gloves1": f"{_CLR_SHARED}{{手套：}}最大生命 ＞ 物攻生命偷取 ＞ 附加物傷 ＞ 攻速／近戰等級 ＞ 抗性；插肉體或抗性符文。",
        "Boots1": f"{_CLR_SHARED}{{鞋子：}}移動速度 ＞ 最大生命 ＞ 元素／混沌抗性 ＞ 護甲／閃避；插肉體或抗性符文。",
        "Amulet1": f"{_CLR_GOLD}{{項鍊：}}最大生命 ＞ 近戰技能等級 ＞ 補力量／敏捷／智慧 ＞ 元素抗性。{anoint}",
        "Ring1": f"{_CLR_SHARED}{{戒指 1：}}補滿元素／混沌抗性 ＞ 最大生命 ＞ 附加物傷 ＞ 物攻生命偷取。",
        "Ring2": (
            f"{_CLR_SHARED}{{戒指 2：}}補滿元素／混沌抗性 ＞ 最大生命 ＞ 附加物傷 ＞ 補缺口屬性。"
            if has_blood_magic
            else f"{_CLR_SHARED}{{戒指 2：}}補滿元素／混沌抗性 ＞ 最大生命 ＞ 物攻魔力偷取 ＞ 附加物傷。"
        ),
        "Belt1": f"{_CLR_SHARED}{{腰帶：}}最大生命 ＞ 元素／混沌抗性 ＞ 力量／護甲／暈眩門檻。",
    }
    return rare_em[skey]


def stage_gear_notes(
    stage_num: int,
    gear_list: list[dict] | None = None,
    *,
    use_laviangas: bool = False,
    use_cradle_of_blood: bool = False,
    use_valakos_roar: bool = False,
    has_blood_magic: bool | None = None,
    has_passive_bm: bool = False,
    equipped_skills: frozenset[str] | None = None,
    clear_skill_mode: str = "cyclone",
    ws1_mastery_nid: str | None = None,
) -> list[dict]:
    has_real_gear = bool(gear_list) and any(not it["slot"].startswith("Jewel") for it in (gear_list or ()))
    if stage_num <= 6 and not has_real_gear:
        wep_note = (
            "高物理秒傷雙手劍（％物傷、附加物傷、攻速）；插槽插鍛鐵符文。"
            if stage_num == 1
            else "高物理秒傷雙手劍（％物傷、附加物傷、攻速、暴擊率、近戰等級）；插鍛鐵符文。"
        )
        slots = [SE.make_inventory_slot("Weapon1", f"{_CLR_WS1}{{第 {stage_num} 章雙手劍：}}{wep_note}")]
        if stage_num >= 2:
            slots.append(
                SE.make_inventory_slot(
                    "Weapon2",
                    f"{_CLR_WS2}{{套裝 II 共用雙手劍：}}鎖定同一把雙手劍給套裝 I 與 II。",
                )
            )
        slots.extend(
            [
                SE.make_inventory_slot(
                    "BodyArmour1", f"{_CLR_SHARED}{{胸甲：}}最大生命 ＞ 元素抗性 ＞ 護甲／閃避；插肉體或抗性符文。"
                ),
                SE.make_inventory_slot(
                    "Helm1", f"{_CLR_SHARED}{{頭盔：}}最大生命 ＞ 元素抗性 ＞ 護甲／閃避 ＞ 最大魔力或回血。"
                ),
                SE.make_inventory_slot(
                    "Gloves1", f"{_CLR_SHARED}{{手套：}}最大生命 ＞ 元素抗性 ＞ 附加物傷 ＞ 攻速（有物攻偷血更佳）。"
                ),
                SE.make_inventory_slot(
                    "Boots1", f"{_CLR_SHARED}{{鞋子：}}移動速度 ＞ 最大生命 ＞ 元素抗性 ＞ 護甲／閃避。"
                ),
                SE.make_inventory_slot(
                    "Amulet1",
                    f"{_CLR_GOLD}{{項鍊：}}補力量／敏捷／智慧 ＞ 最大生命 ＞ 元素抗性 ＞ 回魔（有精魂／近戰等級佳）。",
                ),
                SE.make_inventory_slot(
                    "Ring1", f"{_CLR_SHARED}{{戒指 1：}}最大生命 ＞ 元素抗性 ＞ 物攻生命偷取 ＞ 附加物傷。"
                ),
                SE.make_inventory_slot(
                    "Ring2", f"{_CLR_SHARED}{{戒指 2：}}最大生命 ＞ 元素抗性 ＞ 物攻魔力偷取 ＞ 附加物傷。"
                ),
                SE.make_inventory_slot(
                    "Belt1", f"{_CLR_SHARED}{{腰帶：}}最大生命 ＞ 元素抗性 ＞ 護甲／力量／暈眩門檻。"
                ),
                SE.make_inventory_slot(
                    "Flask1", f"{_CLR_WS2}{{生命藥劑：}}換當前最高階生命藥劑（洗低血立即回復）。", slot_x=0
                ),
                SE.make_inventory_slot("Flask1", f"{_CLR_SHARED}{{魔力藥劑：}}換當前最高階魔力藥劑。", slot_x=1),
                SE.make_inventory_slot("Charm1", f"{_CLR_GOLD}{{護符：}}解凍護符（依頭目可換岩石防暈或止血防流血）。"),
            ]
        )
        return slots

    assert gear_list is not None
    by_slot = {it["slot"]: it for it in gear_list}
    tier_tag = (
        f"第 {stage_num} 章" if stage_num <= 6 else {7: "終局前期", 8: "終局中期", 9: "終局後期", 10: "頂配"}[stage_num]
    )
    eff_bm_se = (
        (stage_num >= 8 or any(str(it.get("name") or "") == "Blood Price" for it in gear_list))
        if has_blood_magic is None
        else bool(has_blood_magic)
    )
    use_general_pointers = stage_num <= 8
    slots: list[dict] = []
    has_distinct_ws1 = "Weapon1" in by_slot
    _clr_mode_norm = str(clear_skill_mode or "cyclone").strip().lower()
    for skey in (
        "Weapon1",
        "Weapon2",
        "Offhand2",
        "Helm1",
        "BodyArmour1",
        "Gloves1",
        "Boots1",
        "Amulet1",
        "Ring1",
        "Ring2",
        "Belt1",
    ):
        it = by_slot.get(skey)
        if not it:
            continue
        if it["rarity"] == "Unique":
            v2items.assert_unique_obtainable(it["name"])
        anoint_nm = str(it.get("anoint_name") or "").strip()
        anoint = f"\n塗油：{_translate_passive_node_name_zh(anoint_nm)}" if anoint_nm else ""
        if skey == "Weapon2" and stage_num >= 2 and not has_distinct_ws1:
            if _clr_mode_norm == "eviscerate":
                if equipped_skills is None or "Rending Dash" in equipped_skills:
                    _ws1_clr_lbl = "風切突刺＋剔骨"
                else:
                    _ws1_clr_lbl = "剔骨"
            elif _clr_mode_norm == "infernal_step":
                _ws1_clr_lbl = "煉獄步伐"
            elif equipped_skills is None or "Cyclone" in equipped_skills:
                _ws1_clr_lbl = (
                    "風切突刺＋旋風斬" if (equipped_skills is None or "Rending Dash" in equipped_skills) else "旋風斬"
                )
            else:
                _ws1_clr_lbl = "風切突刺＋充能斬" if "Rending Dash" in equipped_skills else "充能斬"
            _ws1_m_txt = (
                "吃「毀滅」近戰濺射與套裝 I 清怪天賦"
                if ws1_mastery_nid == "32805"
                else "吃「精確」降移動施放懲罰與套裝 I 清怪天賦"
            )
            _ws3_gt_note = (
                f"\n{_CLR_GOLD}{{【套裝 III 雙持綠牙】}}器藝大師第 3 套武器主副手各裝備 1 把「綠牙（庇護長劍）」，施放「交鋒」必須命中敵人才能觸發招架與 3 顆狂怒球。"
                if (equipped_skills is not None and "Engage" in equipped_skills)
                else ""
            )
            slots.append(
                SE.make_inventory_slot(
                    "Weapon1",
                    f"{_CLR_WS1}{{【套裝 I】清怪（{_ws1_clr_lbl}）：}}與套裝 II 共用同一把雙手劍，{_ws1_m_txt}。{_ws3_gt_note}",
                )
            )
        if use_general_pointers:
            txt = _general_stage_gear_text(
                stage_num,
                skey,
                it,
                tier_tag,
                anoint,
                has_blood_magic=eff_bm_se,
                has_passive_bm=has_passive_bm,
                equipped_skills=equipped_skills,
            )
        else:
            augs_part = f"｜符文：{'、'.join(ZH_AUG_MAP[a] for a in it['augments'])}" if it["augments"] else ""
            base_zh = ZH_BASE_MAP[it["base"]]
            name_zh = (
                ZH_UNIQUE_MAP[it["name"]] if it["rarity"] == "Unique" else _rare_slot_display_name_zh(skey, it["base"])
            )
            base_def = v2items.BASES.get(it["base"])
            impl_zh = (
                [translate_mod_zh(x) for x in base_def.implicit_lines] if (base_def and base_def.implicit_lines) else []
            )
            impl_prefix = ("基底詞綴：" + "；".join(impl_zh) + "\n") if impl_zh else ""
            mods_zh = re.sub(r"：；", "：", "；".join(translate_mod_zh(x) for x in it["lines"]))
            # Effective modifier lines collapse duplicate legacies. Restore the
            # purchase quantities from make_mageblood's uncollapsed selection.
            if it.get("name") == "Mageblood" and (match := re.search(r"Mageblood \(([^;]+);", it.get("notes") or "")):
                picks = match[1].split(", ")
                for line in it["lines"]:
                    if legacy := re.match(r"Mageblood Legacy \(([^)]+)\)", line):
                        count = picks.count(legacy[1])
                        if count > 1:
                            translated = translate_mod_zh(line)
                            label = "雙" if count == 2 else f"{count} 顆"
                            mods_zh = mods_zh.replace(translated, translated.replace("魔遺（", f"魔遺（{label}", 1))

            bm_helm_extra = (
                f"\n{_CLR_WARN}{{注意：}}換下血之代價前務必先備好物理生命偷取並點出天賦「祭血術」。"
                if (skey == "Helm1" and has_passive_bm and it["name"] != "Blood Price")
                else ""
            )
            ws3_w2_extra = (
                f"\n{_CLR_GOLD}{{【套裝 III 雙持綠牙】}}第 3 套武器主副手各裝 1 把「綠牙（庇護長劍）」專放「交鋒」（必須命中才給招架與 3 球）。"
                if (
                    skey == "Weapon2" and stage_num >= 9 and equipped_skills is not None and "Engage" in equipped_skills
                )
                else ""
            )
            hdr_clr = _CLR_WS1 if skey == "Weapon1" else (_CLR_WS2 if skey in ("Weapon2", "Offhand2") else _CLR_GOLD)
            txt = f"{hdr_clr}{{{tier_tag}：}}{name_zh}（{base_zh}）{augs_part}\n{impl_prefix}{mods_zh}{anoint}{bm_helm_extra}{ws3_w2_extra}"
        if skey == "Offhand2":
            export_slot = "Weapon1" if stage_num == 1 else "Weapon2"
            slot_x_val = 1
        elif skey == "Weapon2" and stage_num == 1:
            export_slot = "Weapon1"
            slot_x_val = 0
        else:
            export_slot = skey
            slot_x_val = 0
        slots.append(
            SE.make_inventory_slot(
                export_slot,
                txt,
                slot_x=slot_x_val,
                unique_name=(it["name"] if it["rarity"] == "Unique" else None),
            )
        )
    if stage_num <= 6:
        slots.append(
            SE.make_inventory_slot(
                "Flask1",
                "<green>{生命藥劑：}隨時更換當前可裝備的最高階生命藥劑（優先洗出立即回復或加速回復）。",
                slot_x=0,
            )
        )
        slots.append(
            SE.make_inventory_slot(
                "Flask1",
                "<rgb(110, 195, 255)>{魔力藥劑：}隨時更換當前可裝備的最高階魔力藥劑（維持主要技能與戰吼續航）。",
                slot_x=1,
            )
        )
    else:
        slots.append(
            SE.make_inventory_slot("Flask1", "<green>{生命藥劑：}終極生命藥劑（低血時立即回復，20% 品質）。", slot_x=0)
        )
        if eff_bm_se and use_cradle_of_blood:
            slots.append(
                SE.make_inventory_slot(
                    "Flask1",
                    "<orange>{手動爆發血瓶：}鮮血搖籃（貧血藥劑，20% 品質；祭血術施放前扣生命集充能，滅世天切爆發前手動飲用，消耗全部充能獲得鮮血之井額外物理傷害 10 秒）。",
                    slot_x=1,
                    unique_name="Cradle of Blood",
                )
            )
        elif (not eff_bm_se) and use_laviangas:
            slots.append(
                SE.make_inventory_slot(
                    "Flask1",
                    "<orange>{自動魔力藥劑：}拉維安加之泉（20% 品質，常駐回復魔力）。",
                    slot_x=1,
                    unique_name="Lavianga's Spirits",
                )
            )
        else:
            slots.append(
                SE.make_inventory_slot(
                    "Flask1",
                    "<rgb(110, 195, 255)>{魔力藥劑：}免用（祭血術改以生命施放技能）。"
                    if eff_bm_se
                    else "<rgb(110, 195, 255)>{備用魔力藥劑：}終極魔力藥劑。",
                    slot_x=1,
                )
            )
    belt_it = by_slot.get("Belt1")
    belt_lines = list(belt_it.get("lines") or ()) if belt_it else []
    belt_charm_slots = 1
    belt_extra_charms = 0
    for bln in belt_lines:
        m_cs = re.search(r"Has\s+(\d+)\s+Charm\s+Slot", bln, re.IGNORECASE)
        if m_cs:
            belt_charm_slots = max(1, int(m_cs.group(1)))
        m_ex = re.search(r"Has\s+\+(\d+)\s+Charm\s+Slot", bln, re.IGNORECASE)
        if m_ex:
            belt_extra_charms += int(m_ex.group(1))
    # Act 2 Valley of the Titans Clan Relic permanently grants +1 Charm Slot from Act 2 onward (capped at 3 in PoE2).
    charm_slots = min(3, belt_charm_slots + belt_extra_charms + (1 if stage_num >= 2 else 0))
    _wc_stun_suffix = "，保護滅世天切蓄力" if stage_num >= 5 else ""
    if use_valakos_roar and stage_num >= 7:
        slots.append(
            SE.make_inventory_slot(
                "Charm1",
                "<rgb(255, 165, 60)>{護符 1（核心產球引擎）：}瓦拉庫的咆哮（傳奇黃玉護符；配雷語物轉電受擊觸發，每次使用給 1 顆狂怒球＋25% 閃電抗性）。",
                slot_x=0,
            )
        )
        if charm_slots >= 2:
            slots.append(
                SE.make_inventory_slot(
                    "Charm1",
                    "<rgb(110, 195, 255)>{護符 2：}解凍護符（受冰凍時觸發，免疫冰凍 3 秒）。",
                    slot_x=1,
                )
            )
        if charm_slots >= 3:
            slots.append(
                SE.make_inventory_slot(
                    "Charm1",
                    f"<rgb(110, 195, 255)>{{護符 3：}}岩石護符（受暈眩時觸發，免疫暈眩 3 秒{_wc_stun_suffix}）。",
                    slot_x=2,
                )
            )
    elif charm_slots >= 3:
        slots.append(
            SE.make_inventory_slot(
                "Charm1",
                "<rgb(110, 195, 255)>{護符 1（3 格之一，魔血 2 格＋第 2 章聖物 +1 格）：}解凍護符（受冰凍時觸發，免疫冰凍 3 秒）。",
                slot_x=0,
            )
        )
        slots.append(
            SE.make_inventory_slot(
                "Charm1",
                f"<rgb(110, 195, 255)>{{護符 2（3 格之二）：}}岩石護符（受暈眩時觸發，免疫暈眩 3 秒{_wc_stun_suffix}）。",
                slot_x=1,
            )
        )
        slots.append(
            SE.make_inventory_slot(
                "Charm1",
                "<rgb(110, 195, 255)>{護符 3（3 格之三）：}止血護符（開始流血時觸發，免疫流血 3 秒；依詞綴可換絕緣防感電）。",
                slot_x=2,
            )
        )
    elif charm_slots >= 2:
        slots.append(
            SE.make_inventory_slot(
                "Charm1",
                "<rgb(110, 195, 255)>{護符 1（腰帶 1 格＋第 2 章聖物 +1 格）：}解凍護符（受冰凍時觸發，免疫冰凍 3 秒）。",
                slot_x=0,
            )
        )
        slots.append(
            SE.make_inventory_slot(
                "Charm1",
                f"<rgb(110, 195, 255)>{{護符 2（第 2 章聖物解鎖）：}}岩石護符（受暈眩時觸發，免疫暈眩 3 秒{_wc_stun_suffix}）。",
                slot_x=1,
            )
        )
    else:
        slots.append(
            SE.make_inventory_slot(
                "Charm1",
                "<rgb(110, 195, 255)>{護符（1 格）：}解凍護符（受冰凍時觸發，免疫冰凍 3 秒；第 2 章聖物後加裝岩石護符防暈）。",
            )
        )
    return slots


# ---------------------------------------------------------------------------
# Stage & Gear Legality Gates
# ---------------------------------------------------------------------------


def assert_stage_legal(
    stage_num: int,
    sbar: list[tuple[str, list[str], str]],
    clv: int,
    ts: int,
    td: int,
    ti: int,
    max_st: int,
    sp_cap: int,
    *,
    no_reservation_skills: Iterable[str] = (),
    extra_skill_slots: int = 0,
) -> tuple[int, tuple[int, int, int]]:
    max_sups = 2 if stage_num == 1 else (3 if stage_num in (2, 3) else (4 if stage_num <= 6 else 5))
    seen_lineage: set[str] = set()
    no_res_set = set(no_reservation_skills)
    # Hard PoE2 1.0 Skill Gem slot cap (`CalcSetup.lua:1026`: 9 base + Unset Rings; item/ascendancy-granted = 0 slots).
    slot_entries = [
        GM.SkillBarEntry(
            name=sk,
            supports=tuple(sups),
            source=("Item:Granted" if sk in no_res_set else ""),
            is_ascendancy_granted=(
                sk
                in (
                    "Summon Squire",
                    "Liberator's Chariot",
                    "Honourbound Blade",
                    "Forge of the Molten One",
                    "Conduit of the Stormy Seas",
                    "Tempest of the Snowy Peaks",
                )
            ),
        )
        for sk, sups, _ in sbar
    ]
    slot_errs = GM.validate_skill_gem_slot_budget(
        slot_entries, max_skill_slots=GM.BASE_SKILL_GEM_SLOTS + int(extra_skill_slots)
    )
    assert not slot_errs, f"Stage {stage_num} Skill Gem slot cap exceeded: {slot_errs}"
    _sp_30 = {
        "Herald of Blood",
        "Herald of Ash",
        "Herald of Ice",
        "Herald of Thunder",
        "Wind Dancer",
        "Combat Frenzy",
        "Berserk",
        "Attrition",
        "Jagged Edge",
        "Charge Regulation",
        "Seething Metal",
    }
    _sp_banner = {"War Banner", "Dread Banner", "Defiance Banner"}
    _sp_60 = {"Blink", "Blasphemy"}
    _sp_100 = {"Cast on Critical"}
    _allow_empty_skills = {
        "Berserk",
        "Attrition",
        "Blood Rage",
        "Jagged Edge",
        "Charge Regulation",
        "Wind Dancer",
        "Herald of Ash",
        "Summon Squire",
        "Vulnerability",
        "Elemental Weakness",
    }
    sp_used = 0
    for sk, sups, _ in sbar:
        assert len(sups) >= 1 or (sk in _allow_empty_skills), f"Stage {stage_num} {sk} has EMPTY support list!"
        assert len(sups) <= max_sups, f"Stage {stage_num} {sk} has {len(sups)} supports > cap {max_sups}"
        if sk not in no_res_set:
            if sk in _sp_30:
                sp_used += 30
            elif sk in _sp_banner:
                sp_used += 27 if stage_num >= 7 else 30
            elif sk in _sp_60:
                sp_used += 60
            elif sk in _sp_100:
                sp_used += 100
        min_lv = _CORE_GEM_META[sk].min_level
        assert GM.GEM_REQ_LV[min_lv] <= clv, f"Stage {stage_num} {sk} min Lv{min_lv} > Lv{clv}"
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
            if sn in exp3.LINEAGE_SUPPORTS or GM.get_gem_meta(sn).is_lineage:
                assert sn not in seen_lineage, f"Stage {stage_num} duplicate Lineage Support {sn}!"
                seen_lineage.add(sn)
    assert sp_used <= sp_cap, f"Stage {stage_num} Spirit {sp_used} > {sp_cap}"
    gs, gd, gi = calc_global_support_reqs(sbar)
    ps, pd, pi = calc_per_skill_support_reqs(sbar, clv, stage_num, item_granted_skills=no_res_set)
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
        v4.duelist_passive_nodes(tuple(ASC_STAGES[8])),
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
    tr_s = sum(5.0 * max(0.0, 1.0 + tl_ratio.get(tnid, 0.0)) for tnid, ch in sub_tmap.items() if ch == "str")
    tr_d = sum(5.0 * max(0.0, 1.0 + tl_ratio.get(tnid, 0.0)) for tnid, ch in sub_tmap.items() if ch == "dex")
    tr_i = sum(5.0 * max(0.0, 1.0 + tl_ratio.get(tnid, 0.0)) for tnid, ch in sub_tmap.items() if ch == "int")
    cur_s, cur_d, cur_i = 11.0 + tst["str"] + tr_s, 11.0 + tst["dex"] + tr_d, 7.0 + tst["int"] + tr_i
    remaining = [it for it in items if not it.slot.startswith("Jewel")] if jewel_loadout is not None else list(items)
    while remaining:
        progressed = False
        nxt: list[v2items.LiteralItem] = []
        eff_s, eff_d, eff_i = math.floor(cur_s * pm_s), math.floor(cur_d * pm_d), math.floor(cur_i * pm_i)
        for it in remaining:
            w_mult = max(0.0, 1.0 - weapon_attr_red_pct / 100.0) if it.slot in ("Weapon1", "Weapon2") else 1.0
            if (
                eff_s >= math.floor(it.req_str * w_mult)
                and eff_d >= math.floor(it.req_dex * w_mult)
                and eff_i >= math.floor(it.req_int * w_mult)
            ):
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


def _deserialize_stage_jewels(raw_stage: dict) -> tuple[tuple[je.Jewel, ...] | None, list[str]]:
    jsum = raw_stage.get("jewel_summary")
    if not isinstance(jsum, dict) or not jsum.get("jewels"):
        return None, []
    jewels = tuple(SE.deserialize_jewel(jd) for jd in jsum["jewels"])
    disc = [str(n) for n in jsum.get("disconnected_nodes", raw_stage.get("disconnected_nodes", ()))]
    return jewels, disc


def _saved_stage_anoint(raw_stage: dict, jewels: Sequence[je.Jewel] | None) -> str | None:
    if jewels is None or "anoint_name" not in raw_stage:
        return None
    return str(raw_stage["anoint_name"] or "").strip()


# ---------------------------------------------------------------------------
# PoB2 XML (`core.stage_export.build_pob2_xml_with_weapon_sets`) & `.build` Export
# ---------------------------------------------------------------------------

_SLOT_MAP_POB = {
    "Weapon2": "Weapon 1 Swap",
    "Offhand2": "Weapon 2 Swap",
    "Weapon1": "Weapon 1",
    "Offhand1": "Weapon 2",
    "Weapon3": "Weapon 1 Set 3",
    "Offhand3": "Weapon 2 Set 3",
    "BodyArmour1": "Body Armour",
    "Helm1": "Helmet",
    "Gloves1": "Gloves",
    "Boots1": "Boots",
    "Amulet1": "Amulet",
    "Ring1": "Ring 1",
    "Ring2": "Ring 2",
    "Belt1": "Belt",
}
_KNIGHT_STANDARD_EFFECT_ID: dict[str, int] = {
    "maraketh": 20710,
    "karui": 21650,
    "vaal": 44073,
    "ezomyte": 55212,
    "kalguuran": 4106,
}


def _resolve_duelist_asc_meta(asc_nodes: Sequence[str], end_result: dict | None = None) -> tuple[str, str, int]:
    """Return `(asc_id, ascend_class_name, ascend_class_id)` for Duelist (`Master at Arms` vs `Knight`)."""
    aid, aname, acls_id, _ = v4.resolve_duelist_asc_meta(asc_nodes, end_result)
    return aid, aname, acls_id


def _resolve_stage_asc_nodes(end_result: dict | None, default_asc: Sequence[str]) -> list[str]:
    """Return stage ascendancy node list prefixed with the matching ascendancy root (`62386` MAA or `39383` Knight)."""
    if end_result is not None and end_result.get("asc_nodes"):
        raw_asc = [str(n) for n in end_result["asc_nodes"]]
        _, _, _, asc_root = v4.resolve_duelist_asc_meta(raw_asc, end_result)
        return [asc_root] + [n for n in raw_asc if n != asc_root]
    return [str(n) for n in default_asc]


def _build_endgame_blueprint_from_raw(
    raw_t: dict,
    *,
    maa_v6: v4.V3Blueprint,
    is_v7: bool,
    eff_karui: str,
    campaign_choices: M.CampaignChoices | None = None,
    chase_atalui_flag: bool = False,
) -> v4.V3Blueprint:
    """Reconstruct a replay/export `V3Blueprint` from a saved/candidate stage payload (MAA or Knight, 2H or GB)."""
    from sebbuild_poe2.maa_sword import optimizer as v4r

    ss = raw_t.get("searched_supports") or {}
    asc_pre = str(raw_t.get("asc_preset") or "")
    gs_d = raw_t.get("gear_spec") if isinstance(raw_t.get("gear_spec"), dict) else {}
    sustain_m = str(gs_d.get("sustain_mode", ""))
    if sustain_m == "passive_bm":
        amode = "armour_bp_passive"
    elif sustain_m == "mana":
        amode = "armour_mana"
    else:
        amode = "armour_bp"

    if asc_pre and asc_pre in v4r._MAA_ASC_PRESETS:
        ap = v4r._MAA_ASC_PRESETS[asc_pre]
        asc_n = list(raw_t.get("asc_nodes") or ap["nodes"])
    else:
        ap = None
        asc_n = list(raw_t.get("asc_nodes") or ASC_STAGES[8])

    asc_id, asc_name, _, asc_start = v4.resolve_duelist_asc_meta(asc_n, raw_t)
    is_knight = asc_id == "Duelist2"
    if ap is not None and (not is_knight):
        lucky_p = bool(ap["lucky_phys"])
        mal_imp = bool(ap["use_malice_impale"])
        vaal_fl = bool(ap["vaal_fire_leech"])
        k_phys = float(ap["karui_phys_pct"])
        a_life = float(ap["asc_flat_life"])
        d_style = str(raw_t.get("defensive_style") or ap["defensive_style"])
        f_years = str(raw_t.get("formative_years") or ap["formative_years"])
    else:
        lucky_p = ("13437" in asc_n) and (not is_knight)
        mal_imp = ("8478" in asc_n) and (not is_knight)
        vaal_fl = ("1718" in asc_n) and (not is_knight)
        k_phys = 15.0 if ("49874" in asc_n and not is_knight) else 0.0
        a_life = 200.0 if ("49874" in asc_n and not is_knight) else 0.0
        d_style = str(raw_t.get("defensive_style") or ("none" if is_knight else "bait_and_switch"))
        f_years = str(raw_t.get("formative_years") or ("none" if is_knight else "pit_fighter"))

    sp_pre = str(raw_t.get("spirit_preset") or "")
    if "heralds" in raw_t and raw_t["heralds"] is not None:
        heralds_t = tuple(str(h) for h in raw_t["heralds"])
    elif sp_pre:
        _sp_toks = set(sp_pre.strip().lower().split("_"))
        _hl: list[str] = []
        if "hob" in _sp_toks:
            _hl.append("Herald of Blood")
        if "hoa" in _sp_toks:
            _hl.append("Herald of Ash")
        if "hoi" in _sp_toks:
            _hl.append("Herald of Ice")
        if "hot" in _sp_toks:
            _hl.append("Herald of Thunder")
        heralds_t = tuple(_hl)
    else:
        heralds_t = v4r.resolve_replay_heralds(raw_t)

    rep_gb = bool(raw_t.get("giants_blood", gs_d.get("giants_blood", False)))
    rep_om = str(gs_d.get("offhand_mode") or "none").strip().lower()
    rep_wmode = str(
        raw_t.get("weapon_mode")
        or ("crit_dw_2h" if (rep_gb and rep_om in ("same_2h", "rare_2h", "agnar", "sable_edge", "oro")) else "crit_2h")
    )
    rep_lav = bool(raw_t.get("use_laviangas", gs_d.get("use_laviangas", False)))
    if "squire_skills" in raw_t and raw_t["squire_skills"] is not None:
        rep_squire = tuple(str(s) for s in raw_t["squire_skills"])
    elif ap is not None:
        rep_squire = tuple(ap.get("squire_skills") or ())
    else:
        rep_squire = ()
    rot_f = (raw_t.get("manual_actions") or {}).get("rotation_flags") or {}
    return dataclasses.replace(
        maa_v6,
        asc_id=asc_id,
        asc_name=asc_name,
        asc_start=asc_start,
        extra_passive_pts=v4.compute_asc_extra_passive_pts(asc_n, asc_id),
        weapon_mode=rep_wmode,
        giants_blood=rep_gb,
        armor_mode=amode,
        asc_nodes=asc_n,
        lucky_phys=lucky_p,
        use_malice_impale=mal_imp,
        vaal_fire_leech=vaal_fl,
        karui_phys_pct=k_phys,
        asc_flat_life=a_life,
        weapon_attr_red_pct=(0.0 if is_knight else 20.0),
        defensive_style=d_style,
        formative_years=f_years,
        knight_standard=str(raw_t.get("knight_standard") or (ap.get("knight_standard", "none") if ap else "none")),
        knight_crusade_mode=str(
            raw_t.get("knight_crusade_mode") or (ap.get("knight_crusade_mode", "boss_dmg") if ap else "boss_dmg")
        ),
        squire_skills=rep_squire,
        spirit_preset=sp_pre or None,
        heralds=heralds_t,
        use_laviangas=rep_lav,
        use_her_decl=False,
        use_icry=bool(rot_f.get("use_icry", True)),
        use_blade_conduit=bool(rot_f.get("use_blade_conduit", False)),
        use_sandblast=bool(rot_f.get("use_sandblast", True)),
        use_bloodied_blade=bool(rot_f.get("use_bloodied_blade", True)),
        use_sand_scour=bool(rot_f.get("use_sand_scour", True)),
        use_smark=bool(rot_f.get("use_smark", True)),
        use_blink=bool(rot_f.get("use_blink", False)),
        use_defiance_banner=bool(rot_f.get("use_defiance_banner", False)),
        use_echoing_strikes=bool(rot_f.get("use_echoing_strikes", False)),
        use_shock_and_awe=bool(rot_f.get("use_shock_and_awe", False)),
        use_slicing_winds=bool(rot_f.get("use_slicing_winds", False)),
        use_blood_rage=bool(rot_f.get("use_blood_rage", False)),
        blood_rage_supports=tuple(ss.get("Blood Rage") or raw_t.get("blood_rage_supports") or ()) or None,
        use_ancestral_cry=bool(rot_f.get("use_ancestral_cry", False)),
        use_seething_metal=bool(
            rot_f.get("use_seething_metal", False)
            or ("Seething Metal" in (raw_t.get("active_spirit_gems") or ()))
            or ("seething" in str(raw_t.get("spirit_preset") or "").lower().split("_"))
        ),
        use_rain_of_steel=bool(rot_f.get("use_rain_of_steel", False)),
        use_gladiators_prowess=bool(rot_f.get("use_gladiators_prowess", False)),
        use_ws3_greentusk=bool(
            (
                bool(gs_d["use_ws3_greentusk"])
                if "use_ws3_greentusk" in gs_d
                else bool(rot_f.get("use_ws3_greentusk", False))
            )
            and str(raw_t.get("warband_choice") or "none").strip().lower() in ("", "none")
        ),
        engage_supports=tuple(ss.get("Engage") or raw_t.get("engage_supports") or ()) or None,
        use_rending_dash=bool(rot_f.get("use_rending_dash", True)),
        chariot_supports=tuple(ss.get("Liberator's Chariot") or raw_t.get("chariot_supports") or ()) or None,
        use_blasphemy=bool(rot_f.get("use_blasphemy", False)),
        blasphemy_curse=str(rot_f.get("blasphemy_curse") or raw_t.get("blasphemy_curse") or ""),
        use_coc_comet=bool(rot_f.get("use_coc_comet", False) or str(gs_d.get("amulet_mode", "")) == "absent_coc"),
        use_cradle_of_blood=bool(raw_t.get("use_cradle_of_blood", gs_d.get("use_cradle_of_blood", False))),
        use_valakos_roar=bool(raw_t.get("use_valakos_roar", gs_d.get("use_valakos_roar", False))),
        use_cannibalism=bool(raw_t.get("use_cannibalism") or (raw_t.get("spirit") or {}).get("use_cannibalism", False)),
        clear_skill_mode=str(raw_t.get("clear_skill_mode") or "cyclone"),
        ws1_sword_base=str(raw_t.get("ws1_sword_base") or gs_d.get("ws1_sword_base") or ""),
        warband_choice=str(raw_t.get("warband_choice") or (ap.get("warband_choice", "none") if ap else "none")),
        eviscerate_supports=tuple(ss.get("Eviscerate") or raw_t.get("eviscerate_supports") or ()) or None,
        infernal_step_supports=tuple(ss.get("Infernal Step") or raw_t.get("infernal_step_supports") or ()) or None,
        seething_supports=tuple(ss.get("Seething Metal") or raw_t.get("seething_supports") or ()) or None,
        rain_of_steel_supports=tuple(ss.get("Rain of Steel") or raw_t.get("rain_of_steel_supports") or ()) or None,
        blade_plunge_supports=tuple(ss.get("Blade Plunge") or raw_t.get("blade_plunge_supports") or ()) or None,
        fangs_of_agnar_supports=tuple(ss.get("Fangs of Agnar") or raw_t.get("fangs_of_agnar_supports") or ()) or None,
        ancestral_cry_supports=tuple(ss.get("Ancestral Cry") or raw_t.get("ancestral_cry_supports") or ()) or None,
        v7_maa_supports=is_v7,
        boss_all_ws2=True,
        cc2_dist_m=1.25,
        chase_use_atalui=chase_atalui_flag,
        karui_lesson=eff_karui,
        campaign_choices=v4.resolve_campaign_choices(
            campaign_choices if campaign_choices is not None else raw_t.get("campaign_choices"),
            karui_lesson=eff_karui,
        ),
        clear_cyclone_ws1=bool(raw_t.get("clear_cyclone_ws1", False)),
        wc_supports=tuple(ss["Worldcutter"]) if ss.get("Worldcutter") else None,
        sb_supports=tuple(ss["Sandblast"]) if ss.get("Sandblast") else None,
        bb_supports=tuple(ss["Bloodied Blade"]) if ss.get("Bloodied Blade") else None,
        ss_supports=tuple(ss["Sand Scour"]) if ss.get("Sand Scour") else None,
        wb_supports=tuple(ss["War Banner"]) if ss.get("War Banner") else None,
        cyc_supports=tuple(ss.get("Cyclone") or raw_t.get("cyc_supports") or ()) or None,
        icry_supports=tuple(ss.get("Infernal Cry") or raw_t.get("icry_supports") or ()) or None,
        bc_supports=tuple(ss.get("Blade Conduit") or raw_t.get("bc_supports") or ()) or None,
        smark_supports=tuple(ss.get("Sniper's Mark") or raw_t.get("smark_supports") or ()) or None,
        berserk_supports=tuple(ss.get("Berserk") or ()),
        maim_on_herald="Maim" in (ss.get("Herald of Blood") or ()),
        rd_supports=tuple(ss.get("Rending Dash") or raw_t.get("rd_supports") or ()) or None,
        blink_supports=tuple(ss.get("Blink") or ()) or None,
        defiance_banner_supports=tuple(ss.get("Defiance Banner") or ()) or None,
        echoing_strikes_supports=tuple(ss.get("Echoing Strikes") or ()) or None,
        shock_and_awe_supports=tuple(ss.get("Shock and Awe") or ()) or None,
        slicing_winds_supports=tuple(ss.get("Slicing Winds") or ()) or None,
        map_stance_mode=str(rot_f.get("map_stance_mode") or raw_t.get("map_stance_mode") or "none"),
        map_charge_route=str(rot_f.get("map_charge_route") or raw_t.get("map_charge_route") or "none"),
        gear_profile=str(raw_t.get("arch_id") or ""),
    )


_MAA_TRAVEL_LABEL_ZH = {"str": "選擇力量（+5 力量）", "dex": "選擇敏捷（+5 敏捷）", "int": "選擇智慧（+5 智慧）"}
_MAA_ASC_CHOICE_NOTES_ZH = {
    "49122": f"{_CLR_WS1}{{【套裝 I】武器專精：}}選擇「武器專精：精確」（移動施放懲罰 -20%，冷卻回復 +20%）。",
    "32805": f"{_CLR_WS1}{{【套裝 I】武器專精：}}選擇「武器專精：毀滅」（近戰打擊附帶濺射，擊殺獲 1 榮耀；僅套用套裝 I）。",
    "8478": f"{_CLR_WS2}{{【套裝 II】武器專精：}}選擇「武器專精：惡意」（賦能攻擊附加穿刺）。",
    "13437": f"{_CLR_WS2}{{【套裝 II】武器專精：}}選擇「武器專精：信念」（物理擊中幸運，終結打擊可連放兩次）。",
    "46444": f"{_CLR_WS2}{{【套裝 II】武器專精：}}選擇「武器專精：決心」（擊殺威嚇敵人，每 6 秒打擊獲吸血強化）。",
    "18262": f"{_CLR_WS2}{{【套裝 II】武器專精：}}選擇「武器專精：思慮」（+15% 格擋率，精魂 +10%）。",
    "30726": f"{_CLR_GOLD}{{二昇選擇：}}競技場之血。",
    "57008": f"{_CLR_GOLD}{{三昇選擇：}}防禦架勢（每 4 秒偏斜首次擊中並獲狂怒球）。",
    "34566": f"{_CLR_GOLD}{{四昇選擇：}}文化傳承（卡魯／瓦爾／馬拉克斯神器）。",
    "49874": f"{_CLR_GOLD}{{四昇文化：}}卡魯神器（+200 生命，攻擊獲耗血 15% 附加物理傷）。",
    "1718": f"{_CLR_GOLD}{{四昇文化：}}瓦爾神器（10% 加重流血、武器需求 -30%、火傷偷血）。",
    "37": f"{_CLR_GOLD}{{四昇文化：}}馬拉克斯神器（+15% 力量、沙盤附風刃）。",
}
_MAA_DEFENSIVE_STYLE_NOTES_ZH = {
    "abundance": f"{_CLR_GOLD}{{三昇選擇：}}豐饒（生命偷取可溢出至 1.5 倍，滿血偷取 -80%）。",
    "restraint": f"{_CLR_GOLD}{{三昇選擇：}}克制（每層盛怒延緩 0.5% 擊中生命損失 4 秒，上限 50%，盛怒效果 -30%）。",
}
_MAA_FORMATIVE_YEARS_NOTES_ZH = {
    "slumborn": f"{_CLR_GOLD}{{二昇選擇：}}沙丘之沙（重度暈眩敵人觸發沙盤）。",
    "blackguard": f"{_CLR_GOLD}{{二昇選擇：}}黑衛之刃。",
    "pit_fighter": f"{_CLR_GOLD}{{二昇選擇：}}競技場之血。",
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
    "Herald of Ash": "灰燼之捷",
    "Herald of Ice": "冰霜之捷",
    "Herald of Thunder": "閃電之捷",
    "War Banner": "戰爭之旗",
    "Dread Banner": "恐懼之旗",
    "Defiance Banner": "反抗之旗",
    "Wind Dancer": "風舞者",
    "Blink": "閃現",
    "Blasphemy": "瀆神",
    "Cast on Critical": "暴擊時施放",
    "Comet": "彗星",
    "Eviscerate": "剔骨",
    "Skewer": "穿刺突襲",
    "Infernal Step": "煉獄步伐",
    "Seething Metal": "沸騰之鐵",
    "Rain of Steel": "鋼鐵之雨",
    "Blade Plunge": "貫地劍刃",
    "Fangs of Agnar": "阿格納爾之牙",
    "Gladiator's Prowess": "衛士之威",
    "Engage": "交鋒",
    "Ancestral Cry": "先祖戰吼",
    "Forge of the Molten One": "熔主鍛爐",
    "Conduit of the Stormy Seas": "怒海導引",
    "Tempest of the Snowy Peaks": "雪峰狂嵐",
    "Sand of the Dunes": "沙丘之沙",
    "Flamewalker": "烈焰行者",
    "Lightning Bolt": "閃電箭",
    "Echoing Strikes": "迴響打擊",
    "Shock and Awe": "雷霆震懾",
    "Slicing Winds": "風切居合",
    "Berserk": "狂戰",
    "Sniper's Mark": "狙擊者印記",
    "Blade Conduit": "雷刃聚導",
    "Combat Frenzy": "戰鬥狂怒",
    "Attrition": "耗損",
    "Blood Rage": "鮮血狂怒",
    "Jagged Edge": "鋸齒刀鋒",
    "Charge Regulation": "充能調節",
    "Summon Squire": "召喚侍從",
    "Liberator's Chariot": "解放者戰車",
    "Honourbound Blade": "榮耀之劍",
    "Vulnerability": "脆弱",
    "Elemental Weakness": "元素要害",
}
_MAA_SKILL_WS_BINDING = {
    "Rending Dash": ("I", f"{_CLR_WS1}{{【套裝 I】}}", frozenset({1})),
    "Sword Slash": ("II", f"{_CLR_WS2}{{【套裝 II】}}", frozenset({1, 2})),
    "Worldcutter": ("II", f"{_CLR_WS2}{{【套裝 II】}}", frozenset({2})),
    "Cyclone": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Blade Conduit": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Bloodied Blade": ("II", f"{_CLR_WS2}{{【套裝 II】}}", frozenset({2})),
    "Sand Scour": ("II", f"{_CLR_WS2}{{【套裝 II】}}", frozenset({2})),
    "Infernal Cry": ("II", f"{_CLR_WS2}{{【套裝 II】}}", frozenset({2})),
    "Sandblast": ("II", f"{_CLR_WS2}{{【套裝 II】}}", frozenset({2})),
    "Charged Slash": ("II", f"{_CLR_WS2}{{【套裝 II】}}", frozenset({2})),
    "Perforate": ("II", f"{_CLR_WS2}{{【套裝 II】}}", frozenset({2})),
    "Sniper's Mark": ("II", f"{_CLR_WS2}{{【套裝 II】}}", frozenset({2})),
    "Herald of Blood": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Herald of Ash": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Herald of Ice": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Herald of Thunder": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "War Banner": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Dread Banner": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Defiance Banner": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Wind Dancer": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Blink": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Blasphemy": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Cast on Critical": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Comet": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Eviscerate": ("I", f"{_CLR_WS1}{{【套裝 I】}}", frozenset({1})),
    "Skewer": ("II", f"{_CLR_WS2}{{【套裝 II】}}", frozenset({2})),
    "Infernal Step": ("I", f"{_CLR_WS1}{{【套裝 I】}}", frozenset({1})),
    "Seething Metal": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Rain of Steel": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Blade Plunge": ("I", f"{_CLR_WS1}{{【套裝 I】}}", frozenset({1})),
    "Fangs of Agnar": ("I", f"{_CLR_WS1}{{【套裝 I】}}", frozenset({1})),
    "Gladiator's Prowess": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Engage": ("III", f"{_CLR_GOLD}{{【套裝 III】}}", frozenset({3})),
    "Ancestral Cry": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Forge of the Molten One": ("III", f"{_CLR_GOLD}{{【套裝 III】}}", frozenset({3})),
    "Conduit of the Stormy Seas": ("III", f"{_CLR_GOLD}{{【套裝 III】}}", frozenset({3})),
    "Tempest of the Snowy Peaks": ("III", f"{_CLR_GOLD}{{【套裝 III】}}", frozenset({3})),
    "Sand of the Dunes": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Echoing Strikes": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Shock and Awe": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Slicing Winds": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Berserk": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Combat Frenzy": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Attrition": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Blood Rage": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Jagged Edge": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Charge Regulation": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Summon Squire": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Liberator's Chariot": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Honourbound Blade": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Vulnerability": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
    "Elemental Weakness": ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2})),
}


_MAA_PERSISTENT_WS3_SKILLS: frozenset[str] = frozenset(
    {
        "Herald of Blood",
        "Herald of Ash",
        "Herald of Ice",
        "Herald of Thunder",
        "Berserk",
        "War Banner",
        "Dread Banner",
        "Defiance Banner",
        "Wind Dancer",
        "Attrition",
        "Combat Frenzy",
        "Blink",
        "Seething Metal",
        "Blasphemy",
        "Cast on Critical",
        "Comet",
        "Charge Regulation",
        "Jagged Edge",
    }
)


def _resolve_skill_ws_binding(
    sk_name: str,
    end_result: dict | None = None,
    *,
    snum: int | None = None,
    sbar_skills: set[str] | frozenset[str] | None = None,
) -> tuple[str, str, frozenset[int]]:
    """Bind map-active stance skills to BOTH sets when WS1 clear stance is enabled (0 swaps on WS1 & WS2).

    Endgame `Sniper's Mark` stays Set II only. It opens the boss rotation, so casting it swaps to Set II before
    Cyclone builds Combo, and Cyclone (BOTH) then stays on Set II through Sand Scour / Infernal Cry / Worldcutter.
    A BOTH-bound Mark left the player on Set I, so the first Set II skill swapped and wiped all 8 Combo.
    When Weapon Set III (Dual Greentusk `Engage` or Warband) is active, persistent Spirit buffs stay enabled on
    Sets I, II, AND III (`frozenset({1, 2, 3})`) so swapping to WS3 never disables `Herald of Blood` or `Berserk`!
    """
    base = _MAA_SKILL_WS_BINDING[sk_name]
    _has_ws3_stage = bool(
        sbar_skills
        and (
            "Engage" in sbar_skills
            or "Forge of the Molten One" in sbar_skills
            or "Conduit of the Stormy Seas" in sbar_skills
            or "Tempest of the Snowy Peaks" in sbar_skills
        )
    )
    if _has_ws3_stage and sk_name in _MAA_PERSISTENT_WS3_SKILLS:
        return ("ALL", f"{_CLR_SHARED}{{【全套】}}", frozenset({1, 2, 3}))
    both_b = ("BOTH", f"{_CLR_SHARED}{{【兩套】}}", frozenset({1, 2}))
    if (
        sk_name == "Cyclone"
        and isinstance(end_result, dict)
        and str(end_result.get("clear_skill_mode") or "cyclone").strip().lower() != "cyclone"
    ):
        # Deterministic Set II Cyclone in Eviscerate/Infernal Step endgame (Late & Chase):
        # Leaving WS3 Engage into Cyclone MUST land on Set II so building 8 Combo for Set II Worldcutter
        # never swaps weapons and wipes Combo (`Keywords.txt:2594`)! Set I clear uses Rending Dash -> Eviscerate.
        return ("II", f"{_CLR_WS2}{{【套裝 II】}}", frozenset({2}))
    if snum is not None and snum >= 7 and sk_name == "Blood Rage":
        return ("I", f"{_CLR_WS1}{{【套裝 I】}}", frozenset({1}))
    if snum is not None and snum <= 6 and sk_name == "Eviscerate":
        return ("II", f"{_CLR_WS2}{{【套裝 II】}}", frozenset({2}))
    if (
        sk_name == "Sandblast"
        and snum is not None
        and snum <= 6
        and isinstance(end_result, dict)
        and bool((end_result.get("skill_setup") or {}).get("sandblast_mapping_only", False))
    ):
        return ("I", f"{_CLR_WS1}{{【套裝 I】}}", frozenset({1}))
    # Campaign Acts 2-6: when mapping uses Cyclone or Charged Slash + stance/mark, bind clear & stance/mark
    # to BOTH sets so WS1 Dash/clear never swaps off WS1! Campaign Worldcutter never links Combo Finisher II.
    if (
        snum is not None
        and 2 <= snum <= 6
        and sbar_skills
        and (
            ("Cyclone" in sbar_skills and sk_name in ("Bloodied Blade", "Sand Scour", "Sniper's Mark"))
            or (
                "Cyclone" not in sbar_skills
                and "Charged Slash" in sbar_skills
                and sk_name in ("Charged Slash", "Bloodied Blade")
            )
        )
        and sk_name in sbar_skills
    ):
        return both_b
    if not isinstance(end_result, dict) or not bool(end_result.get("clear_cyclone_ws1", False)):
        return base
    clr = end_result.get("clearing") or {}
    rf = (end_result.get("manual_actions") or {}).get("rotation_flags") or {}
    mst = str(clr.get("map_stance_mode") or rf.get("map_stance_mode") or end_result.get("map_stance_mode") or "none")
    if sk_name == "Bloodied Blade" and mst == "blood":
        return both_b
    if sk_name == "Sand Scour" and mst == "sand":
        return both_b
    return base


def _inject_pob2_campaign_config(
    pob_xml: str,
    *,
    karui_lesson: str = "kaom",
    campaign_choices: M.CampaignChoices | Mapping[str, object] | None = None,
) -> str:
    """Emit native PoB2 `<ConfigSet>` quest choice `<Input>` entries alongside `resistancePenalty="-60"`."""
    cc = v4.resolve_campaign_choices(
        campaign_choices,
        karui_lesson=(None if campaign_choices is not None else karui_lesson),
    )
    return CC.inject_pob2_campaign_config_xml(
        pob_xml,
        cc,
        tattoo_order=("tawhoa", "tasalio", "ngamahu"),
        overwrite_existing=False,
    )


_MAA_WS1_MASTERY_NIDS: tuple[str, ...] = ("49122", "32805")
_MAA_WS2_MASTERY_NIDS: tuple[str, ...] = ("8478", "13437", "46444", "18262")
_MAA_ALL_MASTERY_NIDS: frozenset[str] = (
    frozenset(_MAA_WS1_MASTERY_NIDS) | frozenset(_MAA_WS2_MASTERY_NIDS) | frozenset({"18378"})
)


def _resolve_export_weapon_masteries(asc_nodes: Sequence[str]) -> tuple[str | None, str | None, list[str]]:
    """Resolve active Weapon Set I & Set II masteries and strip any un-setted 3rd mastery from shared PoB2 export.

    This loadout uses Weapon Sets I and II. Exporting an un-setted 3rd mastery (such as Set III
    `Ruin 32805`) into shared `nodes` would illegally grant its stats to both Set I and Set II simultaneously.
    """
    asc_list = [str(n) for n in asc_nodes]
    ws1_m = next((nid for nid in _MAA_WS1_MASTERY_NIDS if nid in asc_list), None)
    ws2_m = next((nid for nid in _MAA_WS2_MASTERY_NIDS if nid in asc_list), None)
    keep_m = {m for m in (ws1_m, ws2_m) if m is not None}
    filtered_asc = [n for n in asc_list if (n not in _MAA_ALL_MASTERY_NIDS) or (n in keep_m)]
    return ws1_m, ws2_m, filtered_asc


def _make_pob_stage_spec(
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
    sbar: list[tuple[str, list[str], str]],
    attrs: tuple[int, int, int],
    gear_list: list[dict] | None,
    jewels: Sequence[je.Jewel] = (),
    include_flasks: bool = True,
    campaign_weapon_base: str | None = None,
    has_blood_magic: bool | None = None,
    end_result: dict | None = None,
) -> SE.PobStageSpec:
    """Build a canonical `core.stage_export.PobStageSpec` with strict weapon-set skill flags."""
    ts, td, ti = attrs
    caps = _stage_level_caps(snum)
    _granted_skill_lvs = _granted_no_res_skill_levels(gear_list)
    skill_specs: list[SE.PobSkillSpec] = []
    sbar_sk_set = {sk for sk, _, _ in sbar}
    for sk_name, sups, _ in sbar:
        if sk_name in _granted_skill_lvs:
            glv = int(_granted_skill_lvs[sk_name])
            gq = 0
        else:
            glv = max_legal_gem_lv(
                sk_name, clv, ts, td, ti, allow_corrupt_21=(snum == 10), cap_override=caps.get(sk_name)
            )
            gq = _stage_gem_quality(snum, sk_name, item_granted_skills=_granted_skill_lvs.keys())
        is_en = not (snum == 3 and sk_name == "Perforate" and "Worldcutter" in sbar_sk_set)
        ws_sets = (
            _resolve_skill_ws_binding(sk_name, end_result, snum=snum, sbar_skills=sbar_sk_set)[2]
            if snum >= 2
            else frozenset({1, 2})
        )
        sup_lv_ov: dict[str, int] = {}
        sup_q_ov: dict[str, int] = {}
        if sk_name == "Blasphemy":
            for sn in sups:
                if sn in v4.LEGAL_BLASPHEMY_CURSES:
                    sup_lv_ov[sn] = max_legal_gem_lv(sn, clv, ts, td, ti, cap_override=caps.get(sn))
                    sup_q_ov[sn] = 20 if snum >= 7 else 0
        elif sk_name == "Cast on Critical":
            for sn in sups:
                if sn == "Comet":
                    sup_lv_ov[sn] = max_legal_gem_lv(sn, clv, ts, td, ti, cap_override=caps.get(sn))
                    sup_q_ov[sn] = 20 if snum >= 7 else 0
        skill_specs.append(
            SE.PobSkillSpec(
                name=sk_name,
                level=glv,
                quality=gq,
                supports=tuple(sups),
                enabled=is_en,
                label=(
                    "Perforate (Lv28-40 bossing; swap to Worldcutter at Lv41)"
                    if (snum == 3 and sk_name == "Perforate" and "Worldcutter" in sbar_sk_set)
                    else sk_name
                ),
                weapon_sets=ws_sets,
                gem_id_override=GEM_META[sk_name],
                support_level=1,
                support_quality=0,
                support_level_overrides=sup_lv_ov or None,
                support_quality_overrides=sup_q_ov or None,
            )
        )

    items_by_slot: dict[str, str] = {}
    if gear_list is not None:
        has_distinct_ws1_pob = any(it["slot"] == "Weapon1" for it in gear_list)
        for it in gear_list:
            if it["slot"].startswith("Jewel"):
                continue
            pob_txt = exp3.item_summary_to_pob_text(it)
            if it.get("rarity") == "Unique":
                v2items.assert_unique_obtainable(str(it.get("name") or ""))
            if it["slot"] == "Weapon1":
                items_by_slot["Weapon 1"] = pob_txt
            elif it["slot"] == "Weapon2":
                if has_distinct_ws1_pob:
                    items_by_slot["Weapon 1 Swap"] = pob_txt
                else:
                    items_by_slot["Weapon 1"] = pob_txt
                    if snum >= 2:
                        items_by_slot["Weapon 1 Swap"] = pob_txt
            elif it["slot"] == "Offhand2":
                items_by_slot["Weapon 2"] = pob_txt
                if snum >= 2:
                    items_by_slot["Weapon 2 Swap"] = pob_txt
            else:
                items_by_slot[_SLOT_MAP_POB[it["slot"]]] = pob_txt
    _gs_pob_gt = (end_result or {}).get("gear_spec") or {}
    _use_ws3_gt_pob = (
        bool(_gs_pob_gt["use_ws3_greentusk"])
        if "use_ws3_greentusk" in _gs_pob_gt
        else bool(
            (((end_result or {}).get("manual_actions") or {}).get("rotation_flags") or {}).get("use_ws3_greentusk")
        )
    )
    if str((end_result or {}).get("warband_choice") or "none").strip().lower() not in ("", "none"):
        _use_ws3_gt_pob = False
    if snum >= 9 and _use_ws3_gt_pob:
        # Priority-1 `poe2db.tw/us/Greentusk` (`Sanctuary Sword`): midpoint explicit rolls
        # (Adds 8-12 to 14-20 Phys -> 10 to 17, 10-15% AS -> 12%, +10-20 Dex -> +15).
        _gt_pob_txt = (
            "Rarity: UNIQUE\nGreentusk\nSanctuary Sword\nItem Level: 82\nImplicits: 2\n"
            "Grants Skill: Parry\nParried Debuff lasts for an additional +1 second\n"
            "Adds 10 to 17 Physical Damage\n"
            "12% increased Attack Speed\n"
            "+15 to Dexterity\n"
            "Engage applies Parried on Hit while in Off-hand\n"
            "Hits do not remove the Parried Debuff while in your Main Hand\n"
            "All Hits count as Consuming the Parried Debuff while in your Main Hand"
        )
        items_by_slot["Weapon 1 Set 3"] = _gt_pob_txt
        items_by_slot["Weapon 2 Set 3"] = _gt_pob_txt
    if include_flasks:
        if snum <= 6:
            from sebbuild_poe2.maa_sword import campaign_opt as CO

            if "Weapon 1" not in items_by_slot:
                # Fallback only when legacy callers omit real Act 1-6 `gear_list`
                camp_sword_base = (
                    campaign_weapon_base
                    or {
                        1: "Vampiric Longsword",
                        2: "Arced Blade",
                        3: "Saw Blade",
                        4: "Claymore",
                        5: "Regalia Longsword",
                        6: "Regalia Longsword",
                    }[snum]
                )
                wtxt = f"Rarity: RARE\nCampaign Act {snum} 2H Sword\n{camp_sword_base}\nItem Level: {clv}\nImplicits: 0\n55% increased Physical Damage"
                items_by_slot["Weapon 1"] = wtxt
                if snum >= 2:
                    items_by_slot["Weapon 1 Swap"] = wtxt
            fl_act = CO.CAMPAIGN_FLASKS_BY_ACT[snum]
            lf_nm = fl_act["life"]["name"]
            mf_nm = fl_act["mana"]["name"]
            items_by_slot["Flask 1"] = (
                f"Rarity: MAGIC\nCampaign Act {snum} Life Flask\n{lf_nm}\nItem Level: {clv}\nImplicits: 0"
            )
            items_by_slot["Flask 2"] = (
                f"Rarity: MAGIC\nCampaign Act {snum} Mana Flask\n{mf_nm}\nItem Level: {clv}\nImplicits: 0"
            )
        else:
            eff_bm = (snum >= 8) if has_blood_magic is None else bool(has_blood_magic)
            eff_use_lav = (not eff_bm) and bool(
                (end_result or {}).get("use_laviangas")
                or ((end_result or {}).get("gear_spec") or {}).get("use_laviangas", False)
            )
            eff_use_cradle = eff_bm and bool(
                (end_result or {}).get("use_cradle_of_blood")
                or ((end_result or {}).get("gear_spec") or {}).get("use_cradle_of_blood", False)
                or ((end_result or {}).get("cradle_of_blood") or {}).get("active", False)
            )
            items_by_slot["Flask 1"] = (
                "Rarity: MAGIC\nSeething Ultimate Life Flask\nUltimate Life Flask\nQuality: 20\nItem Level: 75\nImplicits: 0\n"
                "50% reduced Amount Recovered\nInstant Recovery"
            )
            if eff_bm and eff_use_cradle:
                items_by_slot["Flask 2"] = (
                    "Rarity: UNIQUE\nCradle of Blood\nAnemic Flask\nQuality: 20\nItem Level: 76\nImplicits: 0\n"
                    "No Mana Recovery\n"
                    f"Gains {v4.CRADLE_CHARGES_PER_LIFE_PCT} Charges when you use a skill per 1% of maximum Life in that Skill's Upfront Cost\n"
                    "300% increased maximum Charges\n"
                    "Requires no charge to use\n"
                    f"Consumes all charges when used to grant Bloodwell for {int(v4.CRADLE_DURATION_S)} seconds"
                )
            elif eff_bm:
                items_by_slot["Flask 2"] = (
                    "Rarity: NORMAL\nUnused Mana Flask (Blood Magic)\nUltimate Mana Flask\nQuality: 0\nItem Level: 75\nImplicits: 0"
                )
            elif eff_use_lav:
                items_by_slot["Flask 2"] = (
                    "Rarity: UNIQUE\nLavianga's Spirits\nGargantuan Mana Flask\nQuality: 20\nItem Level: 62\nImplicits: 0\n"
                    "This Flask cannot be Used but applies its Effect constantly\n"
                    "75% reduced Amount Recovered"
                )
            else:
                items_by_slot["Flask 2"] = (
                    "Rarity: MAGIC\nStarter Ultimate Mana Flask\nUltimate Mana Flask\nQuality: 20\nItem Level: 75\nImplicits: 0"
                )
        # Equip Charms in PoB2 XML matching `.build` guides & Act 2 Clan Relic (+1 Charm Slot) (`Data/Bases/flask.lua`).
        _ch_q = 20 if snum >= 7 else 0
        _ch_ilv = max(12, clv)
        _use_vr_xml = bool(
            (end_result or {}).get("use_valakos_roar")
            or ((end_result or {}).get("gear_spec") or {}).get("use_valakos_roar", False)
        )
        _belt_txt_pob = items_by_slot.get("Belt", "")
        _m_charm_slots = re.search(r"Has\s+(\d+)\s+Charm\s+Slot", _belt_txt_pob, re.IGNORECASE)
        _m_charm_extra = sum(
            int(m_e.group(1)) for m_e in re.finditer(r"Has\s+\+(\d+)\s+Charm\s+Slot", _belt_txt_pob, re.IGNORECASE)
        )
        _total_charm_slots_pob = min(
            3, (int(_m_charm_slots.group(1)) if _m_charm_slots else 1) + _m_charm_extra + (1 if snum >= 2 else 0)
        )
        if _use_vr_xml and snum >= 7:
            items_by_slot["Charm 1"] = v4s.make_valakos_roar_pob_text(
                {7: "early", 8: "mid", 9: "late", 10: "chase"}.get(snum, "chase"), ilvl=_ch_ilv
            )
            if _total_charm_slots_pob >= 2 and clv >= 12:
                items_by_slot["Charm 2"] = (
                    f"Rarity: NORMAL\nThawing Charm\nThawing Charm\nQuality: {_ch_q}\nItem Level: {_ch_ilv}\n"
                    "Implicits: 1\nUsed when you become Frozen"
                )
            if _total_charm_slots_pob >= 3 and clv >= 8:
                items_by_slot["Charm 3"] = (
                    f"Rarity: NORMAL\nStone Charm\nStone Charm\nQuality: {_ch_q}\nItem Level: {_ch_ilv}\n"
                    "Implicits: 1\nUsed when you become Stunned"
                )
        else:
            if clv >= 12:
                items_by_slot["Charm 1"] = (
                    f"Rarity: NORMAL\nThawing Charm\nThawing Charm\nQuality: {_ch_q}\nItem Level: {_ch_ilv}\n"
                    "Implicits: 1\nUsed when you become Frozen"
                )
            if _total_charm_slots_pob >= 2 and clv >= 8:
                items_by_slot["Charm 2"] = (
                    f"Rarity: NORMAL\nStone Charm\nStone Charm\nQuality: {_ch_q}\nItem Level: {_ch_ilv}\n"
                    "Implicits: 1\nUsed when you become Stunned"
                )
            if _total_charm_slots_pob >= 3 and clv >= 18:
                items_by_slot["Charm 3"] = (
                    f"Rarity: NORMAL\nStaunching Charm\nStaunching Charm\nQuality: {_ch_q}\nItem Level: {_ch_ilv}\n"
                    "Implicits: 1\nUsed when you start Bleeding"
                )

    _asc_id_exp, _, _asc_cls_id_exp = _resolve_duelist_asc_meta(asc_nodes, end_result)
    if _asc_id_exp == "Duelist2":
        ws1_mastery_nid, ws2_mastery_nid, export_asc = None, None, [str(n) for n in asc_nodes]
        extra_me = []
        _ks_nm = str((end_result or {}).get("knight_standard") or "kalguuran").strip().lower()
        if "36189" in export_asc and _ks_nm in _KNIGHT_STANDARD_EFFECT_ID:
            extra_me.append((36189, _KNIGHT_STANDARD_EFFECT_ID[_ks_nm]))
        if "52121" in export_asc:
            _kcm = str((end_result or {}).get("knight_crusade_mode") or "boss_dmg").strip().lower()
            extra_me.append((52121, 996 if _kcm == "surrounded_dmg" else 48839))
    else:
        ws1_mastery_nid, ws2_mastery_nid, export_asc = _resolve_export_weapon_masteries(asc_nodes)
        _ds_val = str((end_result or {}).get("defensive_style") or "bait_and_switch").strip().lower()
        _ds_eff_id = {"abundance": 14514, "restraint": 60964, "bait_and_switch": 25284}.get(_ds_val, 25284)
        _fy_val = str((end_result or {}).get("formative_years") or "pit_fighter").strip().lower()
        _fy_eff_id = {"blackguard": 19496, "pit_fighter": 49529, "slumborn": 52303}.get(_fy_val, 49529)
        extra_me = []
        for anid, eff_id in exp3.ASC_VARIANT_EFFECTS.get("Duelist1", []):
            if str(anid) in export_asc:
                if int(anid) == 57008:
                    extra_me.append((int(anid), _ds_eff_id))
                elif int(anid) == 30726:
                    extra_me.append((int(anid), _fy_eff_id))
                else:
                    extra_me.append((int(anid), int(eff_id)))
    ws1_full_xml = sorted(set(ws1_nodes) | ({ws1_mastery_nid} if (ws1_mastery_nid and snum >= 2) else set()), key=int)
    ws2_full_xml = sorted(set(ws2_nodes) | ({ws2_mastery_nid} if (ws2_mastery_nid and snum >= 2) else set()), key=int)
    all_nodes = sorted(set(alloc_nodes) | set(disc_list) | set(ws1_nodes) | set(export_asc), key=int)
    if bool((end_result or {}).get("giants_blood", False)):
        _fc_gb_spec = any(
            isinstance(jw, je.FleshCrucibleJewel)
            and str(getattr(jw, "keystone_name", "") or "").strip().lower() == "giant's blood"
            for jw in jewels
        )
        if (v4.GIANTS_BLOOD_NODE not in set(all_nodes)) and (not _fc_gb_spec):
            raise ValueError(
                f"Stage {snum} ({sname}): Giant's Blood export requires allocated keystone node {v4.GIANTS_BLOOD_NODE}."
            )
    return SE.PobStageSpec(
        title=f"{sname} (Lv{clv}, {pts} pts)",
        char_level=clv,
        class_id=3,
        ascend_class_id=_asc_cls_id_exp,
        nodes=all_nodes,
        skills=skill_specs,
        travel_map={k: v for k, v in ws1_tmap.items() if k in set(all_nodes)},
        extra_mastery_effects=extra_me,
        ws1_nodes=ws1_full_xml,
        ws2_nodes=ws2_full_xml,
        items_by_slot=items_by_slot,
        jewels=tuple(jewels),
        use_second_weapon_set=(snum >= 2),
        point_budget=pts,
    )


def _bind_jewels_to_sockets(jewels: list[dict], alloc_js: list[str]) -> list[tuple[dict, str]]:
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


_MAA_ASC_TRIAL_ZH = {2: "一昇", 4: "二昇", 6: "三昇", 8: "四昇"}


def _resolve_asc_trial_label_zh(
    nid: str,
    camp_asc_stages: Mapping[int, Sequence[str]] | None,
    default_pts: int,
) -> str:
    """Return dynamic zh-TW trial label (`一昇`/`二昇`/`三昇`/`四昇`) matching actual ascendancy unlock order."""
    stages_map = camp_asc_stages or ASC_STAGES
    for pts in (2, 4, 6, 8):
        if str(nid) in {str(x) for x in (stages_map.get(pts) or ())}:
            return _MAA_ASC_TRIAL_ZH[pts]
    return _MAA_ASC_TRIAL_ZH.get(default_pts, "四昇")


def _format_maa_asc_note_zh(
    nid: str,
    *,
    end_result: Mapping[str, object] | None = None,
    camp_asc_stages: Mapping[int, Sequence[str]] | None = None,
) -> str | None:
    """Format Master at Arms ascendancy choice note with dynamic trial rank (`一昇`/`二昇`/`三昇`/`四昇`)."""
    snid = str(nid)
    if snid == "30726":
        tr = _resolve_asc_trial_label_zh("30726", camp_asc_stages, 4)
        fy = str((end_result or {}).get("formative_years") or "")
        body = {
            "slumborn": "選擇「沙丘之沙」（重度暈眩敵人時觸發沙盤）。",
            "blackguard": "選擇「黑衛之刃」。",
            "pit_fighter": "選擇「競技場之血」。",
        }.get(fy, "選擇「競技場之血」。")
        return f"<green>{{{tr}選擇：}}{body}"
    if snid == "57008":
        tr = _resolve_asc_trial_label_zh("57008", camp_asc_stages, 6)
        ds = str((end_result or {}).get("defensive_style") or "")
        body = {
            "abundance": "選擇「防禦架勢：豐饒」（生命偷取可溢出至最大生命 1.5 倍，滿血時偷取減少 80%）。",
            "restraint": "選擇「防禦架勢：克制」（每層盛怒將 0.5% 擊中生命損失延緩 4 秒承受，上限 50%，盛怒效果減少 30%）。",
        }.get(ds, "防禦架勢（每 4 秒偏斜首次擊中並獲狂怒球）。")
        return f"{_CLR_GOLD}{{{tr}選擇：}}{body}"
    if snid == "34566":
        tr = _resolve_asc_trial_label_zh("34566", camp_asc_stages, 8)
        return f"{_CLR_GOLD}{{{tr}選擇：}}文化傳承（卡魯／瓦爾／馬拉克斯神器）。"
    if snid in ("49874", "1718", "37"):
        tr = _resolve_asc_trial_label_zh("34566", camp_asc_stages, 8)
        cul_body = {
            "49874": "卡魯神器（+200 最大生命、攻擊獲得生命消耗 15% 附加物理傷害）。",
            "1718": "瓦爾神器（10% 機率加重流血、武器能力值需求降低 30%、火焰傷害亦可生命偷取）。",
            "37": "馬拉克斯神器（+15% 力量、沙盤附加風刃）。",
        }[snid]
        return f"<green>{{{tr}文化：}}{cul_body}"
    return _MAA_ASC_CHOICE_NOTES_ZH.get(snid)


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
    end_result: dict | None = None,
    camp_asc_stages: Mapping[int, Sequence[str]] | None = None,
) -> dict:
    disc_set, ws1_set, ws2_set = set(disc_list), set(ws1_nodes), set(ws2_nodes)
    jewels = [it for it in gear_list if it["slot"].startswith("Jewel")] if gear_list else []
    alloc_js = [n for n in alloc_nodes if RAW_NODES[n].get("isJewelSocket")]
    js_map = {nid: jw for jw, nid in _bind_jewels_to_sockets(jewels, alloc_js)}
    sbar_sk_set_doc = frozenset(sk for sk, _, _ in sbar)

    ws1_m_nid, ws2_m_nid, export_asc = _resolve_export_weapon_masteries(asc_nodes)
    passives: list[dict] = []
    seen_ids: set[str] = set()
    for nid in sorted(set(alloc_nodes) | disc_set | ws1_set, key=int) + export_asc:
        pid = exp3.HASH_TO_ID.get(str(nid))
        if not pid or pid in seen_ids:
            continue
        seen_ids.add(pid)
        entry: dict = {"id": pid, "level_interval": [1, 100]}
        if nid in ws1_set or (snum >= 2 and ws1_m_nid is not None and nid == ws1_m_nid):
            entry["weapon_set"] = 1
        elif nid in ws2_set or (snum >= 2 and ws2_m_nid is not None and nid == ws2_m_nid):
            entry["weapon_set"] = 2
        if nid in tmap and nid in (set(alloc_nodes) | disc_set | ws1_set):
            entry["additional_text"] = _MAA_TRAVEL_LABEL_ZH[tmap[nid]]
        elif nid in js_map:
            jw = js_map[nid]
            if jw["rarity"] == "Unique":
                entry["unique_name"] = jw["name"]
            entry["additional_text"] = (
                f"<green>{{珠寶：}}{_jewel_display_name_zh(jw)}（{ZH_BASE_MAP[jw['base']]}）\n"
                + "\n".join(translate_mod_zh(x) for x in jw["lines"])
            )
            if jw["name"] == "Megalomaniac" and set(jw["lines"]) == {
                "Allocates Pure Chaos",
                "Allocates Grace of the Ancestors",
                "Allocates Sand in the Eyes",
            }:
                entry["additional_text"] += (
                    "\n找不到三詞綴組合時，優先保留純粹混沌與先祖恩澤。若想降低技能消耗，第三條可改選深度恍惚。"
                )
        elif nid == BLOOD_MAGIC_NODE:
            entry["additional_text"] = f"{_CLR_WARN}{{祭血術關鍵天賦：}}換下血之代價前務必先點出，改以生命施放技能。"
        elif nid in disc_set:
            entry["additional_text"] = (
                f"{_CLR_GOLD}{{珠寶跨距配置：}}透過虛空之中或受控蛻變珠寶半徑直接配置，無需相連。"
            )
        elif nid in alloc_js:
            entry["additional_text"] = f"{_CLR_GOLD}{{珠寶插槽：}}插紅寶石或傳奇珠寶。"
        elif (
            _asc_txt := _format_maa_asc_note_zh(nid, end_result=end_result, camp_asc_stages=camp_asc_stages)
        ) is not None:
            entry["additional_text"] = _asc_txt
        elif nid in ws1_set:
            _clr_mode_p = str((end_result or {}).get("clear_skill_mode") or "cyclone").strip().lower()
            if _clr_mode_p == "eviscerate":
                if "Rending Dash" in sbar_sk_set_doc:
                    _ws1_sk_zh = "剔骨與風切突刺"
                else:
                    _ws1_sk_zh = "剔骨"
            elif _clr_mode_p == "infernal_step":
                _ws1_sk_zh = "煉獄步伐"
            elif "Cyclone" in sbar_sk_set_doc:
                _ws1_sk_zh = "旋風斬與風切突刺" if "Rending Dash" in sbar_sk_set_doc else "旋風斬"
            else:
                _ws1_sk_zh = "充能斬與風切突刺" if "Rending Dash" in sbar_sk_set_doc else "充能斬"
            entry["additional_text"] = f"{_CLR_WS1}{{【套裝 I】清怪天賦（{_ws1_sk_zh}）：}}使用套裝 I 天賦點配置。"
        elif nid in ws2_set:
            entry["additional_text"] = f"{_CLR_WS2}{{【套裝 II】王戰天賦：}}使用套裝 II 天賦點配置。"
        passives.append(entry)

    skills = []
    for sk, sups, note in sbar:
        if snum >= 2:
            _, ws_prefix, _ = _resolve_skill_ws_binding(sk, end_result, snum=snum, sbar_skills=sbar_sk_set_doc)
            note_out = ws_prefix + note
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

    desc = guide_txt.strip()
    SE.check_balanced_braces(desc, label=slug)
    _desc_lines = [ln for ln in desc.splitlines() if ln.strip()]
    assert 1 <= len(_desc_lines) <= 9, f"{slug} description has {len(_desc_lines)} explicit lines: {_desc_lines}"
    _er_use_lav = bool(
        (end_result or {}).get("use_laviangas")
        or ((end_result or {}).get("gear_spec") or {}).get("use_laviangas", False)
    )
    _has_passive_bm = bool((BLOOD_MAGIC_NODE in alloc_nodes) or (BLOOD_MAGIC_NODE in disc_list))
    _er_has_bm = (
        None
        if end_result is None
        else bool(any(str(it.get("name") or "") == "Blood Price" for it in (gear_list or ())) or _has_passive_bm)
    )
    _er_use_cradle = bool(
        (end_result or {}).get("use_cradle_of_blood")
        or ((end_result or {}).get("gear_spec") or {}).get("use_cradle_of_blood", False)
        or ((end_result or {}).get("cradle_of_blood") or {}).get("active", False)
    )
    _er_use_vr = bool(
        (end_result or {}).get("use_valakos_roar")
        or ((end_result or {}).get("gear_spec") or {}).get("use_valakos_roar", False)
    )
    _doc_clr_mode = str((end_result or {}).get("clear_skill_mode") or "cyclone").strip().lower()
    inv_slots = stage_gear_notes(
        snum,
        gear_list,
        use_laviangas=_er_use_lav,
        use_cradle_of_blood=_er_use_cradle,
        use_valakos_roar=_er_use_vr,
        has_blood_magic=_er_has_bm,
        has_passive_bm=_has_passive_bm,
        equipped_skills=sbar_sk_set_doc,
        clear_skill_mode=_doc_clr_mode,
        ws1_mastery_nid=ws1_m_nid,
    )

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
    for g_o in inv_slots:
        _assert_zh_clean(g_o["additional_text"], f"gear {g_o['inventory_id']}")

    build_ver = _get_build_version()
    _doc_asc_id, _, _ = _resolve_duelist_asc_meta(asc_nodes)
    return SE.assemble_build_stage_doc(
        name=sname,
        ascendancy=_doc_asc_id,
        passives=passives,
        skills=skills,
        inventory_slots=inv_slots,
        description=desc,
        author=f"流亡黯道 2 1.0 萬兵之主雙手劍 v{build_ver} 十階段流派包",
        link=pob_url,
        validate_schema=True,
        check_braces=True,
    )


def _build_stage_guide_zh(
    snum: int,
    sbar: list[tuple[str, list[str], str]],
    end_r: dict | None,
    *,
    karui_act4_zh: str = "",
    campaign_choices: M.CampaignChoices | Mapping[str, object] | None = None,
    mark_mapping_only: bool = False,
    ready_stance_chain: bool = False,
    sp_used: int | None = None,
    sp_cap: int | None = None,
) -> str:
    """Clean, structured zh-TW top-left guide following the Build Principles standard.

    Rows (shown only when relevant):
      * 任務：       (Gold, 第 2-4 章 ONLY — verbatim pickable permanent bonus text, zero quest/zone names)
      * 塗油：       (Gold, 終局 ONLY — Amulet anoint + Weapon Mastery I/II)
      * 轉型：       (Gold, jump stages ONLY)
      * 清怪：       (Red)
      * 打王：       (Green)
      * 套裝 I / II / III / I+II： (Red / Green / Light Blue — multi-set stages ONLY, every skill explicitly assigned)
      * 注意：       (Dedicated warning row, Orange)
    Never emits Spirit/Auras lists (already in Skills panel), non-choice quest rewards, or single-set weapon lines.
    """
    exported = {sk for sk, _sups, _note in sbar}
    sup_by_sk = {sk: list(sups) for sk, sups, _note in sbar}
    wc_has_cf2 = "Combo Finisher II" in sup_by_sk.get("Worldcutter", ())
    lines: list[str] = []

    # 1. 任務 (Gold — 第 2、3、4 章 ONLY; verbatim Quest_tw.txt pickable bonus text only, zero quest/zone names)
    _cc_g = v4.resolve_campaign_choices(
        campaign_choices if campaign_choices is not None else ((end_r or {}).get("campaign_choices")),
        karui_lesson=("kaom" if "岡姆" in karui_act4_zh else ("rakiata" if "萊基亞塔" in karui_act4_zh else None)),
    )
    _quest_zh = CC.format_campaign_quest_guide_line(snum, _cc_g, locale="zh-TW")
    if _quest_zh:
        lines.append(f"{_CLR_GOLD}{{任務：}}{_quest_zh}")

    # 2. 塗油 & 轉型 (Gold — 終局 ONLY)
    if snum >= 7:
        anoint_en = str((end_r or {}).get("anoint_name") or "").strip()
        ws1_m_g, ws2_m_g = v4.resolve_weapon_set_masteries(((end_r or {}).get("asc_nodes") or ()), is_maa=True)
        m1_zh = "毀滅" if ws1_m_g == "32805" else "精確"
        m2_zh = {"8478": "惡意", "13437": "信念", "46444": "決心", "18262": "思慮"}.get(ws2_m_g or "", "惡意")
        if anoint_en:
            anoint_zh = _translate_passive_node_name_zh(anoint_en)
            lines.append(f"{_CLR_GOLD}{{塗油：}}{anoint_zh}｜武器專精：I {m1_zh}／II {m2_zh}")
        if snum == 9:
            lines.append(f"{_CLR_GOLD}{{轉型：}}備妥雙綠牙、潛能之戒與滿抗再洗點轉入後期")
        elif snum == 10:
            lines.append(f"{_CLR_GOLD}{{轉型：}}備妥魔血、血搖籃與頂配珠寶再洗點")

    # 3. 清怪 (Red)
    if snum == 1:
        if ready_stance_chain and "Bloodied Blade" in exported and "Charged Slash" in exported:
            clr_body = "小怪直接放充能斬；大群先按住浴血之刃再接充能斬"
        else:
            clr_body = "充能斬清圖"
    else:
        _clr_mode_g = (
            str((end_r or {}).get("clear_skill_mode") or "cyclone").strip().lower() if snum >= 7 else "cyclone"
        )
        if _clr_mode_g == "eviscerate" and "Eviscerate" in exported:
            if "Engage" in exported and "Rending Dash" in exported:
                clr_body = "有狂怒球放剔骨，無球用風切突刺補球；難打精英再按套裝 III 綠牙交鋒"
            elif "Engage" in exported:
                clr_body = "套裝 III 綠牙交鋒命中補球 → 套裝 I 剔骨"
            else:
                clr_body = "風切突刺斬殺補球 → 剔骨瞬移連斬"
        elif _clr_mode_g == "infernal_step" and "Infernal Step" in exported:
            clr_body = "歐羅的貢品施放煉獄步伐"
        else:
            map_sc = (((end_r or {}).get("clearing") or {}).get("map_scenarios") or {}) if snum >= 7 else {}
            map_stance_used = snum <= 6 or any(
                isinstance(sc, dict) and int(sc.get("stance_entries") or 0) > 0 for sc in map_sc.values()
            )
            if "Cyclone" in exported:
                if snum == 3 and map_stance_used and "Bloodied Blade" in exported:
                    clr_body = "風切突刺 → 旋風斬（有狂怒球開浴血血波，沒球直接轉）"
                elif map_stance_used and "Bloodied Blade" in exported:
                    clr_body = "風切突刺 → 旋風斬（有狂怒球開浴血血波）"
                elif map_stance_used and "Sand Scour" in exported:
                    clr_body = "風切突刺 → 旋風斬（有狂怒球開沙塵斬沙盤）"
                else:
                    clr_body = "按住旋風斬清圖（風切突刺趕路／切回套裝 I）"
            else:
                clr_body = (
                    "風切突刺趕路，冷卻時浴血之刃 → 充能斬"
                    if (ready_stance_chain and "Bloodied Blade" in exported)
                    else "風切突刺 → 充能斬"
                )
    lines.append(f"{_CLR_WS1}{{清怪：}}{clr_body}")

    # 4. 打王 (Green)
    _use_cradle_g = bool(
        (end_r or {}).get("use_cradle_of_blood") or ((end_r or {}).get("cradle_of_blood") or {}).get("active")
    )
    boss_steps: list[str] = []
    if snum == 1:
        if "Infernal Cry" in exported:
            boss_steps.append("煉獄戰吼")
        boss_steps.append(
            "裂地刺穿" if "Perforate" in exported else ("貫地劍刃" if "Blade Plunge" in exported else "充能斬")
        )
    else:
        if "Blade Conduit" in exported and (snum >= 7 or snum >= 3):
            boss_steps.append("雷刃聚導")
        if snum <= 6 and "Blood Rage" in exported:
            boss_steps.append("鮮血狂怒")
        _wc_has_meg_g = "Meginord's Pride" in sup_by_sk.get("Worldcutter", ())
        if snum >= 7 and "Engage" in exported and wc_has_cf2:
            boss_steps.append("套裝 III 綠牙交鋒命中")
        if "Sniper's Mark" in exported and (snum >= 7 or not mark_mapping_only):
            boss_steps.append("狙擊者印記")
        if "Worldcutter" in exported and "Cyclone" in exported and wc_has_cf2:
            boss_steps.append(
                "切套裝 II 旋風斬滿 8 連擊" if (snum >= 7 and "Engage" in exported) else "旋風斬滿 8 連擊"
            )
        elif "Worldcutter" in exported and "Cyclone" in exported and _wc_has_meg_g:
            boss_steps.append("旋風斬集 30 榮耀")
        elif (
            snum <= 6
            and "Bloodied Blade" in exported
            and "Perforate" in exported
            and ("Blood Rage" in exported or ("Sniper's Mark" in exported and not mark_mapping_only))
        ):
            boss_steps.append("浴血之刃")
        if snum >= 7 and "Engage" in exported and not wc_has_cf2:
            boss_steps.append("套裝 III 綠牙交鋒命中")
        _end_bb_casts = sum(
            int(a.get("casts_48cyc", 0))
            for a in (((end_r or {}).get("manual_actions") or {}).get("bossing") or {}).get("setup_actions", ())
            if a.get("skill") == "Bloodied Blade"
        )
        if "Worldcutter" in exported and "Sand Scour" in exported and (snum >= 7 or not mark_mapping_only):
            boss_steps.append("沙塵斬／浴血之刃" if (snum >= 7 and _end_bb_casts > 0) else "沙塵斬")
        elif snum >= 7 and _end_bb_casts > 0 and "Bloodied Blade" in exported:
            boss_steps.append("浴血之刃")
        if "Infernal Cry" in exported:
            boss_steps.append("煉獄戰吼")
        if snum >= 7 and _use_cradle_g:
            boss_steps.append("喝鮮血搖籃")
        if "Worldcutter" in exported:
            boss_steps.append("蓄滿滅世天切" if (snum in (5, 6) and not wc_has_cf2) else "滅世天切")
        elif "Perforate" in exported:
            boss_steps.append("裂地刺穿")
        elif "Cyclone" in exported:
            boss_steps.append("旋風斬")
        else:
            boss_steps.append("充能斬")
    boss_tail = ""
    if "War Banner" in exported and "Sandblast" in exported:
        boss_tail = "；戰爭之旗與沙暴衝擊各滿 100 榮耀再放"
    elif "War Banner" in exported:
        boss_tail = "；滿 100 榮耀放戰爭之旗"
    lines.append(f"{_CLR_WS2}{{打王：}}{' → '.join(boss_steps)}{boss_tail}")

    # 5. Complete, unambiguous Weapon Set skill allocation (multi-set stages `snum >= 2` ONLY!)
    if snum >= 2:
        ws1_zh: list[str] = []
        ws2_zh: list[str] = []
        ws3_zh: list[str] = []
        both_zh: list[str] = []
        for sk, _sups, _note in sbar:
            bcode, _, bsets = _resolve_skill_ws_binding(sk, end_r, snum=snum, sbar_skills=exported)
            sk_zh = _MAA_SKILL_ZH.get(sk, sk)
            if bcode == "WS1" or bsets == frozenset({1}):
                ws1_zh.append(sk_zh)
            elif bcode == "WS2" or bsets == frozenset({2}):
                ws2_zh.append(sk_zh)
            elif bcode == "WS3" or bsets == frozenset({3}):
                ws3_zh.append(sk_zh)
            else:
                both_zh.append(sk_zh)
        if ws3_zh:
            lines.append(f"{_CLR_WS1}{{套裝 I（雙手劍）：}}{'、'.join(ws1_zh)}")
            lines.append(f"{_CLR_WS2}{{套裝 II（雙手劍）：}}{'、'.join(ws2_zh)}")
            shared_tail = f"｜{_CLR_SHARED}{{全套裝：}}{'、'.join(both_zh)}" if both_zh else ""
            lines.append(f"{_CLR_GOLD}{{套裝 III（雙綠牙）：}}{'、'.join(ws3_zh)}{shared_tail}")
        else:
            ws_parts: list[str] = []
            if ws1_zh:
                ws_parts.append(f"{_CLR_WS1}{{套裝 I：}}{'、'.join(ws1_zh)}")
            if ws2_zh:
                ws_parts.append(f"{_CLR_WS2}{{套裝 II：}}{'、'.join(ws2_zh)}")
            if both_zh:
                ws_parts.append(f"{_CLR_SHARED}{{I+II：}}{'、'.join(both_zh)}")
            if ws_parts:
                lines.append("｜".join(ws_parts))

    # 6. 注意 (Dedicated warning row — Orange)
    caut_zh: list[str] = []
    _alloc_g = {str(n) for n in ((end_r or {}).get("alloc_nodes") or ())} | {
        str(n) for n in ((end_r or {}).get("disconnected_nodes") or ())
    }
    _gear_g = (end_r or {}).get("gear_summary") or ()
    _has_bp_helm_g = any(str(it.get("name") or "") == "Blood Price" for it in _gear_g if isinstance(it, dict))
    if snum >= 7 and BLOOD_MAGIC_NODE in _alloc_g and not _has_bp_helm_g:
        caut_zh.append("換下血之代價前務必先點祭血術")

    glory_items_zh: list[tuple[int, str]] = []
    if "War Banner" in exported:
        _wb_g = 50 if "Daresso's Passion" in sup_by_sk.get("War Banner", ()) else 100
        glory_items_zh.append((_wb_g, "戰旗"))
    if "Sandblast" in exported:
        _sb_g = 150 if "Zerphi's Infamy" in sup_by_sk.get("Sandblast", ()) else 100
        glory_items_zh.append((_sb_g, "沙暴"))
    if "Defiance Banner" in exported:
        _dfb_g = 50 if "Daresso's Passion" in sup_by_sk.get("Defiance Banner", ()) else 100
        glory_items_zh.append((_dfb_g, "反旗"))
    _meg_sk = next((sk for sk, sups in sup_by_sk.items() if "Meginord's Pride" in sups), "")
    _meg_short_zh = {
        "Worldcutter": "天切",
        "Sand Scour": "沙塵",
        "Bloodied Blade": "血刃",
        "Rending Dash": "突刺",
        "Cyclone": "旋風",
    }.get(_meg_sk, "天切")

    if snum == 1:
        if "Rending Dash" in exported:
            caut_zh.append("14 等用風切突刺趕路；缺魔用普攻補刀，優先換高物理秒傷雙手劍")
        else:
            caut_zh.append("缺魔用普攻補刀，武器優先換高物理秒傷雙手劍")
    elif snum == 2:
        if any(str(n) for n in (end_r or {}).get("weapon_set_1_nodes", ())):
            caut_zh.append("先點完一昇武器專精再分配雙套裝天賦點")
        else:
            caut_zh.append("先點完一昇武器專精，進第二章換高物傷雙手劍並備齊藍紅藥")
    elif snum == 3:
        caut_zh.append("保持藍藥充能應對連擊消耗（有物理吸魔戒更順手）；二昇選「競技場之血」")
    elif snum == 4:
        if "War Banner" in exported and "Sandblast" in exported:
            caut_zh.append("戰爭之旗與沙暴衝擊榮耀分開計算，未滿別乾等")
        else:
            caut_zh.append("章節天切不需連擊；蓄力遇致命招立刻翻滾取消，進第四章補抗性與高物傷劍")
    elif snum == 5:
        caut_zh.append("章節天切不需連擊；蓄力遇致命招立刻翻滾取消，保持藍藥充能")
    elif snum == 6:
        caut_zh.append("進終局前補齊三抗與高物傷雙手劍；天切蓄力遇大招先翻滾取消")
    elif snum == 7:
        if "Berserk" in exported:
            caut_zh.append("狂戰盛怒未流失時會持續扣血，保持進戰吸血")
        if wc_has_cf2:
            caut_zh.append("放天切前確認滿 8 連擊與戰吼")
    elif snum == 8:
        if "Berserk" in exported:
            caut_zh.append("裝備血之代價改以生命施放技能，保持吸血抵抗狂戰扣血")
        else:
            caut_zh.append("裝備血之代價改以生命施放技能，保持吸血續航")
        if wc_has_cf2:
            caut_zh.append("集滿連擊後嚴禁切換武器（切武連擊歸零）")
    else:
        if wc_has_cf2:
            caut_zh.append("集滿連擊後嚴禁切換武器（切武連擊歸零）")
        if _meg_sk or len(glory_items_zh) >= 2:
            _gp_parts = ([f"{_meg_short_zh}30"] if _meg_sk else []) + [f"{zh}{g}" for g, zh in glory_items_zh]
            caut_zh.append(f"{'／'.join(_gp_parts)}榮耀各自計算，滿了即放")
        elif glory_items_zh:
            caut_zh.append(f"滿 {glory_items_zh[0][0]} 榮耀放{glory_items_zh[0][1]}")
        if "Berserk" in exported:
            caut_zh.append("狂戰盛怒未流失時會持續扣血")

    if caut_zh:
        lines.append(f"{_CLR_WARN}{{注意：}}{'；'.join(caut_zh)}")

    return "\n".join(lines)


def _stage_archetype_prefix_zh(end_r: Mapping[str, object] | None) -> str:
    """Return dynamic zh-TW stage title prefix (exact '萬兵之主雙手劍' for standard MAA builds)."""
    if end_r is None:
        return "萬兵之主雙手劍"
    asc_id, _, _ = _resolve_duelist_asc_meta(end_r.get("asc_nodes"), end_r)  # type: ignore[arg-type]
    is_gb = bool(end_r.get("giants_blood", False))
    if asc_id == "Duelist2" and is_gb:
        return "騎士巨人之血"
    if asc_id == "Duelist2":
        return "騎士雙手劍"
    if is_gb:
        return "萬兵之主巨人之血"
    return "萬兵之主雙手劍"


def export_endgame_stage_with_jewels(
    stage_num: int,
    sim_result: dict,
    items: list[v2items.LiteralItem],
    *,
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Iterable[str] | None = None,
    pob_url: str = "https://poe.ninja/poe2/pob/local-dry-run",
) -> tuple[dict, str]:
    """Export an MAA endgame stage (7..10) to `.build` JSON and validated PoB2 XML via `core.stage_export`."""
    assert stage_num in (7, 8, 9, 10), f"Endgame stage must be 7..10, got {stage_num}"
    _sr_extra_pts = v4.compute_asc_extra_passive_pts(
        sim_result.get("asc_nodes"), str(sim_result.get("asc_id") or "Duelist1")
    )
    _pfx = _stage_archetype_prefix_zh(sim_result)
    meta_by_stage = {
        7: (
            f"{_pfx} 終局前期",
            "Master_at_Arms_Sword_Early_Endgame",
            M.TIER_LEVELS["Early"],
            M.stage_passive_budget("early", _sr_extra_pts),
        ),
        8: (
            f"{_pfx} 終局中期",
            "Master_at_Arms_Sword_Mid_Endgame",
            M.TIER_LEVELS["Mid"],
            M.stage_passive_budget("mid", _sr_extra_pts),
        ),
        9: (
            f"{_pfx} 終局後期",
            "Master_at_Arms_Sword_Late_Endgame",
            M.TIER_LEVELS["Late"],
            M.stage_passive_budget("late", _sr_extra_pts),
        ),
        10: (
            f"{_pfx} 頂配",
            "Master_at_Arms_Sword_Chase",
            M.TIER_LEVELS["Chase"],
            M.stage_passive_budget("chase", _sr_extra_pts),
        ),
    }
    sname, slug, clv, pts = meta_by_stage[stage_num]
    asc_nodes = _resolve_stage_asc_nodes(sim_result, ASC_STAGES[8])
    _pv_asc_id, _pv_asc_name, _ = _resolve_duelist_asc_meta(asc_nodes, sim_result)
    tg = TreeGraph("Duelist", ascendancy_id=_pv_asc_id, asc_nodes=asc_nodes, roots=[DUELIST_ROOT])

    j_seq: tuple[je.Jewel, ...] | None = tuple(jewel_loadout) if jewel_loadout is not None else None
    disc_list: list[str] = sorted({str(n) for n in (disconnected_nodes or ())}, key=int)
    if j_seq is None:
        j_seq, disc_from_res = _deserialize_stage_jewels(sim_result)
        if not disc_list:
            disc_list = sorted({str(n) for n in disc_from_res}, key=int)
    disc_set = set(disc_list)

    alloc_nodes = sorted([str(n) for n in sim_result["alloc_nodes"] if str(n) not in disc_set], key=int)
    ws1_nodes = list(sim_result.get("weapon_set_1_nodes", ()))
    ws2_nodes = list(sim_result.get("weapon_set_2_nodes", ()))
    verify_connected(alloc_nodes, tg)
    if j_seq is not None and disc_set:
        geom = je.get_default_geometry()
        d_rep = geom.validate_disconnected_allocations(alloc_nodes, disc_set, j_seq, ascendancy_id=_pv_asc_id)
        assert d_rep.valid, f"Invalid disconnected allocations on stage {stage_num}: {d_rep.errors}"

    equip_items = [it for it in items if not it.slot.startswith("Jewel")] if j_seq is not None else list(items)
    for _eq_it in equip_items:
        if str(_eq_it.rarity).upper() == "UNIQUE":
            v2items.assert_unique_obtainable(_eq_it.name)
    _pv_fc_gb = any(
        isinstance(jw, je.FleshCrucibleJewel)
        and str(getattr(jw, "keystone_name", "") or "").strip().lower() == "giant's blood"
        for jw in (j_seq or ())
    )
    _pv_gb = (v4.GIANTS_BLOOD_NODE in (set(alloc_nodes) | disc_set)) or _pv_fc_gb
    if sim_result.get("giants_blood", False) and not _pv_gb:
        raise ValueError(
            f"Stage {stage_num}: Giant's Blood export requires allocated keystone node {v4.GIANTS_BLOOD_NODE} on Set II."
        )
    if sim_result.get("giants_blood", False) and (ws1_nodes or ws2_nodes):
        _pv_ws1_all = (set(alloc_nodes) - set(ws2_nodes)) | set(ws1_nodes) | disc_set
        if (v4.GIANTS_BLOOD_NODE not in _pv_ws1_all) and not _pv_fc_gb:
            raise ValueError(
                f"Stage {stage_num}: Giant's Blood export also requires allocated keystone node {v4.GIANTS_BLOOD_NODE} on Set I."
            )
    _pv_wred = 0.0 if _pv_asc_id == "Duelist2" else (50.0 if "1718" in asc_nodes else 20.0)
    agg = v3items.aggregate_v3_loadout(equip_items, weapon_attr_red_pct=_pv_wred, giants_blood=_pv_gb)
    gg = agg["global"]
    gs_v, gd_v, gi_v = float(gg.get("str", 0)), float(gg.get("dex", 0)), float(gg.get("int", 0))
    sim_anoint_name = str(sim_result.get("anoint_name") or "").strip()
    amulet_anoint: str | None = sim_anoint_name if sim_anoint_name else None

    sbar = stage_skill_bar(stage_num, sim_result)
    sp_cap = int(sim_result.get("spirit", {}).get("total", 100))
    gs_req, gd_req, gi_req = calc_global_support_reqs(sbar)
    _pv_granted_sk = _granted_no_res_skill_levels(items).keys()
    ps_req, pd_req, pi_req = calc_per_skill_support_reqs(sbar, clv, stage_num, item_granted_skills=_pv_granted_sk)
    need_s, need_d, need_i = (
        max(int(agg["req_str"]), gs_req, ps_req),
        max(int(agg["req_dex"]), gd_req, pd_req),
        max(int(agg["req_int"]), gi_req, pi_req),
    )

    tmap = dict(sim_result.get("travel_allocs", {}))
    ws1_full_sync = (
        sorted((set(alloc_nodes) - set(ws2_nodes)) | set(ws1_nodes), key=int) if ws1_nodes else list(alloc_nodes)
    )
    if ws1_nodes:
        _, ws1_tr_init = v4.parse_v3_passive_stats(ws1_nodes, RAW_NODES)
        for tnid in ws1_tr_init:
            tmap.setdefault(tnid, "str")
    w1_set = set(ws1_nodes)
    w2_set = set(ws2_nodes)

    def _score_tmap(tm: dict[str, str]) -> tuple[tuple[int, int, int], dict[str, str], dict[str, str]]:
        sb2, x2, y2, z2 = eval_stage_attrs(
            alloc_nodes,
            tm,
            gs_v,
            gd_v,
            gi_v,
            jewel_loadout=j_seq,
            disconnected_nodes=disc_list,
            amulet_anoint=amulet_anoint,
        )
        sb1, x1, y1, z1 = eval_stage_attrs(
            ws1_full_sync,
            tm,
            gs_v,
            gd_v,
            gi_v,
            jewel_loadout=j_seq,
            disconnected_nodes=disc_list,
            amulet_anoint=amulet_anoint,
        )
        surs = (x1 - need_s, y1 - need_d, z1 - need_i, x2 - need_s, y2 - need_d, z2 - need_i)
        tot_def = sum(max(0, -v) for v in surs)
        max_def = max((max(0, -v) for v in surs), default=0)
        return (tot_def, max_def, -min(surs)), sb1, sb2

    for _ in range(32):
        cur_sc, sub1, sub2 = _score_tmap(tmap)
        if cur_sc[0] == 0:
            break
        # Try flipping each travel node (preferring set-exclusive donors before shared) to strictly lower total deficit.
        cand_keys = sorted(set(sub1) | set(sub2), key=lambda k: (0 if (k in w1_set or k in w2_set) else 1, int(k)))
        best_sc = cur_sc
        best_move: tuple[str, str] | None = None
        for k in cand_keys:
            cur_a = tmap.get(k, sub2.get(k, sub1.get(k, "str")))
            for dst_a in ("str", "dex", "int"):
                if dst_a == cur_a:
                    continue
                trial = dict(tmap)
                trial[k] = dst_a
                tr_sc, _, _ = _score_tmap(trial)
                if tr_sc < best_sc:
                    best_sc = tr_sc
                    best_move = (k, dst_a)
                    if tr_sc[0] == 0:
                        break
            if best_sc[0] == 0:
                break
        if best_move is None:
            break
        tmap[best_move[0]] = best_move[1]

    # Preserve repaired WS1-exclusive travel assignments before eval_stage_attrs narrows `tmap` to `alloc_nodes`.
    tmap_repaired_all = dict(tmap)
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
    ws1_tmap = {**tmap_repaired_all, **tmap}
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
        _pv_no_res = _granted_no_res_skill_levels(items).keys()
        _pv_unset = sum(1 for it in items if str(getattr(it, "base_name", "") or "").strip().lower() == "unset ring")
        assert_stage_legal(
            stage_num,
            sbar,
            clv,
            ts1,
            td1,
            ti1,
            99,
            sp_cap,
            no_reservation_skills=_pv_no_res,
            extra_skill_slots=_pv_unset,
        )
        assert_gear_attrs_legal(
            stage_num,
            items,
            ws1_full,
            ws1_tmap,
            _pv_wred,
            "Set I",
            jewel_loadout=j_seq,
            disconnected_nodes=disc_list,
            amulet_anoint=amulet_anoint,
        )

    _pv_no_res_s2 = _granted_no_res_skill_levels(items).keys()
    _pv_unset_s2 = sum(1 for it in items if str(getattr(it, "base_name", "") or "").strip().lower() == "unset ring")
    assert_stage_legal(
        stage_num,
        sbar,
        clv,
        ts,
        td,
        ti,
        99,
        sp_cap,
        no_reservation_skills=_pv_no_res_s2,
        extra_skill_slots=_pv_unset_s2,
    )
    assert_gear_attrs_legal(
        stage_num,
        items,
        alloc_nodes,
        tmap,
        _pv_wred,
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
        gear_list = [it for it in gear_list if not it["slot"].startswith("Jewel")] + [
            v4.jewel_to_item_summary(jw, i + 1, geom) for i, jw in enumerate(j_seq)
        ]

    _pv_gs = sim_result.get("gear_spec") if isinstance(sim_result.get("gear_spec"), dict) else {}
    has_bm_pv = bool(
        gg.get("blood_magic", 0.0) > 0.0
        or "51749" in (set(alloc_nodes) | disc_set)
        or str(_pv_gs.get("sustain_mode") or "") in ("blood_magic", "passive_bm")
        or str(_pv_gs.get("helm_mode") or "") == "blood_price"
    )
    stage_spec = _make_pob_stage_spec(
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
        sbar=sbar,
        attrs=(ts, td, ti),
        gear_list=gear_list,
        jewels=j_seq or (),
        include_flasks=True,
        has_blood_magic=has_bm_pv,
        end_result=sim_result,
    )
    _pv_num_ws = (
        3
        if (any(3 in sk.weapon_sets for sk in stage_spec.skills) or "Weapon 1 Set 3" in stage_spec.items_by_slot)
        else 2
    )
    pob_xml = _inject_pob2_campaign_config(
        SE.build_pob2_xml_with_weapon_sets(
            [stage_spec],
            class_name="Duelist",
            ascend_class_name=_pv_asc_name,
            resistance_penalty=-60,
            gem_meta_map=_CORE_GEM_META,
            num_weapon_sets=_pv_num_ws,
            validate=True,
        ),
        karui_lesson=str(sim_result.get("karui_lesson") or "kaom"),
        campaign_choices=sim_result.get("campaign_choices"),
    )
    guide_txt = _build_stage_guide_zh(stage_num, sbar, sim_result, campaign_choices=sim_result.get("campaign_choices"))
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
        end_result=sim_result,
    )
    return doc, pob_xml


def _apply_special_variant_item(
    base_item: v2items.LiteralItem | None,
    variant,
    tier: str,
    *,
    anoint_name: str = "",
) -> v2items.LiteralItem:
    """Apply a `#27` `SpecialVariantCandidate` to `base_item` using `core.special_variants`, enforcing legality.

    Note: `#27` `inspect_item_special_state` currently checks only Vaal cultivation specs (not
    `NON_VAAL_UNIQUE_BASE_EXPLICITS`), so uncorrupted `Blood Price` ('96% increased Armour') and
    `Ryslatha's Coil` ('+90 to maximum Life') falsely trigger the corrupted-enchant stacking guard.
    We try `SV.apply_special_variant` first and ONLY fall back when `is_corrupted=False` and all
    flagged lines belong to `SV.NON_VAAL_UNIQUE_BASE_EXPLICITS[base_item.name]`.
    """
    from sebbuild_poe2.core import special_variants as SV

    errs = SV.validate_special_variant(variant, tier=tier)
    if errs:
        raise ValueError("; ".join(errs))

    if variant.mechanism == "vaal_cultivation":
        new_it = SV.build_cultivated_unique_item(
            variant.variant_id,
            tier=tier,
            slot=variant.slot,
            anoint_name=(anoint_name or None) if variant.slot == "Amulet1" else None,
        )
        return v2items.finalize_item(new_it)

    if base_item is None:
        raise ValueError(f"Cannot apply non-cultivation variant {variant.variant_id!r} without baseline item")

    try:
        new_it = SV.apply_special_variant(base_item, variant, tier=tier)
        return v2items.finalize_item(new_it)
    except KeyError:
        # MAA-local sword/armour bases (e.g. Hungering Longsword) absent from `core.item_model.BASES`:
        # apply added lines / quality override directly via `items_base.finalize_item` when Rare.
        if base_item.rarity == "Rare":
            new_lines = [*base_item.unique_lines, *variant.added_lines]
            if variant.is_corrupted and not any(ln.strip().lower() == "corrupted" for ln in new_lines):
                new_lines.append("Corrupted")
            q_new = int(variant.quality_override) if variant.quality_override is not None else int(base_item.quality)
            tag = f"[SpecialVariant:{variant.variant_id}|{variant.mechanism}]"
            new_notes = f"{base_item.notes} {tag}".strip() if base_item.notes else tag
            return v2items.finalize_item(
                dataclasses.replace(base_item, quality=q_new, unique_lines=new_lines, notes=new_notes)
            )
        raise
    except ValueError:
        st = SV.inspect_item_special_state(base_item)
        non_vaal_tmpls = SV.NON_VAAL_UNIQUE_BASE_EXPLICITS.get(base_item.name, ())
        if (
            variant.mechanism == "ordinary_vaal_enchant"
            and base_item.rarity == "Unique"
            and not st.is_corrupted
            and st.corrupted_enchants
            and non_vaal_tmpls
            and all(
                SV.match_mod_line_to_templates(ln, non_vaal_tmpls, item_name=base_item.name)[0] is not None
                for ln in st.corrupted_enchants
            )
        ):
            new_lines = [*base_item.unique_lines, *variant.added_lines]
            if not any(ln.strip().lower() == "corrupted" for ln in new_lines):
                new_lines.append("Corrupted")
            tag = f"[SpecialVariant:{variant.variant_id}|{variant.mechanism}]"
            new_notes = f"{base_item.notes} {tag}".strip() if base_item.notes else tag
            return v2items.finalize_item(dataclasses.replace(base_item, unique_lines=new_lines, notes=new_notes))
        raise


def _rebuild_tier_items_from_raw(
    tier: str,
    raw_t: dict,
    *,
    anoint_name: str = "",
) -> list[v2items.LiteralItem]:
    """Replay persisted `gear_spec` + verified `special_variants` (or fall back to legacy `build_maa_tier_items`)."""
    gs_dict = raw_t.get("gear_spec")
    if isinstance(gs_dict, dict):
        spec = v4s.MaaGearSpec.from_dict(gs_dict)
        items = v4s.build_maa_architecture_items(tier, spec, anoint_name=anoint_name)
        sv_list = spec.special_variants
        if sv_list:
            from sebbuild_poe2.core import special_variants as SV

            verified, what_if = SV.get_candidates_for_build("maa_sword", tier, max_price_div=1e9, include_unpriced=True)
            by_vid = {v.variant_id: v for v in (*verified, *what_if)}
            by_slot = {it.slot: it for it in items}
            slot_table_map = {
                "Ring1": "Rings",
                "Ring2": "Rings",
                "Gloves1": "Gloves_str",
                "Boots1": "Boots_str",
                "Helm1": "Helmets_str",
            }
            for sv_entry in sv_list:
                vid = str(sv_entry.get("variant_id", ""))
                vc = by_vid.get(vid)
                if vc is None:
                    continue
                base_it = by_slot.get(vc.slot)
                new_it = _apply_special_variant_item(base_it, vc, tier, anoint_name=anoint_name)
                by_slot[new_it.slot] = new_it

                # Replay adapted suffix replacements (e.g. Hinekora leech freeing Ring1/Ring2/Gloves1 suffix,
                # or Blood Price +2% Max Cold Res adapting Boots/Ring Cold Res overcap!)
                reps = list(sv_entry.get("slot_suffix_replacements") or ())
                # Legacy backwards-compat key
                leg_rep = sv_entry.get("ring_suffix_replacement")
                if isinstance(leg_rep, list) and len(leg_rep) == 2:
                    reps.append(
                        {"slot": "Ring1", "old_mod": "of the Locust", "new_mod": leg_rep[0], "new_vals": leg_rep[1]}
                    )
                for r_d in reps:
                    r_slot = str(r_d.get("slot", ""))
                    tbl_nm = slot_table_map.get(r_slot)
                    if not (tbl_nm and r_slot in by_slot and by_slot[r_slot].rarity == "Rare"):
                        continue
                    cur_r = by_slot[r_slot]
                    old_mod = str(r_d.get("old_mod", ""))
                    new_mod = str(r_d.get("new_mod", ""))
                    new_vals = tuple(float(x) for x in (r_d.get("new_vals") or ()))
                    new_specs = [
                        (new_mod, new_vals) if a.mod_name == old_mod else (a.mod_name, a.values) for a in cur_r.affixes
                    ]
                    by_slot[r_slot] = v2items.build_rare(
                        r_slot,
                        cur_r.name,
                        cur_r.base_name,
                        tbl_nm,
                        new_specs,
                        augments=cur_r.augments,
                        quality=cur_r.quality,
                        tier=tier,
                    )

                # Replay adapted slot augments (e.g. freeing Blood Price Tacati -> Perfect Body Rune)
                for a_slot, a_augs in (sv_entry.get("adapted_augments") or {}).items():
                    if a_slot in by_slot and isinstance(a_augs, list):
                        by_slot[a_slot] = v2items.finalize_item(
                            dataclasses.replace(by_slot[a_slot], augments=list(a_augs))
                        )
            items = list(by_slot.values())
        return items
    return v4s.build_maa_tier_items(tier, use_cloak=True, use_soul_tether=False)


def sync_endgame_with_monotonic_travel(
    E_raw: dict,
    M_raw: dict,
    L_raw: dict,
    C_raw: dict,
    *,
    karui_lesson: str | None = None,
    campaign_choices: M.CampaignChoices | Mapping[str, object] | None = None,
    chase_use_atalui: bool | None = None,
    sensitivity: dict | None = None,
    campaign_result: dict | None = None,
) -> dict:
    """Sync Act 1 -> Chase travel plan and re-simulate Early / Mid / Late / Chase with exact gear & spec replay."""
    tg = TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=ASC_STAGES[8], roots=[DUELIST_ROOT])
    camp_acts_meta: dict[int, dict] = {}
    if isinstance(campaign_result, dict) and isinstance(campaign_result.get("acts"), dict):
        camp_trees = {}
        for act_i in range(1, 7):
            act_d = campaign_result["acts"].get(f"act_{act_i}")
            if isinstance(act_d, dict) and act_d.get("alloc_nodes"):
                camp_trees[act_i] = sorted({str(n) for n in act_d["alloc_nodes"]}, key=int)
                camp_acts_meta[act_i] = act_d
        if len(camp_trees) != 6:
            camp_trees = grow_campaign_inside_early(
                E_raw["alloc_nodes"], tg, ws1_nodes=E_raw["weapon_set_1_nodes"], ws2_nodes=E_raw["weapon_set_2_nodes"]
            )
            camp_acts_meta = {}
    else:
        camp_trees = grow_campaign_inside_early(
            E_raw["alloc_nodes"], tg, ws1_nodes=E_raw["weapon_set_1_nodes"], ws2_nodes=E_raw["weapon_set_2_nodes"]
        )

    e_jewels, e_disc = _deserialize_stage_jewels(E_raw)
    m_jewels, m_disc = _deserialize_stage_jewels(M_raw)
    l_jewels, l_disc = _deserialize_stage_jewels(L_raw)
    c_jewels, c_disc = _deserialize_stage_jewels(C_raw)
    stage_jewel_extras: dict[int, tuple[Sequence[je.Jewel] | None, list[str], str | None]] = {
        7: (e_jewels, e_disc, _saved_stage_anoint(E_raw, e_jewels)),
        8: (m_jewels, m_disc, _saved_stage_anoint(M_raw, m_jewels)),
        9: (l_jewels, l_disc, _saved_stage_anoint(L_raw, l_jewels)),
        10: (c_jewels, c_disc, _saved_stage_anoint(C_raw, c_jewels)),
    }
    for act_i in range(1, 7):
        camp_jwls = build_campaign_jewels(act_i, camp_trees[act_i])
        if camp_jwls:
            stage_jewel_extras[act_i] = (camp_jwls, [], None)

    early_items = _rebuild_tier_items_from_raw("early", E_raw, anoint_name=str(stage_jewel_extras[7][2] or ""))
    mid_items = _rebuild_tier_items_from_raw("mid", M_raw, anoint_name=str(stage_jewel_extras[8][2] or ""))
    late_items = _rebuild_tier_items_from_raw("late", L_raw, anoint_name=str(stage_jewel_extras[9][2] or ""))
    chase_items = _rebuild_tier_items_from_raw("chase", C_raw, anoint_name=str(stage_jewel_extras[10][2] or ""))

    def _agg_attrs(its, jwls, raw_t: dict):
        asc_l = raw_t.get("asc_nodes") or ()
        _aid, _, _ = _resolve_duelist_asc_meta(asc_l, raw_t)
        w_red = 0.0 if _aid == "Duelist2" else (50.0 if ("1718" in asc_l) else 20.0)
        is_gb = bool(raw_t.get("giants_blood", False))
        a = v3items.aggregate_v3_loadout(
            [it for it in its if not it.slot.startswith("Jewel")] if jwls is not None else its,
            weapon_attr_red_pct=w_red,
            giants_blood=is_gb,
        )
        g = a["global"]
        return a, float(g.get("str", 0)), float(g.get("dex", 0)), float(g.get("int", 0))

    e_agg, eg_s, eg_d, eg_i = _agg_attrs(early_items, e_jewels, E_raw)
    m_agg, mg_s, mg_d, mg_i = _agg_attrs(mid_items, m_jewels, M_raw)
    l_agg, lg_s, lg_d, lg_i = _agg_attrs(late_items, l_jewels, L_raw)
    c_agg, cg_s, cg_d, cg_i = _agg_attrs(chase_items, c_jewels, C_raw)

    camp_base_req = {
        1: (28, 20, 5),
        2: (28, 28, 10),
        3: (41, 41, 15),
        4: (51, 51, 20),
        5: (57, 57, 25),
        6: (62, 65, 25),
    }
    camp_items_map: dict[int, tuple[v2items.LiteralItem, ...]] = {}
    camp_gear_attrs: dict[int, tuple[float, float, float]] = {}
    camp_spirit_caps: dict[int, int] = {1: 30, 2: 30, 3: 60, 4: 60, 5: 100, 6: 100}
    if camp_acts_meta:
        from sebbuild_poe2.maa_sword import campaign_opt as CO

        for act_i, act_d in camp_acts_meta.items():
            wb = act_d.get("weapon_base")
            gp = act_d.get("gear_profile")
            asc_l_c = list(act_d.get("asc_nodes") or ())
            w_red_c = 50.0 if ("1718" in asc_l_c) else (20.0 if ("50042" in asc_l_c) else 0.0)
            if wb and gp and wb in v2items.BASES:
                c_its = CO.build_campaign_gear_set(act_i, str(wb), str(gp))
                camp_items_map[act_i] = c_its
                c_agg = v2items.aggregate_gear(list(c_its), giants_blood=False, weapon_attr_red_pct=w_red_c)
                cg = c_agg["global"]
                camp_gear_attrs[act_i] = (
                    float(cg.get("str", 0.0)),
                    float(cg.get("dex", 0.0)),
                    float(cg.get("int", 0.0)),
                )
                camp_base_req[act_i] = (
                    int(c_agg["req_str"]),
                    int(c_agg["req_dex"]),
                    int(c_agg["req_int"]),
                )
                base_sp_q = {1: 30, 2: 30, 3: 60, 4: 60, 5: 100, 6: 100}[act_i]
                camp_spirit_caps[act_i] = int(base_sp_q)
            elif wb and wb in v2items.BASES:
                bd_w = v2items.BASES[wb]
                w_mult = 1.0 - w_red_c / 100.0
                bs0, bd0, bi0 = camp_base_req[act_i]
                camp_base_req[act_i] = (
                    max(bs0, math.floor(bd_w.req_str * w_mult)),
                    max(bd0, math.floor(bd_w.req_dex * w_mult)),
                    bi0,
                )
    camp_lv_map = {
        1: 16,
        2: 28,
        3: 44,
        4: 54,
        5: 60,
        6: 65,
        7: M.TIER_LEVELS["Early"],
        8: M.TIER_LEVELS["Mid"],
        9: M.TIER_LEVELS["Late"],
        10: M.TIER_LEVELS["Chase"],
    }
    stage_node_seq = [(i, camp_trees[i]) for i in range(1, 7)] + [
        (7, E_raw["alloc_nodes"]),
        (8, M_raw["alloc_nodes"]),
        (9, L_raw["alloc_nodes"]),
        (10, C_raw["alloc_nodes"]),
    ]
    raw_end_by_snum = {7: E_raw, 8: M_raw, 9: L_raw, 10: C_raw}
    end_agg_by_snum = {
        7: (e_agg, eg_s, eg_d, eg_i),
        8: (m_agg, mg_s, mg_d, mg_i),
        9: (l_agg, lg_s, lg_d, lg_i),
        10: (c_agg, cg_s, cg_d, cg_i),
    }
    eff_cc = v4.resolve_campaign_choices(
        campaign_choices
        if campaign_choices is not None
        else (
            L_raw.get("campaign_choices")
            or C_raw.get("campaign_choices")
            or E_raw.get("campaign_choices")
            or ((campaign_result or {}).get("campaign_choices") if isinstance(campaign_result, dict) else None)
        ),
        karui_lesson=(karui_lesson or L_raw.get("karui_lesson") or "rakiata"),
    )
    eff_karui = eff_cc.karui_lesson
    _tat_s_i, _tat_d_i, _tat_i_i = CC.campaign_tattoo_attribute_bonuses(eff_cc)
    _tat_s, _tat_d, _tat_i = float(_tat_s_i), float(_tat_d_i), float(_tat_i_i)
    plan_inputs = []
    for snum, an in stage_node_seq:
        sbar_tmp = stage_skill_bar(snum, raw_end_by_snum.get(snum), campaign_stage=camp_acts_meta.get(snum))
        gs, gd, gi = calc_global_support_reqs(sbar_tmp)
        ps, pd, pi = calc_per_skill_support_reqs(sbar_tmp, camp_lv_map[snum], snum)
        _ts_add = _tat_s if snum >= 4 else 0.0
        _td_add = _tat_d if snum >= 4 else 0.0
        _ti_add = _tat_i if snum >= 4 else 0.0
        if snum <= 6:
            bs, bd, bi = camp_base_req[snum]
            camp_gs, camp_gd, camp_gi = camp_gear_attrs.get(snum, (0.0, 0.0, 0.0))
            plan_inputs.append(
                (
                    snum,
                    an,
                    max(bs, gs, ps),
                    max(bd, gd, pd),
                    max(bi, gi, pi),
                    camp_gs + _ts_add,
                    camp_gd + _td_add,
                    camp_gi + _ti_add,
                )
            )
        else:
            t_agg, tg_s, tg_d, tg_i = end_agg_by_snum[snum]
            raw_attrs = raw_end_by_snum[snum].get("attributes") or {}
            plan_inputs.append(
                (
                    snum,
                    an,
                    max(int(t_agg["req_str"]), gs, ps, int(raw_attrs.get("req_str", 0))),
                    max(int(t_agg["req_dex"]), gd, pd, int(raw_attrs.get("req_dex", 0))),
                    max(int(t_agg["req_int"]), gi, pi, int(raw_attrs.get("req_int", 0))),
                    tg_s + _ts_add,
                    tg_d + _td_add,
                    tg_i + _ti_add,
                )
            )

    _camp_asc_pts_map = {1: 0, 2: 2, 3: 4, 4: 4, 5: 6, 6: 6}
    _camp_asc_by_act = {
        act_i: list((camp_acts_meta.get(act_i) or {}).get("asc_nodes") or ASC_STAGES[_camp_asc_pts_map[act_i]])
        for act_i in range(1, 7)
    }
    ws1_by_stage, ws2_by_stage = _plan_campaign_weapon_sets(
        camp_trees,
        E_raw["alloc_nodes"],
        E_raw["weapon_set_1_nodes"],
        E_raw["weapon_set_2_nodes"],
        tg,
        asc_nodes_by_act=_camp_asc_by_act,
    )
    stage_ws_splits: dict[int, tuple[Sequence[str], Sequence[str]]] = {1: ((), ())}
    for s_c in range(2, 7):
        stage_ws_splits[s_c] = (ws1_by_stage[s_c], ws2_by_stage[s_c])
    for s_e, raw_e in ((7, E_raw), (8, M_raw), (9, L_raw), (10, C_raw)):
        stage_ws_splits[s_e] = (raw_e["weapon_set_1_nodes"], raw_e["weapon_set_2_nodes"])

    # A future notable cannot justify spending points in the current act.
    # Test both active trees separately. The union can conceal a dangling path.
    for stage, alloc in stage_node_seq:
        ws1, ws2 = stage_ws_splits[stage]
        shared = set(alloc) - set(ws2) - set(stage_jewel_extras.get(stage, (None, [], None))[1])
        for weapon, extra in enumerate((ws1, ws2), 1):
            report = v4r.audit_attribute_node_hygiene(shared | set(extra), tg.adj, RAW_NODES, root=DUELIST_ROOT)
            if not report.is_clean:
                raise ValueError(f"Stage {stage} weapon set {weapon} has unfinished or redundant travel: {report}")

    bonus_asc_by_stage: dict[str, int] = {}
    for act_i in range(1, 7):
        _act_d = camp_acts_meta.get(act_i) or {}
        _asc_n_c = _act_d.get("asc_nodes") or ASC_STAGES[_camp_asc_pts_map[act_i]]
        _asc_id_c, _, _ = _resolve_duelist_asc_meta(_asc_n_c, _act_d)
        bonus_asc_by_stage[_STAGE_LABEL_BY_NUM[act_i]] = int(v4.compute_asc_extra_passive_pts(_asc_n_c, _asc_id_c))
    for s_e, raw_e in ((7, E_raw), (8, M_raw), (9, L_raw), (10, C_raw)):
        _asc_n = raw_e.get("asc_nodes") or ()
        _asc_id, _, _ = _resolve_duelist_asc_meta(_asc_n, raw_e)
        bonus_asc_by_stage[_STAGE_LABEL_BY_NUM[s_e]] = int(v4.compute_asc_extra_passive_pts(_asc_n, _asc_id))

    stage_ws3_reqs: dict[int, tuple[int, int, int, float]] = {}
    for s_e, raw_e in ((9, L_raw), (10, C_raw)):
        _use_gt_e = bool((raw_e.get("gear_spec") or {}).get("use_ws3_greentusk")) or bool(
            ((raw_e.get("manual_actions") or {}).get("rotation_flags") or {}).get("use_ws3_greentusk")
        )
        if _use_gt_e:
            sbar_w3 = stage_skill_bar(s_e, raw_e)
            gs3, gd3, gi3 = calc_global_support_reqs(sbar_w3)
            # Active skills on Weapon Set III (Engage + persistent Spirit buffs enabled on WS3).
            ws3_active_bar = [row for row in sbar_w3 if row[0] == "Engage" or row[0] in _MAA_PERSISTENT_WS3_SKILLS]
            ps3, pd3, pi3 = calc_per_skill_support_reqs(ws3_active_bar, camp_lv_map[s_e], s_e)
            # Dual Greentusk gives +30 Dex (`2 x +15 Dex`) and requires Lv24 (25 Str / 25 Dex).
            stage_ws3_reqs[s_e] = (max(25, gs3, ps3), max(25, gd3, pd3), max(0, gi3, pi3), 30.0)

    travel_maps_by_stage = plan_per_stage_travel_maps(
        plan_inputs,
        preferred_travel={i: row.get("travel_allocs") or {} for i, row in (camp_acts_meta | raw_end_by_snum).items()}
        if len(camp_acts_meta) == 6
        else None,
        stage_ws_splits=stage_ws_splits,
        stage_jewel_extras=stage_jewel_extras,
        bonus_asc_passives_by_stage=bonus_asc_by_stage,
        stage_ws3_reqs=stage_ws3_reqs,
    )

    # Authoritatively re-evaluate all 6 campaign acts on the EXACT final exported travel maps, jewels,
    # skill bars, and gear sets — verifying 0 respec (incl. 0 travel flips) across Acts 1–6!
    if camp_acts_meta and camp_items_map:
        from sebbuild_poe2.maa_sword import campaign_opt as CO

        if all(camp_acts_meta.get(i, {}).get("skill_setup") for i in range(1, 7)):
            optimize_campaign_mapping(
                camp_trees, camp_acts_meta, E_raw, tg, ws1_by_stage, ws2_by_stage, travel_maps_by_stage, eff_cc
            )
        for act_i in range(1, 7):
            act_d = camp_acts_meta.get(act_i)
            if not (
                isinstance(act_d, dict)
                and act_d.get("weapon_base")
                and act_d.get("gear_profile")
                and act_d.get("skill_setup")
            ):
                continue
            if act_i > 1:
                rep_c = M.measure_stage_respec(
                    camp_trees[act_i - 1],
                    camp_trees[act_i],
                    prev_travel=travel_maps_by_stage[act_i - 1],
                    next_travel=travel_maps_by_stage[act_i],
                )
                assert rep_c.respec_points == 0, (
                    f"Synced Act {act_i - 1} -> Act {act_i} violated 0 campaign respec (incl. travel flips): {rep_c}"
                )
            sk_s = act_d["skill_setup"]
            sk_cand = {
                "id": sk_s["id"],
                "mark_mapping_only": sk_s.get("mark_mapping_only", False),
                "ready_stance_chain": sk_s.get("ready_stance_chain", False),
                "main_boss": (sk_s["main_boss"][0], tuple(sk_s["main_boss"][1])),
                "main_clear": (sk_s["main_clear"][0], tuple(sk_s["main_clear"][1])),
                "dash": (sk_s["dash"][0], tuple(sk_s["dash"][1])),
                "buffs": tuple((b[0], tuple(b[1])) for b in sk_s["buffs"]),
            }
            c_jwls = stage_jewel_extras.get(act_i, (None, None, None))[0] or ()
            tmap_act = {
                n: travel_maps_by_stage[act_i][n] for n in travel_maps_by_stage[act_i] if n in set(camp_trees[act_i])
            }
            clear_nodes = sorted(
                (set(camp_trees[act_i]) - set(ws2_by_stage.get(act_i, ()))) | set(ws1_by_stage.get(act_i, ())), key=int
            )
            re_ev = CO.evaluate_campaign_act(
                act_i,
                camp_trees[act_i],
                str(act_d["weapon_base"]),
                str(act_d["gear_profile"]),
                sk_cand,
                list(act_d.get("asc_nodes") or ()),
                travel_map_override=tmap_act,
                clear_nodes=clear_nodes,
                jewel_loadout=c_jwls,
                karui_lesson=eff_karui,
                campaign_choices=eff_cc,
            )
            assert re_ev["legal"], (
                f"Synced Act {act_i} failed authoritative replay on exported travel/jewels/gear: {re_ev['rejected_reason']}"
            )
            act_d["travel_allocs"] = tmap_act
            act_d["metrics"] = {k: v for k, v in re_ev.items() if k != "travel_map"}
            _socks_act = sorted(
                (str(n) for n in camp_trees[act_i] if tg.eff_nodes.get(str(n), {}).get("isJewelSocket")),
                key=int,
            )
            act_d["jewel_decision"] = {
                "allocated_sockets": _socks_act,
                "jewel_count": len(_socks_act),
                "note": (
                    "Act 1 strictly 0 jewel sockets (roll_policy)."
                    if act_i == 1
                    else f"Evaluated real 1-mod StandardRareJewel (`build_campaign_jewels`) vs passives; allocated {len(_socks_act)} socket(s)."
                ),
            }
            # Refresh evaluated_* tables on the EXACT exported monotonic travel map so JSON parity holds 100%!
            spec_c = CO.CAMPAIGN_STAGE_SPECS[act_i]
            w_rows_s: list[dict] = []
            for wb_s in spec_c["weapon_candidates"]:
                ev_ws = CO.evaluate_campaign_act(
                    act_i,
                    camp_trees[act_i],
                    wb_s,
                    str(act_d["gear_profile"]),
                    sk_cand,
                    list(act_d.get("asc_nodes") or ()),
                    travel_map_override=tmap_act,
                    clear_nodes=clear_nodes,
                    jewel_loadout=c_jwls,
                    karui_lesson=eff_karui,
                    campaign_choices=eff_cc,
                )
                w_rows_s.append(
                    {
                        "weapon_base": wb_s,
                        "legal": ev_ws["legal"],
                        "pdps": ev_ws.get("weapon_pdps"),
                        "boss_dps": ev_ws.get("boss_dps"),
                        "clear_dps": ev_ws.get("clear_dps"),
                        "objective": ev_ws["objective"] if ev_ws["legal"] else None,
                        "rejected_reason": ev_ws.get("rejected_reason", ""),
                        "status": (
                            "selected"
                            if wb_s == str(act_d["weapon_base"])
                            else (ev_ws.get("rejected_reason") or "rejected_dominated")
                        ),
                    }
                )
            w_rows_s.sort(
                key=lambda r: (1 if r["status"] == "selected" else 0, 1 if r["legal"] else 0, r["objective"] or -1e9),
                reverse=True,
            )
            act_d["evaluated_weapons"] = w_rows_s

            gp_rows_s: list[dict] = []
            for gp_s in CO.campaign_gear_variants(act_i):
                ev_gs = CO.evaluate_campaign_act(
                    act_i,
                    camp_trees[act_i],
                    str(act_d["weapon_base"]),
                    gp_s,
                    sk_cand,
                    list(act_d.get("asc_nodes") or ()),
                    travel_map_override=tmap_act,
                    clear_nodes=clear_nodes,
                    jewel_loadout=c_jwls,
                    karui_lesson=eff_karui,
                    campaign_choices=eff_cc,
                )
                gp_rows_s.append(
                    {
                        "gear_profile": gp_s,
                        "legal": ev_gs["legal"],
                        "boss_dps": ev_gs.get("boss_dps"),
                        "clear_dps": ev_gs.get("clear_dps"),
                        "life": ev_gs.get("life"),
                        "phys_mh": ev_gs.get("phys_mh"),
                        "ele_mh": ev_gs.get("ele_mh"),
                        "eff_ms_pct": ev_gs.get("eff_ms_pct"),
                        "objective": ev_gs["objective"] if ev_gs["legal"] else None,
                        "rejected_reason": ev_gs.get("rejected_reason", ""),
                        "status": (
                            "selected"
                            if gp_s == str(act_d["gear_profile"])
                            else (ev_gs.get("rejected_reason") or "rejected_dominated")
                        ),
                    }
                )
            gp_rows_s.sort(
                key=lambda r: (1 if r["status"] == "selected" else 0, 1 if r["legal"] else 0, r["objective"] or -1e9),
                reverse=True,
            )
            act_d["evaluated_gear_profiles"] = gp_rows_s

            s_rows_s: list[dict] = []
            _seen_s_ids: set[str] = set()
            for skc_s in [sk_cand, *CO._campaign_skill_candidates(act_i)]:
                if skc_s["id"] in _seen_s_ids:
                    continue
                _seen_s_ids.add(skc_s["id"])
                ev_ss = CO.evaluate_campaign_act(
                    act_i,
                    camp_trees[act_i],
                    str(act_d["weapon_base"]),
                    str(act_d["gear_profile"]),
                    skc_s,
                    list(act_d.get("asc_nodes") or ()),
                    travel_map_override=tmap_act,
                    clear_nodes=clear_nodes,
                    jewel_loadout=c_jwls,
                    karui_lesson=eff_karui,
                    campaign_choices=eff_cc,
                )
                reason = ev_ss.get("rejected_reason", "")
                if (
                    not reason
                    and act_i >= 2
                    and not CO._has_campaign_frenzy_source(skc_s, list(act_d.get("asc_nodes") or ()))
                ):
                    reason = "missing_frenzy_source"
                s_rows_s.append(
                    {
                        "skill_id": skc_s["id"],
                        "legal": ev_ss["legal"],
                        "main_boss": f"{skc_s['main_boss'][0]} ({', '.join(skc_s['main_boss'][1])})",
                        "main_clear": f"{skc_s['main_clear'][0]} ({', '.join(skc_s['main_clear'][1])})",
                        "boss_dps": ev_ss.get("boss_dps"),
                        "clear_dps": ev_ss.get("clear_dps"),
                        "hob_bonus_dps": ev_ss.get("hob_bonus_dps"),
                        "hoa_bonus_dps": ev_ss.get("hoa_bonus_dps"),
                        "eff_ms_pct": ev_ss.get("eff_ms_pct"),
                        "spirit": ev_ss.get("spirit"),
                        "objective": ev_ss["objective"] if ev_ss["legal"] else None,
                        "rejected_reason": reason,
                        "status": ("selected" if skc_s["id"] == sk_cand["id"] else (reason or "rejected_dominated")),
                    }
                )
            s_rows_s.sort(
                key=lambda r: (1 if r["status"] == "selected" else 0, 1 if r["legal"] else 0, r["objective"] or -1e9),
                reverse=True,
            )
            act_d["evaluated_skills"] = s_rows_s

    eff_chase_atalui = bool(chase_use_atalui if chase_use_atalui is not None else C_raw.get("chase_use_atalui", False))
    maa_v6 = next(b for b in v4.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")

    def _bp_from_raw(raw_t: dict, *, is_v7: bool, chase_atalui_flag: bool = False) -> v4.V3Blueprint:
        return _build_endgame_blueprint_from_raw(
            raw_t,
            maa_v6=maa_v6,
            is_v7=is_v7,
            eff_karui=eff_karui,
            campaign_choices=eff_cc,
            chase_atalui_flag=chase_atalui_flag,
        )

    def _preserve_meta(sim_out: dict, raw_src: dict) -> dict:
        _is_knight_row = sim_out.get("asc_id") == "Duelist2" or raw_src.get("asc_id") == "Duelist2"
        _knight_only = ("knight_standard", "knight_crusade_mode", "squire_skills")
        for mk in (
            "asc_id",
            "asc_name",
            "asc_start",
            "giants_blood",
            "weapon_mode",
            "use_laviangas",
            "knight_standard",
            "knight_crusade_mode",
            "squire_skills",
            "gear_spec",
            "arch_id",
            "asc_preset",
            "spirit_preset",
            "defensive_style",
            "formative_years",
            "cyc_supports",
            "eviscerate_supports",
            "infernal_step_supports",
            "icry_supports",
            "bc_supports",
            "smark_supports",
            "rd_supports",
            "clear_cyclone_ws1",
            "clear_skill_mode",
            "ws1_sword_base",
            "use_cradle_of_blood",
            "warband_choice",
            "map_stance_mode",
            "map_charge_route",
            "search_evidence",
            "jewel_family_best_scores",
        ):
            if mk in _knight_only and not _is_knight_row:
                continue
            if mk in raw_src:
                sim_out[mk] = raw_src[mk]
        return sim_out

    bp_early = _bp_from_raw(E_raw, is_v7=False)
    bp_mid = _bp_from_raw(M_raw, is_v7=False)
    bp_late = _bp_from_raw(L_raw, is_v7=True)
    bp_chase = _bp_from_raw(C_raw, is_v7=True, chase_atalui_flag=eff_chase_atalui)

    E = _preserve_meta(
        v4.simulate_v3_build_tier(
            bp_early,
            "early",
            fixed_alloc_nodes=E_raw["alloc_nodes"],
            travel_allocs_override=dict(travel_maps_by_stage[7]),
            ws2_nodes_override=E_raw["weapon_set_2_nodes"],
            ws1_nodes_override=E_raw["weapon_set_1_nodes"],
            items_override=early_items,
            jewel_loadout=e_jewels,
            disconnected_nodes=e_disc or None,
            amulet_anoint=stage_jewel_extras[7][2],
        ),
        E_raw,
    )
    M_res = _preserve_meta(
        v4.simulate_v3_build_tier(
            bp_mid,
            "mid",
            fixed_alloc_nodes=M_raw["alloc_nodes"],
            travel_allocs_override=dict(travel_maps_by_stage[8]),
            ws2_nodes_override=M_raw["weapon_set_2_nodes"],
            ws1_nodes_override=M_raw["weapon_set_1_nodes"],
            items_override=mid_items,
            jewel_loadout=m_jewels,
            disconnected_nodes=m_disc or None,
            amulet_anoint=stage_jewel_extras[8][2],
        ),
        M_raw,
    )
    L = _preserve_meta(
        v4.simulate_v3_build_tier(
            bp_late,
            "late",
            fixed_alloc_nodes=L_raw["alloc_nodes"],
            travel_allocs_override=dict(travel_maps_by_stage[9]),
            ws2_nodes_override=L_raw["weapon_set_2_nodes"],
            ws1_nodes_override=L_raw["weapon_set_1_nodes"],
            items_override=late_items,
            jewel_loadout=l_jewels,
            disconnected_nodes=l_disc or None,
            amulet_anoint=stage_jewel_extras[9][2],
        ),
        L_raw,
    )
    C = _preserve_meta(
        v4.simulate_v3_build_tier(
            bp_chase,
            "chase",
            fixed_alloc_nodes=C_raw["alloc_nodes"],
            travel_allocs_override=dict(travel_maps_by_stage[10]),
            ws2_nodes_override=C_raw["weapon_set_2_nodes"],
            ws1_nodes_override=C_raw["weapon_set_1_nodes"],
            items_override=chase_items,
            jewel_loadout=c_jewels,
            disconnected_nodes=c_disc or None,
            amulet_anoint=stage_jewel_extras[10][2],
        ),
        C_raw,
    )
    C["chase_use_atalui"] = eff_chase_atalui

    return {
        "tg": tg,
        "camp_trees": camp_trees,
        "camp_acts_meta": camp_acts_meta,
        "camp_asc_stages": (
            {int(k): list(v) for k, v in campaign_result.get("asc_stages", {}).items()}
            if isinstance(campaign_result, dict) and isinstance(campaign_result.get("asc_stages"), dict)
            else None
        ),
        "ws1_by_stage": ws1_by_stage,
        "ws2_by_stage": ws2_by_stage,
        "stage_jewel_extras": stage_jewel_extras,
        "camp_items_map": camp_items_map,
        "camp_spirit_caps": camp_spirit_caps,
        "early_items": early_items,
        "mid_items": mid_items,
        "late_items": late_items,
        "chase_items": chase_items,
        "gear_attrs": {
            **{i: camp_gear_attrs.get(i, (0.0, 0.0, 0.0)) for i in range(1, 7)},
            7: (eg_s, eg_d, eg_i),
            8: (mg_s, mg_d, mg_i),
            9: (lg_s, lg_d, lg_i),
            10: (cg_s, cg_d, cg_i),
        },
        "travel_maps_by_stage": travel_maps_by_stage,
        "monotonic_travel_plan": dict(travel_maps_by_stage[6]),
        "act1_travel_plan": dict(travel_maps_by_stage[1]),
        "karui_lesson": eff_karui,
        "campaign_choices": v4.campaign_choices_to_dict(eff_cc),
        "chase_use_atalui": eff_chase_atalui,
        "E": E,
        "M": M_res,
        "L": L,
        "C": C,
    }


def canonical_pob_gameplay_sha256(pob_xml: str) -> str:
    """SHA-256 of canonical gameplay XML (`<Tree>`, `<Skills>`, `<Items>`, `<Config>`), ignoring `PlayerStat`/`Notes`.

    Delegates to shared ``sebbuild_poe2.core.ehp_gate.compute_raw_section_gameplay_hash``.
    """
    from sebbuild_poe2.core.ehp_gate import compute_raw_section_gameplay_hash

    return compute_raw_section_gameplay_hash(pob_xml)


def verify_campaign_xml_zero_ws_reassignments(pob_xml: str) -> None:
    """Validate exported PoB2 XML `<Tree><Spec>` stages 1..6 have ZERO weapon-set reassignments across Acts 1->6."""
    import xml.etree.ElementTree as _ET

    root = _ET.fromstring(pob_xml)
    specs = root.findall("./Tree/Spec")
    assert len(specs) >= 6, f"Expected >=6 campaign Specs in PoB2 XML, got {len(specs)}"
    prev_bucket: dict[str, str] | None = None
    for act_idx in range(1, 7):
        sp = specs[act_idx - 1]
        base_nodes = {n.strip() for n in (sp.attrib.get("nodes") or "").split(",") if n.strip()}
        ws1_el = sp.find("WeaponSet1")
        ws2_el = sp.find("WeaponSet2")
        w1_nodes = {
            n.strip()
            for n in ((ws1_el.attrib.get("nodes") if ws1_el is not None else "") or "").split(",")
            if n.strip()
        }
        w2_nodes = {
            n.strip()
            for n in ((ws2_el.attrib.get("nodes") if ws2_el is not None else "") or "").split(",")
            if n.strip()
        }
        cur_bucket: dict[str, str] = {}
        for nid in (base_nodes | w1_nodes | w2_nodes) - {DUELIST_ROOT}:
            if nid in w1_nodes:
                cur_bucket[nid] = "ws1"
            elif nid in w2_nodes:
                cur_bucket[nid] = "ws2"
            else:
                cur_bucket[nid] = "shared"
        if prev_bucket is not None:
            moved = [
                (nid, prev_bucket[nid], cur_bucket[nid])
                for nid in sorted(set(prev_bucket) & set(cur_bucket), key=int)
                if prev_bucket[nid] != cur_bucket[nid]
            ]
            assert not moved, f"Exported PoB2 XML Act {act_idx - 1}->Act {act_idx} has WS reassignments: {moved}"
        prev_bucket = cur_bucket


def verify_exported_pob_ehp(
    pob_xml: str,
    *,
    saved_all: dict,
    est_late: float,
    est_chase: float,
    require_live_pob: bool,
    is_production_results: bool = False,
    results_path: pathlib.Path | None = None,
) -> dict[str, float]:
    """Enforce Late TotalEHP >= 12000.0 and Chase TotalEHP > 15000.0 on exported PoB2 XML before live publish.

    - Calls production `sebbuild_poe2.core.pob_ehp.assert_pob_ehp` whenever `SEBBUILD_POB2_SRC` is configured,
      and atomically persists refreshed `pob2_verified_ehp` (bound to `canonical_pob_gameplay_sha256`) back
      to `results_path` so subsequent offline CI `--no-upload` rebuilds pass without manual JSON injection.
    - When `SEBBUILD_POB2_SRC` is absent: blocks live publish (`require_live_pob=True`), while offline CI
      (`--no-upload`) verifies `saved_all["pob2_verified_ehp"]` bound to exact `canonical_pob_gameplay_sha256(pob_xml)`.
    """
    from sebbuild_poe2.core import pob_ehp as _pob_ehp

    def _ws1_cyclone_xml_for_stage(xml_str: str, st_idx_ws1: int) -> tuple[int, str] | None:
        """Return `(group_idx, xml)` with mainSocketGroup switched to stage's active WS1 clear skill."""
        try:
            root_ws1 = ET.fromstring(xml_str)
        except ET.ParseError:
            return None
        skill_sets_ws1 = root_ws1.findall("./Skills/SkillSet")
        if len(skill_sets_ws1) < st_idx_ws1:
            return None
        sks_st = skill_sets_ws1[st_idx_ws1 - 1].findall("Skill")
        chosen_group: int | None = None
        for cand_sk in ("Eviscerate", "Infernal Step", "Rending Dash", "Cyclone"):
            c_idx = next(
                (
                    i + 1
                    for i, sk in enumerate(sks_st)
                    if sk.attrib.get("set1") == "true"
                    and any(g.attrib.get("nameSpec") == cand_sk for g in sk.findall("Gem"))
                ),
                None,
            )
            if c_idx is not None:
                chosen_group = c_idx
                break
        if chosen_group is None:
            raise ValueError(f"Could not locate a Set I clear Skill group in stage {st_idx_ws1} XML for WS1 EHP gate")
        ws1_txt, n_sub = re.subn(
            r'(<Build\b[^>]*\bmainSocketGroup=")[^"]+(")',
            rf"\g<1>{chosen_group}\g<2>",
            xml_str,
            count=1,
        )
        if n_sub != 1:
            raise ValueError("Failed to rewrite mainSocketGroup for WS1 PoB2 EHP measurement")
        # Also switch PoB2 active weapon set from WS2 to WS1 (`useSecondWeaponSet="false"`) so PoB2 evaluates
        # the actual WS1 tree & weapon set instead of keeping WS2 active!
        ws1_txt = re.sub(r'\buseSecondWeaponSet="true"', 'useSecondWeaponSet="false"', ws1_txt)
        return chosen_group, ws1_txt

    ws1_st9 = _ws1_cyclone_xml_for_stage(pob_xml, 9)
    ws1_st10 = _ws1_cyclone_xml_for_stage(pob_xml, 10)
    has_pob_env = bool(os.environ.get("SEBBUILD_POB2_SRC", "").strip())
    if has_pob_env:
        measured = _pob_ehp.assert_pob_ehp(pob_xml)
        late_v = float(measured["late"])
        chase_v = float(measured["chase"])
        verified_rec: dict[str, object] = {
            "late": late_v,
            "chase": chase_v,
            "gameplay_sha256": canonical_pob_gameplay_sha256(pob_xml),
            "pob2_version": "0.26.0",
            "config": "default Average luck (EHPUnluckyWorstOf=1), Pinnacle Boss",
        }
        ret_map: dict[str, float] = {"late": late_v, "chase": chase_v}
        if ws1_st9 is not None and ws1_st10 is not None:
            if ws1_st9[0] == ws1_st10[0]:
                measured_ws1 = _pob_ehp.assert_pob_ehp(ws1_st9[1])
                late_ws1_v = float(measured_ws1["late"])
                chase_ws1_v = float(measured_ws1["chase"])
            else:
                measured_ws1_9 = _pob_ehp.assert_pob_ehp(ws1_st9[1])
                measured_ws1_10 = _pob_ehp.assert_pob_ehp(ws1_st10[1])
                late_ws1_v = float(measured_ws1_9["late"])
                chase_ws1_v = float(measured_ws1_10["chase"])
            verified_rec["late_ws1_cyclone"] = late_ws1_v
            verified_rec["chase_ws1_cyclone"] = chase_ws1_v
            verified_rec["config"] = (
                "default Average luck (EHPUnluckyWorstOf=1), Pinnacle Boss (both WS2 Worldcutter & WS1 Clear gated)"
            )
            ret_map["late_ws1_cyclone"] = late_ws1_v
            ret_map["chase_ws1_cyclone"] = chase_ws1_v
        prev_rec = saved_all.get("pob2_verified_ehp")
        saved_all["pob2_verified_ehp"] = verified_rec
        if results_path is not None and results_path.exists() and prev_rec != verified_rec:
            from sebbuild_poe2.core.ehp_gate import atomic_write_json

            atomic_write_json(results_path, saved_all, trailing_newline=False)
        return ret_map

    if require_live_pob:
        raise RuntimeError(
            "Live poe.ninja publish blocked: raw headless PoB2 TotalEHP verification requires SEBBUILD_POB2_SRC "
            "(never use XML PlayerStat or phys EHP proxy as live publish proof)."
        )

    # Offline CI path (--no-upload without PoB2 binary installed): verify persisted headless measurement bound to exact XML!
    xml_sha = canonical_pob_gameplay_sha256(pob_xml)
    rec = saved_all.get("pob2_verified_ehp")
    if isinstance(rec, dict) and rec.get("gameplay_sha256") == xml_sha:
        late_v = float(rec["late"])
        chase_v = float(rec["chase"])
        if not _pob_ehp.meets_ehp_floor("late", late_v):
            raise ValueError(f"Offline verified PoB2 TotalEHP failed: Late {late_v:.6f} < 12000.0")
        if not _pob_ehp.meets_ehp_floor("chase", chase_v):
            raise ValueError(f"Offline verified PoB2 TotalEHP failed: Chase {chase_v:.6f} <= 15000.0")
        if "late_ws1_cyclone" in rec and "chase_ws1_cyclone" in rec:
            late_ws1_v = float(rec["late_ws1_cyclone"])
            chase_ws1_v = float(rec["chase_ws1_cyclone"])
            if not _pob_ehp.meets_ehp_floor("late", late_ws1_v):
                raise ValueError(f"Offline verified PoB2 WS1 Clear TotalEHP failed: Late {late_ws1_v:.6f} < 12000.0")
            if not _pob_ehp.meets_ehp_floor("chase", chase_ws1_v):
                raise ValueError(f"Offline verified PoB2 WS1 Clear TotalEHP failed: Chase {chase_ws1_v:.6f} <= 15000.0")
            return {"late": late_v, "chase": chase_v, "late_ws1_cyclone": late_ws1_v, "chase_ws1_cyclone": chase_ws1_v}
        if is_production_results and ws1_st9 is not None and ws1_st10 is not None:
            raise ValueError(
                "Offline CI PoB2 TotalEHP gate failed: `pob2_verified_ehp` missing `late_ws1_cyclone`/`chase_ws1_cyclone`."
            )
        return {"late": late_v, "chase": chase_v}

    if is_production_results:
        raise ValueError(
            f"Offline CI PoB2 TotalEHP gate failed: missing or mismatched `pob2_verified_ehp` for gameplay_sha256={xml_sha}. "
            "Re-run build with SEBBUILD_POB2_SRC & SEBBUILD_LUAJIT to refresh exact headless PoB2 measurements."
        )
    # Synthetic unit test offline rebuild (tmp_path results): enforce analytical surrogate thresholds cleanly
    if not _pob_ehp.meets_ehp_floor("late", est_late):
        raise ValueError(f"Offline build blocked: Late est TotalEHP {est_late:.2f} < 12000.0")
    if not _pob_ehp.meets_ehp_floor("chase", est_chase):
        raise ValueError(f"Offline build blocked: Chase est TotalEHP {est_chase:.2f} <= 15000.0")
    return {"late": float(est_late), "chase": float(est_chase)}


def main() -> None:
    build_ver = _get_build_version()
    v4_all = json.loads(V4_RES_PATH.read_text())
    synced = sync_endgame_with_monotonic_travel(
        v4_all["early"],
        v4_all["mid"],
        v4_all["late"],
        v4_all["chase"],
        sensitivity=v4_all.get("sensitivity"),
        campaign_result=v4_all.get("campaign_stages"),
    )
    eff_karui = synced["karui_lesson"]
    eff_cc_main = v4.resolve_campaign_choices(synced.get("campaign_choices"), karui_lesson=eff_karui)
    karui_act4_zh = (
        "萊基亞塔的教誨（15% 護甲套用元素＋12% 閃避偏斜＋12% 加速護盾充能）"
        if eff_karui == "rakiata"
        else "岡姆的教誨（+30% 全域防禦）"
    )
    tg, camp_trees = synced["tg"], synced["camp_trees"]
    camp_acts_meta = synced.get("camp_acts_meta") or {}
    camp_asc_stages = synced.get("camp_asc_stages") or ASC_STAGES
    stage_jewel_extras = synced["stage_jewel_extras"]
    end_items_map = {
        7: synced["early_items"],
        8: synced["mid_items"],
        9: synced["late_items"],
        10: synced["chase_items"],
    }
    travel_maps_by_stage = synced["travel_maps_by_stage"]
    ws1_by_stage, ws2_by_stage = synced["ws1_by_stage"], synced["ws2_by_stage"]
    E, M_res, L, C = synced["E"], synced["M"], synced["L"], synced["C"]

    # Hard export gate: EVERY endgame tier MUST meet original unchanged MAA_SURVIVABILITY_FLOORS, sustain, and res caps!
    for _t_name, _t_res, _t_items in (
        ("early", E, synced["early_items"]),
        ("mid", M_res, synced["mid_items"]),
        ("late", L, synced["late_items"]),
        ("chase", C, synced["chase_items"]),
    ):
        _fl = v4r.MAA_SURVIVABILITY_FLOORS[_t_name]
        _d = _t_res["defenses"]
        _s = _t_res["offense"]["sustain_detail"]
        assert _s.get("sustain_ok", False), f"Export blocked: {_t_name} failed sustain gate: {_s}"
        assert _t_res["clearing"]["clear_sustain_ok"], f"{_t_name} failed clear sustain"
        assert _d["life"] >= _fl[0], f"Export blocked: {_t_name} Life {_d['life']} < floor {_fl[0]}"
        assert _d["static_phys_mh"] >= _fl[1], (
            f"Export blocked: {_t_name} Phys MH {_d['static_phys_mh']} < floor {_fl[1]}"
        )
        assert _d["static_ele_mh"] >= _fl[2], f"Export blocked: {_t_name} Ele MH {_d['static_ele_mh']} < floor {_fl[2]}"
        assert _d["static_chaos_mh"] >= _fl[3], (
            f"Export blocked: {_t_name} Chaos MH {_d['static_chaos_mh']} < floor {_fl[3]}"
        )
        if _t_name not in ("early", "mid"):
            _res_vals = [int(x) for x in _d["res"].split("/")]
            assert _res_vals[0] >= 75 and _res_vals[1] >= 75 and _res_vals[2] >= 75, (
                f"Export blocked: {_t_name} Ele Res below 75% cap: {_d['res']}"
            )
            assert _res_vals[3] >= 75, f"Export blocked: {_t_name} Chaos Res below 75% cap: {_d['res']}"
            _uses_bp = any(it.computed_global.get("blood_price_pct", 0.0) > 0.0 for it in _t_items)
            if _uses_bp:
                assert _d["raw_res"]["chaos"] >= 86.0, (
                    f"Export blocked: {_t_name} Blood Price raw Chaos Res below 86% overcap gate: {_d['raw_res']}"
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
        ),
        (
            4,
            "萬兵之主雙手劍 第 4 章",
            "Master_at_Arms_Sword_Act_4",
            54,
            70,
            4,
            4,
            60,
            camp_trees[4],
            None,
            None,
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
        ),
        (
            7,
            f"{_stage_archetype_prefix_zh(E)} 終局前期",
            "Master_at_Arms_Sword_Early_Endgame",
            M.TIER_LEVELS["Early"],
            M.stage_passive_budget(
                "early", v4.compute_asc_extra_passive_pts(E.get("asc_nodes"), str(E.get("asc_id") or "Duelist1"))
            ),
            8,
            99,
            100,
            E["alloc_nodes"],
            E,
            E["gear_summary"],
        ),
        (
            8,
            f"{_stage_archetype_prefix_zh(M_res)} 終局中期",
            "Master_at_Arms_Sword_Mid_Endgame",
            M.TIER_LEVELS["Mid"],
            M.stage_passive_budget(
                "mid", v4.compute_asc_extra_passive_pts(M_res.get("asc_nodes"), str(M_res.get("asc_id") or "Duelist1"))
            ),
            8,
            99,
            100,
            M_res["alloc_nodes"],
            M_res,
            M_res["gear_summary"],
        ),
        (
            9,
            f"{_stage_archetype_prefix_zh(L)} 終局後期",
            "Master_at_Arms_Sword_Late_Endgame",
            M.TIER_LEVELS["Late"],
            M.stage_passive_budget(
                "late", v4.compute_asc_extra_passive_pts(L.get("asc_nodes"), str(L.get("asc_id") or "Duelist1"))
            ),
            8,
            99,
            100,
            L["alloc_nodes"],
            L,
            L["gear_summary"],
        ),
        (
            10,
            f"{_stage_archetype_prefix_zh(C)} 頂配",
            "Master_at_Arms_Sword_Chase",
            M.TIER_LEVELS["Chase"],
            M.stage_passive_budget(
                "chase", v4.compute_asc_extra_passive_pts(C.get("asc_nodes"), str(C.get("asc_id") or "Duelist1"))
            ),
            8,
            99,
            100,
            C["alloc_nodes"],
            C,
            C["gear_summary"],
        ),
    ]

    geom_camp = je.get_default_geometry()
    camp_items_map = synced.get("camp_items_map") or {}
    camp_spirit_caps = synced.get("camp_spirit_caps") or {}
    pob_stage_specs: list[SE.PobStageSpec] = []
    stage_built: list[dict] = []
    for snum, sname, slug, clv, pts, asc_pts, max_st, sp_cap, alloc_nodes, end_r, gear_list in STAGES:
        asc_nodes = _resolve_stage_asc_nodes(end_r, camp_asc_stages.get(asc_pts, ASC_STAGES[asc_pts]))
        camp_stage_d = camp_acts_meta.get(snum) if snum <= 6 else None
        eff_sp_cap = int(end_r["spirit"]["total"]) if end_r is not None else int(camp_spirit_caps.get(snum, sp_cap))
        sbar = stage_skill_bar(snum, end_r, campaign_stage=camp_stage_d)
        _st_asc_id, _, _ = _resolve_duelist_asc_meta(asc_nodes, end_r)
        w_attr_red = (
            0.0
            if _st_asc_id == "Duelist2"
            else (50.0 if ("1718" in asc_nodes) else (20.0 if ("50042" in asc_nodes) else 0.0))
        )
        has_bm_s = (
            bool(
                any(it.computed_global.get("blood_magic", 0.0) > 0.0 for it in end_items_map[snum])
                or (BLOOD_MAGIC_NODE in alloc_nodes)
            )
            if snum >= 7
            else False
        )
        camp_w_base = str(camp_stage_d["weapon_base"]) if (camp_stage_d and camp_stage_d.get("weapon_base")) else None
        st_j_load, st_j_disc, st_j_anoint = stage_jewel_extras.get(snum, (None, None, None))
        st_disc_list = sorted({str(n) for n in (st_j_disc or ())}, key=int)
        if snum <= 6:
            camp_errs = VAL.validate_campaign_jewel_socket_legality(
                snum, alloc_nodes, st_j_load or (), nodes_by_id=RAW_NODES
            )
            assert not camp_errs, f"Act {snum} failed campaign jewel legality gate: {camp_errs}"
            camp_gear_sum = list(camp_stage_d.get("gear_summary") or ()) if camp_stage_d else []
            camp_jwl_sum = (
                [v4.jewel_to_item_summary(jw, i + 1, geom_camp) for i, jw in enumerate(st_j_load)] if st_j_load else []
            )
            for _cj in camp_jwl_sum:
                if int(_cj.get("ilvl", clv)) > clv:
                    _cj["ilvl"] = clv
            if camp_gear_sum or camp_jwl_sum:
                gear_list = camp_gear_sum + camp_jwl_sum
        t_stage = travel_maps_by_stage[snum]
        gs_v, gd_v, gi_v = synced["gear_attrs"].get(snum, (0.0, 0.0, 0.0))
        if snum == 1:
            tmap, ts, td, ti = eval_stage_attrs(alloc_nodes, t_stage, gs_v, gd_v, gi_v)
            ws1_nodes, ws2_nodes = [], []
        elif snum <= 6:
            tmap, ts, td, ti = eval_stage_attrs(alloc_nodes, t_stage, gs_v, gd_v, gi_v, jewel_loadout=st_j_load)
            ws1_nodes, ws2_nodes = list(ws1_by_stage[snum]), list(ws2_by_stage[snum])
        else:
            tmap, ts, td, ti = eval_stage_attrs(
                alloc_nodes,
                t_stage,
                gs_v,
                gd_v,
                gi_v,
                jewel_loadout=st_j_load,
                disconnected_nodes=st_disc_list or None,
                amulet_anoint=st_j_anoint,
            )
            ws2_nodes, ws1_nodes = list(end_r["weapon_set_2_nodes"]), list(end_r["weapon_set_1_nodes"])

        verify_connected(alloc_nodes, tg)
        stage_items_check = end_items_map.get(snum) if snum >= 7 else camp_items_map.get(snum)
        ws1_tmap = dict(tmap)
        if ws1_nodes:
            shared = sorted(set(alloc_nodes) - set(ws2_nodes), key=int)
            ws1_full = sorted(set(shared) | set(ws1_nodes), key=int)
            verify_connected(ws1_full, tg)
            _, ws1_tr_list = v4.parse_v3_passive_stats(ws1_nodes, RAW_NODES)
            for tnid in ws1_tr_list:
                ws1_tmap[tnid] = t_stage.get(tnid, "str")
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
            _st_no_res = _granted_no_res_skill_levels(stage_items_check or gear_list).keys()
            _st_unset = sum(
                1
                for it in (stage_items_check or gear_list)
                if str((it.get("base") if isinstance(it, dict) else getattr(it, "base_name", "")) or "").strip().lower()
                == "unset ring"
            )
            assert_stage_legal(
                snum,
                sbar,
                clv,
                ts1,
                td1,
                ti1,
                max_st,
                eff_sp_cap,
                no_reservation_skills=_st_no_res,
                extra_skill_slots=_st_unset,
            )
            if stage_items_check:
                assert_gear_attrs_legal(
                    snum,
                    stage_items_check,
                    ws1_full,
                    ws1_tmap,
                    w_attr_red,
                    "Set I",
                    jewel_loadout=st_j_load,
                    disconnected_nodes=st_disc_list or None,
                    amulet_anoint=st_j_anoint,
                )

        _st_no_res_s2 = _granted_no_res_skill_levels(stage_items_check or gear_list).keys()
        _st_unset_s2 = sum(
            1
            for it in (stage_items_check or gear_list)
            if str((it.get("base") if isinstance(it, dict) else getattr(it, "base_name", "")) or "").strip().lower()
            == "unset ring"
        )
        sp_used, sup_pool = assert_stage_legal(
            snum,
            sbar,
            clv,
            ts,
            td,
            ti,
            max_st,
            eff_sp_cap,
            no_reservation_skills=_st_no_res_s2,
            extra_skill_slots=_st_unset_s2,
        )
        if stage_items_check:
            assert_gear_attrs_legal(
                snum,
                stage_items_check,
                alloc_nodes,
                tmap,
                w_attr_red,
                "Set II",
                jewel_loadout=st_j_load,
                disconnected_nodes=st_disc_list or None,
                amulet_anoint=st_j_anoint,
            )

        pob_stage_specs.append(
            _make_pob_stage_spec(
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
                sbar=sbar,
                attrs=(ts, td, ti),
                gear_list=gear_list,
                jewels=st_j_load or (),
                include_flasks=True,
                campaign_weapon_base=camp_w_base,
                has_blood_magic=has_bm_s,
                end_result=end_r,
            )
        )
        stage_built.append(
            {
                "snum": snum,
                "sname": sname,
                "slug": slug,
                "alloc_nodes": alloc_nodes,
                "disconnected_nodes": st_disc_list,
                "asc_nodes": asc_nodes,
                "ws1_nodes": ws1_nodes,
                "ws2_nodes": ws2_nodes,
                "travel_allocs": ws1_tmap,
                "sbar": sbar,
                "gear_list": gear_list,
                "guide_txt": _build_stage_guide_zh(
                    snum,
                    sbar,
                    end_r,
                    karui_act4_zh=karui_act4_zh,
                    campaign_choices=eff_cc_main,
                    mark_mapping_only=bool((camp_stage_d or {}).get("skill_setup", {}).get("mark_mapping_only")),
                    ready_stance_chain=bool((camp_stage_d or {}).get("skill_setup", {}).get("ready_stance_chain")),
                    sp_used=sp_used,
                    sp_cap=eff_sp_cap,
                ),
                "attrs": (ts, td, ti),
                "sp_used": sp_used,
                "sp_cap": eff_sp_cap,
                "sup_pool": sup_pool,
                "end_result": end_r,
            }
        )

    # Hard export gate: verify COMPLETE-ALLOCATION respec (shared | ws1 | ws2 | disc | asc + retained travel flips)
    # against core.mechanics.STAGE_RESPEC_LIMITS across EVERY consecutive stage transition before writing artifacts!
    for _idx_sb in range(len(stage_built) - 1):
        _sa, _sb = stage_built[_idx_sb], stage_built[_idx_sb + 1]
        _trans = M.stage_transition_name(_STAGE_LABEL_BY_NUM[_sa["snum"]], _STAGE_LABEL_BY_NUM[_sb["snum"]])
        _rep = measure_complete_stage_respec(
            _sa["alloc_nodes"],
            _sb["alloc_nodes"],
            prev_ws1=_sa["ws1_nodes"],
            next_ws1=_sb["ws1_nodes"],
            prev_disc=_sa["disconnected_nodes"],
            next_disc=_sb["disconnected_nodes"],
            prev_asc=_sa["asc_nodes"],
            next_asc=_sb["asc_nodes"],
            prev_travel=_sa["travel_allocs"],
            next_travel=_sb["travel_allocs"],
        )
        M.assert_stage_respec_legal(_trans, _rep)

    Cd, Co = C["defenses"], C["offense"]
    C_res = [int(x) for x in Cd["res"].split("/")]
    _, _all_asc_name, _ = _resolve_duelist_asc_meta(C.get("asc_nodes") or (), C)
    _all_num_ws = (
        3
        if any(3 in sk.weapon_sets for st in pob_stage_specs for sk in st.skills)
        or any("Weapon 1 Set 3" in st.items_by_slot for st in pob_stage_specs)
        else 2
    )
    _chase_wc_sups_n = list((C.get("searched_supports") or {}).get("Worldcutter") or ())
    _chase_rot_n = (
        "旋風斬疊滿 8 連擊"
        if "Combo Finisher II" in _chase_wc_sups_n
        else ("旋風斬等攻擊集滿 30 榮耀" if "Meginord's Pride" in _chase_wc_sups_n else "旋風斬銜接輸出")
    )
    pob_notes_lines = [
        f"流亡黯道 2 1.0｜萬兵之主雙手劍 v{build_ver} 十階段完整攻略（全 10 階段嚴守 9＋潛能之戒技能格上限）",
        "================================================================",
        "【武器套裝配置原則】",
        "- 套裝 I（紅色）：刷圖清怪專用，搭配清怪武器專精（精確／毀滅）與套裝 I 範圍／移速天賦。",
        "- 套裝 II（綠色）：打王爆發專用，搭配武器專精「惡意」（賦能穿刺）與套裝 II 暴擊／戰吼天賦。",
        *(
            [
                "- 套裝 III（金色）：雙持綠牙（器藝大師第 3 套武器）施放「交鋒」補狂怒球與招架（鮮血之捷／狂戰三套皆啟用）。"
            ]
            if _all_num_ws >= 3
            else []
        ),
        "- 兩套武器鎖定同一把高物傷雙手巨劍（若採用套裝 I 歐羅的貢品則裝備於套裝 I）。",
        f"- 王戰先以套裝 II 技能切到套裝 II，再用{_chase_rot_n}接戰吼與滅世天切（終局前期／中期若串終結連擊 II 須疊 8 連擊）。",
        "",
        "【章節開荒重點（第 1–6 章）】",
        f"- 第 2 章：{'卡巴拉部落聖物（+1 護符欄位、+30% 護符充能）' if eff_cc_main.clan_relic == 'kabala' else '太陽部落聖物（+1 護符欄位、+30% 護符持續）'}｜一昇選器藝大師（套裝 I 精確／套裝 II 惡意）。",
        (
            "- 第 3 章："
            + {
                "stone": "岩石之劇毒藥水（暈眩門檻 +25%）",
                "veil": "面紗之劇毒藥水（異常門檻 +30%）",
                "clarity": "澄明之劇毒藥水（魔力回復率 +25%）",
            }[eff_cc_main.venom_draught]
            + "；二昇競技場之血，轉型旋風斬清圖。"
        ),
        (
            f"- 第 4 章：{karui_act4_zh}｜"
            f"刺青（火={'+5% 火抗' if eff_cc_main.tattoo_ngamahu == 'fire_res' else '+5 力量'}／"
            f"冰={'+5% 冰抗' if eff_cc_main.tattoo_tasalio == 'cold_res' else '+5 智慧'}／"
            f"電={'+5% 電抗' if eff_cc_main.tattoo_tawhoa == 'light_res' else '+5 敏捷'}）｜"
            f"正義女神（{'藥劑回血 +30%' if eff_cc_main.goddess_of_justice == 'life_flask' else '藥劑回魔 +30%'}）。"
        ),
        "- 第 5 章：神秘藥罈（+5% 生命）｜寶石殼顱骨（+40 精魂）；三昇卡魯神器，解鎖滅世天切（章節免疊連擊，空檔直放）。",
        "- 第 6 章：補齊三抗與雙手劍物理秒傷，零洗點平順接軌終局前期（終局四昇補防禦架勢：誘敵反擊）。",
        "",
        "【終局四階段（終局前期 → 中期 → 後期 → 頂配）】",
    ]
    for _sd_n in stage_built:
        _sn_i = int(_sd_n["snum"])
        if _sn_i < 7:
            continue
        _er_n = _sd_n.get("end_result") or {}
        _nm_n = str(_sd_n["sname"])
        _an_en = str(_er_n.get("anoint_name") or "").strip()
        _an_zh = _translate_passive_node_name_zh(_an_en) if _an_en else "無"
        _cm_n = str(_er_n.get("clear_skill_mode") or "cyclone").strip().lower()
        _cm_zh = {"cyclone": "旋風斬", "eviscerate": "剔骨", "infernal_step": "煉獄步伐"}.get(_cm_n, "旋風斬")
        _sp_n = _er_n.get("spirit") or {}
        _sk_list = "、".join(_MAA_SKILL_ZH.get(sk, sk) for sk, _, _ in _sd_n["sbar"])
        _unq_list = "、".join(
            ZH_UNIQUE_MAP.get(it["name"], it["name"])
            for it in (_sd_n.get("gear_list") or ())
            if it.get("rarity") == "Unique" and not str(it.get("slot", "")).startswith("Jewel")
        )
        _has_pbm_n = BLOOD_MAGIC_NODE in set(_sd_n["alloc_nodes"]) | set(_sd_n["disconnected_nodes"])
        if "血之代價" in _unq_list:
            _bm_note = "｜血之代價（祭血術）"
        elif _has_pbm_n:
            _bm_note = "｜換下血之代價前務必先點天賦「祭血術」"
        else:
            _bm_note = ""
        _lv21_note = "｜主力寶石 21 等 20% 品質（瓦爾腐化）" if _sn_i == 10 else ""
        pob_notes_lines.append(
            f"- {_nm_n}：清怪={_cm_zh}｜塗油={_an_zh}｜精魂 {_sp_n.get('used', '?')}/{_sp_n.get('total', '?')}｜"
            f"傳奇={_unq_list or '純稀有'}{_bm_note}{_lv21_note}"
        )
        pob_notes_lines.append(f"  技能組（{len(_sd_n['sbar'])} 格）：{_sk_list}")
    pob_notes_lines.extend(
        [
            "",
            "【重要機制提醒】",
            "- 狙擊者印記請停在 12 等以控制敏捷需求。",
            "- 若鮮血之捷串連活力 II（40 精魂），總計保留 70 精魂並提供每秒 2% 最大生命回復。",
            "- 若啟用狂戰，未流失盛怒時每層盛怒每秒流失 0.1% 最大生命，請維持物理偷取與生命回復。",
            (
                f"- 終局淨抗性基準：-60% 懲罰（火/冰/電刺青加成 "
                f"{'+5%' if eff_cc_main.tattoo_ngamahu == 'fire_res' else '+0%'}/"
                f"{'+5%' if eff_cc_main.tattoo_tasalio == 'cold_res' else '+0%'}/"
                f"{'+5%' if eff_cc_main.tattoo_tawhoa == 'light_res' else '+0%'}），0 遠征祝福。"
            ),
        ]
    )
    pob_notes_zh = "\n".join(pob_notes_lines)
    pob_xml = SE.build_pob2_xml_with_weapon_sets(
        pob_stage_specs,
        class_name="Duelist",
        ascend_class_name=_all_asc_name,
        player_stats={
            "TotalDPS": Co["exp"]["steady_state_dps"],
            "CombinedDPS": Co["exp"]["steady_state_dps"],
            "FullDPS": Co["exp"]["steady_state_dps"],
            "Life": Cd["life"],
            "EnergyShield": Cd["es"],
            "Evasion": Cd["evasion"],
            "Armour": Cd["armour"],
            "TotalEHP": round(Cd.get("pob_total_ehp_est", Cd["ehp_norm"])),
            "PhysicalMaximumHitTaken": Cd["static_phys_mh"],
            "FireMaximumHitTaken": Cd["static_ele_mh"],
            "ColdMaximumHitTaken": Cd["static_ele_mh"],
            "LightningMaximumHitTaken": Cd["static_ele_mh"],
            "ChaosMaximumHitTaken": Cd["static_chaos_mh"],
            "FireResist": C_res[0],
            "ColdResist": C_res[1],
            "LightningResist": C_res[2],
            "ChaosResist": C_res[3],
        },
        notes=pob_notes_zh,
        active_stage_index=10,
        resistance_penalty=-60,
        gem_meta_map=_CORE_GEM_META,
        num_weapon_sets=_all_num_ws,
        validate=True,
    )
    # Deduplicate weapon-locked 2H sword: in PoE2 1.0, Weapon 1 & Weapon 1 Swap lock the SAME single 2H sword
    # (1 sword, 1 set of weapon runes). Point both slots at the single canonical `<Item>` ID when text is identical.
    # Also cap campaign Acts 1-6 jewel/item `Item Level` locally to `<= char_lv` (e.g. Act 6 Ruby <= 65, never 80).
    _root_w = ET.fromstring(pob_xml)
    _items_el = _root_w.find("./Items")
    if _items_el is not None:
        _id_to_txt = {it.attrib["id"]: (it.text or "").strip() for it in _items_el.findall("Item")}
        _drop_ids: set[str] = set()
        for _iset in _items_el.findall("ItemSet"):
            _w1 = next((s for s in _iset.findall("Slot") if s.attrib.get("name") == "Weapon 1"), None)
            _w2 = next((s for s in _iset.findall("Slot") if s.attrib.get("name") == "Weapon 1 Swap"), None)
            if _w1 is not None and _w2 is not None:
                _id1, _id2 = _w1.attrib["itemId"], _w2.attrib["itemId"]
                if _id1 != _id2 and _id_to_txt.get(_id1) == _id_to_txt.get(_id2):
                    _w2.attrib["itemId"] = _id1
                    _drop_ids.add(_id2)
        for _it in list(_items_el.findall("Item")):
            if _it.attrib["id"] in _drop_ids:
                _items_el.remove(_it)

        # Cap campaign (stages 1..6) item/jewel Item Level to <= stage char_lv locally (cloning if shared with higher stage)
        from sebbuild_poe2.maa_sword import campaign_opt as _CO_ilvl

        _it_by_id = {it.attrib["id"]: it for it in _items_el.findall("Item")}
        _max_id = max((int(k) for k in _it_by_id if k.isdigit()), default=0)
        _id_refs: dict[str, set[int]] = {}
        for _iset in _items_el.findall("ItemSet"):
            _sid_i = int(_iset.attrib.get("id", "0")) if str(_iset.attrib.get("id", "")).isdigit() else 0
            for _sl in _iset.findall("Slot"):
                _iid = _sl.attrib.get("itemId", "")
                if _iid:
                    _id_refs.setdefault(_iid, set()).add(_sid_i)
        _ilvl_re = re.compile(r"(Item Level:\s*)(\d+)")
        for _iset in _items_el.findall("ItemSet"):
            _sid_i = int(_iset.attrib.get("id", "0")) if str(_iset.attrib.get("id", "")).isdigit() else 0
            if not (1 <= _sid_i <= 6):
                continue
            from sebbuild_poe2.core import roll_policy as _rp_ilvl

            _clv_cap = min(
                int(_CO_ilvl.CAMPAIGN_STAGE_SPECS[_sid_i]["char_lv"]),
                int(_rp_ilvl.CAMPAIGN_ACT_MAX_AREA_LEVEL[_sid_i]),
            )
            for _sl in _iset.findall("Slot"):
                _iid = _sl.attrib.get("itemId", "")
                _it_el = _it_by_id.get(_iid)
                if _it_el is None or not _it_el.text:
                    continue
                _m_il = _ilvl_re.search(_it_el.text)
                if _m_il is None or int(_m_il.group(2)) <= _clv_cap:
                    continue
                _new_txt = _ilvl_re.sub(rf"\g<1>{_clv_cap}", _it_el.text, count=1)
                # Clone if this itemId is shared with any other stage
                if len(_id_refs.get(_iid, ())) > 1:
                    _max_id += 1
                    _new_id = str(_max_id)
                    _clone = ET.Element("Item", {"id": _new_id})
                    _clone.text = _new_txt
                    _items_el.insert(len(_it_by_id), _clone)
                    _it_by_id[_new_id] = _clone
                    _id_refs[_new_id] = {_sid_i}
                    _id_refs[_iid].discard(_sid_i)
                    _sl.attrib["itemId"] = _new_id
                else:
                    _it_el.text = _new_txt
        pob_xml = ET.tostring(_root_w, encoding="unicode")
    pob_xml = _inject_pob2_campaign_config(pob_xml, karui_lesson=eff_karui, campaign_choices=eff_cc_main)
    verify_campaign_xml_zero_ws_reassignments(pob_xml)
    # Hard PoB2 TotalEHP export gate BEFORE live poe.ninja publish or writing outputs!
    want_upload = "--no-upload" not in sys.argv
    is_prod_res = pathlib.Path(V4_RES_PATH).resolve() == pathlib.Path(_P.MAA_RESULTS_JSON).resolve()
    is_prod_out = pathlib.Path(OUT_ROOT).resolve() == pathlib.Path(_P.MAA_BUILD_ROOT).resolve()
    verified_ehp = verify_exported_pob_ehp(
        pob_xml,
        saved_all=v4_all,
        est_late=float(L["defenses"].get("pob_total_ehp_est", 0.0)),
        est_chase=float(C["defenses"].get("pob_total_ehp_est", 0.0)),
        require_live_pob=want_upload,
        is_production_results=is_prod_res,
        results_path=pathlib.Path(V4_RES_PATH),
    )
    print(
        f"  [POB2-EHP-GATE] PASS | Late WS2={verified_ehp['late']:.3f} WS1={verified_ehp.get('late_ws1_cyclone', 0.0):.3f} (>=12000) | Chase WS2={verified_ehp['chase']:.3f} WS1={verified_ehp.get('chase_ws1_cyclone', 0.0):.3f} (>15000)",
        flush=True,
    )
    # The share reads the active Chase set's cached stat. Never reserialize the
    # gameplay sections (in particular the whitespace inside quest inputs).
    header, rest = pob_xml.split("</Build>", 1)
    header, count = re.subn(
        r'(<PlayerStat stat="TotalEHP" value=")[^"]+', lambda m: m[1] + str(round(verified_ehp["chase"])), header
    )
    if count != 1:
        raise ValueError("Missing or duplicate Chase TotalEHP in PoB2 share")
    pob_xml = header + "</Build>" + rest
    # Persist exact synced campaign travel/metrics/evaluated_* tables, synced endgame travel maps,
    # and authoritative 10-stage progression_audit back into maa_sword_results.json so saved JSON == saved XML!
    # Skip writing back to the committed production JSON when OUT_ROOT is redirected (e.g. offline rebuild tests).
    if is_prod_res and is_prod_out and pathlib.Path(V4_RES_PATH).exists():
        _res_path = pathlib.Path(V4_RES_PATH)
        _disk_d = json.loads(_res_path.read_text(encoding="utf-8"))
        if isinstance(_disk_d.get("campaign_stages"), dict) and isinstance(
            _disk_d["campaign_stages"].get("acts"), dict
        ):
            for _ai in range(1, 7):
                _ak = f"act_{_ai}"
                if _ai in camp_acts_meta and _ak in _disk_d["campaign_stages"]["acts"]:
                    _src_a = camp_acts_meta[_ai]
                    _dst_a = _disk_d["campaign_stages"]["acts"][_ak]
                    for _fk in (
                        "travel_allocs",
                        "metrics",
                        "mapping_search",
                        "evaluated_weapons",
                        "evaluated_gear_profiles",
                        "evaluated_skills",
                    ):
                        if _fk in _src_a:
                            _dst_a[_fk] = _src_a[_fk]
            # Socket requirements can move attributes in the joint travel plan.
            # Keep the selected route's displayed results on the exported map.
            campaign = _disk_d["campaign_stages"]
            early_full = set(E["alloc_nodes"]) | set(E["weapon_set_1_nodes"])
            for act, nodes in camp_trees.items():
                campaign["acts"][f"act_{act}"]["outside_early_count"] = len(set(nodes) - early_full)
            campaign["act6_to_early_node_removals"] = campaign["acts"]["act_6"]["outside_early_count"]
            from sebbuild_poe2.maa_sword import campaign_opt as _CO_pc

            for path in campaign.get("path_comparison", ()):
                if not path.get("selected"):
                    # Unselected paths keep their search rows only while those links are still exportable.
                    # Their trees are not saved, so rows searched with a now-banned link cannot be re-simulated.
                    stale = any(
                        "Combo Finisher II" in str(row.get("main_boss", ""))
                        and _CO_pc._campaign_bans_combo_finisher(int(key.split("_")[1]), "Worldcutter")
                        for key, row in (path.get("per_act") or {}).items()
                    )
                    if stale:
                        path.update(
                            per_act=None,
                            mean_objective=None,
                            superseded_reason="acts_3_6_links_searched_with_combo_finisher_ii_before_zero_wait_ban",
                        )
                    continue
                for key, row in path["per_act"].items():
                    act = int(key.split("_")[1])
                    gained = set(camp_trees[act]) - set(camp_trees.get(act - 1, ()))
                    row["added_notables"] = [
                        synced["tg"].eff_nodes[n]["name"]
                        for n in sorted(gained, key=int)
                        if synced["tg"].eff_nodes[n].get("isNotable")
                    ]
                    act_row = campaign["acts"][key]
                    metrics = act_row["metrics"]
                    row["skill_id"] = metrics["skill_id"]
                    # Links and loadout can be retuned after the path search; show the settled ones.
                    row["weapon"] = act_row.get("weapon_base", row.get("weapon"))
                    row["profile"] = act_row.get("gear_profile", row.get("profile"))
                    for slot in ("main_boss", "main_clear"):
                        sk_nm, sups = act_row["skill_setup"][slot]
                        row[slot] = f"{sk_nm} ({', '.join(sups)})"
                    for field in ("boss_dps", "clear_dps", "life", "eff_ms_pct", "objective"):
                        row[field] = metrics[field]
                path["mean_objective"] = round(sum(r["objective"] for r in path["per_act"].values()) / 6, 5)
        for _tk, _end_s in (("early", E), ("mid", M_res), ("late", L), ("chase", C)):
            if isinstance(_disk_d.get(_tk), dict):
                _disk_d[_tk]["travel_allocs"] = dict(_end_s.get("travel_allocs") or {})
                _disk_d[_tk]["ws1_travel_allocs"] = dict(_end_s.get("ws1_travel_allocs") or {})
        _synced_audit: dict[str, dict] = {}
        for _idx_au in range(len(stage_built) - 1):
            _sa, _sb = stage_built[_idx_au], stage_built[_idx_au + 1]
            _trans_k = M.stage_transition_name(_STAGE_LABEL_BY_NUM[_sa["snum"]], _STAGE_LABEL_BY_NUM[_sb["snum"]])
            _rep_au = measure_complete_stage_respec(
                _sa["alloc_nodes"],
                _sb["alloc_nodes"],
                prev_ws1=_sa["ws1_nodes"],
                next_ws1=_sb["ws1_nodes"],
                prev_disc=_sa["disconnected_nodes"],
                next_disc=_sb["disconnected_nodes"],
                prev_asc=_sa["asc_nodes"],
                next_asc=_sb["asc_nodes"],
                prev_travel=_sa["travel_allocs"],
                next_travel=_sb["travel_allocs"],
            )

            def _node_buckets(sd_x: dict) -> dict[str, str]:
                w1_x = {str(n) for n in sd_x["ws1_nodes"]}
                w2_x = {str(n) for n in sd_x["ws2_nodes"]}
                bk: dict[str, str] = {}
                for n_x in (
                    {str(n) for n in sd_x["alloc_nodes"]} | w1_x | {str(n) for n in sd_x["disconnected_nodes"]}
                ) - {DUELIST_ROOT}:
                    bk[n_x] = "ws1" if n_x in w1_x else ("ws2" if n_x in w2_x else "shared")
                return bk

            _bk_a, _bk_b = _node_buckets(_sa), _node_buckets(_sb)
            _ws_mv = [
                (n_x, _bk_a[n_x], _bk_b[n_x])
                for n_x in sorted(set(_bk_a) & set(_bk_b), key=int)
                if _bk_a[n_x] != _bk_b[n_x]
            ]
            _asc_rem_l = sorted(set(_sa["asc_nodes"]) - set(_sb["asc_nodes"]), key=int)
            _changed = (
                set(_rep_au.removed_nodes) | set(_rep_au.travel_flips) | set(_asc_rem_l) | {n for n, _, _ in _ws_mv}
            )
            _lim_k = M.STAGE_RESPEC_LIMITS[_trans_k]
            if _lim_k is not None and len(_changed) > _lim_k:
                raise ValueError(f"{_trans_k} exceeds transition limit including weapon transfers")
            if _sa["snum"] == 6:
                for path in (_disk_d.get("campaign_stages") or {}).get("path_comparison", ()):
                    if path.get("selected"):
                        path.update(
                            act6_to_early_respec_actual=_rep_au.respec_points,
                            act6_to_early_combined=len(_changed),
                            act6_to_early_ws_moves=len(_ws_mv),
                        )
            _synced_audit[_trans_k] = {
                "respec_points": int(_rep_au.respec_points),
                "removed": int(_rep_au.removed_count),
                "travel_flips": int(_rep_au.travel_flip_count),
                "combined_changed_nodes_count": len(_changed),
                "asc_removed": _asc_rem_l,
                "asc_added": sorted(set(_sb["asc_nodes"]) - set(_sa["asc_nodes"]), key=int),
                "asc_respec_points": len(_asc_rem_l),
                "ws_reassignments_count": len(_ws_mv),
                "ws_reassignments": [{"node": n, "from": f_s, "to": t_s} for n, f_s, t_s in _ws_mv],
                "refund_rule_uncertainty": (
                    "Priority-1 datamines (data/poe2db_1.0/) do not document gold refund costs for reassigning "
                    "an already-allocated node between shared/ws1/ws2; reported separately from removals and travel flips."
                ),
            }
        _disk_d["progression_audit"] = _synced_audit
        _fd_j, _tmp_j = tempfile.mkstemp(prefix=".maa_results_sync.", suffix=".tmp", dir=str(_res_path.parent))
        try:
            with os.fdopen(_fd_j, "w", encoding="utf-8") as _fh_j:
                json.dump(_disk_d, _fh_j, indent=2, ensure_ascii=False)
                _fh_j.write("\n")
            os.chmod(_tmp_j, 0o644)
            os.replace(_tmp_j, _res_path)
        except Exception:
            if os.path.exists(_tmp_j):
                os.unlink(_tmp_j)
            raise
    # Build & schema-validate ALL 10 stage documents in memory BEFORE touching POB_DIR or OUT_STAGES!
    pending_pob_url = "https://poe.ninja/poe2/pob/pending"
    rendered_docs: list[tuple[str, dict]] = []
    for sd in stage_built:
        doc = _build_stage_build_doc(
            snum=sd["snum"],
            sname=sd["sname"],
            slug=sd["slug"],
            alloc_nodes=sd["alloc_nodes"],
            disc_list=list(sd["disconnected_nodes"]),
            asc_nodes=sd["asc_nodes"],
            ws1_nodes=sd["ws1_nodes"],
            ws2_nodes=sd["ws2_nodes"],
            tmap=sd["travel_allocs"],
            sbar=sd["sbar"],
            gear_list=sd["gear_list"],
            guide_txt=sd["guide_txt"],
            pob_url=pending_pob_url,
            end_result=sd.get("end_result"),
            camp_asc_stages=camp_asc_stages,
        )
        rendered_docs.append((f"{sd['slug']}.build", doc))

    # Only write PoB XML / sync poe.ninja manifest AFTER all 10 stage docs render & pass validation!
    POB_DIR.mkdir(parents=True, exist_ok=True)
    sync_res = SE.sync_pob_links_and_manifest(
        pob_xml,
        pob_dir=POB_DIR,
        stem="master_at_arms_sword_10stage",
        link_key="master_at_arms_sword_10stage",
        upload=("--no-upload" not in sys.argv),
        upload_fn=exp3.upload_poe_ninja,
    )
    rendered_stages: list[tuple[str, str]] = []
    for fname, doc in rendered_docs:
        if sync_res.pob_url:
            doc["link"] = str(sync_res.pob_url)
        else:
            doc.pop("link", None)
        exp3.validate_schema(doc, fname)
        rendered_stages.append((fname, json.dumps(doc, indent=2, ensure_ascii=False) + "\n"))

    # Atomic replace into OUT_STAGES only AFTER all simulations, schemas, and PoB2 XML pass!
    OUT_STAGES.mkdir(parents=True, exist_ok=True)
    written_names: set[str] = set()
    for fname, payload in rendered_stages:
        target = OUT_STAGES / fname
        fd, tmp_name = tempfile.mkstemp(prefix=f".{fname}.", suffix=".tmp", dir=str(OUT_STAGES))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_name, target)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        written_names.add(fname)
    for old in OUT_STAGES.glob("*.build"):
        if old.name not in written_names:
            old.unlink()
    print(f"ALL 10 MASTER AT ARMS SWORD v{build_ver} STAGES BUILT IN {OUT_STAGES}!")


if __name__ == "__main__":
    main()
