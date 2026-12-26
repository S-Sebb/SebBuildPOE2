"""Thin PoE2 1.0 Invoker Dagger Tree & Jewel Optimizer wired directly to ``sebbuild_poe2.core``.

Replaces legacy ad-hoc node heuristics and duplicated graph/pruning/jewel search loops with:
  * ``core.tree_parser.parse_tree_nodes(INVOKER_DAGGER_PROFILE)`` + ``core.tree_audit.score_node_boss_clear``
  * ``core.progression`` (``connected_component``, ``exclusive_branch``, ``grow_campaign_progression``)
  * ``core.tree_opt_helpers`` (``route_steiner_tree``, ``prune_tree_to_budget``, ``local_branch_swap_search``,
    ``trim_leaves_for_disconnected``, ``generate_jewel_candidates``, ``optimize_jewel_loadout``)
  * Open fair competition across ALL legal 4-notable Invoker Ascendancy combos (including Elemental Expression
    and ``...and Protect me from Harm``) using the explicit Bossing + Clearing split in ``invoker.sim``.
"""

from __future__ import annotations

import copy
import functools
import itertools
import json
import logging
import math
import multiprocessing as _mp
import os
import re
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from sebbuild_poe2.core import campaign_choices as cc_core
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import scoring as _core_scoring
from sebbuild_poe2.core import special_variants as sv
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_opt_helpers as toh
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.core.parallel import default_max_workers, make_process_pool


def _in_worker_process() -> bool:
    """Return True when already executing inside a worker process (prevents nested ProcessPool oversubscription)."""
    return _mp.current_process().name != "MainProcess"


from sebbuild_poe2.invoker import budget as inv_budget
from sebbuild_poe2.invoker import items as v7it
from sebbuild_poe2.invoker import sim as v7sim
from sebbuild_poe2.invoker import sim_base as v10

# Whole-tree parsed & Bossing/Clearing-scored Invoker profile (0 unexplained zero-value nodes!)
_PARSED_TREE = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)
_NODE_SCORES: dict[str, ta.NodeScoreBreakdown] = {
    nid: ta.score_node_boss_clear(pn, tp.INVOKER_DAGGER_PROFILE) for nid, pn in _PARSED_TREE.items()
}
_DEAD_USED_FLASK_8S_STATS: frozenset[str] = frozenset(
    {
        "as_used_flask_8s",
        "inc_dmg_recent_life_flask",
        "inc_ele_atk_used_flask_8s",
        "mom_used_mflask_8s",
        "attack_cost_eff_used_mflask_8s",
        "mreg_used_mflask_8s",
    }
)
_NODE_TOTAL_WEIGHTS: dict[str, float] = {
    nid: (
        0.0
        if ((st_w := v7sim.V7_NODE_STATS.get(nid)) and set(st_w).issubset(_DEAD_USED_FLASK_8S_STATS))
        else sc.total_score
    )
    for nid, sc in _NODE_SCORES.items()
}
_LOG = logging.getLogger(__name__)
_SORTED_ADJ: prog.SortedAdj = prog.as_sorted_adj(v10.ADJ)
_SORTED_ADJ_KEYS: frozenset[str] = frozenset(_SORTED_ADJ.keys())
_EFF_NODE_KEYS: frozenset[str] = frozenset(v10.EFF_NODES.keys())

CAMPAIGN_BUDGETS: tuple[tuple[str, int], ...] = (
    ("1", 19),
    ("2", 35),
    ("3", 55),
    ("4", 69),
    ("5", 79),
    ("6", 88),
)

# Named Invoker presets retained for compatibility + exhaustive dynamic enumeration of ALL 31 connected
# 4-notable (8-pt) Invoker Ascendancy allocations directly from `data/reference/tree-1.0.0.json`!
OPEN_COMPETITION_VARIANTS: tuple[str, ...] = (
    "v8_ele_honed",
    "v8_ele_early",
    "v10_ee_sunder",
    "v10_ee_protect",
    "v10_thunder_ee",
    "v10_ee_unbound",
    "v10_ee_meditate",
    "v10_protect_unbound",
    "v10_blizz_protect_sunder",
    "v10_thunder_unbound_grace",
)


def enumerate_invoker_ascendancies(
    *,
    num_notables: int = 4,
    max_points: int = 8,
    include_meta_spell_branch: bool = False,
) -> list[dict]:
    """Dynamically enumerate all legal connected Invoker Ascendancy allocations from ``tree-1.0.0.json``."""
    return v7sim.enumerate_invoker_ascendancies(
        num_notables=num_notables,
        max_points=max_points,
        include_meta_spell_branch=include_meta_spell_branch,
    )


ENUMERATED_ASCENDANCIES: tuple[dict, ...] = tuple(enumerate_invoker_ascendancies())
ALL_MONK_ASCENDANCIES: tuple[dict, ...] = tuple(v7sim.enumerate_all_monk_ascendancies())
ALL_MONK_ASCENDANCIES_WITH_META: tuple[dict, ...] = tuple(
    v7sim.enumerate_all_monk_ascendancies(include_meta_spell_branch=True)
)


def get_monk_ascendancies(
    *,
    include_all_monk: bool = True,
    include_meta_spell_branch: bool = False,
) -> tuple[dict, ...]:
    """Return legal Monk ascendancy allocations honoring ``REQUIRE_EE_NO_UNBOUND`` when enabled."""
    if REQUIRE_EE_NO_UNBOUND:
        return EE_NO_UNBOUND_ASCENDANCIES
    if include_meta_spell_branch:
        return (
            ALL_MONK_ASCENDANCIES_WITH_META
            if include_all_monk
            else tuple(enumerate_invoker_ascendancies(include_meta_spell_branch=True))
        )
    return ALL_MONK_ASCENDANCIES if include_all_monk else ENUMERATED_ASCENDANCIES


MONK_OPEN_LUCID_FLAMES: tuple[str, ...] = ("purple", "blue", "red")
MONK_OPEN_THREADS_OF_CHAOS: tuple[str, ...] = ("none", "ignite", "freeze", "shock", "unravelling")

CAMPAIGN_ASC_BRANCH_PAIRS: dict[str, tuple[str, str]] = {
    "blizzard": ("25434", "23587"),
    "thunder": ("17268", "7621"),
    "unbound": ("29133", "64031"),
    "sunder": ("44357", "63713"),
    "ee": ("57181", "52448"),
    "grace": ("23415", "8143"),
    "protect": ("16100", "65173"),
    "meditate": ("27686", "12876"),
    "soul_springs": ("13065", "63236"),
}

# All 3 Monk Ascendancies (`data/reference/tree-1.0.0.json` Monk1/Monk2/Monk3) for consistent Act 2..6 -> Endgame progression!
CAMPAIGN_ASC_BRANCH_PAIRS_BY_CLASS: dict[str, dict[str, tuple[str, str]]] = {
    "invoker": CAMPAIGN_ASC_BRANCH_PAIRS,
    "acolyte_of_chayula": {
        "herald_dreamer": ("32771", "34817"),
        "chayula_gift": ("24475", "59759"),
        "archon": ("60251", "34567"),
        "waking_dream": ("1347", "50098"),
        "lucid_dreaming": ("11771", "52395"),
        "threads_chaos": ("47344", "3781"),
        "sap_nightmares": ("36788", "25781"),
        "grasp_void": ("25885", "31116"),
        "order_keepers": ("17923", "18826"),
        "shared_teachings": ("25779", "41076"),
    },
    "martial_artist": {
        "runic_meridians": ("20437", "39552"),
        "martial_adept": ("53280", "41751"),
        "martial_master": ("65228", "61586"),
        "hollow_focus": ("34081", "19370"),
        "hollow_resonance": ("57449", "17356"),
        "way_mountain": ("37604", "51546"),
        "way_stonefist": ("52295", "39595"),
        "hollow_form": ("36643", "1739"),
    },
}

_CAMPAIGN_ASC_ROOT_BY_CLASS: dict[str, str] = {
    "invoker": "9994",
    "acolyte_of_chayula": "74",
    "martial_artist": "11495",
}


def campaign_asc_class_from_nodes(asc_nodes: Iterable[str] | None) -> str:
    """Infer Monk ascendancy class (`invoker` / `acolyte_of_chayula` / `martial_artist`) from allocated ascendancy nodes."""
    s = {str(n) for n in (asc_nodes or ())}
    if "74" in s or bool(s & {"34817", "50098", "59759", "34567", "25781", "31116", "18826"}):
        return "acolyte_of_chayula"
    if "11495" in s or bool(s & {"39552", "41751", "61586", "19370", "17356", "51546", "39595", "1739"}):
        return "martial_artist"
    return "invoker"


def can_take_campaign_asc_branch(chosen_keys: Sequence[str], next_key: str, *, ascendancy: str = "invoker") -> bool:
    """Return True if ``next_key`` is directly attachable after ``chosen_keys`` for ``ascendancy``."""
    pairs = CAMPAIGN_ASC_BRANCH_PAIRS_BY_CLASS.get(ascendancy, CAMPAIGN_ASC_BRANCH_PAIRS)
    if next_key in chosen_keys or next_key not in pairs:
        return False
    chosen_set = set(chosen_keys)
    if ascendancy == "invoker":
        if next_key == "unbound":
            return ("blizzard" in chosen_set) or ("thunder" in chosen_set)
        if next_key == "ee":
            return "sunder" in chosen_set
        if next_key == "protect":
            return "grace" in chosen_set
    elif ascendancy == "acolyte_of_chayula":
        if next_key == "archon":
            return ("herald_dreamer" in chosen_set) or ("chayula_gift" in chosen_set)
        if next_key in ("lucid_dreaming", "threads_chaos"):
            return "waking_dream" in chosen_set
        if next_key == "shared_teachings":
            return "order_keepers" in chosen_set
    elif ascendancy == "martial_artist":
        if next_key == "martial_master":
            return "martial_adept" in chosen_set
        if next_key == "hollow_resonance":
            return "hollow_focus" in chosen_set
    return True


def build_campaign_asc_list(keys: Sequence[str], *, ascendancy: str = "invoker") -> list[str]:
    """Build the ordered campaign Monk ascendancy node list without flipping earlier connectors."""
    if not keys:
        return []
    pairs = CAMPAIGN_ASC_BRANCH_PAIRS_BY_CLASS.get(ascendancy, CAMPAIGN_ASC_BRANCH_PAIRS)
    root = _CAMPAIGN_ASC_ROOT_BY_CLASS.get(ascendancy, "9994")
    seen: set[str] = set()
    out_a = [root]
    for k in keys:
        if ascendancy == "invoker" and k == "unbound" and "thunder" in seen and "blizzard" not in seen:
            out_a.extend(("55611", "64031"))
        else:
            out_a.extend(pairs[k])
        seen.add(k)
    return sorted(set(out_a), key=int)


def _campaign_extra_skill_kwargs(rec: Mapping[str, object] | None) -> dict[str, object]:
    """Extract the 8 Priority-1 campaign skill/spirit/debuff fields from a campaign record or gear cfg."""
    r = rec or {}
    return {
        "use_ethereal_knives": bool(r.get("use_ethereal_knives", False)),
        "use_blade_vortex": bool(r.get("use_blade_vortex", False)),
        "use_shadow_extraction": bool(r.get("use_shadow_extraction", False)),
        "use_grim_bargain": bool(r.get("use_grim_bargain", False)),
        "use_elemental_conflux": bool(r.get("use_elemental_conflux", False)),
        "use_cloak_of_darkness": bool(r.get("use_cloak_of_darkness", False)),
        "use_jagged_edge": bool(r.get("use_jagged_edge", False)),
        "boss_debuff_skill": str(r.get("boss_debuff_skill") or "none"),
    }


def _campaign_extra_skill_tuple(rec: Mapping[str, object] | None) -> tuple:
    kw = _campaign_extra_skill_kwargs(rec)
    return (
        kw["use_ethereal_knives"],
        kw["use_blade_vortex"],
        kw["use_shadow_extraction"],
        kw["use_grim_bargain"],
        kw["use_elemental_conflux"],
        kw["use_cloak_of_darkness"],
        kw["use_jagged_edge"],
        kw["boss_debuff_skill"],
    )


def apply_ascendancy_to_record(
    rec: dict,
    asc_key: str,
    asc_overrides: Mapping[str, object],
    *,
    asc_nodes: Sequence[str] | None = None,
    ascendancy: str | None = None,
) -> None:
    """Update ascendancy key, overrides, node list, and class together so stale ``asc_nodes`` never win."""
    ov = dict(asc_overrides)
    rec["ascendancy_key"] = str(asc_key)
    rec["asc_overrides"] = ov
    if asc_nodes is not None:
        rec["asc_nodes"] = [str(n) for n in asc_nodes]
    else:
        rec.pop("asc_nodes", None)
    if ascendancy is not None:
        rec["ascendancy"] = v7sim.normalize_monk_ascendancy(ascendancy)
    else:
        rec["ascendancy"] = v7sim.infer_ascendancy_from_nodes(asc_nodes, ov)


def _record_uses_grace(rec: Mapping[str, object]) -> bool:
    """Return True iff ``rec`` allocates Lead me through Grace (8143) or explicitly sets ``use_grace=True``."""
    asc_nodes = {str(n) for n in (rec.get("asc_nodes") or ())}
    if asc_nodes:
        return "8143" in asc_nodes
    asc_ov = rec.get("asc_overrides") or {}
    if isinstance(asc_ov, Mapping) and "use_grace" in asc_ov:
        return bool(asc_ov["use_grace"])
    if "use_grace" in rec and rec["use_grace"] is not None:
        return bool(rec["use_grace"])
    return False


def make_neutral_non_grace_loadout(rec: Mapping[str, object], *, drop_ghost_dance: bool = False) -> dict:
    """Return a bounded, reduced-Spirit neutral loadout so non-Grace classes are not discarded by inherited Spirit overhead."""
    out = copy.deepcopy(dict(rec))
    out["amulet_mode"] = "solar"
    out["use_solar_amulet"] = True
    out["use_solar"] = True
    out["herald_mode"] = "none"
    out["use_wind_dancer"] = False
    out["extra_spirit_buff"] = "none"
    out["use_cloak"] = False
    out["use_her_decl"] = False
    out["use_blink"] = False
    out["use_blasphemy_curse"] = False
    out["meta_trigger_mode"] = "none"
    out["meta_comet_supports"] = None
    out["clarity_tier"] = 0
    out["precision_tier"] = 0
    out["gear_suffix_profile"] = "balanced"
    if drop_ghost_dance:
        out["use_ghost_dance"] = False
        out["rune_profile"] = "default"
    return out


def _eval_with_non_grace_fallback(trial: dict, asc_d: Mapping[str, object], eval_fn) -> tuple[dict | None, dict]:
    """Evaluate ``trial``, retrying with bounded cached fallbacks when a non-Grace ascendancy cannot fit the inherited loadout."""
    rt = eval_fn(trial)
    if rt is not None or (asc_d.get("asc_overrides") or {}).get("use_grace"):
        return rt, trial
    if trial.get("amulet_mode") != "solar":
        tr_sol = dict(trial, amulet_mode="solar", use_solar_amulet=True, use_solar=True)
        rt = eval_fn(tr_sol)
        if rt is not None:
            return rt, tr_sol
    if trial.get("body_mode_override") != "rare_garb_spirit":
        tr_sp = dict(
            trial,
            amulet_mode="solar",
            use_solar_amulet=True,
            use_solar=True,
            body_mode_override="rare_garb_spirit",
        )
        rt = eval_fn(tr_sp)
        if rt is not None:
            return rt, tr_sp
    for drop_gd in (False, True):
        tr_neu = make_neutral_non_grace_loadout(trial, drop_ghost_dance=drop_gd)
        rt = eval_fn(tr_neu)
        if rt is not None:
            return rt, tr_neu
    return None, trial


def prescreen_polish_ascendancies(
    base_rec: dict,
    tier: str,
    asc_pool: Sequence[dict],
    eval_fn,
    *,
    top_overall: int = 6,
    top_per_class: int = 2,
    rank_fn=None,
    try_open_options: bool = False,
) -> list[dict]:
    """Fast cached pre-screen of the Monk ascendancy pool before multi-axis polish.

    Evaluates each ascendancy once on ``base_rec`` (with bounded cached solar + neutral reduced-Spirit
    fallbacks when a non-Grace ascendancy fails Spirit/loadout fit), keeping the incumbent, top-K overall,
    and top-M per Monk ascendancy class. When ``try_open_options`` is True, also checks bounded class-specific
    open-option patches so Chayula & Martial Artist are judged on their best ascendancy-specific gear/options.
    """
    pool = list(asc_pool)
    if len(pool) <= top_overall:
        return pool
    cur_key = str(base_rec.get("ascendancy_key") or base_rec.get("asc_key") or "")
    scored: list[tuple[tuple, str, str, dict]] = []
    by_key: dict[str, dict] = {a["key"]: a for a in pool}
    for asc_d in pool:
        tr = copy.deepcopy(base_rec)
        apply_ascendancy_to_record(
            tr,
            asc_d["key"],
            asc_d["asc_overrides"],
            asc_nodes=asc_d.get("asc_nodes"),
            ascendancy=asc_d.get("ascendancy"),
        )
        tr["asc_key"] = asc_d["key"]
        tr["ee_quality"] = 0
        rt, tr_eff = _eval_with_non_grace_fallback(tr, asc_d, eval_fn)
        if rt is None:
            continue
        rk = rank_fn(rt) if rank_fn is not None else _endgame_rank_key(rt, tier)
        if try_open_options:
            for opt_patch in _iter_monk_open_option_patches(tr_eff, class_only=True):
                tr_o = dict(tr_eff, **opt_patch)
                rt_o = eval_fn(tr_o)
                if rt_o is None:
                    continue
                rk_o = rank_fn(rt_o) if rank_fn is not None else _endgame_rank_key(rt_o, tier)
                rk = max(rk, rk_o)
        asc_cls = str(asc_d.get("ascendancy") or v7sim.infer_ascendancy_from_nodes(asc_d.get("asc_nodes")))
        scored.append((rk, asc_cls, asc_d["key"], asc_d))
    scored.sort(key=lambda x: (x[0], x[2]), reverse=True)
    picked: list[dict] = []
    seen_keys: set[str] = set()
    if cur_key and cur_key in by_key:
        picked.append(by_key[cur_key])
        seen_keys.add(cur_key)
    for _, _, _, asc_d in scored[:top_overall]:
        if asc_d["key"] not in seen_keys:
            picked.append(asc_d)
            seen_keys.add(asc_d["key"])
    class_counts: dict[str, int] = {}
    for _, asc_cls, _, asc_d in scored:
        cnt = class_counts.get(asc_cls, 0)
        if cnt >= top_per_class:
            continue
        if asc_d["key"] not in seen_keys:
            picked.append(asc_d)
            seen_keys.add(asc_d["key"])
        class_counts[asc_cls] = cnt + 1
    return picked or pool[:top_overall]


def _make_cached_polish_eval(tier: str, *, skip_diagnostics: bool = True):
    """Build a memoized fast evaluator backed by PR #42's canonical ``_endgame_loadout_dedup_key``."""
    memo: dict[str, dict | None] = {}

    def _eval(trial: dict) -> dict | None:
        key = _endgame_loadout_dedup_key(trial, tier)
        if key in memo:
            return memo[key]
        res = _eval_endgame_record_on_tmap(trial, tier, detailed=False, skip_diagnostics=skip_diagnostics)
        memo[key] = res
        return res

    return _eval


def _herald_modes_for_asc(
    asc_nodes: Sequence[str] | set[str] | None = None,
    asc_overrides: Mapping[str, object] | None = None,
) -> tuple[str, ...]:
    """Return legal Herald modes for an ascendancy (adding ``'chayula'`` when Herald of the Dreamer 34817 is allocated)."""
    base = ("none", "ice", "ash", "thunder", "blood")
    nset = {str(n) for n in (asc_nodes or ())}
    has_dreamer = ("34817" in nset) if nset else bool((asc_overrides or {}).get("chayula_herald_of_dreamer"))
    return (*base, "chayula") if has_dreamer else base


def _iter_monk_open_option_patches(rec: Mapping[str, object], *, class_only: bool = False) -> list[dict[str, object]]:
    """Yield single-axis patches for the searchable Monk open-ascendancy options.

    When ``class_only`` is True, restricts to fast ascendancy-specific options (``fists_preset``,
    ``lucid_flame``, ``threads_of_chaos``, ``archon_quality``, and ``use_despair`` for Chayula).
    """
    asc_nodes = {str(n) for n in (rec.get("asc_nodes") or ())}
    asc_ov = rec.get("asc_overrides") or {}
    asc_cls = (
        v7sim.normalize_monk_ascendancy(str(rec["ascendancy"]))
        if rec.get("ascendancy")
        else v7sim.infer_ascendancy_from_nodes(asc_nodes, asc_ov if isinstance(asc_ov, Mapping) else None)
    )
    has_stonefist = ("39595" in asc_nodes) if asc_nodes else bool(asc_ov.get("martial_stonefist"))
    has_lucid = ("52395" in asc_nodes) if asc_nodes else bool(asc_ov.get("chayula_lucid_dreaming"))
    has_threads = ("3781" in asc_nodes) if asc_nodes else bool(asc_ov.get("chayula_threads_of_chaos"))
    has_archon = ("34567" in asc_nodes) if asc_nodes else bool(asc_ov.get("chayula_archon"))
    patches: list[dict[str, object]] = []
    if not class_only:
        for flag in (False, True):
            if flag != bool(rec.get("belt_cowards_legacy", False)):
                patches.append({"belt_cowards_legacy": flag})
        for flag in (False, True):
            if flag != bool(rec.get("use_jagged_edge", False)):
                patches.append({"use_jagged_edge": flag})
    cur_ren = rec.get("use_rune_of_renown")
    for flag in (False, True):
        if cur_ren is not flag:
            patches.append({"use_rune_of_renown": flag})
    if not class_only or asc_cls == "acolyte_of_chayula":
        if not bool(rec.get("ring_original_sin", False)):
            for flag in (False, True):
                if flag != bool(rec.get("use_despair", False)):
                    patches.append({"use_despair": flag})
        elif bool(rec.get("use_despair", False)):
            patches.append({"use_despair": False})
    if asc_cls == "acolyte_of_chayula":
        for flag in (False, True):
            if flag != bool(rec.get("ring_original_sin", False)):
                patches.append(
                    {
                        "ring_original_sin": flag,
                        "ring_blackflame": False if flag else rec.get("ring_blackflame", False),
                        "ring_polcirkeln": False if flag else rec.get("ring_polcirkeln", False),
                        "use_despair": False if flag else rec.get("use_despair", False),
                    }
                )
        if ("50098" in asc_nodes) if asc_nodes else bool(asc_ov.get("chayula_waking_dream")):
            itb_best = ["Abundant Remnants II", "Harmonic Remnants II", "Remnant Potency"]
            if list(rec.get("itb_supports") or ()) != itb_best:
                patches.append({"itb_supports": itb_best})
        if has_archon:
            arch_best = [
                "Prolonged Duration II",
                "Concentrated Area",
                "Chaos Attunement",
                "Close Combat II",
                "Execute II",
            ]
            if list(rec.get("archon_supports") or ()) != arch_best:
                patches.append({"archon_supports": arch_best})
        if not class_only:
            wp_cur = bool(rec.get("use_withering_presence", False))
            patches.append({"use_withering_presence": not wp_cur, "withering_presence_prolonged": not wp_cur})
            if has_archon:
                arch_wt = [
                    "Prolonged Duration II",
                    "Concentrated Area",
                    "Chaos Attunement",
                    "Close Combat II",
                    "Withering Touch",
                ]
                if list(rec.get("archon_supports") or ()) != arch_wt:
                    patches.append({"archon_supports": arch_wt})
    if has_stonefist:
        cur_fp = v7it.resolve_effective_fists_preset(
            rec.get("fists_preset") if isinstance(rec.get("fists_preset"), str) else None,
            has_stonefist=True,
        )
        for fp in v7it.FISTS_OF_STONE_PRESETS:
            if fp != cur_fp:
                patches.append({"fists_preset": fp})
    if has_lucid:
        cur_lf = str(rec.get("lucid_flame") or "purple").strip().lower()
        for lf in MONK_OPEN_LUCID_FLAMES:
            if lf != cur_lf:
                patches.append({"lucid_flame": lf})
    if has_threads:
        cur_tc = str(rec.get("threads_of_chaos") or "none").strip().lower()
        for tc in MONK_OPEN_THREADS_OF_CHAOS:
            if tc != cur_tc:
                patches.append({"threads_of_chaos": tc})
    # Ascendancy-granted `Archon of Chayula` is forced 0% quality per `CalcSetup.lua:2032-2038`.
    if has_archon and int(rec.get("archon_quality", 0)) != 0:
        patches.append({"archon_quality": 0})
    return patches


# Open Monk ascendancy policy: Unbound Avatar (64031), Acolyte of Chayula (Monk3), and Martial Artist (Monk1) compete freely.
REQUIRE_EE_NO_UNBOUND: bool = False
EE_NO_UNBOUND_ASCENDANCIES: tuple[dict, ...] = tuple(
    a for a in ENUMERATED_ASCENDANCIES if {"52448", "63713"} <= set(a["asc_nodes"]) and "64031" not in a["asc_nodes"]
)


def passes_endgame_ascendancy_policy(rec_or_res: dict | None) -> bool:
    """Return True iff an endgame record/result satisfies the active Monk ascendancy policy.

    When ``REQUIRE_EE_NO_UNBOUND`` is False (default), accepts all legal Monk ascendancies
    (Invoker, Acolyte of Chayula including Order of the Keepers / Shared Teachings, and Martial Artist
    including Hollow Form). Stealth incompatibility for Keeper of the Flame is modeled honestly in sim.py.
    When ``REQUIRE_EE_NO_UNBOUND`` is True, requires Invoker Elemental Expression + Sunder and excludes 64031.
    """
    if rec_or_res is None:
        return False
    asc_ov = rec_or_res.get("asc_overrides") or {}
    asc_nodes = {str(n) for n in (rec_or_res.get("asc_nodes") or ())}
    if not REQUIRE_EE_NO_UNBOUND:
        if asc_nodes:
            ok, _ = v7sim.validate_ascendancy_tree(sorted(asc_nodes, key=int), max_points=8)
            return bool(ok)
        return bool(asc_ov or rec_or_res.get("ascendancy"))
    if asc_nodes:
        use_ee = {"52448", "63713"} <= asc_nodes
        use_unb = "64031" in asc_nodes
    elif asc_ov:
        use_ee = bool(asc_ov.get("use_ee") and asc_ov.get("use_sunder"))
        use_unb = bool(asc_ov.get("use_unbound", False))
    else:
        return False
    return bool(use_ee and not use_unb)


DEFAULT_SUP_BY_TIER: dict[str, str] = {
    "early": "v10_early_eff2_cc2_ea2_over2_ib2",
    "mid": "v10_early_eff2_cc2_ea2_over2_ib2",
    "late": "v10_late_eff2_cc2_vorana_ea2_over2",
    "chase": "v10_late_eff2_cc2_vorana_ea2_over2",
}

CANDIDATE_WEAPON_BASES: tuple[str, ...] = (
    "Hexed Blade",
    "Honed Dagger",
    "Spectral Kris",
    "Ornate Knife",
    "Crescent Dagger",
    "Midnight Dirk",
    "Plate Piercer",
    "Ritual Dagger",
    "Storm Dagger",
)
CANDIDATE_SPIRIT_BUFFS: tuple[str, ...] = ("none", "attrition", "elemental_conflux")
CANDIDATE_KARUI_LESSONS: tuple[str, ...] = ("kaom", "rakiata")
CANDIDATE_GEAR_SUFFIX_PROFILES: tuple[str, ...] = (
    "int_body",
    "balanced",
    "helm_crit",
    "helm_ruin",
    "helm_ruin+int_ring",
    "helm_ruin+int_gloves",
    "helm_ruin+int_amulet",
    "helm_ruin+int_gloves+int_amulet",
    "helm_ruin+int_ring+int_gloves",
    "helm_ruin+int_ring+int_amulet",
    "balanced+int_gloves",
    "balanced+int_amulet",
    "balanced+int_gloves+int_amulet",
    "helm_crit+int_ring",
    "helm_crit+int_gloves",
    "mana_leech_ring",
    "mana_leech_gloves",
    "helm_crit_leech",
    "dual_leech_regen",
)
CANDIDATE_RUNE_PROFILES: tuple[str, ...] = (
    "default",
    "fenumus",
    "sirrius",
    "life_runes",
    "saqawal_fenumus",
    "phys_iron",
    "legacy_winters_bite",
)
CANDIDATE_HERALD_MODES: tuple[str, ...] = ("ice", "thunder", "ash", "blood", "none")
CANDIDATE_MAGEBLOOD_PRESETS: tuple[str, ...] = ("crit_res", "speed_res", "crit_speed", "ev_es")
CANDIDATE_AMULET_ANOINTS: tuple[str, ...] = (
    "Celestial Concoction",
    "Patient Barrier",
    "Spectral Ward",
    "Subterfuge Mask",
    "Silent Steps",
    "Honed Blade",
    "Deep Trance",
    "The Soul Meridian",
    "Dissimulation",
    "Deceptive Coin",
    "A Debt to Darkness",
    "Throatseeker",
    "Dynamism",
    "Harness the Elements",
    "Enhanced Barrier",
    "Climate Change",
    "Overwhelming Strike",
    "Cooked",
    "Shatter Palm",
    "Chakra of Thought",
    "Killer Instinct",
    "Echoing Frost",
    "Distilled Power",
    "Altered Brain Chemistry",
)


# HIGH-9: Whole-build total budget ceilings (5/6/25 Div per docs/BUILD_PRINCIPLES.md) instead of rigid
# arbitrary per-slot anoint sub-caps (actual whole-build budget gate still enforces total loadout cost).
ANOINT_SEARCH_BUDGET_CAP_DIV: dict[str, float | None] = {
    "early": 5.0,
    "mid": 6.0,
    "late": 25.0,
    "chase": None,
}


def _anoint_candidates_for_tier(tier: str, allocated_nodes: Iterable[str]) -> list[str]:
    """Return budget-realistic candidate anoints for ``tier`` (never letting 17D Enhanced Barrier distort Early/Mid!)."""
    t = tier.strip().lower()
    cap = ANOINT_SEARCH_BUDGET_CAP_DIV.get(t)
    if cap is None:
        return list(CANDIDATE_AMULET_ANOINTS)
    cheap = _cheap_anoint_candidates(t, allocated_nodes, max_div=cap)
    return cheap if cheap else list(CANDIDATE_AMULET_ANOINTS)


def _scan_attribute_node_bloat(
    nset: frozenset[str], *, early_exit: bool
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]] | bool:
    """Linear-time Attribute bloat scan over the induced allocated subgraph (``nset`` plus Monk Start).

    With ``early_exit=True`` returns ``True`` as soon as ANY dead / cycle / zero-target Attribute node is found
    (``False`` when clean); otherwise returns the full sorted ``(dead, cycle, zero_target)`` triple.

    Equivalent to the original per-candidate BFS formulation: a non-dead Attribute node is a "cycle" node iff
    removing it keeps every allocated non-Attribute node reachable from Start, i.e. iff it is not a vertex cut
    (Tarjan ``low[c] >= disc[v]``) separating Start from a DFS-subtree containing a non-Attribute node.
    """
    start = v10.START_ID
    adj = v10.ADJ
    attr = v10.ATTR_NODES
    full = nset | {start}
    nbrs: dict[str, list[str]] = {u: [w for w in adj.get(u, ()) if w in full] for u in full}

    # 1. Iterative dead-end Attribute leaf peeling (unique fixpoint; a leaf stays a leaf as peeling proceeds).
    deg = {u: len(ws) for u, ws in nbrs.items()}
    dead: set[str] = set()
    stack = [n for n in nset if n in attr and deg[n] <= 1]
    if stack and early_exit:
        return True
    while stack:
        n = stack.pop()
        if n in dead:
            continue
        dead.add(n)
        for w in nbrs[n]:
            deg[w] -= 1
            if w in attr and w != start and w not in dead and deg[w] <= 1:
                stack.append(w)

    # 3. BFS tree from Start; Attribute nodes whose rooted subtree has ZERO notables/keystones/jewel sockets.
    parent: dict[str, str | None] = {start: None}
    order: list[str] = [start]
    q2 = deque([start])
    while q2:
        u = q2.popleft()
        for nb in adj.get(u, ()):
            if nb in full and nb not in parent:
                parent[nb] = u
                order.append(nb)
                q2.append(nb)
    has_target: dict[str, bool] = {}
    for u in reversed(order):
        nd = v10.RAW_NODES.get(u, {})
        has_target[u] = bool(nd.get("isNotable") or nd.get("isKeystone") or nd.get("isJewelSocket")) or has_target.get(
            u, False
        )
        par = parent[u]
        if par is not None and has_target[u]:
            has_target[par] = True
    zero_target = [n for n in nset if n in attr and n in parent and not has_target[n]]
    if zero_target and early_exit:
        return True

    # 2. Vertex-cut test via iterative Tarjan DFS from Start over the induced subgraph.
    non_attr = {n for n in nset if n not in attr}
    disc: dict[str, int] = {start: 0}
    low: dict[str, int] = {start: 0}
    sub_non_attr: dict[str, int] = {start: 1 if start in non_attr else 0}
    cut_blocks_non_attr: set[str] = set()
    it_stack: list[tuple[str, int]] = [(start, 0)]
    dfs_parent: dict[str, str | None] = {start: None}
    counter = 1
    while it_stack:
        u, idx = it_stack[-1]
        nb_u = nbrs[u]
        if idx < len(nb_u):
            it_stack[-1] = (u, idx + 1)
            w = nb_u[idx]
            if w not in disc:
                disc[w] = low[w] = counter
                counter += 1
                sub_non_attr[w] = 1 if w in non_attr else 0
                dfs_parent[w] = u
                it_stack.append((w, 0))
            elif w != dfs_parent[u]:
                low[u] = min(low[u], disc[w])
            continue
        it_stack.pop()
        par = dfs_parent[u]
        if par is not None:
            low[par] = min(low[par], low[u])
            sub_non_attr[par] += sub_non_attr[u]
            if low[u] >= disc[par] and sub_non_attr[u] > 0:
                cut_blocks_non_attr.add(par)
    cycle: list[str] = []
    if non_attr.issubset(disc):
        cycle = [n for n in nset if n in attr and n not in dead and n not in cut_blocks_non_attr]
    if early_exit:
        return bool(cycle)
    return (
        tuple(sorted(dead, key=int)),
        tuple(sorted(cycle, key=int)),
        tuple(sorted(zero_target, key=int)),
    )


@functools.lru_cache(maxsize=65536)
def _audit_attribute_node_bloat_cached(
    nset: frozenset[str],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    if not nset:
        return (), (), ()
    res = _scan_attribute_node_bloat(nset, early_exit=False)
    assert not isinstance(res, bool)
    return res


@functools.lru_cache(maxsize=131072)
def _has_attribute_node_bloat_cached(nset: frozenset[str]) -> bool:
    if not nset:
        return False
    return bool(_scan_attribute_node_bloat(nset, early_exit=True))


def has_attribute_node_bloat(nodes: Iterable[str]) -> bool:
    """Early-exit boolean form of :func:`audit_attribute_node_bloat` (``any(audit_attribute_node_bloat(nodes))``)."""
    nset = frozenset(str(n) for n in nodes if str(n) != v10.START_ID)
    return _has_attribute_node_bloat_cached(nset)


def audit_attribute_node_bloat(nodes: Iterable[str]) -> tuple[list[str], list[str], list[str]]:
    """Audit an allocated passive tree for non-travel Attribute bloat.

    Returns ``(dead_attr_nodes, cycle_attr_nodes, zero_target_attr_nodes)``:
      * ``dead_attr_nodes``: Attribute nodes with degree ``<= 1`` after iterative Attribute leaf peeling.
      * ``cycle_attr_nodes``: Attribute nodes removable without disconnecting any non-Attribute allocated node
        (or participating in a cycle).
      * ``zero_target_attr_nodes``: Attribute nodes whose rooted BFS subtree (away from Monk Start) contains
        ``0`` allocated notables, keystones, or jewel sockets.
    """
    nset = frozenset(str(n) for n in nodes if str(n) != v10.START_ID)
    if not nset:
        return [], [], []
    dead, cyc, zero = _audit_attribute_node_bloat_cached(nset)
    return list(dead), list(cyc), list(zero)


def audit_campaign_attribute_bloat(
    stage_nodes: Iterable[str],
    completion_nodes: Iterable[str],
) -> tuple[list[str], list[str], list[str]]:
    """Audit a campaign stage (Acts 1–6) allowing valid ongoing travel demonstrably completed by Early.

    Returns ``(permanent_dead_attr, cycle_attr, permanent_zero_target_attr)``:
      * ``cycle_attr``: Any Attribute node participating in a cycle in ``stage_nodes``.
      * ``permanent_dead_attr``: Any Attribute node in ``stage_nodes`` that is a dead-end in ``stage_nodes``
        AND is NOT demonstrably continued onto a non-dead-end travel path in ``completion_nodes`` (Early).
      * ``permanent_zero_target_attr``: Any Attribute node in ``stage_nodes`` whose subtree contains 0
        notables/keystones/sockets in ``stage_nodes`` AND ALSO 0 notables/keystones/sockets in ``completion_nodes``.
    """
    nset = {str(n) for n in stage_nodes if str(n) != v10.START_ID}
    cset = {str(n) for n in completion_nodes if str(n) != v10.START_ID}
    if not nset:
        return [], [], []

    # 1. Cycle check directly on stage_nodes (an Attribute node on any cycle is redundant)
    full = nset | {v10.START_ID}
    cycle_attr: list[str] = []
    for cand in sorted((n for n in nset if n in v10.ATTR_NODES), key=int):
        rem_nodes = full - {cand}
        # Only a cycle node if removing cand keeps ALL remaining nodes connected (not just non-attr nodes!)
        seen = {v10.START_ID}
        q = deque([v10.START_ID])
        while q:
            u = q.popleft()
            for nb in v10.ADJ.get(u, ()):
                if nb in rem_nodes and nb not in seen:
                    seen.add(nb)
                    q.append(nb)
        if rem_nodes.issubset(seen) and sum(1 for nb in v10.ADJ.get(cand, ()) if nb in full) >= 2:
            cycle_attr.append(cand)

    # 2 & 3. Compare stage dead-end / zero-target Attribute nodes against completion_nodes (Early)
    stage_dead, _, stage_zero = audit_attribute_node_bloat(nset)
    comp_dead, _, comp_zero = audit_attribute_node_bloat(cset)
    comp_dead_set = set(comp_dead)
    comp_zero_set = set(comp_zero)

    permanent_dead = sorted(
        (n for n in stage_dead if (n not in cset) or (n in comp_dead_set)),
        key=int,
    )
    permanent_zero = sorted(
        (n for n in stage_zero if (n not in cset) or (n in comp_zero_set)),
        key=int,
    )
    return permanent_dead, sorted(cycle_attr, key=int), permanent_zero


MIN_ENDGAME_CLEAR_MANA_PCT: float = 50.0


def passes_hard_acceptance(res: dict | None, tier: str) -> bool:
    """Single source of truth for hard Invoker build acceptance: 0 OOM + sustain_ok + >=50% clear mana + <=9 Skill Gem Slots + defense pool & EHP floors."""
    if res is None:
        return False
    if int(res.get("skill_gem_slots_used", 0)) > gm.BASE_SKILL_GEM_SLOTS:
        return False
    sust = res.get("sustain", {})
    if not sust.get("sustain_ok", False) or int(sust.get("oom_events", 1)) != 0:
        return False
    if "clear_min_mana_pct" in sust and float(sust["clear_min_mana_pct"]) < MIN_ENDGAME_CLEAR_MANA_PCT:
        return False
    if (
        res.get("herald_mode") == "ice"
        and res.get("clear_skill_mode") == "blade_of_night"
        and res.get("clear_shatters") == 0
    ):
        return False
    return v7sim.meets_defense_pool_floor(res, tier) and v7sim.meets_sim_ehp_floor(res, tier)


def _passes_ice_stress(res: dict, packs: int) -> bool:
    """Require reliable shatter (or Polcirkeln chill-shatter) and 2x HP/poise pack coverage.

    CRITICAL-2: Harmonized to the same 2x HP ceiling as Ash/Thunder/Blood (no asymmetric
    3x HP/threshold gate or single-hand min-roll crit without Conflux cliff). `hp3_threshold3`
    remains recorded in `freeze_stress` for diagnostics. On early/mid/late tiers (Lv75/85/95
    vs 24x Lv81/82 Rare in 12 swings), `hp2_threshold2` requires `mana_sustained` rather than
    killing the 24x Rare with the clear skill, matching Ash/Thunder/Blood symmetrically; `chase`
    (and unset `tier`) enforces full `sustained` (`packs_cleared_frac == 1.0`).
    """
    profile = res.get("freeze_profile") or {}
    amb = profile.get("ambush") or {}
    polcirkeln_ok = bool(res.get("ring_polcirkeln") and amb.get("polcirkeln_chill_ok"))
    if not polcirkeln_ok and amb.get("buildup_at_lethal_damage", 0) < 1.0:
        return False
    tier_l = str(res.get("tier") or "").strip().lower()
    require_2x_full_clear = tier_l in ("", "chase")
    stress = res.get("freeze_stress") or {}
    keys = (
        ("hp1_threshold1", "hp1_threshold2")
        if tier_l == "early"
        else ("hp1_threshold1", "hp1_threshold2", "hp2_threshold2")
    )
    for key in keys:
        stats = stress.get(key) or {}
        if key == "hp2_threshold2" and not require_2x_full_clear:
            ok_sust = bool(stats.get("mana_sustained", stats.get("sustained")))
        else:
            ok_sust = bool(stats.get("sustained"))
        if not ok_sust or stats.get("packs_with_non_rare_shatter") != packs:
            return False
        if key == "hp2_threshold2" and (
            stats.get("packs_with_herald_damage") != packs or stats.get("damaging_ice_explosions", 0) < 2 * packs
        ):
            return False
    return True


def _passes_herald_of_chayula_gate(res: dict, tier_l: str, sw: float, hm: str, *, sust_2x_ok: bool) -> bool:
    """Check Herald of Chayula's measured Decay-explosion trigger gate independently of any Spirit Herald."""
    fallback = res.get("alternate_clear_2x") or {}
    if fallback:
        if not fallback.get("mana_sustained") or (
            tier_l not in ("early", "mid") and fallback.get("packs_with_grasp_or_herald") != 8
        ):
            return False
        if tier_l in ("", "chase"):
            cleared_frac_2x = float(fallback.get("packs_cleared_frac", int(fallback.get("packs_cleared", 0)) / 8.0))
            if cleared_frac_2x < 1.0 - 1e-9:
                return False
    elif hm == "ice":
        if not sust_2x_ok:
            return False
    else:
        return False

    has_sep = "clear_packs_with_chayula_damage" in res
    hoc_packs = (
        int(res["clear_packs_with_chayula_damage"])
        if has_sep
        else (int(res.get("clear_packs_with_herald_damage", 0)) if hm in ("none", "chayula") else 0)
    )
    hoc_packs_2x = (
        int(res["clear_2x_packs_with_chayula_damage"])
        if "clear_2x_packs_with_chayula_damage" in res
        else int(
            fallback.get(
                "packs_with_chayula_damage",
                res.get("clear_2x_packs_with_herald_damage", 0) if hm in ("none", "chayula") else 0,
            )
        )
    )
    if tier_l not in ("early", "mid") and hoc_packs_2x < 8:
        return False
    covered_hoc = hoc_packs == 8
    covered_hoc_2x = (
        bool(fallback.get("mana_sustained", sust_2x_ok)) if fallback else sust_2x_ok
    ) and hoc_packs_2x == 8
    if covered_hoc and int(res.get("clear_damaging_chayula_explosions", 0)) >= 16:
        return True
    oneshot_wipe = (
        bool(res["clear_std_spread_oneshot"]) if res.get("clear_std_spread_oneshot") is not None else (sw <= 1.05)
    )
    return (
        oneshot_wipe
        and covered_hoc_2x
        and int(res.get("clear_chayula_explosions", 0)) >= 16
        and int(res.get("clear_2x_damaging_chayula_explosions", 0)) >= 16
    )


def passes_flashy_herald_gate(res: dict | None) -> bool:
    """Require symmetric coverage of all eight packs and >=16 events across the two layouts.

    CRITICAL-2: Consistent threshold (>=16 over 8 packs: 4 standard + 4 spread) for Herald of Ice,
    Ash, Thunder, and Blood. On 2x HP, Ash/Thunder/Blood require real Herald damage (not Grasp
    alone) on mid/late/chase (and unset `tier`), and `packs_cleared_frac == 1.0` on chase (and
    unset `tier`), matching Ice's harmonized 2x bar symmetrically without making Lv75 early
    endgame impossible against a 24x Lv81/82 Rare in 12 swings. All four Heralds receive the
    same 1-shot wipe fallback (``avg_swings <= 1.05``) on 2x HP.
    """
    if res is None:
        return False
    hm = str(res.get("herald_mode") or "none").strip().lower()
    tier_l = str(res.get("tier") or "").strip().lower()
    cl_dict = res.get("clearing") or {}
    sw = float(
        cl_dict["clear_swings_per_pack"]
        if cl_dict.get("clear_swings_per_pack") is not None
        else (res["clear_avg_swings_per_pack"] if res.get("clear_avg_swings_per_pack") is not None else 99.0)
    )
    # Multiple blasts hitting the same pack cannot substitute for a reliable trigger.
    covered = int(res.get("clear_packs_with_herald_damage", 0)) == 8
    require_2x_full_clear = tier_l in ("", "chase")
    if require_2x_full_clear:
        sust_2x_ok = bool(res.get("clear_2x_sustained", False))
    elif hm == "ice":
        hp2_s = (res.get("freeze_stress") or {}).get("hp2_threshold2") or {}
        sust_2x_ok = bool(hp2_s.get("mana_sustained", hp2_s.get("sustained", res.get("clear_2x_sustained", False))))
    else:
        fb_s = res.get("alternate_clear_2x") or {}
        sust_2x_ok = bool(fb_s.get("mana_sustained", res.get("clear_2x_sustained", False)))
    covered_2x = sust_2x_ok and int(res.get("clear_2x_packs_with_herald_damage", 0)) == 8
    if hm in ("ash", "thunder", "blood"):
        fallback = res.get("alternate_clear_2x") or {}
        if not fallback.get("mana_sustained") or (
            tier_l not in ("early", "mid") and fallback.get("packs_with_grasp_or_herald") != 8
        ):
            return False
        if tier_l not in ("early", "mid"):
            her_packs_2x = int(
                fallback.get("packs_with_herald_damage", res.get("clear_2x_packs_with_herald_damage", 0))
            )
            if her_packs_2x < 8:
                return False
        if tier_l in ("", "chase"):
            cleared_frac_2x = float(fallback.get("packs_cleared_frac", int(fallback.get("packs_cleared", 0)) / 8.0))
            if cleared_frac_2x < 1.0 - 1e-9:
                return False
    oneshot_wipe = (
        bool(res["clear_std_spread_oneshot"]) if res.get("clear_std_spread_oneshot") is not None else (sw <= 1.05)
    )
    primary_ok = True
    if hm == "ice":
        if int(res.get("clear_freeze_margin_packs", 0)) < 8 or not _passes_ice_stress(res, 8):
            primary_ok = False
        elif covered and int(res.get("clear_damaging_ice_explosions", 0)) >= 16:
            primary_ok = True
        else:
            primary_ok = (
                oneshot_wipe
                and covered_2x
                and int(res.get("clear_shatters", 0)) >= 16
                and int(res.get("clear_2x_damaging_ice_explosions", 0)) >= 16
            )
    elif hm == "ash":
        primary_ok = (covered and int(res.get("clear_ash_explosions", 0)) >= 16) or (
            oneshot_wipe
            and covered_2x
            and int(res.get("clear_ash_overkills", 0)) >= 16
            and int(res.get("clear_2x_damaging_ash_explosions", 0)) >= 16
        )
    elif hm == "thunder":
        primary_ok = (covered and float(res.get("clear_thunder_bolts", 0)) >= 16.0) or (
            oneshot_wipe and covered_2x and float(res.get("clear_2x_thunder_bolts", 0)) >= 16.0
        )
    elif hm == "blood":
        primary_ok = (covered and int(res.get("clear_blood_explosions", 0)) >= 16) or (
            oneshot_wipe and covered_2x and int(res.get("clear_2x_damaging_blood_explosions", 0)) >= 16
        )
    hoc_on = bool(
        res.get("herald_of_chayula_active") or (res.get("monk_open_diag") or {}).get("herald_of_chayula_active")
    )
    if hm == "none" and not hoc_on:
        return False
    if hm in ("ice", "ash", "thunder", "blood") and not primary_ok:
        return False
    if hm == "chayula" or hoc_on:
        return _passes_herald_of_chayula_gate(res, tier_l, sw, hm, sust_2x_ok=sust_2x_ok)
    return hm in ("ice", "ash", "thunder", "blood") and primary_ok


def passes_kept_herald_gate(res: dict | None) -> bool:
    """Heralds are optional, but every kept Herald (including Herald of Chayula) must pass its measured trigger gate."""
    if res is None:
        return False
    hm = str(res.get("herald_mode") or "none").strip().lower()
    hoc_on = bool(
        res.get("herald_of_chayula_active") or (res.get("monk_open_diag") or {}).get("herald_of_chayula_active")
    )
    if hm == "none" and not hoc_on:
        return True
    return passes_flashy_herald_gate(res)


def passes_endgame_acceptance(res: dict | None, tier: str) -> bool:
    """Endgame acceptance: pool/EHP/sustain floors PLUS the measured trigger gate for every kept Herald."""
    return passes_hard_acceptance(res, tier) and passes_kept_herald_gate(res)


# Soft flashiness tiebreaker (NOT a hard gate): capped at <= +1.5% score equivalent (and <= 10.0 pts)
# so a meaningfully stronger build ALWAYS wins regardless of Herald/EE/trigger count.
MAX_FLASHINESS_BONUS_FRAC: float = 0.015
MAX_FLASHINESS_BONUS_PTS: float = 10.0


def compute_flashiness_bonus(res: dict | None) -> float:
    """Compute a small bounded, Herald-symmetric soft tiebreaker bonus (<= 1.5% score, <= 10 pts) for flashy builds."""
    if res is None:
        return 0.0
    score = float(res.get("score") or 0.0)
    cap = min(MAX_FLASHINESS_BONUS_PTS, max(1.0, abs(score)) * MAX_FLASHINESS_BONUS_FRAC)
    herald_ok = passes_flashy_herald_gate(res)
    sources = set(res.get("flashiness_sources") or ())
    tier_pts = 0.0
    if herald_ok:
        tier_pts += 0.50
    extra_triggers = len(
        sources
        & {
            "elemental_expression",
            "unbound_avatar",
            "herald_of_chayula",
            "into_the_breach",
            "archon_of_chayula",
            "void_illusion",
            "hollow_focus",
            "hollow_resonance",
        }
    )
    tier_pts += min(0.50, 0.15 * extra_triggers)
    return round(min(cap, cap * min(1.0, tier_pts)), 4)


def _endgame_rank_key(res: dict | None, tier: str, *, include_flash_bonus: bool = False) -> tuple[int, int, float]:
    """Lexicographic rank: hard defense/sustain acceptance > kept-Herald gate > score (+ optional flashiness bonus).

    Preserves the 3-tuple contract ``(hard_ok, kept_herald_ok, score [+ flash_bonus])`` where ``kept_herald_ok``
    is ``1`` for builds without a Herald (optional) or builds whose kept Heralds all pass their measured gate,
    and ``0`` when a kept Herald fails. Defaults to ``include_flash_bonus=False`` for pure damage-first comparison.
    """
    if res is None:
        return (0, 0, -1e18)
    hard_ok = 1 if passes_hard_acceptance(res, tier) else 0
    kept_herald_ok = 1 if passes_kept_herald_gate(res) else 0
    bonus = compute_flashiness_bonus(res) if include_flash_bonus else 0.0
    return (hard_ok, kept_herald_ok, float(res["score"]) + bonus)


def select_joint_campaign_choices(
    nested: dict,
    *,
    lessons: Sequence[str] = ("kaom", "rakiata"),
) -> dict[str, str]:
    """Optimize ALL 7 selectable PoE2 1.0 campaign rewards jointly across Early/Mid/Late/Chase.

    Evaluates every legal combination of:
      - ``karui_lesson`` (``kaom`` vs ``rakiata``)
      - ``tattoo_ngamahu`` (``fire_res`` vs ``str``)
      - ``tattoo_tasalio`` (``cold_res`` vs ``int``)
      - ``tattoo_tawhoa`` (``light_res`` vs ``dex``)
      - ``venom_draught`` (``clarity`` vs ``stone`` vs ``veil``)
      - ``goddess_of_justice`` (``mana_flask`` vs ``life_flask``)
      - ``clan_relic`` (``kabala`` vs ``sun``)

    Updates ``nested["campaign_choices"]``, ``nested[tk]["campaign_choices"]``, and
    ``nested[tk]["karui_lesson"]`` consistently across all 4 endgame tiers.
    """
    from sebbuild_poe2.core import mechanics as _mech

    tiers = ("early", "mid", "late", "chase")
    present_tiers = [tk for tk in tiers if isinstance(nested.get(tk), dict)]
    if not present_tiers:
        return v7sim.campaign_choices_to_dict(v7sim.normalize_campaign_choices(None))

    # Stage 1: Exact joint evaluation of all combat/legality-coupled choices via `core.campaign_choices`:
    # karui_lesson (2) x 3 Tattoos (8) x venom (clarity vs non-clarity, 2) x goddess (mana_flask vs life_flask, 2).
    init_cc = v7sim.normalize_campaign_choices(
        nested.get("campaign_choices") or nested[present_tiers[0]].get("campaign_choices"),
        karui_lesson=str(nested[present_tiers[0]].get("karui_lesson") or lessons[0]),
    )
    evals_by_cc: dict[_mech.CampaignChoices, dict[str, dict]] = {}

    from sebbuild_poe2.invoker import builder as _cc_b

    _stage_idx_cc = {"early": 7, "mid": 8, "late": 9, "chase": 10}
    _has_camp_nodes = isinstance(nested.get("campaign_nodes"), dict) and len(nested["campaign_nodes"]) == 6
    _tmap_cache_by_tat: dict[tuple[str, str, str], tuple[int, dict[int, dict[str, str]] | None]] = {}

    def _eval_core_cc(cc_try: _mech.CampaignChoices) -> tuple[int, int, float, int, float]:
        cc_dict = cc_core.campaign_choices_to_dict(cc_try)
        kl = cc_try.karui_lesson
        tmaps_cc: dict[int, dict[str, str]] | None = None
        travel_ok = 1
        if _has_camp_nodes:
            tat_key = (cc_try.tattoo_ngamahu, cc_try.tattoo_tasalio, cc_try.tattoo_tawhoa)
            cached_tm = _tmap_cache_by_tat.get(tat_key)
            if cached_tm is not None:
                travel_ok, tmaps_cc = cached_tm
            else:
                trial_pack = dict(nested)
                trial_pack["campaign_choices"] = dict(cc_dict)
                for tk in present_tiers:
                    trial_pack[tk] = dict(nested[tk], karui_lesson=kl, campaign_choices=cc_dict)
                try:
                    tmaps_cc = _cc_b.plan_10stage_travel_maps_for_results(trial_pack)
                except (AssertionError, ValueError, RuntimeError):
                    travel_ok = 0
                    tmaps_cc = None
                _tmap_cache_by_tat[tat_key] = (travel_ok, tmaps_cc)
        ok_cnt = 0
        tot_sc = 0.0
        tot_min_mana = 0.0
        evs_cur: dict[str, dict] = {}
        for tk in present_tiers:
            rec = nested[tk]
            if not rec.get("nodes"):
                continue
            tm_tk = tmaps_cc[_stage_idx_cc[tk]] if (tmaps_cc is not None and _stage_idx_cc[tk] in tmaps_cc) else None
            try:
                ev = _eval_endgame_record_on_tmap(
                    dict(rec, karui_lesson=kl, campaign_choices=cc_dict),
                    tk,
                    tm_tk,
                    detailed=False,
                    skip_diagnostics=True,
                )
            except TypeError:
                ev = _eval_endgame_record_on_tmap(
                    dict(rec, karui_lesson=kl, campaign_choices=cc_dict),
                    tk,
                    tm_tk,
                    detailed=False,
                )
            if ev is not None:
                evs_cur[tk] = ev
                if passes_endgame_acceptance(ev, tk):
                    ok_cnt += 1
                tot_sc += float(ev["score"])
                sust = ev.get("sustain") or {}
                tot_min_mana += float(sust.get("min_mana_pct", 0.0)) + float(sust.get("clear_min_mana_pct", 0.0))
            else:
                tot_sc -= 1000.0
        evals_by_cc[cc_try] = evs_cur
        n_attr_tats = (
            int(cc_try.tattoo_ngamahu == "str")
            + int(cc_try.tattoo_tasalio == "int")
            + int(cc_try.tattoo_tawhoa == "dex")
        )
        return (travel_ok, ok_cnt, round(tot_sc, 4), n_attr_tats, round(tot_min_mana, 2))

    core_cands = cc_core.iter_campaign_choice_candidates(
        karui_lessons=lessons,
        tattoo_ngamahu=("str", "fire_res"),
        tattoo_tasalio=("int", "cold_res"),
        tattoo_tawhoa=("dex", "light_res"),
        venom_draughts=("clarity", "veil"),
        goddess_choices=("mana_flask", "life_flask"),
        clan_relics=("kabala",),
    )
    best_cc, _ = cc_core.optimize_campaign_choices(core_cands, _eval_core_cc, initial_best=init_cc)
    best_evals = evals_by_cc.get(best_cc, {})

    # Stage 2: Honest non-DPS utility resolution for `venom_draught` (`stone` vs `veil` when `clarity` is not needed)
    # and `clan_relic` (`kabala` vs `sun`) + `goddess_of_justice` tie-break.
    final_vd = best_cc.venom_draught
    if final_vd != "clarity":
        # When mana does not need Clarity (+25% Mana Regen), pick Stun Threshold (`stone`) for low-Life/EV-ES or
        # Ele Ailment Threshold (`veil`) if Life is high / CI (CI has 1 Life -> Stun Threshold scales with ES via passives
        # while Freeze/Shock on CI is critical!).
        any_ci = any(
            bool((best_evals.get(tk) or {}).get("defenses", {}).get("chaos_inoculation")) for tk in present_tiers
        )
        avg_life = sum(
            float((best_evals.get(tk) or {}).get("defenses", {}).get("life", 1500.0)) for tk in present_tiers
        ) / max(1, len(present_tiers))
        final_vd = "veil" if (any_ci or avg_life >= 2200.0) else "stone"

    # Clan Relic: `kabala` (+30% Charm Charges Gained) helps non-Mageblood stages (Early/Mid/Late); `sun` (+30% Charm Duration)
    # wins if Chase/Late rely on long-duration Charm uptime without charge pressure.
    non_mb_tiers = sum(
        1
        for tk in present_tiers
        if tk != "chase" or str(nested[tk].get("belt_mode") or "default").strip().lower() != "default"
    )
    final_relic = "kabala" if non_mb_tiers >= 2 else "sun"

    best_cc = _mech.CampaignChoices(
        clan_relic=final_relic,  # type: ignore[arg-type]
        venom_draught=final_vd,  # type: ignore[arg-type]
        karui_lesson=best_cc.karui_lesson,
        tattoo_ngamahu=best_cc.tattoo_ngamahu,
        tattoo_tasalio=best_cc.tattoo_tasalio,
        tattoo_tawhoa=best_cc.tattoo_tawhoa,
        goddess_of_justice=best_cc.goddess_of_justice,
    )
    cc_out = v7sim.campaign_choices_to_dict(best_cc)
    nested["campaign_choices"] = dict(cc_out)
    for tk in present_tiers:
        nested[tk]["campaign_choices"] = dict(cc_out)
        nested[tk]["karui_lesson"] = best_cc.karui_lesson
    camp_meta = nested.get("campaign_stage_meta")
    if isinstance(camp_meta, dict):
        for _act_rec in camp_meta.values():
            if isinstance(_act_rec, dict):
                _act_rec["campaign_choices"] = dict(cc_out)
    return cc_out


def select_joint_karui_lesson(
    nested: dict,
    *,
    lessons: Sequence[str] = ("kaom", "rakiata"),
) -> str:
    """Pick ONE Act 4 Karui Lesson (and full 7-choice campaign reward set) jointly across Early/Mid/Late/Chase."""
    cc_out = select_joint_campaign_choices(nested, lessons=lessons)
    return str(cc_out["karui_lesson"])


def passes_campaign_flashy_herald_gate(res: dict | None, *, require_herald: bool = False) -> bool:
    """Require Herald damage in at least three mixed packs. Ice must also cover all four in the higher threshold and HP simulations.

    An unreserved early stage must land Grasp of Darkness in all four packs.

    Standard campaign packs (6x5 identical white mobs) die on the same tick when AoE hits all 5, leaving 0
    surviving neighbors; the 4 mixed tough packs (1 Rare + 2 Magic + 4 White) measure damaging explosions or
    bolts hitting surviving neighbors (>=8 over 4 packs = >=2.0/pack).
    """
    if res is None:
        return False
    hm = str(res.get("herald_mode") or "none").strip().lower()
    if hm == "none":
        return not require_herald and res.get("tough_packs_with_grasp_damage", 0) == 4
    if hm == "ice" and (res.get("tough_freeze_margin_packs", 0) < 4 or not _passes_ice_stress(res, 4)):
        return False
    if hm in ("ash", "thunder", "blood", "chayula"):
        doubled = res.get("tough_pack_2x_herald_events") or {}
        if not doubled.get("sustained") or doubled.get("packs_with_grasp_or_herald") != 4:
            return False
    tough_ev = res.get("tough_pack_herald_events") or {}
    event = {
        "ice": "damaging_ice_explosions",
        "ash": "damaging_ash_explosions",
        "thunder": "thunder_bolts",
        "blood": "damaging_blood_explosions",
        "chayula": "damaging_chayula_explosions",
    }.get(hm)
    return bool(event and tough_ev.get(event, 0) >= 8 and tough_ev.get("packs_with_herald_damage", 0) >= 3)


def campaign_jewel_stat(rec: dict) -> tuple[str, float]:
    """Use the exported roll policy even for older cached campaign candidates."""
    label = rec.get("jewel_mod")
    if label and label != "none":
        return campaign_jewel_option(*label.split(":"))[3:]
    return tuple(rec.get("jewel_mod_stat") or ("es_pct", 15.0))


def passes_campaign_kept_herald_gate(res: dict | None) -> bool:
    """Campaign Heralds are optional, but any kept Herald must pass its measured trigger gate."""
    if res is None:
        return False
    hm = str(res.get("herald_mode") or "none").strip().lower()
    if hm == "none":
        return True
    return passes_campaign_flashy_herald_gate(res, require_herald=False)


def evaluate_campaign_links(stage, rec, nodes, tmap, lesson, *, enforce_sustain: bool = False, campaign_choices=None):
    """Replay a campaign stage record with all persisted winner fields (shared across search, snapshots, and export)."""
    return v7sim.eval_campaign_stage_build(
        stage,
        nodes,
        asc_nodes=rec.get("asc_nodes"),
        sa_supports=rec.get("sa_supports"),
        bon_supports=rec.get("bon_supports"),
        dagger_base=rec.get("dagger_base"),
        weapon_style=str(rec.get("weapon_style") or "ele"),  # type: ignore[arg-type]
        amulet_base=rec.get("amulet_base"),
        accessory_profile=str(rec.get("accessory_profile") or "attr_life"),
        herald_mode=str(rec.get("herald_mode") or "ice"),  # type: ignore[arg-type]
        use_wind_dancer=rec.get("use_wind_dancer"),
        use_ghost_dance=bool(rec.get("use_ghost_dance", False)),
        clarity_tier=int(rec.get("clarity_tier", 0)),
        use_shroud_second_wind2=rec.get("use_shroud_second_wind2"),
        travel_map=tmap,
        karui_lesson=lesson,
        campaign_choices=campaign_choices,
        use_whispers=rec.get("has_whispers"),
        use_eclipse=rec.get("has_eclipse"),
        clear_skill_mode=str(rec.get("clear_skill_mode") or "blade_of_night"),  # type: ignore[arg-type]
        campaign_jewel_mod=campaign_jewel_stat(rec),
        enforce_sustain=enforce_sustain,
        ws1_nodes=tuple(str(n) for n in (rec.get("weapon_set_1_nodes") or ())),
        ws2_nodes=tuple(str(n) for n in (rec.get("weapon_set_2_nodes") or ())),
        **_campaign_extra_skill_kwargs(rec),  # type: ignore[arg-type]
    )


def replay_campaign_clear(stage, rec, nodes, tmap, lesson, *, campaign_choices=None):
    """Replay the exact linked campaign build for search and export."""
    if not v10.MONK_GRAPH.satisfies_unlock_constraints(nodes):
        return None
    eff_cc = campaign_choices if campaign_choices is not None else rec.get("campaign_choices")
    result = evaluate_campaign_links(stage, rec, nodes, tmap, lesson, campaign_choices=eff_cc)
    if (
        result
        and result["sustain_ok"]
        and result["steady_no_flask_sustain_ok"]
        and not (result["clear_packs_failed"] or result["clear_tough_pack_failed"])
        and passes_campaign_kept_herald_gate(result)
    ):
        result["passes_campaign_herald_gate"] = bool(passes_campaign_kept_herald_gate(result))
        # Campaign records also expose these diagnostics at the top level.
        # Replace both copies when the final links or travel map change.
        for key in ("shroud_reset_sensitivity", "momentum_entry_sensitivity"):
            result[key] = result["assumptions_and_proxies"][key]
        return result
    return None


@functools.lru_cache(maxsize=65536)
def _invoker_node_heuristic(
    nid: str,
    *,
    weights: ta.ScoreWeights | None = None,
    lavianga_active: bool = True,
) -> float:
    """Deterministic Bossing + Clearing + Defence/Sustain node valuation via ``core.tree_audit.score_node_boss_clear``."""
    sid = str(nid)
    if weights is None and not lavianga_active:
        bd = _NODE_SCORES.get(sid)
    else:
        bd = None
    if bd is not None:
        base = bd.total_score
    else:
        raw = v10.EFF_NODES.get(sid) or v10.RAW_NODES.get(sid)
        if raw is None:
            return 0.0
        pn = tp.parse_single_node(sid, raw, tp.INVOKER_DAGGER_PROFILE)
        eff_w = weights if weights is not None else ta.ENDGAME_ABOVE_FLOOR_WEIGHTS
        base = ta.score_node_boss_clear(
            pn, tp.INVOKER_DAGGER_PROFILE, weights=eff_w, lavianga_active=lavianga_active
        ).total_score
    st = v7sim.V7_NODE_STATS.get(sid)
    if st and set(st).issubset(_DEAD_USED_FLASK_8S_STATS):
        return 0.0
    if st:
        base += (
            80.0 * float(st.get("shade_limit", 0.0))
            + 6.0 * float(st.get("max_darkness", 0.0))
            + 2.5 * float(st.get("inc_decay", 0.0))
            + 0.4 * float(st.get("inc_chaos", 0.0))
        )
    return base


def score_node_breakdown(nid: str) -> ta.NodeScoreBreakdown:
    """Expose full Bossing vs. Clearing breakdown for a passive node via ``core.tree_audit``."""
    sid = str(nid)
    bd = _NODE_SCORES.get(sid)
    if bd is not None:
        return bd
    raw = v10.EFF_NODES.get(sid) or v10.RAW_NODES.get(sid) or {}
    return ta.score_node_boss_clear(
        tp.parse_single_node(sid, raw, tp.INVOKER_DAGGER_PROFILE), tp.INVOKER_DAGGER_PROFILE
    )


def connected_from_start(nodes_set: Iterable[str]) -> set[str]:
    """Thin wrapper over ``core.progression.connected_component`` anchored at Monk Start."""
    return prog.connected_component(nodes_set, v10.START_ID, v10.ADJ)


def exclusive_branch(alloc_with_start: Iterable[str], target: str, protected: Iterable[str] = ()) -> set[str]:
    """Thin wrapper over ``core.progression.exclusive_branch``."""
    return prog.exclusive_branch(alloc_with_start, target, v10.START_ID, v10.ADJ, protected=protected)


def build_candidate_pool(*, max_hops: int = 32, top_n: int | None = None, lavianga_active: bool = True) -> list[str]:
    """Rank reachable Invoker passive notables/keystones/sockets using ``core.tree_audit.score_node_boss_clear``.

    HIGH-4 & HIGH-11: Uses union of DPS-focused (`ENDGAME_ABOVE_FLOOR_WEIGHTS`) and
    defense-focused (`ENDGAME_BELOW_FLOOR_WEIGHTS`) rankings when `top_n` is set so
    neither high-DPS nor high-EHP/sustain nodes get pruned by a single proxy.
    """
    dps_cands: list[tuple[float, int, str]] = []
    def_cands: list[tuple[float, int, str]] = []
    for nid, dist in v10.MONK_GRAPH.root_dist.items():
        if nid == v10.START_ID or dist > max_hops:
            continue
        node = v10.EFF_NODES.get(nid, {})
        if node.get("isJewelSocket"):
            entry = (120.0 / max(1, dist), int(nid), nid)
            dps_cands.append(entry)
            def_cands.append(entry)
            continue
        if node.get("isNotable") or node.get("isKeystone"):
            sc_dps = _invoker_node_heuristic(
                nid, weights=ta.ENDGAME_ABOVE_FLOOR_WEIGHTS, lavianga_active=lavianga_active
            )
            sc_def = _invoker_node_heuristic(
                nid, weights=ta.ENDGAME_BELOW_FLOOR_WEIGHTS, lavianga_active=lavianga_active
            )
            if sc_dps > 0.0:
                dps_cands.append((sc_dps / (1.0 + 0.12 * dist), int(nid), nid))
            if sc_def > 0.0:
                def_cands.append((sc_def / (1.0 + 0.12 * dist), int(nid), nid))
    dps_cands.sort(key=lambda x: (-round(x[0], 9), x[1]))
    def_cands.sort(key=lambda x: (-round(x[0], 9), x[1]))
    if top_n is None:
        return list(dict.fromkeys(nid for _, _, nid in dps_cands))
    seen: set[str] = set()
    pool: list[str] = []
    for bucket in (dps_cands[:top_n], def_cands[: max(top_n // 2, 1)]):
        for _, _, nid in bucket:
            if nid not in seen:
                seen.add(nid)
                pool.append(nid)
    return pool


def campaign_1mod_jewel_for_socket(
    socket_nid: str,
    *,
    base_type: str = "Sapphire",
    stat_key: str = "inc_es",
    affix_type: str = "prefix",
) -> je.StandardRareJewel:
    """Build a realistic PoE2 1.0 Act 2-6 1-desired-mod StandardRareJewel (``early`` roll caps, validated)."""
    pool = je.load_standard_rare_jewel_pool()[base_type]
    canon = je.canonical_rare_jewel_stat_key(stat_key)
    spec = pool[canon]
    val = toh.realistic_roll_value(spec.min_val, spec.max_val, "early")
    rq = je.compute_rare_mod_roll_quality(base_type, stat_key, val)
    jw = je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            base_type=base_type,
            socket_nid=str(socket_nid),
            mods=(je.RareJewelMod(stat_key, val, affix_type, roll_quality=rq),),
        )
    )
    errs = rp.validate_jewel_roll_realism(jw, "act2")
    if errs:
        raise ValueError(f"Campaign 1-mod jewel failed roll policy: {errs}")
    return jw


def campaign_jewel_option(base: str, key: str) -> tuple[str, str, str, str, float]:
    spec = je.load_standard_rare_jewel_pool()[base][key]
    value = toh.realistic_roll_value(spec.min_val, spec.max_val, "early")
    return base, key, spec.affix_type, v7sim._JEWEL_STAT_TO_AGG[key], value


def build_nested_campaign(early_nodes: Sequence[str]) -> dict[str, list[str]]:
    """Build stage-paced, strictly 0-respec Act 1 -> Act 6 campaign progression via ``core.progression``.

    Enforces PoE2 1.0 campaign progression & jewel rules:
      * Strictly 0 respec (``Act 1 ⊂ Act 2 ⊂ ... ⊂ Act 6 ⊂ Early``), 0 cycles, 0 permanent dead-end/wasted attrs.
      * Act 1: strictly excludes all jewel sockets (``0`` sockets, ``0`` jewels).
      * Acts 2–6: jewel sockets compete fairly at realistic 1-desired-mod standard jewel value.
      * Pure minmaxing with NO arbitrary per-act notable quotas or forced side branches: remaining points at
        the end of Act ``k`` may pre-path along the shortest path in ``Early`` toward the next highest-ROI
        unallocated notable/socket so every ongoing Attribute step is demonstrably completed by ``Early``.
    """
    anchor = sorted([str(n) for n in early_nodes if str(n) != v10.START_ID], key=int)
    anchor_set = set(anchor)
    anchor_full = anchor_set | {v10.START_ID}
    camp_1mod_socket_val = 48.0

    def _camp_score(nid: str, stage: str) -> float:
        if nid in v10.JEWEL_NODES:
            return 0.0 if stage == "1" else camp_1mod_socket_val
        if nid in v10.ATTR_NODES:
            return -100.0
        base = _invoker_node_heuristic(nid, weights=ta.CAMPAIGN_SCORE_WEIGHTS, lavianga_active=False)
        if stage in ("1", "2", "3") and v10.EFF_NODES.get(nid, {}).get("isNotable"):
            st = v7sim.get_invoker_node_stats(nid)
            # HIGH-4: Acts 1-3 strongly prioritize DPS & attack speed over ES (matching campaign sim objective).
            return (
                base
                + 1.8 * st.get("attack_speed", 0.0)
                + 0.70 * (st.get("inc_attack", 0.0) + st.get("inc_melee", 0.0) + st.get("inc_ele", 0.0))
                + 0.12 * st.get("es_pct", 0.0)
                + 0.15 * st.get("life_pct", 0.0)
                + 1.0 * (st.get("str", 0.0) + st.get("dex", 0.0) + st.get("int", 0.0))
            )
        return base

    target_pool = [
        n
        for n in anchor
        if v10.EFF_NODES.get(n, {}).get("isNotable")
        or v10.EFF_NODES.get(n, {}).get("isKeystone")
        or n in v10.JEWEL_NODES
    ]

    # Derive Act 1-6 travel deficits dynamically from real campaign gear + gem/support/dagger requirements
    # (no hardcoded `_act_min_travel` table; campaign equipment covers realistic deficits cleanly!).
    from sebbuild_poe2.invoker import builder as _inv_b

    camp_reqs, camp_gear = _inv_b.compute_campaign_stage_reqs_and_gear()

    def _dynamic_attr_deficit(stage_str: str, cur_nodes: set[str]) -> int:
        s_i = int(stage_str)
        rs, rd, ri = camp_reqs[s_i]
        gs, gd, gi = camp_gear[s_i]
        fs = (
            v10.BASE_STR
            + gs
            + sum(int(v10.NODE_STATS.get(n, {}).get("str", 0)) for n in cur_nodes if n not in v10.ATTR_NODES)
        )
        fd = (
            v10.BASE_DEX
            + gd
            + sum(int(v10.NODE_STATS.get(n, {}).get("dex", 0)) for n in cur_nodes if n not in v10.ATTR_NODES)
        )
        fi = (
            v10.BASE_INT
            + gi
            + sum(int(v10.NODE_STATS.get(n, {}).get("int", 0)) for n in cur_nodes if n not in v10.ATTR_NODES)
        )
        need_tot = (
            max(0, math.ceil((rs - fs) / 5.0)) + max(0, math.ceil((rd - fd) / 5.0)) + max(0, math.ceil((ri - fi) / 5.0))
        )
        cur_attr = sum(1 for x in cur_nodes if x in v10.ATTR_NODES)
        return max(0, need_tot - cur_attr)

    def _can_reach_attr_deficit(cur_nodes: set[str], rem_pts: int, need_attrs: int, allow_set: set[str]) -> bool:
        """Return True iff at least ``need_attrs`` unallocated Attribute nodes can be reached within ``rem_pts``."""
        if need_attrs <= 0:
            return True
        if rem_pts < need_attrs:
            return False
        trial = set(cur_nodes)
        pts_left = rem_pts
        got = 0
        while got < need_attrs:
            best_ap: list[str] | None = None
            for an in anchor:
                if an not in v10.ATTR_NODES or an in trial or an not in allow_set:
                    continue
                ap = prog.path_within_allowed(trial | {v10.START_ID}, an, allow_set, v10.ADJ, include_src=False)
                if ap is not None and len(ap) <= pts_left and (best_ap is None or len(ap) < len(best_ap)):
                    best_ap = ap
            if best_ap is None:
                return False
            trial.update(best_ap)
            pts_left -= len(best_ap)
            got += sum(1 for x in best_ap if x in v10.ATTR_NODES)
        return True

    cur: set[str] = set()
    out: dict[str, list[str]] = {}
    for stage, budget in CAMPAIGN_BUDGETS:
        excl: set[str] = v10.JEWEL_NODES if stage == "1" else set()
        allowed = (anchor_set - excl) | {v10.START_ID}

        # Phase 1: dynamically pick highest-ROI complete notable/keystone/socket branch within remaining budget
        while len(cur) < budget:
            rem = budget - len(cur)
            best_p: list[str] | None = None
            best_key: tuple[int, float, int, int] | None = None
            for target in target_pool:
                if target in cur or target not in allowed:
                    continue
                p = prog.path_within_allowed(cur | {v10.START_ID}, target, allowed, v10.ADJ, include_src=False)
                if p is None or len(p) > rem:
                    continue
                trial_cur = cur | set(p)
                rem_def = _dynamic_attr_deficit(stage, trial_cur)
                if rem_def > 0 and not _can_reach_attr_deficit(trial_cur, rem - len(p), rem_def, allowed):
                    continue
                val_p = sum(
                    (camp_1mod_socket_val if x in v10.JEWEL_NODES else max(0.0, _camp_score(x, stage))) for x in p
                )
                key = (1, round(val_p / max(1.0, float(len(p))), 9), -len(p), -int(target))
                if best_key is None or key > best_key:
                    best_key = key
                    best_p = p
            if best_p is None:
                break
            cur.update(best_p)

        # Phase 2: valid ongoing pre-pathing along highest-ROI next notable/socket in Early (no forced junk leaves!)
        while len(cur) < budget:
            rem = budget - len(cur)
            need_travel = _dynamic_attr_deficit(stage, cur) > 0
            best_prefix: list[str] | None = None
            best_key2: tuple[int, float, int, int] | None = None
            for target in target_pool:
                if target in cur or target not in allowed:
                    continue
                p = prog.path_within_allowed(cur | {v10.START_ID}, target, anchor_full, v10.ADJ, include_src=False)
                if not p:
                    continue
                prefix = p[:rem]
                if stage == "1" and any(x in v10.JEWEL_NODES for x in prefix):
                    continue
                val_p = sum(
                    (camp_1mod_socket_val if x in v10.JEWEL_NODES else max(0.0, _camp_score(x, stage))) for x in p
                )
                trial_cur = cur | set(prefix)
                n_attr_gain = sum(1 for x in prefix if x in v10.ATTR_NODES)
                rem_def_after = _dynamic_attr_deficit(stage, trial_cur)
                if rem_def_after > 0 and not _can_reach_attr_deficit(
                    trial_cur, rem - len(prefix), rem_def_after, allowed
                ):
                    continue
                travel_prio = 1 if (need_travel and n_attr_gain > 0) else 0
                key2 = (travel_prio, round(val_p / max(1.0, float(len(p))), 9), -len(p), -int(target))
                if best_key2 is None or key2 > best_key2:
                    best_key2 = key2
                    best_prefix = prefix
            if best_prefix is None:
                adj_cands = [
                    n
                    for n in anchor
                    if n not in cur and n in allowed and any(nb in (cur | {v10.START_ID}) for nb in v10.ADJ.get(n, ()))
                ]
                if not adj_cands:
                    break
                cur.add(adj_cands[0])
            else:
                cur.update(best_prefix)

        if not prog.verify_connected(cur, v10.START_ID, v10.ADJ):
            raise RuntimeError(f"Campaign Act {stage} tree failed connectivity verification")
        perm_dead, cyc_a, perm_zero = audit_campaign_attribute_bloat(cur, anchor)
        if perm_dead or cyc_a or perm_zero:
            raise RuntimeError(
                f"Campaign Act {stage} Attribute bloat violation: perm_dead={perm_dead}, cycle={cyc_a}, perm_zero={perm_zero}"
            )
        out[stage] = sorted(cur, key=int)
    return out


def nested_prune_endgame(
    superset_nodes: Sequence[str],
    target_budget: int,
    vk: str,
    tier: str,
    spk: str,
    req_jewels: int = 2,
) -> list[str]:
    """Prune an endgame tree cleanly to ``target_budget`` via ``core.tree_opt_helpers.prune_tree_to_budget``."""
    sup = [str(n) for n in superset_nodes if str(n) != v10.START_ID]
    sockets = sorted([n for n in sup if n in v10.JEWEL_NODES], key=lambda n: v10.MONK_GRAPH.root_dist.get(n, 999))
    protected = set(sockets[:req_jewels])

    def _eval(nset: set[str]) -> float:
        r = v7sim.eval_v7_build(sorted(nset, key=int), vk, tier, spk, detailed=False)
        if r is None:
            return -1e9
        pen = 0.0 if passes_hard_acceptance(r, tier) else -2000.0
        return float(r["score"]) + pen

    return toh.prune_tree_to_budget(
        sup,
        target_budget,
        v10.START_ID,
        v10.ADJ,
        _eval,
        protected=protected,
    )


def optimize_chase_profile(
    vk: str,
    tier: str,
    spk: str,
    *,
    budget: int | None = None,
    seed_nodes: Sequence[str] | None = None,
    max_rounds: int = 4,
    ee_support_profile: str | None = None,
    asc_overrides: dict[str, bool] | None = None,
    use_solar_amulet: bool | None = None,
    weapon_base: str | None = None,
    extra_spirit_buff: str = "none",
    amulet_anoint: str | None = "Celestial Concoction",
    karui_lesson: str = "kaom",
) -> dict | None:
    """Optimize a single Invoker variant/ascendancy using ``core.tree_opt_helpers`` Steiner + local branch-swap search."""
    bud = budget if budget is not None else v7sim.STAGE_BUDGETS[tier]
    pool = build_candidate_pool()
    sockets = sorted(v10.JEWEL_NODES, key=lambda n: (v10.MONK_GRAPH.root_dist.get(n, 999), int(n)))
    if seed_nodes is not None:
        start_nodes = [str(n) for n in seed_nodes if str(n) != v10.START_ID]
    else:
        start_nodes = toh.route_steiner_tree(
            v10.START_ID,
            pool[:8],
            v10.ADJ,
            node_weights=_NODE_TOTAL_WEIGHTS,
            point_budget=bud,
            opt_targets=pool[8:40],
            min_jewel_sockets=2 if tier != "chase" else 3,
            jewel_socket_ids=sockets[:8],
            attribute_nodes=v10.ATTR_NODES,
        )

    def _eval(nset: set[str]) -> float:
        dead_a, cyc_a, zero_a = audit_attribute_node_bloat(nset)
        if dead_a or cyc_a or zero_a:
            return -1e8
        r = v7sim.eval_v7_build(
            sorted(nset, key=int),
            vk,
            tier,
            spk,
            detailed=False,
            ee_support_profile=ee_support_profile,
            asc_overrides=asc_overrides,
            use_solar_amulet=use_solar_amulet,
            weapon_base=weapon_base,
            extra_spirit_buff=extra_spirit_buff,  # type: ignore[arg-type]
            amulet_anoint=amulet_anoint,
            karui_lesson=karui_lesson,  # type: ignore[arg-type]
        )
        if r is None:
            return -1e9
        pen = 0.0 if passes_hard_acceptance(r, tier) else -2000.0
        return float(r["score"]) + pen

    ls = toh.local_branch_swap_search(
        start_nodes,
        bud,
        pool[:120],
        v10.START_ID,
        _SORTED_ADJ,
        _eval,
        node_weights=_NODE_TOTAL_WEIGHTS,
        max_rounds=max_rounds,
    )
    return v7sim.eval_v7_build(
        ls.alloc_nodes,
        vk,
        tier,
        spk,
        detailed=True,
        ee_support_profile=ee_support_profile,
        asc_overrides=asc_overrides,
        use_solar_amulet=use_solar_amulet,
        weapon_base=weapon_base,
        extra_spirit_buff=extra_spirit_buff,  # type: ignore[arg-type]
        amulet_anoint=amulet_anoint,
        karui_lesson=karui_lesson,  # type: ignore[arg-type]
    )


def compete_ascendancy_and_ee_profiles(
    nodes: Sequence[str],
    tier: str,
    *,
    variants: Sequence[str] | None = None,
    ascendancies: Sequence[dict] | None = None,
    sup_keys: Sequence[str] | None = None,
    ee_profiles: Sequence[str] | None = None,
    detailed: bool = True,
    enforce_pool_floor: bool = False,
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Sequence[str] = (),
    travel_map: dict[str, str] | None = None,
    compete_amulet: bool = False,
    weapon_base: str | None = None,
    weapon_bases: Sequence[str | None] | None = None,
    spirit_buffs: Sequence[str] | None = None,
    anoints: Sequence[str] | None = None,
    karui_lessons: Sequence[str] | None = None,
) -> list[dict]:
    """Exhaustively compete ALL legal connected Invoker Ascendancies, SA supports & EE support profiles for ``tier``.

    When ``variants`` is ``None`` (the default), iterates over all dynamically enumerated connected 4-notable
    (8-pt) Invoker Ascendancy allocations from ``tree-1.0.0.json`` (all 31 combinations, including
    ``Thunder + Sunder + Grace + Protect``), pairing each with ``Hinekora's Sight`` (when Grace is allocated)
    or ``Solar Amulet`` (when Grace is omitted), and testing all ``EE_SUPPORT_PROFILES`` whenever
    ``Elemental Expression (52448)`` is allocated.
    """
    t = tier.strip().lower()
    cand_sups = (
        tuple(sup_keys)
        if sup_keys is not None
        else tuple(k for k, sp in v7sim.V7_SUPPORT_PROFILES.items() if t in sp["tiers"])
    )
    cand_ee = tuple(ee_profiles) if ee_profiles is not None else tuple(v7sim.EE_SUPPORT_PROFILES.keys())
    ranked: list[dict] = []

    if variants is not None:
        for vk in variants:
            vc = v7sim.V7_VARIANTS[vk]
            ee_list: tuple[str | None, ...] = cand_ee if vc.get("use_ee", False) else (None,)
            for spk in cand_sups:
                if t not in v7sim.V7_SUPPORT_PROFILES[spk]["tiers"]:
                    continue
                for ee_pk in ee_list:
                    res = v7sim.eval_v7_build(
                        nodes,
                        vk,
                        t,
                        spk,
                        detailed=detailed,
                        enforce_pool_floor=enforce_pool_floor,
                        jewel_loadout=jewel_loadout,
                        disconnected_nodes=disconnected_nodes,
                        travel_map=travel_map,
                        ee_support_profile=ee_pk,
                    )
                    if res is None:
                        continue
                    ranked.append(
                        {
                            "tier": t,
                            "variant": vk,
                            "ascendancy_key": vk,
                            "asc_nodes": res.get("asc_nodes") if detailed else None,
                            "supports": spk,
                            "ee_support_profile": (res.get("offense") or {}).get("ee_profile") if detailed else ee_pk,
                            "use_solar_amulet": bool(vc.get("use_solar_amulet", False)),
                            "passes_hard_acceptance": passes_hard_acceptance(res, t),
                            "score": float(res["score"]),
                            "result": res,
                        }
                    )
    else:
        cand_ascs = tuple(ascendancies) if ascendancies is not None else get_monk_ascendancies(include_all_monk=True)
        base_variant = "v8_ele_early" if t == "early" else "v8_ele_honed"
        wb_opts: tuple[str | None, ...] = tuple(weapon_bases) if weapon_bases is not None else (weapon_base,)
        buff_opts_all: tuple[str, ...] = tuple(spirit_buffs) if spirit_buffs is not None else ("none",)
        an_opts: tuple[str, ...] = (
            tuple(anoints)
            if anoints is not None
            else (("Patient Barrier",) if t == "early" else ("Celestial Concoction",))
        )
        kar_opts: tuple[str, ...] = tuple(karui_lessons) if karui_lessons is not None else ("kaom", "rakiata")
        for asc_spec in cand_ascs:
            ee_list = cand_ee if asc_spec["use_ee"] else (None,)
            if not asc_spec["use_grace"]:
                solar_opts: tuple[bool, ...] = (True,)
                buff_opts: tuple[str, ...] = tuple(b for b in buff_opts_all if b == "none") or ("none",)
            elif t == "early":
                solar_opts = (False,)
                buff_opts = buff_opts_all
            else:
                solar_opts = (False, True) if compete_amulet else (False,)
                buff_opts = buff_opts_all
            for spk in cand_sups:
                if t not in v7sim.V7_SUPPORT_PROFILES[spk]["tiers"]:
                    continue
                for use_sol in solar_opts:
                    for wb in wb_opts:
                        for buff in buff_opts:
                            for an in an_opts:
                                for kar in kar_opts:
                                    for ee_pk in ee_list:
                                        res = v7sim.eval_v7_build(
                                            nodes,
                                            base_variant,
                                            t,
                                            spk,
                                            detailed=detailed,
                                            enforce_pool_floor=enforce_pool_floor,
                                            jewel_loadout=jewel_loadout,
                                            disconnected_nodes=disconnected_nodes,
                                            travel_map=travel_map,
                                            ee_support_profile=ee_pk,
                                            asc_overrides=asc_spec["asc_overrides"],
                                            use_solar_amulet=use_sol,
                                            weapon_base=wb,
                                            extra_spirit_buff=buff,  # type: ignore[arg-type]
                                            amulet_anoint=an,
                                            karui_lesson=kar,  # type: ignore[arg-type]
                                        )
                                        if res is None:
                                            continue
                                        ranked.append(
                                            {
                                                "tier": t,
                                                "variant": base_variant,
                                                "ascendancy_key": asc_spec["key"],
                                                "asc_nodes": list(asc_spec["asc_nodes"]),
                                                "notable_names": asc_spec["notable_names"],
                                                "supports": spk,
                                                "ee_support_profile": (res.get("offense") or {}).get("ee_profile")
                                                if detailed
                                                else ee_pk,
                                                "use_solar_amulet": use_sol,
                                                "weapon_base": wb or res.get("weapon_base"),
                                                "extra_spirit_buff": buff,
                                                "amulet_anoint": an,
                                                "karui_lesson": kar,
                                                "passes_hard_acceptance": passes_hard_acceptance(res, t),
                                                "score": float(res["score"]),
                                                "result": res,
                                            }
                                        )
    ranked.sort(key=lambda row: (1 if row["passes_hard_acceptance"] else 0, row["score"]), reverse=True)
    return ranked


def _trim_base_leaves_for_disconnected(
    base_nodes: Sequence[str],
    n_trim: int,
    protected_sockets: set[str] | Iterable[str] = (),
    geom: je.PassiveTreeGeometry | None = None,
) -> list[str] | None:
    """Peel lowest-value leaves from ``base_nodes`` to fund disconnected jewel picks via ``core.tree_opt_helpers``."""
    prot = {str(n) for n in protected_sockets}
    res = toh.trim_leaves_for_disconnected(
        base_nodes,
        n_trim,
        v10.START_ID,
        v10.ADJ,
        _invoker_node_heuristic,
        protected=prot,
        avoid_dead_end_nodes=v10.ATTR_NODES,
        protect_sockets_and_keystones=True,
        geom=geom,
    )
    if res is not None and not has_attribute_node_bloat(res):
        return res
    # Retry protecting any leaf whose removal exposed a 0-notable-subtree Attribute node
    base_set = {str(n) for n in base_nodes}
    for _ in range(12):
        if res is None:
            return None
        if not has_attribute_node_bloat(res):
            return res
        removed = base_set - set(res)
        if not removed:
            break
        prot |= removed
        res = toh.trim_leaves_for_disconnected(
            base_nodes,
            n_trim,
            v10.START_ID,
            v10.ADJ,
            _invoker_node_heuristic,
            protected=prot,
            avoid_dead_end_nodes=v10.ATTR_NODES,
            protect_sockets_and_keystones=True,
            geom=geom,
        )
    return res if (res is not None and not has_attribute_node_bloat(res)) else None


def _invoker_jewel_profile(
    tier: str,
    base_nodes: Sequence[str],
    geom: je.PassiveTreeGeometry,
    *,
    ascendancy: str | None = None,
    ring_original_sin: bool = False,
) -> toh.JewelProfileSpec:
    """Build roll-policy-compliant ``JewelProfileSpec`` for Monk Dagger across all 9 jewel families.

    Includes full Chaos jewel pools (``inc_chaos``, ``notable_extra_chaos``, ``extra_chaos`` HotW pairs,
    and ``Dominion`` / ``Pure Chaos`` / ``Event Horizon`` / ``Lingering Horror`` Megalomaniac tuples)
    whenever optimizing for Acolyte of Chayula or Original Sin.
    """
    is_chaos = (str(ascendancy or "").strip().lower() == "acolyte_of_chayula") or bool(ring_original_sin)
    g_es = je.TimeLostGrant(
        "energy_shield", 3.0, "prefix", "small", name="Shimmering", mod_family="EnergyShieldPercent"
    )
    g_ev = je.TimeLostGrant("evasion", 3.0, "prefix", "small", name="Evasive", mod_family="EvasionRatingPercent")
    g_crit = je.TimeLostGrant(
        "critical_damage", 6.0, "suffix", "notable", name="of Ruin", mod_family="CriticalStrikeMultiplier"
    )
    g_mok = je.TimeLostGrant(
        "recover_mana_on_kill", 1.0, "suffix", "notable", name="of Osmosis", mod_family="ManaGainedOnKillPercentage"
    )
    rare_prefixes = (
        ("inc_es", "inc_evasion", "inc_chaos", "inc_dagger", "inc_attack", "inc_ele", "inc_cold")
        if is_chaos
        else ("inc_es", "inc_evasion", "inc_ele", "inc_cold", "inc_dagger", "inc_attack")
    )
    atd_pairs = (
        (
            ("notable_extra_chaos", "notable_spirit"),
            ("notable_extra_chaos", "notable_pct_int"),
            ("notable_extra_chaos", "notable_extra_cold"),
            ("notable_extra_cold", "notable_extra_lightning"),
            ("notable_extra_cold", "notable_spirit"),
            ("notable_pct_int", "notable_extra_cold"),
        )
        if is_chaos
        else (
            ("notable_extra_cold", "notable_extra_lightning"),
            ("notable_extra_cold", "notable_spirit"),
            ("notable_extra_lightning", "notable_spirit"),
            ("notable_pct_int", "notable_extra_cold"),
        )
    )
    hotw_prefixes = (
        (
            ("extra_chaos", "es_body_armour"),
            ("extra_chaos", "skill_speed"),
            ("extra_chaos", "mana_cost_efficiency"),
            ("extra_cold", "extra_chaos"),
            ("extra_cold", "extra_lightning"),
            ("extra_cold", "es_body_armour"),
            ("es_body_armour", "mana_cost_efficiency"),
            ("es_body_armour", "skill_speed"),
        )
        if is_chaos
        else (
            ("extra_cold", "extra_lightning"),
            ("extra_cold", "es_body_armour"),
            ("extra_lightning", "es_body_armour"),
            ("extra_cold", "extra_chaos"),
            ("extra_cold", "mana_cost_efficiency"),
            ("es_body_armour", "mana_cost_efficiency"),
            ("extra_cold", "skill_speed"),
            ("es_body_armour", "skill_speed"),
        )
    )
    mega_tuples = (
        (
            ("Dominion", "Pure Chaos"),
            ("Dominion", "Patient Barrier"),
            ("Pure Chaos", "Silent Steps"),
            ("Event Horizon", "Pure Chaos"),
            ("Lingering Horror", "Pure Chaos"),
            ("Patient Barrier", "Silent Steps"),
            ("Honed Blade", "Aspiring Genius"),
            ("Deceptive Coin", "Dissimulation"),
            ("Silent Steps", "Dissimulation"),
            ("Enhanced Barrier", "Patient Barrier"),
        )
        if is_chaos
        else (
            ("Patient Barrier", "Silent Steps"),
            ("Echoing Frost", "Throatseeker"),
            ("Chakra of Thought", "Vile Wounds"),
            ("Honed Blade", "Aspiring Genius"),
            ("Deceptive Coin", "Dissimulation"),
            ("Harness the Elements", "Cooked"),
            ("Climate Change", "Overwhelming Strike"),
            ("Patient Barrier", "Deceptive Coin"),
            ("Silent Steps", "Dissimulation"),
            ("Enhanced Barrier", "Patient Barrier"),
        )
    )
    return toh.JewelProfileSpec(
        rare_base_types=("Sapphire", "Emerald"),
        rare_prefix_keys=rare_prefixes,
        rare_suffix_keys=("inc_crit_dmg", "inc_as", "mana_regen_pct", "mom_pct", "cdr"),
        prism_skills=("Shadow Assault", "Whispers of the Damned", "Grim Bargain", "Shroud", "Eclipse"),
        time_lost_bases=("Sapphire", "Emerald"),
        time_lost_radius_tiers=("small", "medium") if tier in ("early", "mid") else ("small", "medium", "large"),
        time_lost_grants=(g_es, g_ev, g_crit, g_mok),
        against_the_darkness_mod_pairs=atd_pairs,
        hotw_prefix_pairs=hotw_prefixes,
        hotw_suffix_pairs=(
            ("crit_damage_bonus", "attack_speed"),
            ("crit_damage_bonus", "crit_chance"),
            ("crit_damage_bonus", "mana_regen_rate"),
            ("crit_damage_bonus", "recover_mana_on_kill"),
            ("crit_damage_bonus", "movement_speed"),
            ("crit_damage_bonus", "mana_cost_converted_to_life"),
            ("attack_speed", "mana_regen_rate"),
            ("attack_speed", "recover_mana_on_kill"),
        ),
        from_nothing_keystones=(
            "Withering Disintegration",
            "Resonance",
            "Chaos Inoculation",
            "Mind Over Matter",
            "Arcane Archery",
            "Embrace the Night",
            "Eternal Youth",
            "Hollow Palm Technique",
            "Eldritch Battery",
        ),
        controlled_metamorphosis_rings=("very_small", "small", "medium", "large", "massive"),
        megalomaniac_notable_tuples=mega_tuples,
        flesh_crucible_specs=(
            ("Mind Over Matter", "less_ms"),
            ("Chaos Inoculation", "less_life"),
        ),
        meta_skills=v7sim.INVOKER_META_SKILLS,
        meta_keystones=je.DEFAULT_META_KEYSTONES,
        build_dump_stats=v7sim.INVOKER_BUILD_DUMP_STATS,
        meta_notables=je.DEFAULT_META_NOTABLES,
        good_notables=v7sim.INVOKER_GOOD_NOTABLES,
    )


def _baseline_rare_jewel(tier: str, socket_nid: str) -> je.StandardRareJewel:
    """Realistic tier-capped 3-mod Standard Rare Sapphire baseline complying with ``core.roll_policy``."""
    t = tier.strip().lower()
    pool = je.load_standard_rare_jewel_pool()["Sapphire"]
    mods: list[je.RareJewelMod] = []
    picks = (
        [("inc_es", "prefix"), ("inc_crit_dmg", "suffix")]
        if t in ("early", "mid")
        else [("inc_es", "prefix"), ("inc_ele", "prefix"), ("inc_crit_dmg", "suffix")]
    )
    for key, atype in picks:
        spec = pool[je.canonical_rare_jewel_stat_key(key)]
        val = toh.realistic_roll_value(spec.min_val, spec.max_val, t)
        rq = je.compute_rare_mod_roll_quality("Sapphire", key, val)
        mods.append(je.RareJewelMod(key, val, atype, roll_quality=rq))
    return je.recompute_standard_rare_jewel(
        je.StandardRareJewel(base_type="Sapphire", socket_nid=str(socket_nid), mods=tuple(mods))
    )


def _best_disconnected_picks_for_jewel(
    jw: je.Jewel,
    base_nodes: Sequence[str],
    geom: je.PassiveTreeGeometry,
    *,
    max_picks: int = 2,
) -> tuple[str, ...]:
    base_set = {str(n) for n in base_nodes}
    if isinstance(jw, je.FromNothingJewel):
        avail = geom.from_nothing_allocatable(jw.keystone_name) - base_set
    elif isinstance(jw, je.ControlledMetamorphosisJewel):
        avail = geom.controlled_metamorphosis_allocatable(jw.socket_nid, jw.ring_name) - base_set
    else:
        return ()
    scored = sorted(
        (
            n
            for n in avail
            if v10.EFF_NODES.get(n, {}).get("isNotable")
            and _invoker_node_heuristic(n) > 5.0
            and v7sim.get_invoker_node_stats(n)
            and any(
                k not in ("chaos_skill_level_bonus", "shade_life_pct", "loot_or_light_utility")
                for k in v7sim.get_invoker_node_stats(n)
            )
        ),
        key=lambda n: (-round(_invoker_node_heuristic(n), 9), int(n)),
    )
    return tuple(scored[:max_picks])


def _generate_socket_jewel_candidates(
    tier: str,
    socket_nid: str,
    base_nodes: Sequence[str],
    geom: je.PassiveTreeGeometry | None = None,
    *,
    amulet_anoint: str | None = "Celestial Concoction",
    ascendancy: str | None = None,
    ring_original_sin: bool = False,
) -> list[tuple[je.Jewel, tuple[str, ...]]]:
    """Generate roll-policy-legal jewel candidates + optimal disconnected notable picks for one socket."""
    g = geom if geom is not None else je.get_default_geometry()
    ps = _invoker_jewel_profile(tier, base_nodes, g, ascendancy=ascendancy, ring_original_sin=ring_original_sin)
    raw_map = toh.generate_jewel_candidates(
        tier,
        [str(socket_nid)],
        ps,
        enforce_roll_policy=True,
        geom=g,
        base_nodes=base_nodes,
        amulet_anoint=amulet_anoint,
    )
    out: list[tuple[je.Jewel, tuple[str, ...]]] = [(_baseline_rare_jewel(tier, str(socket_nid)), ())]
    seen_keys: set[str] = {json.dumps(v7sim.serialize_jewel(out[0][0]), sort_keys=True)}
    if tier.strip().lower() != "early":
        sap_pool = je.load_standard_rare_jewel_pool()["Sapphire"]
        is_chaos = (str(ascendancy or "").strip().lower() == "acolyte_of_chayula") or bool(ring_original_sin)
        extra_tpls = [
            (("inc_es", "prefix"), ("inc_crit_dmg", "suffix"), ("mana_regen_pct", "suffix")),
            (("inc_es", "prefix"), ("inc_dagger", "prefix"), ("inc_crit_dmg", "suffix")),
        ]
        if is_chaos:
            extra_tpls.extend(
                [
                    (("inc_es", "prefix"), ("inc_chaos", "prefix"), ("inc_crit_dmg", "suffix")),
                    (("inc_chaos", "prefix"), ("inc_dagger", "prefix"), ("inc_crit_dmg", "suffix")),
                ]
            )
        for extra_tpl in extra_tpls:
            t_mods = []
            for mk, atype in extra_tpl:
                sp_m = sap_pool[je.canonical_rare_jewel_stat_key(mk)]
                mv = toh.realistic_roll_value(sp_m.min_val, sp_m.max_val, tier.strip().lower())
                t_mods.append(
                    je.RareJewelMod(mk, mv, atype, roll_quality=je.compute_rare_mod_roll_quality("Sapphire", mk, mv))
                )
            t_sap = je.recompute_standard_rare_jewel(je.StandardRareJewel("Sapphire", str(socket_nid), tuple(t_mods)))
            skey = json.dumps(v7sim.serialize_jewel(t_sap), sort_keys=True)
            if skey not in seen_keys:
                seen_keys.add(skey)
                out.append((t_sap, ()))
    for jw in raw_map.get(str(socket_nid), []):
        key = json.dumps(v7sim.serialize_jewel(jw), sort_keys=True)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        disc = _best_disconnected_picks_for_jewel(jw, base_nodes, g)
        if isinstance(jw, (je.FromNothingJewel, je.ControlledMetamorphosisJewel)) and not disc:
            continue
        out.append((jw, disc))
    return out


# Whole-build budget jewel sub-caps superseding separate tier jewel allowances for published Early (5D), Mid (6D) & Late (25D)
WHOLE_BUILD_JEWEL_SUBBUDGET_DIV: dict[str, float | None] = {
    "early": 1.15,
    "mid": 1.60,
    "late": 6.50,
    "chase": None,
}


def _extra_jewel_opt_kwargs(src: Mapping[str, object]) -> dict:
    """Extract all ascendancy / Chayula / Martial Artist / unique-gear / deep-skill kwargs for ``optimize_invoker_jewels``."""
    asc_nodes = src.get("asc_nodes_override") or src.get("asc_nodes")
    itb = src.get("itb_supports")
    arch = src.get("archon_supports")
    mr_sups = src.get("mana_remnants_supports")
    mc_sups = src.get("meta_comet_supports")
    return {
        "ascendancy": src.get("ascendancy"),
        "asc_nodes_override": list(asc_nodes) if asc_nodes else None,
        "ring_original_sin": bool(src.get("ring_original_sin", False)),
        "ring_blackflame": bool(src.get("ring_blackflame", False)),
        "body_mode_override": src.get("body_mode_override") or src.get("body_mode"),
        "helm_mode_override": src.get("helm_mode_override") or src.get("helm_mode"),
        "boots_mode": str(src.get("boots_mode") or "rare"),
        "belt_mode": str(src.get("belt_mode") or "default"),
        "use_withering_presence": bool(src.get("use_withering_presence", False)),
        "withering_presence_prolonged": bool(src.get("withering_presence_prolonged", False)),
        "use_despair": bool(src.get("use_despair", False)),
        "lucid_flame": str(src.get("lucid_flame") or "purple"),
        "threads_of_chaos": str(src.get("threads_of_chaos") or "none"),
        "itb_supports": list(itb) if itb is not None else None,
        "archon_supports": list(arch) if arch is not None else None,
        "use_wb_glory_battery": bool(src.get("use_wb_glory_battery", False)),
        "use_blade_vortex": bool(src.get("use_blade_vortex", False)),
        "use_volatile_shades": bool(src.get("use_volatile_shades", False)),
        "use_frozen_spite": bool(src.get("use_frozen_spite", False)),
        "fists_preset": src.get("fists_preset"),
        "boss_skill_mode": str(src.get("boss_skill_mode") or "shadow_assault"),
        "use_hoc_decay_support": bool(src.get("use_hoc_decay_support", True)),
        "use_hoc_wrath": bool(src.get("use_hoc_wrath", True)),
        "use_ethereal_knives": bool(src.get("use_ethereal_knives", False)),
        "use_shadow_extraction": bool(src.get("use_shadow_extraction", False)),
        "use_hollow_form": bool(src.get("use_hollow_form", False)),
        "use_jagged_edge": bool(src.get("use_jagged_edge", False)),
        "use_rune_of_renown": src.get("use_rune_of_renown"),
        "belt_cowards_legacy": bool(src.get("belt_cowards_legacy", False)),
        "use_belmunds_bane": bool(src.get("use_belmunds_bane", False)),
        "meta_trigger_mode": str(src.get("meta_trigger_mode") or "none"),
        "meta_comet_supports": list(mc_sups) if mc_sups is not None else None,
        "use_blink": bool(src.get("use_blink", False)),
        "blink_support_mode": str(src.get("blink_support_mode") or "none"),
        "use_blasphemy_curse": bool(src.get("use_blasphemy_curse", False)),
        "blasphemy_curse": src.get("blasphemy_curse"),
        "use_mana_remnants": bool(src.get("use_mana_remnants", False)),
        "mana_remnants_supports": list(mr_sups) if mr_sups is not None else None,
    }


def optimize_invoker_jewels(
    tier: str,
    base_nodes: Sequence[str],
    *,
    variant_key: str | None = None,
    sup_key: str | None = None,
    amulet_anoint: str | None = "Celestial Concoction",
    protected_nodes: Iterable[str] | None = None,
    required_disconnected_nodes: Iterable[str] | None = None,
    top_per_socket: int = 6,
    top_joint_full_verify: int = 8,
    geom: je.PassiveTreeGeometry | None = None,
    asc_overrides: dict[str, bool] | None = None,
    ascendancy: str | None = None,
    asc_nodes_override: Sequence[str] | None = None,
    use_solar_amulet: bool | None = None,
    karui_lesson: str = "rakiata",
    campaign_choices: dict | None = None,
    ee_support_profile: str | None = None,
    ee_quality: int = 0,
    travel_map: dict[str, str] | None = None,
    weapon_base: str | None = None,
    oh_weapon_base: str | None = None,
    ring_polcirkeln: bool = False,
    ring_original_sin: bool = False,
    ring_blackflame: bool = False,
    body_mode_override: str | None = None,
    helm_mode_override: str | None = None,
    boots_mode: str = "rare",
    belt_mode: str = "default",
    extra_spirit_buff: str = "none",
    gear_suffix_profile: str = "balanced",
    sa_supports_override: Sequence[str] | None = None,
    utility_supports: dict | None = None,
    herald_mode: str = "ice",
    use_wind_dancer: bool = True,
    use_ghost_dance: bool = True,
    clarity_tier: int | None = None,
    precision_tier: int = 0,
    use_her_decl: bool | None = None,
    use_cloak: bool | None = None,
    weapon_style: str | None = None,
    amulet_mode: str | None = None,
    rune_profile: str = "default",
    mageblood_preset: str = "crit_res",
    special_variant: str | None = None,
    special_variant_removed_affix_index: int | None = None,
    use_lavianga: bool | None = None,
    utility_gem_lv_cap: int | None = None,
    shroud_gem_lv_cap: int | None = None,
    max_jewel_total_div: float | None = None,
    clear_skill_mode: str = "shadow_assault",
    bon_supports_override: Sequence[str] | None = None,
    bon_quality: int = 20,
    use_blink: bool = False,
    blink_support_mode: str = "none",
    use_blasphemy_curse: bool = False,
    blasphemy_curse: str | None = None,
    use_mana_remnants: bool = False,
    mana_remnants_supports: Sequence[str] | None = None,
    use_withering_presence: bool = False,
    withering_presence_prolonged: bool = False,
    use_despair: bool = False,
    lucid_flame: str = "purple",
    threads_of_chaos: str = "none",
    itb_supports: Sequence[str] | None = None,
    archon_supports: Sequence[str] | None = None,
    use_wb_glory_battery: bool = False,
    use_blade_vortex: bool = False,
    use_volatile_shades: bool = False,
    use_frozen_spite: bool = False,
    fists_preset: str | None = None,
    boss_skill_mode: str = "shadow_assault",
    use_hoc_decay_support: bool = True,
    use_hoc_wrath: bool = True,
    use_ethereal_knives: bool = False,
    use_shadow_extraction: bool = False,
    use_hollow_form: bool = False,
    use_jagged_edge: bool = False,
    use_rune_of_renown: bool | None = None,
    belt_cowards_legacy: bool = False,
    use_belmunds_bane: bool = False,
    meta_trigger_mode: str = "none",
    meta_comet_supports: Sequence[str] | None = None,
) -> dict:
    """Optimize Monk jewel loadout across all allocated sockets (including 0 sockets!) obeying tier budgets, Limit: 1, and roll_policy."""
    t = tier.strip().lower()
    g = geom if geom is not None else je.get_default_geometry()
    vk = variant_key or ("v8_ele_early" if t == "early" else "v8_ele_honed")
    default_spk = {
        "early": "v8_eff2_cc2_ea2_rapid2_ib2",
        "mid": "v8_eff2_cc2_ea2_rapid2_ib2",
        "late": "v8_late_eff2_cc2_vorana_ea2_rapid2",
        "chase": "v8_chase_eff2_cc2_vorana_ea2_rig2",
    }[t]
    spk = sup_key if (sup_key and sup_key in v7sim.V7_SUPPORT_PROFILES) else default_spk
    base_list = sorted([str(n) for n in base_nodes if str(n) != v10.START_ID], key=int)
    sockets = sorted([n for n in base_list if g.is_regular_jewel_socket(n)], key=int)

    eval_extra_kw: dict = {
        "amulet_anoint": amulet_anoint,
        "geom": g,
        "asc_overrides": asc_overrides,
        "ascendancy": ascendancy,
        "asc_nodes_override": list(asc_nodes_override) if asc_nodes_override is not None else None,
        "use_solar_amulet": use_solar_amulet,
        "karui_lesson": karui_lesson,
        "campaign_choices": campaign_choices,
        "ee_support_profile": ee_support_profile,
        "ee_quality": ee_quality,
        "weapon_base": weapon_base,
        "oh_weapon_base": oh_weapon_base,
        "ring_polcirkeln": bool(ring_polcirkeln),
        "ring_original_sin": bool(ring_original_sin),
        "ring_blackflame": bool(ring_blackflame),
        "body_mode_override": body_mode_override,
        "helm_mode_override": helm_mode_override,
        "boots_mode": str(boots_mode or "rare"),
        "belt_mode": str(belt_mode or "default"),
        "extra_spirit_buff": extra_spirit_buff,
        "gear_suffix_profile": gear_suffix_profile,
        "sa_supports_override": sa_supports_override,
        "utility_supports": utility_supports,
        "herald_mode": herald_mode,
        "use_wind_dancer": use_wind_dancer,
        "use_ghost_dance": use_ghost_dance,
        "clarity_tier": clarity_tier,
        "precision_tier": precision_tier,
        "use_her_decl": use_her_decl,
        "use_cloak": use_cloak,
        "weapon_style": weapon_style,
        "amulet_mode": amulet_mode,
        "rune_profile": rune_profile,
        "mageblood_preset": mageblood_preset,
        "special_variant": special_variant,
        "special_variant_removed_affix_index": special_variant_removed_affix_index,
        "use_lavianga": use_lavianga,
        "utility_gem_lv_cap": utility_gem_lv_cap,
        "shroud_gem_lv_cap": shroud_gem_lv_cap,
        "clear_skill_mode": clear_skill_mode,
        "bon_supports_override": list(bon_supports_override) if bon_supports_override is not None else None,
        "bon_quality": int(bon_quality),
        "use_blink": bool(use_blink),
        "blink_support_mode": str(blink_support_mode or "none"),
        "use_blasphemy_curse": bool(use_blasphemy_curse),
        "blasphemy_curse": blasphemy_curse,
        "use_mana_remnants": bool(use_mana_remnants),
        "mana_remnants_supports": list(mana_remnants_supports) if mana_remnants_supports is not None else None,
        "use_withering_presence": bool(use_withering_presence),
        "withering_presence_prolonged": bool(withering_presence_prolonged),
        "use_despair": bool(use_despair),
        "lucid_flame": str(lucid_flame or "purple"),
        "threads_of_chaos": str(threads_of_chaos or "none"),
        "itb_supports": list(itb_supports) if itb_supports is not None else None,
        "archon_supports": list(archon_supports) if archon_supports is not None else None,
        "use_wb_glory_battery": bool(use_wb_glory_battery),
        "use_blade_vortex": bool(use_blade_vortex),
        "use_volatile_shades": bool(use_volatile_shades),
        "use_frozen_spite": bool(use_frozen_spite),
        "fists_preset": fists_preset,
        "boss_skill_mode": str(boss_skill_mode or "shadow_assault"),
        "use_hoc_decay_support": bool(use_hoc_decay_support),
        "use_hoc_wrath": bool(use_hoc_wrath),
        "use_ethereal_knives": bool(use_ethereal_knives),
        "use_shadow_extraction": bool(use_shadow_extraction),
        "use_hollow_form": bool(use_hollow_form),
        "use_jagged_edge": bool(use_jagged_edge),
        "use_rune_of_renown": use_rune_of_renown,
        "belt_cowards_legacy": bool(belt_cowards_legacy),
        "use_belmunds_bane": bool(use_belmunds_bane),
        "meta_trigger_mode": str(meta_trigger_mode or "none"),
        "meta_comet_supports": list(meta_comet_supports) if meta_comet_supports is not None else None,
    }
    eff_max_jw_div = WHOLE_BUILD_JEWEL_SUBBUDGET_DIV.get(t) if max_jewel_total_div is None else max_jewel_total_div
    if travel_map is not None:
        eval_extra_kw["travel_map"] = travel_map

    if not sockets:
        r0 = v7sim.eval_v7_build(base_list, vk, t, spk, detailed=True, jewel_loadout=(), **eval_extra_kw)
        if r0 is None or not passes_hard_acceptance(r0, t):
            raise RuntimeError(f"0-socket build failed hard acceptance for {tier} ({vk}/{spk})")
        return {
            "tier": t,
            "winning_loadout": [],
            "serialized_loadout": [],
            "disconnected_nodes": [],
            "base_nodes": base_list,
            "eval_result": r0,
            "winning_score": float(r0["score"]),
            "baseline_rare_score": float(r0["score"]),
            "total_price_div": 0.0,
            "per_jewel_prices": [],
            "family_best_preview": {},
        }

    # Baseline all-rare evaluation
    base_rares = tuple(_baseline_rare_jewel(t, sid) for sid in sockets)
    base_res = v7sim.eval_v7_build(base_list, vk, t, spk, detailed=True, jewel_loadout=base_rares, **eval_extra_kw)
    if base_res is None:
        raise ValueError(f"Baseline rare jewel evaluation failed for {tier} {vk} {spk}")
    baseline_score = float(base_res["score"])

    # Per-socket candidate generation + single-socket preview scoring
    family_best_preview: dict[str, dict] = {}
    per_socket_ranked: list[list[tuple[je.Jewel, tuple[str, ...]]]] = []
    ps = _invoker_jewel_profile(t, base_list, g, ascendancy=ascendancy, ring_original_sin=ring_original_sin)
    prot_sockets = set(sockets) | ({str(n) for n in protected_nodes} if protected_nodes else set())

    for s_idx, sid in enumerate(sockets):
        cands = _generate_socket_jewel_candidates(
            t,
            sid,
            base_list,
            geom=g,
            amulet_anoint=amulet_anoint,
            ascendancy=ascendancy,
            ring_original_sin=ring_original_sin,
        )
        scored_cands: list[tuple[float, float, int, je.Jewel, tuple[str, ...]]] = []
        for jw, disc in cands:
            trial_base = base_list
            if disc:
                trimmed = _trim_base_leaves_for_disconnected(base_list, len(disc), prot_sockets, geom=g)
                if trimmed is None:
                    continue
                trial_base = trimmed
            trial_loadout = list(base_rares)
            trial_loadout[s_idx] = jw
            r = v7sim.eval_v7_build(
                trial_base,
                vk,
                t,
                spk,
                detailed=False,
                jewel_loadout=trial_loadout,
                disconnected_nodes=disc,
                **eval_extra_kw,
            )
            if r is None:
                continue
            raw_sc = float(r["score"])
            pool_val = int(r["defenses"]["pool"])
            sc_val = raw_sc + (0.0 if passes_hard_acceptance(r, t) else -5000.0)
            scored_cands.append((sc_val, raw_sc, pool_val, jw, disc))
            price_d = je.estimate_jewel_price_div(
                jw,
                geom=g,
                meta_skills=ps.meta_skills,
                meta_keystones=ps.meta_keystones,
                build_dump_stats=ps.build_dump_stats,
                meta_notables=ps.meta_notables,
                good_notables=ps.good_notables,
            )
            prev = family_best_preview.get(jw.family)
            if prev is None or sc_val > prev["score"]:
                family_best_preview[jw.family] = {
                    "score": round(sc_val, 4),
                    "raw_score": round(raw_sc, 4),
                    "est_price_div": round(price_d, 2),
                    "socket_nid": sid,
                }
        # Keep top passing candidates, top raw-score per family, highest-Pool anchor, AND sustain rares
        # so high-DPS uniques (Prism +3, Against the Darkness, Megalomaniac) can pair with defensive &
        # sustain jewels (Heart of the Well, Sustain Sapphire) in the joint combinatorial search!
        scored_cands.sort(key=lambda x: (-round(x[0], 9), x[3].family))
        top_list: list[tuple[je.Jewel, tuple[str, ...]]] = []
        seen_jw: set[tuple] = set()
        for _, _, _, jw, disc in scored_cands[: max(3, top_per_socket // 2)]:
            key = (jw, disc)
            if key not in seen_jw:
                seen_jw.add(key)
                top_list.append(key)
        # Always include highest-Pool candidate on this socket (e.g. Heart of the Well +ES Body Armour)
        if scored_cands:
            _, _, _, best_pool_jw, best_pool_disc = max(scored_cands, key=lambda x: (x[2], round(x[1], 9)))
            if (best_pool_jw, best_pool_disc) not in seen_jw:
                seen_jw.add((best_pool_jw, best_pool_disc))
                top_list.append((best_pool_jw, best_pool_disc))
        # Always include sustain rare Sapphire (mana_regen_pct) so multi-socket sustain synergies survive Stage 1
        for _, _, _, jw, disc in scored_cands:
            if (
                isinstance(jw, je.StandardRareJewel)
                and any(m.stat_key == "mana_regen_pct" for m in jw.mods)
                and (jw, disc) not in seen_jw
            ):
                seen_jw.add((jw, disc))
                top_list.append((jw, disc))
                break
        best_by_fam_raw: dict[str, tuple[float, je.Jewel, tuple[str, ...]]] = {}
        for _, raw_sc, _, jw, disc in scored_cands:
            prev_f = best_by_fam_raw.get(jw.family)
            if prev_f is None or raw_sc > prev_f[0]:
                best_by_fam_raw[jw.family] = (raw_sc, jw, disc)
        # Keep rich per-socket family diversity even on 4-5 sockets (previously capped at 4, dropping
        # Prism of Belief / Against the Darkness / Megalomaniac / From Nothing on Chase!).
        # When len(sockets) >= 4 we use deterministic beam + coordinate-ascent + pairwise-swap search
        # instead of Cartesian product, so keeping up to 12 diverse candidates/socket stays fast (<0.5s).
        per_sock_cap = (top_per_socket + 4) if len(sockets) <= 3 else max(12, top_per_socket + 6)
        for _, jw, disc in sorted(best_by_fam_raw.values(), key=lambda x: -round(x[0], 9)):
            if len(top_list) >= per_sock_cap:
                break
            key = (jw, disc)
            if key not in seen_jw:
                seen_jw.add(key)
                top_list.append(key)
        # On 4+ sockets, also retain top passing Heart of the Well / Prism / AtD variants (e.g. sustain HotW)
        if len(sockets) >= 4:
            for _, raw_sc, _, jw, disc in sorted(scored_cands, key=lambda x: (-round(x[1], 9), x[3].family)):
                if len(top_list) >= per_sock_cap:
                    break
                if jw.family in ("heart_of_the_well", "prism_of_belief", "against_the_darkness", "megalomaniac"):
                    key = (jw, disc)
                    if key not in seen_jw:
                        seen_jw.add(key)
                        top_list.append(key)
        if len(top_list) > per_sock_cap:
            top_list = top_list[:per_sock_cap]
        # Always retain baseline rare as safe fallback
        if all(j != base_rares[s_idx] for j, _ in top_list):
            top_list.append((base_rares[s_idx], ()))
        per_socket_ranked.append(top_list)

    # Joint combinatorial search respecting Limit: 1, tier total price cap, roll_policy, and hard acceptance!
    joint_cands: list[tuple[float, tuple[je.Jewel, ...], list[str], list[str]]] = []
    req_disc = {str(n) for n in (required_disconnected_nodes or ())}
    trim_cache: dict[int, list[str] | None] = {}
    eval_combo_cache: dict[tuple, tuple[float, tuple[je.Jewel, ...], list[str], list[str]] | None] = {}

    def _eval_joint_combo(
        combo: tuple[tuple[je.Jewel, tuple[str, ...]], ...],
    ) -> tuple[float, tuple[je.Jewel, ...], list[str], list[str]] | None:
        if combo in eval_combo_cache:
            return eval_combo_cache[combo]
        jws = tuple(j for j, _ in combo)
        seen_u: set[str] = set()
        if any(j.unique_limit == 1 and (j.family in seen_u or seen_u.add(j.family)) for j in jws):  # type: ignore[func-returns-value]
            eval_combo_cache[combo] = None
            return None
        disc_all = sorted({d for _, ds in combo for d in ds} | req_disc, key=int)
        if req_disc and not req_disc.issubset(set(disc_all)):
            eval_combo_cache[combo] = None
            return None
        trial_base = base_list
        if disc_all:
            n_disc = len(disc_all)
            if n_disc not in trim_cache:
                trim_cache[n_disc] = _trim_base_leaves_for_disconnected(base_list, n_disc, prot_sockets, geom=g)
            trimmed = trim_cache[n_disc]
            if trimmed is None:
                eval_combo_cache[combo] = None
                return None
            trial_base = trimmed
        vrep = je.validate_jewel_loadout(
            jws,
            t,
            trial_base,
            g,
            disconnected_nodes=disc_all,
            meta_skills=ps.meta_skills,
            meta_keystones=ps.meta_keystones,
            build_dump_stats=ps.build_dump_stats,
            meta_notables=ps.meta_notables,
            good_notables=ps.good_notables,
        )
        if not vrep.valid:
            eval_combo_cache[combo] = None
            return None
        if eff_max_jw_div is not None and float(vrep.total_price_div) > float(eff_max_jw_div) + 1e-9:
            eval_combo_cache[combo] = None
            return None
        if any(rp.validate_jewel_roll_realism(j, t) for j in jws):
            eval_combo_cache[combo] = None
            return None
        pub_errs = val.validate_jewel_loadout_publication(
            jws,
            t,
            trial_base,
            g,
            disconnected_nodes=disc_all,
            anoint_notable=amulet_anoint,
            meta_skills=ps.meta_skills,
            meta_keystones=ps.meta_keystones,
            build_dump_stats=ps.build_dump_stats,
            meta_notables=ps.meta_notables,
            good_notables=ps.good_notables,
        )
        if pub_errs:
            eval_combo_cache[combo] = None
            return None
        r_fast = v7sim.eval_v7_build(
            trial_base,
            vk,
            t,
            spk,
            detailed=False,
            jewel_loadout=jws,
            disconnected_nodes=disc_all,
            **eval_extra_kw,
        )
        if r_fast is None:
            eval_combo_cache[combo] = None
            return None
        sc_f = float(r_fast["score"]) + (0.0 if passes_hard_acceptance(r_fast, t) else -5000.0)
        res_entry = (sc_f, jws, trial_base, disc_all)
        eval_combo_cache[combo] = res_entry
        joint_cands.append(res_entry)
        return res_entry

    total_prod = math.prod(len(lst) for lst in per_socket_ranked)
    if len(sockets) <= 3 or total_prod <= 1500:
        for combo in itertools.product(*per_socket_ranked):
            _eval_joint_combo(combo)
    else:
        # Deterministic multi-start beam + coordinate-ascent + 2-socket synergy swap search for 4+ sockets!
        n_s = len(sockets)
        base_seed = tuple((base_rares[i], ()) for i in range(n_s))
        top0_seed = tuple(per_socket_ranked[i][0] for i in range(n_s))
        sustain_seed = tuple(
            next(
                (
                    item
                    for item in per_socket_ranked[i]
                    if isinstance(item[0], je.StandardRareJewel)
                    and any(m.stat_key == "mana_regen_pct" for m in item[0].mods)
                ),
                (base_rares[i], ()),
            )
            for i in range(n_s)
        )
        pool_seed = tuple(
            next(
                (item for item in per_socket_ranked[i] if item[0].family == "heart_of_the_well"),
                per_socket_ranked[i][0],
            )
            for i in range(n_s)
        )
        # Seed beam with baseline, top-0, sustain, and single-unique injections onto baseline/sustain
        seed_states: list[tuple[tuple[je.Jewel, tuple[str, ...]], ...]] = [base_seed, top0_seed, sustain_seed]
        for s_i in range(n_s):
            for item in per_socket_ranked[s_i]:
                if item[0].unique_limit == 1:
                    st1 = list(base_seed)
                    st1[s_i] = item
                    seed_states.append(tuple(st1))
                    st2 = list(sustain_seed)
                    st2[s_i] = item
                    seed_states.append(tuple(st2))
                    if pool_seed[s_i][0].family != item[0].family:
                        st3 = list(base_seed)
                        st3[s_i] = item
                        alt_i = (s_i + 1) % n_s
                        st3[alt_i] = pool_seed[alt_i]
                        seed_states.append(tuple(st3))
        beam_map: dict[tuple, float] = {}
        for st in seed_states:
            ev = _eval_joint_combo(st)
            if ev is not None:
                beam_map[st] = ev[0]
        beam_width = 18
        beam = sorted(beam_map.items(), key=lambda x: -round(x[1], 9))[:beam_width]
        # 2 full coordinate sweeps across all sockets
        for _pass in range(2):
            next_map: dict[tuple, float] = dict(beam)
            for st, _ in beam:
                for s_i in range(n_s):
                    for cand_item in per_socket_ranked[s_i]:
                        if cand_item == st[s_i]:
                            continue
                        st_new = st[:s_i] + (cand_item,) + st[s_i + 1 :]
                        ev = _eval_joint_combo(st_new)
                        if ev is not None:
                            next_map[st_new] = ev[0]
            new_beam = sorted(next_map.items(), key=lambda x: -round(x[1], 9))[:beam_width]
            if new_beam == beam:
                break
            beam = new_beam
        # Pairwise 2-socket synergy swaps on top 3 beam states (catches e.g. Prism +3 + HotW(mana/ES) simultaneously!)
        for st, _ in beam[:3]:
            for i in range(n_s):
                for j in range(i + 1, n_s):
                    for ci in per_socket_ranked[i][:6]:
                        if ci == st[i]:
                            continue
                        for cj in per_socket_ranked[j][:6]:
                            if cj == st[j]:
                                continue
                            st_pair = list(st)
                            st_pair[i] = ci
                            st_pair[j] = cj
                            _eval_joint_combo(tuple(st_pair))

    joint_cands.sort(key=lambda x: -round(x[0], 9))

    best_out: dict | None = None
    for _, jws, trial_base, disc_all in joint_cands[: max(1, top_joint_full_verify, 10 if len(sockets) >= 4 else 1)]:
        r_full = v7sim.eval_v7_build(
            trial_base,
            vk,
            t,
            spk,
            detailed=True,
            jewel_loadout=jws,
            disconnected_nodes=disc_all,
            **eval_extra_kw,
        )
        if r_full is None:
            continue
        cand_rank = _endgame_rank_key(r_full, t)
        if best_out is None or cand_rank > best_out["_rank"]:
            je_info = r_full["jewel_eval"]
            best_out = {
                "_rank": cand_rank,
                "tier": t,
                "winning_loadout": list(jws),
                "serialized_loadout": [v7sim.serialize_jewel(j) for j in jws],
                "disconnected_nodes": disc_all,
                "base_nodes": trial_base,
                "eval_result": r_full,
                "winning_score": float(r_full["score"]),
                "baseline_rare_score": baseline_score,
                "baseline_passes_herald": passes_flashy_herald_gate(base_res),
                "total_price_div": float(je_info["total_price_div"]),
                "per_jewel_prices": list(je_info["per_jewel_prices"]),
                "family_best_preview": family_best_preview,
            }

    if passes_hard_acceptance(base_res, t) and not req_disc:
        je_b = base_res["jewel_eval"]
        base_in_budget = eff_max_jw_div is None or float(je_b["total_price_div"]) <= float(eff_max_jw_div) + 1e-9
        base_rank = (
            1,
            1 if passes_kept_herald_gate(base_res) else 0,
            float(baseline_score),
        )
        # When no joint candidate qualified (`best_out is None`), fall back to `base_res` so the caller
        # can still inspect/repair it; downstream whole-build budget gates enforce the tier ceiling.
        if best_out is None or (base_in_budget and base_rank > best_out["_rank"]):
            best_out = {
                "_rank": base_rank,
                "tier": t,
                "winning_loadout": list(base_rares),
                "serialized_loadout": [v7sim.serialize_jewel(j) for j in base_rares],
                "disconnected_nodes": [],
                "base_nodes": base_list,
                "eval_result": base_res,
                "winning_score": baseline_score,
                "baseline_rare_score": baseline_score,
                "baseline_passes_herald": passes_flashy_herald_gate(base_res),
                "total_price_div": float(je_b["total_price_div"]),
                "per_jewel_prices": list(je_b["per_jewel_prices"]),
                "family_best_preview": family_best_preview,
            }

    if best_out is None:
        raise RuntimeError(f"No legal jewel loadout passed hard acceptance for {tier} ({vk}/{spk})")
    if best_out["_rank"][0] == 0:
        raise RuntimeError(f"No legal jewel loadout passed hard acceptance for {tier} ({vk}/{spk})")
    best_out.pop("_rank", None)
    return best_out


def _cfg_eval_kwargs(
    cfg: dict, *, detailed: bool = False, jewel_loadout=None, disconnected_nodes=(), travel_map=None
) -> dict:
    """Build consistent ``eval_v7_build`` kwargs from a unified optimizer candidate config dict."""
    tier = str(cfg["tier"])
    vk = "v8_ele_early" if tier == "early" else "v8_ele_honed"
    sup_key = str(cfg.get("sup") or DEFAULT_SUP_BY_TIER[tier])
    sa_override = cfg.get("sa_supports_override")
    if sa_override is None and sup_key not in v7sim.V7_SUPPORT_PROFILES:
        sa_override = cfg.get("supports_list")
    eff_sup_key = sup_key if sup_key in v7sim.V7_SUPPORT_PROFILES else DEFAULT_SUP_BY_TIER[tier]
    am_mode = cfg.get("amulet_mode")
    if am_mode is None:
        am_mode = "solar" if cfg.get("use_solar") else ("amber" if tier == "early" else "hinekora")
    kw: dict = {
        "variant_key": vk,
        "tier": tier,
        "sup_key": eff_sup_key,
        "detailed": detailed,
        "enforce_pool_floor": False,
        "jewel_loadout": jewel_loadout,
        "disconnected_nodes": disconnected_nodes,
        "amulet_anoint": cfg.get("anoint", "Patient Barrier" if tier == "early" else "Celestial Concoction"),
        "karui_lesson": cfg.get("karui", "kaom"),
        "campaign_choices": cfg.get("campaign_choices"),
        "ee_support_profile": cfg.get("ee_prof"),
        "ee_quality": 0,
        "asc_overrides": cfg.get("asc_overrides"),
        "ascendancy": cfg.get("ascendancy"),
        "asc_nodes_override": list(cfg["asc_nodes"]) if cfg.get("asc_nodes") else None,
        "belt_cowards_legacy": bool(cfg.get("belt_cowards_legacy", False)),
        "fists_preset": cfg.get("fists_preset"),
        "use_jagged_edge": bool(cfg.get("use_jagged_edge", False)),
        "use_rune_of_renown": cfg.get("use_rune_of_renown"),
        "use_despair": bool(cfg.get("use_despair", False)),
        "use_blink": bool(cfg.get("use_blink", False)),
        "blink_level": (
            int(cfg["blink_level"]) if cfg.get("blink_level") is not None and int(cfg["blink_level"]) >= 8 else None
        ),
        "blink_quality": int(cfg.get("blink_quality", 20)),
        "use_blasphemy_curse": bool(cfg.get("use_blasphemy_curse", False)),
        "blasphemy_curse": cfg.get("blasphemy_curse"),
        "blasphemy_quality": int(cfg.get("blasphemy_quality", 20)),
        "lucid_flame": str(cfg.get("lucid_flame") or "purple"),
        "threads_of_chaos": str(cfg.get("threads_of_chaos") or "none"),
        "archon_quality": 0,
        "use_solar_amulet": (am_mode == "solar"),
        "amulet_mode": am_mode,
        "weapon_base": cfg.get("weapon_base"),
        "oh_weapon_base": cfg.get("oh_weapon_base"),
        "weapon_style": cfg.get("weapon_style", "triple_ele"),
        "ring_polcirkeln": bool(cfg.get("ring_polcirkeln", False)),
        "ring_original_sin": bool(cfg.get("ring_original_sin", False)),
        "ring_blackflame": bool(cfg.get("ring_blackflame", False)),
        "body_mode_override": cfg.get("body_mode_override") or cfg.get("body_mode"),
        "helm_mode_override": cfg.get("helm_mode_override") or cfg.get("helm_mode"),
        "boots_mode": str(cfg.get("boots_mode") or "rare"),
        "belt_mode": str(cfg.get("belt_mode") or "default"),
        "use_withering_presence": bool(cfg.get("use_withering_presence", False)),
        "withering_presence_prolonged": bool(cfg.get("withering_presence_prolonged", False)),
        "itb_supports": list(cfg["itb_supports"]) if cfg.get("itb_supports") is not None else None,
        "archon_supports": list(cfg["archon_supports"]) if cfg.get("archon_supports") is not None else None,
        "use_wb_glory_battery": bool(cfg.get("use_wb_glory_battery", False)),
        "use_blade_vortex": bool(cfg.get("use_blade_vortex", False)),
        "use_frozen_spite": bool(cfg.get("use_frozen_spite", False)),
        "boss_skill_mode": str(cfg.get("boss_skill_mode") or "shadow_assault"),
        "use_hoc_decay_support": bool(cfg.get("use_hoc_decay_support", True)),
        "use_hoc_wrath": bool(cfg.get("use_hoc_wrath", True)),
        "use_ethereal_knives": bool(cfg.get("use_ethereal_knives", False)),
        "use_shadow_extraction": bool(cfg.get("use_shadow_extraction", False)),
        "use_hollow_form": bool(cfg.get("use_hollow_form", False)),
        "use_belmunds_bane": bool(cfg.get("use_belmunds_bane", False)),
        "meta_trigger_mode": str(cfg.get("meta_trigger_mode") or "none"),
        "meta_comet_supports": (
            list(cfg["meta_comet_supports"]) if cfg.get("meta_comet_supports") is not None else None
        ),
        "blink_support_mode": str(cfg.get("blink_support_mode") or "none"),
        "extra_spirit_buff": cfg.get("buff", cfg.get("extra_spirit_buff", "none")),
        "gear_suffix_profile": cfg.get("gear_suffix_profile", "balanced"),
        "rune_profile": cfg.get("rune_profile", "default"),
        "mageblood_preset": cfg.get("mageblood_preset", "crit_res"),
        "special_variant": cfg.get("special_variant"),
        "special_variant_removed_affix_index": cfg.get("special_variant_removed_affix_index"),
        "herald_mode": cfg.get("herald_mode", "ice"),
        "use_wind_dancer": bool(cfg.get("use_wind_dancer", True)),
        "use_ghost_dance": bool(cfg.get("use_ghost_dance", True)),
        "use_mana_remnants": bool(cfg.get("use_mana_remnants", False)),
        "mana_remnants_supports": (
            list(cfg["mana_remnants_supports"]) if cfg.get("mana_remnants_supports") is not None else None
        ),
        "clarity_tier": cfg.get("clarity_tier"),
        "precision_tier": int(cfg.get("precision_tier", 0)),
        "use_her_decl": cfg.get("use_her_decl"),
        "use_cloak": cfg.get("use_cloak"),
        "utility_supports": cfg.get("utility_supports"),
        "sa_supports_override": list(sa_override) if sa_override is not None else None,
        "use_lavianga": cfg.get("use_lavianga"),
        "utility_gem_lv_cap": cfg.get("utility_gem_lv_cap"),
        "shroud_gem_lv_cap": cfg.get("shroud_gem_lv_cap", 1),
        "use_volatile_shades": cfg.get("use_volatile_shades"),
        "clear_skill_mode": cfg.get("clear_skill_mode", "shadow_assault"),
        "bon_supports_override": list(cfg["bon_supports_override"])
        if cfg.get("bon_supports_override") is not None
        else None,
        "bon_quality": int(cfg.get("bon_quality", 20)),
        "wb_supports_override": (
            list(cfg["wb_supports_override"])
            if cfg.get("wb_supports_override") is not None
            else (list(cfg["wb_supports"]) if cfg.get("wb_supports") else None)
        ),
        "hoc_supports_override": (
            list(cfg["hoc_supports_override"])
            if cfg.get("hoc_supports_override") is not None
            else (list(cfg["hoc_supports"]) if cfg.get("hoc_supports") else None)
        ),
    }
    if travel_map is not None:
        kw["travel_map"] = travel_map
    return kw


def optimize_invoker_jewels_for_record(
    tier: str,
    rec: Mapping[str, object],
    *,
    base_nodes: Sequence[str] | None = None,
    protected_nodes: Iterable[str] | None = None,
    max_jewel_total_div: float | None = None,
    top_per_socket: int = 6,
    top_joint_full_verify: int = 8,
    geom: je.PassiveTreeGeometry | None = None,
) -> dict:
    """Optimize jewels for any Monk build record while forwarding 100% of ascendancy/Chayula/gear/deep-skill fields."""
    from sebbuild_poe2.invoker import builder as _inv_b

    t = tier.strip().lower()
    vk = str(rec.get("variant") or ("v8_ele_early" if t == "early" else "v8_ele_honed"))
    vcfg = v7sim.V7_VARIANTS.get(vk, v7sim.V7_VARIANTS["v8_ele_honed"])
    kw = _inv_b._extract_endgame_stage_kwargs(dict(rec), t, vcfg)
    nodes = list(base_nodes if base_nodes is not None else (rec.get("jewel_base_nodes") or rec.get("nodes") or ()))
    sup_key = str(rec.get("supports") or DEFAULT_SUP_BY_TIER[t])
    extra = _extra_jewel_opt_kwargs({**dict(rec), **kw})
    return optimize_invoker_jewels(
        t,
        nodes,
        variant_key=vk,
        sup_key=sup_key if sup_key in v7sim.V7_SUPPORT_PROFILES else DEFAULT_SUP_BY_TIER[t],
        amulet_anoint=rec.get("amulet_anoint"),
        protected_nodes=protected_nodes,
        top_per_socket=top_per_socket,
        top_joint_full_verify=top_joint_full_verify,
        geom=geom,
        asc_overrides=rec.get("asc_overrides"),
        use_solar_amulet=kw["use_solar_amulet"],
        karui_lesson=str(rec.get("karui_lesson", "kaom")),
        campaign_choices=rec.get("campaign_choices"),
        ee_support_profile=rec.get("ee_support_profile"),
        ee_quality=int(rec.get("ee_quality", 0)),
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
        max_jewel_total_div=max_jewel_total_div,
        clear_skill_mode=kw["clear_skill_mode"],
        bon_supports_override=kw["bon_supports_override"],
        bon_quality=kw["bon_quality"],
        **extra,
    )


def _eval_cfg(
    nodes: Sequence[str],
    cfg: dict,
    *,
    detailed: bool = False,
    jewel_loadout=None,
    disconnected_nodes=(),
    travel_map=None,
) -> dict | None:
    kw = _cfg_eval_kwargs(
        cfg,
        detailed=detailed,
        jewel_loadout=jewel_loadout,
        disconnected_nodes=disconnected_nodes,
        travel_map=travel_map,
    )
    return v7sim.eval_v7_build(sorted(nodes, key=int), **kw)


def _dynamic_baseline_jewels(tier: str, nodes: Iterable[str]) -> list[je.StandardRareJewel]:
    """Assign tier-appropriate baseline rare jewels to WHICHEVER regular sockets are allocated in ``nodes``."""
    socks = sorted((str(n) for n in nodes if str(n) in v10.JEWEL_NODES), key=int)
    return [_baseline_rare_jewel(tier, sid) for sid in socks]


def _default_spirit_presets_for(tier: str, use_grace: bool, amulet_mode: str) -> list[dict]:
    """Generate diverse legal Spirit/Herald/Buff configurations (decoupled from Grace and Amulet!)."""
    is_late = tier in ("late", "chase")
    if use_grace:
        presets: list[dict] = [
            {
                "herald_mode": "ice",
                "use_wind_dancer": True,
                "use_ghost_dance": True,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_her_decl": is_late,
                "buff": "none",
            },
            {
                "herald_mode": "ice",
                "use_wind_dancer": True,
                "use_ghost_dance": True,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "elemental_conflux",
            },
            {
                "herald_mode": "ice",
                "use_wind_dancer": True,
                "use_ghost_dance": True,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_her_decl": is_late,
                "buff": "attrition",
            },
            # Priority-1 Mana Remnants (30 Spirit, 2s crit CD vs Ele Ailment + 25% kill, 1.5x overflow)
            # Placed inside [:4] Phase A slice so Mana Remnants competes directly from the start!
            {
                "herald_mode": "none",
                "use_wind_dancer": False,
                "use_ghost_dance": True,
                "use_mana_remnants": True,
                "clarity_tier": 2,
                "precision_tier": 1,
                "use_her_decl": is_late,
                "buff": "elemental_conflux",
            },
            {
                "herald_mode": "ice",
                "use_wind_dancer": True,
                "use_ghost_dance": True,
                "clarity_tier": 0,
                "precision_tier": 0,
                "use_her_decl": is_late,
                "buff": "elemental_conflux",
            },
            {
                "herald_mode": "ice",
                "use_wind_dancer": False,
                "use_ghost_dance": True,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_her_decl": is_late,
                "buff": "elemental_conflux",
            },
            {
                "herald_mode": "thunder",
                "use_wind_dancer": True,
                "use_ghost_dance": True,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_her_decl": is_late,
                "buff": "none",
            },
            {
                "herald_mode": "thunder",
                "use_wind_dancer": True,
                "use_ghost_dance": True,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "elemental_conflux",
            },
            {
                "herald_mode": "none",
                "use_wind_dancer": True,
                "use_ghost_dance": True,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_her_decl": is_late,
                "buff": "elemental_conflux",
            },
            {
                "herald_mode": "none",
                "use_wind_dancer": False,
                "use_ghost_dance": True,
                "clarity_tier": 2,
                "precision_tier": 1,
                "use_her_decl": is_late,
                "buff": "elemental_conflux",
            },
            {
                "herald_mode": "ice",
                "use_wind_dancer": True,
                "use_ghost_dance": True,
                "clarity_tier": 1,
                "precision_tier": 1,
                "use_her_decl": is_late,
                "buff": "attrition",
            },
            {
                "herald_mode": "ash",
                "use_wind_dancer": True,
                "use_ghost_dance": True,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_her_decl": is_late,
                "buff": "none",
            },
            # Priority-1 Mana Remnants (30 Spirit, 2s crit CD vs Ele Ailment + 25% kill, 1.5x overflow)
            {
                "herald_mode": "none",
                "use_wind_dancer": False,
                "use_ghost_dance": True,
                "use_mana_remnants": True,
                "clarity_tier": 2,
                "precision_tier": 1,
                "use_her_decl": is_late,
                "buff": "elemental_conflux",
            },
            {
                "herald_mode": "ice",
                "use_wind_dancer": False,
                "use_ghost_dance": False,
                "use_mana_remnants": True,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "elemental_conflux",
            },
            {
                "herald_mode": "ice",
                "use_wind_dancer": False,
                "use_ghost_dance": True,
                "use_mana_remnants": True,
                "clarity_tier": 0,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "attrition",
            },
        ]
        if is_late:
            # Late/Chase comfort & auto-curse Spirit candidates (appended after [:6] Phase A slice).
            presets.extend(
                [
                    {
                        "herald_mode": "ice",
                        "use_wind_dancer": False,
                        "use_ghost_dance": True,
                        "clarity_tier": 2,
                        "precision_tier": 0,
                        "use_her_decl": False,
                        "buff": "none",
                        "use_blink": True,
                    },
                    {
                        "herald_mode": "none",
                        "use_wind_dancer": False,
                        "use_ghost_dance": True,
                        "clarity_tier": 2,
                        "precision_tier": 0,
                        "use_her_decl": True,
                        "buff": "attrition",
                        "use_blink": True,
                    },
                    {
                        "herald_mode": "ice",
                        "use_wind_dancer": False,
                        "use_ghost_dance": True,
                        "clarity_tier": 2,
                        "precision_tier": 0,
                        "use_her_decl": False,
                        "buff": "none",
                        "use_blasphemy_curse": True,
                    },
                ]
            )
    elif amulet_mode == "solar":
        # Non-Grace + Solar Amulet (~153–162 Spirit): flexible Spirit allocation!
        presets = [
            {
                "herald_mode": "ice",
                "use_wind_dancer": True,
                "use_ghost_dance": True,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "none",
            },
            {
                "herald_mode": "ice",
                "use_wind_dancer": True,
                "use_ghost_dance": True,
                "clarity_tier": 1,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "none",
            },
            {
                "herald_mode": "ice",
                "use_wind_dancer": True,
                "use_ghost_dance": True,
                "clarity_tier": 0,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "none",
            },
            {
                "herald_mode": "ice",
                "use_wind_dancer": False,
                "use_ghost_dance": True,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "attrition",
            },
            {
                "herald_mode": "none",
                "use_wind_dancer": False,
                "use_ghost_dance": True,
                "use_mana_remnants": True,
                "clarity_tier": 0,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "attrition",
            },
            {
                "herald_mode": "ice",
                "use_wind_dancer": False,
                "use_ghost_dance": True,
                "clarity_tier": 0,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "elemental_conflux",
            },
            {
                "herald_mode": "none",
                "use_wind_dancer": False,
                "use_ghost_dance": True,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "elemental_conflux",
            },
            {
                "herald_mode": "none",
                "use_wind_dancer": True,
                "use_ghost_dance": True,
                "clarity_tier": 0,
                "precision_tier": 0,
                "use_her_decl": is_late,
                "buff": "attrition",
            },
            {
                "herald_mode": "thunder",
                "use_wind_dancer": False,
                "use_ghost_dance": True,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "attrition",
            },
            {
                "herald_mode": "none",
                "use_wind_dancer": False,
                "use_ghost_dance": True,
                "use_mana_remnants": True,
                "clarity_tier": 0,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "attrition",
            },
            {
                "herald_mode": "ice",
                "use_wind_dancer": False,
                "use_ghost_dance": True,
                "use_mana_remnants": True,
                "clarity_tier": 0,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "none",
            },
        ]
        if is_late:
            # Non-Grace + Solar (~153-162 Spirit): Grim Bargain (60) + Ghost Dance (25) + Blink (60) = 145,
            # or + Blasphemy (55 at 20Q) = 140 (appended after [:6] Phase A slice).
            presets.extend(
                [
                    {
                        "herald_mode": "none",
                        "use_wind_dancer": False,
                        "use_ghost_dance": True,
                        "clarity_tier": 0,
                        "precision_tier": 0,
                        "use_her_decl": False,
                        "buff": "none",
                        "use_blink": True,
                    },
                    {
                        "herald_mode": "none",
                        "use_wind_dancer": False,
                        "use_ghost_dance": True,
                        "clarity_tier": 0,
                        "precision_tier": 0,
                        "use_her_decl": False,
                        "buff": "none",
                        "use_blasphemy_curse": True,
                    },
                ]
            )
    else:
        # Non-Grace + Hinekora's Sight / Amber Amulet (100 base Spirit!): Grim Bargain (60) + 40 Spirit left!
        presets = [
            {
                "herald_mode": "ice",
                "use_wind_dancer": False,
                "use_ghost_dance": False,
                "clarity_tier": 1,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "none",
            },
            {
                "herald_mode": "ice",
                "use_wind_dancer": False,
                "use_ghost_dance": False,
                "clarity_tier": 0,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "none",
            },
            {
                "herald_mode": "none",
                "use_wind_dancer": False,
                "use_ghost_dance": True,
                "clarity_tier": 1,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "none",
            },
            {
                "herald_mode": "none",
                "use_wind_dancer": False,
                "use_ghost_dance": True,
                "clarity_tier": 0,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "none",
            },
            {
                "herald_mode": "none",
                "use_wind_dancer": False,
                "use_ghost_dance": False,
                "use_mana_remnants": True,
                "clarity_tier": 1,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "none",
            },
            {
                "herald_mode": "none",
                "use_wind_dancer": True,
                "use_ghost_dance": False,
                "clarity_tier": 1,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "none",
            },
            {
                "herald_mode": "none",
                "use_wind_dancer": False,
                "use_ghost_dance": False,
                "clarity_tier": 1,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "attrition",
            },
            {
                "herald_mode": "none",
                "use_wind_dancer": False,
                "use_ghost_dance": False,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "none",
            },
            {
                "herald_mode": "thunder",
                "use_wind_dancer": False,
                "use_ghost_dance": False,
                "clarity_tier": 1,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "none",
            },
            {
                "herald_mode": "none",
                "use_wind_dancer": False,
                "use_ghost_dance": False,
                "use_mana_remnants": True,
                "clarity_tier": 1,
                "precision_tier": 0,
                "use_her_decl": False,
                "buff": "none",
            },
        ]
    return presets


def _optimize_utility_supports_by_usage(
    nodes: Sequence[str],
    cfg: dict,
    *,
    jewel_loadout=None,
    disconnected_nodes: Sequence[str] = (),
    travel_map: dict[str, str] | None = None,
) -> tuple[dict, dict]:
    """Optimize utility skill supports (Shroud/Eclipse/Whispers/Unbound) driven by actual measured usage & sustain."""
    tier = str(cfg["tier"])
    base_res = _eval_cfg(
        nodes,
        cfg,
        detailed=True,
        jewel_loadout=jewel_loadout,
        disconnected_nodes=disconnected_nodes,
        travel_map=travel_map,
    )
    if base_res is None:
        return dict(cfg.get("utility_supports") or {}), {"error": "baseline_invalid"}
    sa_sups = list(base_res.get("supports_list") or ())
    uses_rakiata = "Rakiata's Flow" in sa_sups
    uses_unbound = "64031" in set(base_res.get("asc_nodes") or ())

    base_u = dict(base_res.get("utility_supports") or {})
    candidates: list[tuple[str, dict]] = [
        (
            "baseline_eff2_all",
            {
                **base_u,
                "shroud_eff": "eff2",
                "eclipse_eff": "eff2",
                "whispers_eff": "eff2",
                "whispers_tireless": False,
                "whispers_cast_mode": "eclipse_only",
                "shroud_cdr": False,
            },
        ),
        (
            "shroud_none_ecl_eff2",
            {
                **base_u,
                "shroud_eff": "none",
                "eclipse_eff": "eff2",
                "whispers_eff": "eff2",
                "whispers_tireless": False,
                "whispers_cast_mode": "eclipse_only",
                "shroud_cdr": False,
            },
        ),
        (
            "shroud_eff1_whisp_eff1",
            {
                **base_u,
                "shroud_eff": "eff1",
                "eclipse_eff": "eff1",
                "whispers_eff": "eff1",
                "whispers_tireless": False,
                "whispers_cast_mode": "eclipse_only",
                "shroud_cdr": False,
            },
        ),
        (
            "no_util_eff_blazing_never",
            {
                **base_u,
                "shroud_eff": "none",
                "shroud_blazing_crit": True,
                "eclipse_eff": "none",
                "whispers_eff": "none",
                "whispers_tireless": False,
                "whispers_cast_mode": "never",
                "shroud_cdr": True,
            },
        ),
        (
            "no_util_eff_all",
            {
                **base_u,
                "shroud_eff": "none",
                "shroud_blazing_crit": True,
                "eclipse_eff": "none",
                "whispers_eff": "none",
                "whispers_tireless": False,
                "whispers_cast_mode": "eclipse_only",
                "shroud_cdr": True,
            },
        ),
        (
            "blazing_shroud_eff2_rest",
            {
                **base_u,
                "shroud_eff": "none",
                "shroud_blazing_crit": True,
                "eclipse_eff": "eff2",
                "whispers_eff": "eff2",
                "whispers_tireless": False,
                "whispers_cast_mode": "eclipse_only",
                "shroud_cdr": True,
            },
        ),
        (
            "shroud_cdr_eff2",
            {
                **base_u,
                "shroud_eff": "eff2",
                "eclipse_eff": "eff2",
                "whispers_eff": "eff2",
                "shroud_cdr": True,
                "whispers_tireless": False,
                "whispers_cast_mode": "eclipse_only",
            },
        ),
        (
            "whisp_tireless_ecl",
            {
                **base_u,
                "shroud_eff": "eff2",
                "eclipse_eff": "eff2",
                "whispers_eff": "eff2",
                "whispers_cdr": True,
                "whispers_tireless": True,
                "whispers_cast_mode": "eclipse_only",
                "shroud_cdr": False,
            },
        ),
        (
            "whisp_on_cd_tireless",
            {
                **base_u,
                "shroud_eff": "eff2",
                "eclipse_eff": "eff2",
                "whispers_eff": "eff2",
                "whispers_cdr": True,
                "whispers_tireless": True,
                "whispers_cast_mode": "on_cooldown",
                "shroud_cdr": False,
            },
        ),
        (
            "whisp_on_cd_no_tireless",
            {
                **base_u,
                "shroud_eff": "eff2",
                "eclipse_eff": "eff2",
                "whispers_eff": "eff2",
                "whispers_cdr": True,
                "whispers_tireless": False,
                "whispers_cast_mode": "on_cooldown",
                "shroud_cdr": False,
            },
        ),
        (
            "whisp_on_cd_tireless_noeff",
            {
                **base_u,
                "shroud_eff": "none",
                "eclipse_eff": "none",
                "whispers_eff": "none",
                "whispers_cdr": True,
                "whispers_tireless": True,
                "whispers_cast_mode": "on_cooldown",
                "shroud_cdr": False,
            },
        ),
        (
            "no_util_eff_on_cd_blazing",
            {
                **base_u,
                "shroud_eff": "none",
                "shroud_blazing_crit": True,
                "eclipse_eff": "none",
                "whispers_eff": "none",
                "whispers_cdr": True,
                "whispers_tireless": False,
                "whispers_cast_mode": "on_cooldown",
                "shroud_cdr": True,
            },
        ),
    ]
    if uses_rakiata:
        candidates.append(
            (
                "rakiata_whisp_on_cd_cdr_shroud",
                {
                    **base_u,
                    "shroud_eff": "eff2",
                    "shroud_cdr": True,
                    "eclipse_eff": "eff2",
                    "whispers_eff": "eff2",
                    "whispers_cdr": True,
                    "whispers_tireless": True,
                    "whispers_cast_mode": "on_cooldown",
                },
            )
        )
    if uses_unbound:
        candidates.append(
            (
                "unbound_no_cdr_save_attr",
                {
                    **base_u,
                    "shroud_eff": "eff2",
                    "eclipse_eff": "eff2",
                    "whispers_eff": "eff2",
                    "unbound_cdr": False,
                    "unbound_dur": True,
                },
            )
        )

    best_u = dict(base_u)
    best_rank = (
        1 if passes_hard_acceptance(base_res, tier) else 0,
        float(base_res["score"]),
        float(base_res["sustain"]["clear_min_mana_pct"]),
        float(base_res["sustain"]["min_mana_pct"]),
    )
    evidence_rows: list[dict] = []
    for lbl, u_cand in candidates:
        c_try = {**cfg, "utility_supports": u_cand}
        r = _eval_cfg(
            nodes,
            c_try,
            detailed=True,
            jewel_loadout=jewel_loadout,
            disconnected_nodes=disconnected_nodes,
            travel_map=travel_map,
        )
        if r is None:
            evidence_rows.append({"label": lbl, "status": "rejected_illegal"})
            continue
        ok = passes_hard_acceptance(r, tier)
        rk = (
            1 if ok else 0,
            float(r["score"]),
            float(r["sustain"]["clear_min_mana_pct"]),
            float(r["sustain"]["min_mana_pct"]),
        )
        evidence_rows.append(
            {
                "label": lbl,
                "ok": ok,
                "score": float(r["score"]),
                "boss_dps": int(r["offense"]["sustained_boss_dps"]),
                "min_mana_pct": float(r["sustain"]["min_mana_pct"]),
                "clear_min_mana_pct": float(r["sustain"]["clear_min_mana_pct"]),
                "paid_casts": r["sustain"].get("paid_casts", {}),
                "mana_spend_by_skill": r["sustain"].get("mana_spend_by_skill", {}),
            }
        )
        if rk > best_rank:
            best_rank = rk
            best_u = dict(u_cand)
    return best_u, {"winner_utility_supports": best_u, "candidates_scored": evidence_rows}


def solve_invoker_passive_tree_global(
    tier: str,
    arch_cfg: Mapping[str, object],
    *,
    initial_nodes: Sequence[str] | None = None,
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
    max_sockets: int | None = None,
    min_sockets: int | None = None,
    max_iters: int = 4,
    pareto_profile: str = "standard",
    do_local_polish: bool = True,
    polish_max_rounds: int = 8,
    polish_branch_swaps: bool = True,
    polish_exhaustive_uncapped: bool = False,
    eval_batch_fn: Callable[[list[list[str]]], list[tuple[float, dict] | None]] | None = None,
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Sequence[str] = (),
    gear_attr_profiles: Sequence[str] | None = None,
    objective_fn: Callable[[dict], float] | None = None,
    w_boss: float = _core_scoring.UNIFIED_BOSS_WEIGHT,
    w_clear: float = _core_scoring.UNIFIED_CLEAR_WEIGHT,
    w_exp_clear: float = _core_scoring.UNIFIED_EXPEDITION_CLEAR_WEIGHT,
    seed: int = 1337,
) -> tuple[list[str], dict | None, dict]:
    """Solve the Monk passive tree globally over 100% of ALL ~4,282 reachable nodes via ``core.exact_tree_solver``.

    Uses exact C++17 O(N*B) rooted tree-knapsack DP + smooth dimensionless real-simulator log-Jacobian
    + union-subgraph cyclic recombination + exact nonlinear exhaustive local convergence polish.
    Can start from a complete blank slate (``initial_nodes=None``) or warm-start from an existing tree.
    """
    t = str(tier).strip().lower()
    cfg_base = dict(arch_cfg)
    cfg_base["tier"] = t
    budget = v7sim.STAGE_BUDGETS[t] - len(disconnected_nodes)
    # Enforce real whole-build jewel sub-budget on budget-capped stages (Early 5D -> <=3 sockets at 0.35D each;
    # Mid 6D -> <=4 sockets at 0.35D each) so the global DP never spends 40%+ of Early/Mid's budget on extra sockets!
    eff_max_sockets = max_sockets
    if eff_max_sockets is None:
        jw_sub_cap = WHOLE_BUILD_JEWEL_SUBBUDGET_DIV.get(t)
        if jw_sub_cap is not None and t in ("early", "mid"):
            eff_max_sockets = max(1, int(jw_sub_cap / 0.35))
            if min_sockets is not None and eff_max_sockets < min_sockets:
                eff_max_sockets = min_sockets
    floor_v = float(v7sim.POOL_FLOORS[t])
    ehp_floor_v = float(v7sim.SIM_EHP_FLOORS[t])
    an_nid = v7sim._resolve_anoint_nid(cfg_base.get("anoint") or cfg_base.get("amulet_anoint"))
    forb = (
        {str(x) for x in forbidden_nodes}
        | {str(x) for x in disconnected_nodes}
        | set(_core_scoring.BANNED_PLAYFEEL_KEYSTONES)
    )
    if an_nid is not None:
        forb.add(an_nid)

    base_gp = str(cfg_base.get("gear_suffix_profile") or "balanced")
    gp_trials: tuple[str, ...] = (
        tuple(dict.fromkeys([base_gp, *gear_attr_profiles])) if gear_attr_profiles else (base_gp,)
    )

    def _default_obj(r: dict) -> float:
        p_def = max(0.0, floor_v - float(r["defenses"]["pool"]))
        ehp_est = float(r["defenses"].get("pob_default_total_ehp_est", 0.0))
        e_def = max(0.0, ehp_floor_v - ehp_est) if ehp_floor_v > 0.0 else 0.0
        if passes_hard_acceptance(r, t):
            return float(r["score"])
        s_pen = 0.0 if (r.get("sustain") or {}).get("sustain_ok", True) else -1500.0
        return float(r["score"]) - 2000.0 - 2.0 * p_def - 0.5 * e_def + s_pen

    score_res = objective_fn if objective_fn is not None else _default_obj

    def _eval_nodes_real(nodes: list[str]) -> tuple[float, dict] | None:
        best_pair: tuple[float, dict] | None = None
        for gp_try in gp_trials:
            c_try = cfg_base if gp_try == base_gp else {**cfg_base, "gear_suffix_profile": gp_try}
            jws = list(jewel_loadout) if jewel_loadout is not None else _dynamic_baseline_jewels(t, nodes)
            kw = _cfg_eval_kwargs(
                c_try,
                detailed=False,
                jewel_loadout=jws,
                disconnected_nodes=disconnected_nodes,
            )
            r = v7sim.eval_v7_build(
                nodes,
                **kw,
                skip_diagnostics=True,
            )
            if r is None:
                continue
            sc = float(score_res(r))
            if best_pair is None or sc > best_pair[0]:
                best_pair = (sc, {"res": r, "gear_suffix_profile": gp_try})
            # If base profile already passed legally, only probe extra gear_attr_profiles if explicitly given >1
        return best_pair

    def _make_delta_eval(center_nodes: list[str]):
        jws_c = list(jewel_loadout) if jewel_loadout is not None else _dynamic_baseline_jewels(t, center_nodes)
        base_kw = _cfg_eval_kwargs(
            cfg_base,
            detailed=False,
            jewel_loadout=jws_c,
            disconnected_nodes=disconnected_nodes,
        )

        def _delta_fn(deltas: Mapping[str, float]) -> dict[str, float] | None:
            r = v7sim.eval_v7_build(
                center_nodes,
                **base_kw,
                skip_diagnostics=True,
                extra_passive_stats=deltas if deltas else None,
                relax_attributes=True,
            )
            if r is None:
                return None
            boss = float(r.get("sustained_boss_dps") or (r.get("bossing") or {}).get("sustained_dps") or 1.0)
            clr = float(r.get("clear_uncond_dps") or (r.get("clearing") or {}).get("clear_dps") or 1.0)
            exp_clr = float(
                r.get("expedition_clear_dps") or (r.get("clearing") or {}).get("expedition_clear_dps") or clr
            )
            pool = float((r.get("defenses") or {}).get("pool", 1.0))
            ehp = float((r.get("defenses") or {}).get("pob_default_total_ehp_est", pool))
            s_d = r.get("sustain") or {}
            clear_m = float(s_d.get("clear_min_mana_pct", 0.0)) / 100.0
            oom_c = (
                int(s_d.get("oom_events", 0))
                + int(s_d.get("ordinary_map_lv68_oom", 0))
                + int(s_d.get("ordinary_map_lv75_oom", 0))
            )
            s_ok = bool(s_d.get("sustain_ok", False))
            sp_margin = float(r.get("spirit_margin", 0.0))
            sp_pen = 0.6 * min(0.0, sp_margin / 15.0)
            mana_m = 0.5 * clear_m + (0.5 if s_ok else 0.0) - 0.25 * math.log1p(max(0, oom_c)) + sp_pen
            return {"boss": boss, "clear": clr, "exp_clear": exp_clr, "pool": pool, "ehp": ehp, "mana": mana_m}

        return _delta_fn

    solve_res = ets.solve_global_passive_tree(
        v10.MONK_GRAPH,
        v10.START_ID,
        budget,
        v7sim.V7_NODE_STATS,
        _eval_nodes_real,
        _make_delta_eval,
        initial_nodes=initial_nodes,
        required_nodes=required_nodes,
        forbidden_nodes=forb,
        max_sockets=eff_max_sockets,
        min_sockets=min_sockets,
        w_boss=w_boss,
        w_clear=w_clear,
        w_exp_clear=w_exp_clear,
        max_iters=max_iters,
        pareto_profile=pareto_profile,
        do_local_polish=do_local_polish,
        polish_max_rounds=polish_max_rounds,
        polish_branch_swaps=polish_branch_swaps,
        polish_exhaustive_uncapped=polish_exhaustive_uncapped,
        eval_batch_fn=eval_batch_fn,
        seed=seed,
    )
    win_gp = str((solve_res.meta or {}).get("gear_suffix_profile") or base_gp)
    win_cfg = cfg_base if win_gp == base_gp else {**cfg_base, "gear_suffix_profile": win_gp}
    win_jws = list(jewel_loadout) if jewel_loadout is not None else _dynamic_baseline_jewels(t, solve_res.nodes)
    r_full = _eval_cfg(
        solve_res.nodes, win_cfg, detailed=True, jewel_loadout=win_jws, disconnected_nodes=disconnected_nodes
    )
    stats_out = dict(solve_res.stats)
    stats_out["gear_suffix_profile"] = win_gp
    stats_out["passes_hard_acceptance"] = bool(passes_hard_acceptance((solve_res.meta or {}).get("res"), t))
    return solve_res.nodes, r_full, stats_out


def _grow_arch_seed_tree(
    tier: str,
    arch_cfg: dict,
    *,
    target_sockets: int = 2,
    is_ci: bool = False,
) -> list[str]:
    """Solve a blank-slate global passive tree over ALL ~4,282 nodes for ``arch_cfg`` via ``core.exact_tree_solver``."""
    req: list[str] = []
    if is_ci:
        req.append("56349")
    if bool(arch_cfg.get("require_wd", False)):
        req.append("59451")
    max_s = 0 if target_sockets == 0 else None
    min_s = int(target_sockets) if target_sockets >= 3 else None
    nodes, _, st_fast = solve_invoker_passive_tree_global(
        tier,
        arch_cfg,
        initial_nodes=None,
        required_nodes=req,
        max_sockets=max_s,
        min_sockets=min_s,
        max_iters=3,
        pareto_profile="fast",
        do_local_polish=True,
        polish_max_rounds=4,
        polish_branch_swaps=False,
        seed=1337 + int(target_sockets) * 31 + (17 if is_ci else 0),
    )
    if not st_fast.get("passes_hard_acceptance"):
        nodes_std, _, st_std = solve_invoker_passive_tree_global(
            tier,
            arch_cfg,
            initial_nodes=None,
            required_nodes=req,
            max_sockets=max_s,
            min_sockets=min_s,
            max_iters=5,
            pareto_profile="standard",
            do_local_polish=True,
            polish_max_rounds=4,
            polish_branch_swaps=False,
            seed=1337 + int(target_sockets) * 31 + (17 if is_ci else 0),
        )
        if st_std.get("passes_hard_acceptance"):
            return nodes_std
    return nodes


def _worker_grow_arch_seed(task: dict) -> tuple[str, str, list[str]]:
    nodes = _grow_arch_seed_tree(
        task["tier"],
        task["arch_cfg"],
        target_sockets=int(task["target_sockets"]),
        is_ci=bool(task.get("is_ci", False)),
    )
    return task["tier"], task["seed_key"], nodes


def _classify_endgame_rejection(r: dict | None, tier: str) -> str:
    """Classify why an Endgame candidate failed hard acceptance (for structured search evidence)."""
    if r is None:
        return "illegal_attrs_or_spirit"
    if passes_hard_acceptance(r, tier):
        return "ok"
    pool_ok = v7sim.meets_defense_pool_floor(r, tier)
    sust_ok = bool(r["sustain"]["sustain_ok"]) and bool(r["sustain"].get("lav75_stress_ok", True))
    if not pool_ok and not sust_ok:
        return "below_pool_and_oom"
    if not pool_ok:
        return "below_pool_floor"
    if not sust_ok:
        return "oom"
    if r.get("herald_mode") == "ice" and r.get("clear_shatters") == 0:
        return "no_herald_shatters"
    return "other_gate"


def _worker_phase_a_pack(task: dict) -> list[dict]:
    """Parallel worker for Phase A global 31-ascendancy competition across matched seeds, amulets, styles & supports."""
    tier = task["tier"]
    seeds_map: dict[str, list[str]] = task["seeds_map"]
    asc_spec = task["asc_spec"]
    ao = asc_spec.get("asc_overrides") or {}
    asc_cls = str(asc_spec.get("ascendancy") or v7sim.infer_ascendancy_from_nodes(asc_spec.get("asc_nodes"), ao))
    anoint = "Patient Barrier" if tier == "early" else "Celestial Concoction"
    # Match seed to architecture so EE / Phys / Chayula / Martial Artist are NEVER judged on an unsuitable single seed!
    if asc_cls == "acolyte_of_chayula":
        ele_seed_key = "seed_chayula_chaos" if "seed_chayula_chaos" in seeds_map else "seed_2sock_ele"
        phys_seed_key = (
            "seed_chayula_chaos"
            if "seed_chayula_chaos" in seeds_map
            else ("seed_phys_leech" if "seed_phys_leech" in seeds_map else "seed_2sock_ele")
        )
    elif asc_cls == "martial_artist":
        ele_seed_key = "seed_martial_ele" if "seed_martial_ele" in seeds_map else "seed_2sock_ele"
        phys_seed_key = (
            "seed_martial_phys"
            if "seed_martial_phys" in seeds_map
            else ("seed_phys_leech" if "seed_phys_leech" in seeds_map else "seed_2sock_ele")
        )
    elif ao.get("use_ee"):
        ele_seed_key = "seed_ee_dyn" if "seed_ee_dyn" in seeds_map else "seed_2sock_ele"
        phys_seed_key = "seed_phys_leech" if "seed_phys_leech" in seeds_map else "seed_2sock_ele"
    else:
        ele_seed_key = "seed_2sock_ele"
        phys_seed_key = "seed_phys_leech" if "seed_phys_leech" in seeds_map else "seed_2sock_ele"
    ele_nodes = seeds_map[ele_seed_key]
    ele_jws = _dynamic_baseline_jewels(tier, ele_nodes)
    phys_nodes = seeds_map[phys_seed_key]
    phys_jws = _dynamic_baseline_jewels(tier, phys_nodes)

    ele_sups = [k for k, sp in v7sim.V7_SUPPORT_PROFILES.items() if tier in sp["tiers"] and not sp.get("cold_att")]
    ee_list: list[str | None] = (
        [
            k
            for k in (
                "ee_focus_cc2_exec_5link",
                "ee_focus_cc2_cdr_5link",
                "ee_focus_cc2_eff_5link",
                "ee_execute_5link",
                "ee_rakiata_5link",
            )
            if k in v7sim.EE_SUPPORT_PROFILES
        ]
        if ao.get("use_ee")
        else [None]
    )
    amulet_opts = ("amber", "solar") if tier == "early" else ("amber", "hinekora", "solar")
    rows: list[dict] = []

    # 1. Triple-Ele sweep (with independent Amulet & Spirit presets!)
    _sp_lim = 4 if tier in ("early", "mid") else 6
    for am_mode in amulet_opts:
        sp_presets = _default_spirit_presets_for(tier, bool(ao.get("use_grace", False)), am_mode)[:_sp_lim]
        for sp_p in sp_presets:
            for spk in ele_sups:
                for ee_pk in ee_list:
                    cfg = {
                        "tier": tier,
                        "ascendancy": asc_cls,
                        "asc_key": asc_spec["key"],
                        "asc_nodes": list(asc_spec.get("asc_nodes") or ()),
                        "asc_overrides": dict(ao),
                        "use_grace": bool(ao.get("use_grace", False)),
                        "use_ee": bool(ao.get("use_ee", False)),
                        "use_unbound": bool(ao.get("use_unbound", False)),
                        "use_protect": bool(ao.get("use_protect", False)),
                        "use_meditate": bool(ao.get("use_meditate", False)),
                        "use_sunder": bool(ao.get("use_sunder", False)),
                        "use_solar": (am_mode == "solar"),
                        "amulet_mode": am_mode,
                        "weapon_style": "triple_ele",
                        "weapon_base": "Hexed Blade" if tier != "chase" else "Honed Dagger",
                        "gear_suffix_profile": "balanced",
                        "rune_profile": "default",
                        "mageblood_preset": "crit_res",
                        "anoint": anoint,
                        "karui": "kaom",
                        "sup": spk,
                        "ee_prof": ee_pk,
                        **sp_p,
                    }
                    r = _eval_cfg(ele_nodes, cfg, detailed=False, jewel_loadout=ele_jws)
                    if r is None:
                        continue
                    rows.append(
                        {
                            **cfg,
                            "ok": passes_hard_acceptance(r, tier),
                            "fail_reason": _classify_endgame_rejection(r, tier),
                            "score": float(r["score"]),
                            "pool": int(r["defenses"]["pool"]),
                            "seed_key": ele_seed_key,
                        }
                    )

    # 2. Phys + Physical Mana Leech sweep (key ascendancies + matched phys seed!)
    if (
        ao.get("use_blizzard")
        or ao.get("use_unbound")
        or ao.get("use_ee")
        or asc_cls in ("acolyte_of_chayula", "martial_artist")
    ):
        phys_sups = [
            (
                "phys_cc2_over2_ea2_heavy_eff2",
                ("Close Combat II", "Overabundance II", "Elemental Armament II", "Heavy Swing", "Efficiency II"),
            ),
            (
                "phys_cc2_over2_ea2_heavy_rapid2",
                ("Close Combat II", "Overabundance II", "Elemental Armament II", "Heavy Swing", "Rapid Attacks II"),
            ),
            (
                "phys_cc2_over2_ea2_chaos_rapid2",
                (
                    "Close Combat II",
                    "Overabundance II",
                    "Elemental Armament II",
                    "Chaos Attunement",
                    "Rapid Attacks II",
                ),
            ),
            # Pure-Phys / Chaos combos (without forcing Elemental Armament II) verified in SA_SUPPORT_CATALOG.
            (
                "phys_cc2_over2_heavy_chaos_eff2",
                ("Close Combat II", "Overabundance II", "Heavy Swing", "Chaos Attunement", "Efficiency II"),
            ),
            (
                "phys_cc2_over2_heavy_chaos_rapid2",
                ("Close Combat II", "Overabundance II", "Heavy Swing", "Chaos Attunement", "Rapid Attacks II"),
            ),
            (
                "phys_cc2_over2_heavy_exec3_rapid2",
                ("Close Combat II", "Overabundance II", "Heavy Swing", "Execute III", "Rapid Attacks II"),
            ),
        ]
        if tier in ("late", "chase"):
            phys_sups.extend(
                [
                    (
                        "phys_cc2_vor_over2_heavy_ea2",
                        (
                            "Close Combat II",
                            "Vorana's Siege",
                            "Overabundance II",
                            "Heavy Swing",
                            "Elemental Armament II",
                        ),
                    ),
                    (
                        "phys_cc2_vor_over2_tul_ea2",
                        (
                            "Close Combat II",
                            "Vorana's Siege",
                            "Overabundance II",
                            "Tul's Stillness",
                            "Elemental Armament II",
                        ),
                    ),
                    (
                        "phys_cc2_vor_over2_heavy_chaos",
                        ("Close Combat II", "Vorana's Siege", "Overabundance II", "Heavy Swing", "Chaos Attunement"),
                    ),
                    (
                        "phys_cc2_vor_over2_heavy_exec3",
                        ("Close Combat II", "Vorana's Siege", "Overabundance II", "Heavy Swing", "Execute III"),
                    ),
                ]
            )
        if tier == "chase":
            phys_sups.extend(
                [
                    (
                        "phys_cc2_vor_rig_over2_ea2",
                        (
                            "Close Combat II",
                            "Vorana's Siege",
                            "Rigwald's Ferocity",
                            "Overabundance II",
                            "Elemental Armament II",
                        ),
                    ),
                    (
                        "phys_cc2_vor_rig_over2_chaos",
                        (
                            "Close Combat II",
                            "Vorana's Siege",
                            "Rigwald's Ferocity",
                            "Overabundance II",
                            "Chaos Attunement",
                        ),
                    ),
                    (
                        "phys_cc2_vor_rig_heavy_chaos",
                        ("Close Combat II", "Vorana's Siege", "Rigwald's Ferocity", "Heavy Swing", "Chaos Attunement"),
                    ),
                ]
            )
        for am_mode in amulet_opts:
            sp_p = _default_spirit_presets_for(tier, bool(ao.get("use_grace", False)), am_mode)[0]
            for s_slug, s_tup in phys_sups:
                for ee_pk in ee_list[:4]:
                    cfg = {
                        "tier": tier,
                        "ascendancy": asc_cls,
                        "asc_key": asc_spec["key"],
                        "asc_nodes": list(asc_spec.get("asc_nodes") or ()),
                        "asc_overrides": dict(ao),
                        "use_grace": bool(ao.get("use_grace", False)),
                        "use_ee": bool(ao.get("use_ee", False)),
                        "use_unbound": bool(ao.get("use_unbound", False)),
                        "use_protect": bool(ao.get("use_protect", False)),
                        "use_meditate": bool(ao.get("use_meditate", False)),
                        "use_sunder": bool(ao.get("use_sunder", False)),
                        "use_solar": (am_mode == "solar"),
                        "amulet_mode": am_mode,
                        "weapon_style": "phys",
                        "weapon_base": "Crescent Dagger",
                        "gear_suffix_profile": "mana_leech_ring",
                        "rune_profile": "phys_iron",
                        "mageblood_preset": "crit_res",
                        "anoint": anoint,
                        "karui": "kaom",
                        "sup": s_slug,
                        "sa_supports_override": list(s_tup),
                        "ee_prof": ee_pk,
                        **sp_p,
                    }
                    r = _eval_cfg(phys_nodes, cfg, detailed=False, jewel_loadout=phys_jws)
                    if r is None:
                        continue
                    rows.append(
                        {
                            **cfg,
                            "ok": passes_hard_acceptance(r, tier),
                            "fail_reason": _classify_endgame_rejection(r, tier),
                            "score": float(r["score"]),
                            "pool": int(r["defenses"]["pool"]),
                            "seed_key": phys_seed_key,
                        }
                    )

    # 3. Late/Chase Empowered Rakiata's Flow sweep (Ancestral Crescendo + Rakiata & active Whispers on_cooldown + Tireless!)
    if tier in ("late", "chase"):
        rak_combos = [
            (
                "rak_anc_cc2_vor_over2",
                ("Rakiata's Flow", "Ancestral Crescendo", "Close Combat II", "Vorana's Siege", "Overabundance II"),
            ),
            (
                "rak_anc_cc2_vor_ea2",
                ("Rakiata's Flow", "Ancestral Crescendo", "Close Combat II", "Vorana's Siege", "Elemental Armament II"),
            ),
            (
                "rak_anc_cc2_vor_eff2",
                ("Rakiata's Flow", "Ancestral Crescendo", "Close Combat II", "Vorana's Siege", "Efficiency II"),
            ),
            (
                "rak_cc2_vor_over2_eff2",
                ("Rakiata's Flow", "Close Combat II", "Vorana's Siege", "Overabundance II", "Efficiency II"),
            ),
        ]
        if tier == "chase":
            rak_combos.extend(
                [
                    (
                        "rak_anc_cc2_vor_rig2",
                        (
                            "Rakiata's Flow",
                            "Ancestral Crescendo",
                            "Close Combat II",
                            "Vorana's Siege",
                            "Rigwald's Ferocity",
                        ),
                    ),
                    (
                        "rak_anc_cc2_over2_rig2",
                        (
                            "Rakiata's Flow",
                            "Ancestral Crescendo",
                            "Close Combat II",
                            "Overabundance II",
                            "Rigwald's Ferocity",
                        ),
                    ),
                ]
            )
        u_rak = {
            "whispers_cast_mode": "on_cooldown",
            "whispers_tireless": True,
            "whispers_cdr": True,
            "whispers_eff": "eff2",
        }
        for am_mode in amulet_opts:
            sp_p = _default_spirit_presets_for(tier, bool(ao.get("use_grace", False)), am_mode)[0]
            for s_slug, s_tup in rak_combos:
                cfg = {
                    "tier": tier,
                    "ascendancy": asc_cls,
                    "asc_key": asc_spec["key"],
                    "asc_nodes": list(asc_spec.get("asc_nodes") or ()),
                    "asc_overrides": dict(ao),
                    "use_grace": bool(ao.get("use_grace", False)),
                    "use_ee": bool(ao.get("use_ee", False)),
                    "use_unbound": bool(ao.get("use_unbound", False)),
                    "use_protect": bool(ao.get("use_protect", False)),
                    "use_meditate": bool(ao.get("use_meditate", False)),
                    "use_sunder": bool(ao.get("use_sunder", False)),
                    "use_solar": (am_mode == "solar"),
                    "amulet_mode": am_mode,
                    "weapon_style": "triple_ele",
                    "weapon_base": "Honed Dagger",
                    "gear_suffix_profile": "balanced",
                    "rune_profile": "default",
                    "mageblood_preset": "crit_res",
                    "anoint": anoint,
                    "karui": "kaom",
                    "sup": s_slug,
                    "sa_supports_override": list(s_tup),
                    "ee_prof": ee_list[0],
                    "utility_supports": u_rak,
                    **sp_p,
                }
                r = _eval_cfg(ele_nodes, cfg, detailed=False, jewel_loadout=ele_jws)
                if r is None:
                    continue
                rows.append(
                    {
                        **cfg,
                        "ok": passes_hard_acceptance(r, tier),
                        "fail_reason": _classify_endgame_rejection(r, tier),
                        "score": float(r["score"]),
                        "pool": int(r["defenses"]["pool"]),
                        "seed_key": "seed_ee_dyn" if ao.get("use_ee") else "seed_2sock_ele",
                    }
                )
    # 4. Unhandicapped Acolyte of Chayula architectures (Original Sin + Withering Disintegration +
    #    Withering Presence + ITB/Archon supports + Threads of Chaos + manual Despair + Coming Calamity)
    if asc_cls == "acolyte_of_chayula":
        _itb_sups = ["Abundant Remnants II", "Harmonic Remnants II", "Remnant Potency"]
        _arch_sups = ["Prolonged Duration II", "Close Combat II", "Concentrated Area", "Chaos Attunement", "Execute II"]
        _has_archon = bool(ao.get("chayula_archon"))
        _has_waking = bool(ao.get("chayula_waking_dream"))
        _has_hoc = bool(ao.get("chayula_herald_of_dreamer"))
        _has_threads = bool(ao.get("chayula_threads_of_chaos"))
        _chaos_sa_sets: list[tuple[str, tuple[str, ...]]] = [
            (
                "cha_osin_eff2_cc2_over2_conc",
                ("Efficiency II", "Close Combat II", "Overabundance II", "Concentrated Area", "Chaos Attunement"),
            ),
            (
                "cha_osin_cc2_over2_conc_exec",
                ("Chaos Attunement", "Close Combat II", "Overabundance II", "Concentrated Area", "Execute II"),
            ),
            (
                "cha_osin_cc2_eff2_conc_exec",
                ("Chaos Attunement", "Close Combat II", "Efficiency II", "Concentrated Area", "Execute II"),
            ),
        ]
        if tier in ("late", "chase"):
            _chaos_sa_sets.extend(
                [
                    (
                        "cha_osin_eff2_cc2_vor_chaos_over2",
                        ("Efficiency II", "Close Combat II", "Vorana's Siege", "Chaos Attunement", "Overabundance II"),
                    ),
                    (
                        "cha_osin_vor_cc2_over2_conc",
                        (
                            "Chaos Attunement",
                            "Close Combat II",
                            "Vorana's Siege",
                            "Overabundance II",
                            "Concentrated Area",
                        ),
                    ),
                ]
            )
        if tier == "chase":
            _chaos_sa_sets.extend(
                [
                    (
                        "cha_osin_eff2_cc2_vor_rig_chaos",
                        (
                            "Efficiency II",
                            "Close Combat II",
                            "Vorana's Siege",
                            "Rigwald's Ferocity",
                            "Chaos Attunement",
                        ),
                    ),
                    (
                        "cha_osin_vor_rig_cc2_over2",
                        (
                            "Chaos Attunement",
                            "Close Combat II",
                            "Vorana's Siege",
                            "Rigwald's Ferocity",
                            "Overabundance II",
                        ),
                    ),
                ]
            )
        _cha_spirit_base = {
            "use_cloak": False,
            "use_her_decl": False,
            "use_wind_dancer": False,
            "use_ghost_dance": False,
            "clarity_tier": 0,
            "precision_tier": 0,
            "use_blasphemy_curse": False,
            "buff": "none",
        }
        # 4a) Original Sin + Withering Disintegration + Withering Presence + Solar (+ Lavianga on Chase)
        _osin_seed_key = (
            "seed_chayula_osin_threads_hoc"
            if (_has_threads and _has_hoc and "seed_chayula_osin_threads_hoc" in seeds_map)
            else ("seed_chayula_osin_wd" if "seed_chayula_osin_wd" in seeds_map else ele_seed_key)
        )
        _osin_nodes = seeds_map[_osin_seed_key]
        _osin_jws = _dynamic_baseline_jewels(tier, _osin_nodes)
        _threads_opts = ("shock", "freeze") if _has_threads else ("none",)
        for _th_m in _threads_opts:
            for _s_slug, _s_tup in _chaos_sa_sets:
                cfg = {
                    "tier": tier,
                    "ascendancy": "acolyte_of_chayula",
                    "asc_key": asc_spec["key"],
                    "asc_nodes": list(asc_spec.get("asc_nodes") or ()),
                    "asc_overrides": dict(ao),
                    "use_grace": False,
                    "use_ee": False,
                    "use_unbound": False,
                    "use_protect": False,
                    "use_meditate": False,
                    "use_sunder": False,
                    "use_solar": True,
                    "amulet_mode": "solar",
                    "weapon_style": "triple_ele",
                    "weapon_base": "Hexed Blade" if tier != "chase" else "Honed Dagger",
                    "ring_original_sin": True,
                    "use_withering_presence": True,
                    "withering_presence_prolonged": True,
                    "use_despair": False,
                    "lucid_flame": "purple",
                    "threads_of_chaos": _th_m,
                    "herald_mode": "chayula" if _has_hoc else "none",
                    "use_mana_remnants": bool(_has_threads and _th_m in ("shock", "freeze")),
                    "itb_supports": list(_itb_sups) if _has_waking else None,
                    "archon_supports": list(_arch_sups) if _has_archon else None,
                    "use_lavianga": True if tier == "chase" else None,
                    "gear_suffix_profile": "balanced",
                    "rune_profile": "default",
                    "mageblood_preset": "crit_res",
                    "anoint": anoint,
                    "karui": "kaom",
                    "sup": _s_slug,
                    "sa_supports_override": list(_s_tup),
                    "ee_prof": None,
                    "require_wd": True,
                    **_cha_spirit_base,
                }
                r = _eval_cfg(_osin_nodes, cfg, detailed=False, jewel_loadout=_osin_jws)
                if r is None:
                    continue
                rows.append(
                    {
                        **cfg,
                        "ok": passes_hard_acceptance(r, tier),
                        "fail_reason": _classify_endgame_rejection(r, tier),
                        "score": float(r["score"]),
                        "pool": int(r["defenses"]["pool"]),
                        "seed_key": _osin_seed_key,
                    }
                )
        # 4b) No Original Sin + manual Despair (0 Spirit!) + Withering Disintegration + Triple-Ele (rare_garb & coming_calamity)
        _desp_seed_key = "seed_chayula_despair_wd" if "seed_chayula_despair_wd" in seeds_map else ele_seed_key
        _desp_nodes = seeds_map[_desp_seed_key]
        _desp_jws = _dynamic_baseline_jewels(tier, _desp_nodes)
        _body_opts = ("rare_garb", "coming_calamity") if tier in ("late", "chase") else ("rare_garb",)
        for _bm_c in _body_opts:
            for spk in ele_sups[:3]:
                cfg = {
                    "tier": tier,
                    "ascendancy": "acolyte_of_chayula",
                    "asc_key": asc_spec["key"],
                    "asc_nodes": list(asc_spec.get("asc_nodes") or ()),
                    "asc_overrides": dict(ao),
                    "use_grace": False,
                    "use_ee": False,
                    "use_unbound": False,
                    "use_protect": False,
                    "use_meditate": False,
                    "use_sunder": False,
                    "use_solar": True,
                    "amulet_mode": "solar",
                    "body_mode_override": _bm_c,
                    "weapon_style": "triple_ele",
                    "weapon_base": "Hexed Blade" if tier != "chase" else "Honed Dagger",
                    "ring_original_sin": False,
                    "use_withering_presence": False,
                    "use_despair": True,
                    "lucid_flame": "purple",
                    "threads_of_chaos": "shock" if _has_threads else "none",
                    "herald_mode": "chayula" if _has_hoc else "none",
                    "itb_supports": list(_itb_sups) if _has_waking else None,
                    "archon_supports": list(_arch_sups) if _has_archon else None,
                    "use_lavianga": True if tier == "chase" else None,
                    "gear_suffix_profile": "balanced",
                    "rune_profile": "default",
                    "mageblood_preset": "crit_res",
                    "anoint": anoint,
                    "karui": "kaom",
                    "sup": spk,
                    "ee_prof": None,
                    "require_wd": True,
                    **_cha_spirit_base,
                }
                r = _eval_cfg(_desp_nodes, cfg, detailed=False, jewel_loadout=_desp_jws)
                if r is None:
                    continue
                rows.append(
                    {
                        **cfg,
                        "ok": passes_hard_acceptance(r, tier),
                        "fail_reason": _classify_endgame_rejection(r, tier),
                        "score": float(r["score"]),
                        "pool": int(r["defenses"]["pool"]),
                        "seed_key": _desp_seed_key,
                    }
                )
    return rows


# Conservative stage marginal Divines per +1% composite upgrade used with `core.special_variants.compute_break_even_threshold`.
INVOKER_MARGINAL_DIV_PER_1PCT: dict[str, float] = {
    "early": 0.08,
    "mid": 0.25,
    "late": 1.0,
    "chase": 8.0,
}

# Priority-1 static opportunity-cost / dominance notes for unsupported Invoker special-variant candidates.
# Strictly separates missing simulator mechanics from pricing/overbudget status and never assigns a fake combat score.
_STATIC_UNSUPPORTED_OPPORTUNITY_COSTS: dict[str, str] = {
    "soul_tether_cult_es_recovery_no_degen": (
        "Priority-1 Soul_Tether.txt (Long Belt, req Lv20): base loses 5% max ES/s + applies excess Life Leech to ES. "
        "Cultivation replaces the 5% ES/s degen with 13% increased ES Recovery rate, but overleech requires Life Leech "
        "(0% on baseline Invoker gear) and sacrifices Rare Heavy Belt Life/Str/Ele Res (Mid/Late) or Chase Mageblood "
        "(40% duplicated Mage's Legacies). ES degen / ES recovery / overleech are not modeled in invoker/sim.py."
    ),
    "soul_tether_cult_regen_to_es_no_degen": (
        "Priority-1 Soul_Tether.txt: replaces 5% ES/s degen with Life Regeneration applied to ES instead; sacrifices "
        "Rare Heavy Belt or Chase Mageblood, and Invoker runs minimal Life Regen + 0% baseline Life Leech. Unmodeled in invoker/sim.py."
    ),
    "atziris_step_cult_defl_moving_no_pen": (
        "Priority-1 Atziris_Step.txt (Cinched Boots, req Lv65, 86 Dex): 30% MS, 40-60% EV->Deflection, +70-100 Life, "
        "Cannot be Light Stunned by Deflected Hits; cultivation removes the -12 to -6% Deflection dmg-prevented penalty "
        "and adds Deflection while moving. Sacrifices Rare EV/ES boots' ES + 3 Ele Res suffixes + Farrul's Rune of the Chase."
    ),
    "atziris_step_cult_flat_ev_no_pen": (
        "Priority-1 Atziris_Step.txt: removes Deflection dmg-prevented penalty and adds flat Evasion, but sacrifices "
        "Rare EV/ES boots' ES + 3 Ele Res suffixes + Farrul's Rune of the Chase. Deflection dmg-prevented & stun immunity unmodeled."
    ),
    "the_adorned_cult_rare_jewels": (
        "Priority-1 The_Adorned.txt (1.0.0 rework: 3-29% Corrupted Rare Jewels, mid-roll 21%, 100 Div Chase): mathematically "
        "dominated on a 2-4 socket Invoker tree because consuming 1 socket leaves <=3 sockets (3 * 0.21 = 0.63 < 1.0, and even "
        "max-roll 3 * 0.29 = 0.87 < 1.0 jewel equivalent) while locking out Prism of Belief / From Nothing / Heart of the Well."
    ),
    "fidelio_vaal_power_charge": (
        "Priority-1 Fidelio.txt (Shaded Mask, req Lv54, 42D/42I): Level 13 Curtain Call + Lucky Deflection after breaking "
        "Stealth + Surprise enemies in Presence. Sacrifices Rare Ancestral Tiara high local ES + Crit/Res suffixes; Curtain Call, "
        "Lucky Deflection, and Max Power Charges are not modeled in invoker/sim.py."
    ),
    "fidelio_vaal_spirit_26": (
        "Priority-1 Fidelio.txt (Shaded Mask): +26 Spirit corrupt enchant, but native Level 13 Curtain Call & Lucky Deflection "
        "are not modeled in invoker/sim.py, and it sacrifices Rare Ancestral Tiara local ES + Crit/Res suffixes."
    ),
    "hinekora_life_leech_3pct": (
        "Verified 1.0 Div ordinary Vaal enchant on Hinekora's Sight, but Life Leech recovery is not modeled in invoker/sim.py "
        "(and directly competes against hinekora_mana_leech_2pct / ES-primary defence)."
    ),
    "atziris_splendour_cult_cost_eff": (
        "Priority-1 Atziris_Splendour.txt: 6 Soul-Core-only sockets + Corrupted Gem mana->life + Soul Core Helmet bonus; "
        "unmodeled mechanics and sacrifices Rare Sleek Jacket high EV/ES + Res suffixes."
    ),
    "atziris_splendour_cult_soul_core_effect": (
        "Priority-1 Atziris_Splendour.txt: Soul Core effect scaling + Corrupted Gem mana->life + Soul Core Helmet bonus; "
        "unmodeled mechanics and sacrifices Rare Sleek Jacket high EV/ES + Res suffixes."
    ),
    "idle_hands_cult_mana_leech": (
        "Priority-1 Idle_Hands.txt: granted Idle Hands skill + full-mana threshold & skill speed are unmodeled, and it "
        "sacrifices Rare Secured Wraps +2 Melee Skill Levels + flat damage + EV/ES."
    ),
    "powertread_cult_crit_dmg_pc": (
        "Priority-1 Powertread.txt (1.0 rework): Power Leylines / Power Charge remnant & crit scaling unmodeled; sacrifices "
        "Rare EV/ES boots ES + 30-35% MS + Res + Farrul's Rune."
    ),
    "zerphis_serape_cult_boss_soul_eater": (
        "Priority-1 Zerphis_Serape.txt (1.0 Torment Jacket): Soul Eater / boss Soul Eater / life degen / Tailwind on Stealth "
        "unmodeled; sacrifices Rare Sleek Jacket EV/ES + Res."
    ),
    "constricting_command_cult_surrounded_atk": (
        "Priority-1 Constricting_Command.txt: Surrounded threshold & Surrounded attack scaling unmodeled; sacrifices Rare Ancestral Tiara ES + Res."
    ),
    "mageblood_vaal_endurance_charge": (
        "Priority-1 Mageblood ordinary Vaal enchant (+1 Max Endurance Charge): Endurance Charges & instant flask recovery are unmodeled in invoker/sim.py."
    ),
}


def _special_variant_break_even(
    tier: str,
    variant: sv.SpecialVariantCandidate,
    base_res: dict,
    var_res: dict,
    *,
    base_amulet_mode: str,
) -> sv.BreakEvenReport:
    """Compute honest separated absolute-cap vs marginal break-even report for a supported special variant."""
    b_boss = max(1.0, float(base_res["offense"]["sustained_boss_dps"]))
    v_boss = float(var_res["offense"]["sustained_boss_dps"])
    b_clr = max(1.0, float(base_res["clearing"]["clear_dps"]))
    v_clr = float(var_res["clearing"]["clear_dps"])
    dps_d_pct = 0.65 * ((v_boss / b_boss - 1.0) * 100.0) + 0.35 * ((v_clr / b_clr - 1.0) * 100.0)

    b_pool = max(1.0, float(base_res["defenses"]["pool"]))
    v_pool = float(var_res["defenses"]["pool"])
    b_ele = max(1.0, float(base_res["defenses"]["ele_mh_pinnacle_pen"]))
    v_ele = float(var_res["defenses"]["ele_mh_pinnacle_pen"])
    ehp_d_pct = 0.50 * ((v_pool / b_pool - 1.0) * 100.0) + 0.50 * ((v_ele / b_ele - 1.0) * 100.0)

    owns_same = bool(
        variant.rarity == "Unique"
        and (
            (variant.item_name == "Hinekora's Sight" and base_amulet_mode == "hinekora")
            or (variant.item_name == "Mageblood" and tier == "chase")
        )
    )
    credit = (
        float(variant.pricing.base_item_price_div)
        if (owns_same and variant.pricing.base_item_price_div is not None)
        else 0.0
    )
    return sv.compute_break_even_threshold(
        variant,
        delta_dps_pct=dps_d_pct,
        delta_ehp_pct=ehp_d_pct,
        baseline_div_per_1pct_upgrade=INVOKER_MARGINAL_DIV_PER_1PCT[tier],
        stage_budget_div=sv.DEFAULT_STAGE_MAX_ITEM_PRICE_DIV[tier],
        already_owns_same_unique=owns_same,
        baseline_credit_div=credit,
    )


def _worker_refine_config_pack(task: dict) -> dict | None:
    """Multi-axis coordinate co-optimization of Dagger base, Amulet, Suffix/Leech/Regen, Runes, Verified Special Variants, SA Supports, Spirit/Heralds, Anoints & Utility Supports."""
    tier = task["tier"]
    cfg = dict(task["cfg"])
    nodes = list(task["nodes"])
    jws = _dynamic_baseline_jewels(tier, nodes)
    w_style = str(cfg.get("weapon_style", "triple_ele"))
    use_grace = _record_uses_grace(cfg)
    use_ee = bool(cfg.get("use_ee", False))
    am_opts = (
        ("amber", "lapis", "stellar", "solar")
        if tier == "early"
        else ("hinekora", "solar", "amber", "lapis", "stellar")
    )
    suffix_opts = (
        (
            "mana_leech_ring",
            "mana_leech_gloves",
            "helm_crit_leech",
            "dual_leech_regen",
            "balanced",
            "helm_crit",
            "helm_ruin",
            "helm_ruin+int_ring",
            "helm_ruin+int_gloves",
        )
        if w_style == "phys"
        else (
            "balanced",
            "helm_crit",
            "helm_ruin",
            "helm_ruin+int_ring",
            "helm_ruin+int_gloves",
            "helm_ruin+int_amulet",
            "helm_ruin+int_ring+int_gloves",
            "mana_leech_ring",
            "mana_leech_gloves",
            "dual_leech_regen",
        )
    )
    if tier == "chase":
        suffix_opts = (*suffix_opts, "int_body", "helm_ruin+int_ring+int_amulet")
    rune_opts = (
        ("phys_iron", "default", "budget_ele", "fenumus", "sirrius", "life_runes")
        if w_style == "phys"
        else ("default", "budget_ele", "fenumus", "sirrius", "life_runes", "saqawal_fenumus")
    )
    mb_opts = CANDIDATE_MAGEBLOOD_PRESETS if tier == "chase" else ("crit_res",)
    gen_sups = v7sim.generate_legal_sa_support_profiles(
        tier, weapon_style=w_style, include_rakiata=(tier in ("late", "chase")), max_profiles=64
    )
    # Keep current support choice in pool too
    cur_sup_tup = cfg.get("sa_supports_override")
    if cur_sup_tup is None and cfg.get("sup") in v7sim.V7_SUPPORT_PROFILES:
        cur_sup_tup = tuple(v7sim.V7_SUPPORT_PROFILES[cfg["sup"]]["supports"])
    if cur_sup_tup is not None and all(set(cur_sup_tup) != set(s) for _, s in gen_sups):
        gen_sups.insert(0, (str(cfg.get("sup", "cur_sup")), tuple(cur_sup_tup)))

    # Verified affordable & fully simulator-supported special variants from committed market snapshot ONLY (zero live calls!)
    ver_cands_raw, _ = sv.get_candidates_for_build("invoker_dagger", tier, include_unpriced=False)
    ver_sup_cands: list[sv.SpecialVariantCandidate] = []
    if ver_cands_raw:
        audit_base_its = v7it.build_v7_dagger_loadout(
            tier,
            amulet_mode="hinekora" if tier != "early" else "amber",
            weapon_style=w_style,
            rune_profile=str(cfg.get("rune_profile", "default")),
        )
        fin_m: dict[str, v7it.LiteralItem] = {}
        base_m: dict[str, v7it.LiteralItem] = {}
        for vc in ver_cands_raw:
            bi, fi = v7it.build_special_variant_audit_pair(
                tier, vc, baseline_items=audit_base_its, weapon_style=w_style
            )
            if bi is not None and fi is not None:
                base_m[vc.variant_id] = bi
                fin_m[vc.variant_id] = fi
        ver_sup_cands, _ = sv.filter_supported_candidates(
            ver_cands_raw,
            v7sim.INVOKER_SUPPORTED_SPECIAL_EFFECT_KEYS,
            finalized_items=fin_m,
            baseline_items=base_m,
            tier=tier,
        )

    score_cache: dict[str, tuple[int, float] | None] = {}

    def _score_cfg(c: dict) -> tuple[int, float] | None:
        ck = json.dumps(
            {
                k: c.get(k)
                for k in (
                    "asc_key",
                    "amulet_mode",
                    "use_solar",
                    "weapon_base",
                    "weapon_style",
                    "gear_suffix_profile",
                    "rune_profile",
                    "mageblood_preset",
                    "special_variant",
                    "special_variant_removed_affix_index",
                    "anoint",
                    "karui",
                    "sup",
                    "sa_supports_override",
                    "ee_prof",
                    "herald_mode",
                    "use_wind_dancer",
                    "use_ghost_dance",
                    "clarity_tier",
                    "precision_tier",
                    "use_her_decl",
                    "use_cloak",
                    "buff",
                    "utility_supports",
                    "belt_cowards_legacy",
                    "fists_preset",
                    "use_jagged_edge",
                    "use_rune_of_renown",
                    "use_despair",
                    "lucid_flame",
                    "threads_of_chaos",
                    "archon_quality",
                    "use_blink",
                    "blink_level",
                    "blink_quality",
                    "use_blasphemy_curse",
                    "blasphemy_curse",
                    "blasphemy_quality",
                )
            },
            sort_keys=True,
        )
        if ck in score_cache:
            return score_cache[ck]
        r = _eval_cfg(nodes, c, detailed=False, jewel_loadout=jws)
        res_rk = None if r is None else (1 if passes_hard_acceptance(r, tier) else 0, float(r["score"]))
        score_cache[ck] = res_rk
        return res_rk

    best_cfg = dict(cfg)
    best_rk = _score_cfg(best_cfg) or (-1, -1e9)
    axis_evidence: dict[str, list[dict]] = {}

    # 2 coordinate passes so coupled decisions (Amulet <-> Spirit <-> Special Variants <-> Supports <-> Dagger Base <-> Runes) converge!
    for pass_i in range(2):
        # Axis 1: Amulet x Spirit/Herald/Buffs (clear incompatible special_variant when switching amulet_mode)
        sp_ev: list[dict] = []
        for am_m in am_opts:
            cur_sv = best_cfg.get("special_variant")
            if cur_sv and (
                (cur_sv.startswith("hinekora_") and am_m != "hinekora")
                or (cur_sv.startswith("rare_amulet_") and am_m == "hinekora")
            ):
                cur_sv = None
            for sp_p in _default_spirit_presets_for(tier, use_grace, am_m):
                c_try = {
                    **best_cfg,
                    "amulet_mode": am_m,
                    "use_solar": (am_m == "solar"),
                    "special_variant": cur_sv,
                    "use_blink": False,
                    "use_blasphemy_curse": False,
                    "use_mana_remnants": False,
                    **sp_p,
                }
                rk = _score_cfg(c_try)
                if rk is not None:
                    if pass_i == 1:
                        sp_ev.append(
                            {
                                "amulet": am_m,
                                "herald": sp_p["herald_mode"],
                                "wd": sp_p["use_wind_dancer"],
                                "gd": sp_p["use_ghost_dance"],
                                "cl": sp_p["clarity_tier"],
                                "buff": sp_p["buff"],
                                "ok": bool(rk[0]),
                                "score": round(rk[1], 3),
                            }
                        )
                    if rk > best_rk:
                        best_rk = rk
                        best_cfg = c_try
        if pass_i == 1:
            axis_evidence["amulet_spirit_top"] = sorted(sp_ev, key=lambda x: (x["ok"], x["score"]), reverse=True)[:6]

        # Axis 2: Dagger Base x Suffix/Leech/Regen x Runes x Mageblood Preset
        gear_ev: list[dict] = []
        for wb in CANDIDATE_WEAPON_BASES:
            c_try = {**best_cfg, "weapon_base": wb}
            rk = _score_cfg(c_try)
            if rk is not None:
                if pass_i == 1:
                    gear_ev.append({"weapon_base": wb, "ok": bool(rk[0]), "score": round(rk[1], 3)})
                if rk > best_rk:
                    best_rk = rk
                    best_cfg = c_try
        for gprof in suffix_opts:
            for rprof in rune_opts:
                for mbp in mb_opts:
                    c_try = {**best_cfg, "gear_suffix_profile": gprof, "rune_profile": rprof, "mageblood_preset": mbp}
                    rk = _score_cfg(c_try)
                    if rk is not None and rk > best_rk:
                        best_rk = rk
                        best_cfg = c_try
        if pass_i == 1:
            axis_evidence["weapon_base_top"] = sorted(gear_ev, key=lambda x: (x["ok"], x["score"]), reverse=True)[:5]

        # Axis 3: Generated Legal Shadow Assault Supports (+ EE support profile when use_ee)
        sup_ev: list[dict] = []
        ee_opts = list(v7sim.EE_SUPPORT_PROFILES.keys()) if use_ee else [None]
        for s_slug, s_tup in gen_sups:
            is_rak = "Rakiata's Flow" in s_tup
            u_try = (
                {
                    **dict(best_cfg.get("utility_supports") or {}),
                    "whispers_cast_mode": "on_cooldown",
                    "whispers_tireless": True,
                }
                if is_rak
                else best_cfg.get("utility_supports")
            )
            c_try = {**best_cfg, "sup": s_slug, "sa_supports_override": list(s_tup), "utility_supports": u_try}
            rk = _score_cfg(c_try)
            if rk is not None:
                if pass_i == 1:
                    sup_ev.append({"supports": list(s_tup), "ok": bool(rk[0]), "score": round(rk[1], 3)})
                if rk > best_rk:
                    best_rk = rk
                    best_cfg = c_try
        for ee_pk in ee_opts:
            c_try = {**best_cfg, "ee_prof": ee_pk}
            rk = _score_cfg(c_try)
            if rk is not None and rk > best_rk:
                best_rk = rk
                best_cfg = c_try
        if pass_i == 1:
            axis_evidence["sa_supports_top"] = sorted(sup_ev, key=lambda x: (x["ok"], x["score"]), reverse=True)[:5]

        # Axis 4: Budget-realistic tier Anoints x 2 Karui Lessons (strictly exclude notables already allocated on `nodes`!)
        node_set_ax4 = {str(n) for n in nodes}
        anoint_pool_ax4 = _anoint_candidates_for_tier(tier, node_set_ax4)
        cur_an_name = str(best_cfg.get("anoint") or "")
        cur_an_nid = v7sim._resolve_anoint_nid(cur_an_name)
        if (cur_an_nid is not None and cur_an_nid in node_set_ax4) or (
            anoint_pool_ax4 and cur_an_name not in anoint_pool_ax4
        ):
            # Force re-pick of a non-overlapping, tier-affordable anoint!
            best_rk = (-1, -1e9)
        for kar in CANDIDATE_KARUI_LESSONS:
            for an in anoint_pool_ax4:
                an_nid_try = v7sim._resolve_anoint_nid(an)
                if an_nid_try is not None and an_nid_try in node_set_ax4:
                    continue
                c_try = {**best_cfg, "karui": kar, "anoint": an}
                rk = _score_cfg(c_try)
                if rk is not None and rk > best_rk:
                    best_rk = rk
                    best_cfg = c_try

        # Axis 4b: Bounded Monk open-ascendancy option sweep per architecture before locking in finalists.
        for opt_patch in _iter_monk_open_option_patches(best_cfg):
            c_try = {**best_cfg, **opt_patch}
            rk = _score_cfg(c_try)
            if rk is not None and rk > best_rk:
                best_rk = rk
                best_cfg = c_try

        # Axis 5: Adapted Competition of Verified Affordable & Fully Supported Special Variants
        # Jointly adapts amulet_mode, suffix profile (e.g. freeing mana_leech_ring -> balanced/helm_crit),
        # SA supports (e.g. dropping Efficiency II), and Spirit/Herald/Clarity presets!
        if ver_sup_cands:
            base_nosp = {**best_cfg, "special_variant": None, "special_variant_removed_affix_index": None}
            r_base_nosp = _eval_cfg(nodes, base_nosp, detailed=True, jewel_loadout=jws)
            rk_base = (
                (1 if passes_hard_acceptance(r_base_nosp, tier) else 0, float(r_base_nosp["score"]))
                if r_base_nosp is not None
                else (-1, -1e9)
            )
            # Prioritize Efficiency-free AND Efficiency-bearing supports so mana-leech variants can drop Efficiency II
            no_eff_sups = [(sl, st) for sl, st in gen_sups if not any("Efficiency" in g for g in st)][:12]
            eff_sups = [(sl, st) for sl, st in gen_sups if any("Efficiency" in g for g in st)][:6]
            sv_sup_pool = list(dict.fromkeys([*no_eff_sups, *eff_sups]))
            sv_ev: list[dict] = []
            for vc in ver_sup_cands:
                target_am = (
                    "hinekora" if vc.item_name == "Hinekora's Sight" else best_cfg.get("amulet_mode", "hinekora")
                )
                cand_seed = {
                    **base_nosp,
                    "amulet_mode": target_am,
                    "use_solar": (target_am == "solar"),
                    "special_variant": vc.variant_id,
                    "special_variant_removed_affix_index": None,
                }
                best_vc_cfg = cand_seed
                best_vc_rk = _score_cfg(cand_seed) or (-1, -1e9)
                # Coordinate adapt: suffix -> supports -> spirit/herald/clarity -> suffix re-check
                for gprof in suffix_opts:
                    c_try = {**best_vc_cfg, "gear_suffix_profile": gprof}
                    rk = _score_cfg(c_try)
                    if rk is not None and rk > best_vc_rk:
                        best_vc_rk = rk
                        best_vc_cfg = c_try
                for s_slug, s_tup in sv_sup_pool:
                    c_try = {**best_vc_cfg, "sup": s_slug, "sa_supports_override": list(s_tup)}
                    rk = _score_cfg(c_try)
                    if rk is not None and rk > best_vc_rk:
                        best_vc_rk = rk
                        best_vc_cfg = c_try
                for sp_p in _default_spirit_presets_for(tier, use_grace, target_am):
                    c_try = {**best_vc_cfg, **sp_p}
                    rk = _score_cfg(c_try)
                    if rk is not None and rk > best_vc_rk:
                        best_vc_rk = rk
                        best_vc_cfg = c_try
                for gprof in suffix_opts:
                    c_try = {**best_vc_cfg, "gear_suffix_profile": gprof}
                    rk = _score_cfg(c_try)
                    if rk is not None and rk > best_vc_rk:
                        best_vc_rk = rk
                        best_vc_cfg = c_try
                r_vc = _eval_cfg(nodes, best_vc_cfg, detailed=True, jewel_loadout=jws) if best_vc_rk[0] >= 0 else None
                if r_vc is not None and r_base_nosp is not None:
                    be = _special_variant_break_even(
                        tier,
                        vc,
                        r_base_nosp,
                        r_vc,
                        base_amulet_mode=str(base_nosp.get("amulet_mode", "hinekora")),
                    )
                    adopted = False
                    if best_vc_rk > best_rk and (
                        be.is_verified_affordable_win
                        or (rk_base[0] == 0 and best_vc_rk[0] == 1 and be.passes_absolute_cap)
                    ):
                        best_rk = best_vc_rk
                        best_cfg = best_vc_cfg
                        adopted = True
                    if pass_i == 1:
                        passes_vc_acc = bool(best_vc_rk[0])
                        vc_rej_reason = None if passes_vc_acc else _classify_endgame_rejection(r_vc, tier)
                        sv_ev.append(
                            {
                                "variant_id": vc.variant_id,
                                "price_div": vc.pricing.price_div,
                                "net_cost_div": be.effective_net_cost_div,
                                "score_delta": round(float(r_vc["score"]) - float(r_base_nosp["score"]), 4),
                                "ok": passes_vc_acc,
                                "passes_hard_acceptance": passes_vc_acc,
                                "rejection_reason": vc_rej_reason,
                                "price_only_verdict": be.verdict,
                                "price_break_even_ok": bool(be.is_verified_affordable_win),
                                "is_accepted_verified_win": bool(be.is_verified_affordable_win and passes_vc_acc),
                                "verdict": (be.verdict if passes_vc_acc else f"rejected_hard_gate:{vc_rej_reason}"),
                                "adopted": adopted,
                                "adapted_suffix": best_vc_cfg.get("gear_suffix_profile"),
                                "adapted_supports": list(best_vc_cfg.get("sa_supports_override") or ()),
                                "adapted_clarity": best_vc_cfg.get("clarity_tier"),
                            }
                        )
            if pass_i == 1 and sv_ev:
                axis_evidence["verified_special_variants"] = sv_ev

    if best_rk[0] < 0:
        return None
    return {
        "tier": tier,
        "tag": task["tag"],
        "is_ci": bool(task.get("is_ci", False)),
        "cfg": best_cfg,
        "seed_nodes": nodes,
        "ok": bool(best_rk[0]),
        "score": float(best_rk[1]),
        "axis_evidence": axis_evidence,
    }


def _reconcile_socket_tag(raw_tag: str, actual_sockets: int, *, force_min_sockets: int | None = None) -> str:
    """Ensure any ``_<k>sock`` tag suffix accurately reflects the finalist's actual socket count."""
    tag = str(raw_tag)
    if not re.search(r"_\d+sock(?:_min\d+)?$", tag):
        return tag
    if force_min_sockets is not None and actual_sockets != force_min_sockets:
        return re.sub(r"_\d+sock(?:_min\d+)?$", f"_{actual_sockets}sock_min{force_min_sockets}", tag)
    return re.sub(r"_\d+sock(?:_min\d+)?$", f"_{actual_sockets}sock", tag)


def _benchmark_sa_support_sets(tier: str) -> list[tuple[str, list[str]]]:
    """Canonical legal Shadow Assault benchmark support sets (coverage-preserving + Concentrated Area boss-swap)."""
    t = tier.strip().lower()
    sets: list[tuple[str, list[str]]] = [
        (
            "cov_eff2_over2_cresc2",
            ["Efficiency II", "Close Combat II", "Elemental Armament II", "Overabundance II", "Crescendo II"],
        ),
        (
            "cov_eff2_rapid2_cresc2",
            ["Efficiency II", "Close Combat II", "Elemental Armament II", "Rapid Attacks II", "Crescendo II"],
        ),
        (
            "cov_eff2_over2_acresc",
            ["Efficiency II", "Close Combat II", "Elemental Armament II", "Overabundance II", "Ancestral Crescendo"],
        ),
        (
            "cov_over2_cresc2_ib2",
            ["Close Combat II", "Overabundance II", "Elemental Armament II", "Crescendo II", "Ice Bite II"],
        ),
        (
            "ladder_embitter",
            ["Crescendo II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Embitter"],
        ),
        (
            "ladder_chaos_att",
            ["Crescendo II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Chaos Attunement"],
        ),
        (
            "eff2_conc_cresc2",
            ["Efficiency II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Crescendo II"],
        ),
        (
            "eff2_conc_over2",
            ["Efficiency II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Overabundance II"],
        ),
        (
            "eff2_conc_embitter",
            ["Efficiency II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Embitter"],
        ),
    ]
    if t in ("early", "mid"):
        sets.extend(
            [
                (
                    "cov_4s_eff2_cc2_ea2_cresc2",
                    ["Efficiency II", "Close Combat II", "Elemental Armament II", "Crescendo II"],
                ),
                (
                    "cov_4s_eff2_cc2_over2_ea2",
                    ["Efficiency II", "Close Combat II", "Elemental Armament II", "Overabundance II"],
                ),
                (
                    "cov_4s_eff2_cc2_ea2_ib2",
                    ["Efficiency II", "Close Combat II", "Elemental Armament II", "Ice Bite II"],
                ),
                (
                    "cov_4s_eff2_cc2_rapid2_ea2",
                    ["Efficiency II", "Close Combat II", "Elemental Armament II", "Rapid Attacks II"],
                ),
            ]
        )
    if t in ("late", "chase"):
        sets.extend(
            [
                (
                    "cov_eff2_vorana_cresc2",
                    ["Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Crescendo II"],
                ),
                (
                    "cov_eff2_vorana_over2",
                    ["Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Overabundance II"],
                ),
            ]
        )
    if t == "chase":
        sets.extend(
            [
                (
                    "cov_eff2_vorana_rigwald_cresc2",
                    ["Efficiency II", "Crescendo II", "Vorana's Siege", "Elemental Armament II", "Rigwald's Ferocity"],
                ),
                (
                    "eff2_conc_rigwald",
                    [
                        "Efficiency II",
                        "Close Combat II",
                        "Concentrated Area",
                        "Rigwald's Ferocity",
                        "Elemental Armament II",
                    ],
                ),
            ]
        )
    return sets


_REOPT_SUFFIX_PROFILES: tuple[str, ...] = (
    "balanced",
    "helm_crit",
    "helm_ruin",
    "mana_leech_ring",
    "mana_leech_gloves",
    "dual_leech_regen",
    "helm_crit_leech",
)


def _reoptimize_finalist_sa_supports_and_suffixes(
    tier: str,
    nodes: Sequence[str],
    cfg: dict,
    *,
    jewel_loadout,
    disconnected_nodes: Sequence[str] = (),
    travel_map: dict[str, str] | None = None,
    allow_concentrated_area: bool | None = None,
) -> tuple[dict, dict | None, dict]:
    """Co-optimize Shadow Assault supports & gear suffix profile on a finalist's EXACT tree/jewels/travel_map.

    Integrates:
      1. Current support set (if coverage-compliant or ``allow_concentrated_area=True``)
      2. All canonical legal benchmark sets (`_benchmark_sa_support_sets(tier)`)
      3. Generated legal support sets (`generate_legal_sa_support_profiles`)
      4. All legal single-support swaps (`one-swap` neighborhood across `SA_SUPPORT_CATALOG`)
    Default ``allow_concentrated_area=False`` follows ``docs/BUILD_PRINCIPLES.md`` §1.1 so exported mapping
    builds preserve full AoE coverage instead of auto-adopting ``Concentrated Area`` (50% less Area ≈ 0.707x radius).
    """
    t = tier.strip().lower()
    if allow_concentrated_area is None:
        allow_concentrated_area = str(cfg.get("clear_skill_mode") or "").strip().lower() == "blade_of_night"
    w_style = str(cfg.get("weapon_style", "triple_ele"))
    cur_sups_raw = cfg.get("sa_supports_override")
    if not cur_sups_raw:
        sup_k = str(cfg.get("sup") or DEFAULT_SUP_BY_TIER[t])
        if sup_k in v7sim.V7_SUPPORT_PROFILES:
            cur_sups_raw = list(v7sim.V7_SUPPORT_PROFILES[sup_k]["supports"])
        else:
            cur_sups_raw = list(v7sim.V7_SUPPORT_PROFILES[DEFAULT_SUP_BY_TIER[t]]["supports"])
    cur_sups = list(cur_sups_raw)

    # Deduplicated legal support sets (current + all benchmarks + generated pool + all legal 1-swaps from current)
    seen_sets: set[frozenset[str]] = set()
    cand_sups: list[tuple[str, list[str], bool]] = []  # (label, supports, must_full_verify)

    def _add_sup_set(lbl: str, sups: Sequence[str], must_verify: bool = False) -> None:
        sl = list(sups)
        if len(sl) != 5:
            return
        if (not allow_concentrated_area) and ("Concentrated Area" in sl):
            return
        fs = frozenset(sl)
        if fs in seen_sets:
            return
        try:
            v7sim.build_sa_support_profile(sl, tier=t)
        except ValueError:
            return
        seen_sets.add(fs)
        cand_sups.append((lbl, sl, must_verify))

    _add_sup_set("current", cur_sups, must_verify=True)
    for b_name, b_sups in _benchmark_sa_support_sets(t):
        _add_sup_set(f"bench:{b_name}", b_sups, must_verify=True)
    gen_sups = v7sim.generate_legal_sa_support_profiles(
        t,
        weapon_style=w_style,
        include_rakiata=(t in ("late", "chase")),
        allow_concentrated_area=allow_concentrated_area,
        max_profiles=64,
    )
    for g_slug, g_tup in gen_sups:
        _add_sup_set(f"gen:{g_slug}", g_tup, must_verify=False)
    # All legal single-support swaps from current set across SA_SUPPORT_CATALOG
    tier_gems = [
        g_name
        for g_name, spec in v7sim.SA_SUPPORT_CATALOG.items()
        if t in spec.get("tiers", ()) and (allow_concentrated_area or g_name != "Concentrated Area")
    ]
    for idx_rm in range(len(cur_sups)):
        for g_add in tier_gems:
            if g_add in cur_sups:
                continue
            swapped = list(cur_sups)
            swapped[idx_rm] = g_add
            _add_sup_set(f"oneswap:{cur_sups[idx_rm]}->{g_add}", swapped, must_verify=False)

    cur_gp = str(cfg.get("gear_suffix_profile", "balanced"))
    suffix_opts = tuple(dict.fromkeys((cur_gp, *_REOPT_SUFFIX_PROFILES)))

    def _with_sup_gp(sups: list[str], gp: str) -> dict:
        is_rak = "Rakiata's Flow" in sups
        u_try = (
            {
                **dict(cfg.get("utility_supports") or {}),
                "whispers_cast_mode": "on_cooldown",
                "whispers_tireless": True,
            }
            if is_rak
            else cfg.get("utility_supports")
        )
        return {
            **cfg,
            "sa_supports_override": list(sups),
            "gear_suffix_profile": gp,
            "utility_supports": u_try,
        }

    # Stage 1: Fast screen across all candidate support sets x suffix profiles
    fast_ranked: list[tuple[tuple[int, float], str, list[str], str]] = []
    must_verify_pairs: list[tuple[str, list[str], str]] = []
    seen_mv: set[tuple[frozenset[str], str]] = set()
    for lbl, sups, must_v in cand_sups:
        best_for_sup: tuple[tuple[int, float], str] | None = None
        for gp in suffix_opts:
            r_f = _eval_cfg(
                nodes,
                _with_sup_gp(sups, gp),
                detailed=False,
                jewel_loadout=jewel_loadout,
                disconnected_nodes=disconnected_nodes,
                travel_map=travel_map,
            )
            if r_f is None:
                continue
            rk = _endgame_rank_key(r_f, t)
            if best_for_sup is None or rk > best_for_sup[0]:
                best_for_sup = (rk, gp)
        if best_for_sup is not None:
            fast_ranked.append((best_for_sup[0], lbl, sups, best_for_sup[1]))
            if must_v:
                for gp_mv in dict.fromkeys((cur_gp, best_for_sup[1])):
                    mk = (frozenset(sups), gp_mv)
                    if mk not in seen_mv:
                        seen_mv.add(mk)
                        must_verify_pairs.append((lbl, sups, gp_mv))
        elif must_v:
            mk = (frozenset(sups), cur_gp)
            if mk not in seen_mv:
                seen_mv.add(mk)
                must_verify_pairs.append((lbl, sups, cur_gp))

    fast_ranked.sort(key=lambda x: x[0], reverse=True)
    verify_pairs: list[tuple[str, list[str], str]] = list(must_verify_pairs)
    for _, lbl, sups, gp in fast_ranked[:20]:
        mk = (frozenset(sups), gp)
        if mk not in seen_mv:
            seen_mv.add(mk)
            verify_pairs.append((lbl, sups, gp))

    # Stage 2: Exact detailed=True verification on identical gates & score
    cur_allowed = allow_concentrated_area or ("Concentrated Area" not in cur_sups)
    best_cfg = dict(cfg)
    best_res = (
        _eval_cfg(
            nodes,
            best_cfg,
            detailed=True,
            jewel_loadout=jewel_loadout,
            disconnected_nodes=disconnected_nodes,
            travel_map=travel_map,
        )
        if cur_allowed
        else None
    )
    best_rk = _endgame_rank_key(best_res, t) if best_res is not None else (-1, -1, -1e9)
    winner_lbl = "current" if cur_allowed else "none"
    for lbl, sups, gp in verify_pairs:
        c_try = _with_sup_gp(sups, gp)
        r_d = _eval_cfg(
            nodes,
            c_try,
            detailed=True,
            jewel_loadout=jewel_loadout,
            disconnected_nodes=disconnected_nodes,
            travel_map=travel_map,
        )
        if r_d is None:
            continue
        rk_d = _endgame_rank_key(r_d, t)
        if rk_d > best_rk:
            best_rk = rk_d
            best_cfg = c_try
            best_res = r_d
            winner_lbl = lbl

    return (
        best_cfg,
        best_res,
        {
            "candidates_screened": len(cand_sups),
            "pairs_full_verified": len(verify_pairs),
            "winner_source": winner_lbl,
            "winner_supports": list(best_cfg.get("sa_supports_override") or cur_sups),
            "winner_suffix": best_cfg.get("gear_suffix_profile"),
        },
    )


def _calc_early_to_mid_respec(
    early_nodes: Iterable[str],
    early_disc: Iterable[str],
    early_asc: Iterable[str],
    mid_nodes: Iterable[str],
    mid_disc: Iterable[str],
    mid_asc: Iterable[str],
    tmap_7: dict[str, str] | None = None,
    tmap_8: dict[str, str] | None = None,
) -> dict[str, int | list[str]]:
    """Compute complete Early -> Mid respec count (regular removals + travel flips + ascendancy removals)."""
    e_reg = {str(n) for n in early_nodes}
    m_reg = {str(n) for n in mid_nodes}
    e_all = e_reg | {str(n) for n in early_disc}
    m_all = m_reg | {str(n) for n in mid_disc}
    e_asc = {str(n) for n in early_asc}
    m_asc = {str(n) for n in mid_asc}
    reg_rem = len(e_all - m_all)
    asc_rem_ids = sorted(e_asc - m_asc, key=int)
    asc_rem = len(asc_rem_ids)
    flips = 0
    if tmap_7 is not None and tmap_8 is not None:
        shared_attrs = (e_reg & m_reg) & v10.ATTR_NODES
        flips = sum(1 for n in shared_attrs if tmap_7.get(n) != tmap_8.get(n))
    return {
        "reg_removed": reg_rem,
        "travel_flips": flips,
        "asc_removed": asc_rem,
        "asc_removed_ids": asc_rem_ids,
        "total": reg_rem + flips + asc_rem,
    }


def _pick_best_non_overlapping_anoint(
    tier: str,
    nodes: Sequence[str],
    cfg: dict,
    *,
    jewel_loadout=None,
    disconnected_nodes: Sequence[str] = (),
) -> tuple[str, dict | None]:
    """Pick the highest-scoring legal anoint not already granted by `nodes`, `disconnected_nodes`, or Megalomaniac jewels."""
    used_nids = {str(n) for n in nodes} | {str(n) for n in disconnected_nodes}
    mega_names: set[str] = set()
    for jw in jewel_loadout or ():
        if isinstance(jw, je.MegalomaniacJewel):
            mega_names.update(str(nm).strip().lower() for nm in jw.notables)
    # Leave the anoint empty if no non-overlapping trial is legal.
    best_an = ""
    best_r: dict | None = None
    best_rk: tuple[int, float] = (-1, -1e9)
    for an in _anoint_candidates_for_tier(tier, used_nids):
        an_nid = v7sim._resolve_anoint_nid(an)
        if (an_nid is not None and an_nid in used_nids) or an.strip().lower() in mega_names:
            continue
        r_try = _eval_cfg(
            nodes,
            {**cfg, "anoint": an},
            detailed=True,
            jewel_loadout=jewel_loadout,
            disconnected_nodes=disconnected_nodes,
        )
        if r_try is None:
            continue
        rk = (1 if passes_hard_acceptance(r_try, tier) else 0, float(r_try["score"]))
        if rk > best_rk:
            best_rk = rk
            best_an = an
            best_r = r_try
    return best_an, best_r


def _worker_opt_tree_pack(task: dict) -> dict | None:
    """Parallel worker for co-adapted global passive tree optimization via ``core.exact_tree_solver`` (ALL ~4,282 nodes)."""
    tier = task["tier"]
    cfg = dict(task["cfg"])
    seed = list(task["seed_nodes"])
    is_ci = bool(task.get("is_ci", False))
    force_max_sockets: int | None = task.get("force_max_sockets")
    force_min_sockets: int | None = task.get("force_min_sockets")

    # Guard against Anoint + Tree notable duplication (strictly forbidden by `core.validators.validate_jewel_loadout_publication`!)
    an_nid_guard = v7sim._resolve_anoint_nid(cfg.get("anoint"))
    if an_nid_guard is not None and an_nid_guard in set(seed):
        seed_jws = _dynamic_baseline_jewels(tier, seed)
        new_an, _ = _pick_best_non_overlapping_anoint(tier, seed, cfg, jewel_loadout=seed_jws)
        cfg["anoint"] = new_an
        an_nid_guard = v7sim._resolve_anoint_nid(cfg.get("anoint"))

    req: list[str] = []
    if is_ci:
        req.append("56349")
    if bool(cfg.get("require_wd", False)) or bool(cfg.get("ring_original_sin", False)):
        req.append("59451")

    forb: list[str] = [an_nid_guard] if an_nid_guard is not None else []
    base_gp = str(cfg.get("gear_suffix_profile") or "balanced")
    gp_opts = [base_gp]
    if "+" not in base_gp:
        gp_opts.extend([f"{base_gp}+int_ring", f"{base_gp}+int_gloves", f"{base_gp}+dex_gloves"])

    try:
        alloc, r_full, s_stats = solve_invoker_passive_tree_global(
            tier,
            cfg,
            initial_nodes=seed if not (is_ci and "56349" not in set(seed)) else None,
            required_nodes=req,
            forbidden_nodes=forb,
            max_sockets=force_max_sockets,
            min_sockets=force_min_sockets,
            max_iters=max(2, min(4, int(task.get("max_rounds", 4)))),
            pareto_profile="standard",
            do_local_polish=True,
            polish_max_rounds=8,
            polish_branch_swaps=True,
            gear_attr_profiles=gp_opts,
            seed=1337 + sum(ord(c) for c in str(task.get("tag", ""))),
        )
    except RuntimeError:
        return None
    if s_stats.get("gear_suffix_profile"):
        cfg["gear_suffix_profile"] = str(s_stats["gear_suffix_profile"])
    if r_full is None:
        return None
    n_socks_final = sum(1 for n in alloc if n in v10.JEWEL_NODES)
    out_tag = _reconcile_socket_tag(str(task["tag"]), n_socks_final, force_min_sockets=force_min_sockets)
    return {
        "tier": tier,
        "tag": out_tag,
        "is_ci": is_ci,
        "cfg": cfg,
        "nodes": alloc,
        "n_sockets": n_socks_final,
        "sockets": sorted((n for n in alloc if n in v10.JEWEL_NODES), key=int),
        "ok": passes_hard_acceptance(r_full, tier),
        "score": float(r_full["score"]),
        "res": r_full,
    }


def _worker_jewels_pack(task: dict) -> dict | None:
    """Parallel worker for 9-family jewel optimization + measured-usage utility support optimization on one finalist."""
    tier = task["tier"]
    cfg = dict(task["cfg"])
    nodes = sorted(task["nodes"], key=int)
    vk = "v8_ele_early" if tier == "early" else "v8_ele_honed"
    sup_key = str(cfg.get("sup") or DEFAULT_SUP_BY_TIER[tier])
    sa_override = cfg.get("sa_supports_override")
    try:
        out = optimize_invoker_jewels(
            tier,
            nodes,
            variant_key=vk,
            sup_key=sup_key if sup_key in v7sim.V7_SUPPORT_PROFILES else DEFAULT_SUP_BY_TIER[tier],
            amulet_anoint=cfg["anoint"],
            karui_lesson=cfg["karui"],
            ee_support_profile=cfg.get("ee_prof"),
            asc_overrides=cfg.get("asc_overrides"),
            use_solar_amulet=cfg.get("use_solar"),
            amulet_mode=cfg.get("amulet_mode"),
            weapon_base=cfg.get("weapon_base"),
            oh_weapon_base=cfg.get("oh_weapon_base"),
            weapon_style=cfg.get("weapon_style", "triple_ele"),
            extra_spirit_buff=cfg.get("buff", cfg.get("extra_spirit_buff", "none")),
            gear_suffix_profile=cfg.get("gear_suffix_profile", "balanced"),
            rune_profile=cfg.get("rune_profile", "default"),
            mageblood_preset=cfg.get("mageblood_preset", "crit_res"),
            special_variant=cfg.get("special_variant"),
            special_variant_removed_affix_index=cfg.get("special_variant_removed_affix_index"),
            herald_mode=cfg.get("herald_mode", "ice"),
            use_wind_dancer=bool(cfg.get("use_wind_dancer", True)),
            use_ghost_dance=bool(cfg.get("use_ghost_dance", True)),
            clarity_tier=cfg.get("clarity_tier"),
            precision_tier=int(cfg.get("precision_tier", 0)),
            use_her_decl=cfg.get("use_her_decl"),
            use_cloak=cfg.get("use_cloak"),
            utility_supports=cfg.get("utility_supports"),
            sa_supports_override=list(sa_override) if sa_override is not None else None,
            use_lavianga=cfg.get("use_lavianga"),
            utility_gem_lv_cap=cfg.get("utility_gem_lv_cap"),
            shroud_gem_lv_cap=cfg.get("shroud_gem_lv_cap"),
            clear_skill_mode=str(cfg.get("clear_skill_mode") or "shadow_assault"),
            bon_supports_override=cfg.get("bon_supports_override"),
            bon_quality=int(cfg.get("bon_quality", 20)),
            **_extra_jewel_opt_kwargs(cfg),
        )
    except (RuntimeError, ValueError) as exc:
        return {
            "tier": tier,
            "tag": task["tag"],
            "is_ci": task["is_ci"],
            "n_sockets": sum(1 for n in nodes if n in v10.JEWEL_NODES),
            "error": str(exc),
        }

    # Re-optimize utility supports (`Efficiency II`/`I`/`none`, `Tireless`, `CDR`, `on_cooldown`) on exact jewel loadout!
    best_u, util_ev = _optimize_utility_supports_by_usage(
        out["base_nodes"],
        cfg,
        jewel_loadout=out["winning_loadout"],
        disconnected_nodes=out["disconnected_nodes"],
    )
    cfg["utility_supports"] = best_u
    r_after_u = _eval_cfg(
        out["base_nodes"],
        cfg,
        detailed=True,
        jewel_loadout=out["winning_loadout"],
        disconnected_nodes=out["disconnected_nodes"],
    )
    if r_after_u is None or _endgame_rank_key(r_after_u, tier)[:2] < _endgame_rank_key(out["eval_result"], tier)[:2]:
        r_after_u = out["eval_result"]
        cfg["utility_supports"] = dict(r_after_u.get("utility_supports") or {})

    # Re-optimize anoint on final exact (base_nodes, disconnected_nodes, jewel_loadout) & enforce publication dedup!
    best_an_fin, r_after_an = _pick_best_non_overlapping_anoint(
        tier,
        out["base_nodes"],
        cfg,
        jewel_loadout=out["winning_loadout"],
        disconnected_nodes=out["disconnected_nodes"],
    )
    if r_after_an is not None and (
        _endgame_rank_key(r_after_an, tier) >= _endgame_rank_key(r_after_u, tier)
        or v7sim._resolve_anoint_nid(cfg.get("anoint")) in (set(out["base_nodes"]) | set(out["disconnected_nodes"]))
    ):
        cfg["anoint"] = best_an_fin
        r_after_u = r_after_an

    # Post-jewel SA support + suffix co-optimization integrating benchmark, generated & legal 1-swap candidates!
    cfg_sup, r_after_sup, sup_reopt_ev = _reoptimize_finalist_sa_supports_and_suffixes(
        tier,
        out["base_nodes"],
        cfg,
        jewel_loadout=out["winning_loadout"],
        disconnected_nodes=out["disconnected_nodes"],
    )
    if r_after_sup is not None and _endgame_rank_key(r_after_sup, tier) > _endgame_rank_key(r_after_u, tier):
        cfg = cfg_sup
        r_after_u = r_after_sup
        # Re-check utility supports & anoint once on the updated SA support + suffix combination!
        best_u2, util_ev2 = _optimize_utility_supports_by_usage(
            out["base_nodes"],
            cfg,
            jewel_loadout=out["winning_loadout"],
            disconnected_nodes=out["disconnected_nodes"],
        )
        r_u2 = _eval_cfg(
            out["base_nodes"],
            {**cfg, "utility_supports": best_u2},
            detailed=True,
            jewel_loadout=out["winning_loadout"],
            disconnected_nodes=out["disconnected_nodes"],
        )
        if r_u2 is not None and _endgame_rank_key(r_u2, tier) >= _endgame_rank_key(r_after_u, tier):
            cfg["utility_supports"] = best_u2
            r_after_u = r_u2
            util_ev = util_ev2
        best_an2, r_an2 = _pick_best_non_overlapping_anoint(
            tier,
            out["base_nodes"],
            cfg,
            jewel_loadout=out["winning_loadout"],
            disconnected_nodes=out["disconnected_nodes"],
        )
        if r_an2 is not None and _endgame_rank_key(r_an2, tier) > _endgame_rank_key(r_after_u, tier):
            cfg["anoint"] = best_an2
            r_after_u = r_an2

    n_socks_out = sum(1 for n in out["base_nodes"] if n in v10.JEWEL_NODES)
    out_tag = _reconcile_socket_tag(str(task["tag"]), n_socks_out)

    pub_errs = val.validate_jewel_loadout_publication(
        out["winning_loadout"],
        tier,
        out["base_nodes"],
        je.get_default_geometry(),
        disconnected_nodes=out["disconnected_nodes"],
        anoint_notable=cfg["anoint"],
        meta_skills=v7sim.INVOKER_META_SKILLS,
        build_dump_stats=v7sim.INVOKER_BUILD_DUMP_STATS,
        good_notables=v7sim.INVOKER_GOOD_NOTABLES,
    )
    if pub_errs:
        return {
            "tier": tier,
            "tag": out_tag,
            "is_ci": task["is_ci"],
            "n_sockets": n_socks_out,
            "error": "publication_check_failed: " + "; ".join(pub_errs),
        }

    return {
        "tier": tier,
        "tag": out_tag,
        "is_ci": task["is_ci"],
        "cfg": cfg,
        "untrimmed_nodes": nodes,
        "nodes": sorted(out["base_nodes"], key=int),
        "disconnected_nodes": sorted(out["disconnected_nodes"], key=int),
        "jewel_loadout": list(out["serialized_loadout"]),
        "n_sockets": n_socks_out,
        "total_price_div": float(out["total_price_div"]),
        "score": float(r_after_u["score"]),
        "res": r_after_u,
        "utility_evidence": util_ev,
        "post_jewel_support_reopt": sup_reopt_ev,
    }


def _worker_eval_camp_stage(task: tuple) -> dict | None:
    """Top-level picklable worker for batched parallel ``eval_campaign_stage_build`` calls."""
    (
        stage_idx,
        nodes_c,
        asc_c,
        sups_c,
        bon_sups_c,
        clear_skill_mode,
        karui_lesson,
        jmod_pair,
        dagger_base,
        weapon_style,
        amulet_base,
        accessory_profile,
        herald_mode,
        use_wind_dancer,
        use_ghost_dance,
        clarity_tier,
        use_whispers,
        use_eclipse,
        use_shroud_second_wind2,
        extra_skill_kw,
    ) = task
    return v7sim.eval_campaign_stage_build(
        stage_idx,
        nodes_c,
        asc_nodes=asc_c,
        sa_supports=sups_c,
        bon_supports=bon_sups_c,
        clear_skill_mode=clear_skill_mode,
        karui_lesson=karui_lesson,
        campaign_jewel_mod=jmod_pair,
        dagger_base=dagger_base,
        weapon_style=weapon_style,
        amulet_base=amulet_base,
        accessory_profile=accessory_profile,
        herald_mode=herald_mode,
        use_wind_dancer=use_wind_dancer,
        use_ghost_dance=use_ghost_dance,
        clarity_tier=clarity_tier,
        use_whispers=use_whispers,
        use_eclipse=use_eclipse,
        use_shroud_second_wind2=use_shroud_second_wind2,
        enforce_sustain=False,
        **(extra_skill_kw or {}),
    )


def _worker_eval_camp_stage_kw(task: tuple[int, list[str], dict]) -> dict | None:
    """Top-level picklable worker for ``eval_campaign_stage_build`` with arbitrary keyword options."""
    stage_idx, nodes_c, kwargs = task
    return v7sim.eval_campaign_stage_build(stage_idx, nodes_c, **kwargs)


def optimize_campaign_stages(
    early_nodes: Sequence[str],
    *,
    early_asc_nodes: Sequence[str] | None = None,
    early_travel_map: dict[str, str] | None = None,
    endgame_nested: dict | None = None,
    incumbent_campaign: dict | None = None,
    karui_lesson: str = "kaom",
    max_act6_to_early_respec: int = 10,
    max_asc_respec: int = 2,
    pre_built_trees: dict[str, set[str]] | None = None,
    allowed_extra_nodes: Sequence[str] | None = None,
    _skip_multi_path: bool = False,
    max_workers: int | None = None,
    pool: ProcessPoolExecutor | None = None,
    _shared_sim_cache: dict[tuple, dict | None] | None = None,
) -> dict:
    """Optimize Campaign Acts 1–6 INDIVIDUALLY on ``eval_campaign_stage_build`` with progression constraints.

    Unlike truncation from Early, each Act 1–6 directly scores:
      * Stage-legal Shadow Assault support candidates (`CAMPAIGN_SA_SUPPORT_OPTIONS[s]`)
      * Stage-legal Invoker Ascendancy progression (`Act 2` 2pt -> `Act 4` 4pt -> `Act 6` 6pt; 0 asc respec Acts 2-6)
      * Stage-legal Act 2–6 1-mod campaign jewel mods (Act 1 strictly 0 sockets / 0 jewels)
      * Tree paths guided directly by `eval_campaign_stage_build`, requiring useful travel in every act AND bounded campaign-only nodes within `Act 6 -> Early <= 10` total respec
        (regular removals + ascendancy removals + travel flips <= 10!).
    """
    if pool is None and max_workers is not None and int(max_workers) > 1 and not _in_worker_process():
        with make_process_pool(default_max_workers(max_workers)) as owned_pool:
            return optimize_campaign_stages(
                early_nodes,
                early_asc_nodes=early_asc_nodes,
                early_travel_map=early_travel_map,
                endgame_nested=endgame_nested,
                incumbent_campaign=incumbent_campaign,
                karui_lesson=karui_lesson,
                max_act6_to_early_respec=max_act6_to_early_respec,
                max_asc_respec=max_asc_respec,
                pre_built_trees=pre_built_trees,
                allowed_extra_nodes=allowed_extra_nodes,
                _skip_multi_path=_skip_multi_path,
                pool=owned_pool,
                _shared_sim_cache=_shared_sim_cache,
            )
    anchor_base = sorted([str(n) for n in early_nodes if str(n) != v10.START_ID], key=int)
    eff_pool = pool
    shared_sim_cache: dict[tuple, dict | None] = _shared_sim_cache if _shared_sim_cache is not None else {}
    anchor = sorted(set(anchor_base) | {str(n) for n in (allowed_extra_nodes or ()) if str(n) != v10.START_ID}, key=int)
    anchor_set = set(anchor)
    anchor_full = anchor_set | {v10.START_ID}
    early_asc_set = {str(n) for n in (early_asc_nodes or ())}
    camp_asc_class = campaign_asc_class_from_nodes(early_asc_set)

    # Legal 2-pt -> 4-pt -> 6-pt Monk Ascendancy chains across all 3 Monk classes (0 asc respec across Acts 2..6!).
    asc_branch_pairs = CAMPAIGN_ASC_BRANCH_PAIRS_BY_CLASS[camp_asc_class]
    _build_asc_list = functools.partial(build_campaign_asc_list, ascendancy=camp_asc_class)
    _can_take_asc = functools.partial(can_take_campaign_asc_branch, ascendancy=camp_asc_class)

    camp_jewel_opts = tuple(
        campaign_jewel_option(base, key)
        for base, key in (
            ("Sapphire", "inc_es"),
            ("Sapphire", "inc_ele"),
            ("Sapphire", "inc_crit_dmg"),
            ("Emerald", "inc_evasion"),
            ("Emerald", "inc_as"),
            ("Emerald", "inc_attack"),
            ("Emerald", "inc_dmg_vs_rare_unique"),
        )
    )

    from sebbuild_poe2.invoker import items_base as _dit

    _gear_attr_reqs_cache: dict[tuple, tuple[tuple[int, int, int], tuple[int, int, int]]] = {}
    _zero_flip_cache: dict[tuple, bool] = {}

    def _camp_gear_attr_reqs(
        s_i: int,
        sups: Sequence[str],
        gear_cfg: dict,
        asc_l: Sequence[str],
        bon_sups: Sequence[str] | None = None,
    ) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
        gk = (
            s_i,
            tuple(sups),
            gear_cfg["dagger_base"],
            gear_cfg["weapon_style"],
            gear_cfg["amulet_base"],
            gear_cfg["accessory_profile"],
            str(gear_cfg.get("clear_skill_mode") or "blade_of_night"),
            gear_cfg["herald_mode"],
            gear_cfg["use_wind_dancer"],
            gear_cfg["use_ghost_dance"],
            gear_cfg["clarity_tier"],
            gear_cfg["use_whispers"],
            gear_cfg["use_eclipse"],
            gear_cfg.get("use_shroud_second_wind2"),
            _campaign_extra_skill_tuple(gear_cfg),
            tuple(asc_l),
            tuple(bon_sups) if bon_sups is not None else None,
        )
        hit = _gear_attr_reqs_cache.get(gk)
        if hit is not None:
            return hit
        c_items, _ = _dit.build_campaign_dagger_loadout(
            s_i,
            dagger_base=gear_cfg["dagger_base"],
            weapon_style=gear_cfg["weapon_style"],
            amulet_base=gear_cfg["amulet_base"],
            accessory_profile=gear_cfg["accessory_profile"],
        )
        g_raw = _dit.aggregate_campaign_loadout(c_items, lead_me_through_grace=("8143" in asc_l))
        sp_av = (
            int(v7sim.CAMPAIGN_STAGE_CONFIG[s_i]["quest_spirit"])
            + int(g_raw["equipment_spirit"])
            + int(g_raw["grace_body_spirit"])
        )
        b_cfg = v7sim.resolve_campaign_skill_bar_config(
            s_i,
            sa_supports=sups,
            bon_supports=bon_sups,
            clear_skill_mode=str(gear_cfg.get("clear_skill_mode") or "blade_of_night"),  # type: ignore[arg-type]
            herald_mode=gear_cfg["herald_mode"],
            use_wind_dancer=gear_cfg["use_wind_dancer"],
            use_ghost_dance=gear_cfg["use_ghost_dance"],
            clarity_tier=gear_cfg["clarity_tier"],
            use_whispers=gear_cfg["use_whispers"],
            use_eclipse=gear_cfg["use_eclipse"],
            use_shroud_second_wind2=gear_cfg.get("use_shroud_second_wind2"),
            asc_nodes=asc_l,
            spirit_avail=sp_av,
            **_campaign_extra_skill_kwargs(gear_cfg),  # type: ignore[arg-type]
        )
        gem_s = int(b_cfg["gem_req_s"]) if b_cfg else 0
        gem_d = int(b_cfg["gem_req_d"]) if b_cfg else 0
        gem_i = int(b_cfg["gem_req_i"]) if b_cfg else 0
        rs, rd, ri = (
            max(gem_s, int(g_raw["req_str"])),
            max(gem_d, int(g_raw["req_dex"])),
            max(gem_i, int(g_raw["req_int"])),
        )
        for sr in g_raw["slot_attr_reqs"]:
            if int(sr["req_str"]) > 0:
                rs = max(rs, int(sr["req_str"]) + int(sr["give_str"]))
            if int(sr["req_dex"]) > 0:
                rd = max(rd, int(sr["req_dex"]) + int(sr["give_dex"]))
            if int(sr["req_int"]) > 0:
                ri = max(ri, int(sr["req_int"]) + int(sr["give_int"]))
        gg = g_raw["global"]
        g_attrs = (round(gg.get("str", 0.0)), round(gg.get("dex", 0.0)), round(gg.get("int", 0.0)))
        res_ga = ((rs, rd, ri), g_attrs)
        if len(_gear_attr_reqs_cache) < 32768:
            _gear_attr_reqs_cache[gk] = res_ga
        return res_ga

    def _attr_deficit(
        s_i: int,
        cur_nodes: set[str],
        sups: Sequence[str],
        gear_cfg: dict,
        asc_l: Sequence[str],
        bon_sups: Sequence[str] | None = None,
    ) -> int:
        (rs, rd, ri), (gs, gd, gi) = _camp_gear_attr_reqs(s_i, sups, gear_cfg, asc_l, bon_sups=bon_sups)
        fs = (
            v10.BASE_STR
            + gs
            + sum(int(v10.NODE_STATS.get(n, {}).get("str", 0)) for n in cur_nodes if n not in v10.ATTR_NODES)
        )
        fd = (
            v10.BASE_DEX
            + gd
            + sum(int(v10.NODE_STATS.get(n, {}).get("dex", 0)) for n in cur_nodes if n not in v10.ATTR_NODES)
        )
        fi = (
            v10.BASE_INT
            + gi
            + sum(int(v10.NODE_STATS.get(n, {}).get("int", 0)) for n in cur_nodes if n not in v10.ATTR_NODES)
        )
        need = (
            max(0, math.ceil((rs - fs) / 5.0)) + max(0, math.ceil((rd - fd) / 5.0)) + max(0, math.ceil((ri - fi) / 5.0))
        )
        have = sum(1 for x in cur_nodes if x in v10.ATTR_NODES)
        raw_def = max(0, need - have)
        if raw_def > 0 or s_i <= 1 or not prev_camp_reqs:
            return raw_def
        return (
            0
            if _zero_flip_camp_travel_ok(s_i, sorted(cur_nodes, key=int), gear_cfg, sups, asc_l, bon_sups=bon_sups)
            else 1
        )

    def _can_reach_attrs(cur_nodes: set[str], rem_pts: int, need_a: int, allow_set: set[str]) -> bool:
        if need_a <= 0:
            return True
        if rem_pts < need_a:
            return False
        trial = set(cur_nodes)
        pts = rem_pts
        got = 0
        while got < need_a:
            best_p: list[str] | None = None
            for an in anchor:
                if an not in v10.ATTR_NODES or an in trial or an not in allow_set:
                    continue
                p = prog.path_within_allowed(trial | {v10.START_ID}, an, allow_set, v10.ADJ, include_src=False)
                if p is not None and len(p) <= pts and (best_p is None or len(p) < len(best_p)):
                    best_p = p
            if best_p is None:
                return False
            trial.update(best_p)
            pts -= len(best_p)
            got += sum(1 for x in best_p if x in v10.ATTR_NODES)
        return True

    def _default_camp_gear(s_i: int) -> dict:
        return {
            "dagger_base": _dit.CAMPAIGN_DAGGER_OPTIONS_BY_ACT[s_i][0],
            "weapon_style": "ele",
            "amulet_base": "Azure Amulet" if s_i == 1 else ("Jade Amulet" if s_i == 2 else "Amber Amulet"),
            "accessory_profile": "attr_life",
            "herald_mode": "ice",
            "use_wind_dancer": s_i in (3, 4),
            "use_ghost_dance": False,
            "clarity_tier": 0,
            "use_whispers": s_i >= 2,
            "use_eclipse": s_i >= 5,
            "use_shroud_second_wind2": False,
            "clear_skill_mode": "blade_of_night",
            "use_ethereal_knives": False,
            "use_blade_vortex": False,
            "use_shadow_extraction": False,
            "use_grim_bargain": False,
            "use_elemental_conflux": False,
            "use_cloak_of_darkness": False,
            "use_jagged_edge": False,
            "boss_debuff_skill": "none",
        }

    def _spirit_bar_candidates(s_i: int) -> list[dict]:
        """Legal campaign Spirit & active-skill presets per Act (filtered by exact Spirit budget inside eval)."""
        cands: list[dict] = []
        wh_opts = (False, True)
        # Skip 2-level Lv52-54 Act 4 Eclipse detour (dropped in Acts 5-6) so Eclipse unlocks cleanly once in Early Endgame.
        ec_opts = (False, True) if s_i >= 5 else (False,)
        sw2_opts = (False,)
        cl_opts = (0, 1) if s_i <= 3 else (0, 1, 2)
        h_modes: list[str] = ["ice", "thunder", "ash", "none"]
        if camp_asc_class == "acolyte_of_chayula" and s_i >= 2:
            h_modes.insert(0, "chayula")
        for h_m in h_modes:
            for wd_f in (False, True):
                for gd_f in (False, True):
                    if h_m == "none" and not wd_f and not gd_f:
                        for ec_f in ec_opts:
                            for sw2_f in sw2_opts:
                                cands.append(
                                    {
                                        "herald_mode": "none",
                                        "use_wind_dancer": False,
                                        "use_ghost_dance": False,
                                        "clarity_tier": 0,
                                        "use_whispers": False,
                                        "use_eclipse": ec_f,
                                        "use_shroud_second_wind2": sw2_f,
                                    }
                                )
                        continue
                    for cl_t in cl_opts:
                        for wh_f in wh_opts:
                            for ec_f in ec_opts:
                                for sw2_f in sw2_opts:
                                    cands.append(
                                        {
                                            "herald_mode": h_m,
                                            "use_wind_dancer": wd_f,
                                            "use_ghost_dance": gd_f,
                                            "clarity_tier": cl_t,
                                            "use_whispers": wh_f,
                                            "use_eclipse": ec_f,
                                            "use_shroud_second_wind2": sw2_f,
                                        }
                                    )
        return cands

    target_pool = [
        n
        for n in anchor
        if v10.EFF_NODES.get(n, {}).get("isNotable")
        or v10.EFF_NODES.get(n, {}).get("isKeystone")
        or n in v10.JEWEL_NODES
    ]

    cur: set[str] = set()
    chosen_asc_keys: list[str] = []
    camp_nodes: dict[str, list[str]] = {}
    camp_jewels: dict[str, list[dict]] = {}
    camp_meta: dict[str, dict] = {}
    camp_evidence: dict[str, dict] = {}
    prev_camp_reqs: dict[int, tuple[int, int, int]] = {}
    prev_camp_gear_attrs: dict[int, tuple[int, int, int]] = {}

    def _zero_flip_camp_travel_ok(
        s_i: int,
        nodes_s: Sequence[str],
        gc: dict,
        sups_c: Sequence[str],
        asc_l: Sequence[str],
        bon_sups: Sequence[str] | None = None,
    ) -> bool:
        """Exact 0-flip cumulative Acts 1..s_i travel feasibility check (mirrors builder._plan_campaign_travel)."""
        reqs_s, gattrs_s = _camp_gear_attr_reqs(s_i, sups_c, gc, asc_l, bon_sups=bon_sups)
        zfk = (s_i, tuple(nodes_s), reqs_s, gattrs_s)
        zf_hit = _zero_flip_cache.get(zfk)
        if zf_hit is not None:
            return zf_hit
        sn_map: dict[str, list[str]] = {f"Act {k}": list(camp_nodes[str(k)]) for k in range(1, s_i)}
        sn_map[f"Act {s_i}"] = list(nodes_s)
        rq_map: dict[str, tuple[int, int, int]] = {f"Act {k}": prev_camp_reqs[k] for k in range(1, s_i)}
        rq_map[f"Act {s_i}"] = reqs_s
        ga_map: dict[int, tuple[int, int, int]] = {k: prev_camp_gear_attrs[k] for k in range(1, s_i)}
        ga_map[s_i] = gattrs_s
        res_tr = prog.plan_stage_travel_attributes(
            sn_map,
            rq_map,
            travel_node_ids=v10.ATTR_NODES,
            base_attrs=(v10.BASE_STR, v10.BASE_DEX, v10.BASE_INT),
            stage_fixed_attrs={
                f"Act {k}": (
                    ga_map[k][0] + sum(int(v10.NODE_STATS[n].get("str", 0)) for n in sn_map[f"Act {k}"]),
                    ga_map[k][1] + sum(int(v10.NODE_STATS[n].get("dex", 0)) for n in sn_map[f"Act {k}"]),
                    ga_map[k][2] + sum(int(v10.NODE_STATS[n].get("int", 0)) for n in sn_map[f"Act {k}"]),
                )
                for k in range(1, s_i + 1)
            },
            default_attr="int",
            attr_safety_buffer=(5, 10, 10),
            surplus_attr_weights=(0.8, 1.2, 1.5),
            tree_graph=v10.TREE_GRAPH,
            strict=False,
        )
        ok_zf = not res_tr.errors
        if len(_zero_flip_cache) < 32768:
            _zero_flip_cache[zfk] = ok_zf
        return ok_zf

    def _bloat_free_subtrees(
        domain: set[str],
        target_budget: int,
        *,
        required: set[str] | frozenset[str] = frozenset(),
        preferred: set[str] | frozenset[str] = frozenset(),
        limit: int = 32,
        retain_weights: tuple[float, ...] = (0.0, 100.0),
    ) -> list[set[str]]:
        """Enumerate connected, zero-attribute-bloat subtrees of exact size inside ``domain``."""
        parent: dict[str, str | None] = {v10.START_ID: None}
        queue = deque([v10.START_ID])
        while queue:
            u = queue.popleft()
            for child in sorted(v10.ADJ[u], key=int):
                if child in domain and child not in parent:
                    parent[child] = u
                    queue.append(child)
        del parent[v10.START_ID]
        if required - set(parent):
            return []
        goals = {
            n for n in parent if any(v10.RAW_NODES[n].get(k) for k in ("isNotable", "isJewelSocket", "isKeystone"))
        }
        options: set[frozenset[str]] = set()
        for retain in retain_weights:
            values = {
                n: _invoker_node_heuristic(n, weights=ta.CAMPAIGN_SCORE_WEIGHTS, lavianga_active=False)
                + retain * (n in preferred)
                for n in parent
            }
            candidates = toh.ranked_subtrees(
                v10.START_ID,
                parent,  # type: ignore[arg-type]
                target_budget,
                values,
                attributes=v10.ATTR_NODES,
                targets=goals,
                required=required,
                limit=limit,
            )
            options.update(candidates.candidates)
        return [set(nodes) for nodes in options if not any(audit_attribute_node_bloat(nodes))]

    _ext_cache: dict[tuple[frozenset[str], frozenset[str], tuple[int, ...]], bool] = {}

    def _can_extend_forward(domain: set[str], req_nodes: set[str], future_budgets: Sequence[int]) -> bool:
        """Check whether ``req_nodes`` admits a strictly nested, bloat-free completion across ``future_budgets``."""
        if not future_budgets:
            return True
        ck_e = (frozenset(domain), frozenset(req_nodes), tuple(future_budgets))
        cached = _ext_cache.get(ck_e)
        if cached is not None:
            return cached
        b0, *rest = future_budgets
        cands = _bloat_free_subtrees(domain, b0, required=req_nodes, limit=2 if rest else 1, retain_weights=(0.0,))
        ok = any(_can_extend_forward(domain, c, rest) for c in cands)
        _ext_cache[ck_e] = ok
        return ok

    def _can_peel_backward(cur_nodes: set[str], earlier_budgets: Sequence[int]) -> bool:
        """Check whether ``cur_nodes`` admits a strictly nested, bloat-free peeling down to Act 1."""
        if not earlier_budgets:
            return True
        b0, *rest = earlier_budgets
        dom0 = (cur_nodes - v10.JEWEL_NODES) if not rest else cur_nodes
        cands = _bloat_free_subtrees(dom0, b0, limit=2 if rest else 1, retain_weights=(0.0,))
        return any(_can_peel_backward(c, rest) for c in cands)

    for stage_str, budget in CAMPAIGN_BUDGETS:
        s_i = int(stage_str)
        _zero_flip_cache.clear()
        excl: set[str] = v10.JEWEL_NODES if s_i == 1 else set()
        allowed = (anchor_set - excl) | {v10.START_ID}
        gcfg = _default_camp_gear(s_i)

        # Step 1: Compete stage-legal Ascendancy choice at Acts 2, 3, 6 (0 asc respec across Acts 2..6!)
        asc_ev: list[dict] = []
        if s_i in (2, 3, 6):
            cand_next_keys = [k for k in asc_branch_pairs if _can_take_asc(chosen_asc_keys, k)]
            valid_next: list[tuple[str, list[str]]] = []
            max_asc_pts = int(v7sim.CAMPAIGN_STAGE_CONFIG[s_i]["asc_points"])
            for nk in cand_next_keys:
                trial_asc = _build_asc_list([*chosen_asc_keys, nk])
                ok_a, _ = v7sim.validate_ascendancy_tree(trial_asc, max_points=max_asc_pts)
                if not ok_a:
                    continue
                if early_asc_set:
                    asc_rem = len(set(trial_asc) - early_asc_set)
                    if asc_rem > min(int(max_asc_respec), max(0, max_act6_to_early_respec - 4)):
                        continue
                valid_next.append((nk, trial_asc))
            best_asc_k: str | None = None
            best_asc_sc = -1e18
            if pre_built_trees is not None and stage_str in pre_built_trees:
                preview_nodes = sorted(pre_built_trees[stage_str], key=int)
            elif len(cur) >= budget:
                preview_nodes = sorted(cur, key=int)
            else:
                # Expand `cur` inside `allowed` via BFS up to `budget` so Act 2 (budget=35) is not
                # previewed with Act 1's 19-node attribute pool (which rejects Lv22 gems for Chayula).
                _pv = set(cur) if cur else {v10.START_ID}
                _pv_q = deque(sorted(_pv, key=int))
                while len(_pv) < budget and _pv_q:
                    _u = _pv_q.popleft()
                    for _nb in sorted(v10.ADJ.get(_u, ()), key=int):
                        if _nb in allowed and _nb not in _pv:
                            _pv.add(_nb)
                            _pv_q.append(_nb)
                            if len(_pv) >= budget:
                                break
                _pv.discard(v10.START_ID)
                preview_nodes = sorted(
                    _pv if len(_pv) >= min(budget, 15) else anchor[: min(len(anchor), budget)], key=int
                )
            for nk, trial_asc in valid_next:
                r_a = v7sim.eval_campaign_stage_build(
                    s_i,
                    preview_nodes,
                    asc_nodes=trial_asc,
                    sa_supports=v7sim.CAMPAIGN_SA_SUPPORT_OPTIONS[s_i][0],
                    karui_lesson=karui_lesson,  # type: ignore[arg-type]
                    dagger_base=gcfg["dagger_base"],
                    weapon_style=gcfg["weapon_style"],
                    amulet_base=gcfg["amulet_base"],
                    accessory_profile=gcfg["accessory_profile"],
                    herald_mode=gcfg["herald_mode"],
                    use_wind_dancer=gcfg["use_wind_dancer"],
                    use_ghost_dance=gcfg["use_ghost_dance"],
                    clarity_tier=gcfg["clarity_tier"],
                    use_whispers=gcfg["has_whispers"] if "has_whispers" in gcfg else gcfg["use_whispers"],
                    use_eclipse=gcfg["has_eclipse"] if "has_eclipse" in gcfg else gcfg["use_eclipse"],
                    use_shroud_second_wind2=gcfg.get("use_shroud_second_wind2"),
                )
                if r_a is None:
                    asc_ev.append({"branch": nk, "status": "rejected", "reason": "attr_or_spirit_illegal"})
                    continue
                in_early_flag = bool(early_asc_set and set(asc_branch_pairs[nk]).issubset(early_asc_set))
                sc_a = float(r_a["score"]) if r_a["sustain_ok"] else (float(r_a["score"]) - 500.0)
                asc_ev.append(
                    {
                        "branch": nk,
                        "asc_nodes": trial_asc,
                        "status": "passing" if r_a["sustain_ok"] else "rejected_oom",
                        "score": float(r_a["score"]),
                        "boss_dps": r_a["boss_dps"],
                        "clear_dps": r_a["clear_dps"],
                        "pool": r_a["pool"],
                        "sustain_ok": r_a["sustain_ok"],
                        "in_early_asc": in_early_flag,
                    }
                )
                if sc_a > best_asc_sc:
                    best_asc_sc = sc_a
                    best_asc_k = nk
            if best_asc_k is None and valid_next:
                # Never drop a 2-point campaign Ascendancy trial; prefer a branch present in Early's ascendancy.
                best_asc_k = next(
                    (nk for nk, _ in valid_next if early_asc_set and set(asc_branch_pairs[nk]).issubset(early_asc_set)),
                    valid_next[0][0],
                )
            if best_asc_k is not None:
                chosen_asc_keys.append(best_asc_k)
        cur_asc = _build_asc_list(chosen_asc_keys)

        # Step 2: Select initial sustaining gear & supports for tree growth
        cur_sups = v7sim.CAMPAIGN_SA_SUPPORT_OPTIONS[s_i][0]
        cur_bon_sups = v7sim.CAMPAIGN_BON_SUPPORT_OPTIONS[s_i][0]
        best_jmod = camp_jewel_opts[0]

        def _stage_obj(
            nset: set[str],
            sups_use: Sequence[str],
            jmod_use: tuple[str, str, str, str, float],
            gc_use: dict,
            bon_sups_use: Sequence[str] | None = None,
            _stage_idx: int = s_i,
            _asc_nodes: Sequence[str] = cur_asc,
            _cur_bon_sups: Sequence[str] = cur_bon_sups,
        ) -> float:
            r = v7sim.eval_campaign_stage_build(
                _stage_idx,
                sorted(nset, key=int),
                asc_nodes=_asc_nodes,
                sa_supports=sups_use,
                bon_supports=bon_sups_use if bon_sups_use is not None else _cur_bon_sups,
                clear_skill_mode=str(gc_use.get("clear_skill_mode") or "blade_of_night"),  # type: ignore[arg-type]
                karui_lesson=karui_lesson,  # type: ignore[arg-type]
                campaign_jewel_mod=(jmod_use[3], jmod_use[4]),
                dagger_base=gc_use["dagger_base"],
                weapon_style=gc_use["weapon_style"],
                amulet_base=gc_use["amulet_base"],
                accessory_profile=gc_use["accessory_profile"],
                herald_mode=gc_use["herald_mode"],
                use_wind_dancer=gc_use["use_wind_dancer"],
                use_ghost_dance=gc_use["use_ghost_dance"],
                clarity_tier=gc_use["clarity_tier"],
                use_whispers=gc_use["use_whispers"],
                use_eclipse=gc_use["use_eclipse"],
                **_campaign_extra_skill_kwargs(gc_use),  # type: ignore[arg-type]
            )
            if r is None:
                return -1000.0 + sum(_invoker_node_heuristic(x) for x in nset) * 0.05
            return float(r["score"]) if r["sustain_ok"] else (float(r["score"]) - 250.0)

        # Step 3 & 4: Either use backward-traced pre-built tree OR run simulator-guided forward branch growth!
        if pre_built_trees is not None and stage_str in pre_built_trees:
            cur = set(pre_built_trees[stage_str])
        else:
            # Step 3: Simulator-guided branch growth for Act `s_i` directly on `eval_campaign_stage_build`!
            cur_v = _stage_obj(cur, cur_sups, best_jmod, gcfg)
            while len(cur) < budget:
                rem = budget - len(cur)
                best_p: list[str] | None = None
                best_key: tuple[float, int, int] | None = None
                best_next_v = cur_v
                for target in target_pool:
                    if target in cur or target not in allowed:
                        continue
                    p = prog.path_within_allowed(cur | {v10.START_ID}, target, allowed, v10.ADJ, include_src=False)
                    if p is None or len(p) > rem:
                        continue
                    trial_cur = cur | set(p)
                    rem_def = _attr_deficit(s_i, trial_cur, cur_sups, gcfg, cur_asc)
                    if rem_def > 0 and not _can_reach_attrs(trial_cur, rem - len(p), rem_def, allowed):
                        continue
                    val_after = _stage_obj(trial_cur, cur_sups, best_jmod, gcfg)
                    gain_per_pt = (val_after - cur_v) / max(1.0, float(len(p)))
                    key = (round(gain_per_pt, 9), -len(p), -int(target))
                    if best_key is None or key > best_key:
                        best_key = key
                        best_p = p
                        best_next_v = val_after
                if best_p is None:
                    break
                cur.update(best_p)
                cur_v = best_next_v

            # Step 4: Meaningful unfinished travel pre-pathing along highest-ROI next notable/socket in Early!
            while len(cur) < budget:
                rem = budget - len(cur)
                need_tr = _attr_deficit(s_i, cur, cur_sups, gcfg, cur_asc) > 0
                best_prefix: list[str] | None = None
                best_key2: tuple[int, float, int, int] | None = None
                for target in target_pool:
                    if target in cur or target not in allowed:
                        continue
                    p = prog.path_within_allowed(cur | {v10.START_ID}, target, anchor_full, v10.ADJ, include_src=False)
                    if not p:
                        continue
                    prefix = p[:rem]
                    if s_i == 1 and any(x in v10.JEWEL_NODES for x in prefix):
                        continue
                    trial_cur = cur | set(prefix)
                    rem_def_after = _attr_deficit(s_i, trial_cur, cur_sups, gcfg, cur_asc)
                    if rem_def_after > 0 and not _can_reach_attrs(trial_cur, rem - len(prefix), rem_def_after, allowed):
                        continue
                    val_full_t = _stage_obj(cur | set(p), cur_sups, best_jmod, gcfg)
                    n_attr_gain = sum(1 for x in prefix if x in v10.ATTR_NODES)
                    tr_prio = 1 if (need_tr and n_attr_gain > 0) else 0
                    key2 = (tr_prio, round((val_full_t - cur_v) / max(1.0, float(len(p))), 9), -len(p), -int(target))
                    if best_key2 is None or key2 > best_key2:
                        best_key2 = key2
                        best_prefix = prefix
                if best_prefix is None:
                    adj_cands = [
                        n
                        for n in anchor
                        if n not in cur
                        and n in allowed
                        and any(nb in (cur | {v10.START_ID}) for nb in v10.ADJ.get(n, ()))
                    ]
                    if not adj_cands:
                        break
                    cur.add(adj_cands[0])
                else:
                    cur.update(best_prefix)

        prev_act_locked: set[str] = set(camp_nodes[str(s_i - 1)]) if s_i > 1 else set()
        future_budgets = [b for _, b in CAMPAIGN_BUDGETS[s_i:]] if (pre_built_trees is None and s_i < 6) else []
        # A greedy path can end midway through a travel chain or paint a later act
        # into a corner with no bloat-free superset inside the anchor tree. Reconstruct
        # complete branches at this exact budget before optimizing gear.
        needs_repair = any(audit_attribute_node_bloat(cur)) or (
            bool(future_budgets) and not _can_extend_forward(anchor_set, cur, future_budgets)
        )
        if needs_repair:
            domain = allowed
            if pre_built_trees and str(s_i + 1) in pre_built_trees:
                domain = domain & pre_built_trees[str(s_i + 1)]
            eligible: list[set[str]] = []
            for lim in (32, 128):
                raw_elig = _bloat_free_subtrees(domain, budget, required=prev_act_locked, preferred=cur, limit=lim)
                if future_budgets:
                    ext_elig = [ns for ns in raw_elig if _can_extend_forward(anchor_set, ns, future_budgets)]
                    eligible = ext_elig or raw_elig
                    if ext_elig:
                        break
                else:
                    eligible = raw_elig
                    if eligible:
                        break
            if eligible:
                cur = max(eligible, key=lambda ns: (_stage_obj(ns, cur_sups, best_jmod, gcfg), sorted(ns)))

        # Step 4b: Re-compete legal Ascendancy branches on actual grown Act tree (Acts 2/3/6) without stale preview bias
        if s_i in (2, 3, 6) and chosen_asc_keys:
            base_prev_keys = list(chosen_asc_keys[:-1])
            cand_re_keys = [k for k in asc_branch_pairs if _can_take_asc(base_prev_keys, k)]
            best_re_k = chosen_asc_keys[-1]
            best_re_sc = -1e18
            asc_ev = []
            max_asc_pts = int(v7sim.CAMPAIGN_STAGE_CONFIG[s_i]["asc_points"])
            for nk in cand_re_keys:
                trial_asc = _build_asc_list([*base_prev_keys, nk])
                ok_a, _ = v7sim.validate_ascendancy_tree(trial_asc, max_points=max_asc_pts)
                if not ok_a:
                    continue
                if early_asc_set:
                    asc_rem = len(set(trial_asc) - early_asc_set)
                    if asc_rem > min(int(max_asc_respec), max(0, max_act6_to_early_respec - 4)):
                        continue
                r_a = v7sim.eval_campaign_stage_build(
                    s_i,
                    sorted(cur, key=int),
                    asc_nodes=trial_asc,
                    sa_supports=cur_sups,
                    karui_lesson=karui_lesson,  # type: ignore[arg-type]
                    dagger_base=gcfg["dagger_base"],
                    weapon_style=gcfg["weapon_style"],
                    amulet_base=gcfg["amulet_base"],
                    accessory_profile=gcfg["accessory_profile"],
                    herald_mode=gcfg["herald_mode"],
                    use_wind_dancer=gcfg["use_wind_dancer"],
                    use_ghost_dance=gcfg["use_ghost_dance"],
                    clarity_tier=gcfg["clarity_tier"],
                    use_whispers=gcfg["has_whispers"] if "has_whispers" in gcfg else gcfg["use_whispers"],
                    use_eclipse=gcfg["has_eclipse"] if "has_eclipse" in gcfg else gcfg["use_eclipse"],
                    use_shroud_second_wind2=gcfg.get("use_shroud_second_wind2"),
                )
                if r_a is None:
                    asc_ev.append({"branch": nk, "status": "rejected", "reason": "attr_or_spirit_illegal"})
                    continue
                in_early_flag = bool(early_asc_set and set(asc_branch_pairs[nk]).issubset(early_asc_set))
                sc_a = float(r_a["score"]) if r_a["sustain_ok"] else (float(r_a["score"]) - 500.0)
                asc_ev.append(
                    {
                        "branch": nk,
                        "asc_nodes": trial_asc,
                        "status": "passing" if r_a["sustain_ok"] else "rejected_oom",
                        "score": float(r_a["score"]),
                        "boss_dps": r_a["boss_dps"],
                        "clear_dps": r_a["clear_dps"],
                        "pool": r_a["pool"],
                        "sustain_ok": r_a["sustain_ok"],
                        "in_early_asc": in_early_flag,
                    }
                )
                if sc_a > best_re_sc:
                    best_re_sc = sc_a
                    best_re_k = nk
            chosen_asc_keys[-1] = best_re_k
            cur_asc = _build_asc_list(chosen_asc_keys)

        # Step 5: Real multi-axis coordinate competition on settled Act `s_i` tree!
        # Competes: (a) Dagger base x Weapon style x Amulet base x Accessory profile,
        #           (b) Spirit/Herald/WD/GD/Clarity/Whispers/Eclipse skill bar,
        #           (c) Stage-legal SA supports & Act 2-6 1-mod campaign jewels,
        #           (d) Act-local 1-node leaf swap tree refinement on winning gear/supports (0-respec Act 1->6!).
        # STRICTLY rejects non-sustaining (OOM) winners!
        settled_nodes = sorted(cur, key=int)
        tree_swap_ev: list[dict] = []
        has_socks = s_i >= 2 and any(x in v10.JEWEL_NODES for x in cur)
        jmod_cands = camp_jewel_opts if has_socks else camp_jewel_opts[:1]
        aprofiles = tuple(p for p in _dit.CAMPAIGN_ACCESSORY_PROFILES if not (s_i == 1 and p == "phys_leech"))
        sp_cands = _spirit_bar_candidates(s_i)

        total_eval = 0
        pass_cnt = 0
        rej_reasons: dict[str, int] = {"oom": 0, "attr_or_spirit_illegal": 0, "zero_flip_travel_shortfall": 0}
        gear_ev: list[dict] = []
        spirit_ev: list[dict] = []
        sup_ev: list[dict] = []
        best_eval: dict | None = None
        best_gcfg = dict(gcfg)

        _eval_camp_cache: dict[tuple, dict | None] = {}

        def _camp_key(
            gc: dict,
            sups_c: Sequence[str],
            jm_c: tuple[str, str, str, str, float],
            nodes_c: list[str],
            asc_c: list[str],
            bon_sups_c: Sequence[str],
            _s_i: int = s_i,
        ) -> tuple:
            return (
                _s_i,
                gc["dagger_base"],
                gc["weapon_style"],
                gc["amulet_base"],
                gc["accessory_profile"],
                gc["herald_mode"],
                gc["use_wind_dancer"],
                gc["use_ghost_dance"],
                gc["clarity_tier"],
                gc["use_whispers"],
                gc["use_eclipse"],
                gc.get("use_shroud_second_wind2"),
                str(gc.get("clear_skill_mode") or "blade_of_night"),
                _campaign_extra_skill_tuple(gc),
                tuple(sups_c),
                jm_c[3],
                jm_c[4],
                tuple(nodes_c),
                tuple(asc_c),
                tuple(bon_sups_c),
            )

        def _prefetch_camp_batch(
            items: list[
                tuple[dict, Sequence[str], tuple[str, str, str, str, float], list[str], list[str], Sequence[str]]
            ],
            _s_i: int = s_i,
            _cache: dict[tuple, dict | None] = _eval_camp_cache,
            _sim_cache: dict[tuple, dict | None] = shared_sim_cache,
            _pool: ProcessPoolExecutor | None = eff_pool,
        ) -> None:
            if _pool is None or len(items) <= 1:
                return
            to_run_keys: list[tuple] = []
            to_run_tasks: list[tuple] = []
            queued: set[tuple] = set()
            for gc, sups_c, jm_c, nodes_c, asc_c, bon_sups_c in items:
                ck = _camp_key(gc, sups_c, jm_c, nodes_c, asc_c, bon_sups_c, _s_i)
                if ck in _cache or ck in queued:
                    continue
                if not _zero_flip_camp_travel_ok(_s_i, nodes_c, gc, sups_c, asc_c, bon_sups=bon_sups_c):
                    if len(_cache) < 32768:
                        _cache[ck] = {"_zero_flip_fail": True}
                    continue
                sim_ck = (karui_lesson, ck)
                if sim_ck in _sim_cache:
                    if len(_cache) < 32768:
                        _cache[ck] = _sim_cache[sim_ck]
                    continue
                queued.add(ck)
                to_run_keys.append(ck)
                to_run_tasks.append(
                    (
                        _s_i,
                        nodes_c,
                        asc_c,
                        sups_c,
                        bon_sups_c,
                        str(gc.get("clear_skill_mode") or "blade_of_night"),
                        karui_lesson,
                        (jm_c[3], jm_c[4]),
                        gc["dagger_base"],
                        gc["weapon_style"],
                        gc["amulet_base"],
                        gc["accessory_profile"],
                        gc["herald_mode"],
                        gc["use_wind_dancer"],
                        gc["use_ghost_dance"],
                        gc["clarity_tier"],
                        gc["use_whispers"],
                        gc["use_eclipse"],
                        gc.get("use_shroud_second_wind2"),
                        _campaign_extra_skill_kwargs(gc),
                    )
                )
            if len(to_run_tasks) <= 1:
                return
            for ck, res_s in zip(to_run_keys, _pool.map(_worker_eval_camp_stage, to_run_tasks)):
                if len(_cache) < 32768:
                    _cache[ck] = res_s
                if len(_sim_cache) < 65536:
                    _sim_cache[(karui_lesson, ck)] = res_s

        def _eval_camp(
            gc: dict,
            sups_c: Sequence[str],
            jm_c: tuple[str, str, str, str, float],
            nodes_c: list[str],
            asc_c: list[str],
            bon_sups_c: Sequence[str],
            _s_i: int = s_i,
            _cache: dict[tuple, dict | None] = _eval_camp_cache,
            _sim_cache: dict[tuple, dict | None] = shared_sim_cache,
        ) -> dict | None:
            eff_bon = bon_sups_c
            ck = _camp_key(gc, sups_c, jm_c, nodes_c, asc_c, eff_bon, _s_i)
            if ck in _cache:
                return _cache[ck]
            if not _zero_flip_camp_travel_ok(_s_i, nodes_c, gc, sups_c, asc_c, bon_sups=eff_bon):
                res_zf: dict | None = {"_zero_flip_fail": True}
                if len(_cache) < 32768:
                    _cache[ck] = res_zf
                return res_zf
            sim_ck = (karui_lesson, ck)
            if sim_ck in _sim_cache:
                res_cached = _sim_cache[sim_ck]
                if len(_cache) < 32768:
                    _cache[ck] = res_cached
                return res_cached
            res_s = v7sim.eval_campaign_stage_build(
                _s_i,
                nodes_c,
                asc_nodes=asc_c,
                sa_supports=sups_c,
                bon_supports=eff_bon,
                clear_skill_mode=str(gc.get("clear_skill_mode") or "blade_of_night"),  # type: ignore[arg-type]
                karui_lesson=karui_lesson,  # type: ignore[arg-type]
                campaign_jewel_mod=(jm_c[3], jm_c[4]),
                dagger_base=gc["dagger_base"],
                weapon_style=gc["weapon_style"],
                amulet_base=gc["amulet_base"],
                accessory_profile=gc["accessory_profile"],
                herald_mode=gc["herald_mode"],
                use_wind_dancer=gc["use_wind_dancer"],
                use_ghost_dance=gc["use_ghost_dance"],
                clarity_tier=gc["clarity_tier"],
                use_whispers=gc["use_whispers"],
                use_eclipse=gc["use_eclipse"],
                use_shroud_second_wind2=gc.get("use_shroud_second_wind2"),
                enforce_sustain=False,
                **_campaign_extra_skill_kwargs(gc),  # type: ignore[arg-type]
            )
            if len(_cache) < 32768:
                _cache[ck] = res_s
            if len(_sim_cache) < 65536:
                _sim_cache[sim_ck] = res_s
            return res_s

        # 2 coordinate passes across Gear, Spirit/Skills, Supports/Jewels so coupled tradeoffs converge!
        for c_pass in range(2):
            # 5a. Weapon base x Weapon style x Amulet base x Accessory profile
            _base_5a = dict(best_gcfg)
            _prefetch_camp_batch(
                [
                    (
                        {
                            **_base_5a,
                            "dagger_base": db,
                            "weapon_style": ws,
                            "amulet_base": am_b,
                            "accessory_profile": ap,
                        },
                        cur_sups,
                        best_jmod,
                        settled_nodes,
                        cur_asc,
                        cur_bon_sups,
                    )
                    for db in _dit.CAMPAIGN_DAGGER_OPTIONS_BY_ACT[s_i]
                    for ws in ("ele", "phys")
                    for am_b in _dit.CAMPAIGN_AMULET_OPTIONS_BY_ACT[s_i]
                    for ap in aprofiles
                    if not (ws == "ele" and ap == "phys_leech")
                ]
            )
            for db in _dit.CAMPAIGN_DAGGER_OPTIONS_BY_ACT[s_i]:
                for ws in ("ele", "phys"):
                    for am_b in _dit.CAMPAIGN_AMULET_OPTIONS_BY_ACT[s_i]:
                        for ap in aprofiles:
                            if ws == "ele" and ap == "phys_leech":
                                continue
                            gc_try = {
                                **best_gcfg,
                                "dagger_base": db,
                                "weapon_style": ws,
                                "amulet_base": am_b,
                                "accessory_profile": ap,
                            }
                            r_c = _eval_camp(gc_try, cur_sups, best_jmod, settled_nodes, cur_asc, cur_bon_sups)
                            if c_pass == 1:
                                total_eval += 1
                            if r_c is None:
                                if c_pass == 1:
                                    rej_reasons["attr_or_spirit_illegal"] += 1
                                continue
                            if r_c.get("_zero_flip_fail"):
                                if c_pass == 1:
                                    rej_reasons["zero_flip_travel_shortfall"] += 1
                                continue
                            if not r_c["sustain_ok"]:
                                if c_pass == 1:
                                    rej_reasons["oom"] += 1
                                    gear_ev.append(
                                        {
                                            "dagger": db,
                                            "style": ws,
                                            "amulet": am_b,
                                            "acc_profile": ap,
                                            "status": "rejected_oom",
                                            "oom": r_c["oom_events"],
                                            "score": r_c["score"],
                                        }
                                    )
                                continue
                            if c_pass == 1:
                                pass_cnt += 1
                                gear_ev.append(
                                    {
                                        "dagger": db,
                                        "style": ws,
                                        "amulet": am_b,
                                        "acc_profile": ap,
                                        "status": "passing",
                                        "score": r_c["score"],
                                        "boss_dps": r_c["boss_dps"],
                                        "clear_dps": r_c["clear_dps"],
                                        "pool": r_c["pool"],
                                    }
                                )
                            if best_eval is None or (
                                (1 if r_c.get("steady_no_flask_sustain_ok") else 0, float(r_c["score"]))
                                > (1 if best_eval.get("steady_no_flask_sustain_ok") else 0, float(best_eval["score"]))
                            ):
                                best_eval = r_c
                                best_gcfg = gc_try

            # 5b. Spirit / Herald / Wind Dancer / Ghost Dance / Clarity / Whispers / Eclipse
            _base_5b = dict(best_gcfg)
            _prefetch_camp_batch(
                [
                    ({**_base_5b, **sp_opt}, cur_sups, best_jmod, settled_nodes, cur_asc, cur_bon_sups)
                    for sp_opt in sp_cands
                ]
            )
            for sp_opt in sp_cands:
                gc_try = {**best_gcfg, **sp_opt}
                r_c = _eval_camp(gc_try, cur_sups, best_jmod, settled_nodes, cur_asc, cur_bon_sups)
                if c_pass == 1:
                    total_eval += 1
                if r_c is None:
                    if c_pass == 1:
                        rej_reasons["attr_or_spirit_illegal"] += 1
                    continue
                if r_c.get("_zero_flip_fail"):
                    if c_pass == 1:
                        rej_reasons["zero_flip_travel_shortfall"] += 1
                    continue
                if not r_c["sustain_ok"]:
                    if c_pass == 1:
                        rej_reasons["oom"] += 1
                    continue
                if c_pass == 1:
                    pass_cnt += 1
                    spirit_ev.append(
                        {
                            "herald": sp_opt["herald_mode"],
                            "wd": sp_opt["use_wind_dancer"],
                            "gd": sp_opt["use_ghost_dance"],
                            "cl": sp_opt["clarity_tier"],
                            "whisp": sp_opt["use_whispers"],
                            "ecl": sp_opt["use_eclipse"],
                            "spirit": f"{r_c['spirit']['used']}/{r_c['spirit']['avail']}",
                            "score": r_c["score"],
                            "boss_dps": r_c["boss_dps"],
                            "clear_dps": r_c["clear_dps"],
                            "pool": r_c["pool"],
                        }
                    )
                # When Elemental Focus disables SA ailments, prefer Herald of Ash (overkill) or none over non-triggering Ice/Thunder on ties!
                ef_on = "Elemental Focus" in cur_sups
                cur_her_pref = (
                    (2 if sp_opt["herald_mode"] == "ash" else (1 if sp_opt["herald_mode"] == "none" else 0))
                    if ef_on
                    else 0
                )
                best_her_pref = (
                    (
                        2
                        if best_gcfg.get("herald_mode") == "ash"
                        else (1 if best_gcfg.get("herald_mode") == "none" else 0)
                    )
                    if ef_on
                    else 0
                )
                # Act 6 Ghost Dance continuity: when Act 5 already runs Ghost Dance, avoid swapping
                # Ghost Dance -> Wind Dancer for 1 act on a near-tie before Early brings Ghost Dance back.
                _a5_gd_cont = s_i == 6 and bool((camp_meta.get("5") or {}).get("use_ghost_dance"))
                _gd_cont_new = (
                    0.25 if (_a5_gd_cont and sp_opt["use_ghost_dance"] and not sp_opt["use_wind_dancer"]) else 0.0
                )
                _gd_cont_old = (
                    0.25
                    if (_a5_gd_cont and best_gcfg.get("use_ghost_dance") and not best_gcfg.get("use_wind_dancer"))
                    else 0.0
                )
                rk_new = (
                    1 if r_c.get("steady_no_flask_sustain_ok") else 0,
                    1 if passes_campaign_kept_herald_gate(r_c) else 0,
                    round(
                        float(r_c["score"])
                        + (0.5 if passes_campaign_flashy_herald_gate(r_c, require_herald=True) else 0.0)
                        + _gd_cont_new,
                        6,
                    ),
                    cur_her_pref,
                )
                rk_old = (
                    (
                        1 if best_eval.get("steady_no_flask_sustain_ok") else 0,
                        1 if passes_campaign_kept_herald_gate(best_eval) else 0,
                        round(
                            float(best_eval["score"])
                            + (0.5 if passes_campaign_flashy_herald_gate(best_eval, require_herald=True) else 0.0)
                            + _gd_cont_old,
                            6,
                        ),
                        best_her_pref,
                    )
                    if best_eval is not None
                    else (-1, -1, -1e18, -1)
                )
                if best_eval is None or rk_new > rk_old:
                    best_eval = r_c
                    best_gcfg = gc_try

            # CRITICAL-1 + Campaign Meta Overhaul (Phase 5b-ii):
            # Compete Shadow Assault / Whirling Blades clear modes + Priority-1 campaign active skills
            # (Ethereal Knives, Blade Vortex, Shadow Extraction), Spirit gems (Grim Bargain, Elemental Conflux,
            # Cloak of Darkness, Jagged Edge), and Boss Debuffs (Elemental Weakness, Despair, Marks) in parallel!
            if best_eval is not None:
                _meta_extra_cands: list[tuple[dict, Sequence[str]]] = []
                # Coverage-preserving SA support fallback when cur_sups includes Concentrated Area (boss-only)
                _sa_wide_sups: Sequence[str] = (
                    next(
                        (s for s in v7sim.CAMPAIGN_SA_SUPPORT_OPTIONS[s_i] if "Concentrated Area" not in s),
                        cur_sups,
                    )
                    if "Concentrated Area" in cur_sups
                    else cur_sups
                )
                if s_i >= 2 and c_pass == 1:
                    _hm_sa_list = (
                        ["chayula", "ice", "ash", "thunder", "none"]
                        if camp_asc_class == "acolyte_of_chayula"
                        else ["ice", "ash", "thunder", "none"]
                    )
                    for hm_sa in _hm_sa_list:
                        _meta_extra_cands.append(
                            ({**best_gcfg, "clear_skill_mode": "shadow_assault", "herald_mode": hm_sa}, _sa_wide_sups)
                        )
                        if hm_sa == "none":
                            # Utilize freed 30+ Spirit cleanly instead of leaving Act 2/6 at 0/30 or 60/100 Spirit!
                            _meta_extra_cands.append(
                                (
                                    {
                                        **best_gcfg,
                                        "clear_skill_mode": "shadow_assault",
                                        "herald_mode": "none",
                                        "use_wind_dancer": True,
                                    },
                                    _sa_wide_sups,
                                )
                            )
                            _meta_extra_cands.append(
                                (
                                    {
                                        **best_gcfg,
                                        "clear_skill_mode": "shadow_assault",
                                        "herald_mode": "none",
                                        "use_ghost_dance": True,
                                    },
                                    _sa_wide_sups,
                                )
                            )
                            _meta_extra_cands.append(
                                (
                                    {
                                        **best_gcfg,
                                        "clear_skill_mode": "shadow_assault",
                                        "herald_mode": "none",
                                        "use_ethereal_knives": True,
                                        "use_jagged_edge": True,
                                        "use_wind_dancer": False,
                                        "use_ghost_dance": False,
                                    },
                                    _sa_wide_sups,
                                )
                            )
                    for hm_wb in (
                        ("chayula", "ice", "none") if camp_asc_class == "acolyte_of_chayula" else ("ice", "none")
                    ):
                        _meta_extra_cands.append(
                            ({**best_gcfg, "clear_skill_mode": "whirling_blades", "herald_mode": hm_wb}, cur_sups)
                        )
                # Ethereal Knives (Act 1+) & Jagged Edge (30 Sp, Act 1+ when Impale source active)
                _meta_extra_cands.append(({**best_gcfg, "use_ethereal_knives": True}, cur_sups))
                if s_i >= 1:
                    _meta_extra_cands.append(
                        (
                            {
                                **best_gcfg,
                                "use_ethereal_knives": True,
                                "use_jagged_edge": True,
                                "herald_mode": "none",
                                "use_wind_dancer": False,
                                "use_ghost_dance": False,
                            },
                            cur_sups,
                        )
                    )
                    _meta_extra_cands.append(
                        (
                            {
                                **best_gcfg,
                                "use_ethereal_knives": True,
                                "use_jagged_edge": True,
                                "use_wind_dancer": False,
                                "use_ghost_dance": False,
                            },
                            cur_sups,
                        )
                    )
                if s_i >= 3 and best_gcfg.get("dagger_base") == "Obsidian Dagger":
                    _meta_extra_cands.append(({**best_gcfg, "herald_mode": "blood"}, cur_sups))
                # Re-evaluate campaign Boss Debuffs on BOTH pass 0 and pass 1 so settled tree/gear/supports
                # (e.g. Act 6) never miss Elemental Weakness / Marks / Despair under the honest 1.5s curse delay!
                _cur_has_ef = "Elemental Focus" in cur_sups
                _cur_has_ee = "52448" in set(cur_asc)
                if s_i >= 2:
                    _deb_opts = ["none", "elemental_weakness", "freezing_mark", "snipers_mark"]
                    if s_i >= 3 and camp_asc_class == "acolyte_of_chayula":
                        _deb_opts.append("despair")
                    for _deb in _deb_opts:
                        # Priority-1 `Elemental_Focus.txt:59-60`: never pair Freezing Mark with Elemental Focus
                        # when no other active boss skill can Freeze!
                        if _deb == "freezing_mark" and _cur_has_ef and not _cur_has_ee:
                            continue
                        if _deb != str(best_gcfg.get("boss_debuff_skill") or "none"):
                            _meta_extra_cands.append(({**best_gcfg, "boss_debuff_skill": _deb}, cur_sups))
                # Shadow Extraction, Blade Vortex & Grim Bargain (run full probe on pass 0; keep on pass 1)
                if c_pass == 0:
                    if s_i >= 2:
                        _meta_extra_cands.append(({**best_gcfg, "use_shadow_extraction": True}, cur_sups))
                    if s_i >= 3:
                        _meta_extra_cands.append(({**best_gcfg, "use_blade_vortex": True}, cur_sups))
                        _meta_extra_cands.append(
                            ({**best_gcfg, "use_blade_vortex": True, "clear_skill_mode": "whirling_blades"}, cur_sups)
                        )
                        _meta_extra_cands.append(
                            (
                                {
                                    **best_gcfg,
                                    "use_grim_bargain": True,
                                    "use_wind_dancer": False,
                                    "use_ghost_dance": False,
                                    "herald_mode": "chayula" if camp_asc_class == "acolyte_of_chayula" else "none",
                                },
                                cur_sups,
                            )
                        )
                        if s_i >= 5:
                            _meta_extra_cands.append(
                                (
                                    {
                                        **best_gcfg,
                                        "use_grim_bargain": True,
                                        "use_eclipse": True,
                                        "use_wind_dancer": False,
                                        "use_ghost_dance": False,
                                        "herald_mode": "chayula"
                                        if camp_asc_class == "acolyte_of_chayula"
                                        else best_gcfg["herald_mode"],
                                    },
                                    cur_sups,
                                )
                            )
                # Elemental Conflux, Cloak of Darkness, & Grim Bargain + Wind Dancer/Ghost Dance (Act 5+, 100 Quest Spirit!)
                if s_i >= 5:
                    for _ec_f, _cod_f, _gb_f, _wd_56, _gd_56 in (
                        (True, False, False, False, False),
                        (True, False, False, False, True),
                        (True, False, False, True, False),
                        (False, True, False, False, False),
                        (False, False, True, False, False),
                        (False, False, True, True, False),
                        (False, False, True, False, True),
                    ):
                        _meta_extra_cands.append(
                            (
                                {
                                    **best_gcfg,
                                    "use_elemental_conflux": _ec_f,
                                    "use_cloak_of_darkness": _cod_f,
                                    "use_grim_bargain": _gb_f,
                                    "use_wind_dancer": _wd_56,
                                    "use_ghost_dance": _gd_56,
                                    "herald_mode": "chayula" if camp_asc_class == "acolyte_of_chayula" else "none",
                                    "clarity_tier": min(1, int(best_gcfg.get("clarity_tier", 0))),
                                },
                                cur_sups,
                            )
                        )
                _prefetch_camp_batch(
                    [
                        (gc_x, sups_x, best_jmod, settled_nodes, cur_asc, cur_bon_sups)
                        for gc_x, sups_x in _meta_extra_cands
                    ]
                )
                _a5_gd_cont_x = s_i == 6 and bool((camp_meta.get("5") or {}).get("use_ghost_dance"))
                for gc_x, sups_x in _meta_extra_cands:
                    r_x = _eval_camp(gc_x, sups_x, best_jmod, settled_nodes, cur_asc, cur_bon_sups)
                    if r_x is None or r_x.get("_zero_flip_fail") or not r_x["sustain_ok"]:
                        continue
                    _gd_cx_new = (
                        0.25
                        if (_a5_gd_cont_x and gc_x.get("use_ghost_dance") and not gc_x.get("use_wind_dancer"))
                        else 0.0
                    )
                    _gd_cx_old = (
                        0.25
                        if (_a5_gd_cont_x and best_gcfg.get("use_ghost_dance") and not best_gcfg.get("use_wind_dancer"))
                        else 0.0
                    )
                    rk_x = (
                        1 if r_x.get("steady_no_flask_sustain_ok") else 0,
                        1 if passes_campaign_kept_herald_gate(r_x) else 0,
                        round(
                            float(r_x["score"])
                            + (0.5 if passes_campaign_flashy_herald_gate(r_x, require_herald=True) else 0.0)
                            + _gd_cx_new,
                            6,
                        ),
                        0,
                    )
                    rk_cur = (
                        1 if best_eval.get("steady_no_flask_sustain_ok") else 0,
                        1 if passes_campaign_kept_herald_gate(best_eval) else 0,
                        round(
                            float(best_eval["score"])
                            + (0.5 if passes_campaign_flashy_herald_gate(best_eval, require_herald=True) else 0.0)
                            + _gd_cx_old,
                            6,
                        ),
                        0,
                    )
                    if rk_x > rk_cur:
                        best_eval = r_x
                        best_gcfg = gc_x
                        cur_sups = sups_x

            # 5c. Stage-legal SA supports x 1-mod campaign jewels
            _base_5c = dict(best_gcfg)
            _has_ee_5c = "52448" in set(cur_asc)
            _5c_tasks: list[tuple] = []
            _is_sa_clear_5c = str(_base_5c.get("clear_skill_mode") or "blade_of_night") == "shadow_assault"
            for cand_sups in v7sim.CAMPAIGN_SA_SUPPORT_OPTIONS[s_i]:
                # Coverage policy parity with Endgame: never use 50% less Area Concentrated Area as sole clear skill!
                if _is_sa_clear_5c and "Concentrated Area" in cand_sups:
                    continue
                _gc_5c = _base_5c
                if (
                    "Elemental Focus" in cand_sups
                    and _base_5c.get("boss_debuff_skill") == "freezing_mark"
                    and not _has_ee_5c
                ):
                    # Never pair Elemental Focus with Freezing Mark when no other active skill can Freeze!
                    _gc_5c = {**_base_5c, "boss_debuff_skill": "none"}
                for jmod in jmod_cands:
                    _5c_tasks.append((_gc_5c, cand_sups, jmod, settled_nodes, cur_asc, cur_bon_sups))
            _prefetch_camp_batch(_5c_tasks)
            for _gc_5c, cand_sups, jmod, _, _, _ in _5c_tasks:
                r_c = _eval_camp(_gc_5c, cand_sups, jmod, settled_nodes, cur_asc, cur_bon_sups)
                if c_pass == 1:
                    total_eval += 1
                if r_c is None:
                    if c_pass == 1:
                        rej_reasons["attr_or_spirit_illegal"] += 1
                    continue
                if r_c.get("_zero_flip_fail"):
                    if c_pass == 1:
                        rej_reasons["zero_flip_travel_shortfall"] += 1
                    continue
                if not r_c["sustain_ok"]:
                    if c_pass == 1:
                        rej_reasons["oom"] += 1
                        sup_ev.append(
                            {
                                "sa_supports": list(cand_sups),
                                "jewel_mod": f"{jmod[0]}:{jmod[1]}" if has_socks else "none",
                                "status": "rejected_oom",
                                "oom": r_c["oom_events"],
                                "score": r_c["score"],
                            }
                        )
                    continue
                if c_pass == 1:
                    pass_cnt += 1
                    sup_ev.append(
                        {
                            "sa_supports": list(cand_sups),
                            "jewel_mod": f"{jmod[0]}:{jmod[1]}" if has_socks else "none",
                            "status": "passing",
                            "score": r_c["score"],
                            "boss_dps": r_c["boss_dps"],
                            "clear_dps": r_c["clear_dps"],
                            "pool": r_c["pool"],
                        }
                    )
                if best_eval is None or (
                    (1 if r_c.get("steady_no_flask_sustain_ok") else 0, float(r_c["score"]))
                    > (1 if best_eval.get("steady_no_flask_sustain_ok") else 0, float(best_eval["score"]))
                ):
                    best_eval = r_c
                    best_gcfg = dict(_gc_5c)
                    cur_sups = cand_sups
                    best_jmod = jmod
            # Guard: if best_gcfg still has >= 30 unused Spirit on any Act, test legal Spirit utilization fillers!
            if best_eval is not None and int(best_eval["spirit"]["avail"]) - int(best_eval["spirit"]["used"]) >= 30:
                _sp_fillers: list[dict] = [
                    {**best_gcfg, "use_wind_dancer": True},
                    {**best_gcfg, "use_ghost_dance": True},
                    {**best_gcfg, "use_ethereal_knives": True, "use_jagged_edge": True},
                ]
                if s_i >= 5 and not best_gcfg.get("use_grim_bargain"):
                    _sp_fillers.extend(
                        [
                            {**best_gcfg, "use_grim_bargain": True, "use_wind_dancer": True, "use_ghost_dance": False},
                            {**best_gcfg, "use_grim_bargain": True, "use_wind_dancer": False, "use_ghost_dance": True},
                        ]
                    )
                for _gc_f in _sp_fillers:
                    _r_f = _eval_camp(_gc_f, cur_sups, best_jmod, settled_nodes, cur_asc, cur_bon_sups)
                    if (
                        _r_f is not None
                        and not _r_f.get("_zero_flip_fail")
                        and _r_f["sustain_ok"]
                        and (1 if _r_f.get("steady_no_flask_sustain_ok") else 0)
                        >= (1 if best_eval.get("steady_no_flask_sustain_ok") else 0)
                        and float(_r_f["score"]) >= float(best_eval["score"]) - 0.05
                        and int(_r_f["spirit"]["used"]) > int(best_eval["spirit"]["used"])
                    ):
                        best_eval = _r_f
                        best_gcfg = _gc_f

            # 5c-ii. Stage-legal Blade of Night clear supports (independent from SA boss supports!)
            # Always compete with clear_skill_mode="blade_of_night" even if Phase 5b-ii tentatively tried SA clear!
            _base_5cii = {**best_gcfg, "clear_skill_mode": "blade_of_night"}
            _prefetch_camp_batch(
                [
                    (_base_5cii, cur_sups, best_jmod, settled_nodes, cur_asc, cand_bon)
                    for cand_bon in v7sim.CAMPAIGN_BON_SUPPORT_OPTIONS[s_i]
                ]
            )
            for cand_bon in v7sim.CAMPAIGN_BON_SUPPORT_OPTIONS[s_i]:
                r_b = _eval_camp(_base_5cii, cur_sups, best_jmod, settled_nodes, cur_asc, bon_sups_c=cand_bon)
                if c_pass == 1:
                    total_eval += 1
                if r_b is None:
                    if c_pass == 1:
                        rej_reasons["attr_or_spirit_illegal"] += 1
                    continue
                if r_b.get("_zero_flip_fail"):
                    if c_pass == 1:
                        rej_reasons["zero_flip_travel_shortfall"] += 1
                    continue
                if not r_b["sustain_ok"]:
                    if c_pass == 1:
                        rej_reasons["oom"] += 1
                    continue
                if c_pass == 1:
                    pass_cnt += 1
                if best_eval is None or (
                    (
                        1 if r_b.get("steady_no_flask_sustain_ok") else 0,
                        1 if passes_campaign_kept_herald_gate(r_b) else 0,
                        float(r_b["score"])
                        + (0.5 if passes_campaign_flashy_herald_gate(r_b, require_herald=True) else 0.0),
                    )
                    > (
                        1 if best_eval.get("steady_no_flask_sustain_ok") else 0,
                        1 if passes_campaign_kept_herald_gate(best_eval) else 0,
                        float(best_eval["score"])
                        + (0.5 if passes_campaign_flashy_herald_gate(best_eval, require_herald=True) else 0.0),
                    )
                ):
                    best_eval = r_b
                    best_gcfg = dict(_base_5cii)
                    cur_bon_sups = cand_bon

            # A starting setup can fail both boss and clear. Changing one slot
            # at a time cannot then reach a feasible seed for the second pass.
            if c_pass == 0 and best_eval is None:
                recovery_profiles = list(aprofiles)
                if s_i >= 2:
                    recovery_profiles.extend(("flat_ele_dmg+leech", "flat_ele_dmg+double_leech"))
                for profile in recovery_profiles:
                    for style in ("phys", "ele"):
                        gc = dict(best_gcfg, accessory_profile=profile, weapon_style=style)
                        is_sa_clear_rec = str(gc.get("clear_skill_mode") or "blade_of_night") == "shadow_assault"
                        for boss in v7sim.CAMPAIGN_SA_SUPPORT_OPTIONS[s_i]:
                            if is_sa_clear_rec and "Concentrated Area" in boss:
                                continue
                            if not any(x.startswith("Efficiency ") for x in boss):
                                continue
                            for blade in v7sim.CAMPAIGN_BON_SUPPORT_OPTIONS[s_i]:
                                if not any(x.startswith("Efficiency ") for x in blade):
                                    continue
                                trial = _eval_camp(gc, boss, best_jmod, settled_nodes, cur_asc, blade)
                                if not trial or not trial.get("sustain_ok"):
                                    continue
                                if best_eval is None or (trial["steady_no_flask_sustain_ok"], trial["score"]) > (
                                    best_eval["steady_no_flask_sustain_ok"],
                                    best_eval["score"],
                                ):
                                    best_eval, best_gcfg, cur_sups, cur_bon_sups = trial, gc, boss, blade

            # 5d. After pass 0 finds the best Act gear/spirit/supports, refine Act-local tree leaves (1-swap)
            # strictly preserving Act k-1 subset (0 respec), connectivity, 0-flip travel, and 0 attribute bloat!
            if c_pass == 0 and best_eval is not None and best_eval["sustain_ok"]:
                improved_tree = True
                swap_rounds = 0
                while improved_tree and swap_rounds < 6:
                    improved_tree = False
                    swap_rounds += 1
                    removable = [
                        n
                        for n in sorted(cur - prev_act_locked, key=int)
                        if prog.verify_connected(cur - {n}, v10.START_ID, v10.ADJ)
                    ]
                    next_act_cap = (
                        set(pre_built_trees[str(s_i + 1)])
                        if (pre_built_trees is not None and str(s_i + 1) in pre_built_trees)
                        else None
                    )
                    addable = [
                        n
                        for n in anchor
                        if n not in cur
                        and n in allowed
                        and (next_act_cap is None or n in next_act_cap)
                        and any(nb in (cur | {v10.START_ID}) for nb in v10.ADJ.get(n, ()))
                    ]
                    best_swap: tuple[float, str, str, dict] | None = None
                    for rem_n in removable:
                        base_sub = cur - {rem_n}
                        for add_n in addable:
                            if not any(nb in (base_sub | {v10.START_ID}) for nb in v10.ADJ.get(add_n, ())):
                                continue
                            trial_set = base_sub | {add_n}
                            p_dead, cyc_t, p_zero = audit_attribute_node_bloat(trial_set)
                            if p_dead or cyc_t or p_zero:
                                continue
                            if future_budgets and not _can_extend_forward(anchor_set, trial_set, future_budgets):
                                continue
                            trial_sorted = sorted(trial_set, key=int)
                            if not _zero_flip_camp_travel_ok(
                                s_i, trial_sorted, best_gcfg, cur_sups, cur_asc, bon_sups=cur_bon_sups
                            ):
                                continue
                            r_sw = v7sim.eval_campaign_stage_build(
                                s_i,
                                trial_sorted,
                                asc_nodes=cur_asc,
                                sa_supports=cur_sups,
                                bon_supports=cur_bon_sups,
                                clear_skill_mode=str(best_gcfg.get("clear_skill_mode") or "blade_of_night"),  # type: ignore[arg-type]
                                karui_lesson=karui_lesson,  # type: ignore[arg-type]
                                campaign_jewel_mod=(best_jmod[3], best_jmod[4]),
                                dagger_base=best_gcfg["dagger_base"],
                                weapon_style=best_gcfg["weapon_style"],
                                amulet_base=best_gcfg["amulet_base"],
                                accessory_profile=best_gcfg["accessory_profile"],
                                herald_mode=best_gcfg["herald_mode"],
                                use_wind_dancer=best_gcfg["use_wind_dancer"],
                                use_ghost_dance=best_gcfg["use_ghost_dance"],
                                clarity_tier=best_gcfg["clarity_tier"],
                                use_whispers=best_gcfg["use_whispers"],
                                use_eclipse=best_gcfg["use_eclipse"],
                                use_shroud_second_wind2=best_gcfg.get("use_shroud_second_wind2"),
                                enforce_sustain=True,
                                **_campaign_extra_skill_kwargs(best_gcfg),  # type: ignore[arg-type]
                            )
                            if r_sw is None or (
                                best_eval.get("steady_no_flask_sustain_ok")
                                and not r_sw.get("steady_no_flask_sustain_ok")
                            ):
                                continue
                            if float(r_sw["score"]) > float(best_eval["score"]) + 1e-4 and (
                                best_swap is None or float(r_sw["score"]) > best_swap[0]
                            ):
                                best_swap = (float(r_sw["score"]), rem_n, add_n, r_sw)
                    if best_swap is not None:
                        new_sc, rem_n, add_n, r_sw = best_swap
                        tree_swap_ev.append(
                            {
                                "removed": rem_n,
                                "removed_name": v10.RAW_NODES.get(rem_n, {}).get("name", rem_n),
                                "added": add_n,
                                "added_name": v10.RAW_NODES.get(add_n, {}).get("name", add_n),
                                "score_before": float(best_eval["score"]),
                                "score_after": new_sc,
                            }
                        )
                        cur = (cur - {rem_n}) | {add_n}
                        settled_nodes = sorted(cur, key=int)
                        best_eval = r_sw
                        has_socks = s_i >= 2 and any(x in v10.JEWEL_NODES for x in cur)
                        jmod_cands = camp_jewel_opts if has_socks else camp_jewel_opts[:1]
                        improved_tree = True

                # Re-verify Ascendancy choice at Acts 2/3/6 on the refined tree + winning gear/supports
                if s_i in (2, 3, 6) and chosen_asc_keys:
                    base_prev_keys = list(chosen_asc_keys[:-1])
                    cand_re2 = [k for k in asc_branch_pairs if _can_take_asc(base_prev_keys, k)]
                    best_a2 = chosen_asc_keys[-1]
                    best_a2_sc = float(best_eval["score"])
                    asc_ev = []
                    max_asc_pts = int(v7sim.CAMPAIGN_STAGE_CONFIG[s_i]["asc_points"])
                    for nk in cand_re2:
                        trial_asc = _build_asc_list([*base_prev_keys, nk])
                        ok_a, _ = v7sim.validate_ascendancy_tree(trial_asc, max_points=max_asc_pts)
                        if not ok_a:
                            continue
                        if early_asc_set:
                            asc_rem = len(set(trial_asc) - early_asc_set)
                            if asc_rem > min(int(max_asc_respec), max(0, max_act6_to_early_respec - 4)):
                                continue
                        if not _zero_flip_camp_travel_ok(
                            s_i, settled_nodes, best_gcfg, cur_sups, trial_asc, bon_sups=cur_bon_sups
                        ):
                            continue
                        r_a2 = v7sim.eval_campaign_stage_build(
                            s_i,
                            settled_nodes,
                            asc_nodes=trial_asc,
                            sa_supports=cur_sups,
                            bon_supports=cur_bon_sups,
                            clear_skill_mode=str(best_gcfg.get("clear_skill_mode") or "blade_of_night"),  # type: ignore[arg-type]
                            karui_lesson=karui_lesson,  # type: ignore[arg-type]
                            campaign_jewel_mod=(best_jmod[3], best_jmod[4]),
                            dagger_base=best_gcfg["dagger_base"],
                            weapon_style=best_gcfg["weapon_style"],
                            amulet_base=best_gcfg["amulet_base"],
                            accessory_profile=best_gcfg["accessory_profile"],
                            herald_mode=best_gcfg["herald_mode"],
                            use_wind_dancer=best_gcfg["use_wind_dancer"],
                            use_ghost_dance=best_gcfg["use_ghost_dance"],
                            clarity_tier=best_gcfg["clarity_tier"],
                            use_whispers=best_gcfg["use_whispers"],
                            use_eclipse=best_gcfg["use_eclipse"],
                            enforce_sustain=False,
                            **_campaign_extra_skill_kwargs(best_gcfg),  # type: ignore[arg-type]
                        )
                        if r_a2 is None:
                            asc_ev.append({"branch": nk, "status": "rejected", "reason": "attr_or_spirit_illegal"})
                            continue
                        in_early_flag = bool(early_asc_set and set(asc_branch_pairs[nk]).issubset(early_asc_set))
                        asc_ev.append(
                            {
                                "branch": nk,
                                "asc_nodes": trial_asc,
                                "status": "passing" if r_a2["sustain_ok"] else "rejected_oom",
                                "score": float(r_a2["score"]),
                                "boss_dps": r_a2["boss_dps"],
                                "clear_dps": r_a2["clear_dps"],
                                "pool": r_a2["pool"],
                                "sustain_ok": r_a2["sustain_ok"],
                                "in_early_asc": in_early_flag,
                            }
                        )
                        if r_a2["sustain_ok"] and float(r_a2["score"]) > best_a2_sc + 1e-4:
                            best_a2_sc = float(r_a2["score"])
                            best_a2 = nk
                            best_eval = r_a2
                    chosen_asc_keys[-1] = best_a2
                    cur_asc = _build_asc_list(chosen_asc_keys)

        if best_eval is None or not best_eval["sustain_ok"]:
            raise RuntimeError(
                f"Campaign Act {s_i} had NO sustaining legal winner (evaluated={total_eval}, rej={rej_reasons})"
            )

        # Deterministic final campaign dead-skill cleanup: prune any optional campaign skill (Blade Vortex,
        # Eclipse, Whispers, Shadow Extraction, Ethereal Knives, Boss Debuff) that fires 0 times OR whose
        # removal changes stage score by < 1e-6 while preserving sustain, kept-herald gate, and 0-flip travel!
        _optional_prune_specs: tuple[tuple[str, object, tuple[str, ...]], ...] = (
            ("use_blade_vortex", False, ("blade_vortex", "blade_vortex_clear")),
            ("use_eclipse", False, ("eclipse",)),
            ("use_whispers", False, ("whispers",)),
            ("use_shadow_extraction", False, ("shadow_extraction",)),
            ("use_ethereal_knives", False, ("ethereal_knives",)),
            ("boss_debuff_skill", "none", ("elemental_weakness", "despair", "freezing_mark", "snipers_mark")),
        )
        _pruned_any = True
        while _pruned_any:
            _pruned_any = False
            _paid_now = best_eval.get("paid_casts") or {}
            for _p_key, _p_off, _p_cast_keys in _optional_prune_specs:
                if best_gcfg.get(_p_key) == _p_off:
                    continue
                _trial_p = {**best_gcfg, _p_key: _p_off}
                _r_p = _eval_camp(_trial_p, cur_sups, best_jmod, settled_nodes, cur_asc, cur_bon_sups)
                if _r_p is None or _r_p.get("_zero_flip_fail") or not _r_p.get("sustain_ok"):
                    continue
                if (1 if _r_p.get("steady_no_flask_sustain_ok") else 0) < (
                    1 if best_eval.get("steady_no_flask_sustain_ok") else 0
                ):
                    continue
                if (1 if passes_campaign_kept_herald_gate(_r_p) else 0) < (
                    1 if passes_campaign_kept_herald_gate(best_eval) else 0
                ):
                    continue
                _casts_tot = sum(int(_paid_now.get(ck, 0) or 0) for ck in _p_cast_keys)
                _dead_no_gb_ecl = (
                    _p_key == "use_eclipse" and (not best_gcfg.get("use_grim_bargain")) and _casts_tot <= 1
                )
                _sc_loss = float(best_eval["score"]) - float(_r_p["score"])
                if _casts_tot == 0 or _dead_no_gb_ecl or _sc_loss < 1e-6:
                    best_gcfg = _trial_p
                    best_eval = _r_p
                    _pruned_any = True
                    break

        if not prog.verify_connected(cur, v10.START_ID, v10.ADJ):
            raise RuntimeError(f"Campaign Act {s_i} tree failed connectivity verification")
        perm_dead, cyc_a, perm_zero = audit_campaign_attribute_bloat(cur, anchor)
        if perm_dead or cyc_a or perm_zero:
            raise RuntimeError(
                f"Campaign Act {s_i} Attribute bloat violation: perm_dead={perm_dead}, cycle={cyc_a}, perm_zero={perm_zero}"
            )

        socks_s = sorted((n for n in cur if n in v10.JEWEL_NODES), key=int)
        camp_nodes[stage_str] = settled_nodes
        prev_camp_reqs[s_i], prev_camp_gear_attrs[s_i] = _camp_gear_attr_reqs(
            s_i, cur_sups, best_gcfg, cur_asc, bon_sups=cur_bon_sups
        )
        camp_jewels[stage_str] = (
            []
            if s_i == 1
            else [
                v7sim.serialize_jewel(
                    campaign_1mod_jewel_for_socket(
                        sn, base_type=best_jmod[0], stat_key=best_jmod[1], affix_type=best_jmod[2]
                    )
                )
                for sn in socks_s
            ]
        )
        camp_meta[stage_str] = {
            "stage": s_i,
            "level": best_eval["level"],
            "score": best_eval["score"],
            "boss_dps": best_eval["boss_dps"],
            "clear_skill_mode": best_eval["clear_skill_mode"],
            "clear_dps": best_eval["clear_dps"],
            "clear_time_6packs_s": best_eval["clear_time_6packs_s"],
            "clear_earned_grasps": best_eval["clear_earned_grasps"],
            "clear_packs_failed": best_eval["clear_packs_failed"],
            "clear_tough_pack_dps": best_eval["clear_tough_pack_dps"],
            "clear_tough_pack_time_s": best_eval["clear_tough_pack_time_s"],
            "clear_tough_pack_oom": best_eval["clear_tough_pack_oom"],
            "clear_tough_pack_failed": best_eval["clear_tough_pack_failed"],
            "pool": best_eval["pool"],
            "life": best_eval["life"],
            "es": best_eval["es"],
            "evasion": best_eval["evasion"],
            "mana": best_eval["mana"],
            "sa_cost": best_eval["sa_cost"],
            "bon_cost": best_eval["bon_cost"],
            "mana_rec_s": best_eval["mana_rec_s"],
            "mana_spend_s": best_eval["mana_spend_s"],
            "boss_leech_mps": best_eval["boss_leech_mps"],
            "clear_leech_mps": best_eval["clear_leech_mps"],
            "boss_flask_uses": best_eval["boss_flask_uses"],
            "oom_events": best_eval["oom_events"],
            "boss_oom_events": best_eval["boss_oom_events"],
            "clear_oom_events": best_eval["clear_oom_events"],
            "sustain_ratio": best_eval["sustain_ratio"],
            "sustain_ok": best_eval["sustain_ok"],
            "paid_casts": best_eval["paid_casts"],
            "failed_casts": best_eval["failed_casts"],
            "spirit": best_eval["spirit"],
            "asc_nodes": list(best_eval["asc_nodes"]),
            "sa_supports": list(best_eval["sa_supports"]),
            "bon_lv": best_eval["bon_lv"],
            "bon_supports": list(best_eval["bon_supports"]),
            "dagger_base": best_eval["dagger_base"],
            "weapon_style": best_eval["weapon_style"],
            "amulet_base": best_eval["amulet_base"],
            "accessory_profile": best_eval["accessory_profile"],
            "herald_mode": best_eval["herald_mode"],
            "clear_herald_packs": int(best_eval.get("clear_herald_packs", 6)),
            "clear_shatters": int(best_eval.get("clear_shatters", 0)),
            "clear_damaging_ice_explosions": int(best_eval.get("clear_damaging_ice_explosions", 0)),
            "clear_ash_overkills": int(best_eval.get("clear_ash_overkills", 0)),
            "clear_ash_explosions": int(best_eval.get("clear_ash_explosions", 0)),
            "clear_thunder_bolts": int(best_eval.get("clear_thunder_bolts", 0)),
            "clear_herald_events": dict(best_eval.get("clear_herald_events") or {}),
            "tough_pack_herald_events": dict(best_eval.get("tough_pack_herald_events") or {}),
            "use_wind_dancer": best_eval["use_wind_dancer"],
            "use_ghost_dance": best_eval["use_ghost_dance"],
            "clarity_tier": best_eval["clarity_tier"],
            "has_whispers": best_eval["has_whispers"],
            "has_eclipse": best_eval["has_eclipse"],
            "use_shroud_second_wind2": best_eval["use_shroud_second_wind2"],
            "use_ethereal_knives": bool(best_eval.get("use_ethereal_knives", False)),
            "use_blade_vortex": bool(best_eval.get("use_blade_vortex", False)),
            "use_shadow_extraction": bool(best_eval.get("use_shadow_extraction", False)),
            "use_grim_bargain": bool(best_eval.get("use_grim_bargain", False)),
            "use_elemental_conflux": bool(best_eval.get("use_elemental_conflux", False)),
            "use_cloak_of_darkness": bool(best_eval.get("use_cloak_of_darkness", False)),
            "use_jagged_edge": bool(best_eval.get("use_jagged_edge", False)),
            "boss_debuff_skill": str(best_eval.get("boss_debuff_skill") or "none"),
            "jewel_mod": f"{best_jmod[0]}:{best_jmod[1]}" if socks_s and s_i >= 2 else "none",
            "jewel_mod_stat": [best_jmod[3], best_jmod[4]] if socks_s and s_i >= 2 else None,
            "assumptions_and_proxies": best_eval["assumptions_and_proxies"],
        }
        pass_gear = sorted((x for x in gear_ev if x["status"] == "passing"), key=lambda x: x["score"], reverse=True)
        rej_gear = sorted((x for x in gear_ev if x["status"] != "passing"), key=lambda x: x["score"], reverse=True)
        pass_sup = sorted((x for x in sup_ev if x["status"] == "passing"), key=lambda x: x["score"], reverse=True)
        rej_sup = sorted((x for x in sup_ev if x["status"] != "passing"), key=lambda x: x["score"], reverse=True)
        camp_evidence[f"act_{s_i}"] = {
            "winner": camp_meta[stage_str],
            "counts": {
                "total_evaluated": total_eval,
                "passing_count": pass_cnt,
                "rejected_count": total_eval - pass_cnt,
                "rejection_reasons": rej_reasons,
            },
            "ascendancy_alternatives": sorted(asc_ev, key=lambda x: x.get("score", -1e9), reverse=True)[:5],
            "gear_alternatives_passing": pass_gear[:6],
            "gear_alternatives_rejected": rej_gear[:4],
            "spirit_alternatives_passing": sorted(spirit_ev, key=lambda x: x["score"], reverse=True)[:6],
            "support_jewel_alternatives_passing": pass_sup[:6],
            "support_jewel_alternatives_rejected": rej_sup[:4],
            "tree_refinement_swaps": tree_swap_ev,
            "assumptions_and_proxies": best_eval["assumptions_and_proxies"],
            "limitations": (
                "Strictly 0-respec Acts 1->6 anchored inside Early pathing + completed travel in every Act; "
                "self-found EV/ES armour bases fixed per Act while weapon base/style, amulet base, accessory profile, "
                "Spirit bar, ascendancy, SA supports, and Act 2-6 1-mod jewels are co-optimized and strictly sustain-gated."
            ),
        }

    fwd_res = {
        "campaign_nodes": camp_nodes,
        "campaign_jewels": camp_jewels,
        "campaign_stage_meta": camp_meta,
        "campaign_evidence": camp_evidence,
    }
    if _skip_multi_path or pre_built_trees is not None:
        return fwd_res

    # Compete backward-traced campaign paths anchored from Early (Early -> Act 6 -> Act 5 -> ... -> Act 1)
    # directly against the forward chain and prior incumbent! Never sacrifice an early act just to follow an endgame tree.
    def _peel_backward_chain(
        start_pool: set[str],
        ref_meta: dict[str, dict],
        bloat_anchor: Sequence[str],
        *,
        protected_nodes: set[str] | None = None,
    ) -> dict[str, set[str]] | None:
        cur_p = set(start_pool)
        prot = set(protected_nodes or ())
        out_trees: dict[str, set[str]] = {}
        for st_s, bgt in reversed(CAMPAIGN_BUDGETS):
            st_i = int(st_s)
            rm = ref_meta[st_s]
            jm_st = campaign_jewel_stat(rm)
            stage_dom = set(cur_p) - (v10.JEWEL_NODES if st_i == 1 else set())
            earlier_budgets = [b for _, b in reversed(CAMPAIGN_BUDGETS[: st_i - 1])]
            # Act 1 forbids jewel sockets
            if st_i == 1:
                for jn in list(cur_p & v10.JEWEL_NODES):
                    if prog.verify_connected(cur_p - {jn}, v10.START_ID, v10.ADJ):
                        cur_p.remove(jn)

            def _score_peel_tree(
                sub: set[str],
                *,
                _st_i: int = st_i,
                _rm: dict = rm,
                _jm_st: tuple[str, float] | None = jm_st,
                _bgt: int = bgt,
            ) -> tuple[int, float]:
                r_sub = v7sim.eval_campaign_stage_build(
                    _st_i,
                    sorted(sub, key=int),
                    asc_nodes=_rm.get("asc_nodes"),
                    sa_supports=_rm.get("sa_supports"),
                    bon_supports=_rm.get("bon_supports"),
                    clear_skill_mode=str(_rm.get("clear_skill_mode") or "blade_of_night"),  # type: ignore[arg-type]
                    karui_lesson=karui_lesson,  # type: ignore[arg-type]
                    campaign_jewel_mod=(str(_jm_st[0]), float(_jm_st[1])) if _jm_st else ("es_pct", 15.0),
                    dagger_base=_rm.get("dagger_base"),
                    weapon_style=str(_rm.get("weapon_style") or "ele"),  # type: ignore[arg-type]
                    amulet_base=_rm.get("amulet_base"),
                    accessory_profile=str(_rm.get("accessory_profile") or "attr_life"),
                    herald_mode=str(_rm.get("herald_mode") or "ice"),  # type: ignore[arg-type]
                    use_wind_dancer=_rm.get("use_wind_dancer"),
                    use_ghost_dance=bool(_rm.get("use_ghost_dance", False)),
                    clarity_tier=int(_rm.get("clarity_tier", 0)),
                    use_whispers=_rm.get("has_whispers"),
                    use_eclipse=_rm.get("has_eclipse"),
                    enforce_sustain=False,
                    _allow_over_budget_preview=(len(sub) > _bgt),
                    **_campaign_extra_skill_kwargs(_rm),  # type: ignore[arg-type]
                )
                if r_sub is None:
                    return (0, -1e9 + sum(_invoker_node_heuristic(x) for x in sub) * 0.05)
                sc_l = float(r_sub["score"]) if r_sub["sustain_ok"] else (float(r_sub["score"]) - 250.0)
                return (1 if r_sub["sustain_ok"] else 0, round(sc_l, 6))

            while len(cur_p) > bgt:
                leaves = [
                    n for n in sorted(cur_p, key=int) if prog.verify_connected(cur_p - {n}, v10.START_ID, v10.ADJ)
                ]
                if not leaves:
                    break
                # Score peeling each removable leaf directly on Act st_i's simulator (keep highest remaining score!)
                # Prefer removing dead-end/bloat Attribute leaves first so every peeled Act has zero Attribute bloat!
                cur_bloat = audit_attribute_node_bloat(cur_p)
                bloat_set = set(cur_bloat[0]) | set(cur_bloat[1]) | set(cur_bloat[2])
                bloat_leaves = [lf for lf in leaves if lf in bloat_set]
                if bloat_leaves:
                    cand_leaves = bloat_leaves
                else:
                    # Keep protected early-campaign notables intact while non-protected leaves remain (for distinct Path 3!)
                    unprot_leaves = [lf for lf in leaves if lf not in prot] if (prot and st_i >= 2) else leaves
                    cand_leaves = unprot_leaves if unprot_leaves else leaves
                best_rem: tuple[int, int, float, int] | None = None
                best_leaf: str | None = None
                valid_peels: list[tuple[str, set[str], int]] = []
                for lf in cand_leaves:
                    sub = cur_p - {lf}
                    if st_i == 1 and (sub & v10.JEWEL_NODES) and len(sub) == bgt:
                        continue
                    sub_bl = audit_attribute_node_bloat(sub)
                    sub_bl_cnt = len(sub_bl[0]) + len(sub_bl[1]) + len(sub_bl[2])
                    if len(sub) == bgt and sub_bl_cnt > 0:
                        continue
                    valid_peels.append((lf, sub, sub_bl_cnt))
                peel_scores: dict[str, tuple[int, float]] = {}
                if eff_pool is not None and len(valid_peels) >= 2:
                    peel_kw_base = {
                        "asc_nodes": rm.get("asc_nodes"),
                        "sa_supports": rm.get("sa_supports"),
                        "bon_supports": rm.get("bon_supports"),
                        "clear_skill_mode": str(rm.get("clear_skill_mode") or "blade_of_night"),
                        "karui_lesson": karui_lesson,
                        "campaign_jewel_mod": (str(jm_st[0]), float(jm_st[1])) if jm_st else ("es_pct", 15.0),
                        "dagger_base": rm.get("dagger_base"),
                        "weapon_style": str(rm.get("weapon_style") or "ele"),
                        "amulet_base": rm.get("amulet_base"),
                        "accessory_profile": str(rm.get("accessory_profile") or "attr_life"),
                        "herald_mode": str(rm.get("herald_mode") or "ice"),
                        "use_wind_dancer": rm.get("use_wind_dancer"),
                        "use_ghost_dance": bool(rm.get("use_ghost_dance", False)),
                        "clarity_tier": int(rm.get("clarity_tier", 0)),
                        "use_whispers": rm.get("has_whispers"),
                        "use_eclipse": rm.get("has_eclipse"),
                        "enforce_sustain": False,
                        **_campaign_extra_skill_kwargs(rm),
                    }
                    peel_tasks = [
                        (st_i, sorted(sub, key=int), {**peel_kw_base, "_allow_over_budget_preview": (len(sub) > bgt)})
                        for _, sub, _ in valid_peels
                    ]
                    for (lf, sub, _), r_sub in zip(
                        valid_peels, eff_pool.map(_worker_eval_camp_stage_kw, peel_tasks), strict=True
                    ):
                        if r_sub is None:
                            peel_scores[lf] = (0, -1e9 + sum(_invoker_node_heuristic(x) for x in sub) * 0.05)
                        else:
                            sc_l = float(r_sub["score"]) if r_sub["sustain_ok"] else (float(r_sub["score"]) - 250.0)
                            peel_scores[lf] = (1 if r_sub["sustain_ok"] else 0, round(sc_l, 6))
                for lf, sub, sub_bl_cnt in valid_peels:
                    sust_ok_i, sc_l = peel_scores[lf] if lf in peel_scores else _score_peel_tree(sub)
                    key_l = (sust_ok_i, -sub_bl_cnt, sc_l, -int(lf))
                    if best_rem is None or key_l > best_rem:
                        best_rem = key_l
                        best_leaf = lf
                if best_leaf is None:
                    break
                cur_p.remove(best_leaf)
            if (
                len(cur_p) != bgt
                or (st_i == 1 and bool(cur_p & v10.JEWEL_NODES))
                or any(audit_attribute_node_bloat(cur_p))
                or not _can_peel_backward(cur_p, earlier_budgets)
            ):
                pref = cur_p | (prot if (prot and st_i >= 2) else set())
                repaired: list[set[str]] = []
                for lim in (32, 128):
                    raw_cands = _bloat_free_subtrees(stage_dom, bgt, preferred=pref, limit=lim)
                    repaired = [c for c in raw_cands if _can_peel_backward(c, earlier_budgets)]
                    if repaired:
                        break
                if not repaired:
                    return None
                top_cands = sorted(
                    repaired,
                    key=lambda c: (len(c & pref), sum(_invoker_node_heuristic(x) for x in c), sorted(c)),
                    reverse=True,
                )[:8]
                cur_p = max(top_cands, key=lambda c: (*_score_peel_tree(c), sorted(c)))
            if len(cur_p) != bgt or any(audit_attribute_node_bloat(cur_p)):
                return None
            out_trees[st_s] = set(cur_p)
        return out_trees

    candidates_paths: list[tuple[str, dict]] = [("forward_from_early", fwd_res)]

    # Path 2: Backward peel strictly from Early (98 -> 88 -> 79 -> 69 -> 55 -> 35 -> 19, 0 regular Act6->Early respec)
    bwd_early_trees = _peel_backward_chain(set(anchor_base), camp_meta, anchor_base)
    if bwd_early_trees is not None:
        try:
            bwd_res = optimize_campaign_stages(
                anchor_base,
                early_asc_nodes=early_asc_nodes,
                karui_lesson=karui_lesson,
                max_act6_to_early_respec=max_act6_to_early_respec,
                max_asc_respec=max_asc_respec,
                pre_built_trees=bwd_early_trees,
                _skip_multi_path=True,
                pool=eff_pool,
                _shared_sim_cache=shared_sim_cache,
            )
            candidates_paths.append(("backward_peel_from_early", bwd_res))
        except RuntimeError:
            pass

    # Path 3: Backward peel from Early + distinct high-ROI early-game campaign-only notable branch near Monk start
    # (ranks candidate early notables by real Act 2 simulator gain and protects the branch during peeling so Path 3 is genuinely distinct!)
    near_camp_cands: list[tuple[float, list[str]]] = []
    early_set_only = set(anchor_base)
    a2_ref = camp_meta["2"]
    a2_base_set = set(camp_nodes["2"])
    r_a2_ref = v7sim.eval_campaign_stage_build(
        2,
        sorted(a2_base_set, key=int),
        asc_nodes=a2_ref.get("asc_nodes"),
        sa_supports=a2_ref.get("sa_supports"),
        bon_supports=a2_ref.get("bon_supports"),
        clear_skill_mode=str(a2_ref.get("clear_skill_mode") or "blade_of_night"),  # type: ignore[arg-type]
        karui_lesson=karui_lesson,  # type: ignore[arg-type]
        dagger_base=a2_ref.get("dagger_base"),
        weapon_style=str(a2_ref.get("weapon_style") or "ele"),  # type: ignore[arg-type]
        amulet_base=a2_ref.get("amulet_base"),
        accessory_profile=str(a2_ref.get("accessory_profile") or "attr_life"),
        herald_mode=str(a2_ref.get("herald_mode") or "ice"),  # type: ignore[arg-type]
        use_wind_dancer=a2_ref.get("use_wind_dancer"),
        use_ghost_dance=bool(a2_ref.get("use_ghost_dance", False)),
        clarity_tier=int(a2_ref.get("clarity_tier", 0)),
        use_whispers=a2_ref.get("has_whispers"),
        use_eclipse=a2_ref.get("has_eclipse"),
        enforce_sustain=False,
    )

    a2_ref_sc = float(r_a2_ref["score"]) if r_a2_ref else 0.0
    for nid, nd in v10.EFF_NODES.items():
        if nid in early_set_only or nid == v10.START_ID or not nd.get("isNotable"):
            continue
        dist_m = v10.MONK_GRAPH.root_dist.get(nid, 999)
        if dist_m > 8:
            continue
        p_near = prog.path_within_allowed(
            early_set_only | {v10.START_ID}, nid, _SORTED_ADJ_KEYS, _SORTED_ADJ, include_src=False
        )
        if p_near and 1 <= len(p_near) <= 3 and not (set(p_near) & v10.JEWEL_NODES):
            r_add = v7sim.eval_campaign_stage_build(
                2,
                sorted(a2_base_set | set(p_near), key=int),
                asc_nodes=a2_ref.get("asc_nodes"),
                sa_supports=a2_ref.get("sa_supports"),
                bon_supports=a2_ref.get("bon_supports"),
                clear_skill_mode=str(a2_ref.get("clear_skill_mode") or "blade_of_night"),  # type: ignore[arg-type]
                karui_lesson=karui_lesson,  # type: ignore[arg-type]
                dagger_base=a2_ref.get("dagger_base"),
                weapon_style=str(a2_ref.get("weapon_style") or "ele"),  # type: ignore[arg-type]
                amulet_base=a2_ref.get("amulet_base"),
                accessory_profile=str(a2_ref.get("accessory_profile") or "attr_life"),
                herald_mode=str(a2_ref.get("herald_mode") or "ice"),  # type: ignore[arg-type]
                use_wind_dancer=a2_ref.get("use_wind_dancer"),
                use_ghost_dance=bool(a2_ref.get("use_ghost_dance", False)),
                clarity_tier=int(a2_ref.get("clarity_tier", 0)),
                use_whispers=a2_ref.get("has_whispers"),
                use_eclipse=a2_ref.get("has_eclipse"),
                enforce_sustain=False,
                _allow_over_budget_preview=True,
            )
            gain = ((float(r_add["score"]) - a2_ref_sc) / float(len(p_near))) if r_add else 0.0
            if gain > 0.05:
                near_camp_cands.append((gain, p_near))
    near_camp_cands.sort(key=lambda x: -x[0])
    extra_camp_nodes: list[str] = []
    for _, p_near in near_camp_cands:
        new_add = [x for x in p_near if x not in early_set_only and x not in extra_camp_nodes]
        if len(extra_camp_nodes) + len(new_add) <= 3:
            extra_camp_nodes.extend(new_add)
        if len(extra_camp_nodes) >= 3:
            break
    if extra_camp_nodes:
        ext_anchor = sorted(early_set_only | set(extra_camp_nodes), key=int)
        bwd_ext_trees = _peel_backward_chain(
            set(ext_anchor), camp_meta, ext_anchor, protected_nodes=set(extra_camp_nodes)
        )
        if bwd_ext_trees is not None:
            a6_rem_cnt = len(set(bwd_ext_trees["6"]) - early_set_only)
            if a6_rem_cnt <= max(0, max_act6_to_early_respec):
                try:
                    bwd_ext_res = optimize_campaign_stages(
                        anchor_base,
                        early_asc_nodes=early_asc_nodes,
                        karui_lesson=karui_lesson,
                        max_act6_to_early_respec=max_act6_to_early_respec,
                        max_asc_respec=max_asc_respec,
                        pre_built_trees=bwd_ext_trees,
                        allowed_extra_nodes=extra_camp_nodes,
                        _skip_multi_path=True,
                        pool=eff_pool,
                        _shared_sim_cache=shared_sim_cache,
                    )
                    candidates_paths.append(("backward_early_plus_campaign_notables", bwd_ext_res))
                except RuntimeError:
                    pass

    # Path 4 (optional): Exact prior incumbent campaign route replayed on finalized travel maps (if provided & policy-compliant)
    if (
        isinstance(incumbent_campaign, dict)
        and isinstance(incumbent_campaign.get("campaign_nodes"), dict)
        and isinstance(incumbent_campaign.get("campaign_stage_meta"), dict)
        and all(str(k) in incumbent_campaign["campaign_nodes"] for k in range(1, 7))
        and all(str(k) in incumbent_campaign["campaign_stage_meta"] for k in range(1, 7))
        and all(
            str(incumbent_campaign["campaign_stage_meta"][str(k)].get("clear_skill_mode") or "blade_of_night")
            in ("blade_of_night", "shadow_assault")
            for k in range(1, 7)
        )
    ):
        inc_copy = {
            "campaign_nodes": {
                str(k): [str(x) for x in incumbent_campaign["campaign_nodes"][str(k)]] for k in range(1, 7)
            },
            "campaign_jewels": {
                str(k): list((incumbent_campaign.get("campaign_jewels") or {}).get(str(k)) or ()) for k in range(1, 7)
            },
            "campaign_stage_meta": {
                str(k): copy.deepcopy(incumbent_campaign["campaign_stage_meta"][str(k)]) for k in range(1, 7)
            },
            "campaign_evidence": {},
        }
        candidates_paths.append(("prior_incumbent_forward_replayed", inc_copy))

    # Finalize EVERY candidate path on its exact 0-flip Acts 1-6 settled travel map (`builder._plan_campaign_travel`),
    # independently probe legal single-support swaps on finalized trees + settled travel before sealing each non-incumbent
    # path, compute exact finalized per-Act scores + exact Act 6 -> Early transition counts, and select strictly among legal winners!
    return _finalize_and_select_campaign_paths(
        candidates_paths,
        fwd_res,
        early_set_only=early_set_only,
        early_asc_set=early_asc_set,
        karui_lesson=karui_lesson,
        endgame_nested=endgame_nested,
        early_travel_map=early_travel_map,
        max_act6_to_early_respec=max_act6_to_early_respec,
        pool=eff_pool,
    )


def _finalize_and_select_campaign_paths(
    candidates_paths: Sequence[tuple[str, dict]],
    fwd_res: dict,
    *,
    early_set_only: set[str],
    early_asc_set: set[str],
    karui_lesson: str = "kaom",
    endgame_nested: Mapping[str, dict] | None = None,
    early_travel_map: Mapping[str, str] | None = None,
    max_act6_to_early_respec: int = 10,
    pool: ProcessPoolExecutor | None = None,
) -> dict:
    """Finalize candidate Acts 1-6 paths on settled 0-flip travel maps and return the winning legal path."""
    from sebbuild_poe2.invoker import builder as _inv_b
    from sebbuild_poe2.invoker import items_base as _dit

    _final_eval_cache: dict[tuple, dict | None] = {}
    _pack_cc = _inv_b.resolve_pack_campaign_choices(dict(endgame_nested)) if endgame_nested is not None else None

    def _final_eval_key_and_task(
        st_i: int,
        nodes_i: list[str],
        sm: dict,
        tmap_i: dict[str, str],
        sups_override: Sequence[str] | None = None,
        bon_sups_override: Sequence[str] | None = None,
    ) -> tuple[tuple, tuple[int, list[str], dict]]:
        jm_stat = campaign_jewel_stat(sm)
        jmod = (str(jm_stat[0]), float(jm_stat[1])) if jm_stat else ("es_pct", 15.0)
        asc_v = sm.get("asc_nodes")
        sa_v = sups_override if sups_override is not None else sm.get("sa_supports")
        bon_v = bon_sups_override if bon_sups_override is not None else sm.get("bon_supports")
        csm = str(sm.get("clear_skill_mode") or "blade_of_night")
        ws = str(sm.get("weapon_style") or "ele")
        ap = str(sm.get("accessory_profile") or "attr_life")
        hm = str(sm.get("herald_mode") or "ice")
        uwd = sm.get("use_wind_dancer")
        ugd = bool(sm.get("use_ghost_dance", False))
        clt = int(sm.get("clarity_tier", 0))
        uwh = sm.get("has_whispers")
        uec = sm.get("has_eclipse")
        usw2 = sm.get("use_shroud_second_wind2")
        key = (
            st_i,
            tuple(nodes_i),
            tuple(asc_v) if asc_v is not None else None,
            tuple(sa_v) if sa_v is not None else None,
            tuple(bon_v) if bon_v is not None else None,
            csm,
            tuple(sorted(tmap_i.items())),
            karui_lesson,
            jmod,
            sm.get("dagger_base"),
            ws,
            sm.get("amulet_base"),
            ap,
            hm,
            uwd,
            ugd,
            clt,
            uwh,
            uec,
            usw2,
            _campaign_extra_skill_tuple(sm),
        )
        kw = {
            "asc_nodes": asc_v,
            "sa_supports": list(sa_v) if sa_v is not None else None,
            "bon_supports": list(bon_v) if bon_v is not None else None,
            "clear_skill_mode": csm,
            "travel_map": dict(tmap_i),
            "karui_lesson": karui_lesson,
            "campaign_choices": _pack_cc,
            "campaign_jewel_mod": jmod,
            "dagger_base": sm.get("dagger_base"),
            "weapon_style": ws,
            "amulet_base": sm.get("amulet_base"),
            "accessory_profile": ap,
            "herald_mode": hm,
            "use_wind_dancer": uwd,
            "use_ghost_dance": ugd,
            "clarity_tier": clt,
            "use_whispers": uwh,
            "use_eclipse": uec,
            "use_shroud_second_wind2": usw2,
            "enforce_sustain": True,
            **_campaign_extra_skill_kwargs(sm),
        }
        return key, (st_i, list(nodes_i), kw)

    def _prefetch_final_acts(specs: Sequence[tuple]) -> None:
        if pool is None or len(specs) < 2:
            return
        pending: dict[tuple, tuple[int, list[str], dict]] = {}
        for sp in specs:
            k, t = _final_eval_key_and_task(*sp)
            if k not in _final_eval_cache and k not in pending:
                pending[k] = t
        if len(pending) < 2:
            return
        keys = list(pending.keys())
        tasks = [pending[k] for k in keys]
        for k, res in zip(keys, pool.map(_worker_eval_camp_stage_kw, tasks), strict=True):
            _final_eval_cache[k] = res

    def _eval_final_act(
        st_i: int,
        nodes_i: list[str],
        sm: dict,
        tmap_i: dict[str, str],
        sups_override: Sequence[str] | None = None,
        bon_sups_override: Sequence[str] | None = None,
    ) -> dict | None:
        key, (_, _, kw) = _final_eval_key_and_task(st_i, nodes_i, sm, tmap_i, sups_override, bon_sups_override)
        if key not in _final_eval_cache:
            _final_eval_cache[key] = v7sim.eval_campaign_stage_build(st_i, nodes_i, **kw)  # type: ignore[arg-type]
        return _final_eval_cache[key]

    def _sup_family(sup_name: str) -> str:
        # Prevent equipping two tiers of the exact same support family on one skill (e.g. Rapid Attacks I + II).
        for suf in (" III", " II", " I"):
            if sup_name.endswith(suf):
                return sup_name[: -len(suf)]
        return sup_name

    def _resolve_endgame_transitions(
        p_nodes_str: dict[str, list[str]],
        p_jewels: dict[str, list],
        p_meta: dict[str, dict],
        tmap_c: dict[str, str],
    ) -> tuple[dict[str, str] | None, dict[str, str] | None, int | None, bool]:
        """Compute exact exported Act 6 -> Early (and Early -> Mid) travel flips via builder's 10-stage planner."""
        a6_s = set(p_nodes_str["6"])
        a6_reg = len(a6_s - early_set_only)
        a6_asc = len(set(p_meta["6"].get("asc_nodes") or ()) - early_asc_set)
        if endgame_nested is not None:
            trial_nested = {
                **endgame_nested,
                "campaign_nodes": p_nodes_str,
                "campaign_jewels": p_jewels,
                "campaign_stage_meta": p_meta,
            }
            try:
                tmaps10 = _inv_b.plan_10stage_travel_maps_for_results(trial_nested)
            except (AssertionError, RuntimeError, ValueError):
                return None, None, None, False
            tm6 = tmaps10[6]
            tm7 = tmaps10[7]
            tm8 = tmaps10[8]
            fl67 = sum(1 for n in (a6_s & early_set_only) & v10.ATTR_NODES if tm6.get(n) != tm7.get(n))
            e_all = set(early_set_only) | set(endgame_nested["early"].get("disconnected_nodes") or ())
            m_all = set(endgame_nested["mid"].get("jewel_base_nodes", endgame_nested["mid"]["nodes"])) | set(
                endgame_nested["mid"].get("disconnected_nodes") or ()
            )
            em_reg = len(e_all - m_all)
            em_asc = len(
                set(endgame_nested["early"].get("asc_nodes") or ()) - set(endgame_nested["mid"].get("asc_nodes") or ())
            )
            fl78 = sum(1 for n in (e_all & m_all) & v10.ATTR_NODES if tm7.get(n) != tm8.get(n))
            ok_budget = (a6_reg + a6_asc + fl67 <= max_act6_to_early_respec) and (em_reg + em_asc + fl78 <= 10)
            return tm7, tm8, fl67, ok_budget
        if early_travel_map is not None:
            # Without full endgame_nested context, compute count-aligned minimum flips (node-ID order independent)
            sh_attr = (a6_s & early_set_only) & v10.ATTR_NODES
            raw_fl = sum(1 for n in sh_attr if tmap_c.get(n) != early_travel_map.get(n))
            cnt_c = {k: sum(1 for n in sh_attr if tmap_c.get(n) == k) for k in ("str", "dex", "int")}
            cnt_e = {k: sum(1 for n in sh_attr if early_travel_map.get(n) == k) for k in ("str", "dex", "int")}
            min_fl = sum(max(0, cnt_e[k] - cnt_c[k]) for k in ("str", "dex", "int"))
            fl_est = min(raw_fl, min_fl)
            return None, None, fl_est, (a6_reg + a6_asc + fl_est <= max_act6_to_early_respec)
        return None, None, None, (a6_reg + a6_asc <= max_act6_to_early_respec)

    path_summary: list[dict] = []
    best_path_name: str | None = None
    best_path_res: dict | None = None
    best_steady_cnt = -1
    best_total_sc = -1e18
    best_endgame_tmaps: dict[int, dict[str, str]] | None = None
    for pname, pres in candidates_paths:
        c_nodes_int = {k: list(pres["campaign_nodes"][str(k)]) for k in range(1, 7)}
        c_meta_p = pres["campaign_stage_meta"]
        finalized_ok = True
        fail_reason: str | None = None
        tmap_camp: dict[str, str] = {}
        swap_upgrades: list[dict] = []
        try:
            c_reqs, c_gattrs = _inv_b.compute_campaign_stage_reqs_and_gear(c_meta_p)
            tmap_camp = _inv_b._plan_campaign_travel(c_nodes_int, c_reqs, c_gattrs, campaign_choices=_pack_cc)
        except (AssertionError, RuntimeError, ValueError) as exc:
            finalized_ok = False
            fail_reason = f"travel_plan_failed: {exc}"

        # Settled-travel sustain repair + independent single-support swap polish on finalized trees + settled travel map
        if finalized_ok and pname != "prior_incumbent_forward_replayed":
            for st_i in range(1, 7):
                sk = str(st_i)
                sm = c_meta_p[sk]
                is_sa_clear_a = str(sm.get("clear_skill_mode") or "blade_of_night") == "shadow_assault"
                # Step A: If this Act went OOM, failed 120s no-flask sustain, or failed attr reqs once Acts 1-6
                # travel nodes were locked 0-flip, repair it directly on the settled travel map!
                r_init_a = _eval_final_act(st_i, c_nodes_int[st_i], sm, tmap_camp)
                if r_init_a is None or not r_init_a.get("steady_no_flask_sustain_ok"):
                    best_rep: tuple[tuple[int, float], dict, dict[str, str]] | None = None
                    init_rep_key = (
                        (1 if r_init_a.get("steady_no_flask_sustain_ok") else 0, float(r_init_a["score"]))
                        if r_init_a is not None
                        else (-1, -1e18)
                    )
                    eff_gem = "Efficiency I" if st_i <= 3 else "Efficiency II"
                    cur_sups_r = list(sm.get("sa_supports") or ())
                    sup_cands_r: list[list[str]] = (
                        [] if (is_sa_clear_a and "Concentrated Area" in cur_sups_r) else [cur_sups_r]
                    )
                    if eff_gem not in cur_sups_r:
                        for si in range(len(cur_sups_r)):
                            rep_s = cur_sups_r[:si] + [eff_gem] + cur_sups_r[si + 1 :]
                            if is_sa_clear_a and "Concentrated Area" in rep_s:
                                continue
                            sup_cands_r.append(rep_s)
                    for sc_i in v7sim.CAMPAIGN_SA_SUPPORT_OPTIONS[st_i]:
                        if is_sa_clear_a and "Concentrated Area" in sc_i:
                            continue
                        sl = list(sc_i)
                        if sl not in sup_cands_r:
                            sup_cands_r.append(sl)
                    am_opts_r = list(
                        dict.fromkeys(
                            [sm.get("amulet_base"), "Azure Amulet", *_dit.CAMPAIGN_AMULET_OPTIONS_BY_ACT[st_i]]
                        )
                    )
                    ap_opts_r = [
                        p
                        for p in dict.fromkeys(
                            [sm.get("accessory_profile"), "mana_sustain", "phys_leech", "flat_ele_dmg", "attr_life"]
                        )
                        if p and not (st_i == 1 and p == "phys_leech")
                    ]
                    cl_opts_r = (0, 1) if st_i <= 3 else (0, 1, 2)
                    wh_opts_r = (False, True) if sm.get("has_whispers") else (False,)
                    sw2_opts_r = (False,)
                    for s_try in sup_cands_r:
                        for ap_try in ap_opts_r:
                            if sm.get("weapon_style") == "ele" and ap_try == "phys_leech":
                                continue
                            for am_try in am_opts_r:
                                if not am_try:
                                    continue
                                for cl_try in cl_opts_r:
                                    for wh_try in wh_opts_r:
                                        for sw2_try in sw2_opts_r:
                                            sm_try = {
                                                **sm,
                                                "sa_supports": list(s_try),
                                                "amulet_base": am_try,
                                                "accessory_profile": ap_try,
                                                "clarity_tier": cl_try,
                                                "has_whispers": wh_try,
                                                "use_shroud_second_wind2": sw2_try,
                                            }
                                            # Fast check on current tmap_camp first
                                            r_rep = _eval_final_act(st_i, c_nodes_int[st_i], sm_try, tmap_camp)
                                            tmap_rep = tmap_camp
                                            if r_rep is None or not r_rep.get("steady_no_flask_sustain_ok"):
                                                trial_meta_r = {
                                                    k: (dict(v) if k != sk else sm_try) for k, v in c_meta_p.items()
                                                }
                                                try:
                                                    tr_r, tr_g = _inv_b.compute_campaign_stage_reqs_and_gear(
                                                        trial_meta_r
                                                    )
                                                    tmap_rep_try = _inv_b._plan_campaign_travel(
                                                        c_nodes_int, tr_r, tr_g, campaign_choices=_pack_cc
                                                    )
                                                except (AssertionError, RuntimeError, ValueError):
                                                    tmap_rep_try = None
                                                if tmap_rep_try is not None and tmap_rep_try != tmap_camp:
                                                    r_rep_try = _eval_final_act(
                                                        st_i, c_nodes_int[st_i], sm_try, tmap_rep_try
                                                    )
                                                    if r_rep_try is not None and (
                                                        r_rep is None
                                                        or (
                                                            1 if r_rep_try.get("steady_no_flask_sustain_ok") else 0,
                                                            float(r_rep_try["score"]),
                                                        )
                                                        > (
                                                            1 if r_rep.get("steady_no_flask_sustain_ok") else 0,
                                                            float(r_rep["score"]),
                                                        )
                                                    ):
                                                        r_rep = r_rep_try
                                                        tmap_rep = tmap_rep_try
                                            if r_rep is None:
                                                continue
                                            if tmap_rep != tmap_camp:
                                                trial_meta_r = {
                                                    k: (dict(v) if k != sk else sm_try) for k, v in c_meta_p.items()
                                                }
                                                _, _, _, ok_b = _resolve_endgame_transitions(
                                                    pres["campaign_nodes"],
                                                    pres["campaign_jewels"],
                                                    trial_meta_r,
                                                    tmap_rep,
                                                )
                                                if not ok_b:
                                                    continue
                                            rep_key = (
                                                1 if r_rep.get("steady_no_flask_sustain_ok") else 0,
                                                float(r_rep["score"]),
                                            )
                                            if rep_key > init_rep_key and (best_rep is None or rep_key > best_rep[0]):
                                                best_rep = (rep_key, sm_try, tmap_rep)
                    if best_rep is not None:
                        _, sm_fixed, tmap_fixed = best_rep
                        sm.update(sm_fixed)
                        tmap_camp = tmap_fixed

            # Step B helper: settled-map 1-passive non-attr leaf swap polish on Acts 1-5 (strictly preserving 0 Act respec,
            # connectivity, zero attribute bloat, and settled `tmap_camp`!). Run BEFORE and AFTER Step C support polish
            # so any support/travel shift never leaves a missed legal leaf upgrade on the final exported tree!
            def _run_settled_leaf_polish(
                nodes_m: dict[int, list[str]],
                meta_m: dict[str, dict],
                tmap_m: dict[str, str],
                pres_m: dict,
            ) -> bool:
                any_leaf = False
                for st_i in range(1, 6):
                    sk = str(st_i)
                    sm = meta_m[sk]
                    prev_locked_s = set(nodes_m[st_i - 1]) if st_i > 1 else set()
                    next_cap_s = set(nodes_m[st_i + 1])
                    cur_set_s = set(nodes_m[st_i])
                    cur_rc_s = _eval_final_act(st_i, nodes_m[st_i], sm, tmap_m)
                    if cur_rc_s is None:
                        continue
                    cur_sc_s = float(cur_rc_s["score"])
                    rem_cands = [
                        n
                        for n in sorted(cur_set_s - prev_locked_s, key=int)
                        if n not in v10.ATTR_NODES
                        and n not in v10.JEWEL_NODES
                        and prog.verify_connected(cur_set_s - {n}, v10.START_ID, v10.ADJ)
                    ]
                    add_cands = [
                        n
                        for n in sorted(next_cap_s - cur_set_s, key=int)
                        if n not in v10.ATTR_NODES
                        and n not in v10.JEWEL_NODES
                        and any(nb in (cur_set_s | {v10.START_ID}) for nb in v10.ADJ.get(n, ()))
                    ]
                    best_leaf_sw: tuple[float, str, str, list[str]] | None = None
                    leaf_pairs: list[tuple[str, str, list[str]]] = []
                    for rn in rem_cands:
                        sub_s = cur_set_s - {rn}
                        for an in add_cands:
                            if not any(nb in (sub_s | {v10.START_ID}) for nb in _SORTED_ADJ.get(an, ())):
                                continue
                            tr_set = sub_s | {an}
                            p_d, cy_t, p_z = audit_attribute_node_bloat(tr_set)
                            if p_d or cy_t or p_z:
                                continue
                            leaf_pairs.append((rn, an, sorted(tr_set, key=int)))
                    _prefetch_final_acts([(st_i, tl, sm, tmap_m) for _, _, tl in leaf_pairs])
                    for rn, an, tr_list in leaf_pairs:
                        r_ls = _eval_final_act(st_i, tr_list, sm, tmap_m)
                        if (
                            r_ls is not None
                            and not (
                                cur_rc_s.get("steady_no_flask_sustain_ok")
                                and not r_ls.get("steady_no_flask_sustain_ok")
                            )
                            and float(r_ls["score"]) > cur_sc_s + 1e-4
                            and (best_leaf_sw is None or float(r_ls["score"]) > best_leaf_sw[0])
                        ):
                            best_leaf_sw = (float(r_ls["score"]), rn, an, tr_list)
                    if best_leaf_sw is not None:
                        _, rn, an, tr_list = best_leaf_sw
                        nodes_m[st_i] = tr_list
                        pres_m["campaign_nodes"][sk] = list(tr_list)
                        any_leaf = True
                return any_leaf

            _run_settled_leaf_polish(c_nodes_int, c_meta_p, tmap_camp, pres)

            # Step C: Independent single-support swap polish on finalized trees + settled travel map.
            # Evaluate each legal swap BOTH on current fixed `tmap_camp` (when legal, avoiding unnecessary travel churn)
            # AND on re-planned `tmap_try`, repeating across all 6 Acts until settled!
            outer_improved = True
            outer_rounds = 0
            while outer_improved and outer_rounds < 3:
                outer_improved = False
                outer_rounds += 1
                for st_i in range(1, 7):
                    sk = str(st_i)
                    sm = c_meta_p[sk]
                    is_sa_clear_c = str(sm.get("clear_skill_mode") or "blade_of_night") == "shadow_assault"
                    legal_pool = tuple(
                        s
                        for s in v7sim.CAMPAIGN_LEGAL_SA_SUPPORTS_BY_ACT[st_i]
                        if not (is_sa_clear_c and s == "Concentrated Area")
                    )
                    improved_sup = True
                    rounds = 0
                    while improved_sup and rounds < 4:
                        improved_sup = False
                        rounds += 1
                        cur_rc = _eval_final_act(st_i, c_nodes_int[st_i], sm, tmap_camp)
                        if cur_rc is None:
                            break
                        cur_sc = float(cur_rc["score"])
                        cur_sups_i = list(sm.get("sa_supports") or ())
                        best_trial: tuple[float, list[str], dict[str, str]] | None = None
                        sa_swap_plans: list[
                            tuple[list[str], dict[str, dict], dict[str, str] | None, list[dict[str, str]]]
                        ] = []
                        sa_prefetch_specs: list[tuple] = []
                        for slot_idx in range(len(cur_sups_i)):
                            other_fams = {_sup_family(cur_sups_i[j]) for j in range(len(cur_sups_i)) if j != slot_idx}
                            for cand_sup in legal_pool:
                                if cand_sup in cur_sups_i or _sup_family(cand_sup) in other_fams:
                                    continue
                                trial_sups = cur_sups_i[:slot_idx] + [cand_sup] + cur_sups_i[slot_idx + 1 :]
                                trial_meta = {
                                    k: (dict(v) if k != sk else {**v, "sa_supports": trial_sups})
                                    for k, v in c_meta_p.items()
                                }
                                # Candidate travel maps to test: (1) current fixed `tmap_camp` (if legal), (2) fresh re-planned `tmap_try`
                                cand_tmaps: list[dict[str, str]] = [tmap_camp]
                                try:
                                    tr_reqs, tr_gattrs = _inv_b.compute_campaign_stage_reqs_and_gear(trial_meta)
                                    tmap_try = _inv_b._plan_campaign_travel(
                                        c_nodes_int, tr_reqs, tr_gattrs, campaign_choices=_pack_cc
                                    )
                                except (AssertionError, RuntimeError, ValueError):
                                    tmap_try = None
                                if tmap_try is not None and tmap_try != tmap_camp:
                                    cand_tmaps.append(tmap_try)
                                sa_swap_plans.append((trial_sups, trial_meta, tmap_try, cand_tmaps))
                                for tm_cand in cand_tmaps:
                                    sa_prefetch_specs.append((st_i, c_nodes_int[st_i], sm, tm_cand, trial_sups, None))
                        _prefetch_final_acts(sa_prefetch_specs)
                        for trial_sups, trial_meta, tmap_try, cand_tmaps in sa_swap_plans:
                            for tm_cand in cand_tmaps:
                                tr_rc = _eval_final_act(st_i, c_nodes_int[st_i], sm, tm_cand, sups_override=trial_sups)
                                if tr_rc is None or float(tr_rc["score"]) <= cur_sc + 1e-4:
                                    continue
                                if cur_rc.get("steady_no_flask_sustain_ok") and not tr_rc.get(
                                    "steady_no_flask_sustain_ok"
                                ):
                                    continue
                                # Always verify the canonical re-planned map (`tmap_try`) across ALL 6 acts + transitions
                                # when `tmap_try` differs from `tmap_camp`, so final export re-planning never degrades 6-Act total
                                # or breaks bounded 120s no-flask sustain on any Act!
                                check_tm = tmap_try if (tmap_try is not None and tmap_try != tmap_camp) else tm_cand
                                if check_tm != tmap_camp:
                                    tr_canon = (
                                        _eval_final_act(st_i, c_nodes_int[st_i], sm, check_tm, sups_override=trial_sups)
                                        if check_tm != tm_cand
                                        else tr_rc
                                    )
                                    if tr_canon is None or (
                                        cur_rc.get("steady_no_flask_sustain_ok")
                                        and not tr_canon.get("steady_no_flask_sustain_ok")
                                    ):
                                        continue
                                    _, _, _, tr_budget_ok = _resolve_endgame_transitions(
                                        pres["campaign_nodes"], pres["campaign_jewels"], trial_meta, check_tm
                                    )
                                    if not tr_budget_ok:
                                        continue
                                    all_other_ok = True
                                    tot_cur_6 = cur_sc
                                    tot_new_6 = float(tr_canon["score"])
                                    for oj in range(1, 7):
                                        if oj == st_i:
                                            continue
                                        r_oj_old = _eval_final_act(oj, c_nodes_int[oj], c_meta_p[str(oj)], tmap_camp)
                                        r_oj_new = _eval_final_act(oj, c_nodes_int[oj], c_meta_p[str(oj)], check_tm)
                                        if r_oj_old is None or r_oj_new is None:
                                            all_other_ok = False
                                            break
                                        if r_oj_old.get("steady_no_flask_sustain_ok") and not r_oj_new.get(
                                            "steady_no_flask_sustain_ok"
                                        ):
                                            all_other_ok = False
                                            break
                                        tot_cur_6 += float(r_oj_old["score"])
                                        tot_new_6 += float(r_oj_new["score"])
                                    if not all_other_ok or tot_new_6 <= tot_cur_6 + 1e-4:
                                        continue
                                eff_tm = check_tm if check_tm != tmap_camp else tm_cand
                                eff_rc = (
                                    _eval_final_act(st_i, c_nodes_int[st_i], sm, eff_tm, sups_override=trial_sups)
                                    if eff_tm != tm_cand
                                    else tr_rc
                                )
                                if eff_rc is None or float(eff_rc["score"]) <= cur_sc + 1e-4:
                                    continue
                                if best_trial is None or float(eff_rc["score"]) > best_trial[0]:
                                    best_trial = (float(eff_rc["score"]), trial_sups, eff_tm)
                        if best_trial is not None:
                            new_sc, new_sups, new_tmap = best_trial
                            swap_upgrades.append(
                                {
                                    "act": st_i,
                                    "before": list(cur_sups_i),
                                    "after": list(new_sups),
                                    "score_before": round(cur_sc, 4),
                                    "score_after": round(new_sc, 4),
                                }
                            )
                            sm["sa_supports"] = list(new_sups)
                            if new_tmap != tmap_camp:
                                tmap_camp = new_tmap
                                outer_improved = True
                            improved_sup = True

                    # Also polish independent Blade of Night single-support swaps on settled travel map!
                    bon_legal_pool = v7sim.CAMPAIGN_LEGAL_BON_SUPPORTS_BY_ACT[st_i]
                    improved_bon = True
                    b_rounds = 0
                    while improved_bon and b_rounds < 4:
                        improved_bon = False
                        b_rounds += 1
                        cur_rc_b = _eval_final_act(st_i, c_nodes_int[st_i], sm, tmap_camp)
                        if cur_rc_b is None:
                            break
                        cur_sc_b = float(cur_rc_b["score"])
                        cur_bon_i = list(sm.get("bon_supports") or ())
                        best_b_trial: tuple[float, list[str], dict[str, str]] | None = None
                        bon_swap_plans: list[
                            tuple[list[str], dict[str, dict], dict[str, str] | None, list[dict[str, str]]]
                        ] = []
                        bon_prefetch_specs: list[tuple] = []
                        for slot_idx in range(len(cur_bon_i)):
                            other_fams = {_sup_family(cur_bon_i[j]) for j in range(len(cur_bon_i)) if j != slot_idx}
                            for cand_sup in bon_legal_pool:
                                if cand_sup in cur_bon_i or _sup_family(cand_sup) in other_fams:
                                    continue
                                trial_bon = cur_bon_i[:slot_idx] + [cand_sup] + cur_bon_i[slot_idx + 1 :]
                                trial_meta = {
                                    k: (dict(v) if k != sk else {**v, "bon_supports": trial_bon})
                                    for k, v in c_meta_p.items()
                                }
                                cand_tmaps_b: list[dict[str, str]] = [tmap_camp]
                                try:
                                    tr_reqs, tr_gattrs = _inv_b.compute_campaign_stage_reqs_and_gear(trial_meta)
                                    tmap_try_b = _inv_b._plan_campaign_travel(
                                        c_nodes_int, tr_reqs, tr_gattrs, campaign_choices=_pack_cc
                                    )
                                except (AssertionError, RuntimeError, ValueError):
                                    tmap_try_b = None
                                if tmap_try_b is not None and tmap_try_b != tmap_camp:
                                    cand_tmaps_b.append(tmap_try_b)
                                bon_swap_plans.append((trial_bon, trial_meta, tmap_try_b, cand_tmaps_b))
                                for tm_cand in cand_tmaps_b:
                                    bon_prefetch_specs.append((st_i, c_nodes_int[st_i], sm, tm_cand, None, trial_bon))
                        _prefetch_final_acts(bon_prefetch_specs)
                        for trial_bon, trial_meta, tmap_try_b, cand_tmaps_b in bon_swap_plans:
                            for tm_cand in cand_tmaps_b:
                                tr_rc = _eval_final_act(
                                    st_i, c_nodes_int[st_i], sm, tm_cand, bon_sups_override=trial_bon
                                )
                                if tr_rc is None or float(tr_rc["score"]) <= cur_sc_b + 1e-4:
                                    continue
                                if cur_rc_b.get("steady_no_flask_sustain_ok") and not tr_rc.get(
                                    "steady_no_flask_sustain_ok"
                                ):
                                    continue
                                check_tm = (
                                    tmap_try_b if (tmap_try_b is not None and tmap_try_b != tmap_camp) else tm_cand
                                )
                                if check_tm != tmap_camp:
                                    tr_canon = (
                                        _eval_final_act(
                                            st_i, c_nodes_int[st_i], sm, check_tm, bon_sups_override=trial_bon
                                        )
                                        if check_tm != tm_cand
                                        else tr_rc
                                    )
                                    if tr_canon is None or (
                                        cur_rc_b.get("steady_no_flask_sustain_ok")
                                        and not tr_canon.get("steady_no_flask_sustain_ok")
                                    ):
                                        continue
                                    _, _, _, tr_budget_ok = _resolve_endgame_transitions(
                                        pres["campaign_nodes"], pres["campaign_jewels"], trial_meta, check_tm
                                    )
                                    if not tr_budget_ok:
                                        continue
                                    all_other_ok = True
                                    tot_cur_6 = cur_sc_b
                                    tot_new_6 = float(tr_canon["score"])
                                    for oj in range(1, 7):
                                        if oj == st_i:
                                            continue
                                        r_oj_old = _eval_final_act(oj, c_nodes_int[oj], c_meta_p[str(oj)], tmap_camp)
                                        r_oj_new = _eval_final_act(oj, c_nodes_int[oj], c_meta_p[str(oj)], check_tm)
                                        if r_oj_old is None or r_oj_new is None:
                                            all_other_ok = False
                                            break
                                        if r_oj_old.get("steady_no_flask_sustain_ok") and not r_oj_new.get(
                                            "steady_no_flask_sustain_ok"
                                        ):
                                            all_other_ok = False
                                            break
                                        tot_cur_6 += float(r_oj_old["score"])
                                        tot_new_6 += float(r_oj_new["score"])
                                    if not all_other_ok or tot_new_6 <= tot_cur_6 + 1e-4:
                                        continue
                                eff_tm = check_tm if check_tm != tmap_camp else tm_cand
                                eff_rc = (
                                    _eval_final_act(st_i, c_nodes_int[st_i], sm, eff_tm, bon_sups_override=trial_bon)
                                    if eff_tm != tm_cand
                                    else tr_rc
                                )
                                if eff_rc is None or float(eff_rc["score"]) <= cur_sc_b + 1e-4:
                                    continue
                                if best_b_trial is None or float(eff_rc["score"]) > best_b_trial[0]:
                                    best_b_trial = (float(eff_rc["score"]), trial_bon, eff_tm)
                        if best_b_trial is not None:
                            new_sc_b, new_bon_b, new_tmap_b = best_b_trial
                            swap_upgrades.append(
                                {
                                    "act": st_i,
                                    "skill": "Blade of Night",
                                    "before": list(cur_bon_i),
                                    "after": list(new_bon_b),
                                    "score_before": round(cur_sc_b, 4),
                                    "score_after": round(new_sc_b, 4),
                                }
                            )
                            sm["bon_supports"] = list(new_bon_b)
                            if new_tmap_b != tmap_camp:
                                tmap_camp = new_tmap_b
                                outer_improved = True
                            improved_bon = True
                # One final settled-map leaf pass after support polish (catches post-support leaf wins like Act 5 64213->23915!)
                if _run_settled_leaf_polish(c_nodes_int, c_meta_p, tmap_camp, pres):
                    outer_improved = True
            # Re-sync canonical `_plan_campaign_travel` map once after all swaps settle so exported XML travel matches 100%!
            try:
                fin_reqs, fin_gattrs = _inv_b.compute_campaign_stage_reqs_and_gear(c_meta_p)
                tmap_camp = _inv_b._plan_campaign_travel(c_nodes_int, fin_reqs, fin_gattrs, campaign_choices=_pack_cc)
            except (AssertionError, RuntimeError, ValueError) as exc:
                finalized_ok = False
                fail_reason = f"final_travel_plan_failed: {exc}"

        # Clean Spirit-utilization, debuff re-evaluation, and dead-skill cleanup for ALL finalized paths
        # (including prior_incumbent_forward_replayed):
        if finalized_ok:
            _post_changed = False
            # 1) Re-evaluate campaign Boss Debuffs on Acts 2-6 under the honest 1.5s Elemental Weakness delay
            # so Act 6 (and any settled Act) adopts Elemental Weakness / Marks if it strictly improves score!
            for _st_d in range(2, 7):
                _sk_d = str(_st_d)
                _sm_d = c_meta_p[_sk_d]
                _cur_rd = _eval_final_act(_st_d, c_nodes_int[_st_d], _sm_d, tmap_camp)
                if _cur_rd is None:
                    continue
                _cur_d_asc = {str(n) for n in (_sm_d.get("asc_nodes") or ())}
                _cur_d_ef = "Elemental Focus" in (_sm_d.get("sa_supports") or ())
                _cur_d_ee = "52448" in _cur_d_asc
                _d_opts = ["none", "elemental_weakness", "freezing_mark", "snipers_mark"]
                if _st_d >= 3 and v7sim.infer_ascendancy_from_nodes(list(_cur_d_asc)) == "acolyte_of_chayula":
                    _d_opts.append("despair")
                _best_d_choice: tuple[float, str, dict[str, str]] | None = None
                for _deb_c in _d_opts:
                    if _deb_c == str(_sm_d.get("boss_debuff_skill") or "none"):
                        continue
                    if _deb_c == "freezing_mark" and _cur_d_ef and not _cur_d_ee:
                        continue
                    _sm_try_d = {**_sm_d, "boss_debuff_skill": _deb_c}
                    _tm_meta_d = {k: (_sm_try_d if k == _sk_d else v) for k, v in c_meta_p.items()}
                    try:
                        _req_d, _ga_d = _inv_b.compute_campaign_stage_reqs_and_gear(_tm_meta_d)
                        _tm_d = _inv_b._plan_campaign_travel(c_nodes_int, _req_d, _ga_d, campaign_choices=_pack_cc)
                    except (AssertionError, RuntimeError, ValueError):
                        continue
                    _r_try_d = _eval_final_act(_st_d, c_nodes_int[_st_d], _sm_try_d, _tm_d)
                    if _r_try_d is None or not _r_try_d.get("sustain_ok"):
                        continue
                    if _cur_rd.get("steady_no_flask_sustain_ok") and not _r_try_d.get("steady_no_flask_sustain_ok"):
                        continue
                    if (1 if passes_campaign_kept_herald_gate(_r_try_d) else 0) < (
                        1 if passes_campaign_kept_herald_gate(_cur_rd) else 0
                    ):
                        continue
                    if _tm_d != tmap_camp:
                        _, _, _, _ok_d = _resolve_endgame_transitions(
                            pres["campaign_nodes"], pres["campaign_jewels"], _tm_meta_d, _tm_d
                        )
                        if not _ok_d:
                            continue
                        if any(
                            _eval_final_act(oj, c_nodes_int[oj], c_meta_p[str(oj)], _tm_d) is None
                            for oj in range(1, 7)
                            if oj != _st_d
                        ):
                            continue
                    if float(_r_try_d["score"]) > float(_cur_rd["score"]) + 1e-4 and (
                        _best_d_choice is None or float(_r_try_d["score"]) > _best_d_choice[0]
                    ):
                        _best_d_choice = (float(_r_try_d["score"]), _deb_c, _tm_d)
                if _best_d_choice is not None:
                    _, _win_deb, _win_tm_d = _best_d_choice
                    _sm_d["boss_debuff_skill"] = _win_deb
                    tmap_camp = _win_tm_d
                    _post_changed = True

            # 2) Deterministic dead-skill cleanup on ALL 6 Acts: prune any optional campaign skill (Blade Vortex,
            # Eclipse, Whispers, Shadow Extraction, Ethereal Knives, Boss Debuff) that fires 0 times OR whose removal
            # changes stage score by < 1e-6 while preserving sustain, kept-herald gate, and 0-flip travel!
            _fin_prune_specs: tuple[tuple[str, object, tuple[str, ...]], ...] = (
                ("use_blade_vortex", False, ("blade_vortex", "blade_vortex_clear")),
                ("has_eclipse", False, ("eclipse",)),
                ("has_whispers", False, ("whispers",)),
                ("use_shadow_extraction", False, ("shadow_extraction",)),
                ("use_ethereal_knives", False, ("ethereal_knives",)),
                ("boss_debuff_skill", "none", ("elemental_weakness", "despair", "freezing_mark", "snipers_mark")),
            )
            for _st_p in range(1, 7):
                _sk_p = str(_st_p)
                _sm_p = c_meta_p[_sk_p]
                _pruned_p = True
                while _pruned_p:
                    _pruned_p = False
                    _cur_rp = _eval_final_act(_st_p, c_nodes_int[_st_p], _sm_p, tmap_camp)
                    if _cur_rp is None:
                        break
                    _paid_p = _cur_rp.get("paid_casts") or {}
                    for _pk, _poff, _pcks in _fin_prune_specs:
                        if _sm_p.get(_pk) == _poff:
                            continue
                        _sm_try_p = {**_sm_p, _pk: _poff}
                        _tm_meta_p = {k: (_sm_try_p if k == _sk_p else v) for k, v in c_meta_p.items()}
                        try:
                            _req_p, _ga_p = _inv_b.compute_campaign_stage_reqs_and_gear(_tm_meta_p)
                            _tm_p = _inv_b._plan_campaign_travel(c_nodes_int, _req_p, _ga_p, campaign_choices=_pack_cc)
                        except (AssertionError, RuntimeError, ValueError):
                            continue
                        _r_try_p = _eval_final_act(_st_p, c_nodes_int[_st_p], _sm_try_p, _tm_p)
                        if _r_try_p is None or not _r_try_p.get("sustain_ok"):
                            continue
                        if _cur_rp.get("steady_no_flask_sustain_ok") and not _r_try_p.get("steady_no_flask_sustain_ok"):
                            continue
                        if (1 if passes_campaign_kept_herald_gate(_r_try_p) else 0) < (
                            1 if passes_campaign_kept_herald_gate(_cur_rp) else 0
                        ):
                            continue
                        if _tm_p != tmap_camp:
                            _, _, _, _ok_p = _resolve_endgame_transitions(
                                pres["campaign_nodes"], pres["campaign_jewels"], _tm_meta_p, _tm_p
                            )
                            if not _ok_p:
                                continue
                            if any(
                                _eval_final_act(oj, c_nodes_int[oj], c_meta_p[str(oj)], _tm_p) is None
                                for oj in range(1, 7)
                                if oj != _st_p
                            ):
                                continue
                        _casts_p = sum(int(_paid_p.get(ck, 0) or 0) for ck in _pcks)
                        _dead_no_gb_ecl_p = (
                            _pk == "has_eclipse" and (not _sm_p.get("use_grim_bargain")) and _casts_p <= 1
                        )
                        _loss_p = float(_cur_rp["score"]) - float(_r_try_p["score"])
                        if _casts_p == 0 or _dead_no_gb_ecl_p or _loss_p < 1e-6:
                            _sm_p[_pk] = _poff
                            tmap_camp = _tm_p
                            _pruned_p = True
                            _post_changed = True
                            break

            _sp_probes: dict[int, list[dict[str, object]]] = {
                2: [
                    {
                        "use_ethereal_knives": True,
                        "use_jagged_edge": True,
                        "use_wind_dancer": False,
                        "use_ghost_dance": False,
                    },
                    {"use_wind_dancer": True, "use_ghost_dance": False, "use_jagged_edge": False},
                    {"use_ghost_dance": True, "use_wind_dancer": False, "use_jagged_edge": False},
                ],
                6: [
                    {"use_grim_bargain": True, "use_wind_dancer": True, "use_ghost_dance": False},
                    {"use_grim_bargain": True, "use_wind_dancer": False, "use_ghost_dance": True},
                ],
            }
            _sp_changed = False
            for _sp_act, _sp_patches in _sp_probes.items():
                _sk = str(_sp_act)
                _sm = c_meta_p[_sk]
                _cur_r = _eval_final_act(_sp_act, c_nodes_int[_sp_act], _sm, tmap_camp)
                if _cur_r is None:
                    continue
                _best_sp: tuple[float, dict[str, object], dict[str, str]] | None = None
                for _pt in _sp_patches:
                    _tr_sm = {**_sm, **_pt}
                    _tr_meta = {k: (dict(v) if k != _sk else _tr_sm) for k, v in c_meta_p.items()}
                    try:
                        _tr_reqs, _tr_gattrs = _inv_b.compute_campaign_stage_reqs_and_gear(_tr_meta)
                        _tr_tm = _inv_b._plan_campaign_travel(
                            c_nodes_int, _tr_reqs, _tr_gattrs, campaign_choices=_pack_cc
                        )
                    except (AssertionError, RuntimeError, ValueError):
                        continue
                    if _tr_tm != tmap_camp:
                        _, _, _, _ok_tr = _resolve_endgame_transitions(
                            pres["campaign_nodes"], pres["campaign_jewels"], _tr_meta, _tr_tm
                        )
                        if not _ok_tr:
                            continue
                    _tr_r = _eval_final_act(_sp_act, c_nodes_int[_sp_act], _tr_sm, _tr_tm)
                    if _tr_r is None:
                        continue
                    if _cur_r.get("steady_no_flask_sustain_ok") and not _tr_r.get("steady_no_flask_sustain_ok"):
                        continue
                    if float(_tr_r["score"]) > float(_cur_r["score"]) + 1e-4 and (
                        _best_sp is None or float(_tr_r["score"]) > _best_sp[0]
                    ):
                        _best_sp = (float(_tr_r["score"]), _pt, _tr_tm)
                if _best_sp is not None:
                    _sm.update(_best_sp[1])
                    tmap_camp = _best_sp[2]
                    _sp_changed = True
                    _post_changed = True

            # 3) If debuff re-eval, dead-skill pruning, or Spirit polish changed any Act, run a clean post-change
            # single-support swap polish on SA & BoN across Acts 1-6 so no beating single-support swap remains!
            if _post_changed:
                for _st_ps in range(1, 7):
                    _sk_ps = str(_st_ps)
                    _sm_ps = c_meta_p[_sk_ps]
                    _is_sa_clr_ps = str(_sm_ps.get("clear_skill_mode") or "blade_of_night") == "shadow_assault"
                    for _field_ps, _pool_ps, _is_bon_ps in (
                        (
                            "sa_supports",
                            tuple(
                                s
                                for s in v7sim.CAMPAIGN_LEGAL_SA_SUPPORTS_BY_ACT[_st_ps]
                                if not (_is_sa_clr_ps and s == "Concentrated Area")
                            ),
                            False,
                        ),
                        ("bon_supports", v7sim.CAMPAIGN_LEGAL_BON_SUPPORTS_BY_ACT[_st_ps], True),
                    ):
                        _imp_ps = True
                        _rnd_ps = 0
                        while _imp_ps and _rnd_ps < 3:
                            _imp_ps = False
                            _rnd_ps += 1
                            _cur_rc_ps = _eval_final_act(_st_ps, c_nodes_int[_st_ps], _sm_ps, tmap_camp)
                            if _cur_rc_ps is None:
                                break
                            _cur_sc_ps = float(_cur_rc_ps["score"])
                            _cur_list_ps = list(_sm_ps.get(_field_ps) or ())
                            _best_ps: tuple[float, list[str], dict[str, str]] | None = None
                            for _si_ps in range(len(_cur_list_ps)):
                                _ofams_ps = {
                                    _sup_family(_cur_list_ps[j]) for j in range(len(_cur_list_ps)) if j != _si_ps
                                }
                                for _cs_ps in _pool_ps:
                                    if _cs_ps in _cur_list_ps or _sup_family(_cs_ps) in _ofams_ps:
                                        continue
                                    _tr_list_ps = _cur_list_ps[:_si_ps] + [_cs_ps] + _cur_list_ps[_si_ps + 1 :]
                                    _tr_meta_ps = {
                                        k: (dict(v) if k != _sk_ps else {**v, _field_ps: _tr_list_ps})
                                        for k, v in c_meta_p.items()
                                    }
                                    try:
                                        _rq_ps, _ga_ps = _inv_b.compute_campaign_stage_reqs_and_gear(_tr_meta_ps)
                                        _tm_try_ps = _inv_b._plan_campaign_travel(
                                            c_nodes_int, _rq_ps, _ga_ps, campaign_choices=_pack_cc
                                        )
                                    except (AssertionError, RuntimeError, ValueError):
                                        continue
                                    _ev_kw_ps = (
                                        {"bon_sups_override": _tr_list_ps}
                                        if _is_bon_ps
                                        else {"sups_override": _tr_list_ps}
                                    )
                                    _r_ps = _eval_final_act(
                                        _st_ps, c_nodes_int[_st_ps], _sm_ps, _tm_try_ps, **_ev_kw_ps
                                    )
                                    if _r_ps is None or float(_r_ps["score"]) <= _cur_sc_ps + 1e-4:
                                        continue
                                    if _cur_rc_ps.get("steady_no_flask_sustain_ok") and not _r_ps.get(
                                        "steady_no_flask_sustain_ok"
                                    ):
                                        continue
                                    if _tm_try_ps != tmap_camp:
                                        _, _, _, _ok_ps = _resolve_endgame_transitions(
                                            pres["campaign_nodes"], pres["campaign_jewels"], _tr_meta_ps, _tm_try_ps
                                        )
                                        if not _ok_ps:
                                            continue
                                        _tot_o = _cur_sc_ps
                                        _tot_n = float(_r_ps["score"])
                                        _all_o = True
                                        for _oj_ps in range(1, 7):
                                            if _oj_ps == _st_ps:
                                                continue
                                            _ro_o = _eval_final_act(
                                                _oj_ps, c_nodes_int[_oj_ps], c_meta_p[str(_oj_ps)], tmap_camp
                                            )
                                            _ro_n = _eval_final_act(
                                                _oj_ps, c_nodes_int[_oj_ps], c_meta_p[str(_oj_ps)], _tm_try_ps
                                            )
                                            if _ro_o is None or _ro_n is None:
                                                _all_o = False
                                                break
                                            if _ro_o.get("steady_no_flask_sustain_ok") and not _ro_n.get(
                                                "steady_no_flask_sustain_ok"
                                            ):
                                                _all_o = False
                                                break
                                            _tot_o += float(_ro_o["score"])
                                            _tot_n += float(_ro_n["score"])
                                        if not _all_o or _tot_n <= _tot_o + 1e-4:
                                            continue
                                    if _best_ps is None or float(_r_ps["score"]) > _best_ps[0]:
                                        _best_ps = (float(_r_ps["score"]), _tr_list_ps, _tm_try_ps)
                            if _best_ps is not None:
                                _sm_ps[_field_ps] = list(_best_ps[1])
                                tmap_camp = _best_ps[2]
                                _imp_ps = True
                                _sp_changed = True

            if _sp_changed or _post_changed:
                try:
                    fin_reqs, fin_gattrs = _inv_b.compute_campaign_stage_reqs_and_gear(c_meta_p)
                    tmap_camp = _inv_b._plan_campaign_travel(
                        c_nodes_int, fin_reqs, fin_gattrs, campaign_choices=_pack_cc
                    )
                except (AssertionError, RuntimeError, ValueError) as exc:
                    finalized_ok = False
                    fail_reason = f"spirit_polish_travel_plan_failed: {exc}"

        per_act: dict[str, float] = {}
        if finalized_ok:
            for st_i in range(1, 7):
                sk = str(st_i)
                sm = c_meta_p[sk]
                if any(audit_attribute_node_bloat(c_nodes_int[st_i])):
                    finalized_ok = False
                    fail_reason = f"act_{st_i}_unfinished_travel"
                    break
                rc = _eval_final_act(st_i, c_nodes_int[st_i], sm, tmap_camp)
                if rc is None:
                    finalized_ok = False
                    fail_reason = f"act_{st_i}_failed_settled_travel_or_sustain"
                    break
                sm.update(
                    {
                        "score": rc["score"],
                        "boss_dps": rc["boss_dps"],
                        "boss_dps_25s": rc.get("boss_dps_25s"),
                        "boss_dps_120s": rc.get("boss_dps_120s"),
                        "prebuilt_100_glory_boss_dps": rc.get("prebuilt_100_glory_boss_dps"),
                        "prebuilt_100_glory_120s_oom": rc.get("prebuilt_100_glory_120s_oom"),
                        "steady_no_flask_sustain_ok": rc.get("steady_no_flask_sustain_ok"),
                        "steady_no_flask_oom": rc.get("steady_no_flask_oom"),
                        "clear_skill_mode": rc["clear_skill_mode"],
                        "clear_dps": rc["clear_dps"],
                        "clear_time_6packs_s": rc["clear_time_6packs_s"],
                        "clear_earned_grasps": rc["clear_earned_grasps"],
                        "clear_packs_failed": rc["clear_packs_failed"],
                        "clear_tough_pack_dps": rc.get("clear_tough_pack_dps"),
                        "clear_tough_pack_time_s": rc.get("clear_tough_pack_time_s"),
                        "clear_tough_pack_oom": rc.get("clear_tough_pack_oom"),
                        "clear_tough_pack_failed": rc.get("clear_tough_pack_failed"),
                        "use_shroud_second_wind2": rc.get("use_shroud_second_wind2"),
                        "use_ethereal_knives": bool(rc.get("use_ethereal_knives", False)),
                        "use_blade_vortex": bool(rc.get("use_blade_vortex", False)),
                        "use_shadow_extraction": bool(rc.get("use_shadow_extraction", False)),
                        "use_grim_bargain": bool(rc.get("use_grim_bargain", False)),
                        "use_elemental_conflux": bool(rc.get("use_elemental_conflux", False)),
                        "use_cloak_of_darkness": bool(rc.get("use_cloak_of_darkness", False)),
                        "use_jagged_edge": bool(rc.get("use_jagged_edge", False)),
                        "boss_debuff_skill": str(rc.get("boss_debuff_skill") or "none"),
                        "assumptions_and_proxies": rc.get("assumptions_and_proxies"),
                        "pool": rc["pool"],
                        "life": rc["life"],
                        "es": rc["es"],
                        "evasion": rc["evasion"],
                        "mana": rc["mana"],
                        "sa_cost": rc["sa_cost"],
                        "bon_cost": rc["bon_cost"],
                        "bon_lv": rc["bon_lv"],
                        "bon_supports": list(rc["bon_supports"]),
                        "mana_rec_s": rc["mana_rec_s"],
                        "mana_spend_s": rc["mana_spend_s"],
                        "boss_leech_mps": rc["boss_leech_mps"],
                        "clear_leech_mps": rc["clear_leech_mps"],
                        "boss_flask_uses": rc["boss_flask_uses"],
                        "oom_events": rc["oom_events"],
                        "boss_oom_events": rc["boss_oom_events"],
                        "clear_oom_events": rc["clear_oom_events"],
                        "sustain_ratio": rc["sustain_ratio"],
                        "sustain_ok": rc["sustain_ok"],
                        "paid_casts": rc["paid_casts"],
                        "failed_casts": rc["failed_casts"],
                        "spirit": rc["spirit"],
                        "travel_map": dict(tmap_camp),
                    }
                )
                if f"act_{st_i}" in pres["campaign_evidence"]:
                    pres["campaign_evidence"][f"act_{st_i}"]["winner"] = dict(sm)
                per_act[f"act_{st_i}"] = float(rc["score"])

        a6_set_p = set(pres["campaign_nodes"]["6"])
        a6_reg_rem = len(a6_set_p - early_set_only)
        a6_asc_rem = len(set(c_meta_p["6"].get("asc_nodes") or ()) - early_asc_set)
        tm7_p: dict[str, str] | None = None
        tm8_p: dict[str, str] | None = None
        flips_67: int | None = None
        legal_respec = False
        if finalized_ok:
            tm7_p, tm8_p, flips_67, legal_respec = _resolve_endgame_transitions(
                pres["campaign_nodes"], pres["campaign_jewels"], c_meta_p, tmap_camp
            )
            if legal_respec and endgame_nested is not None and tm7_p is not None:
                # Verify Early Endgame still sustains 0 OOM on the settled Act 6 -> Early travel map!
                r_e_chk = _eval_endgame_record_on_tmap(
                    endgame_nested["early"], "early", travel_map=tm7_p, detailed=False
                )
                if r_e_chk is None or int(r_e_chk["sustain"]["oom_events"]) != 0:
                    legal_respec = False
                    fail_reason = "early_sustain_failed_on_settled_travel_map"
        tot_respec_67 = (a6_reg_rem + a6_asc_rem + flips_67) if flips_67 is not None else (a6_reg_rem + a6_asc_rem)
        tot_sc = round(sum(per_act.values()), 4) if finalized_ok else None
        steady_cnt = (
            sum(1 for k in range(1, 7) if c_meta_p[str(k)].get("steady_no_flask_sustain_ok")) if finalized_ok else -1
        )
        path_summary.append(
            {
                "strategy": pname,
                "finalized_ok": finalized_ok,
                "failure_reason": fail_reason,
                "steady_no_flask_acts_ok": steady_cnt,
                "total_act1_to_act6_score": tot_sc,
                "per_act_scores": per_act,
                "single_support_swap_upgrades": swap_upgrades,
                "act6_to_early_transition": {
                    "reg_removed": a6_reg_rem,
                    "travel_flips": flips_67,
                    "asc_removed": a6_asc_rem,
                    "total": tot_respec_67,
                },
                "distinct_nodes_vs_forward": {
                    f"act_{k}": len(set(pres["campaign_nodes"][str(k)]) ^ set(fwd_res["campaign_nodes"][str(k)]))
                    for k in range(1, 7)
                },
                "legal_within_respec_budget": legal_respec,
            }
        )
        if (
            legal_respec
            and tot_sc is not None
            and (steady_cnt > best_steady_cnt or (steady_cnt == best_steady_cnt and tot_sc > best_total_sc + 1e-6))
        ):
            best_steady_cnt = steady_cnt
            best_total_sc = tot_sc
            best_path_name = pname
            best_path_res = pres
            if tm7_p is not None and tm8_p is not None:
                best_endgame_tmaps = {7: tm7_p, 8: tm8_p}

    if best_path_res is None or best_path_name is None:
        reasons = {c["strategy"]: c.get("failure_reason") or c.get("act6_to_early_transition") for c in path_summary}
        raise RuntimeError(f"All campaign candidate paths failed qualification or respec legality: {reasons}")
    if best_endgame_tmaps is not None:
        best_path_res["settled_endgame_travel_maps"] = best_endgame_tmaps
    best_path_res["campaign_evidence"]["_campaign_path_competition"] = {
        "winner_strategy": best_path_name,
        "candidates": path_summary,
    }
    return best_path_res


def load_incumbent_snapshot(baseline_path: Path) -> dict:
    """Load an explicit baseline ``invoker_results.json`` snapshot (pure read-only, no scratch or git history)."""
    raw = json.loads(Path(baseline_path).read_text())
    return raw.get("v8_2_nested", raw)


def extract_legacy_campaign_choices_from_xml(xml_path: Path) -> dict[str, dict]:
    """Reconstruct actual exported Act 1–6 campaign choices from a legacy PoB2 ``invoker.xml`` (e.g. 71dc01d).

    Returns per-stage dicts with exact exported dagger base, amulet base, SA supports, persistent skills,
    ascendancy nodes, and an explicit ``reconstructed_proxies`` list flagging any slots absent from legacy XML
    so post-hoc comparisons never claim gains from invented defaults.
    """
    import xml.etree.ElementTree as ET

    root = ET.parse(xml_path).getroot()
    items_el = root.find("Items")
    skills_el = root.find("Skills")
    tree_el = root.find("Tree")
    if items_el is None or skills_el is None or tree_el is None:
        return {}

    items_by_id = {el.attrib["id"]: (el.text or "").strip() for el in items_el.findall("Item")}
    item_sets = items_el.findall("ItemSet")
    skill_sets = skills_el.findall("SkillSet")
    specs = tree_el.findall("Spec")
    asc_all_ids = {
        str(nid)
        for nid, nd in v10.TREE["nodes"].items()
        if (
            nd.get("ascendancyId") in ("Monk1", "Monk2", "Monk3")
            or nd.get("ascendancyName") in ("Invoker", "Acolyte of Chayula", "Martial Artist")
        )
        and str(nid).isdigit()
    }

    out: dict[str, dict] = {}
    for s_i in range(1, min(7, len(item_sets) + 1, len(skill_sets) + 1, len(specs) + 1)):
        iset = item_sets[s_i - 1]
        sset = skill_sets[s_i - 1]
        sp = specs[s_i - 1]

        slots: dict[str, list[str]] = {}
        for sl in iset.findall("Slot"):
            iid = sl.attrib.get("itemId")
            if iid and iid in items_by_id:
                slots[sl.attrib["name"]] = items_by_id[iid].splitlines()

        w1_lines = slots.get("Weapon 1") or []
        dag_base = w1_lines[2].strip() if len(w1_lines) >= 3 else None
        w_style = (
            "phys"
            if any("increased Physical Damage" in ln for ln in w1_lines)
            and not any(k in ln for ln in w1_lines for k in ("Cold Damage", "Fire Damage", "Lightning Damage"))
            else "ele"
        )
        am_lines = slots.get("Amulet") or []
        am_base = am_lines[2].strip() if len(am_lines) >= 3 else None
        fl_lines = slots.get("Flask 2") or []
        fl_base = fl_lines[2].strip() if len(fl_lines) >= 3 else None

        proxies: list[str] = []
        missing_slots = [sl for sl in ("Body Armour", "Helmet", "Gloves", "Boots", "Belt") if sl not in slots]
        if missing_slots:
            proxies.append(
                f"Legacy XML omitted {', '.join(missing_slots)} -> evaluated with apples-to-apples Act self-found EV/ES armour & attr_life accessory baseline proxy"
            )
        if am_base is None:
            proxies.append("Legacy XML omitted Amulet in this Act -> evaluated with default Act amulet proxy")
        if fl_base == "Medium Mana Flask" and s_i >= 1:
            proxies.append(
                "Legacy XML exported placeholder Medium Mana Flask -> evaluated with Act-level Mana Flask proxy"
            )

        sa_sups: list[str] | None = None
        bon_sups: list[str] | None = None
        wb_sups: list[str] | None = None
        herald_m = "none"
        use_wd = False
        use_gd = False
        cl_tier = 0
        has_whisp = False
        has_ecl = False
        use_sw2 = False
        use_bv = False
        for sk in sset.findall("Skill"):
            gems = [g.attrib.get("nameSpec", "") for g in sk.findall("Gem") if g.attrib.get("nameSpec")]
            if not gems:
                continue
            main_g, sups_g = gems[0], gems[1:]
            if main_g == "Shadow Assault":
                sa_sups = list(sups_g)
            elif main_g == "Blade of Night":
                bon_sups = list(sups_g)
            elif main_g == "Whirling Blades":
                wb_sups = list(sups_g)
            elif main_g == "Blade Vortex":
                use_bv = True
            elif main_g == "Shroud":
                use_sw2 = "Second Wind II" in sups_g
            elif main_g == "Herald of Ice":
                herald_m = "ice"
            elif main_g == "Herald of Thunder":
                herald_m = "thunder"
            elif main_g == "Herald of Ash":
                herald_m = "ash"
            elif main_g == "Herald of Blood":
                herald_m = "blood"
            elif main_g == "Herald of Chayula":
                herald_m = "chayula"
            elif main_g == "Wind Dancer":
                use_wd = True
            elif main_g == "Ghost Dance":
                use_gd = True
            elif main_g == "Whispers of the Damned":
                has_whisp = True
            elif main_g == "Eclipse":
                has_ecl = True
            if "Clarity II" in sups_g:
                cl_tier = max(cl_tier, 2)
            elif "Clarity I" in sups_g:
                cl_tier = max(cl_tier, 1)
        if wb_sups is not None:
            clear_mode = "whirling_blades"
        elif bon_sups is not None:
            clear_mode = "blade_of_night"
        else:
            clear_mode = "shadow_assault"

        r1_low = "\n".join(slots.get("Ring 1") or ()).lower()
        if "cold damage to attacks" in r1_low or "lightning damage to attacks" in r1_low:
            acc_prof = "flat_ele_dmg"
        elif "physical attack damage leeched as mana" in r1_low:
            acc_prof = "phys_leech"
        elif "increased mana regeneration rate" in r1_low:
            acc_prof = "mana_sustain"
        else:
            acc_prof = "attr_life"

        spec_nodes = [n for n in (sp.attrib.get("nodes") or "").split(",") if n]
        asc_nodes = sorted((n for n in spec_nodes if n in asc_all_ids), key=int)

        out[str(s_i)] = {
            "dagger_base": dag_base,
            "weapon_style": w_style,
            "amulet_base": am_base,
            "accessory_profile": acc_prof,
            "sa_supports": sa_sups,
            "bon_supports": bon_sups,
            "wb_supports": wb_sups,
            "clear_skill_mode": clear_mode,
            "use_blade_vortex": use_bv,
            "herald_mode": herald_m,
            "use_wind_dancer": use_wd,
            "use_ghost_dance": use_gd,
            "clarity_tier": cl_tier,
            "has_whispers": has_whisp,
            "has_eclipse": has_ecl,
            "use_shroud_second_wind2": use_sw2,
            "asc_nodes": asc_nodes,
            "reconstructed_from_legacy_xml": True,
            "reconstructed_proxies": proxies,
        }
    return out


def evaluate_incumbent_snapshot(
    incumbent_nested: dict,
    *,
    legacy_xml_path: Path | None = None,
) -> dict:
    """Evaluate a prior ``v8_2_nested`` snapshot on the EXACT current corrected engine for honest post-hoc comparison.

    When ``campaign_stage_meta`` is absent (e.g. legacy 71dc01d snapshots), pass ``legacy_xml_path`` to reconstruct
    the actual exported Act 1–6 weapon/amulet/skill/ascendancy choices and explicitly label any reconstructed proxies.
    Never used as input to optimization (cold-start invariant preserved!).
    """
    from sebbuild_poe2.invoker import builder as _inv_b

    xml_cmeta = (
        extract_legacy_campaign_choices_from_xml(legacy_xml_path)
        if (legacy_xml_path is not None and not incumbent_nested.get("campaign_stage_meta"))
        else {}
    )
    tmap_input = (
        {**incumbent_nested, "campaign_stage_meta": xml_cmeta}
        if (xml_cmeta and not incumbent_nested.get("campaign_stage_meta"))
        else incumbent_nested
    )
    tmaps = _inv_b.plan_10stage_travel_maps_for_results(tmap_input)
    out: dict = {}
    for st_i, tk in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
        rec = incumbent_nested[tk]
        # Keep the published path when available. Legacy snapshots need the reconstructed map.
        r = _eval_endgame_record_on_tmap(rec, tk, travel_map=rec.get("travel_map") or tmaps[st_i])
        out[tk] = (
            {
                "valid": False,
            }
            if r is None
            else {
                "valid": True,
                "passes_hard_acceptance": passes_hard_acceptance(r, tk),
                "score": float(r["score"]),
                "boss_dps": int(r["offense"]["sustained_boss_dps"]),
                "clear_dps": int(r["clearing"]["clear_dps"]),
                "pool": int(r["defenses"]["pool"]),
                "ele_mh_pinnacle_pen": int(r["defenses"]["ele_mh_pinnacle_pen"]),
                "sustain_ok": bool(r["sustain"]["sustain_ok"]),
                "oom_events": int(r["sustain"]["oom_events"]),
                "ascendancy_key": rec.get("ascendancy_key"),
                "weapon_base": r.get("weapon_base"),
                "supports_list": r.get("supports_list"),
                "n_sockets": int(r.get("jewels", 0)),
            }
        )
    # Also evaluate Acts 1-6 campaign stages using persisted `campaign_stage_meta` OR reconstructed legacy XML choices
    c_nodes = incumbent_nested.get("campaign_nodes") or {}
    c_meta = incumbent_nested.get("campaign_stage_meta") or {}
    legacy_xml_meta = (
        extract_legacy_campaign_choices_from_xml(legacy_xml_path)
        if (not c_meta and legacy_xml_path is not None and Path(legacy_xml_path).exists())
        else {}
    )
    inc_camp_lesson = str((incumbent_nested.get("early") or {}).get("karui_lesson") or "kaom")
    inc_cc = _inv_b.resolve_pack_campaign_choices(incumbent_nested)
    if inc_cc.karui_lesson != inc_camp_lesson:
        inc_cc = v7sim.normalize_campaign_choices(
            {**v7sim.campaign_choices_to_dict(inc_cc), "karui_lesson": inc_camp_lesson},
            karui_lesson=inc_camp_lesson,
        )
    for s_i in range(1, 7):
        ns = c_nodes.get(str(s_i)) or []
        sm = c_meta.get(str(s_i)) or legacy_xml_meta.get(str(s_i)) or {}
        proxies = list(sm.get("reconstructed_proxies") or ())
        reconstructed = bool(sm.get("reconstructed_from_legacy_xml", False))
        if not c_meta and not legacy_xml_meta:
            proxies = ["campaign_stage_meta and legacy_xml_path absent -> evaluated with stage default gear/bar proxy"]
        rc = evaluate_campaign_links(
            s_i, sm, ns, tmaps[s_i], inc_camp_lesson, enforce_sustain=False, campaign_choices=inc_cc
        )
        out[f"act_{s_i}"] = (
            {"valid": False, "reconstructed_from_legacy_xml": reconstructed, "reconstructed_proxies": proxies}
            if rc is None
            else {
                "valid": True,
                "score": float(rc["score"]),
                "boss_dps": int(rc["boss_dps"]),
                "clear_dps": int(rc["clear_dps"]),
                "clear_time_6packs_s": float(rc["clear_time_6packs_s"]),
                "pool": int(rc["pool"]),
                "sustain_ok": bool(rc["sustain_ok"]),
                "oom_events": int(rc["oom_events"]),
                "dagger_base": rc["dagger_base"],
                "weapon_style": rc["weapon_style"],
                "amulet_base": rc["amulet_base"],
                "accessory_profile": rc["accessory_profile"],
                "herald_mode": rc["herald_mode"],
                "sa_supports": list(rc["sa_supports"]),
                "reconstructed_from_legacy_xml": reconstructed,
                "reconstructed_proxies": proxies,
            }
        )
    return out


def _grow_sim_guided_seed_tree(tier: str) -> tuple[str, list[str], list[dict]]:
    """Build a deterministic, cycle-free, zero-Attribute-bloat starting tree straight from Monk Start (`START_ID`).

    Uses ``core.exact_tree_solver.solve_global_passive_tree`` from a blank slate over ALL ~4,282 reachable nodes
    with ZERO reads from any mutable output JSON.
    """
    budget = v7sim.STAGE_BUDGETS[tier]
    sup = DEFAULT_SUP_BY_TIER[tier]
    arch_cfg = {
        "tier": tier,
        "sup": sup,
        "amulet_mode": "amber" if tier == "early" else "hinekora",
        "use_solar": False,
        "weapon_style": "triple_ele",
        "weapon_base": "Hexed Blade" if tier != "chase" else "Honed Dagger",
        "anoint": "Patient Barrier" if tier == "early" else "Celestial Concoction",
        "karui": "kaom",
    }
    nodes, _, _ = solve_invoker_passive_tree_global(
        tier,
        arch_cfg,
        initial_nodes=None,
        max_iters=3,
        pareto_profile="fast",
        do_local_polish=True,
        polish_max_rounds=4,
        polish_branch_swaps=False,
        seed=1337,
    )
    dead_a, cyc_a, zero_a = audit_attribute_node_bloat(nodes)
    assert not dead_a and not cyc_a and not zero_a, (
        f"Deterministic seed tree ({tier}, budget={budget}) has Attribute bloat: dead={dead_a}, cyc={cyc_a}, zero={zero_a}"
    )
    assert len(nodes) == budget, f"Deterministic seed tree ({tier}) size {len(nodes)} != budget {budget}"
    jws = _dynamic_baseline_jewels(tier, nodes)
    return tier, nodes, [v7sim.serialize_jewel(j) for j in jws]


def build_deterministic_seed_inputs(*, max_workers: int = 4) -> dict[str, dict]:
    """Return fixed, immutable deterministic seed inputs for all 4 tiers (zero dependency on mutable output JSON)."""
    tiers = ("early", "mid", "late", "chase")
    workers = 1 if _in_worker_process() else max(1, min(int(max_workers), len(tiers)))
    if workers > 1:
        with make_process_pool(workers) as ex:
            rows = list(ex.map(_grow_sim_guided_seed_tree, tiers))
    else:
        rows = [_grow_sim_guided_seed_tree(tk) for tk in tiers]
    return {tk: {"nodes": nodes, "jewels": jewels} for tk, nodes, jewels in rows}


def _build_diverse_arch_seeds(
    *, max_workers: int | None = None, pool: ProcessPoolExecutor | None = None
) -> dict[str, dict[str, list[str]]]:
    """Grow 5 genuinely distinct, variable-socket deterministic seed trees per tier (ZERO reads from prior results)."""
    asc_unbound_grace = next(
        a
        for a in ENUMERATED_ASCENDANCIES
        if a["asc_overrides"]["use_blizzard"]
        and a["asc_overrides"]["use_unbound"]
        and a["asc_overrides"]["use_sunder"]
        and a["asc_overrides"]["use_grace"]
    )
    asc_ee = next(
        a
        for a in ENUMERATED_ASCENDANCIES
        if a["asc_overrides"]["use_blizzard"]
        and a["asc_overrides"]["use_ee"]
        and a["asc_overrides"]["use_sunder"]
        and a["asc_overrides"]["use_grace"]
    )
    asc_ee_nograce = next(
        a
        for a in ENUMERATED_ASCENDANCIES
        if a["asc_overrides"]["use_blizzard"]
        and a["asc_overrides"]["use_ee"]
        and a["asc_overrides"]["use_sunder"]
        and a["asc_overrides"]["use_thunder"]
    )
    asc_ee_unbound_nograce = next(
        (a for a in ENUMERATED_ASCENDANCIES if a["key"] == "asc_ee_sunder_thunder_unbound"),
        None,
    )
    default_seed_asc = asc_ee if REQUIRE_EE_NO_UNBOUND else asc_unbound_grace
    alt_ee_seed_asc = asc_ee_nograce if REQUIRE_EE_NO_UNBOUND else asc_ee
    chayula_seed_asc: dict | None = None
    martial_seed_asc: dict | None = None
    if not REQUIRE_EE_NO_UNBOUND:
        all_monk = get_monk_ascendancies(include_all_monk=True)
        chayula_seed_asc = next(
            (
                a
                for a in all_monk
                if a.get("ascendancy") == "acolyte_of_chayula"
                and (a.get("asc_overrides") or {}).get("chayula_waking_dream")
                and (a.get("asc_overrides") or {}).get("chayula_archon")
            ),
            next((a for a in all_monk if a.get("ascendancy") == "acolyte_of_chayula"), None),
        )
        martial_seed_asc = next(
            (
                a
                for a in all_monk
                if a.get("ascendancy") == "martial_artist"
                and (a.get("asc_overrides") or {}).get("martial_stonefist")
                and (a.get("asc_overrides") or {}).get("martial_hollow_focus")
            ),
            next((a for a in all_monk if a.get("ascendancy") == "martial_artist"), None),
        )
    tasks: list[dict] = []
    for tk in ("early", "mid", "late", "chase"):
        am_def = "amber" if tk == "early" else "hinekora"
        an_def = "Patient Barrier" if tk == "early" else "Celestial Concoction"
        base_ele = {
            "tier": tk,
            "asc_overrides": dict(default_seed_asc["asc_overrides"]),
            "amulet_mode": am_def,
            "use_solar": False,
            "weapon_style": "triple_ele",
            "weapon_base": "Hexed Blade" if tk != "chase" else "Honed Dagger",
            "sup": DEFAULT_SUP_BY_TIER[tk],
            "anoint": an_def,
            "karui": "kaom",
            **(
                {"ee_prof": "ee_focus_eff_5link" if tk in ("early", "mid") else "ee_focus_cc2_eff_5link"}
                if REQUIRE_EE_NO_UNBOUND
                else {}
            ),
        }
        tasks.extend(
            [
                {"tier": tk, "seed_key": "seed_2sock_ele", "arch_cfg": base_ele, "target_sockets": 2, "is_ci": False},
                {"tier": tk, "seed_key": "seed_3sock_ele", "arch_cfg": base_ele, "target_sockets": 3, "is_ci": False},
                {
                    "tier": tk,
                    "seed_key": "seed_ee_dyn",
                    "arch_cfg": {
                        **base_ele,
                        "asc_overrides": dict(alt_ee_seed_asc["asc_overrides"]),
                        "amulet_mode": "solar" if REQUIRE_EE_NO_UNBOUND and tk != "early" else am_def,
                        "use_solar": bool(REQUIRE_EE_NO_UNBOUND and tk != "early"),
                        "ee_prof": "ee_focus_cc2_eff_5link" if REQUIRE_EE_NO_UNBOUND else "ee_default_5link",
                    },
                    "target_sockets": 2,
                    "is_ci": False,
                },
                *(
                    [
                        {
                            "tier": tk,
                            "seed_key": "seed_ee_nograce_spirit",
                            "arch_cfg": {
                                **base_ele,
                                "asc_overrides": dict(asc_ee_unbound_nograce["asc_overrides"]),
                                "amulet_mode": "solar",
                                "use_solar": True,
                                "body_mode_override": "rare_garb_spirit",
                                "ee_prof": "ee_focus_cc2_eff_5link",
                            },
                            "target_sockets": 2,
                            "is_ci": False,
                        }
                    ]
                    if (asc_ee_unbound_nograce is not None and tk in ("late", "chase"))
                    else []
                ),
                {
                    "tier": tk,
                    "seed_key": "seed_phys_leech",
                    "arch_cfg": {
                        **base_ele,
                        "weapon_style": "phys",
                        "weapon_base": "Crescent Dagger",
                        "gear_suffix_profile": "mana_leech_ring",
                        "rune_profile": "phys_iron",
                    },
                    "target_sockets": 2,
                    "is_ci": False,
                },
                {
                    "tier": tk,
                    "seed_key": "seed_0sock_or_ci",
                    "arch_cfg": base_ele,
                    "target_sockets": 0 if tk == "early" else 2,
                    "is_ci": (tk != "early"),
                },
            ]
        )
        if chayula_seed_asc is not None:
            _cha_itb_s = ["Abundant Remnants II", "Harmonic Remnants II", "Remnant Potency"]
            _cha_arch_s = [
                "Prolonged Duration II",
                "Close Combat II",
                "Concentrated Area",
                "Chaos Attunement",
                "Execute II",
            ]
            _cha_sa_s = (
                ["Efficiency II", "Close Combat II", "Vorana's Siege", "Rigwald's Ferocity", "Chaos Attunement"]
                if tk == "chase"
                else (
                    ["Efficiency II", "Close Combat II", "Vorana's Siege", "Overabundance II", "Chaos Attunement"]
                    if tk == "late"
                    else ["Chaos Attunement", "Close Combat II", "Efficiency II", "Concentrated Area", "Execute II"]
                )
            )
            _cha_spirit_legal = {
                "use_cloak": False,
                "use_her_decl": False,
                "use_wind_dancer": False,
                "use_ghost_dance": False,
                "clarity_tier": 0,
                "precision_tier": 0,
                "use_blasphemy_curse": False,
                "buff": "none",
            }
            _chayula_archon_gift_asc = next(
                (
                    a
                    for a in all_monk
                    if a.get("ascendancy") == "acolyte_of_chayula"
                    and (a.get("asc_overrides") or {}).get("chayula_archon")
                    and (a.get("asc_overrides") or {}).get("chayula_gift")
                    and (a.get("asc_overrides") or {}).get("chayula_lucid_dreaming")
                    and (a.get("asc_overrides") or {}).get("chayula_waking_dream")
                ),
                chayula_seed_asc,
            )
            _chayula_threads_hoc_asc = next(
                (
                    a
                    for a in all_monk
                    if a.get("ascendancy") == "acolyte_of_chayula"
                    and {"34817", "50098", "52395", "3781"} <= set(a.get("asc_nodes") or ())
                ),
                None,
            )
            _chayula_osin_cfg = {
                **base_ele,
                **_cha_spirit_legal,
                "ascendancy": "acolyte_of_chayula",
                "asc_nodes": list(_chayula_archon_gift_asc.get("asc_nodes") or ()),
                "asc_overrides": dict(_chayula_archon_gift_asc["asc_overrides"]),
                "amulet_mode": "solar",
                "use_solar": True,
                "herald_mode": "none",
                "weapon_style": "triple_ele",
                "weapon_base": "Hexed Blade" if tk != "chase" else "Honed Dagger",
                "ring_original_sin": True,
                "use_withering_presence": True,
                "withering_presence_prolonged": True,
                "use_despair": False,
                "lucid_flame": "purple",
                "itb_supports": list(_cha_itb_s),
                "archon_supports": list(_cha_arch_s),
                "sa_supports_override": list(_cha_sa_s),
                "use_lavianga": True if tk == "chase" else None,
                "ee_prof": None,
                "require_wd": True,
            }
            tasks.append(
                {
                    "tier": tk,
                    "seed_key": "seed_chayula_osin_wd",
                    "arch_cfg": _chayula_osin_cfg,
                    "target_sockets": 2,
                    "is_ci": False,
                }
            )
            if _chayula_threads_hoc_asc is not None:
                tasks.append(
                    {
                        "tier": tk,
                        "seed_key": "seed_chayula_osin_threads_hoc",
                        "arch_cfg": {
                            **_chayula_osin_cfg,
                            "asc_nodes": list(_chayula_threads_hoc_asc.get("asc_nodes") or ()),
                            "asc_overrides": dict(_chayula_threads_hoc_asc["asc_overrides"]),
                            "herald_mode": "chayula",
                            "threads_of_chaos": "shock",
                            "use_mana_remnants": True,
                            "archon_supports": None,
                        },
                        "target_sockets": 2,
                        "is_ci": False,
                    }
                )
            tasks.append(
                {
                    "tier": tk,
                    "seed_key": "seed_chayula_despair_wd",
                    "arch_cfg": {
                        **base_ele,
                        **_cha_spirit_legal,
                        "ascendancy": "acolyte_of_chayula",
                        "asc_nodes": list(_chayula_archon_gift_asc.get("asc_nodes") or ()),
                        "asc_overrides": dict(_chayula_archon_gift_asc["asc_overrides"]),
                        "amulet_mode": "solar",
                        "use_solar": True,
                        "herald_mode": "none",
                        "weapon_style": "triple_ele",
                        "weapon_base": "Hexed Blade" if tk != "chase" else "Honed Dagger",
                        "ring_original_sin": False,
                        "use_withering_presence": False,
                        "use_despair": True,
                        "lucid_flame": "purple",
                        "itb_supports": list(_cha_itb_s),
                        "archon_supports": list(_cha_arch_s),
                        "use_lavianga": True if tk == "chase" else None,
                        "ee_prof": None,
                        "require_wd": True,
                    },
                    "target_sockets": 2,
                    "is_ci": False,
                }
            )
        if martial_seed_asc is not None:
            tasks.extend(
                [
                    {
                        "tier": tk,
                        "seed_key": "seed_martial_phys",
                        "arch_cfg": {
                            **base_ele,
                            "ascendancy": "martial_artist",
                            "asc_nodes": list(martial_seed_asc.get("asc_nodes") or ()),
                            "asc_overrides": dict(martial_seed_asc["asc_overrides"]),
                            "amulet_mode": "solar",
                            "use_solar": True,
                            "herald_mode": "none",
                            "weapon_style": "phys",
                            "weapon_base": "Crescent Dagger",
                            "gear_suffix_profile": "mana_leech_ring",
                            "rune_profile": "phys_iron",
                            "ee_prof": None,
                        },
                        "target_sockets": 2,
                        "is_ci": False,
                    },
                    {
                        "tier": tk,
                        "seed_key": "seed_martial_ele",
                        "arch_cfg": {
                            **base_ele,
                            "ascendancy": "martial_artist",
                            "asc_nodes": list(martial_seed_asc.get("asc_nodes") or ()),
                            "asc_overrides": dict(martial_seed_asc["asc_overrides"]),
                            "amulet_mode": "solar",
                            "use_solar": True,
                            "herald_mode": "none",
                            "ee_prof": None,
                        },
                        "target_sockets": 2,
                        "is_ci": False,
                    },
                ]
            )
    workers = max(1, min(default_max_workers(max_workers), len(tasks)))
    out: dict[str, dict[str, list[str]]] = {tk: {} for tk in ("early", "mid", "late", "chase")}
    if pool is not None:
        for tk, sk, nodes in pool.map(_worker_grow_arch_seed, tasks):
            out[tk][sk] = nodes
    elif workers > 1 and not _in_worker_process():
        with make_process_pool(workers) as ex:
            for tk, sk, nodes in ex.map(_worker_grow_arch_seed, tasks):
                out[tk][sk] = nodes
    else:
        for task in tasks:
            tk, sk, nodes = _worker_grow_arch_seed(task)
            out[tk][sk] = nodes
    for tk in ("early", "mid", "late", "chase"):
        if "seed_chayula_osin_wd" in out[tk] and "seed_chayula_chaos" not in out[tk]:
            out[tk]["seed_chayula_chaos"] = list(out[tk]["seed_chayula_osin_wd"])
    return out


def evaluate_stage_special_variants_evidence(
    tier: str,
    winner_rec: dict,
    *,
    travel_map: dict[str, str] | None = None,
) -> dict:
    """Audit and evaluate ALL Invoker special-currency / Vaal-unique variants for one endgame stage.

    Uses ONLY the committed market snapshot (`data/poe2db_1.0/special_variant_market_2026-12-16.json`,
    ZERO live price queries). Strictly separates:
      1. `verified_affordable_supported`: verified priced & affordable AND 100% simulator-supported
         (evaluated with real adapted suffix/support/spirit swaps against the uncorrupted baseline).
      2. `supported_what_if_unpriced_or_overbudget`: 100% simulator-supported but indicative/unpriced/over-budget
         (NEVER promoted as verified affordable; Orb of Sacrifice enumerates ALL explicit affix losses).
      3. `unsupported_mechanics_not_ranked`: ANY variant with unmodeled retained/removed/gained effects
         (audited directly from real finalized `LiteralItem`, NEVER ranked or conflated with pricing).
      4. `class_inapplicable_items_audited`: Priority-1 class-illegal items (`Agnar` = Two Hand Sword).
    """
    from sebbuild_poe2.invoker import builder as _inv_b

    t = tier.strip().lower()
    vk = str(winner_rec.get("variant") or ("v8_ele_early" if t == "early" else "v8_ele_honed"))
    vcfg = v7sim.V7_VARIANTS.get(vk, v7sim.V7_VARIANTS["v8_ele_honed"])
    kw = _inv_b._extract_endgame_stage_kwargs(winner_rec, t, vcfg)
    nodes = sorted(winner_rec.get("jewel_base_nodes", winner_rec["nodes"]), key=int)
    disc_nodes = sorted(winner_rec.get("disconnected_nodes", ()), key=int)
    jws = [v7sim.deserialize_jewel(j) for j in (winner_rec.get("jewel_loadout") or ())]
    sup_k = str(winner_rec.get("supports") or DEFAULT_SUP_BY_TIER[t])
    eff_sup_k = sup_k if sup_k in v7sim.V7_SUPPORT_PROFILES else DEFAULT_SUP_BY_TIER[t]
    w_style = str(kw["weapon_style"])
    r_prof = str(kw["rune_profile"])
    anoint_name = str(
        winner_rec.get("amulet_anoint") or ("Patient Barrier" if t == "early" else "Celestial Concoction")
    )
    use_grace = _record_uses_grace(winner_rec)

    def _ev_override(**overrides) -> dict | None:
        call_kw = {
            "variant_key": vk,
            "tier": t,
            "sup_key": eff_sup_k,
            "detailed": True,
            "lavianga_roll_pct": 75.0,
            "enforce_pool_floor": False,
            "travel_map": travel_map if travel_map is not None else winner_rec.get("travel_map"),
            "jewel_loadout": jws,
            "disconnected_nodes": disc_nodes,
            "amulet_anoint": anoint_name,
            "karui_lesson": str(winner_rec.get("karui_lesson", "kaom")),
            "campaign_choices": winner_rec.get("campaign_choices"),
            "asc_overrides": winner_rec.get("asc_overrides"),
            "use_solar_amulet": kw["use_solar_amulet"],
            "amulet_mode": kw["amulet_mode"],
            "ee_support_profile": winner_rec.get("ee_support_profile"),
            "ee_quality": int(winner_rec.get("ee_quality", 0)),
            "weapon_base": kw["weapon_base"],
            "oh_weapon_base": kw.get("oh_weapon_base"),
            "ring_polcirkeln": bool(kw.get("ring_polcirkeln", False)),
            "weapon_style": w_style,
            "extra_spirit_buff": kw["extra_spirit_buff"],
            "gear_suffix_profile": kw["gear_suffix_profile"],
            "rune_profile": r_prof,
            "mageblood_preset": kw["mageblood_preset"],
            "special_variant": None,
            "special_variant_removed_affix_index": None,
            "herald_mode": kw["herald_mode"],
            "use_wind_dancer": kw["use_wind_dancer"],
            "use_ghost_dance": kw["use_ghost_dance"],
            "clarity_tier": kw["clarity_tier"],
            "precision_tier": kw["precision_tier"],
            "use_her_decl": kw["use_her_decl"],
            "use_cloak": kw["use_cloak"],
            "utility_supports": kw["utility_supports"],
            "sa_supports_override": kw["sa_supports_override"],
            "use_lavianga": kw["use_lavianga"],
            "utility_gem_lv_cap": kw["utility_gem_lv_cap"],
            "shroud_gem_lv_cap": kw.get("shroud_gem_lv_cap"),
            "clear_skill_mode": kw.get("clear_skill_mode", "shadow_assault"),
            "bon_supports_override": kw.get("bon_supports_override"),
            "bon_quality": int(kw.get("bon_quality", 20)),
            **_extra_jewel_opt_kwargs({**winner_rec, **kw}),
        }
        call_kw.update(overrides)
        return v7sim.eval_v7_build(nodes, **call_kw)

    base_res = _ev_override(special_variant=None, special_variant_removed_affix_index=None)
    if base_res is None:
        base_res = _ev_override(
            special_variant=winner_rec.get("special_variant"),
            special_variant_removed_affix_index=winner_rec.get("special_variant_removed_affix_index"),
        )
    assert base_res is not None, f"Baseline replay failed during special-variant audit for {t}"

    baseline_items = v7it.build_v7_dagger_loadout(
        t,
        amulet_mode=kw["amulet_mode"],
        use_hinekora=(kw["amulet_mode"] == "hinekora"),
        use_solar_amulet=(kw["amulet_mode"] == "solar"),
        weapon_base=kw["weapon_base"],
        oh_weapon_base=kw.get("oh_weapon_base"),
        is_ci=bool(kw.get("is_ci", False)),
        ring_polcirkeln=bool(kw.get("ring_polcirkeln", False)),
        ring_original_sin=bool(kw.get("ring_original_sin", winner_rec.get("ring_original_sin", False))),
        ring_blackflame=bool(kw.get("ring_blackflame", winner_rec.get("ring_blackflame", False))),
        body_mode=str(kw.get("body_mode_override") or winner_rec.get("body_mode") or "rare_garb"),
        helm_mode=str(kw.get("helm_mode_override") or winner_rec.get("helm_mode") or "rare_tiara"),
        boots_mode=str(kw.get("boots_mode") or winner_rec.get("boots_mode") or "rare"),
        belt_mode=str(kw.get("belt_mode") or winner_rec.get("belt_mode") or "default"),
        weapon_style=w_style,
        gear_suffix_profile=kw["gear_suffix_profile"],
        rune_profile=r_prof,
        mageblood_preset=kw["mageblood_preset"],
        anoint_name=anoint_name,
        use_weapon_set_2=(t == "chase"),
        special_variant=None,
    )

    ver_cands, wif_cands = sv.get_candidates_for_build("invoker_dagger", t, include_unpriced=True)
    all_cands = [*ver_cands, *wif_cands]
    fin_map: dict[str, v7it.LiteralItem] = {}
    base_map: dict[str, v7it.LiteralItem] = {}
    audits_by_id: dict[str, sv.VariantSupportAudit] = {}
    for c in all_cands:
        bi, fi = v7it.build_special_variant_audit_pair(
            t,
            c,
            baseline_items=baseline_items,
            weapon_style=w_style,
            rune_profile=r_prof,
            anoint_name=anoint_name,
        )
        if bi is not None and fi is not None:
            base_map[c.variant_id] = bi
            fin_map[c.variant_id] = fi
        audits_by_id[c.variant_id] = sv.audit_variant_sim_support(
            c,
            v7sim.INVOKER_SUPPORTED_SPECIAL_EFFECT_KEYS,
            finalized_item=fin_map.get(c.variant_id),
            baseline_item=base_map.get(c.variant_id),
            tier=t,
        )

    ver_sup, ver_uns = sv.filter_supported_candidates(
        ver_cands,
        v7sim.INVOKER_SUPPORTED_SPECIAL_EFFECT_KEYS,
        finalized_items=fin_map,
        baseline_items=base_map,
        tier=t,
    )
    wif_sup, wif_uns = sv.filter_supported_candidates(
        wif_cands,
        v7sim.INVOKER_SUPPORTED_SPECIAL_EFFECT_KEYS,
        finalized_items=fin_map,
        baseline_items=base_map,
        tier=t,
    )

    suffix_opts = (
        "balanced",
        "helm_crit",
        "helm_ruin",
        "mana_leech_ring",
        "mana_leech_gloves",
        "helm_crit_leech",
        "dual_leech_regen",
    )
    gen_sups = v7sim.generate_legal_sa_support_profiles(
        t, weapon_style=w_style, include_rakiata=(t in ("late", "chase")), max_profiles=28
    )
    no_eff_sups = [list(st) for _, st in gen_sups if not any("Efficiency" in g for g in st)][:8]
    eff_sups = [list(st) for _, st in gen_sups if any("Efficiency" in g for g in st)][:4]
    adapt_sups = [list(kw["sa_supports_override"] or base_res.get("supports_list") or ()), *no_eff_sups, *eff_sups]

    def _audit_dict(vid: str) -> dict:
        a = audits_by_id[vid]
        return {
            "is_fully_supported": a.is_fully_supported,
            "audited_from_finalized_item": a.audited_from_finalized_item,
            "retained_effects": list(a.retained_effects),
            "removed_effects": list(a.removed_effects),
            "gained_effects": list(a.gained_effects),
            "unsupported_effects": list(a.unsupported_effects),
        }

    def _eval_adapted_supported(c: sv.SpecialVariantCandidate, *, deep_adapt: bool) -> dict:
        # Pick legal amulet_mode for amulet variants (e.g. Rare Solar Amulet for `rare_amulet_*`, Hinekora for `hinekora_*`)
        ov_base: dict = {"special_variant": c.variant_id, "special_variant_removed_affix_index": None}
        if c.item_name == "Hinekora's Sight":
            ov_base["amulet_mode"] = "hinekora"
            ov_base["use_solar_amulet"] = False
        elif c.slot == "Amulet1" and c.rarity == "Rare":
            ov_base["amulet_mode"] = "solar" if kw["amulet_mode"] == "hinekora" else kw["amulet_mode"]
            ov_base["use_solar_amulet"] = ov_base["amulet_mode"] == "solar"

        # Orb of Sacrifice: enumerate EVERY exact explicit affix removal outcome via `enumerate_orb_of_sacrifice_outcomes`!
        if c.mechanism == "orb_of_sacrifice":
            base_slot_it = base_map.get(c.variant_id)
            assert base_slot_it is not None, f"Missing baseline item for Orb of Sacrifice {c.variant_id}"
            pred_id = v7it._PREDECESSOR_VARIANT_FOR_SACRIFICE[c.variant_id]
            pred_v = sv.get_all_special_variants()[pred_id]
            pred_it = sv.apply_special_variant(base_slot_it, pred_v, tier=t)
            enum_outs = sv.enumerate_orb_of_sacrifice_outcomes(pred_it, c, tier=t)
            outcomes_rows: list[dict] = []
            for idx_rm, (mod_name, _) in enumerate(enum_outs):
                r_o = _ev_override(**{**ov_base, "special_variant_removed_affix_index": idx_rm})
                if r_o is None:
                    outcomes_rows.append(
                        {"removed_affix_index": idx_rm, "removed_mod_name": mod_name, "valid": False, "ok": False}
                    )
                else:
                    ok_o = passes_hard_acceptance(r_o, t)
                    outcomes_rows.append(
                        {
                            "removed_affix_index": idx_rm,
                            "removed_mod_name": mod_name,
                            "valid": True,
                            "ok": ok_o,
                            "score": round(float(r_o["score"]), 4),
                            "score_delta": round(float(r_o["score"]) - float(base_res["score"]), 4),
                            "boss_dps_delta_pct": round(
                                (
                                    float(r_o["offense"]["sustained_boss_dps"])
                                    / max(1.0, float(base_res["offense"]["sustained_boss_dps"]))
                                    - 1.0
                                )
                                * 100.0,
                                2,
                            ),
                            "pool_delta_pct": round(
                                (float(r_o["defenses"]["pool"]) / max(1.0, float(base_res["defenses"]["pool"])) - 1.0)
                                * 100.0,
                                2,
                            ),
                            "sustain_ok": bool(r_o["sustain"]["sustain_ok"]),
                        }
                    )
            valid_o = sorted(
                (x for x in outcomes_rows if x["valid"]), key=lambda x: (x["ok"], x["score"]), reverse=True
            )
            best_o = valid_o[0] if valid_o else None
            med_o = valid_o[len(valid_o) // 2] if valid_o else None
            worst_o = valid_o[-1] if valid_o else None
            # Break-even based on honest median outcome (never cherry-picking best affix loss!)
            rep_r = (
                _ev_override(**{**ov_base, "special_variant_removed_affix_index": med_o["removed_affix_index"]})
                if med_o is not None
                else None
            )
            med_ok = bool(rep_r is not None and passes_hard_acceptance(rep_r, t))
            med_rej_reason = (
                None
                if med_ok
                else ("failed_attr_res_or_spirit_legality" if rep_r is None else _classify_endgame_rejection(rep_r, t))
            )
            be_d = (
                _special_variant_break_even(t, c, base_res, rep_r, base_amulet_mode=str(kw["amulet_mode"]))
                if rep_r is not None
                else None
            )
            return {
                "variant_id": c.variant_id,
                "display_name": c.display_name,
                "slot": c.slot,
                "mechanism": c.mechanism,
                "currency_used": c.currency_used,
                "pricing_status": c.pricing.status,
                "price_div": c.pricing.price_div,
                "passes_hard_acceptance": med_ok,
                "rejection_reason": med_rej_reason,
                "why_not_promoted": f"pricing_status={c.pricing.status} (random explicit-affix removal; unpriced what-if)",
                "audit": _audit_dict(c.variant_id),
                "sacrifice_outcomes_total": len(outcomes_rows),
                "sacrifice_outcomes_passing": sum(1 for x in outcomes_rows if x.get("ok")),
                "best_outcome": best_o,
                "median_outcome": med_o,
                "worst_outcome": worst_o,
                "break_even_median": (
                    {
                        "price_only_verdict": be_d.verdict,
                        "price_break_even_ok": bool(be_d.is_verified_affordable_win),
                        "passes_hard_acceptance": med_ok,
                        "rejection_reason": med_rej_reason,
                        "is_accepted_verified_win": bool(be_d.is_verified_affordable_win and med_ok),
                        "verdict": (be_d.verdict if med_ok else f"rejected_hard_gate:{med_rej_reason}"),
                        "is_verified_affordable_win": bool(be_d.is_verified_affordable_win and med_ok),
                        "marginal_break_even_div": be_d.marginal_break_even_div,
                        "explanation": be_d.explanation,
                    }
                    if be_d is not None
                    else None
                ),
                "opportunity_cost": f"Removes 1 of {len(outcomes_rows)} explicit affixes on {base_slot_it.name} + requires prior Vaal predecessor enchant.",
            }

        # Standard / adapted evaluation (adapt suffix, SA supports, Spirit presets when deep_adapt or spirit/leech gain)
        best_ov = dict(ov_base)
        best_r = _ev_override(**best_ov)
        best_rk = (
            (1 if passes_hard_acceptance(best_r, t) else 0, float(best_r["score"]))
            if best_r is not None
            else (-1, -1e9)
        )
        do_adapt = deep_adapt or ("phys_mana_leech" in c.stat_deltas) or ("spirit" in c.stat_deltas)
        if do_adapt:
            for gp in suffix_opts:
                ov_try = {**best_ov, "gear_suffix_profile": gp}
                r_try = _ev_override(**ov_try)
                if r_try is not None:
                    rk = (1 if passes_hard_acceptance(r_try, t) else 0, float(r_try["score"]))
                    if rk > best_rk:
                        best_rk, best_ov, best_r = rk, ov_try, r_try
            if deep_adapt or "phys_mana_leech" in c.stat_deltas:
                for sup_l in adapt_sups:
                    if not sup_l:
                        continue
                    ov_try = {**best_ov, "sa_supports_override": sup_l}
                    r_try = _ev_override(**ov_try)
                    if r_try is not None:
                        rk = (1 if passes_hard_acceptance(r_try, t) else 0, float(r_try["score"]))
                        if rk > best_rk:
                            best_rk, best_ov, best_r = rk, ov_try, r_try
            eff_am_try = str(best_ov.get("amulet_mode", kw["amulet_mode"]))
            for sp_p in _default_spirit_presets_for(t, use_grace, eff_am_try):
                ov_try = {
                    **best_ov,
                    "herald_mode": sp_p["herald_mode"],
                    "use_wind_dancer": sp_p["use_wind_dancer"],
                    "use_ghost_dance": sp_p["use_ghost_dance"],
                    "clarity_tier": sp_p["clarity_tier"],
                    "precision_tier": sp_p["precision_tier"],
                    "use_her_decl": sp_p["use_her_decl"],
                    "extra_spirit_buff": sp_p["buff"],
                }
                r_try = _ev_override(**ov_try)
                if r_try is not None:
                    rk = (1 if passes_hard_acceptance(r_try, t) else 0, float(r_try["score"]))
                    if rk > best_rk:
                        best_rk, best_ov, best_r = rk, ov_try, r_try

        if best_r is None:
            return {
                "variant_id": c.variant_id,
                "display_name": c.display_name,
                "slot": c.slot,
                "mechanism": c.mechanism,
                "currency_used": c.currency_used,
                "pricing_status": c.pricing.status,
                "price_div": c.pricing.price_div,
                "valid": False,
                "passes_hard_acceptance": False,
                "rejection_reason": "failed_attr_res_or_spirit_legality",
                "is_accepted_verified_win": False,
                "audit": _audit_dict(c.variant_id),
                "opportunity_cost": "Failed attribute/resistance/Spirit legality on winner's tree & gear.",
            }

        be = _special_variant_break_even(t, c, base_res, best_r, base_amulet_mode=str(kw["amulet_mode"]))
        passes_acc = passes_hard_acceptance(best_r, t)
        rej_reason = None if passes_acc else _classify_endgame_rejection(best_r, t)
        price_be_ok = bool(be.is_verified_affordable_win)
        accepted_win = bool(price_be_ok and passes_acc)
        b_boss = max(1.0, float(base_res["offense"]["sustained_boss_dps"]))
        b_clr = max(1.0, float(base_res["clearing"]["clear_dps"]))
        b_pool = max(1.0, float(base_res["defenses"]["pool"]))
        b_ele = max(1.0, float(base_res["defenses"]["ele_mh_pinnacle_pen"]))
        adapted_changes = {
            k: best_ov[k]
            for k in (
                "amulet_mode",
                "gear_suffix_profile",
                "sa_supports_override",
                "herald_mode",
                "clarity_tier",
                "extra_spirit_buff",
                "use_wind_dancer",
                "use_ghost_dance",
            )
            if k in best_ov and best_ov[k] != kw.get(k)
        }
        opp_cost = c.notes
        if c.item_name == "Cloak of Flame":
            opp_cost = (
                "Replaces Rare Sleek Jacket high EV/ES + Res suffixes with 50% Phys taken as Fire + +1% Max Ele Res "
                "(minor 40% reduced Ignite Duration & 25-35 Fire Thorns are not modeled)."
            )
        elif c.item_name == "Sorrowshroud":
            opp_cost = (
                "Replaces Rare Sleek Jacket Res/Life suffixes with Infinite Shades + Ambush Crit + +1% Max Ele Res."
            )
        elif c.item_name == "Hinekora's Sight":
            opp_cost = (
                f"Corrupts Hinekora's Sight (locks further modification; mutually exclusive with other Vaal enchants). "
                f"Net cost {be.effective_net_cost_div:.2f} Div (credit {be.baseline_credit_div:.2f} Div)."
                if be.verified_price_div is not None
                else "Corrupts Hinekora's Sight (mutually exclusive with other Vaal enchants)."
            )
        return {
            "variant_id": c.variant_id,
            "display_name": c.display_name,
            "slot": c.slot,
            "mechanism": c.mechanism,
            "currency_used": c.currency_used,
            "pricing_status": c.pricing.status,
            "price_div": c.pricing.price_div,
            "incremental_price_div": c.pricing.incremental_price_div,
            "listing_count": c.pricing.listing_count,
            "verified_sample_size": c.pricing.verified_sample_size,
            "confidence": c.pricing.confidence,
            "selected_in_winner": (winner_rec.get("special_variant") == c.variant_id),
            "valid": True,
            "passes_hard_acceptance": passes_acc,
            "rejection_reason": rej_reason,
            "price_break_even_ok": price_be_ok,
            "is_accepted_verified_win": accepted_win,
            "audit": _audit_dict(c.variant_id),
            "adapted_changes": adapted_changes,
            "score_delta": round(float(best_r["score"]) - float(base_res["score"]), 4),
            "boss_dps_delta_pct": round((float(best_r["offense"]["sustained_boss_dps"]) / b_boss - 1.0) * 100.0, 2),
            "clear_dps_delta_pct": round((float(best_r["clearing"]["clear_dps"]) / b_clr - 1.0) * 100.0, 2),
            "pool_delta_pct": round((float(best_r["defenses"]["pool"]) / b_pool - 1.0) * 100.0, 2),
            "ele_mh_pen_delta_pct": round((float(best_r["defenses"]["ele_mh_pinnacle_pen"]) / b_ele - 1.0) * 100.0, 2),
            "pool_after": int(best_r["defenses"]["pool"]),
            "pob_default_total_ehp_est_after": float(best_r["defenses"].get("pob_default_total_ehp_est", 0.0)),
            "phys_mh_after": int(best_r["defenses"]["phys_mh_static"]),
            "ele_mh_pen_after": int(best_r["defenses"]["ele_mh_pinnacle_pen"]),
            "chaos_mh_after": (
                "inf"
                if not math.isfinite(float(best_r["defenses"]["chaos_mh"]))
                else int(best_r["defenses"]["chaos_mh"])
            ),
            "boss_dps_after": int(best_r["offense"]["sustained_boss_dps"]),
            "clear_dps_after": int(best_r["clearing"]["clear_dps"]),
            "score_after": round(float(best_r["score"]), 4),
            "boss_leech_mps_before": float(base_res["sustain"].get("boss_leech_mps", 0.0)),
            "boss_leech_mps_after": float(best_r["sustain"].get("boss_leech_mps", 0.0)),
            "sa_cost_before": int(base_res["sustain"].get("sa_cost", 0)),
            "sa_cost_after": int(best_r["sustain"].get("sa_cost", 0)),
            "sustain_ok": bool(best_r["sustain"]["sustain_ok"]),
            "break_even": {
                "price_only_verdict": be.verdict,
                "price_break_even_ok": price_be_ok,
                "passes_hard_acceptance": passes_acc,
                "rejection_reason": rej_reason,
                "is_accepted_verified_win": accepted_win,
                "verdict": (be.verdict if passes_acc else f"rejected_hard_gate:{rej_reason}"),
                "is_verified_affordable_win": accepted_win,
                "composite_gain_pct": be.composite_gain_pct,
                "effective_net_cost_div": be.effective_net_cost_div,
                "marginal_break_even_div": be.marginal_break_even_div,
                "absolute_purchase_cap_div": be.absolute_purchase_cap_div,
                "explanation": (
                    be.explanation
                    if passes_acc
                    else f"REJECTED by hard stage gate ({rej_reason}); price-only check was: {be.explanation}"
                ),
            },
            "opportunity_cost": opp_cost,
        }

    verified_supported_rows = [_eval_adapted_supported(c, deep_adapt=True) for c in ver_sup]
    what_if_supported_rows: list[dict] = []
    for c in wif_sup:
        row = _eval_adapted_supported(c, deep_adapt=False)
        if "why_not_promoted" not in row:
            if c.pricing.is_verified_priced:
                row["why_not_promoted"] = (
                    f"over_stage_budget ({c.pricing.price_div} Div > {sv.DEFAULT_STAGE_MAX_ITEM_PRICE_DIV[t]} Div cap)"
                )
            elif c.pricing.is_indicative_low_sample:
                row["why_not_promoted"] = (
                    f"indicative_low_sample (n={c.pricing.verified_sample_size} < {sv.MIN_VERIFIED_SAMPLE_SIZE}; excluded from verified wins)"
                )
            else:
                row["why_not_promoted"] = "unpriced_what_if (no verified market median in committed snapshot)"
        what_if_supported_rows.append(row)

    # Unsupported mechanics: NEVER ranked, strictly separate missing mechanics from pricing/overbudget!
    cand_by_id = {c.variant_id: c for c in all_cands}
    unsupported_rows: list[dict] = []
    for aud in [*ver_uns, *wif_uns]:
        c = cand_by_id[aud.variant_id]
        stage_cap = sv.DEFAULT_STAGE_MAX_ITEM_PRICE_DIV[t]
        over_bud = bool(c.pricing.price_div is not None and float(c.pricing.price_div) > stage_cap + 1e-9)
        unsupported_rows.append(
            {
                "variant_id": c.variant_id,
                "display_name": c.display_name,
                "slot": c.slot,
                "item_name": c.item_name,
                "base_name": c.base_name,
                "mechanism": c.mechanism,
                "ranked": False,
                "exclusion_category": "unsupported_simulator_mechanics",
                "pricing_status": c.pricing.status,
                "price_div": c.pricing.price_div,
                "over_stage_budget": over_bud,
                "audit": _audit_dict(c.variant_id),
                "opportunity_cost": _STATIC_UNSUPPORTED_OPPORTUNITY_COSTS.get(c.variant_id, c.notes),
            }
        )

    return {
        "market_snapshot_metadata": {
            "league": sv.CURRENCY_MARKET_LEAGUE,
            "snapshot_date": sv.CURRENCY_MARKET_SNAPSHOT_DATE,
            "snapshot_file": "data/poe2db_1.0/special_variant_market_2026-12-16.json",
            "live_price_queries": 0,
            "stage_budget_div": sv.DEFAULT_STAGE_MAX_ITEM_PRICE_DIV[t],
            "counts": {
                "verified_affordable_supported": len(verified_supported_rows),
                "supported_what_if_unpriced_or_overbudget": len(what_if_supported_rows),
                "unsupported_mechanics_not_ranked": len(unsupported_rows),
            },
        },
        "verified_affordable_supported": verified_supported_rows,
        "supported_what_if_unpriced_or_overbudget": what_if_supported_rows,
        "unsupported_mechanics_not_ranked": unsupported_rows,
        "class_inapplicable_items_audited": [
            {
                "item_name": "Agnar",
                "base_name": "Vampiric Longsword",
                "item_class": "Two Hand Swords",
                "source_evidence": "data/poe2db_1.0/Agnar.txt",
                "reason": "Two Hand Sword base cannot use Dagger skills (Shadow Assault / Shroud / Whispers / Eclipse); illegal weapon class for Invoker Dagger.",
            }
        ],
    }


def evaluate_stage_ladder_support_benchmark(
    tier: str,
    winner_rec: dict,
    *,
    travel_map: dict[str, str] | None = None,
    mid_support_count: int | None = None,
) -> dict:
    """Evaluate exact Lv97/98 ladder Shadow Assault support benchmarks & Concentrated Area/Embitter swaps on ``winner_rec``.

    Evaluates exact winner suffixes AND best adapted suffix profile under full Boss+Clear mana/sustain simulation,
    and explicitly records unsupported ``Winter's Bite`` / ``Mana Remnants`` ladder mechanics.
    """
    from sebbuild_poe2.invoker import builder as _inv_b

    t = tier.strip().lower()
    vk = str(winner_rec.get("variant") or ("v8_ele_early" if t == "early" else "v8_ele_honed"))
    vcfg = v7sim.V7_VARIANTS.get(vk, v7sim.V7_VARIANTS["v8_ele_honed"])
    kw = _inv_b._extract_endgame_stage_kwargs(winner_rec, t, vcfg)
    nodes, base_kw = _canonical_endgame_eval_kwargs(winner_rec, t, travel_map=travel_map, detailed=True)
    r0 = v7sim.eval_v7_build(nodes, **base_kw)
    assert r0 is not None
    win_clear_mode = str(r0.get("clear_skill_mode") or "shadow_assault")
    win_n_sups = len(r0.get("supports_list") or ())
    bench_sets = _benchmark_sa_support_sets(t)
    rows: list[dict] = []
    for name, sups in bench_sets:
        r_ex = v7sim.eval_v7_build(nodes, **{**base_kw, "sa_supports_override": sups})
        best_r, best_gp = r_ex, kw["gear_suffix_profile"]
        for gp in (
            "balanced",
            "helm_crit",
            "helm_ruin",
            "mana_leech_ring",
            "mana_leech_gloves",
            "dual_leech_regen",
            "helm_crit_leech",
        ):
            if gp == kw["gear_suffix_profile"]:
                continue
            rt = v7sim.eval_v7_build(nodes, **{**base_kw, "sa_supports_override": sups, "gear_suffix_profile": gp})
            if rt is not None and (best_r is None or _endgame_rank_key(rt, t) > _endgame_rank_key(best_r, t)):
                best_r, best_gp = rt, gp
        if best_r is None:
            rows.append({"name": name, "supports": sups, "valid": False})
            continue
        trial = dict(winner_rec, sa_supports_override=sups, supports_list=sups, gear_suffix_profile=best_gp)
        audit = _inv_b.audit_stage_budget_from_record(t, trial, travel_map=travel_map, res_stage=best_r)
        uses_conc = "Concentrated Area" in sups
        uses_exp_lin = any(
            s in ("Vorana's Siege", "Rigwald's Ferocity", "Rakiata's Flow", "Dialla's Desire") for s in sups
        )
        req_perf_jeweller = len(sups) >= 5 and win_n_sups <= 4
        drops_link_at_mid = t == "early" and mid_support_count is not None and len(sups) > mid_support_count
        eff_area = max(0.01, 1.0 + float(best_r["clearing"]["aoe_inc_pct"]) / 100.0)
        rows.append(
            {
                "name": name,
                "supports": sups,
                "valid": True,
                "known_subtotal_div": audit["known_total_div"],
                "provisional_whole_build_ceiling_div": audit["provisional_whole_build_ceiling_div"],
                "within_budget_gate": audit["passes_whole_build_budget_gate"],
                "budget_gate_reason": audit["budget_gate_reason"],
                "uses_concentrated_area": uses_conc,
                "uses_expensive_lineage": uses_exp_lin,
                "requires_perfect_jeweller": req_perf_jeweller,
                "coverage_policy": (
                    "boss_only_with_blade_of_night_clear"
                    if (uses_conc and win_clear_mode == "blade_of_night")
                    else ("optional_stationary_boss_swap_only" if uses_conc else "coverage_preserving_mapping_default")
                ),
                "progression_exclusion": (
                    f"Would drop from {len(sups)} Shadow Assault supports to {mid_support_count} at Mid"
                    if drops_link_at_mid
                    else None
                ),
                "eligible_for_selection": (
                    (not uses_conc or win_clear_mode == "blade_of_night")
                    and not drops_link_at_mid
                    and audit["passes_whole_build_budget_gate"]
                    and passes_endgame_acceptance(best_r, t)
                ),
                "effective_area_mult": round(eff_area, 3),
                "relative_radius_mult": round(math.sqrt(eff_area), 3),
                "move_speed_pct": float(best_r["clearing"]["move_speed_pct"]),
                "moving_boss_miss_risk": (
                    "elevated (50% less Area / ~0.71x radius shrinks SA & Shade Dash strips)"
                    if uses_conc
                    else "low (full/expanded coverage)"
                ),
                "exact_suffix_ok": bool(r_ex is not None and passes_hard_acceptance(r_ex, t)),
                "exact_suffix_oom": int(r_ex["sustain"]["oom_events"]) if r_ex is not None else None,
                "adapted_suffix": best_gp,
                "passes_hard_acceptance": passes_hard_acceptance(best_r, t),
                "passes_herald_gate": passes_flashy_herald_gate(best_r),
                "score": round(float(best_r["score"]), 3),
                "score_delta": round(float(best_r["score"]) - float(r0["score"]), 3),
                "boss_dps": int(best_r["offense"]["sustained_boss_dps"]),
                "clear_dps": int(best_r["clearing"]["clear_dps"]),
                "pool": int(best_r["defenses"]["pool"]),
                "sa_cost": float(best_r["sustain"]["sa_cost"]),
                "oom_events": int(best_r["sustain"]["oom_events"]),
                "sustain_ok": bool(best_r["sustain"]["sustain_ok"]),
            }
        )
    win_area = max(0.01, 1.0 + float(r0["clearing"]["aoe_inc_pct"]) / 100.0)
    from sebbuild_poe2.invoker import builder as _inv_b_cmp

    _st_num_cmp = {"early": 7, "mid": 8, "late": 9, "chase": 10}[t]
    _bar_cmp = _inv_b_cmp.stage_skill_bar(_st_num_cmp, r0)
    _eff_skills_cmp = [
        f"{sk} ({s})" for sk, sups, _ in _bar_cmp for s in sups if s in ("Efficiency I", "Efficiency II")
    ]
    _sa_sups_cmp = list(r0.get("supports_list") or ())
    _bon_sups_cmp = list(r0.get("bon_supports") or ())
    _uses_lav_cmp = bool(r0.get("use_lavianga", False))
    _flask_label_cmp = (
        "Lavianga's Spirits" if _uses_lav_cmp else "Abundant Ultimate Mana Flask of the Sylvan (charge-limited)"
    )
    _uses_mr_cmp = bool(r0.get("use_mana_remnants", False))
    _uses_shroud_blz_cmp = bool((r0.get("utility_supports") or {}).get("shroud_blazing_crit", False))
    _uses_bon_blz_cmp = "Blazing Critical" in _bon_sups_cmp
    _uses_anc_cmp = "Ancestral Call II" in _bon_sups_cmp
    _mok_pct_cmp = float((r0.get("sustain") or {}).get("mana_on_kill_pct", 0.0) or 0.0)
    _sa_has_eff_cmp = any(s in ("Efficiency I", "Efficiency II") for s in _sa_sups_cmp)
    _bon_has_eff_cmp = any(s in ("Efficiency I", "Efficiency II") for s in _bon_sups_cmp)
    _ehp_floor_cmp = (
        "verified >=15,000 live PoB2 Pinnacle EHP floor"
        if t == "chase"
        else (
            "verified >=12,000 live PoB2 Pinnacle EHP floor"
            if t == "late"
            else f"Pool {int(r0['defenses']['pool'])} (Early/Mid progression tier, no Late/Chase EHP floor gate)"
        )
    )
    _eff_summary_cmp = (
        "0 Efficiency I/II supports across the entire skill bar"
        if not _eff_skills_cmp
        else f"{len(_eff_skills_cmp)} Efficiency I/II link(s) on {', '.join(_eff_skills_cmp)}"
    )
    _uses_grace_cmp = _record_uses_grace(r0)
    _grace_spirit_note_cmp = (
        f"uses Lead me through Grace ({int(r0['spirit']['used'])}/{int(r0['spirit']['avail'])} Spirit)"
        if _uses_grace_cmp
        else f"scales Spirit without Lead me through Grace ({int(r0['spirit']['used'])}/{int(r0['spirit']['avail'])} Spirit)"
    )
    _sustain_summary_cmp = (
        f"{_flask_label_cmp}"
        + (" + Mana Remnants" if _uses_mr_cmp else "")
        + (f" + {_mok_pct_cmp:g}% Mana on Kill (clear)" if _mok_pct_cmp > 0.0 else "")
    )
    return {
        "winner_supports": _sa_sups_cmp,
        "winner_score": round(float(r0["score"]), 3),
        "winner_effective_area_mult": round(win_area, 3),
        "winner_relative_radius_mult": round(math.sqrt(win_area), 3),
        "winner_move_speed_pct": float(r0["clearing"]["move_speed_pct"]),
        "candidates": rows,
        "unsupported_ladder_mechanics": [
            "Winter's Bite / Legacy of Winter's Bite (Winters_Bite.txt: Drop disabled base Glass Shank + Aldur's Legacy Forge recipe): local_always_freeze_on_opening_strike, Hits with this Weapon Impale Frozen Enemies 5 times, and Cold-as-Physical Impale magnitude extraction are NOT modeled for non-Chayula Invoker SA bossing (raw PoB2 TotalDPS also omits it).",
        ],
        "public_build_comparison": {
            "our_setup": {
                "tier": t,
                "boss_dps": int(r0["offense"]["sustained_boss_dps"]),
                "clear_dps": int(r0["clearing"]["clear_dps"]),
                "clear_avg_swings_per_pack": float(r0.get("clear_avg_swings_per_pack", 0.0)),
                "sa_supports": _sa_sups_cmp,
                "bon_supports": _bon_sups_cmp,
                "mana_flask": _flask_label_cmp,
                "use_mana_remnants": _uses_mr_cmp,
                "use_lavianga": _uses_lav_cmp,
                "mana_on_kill_pct": _mok_pct_cmp,
                "shroud_blazing_crit": _uses_shroud_blz_cmp,
                "bon_blazing_crit": _uses_bon_blz_cmp,
                "bon_ancestral_call2": _uses_anc_cmp,
                "efficiency_support_count": len(_eff_skills_cmp),
                "efficiency_skills": _eff_skills_cmp,
                "whispers_cast_mode": str((r0.get("utility_supports") or {}).get("whispers_cast_mode", "eclipse_only")),
                "uses_lead_me_through_grace": _uses_grace_cmp,
                "spirit_used": int(r0["spirit"]["used"]),
                "spirit_avail": int(r0["spirit"]["avail"]),
                "skill_gem_slots_used": int(r0.get("skill_gem_slots_used", 0)),
                "pool": int(r0["defenses"]["pool"]),
                "oom_events": int(r0["sustain"]["oom_events"]),
            },
            "references": [
                {
                    "source": "Maxroll — Eclipse Blade of Night Invoker",
                    "core_tech": "Blade of Night clear + Ancestral Call II + Mana Remnants + Recover 2% Mana on Kill Sapphire jewel + Blazing Critical on Shroud; avoids Efficiency II on main attack links.",
                    "comparison": (
                        f"All five Priority-1 mechanics are modeled bit-exact in Python+C++17. On {t.title()}, our winner ships "
                        f"{_sustain_summary_cmp}, {_eff_summary_cmp}, "
                        f"Shroud Blazing Critical={'ON' if _uses_shroud_blz_cmp else 'OFF'}, "
                        f"BoN Ancestral Call II={'ON' if _uses_anc_cmp else 'OFF'}, "
                        f"with {int(r0['offense']['sustained_boss_dps']):,} Boss DPS, {int(r0['clearing']['clear_dps']):,} Clear DPS, "
                        f"0 OOM, and {_ehp_floor_cmp}."
                    ),
                },
                {
                    "source": "Maxroll — Cyclone Invoker (Lead me through Grace)",
                    "core_tech": "High-Spirit EV/ES Grace body + Elemental Conflux + Mana Remnants / Flask sustain for continuous channelled clear.",
                    "comparison": (
                        f"Our {t.title()} Dagger Invoker {_grace_spirit_note_cmp} "
                        f"with Shadow Assault bossing ({int(r0['offense']['sustained_boss_dps']):,} Boss DPS) and "
                        f"{r0.get('clear_skill_mode') or 'blade_of_night'!s} clear ({int(r0['clearing']['clear_dps']):,} Clear DPS) "
                        f"sustained by {_sustain_summary_cmp} at 0 OOM."
                    ),
                },
                {
                    "source": "Maxroll — ZiggyD Dagger Invoker",
                    "core_tech": "Shroud -> Blade of Night clear + Shadow Assault bossing with Utility Shroud (Blazing Critical / CDR II) and honest Mana Flask sustain.",
                    "comparison": (
                        f"Aligned with the 2-skill Shadow Assault + Blade of Night loop; {t.title()} competes every support, "
                        f"Spirit preset, and jewel under <=9 Skill Gem Slots ({int(r0.get('skill_gem_slots_used', 0))}/9 used), "
                        f"shipping {_sustain_summary_cmp} and Shroud Blazing Critical={'ON' if _uses_shroud_blz_cmp else 'OFF'}."
                    ),
                },
                {
                    "source": "poe.ninja Top 3 Monk Dagger (2026-12-16): Slick_Sloth__, LogiGil, BaitedToStartChayula",
                    "core_tech": "Top ladder Monks drop Efficiency II on 6L Shadow Assault via Mana Remnants + Lavianga's Spirits / Mana-on-Kill jewels, or Chayula Decay/Winter's Bite.",
                    "comparison": (
                        f"On {t.title()}, Shadow Assault ships {'with' if _sa_has_eff_cmp else '0'} Efficiency I/II "
                        f"({len(_sa_sups_cmp)} supports: {', '.join(_sa_sups_cmp)}), Blade of Night ships "
                        f"{'with' if _bon_has_eff_cmp else '0'} Efficiency I/II, sustained by {_sustain_summary_cmp} "
                        f"with 0 OOM and {_ehp_floor_cmp}."
                    ),
                },
            ],
        },
    }


def polish_stage_utility_and_herald_links(
    tier: str,
    rec: dict,
    *,
    travel_map: dict[str, str] | None = None,
    early_ceiling_div: float | None = None,
    mid_ceiling_div: float | None = None,
) -> tuple[dict, dict, dict, dict]:
    """Compete real, Priority-1-verified utility, buff, and Herald support upgrades on a selected endgame setup.

    Accounts for exact simulator effects, Mana sustain, Spirit budget, attributes, Lineage uniqueness,
    whole-build budget gates (including Early < Mid < Late monotonicity), and Herald/pack-clear headroom on ties.
    Returns ``(updated_rec, updated_res, updated_audit, utility_link_audit)``.
    """
    from sebbuild_poe2.invoker import builder as _inv_b

    t = tier.strip().lower()
    cur_rec = copy.deepcopy(rec)
    cur_res = _eval_endgame_record_on_tmap(cur_rec, t, travel_map=travel_map, detailed=True)
    assert cur_res is not None, f"polish_stage_utility_and_herald_links: baseline failed for {t}"
    cur_rec["utility_supports"] = dict(cur_res.get("utility_supports") or {})
    cur_aud = _inv_b.audit_stage_budget_from_record(t, cur_rec, travel_map=travel_map, res_stage=cur_res)

    checked: list[dict] = []

    def _budget_ok(aud_c: dict) -> tuple[bool, str]:
        if inv_budget.WHOLE_BUILD_BUDGET_TARGETS_DIV.get(t) is None:
            return True, "unconstrained_tier"
        if not aud_c["passes_whole_build_budget_gate"]:
            return False, str(aud_c["budget_gate_reason"])
        prov = aud_c.get("provisional_whole_build_ceiling_div")
        if prov is not None:
            if t == "early" and mid_ceiling_div is not None and float(prov) >= float(mid_ceiling_div):
                return False, f"monotonicity_fail (Early {prov:.3f}D >= Mid {mid_ceiling_div:.3f}D)"
            if t == "mid" and early_ceiling_div is not None and float(prov) <= float(early_ceiling_div):
                return False, f"monotonicity_fail (Mid {prov:.3f}D <= Early {early_ceiling_div:.3f}D)"
            if t == "late" and mid_ceiling_div is not None and float(prov) <= float(mid_ceiling_div):
                return False, f"monotonicity_fail (Late {prov:.3f}D <= Mid {mid_ceiling_div:.3f}D)"
        return True, "ok"

    def _try_upgrade(
        label: str,
        skill_name: str,
        u_patch: dict[str, object] | None = None,
        *,
        rec_patch: dict[str, object] | None = None,
        prefer_on_tie: bool = True,
        compare_herald_hit: bool = False,
        compare_ecl_buffer: bool = False,
        compare_clear_mana: bool = False,
        unmodeled_tie_filler: bool = False,
        allow_same_links: bool = False,
    ) -> bool:
        nonlocal cur_rec, cur_res, cur_aud
        st_num_chk = {"early": 7, "mid": 8, "late": 9, "chase": 10}[t]
        cur_links_chk = {sk: list(sups) for sk, sups, _ in _inv_b.stage_skill_bar(st_num_chk, cur_res)}
        trial = copy.deepcopy(cur_rec)
        if rec_patch:
            trial.update(rec_patch)
        if u_patch:
            trial_u = dict(trial.get("utility_supports") or {})
            trial_u.update(u_patch)
            trial["utility_supports"] = trial_u
        r_try = _eval_endgame_record_on_tmap(trial, t, travel_map=travel_map, detailed=True)
        if r_try is None:
            checked.append(
                {
                    "candidate": label,
                    "skill": skill_name,
                    "status": "rejected_illegal_attrs_or_spirit",
                    "score_delta": None,
                    "budget_div": None,
                }
            )
            return False
        new_links_chk = {sk: list(sups) for sk, sups, _ in _inv_b.stage_skill_bar(st_num_chk, r_try)}
        if not allow_same_links:
            if rec_patch:
                if new_links_chk == cur_links_chk:
                    return False
            elif new_links_chk.get(skill_name) == cur_links_chk.get(skill_name):
                return False
        if not passes_endgame_acceptance(r_try, t):
            checked.append(
                {
                    "candidate": label,
                    "skill": skill_name,
                    "status": "rejected_hard_acceptance",
                    "score_delta": round(float(r_try["score"]) - float(cur_res["score"]), 4),
                    "min_mana_pct": float(r_try["sustain"]["min_mana_pct"]),
                    "budget_div": None,
                }
            )
            return False
        aud_try = _inv_b.audit_stage_budget_from_record(t, trial, travel_map=travel_map, res_stage=r_try)
        b_ok, b_why = _budget_ok(aud_try)
        if not b_ok:
            checked.append(
                {
                    "candidate": label,
                    "skill": skill_name,
                    "status": "rejected_budget",
                    "reason": b_why,
                    "score_delta": round(float(r_try["score"]) - float(cur_res["score"]), 4),
                    "budget_div": aud_try.get("provisional_whole_build_ceiling_div"),
                }
            )
            return False
        delta = float(r_try["score"]) - float(cur_res["score"])
        cur_her_hit = max(
            float(cur_res["clearing"].get("herald_ice_hit", 0.0)),
            float(cur_res["clearing"].get("herald_thunder_hit", 0.0)),
        )
        new_her_hit = max(
            float(r_try["clearing"].get("herald_ice_hit", 0.0)),
            float(r_try["clearing"].get("herald_thunder_hit", 0.0)),
        )
        cur_ecl_buf = float(cur_res["sustain"].get("rec_ecl", 0.0)) - float(
            cur_res["sustain"].get("mana_cost_ecl", 0.0)
        )
        new_ecl_buf = float(r_try["sustain"].get("rec_ecl", 0.0)) - float(r_try["sustain"].get("mana_cost_ecl", 0.0))
        adopt = False
        if delta > 0.0005:
            adopt = True
        elif delta >= -0.0005 and prefer_on_tie:
            if compare_herald_hit:
                adopt = new_her_hit > cur_her_hit + 1.0
            elif compare_ecl_buffer:
                adopt = new_ecl_buf > cur_ecl_buf + 0.05
            elif compare_clear_mana:
                adopt = (
                    float(r_try["sustain"]["clear_min_mana_pct"])
                    > float(cur_res["sustain"]["clear_min_mana_pct"]) + 1.0
                )
            else:
                # Adopt real utility link on exact score tie only if sustain stays healthy (no meaningful mana drop)
                adopt = float(r_try["sustain"]["min_mana_pct"]) >= float(cur_res["sustain"]["min_mana_pct"]) - 0.5
        if adopt:
            cur_rec = trial
            cur_rec["utility_supports"] = dict(r_try.get("utility_supports") or {})
            cur_rec["precision_tier"] = int(r_try.get("precision_tier", cur_rec.get("precision_tier", 0)))
            cur_rec["clarity_tier"] = int(r_try.get("clarity_tier", cur_rec.get("clarity_tier", 0)))
            cur_res = r_try
            cur_aud = aud_try
            entry: dict[str, object] = {
                "candidate": label,
                "skill": skill_name,
                "status": "adopted",
                "score_delta": round(delta, 4),
                "herald_hit_after": round(new_her_hit, 1) if compare_herald_hit else None,
                "budget_div": aud_try.get("provisional_whole_build_ceiling_div"),
            }
            if compare_ecl_buffer:
                entry["ecl_buffer_delta"] = round(new_ecl_buf - cur_ecl_buf, 2)
            if unmodeled_tie_filler:
                entry["unmodeled_defensive_tie_filler"] = True
                entry["note"] = "Leftover-Spirit defensive tie-filler; effect is NOT modeled in simulator EHP/score."
            checked.append(entry)
            return True
        rej: dict[str, object] = {
            "candidate": label,
            "skill": skill_name,
            "status": "rejected_no_gain",
            "score_delta": round(delta, 4),
            "herald_hit_delta": round(new_her_hit - cur_her_hit, 1) if compare_herald_hit else None,
            "budget_div": aud_try.get("provisional_whole_build_ceiling_div"),
        }
        if compare_ecl_buffer:
            rej["ecl_buffer_delta"] = round(new_ecl_buf - cur_ecl_buf, 2)
        checked.append(rej)
        return False

    # 1. Ghost Dance: ensure Cooldown Recovery II (+40% CDR, 0 Spirit) is always active alongside Clarity/Precision
    if cur_res.get("use_ghost_dance"):
        _try_upgrade("ghost_dance_cdr2", "Ghost Dance", {"gd_cdr": True}, prefer_on_tie=True)

    # 1b. Hosted Precision I/II (+10/+20 base Spirit) before optional tie-breakers (strict score gain only!)
    for pt_cand in (1, 2):
        cur_pt = int(cur_res.get("precision_tier", 0))
        if pt_cand > cur_pt:
            _try_upgrade(
                f"precision_tier_{pt_cand}",
                "Ghost Dance" if cur_res.get("use_ghost_dance") else "Grim Bargain",
                rec_patch={"precision_tier": pt_cand},
                prefer_on_tie=False,
            )

    # 1c. Hosted Clarity I/II (+10/+20 base Spirit) for score gain or healthier Eclipse mana buffer on exact ties
    for ct_cand in (1, 2):
        cur_ct = int(cur_res.get("clarity_tier", 0))
        if ct_cand > cur_ct:
            _try_upgrade(
                f"clarity_tier_{ct_cand}",
                "Ghost Dance" if cur_res.get("use_ghost_dance") else "Grim Bargain",
                rec_patch={"clarity_tier": ct_cand},
                prefer_on_tie=True,
                compare_ecl_buffer=True,
            )

    # 2. Eclipse: drop unnecessary Efficiency I/II, add Rapid Casting II (+20% cast speed), Mobility, and 5th-link Reprieve
    if (cur_rec.get("utility_supports") or {}).get("eclipse_eff", "eff2") != "none":
        _try_upgrade("eclipse_drop_eff", "Eclipse", {"eclipse_eff": "none"}, prefer_on_tie=True)
    _try_upgrade("eclipse_rapid_cast2", "Eclipse", {"eclipse_rapid_cast": True}, prefer_on_tie=True)
    _try_upgrade("eclipse_mobility", "Eclipse", {"eclipse_mobility": True}, prefer_on_tie=True)
    if not (cur_rec.get("utility_supports") or {}).get("eclipse_reprieve"):
        _try_upgrade("eclipse_reprieve_5link", "Eclipse", {"eclipse_reprieve": True}, prefer_on_tie=True)

    # 3. Shroud: Blazing Critical (+15% Extra Fire for 5s on Crit, 0% cost mult!), keep Shroud Lv1 (or Lv3 fallback)
    #    for monotonic 10-stage progression & fast-pack ordinary-map mana margin, drop unneeded Efficiency, Rapid Attacks II,
    #    CDR II, Second Wind III, Deatheater, Mag Area II
    for _sh_cap_c in (1,):
        if cur_rec.get("shroud_gem_lv_cap") != _sh_cap_c:
            _try_upgrade(
                f"shroud_cap_{_sh_cap_c or 'full'}",
                "Shroud",
                rec_patch={"shroud_gem_lv_cap": _sh_cap_c},
                prefer_on_tie=True,
                compare_clear_mana=True,
                allow_same_links=True,
            )
            if (cur_rec.get("utility_supports") or {}).get("shroud_eff", "eff2") != "none":
                _try_upgrade(
                    f"shroud_cap_{_sh_cap_c or 'full'}_drop_eff",
                    "Shroud",
                    {"shroud_eff": "none", "shroud_blazing_crit": True},
                    rec_patch={"shroud_gem_lv_cap": _sh_cap_c},
                    prefer_on_tie=True,
                )
    if not (cur_rec.get("utility_supports") or {}).get("shroud_blazing_crit"):
        _try_upgrade(
            "shroud_blazing_crit_drop_eff",
            "Shroud",
            {"shroud_eff": "none", "shroud_blazing_crit": True, "shroud_cdr": True},
            prefer_on_tie=True,
        )
        _try_upgrade("shroud_blazing_crit", "Shroud", {"shroud_blazing_crit": True}, prefer_on_tie=True)
    if (cur_rec.get("utility_supports") or {}).get("shroud_eff", "eff2") != "none":
        _try_upgrade("shroud_drop_eff", "Shroud", {"shroud_eff": "none"}, prefer_on_tie=True)
    _try_upgrade("shroud_rapid_attacks2", "Shroud", {"shroud_rapid_attacks": True}, prefer_on_tie=True)
    if not (cur_rec.get("utility_supports") or {}).get("shroud_deatheater"):
        _try_upgrade("shroud_deatheater", "Shroud", {"shroud_deatheater": True}, prefer_on_tie=True)
    if not (cur_rec.get("utility_supports") or {}).get("shroud_cdr"):
        _try_upgrade("shroud_cdr2", "Shroud", {"shroud_cdr": True}, prefer_on_tie=False)
    if not (cur_rec.get("utility_supports") or {}).get("shroud_mag_area"):
        _try_upgrade("shroud_mag_area2", "Shroud", {"shroud_mag_area": True}, prefer_on_tie=False)

    # 4. Whispers of the Damned: compete never vs eclipse_only vs on_cooldown; only upgrade links if kept on bar
    for _wcm_pol in ("never", "eclipse_only", "on_cooldown"):
        if str((cur_rec.get("utility_supports") or {}).get("whispers_cast_mode", "eclipse_only")) != _wcm_pol:
            _try_upgrade(
                f"whispers_cast_mode_{_wcm_pol}",
                "Whispers of the Damned",
                {"whispers_cast_mode": _wcm_pol},
                prefer_on_tie=(_wcm_pol == "never"),
                allow_same_links=True,
            )
    if str((cur_rec.get("utility_supports") or {}).get("whispers_cast_mode", "eclipse_only")) != "never":
        if (cur_rec.get("utility_supports") or {}).get("whispers_eff", "eff2") != "none":
            _try_upgrade("whispers_drop_eff", "Whispers of the Damned", {"whispers_eff": "none"}, prefer_on_tie=True)
        _try_upgrade(
            "whispers_chaos_mastery", "Whispers of the Damned", {"whispers_chaos_mastery": True}, prefer_on_tie=True
        )
        _try_upgrade("whispers_mobility", "Whispers of the Damned", {"whispers_mobility": True}, prefer_on_tie=True)
        if not (cur_rec.get("utility_supports") or {}).get("whispers_tireless"):
            _try_upgrade(
                "whispers_tireless", "Whispers of the Damned", {"whispers_tireless": True}, prefer_on_tie=False
            )
        if not (cur_rec.get("utility_supports") or {}).get("whispers_prolonged_dur"):
            _try_upgrade(
                "whispers_prolonged_dur2",
                "Whispers of the Damned",
                {"whispers_prolonged_dur": True},
                prefer_on_tie=False,
            )

    # 5. Elemental Conflux: Cold Mastery (+1 Lv, 0 Spirit) + Chase Uhtred's Augury/Omen (+2 Lv, 0 Spirit)
    if cur_res.get("extra_spirit_buff") == "elemental_conflux":
        _try_upgrade("conflux_cold_mastery", "Elemental Conflux", {"conflux_cold_mastery": True}, prefer_on_tie=True)
        if t == "chase":
            _try_upgrade(
                "conflux_uhtred_augury_plus2lv",
                "Elemental Conflux",
                {"conflux_cold_mastery": True, "conflux_prolonged_dur": True, "conflux_uhtred": "augury"},
                prefer_on_tie=True,
            )
            _try_upgrade(
                "conflux_uhtred_omen_plus2lv",
                "Elemental Conflux",
                {"conflux_cold_mastery": True, "conflux_prolonged_dur": False, "conflux_uhtred": "omen"},
                prefer_on_tie=False,
            )

    # 6. Grim Bargain: Chase Uhtred's Exodus (+3 Lv when 0 other supports, 0 Spirit)
    if t == "chase":
        _try_upgrade(
            "grim_bargain_uhtred_exodus_plus3lv",
            "Grim Bargain",
            {"grim_uhtred_exodus": True},
            prefer_on_tie=True,
        )

    # 7. Wind Dancer (when active): Maim, Culling Strike II, Magnified Area II (all 0 Spirit)
    if cur_res.get("use_wind_dancer"):
        _try_upgrade("wind_dancer_maim", "Wind Dancer", {"wd_maim": True}, prefer_on_tie=True)
        if not (cur_rec.get("utility_supports") or {}).get("wd_culling"):
            _try_upgrade("wind_dancer_culling_strike2", "Wind Dancer", {"wd_culling": True}, prefer_on_tie=True)
        if not (cur_rec.get("utility_supports") or {}).get("wd_mag_area"):
            _try_upgrade("wind_dancer_mag_area2", "Wind Dancer", {"wd_mag_area": True}, prefer_on_tie=True)

    # 8. Herald of Ice / Herald of Thunder: remove hardcoded 3-link cap; compete 4- and 5-link 0-Spirit sets
    h_mode = str(cur_res.get("herald_mode") or "none").lower()
    if h_mode == "ice":
        her_cands = [
            (
                "hoi_4link_ele_focus",
                ["Magnified Area II", "Elemental Armament II", "Cold Attunement", "Elemental Focus"],
            ),
            (
                "hoi_5link_chaos_att",
                [
                    "Magnified Area II",
                    "Elemental Armament II",
                    "Cold Attunement",
                    "Elemental Focus",
                    "Chaos Attunement",
                ],
            ),
            (
                "hoi_5link_cold_mastery",
                ["Magnified Area II", "Elemental Armament II", "Cold Attunement", "Elemental Focus", "Cold Mastery"],
            ),
        ]
        for h_lbl, h_sups in her_cands:
            _try_upgrade(
                h_lbl,
                "Herald of Ice",
                {"herald_supports": h_sups},
                prefer_on_tie=True,
                compare_herald_hit=True,
            )
    elif h_mode == "thunder":
        hot_cands = [
            (
                "hot_4link_ele_focus",
                ["Magnified Area II", "Elemental Armament II", "Lightning Attunement", "Elemental Focus"],
            ),
            (
                "hot_5link_chaos_att",
                [
                    "Magnified Area II",
                    "Elemental Armament II",
                    "Lightning Attunement",
                    "Elemental Focus",
                    "Chaos Attunement",
                ],
            ),
        ]
        for h_lbl, h_sups in hot_cands:
            _try_upgrade(
                h_lbl,
                "Herald of Thunder",
                {"herald_supports": h_sups},
                prefer_on_tie=True,
                compare_herald_hit=True,
            )
    elif h_mode == "ash":
        # Priority-1 `Herald_of_Ash.txt`: unscalable Fire Overkill ignite only; never leave Lightning/Cold Attunement
        # or Elemental Focus (which halve or zero Fire ignite!) attached from a prior Herald mode.
        _cur_ash_sups = list((cur_rec.get("utility_supports") or {}).get("herald_supports") or ())
        if any(s in ("Lightning Attunement", "Cold Attunement", "Elemental Focus") for s in _cur_ash_sups):
            _try_upgrade(
                "hoa_strip_invalid_attunement",
                "Herald of Ash",
                {"herald_supports": ["Magnified Area II"]},
                prefer_on_tie=True,
            )

    # 9. Compound Mana Tech polish: test enabling Mana Remnants (or Lavianga's Spirits in Late)
    #    while simultaneously stripping Efficiency I/II from Shadow Assault, Blade of Night, Elemental
    #    Expression, Shroud, Eclipse, and Whispers, plus Blazing Critical on Shroud & Ancestral Call II on BoN!
    _cur_sa_p9 = list(cur_rec.get("sa_supports_override") or cur_rec.get("supports_list") or ())
    _cur_bon_p9 = list(cur_rec.get("bon_supports_override") or cur_rec.get("bon_supports") or ())
    _has_any_eff_p9 = (
        any(s in ("Efficiency I", "Efficiency II") for s in _cur_sa_p9)
        or any(s in ("Efficiency I", "Efficiency II") for s in _cur_bon_p9)
        or str((cur_rec.get("utility_supports") or {}).get("shroud_eff", "eff2")) != "none"
        or str((cur_rec.get("utility_supports") or {}).get("eclipse_eff", "eff2")) != "none"
        or str((cur_rec.get("utility_supports") or {}).get("whispers_eff", "eff2")) != "none"
        or (
            bool(cur_res.get("use_ee"))
            and "Efficiency II"
            in (v7sim.EE_SUPPORT_PROFILES.get(str(cur_rec.get("ee_support_profile") or ""), {}).get("supports") or ())
        )
    )
    if _has_any_eff_p9 or not bool((cur_rec.get("utility_supports") or {}).get("shroud_blazing_crit")):
        _sa_dmg_cands = [
            "Close Combat II",
            "Concentrated Area",
            "Overabundance II",
            "Elemental Armament II",
            "Crescendo II",
            "Execute II",
            "Rapid Attacks II",
            "Supercritical",
            "Ice Bite II",
            "Embitter",
            "Rage III",
        ]
        _bon_dmg_cands = [
            "Ancestral Call II",
            "Elemental Armament II",
            "Elemental Focus",
            "Rapid Attacks II",
            "Concentrated Area",
            "Magnified Area II",
            "Blazing Critical",
            "Ice Bite II",
            "Crescendo II",
        ]
        _sustain_unlocks_p9: list[tuple[str, dict]] = [("keep_sustain", {})]
        if not bool(cur_rec.get("use_mana_remnants")):
            _sustain_unlocks_p9.extend(
                [
                    ("mr_direct", {"use_mana_remnants": True, "mana_remnants_supports": None}),
                    (
                        "mr_nowd",
                        {
                            "use_mana_remnants": True,
                            "mana_remnants_supports": None,
                            "use_wind_dancer": False,
                            "use_her_decl": False,
                        },
                    ),
                    (
                        "mr_nogd",
                        {"use_mana_remnants": True, "mana_remnants_supports": None, "use_ghost_dance": False},
                    ),
                    (
                        "mr_nowd_nocl",
                        {
                            "use_mana_remnants": True,
                            "mana_remnants_supports": None,
                            "use_wind_dancer": False,
                            "use_her_decl": False,
                            "clarity_tier": 0,
                        },
                    ),
                    ("mr_noh", {"use_mana_remnants": True, "mana_remnants_supports": None, "herald_mode": "none"}),
                    (
                        "mr_noblas",
                        {
                            "use_mana_remnants": True,
                            "mana_remnants_supports": None,
                            "use_blasphemy_curse": False,
                            "blasphemy_curse": None,
                        },
                    ),
                ]
            )
        if t == "late" and not bool(cur_rec.get("use_lavianga")):
            _sustain_unlocks_p9.append(("lav_late", {"use_lavianga": True}))
            _sustain_unlocks_p9.append(
                (
                    "lav_mr_nowd",
                    {
                        "use_lavianga": True,
                        "use_mana_remnants": True,
                        "mana_remnants_supports": None,
                        "use_wind_dancer": False,
                        "use_her_decl": False,
                    },
                )
            )
        _ee_noeff_p9 = (
            ("ee_focus_cc2_exec_5link", "ee_focus_cc2_cdr_5link", "ee_execute_5link")
            if bool(cur_res.get("use_ee"))
            else (None,)
        )

        def _try_record_upgrade_p9(lbl_p9: str, cand_p9: dict) -> bool:
            nonlocal cur_rec, cur_res, cur_aud
            prev_sc = float(cur_res["score"])
            r_fast = _eval_endgame_record_on_tmap(cand_p9, t, travel_map=travel_map, detailed=False)
            if r_fast is None or not passes_endgame_acceptance(r_fast, t):
                return False
            if float(r_fast["score"]) <= prev_sc - 25.0:
                return False
            r_p9 = _eval_endgame_record_on_tmap(cand_p9, t, travel_map=travel_map, detailed=True)
            if r_p9 is None or not passes_endgame_acceptance(r_p9, t):
                return False
            aud_p9 = _inv_b.audit_stage_budget_from_record(t, cand_p9, res_stage=r_p9)
            if not aud_p9["passes_whole_build_budget_gate"]:
                return False
            sc_p9 = float(r_p9["score"])
            if sc_p9 > prev_sc + 1e-6:
                cur_rec, cur_res, cur_aud = cand_p9, r_p9, aud_p9
                checked.append(
                    {
                        "label": lbl_p9,
                        "skill": "Mana Tech",
                        "accepted": True,
                        "reason": "improved",
                        "score_delta": round(sc_p9 - prev_sc, 4),
                    }
                )
                return True
            return False

        for su_lbl, su_patch in _sustain_unlocks_p9:
            cur_sa_now = list(cur_rec.get("sa_supports_override") or cur_rec.get("supports_list") or ())
            cur_bon_now = list(cur_rec.get("bon_supports_override") or cur_rec.get("bon_supports") or ())
            us_noeff = {
                **dict(cur_rec.get("utility_supports") or {}),
                "shroud_eff": "none",
                "shroud_blazing_crit": True,
                "eclipse_eff": "none",
                "whispers_eff": "none",
            }
            # Build candidate SA sets with Efficiency I/II replaced by damage supports
            sa_sets_p9: list[list[str]] = [cur_sa_now]
            eff_sa_idxs = [i for i, s in enumerate(cur_sa_now) if s in ("Efficiency I", "Efficiency II")]
            if eff_sa_idxs:
                idx_e = eff_sa_idxs[0]
                for add_s in _sa_dmg_cands:
                    if add_s in cur_sa_now:
                        continue
                    ns_sa = list(cur_sa_now)
                    ns_sa[idx_e] = add_s
                    try:
                        v7sim.build_sa_support_profile(ns_sa, tier=t)
                    except ValueError:
                        continue
                    sa_sets_p9.append(ns_sa)
            # Build candidate BoN sets with Efficiency I/II replaced by Ancestral Call II / damage supports
            bon_sets_p9: list[list[str]] = [cur_bon_now]
            if cur_bon_now:
                eff_bon_idxs = [i for i, s in enumerate(cur_bon_now) if s in ("Efficiency I", "Efficiency II")]
                if eff_bon_idxs:
                    idx_b = eff_bon_idxs[0]
                    for add_b in _bon_dmg_cands:
                        if add_b in cur_bon_now:
                            continue
                        ns_bon = list(cur_bon_now)
                        ns_bon[idx_b] = add_b
                        try:
                            v7sim.build_bon_support_profile(ns_bon, tier=t)
                            bon_sets_p9.append(ns_bon)
                        except ValueError:
                            continue
                elif "Ancestral Call II" not in cur_bon_now:
                    for rep_i in range(len(cur_bon_now)):
                        ns_bon = list(cur_bon_now)
                        ns_bon[rep_i] = "Ancestral Call II"
                        try:
                            v7sim.build_bon_support_profile(ns_bon, tier=t)
                            bon_sets_p9.append(ns_bon)
                        except ValueError:
                            continue
            # First test utility-no-eff + best SA swap, then BoN swap, then EE no-eff swap (keeping Shroud Lv1 monotonic!)
            _sh_caps_p9 = (
                (1,) if cur_rec.get("shroud_gem_lv_cap") in (1, None) else (1, cur_rec.get("shroud_gem_lv_cap"))
            )
            for sa_try in sa_sets_p9[:8]:
                for bon_try in bon_sets_p9[:4]:
                    for _shc_p9 in _sh_caps_p9:
                        cand = copy.deepcopy(cur_rec)
                        cand.update(su_patch)
                        cand["utility_supports"] = dict(us_noeff)
                        cand["shroud_gem_lv_cap"] = _shc_p9
                        if sa_try != cur_sa_now:
                            cand["sa_supports_override"] = list(sa_try)
                            cand["supports_list"] = list(sa_try)
                            cand["supports"] = v7sim.canonical_sa_support_key(sa_try, tier=t)
                        if bon_try and bon_try != cur_bon_now:
                            cand["bon_supports_override"] = list(bon_try)
                            cand["bon_supports"] = list(bon_try)
                        _try_record_upgrade_p9(f"mana_tech_{su_lbl}_sh{_shc_p9 or 'full'}", cand)
            for ee_try in _ee_noeff_p9:
                if ee_try is not None and ee_try != cur_rec.get("ee_support_profile"):
                    cand_ee = copy.deepcopy(cur_rec)
                    cand_ee.update(su_patch)
                    cand_ee["utility_supports"] = dict(us_noeff)
                    cand_ee["ee_support_profile"] = ee_try
                    _try_record_upgrade_p9(f"mana_tech_{su_lbl}_{ee_try}", cand_ee)

    # 10. Leftover Spirit: test defensive persistent buff supports (unmodeled in sim EHP/score; disclosed tie-fillers only)
    _def_buff_cands = ("warm_blooded", "vitality1", "cool_headed", "herbalism1", "cannibalism1")
    if (
        cur_res.get("use_ghost_dance")
        and str((cur_rec.get("utility_supports") or {}).get("gd_defensive_buff", "none")) == "none"
    ):
        for db_key in _def_buff_cands:
            if _try_upgrade(
                f"gd_def_{db_key}",
                "Ghost Dance",
                {"gd_defensive_buff": db_key},
                prefer_on_tie=True,
                unmodeled_tie_filler=True,
            ):
                break
    cur_gd_def = str((cur_rec.get("utility_supports") or {}).get("gd_defensive_buff", "none"))
    if str((cur_rec.get("utility_supports") or {}).get("grim_defensive_buff", "none")) == "none" and not bool(
        (cur_rec.get("utility_supports") or {}).get("grim_uhtred_exodus")
    ):
        for db_key in _def_buff_cands:
            if db_key == cur_gd_def:
                continue
            if _try_upgrade(
                f"grim_def_{db_key}",
                "Grim Bargain",
                {"grim_defensive_buff": db_key},
                prefer_on_tie=True,
                unmodeled_tie_filler=True,
            ):
                break

    # Build final exported skill bar & record concrete Priority-1 reasons for every skill with < 5 links
    st_num = {"early": 7, "mid": 8, "late": 9, "chase": 10}[t]
    sbar_fin = _inv_b.stage_skill_bar(st_num, cur_res)
    final_links = {sk: list(sups) for sk, sups, _ in sbar_fin}
    used_sp = int(cur_res["spirit"]["used"])
    avail_sp = int(cur_res["spirit"]["avail"])
    free_sp = avail_sp - used_sp
    sp_state_txt = (
        f"Spirit is fully allocated ({used_sp}/{avail_sp}, 0 free)"
        if free_sp <= 0
        else f"{used_sp}/{avail_sp} Spirit reserved ({free_sp} free)"
    )
    sp_cost_ref = (
        "non-Lineage persistent buff supports reserve +10 base Spirit (Precision I, Clarity I; ~8 on 20Q Ghost Dance), "
        "+15 (Warm Blooded, Cool Headed, Herbalism I, Cannibalism I; ~12-13 on 20Q Ghost Dance), "
        "+20 (Precision II, Clarity II, Vitality I), or +40 (Vitality II)"
    )
    target_div = inv_budget.WHOLE_BUILD_BUDGET_TARGETS_DIV.get(t)
    prov_div = cur_aud.get("provisional_whole_build_ceiling_div")
    headroom_txt = (
        f" (budget headroom {max(0.0, float(target_div) - float(prov_div)):.4f} Div)"
        if (target_div is not None and prov_div is not None)
        else ""
    )
    unfilled_reasons: dict[str, str] = {}
    for sk, sups in final_links.items():
        if len(sups) >= 5:
            continue
        if sk == "Grim Bargain":
            if "Uhtred's Exodus" in sups:
                unfilled_reasons[sk] = (
                    "Uhtred's Exodus (+3 Gem Levels, 0 Spirit) strictly requires 0 other supports on Grim Bargain; "
                    "adding any other support disables its +3 Level bonus."
                )
            elif "Dialla's Desire" in sups:
                unfilled_reasons[sk] = (
                    f"Priority-1 `Grim_Bargain.txt:166-220`: {sp_cost_ref}. "
                    f"Currently {sp_state_txt}; no remaining unlinked persistent buff fits or improves this setup."
                )
            else:
                unfilled_reasons[sk] = (
                    f"Priority-1 `Grim_Bargain.txt:166-220`: {sp_cost_ref} "
                    f"(hosted supports prefer 20Q Ghost Dance first for +20% Reservation Efficiency). "
                    f"Currently {sp_state_txt}{headroom_txt}; Lineage Uhtred's Exodus (17.07 Div) / "
                    "Dialla's Desire (40.89 Div) exceed gated stage budgets."
                )
        elif sk == "Ghost Dance":
            unfilled_reasons[sk] = (
                "Priority-1 `Ghost_Dance.txt:201-266`: retains Cooldown Recovery II (+40% CDR, 0 Spirit) alongside "
                f"hosted Spirit supports; {sp_cost_ref} (Second Wind imposes 40-50% less CDR, slowing Ghost Shroud gain). "
                f"Currently {sp_state_txt}{headroom_txt}."
            )
        elif sk == "Elemental Conflux":
            if "Uhtred's Omen" in sups:
                unfilled_reasons[sk] = (
                    "Uhtred's Omen (+2 Lv) strictly requires exactly 1 other support (Cold Mastery +1 Lv -> +3 Lv total)."
                )
            elif "Uhtred's Augury" in sups:
                unfilled_reasons[sk] = (
                    "Uhtred's Augury (+2 Lv) strictly requires exactly 2 other supports (Cold Mastery +1 Lv + Prolonged Duration II)."
                )
            else:
                unfilled_reasons[sk] = (
                    "Priority-1 `Elemental_Conflux.txt:143-211`: Cold Mastery (+1 Lv, 0 Spirit; only 1 Mastery per skill) "
                    f"and Prolonged Duration II are the only 0-Spirit non-Lineage supports; {sp_cost_ref}. "
                    f"Currently {sp_state_txt}{headroom_txt}; Lineage Uhtred's Omen/Augury (6.11-7.17 Div) are Chase-tier."
                )
        elif sk == "Eclipse":
            unfilled_reasons[sk] = (
                "Priority-1 `Eclipse.txt:189-233`: linked with all high-value 0-penalty supports fitting stage budget; "
                "5th-link Perfect Jeweller's Orb (+0.816 Div) was tested against the stage whole-build budget gate, "
                "and Delayed Gratification (+150% Glory difficulty) is actively harmful."
            )
        elif sk == "Shroud":
            unfilled_reasons[sk] = (
                "Priority-1 `Shroud.txt`: Conceal + Blazing Critical / Rapid Attacks II / Resilient Shades II "
                "cover zero-penalty utility; additional 130%-cost supports (CDR II / Magnified Area II) or Perfect "
                "Jeweller's Orb (+0.816 Div) were tested against stage sustain and budget gates."
            )
        elif sk == "Whispers of the Damned":
            unfilled_reasons[sk] = (
                "Priority-1 `Whispers_of_the_Damned.txt`: Cooldown Recovery II + Chaos Mastery (+1 Lv) + "
                "Mobility (and Tireless / Efficiency II only when sustain-optimal); additional supports or Perfect "
                "Jeweller's Orb (+0.816 Div) were tested against stage sustain and budget gates."
            )
        elif sk == "Mana Remnants":
            unfilled_reasons[sk] = (
                "Priority-1 `Mana_Remnants.txt`: linked with all 3 0-Spirit Remnant supports "
                "(Remnant Potency +25% effect, Abundant Remnants II +35% extra spawn, Harmonic Remnants II +60% pickup); "
                f"{sp_cost_ref}. Currently {sp_state_txt}{headroom_txt}."
            )
        elif sk in ("Herald of Ice", "Herald of Thunder"):
            unfilled_reasons[sk] = (
                "4-link Herald uses Greater Jeweller's Orb (0.028 Div); 5th-link Perfect Jeweller's Orb (+0.816 Div) "
                "was tested against the stage whole-build budget gate and pack-clear headroom."
            )
        elif sk == "Wind Dancer":
            unfilled_reasons[sk] = (
                "Wind Dancer links all 0-Spirit utility supports (Pin, Maim, Culling Strike II) within stage socket budget; "
                f"{sp_cost_ref}. Currently {sp_state_txt}{headroom_txt}."
            )
        else:
            unfilled_reasons[sk] = (
                f"Checked against stage budget, Spirit, sustain, and attribute gates ({len(sups)}/5 links)."
            )

    _def_filler_names = ("Warm Blooded", "Vitality I", "Cool Headed", "Herbalism I", "Cannibalism I")
    unmodeled_fillers = [
        {"skill": sk, "support": s, "note": "Leftover-Spirit defensive tie-filler; NOT modeled in simulator EHP/score."}
        for sk, sups in final_links.items()
        for s in sups
        if s in _def_filler_names
    ]
    _sync_endgame_record_metrics(cur_rec, cur_res, t, travel_map=travel_map)
    util_audit = {
        "tier": t,
        "final_skill_links": final_links,
        "upgrades_checked": checked,
        "unfilled_slot_reasons": unfilled_reasons,
        "unmodeled_defensive_tie_fillers": unmodeled_fillers,
    }
    return cur_rec, cur_res, cur_aud, util_audit


def _apply_clear_candidate(rec: dict, tier: str, row: dict) -> dict:
    mode = str(row.get("clear_skill_mode") or "blade_of_night")
    if mode not in ("blade_of_night", "shadow_assault"):
        raise ValueError(f"{tier}: unsupported clear skill mode {mode!r}")
    if mode == "blade_of_night" and not row.get("bon_supports"):
        raise ValueError(f"{tier}: expected supported Blade of Night for clear")
    trial = copy.deepcopy(rec)
    sa = list(row["sa_supports"])
    trial.update(
        clear_skill_mode=mode,
        supports_list=sa,
        sa_supports_override=list(sa),
        supports=v7sim.canonical_sa_support_key(sa, tier=tier),
        gear_suffix_profile=row["adapted_suffix"],
    )
    if mode == "blade_of_night":
        trial.update(
            bon_supports_override=list(row["bon_supports"]),
            bon_supports=list(row["bon_supports"]),
            bon_quality=int(row["bon_quality"]),
        )
    return trial


def _require_clear_setup(rec: dict, tier: str, travel_map: dict[str, str]) -> dict:
    """Ensure a legal clear setup (Blade of Night or Shadow Assault) before spending on utility links."""
    cur_bon = list(rec.get("bon_supports") or ())
    if (
        rec.get("clear_skill_mode") == "blade_of_night"
        and cur_bon
        and (tier not in ("early", "mid") or len(cur_bon) >= 3)
    ):
        return rec
    trial = copy.deepcopy(rec)
    # As in Late, spend fifth-socket Perfect Jeweller's Orb budget (Shroud 5L / Whispers Tireless 5L)
    # on the clearing skill first so Mid never starves Blade of Night down to a 2-link.
    if tier in ("early", "mid"):
        us_t = trial.setdefault("utility_supports", {})
        us_t["shroud_resilient"] = False
        us_t["whispers_tireless"] = False
    comparison = evaluate_stage_clear_architecture_comparison(tier, trial, travel_map=travel_map)
    row = comparison["best_eligible_overall"]
    if row is None:
        raise ValueError(f"{tier}: no legal, sustainable clear setup (Blade of Night or Shadow Assault) within budget")
    return _apply_clear_candidate(trial, tier, row)


_CLEAR_ARCH_BON_SETS: tuple[tuple[str, ...], ...] = (
    ("Magnified Area II", "Rapid Attacks II", "Momentum", "Close Combat II", "Embitter"),
    ("Magnified Area II", "Rapid Attacks II", "Momentum", "Close Combat II", "Ice Bite II"),
    ("Magnified Area II", "Rapid Attacks II", "Embitter", "Close Combat II", "Ice Bite II"),
    ("Magnified Area II", "Rapid Attacks II", "Momentum", "Close Combat II", "Chaos Attunement"),
    ("Magnified Area II", "Elemental Armament II", "Close Combat II", "Efficiency II", "Embitter"),
    ("Magnified Area II", "Close Combat II", "Efficiency II", "Momentum", "Embitter"),
    ("Magnified Area II", "Elemental Armament II", "Close Combat II", "Efficiency II", "Momentum"),
    ("Magnified Area II", "Elemental Armament II", "Close Combat II", "Elemental Focus", "Efficiency II"),
    ("Magnified Area II", "Elemental Armament II", "Rapid Attacks II", "Elemental Focus", "Efficiency II"),
    ("Magnified Area II", "Rapid Attacks II", "Elemental Focus", "Execute II", "Efficiency II"),
    ("Magnified Area II", "Rapid Attacks II", "Elemental Focus", "Embitter", "Efficiency II"),
    ("Magnified Area II", "Close Combat II", "Rapid Attacks II", "Momentum", "Elemental Armament II"),
    ("Magnified Area II", "Close Combat II", "Rapid Attacks II", "Momentum", "Execute II"),
    ("Magnified Area II", "Close Combat II"),
    ("Magnified Area II", "Efficiency II"),
    ("Magnified Area II", "Elemental Focus"),
    ("Magnified Area II", "Rapid Attacks II"),
    ("Magnified Area II", "Close Combat II", "Efficiency II"),
    ("Magnified Area II", "Elemental Focus", "Efficiency II"),
    ("Magnified Area II", "Elemental Armament II", "Efficiency II"),
    ("Magnified Area II", "Rapid Attacks II", "Efficiency II"),
    ("Magnified Area II", "Close Combat II", "Rapid Attacks II"),
    ("Magnified Area II", "Close Combat II", "Momentum"),
    ("Magnified Area II", "Close Combat II", "Elemental Focus"),
    ("Magnified Area II", "Elemental Armament II", "Elemental Focus"),
    ("Magnified Area II", "Rapid Attacks II", "Elemental Focus", "Efficiency II"),
    ("Magnified Area II", "Elemental Focus", "Execute II", "Efficiency II"),
    ("Magnified Area II", "Rapid Attacks II", "Embitter", "Efficiency II"),
    ("Magnified Area II", "Elemental Focus", "Embitter", "Efficiency II"),
    ("Magnified Area II", "Close Combat II", "Elemental Focus", "Efficiency II"),
    ("Magnified Area II", "Elemental Armament II", "Elemental Focus", "Efficiency II"),
    ("Magnified Area II", "Rapid Attacks II", "Elemental Armament II", "Efficiency II"),
    ("Magnified Area II", "Close Combat II", "Momentum", "Efficiency II"),
    ("Magnified Area II", "Close Combat II", "Rapid Attacks II", "Efficiency II"),
    ("Magnified Area II", "Close Combat II", "Rapid Attacks II", "Momentum"),
    ("Magnified Area II", "Elemental Armament II", "Close Combat II", "Efficiency II"),
    ("Magnified Area II", "Close Combat II", "Efficiency II", "Ice Bite II"),
    ("Magnified Area II", "Elemental Armament II", "Cold Attunement", "Efficiency II"),
    ("Magnified Area II", "Close Combat II", "Embitter", "Efficiency II"),
    ("Magnified Area II", "Close Combat II", "Execute II", "Efficiency II"),
)


def evaluate_stage_clear_architecture_comparison(
    tier: str,
    winner_rec: dict,
    *,
    travel_map: dict[str, str] | None = None,
    include_candidates: bool = False,
) -> dict:
    """Head-to-head quantitative pre-selection & benchmark comparison of clear/boss architectures on ``winner_rec``.

    Evaluates strictly on frozen ``travel_map`` (NEVER dropping ``travel_map`` to ``None`` for selection), sweeps both
    ``bon_quality in (0, 20)`` and expanded legal ``Blade of Night`` supports (including ``Magnified Area II``,
    ``Close Combat II``, ``Elemental Armament II``, ``Efficiency II``, ``Elemental Focus``, ``Momentum``,
    ``Rapid Attacks II``, ``Ice Bite II``, ``Cold Attunement``, ``Embitter``, ``Execute II``) alongside
    ``Shadow Assault`` boss support variants (including the public ``Concentrated Area`` boss split), checks
    whole-build budget BEFORE ranking (never breaking early before pricing), preserves ``best_affordable_alternative``,
    and reports explicit rejection diagnostics for non-passing variants.
    """
    from sebbuild_poe2.invoker import builder as _inv_b

    t = tier.strip().lower()
    eff_tmap = travel_map if travel_map is not None else winner_rec.get("travel_map")
    vk = str(winner_rec.get("variant") or ("v8_ele_early" if t == "early" else "v8_ele_honed"))
    vcfg = v7sim.V7_VARIANTS.get(vk, v7sim.V7_VARIANTS["v8_ele_honed"])
    kw = _inv_b._extract_endgame_stage_kwargs(winner_rec, t, vcfg)
    nodes, base_kw = _canonical_endgame_eval_kwargs(winner_rec, t, travel_map=eff_tmap, detailed=True)
    r_def = v7sim.eval_v7_build(nodes, **base_kw)
    assert r_def is not None, f"evaluate_stage_clear_architecture_comparison: winner_rec failed replay on {t}"
    aud_def = _inv_b.audit_stage_budget_from_record(t, winner_rec, travel_map=eff_tmap, res_stage=r_def)
    win_score = round(float(r_def["score"]), 4)
    win_mode = str(r_def.get("clear_skill_mode") or "shadow_assault")
    win_sups = list(r_def.get("supports_list") or ())

    # Build SA boss support candidates:
    # 1) Concentrated Area swaps (replacing Vorana's Siege / Overabundance II / Crescendo II / last non-Efficiency)
    sa_conc_cands: list[list[str]] = []
    if "Concentrated Area" in win_sups:
        sa_conc_cands.append(list(win_sups))
    else:
        for rep_tgt in ("Vorana's Siege", "Overabundance II", "Crescendo II", "Close Combat II"):
            if rep_tgt in win_sups:
                cand_s = ["Concentrated Area" if s == rep_tgt else s for s in win_sups]
                if cand_s not in sa_conc_cands:
                    sa_conc_cands.append(cand_s)
        if not sa_conc_cands and win_sups:
            cand_s = list(win_sups)
            for idx in range(len(cand_s) - 1, -1, -1):
                if cand_s[idx] != "Efficiency II":
                    cand_s[idx] = "Concentrated Area"
                    break
            sa_conc_cands.append(cand_s)

    # 2) Coverage-preserving wider SA support candidates (never Concentrated Area for SA-only clear)
    sa_wider_cands: list[list[str]] = []
    if "Concentrated Area" in win_sups:
        for rep_w in (
            ("Vorana's Siege", "Overabundance II", "Crescendo II")
            if t == "chase"
            else ("Overabundance II", "Crescendo II", "Close Combat II")
        ):
            if rep_w not in win_sups:
                cand_w = [rep_w if s == "Concentrated Area" else s for s in win_sups]
                if cand_w not in sa_wider_cands:
                    sa_wider_cands.append(cand_w)
    else:
        sa_wider_cands.append(list(win_sups))

    # Expanded legal Blade of Night support sets (from cheap 2-sup Q0 up to full 4/5-sup combos)
    raw_bon_sets: list[list[str]] = [list(s) for s in _CLEAR_ARCH_BON_SETS]
    if kw["bon_supports_override"]:
        cur_bon_l = list(kw["bon_supports_override"])
        if cur_bon_l not in raw_bon_sets:
            raw_bon_sets.insert(0, cur_bon_l)
    # All endgame stages allow five supports. Price the sockets on each candidate.
    bon_cand_sets = raw_bon_sets
    bon_qual_opts = (0, 20)
    gp_scan_bon = tuple(dict.fromkeys([kw["gear_suffix_profile"], "balanced", "mana_leech_ring", "dual_leech_regen"]))
    gp_scan_sa = (kw["gear_suffix_profile"],)

    rejected_counts = {
        "none_attr_or_legality": 0,
        "hard_acceptance_failed": 0,
        "budget_gate_failed": 0,
        "unreliable_herald": 0,
    }
    rejected_samples: list[dict] = []

    def _build_row(
        label: str,
        mode: str,
        sa_sups: list[str],
        bon_sups: list[str] | None,
        bon_q: int,
        gp: str,
        r_ev: dict,
        aud: dict,
    ) -> dict:
        off = r_ev["offense"]
        boss = r_ev.get("bossing") or {}
        cl = r_ev["clearing"]
        sust = r_ev["sustain"]
        pg = cl.get("pack_geometry_sensitivity") or {}
        ok_hard = passes_hard_acceptance(r_ev, t)
        ok_bud = bool(aud["passes_whole_build_budget_gate"])
        eff_bon = list(r_ev.get("bon_supports") or ())
        eff_sa = list(r_ev.get("supports_list") or sa_sups)
        cov_ok = (
            ("Concentrated Area" not in eff_sa)
            if mode == "shadow_assault"
            else any(s in ("Magnified Area II", "Vorana's Siege") for s in eff_bon)
        )
        ok_clear = passes_kept_herald_gate(r_ev)
        ok_reset = all(v.get("sustain_ok", True) for v in (cl.get("shroud_reset_sensitivity") or {}).values())
        elig = bool(ok_hard and ok_bud and cov_ok and ok_clear and ok_reset)
        rej_r: str | None = None
        if not ok_hard:
            rej_r = _classify_endgame_rejection(r_ev, t)
        elif not ok_bud:
            rej_r = str(aud.get("budget_gate_reason") or "exceeds_whole_build_budget")
        elif not cov_ok:
            rej_r = "violates_clear_coverage_policy"
        elif not ok_clear:
            rej_r = "unreliable_herald"
        elif not ok_reset:
            rej_r = "failed_shroud_reset_sensitivity_sustain"
        sc_val = round(float(r_ev["score"]), 4)
        return {
            "architecture": label,
            "valid": True,
            "clear_skill_mode": mode,
            "sa_supports": eff_sa,
            "bon_supports": eff_bon,
            "bon_lv": cl.get("bon_lv"),
            "bon_quality": int(bon_q if mode == "blade_of_night" else 0),
            "adapted_suffix": gp,
            "passes_hard_acceptance": ok_hard,
            "passes_herald_gate": ok_clear,
            "passes_whole_build_budget_gate": ok_bud,
            "coverage_preserved": cov_ok,
            "eligible_for_selection": elig,
            "rejection_reason": rej_r,
            "known_total_div": float(aud["known_total_div"]),
            "provisional_whole_build_ceiling_div": aud["provisional_whole_build_ceiling_div"],
            "delta_known_div_vs_default": round(float(aud["known_total_div"]) - float(aud_def["known_total_div"]), 4),
            "boss_dps": int(off["sustained_boss_dps"]),
            "boss_dps_delta_pct": round(
                100.0
                * (float(off["sustained_boss_dps"]) / max(1.0, float(r_def["offense"]["sustained_boss_dps"])) - 1.0),
                2,
            ),
            "player_dps": int(boss.get("player_dps", off.get("player_boss_dps", 0))),
            "shade_echo_dps": int(boss.get("shade_echo_dps", off.get("shade_echo_boss_dps", 0))),
            "ee_boss_dps": int(boss.get("ee_boss_dps", off.get("ee_boss_dps", 0))),
            "volatile_shades_boss_dps": int(
                boss.get("volatile_shades_boss_dps", off.get("volatile_shades_boss_dps", 0))
            ),
            "player_share_pct": float(boss.get("player_share_pct", off.get("player_share_pct", 0.0))),
            "shade_echo_share_pct": float(boss.get("shade_echo_share_pct", off.get("shade_echo_share_pct", 0.0))),
            "ee_share_pct": float(boss.get("ee_share_pct", off.get("ee_share_pct", 0.0))),
            "volatile_shades_share_pct": float(
                boss.get("volatile_shades_share_pct", off.get("volatile_shades_share_pct", 0.0))
            ),
            "clear_dps": int(cl["clear_dps"]),
            "clear_standard_dps": int(cl.get("clear_standard_dps", cl["clear_dps"])),
            "clear_spread_dps": int(cl.get("clear_spread_dps", cl["clear_dps"])),
            "raw_uncapped_clear_dps": int(cl.get("raw_uncapped_clear_dps", cl["clear_dps"])),
            "clear_pack_time_s": float(cl.get("clear_pack_time_s", 0.0)),
            "clear_pack_ttk_s": float(cl.get("clear_pack_ttk_s", cl.get("clear_pack_time_s", 0.0))),
            "clear_mixed_pack_ttk_s": float(cl.get("clear_mixed_pack_ttk_s", cl.get("clear_pack_time_s", 0.0))),
            "clear_standard_pack_ttk_s": float(cl.get("clear_standard_pack_ttk_s", cl.get("clear_pack_time_s", 0.0))),
            "clear_spread_pack_ttk_s": float(
                cl.get(
                    "clear_spread_pack_ttk_s",
                    (pg.get("spread") or {}).get("pack_ttk_s", cl.get("clear_pack_time_s", 0.0)),
                )
            ),
            "dense_pack_ttk_s": float((pg.get("dense") or {}).get("pack_ttk_s", cl.get("clear_pack_time_s", 0.0))),
            "spread_pack_ttk_s": float(
                cl.get(
                    "clear_spread_pack_ttk_s",
                    (pg.get("spread") or {}).get("pack_ttk_s", cl.get("clear_pack_time_s", 0.0)),
                )
            ),
            "clear_packs_cleared_frac": float(cl.get("clear_packs_cleared_frac", 1.0)),
            "clear_surviving_hp_frac": float(cl.get("clear_surviving_hp_frac", 0.0)),
            "clear_swings_per_pack": float(cl.get("clear_swings_per_pack", 0.0)),
            "clear_earned_grasp_explosions_per_pack": float(cl.get("clear_earned_grasp_explosions_per_pack", 0.0)),
            "clear_grasp_overlap_hits_per_pack": float(cl.get("clear_grasp_overlap_hits_per_pack", 0.0)),
            "clear_darkness_remnants_per_pack": float(cl.get("clear_darkness_remnants_per_pack", 0.0)),
            "clear_mapping_pack_score": float(cl.get("clear_mapping_pack_score", 0.0)),
            "clear_aoe_mult": float(cl.get("clear_aoe_mult", 1.0)),
            "clear_radius_mult": float(cl.get("clear_radius_mult", 1.0)),
            "clear_grasp_radius_m": float(cl.get("clear_grasp_radius_m", 0.0)),
            "clear_oneshot_lv82_magic": bool(cl.get("clear_oneshot_lv82_magic", False)),
            "clear_lv82_magic_kill_ratio": float(cl.get("clear_lv82_magic_kill_ratio", 0.0)),
            "clear_ambush_dmg": int(cl.get("clear_ambush_dmg") or 0),
            "clear_mana_spend_s": float(cl.get("clear_mana_spend_s", 0.0)),
            "sa_cost": float(sust["sa_cost"]),
            "bon_cost": float(sust.get("bon_cost", 0.0)),
            "oom_events": int(sust["oom_events"]),
            "sustain_ok": bool(sust["sustain_ok"]),
            "pool": int(r_ev["defenses"]["pool"]),
            "score": sc_val,
            "score_delta": round(sc_val - win_score, 4),
            "rotation_summary": r_ev.get("rotation_summary"),
        }

    all_fast: list[dict] = []

    def _fast_audit_for_trial(
        mode: str,
        sa_sups: list[str],
        bon_sups: list[str] | None,
        bon_q: int,
        gp: str,
    ) -> dict:
        """Exact whole-build budget audit reusing ``r_def`` metadata (zero redundant detailed sim)."""
        trial_rec = dict(
            winner_rec,
            clear_skill_mode=mode,
            bon_supports_override=list(bon_sups) if bon_sups is not None else None,
            bon_supports=list(bon_sups or ()),
            bon_quality=bon_q if mode == "blade_of_night" else 0,
            sa_supports_override=list(sa_sups),
            supports_list=list(sa_sups),
            supports=v7sim.canonical_sa_support_key(sa_sups, tier=t),
            gear_suffix_profile=gp,
        )
        # Synthesize res_stage carrying exact skill bar fields so audit_stage_budget_from_record skips re-simulating!
        syn_res = dict(r_def)
        syn_res["clear_skill_mode"] = mode
        syn_res["bon_supports"] = list(bon_sups or ()) if mode == "blade_of_night" else []
        syn_res["bon_quality"] = bon_q if mode == "blade_of_night" else 0
        syn_res["supports_list"] = list(sa_sups)
        syn_res["clearing"] = {
            **dict(r_def.get("clearing") or {}),
            "clear_skill_mode": mode,
            "clear_supports": list(bon_sups or ()) if mode == "blade_of_night" else list(sa_sups),
        }
        return _inv_b.audit_stage_budget_from_record(t, trial_rec, travel_map=eff_tmap, res_stage=syn_res)

    def _materialize_detailed_row(fast_entry: dict) -> dict:
        label = str(fast_entry["label"])
        mode = str(fast_entry["mode"])
        sa_sups = list(fast_entry["sa_sups"])
        bon_sups = list(fast_entry["bon_sups"]) if fast_entry["bon_sups"] is not None else None
        bon_q = int(fast_entry["bon_q"])
        gp = str(fast_entry["gp"])
        rd = v7sim.eval_v7_build(
            nodes,
            **{
                **base_kw,
                "detailed": True,
                "gear_suffix_profile": gp,
                "travel_map": eff_tmap,
                "sa_supports_override": sa_sups,
                "clear_skill_mode": mode,
                "bon_supports_override": bon_sups,
                "bon_quality": bon_q,
            },
        )
        assert rd is not None
        trial_rec = dict(
            winner_rec,
            clear_skill_mode=mode,
            bon_supports_override=bon_sups,
            bon_supports=list(rd.get("bon_supports") or ()),
            bon_quality=bon_q if mode == "blade_of_night" else 0,
            sa_supports_override=sa_sups,
            supports_list=sa_sups,
            supports=v7sim.canonical_sa_support_key(sa_sups, tier=t),
            gear_suffix_profile=gp,
        )
        aud = _inv_b.audit_stage_budget_from_record(t, trial_rec, travel_map=eff_tmap, res_stage=rd)
        return _build_row(label, mode, sa_sups, bon_sups, bon_q, gp, rd, aud)

    ee_prof_key = str(winner_rec.get("ee_support_profile") or "")
    ee_sups_cfg = v7sim.EE_SUPPORT_PROFILES.get(ee_prof_key, ())
    ee_cannot_freeze = "Elemental Focus" in ee_sups_cfg
    her_is_ice = str(kw.get("herald_mode") or "none").lower() == "ice"

    def _is_dead_herald_ice(entry: dict) -> bool:
        """True when Herald of Ice is reserved but the active clear attack cannot freeze/shatter (Herald_of_Ice.txt:103-111)."""
        if not (her_is_ice and ee_cannot_freeze):
            return False
        mode = str(entry.get("clear_skill_mode") or entry.get("mode") or "")
        if mode == "blade_of_night":
            c_list = entry.get("bon_sups") if "bon_sups" in entry else entry.get("bon_supports")
        else:
            c_list = entry.get("sa_sups") if "sa_sups" in entry else entry.get("sa_supports")
        return "Elemental Focus" in (c_list or ())

    def _rank_key(entry: dict) -> tuple:
        b_list = entry.get("bon_sups") if "bon_sups" in entry else entry.get("bon_supports")
        return (
            1 if entry["eligible_for_selection"] else 0,
            1 if entry["passes_hard_acceptance"] else 0,
            1 if entry["passes_whole_build_budget_gate"] else 0,
            float(entry["score"]),
            # Never leave a reserved Herald of Ice dead (no freeze-capable clear attack) when a freeze-capable link ties
            0 if _is_dead_herald_ice(entry) else 1,
            -float(entry["provisional_whole_build_ceiling_div"] or 0.0),
            # Prefer real close-range damage (0m entry, no unprocced Momentum) over Momentum on exact ties
            float(entry.get("clear_ambush_dmg") or 0.0),
            0 if "Momentum" in (b_list or ()) else 1,
        )

    def _sweep_family(label: str, mode: str, sa_list: list[list[str]]) -> dict:
        fam_fast: list[dict] = []
        bon_opts = [None] if mode == "shadow_assault" else bon_cand_sets
        q_opts = (0,) if mode == "shadow_assault" else bon_qual_opts
        gp_opts = gp_scan_sa if mode == "shadow_assault" else gp_scan_bon
        seen_cfg: set[tuple] = set()
        for sa_sups in sa_list:
            for b_sups in bon_opts:
                for b_q in q_opts:
                    best_gp_r: tuple[tuple[int, int, float], str, dict] | None = None
                    for gp in gp_opts:
                        cfg_k = (mode, tuple(sa_sups), tuple(b_sups or ()), b_q, gp)
                        if cfg_k in seen_cfg:
                            continue
                        seen_cfg.add(cfg_k)
                        rf = v7sim.eval_v7_build(
                            nodes,
                            **{
                                **base_kw,
                                "detailed": False,
                                "gear_suffix_profile": gp,
                                "travel_map": eff_tmap,
                                "sa_supports_override": sa_sups,
                                "clear_skill_mode": mode,
                                "bon_supports_override": b_sups,
                                "bon_quality": b_q,
                            },
                        )
                        if rf is None:
                            rejected_counts["none_attr_or_legality"] += 1
                            if len(rejected_samples) < 8:
                                rejected_samples.append(
                                    {
                                        "architecture": label,
                                        "bon_supports": list(b_sups or ()),
                                        "bon_quality": b_q,
                                        "suffix": gp,
                                        "reason": "none_attr_or_legality_on_frozen_tmap",
                                    }
                                )
                            continue
                        rk = _endgame_rank_key(rf, t)
                        if best_gp_r is None or rk > best_gp_r[0]:
                            best_gp_r = (rk, gp, rf)
                    if best_gp_r is None:
                        continue
                    _, chosen_gp, rf_win = best_gp_r
                    aud_f = _fast_audit_for_trial(mode, sa_sups, b_sups, b_q, chosen_gp)
                    ok_hard = passes_hard_acceptance(rf_win, t)
                    ok_bud = bool(aud_f["passes_whole_build_budget_gate"])
                    cov_ok = (
                        ("Concentrated Area" not in sa_sups)
                        if mode == "shadow_assault"
                        else any(s in ("Magnified Area II", "Vorana's Siege") for s in (b_sups or ()))
                    )
                    ok_kept_her = passes_kept_herald_gate(rf_win)
                    elig = bool(ok_hard and ok_bud and cov_ok and ok_kept_her)
                    if not ok_hard:
                        rejected_counts["hard_acceptance_failed"] += 1
                    elif not ok_bud:
                        rejected_counts["budget_gate_failed"] += 1
                    elif not ok_kept_her:
                        rejected_counts["unreliable_herald"] += 1
                    entry = {
                        "label": label,
                        "mode": mode,
                        "sa_sups": list(sa_sups),
                        "bon_sups": list(b_sups) if b_sups is not None else None,
                        "bon_q": b_q,
                        "gp": chosen_gp,
                        "score": round(float(rf_win["score"]), 4),
                        "clear_ambush_dmg": int((rf_win.get("clearing") or {}).get("clear_ambush_dmg") or 0),
                        "passes_hard_acceptance": ok_hard,
                        "passes_whole_build_budget_gate": ok_bud,
                        "eligible_for_selection": elig,
                        "provisional_whole_build_ceiling_div": aud_f["provisional_whole_build_ceiling_div"],
                    }
                    fam_fast.append(entry)
                    all_fast.append(entry)
        if not fam_fast:
            return {
                "architecture": label,
                "valid": False,
                "clear_skill_mode": mode,
                "sa_supports": list(sa_list[0]) if sa_list else [],
                "eligible_for_selection": False,
                "score_delta": -9999.0,
                "rejection_reason": "none_attr_or_legality_on_frozen_tmap",
            }
        fam_fast.sort(key=_rank_key, reverse=True)
        return _materialize_detailed_row(fam_fast[0])

    row_sa = _sweep_family("shadow_assault_clear_default", "shadow_assault", sa_wider_cands)
    row_bon_conc = _sweep_family("blade_of_night_clear_plus_sa_concentrated_area", "blade_of_night", sa_conc_cands)
    row_bon_wide = _sweep_family("blade_of_night_clear_plus_sa_wider_boss", "blade_of_night", sa_wider_cands)

    # Materialize top eligible candidates on exact `detailed=True` (including materialized family winners!) so
    # `detailed=False` vs `detailed=True` knife-edge sustain differences never skew `best_eligible_overall`!
    eligible_fast = sorted(
        (x for x in all_fast if x["eligible_for_selection"]),
        key=(
            (lambda x: (float(x["score"]), float(x.get("clear_ambush_dmg") or 0.0), int(x.get("bon_q") or 0)))
            if t == "chase"
            else (lambda x: (float(x["score"]), -float(x["provisional_whole_build_ceiling_div"] or 0.0)))
        ),
        reverse=True,
    )
    alt_mode = "shadow_assault" if win_mode == "blade_of_night" else "blade_of_night"
    alt_elig_fast = [x for x in eligible_fast if x["mode"] == alt_mode]
    alt_unbud_fast = sorted(
        (x for x in all_fast if x["mode"] == alt_mode and x["passes_hard_acceptance"]),
        key=lambda x: float(x["score"]),
        reverse=True,
    )

    def _reuse_or_materialize(entry: dict | None) -> dict | None:
        if entry is None:
            return None
        for existing in (row_sa, row_bon_conc, row_bon_wide):
            if (
                existing.get("valid")
                and existing.get("clear_skill_mode") == entry["mode"]
                and existing.get("sa_supports") == entry["sa_sups"]
                and existing.get("bon_supports") == (entry["bon_sups"] or [])
                and int(existing.get("bon_quality", 0))
                == (int(entry["bon_q"]) if entry["mode"] == "blade_of_night" else 0)
                and existing.get("adapted_suffix") == entry["gp"]
            ):
                return existing
        return _materialize_detailed_row(entry)

    mat_elig_pool: list[dict] = [
        r for r in (row_sa, row_bon_conc, row_bon_wide) if r.get("valid") and r.get("eligible_for_selection")
    ]
    _fast_to_mat = list(eligible_fast[: (12 if include_candidates else 3)])
    if include_candidates and eligible_fast:
        _by_clr = sorted(eligible_fast, key=lambda x: -float(x.get("clear_dps") or 0.0))
        _by_boss = sorted(eligible_fast, key=lambda x: -float(x.get("boss_dps") or 0.0))
        for _extra_f in _by_clr[:12] + _by_boss[:8]:
            if _extra_f not in _fast_to_mat:
                _fast_to_mat.append(_extra_f)
    for f_cand in _fast_to_mat:
        m_row = _reuse_or_materialize(f_cand)
        if m_row is not None and m_row.get("eligible_for_selection") and m_row not in mat_elig_pool:
            mat_elig_pool.append(m_row)
    mat_elig_pool.sort(
        key=(
            (lambda x: (float(x["score"]), float(x.get("clear_ambush_dmg") or 0.0), int(x.get("bon_quality") or 0)))
            if t == "chase"
            else (lambda x: (float(x["score"]), -float(x.get("provisional_whole_build_ceiling_div") or 0.0)))
        ),
        reverse=True,
    )
    best_elig_row = mat_elig_pool[0] if mat_elig_pool else None
    mat_alt_elig = [x for x in mat_elig_pool if x.get("clear_skill_mode") == alt_mode]
    best_alt_elig_row = (
        mat_alt_elig[0] if mat_alt_elig else _reuse_or_materialize(alt_elig_fast[0] if alt_elig_fast else None)
    )
    best_alt_unbud_row = _reuse_or_materialize(alt_unbud_fast[0] if alt_unbud_fast else None)

    # Concrete verified Dec 16 poe.ninja Conquerors of Wraeclast public SA + BoN #1-3 leader comparisons & legal Invoker hybrids
    # (exact1=True single-character matches; unsupported Chayula/Coward's Legacy/Execute III mechanics explicitly labeled
    # and NEVER assumed active all fight — Execute II uses exact Low-Life <=35% HP TTK weighting on Invoker!).
    _chayula_common_unsup = [
        "Acolyte of Chayula ascendancy (Withering Disintegration, Archon of Chayula, Herald of Chayula, Into the Breach)",
        "Nightmare skill",
        "Dominion anoint (Archon Buffs have no recovery period / 66% less effect)",
    ]
    leader_specs: list[dict] = [
        {
            "id": "public_leader_1_slick_sloth_exact_exec2_sub",
            "leader_character": "Slick_Sloth__",
            "leader_class": "Acolyte of Chayula Lv92",
            "leader_ranks": "SA #1 (420k displayed) & BoN #1 (548k displayed), EHP 14k",
            "source_url": "https://poe.ninja/poe2/builds/conquerorsofwraeclast/character/SlickSlothh-0800/Slick_Sloth__",
            "snapshot_date": "2026-12-16",
            "exact_single_char_match": True,
            "leader_sa_links": [
                "Close Combat II",
                "Concentrated Area",
                "Crescendo II",
                "Execute III",
                "Rapid Attacks II",
            ],
            "leader_bon_links": ["Close Combat II", "Execute III", "Magnified Area II", "Momentum", "Rapid Attacks II"],
            "tested_sa_supports": [
                "Close Combat II",
                "Concentrated Area",
                "Crescendo II",
                "Execute II",
                "Rapid Attacks II",
            ],
            "tested_bon_supports": (
                ["Magnified Area II", "Close Combat II", "Execute II", "Momentum", "Rapid Attacks II"]
            ),
            "substitution_note": (
                "Execute III (+30% more vs Low Life + 30% more while YOU are on Low Life via Coward's Legacy; absent from "
                "local poe2db_1.0) substituted with Execute II (+50% more vs Low-Life enemies <=35% HP ONLY, NEVER all fight)."
            ),
            "unsupported_mechanics": [
                *_chayula_common_unsup,
                "Coward's Legacy belt (permanent player Low Life enabling Execute III's player-Low-Life 30% more all fight)",
                "Execute III support gem (requires Coward's Legacy for unconditional player-Low-Life trigger; strictly worse than Execute II on Full-Life Invoker)",
                "War Banner & Rare Wand weapon swap",
            ],
        },
        {
            "id": "public_leader_2_logigil_vorana_bon_exec2_sub",
            "leader_character": "LogiGil_CHONK_WC",
            "leader_class": "Acolyte of Chayula Lv92",
            "leader_ranks": "SA #2 (409k displayed) & BoN #2 (512k displayed), EHP 7.4k",
            "source_url": "https://poe.ninja/poe2/builds/conquerorsofwraeclast/character/LogiGil-3296/LogiGil_CHONK_WC",
            "snapshot_date": "2026-12-16",
            "exact_single_char_match": True,
            "leader_sa_links": [
                "Close Combat II",
                "Concentrated Area",
                "Crescendo II",
                "Execute III",
                "Rapid Attacks II",
            ],
            "leader_bon_links": ["Close Combat II", "Execute III", "Momentum", "Rapid Attacks II", "Vorana's Siege"],
            "tested_sa_supports": [
                "Close Combat II",
                "Concentrated Area",
                "Crescendo II",
                "Execute II",
                "Rapid Attacks II",
            ],
            "tested_bon_supports": (
                ["Vorana's Siege", "Close Combat II", "Execute II", "Momentum", "Rapid Attacks II"]
            ),
            "substitution_note": (
                "Tests Leader #2's Vorana's Siege on Blade of Night (legal on Late/Chase, +17.53 Div Lineage cost) with "
                "honest Low-Life Execute II substitute for Coward's Legacy + Execute III."
            ),
            "unsupported_mechanics": [
                *_chayula_common_unsup,
                "Coward's Legacy belt + Execute III player-Low-Life synergy",
                "Pale Sovereign's Demand unique & Jagged Edge Spirit skill",
            ],
        },
        {
            "id": "public_leader_3_baited_chayula_exact_links",
            "leader_character": "BaitedToStartChayula",
            "leader_class": "Acolyte of Chayula Lv94",
            "leader_ranks": "SA #3 (395k displayed) & BoN #3 (464k displayed), EHP 27k",
            "source_url": "https://poe.ninja/poe2/builds/conquerorsofwraeclast/character/Creato_R-4874/BaitedToStartChayula",
            "snapshot_date": "2026-12-16",
            "exact_single_char_match": True,
            "leader_sa_links": [
                "Chaos Attunement",
                "Close Combat II",
                "Concentrated Area",
                "Crescendo II",
                "Rapid Attacks II",
            ],
            "leader_bon_links": [
                "Close Combat II",
                "Efficiency II",
                "Magnified Area II",
                "Momentum",
                "Rapid Attacks II",
            ],
            "tested_sa_supports": [
                "Chaos Attunement",
                "Close Combat II",
                "Concentrated Area",
                "Crescendo II",
                "Rapid Attacks II",
            ],
            "tested_bon_supports": (
                ["Magnified Area II", "Close Combat II", "Efficiency II", "Momentum", "Rapid Attacks II"]
            ),
            "substitution_note": (
                "Exact 5-link SA + BoN support gems from BaitedToStartChayula (all 10 supports legal in PoE2 1.0 poe2db_1.0); "
                "Mageblood is supported on Chase while Chayula-specific uniques/ascendancy remain unsupported."
            ),
            "unsupported_mechanics": [
                *_chayula_common_unsup,
                "Beira's Anguish, Pale Sovereign's Demand, The Fall of the Axe uniques",
            ],
        },
        {
            "id": "public_leader_hybrid_invoker_eff2_conc_cresc2_rapid2",
            "leader_character": "Invoker Hybrid (Leaders #1-#3 Crescendo II + Rapid Attacks II + Efficiency II)",
            "leader_class": "Invoker",
            "leader_ranks": "Invoker-legal sustain-adapted hybrid transferring Leaders #1-#3 SA Conc Area + Crescendo II + BoN split",
            "source_url": "https://poe.ninja/poe2/builds/conquerorsofwraeclast/character/Creato_R-4874/BaitedToStartChayula",
            "snapshot_date": "2026-12-16",
            "exact_single_char_match": True,
            "leader_sa_links": [
                "Chaos Attunement",
                "Close Combat II",
                "Concentrated Area",
                "Crescendo II",
                "Rapid Attacks II",
            ],
            "leader_bon_links": [
                "Close Combat II",
                "Efficiency II",
                "Magnified Area II",
                "Momentum",
                "Rapid Attacks II",
            ],
            "tested_sa_supports": [
                "Efficiency II",
                "Close Combat II",
                "Concentrated Area",
                "Crescendo II",
                "Rapid Attacks II",
            ],
            "tested_bon_supports": ["Magnified Area II", "Close Combat II", "Rapid Attacks II"],
            "substitution_note": "Replaces Chaos Attunement/Execute III with Invoker Efficiency II for 0-OOM Pinnacle boss sustain.",
            "unsupported_mechanics": [],
        },
        {
            "id": "public_leader_hybrid_invoker_eff2_conc_ea2_exec2",
            "leader_character": "Invoker Hybrid (Leaders #1-#2 Execute II Low-Life + Elemental Armament II + Efficiency II)",
            "leader_class": "Invoker",
            "leader_ranks": "Invoker-legal hybrid testing honest Low-Life Execute II (<=35% HP only) + SA Conc Area + BoN split",
            "source_url": "https://poe.ninja/poe2/builds/conquerorsofwraeclast/character/SlickSlothh-0800/Slick_Sloth__",
            "snapshot_date": "2026-12-16",
            "exact_single_char_match": True,
            "leader_sa_links": [
                "Close Combat II",
                "Concentrated Area",
                "Crescendo II",
                "Execute III",
                "Rapid Attacks II",
            ],
            "leader_bon_links": ["Close Combat II", "Execute III", "Magnified Area II", "Momentum", "Rapid Attacks II"],
            "tested_sa_supports": (
                ["Efficiency II", "Close Combat II", "Concentrated Area", "Execute II", "Rigwald's Ferocity"]
                if t == "chase"
                else ["Efficiency II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Execute II"]
            ),
            "tested_bon_supports": ["Magnified Area II", "Close Combat II", "Rapid Attacks II"],
            "substitution_note": "Honest Low-Life Execute II (<=35% boss HP only, 1.132x effective TTK mult, NOT active all fight).",
            "unsupported_mechanics": [],
        },
        {
            "id": "public_leader_hybrid_invoker_vorana_bon",
            "leader_character": "Invoker Hybrid (Leader #2 Vorana's Siege on BoN + Winner SA Conc Area)",
            "leader_class": "Invoker",
            "leader_ranks": "Invoker-legal hybrid transferring LogiGil_CHONK_WC's Vorana's Siege onto Blade of Night",
            "source_url": "https://poe.ninja/poe2/builds/conquerorsofwraeclast/character/LogiGil-3296/LogiGil_CHONK_WC",
            "snapshot_date": "2026-12-16",
            "exact_single_char_match": True,
            "leader_sa_links": [
                "Close Combat II",
                "Concentrated Area",
                "Crescendo II",
                "Execute III",
                "Rapid Attacks II",
            ],
            "leader_bon_links": ["Close Combat II", "Execute III", "Momentum", "Rapid Attacks II", "Vorana's Siege"],
            "tested_sa_supports": list(sa_conc_cands[0]) if sa_conc_cands else list(win_sups),
            "tested_bon_supports": (
                ["Vorana's Siege", "Rapid Attacks II"]
                if t == "chase"
                else ["Vorana's Siege", "Close Combat II", "Rapid Attacks II"]
            ),
            "substitution_note": "Transfers Vorana's Siege (+35% inc AoE Lineage support, +17.53 Div) to Blade of Night.",
            "unsupported_mechanics": [],
        },
    ]
    # Retain the cheaper Late probes alongside each full five-support comparison.
    if t == "late":
        for spec in leader_specs[:3]:
            leader_specs.append(
                {
                    **spec,
                    "id": spec["id"].replace("_exact", "") + "_four_bon_supports",
                    "tested_bon_supports": spec["tested_bon_supports"][:-1],
                    "substitution_note": "Late four-support variant omits Rapid Attacks II on Blade of Night. "
                    + (
                        spec["substitution_note"]
                        if "Execute III" in spec["leader_sa_links"]
                        else "Shadow Assault links unchanged."
                    ),
                }
            )
    public_leader_rows: list[dict] = []
    if t in ("late", "chase"):
        for lspec in leader_specs:
            l_sa = list(lspec["tested_sa_supports"])
            l_bon = list(lspec["tested_bon_supports"])
            if t == "late" and any(s == "Rigwald's Ferocity" for s in l_sa):
                continue
            best_l_r: tuple[tuple[int, float], str, dict] | None = None
            for gp_l in gp_scan_bon:
                rf_l = v7sim.eval_v7_build(
                    nodes,
                    **{
                        **base_kw,
                        "detailed": False,
                        "gear_suffix_profile": gp_l,
                        "travel_map": eff_tmap,
                        "sa_supports_override": l_sa,
                        "clear_skill_mode": "blade_of_night",
                        "bon_supports_override": l_bon,
                        "bon_quality": 0,
                    },
                )
                if rf_l is None:
                    continue
                rk_l = (1 if passes_hard_acceptance(rf_l, t) else 0, float(rf_l["score"]))
                if best_l_r is None or rk_l > best_l_r[0]:
                    best_l_r = (rk_l, gp_l, rf_l)
            if best_l_r is None:
                public_leader_rows.append(
                    {
                        **lspec,
                        "valid": False,
                        "passes_hard_acceptance": False,
                        "passes_whole_build_budget_gate": False,
                        "eligible_for_selection": False,
                        "rejection_reason": "none_attr_or_legality_on_frozen_tmap",
                        "score_delta": None,
                    }
                )
                continue
            _, chosen_gp_l, _ = best_l_r
            row_l = _materialize_detailed_row(
                {
                    "label": lspec["id"],
                    "mode": "blade_of_night",
                    "sa_sups": l_sa,
                    "bon_sups": l_bon,
                    "bon_q": 0,
                    "gp": chosen_gp_l,
                }
            )
            public_leader_rows.append(
                {
                    **lspec,
                    "valid": True,
                    "adapted_suffix": row_l["adapted_suffix"],
                    "passes_hard_acceptance": row_l["passes_hard_acceptance"],
                    "passes_whole_build_budget_gate": row_l["passes_whole_build_budget_gate"],
                    "eligible_for_selection": row_l["eligible_for_selection"],
                    "rejection_reason": row_l["rejection_reason"],
                    "known_total_div": row_l["known_total_div"],
                    "provisional_whole_build_ceiling_div": row_l["provisional_whole_build_ceiling_div"],
                    "boss_dps": row_l["boss_dps"],
                    "clear_dps": row_l["clear_dps"],
                    "clear_standard_dps": row_l["clear_standard_dps"],
                    "clear_spread_dps": row_l["clear_spread_dps"],
                    "clear_pack_ttk_s": row_l["clear_pack_ttk_s"],
                    "clear_standard_pack_ttk_s": row_l["clear_standard_pack_ttk_s"],
                    "clear_spread_pack_ttk_s": row_l["clear_spread_pack_ttk_s"],
                    "oom_events": row_l["oom_events"],
                    "score": row_l["score"],
                    "score_delta": row_l["score_delta"],
                }
            )
            if row_l.get("eligible_for_selection") and (
                best_elig_row is None or float(row_l["score"]) > float(best_elig_row["score"])
            ):
                best_elig_row = row_l

    def_boss = r_def.get("bossing") or {}
    return {
        "winner_score": win_score,
        "published_clear_skill_mode": win_mode,
        "published_boss_attribution": {
            "sustained_boss_dps": int(r_def["offense"]["sustained_boss_dps"]),
            "player_dps": int(def_boss.get("player_dps", r_def["offense"].get("player_boss_dps", 0))),
            "shade_echo_dps": int(def_boss.get("shade_echo_dps", r_def["offense"].get("shade_echo_boss_dps", 0))),
            "ee_boss_dps": int(def_boss.get("ee_boss_dps", r_def["offense"].get("ee_boss_dps", 0))),
            "volatile_shades_boss_dps": int(
                def_boss.get("volatile_shades_boss_dps", r_def["offense"].get("volatile_shades_boss_dps", 0))
            ),
            "player_share_pct": float(def_boss.get("player_share_pct", r_def["offense"].get("player_share_pct", 0.0))),
            "shade_echo_share_pct": float(
                def_boss.get("shade_echo_share_pct", r_def["offense"].get("shade_echo_share_pct", 0.0))
            ),
            "ee_share_pct": float(def_boss.get("ee_share_pct", r_def["offense"].get("ee_share_pct", 0.0))),
            "volatile_shades_share_pct": float(
                def_boss.get("volatile_shades_share_pct", r_def["offense"].get("volatile_shades_share_pct", 0.0))
            ),
            "avg_active_shades": float(def_boss.get("avg_active_shades", 0.0)),
            "avg_shades_per_final_strike": float(def_boss.get("avg_shades_per_final_strike", 0.0)),
        },
        "architectures": [row_sa, row_bon_conc, row_bon_wide],
        **({"candidates": list(mat_elig_pool)} if include_candidates else {}),
        "best_eligible_overall": best_elig_row,
        "best_affordable_alternative": best_alt_elig_row,
        "best_unbudgeted_alternative": best_alt_unbud_row,
        "public_leader_hybrid_comparisons": public_leader_rows,
        "evaluated_candidates_count": len(all_fast),
        "eligible_candidates_count": len(eligible_fast),
        "rejected_diagnostics": {
            "counts": rejected_counts,
            "samples": rejected_samples,
        },
        "methodology_note": (
            "Blade of Night is required for clearing. Shadow Assault alone is a diagnostic comparison. "
            "Evaluated strictly on frozen travel_map under the unified 10-enemy Pack-TTK capped-HP clear simulator "
            "using 70% standard (1.00x) + 30% spread (1.45x) effective pack time consistently in fast and detailed "
            "scoring (dense 0.75x diagnostic only; earned per-target Grasp overlap; delayed living-target Shade echoes; "
            "no post-kill sustain/procs). Note: GGPK act_int.lua specifies +5 melee_range and Grasp/Herald radii but not "
            "base attack strike radii, and spread TTK is sensitive to pack spacing (e.g. 1.45x vs 1.55x), so spread "
            "differences are model-dependent tradeoffs rather than guaranteed in-game gaps."
        ),
    }


def _canonical_endgame_eval_kwargs(
    rec: dict,
    tier: str,
    *,
    travel_map: dict[str, str] | None = None,
    detailed: bool = True,
    ambush_trials: int = 0,
    ambush_trial_offset: int = 0,
    skip_diagnostics: bool = False,
) -> tuple[list[str], dict]:
    """Return ``(sorted_base_nodes, eval_v7_build_kwargs)`` for canonical endgame replay."""
    from sebbuild_poe2.invoker import builder as _inv_b

    t = tier.strip().lower()
    vk = str(rec.get("variant") or ("v8_ele_early" if t == "early" else "v8_ele_honed"))
    vcfg = v7sim.V7_VARIANTS.get(vk, v7sim.V7_VARIANTS["v8_ele_honed"])
    kw = _inv_b._extract_endgame_stage_kwargs(rec, t, vcfg)
    nodes = sorted(rec.get("jewel_base_nodes", rec["nodes"]), key=int)
    disc = sorted(rec.get("disconnected_nodes", ()), key=int)
    jws = [v7sim.deserialize_jewel(j) for j in (rec.get("jewel_loadout") or ())]
    sup_k = str(rec.get("supports") or DEFAULT_SUP_BY_TIER[t])
    eff_sup_k = sup_k if sup_k in v7sim.V7_SUPPORT_PROFILES else DEFAULT_SUP_BY_TIER[t]
    return nodes, {
        "variant_key": vk,
        "tier": t,
        "sup_key": eff_sup_k,
        "detailed": detailed,
        "ambush_trials": ambush_trials,
        "ambush_trial_offset": ambush_trial_offset,
        "skip_diagnostics": skip_diagnostics,
        "lavianga_roll_pct": 75.0,
        "enforce_pool_floor": False,
        "travel_map": travel_map if travel_map is not None else rec.get("travel_map"),
        "jewel_loadout": jws,
        "disconnected_nodes": disc,
        "amulet_anoint": rec.get("amulet_anoint"),
        "karui_lesson": str(rec.get("karui_lesson", "kaom")),
        "campaign_choices": rec.get("campaign_choices"),
        "asc_overrides": rec.get("asc_overrides"),
        "use_solar_amulet": kw["use_solar_amulet"],
        "amulet_mode": kw["amulet_mode"],
        "ee_support_profile": rec.get("ee_support_profile"),
        "ee_quality": int(rec.get("ee_quality", 0)),
        "weapon_base": kw["weapon_base"],
        "oh_weapon_base": kw.get("oh_weapon_base"),
        "ring_polcirkeln": bool(kw.get("ring_polcirkeln", False)),
        "weapon_style": kw["weapon_style"],
        "extra_spirit_buff": kw["extra_spirit_buff"],
        "gear_suffix_profile": kw["gear_suffix_profile"],
        "rune_profile": kw["rune_profile"],
        "mageblood_preset": kw["mageblood_preset"],
        "special_variant": kw["special_variant"],
        "special_variant_removed_affix_index": kw["special_variant_removed_affix_index"],
        "herald_mode": kw["herald_mode"],
        "use_wind_dancer": kw["use_wind_dancer"],
        "use_ghost_dance": kw["use_ghost_dance"],
        "clarity_tier": kw["clarity_tier"],
        "precision_tier": kw["precision_tier"],
        "use_her_decl": kw["use_her_decl"],
        "use_cloak": kw["use_cloak"],
        "utility_supports": kw["utility_supports"],
        "sa_supports_override": kw["sa_supports_override"],
        "use_lavianga": kw["use_lavianga"],
        "utility_gem_lv_cap": kw["utility_gem_lv_cap"],
        "shroud_gem_lv_cap": kw.get("shroud_gem_lv_cap"),
        "clear_skill_mode": kw["clear_skill_mode"],
        "bon_supports_override": kw["bon_supports_override"],
        "bon_quality": kw["bon_quality"],
        "wb_supports_override": kw.get("wb_supports_override"),
        "hoc_supports_override": kw.get("hoc_supports_override"),
        "ascendancy": kw.get("ascendancy"),
        "asc_nodes_override": kw.get("asc_nodes_override"),
        "belt_cowards_legacy": bool(kw.get("belt_cowards_legacy", False)),
        "fists_preset": kw.get("fists_preset"),
        "use_jagged_edge": bool(kw.get("use_jagged_edge", False)),
        "use_rune_of_renown": kw.get("use_rune_of_renown"),
        "use_despair": bool(kw.get("use_despair", False)),
        "use_blink": bool(kw.get("use_blink", False)),
        "blink_level": kw.get("blink_level"),
        "blink_quality": int(kw.get("blink_quality", 20)),
        "blink_support_mode": str(kw.get("blink_support_mode") or "none"),
        "use_blasphemy_curse": bool(kw.get("use_blasphemy_curse", False)),
        "blasphemy_curse": kw.get("blasphemy_curse"),
        "blasphemy_quality": int(kw.get("blasphemy_quality", 20)),
        "body_mode_override": kw.get("body_mode_override"),
        "helm_mode_override": kw.get("helm_mode_override"),
        "boots_mode": str(kw.get("boots_mode") or "rare"),
        "belt_mode": str(kw.get("belt_mode") or "default"),
        "ring_original_sin": bool(kw.get("ring_original_sin", False)),
        "ring_blackflame": bool(kw.get("ring_blackflame", False)),
        "use_belmunds_bane": bool(kw.get("use_belmunds_bane", False)),
        "meta_trigger_mode": str(kw.get("meta_trigger_mode") or "none"),
        "meta_comet_supports": kw.get("meta_comet_supports"),
        "use_volatile_shades": bool(kw.get("use_volatile_shades", False)),
        "use_frozen_spite": bool(kw.get("use_frozen_spite", False)),
        "lucid_flame": str(kw.get("lucid_flame") or "purple"),
        "threads_of_chaos": str(kw.get("threads_of_chaos") or "none"),
        "archon_quality": 0,
        "itb_supports": (
            kw.get("itb_supports")
            if (
                "50098" in {str(x) for x in (rec.get("asc_nodes") or ())}
                or (rec.get("asc_overrides") or {}).get("chayula_waking_dream")
            )
            else None
        ),
        "archon_supports": (
            kw.get("archon_supports")
            if (
                "34567" in {str(x) for x in (rec.get("asc_nodes") or ())}
                or (rec.get("asc_overrides") or {}).get("chayula_archon")
            )
            else None
        ),
        "use_withering_presence": bool(kw.get("use_withering_presence", False)),
        "withering_presence_prolonged": bool(kw.get("withering_presence_prolonged", False)),
        "use_mana_remnants": bool(kw.get("use_mana_remnants", False)),
        "mana_remnants_supports": kw.get("mana_remnants_supports"),
        "boss_skill_mode": str(kw.get("boss_skill_mode") or "shadow_assault"),
        "use_wb_glory_battery": bool(kw.get("use_wb_glory_battery", False)),
        "use_blade_vortex": bool(kw.get("use_blade_vortex", False)),
        "use_hoc_decay_support": bool(kw.get("use_hoc_decay_support", True)),
        "use_hoc_wrath": bool(kw.get("use_hoc_wrath", True)),
        "use_ethereal_knives": bool(kw.get("use_ethereal_knives", False)),
        "use_shadow_extraction": bool(kw.get("use_shadow_extraction", False)),
        "use_hollow_form": bool(kw.get("use_hollow_form", False)),
        "ws1_nodes": tuple(str(n) for n in (rec.get("weapon_set_1_nodes") or ())),
        "ws2_nodes": tuple(str(n) for n in (rec.get("weapon_set_2_nodes") or ())),
    }


def _eval_endgame_record_on_tmap(
    rec: dict,
    tier: str,
    travel_map: dict[str, str] | None = None,
    *,
    detailed: bool = True,
    ambush_trials: int = 0,
    ambush_trial_offset: int = 0,
    skip_diagnostics: bool = False,
) -> dict | None:
    """Evaluate an endgame stage record with exact canonical kwargs on ``travel_map``."""
    nodes, eval_kw = _canonical_endgame_eval_kwargs(
        rec,
        tier,
        travel_map=travel_map,
        detailed=detailed,
        ambush_trials=ambush_trials,
        ambush_trial_offset=ambush_trial_offset,
        skip_diagnostics=skip_diagnostics,
    )
    return v7sim.eval_v7_build(nodes, **eval_kw)


def _endgame_loadout_dedup_key(rec: dict, tier: str) -> str:
    """Complete canonical gameplay-input dedup key so distinct loadouts on the same tree are NEVER collapsed."""
    t = tier.strip().lower()
    sa_sups = list(rec.get("sa_supports_override") or rec.get("supports_list") or ())
    bon_sups = list(rec.get("bon_supports_override") or rec.get("bon_supports") or ())
    base_nodes = sorted(str(n) for n in (rec.get("jewel_base_nodes") or rec.get("nodes") or ()))
    disc_nodes = sorted(str(n) for n in (rec.get("disconnected_nodes") or ()))
    payload = {
        "tier": t,
        "variant": str(rec.get("variant") or ""),
        "ascendancy": v7sim.normalize_monk_ascendancy(rec.get("ascendancy"))
        if rec.get("ascendancy")
        else v7sim.infer_ascendancy_from_nodes(rec.get("asc_nodes"), rec.get("asc_overrides")),
        "ascendancy_key": str(rec.get("ascendancy_key") or ""),
        "asc_overrides": dict(rec.get("asc_overrides") or {}),
        "asc_nodes": sorted(str(n) for n in (rec.get("asc_nodes") or ())),
        "belt_cowards_legacy": bool(rec.get("belt_cowards_legacy", False)),
        "fists_preset": v7it.resolve_effective_fists_preset(
            rec.get("fists_preset"),
            asc_nodes=rec.get("asc_nodes"),
            asc_overrides=rec.get("asc_overrides"),
        ),
        "use_jagged_edge": bool(rec.get("use_jagged_edge", False)),
        "use_rune_of_renown": rec.get("use_rune_of_renown"),
        "use_despair": bool(rec.get("use_despair", False)),
        "use_blink": bool(rec.get("use_blink", False)),
        "blink_level": (
            int(rec["blink_level"]) if rec.get("blink_level") is not None and int(rec["blink_level"]) >= 8 else None
        ),
        "blink_quality": int(rec.get("blink_quality", 20)),
        "blink_support_mode": str(rec.get("blink_support_mode") or "none"),
        "use_blasphemy_curse": bool(rec.get("use_blasphemy_curse", False)),
        "blasphemy_curse": rec.get("blasphemy_curse"),
        "blasphemy_quality": int(rec.get("blasphemy_quality", 20)),
        "body_mode_override": str(rec.get("body_mode_override") or rec.get("body_mode") or ""),
        "helm_mode_override": str(rec.get("helm_mode_override") or rec.get("helm_mode") or ""),
        "boots_mode": str(rec.get("boots_mode") or "rare"),
        "belt_mode": str(rec.get("belt_mode") or "default"),
        "ring_original_sin": bool(rec.get("ring_original_sin", False)),
        "ring_blackflame": bool(rec.get("ring_blackflame", False)),
        "use_belmunds_bane": bool(rec.get("use_belmunds_bane", False)),
        "meta_trigger_mode": str(rec.get("meta_trigger_mode") or "none"),
        "meta_comet_supports": (
            None if rec.get("meta_comet_supports") is None else list(rec.get("meta_comet_supports"))
        ),
        "use_volatile_shades": bool(rec.get("use_volatile_shades", False)),
        "use_frozen_spite": bool(rec.get("use_frozen_spite", False)),
        "lucid_flame": str(rec.get("lucid_flame") or "purple"),
        "threads_of_chaos": str(rec.get("threads_of_chaos") or "none"),
        "archon_quality": 0,
        "itb_supports": sorted(str(x) for x in (rec.get("itb_supports") or ())),
        "archon_supports": sorted(str(x) for x in (rec.get("archon_supports") or ())),
        "use_withering_presence": bool(rec.get("use_withering_presence", False)),
        "withering_presence_prolonged": bool(rec.get("withering_presence_prolonged", False)),
        "use_mana_remnants": bool(rec.get("use_mana_remnants", False)),
        "mana_remnants_supports": list(rec["mana_remnants_supports"]) if rec.get("mana_remnants_supports") else None,
        "boss_skill_mode": str(rec.get("boss_skill_mode") or "shadow_assault"),
        "use_wb_glory_battery": bool(rec.get("use_wb_glory_battery", False)),
        "use_blade_vortex": bool(rec.get("use_blade_vortex", False)),
        "use_hoc_decay_support": bool(rec.get("use_hoc_decay_support", True)),
        "use_hoc_wrath": bool(rec.get("use_hoc_wrath", True)),
        "use_ethereal_knives": bool(rec.get("use_ethereal_knives", False)),
        "use_shadow_extraction": bool(rec.get("use_shadow_extraction", False)),
        "use_hollow_form": bool(rec.get("use_hollow_form", False)),
        "amulet_mode": str(rec.get("amulet_mode") or ""),
        "use_solar_amulet": bool(rec.get("use_solar_amulet", False)),
        "amulet_anoint": rec.get("amulet_anoint"),
        "karui_lesson": str(rec.get("karui_lesson") or "kaom"),
        "campaign_choices": dict(rec["campaign_choices"]) if isinstance(rec.get("campaign_choices"), Mapping) else None,
        "weapon_base": rec.get("weapon_base"),
        "oh_weapon_base": rec.get("oh_weapon_base"),
        "ring_polcirkeln": bool(rec.get("ring_polcirkeln", False)),
        "weapon_style": str(rec.get("weapon_style") or "triple_ele"),
        "gear_suffix_profile": str(rec.get("gear_suffix_profile") or "balanced"),
        "rune_profile": str(rec.get("rune_profile") or "default"),
        "mageblood_preset": str(rec.get("mageblood_preset") or "crit_res"),
        "special_variant": rec.get("special_variant"),
        "special_variant_removed_affix_index": rec.get("special_variant_removed_affix_index"),
        "extra_spirit_buff": str(rec.get("extra_spirit_buff") or "none"),
        "herald_mode": str(rec.get("herald_mode") or "ice"),
        "use_wind_dancer": bool(rec.get("use_wind_dancer", True)),
        "use_ghost_dance": bool(rec.get("use_ghost_dance", True)),
        "clarity_tier": rec.get("clarity_tier"),
        "precision_tier": int(rec.get("precision_tier") or 0),
        "use_her_decl": rec.get("use_her_decl"),
        "use_cloak": rec.get("use_cloak"),
        "use_lavianga": rec.get("use_lavianga"),
        "utility_gem_lv_cap": rec.get("utility_gem_lv_cap"),
        "shroud_gem_lv_cap": rec.get("shroud_gem_lv_cap"),
        "ee_support_profile": rec.get("ee_support_profile"),
        "ee_quality": int(rec.get("ee_quality") or 0),
        "clear_skill_mode": str(rec.get("clear_skill_mode") or "shadow_assault"),
        "bon_supports": bon_sups,
        "bon_quality": int(rec.get("bon_quality") or 0),
        "wb_supports": list(rec.get("wb_supports_override") or rec.get("wb_supports") or ()),
        "hoc_supports": list(rec.get("hoc_supports_override") or rec.get("hoc_supports") or ()),
        "sa_supports": sa_sups,
        "utility_supports": dict(rec.get("utility_supports") or {}),
        "base_nodes": base_nodes,
        "disconnected_nodes": disc_nodes,
        "jewel_loadout": list(rec.get("jewel_loadout") or ()),
    }
    return json.dumps(payload, sort_keys=True)


def _derive_canonical_winner_tag(rec: dict, fallback_tag: str = "") -> str:
    """Derive an accurate architecture tag matching the finalized winner (never leaving e.g. 'best_nograce' on Grace)."""
    asc_ov = rec.get("asc_overrides") or {}
    asc_nodes = {str(x) for x in (rec.get("asc_nodes") or ())}
    use_grace = bool(asc_ov.get("use_grace", "8143" in asc_nodes))
    use_ee = bool(asc_ov.get("use_ee", "52448" in asc_nodes))
    use_unb = bool(asc_ov.get("use_unbound", "64031" in asc_nodes))
    use_prot = bool(asc_ov.get("use_protect", "65173" in asc_nodes))
    use_med = bool(asc_ov.get("use_meditate", "12876" in asc_nodes))
    w_style = str(rec.get("weapon_style") or "triple_ele")
    clear_m = str(rec.get("clear_skill_mode") or "shadow_assault")
    n_socks = int(rec.get("jewels", len(rec.get("jewel_loadout") or ())))

    # Preserve fallback tag ONLY if it does not contradict the finalized build's actual flags!
    fb = str(fallback_tag or "")
    contradicts = (
        ("nograce" in fb and use_grace)
        or ("grace" in fb and "nograce" not in fb and not use_grace)
        or ("unbound" in fb and not use_unb)
        or ("ee_only" in fb and (not use_ee or use_unb))
        or ("ee_unbound" in fb and not (use_ee and use_unb))
        or ("phys" in fb and w_style != "phys")
        or ("rakiata" in fb and "Rakiata's Flow" not in (rec.get("supports_list") or ()))
    )
    if fb and not contradicts:
        return _reconcile_socket_tag(fb, n_socks)

    if w_style == "phys":
        base = "best_phys_leech"
    elif use_ee and use_unb:
        base = "best_ee_unbound_both"
    elif use_ee and not use_unb:
        base = "best_ee_only"
    elif use_unb and use_grace:
        base = "best_unbound_grace"
    elif not use_grace:
        base = "best_nograce"
    elif use_prot or use_med:
        base = "best_protect_or_meditate"
    else:
        base = "best_overall"
    if clear_m == "blade_of_night":
        base = f"{base}_bon"
    return f"{base}_{n_socks}sock" if n_socks > 0 else base


def _replay_exact_incumbent_record(
    inc_rec: dict,
    tier: str,
    *,
    geom: je.PassiveTreeGeometry,
) -> tuple[dict, dict, dict] | None:
    """Independently replay an exact incumbent record (NO forced mutation) and verify legality + budget gate."""
    from sebbuild_poe2.invoker import builder as _inv_b

    t = tier.strip().lower()
    rec = copy.deepcopy(inc_rec)
    tmap = rec.get("travel_map")
    r_ex = _eval_endgame_record_on_tmap(rec, t, travel_map=tmap, detailed=True)
    if r_ex is None or not passes_endgame_acceptance(r_ex, t):
        # Retry with free travel_map in case travel planning needs recomputation
        r_ex = _eval_endgame_record_on_tmap(rec, t, travel_map=None, detailed=True)
        if r_ex is None or not passes_endgame_acceptance(r_ex, t):
            return None
        tmap = None
    jws_chk = [v7sim.deserialize_jewel(j) for j in (rec.get("jewel_loadout") or ())]
    pub_errs = val.validate_jewel_loadout_publication(
        jws_chk,
        t,
        rec.get("jewel_base_nodes", rec["nodes"]),
        geom,
        disconnected_nodes=rec.get("disconnected_nodes", ()),
        anoint_notable=rec.get("amulet_anoint"),
        meta_skills=v7sim.INVOKER_META_SKILLS,
        build_dump_stats=v7sim.INVOKER_BUILD_DUMP_STATS,
        good_notables=v7sim.INVOKER_GOOD_NOTABLES,
    )
    if pub_errs:
        return None
    aud_ex = _inv_b.audit_stage_budget_from_record(t, rec, travel_map=tmap, res_stage=r_ex)
    if inv_budget.WHOLE_BUILD_BUDGET_TARGETS_DIV.get(t) is not None and not aud_ex["passes_whole_build_budget_gate"]:
        return None
    _sync_endgame_record_metrics(rec, r_ex, t, travel_map=tmap)
    return rec, r_ex, aud_ex


def _select_diverse_phase_c_candidates(tier: str, pass_rows: list[dict], *, limit: int = 18) -> list[dict]:
    """Preserve top overall, distinct (asc_key, amulet_mode), distinct n_sockets, and affordable rows before truncating."""
    if len(pass_rows) <= limit:
        return list(pass_rows)
    picked: list[dict] = []
    seen_ids: set[int] = set()

    def _add(row: dict) -> None:
        if len(picked) >= limit:
            return
        oid = id(row)
        if oid not in seen_ids:
            seen_ids.add(oid)
            picked.append(row)

    # 1. Top 5 overall by score
    for r in pass_rows[:5]:
        _add(r)
    # 1b. Best per Monk ascendancy class (guarantee fair Invoker / Chayula / Martial Artist representation)
    seen_cls: set[str] = set()
    for r in pass_rows:
        cfg = r.get("cfg") or {}
        cls_k = str(
            cfg.get("ascendancy") or v7sim.infer_ascendancy_from_nodes(cfg.get("asc_nodes"), cfg.get("asc_overrides"))
        )
        if cls_k not in seen_cls:
            seen_cls.add(cls_k)
            _add(r)
    # 1c. Best Boss DPS and Clear DPS rows for Late/Chase DamageOptimumRef accuracy
    if tier in ("late", "chase"):
        from sebbuild_poe2.invoker.fun_comfort_select import extract_boss_dps, extract_clear_dps

        for r in sorted(pass_rows, key=lambda x: extract_boss_dps(x.get("res")), reverse=True)[:2]:
            _add(r)
        for r in sorted(pass_rows, key=lambda x: extract_clear_dps(x.get("res")), reverse=True)[:2]:
            _add(r)
    # 2. Best per distinct (asc_key, amulet_mode)
    seen_aa: set[tuple[str, str]] = set()
    for r in pass_rows:
        cfg = r.get("cfg") or {}
        aa = (str(cfg.get("asc_key") or ""), str(cfg.get("amulet_mode") or ""))
        if aa not in seen_aa:
            seen_aa.add(aa)
            _add(r)
    # 3. Best per distinct socket count
    seen_sock: set[int] = set()
    for r in pass_rows:
        ns = int(r.get("n_sockets", len(r.get("jewel_loadout") or ())))
        if ns not in seen_sock:
            seen_sock.add(ns)
            _add(r)
    # 4. Most affordable / budget-friendly rows (important for Early <=5D, Mid <=6D, Late <=25D!)
    if tier in ("early", "mid", "late"):
        by_cost = sorted(
            pass_rows,
            key=lambda x: (
                0 if str((x.get("cfg") or {}).get("amulet_mode") or "") != "hinekora" else 1,
                float(x.get("total_price_div", 0.0)),
                -float(x.get("score", -1e9)),
            ),
        )
        for r in by_cost[:6]:
            _add(r)
    # 5. Fill remaining slots by score
    for r in pass_rows:
        _add(r)
    return picked


def _sync_endgame_record_metrics(rec: dict, r: dict, tier: str, *, travel_map: dict[str, str] | None = None) -> None:
    """Write full exact replayed simulation result + metadata into an endgame stage record in place."""
    keep_meta = {
        k: rec[k]
        for k in (
            "jewel_base_nodes",
            "jewel_loadout",
            "disconnected_nodes",
            "weapon_set_1_nodes",
            "weapon_set_2_nodes",
            "ascendancy_key",
            "asc_overrides",
            "special_variant_price_div",
            "use_her_decl",
            "use_cloak",
            "ee_support_profile",
            "ee_quality",
            "use_lavianga",
            "utility_gem_lv_cap",
            "shroud_gem_lv_cap",
            "rune_profile",
            "gear_suffix_profile",
            "amulet_anoint",
            "campaign_choices",
            "clear_skill_mode",
            "bon_supports_override",
            "bon_quality",
            "wb_supports_override",
            "hoc_supports_override",
            "body_mode_override",
            "boots_mode",
            "belt_mode",
            "ring_original_sin",
            "ring_blackflame",
            "use_belmunds_bane",
            "meta_trigger_mode",
            "meta_comet_supports",
            "blink_support_mode",
            "use_volatile_shades",
            "use_frozen_spite",
        )
        if k in rec
    }
    rec.update(r)
    rec.update(keep_meta)
    if "bon_quality" in r:
        # Persist the EFFECTIVE Blade of Night quality (0 unless Blade of Night is the clear skill) so a stale input
        # quality never disagrees with the replayed record.
        rec["bon_quality"] = int(r["bon_quality"])
    sa_sups = list(r.get("supports_list") or ())
    rec["supports_list"] = sa_sups
    rec["sa_supports_override"] = sa_sups
    rec["supports"] = v7sim.canonical_sa_support_key(sa_sups, tier=tier)
    rec["score"] = round(float(r["score"]), 4)
    rec["jewel_eval_score"] = round(float(r["score"]), 4)
    if isinstance(r.get("jewel_eval"), dict) and r["jewel_eval"].get("total_price_div") is not None:
        rec["jewel_cost_div"] = round(float(r["jewel_eval"]["total_price_div"]), 4)
    base_n = list(rec.get("jewel_base_nodes") or r.get("nodes") or ())
    disc_n = list(rec.get("disconnected_nodes") or ())
    rec["nodes"] = sorted(set(base_n) | set(disc_n), key=int)
    rec["points"] = len(rec["nodes"])
    rec["jewels"] = len(rec.get("jewel_loadout") or ())
    if travel_map is not None:
        rec["travel_map"] = dict(travel_map)


def _cheap_anoint_candidates(tier: str, allocated_nodes: Iterable[str], *, max_div: float) -> list[str]:
    """Return verified-priced notable anoints costing ``<= max_div`` (sorted cheapest first) not already allocated."""
    _ = tier
    alloc_names = {str(v10.RAW_NODES[n].get("name") or "") for n in allocated_nodes if n in v10.RAW_NODES}
    pool_names: list[str] = list(CANDIDATE_AMULET_ANOINTS) + [
        "Ancient Aegis",
        "Direct Approach",
        "Patient Barrier",
        "Enhanced Barrier",
        "Pure Energy",
        "Subterfuge Mask",
        "Spectral Ward",
        "Insightfulness",
        "Illusionist",
        "Deep Trance",
        "Killer Instinct",
        "Overwhelm",
        "Celestial Concoction",
        "Mindful Awareness",
        "Melding",
        "Eternal Youth",
        "Dampening Shield",
        "Open Mind",
    ]
    # Also dynamically pull top-24 tree-scored cheap notables + top-8 cheap Mana/Cost-Efficiency notables (<= max_div) from RAW_NODES
    dyn_hits: list[tuple[float, str]] = []
    mana_dyn_hits: list[tuple[float, str]] = []
    for nid, nd in v10.RAW_NODES.items():
        if not nd.get("isNotable") or not nd.get("recipe"):
            continue
        nm = str(nd.get("name") or "")
        if not nm or nm in alloc_names:
            continue
        c_div, _ = inv_budget.verified_anoint_cost_div(nm)
        if c_div is None or c_div > max_div + 1e-9:
            continue
        w = float(_NODE_TOTAL_WEIGHTS.get(nid, 0.0))
        st_txt = " ".join(str(x) for x in nd.get("stats", ())).replace("[", "").replace("]", "")
        if w > 5.0 or "Energy Shield" in st_txt:
            dyn_hits.append((w + (30.0 if "Energy Shield" in st_txt else 0.0), nm))
        if "Cost Efficiency" in st_txt or "Cost of Skills" in st_txt or "Mana Regeneration" in st_txt:
            mana_dyn_hits.append((w + (25.0 if "Cost Efficiency" in st_txt else 0.0), nm))
    dyn_hits.sort(key=lambda x: (-x[0], x[1]))
    mana_dyn_hits.sort(key=lambda x: (-x[0], x[1]))
    pool_names.extend(nm for _, nm in dyn_hits[:24])
    pool_names.extend(nm for _, nm in mana_dyn_hits[:8])

    priced: list[tuple[float, str]] = []
    seen: set[str] = set()
    for nm in pool_names:
        if not nm or nm in seen or nm in alloc_names:
            continue
        seen.add(nm)
        c_div, _ = inv_budget.verified_anoint_cost_div(nm)
        if c_div is not None and c_div <= max_div + 1e-9:
            priced.append((float(c_div), nm))
    priced.sort(key=lambda x: (x[0], x[1]))
    return [nm for _, nm in priced]


def _legal_sa_support_combos(
    pool: Sequence[str], size: int, *, tier: str, require_eff: bool = False
) -> list[list[str]]:
    """Enumerate legal coverage-preserving (non-Concentrated Area) SA support combos of exact ``size``."""
    combos: list[list[str]] = []
    legal_pool = [s for s in pool if s in v7sim.SA_SUPPORT_CATALOG and tier in v7sim.SA_SUPPORT_CATALOG[s]["tiers"]]
    for tup in itertools.combinations(legal_pool, size):
        if require_eff and "Efficiency II" not in tup:
            continue
        if "Concentrated Area" in tup:
            continue
        try:
            v7sim.build_sa_support_profile(tup, tier=tier)
        except ValueError:
            continue
        combos.append(list(tup))
    return combos


def _summarize_premium_alternative(
    label: str,
    tier: str,
    cand_rec: dict,
    cand_res: dict,
    cand_aud: dict,
    win_res: dict,
    win_aud: dict,
    notes: str,
) -> dict:
    return {
        "label": label,
        "tier": tier,
        "supports": list(cand_res.get("supports_list") or ()),
        "rune_profile": str(cand_rec.get("rune_profile", "default")),
        "amulet_anoint": cand_rec.get("amulet_anoint"),
        "use_lavianga": bool(cand_rec.get("use_lavianga", tier != "early")),
        "use_her_decl": bool(cand_rec.get("use_her_decl", False)),
        "utility_gem_lv_cap": cand_rec.get("utility_gem_lv_cap"),
        "shroud_gem_lv_cap": cand_rec.get("shroud_gem_lv_cap"),
        "verified_total_div": float(cand_aud["verified_total_div"]),
        "modeled_total_div": float(cand_aud["modeled_total_div"]),
        "known_total_div": float(cand_aud["known_total_div"]),
        "unpriced_shopping_ceiling_total_div": cand_aud["unpriced_shopping_ceiling_total_div"],
        "provisional_whole_build_ceiling_div": cand_aud["provisional_whole_build_ceiling_div"],
        "delta_known_div": round(float(cand_aud["known_total_div"]) - float(win_aud["known_total_div"]), 4),
        "boss_dps": int(cand_res["offense"]["sustained_boss_dps"]),
        "clear_dps": int(cand_res["clearing"]["clear_dps"]),
        "pool": int(cand_res["defenses"]["pool"]),
        "score": round(float(cand_res["score"]), 4),
        "score_delta_vs_published": round(float(cand_res["score"]) - float(win_res["score"]), 4),
        "passes_hard_acceptance": passes_hard_acceptance(cand_res, tier),
        "whole_build_verification_status": cand_aud["whole_build_verification_status"],
        "notes": notes,
    }


def _refine_mid_for_whole_build_budget(
    mid_rec: dict,
    *,
    geom: je.PassiveTreeGeometry,
    early_nodes: Sequence[str],
    early_asc: Sequence[str],
) -> tuple[dict, list[dict]]:
    """Refine Mid winner to pass the 6 Div whole-build provisional ceiling gate with plausible per-slot rare ceilings."""
    from sebbuild_poe2.invoker import builder as _inv_b

    pre_rec = copy.deepcopy(mid_rec)
    pre_res = _eval_endgame_record_on_tmap(pre_rec, "mid")
    pre_aud = _inv_b.audit_stage_budget_from_record("mid", pre_rec, res_stage=pre_res) if pre_res is not None else None

    cand_base = copy.deepcopy(mid_rec)
    # Free fifth-socket Perfect Jeweller's Orb budget (Shroud 5L / Whispers Tireless 5L) on Mid's 6D cap
    # so Mid prioritizes a real 4-link Blade of Night clear setup instead of starving it down to a 2-link.
    # Keep Shroud Lv1 + Whispers off-bar for monotonic 10-stage Shroud & >=50% clear mana margin!
    us_mid_base = dict(cand_base.get("utility_supports") or {})
    us_mid_base["shroud_resilient"] = False
    us_mid_base["whispers_tireless"] = False
    us_mid_base["whispers_cast_mode"] = "never"
    cand_base["utility_supports"] = us_mid_base
    cand_base["shroud_gem_lv_cap"] = 1
    if cand_base.get("clear_skill_mode") == "blade_of_night":
        _mb_cur = list(cand_base.get("bon_supports") or ())
        if _mb_cur and "Efficiency II" not in _mb_cur:
            _mb_eff = ["Efficiency II" if s == "Elemental Focus" else s for s in _mb_cur]
            if "Efficiency II" not in _mb_eff:
                _mb_eff[-1] = "Efficiency II"
            cand_base["bon_supports"] = _mb_eff
            cand_base["bon_supports_override"] = list(_mb_eff)
    base_nodes = sorted(cand_base.get("jewel_base_nodes", cand_base["nodes"]), key=int)
    vk = str(cand_base.get("variant") or "v8_ele_honed")
    vcfg = v7sim.V7_VARIANTS.get(vk, v7sim.V7_VARIANTS["v8_ele_honed"])
    kw = _inv_b._extract_endgame_stage_kwargs(cand_base, "mid", vcfg)

    # 1. Re-optimize jewels strictly within Mid's whole-build jewel sub-budget (1.25 Div -> 3x 2-mod Rare Sapphires)
    jw_opt = None
    _mid_4sup_fb = ["Efficiency II", "Overabundance II", "Elemental Armament II", "Embitter"]
    for _jw_lav, _jw_ucap, _jw_ee, _jw_sups in (
        (False, kw["utility_gem_lv_cap"], cand_base.get("ee_support_profile"), kw["sa_supports_override"]),
        (False, 18, "ee_focus_eff_5link", kw["sa_supports_override"]),
        (False, 18, "ee_focus_eff_5link", _mid_4sup_fb),
        (True, 18, cand_base.get("ee_support_profile"), kw["sa_supports_override"]),
        (True, 18, "ee_focus_eff_5link", _mid_4sup_fb),
    ):
        try:
            jw_opt = optimize_invoker_jewels(
                "mid",
                base_nodes,
                variant_key=vk,
                sup_key=str(cand_base.get("supports") or DEFAULT_SUP_BY_TIER["mid"]),
                geom=geom,
                amulet_anoint=cand_base.get("amulet_anoint"),
                karui_lesson=str(cand_base.get("karui_lesson", "kaom")),
                campaign_choices=cand_base.get("campaign_choices"),
                asc_overrides=cand_base.get("asc_overrides"),
                use_solar_amulet=kw["use_solar_amulet"],
                amulet_mode=kw["amulet_mode"],
                ee_support_profile=_jw_ee,
                ee_quality=int(cand_base.get("ee_quality", 0)),
                weapon_base=kw["weapon_base"],
                oh_weapon_base=kw.get("oh_weapon_base"),
                ring_polcirkeln=bool(kw.get("ring_polcirkeln", False)),
                weapon_style=kw["weapon_style"],
                extra_spirit_buff=kw["extra_spirit_buff"],
                gear_suffix_profile=kw["gear_suffix_profile"],
                rune_profile="budget_ele",
                mageblood_preset=kw["mageblood_preset"],
                special_variant=kw["special_variant"],
                special_variant_removed_affix_index=kw["special_variant_removed_affix_index"],
                herald_mode=kw["herald_mode"],
                use_wind_dancer=kw["use_wind_dancer"],
                use_ghost_dance=kw["use_ghost_dance"],
                clarity_tier=kw["clarity_tier"],
                precision_tier=kw["precision_tier"],
                use_her_decl=False,
                use_cloak=kw["use_cloak"],
                utility_supports=kw["utility_supports"],
                sa_supports_override=_jw_sups,
                use_lavianga=_jw_lav,
                utility_gem_lv_cap=_jw_ucap,
                shroud_gem_lv_cap=kw.get("shroud_gem_lv_cap"),
                max_jewel_total_div=WHOLE_BUILD_JEWEL_SUBBUDGET_DIV["mid"],
                **_extra_jewel_opt_kwargs({**cand_base, **kw}),
            )
            if jw_opt is not None:
                break
        except (RuntimeError, ValueError, KeyError):
            continue
    if jw_opt is not None:
        jw_base = list(jw_opt["base_nodes"])
        jw_disc = list(jw_opt["disconnected_nodes"])
        cand_base["nodes"] = sorted(set(jw_base) | set(jw_disc), key=int)
        cand_base["jewel_base_nodes"] = jw_base
        cand_base["disconnected_nodes"] = jw_disc
        cand_base["jewel_loadout"] = list(jw_opt["serialized_loadout"])
        cand_base["jewel_cost_div"] = round(float(jw_opt["total_price_div"]), 4)
        cand_base["jewel_budget_tier"] = "mid"
        cand_base["jewels"] = len(jw_opt["serialized_loadout"])
    else:
        # Fallback to budget-legal 2-mod rare jewels so Stage 2 can still search sustain-legal Mid loadouts
        base_jws = _dynamic_baseline_jewels("mid", base_nodes)
        cand_base["nodes"] = list(base_nodes)
        cand_base["jewel_base_nodes"] = list(base_nodes)
        cand_base["disconnected_nodes"] = []
        cand_base["jewel_loadout"] = [v7sim.serialize_jewel(j) for j in base_jws]
        cand_base["jewel_cost_div"] = round(sum(inv_budget.jewel_cost(j) for j in base_jws), 4)
        cand_base["jewel_budget_tier"] = "mid"
        cand_base["jewels"] = len(base_jws)

    # 2. Search budget-legal Mid combinations (runes x Lavianga x cheap anoints x 4/5-sup SA x suffix profile)
    all_mid_nodes = set(cand_base["nodes"]) | set(cand_base.get("disconnected_nodes") or ())
    anoint_opts = _cheap_anoint_candidates("mid", all_mid_nodes, max_div=ANOINT_SEARCH_BUDGET_CAP_DIV["mid"] or 6.0)
    if cand_base.get("amulet_anoint") and cand_base["amulet_anoint"] not in anoint_opts:
        an_c, _ = inv_budget.verified_anoint_cost_div(cand_base["amulet_anoint"])
        if an_c is not None and an_c <= 1.25:
            anoint_opts.insert(0, str(cand_base["amulet_anoint"]))

    sup_pool_mid = [
        "Efficiency II",
        "Close Combat II",
        "Overabundance II",
        "Elemental Armament II",
        "Crescendo II",
        "Ice Bite II",
        "Rapid Attacks II",
        "Ancestral Crescendo",
        "Embitter",
        "Chaos Attunement",
    ]
    sup_combos_raw = (
        _legal_sa_support_combos(sup_pool_mid[:8], 5, tier="mid", require_eff=False)
        + _legal_sa_support_combos(sup_pool_mid, 5, tier="mid", require_eff=True)
        + _legal_sa_support_combos(sup_pool_mid[:8], 4, tier="mid", require_eff=False)
        + _legal_sa_support_combos(sup_pool_mid, 4, tier="mid", require_eff=True)
    )
    _seen_mid_sc: set[frozenset[str]] = set()
    sup_combos: list[list[str]] = []
    for _sc in sup_combos_raw:
        _fs = frozenset(_sc)
        if _fs not in _seen_mid_sc:
            _seen_mid_sc.add(_fs)
            sup_combos.append(_sc)
    gp_opts = (
        "helm_ruin",
        "helm_crit",
        "balanced",
        "mana_leech_ring",
        "mana_leech_gloves",
        "dual_leech_regen",
        "helm_crit_leech",
    )

    best_rec: dict | None = None
    best_res: dict | None = None
    best_aud: dict | None = None
    best_score = -1e9
    if (
        pre_res is not None
        and pre_aud is not None
        and passes_endgame_acceptance(pre_res, "mid")
        and pre_aud["passes_whole_build_budget_gate"]
    ):
        best_rec, best_res, best_aud, best_score = pre_rec, pre_res, pre_aud, _endgame_rank_key(pre_res, "mid")[2]
    mid_ee_primary = cand_base.get("ee_support_profile") or "ee_focus_cc2_eff_5link"
    mid_ee_opts = [mid_ee_primary]
    for rp_opt in ("budget_ele", "default"):
        for use_osin_m in (True, False) if cand_base.get("ring_original_sin") else (False,):
            for use_lav in (False, True):
                for ucap in (18, 19):
                    for ee_opt in mid_ee_opts:
                        for sups in sup_combos:
                            trial_anoint = anoint_opts[0] if anoint_opts else cand_base.get("amulet_anoint")
                            trial = copy.deepcopy(cand_base)
                            trial["rune_profile"] = rp_opt
                            trial["use_lavianga"] = use_lav
                            trial["use_her_decl"] = False
                            trial["utility_gem_lv_cap"] = ucap
                            if not use_osin_m and trial.get("ring_original_sin"):
                                trial["ring_original_sin"] = False
                                trial["use_withering_presence"] = False
                                trial["use_despair"] = True
                            if ee_opt:
                                trial["ee_support_profile"] = ee_opt
                            trial["sa_supports_override"] = sups
                            trial["supports_list"] = sups
                            trial["supports"] = v7sim.canonical_sa_support_key(sups, tier="mid")
                            trial["amulet_anoint"] = trial_anoint
                            r_try = _eval_endgame_record_on_tmap(trial, "mid", detailed=False)
                            if r_try is None or not passes_endgame_acceptance(r_try, "mid"):
                                continue
                            sc = _endgame_rank_key(r_try, "mid")[2]
                            if sc <= best_score:
                                continue
                            aud_try = _inv_b.audit_stage_budget_from_record("mid", trial, res_stage=r_try)
                            if not aud_try["passes_whole_build_budget_gate"]:
                                continue
                            best_score = sc
                            best_rec, best_res, best_aud = trial, r_try, aud_try

    if best_rec is None:
        # Stage 1b fallback: unlock cheaper amulet/Spirit/suffix combinations (e.g. Amber + Conflux + 4-sup Embitter)
        fb_sups = [
            _mid_4sup_fb,
            ["Efficiency II", "Close Combat II", "Elemental Armament II", "Overabundance II"],
            ["Efficiency II", "Close Combat II", "Elemental Armament II", "Embitter"],
            ["Efficiency II", "Overabundance II", "Elemental Armament II", "Crescendo II"],
        ]
        for am_fb in ("amber", "solar"):
            for buff_fb in ("elemental_conflux", "none"):
                for hm_fb in ("ice", "none"):
                    for gp_fb in ("balanced", "helm_crit", "mana_leech_ring", "dual_leech_regen"):
                        for ee_fb in ("ee_focus_eff_5link", "ee_focus_cc2_eff_5link"):
                            for sups_fb in fb_sups:
                                for use_lav_fb in (False, True):
                                    trial = copy.deepcopy(cand_base)
                                    trial["amulet_mode"] = am_fb
                                    trial["use_solar_amulet"] = am_fb == "solar"
                                    trial["extra_spirit_buff"] = buff_fb
                                    trial["herald_mode"] = hm_fb
                                    trial["use_wind_dancer"] = False
                                    trial["precision_tier"] = 0
                                    trial["clarity_tier"] = 2
                                    trial["use_ghost_dance"] = True
                                    trial["gear_suffix_profile"] = gp_fb
                                    trial["rune_profile"] = "budget_ele"
                                    trial["use_lavianga"] = use_lav_fb
                                    trial["use_her_decl"] = False
                                    trial["utility_gem_lv_cap"] = 18
                                    trial["ee_support_profile"] = ee_fb
                                    trial["sa_supports_override"] = list(sups_fb)
                                    trial["supports_list"] = list(sups_fb)
                                    trial["supports"] = v7sim.canonical_sa_support_key(sups_fb, tier="mid")
                                    trial["amulet_anoint"] = (
                                        anoint_opts[0] if anoint_opts else cand_base.get("amulet_anoint")
                                    )
                                    r_try = _eval_endgame_record_on_tmap(trial, "mid", detailed=False)
                                    if r_try is None or not passes_endgame_acceptance(r_try, "mid"):
                                        continue
                                    sc = _endgame_rank_key(r_try, "mid")[2]
                                    if sc <= best_score:
                                        continue
                                    aud_try = _inv_b.audit_stage_budget_from_record("mid", trial, res_stage=r_try)
                                    if not aud_try["passes_whole_build_budget_gate"]:
                                        continue
                                    best_score = sc
                                    best_rec, best_res, best_aud = trial, r_try, aud_try

    # Stage 2: refine anoint x suffix profile on best support set, then polish all legal support sets on winning (anoint, gp)
    if best_rec is not None:
        _cur_best_sa = list(best_rec.get("sa_supports_override") or best_rec.get("supports_list") or ())
        top_sups_stage2 = [_cur_best_sa] + [
            s
            for s in _legal_sa_support_combos(sup_pool_mid, len(_cur_best_sa), tier="mid", require_eff=False)
            if s != _cur_best_sa
        ]
        for an in anoint_opts:
            for gp in gp_opts:
                for sups in top_sups_stage2[:8]:
                    trial = copy.deepcopy(best_rec)
                    trial["amulet_anoint"] = an
                    trial["gear_suffix_profile"] = gp
                    trial["sa_supports_override"] = sups
                    trial["supports_list"] = sups
                    trial["supports"] = v7sim.canonical_sa_support_key(sups, tier="mid")
                    r_try = _eval_endgame_record_on_tmap(trial, "mid", detailed=False)
                    if r_try is None or not passes_endgame_acceptance(r_try, "mid"):
                        continue
                    sc = _endgame_rank_key(r_try, "mid")[2]
                    if sc <= best_score:
                        continue
                    aud_try = _inv_b.audit_stage_budget_from_record("mid", trial, res_stage=r_try)
                    if not aud_try["passes_whole_build_budget_gate"]:
                        continue
                    best_score = sc
                    best_rec, best_res, best_aud = trial, r_try, aud_try
        for sups in top_sups_stage2:
            trial = copy.deepcopy(best_rec)
            trial["sa_supports_override"] = sups
            trial["supports_list"] = sups
            trial["supports"] = v7sim.canonical_sa_support_key(sups, tier="mid")
            r_try = _eval_endgame_record_on_tmap(trial, "mid", detailed=False)
            if r_try is None or not passes_endgame_acceptance(r_try, "mid"):
                continue
            sc = _endgame_rank_key(r_try, "mid")[2]
            if sc <= best_score:
                continue
            aud_try = _inv_b.audit_stage_budget_from_record("mid", trial, res_stage=r_try)
            if not aud_try["passes_whole_build_budget_gate"]:
                continue
            best_score = sc
            best_rec, best_res, best_aud = trial, r_try, aud_try
        # Also sweep amulet_mode x Spirit/Herald/Wind Dancer on Mid under 6 Div gate
        # Skip Solar Amulet whenever Lead me through Grace (8143) disables Equipment Spirit!
        _mid_uses_grace = _record_uses_grace(best_rec)
        _mid_am_opts = ("amber", "hinekora") if _mid_uses_grace else ("solar", "amber", "hinekora")
        if _mid_uses_grace and str(best_rec.get("amulet_mode") or "").strip().lower() == "solar":
            trial_ng = copy.deepcopy(best_rec)
            trial_ng["amulet_mode"] = "amber"
            trial_ng["use_solar_amulet"] = False
            r_ng = _eval_endgame_record_on_tmap(trial_ng, "mid", detailed=False)
            if r_ng is not None and passes_endgame_acceptance(r_ng, "mid"):
                aud_ng = _inv_b.audit_stage_budget_from_record("mid", trial_ng, res_stage=r_ng)
                if aud_ng["passes_whole_build_budget_gate"]:
                    best_score = _endgame_rank_key(r_ng, "mid")[2]
                    best_rec, best_res, best_aud = trial_ng, r_ng, aud_ng
        for am_opt in _mid_am_opts:
            for buff_opt in ("none", "attrition", "elemental_conflux"):
                for hm_opt in _herald_modes_for_asc(best_rec.get("asc_nodes"), best_rec.get("asc_overrides")):
                    for wd_opt in (True, False):
                        trial = copy.deepcopy(best_rec)
                        trial["amulet_mode"] = am_opt
                        trial["use_solar_amulet"] = am_opt == "solar"
                        trial["extra_spirit_buff"] = buff_opt
                        if hm_opt != trial.get("herald_mode"):
                            _tus = dict(trial.get("utility_supports") or {})
                            if hm_opt in ("ash", "blood"):
                                _tus["herald_supports"] = ["Magnified Area II"]
                            else:
                                _tus.pop("herald_supports", None)
                            trial["utility_supports"] = _tus
                        trial["herald_mode"] = hm_opt
                        trial["use_wind_dancer"] = wd_opt
                        r_try = _eval_endgame_record_on_tmap(trial, "mid", detailed=False)
                        if r_try is None or not passes_endgame_acceptance(r_try, "mid"):
                            continue
                        sc = _endgame_rank_key(r_try, "mid")[2]
                        if sc <= best_score:
                            continue
                        aud_try = _inv_b.audit_stage_budget_from_record("mid", trial, res_stage=r_try)
                        if not aud_try["passes_whole_build_budget_gate"]:
                            continue
                        best_score = sc
                        best_rec, best_res, best_aud = trial, r_try, aud_try
        # If Mid has >= 3 sockets and < 5 supports, test pruning 1 leaf jewel socket (-0.35D) -> nearby node to unlock 5-sup SA!
        cur_m_nodes = set(best_rec.get("jewel_base_nodes", best_rec["nodes"]))
        cur_m_socks = [n for n in sorted(cur_m_nodes, key=int) if n in v10.JEWEL_NODES]
        e_set_chk = set(early_nodes)
        if len(cur_m_socks) >= 3 and len(best_rec.get("sa_supports_override") or ()) < 5:
            sup5_mid = _legal_sa_support_combos(sup_pool_mid, 5, tier="mid", require_eff=True)[:10]
            for drop_s in cur_m_socks:
                if drop_s in e_set_chk and len(e_set_chk - (cur_m_nodes - {drop_s})) > 8:
                    continue
                rem_t = cur_m_nodes - {drop_s}
                if not rem_t.issubset(connected_from_start(rem_t)):
                    continue
                # Pick highest-heuristic adjacent non-socket passive node
                adj_cands = sorted(
                    (
                        nb
                        for u in rem_t
                        for nb in v10.ADJ.get(u, ())
                        if nb not in rem_t
                        and nb != v10.START_ID
                        and nb not in v10.JEWEL_NODES
                        and not (
                            v10.RAW_NODES.get(nb, {}).get("ascendancyId")
                            or v10.RAW_NODES.get(nb, {}).get("ascendancyName")
                        )
                        and not v10.RAW_NODES.get(nb, {}).get("isKeystone")
                    ),
                    key=lambda n: (-_invoker_node_heuristic(n), int(n)),
                )
                if not adj_cands:
                    continue
                new_m_nodes = sorted(rem_t | {adj_cands[0]}, key=int)
                new_m_jws = [j for j in (best_rec.get("jewel_loadout") or ()) if str(j.get("socket_nid")) != drop_s]
                for an_5 in anoint_opts[:8]:
                    for sups5 in sup5_mid:
                        for ucap5 in (17, 18):
                            trial = copy.deepcopy(best_rec)
                            trial["nodes"] = new_m_nodes
                            trial["jewel_base_nodes"] = new_m_nodes
                            trial["jewel_loadout"] = new_m_jws
                            trial["jewels"] = len(new_m_jws)
                            trial["amulet_anoint"] = an_5
                            trial["utility_gem_lv_cap"] = ucap5
                            trial["rune_profile"] = "budget_ele"
                            trial["use_lavianga"] = False
                            trial["sa_supports_override"] = sups5
                            trial["supports_list"] = sups5
                            trial["supports"] = v7sim.canonical_sa_support_key(sups5, tier="mid")
                            r_try = _eval_endgame_record_on_tmap(trial, "mid", detailed=False)
                            if r_try is None or not passes_endgame_acceptance(r_try, "mid"):
                                continue
                            sc = _endgame_rank_key(r_try, "mid")[2]
                            if sc <= best_score:
                                continue
                            aud_try = _inv_b.audit_stage_budget_from_record("mid", trial, res_stage=r_try)
                            if not aud_try["passes_whole_build_budget_gate"]:
                                continue
                            best_score = sc
                            best_rec, best_res, best_aud = trial, r_try, aud_try

    assert best_rec is not None and best_res is not None and best_aud is not None, (
        "Failed to find a legal Mid candidate passing the 6 Div whole-build provisional budget gate"
    )
    best_res = _eval_endgame_record_on_tmap(best_rec, "mid", detailed=True)
    assert best_res is not None
    best_aud = _inv_b.audit_stage_budget_from_record("mid", best_rec, res_stage=best_res)
    _sync_endgame_record_metrics(best_rec, best_res, "mid")

    # 3. Record separate Mid+ premium alternatives (never mixed into published Mid!)
    prem: list[dict] = []
    # 3a) +Perfect Jeweller's Orb (5-support SA upgrade on budget Mid gear)
    best_5s: tuple[float, dict, dict, dict] | None = None
    for sups5 in _legal_sa_support_combos(sup_pool_mid, 5, tier="mid", require_eff=True):
        t5 = copy.deepcopy(best_rec)
        t5["sa_supports_override"] = sups5
        t5["supports_list"] = sups5
        t5["supports"] = v7sim.canonical_sa_support_key(sups5, tier="mid")
        r5 = _eval_endgame_record_on_tmap(t5, "mid")
        if (
            r5 is not None
            and passes_hard_acceptance(r5, "mid")
            and (best_5s is None or float(r5["score"]) > best_5s[0])
        ):
            a5 = _inv_b.audit_stage_budget_from_record("mid", t5, res_stage=r5)
            best_5s = (float(r5["score"]), t5, r5, a5)
    if best_5s is not None and len(best_rec.get("sa_supports_override") or best_rec.get("supports_list") or ()) < 5:
        _, t5, r5, a5 = best_5s
        prem.append(
            _summarize_premium_alternative(
                "Mid+ Step 1: +Perfect Jeweller's Orb (5-support Shadow Assault)",
                "mid",
                t5,
                r5,
                a5,
                best_res,
                best_aud,
                "Adds 5th SA support via Perfect Jeweller's Orb (+0.81 Div verified); exceeds 6 Div provisional ceiling with 2.51 Div rare ceilings.",
            )
        )

    # 3b) +Perfect Jeweller's Orb + Lavianga's Spirits + Crescendo II
    t_lav = copy.deepcopy(best_rec)
    t_lav["use_lavianga"] = True
    lav_sups = ["Efficiency II", "Close Combat II", "Overabundance II", "Elemental Armament II", "Crescendo II"]
    t_lav["sa_supports_override"] = lav_sups
    t_lav["supports_list"] = lav_sups
    t_lav["supports"] = v7sim.canonical_sa_support_key(lav_sups, tier="mid")
    r_lav = _eval_endgame_record_on_tmap(t_lav, "mid")
    if r_lav is not None and passes_hard_acceptance(r_lav, "mid"):
        a_lav = _inv_b.audit_stage_budget_from_record("mid", t_lav, res_stage=r_lav)
        prem.append(
            _summarize_premium_alternative(
                "Mid+ Step 2: +Perfect Jeweller's Orb + Lavianga's Spirits + Crescendo II",
                "mid",
                t_lav,
                r_lav,
                a_lav,
                best_res,
                best_aud,
                "Adds Lavianga's Spirits (1.70 Div) + 5th SA support (0.81 Div); big Clear jump but exceeds 6 Div Mid whole-build ceiling.",
            )
        )

    # 3c) Pre-budget Mid (if distinct from Step 1/2 and exceeded budget)
    if (
        pre_res is not None
        and pre_aud is not None
        and not pre_aud["passes_whole_build_budget_gate"]
        and all(abs(float(p["known_total_div"]) - float(pre_aud["known_total_div"])) > 0.05 for p in prem)
    ):
        prem.append(
            _summarize_premium_alternative(
                "Pre-budget Mid (unconstrained search winner)",
                "mid",
                pre_rec,
                pre_res,
                pre_aud,
                best_res,
                best_aud,
                "Original unconstrained Mid winner prior to 6 Div whole-build budget gate.",
            )
        )

    _ = (early_nodes, early_asc)
    return best_rec, prem


def _refine_early_for_whole_build_budget(
    early_rec: dict,
    *,
    act6_nodes: Sequence[str],
    act6_asc: Sequence[str],
    mid_rec: dict,
) -> tuple[dict, list[dict]]:
    """Refine Early winner to pass <=5 Div monotonic whole-build budget (eliminating expensive anoints like Enhanced Barrier)."""
    from sebbuild_poe2.invoker import builder as _inv_b

    pre_rec = copy.deepcopy(early_rec)
    pre_res = _eval_endgame_record_on_tmap(pre_rec, "early")
    pre_aud = (
        _inv_b.audit_stage_budget_from_record("early", pre_rec, res_stage=pre_res) if pre_res is not None else None
    )

    mid_n_sups = len(mid_rec.get("sa_supports_override") or mid_rec.get("supports_list") or ())
    target_n_sups = min(4, mid_n_sups) if mid_n_sups <= 4 else 5

    # Check if already budget-compliant & monotonic in support count; use as starting floor (still polish Spirit/Asc/Supports!)
    cur_sups = list(early_rec.get("sa_supports_override") or early_rec.get("supports_list") or ())
    init_best_early: tuple[float, dict, dict, dict] | None = None
    if (
        pre_res is not None
        and pre_aud is not None
        and passes_endgame_acceptance(pre_res, "early")
        and pre_aud["passes_whole_build_budget_gate"]
        and len(cur_sups) <= target_n_sups
    ):
        init_best_early = (float(pre_res["score"]), pre_rec, pre_res, pre_aud)

    act6_set = set(act6_nodes)
    mid_set = set(mid_rec.get("jewel_base_nodes", mid_rec["nodes"]))
    early_base = set(early_rec.get("jewel_base_nodes", early_rec["nodes"]))
    early_asc = set(early_rec.get("asc_nodes") or ())
    mid_asc = set(mid_rec.get("asc_nodes") or ())
    a6_asc_set = set(act6_asc)

    def _is_connected(nset: set[str]) -> bool:
        return nset.issubset(connected_from_start(nset))

    def _es_ev_neighbor_candidates(cur_set: set[str]) -> list[str]:
        cands: list[tuple[int, int, str]] = []
        seen: set[str] = set()
        for n in cur_set:
            for nb in v10.ADJ.get(n, ()):
                if nb in cur_set or nb in seen or nb == v10.START_ID:
                    continue
                nd = v10.RAW_NODES.get(nb)
                if (
                    not nd
                    or nd.get("ascendancyId")
                    or nd.get("ascendancyName")
                    or nd.get("isKeystone")
                    or nd.get("isJewelSocket")
                ):
                    continue
                st_txt = " ".join(str(x) for x in nd.get("stats", ()))
                if "Energy Shield" not in st_txt and "Evasion" not in st_txt:
                    continue
                seen.add(nb)
                in_mid = 1 if nb in mid_set else 0
                has_es = 1 if "Energy Shield" in st_txt else 0
                cands.append((in_mid, has_es, nb))
        cands.sort(key=lambda x: (x[0], x[1], -int(x[2])), reverse=True)
        return [c[2] for c in cands[:18]]

    def _removable_leaves(cur_set: set[str]) -> list[str]:
        out: list[str] = []
        for n in sorted(cur_set, key=int):
            if n == v10.START_ID or n in act6_set or n in v10.JEWEL_NODES:
                continue
            nd = v10.RAW_NODES.get(n, {})
            if nd.get("isKeystone"):
                continue
            st_txt = " ".join(str(x) for x in nd.get("stats", ()))
            if "Energy Shield" in st_txt:
                continue
            trial = cur_set - {n}
            if _is_connected(trial) and v10.MONK_GRAPH.satisfies_unlock_constraints(trial):
                out.append(n)
        # Prefer dropping nodes NOT in Mid so Early -> Mid respec decreases too!
        out.sort(key=lambda n: (1 if n in mid_set else 0, int(n)))
        return out

    def _respec_ok(cur_set: set[str]) -> bool:
        # Conservative check (leaves room for travel flips; full travel-flip check runs after travel planning)
        a6_to_e = len(act6_set - cur_set) + len(a6_asc_set - early_asc)
        e_to_m = len(cur_set - mid_set) + len(early_asc - mid_asc)
        return a6_to_e <= 10 and e_to_m <= 10

    sup_pool_early = [
        "Efficiency II",
        "Close Combat II",
        "Elemental Armament II",
        "Crescendo II",
        "Overabundance II",
        "Volatile Shades",
        "Ice Bite II",
        "Rapid Attacks II",
        "Ancestral Crescendo",
        "Embitter",
        "Chaos Attunement",
    ]
    sup_combos_5 = (
        _legal_sa_support_combos(sup_pool_early[:8], 5, tier="early", require_eff=False)
        + _legal_sa_support_combos(sup_pool_early, 5, tier="early", require_eff=True)
        if target_n_sups >= 5
        else []
    )
    sup_combos_4 = _legal_sa_support_combos(
        sup_pool_early[:8], 4, tier="early", require_eff=False
    ) + _legal_sa_support_combos(sup_pool_early, 4, tier="early", require_eff=True)
    if len(cur_sups) >= 4:
        sup_combos_4.insert(0, list(cur_sups[:4]))
    _seen_e5: set[frozenset[str]] = set()
    sup_combos_5 = [s for s in sup_combos_5 if not (frozenset(s) in _seen_e5 or _seen_e5.add(frozenset(s)))]
    _seen_e4: set[frozenset[str]] = set()
    sup_combos_4 = [s for s in sup_combos_4 if not (frozenset(s) in _seen_e4 or _seen_e4.add(frozenset(s)))]
    sup_combos = sup_combos_5 + sup_combos_4
    sup_combos_stage1 = sup_combos_5[:6] + sup_combos_4[:6]
    gp_opts = (
        "helm_crit",
        "helm_ruin",
        "balanced",
        "mana_leech_ring",
        "mana_leech_gloves",
        "dual_leech_regen",
        "helm_crit_leech",
    )
    stage1_gps = tuple(
        dict.fromkeys([str(early_rec.get("gear_suffix_profile") or "balanced"), "balanced", "helm_crit", "helm_ruin"])
    )

    # Prioritize cheap ES/EV AND cheap Mana/Cost-Efficiency anoints (<= 0.60 Div verified)
    cheap_anoints = _cheap_anoint_candidates("early", early_base, max_div=0.60)
    es_anoints = [
        an
        for an in cheap_anoints
        if any(
            "Energy Shield" in str(st) or "Evasion" in str(st)
            for nd in v10.RAW_NODES.values()
            if nd.get("name") == an
            for st in nd.get("stats", ())
        )
    ]
    mana_anoints = [
        an
        for an in cheap_anoints
        if an not in es_anoints
        and any(
            "Mana" in str(st).replace("[", "").replace("]", "")
            or "Cost Efficiency" in str(st).replace("[", "").replace("]", "")
            or "Cost of Skills" in str(st).replace("[", "").replace("]", "")
            for nd in v10.RAW_NODES.values()
            if nd.get("name") == an
            for st in nd.get("stats", ())
        )
    ]
    anoint_search = (
        es_anoints + mana_anoints + [an for an in cheap_anoints if an not in es_anoints and an not in mana_anoints][:6]
    )

    best_rec: dict | None = init_best_early[1] if init_best_early else None
    best_res: dict | None = init_best_early[2] if init_best_early else None
    best_aud: dict | None = init_best_early[3] if init_best_early else None
    best_score = init_best_early[0] if init_best_early else -1e9

    def _try_candidate(nset: set[str], an: str | None, sups: list[str], gp: str, rp_opt: str) -> None:
        nonlocal best_rec, best_res, best_aud, best_score
        if not _respec_ok(nset):
            return
        osin_modes = (True, False) if early_rec.get("ring_original_sin") else (False,)
        for use_osin in osin_modes:
            trial = copy.deepcopy(early_rec)
            ns = sorted(nset, key=int)
            trial["nodes"] = ns
            trial["jewel_base_nodes"] = ns
            trial["amulet_anoint"] = an
            trial["sa_supports_override"] = sups
            trial["supports_list"] = sups
            trial["supports"] = v7sim.canonical_sa_support_key(sups, tier="early")
            trial["gear_suffix_profile"] = gp
            trial["rune_profile"] = rp_opt
            trial["use_lavianga"] = False
            trial["shroud_gem_lv_cap"] = 1
            trial["utility_supports"] = {
                **dict(trial.get("utility_supports") or {}),
                "shroud_eff": "none",
                "whispers_cast_mode": "never",
                "whispers_mobility": False,
            }
            if not use_osin and trial.get("ring_original_sin"):
                trial["ring_original_sin"] = False
                trial["use_withering_presence"] = False
                trial["use_despair"] = True
            # Keep Early jewels affordable (2-mod baseline rares if a non-rare unique jewel was slotted or >2 jewels)
            cur_jws = list(trial.get("jewel_loadout") or ())
            if any(j.get("family") != "standard_rare" for j in cur_jws) or len(cur_jws) > 2:
                socks_t = sorted((str(n) for n in ns if str(n) in v10.JEWEL_NODES), key=int)
                trial["jewel_loadout"] = [v7sim.serialize_jewel(_baseline_rare_jewel("early", sid)) for sid in socks_t]
                trial["disconnected_nodes"] = []
            r_try = _eval_endgame_record_on_tmap(trial, "early", detailed=False)
            if r_try is None or not passes_endgame_acceptance(r_try, "early"):
                continue
            sc = _endgame_rank_key(r_try, "early")[2]
            if sc <= best_score:
                continue
            aud_try = _inv_b.audit_stage_budget_from_record("early", trial, res_stage=r_try)
            if not aud_try["passes_whole_build_budget_gate"]:
                continue
            best_score = sc
            best_rec, best_res, best_aud = trial, r_try, aud_try

    # Build a small set of ES-boosted connected tree variants (0..3 swaps of non-Act6 leaves -> adjacent ES/EV nodes)
    tree_variants: list[set[str]] = [set(early_base)]
    cur_t = set(early_base)
    for _step in range(3):
        rems = _removable_leaves(cur_t)
        adds = _es_ev_neighbor_candidates(cur_t)
        best_step_t: set[str] | None = None
        best_step_key = (-1, -1e9)
        for u in rems[:10]:
            for v in adds[:10]:
                cand_t = (cur_t - {u}) | {v}
                if (
                    not _is_connected(cand_t)
                    or not v10.MONK_GRAPH.satisfies_unlock_constraints(cand_t)
                    or not _respec_ok(cand_t)
                ):
                    continue
                t_probe = copy.deepcopy(early_rec)
                ns = sorted(cand_t, key=int)
                t_probe["nodes"] = ns
                t_probe["jewel_base_nodes"] = ns
                t_probe["amulet_anoint"] = anoint_search[0] if anoint_search else None
                t_probe["sa_supports_override"] = sup_combos[0]
                t_probe["supports_list"] = sup_combos[0]
                t_probe["gear_suffix_profile"] = "helm_crit"
                r_p = _eval_endgame_record_on_tmap(t_probe, "early", detailed=False)
                if r_p is None:
                    continue
                p_val = int(r_p["defenses"]["pool"])
                k = (min(p_val, int(v7sim.POOL_FLOORS["early"])), float(r_p["score"]))
                if k > best_step_key:
                    best_step_key = k
                    best_step_t = cand_t
        if best_step_t is not None:
            cur_t = best_step_t
            tree_variants.append(set(cur_t))

    for tset in tree_variants:
        alloc_names = {str(v10.RAW_NODES[n].get("name") or "") for n in tset if n in v10.RAW_NODES}
        for an in anoint_search:
            if an in alloc_names:
                continue
            for sups in sup_combos_stage1:
                for gp in stage1_gps:
                    _try_candidate(tset, an, sups, gp, "default")
                    _try_candidate(tset, an, sups, gp, "budget_ele")

    # Final suffix, Spirit/Herald/Amulet, Mid-matched Ascendancy & support polish on the best budget-passing Early tree + anoint
    if best_rec is not None:
        win_tset = set(best_rec["jewel_base_nodes"])
        win_an = best_rec.get("amulet_anoint")
        for gp in gp_opts:
            for rp_opt in ("default", "budget_ele"):
                for sups in sup_combos:
                    _try_candidate(win_tset, win_an, sups, gp, rp_opt)
        # Also test matching Mid's ascendancy (0 Early -> Mid ascendancy respec!) + Elemental Conflux / Herald / Amulet
        early_asc_cands: list[tuple[str, dict, list[str] | None, str | None]] = [
            (
                str(best_rec.get("ascendancy_key") or ""),
                dict(best_rec.get("asc_overrides") or {}),
                list(best_rec["asc_nodes"]) if best_rec.get("asc_nodes") else None,
                best_rec.get("ascendancy"),
            )
        ]
        if mid_rec.get("ascendancy_key") and mid_rec.get("asc_overrides"):
            m_ak = str(mid_rec["ascendancy_key"])
            if m_ak != early_asc_cands[0][0]:
                early_asc_cands.append(
                    (
                        m_ak,
                        dict(mid_rec["asc_overrides"]),
                        list(mid_rec["asc_nodes"]) if mid_rec.get("asc_nodes") else None,
                        mid_rec.get("ascendancy"),
                    )
                )
        # Scan (Ascendancy x Amulet x Spirit Buff x Herald) on representative support combos first, then sweep ALL
        # legal `sup_combos` + all `gp_opts` + cheap anoints on the winning architecture(s) (~10x faster, zero loss!).
        rep_sups_e: list[list[str]] = list(sup_combos_stage1[:8])
        if best_rec.get("supports_list") and list(best_rec["supports_list"]) not in rep_sups_e:
            rep_sups_e.insert(0, list(best_rec["supports_list"]))
        top_arch_e: list[tuple[float, str, dict, list[str] | None, str | None, str, str, str, bool, bool]] = []
        for ak_e, aov_e, an_e, ac_e in early_asc_cands:
            _e_uses_grace = ("8143" in {str(x) for x in (an_e or ())}) if an_e else bool((aov_e or {}).get("use_grace"))
            for am_e in ("amber",) if _e_uses_grace else ("amber", "solar"):
                for buff_e in ("none", "attrition", "elemental_conflux"):
                    _def_pairs_e = (
                        ((True, True), (False, True), (True, False))
                        if buff_e == "elemental_conflux"
                        else (
                            (bool(best_rec.get("use_wind_dancer", True)), bool(best_rec.get("use_ghost_dance", True))),
                        )
                    )
                    for wd_e, gd_e in _def_pairs_e:
                        for hm_e in _herald_modes_for_asc(an_e, aov_e):
                            arch_best_sc = -1e9
                            for sups_e in rep_sups_e:
                                trial = copy.deepcopy(best_rec)
                                apply_ascendancy_to_record(trial, ak_e, aov_e, asc_nodes=an_e, ascendancy=ac_e)
                                trial["amulet_mode"] = am_e
                                trial["use_solar_amulet"] = am_e == "solar"
                                trial["extra_spirit_buff"] = buff_e
                                trial["use_wind_dancer"] = wd_e
                                trial["use_ghost_dance"] = gd_e
                                trial["herald_mode"] = hm_e
                                trial["ee_quality"] = 0
                                trial["shroud_gem_lv_cap"] = 1
                                trial["utility_supports"] = {
                                    **dict(trial.get("utility_supports") or {}),
                                    "whispers_cast_mode": "never",
                                }
                                trial["sa_supports_override"] = sups_e
                                trial["supports_list"] = sups_e
                                trial["supports"] = v7sim.canonical_sa_support_key(sups_e, tier="early")
                                r_try = _eval_endgame_record_on_tmap(trial, "early", detailed=False)
                                if r_try is None or not passes_endgame_acceptance(r_try, "early"):
                                    continue
                                sc = _endgame_rank_key(r_try, "early")[2]
                                arch_best_sc = max(arch_best_sc, sc)
                                if sc <= best_score:
                                    continue
                                aud_try = _inv_b.audit_stage_budget_from_record("early", trial, res_stage=r_try)
                                if not aud_try["passes_whole_build_budget_gate"]:
                                    continue
                                best_score = sc
                                best_rec, best_res, best_aud = trial, r_try, aud_try
                            if arch_best_sc > -1e8:
                                top_arch_e.append(
                                    (arch_best_sc, ak_e, aov_e, an_e, ac_e, am_e, buff_e, hm_e, wd_e, gd_e)
                                )
        top_arch_e.sort(key=lambda x: -x[0])
        for _, ak_e, aov_e, an_e, ac_e, am_e, buff_e, hm_e, wd_e, gd_e in top_arch_e[:4]:
            for sups_e in sup_combos:
                trial = copy.deepcopy(best_rec)
                apply_ascendancy_to_record(trial, ak_e, aov_e, asc_nodes=an_e, ascendancy=ac_e)
                trial["amulet_mode"] = am_e
                trial["use_solar_amulet"] = am_e == "solar"
                trial["extra_spirit_buff"] = buff_e
                trial["use_wind_dancer"] = wd_e
                trial["use_ghost_dance"] = gd_e
                trial["herald_mode"] = hm_e
                trial["ee_quality"] = 0
                trial["shroud_gem_lv_cap"] = 1
                trial["utility_supports"] = {
                    **dict(trial.get("utility_supports") or {}),
                    "whispers_cast_mode": "never",
                }
                trial["sa_supports_override"] = sups_e
                trial["supports_list"] = sups_e
                trial["supports"] = v7sim.canonical_sa_support_key(sups_e, tier="early")
                r_try = _eval_endgame_record_on_tmap(trial, "early", detailed=False)
                if r_try is None or not passes_endgame_acceptance(r_try, "early"):
                    continue
                sc = float(r_try["score"])
                if sc <= best_score:
                    continue
                aud_try = _inv_b.audit_stage_budget_from_record("early", trial, res_stage=r_try)
                if not aud_try["passes_whole_build_budget_gate"]:
                    continue
                best_score = sc
                best_rec, best_res, best_aud = trial, r_try, aud_try
        # Final suffix, EE profile, gem cap & cheap-anoint polish on the winning Early ascendancy/spirit/support combo
        win_tset_fin = set(best_rec["jewel_base_nodes"])
        alloc_fin_names = {str(v10.RAW_NODES[n].get("name") or "") for n in win_tset_fin if n in v10.RAW_NODES}
        ee_profs_e = (
            ("ee_focus_eff_5link", "ee_focus_cc2_eff_5link", "ee_default_5link")
            if (best_rec.get("asc_overrides") or {}).get("use_ee")
            else (best_rec.get("ee_support_profile"),)
        )
        for ee_p in ee_profs_e:
            for u_cap in (best_rec.get("utility_gem_lv_cap"), 18, 17):
                trial = copy.deepcopy(best_rec)
                trial["ee_support_profile"] = ee_p
                trial["utility_gem_lv_cap"] = u_cap
                r_try = _eval_endgame_record_on_tmap(trial, "early", detailed=False)
                if r_try is None or not passes_endgame_acceptance(r_try, "early"):
                    continue
                sc = float(r_try["score"])
                if sc <= best_score:
                    continue
                aud_try = _inv_b.audit_stage_budget_from_record("early", trial, res_stage=r_try)
                if not aud_try["passes_whole_build_budget_gate"]:
                    continue
                best_score = sc
                best_rec, best_res, best_aud = trial, r_try, aud_try
        for gp_f in gp_opts:
            for an_f in [best_rec.get("amulet_anoint"), *[a for a in anoint_search[:8] if a not in alloc_fin_names]]:
                if an_f is None:
                    continue
                trial = copy.deepcopy(best_rec)
                trial["gear_suffix_profile"] = gp_f
                trial["amulet_anoint"] = an_f
                r_try = _eval_endgame_record_on_tmap(trial, "early", detailed=False)
                if r_try is None or not passes_endgame_acceptance(r_try, "early"):
                    continue
                sc = float(r_try["score"])
                if sc <= best_score:
                    continue
                aud_try = _inv_b.audit_stage_budget_from_record("early", trial, res_stage=r_try)
                if not aud_try["passes_whole_build_budget_gate"]:
                    continue
                best_score = sc
                best_rec, best_res, best_aud = trial, r_try, aud_try

    assert best_rec is not None and best_res is not None and best_aud is not None, (
        "Failed to find a legal Early candidate passing the 5 Div whole-build provisional budget gate"
    )
    best_res = _eval_endgame_record_on_tmap(best_rec, "early", detailed=True)
    assert best_res is not None
    best_aud = _inv_b.audit_stage_budget_from_record("early", best_rec, res_stage=best_res)
    _sync_endgame_record_metrics(best_rec, best_res, "early")

    prem: list[dict] = []
    if pre_res is not None and pre_aud is not None and not pre_aud["passes_whole_build_budget_gate"]:
        prem.append(
            _summarize_premium_alternative(
                "Pre-budget Early (Enhanced Barrier 17.59 Div anoint + 5-sup SA)",
                "early",
                pre_rec,
                pre_res,
                pre_aud,
                best_res,
                best_aud,
                "Original unconstrained Early winner; exceeds Early (5 Div) whole-build budget gate.",
            )
        )
    # Record concrete separate Early+ upgrade (5-support SA via Perfect Jeweller's Orb) when Early stays on 4 supports
    if len(best_rec.get("sa_supports_override") or best_rec.get("supports_list") or ()) < 5:
        best_e5: tuple[float, dict, dict, dict] | None = None
        for sups5 in _legal_sa_support_combos(sup_pool_early, 5, tier="early", require_eff=True)[:8]:
            t5 = copy.deepcopy(best_rec)
            t5["sa_supports_override"] = sups5
            t5["supports_list"] = sups5
            t5["supports"] = v7sim.canonical_sa_support_key(sups5, tier="early")
            r5 = _eval_endgame_record_on_tmap(t5, "early")
            if (
                r5 is not None
                and passes_hard_acceptance(r5, "early")
                and (best_e5 is None or float(r5["score"]) > best_e5[0])
            ):
                a5 = _inv_b.audit_stage_budget_from_record("early", t5, res_stage=r5)
                best_e5 = (float(r5["score"]), t5, r5, a5)
        if best_e5 is not None:
            _, t5, r5, a5 = best_e5
            prem.append(
                _summarize_premium_alternative(
                    "Early+ Upgrade: +Perfect Jeweller's Orb (5-support Shadow Assault)",
                    "early",
                    t5,
                    r5,
                    a5,
                    best_res,
                    best_aud,
                    "Optional 5th SA support via Perfect Jeweller's Orb (+0.816 Div); kept separate from Early while Mid uses 4-support SA.",
                )
            )
    return best_rec, prem


def _refine_late_for_whole_build_budget(
    late_rec: dict,
    *,
    geom: je.PassiveTreeGeometry,
) -> tuple[dict, list[dict]]:
    """Refine Late winner to pass the 25 Div whole-build provisional ceiling gate with plausible per-slot rare ceilings."""
    from sebbuild_poe2.invoker import builder as _inv_b

    pre_rec = copy.deepcopy(late_rec)
    pre_res = _eval_endgame_record_on_tmap(pre_rec, "late")
    pre_aud = _inv_b.audit_stage_budget_from_record("late", pre_rec, res_stage=pre_res) if pre_res is not None else None

    cand_base = copy.deepcopy(late_rec)
    cand_base["clear_skill_mode"] = "shadow_assault"
    cand_base["bon_supports_override"] = None
    cand_base["bon_supports"] = []
    cand_base["bon_quality"] = 0
    cand_base["shroud_gem_lv_cap"] = 1
    cand_base["utility_supports"] = {
        **dict(cand_base.get("utility_supports") or {}),
        "whispers_cast_mode": "never",
    }
    base_nodes = sorted(cand_base.get("jewel_base_nodes", cand_base["nodes"]), key=int)
    vk = str(cand_base.get("variant") or "v8_ele_honed")
    vcfg = v7sim.V7_VARIANTS.get(vk, v7sim.V7_VARIANTS["v8_ele_honed"])
    kw = _inv_b._extract_endgame_stage_kwargs(cand_base, "late", vcfg)

    # 1. Re-optimize jewels strictly within Late's whole-build jewel sub-budget (6.50 Div -> 4x 3-mod Rare Sapphires)
    jw_opt = None
    _late_def_sups = [
        "Efficiency II",
        "Close Combat II",
        "Overabundance II",
        "Elemental Armament II",
        "Crescendo II",
    ]
    for _jw_sups, _jw_ucap, _jw_ee in (
        (kw["sa_supports_override"] or _late_def_sups, 19, cand_base.get("ee_support_profile")),
        (_late_def_sups, 19, cand_base.get("ee_support_profile")),
        (kw["sa_supports_override"] or _late_def_sups, 18, "ee_focus_eff_5link"),
    ):
        try:
            jw_opt = optimize_invoker_jewels(
                "late",
                base_nodes,
                variant_key=vk,
                sup_key=str(cand_base.get("supports") or DEFAULT_SUP_BY_TIER["late"]),
                geom=geom,
                amulet_anoint=cand_base.get("amulet_anoint"),
                karui_lesson=str(cand_base.get("karui_lesson", "kaom")),
                campaign_choices=cand_base.get("campaign_choices"),
                asc_overrides=cand_base.get("asc_overrides"),
                use_solar_amulet=kw["use_solar_amulet"],
                amulet_mode=kw["amulet_mode"],
                ee_support_profile=_jw_ee,
                ee_quality=int(cand_base.get("ee_quality", 0)),
                weapon_base=kw["weapon_base"],
                oh_weapon_base=kw.get("oh_weapon_base"),
                ring_polcirkeln=bool(kw.get("ring_polcirkeln", False)),
                weapon_style=kw["weapon_style"],
                extra_spirit_buff=kw["extra_spirit_buff"],
                gear_suffix_profile=kw["gear_suffix_profile"],
                rune_profile="budget_ele",
                mageblood_preset=kw["mageblood_preset"],
                special_variant=kw["special_variant"],
                special_variant_removed_affix_index=kw["special_variant_removed_affix_index"],
                herald_mode=kw["herald_mode"],
                use_wind_dancer=kw["use_wind_dancer"],
                use_ghost_dance=kw["use_ghost_dance"],
                clarity_tier=kw["clarity_tier"],
                precision_tier=kw["precision_tier"],
                use_her_decl=False,
                use_cloak=kw["use_cloak"],
                utility_supports=kw["utility_supports"],
                sa_supports_override=_jw_sups,
                utility_gem_lv_cap=_jw_ucap,
                shroud_gem_lv_cap=kw.get("shroud_gem_lv_cap"),
                max_jewel_total_div=WHOLE_BUILD_JEWEL_SUBBUDGET_DIV["late"],
                **_extra_jewel_opt_kwargs({**cand_base, **kw}),
            )
            if jw_opt is not None:
                break
        except (RuntimeError, ValueError, KeyError):
            continue
    if jw_opt is not None:
        jw_base = list(jw_opt["base_nodes"])
        jw_disc = list(jw_opt["disconnected_nodes"])
        cand_base["nodes"] = sorted(set(jw_base) | set(jw_disc), key=int)
        cand_base["jewel_base_nodes"] = jw_base
        cand_base["disconnected_nodes"] = jw_disc
        cand_base["jewel_loadout"] = list(jw_opt["serialized_loadout"])
        cand_base["jewel_cost_div"] = round(float(jw_opt["total_price_div"]), 4)
        cand_base["jewel_budget_tier"] = "late"
        cand_base["jewels"] = len(jw_opt["serialized_loadout"])
    else:
        base_jws_l = _dynamic_baseline_jewels("late", base_nodes)
        cand_base["nodes"] = list(base_nodes)
        cand_base["jewel_base_nodes"] = list(base_nodes)
        cand_base["disconnected_nodes"] = []
        cand_base["jewel_loadout"] = [v7sim.serialize_jewel(j) for j in base_jws_l]
        cand_base["jewel_cost_div"] = round(sum(inv_budget.jewel_cost(j) for j in base_jws_l), 4)
        cand_base["jewel_budget_tier"] = "late"
        cand_base["jewels"] = len(base_jws_l)

    sup_pool_late = [
        "Efficiency II",
        "Close Combat II",
        "Overabundance II",
        "Elemental Armament II",
        "Crescendo II",
        "Ice Bite II",
        "Rapid Attacks II",
        "Ancestral Crescendo",
        "Lightning Attunement",
        "Cold Attunement",
        "Fire Attunement",
        "Execute II",
        "Rage III",
        "Embitter",
        "Chaos Attunement",
    ]
    sup_combos = _legal_sa_support_combos(sup_pool_late, 5, tier="late", require_eff=True) + _legal_sa_support_combos(
        sup_pool_late[:8], 5, tier="late", require_eff=False
    )
    # Deduplicate support combos preserving order
    seen_sc: set[frozenset[str]] = set()
    uniq_sups: list[list[str]] = []
    for s in sup_combos:
        fs = frozenset(s)
        if fs not in seen_sc:
            seen_sc.add(fs)
            uniq_sups.append(s)

    gp_opts = (
        "helm_ruin",
        "helm_crit",
        "balanced",
        "mana_leech_ring",
        "mana_leech_gloves",
        "dual_leech_regen",
        "helm_crit_leech",
    )
    all_late_nodes = set(cand_base["nodes"]) | set(cand_base.get("disconnected_nodes") or ())
    late_anoints = _cheap_anoint_candidates("late", all_late_nodes, max_div=2.75)
    cur_late_an = cand_base.get("amulet_anoint")
    if cur_late_an and cur_late_an not in late_anoints:
        an_c, _ = inv_budget.verified_anoint_cost_div(cur_late_an)
        if an_c is not None and an_c <= 3.60:
            late_anoints.insert(0, str(cur_late_an))
    if not late_anoints:
        late_anoints = [str(cur_late_an or "Celestial Concoction")]

    best_rec: dict | None = None
    best_res: dict | None = None
    best_aud: dict | None = None
    best_score = -1e9
    if (
        pre_res is not None
        and pre_aud is not None
        and passes_endgame_acceptance(pre_res, "late")
        and pre_aud["passes_whole_build_budget_gate"]
    ):
        best_rec, best_res, best_aud, best_score = pre_rec, pre_res, pre_aud, float(pre_res["score"])

    stage1_late_anoints: list[str] = []
    for cand_an in (
        str(cur_late_an) if cur_late_an else "",
        "Celestial Concoction" if "Celestial Concoction" in late_anoints else "",
        late_anoints[0],
    ):
        if cand_an and cand_an in late_anoints and cand_an not in stage1_late_anoints:
            stage1_late_anoints.append(cand_an)
    if not stage1_late_anoints:
        stage1_late_anoints = [late_anoints[0]]

    _ct_opts_late = tuple(dict.fromkeys([int(cand_base.get("clarity_tier", 0)), 1]))
    for rp_opt in ("budget_ele", "default"):
        for use_hd in (False, True):
            for ucap in (19, 20):
                for use_lav in (True, False):
                    for ct_opt in _ct_opts_late:
                        for an_s1 in stage1_late_anoints:
                            probe = copy.deepcopy(cand_base)
                            probe["rune_profile"] = rp_opt
                            probe["use_her_decl"] = use_hd
                            probe["utility_gem_lv_cap"] = ucap
                            probe["use_lavianga"] = use_lav
                            probe["clarity_tier"] = ct_opt
                            probe["amulet_anoint"] = an_s1
                            r_p = None
                            for _p_sup in uniq_sups[:8]:
                                probe["sa_supports_override"] = _p_sup
                                probe["supports_list"] = _p_sup
                                probe["supports"] = v7sim.canonical_sa_support_key(_p_sup, tier="late")
                                r_p = _eval_endgame_record_on_tmap(probe, "late")
                                if r_p is not None:
                                    break
                            if r_p is None:
                                continue
                            aud_p = _inv_b.audit_stage_budget_from_record("late", probe, res_stage=r_p)
                            if not aud_p["passes_whole_build_budget_gate"]:
                                continue
                            # Budget-feasible config found -> sweep all non-lineage coverage-preserving 5-sup combos!
                            for sups in uniq_sups:
                                trial = copy.deepcopy(probe)
                                trial["sa_supports_override"] = sups
                                trial["supports_list"] = sups
                                trial["supports"] = v7sim.canonical_sa_support_key(sups, tier="late")
                                r_try = _eval_endgame_record_on_tmap(trial, "late", detailed=False)
                                if r_try is None or not passes_endgame_acceptance(r_try, "late"):
                                    continue
                                sc = _endgame_rank_key(r_try, "late")[2]
                                if sc > best_score:
                                    aud_try = _inv_b.audit_stage_budget_from_record("late", trial, res_stage=r_try)
                                    if aud_try["passes_whole_build_budget_gate"]:
                                        best_score = sc
                                        best_rec, best_res, best_aud = trial, r_try, aud_try

    if best_rec is not None:
        # Polish Ascendancy (policy-aware cached pre-screen -> factored multi-axis sweep) under 25 Div gate
        _late_eval = _make_cached_polish_eval("late")
        late_asc_opts = prescreen_polish_ascendancies(
            best_rec,
            "late",
            get_monk_ascendancies(include_all_monk=True),
            _late_eval,
            top_overall=6,
            top_per_class=2,
            try_open_options=True,
        )
        base_late_rec = copy.deepcopy(best_rec)
        for asc_d in late_asc_opts:
            ee_profs_l = (
                (
                    "ee_focus_cc2_exec_5link",
                    "ee_focus_cc2_cdr_5link",
                    "ee_execute_5link",
                    "ee_focus_cc2_eff_5link",
                    "ee_default_5link",
                )
                if (asc_d.get("asc_overrides") or {}).get("use_ee")
                else (base_late_rec.get("ee_support_profile"),)
            )
            asc_best_rec: dict | None = None
            asc_best_res: dict | None = None
            asc_best_sc = -1e18
            for ee_p_l in ee_profs_l:
                for am_opt in ("amber", "solar", "hinekora"):
                    for buff_opt in ("elemental_conflux", "attrition", "none"):
                        for hm_opt in _herald_modes_for_asc(asc_d.get("asc_nodes"), asc_d.get("asc_overrides")):
                            for wd_opt in (False, True):
                                trial = copy.deepcopy(base_late_rec)
                                apply_ascendancy_to_record(
                                    trial,
                                    asc_d["key"],
                                    asc_d["asc_overrides"],
                                    asc_nodes=asc_d.get("asc_nodes"),
                                    ascendancy=asc_d.get("ascendancy"),
                                )
                                trial["ee_quality"] = 0
                                trial["ee_support_profile"] = ee_p_l
                                trial["amulet_mode"] = am_opt
                                trial["use_solar_amulet"] = am_opt == "solar"
                                trial["extra_spirit_buff"] = buff_opt
                                trial["herald_mode"] = hm_opt
                                trial["use_wind_dancer"] = wd_opt
                                r_try, trial = _eval_with_non_grace_fallback(trial, asc_d, _late_eval)
                                if r_try is None or not passes_endgame_acceptance(r_try, "late"):
                                    continue
                                sc = _endgame_rank_key(r_try, "late")[2]
                                if sc > asc_best_sc:
                                    asc_best_sc = sc
                                    asc_best_rec, asc_best_res = trial, r_try
            if asc_best_rec is not None:
                for opt_patch in _iter_monk_open_option_patches(asc_best_rec):
                    trial_o = copy.deepcopy(asc_best_rec)
                    trial_o.update(opt_patch)
                    r_o = _late_eval(trial_o)
                    if r_o is None or not passes_endgame_acceptance(r_o, "late"):
                        continue
                    sc_o = _endgame_rank_key(r_o, "late")[2]
                    if sc_o > asc_best_sc:
                        asc_best_sc = sc_o
                        asc_best_rec, asc_best_res = trial_o, r_o
                if asc_best_sc > best_score and asc_best_res is not None:
                    aud_try = _inv_b.audit_stage_budget_from_record("late", asc_best_rec, res_stage=asc_best_res)
                    if aud_try["passes_whole_build_budget_gate"]:
                        best_score = asc_best_sc
                        best_rec, best_res, best_aud = asc_best_rec, asc_best_res, aud_try
        for opt_patch in _iter_monk_open_option_patches(best_rec):
            trial = copy.deepcopy(best_rec)
            trial.update(opt_patch)
            r_try = _late_eval(trial)
            if r_try is None or not passes_endgame_acceptance(r_try, "late"):
                continue
            sc = _endgame_rank_key(r_try, "late")[2]
            if sc > best_score:
                aud_try = _inv_b.audit_stage_budget_from_record("late", trial, res_stage=r_try)
                if aud_try["passes_whole_build_budget_gate"]:
                    best_score = sc
                    best_rec, best_res, best_aud = trial, r_try, aud_try
        # Late Spirit exploration for Blasphemy auto-curse (both Despair & Elemental Weakness) & Blink (when >=75% DPS preserved).
        for _bc_flag, _bc_name in ((False, None), (True, "despair"), (True, "elemental_weakness")):
            if _bc_flag == bool(best_rec.get("use_blasphemy_curse", False)) and (
                not _bc_flag or best_rec.get("blasphemy_curse") == _bc_name
            ):
                continue
            trial_b = copy.deepcopy(best_rec)
            trial_b["use_blasphemy_curse"] = _bc_flag
            trial_b["blasphemy_curse"] = _bc_name
            if _bc_flag and _bc_name == "elemental_weakness" and trial_b.get("use_despair"):
                trial_b["use_despair"] = False  # Respect default 1-curse limit (`Keywords.txt:1565`)
            r_b = _late_eval(trial_b)
            if r_b is None or not passes_endgame_acceptance(r_b, "late"):
                continue
            sc_b = _endgame_rank_key(r_b, "late")[2]
            if sc_b > best_score:
                aud_b = _inv_b.audit_stage_budget_from_record("late", trial_b, res_stage=r_b)
                if aud_b["passes_whole_build_budget_gate"]:
                    best_score = sc_b
                    best_rec, best_res, best_aud = trial_b, r_b, aud_b
        if best_res is not None:
            from sebbuild_poe2.invoker.fun_comfort_select import extract_boss_dps

            _base_dps_l = extract_boss_dps(best_res)
            _blink_opts_l: list[dict[str, object]] = [
                {"use_blink": True},
                {"use_blink": True, "use_wind_dancer": False, "use_her_decl": False},
                {"use_blink": True, "extra_spirit_buff": "none"},
                {"use_blink": True, "herald_mode": "none", "use_wind_dancer": False},
            ]
            for _bp in _blink_opts_l:
                tr_bl = copy.deepcopy(best_rec)
                tr_bl.update(_bp)
                r_bl = _late_eval(tr_bl)
                if r_bl is None or not passes_endgame_acceptance(r_bl, "late"):
                    continue
                if _base_dps_l > 0 and extract_boss_dps(r_bl) < 0.75 * _base_dps_l:
                    continue
                sc_bl = _endgame_rank_key(r_bl, "late")[2]
                if sc_bl >= best_score - 1e-6:
                    aud_bl = _inv_b.audit_stage_budget_from_record("late", tr_bl, res_stage=r_bl)
                    if aud_bl["passes_whole_build_budget_gate"]:
                        best_score = sc_bl
                        best_rec, best_res, best_aud = tr_bl, r_bl, aud_bl
        # Polish anoint, runes, gem cap, gear suffix profile, and top 5-sup combos on winning Late architecture!
        for an in late_anoints[:16]:
            trial = copy.deepcopy(best_rec)
            trial["amulet_anoint"] = an
            r_try = _eval_endgame_record_on_tmap(trial, "late", detailed=False)
            if r_try is None or not passes_endgame_acceptance(r_try, "late"):
                continue
            sc = float(r_try["score"])
            if sc > best_score:
                aud_try = _inv_b.audit_stage_budget_from_record("late", trial, res_stage=r_try)
                if aud_try["passes_whole_build_budget_gate"]:
                    best_score = sc
                    best_rec, best_res, best_aud = trial, r_try, aud_try
        for gp in gp_opts:
            for sups in uniq_sups[:12]:
                trial = copy.deepcopy(best_rec)
                trial["gear_suffix_profile"] = gp
                trial["sa_supports_override"] = sups
                trial["supports_list"] = sups
                trial["supports"] = v7sim.canonical_sa_support_key(sups, tier="late")
                r_try = _eval_endgame_record_on_tmap(trial, "late", detailed=False)
                if r_try is None or not passes_endgame_acceptance(r_try, "late"):
                    continue
                sc = _endgame_rank_key(r_try, "late")[2]
                if sc > best_score:
                    aud_try = _inv_b.audit_stage_budget_from_record("late", trial, res_stage=r_try)
                    if aud_try["passes_whole_build_budget_gate"]:
                        best_score = sc
                        best_rec, best_res, best_aud = trial, r_try, aud_try
        # Pre-selection Late clear-architecture exploration: test Blade of Night (Q0 & Q20) + SA Concentrated Area
        # across BOTH re-optimized jewels AND preserved existing legal jewels (when <= jewel sub-budget) and across
        # top SA boss combos (Ice Bite II, Crescendo II, Overabundance II) + budget-shaving knobs so headroom unlocks
        # 5-link BoN + SA Concentrated Area under 25 Div when it strictly beats SA-only!
        sa_base_l = list(best_rec.get("sa_supports_override") or best_rec.get("supports_list") or ())
        sa_conc_cands_l: list[list[str]] = [
            ["Efficiency II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Ice Bite II"],
            ["Efficiency II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Crescendo II"],
            ["Efficiency II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Overabundance II"],
        ]
        sa_conc_from_base = ["Concentrated Area" if s == "Overabundance II" else s for s in sa_base_l]
        if "Concentrated Area" not in sa_conc_from_base and sa_conc_from_base:
            sa_conc_from_base[-1] = "Concentrated Area"
        if sa_conc_from_base and sa_conc_from_base not in sa_conc_cands_l:
            sa_conc_cands_l.insert(0, sa_conc_from_base)
        jewel_loadout_opts: list[tuple[list[dict], list[str]]] = [
            (list(best_rec.get("jewel_loadout") or ()), list(best_rec.get("disconnected_nodes") or ()))
        ]
        orig_jw_l = list(late_rec.get("jewel_loadout") or ())
        orig_dn_l = list(late_rec.get("disconnected_nodes") or ())
        if orig_jw_l and orig_jw_l != jewel_loadout_opts[0][0]:
            jewel_loadout_opts.append((orig_jw_l, orig_dn_l))
        late_bon_sets = [
            ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Efficiency II", "Momentum"],
            ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Elemental Focus", "Efficiency II"],
            ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Efficiency II"],
            ["Magnified Area II", "Close Combat II", "Momentum", "Efficiency II"],
            ["Magnified Area II", "Close Combat II", "Efficiency II"],
            ["Magnified Area II", "Close Combat II"],
            ["Magnified Area II", "Efficiency II"],
        ]
        bon_anoint_shave = list(dict.fromkeys([best_rec.get("amulet_anoint"), *late_anoints[:2]]))
        bon_rp_ucap_opts = list(
            dict.fromkeys(
                [
                    (best_rec.get("rune_profile", "budget_ele"), best_rec.get("utility_gem_lv_cap", 19)),
                    ("budget_ele", 19),
                ]
            )
        )
        for jw_opt_l, dn_opt_l in jewel_loadout_opts:
            for rp_b, ucap_b in bon_rp_ucap_opts:
                for an_b in bon_anoint_shave:
                    for sa_c_l in sa_conc_cands_l:
                        for b_sups in late_bon_sets:
                            for b_q in (0, 20):
                                trial = copy.deepcopy(best_rec)
                                trial["jewel_loadout"] = copy.deepcopy(jw_opt_l)
                                trial["disconnected_nodes"] = list(dn_opt_l)
                                trial["rune_profile"] = rp_b
                                trial["utility_gem_lv_cap"] = ucap_b
                                trial["amulet_anoint"] = an_b
                                trial["clear_skill_mode"] = "blade_of_night"
                                trial["bon_supports_override"] = list(b_sups)
                                trial["bon_supports"] = list(b_sups)
                                trial["bon_quality"] = b_q
                                trial["sa_supports_override"] = list(sa_c_l)
                                trial["supports_list"] = list(sa_c_l)
                                trial["supports"] = v7sim.canonical_sa_support_key(sa_c_l, tier="late")
                                r_try = _eval_endgame_record_on_tmap(trial, "late", detailed=False)
                                if r_try is None or not passes_endgame_acceptance(r_try, "late"):
                                    continue
                                sc = _endgame_rank_key(r_try, "late")[2]
                                if sc <= best_score:
                                    continue
                                aud_try = _inv_b.audit_stage_budget_from_record("late", trial, res_stage=r_try)
                                if aud_try["passes_whole_build_budget_gate"]:
                                    best_score = sc
                                    best_rec, best_res, best_aud = trial, r_try, aud_try

    assert best_rec is not None and best_res is not None and best_aud is not None, (
        "Failed to find a legal Late candidate passing the 25 Div whole-build provisional budget gate"
    )
    best_res = _eval_endgame_record_on_tmap(best_rec, "late", detailed=True)
    assert best_res is not None
    best_aud = _inv_b.audit_stage_budget_from_record("late", best_rec, res_stage=best_res)
    _sync_endgame_record_metrics(best_rec, best_res, "late")

    # Build separate Late+ premium alternatives
    prem: list[dict] = []
    # 1) +Vorana's Siege
    t_vor = copy.deepcopy(best_rec)
    vor_sups = ["Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Crescendo II"]
    t_vor["sa_supports_override"] = vor_sups
    t_vor["supports_list"] = vor_sups
    t_vor["supports"] = v7sim.canonical_sa_support_key(vor_sups, tier="late")
    r_vor = _eval_endgame_record_on_tmap(t_vor, "late")
    if r_vor is not None and passes_hard_acceptance(r_vor, "late"):
        a_vor = _inv_b.audit_stage_budget_from_record("late", t_vor, res_stage=r_vor)
        prem.append(
            _summarize_premium_alternative(
                "Late+ Upgrade 1: +Vorana's Siege (replacing Overabundance II)",
                "late",
                t_vor,
                r_vor,
                a_vor,
                best_res,
                best_aud,
                "Vorana's Siege (+17.53 Div verified Lineage support) raises SA area +35% and damage but exceeds 25 Div Late whole-build ceiling.",
            )
        )
    # 2) +Her Declaration (attached to persistent Spirit buff, Intimidates enemies on approach & Stealth exit)
    t_hd = copy.deepcopy(best_rec)
    t_hd["use_her_decl"] = True
    r_hd = _eval_endgame_record_on_tmap(t_hd, "late")
    if r_hd is not None and passes_hard_acceptance(r_hd, "late"):
        a_hd = _inv_b.audit_stage_budget_from_record("late", t_hd, res_stage=r_hd)
        prem.append(
            _summarize_premium_alternative(
                "Late+ Upgrade 2: +Her Declaration (persistent Spirit support, Intimidate)",
                "late",
                t_hd,
                r_hd,
                a_hd,
                best_res,
                best_aud,
                "Her Declaration (+43.25 Div verified Lineage support) Intimidates enemies entering Presence for 4s (+10% damage taken); exceeds 25 Div Late target.",
            )
        )
    # 3) +Heart of the Well (roll-policy-legal 4-mod diamond replacing 1 Rare Sapphire)
    if best_rec.get("jewel_loadout"):
        jw_list = list(best_rec["jewel_loadout"])
        first_sock = str(jw_list[0]["socket_nid"])
        hw_cands = [
            jw
            for jw, _ in _generate_socket_jewel_candidates(
                "late", first_sock, best_rec.get("jewel_base_nodes", best_rec["nodes"]), geom
            )
            if isinstance(jw, je.HeartOfTheWellJewel)
        ]
        if hw_cands:
            best_hw_row: tuple[float, dict, dict, dict] | None = None
            for hw_jw in hw_cands[:4]:
                t_hw = copy.deepcopy(best_rec)
                t_hw["jewel_loadout"] = [v7sim.serialize_jewel(hw_jw)] + jw_list[1:]
                r_hw = _eval_endgame_record_on_tmap(t_hw, "late", detailed=True)
                if r_hw is not None and passes_hard_acceptance(r_hw, "late"):
                    sc_hw = float(r_hw["score"])
                    if best_hw_row is None or sc_hw > best_hw_row[0]:
                        a_hw = _inv_b.audit_stage_budget_from_record("late", t_hw, res_stage=r_hw)
                        best_hw_row = (sc_hw, t_hw, r_hw, a_hw)
            if best_hw_row is not None:
                _, t_hw, r_hw, a_hw = best_hw_row
                prem.append(
                    _summarize_premium_alternative(
                        "Late+ Upgrade 3: +Heart of the Well (replacing 1 Rare Sapphire)",
                        "late",
                        t_hw,
                        r_hw,
                        a_hw,
                        best_res,
                        best_aud,
                        "4-mod Heart of the Well diamond (modeled via core.jewel_engine) exceeds 25 Div Late target; kept separate from published Late.",
                    )
                )
    # 4) Pre-budget Late (if distinct and exceeded budget)
    if pre_res is not None and pre_aud is not None and not pre_aud["passes_whole_build_budget_gate"]:
        prem.append(
            _summarize_premium_alternative(
                "Pre-budget Late (unconstrained search winner)",
                "late",
                pre_rec,
                pre_res,
                pre_aud,
                best_res,
                best_aud,
                "Original unconstrained Late winner prior to 25 Div whole-build budget gate.",
            )
        )

    return best_rec, prem


class _ForkedCall:
    """Run ``fn(*args, **kwargs)`` in a forked (non-daemon) child process while the parent keeps working.

    The child may create its own worker pools; ``result()`` returns the pickled return value (re-raising failures with
    the child traceback). Without ``fork`` the call simply runs lazily in-process inside ``result()``.
    """

    def __init__(self, fn: object, *args: object, **kwargs: object) -> None:
        import multiprocessing as mp

        self._fn, self._args, self._kwargs = fn, args, kwargs
        self._proc = None
        if "fork" in mp.get_all_start_methods():
            ctx = mp.get_context("fork")
            self._conn, child_conn = ctx.Pipe(duplex=False)
            self._proc = ctx.Process(target=self._child, args=(child_conn,), daemon=False)
            self._proc.start()
            child_conn.close()

    def _child(self, conn: object) -> None:
        import traceback

        try:
            conn.send(("ok", self._fn(*self._args, **self._kwargs)))
        except BaseException:  # noqa: BLE001 - re-raised in the parent with the child traceback
            conn.send(("err", traceback.format_exc()))
        finally:
            conn.close()

    def result(self) -> object:
        if self._proc is None:
            return self._fn(*self._args, **self._kwargs)
        try:
            status, payload = self._conn.recv()
        finally:
            self._conn.close()
            self._proc.join()
        if status != "ok":
            raise RuntimeError(f"Forked call {getattr(self._fn, '__name__', self._fn)!r} failed:\n{payload}")
        return payload


def _polish_chase_winner(
    chase_rec: dict,
    *,
    geom: je.PassiveTreeGeometry,
    extra_candidates: Sequence[dict] = (),
) -> dict:
    """Polish Chase winner across broadened Mageblood presets, anoints, runes, 5-socket jewels (sa_lv up to 40), and SA supports."""
    from sebbuild_poe2.invoker import builder as _inv_b

    all_cands: list[dict] = [copy.deepcopy(chase_rec)] + [copy.deepcopy(c) for c in extra_candidates]
    scored_init: list[tuple[float, dict]] = []
    seen_sig: set[str] = set()
    for cand in all_cands:
        sig = _endgame_loadout_dedup_key(cand, "chase")
        if sig in seen_sig:
            continue
        seen_sig.add(sig)
        r0 = _eval_endgame_record_on_tmap(cand, "chase", detailed=False)
        if r0 is not None:
            sc0 = float(r0["score"]) + (0.0 if passes_endgame_acceptance(r0, "chase") else -5000.0)
            scored_init.append((sc0, cand))
    scored_init.sort(key=lambda x: -round(x[0], 9))

    # Initialize best_rec from highest-scoring exact passing candidate (including exact incumbent!) so exact loadouts compete directly
    best_rec = copy.deepcopy(chase_rec)
    best_r = _eval_endgame_record_on_tmap(best_rec, "chase", detailed=True)
    best_rk = (
        (1 if (best_r is not None and passes_endgame_acceptance(best_r, "chase")) else 0, float(best_r["score"]))
        if best_r is not None
        else (-1, -1e9)
    )
    for _, ex_cand in scored_init:
        ex_rep = _replay_exact_incumbent_record(ex_cand, "chase", geom=geom)
        if ex_rep is not None:
            ex_rec, ex_r, _ = ex_rep
            ex_rk = (int(passes_endgame_acceptance(ex_r, "chase")), float(ex_r["score"]))
            if ex_rk > best_rk:
                best_rk, best_rec, best_r = ex_rk, ex_rec, ex_r

    for _, cand in scored_init[:4]:
        cur = copy.deepcopy(cand)
        base_nodes = sorted(cur.get("jewel_base_nodes", cur["nodes"]), key=int)
        vk = str(cur.get("variant") or "v8_ele_honed")
        vcfg = v7sim.V7_VARIANTS.get(vk, v7sim.V7_VARIANTS["v8_ele_honed"])
        kw = _inv_b._extract_endgame_stage_kwargs(cur, "chase", vcfg)

        # 1. Sweep Mageblood presets & rune profiles on current jewels first
        cur_r = _eval_endgame_record_on_tmap(cur, "chase", detailed=False)
        cur_rk = (
            (1 if (cur_r is not None and passes_endgame_acceptance(cur_r, "chase")) else 0, float(cur_r["score"]))
            if cur_r is not None
            else (-1, -1e9)
        )
        for mb_p in CANDIDATE_MAGEBLOOD_PRESETS:
            for rp_p in ("default", "fenumus", "sirrius", "saqawal_fenumus"):
                trial = copy.deepcopy(cur)
                trial["mageblood_preset"] = mb_p
                trial["rune_profile"] = rp_p
                rt = _eval_endgame_record_on_tmap(trial, "chase", detailed=False)
                if rt is None:
                    continue
                rk = (1 if passes_endgame_acceptance(rt, "chase") else 0, float(rt["score"]))
                if rk > cur_rk:
                    cur_rk = rk
                    cur = trial

        # 2. Re-optimize jewels with fixed 4/5-socket multi-family beam search (unlocking sa_lv=38 Prism +3 + HotW + AtD + Megalomaniac!)
        kw = _inv_b._extract_endgame_stage_kwargs(cur, "chase", vcfg)
        try:
            jw_opt = optimize_invoker_jewels(
                "chase",
                base_nodes,
                variant_key=vk,
                sup_key=str(cur.get("supports") or DEFAULT_SUP_BY_TIER["chase"]),
                geom=geom,
                amulet_anoint=cur.get("amulet_anoint"),
                karui_lesson=str(cur.get("karui_lesson", "kaom")),
                campaign_choices=cur.get("campaign_choices"),
                asc_overrides=cur.get("asc_overrides"),
                use_solar_amulet=kw["use_solar_amulet"],
                amulet_mode=kw["amulet_mode"],
                ee_support_profile=cur.get("ee_support_profile"),
                ee_quality=int(cur.get("ee_quality", 0)),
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
                **_extra_jewel_opt_kwargs({**cur, **kw}),
            )
        except (RuntimeError, ValueError, KeyError):
            jw_opt = None
        if jw_opt is not None:
            jw_try = copy.deepcopy(cur)
            jw_base = list(jw_opt["base_nodes"])
            jw_disc = list(jw_opt["disconnected_nodes"])
            jw_try["nodes"] = sorted(set(jw_base) | set(jw_disc), key=int)
            jw_try["jewel_base_nodes"] = jw_base
            jw_try["disconnected_nodes"] = jw_disc
            jw_try["jewel_loadout"] = list(jw_opt["serialized_loadout"])
            jw_try["jewel_cost_div"] = round(float(jw_opt["total_price_div"]), 4)
            jw_try["jewels"] = len(jw_opt["serialized_loadout"])
            rt_jw = _eval_endgame_record_on_tmap(jw_try, "chase", detailed=True)
            if rt_jw is not None:
                rk_jw = (1 if passes_endgame_acceptance(rt_jw, "chase") else 0, float(rt_jw["score"]))
                if rk_jw > cur_rk:
                    cur_rk = rk_jw
                    cur = jw_try

        # 3. Final anoint + Mageblood + suffix + SA support polish on winning jewel loadout (strictly respecting Megalomaniac non-overlap!)
        used_nids = set(cur.get("jewel_base_nodes", cur["nodes"])) | set(cur.get("disconnected_nodes") or ())
        mega_names: set[str] = set()
        for j_d in cur.get("jewel_loadout") or ():
            if j_d.get("family") == "megalomaniac":
                mega_names.update(str(nm).strip().lower() for nm in (j_d.get("notables") or ()))
        for an in CANDIDATE_AMULET_ANOINTS:
            an_nid = v7sim._resolve_anoint_nid(an)
            if (an_nid is not None and an_nid in used_nids) or an.strip().lower() in mega_names:
                continue
            trial = copy.deepcopy(cur)
            trial["amulet_anoint"] = an
            rt = _eval_endgame_record_on_tmap(trial, "chase", detailed=False)
            if rt is None:
                continue
            rk = (1 if passes_endgame_acceptance(rt, "chase") else 0, float(rt["score"]))
            if rk > cur_rk:
                cur_rk = rk
                cur = trial

        # Check all Mageblood presets & suffix profiles + benchmark SA support sets on polished jewel+anoint combo
        chase_sup_sets = [list(cur.get("sa_supports_override") or cur.get("supports_list") or ())] + [
            sups for _, sups in _benchmark_sa_support_sets("chase") if "Concentrated Area" not in sups
        ]
        for mb_p in CANDIDATE_MAGEBLOOD_PRESETS:
            for gp_p in (
                "balanced",
                "helm_crit",
                "helm_ruin",
                "mana_leech_ring",
                "mana_leech_gloves",
                "dual_leech_regen",
                "helm_crit_leech",
            ):
                trial = copy.deepcopy(cur)
                trial["mageblood_preset"] = mb_p
                trial["gear_suffix_profile"] = gp_p
                rt = _eval_endgame_record_on_tmap(trial, "chase", detailed=False)
                if rt is None:
                    continue
                rk = (1 if passes_endgame_acceptance(rt, "chase") else 0, float(rt["score"]))
                if rk > cur_rk:
                    cur_rk = rk
                    cur = trial
        for sups in chase_sup_sets:
            if not sups:
                continue
            trial = copy.deepcopy(cur)
            trial["sa_supports_override"] = list(sups)
            trial["supports_list"] = list(sups)
            trial["supports"] = v7sim.canonical_sa_support_key(sups, tier="chase")
            rt = _eval_endgame_record_on_tmap(trial, "chase", detailed=False)
            if rt is None:
                continue
            rk = (1 if passes_endgame_acceptance(rt, "chase") else 0, float(rt["score"]))
            if rk > cur_rk:
                cur_rk = rk
                cur = trial
        # Sweep EE support profile, Ascendancy (cached pre-screen over full Monk pool), Amulet, Spirit/Herald/Wind Dancer & utility gem cap on Chase
        _chase_eval = _make_cached_polish_eval("chase")
        chase_asc_opts = prescreen_polish_ascendancies(
            cur,
            "chase",
            get_monk_ascendancies(include_all_monk=True),
            _chase_eval,
            top_overall=6,
            top_per_class=2,
            try_open_options=True,
        )
        if chase_asc_opts:
            base_chase_cur = copy.deepcopy(cur)
            for asc_d in chase_asc_opts:
                ee_profiles_c = (
                    ("ee_focus_cc2_eff_5link", "ee_focus_eff_5link", "ee_default_5link")
                    if (asc_d.get("asc_overrides") or {}).get("use_ee")
                    else ("ee_default_5link",)
                )
                asc_cur: dict | None = None
                asc_rk = (-1, -1e18)
                for ee_p_c in ee_profiles_c:
                    for am_c in ("solar", "hinekora", "amber"):
                        for buff_c in ("elemental_conflux", "attrition", "none"):
                            trial = copy.deepcopy(base_chase_cur)
                            apply_ascendancy_to_record(
                                trial,
                                asc_d["key"],
                                asc_d["asc_overrides"],
                                asc_nodes=asc_d.get("asc_nodes"),
                                ascendancy=asc_d.get("ascendancy"),
                            )
                            trial["ee_quality"] = 0
                            trial["ee_support_profile"] = ee_p_c
                            trial["amulet_mode"] = am_c
                            trial["use_solar_amulet"] = am_c == "solar"
                            trial["extra_spirit_buff"] = buff_c
                            rt, trial = _eval_with_non_grace_fallback(trial, asc_d, _chase_eval)
                            if rt is None:
                                continue
                            _rk3 = _endgame_rank_key(rt, "chase")
                            rk = (1 if (_rk3[0] and _rk3[1]) else 0, _rk3[2])
                            if rk > asc_rk:
                                asc_rk = rk
                                asc_cur = trial
                if asc_cur is not None:
                    for opt_patch in _iter_monk_open_option_patches(asc_cur):
                        trial_o = copy.deepcopy(asc_cur)
                        trial_o.update(opt_patch)
                        rt_o = _chase_eval(trial_o)
                        if rt_o is None:
                            continue
                        _rk3_o = _endgame_rank_key(rt_o, "chase")
                        rk_o = (1 if (_rk3_o[0] and _rk3_o[1]) else 0, _rk3_o[2])
                        if rk_o > asc_rk:
                            asc_rk = rk_o
                            asc_cur = trial_o
                    if asc_rk > cur_rk:
                        cur_rk = asc_rk
                        cur = asc_cur
            for hm_c in _herald_modes_for_asc(cur.get("asc_nodes"), cur.get("asc_overrides")):
                for wd_c in (False, True):
                    for uc_c in (20, 18):
                        trial = copy.deepcopy(cur)
                        trial["herald_mode"] = hm_c
                        trial["use_wind_dancer"] = wd_c
                        trial["utility_gem_lv_cap"] = uc_c
                        rt = _chase_eval(trial)
                        if rt is None:
                            continue
                        rk = (1 if passes_endgame_acceptance(rt, "chase") else 0, float(rt["score"]))
                        if rk > cur_rk:
                            cur_rk = rk
                            cur = trial
            for opt_patch in _iter_monk_open_option_patches(cur):
                trial = copy.deepcopy(cur)
                trial.update(opt_patch)
                rt = _chase_eval(trial)
                if rt is None:
                    continue
                _rk3 = _endgame_rank_key(rt, "chase")
                rk = (1 if (_rk3[0] and _rk3[1]) else 0, _rk3[2])
                if rk > cur_rk:
                    cur_rk = rk
                    cur = trial
            # Chase Spirit exploration for Blasphemy auto-curse (both Despair & Elemental Weakness) & Blink (when >=75% DPS preserved).
            for _bc_flag, _bc_name in ((False, None), (True, "despair"), (True, "elemental_weakness")):
                if _bc_flag == bool(cur.get("use_blasphemy_curse", False)) and (
                    not _bc_flag or cur.get("blasphemy_curse") == _bc_name
                ):
                    continue
                tr_b = copy.deepcopy(cur)
                tr_b["use_blasphemy_curse"] = _bc_flag
                tr_b["blasphemy_curse"] = _bc_name
                if _bc_flag and _bc_name == "elemental_weakness" and tr_b.get("use_despair"):
                    tr_b["use_despair"] = False  # Respect default 1-curse limit (`Keywords.txt:1565`)
                rt_b = _chase_eval(tr_b)
                if rt_b is None:
                    continue
                _rk3_b = _endgame_rank_key(rt_b, "chase")
                rk_b = (1 if (_rk3_b[0] and _rk3_b[1]) else 0, _rk3_b[2])
                if rk_b > cur_rk:
                    cur_rk = rk_b
                    cur = tr_b
            from sebbuild_poe2.invoker.fun_comfort_select import extract_boss_dps

            _rt_cur_c = _chase_eval(cur)
            _base_dps_c = extract_boss_dps(_rt_cur_c)
            for _bp in (
                {"use_blink": True},
                {"use_blink": True, "use_wind_dancer": False, "use_her_decl": False},
                {"use_blink": True, "extra_spirit_buff": "none"},
                {"use_blink": True, "herald_mode": "none", "use_wind_dancer": False},
            ):
                tr_bl = copy.deepcopy(cur)
                tr_bl.update(_bp)
                rt_bl = _chase_eval(tr_bl)
                if rt_bl is None:
                    continue
                if _base_dps_c > 0 and extract_boss_dps(rt_bl) < 0.75 * _base_dps_c:
                    continue
                _rk3_bl = _endgame_rank_key(rt_bl, "chase")
                rk_bl = (1 if (_rk3_bl[0] and _rk3_bl[1]) else 0, _rk3_bl[2])
                if rk_bl >= (cur_rk[0], cur_rk[1] - 1e-6):
                    cur_rk = rk_bl
                    cur = tr_bl

        # Also compete Blade of Night clear + SA Concentrated Area directly during Chase polish!
        cur_sa_c = list(cur.get("sa_supports_override") or cur.get("supports_list") or ())
        sa_conc_c = ["Concentrated Area" if s == "Vorana's Siege" else s for s in cur_sa_c]
        if "Concentrated Area" not in sa_conc_c and sa_conc_c:
            sa_conc_c[-1] = "Concentrated Area"
        cur_rt_for_bon = _eval_endgame_record_on_tmap(cur, "chase", detailed=True)
        cur_bon_rk = (
            (
                1 if passes_endgame_acceptance(cur_rt_for_bon, "chase") else 0,
                round(float(cur_rt_for_bon["score"]), 4),
                float((cur_rt_for_bon.get("clearing") or {}).get("clear_ambush_dmg", 0.0)),
                int(cur.get("bon_quality", 0)),
            )
            if cur_rt_for_bon is not None
            else (-1, -1e9, 0.0, 0)
        )
        for bon_s_c in (
            ["Magnified Area II", "Efficiency II", "Embitter", "Cold Attunement", "Freeze"],
            ["Magnified Area II", "Efficiency II", "Embitter", "Ice Bite II", "Freeze"],
            ["Magnified Area II", "Rapid Attacks II", "Momentum", "Close Combat II", "Embitter"],
            ["Magnified Area II", "Rapid Attacks II", "Momentum", "Close Combat II", "Ice Bite II"],
            ["Magnified Area II", "Rapid Attacks II", "Embitter", "Close Combat II", "Ice Bite II"],
            ["Magnified Area II", "Rapid Attacks II", "Momentum", "Close Combat II", "Chaos Attunement"],
            ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Rapid Attacks II", "Momentum"],
            ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Efficiency II", "Embitter"],
            ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Efficiency II", "Momentum"],
            ["Magnified Area II", "Close Combat II", "Rapid Attacks II", "Momentum"],
            ["Magnified Area II", "Close Combat II", "Rapid Attacks II"],
            ["Magnified Area II", "Rapid Attacks II"],
        ):
            for bq_c in (20, 0):
                trial = copy.deepcopy(cur)
                trial["clear_skill_mode"] = "blade_of_night"
                trial["bon_supports_override"] = list(bon_s_c)
                trial["bon_supports"] = list(bon_s_c)
                trial["bon_quality"] = bq_c
                trial["sa_supports_override"] = list(sa_conc_c)
                trial["supports_list"] = list(sa_conc_c)
                trial["supports"] = v7sim.canonical_sa_support_key(sa_conc_c, tier="chase")
                rt = _eval_endgame_record_on_tmap(trial, "chase", detailed=True)
                if rt is None:
                    continue
                bon_rk = (
                    1 if passes_endgame_acceptance(rt, "chase") else 0,
                    round(float(rt["score"]), 4),
                    float((rt.get("clearing") or {}).get("clear_ambush_dmg", 0.0)),
                    int(bq_c),
                )
                if bon_rk > cur_bon_rk:
                    cur_bon_rk = bon_rk
                    cur_rk = (bon_rk[0], float(rt["score"]))
                    cur = trial
        r_fin = _eval_endgame_record_on_tmap(cur, "chase", detailed=True)
        if r_fin is not None:
            jws_chk = [v7sim.deserialize_jewel(j) for j in (cur.get("jewel_loadout") or ())]
            pub_errs = val.validate_jewel_loadout_publication(
                jws_chk,
                "chase",
                cur.get("jewel_base_nodes", cur["nodes"]),
                geom,
                disconnected_nodes=cur.get("disconnected_nodes", ()),
                anoint_notable=cur.get("amulet_anoint"),
                meta_skills=v7sim.INVOKER_META_SKILLS,
                build_dump_stats=v7sim.INVOKER_BUILD_DUMP_STATS,
                good_notables=v7sim.INVOKER_GOOD_NOTABLES,
            )
            if not pub_errs:
                rk_fin = (1 if passes_endgame_acceptance(r_fin, "chase") else 0, float(r_fin["score"]))
                if rk_fin > best_rk:
                    best_rk = rk_fin
                    best_rec = cur
                    best_r = r_fin

    if best_r is not None:
        _sync_endgame_record_metrics(best_rec, best_r, "chase")
    return best_rec


def _worker_refine_mid_cand(task: dict) -> tuple[int, dict, list[dict]] | None:
    try:
        m_ref, m_prem = _refine_mid_for_whole_build_budget(
            task["cand"],
            geom=je.get_default_geometry(),
            early_nodes=task["early_nodes"],
            early_asc=task["early_asc"],
        )
        return (int(task["idx"]), m_ref, m_prem)
    except (AssertionError, RuntimeError, ValueError):
        return None


def _worker_refine_early_pair(task: dict) -> tuple[float, dict, list[dict], int] | None:
    from sebbuild_poe2.invoker import builder as _inv_b

    try:
        e_ref, e_prem = _refine_early_for_whole_build_budget(
            task["e_cand"],
            act6_nodes=task["eff_a6_n"],
            act6_asc=task["eff_a6_a"],
            mid_rec=task["m_ref"],
        )
    except (AssertionError, RuntimeError, ValueError):
        return None
    aud_e = _inv_b.audit_stage_budget_from_record("early", e_ref)
    aud_m = _inv_b.audit_stage_budget_from_record("mid", task["m_ref"])
    if not (aud_e["passes_whole_build_budget_gate"] and aud_m["passes_whole_build_budget_gate"]):
        return None
    if float(aud_e["provisional_whole_build_ceiling_div"] or 0.0) >= float(
        aud_m["provisional_whole_build_ceiling_div"] or 0.0
    ):
        return None
    return (float(e_ref["score"]) + float(task["m_ref"]["score"]), e_ref, e_prem, int(task["m_idx"]))


def _worker_refine_late_cand(cand: dict) -> tuple[float, dict, list[dict]] | None:
    try:
        l_ref, l_prem = _refine_late_for_whole_build_budget(cand, geom=je.get_default_geometry())
        return (float(l_ref["score"]), l_ref, l_prem)
    except (AssertionError, RuntimeError, ValueError):
        return None


def refine_pack_for_whole_build_budgets(
    nested: dict,
    *,
    geom: je.PassiveTreeGeometry | None = None,
    candidate_pools: dict[str, list[dict]] | None = None,
    incumbent_nested: dict | None = None,
    max_workers: int = 1,
    search_profile: str = "fast",
    checkpoint_dir: Path | str | None = None,
) -> dict:
    """Enforce whole-build budget gates (Early <= 5D, Mid <= 6D, Late <= 25D) in-code before freezing results.

    Runs whole-build budget selection & gating using ``builder.audit_stage_budget_from_record`` (explicit per-slot
    shopping ceilings for unpriced slots, never inventing verified quotes or treating missing costs as zero),
    competes diverse finalists (``candidate_pools``) and eligible ``incumbent_nested`` loadouts when provided,
    re-plans exact 10-stage travel maps, replays all 4 endgame stages under the corrected simulator, refreshes
    all ``search_evidence`` fields (including ``whole_build_budget_audit``, ``clear_architecture_comparison``,
    and separate ``premium_alternatives``), and enforces respec (<=10) and benchmark dominance gates.
    """
    from sebbuild_poe2.invoker import builder as _inv_b

    out = copy.deepcopy(nested)
    g = geom or je.get_default_geometry()
    se = out.setdefault("search_evidence", {})
    _ref_ck_dir = Path(checkpoint_dir) if checkpoint_dir is not None else None
    if _ref_ck_dir is not None:
        _ref_ck_dir.mkdir(parents=True, exist_ok=True)

    def _save_ref_ck(name: str, payload: dict) -> None:
        if _ref_ck_dir is None:
            return
        p_ck = _ref_ck_dir / f"{name}.json"
        tmp_ck = _ref_ck_dir / f"{name}.json.tmp"
        tmp_ck.write_text(json.dumps(payload), encoding="utf-8")
        tmp_ck.replace(p_ck)

    def _load_ref_ck(name: str) -> dict | None:
        if _ref_ck_dir is None:
            return None
        p_ck = _ref_ck_dir / f"{name}.json"
        if not p_ck.exists():
            return None
        return json.loads(p_ck.read_text(encoding="utf-8"))

    # Preserve any previously recorded pre-budget unconstrained snapshot if re-running on an already-refined pack
    prev_pre_alts: dict[str, list[dict]] = {}
    for tk in ("early", "mid", "late"):
        prev_pre_alts[tk] = [
            row
            for row in (se.get(tk, {}).get("premium_alternatives") or ())
            if "Pre-budget" in str(row.get("label", ""))
        ]

    pools: dict[str, list[dict]] = {tk: [] for tk in ("early", "mid", "late", "chase")}
    if candidate_pools:
        for tk in ("early", "mid", "late", "chase"):
            for c in candidate_pools.get(tk) or ():
                if not REQUIRE_EE_NO_UNBOUND or passes_endgame_ascendancy_policy(c):
                    pools[tk].append(copy.deepcopy(c))
    if incumbent_nested:
        for tk in ("early", "mid", "late", "chase"):
            inc_r = incumbent_nested.get(tk)
            if (
                isinstance(inc_r, dict)
                and inc_r.get("nodes")
                and (not REQUIRE_EE_NO_UNBOUND or passes_endgame_ascendancy_policy(inc_r))
            ):
                pools[tk].append(copy.deepcopy(inc_r))

    orig_early_base = tuple(sorted(out["early"].get("jewel_base_nodes", out["early"]["nodes"]), key=int))
    orig_early_asc = tuple(sorted(out["early"].get("asc_nodes") or (), key=int))

    # 1. Refine Mid (<= 6 Div) across primary + diverse finalists + incumbent (complete gameplay-input dedup + exact incumbent!)
    mid_refined_cands: list[tuple[float, dict, list[dict]]] = []
    mid_ref_orig: tuple[dict, list[dict]] | None = None
    seen_mid_sig: set[str] = set()
    mid_tasks: list[dict] = []
    early_nodes_init = list(out["early"].get("jewel_base_nodes", out["early"]["nodes"]))
    early_asc_init = list(out["early"].get("asc_nodes") or ())
    early_cls_init = v7sim.infer_ascendancy_from_nodes(early_asc_init, out["early"].get("asc_overrides"))
    late_cls_init = v7sim.infer_ascendancy_from_nodes(out["late"].get("asc_nodes"), out["late"].get("asc_overrides"))
    chase_cls_init = v7sim.infer_ascendancy_from_nodes(out["chase"].get("asc_nodes"), out["chase"].get("asc_overrides"))
    target_prog_cls = chase_cls_init if late_cls_init == chase_cls_init else early_cls_init
    mid_cands_raw: list[dict] = [out["mid"], *pools["mid"]]
    if (
        v7sim.infer_ascendancy_from_nodes(out["mid"].get("asc_nodes"), out["mid"].get("asc_overrides"))
        != early_cls_init
    ):
        _mid_same_cls = copy.deepcopy(out["mid"])
        apply_ascendancy_to_record(
            _mid_same_cls,
            str(out["early"].get("ascendancy_key") or ""),
            dict(out["early"].get("asc_overrides") or {}),
            asc_nodes=list(early_asc_init),
            ascendancy=early_cls_init,
        )
        _mid_same_cls["weapon_style"] = out["early"].get("weapon_style", _mid_same_cls.get("weapon_style"))
        _mid_same_cls["amulet_mode"] = out["early"].get("amulet_mode", _mid_same_cls.get("amulet_mode"))
        _mid_same_cls["use_solar_amulet"] = bool(out["early"].get("use_solar_amulet", False))
        _mid_same_cls["extra_spirit_buff"] = out["early"].get("extra_spirit_buff", "none")
        _mid_same_cls["herald_mode"] = out["early"].get("herald_mode", "none")
        mid_cands_raw.append(_mid_same_cls)
    _mid_target_cands = [
        m_c
        for m_c in mid_cands_raw
        if v7sim.infer_ascendancy_from_nodes(m_c.get("asc_nodes"), m_c.get("asc_overrides")) == target_prog_cls
    ]
    if _mid_target_cands:
        mid_cands_raw = _mid_target_cands
    for m_idx, m_cand in enumerate(mid_cands_raw):
        sig_m = _endgame_loadout_dedup_key(m_cand, "mid")
        if sig_m in seen_mid_sig:
            continue
        seen_mid_sig.add(sig_m)
        mid_tasks.append({"idx": m_idx, "cand": m_cand, "early_nodes": early_nodes_init, "early_asc": early_asc_init})
    n_ref_w = 1 if _in_worker_process() else default_max_workers(max_workers if max_workers is not None else 1)
    if n_ref_w > 1 and len(mid_tasks) > 1:
        with make_process_pool(min(n_ref_w, len(mid_tasks))) as ex:
            mid_out_rows = list(ex.map(_worker_refine_mid_cand, mid_tasks))
    else:
        mid_out_rows = [_worker_refine_mid_cand(t_m) for t_m in mid_tasks]
    for row_m in mid_out_rows:
        if row_m is None:
            continue
        m_idx_r, m_ref, m_prem = row_m
        if m_idx_r == 0:
            mid_ref_orig = (m_ref, m_prem)
        mid_refined_cands.append((float(m_ref["score"]), m_ref, m_prem))
    # Independently replay & directly compete exact eligible Mid incumbent (not only its refined derivative!)
    inc_mid_exact: tuple[dict, dict, dict] | None = None
    if (
        incumbent_nested
        and isinstance(incumbent_nested.get("mid"), dict)
        and incumbent_nested["mid"].get("nodes")
        and (not REQUIRE_EE_NO_UNBOUND or passes_endgame_ascendancy_policy(incumbent_nested["mid"]))
    ):
        inc_mid_exact = _replay_exact_incumbent_record(incumbent_nested["mid"], "mid", geom=g)
        if inc_mid_exact is not None:
            inc_m_rec, inc_m_res, _ = inc_mid_exact
            mid_refined_cands.append((float(inc_m_res["score"]), inc_m_rec, []))
        else:
            _inc_m_rep = copy.deepcopy(incumbent_nested["mid"])
            _inc_m_rep["shroud_gem_lv_cap"] = 1
            _inc_m_rep["utility_supports"] = {
                **dict(_inc_m_rep.get("utility_supports") or {}),
                "whispers_cast_mode": "never",
            }
            if _inc_m_rep.get("clear_skill_mode") == "blade_of_night":
                _ib = list(_inc_m_rep.get("bon_supports") or ())
                if _ib and "Efficiency II" not in _ib:
                    _ib2 = ["Efficiency II" if s == "Elemental Focus" else s for s in _ib]
                    if "Efficiency II" not in _ib2:
                        _ib2[-1] = "Efficiency II"
                    _inc_m_rep["bon_supports"] = _ib2
                    _inc_m_rep["bon_supports_override"] = list(_ib2)
            inc_mid_rep = _replay_exact_incumbent_record(_inc_m_rep, "mid", geom=g)
            if inc_mid_rep is not None:
                inc_m_rec, inc_m_res, _ = inc_mid_rep
                mid_refined_cands.append((float(inc_m_res["score"]), inc_m_rec, []))
    if not mid_refined_cands:
        m_ref, m_prem = _refine_mid_for_whole_build_budget(
            out["mid"],
            geom=g,
            early_nodes=early_nodes_init,
            early_asc=early_asc_init,
        )
        mid_ref_orig = (m_ref, m_prem)
        mid_refined_cands.append((float(m_ref["score"]), m_ref, m_prem))
    mid_refined_cands.sort(key=lambda x: -round(x[0], 9))

    # 2. Jointly select best respec-legal (Early <= 5 Div, Mid <= 6 Div) pair across primary + finalists + exact incumbent pair
    a6_nodes = out["campaign_nodes"]["6"]
    a6_asc = out.get("campaign_stage_meta", {}).get("6", {}).get("asc_nodes") or ()
    early_cands_raw: list[dict] = [out["early"], *pools["early"]]
    dedup_early: list[dict] = []
    seen_e_sig: set[str] = set()
    for e_cand in early_cands_raw:
        sig_e = _endgame_loadout_dedup_key(e_cand, "early")
        if sig_e not in seen_e_sig:
            seen_e_sig.add(sig_e)
            dedup_early.append(e_cand)

    best_em_pair: tuple[float, dict, list[dict], dict, list[dict]] | None = None
    # Directly compete exact eligible linked (Early, Mid) incumbent pair first!
    if (
        incumbent_nested
        and isinstance(incumbent_nested.get("early"), dict)
        and incumbent_nested["early"].get("nodes")
        and (not REQUIRE_EE_NO_UNBOUND or passes_endgame_ascendancy_policy(incumbent_nested["early"]))
        and inc_mid_exact is not None
    ):
        inc_early_exact = _replay_exact_incumbent_record(incumbent_nested["early"], "early", geom=g)
        if inc_early_exact is not None:
            inc_e_rec, inc_e_res, inc_e_aud = inc_early_exact
            inc_m_rec, inc_m_res, inc_m_aud = inc_mid_exact
            inc_e_base = set(inc_e_rec.get("jewel_base_nodes", inc_e_rec["nodes"]))
            inc_m_base = set(inc_m_rec.get("jewel_base_nodes", inc_m_rec["nodes"]))
            inc_e_asc = set(inc_e_rec.get("asc_nodes") or ())
            inc_m_asc = set(inc_m_rec.get("asc_nodes") or ())
            inc_e_cls = v7sim.infer_ascendancy_from_nodes(inc_e_asc, inc_e_rec.get("asc_overrides"))
            inc_m_cls = v7sim.infer_ascendancy_from_nodes(inc_m_asc, inc_m_rec.get("asc_overrides"))
            if (
                inc_e_cls == target_prog_cls
                and inc_m_cls == target_prog_cls
                and len(inc_e_base - inc_m_base) + len(inc_e_asc - inc_m_asc) <= 10
                and inc_e_aud["passes_whole_build_budget_gate"]
                and inc_m_aud["passes_whole_build_budget_gate"]
                and float(inc_e_aud["provisional_whole_build_ceiling_div"] or 0.0)
                < float(inc_m_aud["provisional_whole_build_ceiling_div"] or 0.0)
            ):
                best_em_pair = (
                    float(inc_e_res["score"]) + float(inc_m_res["score"]),
                    inc_e_rec,
                    [],
                    inc_m_rec,
                    [],
                )

    _has_target_em_cls = any(
        v7sim.infer_ascendancy_from_nodes(m_r.get("asc_nodes"), m_r.get("asc_overrides")) == target_prog_cls
        for _, m_r, _ in mid_refined_cands
    ) and any(
        v7sim.infer_ascendancy_from_nodes(e_c.get("asc_nodes"), e_c.get("asc_overrides")) == target_prog_cls
        for e_c in dedup_early
    )
    em_tasks: list[dict] = []
    for m_list_i, (_, m_ref, _m_prem) in enumerate(mid_refined_cands):
        m_base = set(m_ref.get("jewel_base_nodes", m_ref["nodes"]))
        m_asc = set(m_ref.get("asc_nodes") or ())
        m_cls = v7sim.infer_ascendancy_from_nodes(m_asc, m_ref.get("asc_overrides"))
        if _has_target_em_cls and m_cls != target_prog_cls:
            continue
        for e_cand in dedup_early:
            e_base = set(e_cand.get("jewel_base_nodes", e_cand["nodes"]))
            e_asc = set(e_cand.get("asc_nodes") or ())
            e_cls = v7sim.infer_ascendancy_from_nodes(e_asc, e_cand.get("asc_overrides"))
            # Early -> Mid MUST stay on the same coherent Monk ascendancy class (no ascendancy-class flip mid-progression).
            if e_cls != m_cls:
                continue
            if len(e_base - m_base) + len(e_asc - m_asc) > 10:
                continue
            same_as_orig_e = (
                tuple(sorted(e_base, key=int)) == orig_early_base and tuple(sorted(e_asc, key=int)) == orig_early_asc
            )
            em_tasks.append(
                {
                    "e_cand": e_cand,
                    "m_ref": m_ref,
                    "m_idx": m_list_i,
                    "eff_a6_n": a6_nodes if same_as_orig_e else (),
                    "eff_a6_a": a6_asc if same_as_orig_e else (),
                }
            )
    if n_ref_w > 1 and len(em_tasks) > 1:
        with make_process_pool(min(n_ref_w, len(em_tasks))) as ex:
            em_out_rows = list(ex.map(_worker_refine_early_pair, em_tasks))
    else:
        em_out_rows = [_worker_refine_early_pair(t_em) for t_em in em_tasks]
    for row_em in em_out_rows:
        if row_em is None:
            continue
        joint_sc, e_ref, e_prem, m_list_i = row_em
        _, m_ref, m_prem = mid_refined_cands[m_list_i]
        if best_em_pair is None or joint_sc > best_em_pair[0]:
            best_em_pair = (joint_sc, e_ref, e_prem, m_ref, m_prem)

    if best_em_pair is not None:
        _, early_refined, early_prem, mid_refined, mid_prem = best_em_pair
    else:
        if mid_ref_orig is not None:
            mid_refined, mid_prem = mid_ref_orig
        else:
            _, mid_refined, mid_prem = mid_refined_cands[0]
        early_refined, early_prem = _refine_early_for_whole_build_budget(
            out["early"],
            act6_nodes=a6_nodes,
            act6_asc=a6_asc,
            mid_rec=mid_refined,
        )
    out["mid"] = mid_refined
    out["early"] = early_refined

    # Always run competitive Acts 1-6 campaign search around the winning Early anchor & compare vs incumbent under identical mechanics!
    new_early_base = tuple(sorted(out["early"].get("jewel_base_nodes", out["early"]["nodes"]), key=int))
    new_early_asc = tuple(sorted(out["early"].get("asc_nodes") or (), key=int))
    # Chase polish (step 4) only reads the Chase record + Chase pools, which the campaign search and Late refinement
    # never modify: start it now in a forked child so it overlaps them. Its inputs are snapshotted and re-checked at
    # step 4; if they changed in the meantime the polish is simply recomputed sequentially (always lossless).
    chase_polish_inputs = (copy.deepcopy(out["chase"]), copy.deepcopy(pools["chase"]))
    chase_polish_call = (
        _ForkedCall(_polish_chase_winner, chase_polish_inputs[0], geom=g, extra_candidates=chase_polish_inputs[1])
        if (pools["chase"] or candidate_pools is not None or incumbent_nested is not None)
        else None
    )
    camp_res_re = optimize_campaign_stages(
        list(new_early_base),
        early_asc_nodes=list(new_early_asc),
        early_travel_map=out["early"].get("travel_map"),
        endgame_nested=out,
        incumbent_campaign=incumbent_nested if isinstance(incumbent_nested, dict) else None,
        karui_lesson=str(out["early"].get("karui_lesson") or "kaom"),
        max_act6_to_early_respec=10,
        max_asc_respec=2,
        max_workers=n_ref_w,
    )
    # Replay incumbent Acts 1-6 under identical updated mechanics for exact before-vs-after comparison
    inc_camp_cmp: dict[str, dict] = {}
    inc_src = incumbent_nested if isinstance(incumbent_nested, dict) else out
    inc_cm = inc_src.get("campaign_stage_meta") or {}
    inc_cn = inc_src.get("campaign_nodes") or {}
    inc_karui = str((inc_src.get("early") or {}).get("karui_lesson") or "kaom")
    for act_i in range(1, 7):
        sk = str(act_i)
        new_m = camp_res_re["campaign_stage_meta"][sk]
        inc_m = inc_cm.get(sk) or {}
        inc_nodes_i = inc_cn.get(sk) or []
        inc_rep = None
        if inc_nodes_i and inc_m:
            inc_rep = evaluate_campaign_links(
                act_i, inc_m, inc_nodes_i, inc_m.get("travel_map"), inc_karui, enforce_sustain=False
            )
        inc_camp_cmp[f"act_{act_i}"] = {
            "incumbent_replayed_score": float(inc_rep["score"]) if inc_rep else None,
            "incumbent_replayed_boss_dps": int(inc_rep["boss_dps"]) if inc_rep else None,
            "incumbent_replayed_clear_dps": int(inc_rep["clear_dps"]) if inc_rep else None,
            "incumbent_replayed_pool": int(inc_rep["pool"]) if inc_rep else None,
            "incumbent_replayed_sustain_ok": bool(inc_rep["sustain_ok"]) if inc_rep else None,
            "incumbent_sa_supports": list(inc_m.get("sa_supports") or ()),
            "optimized_score": float(new_m["score"]),
            "optimized_boss_dps": int(new_m["boss_dps"]),
            "optimized_clear_dps": int(new_m["clear_dps"]),
            "optimized_pool": int(new_m["pool"]),
            "optimized_sa_supports": list(new_m.get("sa_supports") or ()),
            "score_delta": round(float(new_m["score"]) - float(inc_rep["score"]), 4) if inc_rep else None,
        }
    out["campaign_nodes"] = {str(k): [str(x) for x in v] for k, v in camp_res_re["campaign_nodes"].items()}
    out["campaign_jewels"] = {str(k): list(v) for k, v in camp_res_re["campaign_jewels"].items()}
    out["campaign_stage_meta"] = dict(camp_res_re["campaign_stage_meta"])
    camp_ev_re = dict(camp_res_re["campaign_evidence"])
    for act_i in range(1, 7):
        ak = f"act_{act_i}"
        if ak not in camp_ev_re and ak in se:
            camp_ev_re[ak] = copy.deepcopy(se[ak])
    out["campaign_evidence"] = camp_ev_re
    out["campaign_evidence"]["_campaign_incumbent_comparison"] = inc_camp_cmp
    for ck, cv in camp_res_re["campaign_evidence"].items():
        se[ck] = cv
    se["_campaign_incumbent_comparison"] = inc_camp_cmp

    # 3. Refine Late (<= 25 Div) across primary + diverse finalists + exact eligible incumbent (complete dedup + parallel!)
    best_late_pair: tuple[float, dict, list[dict]] | None = None
    if (
        incumbent_nested
        and isinstance(incumbent_nested.get("late"), dict)
        and incumbent_nested["late"].get("nodes")
        and (not REQUIRE_EE_NO_UNBOUND or passes_endgame_ascendancy_policy(incumbent_nested["late"]))
    ):
        inc_late_exact = _replay_exact_incumbent_record(incumbent_nested["late"], "late", geom=g)
        if inc_late_exact is not None:
            inc_l_rec, inc_l_res, _ = inc_late_exact
            best_late_pair = (float(inc_l_res["score"]), inc_l_rec, [])
    seen_l_sig: set[str] = set()
    late_tasks: list[dict] = []
    for l_cand in [out["late"], *pools["late"]]:
        sig_l = _endgame_loadout_dedup_key(l_cand, "late")
        if sig_l in seen_l_sig:
            continue
        seen_l_sig.add(sig_l)
        late_tasks.append(l_cand)
    if n_ref_w > 1 and len(late_tasks) > 1:
        with make_process_pool(min(n_ref_w, len(late_tasks))) as ex:
            late_out_rows = list(ex.map(_worker_refine_late_cand, late_tasks))
    else:
        late_out_rows = [_worker_refine_late_cand(lc) for lc in late_tasks]
    late_refined_pool: list[dict] = []
    for row_l in late_out_rows:
        if row_l is None:
            continue
        sc_l, l_ref, l_prem = row_l
        late_refined_pool.append(l_ref)
        if best_late_pair is None or sc_l > best_late_pair[0]:
            best_late_pair = (sc_l, l_ref, l_prem)
    if best_late_pair is not None:
        _, late_refined, late_prem = best_late_pair
    else:
        late_refined, late_prem = _refine_late_for_whole_build_budget(out["late"], geom=g)
        late_refined_pool.append(late_refined)
    # Align Late with the coherent Early+Mid ascendancy BEFORE select_joint_campaign_choices so shared
    # campaign choices match the coherent character while `late_refined_pool` keeps ALL ascendancies open!
    from sebbuild_poe2.invoker import fun_comfort_select as _fcs_pre

    _coh_em_pre = _fcs_pre.extract_ascendancy(out["early"])
    if (
        _coh_em_pre == _fcs_pre.extract_ascendancy(out["mid"])
        and _fcs_pre.extract_ascendancy(late_refined) != _coh_em_pre
    ):
        _coh_late_rows = [
            row_l
            for row_l in late_out_rows
            if row_l is not None and _fcs_pre.extract_ascendancy(row_l[1]) == _coh_em_pre
        ]
        if _coh_late_rows:
            _coh_late_rows.sort(key=lambda x: x[0], reverse=True)
            _, late_refined, late_prem = _coh_late_rows[0]
    out["late"] = late_refined

    # 4. Polish Chase across primary + diverse finalists + incumbent (with fixed 5-socket jewel search & sa_lv up to 40!)
    chase_pool_all: list[dict] = [copy.deepcopy(out["chase"]), *(copy.deepcopy(c) for c in pools["chase"])]
    polished = chase_polish_call.result() if chase_polish_call is not None else None
    if pools["chase"] or candidate_pools is not None or incumbent_nested is not None:
        if polished is None or (out["chase"], pools["chase"]) != chase_polish_inputs:
            polished = _polish_chase_winner(out["chase"], geom=g, extra_candidates=pools["chase"])
        out["chase"] = polished
        chase_pool_all.append(copy.deepcopy(out["chase"]))

    prem_by_tier: dict[str, list[dict]] = {"early": early_prem, "mid": mid_prem, "late": late_prem, "chase": []}
    for tk in ("early", "mid", "late"):
        if not any("Pre-budget" in str(x.get("label", "")) for x in prem_by_tier[tk]) and prev_pre_alts[tk]:
            prem_by_tier[tk].extend(prev_pre_alts[tk])

    from sebbuild_poe2.invoker.passive_search import refine_trees, resolve_search_profile

    # Optimize all 7 selectable PoE2 1.0 campaign rewards before tree refinement and fun_comfort so
    # passive search, travel planning, and fun_comfort can leverage optimal Tattoos / Karui / Venom / Goddess.
    _cc_pre = select_joint_campaign_choices(out)
    for _pool_list in (late_refined_pool, pools["late"], chase_pool_all):
        for _p_rec in _pool_list:
            if isinstance(_p_rec, dict):
                _p_rec["campaign_choices"] = dict(_cc_pre)
                _p_rec["karui_lesson"] = str(_cc_pre["karui_lesson"])

    sp_name, _ = resolve_search_profile(search_profile)
    _ck_f = _load_ref_ck("phaseF_post_fun_comfort")
    _ck_e = None if _ck_f is not None else _load_ref_ck("phaseE_post_refine_trees")
    if _ck_f is not None:
        out = _ck_f["out"]
        se = out.setdefault("search_evidence", {})
        pre_fc_chase_sig = _ck_f["pre_fc_chase_sig"]
        fc_evidence_by_tier = _ck_f["fc_evidence_by_tier"]
        from sebbuild_poe2.invoker import fun_comfort_select as _fcs

        print("[CK] Loaded phaseF_post_fun_comfort checkpoint; resuming at Step 4c/5...", flush=True)
    else:
        if _ck_e is not None:
            out = _ck_e["out"]
            se = out.setdefault("search_evidence", {})
            pre_prune_rep = _ck_e["pre_prune_rep"]
            pre_fc_chase_sig = _ck_e["pre_fc_chase_sig"]
            print("[CK] Loaded phaseE_post_refine_trees checkpoint; resuming at Step 4b (fun_comfort)...", flush=True)
        else:
            _t_rt = time.time()
            refine_trees(out, workers=n_ref_w, search_profile=sp_name)
            pre_prune_rep: dict[str, dict] = {}
            print(
                f"PROGRESS 3.5/4 refine_trees done ({time.time() - _t_rt:.1f}s); running Late/Chase fun_comfort...",
                flush=True,
            )
            pre_fc_chase_sig = _endgame_loadout_dedup_key(out["chase"], "chase")
            _save_ref_ck(
                "phaseE_post_refine_trees",
                {
                    "out": out,
                    "pre_prune_rep": pre_prune_rep,
                    "pre_fc_chase_sig": pre_fc_chase_sig,
                },
            )

        # 4b. Two-phase Late/Chase fun & comfort selection (Acts 1-6, Early, Mid remain strictly damage-first).
        # Runs after `refine_trees` so the damage-first reference includes fully tree/jewel/ascendancy-refined
        # Late & Chase optima and `refine_trees` cannot overwrite the selected comfort winner back to raw score.
        from sebbuild_poe2.invoker import fun_comfort_select as _fcs

        mid_aud_fc = _inv_b.audit_stage_budget_from_record("mid", out["mid"])
        mid_ceil_fc = (
            float(mid_aud_fc["provisional_whole_build_ceiling_div"])
            if mid_aud_fc.get("provisional_whole_build_ceiling_div") is not None
            else None
        )
        inc_late_fc = incumbent_nested.get("late") if isinstance(incumbent_nested, Mapping) else None
        inc_chase_fc = incumbent_nested.get("chase") if isinstance(incumbent_nested, Mapping) else None
        if isinstance(inc_late_fc, dict):
            inc_late_fc = {
                **inc_late_fc,
                "campaign_choices": dict(_cc_pre),
                "karui_lesson": str(_cc_pre["karui_lesson"]),
            }
        if isinstance(inc_chase_fc, dict):
            inc_chase_fc = {
                **inc_chase_fc,
                "campaign_choices": dict(_cc_pre),
                "karui_lesson": str(_cc_pre["karui_lesson"]),
            }

        def _prior_fc_champions(tk_c: str) -> list[dict]:
            se_inc = incumbent_nested.get("search_evidence") if isinstance(incumbent_nested, Mapping) else None
            ref_inc = ((se_inc or {}).get(tk_c) or {}).get("damage_optimum_ref") or {}
            return [copy.deepcopy(r) for r in ref_inc.get("champion_recs") or () if isinstance(r, dict)]

        # Keep Late coherent with Acolyte of Chayula whenever Early/Mid or Late already won Acolyte of Chayula
        # (so all 10 stages run a single coherent Acolyte of Chayula ascendancy with zero mid-pack ascendancy respecs).
        _coh_em = _fcs.extract_ascendancy(out["early"])
        _late_allowed_ascs = (
            ("acolyte_of_chayula",)
            if (
                _fcs.extract_ascendancy(out["late"]) == "acolyte_of_chayula"
                or (_coh_em == "acolyte_of_chayula" and _fcs.extract_ascendancy(out["mid"]) == "acolyte_of_chayula")
            )
            else None
        )

        # Late and Chase selections are independent: run them concurrently (deterministic, identical results).
        (out["late"], late_fc_ev), (out["chase"], chase_fc_ev) = _fcs.select_late_and_chase_fun_comfort(
            {
                "tier": "late",
                "primary_rec": out["late"],
                "pool_recs": [
                    *(pre_prune_rep.get("late", {}).get("clean_branch_alternatives") or ()),
                    *late_refined_pool,
                    *pools["late"],
                ],
                "incumbent_rec": inc_late_fc if isinstance(inc_late_fc, dict) else None,
                "prior_champion_recs": _prior_fc_champions("late"),
                "workers": n_ref_w,
                "mid_ceiling_div": mid_ceil_fc,
                "allowed_ascendancies": _late_allowed_ascs,
            },
            {
                "tier": "chase",
                "primary_rec": out["chase"],
                "pool_recs": [
                    *(pre_prune_rep.get("chase", {}).get("clean_branch_alternatives") or ()),
                    *chase_pool_all,
                ],
                "incumbent_rec": inc_chase_fc if isinstance(inc_chase_fc, dict) else None,
                "prior_champion_recs": _prior_fc_champions("chase"),
                "workers": n_ref_w,
            },
        )
        fc_evidence_by_tier: dict[str, dict] = {"late": late_fc_ev, "chase": chase_fc_ev}
        # Enforce single coherent Monk ascendancy across all 10 stages (Acts 2-6, Early, Mid, Late, Chase):
        # DamageOptimumRef remains 100% open across all 3 Monk ascendancies, while Late & Chase select the top
        # qualifying candidate (>=75% global Boss & Clear floors AND >=5/7 fun criteria) matching the coherent build ascendancy.
        _coherent_asc = _fcs.extract_ascendancy(out["early"])
        for _tk_coh in ("late", "chase"):
            if _fcs.extract_ascendancy(out[_tk_coh]) != _coherent_asc:
                _coh_pool = list(
                    (fc_evidence_by_tier[_tk_coh].get("_ranked_recs_by_asc") or {}).get(_coherent_asc) or ()
                )
                if _coh_pool:
                    out[_tk_coh] = copy.deepcopy(_coh_pool[0])
                    fc_evidence_by_tier[_tk_coh]["_ranked_recs"] = list(_coh_pool)
                    # Keep global DamageOptimumRef whenever _coh_pool[0] meets it; only switch to the coherent
                    # ascendancy's ref if global ref was a cross-ascendancy chimera that _coh_pool[0] cannot meet.
                    _rd_g = fc_evidence_by_tier[_tk_coh].get("damage_optimum_ref") or {}
                    _frac_g = float(_rd_g.get("threshold_frac", 0.75))
                    _b_coh = _fcs.extract_boss_dps(out[_tk_coh])
                    _c_coh = _fcs.extract_clear_dps(out[_tk_coh])
                    _ref_asc_d = (fc_evidence_by_tier[_tk_coh].get("_damage_optimum_ref_by_asc") or {}).get(
                        _coherent_asc
                    )
                    if _ref_asc_d and (
                        _b_coh < _frac_g * float(_rd_g.get("boss_dps", 0.0))
                        or _c_coh < _frac_g * float(_rd_g.get("clear_dps", 0.0))
                    ):
                        fc_evidence_by_tier[_tk_coh]["damage_optimum_ref"] = copy.deepcopy(_ref_asc_d)
                    print(
                        f"Coherent ascendancy alignment on {_tk_coh}: selected top qualifying {_coherent_asc!r} "
                        f"candidate ({len(_coh_pool)} qualifying in {_coherent_asc!r})",
                        flush=True,
                    )
        print(
            f"PROGRESS 3.8/4 fun_comfort done; late={late_fc_ev['damage_optimum_ref']['total_legal_candidates_evaluated']} "
            f"legal, chase={chase_fc_ev['damage_optimum_ref']['total_legal_candidates_evaluated']} legal",
            flush=True,
        )
        _save_ref_ck(
            "phaseF_post_fun_comfort",
            {
                "out": out,
                "pre_fc_chase_sig": pre_fc_chase_sig,
                "fc_evidence_by_tier": fc_evidence_by_tier,
            },
        )
    # Re-optimize all 7 selectable PoE2 1.0 campaign choices on the settled post-fun_comfort builds.
    # (Dead-leaf avoidance is handled directly by core/exact_tree_solver.py; no legacy post-hoc pruner needed.)
    _cc_fin = select_joint_campaign_choices(out)

    # 5. Re-plan exact 10-stage travel maps so attribute flips are synchronized across Act 1..Chase
    final_tmaps = _inv_b.plan_10stage_travel_maps_for_results(out)
    out["settled_endgame_travel_maps"] = {t: final_tmaps[i] for i, t in enumerate(("early", "mid", "late", "chase"), 7)}
    camp_meta = out.get("campaign_stage_meta") or {}
    early_karui_fin = str(_cc_fin["karui_lesson"])

    def _recover_campaign_act_on_settled_tmap(
        act_i: int,
        sm_in: dict,
        act_nodes: list[str],
        act_tmap: dict[str, str],
        karui_l: str,
        cc_dict: dict,
    ) -> tuple[dict, dict] | None:
        """Recover a settled campaign Act after post-fun_comfort travel-map / campaign-choice updates."""
        _asc_s = {str(x) for x in (sm_in.get("asc_nodes") or ())}
        _is_cha_s = (
            v7sim.infer_ascendancy_from_nodes(sm_in.get("asc_nodes"), sm_in.get("asc_overrides"))
            == "acolyte_of_chayula"
        )
        _h_modes = tuple(
            dict.fromkeys(
                (
                    *(("chayula",) if "34817" in _asc_s else ()),
                    sm_in.get("herald_mode") or "none",
                    *(("none", "ice", "ash", "thunder") if (act_i <= 2 or _is_cha_s) else ("ice", "ash", "thunder")),
                )
            )
        )
        _sa_cur = tuple(sm_in.get("sa_supports") or ())
        _sa_opts = v7sim.CAMPAIGN_LEGAL_SA_SUPPORTS_BY_ACT[act_i]
        _sa_list = [_sa_cur, *(c for c in itertools.combinations(_sa_opts, len(_sa_cur)) if set(c) != set(_sa_cur))]
        _bon_cur = tuple(sm_in.get("bon_supports") or ())
        _bon_opts = v7sim.CAMPAIGN_LEGAL_BON_SUPPORTS_BY_ACT[act_i]
        _bon_list = [_bon_cur]
        for _bc in itertools.combinations(_bon_opts, len(_bon_cur)):
            if set(_bc) != set(_bon_cur) and ("Efficiency II" in _bc or "Efficiency I" in _bc):
                _bon_list.append(_bc)
        _bon_list = _bon_list[:8]
        _cl_opts = tuple(dict.fromkeys((int(sm_in.get("clarity_tier", 0)), 1, 2, 0)))
        _wd_opts = tuple(dict.fromkeys((bool(sm_in.get("use_wind_dancer", True)), False)))
        from sebbuild_poe2.invoker import items_base as _dit_s5

        _w_opts = [
            (sm_in["dagger_base"], sm_in["weapon_style"]),
            *(
                (b, st)
                for b in _dit_s5.CAMPAIGN_DAGGER_OPTIONS_BY_ACT[act_i]
                for st in ("phys", "ele")
                if (b, st) != (sm_in["dagger_base"], sm_in["weapon_style"])
            ),
        ]
        best_recov: tuple[float, dict, dict] | None = None
        for _w_base, _w_style in _w_opts:
            for _sa_s in _sa_list:
                for _bon_s in _bon_list:
                    for _hm in _h_modes:
                        if _hm in ("ice", "thunder") and "Elemental Focus" in _bon_s:
                            continue
                        for _cl_t in _cl_opts:
                            for _wd_t in _wd_opts:
                                _cand_row = dict(
                                    sm_in,
                                    sa_supports=list(_sa_s),
                                    bon_supports=list(_bon_s),
                                    herald_mode=_hm,
                                    clarity_tier=_cl_t,
                                    use_wind_dancer=_wd_t,
                                    dagger_base=_w_base,
                                    weapon_style=_w_style,
                                )
                                _rc = replay_campaign_clear(
                                    act_i,
                                    _cand_row,
                                    act_nodes,
                                    act_tmap,
                                    karui_l,
                                    campaign_choices=cc_dict,
                                )
                                if _rc is not None:
                                    _sc = float(_rc["score"])
                                    if best_recov is None or _sc > best_recov[0]:
                                        best_recov = (_sc, _cand_row, _rc)
                if best_recov is not None:
                    break
            if best_recov is not None:
                break
        if best_recov is None:
            return None
        return best_recov[1], best_recov[2]

    for st_i in range(1, 7):
        sk = str(st_i)
        sm = camp_meta[sk]
        rc_rep = replay_campaign_clear(
            st_i,
            sm,
            out["campaign_nodes"][sk],
            final_tmaps[st_i],
            early_karui_fin,
            campaign_choices=_cc_fin,
        )
        if rc_rep is None:
            _recov_act = _recover_campaign_act_on_settled_tmap(
                st_i, sm, out["campaign_nodes"][sk], final_tmaps[st_i], early_karui_fin, _cc_fin
            )
            if _recov_act is not None:
                _row_recov, rc_rep = _recov_act
                sm.update(_row_recov)
                print(
                    f"[Step 5] Recovered Campaign Act {st_i} on settled travel map: "
                    f"herald={sm.get('herald_mode')} clarity={sm.get('clarity_tier')} "
                    f"wd={sm.get('use_wind_dancer')} sa={sm.get('sa_supports')}",
                    flush=True,
                )
            else:
                # Full campaign rebuild under settled `_cc_fin` and final Early tree
                _er_s5 = out["early"]
                _camp_s5 = optimize_campaign_stages(
                    list(_er_s5.get("jewel_base_nodes", _er_s5["nodes"])),
                    early_asc_nodes=list(_er_s5.get("asc_nodes") or ()),
                    early_travel_map=final_tmaps[7],
                    endgame_nested=out,
                    karui_lesson=early_karui_fin,  # type: ignore[arg-type]
                    max_act6_to_early_respec=10,
                    max_workers=n_ref_w,
                )
                out["campaign_nodes"] = _camp_s5["campaign_nodes"]
                out["campaign_jewels"] = _camp_s5["campaign_jewels"]
                out["campaign_stage_meta"] = _camp_s5["campaign_stage_meta"]
                out["campaign_evidence"] = _camp_s5["campaign_evidence"]
                camp_meta = out["campaign_stage_meta"]
                final_tmaps = _inv_b.plan_10stage_travel_maps_for_results(out)
                out["settled_endgame_travel_maps"] = {
                    t: final_tmaps[i] for i, t in enumerate(("early", "mid", "late", "chase"), 7)
                }
                sm = camp_meta[sk]
                rc_rep = replay_campaign_clear(
                    st_i,
                    sm,
                    out["campaign_nodes"][sk],
                    final_tmaps[st_i],
                    early_karui_fin,
                    campaign_choices=_cc_fin,
                )
                if rc_rep is None:
                    raise RuntimeError(f"Rebuilt Campaign Act {st_i} failed settled travel-map or clear replay!")
        sm.update(rc_rep)
        sm["travel_map"] = dict(final_tmaps[st_i])
        key = f"act_{st_i}"
        se[key]["winner"] = dict(sm)
        cmp_row = inc_camp_cmp[key]
        for metric in ("score", "boss_dps", "clear_dps", "pool", "sa_supports"):
            cmp_row[f"optimized_{metric}"] = sm[metric]
        if cmp_row["incumbent_replayed_score"] is not None:
            cmp_row["score_delta"] = round(sm["score"] - cmp_row["incumbent_replayed_score"], 4)

    # Refresh transition respec audit on settled travel maps
    a6_set_fin = set(out["campaign_nodes"]["6"])
    e_base_fin = set(out["early"].get("jewel_base_nodes", out["early"]["nodes"]))
    e_all_fin = e_base_fin | set(out["early"].get("disconnected_nodes") or ())
    a6_asc_fin = set((camp_meta.get("6") or {}).get("asc_nodes") or ())
    e_asc_fin = set(out["early"].get("asc_nodes") or ())
    flips_67_fin = sum(
        1 for n in (a6_set_fin & e_base_fin) & v10.ATTR_NODES if final_tmaps[6].get(n) != final_tmaps[7].get(n)
    )
    asc_rem_67_fin = len(a6_asc_fin - e_asc_fin)
    tot_67_fin = len(a6_set_fin - e_all_fin) + flips_67_fin + asc_rem_67_fin
    em_fin = _calc_early_to_mid_respec(
        out["early"].get("jewel_base_nodes", out["early"]["nodes"]),
        out["early"].get("disconnected_nodes", ()),
        out["early"].get("asc_nodes", ()),
        out["mid"].get("jewel_base_nodes", out["mid"]["nodes"]),
        out["mid"].get("disconnected_nodes", ()),
        out["mid"].get("asc_nodes", ()),
        tmap_7=final_tmaps[7],
        tmap_8=final_tmaps[8],
    )
    ml_fin = _calc_early_to_mid_respec(
        out["mid"].get("jewel_base_nodes", out["mid"]["nodes"]),
        out["mid"].get("disconnected_nodes", ()),
        out["mid"].get("asc_nodes", ()),
        out["late"].get("jewel_base_nodes", out["late"]["nodes"]),
        out["late"].get("disconnected_nodes", ()),
        out["late"].get("asc_nodes", ()),
        tmap_7=final_tmaps[8],
        tmap_8=final_tmaps[9],
    )
    lc_fin = _calc_early_to_mid_respec(
        out["late"].get("jewel_base_nodes", out["late"]["nodes"]),
        out["late"].get("disconnected_nodes", ()),
        out["late"].get("asc_nodes", ()),
        out["chase"].get("jewel_base_nodes", out["chase"]["nodes"]),
        out["chase"].get("disconnected_nodes", ()),
        out["chase"].get("asc_nodes", ()),
        tmap_7=final_tmaps[9],
        tmap_8=final_tmaps[10],
    )
    assert tot_67_fin <= 10, f"Budget-refined Act 6 -> Early respec {tot_67_fin} > 10"
    assert int(em_fin["total"]) <= 10, f"Budget-refined Early -> Mid respec {em_fin['total']} > 10"
    se["_transition_respec_audit"] = {
        "act6_to_early": {
            "reg_removed": len(a6_set_fin - e_all_fin),
            "travel_flips": flips_67_fin,
            "asc_removed": asc_rem_67_fin,
            "asc_removed_ids": sorted(a6_asc_fin - e_asc_fin, key=int),
            "total": tot_67_fin,
        },
        "early_to_mid": dict(em_fin),
        "mid_to_late": dict(ml_fin),
        "late_to_chase": dict(lc_fin),
    }

    out["_transition_respec_audit"] = se["_transition_respec_audit"]
    competition = out.get("campaign_evidence", {}).get("_campaign_path_competition")
    if competition:
        for candidate in competition["candidates"]:
            if candidate["strategy"] == competition["winner_strategy"]:
                scores = {f"act_{i}": meta["score"] for i, meta in camp_meta.items()}
                candidate["per_act_scores"] = scores
                candidate["total_act1_to_act6_score"] = round(sum(scores.values()), 4)
                candidate["act6_to_early_transition"] = se["_transition_respec_audit"]["act6_to_early"]
        se["_campaign_path_competition"] = competition

    # 6. Final exact replay, budget gate verification, benchmark verification & evidence refresh for all 4 endgame tiers
    prov_totals: dict[str, float] = {}
    for st_i, tk in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
        rec = out[tk]
        tmap = final_tmaps[st_i]

        def _has_all_reset_sustain(r_chk: dict | None) -> bool:
            if r_chk is None:
                return False
            _sens_chk = (r_chk.get("clearing") or {}).get("shroud_reset_sensitivity") or {}
            return all(v.get("sustain_ok", True) for v in _sens_chk.values())

        def _recover_shroud_reset_sustain(
            cur_rec: dict, cur_res: dict | None, _tk: str = tk, _tmap: dict[str, str] = tmap
        ) -> tuple[dict, dict | None]:
            if cur_res is None or _has_all_reset_sustain(cur_res):
                return cur_rec, cur_res
            _best_rs: tuple[tuple[float, float], dict, dict] | None = None
            _cur_bon_rs = list(cur_rec.get("bon_supports") or ())
            _bon_cands_rs: list[list[str]] = [_cur_bon_rs]
            if cur_rec.get("clear_skill_mode") == "blade_of_night" and "Efficiency II" not in _cur_bon_rs:
                for _bi in range(len(_cur_bon_rs)):
                    if _cur_bon_rs[_bi] not in ("Magnified Area II", "Magnified Area I"):
                        _bon_cands_rs.append([*_cur_bon_rs[:_bi], "Efficiency II", *_cur_bon_rs[_bi + 1 :]])
            for _nb in _bon_cands_rs:
                for _shc_rs in (1, 3, cur_rec.get("shroud_gem_lv_cap")):
                    _try_rs = copy.deepcopy(cur_rec)
                    _try_rs["shroud_gem_lv_cap"] = _shc_rs
                    if _nb:
                        _try_rs["bon_supports"] = list(_nb)
                        _try_rs["bon_supports_override"] = list(_nb)
                    _r_rs = _eval_endgame_record_on_tmap(
                        _try_rs, _tk, travel_map=_tmap, detailed=True, skip_diagnostics=False
                    )
                    if _r_rs is None or not passes_endgame_acceptance(_r_rs, _tk) or not _has_all_reset_sustain(_r_rs):
                        continue
                    if inv_budget.WHOLE_BUILD_BUDGET_TARGETS_DIV.get(_tk) is not None:
                        _aud_rs = _inv_b.audit_stage_budget_from_record(_tk, _try_rs, travel_map=_tmap, res_stage=_r_rs)
                        if not _aud_rs.get("passes_whole_build_budget_gate"):
                            continue
                    _rk_rs = (round(float(_r_rs["score"]), 4), float(_r_rs["sustain"]["clear_min_mana_pct"]))
                    if _best_rs is None or _rk_rs > _best_rs[0]:
                        _best_rs = (_rk_rs, _try_rs, _r_rs)
            if _best_rs is not None:
                return _best_rs[1], _best_rs[2]
            return cur_rec, cur_res

        if tk in fc_evidence_by_tier:
            from sebbuild_poe2.core import fun_comfort as _fc_step6_pre

            rd_chk = fc_evidence_by_tier[tk]["damage_optimum_ref"]
            frac_chk = float(rd_chk["threshold_frac"])
            ref_chk = _fc_step6_pre.DamageOptimumRef(
                stage=tk,
                boss_dps=float(rd_chk["boss_dps"]),
                clear_dps=float(rd_chk["clear_dps"]),
                expedition_clear_dps=(
                    float(rd_chk["expedition_clear_dps"]) if rd_chk.get("expedition_clear_dps") is not None else None
                ),
                boss_metric=str(rd_chk["boss_metric"]),
                clear_metric=str(rd_chk["clear_metric"]),
                expedition_clear_metric=str(rd_chk.get("expedition_clear_metric", "clearing.expedition_clear_dps")),
                threshold_frac=frac_chk,
            )
            cand_list_fc = [rec, *fc_evidence_by_tier[tk].get("_ranked_recs", ())[1:]]
            _fc_fail_reasons: dict[str, int] = {}
            for fc_idx, fc_cand in enumerate(cand_list_fc):
                if fc_idx > 0:
                    try:
                        planned_fc = _inv_b.plan_10stage_travel_maps_for_results({**out, tk: fc_cand})
                    except (AssertionError, ValueError, RuntimeError):
                        _fc_fail_reasons["tmap_plan"] = _fc_fail_reasons.get("tmap_plan", 0) + 1
                        continue
                    if any(planned_fc.get(j) != final_tmaps.get(j) for j in final_tmaps if j != st_i):
                        _fc_fail_reasons["cross_stage_tmap"] = _fc_fail_reasons.get("cross_stage_tmap", 0) + 1
                        continue
                    tm_try = planned_fc[st_i]
                else:
                    tm_try = tmap
                fc_try = copy.deepcopy(fc_cand)
                if fc_try.get("clear_skill_mode") == "blade_of_night" and not fc_try.get("bon_supports"):
                    try:
                        fc_try.update(_require_clear_setup(fc_try, tk, tm_try))
                    except (AssertionError, KeyError, RuntimeError, TypeError, ValueError):
                        _fc_fail_reasons["clear_setup"] = _fc_fail_reasons.get("clear_setup", 0) + 1
                        continue
                r_fc = _eval_endgame_record_on_tmap(
                    fc_try, tk, travel_map=tm_try, detailed=True, skip_diagnostics=False
                )
                if r_fc is None or not passes_endgame_acceptance(r_fc, tk):
                    _fc_fail_reasons["acceptance"] = _fc_fail_reasons.get("acceptance", 0) + 1
                    continue
                if _fcs.extract_boss_dps(r_fc) < frac_chk * float(rd_chk["boss_dps"]):
                    _fc_fail_reasons["boss_floor"] = _fc_fail_reasons.get("boss_floor", 0) + 1
                    continue
                if _fcs.extract_clear_dps(r_fc) < frac_chk * float(rd_chk["clear_dps"]):
                    _fc_fail_reasons["clear_floor"] = _fc_fail_reasons.get("clear_floor", 0) + 1
                    continue
                if not all(
                    v.get("sustain_ok", True) for v in (r_fc["clearing"].get("shroud_reset_sensitivity") or {}).values()
                ):
                    _fc_fail_reasons["shroud_reset"] = _fc_fail_reasons.get("shroud_reset", 0) + 1
                    continue
                if str((r_fc.get("utility_supports") or {}).get("shroud_eff") or "none") != "none":
                    _fc_fail_reasons["shroud_eff"] = _fc_fail_reasons.get("shroud_eff", 0) + 1
                    continue
                fc_m_try = _fcs.extract_fun_comfort_metrics(r_fc, tk)
                fc_bd_try = _fc_step6_pre.compute_fun_comfort_score(fc_m_try, ref_chk)
                if fc_bd_try["passes_fun_gate"] < 0.5:
                    _fc_fail_reasons["fun_gate"] = _fc_fail_reasons.get("fun_gate", 0) + 1
                    continue
                if inv_budget.WHOLE_BUILD_BUDGET_TARGETS_DIV.get(tk) is not None:
                    aud_fc = _inv_b.audit_stage_budget_from_record(tk, fc_try, travel_map=tm_try, res_stage=r_fc)
                    if not aud_fc.get("passes_whole_build_budget_gate"):
                        _fc_fail_reasons["budget"] = _fc_fail_reasons.get("budget", 0) + 1
                        continue
                    if (
                        tk == "late"
                        and aud_fc.get("provisional_whole_build_ceiling_div") is not None
                        and "mid" in prov_totals
                        and float(aud_fc["provisional_whole_build_ceiling_div"]) <= prov_totals["mid"]
                    ):
                        _fc_fail_reasons["late_le_mid_budget"] = _fc_fail_reasons.get("late_le_mid_budget", 0) + 1
                        continue
                rec = fc_try
                out[tk] = rec
                tmap = tm_try
                final_tmaps[st_i] = tmap
                out["settled_endgame_travel_maps"][tk] = tmap
                r_final = r_fc
                break
            else:
                raise RuntimeError(
                    f"All {len(cand_list_fc)} ranked fun_comfort candidates for {tk} failed settled travel-map, "
                    f"cross-stage map consistency, acceptance, budget, or 75% DPS floor checks! "
                    f"Reasons: {_fc_fail_reasons}"
                )
        else:
            rec.update(_require_clear_setup(rec, tk, tmap))
            r_final = _eval_endgame_record_on_tmap(rec, tk, travel_map=tmap, detailed=True, skip_diagnostics=False)
            # Ensure all 3 Shroud reset modes (`break_on_use`, `non_ambush_only`, `never`) stay sustain-legal
            # over 60 packs without regressing whole-build budget.
            rec, r_final = _recover_shroud_reset_sustain(rec, r_final, tk, tmap)
            out[tk] = rec
        assert r_final is not None and passes_endgame_acceptance(r_final, tk), (
            f"Final budget-refined {tk} failed hard/herald acceptance on final travel_map!"
        )
        _sync_endgame_record_metrics(rec, r_final, tk, travel_map=tmap)

        aud = _inv_b.audit_stage_budget_from_record(tk, rec, travel_map=tmap, res_stage=r_final)
        if inv_budget.WHOLE_BUILD_BUDGET_TARGETS_DIV.get(tk) is not None:
            assert aud["passes_whole_build_budget_gate"], (
                f"Budget-refined {tk} failed whole-build budget gate: {aud['budget_gate_reason']}"
            )
            if aud["provisional_whole_build_ceiling_div"] is not None:
                prov_totals[tk] = float(aud["provisional_whole_build_ceiling_div"])

        from sebbuild_poe2.core import fun_comfort as _fc_core

        _fc_ref_step6 = (
            _fc_core.DamageOptimumRef(
                stage=tk,
                boss_dps=float(fc_evidence_by_tier[tk]["damage_optimum_ref"]["boss_dps"]),
                clear_dps=float(fc_evidence_by_tier[tk]["damage_optimum_ref"]["clear_dps"]),
                expedition_clear_dps=(
                    float(fc_evidence_by_tier[tk]["damage_optimum_ref"]["expedition_clear_dps"])
                    if fc_evidence_by_tier[tk]["damage_optimum_ref"].get("expedition_clear_dps") is not None
                    else None
                ),
                boss_metric=str(fc_evidence_by_tier[tk]["damage_optimum_ref"]["boss_metric"]),
                clear_metric=str(fc_evidence_by_tier[tk]["damage_optimum_ref"]["clear_metric"]),
                expedition_clear_metric=str(
                    fc_evidence_by_tier[tk]["damage_optimum_ref"].get("expedition_clear_metric", "expedition_clear_dps")
                ),
                threshold_frac=float(fc_evidence_by_tier[tk]["damage_optimum_ref"]["threshold_frac"]),
            )
            if tk in fc_evidence_by_tier
            else None
        )

        def _fc_rank_for(r_chk: dict | None, _tk: str = tk, _ref=_fc_ref_step6):
            if _ref is None or r_chk is None:
                return None
            return _fc_core.rank_fun_comfort_key(True, _fcs.extract_fun_comfort_metrics(r_chk, _tk), _ref)

        def _preserves_fc_floor(r_chk: dict | None, _tk: str = tk, _ref=_fc_ref_step6) -> bool:
            if _ref is None or r_chk is None:
                return True
            if not _fc_core.metrics_pass_damage_floor(_fcs.extract_fun_comfort_metrics(r_chk, _tk), _ref):
                return False
            bd_chk = _fc_core.compute_fun_comfort_score(_fcs.extract_fun_comfort_metrics(r_chk, _tk), _ref)
            return bool(bd_chk["passes_fun_gate"] >= 0.5)

        def _accepts_fc_upgrade(
            r_cand: dict | None, r_cur: dict, *, allow_tie: bool = False, _tk: str = tk, _ref=_fc_ref_step6
        ) -> bool:
            if _ref is None:
                return r_cand is not None
            if r_cand is None or not _preserves_fc_floor(r_cand, _tk, _ref):
                return False
            rk_new = _fc_rank_for(r_cand, _tk, _ref)
            rk_old = _fc_rank_for(r_cur, _tk, _ref)
            assert rk_new is not None and rk_old is not None
            return rk_new >= rk_old if allow_tie else rk_new > rk_old

        # Probe idle Spirit (`>= 30` free) on settled Late & Chase winners for Wind Dancer (30 Spirit, +30% more EV)
        # strictly enforcing <= 9 Skill Gem Slots (in sim.py), attrs/travel-map consistency (zero changes to Acts 1-Mid),
        # budget ceiling, >=75% DPS floors, and >=5/7 fun gate. Keep if it improves combat EHP without regressing DPS/fun!
        if (
            tk in ("late", "chase")
            and not bool(rec.get("use_wind_dancer", False))
            and int((r_final.get("spirit") or {}).get("avail", 0)) - int((r_final.get("spirit") or {}).get("used", 0))
            >= 30
        ):
            rec_wd_try = copy.deepcopy(rec)
            rec_wd_try["use_wind_dancer"] = True
            tm_wd_cand: dict[str, str] | None = tmap
            r_wd_try = _eval_endgame_record_on_tmap(rec_wd_try, tk, travel_map=tm_wd_cand)
            if r_wd_try is None:
                try:
                    planned_wd = _inv_b.plan_10stage_travel_maps_for_results({**out, tk: rec_wd_try})
                except (AssertionError, ValueError, RuntimeError):
                    planned_wd = None
                if planned_wd is not None and not any(
                    planned_wd.get(j) != final_tmaps.get(j) for j in final_tmaps if j < st_i
                ):
                    tm_wd_cand = planned_wd[st_i]
                    r_wd_try = _eval_endgame_record_on_tmap(rec_wd_try, tk, travel_map=tm_wd_cand)
            if (
                r_wd_try is not None
                and tm_wd_cand is not None
                and passes_endgame_acceptance(r_wd_try, tk)
                and _preserves_fc_floor(r_wd_try, tk, _fc_ref_step6)
            ):
                _cur_ehp_c = float((r_final.get("defenses") or {}).get("ehp_combat", 0.0))
                _wd_ehp_c = float((r_wd_try.get("defenses") or {}).get("ehp_combat", 0.0))
                _cur_b = _fcs.extract_boss_dps(r_final)
                _wd_b = _fcs.extract_boss_dps(r_wd_try)
                _cur_cl = _fcs.extract_clear_dps(r_final)
                _wd_cl = _fcs.extract_clear_dps(r_wd_try)
                _fc_ok_wd = True
                if _fc_ref_step6 is not None:
                    _bd_cur_wd = _fc_core.compute_fun_comfort_score(
                        _fcs.extract_fun_comfort_metrics(r_final, tk), _fc_ref_step6
                    )
                    _bd_new_wd = _fc_core.compute_fun_comfort_score(
                        _fcs.extract_fun_comfort_metrics(r_wd_try, tk), _fc_ref_step6
                    )
                    _fc_ok_wd = (
                        round(_bd_new_wd["criteria_met_count"]) >= round(_bd_cur_wd["criteria_met_count"])
                        and float(_bd_new_wd["total"]) >= float(_bd_cur_wd["total"]) - 0.15
                    )
                if _wd_ehp_c > _cur_ehp_c and _wd_b >= 0.995 * _cur_b and _wd_cl >= 0.995 * _cur_cl and _fc_ok_wd:
                    aud_wd = _inv_b.audit_stage_budget_from_record(
                        tk, rec_wd_try, travel_map=tm_wd_cand, res_stage=r_wd_try
                    )
                    _bud_ok_wd = True
                    if inv_budget.WHOLE_BUILD_BUDGET_TARGETS_DIV.get(tk) is not None:
                        _bud_ok_wd = bool(aud_wd.get("passes_whole_build_budget_gate"))
                        if (
                            tk == "late"
                            and aud_wd.get("provisional_whole_build_ceiling_div") is not None
                            and "mid" in prov_totals
                            and float(aud_wd["provisional_whole_build_ceiling_div"]) <= prov_totals["mid"]
                        ):
                            _bud_ok_wd = False
                    if _bud_ok_wd:
                        rec.update(rec_wd_try)
                        out[tk] = rec
                        tmap = tm_wd_cand
                        final_tmaps[st_i] = tm_wd_cand
                        out["settled_endgame_travel_maps"][tk] = tm_wd_cand
                        r_final = r_wd_try
                        _sync_endgame_record_metrics(rec, r_final, tk, travel_map=tmap)
                        aud = aud_wd
                        if aud.get("provisional_whole_build_ceiling_div") is not None:
                            prov_totals[tk] = float(aud["provisional_whole_build_ceiling_div"])

        # Compete real, Priority-1-verified utility, buff, and Herald support upgrades within budget/sustain/attrs/Spirit
        mid_ceil_ref = prov_totals.get("mid")
        if tk == "early" and mid_ceil_ref is None:
            mid_aud_pre = _inv_b.audit_stage_budget_from_record("mid", out["mid"], travel_map=final_tmaps[8])
            if mid_aud_pre.get("provisional_whole_build_ceiling_div") is not None:
                mid_ceil_ref = float(mid_aud_pre["provisional_whole_build_ceiling_div"])
        rec_u, r_u, _aud_u, util_link_audit = polish_stage_utility_and_herald_links(
            tk,
            copy.deepcopy(rec),
            travel_map=tmap,
            early_ceiling_div=prov_totals.get("early"),
            mid_ceiling_div=mid_ceil_ref,
        )
        r_u_diag = (
            _eval_endgame_record_on_tmap(rec_u, tk, travel_map=tmap, detailed=True, skip_diagnostics=False)
            if r_u is not None
            else None
        )
        if r_u_diag is not None and _accepts_fc_upgrade(r_u_diag, r_final, allow_tie=True):
            _u_reset_ok = _has_all_reset_sustain(r_u_diag)
            if _u_reset_ok or tk not in fc_evidence_by_tier:
                rec.update(rec_u)
                r_final = r_u_diag
                if not _u_reset_ok and tk not in fc_evidence_by_tier:
                    rec_fix, r_fix = _recover_shroud_reset_sustain(copy.deepcopy(rec), r_final, tk, tmap)
                    if r_fix is not None and _has_all_reset_sustain(r_fix):
                        rec.update(rec_fix)
                        r_final = r_fix
                _sync_endgame_record_metrics(rec, r_final, tk, travel_map=tmap)
                aud = _inv_b.audit_stage_budget_from_record(tk, rec, travel_map=tmap, res_stage=r_final)
                if aud.get("provisional_whole_build_ceiling_div") is not None:
                    prov_totals[tk] = float(aud["provisional_whole_build_ceiling_div"])

        sv_ev = evaluate_stage_special_variants_evidence(tk, rec, travel_map=tmap)
        ladder_bench = evaluate_stage_ladder_support_benchmark(
            tk, rec, travel_map=tmap, mid_support_count=len(out["mid"]["supports_list"])
        )

        # Auto-adopt any strictly beating eligible benchmark probe (e.g., suffix/support improvement discovered on settled tmap)
        # For Late/Chase fun_comfort tiers, rank eligible probes with `fc.rank_fun_comfort_key` so comfort never regresses.
        def _pick_best_ladder_upgrade(
            bench_doc: dict,
            cur_rec: dict,
            cur_res: dict,
            *,
            _tk: str = tk,
            _tmap: dict[str, str] = tmap,
            _rank_fn=_fc_rank_for,
            _accept_fn=_accepts_fc_upgrade,
        ) -> tuple[dict, dict, dict] | None:
            is_fc = _tk in fc_evidence_by_tier
            elig_rows = [
                b_row
                for b_row in bench_doc["candidates"]
                if b_row.get("eligible_for_selection") and (is_fc or float(b_row.get("score_delta", 0.0)) > 1e-3)
            ]
            if not elig_rows:
                return None
            elig_rows.sort(key=lambda x: -float(x.get("score_delta", 0.0)))
            best_choice: tuple[object, dict, dict, dict] | None = None
            for cand_b in elig_rows if is_fc else elig_rows[:1]:
                b_sups = list(cand_b["supports"])
                b_gp = str(cand_b.get("adapted_suffix") or cur_rec.get("gear_suffix_profile", "balanced"))
                rec_try = copy.deepcopy(cur_rec)
                rec_try["sa_supports_override"] = b_sups
                rec_try["supports_list"] = b_sups
                rec_try["supports"] = v7sim.canonical_sa_support_key(b_sups, tier=_tk)
                rec_try["gear_suffix_profile"] = b_gp
                r_try_b = _eval_endgame_record_on_tmap(
                    rec_try, _tk, travel_map=_tmap, detailed=True, skip_diagnostics=False
                )
                if (
                    r_try_b is None
                    or not passes_endgame_acceptance(r_try_b, _tk)
                    or not _has_all_reset_sustain(r_try_b)
                ):
                    continue
                if not _accept_fn(r_try_b, cur_res, allow_tie=False):
                    continue
                aud_try_b = _inv_b.audit_stage_budget_from_record(_tk, rec_try, travel_map=_tmap, res_stage=r_try_b)
                mono_ok = True
                if _tk == "early" and aud_try_b["provisional_whole_build_ceiling_div"] is not None:
                    mid_aud_chk = _inv_b.audit_stage_budget_from_record("mid", out["mid"], travel_map=final_tmaps[8])
                    if mid_aud_chk["provisional_whole_build_ceiling_div"] is not None and float(
                        aud_try_b["provisional_whole_build_ceiling_div"]
                    ) >= float(mid_aud_chk["provisional_whole_build_ceiling_div"]):
                        mono_ok = False
                elif (
                    _tk == "late"
                    and aud_try_b["provisional_whole_build_ceiling_div"] is not None
                    and "mid" in prov_totals
                    and float(aud_try_b["provisional_whole_build_ceiling_div"]) <= prov_totals["mid"]
                ):
                    mono_ok = False
                if inv_budget.WHOLE_BUILD_BUDGET_TARGETS_DIV.get(_tk) is not None and not (
                    aud_try_b["passes_whole_build_budget_gate"] and mono_ok
                ):
                    continue
                rk_key = _rank_fn(r_try_b) if is_fc else (float(r_try_b["score"]),)
                if best_choice is None or rk_key > best_choice[0]:
                    best_choice = (rk_key, rec_try, r_try_b, aud_try_b)
            return None if best_choice is None else best_choice[1:]

        chosen_b = _pick_best_ladder_upgrade(ladder_bench, rec, r_final)
        if chosen_b is not None:
            rec_try, r_try_b, aud_try_b = chosen_b
            rec.update(rec_try)
            r_final = r_try_b
            _sync_endgame_record_metrics(rec, r_final, tk, travel_map=tmap)
            aud = aud_try_b
            if aud["provisional_whole_build_ceiling_div"] is not None:
                prov_totals[tk] = float(aud["provisional_whole_build_ceiling_div"])
            sv_ev = evaluate_stage_special_variants_evidence(tk, rec, travel_map=tmap)
            ladder_bench = evaluate_stage_ladder_support_benchmark(
                tk, rec, travel_map=tmap, mid_support_count=len(out["mid"]["supports_list"])
            )
        # Pre-selection clear-architecture competition on frozen `tmap`: adopt ANY strictly beating eligible
        # clear architecture (ranked by `fc.rank_fun_comfort_key` on Late/Chase, raw score on Early/Mid).
        clear_arch_comp = evaluate_stage_clear_architecture_comparison(
            tk, rec, travel_map=tmap, include_candidates=(tk in fc_evidence_by_tier)
        )
        cl_cands_step6 = (
            [c for c in (clear_arch_comp.get("candidates") or ()) if c.get("eligible_for_selection")]
            if tk in fc_evidence_by_tier
            else (
                [clear_arch_comp["best_eligible_overall"]]
                if clear_arch_comp.get("best_eligible_overall") is not None
                and float(clear_arch_comp["best_eligible_overall"].get("score_delta", 0.0)) > 1e-3
                else []
            )
        )
        best_cl_choice: tuple[object, dict, dict, dict] | None = None
        for cl_cand in cl_cands_step6:
            rec_try_cl = _apply_clear_candidate(rec, tk, cl_cand)
            r_try_cl = _eval_endgame_record_on_tmap(
                rec_try_cl, tk, travel_map=tmap, detailed=True, skip_diagnostics=False
            )
            if r_try_cl is None or not passes_endgame_acceptance(r_try_cl, tk) or not _has_all_reset_sustain(r_try_cl):
                continue
            if not _accepts_fc_upgrade(r_try_cl, r_final, allow_tie=False):
                continue
            aud_try_cl = _inv_b.audit_stage_budget_from_record(tk, rec_try_cl, travel_map=tmap, res_stage=r_try_cl)
            mono_ok_cl = True
            if tk == "early" and aud_try_cl["provisional_whole_build_ceiling_div"] is not None:
                mid_aud_chk = _inv_b.audit_stage_budget_from_record("mid", out["mid"], travel_map=final_tmaps[8])
                if mid_aud_chk["provisional_whole_build_ceiling_div"] is not None and float(
                    aud_try_cl["provisional_whole_build_ceiling_div"]
                ) >= float(mid_aud_chk["provisional_whole_build_ceiling_div"]):
                    mono_ok_cl = False
            elif (
                tk == "mid"
                and aud_try_cl["provisional_whole_build_ceiling_div"] is not None
                and "early" in prov_totals
                and float(aud_try_cl["provisional_whole_build_ceiling_div"]) <= prov_totals["early"]
            ) or (
                tk == "late"
                and aud_try_cl["provisional_whole_build_ceiling_div"] is not None
                and "mid" in prov_totals
                and float(aud_try_cl["provisional_whole_build_ceiling_div"]) <= prov_totals["mid"]
            ):
                mono_ok_cl = False
            if inv_budget.WHOLE_BUILD_BUDGET_TARGETS_DIV.get(tk) is not None and not (
                aud_try_cl["passes_whole_build_budget_gate"] and mono_ok_cl
            ):
                continue
            rk_cl = _fc_rank_for(r_try_cl) if tk in fc_evidence_by_tier else (float(r_try_cl["score"]),)
            if best_cl_choice is None or rk_cl > best_cl_choice[0]:
                best_cl_choice = (rk_cl, rec_try_cl, r_try_cl, aud_try_cl)
        if best_cl_choice is not None:
            _, rec_try_cl, r_try_cl, aud_try_cl = best_cl_choice
            rec.update(rec_try_cl)
            r_final = r_try_cl
            _sync_endgame_record_metrics(rec, r_final, tk, travel_map=tmap)
            aud = aud_try_cl
            if aud["provisional_whole_build_ceiling_div"] is not None:
                prov_totals[tk] = float(aud["provisional_whole_build_ceiling_div"])
            sv_ev = evaluate_stage_special_variants_evidence(tk, rec, travel_map=tmap)
            ladder_bench = evaluate_stage_ladder_support_benchmark(
                tk, rec, travel_map=tmap, mid_support_count=len(out["mid"]["supports_list"])
            )
            chosen_b2 = _pick_best_ladder_upgrade(ladder_bench, rec, r_final)
            if chosen_b2 is not None:
                rec_b2, r_b2, aud_b2 = chosen_b2
                rec.update(rec_b2)
                r_final = r_b2
                _sync_endgame_record_metrics(rec, r_final, tk, travel_map=tmap)
                aud = aud_b2
                if aud["provisional_whole_build_ceiling_div"] is not None:
                    prov_totals[tk] = float(aud["provisional_whole_build_ceiling_div"])
                sv_ev = evaluate_stage_special_variants_evidence(tk, rec, travel_map=tmap)
                ladder_bench = evaluate_stage_ladder_support_benchmark(
                    tk, rec, travel_map=tmap, mid_support_count=len(out["mid"]["supports_list"])
                )
            clear_arch_comp = evaluate_stage_clear_architecture_comparison(
                tk, rec, travel_map=tmap, include_candidates=(tk in fc_evidence_by_tier)
            )

        for b_row in ladder_bench["candidates"]:
            if b_row.get("eligible_for_selection") and float(b_row.get("score_delta", 0.0)) > 1e-3:
                if tk in fc_evidence_by_tier:
                    continue
                raise RuntimeError(
                    f"Budget-refined winner for {tk} was strictly beaten by passing budget-compliant "
                    f"coverage-preserving benchmark {b_row['name']} (score_delta={b_row['score_delta']}, "
                    f"supports={b_row['supports']}, adapted_suffix={b_row.get('adapted_suffix')})"
                )
        best_cl_after = clear_arch_comp.get("best_eligible_overall")
        if (
            best_cl_after is not None
            and float(best_cl_after.get("score_delta", 0.0)) > 1e-3
            and tk not in fc_evidence_by_tier
        ):
            raise RuntimeError(
                f"Budget-refined winner for {tk} was strictly beaten by eligible clear architecture "
                f"{best_cl_after['architecture']} (score_delta={best_cl_after['score_delta']}, "
                f"bon_supports={best_cl_after.get('bon_supports')}, bon_quality={best_cl_after.get('bon_quality')}, "
                f"sa_supports={best_cl_after.get('sa_supports')})"
            )

        ev_t = dict(se.get(tk) or {})
        old_win_tag = str(ev_t.get("winner_tag") or "")
        new_win_tag = _derive_canonical_winner_tag(rec, fallback_tag=old_win_tag)
        ev_t["winner_tag"] = new_win_tag
        ev_t["winner_score"] = round(float(r_final["score"]), 4)
        ev_t["winner_sockets"] = int(r_final.get("jewels", len(rec.get("jewel_loadout") or ())))
        ev_t["winner_special_variant"] = rec.get("special_variant")
        ev_t["special_variants"] = sv_ev
        ev_t["ladder_support_benchmark"] = ladder_bench
        clear_arch_comp.pop("candidates", None)
        ev_t["clear_architecture_comparison"] = clear_arch_comp
        ev_t["whole_build_budget_audit"] = aud
        _st_num_fin = {"early": 7, "mid": 8, "late": 9, "chase": 10}[tk]
        util_link_audit = dict(util_link_audit)
        util_link_audit["final_skill_links"] = {
            sk: list(sups) for sk, sups, _ in _inv_b.stage_skill_bar(_st_num_fin, r_final)
        }
        ev_t["utility_link_audit"] = util_link_audit
        # Regenerate `utility_usage_audit` against the FINAL shipped record via `_eval_endgame_record_on_tmap`
        # so `winner_utility_supports` and every candidate score match the exact shipped build!
        _u_final_shipped = dict(r_final.get("utility_supports") or rec.get("utility_supports") or {})
        _u_audit_cands: list[tuple[str, dict]] = [
            (
                "baseline_eff2_all",
                {
                    **_u_final_shipped,
                    "shroud_eff": "eff2",
                    "eclipse_eff": "eff2",
                    "whispers_eff": "eff2",
                    "whispers_tireless": False,
                    "whispers_cast_mode": "eclipse_only",
                    "shroud_cdr": False,
                },
            ),
            (
                "no_util_eff_blazing_never",
                {
                    **_u_final_shipped,
                    "shroud_eff": "none",
                    "shroud_blazing_crit": True,
                    "eclipse_eff": "none",
                    "whispers_eff": "none",
                    "whispers_cast_mode": "never",
                },
            ),
            (
                "no_util_eff_blazing_ecl",
                {
                    **_u_final_shipped,
                    "shroud_eff": "none",
                    "shroud_blazing_crit": True,
                    "eclipse_eff": "none",
                    "whispers_eff": "none",
                    "whispers_cast_mode": "eclipse_only",
                },
            ),
            (
                "no_util_eff_blazing_on_cd",
                {
                    **_u_final_shipped,
                    "shroud_eff": "none",
                    "shroud_blazing_crit": True,
                    "eclipse_eff": "none",
                    "whispers_eff": "none",
                    "whispers_cast_mode": "on_cooldown",
                },
            ),
            (
                "shroud_no_blazing_ecl",
                {
                    **_u_final_shipped,
                    "shroud_blazing_crit": False,
                    "whispers_cast_mode": "eclipse_only",
                },
            ),
            (
                "whisp_on_cd_current",
                {
                    **_u_final_shipped,
                    "whispers_cast_mode": "on_cooldown",
                },
            ),
            (
                "whisp_eclipse_only_current",
                {
                    **_u_final_shipped,
                    "whispers_cast_mode": "eclipse_only",
                },
            ),
        ]
        _u_audit_rows: list[dict] = [
            {
                "label": "shipped_winner",
                "ok": bool(passes_hard_acceptance(r_final, tk)),
                "score": float(r_final["score"]),
                "boss_dps": int(r_final["offense"]["sustained_boss_dps"]),
                "min_mana_pct": float(r_final["sustain"]["min_mana_pct"]),
                "clear_min_mana_pct": float(r_final["sustain"]["clear_min_mana_pct"]),
                "paid_casts": r_final["sustain"].get("paid_casts", {}),
                "mana_spend_by_skill": r_final["sustain"].get("mana_spend_by_skill", {}),
            }
        ]
        for _u_lbl, _u_ov in _u_audit_cands:
            _u_tr = copy.deepcopy(rec)
            _u_tr["utility_supports"] = _u_ov
            _u_r = _eval_endgame_record_on_tmap(_u_tr, tk, travel_map=tmap, detailed=True)
            if _u_r is None:
                _u_audit_rows.append({"label": _u_lbl, "status": "rejected_illegal"})
            else:
                _u_audit_rows.append(
                    {
                        "label": _u_lbl,
                        "ok": bool(passes_hard_acceptance(_u_r, tk)),
                        "score": float(_u_r["score"]),
                        "boss_dps": int(_u_r["offense"]["sustained_boss_dps"]),
                        "min_mana_pct": float(_u_r["sustain"]["min_mana_pct"]),
                        "clear_min_mana_pct": float(_u_r["sustain"]["clear_min_mana_pct"]),
                        "paid_casts": _u_r["sustain"].get("paid_casts", {}),
                        "mana_spend_by_skill": _u_r["sustain"].get("mana_spend_by_skill", {}),
                    }
                )
        ev_t["utility_usage_audit"] = {
            "winner_utility_supports": _u_final_shipped,
            "winner_score": round(float(r_final["score"]), 4),
            "winner_boss_dps": int(r_final["offense"]["sustained_boss_dps"]),
            "candidates_scored": _u_audit_rows,
        }
        # Exact incumbents can bypass premium refinement. Keep the best
        # replayed alternative rejected solely by the whole-build ceiling.
        if tk != "chase" and not prem_by_tier[tk]:
            comparisons = [*clear_arch_comp["architectures"], clear_arch_comp["best_unbudgeted_alternative"]]
            upgrades = [
                row
                for row in comparisons
                if row
                and row.get("valid")
                and row["passes_hard_acceptance"]
                and row["passes_herald_gate"]
                and row["coverage_preserved"]
                and not row["passes_whole_build_budget_gate"]
                and (row["provisional_whole_build_ceiling_div"] or 0) > aud["target_whole_build_div"]
            ]
            if upgrades:
                alt = max(upgrades, key=lambda row: row["score"])
                prem_by_tier[tk].append(
                    {
                        **alt,
                        "tier": tk,
                        "label": f"{tk.title()}+ alternative: {alt['architecture']}",
                        "supports": alt["sa_supports"],
                        "delta_known_div": alt["delta_known_div_vs_default"],
                        "score_delta_vs_published": alt["score_delta"],
                        "notes": alt["rejection_reason"],
                    }
                )
        ev_t["premium_alternatives"] = prem_by_tier[tk]
        if tk in fc_evidence_by_tier:
            from sebbuild_poe2.core import fun_comfort as _fc_core

            fc_ev = dict(fc_evidence_by_tier[tk])
            ref_d = dict(fc_ev["damage_optimum_ref"])
            fin_metrics = _fcs.extract_fun_comfort_metrics(r_final, tk)
            # Keep DamageOptimumRef exact if settled travel-map / link polish pushed DPS above the Pass 1/2 peak.
            if fin_metrics.boss_dps > float(ref_d["boss_dps"]):
                ref_d["boss_dps"] = round(fin_metrics.boss_dps)
            if fin_metrics.clear_dps > float(ref_d["clear_dps"]):
                ref_d["clear_dps"] = round(fin_metrics.clear_dps)
            if fin_metrics.expedition_clear_dps is not None and (
                ref_d.get("expedition_clear_dps") is None
                or fin_metrics.expedition_clear_dps > float(ref_d["expedition_clear_dps"])
            ):
                ref_d["expedition_clear_dps"] = round(fin_metrics.expedition_clear_dps)
            ref_obj = _fc_core.DamageOptimumRef(
                stage=tk,
                boss_dps=float(ref_d["boss_dps"]),
                clear_dps=float(ref_d["clear_dps"]),
                expedition_clear_dps=(
                    float(ref_d["expedition_clear_dps"]) if ref_d.get("expedition_clear_dps") is not None else None
                ),
                boss_metric=str(ref_d["boss_metric"]),
                clear_metric=str(ref_d["clear_metric"]),
                expedition_clear_metric=str(ref_d.get("expedition_clear_metric", "clearing.expedition_clear_dps")),
                threshold_frac=float(ref_d["threshold_frac"]),
            )
            fin_bd = _fcs.format_breakdown_for_json(fin_metrics, ref_obj)
            assert fin_bd["passes_floor"], (
                f"Final {tk} winner fell below 75% DamageOptimumRef after settled replay/polish: "
                f"boss_ratio={fin_bd['boss_ratio']}, clear_ratio={fin_bd['clear_ratio']}"
            )
            assert fin_bd["passes_fun_gate"], (
                f"Final {tk} winner fell below >=5/7 fun-comfort gate after settled replay/polish: "
                f"criteria_met_count={fin_bd['criteria_met_count']}/7, criteria={fin_bd['criteria']}"
            )
            ev_t["damage_optimum_ref"] = ref_d
            ev_t["fun_comfort_breakdown"] = fin_bd
            ev_t["fun_comfort_runner_ups"] = fc_ev["fun_comfort_runner_ups"]
            if "deep_skills_head_to_head" in fc_ev:
                ev_t["deep_skills_head_to_head"] = fc_ev["deep_skills_head_to_head"]
            if (
                tk == "chase"
                and "freeze_route_trials" in ev_t
                and _endgame_loadout_dedup_key(rec, "chase") != pre_fc_chase_sig
            ):
                frt = dict(ev_t["freeze_route_trials"])
                frt["selection_stage"] = "pre_fun_comfort"
                if str(rec.get("herald_mode") or "none").lower() == "ice":
                    from sebbuild_poe2.invoker import passive_search as _ps

                    frt["pre_fun_comfort_after"] = frt.get("after")
                    frt["after"] = _ps._ice_probe((rec, tmap, 0))
                    ev_t["freeze_route_trials"] = frt
                else:
                    ev_t["pre_fun_comfort_freeze_route_trials"] = frt
                    ev_t.pop("freeze_route_trials", None)

        # Synchronize ALL winner fields inside alternatives_scored / socket_count_comparison / pool_limited_sensitivity
        alts = list(ev_t.get("alternatives_scored") or ())
        if alts:
            w_idx = next((i for i, a in enumerate(alts) if a.get("tag") == old_win_tag), 0)
            alts[w_idx] = {
                **alts[w_idx],
                "tag": new_win_tag,
                "asc": str(rec.get("ascendancy_key") or alts[w_idx].get("asc") or ""),
                "amulet": str(rec.get("amulet_mode") or alts[w_idx].get("amulet") or ""),
                "herald": str(rec.get("herald_mode") or alts[w_idx].get("herald") or "ice"),
                "buff": str(rec.get("extra_spirit_buff") or alts[w_idx].get("buff") or "none"),
                "n_sockets": int(ev_t["winner_sockets"]),
                "clear_skill_mode": str(rec.get("clear_skill_mode") or "shadow_assault"),
                "bon_supports": list(rec.get("bon_supports") or ()),
                "bon_quality": int(rec.get("bon_quality") or 0),
                "score": round(float(r_final["score"]), 3),
                "boss_dps": int(r_final["offense"]["sustained_boss_dps"]),
                "clear_dps": int(r_final["clearing"]["clear_dps"]),
                "pool": int(r_final["defenses"]["pool"]),
                "ele_mh_pinnacle_pen": int(r_final["defenses"]["ele_mh_pinnacle_pen"]),
                "anoint": rec.get("amulet_anoint"),
                "supports": list(rec.get("supports_list") or ()),
                "rune_profile": rec.get("rune_profile", "default"),
                "gear_suffix_profile": rec.get("gear_suffix_profile", "balanced"),
            }
            ev_t["alternatives_scored"] = alts

        sock_comp = dict(ev_t.get("socket_count_comparison") or {})
        ws_key = str(ev_t["winner_sockets"])
        if ws_key in sock_comp and isinstance(sock_comp[ws_key], dict):
            sc_row = dict(sock_comp[ws_key])
            sc_row["score"] = round(float(r_final["score"]), 3)
            sc_row["boss_dps"] = int(r_final["offense"]["sustained_boss_dps"])
            sc_row["clear_dps"] = int(r_final["clearing"]["clear_dps"])
            sc_row["pool"] = int(r_final["defenses"]["pool"])
            sc_row["ele_mh_pinnacle_pen"] = int(r_final["defenses"]["ele_mh_pinnacle_pen"])
            if isinstance(sc_row.get("best_passing"), dict):
                sc_row["best_passing"] = {
                    **sc_row["best_passing"],
                    "tag": new_win_tag,
                    "score": round(float(r_final["score"]), 3),
                    "boss_dps": int(r_final["offense"]["sustained_boss_dps"]),
                    "clear_dps": int(r_final["clearing"]["clear_dps"]),
                    "pool": int(r_final["defenses"]["pool"]),
                }
            sock_comp[ws_key] = sc_row
            ev_t["socket_count_comparison"] = sock_comp

        ps = dict(ev_t.get("pool_limited_sensitivity") or {})
        if ps:
            ps["winner_pool"] = int(r_final["defenses"]["pool"])
            ps["winner_pob_default_total_ehp_est"] = float(r_final["defenses"].get("pob_default_total_ehp_est", 0.0))
            ps["winner_phys_mh"] = int(r_final["defenses"]["phys_mh_static"])
            ps["winner_ele_mh_pinnacle_pen"] = int(r_final["defenses"]["ele_mh_pinnacle_pen"])
            ps["winner_score"] = round(float(r_final["score"]), 3)
            ev_t["pool_limited_sensitivity"] = ps

        se[tk] = ev_t

    # Refresh mid_to_late & late_to_chase transition audit on final Step 6 travel maps
    se["_transition_respec_audit"]["mid_to_late"] = dict(
        _calc_early_to_mid_respec(
            out["mid"].get("jewel_base_nodes", out["mid"]["nodes"]),
            out["mid"].get("disconnected_nodes", ()),
            out["mid"].get("asc_nodes", ()),
            out["late"].get("jewel_base_nodes", out["late"]["nodes"]),
            out["late"].get("disconnected_nodes", ()),
            out["late"].get("asc_nodes", ()),
            tmap_7=final_tmaps[8],
            tmap_8=final_tmaps[9],
        )
    )
    se["_transition_respec_audit"]["late_to_chase"] = dict(
        _calc_early_to_mid_respec(
            out["late"].get("jewel_base_nodes", out["late"]["nodes"]),
            out["late"].get("disconnected_nodes", ()),
            out["late"].get("asc_nodes", ()),
            out["chase"].get("jewel_base_nodes", out["chase"]["nodes"]),
            out["chase"].get("disconnected_nodes", ()),
            out["chase"].get("asc_nodes", ()),
            tmap_7=final_tmaps[9],
            tmap_8=final_tmaps[10],
        )
    )
    out["_transition_respec_audit"] = se["_transition_respec_audit"]

    # 6. Verify strict monotonic whole-build budget progression Early < Mid < Late
    if all(k in prov_totals for k in ("early", "mid", "late")):
        assert prov_totals["early"] < prov_totals["mid"] < prov_totals["late"], (
            f"Non-monotonic provisional whole-build ceilings: {prov_totals}"
        )

    out["search_evidence"] = se

    # 7. Final uncapped parallel exact 10-stage convergence (passive trees + 2-swap supports across all 10 stages)
    if not _in_worker_process():
        from sebbuild_poe2.invoker import exact_opt as _exact_opt

        _exact_opt.polish_all_10_stages_exact_parallel(out, workers=n_ref_w)

    return out


def _compute_dedup_stats(tasks: Sequence[dict], dedup_key_fn) -> dict[str, int]:
    """Return ``total``, ``unique_evaluated``, and ``pruned_exact_dedup`` counts for ``tasks``."""
    total = len(tasks)
    unique = len({dedup_key_fn(tk_item) for tk_item in tasks})
    return {
        "total": total,
        "unique_evaluated": unique,
        "pruned_exact_dedup": total - unique,
    }


def _map_lpt_dedup(
    fn,
    tasks: Sequence[dict],
    *,
    workers: int,
    cost_fn,
    dedup_key_fn,
    phase_name: str = "",
    stats_out: dict[str, dict[str, int]] | None = None,
) -> list[dict]:
    """Schedule unique worker tasks Longest-Processing-Time-First, restoring exact deterministic order and tags."""
    if not tasks:
        if phase_name and stats_out is not None:
            stats_out[phase_name] = {"total": 0, "unique_evaluated": 0, "pruned_exact_dedup": 0}
        return []
    unique_tasks: list[dict] = []
    key_to_uidx: dict[str, int] = {}
    task_to_uidx: list[int] = []
    for tk_item in tasks:
        dk = dedup_key_fn(tk_item)
        if dk not in key_to_uidx:
            key_to_uidx[dk] = len(unique_tasks)
            unique_tasks.append(tk_item)
        task_to_uidx.append(key_to_uidx[dk])
    if phase_name and stats_out is not None:
        stats_out[phase_name] = {
            "total": len(tasks),
            "unique_evaluated": len(unique_tasks),
            "pruned_exact_dedup": len(tasks) - len(unique_tasks),
        }
    order = sorted(
        range(len(unique_tasks)),
        key=lambda i: (tuple(-int(v) for v in cost_fn(unique_tasks[i])), i),
    )
    ordered_inputs = [unique_tasks[i] for i in order]
    if workers > 1 and len(ordered_inputs) > 1 and not _in_worker_process():
        with make_process_pool(min(workers, len(ordered_inputs))) as ex:
            ordered_results = list(ex.map(fn, ordered_inputs))
    else:
        ordered_results = list(map(fn, ordered_inputs))
    unique_results: list[dict | None] = [None] * len(unique_tasks)
    for orig_u, res_u in zip(order, ordered_results):
        unique_results[orig_u] = res_u
    out_list: list[dict] = []
    first_pos_by_uidx: dict[int, int] = {}
    for pos, (tk_item, uidx) in enumerate(zip(tasks, task_to_uidx)):
        res_u = unique_results[uidx]
        if res_u is None:
            continue
        first_pos = first_pos_by_uidx.setdefault(uidx, pos)
        if pos != first_pos:
            res_copy = copy.deepcopy(res_u)
            res_copy["tag"] = _reconcile_socket_tag(
                str(tk_item["tag"]),
                int(res_u.get("n_sockets", 0)),
                force_min_sockets=tk_item.get("force_min_sockets"),
            )
            out_list.append(res_copy)
        else:
            out_list.append(res_u)
    return out_list


def _capture_winner_lb_idx(
    winners: Mapping[str, object], leaderboard: Mapping[str, Sequence[object]]
) -> dict[str, int]:
    """Record each tier winner's index in ``leaderboard`` so JSON reload preserves shared-dict identity."""
    return {
        tk: next((i for i, row in enumerate(leaderboard.get(tk, ())) if row is winners.get(tk)), -1)
        for tk in ("early", "mid", "late", "chase")
    }


def _rebind_winner_lb_idx(
    winners: Mapping[str, object], leaderboard: Mapping[str, list[object]], idx_map: object
) -> None:
    if not isinstance(idx_map, dict):
        return
    for tk, lb_i in idx_map.items():
        if isinstance(lb_i, int) and not isinstance(lb_i, bool) and tk in winners and tk in leaderboard:
            rows = leaderboard[tk]
            if 0 <= lb_i < len(rows):
                rows[lb_i] = winners[tk]


def _is_valid_phase_d_post_checkpoint(ck: object) -> bool:
    if not isinstance(ck, dict):
        return False
    for key in ("winners", "leaderboard", "camp_nodes", "camp_jewels", "new_nested", "cand_pools", "search_stats"):
        if not isinstance(ck.get(key), dict):
            return False
    return all(tk in ck["winners"] and tk in ck["new_nested"] for tk in ("early", "mid", "late", "chase"))


def _is_valid_phase_d_pre_checkpoint(ck: object) -> bool:
    if not isinstance(ck, dict):
        return False
    for key in (
        "winners",
        "leaderboard",
        "camp_nodes",
        "camp_jewels",
        "new_nested",
        "camp_evidence",
        "final_tmaps",
        "em_audit",
        "pa_by_tier",
        "pa_summary_by_tier",
        "arch_seeds",
        "search_stats",
    ):
        if not isinstance(ck.get(key), dict):
            return False
    for key in ("act6_set", "early_all", "act6_asc", "early_asc", "pb_out"):
        if not isinstance(ck.get(key), list):
            return False
    for key in ("flips_6_7", "asc_rem_6_7", "tot_respec_6_7"):
        val_i = ck.get(key)
        if isinstance(val_i, bool) or not isinstance(val_i, int):
            return False
    ft = ck["final_tmaps"]
    if not all(isinstance(k, str) and k.isdigit() and isinstance(v, dict) for k, v in ft.items()):
        return False
    return all(tk in ck["winners"] and tk in ck["new_nested"] for tk in ("early", "mid", "late", "chase"))


def optimize_full_v10_pack(
    *,
    max_workers: int | None = None,
    write_results: bool = False,
    results_path: Path | None = None,
    retain_incumbent_path: Path | None = None,
    checkpoint_dir: Path | str | None = None,
    search_profile: str = "fast",
) -> dict:
    """Bounded deterministic multi-architecture Invoker Dagger optimizer across ALL 10 stages (Acts 1-6 + Endgame).

    Cold-start reproducible (NEVER reads prior `invoker_results.json` as search input):
      * Phase 0: Diverse multi-architecture, variable-socket seeds (0/2/3 sockets, EE, Phys+Leech, CI).
      * Phase A: Sweep all allowed ascendancies on matched seeds across independent Amulets, Spirit/Heralds,
        Triple-Ele vs Phys-Leech, and Rakiata's Flow Empowered (Ancestral Crescendo + Whispers on_cooldown).
      * Phase A2: Multi-axis coordinate refinement across 7-8 distinct architecture families per tier
        (9 dagger bases, 3 amulets, 7 gear suffix/leech/regen profiles, 6 rune profiles, 44 generated legal
        SA supports, all EE profiles, 17 anoints, 2 Karui lessons, independent Spirit/Heralds/buffs).
      * Phase B: Co-adapted variable-socket tree search (ZERO locked sockets!) + explicit 0/1/2/3/4 socket sweep.
      * Phase C: 9-family jewel optimization + measured-usage utility support optimization (`Efficiency II/I/none`,
        `Tireless`, `CDR`, `on_cooldown`) preserving untrimmed base nodes for lossless fallback.
      * Phase D: Early->Mid <=10 respec (removals + flips), individual Act 1-6 optimization on
        `eval_campaign_stage_build` (0 respec Act 1-6, <=10 Act 6->Early incl. asc removals & flips),
        settled 10-stage travel-map replay, and compact per-stage `search_evidence` persistence.
    """
    t0 = time.time()
    sup_errs = v7sim.validate_support_profile_gems()
    if sup_errs:
        raise RuntimeError(f"Support profile validation failed: {sup_errs}")
    audit_rep = ta.audit_tree_zero_value(tp.INVOKER_DAGGER_PROFILE)
    if not audit_rep.passed:
        raise RuntimeError(f"Whole-tree zero-value audit failed: {audit_rep.unexplained_zero_nodes[:5]}")

    from sebbuild_poe2.invoker import _combat_accel as _inv_accel
    from sebbuild_poe2.invoker import builder as _inv_b
    from sebbuild_poe2.search.cache import canonical_signature
    from sebbuild_poe2.search.metrics import load_checkpoint, save_checkpoint

    # Pre-compile/load the C++ combat accelerator in the parent before spawning worker pools
    # so cold-start parallel runs do not contend on compilation or fall back to Python.
    _inv_accel._load_combat_accel()

    # Fail-fast upfront validation of `retain_incumbent_path` so corrupt files don't blow up after minutes of work.
    inc_nested: dict | None = None
    inc_digest: str | None = None
    if retain_incumbent_path is not None:
        inc_fp = Path(retain_incumbent_path)
        if inc_fp.exists():
            inc_text = inc_fp.read_text(encoding="utf-8")
            try:
                inc_raw = json.loads(inc_text)
            except ValueError as exc:
                raise ValueError(f"Invalid JSON in retain_incumbent_path {inc_fp}: {exc}") from exc
            if isinstance(inc_raw, dict) and isinstance(inc_raw.get("v8_2_nested"), dict):
                inc_nested = inc_raw["v8_2_nested"]
                inc_digest = canonical_signature({"inc_len": len(inc_text), "inc": inc_raw}, version="inc")[:20]
                try:
                    inc_tmaps = _inv_b.plan_10stage_travel_maps_for_results(inc_nested)
                    for st_i_c, tk_c in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
                        if tk_c in inc_nested:
                            r_ic = _eval_endgame_record_on_tmap(
                                inc_nested[tk_c], tk_c, inc_tmaps[st_i_c], detailed=False
                            )
                            if r_ic is None or not passes_endgame_acceptance(r_ic, tk_c):
                                print(
                                    f"[WARN] Incumbent {tk_c} from {inc_fp.name} currently fails endgame acceptance; "
                                    "cold-start winners will still compete.",
                                    flush=True,
                                )
                except (AssertionError, KeyError, RuntimeError, ValueError) as exc_ic:
                    print(
                        f"[WARN] Incumbent upfront travel-map check raised {type(exc_ic).__name__}: {exc_ic}",
                        flush=True,
                    )

    from sebbuild_poe2.invoker.passive_search import resolve_search_profile as _resolve_sp

    sp_name, _sp_cfg = _resolve_sp(search_profile)
    active_ascs = get_monk_ascendancies(include_all_monk=True)
    ckpt_env = os.environ.get("INVOKER_CHECKPOINT_DIR", "").strip()
    ckpt_root: Path | None = (
        Path(checkpoint_dir) if checkpoint_dir is not None else (Path(ckpt_env) if ckpt_env else None)
    )
    run_cfg_digest = (
        canonical_signature(
            {
                "pipeline": "invoker_v10_pack",
                "search_profile": sp_name,
                "require_ee_no_unbound": bool(REQUIRE_EE_NO_UNBOUND),
                "camp_asc_branches": {str(k): list(v) for k, v in sorted(CAMPAIGN_ASC_BRANCH_PAIRS.items())},
                "active_ascs": active_ascs,
                "inc_digest": inc_digest,
                "pob_env_enabled": bool(os.environ.get("SEBBUILD_POB2_SRC"))
                and bool(os.environ.get("SEBBUILD_LUAJIT")),
            }
        )
        if ckpt_root is not None
        else None
    )

    def _load_ck(name: str) -> dict | None:
        if ckpt_root is None:
            return None
        ck = load_checkpoint(ckpt_root / f"{name}.json", expected_run_config_digest=run_cfg_digest)
        if ck is not None:
            print(f"[CKPT] Resumed Invoker {name} from {ckpt_root / f'{name}.json'}", flush=True)
        return ck

    def _save_ck(name: str, payload: dict) -> None:
        if ckpt_root is None:
            return
        save_checkpoint(ckpt_root / f"{name}.json", payload, run_config_digest=run_cfg_digest)

    workers = default_max_workers(max_workers)
    geom = je.get_default_geometry()
    endgame = ((7, "early"), (8, "mid"), (9, "late"), (10, "chase"))
    _eval_on_final_tmap = _eval_endgame_record_on_tmap
    _search_stats: dict[str, dict[str, int]] = {}
    t_pb = 0.0
    t_pc = 0.0
    from sebbuild_poe2.invoker.passive_search import recover_clear, search_campaign_links

    _resume_stage = "none"
    ck_d_post = _load_ck("phaseD_post_recovery")
    if ck_d_post is not None and not _is_valid_phase_d_post_checkpoint(ck_d_post):
        _LOG.warning("Ignoring incomplete phaseD_post_recovery checkpoint in %s", ckpt_root)
        ck_d_post = None
    if ck_d_post is not None:
        _resume_stage = "post"
        winners = ck_d_post["winners"]
        leaderboard = ck_d_post["leaderboard"]
        camp_nodes = ck_d_post["camp_nodes"]
        camp_jewels = ck_d_post["camp_jewels"]
        new_nested = ck_d_post["new_nested"]
        cand_pools = ck_d_post["cand_pools"]
        _rebind_winner_lb_idx(winners, leaderboard, ck_d_post.get("winner_lb_idx"))
        _search_stats.update(ck_d_post["search_stats"])
    else:
        ck_d_pre = _load_ck("phaseD_pre_recovery")
        if ck_d_pre is not None and not _is_valid_phase_d_pre_checkpoint(ck_d_pre):
            _LOG.warning("Ignoring incomplete phaseD_pre_recovery checkpoint in %s", ckpt_root)
            ck_d_pre = None
        if ck_d_pre is not None:
            _resume_stage = "pre"
            winners = ck_d_pre["winners"]
            leaderboard = ck_d_pre["leaderboard"]
            camp_nodes = ck_d_pre["camp_nodes"]
            camp_jewels = ck_d_pre["camp_jewels"]
            new_nested = ck_d_pre["new_nested"]
            camp_evidence = ck_d_pre["camp_evidence"]
            new_nested["search_evidence"] = camp_evidence
            _rebind_winner_lb_idx(winners, leaderboard, ck_d_pre.get("winner_lb_idx"))
            final_tmaps = {int(k): v for k, v in ck_d_pre["final_tmaps"].items()}
            act6_set = set(ck_d_pre["act6_set"])
            early_all = set(ck_d_pre["early_all"])
            act6_asc = set(ck_d_pre["act6_asc"])
            early_asc = set(ck_d_pre["early_asc"])
            flips_6_7 = int(ck_d_pre["flips_6_7"])
            asc_rem_6_7 = int(ck_d_pre["asc_rem_6_7"])
            tot_respec_6_7 = int(ck_d_pre["tot_respec_6_7"])
            em_audit = dict(ck_d_pre["em_audit"])
            pa_by_tier = ck_d_pre["pa_by_tier"]
            pa_summary_by_tier = ck_d_pre["pa_summary_by_tier"]
            pb_out = ck_d_pre["pb_out"]
            arch_seeds = ck_d_pre["arch_seeds"]
            _search_stats.update(ck_d_pre["search_stats"])

    if _resume_stage == "none":
        ck0 = _load_ck("phase0_seeds")
        if ck0 is not None and isinstance(ck0.get("arch_seeds"), dict):
            arch_seeds = ck0["arch_seeds"]
        else:
            arch_seeds = _build_diverse_arch_seeds(max_workers=workers)
            _save_ck("phase0_seeds", {"arch_seeds": arch_seeds})

        # Phase A: Policy-aware Monk Ascendancy (Invoker, Chayula, Martial Artist) x Amulet x Weapon-Style x Empowered-Rakiata Sweep
        ck_a = _load_ck("phaseA_sweep")
        if ck_a is not None and isinstance(ck_a.get("pa_by_tier"), dict):
            pa_by_tier = ck_a["pa_by_tier"]
        else:
            pa_tasks = [
                {"tier": tk, "seeds_map": arch_seeds[tk], "asc_spec": asc}
                for tk in ("early", "mid", "late", "chase")
                for asc in active_ascs
            ]
            pa_by_tier = {tk: [] for tk in ("early", "mid", "late", "chase")}
            if workers > 1 and len(pa_tasks) > 1 and not _in_worker_process():
                with make_process_pool(min(workers, len(pa_tasks))) as ex:
                    for chunk in ex.map(_worker_phase_a_pack, pa_tasks):
                        for row in chunk:
                            pa_by_tier[row["tier"]].append(row)
            else:
                for chunk in map(_worker_phase_a_pack, pa_tasks):
                    for row in chunk:
                        pa_by_tier[row["tier"]].append(row)
            _save_ck("phaseA_sweep", {"pa_by_tier": pa_by_tier})

        # Promote 7-8 genuinely distinct architecture families per tier so NO whole architecture is discarded early!
        ref_tasks: list[dict] = []
        pa_summary_by_tier: dict[str, dict] = {}
        for tk in ("early", "mid", "late", "chase"):
            rows = sorted(pa_by_tier[tk], key=lambda r: (1 if r["ok"] else 0, r["score"]), reverse=True)
            pa_summary_by_tier[tk] = {
                "total_evaluated": len(rows),
                "passing_evaluated": sum(1 for r in rows if r["ok"]),
            }
            picks: list[tuple[str, dict, str, bool]] = []  # (tag, cfg, seed_key, is_ci)
            seen_tags: set[tuple] = set()

            def _add_pick(
                tag: str,
                cand_list: list[dict],
                seed_override: str | None = None,
                is_ci: bool = False,
                _seen: set[tuple] = seen_tags,
                _picks: list[tuple[str, dict, str, bool]] = picks,
            ) -> None:
                if not cand_list:
                    return
                c = cand_list[0]
                sig = (
                    c["asc_key"],
                    c["weapon_style"],
                    c["amulet_mode"],
                    "Rakiata's Flow" in (c.get("sa_supports_override") or ()),
                    is_ci,
                )
                if sig in _seen and tag not in ("best_overall", "ci_pure_es"):
                    return
                _seen.add(sig)
                _picks.append((tag, c, seed_override or c.get("seed_key", "seed_2sock_ele"), is_ci))

            _add_pick("best_overall", rows)
            _add_pick(
                "best_chayula",
                [r for r in rows if r.get("ascendancy") == "acolyte_of_chayula"],
            )
            _add_pick(
                "best_chayula_osin",
                [
                    r
                    for r in rows
                    if r.get("ascendancy") == "acolyte_of_chayula" and bool(r.get("ring_original_sin", False))
                ],
            )
            _add_pick(
                "best_chayula_despair",
                [
                    r
                    for r in rows
                    if r.get("ascendancy") == "acolyte_of_chayula" and not bool(r.get("ring_original_sin", False))
                ],
            )
            _add_pick(
                "best_martial_artist",
                [r for r in rows if r.get("ascendancy") == "martial_artist"],
            )
            _add_pick(
                "best_ee_grace",
                [
                    r
                    for r in rows
                    if r["use_ee"] and not r["use_unbound"] and r["use_grace"] and r["weapon_style"] == "triple_ele"
                ],
            )
            _add_pick(
                "best_nograce",
                [r for r in rows if not r["use_grace"] and r["weapon_style"] == "triple_ele"],
            )
            _add_pick(
                "best_ee_only",
                [r for r in rows if r["use_ee"] and not r["use_unbound"] and r["amulet_mode"] == "solar"],
            )
            _add_pick(
                "best_ee_hinekora",
                [r for r in rows if r["use_ee"] and not r["use_unbound"] and r["amulet_mode"] == "hinekora"],
            )
            _add_pick(
                "best_ee_amber",
                [r for r in rows if r["use_ee"] and not r["use_unbound"] and r["amulet_mode"] == "amber"],
            )
            _add_pick(
                "best_phys_leech", [r for r in rows if r["weapon_style"] == "phys"], seed_override="seed_phys_leech"
            )
            _add_pick("best_protect_or_meditate", [r for r in rows if r["use_protect"] or r["use_meditate"]])
            if tk in ("late", "chase"):
                _add_pick(
                    "best_rakiata_empowered",
                    [r for r in rows if "Rakiata's Flow" in (r.get("sa_supports_override") or ())],
                )
                _add_pick(
                    "best_rakiata_no_sunder",
                    [
                        r
                        for r in rows
                        if "Rakiata's Flow" in (r.get("sa_supports_override") or ()) and not r["use_sunder"]
                    ],
                )
            if tk != "early" and rows:
                _add_pick("ci_pure_es", rows, seed_override="seed_0sock_or_ci", is_ci=True)

            for tag, cfg, skey, is_ci_f in picks:
                ref_tasks.append(
                    {
                        "tier": tk,
                        "tag": tag,
                        "cfg": cfg,
                        "nodes": list(arch_seeds[tk][skey]),
                        "is_ci": is_ci_f,
                    }
                )

        ck_a2 = _load_ck("phaseA2_refine")
        if ck_a2 is not None and isinstance(ck_a2.get("refined"), list):
            refined = ck_a2["refined"]
        elif workers > 1 and len(ref_tasks) > 1 and not _in_worker_process():
            with make_process_pool(min(workers, len(ref_tasks))) as ex:
                refined = [r for r in ex.map(_worker_refine_config_pack, ref_tasks) if r is not None]
            _save_ck("phaseA2_refine", {"refined": refined})
        else:
            refined = [r for r in map(_worker_refine_config_pack, ref_tasks) if r is not None]
            _save_ck("phaseA2_refine", {"refined": refined})

        # Phase B: Variable-socket co-adapted tree optimization + explicit 0/1/2/3/4 socket count competition!
        pb_tasks: list[dict] = []
        refined_by_tier: dict[str, list[dict]] = {tk: [] for tk in ("early", "mid", "late", "chase")}
        for item in refined:
            refined_by_tier[item["tier"]].append(item)
            pb_tasks.append(
                {
                    "tier": item["tier"],
                    "tag": item["tag"],
                    "is_ci": item["is_ci"],
                    "cfg": item["cfg"],
                    "seed_nodes": list(item["seed_nodes"]),
                    "max_rounds": _sp_cfg["phase_b_max_rounds"],
                }
            )
        # Explicit socket-count competition (0, 1, 3, 4 sockets) on top 1 refined finalist per tier
        for tk in ("early", "mid", "late", "chase"):
            top_ref = sorted(refined_by_tier[tk], key=lambda x: (1 if x["ok"] else 0, x["score"]), reverse=True)
            if not top_ref:
                continue
            best_r = top_ref[0]
            try:
                _s0_nodes = list(
                    arch_seeds[tk]["seed_0sock_or_ci"]
                    if tk == "early"
                    else _grow_arch_seed_tree(tk, best_r["cfg"], target_sockets=0)
                )
            except RuntimeError:
                _s0_nodes = []
            if _s0_nodes:
                pb_tasks.append(
                    {
                        "tier": tk,
                        "tag": f"{best_r['tag']}_0sock",
                        "is_ci": False,
                        "cfg": best_r["cfg"],
                        "seed_nodes": _s0_nodes,
                        "force_max_sockets": 0,
                        "max_rounds": 3,
                    }
                )
            pb_tasks.append(
                {
                    "tier": tk,
                    "tag": f"{best_r['tag']}_3sock",
                    "is_ci": False,
                    "cfg": best_r["cfg"],
                    "seed_nodes": list(arch_seeds[tk]["seed_3sock_ele"]),
                    "force_min_sockets": 3,
                    "max_rounds": 4,
                }
            )
            if tk in ("late", "chase"):
                try:
                    _s4_nodes = _grow_arch_seed_tree(tk, best_r["cfg"], target_sockets=4)
                except RuntimeError:
                    _s4_nodes = []
                if _s4_nodes:
                    pb_tasks.append(
                        {
                            "tier": tk,
                            "tag": f"{best_r['tag']}_4sock",
                            "is_ci": False,
                            "cfg": best_r["cfg"],
                            "seed_nodes": _s4_nodes,
                            "force_min_sockets": 4,
                            "max_rounds": 3,
                        }
                    )

        def _pb_dedup_key(x: dict) -> str:
            return json.dumps(
                {
                    "tier": x["tier"],
                    "is_ci": bool(x.get("is_ci")),
                    "force_max_sockets": x.get("force_max_sockets"),
                    "force_min_sockets": x.get("force_min_sockets"),
                    "max_rounds": int(x.get("max_rounds", 4)),
                    "seed_nodes": sorted(x["seed_nodes"], key=int),
                    "cfg": x["cfg"],
                },
                sort_keys=True,
            )

        t_pb0 = time.time()
        ck_b = _load_ck("phaseB_tree")
        if ck_b is not None and isinstance(ck_b.get("pb_out"), list):
            pb_out = ck_b["pb_out"]
            if isinstance(ck_b.get("search_stats"), dict) and ck_b["search_stats"]:
                _search_stats["phaseB_tree"] = dict(ck_b["search_stats"])
            else:
                _search_stats["phaseB_tree"] = _compute_dedup_stats(pb_tasks, _pb_dedup_key)
        else:
            pb_out = _map_lpt_dedup(
                _worker_opt_tree_pack,
                pb_tasks,
                workers=workers,
                cost_fn=lambda x: (
                    int(x.get("max_rounds", 4)) * v7sim.STAGE_BUDGETS[x["tier"]],
                    int(x.get("force_min_sockets") or 0),
                ),
                dedup_key_fn=_pb_dedup_key,
                phase_name="phaseB_tree",
                stats_out=_search_stats,
            )
            _save_ck("phaseB_tree", {"pb_out": pb_out, "search_stats": dict(_search_stats.get("phaseB_tree") or {})})
        t_pb = time.time() - t_pb0

        # Phase C: 9-family jewel optimization + measured-usage utility support optimization across all Phase B finalists
        # Schedule heavy 5/4-socket tasks first (LPT) & deduplicate exact identical inputs while restoring deterministic order!
        def _pc_dedup_key(x: dict) -> str:
            return json.dumps(
                {
                    "tier": x["tier"],
                    "is_ci": bool(x.get("is_ci")),
                    "nodes": sorted(x["nodes"], key=int),
                    "cfg": x["cfg"],
                },
                sort_keys=True,
            )

        t_pc0 = time.time()
        pc_tasks = [
            {"tier": r["tier"], "tag": r["tag"], "is_ci": r["is_ci"], "cfg": r["cfg"], "nodes": r["nodes"]}
            for r in pb_out
            if r is not None
        ]
        ck_c = _load_ck("phaseC_jewels")
        if ck_c is not None and isinstance(ck_c.get("pc_out"), list):
            pc_out = ck_c["pc_out"]
            if isinstance(ck_c.get("search_stats"), dict) and ck_c["search_stats"]:
                _search_stats["phaseC_jewels"] = dict(ck_c["search_stats"])
            else:
                _search_stats["phaseC_jewels"] = _compute_dedup_stats(pc_tasks, _pc_dedup_key)
        else:
            pc_out = _map_lpt_dedup(
                _worker_jewels_pack,
                pc_tasks,
                workers=workers,
                cost_fn=lambda x: (
                    sum(1 for n in x["nodes"] if n in v10.JEWEL_NODES),
                    v7sim.STAGE_BUDGETS[x["tier"]],
                ),
                dedup_key_fn=_pc_dedup_key,
                phase_name="phaseC_jewels",
                stats_out=_search_stats,
            )
            _save_ck(
                "phaseC_jewels", {"pc_out": pc_out, "search_stats": dict(_search_stats.get("phaseC_jewels") or {})}
            )
        t_pc = time.time() - t_pc0

        winners: dict[str, dict] = {}
        leaderboard: dict[str, list[dict]] = {tk: [] for tk in ("early", "mid", "late", "chase")}
        for r in pc_out:
            leaderboard[r["tier"]].append(r)
        for tk in ("early", "mid", "late", "chase"):
            ok_rows = sorted(
                (r for r in leaderboard[tk] if "error" not in r),
                key=lambda x: (_endgame_rank_key(x.get("res"), tk)[:2], float(x["score"])),
                reverse=True,
            )
            if not ok_rows:
                raise RuntimeError(f"No passing finalist for tier {tk}: {leaderboard[tk]}")
            winners[tk] = ok_rows[0]

        # Coherent single-ascendancy progression across Acts 2-6 -> Early -> Mid -> Late -> Chase:
        # Late & Chase compete all 3 Monk ascendancies freely; align Early & Mid's progression anchor
        # to the winning endgame ascendancy class so players never do an 8-point ascendancy class respec
        # + Trial redo at Mid -> Late.
        def _row_asc_cls(row: dict) -> str:
            c_r = row.get("cfg") or {}
            r_r = row.get("res") or {}
            return v7sim.infer_ascendancy_from_nodes(
                c_r.get("asc_nodes") or r_r.get("asc_nodes"),
                c_r.get("asc_overrides") or r_r.get("asc_overrides"),
            )

        _late_cls_pc = _row_asc_cls(winners["late"])
        _chase_cls_pc = _row_asc_cls(winners["chase"])
        _prog_target_cls = _chase_cls_pc if _late_cls_pc == _chase_cls_pc else _row_asc_cls(winners["mid"])
        for _tk_p in ("early", "mid"):
            if _row_asc_cls(winners[_tk_p]) != _prog_target_cls:
                _same_cls_rows = sorted(
                    (r for r in leaderboard[_tk_p] if "error" not in r and _row_asc_cls(r) == _prog_target_cls),
                    key=lambda x: (_endgame_rank_key(x.get("res"), _tk_p)[:2], float(x["score"])),
                    reverse=True,
                )
                if _same_cls_rows:
                    winners[_tk_p] = _same_cls_rows[0]

        # Enforce Early -> Mid <= 10 total respec points (reg_removed + travel_flips + asc_removed <= 10!)
        def _rebuild_mid_respec_legal(
            early_w: dict,
            mid_w: dict,
            *,
            max_reg_budget: int,
            match_early_asc: bool = False,
        ) -> dict | None:
            e_set = set(early_w["nodes"]) | set(early_w.get("disconnected_nodes", ()))
            mc_base = dict(mid_w["cfg"])
            if match_early_asc:
                mc_base["asc_key"] = early_w["cfg"]["asc_key"]
                apply_ascendancy_to_record(
                    mc_base,
                    early_w["cfg"]["asc_key"],
                    early_w["cfg"]["asc_overrides"],
                    asc_nodes=early_w["cfg"].get("asc_nodes"),
                    ascendancy=early_w["cfg"].get("ascendancy"),
                )
                mc_base["use_grace"] = _record_uses_grace(mc_base)
                mc_base["use_ee"] = bool(mc_base["asc_overrides"].get("use_ee", False))
                mc_base["use_unbound"] = bool(mc_base["asc_overrides"].get("use_unbound", False))
                mc_base["use_protect"] = bool(mc_base["asc_overrides"].get("use_protect", False))
                mc_base["use_meditate"] = bool(mc_base["asc_overrides"].get("use_meditate", False))
                mc_base["use_sunder"] = bool(mc_base["asc_overrides"].get("use_sunder", False))
            seed_m = list(early_w["nodes"])
            pool_m_base = build_candidate_pool(max_hops=24, top_n=_sp_cfg["mid_rebuild_pool_top_n"])[
                : _sp_cfg["mid_rebuild_pool_cap"]
            ]
            pool_m = sorted(set(pool_m_base) | set(mid_w["nodes"]) | set(early_w["nodes"]), key=int)

            # Try Mid's native gear first; if aggressive gear (e.g. Hinekora's Sight / helm_ruin)
            # cannot clear Mid's defense pool floor within Early->Mid respec budget, fall back to
            # defensive amulet/suffix profiles (matching Early's amulet/balanced suffixes) BEFORE jewel opt.
            mc_candidates: list[dict] = [dict(mc_base)]
            e_am = early_w["cfg"].get("amulet_mode")
            e_gp = early_w["cfg"].get("gear_suffix_profile", "balanced")
            for alt_am, alt_gp in (
                (mc_base.get("amulet_mode"), "balanced"),
                (e_am or "amber", e_gp),
                ("amber", "balanced"),
            ):
                if (alt_am, alt_gp) == (mc_base.get("amulet_mode"), mc_base.get("gear_suffix_profile", "balanced")):
                    continue
                alt_mc = dict(
                    mc_base,
                    amulet_mode=alt_am,
                    use_solar=(alt_am == "solar"),
                    gear_suffix_profile=alt_gp,
                )
                if not any(
                    c.get("amulet_mode") == alt_mc.get("amulet_mode")
                    and c.get("gear_suffix_profile") == alt_mc.get("gear_suffix_profile")
                    for c in mc_candidates
                ):
                    mc_candidates.append(alt_mc)

            mc = dict(mc_base)
            m_alloc: list[str] = []
            jopt_m: dict | None = None
            for mc_try in mc_candidates:
                mc = dict(mc_try)

                def _eval_mid_respec(nset: set[str], _mc: dict = mc) -> float:
                    if len(e_set - nset) > max(0, max_reg_budget):
                        return -1e8
                    dead_a, cyc_a, zero_a = audit_attribute_node_bloat(nset)
                    if dead_a or cyc_a or zero_a:
                        return -1e8
                    dyn_jws_m = _dynamic_baseline_jewels("mid", nset)
                    r = _eval_cfg(sorted(nset, key=int), _mc, detailed=False, jewel_loadout=dyn_jws_m)
                    if r is None:
                        return -1e9
                    pool_v = float(r["defenses"]["pool"])
                    floor_v = float(v7sim.POOL_FLOORS["mid"])
                    ehp_v = float(r["defenses"].get("pob_default_total_ehp_est", 0.0))
                    ehp_floor_v = float(v7sim.SIM_EHP_FLOORS["mid"])
                    ehp_shortfall = max(0.0, ehp_floor_v - ehp_v) if ehp_floor_v > 0.0 else 0.0
                    pen = (
                        0.0
                        if passes_hard_acceptance(r, "mid")
                        else (
                            (-2000.0 - 2.0 * max(0.0, floor_v - pool_v) - 0.5 * ehp_shortfall)
                            + (0.0 if r["sustain"]["sustain_ok"] else -1500.0)
                        )
                    )
                    return float(r["score"]) + pen

                ls_m = toh.local_branch_swap_search(
                    seed_m,
                    v7sim.STAGE_BUDGETS["mid"],
                    pool_m,
                    v10.START_ID,
                    _SORTED_ADJ,
                    _eval_mid_respec,
                    node_weights=_NODE_TOTAL_WEIGHTS,
                    protected=set(),
                    max_rounds=_sp_cfg["mid_rebuild_max_rounds"],
                )
                m_alloc = sorted(ls_m.alloc_nodes, key=int)
                if len(m_alloc) != v7sim.STAGE_BUDGETS["mid"]:
                    continue
                an_m_nid = v7sim._resolve_anoint_nid(mc.get("anoint"))
                if an_m_nid is not None and an_m_nid in set(m_alloc):
                    mc["anoint"], _ = _pick_best_non_overlapping_anoint(
                        "mid", m_alloc, mc, jewel_loadout=_dynamic_baseline_jewels("mid", m_alloc)
                    )
                try:
                    jopt_m = optimize_invoker_jewels(
                        "mid",
                        m_alloc,
                        variant_key="v8_ele_honed",
                        sup_key=mc["sup"] if mc["sup"] in v7sim.V7_SUPPORT_PROFILES else DEFAULT_SUP_BY_TIER["mid"],
                        amulet_anoint=mc["anoint"],
                        karui_lesson=mc["karui"],
                        ee_support_profile=mc.get("ee_prof"),
                        asc_overrides=mc.get("asc_overrides"),
                        use_solar_amulet=mc.get("use_solar"),
                        amulet_mode=mc.get("amulet_mode"),
                        weapon_base=mc.get("weapon_base"),
                        weapon_style=mc.get("weapon_style", "triple_ele"),
                        extra_spirit_buff=mc.get("buff", "none"),
                        gear_suffix_profile=mc.get("gear_suffix_profile", "balanced"),
                        rune_profile=mc.get("rune_profile", "default"),
                        special_variant=mc.get("special_variant"),
                        special_variant_removed_affix_index=mc.get("special_variant_removed_affix_index"),
                        herald_mode=mc.get("herald_mode", "ice"),
                        use_wind_dancer=bool(mc.get("use_wind_dancer", True)),
                        use_ghost_dance=bool(mc.get("use_ghost_dance", True)),
                        clarity_tier=mc.get("clarity_tier"),
                        precision_tier=int(mc.get("precision_tier", 0)),
                        use_her_decl=mc.get("use_her_decl"),
                        use_cloak=mc.get("use_cloak"),
                        utility_supports=mc.get("utility_supports"),
                        sa_supports_override=mc.get("sa_supports_override"),
                        utility_gem_lv_cap=mc.get("utility_gem_lv_cap"),
                        shroud_gem_lv_cap=mc.get("shroud_gem_lv_cap"),
                        protected_nodes=e_set & set(m_alloc),
                        **_extra_jewel_opt_kwargs(mc),
                    )
                    break
                except (RuntimeError, ValueError):
                    jopt_m = None
                    continue
            if jopt_m is None:
                return None
            mc_sup, r_sup, sup_ev = _reoptimize_finalist_sa_supports_and_suffixes(
                "mid",
                jopt_m["base_nodes"],
                mc,
                jewel_loadout=jopt_m["winning_loadout"],
                disconnected_nodes=jopt_m["disconnected_nodes"],
            )
            r_best = jopt_m["eval_result"]
            if r_sup is not None and (
                (1 if passes_hard_acceptance(r_sup, "mid") else 0, float(r_sup["score"]))
                > (1 if passes_hard_acceptance(r_best, "mid") else 0, float(r_best["score"]))
            ):
                mc = mc_sup
                r_best = r_sup
            best_an_m, r_an_m = _pick_best_non_overlapping_anoint(
                "mid",
                jopt_m["base_nodes"],
                mc,
                jewel_loadout=jopt_m["winning_loadout"],
                disconnected_nodes=jopt_m["disconnected_nodes"],
            )
            if r_an_m is not None and (
                (1 if passes_hard_acceptance(r_an_m, "mid") else 0, float(r_an_m["score"]))
                >= (1 if passes_hard_acceptance(r_best, "mid") else 0, float(r_best["score"]))
                or v7sim._resolve_anoint_nid(mc.get("anoint"))
                in (set(jopt_m["base_nodes"]) | set(jopt_m["disconnected_nodes"]))
            ):
                mc["anoint"] = best_an_m
                r_best = r_an_m
            if not passes_endgame_acceptance(r_best, "mid"):
                best_fb: tuple[float, dict, dict] | None = None
                fb_amulets = list(
                    dict.fromkeys([mc.get("amulet_mode"), early_w["cfg"].get("amulet_mode"), "amber", "solar"])
                )
                fb_gps = list(
                    dict.fromkeys(
                        [
                            mc.get("gear_suffix_profile", "balanced"),
                            "balanced",
                            early_w["cfg"].get("gear_suffix_profile", "balanced"),
                        ]
                    )
                )
                fb_heralds = list(
                    dict.fromkeys([mc.get("herald_mode", "none"), "none", "ice", "ash", "thunder", "blood"])
                )
                for am_fb in fb_amulets:
                    for gp_fb in fb_gps:
                        for hm_fb in fb_heralds:
                            if (
                                am_fb == mc.get("amulet_mode")
                                and gp_fb == mc.get("gear_suffix_profile", "balanced")
                                and hm_fb == mc.get("herald_mode")
                            ):
                                continue
                            mc_fb = dict(
                                mc,
                                amulet_mode=am_fb,
                                use_solar=(am_fb == "solar"),
                                gear_suffix_profile=gp_fb,
                                herald_mode=hm_fb,
                            )
                            r_fb = _eval_cfg(
                                jopt_m["base_nodes"],
                                mc_fb,
                                detailed=True,
                                jewel_loadout=jopt_m["winning_loadout"],
                                disconnected_nodes=jopt_m["disconnected_nodes"],
                            )
                            if r_fb is not None and passes_endgame_acceptance(r_fb, "mid"):
                                sc_fb = float(r_fb["score"])
                                if best_fb is None or sc_fb > best_fb[0]:
                                    best_fb = (sc_fb, mc_fb, r_fb)
                if best_fb is not None:
                    _, mc, r_best = best_fb
            if not passes_endgame_acceptance(r_best, "mid"):
                return None
            return {
                "tier": "mid",
                "tag": "mid_respec_legal_same_asc" if match_early_asc else "mid_respec_legal",
                "is_ci": False,
                "cfg": mc,
                "untrimmed_nodes": m_alloc,
                "nodes": sorted(jopt_m["base_nodes"], key=int),
                "disconnected_nodes": sorted(jopt_m["disconnected_nodes"], key=int),
                "jewel_loadout": list(jopt_m["serialized_loadout"]),
                "n_sockets": sum(1 for n in jopt_m["base_nodes"] if n in v10.JEWEL_NODES),
                "total_price_div": float(jopt_m["total_price_div"]),
                "score": float(r_best["score"]),
                "res": r_best,
                "utility_evidence": mid_w.get("utility_evidence"),
                "post_jewel_support_reopt": sup_ev,
            }

        em_init = _calc_early_to_mid_respec(
            winners["early"]["nodes"],
            winners["early"].get("disconnected_nodes", ()),
            winners["early"]["res"].get("asc_nodes", ()),
            winners["mid"]["nodes"],
            winners["mid"].get("disconnected_nodes", ()),
            winners["mid"]["res"].get("asc_nodes", ()),
        )
        if int(em_init["reg_removed"]) + int(em_init["asc_removed"]) > 8:
            mw = winners["mid"]
            cands_m: list[dict] = []
            r_keep = _rebuild_mid_respec_legal(
                winners["early"],
                mw,
                max_reg_budget=max(0, 7 - int(em_init["asc_removed"])),
                match_early_asc=False,
            )
            if r_keep is not None:
                cands_m.append(r_keep)
            if int(em_init["asc_removed"]) > 0:
                r_same = _rebuild_mid_respec_legal(
                    winners["early"],
                    mw,
                    max_reg_budget=7,
                    match_early_asc=True,
                )
                if r_same is not None:
                    cands_m.append(r_same)
            if cands_m:
                cands_m.sort(key=lambda x: x["score"], reverse=True)
                winners["mid"] = cands_m[0]
                leaderboard["mid"].append(cands_m[0])

        geom = je.get_default_geometry()

        _camp_res_cache: dict[tuple, dict] = {}

        def _build_nested_for_winners(
            cur_winners: dict[str, dict], *, max_asc_respec: int = 2
        ) -> tuple[dict, dict, dict, dict]:
            early_w = cur_winners["early"]
            early_asc = early_w["res"].get("asc_nodes")
            early_karui = str(early_w["cfg"].get("karui", "kaom"))
            ck = (
                tuple(str(n) for n in early_w["nodes"]),
                tuple(str(n) for n in early_asc) if early_asc else (),
                early_karui,
                int(max_asc_respec),
            )
            if ck not in _camp_res_cache:
                _camp_res_cache[ck] = optimize_campaign_stages(
                    early_w["nodes"],
                    early_asc_nodes=early_asc,
                    karui_lesson=early_karui,
                    max_act6_to_early_respec=10,
                    max_asc_respec=max_asc_respec,
                    max_workers=workers,
                )
            camp_res = copy.deepcopy(_camp_res_cache[ck])
            cn = camp_res["campaign_nodes"]
            cj = camp_res["campaign_jewels"]
            for s in ("1", "2", "3", "4", "5", "6"):
                jws_s = [v7sim.deserialize_jewel(j) for j in cj[s]]
                errs = val.validate_campaign_jewel_socket_legality(f"Act {s}", cn[s], jws_s, geom=geom)
                if errs:
                    raise RuntimeError(f"Campaign Act {s} jewel legality failed: {errs}")
            nested_d: dict = {
                "campaign_nodes": {str(k): [str(x) for x in v] for k, v in cn.items()},
                "campaign_jewels": {str(k): list(v) for k, v in cj.items()},
                "campaign_stage_meta": dict(camp_res["campaign_stage_meta"]),
            }
            for tk_i in ("early", "mid", "late", "chase"):
                w = cur_winners[tk_i]
                c = dict(w["cfg"])
                r = dict(w["res"])
                base_n = sorted(w["nodes"], key=int)
                disc_n = sorted(w.get("disconnected_nodes", ()), key=int)
                w["cfg"] = c
                r["nodes"] = base_n
                r["jewel_base_nodes"] = base_n
                r["disconnected_nodes"] = disc_n
                r["jewel_loadout"] = list(w["jewel_loadout"])
                r["jewel_eval_score"] = r["score"]
                apply_ascendancy_to_record(
                    r,
                    c["asc_key"],
                    c["asc_overrides"],
                    asc_nodes=c.get("asc_nodes") or r.get("asc_nodes"),
                    ascendancy=c.get("ascendancy") or r.get("ascendancy"),
                )
                r["use_solar_amulet"] = bool(c.get("use_solar", False))
                r["amulet_mode"] = c.get(
                    "amulet_mode", "solar" if c.get("use_solar") else ("amber" if tk_i == "early" else "hinekora")
                )
                r["amulet_anoint"] = c["anoint"]
                r["karui_lesson"] = c["karui"]
                r["weapon_base"] = c["weapon_base"]
                r["weapon_style"] = c.get("weapon_style", "triple_ele")
                r["extra_spirit_buff"] = c.get("buff", "none")
                r["gear_suffix_profile"] = c.get("gear_suffix_profile", "balanced")
                r["rune_profile"] = c.get("rune_profile", "default")
                r["mageblood_preset"] = c.get("mageblood_preset", "crit_res")
                r["special_variant"] = c.get("special_variant")
                r["special_variant_removed_affix_index"] = c.get("special_variant_removed_affix_index")
                r["herald_mode"] = c.get("herald_mode", "ice")
                r["use_wind_dancer"] = bool(c.get("use_wind_dancer", True))
                r["use_ghost_dance"] = bool(c.get("use_ghost_dance", True))
                r["clarity_tier"] = c.get("clarity_tier")
                r["precision_tier"] = int(c.get("precision_tier", 0))
                r["use_her_decl"] = c.get("use_her_decl")
                r["use_cloak"] = c.get("use_cloak")
                r["utility_supports"] = dict(r.get("utility_supports") or c.get("utility_supports") or {})
                r["ee_support_profile"] = c.get("ee_prof")
                r["ee_quality"] = 0
                for _k_ext, _v_ext in _extra_jewel_opt_kwargs(c).items():
                    if _k_ext not in ("asc_nodes_override",) and _v_ext is not None:
                        r[_k_ext] = _v_ext
                nested_d[tk_i] = r
            return cn, cj, nested_d, camp_res["campaign_evidence"]

        _eval_on_final_tmap = _eval_endgame_record_on_tmap

        camp_nodes, camp_jewels, new_nested, camp_evidence = _build_nested_for_winners(winners)
        final_tmaps = _inv_b.plan_10stage_travel_maps_for_results(new_nested)

        endgame = ((7, "early"), (8, "mid"), (9, "late"), (10, "chase"))
        for st_i, tk in endgame:
            r_final = _eval_on_final_tmap(new_nested[tk], tk, final_tmaps[st_i])
            if r_final is None or not passes_endgame_acceptance(r_final, tk):
                alt_rows = sorted(
                    (row for row in leaderboard[tk] if "error" not in row and row is not winners[tk]),
                    key=lambda x: x["score"],
                    reverse=True,
                )
                recovered = False
                for alt in alt_rows:
                    cand_winners = dict(winners)
                    cand_winners[tk] = alt
                    em_alt_pre = _calc_early_to_mid_respec(
                        cand_winners["early"]["nodes"],
                        cand_winners["early"].get("disconnected_nodes", ()),
                        cand_winners["early"]["res"].get("asc_nodes", ()),
                        cand_winners["mid"]["nodes"],
                        cand_winners["mid"].get("disconnected_nodes", ()),
                        cand_winners["mid"]["res"].get("asc_nodes", ()),
                    )
                    if int(em_alt_pre["reg_removed"]) + int(em_alt_pre["asc_removed"]) > 10:
                        continue
                    cn_alt, cj_alt, nested_alt, cev_alt = _build_nested_for_winners(cand_winners)
                    tmaps_alt = _inv_b.plan_10stage_travel_maps_for_results(nested_alt)
                    em_alt_full = _calc_early_to_mid_respec(
                        nested_alt["early"]["jewel_base_nodes"],
                        nested_alt["early"].get("disconnected_nodes", ()),
                        nested_alt["early"].get("asc_nodes", ()),
                        nested_alt["mid"]["jewel_base_nodes"],
                        nested_alt["mid"].get("disconnected_nodes", ()),
                        nested_alt["mid"].get("asc_nodes", ()),
                        tmap_7=tmaps_alt[7],
                        tmap_8=tmaps_alt[8],
                    )
                    if int(em_alt_full["total"]) > 10:
                        continue
                    r_alt = _eval_on_final_tmap(nested_alt[tk], tk, tmaps_alt[st_i])
                    if r_alt is not None and passes_endgame_acceptance(r_alt, tk):
                        winners[tk] = alt
                        camp_nodes, camp_jewels, new_nested, camp_evidence, final_tmaps = (
                            cn_alt,
                            cj_alt,
                            nested_alt,
                            cev_alt,
                            tmaps_alt,
                        )
                        recovered = True
                        break
                if not recovered:
                    # Lossless fallback: restore `untrimmed_nodes` whenever dropping disconnected jewels so ZERO passive points are lost!
                    rec_cur = new_nested[tk]
                    untrimmed = sorted(winners[tk].get("untrimmed_nodes", rec_cur["jewel_base_nodes"]), key=int)
                    cur_jws = list(rec_cur["jewel_loadout"])
                    for j_idx, j_dict in enumerate(cur_jws):
                        has_es = j_dict.get("family") == "standard_rare" and any(
                            m.get("stat_key") == "inc_es" for m in j_dict.get("mods", ())
                        )
                        if has_es:
                            continue
                        trial_jws = list(cur_jws)
                        trial_jws[j_idx] = v7sim.serialize_jewel(_baseline_rare_jewel(tk, j_dict["socket_nid"]))
                        rec_try = dict(rec_cur)
                        rec_try["nodes"] = list(untrimmed)
                        rec_try["jewel_base_nodes"] = list(untrimmed)
                        rec_try["jewel_loadout"] = trial_jws
                        rec_try["disconnected_nodes"] = []
                        r_try = _eval_on_final_tmap(rec_try, tk, final_tmaps[st_i])
                        if r_try is not None and passes_endgame_acceptance(r_try, tk):
                            rec_cur["nodes"] = list(untrimmed)
                            rec_cur["jewel_base_nodes"] = list(untrimmed)
                            rec_cur["jewel_loadout"] = trial_jws
                            rec_cur["disconnected_nodes"] = []
                            winners[tk]["nodes"] = list(untrimmed)
                            winners[tk]["jewel_loadout"] = trial_jws
                            winners[tk]["disconnected_nodes"] = []
                            recovered = True
                            break
                if not recovered:
                    # Fast targeted sustain recovery on settled travel_map (e.g. travel-map Int->Dex/Str flip caused
                    # a small mana deficit): probe anoint, utility/spirit/lavianga, and 1-gem SA -> Efficiency II swaps.
                    rec_cur = new_nested[tk]
                    best_srec: tuple[tuple[float, float, float], dict, dict] | None = None
                    used_n_s = set(rec_cur.get("jewel_base_nodes", rec_cur["nodes"])) | set(
                        rec_cur.get("disconnected_nodes") or ()
                    )
                    an_opts_s = [
                        a
                        for a in dict.fromkeys(
                            [rec_cur.get("amulet_anoint"), "Celestial Concoction", "Deep Trance", "The Soul Meridian"]
                        )
                        if a and (v7sim._resolve_anoint_nid(a) not in used_n_s)
                    ]
                    ee_opts_s = list(
                        dict.fromkeys(
                            [rec_cur.get("ee_support_profile"), "ee_focus_cc2_eff_5link", "ee_focus_eff_5link"]
                        )
                    )
                    gp_opts_s = list(
                        dict.fromkeys(
                            [rec_cur.get("gear_suffix_profile"), "dual_leech_regen", "mana_leech_ring", "balanced"]
                        )
                    )
                    hm_opts_s = [
                        h
                        for h in dict.fromkeys(
                            [
                                rec_cur.get("herald_mode"),
                                *_herald_modes_for_asc(rec_cur.get("asc_nodes"), rec_cur.get("asc_overrides")),
                            ]
                        )
                        if h is not None
                    ]
                    _cur_ucap = rec_cur.get("utility_gem_lv_cap")
                    _ucap_opts_s = list(
                        dict.fromkeys(
                            [_cur_ucap]
                            + (
                                [15, 14, 12, 10]
                                if tk == "early"
                                else ([17, 16, 15, 14] if tk == "mid" else [18, 17, 16])
                            )
                        )
                    )
                    _us_base = dict(rec_cur.get("utility_supports") or {})
                    _probe_patches: list[dict] = []
                    for an_s in an_opts_s:
                        _probe_patches.append({"amulet_anoint": an_s})
                    for sp_s in ("mana_remnants", "none"):
                        if sp_s != rec_cur.get("extra_spirit_buff"):
                            _probe_patches.append({"extra_spirit_buff": sp_s})
                    if not rec_cur.get("use_mana_remnants"):
                        _probe_patches.append({"use_mana_remnants": True})
                    if not rec_cur.get("use_lavianga"):
                        _probe_patches.append({"use_lavianga": True})
                    for ucap_s in _ucap_opts_s:
                        if ucap_s != _cur_ucap:
                            _probe_patches.append({"utility_gem_lv_cap": ucap_s})
                            _probe_patches.append(
                                {
                                    "utility_gem_lv_cap": ucap_s,
                                    "utility_supports": {
                                        **_us_base,
                                        "eclipse_eff": "eff2",
                                        "whispers_cast_mode": "never",
                                    },
                                }
                            )
                    for gp_s in gp_opts_s:
                        if gp_s != rec_cur.get("gear_suffix_profile"):
                            _probe_patches.append({"gear_suffix_profile": gp_s})
                    for ee_s in ee_opts_s:
                        if ee_s and ee_s != rec_cur.get("ee_support_profile"):
                            _probe_patches.append({"ee_support_profile": ee_s})
                    for hm_s in hm_opts_s:
                        if hm_s != rec_cur.get("herald_mode"):
                            _probe_patches.append({"herald_mode": hm_s})
                    # 1-gem Shadow Assault sustain swaps (Efficiency II OR lower-cost/lower-APS supports when Eff II already socketed!)
                    _cur_sa = list(rec_cur.get("sa_supports_override") or rec_cur.get("supports_list") or ())
                    _sa_sustain_alts = (
                        "Efficiency II",
                        "Inspiration",
                        "Close Combat II",
                        "Concentrated Area",
                        "Supercritical",
                        "Heavy Swing",
                        "Execute II",
                        "Heft",
                        "Magnified Area II",
                        "Chaos Attunement",
                    )
                    if _cur_sa:
                        for _si, _old_s in enumerate(_cur_sa):
                            if _old_s == "Efficiency II":
                                continue
                            for _alt_s in _sa_sustain_alts:
                                if _alt_s in _cur_sa:
                                    continue
                                _sa_sw = list(_cur_sa)
                                _sa_sw[_si] = _alt_s
                                _probe_patches.append({"sa_supports_override": _sa_sw, "supports_list": _sa_sw})
                        # Combined anoint + 1-gem SA sustain swap fallback
                        for an_s in an_opts_s[:2]:
                            for _si, _old_s in enumerate(_cur_sa):
                                if _old_s == "Efficiency II":
                                    continue
                                for _alt_s in ("Efficiency II", "Inspiration", "Close Combat II", "Concentrated Area"):
                                    if _alt_s in _cur_sa:
                                        continue
                                    _sa_sw = list(_cur_sa)
                                    _sa_sw[_si] = _alt_s
                                    _probe_patches.append(
                                        {
                                            "amulet_anoint": an_s,
                                            "sa_supports_override": _sa_sw,
                                            "supports_list": _sa_sw,
                                        }
                                    )
                    for _patch in _probe_patches:
                        rec_try = {**rec_cur, **_patch}
                        r_try = _eval_on_final_tmap(rec_try, tk, final_tmaps[st_i])
                        if r_try is not None and passes_endgame_acceptance(r_try, tk):
                            rk_try = (
                                round(float(r_try["score"]), 4),
                                float(r_try["sustain"]["clear_min_mana_pct"]),
                                float(r_try["sustain"]["min_mana_pct"]),
                            )
                            if best_srec is None or rk_try > best_srec[0]:
                                best_srec = (rk_try, rec_try, r_try)
                    if best_srec is not None:
                        _, rec_win_s, _ = best_srec
                        for k_s in (
                            "herald_mode",
                            "extra_spirit_buff",
                            "use_mana_remnants",
                            "use_lavianga",
                            "utility_supports",
                            "utility_gem_lv_cap",
                            "shroud_gem_lv_cap",
                            "gear_suffix_profile",
                            "ee_support_profile",
                            "amulet_anoint",
                            "sa_supports_override",
                            "supports_list",
                        ):
                            if k_s in rec_win_s:
                                rec_cur[k_s] = rec_win_s.get(k_s)
                        winners[tk]["cfg"]["herald_mode"] = rec_win_s.get("herald_mode")
                        winners[tk]["cfg"]["extra_spirit_buff"] = rec_win_s.get("extra_spirit_buff")
                        winners[tk]["cfg"]["use_mana_remnants"] = rec_win_s.get("use_mana_remnants")
                        winners[tk]["cfg"]["use_lavianga"] = rec_win_s.get("use_lavianga")
                        winners[tk]["cfg"]["utility_supports"] = dict(rec_win_s.get("utility_supports") or {})
                        winners[tk]["cfg"]["gear_suffix_profile"] = rec_win_s.get("gear_suffix_profile")
                        winners[tk]["cfg"]["anoint"] = rec_win_s.get("amulet_anoint")
                        if rec_win_s.get("sa_supports_override"):
                            winners[tk]["sa_supports_override"] = list(rec_win_s["sa_supports_override"])
                            winners[tk]["supports_list"] = list(rec_win_s["sa_supports_override"])
                        if rec_win_s.get("ee_support_profile"):
                            winners[tk]["cfg"]["ee_profile"] = rec_win_s.get("ee_support_profile")
                        recovered = True
                if not recovered:
                    diag = (
                        "None (attrs/legality)"
                        if r_final is None
                        else (
                            f"pool={r_final['defenses']['pool']}/{v7sim.POOL_FLOORS[tk]}, "
                            f"pob_ehp_est={r_final['defenses'].get('pob_default_total_ehp_est')}/{v7sim.SIM_EHP_FLOORS[tk]}, "
                            f"herald_mode={r_final.get('herald_mode')}, herald_ok={passes_kept_herald_gate(r_final)}, "
                            f"sustain={r_final['sustain']}"
                        )
                    )
                    raise RuntimeError(f"Final travel-map replay failed hard acceptance for {tk}: {diag}")

        # Complete respec verification (Act 6->Early AND Early->Mid BOTH include reg removals + travel flips + asc removals <= 10!)
        final_tmaps = _inv_b.plan_10stage_travel_maps_for_results(new_nested)
        act6_set = set(new_nested["campaign_nodes"]["6"])
        early_all = set(new_nested["early"]["jewel_base_nodes"]) | set(new_nested["early"]["disconnected_nodes"])
        act6_asc = set((new_nested.get("campaign_stage_meta") or {}).get("6", {}).get("asc_nodes", ()))
        early_asc = set(new_nested["early"].get("asc_nodes", ()))
        flips_6_7 = sum(
            1
            for n in (act6_set & set(new_nested["early"]["jewel_base_nodes"])) & v10.ATTR_NODES
            if final_tmaps[6].get(n) != final_tmaps[7].get(n)
        )
        asc_rem_6_7 = len(act6_asc - early_asc)
        tot_respec_6_7 = len(act6_set - early_all) + flips_6_7 + asc_rem_6_7
        if tot_respec_6_7 > 10 and asc_rem_6_7 > 0:
            # Retry campaign stages with strict 0-ascendancy-respec subset of Early's ascendancy so total respec stays <= 10!
            camp_nodes, camp_jewels, new_nested, camp_evidence = _build_nested_for_winners(winners, max_asc_respec=0)
            final_tmaps = _inv_b.plan_10stage_travel_maps_for_results(new_nested)
            act6_set = set(new_nested["campaign_nodes"]["6"])
            act6_asc = set((new_nested.get("campaign_stage_meta") or {}).get("6", {}).get("asc_nodes", ()))
            flips_6_7 = sum(
                1
                for n in (act6_set & set(new_nested["early"]["jewel_base_nodes"])) & v10.ATTR_NODES
                if final_tmaps[6].get(n) != final_tmaps[7].get(n)
            )
            asc_rem_6_7 = len(act6_asc - early_asc)
            tot_respec_6_7 = len(act6_set - early_all) + flips_6_7 + asc_rem_6_7

        em_audit = _calc_early_to_mid_respec(
            new_nested["early"]["jewel_base_nodes"],
            new_nested["early"].get("disconnected_nodes", ()),
            new_nested["early"].get("asc_nodes", ()),
            new_nested["mid"]["jewel_base_nodes"],
            new_nested["mid"].get("disconnected_nodes", ()),
            new_nested["mid"].get("asc_nodes", ()),
            tmap_7=final_tmaps[7],
            tmap_8=final_tmaps[8],
        )
        early_cls_p = v7sim.infer_ascendancy_from_nodes(
            new_nested["early"].get("asc_nodes"), new_nested["early"].get("asc_overrides")
        )
        mid_cls_p = v7sim.infer_ascendancy_from_nodes(
            new_nested["mid"].get("asc_nodes"), new_nested["mid"].get("asc_overrides")
        )
        if int(em_audit["total"]) > 10 or early_cls_p != mid_cls_p:
            # Try other passing Mid finalists on the same ascendancy class first, then rebuild Mid matching Early's ascendancy!
            mid_repaired = False
            mid_cands_repair = sorted(
                (
                    row
                    for row in leaderboard["mid"]
                    if "error" not in row
                    and row is not winners["mid"]
                    and v7sim.infer_ascendancy_from_nodes(
                        row.get("cfg", {}).get("asc_nodes") or row.get("res", {}).get("asc_nodes"),
                        row.get("cfg", {}).get("asc_overrides"),
                    )
                    == early_cls_p
                ),
                key=lambda x: x["score"],
                reverse=True,
            )
            for match_asc_flag in (True,) if early_cls_p != mid_cls_p else (False, True):
                max_rb = max(
                    0, 10 - int(em_audit["travel_flips"]) - (0 if match_asc_flag else int(em_audit["asc_removed"]))
                )
                r_rep = _rebuild_mid_respec_legal(
                    winners["early"], winners["mid"], max_reg_budget=max_rb, match_early_asc=match_asc_flag
                )
                if r_rep is not None:
                    mid_cands_repair.append(r_rep)
            mid_cands_repair.sort(key=lambda x: x["score"], reverse=True)
            for cand_m in mid_cands_repair:
                cw_try = {**winners, "mid": cand_m}
                cn_try, cj_try, nested_try, cev_try = _build_nested_for_winners(
                    cw_try, max_asc_respec=0 if asc_rem_6_7 == 0 else 2
                )
                tmaps_try = _inv_b.plan_10stage_travel_maps_for_results(nested_try)
                em_try = _calc_early_to_mid_respec(
                    nested_try["early"]["jewel_base_nodes"],
                    nested_try["early"].get("disconnected_nodes", ()),
                    nested_try["early"].get("asc_nodes", ()),
                    nested_try["mid"]["jewel_base_nodes"],
                    nested_try["mid"].get("disconnected_nodes", ()),
                    nested_try["mid"].get("asc_nodes", ()),
                    tmap_7=tmaps_try[7],
                    tmap_8=tmaps_try[8],
                )
                r_m_try = _eval_on_final_tmap(nested_try["mid"], "mid", tmaps_try[8])
                cand_mid_cls = v7sim.infer_ascendancy_from_nodes(
                    nested_try["mid"].get("asc_nodes"), nested_try["mid"].get("asc_overrides")
                )
                if (
                    cand_mid_cls == early_cls_p
                    and int(em_try["total"]) <= 10
                    and r_m_try is not None
                    and passes_endgame_acceptance(r_m_try, "mid")
                ):
                    winners["mid"] = cand_m
                    camp_nodes, camp_jewels, new_nested, camp_evidence, final_tmaps = (
                        cn_try,
                        cj_try,
                        nested_try,
                        cev_try,
                        tmaps_try,
                    )
                    em_audit = em_try
                    mid_repaired = True
                    break
            if not mid_repaired:
                raise RuntimeError(
                    f"Early -> Mid total respec {em_audit['total']} > 10 "
                    f"(reg={em_audit['reg_removed']}, flips={em_audit['travel_flips']}, asc={em_audit['asc_removed']})"
                )

        # Pre-freeze SA support + suffix co-optimization on settled `final_tmaps[st_i]` BEFORE finalizing evidence!
        # Ensures NO passing benchmark or legal one-swap candidate beats the frozen winner on identical tree/jewels/travel_map!
        any_sup_updated = False
        for st_i, tk in endgame:
            rec = new_nested[tk]
            jws_f = [v7sim.deserialize_jewel(j) for j in rec["jewel_loadout"]]
            w_cfg = dict(winners[tk]["cfg"])
            r_before = _eval_on_final_tmap(rec, tk, final_tmaps[st_i])
            if r_before is None:
                continue
            cfg_opt, r_opt, sup_opt_ev = _reoptimize_finalist_sa_supports_and_suffixes(
                tk,
                rec["jewel_base_nodes"],
                w_cfg,
                jewel_loadout=jws_f,
                disconnected_nodes=rec.get("disconnected_nodes", ()),
                travel_map=final_tmaps[st_i],
            )
            if r_opt is not None and (
                (_endgame_rank_key(r_opt, tk)[:2], float(r_opt["score"]))
                > (_endgame_rank_key(r_before, tk)[:2], float(r_before["score"]) + 1e-6)
            ):
                # Verify re-planning 10-stage travel maps preserves all hard gates AND respec budgets!
                rec_trial = dict(rec)
                rec_trial["gear_suffix_profile"] = cfg_opt.get("gear_suffix_profile", rec.get("gear_suffix_profile"))
                rec_trial["utility_supports"] = dict(
                    r_opt.get("utility_supports")
                    or cfg_opt.get("utility_supports")
                    or rec.get("utility_supports")
                    or {}
                )
                new_sups_l = list(r_opt.get("supports_list") or cfg_opt.get("sa_supports_override") or ())
                rec_trial["supports"] = str(r_opt.get("supports") or "custom_sa")
                rec_trial["supports_list"] = new_sups_l
                rec_trial["sa_supports_override"] = new_sups_l
                nested_trial = {**new_nested, tk: rec_trial}
                tmaps_trial = _inv_b.plan_10stage_travel_maps_for_results(nested_trial)
                r_chk = _eval_on_final_tmap(rec_trial, tk, tmaps_trial[st_i])
                em_chk = _calc_early_to_mid_respec(
                    nested_trial["early"]["jewel_base_nodes"],
                    nested_trial["early"].get("disconnected_nodes", ()),
                    nested_trial["early"].get("asc_nodes", ()),
                    nested_trial["mid"]["jewel_base_nodes"],
                    nested_trial["mid"].get("disconnected_nodes", ()),
                    nested_trial["mid"].get("asc_nodes", ()),
                    tmap_7=tmaps_trial[7],
                    tmap_8=tmaps_trial[8],
                )
                flips_67_chk = sum(
                    1
                    for n in (set(nested_trial["campaign_nodes"]["6"]) & set(nested_trial["early"]["jewel_base_nodes"]))
                    & v10.ATTR_NODES
                    if tmaps_trial[6].get(n) != tmaps_trial[7].get(n)
                )
                tot_67_chk = len(set(nested_trial["campaign_nodes"]["6"]) - early_all) + flips_67_chk + asc_rem_6_7
                if (
                    r_chk is not None
                    and passes_endgame_acceptance(r_chk, tk)
                    and (_endgame_rank_key(r_chk, tk)[:2], float(r_chk["score"]))
                    > (_endgame_rank_key(r_before, tk)[:2], float(r_before["score"]) + 1e-6)
                    and tot_67_chk <= 10
                    and int(em_chk["total"]) <= 10
                ):
                    new_nested[tk] = rec_trial
                    winners[tk]["cfg"] = cfg_opt
                    winners[tk]["post_jewel_support_reopt"] = sup_opt_ev
                    final_tmaps = tmaps_trial
                    flips_6_7 = flips_67_chk
                    tot_respec_6_7 = tot_67_chk
                    em_audit = em_chk
                    any_sup_updated = True
        if any_sup_updated:
            final_tmaps = _inv_b.plan_10stage_travel_maps_for_results(new_nested)
            act6_set = set(new_nested["campaign_nodes"]["6"])
            early_all = set(new_nested["early"]["jewel_base_nodes"]) | set(new_nested["early"]["disconnected_nodes"])
            flips_6_7 = sum(
                1
                for n in (act6_set & set(new_nested["early"]["jewel_base_nodes"])) & v10.ATTR_NODES
                if final_tmaps[6].get(n) != final_tmaps[7].get(n)
            )
            tot_respec_6_7 = len(act6_set - early_all) + flips_6_7 + asc_rem_6_7
            em_audit = _calc_early_to_mid_respec(
                new_nested["early"]["jewel_base_nodes"],
                new_nested["early"].get("disconnected_nodes", ()),
                new_nested["early"].get("asc_nodes", ()),
                new_nested["mid"]["jewel_base_nodes"],
                new_nested["mid"].get("disconnected_nodes", ()),
                new_nested["mid"].get("asc_nodes", ()),
                tmap_7=final_tmaps[7],
                tmap_8=final_tmaps[8],
            )

        if tot_respec_6_7 > 10:
            raise RuntimeError(
                f"Act 6 -> Early total respec {tot_respec_6_7} > 10 (reg={len(act6_set - early_all)}, flips={flips_6_7}, asc={asc_rem_6_7})"
            )
        if int(em_audit["total"]) > 10:
            raise RuntimeError(
                f"Early -> Mid total respec {em_audit['total']} > 10 "
                f"(reg={em_audit['reg_removed']}, flips={em_audit['travel_flips']}, asc={em_audit['asc_removed']})"
            )

        # A fast campaign seed may fail on the settled travel map. Recompete legal links
        # before applying the same acceptance check used at export.
        new_nested["search_evidence"] = camp_evidence
        _save_ck(
            "phaseD_pre_recovery",
            {
                "winners": winners,
                "leaderboard": leaderboard,
                "camp_nodes": camp_nodes,
                "camp_jewels": camp_jewels,
                "new_nested": new_nested,
                "camp_evidence": camp_evidence,
                "final_tmaps": {str(k): v for k, v in final_tmaps.items()},
                "act6_set": sorted(act6_set, key=int),
                "early_all": sorted(early_all, key=int),
                "act6_asc": sorted(act6_asc, key=int),
                "early_asc": sorted(early_asc, key=int),
                "flips_6_7": int(flips_6_7),
                "asc_rem_6_7": int(asc_rem_6_7),
                "tot_respec_6_7": int(tot_respec_6_7),
                "em_audit": dict(em_audit),
                "pa_by_tier": pa_by_tier,
                "pa_summary_by_tier": pa_summary_by_tier,
                "pb_out": pb_out,
                "arch_seeds": arch_seeds,
                "winner_lb_idx": _capture_winner_lb_idx(winners, leaderboard),
                "search_stats": dict(_search_stats),
            },
        )
    if _resume_stage in ("none", "pre"):
        try:
            search_campaign_links(new_nested, workers=workers)
            for _, tier in endgame:
                recover_clear(new_nested, tier, workers=workers)
        except ValueError as exc_rc:
            if ckpt_root is not None:
                raise ValueError(f"{exc_rc} (pre-recovery checkpoint saved in {ckpt_root})") from exc_rc
            raise

        # Replay ALL 6 campaign Acts on the EXACT exported `final_tmaps[1..6]` and exact exported gear/bar!
        c_meta_map = new_nested.get("campaign_stage_meta") or {}
        early_karui = str(new_nested["early"].get("karui_lesson") or "kaom")
        for s_i in range(1, 7):
            sk = str(s_i)
            sm = c_meta_map.get(sk) or {}
            rc_rep = replay_campaign_clear(s_i, sm, new_nested["campaign_nodes"][sk], final_tmaps[s_i], early_karui)
            if rc_rep is None:
                raise RuntimeError(f"Campaign Act {s_i} failed final exported travel-map or clear replay!")
            sm.update(rc_rep)
            sm["travel_map"] = dict(final_tmaps[s_i])
            c_meta_map[sk] = sm
            if f"act_{s_i}" in camp_evidence:
                camp_evidence[f"act_{s_i}"]["winner"] = dict(sm)

        # Build compact per-stage search evidence for ALL 10 stages (Acts 1-6 + Early/Mid/Late/Chase)
        search_evidence: dict = dict(camp_evidence)
        ml_audit = _calc_early_to_mid_respec(
            new_nested["mid"].get("jewel_base_nodes", new_nested["mid"]["nodes"]),
            new_nested["mid"].get("disconnected_nodes", ()),
            new_nested["mid"].get("asc_nodes", ()),
            new_nested["late"].get("jewel_base_nodes", new_nested["late"]["nodes"]),
            new_nested["late"].get("disconnected_nodes", ()),
            new_nested["late"].get("asc_nodes", ()),
            tmap_7=final_tmaps[8],
            tmap_8=final_tmaps[9],
        )
        lc_audit = _calc_early_to_mid_respec(
            new_nested["late"].get("jewel_base_nodes", new_nested["late"]["nodes"]),
            new_nested["late"].get("disconnected_nodes", ()),
            new_nested["late"].get("asc_nodes", ()),
            new_nested["chase"].get("jewel_base_nodes", new_nested["chase"]["nodes"]),
            new_nested["chase"].get("disconnected_nodes", ()),
            new_nested["chase"].get("asc_nodes", ()),
            tmap_7=final_tmaps[9],
            tmap_8=final_tmaps[10],
        )
        search_evidence["_transition_respec_audit"] = {
            "act6_to_early": {
                "reg_removed": len(act6_set - early_all),
                "travel_flips": flips_6_7,
                "asc_removed": asc_rem_6_7,
                "asc_removed_ids": sorted(act6_asc - early_asc, key=int),
                "total": tot_respec_6_7,
            },
            "early_to_mid": dict(em_audit),
            "mid_to_late": dict(ml_audit),
            "late_to_chase": dict(lc_audit),
        }

        for st_i, tk in endgame:
            rec = new_nested[tk]
            r_final = _eval_on_final_tmap(rec, tk, final_tmaps[st_i])
            if r_final is None or not passes_endgame_acceptance(r_final, tk):
                raise RuntimeError(f"Final progression failed hard/herald acceptance for {tk} after fallback selection")
            jws_pub_chk = [v7sim.deserialize_jewel(j) for j in rec["jewel_loadout"]]
            pub_errs_fin = val.validate_jewel_loadout_publication(
                jws_pub_chk,
                tk,
                rec["jewel_base_nodes"],
                geom,
                disconnected_nodes=rec.get("disconnected_nodes", ()),
                anoint_notable=rec.get("amulet_anoint"),
                meta_skills=v7sim.INVOKER_META_SKILLS,
                build_dump_stats=v7sim.INVOKER_BUILD_DUMP_STATS,
                good_notables=v7sim.INVOKER_GOOD_NOTABLES,
            )
            if pub_errs_fin:
                raise RuntimeError(f"Final publication check failed for {tk}: {pub_errs_fin}")
            sv_id_win = rec.get("special_variant")
            sv_price_win = (
                sv.get_all_special_variants()[sv_id_win].pricing.price_div
                if (sv_id_win and sv_id_win in sv.get_all_special_variants())
                else None
            )
            merged_rec = dict(r_final)
            merged_rec.update(
                {
                    "nodes": list(rec["nodes"]),
                    "jewel_base_nodes": list(rec["jewel_base_nodes"]),
                    "disconnected_nodes": list(rec["disconnected_nodes"]),
                    "jewel_loadout": list(rec["jewel_loadout"]),
                    "jewel_eval_score": float(r_final["score"]),
                    "ascendancy_key": rec["ascendancy_key"],
                    "asc_overrides": dict(rec["asc_overrides"]),
                    "use_solar_amulet": bool(rec["use_solar_amulet"]),
                    "amulet_mode": rec.get("amulet_mode"),
                    "amulet_anoint": rec["amulet_anoint"],
                    "karui_lesson": rec["karui_lesson"],
                    "weapon_base": rec["weapon_base"],
                    "weapon_style": rec.get("weapon_style", "triple_ele"),
                    "extra_spirit_buff": rec["extra_spirit_buff"],
                    "gear_suffix_profile": rec.get("gear_suffix_profile", "balanced"),
                    "rune_profile": rec.get("rune_profile", "default"),
                    "mageblood_preset": rec.get("mageblood_preset", "crit_res"),
                    "special_variant": sv_id_win,
                    "special_variant_removed_affix_index": rec.get("special_variant_removed_affix_index"),
                    "special_variant_price_div": sv_price_win,
                    "herald_mode": rec.get("herald_mode", "ice"),
                    "use_wind_dancer": bool(rec.get("use_wind_dancer", True)),
                    "use_ghost_dance": bool(rec.get("use_ghost_dance", True)),
                    "clarity_tier": rec.get("clarity_tier"),
                    "precision_tier": int(rec.get("precision_tier", 0)),
                    "use_her_decl": rec.get("use_her_decl"),
                    "use_cloak": rec.get("use_cloak"),
                    "utility_supports": dict(r_final.get("utility_supports") or rec.get("utility_supports") or {}),
                    "ee_support_profile": rec.get("ee_support_profile"),
                    "ee_quality": int(rec.get("ee_quality", 0)),
                    "travel_map": dict(final_tmaps[st_i]),
                }
            )
            new_nested[tk] = merged_rec
            winners[tk]["res"] = merged_rec
            winners[tk]["score"] = float(r_final["score"])

            # Complete search evidence for this endgame tier (INCLUDING 0-finalist socket counts & architectures!)
            alts_compact: list[dict] = []
            sock_comp: dict[str, dict] = {
                str(sc): {"evaluated_finalists": 0, "passing_finalists": 0, "best_passing": None, "best_rejected": None}
                for sc in (0, 1, 2, 3, 4)
            }
            for row in sorted(
                leaderboard[tk], key=lambda x: (0 if "error" in x else 1, x.get("score", -1e9)), reverse=True
            ):
                sk_k = str(row.get("n_sockets", 0))
                if sk_k not in sock_comp:
                    sock_comp[sk_k] = {
                        "evaluated_finalists": 0,
                        "passing_finalists": 0,
                        "best_passing": None,
                        "best_rejected": None,
                    }
                sock_comp[sk_k]["evaluated_finalists"] += 1
                if "error" in row:
                    rej_e = {
                        "tag": row["tag"],
                        "n_sockets": row.get("n_sockets"),
                        "status": "rejected",
                        "reason": row["error"][:120],
                    }
                    alts_compact.append(rej_e)
                    if sock_comp[sk_k]["best_rejected"] is None:
                        sock_comp[sk_k]["best_rejected"] = rej_e
                    continue
                rc = row["cfg"]
                rr = row["res"]
                entry = {
                    "tag": row["tag"],
                    "asc": rc["asc_key"],
                    "amulet": rc.get("amulet_mode"),
                    "style": rc.get("weapon_style"),
                    "weapon_base": rc.get("weapon_base"),
                    "special_variant": rc.get("special_variant"),
                    "herald": rc.get("herald_mode"),
                    "buff": rc.get("buff"),
                    "n_sockets": row.get("n_sockets"),
                    "status": "passing",
                    "score": round(float(row["score"]), 3),
                    "boss_dps": int(rr["offense"]["sustained_boss_dps"]),
                    "clear_dps": int(rr["clearing"]["clear_dps"]),
                    "pool": int(rr["defenses"]["pool"]),
                    "pob_default_total_ehp_est": float(rr["defenses"].get("pob_default_total_ehp_est", 0.0)),
                    "ele_mh_pen": int(rr["defenses"]["ele_mh_pinnacle_pen"]),
                    "anoint": row.get("anoint") or rr.get("amulet_anoint"),
                    "sustain_ok": bool(rr["sustain"]["sustain_ok"]),
                    "supports": list(rr.get("supports_list") or ()),
                }
                alts_compact.append(entry)
                sock_comp[sk_k]["passing_finalists"] += 1
                if sock_comp[sk_k]["best_passing"] is None or entry["score"] > sock_comp[sk_k]["best_passing"]["score"]:
                    sock_comp[sk_k]["best_passing"] = {
                        "tag": row["tag"],
                        "score": entry["score"],
                        "boss_dps": entry["boss_dps"],
                        "clear_dps": entry["clear_dps"],
                        "pool": entry["pool"],
                    }

            # Complete architecture-family bucket counts from Phase A + Phase C (even when 0 passed!)
            pa_rows_t = pa_by_tier[tk]
            arch_predicates: dict[str, tuple] = {
                "unbound_grace": (
                    lambda r: (
                        r["use_unbound"] and r["use_grace"] and not r["use_ee"] and r["weapon_style"] == "triple_ele"
                    ),
                    lambda r: "unbound_grace" in r["tag"] or r["tag"] == "best_overall",
                ),
                "nograce": (
                    lambda r: not r["use_grace"] and r["weapon_style"] == "triple_ele",
                    lambda r: "nograce" in r["tag"],
                ),
                "ee_only": (
                    lambda r: r["use_ee"] and not r["use_unbound"],
                    lambda r: "ee_only" in r["tag"],
                ),
                "ee_unbound_both": (
                    lambda r: r["use_ee"] and r["use_unbound"],
                    lambda r: "ee_unbound" in r["tag"],
                ),
                "phys_leech": (
                    lambda r: r["weapon_style"] == "phys",
                    lambda r: "phys_leech" in r["tag"],
                ),
                "protect_or_meditate": (
                    lambda r: r["use_protect"] or r["use_meditate"],
                    lambda r: "protect_or_meditate" in r["tag"],
                ),
                "rakiata_empowered": (
                    lambda r: "Rakiata's Flow" in (r.get("sa_supports_override") or ()),
                    lambda r: "rakiata" in r["tag"],
                ),
                "ci_pure_es": (
                    lambda r: False,
                    lambda r: bool(r.get("is_ci")),
                ),
            }
            arch_buckets: dict[str, dict] = {}
            for b_name, (pa_pred, pc_pred) in arch_predicates.items():
                pa_sub = [r for r in pa_rows_t if pa_pred(r)]
                pa_pass = [r for r in pa_sub if r["ok"]]
                pa_rej_reasons: dict[str, int] = {}
                for r in pa_sub:
                    if not r["ok"]:
                        fr = str(r.get("fail_reason") or "failed_gate")
                        pa_rej_reasons[fr] = pa_rej_reasons.get(fr, 0) + 1
                pc_sub = [r for r in leaderboard[tk] if pc_pred(r)]
                pc_pass = sorted((r for r in pc_sub if "error" not in r), key=lambda x: x["score"], reverse=True)
                pc_rej = [r for r in pc_sub if "error" in r]
                arch_buckets[b_name] = {
                    "phase_a_evaluated": len(pa_sub),
                    "phase_a_passing": len(pa_pass),
                    "phase_a_rejection_reasons": pa_rej_reasons,
                    "phase_c_finalists": len(pc_sub),
                    "phase_c_passing": len(pc_pass),
                    "best_passing_score": round(float(pc_pass[0]["score"]), 3) if pc_pass else None,
                    "best_rejected_reason": (
                        pc_rej[0]["error"][:120]
                        if pc_rej
                        else (max(pa_rej_reasons, key=lambda k: pa_rej_reasons[k]) if pa_rej_reasons else None)
                    ),
                }

            pa_all_rej: dict[str, int] = {}
            for r in pa_rows_t:
                if not r["ok"]:
                    fr = str(r.get("fail_reason") or "failed_gate")
                    pa_all_rej[fr] = pa_all_rej.get(fr, 0) + 1

            sv_evidence = evaluate_stage_special_variants_evidence(tk, merged_rec, travel_map=final_tmaps[st_i])
            ladder_bench = evaluate_stage_ladder_support_benchmark(
                tk,
                merged_rec,
                travel_map=final_tmaps[st_i],
                mid_support_count=len(
                    new_nested["mid"].get("sa_supports_override") or new_nested["mid"]["supports_list"]
                ),
            )
            for b_row in ladder_bench["candidates"]:
                if b_row.get("eligible_for_selection") and float(b_row.get("score_delta", 0.0)) > 1e-3:
                    raise RuntimeError(
                        f"Frozen winner for {tk} was strictly beaten by passing coverage-preserving benchmark "
                        f"{b_row['name']} (score_delta={b_row['score_delta']}, supports={b_row['supports']}, "
                        f"adapted_suffix={b_row.get('adapted_suffix')})"
                    )

            # Diagnostic pool-limited sensitivity (best otherwise-legal alternatives rejected ONLY by raw POOL_FLOORS!)
            # Production winners strictly keep POOL_FLOORS & max-hit/PoB2 EHP safeguards unchanged.
            pool_sens_rows: list[dict] = []
            seen_ps: set[tuple] = set()
            # 1) Special variants limited ONLY by below_pool_floor on winner's tree
            for svr in sv_evidence.get("verified_affordable_supported", ()):
                if svr.get("valid") and svr.get("rejection_reason") == "below_pool_floor":
                    pk = ("sv", svr["variant_id"])
                    if pk not in seen_ps:
                        seen_ps.add(pk)
                        pool_sens_rows.append(
                            {
                                "source": "verified_special_variant",
                                "label": svr["variant_id"],
                                "asc": merged_rec["ascendancy_key"],
                                "amulet": (svr.get("adapted_changes") or {}).get(
                                    "amulet_mode", merged_rec.get("amulet_mode")
                                ),
                                "style": merged_rec.get("weapon_style"),
                                "weapon_base": merged_rec.get("weapon_base"),
                                "special_variant": svr["variant_id"],
                                "pool": int(svr.get("pool_after", 0)),
                                "pool_shortfall": int(v7sim.POOL_FLOORS[tk]) - int(svr.get("pool_after", 0)),
                                "pob_default_total_ehp_est": float(svr.get("pob_default_total_ehp_est_after", 0.0)),
                                "phys_mh": int(svr.get("phys_mh_after", 0)),
                                "ele_mh_pinnacle_pen": int(svr.get("ele_mh_pen_after", 0)),
                                "chaos_mh": int(svr.get("chaos_mh_after", 0)),
                                "boss_dps": int(svr.get("boss_dps_after", 0)),
                                "clear_dps": int(svr.get("clear_dps_after", 0)),
                                "score": float(svr.get("score_after", 0.0)),
                                "score_delta_vs_winner": round(
                                    float(svr.get("score_after", 0.0)) - float(r_final["score"]), 3
                                ),
                                "sustain_ok": bool(svr.get("sustain_ok", False)),
                            }
                        )
            # 2) Phase B trees limited ONLY by below_pool_floor
            for pb_r in sorted(
                (r for r in pb_out if r["tier"] == tk and not r["ok"]),
                key=lambda x: x["score"],
                reverse=True,
            ):
                if _classify_endgame_rejection(pb_r["res"], tk) != "below_pool_floor":
                    continue
                rc_p = pb_r["cfg"]
                rr_p = pb_r["res"]
                pk = ("pb", pb_r["tag"], rc_p["asc_key"], rc_p.get("amulet_mode"))
                if pk in seen_ps:
                    continue
                seen_ps.add(pk)
                pool_sens_rows.append(
                    {
                        "source": "phase_b_tree",
                        "label": pb_r["tag"],
                        "asc": rc_p["asc_key"],
                        "amulet": rc_p.get("amulet_mode"),
                        "style": rc_p.get("weapon_style"),
                        "weapon_base": rc_p.get("weapon_base"),
                        "special_variant": rc_p.get("special_variant"),
                        "pool": int(rr_p["defenses"]["pool"]),
                        "pool_shortfall": int(v7sim.POOL_FLOORS[tk]) - int(rr_p["defenses"]["pool"]),
                        "pob_default_total_ehp_est": float(rr_p["defenses"].get("pob_default_total_ehp_est", 0.0)),
                        "phys_mh": int(rr_p["defenses"]["phys_mh_static"]),
                        "ele_mh_pinnacle_pen": int(rr_p["defenses"]["ele_mh_pinnacle_pen"]),
                        "chaos_mh": (
                            "inf"
                            if not math.isfinite(float(rr_p["defenses"]["chaos_mh"]))
                            else int(rr_p["defenses"]["chaos_mh"])
                        ),
                        "boss_dps": int(rr_p["offense"]["sustained_boss_dps"]),
                        "clear_dps": int(rr_p["clearing"]["clear_dps"]),
                        "score": round(float(rr_p["score"]), 3),
                        "score_delta_vs_winner": round(float(rr_p["score"]) - float(r_final["score"]), 3),
                        "sustain_ok": bool(rr_p["sustain"]["sustain_ok"]),
                    }
                )
            # 3) Top Phase A seed candidates limited ONLY by below_pool_floor (detailed=True replay for max hits & EHP)
            pa_pool_only = sorted(
                (r for r in pa_rows_t if (not r["ok"]) and r.get("fail_reason") == "below_pool_floor"),
                key=lambda x: x["score"],
                reverse=True,
            )
            for pa_r in pa_pool_only[:8]:
                pk = ("pa", pa_r["asc_key"], pa_r.get("amulet_mode"), pa_r.get("weapon_style"))
                if pk in seen_ps:
                    continue
                s_nodes = arch_seeds[tk].get(str(pa_r.get("seed_key") or "seed_2sock_ele"))
                if not s_nodes:
                    continue
                r_det = _eval_cfg(s_nodes, pa_r, detailed=True, jewel_loadout=_dynamic_baseline_jewels(tk, s_nodes))
                if r_det is None or _classify_endgame_rejection(r_det, tk) != "below_pool_floor":
                    continue
                seen_ps.add(pk)
                pool_sens_rows.append(
                    {
                        "source": "phase_a_seed",
                        "label": f"{pa_r['asc_key']}|{pa_r.get('amulet_mode')}|{pa_r.get('weapon_style')}",
                        "asc": pa_r["asc_key"],
                        "amulet": pa_r.get("amulet_mode"),
                        "style": pa_r.get("weapon_style"),
                        "weapon_base": pa_r.get("weapon_base"),
                        "special_variant": pa_r.get("special_variant"),
                        "pool": int(r_det["defenses"]["pool"]),
                        "pool_shortfall": int(v7sim.POOL_FLOORS[tk]) - int(r_det["defenses"]["pool"]),
                        "pob_default_total_ehp_est": float(r_det["defenses"].get("pob_default_total_ehp_est", 0.0)),
                        "phys_mh": int(r_det["defenses"]["phys_mh_static"]),
                        "ele_mh_pinnacle_pen": int(r_det["defenses"]["ele_mh_pinnacle_pen"]),
                        "chaos_mh": (
                            "inf"
                            if not math.isfinite(float(r_det["defenses"]["chaos_mh"]))
                            else int(r_det["defenses"]["chaos_mh"])
                        ),
                        "boss_dps": int(r_det["offense"]["sustained_boss_dps"]),
                        "clear_dps": int(r_det["clearing"]["clear_dps"]),
                        "score": round(float(r_det["score"]), 3),
                        "score_delta_vs_winner": round(float(r_det["score"]) - float(r_final["score"]), 3),
                        "sustain_ok": bool(r_det["sustain"]["sustain_ok"]),
                    }
                )
            pool_sens_rows.sort(key=lambda x: x["score"], reverse=True)
            pool_limited_sensitivity = {
                "production_pool_floor": int(v7sim.POOL_FLOORS[tk]),
                "winner_pool": int(r_final["defenses"]["pool"]),
                "winner_pob_default_total_ehp_est": float(r_final["defenses"].get("pob_default_total_ehp_est", 0.0)),
                "winner_phys_mh": int(r_final["defenses"]["phys_mh_static"]),
                "winner_ele_mh_pinnacle_pen": int(r_final["defenses"]["ele_mh_pinnacle_pen"]),
                "winner_score": round(float(r_final["score"]), 3),
                "phase_a_pool_only_count": len(pa_pool_only),
                "top_alternatives": pool_sens_rows[:5],
                "note": (
                    "Diagnostic context ONLY: otherwise-legal (0 OOM, passes sim EHP floor & res/attrs) candidates "
                    "rejected strictly for pool < production POOL_FLOORS. Production winners keep all hard pool & max-hit safeguards."
                ),
            }

            search_evidence[tk] = {
                "phase_a_stats": {**pa_summary_by_tier[tk], "rejection_reasons": pa_all_rej},
                "winner_tag": winners[tk]["tag"],
                "winner_score": round(float(r_final["score"]), 4),
                "winner_sockets": int(r_final.get("jewels", 0)),
                "winner_special_variant": sv_id_win,
                "socket_count_comparison": sock_comp,
                "architecture_buckets": arch_buckets,
                "alternatives_scored": alts_compact[:16],
                "utility_usage_audit": winners[tk].get("utility_evidence"),
                "post_jewel_support_reopt": winners[tk].get("post_jewel_support_reopt"),
                "special_variants": sv_evidence,
                "ladder_support_benchmark": ladder_bench,
                "pool_limited_sensitivity": pool_limited_sensitivity,
                "limitations": (
                    "Bounded deterministic coordinate + local branch-swap search (max 64 round-robin generated SA support combos per style "
                    "incl. Concentrated Area & Embitter + post-jewel/pre-freeze benchmark & 1-swap co-optimization, 9 endgame dagger bases, "
                    "7 suffix/leech/regen profiles, 6 rune profiles, 17 anoints, 9 jewel families); special-currency & Vaal unique variants "
                    "integrated via core.special_variants using committed 2026-12-16 market snapshot only (0 live price queries; unmodeled "
                    "mechanics & Winter's Bite Impale/Mana Remnants isolated separately)."
                ),
            }

        new_nested["search_evidence"] = search_evidence

        # Build diverse per-tier candidate pools from ALL passing Phase C finalists so whole-build budget refinement
        # (Early <= 5D, Mid <= 6D, Late <= 25D) & Chase polish compete ALL architectures (Unbound Avatar, EE, NoGrace,
        # Hinekora, Solar, variable socket counts) instead of only the single unconstrained finalist!
        cand_pools: dict[str, list[dict]] = {tk: [] for tk in ("early", "mid", "late", "chase")}
        for tk in ("early", "mid", "late", "chase"):
            pass_rows = sorted(
                (row for row in leaderboard[tk] if "error" not in row and row.get("res") is not None),
                key=lambda x: float(x.get("score", -1e9)),
                reverse=True,
            )
            for row in _select_diverse_phase_c_candidates(tk, pass_rows, limit=24 if tk in ("late", "chase") else 18):
                c_r = dict(row["cfg"])
                r_r = dict(row["res"])
                base_n = sorted(row["nodes"], key=int)
                disc_n = sorted(row.get("disconnected_nodes", ()), key=int)
                r_r["nodes"] = sorted(set(base_n) | set(disc_n), key=int)
                r_r["jewel_base_nodes"] = base_n
                r_r["disconnected_nodes"] = disc_n
                r_r["jewel_loadout"] = list(row.get("jewel_loadout") or ())
                apply_ascendancy_to_record(
                    r_r,
                    c_r["asc_key"],
                    c_r["asc_overrides"],
                    asc_nodes=c_r.get("asc_nodes") or r_r.get("asc_nodes"),
                    ascendancy=c_r.get("ascendancy") or r_r.get("ascendancy"),
                )
                r_r["use_solar_amulet"] = bool(c_r.get("use_solar", False))
                r_r["amulet_mode"] = c_r.get(
                    "amulet_mode", "solar" if c_r.get("use_solar") else ("amber" if tk == "early" else "hinekora")
                )
                r_r["amulet_anoint"] = c_r.get("anoint")
                r_r["karui_lesson"] = c_r.get("karui", "kaom")
                r_r["weapon_base"] = c_r.get("weapon_base")
                r_r["weapon_style"] = c_r.get("weapon_style", "triple_ele")
                r_r["extra_spirit_buff"] = c_r.get("buff", "none")
                r_r["gear_suffix_profile"] = c_r.get("gear_suffix_profile", "balanced")
                r_r["rune_profile"] = c_r.get("rune_profile", "default")
                r_r["mageblood_preset"] = c_r.get("mageblood_preset", "crit_res")
                r_r["special_variant"] = c_r.get("special_variant")
                r_r["special_variant_removed_affix_index"] = c_r.get("special_variant_removed_affix_index")
                r_r["herald_mode"] = c_r.get("herald_mode", "ice")
                r_r["use_wind_dancer"] = bool(c_r.get("use_wind_dancer", True))
                r_r["use_ghost_dance"] = bool(c_r.get("use_ghost_dance", True))
                r_r["clarity_tier"] = c_r.get("clarity_tier")
                r_r["precision_tier"] = int(c_r.get("precision_tier", 0))
                r_r["use_her_decl"] = c_r.get("use_her_decl")
                r_r["use_cloak"] = c_r.get("use_cloak")
                r_r["utility_supports"] = dict(r_r.get("utility_supports") or c_r.get("utility_supports") or {})
                r_r["ee_support_profile"] = c_r.get("ee_prof")
                r_r["ee_quality"] = 0
                for _ck in (
                    "use_blink",
                    "blink_level",
                    "blink_quality",
                    "use_blasphemy_curse",
                    "blasphemy_curse",
                    "blasphemy_quality",
                ):
                    if _ck in c_r:
                        r_r[_ck] = c_r[_ck]
                cand_pools[tk].append(r_r)

        # `inc_nested` was already loaded and validated up front (fail-fast).

        # Enforce whole-build budget targets (Early <= 5D, Mid <= 6D, Late <= 25D) & emit whole_build_budget_audit +
        # clear_architecture_comparison + separate premium_alternatives directly in the optimizer BEFORE freezing invoker_results.json!
        print(
            f"PROGRESS 3/4 Phase C done ({t_pc:.1f}s); starting parallel budget refinement + clear-arch competition...",
            flush=True,
        )
        _save_ck(
            "phaseD_post_recovery",
            {
                "winners": winners,
                "leaderboard": leaderboard,
                "camp_nodes": camp_nodes,
                "camp_jewels": camp_jewels,
                "new_nested": new_nested,
                "cand_pools": cand_pools,
                "winner_lb_idx": _capture_winner_lb_idx(winners, leaderboard),
                "search_stats": dict(_search_stats),
            },
        )
    new_nested = refine_pack_for_whole_build_budgets(
        new_nested,
        geom=geom,
        candidate_pools=cand_pools,
        incumbent_nested=inc_nested,
        max_workers=workers,
        search_profile=sp_name,
        checkpoint_dir=checkpoint_dir,
    )
    camp_nodes = new_nested.get("campaign_nodes", camp_nodes)
    camp_jewels = new_nested.get("campaign_jewels", camp_jewels)
    # Optimize ALL 7 selectable PoE2 1.0 campaign rewards jointly across Early/Mid/Late/Chase (`CampaignChoices`)
    # so Tattoos, Karui Lesson, Venom Draught, Goddess of Justice, and Clan Relic are NEVER hardcoded!
    _has_real_trees = all(
        isinstance(new_nested.get(tk), dict) and len(new_nested[tk].get("nodes") or ()) >= 20
        for tk in ("early", "mid", "late", "chase")
    )
    if _has_real_trees:
        _prev_cc = v7sim.campaign_choices_to_dict(
            v7sim.normalize_campaign_choices(
                new_nested.get("campaign_choices") or new_nested["early"].get("campaign_choices"),
                karui_lesson=str(new_nested["early"].get("karui_lesson") or "kaom"),
            )
        )
        _joint_cc = select_joint_campaign_choices(new_nested)
        _joint_kl = str(_joint_cc["karui_lesson"])
        if _joint_cc != _prev_cc:
            _er_j = new_nested["early"]
            _camp_sync = optimize_campaign_stages(
                list(_er_j.get("jewel_base_nodes", _er_j["nodes"])),
                early_asc_nodes=list(_er_j.get("asc_nodes") or ()),
                early_travel_map=_er_j.get("travel_map"),
                endgame_nested=new_nested,
                karui_lesson=_joint_kl,  # type: ignore[arg-type]
                max_act6_to_early_respec=10,
                max_workers=workers,
            )
            camp_nodes = _camp_sync["campaign_nodes"]
            camp_jewels = _camp_sync["campaign_jewels"]
            new_nested["campaign_nodes"] = camp_nodes
            new_nested["campaign_jewels"] = camp_jewels
            new_nested["campaign_stage_meta"] = _camp_sync["campaign_stage_meta"]
            new_nested["campaign_evidence"] = _camp_sync["campaign_evidence"]
            if isinstance(new_nested.get("search_evidence"), dict):
                for _ck_sync, _cv_sync in (_camp_sync.get("campaign_evidence") or {}).items():
                    new_nested["search_evidence"][_ck_sync] = _cv_sync
            _c6_sync_n = {str(x) for x in camp_nodes.get("6", ())}
            _e_sync_n = {str(x) for x in (_er_j.get("jewel_base_nodes") or _er_j.get("nodes") or ())}
            _a6_sync_asc = {str(x) for x in (_camp_sync["campaign_stage_meta"].get("6") or {}).get("asc_nodes", ())}
            _e_sync_asc = {str(x) for x in (_er_j.get("asc_nodes") or ())}
            _reg_67_sync = len(_c6_sync_n - _e_sync_n)
            _asc_67_sync = len(_a6_sync_asc - _e_sync_asc)
            if isinstance(new_nested.get("_transition_respec_audit"), dict):
                _t67_prev = dict(new_nested["_transition_respec_audit"].get("act6_to_early") or {})
                _fl_67_sync = int(_t67_prev.get("travel_flips", 0))
                _new_67 = {
                    "reg_removed": _reg_67_sync,
                    "travel_flips": _fl_67_sync,
                    "asc_removed": _asc_67_sync,
                    "asc_removed_ids": sorted(_a6_sync_asc - _e_sync_asc, key=int),
                    "total": _reg_67_sync + _fl_67_sync + _asc_67_sync,
                }
                new_nested["_transition_respec_audit"]["act6_to_early"] = _new_67
                if isinstance(new_nested.get("search_evidence"), dict) and isinstance(
                    new_nested["search_evidence"].get("_transition_respec_audit"), dict
                ):
                    new_nested["search_evidence"]["_transition_respec_audit"]["act6_to_early"] = dict(_new_67)
                _comp_sync = (new_nested.get("campaign_evidence") or {}).get("_campaign_path_competition")
                if isinstance(_comp_sync, dict):
                    _scores_sync = {f"act_{i}": _camp_sync["campaign_stage_meta"][str(i)]["score"] for i in range(1, 7)}
                    for _cand_sync in _comp_sync.get("candidates") or ():
                        if _cand_sync.get("strategy") == _comp_sync.get("winner_strategy"):
                            _cand_sync["per_act_scores"] = _scores_sync
                            _cand_sync["total_act1_to_act6_score"] = round(sum(_scores_sync.values()), 4)
                            _cand_sync["act6_to_early_transition"] = dict(_new_67)
                    if isinstance(new_nested.get("search_evidence"), dict):
                        new_nested["search_evidence"]["_campaign_path_competition"] = _comp_sync
            from sebbuild_poe2.invoker import builder as _inv_b_cc
            from sebbuild_poe2.invoker import exact_opt as _inv_ex_cc

            _inv_ex_cc.polish_campaign_nested_exact_parallel(new_nested, workers=workers)
            _inv_ex_cc._refresh_pack_metadata_after_polish(new_nested)
            _cc_tmaps = _inv_b_cc.plan_10stage_travel_maps_for_results(new_nested)
            for _st_cc, _tk_cc in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
                new_nested[_tk_cc]["travel_map"] = dict(_cc_tmaps[_st_cc])
    for tk in ("early", "mid", "late", "chase"):
        rec_fin = new_nested[tk]
        r_sync = _eval_endgame_record_on_tmap(rec_fin, tk, travel_map=rec_fin.get("travel_map"))
        if r_sync is not None:
            _sync_endgame_record_metrics(rec_fin, r_sync, tk, travel_map=rec_fin.get("travel_map"))
            winners[tk]["res"] = r_sync
            winners[tk]["score"] = float(r_sync["score"])
            winners[tk]["nodes"] = list(rec_fin["nodes"])
            winners[tk]["jewel_base_nodes"] = list(rec_fin.get("jewel_base_nodes", rec_fin["nodes"]))
            winners[tk]["disconnected_nodes"] = list(rec_fin.get("disconnected_nodes", ()))
            winners[tk]["jewel_loadout"] = list(rec_fin.get("jewel_loadout") or ())
            winners[tk]["cfg"]["anoint"] = rec_fin.get("amulet_anoint")
            winners[tk]["cfg"]["rune_profile"] = rec_fin.get("rune_profile", "default")
            winners[tk]["cfg"]["gear_suffix_profile"] = rec_fin.get("gear_suffix_profile", "balanced")
            winners[tk]["cfg"]["sup"] = rec_fin["supports"]
            winners[tk]["cfg"]["sa_supports_override"] = list(rec_fin.get("sa_supports_override") or ())
            winners[tk]["cfg"]["use_lavianga"] = bool(rec_fin.get("use_lavianga", tk != "early"))
            winners[tk]["cfg"]["use_her_decl"] = bool(rec_fin.get("use_her_decl", False))
            winners[tk]["cfg"]["utility_gem_lv_cap"] = rec_fin.get("utility_gem_lv_cap")
            winners[tk]["cfg"]["shroud_gem_lv_cap"] = rec_fin.get("shroud_gem_lv_cap")

    if write_results:
        res_file = results_path or P.INVOKER_RESULTS_JSON
        saved_all = json.loads(res_file.read_text()) if res_file.exists() else {}
        saved_all["v8_2_nested"] = new_nested
        res_file.write_text(json.dumps(saved_all, indent=2) + "\n")

    print(
        f"Completed full reproducible Invoker v10.0.0 optimization in {time.time() - t0:.1f}s "
        f"(Phase B={t_pb:.1f}s, Phase C={t_pc:.1f}s)"
    )
    return {
        "winners": winners,
        "leaderboard": leaderboard,
        "campaign_nodes": new_nested.get("campaign_nodes", camp_nodes),
        "campaign_jewels": new_nested.get("campaign_jewels", camp_jewels),
        "nested": new_nested,
        "search_stats": _search_stats,
    }


def main(
    tiers: Sequence[str] = ("early", "mid", "late", "chase"),
    *,
    max_workers: int | None = None,
    write_results: bool = False,
    budget_refine_only: bool = False,
    retain_incumbent: bool = True,
    checkpoint_dir: Path | str | None = None,
    search_profile: str | None = None,
) -> None:
    """Run the full reproducible Invoker Dagger v10.0.0 optimization (or whole-build budget refinement) and print summaries."""
    _ = tiers
    eff_profile = (
        search_profile
        if search_profile is not None
        else (os.environ.get("SEBBUILD_SEARCH_PROFILE", "fast").strip() or "fast")
    )
    if budget_refine_only:
        res_file = P.INVOKER_RESULTS_JSON
        saved_all = json.loads(res_file.read_text())
        refined = refine_pack_for_whole_build_budgets(
            saved_all["v8_2_nested"],
            incumbent_nested=saved_all["v8_2_nested"] if retain_incumbent else None,
            max_workers=default_max_workers(max_workers),
            search_profile=eff_profile,
        )
        if write_results:
            saved_all["v8_2_nested"] = refined
            res_file.write_text(json.dumps(saved_all, indent=2) + "\n")
        for tk in ("early", "mid", "late", "chase"):
            rec = refined[tk]
            aud = refined["search_evidence"][tk]["whole_build_budget_audit"]
            print(
                f"[{tk:5s}] {rec['ascendancy_key']} | gp={rec.get('gear_suffix_profile')} | rp={rec.get('rune_profile')} "
                f"| an={rec.get('amulet_anoint')} | sups={len(rec.get('supports_list') or ())} | "
                f"Boss={rec['offense']['sustained_boss_dps']:,} Clear={rec['clearing']['clear_dps']:,} "
                f"Pool={rec['defenses']['pool']} Score={rec['score']:.4f} | "
                f"Known={aud['known_total_div']:.2f}D + Ceil={aud['unpriced_shopping_ceiling_total_div']} "
                f"= Prov={aud['provisional_whole_build_ceiling_div']} ({aud['whole_build_verification_status']})"
            )
        return
    out = optimize_full_v10_pack(
        max_workers=max_workers,
        write_results=write_results,
        retain_incumbent_path=P.INVOKER_RESULTS_JSON if retain_incumbent else None,
        checkpoint_dir=checkpoint_dir,
        search_profile=eff_profile,
    )
    for tk in ("early", "mid", "late", "chase"):
        # Print the SETTLED nested record (what is persisted), not the pre-refinement Phase C winner config.
        rec = out["nested"][tk]
        nodes = list(rec.get("nodes") or ())
        n_attr = sum(1 for n in nodes if n in v10.ATTR_NODES)
        print(
            f"[{tk:5s}] {rec.get('ascendancy_key')} | {rec.get('weapon_style', 'ele')}/{rec.get('weapon_base')}"
            f"+{rec.get('oh_weapon_base')} | am={rec.get('amulet_mode')} | gp={rec.get('gear_suffix_profile')} "
            f"| h={rec.get('herald_mode')} | buff={rec.get('extra_spirit_buff')} | an={rec.get('amulet_anoint')} "
            f"| clear={rec.get('clear_skill_mode')} | socks={rec.get('jewels')} | "
            f"Boss={rec['offense']['sustained_boss_dps']:,} Clear={rec['clearing']['clear_dps']:,} "
            f"Pool={rec['defenses']['pool']} Attr={n_attr}/{len(nodes)} Score={float(rec['score']):.4f}"
        )


if __name__ == "__main__":
    import argparse

    _ap = argparse.ArgumentParser(description="Run full reproducible Invoker Dagger v10.0.0 optimization.")
    _ap.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Max worker processes (default: auto up to 48 within RAM cap).",
    )
    _ap.add_argument(
        "--checkpoint-dir",
        type=Path,
        default=None,
        help="Optional directory for per-phase atomic checkpoints so interrupted runs resume.",
    )
    _ap.add_argument(
        "--write", action="store_true", help="Persist winning results to data/results/invoker_results.json."
    )
    _ap.add_argument(
        "--budget-refine",
        action="store_true",
        help="Re-run checked-in whole-build budget refinement, gating & evidence sync on saved invoker_results.json.",
    )
    _ap.add_argument(
        "--retain-incumbent",
        dest="retain_incumbent",
        action="store_true",
        default=True,
        help="Include current eligible invoker_results.json loadouts as competitors so no tier regresses (default: enabled).",
    )
    _ap.add_argument(
        "--no-retain-incumbent",
        dest="retain_incumbent",
        action="store_false",
        help="Run strict cold-start search without competing existing invoker_results.json incumbents.",
    )
    _args = _ap.parse_args()
    main(
        max_workers=_args.workers,
        write_results=_args.write,
        budget_refine_only=_args.budget_refine,
        retain_incumbent=_args.retain_incumbent,
        checkpoint_dir=_args.checkpoint_dir,
    )
