"""PoE2 1.0 Invoker Dagger — Thin 10-Stage Build Generator, PoB2 XML Exporter & Hard Legality Gate.

Wired directly to centralized ``sebbuild_poe2.core`` modules:
  * ``core.gem_meta`` — verbatim PoE2 1.0 gem metadata, req curves, and skill-bar legality.
  * ``core.item_model`` — PoE2DB item bases & rune/soul-core augments (zero ``maa_sword`` imports).
  * ``core.mechanics`` & ``core.progression`` — tier budgets (Lv75/85/95/98, 0 Expedition Boons),
    respec policy (0 Act 1-6, <=10 Act 6->Early & Early->Mid, unlimited Mid->Late & Late->Chase),
    connectivity, and travel-attribute planning.
  * ``core.stage_export`` & ``core.validators`` — jewel PoB2/build formatting, Draft 2020-12
    ``.build`` assembly, PoB2 XML export with strict lowercase ``set1``/``set2`` weapon-set flags,
    and atomic offline/online link sync.
"""

from __future__ import annotations

import json
import math
import re
import sys
import xml.etree.ElementTree as ET
from collections import deque
from collections.abc import Mapping, Sequence
from functools import lru_cache

from sebbuild_poe2.core import campaign_choices as cc_core
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.core.versions import get_build_manifest
from sebbuild_poe2.invoker import budget as inv_budget
from sebbuild_poe2.invoker import ehp_gate
from sebbuild_poe2.invoker import items as v7it
from sebbuild_poe2.invoker import items_base as dit
from sebbuild_poe2.invoker import optimizer as opt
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

# ===== CENTRALIZED PoE2DB GEM METADATA (core.gem_meta) =====
_ALL_GEM_META = gm.load_all_gem_meta()
GEM_META: dict[str, dict] = {name: meta.to_legacy_dict() for name, meta in _ALL_GEM_META.items()}
LINEAGE_SUPPORTS: set[str] = {name for name, meta in _ALL_GEM_META.items() if meta.is_lineage}
GEM_REQ_LV = gm.GEM_REQ_LV
GEM_SINGLE_ATTR = gm.GEM_SINGLE_ATTR
GEM_DUAL_ATTR = gm.GEM_DUAL_ATTR

_INVOKER_ACTIVE_SKILLS = (
    "Dagger Stab",
    "Shadow Assault",
    "Blade of Night",
    "Whirling Blades",
    "Blade Vortex",
    "Ethereal Knives",
    "Shadow Extraction",
    "Shroud",
    "Whispers of the Damned",
    "Eclipse",
    "Unbound Avatar",
    "Meditate",
    "Elemental Expression",
    "Herald of Ice",
    "Herald of Thunder",
    "Herald of Ash",
    "Herald of Blood",
    "Wind Dancer",
    "Ghost Dance",
    "Grim Bargain",
    "Cloak of Darkness",
    "Elemental Conflux",
    "Attrition",
    "Blink",
    "Blasphemy",
    "Cast on Elemental Ailment",
    "Cast on Critical",
    "Comet",
    "Batwing Brume",
    "Lightning Bolt",
    "Elemental Weakness",
    "Despair",
    "Freezing Mark",
    "Sniper's Mark",
    "Jagged Edge",
    "Withering Presence",
)
GEM_ATTR_PROFILE: dict[str, tuple[int, str, str, str]] = {
    name: gm.get_gem_meta(name, meta=_ALL_GEM_META).attr_profile for name in _INVOKER_ACTIVE_SKILLS
}
_ASC_GRANTED_SKILLS: frozenset[str] = frozenset(
    {
        "Unbound Avatar",
        "Meditate",
        "Elemental Expression",
        "Into the Breach",
        "Herald of Chayula",
        "Archon of Chayula",
        "Void Illusion",
        "Hollow Focus",
        "Hollow Resonance",
        "Batwing Brume",
        "Lightning Bolt",
        "Blessing of Lunaris",
    }
)
# Ascendancy-granted tree skills (`Tree:*`) are forced to quality=0 in PoE2 1.0 (`Keywords.txt:1921`, PoB2 `CalcSetup.lua:2032-2039`,
# `validators.py:661`), including `Archon of Chayula` (`Tree:54313`).
_ASC_ZERO_Q_SKILLS: frozenset[str] = frozenset(
    {
        "Unbound Avatar",
        "Meditate",
        "Elemental Expression",
        "Into the Breach",
        "Archon of Chayula",
        "Herald of Chayula",
        "Void Illusion",
        "Hollow Focus",
        "Hollow Resonance",
        "Batwing Brume",
        "Lightning Bolt",
        "Blessing of Lunaris",
    }
)
# Skills intentionally emitted without mandatory support links in the Monk endgame skill bar.
_ALLOW_EMPTY_SUPPORT_SKILLS: frozenset[str] = frozenset(
    {
        "Grim Bargain",
        "Attrition",
        "Into the Breach",
        "Herald of Chayula",
        "Archon of Chayula",
        "Void Illusion",
        "Hollow Focus",
        "Hollow Resonance",
        "Jagged Edge",
        "Withering Presence",
        "Elemental Conflux",
        "Cloak of Darkness",
        "Despair",
        "Elemental Weakness",
        "Freezing Mark",
        "Sniper's Mark",
        "Blink",
        "Blasphemy",
        "Cast on Elemental Ailment",
        "Cast on Critical",
        "Batwing Brume",
        "Lightning Bolt",
        "Blessing of Lunaris",
    }
)

_DAGGER_PLURAL_LABELS: dict[str, str] = {
    "Hexed Blade": "Hexed Blades (17.5% base crit)",
    "Honed Dagger": "Honed Daggers (1.90 APS)",
    "Spectral Kris": "Spectral Krises (+14 Max Darkness)",
    "Ornate Knife": "Ornate Knives (Lucky Ambush)",
    "Crescent Dagger": "Crescent Daggers",
    "Midnight Dirk": "Midnight Dirks",
    "Plate Piercer": "Plate Piercers",
    "Ritual Dagger": "Ritual Daggers",
    "Storm Dagger": "Storm Daggers",
}
_DAGGER_SINGULAR_TRAITS: dict[str, str] = {
    "Hexed Blade": "17.5% base crit",
    "Honed Dagger": "1.90 APS",
    "Spectral Kris": "+14 Max Darkness",
    "Ornate Knife": "Lucky Ambush",
}


def _resolve_weapon_bases(res_stage: Mapping[str, object] | None, *, default: str = "Honed Dagger") -> tuple[str, str]:
    """Return ``(main_hand_base, off_hand_base)`` for an Invoker stage record."""
    mh = str((res_stage or {}).get("weapon_base") or default)
    oh_raw = (res_stage or {}).get("oh_weapon_base")
    oh = str(oh_raw) if oh_raw else mh
    return mh, oh


def _format_weapon_pair(mh: str, oh: str, *, with_traits: bool = False, dual_prefix: bool = False) -> str:
    """Format symmetric or mixed-base dual-wield daggers for player-facing text."""
    if mh == oh:
        base = _DAGGER_PLURAL_LABELS.get(mh, f"{mh}s") if with_traits else f"{mh}s"
        return f"Dual {base}" if dual_prefix else base
    if with_traits:
        mh_t = _DAGGER_SINGULAR_TRAITS.get(mh)
        oh_t = _DAGGER_SINGULAR_TRAITS.get(oh)
        mh_lbl = f"{mh} (MH, {mh_t})" if mh_t else f"{mh} (MH)"
        oh_lbl = f"{oh} (OH, {oh_t})" if oh_t else f"{oh} (OH)"
        return f"{mh_lbl} + {oh_lbl}"
    return f"{mh} (MH) + {oh} (OH)"


def max_legal_gem_lv(
    gname: str, char_lv: int, tot_s: int, tot_d: int, tot_i: int, cap_override: int | None = None
) -> int:
    return gm.max_legal_gem_lv(
        gname,
        char_lv,
        tot_s,
        tot_d,
        tot_i,
        cap_override=cap_override if cap_override is not None else 20,
        meta=_ALL_GEM_META,
    )


# ===== MONK INVOKER ASCENDANCY PROGRESSION (PoE2 1.0) =====
# Start: 9994 (Master of the Elements)
# 1st Asc (Act 2): 25434 -> 23587 (I am the Blizzard...)
# 2nd Asc (Act 3): 44357 -> 63713 (Sunder my Enemies...)
# 3rd Asc (Act 6): 17268 -> 7621 (I am the Thunder...)
# 4th Asc (Early): + 23415 -> 8143 (Lead me through Grace...)
# Mid/Late/Chase: swap Thunder -> Unbound Avatar (29133 -> 64031, +50% more Ele in 1.0)
# Optional Elemental Expression branch: 57181 -> 52448 (...and Scatter Them to the Winds)
# Optional Protect branch: 16100 -> 65173 (...and Protect me from Harm, 25% less EV in 1.0)
ASC_STAGES: dict[int, list[str]] = {
    0: [],
    2: ["9994", "25434", "23587"],
    4: ["9994", "25434", "23587", "44357", "63713"],
    6: ["9994", "25434", "23587", "44357", "63713", "17268", "7621"],
    7: ["9994", "25434", "23587", "44357", "63713", "17268", "7621", "23415", "8143"],
    8: ["9994", "25434", "23587", "44357", "63713", "29133", "64031", "23415", "8143"],
    10: ["9994", "25434", "23587", "29133", "64031", "23415", "8143", "27686", "12876"],
}


def verify_connected(nodes: Sequence[str]) -> None:
    if not prog.verify_connected(nodes, v10.START_ID, v10.ADJ, strict=False):
        vis = prog.connected_component(nodes, v10.START_ID, v10.ADJ)
        missing = set(nodes) - vis
        raise AssertionError(f"Disconnected tree! missing {missing}")


def path_within_allowed(cur: set[str], target: str, allowed: set[str]) -> list[str]:
    p = prog.path_within_allowed(cur, target, allowed, v10.ADJ, include_src=False)
    if p is None:
        raise AssertionError(f"Cannot reach {target} within allowed tree!")
    return p


def resolve_pack_campaign_choices(
    v8_all_or_rec: Mapping[str, object] | None = None,
    *,
    karui_lesson: str = "kaom",
) -> mech.CampaignChoices:
    """Resolve the single character-wide 7-choice PoE2 1.0 campaign reward selection."""
    return cc_core.resolve_pack_campaign_choices(
        v8_all_or_rec,
        karui_lesson=karui_lesson,
        defaults=cc_core.INVOKER_DEFAULT_CAMPAIGN_CHOICES,
    )


format_campaign_choices_pob2_inputs = cc_core.format_campaign_choices_pob2_inputs


def format_campaign_quest_guide_line(stage: int, cc: mech.CampaignChoices) -> str | None:
    """Format verbatim Act 2–4 quest bonus text for `.build` top-left guides (zero hardcoded rewards)."""
    return cc_core.format_campaign_quest_guide_line(stage, cc, locale="en")


def calc_stage_attrs(
    nodes: Sequence[str],
    travel_map: dict[str, str],
    gear_attrs: tuple[int, int, int],
    *,
    asc_nodes: Sequence[str] = (),
    custom_jewels: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Sequence[str] | None = None,
    amulet_anoint: str | int | None = "Celestial Concoction",
    campaign_choices: mech.CampaignChoices | Mapping[str, str] | None = None,
    stage_num: int = 7,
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
            campaign_choices=campaign_choices,
            stage_num=stage_num,
        )
    gs, gd, gi = gear_attrs
    tat_s = tat_d = tat_i = 0
    if stage_num >= 4 and campaign_choices is not None:
        cc = v7sim.normalize_campaign_choices(campaign_choices)
        if cc.tattoo_ngamahu == "str":
            tat_s = 5
        if cc.tattoo_tawhoa == "dex":
            tat_d = 5
        if cc.tattoo_tasalio == "int":
            tat_i = 5
    ts = v10.BASE_STR + tat_s + gs + sum(int(v10.NODE_STATS[n].get("str", 0)) for n in nodes)
    td = v10.BASE_DEX + tat_d + gd + sum(int(v10.NODE_STATS[n].get("dex", 0)) for n in nodes)
    ti = v10.BASE_INT + tat_i + gi + sum(int(v10.NODE_STATS[n].get("int", 0)) for n in nodes)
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
    """PoE2 +5/support global capacity pool across all simultaneously equipped active skills."""
    _ = stage
    return gm.calc_global_support_reqs(sbar, meta=_ALL_GEM_META)


WIND_DANCER_LEVEL_CAP: int = v7sim.WIND_DANCER_LEVEL_CAP
WIND_DANCER_REQ_DEX: int = GEM_SINGLE_ATTR[WIND_DANCER_LEVEL_CAP]


def skill_level_cap(
    stage: int,
    sk_name: str,
    *,
    for_attr_req: bool = False,
    utility_gem_lv_cap: int | None = None,
    shroud_gem_lv_cap: int | None = None,
    blink_level: int | None = None,
) -> int:
    """Single canonical skill level cap shared by attr-req calculation, legality validation, XML export, and stage prose."""
    if stage <= 6 and sk_name == "Shroud":
        return 1
    if stage <= 6 and sk_name == "Despair":
        return {3: 9, 4: 11, 5: 12, 6: 13}.get(stage, 13)
    if sk_name == "Shroud" and shroud_gem_lv_cap is not None:
        slv = max(1, min(20, int(shroud_gem_lv_cap)))
        if utility_gem_lv_cap is not None:
            slv = min(slv, int(utility_gem_lv_cap))
        return slv
    if sk_name == "Wind Dancer":
        return WIND_DANCER_LEVEL_CAP
    if sk_name == "Blink" and blink_level is not None and int(blink_level) >= 8:
        blv = max(8, min(20, int(blink_level)))
        if utility_gem_lv_cap is not None:
            blv = min(blv, int(utility_gem_lv_cap))
        return blv
    if for_attr_req and sk_name in ("Herald of Thunder", "Herald of Ash", "Herald of Blood"):
        # Pure-Dex / pure-Str / dual Str-Dex Heralds scale dynamically to max legal attr level; min legal is Lv4.
        return 4
    if for_attr_req and sk_name in ("Blink", "Blasphemy"):
        return 8
    if for_attr_req and sk_name in ("Cast on Elemental Ailment", "Cast on Critical"):
        return 14
    if for_attr_req and sk_name == "Comet":
        return 11
    if for_attr_req and sk_name == "Despair":
        return 9
    if for_attr_req and sk_name == "Elemental Weakness":
        return 7
    if for_attr_req and sk_name == "Withering Presence":
        return 4
    if for_attr_req and sk_name == "Mana Remnants":
        return 4
    if stage == 10 and sk_name in (
        "Shadow Assault",
        "Blade of Night",
        "Grim Bargain",
        "Eclipse",
        "Whispers of the Damned",
    ):
        # Lv21 corrupted gem keeps Lv20 attribute requirements (`GEM_DUAL_ATTR[21] == 86`)
        return 20 if for_attr_req else 21
    base_cap = 20
    if utility_gem_lv_cap is not None and sk_name != "Shadow Assault" and sk_name not in _ASC_GRANTED_SKILLS:
        cap_v = int(utility_gem_lv_cap)
        g_meta = _ALL_GEM_META.get(sk_name)
        if g_meta is not None:
            cap_v = max(int(g_meta.min_level), cap_v)
        return min(base_cap, cap_v)
    return base_cap


def compute_stage_gem_attr_reqs(
    stage: int,
    sbar: Sequence[tuple[str, Sequence[str], str]],
    char_lv: int,
    *,
    utility_gem_lv_cap: int | None = None,
    shroud_gem_lv_cap: int | None = None,
) -> tuple[int, int, int]:
    """Compute exact Str/Dex/Int requirements for all active + support gems in ``sbar`` directly from ``core.gem_meta``."""
    sup_s, sup_d, sup_i = calc_global_support_reqs(sbar, stage)
    req_s, req_d, req_i = sup_s, sup_d, sup_i
    for sk_name, _sups, _ in sbar:
        names_to_check = [sk_name]
        if sk_name == "Blasphemy":
            names_to_check.extend(sn for sn in _sups if sn in gm.BLASPHEMY_SOCKETABLE_CURSES)
        elif sk_name in gm.TRIGGER_SPELL_META_HOSTS:
            names_to_check.extend(
                sn for sn in _sups if sn in _ALL_GEM_META and gm.is_triggerable_spell_gem(_ALL_GEM_META[sn])
            )
        for cur_name in names_to_check:
            if cur_name in _ASC_GRANTED_SKILLS or cur_name == "Dagger Stab":
                continue
            prof = GEM_ATTR_PROFILE.get(cur_name)
            if prof is None:
                prof = gm.get_gem_meta(cur_name, meta=_ALL_GEM_META).attr_profile
            _min_lv, s_curve, d_curve, i_curve = prof
            if s_curve == "none" and d_curve == "none" and i_curve == "none":
                continue
            cap = skill_level_cap(
                stage,
                cur_name,
                for_attr_req=True,
                utility_gem_lv_cap=utility_gem_lv_cap,
                shroud_gem_lv_cap=shroud_gem_lv_cap,
            )
            glv = max_legal_gem_lv(cur_name, char_lv, 999, 999, 999, cap_override=cap)
            if glv <= 0:
                continue
            if s_curve == "single":
                req_s = max(req_s, GEM_SINGLE_ATTR[glv])
            elif s_curve == "dual":
                req_s = max(req_s, GEM_DUAL_ATTR[glv])
            if d_curve == "single":
                req_d = max(req_d, GEM_SINGLE_ATTR[glv])
            elif d_curve == "dual":
                req_d = max(req_d, GEM_DUAL_ATTR[glv])
            if i_curve == "single":
                req_i = max(req_i, GEM_SINGLE_ATTR[glv])
            elif i_curve == "dual":
                req_i = max(req_i, GEM_DUAL_ATTR[glv])
    return req_s, req_d, req_i


def compute_campaign_stage_reqs_and_gear(
    campaign_stage_meta: dict | None = None,
) -> tuple[dict[int, tuple[int, int, int]], dict[int, tuple[int, int, int]]]:
    """Derive Act 1–6 `(req_str, req_dex, req_int)` and campaign gear `(str, dex, int)` dynamically from real gear + gems."""
    camp_reqs: dict[int, tuple[int, int, int]] = {}
    camp_gear_attrs: dict[int, tuple[int, int, int]] = {}
    cmeta = campaign_stage_meta or {}
    for s in range(1, 7):
        s_meta = cmeta.get(str(s)) or cmeta.get(s) or {}
        # Snapshot the skill bar and gear inputs. The search mutates the same
        # stage dictionaries in place and also stores large combat reports there.
        inputs = {k: s_meta[k] for k in _CAMPAIGN_TRAVEL_FIELDS if k in s_meta}
        camp_reqs[s], camp_gear_attrs[s] = _campaign_travel_inputs(s, json.dumps(inputs))
    return camp_reqs, camp_gear_attrs


_CAMPAIGN_TRAVEL_FIELDS = (
    "dagger_base",
    "weapon_style",
    "amulet_base",
    "accessory_profile",
    "asc_nodes",
    "spirit",
    "sa_supports",
    "bon_supports",
    "clear_skill_mode",
    "herald_mode",
    "use_wind_dancer",
    "use_ghost_dance",
    "clarity_tier",
    "has_whispers",
    "has_eclipse",
    "use_shroud_second_wind2",
    "use_ethereal_knives",
    "use_blade_vortex",
    "use_shadow_extraction",
    "use_grim_bargain",
    "use_elemental_conflux",
    "use_cloak_of_darkness",
    "use_jagged_edge",
    "boss_debuff_skill",
)


@lru_cache(maxsize=4096)
def _campaign_travel_inputs(s: int, snapshot: str) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    s_meta = json.loads(snapshot)
    char_lv = int(STAGE_META[s][2])
    gem_s, gem_d, gem_i = compute_stage_gem_attr_reqs(s, stage_skill_bar(s, campaign_meta=s_meta), char_lv)
    if s_meta and s_meta.get("dagger_base"):
        c_items, _ = dit.build_campaign_dagger_loadout(
            s,
            dagger_base=s_meta.get("dagger_base"),
            weapon_style=str(s_meta.get("weapon_style") or "ele"),
            amulet_base=s_meta.get("amulet_base"),
            accessory_profile=str(s_meta.get("accessory_profile") or "attr_life"),
        )
        use_grace = "8143" in (s_meta.get("asc_nodes") or ())
        g_raw = dit.aggregate_campaign_loadout(c_items, lead_me_through_grace=use_grace)
        sp_av = (
            int(v7sim.CAMPAIGN_STAGE_CONFIG[s]["quest_spirit"])
            + int(g_raw["equipment_spirit"])
            + int(g_raw["grace_body_spirit"])
        )
        cb = v7sim.resolve_campaign_skill_bar_config(
            s,
            sa_supports=s_meta.get("sa_supports"),
            bon_supports=s_meta.get("bon_supports"),
            clear_skill_mode=str(s_meta.get("clear_skill_mode") or "blade_of_night"),  # type: ignore[arg-type]
            herald_mode=str(s_meta.get("herald_mode") or "ice"),  # type: ignore[arg-type]
            use_wind_dancer=s_meta.get("use_wind_dancer"),
            use_ghost_dance=bool(s_meta.get("use_ghost_dance", False)),
            clarity_tier=int(s_meta.get("clarity_tier", 0)),
            use_whispers=s_meta.get("has_whispers"),
            use_eclipse=s_meta.get("has_eclipse"),
            use_shroud_second_wind2=s_meta.get("use_shroud_second_wind2"),
            use_ethereal_knives=bool(s_meta.get("use_ethereal_knives", False)),
            use_blade_vortex=bool(s_meta.get("use_blade_vortex", False)),
            use_shadow_extraction=bool(s_meta.get("use_shadow_extraction", False)),
            use_grim_bargain=bool(s_meta.get("use_grim_bargain", False)),
            use_elemental_conflux=bool(s_meta.get("use_elemental_conflux", False)),
            use_cloak_of_darkness=bool(s_meta.get("use_cloak_of_darkness", False)),
            use_jagged_edge=bool(s_meta.get("use_jagged_edge", False)),
            boss_debuff_skill=str(s_meta.get("boss_debuff_skill") or "none"),  # type: ignore[arg-type]
            asc_nodes=s_meta.get("asc_nodes") or (),
            spirit_avail=max(sp_av, 200),
        )
        if cb is not None:
            gem_s = max(gem_s, int(cb["gem_req_s"]))
            gem_d = max(gem_d, int(cb["gem_req_d"]))
            gem_i = max(gem_i, int(cb["gem_req_i"]))
        req_s = max(gem_s, int(g_raw["req_str"]))
        req_d = max(gem_d, int(g_raw["req_dex"]))
        req_i = max(gem_i, int(g_raw["req_int"]))
        for sr in g_raw["slot_attr_reqs"]:
            if int(sr["req_str"]) > 0:
                req_s = max(req_s, int(sr["req_str"]) + int(sr["give_str"]))
            if int(sr["req_dex"]) > 0:
                req_d = max(req_d, int(sr["req_dex"]) + int(sr["give_dex"]))
            if int(sr["req_int"]) > 0:
                req_i = max(req_i, int(sr["req_int"]) + int(sr["give_int"]))
        g = g_raw["global"]
        reqs = (req_s, req_d, req_i)
        gear = (round(g.get("str", 0.0)), round(g.get("dex", 0.0)), round(g.get("int", 0.0)))
    else:
        _, dag_s, dag_d, dag_i = CAMPAIGN_DAGGER_REQS[s]
        reqs = (max(gem_s, dag_s), max(gem_d, dag_d), max(gem_i, dag_i))
        gear = STAGE_META[s][6]
    return reqs, gear


def _plan_campaign_travel(
    stages_nodes: dict[int, list[str]],
    stage_reqs: dict[int, tuple[int, int, int]],
    stage_gear_attrs: dict[int, tuple[int, int, int]],
    *,
    campaign_choices: mech.CampaignChoices | Mapping[str, str] | None = None,
) -> dict[str, str]:
    """0-flip monotonic campaign travel plan across Acts 1-6 via ``core.progression``."""
    eff_gear = dict(stage_gear_attrs)
    if campaign_choices is not None:
        cc = v7sim.normalize_campaign_choices(campaign_choices)
        tat_s = 5 if cc.tattoo_ngamahu == "str" else 0
        tat_d = 5 if cc.tattoo_tawhoa == "dex" else 0
        tat_i = 5 if cc.tattoo_tasalio == "int" else 0
        if tat_s or tat_d or tat_i:
            for s_i in (4, 5, 6):
                gs, gd, gi = eff_gear[s_i]
                eff_gear[s_i] = (gs + tat_s, gd + tat_d, gi + tat_i)
    inputs = tuple((tuple(stages_nodes[s]), stage_reqs[s], eff_gear[s]) for s in range(1, 7))
    # Callers may change their map while polishing a candidate.
    return dict(_campaign_travel_plan(inputs))


@lru_cache(maxsize=4096)
def _campaign_travel_plan(
    inputs: tuple[tuple[tuple[str, ...], tuple[int, int, int], tuple[int, int, int]], ...],
) -> tuple[tuple[str, str], ...]:
    stages_nodes, stage_reqs, stage_gear_attrs = (dict(enumerate(column, 1)) for column in zip(*inputs, strict=True))
    stage_names = [f"Act {s}" for s in range(1, 7)]
    res = prog.plan_stage_travel_attributes(
        {f"Act {s}": stages_nodes[s] for s in range(1, 7)},
        {f"Act {s}": stage_reqs[s] for s in range(1, 7)},
        travel_node_ids=v10.ATTR_NODES,
        base_attrs=(v10.BASE_STR, v10.BASE_DEX, v10.BASE_INT),
        stage_fixed_attrs={
            f"Act {s}": (
                stage_gear_attrs[s][0] + sum(int(v10.NODE_STATS[n].get("str", 0)) for n in stages_nodes[s]),
                stage_gear_attrs[s][1] + sum(int(v10.NODE_STATS[n].get("dex", 0)) for n in stages_nodes[s]),
                stage_gear_attrs[s][2] + sum(int(v10.NODE_STATS[n].get("int", 0)) for n in stages_nodes[s]),
            )
            for s in range(1, 7)
        },
        default_attr="int",
        attr_safety_buffer=(5, 10, 10),
        surplus_attr_weights=(0.8, 1.2, 1.5),
        tree_graph=v10.TREE_GRAPH,
        strict=False,
    )
    if res.errors:
        raise AssertionError(f"Campaign travel planning failed: {res.errors}")
    return tuple(
        sorted(((k, str(v)) for k, v in res.travel_by_stage[stage_names[-1]].items()), key=lambda kv: int(kv[0]))
    )


@lru_cache(maxsize=512)
def _early_hit_pct(snapshot: str, travel: tuple[tuple[str, str], ...]) -> float | None:
    """Replay each Early loadout and proposed travel assignment only once."""
    result = opt._eval_endgame_record_on_tmap(json.loads(snapshot), "early", dict(travel), detailed=True)
    return float(result["offense"]["hit_pct"]) if result is not None else None


def _plan_endgame_travel_maps(
    camp6_map: dict[str, str],
    stages_nodes: dict[int, list[str]],
    stage_meta: dict[int, tuple],
    opt_by_stage: dict[int, dict],
    items_by_stage: dict[int, list],
    custom_jewels_by_stage: dict[int, list[je.Jewel]],
    disc_nodes_by_stage: dict[int, list[str]],
    *,
    anoint_by_stage: dict[int, str | None] | None = None,
    camp6_asc_nodes: Sequence[str] | None = None,
    campaign_choices: mech.CampaignChoices | Mapping[str, str] | None = None,
    check_pool_floor: bool = True,
) -> dict[int, dict[str, str]]:
    """Plan endgame travel maps (Stages 7-10) respecting zero self-equip gaps and respec caps."""
    endgame_reqs: dict[int, tuple[int, int, int]] = {}
    endgame_needs: dict[int, tuple[int, int, int]] = {}
    asc_by_stage: dict[int, list[str]] = {}
    an_map = anoint_by_stage or {s: opt_by_stage[s].get("amulet_anoint", "Celestial Concoction") for s in (7, 8, 9, 10)}

    for s_idx in (7, 8, 9, 10):
        sbar_e = stage_skill_bar(s_idx, res_stage=opt_by_stage[s_idx])
        src_items = [it for it in items_by_stage[s_idx] if not it.slot.startswith("Jewel")]

        def _item_reqs(it_obj) -> tuple[int, int, int]:
            bdef = im.BASES.get(it_obj.base_name)
            if bdef is not None:
                return bdef.req_str, bdef.req_dex, bdef.req_int
            ebdef = dit.EXTRA_DAGGER_BASES.get(it_obj.base_name)
            if ebdef is not None:
                return int(ebdef.get("req_str", 0)), int(ebdef["req_dex"]), int(ebdef["req_int"])
            return 0, 0, 0

        item_s = max(
            (rs + int(it.computed_global.get("str", 0)) for it in src_items if (rs := _item_reqs(it)[0]) > 0),
            default=0,
        )
        item_d = max(
            (rd + int(it.computed_global.get("dex", 0)) for it in src_items if (rd := _item_reqs(it)[1]) > 0),
            default=0,
        )
        item_i = max(
            (ri + int(it.computed_global.get("int", 0)) for it in src_items if (ri := _item_reqs(it)[2]) > 0),
            default=0,
        )
        gem_s, gem_d, gem_i = compute_stage_gem_attr_reqs(
            s_idx,
            sbar_e,
            int(stage_meta[s_idx][2]),
            utility_gem_lv_cap=(opt_by_stage.get(s_idx) or {}).get("utility_gem_lv_cap"),
            shroud_gem_lv_cap=(opt_by_stage.get(s_idx) or {}).get("shroud_gem_lv_cap"),
        )
        req_s, req_d, req_i = (
            max(gem_s, item_s),
            max(gem_d, item_d),
            max(gem_i, item_i),
        )
        endgame_reqs[s_idx] = (req_s, req_d, req_i)
        asc_by_stage[s_idx] = sorted(_resolve_stage_asc_set(s_idx, opt_by_stage[s_idx]), key=int)

        non_attr_s = [n for n in stages_nodes[s_idx] if n not in v10.ATTR_NODES]
        bs0, bd0, bi0 = calc_stage_attrs(
            non_attr_s,
            {},
            stage_meta[s_idx][6],
            asc_nodes=asc_by_stage[s_idx],
            custom_jewels=custom_jewels_by_stage.get(s_idx),
            disconnected_nodes=disc_nodes_by_stage.get(s_idx),
            amulet_anoint=an_map.get(s_idx, "Celestial Concoction"),
            campaign_choices=campaign_choices,
            stage_num=s_idx,
        )
        endgame_needs[s_idx] = (
            max(0, math.ceil((req_s - bs0) / 5.0)),
            max(0, math.ceil((req_d - bd0) / 5.0)),
            max(0, math.ceil((req_i - bi0) / 5.0)),
        )

    def _fill_and_balance(
        s_idx: int,
        prev_map: dict[str, str],
        target_floors: tuple[int, int, int],
        *,
        hard_floors: tuple[int, int, int] | None = None,
        max_flips: int | None = None,
        keep_floors: tuple[int, int, int] | None = None,
        allow_optional_flips: bool = True,
    ) -> dict[str, str]:
        s_attr = sorted([n for n in stages_nodes[s_idx] if n in v10.ATTR_NODES], key=int)
        t_s, t_d, t_i = target_floors
        h_s, h_d, h_i = hard_floors if hard_floors is not None else target_floors
        k_s, k_d, k_i = keep_floors if keep_floors is not None else (h_s, h_d, h_i)
        assert h_s + h_d + h_i <= len(s_attr), (
            f"Stage {s_idx} travel nodes {len(s_attr)} < required sum ({h_s}+{h_d}+{h_i})"
        )
        tm = {n: prev_map[n] for n in s_attr if n in prev_map}
        new_nodes = [n for n in s_attr if n not in prev_map]
        cnt = {k: sum(1 for v in tm.values() if v == k) for k in ("str", "dex", "int")}
        # Spending new points on Mid's Int target before meeting Early's
        # Strength floor can waste refunds on already correct Act 6 points.
        floors = (("dex", h_d), ("int", h_i), ("str", h_s), ("dex", t_d), ("int", t_i), ("str", t_s))
        for n in new_nodes:
            ch = next((k for k, floor in floors if cnt[k] < floor), "int")
            tm[n] = ch
            cnt[ch] += 1

        def _flips_used() -> int:
            return sum(1 for n in s_attr if n in prev_map and tm[n] != prev_map[n])

        # Flip retained nodes as needed to satisfy hard_floors
        fl = {"str": h_s, "dex": h_d, "int": h_i}
        for def_k in ("str", "dex", "int"):
            while cnt[def_k] < fl[def_k]:
                sur_k = next(k for k in ("str", "dex", "int") if k != def_k and cnt[k] > fl[k])
                flip_n = next(n for n in reversed(s_attr) if tm[n] == sur_k)
                tm[flip_n] = def_k
                cnt[sur_k] -= 1
                cnt[def_k] += 1

        # Re-check exact post-Time-Lost & %attr pool (handles Time-Lost travel deltas & %int scaling)
        req_s, req_d, req_i = endgame_reqs[s_idx]
        for _ in range(len(s_attr) + 1):
            ts, td, ti = calc_stage_attrs(
                stages_nodes[s_idx],
                tm,
                stage_meta[s_idx][6],
                asc_nodes=asc_by_stage[s_idx],
                custom_jewels=custom_jewels_by_stage.get(s_idx),
                disconnected_nodes=disc_nodes_by_stage.get(s_idx),
                amulet_anoint=an_map.get(s_idx, "Celestial Concoction"),
                campaign_choices=campaign_choices,
                stage_num=s_idx,
            )
            shorts = {"str": req_s - ts, "dex": req_d - td, "int": req_i - ti}
            need_k = max(("str", "dex", "int"), key=lambda k: shorts[k])
            if shorts[need_k] <= 0:
                break
            surpluses = {"str": ts - req_s, "dex": td - req_d, "int": ti - req_i}
            sur_k = max((k for k in ("str", "dex", "int") if k != need_k and cnt[k] > 0), key=lambda k: surpluses[k])
            flip_n = next(n for n in reversed(s_attr) if tm[n] == sur_k)
            tm[flip_n] = need_k
            cnt[sur_k] -= 1
            cnt[need_k] += 1

        # Convert surplus str/dex travel nodes into int (for Mana/ES) within transition respec budget
        # (skipped on low-respec Act 6->Early and Early->Mid transitions to preserve 0 unnecessary travel flips!)
        if allow_optional_flips:
            kfl = {"str": 0, "dex": 0, "int": 0} if max_flips is None else {"str": k_s, "dex": k_d, "int": k_i}
            for sur_k in ("str", "dex"):
                while cnt[sur_k] > kfl[sur_k]:
                    if max_flips is not None and _flips_used() >= max_flips:
                        break
                    cand_n = next((n for n in reversed(s_attr) if tm[n] == sur_k), None)
                    if cand_n is None:
                        break
                    tm_try = dict(tm)
                    tm_try[cand_n] = "int"
                    ts2, td2, ti2 = calc_stage_attrs(
                        stages_nodes[s_idx],
                        tm_try,
                        stage_meta[s_idx][6],
                        asc_nodes=asc_by_stage[s_idx],
                        custom_jewels=custom_jewels_by_stage.get(s_idx),
                        disconnected_nodes=disc_nodes_by_stage.get(s_idx),
                        amulet_anoint=an_map.get(s_idx, "Celestial Concoction"),
                        campaign_choices=campaign_choices,
                        stage_num=s_idx,
                    )
                    if ts2 < req_s or td2 < req_d or ti2 < req_i:
                        break
                    tm[cand_n] = "int"
                    cnt[sur_k] -= 1
                    cnt["int"] += 1
        return tm

    def _all_n(s_i: int) -> set[str]:
        return set(stages_nodes[s_i]) | set(disc_nodes_by_stage.get(s_i, ()))

    # Stage 7 (Act 6 -> Early, <=10 respec): look ahead to Stage 8 so Stage 8 needs minimal flips
    s7_look = (
        max(endgame_needs[7][0], endgame_needs[8][0]),
        max(endgame_needs[7][1], endgame_needs[8][1]),
        max(endgame_needs[7][2], endgame_needs[8][2]),
    )
    rem_6_7 = len(_all_n(6) - _all_n(7))
    asc_6_set = {str(x) for x in (camp6_asc_nodes or ())}
    asc_rem_6_7 = len(asc_6_set - set(asc_by_stage[7])) if asc_6_set else 0
    rem_7_8 = len(_all_n(7) - _all_n(8))
    asc_rem_7_8 = len(set(asc_by_stage[7]) - set(asc_by_stage[8]))
    tm7 = _fill_and_balance(
        7,
        camp6_map,
        s7_look,
        hard_floors=endgame_needs[7],
        max_flips=max(0, 10 - rem_6_7 - asc_rem_6_7),
        keep_floors=s7_look,
        allow_optional_flips=False,
    )
    tm8 = _fill_and_balance(
        8,
        tm7,
        endgame_needs[8],
        hard_floors=endgame_needs[8],
        max_flips=max(0, 10 - rem_7_8 - asc_rem_7_8),
        allow_optional_flips=False,
    )
    # Stages 9 & 10 (Mid -> Late, Late -> Chase): unlimited respec, optimize strictly on each stage's own nodes
    tm9 = _fill_and_balance(9, tm8, endgame_needs[9], hard_floors=endgame_needs[9], max_flips=None)
    tm10 = _fill_and_balance(10, tm9, endgame_needs[10], hard_floors=endgame_needs[10], max_flips=None)

    # If Early (stage 7) has <100% boss hit chance, flip 1 surplus int->dex travel node when it stays within
    # both 6->Early and Early->Mid 10-point respec caps and preserves Early's Int requirement.
    r7_chk = opt_by_stage[7]
    if float(r7_chk.get("precision_tier", 0)) >= 1:
        snapshot = json.dumps(r7_chk)
        hit_pct = _early_hit_pct(snapshot, tuple(tm7.items()))
        if hit_pct is not None and hit_pct < 100.0:
            s7_attr = sorted(set(stages_nodes[7]) & v10.ATTR_NODES, key=int)
            shared_67 = (set(stages_nodes[6]) & set(stages_nodes[7])) & v10.ATTR_NODES
            shared_78 = (set(stages_nodes[7]) & set(stages_nodes[8])) & v10.ATTR_NODES
            max_f67 = max(0, 10 - rem_6_7 - asc_rem_6_7)
            max_f78 = max(0, 10 - rem_7_8 - asc_rem_7_8)
            # Undo a provisional Dex refund before consuming a fresh point.
            for cand_n in sorted(
                s7_attr, key=lambda n: (camp6_map.get(n) != "dex", n in shared_67, tm8.get(n) != "dex", int(n))
            ):
                if tm7.get(cand_n) != "int":
                    continue
                tm7_try = dict(tm7)
                tm7_try[cand_n] = "dex"
                if sum(1 for n in shared_67 if camp6_map.get(n) != tm7_try.get(n)) > max_f67:
                    continue
                if sum(1 for n in shared_78 if tm7_try.get(n) != tm8.get(n)) > max_f78:
                    continue
                if _early_hit_pct(snapshot, tuple(tm7_try.items())) == 100.0:
                    tm7 = tm7_try
                    # Mirror the int->dex flip into Mid (`tm8`) when Mid still meets its Int requirement so
                    # Early -> Mid keeps 0 travel flips!
                    if cand_n in tm8 and tm8[cand_n] != "dex":
                        tm8_try = dict(tm8)
                        tm8_try[cand_n] = "dex"
                        ts8, td8, ti8 = calc_stage_attrs(
                            stages_nodes[8],
                            tm8_try,
                            stage_meta[8][6],
                            asc_nodes=asc_by_stage[8],
                            custom_jewels=custom_jewels_by_stage.get(8),
                            disconnected_nodes=disc_nodes_by_stage.get(8),
                            amulet_anoint=an_map.get(8, "Celestial Concoction"),
                            campaign_choices=campaign_choices,
                            stage_num=8,
                        )
                        r8_s, r8_d, r8_i = endgame_reqs[8]
                        if ts8 >= r8_s and td8 >= r8_d and ti8 >= r8_i:
                            tm8 = tm8_try
                    break

    out_maps: dict[int, dict[str, str]] = {7: tm7, 8: tm8, 9: tm9, 10: tm10}

    # Ensure every non-CI endgame stage clears its hard defense pool floor (`DEFENSE_POOL_FLOOR[tier]`)
    # by converting surplus `int`/`dex` travel nodes to `str` (+5 STR = +10 Life) when needed, while
    # respecting attribute requirements and Act 6->Early / Early->Mid 10-point respec budgets.
    _cc_obj = v7sim.normalize_campaign_choices(campaign_choices) if campaign_choices is not None else None

    def _stage_pool_ok(
        s_idx_p: int,
        tier_p: str,
        r_p: dict,
        vk_p: str,
        kw_p: dict,
        sup_p: str,
        cand_tm: dict[str, str],
    ) -> bool:
        ev_p = v7sim.eval_v7_build(
            stages_nodes[s_idx_p],
            vk_p,
            tier_p,
            sup_p,
            detailed=False,
            _skip_uptimes=True,
            skip_diagnostics=True,
            travel_map=cand_tm,
            enforce_pool_floor=False,
            jewel_loadout=custom_jewels_by_stage.get(s_idx_p) or None,
            disconnected_nodes=disc_nodes_by_stage.get(s_idx_p) or None,
            amulet_anoint=an_map.get(s_idx_p, "Celestial Concoction"),
            karui_lesson=_cc_obj.karui_lesson if _cc_obj is not None else str(r_p.get("karui_lesson") or "kaom"),
            campaign_choices=_cc_obj,
            ee_support_profile=str(r_p.get("ee_support_profile") or "ee_nova_5link"),
            ee_quality=0,
            asc_overrides=r_p.get("asc_overrides"),
            use_solar_amulet=kw_p["use_solar_amulet"],
            weapon_base=kw_p["weapon_base"],
            oh_weapon_base=kw_p.get("oh_weapon_base"),
            ring_polcirkeln=bool(kw_p.get("ring_polcirkeln", False)),
            extra_spirit_buff=kw_p["extra_spirit_buff"],
            gear_suffix_profile=kw_p["gear_suffix_profile"],
            sa_supports_override=kw_p["sa_supports_override"],
            utility_supports=kw_p["utility_supports"],
            herald_mode=kw_p["herald_mode"],
            use_wind_dancer=kw_p["use_wind_dancer"],
            use_ghost_dance=kw_p["use_ghost_dance"],
            clarity_tier=kw_p["clarity_tier"],
            precision_tier=kw_p["precision_tier"],
            use_her_decl=kw_p["use_her_decl"],
            use_cloak=kw_p["use_cloak"],
            weapon_style=kw_p["weapon_style"],
            amulet_mode=kw_p["amulet_mode"],
            rune_profile=kw_p["rune_profile"],
            mageblood_preset=kw_p["mageblood_preset"],
            special_variant=kw_p["special_variant"],
            special_variant_removed_affix_index=kw_p["special_variant_removed_affix_index"],
            use_lavianga=kw_p["use_lavianga"],
            utility_gem_lv_cap=kw_p["utility_gem_lv_cap"],
            shroud_gem_lv_cap=kw_p.get("shroud_gem_lv_cap"),
            clear_skill_mode=kw_p["clear_skill_mode"],
            bon_supports_override=kw_p["bon_supports_override"],
            bon_quality=kw_p["bon_quality"],
            wb_supports_override=kw_p.get("wb_supports_override"),
            hoc_supports_override=kw_p.get("hoc_supports_override"),
            ascendancy=kw_p.get("ascendancy"),
            asc_nodes_override=kw_p.get("asc_nodes_override"),
            belt_cowards_legacy=bool(kw_p.get("belt_cowards_legacy", False)),
            fists_preset=kw_p.get("fists_preset"),
            use_jagged_edge=bool(kw_p.get("use_jagged_edge", False)),
            use_rune_of_renown=kw_p.get("use_rune_of_renown"),
            use_despair=bool(kw_p.get("use_despair", False)),
            use_blink=bool(kw_p.get("use_blink", False)),
            blink_level=kw_p.get("blink_level"),
            blink_quality=int(kw_p.get("blink_quality", 20)),
            blink_support_mode=str(kw_p.get("blink_support_mode") or "none"),  # type: ignore[arg-type]
            use_blasphemy_curse=bool(kw_p.get("use_blasphemy_curse", False)),
            blasphemy_curse=kw_p.get("blasphemy_curse"),
            blasphemy_quality=int(kw_p.get("blasphemy_quality", 20)),
            body_mode_override=kw_p.get("body_mode_override"),
            helm_mode_override=kw_p.get("helm_mode_override"),
            boots_mode=str(kw_p.get("boots_mode") or "rare"),
            belt_mode=str(kw_p.get("belt_mode") or "default"),
            ring_original_sin=bool(kw_p.get("ring_original_sin", False)),
            ring_blackflame=bool(kw_p.get("ring_blackflame", False)),
            use_belmunds_bane=bool(kw_p.get("use_belmunds_bane", False)),
            meta_trigger_mode=str(kw_p.get("meta_trigger_mode") or "none"),  # type: ignore[arg-type]
            meta_comet_supports=kw_p.get("meta_comet_supports"),
            use_volatile_shades=bool(kw_p.get("use_volatile_shades", False)),
            use_frozen_spite=bool(kw_p.get("use_frozen_spite", False)),
            lucid_flame=str(kw_p.get("lucid_flame") or "purple"),  # type: ignore[arg-type]
            threads_of_chaos=str(kw_p.get("threads_of_chaos") or "none"),  # type: ignore[arg-type]
            archon_quality=0,
            itb_supports=kw_p.get("itb_supports"),
            archon_supports=kw_p.get("archon_supports"),
            use_withering_presence=bool(kw_p.get("use_withering_presence", False)),
            withering_presence_prolonged=bool(kw_p.get("withering_presence_prolonged", False)),
            use_mana_remnants=bool(kw_p.get("use_mana_remnants", False)),
            mana_remnants_supports=kw_p.get("mana_remnants_supports"),
            boss_skill_mode=str(kw_p.get("boss_skill_mode") or "shadow_assault"),
            use_wb_glory_battery=bool(kw_p.get("use_wb_glory_battery", False)),
            use_blade_vortex=bool(kw_p.get("use_blade_vortex", False)),
            use_hoc_decay_support=bool(kw_p.get("use_hoc_decay_support", True)),
            use_hoc_wrath=bool(kw_p.get("use_hoc_wrath", True)),
            use_ethereal_knives=bool(kw_p.get("use_ethereal_knives", False)),
            use_shadow_extraction=bool(kw_p.get("use_shadow_extraction", False)),
            use_hollow_form=bool(kw_p.get("use_hollow_form", False)),
        )
        return ev_p is not None and v7sim.meets_defense_pool_floor(ev_p, tier_p)

    for s_idx, tier_name in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
        if not check_pool_floor:
            break
        r_s = opt_by_stage[s_idx]
        vk_s = str(r_s.get("variant") or ("v8_ele_early" if tier_name == "early" else "v8_ele_honed"))
        vcfg_s = v7sim.V7_VARIANTS.get(vk_s, v7sim.V7_VARIANTS["v8_ele_honed"])
        kw_s = _extract_endgame_stage_kwargs(r_s, tier_name, vcfg_s)
        if kw_s.get("is_ci"):
            continue
        sup_s = str(r_s.get("supports") or "")
        sup_eff = (
            sup_s
            if sup_s in v7sim.V7_SUPPORT_PROFILES
            else (
                "v8_eff2_cc2_ea2_rapid2_ib2" if tier_name in ("early", "mid") else "v8_late_eff2_cc2_vorana_ea2_rapid2"
            )
        )
        if not _stage_pool_ok(s_idx, tier_name, r_s, vk_s, kw_s, sup_eff, out_maps[s_idx]):
            req_s_i, req_d_i, req_i_i = endgame_reqs[s_idx]
            prev_ref = camp6_map if s_idx == 7 else out_maps[s_idx - 1]
            s_attr_i = sorted(set(stages_nodes[s_idx]) & v10.ATTR_NODES, key=int)
            # Prefer flipping nodes not in `prev_ref` first (zero respec flips!), then `dex` before `int`.
            cand_order = sorted(
                (n for n in s_attr_i if out_maps[s_idx].get(n) != "str"),
                key=lambda n: (n in prev_ref, out_maps[s_idx].get(n) != "dex", int(n)),
            )
            max_flips_i = (
                max(0, 10 - rem_6_7 - asc_rem_6_7)
                if s_idx == 7
                else (max(0, 10 - rem_7_8 - asc_rem_7_8) if s_idx == 8 else None)
            )
            shared_prev = set(s_attr_i) & set(prev_ref.keys())
            for cand_n in cand_order:
                tm_try = dict(out_maps[s_idx])
                tm_try[cand_n] = "str"
                if max_flips_i is not None:
                    flips_now = sum(1 for n in shared_prev if prev_ref.get(n) != tm_try.get(n))
                    if flips_now > max_flips_i:
                        continue
                ts_c, td_c, ti_c = calc_stage_attrs(
                    stages_nodes[s_idx],
                    tm_try,
                    stage_meta[s_idx][6],
                    asc_nodes=asc_by_stage[s_idx],
                    custom_jewels=custom_jewels_by_stage.get(s_idx),
                    disconnected_nodes=disc_nodes_by_stage.get(s_idx),
                    amulet_anoint=an_map.get(s_idx, "Celestial Concoction"),
                    campaign_choices=campaign_choices,
                    stage_num=s_idx,
                )
                if ts_c < req_s_i or td_c < req_d_i or ti_c < req_i_i:
                    continue
                out_maps[s_idx] = tm_try
                if _stage_pool_ok(s_idx, tier_name, r_s, vk_s, kw_s, sup_eff, out_maps[s_idx]):
                    break

    for s_idx in (7, 8, 9, 10):
        ts, td, ti = calc_stage_attrs(
            stages_nodes[s_idx],
            out_maps[s_idx],
            stage_meta[s_idx][6],
            asc_nodes=asc_by_stage[s_idx],
            custom_jewels=custom_jewels_by_stage.get(s_idx),
            disconnected_nodes=disc_nodes_by_stage.get(s_idx),
            amulet_anoint=an_map.get(s_idx, "Celestial Concoction"),
            campaign_choices=campaign_choices,
            stage_num=s_idx,
        )
        req_s, req_d, req_i = endgame_reqs[s_idx]
        assert ts >= req_s and td >= req_d and ti >= req_i, (
            f"Stage {s_idx} attr check failed: got {ts}/{td}/{ti} < req {req_s}/{req_d}/{req_i}"
        )
    return out_maps


_ASC_DISPLAY_LABELS: tuple[tuple[str, str], ...] = (
    ("23587", "I am the Blizzard (+15% Extra Cold)"),
    ("7621", "I am the Thunder (+15% Extra Lightning)"),
    ("64031", "Unbound Avatar (+50% more Ele)"),
    ("63713", "Sunder my Enemies"),
    ("52448", "...and Scatter Them to the Winds (Elemental Expression)"),
    ("8143", "Lead me through Grace"),
    ("65173", "...and Protect me from Harm (25% less EV, combined Armour+EV PDR)"),
    ("12876", "Faith is a Choice (Meditate)"),
    ("63236", "The Soul Springs Eternal"),
    # Acolyte of Chayula (Monk3)
    ("50098", "Waking Dream"),
    ("52395", "Lucid Dreaming"),
    ("3781", "Threads of Chaos"),
    ("34817", "Herald of the Dreamer"),
    ("59759", "Chayula's Gift"),
    ("34567", "Archon of Chayula"),
    ("25781", "Sap of Nightmares"),
    ("31116", "Grasp of the Void"),
    # Martial Artist (Monk1)
    ("39595", "Way of the Stonefist"),
    ("39552", "Runic Meridians"),
    ("19370", "Hollow Focus Technique"),
    ("17356", "Hollow Resonance Technique"),
    ("51546", "Way of the Mountain"),
    ("41751", "Martial Adept"),
    ("61586", "Martial Master"),
)


def _resolve_stage_asc_set(stage: int, res_stage: dict | None = None) -> set[str]:
    """Return the active Invoker ascendancy node IDs for ``stage`` from ``res_stage`` (never stale defaults)."""
    if res_stage:
        if res_stage.get("asc_nodes"):
            return {str(n) for n in res_stage["asc_nodes"]}
        vcfg = v7sim.V7_VARIANTS.get(str(res_stage.get("variant") or ""))
        if vcfg:
            is_ch = stage == 10
            use_med = bool(vcfg.get("use_meditate", False) or (vcfg.get("use_meditate_chase", False) and is_ch))
            use_sun = False if (vcfg.get("use_meditate_chase", False) and is_ch) else bool(vcfg.get("use_sunder", True))
            return set(
                v7sim._asc_nodes_for_flags(
                    use_blizzard=bool(vcfg.get("use_blizzard", True)),
                    use_thunder=bool(vcfg.get("use_thunder", False)),
                    use_unbound=bool(vcfg.get("use_unbound", False)),
                    use_sunder=use_sun,
                    use_ee=bool(vcfg.get("use_ee", False)),
                    use_grace=bool(vcfg.get("use_grace", True)),
                    use_protect=bool(vcfg.get("use_protect", False)),
                    use_meditate=use_med,
                )
            )
    asc_key = STAGE_META[stage][3]
    return {str(n) for n in ASC_STAGES[asc_key]}


def _describe_selected_ascendancy(asc_set: set[str]) -> list[str]:
    """Return human-readable labels for ONLY the allocated Invoker ascendancy notables."""
    return [lbl for nid, lbl in _ASC_DISPLAY_LABELS if nid in asc_set]


_RENOWN_GLORY_TXT = " (+15 Glory w/ Rune of Renown)"


def stage_skill_bar(
    stage: int,
    res_stage: dict | None = None,
    *,
    campaign_meta: dict | None = None,
) -> list[tuple[str, list[str], str]]:
    """Level-legal, Tier-legal, Spirit-legal, Attribute-legal skill bars across ALL 10 stages (PoE2 1.0)."""
    if stage <= 6 and campaign_meta and campaign_meta.get("dagger_base"):
        sp_av = int(
            ((campaign_meta.get("spirit") or {}).get("avail")) or v7sim.CAMPAIGN_STAGE_CONFIG[stage]["quest_spirit"]
        )
        _cm_attrs = campaign_meta.get("attrs") or {}
        _cb_attrs = (
            (int(_cm_attrs["str"]), int(_cm_attrs["dex"]), int(_cm_attrs["int"]))
            if all(k in _cm_attrs for k in ("str", "dex", "int"))
            else None
        )
        cb = v7sim.resolve_campaign_skill_bar_config(
            stage,
            sa_supports=campaign_meta.get("sa_supports"),
            bon_supports=campaign_meta.get("bon_supports"),
            clear_skill_mode=str(campaign_meta.get("clear_skill_mode") or "blade_of_night"),  # type: ignore[arg-type]
            herald_mode=str(campaign_meta.get("herald_mode") or "ice"),  # type: ignore[arg-type]
            use_wind_dancer=campaign_meta.get("use_wind_dancer"),
            use_ghost_dance=bool(campaign_meta.get("use_ghost_dance", False)),
            clarity_tier=int(campaign_meta.get("clarity_tier", 0)),
            use_whispers=campaign_meta.get("has_whispers"),
            use_eclipse=campaign_meta.get("has_eclipse"),
            use_shroud_second_wind2=campaign_meta.get("use_shroud_second_wind2"),
            use_ethereal_knives=bool(campaign_meta.get("use_ethereal_knives", False)),
            use_blade_vortex=bool(campaign_meta.get("use_blade_vortex", False)),
            use_shadow_extraction=bool(campaign_meta.get("use_shadow_extraction", False)),
            use_grim_bargain=bool(campaign_meta.get("use_grim_bargain", False)),
            use_elemental_conflux=bool(campaign_meta.get("use_elemental_conflux", False)),
            use_cloak_of_darkness=bool(campaign_meta.get("use_cloak_of_darkness", False)),
            use_jagged_edge=bool(campaign_meta.get("use_jagged_edge", False)),
            boss_debuff_skill=str(campaign_meta.get("boss_debuff_skill") or "none"),  # type: ignore[arg-type]
            asc_nodes=campaign_meta.get("asc_nodes") or (),
            spirit_avail=max(sp_av, 200),
            attrs=_cb_attrs,
        )
        if cb is not None:
            return [(sk_name, list(sk_sups), note) for sk_name, sk_sups, _lv, note in cb["skill_entries"]]
        raise ValueError(f"Invalid campaign skill bar for Act {stage}")
    cm_sa_sups = list(campaign_meta["sa_supports"]) if (campaign_meta and campaign_meta.get("sa_supports")) else None
    if stage == 1:
        sa1 = cm_sa_sups or ["Cold Attunement", "Efficiency I"]
        return [
            (
                "Dagger Stab",
                ["Rapid Attacks I", "Cold Attunement"],
                "<orange>{0-MANA FILLER (Lv1+):} Dual-wield basic attack — hold on stragglers and bosses to save Mana and reset Shroud.",
            ),
            (
                "Shroud",
                ["Conceal", "Efficiency I"],
                "<rgb(110, 195, 255)>{KEEP AT LV1 FOR MANA (~10 Mana w/ Efficiency I):} Same Stealth, Blind & kill-reset as Lv5 at half the cost! Save for big packs, rares & bosses.",
            ),
            (
                "Ethereal Knives",
                ["Projectile Acceleration", "Chain I"],
                "<orange>{RANGED CLEAR & SPECTRAL IMPALE (Lv1+):} Cast OUTSIDE Stealth to fire hitting/chaining knives (+40% Proj Speed + 1 Chain). From Stealth on bosses, knives inflict Spectral Impales for Blade of Night / Dagger Stab to extract!",
            ),
            (
                "Blade of Night",
                ["Cold Attunement", "Efficiency I"],
                "<green>{AREA CLEAR (Lv6+):} Efficiency I (-30% Cost) + Flow Like Water makes clearing smooth; freeze packs to trigger Herald of Ice shatters.",
            ),
            (
                "Shadow Assault",
                sa1,
                f"<orange>{{BOSS SKILL (Lv14+):}} Use Shadow Assault for single targets ({' + '.join(sa1)}; use Phys+Cold Daggers in Act 1).",
            ),
            (
                "Herald of Ice",
                ["Magnified Area I", "Cold Attunement"],
                "<green>{30 SPIRIT (Lv10+):} Cold shatter bursts triggered when your attacks freeze and kill enemies (Herald hits themselves never freeze). Add 2nd support after allocating Act 1's +5 Int travel node.",
            ),
        ]
    if stage == 2:
        sa2 = cm_sa_sups or ["Cold Attunement", "Efficiency I", "Elemental Armament II"]
        return [
            (
                "Shadow Assault",
                sa2,
                f"<orange>{{MAIN SKILL:}} {' + '.join(sa2)} (use Phys+Cold Daggers in Act 2). Optional clear swap: Magnified Area I.",
            ),
            (
                "Shroud",
                ["Conceal", "Efficiency I"],
                "<rgb(110, 195, 255)>{TRAVEL & CLEAR OPENER (Keep Lv1):} Dashes forward, enters Stealth (+10 Darkness) & spawns a Shade — resets CD on kill when out of uses outside Stealth.",
            ),
            (
                "Whispers of the Damned",
                ["Efficiency I", "Tireless"],
                "<orange>{BOSS BUFF:} Cast while in Stealth (does not break Stealth) right before Shadow Assault; Tireless gives 25% chance to keep an extra Empowered Chaos strike.",
            ),
            (
                "Herald of Ice",
                ["Magnified Area I", "Elemental Armament II"],
                "<green>{30 SPIRIT:} Widened Cold shatter bursts — flat Cold on Daggers/Gloves lets your Shade Dashes freeze packs cleanly.",
            ),
        ]
    if stage == 3:
        sa3 = cm_sa_sups or ["Ice Bite II", "Efficiency I", "Elemental Armament II"]
        return [
            (
                "Shadow Assault",
                sa3,
                f"<orange>{{MAIN SKILL (3 Supports):}} {' + '.join(sa3)} — pairs with multi-element Act 3 Daggers.",
            ),
            (
                "Shroud",
                ["Conceal", "Efficiency I", "Cooldown Recovery I"],
                "<rgb(110, 195, 255)>{TRAVEL & CLEAR OPENER (6.9s CD):} Dash into packs, +10 Darkness + Shade; resets cooldown on kill when out of uses outside Stealth.",
            ),
            (
                "Whispers of the Damned",
                ["Cooldown Recovery I", "Efficiency I"],
                "<orange>{BOSS BUFF:} Cast inside Stealth before Shadow Assault for Extra Chaos damage.",
            ),
            (
                "Herald of Ice",
                ["Magnified Area II", "Elemental Armament II"],
                "<green>{30 SPIRIT (60 total):} +45% Area ice shatter bursts on frozen pack kills.",
            ),
            (
                "Wind Dancer",
                ["Pin"],
                "<green>{30 SPIRIT (60 total):} Up to 30% more Evasion at 3 stages; Gale Force pins attackers.",
            ),
        ]
    if stage == 4:
        sa4 = cm_sa_sups or ["Ice Bite II", "Efficiency II", "Close Combat I", "Elemental Armament II"]
        return [
            (
                "Shadow Assault",
                sa4,
                f"<orange>{{MAIN SKILL (4 Supports):}} {' + '.join(sa4)}. (Optional clear swap: Magnified Area II.)",
            ),
            (
                "Shroud",
                ["Conceal", "Efficiency II", "Rapid Attacks II", "Cooldown Recovery II"],
                "<rgb(110, 195, 255)>{TRAVEL & CLEAR OPENER (Keep Lv1, 6.4s CD, ~11 Mana/cast):} Faster Stealth/Ambush uptime on bosses; resets 0->1 on kill outside Stealth!",
            ),
            (
                "Whispers of the Damned",
                ["Cooldown Recovery II", "Efficiency II"],
                "<orange>{BOSS BUFF (4.3s cooldown):} Cast inside Stealth before Ambush bursts for Extra Chaos damage.",
            ),
            (
                "Herald of Ice",
                ["Magnified Area II", "Elemental Armament II", "Cold Attunement"],
                "<green>{30 SPIRIT (60 total, 3 Supports):} Screen-wide ice shatter bursts triggered by Elemental Shade freezes.",
            ),
            (
                "Wind Dancer",
                ["Pin"],
                "<green>{30 SPIRIT (60 total):} Up to 30% more Evasion at 3 stages; Gale Force pins attackers.",
            ),
        ]
    if stage == 5:
        sa5 = cm_sa_sups or ["Efficiency II", "Close Combat II", "Ice Bite II", "Elemental Armament II"]
        return [
            (
                "Shadow Assault",
                sa5,
                f"<orange>{{MAIN SKILL (4 Supports):}} {' + '.join(sa5)} (full Fire/Cold/Light Shade scaling; optional mapping swap: Magnified Area II).",
            ),
            (
                "Eclipse",
                ["Efficiency II", "Glorious Carnage"],
                "<orange>{BOSS BURST (Lv52+):} Activate at 100 Glory — every Shadow Assault counts as a full-Darkness Ambush and all Shades echo every dash.",
            ),
            (
                "Shroud",
                ["Conceal", "Efficiency II", "Rapid Attacks II", "Cooldown Recovery II"],
                "<rgb(110, 195, 255)>{TRAVEL, STEALTH & GLORY (Keep Lv1, 6.4s CD, ~11 Mana/cast):} Faster Darkness/Glory uptime on bosses; resets 0->1 on kill outside Stealth!",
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
                "<green>{30 SPIRIT (90/100 total, 3 Supports):} +45% Area ice shatter bursts on frozen kills.",
            ),
        ]
    if stage == 6:
        sa6 = cm_sa_sups or ["Efficiency II", "Close Combat II", "Ice Bite II", "Elemental Armament II"]
        return [
            (
                "Shadow Assault",
                sa6,
                f"<orange>{{MAIN SKILL (4 Supports):}} {' + '.join(sa6)} with Act 6 Elemental Daggers.",
            ),
            (
                "Eclipse",
                ["Efficiency II", "Glorious Carnage"],
                "<orange>{BOSS BURST:} Recharged by Grim Bargain + Shroud on bosses and Glorious Carnage while clearing.",
            ),
            (
                "Shroud",
                ["Conceal", "Efficiency II", "Rapid Attacks II", "Cooldown Recovery II"],
                "<rgb(110, 195, 255)>{TRAVEL, STEALTH & SHADES (Keep Lv1, 6.4s CD):} Faster Stealth/Glory uptime on bosses; resets 0->1 on kill outside Stealth.",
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
                "<green>{30 SPIRIT (90/100 total, 3 Supports):} +45% Area ice shatter bursts on frozen kills.",
            ),
        ]

    # Endgame Stages 7-10: wired 1-to-1 to `v7sim.resolve_endgame_skill_bar_config`!
    res_off = (res_stage or {}).get("offense") or {}
    res_spirit = (res_stage or {}).get("spirit") or {}
    ecl_dur_v = float(res_off.get("ecl_dur_s", 5.4))
    vaaled_tag = ", Lv21 / 20% Quality" if stage == 10 else ""
    char_lv_stage = int(STAGE_META[stage][2])
    tier_name = {7: "early", 8: "mid", 9: "late", 10: "chase"}[stage]
    default_sup_key = {
        7: "v8_eff2_cc2_ea2_rapid2_ib2",
        8: "v8_eff2_cc2_ea2_rapid2_ib2",
        9: "v8_late_eff2_cc2_vorana_ea2_rapid2",
        10: "v8_chase_eff2_cc2_vorana_ea2_rig2",
    }[stage]
    sup_key = (res_stage or {}).get("supports") or default_sup_key
    if res_stage and res_stage.get("supports_list"):
        sa_sups = list(res_stage["supports_list"])
    elif sup_key in v7sim.V7_SUPPORT_PROFILES:
        sa_sups = list(v7sim.V7_SUPPORT_PROFILES[sup_key]["supports"])
    else:
        sa_sups = list(v7sim.V7_SUPPORT_PROFILES[default_sup_key]["supports"])

    res_asc = _resolve_stage_asc_set(stage, res_stage) if stage >= 7 else set()
    inev_on = bool(res_off.get("inev_crit", stage >= 8))
    anoint_stage_lbl = str((res_stage or {}).get("amulet_anoint") or "Celestial Concoction")

    clarity_tier_v = res_spirit.get("clarity_tier")
    if clarity_tier_v is None:
        clarity_tier_v = (res_stage or {}).get("clarity_tier")
    if clarity_tier_v is None:
        clarity_tier_v = 2 if (bool(res_spirit.get("clarity2", True)) if res_spirit else True) else 0
    clarity_tier_v = int(clarity_tier_v)
    precision_tier_v = int(res_spirit.get("precision_tier", (res_stage or {}).get("precision_tier", 0)))
    herald_mode_v = str(res_spirit.get("herald_mode") or (res_stage or {}).get("herald_mode") or "ice").lower()
    use_wd_v = bool(res_spirit.get("use_wind_dancer", (res_stage or {}).get("use_wind_dancer", True)))
    use_gd_v = bool(res_spirit.get("use_ghost_dance", (res_stage or {}).get("use_ghost_dance", True)))
    her_decl_on = bool(res_spirit.get("her_decl", stage >= 9)) if res_spirit else (stage >= 9)
    cloak_on = bool(res_spirit.get("cloak", False)) if res_spirit else False
    extra_buff_v = str((res_stage or {}).get("extra_spirit_buff") or "none")
    if extra_buff_v == "none":
        if bool(res_spirit.get("elemental_conflux")):
            extra_buff_v = "elemental_conflux"
        elif bool(res_spirit.get("attrition")):
            extra_buff_v = "attrition"
    has_dialla_grim = (stage == 10) and not any("Dialla" in s for s in sa_sups)
    res_vcfg = v7sim.V7_VARIANTS.get(str((res_stage or {}).get("variant") or ""), {})
    has_unbound = "64031" in res_asc
    ee_enabled = bool(
        res_off.get("ee_enabled")
        or (res_stage or {}).get("use_ee")
        or ("52448" in res_asc)
        or bool(res_vcfg.get("use_ee", False))
        or res_off.get("ee_supports")
        or (res_stage or {}).get("ee_supports")
    )
    ee_sups = list(
        res_off.get("ee_supports")
        or (res_stage or {}).get("ee_supports")
        or v7sim.EE_SUPPORT_PROFILES["ee_default_5link"]["supports"]
    )
    bon_mode_v = (
        str(
            (res_stage or {}).get("clear_skill_mode")
            or (res_stage or {}).get("clearing", {}).get("clear_skill_mode")
            or "shadow_assault"
        )
        .strip()
        .lower()
    )
    bon_sups_v = (res_stage or {}).get("bon_supports") or (
        (res_stage or {}).get("clearing", {}).get("clear_supports")
        if str((res_stage or {}).get("clearing", {}).get("clear_skill_mode") or "").strip().lower() == "blade_of_night"
        else None
    )
    _chayula_skills_bar: list[str] = []
    if "50098" in res_asc:
        _chayula_skills_bar.append("Into the Breach")
    if "34817" in res_asc:
        _chayula_skills_bar.append("Herald of Chayula")
    if "34567" in res_asc:
        _chayula_skills_bar.append("Archon of Chayula")
    if "31116" in res_asc:
        _chayula_skills_bar.append("Void Illusion")
    _martial_skills_bar: list[str] = []
    if "19370" in res_asc:
        _martial_skills_bar.append("Hollow Focus")
    if "17356" in res_asc:
        _martial_skills_bar.append("Hollow Resonance")
    bar_cfg = v7sim.resolve_endgame_skill_bar_config(
        tier_name,
        sa_sups,
        use_unbound=has_unbound,
        use_ee=ee_enabled,
        ee_supports=ee_sups,
        herald_mode=herald_mode_v,
        use_wind_dancer=use_wd_v,
        use_ghost_dance=use_gd_v,
        clarity_tier=clarity_tier_v,
        precision_tier=precision_tier_v,
        her_decl_active=her_decl_on,
        uses_cloak_tier=cloak_on,
        has_dialla_grim=has_dialla_grim,
        extra_spirit_buff=extra_buff_v,
        utility_supports=(res_stage or {}).get("utility_supports"),
        clear_skill_mode=bon_mode_v,
        bon_supports=bon_sups_v if bon_mode_v == "blade_of_night" else None,
        wb_supports=(res_stage or {}).get("wb_supports_override") or (res_stage or {}).get("wb_supports") or None,
        hoc_supports=(res_stage or {}).get("hoc_supports_override") or (res_stage or {}).get("hoc_supports") or None,
        use_jagged_edge=bool((res_stage or {}).get("use_jagged_edge", False)),
        use_despair=bool((res_stage or {}).get("use_despair", False)),
        use_blink=bool((res_stage or {}).get("use_blink", False)),
        blink_support_mode=str((res_stage or {}).get("blink_support_mode") or "none"),
        use_blasphemy_curse=bool((res_stage or {}).get("use_blasphemy_curse", False)),
        blasphemy_curse=(res_stage or {}).get("blasphemy_curse"),
        blasphemy_quality=int((res_stage or {}).get("blasphemy_quality", 20)),
        use_soul_springs=bool("63236" in res_asc or (res_stage or {}).get("use_soul_springs", False)),
        meta_trigger_mode=str((res_stage or {}).get("meta_trigger_mode") or "none"),
        meta_comet_supports=(res_stage or {}).get("meta_comet_supports"),
        use_volatile_shades=bool((res_stage or {}).get("use_volatile_shades", False)),
        use_frozen_spite=bool((res_stage or {}).get("use_frozen_spite", False)),
        use_belmunds_bane=bool((res_stage or {}).get("use_belmunds_bane", False)),
        amulet_mode=(res_stage or {}).get("amulet_mode"),
        chayula_skills=_chayula_skills_bar,
        martial_skills=_martial_skills_bar,
        coming_calamity=str((res_stage or {}).get("body_mode_override") or (res_stage or {}).get("body_mode") or "")
        .strip()
        .lower()
        == "coming_calamity",
        boss_skill_mode=str((res_stage or {}).get("boss_skill_mode") or "shadow_assault"),
        use_wb_glory_battery=bool((res_stage or {}).get("use_wb_glory_battery", False)),
        use_blade_vortex=bool((res_stage or {}).get("use_blade_vortex", False)),
        use_ethereal_knives=bool((res_stage or {}).get("use_ethereal_knives", False)),
        use_shadow_extraction=bool((res_stage or {}).get("use_shadow_extraction", False)),
        player_low_life=bool((res_stage or {}).get("belt_cowards_legacy", False)),
        itb_supports=(res_stage or {}).get("itb_supports") if "50098" in res_asc else None,
        archon_supports=(res_stage or {}).get("archon_supports") if "34567" in res_asc else None,
        use_withering_presence=bool((res_stage or {}).get("use_withering_presence", False)),
        withering_presence_prolonged=bool((res_stage or {}).get("withering_presence_prolonged", False)),
        use_mana_remnants=bool((res_stage or {}).get("use_mana_remnants", False)),
        mana_remnants_supports=((res_stage or {}).get("mana_remnants_supports") or None),
        ring_original_sin=bool((res_stage or {}).get("ring_original_sin", False)),
    )

    global_res_eff = float(res_spirit.get("global_inc_res_eff_pct", 0.0))
    wb_raw, oh_wb_raw = _resolve_weapon_bases(res_stage, default="Honed Dagger")
    w_style_raw = str((res_stage or {}).get("weapon_style") or res_vcfg.get("weapon_style") or "triple_ele")
    style_lbl = "Physical + Cold" if w_style_raw == "phys" else "Triple-Ele"
    wb_plural = _format_weapon_pair(wb_raw, oh_wb_raw, with_traits=True)
    clarity_lbl = "Clarity II" if clarity_tier_v == 2 else ("Clarity I" if clarity_tier_v == 1 else "")
    stage_uses_lavianga_bar = (
        (stage >= 8)
        if (res_stage is None or res_stage.get("use_lavianga") is None)
        else bool(res_stage.get("use_lavianga"))
    )
    pack_hint = (
        " Tap Blade of Night for packs; hold Shadow Assault to melt surviving rares & bosses."
        if bon_mode_v == "blade_of_night"
        else ""
    )
    sa_role_lbl = "BOSS & RARE FINISHER" if bon_mode_v == "blade_of_night" else "MAIN SKILL"
    if stage == 7:
        sa_note = f"<orange>{{{sa_role_lbl}:}} {style_lbl} {wb_plural}; main boss attack commanding Shade Dashes (suits up to ~Lv72 maps before Mid upgrade).{pack_hint}"
    elif stage == 8:
        mid_tags = [f"{style_lbl} {wb_plural}"]
        if inev_on:
            mid_tags.append("Hinekora's Sight Inevitable Crits")
        if "63713" in res_asc:
            mid_tags.append("Sunder my Enemies")
        if "64031" in res_asc:
            mid_tags.append("Unbound Avatar")
        if "52448" in res_asc:
            mid_tags.append("Elemental Expression")
        sa_note = f"<orange>{{{sa_role_lbl}:}} {' + '.join(mid_tags)}.{pack_hint}"
    elif stage == 9:
        _an_nid_9 = v7sim._resolve_anoint_nid(anoint_stage_lbl) if anoint_stage_lbl else None
        _an_st_9 = v7sim.get_invoker_node_stats(_an_nid_9) if _an_nid_9 else {}
        _an_is_mana_flask_9 = bool(
            _an_st_9.get("celestial_concoction")
            or _an_st_9.get("flask_mana_rec_inc")
            or _an_st_9.get("mana_regen_pct")
            or _an_st_9.get("mana_cost_eff")
        )
        if stage_uses_lavianga_bar:
            mana_parts = ["Lavianga's Spirits"]
            if bar_cfg.get("use_mana_remnants"):
                mana_parts.append("Mana Remnants")
            if anoint_stage_lbl and _an_is_mana_flask_9:
                mana_parts.append(anoint_stage_lbl)
            if clarity_lbl:
                mana_parts.append(clarity_lbl)
            sa_note = (
                f"<orange>{{{sa_role_lbl}:}} {style_lbl} {wb_plural}; sustained by {' + '.join(mana_parts)}.{pack_hint}"
            )
        else:
            mana_parts = []
            if bar_cfg.get("use_mana_remnants"):
                mana_parts.append("Mana Remnants")
            mana_parts.append("Mana regen gear")
            if clarity_lbl:
                mana_parts.append(clarity_lbl)
            mana_parts.append("Act 3 Clarity")
            sa_note = f"<orange>{{{sa_role_lbl}:}} {style_lbl} {wb_plural}; sustained by {' + '.join(mana_parts)} + Ultimate Mana Flask of the Sylvan.{pack_hint}"
    else:
        _an_nid_10 = v7sim._resolve_anoint_nid(anoint_stage_lbl) if anoint_stage_lbl else None
        _an_st_10 = v7sim.get_invoker_node_stats(_an_nid_10) if _an_nid_10 else {}
        _an_is_flask_scaler_10 = bool(
            _an_st_10.get("celestial_concoction")
            or _an_st_10.get("flask_mana_rec_inc")
            or _an_st_10.get("mana_regen_pct")
        )
        chase_tags = [f"{style_lbl} {wb_plural}"]
        if "63713" in res_asc:
            chase_tags.append("Sunder my Enemies")
        if "52448" in res_asc:
            chase_tags.append("Elemental Expression")
        if bar_cfg.get("use_mana_remnants"):
            chase_tags.append("Mana Remnants")
        if stage_uses_lavianga_bar:
            lav_parts = ["Lavianga's Spirits (passive — don't press)"]
            if anoint_stage_lbl and _an_is_flask_scaler_10:
                lav_parts.append(anoint_stage_lbl)
            chase_tags.append(" + ".join(lav_parts))
        rig_txt = (
            " Lock your Dagger pair across Set I & Set II for Rigwald's Ferocity."
            if "Rigwald's Ferocity" in sa_sups
            else ""
        )
        sa_note = f"<orange>{{{sa_role_lbl} (Lv21 / 20% Quality):}} {' | '.join(chase_tags)}.{pack_hint}{rig_txt}"

    def _sp_cost(base_r: int, sups_l: Sequence[str], *, inc_eff_add: float = 0.0) -> int:
        extra_r = sum(_ALL_GEM_META[sn].additional_reservation_spirit for sn in sups_l if sn in _ALL_GEM_META)
        rm = 0.90 if "Dialla's Desire" in sups_l else 1.0
        return mech.host_spirit_reservation(base_r, extra=extra_r, res_mult=rm, inc_eff=global_res_eff + inc_eff_add)

    util_lv_cap_s = (res_stage or {}).get("utility_gem_lv_cap")
    shroud_lv_cap_s = (res_stage or {}).get("shroud_gem_lv_cap")
    shroud_lv = max_legal_gem_lv(
        "Shroud",
        char_lv_stage,
        999,
        999,
        999,
        cap_override=skill_level_cap(
            stage,
            "Shroud",
            utility_gem_lv_cap=util_lv_cap_s,
            shroud_gem_lv_cap=shroud_lv_cap_s,
        ),
    )
    shroud_lv_tag = (
        f"KEEP AT LV{shroud_lv} + 20Q — STOP LEVELING FOR MANA"
        if (shroud_lv_cap_s is not None and shroud_lv < 20)
        else f"Lv{shroud_lv} + 20Q"
    )
    renown_txt = _RENOWN_GLORY_TXT if stage >= 8 else ""
    wd_cap_txt = f"CAP AT LV{WIND_DANCER_LEVEL_CAP} ({WIND_DANCER_REQ_DEX} Dex)"
    ee_q_show = 0
    whisp_mode = bar_cfg["whispers_cast_mode"]
    whisp_prefix = "ACTIVE EMPOWERMENT" if whisp_mode == "on_cooldown" else "ECLIPSE OPENER"

    bon_q_show = int((res_stage or {}).get("bon_quality", (res_stage or {}).get("clearing", {}).get("bon_quality", 20)))
    bon_has_mom = "Momentum" in bar_cfg["bon_sups"]
    bon_has_ac2 = "Ancestral Call II" in bar_cfg["bon_sups"]
    bon_ac2_note = " Ancestral Call II summons 2 spirit echoes every 3s for wider pack clear." if bon_has_ac2 else ""
    bon_mom_note = (
        " Finish Shroud at least 2m of Blade of Night dash travel from the pack (Shroud distance does not count for Momentum)."
        if bon_has_mom
        else ""
    )
    shroud_blz_note = (
        " Blazing Critical adds +15% Attack damage as Extra Fire for 5s on Crit."
        if bar_cfg.get("shroud_blazing_crit")
        else ""
    )
    freeze_note = ""
    _lunaris_bases = ("Crescent Dagger", "Moon Dagger")
    if (
        (wb_raw in _lunaris_bases or oh_wb_raw in _lunaris_bases)
        and bon_sups_v
        and "Embitter" in bon_sups_v
        and "Freeze" in bon_sups_v
    ):
        _lunaris_src = f" ({oh_wb_raw} Lunaris implicit is global)" if wb_raw not in _lunaris_bases else ""
        freeze_note = (
            f" Ambush converts physical damage to cold and adds 100% increased freeze buildup{_lunaris_src}."
            " Embitter turns extra damage into cold. Freeze adds 50% more buildup."
            " Non-crits may miss the freeze. Keep striking with Blade while Shroud recharges."
            " Grasp of Darkness also explodes on death without a freeze."
        )
    grim_sups_bar = bar_cfg["grim_sups"]
    conflux_sups_bar = bar_cfg.get("conflux_sups") or []
    am_low_bar = str((res_stage or {}).get("amulet_mode") or "").strip().lower()
    sp_herald_base = 0 if am_low_bar == "lament_herald" else 30
    sp_blink_base = 0 if am_low_bar == "portent_blink" else 60
    sp_coea_base = 0 if am_low_bar == "absent_coea" else 100
    sp_coc_base = 0 if am_low_bar == "absent_coc" else 100
    soul_springs_bar = bool("63236" in res_asc or (res_stage or {}).get("use_soul_springs", False))
    ss_eff_bar = 50.0 if soul_springs_bar else 0.0
    her_q_lbl = "LAMENT AMULET Lv18 / 0% Quality" if am_low_bar == "lament_herald" else "20% Quality"
    hoi_q_suf = ", LAMENT AMULET Lv18 / 0% Quality" if am_low_bar == "lament_herald" else ""
    _st_attrs_bar = (res_stage or {}).get("attrs") or {}
    _hot_lv_bar = (
        max_legal_gem_lv(
            "Herald of Thunder",
            char_lv_stage,
            int(_st_attrs_bar.get("str", 999)),
            int(_st_attrs_bar.get("dex", 999)),
            int(_st_attrs_bar.get("int", 999)),
            cap_override=skill_level_cap(stage, "Herald of Thunder", utility_gem_lv_cap=util_lv_cap_s),
        )
        if _st_attrs_bar
        else 20
    )
    _hot_cap_txt = (
        f" — CAP AT LV{_hot_lv_bar} ({GEM_SINGLE_ATTR[_hot_lv_bar]} Dex; raise only if Dex >= {GEM_SINGLE_ATTR[min(20, _hot_lv_bar + 1)]})"
        if (am_low_bar != "lament_herald" and _hot_lv_bar < 20)
        else ""
    )
    hot_q_lbl = (
        "LAMENT AMULET Lv18 / 0% Quality" if am_low_bar == "lament_herald" else f"20% Quality = 5 bolts{_hot_cap_txt}"
    )
    has_batwing_bar = any(sk == "Batwing Brume" for sk, _ in bar_cfg["skill_entries"])
    has_mana_rem_bar = any(sk == "Mana Remnants" for sk, _ in bar_cfg["skill_entries"])
    has_ws_split_stage = bool(
        (res_stage or {}).get("weapon_set_1_nodes") or (res_stage or {}).get("weapon_set_2_nodes")
    )
    clr_mode_bar = str((res_stage or {}).get("clear_skill_mode") or "blade_of_night").strip().lower()
    bon_swap_hint = (
        " Set I combat; swap Set II for Batwing Brume travel."
        if has_batwing_bar
        else (
            " Automatic weapon swap between Set I (clear) & Set II (boss)."
            if has_ws_split_stage
            else " No weapon swap needed."
        )
    )
    _bon_rem_dist = (
        " (+3 Darkness per Remnant, distinct from blue Mana Remnants)"
        if has_mana_rem_bar
        else " (+3 Darkness per Remnant)"
    )
    blas_curse_nm = (
        "Despair"
        if str((res_stage or {}).get("blasphemy_curse") or "").strip().lower() == "despair"
        else "Elemental Weakness"
    )
    note_by_skill: dict[str, str] = {
        "Shadow Assault": sa_note,
        "Blade of Night": (
            (
                f"<orange>{{AMBUSH / BOSS OPENER ({bon_q_show}% Quality):}} "
                f"Tap after Shroud for Ambush Darkness burst{_bon_rem_dist}; clear maps primarily with Whirling Blades."
                f"{bon_swap_hint}{bon_ac2_note}{bon_mom_note}{freeze_note}"
            )
            if (stage >= 7 and clr_mode_bar == "whirling_blades")
            else (
                f"<rgb(110, 195, 255)>{{AREA CLEAR ({bon_q_show}% Quality):}} "
                f"Tap after Shroud for wide Ambush cleave and Grasp of Darkness bursts{_bon_rem_dist}. Hold Shadow Assault to melt surviving rares."
                f"{bon_swap_hint}{bon_ac2_note}{bon_mom_note}{freeze_note}"
            )
        ),
        "Whirling Blades": (
            "<rgb(110, 195, 255)>{AREA CLEAR & IMPALE:} 6m spin-dash firing knives with high Impale magnitude to sweep packs and build Glory."
        ),
        "Blade Vortex": (
            "<rgb(110, 195, 255)>{ORBITING BLADES:} Consumes Impales into up to 50 orbiting blades that continuously hit nearby enemies"
            + (
                " and stack Herald of Chayula Decay."
                if any(sk == "Herald of Chayula" for sk, _ in bar_cfg["skill_entries"])
                else "."
            )
        ),
        "Ethereal Knives": (
            "<orange>{STEALTH OPENER:} Cast inside Shroud without breaking Stealth to load Spectral Impales for bonus Chaos AoE."
        ),
        "Shadow Extraction": (
            "<orange>{SHADE GENERATOR:} Consumes Engulfed in Darkness on hit to manifest a backstabbing Shade without spending Shroud CD."
        ),
        "Unbound Avatar": "<orange>{ASCENDANCY BURST (0% Quality):} Activate once Unbound Fury is full (ideally during Eclipse) for +50% more Elemental damage on all attacks and Shade Dashes.",
        "Elemental Expression": f"<orange>{{ASCENDANCY TRIGGER ({ee_q_show}% Quality, 0.25s CD):}} Triggers Fiery Explosion, Arcing Bolt, or Icy Wave on Melee Critical Hits.",
        "Eclipse": f"<orange>{{BOSS BURST (100 Glory, >=15 Darkness, ~{ecl_dur_v:.1f}s window{vaaled_tag}):}} Hold Shroud at 75+ Glory so you don't spend Darkness before burst; cast Eclipse at 100 Glory with >=15 Darkness. 3s grace then stepped 1s Darkness drain; 20% Quality gives 25% chance to retain 40% Glory"
        + (" (Rapid Casting II increases cast speed)." if bar_cfg.get("eclipse_rapid_cast") else "."),
        "Shroud": (
            f"<rgb(110, 195, 255)>{{STEALTH & GLORY ({shroud_lv_tag}):}} +10 Darkness{renown_txt} and spawns a Shade; resets CD on kill outside Stealth (if on CD, keep attacking). Stealth pauses cooldowns — don't idle in Stealth. Exiting Stealth refreshes Her Declaration.{shroud_blz_note}"
            if her_decl_on
            else f"<rgb(110, 195, 255)>{{STEALTH & GLORY ({shroud_lv_tag}):}} +10 Darkness{renown_txt} and spawns a Shade; resets CD on kill outside Stealth (if on CD, keep attacking). Stealth pauses cooldowns — don't idle in Stealth.{shroud_blz_note}"
        ),
        "Whispers of the Damned": f"<orange>{{{whisp_prefix}{vaaled_tag}:}} Cast before Shadow Assault / Eclipse for Extra Chaos damage on empowered strikes"
        + (" (+1 Lv from Chaos Mastery)." if bar_cfg.get("whispers_chaos_mastery") else "."),
        "Grim Bargain": (
            f"<rgb(255, 210, 100)>{{{_sp_cost(60, grim_sups_bar)} SPIRIT (Lv21 / 20% Quality + Dialla's Desire -> Lv22 / 25Q):}} Regenerates 3 Darkness/s on Crit to recharge Eclipse Glory and boost Darkness."
            if has_dialla_grim
            else (
                f"<rgb(255, 210, 100)>{{{_sp_cost(60, grim_sups_bar)} SPIRIT (20% Quality + Uhtred's Exodus -> +3 Lv):}} Regenerates 3 Darkness/s on Crit to recharge Eclipse Glory."
                if "Uhtred's Exodus" in grim_sups_bar
                else f"<rgb(255, 210, 100)>{{{_sp_cost(60, grim_sups_bar)} SPIRIT (20% Quality):}} Regenerates 3 Darkness/s on Crit to recharge Eclipse Glory (+5% counted Darkness)."
            )
        ),
        "Herald of Ice": (
            f"<rgb(255, 210, 100)>{{{_sp_cost(sp_herald_base, bar_cfg['herald_sups'])} SPIRIT{hoi_q_suf}:}} "
            "Shattering Frozen enemies triggers a Cold AoE burst."
        ),
        "Herald of Thunder": f"<rgb(255, 210, 100)>{{{_sp_cost(sp_herald_base, bar_cfg['herald_sups'])} SPIRIT ({hot_q_lbl}):}} Killing a Shocked enemy calls down Lightning bolts on subsequent attacks.",
        "Herald of Ash": f"<rgb(255, 210, 100)>{{{_sp_cost(sp_herald_base, bar_cfg['herald_sups'])} SPIRIT ({her_q_lbl}):}} Overkilling enemies spreads Fire Ignite to nearby targets.",
        "Herald of Blood": f"<rgb(255, 210, 100)>{{{_sp_cost(sp_herald_base, bar_cfg['herald_sups'])} SPIRIT ({her_q_lbl}):}} Killing Bleeding enemies triggers a Physical AoE explosion.",
        "Ghost Dance": (
            f"<rgb(255, 210, 100)>{{{_sp_cost(30, bar_cfg['gd_sups'], inc_eff_add=20.0)} SPIRIT (20% Quality):}} Consumes a Ghost Shroud when Hit to regenerate Energy Shield equal to 2% of Evasion per second Recently."
        ),
        "Wind Dancer": f"<rgb(255, 210, 100)>{{{_sp_cost(30, bar_cfg['wd_sups'])} SPIRIT — {wd_cap_txt}:}} Grants up to 30% more Evasion at 3 stages; triggers Gale Force when Hit.",
        "Cloak of Darkness": f"<rgb(255, 210, 100)>{{{_sp_cost(60, ['Prolonged Duration II'])} SPIRIT:}} Converts consumed Darkness into a Guard shield.",
        "Elemental Conflux": f"<rgb(255, 210, 100)>{{{_sp_cost(60, conflux_sups_bar)} SPIRIT (20% Quality):}} Cycles Fire, Cold, and Lightning for a large more Elemental damage boost.",
        "Attrition": f"<rgb(255, 210, 100)>{{{_sp_cost(30, [])} SPIRIT (20% Quality):}} Ramps more Hit damage on Rare/Unique bosses plus 5% Unique Culling Strike.",
        "Jagged Edge": f"<rgb(255, 210, 100)>{{{_sp_cost(30, [])} SPIRIT:}} Grants flat Physical damage to Melee Attacks per Impale shard extracted.",
        "Withering Presence": f"<rgb(255, 210, 100)>{{{_sp_cost(30, bar_cfg.get('wp_sups') or [])} SPIRIT (20% Quality):}} Periodically Withers nearby enemies (+5% Chaos damage taken per stack, up to 10).",
        "Mana Remnants": f"<rgb(255, 210, 100)>{{{_sp_cost(30, bar_cfg.get('mr_sups') or [])} SPIRIT (20% Quality):}} Spawns Mana Remnants on Crit vs Elementally Ailmented enemies (2s CD) & 25% on ailmented kills; overflows up to 1.5x max Mana.",
        "Blink": (
            f"<rgb(110, 195, 255)>{{{_sp_cost(sp_blink_base, [])} SPIRIT "
            f"({'PORTENT AMULET Lv18 / 0% Quality, ' if am_low_bar == 'portent_blink' else ''}0 Mana):}} "
            "Replaces dodge roll with a short-cooldown teleport."
        ),
        "Blasphemy": f"<rgb(255, 210, 100)>{{{_sp_cost(60, [], inc_eff_add=float(int((max(0, min(30, int((res_stage or {}).get('blasphemy_quality', 20))))) * 0.5)) + ss_eff_bar)} SPIRIT (META AURA):}} Socketed with {blas_curse_nm}; auto-applies as an aura with 0 cast time and 0 Mana.",
        "Cast on Elemental Ailment": (
            f"<rgb(255, 210, 100)>{{{_sp_cost(sp_coea_base, [], inc_eff_add=ss_eff_bar)} SPIRIT "
            f"({'ABSENT AMULET Lv14 / 0% Quality, ' if am_low_bar == 'absent_coea' else ''}META TRIGGER — Comet):}} "
            "Auto-triggers socketed Comet when Ailment Energy fills"
            + (" (+50% Meta Res Eff & +35% more Energy from Soul Springs Eternal)." if soul_springs_bar else ".")
        ),
        "Cast on Critical": (
            f"<rgb(255, 210, 100)>{{{_sp_cost(sp_coc_base, [], inc_eff_add=(0.0 if am_low_bar == 'absent_coc' else 10.0) + ss_eff_bar)} SPIRIT "
            f"({'ABSENT AMULET Lv14 / 0% Quality, ' if am_low_bar == 'absent_coc' else ''}META TRIGGER — Comet):}} "
            "Auto-triggers socketed Comet when Critical Hit Energy fills"
            + (" (+50% Meta Res Eff & +35% more Energy from Soul Springs Eternal)." if soul_springs_bar else ".")
        ),
        "Batwing Brume": "<rgb(120, 210, 110)>{SET II TRAVEL (Belmund's Bane, Lv18 / 0% Quality, 0 Spirit):} 12m teleport and Bat Swarm on Weapon Set II; auto-swaps back to Set I on attack.",
        "Lightning Bolt": "<rgb(110, 195, 255)>{CHOIR OF THE STORM (Lv13 / 0% Quality, 0 Spirit, 0 Mana):} Auto-triggers Level 13 Lightning Bolt on Critical Hit (0.5s CD).",
        "Despair": (
            "<rgb(255, 210, 100)>{BLASPHEMY CURSE:} Socketed inside Blasphemy; auto-applies -Chaos Resistance aura with 0 cast time."
            if bool((res_stage or {}).get("use_blasphemy_curse", False))
            and str((res_stage or {}).get("blasphemy_curse") or "despair").lower() == "despair"
            else "<orange>{BOSS CURSE:} Applies after 1.5s delay to lower enemy Chaos Resistance."
        ),
        "Elemental Weakness": "<rgb(255, 210, 100)>{BLASPHEMY CURSE:} Socketed inside Blasphemy; auto-applies -Elemental Resistance aura with 0 cast time.",
        "Into the Breach": "<rgb(255, 210, 100)>{ASCENDANCY (0 SPIRIT):} Spawns Flames of Chayula remnants (Purple = Extra Chaos, stacks up to 10).",
        "Herald of Chayula": "<rgb(255, 210, 100)>{ASCENDANCY HERALD (0 SPIRIT):} Attack hits inflict Decay; kills and Dreamer's Wrath chain Chaos explosions.",
        "Archon of Chayula": "<orange>{ASCENDANCY BURST (100 Glory):} More Physical & Chaos damage, Wither on Hit, and Chayula's Will tornadoes.",
        "Void Illusion": "<rgb(110, 195, 255)>{ASCENDANCY SHADE (0 SPIRIT):} Dodge roll spawns a Shade that explodes when destroyed by an enemy hit.",
        "Hollow Focus": "<orange>{ASCENDANCY (0 SPIRIT):} Periodically spawns ethereal bells that shatter into guaranteed-crit AoE shockwaves.",
        "Hollow Resonance": "<orange>{ASCENDANCY (0 SPIRIT):} Critical hits trigger a back-bell AoE shockwave (0.50s CD).",
    }
    return [
        (sk_name, list(sk_sups), note_by_skill.get(sk_name, sk_name)) for sk_name, sk_sups in bar_cfg["skill_entries"]
    ]


def _skill_weapon_sets(
    stage: int,
    sk_name: str,
    sups: Sequence[str],
    sbar_names: set[str],
    *,
    has_ws_split: bool = False,
) -> frozenset[int]:
    if sk_name == "Batwing Brume":
        return frozenset({2})
    if "Batwing Brume" in sbar_names and sk_name in (
        "Shadow Assault",
        "Blade of Night",
        "Whirling Blades",
        "Blade Vortex",
        "Ethereal Knives",
        "Shadow Extraction",
        "Dagger Stab",
    ):
        return frozenset({1})
    if has_ws_split:
        if sk_name in ("Whirling Blades", "Blade of Night", "Blade Vortex"):
            return frozenset({1})
        if sk_name in ("Shadow Assault", "Eclipse", "Whispers of the Damned", "Dagger Stab"):
            return frozenset({2})
        return frozenset({1, 2})
    if stage == 10 and sk_name == "Shadow Assault" and "Rigwald's Ferocity" in sups:
        return frozenset({2})
    if (
        stage == 10
        and sk_name in ("Blade of Night", "Whirling Blades", "Blade Vortex")
        and "Shadow Assault" in sbar_names
    ):
        return frozenset({1})
    return frozenset({1, 2})


_POE2_COLOR_TAG_RE = re.compile(r"<[^<>]+>\{([^{}]*)\}")
_GUIDE_C_SET1 = "<rgb(235, 90, 80)>"
_GUIDE_C_SET2 = "<rgb(120, 210, 110)>"
_GUIDE_C_GOLD = "<rgb(255, 210, 100)>"
_GUIDE_C_CLEAR = "<rgb(110, 195, 255)>"
_GUIDE_C_BOSS = "<orange>"


def _strip_poe2_color_tags(text: str) -> str:
    prev = text
    while True:
        nxt = _POE2_COLOR_TAG_RE.sub(r"\1", prev)
        if nxt == prev:
            return nxt
        prev = nxt


def _fit_guide_line(color: str, label: str, options: Sequence[str], *, max_vis: int = 50) -> str:
    for body in options:
        cand = f"{color}{{{label}}} {body}" if body else f"{color}{{{label}}}"
        if len(_strip_poe2_color_tags(cand)) <= max_vis:
            return cand
    raw = options[-1] if options else ""
    budget = max(4, max_vis - len(label) - 1)
    trimmed = raw[:budget].rstrip(" ,->+|/")
    return f"{color}{{{label}}} {trimmed}"


def _format_aura_summary(names: set[str], *, compact: bool = False) -> str:
    aura_specs = (
        ("Grim Bargain", "Grim Bargain", "Grim"),
        ("Ghost Dance", "Ghost Dance", "Ghost"),
        ("Wind Dancer", "Wind Dancer", "Wind"),
        ("Elemental Conflux", "Ele Conflux", "Conflux"),
        ("Blasphemy", "Blasphemy", "Blasphemy"),
        ("Herald of Ice", "Herald of Ice", "HoI"),
        ("Herald of Ash", "Herald of Ash", "HoA"),
        ("Herald of Thunder", "Herald of Thunder", "HoT"),
        ("Herald of Blood", "Herald of Blood", "HoB"),
        ("Herald of Chayula", "Herald of Chayula", "HoC"),
        ("Attrition", "Attrition", "Attrition"),
        ("Jagged Edge", "Jagged Edge", "Jagged"),
        ("Cloak of Darkness", "Cloak", "Cloak"),
        ("Withering Presence", "Withering", "Wither"),
        ("Mana Remnants", "Mana Remnants", "Remnants"),
        ("Blink", "Blink", "Blink"),
        ("Cast on Elemental Ailment", "CoEA", "CoEA"),
        ("Cast on Critical", "CoC", "CoC"),
    )
    picked = [short if compact else full for sk, full, short in aura_specs if sk in names]
    return ", ".join(picked) if picked else "None"


def stage_description(
    stage: int,
    respec_counts: dict[int, int],
    res_stage: dict | None = None,
    *,
    stage_transitions: dict[int, dict[str, int]] | None = None,
    sbar: list[tuple[str, list[str], str]] | None = None,
    asc_nodes: list[str] | None = None,
    campaign_meta: dict | None = None,
    karui_lesson: str = "kaom",
    campaign_choices: mech.CampaignChoices | Mapping[str, str] | None = None,
) -> str:
    """Clean, structured, color-coded top-left guide following the Build Principles standard.

    Rows (shown only when relevant to the stage):
      * Quest:       (Gold, Acts 2-4 ONLY — verbatim pickable permanent bonus text, zero quest/zone names)
      * Anoint:      (Gold, Endgame ONLY)
      * Transition:  (Gold, jump stages ONLY)
      * Clear:       (Light Blue)
      * Boss:        (Orange)
      * Set I / II / I+II: (Red / Green / Light Blue — multi-set stages ONLY, every skill explicitly assigned)
      * Caution:     (Dedicated warning row, Red-Orange)
    Never emits Spirit/Auras lists (already in Skills panel), non-choice quest rewards, or single-set weapon lines.
    """
    if sbar is None:
        sbar = stage_skill_bar(stage, res_stage=res_stage, campaign_meta=campaign_meta)
    skills = {name: supports for name, supports, _ in sbar}
    names = set(skills)
    src_meta = campaign_meta or res_stage or {}
    _has_ws_desc = bool(src_meta.get("weapon_set_1_nodes") or src_meta.get("weapon_set_2_nodes"))
    sets = {
        name: _skill_weapon_sets(stage, name, supports, names, has_ws_split=_has_ws_desc)
        for name, supports in skills.items()
    }
    _clear_m_desc = str(src_meta.get("clear_skill_mode") or "").strip().lower()
    if _clear_m_desc == "whirling_blades" and "Whirling Blades" in names:
        clear = "Whirling Blades"
    elif "Blade of Night" in names and _clear_m_desc in ("", "blade_of_night"):
        clear = "Blade of Night"
    else:
        clear = "Shadow Assault"

    _sh_cap_desc = (res_stage or {}).get("shroud_gem_lv_cap") if stage >= 7 else 1
    _sh_lv_desc = (
        max_legal_gem_lv(
            "Shroud",
            int(STAGE_META[stage][2]),
            999,
            999,
            999,
            cap_override=skill_level_cap(
                stage,
                "Shroud",
                utility_gem_lv_cap=(res_stage or {}).get("utility_gem_lv_cap") if stage >= 7 else None,
                shroud_gem_lv_cap=_sh_cap_desc,
            ),
        )
        if stage >= 7
        else 1
    )

    lines: list[str] = []

    # 1. Quest (Gold — Acts 2, 3, 4 ONLY; complete verbatim bonus text, zero hardcoded rewards)
    cc_guide = v7sim.normalize_campaign_choices(
        campaign_choices if campaign_choices is not None else (res_stage or {}).get("campaign_choices"),
        karui_lesson=karui_lesson,
    )
    q_guide_line = format_campaign_quest_guide_line(stage, cc_guide)
    if q_guide_line:
        lines.append(f"{_GUIDE_C_GOLD}{{Quest:}} {q_guide_line}")

    # 2. Anoint & Transition (Gold — Endgame ONLY)
    nodes_set = set(asc_nodes) if asc_nodes is not None else _resolve_stage_asc_set(stage, res_stage or campaign_meta)
    stage_asc = v7sim.infer_ascendancy_from_nodes(nodes_set, (res_stage or {}).get("asc_overrides"))
    has_grace = "8143" in nodes_set or bool((res_stage or {}).get("use_grace"))
    if stage >= 7:
        anoint = str((res_stage or {}).get("amulet_anoint") or "").strip()
        if anoint:
            lines.append(f"{_GUIDE_C_GOLD}{{Anoint:}} {anoint}")
        tr_tot = int((stage_transitions or {}).get(stage, {}).get("total", respec_counts.get(stage, 0)))
        if stage == 8 and stage_asc == "invoker" and not has_grace and bool((res_stage or {}).get("use_solar_amulet")):
            lines.append(
                f"{_GUIDE_C_GOLD}{{Transition:}} Equip a +35 Spirit Solar Amulet before dropping Lead me through Grace"
            )
        elif stage == 9 and tr_tot > 0:
            asc_note = ""
            if (stage_transitions or {}).get(stage, {}).get("asc_removed", 0) >= 8:
                asc_lbl = (
                    "Invoker"
                    if stage_asc == "invoker"
                    else ("Acolyte of Chayula" if stage_asc == "acolyte_of_chayula" else "Martial Artist")
                )
                asc_note = f"; respec Ascendancy to {asc_lbl}"
            lines.append(
                f"{_GUIDE_C_GOLD}{{Transition:}} Buy Late gear & jewels before respeccing (~{tr_tot} pts{asc_note})"
            )
        elif stage == 10 and tr_tot > 0:
            asc_note = ""
            if (stage_transitions or {}).get(stage, {}).get("asc_removed", 0) >= 8:
                asc_lbl = (
                    "Invoker"
                    if stage_asc == "invoker"
                    else ("Acolyte of Chayula" if stage_asc == "acolyte_of_chayula" else "Martial Artist")
                )
                asc_note = f"; respec Ascendancy to {asc_lbl}"
            lines.append(
                f"{_GUIDE_C_GOLD}{{Transition:}} Buy Chase gear & jewels before respeccing (~{tr_tot} pts{asc_note})"
            )

    # 3. Clear (Light Blue)
    has_mom = "Momentum" in skills.get(clear, ())
    if stage == 1:
        clear_body = "Dagger Stab Lv1-5, Blade of Night Lv6+; finish rares with Shadow Assault"
    elif has_mom:
        clear_body = f"Shroud (move 2m) -> {clear}; finish rares with Shadow Assault"
    elif stage >= 7:
        clear_body = f"Shroud -> {clear}; switch to Shadow Assault on tanky rares"
    else:
        clear_body = f"Shroud -> {clear}; finish rares with Shadow Assault"
    lines.append(f"{_GUIDE_C_CLEAR}{{Clear:}} {clear_body}")

    # 4. Boss (Orange)
    _blasphemy_on = "Blasphemy" in names
    deb_full: list[str] = []
    for _deb_nm in ("Freezing Mark", "Sniper's Mark", "Elemental Weakness", "Despair"):
        if _deb_nm in names and not (_blasphemy_on and _deb_nm in ("Elemental Weakness", "Despair")):
            deb_full.append(_deb_nm)

    if stage <= 6:
        b_steps = [*deb_full, "Whispers of the Damned" if "Whispers of the Damned" in names else "Shroud"]
        if "Ethereal Knives" in names:
            b_steps.append("(Ethereal Knives optional)" if stage in (1, 3) else "Ethereal Knives")
        if "Eclipse" in names:
            b_steps.append("Eclipse")
        b_steps.append("Shadow Assault (Lv14+)" if stage == 1 else "Shadow Assault")
        boss_body = " -> ".join(b_steps)
    else:
        has_unb = "Unbound Avatar" in names
        has_whisp = "Whispers of the Damned" in names
        has_batwing = "Batwing Brume" in names
        has_bv_boss = "Blade Vortex" in names and (
            float(((res_stage or {}).get("monk_open_diag") or {}).get("bv_boss_dps", 0.0) or 0.0) > 0.0
        )
        has_bon_enabler = "Blade of Night" in names and clear != "Blade of Night"
        b_steps = [*deb_full]
        if has_batwing:
            b_steps.append("Batwing Brume (Set II)")
        if has_bv_boss:
            b_steps.append("Blade Vortex")
        if has_bon_enabler:
            b_steps.append("Blade of Night")
        b_steps.append("Shroud (<75G)")
        if has_whisp:
            b_steps.append("Whispers of the Damned")
        b_steps.append("Eclipse (100G, 15+D) + Unbound Avatar" if has_unb else "Eclipse (100G, 15+D)")
        b_steps.append("Shadow Assault")
        boss_body = " -> ".join(b_steps)
    lines.append(f"{_GUIDE_C_BOSS}{{Boss:}} {boss_body}")

    # 5. Weapon Sets (Red / Green / Light Blue — ONLY on multi-set stages, every skill explicitly assigned!)
    has_real_set2 = any(b == frozenset({2}) for b in sets.values())
    if has_real_set2:
        s1_only = [sk for sk, _, _ in sbar if sets.get(sk) == frozenset({1})]
        s2_only = [sk for sk, _, _ in sbar if sets.get(sk) == frozenset({2})]
        both_sk = [sk for sk, _, _ in sbar if sets.get(sk) == frozenset({1, 2})]
        mh, oh = _resolve_weapon_bases(res_stage, default="Hexed Blade")
        wep1_lbl = _format_weapon_pair(mh, oh)
        wep2_lbl = "Belmund's Bane" if "Batwing Brume" in names else f"Same {wep1_lbl} locked"
        if s1_only:
            lines.append(f"{_GUIDE_C_SET1}{{Set I ({wep1_lbl}):}} {', '.join(s1_only)}")
        lines.append(f"{_GUIDE_C_SET2}{{Set II ({wep2_lbl}):}} {', '.join(s2_only)}")
        if both_sk:
            lines.append(f"{_GUIDE_C_CLEAR}{{Set I+II:}} {', '.join(both_sk)}")

    # 6. Caution (Dedicated warning row — Red-Orange; folds Archon unlock hint cleanly to stay <= 8 lines!)
    caut_parts: list[str] = [f"Keep Shroud at Lv{_sh_lv_desc}"]
    if stage >= 7 and "34567" in nodes_set:
        caut_parts.append("Archon of Chayula (2 pts) stays hidden (6/8) until Atlas Breach Hive Colony unlock")
    if stage == 1:
        caut_parts[0] = f"Keep Shroud at Lv{_sh_lv_desc} (leveling spikes Mana cost without adding stealth damage)"
    elif stage == 2:
        caut_parts.append("get 2x Leech rings before Act 3")
    elif stage == 3:
        caut_parts[0] = f"Keep Shroud at Lv{_sh_lv_desc} (leveling causes map Mana stalls)"
    elif stage == 4:
        caut_parts.append("skip Eclipse until Endgame")
    elif stage == 6:
        caut_parts.append("cap Elemental Resists before maps")
    elif stage == 7:
        caut_parts.append("Stealth pauses cooldowns, so stop casting Shroud at 75+ Glory")
    elif stage == 8 and stage_asc == "invoker" and not has_grace:
        caut_parts.append("dropping Grace without +35 Spirit overflows reservations")
    elif stage == 9 and _blasphemy_on:
        caut_parts.append("Blasphemy applies Elemental Weakness automatically")
    elif stage == 10 and "Herald of Thunder" in names:
        _at_d = (res_stage or {}).get("attrs") or {}
        _hlv_d = (
            max_legal_gem_lv(
                "Herald of Thunder",
                int(STAGE_META[stage][2]),
                int(_at_d.get("str", 999)),
                int(_at_d.get("dex", 999)),
                int(_at_d.get("int", 999)),
                cap_override=skill_level_cap(
                    stage, "Herald of Thunder", utility_gem_lv_cap=(res_stage or {}).get("utility_gem_lv_cap")
                ),
            )
            if _at_d
            else 20
        )
        if _hlv_d < 20:
            caut_parts.append(f"cap Herald of Thunder at Lv{_hlv_d} (swap to Wind Dancer for more Evasion)")
        else:
            caut_parts.append("swap Herald of Thunder to Wind Dancer if wanting more Evasion")
    lines.append(f"<rgb(255, 130, 90)>{{Caution:}} {'; '.join(caut_parts)}")

    return "\n".join(lines)


def _summarize_endgame_item_stats(it) -> str:
    """Return concise top 3-4 player-facing stat priorities derived from an item's actual mods (full rolls live in PoB XML)."""
    expl = list(it.all_explicit_lines())
    if it.rarity == "Unique":
        # Keep the 3 most important unique lines (or Mageblood Legacies summary)
        parts: list[str] = []
        if it.name == "Mageblood" and (match := re.search(r"Mageblood \(([^;]+);", it.notes or "")):
            parts.append(f"Legacies: {match[1]}")
        if it.anoint_name:
            parts.append(f"Anoint: {it.anoint_name}")
        if it.augments:
            parts.append(f"Augments: {', '.join(it.augments)}")
        if not parts:
            parts.extend(expl[:3])
        elif it.name == "Belmund's Bane":
            parts.append("Grants Lv18 Batwing Brume (Set II travel)")
        elif it.name == "Mageblood":
            parts.append("2 Charm Slots (+1 Kabala = 3)")
        return " | ".join(parts)

    parts_r: list[str] = []
    if it.anoint_name:
        parts_r.append(f"Anoint: {it.anoint_name}")
    if it.augments:
        parts_r.append(f"Augments: {', '.join(it.augments)}")

    priorities: list[str] = []
    text_blob = "\n".join(expl).lower()
    if it.slot in ("Weapon1", "Offhand1", "Weapon2", "Offhand2"):
        ele_hit = any(k in text_blob for k in ("cold damage", "fire damage", "lightning damage"))
        phys_hit = "physical damage" in text_blob
        if ele_hit and phys_hit:
            priorities.append("Flat Ele + Phys dmg")
        elif ele_hit:
            priorities.append("Triple flat Ele dmg")
        elif phys_hit:
            priorities.append("High Physical dmg")
        if "attack speed" in text_blob:
            priorities.append("Attack Speed")
        if "critical" in text_blob:
            priorities.append("Crit Chance/Bonus")
        if "level of all melee" in text_blob:
            priorities.append("+Melee Skill Lv")
    else:
        if "movement speed" in text_blob:
            m_ms = re.search(r"(\d+%\s+increased movement speed)", text_blob)
            priorities.append(m_ms.group(1).title() if m_ms else "Move Speed")
        if "spirit" in text_blob:
            priorities.append("+Spirit")
        if "evasion" in text_blob and "energy shield" in text_blob:
            priorities.append("High EV/ES")
        elif "energy shield" in text_blob:
            priorities.append("High ES")
        elif "evasion" in text_blob:
            priorities.append("High Evasion")
        if "maximum life" in text_blob:
            priorities.append("Life")
        if "level of all melee" in text_blob:
            priorities.append("+Melee Skills")
        if "damage to attacks" in text_blob:
            priorities.append("Flat Attack dmg")
        if "attack speed" in text_blob:
            priorities.append("Attack Speed")
        res_types = [r for r in ("Fire", "Cold", "Lightning", "Chaos") if f"{r.lower()} resistance" in text_blob]
        if "all elemental resistances" in text_blob:
            priorities.append("All Ele Res")
        elif res_types:
            priorities.append("/".join(res_types) + " Res")
        if "mana regeneration" in text_blob:
            priorities.append("Mana Regen")
        if "leech" in text_blob and "mana" in text_blob:
            priorities.append("Mana Leech")
        attrs_p = [a for a in ("Strength", "Dexterity", "Intelligence") if a.lower() in text_blob]
        if attrs_p and len(priorities) < 4:
            priorities.append("/".join(a[:3] for a in attrs_p))

    if priorities:
        parts_r.append(", ".join(priorities[:4]))
    elif expl:
        parts_r.extend(expl[:3])
    return " | ".join(parts_r)


def stage_gear_slots(
    stage: int,
    early_items,
    mid_items,
    late_items,
    chase_items,
    *,
    res_stage: dict | None = None,
    campaign_meta: dict | None = None,
    campaign_items: Sequence | None = None,
    prev_weapon_style: str | None = None,
) -> list[dict]:
    if stage <= 6:
        meta_c = campaign_meta or res_stage or {}
        style = meta_c.get("weapon_style")
        weapon = "Physical" if style == "phys" else "Elemental"
        dagger_base = str(meta_c.get("dagger_base") or CAMPAIGN_XML_DAGGERS[stage][1])
        am_base = str(
            meta_c.get("amulet_base")
            or ("Azure Amulet" if stage == 1 else ("Jade Amulet" if stage == 2 else "Amber Amulet"))
        )
        if prev_weapon_style == "phys" and style != "phys":
            dagger = (
                f"{dagger_base} — upgrade from Physical to Elemental daggers here "
                "(flat Cold/Lightning/Fire damage, Attack Speed, Crit)."
            )
        else:
            dagger = f"{weapon} {dagger_base} — high flat damage, Attack Speed, Crit."
        r1_it = next((it for it in (campaign_items or ()) if getattr(it, "slot", None) == "Ring1"), None)
        r2_it = next((it for it in (campaign_items or ()) if getattr(it, "slot", None) == "Ring2"), None)
        _acc_prof_c = str(meta_c.get("accessory_profile") or "")
        _act2_double_leech = stage == 2 and "double_leech" in _acc_prof_c
        if _act2_double_leech:
            r1_txt = "<rgb(110, 195, 255)>{RING 1:} Physical Attack Mana Leech (pair with Ring 2 leech), flat attack damage, Life, resistances."
            r2_txt = "<rgb(110, 195, 255)>{RING 2:} Physical Attack Mana Leech (2nd leech ring — omit boss Mark/Ele Weakness if missing a leech ring), flat damage, Life."
        else:
            if r1_it is not None:
                r1_summary = _summarize_endgame_item_stats(r1_it)
                r1_txt = f"<rgb(110, 195, 255)>{{RING 1:}} {r1_it.base_name} — {r1_summary}."
            else:
                r1_txt = "<rgb(110, 195, 255)>{RING 1:} Resistances, Life, flat attack damage."
            if r2_it is not None:
                r2_summary = _summarize_endgame_item_stats(r2_it)
                r2_txt = f"<rgb(110, 195, 255)>{{RING 2:}} {r2_it.base_name} — {r2_summary}."
            else:
                r2_txt = "<rgb(110, 195, 255)>{RING 2:} Resistances, Life, flat attack damage, Mana Regen."
        return [
            se.make_inventory_slot("Weapon1", f"<rgb(235, 90, 80)>{{MAIN HAND:}} {dagger}", slot_x=0),
            se.make_inventory_slot("Weapon1", f"<rgb(235, 90, 80)>{{OFF-HAND:}} {dagger}", slot_x=1),
            se.make_inventory_slot(
                "BodyArmour1", "<rgb(110, 195, 255)>{BODY ARMOUR:} Evasion/Energy Shield, Life, resistances."
            ),
            se.make_inventory_slot(
                "Helm1", "<rgb(110, 195, 255)>{HELMET:} Energy Shield, Life, resistances, attributes."
            ),
            se.make_inventory_slot(
                "Gloves1", "<rgb(110, 195, 255)>{GLOVES:} Flat attack damage, Attack Speed, Life, resistances."
            ),
            se.make_inventory_slot(
                "Boots1", "<rgb(110, 195, 255)>{BOOTS:} Movement Speed first, then Life and resistances."
            ),
            se.make_inventory_slot(
                "Amulet1", f"<rgb(255, 210, 100)>{{AMULET:}} {am_base} — attributes for gems, Life, Mana regen."
            ),
            se.make_inventory_slot("Ring1", r1_txt),
            se.make_inventory_slot("Ring2", r2_txt),
            se.make_inventory_slot("Belt1", "<rgb(255, 210, 100)>{BELT:} Life, resistances, charm slots."),
            se.make_inventory_slot(
                "Flask1",
                "<rgb(255, 210, 100)>{LIFE FLASK:} Upgrade each Act; aim for Seething (Instant Recovery, 50% reduced Amount Recovered).",
                slot_x=0,
            ),
            se.make_inventory_slot(
                "Flask1", "<rgb(255, 210, 100)>{MANA FLASK:} Upgrade each Act; prioritize recovery rate.", slot_x=1
            ),
            se.make_inventory_slot(
                "Charm1",
                "<rgb(255, 210, 100)>{CHARMS:} Freeze protection first, then Bleeding/Shock (optional Stone Charm for Stuns).",
            ),
        ]

    items_src = {7: early_items, 8: mid_items, 9: late_items, 10: chase_items}[stage]
    out: list[dict] = []
    slot_display = {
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
    if stage in (7, 8):
        weapon = "Physical" if (res_stage or {}).get("weapon_style") == "phys" else "Triple-Ele"
        mh_b, oh_b = _resolve_weapon_bases(res_stage, default="Honed Dagger")
        mh_hint = f"{weapon} {mh_b} — high flat damage, Attack Speed, Crit."
        oh_hint = f"{weapon} {oh_b} — high flat damage, Attack Speed, Crit."
        ring = "Cap resistances, then add flat attack damage, Life, and Mana regen."
        _has_grace_am = "8143" in {str(n) for n in ((res_stage or {}).get("asc_nodes") or ())} or bool(
            (res_stage or {}).get("use_grace")
        )
        _is_invoker_asc = str((res_stage or {}).get("ascendancy_id") or "Monk1") == "Monk1"
        _has_solar_am = bool((res_stage or {}).get("use_solar_amulet")) or (
            str((res_stage or {}).get("amulet_mode") or "").strip().lower() == "solar"
        )
        am_hint_78 = (
            "Life, Energy Shield, Crit, +Melee skills, attributes."
            if _has_grace_am
            else (
                "Requires +35 Spirit on Amulet/gear BEFORE dropping Lead me through Grace; add ES, Mana regen, attributes."
                if (stage == 8 and _is_invoker_asc)
                else (
                    "Solar Amulet (+Spirit), Energy Shield, Life, Crit, +Melee skills, Mana regen, attributes."
                    if _has_solar_am
                    else "Energy Shield, Life, Crit, +Melee skills, Mana regen, attributes."
                )
            )
        )
        hints = {
            "Weapon1": mh_hint,
            "Offhand1": oh_hint,
            "Weapon2": mh_hint,
            "Offhand2": oh_hint,
            "BodyArmour1": "High Evasion/Energy Shield, Life, resistances.",
            "Helm1": "Energy Shield, Life, resistances, attributes.",
            "Gloves1": "Flat attack damage, Attack Speed, Life, resistances.",
            "Boots1": "Movement Speed first, then EV/ES, Life, resistances.",
            "Amulet1": am_hint_78,
            "Ring1": ring,
            "Ring2": ring,
            "Belt1": "Life, resistances, charm slots.",
        }
    _slots_present = {it.slot for it in items_src if not it.slot.startswith("Jewel")}
    _is_shared_rigwald_pair = (
        "Weapon2" in _slots_present
        and "Offhand2" in _slots_present
        and "Weapon1" not in _slots_present
        and "Offhand1" not in _slots_present
    )
    for it in items_src:
        if it.slot.startswith("Jewel"):
            continue
        inv_id = it.slot.replace("Offhand", "Weapon")
        sx = int(it.slot.startswith("Offhand"))
        slot_lbl = slot_display.get(it.slot, it.slot)
        uname = it.name if it.rarity == "Unique" else None
        if it.slot in ("Weapon1", "Offhand1"):
            slot_color = _GUIDE_C_SET1
        elif it.slot in ("Weapon2", "Offhand2"):
            slot_color = _GUIDE_C_SET2
        elif it.slot in ("Amulet1", "Belt1"):
            slot_color = _GUIDE_C_GOLD
        else:
            slot_color = _GUIDE_C_CLEAR
        if stage in (7, 8):
            hint = uname or hints[it.slot]
            if it.anoint_name:
                hint += f" Anoint: {it.anoint_name}."
            txt = f"{slot_color}{{{slot_lbl}:}} {hint}"
        else:
            req_lv_show = max(it.req_lv, 50) if it.base_name == "Heavy Belt" else it.req_lv
            hdr = (
                f"{it.name} ({it.base_name}, Req Lv{req_lv_show})"
                if it.rarity == "Unique"
                else f"{it.base_name} (Req Lv{req_lv_show})"
            )
            summary = _summarize_endgame_item_stats(it)
            if _is_shared_rigwald_pair and it.slot in ("Weapon2", "Offhand2"):
                # Match PoB2 XML ItemSet 10 shared-pair weapon lock: emit primary Weapon1 entry AND explicit locked Set II reference!
                hand_lbl = "Main Hand" if it.slot == "Weapon2" else "Off-Hand"
                out.append(
                    se.make_inventory_slot(
                        "Weapon1",
                        f"{_GUIDE_C_SET1}{{{hand_lbl} (Locked Set I & II):}} {hdr} — {summary}",
                        slot_x=sx,
                        unique_name=uname,
                    )
                )
                txt = f"{_GUIDE_C_SET2}{{{hand_lbl} (Set II — Same Pair Locked):}} Same {it.base_name} locked from Set I for Rigwald's Ferocity."
            else:
                txt = f"{slot_color}{{{slot_lbl}:}} {hdr} — {summary}"
        out.append(se.make_inventory_slot(inv_id, txt, slot_x=sx, unique_name=uname))

    if stage in (7, 8):
        use_lavianga = (res_stage or {}).get("use_lavianga", stage == 8)
        mana = (
            "Lavianga's Spirits"
            if use_lavianga
            else "Abundant Ultimate Mana Flask of the Sylvan (20% Q, +60% Amount Recovered, +0.25 Charges/s)."
        )
        out.extend(
            [
                se.make_inventory_slot(
                    "Flask1",
                    "<rgb(255, 210, 100)>{LIFE FLASK:} Seething Ultimate Life Flask (Instant Recovery, 50% reduced Amount Recovered).",
                    slot_x=0,
                ),
                se.make_inventory_slot(
                    "Flask1",
                    f"<rgb(255, 210, 100)>{{MANA FLASK:}} {mana}",
                    slot_x=1,
                    unique_name=mana if use_lavianga else None,
                ),
                se.make_inventory_slot(
                    "Charm1",
                    "<rgb(255, 210, 100)>{CHARMS:} Thawing (Freeze) + Staunching/Grounding (Act 2 Kabala +1 slot; optional Stone Charm for Stuns).",
                ),
            ]
        )
        return out

    is_ci_stage = bool(((res_stage or {}).get("defenses") or {}).get("chaos_inoculation", False)) or (
        int(((res_stage or {}).get("defenses") or {}).get("life") or 999) <= 1
    )
    out.append(
        se.make_inventory_slot(
            "Flask1",
            (
                "<rgb(255, 210, 100)>{LIFE FLASK:} Unused with Chaos Inoculation (1 max Life) — rely on ES Recharge, Evasion/Deflect, Into the Breach Purple Flames, and Mana Remnants."
                if is_ci_stage
                else "<rgb(255, 210, 100)>{LIFE FLASK:} Seething Ultimate Life Flask (Instant Recovery, 50% reduced Amount Recovered)."
            ),
            slot_x=0,
        )
    )
    res_spirit_g = (res_stage or {}).get("spirit") or {}
    cl_tier_g = res_spirit_g.get("clarity_tier")
    if cl_tier_g is None:
        cl_tier_g = (res_stage or {}).get("clarity_tier")
    if cl_tier_g is None:
        cl_tier_g = 2 if bool(res_spirit_g.get("clarity2", False)) else 0
    cl_tier_g = int(cl_tier_g)
    cl_lbl_g = "Clarity II" if cl_tier_g == 2 else ("Clarity I" if cl_tier_g == 1 else "")
    stage_uses_lavianga = (
        (stage >= 8)
        if (res_stage is None or res_stage.get("use_lavianga") is None)
        else bool(res_stage.get("use_lavianga"))
    )
    if not stage_uses_lavianga:
        regen_sources = [
            slot_display[it.slot]
            for it in items_src
            if it.slot in slot_display and it.computed_global.get("mana_regen_pct", 0) > 0
        ]
        if cl_lbl_g:
            regen_sources.append(cl_lbl_g)
        regen_sources.append("Act 3 Clarity")
        if bool((res_stage or {}).get("use_mana_remnants", False)):
            regen_sources.insert(0, "Mana Remnants")
        regen_note = " + ".join(regen_sources)
        out.append(
            se.make_inventory_slot(
                "Flask1",
                f"<rgb(255, 210, 100)>{{MANA FLASK:}} Abundant Ultimate Mana Flask of the Sylvan (20% Q, +60% Amount, +0.25 Charges/s); sustained by {regen_note}.",
                slot_x=1,
            )
        )
    else:
        alloc_nots_g = {
            v10.RAW_NODES[str(n)].get("name", "")
            for n in ((res_stage or {}).get("nodes") or ())
            if str(n) in v10.RAW_NODES
        }
        anoint_g = str((res_stage or {}).get("amulet_anoint") or "")
        has_cc_g = bool(((res_stage or {}).get("sustain") or {}).get("has_celestial_concoction", False)) or (
            anoint_g == "Celestial Concoction" or "Celestial Concoction" in alloc_nots_g
        )
        scalers: list[str] = []
        if has_cc_g:
            scalers.append("Celestial Concoction")
        elif anoint_g == "Deep Trance":
            scalers.append("Deep Trance")
        if cl_lbl_g:
            scalers.append(cl_lbl_g)
        scalers.append("Act 4 Goddess of Justice")
        out.append(
            se.make_inventory_slot(
                "Flask1",
                f"<orange>{{AUTOMATIC MANA FLASK (PASSIVE — DO NOT PRESS):}} Lavianga's Spirits (20% Quality) cannot be used manually and applies constantly with {', '.join(scalers)}; collect blue Mana Remnants if Mana dips.",
                slot_x=1,
                unique_name="Lavianga's Spirits",
            )
        )
    has_mageblood = any(it.name == "Mageblood" for it in items_src)
    has_cowards = any(it.name == "Coward's Legacy" for it in items_src)
    has_3_charm_slots = has_mageblood or has_cowards
    if is_ci_stage and has_3_charm_slots:
        _belt_src = "Mageblood" if has_mageblood else "Coward's Legacy"
        charm_txt = f"<rgb(255, 210, 100)>{{CHARMS (3 Slots — CI):}} Thawing (Freeze), Stone (Stun), and Grounding (Shock) — 2 from {_belt_src} + 1 from Act 2 Kabala Clan Relic."
    elif has_3_charm_slots:
        charm_txt = "<rgb(255, 210, 100)>{CHARMS (3 Slots):} Thawing (Freeze), Stone (Stun), and Grounding (Shock) — 2 from belt + 1 from Act 2 Kabala Clan Relic."
    else:
        charm_txt = "<rgb(255, 210, 100)>{CHARMS (2 Slots):} Thawing (Freeze) + Stone (Stun) — 1 from belt + 1 from Act 2 Kabala Clan Relic (+30% Charm Charges)."
    out.append(se.make_inventory_slot("Charm1", charm_txt, slot_x=0))
    return out


# Canonical PoE2 1.0 stage levels (Early=75, Mid=85, Late=95, Chase=98; zero Expedition Boons)
STAGE_META: dict[int, tuple] = {
    1: ("Invoker Dagger Act 1", "Invoker_Dagger_Act_1.build", 16, 0, 1, 30, (0, 0, 0)),
    2: ("Invoker Dagger Act 2", "Invoker_Dagger_Act_2.build", 28, 2, 2, 30, (0, 12, 10)),
    3: ("Invoker Dagger Act 3", "Invoker_Dagger_Act_3.build", 44, 4, 3, 60, (14, 12, 12)),
    4: ("Invoker Dagger Act 4", "Invoker_Dagger_Act_4.build", 54, 4, 4, 60, (14, 28, 16)),
    5: ("Invoker Dagger Act 5", "Invoker_Dagger_Act_5.build", 60, 4, 5, 100, (14, 34, 34)),
    6: ("Invoker Dagger Act 6", "Invoker_Dagger_Act_6.build", 65, 6, 5, 100, (15, 38, 38)),
    7: ("Invoker Dagger Early Endgame", "Invoker_Dagger_Early_Endgame.build", 75, 7, 99, 210, (0, 0, 0)),
    8: ("Invoker Dagger Mid Endgame", "Invoker_Dagger_Mid_Endgame.build", 85, 8, 99, 223, (0, 0, 0)),
    9: ("Invoker Dagger Late Endgame", "Invoker_Dagger_Late_Endgame.build", 95, 8, 99, 227, (0, 0, 0)),
    10: ("Invoker Dagger Chase", "Invoker_Dagger_Chase.build", 98, 8, 99, 243, (0, 0, 0)),
}

# Realistic vendor/drop campaign jewelry for Acts 2–6 (100% PoB2-parseable; matches STAGE_META[1..6][6] 1-to-1!)
CAMPAIGN_XML_ACCESSORIES: dict[int, list[tuple[str, str, str, int, list[str], list[str]]]] = {
    1: [],
    2: [
        (
            "Amulet",
            "Act 2 Leveling Amulet",
            "Jade Amulet",
            24,
            ["+12 to Dexterity"],
            ["+10 to Intelligence", "+28 to maximum Life"],
        ),
    ],
    3: [
        (
            "Amulet",
            "Act 3 Leveling Amulet",
            "Amber Amulet",
            40,
            ["+14 to Strength"],
            ["+12 to Dexterity", "+12 to Intelligence", "+42 to maximum Life"],
        ),
    ],
    4: [
        (
            "Amulet",
            "Act 4 Leveling Amulet",
            "Amber Amulet",
            50,
            ["+14 to Strength"],
            ["+16 to Dexterity", "+16 to Intelligence", "+54 to maximum Life"],
        ),
        (
            "Ring 1",
            "Act 4 Leveling Ring",
            "Sapphire Ring",
            50,
            ["+22% to Cold Resistance"],
            ["+12 to Dexterity", "+40 to maximum Life"],
        ),
    ],
    5: [
        (
            "Amulet",
            "Act 5 Leveling Amulet",
            "Amber Amulet",
            56,
            ["+14 to Strength"],
            ["+18 to Dexterity", "+18 to Intelligence", "+62 to maximum Life"],
        ),
        (
            "Ring 1",
            "Act 5 Leveling Ring",
            "Sapphire Ring",
            56,
            ["+24% to Cold Resistance"],
            ["+16 to Dexterity", "+16 to Intelligence", "+48 to maximum Life"],
        ),
    ],
    6: [
        (
            "Amulet",
            "Act 6 Leveling Amulet",
            "Amber Amulet",
            62,
            ["+15 to Strength"],
            ["+20 to Dexterity", "+20 to Intelligence", "+68 to maximum Life"],
        ),
        (
            "Ring 1",
            "Act 6 Leveling Ring",
            "Sapphire Ring",
            62,
            ["+26% to Cold Resistance"],
            ["+18 to Dexterity", "+18 to Intelligence", "+52 to maximum Life"],
        ),
    ],
}


def _build_campaign_xml_daggers() -> dict[int, tuple[str, str, int, list[str], list[str]]]:
    """Derive fallback campaign XML daggers directly from `items_base.build_campaign_dagger_loadout` (`mods_json`)."""
    titles = {
        1: "Act 1 Starter Dagger",
        2: "Act 2 Cold Dagger",
        3: "Act 3 Obsidian Dagger",
        4: "Act 4 Shadow Kris",
        5: "Act 5 Parrying Dagger",
        6: "Act 6 Cinquedea",
    }
    out: dict[int, tuple[str, str, int, list[str], list[str]]] = {}
    for act_i, title in titles.items():
        c_items, _ = dit.build_campaign_dagger_loadout(act_i, weapon_style="ele")
        mh = next(it for it in c_items if it.slot == "Weapon1")
        out[act_i] = (
            title,
            mh.base_name,
            int(mh.ilvl),
            list(mh.implicit_lines_override or ()),
            list(mh.all_explicit_lines()),
        )
    return out


CAMPAIGN_XML_DAGGERS: dict[int, tuple[str, str, int, list[str], list[str]]] = _build_campaign_xml_daggers()

CAMPAIGN_DAGGER_REQS: dict[int, tuple[int, int, int, int]] = {
    1: (10, 0, 15, 11),
    2: (27, 0, 33, 24),
    3: (33, 0, 39, 29),
    4: (49, 0, 57, 40),
    5: (54, 0, 62, 44),
    6: (61, 0, 69, 49),
}


def assert_endgame_defense_floor(tier: str, res: dict) -> None:
    """Hard acceptance gate: Defense Pool (5800/6200/6800/7000) and simulator PoB EHP search floor."""
    floor = v7sim.POOL_FLOORS[tier]
    assert v7sim.meets_defense_pool_floor(res, tier), (
        f"Invoker {tier} failed hard defense pool floor: {res['defenses']['pool'] if res else None} < {floor}"
    )
    if res and "pob_default_total_ehp_est" in (res.get("defenses") or {}):
        ehp_floor = v7sim.SIM_EHP_FLOORS[tier]
        assert v7sim.meets_sim_ehp_floor(res, tier), (
            f"Invoker {tier} failed simulator EHP search floor: "
            f"{res['defenses'].get('pob_default_total_ehp_est')} < {ehp_floor}"
        )


def assert_no_self_equip_gaps(stage: int, char_lv: int, attrs: tuple[int, int, int], items_list=None) -> None:
    """Verify every equipped item satisfies req_lv and Str/Dex/Int strictly BEFORE its own attributes."""
    tot_s, tot_d, tot_i = attrs
    if stage <= 6 and items_list is None:
        rlv, rs, rd, ri = CAMPAIGN_DAGGER_REQS[stage]
        d_name = CAMPAIGN_XML_DAGGERS[stage][1]
        assert char_lv >= rlv and tot_s >= rs and tot_d >= rd and tot_i >= ri, (
            f"Stage {stage} campaign dagger {d_name} req Lv{rlv} ({rs}S/{rd}D/{ri}I) > Lv{char_lv} ({tot_s}S/{tot_d}D/{tot_i}I)"
        )
        return
    assert items_list is not None
    for it in items_list:
        base = im.BASES.get(it.base_name)
        rlv = max(int(it.req_lv), int(base.req_lv) if base is not None else 0)
        rs = int(base.req_str) if base is not None else int(it.req_str)
        rd = int(base.req_dex) if base is not None else int(it.req_dex)
        ri = int(base.req_int) if base is not None else int(it.req_int)
        if base is None and it.base_name in dit.EXTRA_DAGGER_BASES:
            eb = dit.EXTRA_DAGGER_BASES[it.base_name]
            rlv = max(rlv, int(eb["req_lv"]))
            rd = max(rd, int(eb["req_dex"]))
            ri = max(ri, int(eb["req_int"]))
        gs = int(it.computed_global.get("str", 0.0))
        gd = int(it.computed_global.get("dex", 0.0))
        gi = int(it.computed_global.get("int", 0.0))
        assert char_lv >= rlv, f"Stage {stage} {it.slot} {it.name} req Lv{rlv} > Lv{char_lv}"
        if rs > 0:
            assert tot_s - gs >= rs, f"Stage {stage} {it.slot} {it.name} self-equip Str gap: {tot_s - gs} < {rs}"
        if rd > 0:
            assert tot_d - gd >= rd, f"Stage {stage} {it.slot} {it.name} self-equip Dex gap: {tot_d - gd} < {rd}"
        if ri > 0:
            assert tot_i - gi >= ri, f"Stage {stage} {it.slot} {it.name} self-equip Int gap: {tot_i - gi} < {ri}"


def assert_stage_legal(
    stage: int,
    sbar: list[tuple[str, list[str], str]],
    tot_s: int,
    tot_d: int,
    tot_i: int,
    *,
    stage_meta: dict[int, tuple] | None = None,
    ee_quality: int = 0,
    bon_quality: int = 20,
    archon_quality: int = 0,
    blink_level: int | None = None,
    blink_quality: int = 20,
    blasphemy_quality: int = 20,
    all_skill_quality_bonus: int = 0,
    global_inc_res_eff_pct: float = 0.0,
    utility_gem_lv_cap: int | None = None,
    shroud_gem_lv_cap: int | None = None,
    amulet_mode: str | None = None,
    use_soul_springs: bool = False,
) -> tuple[int, tuple[int, int, int]]:
    meta_map = stage_meta if stage_meta is not None else STAGE_META
    name, _, char_lv, _, max_st, sp_cap, _ = meta_map[stage]
    max_sups_allowed = 2 if stage == 1 else (3 if stage in (2, 3) else (4 if stage <= 6 else 5))
    am_low = (amulet_mode or "").strip().lower()
    soul_springs_eff = 50.0 if use_soul_springs else 0.0

    entries: list[gm.SkillBarEntry] = []
    sp_tot = 0
    for sk_name, sups, _ in sbar:
        if sk_name not in _ALLOW_EMPTY_SUPPORT_SKILLS:
            assert len(sups) >= 1, f"{name}: {sk_name} has EMPTY support list!"
        assert len(sups) <= max_sups_allowed, f"{name}: {sk_name} has {len(sups)} supports > cap {max_sups_allowed}!"
        sm = gm.get_gem_meta(sk_name, meta=_ALL_GEM_META)
        no_res_grant = bool(
            (am_low == "portent_blink" and sk_name == "Blink")
            or (
                am_low == "lament_herald"
                and sk_name in ("Herald of Ice", "Herald of Ash", "Herald of Thunder", "Herald of Blood")
            )
            or (am_low == "absent_coea" and sk_name == "Cast on Elemental Ailment")
            or (am_low == "absent_coc" and sk_name == "Cast on Critical")
        )
        n_blas_curses = sum(1 for sn in sups if sn in gm.BLASPHEMY_SOCKETABLE_CURSES) if sk_name == "Blasphemy" else 0
        base_res = 0 if no_res_grant else ((60 * n_blas_curses) if sk_name == "Blasphemy" else sm.reservation_spirit)
        host_add = sum(gm.get_gem_meta(sn, meta=_ALL_GEM_META).additional_reservation_spirit for sn in sups)
        if sk_name == "Ghost Dance" and stage >= 7:
            skill_res_eff_pct = 20.0 + float(all_skill_quality_bonus)
        elif sk_name == "Blasphemy" and stage >= 7:
            skill_res_eff_pct = (
                float(int((max(0, min(30, int(blasphemy_quality))) + all_skill_quality_bonus) * 0.5)) + soul_springs_eff
            )
        elif sk_name == "Cast on Elemental Ailment" and stage >= 7:
            # GGPK `Skills/act_int.lua:2541-2546`: +2%/Q Reservation Efficiency is `altQualityStats` (Gemling-only!).
            # Monk normal quality grants +0.75%/Q Energy only (0% Res Eff); Soul Springs Eternal adds +50% Meta Res Eff.
            skill_res_eff_pct = soul_springs_eff
        elif sk_name == "Cast on Critical" and stage >= 7:
            # GGPK `Skills/act_int.lua:2075-2077`: normal quality grants +0.5%/Q Res Eff (0% if item-granted Absent Amulet!).
            coc_q_eff = 0.0 if no_res_grant else float(int((20 + all_skill_quality_bonus) * 0.5))
            skill_res_eff_pct = coc_q_eff + soul_springs_eff
        else:
            skill_res_eff_pct = 0.0
        tot_res_eff_pct = skill_res_eff_pct + float(global_inc_res_eff_pct)
        res_mult = 0.90 if "Dialla's Desire" in sups else 1.0
        if base_res > 0:
            sp_tot += mech.host_spirit_reservation(base_res, extra=host_add, res_mult=res_mult, inc_eff=tot_res_eff_pct)
        else:
            sp_tot += host_add
        sup_lv_overrides: dict[str, int] = {}
        for sn in sups:
            um = gm.get_gem_meta(sn, meta=_ALL_GEM_META)
            if sk_name == "Blasphemy" and sn in gm.BLASPHEMY_SOCKETABLE_CURSES:
                c_cap = skill_level_cap(stage, sn, for_attr_req=False, utility_gem_lv_cap=utility_gem_lv_cap)
                c_lv = max_legal_gem_lv(sn, char_lv, tot_s, tot_d, tot_i, cap_override=c_cap)
                assert c_lv > 0, f"{name}: socketed curse {sn} in Blasphemy cannot meet Lv/Int reqs!"
                sup_lv_overrides[sn] = c_lv
                continue
            if sk_name in gm.TRIGGER_SPELL_META_HOSTS:
                if sn.strip().lower() in (gm.TRIGGERED_EXCLUDED_SUPPORTS | {"uhtred's constellation"}):
                    raise AssertionError(
                        f"{name}: {sn!r} is illegal on Meta/Triggered skill {sk_name!r} "
                        "(GGPK excludeSkillTypes: Triggered / Instant / Meta)!"
                    )
                if gm.is_triggerable_spell_gem(um):
                    s_cap = skill_level_cap(stage, sn, for_attr_req=False, utility_gem_lv_cap=utility_gem_lv_cap)
                    s_lv = max_legal_gem_lv(sn, char_lv, tot_s, tot_d, tot_i, cap_override=s_cap)
                    assert s_lv > 0, f"{name}: socketed spell {sn} in {sk_name} cannot meet Lv/Int reqs!"
                    sup_lv_overrides[sn] = s_lv
                    continue
            if um.tier is not None:
                assert um.tier <= max_st, f"{name}: {sn} on {sk_name} is Tier {um.tier} > {max_st}!"
            if um.req_level is not None:
                assert um.req_level <= char_lv, f"{name}: {sn} on {sk_name} requires Lv{um.req_level} > {char_lv}!"

        is_item_granted_skill = bool(
            no_res_grant
            or sk_name == "Batwing Brume"
            or (sk_name == "Lightning Bolt" and am_low == "choir_of_the_storm")
        )
        if sk_name == "Batwing Brume":
            glv = 18
        elif sk_name == "Lightning Bolt" and am_low == "choir_of_the_storm":
            glv = 13
        elif no_res_grant:
            glv = 14 if sk_name in ("Cast on Elemental Ailment", "Cast on Critical") else 18
        else:
            cap = skill_level_cap(
                stage,
                sk_name,
                for_attr_req=True,
                utility_gem_lv_cap=utility_gem_lv_cap,
                shroud_gem_lv_cap=shroud_gem_lv_cap,
                blink_level=blink_level,
            )
            glv = max_legal_gem_lv(sk_name, char_lv, tot_s, tot_d, tot_i, cap_override=cap)
        if sk_name == "Elemental Expression":
            assert glv <= 20, f"{name}: Elemental Expression Lv{glv} > 20!"
            q = 0
            assert int(ee_quality) == 0, (
                f"{name}: Elemental Expression tree grant must have quality=0, got {ee_quality}!"
            )
            is_asc_zero_q = True
        elif is_item_granted_skill:
            # PoB2 `CalcSetup.lua:2038`: item-granted skills always have 0% quality and exact granted level.
            q = 0
            is_asc_zero_q = True
        elif sk_name == "Blade of Night" and stage >= 7:
            q = int(bon_quality)
            assert 0 <= q <= 20, f"{name}: Blade of Night quality {q} outside [0, 20]!"
            is_asc_zero_q = False
        elif sk_name == "Archon of Chayula" and stage >= 7:
            # Ascendancy-granted skill (`Tree:54313`): forced 0% quality per `CalcSetup.lua:2032-2038` & `validators.py:661`.
            q = 0
            is_asc_zero_q = True
        elif sk_name == "Blink" and stage >= 7:
            q = max(0, min(30, int(blink_quality)))
            is_asc_zero_q = False
        elif sk_name == "Blasphemy" and stage >= 7:
            q = max(0, min(30, int(blasphemy_quality)))
            is_asc_zero_q = False
        else:
            is_asc_zero_q = sk_name in _ASC_ZERO_Q_SKILLS
            q = 0 if (is_asc_zero_q or sk_name == "Dagger Stab" or stage < 7) else 20
        entries.append(
            gm.SkillBarEntry(
                name=sk_name,
                supports=tuple(sups),
                level=glv,
                quality=q,
                enabled=True,
                is_ascendancy_granted=is_asc_zero_q,
                spirit_reservation_override=base_res if sk_name == "Blasphemy" else None,
                spirit_res_mult=res_mult,
                spirit_inc_eff=tot_res_eff_pct,
                no_reservation_grant=no_res_grant,
                support_level_overrides=sup_lv_overrides or None,
            )
        )

    errs = gm.validate_skill_bar_legality(
        entries,
        char_lv=char_lv,
        attrs=(tot_s, tot_d, tot_i),
        total_spirit=sp_cap,
        max_supports_per_host=max_sups_allowed,
        max_skill_slots=gm.BASE_SKILL_GEM_SLOTS,
        check_poe2db_compatibility=False,
        meta=_ALL_GEM_META,
    )
    assert not errs, f"{name} skill-bar legality failed: {errs}"
    assert sp_tot <= sp_cap, f"{name}: Spirit {sp_tot} > {sp_cap}!"

    sup_s, sup_d, sup_i = calc_global_support_reqs(sbar, stage)
    assert tot_s >= sup_s and tot_d >= sup_d and tot_i >= sup_i, (
        f"{name}: Global support pool fail! attrs={tot_s}/{tot_d}/{tot_i} < sups={sup_s}/{sup_d}/{sup_i}"
    )
    return sp_tot, (sup_s, sup_d, sup_i)


# ===== THIN RE-EXPORTS TO core.stage_export =====


def format_pob2_jewel(jewel: je.Jewel, geom: je.PassiveTreeGeometry | None = None) -> str:
    return se.format_pob2_jewel(jewel, geom=geom, rare_name_prefix="Invoker")


def format_build_jewel_note(jewel: je.Jewel, geom: je.PassiveTreeGeometry | None = None) -> tuple[str | None, str]:
    return se.format_build_jewel_note(jewel, geom=geom, rare_name_prefix="Invoker")


_LUCID_DREAMING_VARIANT_EFFECTS: dict[str, int] = {
    "purple": 664,
    "blue": 26283,
    "red": 56331,
}
_LUCID_DREAMING_CHOICE_NOTES: dict[str, str] = {
    "purple": "<rgb(190, 130, 255)>{Choice:} Choice of Power (all Flames of Chayula are Purple)",
    "blue": "<rgb(110, 195, 255)>{Choice:} Choice of Mind (all Flames of Chayula are Blue)",
    "red": "<rgb(255, 110, 110)>{Choice:} Choice of Flesh (all Flames of Chayula are Red)",
}
_ARCHON_CHAYULA_UNLOCK_NOTE: str = (
    "<rgb(255, 210, 100)>{Unlock:} Hidden node behind Herald/Chayula's Gift — complete Atlas Breach Hive Colony "
    "(Tul & Esh -> Breachlord Sac -> The Dreamer in Monastery of the Keepers)"
)


def _monk_stage_variant_overrides(
    asc_nodes: Sequence[str],
    lucid_flame: str | None = None,
) -> dict[str, int]:
    """Return Priority-1 `52395` (`Lucid Dreaming`) `<VariantOverride>` mapping whenever `52395` is allocated."""
    if "52395" not in {str(n) for n in asc_nodes}:
        return {}
    flame = str(lucid_flame or "purple").strip().lower()
    return {"52395": _LUCID_DREAMING_VARIANT_EFFECTS.get(flame, 664)}


def _monk_stage_asc_notes(
    asc_nodes: Sequence[str],
    lucid_flame: str | None = None,
) -> dict[str, str]:
    """Return `.build` passive notes for `52395` (`Lucid Dreaming` choice) and `34567` (`Archon of Chayula` unlock)."""
    asc_s = {str(n) for n in asc_nodes}
    notes: dict[str, str] = {}
    if "52395" in asc_s:
        flame = str(lucid_flame or "purple").strip().lower()
        notes["52395"] = _LUCID_DREAMING_CHOICE_NOTES.get(flame, _LUCID_DREAMING_CHOICE_NOTES["purple"])
    if "34567" in asc_s:
        notes["34567"] = _ARCHON_CHAYULA_UNLOCK_NOTE
    return notes


def build_stage_passives_with_jewels(
    reg_nodes: Sequence[str],
    asc_nodes: Sequence[str],
    travel_map: dict[str, str],
    custom_jewels: Sequence[je.Jewel],
    *,
    disconnected_nodes: Sequence[str] = (),
    ws1_nodes: Sequence[str] = (),
    ws2_nodes: Sequence[str] = (),
    asc_notes: Mapping[str | int, str] | None = None,
    geom: je.PassiveTreeGeometry | None = None,
) -> list[dict]:
    return se.build_stage_passives_with_jewels(
        reg_nodes,
        asc_nodes,
        travel_map,
        custom_jewels,
        disconnected_nodes=disconnected_nodes,
        ws1_nodes=ws1_nodes,
        ws2_nodes=ws2_nodes,
        asc_notes=asc_notes,
        rare_name_prefix="Invoker",
        geom=geom,
    )


def format_pob_item(it) -> str:
    lines = [f"Rarity: {it.rarity.upper()}", it.name, it.base_name]
    if it.quality > 0:
        lines.append(f"Quality: {it.quality}")
    if it.augments:
        lines.append("Sockets: " + " ".join(["S"] * len(it.augments)))
    lines.append(f"Item Level: {it.ilvl}")
    if getattr(it, "implicit_lines_override", None) is not None:
        imps: list[str] = list(it.implicit_lines_override)
    else:
        base_def = im.BASES.get(it.base_name)
        imps = list(base_def.implicit_lines) if (base_def and base_def.implicit_lines) else []
    if it.anoint_name:
        imps.append(f"Allocates {it.anoint_name}")
    lines.append(f"Implicits: {len(imps)}")
    lines.extend(imps)
    trailing_flags: list[str] = []
    for ln in it.all_explicit_lines():
        if ln.strip() in ("Corrupted", "Sanctified"):
            if ln.strip() not in trailing_flags:
                trailing_flags.append(ln.strip())
            continue
        if ln.startswith("Mageblood "):
            eff = ln.split(":", 1)[1].strip() if ":" in ln else ln
            if eff.startswith("+") and "increased" in eff:
                eff = eff[1:]
            lines.append(eff)
        else:
            lines.append(ln)
    _invoker_extra_augments = {
        "Legacy of Trampletoe": "Deal 10% of Overkill damage to enemies within 2 metres of the enemy killed",
    }
    for aug_name in it.augments or []:
        aug_def = im.AUGMENTS.get(aug_name)
        if aug_def is not None:
            lines.append(f"{{crafted}}{aug_def.text}")
        elif aug_name in _invoker_extra_augments:
            lines.append(f"{{crafted}}{_invoker_extra_augments[aug_name]}")
        else:
            raise AssertionError(f"Missing AUGMENTS entry for {aug_name}!")
    lines.extend(trailing_flags)
    return "\n".join(lines)


_restore_pob2_quest_multiline_entities = cc_core.restore_pob2_quest_multiline_entities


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
    """Emit self-validated multi-stage PoB2 XML via ``core.stage_export.build_pob2_xml_with_weapon_sets``."""
    co, cd, cr, cs = res_chase["offense"], res_chase["defenses"], res_chase["res"], res_chase["sustain"]
    player_stats = {
        "TotalDPS": co["sustained_boss_dps"],
        "CombinedDPS": co["ecl_burst_dps"],
        "FullDPS": co["sustained_boss_dps"],
        "Life": cd["life"],
        "EnergyShield": cd["es"],
        "Mana": cs["mana"],
        "ManaUnreserved": cs["mana"],
        "Evasion": cd["ev_wd3"],
        "Armour": cd.get("armour", 0),
        "PhysicalMaximumHitTaken": cd["phys_mh_static"],
        "FireMaximumHitTaken": cd["ele_mh"],
        "ColdMaximumHitTaken": cd["ele_mh"],
        "LightningMaximumHitTaken": cd["ele_mh"],
        "ChaosMaximumHitTaken": cd["chaos_mh"],
        "FireResist": cr["fire"],
        "ColdResist": cr["cold"],
        "LightningResist": cr["light"],
        "ChaosResist": cr["chaos"],
    }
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

    _ch_raw_pre = res_chase.get("asc_nodes") or (stages_data[-1].get("asc_nodes") if stages_data else ())
    chase_asc_key_pre = (
        v7sim.normalize_monk_ascendancy(res_chase.get("ascendancy"))
        if res_chase.get("ascendancy")
        else v7sim.infer_ascendancy_from_nodes(_ch_raw_pre, res_chase.get("asc_overrides"))
    )
    _act2_asc_nodes = next((x["asc_nodes"] for x in stages_data if int(x["stage"]) >= 2 and x.get("asc_nodes")), ())
    _empty_stage_asc_fallback = (
        v7sim.infer_ascendancy_from_nodes(_act2_asc_nodes) if _act2_asc_nodes else chase_asc_key_pre
    )

    def _stage_asc_brand(asc_key: str) -> str:
        return "Invoker Dagger" if asc_key == "invoker" else f"{v7sim.MONK_ASCENDANCIES[asc_key]['name']} Dagger"

    pob_stages: list[se.PobStageSpec] = []
    for sd in stages_data:
        s = sd["stage"]
        skills_specs: list[se.PobSkillSpec] = []
        sd_am_low = str(sd.get("amulet_mode") or "").strip().lower()
        sbar_names_xml = {name for name, _, _ in sd["sbar"]}
        for sk_name, sups, _ in sd["sbar"]:
            is_enabled = True
            sk_lbl = sk_name
            is_no_res_grant = bool(
                (sd_am_low == "portent_blink" and sk_name == "Blink")
                or (
                    sd_am_low == "lament_herald"
                    and sk_name in ("Herald of Ice", "Herald of Ash", "Herald of Thunder", "Herald of Blood")
                )
                or (sd_am_low == "absent_coea" and sk_name == "Cast on Elemental Ailment")
                or (sd_am_low == "absent_coc" and sk_name == "Cast on Critical")
            )
            if sk_name == "Batwing Brume":
                glv = 18
                q = 0
            elif sk_name == "Lightning Bolt" and sd_am_low == "choir_of_the_storm":
                glv = 13
                q = 0
            elif str(
                sd.get("body_mode_override") or sd.get("body_mode") or ""
            ).strip().lower() == "coming_calamity" and sk_name in (
                "Herald of Ice",
                "Herald of Thunder",
                "Herald of Ash",
            ):
                glv = 14
                q = 0
            elif is_no_res_grant:
                glv = 14 if sk_name in ("Cast on Elemental Ailment", "Cast on Critical") else 18
                q = 0
            else:
                cap = skill_level_cap(
                    s,
                    sk_name,
                    utility_gem_lv_cap=sd.get("utility_gem_lv_cap"),
                    shroud_gem_lv_cap=sd.get("shroud_gem_lv_cap"),
                    blink_level=sd.get("blink_level"),
                )
                glv = max_legal_gem_lv(sk_name, sd["char_lv"], *sd["attrs"], cap_override=cap)
                if sk_name == "Elemental Expression":
                    q = 0
                elif sk_name == "Blade of Night" and s >= 7:
                    q = int(sd.get("bon_quality", 20))
                elif sk_name == "Archon of Chayula" and s >= 7:
                    q = 0
                elif sk_name == "Blink" and s >= 7:
                    q = max(0, min(30, int(sd.get("blink_quality", 20))))
                elif sk_name == "Blasphemy" and s >= 7:
                    q = max(0, min(30, int(sd.get("blasphemy_quality", 20))))
                    if sd.get("use_blasphemy_curse"):
                        _c_lbl = (
                            "Despair"
                            if str(sd.get("blasphemy_curse") or "despair").lower() == "despair"
                            else "Elemental Weakness"
                        )
                        sk_lbl = f"Blasphemy (socket {_c_lbl})"
                elif s < 7 or sk_name in _ASC_ZERO_Q_SKILLS or sk_name == "Dagger Stab":
                    q = 0
                else:
                    q = 20
            sup_lv_ov: dict[str, int] = {}
            sup_q_ov: dict[str, int] = {}
            if sk_name == "Blasphemy":
                for sn in sups:
                    if sn in gm.BLASPHEMY_SOCKETABLE_CURSES:
                        c_cap = skill_level_cap(s, sn, utility_gem_lv_cap=sd.get("utility_gem_lv_cap"))
                        sup_lv_ov[sn] = max_legal_gem_lv(sn, sd["char_lv"], *sd["attrs"], cap_override=c_cap)
                        sup_q_ov[sn] = 20 if s >= 7 else 0
            elif sk_name in gm.TRIGGER_SPELL_META_HOSTS:
                for sn in sups:
                    if sn in _ALL_GEM_META and gm.is_triggerable_spell_gem(_ALL_GEM_META[sn]):
                        s_cap = skill_level_cap(s, sn, utility_gem_lv_cap=sd.get("utility_gem_lv_cap"))
                        sup_lv_ov[sn] = max_legal_gem_lv(sn, sd["char_lv"], *sd["attrs"], cap_override=s_cap)
                        sup_q_ov[sn] = 20 if s >= 7 else 0
            ws_bind = _skill_weapon_sets(
                s,
                sk_name,
                sups,
                sbar_names_xml,
                has_ws_split=bool(sd.get("ws1_nodes")),
            )
            skills_specs.append(
                se.PobSkillSpec(
                    name=sk_name,
                    level=glv,
                    quality=q,
                    supports=tuple(sups),
                    enabled=is_enabled,
                    label=sk_lbl,
                    weapon_sets=ws_bind,
                    support_level=1,
                    support_quality=0,
                    support_level_overrides=sup_lv_ov or None,
                    support_quality_overrides=sup_q_ov or None,
                )
            )

        items_by_slot: dict[str, str] = {}
        custom_jewels: Sequence[je.Jewel] = sd.get("custom_jewels") or ()
        ilist = {7: early_items, 8: mid_items, 9: late_items, 10: chase_items}.get(s)
        if ilist is not None:
            for it in ilist:
                if not it.slot.startswith("Jewel") and it.slot in slot_map:
                    items_by_slot[slot_map[it.slot]] = format_pob_item(it)
            if not custom_jewels:
                jewel_items = [it for it in ilist if it.slot.startswith("Jewel")]
                alloc_js = sorted([n for n in sd["reg_nodes"] if n in v10.JEWEL_NODES], key=int)
                for jw_it, nid in zip(jewel_items, alloc_js):
                    items_by_slot[f"Jewel {nid}"] = format_pob_item(jw_it)
        if s <= 6:
            c_items_s = sd.get("campaign_items")
            c_flask_s = sd.get("campaign_flask")
            if c_items_s:
                for it in c_items_s:
                    if not it.slot.startswith("Jewel") and it.slot in slot_map:
                        items_by_slot[slot_map[it.slot]] = format_pob_item(it)
                l_base = str((c_flask_s or {}).get("life_base") or "Medium Life Flask")
                m_base = str((c_flask_s or {}).get("mana_base") or "Medium Mana Flask")
            else:
                d_name, d_base, d_ilvl, d_imps, d_mods = CAMPAIGN_XML_DAGGERS[s]
                d_txt = "\n".join(
                    ["Rarity: RARE", d_name, d_base, f"Item Level: {d_ilvl}", f"Implicits: {len(d_imps)}"]
                    + d_imps
                    + d_mods
                )
                items_by_slot["Weapon 1"] = d_txt
                items_by_slot["Weapon 2"] = d_txt
                for acc_slot, acc_name, acc_base, acc_ilvl, acc_imps, acc_mods in CAMPAIGN_XML_ACCESSORIES.get(s, ()):
                    items_by_slot[acc_slot] = "\n".join(
                        ["Rarity: RARE", acc_name, acc_base, f"Item Level: {acc_ilvl}", f"Implicits: {len(acc_imps)}"]
                        + acc_imps
                        + acc_mods
                    )
                l_base, m_base = "Medium Life Flask", "Medium Mana Flask"
            _fl_ilv = min(int(sd["char_lv"]), int(rp.CAMPAIGN_ACT_MAX_AREA_LEVEL[s]))
            f_defs = [
                ("MAGIC", f"Act {s} {l_base}", l_base, [f"Item Level: {_fl_ilv}", "Implicits: 0"]),
                ("MAGIC", f"Act {s} {m_base}", m_base, [f"Item Level: {_fl_ilv}", "Implicits: 0"]),
            ]
        elif s == 7 or not bool(sd.get("use_lavianga", s >= 8)):
            f_defs = [
                (
                    "MAGIC",
                    "Seething Ultimate Life Flask",
                    "Ultimate Life Flask",
                    [
                        "Quality: 20",
                        "Item Level: 75",
                        "Implicits: 0",
                        "50% reduced Amount Recovered",
                        "Instant Recovery",
                    ],
                ),
                (
                    "MAGIC",
                    "Abundant Ultimate Mana Flask of the Sylvan",
                    "Ultimate Mana Flask",
                    [
                        "Quality: 20",
                        "Item Level: 75",
                        "Implicits: 0",
                        "60% increased Amount Recovered",
                        "Gains 0.25 Charges per Second",
                    ],
                ),
            ]
        else:
            _sd_is_ci = any(v10.RAW_NODES.get(str(n), {}).get("name") == "Chaos Inoculation" for n in sd["reg_nodes"])
            f_defs = [
                (
                    (
                        "NORMAL",
                        "Unused Life Flask (Chaos Inoculation)",
                        "Ultimate Life Flask",
                        [
                            "Quality: 0",
                            "Item Level: 75",
                            "Implicits: 0",
                        ],
                    )
                    if _sd_is_ci
                    else (
                        "MAGIC",
                        "Seething Ultimate Life Flask",
                        "Ultimate Life Flask",
                        [
                            "Quality: 20",
                            "Item Level: 75",
                            "Implicits: 0",
                            "50% reduced Amount Recovered",
                            "Instant Recovery",
                        ],
                    )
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
            items_by_slot[f"Flask {fidx}"] = "\n".join([f"Rarity: {frar}", fname, fbase] + fmods)

        # Equip GGPK-verified Charms matching Act 2 Kabala Clan Relic (+1 Charm Slot) & Belt slots (`Data/Bases/flask.lua`).
        _m_ch_q = 20 if s >= 7 else 0
        _m_ch_ilv = max(
            12,
            min(int(sd["char_lv"]), int(rp.CAMPAIGN_ACT_MAX_AREA_LEVEL[s])) if s <= 6 else int(sd["char_lv"]),
        )
        if int(sd["char_lv"]) >= 12:
            items_by_slot["Charm 1"] = (
                f"Rarity: NORMAL\nThawing Charm\nThawing Charm\nQuality: {_m_ch_q}\nItem Level: {_m_ch_ilv}\n"
                "Implicits: 1\nUsed when you become Frozen"
            )
        _belt_txt_m = items_by_slot.get("Belt", "")
        _m_belt_cs = re.search(r"Has\s+(\d+)\s+Charm\s+Slot", _belt_txt_m, re.IGNORECASE)
        _m_total_cs = (int(_m_belt_cs.group(1)) if _m_belt_cs else 1) + (1 if s >= 2 else 0)
        if _m_total_cs >= 2 and int(sd["char_lv"]) >= 8:
            items_by_slot["Charm 2"] = (
                f"Rarity: NORMAL\nStone Charm\nStone Charm\nQuality: {_m_ch_q}\nItem Level: {_m_ch_ilv}\n"
                "Implicits: 1\nUsed when you become Stunned"
            )
        if _m_total_cs >= 3 and int(sd["char_lv"]) >= 32:
            items_by_slot["Charm 3"] = (
                f"Rarity: NORMAL\nGrounding Charm\nGrounding Charm\nQuality: {_m_ch_q}\nItem Level: {_m_ch_ilv}\n"
                "Implicits: 1\nUsed when you become Shocked"
            )

        # Hard parity guard: EVERY stage 1–10 must export all 10 non-weapon slots + dual weapons (never drop Helmet/Rings!)
        req_xml_slots = (
            "Helmet",
            "Body Armour",
            "Gloves",
            "Boots",
            "Amulet",
            "Ring 1",
            "Ring 2",
            "Belt",
            "Flask 1",
            "Flask 2",
        )
        ws1_s = list(sd.get("ws1_nodes") or ())
        ws2_s = list(sd.get("ws2_nodes") or ())
        if (
            ws1_s
            and "Weapon 1" in items_by_slot
            and "Weapon 2" in items_by_slot
            and "Weapon 1 Swap" not in items_by_slot
            and "Weapon 2 Swap" not in items_by_slot
        ):
            # PoE2 1.0+ Weapon Locking: lock the EXACT same dual daggers to Set I & Set II (0 extra currency cost!).
            items_by_slot["Weapon 1 Swap"] = items_by_slot["Weapon 1"]
            items_by_slot["Weapon 2 Swap"] = items_by_slot["Weapon 2"]
        missing_slots = [sl for sl in req_xml_slots if sl not in items_by_slot]
        has_ws1 = "Weapon 1" in items_by_slot and "Weapon 2" in items_by_slot
        has_ws2 = "Weapon 1 Swap" in items_by_slot and "Weapon 2 Swap" in items_by_slot
        if not (has_ws1 or has_ws2):
            missing_slots.extend(["Weapon 1", "Weapon 2"])
        if missing_slots:
            raise RuntimeError(f"Stage {s} ({sd['name']}) XML export missing required slots: {missing_slots}")

        disc_s = sd.get("disconnected_nodes") or ()
        all_reg_union = set(sd["reg_nodes"]) | set(ws1_s) | set(ws2_s)
        all_nodes = sorted(all_reg_union | set(disc_s) | set(sd["asc_nodes"]), key=int)
        reg_total = len(set(sd["reg_nodes"]) | set(disc_s))
        _st_asc_key = (
            v7sim.infer_ascendancy_from_nodes(sd["asc_nodes"]) if sd["asc_nodes"] else _empty_stage_asc_fallback
        )
        _st_asc_id = int(v7sim.MONK_ASCENDANCIES[_st_asc_key]["ascend_class_id"])
        _st_title_name = (
            sd["name"]
            if _st_asc_key == "invoker"
            else sd["name"].replace("Invoker Dagger", _stage_asc_brand(_st_asc_key), 1)
        )
        pob_stages.append(
            se.PobStageSpec(
                title=f"{_st_title_name} (Lv{sd['char_lv']}, {reg_total} pts)",
                char_level=sd["char_lv"],
                class_id=10,
                ascend_class_id=_st_asc_id,
                nodes=all_nodes,
                skills=skills_specs,
                travel_map={n: sd["travel_map"][n] for n in all_reg_union if n in v10.ATTR_NODES},
                ws1_nodes=ws1_s,
                ws2_nodes=ws2_s,
                items_by_slot=items_by_slot,
                jewels=tuple(custom_jewels),
                variant_overrides=_monk_stage_variant_overrides(sd["asc_nodes"], sd.get("lucid_flame")),
                # Open on Weapon Set II when Shadow Assault (main socket group) is bound to Set II (split or Rigwald).
                # A Set-II-only utility such as Belmund's Bane's Batwing Brume must not open PoB2 on a set attacks skip.
                use_second_weapon_set=any(
                    sk.weapon_sets == frozenset({2}) and sk.name in ("Shadow Assault", "Blade of Night", "Dagger Stab")
                    for sk in skills_specs
                ),
            )
        )

    ver = build_version or _get_build_version()
    chase_asc_raw = res_chase.get("asc_nodes") or (stages_data[-1].get("asc_nodes") if stages_data else ())
    chase_asc_key = (
        v7sim.normalize_monk_ascendancy(res_chase.get("ascendancy"))
        if res_chase.get("ascendancy")
        else v7sim.infer_ascendancy_from_nodes(chase_asc_raw, res_chase.get("asc_overrides"))
    )
    chase_asc_name = str(v7sim.MONK_ASCENDANCIES[chase_asc_key]["name"])
    chase_brand = _stage_asc_brand(chase_asc_key)
    karui_chase = str(res_chase.get("karui_lesson") or "kaom").lower()
    cc_export = v7sim.normalize_campaign_choices(res_chase.get("campaign_choices"), karui_lesson=karui_chase)
    a2_note = format_campaign_quest_guide_line(2, cc_export)
    a3_note = format_campaign_quest_guide_line(3, cc_export)
    a4_note = format_campaign_quest_guide_line(4, cc_export)
    note_lines: list[str] = [
        f"PoE2 1.0 {chase_brand} v{ver}",
        "All 10 PoB2 Specs, SkillSets & ItemSets match Invoker_Dagger_*.build 1-to-1.",
        "",
        "=== Campaign Quest Rewards ===",
        "- Act 1: King in the Mists (+30 Spirit)",
        f"- Act 2: Clan Relic ({a2_note})",
        f"- Act 3: Venom Draught ({a3_note}) + Ignagduk (+30 Spirit)",
        f"- Act 4: {a4_note}",
        "- Act 5: Mysterious Vial (+5% max Life) + Gemcrust Skull (+40 Spirit -> 100 Quest Spirit)",
        "",
        "=== Core Controls & Transitions ===",
        "- Clear & Rares: Shroud -> Blade of Night (Acts 1–Mid) or Whirling Blades (Late–Chase) for packs; hold Shadow Assault to melt surviving rares & bosses.",
        "- Shroud: Keep at Lv1 across all 10 stages (Act 1 -> Chase) — stop leveling for Mana. If Shroud is on CD, keep attacking; Stealth pauses cooldowns so never idle in Stealth.",
        "- Boss Cadence (Late & Chase): Open with Batwing Brume on Set II (Chase), spin Blade Vortex, tap Blade of Night (Engulfed in Darkness), hold Shroud at 75+ Glory, cast Eclipse at 100 Glory with >= 15 Darkness, and hold Shadow Assault.",
        "- Transitions: Coherent Acolyte of Chayula across all 10 stages (zero Ascendancy respecs). Buy Late CI gear (Original Sin, Coward's Legacy, high-ES gear, Lavianga's Spirits) before Late respec, and Mageblood + Belmund's Bane + Chase jewels before Chase respec.",
        "- Chase Controls: Set I = Hexed Blades (Shadow Assault, Blade of Night, Whirling Blades, Blade Vortex); Set II = Belmund's Bane (Batwing Brume). Lavianga's Spirits is passive (cannot be pressed); collect Mana Remnants if Mana dips.",
        "- Charms: Thawing (Freeze) + Stone (Stun) from Act 2 onward (+ Grounding Shock Charm on 3-slot Late & Chase).",
        "",
        "=== Per-Stage Guide ===",
    ]
    for sd in stages_data:
        s_num = int(sd["stage"])
        st_title = f"{sd['name']} (Lv{sd['char_lv']})"
        st_asc_set = {str(n) for n in (sd.get("asc_nodes") or ())}
        st_asc_txt = " + ".join(_describe_selected_ascendancy(st_asc_set)) if st_asc_set else "None (0 pts)"
        sk_names_st = [sk for sk, _, _ in sd["sbar"]]
        auras_st = _format_aura_summary(set(sk_names_st), compact=False)
        if s_num <= 6:
            c_items_n = sd.get("campaign_items") or ()
            mh_c = next((it for it in c_items_n if it.slot == "Weapon1"), None)
            dag_b = mh_c.base_name if mh_c is not None else CAMPAIGN_XML_DAGGERS[s_num][1]
            c_style = (
                "Elemental"
                if (
                    mh_c is not None
                    and any(
                        k in ln.lower()
                        for ln in mh_c.all_explicit_lines()
                        for k in ("fire damage", "cold damage", "lightning damage")
                    )
                )
                else ("Physical" if mh_c is not None else ("Physical" if s_num <= 3 else "Elemental"))
            )
            note_lines.append(f"- {st_title}: {c_style} {dag_b} | Asc: {st_asc_txt} | Spirit: {auras_st}")
        else:
            st_items = {7: early_items, 8: mid_items, 9: late_items, 10: chase_items}[s_num]
            mh_it = next((it for it in st_items if it.slot == "Weapon1"), None)
            oh_it = next((it for it in st_items if it.slot == "Offhand1"), None)
            wep_desc = (
                f"{mh_it.base_name}s"
                if (mh_it and oh_it and mh_it.base_name == oh_it.base_name)
                else (f"{mh_it.base_name}/{oh_it.base_name}" if (mh_it and oh_it) else "Dual Daggers")
            )
            if any(it.name == "Belmund's Bane" for it in st_items):
                wep_desc += " + Set II Belmund's Bane"
            s_uses_lav = bool(sd.get("use_lavianga", s_num >= 8))
            mana_desc = "Lavianga's Spirits" if s_uses_lav else "Mana Regen + Backup Flask"
            am_it = next((it for it in st_items if it.slot == "Amulet1"), None)
            an_desc = f" | Anoint: {am_it.anoint_name}" if (am_it and am_it.anoint_name) else ""
            note_lines.append(
                f"- {st_title}: {wep_desc} | Asc: {st_asc_txt} | Mana: {mana_desc}{an_desc} | Spirit: {auras_st}"
            )
    notes = "\n".join(note_lines)
    xml_text = se.build_pob2_xml_with_weapon_sets(
        pob_stages,
        class_name="Monk",
        ascend_class_name=chase_asc_name,
        player_stats=player_stats,
        notes=notes,
        active_stage_index=len(pob_stages),
        resistance_penalty=-60,
        gem_meta_map=_ALL_GEM_META,
        validate=True,
    )
    # Encode PoE2 1.0 Choice Campaign Rewards via PoB2's native `<Input name="quest..." string="..."/>` inputs
    # (`Data/QuestRewards.lua`, `Modules/ConfigOptions.lua:68-107`). Non-choice quests (+100 Spirit, +20 Life,
    # +5% max Life, +5% max Mana, +10% Ele Res) are ALREADY enabled by default in PoB2 (`defaultState = true`)
    # so emitting them in `customMods` would double-count them!
    quest_inputs = format_campaign_choices_pob2_inputs(cc_export)
    root_el = ET.fromstring(xml_text)
    # Override campaign rare jewel placeholder `Item Level: 80` to <= min(char_lv, CAMPAIGN_ACT_MAX_AREA_LEVEL[act])!
    stage_lv_by_iset = {
        str(i): min(int(sd["char_lv"]), int(rp.CAMPAIGN_ACT_MAX_AREA_LEVEL[int(sd["stage"])]))
        for i, sd in enumerate(stages_data, 1)
        if int(sd["stage"]) <= 6
    }
    item_el_by_id = {el.attrib.get("id"): el for el in root_el.findall("./Items/Item")}
    skill_set_by_id = {el.attrib.get("id"): el for el in root_el.findall("./Skills/SkillSet")}
    _grant_re = re.compile(r"^Grants Skill:\s*Level\s+\d+\s+(.+?)\s*$")
    for iset_el in root_el.findall("./Items/ItemSet"):
        iset_id = iset_el.attrib.get("id")
        # Rigwald's Ferocity puts Shadow Assault on Set II. The shared
        # skills on Set I use that same pair, so reference the existing IDs.
        if iset_id == "10":
            slots = {sl.attrib["name"]: sl.attrib["itemId"] for sl in iset_el.findall("Slot")}
            hands = ("Weapon 1", "Weapon 2")
            if all(hand not in slots and f"{hand} Swap" in slots for hand in hands):
                for hand in hands:
                    ET.SubElement(iset_el, "Slot", name=hand, itemId=slots[f"{hand} Swap"])
        # Bind item-granted skills (e.g. Belmund's Bane -> Batwing Brume in Weapon 1 Swap) to PoB2's exact
        # `source="Item:<id>:<Name>, <Base>"` and `slot="<Slot>"` attributes (`CalcSetup.lua:1962`,
        # `SkillsTab.lua:1911`) so PoB2 merges their support links into the item-granted group instead of
        # counting them as a 10th manual skill gem group (`gemGroupCountWarning`).
        sset_el = skill_set_by_id.get(iset_id)
        if sset_el is not None:
            granted_by_skill: dict[str, tuple[str, str]] = {}
            for slot_el in iset_el.findall("Slot"):
                sl_name = str(slot_el.attrib.get("name") or "")
                it_id = str(slot_el.attrib.get("itemId") or "")
                it_el = item_el_by_id.get(it_id)
                if it_el is None or not it_el.text:
                    continue
                it_lines = [ln.strip() for ln in it_el.text.splitlines() if ln.strip()]
                if len(it_lines) < 3 or not it_lines[0].startswith("Rarity:"):
                    continue
                mod_src = f"Item:{it_id}:{it_lines[1]}, {it_lines[2]}"
                for ln in it_lines[3:]:
                    m_gr = _grant_re.match(ln)
                    if m_gr:
                        granted_by_skill[m_gr.group(1).strip()] = (mod_src, sl_name)
            if granted_by_skill:
                for sk_el in sset_el.findall("Skill"):
                    if sk_el.attrib.get("source"):
                        continue
                    g_el = sk_el.find("Gem")
                    if g_el is None:
                        continue
                    g_name = str(g_el.attrib.get("nameSpec") or "").strip()
                    if g_name in granted_by_skill:
                        sk_el.attrib["source"], sk_el.attrib["slot"] = granted_by_skill[g_name]
            # Bind ascendancy-tree-granted skills (GGPK `tree.lua:90060`: `34817` grants Herald of Chayula,
            # `50098` grants Into the Breach, `34567` grants Archon of Chayula) to `source="Tree:<nodeId>"`
            # so PoB2 merges their support links instead of creating duplicate skill groups!
            _tree_granted_sources = {
                "Herald of Chayula": "Tree:34817",
                "Into the Breach": "Tree:50098",
                "Archon of Chayula": "Tree:34567",
            }
            for sk_el in sset_el.findall("Skill"):
                if sk_el.attrib.get("source"):
                    continue
                g_el = sk_el.find("Gem")
                if g_el is None:
                    continue
                g_name = str(g_el.attrib.get("nameSpec") or "").strip()
                if g_name in _tree_granted_sources:
                    sk_el.attrib["source"] = _tree_granted_sources[g_name]
        if iset_id not in stage_lv_by_iset:
            continue
        c_lv = stage_lv_by_iset[iset_id]
        for slot_el in iset_el.findall("Slot"):
            if not str(slot_el.attrib.get("name") or "").startswith("Jewel "):
                continue
            j_el = item_el_by_id.get(slot_el.attrib.get("itemId"))
            if j_el is not None and j_el.text and "Rarity: RARE" in j_el.text and "Item Level: 80" in j_el.text:
                j_el.text = j_el.text.replace("Item Level: 80", f"Item Level: {c_lv}", 1)
    cfg_set = root_el.find("./Config/ConfigSet")
    if cfg_set is not None:
        existing_inputs = {el.attrib.get("name"): el for el in cfg_set.findall("Input")}
        for q_name, q_val in quest_inputs:
            if q_name in existing_inputs:
                existing_inputs[q_name].attrib["string"] = q_val
            else:
                ET.SubElement(cfg_set, "Input", name=q_name, string=q_val)
    ET.indent(root_el, space="  ")
    xml_out = _restore_pob2_quest_multiline_entities(ET.tostring(root_el, encoding="unicode"))
    xml_errs = val.validate_pob_xml_export(xml_out, max_skill_slots=gm.BASE_SKILL_GEM_SLOTS)
    assert not xml_errs, f"PoB2 XML validation failed after native Quest config injection: {xml_errs}"
    return xml_out


def _verify_ascendancy_connected(asc_stages: Mapping[object, Sequence[str]] | None = None) -> None:
    raw_adj: dict[str, set[str]] = {}
    for _u, _n in v10.RAW_NODES.items():
        for _v in (_n.get("in") or []) + (_n.get("out") or []):
            raw_adj.setdefault(_u, set()).add(_v)
            raw_adj.setdefault(_v, set()).add(_u)
    stages_map = ASC_STAGES if asc_stages is None else asc_stages
    for ak, anods in stages_map.items():
        if anods:
            aset = {str(n) for n in anods}
            asc_cls = v7sim.infer_ascendancy_from_nodes(aset)
            root_id = str(v7sim.MONK_ASCENDANCIES[asc_cls]["root"])
            vis_a = {root_id}
            dq_a = deque([root_id])
            while dq_a:
                u = dq_a.popleft()
                for v in raw_adj.get(u, ()):
                    if v in aset and v not in vis_a:
                        vis_a.add(v)
                        dq_a.append(v)
            assert vis_a == aset, f"Disconnected Ascendancy stage {ak}: missing {aset - vis_a}"


def _extract_endgame_stage_kwargs(r_opt: dict, tier_name: str, vcfg: dict) -> dict:
    """Resolve all Endgame stage configuration parameters consistently across travel planning, item build, and sim replay."""
    is_early_t = tier_name == "early"
    am_mode = r_opt.get("amulet_mode")
    if am_mode is not None:
        eff_am = str(am_mode).strip().lower()
        use_sol = eff_am == "solar"
    elif r_opt.get("use_solar_amulet") is not None:
        use_sol = bool(r_opt["use_solar_amulet"])
        eff_am = "solar" if use_sol else ("amber" if is_early_t else "hinekora")
    else:
        use_sol = bool(vcfg.get("use_solar_amulet", False))
        eff_am = "solar" if use_sol else ("amber" if is_early_t else "hinekora")
    w_style = str(r_opt.get("weapon_style") or vcfg.get("weapon_style") or "triple_ele")
    raw_sa_sups = r_opt.get("supports_list") or r_opt.get("sa_supports_override")
    sa_sups = list(raw_sa_sups) if raw_sa_sups else None
    sup_key = str(r_opt.get("supports") or "")
    sa_override = (
        sa_sups
        if (
            sa_sups is not None
            and (
                sup_key not in v7sim.V7_SUPPORT_PROFILES
                or tier_name not in v7sim.V7_SUPPORT_PROFILES[sup_key]["tiers"]
                or set(sa_sups) != set(v7sim.V7_SUPPORT_PROFILES[sup_key]["supports"])
            )
        )
        else None
    )
    has_rigwald = bool(
        (sa_sups is not None and "Rigwald's Ferocity" in sa_sups)
        or (
            sa_sups is None
            and sup_key in v7sim.V7_SUPPORT_PROFILES
            and v7sim.V7_SUPPORT_PROFILES[sup_key].get("rigwald2")
        )
    )
    sp_dict = r_opt.get("spirit") or {}
    cl_tier = r_opt.get("clarity_tier")
    if cl_tier is None and "clarity_tier" in sp_dict:
        cl_tier = sp_dict["clarity_tier"]
    elif cl_tier is None and "clarity2" in sp_dict:
        cl_tier = 2 if sp_dict["clarity2"] else 0
    return {
        "amulet_mode": eff_am,
        "use_solar_amulet": use_sol,
        "weapon_style": w_style,
        "weapon_base": r_opt.get("weapon_base"),
        "oh_weapon_base": r_opt.get("oh_weapon_base"),
        "is_ci": bool(
            r_opt.get("is_ci")
            or (r_opt.get("defenses") or {}).get("chaos_inoculation")
            or "56349" in {str(n) for n in (r_opt.get("nodes") or ())}
            or "56349" in {str(n) for n in (r_opt.get("disconnected_nodes") or ())}
        ),
        "ring_polcirkeln": bool(r_opt.get("ring_polcirkeln", False)),
        "gear_suffix_profile": str(r_opt.get("gear_suffix_profile") or "balanced"),
        "rune_profile": str(r_opt.get("rune_profile") or "default"),
        "mageblood_preset": str(r_opt.get("mageblood_preset") or "crit_res"),
        "special_variant": r_opt.get("special_variant"),
        "special_variant_removed_affix_index": r_opt.get("special_variant_removed_affix_index"),
        "extra_spirit_buff": str(r_opt.get("extra_spirit_buff") or "none"),
        "herald_mode": str(r_opt.get("herald_mode") or sp_dict.get("herald_mode") or "ice"),
        "use_wind_dancer": bool(r_opt.get("use_wind_dancer", sp_dict.get("use_wind_dancer", True))),
        "use_ghost_dance": bool(r_opt.get("use_ghost_dance", sp_dict.get("use_ghost_dance", True))),
        "clarity_tier": int(cl_tier) if cl_tier is not None else None,
        "precision_tier": int(r_opt.get("precision_tier", sp_dict.get("precision_tier", 0))),
        "use_her_decl": r_opt["use_her_decl"] if r_opt.get("use_her_decl") is not None else sp_dict.get("her_decl"),
        "use_cloak": r_opt["use_cloak"] if r_opt.get("use_cloak") is not None else sp_dict.get("cloak"),
        "utility_supports": r_opt.get("utility_supports"),
        "sa_supports_override": sa_override,
        "use_weapon_set_2": (tier_name == "chase" and has_rigwald),
        "ws1_nodes": tuple(str(n) for n in (r_opt.get("weapon_set_1_nodes") or ())),
        "ws2_nodes": tuple(str(n) for n in (r_opt.get("weapon_set_2_nodes") or ())),
        "use_lavianga": (not is_early_t) if r_opt.get("use_lavianga") is None else bool(r_opt.get("use_lavianga")),
        "utility_gem_lv_cap": r_opt.get("utility_gem_lv_cap"),
        "shroud_gem_lv_cap": r_opt.get("shroud_gem_lv_cap"),
        "clear_skill_mode": str(
            r_opt.get("clear_skill_mode") or (r_opt.get("clearing") or {}).get("clear_skill_mode") or "shadow_assault"
        )
        .strip()
        .lower(),
        "bon_supports_override": (
            list(r_opt["bon_supports_override"])
            if r_opt.get("bon_supports_override")
            else (
                list(r_opt["bon_supports"])
                if r_opt.get("bon_supports")
                else (
                    list((r_opt.get("clearing") or {}).get("clear_supports"))
                    if (
                        str((r_opt.get("clearing") or {}).get("clear_skill_mode") or "").strip().lower()
                        == "blade_of_night"
                        and (r_opt.get("clearing") or {}).get("clear_supports")
                    )
                    else None
                )
            )
        ),
        "bon_quality": int(r_opt.get("bon_quality", (r_opt.get("clearing") or {}).get("bon_quality", 20))),
        "wb_supports_override": (
            list(r_opt["wb_supports_override"])
            if r_opt.get("wb_supports_override")
            else (list(r_opt["wb_supports"]) if r_opt.get("wb_supports") else None)
        ),
        "hoc_supports_override": (
            list(r_opt["hoc_supports_override"])
            if r_opt.get("hoc_supports_override")
            else (list(r_opt["hoc_supports"]) if r_opt.get("hoc_supports") else None)
        ),
        "ascendancy": v7sim.normalize_monk_ascendancy(r_opt.get("ascendancy"))
        if r_opt.get("ascendancy")
        else v7sim.infer_ascendancy_from_nodes(r_opt.get("asc_nodes"), r_opt.get("asc_overrides")),
        "asc_nodes_override": [str(n) for n in r_opt["asc_nodes"]] if r_opt.get("asc_nodes") else None,
        "belt_cowards_legacy": bool(r_opt.get("belt_cowards_legacy", False)),
        "fists_preset": v7it.resolve_effective_fists_preset(
            r_opt.get("fists_preset"),
            asc_nodes=r_opt.get("asc_nodes"),
            asc_overrides=r_opt.get("asc_overrides"),
        ),
        "use_jagged_edge": bool(r_opt.get("use_jagged_edge", False)),
        "use_rune_of_renown": r_opt.get("use_rune_of_renown"),
        "use_despair": bool(r_opt.get("use_despair", False)),
        "use_blink": bool(r_opt.get("use_blink", False)),
        "blink_level": (
            int(r_opt["blink_level"])
            if r_opt.get("blink_level") is not None and int(r_opt["blink_level"]) >= 8
            else None
        ),
        "blink_quality": int(r_opt.get("blink_quality", 20)),
        "blink_support_mode": str(r_opt.get("blink_support_mode") or "none"),
        "use_blasphemy_curse": bool(r_opt.get("use_blasphemy_curse", False)),
        "blasphemy_curse": r_opt.get("blasphemy_curse"),
        "blasphemy_quality": int(r_opt.get("blasphemy_quality", 20)),
        "body_mode_override": r_opt.get("body_mode_override") or r_opt.get("body_mode"),
        "helm_mode_override": r_opt.get("helm_mode_override") or r_opt.get("helm_mode"),
        "boots_mode": str(r_opt.get("boots_mode") or "rare"),
        "belt_mode": str(r_opt.get("belt_mode") or "default"),
        "ring_original_sin": bool(r_opt.get("ring_original_sin", False)),
        "ring_blackflame": bool(r_opt.get("ring_blackflame", False)),
        "use_belmunds_bane": bool(r_opt.get("use_belmunds_bane", False)),
        "meta_trigger_mode": str(r_opt.get("meta_trigger_mode") or "none"),
        "meta_comet_supports": r_opt.get("meta_comet_supports"),
        "use_volatile_shades": bool(r_opt.get("use_volatile_shades", False)),
        "use_frozen_spite": bool(r_opt.get("use_frozen_spite", False)),
        "lucid_flame": str(r_opt.get("lucid_flame") or "purple"),
        "threads_of_chaos": str(r_opt.get("threads_of_chaos") or "none"),
        "archon_quality": 0,
        "itb_supports": list(r_opt["itb_supports"]) if r_opt.get("itb_supports") else None,
        "archon_supports": list(r_opt["archon_supports"]) if r_opt.get("archon_supports") else None,
        "use_withering_presence": bool(r_opt.get("use_withering_presence", False)),
        "withering_presence_prolonged": bool(r_opt.get("withering_presence_prolonged", False)),
        "use_mana_remnants": bool(r_opt.get("use_mana_remnants", sp_dict.get("use_mana_remnants", False))),
        "mana_remnants_supports": (
            list(r_opt["mana_remnants_supports"]) if r_opt.get("mana_remnants_supports") else None
        ),
        "boss_skill_mode": str(r_opt.get("boss_skill_mode") or "shadow_assault"),
        "use_wb_glory_battery": bool(r_opt.get("use_wb_glory_battery", False)),
        "use_blade_vortex": bool(r_opt.get("use_blade_vortex", False)),
        "use_hoc_decay_support": bool(r_opt.get("use_hoc_decay_support", True)),
        "use_hoc_wrath": bool(r_opt.get("use_hoc_wrath", True)),
        "use_ethereal_knives": bool(r_opt.get("use_ethereal_knives", False)),
        "use_shadow_extraction": bool(r_opt.get("use_shadow_extraction", False)),
        "use_hollow_form": bool(r_opt.get("use_hollow_form", False)),
        "campaign_choices": r_opt.get("campaign_choices"),
        "runic_meridians": bool(
            "39552" in {str(n) for n in (r_opt.get("asc_nodes") or ())}
            or (r_opt.get("asc_overrides") or {}).get("martial_runic_meridians")
        ),
    }


@lru_cache(maxsize=256)
def _travel_gear(tier: str, *, custom_jewels: bool, **kwargs) -> tuple[tuple, int, tuple[int, int, int]]:
    """Cache only the read-only loadout used by travel planning, never exported gear."""
    items = tuple(v7it.build_v7_dagger_loadout(tier, **kwargs))
    src = [it for it in items if not it.slot.startswith("Jewel")] if custom_jewels else items
    a = dit.aggregate_dagger_loadout(src)
    g = a["global"]
    spirit = 100 + int(a["body_local_evasion"] // 20) + int(a["body_local_es"] // 8)
    return items, spirit, (int(g.get("str", 0)), int(g.get("dex", 0)), int(g.get("int", 0)))


def _align_campaign_endgame_travel_maps(
    stages_nodes: dict[int, list[str]],
    camp_reqs: dict[int, tuple[int, int, int]],
    camp_gear_attrs: dict[int, tuple[int, int, int]],
    stage_meta: dict[int, tuple],
    opt_by_stage: dict[int, dict],
    items_by_stage: dict[int, list],
    custom_jewels_by_stage: dict[int, list[je.Jewel]],
    disc_nodes_by_stage: dict[int, list[str]],
    *,
    anoint_by_stage: dict[int, str | None] | None = None,
    camp6_asc_nodes: Sequence[str] | None = None,
    campaign_choices: mech.CampaignChoices | Mapping[str, str] | None = None,
    check_pool_floor: bool = True,
) -> dict[int, dict[str, str]]:
    """Plan 10-stage travel maps (Acts 1-6 + Early/Mid/Late/Chase) with backward zero-flip alignment."""
    eff_camp_gear_attrs = dict(camp_gear_attrs)
    if campaign_choices is not None:
        cc = v7sim.normalize_campaign_choices(campaign_choices)
        tat_s = 5 if cc.tattoo_ngamahu == "str" else 0
        tat_d = 5 if cc.tattoo_tawhoa == "dex" else 0
        tat_i = 5 if cc.tattoo_tasalio == "int" else 0
        if tat_s or tat_d or tat_i:
            for s_i in (4, 5, 6):
                gs, gd, gi = eff_camp_gear_attrs[s_i]
                eff_camp_gear_attrs[s_i] = (gs + tat_s, gd + tat_d, gi + tat_i)
    travel_map_camp = _plan_campaign_travel(stages_nodes, camp_reqs, eff_camp_gear_attrs)
    endgame_maps = _plan_endgame_travel_maps(
        travel_map_camp,
        stages_nodes,
        stage_meta,
        opt_by_stage,
        items_by_stage,
        custom_jewels_by_stage,
        disc_nodes_by_stage,
        anoint_by_stage=anoint_by_stage,
        camp6_asc_nodes=camp6_asc_nodes,
        campaign_choices=campaign_choices,
    )

    def _camp_map_legal(cand_camp: dict[str, str]) -> bool:
        for s_i in range(1, 7):
            ns = stages_nodes[s_i]
            rs, rd, ri = camp_reqs[s_i]
            gs, gd, gi = eff_camp_gear_attrs[s_i]
            s_tot = v10.BASE_STR + gs + sum(int(v10.NODE_STATS[n].get("str", 0)) for n in ns)
            d_tot = v10.BASE_DEX + gd + sum(int(v10.NODE_STATS[n].get("dex", 0)) for n in ns)
            i_tot = v10.BASE_INT + gi + sum(int(v10.NODE_STATS[n].get("int", 0)) for n in ns)
            for n in ns:
                a = cand_camp.get(n)
                if a == "str":
                    s_tot += 5
                elif a == "dex":
                    d_tot += 5
                elif a == "int":
                    i_tot += 5
            if s_tot < rs or d_tot < rd or i_tot < ri:
                return False
        return True

    def _early_mid_flips(c_map: dict[str, str], e_maps: dict[int, dict[str, str]]) -> int:
        f67 = sum(1 for n in (c_map.keys() & e_maps[7].keys()) if c_map[n] != e_maps[7][n])
        f78 = sum(1 for n in (e_maps[7].keys() & e_maps[8].keys()) if e_maps[7][n] != e_maps[8][n])
        return f67 + f78

    cur_flips = _early_mid_flips(travel_map_camp, endgame_maps)
    if cur_flips > 0:
        shared_67 = sorted(travel_map_camp.keys() & endgame_maps[7].keys(), key=int)
        # Fast path: try aligning all differing shared Act 6 -> Early nodes in ONE shot first!
        flips_all = [n for n in shared_67 if travel_map_camp[n] != endgame_maps[7][n]]
        if flips_all:
            bulk_camp = dict(travel_map_camp)
            for fn in flips_all:
                bulk_camp[fn] = endgame_maps[7][fn]
            if _camp_map_legal(bulk_camp):
                try:
                    bulk_end = _plan_endgame_travel_maps(
                        bulk_camp,
                        stages_nodes,
                        stage_meta,
                        opt_by_stage,
                        items_by_stage,
                        custom_jewels_by_stage,
                        disc_nodes_by_stage,
                        anoint_by_stage=anoint_by_stage,
                        camp6_asc_nodes=camp6_asc_nodes,
                        campaign_choices=campaign_choices,
                    )
                    bulk_flips = _early_mid_flips(bulk_camp, bulk_end)
                    if bulk_flips < cur_flips:
                        travel_map_camp = bulk_camp
                        endgame_maps = bulk_end
                        cur_flips = bulk_flips
                except AssertionError:
                    pass
        for _ in range(cur_flips):
            if cur_flips == 0:
                break
            flips_67 = [n for n in shared_67 if travel_map_camp[n] != endgame_maps[7][n]]
            if not flips_67:
                break
            improved = False
            for flip_n in flips_67:
                want_attr = endgame_maps[7][flip_n]
                cand_nodes = (
                    [flip_n]
                    + [
                        n
                        for n in reversed(shared_67)
                        if n != flip_n and travel_map_camp[n] == "int" and travel_map_camp[n] != want_attr
                    ][:3]
                    + [n for n in reversed(shared_67) if n != flip_n and travel_map_camp[n] not in ("int", want_attr)][
                        :2
                    ]
                )
                for cn in cand_nodes:
                    cand_camp = dict(travel_map_camp)
                    cand_camp[cn] = want_attr
                    if not _camp_map_legal(cand_camp):
                        continue
                    try:
                        cand_end = _plan_endgame_travel_maps(
                            cand_camp,
                            stages_nodes,
                            stage_meta,
                            opt_by_stage,
                            items_by_stage,
                            custom_jewels_by_stage,
                            disc_nodes_by_stage,
                            anoint_by_stage=anoint_by_stage,
                            camp6_asc_nodes=camp6_asc_nodes,
                            campaign_choices=campaign_choices,
                        )
                    except AssertionError:
                        continue
                    new_flips = _early_mid_flips(cand_camp, cand_end)
                    if new_flips < cur_flips:
                        travel_map_camp = cand_camp
                        endgame_maps = cand_end
                        cur_flips = new_flips
                        improved = True
                        break
                if improved:
                    break
            if not improved or cur_flips == 0:
                break

    travel_maps: dict[int, dict[str, str]] = {s: travel_map_camp for s in range(1, 7)}
    travel_maps.update(endgame_maps)
    return travel_maps


def _fill_ws1_travel_nodes_in_maps(
    travel_maps: dict[int, dict[str, str]],
    stages_nodes: Mapping[int, Sequence[str]],
    ws1_by_stage: Mapping[int, Sequence[str]],
    ws2_by_stage: Mapping[int, Sequence[str]],
    *,
    stage_reqs: Mapping[int, tuple[int, int, int]] | None = None,
    stage_gear_attrs: Mapping[int, tuple[int, int, int]] | None = None,
    asc_by_stage: Mapping[int, Sequence[str]] | None = None,
    custom_jewels_by_stage: Mapping[int, Sequence[je.Jewel]] | None = None,
    disc_nodes_by_stage: Mapping[int, Sequence[str]] | None = None,
    anoint_by_stage: Mapping[int, str] | None = None,
    campaign_choices: mech.CampaignChoices | None = None,
) -> dict[int, dict[str, str]]:
    """Assign legal Str/Dex/Int choices to any travel attribute nodes inside `ws1_nodes` across all 10 stages.

    Shared travel nodes retain their exact `travel_maps[s]` assignment (0 extra respecs); WS1-exclusive
    travel nodes are greedily allocated to satisfy Set I attribute requirements first, then Dex/Int.
    """
    out: dict[int, dict[str, str]] = {s: dict(tm) for s, tm in travel_maps.items()}
    for s in range(1, 11):
        w1 = [str(n) for n in (ws1_by_stage.get(s) or ())]
        w2 = {str(n) for n in (ws2_by_stage.get(s) or ())}
        if not w1:
            continue
        tm = out[s]
        ws1_attr_nodes = [n for n in sorted(w1, key=int) if n in v10.ATTR_NODES]
        if not ws1_attr_nodes:
            continue
        # Preserve prior stage's WS1 travel choice if already allocated in stage s-1 (0 respec across Acts 2..6!).
        prev_tm = out.get(s - 1) if s > 1 else None
        prev_w1 = {str(n) for n in (ws1_by_stage.get(s - 1) or ())} if s > 1 else set()
        ws1_eff = sorted((set(stages_nodes[s]) - w2) | set(w1), key=int)
        for nid in ws1_attr_nodes:
            if nid in prev_w1 and prev_tm and nid in prev_tm:
                tm[nid] = prev_tm[nid]
            elif nid not in tm:
                tm[nid] = "dex"
        if stage_reqs is not None and s in stage_reqs and stage_gear_attrs is not None and s in stage_gear_attrs:
            req_s, req_d, req_i = stage_reqs[s]
            g_attrs = stage_gear_attrs[s]
            asc_s = (asc_by_stage or {}).get(s, ())
            jws_s = (custom_jewels_by_stage or {}).get(s)
            disc_s = (disc_nodes_by_stage or {}).get(s)
            an_s = (anoint_by_stage or {}).get(s) if s >= 7 else None
            # Only flip newly introduced WS1 travel nodes (never touch shared or inherited prev_w1 nodes!)
            free_ws1_attr = [n for n in ws1_attr_nodes if n not in prev_w1]
            for _ in range(len(free_ws1_attr) * 2 + 4):
                cs, cd, ci = calc_stage_attrs(
                    ws1_eff,
                    tm,
                    g_attrs,
                    asc_nodes=asc_s,
                    custom_jewels=jws_s,
                    disconnected_nodes=disc_s,
                    amulet_anoint=an_s,
                    campaign_choices=campaign_choices,
                    stage_num=s,
                )
                deficits = [("str", req_s - cs), ("dex", req_d - cd), ("int", req_i - ci)]
                worst_attr, worst_def = max(deficits, key=lambda kv: kv[1])
                if worst_def <= 0:
                    break
                # Pick a free WS1 travel node currently giving an attribute with the highest surplus
                surplus = {"str": cs - req_s, "dex": cd - req_d, "int": ci - req_i}
                cand_n = max(
                    (n for n in free_ws1_attr if tm.get(n) != worst_attr),
                    key=lambda n: surplus.get(tm.get(n, "dex"), 0),
                    default=None,
                )
                if cand_n is None:
                    break
                tm[cand_n] = worst_attr
    return out


def plan_10stage_travel_maps_for_results(v8_all: dict) -> dict[int, dict[str, str]]:
    """Compute the exact 10-stage travel maps (Acts 1–6 + Early/Mid/Late/Chase) for a ``v8_2_nested`` payload.

    Shared between ``optimizer.optimize_full_v10_pack`` and ``builder.main`` so saved metrics and exported
    stage trees use the exact same final travel allocation with zero Early/Endgame drift.
    """
    camp_nodes = {int(k): sorted(v, key=int) for k, v in v8_all["campaign_nodes"].items()}
    camp_stage_meta = v8_all.get("campaign_stage_meta") or {}
    opt_by_stage = {7: v8_all["early"], 8: v8_all["mid"], 9: v8_all["late"], 10: v8_all["chase"]}
    stages_nodes: dict[int, list[str]] = {s: camp_nodes[s] for s in range(1, 7)}
    for st_i, r_opt in opt_by_stage.items():
        stages_nodes[st_i] = sorted(r_opt.get("jewel_base_nodes", r_opt["nodes"]), key=int)

    anoint_by_stage: dict[int, str] = {
        st_i: str(r_opt.get("amulet_anoint") or "Celestial Concoction") for st_i, r_opt in opt_by_stage.items()
    }

    items_by_stage: dict[int, list] = {}
    custom_jewels_by_stage: dict[int, list[je.Jewel]] = {}
    disc_nodes_by_stage: dict[int, list[str]] = {}
    stage_meta = dict(STAGE_META)
    for st_i, tier_name in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
        r_opt = opt_by_stage[st_i]
        vk = str(r_opt.get("variant") or ("v8_ele_early" if tier_name == "early" else "v8_ele_honed"))
        vcfg = v7sim.V7_VARIANTS.get(vk, v7sim.V7_VARIANTS["v8_ele_honed"])
        kw = _extract_endgame_stage_kwargs(r_opt, tier_name, vcfg)
        is_early_t = tier_name == "early"
        ilist, spirit, attrs = _travel_gear(
            tier_name,
            custom_jewels=bool(r_opt.get("jewel_loadout")),
            body_mode=kw.get("body_mode_override") or ("rare_garb" if is_early_t else vcfg["body_mode"]),
            helm_mode=kw.get("helm_mode_override") or ("rare_tiara" if is_early_t else vcfg["helm_mode"]),
            use_hinekora=(kw["amulet_mode"] == "hinekora"),
            anoint_name=anoint_by_stage[st_i],
            weapon_style=kw["weapon_style"],
            use_solar_amulet=kw["use_solar_amulet"],
            weapon_base=kw["weapon_base"],
            oh_weapon_base=kw.get("oh_weapon_base"),
            is_ci=bool(kw.get("is_ci", False)),
            ring_polcirkeln=bool(kw.get("ring_polcirkeln", False)),
            ring_original_sin=bool(kw.get("ring_original_sin", False)),
            ring_blackflame=bool(kw.get("ring_blackflame", False)),
            gear_suffix_profile=kw["gear_suffix_profile"],
            amulet_mode=kw["amulet_mode"],
            boots_mode=kw.get("boots_mode", "rare"),
            belt_mode=kw.get("belt_mode", "default"),
            use_belmunds_bane=bool(kw.get("use_belmunds_bane", False)),
            rune_profile=kw["rune_profile"],
            mageblood_preset=kw["mageblood_preset"],
            use_weapon_set_2=kw["use_weapon_set_2"],
            special_variant=kw["special_variant"],
            special_variant_removed_affix_index=kw["special_variant_removed_affix_index"],
            belt_cowards_legacy=bool(kw.get("belt_cowards_legacy", False)),
            fists_preset=kw.get("fists_preset"),
            use_rune_of_renown=kw.get("use_rune_of_renown"),
            runic_meridians=bool(kw.get("runic_meridians", False)),
            herald_mode=str(kw.get("herald_mode") or "ice"),
        )
        items_by_stage[st_i] = list(ilist)
        if r_opt.get("jewel_loadout"):
            custom_jewels_by_stage[st_i] = [v7sim.deserialize_jewel(d) for d in r_opt["jewel_loadout"]]
            disc_nodes_by_stage[st_i] = sorted((str(n) for n in r_opt.get("disconnected_nodes", ())), key=int)
        t_row = list(stage_meta[st_i])
        t_row[5] = spirit
        t_row[6] = attrs
        stage_meta[st_i] = tuple(t_row)

    camp_reqs, camp_gear_attrs = compute_campaign_stage_reqs_and_gear(camp_stage_meta)
    camp6_asc_for_plan = (camp_stage_meta.get("6") or {}).get("asc_nodes")
    pack_cc = resolve_pack_campaign_choices(v8_all)
    tmaps_out = _align_campaign_endgame_travel_maps(
        stages_nodes,
        camp_reqs,
        camp_gear_attrs,
        stage_meta,
        opt_by_stage,
        items_by_stage,
        custom_jewels_by_stage,
        disc_nodes_by_stage,
        anoint_by_stage=anoint_by_stage,
        camp6_asc_nodes=camp6_asc_for_plan,
        campaign_choices=pack_cc,
    )
    ws1_map: dict[int, list[str]] = {
        s: sorted((str(n) for n in ((camp_stage_meta.get(str(s)) or {}).get("weapon_set_1_nodes") or ())), key=int)
        for s in range(1, 7)
    }
    ws2_map: dict[int, list[str]] = {
        s: sorted((str(n) for n in ((camp_stage_meta.get(str(s)) or {}).get("weapon_set_2_nodes") or ())), key=int)
        for s in range(1, 7)
    }
    for st_i, r_opt in opt_by_stage.items():
        ws1_map[st_i] = sorted((str(n) for n in (r_opt.get("weapon_set_1_nodes") or ())), key=int)
        ws2_map[st_i] = sorted((str(n) for n in (r_opt.get("weapon_set_2_nodes") or ())), key=int)
    if any(ws1_map.values()):
        stage_reqs_all: dict[int, tuple[int, int, int]] = dict(camp_reqs)
        stage_gattrs_all: dict[int, tuple[int, int, int]] = dict(camp_gear_attrs)
        asc_all: dict[int, list[str]] = {
            s: list((camp_stage_meta.get(str(s)) or {}).get("asc_nodes") or ()) for s in range(1, 7)
        }
        for st_i, r_opt in opt_by_stage.items():
            ra = r_opt.get("attrs") or {}
            stage_reqs_all[st_i] = (int(ra.get("req_s", 0)), int(ra.get("req_d", 0)), int(ra.get("req_i", 0)))
            stage_gattrs_all[st_i] = stage_meta[st_i][6]
            asc_all[st_i] = list(r_opt.get("asc_nodes") or ())
        tmaps_out = _fill_ws1_travel_nodes_in_maps(
            tmaps_out,
            stages_nodes,
            ws1_map,
            ws2_map,
            stage_reqs=stage_reqs_all,
            stage_gear_attrs=stage_gattrs_all,
            asc_by_stage=asc_all,
            custom_jewels_by_stage=custom_jewels_by_stage,
            disc_nodes_by_stage=disc_nodes_by_stage,
            anoint_by_stage=anoint_by_stage,
            campaign_choices=pack_cc,
        )
    return tmaps_out


@lru_cache(maxsize=2048)
def _cached_v7_dagger_loadout_for_budget(
    t: str,
    body_mode: str,
    helm_mode: str,
    use_solar_amulet: bool,
    amulet_mode: str | None,
    boots_mode: str,
    belt_mode: str,
    use_belmunds_bane: bool,
    weapon_base: str | None,
    oh_weapon_base: str | None,
    is_ci: bool,
    ring_polcirkeln: bool,
    ring_original_sin: bool,
    ring_blackflame: bool,
    weapon_style: str,
    gear_suffix_profile: str,
    rune_profile: str,
    mageblood_preset: str,
    special_variant: str | None,
    special_variant_removed_affix_index: int | None,
    belt_cowards_legacy: bool,
    fists_preset: str | None,
    use_rune_of_renown: bool | None,
    runic_meridians: bool,
    herald_mode: str,
) -> tuple[im.LiteralItem, ...]:
    """Read-only cached loadout builder for whole-build budget audits (eliminates redundant item regex/affix builds)."""
    return tuple(
        v7it.build_v7_dagger_loadout(
            t,
            body_mode=body_mode,
            helm_mode=helm_mode,
            use_solar_amulet=use_solar_amulet,
            amulet_mode=amulet_mode,
            boots_mode=boots_mode,
            belt_mode=belt_mode,
            use_belmunds_bane=use_belmunds_bane,
            weapon_base=weapon_base,
            oh_weapon_base=oh_weapon_base,
            is_ci=is_ci,
            ring_polcirkeln=ring_polcirkeln,
            ring_original_sin=ring_original_sin,
            ring_blackflame=ring_blackflame,
            weapon_style=weapon_style,
            gear_suffix_profile=gear_suffix_profile,
            rune_profile=rune_profile,
            mageblood_preset=mageblood_preset,
            special_variant=special_variant,
            special_variant_removed_affix_index=special_variant_removed_affix_index,
            belt_cowards_legacy=belt_cowards_legacy,
            fists_preset=fists_preset,
            use_rune_of_renown=use_rune_of_renown,
            runic_meridians=runic_meridians,
            herald_mode=herald_mode,
        )
    )


def audit_stage_budget_from_record(
    tier: str,
    rec: dict,
    *,
    travel_map: dict[str, str] | None = None,
    res_stage: dict | None = None,
    shopping_ceilings_override: Mapping[str, float] | None = None,
) -> dict:
    """Run ``inv_budget.audit_stage_whole_build_budget`` on an endgame stage record with exact exported items/gems/levels."""
    t = tier.strip().lower()
    st_i = {"early": 7, "mid": 8, "late": 9, "chase": 10}[t]
    char_lv = {"early": 75, "mid": 85, "late": 92, "chase": 97}[t]
    vk = str(rec.get("variant") or ("v8_ele_early" if t == "early" else "v8_ele_honed"))
    vcfg = v7sim.V7_VARIANTS.get(vk, v7sim.V7_VARIANTS["v8_ele_honed"])
    kw = _extract_endgame_stage_kwargs(rec, t, vcfg)
    jws = [v7sim.deserialize_jewel(j) for j in (rec.get("jewel_loadout") or ())]
    anoint = rec.get("amulet_anoint")
    items = _cached_v7_dagger_loadout_for_budget(
        t,
        str(kw.get("body_mode_override") or ("rare_garb" if t == "early" else vcfg["body_mode"])),
        str(kw.get("helm_mode_override") or ("rare_tiara" if t == "early" else vcfg["helm_mode"])),
        bool(kw["use_solar_amulet"]),
        kw["amulet_mode"],
        str(kw.get("boots_mode", "rare")),
        str(kw.get("belt_mode", "default")),
        bool(kw.get("use_belmunds_bane", False)),
        kw["weapon_base"],
        kw.get("oh_weapon_base"),
        bool(kw.get("is_ci", False)),
        bool(kw.get("ring_polcirkeln", False)),
        bool(kw.get("ring_original_sin", False)),
        bool(kw.get("ring_blackflame", False)),
        str(kw["weapon_style"]),
        str(kw["gear_suffix_profile"]),
        str(kw["rune_profile"]),
        str(kw["mageblood_preset"]),
        kw["special_variant"],
        kw["special_variant_removed_affix_index"],
        bool(kw.get("belt_cowards_legacy", False)),
        kw.get("fists_preset"),
        kw.get("use_rune_of_renown"),
        bool(kw.get("runic_meridians", False)),
        str(kw.get("herald_mode") or "ice"),
    )
    r_ev = res_stage
    if r_ev is None or "supports_list" not in r_ev or "spirit" not in r_ev:
        nodes = sorted(rec.get("jewel_base_nodes", rec["nodes"]), key=int)
        disc = sorted(rec.get("disconnected_nodes", ()), key=int)
        sup_k = str(rec.get("supports") or ("v7_early_eff2" if t == "early" else "v7_mid_eff2"))
        r_ev = v7sim.eval_v7_build(
            nodes,
            variant_key=vk,
            tier=t,
            sup_key=sup_k
            if sup_k in v7sim.V7_SUPPORT_PROFILES
            else ("v7_early_eff2" if t == "early" else "v7_mid_eff2"),
            detailed=True,
            lavianga_roll_pct=75.0,
            enforce_pool_floor=False,
            travel_map=travel_map,
            jewel_loadout=jws,
            disconnected_nodes=disc,
            amulet_anoint=anoint,
            karui_lesson=str(rec.get("karui_lesson", "kaom")),
            campaign_choices=rec.get("campaign_choices"),
            asc_overrides=rec.get("asc_overrides"),
            use_solar_amulet=kw["use_solar_amulet"],
            amulet_mode=kw["amulet_mode"],
            ee_support_profile=rec.get("ee_support_profile"),
            ee_quality=int(rec.get("ee_quality", 0)),
            weapon_base=kw["weapon_base"],
            oh_weapon_base=kw.get("oh_weapon_base"),
            ring_polcirkeln=bool(kw.get("ring_polcirkeln", False)),
            weapon_style=kw["weapon_style"],
            extra_spirit_buff=kw["extra_spirit_buff"],
            gear_suffix_profile=kw["gear_suffix_profile"],
            rune_profile=kw["rune_profile"],
            mageblood_preset=kw["mageblood_preset"],
            special_variant=kw["special_variant"],
            special_variant_removed_affix_index=kw["special_variant_removed_affix_index"],
            herald_mode=kw["herald_mode"],
            use_wind_dancer=kw["use_wind_dancer"],
            use_ghost_dance=kw["use_ghost_dance"],
            clarity_tier=kw["clarity_tier"],
            precision_tier=kw["precision_tier"],
            use_her_decl=kw["use_her_decl"],
            use_cloak=kw["use_cloak"],
            utility_supports=kw["utility_supports"],
            sa_supports_override=kw["sa_supports_override"],
            use_lavianga=kw["use_lavianga"],
            utility_gem_lv_cap=kw["utility_gem_lv_cap"],
            shroud_gem_lv_cap=kw.get("shroud_gem_lv_cap"),
            clear_skill_mode=kw["clear_skill_mode"],
            bon_supports_override=kw["bon_supports_override"],
            bon_quality=kw["bon_quality"],
            wb_supports_override=kw.get("wb_supports_override"),
            hoc_supports_override=kw.get("hoc_supports_override"),
            ascendancy=kw.get("ascendancy"),
            asc_nodes_override=kw.get("asc_nodes_override"),
            belt_cowards_legacy=bool(kw.get("belt_cowards_legacy", False)),
            fists_preset=kw.get("fists_preset"),
            use_jagged_edge=bool(kw.get("use_jagged_edge", False)),
            use_rune_of_renown=kw.get("use_rune_of_renown"),
            use_despair=bool(kw.get("use_despair", False)),
            use_blink=bool(kw.get("use_blink", False)),
            blink_level=kw.get("blink_level"),
            blink_quality=int(kw.get("blink_quality", 20)),
            blink_support_mode=str(kw.get("blink_support_mode") or "none"),  # type: ignore[arg-type]
            use_blasphemy_curse=bool(kw.get("use_blasphemy_curse", False)),
            blasphemy_curse=kw.get("blasphemy_curse"),
            blasphemy_quality=int(kw.get("blasphemy_quality", 20)),
            body_mode_override=kw.get("body_mode_override"),
            helm_mode_override=kw.get("helm_mode_override"),
            boots_mode=str(kw.get("boots_mode") or "rare"),
            belt_mode=str(kw.get("belt_mode") or "default"),
            ring_original_sin=bool(kw.get("ring_original_sin", False)),
            ring_blackflame=bool(kw.get("ring_blackflame", False)),
            use_belmunds_bane=bool(kw.get("use_belmunds_bane", False)),
            meta_trigger_mode=str(kw.get("meta_trigger_mode") or "none"),  # type: ignore[arg-type]
            meta_comet_supports=kw.get("meta_comet_supports"),
            use_volatile_shades=bool(kw.get("use_volatile_shades", False)),
            use_frozen_spite=bool(kw.get("use_frozen_spite", False)),
            lucid_flame=str(kw.get("lucid_flame") or "purple"),  # type: ignore[arg-type]
            threads_of_chaos=str(kw.get("threads_of_chaos") or "none"),  # type: ignore[arg-type]
            archon_quality=0,
            itb_supports=kw.get("itb_supports"),
            archon_supports=kw.get("archon_supports"),
            use_withering_presence=bool(kw.get("use_withering_presence", False)),
            withering_presence_prolonged=bool(kw.get("withering_presence_prolonged", False)),
            use_mana_remnants=bool(kw.get("use_mana_remnants", False)),
            mana_remnants_supports=kw.get("mana_remnants_supports"),
            boss_skill_mode=str(kw.get("boss_skill_mode") or "shadow_assault"),
            use_wb_glory_battery=bool(kw.get("use_wb_glory_battery", False)),
            use_blade_vortex=bool(kw.get("use_blade_vortex", False)),
            use_hoc_decay_support=bool(kw.get("use_hoc_decay_support", True)),
            use_hoc_wrath=bool(kw.get("use_hoc_wrath", True)),
            use_ethereal_knives=bool(kw.get("use_ethereal_knives", False)),
            use_shadow_extraction=bool(kw.get("use_shadow_extraction", False)),
            use_hollow_form=bool(kw.get("use_hollow_form", False)),
            ws1_nodes=tuple(str(n) for n in (rec.get("weapon_set_1_nodes") or ())),
            ws2_nodes=tuple(str(n) for n in (rec.get("weapon_set_2_nodes") or ())),
        )
    sbar = stage_skill_bar(st_i, res_stage=r_ev)
    attrs_d = (r_ev or {}).get("attrs") or {}
    attrs = (
        int(attrs_d.get("str", 120)),
        int(attrs_d.get("dex", 260)),
        int(attrs_d.get("int", 260)),
    )
    sk_lvs: dict[str, int] = {}
    sk_qs: dict[str, int] = {}
    for sk_name, _sups, _ in sbar:
        cap_i = skill_level_cap(
            st_i,
            sk_name,
            utility_gem_lv_cap=kw["utility_gem_lv_cap"],
            shroud_gem_lv_cap=kw.get("shroud_gem_lv_cap"),
            blink_level=kw.get("blink_level"),
        )
        sk_lvs[sk_name] = max_legal_gem_lv(sk_name, char_lv, *attrs, cap_override=cap_i)
        if sk_name == "Elemental Expression":
            sk_qs[sk_name] = 0
        elif sk_name == "Blade of Night":
            sk_qs[sk_name] = int(kw["bon_quality"]) if kw["clear_skill_mode"] == "blade_of_night" else 0
        elif sk_name == "Archon of Chayula":
            sk_qs[sk_name] = 0
        elif sk_name == "Blink":
            sk_qs[sk_name] = max(0, min(30, int(kw.get("blink_quality", 20))))
        elif sk_name == "Blasphemy":
            sk_qs[sk_name] = max(0, min(30, int(kw.get("blasphemy_quality", 20))))
            for sn in _sups:
                if sn in gm.BLASPHEMY_SOCKETABLE_CURSES:
                    c_cap = skill_level_cap(st_i, sn, utility_gem_lv_cap=kw["utility_gem_lv_cap"])
                    sk_lvs[sn] = max_legal_gem_lv(sn, char_lv, *attrs, cap_override=c_cap)
                    sk_qs[sn] = 20
        elif sk_name in gm.TRIGGER_SPELL_META_HOSTS:
            sk_qs[sk_name] = 20
            for sn in _sups:
                if sn in _ALL_GEM_META and gm.is_triggerable_spell_gem(_ALL_GEM_META[sn]):
                    s_cap = skill_level_cap(st_i, sn, utility_gem_lv_cap=kw["utility_gem_lv_cap"])
                    sk_lvs[sn] = max_legal_gem_lv(sn, char_lv, *attrs, cap_override=s_cap)
                    sk_qs[sn] = 20
        elif sk_name in _ASC_ZERO_Q_SKILLS or sk_name == "Dagger Stab":
            sk_qs[sk_name] = 0
        else:
            sk_qs[sk_name] = 20
    return inv_budget.audit_stage_whole_build_budget(
        t,
        items=items,
        jewels=jws,
        sbar=sbar,
        skill_levels=sk_lvs,
        skill_qualities=sk_qs,
        amulet_anoint=anoint,
        use_lavianga=bool(kw["use_lavianga"]),
        special_variant_id=kw["special_variant"],
        shopping_ceilings_override=shopping_ceilings_override,
    )


def assemble_invoker_pack(results_doc: dict | None = None) -> dict:
    """Validate all 10 Invoker stages and assemble the exact PoB2 XML without writing or uploading."""
    build_ver = _get_build_version()
    res_all = results_doc if results_doc is not None else json.loads(RES_JSON.read_text())
    v8_all = res_all["v8_2_nested"]
    res_early_opt = v8_all["early"]
    res_mid_opt = v8_all["mid"]
    res_late_opt = v8_all["late"]
    res_chase_opt = v8_all["chase"]
    camp_nodes = {int(k): sorted(v, key=int) for k, v in v8_all["campaign_nodes"].items()}

    def _resolve_variant(r_opt: dict, default_v: str) -> str:
        cand = str(r_opt.get("variant") or default_v)
        return cand if cand in v7sim.V7_VARIANTS else default_v

    def _resolve_ee_profile(r_opt: dict) -> str | None:
        prof = r_opt.get("ee_support_profile") or (r_opt.get("offense") or {}).get("ee_profile")
        return str(prof) if (prof and str(prof) in v7sim.EE_SUPPORT_PROFILES) else None

    variant_by_stage = {
        7: _resolve_variant(res_early_opt, "v8_ele_early"),
        8: _resolve_variant(res_mid_opt, "v8_ele_honed"),
        9: _resolve_variant(res_late_opt, "v8_ele_honed"),
        10: _resolve_variant(res_chase_opt, "v8_ele_honed"),
    }

    def _resolve_use_solar(r_opt: dict, st_i: int) -> bool:
        if r_opt.get("use_solar_amulet") is not None:
            return bool(r_opt["use_solar_amulet"])
        return bool(v7sim.V7_VARIANTS[variant_by_stage[st_i]].get("use_solar_amulet", False))

    def _resolve_asc_overrides(r_opt: dict, preset_k: str) -> dict[str, bool] | None:
        asc_key_opt = r_opt.get("ascendancy_key")
        raw_asc = r_opt.get("asc_nodes")
        if asc_key_opt and str(asc_key_opt) != preset_k and raw_asc:
            asc_set_opt = {str(n) for n in raw_asc}
            return {flag: (nid in asc_set_opt) for nid, flag in v7sim.INVOKER_ASC_NOTABLE_FLAGS.items()}
        if isinstance(r_opt.get("asc_overrides"), dict):
            return {str(k): bool(v) for k, v in r_opt["asc_overrides"].items()}
        return None

    opt_by_stage_raw = {7: res_early_opt, 8: res_mid_opt, 9: res_late_opt, 10: res_chase_opt}
    camp_stage_meta = v8_all.get("campaign_stage_meta") or {}
    anoint_by_stage: dict[int, str] = {
        st_i: str(r_opt.get("amulet_anoint") or "Celestial Concoction") for st_i, r_opt in opt_by_stage_raw.items()
    }
    stage_kwargs: dict[int, dict] = {
        st_i: _extract_endgame_stage_kwargs(
            opt_by_stage_raw[st_i],
            {7: "early", 8: "mid", 9: "late", 10: "chase"}[st_i],
            v7sim.V7_VARIANTS[variant_by_stage[st_i]],
        )
        for st_i in (7, 8, 9, 10)
    }

    def _build_tier_items(tier_name: str, st_i: int):
        vcfg = v7sim.V7_VARIANTS[variant_by_stage[st_i]]
        kw = stage_kwargs[st_i]
        is_early_t = tier_name == "early"
        return v7it.build_v7_dagger_loadout(
            tier_name,
            body_mode=kw.get("body_mode_override") or ("rare_garb" if is_early_t else vcfg["body_mode"]),
            helm_mode=kw.get("helm_mode_override") or ("rare_tiara" if is_early_t else vcfg["helm_mode"]),
            use_hinekora=(kw["amulet_mode"] == "hinekora"),
            anoint_name=anoint_by_stage[st_i],
            weapon_style=kw["weapon_style"],
            use_solar_amulet=kw["use_solar_amulet"],
            weapon_base=kw["weapon_base"],
            oh_weapon_base=kw.get("oh_weapon_base"),
            is_ci=bool(kw.get("is_ci", False)),
            ring_polcirkeln=bool(kw.get("ring_polcirkeln", False)),
            ring_original_sin=bool(kw.get("ring_original_sin", False)),
            ring_blackflame=bool(kw.get("ring_blackflame", False)),
            gear_suffix_profile=kw["gear_suffix_profile"],
            amulet_mode=kw["amulet_mode"],
            boots_mode=kw.get("boots_mode", "rare"),
            belt_mode=kw.get("belt_mode", "default"),
            use_belmunds_bane=bool(kw.get("use_belmunds_bane", False)),
            rune_profile=kw["rune_profile"],
            mageblood_preset=kw["mageblood_preset"],
            use_weapon_set_2=kw["use_weapon_set_2"],
            special_variant=kw["special_variant"],
            special_variant_removed_affix_index=kw["special_variant_removed_affix_index"],
            belt_cowards_legacy=bool(kw.get("belt_cowards_legacy", False)),
            fists_preset=kw.get("fists_preset"),
            use_rune_of_renown=kw.get("use_rune_of_renown"),
            runic_meridians=bool(kw.get("runic_meridians", False)),
            herald_mode=str(kw.get("herald_mode") or "ice"),
        )

    early_items = _build_tier_items("early", 7)
    mid_items = _build_tier_items("mid", 8)
    late_items = _build_tier_items("late", 9)
    chase_items = _build_tier_items("chase", 10)

    custom_jewels_by_stage: dict[int, list[je.Jewel]] = {}
    disc_nodes_by_stage: dict[int, list[str]] = {}
    raw_camp_jewels = v8_all.get("campaign_jewels") or {}
    for camp_s in range(1, 7):
        j_list = raw_camp_jewels.get(str(camp_s)) or []
        jewels = [v7sim.deserialize_jewel(d) for d in j_list]
        meta = camp_stage_meta.get(str(camp_s), {})
        if sorted(j.socket_nid for j in jewels) != sorted(set(camp_nodes[camp_s]) & v10.JEWEL_NODES):
            raise ValueError(f"Act {camp_s} campaign sockets do not match the jewel loadout")
        for jewel in jewels:
            if not isinstance(jewel, je.StandardRareJewel) or len(jewel.mods) != 1:
                raise ValueError(f"Act {camp_s} needs a single-mod campaign jewel")
            mod = jewel.mods[0]
            actual = (v7sim._JEWEL_STAT_TO_AGG[mod.stat_key], mod.value)
            if (
                actual != tuple(meta.get("jewel_mod_stat") or ())
                or meta.get("jewel_mod") != f"{jewel.base_type}:{mod.stat_key}"
            ):
                raise ValueError(f"Act {camp_s} simulated and exported jewel rolls differ")
        if jewels:
            custom_jewels_by_stage[camp_s] = jewels
    for st_i, r_opt in [(7, res_early_opt), (8, res_mid_opt), (9, res_late_opt), (10, res_chase_opt)]:
        if r_opt.get("jewel_loadout"):
            custom_jewels_by_stage[st_i] = [v7sim.deserialize_jewel(d) for d in r_opt["jewel_loadout"]]
            disc_nodes_by_stage[st_i] = sorted((str(n) for n in r_opt.get("disconnected_nodes", ())), key=int)

    stage_meta = dict(STAGE_META)
    for s, ilist in [(7, early_items), (8, mid_items), (9, late_items), (10, chase_items)]:
        src = [it for it in ilist if not it.slot.startswith("Jewel")] if custom_jewels_by_stage.get(s) else ilist
        a = dit.aggregate_dagger_loadout(src)
        g = a["global"]
        sp = 100 + int(a["body_local_evasion"] // 20) + int(a["body_local_es"] // 8)
        t = list(stage_meta[s])
        t[5] = sp
        t[6] = (int(g.get("str", 0)), int(g.get("dex", 0)), int(g.get("int", 0)))
        stage_meta[s] = tuple(t)

    stages_nodes: dict[int, list[str]] = {s: camp_nodes[s] for s in range(1, 7)}
    stages_nodes[7] = sorted(res_early_opt.get("jewel_base_nodes", res_early_opt["nodes"]), key=int)
    stages_nodes[8] = sorted(res_mid_opt.get("jewel_base_nodes", res_mid_opt["nodes"]), key=int)
    stages_nodes[9] = sorted(res_late_opt.get("jewel_base_nodes", res_late_opt["nodes"]), key=int)
    stages_nodes[10] = sorted(res_chase_opt.get("jewel_base_nodes", res_chase_opt["nodes"]), key=int)

    # Verify passive point budgets (<= exact PoE2 1.0 stage caps; zero Expedition Boons)
    max_budgets = {
        1: 19,
        2: 35,
        3: 55,
        4: 69,
        5: 79,
        6: 88,
        7: mech.stage_passive_budget("Early"),
        8: mech.stage_passive_budget("Mid"),
        9: mech.stage_passive_budget("Late"),
        10: mech.stage_passive_budget("Chase"),
    }
    for s in range(1, 11):
        tot_pts = len(stages_nodes[s]) + len(disc_nodes_by_stage.get(s, ()))
        assert tot_pts <= max_budgets[s], f"Stage {s} allocates {tot_pts} pts > max budget {max_budgets[s]}"

    geom_builder = je.get_default_geometry()
    for s in range(1, 7):
        camp_j_errs = val.validate_campaign_jewel_socket_legality(
            f"Act {s}",
            stages_nodes[s],
            custom_jewels_by_stage.get(s, ()),
            geom=geom_builder,
        )
        assert not camp_j_errs, f"Act {s} campaign jewel legality violation: {camp_j_errs}"

    ws1_nodes_by_stage: dict[int, list[str]] = {
        s: sorted((str(n) for n in ((camp_stage_meta.get(str(s)) or {}).get("weapon_set_1_nodes") or ())), key=int)
        for s in range(1, 7)
    }
    ws2_nodes_by_stage: dict[int, list[str]] = {
        s: sorted((str(n) for n in ((camp_stage_meta.get(str(s)) or {}).get("weapon_set_2_nodes") or ())), key=int)
        for s in range(1, 7)
    }
    for st_i, r_opt in ((7, res_early_opt), (8, res_mid_opt), (9, res_late_opt), (10, res_chase_opt)):
        ws1_nodes_by_stage[st_i] = sorted((str(n) for n in (r_opt.get("weapon_set_1_nodes") or ())), key=int)
        ws2_nodes_by_stage[st_i] = sorted((str(n) for n in (r_opt.get("weapon_set_2_nodes") or ())), key=int)

    for s in range(1, 11):
        verify_connected(stages_nodes[s])
        dead, cycles, empty = opt.audit_attribute_node_bloat(stages_nodes[s])
        if dead or cycles or empty:
            raise ValueError(f"Stage {s} has unfinished or redundant travel: {dead=}, {cycles=}, {empty=}")
        if ws1_nodes_by_stage[s] or ws2_nodes_by_stage[s]:
            _ws_ok, _ws_err = v7sim.validate_monk_ws_split(
                stages_nodes[s],
                ws1_nodes_by_stage[s],
                ws2_nodes_by_stage[s],
                max_ws_pts=v7sim.MONK_WS_POINT_CAPS[s],
                disconnected_nodes=disc_nodes_by_stage.get(s, ()),
                use_belmunds_bane=bool(stage_kwargs[s].get("use_belmunds_bane", False)) if s >= 7 else False,
                check_hygiene=True,
            )
            assert _ws_ok, f"Stage {s} illegal Weapon Set split: {_ws_err}"
            ws1_eff_s = sorted(
                (set(stages_nodes[s]) - set(ws2_nodes_by_stage[s])) | set(ws1_nodes_by_stage[s]), key=int
            )
            verify_connected(ws1_eff_s)
            d1, c1, e1 = opt.audit_attribute_node_bloat(ws1_eff_s)
            if d1 or c1 or e1:
                raise ValueError(f"Stage {s} (Set I) has unfinished or redundant travel: {d1=}, {c1=}, {e1=}")
        disc_s = disc_nodes_by_stage.get(s, [])
        if disc_s:
            assert geom_builder is not None
            assert len(set(disc_s)) == len(disc_s) and set(stages_nodes[s]).isdisjoint(set(disc_s))
            disc_report = geom_builder.validate_disconnected_allocations(
                stages_nodes[s], disc_s, custom_jewels_by_stage.get(s, ())
            )
            assert disc_report.valid, f"Stage {s} illegal disconnected allocations: {disc_report.errors}"

    camp_reqs, camp_gear_attrs = compute_campaign_stage_reqs_and_gear(camp_stage_meta)
    opt_by_stage = {7: res_early_opt, 8: res_mid_opt, 9: res_late_opt, 10: res_chase_opt}
    items_by_stage = {7: early_items, 8: mid_items, 9: late_items, 10: chase_items}
    camp6_asc_for_plan = (camp_stage_meta.get("6") or {}).get("asc_nodes")
    pack_cc = resolve_pack_campaign_choices(v8_all)
    travel_maps = _align_campaign_endgame_travel_maps(
        stages_nodes,
        camp_reqs,
        camp_gear_attrs,
        stage_meta,
        opt_by_stage,
        items_by_stage,
        custom_jewels_by_stage,
        disc_nodes_by_stage,
        anoint_by_stage=anoint_by_stage,
        camp6_asc_nodes=camp6_asc_for_plan,
        campaign_choices=pack_cc,
    )
    if any(ws1_nodes_by_stage.values()):
        _reqs_ws: dict[int, tuple[int, int, int]] = dict(camp_reqs)
        _gattrs_ws: dict[int, tuple[int, int, int]] = dict(camp_gear_attrs)
        _asc_ws: dict[int, list[str]] = {
            s: list((camp_stage_meta.get(str(s)) or {}).get("asc_nodes") or ()) for s in range(1, 7)
        }
        for st_i, r_opt in opt_by_stage.items():
            ra = r_opt.get("attrs") or {}
            _reqs_ws[st_i] = (int(ra.get("req_s", 0)), int(ra.get("req_d", 0)), int(ra.get("req_i", 0)))
            _gattrs_ws[st_i] = stage_meta[st_i][6]
            _asc_ws[st_i] = list(r_opt.get("asc_nodes") or ())
        travel_maps = _fill_ws1_travel_nodes_in_maps(
            travel_maps,
            stages_nodes,
            ws1_nodes_by_stage,
            ws2_nodes_by_stage,
            stage_reqs=_reqs_ws,
            stage_gear_attrs=_gattrs_ws,
            asc_by_stage=_asc_ws,
            custom_jewels_by_stage=custom_jewels_by_stage,
            disc_nodes_by_stage=disc_nodes_by_stage,
            anoint_by_stage=anoint_by_stage,
            campaign_choices=pack_cc,
        )

    for stage in range(1, 7):
        if not opt.replay_campaign_clear(
            stage,
            camp_stage_meta[str(stage)],
            stages_nodes[stage],
            travel_maps[stage],
            pack_cc.karui_lesson,
            campaign_choices=pack_cc,
        ):
            raise ValueError(f"Act {stage} failed sustain or pack clear on its exported travel map")

    # Validate global PoE2 1.0 stage progression & respec policy via core.validators
    stage_canon = {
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
    snaps = [
        val.StageTreeSnapshot(
            stage=stage_canon[s],
            allocated_nodes=frozenset(stages_nodes[s]) | frozenset(disc_nodes_by_stage.get(s, ())),
            travel_attrs={
                n: travel_maps[s][n]
                for n in (set(stages_nodes[s]) | set(ws1_nodes_by_stage[s]) | set(ws2_nodes_by_stage[s]))
                if n in v10.ATTR_NODES
            },
            disconnected_nodes=frozenset(disc_nodes_by_stage.get(s, ())),
            ws1_nodes=frozenset(ws1_nodes_by_stage[s]) if ws1_nodes_by_stage[s] else None,
            ws2_nodes=frozenset(ws2_nodes_by_stage[s]) if ws2_nodes_by_stage[s] else None,
        )
        for s in range(1, 11)
    ]
    prog_errs = val.validate_stage_progression(snaps, tree_graph=v10.TREE_GRAPH, allow_disconnected_nodes=True)
    assert not prog_errs, f"Stage progression / respec policy violation: {prog_errs}"

    def _all_stage_nodes(s_idx: int) -> set[str]:
        return set(stages_nodes[s_idx]) | set(disc_nodes_by_stage.get(s_idx, ()))

    respec_counts = {s: len(_all_stage_nodes(s - 1) - _all_stage_nodes(s)) for s in (7, 8, 9, 10)}
    _verify_ascendancy_connected()

    def _split_for(nodes: list[str], tmap: dict[str, str]) -> tuple[int, int, int]:
        return (
            sum(1 for nid in nodes if nid in v10.ATTR_NODES and tmap[nid] == "str"),
            sum(1 for nid in nodes if nid in v10.ATTR_NODES and tmap[nid] == "dex"),
            sum(1 for nid in nodes if nid in v10.ATTR_NODES and tmap[nid] == "int"),
        )

    tier_cfg = [
        (7, "early", variant_by_stage[7], res_early_opt.get("supports", "v8_eff2_cc2_ea2_rapid2_ib2"), res_early_opt),
        (8, "mid", variant_by_stage[8], res_mid_opt.get("supports", "v8_eff2_cc2_ea2_rapid2_ib2"), res_mid_opt),
        (
            9,
            "late",
            variant_by_stage[9],
            res_late_opt.get("supports", "v8_late_eff2_cc2_vorana_ea2_rapid2"),
            res_late_opt,
        ),
        (
            10,
            "chase",
            variant_by_stage[10],
            res_chase_opt.get("supports", "v8_chase_eff2_cc2_vorana_ea2_rig2"),
            res_chase_opt,
        ),
    ]
    res_by_stage: dict[int, dict] = {}
    for st_i, tier_k, preset_k, sup_k, r_opt in tier_cfg:
        ee_prof_k = _resolve_ee_profile(r_opt)
        ee_q_val = 0
        asc_ovr_k = _resolve_asc_overrides(r_opt, preset_k)
        kw = stage_kwargs[st_i]
        rr = v7sim.eval_v7_build(
            stages_nodes[st_i],
            preset_k,
            tier_k,
            sup_k
            if sup_k in v7sim.V7_SUPPORT_PROFILES
            else ("v8_eff2_cc2_ea2_rapid2_ib2" if tier_k in ("early", "mid") else "v8_late_eff2_cc2_vorana_ea2_rapid2"),
            detailed=True,
            lavianga_roll_pct=75.0,
            attr_split_override=_split_for(stages_nodes[st_i], travel_maps[st_i]),
            travel_map=travel_maps[st_i] if custom_jewels_by_stage.get(st_i) else None,
            enforce_pool_floor=True,
            jewel_loadout=custom_jewels_by_stage.get(st_i) or None,
            disconnected_nodes=disc_nodes_by_stage.get(st_i) or None,
            amulet_anoint=anoint_by_stage[st_i],
            karui_lesson=pack_cc.karui_lesson,
            campaign_choices=pack_cc,
            ee_support_profile=ee_prof_k,
            ee_quality=ee_q_val,
            asc_overrides=asc_ovr_k,
            use_solar_amulet=kw["use_solar_amulet"],
            weapon_base=kw["weapon_base"],
            oh_weapon_base=kw.get("oh_weapon_base"),
            ring_polcirkeln=bool(kw.get("ring_polcirkeln", False)),
            extra_spirit_buff=kw["extra_spirit_buff"],
            gear_suffix_profile=kw["gear_suffix_profile"],
            sa_supports_override=kw["sa_supports_override"],
            utility_supports=kw["utility_supports"],
            herald_mode=kw["herald_mode"],
            use_wind_dancer=kw["use_wind_dancer"],
            use_ghost_dance=kw["use_ghost_dance"],
            clarity_tier=kw["clarity_tier"],
            precision_tier=kw["precision_tier"],
            use_her_decl=kw["use_her_decl"],
            use_cloak=kw["use_cloak"],
            weapon_style=kw["weapon_style"],
            amulet_mode=kw["amulet_mode"],
            rune_profile=kw["rune_profile"],
            mageblood_preset=kw["mageblood_preset"],
            special_variant=kw["special_variant"],
            special_variant_removed_affix_index=kw["special_variant_removed_affix_index"],
            use_lavianga=kw["use_lavianga"],
            utility_gem_lv_cap=kw["utility_gem_lv_cap"],
            shroud_gem_lv_cap=kw.get("shroud_gem_lv_cap"),
            clear_skill_mode=kw["clear_skill_mode"],
            bon_supports_override=kw["bon_supports_override"],
            bon_quality=kw["bon_quality"],
            wb_supports_override=kw.get("wb_supports_override"),
            hoc_supports_override=kw.get("hoc_supports_override"),
            ascendancy=kw.get("ascendancy"),
            asc_nodes_override=kw.get("asc_nodes_override"),
            belt_cowards_legacy=bool(kw.get("belt_cowards_legacy", False)),
            fists_preset=kw.get("fists_preset"),
            use_jagged_edge=bool(kw.get("use_jagged_edge", False)),
            use_rune_of_renown=kw.get("use_rune_of_renown"),
            use_despair=bool(kw.get("use_despair", False)),
            use_blink=bool(kw.get("use_blink", False)),
            blink_level=kw.get("blink_level"),
            blink_quality=int(kw.get("blink_quality", 20)),
            blink_support_mode=str(kw.get("blink_support_mode") or "none"),  # type: ignore[arg-type]
            use_blasphemy_curse=bool(kw.get("use_blasphemy_curse", False)),
            blasphemy_curse=kw.get("blasphemy_curse"),
            blasphemy_quality=int(kw.get("blasphemy_quality", 20)),
            body_mode_override=kw.get("body_mode_override"),
            helm_mode_override=kw.get("helm_mode_override"),
            boots_mode=str(kw.get("boots_mode") or "rare"),
            belt_mode=str(kw.get("belt_mode") or "default"),
            ring_original_sin=bool(kw.get("ring_original_sin", False)),
            ring_blackflame=bool(kw.get("ring_blackflame", False)),
            use_belmunds_bane=bool(kw.get("use_belmunds_bane", False)),
            meta_trigger_mode=str(kw.get("meta_trigger_mode") or "none"),  # type: ignore[arg-type]
            meta_comet_supports=kw.get("meta_comet_supports"),
            use_volatile_shades=bool(kw.get("use_volatile_shades", False)),
            use_frozen_spite=bool(kw.get("use_frozen_spite", False)),
            lucid_flame=str(kw.get("lucid_flame") or "purple"),  # type: ignore[arg-type]
            threads_of_chaos=str(kw.get("threads_of_chaos") or "none"),  # type: ignore[arg-type]
            archon_quality=0,
            itb_supports=kw.get("itb_supports"),
            archon_supports=kw.get("archon_supports"),
            use_withering_presence=bool(kw.get("use_withering_presence", False)),
            withering_presence_prolonged=bool(kw.get("withering_presence_prolonged", False)),
            use_mana_remnants=bool(kw.get("use_mana_remnants", False)),
            mana_remnants_supports=kw.get("mana_remnants_supports"),
            boss_skill_mode=str(kw.get("boss_skill_mode") or "shadow_assault"),
            use_wb_glory_battery=bool(kw.get("use_wb_glory_battery", False)),
            use_blade_vortex=bool(kw.get("use_blade_vortex", False)),
            use_hoc_decay_support=bool(kw.get("use_hoc_decay_support", True)),
            use_hoc_wrath=bool(kw.get("use_hoc_wrath", True)),
            use_ethereal_knives=bool(kw.get("use_ethereal_knives", False)),
            use_shadow_extraction=bool(kw.get("use_shadow_extraction", False)),
            use_hollow_form=bool(kw.get("use_hollow_form", False)),
            ws1_nodes=ws1_nodes_by_stage[st_i],
            ws2_nodes=ws2_nodes_by_stage[st_i],
        )
        assert_endgame_defense_floor(tier_k, rr)
        if not opt.passes_endgame_ascendancy_policy(rr):
            raise ValueError(f"{tier_k} failed the Monk ascendancy policy check on the exported travel map")
        assert (
            rr is not None
            and rr["sustain"]["sustain_ok"]
            and rr["sustain"]["oom_events"] == 0
            and rr["sustain"]["lav75_stress_ok"]
        ), f"Invoker v{build_ver} {tier_k} sustain check failed: {rr['sustain'] if rr else None}"
        if custom_jewels_by_stage.get(st_i):
            jpub_errs = val.validate_jewel_loadout_publication(
                custom_jewels_by_stage[st_i],
                tier_k,
                stages_nodes[st_i],
                geom_builder,
                disconnected_nodes=disc_nodes_by_stage.get(st_i, ()),
                anoint_notable=anoint_by_stage[st_i],
                meta_skills=v7sim.INVOKER_META_SKILLS,
                build_dump_stats=v7sim.INVOKER_BUILD_DUMP_STATS,
                good_notables=v7sim.INVOKER_GOOD_NOTABLES,
            )
            assert not jpub_errs, f"Invoker v{build_ver} {tier_k} jewel publication check failed: {jpub_errs}"
        bs, bd, bi = calc_stage_attrs(
            stages_nodes[st_i],
            travel_maps[st_i],
            stage_meta[st_i][6],
            asc_nodes=rr["asc_nodes"],
            custom_jewels=custom_jewels_by_stage.get(st_i),
            disconnected_nodes=disc_nodes_by_stage.get(st_i),
            amulet_anoint=anoint_by_stage[st_i],
            campaign_choices=pack_cc,
            stage_num=st_i,
        )
        assert (bs, bd, bi) == (rr["attrs"]["str"], rr["attrs"]["dex"], rr["attrs"]["int"]), (
            f"{tier_k} attr mismatch: build={(bs, bd, bi)} vs sim={(rr['attrs']['str'], rr['attrs']['dex'], rr['attrs']['int'])}"
        )
        t_sp = list(stage_meta[st_i])
        t_sp[5] = rr["spirit"]["avail"]
        stage_meta[st_i] = tuple(t_sp)
        res_by_stage[st_i] = rr

    stages_data = []
    for s in range(1, 11):
        name, fname, char_lv, asc_key, _max_st, sp_cap, g_attrs = stage_meta[s]
        reg_nodes = stages_nodes[s]
        if s in res_by_stage:
            asc_nodes = list(res_by_stage[s]["asc_nodes"])
            asc_ok, asc_err = v7sim.validate_ascendancy_tree(asc_nodes, max_points=8)
            assert asc_ok, f"Stage {s} illegal ascendancy: {asc_err}"
            ee_q_stage = 0
            s_cmeta = None
            s_citems = None
            s_cflask = None
        else:
            s_cmeta = camp_stage_meta.get(str(s)) or camp_stage_meta.get(s)
            if s_cmeta and s_cmeta.get("asc_nodes") is not None:
                asc_nodes = list(s_cmeta["asc_nodes"])
                if asc_nodes:
                    asc_ok, asc_err = v7sim.validate_ascendancy_tree(asc_nodes, max_points=int(STAGE_META[s][3]))
                    assert asc_ok, f"Act {s} illegal ascendancy: {asc_err}"
            else:
                asc_nodes = ASC_STAGES[asc_key]
            if s_cmeta and s_cmeta.get("dagger_base"):
                s_citems, s_cgmeta = dit.build_campaign_dagger_loadout(
                    s,
                    dagger_base=s_cmeta.get("dagger_base"),
                    weapon_style=str(s_cmeta.get("weapon_style") or "ele"),
                    amulet_base=s_cmeta.get("amulet_base"),
                    accessory_profile=str(s_cmeta.get("accessory_profile") or "attr_life"),
                )
                s_cflask = s_cgmeta["flask"]
                use_g_s = "8143" in asc_nodes
                g_c = dit.aggregate_campaign_loadout(s_citems, lead_me_through_grace=use_g_s)
                g_attrs = (
                    round(g_c["global"].get("str", 0.0)),
                    round(g_c["global"].get("dex", 0.0)),
                    round(g_c["global"].get("int", 0.0)),
                )
                sp_cap = (
                    int(v7sim.CAMPAIGN_STAGE_CONFIG[s]["quest_spirit"])
                    + int(g_c["equipment_spirit"])
                    + int(g_c["grace_body_spirit"])
                )
                t_sp = list(stage_meta[s])
                t_sp[5] = sp_cap
                t_sp[6] = g_attrs
                stage_meta[s] = tuple(t_sp)
                items_by_stage[s] = s_citems
            else:
                s_citems = None
                s_cflask = None
            ee_q_stage = 0
        tmap = travel_maps[s]
        sbar = stage_skill_bar(s, res_stage=res_by_stage.get(s), campaign_meta=s_cmeta)
        # The Shroud Glory tip assumes Rune of Renown on the gloves; drop it when the equipped gloves use
        # another augment (e.g. Idol of Sirrius on Chase).
        st_items = {7: early_items, 8: mid_items, 9: late_items, 10: chase_items}.get(s)
        if st_items is not None and not any(
            it.slot == "Gloves1" and any("Rune of Renown" in a for a in it.augments) for it in st_items
        ):
            sbar = [(sk, sups, note.replace(_RENOWN_GLORY_TXT, "")) for sk, sups, note in sbar]
        stage_clear_mode = (
            str(
                (res_by_stage.get(s) or {}).get("clear_skill_mode")
                or (s_cmeta or {}).get("clear_skill_mode")
                or "blade_of_night"
            )
            .strip()
            .lower()
        )
        if stage_clear_mode == "blade_of_night" and not any(
            skill == "Blade of Night" and supports for skill, supports, _ in sbar
        ):
            raise ValueError(f"{name}: missing supported Blade of Night clear skill")
        if stage_clear_mode == "whirling_blades" and not any(
            skill == "Whirling Blades" and supports for skill, supports, _ in sbar
        ):
            raise ValueError(f"{name}: missing supported Whirling Blades clear skill")
        tot_s, tot_d, tot_i = calc_stage_attrs(
            reg_nodes,
            tmap,
            g_attrs,
            asc_nodes=asc_nodes,
            custom_jewels=custom_jewels_by_stage.get(s),
            disconnected_nodes=disc_nodes_by_stage.get(s),
            amulet_anoint=anoint_by_stage[s] if s >= 7 else None,
            campaign_choices=pack_cc,
            stage_num=s,
        )
        sp_used, sup_pool = assert_stage_legal(
            s,
            sbar,
            tot_s,
            tot_d,
            tot_i,
            stage_meta=stage_meta,
            ee_quality=ee_q_stage,
            bon_quality=int((res_by_stage.get(s) or {}).get("bon_quality", 20)),
            archon_quality=0,
            blink_level=(
                int((res_by_stage.get(s) or {})["blink_level"])
                if (res_by_stage.get(s) or {}).get("blink_level") is not None
                and int((res_by_stage.get(s) or {})["blink_level"]) >= 8
                else None
            ),
            blink_quality=int((res_by_stage.get(s) or {}).get("blink_quality", 20)),
            blasphemy_quality=int((res_by_stage.get(s) or {}).get("blasphemy_quality", 20)),
            all_skill_quality_bonus=int(
                ((res_by_stage.get(s) or {}).get("monk_open_diag") or {}).get("fists_all_skill_qual", 0)
            ),
            global_inc_res_eff_pct=float(
                ((res_by_stage.get(s) or {}).get("spirit") or {}).get("global_inc_res_eff_pct", 0.0)
            ),
            utility_gem_lv_cap=(res_by_stage.get(s) or {}).get("utility_gem_lv_cap"),
            shroud_gem_lv_cap=(res_by_stage.get(s) or {}).get("shroud_gem_lv_cap"),
            amulet_mode=(res_by_stage.get(s) or {}).get("amulet_mode"),
            use_soul_springs=bool("63236" in asc_nodes or (res_by_stage.get(s) or {}).get("use_soul_springs", False)),
        )
        assert_no_self_equip_gaps(s, char_lv, (tot_s, tot_d, tot_i), items_list=items_by_stage.get(s))
        if ws1_nodes_by_stage[s]:
            ws1_eff_s = sorted((set(reg_nodes) - set(ws2_nodes_by_stage[s])) | set(ws1_nodes_by_stage[s]), key=int)
            w1_s, w1_d, w1_i = calc_stage_attrs(
                ws1_eff_s,
                tmap,
                g_attrs,
                asc_nodes=asc_nodes,
                custom_jewels=custom_jewels_by_stage.get(s),
                disconnected_nodes=disc_nodes_by_stage.get(s),
                amulet_anoint=anoint_by_stage[s] if s >= 7 else None,
                campaign_choices=pack_cc,
                stage_num=s,
            )
            assert_stage_legal(
                s,
                sbar,
                w1_s,
                w1_d,
                w1_i,
                stage_meta=stage_meta,
                ee_quality=ee_q_stage,
                bon_quality=int((res_by_stage.get(s) or {}).get("bon_quality", 20)),
                archon_quality=0,
                blink_level=(
                    int((res_by_stage.get(s) or {})["blink_level"])
                    if (res_by_stage.get(s) or {}).get("blink_level") is not None
                    and int((res_by_stage.get(s) or {})["blink_level"]) >= 8
                    else None
                ),
                blink_quality=int((res_by_stage.get(s) or {}).get("blink_quality", 20)),
                blasphemy_quality=int((res_by_stage.get(s) or {}).get("blasphemy_quality", 20)),
                all_skill_quality_bonus=int(
                    ((res_by_stage.get(s) or {}).get("monk_open_diag") or {}).get("fists_all_skill_qual", 0)
                ),
                global_inc_res_eff_pct=float(
                    ((res_by_stage.get(s) or {}).get("spirit") or {}).get("global_inc_res_eff_pct", 0.0)
                ),
                utility_gem_lv_cap=(res_by_stage.get(s) or {}).get("utility_gem_lv_cap"),
                shroud_gem_lv_cap=(res_by_stage.get(s) or {}).get("shroud_gem_lv_cap"),
                amulet_mode=(res_by_stage.get(s) or {}).get("amulet_mode"),
                use_soul_springs=bool(
                    "63236" in asc_nodes or (res_by_stage.get(s) or {}).get("use_soul_springs", False)
                ),
            )
            assert_no_self_equip_gaps(s, char_lv, (w1_s, w1_d, w1_i), items_list=items_by_stage.get(s))
        stages_data.append(
            {
                "stage": s,
                "name": name,
                "fname": fname,
                "char_lv": char_lv,
                "asc_nodes": asc_nodes,
                "reg_nodes": reg_nodes,
                "ws1_nodes": ws1_nodes_by_stage[s],
                "ws2_nodes": ws2_nodes_by_stage[s],
                "disconnected_nodes": disc_nodes_by_stage.get(s, []),
                "custom_jewels": custom_jewels_by_stage.get(s, []),
                "travel_map": tmap,
                "sbar": sbar,
                "ee_quality": ee_q_stage,
                "bon_quality": int((res_by_stage.get(s) or {}).get("bon_quality", 20)),
                "archon_quality": 0,
                "use_blink": bool((res_by_stage.get(s) or {}).get("use_blink", False)),
                "blink_level": (
                    int((res_by_stage.get(s) or {})["blink_level"])
                    if (res_by_stage.get(s) or {}).get("blink_level") is not None
                    and int((res_by_stage.get(s) or {})["blink_level"]) >= 8
                    else None
                ),
                "blink_quality": int((res_by_stage.get(s) or {}).get("blink_quality", 20)),
                "use_blasphemy_curse": bool((res_by_stage.get(s) or {}).get("use_blasphemy_curse", False)),
                "blasphemy_curse": (res_by_stage.get(s) or {}).get("blasphemy_curse"),
                "blasphemy_quality": int((res_by_stage.get(s) or {}).get("blasphemy_quality", 20)),
                "use_lavianga": bool((res_by_stage.get(s) or {}).get("use_lavianga", s >= 8)),
                "utility_gem_lv_cap": (res_by_stage.get(s) or {}).get("utility_gem_lv_cap"),
                "shroud_gem_lv_cap": (res_by_stage.get(s) or {}).get("shroud_gem_lv_cap"),
                "amulet_mode": (res_by_stage.get(s) or {}).get("amulet_mode"),
                "lucid_flame": str((res_by_stage.get(s) or {}).get("lucid_flame") or "purple"),
                "attrs": (tot_s, tot_d, tot_i),
                "sp_used": sp_used,
                "sp_cap": sp_cap,
                "campaign_items": s_citems,
                "campaign_flask": s_cflask,
                "campaign_meta": s_cmeta,
                "sup_pool": sup_pool,
            }
        )

    stage_transitions = compute_stage_transitions(stages_data)
    for tr_s in (7, 8):
        tr_d = stage_transitions.get(tr_s, {})
        tr_tot = int(tr_d.get("total", 0))
        tr_lbl = "Act 6 -> Early" if tr_s == 7 else "Early -> Mid"
        assert tr_tot <= 10, (
            f"{tr_lbl} total respec {tr_tot} > 10 "
            f"(reg={tr_d.get('reg_removed', 0)}, flips={tr_d.get('travel_flips', 0)}, asc={tr_d.get('asc_removed', 0)})"
        )

    # Hard whole-build budget gate (Early <= 5 Div, Mid <= 6 Div, Late <= 25 Div with explicit per-slot ceilings for unpriced slots)
    whole_build_budget_audits: dict[str, dict] = {}
    items_for_audit = {7: early_items, 8: mid_items, 9: late_items, 10: chase_items}
    for st_i, tier_k in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
        sd_i = stages_data[st_i - 1]
        sk_levels: dict[str, int] = {}
        sk_quals: dict[str, int] = {}
        for sk_name, _sups, _ in sd_i["sbar"]:
            cap_i = skill_level_cap(
                st_i,
                sk_name,
                utility_gem_lv_cap=sd_i.get("utility_gem_lv_cap"),
                shroud_gem_lv_cap=sd_i.get("shroud_gem_lv_cap"),
                blink_level=sd_i.get("blink_level"),
            )
            sk_levels[sk_name] = max_legal_gem_lv(sk_name, sd_i["char_lv"], *sd_i["attrs"], cap_override=cap_i)
            if sk_name == "Elemental Expression":
                sk_quals[sk_name] = 0
            elif sk_name == "Blade of Night":
                sk_quals[sk_name] = int(sd_i.get("bon_quality", 20))
            elif sk_name == "Archon of Chayula":
                sk_quals[sk_name] = 0
            elif sk_name == "Blink":
                sk_quals[sk_name] = max(0, min(30, int(sd_i.get("blink_quality", 20))))
            elif sk_name == "Blasphemy":
                sk_quals[sk_name] = max(0, min(30, int(sd_i.get("blasphemy_quality", 20))))
                for sn in _sups:
                    if sn in gm.BLASPHEMY_SOCKETABLE_CURSES:
                        c_cap = skill_level_cap(st_i, sn, utility_gem_lv_cap=sd_i.get("utility_gem_lv_cap"))
                        sk_levels[sn] = max_legal_gem_lv(sn, sd_i["char_lv"], *sd_i["attrs"], cap_override=c_cap)
                        sk_quals[sn] = 20
            elif sk_name in gm.TRIGGER_SPELL_META_HOSTS:
                sk_quals[sk_name] = 20
                for sn in _sups:
                    if sn in _ALL_GEM_META and gm.is_triggerable_spell_gem(_ALL_GEM_META[sn]):
                        s_cap = skill_level_cap(st_i, sn, utility_gem_lv_cap=sd_i.get("utility_gem_lv_cap"))
                        sk_levels[sn] = max_legal_gem_lv(sn, sd_i["char_lv"], *sd_i["attrs"], cap_override=s_cap)
                        sk_quals[sn] = 20
            elif sk_name in _ASC_ZERO_Q_SKILLS or sk_name == "Dagger Stab":
                sk_quals[sk_name] = 0
            else:
                sk_quals[sk_name] = 20
        aud = inv_budget.audit_stage_whole_build_budget(
            tier_k,
            items=items_for_audit[st_i],
            jewels=sd_i["custom_jewels"],
            sbar=sd_i["sbar"],
            skill_levels=sk_levels,
            skill_qualities=sk_quals,
            amulet_anoint=anoint_by_stage[st_i],
            use_lavianga=bool(sd_i["use_lavianga"]),
            special_variant_id=stage_kwargs[st_i]["special_variant"],
        )
        whole_build_budget_audits[tier_k] = aud
        if inv_budget.WHOLE_BUILD_BUDGET_TARGETS_DIV.get(tier_k) is not None:
            assert aud["passes_whole_build_budget_gate"], (
                f"Invoker v{build_ver} {tier_k} failed whole-build budget gate: {aud['budget_gate_reason']}"
            )

    xml_text = generate_pob2_xml(
        stages_data,
        early_items,
        mid_items,
        late_items,
        chase_items,
        res_by_stage[10],
        res_early=res_by_stage[7],
        build_version=build_ver,
    )
    return {
        "build_ver": build_ver,
        "res_all": res_all,
        "xml_text": xml_text,
        "stages_data": stages_data,
        "early_items": early_items,
        "mid_items": mid_items,
        "late_items": late_items,
        "chase_items": chase_items,
        "res_by_stage": res_by_stage,
        "respec_counts": respec_counts,
        "stage_transitions": stage_transitions,
        "whole_build_budget_audits": whole_build_budget_audits,
    }


def compute_stage_transitions(stages_data: list[dict]) -> dict[int, dict[str, int]]:
    """Compute complete stage-to-stage respec accounting (reg removals + travel flips + asc removals + WS reassignments)."""
    stage_transitions: dict[int, dict[str, int]] = {}
    for idx_t in range(1, len(stages_data)):
        prev_sd = stages_data[idx_t - 1]
        cur_sd = stages_data[idx_t]
        prev_reg = set(prev_sd["reg_nodes"]) | set(prev_sd.get("disconnected_nodes") or ())
        cur_reg = set(cur_sd["reg_nodes"]) | set(cur_sd.get("disconnected_nodes") or ())
        prev_ws1 = set(prev_sd.get("ws1_nodes") or ())
        prev_ws2 = set(prev_sd.get("ws2_nodes") or ())
        cur_ws1 = set(cur_sd.get("ws1_nodes") or ())
        cur_ws2 = set(cur_sd.get("ws2_nodes") or ())
        prev_asc = set(prev_sd["asc_nodes"])
        cur_asc = set(cur_sd["asc_nodes"])
        prev_tm = prev_sd["travel_map"]
        cur_tm = cur_sd["travel_map"]
        rep = mech.measure_stage_respec(
            prev_reg,
            cur_reg,
            {n: prev_tm[n] for n in (prev_reg | prev_ws1 | prev_ws2) if n in v10.ATTR_NODES and n in prev_tm},
            {n: cur_tm[n] for n in (cur_reg | cur_ws1 | cur_ws2) if n in v10.ATTR_NODES and n in cur_tm},
            prev_asc_nodes=prev_asc,
            next_asc_nodes=cur_asc,
            prev_ws1_nodes=prev_ws1 if (prev_ws1 or prev_ws2) else None,
            prev_ws2_nodes=prev_ws2 if (prev_ws1 or prev_ws2) else None,
            next_ws1_nodes=cur_ws1 if (cur_ws1 or cur_ws2) else None,
            next_ws2_nodes=cur_ws2 if (cur_ws1 or cur_ws2) else None,
        )
        stage_transitions[cur_sd["stage"]] = {
            "reg_removed": len(rep.removed_nodes),
            "travel_flips": len(rep.travel_flips),
            "asc_removed": len(rep.asc_removed_nodes),
            "ws_reassignments": rep.ws_transfer_count + rep.ws_swap_count,
            "total": rep.respec_points,
        }
    return stage_transitions


def _flip_xml_weapon_set_for_ehp_check(xml_text: str) -> tuple[str, set[str]]:
    """Return a copy of `xml_text` with BOTH `useSecondWeaponSet` AND `<Skill set1/set2>` flipped on split Late/Chase specs.

    PoB2 `v0.26.0` (`CalcSetup.lua:1082`) picks the active weapon set from the main skill's `set1`/`set2` binding
    (NOT `useSecondWeaponSet` alone), so flipping `<Skill>` `set1`/`set2` inside each split `<SkillSet>` is required
    for PoB2 to evaluate the opposite Weapon Set passive tree!
    Uses targeted tag replacement rather than `ET.tostring` so XML character entities stay byte-identical.
    """
    root = ET.fromstring(xml_text)
    specs = root.findall("./Tree/Spec")
    split_ids: set[str] = set()
    for idx_s in (9, 10):
        if idx_s <= len(specs):
            sp_el = specs[idx_s - 1]
            if sp_el.find("WeaponSet1") is not None or sp_el.find("WeaponSet2") is not None:
                split_ids.add(str(idx_s))
    if not split_ids:
        return xml_text, set()

    def _toggle_attr(tag_str: str) -> str:
        if 'useSecondWeaponSet="true"' in tag_str:
            return tag_str.replace('useSecondWeaponSet="true"', 'useSecondWeaponSet="false"', 1)
        if 'useSecondWeaponSet="false"' in tag_str:
            return tag_str.replace('useSecondWeaponSet="false"', 'useSecondWeaponSet="true"', 1)
        return tag_str[:-1] + ' useSecondWeaponSet="true">'

    def _swap_skill_sets(block: str) -> str:
        def _swap_skill_tag(m: re.Match[str]) -> str:
            t = m.group(0)
            if 'set1="true"' in t and 'set2="false"' in t:
                return t.replace('set1="true"', 'set1="false"', 1).replace('set2="false"', 'set2="true"', 1)
            if 'set1="false"' in t and 'set2="true"' in t:
                return t.replace('set1="false"', 'set1="true"', 1).replace('set2="true"', 'set2="false"', 1)
            return t

        return re.sub(r"<Skill\b[^>]*>", _swap_skill_tag, block)

    out = xml_text
    if "10" in split_ids:
        out = re.sub(r"<Items\b[^>]*>", lambda m: _toggle_attr(m.group(0)), out, count=1)
    for sid in sorted(split_ids):
        out = re.sub(
            rf'<ItemSet\b[^>]*\bid="{sid}"[^>]*>',
            lambda m: _toggle_attr(m.group(0)),
            out,
            count=1,
        )
        out = re.sub(
            rf'(<SkillSet\b[^>]*\bid="{sid}"[^>]*>.*?</SkillSet>)',
            lambda m: _swap_skill_sets(m.group(1)),
            out,
            count=1,
            flags=re.DOTALL,
        )
    return out, split_ids


def verified_share_xml(xml_text: str, results_doc: dict, *, upload: bool) -> str:
    """Populate the active Chase display cache from the same PoB measurement used for release."""
    measured = ehp_gate.verify_export_pob_ehp_gate(xml_text, results_doc=results_doc, upload=upload)
    if ehp_gate.has_live_pob_ehp_env():
        flipped_xml, split_ids = _flip_xml_weapon_set_for_ehp_check(xml_text)
        if split_ids:
            alt_measured = ehp_gate.assert_pob_ehp(flipped_xml)
            # Confirm the opposite-set probe actually switched active weapon set in PoB2 when WS1/WS2 differ defensively
            for sid, tk in (("9", "late"), ("10", "chase")):
                if sid in split_ids and tk in measured and tk in alt_measured:
                    sp_el = ET.fromstring(xml_text).findall("./Tree/Spec")[int(sid) - 1]
                    w1_el = sp_el.find("WeaponSet1")
                    w2_el = sp_el.find("WeaponSet2")
                    w1_n = {x for x in (w1_el.attrib.get("nodes", "") if w1_el is not None else "").split(",") if x}
                    w2_n = {x for x in (w2_el.attrib.get("nodes", "") if w2_el is not None else "").split(",") if x}
                    has_def_diff = any(
                        any(
                            k in v10.NODE_STATS.get(nid, {})
                            for k in (
                                "es_pct",
                                "es_flat",
                                "evasion_pct",
                                "evasion_flat",
                                "ev_es_pct",
                                "life_pct",
                                "life_flat",
                                "body_es_inc",
                                "helm_es_inc",
                                "all_res",
                                "fire_res",
                                "cold_res",
                                "light_res",
                                "chaos_res",
                                "max_fire_res",
                                "max_cold_res",
                                "max_light_res",
                                "max_chaos_res",
                            )
                        )
                        for nid in (w1_n ^ w2_n)
                    )
                    if has_def_diff and abs(float(alt_measured[tk]) - float(measured[tk])) < 1e-3:
                        raise RuntimeError(
                            f"Dual-set PoB2 EHP probe failed to switch active weapon set on {tk}: "
                            f"active={measured[tk]} == opposite={alt_measured[tk]}"
                        )
            print(
                f"[POB-EHP] Dual Weapon-Set verified! Active={measured} | Opposite={alt_measured}",
                flush=True,
            )
    root = ET.fromstring(xml_text)
    build = root.find("Build")
    skills = root.find("Skills")
    if build is None or skills is None or skills.get("activeSkillSet") != "10":
        raise ValueError("Expected the Invoker export to open on Chase")
    head, sep, tail = xml_text.partition("</Build>")
    if not sep:
        raise ValueError("Missing </Build> closing tag in Invoker PoB2 XML")
    head = re.sub(r'[ \t]*<PlayerStat\s+stat="TotalEHP"\s+value="[^"]*"\s*/>\r?\n?', "", head)
    head = head.removesuffix("  ")
    if head and not head.endswith("\n"):
        head += "\n"
    published = f'{head}    <PlayerStat stat="TotalEHP" value="{measured["chase"]}" />\n  </Build>{tail}'
    if ehp_gate.compute_xml_gameplay_hash(published) != ehp_gate.compute_xml_gameplay_hash(xml_text):
        raise ValueError("Updating the EHP display changed verified gameplay data")
    if ehp_gate.has_live_pob_ehp_env():
        results_doc["pob_ehp_verification"] = ehp_gate.make_pob_ehp_verification_record(
            published, measured, pob2_version=ehp_gate.detect_pob2_version("unknown")
        )
    return published


def main() -> None:
    pack = assemble_invoker_pack()
    build_ver = pack["build_ver"]
    res_all = pack["res_all"]
    xml_text = pack["xml_text"]
    stages_data = pack["stages_data"]
    early_items = pack["early_items"]
    mid_items = pack["mid_items"]
    late_items = pack["late_items"]
    chase_items = pack["chase_items"]
    res_by_stage = pack["res_by_stage"]
    respec_counts = pack["respec_counts"]
    stage_transitions = pack["stage_transitions"]

    upload = "--no-upload" not in sys.argv
    # Hard raw headless PoB2 TotalEHP gate BEFORE live publish (Late >= 12000, Chase > 15000 unrounded;
    # offline CI without PoB validates exact gameplay-content-bound raw PoB2 verification record).
    xml_text = verified_share_xml(xml_text, res_all, upload=upload)

    sync_res = se.sync_pob_links_and_manifest(
        xml_text,
        pob_dir=POB_DIR,
        stem="invoker",
        link_key="invoker_dagger_v71_10stage",
        upload=upload,
        alias_keys=("invoker", "invoker_dagger_v10_10stage"),
        fallback_keys=("invoker_dagger_v10_10stage",),
    )
    url = sync_res.pob_url
    # Persist only the live measurement. Assembly may have added transient
    # fields to res_all, and an offline build must never mint its own proof.
    if ehp_gate.has_live_pob_ehp_env():
        disk = json.loads(RES_JSON.read_text())
        proof = res_all["pob_ehp_verification"]
        if disk.get("pob_ehp_verification") != proof:
            disk["pob_ehp_verification"] = proof
            ehp_gate.atomic_write_json(RES_JSON, disk, trailing_newline=True)

    STAGES_DIR.mkdir(parents=True, exist_ok=True)
    for old in STAGES_DIR.glob("*.build"):
        old.unlink()

    pack_cc = resolve_pack_campaign_choices(res_by_stage[10])
    for sd in stages_data:
        s = sd["stage"]
        custom_jws = sd.get("custom_jewels") or []
        disc_s = sd.get("disconnected_nodes") or []
        passives_arr = build_stage_passives_with_jewels(
            sd["reg_nodes"],
            sd["asc_nodes"],
            sd["travel_map"],
            custom_jws,
            disconnected_nodes=disc_s,
            ws1_nodes=sd.get("ws1_nodes") or (),
            ws2_nodes=sd.get("ws2_nodes") or (),
            asc_notes=_monk_stage_asc_notes(sd["asc_nodes"], sd.get("lucid_flame")),
        )
        desc = stage_description(
            s,
            respec_counts,
            res_stage=res_by_stage.get(s),
            stage_transitions=stage_transitions,
            sbar=sd["sbar"],
            asc_nodes=sd["asc_nodes"],
            campaign_meta=sd.get("campaign_meta"),
            karui_lesson=pack_cc.karui_lesson,
            campaign_choices=pack_cc,
        )
        _ch_res_se = res_by_stage.get(10) or {}
        _act2_asc_se = next((x["asc_nodes"] for x in stages_data if int(x["stage"]) >= 2 and x.get("asc_nodes")), ())
        _se_asc_key = (
            v7sim.infer_ascendancy_from_nodes(sd["asc_nodes"])
            if sd["asc_nodes"]
            else (
                v7sim.infer_ascendancy_from_nodes(_act2_asc_se)
                if _act2_asc_se
                else (
                    v7sim.normalize_monk_ascendancy(_ch_res_se.get("ascendancy"))
                    if _ch_res_se.get("ascendancy")
                    else v7sim.infer_ascendancy_from_nodes(_ch_res_se.get("asc_nodes"), _ch_res_se.get("asc_overrides"))
                )
            )
        )
        _se_asc_id = str(v7sim.MONK_ASCENDANCIES[_se_asc_key]["id"])
        _se_brand = (
            "Invoker Dagger" if _se_asc_key == "invoker" else f"{v7sim.MONK_ASCENDANCIES[_se_asc_key]['name']} Dagger"
        )
        prev_ws = (stages_data[s - 2].get("campaign_meta") or {}).get("weapon_style") if (s >= 2 and s <= 6) else None
        skills_arr_out = []
        for sk_name, sups, note in sd["sbar"]:
            note_out = note
            if s <= 6 and sk_name in ("Herald of Ash", "Herald of Thunder", "Herald of Blood"):
                _h_glv = max_legal_gem_lv(
                    sk_name,
                    sd["char_lv"],
                    *sd["attrs"],
                    cap_override=skill_level_cap(s, sk_name),
                )
                if f"Lv{_h_glv}" not in note_out:
                    note_out = note_out.rstrip(".") + f" (Lv{_h_glv})."
            skills_arr_out.append(
                {
                    "id": GEM_META[sk_name]["id"],
                    "level_interval": [1, 100],
                    "additional_text": note_out,
                    "support_skills": [{"id": GEM_META[sn]["id"], "level_interval": [1, 100]} for sn in sups],
                }
            )
        doc = se.assemble_build_stage_doc(
            name=f"{sd['name'].removeprefix('Invoker Dagger ').removesuffix(' Endgame')} - {_se_brand}",
            author=f"PoE2 1.0 {_se_brand} v{build_ver} 10-Stage Pack",
            link=url,
            description=desc,
            ascendancy=_se_asc_id,
            passives=passives_arr,
            skills=skills_arr_out,
            inventory_slots=stage_gear_slots(
                s,
                early_items,
                mid_items,
                late_items,
                chase_items,
                res_stage=res_by_stage.get(s),
                campaign_meta=sd.get("campaign_meta"),
                campaign_items=sd.get("campaign_items"),
                prev_weapon_style=prev_ws,
            ),
            schema_path=SCHEMA_PATH,
        )
        (STAGES_DIR / sd["fname"]).write_text(json.dumps(doc, indent=2) + "\n")

    late_doc = json.loads((STAGES_DIR / "Invoker_Dagger_Late_Endgame.build").read_text())
    _late_asc_res = res_by_stage.get(9) or {}
    _late_asc_k = (
        v7sim.normalize_monk_ascendancy(_late_asc_res.get("ascendancy"))
        if _late_asc_res.get("ascendancy")
        else v7sim.infer_ascendancy_from_nodes(_late_asc_res.get("asc_nodes"), _late_asc_res.get("asc_overrides"))
    )
    _late_brand = (
        "Invoker Dagger" if _late_asc_k == "invoker" else f"{v7sim.MONK_ASCENDANCIES[_late_asc_k]['name']} Dagger"
    )
    late_doc["name"] = f"{_late_brand} (Late Summary)"
    (OUT_ROOT / "Invoker_ShadowAssault_Eclipse_1.0.build").write_text(json.dumps(late_doc, indent=2) + "\n")
    print(f"ALL 10 INVOKER DAGGER v{build_ver} STAGES BUILT, DRAFT 2020-12 SCHEMA-VALIDATED & LEGALITY-ASSERTED!")


if __name__ == "__main__":
    main()
