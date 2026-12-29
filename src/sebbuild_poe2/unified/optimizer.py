"""Unified 10-stage global optimizer shared identically across all PoE2 1.0+ builds.

Zero hardcoded build-specific trees, skills, or gear workarounds — every choice is discovered by
searching the legal space of ``BuildSpec`` + ``StageSpec`` and scoring with
``unified.sim.evaluate_build_state`` while reusing existing ``core/`` engines.
"""

from __future__ import annotations

import contextlib
import copy
import functools
import inspect
import itertools
import json
import math
import multiprocessing
import os
import re
import sys
import threading
import time
import types
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Self

from sebbuild_poe2.core import campaign_choices as cc
from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import exact_polish as ep
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import gear_search as gs
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import parallel, scoring
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import mmkp, sim
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec, get_build_spec

__all__ = [
    "CAMPAIGN_WS_BOOK_CAPS",
    "PERSISTENT_SPIRIT_SUPPORTS",
    "OptimizerConfig",
    "UnifiedBuildResults",
    "UnifiedStageResult",
    "dead_archetype_node_ids",
    "deserialize_build_state",
    "deserialize_literal_item",
    "optimize_build",
    "optimize_stage",
    "serialize_build_state",
    "serialize_literal_item",
    "ws_point_cap_for_stage",
]

CAMPAIGN_WS_BOOK_CAPS: Mapping[int, int] = {1: 0, 2: 8, 3: 12, 4: 16, 5: 20, 6: 24}
PERSISTENT_SPIRIT_SUPPORTS: tuple[str, ...] = (
    "Clarity I",
    "Clarity II",
    "Precision I",
    "Precision II",
    "Cannibalism I",
    "Cannibalism II",
    "Herbalism I",
    "Herbalism II",
    "Vitality I",
    "Vitality II",
)
ALL_ARMOUR_ARCHETYPES: tuple[str, ...] = ("ev_es", "ev", "es", "ar", "ar_ev", "ar_es")
_TWO_HAND_WEAPON_CLASSES: frozenset[str] = frozenset(
    {
        "Two Hand Swords",
        "Two Hand Axes",
        "Two Hand Maces",
        "Quarterstaves",
        "Bows",
        "Crossbows",
        "Staves",
        "Talismans",
    }
)
_ONE_HAND_WEAPON_CLASSES: frozenset[str] = frozenset(
    {
        "One Hand Swords",
        "One Hand Axes",
        "One Hand Maces",
        "Daggers",
        "Claws",
        "Flails",
        "Spears",
        "Wands",
        "Sceptres",
    }
)
_TWO_HAND_CLASSES: frozenset[str] = _TWO_HAND_WEAPON_CLASSES
_SUPPORT_TIER_RANK: dict[str, int] = {"early": 0, "mid": 1, "late": 2, "chase": 3}


def _support_tier_rank(tier: str | None) -> int:
    return _SUPPORT_TIER_RANK.get(str(tier or "early").strip().lower(), 0)


def _item_weapon_class(it: im.LiteralItem | None) -> str | None:
    """Return the PoE2 ``item_class`` for ``it`` (direct attr or base-item catalog lookup)."""
    if it is None:
        return None
    direct = getattr(it, "item_class", None)
    if isinstance(direct, str) and direct:
        return direct
    try:
        bdef = cat.get_base_def(it.base_name)
        if bdef is not None and bdef.item_class:
            return bdef.item_class
    except (KeyError, ValueError, RuntimeError, TypeError):
        pass
    base_map = getattr(im, "BASE_ITEMS", None)
    if isinstance(base_map, Mapping):
        bdef2 = base_map.get(it.base_name)
        if bdef2 is not None and getattr(bdef2, "item_class", None):
            return str(bdef2.item_class)
    return None


_ARMOUR_SLOTS = ("BodyArmour1", "Helm1", "Gloves1", "Boots1")
_JEWELLERY_SLOTS = ("Amulet1", "Ring1", "Ring2", "Belt1")
_ALL_RARE_SLOTS = ("Weapon1", "Offhand1", *_ARMOUR_SLOTS, *_JEWELLERY_SLOTS)


def _toks(raw: str) -> list[str]:
    return raw.split()


def _node_sort_key(s: str) -> int:
    return int(s) if s.isdigit() else 10**9


def _sorted_nodes(xs: Iterable[str]) -> list[str]:
    return sorted({str(n) for n in xs}, key=_node_sort_key)


def _legal_jewellery_bases(item_class: str, max_ilvl: int) -> list[str]:
    """Return Priority-1 legal, PoB2-supported jewellery bases for ``item_class`` from ``catalog.all_base_items()``."""
    cands = [
        b
        for b in cat.all_base_items().values()
        if b.item_class == item_class and b.req_lv <= int(max_ilvl) and b.base_name not in cat.POB2_UNSUPPORTED_BASES
    ]
    cands.sort(key=lambda b: (b.req_lv, len(b.implicit_effects), b.base_name), reverse=True)
    return [b.base_name for b in cands]


def _skill_quality(sk: cat.SkillSpec, stage: StageSpec) -> int:
    return 0 if (stage.is_campaign or sk.ascendancy_owner is not None) else 20


def _non_start_asc_count(asc_nodes: Iterable[str]) -> int:
    raw = tg.load_raw_tree()["nodes"]
    return sum(1 for n in asc_nodes if not raw.get(str(n), {}).get("isAscendancyStart"))


def _min_ws_attrs(res: sim.SimResult) -> tuple[int, int, int]:
    w1, w2 = res.ws1_stats, res.ws2_stats
    return min(w1.strength, w2.strength), min(w1.dexterity, w2.dexterity), min(w1.intelligence, w2.intelligence)


def _is_dw_equipped(items: Mapping[str, im.LiteralItem]) -> bool:
    o1 = items.get("Offhand1")
    return o1 is not None and cat.get_base_def(o1.base_name).item_class in im.WEAPON_CLASSES


def _node_weights_fallback(node_stats: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    return {
        nid: sum(v for k, v in d.items() if not k.startswith("downside_") and v > 0) for nid, d in node_stats.items()
    }


def _hyg_clean(ns: set[str], graph: tg.TreeGraph, root: str) -> bool:
    return ta.is_attribute_node_hygiene_clean(
        ns,
        graph.adj,
        graph.eff_nodes,
        root=root,
        attr_nodes=getattr(graph, "attr_nodes", None),
        important_nodes=getattr(graph, "important_nodes", None),
    )


# ===========================================================================
# 1. Multiprocessing Helpers, Config & Lossless JSON Serialization
# ===========================================================================

_CI_INCOMPATIBLE_NODES: frozenset[str] = frozenset(
    {
        # ES bypass / 0 ES / Blood Magic
        "27491",  # Heavy Buffer (5% bypasses ES)
        "33570",  # Soulless Form (10% bypasses ES)
        "51749",  # Blood Magic (no mana; mana costs converted to life)
        "57513",  # Eldritch Battery (converts all ES to mana)
        # Self-life loss on Chaos skill (fatal 1-Life drain on CI)
        "52191",  # Event Horizon (Lose 3% max Life & ES on Chaos skill)
        # Skill / Spell Mana Costs converted to Life Costs (fatal skill life_cost > 1 on CI)
        "54297",
        "24993",
        "43721",
        "9554",
        "49258",
        "25678",  # Life Costs and Chaos Damage (3%)
        "9908",  # Price of Freedom (18%)
        "53131",  # Tukohama's Brew (50% after Life Flask)
        "39083",  # Blood Rush (6%)
        "63470",
        "50302",
        "16090",
        "43324",
        "57596",  # Life Costs (6%-8%)
        "51618",  # Life Costs and Regeneration (6%)
        "48530",
        "4623",
        "48524",  # Spell Mana Cost converted to Life Cost (8%-25%)
    }
)
_FORK_EVAL_FN: Callable[..., Any] | None = None
_FORK_EVAL_STACK: list[tuple[int, Callable[..., Any]]] = []
_FORK_BASE_EVAL_FN: Callable[..., Any] | None = None
_POB_WS_MEASURE_CACHE: dict[tuple[Any, ...], dict[str, Any] | None] = {}
_POB_MEASURE_LOCK = threading.Lock()


def _supported_kwargs(fn: Callable[..., Any], kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """Filter optional keyword arguments to those accepted by ``fn``."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return dict(kwargs)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(kwargs)
    return {k: v for k, v in kwargs.items() if k in params}


def _fork_worker_eval(args: tuple[Any, ...]) -> Any:
    assert _FORK_EVAL_FN is not None
    return _FORK_EVAL_FN(*args)


def _fork_worker_eval_score_only(args: tuple[Any, ...]) -> tuple[float, dict[str, Any]] | None:
    assert _FORK_EVAL_FN is not None
    out = _FORK_EVAL_FN(*args)
    return None if out is None else (float(out[0]), {})


def _default_full_workers() -> int:
    raw = os.environ.get("SEBBUILD_MAX_WORKERS")
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return parallel.default_max_workers(default_cap=36)


class _DeadlineReached(Exception):
    """Sentinel raised on non-baseline evaluations when ``stage_time_budget_s`` expires."""


def _open_fork_pool(eval_fn: Callable[..., Any], max_workers: int) -> Any:
    if max_workers <= 1 or sys.platform != "linux" or multiprocessing.current_process().daemon:
        return None
    global _FORK_EVAL_FN
    prev_fn = _FORK_EVAL_FN
    _FORK_EVAL_FN = eval_fn
    try:
        return multiprocessing.get_context("fork").Pool(processes=max_workers)
    except BaseException:
        _FORK_EVAL_FN = prev_fn
        raise


class _ForkBatch:
    """Reusable lazy fork-pool batch mapper for a single ``eval_fn(*args)`` closure."""

    def __init__(
        self,
        eval_fn: Callable[..., Any],
        max_workers: int,
        *,
        min_batch: int = 24,
    ) -> None:
        self.eval_fn = eval_fn
        self.max_workers = max(1, int(max_workers))
        self.min_batch = max(1, int(min_batch))
        self.pool: Any = None
        self._pool_attempted = False
        self._owns_fork_fn = False

    def map(
        self,
        args_list: Sequence[tuple[Any, ...]],
        *,
        score_only: bool = False,
        min_batch: int | None = None,
        deadline: float | None = None,
    ) -> list[Any]:
        items = list(args_list)
        if not items:
            return []
        if deadline is not None and time.perf_counter() >= deadline:
            return [None for _ in items]
        mb = self.min_batch if min_batch is None else max(1, int(min_batch))
        if len(items) >= mb:
            if not self._pool_attempted:
                self._pool_attempted = True
                if self.max_workers > 1 and sys.platform == "linux" and not multiprocessing.current_process().daemon:
                    global _FORK_BASE_EVAL_FN
                    if not _FORK_EVAL_STACK:
                        _FORK_BASE_EVAL_FN = _FORK_EVAL_FN
                    _FORK_EVAL_STACK.append((id(self), self.eval_fn))
                    self._owns_fork_fn = True
                    try:
                        self.pool = _open_fork_pool(self.eval_fn, self.max_workers)
                    except BaseException:
                        self._release_fork_fn()
                        raise
                    if self.pool is None:
                        self._release_fork_fn()
                else:
                    self.pool = None
            if self.pool is not None:
                fn = _fork_worker_eval_score_only if score_only else _fork_worker_eval
                if deadline is None:
                    chunksize = max(1, math.ceil(len(items) / max(1, self.max_workers * 2)))
                    return list(self.pool.map(fn, items, chunksize=chunksize))
                sub_sz = max(self.max_workers * 2, 16)
                out_p: list[Any] = []
                for start in range(0, len(items), sub_sz):
                    if start > 0 and time.perf_counter() >= deadline:
                        out_p.extend([None] * (len(items) - len(out_p)))
                        break
                    sub = items[start : start + sub_sz]
                    cs = max(1, math.ceil(len(sub) / max(1, self.max_workers)))
                    out_p.extend(self.pool.map(fn, sub, chunksize=cs))
                return out_p
        res: list[Any] = []
        for idx, a in enumerate(items):
            if idx > 0 and deadline is not None and time.perf_counter() >= deadline:
                res.extend([None] * (len(items) - len(res)))
                break
            o = self.eval_fn(*a)
            res.append((None if o is None else (float(o[0]), {})) if score_only else o)
        return res

    def _release_fork_fn(self) -> None:
        if not self._owns_fork_fn:
            return
        global _FORK_EVAL_FN, _FORK_BASE_EVAL_FN
        tok = id(self)
        for i in range(len(_FORK_EVAL_STACK) - 1, -1, -1):
            if _FORK_EVAL_STACK[i][0] == tok:
                _FORK_EVAL_STACK.pop(i)
                break
        if _FORK_EVAL_STACK:
            _FORK_EVAL_FN = _FORK_EVAL_STACK[-1][1]
        else:
            _FORK_EVAL_FN = _FORK_BASE_EVAL_FN
            _FORK_BASE_EVAL_FN = None
        self._owns_fork_fn = False

    def close(self) -> None:
        if self.pool is not None:
            self.pool.close()
            self.pool.join()
            self.pool = None
        self._release_fork_fn()
        self._pool_attempted = False

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: types.TracebackType | None,
    ) -> None:
        self.close()


_WARMED_FORK_KEYS: set[tuple[str, int]] = set()


def _warmup_fork_caches(spec: BuildSpec, stage: StageSpec, seed_state: sim.BuildState | None = None) -> None:
    """Idempotently pre-populate read-only catalogs/tree/geometry before forking so children inherit via CoW."""
    key = (spec.build_id, stage.stage_num)
    if key in _WARMED_FORK_KEYS:
        return
    tg.load_raw_tree()
    je.get_default_geometry()
    cat._support_catalog()
    if seed_state is not None and seed_state.ascendancy_id:
        _preparsed_tree_node_stats(
            spec.class_name,
            seed_state.ascendancy_id,
            spec.tree_root,
            spec.build_id,
            spec.allowed_weapon_classes,
        )
    if not stage.is_campaign:
        je.load_standard_rare_jewel_pool()
    _WARMED_FORK_KEYS.add(key)


def _paid_asc_count(asc_nodes: Iterable[str], graph: tg.TreeGraph | None = None) -> int:
    """Paid ascendancy point count (prefers Worker-4 ``sim.paid_ascendancy_point_count``)."""
    nodes = tuple(str(n) for n in asc_nodes)
    fn = getattr(sim, "paid_ascendancy_point_count", None)
    if callable(fn):
        try:
            return int(fn(nodes, graph))  # type: ignore[arg-type]
        except TypeError:
            try:
                return int(fn(nodes))
            except TypeError:
                pass
    return _non_start_asc_count(nodes)


def _eff_passive_budget(stage: StageSpec, asc_nodes: Iterable[str], graph: tg.TreeGraph | None = None) -> int:
    """Effective passive budget including ascendancy-granted passive points when supported."""
    nodes = tuple(str(n) for n in asc_nodes)
    fn = getattr(sim, "effective_passive_budget", None)
    if callable(fn):
        try:
            return int(fn(stage, nodes, graph))
        except TypeError:
            try:
                return int(fn(stage, nodes))
            except TypeError:
                pass
    return int(stage.passive_budget)


def _asc_choice_key(node_id: str, node_name: str = "") -> str:
    raw = tg.load_raw_tree()["nodes"].get(str(node_id), {})
    nm = node_name or str(raw.get("name") or "")
    return f"{nm} ({node_id})".strip()


@functools.cache
def _asc_node_variant_options(node_id: str) -> tuple[tuple[int, Mapping[str, Any]], ...]:
    nd = tg.load_raw_tree()["nodes"].get(str(node_id), {})
    out: list[tuple[int, Mapping[str, Any]]] = []
    for idx, ve in enumerate(nd.get("variantEffects") or ()):
        if isinstance(ve, Mapping):
            eff = ve.get("effect")
            if isinstance(eff, int) or (isinstance(eff, str) and eff.isdigit()):
                out.append((int(eff), ve))
    return tuple(out)


@functools.cache
def _asc_node_multiple_choice_options(node_id: str) -> tuple[str, ...]:
    raw = tg.load_raw_tree()["nodes"]
    nid = str(node_id)
    nd = raw.get(nid, {})
    if not isinstance(nd, Mapping) or not nd.get("isMultipleChoice"):
        return ()
    opts: list[str] = []
    for k, v in raw.items():
        if not isinstance(v, Mapping) or not v.get("isMultipleChoiceOption"):
            continue
        parents = {
            str(x)
            for x in (*(v.get("in") or ()), *(v.get("out") or ()))
            if str(raw.get(str(x), {}).get("isMultipleChoice") or "") == "True"
            or bool(raw.get(str(x), {}).get("isMultipleChoice"))
        }
        parent_out = {str(x) for x in (nd.get("out") or ())}
        if nid in parents or str(k) in parent_out:
            opts.append(str(k))
    return tuple(_sorted_nodes(opts))


def _variant_skill_name(ve: Mapping[str, Any]) -> str | None:
    gs = ve.get("grantedSkill")
    if isinstance(gs, Mapping):
        nm = str(gs.get("baseType") or gs.get("typeLine") or gs.get("name") or "").strip()
        if nm:
            return nm
    for st in ve.get("stats") or ():
        txt = str(st)
        if "Grants Skill:" in txt:
            after = txt.split("Grants Skill:", 1)[1].strip()
            if "<underline>" in after:
                after = after.split("</underline>", 1)[0].replace("<underline>", "")
            if "{" in after and "}" in after:
                after = after.split("{", 1)[1].split("}", 1)[0]
            if after.strip():
                return after.strip()
    return None


def _asc_choice_variants(node_id: str) -> tuple[str, ...]:
    """Return choice value strings for a variantEffects node (effect id + display text)."""
    out: list[str] = []
    for eff, ve in _asc_node_variant_options(node_id):
        skill = _variant_skill_name(ve)
        stats = " ".join(str(x) for x in (ve.get("stats") or ()))
        if skill:
            label = f"{skill} ({eff})"
        else:
            label = f"Effect {eff}: {stats[:80]}"
        out.append(label)
    return tuple(out)


@dataclass(frozen=True)
class OptimizerConfig:
    """Configuration for unified global build optimization (``fast`` for tests/smoke, ``full`` for production)."""

    mode: Literal["fast", "full"] = "full"
    seed: int = 20261226
    max_workers: int = 1
    stage_time_budget_s: float | None = None
    outer_rounds: int = 2
    enable_ws_split: bool = True
    enable_2swap_supports: bool = True
    run_optimality_audit: bool = True
    attr_safety_margin: int = 10
    dp_iters: int = 2
    dp_pareto_profile: str = "standard"
    dp_max_real_evals: int = 24
    beam_rounds: int = 3
    polish_max_cycles: int = 3
    audit_top_m_2swap: int | None = None
    use_live_pob_feedback: bool = True

    @classmethod
    def fast(cls, *, seed: int = 20261226, enable_ws_split: bool = False) -> OptimizerConfig:
        """100% deterministic fast configuration (no wall-clock cutoff) for tests and quick smoke runs."""
        return cls("fast", seed, 1, None, 1, enable_ws_split, False, True, 10, 1, "fast", 2, 1, 1, 0, False)

    @classmethod
    def full(
        cls,
        *,
        seed: int = 20261226,
        max_workers: int | None = None,
        stage_time_budget_s: float | None = 90.0,
        use_live_pob_feedback: bool = True,
    ) -> OptimizerConfig:
        """Thorough production global search configuration for full 10-stage runs."""
        w = _default_full_workers() if max_workers is None else max(1, int(max_workers))
        return cls(
            "full",
            seed,
            w,
            stage_time_budget_s,
            3,
            True,
            True,
            True,
            12,
            3,
            "standard",
            48,
            3,
            3,
            None,
            use_live_pob_feedback,
        )

    def to_dict(self) -> dict[str, Any]:
        keys = _toks(
            "mode seed max_workers stage_time_budget_s outer_rounds enable_ws_split "
            "enable_2swap_supports run_optimality_audit attr_safety_margin use_live_pob_feedback"
        )
        return {k: getattr(self, k) for k in keys}


def serialize_literal_item(item: im.LiteralItem) -> dict[str, Any]:
    """Losslessly serialize a ``core.item_model.LiteralItem`` into JSON-safe dict."""
    d = asdict(item)
    d["affixes"] = [
        {
            **a,
            "families": list(a["families"]),
            "values": [float(v) for v in a["values"]],
            "tags": [str(t) for t in a.get("tags", ())],
        }
        for a in d["affixes"]
    ]
    for k in ("computed_local", "computed_global"):
        d[k] = {str(mk): float(mv) for mk, mv in d[k].items()}
    if d["implicit_lines_override"] is not None:
        d["implicit_lines_override"] = list(d["implicit_lines_override"])
    if d["implicit_effects_override"] is not None:
        d["implicit_effects_override"] = {str(mk): float(mv) for mk, mv in d["implicit_effects_override"].items()}
    if d.get("corrupted_implicit_lines") is not None:
        d["corrupted_implicit_lines"] = list(d["corrupted_implicit_lines"])
    return d


def deserialize_literal_item(data: Mapping[str, Any]) -> im.LiteralItem:
    """Reconstruct a ``core.item_model.LiteralItem`` losslessly from a serialized dict."""
    affs: list[im.ValidatedAffix] = []
    for a in data.get("affixes", ()):
        table_s = str(a["table"])
        mod_name_s = str(a["mod_name"])
        fams_t = tuple(str(f) for f in a.get("families", ()))
        text_s = str(a["text"])
        raw_tags = tuple(str(t).strip().lower() for t in (a.get("tags") or ()) if str(t).strip())
        tags_t = raw_tags if raw_tags else im.resolve_affix_tags(table_s, mod_name_s, text_s, mod_families=fams_t)
        affs.append(
            im.ValidatedAffix(
                table_s,
                mod_name_s,
                str(a["gen"]),  # type: ignore[arg-type]
                int(a["level"]),
                fams_t,
                tuple(float(v) for v in a.get("values", ())),
                text_s,
                int(a.get("affix_tier", 1)),
                is_desecrated=bool(a.get("is_desecrated", False)),
                is_essence=bool(a.get("is_essence", False)),
                tags=tags_t,
            )
        )
    il, ie = data.get("implicit_lines_override"), data.get("implicit_effects_override")
    cl = {str(k): float(v) for k, v in (data.get("computed_local") or {}).items()}
    cg = {str(k): float(v) for k, v in (data.get("computed_global") or {}).items()}
    return im.LiteralItem(
        str(data["slot"]),
        str(data["rarity"]),  # type: ignore[arg-type]
        str(data["name"]),
        str(data["base_name"]),
        int(data["ilvl"]),
        int(data.get("quality", 0)),
        affs,
        [str(x) for x in data.get("unique_lines", ())],
        [str(x) for x in data.get("augments", ())],
        cl,
        cg,
        int(data.get("req_lv", 0)),
        int(data.get("req_str", 0)),
        int(data.get("req_dex", 0)),
        int(data.get("req_int", 0)),
        str(data["anoint_node"]) if data.get("anoint_node") is not None else None,
        str(data["anoint_name"]) if data.get("anoint_name") is not None else None,
        tuple(str(x) for x in il) if il is not None else None,
        {str(k): float(v) for k, v in ie.items()} if isinstance(ie, Mapping) else None,
        str(data.get("notes", "")),
        corrupted=bool(data.get("corrupted", False)),
        corrupted_implicit_lines=tuple(str(x) for x in (data.get("corrupted_implicit_lines") or ())),
        is_corrupted=bool(data.get("is_corrupted", False)),
        is_sanctified=bool(data.get("is_sanctified", False)),
    )


def _serialize_repo_path(p: Path | None) -> str | None:
    if p is None:
        return None
    try:
        return p.resolve().relative_to(_P.REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return str(p)


def _deserialize_repo_path(raw: Any) -> Path | None:
    if not raw:
        return None
    p = Path(str(raw))
    return p if p.is_absolute() else (_P.REPO_ROOT / p)


def _find_legal_uniques_by_stat(
    slot: str,
    stage: StageSpec,
    spec: BuildSpec,
    stat_key: str,
    min_val: float = 1.0,
    *,
    ue: Any = None,
    stat_weights: Mapping[str, float] | None = None,
    remaining_budget_div: float | None = None,
    max_variants: int = 4,
    include_modeled_bespoke: bool = False,
) -> list[tuple[str, list[tuple[im.LiteralItem, float, dict[str, Any]]]]]:
    """Discover legal, non-banned uniques whose builder/synthesized variants expose ``stat_key >= min_val``."""
    slot_class_map = {
        "Helm1": "Helmets",
        "BodyArmour1": "Body Armours",
        "Gloves1": "Gloves",
        "Boots1": "Boots",
        "Belt1": "Belts",
        "Amulet1": "Amulets",
        "Ring1": "Rings",
        "Ring2": "Rings",
    }
    banned = set(ue.BANNED_UNIQUES) if (ue is not None and hasattr(ue, "BANNED_UNIQUES")) else set()
    matches: list[tuple[str, list[tuple[im.LiteralItem, float, dict[str, Any]]]]] = []
    seen: set[str] = set()
    weights = dict(stat_weights or {stat_key: 0.02})
    for u in cat.legal_uniques_for_stage(slot, stage, spec):
        if u.name in banned or u.name in seen:
            continue
        if ue is not None and not ue.is_unique_modeled_and_safe(u.name):
            continue
        seen.add(u.name)
        try:
            b_it = u.builder(stage.tier)
        except (KeyError, ValueError, RuntimeError, TypeError, AttributeError):
            b_it = None
        if b_it is not None and float((b_it.computed_global or {}).get(stat_key, 0.0) or 0.0) >= min_val:
            matches.append((u.name, [(b_it, float(getattr(u, "price_div", 0.0) or 0.0), {})]))
            continue
        if ue is not None:
            try:
                vs = ue.synthesize_unique_variants(
                    u.name,
                    slot,
                    stage,
                    weights,
                    remaining_budget_div=remaining_budget_div,
                    max_variants=max_variants,
                )
            except (KeyError, ValueError, RuntimeError, TypeError, AttributeError):
                vs = []
            hit_vs = [
                (it_v, float(price_v), meta_v)
                for it_v, price_v, meta_v in vs
                if float((it_v.computed_global or {}).get(stat_key, 0.0) or 0.0) >= min_val
            ]
            if hit_vs:
                matches.append((u.name, hit_vs))
    if include_modeled_bespoke and ue is not None:
        want_cls = slot_class_map.get(slot)
        uc = ue.load_uniques_catalog()
        for nm in sorted(ue.MODELED_BESPOKE_UNIQUES):
            if nm in banned or nm in seen:
                continue
            if not ue.is_unique_modeled_and_safe(nm):
                continue
            meta = uc.get(nm)
            if not meta:
                continue
            if int(meta.get("req_lv", 0) or 0) > int(stage.char_lv):
                continue
            if want_cls is not None and str(meta.get("item_class", "")) != want_cls:
                continue
            seen.add(nm)
            try:
                vs = ue.synthesize_unique_variants(
                    nm,
                    slot,
                    stage,
                    weights,
                    remaining_budget_div=remaining_budget_div,
                    max_variants=max_variants,
                )
            except (KeyError, ValueError, RuntimeError, TypeError, AttributeError):
                vs = []
            hit_vs = [
                (it_v, float(price_v), meta_v)
                for it_v, price_v, meta_v in vs
                if float((it_v.computed_global or {}).get(stat_key, 0.0) or 0.0) >= min_val
            ]
            if hit_vs:
                matches.append((nm, hit_vs))
    return matches


def serialize_build_state(state: sim.BuildState) -> dict[str, Any]:
    """Losslessly serialize a ``unified.sim.BuildState``."""
    return {
        "stage_num": int(state.stage.stage_num),
        "stage_name": state.stage.name,
        "ascendancy_id": state.ascendancy_id,
        "asc_nodes": list(state.asc_nodes),
        "shared_nodes": list(state.shared_nodes),
        "ws1_nodes": list(state.ws1_nodes),
        "ws2_nodes": list(state.ws2_nodes),
        "ws3_nodes": list(state.ws3_nodes),
        "travel_map": {str(k): str(v) for k, v in state.travel_map.items()},
        "disconnected_nodes": list(state.disconnected_nodes),
        "anoint_node": state.anoint_node,
        "jewels": {str(sid): se.serialize_jewel(jw) for sid, jw in state.jewels.items()},
        "items": {str(sl): serialize_literal_item(it) for sl, it in state.items.items()},
        "skills": [
            {**asdict(eq), "supports": list(eq.supports), "weapon_sets": sorted(int(w) for w in eq.weapon_sets)}
            for eq in state.skills
        ],
        "campaign_choices": asdict(state.campaign_choices),
        "asc_choices": dict(state.asc_choices),
    }


def deserialize_build_state(data: Mapping[str, Any], spec: BuildSpec) -> sim.BuildState:
    """Reconstruct a ``unified.sim.BuildState`` losslessly from a serialized dict."""
    rcc = data.get("campaign_choices") or {}
    c_defs = asdict(mech.CampaignChoices())
    c_obj = mech.CampaignChoices(**{k: str(rcc.get(k, v)) for k, v in c_defs.items()})
    sks_t = tuple(
        sim.EquippedSkill(
            name=str(sk["name"]),
            supports=tuple(str(s) for s in sk.get("supports", ())),
            gem_lv=int(sk.get("gem_lv", 20)),
            quality=int(sk.get("quality", 20)),
            weapon_sets=frozenset(int(w) for w in sk.get("weapon_sets", (1, 2))),
            role=str(sk.get("role", "boss")),  # type: ignore[arg-type]
            enabled=bool(sk.get("enabled", True)),
            is_ascendancy_granted=bool(sk.get("is_ascendancy_granted", False)),
            primed=bool(sk.get("primed", False)),
            channel_s=float(sk.get("channel_s", 0.0)),
            distance_m=float(sk.get("distance_m", 1.0)),
            corrupted=bool(sk.get("corrupted", False)),
            alt_quality=bool(sk.get("alt_quality", False)),
        )
        for sk in data.get("skills", ())
    )
    t_str = lambda k: tuple(str(n) for n in data.get(k, ()))
    jws = {str(sid): se.deserialize_jewel(jd) for sid, jd in (data.get("jewels") or {}).items()}
    its = {str(sl): deserialize_literal_item(itd) for sl, itd in (data.get("items") or {}).items()}
    an = str(data["anoint_node"]) if data.get("anoint_node") is not None else None
    tm = {str(k): str(v) for k, v in (data.get("travel_map") or {}).items()}
    return sim.BuildState(
        spec,
        spec.stage(int(data["stage_num"])),
        str(data.get("ascendancy_id", "")),
        t_str("asc_nodes"),
        t_str("shared_nodes"),
        t_str("ws1_nodes"),
        t_str("ws2_nodes"),
        t_str("ws3_nodes"),
        tm,
        t_str("disconnected_nodes"),
        an,
        jws,
        its,
        sks_t,
        c_obj,
        dict(data.get("asc_choices") or {}),
    )


def _serialize_optimality_audit(a: ep.StageOptimalityAudit | None) -> dict[str, Any] | None:
    if a is None:
        return None
    d = asdict(a)
    d["improving_passive_swaps"] = [[str(u), str(v), float(dv)] for u, v, dv in a.improving_passive_swaps]
    d["improving_support_swaps"] = [[str(sk), list(cs), float(dv)] for sk, cs, dv in a.improving_support_swaps]
    d["improving_discrete_swaps"] = [[str(k), v, float(dv)] for k, v, dv in a.improving_discrete_swaps]
    d["is_provably_local_optimum"] = bool(a.is_provably_local_optimum)
    return d


def _deserialize_optimality_audit(d: Mapping[str, Any] | None) -> ep.StageOptimalityAudit | None:
    if not isinstance(d, Mapping):
        return None
    p_sw = [(str(x[0]), str(x[1]), float(x[2])) for x in d.get("improving_passive_swaps", ())]
    s_sw = [(str(x[0]), tuple(str(s) for s in x[1]), float(x[2])) for x in d.get("improving_support_swaps", ())]
    d_sw = [(str(x[0]), x[1], float(x[2])) for x in d.get("improving_discrete_swaps", ())]
    c1, c2 = int(d.get("checked_passive_1for1", 0)), int(d.get("checked_support_1swap", 0))
    c3, c4 = int(d.get("checked_support_2swap", 0)), int(d.get("checked_discrete", 0))
    pc, sc_f = bool(d.get("passive_audit_complete", True)), bool(d.get("support_audit_complete", True))
    dc_f = bool(d.get("discrete_audit_complete", True))
    lk_cnt = int(d.get("locked_node_count", 0))
    return ep.StageOptimalityAudit(
        str(d["stage_name"]),
        float(d["baseline_score"]),
        c1,
        c2,
        c3,
        c4,
        p_sw,
        s_sw,
        d_sw,
        passive_audit_complete=pc,
        support_audit_complete=sc_f,
        locked_node_count=lk_cnt,
        discrete_audit_complete=dc_f,
    )


def _sim_summary_dict(r: sim.SimResult) -> dict[str, Any]:
    rd = lambda ds: {
        "fire": float(ds.net_fire_res_pct),
        "cold": float(ds.net_cold_res_pct),
        "light": float(ds.net_light_res_pct),
        "chaos": float(ds.net_chaos_res_pct),
    }
    sd = bool(r.expedition.self_drain_ok and r.boss.self_drain_ok and r.clear.self_drain_ok)
    return {
        "legal": bool(r.legal),
        "violations": list(r.violations),
        "objective": float(r.objective),
        "pob_ehp_est": float(r.pob_ehp_est),
        "boss_dps": float(r.boss.dps),
        "clear_dps": float(r.clear.dps),
        "expedition_dps": float(r.expedition.dps),
        "boss_mana_ok": bool(r.boss.mana_ok),
        "boss_life_ok": bool(r.boss.life_ok),
        "clear_mana_ok": bool(r.clear.mana_ok),
        "clear_life_ok": bool(r.clear.life_ok),
        "self_drain_ok": sd,
        "spirit_ws1_used": float(r.spirit_ledger.total_reserved),
        "spirit_ws1_cap": float(r.spirit_ledger.total_capacity),
        "spirit_ws2_used": float(r.spirit_ws2.total_reserved),
        "spirit_ws2_cap": float(r.spirit_ws2.total_capacity),
        "skill_slots_used": int(r.skill_slots_used),
        "skill_slots_max": int(r.skill_slots_max),
        "ws1_res": rd(r.defense_ws1),
        "ws2_res": rd(r.defense_ws2),
        "fun_score": float(getattr(r, "fun_score", 0.0) or 0.0),
        "fun_criteria_met": int(getattr(r, "fun_criteria_met", 0) or 0),
        "flashy_score": float(getattr(r, "flashy_score", 0.0) or 0.0),
        "flashy_effects": list(getattr(r, "flashy_effects", ()) or ()),
    }


@dataclass
class UnifiedStageResult:
    """Optimized state, exact simulator output, and local-optimality certification for one stage."""

    stage_num: int
    stage_name: str
    state: sim.BuildState
    sim: sim.SimResult
    optimality_audit: ep.StageOptimalityAudit | None = None
    search_metadata: dict[str, Any] = field(default_factory=dict)
    pob_ehp_ws1: float | None = None
    pob_ehp_ws2: float | None = None
    pob2_version: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage_num": int(self.stage_num),
            "stage_name": self.stage_name,
            "state": serialize_build_state(self.state),
            "sim_summary": _sim_summary_dict(self.sim),
            "optimality_audit": _serialize_optimality_audit(self.optimality_audit),
            "search_metadata": dict(self.search_metadata),
            "pob_ehp_ws1": float(self.pob_ehp_ws1) if self.pob_ehp_ws1 is not None else None,
            "pob_ehp_ws2": float(self.pob_ehp_ws2) if self.pob_ehp_ws2 is not None else None,
            "pob2_version": self.pob2_version,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], spec: BuildSpec) -> UnifiedStageResult:
        st = deserialize_build_state(data["state"], spec)
        w1 = float(data["pob_ehp_ws1"]) if data.get("pob_ehp_ws1") is not None else None
        w2 = float(data["pob_ehp_ws2"]) if data.get("pob_ehp_ws2") is not None else None
        ver = str(data["pob2_version"]) if data.get("pob2_version") is not None else None
        return cls(
            int(data["stage_num"]),
            str(data["stage_name"]),
            st,
            sim.evaluate_build_state(st),
            _deserialize_optimality_audit(data.get("optimality_audit")),
            dict(data.get("search_metadata") or {}),
            w1,
            w2,
            ver,
        )


def _deserialize_stage_spec(d: Mapping[str, Any]) -> StageSpec:
    bc = float(d["budget_cap_div"]) if d.get("budget_cap_div") is not None else None
    mr = int(d["max_respec_from_prev"]) if d.get("max_respec_from_prev") is not None else None
    tp = float(d["target_pob_ehp"]) if d.get("target_pob_ehp") is not None else None
    return StageSpec(
        int(d["stage_num"]),
        str(d["name"]),
        str(d["tier"]),  # type: ignore[arg-type]
        int(d["char_lv"]),
        int(d["passive_budget"]),  # type: ignore[arg-type]
        int(d["asc_pts"]),
        int(d["ilvl_cap"]),
        int(d["max_support_tier"]),
        bool(d["allow_lineage"]),
        int(d["max_links"]),
        bc,
        bool(d["require_ele_res_cap"]),
        float(d["min_pob_ehp"]),
        mr,
        target_pob_ehp=tp,
        min_fun_criteria=int(d.get("min_fun_criteria", 0) or 0),
        require_full_runes=bool(d.get("require_full_runes", False)),
        min_item_rarity=float(d.get("min_item_rarity", 0.0) or 0.0),
        allowed_clear_skills=tuple(str(x) for x in (d.get("allowed_clear_skills") or ())),
        banned_clear_skills=tuple(str(x) for x in (d.get("banned_clear_skills") or ())),
        allowed_boss_skills=tuple(str(x) for x in (d.get("allowed_boss_skills") or ())),
        banned_boss_skills=tuple(str(x) for x in (d.get("banned_boss_skills") or ())),
    )


@dataclass
class UnifiedBuildResults:
    """Complete multi-stage optimization output for any ``BuildSpec`` with lossless JSON serialization."""

    spec: BuildSpec
    stages: dict[int, UnifiedStageResult]
    config_summary: dict[str, Any] = field(default_factory=dict)
    pob_ehp_verification: dict[str, Any] | None = None

    def ordered_stages(self) -> list[UnifiedStageResult]:
        return [self.stages[k] for k in sorted(self.stages)]

    def stage(self, key: int | str) -> UnifiedStageResult:
        return self.stages[key] if isinstance(key, int) else self.stages[self.spec.stage(key).stage_num]

    def to_dict(self) -> dict[str, Any]:
        sp = self.spec
        pob_v = copy.deepcopy(self.pob_ehp_verification) if self.pob_ehp_verification is not None else None
        return {
            "schema_version": "unified_wave2_v2",
            "build_id": sp.build_id,
            "display_name": sp.display_name,
            "class_name": sp.class_name,
            "tree_root": sp.tree_root,
            "allowed_ascendancies": list(sp.allowed_ascendancies),
            "allowed_weapon_classes": list(sp.allowed_weapon_classes),
            "dual_wield_allowed": bool(sp.dual_wield_allowed),
            "default_armour_archetypes": list(sp.default_armour_archetypes),
            "locale": sp.locale,
            "export_locale": sp.locale,
            "results_path": _serialize_repo_path(sp.results_path),
            "export_dir": _serialize_repo_path(sp.build_dir),
            "build_dir": _serialize_repo_path(sp.build_dir),
            "stage_specs": [asdict(st) for st in sp.stages],
            "config_summary": dict(self.config_summary),
            "pob_ehp_verification": pob_v,
            "stages": {str(k): self.stages[k].to_dict() for k in sorted(self.stages)},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], spec: BuildSpec | None = None) -> UnifiedBuildResults:
        if spec is None:
            bid, raw_st = str(data["build_id"]), data.get("stage_specs")
            try:
                base_spec = get_build_spec(bid)
            except KeyError:
                base_spec = None
            if base_spec is not None and not raw_st and "results_path" not in data:
                spec = base_spec
            else:
                from sebbuild_poe2.unified.specs import DEFAULT_STAGES, make_custom_build_spec

                c_st = (
                    tuple(_deserialize_stage_spec(sd) for sd in raw_st)
                    if (isinstance(raw_st, Sequence) and raw_st)
                    else DEFAULT_STAGES
                )
                bdir = data.get("export_dir") or data.get("build_dir")
                kw = {
                    "build_id": bid,
                    "display_name": str(data.get("display_name", bid)),
                    "class_name": str(data["class_name"]),
                    "allowed_ascendancies": tuple(str(a) for a in data.get("allowed_ascendancies", ())),
                    "allowed_weapon_classes": tuple(str(w) for w in data.get("allowed_weapon_classes", ())),
                    "dual_wield_allowed": bool(data.get("dual_wield_allowed", True)),
                    "default_armour_archetypes": tuple(
                        str(a) for a in data.get("default_armour_archetypes", ("ar", "ev", "es"))
                    ),
                    "locale": str(data.get("export_locale") or data.get("locale") or "en"),
                    "tree_root": str(data["tree_root"]) if data.get("tree_root") else None,
                    "stages": c_st,
                    "results_path": _deserialize_repo_path(data.get("results_path")),
                    "build_dir": _deserialize_repo_path(bdir),
                }
                spec = make_custom_build_spec(**kw)  # type: ignore[arg-type]
        parsed = {int(k): UnifiedStageResult.from_dict(v, spec) for k, v in (data.get("stages") or {}).items()}
        pob_v = (
            copy.deepcopy(data.get("pob_ehp_verification")) if data.get("pob_ehp_verification") is not None else None
        )
        return cls(spec, parsed, dict(data.get("config_summary") or {}), pob_v)

    def save_json(self, path: Path | str) -> Path:
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")
        return dest

    @classmethod
    def load_json(cls, path: Path | str, spec: BuildSpec | None = None) -> UnifiedBuildResults:
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")), spec=spec)


# ===========================================================================
# 2. Priority-1 Tree, Archetype, Ascendancy & Travel Planning Helpers
# ===========================================================================


def ws_point_cap_for_stage(stage: StageSpec, asc_nodes: Iterable[str] = ()) -> int:
    """Return Priority-1 PoE2 1.0 Weapon Set specialisation point cap for ``stage`` + ``Manifold Master``."""
    base = CAMPAIGN_WS_BOOK_CAPS[stage.act_num] if stage.act_num is not None else 24
    return base + (6 if sim.NODE_MANIFOLD_MASTER in {str(n) for n in asc_nodes} else 0)


def _active_skill_tags(skills: Sequence[sim.EquippedSkill]) -> dict[str, bool]:
    flags = dict.fromkeys(_toks("parry projectile minion totem trap_mine grenade spell warcry"), False)
    for eq in skills:
        if not eq.enabled:
            continue
        sp, meta = cat.load_skill_spec(eq.name), gm.get_gem_meta(eq.name)
        tl = {t.lower() for t in (*meta.tags, *meta.skill_types)}
        flags["parry"] |= "parry" in eq.name.lower() or sp.is_parry_opener
        flags["projectile"] |= sp.is_projectile
        flags["spell"] |= sp.is_spell
        flags["warcry"] |= sp.is_warcry
        flags["minion"] |= "minion" in tl
        flags["totem"] |= "totem" in tl
        flags["trap_mine"] |= "trap" in tl or "mine" in tl
        flags["grenade"] |= "grenade" in tl or "grenade" in eq.name.lower()
    return flags


def dead_archetype_node_ids(
    spec: BuildSpec, skills: Sequence[sim.EquippedSkill], *, items: Mapping[str, im.LiteralItem] | None = None
) -> frozenset[str]:
    """Return regular passive node IDs whose stats are 100% dead/mismatched for ``spec``, ``skills``, and ``items``."""
    eff_nodes = sim._cached_tree_graph(spec.class_name, "", spec.tree_root).eff_nodes
    flags = _active_skill_tags(skills)
    # Actual equipped weapon classes take priority over declarative spec permissions (fallback only if none).
    eq_classes: set[str] = set()
    if items:
        for sl in ("Weapon1", "Weapon2", "Offhand1", "Offhand2", "Weapon3", "Offhand3"):
            if (it := items.get(sl)) is not None:
                try:
                    cls = cat.get_base_def(it.base_name).item_class
                except KeyError:
                    continue
                if cls in im.WEAPON_CLASSES:
                    eq_classes.add(cls)
    wc_source = eq_classes if eq_classes else set(spec.allowed_weapon_classes)
    al = {w.lower() for w in wc_source}
    w_has = {
        "with bows": any("bow" in w and "crossbow" not in w for w in al),
        "crossbow": any("crossbow" in w for w in al),
        "with maces": any("mace" in w for w in al),
        "with axes": any("axe" in w for w in al),
        "with spears": any("spear" in w for w in al),
        "with quarterstaves": any("quartersta" in w for w in al),
        "with claws": any("claw" in w for w in al),
        "with flails": any("flail" in w for w in al),
        "with wands": any("wand" in w for w in al),
        "with daggers": any("dagger" in w for w in al),
        "with swords": any("sword" in w for w in al),
    }
    has_2h = bool(wc_source & _TWO_HAND_CLASSES)
    if items and eq_classes:
        has_dw = any(
            (o := items.get(sl)) is not None and cat.get_base_def(o.base_name).item_class in im.WEAPON_CLASSES
            for sl in ("Offhand1", "Offhand2")
        )
    else:
        has_dw = bool(spec.dual_wield_allowed) and not has_2h
    has_1h = any(c in im.WEAPON_CLASSES and c not in _TWO_HAND_CLASSES for c in wc_source)

    def _dead_line(line: str) -> bool:
        low = re.sub(r"\[(?:[^|\]]*\|)?([^\]]+)\]", r"\1", line).lower().replace("-", " ")
        if any(k in low for k in ("parry", "parried", "buckler")) and not flags["parry"]:
            return True
        if any(k in low for k in ("warcry", "warcries", "exerted")) and not flags["warcry"]:
            return True
        if any(k in low for k in ("dual wield", "off hand")) and not has_dw:
            return True
        if ("one handed" in low and not has_1h) or ("two handed" in low and not has_2h):
            return True
        if ("minion" in low and not flags["minion"]) or ("totem" in low and not flags["totem"]):
            return True
        if ("trap" in low or "mine" in low) and "determine" not in low and not flags["trap_mine"]:
            return True
        if "grenade" in low and not flags.get("grenade", False):
            return True
        if ("crossbow" in low or "bolt" in low or "ammunition" in low) and not w_has["crossbow"]:
            return True
        if "projectile" in low and not (flags["projectile"] or w_has["with bows"] or w_has["crossbow"]):
            return True
        if any(tok in low and not ok for tok, ok in w_has.items()):
            return True
        if "mace slam" in low and not w_has["with maces"]:
            return True
        return ("spell damage" in low or "cast speed" in low) and not flags["spell"]

    dead: set[str] = set()
    for nid, nd in eff_nodes.items():
        if not isinstance(nd, Mapping) or nd.get("ascendancyId") or nd.get("classStartIndex") is not None:
            continue
        if nd.get("isGenericAttribute") or nd.get("isJewelSocket"):
            continue
        stats = [str(s) for s in (nd.get("stats") or ()) if str(s).strip()]
        if stats and all(_dead_line(s) for s in stats):
            dead.add(str(nid))
    return frozenset(dead)


def _granted_skill_is_modeled(skill_name: str) -> bool:
    try:
        cat.load_skill_spec(skill_name)
        return True
    except (KeyError, ValueError, FileNotFoundError):
        return False


def _node_grants_only_unmodeled_skills(nid: str) -> bool:
    granted = _asc_node_granted_skills((str(nid),))
    return bool(granted) and not any(_granted_skill_is_modeled(g) for g in granted)


def dead_ascendancy_node_ids(
    asc_nodes: Iterable[str],
    skills: Sequence[sim.EquippedSkill],
    items: Mapping[str, im.LiteralItem],
) -> frozenset[str]:
    """Return allocated ascendancy notables whose prerequisite mechanic is absent from ``skills``/``items``."""
    raw = tg.load_raw_tree()["nodes"]
    an_set = {str(n) for n in asc_nodes}
    en_skills = [eq for eq in skills if eq.enabled]
    en_names = {eq.name for eq in en_skills}
    en_sups = {sn for eq in en_skills for sn in eq.supports}
    has_meta = any(cat.load_skill_spec(eq.name).is_meta for eq in en_skills)
    has_glory = any(cat.load_skill_spec(eq.name).glory_cost > 0.0 or eq.role == "banner" for eq in en_skills)
    has_remnant = bool(en_names & {"Into the Breach", "Mana Remnants", "Grim Feast", "Life Remnants"})
    all_b = cat.all_base_items()
    has_shield = any(
        (bd := all_b.get(it.base_name)) is not None and bd.item_class in ("Shields", "Bucklers")
        for it in items.values()
    )
    has_freeze_consume = any(cat.get_support_effect(sn).biting_frost_consume_more > 1.0 for sn in en_sups)
    has_chaos_dmg = (
        any(
            float(it.computed_global.get("ele_to_chaos_100", 0.0) or 0.0) > 0.0
            or float(it.computed_global.get("extra_chaos", 0.0) or 0.0) > 0.0
            or float(it.computed_global.get("extra_chaos_all", 0.0) or 0.0) > 0.0
            or float(it.computed_local.get("chaos_max", 0.0) or 0.0) > 0.0
            or float(it.computed_global.get("glob_chaos_max", 0.0) or 0.0) > 0.0
            for it in items.values()
        )
        or any(cat.get_support_effect(sn).gain_extra_chaos > 0.0 for sn in en_sups)
        or bool(en_names & {"Into the Breach", "Archon of Chayula", "Blade of Night"})
        or bool({"50098", "34567"} & an_set)
    )

    dead: set[str] = set()
    for nid in an_set:
        nd = raw.get(nid)
        if not isinstance(nd, Mapping) or not nd.get("isNotable"):
            continue
        nm = str(nd.get("name") or "")
        if nm.startswith("Weapon Mastery:"):
            continue
        if _node_grants_only_unmodeled_skills(nid):
            dead.add(nid)
            continue
        if nid == sim.NODE_THREADS_OF_CHAOS:
            if not has_chaos_dmg:
                dead.add(nid)
            continue
        blob = " ".join(str(s) for s in (nd.get("stats") or ())).lower()
        if not blob:
            continue
        is_dead_asc = (
            any(
                tok in blob
                for tok in (
                    "thrown weapon",
                    "redblade-forged",
                    "molten eruptions",
                    "brinerot arc",
                    "conduit of the stormy seas",
                    "tempests",
                    "select a warband",
                    "time with a warband",
                )
            )
            or ("[meta] skills" in blob and not has_meta)
            or ("damage [block|blocked]" in blob and not has_shield)
            or ("require [glory]" in blob and not has_glory)
            or ("[remnant|remnants]" in blob and not has_remnant)
            or ("keeper of the flame" in blob and "18826" not in an_set)
            or ("[freeze]" in blob and "[consume|consumed]" in blob and not has_freeze_consume)
        )
        if is_dead_asc:
            dead.add(nid)
    return frozenset(dead)


@functools.lru_cache(maxsize=32)
def _ascendancy_subtrees(asc_id: str, max_pts: int) -> tuple[tuple[str, ...], ...]:
    """Enumerate distinct high-value connected ascendancy subtrees of ``<= max_pts`` paid points.

    Multiple-choice option children are included when the simulator exposes paid-point accounting
    (they apply stats/choices without consuming a normal path slot); legacy sims keep the raw tree.
    """
    if not asc_id or max_pts <= 0:
        return ((),)
    raw = tg.load_raw_tree()["nodes"]
    anodes = {
        str(k): nd for k, nd in raw.items() if isinstance(nd, Mapping) and str(nd.get("ascendancyId") or "") == asc_id
    }
    start = next((k for k, nd in anodes.items() if nd.get("isAscendancyStart")), None)
    if start is None:
        return ((),)
    has_paid = callable(getattr(sim, "paid_ascendancy_point_count", None))
    _DEAD_ASC_STATIC_TOKS = (
        "thrown weapon",
        "redblade-forged",
        "molten eruptions",
        "brinerot arc",
        "conduit of the stormy seas",
        "tempests",
        "select a warband",
        "time with a warband",
    )
    excl = {
        k
        for k, nd in anodes.items()
        if str(nd.get("name") or "").startswith("Weapon Mastery:")
        or bool(nd.get("isMultipleChoiceOption"))
        or (
            nd.get("isNotable")
            and (
                _node_grants_only_unmodeled_skills(k)
                or any(
                    tok in " ".join(str(s) for s in (nd.get("stats") or ())).lower() for tok in _DEAD_ASC_STATIC_TOKS
                )
            )
        )
    }
    adj: dict[str, list[str]] = {k: [] for k in anodes if k not in excl}
    for k, nd in anodes.items():
        if k in excl:
            continue
        nbs = (*(nd.get("in") or ()), *(nd.get("out") or ()))
        adj[k] = _sorted_nodes({str(nb) for nb in nbs if str(nb) in adj and str(nb) != k})
    prev: dict[str, str | None] = {start: None}
    dq: deque[str] = deque([start])
    while dq:
        u = dq.popleft()
        for nb in adj.get(u, ()):
            if nb not in prev:
                prev[nb] = u
                dq.append(nb)

    def _paid(nodes: Iterable[str]) -> int:
        return _paid_asc_count(nodes)

    paths: list[tuple[str, ...]] = []
    for k, nd in anodes.items():
        if k in excl or k == start or k not in prev or not nd.get("isNotable"):
            continue
        p, cur = [], k
        while cur is not None and cur != start:
            p.append(cur)
            cur = prev[cur]
        p.reverse()
        if _paid(p) <= max_pts:
            paths.append(tuple(p))
    paths.sort(key=lambda p: (_paid(p), len(p), p))
    paths = paths[: max(32, max_pts * 8)]

    seen: set[frozenset[str]] = set()
    raw_sets: list[frozenset[str]] = []
    max_raw = 160

    def _record(chosen: frozenset[str]) -> None:
        if chosen and chosen not in seen:
            seen.add(chosen)
            raw_sets.append(chosen)

    def _dfs(chosen: frozenset[str], idx: int) -> None:
        if len(raw_sets) >= max_raw:
            return
        used = _paid(chosen)
        if used >= max_pts:
            _record(chosen)
            return
        progressed = False
        for j in range(idx, len(paths)):
            u = chosen | frozenset(paths[j])
            if len(u) == len(chosen) or len(u) > max_pts * 2 + 6:
                continue
            if _paid(u) <= max_pts:
                progressed = True
                _dfs(u, j + 1)
                if len(raw_sets) >= max_raw:
                    return
        if not progressed and chosen:
            cs = set(chosen)
            for _ in range(max_pts * 2):
                if _paid(cs) >= max_pts:
                    break
                fr = [
                    nb
                    for u in (cs | {start})
                    for nb in adj.get(u, ())
                    if nb not in cs and nb != start and not anodes.get(nb, {}).get("isMultipleChoiceOption")
                ]
                if not fr:
                    break
                fr.sort(key=lambda x: (0 if anodes[x].get("isNotable") else 1, _node_sort_key(x), x))
                added = False
                for pick in fr:
                    if _paid(cs | {pick}) <= max_pts:
                        cs.add(pick)
                        added = True
                        break
                if not added:
                    break
            if cs and _paid(cs) > 0:
                _record(frozenset(cs))

    _dfs(frozenset(), 0)
    if not raw_sets:
        return ((),)

    def _option_variants(chosen: frozenset[str]) -> list[tuple[str, ...]]:
        if not has_paid:
            return [tuple(_sorted_nodes(chosen))]
        base_chosen = set(chosen)
        choice_lists: list[list[str]] = []
        for n in _sorted_nodes(base_chosen):
            opts = _asc_node_multiple_choice_options(n)
            if not opts:
                continue
            # Strip any pre-existing MC options of parent `n` and emit strictly ONE sibling per variant.
            base_chosen.difference_update(opts)
            choice_lists.append(list(opts))
        if not choice_lists:
            return [tuple(_sorted_nodes(base_chosen))]
        combos: list[list[str]] = [[]]
        for opts in choice_lists:
            combos = [base + [opt] for base in combos for opt in opts[:6]]
            if len(combos) > 32:
                combos = combos[:32]
                break
        out_c: list[tuple[str, ...]] = []
        for extra in combos:
            cand = tuple(_sorted_nodes(base_chosen | set(extra)))
            if _paid(cand) <= max_pts:
                out_c.append(cand)
        return out_c

    out: list[tuple[str, ...]] = []
    for cs in raw_sets:
        out.extend(_option_variants(cs))
    out = sorted(
        set(out),
        key=lambda t: (
            -_paid(t),
            -sum(1 for n in t if anodes.get(n, {}).get("isNotable")),
            -sum(1 for n in t if not anodes.get(n, {}).get("isMultipleChoiceOption")),
            -len(t),
            t,
        ),
    )[:128]
    return tuple(out) or ((),)


def _manifold_weapon_masteries() -> tuple[str, ...]:
    raw = tg.load_raw_tree()["nodes"]
    out = raw.get(sim.NODE_MANIFOLD_MASTER, {}).get("out") or ()
    return tuple(str(n) for n in out if str(raw.get(str(n), {}).get("name") or "").startswith("Weapon Mastery:"))


def _asc_node_granted_skills(asc_nodes: Iterable[str], variant_effects: Mapping[str, int] | None = None) -> set[str]:
    """Return ascendancy-granted skill names selected by ``asc_nodes`` and optional variant effects."""
    raw, out = tg.load_raw_tree()["nodes"], set()
    vmap = {str(k): int(v) for k, v in (variant_effects or {}).items()}
    for nid in asc_nodes:
        sid = str(nid)
        nd = raw.get(sid)
        if not isinstance(nd, Mapping):
            continue
        for ln in nd.get("stats") or ():
            if "Grants Skill:" in str(ln):
                after = str(ln).split("Grants Skill:", 1)[1].strip()
                if "<underline>" in after:
                    after = after.split("</underline>", 1)[0].replace("<underline>", "")
                if "{" in after and "}" in after:
                    after = after.split("{", 1)[1].split("}", 1)[0].strip()
                if after:
                    out.add(after)
        if isinstance(gs := nd.get("grantedSkill"), Mapping):
            nm = str(gs.get("baseType") or gs.get("typeLine") or gs.get("name") or "").strip()
            if nm:
                out.add(nm)
        opts = _asc_node_variant_options(sid)
        if opts:
            chosen = vmap.get(sid)
            selected = [x for x in opts if x[0] == chosen] if chosen is not None else list(opts)
            for _, ve in selected:
                nm = _variant_skill_name(ve)
                if nm:
                    out.add(nm)
    return out


def _asc_variant_choice_map(
    asc_nodes: Iterable[str], variant_effects: Mapping[str, int] | None = None
) -> dict[str, Any]:
    """Build best-effort ``asc_choices`` entries for selected variant/multi-choice ascendancy notables.

    Writes both the human-readable ``"<name> (<id>)"`` key and raw ``"<id>"`` effect/number key so sims
    using either convention observe the selected choice (unknown keys are ignored safely).
    """
    raw, out = tg.load_raw_tree()["nodes"], {}
    vmap = {str(k): int(v) for k, v in (variant_effects or {}).items()}
    for nid in asc_nodes:
        sid = str(nid)
        nd = raw.get(sid)
        if not isinstance(nd, Mapping):
            continue
        opts = _asc_node_variant_options(sid)
        if opts:
            chosen = vmap.get(sid)
            selected = [x for x in opts if x[0] == chosen] if chosen is not None else [opts[0]]
            eff, ve = selected[0]
            skill = _variant_skill_name(ve)
            label = f"{skill} ({eff})" if skill else f"Effect {eff}"
            out[_asc_choice_key(sid, str(nd.get("name") or ""))] = label
            out[sid] = eff
        if nd.get("isMultipleChoice"):
            opt_ids = _asc_node_multiple_choice_options(sid)
            asc_set = {str(x) for x in asc_nodes}
            matched_opts = [o for o in opt_ids if o in asc_set]
            if len(matched_opts) > 1:
                raise ValueError(
                    f"Multiple mutually exclusive options allocated under ascendancy parent {sid}: {matched_opts}"
                )
            chosen_opt = matched_opts[0] if matched_opts else None
            if chosen_opt is not None:
                onm = str(raw.get(chosen_opt, {}).get("name") or chosen_opt)
                out[_asc_choice_key(sid, str(nd.get("name") or ""))] = onm
                out[sid] = chosen_opt
    return out


def _asc_variant_states(
    asc_nodes: Iterable[str], *, max_states: int = 12
) -> list[tuple[dict[str, int], dict[str, Any]]]:
    """Enumerate variant-effect selections for selected ascendancy nodes (capped deterministically)."""
    nodes = tuple(str(n) for n in asc_nodes)
    variant_nodes = [n for n in nodes if _asc_node_variant_options(n)]
    if not variant_nodes:
        return [({}, _asc_variant_choice_map(nodes))]
    combos: list[dict[str, int]] = [{}]
    for nid in variant_nodes:
        opts = _asc_node_variant_options(nid)
        nxt: list[dict[str, int]] = []
        for base in combos:
            for eff, _ in opts:
                if len(nxt) >= max_states:
                    break
                nxt.append({**base, nid: eff})
            if len(nxt) >= max_states:
                break
        combos = nxt
    return [(cm, _asc_variant_choice_map(nodes, cm)) for cm in combos]


_TREE_PROF_FLAGS = _toks(
    "uses_attacks uses_projectiles uses_aoe uses_strikes uses_marks uses_banners uses_heralds "
    "uses_channelling uses_rage uses_bleed uses_impale uses_freeze_chill uses_shock uses_ignite "
    "uses_glory uses_armour uses_evasion uses_es uses_deflection "
    "uses_darkness uses_shades uses_stealth uses_ambush uses_empowered uses_frenzy_charges "
    "uses_power_charges uses_endurance_charges uses_wither uses_remnants uses_archon"
)


@functools.lru_cache(maxsize=128)
def _preparsed_tree_node_stats(
    class_name: str,
    ascendancy_id: str,
    tree_root: str,
    build_id: str,
    allowed_weapons: tuple[str, ...],
    is_dual_wield: bool = False,
    uses_warcry: bool = True,
) -> tuple[tg.TreeGraph, dict[str, dict[str, float]]]:
    """Pre-parse all reachable regular nodes for ``TreeGraph`` once per ``(class, asc, weapons, dw, warcry)``."""
    graph = tg.TreeGraph(class_name=class_name, ascendancy_id=ascendancy_id, roots=[tree_root])
    wtypes: set[str] = {"melee"} | ({"dual_wield"} if is_dual_wield else set())
    w_rules = (
        ("dagger", ("dagger",)),
        ("two hand sword", ("sword", "two_hand", "two_hand_sword")),
        ("one hand sword", ("sword", "one_hand", "one_hand_sword")),
        ("quartersta", ("quarterstaff",)),
        ("mace", ("mace",)),
        ("axe", ("axe",)),
    )
    for wc in allowed_weapons:
        low = wc.lower()
        for needle, tags in w_rules:
            if needle in low:
                wtypes.update(tags)
        if "bow" in low and "crossbow" not in low:
            wtypes.add("bow")
    f_kw = dict.fromkeys(_TREE_PROF_FLAGS, True)
    prof = tp.BuildArchetypeProfile(build_id, frozenset(wtypes), uses_spells=False, uses_warcry=uses_warcry, **f_kw)
    node_stats: dict[str, dict[str, float]] = {}
    for nid, nd in graph.eff_nodes.items():
        pns = tp.parse_single_node(str(nid), nd, prof)
        d: dict[str, float] = {}
        psb.project_parsed_node_buckets(pns, d)
        for fk, fv in pns.flat_stats.items():
            if not fk.startswith("downside_") and fk not in d:
                d[fk] = float(fv)
        node_stats[str(nid)] = d
    return graph, node_stats


def _bar_entries(skills: Sequence[sim.EquippedSkill]) -> list[gm.SkillBarEntry]:
    return [
        gm.SkillBarEntry(
            e.name,
            e.supports,
            max(cat.load_skill_spec(e.name).min_level, min(21, e.gem_lv)),
            e.quality,
            e.enabled,
            e.is_ascendancy_granted,
            e.weapon_sets,
        )
        for e in skills
    ]


def _calc_required_attrs(state: sim.BuildState) -> tuple[int, int, int]:
    """Compute maximum (req_str, req_dex, req_int) across all active weapon sets of ``state``."""
    entries, req_s, req_d, req_i = _bar_entries(state.skills), 0, 0, 0
    has3 = "Weapon3" in state.items or "Offhand3" in state.items or bool(state.ws3_nodes)
    ws_ids: list[Literal[1, 2, 3]] = [1, 2, 3] if has3 else [1, 2]
    for wn in ws_ids:
        wst = sim.resolve_character_stats(state, weapon_set=wn)
        g_r = gm.calc_global_support_reqs(entries, weapon_set=wn)
        p_r = gm.calc_per_skill_support_reqs(entries, state.stage.char_lv, weapon_set=wn)
        req_s = max(req_s, g_r[0], p_r[0], wst.loadout.req_str)
        req_d = max(req_d, g_r[1], p_r[1], wst.loadout.req_dex)
        req_i = max(req_i, g_r[2], p_r[2], wst.loadout.req_int)
    return int(req_s), int(req_d), int(req_i)


def _remaining_travel_flips(prev_result: UnifiedStageResult | None, state: sim.BuildState) -> int | None:
    cap = state.stage.max_respec_from_prev
    if prev_result is None or cap is None:
        return None
    if cap <= 0:
        return 0
    all_cur = (
        set(state.shared_nodes)
        | set(state.ws1_nodes)
        | set(state.ws2_nodes)
        | set(state.ws3_nodes)
        | set(state.disconnected_nodes)
    )
    base = copy.copy(state)
    base.travel_map = {k: v for k, v in prev_result.state.travel_map.items() if k in all_cur}
    return max(0, int(cap) - _total_stage_respec(prev_result.state, base))


_TRAVEL_PLAN_CACHE_MAXSIZE = 16384
_TRAVEL_PLAN_CACHE: OrderedDict[tuple[Any, ...], dict[str, str]] = OrderedDict()


def _item_content_key(it: im.LiteralItem) -> tuple[Any, ...]:
    return (
        it.slot,
        it.rarity,
        it.name,
        it.base_name,
        it.ilvl,
        it.quality,
        it.req_lv,
        it.req_str,
        it.req_dex,
        it.req_int,
        it.anoint_node,
        it.anoint_name,
        bool(getattr(it, "corrupted", False)),
        bool(getattr(it, "is_corrupted", False)),
        bool(getattr(it, "is_sanctified", False)),
        tuple(getattr(it, "corrupted_implicit_lines", ()) or ()),
        tuple(it.augments),
        tuple(
            (
                a.table,
                a.mod_name,
                a.affix_tier,
                a.gen,
                a.level,
                a.text,
                tuple(round(float(v), 5) for v in a.values),
                tuple(a.families),
                bool(getattr(a, "is_desecrated", False)),
                bool(getattr(a, "is_essence", False)),
            )
            for a in it.affixes
        ),
        tuple(it.unique_lines),
        tuple(sorted((str(k), round(float(v), 5)) for k, v in it.computed_local.items())),
        tuple(sorted((str(k), round(float(v), 5)) for k, v in it.computed_global.items())),
        it.implicit_lines_override,
        tuple(sorted((str(k), round(float(v), 5)) for k, v in it.implicit_effects_override.items()))
        if it.implicit_effects_override is not None
        else None,
    )


def _state_content_key(state: sim.BuildState, *, include_travel_map: bool = True) -> tuple[Any, ...]:
    cc = state.campaign_choices
    return (
        state.spec.build_id,
        state.spec.class_name,
        state.spec.tree_root,
        tuple(state.spec.allowed_weapon_classes),
        state.stage.stage_num,
        state.stage.char_lv,
        state.stage.tier,
        str(state.ascendancy_id),
        tuple(str(n) for n in state.asc_nodes),
        tuple(str(n) for n in state.shared_nodes),
        tuple(str(n) for n in state.ws1_nodes),
        tuple(str(n) for n in state.ws2_nodes),
        tuple(str(n) for n in state.ws3_nodes),
        tuple(str(n) for n in state.disconnected_nodes),
        tuple(sorted((str(k), str(v)) for k, v in state.travel_map.items())) if include_travel_map else (),
        state.anoint_node,
        tuple(
            (
                eq.name,
                tuple(eq.supports),
                eq.gem_lv,
                eq.quality,
                tuple(sorted(eq.weapon_sets)),
                eq.role,
                eq.enabled,
                eq.is_ascendancy_granted,
                bool(eq.primed),
                round(float(eq.channel_s), 5),
                round(float(eq.distance_m), 5),
                bool(getattr(eq, "corrupted", False)),
            )
            for eq in state.skills
        ),
        tuple(sorted((sl, _item_content_key(it)) for sl, it in state.items.items())),
        tuple(sorted((str(sid), repr(jw)) for sid, jw in state.jewels.items())),
        tuple(sorted(asdict(cc).items())),
        tuple(sorted((str(k), repr(v)) for k, v in state.asc_choices.items())),
    )


def _plan_travel_map_for_state(
    state: sim.BuildState,
    *,
    prev_travel_map: Mapping[str, str] | None = None,
    lock_prev_travel: bool = False,
    max_travel_flips: int | None = None,
    attr_safety_margin: int = 10,
    use_progression_planner: bool = False,
) -> dict[str, str]:
    """Plan optimal travel STR/DEX/INT node choices (memoized per content-identical state)."""
    has_prev = bool(prev_travel_map) and (lock_prev_travel or max_travel_flips is not None)
    ptm_key = tuple(sorted((str(k), str(v)) for k, v in prev_travel_map.items())) if has_prev else ()
    key = (
        _state_content_key(state, include_travel_map=False),
        bool(lock_prev_travel),
        max_travel_flips,
        int(attr_safety_margin),
        bool(use_progression_planner),
        ptm_key,
    )
    if key in _TRAVEL_PLAN_CACHE:
        _TRAVEL_PLAN_CACHE.move_to_end(key)
        return dict(_TRAVEL_PLAN_CACHE[key])
    out = _plan_travel_map_compute(
        state,
        prev_travel_map=prev_travel_map,
        lock_prev_travel=lock_prev_travel,
        max_travel_flips=max_travel_flips,
        attr_safety_margin=attr_safety_margin,
        use_progression_planner=use_progression_planner,
    )
    _TRAVEL_PLAN_CACHE[key] = dict(out)
    _TRAVEL_PLAN_CACHE.move_to_end(key)
    while len(_TRAVEL_PLAN_CACHE) > _TRAVEL_PLAN_CACHE_MAXSIZE:
        _TRAVEL_PLAN_CACHE.popitem(last=False)
    return out


def _plan_travel_map_compute(
    state: sim.BuildState,
    *,
    prev_travel_map: Mapping[str, str] | None = None,
    lock_prev_travel: bool = False,
    max_travel_flips: int | None = None,
    attr_safety_margin: int = 10,
    use_progression_planner: bool = False,
) -> dict[str, str]:
    """Plan optimal travel STR/DEX/INT node choices (fast inner mode or full ``core.progression`` finalization)."""
    raw_nodes = tg.load_raw_tree()["nodes"]
    all_nodes = _sorted_nodes((*state.shared_nodes, *state.ws1_nodes, *state.ws2_nodes, *state.ws3_nodes))
    travel_ids = [n for n in all_nodes if raw_nodes.get(n, {}).get("isGenericAttribute")]
    if not travel_ids:
        return {}

    hard_s, hard_d, hard_i = _calc_required_attrs(state)
    req_s, req_d, req_i = hard_s, hard_d, hard_i
    if state.stage.tier in ("early", "mid") and state.skills:
        t_lv = 17 if state.stage.tier == "early" else 19
        t_ent = []
        for eq in state.skills:
            if eq.enabled and eq.role in ("boss", "clear"):
                sp_t = cat.load_skill_spec(eq.name)
                lv_t = max(eq.gem_lv, min(t_lv, _max_gem_lv_for_stage(eq.name, state.stage.char_lv)))
                lv_c = max(sp_t.min_level, min(21, lv_t))
                t_ent.append(
                    gm.SkillBarEntry(
                        eq.name, eq.supports, lv_c, eq.quality, True, eq.is_ascendancy_granted, eq.weapon_sets
                    )
                )
        for wn in (1, 2) if t_ent else ():
            ts, td, ti = gm.calc_per_skill_support_reqs(t_ent, state.stage.char_lv, weapon_set=wn)
            req_s, req_d, req_i = max(req_s, ts), max(req_d, td), max(req_i, ti)

    min_buf, eff_m = (
        (5 if state.stage.is_campaign else 10),
        max(5 if state.stage.is_campaign else 10, int(attr_safety_margin)),
    )
    empty_st = copy.copy(state)
    empty_st.travel_map = dict.fromkeys(travel_ids, "none")
    w1 = sim.resolve_character_stats(empty_st, 1)
    ws2_same = (
        empty_st.ws1_nodes == empty_st.ws2_nodes
        and "Weapon2" not in empty_st.items
        and "Offhand2" not in empty_st.items
        and empty_st.asc_choices.get("ws1_mastery") == empty_st.asc_choices.get("ws2_mastery")
        and sim._has_self_curse_support(empty_st, 1) == sim._has_self_curse_support(empty_st, 2)
        and all(
            (1 in e.weapon_sets) == (2 in e.weapon_sets)
            for e in empty_st.skills
            if e.enabled and (cat.load_skill_spec(e.name).is_persistent or e.role in ("spirit", "herald", "banner"))
        )
    )
    w2 = replace(w1, weapon_set=2) if ws2_same else sim.resolve_character_stats(empty_st, 2)
    fixed = {
        "str": min(w1.strength, w2.strength),
        "dex": min(w1.dexterity, w2.dexterity),
        "int": min(w1.intelligence, w2.intelligence),
    }
    hard_reqs = {"str": hard_s, "dex": hard_d, "int": hard_i}
    reqs = {"str": req_s, "dex": req_d, "int": req_i}
    def_attr: prog.AttrName = "str" if (req_s >= req_d and req_s >= req_i) else ("int" if req_i >= req_d else "dex")
    wl = " ".join(w.lower() for w in state.spec.allowed_weapon_classes)
    floors = {
        "str": req_s + eff_m + (10 if any(k in wl for k in ("sword", "mace", "axe")) else 0),
        "dex": req_d + eff_m + (15 if any(k in wl for k in ("sword", "dagger", "bow")) else 0),
        "int": req_i + eff_m + (15 if "dagger" in wl else 0),
    }

    sname = state.stage.name
    has_prev = bool(prev_travel_map) and (lock_prev_travel or max_travel_flips is not None)
    if has_prev or not use_progression_planner:
        tmap: dict[str, str] = {}
        new_tr: list[str] = []
        for nid in travel_ids:
            if has_prev and prev_travel_map and nid in prev_travel_map:
                tmap[nid] = str(prev_travel_map[nid]).lower()
            else:
                new_tr.append(nid)
        cur = {a: fixed[a] + 5 * sum(1 for v in tmap.values() if v == a) for a in ("str", "dex", "int")}
        for nid in new_tr:
            ph = max(("str", "dex", "int"), key=lambda a: reqs[a] - cur[a])
            ps = max(("str", "dex", "int"), key=lambda a: (reqs[a] + min_buf - cur[a]) if reqs[a] > 0 else -999)
            pb = max(("str", "dex", "int"), key=lambda a: (floors[a] - cur[a], a == def_attr))
            pick = (
                ph
                if reqs[ph] > cur[ph]
                else (
                    ps
                    if (reqs[ps] > 0 and reqs[ps] + min_buf > cur[ps])
                    else (pb if floors[pb] > cur[pb] else def_attr)
                )
            )
            tmap[nid], cur[pick] = pick, cur[pick] + 5
        if not lock_prev_travel and not has_prev:
            tgt_m = {k: (v + min_buf if v > 0 else 0) for k, v in hard_reqs.items()}
            for _ in range(len(travel_ids)):
                na = max(("str", "dex", "int"), key=lambda a: (hard_reqs[a] - cur[a], tgt_m[a] - cur[a]))
                if tgt_m[na] <= cur[na]:
                    break
                nh = hard_reqs[na] > cur[na]
                donor = next(
                    (
                        nid
                        for nid in travel_ids
                        if (oa := tmap[nid]) != na
                        and cur[oa] - 5 >= (hard_reqs[oa] if nh else (hard_reqs[oa] + (1 if hard_reqs[oa] > 0 else 0)))
                    ),
                    None,
                )
                if donor is None:
                    break
                oa = tmap[donor]
                tmap[donor], cur[oa], cur[na] = na, cur[oa] - 5, cur[na] + 5
        if (not lock_prev_travel) and max_travel_flips and prev_travel_map:
            tgt, flips = {k: (v + min_buf if v > 0 else 0) for k, v in hard_reqs.items()}, 0
            while flips < max_travel_flips:
                na = max(("str", "dex", "int"), key=lambda a: (hard_reqs[a] - cur[a], tgt[a] - cur[a]))
                if tgt[na] <= cur[na]:
                    break
                nh, flipped = hard_reqs[na] > cur[na], False
                for nid in travel_ids:
                    if (
                        nid in prev_travel_map
                        and (oa := tmap[nid]) != na
                        and oa == str(prev_travel_map[nid]).lower()
                        and cur[oa] - 5 >= (hard_reqs[oa] if nh else (hard_reqs[oa] + (1 if hard_reqs[oa] > 0 else 0)))
                    ):
                        tmap[nid], cur[oa], cur[na], flips, flipped = na, cur[oa] - 5, cur[na] + 5, flips + 1, True
                        break
                if not flipped:
                    break
        return tmap

    plan = prog.plan_stage_travel_attributes(
        stage_nodes={sname: all_nodes},
        stage_reqs={sname: (req_s, req_d, req_i)},
        travel_node_ids=travel_ids,
        base_attrs=(0, 0, 0),
        stage_fixed_attrs={sname: (fixed["str"], fixed["dex"], fixed["int"])},
        default_attr=def_attr,
        attr_safety_buffer=(eff_m, eff_m, eff_m),
        strict=False,
    )
    return {str(k): str(v) for k, v in plan.travel_by_stage.get(sname, {}).items()}


def _max_gem_lv_for_stage(skill_name: str, char_lv: int, *, allow_corrupt_21: bool = False) -> int:
    sp = cat.load_skill_spec(skill_name)
    best = sp.min_level
    max_cap = 21 if (allow_corrupt_21 and char_lv >= 90) else 20
    for lv in range(sp.min_level, max_cap + 1):
        if sp.row_at(lv).req_lv <= char_lv:
            best = lv
        else:
            break
    return best


def _max_attr_fitting_gem_lv(
    skill_name: str,
    stage: StageSpec,
    cur_s: int,
    cur_d: int,
    cur_i: int,
    *,
    is_ascendancy_granted: bool = False,
    allow_corrupt_21: bool = False,
    joint_attr_budget: tuple[int, int, int, int] | None = None,
) -> int:
    """Return the highest legal gem level for ``skill_name`` whose STR/DEX/INT reqs fit ``(cur_s, cur_d, cur_i)``."""
    sp, max_lv = (
        cat.load_skill_spec(skill_name),
        _max_gem_lv_for_stage(skill_name, stage.char_lv, allow_corrupt_21=allow_corrupt_21),
    )
    if is_ascendancy_granted or sp.ascendancy_owner is not None:
        return max_lv
    q = _skill_quality(sp, stage)
    for lv in range(max_lv, sp.min_level - 1, -1):
        ps, pd, pi = gm.calc_per_skill_support_reqs(
            [gm.SkillBarEntry(skill_name, (), lv, q, True, False, frozenset({1, 2}))], stage.char_lv, weapon_set=1
        )
        if (
            ps <= cur_s
            and pd <= cur_d
            and pi <= cur_i
            and (joint_attr_budget is None or _attrs_jointly_satisfiable(ps, pd, pi, *joint_attr_budget))
        ):
            return lv
    return sp.min_level


def _fit_gem_levels_to_attrs(
    state: sim.BuildState, *, cur_s: int, cur_d: int, cur_i: int, margin: int = 0
) -> sim.BuildState:
    ls, ld, li = max(0, cur_s - margin), max(0, cur_d - margin), max(0, cur_i - margin)
    changed, new_sks = False, []
    for eq in state.skills:
        sp, lv = cat.load_skill_spec(eq.name), eq.gem_lv
        while lv > sp.min_level:
            ent = [
                gm.SkillBarEntry(
                    eq.name, eq.supports, lv, eq.quality, eq.enabled, eq.is_ascendancy_granted, eq.weapon_sets
                )
            ]
            reqs = [
                gm.calc_per_skill_support_reqs(ent, state.stage.char_lv, weapon_set=w)
                for w in (eq.weapon_sets or frozenset({1}))
            ]
            ms, md, mi = max(r[0] for r in reqs), max(r[1] for r in reqs), max(r[2] for r in reqs)
            if ms <= ls and md <= ld and mi <= li:
                break
            nxt_ent = [
                gm.SkillBarEntry(
                    eq.name, eq.supports, lv - 1, eq.quality, eq.enabled, eq.is_ascendancy_granted, eq.weapon_sets
                )
            ]
            nxt_reqs = [
                gm.calc_per_skill_support_reqs(nxt_ent, state.stage.char_lv, weapon_set=w)
                for w in (eq.weapon_sets or frozenset({1}))
            ]
            ns, nd, ni = max(r[0] for r in nxt_reqs), max(r[1] for r in nxt_reqs), max(r[2] for r in nxt_reqs)
            if not ((ms > ls and ns < ms) or (md > ld and nd < md) or (mi > li and ni < mi)):
                break
            lv -= 1
        changed |= lv != eq.gem_lv
        new_sks.append(replace(eq, gem_lv=lv) if lv != eq.gem_lv else eq)
    if not changed:
        return state
    out = copy.copy(state)
    out.skills = tuple(new_sks)
    return out


_GENERIC_ATTR_REPAIR_SLOTS: tuple[str, ...] = (
    "Ring2",
    "Ring1",
    "Amulet1",
    "Belt1",
    "Gloves1",
    "Helm1",
    "Boots1",
)


def _stage_used_rare_attr_points(items: Mapping[str, im.LiteralItem]) -> int:
    """Total explicit rare attribute suffix points currently used across all non-jewel Rare items."""
    tot = 0
    for sl, it in items.items():
        if it.rarity != "Rare" or str(sl).startswith("Jewel"):
            continue
        tot += rp.count_rare_explicit_attr_points(it.all_explicit_lines())[3]
    return tot


def _slot_rare_attr_points(it: im.LiteralItem | None) -> int:
    if it is None or it.rarity != "Rare":
        return 0
    return rp.count_rare_explicit_attr_points(it.all_explicit_lines())[3]


def _allocate_generic_rare_attr_suffixes(
    state: sim.BuildState,
    *,
    chosen_arch: str,
    target_attrs: tuple[int, int, int],
    cur_attrs: tuple[int, int, int],
    allow_multi_slot: bool = True,
) -> sim.BuildState | None:
    """Add Priority-1 attribute suffix(es) on non-weapon rare slots within stages 3..8 budget (15..65 pts).

    Strictly enforces ``total_rare_attr_pts <= rp.stage_generic_rare_attr_budget(stage_num, tier)``,
    never touches weapons, and returns ``None`` on Act 1..2 (budget 0) or Late/Chase (uncapped).
    """
    stage = state.stage
    budget = rp.stage_generic_rare_attr_budget(stage.stage_num, stage.tier)
    if budget is None or budget <= 0:
        return None
    tgt_s, tgt_d, tgt_i = int(target_attrs[0]), int(target_attrs[1]), int(target_attrs[2])
    cur_s, cur_d, cur_i = int(cur_attrs[0]), int(cur_attrs[1]), int(cur_attrs[2])
    items = dict(state.items)
    changed = False
    max_rounds = len(_GENERIC_ATTR_REPAIR_SLOTS) if allow_multi_slot else 1

    for _ in range(max_rounds):
        ds = max(0, tgt_s - cur_s)
        dd = max(0, tgt_d - cur_d)
        di = max(0, tgt_i - cur_i)
        if ds == 0 and dd == 0 and di == 0:
            break
        used_total = _stage_used_rare_attr_points(items)
        ranked = [
            (tag, df) for tag, df in sorted((("str", ds), ("dex", dd), ("int", di)), key=lambda kv: -kv[1]) if df > 0
        ]
        need_tags = [t for t, _ in ranked]
        best_move: tuple[tuple[int, int, int], str, im.LiteralItem, tuple[int, int, int]] | None = None

        for sl_rank, sl in enumerate(_GENERIC_ATTR_REPAIR_SLOTS):
            cur_it = items.get(sl)
            if cur_it is None or cur_it.rarity != "Rare":
                continue
            old_s, old_d, old_i, old_tot = rp.count_rare_explicit_attr_points(cur_it.all_explicit_lines())
            slot_cap = max(0, budget - (used_total - old_tot))
            if slot_cap <= 0:
                continue
            existing_tags = [t for t, v in (("str", old_s), ("dex", old_d), ("int", old_i)) if v > 0]
            tag_combos: list[tuple[str, ...]] = []
            # Single top-deficit tag (or combined with existing tag on this slot)
            t0 = need_tags[0]
            tag_combos.append(tuple(dict.fromkeys([t0, *existing_tags]))[:2])
            if len(need_tags) >= 2:
                tag_combos.append(tuple(dict.fromkeys([need_tags[0], need_tags[1], *existing_tags]))[:2])
                tag_combos.append(("all_attr",))
            if len(need_tags) >= 3:
                tag_combos.append(("all_attr", t0))
            tag_combos = list(dict.fromkeys(c for c in tag_combos if c))

            for tags_try in tag_combos:
                # Tight cap matching remaining need first, with slack fallback if lowest legal tier is slightly above need.
                if "all_attr" in tags_try:
                    des_pts = old_tot + max(ds, dd, di) * 3
                else:
                    des_pts = old_tot + sum(ds if t == "str" else (dd if t == "dex" else di) for t in tags_try)
                caps_try: list[int] = [min(slot_cap, max(1, des_pts))]
                if caps_try[0] < slot_cap:
                    caps_try.append(min(slot_cap, des_pts + 10))
                for eff_cap in dict.fromkeys(caps_try):
                    try:
                        cand_it = _build_stage_rare_item(
                            sl,
                            cur_it.base_name,
                            stage,
                            chosen_arch,
                            augments=cur_it.augments,
                            suffix_tags=tags_try,
                            anoint_node=cur_it.anoint_node if sl == "Amulet1" else None,
                            anoint_name=cur_it.anoint_name if sl == "Amulet1" else None,
                            max_attr_suffix_points=eff_cap,
                        )
                    except (ValueError, KeyError):
                        continue
                    ns, nd, ni, ntot = rp.count_rare_explicit_attr_points(cand_it.all_explicit_lines())
                    if (used_total - old_tot + ntot) > budget:
                        continue
                    gs, gd, gi = ns - old_s, nd - old_d, ni - old_i
                    # Useful reduction in positive deficits (penalize regressing any other needed stat).
                    red = (
                        (min(ds, gs) if gs >= 0 else gs)
                        + (min(dd, gd) if gd >= 0 else gd)
                        + (min(di, gi) if gi >= 0 else gi)
                    )
                    if red <= 0:
                        continue
                    score_key = (red, -(ntot - old_tot), -sl_rank)
                    if best_move is None or score_key > best_move[0]:
                        best_move = (score_key, sl, cand_it, (gs, gd, gi))
                    break

        if best_move is None:
            break
        _, win_sl, win_it, (gs, gd, gi) = best_move
        items[win_sl] = win_it
        cur_s += gs
        cur_d += gd
        cur_i += gi
        changed = True

    if not changed:
        return None
    if _stage_used_rare_attr_points(items) > budget:
        return None
    out = copy.copy(state)
    out.items = items
    return out


def _restore_gem_levels(
    state: sim.BuildState,
    res: sim.SimResult,
    *,
    min_fun: int = 0,
    prev_result: UnifiedStageResult | None = None,
    attr_safety_margin: int = 10,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Restore enabled gems up toward their max stage level (co-adjusting travel attrs & mana recovery)."""
    if not state.skills:
        return state, res
    allow_c21 = state.stage.tier == "chase"
    order = sorted(
        range(len(state.skills)),
        key=lambda i: (0 if state.skills[i].role in ("boss", "clear") else 1, i),
    )
    target_keys = [(state.skills[i].name, state.skills[i].role) for i in order]
    cur_st, cur_res = state, res

    def _infer_arch_and_wstyle(st: sim.BuildState) -> tuple[str, str]:
        ba = st.items.get("BodyArmour1")
        arch_i = st.spec.default_armour_archetypes[0]
        if ba is not None:
            try:
                bd = cat.get_base_def(ba.base_name)
                if bd.base_armour == 0 and bd.base_evasion > 0 and bd.base_es > 0:
                    arch_i = "ev_es"
                elif bd.base_armour == 0 and bd.base_evasion == 0 and bd.base_es > 0:
                    arch_i = "es"
                elif bd.base_armour == 0 and bd.base_evasion > 0:
                    arch_i = "ev"
                elif bd.base_armour > 0 and bd.base_es > 0:
                    arch_i = "ar_es"
                elif bd.base_armour > 0 and bd.base_evasion > 0:
                    arch_i = "ar_ev"
                elif bd.base_armour > 0:
                    arch_i = "ar"
            except KeyError:
                pass
        w1_i = st.items.get("Weapon1")
        ws_i = (
            "tri_ele_crit"
            if (
                w1_i is not None
                and float(w1_i.computed_local.get("edps", 0.0) or 0.0)
                > float(w1_i.computed_local.get("pdps", 0.0) or 0.0)
            )
            else "phys_crit"
        )
        return arch_i, ws_i

    def _replan_tm_respecting_respec(
        cand_in: sim.BuildState,
        *,
        base_res: sim.SimResult | None = None,
    ) -> tuple[sim.BuildState, sim.SimResult] | None:
        prev_tm = prev_result.state.travel_map if prev_result else None
        lock_prev = bool(prev_result and cand_in.stage.max_respec_from_prev == 0)
        mf = _remaining_travel_flips(prev_result, cand_in)
        cand_tm = copy.copy(cand_in)
        cand_tm.travel_map = _plan_travel_map_for_state(
            cand_tm,
            prev_travel_map=prev_tm,
            lock_prev_travel=lock_prev or (mf == 0),
            max_travel_flips=mf,
            attr_safety_margin=attr_safety_margin,
            use_progression_planner=(mf is None),
        )
        if (
            prev_result is not None
            and cand_in.stage.max_respec_from_prev is not None
            and _total_stage_respec(prev_result.state, cand_tm) > int(cand_in.stage.max_respec_from_prev)
        ):
            return None
        if base_res is not None and cand_tm.travel_map == cand_in.travel_map:
            return cand_tm, base_res
        return cand_tm, sim.evaluate_build_state(cand_tm)

    for sk_name, sk_role in target_keys:
        live_idx = next(
            (i for i, s_eq in enumerate(cur_st.skills) if s_eq.name == sk_name and s_eq.role == sk_role),
            None,
        )
        if live_idx is None:
            continue
        eq = cur_st.skills[live_idx]
        if not eq.enabled:
            continue
        cs, cd, ci = _min_ws_attrs(cur_res)
        if eq.role in ("boss", "clear"):
            max_lv = _max_gem_lv_for_stage(eq.name, cur_st.stage.char_lv, allow_corrupt_21=allow_c21)
        else:
            max_lv = _max_attr_fitting_gem_lv(
                eq.name,
                cur_st.stage,
                cs,
                cd,
                ci,
                is_ascendancy_granted=eq.is_ascendancy_granted,
                allow_corrupt_21=allow_c21,
            )
        if max_lv <= eq.gem_lv:
            continue

        def _try(
            lv_t: int,
            _idx: int = live_idx,
            _eq: sim.EquippedSkill = eq,
            _st: sim.BuildState = cur_st,
        ) -> tuple[sim.BuildState, sim.SimResult]:
            sks_new = list(_st.skills)
            sks_new[_idx] = replace(_eq, gem_lv=lv_t)
            cand = copy.copy(_st)
            cand.skills = tuple(sks_new)
            return cand, sim.evaluate_build_state(cand)

        def _ok_better(r_c: sim.SimResult, r_b: sim.SimResult, lv_t: int, _eq: sim.EquippedSkill = eq) -> bool:
            if not r_c.legal:
                return False
            if _is_strictly_better(r_c, r_b, tol=1e-7, min_fun=min_fun):
                return True
            return (
                _eq.role in ("boss", "clear")
                and lv_t > _eq.gem_lv
                and abs(r_c.objective - r_b.objective) <= 1e-6
                and _fun_criteria_met(r_c) >= _fun_criteria_met(r_b)
            )

        def _try_co_adjust(
            lv_t: int,
            _idx: int = live_idx,
            _eq: sim.EquippedSkill = eq,
            _st: sim.BuildState = cur_st,
            _base_res: sim.SimResult = cur_res,
        ) -> tuple[sim.BuildState, sim.SimResult]:
            cand, r_c = _try(lv_t, _idx, _eq, _st)
            if _ok_better(r_c, _base_res, lv_t, _eq):
                return cand, r_c
            if (
                _eq.role not in ("boss", "clear")
                or not r_c.violations
                or not all(("attributes (" in v) or ("mana unsustainable" in v) for v in r_c.violations)
            ):
                return cand, r_c

            # (a) Re-plan travel_map (respecting respec cap) so STR/DEX/INT can grow with gem level.
            if any("attributes (" in v for v in r_c.violations):
                tm_out = _replan_tm_respecting_respec(cand, base_res=r_c)
                if tm_out is not None:
                    cand_tm, r_tm = tm_out
                    if (
                        r_tm.legal
                        or len(r_tm.violations) < len(r_c.violations)
                        or not any("attributes (" in v for v in r_tm.violations)
                    ):
                        cand, r_c = cand_tm, r_tm
                if _ok_better(r_c, _base_res, lv_t, _eq):
                    return cand, r_c

            # (a2) If attributes still fall short on Late/Chase after travel re-plan, try adding the deficit
            # attribute suffix onto 1 rare slot (preserving augments, anoint & pure-ES prefix mode).
            if cand.stage.tier in ("late", "chase") and any("attributes (" in v for v in r_c.violations):
                rs_a, rd_a, ri_a = _calc_required_attrs(cand)
                cs_a, cd_a, ci_a = _min_ws_attrs(r_c)
                def_tags = [
                    tag
                    for tag, df in sorted(
                        (("int", ri_a - ci_a), ("dex", rd_a - cd_a), ("str", rs_a - cs_a)),
                        key=lambda kv: -kv[1],
                    )
                    if df > 0
                ]
                if def_tags:
                    arch_a, ws_a = _infer_arch_and_wstyle(cand)
                    ci_tree = sim.KS_CHAOS_INOCULATION in set(cand.shared_nodes)
                    best_at: tuple[sim.BuildState, sim.SimResult] | None = None
                    for r_sl in ("Helm1", "Amulet1", "Boots1", "Gloves1", "Ring1"):
                        cur_it = cand.items.get(r_sl)
                        if cur_it is None or cur_it.rarity != "Rare":
                            continue
                        if r_sl == "Helm1":
                            try:
                                h_bd = cat.get_base_def(cur_it.base_name)
                                compat = [
                                    a
                                    for a, ok in (
                                        ("str", h_bd.base_armour > 0),
                                        ("dex", h_bd.base_evasion > 0),
                                        ("int", h_bd.base_es > 0),
                                    )
                                    if ok
                                ]
                            except KeyError:
                                compat = []
                            pick_a = next((t for t in def_tags if t in compat), None) or (
                                compat[0] if compat else def_tags[0]
                            )
                            stags = (pick_a,)
                        elif r_sl == "Amulet1":
                            stags = ("all_attr", def_tags[0])
                        elif r_sl == "Ring1" and float(cur_it.computed_global.get("phys_mana_leech", 0.0) or 0.0) > 0:
                            stags = ("all_ele_res", "mana_leech", def_tags[0])
                        else:
                            stags = (def_tags[0],)
                        keep_es_pref = ci_tree or (
                            r_sl == "Helm1"
                            and any("Energy Shield" in a.text for a in cur_it.affixes)
                            and not any("maximum Life" in a.text for a in cur_it.affixes)
                        )
                        new_it = _build_stage_rare_item(
                            r_sl,
                            cur_it.base_name,
                            cand.stage,
                            arch_a,
                            suffix_tags=stags,
                            augments=cur_it.augments,
                            anoint_node=cur_it.anoint_node,
                            anoint_name=cur_it.anoint_name,
                            weapon_style=ws_a,
                            ci_es_mode=keep_es_pref,
                            allow_chaos_mana_leech=_has_chaos_mana_leech(cand),
                        )
                        c_at = copy.copy(cand)
                        c_at.items = {**cand.items, r_sl: new_it}
                        if cand.stage.require_ele_res_cap:
                            c_at = _repair_late_resistances(c_at, arch_a)
                        tm_at = _replan_tm_respecting_respec(c_at)
                        if tm_at is None:
                            continue
                        c_at, r_at = tm_at
                        if any("attributes (" in v for v in r_at.violations):
                            continue
                        if best_at is None or _is_strictly_better(r_at, best_at[1], tol=1e-7, min_fun=min_fun):
                            best_at = (c_at, r_at)
                    if best_at is not None:
                        cand, r_c = best_at
                        if _ok_better(r_c, _base_res, lv_t, _eq):
                            return cand, r_c

            # (a3) On Act 3..Mid (stages 3..8), use gradual rare attribute suffix budget (15..65 pts)
            # on non-weapon rare slots so higher primary gem levels unlock legally within budget.
            elif (rp.stage_generic_rare_attr_budget(cand.stage.stage_num, cand.stage.tier) or 0) > 0 and any(
                "attributes (" in v for v in r_c.violations
            ):
                rs_a, rd_a, ri_a = _calc_required_attrs(cand)
                cs_a, cd_a, ci_a = _min_ws_attrs(r_c)
                arch_a, _ = _infer_arch_and_wstyle(cand)
                buf_a = _attr_margin_buffer(cand.stage)
                best_gen_at: tuple[sim.BuildState, sim.SimResult] | None = None
                for tgt_a in ((rs_a + buf_a, rd_a + buf_a, ri_a + buf_a), (rs_a + 1, rd_a + 1, ri_a + 1)):
                    c_at = _allocate_generic_rare_attr_suffixes(
                        cand,
                        chosen_arch=arch_a,
                        target_attrs=tgt_a,
                        cur_attrs=(cs_a, cd_a, ci_a),
                    )
                    if c_at is None:
                        continue
                    r_dir = sim.evaluate_build_state(c_at)
                    cand_pair: tuple[sim.BuildState, sim.SimResult] = (c_at, r_dir)
                    tm_at = _replan_tm_respecting_respec(c_at, base_res=r_dir)
                    if tm_at is not None and (
                        (tm_at[1].legal and not r_dir.legal)
                        or (
                            tm_at[1].legal == r_dir.legal
                            and not any("attributes (" in v for v in tm_at[1].violations)
                            and (
                                any("attributes (" in v for v in r_dir.violations)
                                or _is_strictly_better(tm_at[1], r_dir, tol=1e-7, min_fun=min_fun)
                            )
                        )
                    ):
                        cand_pair = tm_at
                    c_pick, r_pick = cand_pair
                    if any("attributes (" in v for v in r_pick.violations):
                        continue
                    if best_gen_at is None or _is_strictly_better(r_pick, best_gen_at[1], tol=1e-7, min_fun=min_fun):
                        best_gen_at = (c_pick, r_pick)
                    if r_pick.legal and not _has_zero_attr_margin(c_pick, r_pick):
                        break
                if best_gen_at is not None:
                    cand, r_c = best_gen_at
                    if _ok_better(r_c, _base_res, lv_t, _eq):
                        return cand, r_c

            # (b) If mana unsustainable persists, co-adjust campaign mana choices, Sap of Nightmares (25781),
            # and/or Mana Remnants (when spirit permits).
            if any("mana unsustainable" in v for v in r_c.violations) and not any(
                "attributes (" in v for v in r_c.violations
            ):
                stg = cand.stage
                mana_legal: list[tuple[sim.BuildState, sim.SimResult]] = []

                def _record_if_legal(st_m: sim.BuildState) -> tuple[sim.BuildState, sim.SimResult] | None:
                    r_m = sim.evaluate_build_state(st_m)
                    if any("attributes (" in v for v in r_m.violations):
                        tm_m = _replan_tm_respecting_respec(st_m, base_res=r_m)
                        if tm_m is not None:
                            st_m, r_m = tm_m
                    if (
                        prev_result is not None
                        and stg.max_respec_from_prev is not None
                        and _total_stage_respec(prev_result.state, st_m) > int(stg.max_respec_from_prev)
                    ):
                        return None
                    if r_m.legal:
                        mana_legal.append((st_m, r_m))
                    return st_m, r_m

                # b1. Campaign mana choices (Act 4+ / endgame)
                if stg.act_num is None or stg.act_num >= 4:
                    st_cc = copy.copy(cand)
                    st_cc.campaign_choices = replace(
                        st_cc.campaign_choices,
                        goddess_of_justice="mana_flask",
                        venom_draught="clarity",
                    )
                    _record_if_legal(st_cc)

                # b2. Chaos / Original Sin ascendancy swap to Sap of Nightmares (25781) (+ mana_leech ring if needed)
                if stg.asc_pts > 0 and cand.ascendancy_id and "25781" not in cand.asc_nodes:
                    sap_subs = [s for s in _ascendancy_subtrees(cand.ascendancy_id, int(stg.asc_pts)) if "25781" in s]
                    if prev_result is not None and stg.max_respec_from_prev is not None:
                        p_an = set(prev_result.state.asc_nodes)
                        if stg.max_respec_from_prev == 0:
                            sap_subs = [s for s in sap_subs if p_an.issubset(set(s))]
                        else:
                            sap_subs = [s for s in sap_subs if len(p_an - set(s)) <= int(stg.max_respec_from_prev)]
                    cur_an = set(cand.asc_nodes)
                    sap_subs.sort(key=lambda s: (-len(set(s) & cur_an), s))
                    arch_i, ws_i = _infer_arch_and_wstyle(cand)
                    ci_m = sim.KS_CHAOS_INOCULATION in set(cand.shared_nodes)
                    for sap_sub in sap_subs[:6]:
                        st_sap = copy.copy(cand)
                        st_sap.asc_nodes = sap_sub
                        if "52395" in sap_sub and "52395" not in st_sap.asc_choices:
                            st_sap.asc_choices = {
                                **st_sap.asc_choices,
                                "Lucid Dreaming (52395)": "Effect 664",
                                "52395": 664,
                            }
                        sap_granted = _asc_node_granted_skills(sap_sub)
                        sap_sks = [
                            s_eq
                            for s_eq in st_sap.skills
                            if (
                                (ow := cat.load_skill_spec(s_eq.name).ascendancy_owner) is None
                                and not s_eq.is_ascendancy_granted
                            )
                            or (ow == st_sap.ascendancy_id and s_eq.name in sap_granted)
                        ]
                        sap_names = {s_eq.name for s_eq in sap_sks}
                        for g_name in sorted(sap_granted):
                            if g_name in sap_names:
                                continue
                            try:
                                g_sp = cat.load_skill_spec(g_name)
                            except (KeyError, ValueError, FileNotFoundError):
                                continue
                            if g_sp.reservation_spirit == 0 and g_sp.is_persistent and g_sp.req_lv_min <= stg.char_lv:
                                sap_sks.append(
                                    sim.EquippedSkill(
                                        g_name,
                                        (),
                                        _max_gem_lv_for_stage(g_name, stg.char_lv),
                                        0,
                                        frozenset({1, 2}),
                                        "herald" if g_sp.is_herald else "spirit",
                                        True,
                                        True,
                                    )
                                )
                                sap_names.add(g_name)
                        st_sap.skills = tuple(sap_sks)
                        if dead_ascendancy_node_ids(sap_sub, st_sap.skills, st_sap.items):
                            continue
                        if (
                            max(
                                (
                                    float(it.computed_global.get("phys_mana_leech", 0.0) or 0.0)
                                    for it in st_sap.items.values()
                                ),
                                default=0.0,
                            )
                            <= 0.0
                        ):
                            r_sl = next(
                                (
                                    rs_
                                    for rs_ in ("Ring1", "Ring2")
                                    if rs_ in st_sap.items and st_sap.items[rs_].rarity == "Rare"
                                ),
                                None,
                            )
                            if r_sl is not None:
                                ml_ring = _build_stage_rare_item(
                                    r_sl,
                                    st_sap.items[r_sl].base_name,
                                    stg,
                                    arch_i,
                                    suffix_tags=("all_ele_res", "mana_leech", "fire_res"),
                                    weapon_style=ws_i,
                                    ci_es_mode=ci_m,
                                    allow_chaos_mana_leech=True,
                                )
                                st_sap.items = {**st_sap.items, r_sl: ml_ring}
                                if stg.require_ele_res_cap:
                                    st_sap = _repair_late_resistances(st_sap, arch_i)
                        sap_out = _record_if_legal(st_sap)
                        if (
                            sap_out is not None
                            and not sap_out[1].legal
                            and any("mana unsustainable" in v for v in sap_out[1].violations)
                            and (stg.act_num is None or stg.act_num >= 4)
                        ):
                            st_sap_cc = copy.copy(sap_out[0])
                            st_sap_cc.campaign_choices = replace(
                                st_sap_cc.campaign_choices,
                                goddess_of_justice="mana_flask",
                                venom_draught="clarity",
                            )
                            _record_if_legal(st_sap_cc)

                # b3. Add Mana Remnants if spirit permits and not already equipped
                if not any(s_eq.enabled and s_eq.name == "Mana Remnants" for s_eq in cand.skills):
                    try:
                        mr_sp = cat.load_skill_spec("Mana Remnants")
                    except (KeyError, ValueError, FileNotFoundError):
                        mr_sp = None
                    if (
                        mr_sp is not None
                        and mr_sp.req_lv_min <= stg.char_lv
                        and min(r_c.spirit_ledger.unreserved_spirit, r_c.spirit_ws2.unreserved_spirit)
                        >= float(mr_sp.reservation_spirit) - 1e-6
                    ):
                        cs_m, cd_m, ci_m_a = _min_ws_attrs(r_c)
                        mr_lv = _max_attr_fitting_gem_lv("Mana Remnants", stg, cs_m, cd_m, ci_m_a)
                        mr_eq = sim.EquippedSkill(
                            "Mana Remnants",
                            (),
                            mr_lv,
                            _skill_quality(mr_sp, stg),
                            frozenset({1, 2}),
                            "spirit",
                            True,
                            False,
                        )
                        st_mr = copy.copy(cand)
                        st_mr.skills = (*cand.skills, mr_eq)
                        mr_out = _record_if_legal(st_mr)
                        if (
                            mr_out is not None
                            and not mr_out[1].legal
                            and any("mana unsustainable" in v for v in mr_out[1].violations)
                            and (stg.act_num is None or stg.act_num >= 4)
                        ):
                            st_mr_cc = copy.copy(mr_out[0])
                            st_mr_cc.campaign_choices = replace(
                                st_mr_cc.campaign_choices,
                                goddess_of_justice="mana_flask",
                                venom_draught="clarity",
                            )
                            _record_if_legal(st_mr_cc)

                # b4. Swap ManaFlask1 to Lavianga's Spirits if legal & within budget
                if "ManaFlask1" in cand.items and cand.items["ManaFlask1"].name != "Lavianga's Spirits":
                    lav_u = next(
                        (
                            u_mf
                            for u_mf in cat.legal_uniques_for_stage("ManaFlask1", stg, cand.spec)
                            if u_mf.name == "Lavianga's Spirits"
                        ),
                        None,
                    )
                    if lav_u is not None:
                        st_lav = copy.copy(cand)
                        st_lav.items = {**cand.items, "ManaFlask1": lav_u.builder(stg.tier)}
                        if _whole_build_cost_within_budget(st_lav, stg)[0]:
                            lav_out = _record_if_legal(st_lav)
                            if (
                                lav_out is not None
                                and not lav_out[1].legal
                                and any("mana unsustainable" in v for v in lav_out[1].violations)
                                and (stg.act_num is None or stg.act_num >= 4)
                            ):
                                st_lav_cc = copy.copy(lav_out[0])
                                st_lav_cc.campaign_choices = replace(
                                    st_lav_cc.campaign_choices,
                                    goddess_of_justice="mana_flask",
                                    venom_draught="clarity",
                                )
                                _record_if_legal(st_lav_cc)

                if mana_legal:
                    best_m_st, best_m_res = mana_legal[0]
                    for m_st, m_res in mana_legal[1:]:
                        if _is_strictly_better(m_res, best_m_res, tol=1e-7, min_fun=min_fun):
                            best_m_st, best_m_res = m_st, m_res
                    if _ok_better(best_m_res, _base_res, lv_t, _eq):
                        return best_m_st, best_m_res
            return cand, r_c

        hi_st, hi_res = _try_co_adjust(max_lv)
        if _ok_better(hi_res, cur_res, max_lv):
            cur_st, cur_res = hi_st, hi_res
            continue
        lo, hi = eq.gem_lv + 1, max_lv - 1
        best_lv_st, best_lv_res = None, None
        while lo <= hi:
            mid = (lo + hi) // 2
            m_st, m_res = _try_co_adjust(mid)
            if m_res.legal:
                if _ok_better(m_res, cur_res, mid) and (
                    best_lv_res is None or _is_strictly_better(m_res, best_lv_res, tol=1e-7, min_fun=min_fun)
                ):
                    best_lv_st, best_lv_res = m_st, m_res
                    lo = mid + 1
                else:
                    hi = mid - 1
            else:
                hi = mid - 1
        if best_lv_st is not None and best_lv_res is not None:
            cur_st, cur_res = best_lv_st, best_lv_res
    return cur_st, cur_res


def _eligible_stage_skills(
    spec: BuildSpec,
    stage: StageSpec,
    asc_id: str,
    asc_nodes: Iterable[str],
    items: Mapping[str, im.LiteralItem] | None = None,
) -> list[cat.SkillSpec]:
    granted = _asc_node_granted_skills(asc_nodes)
    elig = [
        sk
        for sk in cat.legal_skills_for_spec(spec, stage)
        if not sk.is_triggered
        and (
            (sk.ascendancy_owner == asc_id and sk.name in granted)
            if sk.ascendancy_owner is not None
            else sk.tier is not None
        )
    ]
    if (
        items
        and stage.char_lv >= 54
        and any(it is not None and it.name == "Oro's Sacrifice" for it in items.values())
        and all(sk.name != "Infernal Step" for sk in elig)
    ):
        try:
            inf_sk = cat.load_skill_spec("Infernal Step")
            elig.append(inf_sk)
        except (KeyError, ValueError, FileNotFoundError):
            pass
    return elig


def _required_stage_weapon_classes(stage: StageSpec) -> tuple[set[str], set[str]]:
    """Return ``(clear_allowed_classes, boss_allowed_classes)`` from declarative stage skill limits."""

    def _union_classes(skill_names: Iterable[str]) -> set[str]:
        out: set[str] = set()
        for nm in skill_names:
            try:
                sp = cat.load_skill_spec(nm)
            except (KeyError, ValueError, FileNotFoundError):
                continue
            if sp.weapon_classes_required:
                out.update(sp.weapon_classes_required)
        return out

    return (
        _union_classes(getattr(stage, "allowed_clear_skills", ()) or ()),
        _union_classes(getattr(stage, "allowed_boss_skills", ()) or ()),
    )


def _score_state_tuple(res: sim.SimResult) -> tuple[int, float, float]:
    return (1 if res.legal else 0, -float(len(res.violations)), float(res.objective))


def _fun_criteria_met(res: sim.SimResult) -> int:
    """Read the number of met fun criteria from ``SimResult`` across possible representations."""
    raw = getattr(res, "fun_criteria_met", None)
    if raw is None:
        return 0
    if isinstance(raw, Mapping):
        return sum(1 for v in raw.values() if v)
    if isinstance(raw, (list, tuple, set, frozenset)):
        return sum(1 for v in raw if v)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _fun_score_of(res: sim.SimResult) -> float:
    try:
        return float(getattr(res, "fun_score", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _fun_gate_ok(res: sim.SimResult, min_fun: int) -> bool:
    return int(min_fun or 0) <= 0 or _fun_criteria_met(res) >= int(min_fun)


def _fun_gate_penalty(res: sim.SimResult, stage: StageSpec) -> float:
    return 3.5 * max(0, int(getattr(stage, "min_fun_criteria", 0) or 0) - _fun_criteria_met(res))


def _soft_target_ehp_bonus(res: sim.SimResult, stage: StageSpec) -> float:
    """Small smooth preference toward ``stage.target_pob_ehp`` (soft target, never overrides legality)."""
    tgt = getattr(stage, "target_pob_ehp", None)
    if tgt is None or float(tgt) <= 0.0:
        return 0.0
    return 0.12 * min(0.0, math.log(max(500.0, float(res.pob_ehp_est)) / float(tgt)))


def _ehp_headroom_ok(res: sim.SimResult, stage: StageSpec) -> bool:
    floor = float(getattr(stage, "min_pob_ehp", 0.0) or 0.0)
    target = getattr(stage, "target_pob_ehp", None)
    ref = max(floor * 1.05 if floor > 0.0 else 0.0, float(target) if target is not None else 0.0)
    return ref <= 0.0 or float(res.pob_ehp_est) >= ref


def _is_strictly_better(cand: sim.SimResult, best: sim.SimResult, tol: float = 1e-7, *, min_fun: int = 0) -> bool:
    if cand.legal != best.legal:
        return cand.legal
    if not cand.legal and len(cand.violations) != len(best.violations):
        return len(cand.violations) < len(best.violations)
    if int(min_fun or 0) > 0 and cand.legal and best.legal:
        cg, bg = _fun_gate_ok(cand, min_fun), _fun_gate_ok(best, min_fun)
        if cg != bg:
            return cg
        if not (cg and bg):
            cc, bc = _fun_criteria_met(cand), _fun_criteria_met(best)
            if cc != bc:
                return cc > bc
        cf, bf = _fun_score_of(cand), _fun_score_of(best)
        if cf != bf and abs(cand.objective - best.objective) <= max(tol, 5e-5):
            return cf > bf
    return cand.objective > best.objective + tol


def _roll_value_in_range(lo: float, hi: float, rq: float, *, integer_at_span: float = 2.0) -> float:
    """Roll a spec value at roll-quality ``rq`` with integer truncation for integer ranges and clamping."""
    l, h = float(lo), float(hi)
    q = max(0.0, min(1.0, float(rq)))
    v = round(l + (h - l) * q, 2)
    if (l.is_integer() and h.is_integer()) or (h - l >= integer_at_span):
        v = float(int(v))
    return max(l, min(h, v))


def _total_stage_respec(prev_st: sim.BuildState, cur_st: sim.BuildState) -> int:
    p_w3 = {str(n) for n in prev_st.ws3_nodes}
    c_w3 = {str(n) for n in cur_st.ws3_nodes}
    p_disc = {str(n) for n in prev_st.disconnected_nodes}
    c_disc = {str(n) for n in cur_st.disconnected_nodes}
    p_all = (
        {str(n) for n in prev_st.shared_nodes}
        | {str(n) for n in prev_st.ws1_nodes}
        | {str(n) for n in prev_st.ws2_nodes}
        | p_w3
        | p_disc
    )
    c_all = (
        {str(n) for n in cur_st.shared_nodes}
        | {str(n) for n in cur_st.ws1_nodes}
        | {str(n) for n in cur_st.ws2_nodes}
        | c_w3
        | c_disc
    )
    kw = {
        "prev_asc_nodes": prev_st.asc_nodes,
        "next_asc_nodes": cur_st.asc_nodes,
        "prev_ws1_nodes": {str(n) for n in prev_st.ws1_nodes},
        "prev_ws2_nodes": {str(n) for n in prev_st.ws2_nodes},
        "next_ws1_nodes": {str(n) for n in cur_st.ws1_nodes},
        "next_ws2_nodes": {str(n) for n in cur_st.ws2_nodes},
    }
    rep = mech.measure_stage_respec(p_all, c_all, prev_st.travel_map, cur_st.travel_map, **kw)
    kept = p_all & c_all
    ws3_or_disc_transfers = {n for n in kept if ((n in p_w3) != (n in c_w3)) or ((n in p_disc) != (n in c_disc))}
    return len(rep.combined_changed_nodes | ws3_or_disc_transfers)


# ===========================================================================
# 3. Unified Gear Assembly, Carry-Forward Upgrade & Orthogonal Gear Beam
# ===========================================================================

_LRW = "Lesser Iron Rune (Weapon)"
_LGB = "Lesser Body Rune (Armour)"
_LRE = "Lesser Iron Rune (Armour)"
_LRD = "Lesser Desert Rune (Armour)"
_LRC = "Lesser Glacial Rune (Armour)"
_LRS = "Lesser Storm Rune (Armour)"
_BR = "Body Rune (Armour)"
_IRA = "Iron Rune (Armour)"
_DR = "Desert Rune (Armour)"
_CR = "Glacial Rune (Armour)"
_SR = "Storm Rune (Armour)"
_RW, _RG, _RP = "Iron Rune (Weapon)", "Greater Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)"
_RE, _RA, _GB, _PB = "Greater Iron Rune (EV/ES)", "Perfect Iron Rune (Armour)", "Greater Body Rune", "Perfect Body Rune"
_GA = "Greater Iron Rune (Armour)"
_GD = "Greater Desert Rune (Armour)"
_GC = "Greater Glacial Rune (Armour)"
_GS = "Greater Storm Rune (Armour)"
_RD, _RC, _RS = "Perfect Desert Rune", "Perfect Glacial Rune", "Perfect Storm Rune"
_ST, _IS, _FC = "Soul Core of Tacati", "Idol of Sirrius", "Farrul's Rune of the Chase"
_PES = "Perfect Iron Rune (EV/ES)"
_SAQ = "Saqawal's Rune of the Sky"
_FEN = "Fenumus' Rune of Agony"
_GG = "Greater Glacial Rune (Weapon)"

#: Full ordinary-socket rune presets in slot order ``(Weapon, Body, Helm, Gloves, Boots)``.
_RUNE_PRESETS: Mapping[tuple[str, str], tuple[tuple[str, ...], ...]] = {
    ("early", "balanced"): ((_RW, _RW), (_RE,), (_RE,), (_RE,), (_RE,)),
    ("early", "res_focus"): ((_RW, _RW), (_GD,), (_GD,), (_GC,), (_GS,)),
    ("early", "life_focus"): ((_RW, _RW), (_GB,), (_GB,), (_GB,), (_GB,)),
    ("mid", "balanced"): ((_RG, _RG), (_RE, _GB), (_GB,), (_RE,), (_GB,)),
    ("mid", "res_focus"): ((_RG, _RG), (_GD, _GC), (_GD,), (_GC,), (_GS,)),
    ("mid", "life_focus"): ((_RG, _RG), (_GB, _GB), (_GB,), (_GB,), (_GB,)),
    ("late", "balanced"): ((_RG, _RG), (_GA, _GB), (_GD,), (_GC,), (_GS,)),
    ("late", "life_focus"): ((_RG, _RG), (_GB, _GB), (_GB,), (_GB,), (_GS,)),
    ("late", "chaos_focus"): ((_RG, _RG), (_GA, _ST), (_GD,), (_GC,), (_GS,)),
    ("late", "crit_focus"): ((_RG, _RG), (_GA, _GB), (_GD,), (_IS,), (_FC,)),
    ("chase", "balanced"): ((_RP, _RP), (_RA, _PES), (_RD,), (_IS,), (_RS,)),
    ("chase", "life_focus"): ((_RP, _RP), (_PB, _PB), (_PB,), (_PB,), (_RS,)),
    ("chase", "chaos_focus"): ((_RP, _RP), (_RA, _ST), (_RD,), (_IS,), (_RS,)),
    ("chase", "crit_focus"): ((_RP, _RP), (_RA, _PES), (_RD,), (_IS,), (_FC,)),
}


@functools.lru_cache(maxsize=1)
def _load_augment_level_reqs() -> dict[str, dict[str, int]]:
    """Load datamined GGPK ``level_req`` per augment base name and slot key from ``augments_1.0.json``."""
    out: dict[str, dict[str, int]] = {}
    p = Path(__file__).resolve().parents[3] / "data" / "poe2db_1.0" / "augments_1.0.json"
    if not p.exists():
        return out
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        augs = raw.get("augments") if isinstance(raw, Mapping) else None
        if not isinstance(augs, Mapping):
            return out
        for name, rec in augs.items():
            if not isinstance(rec, Mapping):
                continue
            slots = rec.get("slots")
            if not isinstance(slots, Mapping):
                continue
            smap: dict[str, int] = {}
            for sk, sd in slots.items():
                if isinstance(sd, Mapping):
                    smap[str(sk).lower()] = int(sd.get("level_req") or 0)
            if smap:
                out[str(name).lower()] = smap
    except (OSError, ValueError, TypeError):
        return {}
    return out


def _item_class_aug_slot_keys(item_class: str) -> tuple[str, ...]:
    low = item_class.strip().lower()
    mapping: dict[str, tuple[str, ...]] = {
        "body armours": ("body armour", "armour"),
        "helmets": ("helmet", "armour"),
        "gloves": ("gloves", "armour"),
        "boots": ("boots", "armour"),
        "shields": ("tower shield", "crest shield", "targe", "armour"),
        "bucklers": ("buckler", "armour"),
        "foci": ("focus", "armour"),
        "wands": ("wand", "caster", "weapon"),
        "staves": ("staff", "caster", "weapon"),
        "sceptres": ("sceptre", "caster", "weapon"),
        "quarterstaves": ("quarterstaff", "weapon"),
        "bows": ("bow", "weapon"),
        "crossbows": ("crossbow", "weapon"),
        "daggers": ("dagger", "weapon"),
        "spears": ("spear", "weapon"),
        "one hand swords": ("one hand sword", "sword", "weapon"),
        "two hand swords": ("two hand sword", "sword", "weapon"),
        "one hand maces": ("one hand mace", "weapon"),
        "two hand maces": ("two hand mace", "weapon"),
        "one hand axes": ("one hand axe", "weapon"),
        "two hand axes": ("two hand axe", "weapon"),
        "talismans": ("talisman", "weapon"),
    }
    if low in mapping:
        return mapping[low]
    if item_class in im.WEAPON_CLASSES:
        return (low.rstrip("s"), "weapon")
    return (low.rstrip("s"), "armour")


def _augment_level_req(name: str, item_class: str) -> int:
    """Return datamined ``levelReq`` for ``name`` socketed into ``item_class``."""
    ad = im._resolve_augment(name)
    base_name = (ad.name if ad is not None else name).strip().lower()
    ad_lv = int(getattr(ad, "level_req", 0) or 0) if ad is not None else 0
    smap = _load_augment_level_reqs().get(base_name)
    if not smap:
        return ad_lv
    for sk in _item_class_aug_slot_keys(item_class):
        if sk in smap:
            return max(ad_lv, smap[sk])
    if ad is not None and ad.slot_type and ad.slot_type.lower() in smap:
        return max(ad_lv, smap[ad.slot_type.lower()])
    return max(ad_lv, min(smap.values()))


def _res_rune_for_level(elem: str, char_lv: int) -> str:
    """Return the highest level-legal elemental resistance rune for ``elem`` (``fire``/``cold``/``light``)."""
    lv = int(char_lv)
    if elem == "fire":
        return _RD if lv >= 50 else (_GD if lv >= 30 else (_DR if lv >= 15 else _LRD))
    if elem == "cold":
        return _RC if lv >= 50 else (_GC if lv >= 30 else (_CR if lv >= 15 else _LRC))
    return _RS if lv >= 50 else (_GS if lv >= 30 else (_SR if lv >= 15 else _LRS))


def _rune_allowed_on(name: str, item_class: str, char_lv: int) -> bool:
    """Check augment registry membership, slot compatibility, and PoE2 1.0+ ``levelReq <= char_lv``."""
    if name not in im.AUGMENTS and name not in im.load_all_augments_data():
        return False
    try:
        im.validate_augment_slot_compatibility(name, item_class)
    except (KeyError, ValueError):
        return False
    return _augment_level_req(name, item_class) <= int(char_lv)


def _canonical_aug_key(name: str) -> str:
    fn = getattr(val, "_canonical_augment_key", None)
    if callable(fn):
        try:
            return str(fn(name))
        except (KeyError, ValueError, TypeError):
            pass
    return "".join(ch for ch in name.lower() if ch.isalnum())


def _rune_fallback_candidates(
    item_class: str,
    *,
    stage: StageSpec | None = None,
    ci_es_mode: bool = False,
    tri_ele: bool = False,
    has_armour: bool = True,
) -> tuple[str, ...]:
    is_weapon = item_class in im.WEAPON_CLASSES
    lv = int(stage.char_lv) if stage is not None else 98
    if stage is not None and lv < 15:
        return (_LRW, _LRW, _LRW) if is_weapon else (_LGB, _LRE, _LRD, _LRC, _LRS)
    if stage is not None and lv < 30:
        return (_RW, _RW, _LRW) if is_weapon else (_BR, _IRA, _DR, _CR, _SR, _LGB, _LRE)
    if stage is not None and stage.is_campaign and lv < 50:
        return (_RG, _RG, _RW, _GG) if is_weapon else (_GB, _RE, _GD, _GC, _GS, _BR, _IRA)
    if stage is not None and (stage.is_campaign or stage.tier in ("early", "mid")):
        return (_RG, _RG, _RW, _GG) if is_weapon else (_RE, _GB, _GD, _GC, _GS, _RE)
    if stage is not None and not stage.is_campaign and stage.tier == "late":
        if is_weapon:
            base = (_RG, _RW, _RP, _GG)
            return (_SAQ, _FEN, _GG) + base if tri_ele else base
        armour_late = (
            (_GA, _RE, _GB, _GD, _GC, _GS, _RA, _PB) if has_armour else (_RE, _GB, _GD, _GC, _GS, _PES, _RA, _PB)
        )
        if ci_es_mode:
            return (_RE, _GB, _GA, _PES, _RA, _PB, _GD, _GC, _GS)
        if item_class in ("Gloves",):
            return (_IS,) + armour_late
        if item_class in ("Boots",):
            return (_FC,) + armour_late
        return armour_late
    if is_weapon:
        base = (_RP, _RG, _RW)
        return (_SAQ, _FEN, _GG) + base if tri_ele else base
    armour = (_RA, _PB, _RE, _GB, _RD, _RC, _RS) if has_armour else (_PES, _PB, _RE, _GB, _RD, _RC, _RS)
    if ci_es_mode:
        head = (_PES, _RA, _RE, _PB, _GB) if has_armour else (_PES, _RE, _PB, _GB)
        return head + armour[4:]
    if item_class in ("Gloves",):
        return (_IS,) + armour
    if item_class in ("Boots",):
        return (_FC,) + armour
    return armour


def _apply_stage_runes(
    items: dict[str, im.LiteralItem],
    stage: StageSpec,
    spec: BuildSpec,
    *,
    archetype: str,
    rune_profile: str,
    weapon_style: str,
    ci_es_mode: bool,
    es_hybrid_mode: bool = False,
    fill_all_unique_sockets: bool = False,
) -> None:
    """Fill ordinary Artificer sockets on all rare gear with level-legal, non-duplicate Runes."""
    if stage.act_num == 1:
        return
    tier = stage.tier
    is_ele_wstyle = weapon_style in ("tri_ele_crit", "ele_as_crit")
    if stage.is_campaign:
        if stage.char_lv >= 45:
            preset = ((_RG, _RG), (_RE, _GB), (_GB,), (_RE,), (_GB,))
        elif stage.char_lv >= 30:
            preset = ((_RG, _RG), (_GB, _RE), (_GB,), (_RE,), (_GB,))
        elif stage.char_lv >= 15:
            preset = ((_RW, _RW), (_BR, _IRA), (_BR,), (_IRA,), (_BR,))
        else:
            preset = ((_LRW, _LRW), (_LGB, _LRE), (_LGB,), (_LRE,), (_LGB,))
    else:
        preset = _RUNE_PRESETS.get((tier, rune_profile), _RUNE_PRESETS.get((tier, "balanced"), ((),) * 5))
        if tier in ("late", "chase") and is_ele_wstyle:
            preset = ((_SAQ, _FEN, _GG), *preset[1:])
        elif tier in ("late", "chase") and rune_profile == "crit_focus":
            preset = ((_RP, _RP), *preset[1:])
        if ci_es_mode or es_hybrid_mode:
            _b, h, g, bo = preset[1], preset[2], preset[3], preset[4]
            if tier in ("late", "chase"):
                b_pref = (_PES, _PES) if (ci_es_mode or archetype in ("ev_es", "es", "ev")) else (_RA, _PES)
                preset = (preset[0], b_pref, (_PES,) if ci_es_mode else h, (_IS,) if tier == "chase" else g, bo)
    slot_desired = dict(zip(("W", *_ARMOUR_SLOTS), preset, strict=True))  # type: ignore[arg-type]
    limited_reg = val.load_limited_augments()

    def _slot_ws_ids(slot_name: str) -> tuple[int, ...]:
        if slot_name in ("Weapon1", "Offhand1"):
            return (1,)
        if slot_name in ("Weapon2", "Offhand2"):
            return (2,)
        if slot_name in ("Weapon3", "Offhand3"):
            return (3,)
        return (1, 2, 3)

    used_limited: dict[int, dict[str, int]] = {1: {}, 2: {}, 3: {}}
    used_groups: dict[int, dict[str, int]] = {1: {}, 2: {}, 3: {}}
    for sl_u, it_u in items.items():
        if it_u is None or it_u.rarity == "Rare" or not it_u.augments:
            continue
        ws_u = _slot_ws_ids(sl_u)
        for aug_u in it_u.augments:
            ck_u = _canonical_aug_key(aug_u)
            entry_u = limited_reg.get(ck_u)
            if entry_u is not None:
                for ws in ws_u:
                    used_limited[ws][ck_u] = used_limited[ws].get(ck_u, 0) + 1
                    if entry_u.limit_group:
                        used_groups[ws][entry_u.limit_group] = used_groups[ws].get(entry_u.limit_group, 0) + 1
    tri_ele = (not stage.is_campaign) and tier in ("late", "chase") and is_ele_wstyle

    ordered_slots = (
        "Weapon1",
        "Offhand1",
        "Weapon2",
        "Offhand2",
        "Weapon3",
        "Offhand3",
        *_ARMOUR_SLOTS,
        *_JEWELLERY_SLOTS,
    )
    for sl in ordered_slots:
        it = items.get(sl)
        if it is None or it.rarity not in ("Rare", "Unique"):
            continue
        try:
            bdef = cat.get_base_def(it.base_name)
        except KeyError:
            continue
        is_rare_it = it.rarity == "Rare"
        only_sc = bool(it.computed_global.get("only_soul_cores", 0.0) > 0.0 or "atziri's splendour" in it.name.lower())
        innate_cap = int(it.computed_global.get("socket_count", 0) or 0) if not is_rare_it else 0
        if not is_rare_it and only_sc and innate_cap <= 0 and "atziri's splendour" in it.name.lower():
            innate_cap = 6
        if not is_rare_it and not fill_all_unique_sockets and (innate_cap <= 0 or len(it.augments) >= innate_cap):
            continue
        caps = val.get_augment_socket_caps(
            bdef.item_class,
            sl,
            explicit_socket_override=innate_cap if innate_cap > 0 else None,
        )
        if caps is None:
            continue
        is_corr_it = bool(getattr(it, "is_corrupted", False) or it.corrupted)
        if is_rare_it:
            cap = max(len(it.augments), int(caps[1])) if is_corr_it else int(caps[0])
        elif innate_cap > 0:
            cap = min(innate_cap, int(caps[2]))
        else:
            cap = max(len(it.augments), int(caps[0]))
        if cap <= 0 or (not is_rare_it and len(it.augments) >= cap):
            continue
        ws_ids = _slot_ws_ids(sl)
        extra_slots = im.parse_additional_augment_slot_types(it.all_explicit_lines()) if not is_rare_it else frozenset()
        if only_sc:
            sc_pref = (
                "Soul Core of Citaqualotl (Armour)",
                "Soul Core of Tacati (Armour)",
                "Soul Core of Cholotl (Armour)",
                "Soul Core of Atmohua (Armour)",
                "Soul Core of Zantipi (Armour)",
                "Soul Core of Topotante (Armour)",
                "Soul Core of Opiloti (Armour)",
                "Soul Core of Tzamoto (Armour)",
                "Soul Core of Puhuarte (Armour)",
                "Soul Core of Ticaba (Armour)",
                "Soul Core of Xopec (Armour)",
                "Soul Core of Opiloti (Helmet)",
                "Soul Core of Tzamoto (Helmet)",
                "Soul Core of Ticaba (Body Armour)",
                "Soul Core of Tacati",
            )
            augs_all_sc = im.load_all_augments_data()
            extra_sc = [k for k in sorted(augs_all_sc.keys()) if "soul core" in k.lower() and k not in sc_pref]
            desired = [r for r in (*sc_pref, *extra_sc) if r in augs_all_sc]
        elif sl in ("Weapon1", "Offhand1", "Weapon2", "Offhand2", "Weapon3", "Offhand3"):
            desired = list(slot_desired["W"]) + list(
                _rune_fallback_candidates(bdef.item_class, stage=stage, tri_ele=tri_ele)
            )
        else:
            no_base_armour_def = bdef.base_armour == 0 and (bdef.base_evasion > 0 or bdef.base_es > 0)
            is_eves_body = (
                sl == "BodyArmour1"
                and not stage.is_campaign
                and tier in ("late", "chase")
                and (archetype in ("ev_es", "es") or no_base_armour_def)
            )
            slot_pref = list(slot_desired.get(sl, ()))
            if is_eves_body:
                if rune_profile == "life_focus" and not (ci_es_mode or es_hybrid_mode):
                    slot_pref = [_PB, _PB]
                elif rune_profile == "chaos_focus" and not ci_es_mode:
                    slot_pref = [_PES, _ST]
                else:
                    slot_pref = [_PES, _PES]
            elif no_base_armour_def:
                repl_r = _PES if (not stage.is_campaign and tier in ("late", "chase")) else _RE
                slot_pref = [repl_r if r == _RA else r for r in slot_pref]
            desired = slot_pref + list(
                _rune_fallback_candidates(
                    bdef.item_class,
                    stage=stage,
                    ci_es_mode=(ci_es_mode or es_hybrid_mode),
                    has_armour=(not no_base_armour_def),
                )
            )
            if no_base_armour_def:
                desired = [r for r in desired if r != _RA]
        chosen: list[str] = list(it.augments[:cap]) if not is_rare_it else []
        delta_limited: dict[str, int] = {}
        delta_groups: dict[str, int] = {}
        if only_sc:
            # Fill empty innate Soul-Core-only sockets respecting level, Limit-1 uniqueness, and per-slot Div cap.
            slot_cap_div = rp.TIER_PER_SLOT_DIV_CAP.get(tier)
            base_u_div = float(it.computed_global.get("_unique_price_div", 0.0) or 0.0)
            sc_needed = max(0, cap - len(chosen))
            augs_all = im.load_all_augments_data()
            compat_unlimited: list[tuple[int, float, str]] = []
            compat_limited: list[tuple[float, str, str, str]] = []
            for p_idx, sc_name in enumerate(desired):
                rec_s = augs_all.get(sc_name)
                if rec_s is None or int(getattr(rec_s, "level_req", 0) or 0) > stage.char_lv:
                    continue
                if not _rune_allowed_on(sc_name, bdef.item_class, stage.char_lv):
                    continue
                try:
                    im.validate_augment_slot_compatibility(
                        sc_name,
                        bdef.item_class,
                        additional_slot_types=extra_slots,
                        base_item=bdef,
                        item_name=it.name,
                    )
                except ValueError:
                    continue
                ck_s = _canonical_aug_key(sc_name)
                entry_s = limited_reg.get(ck_s)
                probe_it = copy.copy(it)
                probe_it.augments = [sc_name]
                unit_div = float(econ.estimate_socketables_cost_div({sl: probe_it}, tier=tier))
                if entry_s is None:
                    compat_unlimited.append((p_idx, unit_div, sc_name))
                else:
                    if any(
                        used_limited[ws].get(ck_s, 0) + delta_limited.get(ck_s, 0) >= int(entry_s.limit)
                        for ws in ws_ids
                    ):
                        continue
                    lg_s = entry_s.limit_group or ""
                    if lg_s and any(
                        used_groups[ws].get(lg_s, 0) + delta_groups.get(lg_s, 0) >= int(entry_s.limit) for ws in ws_ids
                    ):
                        continue
                    compat_limited.append((unit_div, sc_name, ck_s, lg_s))
            picked_sc: str | None = None
            for _p_idx, _u_div, sc_name in compat_unlimited:
                if slot_cap_div is not None and sc_needed > 0:
                    probe_it = copy.copy(it)
                    probe_it.augments = [*chosen, *([sc_name] * sc_needed)]
                    soc_div = float(econ.estimate_socketables_cost_div({sl: probe_it}, tier=tier))
                    if base_u_div + soc_div > float(slot_cap_div) + 1e-6:
                        continue
                picked_sc = sc_name
                break
            if picked_sc is not None:
                chosen.extend([picked_sc] * sc_needed)
            elif sc_needed > 0:
                # Try mixing affordable unique Limit-1 Soul Cores first, then repeat cheapest unlimited Soul Core.
                cur_cost_est = (
                    float(econ.estimate_socketables_cost_div({sl: copy.copy(it)}, tier=tier)) if chosen else 0.0
                )
                for u_div, sc_name, ck_s, lg_s in sorted(compat_limited):
                    if len(chosen) >= cap:
                        break
                    if any(used_limited[ws].get(ck_s, 0) + delta_limited.get(ck_s, 0) >= 1 for ws in ws_ids):
                        continue
                    if lg_s and any(used_groups[ws].get(lg_s, 0) + delta_groups.get(lg_s, 0) >= 1 for ws in ws_ids):
                        continue
                    if slot_cap_div is not None and base_u_div + cur_cost_est + u_div > float(slot_cap_div) + 1e-6:
                        continue
                    chosen.append(sc_name)
                    delta_limited[ck_s] = delta_limited.get(ck_s, 0) + 1
                    if lg_s:
                        delta_groups[lg_s] = delta_groups.get(lg_s, 0) + 1
                    cur_cost_est += u_div
                rem_sc = max(0, cap - len(chosen))
                if rem_sc > 0 and compat_unlimited:
                    # Fallback to cheapest legal unlimited Soul Core respecting slot_cap_div.
                    _cheapest_idx, cheapest_u_div, cheapest_sc = min(compat_unlimited, key=lambda t: (t[1], t[0]))
                    for _ in range(rem_sc):
                        if (
                            slot_cap_div is not None
                            and base_u_div + cur_cost_est + cheapest_u_div > float(slot_cap_div) + 1e-6
                        ):
                            break
                        chosen.append(cheapest_sc)
                        cur_cost_est += cheapest_u_div
        else:
            _slot_cap_div_ru = rp.TIER_PER_SLOT_DIV_CAP.get(tier) if not is_rare_it else None
            _base_u_div_ru = float(it.computed_global.get("_unique_price_div", 0.0) or 0.0) if not is_rare_it else 0.0
            _augs_all_ru = im.load_all_augments_data() if not is_rare_it else {}
            for rune_name in desired:
                if len(chosen) >= cap:
                    break
                if not _rune_allowed_on(rune_name, bdef.item_class, stage.char_lv):
                    continue
                if not is_rare_it:
                    _rec_ru = _augs_all_ru.get(rune_name)
                    if _rec_ru is not None and not bool(getattr(_rec_ru, "can_socket_in_unique", True)):
                        continue
                    try:
                        im.validate_augment_slot_compatibility(
                            rune_name,
                            bdef.item_class,
                            additional_slot_types=extra_slots,
                            base_item=bdef,
                            item_name=it.name,
                        )
                    except ValueError:
                        continue
                    if _slot_cap_div_ru is not None:
                        _probe_ru = copy.copy(it)
                        _probe_ru.augments = [*chosen, rune_name]
                        _soc_div_ru = float(econ.estimate_socketables_cost_div({sl: _probe_ru}, tier=tier))
                        if _base_u_div_ru + _soc_div_ru > float(_slot_cap_div_ru) + 1e-6:
                            continue
                ck = _canonical_aug_key(rune_name)
                entry = limited_reg.get(ck)
                if entry is not None:
                    if any(used_limited[ws].get(ck, 0) + delta_limited.get(ck, 0) >= int(entry.limit) for ws in ws_ids):
                        continue
                    if entry.limit_group and any(
                        used_groups[ws].get(entry.limit_group, 0) + delta_groups.get(entry.limit_group, 0)
                        >= int(entry.limit)
                        for ws in ws_ids
                    ):
                        continue
                chosen.append(rune_name)
                if entry is not None:
                    delta_limited[ck] = delta_limited.get(ck, 0) + 1
                    if entry.limit_group:
                        delta_groups[entry.limit_group] = delta_groups.get(entry.limit_group, 0) + 1
        if list(it.augments) == chosen:
            if is_rare_it:
                for ws in ws_ids:
                    for ck, cnt in delta_limited.items():
                        used_limited[ws][ck] = used_limited[ws].get(ck, 0) + cnt
                    for gk, cnt in delta_groups.items():
                        used_groups[ws][gk] = used_groups[ws].get(gk, 0) + cnt
            continue
        it_copy = copy.deepcopy(it)
        orig_ilvl = it_copy.ilvl
        it_copy.augments = chosen
        try:
            cat.finalize_unified_item(it_copy, base_def=bdef)
            if not stage.is_campaign:
                it_copy.ilvl = orig_ilvl
            items[sl] = it_copy
            for ws in ws_ids:
                for ck, cnt in delta_limited.items():
                    used_limited[ws][ck] = used_limited[ws].get(ck, 0) + cnt
                for gk, cnt in delta_groups.items():
                    used_groups[ws][gk] = used_groups[ws].get(gk, 0) + cnt
        except (KeyError, ValueError):
            if is_rare_it:
                for aug_k in it.augments:
                    ck_k = _canonical_aug_key(aug_k)
                    entry_k = limited_reg.get(ck_k)
                    if entry_k is not None:
                        for ws in ws_ids:
                            used_limited[ws][ck_k] = used_limited[ws].get(ck_k, 0) + 1
                            if entry_k.limit_group:
                                used_groups[ws][entry_k.limit_group] = used_groups[ws].get(entry_k.limit_group, 0) + 1


def _dedup_limited_augments(
    items: dict[str, im.LiteralItem],
    stage: StageSpec,
    *,
    priority_slot: str | None = None,
    ci_es_mode: bool = False,
    tri_ele: bool = False,
) -> None:
    """Enforce per-Weapon-Set Limited-to-N augment caps without mutating caller items in place."""
    limited_reg = val.load_limited_augments()
    if not limited_reg:
        return

    def _ws_sets(slot: str) -> tuple[int, ...]:
        if slot in ("Weapon1", "Offhand1"):
            return (1,)
        if slot in ("Weapon2", "Offhand2"):
            return (2,)
        if slot in ("Weapon3", "Offhand3"):
            return (3,)
        return (1, 2, 3)

    ordered: list[str] = []
    if priority_slot and priority_slot in items:
        ordered.append(priority_slot)
    ordered.extend(s for s in items if s != priority_slot)

    used_limited: dict[int, dict[str, int]] = {1: {}, 2: {}, 3: {}}
    used_groups: dict[int, dict[str, int]] = {1: {}, 2: {}, 3: {}}

    for sl in ordered:
        it = items[sl]
        if not it.augments:
            continue
        ws_ids = _ws_sets(sl)
        if it.rarity != "Rare":
            for rn in it.augments:
                ck = _canonical_aug_key(rn)
                entry = limited_reg.get(ck)
                if entry is None:
                    continue
                for ws in ws_ids:
                    used_limited[ws][ck] = used_limited[ws].get(ck, 0) + 1
                    if entry.limit_group:
                        used_groups[ws][entry.limit_group] = used_groups[ws].get(entry.limit_group, 0) + 1
            continue

        try:
            bdef = cat.get_base_def(it.base_name)
        except KeyError:
            bdef = None
        new_augs: list[str] = []
        changed = False
        for rn in it.augments:
            ck = _canonical_aug_key(rn)
            entry = limited_reg.get(ck)
            if entry is None:
                new_augs.append(rn)
                continue
            lim = int(entry.limit)
            grp = entry.limit_group
            fits = all(
                used_limited[ws].get(ck, 0) < lim and (not grp or used_groups[ws].get(grp, 0) < lim) for ws in ws_ids
            )
            if fits:
                new_augs.append(rn)
                for ws in ws_ids:
                    used_limited[ws][ck] = used_limited[ws].get(ck, 0) + 1
                    if grp:
                        used_groups[ws][grp] = used_groups[ws].get(grp, 0) + 1
            else:
                changed = True
                if bdef is not None:
                    has_ar_b = not (bdef.base_armour == 0 and (bdef.base_evasion > 0 or bdef.base_es > 0))
                    for fb in _rune_fallback_candidates(
                        bdef.item_class,
                        stage=stage,
                        ci_es_mode=ci_es_mode,
                        tri_ele=tri_ele,
                        has_armour=has_ar_b,
                    ):
                        if _canonical_aug_key(fb) not in limited_reg and _rune_allowed_on(
                            fb, bdef.item_class, stage.char_lv
                        ):
                            new_augs.append(fb)
                            break
        if changed:
            new_it = copy.deepcopy(it)
            orig_ilvl = new_it.ilvl
            new_it.augments = new_augs
            if bdef is not None:
                try:
                    cat.finalize_unified_item(new_it, base_def=bdef)
                    if not stage.is_campaign:
                        new_it.ilvl = orig_ilvl
                except (KeyError, ValueError):
                    pass
            items[sl] = new_it


_NON_CAMPAIGN_WEAPON_STYLES: tuple[str, ...] = (
    "phys_crit",
    "phys_as_crit",
    "phys_crit_critdmg",
    "tri_ele_crit",
    "ele_as_crit",
)
_MAGEBLOOD_LEGACY_COMBOS: tuple[tuple[str, ...], ...] = (
    ("Diamond", "Diamond", "Silver", "Bismuth"),
    ("Diamond", "Diamond", "Sulphur", "Bismuth"),
    ("Diamond", "Diamond", "Silver", "Sulphur"),
    ("Diamond", "Diamond", "Diamond", "Silver"),
    ("Diamond", "Diamond", "Gold", "Bismuth"),
    ("Diamond", "Diamond", "Quicksilver", "Bismuth"),
    ("Diamond", "Diamond", "Silver", "Quicksilver"),
    ("Silver", "Silver", "Quicksilver", "Bismuth"),
    ("Diamond", "Diamond", "Diamond", "Bismuth"),
    ("Diamond", "Diamond", "Diamond", "Quicksilver"),
    ("Diamond", "Diamond", "Bismuth", "Amethyst"),
    ("Silver", "Silver", "Silver", "Quicksilver"),
    ("Diamond", "Diamond", "Ruby", "Bismuth"),
    ("Diamond", "Diamond", "Sapphire", "Bismuth"),
    ("Diamond", "Diamond", "Topaz", "Bismuth"),
    ("Diamond", "Jade", "Quicksilver", "Bismuth"),
    ("Diamond", "Jade", "Silver", "Bismuth"),
    ("Diamond", "Jade", "Amethyst", "Bismuth"),
    ("Diamond", "Diamond", "Jade", "Bismuth"),
    ("Diamond", "Diamond", "Jade", "Quicksilver"),
)
_MAGIC_MB_PREFIX = "Mageblood ["


def _mageblood_legacy_key(legacies: Sequence[str]) -> str:
    return f"{_MAGIC_MB_PREFIX}{','.join(str(x) for x in legacies)}]"


def _parse_mageblood_legacy_key(name: str) -> tuple[str, ...] | None:
    if not (name.startswith(_MAGIC_MB_PREFIX) and name.endswith("]")):
        return None
    inner = name[len(_MAGIC_MB_PREFIX) : -1]
    legs = tuple(x.strip() for x in inner.split(",") if x.strip())
    if len(legs) != 4 or any(x not in im.MAGEBLOOD_LEGACY_BASE for x in legs):
        return None
    return legs


@functools.lru_cache(maxsize=1)
def _mageblood_supports_legacies_param() -> bool:
    try:
        return "legacies" in inspect.signature(cat.make_unified_mageblood).parameters
    except (TypeError, ValueError):
        return False


def _build_unified_mageblood(
    tier: str, *, slot: str = "Belt1", legacies: Sequence[str] | None = None
) -> im.LiteralItem:
    fn = cat.make_unified_mageblood
    if legacies is None:
        try:
            return fn(tier, slot=slot)
        except TypeError:
            return fn(tier)
    if _mageblood_supports_legacies_param():
        try:
            return fn(tier, slot=slot, legacies=tuple(legacies))
        except TypeError:
            return fn(tier, legacies=tuple(legacies))  # type: ignore[call-arg]
    mb = im.make_mageblood(tier, legacies=tuple(legacies), slot=slot)
    clean_lines = [
        ln.split("): ", 1)[1].strip() if (ln.startswith("Mageblood Legacy (") and "): " in ln) else ln
        for ln in mb.unique_lines
    ]
    item = im.LiteralItem(
        slot=slot,
        rarity="Unique",
        name=mb.name,
        base_name=mb.base_name,
        ilvl=mb.ilvl,
        quality=0,
        unique_lines=clean_lines,
        notes=mb.notes,
    )
    cat.finalize_unified_item(item, req_lv_override=mb.req_lv)
    return item


@functools.lru_cache(maxsize=8)
def _catalog_supports_rare_param(param: str) -> bool:
    try:
        return param in inspect.signature(cat.build_stage_rare_item).parameters
    except (TypeError, ValueError):
        return False


def _clamp_augments(slot: str, base_name: str, augments: Sequence[str]) -> tuple[str, ...]:
    """Clamp augments to the base item's ordinary (uncorrupted) Artificer socket cap."""
    if not augments:
        return ()
    try:
        bdef = cat.get_base_def(base_name)
    except KeyError:
        return tuple(augments)
    caps = val.get_augment_socket_caps(bdef.item_class, slot)
    cap = int(caps[0]) if caps is not None else 0
    return tuple(augments)[: max(0, cap)]


def _build_stage_rare_item(
    *args: Any,
    es_hybrid_mode: bool = False,
    allow_chaos_mana_leech: bool = False,
    **kwargs: Any,
) -> im.LiteralItem:
    if "augments" in kwargs and len(args) >= 2:
        kwargs["augments"] = _clamp_augments(str(args[0]), str(args[1]), kwargs["augments"])
    if _catalog_supports_rare_param("es_hybrid_mode"):
        kwargs["es_hybrid_mode"] = bool(es_hybrid_mode)
    if _catalog_supports_rare_param("allow_chaos_mana_leech"):
        kwargs["allow_chaos_mana_leech"] = bool(allow_chaos_mana_leech)
    return cat.build_stage_rare_item(*args, **kwargs)


def _stage_flasks_and_charms(stage: StageSpec, *, charm_slots: int = 1) -> dict[str, im.LiteralItem]:
    fn = getattr(cat, "build_stage_flasks_and_charms", None)
    if not callable(fn):
        return {}
    try:
        out = fn(stage, stage.char_lv, charm_slots=max(1, int(charm_slots)))
    except TypeError:
        try:
            out = fn(stage, stage.char_lv)
        except TypeError:
            out = fn(stage)
    return {str(k): v for k, v in dict(out).items()} if isinstance(out, Mapping) else {}


def _has_chaos_mana_leech(state: sim.BuildState) -> bool:
    return ("25781" in state.asc_nodes) or any(it.name == "Original Sin" for it in state.items.values())


def _infer_es_hybrid_mode(state: sim.BuildState, *, ci_es_mode: bool) -> bool:
    if ci_es_mode:
        return False
    for sl in ("BodyArmour1", "Helm1", "Gloves1", "Boots1", "Amulet1"):
        it = state.items.get(sl)
        if it is None or it.rarity != "Rare":
            continue
        has_es = any("Energy Shield" in a.text for a in it.affixes)
        has_life = any("maximum Life" in a.text for a in it.affixes)
        if has_es and has_life:
            return True
    return False


def _attrs_jointly_satisfiable(
    req_s: int, req_d: int, req_i: int, fixed_s: int, fixed_d: int, fixed_i: int, travel_pts: int
) -> bool:
    return max(0, int(req_s) - int(fixed_s)) + max(0, int(req_d) - int(fixed_d)) + max(
        0, int(req_i) - int(fixed_i)
    ) <= int(travel_pts)


def _satisfiable_attr_budget_detail(state: sim.BuildState) -> tuple[int, int, int, int]:
    """Return ``(fixed_str, fixed_dex, fixed_int, travel_points)`` across active weapon sets without unioning disjoint WS travel nodes."""
    raw = tg.load_raw_tree()["nodes"]
    sh_travel = {str(n) for n in state.shared_nodes if raw.get(str(n), {}).get("isGenericAttribute")}
    w1_travel = {str(n) for n in state.ws1_nodes if raw.get(str(n), {}).get("isGenericAttribute")}
    w2_travel = {str(n) for n in state.ws2_nodes if raw.get(str(n), {}).get("isGenericAttribute")}
    w3_travel = {str(n) for n in state.ws3_nodes if raw.get(str(n), {}).get("isGenericAttribute")}
    all_active = sh_travel | w1_travel | w2_travel | w3_travel
    empty = copy.copy(state)
    empty.travel_map = dict.fromkeys(all_active, "none")
    has3 = "Weapon3" in state.items or "Offhand3" in state.items or bool(state.ws3_nodes)
    ws_stats = [sim.resolve_character_stats(empty, 1), sim.resolve_character_stats(empty, 2)]
    ws_travel_counts = [len(sh_travel | w1_travel), len(sh_travel | w2_travel)]
    if has3:
        ws_stats.append(sim.resolve_character_stats(empty, 3))
        ws_travel_counts.append(len(sh_travel | w3_travel))
    fixed_s = min(w.strength for w in ws_stats)
    fixed_d = min(w.dexterity for w in ws_stats)
    fixed_i = min(w.intelligence for w in ws_stats)
    travel_pts = 5 * min(ws_travel_counts)
    return int(fixed_s), int(fixed_d), int(fixed_i), int(travel_pts)


def _satisfiable_attr_budget(state: sim.BuildState) -> tuple[int, int, int]:
    """Fixed non-travel attributes + 5 per min-active-WS generic neutral-attribute travel node."""
    fs, fd, fi, tpts = _satisfiable_attr_budget_detail(state)
    return (fs + tpts, fd + tpts, fi + tpts)


@functools.cache
def _is_ci_fatal_base(base_name: str) -> bool:
    try:
        bdef = cat.get_base_def(base_name)
    except KeyError:
        return False
    for ln in bdef.implicit_lines:
        low = ln.lower()
        if ("life cost" in low and "mana" in low) or ("bypasses" in low and "energy shield" in low):
            return True
        loc_d: dict[str, float] = {}
        glob_d: dict[str, float] = {}
        try:
            im.parse_mod_line(ln, False, False, loc_d, glob_d)
        except ValueError:
            continue
        if (
            float(glob_d.get("mana_cost_to_life_pct", 0.0) or 0.0) > 0.0
            or float(glob_d.get("spell_mana_cost_to_life_pct", 0.0) or 0.0) > 0.0
            or float(glob_d.get("damage_bypasses_es_pct", 0.0) or 0.0) > 0.0
        ):
            return True
    return False


def _assemble_stage_items(
    spec: BuildSpec,
    stage: StageSpec,
    *,
    archetype: str,
    weapon_base: str,
    dual_wield: bool = False,
    offhand_weapon_base: str | None = None,
    unique_overrides: Mapping[str, str] | None = None,
    amulet_base: str | None = None,
    ring1_base: str | None = None,
    ring2_base: str | None = None,
    belt_base: str | None = None,
    need_mana_leech: bool = True,
    need_life_leech: bool = False,
    anoint_node: str | None = None,
    anoint_name: str | None = None,
    rune_profile: str = "balanced",
    ws3_offhand: str | None = None,
    max_attrs: tuple[int, int, int] | None = None,
    weapon_style: str = "phys_crit",
    ci_es_mode: bool = False,
    es_hybrid_mode: bool = False,
    chaos_mana_leech_active: bool = False,
) -> dict[str, im.LiteralItem]:
    """Assemble a 100% Priority-1 & ``core.roll_policy`` legal full gear loadout for ``stage``."""
    u_ov = dict(unique_overrides or {})
    if u_ov.get("Ring1") and u_ov.get("Ring1") == u_ov.get("Ring2"):
        u_ov.pop("Ring2", None)
    if u_ov.get("Ring1") == "Original Sin" and "Ring2" not in u_ov:
        u_ov["Ring2"] = u_ov.pop("Ring1")
    u_slots = (
        "Weapon1",
        "Offhand1",
        "Offhand3",
        *_ARMOUR_SLOTS,
        *_JEWELLERY_SLOTS,
        "LifeFlask1",
        "ManaFlask1",
        "Charm1",
    )
    u_by = {sl: {u.name: u for u in cat.legal_uniques_for_stage(sl, stage, spec)} for sl in u_ov if sl in u_slots}
    tier, max_lv = stage.tier, min(stage.ilvl_cap, stage.char_lv)

    def _override_item(sl: str, name: str) -> im.LiteralItem | None:
        if name in u_by.get(sl, {}):
            return u_by[sl][name].builder(tier)
        if sl == "Belt1" and name.startswith("Mageblood"):
            legs = _parse_mageblood_legacy_key(name)
            try:
                return _build_unified_mageblood(tier, slot=sl, legacies=legs)
            except (ValueError, KeyError):
                return None
        return None

    items: dict[str, im.LiteralItem] = {}
    w_ov = _override_item("Weapon1", u_ov["Weapon1"]) if "Weapon1" in u_ov else None
    if w_ov is not None:
        items["Weapon1"] = w_ov
    else:
        items["Weapon1"] = _build_stage_rare_item(
            "Weapon1",
            weapon_base,
            stage,
            archetype,
            augments=(),
            weapon_style=weapon_style,
            ci_es_mode=ci_es_mode,
            es_hybrid_mode=es_hybrid_mode,
        )
    w_cls = cat.get_base_def(items["Weapon1"].base_name).item_class
    if dual_wield and spec.dual_wield_allowed and w_cls not in _TWO_HAND_CLASSES:
        oh_ov = _override_item("Offhand1", u_ov["Offhand1"]) if "Offhand1" in u_ov else None
        if oh_ov is not None:
            items["Offhand1"] = oh_ov
        else:
            oh_base = offhand_weapon_base or weapon_base
            try:
                oh_cls = cat.get_base_def(oh_base).item_class
            except KeyError:
                oh_cls = ""
            if oh_cls not in im.WEAPON_CLASSES or oh_cls in _TWO_HAND_CLASSES:
                oh_base = weapon_base
            items["Offhand1"] = _build_stage_rare_item(
                "Offhand1",
                oh_base,
                stage,
                archetype,
                augments=(),
                weapon_style=weapon_style,
                ci_es_mode=ci_es_mode,
                es_hybrid_mode=es_hybrid_mode,
            )

    _w1_it = items.get("Weapon1")
    _w1_ele_dom = weapon_style in ("tri_ele_crit", "ele_as_crit") or (
        _w1_it is not None
        and float(_w1_it.computed_local.get("edps", 0.0) or 0.0) > float(_w1_it.computed_local.get("pdps", 0.0) or 0.0)
    )
    _chaos_leech_ok = bool(chaos_mana_leech_active or ("Original Sin" in u_ov.values()))
    _eff_mana_leech = bool(need_mana_leech and (not _w1_ele_dom or _chaos_leech_ok))

    suffs: dict[str, tuple[str, ...]] = {}
    if tier not in rp.GENERIC_ONLY_RARE_TIERS:
        gl_s = ("attack_speed", "crit_chance")
        r1_s = (
            ("all_ele_res", "mana_leech", "fire_res")
            if _eff_mana_leech
            else ("all_ele_res", "mana_regen", "int" if ci_es_mode else "fire_res")
        )
        r2_s = (
            (
                ("all_ele_res", "mana_leech", "int")
                if (_eff_mana_leech and "Ring1" in u_ov)
                else ("all_ele_res", "int", "mana_regen")
            )
            if ci_es_mode
            else (
                ("all_ele_res", "mana_leech", "life_leech" if need_life_leech else "chaos_res")
                if (_eff_mana_leech and "Ring1" in u_ov)
                else ("all_ele_res", "chaos_res", "life_leech" if need_life_leech else "life_regen")
            )
        )
        suffs = {
            "BodyArmour1": ("fire_res", "cold_res", "light_res"),
            "Helm1": ("cold_res", "int") if ci_es_mode else ("cold_res", "light_res"),
            "Gloves1": gl_s,
            "Boots1": ("light_res", "fire_res", "cold_res"),
            "Amulet1": ("all_ele_res",),
            "Ring1": r1_s,
            "Ring2": r2_s,
            "Belt1": ("fire_res", "cold_res", "light_res" if ci_es_mode else "life_regen"),
        }

    arm_augs: dict[str, tuple[str, ...]] = dict.fromkeys(_ARMOUR_SLOTS, ())
    for sl in _ARMOUR_SLOTS:
        u_it = _override_item(sl, u_ov[sl]) if sl in u_ov else None
        if u_it is not None:
            items[sl] = u_it
            continue
        bases = cat.legal_armour_bases(sl, archetype, max_lv) or cat.legal_armour_bases(sl, "ar", max_lv)
        if bases and max_attrs is not None:
            ms, md, mi = max_attrs
            fit = [b for b in bases if b.req_str <= ms and b.req_dex <= md and b.req_int <= mi]
            if not fit or fit[0].req_lv < max(1, max_lv // 2):
                alt_a = [b for a in ALL_ARMOUR_ARCHETYPES for b in cat.legal_armour_bases(sl, a, max_lv)]
                alt_fit = sorted(
                    [b for b in alt_a if b.req_str <= ms and b.req_dex <= md and b.req_int <= mi],
                    key=lambda b: (b.req_lv, b.base_armour + b.base_evasion + b.base_es),
                    reverse=True,
                )
                if alt_fit and (not fit or alt_fit[0].req_lv > fit[0].req_lv):
                    fit = alt_fit
            bases = fit or sorted(bases, key=lambda b: (b.req_str + b.req_dex + b.req_int, -b.req_lv))
        if bases:
            items[sl] = _build_stage_rare_item(
                sl,
                bases[0].base_name,
                stage,
                archetype,
                augments=arm_augs[sl],
                suffix_tags=suffs.get(sl, ()),
                weapon_style=weapon_style,
                ci_es_mode=ci_es_mode,
                es_hybrid_mode=es_hybrid_mode,
            )

    def _pj(req: str | None, pool: list[str], idx: int, fb: str) -> str:
        return (
            req
            if (req and cat.get_base_def(req).req_lv <= max_lv)
            else (pool[idx] if len(pool) > idx else (pool[0] if pool else fb))
        )

    am_p, rg_p, bl_p = (
        _legal_jewellery_bases("Amulets", max_lv),
        _legal_jewellery_bases("Rings", max_lv),
        _legal_jewellery_bases("Belts", max_lv),
    )
    if ci_es_mode:
        am_p = [b for b in am_p if not _is_ci_fatal_base(b)]
        rg_p = [b for b in rg_p if not _is_ci_fatal_base(b)]
        bl_p = [b for b in bl_p if not _is_ci_fatal_base(b)]
        if amulet_base and _is_ci_fatal_base(amulet_base):
            amulet_base = None
        if ring1_base and _is_ci_fatal_base(ring1_base):
            ring1_base = None
        if ring2_base and _is_ci_fatal_base(ring2_base):
            ring2_base = None
        if belt_base and _is_ci_fatal_base(belt_base):
            belt_base = None
    r1_b = _pj(ring1_base, rg_p, 0, "Ring")
    for sl, jb in (
        ("Amulet1", _pj(amulet_base, am_p, 0, "Amber Amulet")),
        ("Ring1", r1_b),
        ("Ring2", _pj(ring2_base, rg_p, 1, r1_b)),
        ("Belt1", _pj(belt_base, bl_p, 0, "Rawhide Belt")),
    ):
        an_n = anoint_node if (sl == "Amulet1" and not stage.is_campaign) else None
        an_nm = anoint_name if an_n else None
        u_it = _override_item(sl, u_ov[sl]) if sl in u_ov else None
        if u_it is not None:
            if an_n:
                u_it.anoint_node, u_it.anoint_name = an_n, an_nm
            items[sl] = u_it
        else:
            items[sl] = _build_stage_rare_item(
                sl,
                jb,
                stage,
                archetype,
                suffix_tags=suffs.get(sl, ()),
                anoint_node=an_n,
                anoint_name=an_nm,
                weapon_style=weapon_style,
                ci_es_mode=ci_es_mode,
                es_hybrid_mode=es_hybrid_mode,
                allow_chaos_mana_leech=_chaos_leech_ok,
            )

    # Always provide stage-legal flasks & charm(s); preserve baseline Thawing Charm in Charm2 when belt has >=2 slots.
    belt_cslots = cat.belt_charm_slots(items.get("Belt1"))
    base_fc = _stage_flasks_and_charms(stage, charm_slots=belt_cslots)
    for sl, base_it in base_fc.items():
        items[sl] = base_it
    baseline_charm1 = base_fc.get("Charm1")
    for sl in ("LifeFlask1", "ManaFlask1", "Charm1"):
        if sl in u_ov:
            u_it = _override_item(sl, u_ov[sl])
            if u_it is not None:
                items[sl] = u_it
    if (
        belt_cslots >= 2
        and "Charm1" in u_ov
        and "Charm1" in items
        and items["Charm1"].rarity == "Unique"
        and baseline_charm1 is not None
    ):
        ch2 = copy.deepcopy(baseline_charm1)
        ch2.slot = "Charm2"
        items["Charm2"] = ch2

    if ws3_offhand:
        u_it3 = _override_item("Offhand3", ws3_offhand)
        if u_it3 is not None:
            items["Offhand3"] = u_it3
        elif ws3_offhand == "rare_buckler":
            bks = sorted(
                (b for b in cat.all_base_items().values() if b.item_class == "Bucklers" and b.req_lv <= max_lv),
                key=lambda b: (b.req_lv, b.base_evasion),
                reverse=True,
            )
            if bks:
                items["Offhand3"] = _build_stage_rare_item("Offhand3", bks[0].base_name, stage, archetype)
        if "Offhand3" in items and "Weapon3" not in items:
            if w_cls not in _TWO_HAND_CLASSES:
                items["Weapon3"] = copy.deepcopy(items["Weapon1"])
                items["Weapon3"].slot = "Weapon3"
            elif one_h := [
                b
                for b in cat.legal_weapon_bases(spec.allowed_weapon_classes, max_lv, stage=stage)
                if b.item_class not in _TWO_HAND_CLASSES
            ]:
                items["Weapon3"] = _build_stage_rare_item("Weapon3", one_h[0].base_name, stage, archetype)

    _apply_stage_runes(
        items,
        stage,
        spec,
        archetype=archetype,
        rune_profile=rune_profile,
        weapon_style=weapon_style,
        ci_es_mode=ci_es_mode,
        es_hybrid_mode=es_hybrid_mode,
    )
    return items


def _resolve_ws_stats_for_res(cur: sim.BuildState) -> list[sim.CharacterStats]:
    """Resolve only per-WS character stats mirroring ``sim.evaluate_build_state``'s WS-sharing rules."""
    ws1 = sim.resolve_character_stats(cur, weapon_set=1)

    def _ws_same(w: int, nodes: tuple[str, ...]) -> bool:
        return (
            cur.ws1_nodes == nodes
            and f"Weapon{w}" not in cur.items
            and f"Offhand{w}" not in cur.items
            and cur.asc_choices.get("ws1_mastery") == cur.asc_choices.get(f"ws{w}_mastery")
            and sim._has_self_curse_support(cur, 1) == sim._has_self_curse_support(cur, w)
            and all(
                (1 in e.weapon_sets) == (w in e.weapon_sets)
                for e in cur.skills
                if e.enabled and (cat.load_skill_spec(e.name).is_persistent or e.role in ("spirit", "herald", "banner"))
            )
        )

    ws2_same = _ws_same(2, cur.ws2_nodes)
    ws2 = replace(ws1, weapon_set=2) if ws2_same else sim.resolve_character_stats(cur, weapon_set=2)
    has_ws3 = ws1.has_manifold_master or bool(cur.ws3_nodes) or "Weapon3" in cur.items or "Offhand3" in cur.items
    ws3_same = has_ws3 and not cur.ws3_nodes and _ws_same(3, ())
    ws3 = (
        (replace(ws1, weapon_set=3) if ws3_same else sim.resolve_character_stats(cur, weapon_set=3))
        if has_ws3
        else None
    )
    return [ws1, ws2] + ([ws3] if ws3 is not None else [])


_SIM_EVALUATE_BUILD_STATE = sim.evaluate_build_state


def _repair_late_resistances(
    state: sim.BuildState,
    archetype: str,
    *,
    extra_target_res: Mapping[str, float] | None = None,
    es_hybrid_mode: bool | None = None,
    allow_chaos_mana_leech: bool | None = None,
) -> sim.BuildState:
    if not state.stage.require_ele_res_cap:
        return state
    cur = copy.copy(state)
    cur.items = dict(state.items)
    ex = extra_target_res or {}
    tgts = {k: 75.0 + float(ex.get(k, 0.0)) for k in ("fire", "cold", "light")}
    _, rw = sim.sc.campaign_ledger(cur.stage.char_lv, choices=cur.campaign_choices)

    def _get_ws_list(st_c: sim.BuildState) -> list[sim.CharacterStats]:
        if sim.evaluate_build_state is _SIM_EVALUATE_BUILD_STATE:
            return _resolve_ws_stats_for_res(st_c)
        r_c = sim.evaluate_build_state(st_c)
        return [r_c.ws1_stats, r_c.ws2_stats] + ([r_c.ws3_stats] if r_c.ws3_stats is not None else [])

    limited_reg = val.load_limited_augments()

    def _is_limited_aug(an: str) -> bool:
        return _canonical_aug_key(an) in limited_reg

    ws_list = _get_ws_list(cur)
    for _ in range(6):
        f_g = max(0.0, tgts["fire"] - (min(w.fire_res_raw for w in ws_list) + rw.net_res_pct["fire"]))
        c_g = max(0.0, tgts["cold"] - (min(w.cold_res_raw for w in ws_list) + rw.net_res_pct["cold"]))
        l_g = max(0.0, tgts["light"] - (min(w.light_res_raw for w in ws_list) + rw.net_res_pct["lightning"]))
        gaps = sorted(
            [
                ("fire_res", _res_rune_for_level("fire", cur.stage.char_lv), f_g),
                ("cold_res", _res_rune_for_level("cold", cur.stage.char_lv), c_g),
                ("light_res", _res_rune_for_level("light", cur.stage.char_lv), l_g),
            ],
            key=lambda x: -x[2],
        )
        if gaps[0][2] <= 1e-6:
            return cur
        need_t, need_r, done = gaps[0][0], gaps[0][1], False
        ci_rep = sim.KS_CHAOS_INOCULATION in set(cur.shared_nodes)
        es_hyb_rep = _infer_es_hybrid_mode(cur, ci_es_mode=ci_rep) if es_hybrid_mode is None else bool(es_hybrid_mode)
        cml_rep = _has_chaos_mana_leech(cur) if allow_chaos_mana_leech is None else bool(allow_chaos_mana_leech)
        w1_rep = cur.items.get("Weapon1")
        ws_rep = (
            "tri_ele_crit"
            if (w1_rep and w1_rep.computed_local.get("edps", 0.0) > w1_rep.computed_local.get("pdps", 0.0))
            else "phys_crit"
        )
        # Step 1: Non-destructive augment swap (replaces a non-Limited augment without wiping core affixes).
        for sl in ("Helm1", "BodyArmour1", "Boots1", "Gloves1"):
            it = cur.items.get(sl)
            if it is None or it.rarity != "Rare" or need_r in it.augments:
                continue
            bdef = cat.get_base_def(it.base_name)
            if not _rune_allowed_on(need_r, bdef.item_class, cur.stage.char_lv):
                continue
            caps = val.get_augment_socket_caps(bdef.item_class, sl)
            is_corr_it = bool(getattr(it, "is_corrupted", False) or it.corrupted)
            cap = (
                max(len(it.augments), int(caps[1]))
                if (caps is not None and is_corr_it)
                else (int(caps[0]) if caps is not None else 0)
            )
            if cap <= 0:
                continue
            cur_augs = list(it.augments)
            if len(cur_augs) < cap:
                new_augs = [*cur_augs, need_r]
            else:
                rep_idx = next(
                    (idx for idx in range(len(cur_augs) - 1, -1, -1) if not _is_limited_aug(cur_augs[idx])), None
                )
                if rep_idx is None:
                    continue
                new_augs = list(cur_augs)
                new_augs[rep_idx] = need_r
            it_sw = copy.deepcopy(it)
            orig_ilvl = it_sw.ilvl
            it_sw.augments = new_augs
            try:
                cat.finalize_unified_item(it_sw, base_def=bdef)
                if not cur.stage.is_campaign:
                    it_sw.ilvl = orig_ilvl
                cur.items[sl] = it_sw
                done = True
                break
            except (KeyError, ValueError):
                continue
        # Step 2: If augment swap did not apply, rebuild an armour/jewellery rare while preserving Limited augments & core suffixes.
        if not done:
            for sl in ("Helm1", "BodyArmour1", "Boots1", "Gloves1"):
                it = cur.items.get(sl)
                if it is None or it.rarity != "Rare":
                    continue
                bdef = cat.get_base_def(it.base_name)
                if not _rune_allowed_on(need_r, bdef.item_class, cur.stage.char_lv):
                    continue
                caps = val.get_augment_socket_caps(bdef.item_class, sl)
                is_corr_it = bool(getattr(it, "is_corrupted", False) or it.corrupted)
                cap = (
                    max(len(it.augments), int(caps[1]))
                    if (caps is not None and is_corr_it)
                    else (int(caps[0]) if caps is not None else 0)
                )
                if cap <= 0:
                    continue
                kept_lim = [a for a in it.augments if _is_limited_aug(a)]
                augs = tuple(dict.fromkeys((*kept_lim, need_r, *it.augments)))[:cap]
                preserved_suffs: list[str] = [need_t, gaps[1][0]]
                if sl == "Gloves1" and float(it.computed_global.get("inc_as", 0.0) or 0.0) > 0.0:
                    preserved_suffs.append("attack_speed")
                elif float(it.computed_global.get("item_rarity", 0.0) or 0.0) > 0.0:
                    preserved_suffs.append("item_rarity")
                else:
                    preserved_suffs.append(gaps[2][0])
                cur.items[sl] = _build_stage_rare_item(
                    sl,
                    it.base_name,
                    cur.stage,
                    archetype,
                    augments=augs,
                    suffix_tags=tuple(dict.fromkeys(preserved_suffs))[:3],
                    weapon_style=ws_rep,
                    ci_es_mode=ci_rep,
                    es_hybrid_mode=es_hyb_rep,
                    allow_chaos_mana_leech=cml_rep,
                )
                done = True
                break
        if not done:
            for sl in ("Belt1", "Ring2", "Ring1", "Amulet1"):
                if (it := cur.items.get(sl)) is not None and it.rarity == "Rare":
                    j_suffs: list[str] = ["all_ele_res", need_t]
                    if float(it.computed_global.get("phys_mana_leech", 0.0) or 0.0) > 0.0:
                        j_suffs.append("mana_leech")
                    elif float(it.computed_global.get("item_rarity", 0.0) or 0.0) > 0.0:
                        j_suffs.append("item_rarity")
                    else:
                        j_suffs.append(gaps[1][0])
                    cur.items[sl] = _build_stage_rare_item(
                        sl,
                        it.base_name,
                        cur.stage,
                        archetype,
                        augments=it.augments,
                        suffix_tags=tuple(dict.fromkeys(j_suffs))[:3],
                        anoint_node=it.anoint_node,
                        anoint_name=it.anoint_name,
                        weapon_style=ws_rep,
                        ci_es_mode=ci_rep,
                        es_hybrid_mode=es_hyb_rep,
                        allow_chaos_mana_leech=cml_rep,
                    )
                    break
        ws_list = _get_ws_list(cur)
    return cur


def _build_carry_forward_state(
    prev_result: UnifiedStageResult, stage: StageSpec, config: OptimizerConfig, *, deadline: float | None = None
) -> tuple[sim.BuildState, sim.SimResult] | None:
    """Build a legal upgraded carry-forward candidate from ``prev_result.state`` for ``stage`` (candidate #0)."""
    prev_st = prev_result.state
    cand = copy.copy(prev_st)
    cand.stage, cand.items = stage, copy.deepcopy(prev_st.items)
    # Strip any globally banned unique before evaluating the carried stage.
    ue_cf = _load_uniques_engine()
    banned_uqs = set(getattr(ue_cf, "BANNED_UNIQUES", ()) or ()) if ue_cf is not None else set()
    if banned_uqs:
        cf_arch0 = str(
            prev_result.search_metadata.get("selected_armour_archetype") or cand.spec.default_armour_archetypes[0]
        )
        for b_sl, b_it in list(cand.items.items()):
            if b_it is not None and b_it.rarity == "Unique" and b_it.name in banned_uqs:
                cand.items[b_sl] = _build_stage_rare_item(b_sl, b_it.base_name, stage, cf_arch0)
    pw1_s, pw2_s = sim.resolve_character_stats(prev_st, 1), sim.resolve_character_stats(prev_st, 2)
    ps_a, pd_a, pi_a = (
        min(pw1_s.strength, pw2_s.strength),
        min(pw1_s.dexterity, pw2_s.dexterity),
        min(pw1_s.intelligence, pw2_s.intelligence),
    )
    new_skills: list[sim.EquippedSkill] = []
    for eq in prev_st.skills:
        sp_e = cat.load_skill_spec(eq.name)
        is_sp_e = sp_e.is_persistent or sp_e.reservation_spirit > 0
        allow_c21 = stage.tier == "chase" and eq.role in ("boss", "clear")
        fit_lv = (
            _max_attr_fitting_gem_lv(
                eq.name,
                stage,
                ps_a,
                pd_a,
                pi_a,
                is_ascendancy_granted=eq.is_ascendancy_granted,
                allow_corrupt_21=allow_c21,
            )
            if is_sp_e
            else _max_gem_lv_for_stage(eq.name, stage.char_lv, allow_corrupt_21=allow_c21)
        )
        new_skills.append(
            replace(
                eq,
                gem_lv=13 if eq.name == "Infernal Step" else max(eq.gem_lv, fit_lv),
                quality=_skill_quality(sp_e, stage),
            )
        )
    cand.skills = tuple(
        eq
        for eq in new_skills
        if not (
            eq.name == "Infernal Step"
            and (
                stage.char_lv < 54
                or not any(it is not None and it.name == "Oro's Sacrifice" for it in cand.items.values())
            )
        )
    )
    # Declaratively upgrade carried weapon & active skills when stage skill limits tighten across transitions.
    clr_allowed_cf = tuple(getattr(stage, "allowed_clear_skills", ()) or ())
    clr_banned_cf = tuple(getattr(stage, "banned_clear_skills", ()) or ())
    boss_allowed_cf = tuple(getattr(stage, "allowed_boss_skills", ()) or ())
    boss_banned_cf = tuple(getattr(stage, "banned_boss_skills", ()) or ())
    if clr_allowed_cf or clr_banned_cf or boss_allowed_cf or boss_banned_cf:
        clr_cur = sim._select_primary_skill(cand, "clear", 1)
        boss_cur = sim._select_primary_skill(cand, "boss", 2)
        viol_clr = (clr_allowed_cf and (clr_cur is None or clr_cur.name not in clr_allowed_cf)) or (
            clr_banned_cf and clr_cur is not None and clr_cur.name in clr_banned_cf
        )
        viol_boss = (boss_allowed_cf and (boss_cur is None or boss_cur.name not in boss_allowed_cf)) or (
            boss_banned_cf and boss_cur is not None and boss_cur.name in boss_banned_cf
        )
        if viol_clr or viol_boss:
            clr_req_cls, boss_req_cls = _required_stage_weapon_classes(stage)
            need_w_cls = boss_req_cls | clr_req_cls
            cf_arch_w = str(
                prev_result.search_metadata.get("selected_armour_archetype") or cand.spec.default_armour_archetypes[0]
            )
            wbs_cf = cat.legal_weapon_bases(
                cand.spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv), stage=stage
            )
            w1_cur_cf = cand.items.get("Weapon1")
            w1_cls_cf = _item_weapon_class(w1_cur_cf)
            if boss_req_cls and w1_cls_cf not in boss_req_cls:
                boss_wbs = [wb for wb in wbs_cf if wb.item_class in boss_req_cls]
                if boss_wbs:
                    rep_w = _build_stage_rare_item("Weapon2", boss_wbs[0].base_name, stage, cf_arch_w)
                    if (
                        clr_req_cls
                        and w1_cls_cf in clr_req_cls
                        and w1_cur_cf is not None
                        and w1_cur_cf.name == "Oro's Sacrifice"
                    ):
                        cand.items = {**cand.items, "Weapon2": rep_w}
                        cand.items.pop("Offhand2", None)
                    else:
                        cand.items = {
                            **cand.items,
                            "Weapon1": _build_stage_rare_item("Weapon1", boss_wbs[0].base_name, stage, cf_arch_w),
                        }
                        if boss_wbs[0].item_class in _TWO_HAND_CLASSES:
                            cand.items.pop("Offhand1", None)
            elif need_w_cls and w1_cls_cf not in need_w_cls:
                fit_cls_wbs = [wb for wb in wbs_cf if wb.item_class in need_w_cls]
                if fit_cls_wbs:
                    cand.items = {
                        **cand.items,
                        "Weapon1": _build_stage_rare_item("Weapon1", fit_cls_wbs[0].base_name, stage, cf_arch_w),
                    }
                    if fit_cls_wbs[0].item_class in _TWO_HAND_CLASSES:
                        cand.items.pop("Offhand1", None)
            if stage.char_lv < 54 or not any(
                it is not None and it.name == "Oro's Sacrifice" for it in cand.items.values()
            ):
                cand.skills = tuple(eq for eq in cand.skills if eq.name != "Infernal Step")
            cand, _ = _optimize_active_skills(cand, config, prev_skills=prev_st.skills)
    if stage.asc_pts > _paid_asc_count(cand.asc_nodes) and cand.spec.allowed_ascendancies:
        if cand.ascendancy_id:
            pan = set(cand.asc_nodes)
            all_subs = [s for s in _ascendancy_subtrees(cand.ascendancy_id, stage.asc_pts) if pan.issubset(set(s))]
            subs = [s for s in all_subs if not dead_ascendancy_node_ids(s, cand.skills, cand.items)] or all_subs
            best_a: tuple[sim.BuildState, sim.SimResult] | None = None
            for sub in subs[: (8 if config.mode == "fast" else len(subs))]:
                if _paid_asc_count(sub) > stage.asc_pts:
                    continue
                for _effects, var_ch in _asc_variant_states(sub, max_states=4 if config.mode == "fast" else 12):
                    ts = copy.copy(cand)
                    ts.asc_nodes = sub
                    ts.asc_choices = {**cand.asc_choices, **var_ch}
                    tr = sim.evaluate_build_state(ts)
                    if best_a is None or _is_strictly_better(
                        tr, best_a[1], tol=0.0, min_fun=int(getattr(stage, "min_fun_criteria", 0) or 0)
                    ):
                        best_a = (ts, tr)
            if best_a is not None:
                cand = best_a[0]
        else:
            ca, _ = _optimize_ascendancy(cand, config, prev_result=prev_result, deadline=deadline)
            if _paid_asc_count(ca.asc_nodes) >= _paid_asc_count(cand.asc_nodes):
                cand = ca

    disc_n = len(cand.disconnected_nodes)
    cur_pts = len(cand.shared_nodes) + disc_n + max(len(cand.ws1_nodes), len(cand.ws2_nodes), len(cand.ws3_nodes))
    dead_p = dead_archetype_node_ids(cand.spec, cand.skills, items=cand.items)
    has_d = bool(set(cand.shared_nodes) & dead_p) and (
        stage.max_respec_from_prev is None or stage.max_respec_from_prev > 0
    )
    eff_budget = _eff_passive_budget(stage, cand.asc_nodes)
    if cur_pts < eff_budget or has_d:
        has_wc = any(eq.enabled and cat.load_skill_spec(eq.name).is_warcry for eq in cand.skills)
        g, ns = _preparsed_tree_node_stats(
            cand.spec.class_name,
            cand.ascendancy_id,
            cand.spec.tree_root,
            cand.spec.build_id,
            cand.spec.allowed_weapon_classes,
            is_dual_wield=_is_dw_equipped(cand.items),
            uses_warcry=has_wc,
        )
        eff_budget = _eff_passive_budget(stage, cand.asc_nodes, g)
        bsh = [n for n in cand.shared_nodes if n not in dead_p] if has_d else list(cand.shared_nodes)
        if (
            has_d
            and stage.max_respec_from_prev is not None
            and len(set(cand.shared_nodes) - set(bsh)) > int(stage.max_respec_from_prev)
        ):
            bsh = list(cand.shared_nodes)
        if not prog.verify_connected(set(bsh), cand.spec.tree_root, g.adj):
            bsh = list(cand.shared_nodes)
        forb = (
            set(scoring.BANNED_PLAYFEEL_KEYSTONES)
            | set(dead_p)
            | set(cand.ws1_nodes)
            | set(cand.ws2_nodes)
            | set(cand.ws3_nodes)
        ) - set(bsh)
        forb.update(str(n) for n in cand.disconnected_nodes)
        if stage.act_num == 1:
            forb.update(k for k, nd in g.eff_nodes.items() if nd.get("isJewelSocket"))
        tgt = max(len(bsh), eff_budget - disc_n - max(len(cand.ws1_nodes), len(cand.ws2_nodes), len(cand.ws3_nodes)))
        cand_try = copy.copy(cand)
        cand_try.shared_nodes = tuple(
            _enforce_clean_hygiene(
                bsh,
                g,
                cand.spec.tree_root,
                tgt,
                _node_weights_fallback(ns),
                required_nodes=bsh,
                forbidden_nodes=forb,
                max_sockets=0 if stage.act_num == 1 else None,
            )
        )
        cand_try.travel_map = _plan_travel_map_for_state(
            cand_try,
            prev_travel_map=prev_st.travel_map,
            lock_prev_travel=(stage.max_respec_from_prev == 0),
            max_travel_flips=_remaining_travel_flips(prev_result, cand_try),
            attr_safety_margin=config.attr_safety_margin,
        )
        if (
            stage.max_respec_from_prev is not None
            and _total_stage_respec(prev_st, cand_try) > int(stage.max_respec_from_prev)
            and has_d
        ):
            bsh_keep = list(cand.shared_nodes)
            forb_keep = (
                set(scoring.BANNED_PLAYFEEL_KEYSTONES)
                | set(dead_p)
                | set(cand.ws1_nodes)
                | set(cand.ws2_nodes)
                | set(cand.ws3_nodes)
            ) - set(bsh_keep)
            forb_keep.update(str(n) for n in cand.disconnected_nodes)
            if stage.act_num == 1:
                forb_keep.update(k for k, nd in g.eff_nodes.items() if nd.get("isJewelSocket"))
            cand_try = copy.copy(cand)
            cand_try.shared_nodes = tuple(
                _enforce_clean_hygiene(
                    bsh_keep,
                    g,
                    cand.spec.tree_root,
                    max(len(bsh_keep), tgt),
                    _node_weights_fallback(ns),
                    required_nodes=bsh_keep,
                    forbidden_nodes=forb_keep,
                    max_sockets=0 if stage.act_num == 1 else None,
                )
            )
            cand_try.travel_map = _plan_travel_map_for_state(
                cand_try,
                prev_travel_map=prev_st.travel_map,
                lock_prev_travel=(stage.max_respec_from_prev == 0),
                max_travel_flips=_remaining_travel_flips(prev_result, cand_try),
                attr_safety_margin=config.attr_safety_margin,
            )
        if stage.max_respec_from_prev is None or _total_stage_respec(prev_st, cand_try) <= int(
            stage.max_respec_from_prev
        ):
            cand = cand_try

    arch, res = (
        str(prev_result.search_metadata.get("selected_armour_archetype") or cand.spec.default_armour_archetypes[0]),
        sim.evaluate_build_state(cand),
    )
    if any("attributes (" in v for v in res.violations):
        cs, cd, ci = _min_ws_attrs(res)
        cand = _fit_gem_levels_to_attrs(cand, cur_s=cs, cur_d=cd, cur_i=ci, margin=1)
        res = sim.evaluate_build_state(cand)
    if not res.legal:
        cp = copy.copy(cand)
        cp.skills = tuple(
            replace(eq, quality=_skill_quality(cat.load_skill_spec(eq.name), stage)) for eq in prev_st.skills
        )
        if (rp_r := sim.evaluate_build_state(cp)).legal or len(rp_r.violations) < len(res.violations):
            cand, res = cp, rp_r

    cs, cd, ci = _min_ws_attrs(res)
    max_lv, w1_c = min(stage.ilvl_cap, stage.char_lv), cand.items.get("Weapon1")
    wbs = cat.legal_weapon_bases(cand.spec.allowed_weapon_classes, max_lv, stage=stage)
    fit_w = [wb for wb in wbs if wb.req_str <= cs and wb.req_dex <= cd and wb.req_int <= ci]
    if w1_c is not None and w1_c.rarity == "Rare" and fit_w:
        try:
            is_2h_c = cat.get_base_def(w1_c.base_name).item_class in _TWO_HAND_CLASSES
            same_h = [wb for wb in fit_w if (wb.item_class in _TWO_HAND_CLASSES) == is_2h_c]
            if same_h:
                fit_w = same_h
        except KeyError:
            pass
    wp = (
        fit_w[0].base_name
        if (w1_c and w1_c.rarity == "Rare" and fit_w)
        else (w1_c.base_name if w1_c else wbs[0].base_name)
    )
    am_nm = cand.items["Amulet1"].anoint_name if "Amulet1" in cand.items else None
    _w1_st = cand.items.get("Weapon1")
    _wstyle_cf = (
        "tri_ele_crit"
        if (
            _w1_st is not None
            and float(_w1_st.computed_local.get("edps", 0.0) or 0.0)
            > float(_w1_st.computed_local.get("pdps", 0.0) or 0.0)
        )
        else "phys_crit"
    )
    _ci_cf = sim.KS_CHAOS_INOCULATION in set(cand.shared_nodes)
    _es_hyb_cf = _infer_es_hybrid_mode(cand, ci_es_mode=_ci_cf)
    _cml_cf = _has_chaos_mana_leech(cand)
    tmpl = _assemble_stage_items(
        cand.spec,
        stage,
        archetype=arch,
        weapon_base=wp,
        dual_wield=_is_dw_equipped(cand.items),
        anoint_node=cand.anoint_node,
        anoint_name=am_nm,
        max_attrs=(cs, cd, ci),
        weapon_style=_wstyle_cf,
        ci_es_mode=_ci_cf,
        es_hybrid_mode=_es_hyb_cf,
        chaos_mana_leech_active=_cml_cf,
    )

    tier_changed = stage.tier != prev_st.stage.tier
    _tri_cf = _wstyle_cf == "tri_ele_crit"
    _oh_upgraded_with_w1 = False
    for sl in _ALL_RARE_SLOTS:
        if sl == "Offhand1" and _oh_upgraded_with_w1:
            continue
        oi, ni = cand.items.get(sl), tmpl.get(sl)
        if (
            oi is None
            or oi.rarity != "Rare"
            or ni is None
            or (
                not tier_changed
                and ni.base_name == oi.base_name
                and ni.ilvl <= oi.ilvl
                and len(ni.augments) <= len(oi.augments)
            )
        ):
            continue
        tr = copy.copy(cand)
        tr.items = {**cand.items, sl: ni}
        _synced_oh = False
        if sl == "Weapon1" and "Offhand1" in tr.items and tr.items["Offhand1"].rarity == "Rare" and "Offhand1" in tmpl:
            tr.items["Offhand1"] = tmpl["Offhand1"]
            _synced_oh = True
        _dedup_limited_augments(tr.items, stage, priority_slot=sl, ci_es_mode=_ci_cf, tri_ele=_tri_cf)
        if stage.require_ele_res_cap:
            tr = _repair_late_resistances(tr, arch, es_hybrid_mode=_es_hyb_cf, allow_chaos_mana_leech=_cml_cf)
        rt = sim.evaluate_build_state(tr)
        need_up = (not stage.is_campaign) and (tier_changed or ni.ilvl > oi.ilvl or len(ni.augments) > len(oi.augments))
        _accept_rt = rt.legal and (
            _is_strictly_better(rt, res, tol=0.0, min_fun=int(getattr(stage, "min_fun_criteria", 0) or 0))
            or (need_up and rt.objective >= res.objective - 0.02)
        )
        _accept_rt_illegal = (
            tier_changed
            and (not res.legal)
            and len(rt.violations) <= len(res.violations)
            and rt.objective >= res.objective - 0.02
        )
        if _accept_rt or _accept_rt_illegal:
            cand, res = tr, rt
            if _synced_oh:
                _oh_upgraded_with_w1 = True
        elif need_up:
            sb = copy.copy(cand)
            ni_fix = _build_stage_rare_item(
                sl,
                oi.base_name,
                stage,
                arch,
                augments=ni.augments or oi.augments,
                anoint_node=oi.anoint_node,
                anoint_name=oi.anoint_name,
                weapon_style=_wstyle_cf,
                ci_es_mode=_ci_cf,
                es_hybrid_mode=_es_hyb_cf,
                allow_chaos_mana_leech=_cml_cf,
            )
            sb.items = {**cand.items, sl: ni_fix}
            _dedup_limited_augments(sb.items, stage, priority_slot=sl, ci_es_mode=_ci_cf, tri_ele=_tri_cf)
            sb = (
                _repair_late_resistances(sb, arch, es_hybrid_mode=_es_hyb_cf, allow_chaos_mana_leech=_cml_cf)
                if stage.require_ele_res_cap
                else sb
            )
            rsb = sim.evaluate_build_state(sb)
            if rsb.legal or (
                tier_changed
                and (not res.legal)
                and len(rsb.violations) <= len(res.violations)
                and rsb.objective >= res.objective - 0.02
            ):
                cand, res = sb, rsb

    if stage.act_num != 1 and (tier_changed or cand.jewels):
        jc, jr = _optimize_jewels(cand, config)
        if _is_strictly_better(jr, res, tol=0.0):
            cand, res = jc, jr

    if stage.min_pob_ehp > 0.0 and res.pob_ehp_est < stage.min_pob_ehp:
        for alt_arch in ALL_ARMOUR_ARCHETYPES:
            if alt_arch == arch:
                continue
            alt_tmpl = _assemble_stage_items(
                cand.spec,
                stage,
                archetype=alt_arch,
                weapon_base=wp,
                dual_wield=_is_dw_equipped(cand.items),
                anoint_node=cand.anoint_node,
                anoint_name=am_nm,
                max_attrs=(cs, cd, ci),
                weapon_style=_wstyle_cf,
                ci_es_mode=_ci_cf,
                es_hybrid_mode=_es_hyb_cf,
                chaos_mana_leech_active=_cml_cf,
            )
            tr = copy.copy(cand)
            tr.items = {
                **cand.items,
                **{
                    sl: alt_tmpl[sl]
                    for sl in ("BodyArmour1", "Helm1", "Gloves1", "Boots1")
                    if sl in alt_tmpl and (sl not in cand.items or cand.items[sl].rarity == "Rare")
                },
            }
            tr = (
                _repair_late_resistances(tr, alt_arch, es_hybrid_mode=_es_hyb_cf, allow_chaos_mana_leech=_cml_cf)
                if stage.require_ele_res_cap
                else tr
            )
            tr.travel_map = _plan_travel_map_for_state(
                tr,
                prev_travel_map=prev_st.travel_map,
                lock_prev_travel=(stage.max_respec_from_prev == 0),
                max_travel_flips=_remaining_travel_flips(prev_result, tr),
                attr_safety_margin=config.attr_safety_margin,
            )
            if stage.max_respec_from_prev is not None and _total_stage_respec(prev_st, tr) > int(
                stage.max_respec_from_prev
            ):
                continue
            rr = sim.evaluate_build_state(tr)
            if (
                rr.legal
                and rr.pob_ehp_est > res.pob_ehp_est
                and (rr.pob_ehp_est >= stage.min_pob_ehp or _is_strictly_better(rr, res, tol=0.0))
            ):
                cand, res, arch = tr, rr, alt_arch
                if res.pob_ehp_est >= stage.min_pob_ehp:
                    break

    if stage.max_respec_from_prev is not None and _total_stage_respec(prev_st, cand) > int(stage.max_respec_from_prev):
        return None
    if not (res.spirit_ledger.is_legal and res.spirit_ws2.is_legal):
        cand, res = _optimize_spirit_and_persistent_supports(cand, config)
    if (
        float(getattr(stage, "min_item_rarity", 0.0) or 0.0) > 0.0
        and _equip_item_rarity_pct(res) < float(stage.min_item_rarity) - 1e-6
    ):
        cand, res = _repair_item_rarity(cand, res, config, prev_travel_map=prev_st.travel_map)
    if (
        not res.legal
        and stage.min_pob_ehp > 0.0
        and res.violations
        and all("Estimated PoB EHP" in v for v in res.violations)
    ):
        ehp_cand, ehp_res, ehp_arch = _repair_ehp_floor(
            cand, res, arch, config, prev_result=prev_result, deadline=deadline
        )
        respec_ok_ehp = stage.max_respec_from_prev is None or _total_stage_respec(prev_st, ehp_cand) <= int(
            stage.max_respec_from_prev
        )
        if respec_ok_ehp and (
            ehp_res.legal
            or len(ehp_res.violations) < len(res.violations)
            or ehp_res.pob_ehp_est > res.pob_ehp_est + 1e-6
        ):
            cand, res, arch = ehp_cand, ehp_res, ehp_arch
    if stage.max_respec_from_prev is not None and _total_stage_respec(prev_st, cand) > int(stage.max_respec_from_prev):
        return None
    if not res.legal:
        cs_st = copy.copy(cand)
        has_oro_cs = any(it is not None and it.name == "Oro's Sacrifice" for it in cs_st.items.values())
        cs_st.skills = tuple(
            eq for eq in prev_st.skills if not (eq.name == "Infernal Step" and (stage.char_lv < 54 or not has_oro_cs))
        )
        clr_cs = sim._select_primary_skill(cs_st, "clear", 1)
        boss_cs = sim._select_primary_skill(cs_st, "boss", 2)
        if (
            (clr_allowed_cf and (clr_cs is None or clr_cs.name not in clr_allowed_cf))
            or (clr_banned_cf and clr_cs is not None and clr_cs.name in clr_banned_cf)
            or (boss_allowed_cf and (boss_cs is None or boss_cs.name not in boss_allowed_cf))
            or (boss_banned_cf and boss_cs is not None and boss_cs.name in boss_banned_cf)
        ):
            return None
        return (cs_st, r_s) if (r_s := sim.evaluate_build_state(cs_st)).legal else None
    return cand, res


def _rank_weapon_bases(
    bases: Sequence[im.BaseItemDef],
    *,
    fit_attrs: tuple[int, int, int] | None = None,
    joint_attr_budget: tuple[int, int, int, int] | None = None,
    limit: int = 12,
    required_bases: Iterable[str] = (),
) -> list[im.BaseItemDef]:
    """Rank legal weapon bases by a class-agnostic physical/ele DPS * crit * speed blend."""
    if not bases:
        return []

    def _fit(b: im.BaseItemDef) -> bool:
        if fit_attrs is not None:
            ms, md, mi = fit_attrs
            if not (b.req_str <= ms and b.req_dex <= md and b.req_int <= mi):
                return False
        return joint_attr_budget is None or _attrs_jointly_satisfiable(
            b.req_str, b.req_dex, b.req_int, *joint_attr_budget
        )

    def _score(b: im.BaseItemDef) -> float:
        phys_dps = 0.5 * (b.phys_min + b.phys_max) * b.base_aps
        ele_dps = (
            0.5
            * (
                b.cold_min
                + b.cold_max
                + b.fire_min
                + b.fire_max
                + b.lightning_min
                + b.lightning_max
                + b.chaos_min
                + b.chaos_max
            )
            * b.base_aps
        )
        crit_factor = 1.0 + max(0.0, b.base_crit) / 100.0 * 1.35
        speed_factor = max(0.3, b.base_aps) ** 0.35
        return (phys_dps + ele_dps) * crit_factor * speed_factor

    pool = [b for b in bases if _fit(b)]
    if not pool:
        pool = list(bases)
    ordered = sorted({b.base_name: b for b in pool}.values(), key=_score, reverse=True)
    out: list[im.BaseItemDef] = []
    seen: set[str] = set()

    def _add(b: im.BaseItemDef | None) -> None:
        if b is not None and b.base_name not in seen:
            seen.add(b.base_name)
            out.append(b)

    req_set = {str(x) for x in required_bases}
    for b in ordered:
        if b.base_name in req_set:
            _add(b)
    for b in ordered[: max(1, int(limit))]:
        _add(b)
    if limit >= 4:
        # Ensure breadth across distinct weapon classes and crit/APS outliers without name hardcoding.
        for key in (
            lambda x: (x.base_crit, _score(x)),
            lambda x: (x.base_aps, _score(x)),
        ):
            for b in sorted(ordered, key=key, reverse=True)[:2]:
                if len(out) < limit + 2:
                    _add(b)
        by_cls: dict[str, im.BaseItemDef] = {}
        for b in ordered:
            by_cls.setdefault(b.item_class, b)
        for b in by_cls.values():
            if len(out) < limit + 2:
                _add(b)
    return out


# ===========================================================================
# 3b. Free Universal Gear Synthesis, Uniques, Socketables & Item Rarity Solver
# ===========================================================================

_STAT_PROBE_DELTAS: tuple[tuple[str, float], ...] = (
    ("inc_phys", 25.0),
    ("inc_ele", 25.0),
    ("inc_attack", 25.0),
    ("inc_atk_while_surrounded", 40.0),
    ("inc_as_while_surrounded", 15.0),
    ("inc_spell", 25.0),
    ("inc_chaos", 25.0),
    ("extra_phys_all", 15.0),
    ("extra_fire_all", 15.0),
    ("extra_cold_all", 15.0),
    ("extra_light_all", 15.0),
    ("extra_chaos_all", 15.0),
    ("ele_pen_all", 15.0),
    ("inc_attack_dmg_vs_rare_unique", 25.0),
    ("crit_chance_inc", 30.0),
    ("crit_multi", 25.0),
    ("attack_speed", 10.0),
    ("cast_speed", 10.0),
    ("acc_flat", 150.0),
    ("life_flat", 100.0),
    ("es_flat", 100.0),
    ("evasion_flat", 250.0),
    ("armour_flat", 250.0),
    ("mana_flat", 100.0),
    ("mana_regen_pct", 30.0),
    ("mana_cost_eff", 15.0),
    ("cost_efficiency", 15.0),
    ("life_cost_eff", 15.0),
    ("attack_cost_efficiency", 15.0),
    ("phys_mana_leech", 1.5),
    ("inc_mana_leeched", 25.0),
    ("mana_on_kill_pct", 2.0),
    ("mana_cost_to_life_pct", 10.0),
    ("flask_mana_rec_inc", 25.0),
    ("flask_charges_gained_inc", 20.0),
    ("spirit", 30.0),
    ("spirit_pct", 15.0),
    ("spirit_res_eff", 10.0),
    ("move_speed", 15.0),
    ("str", 25.0),
    ("dex", 25.0),
    ("int", 25.0),
)

_JEWELLERY_SPECIAL_BASES: frozenset[str] = frozenset(
    {"Gold Ring", "Prismatic Ring", "Unset Ring", "Gold Amulet", "Solar Amulet"}
)

_FREE_SEARCH_SLOTS: tuple[str, ...] = (
    "Weapon1",
    "Offhand1",
    "BodyArmour1",
    "Helm1",
    "Gloves1",
    "Boots1",
    "Amulet1",
    "Ring1",
    "Ring2",
    "Belt1",
)

_FLASK_CHARM_SLOTS: tuple[str, ...] = (
    "LifeFlask1",
    "ManaFlask1",
    "Charm1",
    "Charm2",
    "Charm3",
)
_FLASK_CHARM_SLOT_SET: frozenset[str] = frozenset(_FLASK_CHARM_SLOTS)

_RARITY_SEARCH_SLOTS: tuple[str, ...] = (
    "Ring1",
    "Ring2",
    "Amulet1",
    "Helm1",
    "Gloves1",
    "Boots1",
    "BodyArmour1",
    "Belt1",
)


def _load_gear_synth() -> Any:
    """Lazily import sibling ``unified.gear_synth`` without shadowing ``core.gear_search as gs``."""
    try:
        from sebbuild_poe2.unified import gear_synth as _univ_gs

        return _univ_gs
    except ImportError:
        return None


def _load_uniques_engine() -> Any:
    """Lazily import sibling ``unified.uniques_engine``."""
    try:
        from sebbuild_poe2.unified import uniques_engine as _univ_ue

        return _univ_ue
    except ImportError:
        return None


def _equip_item_rarity_pct(res: sim.SimResult) -> float:
    """Safely read total Equipment Item Rarity % from ``SimResult``."""
    return float(getattr(res, "equip_item_rarity_pct", 0.0) or 0.0)


def _support_gem_families(name: str) -> tuple[str, ...]:
    """ASCII-fold diacritics when looking up ``SUPPORT_GEM_FAMILIES`` (e.g. ``Oisín's Oath``)."""
    return gm.SUPPORT_GEM_FAMILIES.get(gm._norm_key(name), ())


def _is_lineage_support(sup_cat: Mapping[str, cat.SupportEffect], name: str) -> bool:
    """True if ``name`` is a Lineage Support Gem in either ``catalog._support_catalog()`` or ``gem_meta``."""
    se = sup_cat.get(name)
    if se is not None and bool(getattr(se, "is_lineage", False)):
        return True
    try:
        meta = gm.get_gem_meta(name)
    except KeyError:
        return False
    return bool(meta is not None and getattr(meta, "is_lineage", False))


def _legal_supports_for_skill(
    skill_name: str,
    stage: StageSpec,
    *,
    sup_cat: Mapping[str, cat.SupportEffect] | None = None,
    other_skills_supports: Sequence[Sequence[str]] = (),
    forbidden_supports: Sequence[str] = (),
) -> list[str]:
    """Return ALL legal modeled supports (including all compatible Lineage supports when allowed by ``stage``)."""
    sc = sup_cat if sup_cat is not None else cat._support_catalog()
    raw = sks.datamined_legal_supports(
        skill_name,
        char_lv=stage.char_lv,
        max_support_tier=stage.max_support_tier,
        allow_lineage=stage.allow_lineage,
        candidate_pool=tuple(sc.keys()),
        other_skills_supports=other_skills_supports,
        forbidden_supports=forbidden_supports,
    )
    st_rank = _support_tier_rank(stage.tier)
    out: list[str] = []
    for name in raw:
        se_eff = sc.get(name)
        if se_eff is not None and getattr(se_eff, "is_lineage", False):
            if not val.is_obtainable_lineage_support(name):
                continue
            if st_rank < _support_tier_rank(getattr(se_eff, "min_tier", "early")):
                continue
        out.append(name)
    return out


def _rare_explicit_attr_pts(item: im.LiteralItem) -> int:
    """Count explicit rare attribute suffix points matching ``roll_policy`` / ``audit.py``."""
    if item.rarity != "Rare":
        return 0
    return int(rp.count_rare_explicit_attr_points(item.all_explicit_lines())[3])


def _compute_gear_stat_weights_and_shadows(
    state: sim.BuildState,
    res: sim.SimResult,
    stage: StageSpec,
    *,
    attr_safety_margin: int = 10,
) -> tuple[dict[str, float], dict[str, float]]:
    """Compute live marginal stat sensitivities and active constraint shadow prices for free gear search."""
    base_obj = float(res.objective)
    base_ehp = float(res.pob_ehp_est)
    stat_weights: dict[str, float] = {}
    for stat_key, delta in _STAT_PROBE_DELTAS:
        try:
            p_res = sim.evaluate_build_state(state, extra_tree_stats={stat_key: delta})
        except (KeyError, ValueError, RuntimeError, TypeError):
            continue
        d_obj = (float(p_res.objective) - base_obj) / delta
        if stat_key in ("life_flat", "es_flat", "evasion_flat", "armour_flat"):
            d_ehp = max(0.0, float(p_res.pob_ehp_est) - base_ehp) / (max(1.0, base_ehp) * delta)
            d_obj = max(d_obj, 0.25 * d_ehp)
        stat_weights[stat_key] = max(0.0, d_obj)

    # Probe real gem-level sensitivities directly on enabled skills (gear_stats-driven in sim.py).
    gem_lv_weights: dict[str, float] = {
        "all_gem_lv": 0.0,
        "all_skill_lv": 0.0,
        "melee_gem_lv": 0.0,
        "attack_gem_lv": 0.0,
        "strike_gem_lv": 0.0,
        "projectile_gem_lv": 0.0,
        "spell_gem_lv": 0.0,
    }
    enabled_idx = [i for i, eq in enumerate(state.skills) if eq.enabled]
    if enabled_idx:
        try:
            base_res_rel = sim.evaluate_build_state(state, relax_attrs=True)
            base_obj_rel: float | None = float(base_res_rel.objective)
        except (KeyError, ValueError, RuntimeError, TypeError):
            base_res_rel = None
            base_obj_rel = None
        if base_res_rel is not None and base_obj_rel is not None:
            sp_by_idx: dict[int, cat.SkillSpec | None] = {}
            for i in enabled_idx:
                try:
                    sp_by_idx[i] = cat.load_skill_spec(state.skills[i].name)
                except (KeyError, ValueError, FileNotFoundError):
                    sp_by_idx[i] = None
            cat_subsets: tuple[tuple[str, tuple[int, ...]], ...] = (
                ("all_gem_lv", tuple(enabled_idx)),
                ("melee_gem_lv", tuple(i for i in enabled_idx if sp_by_idx[i] is not None and sp_by_idx[i].is_melee)),
                ("attack_gem_lv", tuple(i for i in enabled_idx if sp_by_idx[i] is not None and sp_by_idx[i].is_attack)),
                ("strike_gem_lv", tuple(i for i in enabled_idx if sp_by_idx[i] is not None and sp_by_idx[i].is_strike)),
                (
                    "projectile_gem_lv",
                    tuple(i for i in enabled_idx if sp_by_idx[i] is not None and sp_by_idx[i].is_projectile),
                ),
                (
                    "spell_gem_lv",
                    tuple(i for i in enabled_idx if sp_by_idx[i] is not None and not sp_by_idx[i].is_attack),
                ),
            )
            gem_probe_cache: dict[tuple[int, ...], float] = {}
            for g_key, idxs in cat_subsets:
                if not idxs:
                    gem_lv_weights[g_key] = 0.0
                    continue
                if idxs not in gem_probe_cache:
                    extra_lv = {f"prism_lv:{state.skills[i].name}": 1.0 for i in idxs}
                    try:
                        p_lv_res = sim.evaluate_build_state(state, extra_tree_stats=extra_lv, relax_attrs=True)
                        d_boss = math.log(max(1.0, float(p_lv_res.boss.dps)) / max(1.0, float(base_res_rel.boss.dps)))
                        d_clear = math.log(
                            max(1.0, float(p_lv_res.clear.dps)) / max(1.0, float(base_res_rel.clear.dps))
                        )
                        d_exp = math.log(
                            max(1.0, float(p_lv_res.expedition.dps)) / max(1.0, float(base_res_rel.expedition.dps))
                        )
                        d_dps = 0.45 * d_boss + 0.35 * d_clear + 0.20 * d_exp
                        if len(p_lv_res.violations) > len(base_res_rel.violations):
                            gem_probe_cache[idxs] = max(0.0, d_dps)
                        else:
                            gem_probe_cache[idxs] = max(0.0, float(p_lv_res.objective) - base_obj_rel, d_dps)
                    except (KeyError, ValueError, RuntimeError, TypeError):
                        gem_probe_cache[idxs] = 0.0
                gem_lv_weights[g_key] = gem_probe_cache[idxs]
            gem_lv_weights["all_skill_lv"] = gem_lv_weights["all_gem_lv"]
    stat_weights.update(gem_lv_weights)

    constraint_shadows: dict[str, float] = {}
    # Resistance deficits.
    fire_net = min(float(res.defense_ws1.net_fire_res_pct), float(res.defense_ws2.net_fire_res_pct))
    cold_net = min(float(res.defense_ws1.net_cold_res_pct), float(res.defense_ws2.net_cold_res_pct))
    light_net = min(float(res.defense_ws1.net_light_res_pct), float(res.defense_ws2.net_light_res_pct))
    chaos_net = min(float(res.defense_ws1.net_chaos_res_pct), float(res.defense_ws2.net_chaos_res_pct))
    if stage.require_ele_res_cap or stage.tier in ("mid", "late", "chase"):
        for r_key, cur_v in (("fire_res", fire_net), ("cold_res", cold_net), ("light_res", light_net)):
            gap = max(0.0, 75.0 - cur_v)
            if gap > 0.0:
                constraint_shadows[r_key] = min(0.015, 0.002 + gap * 0.0005)
    ci_es_mode = sim.KS_CHAOS_INOCULATION in {str(n) for n in state.shared_nodes}
    if not ci_es_mode and stage.tier in ("late", "chase"):
        chaos_target = 0.0 if stage.tier == "late" else 40.0
        chaos_gap = max(0.0, chaos_target - chaos_net)
        if chaos_gap > 0.0:
            constraint_shadows["chaos_res"] = min(0.006, 0.0005 + chaos_gap * 0.00015)

    # Attribute deficits (relative to requirements + safety margin).
    req_s, req_d, req_i = _calc_required_attrs(state)
    cur_s, cur_d, cur_i = _min_ws_attrs(res)
    for a_key, need_v, have_v in (("str", req_s, cur_s), ("dex", req_d, cur_d), ("int", req_i, cur_i)):
        hard_def = max(0, need_v - have_v)
        soft_def = max(0, (need_v + attr_safety_margin) - have_v)
        if hard_def > 0:
            constraint_shadows[a_key] = min(0.018, 0.003 + hard_def * 0.0006)
        elif soft_def > 0:
            constraint_shadows[a_key] = min(0.0012, soft_def * 0.0001)

    # Spirit deficit + utility floor.
    unres_sp = min(
        float(res.spirit_ledger.total_capacity - res.spirit_ledger.total_reserved),
        float(res.spirit_ws2.total_capacity - res.spirit_ws2.total_reserved),
    )
    if unres_sp < 0.0:
        constraint_shadows["spirit"] = min(0.02, 0.004 + (-unres_sp) * 0.0006)
    if stage.tier in ("late", "chase") and unres_sp < 45.0:
        stat_weights["spirit"] = max(float(stat_weights.get("spirit", 0.0)), 0.0005)

    # EHP deficit.
    if stage.min_pob_ehp > 0.0 and base_ehp < stage.min_pob_ehp:
        constraint_shadows["ehp"] = min(1.0, ((stage.min_pob_ehp - base_ehp) / stage.min_pob_ehp) * 1.5)

    # Equipment Item Rarity deficit.
    min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
    cur_iir = _equip_item_rarity_pct(res)
    if min_iir > 0.0 and cur_iir < min_iir:
        constraint_shadows["item_rarity"] = min(0.03, 0.008 + ((min_iir - cur_iir) / min_iir) * 0.015)
    else:
        constraint_shadows["item_rarity"] = 0.0

    # Continuous mana sustain shadow when any context fails mana_ok or min pool drops below 20%.
    mana_sh = 0.0
    if not (bool(getattr(res.ws1_stats, "blood_magic", False)) and bool(getattr(res.ws2_stats, "blood_magic", False))):
        _m_reps = tuple(
            r_m
            for r_m in (getattr(res, "boss", None), getattr(res, "clear", None), getattr(res, "expedition", None))
            if r_m is not None
        )
        mana_failed = any(not bool(getattr(r_m, "mana_ok", True)) for r_m in _m_reps)
        min_pcts: list[float] = []
        mana_def_ratio = 0.0
        for _rep in _m_reps:
            _mr = getattr(_rep, "mana_report", None)
            if _mr is None:
                continue
            min_pcts.append(float(_mr.min_pct_exact))
            if _mr.total_drain_deficit > 0.0:
                mana_def_ratio += float(_mr.total_drain_deficit) / max(1.0, float(_mr.pool_max))
        worst_min_pct = min(min_pcts) if min_pcts else 100.0
        if mana_failed or worst_min_pct < 20.0:
            mana_buf_gap = max(0.0, 20.0 - worst_min_pct) / 20.0
            mana_sh = min(
                0.035,
                (0.008 if mana_failed else 0.0) + 0.015 * math.log1p(mana_def_ratio) + 0.006 * mana_buf_gap,
            )
            if mana_sh > 0.0:
                constraint_shadows["mana_sustain"] = mana_sh

    # Smooth Movement Speed comfort + hard-floor shadow (preserves Boots MS & resists -MS swaps near comfort).
    cur_ms = float(res.ws1_stats.move_speed_pct)
    hard_ms_floor = 20.0 if stage.tier in ("late", "chase") else 10.0
    comfort_ms = 35.0 if stage.tier in ("late", "chase") else 20.0
    boots_it = state.items.get("Boots1")
    boots_missing_ms = (
        boots_it is not None and boots_it.rarity == "Rare" and float(boots_it.computed_global.get("inc_ms", 0.0)) <= 0.0
    )
    ms_sh = 0.0
    if cur_ms < comfort_ms:
        comfort_ramp = max(0.0, comfort_ms - cur_ms) / 15.0
        ms_sh = 0.015 * comfort_ramp
        if cur_ms < hard_ms_floor:
            floor_gap = (hard_ms_floor - cur_ms) / max(1.0, hard_ms_floor)
            ms_sh += 0.015 + 0.020 * floor_gap
    if boots_missing_ms:
        ms_sh = max(ms_sh, 0.025)
    if ms_sh > 0.0:
        ms_sh = min(0.050, ms_sh)
        constraint_shadows["move_speed"] = ms_sh
        constraint_shadows["inc_ms"] = ms_sh

    # Derive canonical composite shadow keys.
    all_ele_sh = (
        float(constraint_shadows.get("fire_res", 0.0))
        + float(constraint_shadows.get("cold_res", 0.0))
        + float(constraint_shadows.get("light_res", 0.0))
    )
    constraint_shadows["all_ele_res"] = all_ele_sh
    all_attr_sh = (
        float(constraint_shadows.get("str", 0.0))
        + float(constraint_shadows.get("dex", 0.0))
        + float(constraint_shadows.get("int", 0.0))
    )
    constraint_shadows["all_attrs"] = all_attr_sh
    constraint_shadows["all_attributes"] = all_attr_sh

    # Project probe weights into canonical item_model / gear_synth / uniques_engine keys.
    w_life = float(stat_weights.get("life_flat", 0.0))
    w_es = float(stat_weights.get("es_flat", 0.0))
    w_ev = float(stat_weights.get("evasion_flat", 0.0))
    w_ar = float(stat_weights.get("armour_flat", 0.0))
    w_as = float(stat_weights.get("attack_speed", 0.0))
    w_cs = float(stat_weights.get("cast_speed", 0.0))
    w_crit = float(stat_weights.get("crit_chance_inc", 0.0))
    w_cmult = float(stat_weights.get("crit_multi", 0.0))
    w_phys = float(stat_weights.get("inc_phys", 0.0))
    w_ele = float(stat_weights.get("inc_ele", 0.0))
    w_atk = float(stat_weights.get("inc_attack", 0.0))
    w_spell = float(stat_weights.get("inc_spell", 0.0))
    w_chaos = float(stat_weights.get("inc_chaos", 0.0))
    w_dmg = max(w_phys, w_ele, w_atk, w_spell, w_chaos)
    has_ele_to_chaos = (
        bool(getattr(res.ws1_stats, "ele_to_chaos_100", False))
        or bool(getattr(res.ws2_stats, "ele_to_chaos_100", False))
        or any(it.name == "Original Sin" for it in state.items.values())
    )
    w_extra_phys = float(stat_weights.get("extra_phys_all", 0.0))
    w_extra_fire = float(stat_weights.get("extra_fire_all", 0.0))
    w_extra_cold = float(stat_weights.get("extra_cold_all", 0.0))
    w_extra_light = float(stat_weights.get("extra_light_all", 0.0))
    w_extra_chaos = float(stat_weights.get("extra_chaos_all", 0.0))
    w_ele_pen_all = float(stat_weights.get("ele_pen_all", 0.0))
    w_atk_rare_u = float(stat_weights.get("inc_attack_dmg_vs_rare_unique", 0.0))
    w_pdps = w_phys if (w_phys > 0.0 or w_ele > 0.0 or w_chaos > 0.0) else w_atk
    w_edps = max(w_ele, w_chaos) if has_ele_to_chaos else w_ele
    w_ms = float(stat_weights.get("move_speed", 0.0))
    w_mana_flat = max(float(stat_weights.get("mana_flat", 0.0)), mana_sh * 0.08)
    w_mana_regen = max(float(stat_weights.get("mana_regen_pct", 0.0)), mana_sh * 0.25)
    w_mana_cost_eff = max(float(stat_weights.get("mana_cost_eff", 0.0)), mana_sh * 0.60)
    w_cost_eff = max(float(stat_weights.get("cost_efficiency", 0.0)), mana_sh * 0.65)
    w_atk_cost_eff = max(float(stat_weights.get("attack_cost_efficiency", 0.0)), mana_sh * 0.55)
    w_life_cost_eff = float(stat_weights.get("life_cost_eff", 0.0))
    w_phys_mleech = max(float(stat_weights.get("phys_mana_leech", 0.0)), mana_sh * 2.0)
    w_inc_mleech = max(float(stat_weights.get("inc_mana_leeched", 0.0)), mana_sh * 0.20)
    w_mok_pct = max(float(stat_weights.get("mana_on_kill_pct", 0.0)), mana_sh * 0.80)
    _max_mana_eff = max(100.0, float(getattr(res.ws1_stats, "max_mana", 0.0) or 0.0))
    w_mok_flat = w_mok_pct * (100.0 / _max_mana_eff)
    w_mcost_to_life = max(float(stat_weights.get("mana_cost_to_life_pct", 0.0)), 0.0 if ci_es_mode else mana_sh * 0.40)
    w_mflask_rec = max(float(stat_weights.get("flask_mana_rec_inc", 0.0)), mana_sh * 0.25)
    w_fchg = float(stat_weights.get("flask_charges_gained_inc", 0.0))
    sp_sh = float(constraint_shadows.get("spirit", 0.0))
    w_spirit_pct = max(float(stat_weights.get("spirit_pct", 0.0)), sp_sh * 0.40)
    w_spirit_res_eff = max(float(stat_weights.get("spirit_res_eff", 0.0)), sp_sh * 0.50)
    w_mana = max(w_mana_flat, w_mana_regen * 0.25)
    w_acc = float(stat_weights.get("acc_flat", 0.0))

    canonical_weights: dict[str, float] = {
        "life": w_life,
        "flat_life": w_life,
        "inc_life": w_life * 10.0,
        "es": w_es,
        "flat_es": w_es,
        "global_flat_es": w_es,
        "inc_es": w_es * 5.0,
        "evasion": w_ev,
        "flat_ev": w_ev,
        "global_flat_ev": w_ev,
        "inc_evasion": w_ev * 5.0,
        "armour": w_ar,
        "flat_ar": w_ar,
        "global_flat_ar": w_ar,
        "inc_armour": w_ar * 5.0,
        "inc_as": w_as,
        "aps_pct": w_as,
        "inc_cast_speed": w_cs,
        "inc_skill_speed": max(w_as, w_cs),
        "inc_crit": w_crit,
        "crit_mult_flat": w_cmult,
        "inc_crit_dmg": w_cmult,
        "weapon_dps": max(w_pdps, w_edps),
        "pdps": w_pdps,
        "edps": w_edps,
        "inc_ele_attack_dmg": w_edps,
        "inc_spell_dmg": w_spell,
        "inc_fire": w_ele,
        "inc_cold": w_ele,
        "inc_light": w_ele,
        "inc_chaos": w_chaos,
        "extra_phys": w_extra_phys,
        "extra_phys_all": w_extra_phys,
        "extra_fire": w_extra_fire,
        "extra_fire_all": w_extra_fire,
        "extra_cold": w_extra_cold,
        "extra_cold_all": w_extra_cold,
        "extra_light": w_extra_light,
        "extra_light_all": w_extra_light,
        "extra_chaos": w_extra_chaos,
        "extra_chaos_all": w_extra_chaos,
        "ele_pen_all": w_ele_pen_all,
        "pen_ele": w_ele_pen_all,
        "inc_attack_dmg_vs_rare_unique": w_atk_rare_u,
        "inc_generic_dmg": w_dmg,
        "all_gem_lv": float(gem_lv_weights["all_gem_lv"]),
        "all_skill_lv": float(gem_lv_weights["all_skill_lv"]),
        "melee_gem_lv": float(gem_lv_weights["melee_gem_lv"]),
        "attack_gem_lv": float(gem_lv_weights["attack_gem_lv"]),
        "strike_gem_lv": float(gem_lv_weights["strike_gem_lv"]),
        "projectile_gem_lv": float(gem_lv_weights["projectile_gem_lv"]),
        "spell_gem_lv": float(gem_lv_weights["spell_gem_lv"]),
        "all_ele_res": (
            float(stat_weights.get("fire_res", 0.0))
            + float(stat_weights.get("cold_res", 0.0))
            + float(stat_weights.get("light_res", 0.0))
        ),
        "all_attrs": (
            float(stat_weights.get("str", 0.0))
            + float(stat_weights.get("dex", 0.0))
            + float(stat_weights.get("int", 0.0))
        ),
        "all_attributes": (
            float(stat_weights.get("str", 0.0))
            + float(stat_weights.get("dex", 0.0))
            + float(stat_weights.get("int", 0.0))
        ),
        "inc_ms": w_ms,
        "flat_acc": w_acc,
        "flat_mana": w_mana,
        "mana_flat": w_mana_flat,
        "mana_regen_pct": w_mana_regen,
        "mana_regen": w_mana_regen,
        "mana_cost_eff": w_mana_cost_eff,
        "mana_cost_efficiency": w_mana_cost_eff,
        "cost_efficiency": w_cost_eff,
        "attack_cost_efficiency": w_atk_cost_eff,
        "life_cost_eff": w_life_cost_eff,
        "life_cost_efficiency": w_life_cost_eff,
        "phys_mana_leech": w_phys_mleech,
        "mana_leech": w_phys_mleech,
        "inc_mana_leeched": w_inc_mleech,
        "mana_on_kill_pct": w_mok_pct,
        "mana_on_kill": w_mok_flat,
        "mana_cost_to_life_pct": w_mcost_to_life,
        "flask_mana_rec_inc": w_mflask_rec,
        "flask_mana_recovery": w_mflask_rec,
        "flask_charges_gained_inc": w_fchg,
        "spirit_pct": w_spirit_pct,
        "spirit_res_eff": w_spirit_res_eff,
        "inc_atk_while_surrounded": float(stat_weights.get("inc_atk_while_surrounded", 0.0)),
        "inc_attack_dmg_surrounded": float(stat_weights.get("inc_atk_while_surrounded", 0.0)),
        "inc_as_while_surrounded": float(stat_weights.get("inc_as_while_surrounded", 0.0)),
    }
    for ck, cv in canonical_weights.items():
        stat_weights[ck] = max(float(stat_weights.get(ck, 0.0)), float(cv))

    # Effective crit damage bonus multiplier for gear_synth local weapon crit scoring.
    _bh_cm = getattr(res, "boss_hit_sample", None) or getattr(res, "clear_hit_sample", None)
    if bool(getattr(res.ws1_stats, "has_maligaros_virtuosity", False)) or bool(
        getattr(res.ws2_stats, "has_maligaros_virtuosity", False)
    ):
        _crit_mult_eff = 2.50
    elif _bh_cm is not None and float(_bh_cm.crit_chance) > 1e-4 and float(_bh_cm.crit_mult) > 1.0:
        _crit_mult_eff = max(1.0, min(5.0, (float(_bh_cm.crit_mult) - 1.0) / float(_bh_cm.crit_chance)))
    else:
        _crit_mult_eff = 1.50
    stat_weights["crit_mult_eff"] = _crit_mult_eff

    # Signal 100% elemental->chaos conversion so uniques_engine zeroes dead elemental ignore_enemy_res.
    if has_ele_to_chaos:
        stat_weights["ele_to_chaos_100"] = 1.0

    return stat_weights, constraint_shadows


def _select_diverse_rare_bases(
    bases: Sequence[im.BaseItemDef],
    slot: str,
    top_k: int,
    *,
    include_rarity_bases: bool = False,
) -> list[im.BaseItemDef]:
    """Select top-K diverse legal rare bases for ``slot`` without hardcoded weapon/armour templates."""
    if not bases:
        return []
    out: list[im.BaseItemDef] = []
    seen: set[str] = set()

    def _add(b: im.BaseItemDef) -> None:
        if b.base_name not in seen:
            seen.add(b.base_name)
            out.append(b)

    if include_rarity_bases and slot in ("Ring1", "Ring2", "Amulet1"):
        for nm in ("Gold Ring", "Gold Amulet"):
            match = next((b for b in bases if b.base_name == nm), None)
            if match is not None:
                _add(match)

    if slot in ("Ring1", "Ring2", "Amulet1", "Belt1"):
        for b in bases:
            if b.base_name in _JEWELLERY_SPECIAL_BASES and len(out) < top_k:
                _add(b)
        ranked = sorted(bases, key=lambda b: (b.req_lv, len(b.implicit_effects), b.base_name), reverse=True)
        for b in ranked:
            if len(out) >= top_k:
                break
            _add(b)
        return out[:top_k]

    if slot in ("Offhand1", "Offhand2"):

        def _oh_tot_def(b: im.BaseItemDef) -> float:
            return float(b.base_armour + b.base_evasion + b.base_es * 2.5)

        def _oh_dps(b: im.BaseItemDef) -> tuple[float, float, int]:
            return ((b.phys_min + b.phys_max) * 0.5 * max(0.5, b.base_aps), b.base_crit, b.req_lv)

        foci = sorted((b for b in bases if b.item_class == "Foci"), key=lambda b: (b.base_es, b.req_lv), reverse=True)
        bucklers = sorted(
            (b for b in bases if b.item_class == "Bucklers"), key=lambda b: (b.base_evasion, b.req_lv), reverse=True
        )
        shields = sorted(
            (b for b in bases if b.item_class == "Shields"), key=lambda b: (_oh_tot_def(b), b.req_lv), reverse=True
        )
        quivers = sorted(
            (b for b in bases if b.item_class == "Quivers"),
            key=lambda b: (b.req_lv, len(b.implicit_effects), b.base_name),
            reverse=True,
        )
        oh_1h = sorted(
            (b for b in bases if b.item_class in _ONE_HAND_WEAPON_CLASSES),
            key=_oh_dps,
            reverse=True,
        )
        pools: list[list[im.BaseItemDef]] = [p for p in (foci, bucklers, shields, quivers, oh_1h) if p]
        max_len = max((len(p) for p in pools), default=0)
        for idx in range(max_len):
            if len(out) >= top_k:
                break
            for p in pools:
                if idx < len(p) and len(out) < top_k:
                    _add(p[idx])
        return out[:top_k]

    if slot in ("Weapon1", "Weapon2"):

        def _w_dps_key(b: im.BaseItemDef) -> tuple[float, float, int]:
            return ((b.phys_min + b.phys_max) * 0.5 * max(0.5, b.base_aps), b.base_crit, b.req_lv)

        by_dps = sorted(bases, key=_w_dps_key, reverse=True)
        by_crit = sorted(bases, key=lambda b: (b.base_crit, b.base_aps, b.req_lv), reverse=True)
        by_aps = sorted(bases, key=lambda b: (b.base_aps, b.base_crit, b.req_lv), reverse=True)
        by_def = sorted(bases, key=lambda b: (b.base_es + b.base_evasion + b.base_armour, b.req_lv), reverse=True)
        # Round-robin seed one representative per item_class so multi-class searches keep all classes.
        by_class: dict[str, list[im.BaseItemDef]] = {}
        for b in by_dps:
            by_class.setdefault(b.item_class, []).append(b)
        class_pools = list(by_class.values())
        for cp in class_pools:
            if cp and len(out) < top_k:
                _add(cp[0])
        for pool in (by_dps, by_crit, by_aps, by_def):
            if pool and len(out) < top_k:
                _add(pool[0])
        max_clen = max((len(cp) for cp in class_pools), default=0)
        for idx in range(1, max_clen):
            if len(out) >= top_k:
                break
            for cp in class_pools:
                if idx < len(cp) and len(out) < top_k:
                    _add(cp[idx])
        for b in by_dps:
            if len(out) >= top_k:
                break
            _add(b)
        return out[:top_k]

    # Armour slots: explicitly seed pure-ES, pure-EV, pure-AR, and top hybrid/total-defence bases.
    def _tot_def(b: im.BaseItemDef) -> float:
        return float(b.base_armour + b.base_evasion + b.base_es * 2.5)

    pure_es = [b for b in bases if b.base_armour == 0 and b.base_evasion == 0 and b.base_es > 0]
    pure_ev = [b for b in bases if b.base_armour == 0 and b.base_es == 0 and b.base_evasion > 0]
    pure_ar = [b for b in bases if b.base_evasion == 0 and b.base_es == 0 and b.base_armour > 0]
    hybrids = [b for b in bases if sum((b.base_armour > 0, b.base_evasion > 0, b.base_es > 0)) >= 2]
    for sub_pool, kf in (
        (pure_es, lambda b: float(b.base_es)),
        (pure_ev, lambda b: float(b.base_evasion)),
        (pure_ar, lambda b: float(b.base_armour)),
        (hybrids, _tot_def),
    ):
        if sub_pool and len(out) < top_k:
            _add(max(sub_pool, key=lambda b, fn=kf: (fn(b), b.req_lv)))
    for key_fn in (
        _tot_def,
        lambda b: float(b.base_es),
        lambda b: float(b.base_evasion),
        lambda b: float(b.base_armour),
    ):
        top_b = max(bases, key=lambda b, kf=key_fn: (kf(b), b.req_lv))
        if len(out) < top_k and key_fn(top_b) > 0:
            _add(top_b)
    for b in sorted(bases, key=lambda b: (_tot_def(b), b.req_lv), reverse=True):
        if len(out) >= top_k:
            break
        _add(b)
    return out[:top_k]


def _violates_kalandra_ring_pair(items: Mapping[str, im.LiteralItem]) -> bool:
    """Return True if both ring slots hold ``Kalandra's Touch`` (invalid/non-functional mirror loop)."""
    r1 = items.get("Ring1")
    r2 = items.get("Ring2")
    return r1 is not None and r2 is not None and r1.name == "Kalandra's Touch" and r2.name == "Kalandra's Touch"


def _sync_amulet_anoint_for_swap(
    cand_st: sim.BuildState,
    cur_st: sim.BuildState,
    slot: str,
    cand_it: im.LiteralItem,
) -> im.LiteralItem:
    """Preserve and synchronize ``anoint_node``/``anoint_name`` when swapping ``Amulet1``."""
    if slot != "Amulet1":
        return cand_it
    cur_am = cur_st.items.get("Amulet1")
    forbids_anoint = any("cannot be anointed" in str(ln).lower() for ln in (cand_it.unique_lines or ()))
    if forbids_anoint:
        cand_st.anoint_node = None
        if cand_it.anoint_node is not None or cand_it.anoint_name is not None:
            cand_it = copy.copy(cand_it)
            cand_it.anoint_node = None
            cand_it.anoint_name = None
        return cand_it
    src_node = cand_it.anoint_node or (cur_am.anoint_node if cur_am is not None else None) or cur_st.anoint_node
    src_name = cand_it.anoint_name or (cur_am.anoint_name if cur_am is not None else None)
    if src_node and cand_it.anoint_node != src_node:
        cand_it = copy.copy(cand_it)
        cand_it.anoint_node = src_node
        cand_it.anoint_name = src_name
    cand_st.anoint_node = cand_it.anoint_node
    return cand_it


def _free_search_score(
    res: sim.SimResult,
    stage: StageSpec,
    *,
    ehp_bonus_weight: float = 0.0,
    rarity_weight: float = 0.0,
) -> float:
    """Objective helper for free universal gear search respecting legality, fun gate, EHP, and rarity floor."""
    ehp_b = (ehp_bonus_weight * math.log(max(500.0, res.pob_ehp_est))) if ehp_bonus_weight > 0.0 else 0.0
    soft_ehp = _soft_target_ehp_bonus(res, stage)
    missing_fun = max(0, int(getattr(stage, "min_fun_criteria", 0) or 0) - _fun_criteria_met(res))
    fun_pen = 1e4 * missing_fun
    viol_pen = 0.0 if res.legal else 1e6 * max(1, len(res.violations))
    min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
    iir_pen = 0.0
    if min_iir > 0.0:
        cur_iir = _equip_item_rarity_pct(res)
        if cur_iir < min_iir:
            w = max(2.5, rarity_weight)
            iir_pen = w * ((min_iir - cur_iir) / min_iir)
    return float(res.objective) + ehp_b + soft_ehp - fun_pen - viol_pen - iir_pen


def _whole_build_cost_within_budget(
    state: sim.BuildState,
    stage: StageSpec | None = None,
) -> tuple[bool, float, econ.BuildCostBreakdown | None]:
    """Return ``(ok, total_div, breakdown)`` for the complete build state against tier/stage caps."""
    eff_stage = state.stage if stage is None else stage
    if str(getattr(eff_stage, "tier", "") or "") == "chase" and getattr(eff_stage, "budget_cap_div", None) is None:
        return True, 0.0, None
    bd = econ.estimate_build_total_cost_div(state, eff_stage)
    cap = bd.budget_cap_div if bd.budget_cap_div is not None else getattr(eff_stage, "budget_cap_div", None)
    ok = (not bd.violations) and (cap is None or float(bd.total_div) <= float(cap) + 1e-6)
    return ok, float(bd.total_div), bd


def _lineage_price_within_budget(
    name: str,
    stage: StageSpec,
    *,
    remaining_budget_div: float | None = None,
) -> bool:
    """Fast pre-check: skip unaffordable Lineage supports up front when standalone price > stage budget cap."""
    cap = getattr(stage, "budget_cap_div", None)
    tier = str(getattr(stage, "tier", "") or "")
    if cap is None:
        cap = rp.TIER_TOTAL_BUILD_DIV_CAP.get(tier)
    if remaining_budget_div is not None:
        cap = float(remaining_budget_div) if cap is None else min(float(cap), float(remaining_budget_div))
    if cap is None:
        return True
    try:
        probe = types.SimpleNamespace(supports=(name,), enabled=True)
        cost = float(econ.estimate_lineage_supports_cost_div((probe,), tier or "mid"))
        return cost <= float(cap) + 1e-6
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


_COUPLED_2SLOT_PAIRS: tuple[tuple[str, str], ...] = (
    ("Weapon1", "Offhand1"),
    ("BodyArmour1", "Helm1"),
    ("BodyArmour1", "Belt1"),
    ("BodyArmour1", "Offhand1"),
    ("Ring1", "Ring2"),
    ("Belt1", "Ring1"),
    ("Belt1", "Ring2"),
    ("Weapon1", "Amulet1"),
    ("Weapon1", "Gloves1"),
    ("Gloves1", "Boots1"),
    ("Helm1", "Gloves1"),
    ("Amulet1", "Ring1"),
)

_CHEAP_REPAIR_RUNES: tuple[str, ...] = ("Iron Rune", "Glacial Rune", "Desert Rune", "Storm Rune")


def _single_item_cost_div(it: im.LiteralItem, tier: str) -> float:
    """Estimate standalone Divine Orb cost of a single item (base + special mods + socketables)."""
    try:
        if it.rarity == "Unique":
            base, _ = econ.estimate_unique_item_cost_div(it, tier)
        else:
            base, _ = econ.estimate_rare_item_cost_div(it, tier)
        soc = econ.estimate_socketables_cost_div({it.slot: it}, tier)
        return float(base) + float(soc)
    except (KeyError, ValueError, TypeError):
        return 0.0


def _strip_special_mod_flags(it: im.LiteralItem) -> im.LiteralItem | None:
    """Return a copy of ``it`` with corrupted/sanctified/desecrated/essence special flags stripped, or ``None``."""
    changed = False
    new_affs = []
    for a in it.affixes:
        if bool(getattr(a, "is_desecrated", False)) or bool(getattr(a, "is_essence", False)):
            changed = True
            new_affs.append(replace(a, is_desecrated=False, is_essence=False))
        else:
            new_affs.append(a)
    has_corr = bool(
        getattr(it, "is_corrupted", False)
        or getattr(it, "corrupted", False)
        or getattr(it, "is_sanctified", False)
        or getattr(it, "corrupted_implicit_lines", ())
    )
    if not changed and not has_corr:
        return None
    out = copy.copy(it)
    out.affixes = new_affs
    out.corrupted = False
    out.is_corrupted = False
    out.is_sanctified = False
    out.corrupted_implicit_lines = ()
    return out


def _supports_budget_ok_fn(fn: Any) -> bool:
    """Return True when ``fn`` accepts a ``budget_ok_fn`` keyword argument."""
    try:
        params = inspect.signature(fn).parameters
        return "budget_ok_fn" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        return False


def _item_mmkp_stat_vec(it: im.LiteralItem | None) -> tuple[float, float, float, float, float, float, float, float]:
    """Return ``(fire_res, cold_res, light_res, str, dex, int, spirit, item_rarity)`` from ``it.computed_global``."""
    if it is None:
        return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    cg = it.computed_global
    all_ele = float(cg.get("all_ele_res", 0.0) or 0.0)
    all_attr = float(cg.get("all_attr", 0.0) or 0.0)
    return (
        float(cg.get("fire_res", 0.0) or 0.0) + all_ele,
        float(cg.get("cold_res", 0.0) or 0.0) + all_ele,
        float(cg.get("light_res", 0.0) or 0.0) + all_ele,
        float(cg.get("str", 0.0) or 0.0) + all_attr,
        float(cg.get("dex", 0.0) or 0.0) + all_attr,
        float(cg.get("int", 0.0) or 0.0) + all_attr,
        float(cg.get("spirit", 0.0) or 0.0),
        float(cg.get("item_rarity", 0.0) or 0.0),
    )


def _item_mmkp_limit_tags(it: im.LiteralItem, *, include_unique_name: bool = True) -> set[str]:
    """Return canonical ``Limit: 1`` tags for ``it`` (duplicate unique name + Limit-1 augments)."""
    tags: set[str] = set()
    if include_unique_name and it.rarity == "Unique" and it.name:
        tags.add(f"uniq:{it.name.strip().lower()}")
    if it.augments:
        limited_reg = val.load_limited_augments()
        for an in it.augments:
            ck = _canonical_aug_key(an)
            entry = limited_reg.get(ck)
            if entry is not None:
                tags.add(f"aug:{entry.limit_group or ck}")
    return tags


def _build_mmkp_resource_caps(
    cur_st: sim.BuildState,
    cur_res: sim.SimResult,
    active_slots: Sequence[str],
    stage: StageSpec,
    *,
    stage_attr_bud: int | None = None,
    slack_margin: float = 0.0,
) -> tuple[tuple[float, ...], bool]:
    """Compute MMKP ``resource_caps`` matching ``(-fire, -cold, -light, -str, -dex, -int, -spirit, -iir[, attr_pts])``.

    Uses absolute negated stats per candidate so ``mmkp.build_ring_pair_group``'s
    ``2 * other`` Kalandra reflection is exact without double-counting incumbent offsets.
    """
    slot_set = set(active_slots)
    sum_cur = [0.0] * 8
    for sl in slot_set:
        sv = _item_mmkp_stat_vec(cur_st.items.get(sl))
        for m in range(8):
            sum_cur[m] += sv[m]

    # Current build stats (min across WS1/WS2 so both weapon sets stay legal).
    cur_fire = min(float(cur_res.ws1_stats.fire_res_raw), float(cur_res.ws2_stats.fire_res_raw))
    cur_cold = min(float(cur_res.ws1_stats.cold_res_raw), float(cur_res.ws2_stats.cold_res_raw))
    cur_light = min(float(cur_res.ws1_stats.light_res_raw), float(cur_res.ws2_stats.light_res_raw))
    cs_a, cd_a, ci_a = _min_ws_attrs(cur_res)
    rs_a, rd_a, ri_a = _calc_required_attrs(cur_st)
    cur_spirit_unres = min(
        float(cur_res.spirit_ledger.unreserved_spirit),
        float(cur_res.spirit_ws2.unreserved_spirit),
    )
    cur_iir = _equip_item_rarity_pct(cur_res)
    min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
    res_floor = 75.0 if stage.require_ele_res_cap else -1e6

    # Feasibility requires: sum_g (-stat_g) <= (cur_total_stat - sum_cur_stat) - eff_floor + slack_margin.
    # Use eff_floor = min(floor, cur_stat) so an already-satisfied floor is strictly protected while a
    # pre-existing soft deficit (e.g. IIR before Phase D3b) is never worsened and incumbent stays feasible.
    big = 1e6
    eff_f = min(res_floor, cur_fire) if stage.require_ele_res_cap else -big
    eff_c = min(res_floor, cur_cold) if stage.require_ele_res_cap else -big
    eff_l = min(res_floor, cur_light) if stage.require_ele_res_cap else -big
    eff_s = min(float(rs_a), float(cs_a)) if rs_a > 0 else -big
    eff_d = min(float(rd_a), float(cd_a)) if rd_a > 0 else -big
    eff_i = min(float(ri_a), float(ci_a)) if ri_a > 0 else -big
    eff_sp = min(0.0, cur_spirit_unres)
    eff_iir = min(min_iir, cur_iir) if min_iir > 0.0 else -big
    caps: list[float] = [
        (cur_fire - sum_cur[0]) - eff_f + slack_margin if stage.require_ele_res_cap else big,
        (cur_cold - sum_cur[1]) - eff_c + slack_margin if stage.require_ele_res_cap else big,
        (cur_light - sum_cur[2]) - eff_l + slack_margin if stage.require_ele_res_cap else big,
        (float(cs_a) - sum_cur[3]) - eff_s + slack_margin if rs_a > 0 else big,
        (float(cd_a) - sum_cur[4]) - eff_d + slack_margin if rd_a > 0 else big,
        (float(ci_a) - sum_cur[5]) - eff_i + slack_margin if ri_a > 0 else big,
        (cur_spirit_unres - sum_cur[6]) - eff_sp + slack_margin,
        (cur_iir - sum_cur[7]) - eff_iir + slack_margin if min_iir > 0.0 else big,
    ]
    has_attr_bud = stage_attr_bud is not None
    if has_attr_bud:
        other_attr_pts = sum(
            _rare_explicit_attr_pts(it)
            for s_k, it in cur_st.items.items()
            if s_k not in slot_set and it.rarity == "Rare"
        )
        caps.append(float(max(0, int(stage_attr_bud) - other_attr_pts)))
    return tuple(caps), has_attr_bud


def _apply_multi_slot_swap(
    base_state: sim.BuildState,
    slot_updates: Mapping[str, im.LiteralItem],
    stage_attr_bud: int | None,
) -> sim.BuildState | None:
    """Apply a multi-slot gear update enforcing handedness, ring legality, unique constraints, and attr budget."""
    if not slot_updates:
        return None
    cand_st = copy.copy(base_state)
    new_items = dict(base_state.items)
    for sl, it in slot_updates.items():
        it_cls = _item_weapon_class(it)
        if sl in ("Offhand1", "Offhand2", "Offhand3") and it_cls in _TWO_HAND_WEAPON_CLASSES:
            return None
        new_items[sl] = _sync_amulet_anoint_for_swap(cand_st, base_state, sl, it)
    for ws in (1, 2, 3):
        w_sl, o_sl = f"Weapon{ws}", f"Offhand{ws}"
        w_it = new_items.get(w_sl)
        oh_it = new_items.get(o_sl)
        if oh_it is None:
            continue
        w_cls = _item_weapon_class(w_it)
        oh_cls = _item_weapon_class(oh_it)
        bad_2h = w_cls in _TWO_HAND_WEAPON_CLASSES and not (w_cls == "Bows" and oh_cls == "Quivers")
        bad_quiver = oh_cls == "Quivers" and w_cls != "Bows"
        if bad_2h or bad_quiver:
            if o_sl in slot_updates:
                return None
            new_items.pop(o_sl, None)
    if _is_illegal_pair_items(new_items):
        return None
    if stage_attr_bud is not None:
        tot_attr_pts = sum(_rare_explicit_attr_pts(it) for it in new_items.values() if it.rarity == "Rare")
        if tot_attr_pts > int(stage_attr_bud):
            return None
    cand_st.items = new_items
    return cand_st


def _run_mmkp_budget_repair_pass(
    cur_st: sim.BuildState,
    cur_res: sim.SimResult,
    stage: StageSpec,
    config: OptimizerConfig,
    *,
    cap: float,
    per_slot_cap: float | None,
    bd: econ.BuildCostBreakdown,
    gs_u: Any,
    require_sockets: bool,
    min_iir: float,
    preserve_cheap_augs_fn: Callable[[str, im.LiteralItem, im.LiteralItem | None], list[str]],
    eval_cand_fn: Callable[[sim.BuildState], tuple[sim.SimResult, bool, float, econ.BuildCostBreakdown | None]],
    deadline: float | None = None,
) -> tuple[sim.BuildState, sim.SimResult] | None:
    """Global MMKP budget-optimal downgrade pass across expensive slots before greedy fallback."""
    tier = str(getattr(stage, "tier", "mid") or "mid")
    cur_total = float(bd.total_div)
    if cur_total <= float(cap) + 1e-6:
        return None
    exp_slots = [
        sl
        for sl, sc in sorted(bd.per_slot_div.items(), key=lambda kv: (-kv[1], kv[0]))
        if sc > 0.25 and sl in cur_st.items and sl not in _FLASK_CHARM_SLOT_SET
    ][:8]
    if not exp_slots:
        return None
    # Keep Ring1 and Ring2 coupled if either has Kalandra's Touch.
    has_kt = any(
        (cur_st.items.get(r_sl) is not None and cur_st.items[r_sl].name == "Kalandra's Touch")
        for r_sl in ("Ring1", "Ring2")
    )
    if has_kt:
        for r_sl in ("Ring1", "Ring2"):
            if r_sl in cur_st.items and r_sl not in exp_slots:
                exp_slots.append(r_sl)

    sw_r, sh_r = _compute_gear_stat_weights_and_shadows(
        cur_st, cur_res, stage, attr_safety_margin=config.attr_safety_margin
    )
    stage_attr_bud = rp.stage_generic_rare_attr_budget(stage.stage_num, stage.tier)
    slot_raw_cands: dict[str, list[tuple[im.LiteralItem, float, float]]] = {}
    base_obj = float(cur_res.objective)

    for sl in exp_slots:
        if deadline is not None and time.perf_counter() >= deadline:
            break
        it_old = cur_st.items[sl]
        c_old = _single_item_cost_div(it_old, tier)
        cands_sl: list[im.LiteralItem] = []
        seen_fp = {_literal_item_fingerprint(it_old)}

        def _add_cand(
            c_it: im.LiteralItem | None,
            _seen: set[tuple[Any, ...]] = seen_fp,
            _out: list[im.LiteralItem] = cands_sl,
        ) -> None:
            if c_it is None:
                return
            fp = _literal_item_fingerprint(c_it)
            if fp not in _seen:
                _seen.add(fp)
                _out.append(c_it)

        # 1) Cheap augment replacement on existing item.
        if it_old.augments:
            cheap_a = preserve_cheap_augs_fn(sl, it_old, it_old)
            if cheap_a and list(cheap_a) != list(it_old.augments):
                it_ca = copy.copy(it_old)
                it_ca.augments = list(cheap_a)
                try:
                    cat.finalize_unified_item(it_ca)
                    _add_cand(it_ca)
                except (KeyError, ValueError, RuntimeError, TypeError):
                    pass

        # 2) Strip special-mod flags if Rare.
        if it_old.rarity == "Rare":
            stripped = _strip_special_mod_flags(it_old)
            if stripped is not None:
                try:
                    cat.finalize_unified_item(stripped)
                    _add_cand(stripped)
                except (KeyError, ValueError, RuntimeError, TypeError):
                    pass

        # 3) Budget-tier cheap Rare downgrade (<= 1.5 Div or per_slot_cap).
        budget_target = min(1.5, float(per_slot_cap)) if per_slot_cap is not None else 1.5
        if gs_u is not None:
            try:
                bases = gs_u.all_legal_bases_for_slot(
                    sl, stage, allowed_weapon_classes=cur_st.spec.allowed_weapon_classes, archetype=None
                )
                pick_bases = _select_diverse_rare_bases(bases, sl, 1, include_rarity_bases=(min_iir > 0.0))
                if pick_bases:
                    an_n = it_old.anoint_node if sl == "Amulet1" else None
                    an_nm = it_old.anoint_name if sl == "Amulet1" else None
                    synth_pareto = getattr(gs_u, "synthesize_pareto_rares_for_slot", None)
                    if callable(synth_pareto):
                        raw_p = synth_pareto(
                            sl,
                            pick_bases,
                            stage,
                            sw_r,
                            constraint_shadows=sh_r,
                            focus_modes=("balanced",),
                            remaining_budget_div=budget_target,
                            include_special_mods=False,
                            quality=0,
                            augments=(),
                            anoint_node=an_n,
                            anoint_name=an_nm,
                        )
                        for entry in raw_p[:2]:
                            if isinstance(entry, tuple) and entry and isinstance(entry[0], im.LiteralItem):
                                c_it = copy.copy(entry[0])
                                if require_sockets or it_old.augments:
                                    c_it.augments = preserve_cheap_augs_fn(sl, c_it, it_old)
                                cat.finalize_unified_item(c_it)
                                _add_cand(c_it)
                    else:
                        c_it = gs_u.synthesize_optimal_rare(
                            sl,
                            pick_bases[0],
                            stage,
                            sw_r,
                            constraint_shadows=sh_r,
                            augments=(),
                            quality=0,
                            anoint_node=an_n,
                            anoint_name=an_nm,
                            focus_mode="balanced",
                        )
                        c_it = copy.copy(c_it)
                        if require_sockets or it_old.augments:
                            c_it.augments = preserve_cheap_augs_fn(sl, c_it, it_old)
                        cat.finalize_unified_item(c_it)
                        _add_cand(c_it)
            except (KeyError, ValueError, RuntimeError, TypeError):
                pass

        # 4) Ultra-cheap fallback downgrade (step down affixes or stage rare on same base).
        if it_old.rarity == "Rare" and len(it_old.affixes) > 1:
            step_it = copy.copy(it_old)
            step_it.affixes = list(it_old.affixes[: max(1, len(it_old.affixes) - 2)])
            step_it.corrupted = False
            step_it.is_corrupted = False
            step_it.is_sanctified = False
            step_it.corrupted_implicit_lines = ()
            if require_sockets or it_old.augments:
                step_it.augments = preserve_cheap_augs_fn(sl, step_it, it_old)
            try:
                cat.finalize_unified_item(step_it)
                _add_cand(step_it)
            except (KeyError, ValueError, RuntimeError, TypeError):
                pass
        elif it_old.rarity == "Unique":
            try:
                fb_it = _build_stage_rare_item(
                    sl,
                    it_old.base_name,
                    stage,
                    cur_st.spec.default_armour_archetypes[0],
                    augments=(),
                    anoint_node=(cur_st.anoint_node if sl == "Amulet1" else None),
                )
                if require_sockets or it_old.augments:
                    fb_it.augments = preserve_cheap_augs_fn(sl, fb_it, it_old)
                cat.finalize_unified_item(fb_it)
                _add_cand(fb_it)
            except (KeyError, ValueError, RuntimeError, TypeError):
                pass

        scored_sl: list[tuple[im.LiteralItem, float, float]] = [(it_old, 0.0, c_old)]
        for c_it in cands_sl[:3]:
            c_cost = _single_item_cost_div(c_it, tier)
            if c_cost >= c_old - 1e-6:
                continue
            if per_slot_cap is not None and c_cost > float(per_slot_cap) + 1e-6:
                continue
            probe_st = _apply_multi_slot_swap(cur_st, {sl: c_it}, stage_attr_bud)
            if probe_st is None:
                continue
            try:
                r_p = sim.evaluate_build_state(probe_st)
                dv = float(r_p.objective) - base_obj - (0.0 if r_p.legal else 0.5 * len(r_p.violations))
            except (KeyError, ValueError, RuntimeError, TypeError):
                continue
            scored_sl.append((c_it, dv, c_cost))
        if len(scored_sl) >= 2 or (has_kt and sl in ("Ring1", "Ring2")):
            slot_raw_cands[sl] = scored_sl

    active_slots = list(slot_raw_cands.keys())
    if not active_slots:
        return None

    # Build Limit-1 bitmask registry across all candidate items in active_slots.
    tag_bits: dict[str, int] = {}

    def _mask_for(it: im.LiteralItem, *, inc_uniq: bool) -> int:
        m = 0
        for tag in _item_mmkp_limit_tags(it, include_unique_name=inc_uniq):
            bit = tag_bits.get(tag)
            if bit is None:
                bit = 1 << len(tag_bits)
                tag_bits[tag] = bit
            m |= bit
        return m

    pair_rings = has_kt and ("Ring1" in slot_raw_cands) and ("Ring2" in slot_raw_cands)
    other_cost = max(0.0, cur_total - sum(_single_item_cost_div(cur_st.items[sl], tier) for sl in active_slots))
    eff_cost_cap = float(cap) - other_cost
    if eff_cost_cap < -1e-6:
        return None

    res_caps, has_attr_bud = _build_mmkp_resource_caps(
        cur_st, cur_res, active_slots, stage, stage_attr_bud=stage_attr_bud, slack_margin=5.0
    )

    def _to_mmkp_cand(
        sl: str, g_idx: int, j_idx: int, it: im.LiteralItem, val: float, cost: float
    ) -> mmkp.MMKPCandidate:
        sv = _item_mmkp_stat_vec(it)
        res_t: tuple[float, ...] = tuple(-x for x in sv)
        if has_attr_bud:
            ap = float(_rare_explicit_attr_pts(it)) if it.rarity == "Rare" else 0.0
            res_t = (*res_t, ap)
        return mmkp.MMKPCandidate(
            cand_id=f"{sl}:{j_idx}",
            group_idx=g_idx,
            value=float(val),
            cost=float(cost),
            resources=res_t,
            limit_mask=_mask_for(it, inc_uniq=(sl in ("Ring1", "Ring2"))),
            payload=(sl, it),
        )

    groups: list[list[mmkp.MMKPCandidate]] = []
    group_kind: list[tuple[str, ...]] = []
    for sl in active_slots:
        if pair_rings and sl in ("Ring1", "Ring2"):
            continue
        g_idx = len(groups)
        groups.append(
            [_to_mmkp_cand(sl, g_idx, j, it, val, cost) for j, (it, val, cost) in enumerate(slot_raw_cands[sl])]
        )
        group_kind.append((sl,))
    if pair_rings:
        g_idx = len(groups)
        r1_c = [
            _to_mmkp_cand("Ring1", g_idx, j, it, val, cost) for j, (it, val, cost) in enumerate(slot_raw_cands["Ring1"])
        ]
        r2_c = [
            _to_mmkp_cand("Ring2", g_idx, j, it, val, cost) for j, (it, val, cost) in enumerate(slot_raw_cands["Ring2"])
        ]
        paired = mmkp.build_ring_pair_group(
            r1_c,
            r2_c,
            is_kalandra_fn=lambda c: isinstance(c.payload, tuple) and c.payload[1].name == "Kalandra's Touch",
        )
        if paired:
            groups.append(paired)
            group_kind.append(("Ring1", "Ring2"))

    if not groups:
        return None

    t_lim = min(0.10, max(0.02, deadline - time.perf_counter())) if deadline is not None else 0.10
    sols = mmkp.solve_mmkp_topk(
        groups,
        resource_caps=res_caps,
        cost_cap=eff_cost_cap,
        top_k=6,
        min_hamming=1,
        node_limit=30000,
        time_limit_s=t_lim,
    )
    if not sols:
        # Relax soft stat constraints slightly so exact sim evaluation decides legality.
        relaxed_caps = tuple(c + 25.0 if idx < 8 else c for idx, c in enumerate(res_caps))
        sols = mmkp.solve_mmkp_topk(
            groups,
            resource_caps=relaxed_caps,
            cost_cap=eff_cost_cap,
            top_k=6,
            min_hamming=1,
            node_limit=20000,
            time_limit_s=t_lim,
        )
        if not sols:
            m_sol = mmkp.solve_mmkp_mheu(groups, resource_caps=relaxed_caps, cost_cap=eff_cost_cap, max_iters=120)
            if m_sol is not None and m_sol.feasible:
                sols = [m_sol]

    cur_iir_ok = min_iir <= 0.0 or _equip_item_rarity_pct(cur_res) >= min_iir
    best_mmkp: tuple[tuple[int, int, float], sim.BuildState, sim.SimResult] | None = None
    for sol in sols:
        if deadline is not None and time.perf_counter() >= deadline:
            break
        updates: dict[str, im.LiteralItem] = {}
        for g_idx, j_idx in enumerate(sol.indices):
            payload = groups[g_idx][j_idx].payload
            if len(group_kind[g_idx]) == 2 and isinstance(payload, tuple) and len(payload) == 2:
                (sl1, it1), (sl2, it2) = payload
                updates[sl1] = it1
                updates[sl2] = it2
            elif isinstance(payload, tuple) and len(payload) == 2:
                sl_u, it_u = payload
                updates[sl_u] = it_u
        cand = _apply_multi_slot_swap(cur_st, updates, stage_attr_bud)
        if cand is None:
            continue
        try:
            rc, ok_c, _tot_c, _bd_c = eval_cand_fn(cand)
        except (KeyError, ValueError, RuntimeError, TypeError):
            continue
        if not ok_c:
            continue
        if cur_res.legal and not rc.legal:
            continue
        if cur_iir_ok and min_iir > 0.0 and _equip_item_rarity_pct(rc) < min_iir:
            continue
        rank_k = (1 if rc.legal else 0, -len(rc.violations), float(rc.objective))
        if best_mmkp is None or rank_k > best_mmkp[0]:
            best_mmkp = (rank_k, cand, rc)

    if best_mmkp is not None:
        return best_mmkp[1], best_mmkp[2]
    return None


def _repair_whole_build_budget(
    state: sim.BuildState,
    res: sim.SimResult,
    config: OptimizerConfig,
    *,
    prev_travel_map: Mapping[str, str] | None = None,
    deadline: float | None = None,
    prev_result: UnifiedStageResult | None = None,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Deterministically repair an over-budget build state down to ``total_div <= budget_cap_div``."""
    ok, _total_div, bd = _whole_build_cost_within_budget(state)
    if ok or (state.stage.budget_cap_div is None and (bd is None or not bd.violations)):
        return state, res

    stage = state.stage
    tier = str(getattr(stage, "tier", "mid") or "mid")
    cap = (
        bd.budget_cap_div
        if (bd is not None and bd.budget_cap_div is not None)
        else getattr(stage, "budget_cap_div", None)
    )
    per_slot_cap = None if bd is None else bd.per_slot_cap_div
    cur_st, cur_res = state, res
    sup_cat = cat._support_catalog()
    gs_u = _load_gear_synth()
    max_flips = (
        _remaining_travel_flips(prev_result, cur_st)
        if prev_result is not None
        else (stage.max_respec_from_prev if (stage.max_respec_from_prev and stage.max_respec_from_prev > 0) else None)
    )
    min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
    require_sockets = bool(stage.require_full_runes or stage.stage_num >= 5)

    def _used_limit_ids(items_map: Mapping[str, im.LiteralItem], skip: tuple[str, int] | None = None) -> set[str]:
        used: set[str] = set()
        limited_reg = val.load_limited_augments()
        for sk, it_u in items_map.items():
            if not it_u.augments:
                continue
            for idx_u, an_u in enumerate(it_u.augments):
                if skip is not None and sk == skip[0] and idx_u == skip[1]:
                    continue
                ck_u = _canonical_aug_key(an_u)
                used.add(an_u)
                entry_u = limited_reg.get(ck_u)
                if entry_u is not None:
                    used.add(ck_u)
                    if entry_u.limit_group:
                        used.add(entry_u.limit_group)
        return used

    def _item_socket_restr(it: im.LiteralItem) -> tuple[bool, bool]:
        if gs_u is not None and callable(getattr(gs_u, "_item_socket_restrictions", None)):
            try:
                r_sr = gs_u._item_socket_restrictions(it)
                return (bool(r_sr[0]), bool(r_sr[1]))
            except (KeyError, ValueError, TypeError, AttributeError):
                pass
        only_sc = bool(it.computed_global.get("only_soul_cores", 0.0) > 0.0)
        only_ru = bool(it.computed_global.get("only_runes", 0.0) > 0.0)
        ln_low = it.name.lower()
        if "atziri's splendour" in ln_low or "atziri's splendor" in ln_low:
            only_sc = True
        if "runeseeker's call" in ln_low:
            only_ru = True
        for ln in it.all_explicit_lines():
            ll = ln.lower()
            if "only soul cores" in ll:
                only_sc = True
            if "only runes" in ll:
                only_ru = True
        return (only_sc, only_ru)

    def _cheap_aug_candidates(
        sl: str,
        target_item: im.LiteralItem,
        *,
        skip_idx: int | None = None,
        max_cost_exclusive: float | None = None,
        limit: int = 8,
    ) -> list[str]:
        ranked: list[tuple[float, str]] = []
        only_sc, only_ru = _item_socket_restr(target_item)
        used_ids = _used_limit_ids(cur_st.items, skip=(sl, skip_idx) if skip_idx is not None else None)
        if gs_u is not None and hasattr(gs_u, "all_legal_augments_for_item"):
            try:
                legal_entries = gs_u.all_legal_augments_for_item(sl, target_item, stage, used_limit_ids=used_ids)
            except (KeyError, ValueError, RuntimeError, TypeError):
                legal_entries = []
            seen_names: set[str] = set()
            for entry in legal_entries:
                cand_name = str(entry.get("key") or entry.get("name") or "").strip()
                base_name = str(entry.get("name") or cand_name).strip()
                if not cand_name or cand_name in seen_names:
                    continue
                e_type = str(entry.get("type") or "")
                e_type_norm = e_type.lower().replace(" ", "")
                if only_sc and e_type_norm != "soulcore":
                    continue
                if only_ru and e_type_norm != "rune":
                    continue
                if entry.get("limit") == 1 and (
                    cand_name in used_ids
                    or base_name in used_ids
                    or (entry.get("effective_limit_id") in used_ids)
                    or (entry.get("limit_id") is not None and entry.get("limit_id") in used_ids)
                ):
                    continue
                seen_names.add(cand_name)
                try:
                    probe = copy.copy(target_item)
                    probe.augments = [cand_name]
                    unit_cost = float(econ.estimate_socketables_cost_div({sl: probe}, tier))
                except (KeyError, ValueError, TypeError):
                    unit_cost = 999.0
                if max_cost_exclusive is not None and unit_cost >= max_cost_exclusive - 1e-6:
                    continue
                ranked.append((unit_cost, cand_name))
            ranked.sort(key=lambda t: (t[0], t[1]))
        if ranked:
            return [name for _, name in ranked[:limit]]
        if only_sc:
            return []
        try:
            bdef_fb = cat.get_base_def(target_item.base_name)
        except KeyError:
            bdef_fb = None
        fb_out: list[str] = []
        for rn in _CHEAP_REPAIR_RUNES:
            if len(fb_out) >= limit:
                break
            if bdef_fb is not None and not _rune_allowed_on(rn, bdef_fb.item_class, stage.char_lv):
                continue
            if max_cost_exclusive is not None:
                try:
                    probe = copy.copy(target_item)
                    probe.augments = [rn]
                    if float(econ.estimate_socketables_cost_div({sl: probe}, tier)) >= max_cost_exclusive - 1e-6:
                        continue
                except (KeyError, ValueError, TypeError):
                    continue
            fb_out.append(rn)
        return fb_out

    def _preserve_cheap_augs(sl: str, target_item: im.LiteralItem, old_item: im.LiteralItem | None) -> list[str]:
        desired_n = len(old_item.augments) if old_item is not None else 0
        if require_sockets:
            try:
                bdef = cat.get_base_def(target_item.base_name)
                caps = val.get_augment_socket_caps(bdef.item_class, sl)
                if caps is not None:
                    desired_n = max(desired_n, int(caps[0]))
            except (KeyError, ValueError, TypeError):
                pass
        if desired_n <= 0:
            return []
        only_sc, only_ru = _item_socket_restr(target_item)
        old_augs = list(old_item.augments) if (old_item is not None and old_item.augments) else []
        cheap_pool_names = _cheap_aug_candidates(sl, target_item, limit=max(8, desired_n + 4))
        limited_reg = val.load_limited_augments()
        used_ids = _used_limit_ids({k: v for k, v in cur_st.items.items() if k != sl})
        out_augs: list[str] = []
        for idx in range(desired_n):
            picked: str | None = None
            if idx < len(old_augs):
                an = old_augs[idx]
                ck_an = _canonical_aug_key(an)
                entry_an = limited_reg.get(ck_an)
                is_lim_dup = entry_an is not None and (
                    an in used_ids or ck_an in used_ids or (entry_an.limit_group and entry_an.limit_group in used_ids)
                )
                ad_an = im._resolve_augment(an)
                at_an = str(getattr(ad_an, "aug_type", "") or "").lower().replace(" ", "") if ad_an is not None else ""
                is_sc_aug = (at_an == "soulcore") or ("soul core" in an.lower())
                is_ru_aug = (at_an == "rune") or ("rune" in an.lower() and not is_sc_aug)
                restr_ok = not ((only_sc and not is_sc_aug) or (only_ru and not is_ru_aug))
                if not is_lim_dup and restr_ok:
                    try:
                        probe = copy.copy(target_item)
                        probe.augments = [an]
                        acost = float(econ.estimate_socketables_cost_div({sl: probe}, tier))
                    except (KeyError, ValueError, TypeError):
                        acost = 999.0
                    if acost <= 0.2:
                        try:
                            bdef_t = cat.get_base_def(target_item.base_name)
                            im.validate_augment_slot_compatibility(an, bdef_t.item_class)
                            picked = an
                        except (KeyError, ValueError, TypeError):
                            picked = None
            if picked is None:
                for cand_name in cheap_pool_names:
                    ck_c = _canonical_aug_key(cand_name)
                    entry_c = limited_reg.get(ck_c)
                    if entry_c is not None and (
                        cand_name in used_ids
                        or ck_c in used_ids
                        or (entry_c.limit_group and entry_c.limit_group in used_ids)
                    ):
                        continue
                    picked = cand_name
                    break
            if picked is not None:
                out_augs.append(picked)
                ck_p = _canonical_aug_key(picked)
                used_ids.add(picked)
                entry_p = limited_reg.get(ck_p)
                if entry_p is not None:
                    used_ids.add(ck_p)
                    if entry_p.limit_group:
                        used_ids.add(entry_p.limit_group)
        return out_augs

    def _eval_cand(cand: sim.BuildState) -> tuple[sim.SimResult, bool, float, econ.BuildCostBreakdown | None]:
        if prev_travel_map is not None:
            r_tmp = sim.evaluate_build_state(cand)
            if any("attributes (" in v for v in r_tmp.violations):
                cand.travel_map = _plan_travel_map_for_state(
                    cand,
                    prev_travel_map=prev_travel_map,
                    lock_prev_travel=(stage.max_respec_from_prev == 0),
                    max_travel_flips=(
                        _remaining_travel_flips(prev_result, cand) if prev_result is not None else max_flips
                    ),
                    attr_safety_margin=config.attr_safety_margin,
                )
        r = sim.evaluate_build_state(cand)
        ok_c, tot_c, bd_c = _whole_build_cost_within_budget(cand, stage)
        return r, ok_c, tot_c, bd_c

    def _try_repair_pass(*, allow_illegal: bool) -> bool:
        nonlocal cur_st, cur_res
        ok, total_div, bd = _whole_build_cost_within_budget(cur_st, stage)
        if ok or bd is None:
            return False
        cur_viols = len(bd.violations)
        must_keep_legal = cur_res.legal and not allow_illegal
        cur_iir_ok = min_iir <= 0.0 or _equip_item_rarity_pct(cur_res) >= min_iir

        # 1) Replace most expensive Lineage support with best legal affordable non-Lineage support (or drop).
        lin_entries: list[tuple[float, int, int, str]] = []
        for si, eq in enumerate(cur_st.skills):
            if not eq.enabled:
                continue
            for pi, sn in enumerate(eq.supports):
                if _is_lineage_support(sup_cat, sn):
                    try:
                        scost = float(
                            econ.estimate_lineage_supports_cost_div(
                                (types.SimpleNamespace(supports=(sn,), enabled=True),), tier
                            )
                        )
                    except (KeyError, ValueError, TypeError):
                        scost = 0.0
                    lin_entries.append((scost, si, pi, sn))
        lin_entries.sort(key=lambda t: -t[0])
        for _sc, si, pi, _sn_bad in lin_entries:
            eq = cur_st.skills[si]
            kept = tuple(s for k, s in enumerate(eq.supports) if k != pi)
            used_fams = {f for s0 in kept for f in gm.SUPPORT_GEM_FAMILIES.get(s0.lower(), ())}
            try:
                legal_alts = sks.datamined_legal_supports(
                    eq.name,
                    char_lv=stage.char_lv,
                    max_support_tier=stage.max_support_tier,
                    allow_lineage=False,
                    candidate_pool=tuple(sup_cat.keys()),
                    other_skills_supports=[e.supports for k, e in enumerate(cur_st.skills) if k != si],
                )
            except (KeyError, ValueError, TypeError, RuntimeError):
                legal_alts = ()
            alt_cands: list[tuple[str, ...]] = [kept]
            ranked_alts = [
                a
                for a in sorted(legal_alts, key=lambda x: (-_sup_static_rank(sup_cat, x), x))
                if a not in kept
                and a not in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS
                and not any(f in used_fams for f in gm.SUPPORT_GEM_FAMILIES.get(a.lower(), ()))
            ]
            for alt_s in ranked_alts[:6]:
                alt_cands.append((*kept[:pi], alt_s, *kept[pi:]))
            best_lin: tuple[sim.BuildState, sim.SimResult, float, int, float] | None = None
            for new_sups in alt_cands:
                cand = copy.copy(cur_st)
                sk_list = list(cur_st.skills)
                sk_list[si] = replace(eq, supports=new_sups)
                cand.skills = tuple(sk_list)
                try:
                    rc, _ok_c, tot_c, bd_c = _eval_cand(cand)
                except (KeyError, ValueError, RuntimeError, TypeError):
                    continue
                if must_keep_legal and not rc.legal:
                    continue
                v_cnt = 0 if bd_c is None else len(bd_c.violations)
                if tot_c < total_div - 1e-6 or v_cnt < cur_viols:
                    key = (1 if rc.legal else 0, -v_cnt, float(rc.objective))
                    if best_lin is None or key > (
                        1 if best_lin[1].legal else 0,
                        -best_lin[3],
                        best_lin[4],
                    ):
                        best_lin = (cand, rc, tot_c, v_cnt, float(rc.objective))
            if best_lin is not None:
                cur_st, cur_res = best_lin[0], best_lin[1]
                return True

        # 2) Replace expensive augments/socketables with the cheapest slot-compatible legal augment.
        aug_entries: list[tuple[float, str, int, str]] = []
        for sl, it in cur_st.items.items():
            if not it.augments:
                continue
            for ai, an in enumerate(it.augments):
                try:
                    probe = copy.copy(it)
                    probe.augments = [an]
                    acost = float(econ.estimate_socketables_cost_div({sl: probe}, tier))
                except (KeyError, ValueError, TypeError):
                    acost = 0.0
                if acost > 0.0:
                    aug_entries.append((acost, sl, ai, an))
        aug_entries.sort(key=lambda t: (-t[0], 1 if ("rabbit" in t[3].lower() or "rarity" in t[3].lower()) else 0))
        if aug_entries:
            for _ac, sl, ai, _an in aug_entries:
                it_old = cur_st.items[sl]
                cheap_names = _cheap_aug_candidates(sl, it_old, skip_idx=ai, max_cost_exclusive=_ac, limit=8)
                best_aug: tuple[sim.BuildState, sim.SimResult, float] | None = None
                for r_name in cheap_names:
                    try:
                        cand = copy.copy(cur_st)
                        it_new = copy.copy(it_old)
                        new_augs = list(it_old.augments)
                        new_augs[ai] = r_name
                        it_new.augments = new_augs
                        cat.finalize_unified_item(it_new)
                        cand.items = {**cur_st.items, sl: it_new}
                        rc, _ok_c, tot_c, bd_c = _eval_cand(cand)
                    except (KeyError, ValueError, RuntimeError, TypeError):
                        continue
                    if must_keep_legal and not rc.legal:
                        continue
                    if cur_iir_ok and min_iir > 0.0 and _equip_item_rarity_pct(rc) < min_iir:
                        continue
                    v_cnt = 0 if bd_c is None else len(bd_c.violations)
                    if (tot_c < total_div - 1e-6 or v_cnt < cur_viols) and (
                        best_aug is None
                        or (
                            (rc.legal and not best_aug[1].legal)
                            or (rc.legal == best_aug[1].legal and float(rc.objective) > best_aug[2])
                        )
                    ):
                        best_aug = (cand, rc, float(rc.objective))
                if best_aug is not None:
                    cur_st, cur_res = best_aug[0], best_aug[1]
                    return True

        # 3) Replace highest-cost jewel with a cheaper legal Rare jewel (fewer mods) or remove it safely.
        if cur_st.jewels:
            jw_costs: list[tuple[float, str, je.Jewel]] = []
            for sid, jw in cur_st.jewels.items():
                try:
                    jc = float(econ.estimate_jewels_cost_div({sid: jw}, tier))
                except (KeyError, ValueError, TypeError):
                    jc = 0.0
                if jc > 0.2:
                    jw_costs.append((jc, sid, jw))
            jw_costs.sort(key=lambda t: -t[0])
            geom_br = je.get_default_geometry() if cur_st.disconnected_nodes else None
            for _jc, sid, jw_old in jw_costs:
                cand_j = copy.copy(cur_st)
                if isinstance(jw_old, je.StandardRareJewel) and len(jw_old.mods) > 1:
                    cheap_jw = je.recompute_standard_rare_jewel(
                        je.StandardRareJewel(jw_old.base_type, sid, (jw_old.mods[0],))
                    )
                    cand_j.jewels = {**cur_st.jewels, sid: cheap_jw}
                else:
                    rem_jewels = {k: v for k, v in cur_st.jewels.items() if k != sid}
                    cand_j.jewels = rem_jewels
                    if cur_st.disconnected_nodes and geom_br is not None:
                        kept_unlocked: set[str] = set()
                        for ojw in rem_jewels.values():
                            if isinstance(ojw, je.FromNothingJewel):
                                try:
                                    kept_unlocked.update(
                                        geom_br.from_nothing_allocatable(
                                            ojw.keystone_name, ascendancy_id=cur_st.ascendancy_id
                                        )
                                    )
                                except (KeyError, ValueError):
                                    pass
                            elif isinstance(ojw, je.ControlledMetamorphosisJewel):
                                try:
                                    kept_unlocked.update(
                                        geom_br.controlled_metamorphosis_allocatable(
                                            ojw.socket_nid, ojw.ring_name, ascendancy_id=cur_st.ascendancy_id
                                        )
                                    )
                                except (KeyError, ValueError):
                                    pass
                        cand_j.disconnected_nodes = tuple(
                            _sorted_nodes({str(n) for n in cur_st.disconnected_nodes} & kept_unlocked)
                        )
                try:
                    rc, _ok_c, tot_c, bd_c = _eval_cand(cand_j)
                    v_cnt = 0 if bd_c is None else len(bd_c.violations)
                    if (
                        (not (must_keep_legal and not rc.legal))
                        and (not (cur_iir_ok and min_iir > 0.0 and _equip_item_rarity_pct(rc) < min_iir))
                        and (tot_c < total_div - 1e-6 or v_cnt < cur_viols)
                    ):
                        cur_st, cur_res = cand_j, rc
                        return True
                except (KeyError, ValueError, RuntimeError, TypeError):
                    continue

        # 3b) Downgrade / clear expensive Amulet anoint before stripping core gear.
        if float(getattr(bd, "anoint_div", 0.0) or 0.0) > 0.25 and cur_st.anoint_node and "Amulet1" in cur_st.items:
            cand_an = copy.copy(cur_st)
            cand_an.anoint_node = None
            am_an = copy.copy(cur_st.items["Amulet1"])
            am_an.anoint_node = None
            am_an.anoint_name = None
            cand_an.items = {**cur_st.items, "Amulet1": am_an}
            try:
                rc, _ok_c, tot_c, bd_c = _eval_cand(cand_an)
                v_cnt = 0 if bd_c is None else len(bd_c.violations)
                if (
                    (not (must_keep_legal and not rc.legal))
                    and (not (cur_iir_ok and min_iir > 0.0 and _equip_item_rarity_pct(rc) < min_iir))
                    and (tot_c < total_div - 1e-6 or v_cnt < cur_viols)
                ):
                    cur_st, cur_res = cand_an, rc
                    return True
            except (KeyError, ValueError, RuntimeError, TypeError):
                pass

        # 4) Replace over-per-slot-cap or highest-cost equipment slot with a cheap budget-tier Rare (<= 1.5 Div).
        slot_entries = sorted(
            bd.per_slot_div.items(),
            key=lambda kv: (
                1 if (per_slot_cap is not None and kv[1] > float(per_slot_cap) + 1e-6) else 0,
                kv[1],
            ),
            reverse=True,
        )
        for sl, s_cost in slot_entries:
            if s_cost <= 0.1 or sl not in cur_st.items:
                continue
            it_old = cur_st.items[sl]
            # 4a) First try stripping expensive special-mod flags if Rare.
            if it_old.rarity == "Rare":
                stripped = _strip_special_mod_flags(it_old)
                if stripped is not None:
                    try:
                        cat.finalize_unified_item(stripped)
                        cand_s = copy.copy(cur_st)
                        cand_s.items = {**cur_st.items, sl: stripped}
                        rc, _ok_c, tot_c, bd_c = _eval_cand(cand_s)
                        v_cnt = 0 if bd_c is None else len(bd_c.violations)
                        if (
                            (not (must_keep_legal and not rc.legal))
                            and (not (cur_iir_ok and min_iir > 0.0 and _equip_item_rarity_pct(rc) < min_iir))
                            and (tot_c < total_div - 1e-6 or v_cnt < cur_viols)
                        ):
                            cur_st, cur_res = cand_s, rc
                            return True
                    except (KeyError, ValueError, RuntimeError, TypeError):
                        pass

            # 4b) Try synthesizing a cheap legal Rare (<= 1.5 Div or per_slot_cap).
            budget_target = min(1.5, float(per_slot_cap)) if per_slot_cap is not None else 1.5
            cheap_cands: list[im.LiteralItem] = []
            if gs_u is not None and sl not in _FLASK_CHARM_SLOT_SET:
                synth_pareto = getattr(gs_u, "synthesize_pareto_rares_for_slot", None)
                try:
                    bases = gs_u.all_legal_bases_for_slot(
                        sl, stage, allowed_weapon_classes=cur_st.spec.allowed_weapon_classes, archetype=None
                    )
                    pick_bases = _select_diverse_rare_bases(bases, sl, 2, include_rarity_bases=(min_iir > 0.0))
                    sw_r, sh_r = _compute_gear_stat_weights_and_shadows(
                        cur_st, cur_res, stage, attr_safety_margin=config.attr_safety_margin
                    )
                    an_n = it_old.anoint_node if sl == "Amulet1" else None
                    an_nm = it_old.anoint_name if sl == "Amulet1" else None
                    if callable(synth_pareto) and pick_bases:
                        raw_p = synth_pareto(
                            sl,
                            pick_bases,
                            stage,
                            sw_r,
                            constraint_shadows=sh_r,
                            focus_modes=("balanced",),
                            remaining_budget_div=budget_target,
                            include_special_mods=False,
                            quality=0,
                            augments=(),
                            anoint_node=an_n,
                            anoint_name=an_nm,
                        )
                        cheap_cands.extend(entry[0] for entry in raw_p if isinstance(entry, tuple) and entry)
                    elif pick_bases:
                        cheap_cands.append(
                            gs_u.synthesize_optimal_rare(
                                sl,
                                pick_bases[0],
                                stage,
                                sw_r,
                                constraint_shadows=sh_r,
                                augments=(),
                                quality=0,
                                anoint_node=an_n,
                                anoint_name=an_nm,
                                focus_mode="balanced",
                            )
                        )
                except (KeyError, ValueError, RuntimeError, TypeError):
                    pass

            # 4c) Step down affixes directly as a guaranteed ultra-cheap fallback.
            if it_old.rarity == "Rare" and len(it_old.affixes) > 1:
                step_it = copy.copy(it_old)
                step_it.affixes = list(it_old.affixes[: max(1, len(it_old.affixes) - 2)])
                step_it.corrupted = False
                step_it.is_corrupted = False
                step_it.is_sanctified = False
                step_it.corrupted_implicit_lines = ()
                cheap_cands.append(step_it)
            elif it_old.rarity == "Unique":
                try:
                    fallback_base = it_old.base_name
                    cheap_cands.append(
                        _build_stage_rare_item(
                            sl,
                            fallback_base,
                            stage,
                            cur_st.spec.default_armour_archetypes[0],
                            augments=(),
                            anoint_node=(cur_st.anoint_node if sl == "Amulet1" else None),
                        )
                    )
                except (KeyError, ValueError, RuntimeError, TypeError):
                    pass

            best_rep: tuple[sim.BuildState, sim.SimResult, float, int, float] | None = None
            for c_it in cheap_cands:
                c_it = copy.copy(c_it)
                if require_sockets or it_old.augments:
                    c_it.augments = _preserve_cheap_augs(sl, c_it, it_old)
                try:
                    cat.finalize_unified_item(c_it)
                except (KeyError, ValueError, RuntimeError, TypeError):
                    pass
                c_it = _sync_amulet_anoint_for_swap(copy.copy(cur_st), cur_st, sl, c_it)
                cand_r = copy.copy(cur_st)
                cand_r.items = {**cur_st.items, sl: c_it}
                if _is_illegal_pair_items(cand_r.items):
                    continue
                try:
                    rc, _ok_c, tot_c, bd_c = _eval_cand(cand_r)
                except (KeyError, ValueError, RuntimeError, TypeError):
                    continue
                if must_keep_legal and not rc.legal:
                    continue
                v_cnt = 0 if bd_c is None else len(bd_c.violations)
                iir_ok_c = (not cur_iir_ok) or min_iir <= 0.0 or _equip_item_rarity_pct(rc) >= min_iir
                if tot_c < total_div - 1e-6 or v_cnt < cur_viols:
                    key = (
                        1 if rc.legal else 0,
                        1 if iir_ok_c else 0,
                        1 if (cap is None or tot_c <= float(cap) + 1e-6) else 0,
                        -v_cnt,
                        -tot_c,
                        float(rc.objective),
                    )
                    if best_rep is None or key > (
                        1 if best_rep[1].legal else 0,
                        1
                        if ((not cur_iir_ok) or min_iir <= 0.0 or _equip_item_rarity_pct(best_rep[1]) >= min_iir)
                        else 0,
                        1 if (cap is None or best_rep[2] <= float(cap) + 1e-6) else 0,
                        -best_rep[3],
                        -best_rep[2],
                        best_rep[4],
                    ):
                        best_rep = (cand_r, rc, tot_c, v_cnt, float(rc.objective))
            if best_rep is not None:
                cur_st, cur_res = best_rep[0], best_rep[1]
                return True

        return False

    # Phase 0: Global MMKP budget-optimal downgrade pass across expensive slots (falls back to greedy if infeasible).
    if cap is not None and bd is not None and (deadline is None or time.perf_counter() < deadline):
        mmkp_rep = _run_mmkp_budget_repair_pass(
            cur_st,
            cur_res,
            stage,
            config,
            cap=float(cap),
            per_slot_cap=per_slot_cap,
            bd=bd,
            gs_u=gs_u,
            require_sockets=require_sockets,
            min_iir=min_iir,
            preserve_cheap_augs_fn=_preserve_cheap_augs,
            eval_cand_fn=_eval_cand,
            deadline=deadline,
        )
        if mmkp_rep is not None:
            return mmkp_rep

    for _it in range(20):
        if _it > 0 and deadline is not None and time.perf_counter() >= deadline:
            break
        ok, _tot, _bd = _whole_build_cost_within_budget(cur_st, stage)
        if ok:
            break
        progressed = _try_repair_pass(allow_illegal=False)
        if not progressed and not cur_res.legal:
            progressed = _try_repair_pass(allow_illegal=True)
        if not progressed:
            break

    return cur_st, cur_res


def _remaining_slot_budget_div(
    state: sim.BuildState,
    slot: str,
    stage: StageSpec,
) -> float | None:
    """Return whole-build remaining budget (in Divines) available for ``slot``."""
    cap = getattr(stage, "budget_cap_div", None)
    if cap is None:
        return None
    _, tot_div, bd = _whole_build_cost_within_budget(state, stage)
    if not math.isfinite(tot_div):
        return 0.0
    cur_slot_cost = 0.0
    if bd is not None and slot in bd.per_slot_div:
        cur_slot_cost = float(bd.per_slot_div[slot])
    elif slot in state.items:
        cur_slot_cost = _single_item_cost_div(state.items[slot], str(getattr(stage, "tier", "mid") or "mid"))
    other_cost = max(0.0, float(tot_div) - max(0.0, cur_slot_cost))
    return max(0.0, float(cap) - other_cost)


def _carry_or_fill_rare_augments(
    slot: str,
    bdef: im.BaseItemDef,
    cur_it: im.LiteralItem | None,
    stage: StageSpec,
) -> tuple[str, ...]:
    """Preserve slot-compatible, level-legal augments from ``cur_it`` (even Unique->Rare) or fill required sockets."""
    caps = val.get_augment_socket_caps(bdef.item_class, slot)
    cap = int(caps[0]) if caps is not None else 0
    if cap <= 0:
        return ()
    kept: list[str] = []
    if cur_it is not None and cur_it.augments:
        for an in cur_it.augments:
            if len(kept) >= cap:
                break
            if _rune_allowed_on(an, bdef.item_class, stage.char_lv):
                kept.append(an)
    if len(kept) < cap and (stage.require_full_runes or (cur_it is not None and len(cur_it.augments) > len(kept))):
        for rn in _rune_fallback_candidates(bdef.item_class, stage=stage):
            if len(kept) >= cap:
                break
            if _rune_allowed_on(rn, bdef.item_class, stage.char_lv):
                kept.append(rn)
    return tuple(kept[:cap])


def _unique_cost_within_budget(
    items: Mapping[str, im.LiteralItem],
    stage: StageSpec,
    ue_mod: Any,
) -> tuple[bool, float]:
    """Return ``(within_budget, cost_div)`` for ``items`` using ``uniques_engine.estimate_build_unique_cost_div``."""
    if ue_mod is None:
        return True, 0.0
    try:
        cost_div, _ = ue_mod.estimate_build_unique_cost_div(items, stage)
        cost_f = float(cost_div)
    except (KeyError, ValueError, RuntimeError, TypeError):
        if stage.budget_cap_div is not None:
            return False, float("inf")
        return True, 0.0
    if stage.budget_cap_div is None:
        return True, cost_f
    return cost_f <= float(stage.budget_cap_div) + 1e-6, cost_f


def _literal_item_fingerprint(it: im.LiteralItem) -> tuple[Any, ...]:
    """Complete canonical fingerprint of a ``LiteralItem`` for exact lossless deduplication."""
    return (
        it.slot,
        it.rarity,
        it.name,
        it.base_name,
        it.ilvl,
        it.quality,
        it.req_lv,
        it.req_str,
        it.req_dex,
        it.req_int,
        it.anoint_node,
        it.anoint_name,
        it.corrupted,
        bool(getattr(it, "is_corrupted", False)),
        bool(getattr(it, "is_sanctified", False)),
        tuple(getattr(it, "corrupted_implicit_lines", ()) or ()),
        tuple(it.augments),
        tuple(it.unique_lines),
        tuple(
            (
                a.table,
                a.mod_name,
                a.gen,
                a.level,
                a.affix_tier,
                tuple(a.families),
                tuple(a.values),
                a.text,
                bool(getattr(a, "is_desecrated", False)),
                bool(getattr(a, "is_essence", False)),
            )
            for a in it.affixes
        ),
        tuple(sorted(it.computed_local.items())),
        tuple(sorted(it.computed_global.items())),
        it.implicit_lines_override,
        tuple(sorted(it.implicit_effects_override.items())) if it.implicit_effects_override is not None else None,
    )


def _ensure_stage_item_rarity(
    state: sim.BuildState,
    res: sim.SimResult,
    config: OptimizerConfig,
    *,
    stat_weights: dict[str, float] | None = None,
    constraint_shadows: dict[str, float] | None = None,
    prev_travel_map: Mapping[str, str] | None = None,
    deadline: float | None = None,
    prev_result: UnifiedStageResult | None = None,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Solver safety net ensuring Late/Chase candidates satisfy ``StageSpec.min_item_rarity`` via free search."""
    stage = state.stage
    min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
    if min_iir <= 0.0 or _equip_item_rarity_pct(res) >= min_iir:
        return state, res

    gs_u = _load_gear_synth()
    ue_u = _load_uniques_engine()
    if gs_u is None and ue_u is None:
        return state, res

    cur_st, cur_res = state, res
    if stat_weights is None or constraint_shadows is None:
        sw, sh = _compute_gear_stat_weights_and_shadows(
            cur_st, cur_res, stage, attr_safety_margin=config.attr_safety_margin
        )
    else:
        sw, sh = dict(stat_weights), dict(constraint_shadows)

    is_full = config.mode == "full"
    max_flips = (
        _remaining_travel_flips(prev_result, cur_st)
        if prev_result is not None
        else (stage.max_respec_from_prev if (stage.max_respec_from_prev and stage.max_respec_from_prev > 0) else None)
    )
    allowed_wcs = cur_st.spec.allowed_weapon_classes

    def _eval_rarity(cand: sim.BuildState, *, ok_bud: bool | None = None) -> tuple[float, sim.SimResult]:
        if prev_travel_map is not None:
            cand.travel_map = _plan_travel_map_for_state(
                cand,
                prev_travel_map=prev_travel_map,
                lock_prev_travel=(stage.max_respec_from_prev == 0),
                max_travel_flips=(_remaining_travel_flips(prev_result, cand) if prev_result is not None else max_flips),
                attr_safety_margin=config.attr_safety_margin,
            )
        r = sim.evaluate_build_state(cand)
        if ok_bud is None:
            ok_bud, _, _ = _whole_build_cost_within_budget(cand, stage)
        sc = _free_search_score(r, stage, rarity_weight=12.0) - (0.0 if ok_bud else 10.0)
        return sc, r

    cur_ok, cur_tot, _ = _whole_build_cost_within_budget(cur_st, stage)
    for _round in range(2 if is_full else 1):
        if deadline is not None and time.perf_counter() >= deadline:
            break
        cur_iir = _equip_item_rarity_pct(cur_res)
        if cur_iir >= min_iir:
            break
        deficit_frac = (min_iir - cur_iir) / min_iir
        elev_sh = {**sh, "item_rarity": max(float(sh.get("item_rarity", 0.0)), 8.0 * deficit_frac + 2.0)}

        # 1) Global socketables pass first (surfaces Rabbit Idol, Legacy of Erian's Cobble, etc.).
        if gs_u is not None:
            try:
                _soc_kw: dict[str, Any] = {}
                if _supports_budget_ok_fn(gs_u.optimize_socketables_global):

                    def _soc_bud_ok_r(st: Any, _ok0: bool = cur_ok, _tot0: float = cur_tot) -> bool:
                        ok_t, tot_t, _ = _whole_build_cost_within_budget(st, stage)
                        return ok_t or ((not _ok0) and tot_t <= _tot0 + 1e-6)

                    _soc_kw["budget_ok_fn"] = _soc_bud_ok_r
                soc_st, soc_res = gs_u.optimize_socketables_global(
                    cur_st,
                    stage,
                    lambda st: sim.evaluate_build_state(st),
                    stat_weights=sw,
                    constraint_shadows=elev_sh,
                    max_rounds=1,
                    **_soc_kw,
                )
                ok_bud, soc_tot, _ = _whole_build_cost_within_budget(soc_st, stage)
                allowed_soc = ok_bud or ((not cur_ok) and soc_tot <= cur_tot + 1e-6)
                if (
                    allowed_soc
                    and not (cur_res.legal and not soc_res.legal)
                    and _free_search_score(soc_res, stage, rarity_weight=12.0)
                    > _free_search_score(cur_res, stage, rarity_weight=12.0)
                ):
                    cur_st, cur_res = soc_st, soc_res
                    cur_ok, cur_tot = ok_bud, soc_tot
            except (KeyError, ValueError, RuntimeError, TypeError):
                pass
        if _equip_item_rarity_pct(cur_res) >= min_iir:
            break

        # 2) Free rarity-focused rare bases/affixes and rarity-positive uniques per slot.
        best_sc = _free_search_score(cur_res, stage, rarity_weight=12.0)
        stage_attr_bud_r = rp.stage_generic_rare_attr_budget(stage.stage_num, stage.tier)
        for slot in _RARITY_SEARCH_SLOTS:
            if deadline is not None and time.perf_counter() >= deadline:
                break
            cur_iir = _equip_item_rarity_pct(cur_res)
            if cur_iir >= min_iir:
                break
            cur_it = cur_st.items.get(slot)
            cands: list[im.LiteralItem] = []
            other_attr_pts = sum(
                _rare_explicit_attr_pts(it) for s_k, it in cur_st.items.items() if s_k != slot and it.rarity == "Rare"
            )

            if gs_u is not None:
                try:
                    rem_attr_pts = None if stage_attr_bud_r is None else max(0, int(stage_attr_bud_r) - other_attr_pts)
                    bases = gs_u.all_legal_bases_for_slot(
                        slot, stage, allowed_weapon_classes=allowed_wcs, archetype=None
                    )
                    pick_bases = _select_diverse_rare_bases(bases, slot, 3 if is_full else 2, include_rarity_bases=True)
                    qual = int(cur_it.quality) if cur_it is not None else 20
                    an_n = cur_it.anoint_node if (cur_it is not None and slot == "Amulet1") else cur_st.anoint_node
                    an_nm = cur_it.anoint_name if (cur_it is not None and slot == "Amulet1") else None
                    for bdef in pick_bases:
                        augs = _carry_or_fill_rare_augments(slot, bdef, cur_it, stage)
                        cands.append(
                            gs_u.synthesize_optimal_rare(
                                slot,
                                bdef,
                                stage,
                                sw,
                                constraint_shadows=elev_sh,
                                augments=augs,
                                quality=qual,
                                anoint_node=an_n,
                                anoint_name=an_nm,
                                max_attr_suffix_points=rem_attr_pts,
                                focus_mode="rarity",
                            )
                        )
                except (KeyError, ValueError, RuntimeError, TypeError):
                    pass

            if ue_u is not None:
                rem_bud = _remaining_slot_budget_div(cur_st, slot, stage)
                try:
                    _u_kw_er = _supported_kwargs(
                        ue_u.prescreen_uniques_for_slot,
                        {"mainhand_class": _item_weapon_class(cur_st.items.get("Weapon1"))},
                    )
                    u_cands = ue_u.prescreen_uniques_for_slot(
                        slot,
                        stage,
                        cur_st,
                        sw,
                        constraint_shadows=elev_sh,
                        allowed_weapon_classes=allowed_wcs,
                        top_k=(6 if is_full else 3),
                        remaining_budget_div=rem_bud,
                        **_u_kw_er,
                    )
                    for u_item, _u_score, _u_meta in u_cands:
                        cands.append(u_item)
                except (KeyError, ValueError, RuntimeError, TypeError):
                    pass

            seen_fp: set[tuple[Any, ...]] = set()
            for cand_it in cands:
                fp = _literal_item_fingerprint(cand_it)
                if fp in seen_fp:
                    continue
                seen_fp.add(fp)
                cand_st = copy.copy(cur_st)
                cand_it = _sync_amulet_anoint_for_swap(cand_st, cur_st, slot, cand_it)
                if cur_st.items.get(slot) == cand_it:
                    continue
                cand_st.items = {**cur_st.items, slot: cand_it}
                if _is_illegal_pair_items(cand_st.items):
                    continue
                cand_attr_pts = other_attr_pts + (_rare_explicit_attr_pts(cand_it) if cand_it.rarity == "Rare" else 0)
                if stage_attr_bud_r is not None and cand_attr_pts > int(stage_attr_bud_r):
                    continue
                ok_bud, cand_tot, _ = _whole_build_cost_within_budget(cand_st, stage)
                allowed_bud = ok_bud or ((not cur_ok) and cand_tot <= cur_tot + 1e-6)
                if not allowed_bud:
                    continue
                try:
                    sc_c, r_c = _eval_rarity(cand_st, ok_bud=allowed_bud)
                except (KeyError, ValueError, RuntimeError, TypeError):
                    continue
                if cur_res.legal and not r_c.legal:
                    continue
                if sc_c > best_sc + 1e-7:
                    cur_st, cur_res, best_sc = cand_st, r_c, sc_c
                    cur_ok, cur_tot = ok_bud, cand_tot

    return cur_st, cur_res


_PROTECTED_FLAGSHIP_UNIQUES: frozenset[str] = frozenset(
    {"Original Sin", "Blood Price", "Mageblood", "Headhunter", "Kalandra's Touch", "Astramentis", "Ingenuity"}
)


def _repair_item_rarity(
    state: sim.BuildState,
    res: sim.SimResult,
    config: OptimizerConfig,
    *,
    prev_travel_map: Mapping[str, str] | None = None,
    prev_result: UnifiedStageResult | None = None,
    pinned_slots: frozenset[str] = frozenset(),
) -> tuple[sim.BuildState, sim.SimResult]:
    """Deterministically raise Equipment Item Rarity % up to ``StageSpec.min_item_rarity`` without adding new violations."""
    stage = state.stage
    min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
    if min_iir <= 0.0 or _equip_item_rarity_pct(res) >= min_iir - 1e-6:
        return state, res

    def _non_iir_viols(r: sim.SimResult) -> list[str]:
        return [v for v in r.violations if "item rarity" not in v.lower()]

    def _is_res_or_attr_viol(v: str) -> bool:
        vl = v.lower()
        return ("resistance" in vl) or (" res " in vl) or ("attributes (" in vl) or ("attribute" in vl)

    def _item_socket_restr(it: im.LiteralItem, gs_mod: Any) -> tuple[bool, bool]:
        if gs_mod is not None and callable(getattr(gs_mod, "_item_socket_restrictions", None)):
            try:
                r_sr = gs_mod._item_socket_restrictions(it)
                return (bool(r_sr[0]), bool(r_sr[1]))
            except (KeyError, ValueError, TypeError, AttributeError):
                pass
        only_sc = bool(it.computed_global.get("only_soul_cores", 0.0) > 0.0)
        only_ru = bool(it.computed_global.get("only_runes", 0.0) > 0.0)
        ln_low = it.name.lower()
        if "atziri's splendour" in ln_low or "atziri's splendor" in ln_low:
            only_sc = True
        if "runeseeker's call" in ln_low:
            only_ru = True
        for ln in it.all_explicit_lines():
            ll = ln.lower()
            if "only soul cores" in ll:
                only_sc = True
            if "only runes" in ll:
                only_ru = True
        return (only_sc, only_ru)

    max_flips = (
        _remaining_travel_flips(prev_result, state)
        if prev_result is not None
        else (stage.max_respec_from_prev if (stage.max_respec_from_prev and stage.max_respec_from_prev > 0) else None)
    )

    def _eval_with_replan(cand: sim.BuildState) -> sim.SimResult:
        r_c = sim.evaluate_build_state(cand)
        if any("attributes (" in v.lower() for v in r_c.violations):
            cand.travel_map = _plan_travel_map_for_state(
                cand,
                prev_travel_map=prev_travel_map,
                lock_prev_travel=(stage.max_respec_from_prev == 0),
                max_travel_flips=(_remaining_travel_flips(prev_result, cand) if prev_result is not None else max_flips),
                attr_safety_margin=config.attr_safety_margin,
            )
            r_c = sim.evaluate_build_state(cand)
        return r_c

    gs_u = _load_gear_synth()
    ue_u = _load_uniques_engine()
    cur_st, cur_res = state, res
    limited_reg = val.load_limited_augments()

    # Phase 1: Rarity socketables on BodyArmour1, Helm1, Gloves1.
    _phase1_augs: tuple[tuple[str, str], ...] = (
        ("BodyArmour1", "Rabbit Idol (Body Armour)"),
        ("Helm1", "Legacy of Erian's Cobble (Helmet)"),
        ("Gloves1", "Soul Core of Azcapa"),
    )
    for slot, aug_name in _phase1_augs:
        if slot in pinned_slots:
            continue
        cur_iir = _equip_item_rarity_pct(cur_res)
        if cur_iir >= min_iir - 1e-6:
            break
        it = cur_st.items.get(slot)
        if it is None:
            continue
        aug_def = im._resolve_augment(aug_name)
        if aug_def is None:
            continue
        if int(getattr(aug_def, "level_req", 0) or 0) > int(stage.char_lv):
            continue
        if it.rarity == "Unique" and not bool(getattr(aug_def, "can_socket_in_unique", True)):
            continue
        try:
            bdef = cat.get_base_def(it.base_name)
            im.validate_augment_slot_compatibility(aug_name, bdef.item_class)
        except (KeyError, ValueError, TypeError):
            continue
        only_sc, only_ru = _item_socket_restr(it, gs_u)
        aug_type_low = str(getattr(aug_def, "aug_type", "") or "").lower()
        if only_sc and aug_type_low != "soulcore":
            continue
        if only_ru and aug_type_low != "rune":
            continue
        aug_ck = _canonical_aug_key(aug_name)
        aug_def_ck = _canonical_aug_key(aug_def.name)
        if any(_canonical_aug_key(a) in (aug_ck, aug_def_ck) for a in it.augments):
            continue
        caps = val.get_augment_socket_caps(bdef.item_class, slot)
        max_socks = int(caps[0]) if caps is not None else 0
        if max_socks <= 0:
            continue
        if len(it.augments) < max_socks:
            replace_idx: int | None = None
            new_augs = (*it.augments, aug_name)
        elif it.augments:
            replace_idx = len(it.augments) - 1
            new_augs = (*it.augments[:-1], aug_name)
        else:
            continue
        # Enforce Limit: 1 against all other equipped augments (registry + AugmentDef).
        reg_entry = limited_reg.get(aug_ck) or limited_reg.get(aug_def_ck)
        is_lim1 = (reg_entry is not None and reg_entry.limit == 1) or getattr(aug_def, "limit", None) == 1
        if is_lim1:
            lim_group = reg_entry.limit_group if reg_entry is not None else None
            lim_id = getattr(aug_def, "limit_id", None)
            conflict = False
            for sk_o, it_o in cur_st.items.items():
                for idx_o, a_o in enumerate(it_o.augments):
                    if sk_o == slot and replace_idx is not None and idx_o == replace_idx:
                        continue
                    ck_o = _canonical_aug_key(a_o)
                    if ck_o in (aug_ck, aug_def_ck):
                        conflict = True
                        break
                    re_o = limited_reg.get(ck_o)
                    if lim_group and re_o is not None and re_o.limit_group == lim_group:
                        conflict = True
                        break
                    if lim_id:
                        ad_o = im._resolve_augment(a_o)
                        if ad_o is not None and getattr(ad_o, "limit_id", None) == lim_id:
                            conflict = True
                            break
                if conflict:
                    break
            if conflict:
                continue
        c_it = copy.copy(it)
        c_it.augments = list(new_augs)
        try:
            cat.finalize_unified_item(c_it)
        except (KeyError, ValueError, RuntimeError, TypeError):
            continue
        cand = copy.copy(cur_st)
        cand.items = {**cur_st.items, slot: c_it}
        try:
            rc = _eval_with_replan(cand)
        except (KeyError, ValueError, RuntimeError, TypeError):
            continue
        if (
            _whole_build_cost_within_budget(cand, stage)[0]
            and _equip_item_rarity_pct(rc) > cur_iir + 1e-6
            and len(_non_iir_viols(rc)) <= len(_non_iir_viols(cur_res))
        ):
            cur_st, cur_res = cand, rc

    # Phase 2: Rarity slot upgrades across jewellery & armour (up to 2 passes).
    _base_p2: tuple[str, ...] = ("Helm1", "Gloves1", "Boots1", "Ring1", "Ring2", "Amulet1")
    allowed_wcs = cur_st.spec.allowed_weapon_classes
    for _pass in range(2):
        if _equip_item_rarity_pct(cur_res) >= min_iir - 1e-6:
            break
        skipped_protected = _pass == 0 and any(
            cur_st.items.get(sl) is not None and cur_st.items[sl].name in _PROTECTED_FLAGSHIP_UNIQUES for sl in _base_p2
        )
        _phase2_slots = tuple(
            sorted(
                (
                    sl
                    for sl in _base_p2
                    if sl not in pinned_slots
                    and (
                        _pass > 0
                        or (cur_st.items.get(sl) is None or cur_st.items[sl].name not in _PROTECTED_FLAGSHIP_UNIQUES)
                    )
                ),
                key=lambda sl: (
                    1 if (cur_st.items.get(sl) is not None and cur_st.items[sl].rarity == "Unique") else 0,
                    _base_p2.index(sl),
                ),
            )
        )
        sw, sh = _compute_gear_stat_weights_and_shadows(
            cur_st, cur_res, stage, attr_safety_margin=config.attr_safety_margin
        )
        clean_moves = 0
        best_fb: tuple[tuple[float, float], sim.BuildState, sim.SimResult] | None = None

        for slot in _phase2_slots:
            cur_iir = _equip_item_rarity_pct(cur_res)
            if cur_iir >= min_iir - 1e-6:
                break
            cur_it = cur_st.items.get(slot)
            cur_non_iir_cnt = len(_non_iir_viols(cur_res))
            cur_non_iir_set = set(_non_iir_viols(cur_res))
            cands: list[im.LiteralItem] = []

            if gs_u is not None:
                try:
                    bases = gs_u.all_legal_bases_for_slot(
                        slot, stage, allowed_weapon_classes=allowed_wcs, archetype=None
                    )
                    diverse = _select_diverse_rare_bases(bases, slot, 4, include_rarity_bases=True)
                    rarity_bases = [
                        b
                        for b in diverse
                        if float(b.implicit_effects.get("item_rarity", 0.0) or 0.0) > 0.0
                        or "rarity" in " ".join(b.implicit_lines).lower()
                    ]
                    if not rarity_bases:
                        rarity_bases = [
                            b
                            for b in bases
                            if float(b.implicit_effects.get("item_rarity", 0.0) or 0.0) > 0.0
                            or "rarity" in " ".join(b.implicit_lines).lower()
                        ]
                    other_bases = [b for b in diverse if b not in rarity_bases]
                    pick_bases: list[im.BaseItemDef] = []
                    seen_bnames: set[str] = set()
                    for b in (*rarity_bases[:2], *other_bases):
                        if len(pick_bases) >= 2:
                            break
                        if b.base_name not in seen_bnames:
                            seen_bnames.add(b.base_name)
                            pick_bases.append(b)
                    if cur_it is not None and cur_it.base_name not in seen_bnames:
                        cur_b = next((b for b in bases if b.base_name == cur_it.base_name), None)
                        if cur_b is not None:
                            seen_bnames.add(cur_b.base_name)
                            pick_bases.append(cur_b)
                    qual = int(cur_it.quality) if cur_it is not None else 20
                    an_n = cur_it.anoint_node if (cur_it is not None and slot == "Amulet1") else cur_st.anoint_node
                    an_nm = cur_it.anoint_name if (cur_it is not None and slot == "Amulet1") else None
                    for bdef in pick_bases:
                        augs = _carry_or_fill_rare_augments(slot, bdef, cur_it, stage)
                        cands.append(
                            gs_u.synthesize_optimal_rare(
                                slot,
                                bdef,
                                stage,
                                sw,
                                constraint_shadows=sh,
                                augments=augs,
                                quality=qual,
                                anoint_node=an_n,
                                anoint_name=an_nm,
                                focus_mode="rarity",
                            )
                        )
                except (KeyError, ValueError, RuntimeError, TypeError):
                    pass

            if ue_u is not None:
                rem_bud = _remaining_slot_budget_div(cur_st, slot, stage)
                try:
                    _u_kw_rr = _supported_kwargs(
                        ue_u.prescreen_uniques_for_slot,
                        {"mainhand_class": _item_weapon_class(cur_st.items.get("Weapon1"))},
                    )
                    u_cands = ue_u.prescreen_uniques_for_slot(
                        slot,
                        stage,
                        cur_st,
                        sw,
                        constraint_shadows=sh,
                        allowed_weapon_classes=allowed_wcs,
                        top_k=6,
                        remaining_budget_div=rem_bud,
                        **_u_kw_rr,
                    )
                    for u_item, _u_score, _u_meta in u_cands:
                        u_iir = max(
                            float(u_item.computed_global.get("item_rarity", 0.0) or 0.0),
                            float(u_item.computed_global.get("item_rarity_pct", 0.0) or 0.0),
                        )
                        if u_iir > 0.0:
                            cands.append(u_item)
                except (KeyError, ValueError, RuntimeError, TypeError):
                    pass

            best_clean: tuple[tuple[bool, float, float], sim.BuildState, sim.SimResult] | None = None
            seen_fp: set[tuple[Any, ...]] = set()
            for cand_it in cands:
                fp = _literal_item_fingerprint(cand_it)
                if fp in seen_fp:
                    continue
                seen_fp.add(fp)
                cand = copy.copy(cur_st)
                cand_it = _sync_amulet_anoint_for_swap(cand, cur_st, slot, cand_it)
                if cur_st.items.get(slot) == cand_it:
                    continue
                cand.items = {**cur_st.items, slot: cand_it}
                if _is_illegal_pair_items(cand.items) or _violates_kalandra_ring_pair(cand.items):
                    continue
                try:
                    rc = _eval_with_replan(cand)
                except (KeyError, ValueError, RuntimeError, TypeError):
                    continue
                if not _whole_build_cost_within_budget(cand, stage)[0]:
                    continue
                rc_iir = _equip_item_rarity_pct(rc)
                rc_non_iir = _non_iir_viols(rc)
                gains_floor = (min(rc_iir, min_iir) - min(cur_iir, min_iir)) > 1e-6
                if len(rc_non_iir) <= cur_non_iir_cnt:
                    if gains_floor:
                        key = (gains_floor, min(rc_iir, min_iir), float(rc.objective))
                        if best_clean is None or key > best_clean[0]:
                            best_clean = (key, cand, rc)
                elif clean_moves == 0 and rc_iir > cur_iir + 1e-6:
                    new_viols = [v for v in rc_non_iir if v not in cur_non_iir_set]
                    if new_viols and all(_is_res_or_attr_viol(v) for v in new_viols):
                        fb_key = (min(rc_iir, min_iir), float(rc.objective))
                        if best_fb is None or fb_key > best_fb[0]:
                            best_fb = (fb_key, cand, rc)

            if best_clean is not None:
                cur_st, cur_res = best_clean[1], best_clean[2]
                clean_moves += 1

        if clean_moves == 0 and _equip_item_rarity_pct(cur_res) < min_iir - 1e-6 and best_fb is not None:
            cur_iir = _equip_item_rarity_pct(cur_res)
            fb_st = best_fb[1]
            arch_fb = cur_st.spec.default_armour_archetypes[0] if cur_st.spec.default_armour_archetypes else "ev_es"
            try:
                rep_fb = _repair_late_resistances(fb_st, arch_fb) if stage.require_ele_res_cap else fb_st
                rep_fb, rc_fb = _repair_stage_attributes(rep_fb, arch_fb, config, None)
            except (KeyError, ValueError, RuntimeError, TypeError):
                break
            if (
                not _is_illegal_pair_items(rep_fb.items)
                and not _violates_kalandra_ring_pair(rep_fb.items)
                and _whole_build_cost_within_budget(rep_fb, stage)[0]
                and _equip_item_rarity_pct(rc_fb) > cur_iir + 1e-6
                and len(_non_iir_viols(rc_fb)) <= len(_non_iir_viols(cur_res))
            ):
                cur_st, cur_res = rep_fb, rc_fb
            else:
                break
        elif clean_moves == 0 and not skipped_protected:
            break

    # Phase 3: Explicit multi-slot no-Andvarius IIR plans (Gold Mageblood Legacy + Gold Ring/Amulet + Rabbit Idol/Helmet IIR)
    if gs_u is not None and (
        _equip_item_rarity_pct(cur_res) < min_iir - 1e-6
        or any(cur_st.items.get(rs) is not None and cur_st.items[rs].name == "Andvarius" for rs in ("Ring1", "Ring2"))
    ):
        _has_andv = any(
            cur_st.items.get(rs) is not None and cur_st.items[rs].name == "Andvarius" for rs in ("Ring1", "Ring2")
        )
        _sw_p3, _sh_p3 = _compute_gear_stat_weights_and_shadows(
            cur_st, cur_res, stage, attr_safety_margin=config.attr_safety_margin
        )
        _sh_p3 = {**_sh_p3, "item_rarity": max(float(_sh_p3.get("item_rarity", 0.0)), 0.025)}
        _plan_cands: list[sim.BuildState] = []

        # Build a base candidate replacing Andvarius (if any) with a rarity-focused Gold Ring, keeping the rest.
        _base_no_andv = copy.copy(cur_st)
        _base_no_andv.items = dict(cur_st.items)
        _changed_p3 = False
        for _rs in ("Ring1", "Ring2"):
            _r_it = _base_no_andv.items.get(_rs)
            if _r_it is not None and _r_it.name == "Andvarius" and _rs not in pinned_slots:
                try:
                    _r_bases = gs_u.all_legal_bases_for_slot(
                        _rs, stage, allowed_weapon_classes=allowed_wcs, archetype=None
                    )
                    _gold_r = next((b for b in _r_bases if b.base_name == "Gold Ring"), None)
                    if _gold_r is not None:
                        _base_no_andv.items[_rs] = gs_u.synthesize_optimal_rare(
                            _rs,
                            _gold_r,
                            stage,
                            _sw_p3,
                            constraint_shadows=_sh_p3,
                            augments=(),
                            quality=20,
                            focus_mode="rarity",
                        )
                        _changed_p3 = True
                except (KeyError, ValueError, RuntimeError, TypeError):
                    pass

        # Option A: Gold Mage's Legacy on Mageblood in Chase (+ Gold Ring swap if Andvarius was present)
        _belt_p3 = _base_no_andv.items.get("Belt1")
        if (
            stage.tier == "chase"
            and "Belt1" not in pinned_slots
            and _belt_p3 is not None
            and _belt_p3.name == "Mageblood"
        ):
            for _legs_g in (
                ("Diamond", "Diamond", "Gold", "Bismuth"),
                ("Diamond", "Gold", "Silver", "Bismuth"),
            ):
                try:
                    _mb_g = _build_unified_mageblood("chase", slot="Belt1", legacies=_legs_g)
                except (KeyError, ValueError, RuntimeError, TypeError):
                    continue
                _p_mb = copy.copy(_base_no_andv)
                _p_mb.items = {**_base_no_andv.items, "Belt1": _mb_g}
                _plan_cands.append(_p_mb)

        # Option B: Gold Ring + Gold Amulet + Helmet IIR multi-slot rare plan (without Andvarius)
        _p_multi = copy.copy(_base_no_andv)
        _p_multi.items = dict(_base_no_andv.items)
        for _sl_m, _pref_base in (("Ring1", "Gold Ring"), ("Amulet1", "Gold Amulet"), ("Helm1", None)):
            if _sl_m in pinned_slots:
                continue
            _cur_m = _p_multi.items.get(_sl_m)
            if _cur_m is not None and _cur_m.name in _PROTECTED_FLAGSHIP_UNIQUES:
                continue
            try:
                _m_bases = gs_u.all_legal_bases_for_slot(
                    _sl_m, stage, allowed_weapon_classes=allowed_wcs, archetype=None
                )
                _m_pick = (
                    next((b for b in _m_bases if b.base_name == _pref_base), None)
                    if _pref_base is not None
                    else (
                        next((b for b in _m_bases if _cur_m is not None and b.base_name == _cur_m.base_name), None)
                        or (_m_bases[0] if _m_bases else None)
                    )
                )
                if _m_pick is None:
                    continue
                _m_augs = _carry_or_fill_rare_augments(_sl_m, _m_pick, _cur_m, stage)
                _an_n_m = _cur_m.anoint_node if (_cur_m is not None and _sl_m == "Amulet1") else _p_multi.anoint_node
                _an_nm_m = _cur_m.anoint_name if (_cur_m is not None and _sl_m == "Amulet1") else None
                _m_it = gs_u.synthesize_optimal_rare(
                    _sl_m,
                    _m_pick,
                    stage,
                    _sw_p3,
                    constraint_shadows=_sh_p3,
                    augments=_m_augs,
                    quality=20,
                    anoint_node=_an_n_m,
                    anoint_name=_an_nm_m,
                    focus_mode="rarity",
                )
                _m_it = _sync_amulet_anoint_for_swap(_p_multi, _p_multi, _sl_m, _m_it)
                _p_multi.items[_sl_m] = _m_it
                _changed_p3 = True
            except (KeyError, ValueError, RuntimeError, TypeError):
                pass
        if _changed_p3:
            _plan_cands.append(_p_multi)
            if _has_andv:
                _plan_cands.append(_base_no_andv)

        _arch_p3 = cur_st.spec.default_armour_archetypes[0] if cur_st.spec.default_armour_archetypes else "ev_es"
        _cur_non_iir_p3 = len(_non_iir_viols(cur_res))
        for _p_st in _plan_cands:
            if _is_illegal_pair_items(_p_st.items) or _violates_kalandra_ring_pair(_p_st.items):
                continue
            if not _whole_build_cost_within_budget(_p_st, stage)[0]:
                continue
            try:
                if stage.require_ele_res_cap:
                    _p_st = _repair_late_resistances(_p_st, _arch_p3)
                _p_res = _eval_with_replan(_p_st)
            except (KeyError, ValueError, RuntimeError, TypeError):
                continue
            if not _whole_build_cost_within_budget(_p_st, stage)[0]:
                continue
            _p_iir = _equip_item_rarity_pct(_p_res)
            _p_non_iir = len(_non_iir_viols(_p_res))
            if _p_non_iir > _cur_non_iir_p3:
                continue
            _cur_iir_now = _equip_item_rarity_pct(cur_res)
            if _cur_iir_now < min_iir - 1e-6:
                if _p_iir > _cur_iir_now + 1e-6 and (_p_iir >= min_iir - 1e-6 or _p_iir > _cur_iir_now + 5.0):
                    cur_st, cur_res = _p_st, _p_res
                    _cur_non_iir_p3 = _p_non_iir
            elif _has_andv and _p_iir >= min_iir - 1e-6 and _p_res.objective > cur_res.objective + 1e-5:
                cur_st, cur_res = _p_st, _p_res
                _cur_non_iir_p3 = _p_non_iir
                _has_andv = any(
                    cur_st.items.get(rs) is not None and cur_st.items[rs].name == "Andvarius"
                    for rs in ("Ring1", "Ring2")
                )

    return cur_st, cur_res


def _repair_ehp_floor(
    state: sim.BuildState,
    res: sim.SimResult,
    chosen_arch: str,
    config: OptimizerConfig,
    prev_result: UnifiedStageResult | None = None,
    *,
    deadline: float | None = None,
) -> tuple[sim.BuildState, sim.SimResult, str]:
    """Lightweight post-beam EHP repair invoked only when ``pob_ehp_est < stage.min_pob_ehp``."""
    stage = state.stage
    floor = float(stage.min_pob_ehp)
    if floor <= 0.0 or res.pob_ehp_est >= floor - 1e-6:
        return state, res, chosen_arch

    def _non_ehp_viols(r: sim.SimResult) -> set[str]:
        return {v for v in r.violations if "ehp" not in v.lower()}

    cur_st, cur_res, cur_arch = state, res, chosen_arch
    prev_st = prev_result.state if prev_result is not None else None
    lock_prev = bool(prev_result and stage.max_respec_from_prev == 0)
    prev_tm = prev_st.travel_map if prev_st is not None else None

    def _respec_ok(cand: sim.BuildState) -> bool:
        return (
            prev_st is None
            or stage.max_respec_from_prev is None
            or _total_stage_respec(prev_st, cand) <= int(stage.max_respec_from_prev)
        )

    def _eval_ehp_cand(cand: sim.BuildState, arch: str) -> tuple[sim.BuildState, sim.SimResult] | None:
        if _is_illegal_pair_items(cand.items) or _violates_kalandra_ring_pair(cand.items):
            return None
        if not _whole_build_cost_within_budget(cand, stage)[0]:
            return None
        if stage.require_ele_res_cap:
            cand = _repair_late_resistances(cand, arch)
        cand.travel_map = _plan_travel_map_for_state(
            cand,
            prev_travel_map=prev_tm,
            lock_prev_travel=lock_prev,
            max_travel_flips=_remaining_travel_flips(prev_result, cand),
            attr_safety_margin=config.attr_safety_margin,
        )
        if not _respec_ok(cand):
            return None
        try:
            rc = sim.evaluate_build_state(cand)
        except (KeyError, ValueError, RuntimeError, TypeError):
            return None
        return (cand, rc)

    def _accept_ehp(cand: sim.BuildState, rc: sim.SimResult, arch: str) -> bool:
        nonlocal cur_st, cur_res, cur_arch
        if not _non_ehp_viols(rc).issubset(_non_ehp_viols(cur_res)):
            return False
        if (rc.legal and not cur_res.legal) or (
            rc.pob_ehp_est > cur_res.pob_ehp_est + 1e-6 and len(rc.violations) <= len(cur_res.violations)
        ):
            cur_st, cur_res, cur_arch = cand, rc, arch
            return True
        return False

    # 1. Try adding Wind Dancer when legal for char_lv, spirit allows, and not already equipped.
    if not any(eq.name == "Wind Dancer" for eq in cur_st.skills):
        try:
            wd_sp = cat.load_skill_spec("Wind Dancer")
        except (KeyError, ValueError, FileNotFoundError):
            wd_sp = None
        if wd_sp is not None and int(stage.char_lv) >= int(wd_sp.min_level):
            w1_s, w2_s = sim.resolve_character_stats(cur_st, 1), sim.resolve_character_stats(cur_st, 2)
            avs, avd, avi = (
                min(w1_s.strength, w2_s.strength),
                min(w1_s.dexterity, w2_s.dexterity),
                min(w1_s.intelligence, w2_s.intelligence),
            )
            unres_min = min(cur_res.spirit_ledger.unreserved_spirit, cur_res.spirit_ws2.unreserved_spirit)
            if unres_min >= float(wd_sp.reservation_spirit):
                wd_eq = sim.EquippedSkill(
                    wd_sp.name,
                    (),
                    _max_attr_fitting_gem_lv(wd_sp.name, stage, avs, avd, avi, is_ascendancy_granted=False),
                    _skill_quality(wd_sp, stage),
                    frozenset({1, 2}),
                    "spirit",
                    True,
                )
                tr_wd = copy.copy(cur_st)
                tr_wd.skills = (*cur_st.skills, wd_eq)
                ev_wd = _eval_ehp_cand(tr_wd, cur_arch)
                if ev_wd is not None:
                    _accept_ehp(ev_wd[0], ev_wd[1], cur_arch)
            else:
                wd_eq = sim.EquippedSkill(
                    wd_sp.name,
                    (),
                    _max_attr_fitting_gem_lv(wd_sp.name, stage, avs, avd, avi, is_ascendancy_granted=False),
                    _skill_quality(wd_sp, stage),
                    frozenset({1, 2}),
                    "spirit",
                    True,
                )
                base_skills = tuple(cur_st.skills)
                for idx_sk in range(len(base_skills) - 1, -1, -1):
                    eq_sk = base_skills[idx_sk]
                    if (
                        not eq_sk.enabled
                        or eq_sk.role not in ("spirit", "herald")
                        or eq_sk.is_ascendancy_granted
                        or "banner" in eq_sk.name.lower()
                    ):
                        continue
                    new_skills = list(base_skills)
                    new_skills[idx_sk] = replace(eq_sk, enabled=False)
                    new_skills.append(wd_eq)
                    tr_wd = copy.copy(cur_st)
                    tr_wd.skills = tuple(new_skills)
                    ev_wd = _eval_ehp_cand(tr_wd, cur_arch)
                    if (
                        ev_wd is not None
                        and _accept_ehp(ev_wd[0], ev_wd[1], cur_arch)
                        and cur_res.pob_ehp_est >= floor - 1e-6
                    ):
                        break

    if cur_res.pob_ehp_est >= floor - 1e-6:
        return cur_st, cur_res, cur_arch

    # 2. Swap Rare armour slots to high-EHP ev_es / ev focus_mode="ehp" synthesized rares.
    gs_u = _load_gear_synth()
    min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
    if gs_u is not None:
        sw, sh = _compute_gear_stat_weights_and_shadows(
            cur_st, cur_res, stage, attr_safety_margin=config.attr_safety_margin
        )
        for slot in ("BodyArmour1", "Helm1", "Boots1", "Gloves1"):
            if cur_res.pob_ehp_est >= floor - 1e-6:
                break
            if deadline is not None and time.perf_counter() >= deadline:
                break
            cur_it = cur_st.items.get(slot)
            if cur_it is None or not (
                cur_it.rarity == "Rare"
                or (cur_it.rarity == "Unique" and cur_it.name not in _PROTECTED_FLAGSHIP_UNIQUES)
            ):
                continue
            for arch_try in ("ev_es", "ev"):
                try:
                    bases = gs_u.all_legal_bases_for_slot(
                        slot,
                        stage,
                        allowed_weapon_classes=cur_st.spec.allowed_weapon_classes,
                        archetype=arch_try,
                    )
                except (KeyError, ValueError, RuntimeError, TypeError):
                    continue
                if not bases:
                    continue
                top_bases = sorted(
                    bases,
                    key=lambda b: float(b.base_evasion) + float(b.base_es) * 2.0 + float(b.base_armour) * 0.5,
                    reverse=True,
                )[:2]
                for bdef in top_bases:
                    try:
                        augs = _carry_or_fill_rare_augments(slot, bdef, cur_it, stage)
                    except (KeyError, ValueError, RuntimeError, TypeError):
                        continue
                    sh_attempts: list[dict[str, float]] = [dict(sh)]
                    sh_keep = dict(sh)
                    for rk_s in ("fire_res", "cold_res", "light_res", "chaos_res"):
                        if float(cur_it.computed_global.get(rk_s, 0.0) or 0.0) > 0.0:
                            sh_keep[rk_s] = max(float(sh_keep.get(rk_s, 0.0)), 0.05)
                    if min_iir > 0.0 and float(cur_it.computed_global.get("item_rarity", 0.0) or 0.0) > 0.0:
                        sh_keep["item_rarity"] = max(float(sh_keep.get("item_rarity", 0.0)), 0.08)
                    if sh_keep != sh_attempts[0]:
                        sh_attempts.append(sh_keep)
                    for sh_try in sh_attempts:
                        try:
                            new_it = gs_u.synthesize_optimal_rare(
                                slot,
                                bdef,
                                stage,
                                sw,
                                constraint_shadows=sh_try,
                                augments=augs,
                                quality=int(cur_it.quality),
                                focus_mode="ehp",
                            )
                        except (KeyError, ValueError, RuntimeError, TypeError):
                            continue
                        tr = copy.copy(cur_st)
                        tr.items = {**cur_st.items, slot: new_it}
                        ev = _eval_ehp_cand(tr, arch_try)
                        if ev is None:
                            continue
                        tr_e, rc_e = ev
                        if min_iir > 0.0 and _equip_item_rarity_pct(rc_e) < min_iir - 1e-6:
                            tr_e, rc_e = _repair_item_rarity(
                                tr_e, rc_e, config, prev_travel_map=prev_tm, prev_result=prev_result
                            )
                        if (
                            _respec_ok(tr_e)
                            and _accept_ehp(tr_e, rc_e, arch_try)
                            and cur_res.pob_ehp_est >= floor - 1e-6
                        ):
                            break
                    if cur_res.pob_ehp_est >= floor - 1e-6:
                        break
                if cur_res.pob_ehp_est >= floor - 1e-6:
                    break

    if cur_res.pob_ehp_est >= floor - 1e-6:
        return cur_st, cur_res, cur_arch

    # 3. Fallback: campaign choices, alternate ascendancies (when respec permits), and best legal ev_es body base.
    try:
        cc_st, cc_res = _optimize_campaign_choices(
            cur_st,
            cur_res,
            prev_result=prev_result,
            attr_safety_margin=config.attr_safety_margin,
            min_fun=int(getattr(stage, "min_fun_criteria", 0) or 0),
        )
        _accept_ehp(cc_st, cc_res, cur_arch)
    except (KeyError, ValueError, RuntimeError, TypeError):
        pass

    if (
        cur_res.pob_ehp_est < floor - 1e-6
        and len(cur_st.spec.allowed_ascendancies) > 1
        and stage.max_respec_from_prev is None
        and (deadline is None or time.perf_counter() < deadline)
    ):
        try:
            asc_st, asc_res = _optimize_ascendancy(
                cur_st,
                replace(config, mode="fast"),
                prev_result=prev_result,
                deadline=(min(deadline, time.perf_counter() + 6.0) if deadline is not None else None),
            )
            _accept_ehp(asc_st, asc_res, cur_arch)
        except (KeyError, ValueError, RuntimeError, TypeError):
            pass

    if cur_res.pob_ehp_est < floor - 1e-6 and gs_u is not None:
        cur_body = cur_st.items.get("BodyArmour1")
        if cur_body is not None and cur_body.rarity == "Rare":
            sw, sh = _compute_gear_stat_weights_and_shadows(
                cur_st, cur_res, stage, attr_safety_margin=config.attr_safety_margin
            )
            try:
                ev_es_bodies = gs_u.all_legal_bases_for_slot(
                    "BodyArmour1",
                    stage,
                    allowed_weapon_classes=cur_st.spec.allowed_weapon_classes,
                    archetype="ev_es",
                )
            except (KeyError, ValueError, RuntimeError, TypeError):
                ev_es_bodies = []
            for bdef in sorted(
                ev_es_bodies,
                key=lambda b: float(b.base_evasion) + float(b.base_es) * 2.0,
                reverse=True,
            )[:3]:
                if bdef.base_name == cur_body.base_name:
                    continue
                try:
                    augs = _carry_or_fill_rare_augments("BodyArmour1", bdef, cur_body, stage)
                    new_body = gs_u.synthesize_optimal_rare(
                        "BodyArmour1",
                        bdef,
                        stage,
                        sw,
                        constraint_shadows=sh,
                        augments=augs,
                        quality=int(cur_body.quality),
                        focus_mode="ehp",
                    )
                except (KeyError, ValueError, RuntimeError, TypeError):
                    continue
                tr = copy.copy(cur_st)
                tr.items = {**cur_st.items, "BodyArmour1": new_body}
                ev = _eval_ehp_cand(tr, "ev_es")
                if ev is None:
                    continue
                tr_e, rc_e = ev
                if min_iir > 0.0 and _equip_item_rarity_pct(rc_e) < min_iir - 1e-6:
                    tr_e, rc_e = _repair_item_rarity(
                        tr_e, rc_e, config, prev_travel_map=prev_tm, prev_result=prev_result
                    )
                if _respec_ok(tr_e) and _accept_ehp(tr_e, rc_e, "ev_es") and cur_res.pob_ehp_est >= floor - 1e-6:
                    break

    return cur_st, cur_res, cur_arch


def _is_illegal_pair_items(items: Mapping[str, im.LiteralItem]) -> bool:
    """True if ``items`` violates unique slot restrictions, Kalandra's Touch, duplicate rings, or handedness."""
    if _violates_kalandra_ring_pair(items):
        return True
    r1, r2 = items.get("Ring1"), items.get("Ring2")
    if r1 is not None and r2 is not None and r1.rarity == "Unique" and r2.rarity == "Unique" and r1.name == r2.name:
        return True
    has_body = items.get("BodyArmour1") is not None
    has_both_rings = r1 is not None and r2 is not None
    for it in items.values():
        if not it.unique_lines:
            continue
        for ln in it.unique_lines:
            ll = str(ln).lower()
            if has_body and "can't use body armour" in ll:
                return True
            if has_both_rings and "can't use other rings" in ll:
                return True
    for ws in (1, 2, 3):
        w_it = items.get(f"Weapon{ws}")
        oh_it = items.get(f"Offhand{ws}")
        if oh_it is None:
            continue
        oh_cls = _item_weapon_class(oh_it)
        w_cls = _item_weapon_class(w_it)
        if oh_cls in _TWO_HAND_WEAPON_CLASSES:
            return True
        if oh_cls == "Quivers" and w_cls != "Bows":
            return True
        if w_cls in _TWO_HAND_WEAPON_CLASSES and not (w_cls == "Bows" and oh_cls == "Quivers"):
            return True
    return False


def _apply_pair_swap(
    base_state: sim.BuildState,
    slot_a: str,
    item_a: im.LiteralItem,
    slot_b: str,
    item_b: im.LiteralItem,
    stage_attr_bud: int | None,
) -> sim.BuildState | None:
    """Apply a coupled 2-slot swap enforcing handedness, ring legality, and attr budget."""
    ca = _item_weapon_class(item_a)
    cb = _item_weapon_class(item_b)
    if slot_a in ("Offhand1", "Offhand2") and ca in _TWO_HAND_WEAPON_CLASSES:
        return None
    if slot_b in ("Offhand1", "Offhand2") and cb in _TWO_HAND_WEAPON_CLASSES:
        return None
    new_items = dict(base_state.items)
    cand_st = copy.copy(base_state)
    it_a = _sync_amulet_anoint_for_swap(cand_st, base_state, slot_a, item_a)
    it_b = _sync_amulet_anoint_for_swap(cand_st, base_state, slot_b, item_b)
    new_items[slot_a] = it_a
    new_items[slot_b] = it_b
    for ws in (1, 2):
        w_sl, o_sl = f"Weapon{ws}", f"Offhand{ws}"
        w_it = new_items.get(w_sl)
        oh_it = new_items.get(o_sl)
        if oh_it is None:
            continue
        w_cls = _item_weapon_class(w_it)
        oh_cls = _item_weapon_class(oh_it)
        bad_2h = w_cls in _TWO_HAND_WEAPON_CLASSES and not (w_cls == "Bows" and oh_cls == "Quivers")
        bad_quiver = oh_cls == "Quivers" and w_cls != "Bows"
        if bad_2h or bad_quiver:
            if slot_a == o_sl or slot_b == o_sl:
                return None
            new_items.pop(o_sl, None)
    if _is_illegal_pair_items(new_items):
        return None
    if stage_attr_bud is not None:
        tot_attr_pts = sum(_rare_explicit_attr_pts(it) for it in new_items.values() if it.rarity == "Rare")
        if tot_attr_pts > int(stage_attr_bud):
            return None
    cand_st.items = new_items
    return cand_st


def _run_coupled_2slot_and_knapsack_sweep(
    cur_st: sim.BuildState,
    cur_res: sim.SimResult,
    pareto_pool: Mapping[str, Sequence[tuple[im.LiteralItem, float, float, float, float, float]]],
    over_budget_hi: Mapping[str, Sequence[tuple[im.LiteralItem, float, float]]],
    cheap_pool: Mapping[str, Sequence[tuple[im.LiteralItem, float]]],
    config: OptimizerConfig,
    *,
    stage_attr_bud: int | None = None,
    prev_travel_map: Mapping[str, str] | None = None,
    deadline: float | None = None,
    ehp_bonus_weight: float = 0.0,
    prev_result: UnifiedStageResult | None = None,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Phase C helper: 12-pair coupled 2-slot sweep (5x5) + knapsack budget reallocation sweep."""
    stage = cur_st.stage
    cur_sc = _free_search_score(cur_res, stage, ehp_bonus_weight=ehp_bonus_weight)
    max_flips = (
        _remaining_travel_flips(prev_result, cur_st)
        if prev_result is not None
        else (stage.max_respec_from_prev if (stage.max_respec_from_prev and stage.max_respec_from_prev > 0) else None)
    )
    cap = getattr(stage, "budget_cap_div", None)
    tier = str(getattr(stage, "tier", "mid") or "mid")
    if cap is None and tier != "chase":
        cap = rp.TIER_TOTAL_BUILD_DIV_CAP.get(tier)

    def _eval_pair_job(cand_st: sim.BuildState) -> tuple[bool, float, sim.BuildState, sim.SimResult] | None:
        ok_bud, _tot_div, _ = _whole_build_cost_within_budget(cand_st, stage)
        if not ok_bud:
            return None
        try:
            r_c = sim.evaluate_build_state(cand_st)
            if prev_travel_map is not None and any("attributes (" in v for v in r_c.violations):
                cand_st.travel_map = _plan_travel_map_for_state(
                    cand_st,
                    prev_travel_map=prev_travel_map,
                    lock_prev_travel=(stage.max_respec_from_prev == 0),
                    max_travel_flips=(
                        _remaining_travel_flips(prev_result, cand_st) if prev_result is not None else max_flips
                    ),
                    attr_safety_margin=config.attr_safety_margin,
                )
                r_c = sim.evaluate_build_state(cand_st)
            if (
                prev_result is not None
                and stage.max_respec_from_prev is not None
                and _total_stage_respec(prev_result.state, cand_st) > int(stage.max_respec_from_prev)
            ):
                return None
        except (KeyError, ValueError, RuntimeError, TypeError):
            return None
        sc_c = _free_search_score(r_c, stage, ehp_bonus_weight=ehp_bonus_weight)
        return True, sc_c, cand_st, r_c

    # 1) 12 high-synergy coupled 2-slot pairs (top 5 x 5 = 25 Pareto candidates per pair).
    with _ForkBatch(_eval_pair_job, config.max_workers, min_batch=8) as pfb:
        for slot_a, slot_b in _COUPLED_2SLOT_PAIRS:
            if deadline is not None and time.perf_counter() >= deadline:
                break
            pool_a = [e[0] for e in pareto_pool.get(slot_a, ())[:5]]
            pool_b = [e[0] for e in pareto_pool.get(slot_b, ())[:5]]
            if not pool_a or not pool_b:
                continue
            jobs: list[tuple[sim.BuildState]] = []
            seen_p: set[tuple[Any, ...]] = set()
            for it_a in pool_a:
                fp_a = _literal_item_fingerprint(it_a)
                for it_b in pool_b:
                    fp_b = _literal_item_fingerprint(it_b)
                    pk = (fp_a, fp_b)
                    if pk in seen_p:
                        continue
                    seen_p.add(pk)
                    cand_st = _apply_pair_swap(cur_st, slot_a, it_a, slot_b, it_b, stage_attr_bud)
                    if cand_st is not None:
                        jobs.append((cand_st,))
            if not jobs:
                continue
            outs = pfb.map(jobs, deadline=deadline)
            best_pair: tuple[float, sim.BuildState, sim.SimResult] | None = None
            for out in outs:
                if out is None:
                    continue
                _ok, sc_c, st_c, r_c = out
                if cur_res.legal and not r_c.legal:
                    continue
                if sc_c > cur_sc + 1e-7 and (best_pair is None or sc_c > best_pair[0] + 1e-7):
                    best_pair = (sc_c, st_c, r_c)
            if best_pair is not None:
                cur_sc, cur_st, cur_res = best_pair

        # 2) Knapsack budget reallocation: pair over-budget high-scoring slotA with cheap budget-tier slotB.
        if cap is not None and over_budget_hi and cheap_pool:
            _, cur_total, _ = _whole_build_cost_within_budget(cur_st, stage)
            knap_jobs: list[tuple[sim.BuildState]] = []
            for slot_a, hi_list in over_budget_hi.items():
                if deadline is not None and time.perf_counter() >= deadline:
                    break
                cur_a = cur_st.items.get(slot_a)
                cur_a_cost = _single_item_cost_div(cur_a, tier) if cur_a is not None else 0.0
                for it_hi, hi_sc, _stale_new_total in hi_list:
                    if hi_sc <= cur_sc + 1e-7:
                        continue
                    hi_cost = _single_item_cost_div(it_hi, tier)
                    excess = float(cur_total) - float(cur_a_cost) + float(hi_cost) - float(cap)
                    for slot_b, lo_list in cheap_pool.items():
                        if slot_b == slot_a:
                            continue
                        cur_b = cur_st.items.get(slot_b)
                        cur_b_cost = _single_item_cost_div(cur_b, tier) if cur_b is not None else 0.0
                        for it_lo, lo_cost in lo_list:
                            freed = cur_b_cost - float(lo_cost)
                            if freed + 1e-6 < excess:
                                continue
                            cand_st = _apply_pair_swap(cur_st, slot_a, it_hi, slot_b, it_lo, stage_attr_bud)
                            if cand_st is not None:
                                knap_jobs.append((cand_st,))
            if knap_jobs:
                k_outs = pfb.map(knap_jobs, deadline=deadline)
                best_k: tuple[float, sim.BuildState, sim.SimResult] | None = None
                for out in k_outs:
                    if out is None:
                        continue
                    _ok, sc_c, st_c, r_c = out
                    if cur_res.legal and not r_c.legal:
                        continue
                    if sc_c > cur_sc + 1e-7 and (best_k is None or sc_c > best_k[0] + 1e-7):
                        best_k = (sc_c, st_c, r_c)
                if best_k is not None:
                    cur_sc, cur_st, cur_res = best_k

        # 3) Phase C3: Multi-slot MMKP coupled reallocation (supports 1-up-N-down + Kalandra's Touch RingPair).
        if deadline is None or time.perf_counter() < deadline:
            _, cur_total_m, _ = _whole_build_cost_within_budget(cur_st, stage)
            slot_cands_map: dict[str, list[tuple[im.LiteralItem, float, float]]] = {}
            all_pool_slots = list(dict.fromkeys([*pareto_pool.keys(), *over_budget_hi.keys(), *cheap_pool.keys()]))
            for sl in all_pool_slots:
                if sl in _FLASK_CHARM_SLOT_SET:
                    continue
                inc_it = cur_st.items.get(sl)
                if inc_it is None:
                    continue
                inc_cost = _single_item_cost_div(inc_it, tier)
                entries_sl: list[tuple[im.LiteralItem, float, float]] = [(inc_it, 0.0, inc_cost)]
                seen_sl = {_literal_item_fingerprint(inc_it)}

                def _add_mmkp_slot_entry(
                    it_e: im.LiteralItem,
                    sc_e: float,
                    cost_e: float,
                    _seen: set[tuple[Any, ...]] = seen_sl,
                    _out: list[tuple[im.LiteralItem, float, float]] = entries_sl,
                ) -> None:
                    fp = _literal_item_fingerprint(it_e)
                    if fp not in _seen:
                        _seen.add(fp)
                        _out.append((it_e, float(sc_e) - float(cur_sc), float(cost_e)))

                for it_e, sc_e, _dps, _ehp, _iir, cost_e in pareto_pool.get(sl, ()):
                    _add_mmkp_slot_entry(it_e, sc_e, cost_e)
                for it_e, sc_e, _tot in over_budget_hi.get(sl, ()):
                    _add_mmkp_slot_entry(it_e, sc_e, _single_item_cost_div(it_e, tier))
                for it_e, cost_e in cheap_pool.get(sl, ()):
                    # Estimate cheap candidate's relative value if not already in pareto_pool.
                    _add_mmkp_slot_entry(it_e, cur_sc - 0.15, cost_e)
                slot_cands_map[sl] = entries_sl

            # Detect Kalandra's Touch in either ring candidate pool.
            r1_has_kt = any(it.name == "Kalandra's Touch" for it, _, _ in slot_cands_map.get("Ring1", ()))
            r2_has_kt = any(it.name == "Kalandra's Touch" for it, _, _ in slot_cands_map.get("Ring2", ()))
            pair_rings_c3 = (r1_has_kt or r2_has_kt) and ("Ring1" in cur_st.items) and ("Ring2" in cur_st.items)
            if pair_rings_c3:
                for r_sl in ("Ring1", "Ring2"):
                    if r_sl not in slot_cands_map and r_sl in cur_st.items:
                        r_inc = cur_st.items[r_sl]
                        slot_cands_map[r_sl] = [(r_inc, 0.0, _single_item_cost_div(r_inc, tier))]

            active_slots_c3 = [
                sl
                for sl, lst in slot_cands_map.items()
                if len(lst) >= 2 or (pair_rings_c3 and sl in ("Ring1", "Ring2"))
            ]
            if len(active_slots_c3) >= 2:
                tag_bits_c3: dict[str, int] = {}

                def _mask_c3(it: im.LiteralItem, *, inc_uniq: bool) -> int:
                    m = 0
                    for tag in _item_mmkp_limit_tags(it, include_unique_name=inc_uniq):
                        bit = tag_bits_c3.get(tag)
                        if bit is None:
                            bit = 1 << len(tag_bits_c3)
                            tag_bits_c3[tag] = bit
                        m |= bit
                    return m

                res_caps_c3, has_attr_bud_c3 = _build_mmkp_resource_caps(
                    cur_st,
                    cur_res,
                    active_slots_c3,
                    stage,
                    stage_attr_bud=stage_attr_bud,
                    slack_margin=8.0,
                )
                other_cost_c3 = max(
                    0.0,
                    float(cur_total_m) - sum(_single_item_cost_div(cur_st.items[sl], tier) for sl in active_slots_c3),
                )
                eff_cost_cap_c3 = (float(cap) - other_cost_c3) if cap is not None else None

                def _mk_cand_c3(
                    sl: str, g_idx: int, j_idx: int, it: im.LiteralItem, val: float, cost: float
                ) -> mmkp.MMKPCandidate:
                    sv = _item_mmkp_stat_vec(it)
                    res_t: tuple[float, ...] = tuple(-x for x in sv)
                    if has_attr_bud_c3:
                        ap = float(_rare_explicit_attr_pts(it)) if it.rarity == "Rare" else 0.0
                        res_t = (*res_t, ap)
                    return mmkp.MMKPCandidate(
                        cand_id=f"{sl}:{j_idx}",
                        group_idx=g_idx,
                        value=float(val),
                        cost=float(cost),
                        resources=res_t,
                        limit_mask=_mask_c3(it, inc_uniq=(sl in ("Ring1", "Ring2"))),
                        payload=(sl, it),
                    )

                groups_c3: list[list[mmkp.MMKPCandidate]] = []
                group_slots_c3: list[tuple[str, ...]] = []
                for sl in active_slots_c3:
                    if pair_rings_c3 and sl in ("Ring1", "Ring2"):
                        continue
                    g_idx = len(groups_c3)
                    groups_c3.append(
                        [
                            _mk_cand_c3(sl, g_idx, j, it, val, cost)
                            for j, (it, val, cost) in enumerate(slot_cands_map[sl])
                        ]
                    )
                    group_slots_c3.append((sl,))

                if pair_rings_c3:
                    g_idx = len(groups_c3)
                    r1_cands = [
                        _mk_cand_c3("Ring1", g_idx, j, it, val, cost)
                        for j, (it, val, cost) in enumerate(slot_cands_map["Ring1"])
                    ]
                    r2_cands = [
                        _mk_cand_c3("Ring2", g_idx, j, it, val, cost)
                        for j, (it, val, cost) in enumerate(slot_cands_map["Ring2"])
                    ]

                    def _is_kt_c3(c: mmkp.MMKPCandidate) -> bool:
                        return isinstance(c.payload, tuple) and c.payload[1].name == "Kalandra's Touch"

                    def _make_ring_pair_c3(r1: mmkp.MMKPCandidate, r2: mmkp.MMKPCandidate) -> mmkp.MMKPCandidate | None:
                        k1, k2 = _is_kt_c3(r1), _is_kt_c3(r2)
                        if k1:
                            val_p = float(r1.value) + 2.0 * float(r2.value)
                            res_p = tuple(2.0 * float(x) for x in r2.resources)
                        elif k2:
                            val_p = float(r2.value) + 2.0 * float(r1.value)
                            res_p = tuple(2.0 * float(x) for x in r1.resources)
                        else:
                            val_p = float(r1.value) + float(r2.value)
                            res_p = tuple(float(a) + float(b) for a, b in zip(r1.resources, r2.resources, strict=True))
                        return mmkp.MMKPCandidate(
                            cand_id=f"{r1.cand_id}+{r2.cand_id}",
                            group_idx=g_idx,
                            value=val_p,
                            cost=float(r1.cost) + float(r2.cost),
                            resources=res_p,
                            limit_mask=r1.limit_mask | r2.limit_mask,
                            payload=(r1.payload, r2.payload),
                        )

                    paired_rings = mmkp.build_ring_pair_group(
                        r1_cands,
                        r2_cands,
                        is_kalandra_fn=_is_kt_c3,
                        make_pair_fn=_make_ring_pair_c3,
                    )
                    if paired_rings:
                        groups_c3.append(paired_rings)
                        group_slots_c3.append(("Ring1", "Ring2"))

                if groups_c3 and (eff_cost_cap_c3 is None or eff_cost_cap_c3 >= -1e-6):
                    t_lim_c3 = min(0.15, max(0.02, deadline - time.perf_counter())) if deadline is not None else 0.15
                    mmkp_sols = mmkp.solve_mmkp_topk(
                        groups_c3,
                        resource_caps=res_caps_c3,
                        cost_cap=eff_cost_cap_c3,
                        top_k=16 if config.mode == "full" else 6,
                        min_hamming=2 if len(groups_c3) >= 2 else 1,
                        node_limit=40000,
                        time_limit_s=t_lim_c3,
                    )
                    if not mmkp_sols:
                        # Retry with min_hamming=1 so single-group improvements are not missed.
                        mmkp_sols = mmkp.solve_mmkp_topk(
                            groups_c3,
                            resource_caps=res_caps_c3,
                            cost_cap=eff_cost_cap_c3,
                            top_k=8,
                            min_hamming=1,
                            node_limit=25000,
                            time_limit_s=t_lim_c3,
                        )
                    c3_jobs: list[tuple[sim.BuildState]] = []
                    seen_c3: set[tuple[tuple[str, tuple[Any, ...]], ...]] = set()
                    for sol in mmkp_sols:
                        if sol.value <= 1e-7:
                            continue
                        updates: dict[str, im.LiteralItem] = {}
                        for g_idx, j_idx in enumerate(sol.indices):
                            payload = groups_c3[g_idx][j_idx].payload
                            if len(group_slots_c3[g_idx]) == 2 and isinstance(payload, tuple) and len(payload) == 2:
                                (sl1, it1), (sl2, it2) = payload
                                updates[sl1] = it1
                                updates[sl2] = it2
                            elif isinstance(payload, tuple) and len(payload) == 2:
                                sl_u, it_u = payload
                                updates[sl_u] = it_u
                        cand_c3 = _apply_multi_slot_swap(cur_st, updates, stage_attr_bud)
                        if cand_c3 is None:
                            continue
                        fp_c3 = tuple(sorted((sl_k, _literal_item_fingerprint(it_v)) for sl_k, it_v in updates.items()))
                        if fp_c3 in seen_c3:
                            continue
                        seen_c3.add(fp_c3)
                        c3_jobs.append((cand_c3,))
                    if c3_jobs:
                        c3_outs = pfb.map(c3_jobs, deadline=deadline)
                        best_c3: tuple[float, sim.BuildState, sim.SimResult] | None = None
                        for out in c3_outs:
                            if out is None:
                                continue
                            _ok, sc_c, st_c, r_c = out
                            if cur_res.legal and not r_c.legal:
                                continue
                            if sc_c > cur_sc + 1e-7 and (best_c3 is None or sc_c > best_c3[0] + 1e-7):
                                best_c3 = (sc_c, st_c, r_c)
                        if best_c3 is not None:
                            cur_sc, cur_st, cur_res = best_c3

    return cur_st, cur_res


def _build_slot_pareto_shortlist(
    entries: Sequence[tuple[im.LiteralItem, float, float, float, float, float]],
    *,
    limit: int = 8,
) -> list[tuple[im.LiteralItem, float, float, float, float, float]]:
    """Keep top Pareto representatives: obj, DPS, EHP, Rarity, obj/Div, and primitive unique."""
    if not entries:
        return []
    # entry tuple: (item, sc, dps, ehp, rarity, cost_div)
    picks: list[tuple[im.LiteralItem, float, float, float, float, float]] = []
    seen_fp: set[tuple[Any, ...]] = set()

    def _add(e: tuple[im.LiteralItem, float, float, float, float, float]) -> None:
        fp = _literal_item_fingerprint(e[0])
        if fp not in seen_fp and len(picks) < limit:
            seen_fp.add(fp)
            picks.append(e)

    # 1) Best objective
    for e in sorted(entries, key=lambda x: -x[1])[:2]:
        _add(e)
    # 2) Best DPS
    _add(max(entries, key=lambda x: (x[2], x[1])))
    # 3) Best EHP
    _add(max(entries, key=lambda x: (x[3], x[1])))
    # 4) Best Rarity
    _add(max(entries, key=lambda x: (x[4], x[1])))
    # 5) Best objective-per-Div
    _add(max(entries, key=lambda x: (x[1] / max(0.25, x[5]), x[1])))
    # 6) Best primitive unique (unique item with unique_lines)
    prims = [e for e in entries if e[0].rarity == "Unique" and bool(e[0].unique_lines)]
    if prims:
        _add(max(prims, key=lambda x: x[1]))
    # Fill remaining slots by objective
    for e in sorted(entries, key=lambda x: -x[1]):
        if len(picks) >= limit:
            break
        _add(e)
    return picks


def _run_universal_free_gear_search(
    state: sim.BuildState,
    res: sim.SimResult,
    config: OptimizerConfig,
    *,
    prev_travel_map: Mapping[str, str] | None = None,
    deadline: float | None = None,
    ehp_bonus_weight: float = 0.0,
    prev_result: UnifiedStageResult | None = None,
    pinned_slots: frozenset[str] = frozenset(),
    exclude_weapon1_uniques: frozenset[str] = frozenset(),
) -> tuple[sim.BuildState, sim.SimResult]:
    """Free universal search over ALL legal rare bases, affixes, budget-legal uniques, and socketables."""
    gs_u = _load_gear_synth()
    ue_u = _load_uniques_engine()
    if gs_u is None and ue_u is None:
        return state, res

    stage, spec = state.stage, state.spec
    is_full = config.mode == "full"
    tier = str(getattr(stage, "tier", "mid") or "mid")
    min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
    focus_modes = ("balanced", "dps", "ehp", "rarity") if min_iir > 0.0 else ("balanced", "dps", "ehp")
    if not is_full:
        focus_modes = ("balanced", "rarity") if min_iir > 0.0 else ("balanced",)
    max_flips = (
        _remaining_travel_flips(prev_result, state)
        if prev_result is not None
        else (stage.max_respec_from_prev if (stage.max_respec_from_prev and stage.max_respec_from_prev > 0) else None)
    )

    cur_st, cur_res = state, res
    sw, sh = _compute_gear_stat_weights_and_shadows(
        cur_st, cur_res, stage, attr_safety_margin=config.attr_safety_margin
    )
    last_sw_state: sim.BuildState = cur_st
    cur_sc = _free_search_score(cur_res, stage, ehp_bonus_weight=ehp_bonus_weight)

    slots = list(_FREE_SEARCH_SLOTS)
    _clr_req_fs, _boss_req_fs = _required_stage_weapon_classes(stage)
    _w1_fs = cur_st.items.get("Weapon1")
    _w1_is_oro_fs = _w1_fs is not None and _w1_fs.name == "Oro's Sacrifice"
    _has_distinct_ws_skills = any(
        eq.enabled and eq.role == "clear" and 1 in eq.weapon_sets for eq in cur_st.skills
    ) and any(
        eq.enabled and eq.role == "boss" and 2 in eq.weapon_sets and 1 not in eq.weapon_sets for eq in cur_st.skills
    )
    _need_ws2_weap_fs = "Weapon2" in cur_st.items or (
        _has_distinct_ws_skills
        and (_w1_is_oro_fs or (bool(_boss_req_fs) and _item_weapon_class(_w1_fs) not in _boss_req_fs))
    )
    if _need_ws2_weap_fs:
        slots.append("Weapon2")
    if "Offhand2" in cur_st.items:
        slots.append("Offhand2")
    if "Offhand3" in cur_st.items or sim.NODE_MANIFOLD_MASTER in {str(n) for n in cur_st.asc_nodes}:
        slots.append("Offhand3")
    if gs_u is not None and hasattr(gs_u, "synthesize_optimal_flask_or_charm"):
        belt_cslots_fs = cat.belt_charm_slots(cur_st.items.get("Belt1"))
        slots.extend(("LifeFlask1", "ManaFlask1", "Charm1"))
        if belt_cslots_fs >= 2 or "Charm2" in cur_st.items:
            slots.append("Charm2")
        if belt_cslots_fs >= 3 or "Charm3" in cur_st.items:
            slots.append("Charm3")
    if pinned_slots:
        slots = [sl for sl in slots if sl not in pinned_slots]
    stage_attr_bud = rp.stage_generic_rare_attr_budget(stage.stage_num, stage.tier)

    def _unpack_synth_items(raw_res: Any) -> list[im.LiteralItem]:
        if isinstance(raw_res, im.LiteralItem):
            return [raw_res]
        if isinstance(raw_res, Iterable) and not isinstance(raw_res, (str, bytes, Mapping)):
            out: list[im.LiteralItem] = []
            for entry in raw_res:
                if isinstance(entry, im.LiteralItem):
                    out.append(entry)
                elif isinstance(entry, tuple) and entry and isinstance(entry[0], im.LiteralItem):
                    out.append(entry[0])
            return out
        return []

    def _make_slot_candidate_state(
        base_st: sim.BuildState, slot_name: str, cand_it: im.LiteralItem, w1_class: str, other_attr_pts_val: int
    ) -> sim.BuildState | None:
        if slot_name in pinned_slots:
            return None
        if slot_name == "Weapon1" and cand_it.rarity == "Unique" and cand_it.name in exclude_weapon1_uniques:
            return None
        cand_cls = _item_weapon_class(cand_it)
        if slot_name in ("Offhand1", "Offhand2", "Offhand3") and cand_cls in _TWO_HAND_WEAPON_CLASSES:
            return None
        w2_class = _item_weapon_class(base_st.items.get("Weapon2"))
        w3_class = _item_weapon_class(base_st.items.get("Weapon3"))
        if slot_name == "Offhand1":
            if w1_class == "Bows" and cand_cls != "Quivers":
                return None
            if cand_cls == "Quivers" and w1_class != "Bows":
                return None
        elif slot_name == "Offhand2":
            if w2_class == "Bows" and cand_cls != "Quivers":
                return None
            if cand_cls == "Quivers" and w2_class != "Bows":
                return None
        elif slot_name == "Offhand3":
            if w3_class == "Bows" and cand_cls != "Quivers":
                return None
            if cand_cls == "Quivers" and w3_class != "Bows":
                return None
        cand_st = copy.copy(base_st)
        cand_it = _sync_amulet_anoint_for_swap(cand_st, base_st, slot_name, cand_it)
        live_cur_it = base_st.items.get(slot_name)
        ws_num = 1 if slot_name == "Weapon1" else (2 if slot_name == "Weapon2" else 0)
        oh_slot = f"Offhand{ws_num}" if ws_num else ""
        oh_cur = base_st.items.get(oh_slot) if oh_slot else None
        oh_cur_cls = _item_weapon_class(oh_cur)
        need_pop_oh = bool(
            oh_cur is not None
            and (
                (cand_cls in _TWO_HAND_WEAPON_CLASSES and not (cand_cls == "Bows" and oh_cur_cls == "Quivers"))
                or (oh_cur_cls == "Quivers" and cand_cls != "Bows")
            )
        )
        if live_cur_it == cand_it and not need_pop_oh:
            return None
        new_items = {**base_st.items, slot_name: cand_it}
        popped_oh_pts = 0
        if need_pop_oh and oh_cur is not None:
            popped_oh_pts = _rare_explicit_attr_pts(oh_cur) if oh_cur.rarity == "Rare" else 0
            new_items.pop(oh_slot, None)
        cand_st.items = new_items
        if _is_illegal_pair_items(cand_st.items):
            return None
        cand_attr_pts = (
            other_attr_pts_val - popped_oh_pts + (_rare_explicit_attr_pts(cand_it) if cand_it.rarity == "Rare" else 0)
        )
        if stage_attr_bud is not None and cand_attr_pts > int(stage_attr_bud):
            return None
        return cand_st

    if not is_full:
        # Lightweight sequential fast path (no exhaustive unique sweep, no 2-slot pair sweep).
        def _eval_and_accept_fast(
            slot_name: str,
            cand_list: Sequence[im.LiteralItem],
            seen_fp: set[tuple[Any, ...]],
            w1_class: str,
            other_attr_pts_val: int,
        ) -> None:
            nonlocal cur_st, cur_res, cur_sc
            for cand_it in cand_list:
                fp = _literal_item_fingerprint(cand_it)
                if fp in seen_fp:
                    continue
                seen_fp.add(fp)
                cand_st = _make_slot_candidate_state(cur_st, slot_name, cand_it, w1_class, other_attr_pts_val)
                if cand_st is None:
                    continue
                ok_bud, _, _ = _whole_build_cost_within_budget(cand_st, stage)
                if not ok_bud:
                    continue
                try:
                    r_c = sim.evaluate_build_state(cand_st)
                    if prev_travel_map is not None and any("attributes (" in v for v in r_c.violations):
                        cand_st.travel_map = _plan_travel_map_for_state(
                            cand_st,
                            prev_travel_map=prev_travel_map,
                            lock_prev_travel=(stage.max_respec_from_prev == 0),
                            max_travel_flips=max_flips,
                            attr_safety_margin=config.attr_safety_margin,
                        )
                        r_c = sim.evaluate_build_state(cand_st)
                except (KeyError, ValueError, RuntimeError, TypeError):
                    continue
                if cur_res.legal and not r_c.legal:
                    continue
                sc_c = _free_search_score(r_c, stage, ehp_bonus_weight=ehp_bonus_weight)
                if sc_c > cur_sc + 1e-7:
                    cur_st, cur_res, cur_sc = cand_st, r_c, sc_c

        for slot in slots:
            if deadline is not None and time.perf_counter() >= deadline:
                break
            if cur_st is not last_sw_state:
                sw, sh = _compute_gear_stat_weights_and_shadows(
                    cur_st, cur_res, stage, attr_safety_margin=config.attr_safety_margin
                )
                last_sw_state = cur_st
            w1_cls = _item_weapon_class(cur_st.items.get("Weapon1"))
            if slot == "Offhand1" and w1_cls in _TWO_HAND_WEAPON_CLASSES and w1_cls != "Bows":
                continue
            is_flask_or_charm = slot in _FLASK_CHARM_SLOT_SET
            cur_it = cur_st.items.get(slot)
            cands: list[im.LiteralItem] = []
            other_attr_pts = sum(
                _rare_explicit_attr_pts(it) for s_k, it in cur_st.items.items() if s_k != slot and it.rarity == "Rare"
            )
            if gs_u is not None:
                if is_flask_or_charm:
                    synth_fc = getattr(gs_u, "synthesize_optimal_flask_or_charm", None)
                    if callable(synth_fc):
                        try:
                            cands.extend(_unpack_synth_items(synth_fc(slot, stage, sw, constraint_shadows=sh, top_k=4)))
                        except (KeyError, ValueError, RuntimeError, TypeError):
                            pass
                else:
                    try:
                        rem_attr_pts = None if stage_attr_bud is None else max(0, int(stage_attr_bud) - other_attr_pts)
                        bases = gs_u.all_legal_bases_for_slot(
                            slot, stage, allowed_weapon_classes=spec.allowed_weapon_classes, archetype=None
                        )
                        if slot == "Offhand1" and w1_cls == "Bows":
                            bases = [b for b in bases if b.item_class == "Quivers"]
                        elif slot in ("Offhand1", "Offhand2", "Offhand3"):
                            bases = [b for b in bases if b.item_class not in _TWO_HAND_WEAPON_CLASSES]
                        pick_bases = _select_diverse_rare_bases(bases, slot, 3, include_rarity_bases=(min_iir > 0.0))
                        qual = int(cur_it.quality) if cur_it is not None else (0 if stage.is_campaign else 20)
                        an_n = cur_it.anoint_node if (cur_it is not None and slot == "Amulet1") else cur_st.anoint_node
                        an_nm = cur_it.anoint_name if (cur_it is not None and slot == "Amulet1") else None
                        for bdef in pick_bases:
                            augs = _carry_or_fill_rare_augments(slot, bdef, cur_it, stage)
                            for fm in focus_modes:
                                cands.append(
                                    gs_u.synthesize_optimal_rare(
                                        slot,
                                        bdef,
                                        stage,
                                        sw,
                                        constraint_shadows=sh,
                                        augments=augs,
                                        quality=qual,
                                        anoint_node=an_n,
                                        anoint_name=an_nm,
                                        max_attr_suffix_points=rem_attr_pts,
                                        focus_mode=fm,
                                    )
                                )
                    except (KeyError, ValueError, RuntimeError, TypeError):
                        pass
            if ue_u is not None and not stage.is_campaign:
                rem_bud = _remaining_slot_budget_div(cur_st, slot, stage)
                mh_cls = (
                    _item_weapon_class(cur_st.items.get("Weapon2"))
                    if slot == "Offhand2"
                    else (_item_weapon_class(cur_st.items.get("Weapon3")) if slot == "Offhand3" else w1_cls)
                )
                try:
                    _u_kw_f = _supported_kwargs(
                        ue_u.prescreen_uniques_for_slot,
                        {"mainhand_class": mh_cls},
                    )
                    u_cands = ue_u.prescreen_uniques_for_slot(
                        slot,
                        stage,
                        cur_st,
                        sw,
                        constraint_shadows=sh,
                        allowed_weapon_classes=spec.allowed_weapon_classes,
                        top_k=5,
                        remaining_budget_div=rem_bud,
                        **_u_kw_f,
                    )
                    for u_item, _u_score, _u_meta in u_cands:
                        if slot == "Weapon1" and u_item.name in exclude_weapon1_uniques:
                            continue
                        cands.append(u_item)
                except (KeyError, ValueError, RuntimeError, TypeError):
                    pass
            seen_fp: set[tuple[Any, ...]] = set()
            _eval_and_accept_fast(slot, cands, seen_fp, w1_cls, other_attr_pts)
            # Special-mod upgrades (Desecrated, Essence, Corrupted implicits, Combined) on standard Rare slots only.
            if gs_u is not None and not is_flask_or_charm:
                best_slot_it = cur_st.items.get(slot)
                if best_slot_it is not None and best_slot_it.rarity == "Rare":
                    w1_cls_up = _item_weapon_class(cur_st.items.get("Weapon1"))
                    other_attr_pts_up = sum(
                        _rare_explicit_attr_pts(it)
                        for s_k, it in cur_st.items.items()
                        if s_k != slot and it.rarity == "Rare"
                    )
                    upgrade_hooks: list[str] = []
                    if stage.tier in ("mid", "late", "chase"):
                        upgrade_hooks.extend(("synthesize_desecrated_upgrade", "synthesize_essence_upgrade"))
                    if stage.tier in ("late", "chase"):
                        upgrade_hooks.append("synthesize_corrupted_implicit_upgrade")
                    up_cands: list[im.LiteralItem] = []
                    for hook_name in upgrade_hooks:
                        hook_fn = getattr(gs_u, hook_name, None)
                        if callable(hook_fn):
                            try:
                                up_cands.extend(
                                    _unpack_synth_items(
                                        hook_fn(slot, best_slot_it, stage, sw, constraint_shadows=sh, top_k=3)
                                    )
                                )
                            except (KeyError, ValueError, RuntimeError, TypeError):
                                pass
                    if stage.tier in ("late", "chase"):
                        comb_fn = getattr(gs_u, "synthesize_combined_special_upgrades", None)
                        if callable(comb_fn):
                            try:
                                rem_b_up = _remaining_slot_budget_div(cur_st, slot, stage)
                                up_cands.extend(
                                    _unpack_synth_items(
                                        comb_fn(
                                            slot,
                                            best_slot_it,
                                            stage,
                                            sw,
                                            constraint_shadows=sh,
                                            remaining_budget_div=rem_b_up,
                                            top_k=3,
                                        )
                                    )
                                )
                            except (KeyError, ValueError, RuntimeError, TypeError):
                                pass
                    if up_cands:
                        _eval_and_accept_fast(slot, up_cands, seen_fp, w1_cls_up, other_attr_pts_up)
    else:
        # ------------------------------------------------------------------
        # FULL MODE: Deep Joint Search (Phases A, B, C, D)
        # ------------------------------------------------------------------
        slot_cap = None if tier == "chase" else rp.TIER_PER_SLOT_DIV_CAP.get(tier)
        stage_cap = getattr(stage, "budget_cap_div", None)
        if stage_cap is None and tier != "chase":
            stage_cap = rp.TIER_TOTAL_BUILD_DIV_CAP.get(tier)
        slot_or_stage_cap = slot_cap if slot_cap is not None else stage_cap

        pareto_pool: dict[str, list[tuple[im.LiteralItem, float, float, float, float, float]]] = {}
        over_budget_hi: dict[str, list[tuple[im.LiteralItem, float, float]]] = {}
        cheap_pool: dict[str, list[tuple[im.LiteralItem, float]]] = {}

        _mana_flask_rescue_cands: list[im.LiteralItem] = []
        if gs_u is not None and hasattr(gs_u, "synthesize_optimal_flask_or_charm") and not stage.is_campaign:
            try:
                _mana_flask_rescue_cands = _unpack_synth_items(
                    gs_u.synthesize_optimal_flask_or_charm(
                        "ManaFlask1",
                        stage,
                        sw,
                        constraint_shadows={**sh, "mana_sustain": 0.5},
                        top_k=4,
                    )
                )[:3]
            except (KeyError, ValueError, RuntimeError, TypeError):
                _mana_flask_rescue_cands = []

        def _eval_slot_item_parallel(
            slot_name: str,
            cand_it: im.LiteralItem,
            base_st: sim.BuildState,
            w1_class: str,
            other_attr_pts_val: int,
        ) -> (
            tuple[bool, float, float, float, float, float, float, im.LiteralItem, sim.BuildState, sim.SimResult] | None
        ):
            cand_st = _make_slot_candidate_state(base_st, slot_name, cand_it, w1_class, other_attr_pts_val)
            if cand_st is None:
                return None
            ok_bud, tot_div, _ = _whole_build_cost_within_budget(cand_st, stage)
            try:
                r_c = sim.evaluate_build_state(cand_st)
                if prev_travel_map is not None and any("attributes (" in v for v in r_c.violations):
                    cand_st.travel_map = _plan_travel_map_for_state(
                        cand_st,
                        prev_travel_map=prev_travel_map,
                        lock_prev_travel=(stage.max_respec_from_prev == 0),
                        max_travel_flips=max_flips,
                        attr_safety_margin=config.attr_safety_margin,
                    )
                    r_c = sim.evaluate_build_state(cand_st)
                if (
                    slot_name != "ManaFlask1"
                    and _mana_flask_rescue_cands
                    and not r_c.legal
                    and r_c.violations
                    and all("mana unsustainable" in v for v in r_c.violations)
                ):
                    best_mf_pair: tuple[float, bool, float, sim.BuildState, sim.SimResult] | None = None
                    for mf_it in _mana_flask_rescue_cands:
                        if cand_st.items.get("ManaFlask1") == mf_it:
                            continue
                        mf_st = copy.copy(cand_st)
                        mf_st.items = {**cand_st.items, "ManaFlask1": mf_it}
                        mf_ok_bud, mf_tot_div, _ = _whole_build_cost_within_budget(mf_st, stage)
                        if not mf_ok_bud:
                            continue
                        mf_r = sim.evaluate_build_state(mf_st)
                        if mf_r.legal:
                            mf_sc = _free_search_score(mf_r, stage, ehp_bonus_weight=ehp_bonus_weight)
                            if best_mf_pair is None or mf_sc > best_mf_pair[0] + 1e-7:
                                best_mf_pair = (mf_sc, mf_ok_bud, mf_tot_div, mf_st, mf_r)
                    if best_mf_pair is not None:
                        _, ok_bud, tot_div, cand_st, r_c = best_mf_pair
            except (KeyError, ValueError, RuntimeError, TypeError):
                return None
            sc_c = _free_search_score(r_c, stage, ehp_bonus_weight=ehp_bonus_weight)
            item_cost = _single_item_cost_div(cand_st.items.get(slot_name, cand_it), tier)
            return (
                ok_bud,
                tot_div,
                sc_c,
                float(getattr(r_c.boss, "dps", 0.0)),
                float(getattr(r_c, "pob_ehp_est", 0.0)),
                _equip_item_rarity_pct(r_c),
                item_cost,
                cand_st.items.get(slot_name, cand_it),
                cand_st,
                r_c,
            )

        # Reserve the last fraction of deadline for Phase C2 (coupled 2-slot + knapsack) and Phase D1/D2.
        _rem_full = (deadline - time.perf_counter()) if deadline is not None else None
        ab_dl = (
            (deadline - max(4.0, min(8.0, _rem_full * 0.30)))
            if (deadline is not None and _rem_full is not None and _rem_full > 6.0)
            else deadline
        )
        c2_dl = (
            (deadline - max(2.0, min(4.0, _rem_full * 0.15)))
            if (deadline is not None and _rem_full is not None and _rem_full > 6.0)
            else deadline
        )
        # Phase A & B: Exhaustive parallel unique screening + wide budget-stratified Pareto rare pool.
        all_uniques_fn = getattr(ue_u, "all_legal_uniques_for_slot", None) if ue_u is not None else None
        pareto_rares_fn = getattr(gs_u, "synthesize_pareto_rares_for_slot", None) if gs_u is not None else None
        comb_special_fn = getattr(gs_u, "synthesize_combined_special_upgrades", None) if gs_u is not None else None

        with _ForkBatch(
            _eval_slot_item_parallel,
            config.max_workers,
            min_batch=max(12, min(24, config.max_workers)),
        ) as sfb:
            for idx_sl, slot in enumerate(slots):
                if ab_dl is not None and time.perf_counter() >= ab_dl:
                    # Preserve incumbent item in pareto_pool/cheap_pool so Phase C2 can still pair this slot.
                    inc_it = cur_st.items.get(slot)
                    if inc_it is not None:
                        inc_cost = _single_item_cost_div(inc_it, tier)
                        pareto_pool.setdefault(
                            slot,
                            [
                                (
                                    inc_it,
                                    cur_sc,
                                    float(getattr(cur_res.boss, "dps", 0.0)),
                                    float(getattr(cur_res, "pob_ehp_est", 0.0)),
                                    _equip_item_rarity_pct(cur_res),
                                    inc_cost,
                                )
                            ],
                        )
                        cheap_pool.setdefault(slot, [(inc_it, inc_cost)])
                    continue
                if cur_st is not last_sw_state:
                    sw, sh = _compute_gear_stat_weights_and_shadows(
                        cur_st, cur_res, stage, attr_safety_margin=config.attr_safety_margin
                    )
                    last_sw_state = cur_st
                w1_cls = _item_weapon_class(cur_st.items.get("Weapon1"))
                if slot == "Offhand1" and w1_cls in _TWO_HAND_WEAPON_CLASSES and w1_cls != "Bows":
                    continue
                is_flask_or_charm = slot in _FLASK_CHARM_SLOT_SET
                cur_it = cur_st.items.get(slot)
                other_attr_pts = sum(
                    _rare_explicit_attr_pts(it)
                    for s_k, it in cur_st.items.items()
                    if s_k != slot and it.rarity == "Rare"
                )
                rem_slot_bud = _remaining_slot_budget_div(cur_st, slot, stage)
                eff_slot_cap = (
                    min(float(slot_cap), float(rem_slot_bud))
                    if (slot_cap is not None and rem_slot_bud is not None)
                    else (rem_slot_bud if rem_slot_bud is not None else slot_or_stage_cap)
                )
                mh_cls_slot = (
                    _item_weapon_class(cur_st.items.get("Weapon2"))
                    if slot == "Offhand2"
                    else (_item_weapon_class(cur_st.items.get("Weapon3")) if slot == "Offhand3" else w1_cls)
                )
                slot_entries: list[tuple[im.LiteralItem, float, float, float, float, float]] = []
                slot_over: list[tuple[im.LiteralItem, float, float]] = []
                raw_cands: list[im.LiteralItem] = []

                # Phase A: Exhaustive unique screening.
                if ue_u is not None and not stage.is_campaign:
                    try:
                        if callable(all_uniques_fn):
                            _au_kw = _supported_kwargs(all_uniques_fn, {"mainhand_class": mh_cls_slot})
                            u_cands = all_uniques_fn(
                                slot,
                                stage,
                                cur_st,
                                sw,
                                constraint_shadows=sh,
                                allowed_weapon_classes=spec.allowed_weapon_classes,
                                remaining_budget_div=eff_slot_cap,
                                max_variants_per_unique=(6 if (slot == "Belt1" and stage.tier == "chase") else 2),
                                **_au_kw,
                            )
                        else:
                            _pu_kw = _supported_kwargs(ue_u.prescreen_uniques_for_slot, {"mainhand_class": mh_cls_slot})
                            u_cands = ue_u.prescreen_uniques_for_slot(
                                slot,
                                stage,
                                cur_st,
                                sw,
                                constraint_shadows=sh,
                                allowed_weapon_classes=spec.allowed_weapon_classes,
                                top_k=40,
                                remaining_budget_div=eff_slot_cap,
                                **_pu_kw,
                            )
                        for entry in u_cands:
                            if isinstance(entry, tuple) and entry and isinstance(entry[0], im.LiteralItem):
                                u_it_e = entry[0]
                            elif isinstance(entry, im.LiteralItem):
                                u_it_e = entry
                            else:
                                continue
                            if slot == "Weapon1" and u_it_e.name in exclude_weapon1_uniques:
                                continue
                            raw_cands.append(u_it_e)
                    except (KeyError, ValueError, RuntimeError, TypeError):
                        pass

                # Phase B: Wide budget-stratified Pareto rare + combined special-mod pool.
                if gs_u is not None:
                    if is_flask_or_charm:
                        synth_fc = getattr(gs_u, "synthesize_optimal_flask_or_charm", None)
                        if callable(synth_fc):
                            try:
                                raw_cands.extend(
                                    _unpack_synth_items(synth_fc(slot, stage, sw, constraint_shadows=sh, top_k=6))
                                )
                            except (KeyError, ValueError, RuntimeError, TypeError):
                                pass
                    else:
                        try:
                            rem_attr_pts = (
                                None if stage_attr_bud is None else max(0, int(stage_attr_bud) - other_attr_pts)
                            )
                            bases = gs_u.all_legal_bases_for_slot(
                                slot, stage, allowed_weapon_classes=spec.allowed_weapon_classes, archetype=None
                            )
                            if sim.KS_CHAOS_INOCULATION in {str(n) for n in cur_st.shared_nodes}:
                                bases = [b for b in bases if not _is_ci_fatal_base(b.base_name)]
                            if slot == "Offhand1" and w1_cls == "Bows":
                                bases = [b for b in bases if b.item_class == "Quivers"]
                            elif slot in ("Offhand1", "Offhand2", "Offhand3"):
                                bases = [b for b in bases if b.item_class not in _TWO_HAND_WEAPON_CLASSES]
                            pick_bases = _select_diverse_rare_bases(
                                bases, slot, 10, include_rarity_bases=(min_iir > 0.0)
                            )
                            qual = int(cur_it.quality) if cur_it is not None else (0 if stage.is_campaign else 20)
                            an_n = (
                                cur_it.anoint_node if (cur_it is not None and slot == "Amulet1") else cur_st.anoint_node
                            )
                            an_nm = cur_it.anoint_name if (cur_it is not None and slot == "Amulet1") else None
                            _augs_fn = lambda bd, _sl=slot, _ci=cur_it: _carry_or_fill_rare_augments(
                                _sl, bd, _ci, stage
                            )
                            _pr_kw = (
                                _supported_kwargs(pareto_rares_fn, {"augments_for_base": _augs_fn})
                                if callable(pareto_rares_fn)
                                else {}
                            )
                            if callable(pareto_rares_fn) and pick_bases and "augments_for_base" in _pr_kw:
                                raw_p = pareto_rares_fn(
                                    slot,
                                    pick_bases,
                                    stage,
                                    sw,
                                    constraint_shadows=sh,
                                    focus_modes=focus_modes,
                                    remaining_budget_div=eff_slot_cap,
                                    max_attr_suffix_points=rem_attr_pts,
                                    include_special_mods=True,
                                    quality=qual,
                                    anoint_node=an_n,
                                    anoint_name=an_nm,
                                    **_pr_kw,
                                )
                                raw_cands.extend(_unpack_synth_items(raw_p))
                            elif callable(pareto_rares_fn) and pick_bases:
                                for bdef in pick_bases:
                                    b_augs = _carry_or_fill_rare_augments(slot, bdef, cur_it, stage)
                                    raw_p = pareto_rares_fn(
                                        slot,
                                        [bdef],
                                        stage,
                                        sw,
                                        constraint_shadows=sh,
                                        focus_modes=focus_modes,
                                        remaining_budget_div=eff_slot_cap,
                                        max_attr_suffix_points=rem_attr_pts,
                                        include_special_mods=True,
                                        quality=qual,
                                        augments=b_augs,
                                        anoint_node=an_n,
                                        anoint_name=an_nm,
                                    )
                                    raw_cands.extend(_unpack_synth_items(raw_p))
                            else:
                                for bdef in pick_bases:
                                    b_augs = _carry_or_fill_rare_augments(slot, bdef, cur_it, stage)
                                    for fm in focus_modes:
                                        raw_cands.append(
                                            gs_u.synthesize_optimal_rare(
                                                slot,
                                                bdef,
                                                stage,
                                                sw,
                                                constraint_shadows=sh,
                                                augments=b_augs,
                                                quality=qual,
                                                anoint_node=an_n,
                                                anoint_name=an_nm,
                                                max_attr_suffix_points=rem_attr_pts,
                                                focus_mode=fm,
                                            )
                                        )
                            if (
                                stage.tier in ("late", "chase")
                                and callable(comb_special_fn)
                                and cur_it is not None
                                and cur_it.rarity == "Rare"
                            ):
                                raw_cands.extend(
                                    _unpack_synth_items(
                                        comb_special_fn(
                                            slot,
                                            cur_it,
                                            stage,
                                            sw,
                                            constraint_shadows=sh,
                                            remaining_budget_div=eff_slot_cap,
                                            top_k=4,
                                        )
                                    )
                                )
                        except (KeyError, ValueError, RuntimeError, TypeError):
                            pass

                # Deduplicate candidates and evaluate in parallel.
                uniq_cands: list[im.LiteralItem] = []
                seen_fp: set[tuple[Any, ...]] = set()
                for c_it in raw_cands:
                    fp = _literal_item_fingerprint(c_it)
                    if fp not in seen_fp:
                        seen_fp.add(fp)
                        uniq_cands.append(c_it)

                if uniq_cands:
                    rem_slots = max(1, len(slots) - idx_sl)
                    slot_dl = (
                        (time.perf_counter() + max(1.5, (ab_dl - time.perf_counter()) / rem_slots))
                        if ab_dl is not None
                        else None
                    )
                    outs = sfb.map(
                        [(slot, c_it, cur_st, w1_cls, other_attr_pts) for c_it in uniq_cands],
                        deadline=slot_dl,
                    )
                    best_ok: tuple[float, sim.BuildState, sim.SimResult] | None = None
                    for out in outs:
                        if out is None:
                            continue
                        ok_bud, tot_div, sc_c, dps_c, ehp_c, iir_c, cost_c, it_c, st_c, r_c = out
                        _near_iir_ok = (
                            min_iir > 0.0
                            and iir_c >= 0.70 * min_iir
                            and bool(r_c.violations)
                            and all("item rarity" in v.lower() for v in r_c.violations)
                        )
                        if ok_bud:
                            if not (cur_res.legal and not r_c.legal) or _near_iir_ok:
                                slot_entries.append((it_c, sc_c, dps_c, ehp_c, iir_c, cost_c))
                                if (
                                    (not (cur_res.legal and not r_c.legal))
                                    and sc_c > cur_sc + 1e-7
                                    and (best_ok is None or sc_c > best_ok[0] + 1e-7)
                                ):
                                    best_ok = (sc_c, st_c, r_c)
                        elif sc_c > cur_sc + 1e-7 and not (cur_res.legal and not r_c.legal):
                            slot_over.append((it_c, sc_c, tot_div))
                    if best_ok is not None:
                        cur_sc, cur_st, cur_res = best_ok
                        # Try combined special-mod upgrades on the newly won Rare slot item too!
                        new_win_it = cur_st.items.get(slot)
                        if (
                            gs_u is not None
                            and not is_flask_or_charm
                            and stage.tier in ("late", "chase")
                            and callable(comb_special_fn)
                            and new_win_it is not None
                            and new_win_it.rarity == "Rare"
                            and (ab_dl is None or time.perf_counter() < ab_dl)
                        ):
                            try:
                                sp_cands = [
                                    sp_it
                                    for sp_it in _unpack_synth_items(
                                        comb_special_fn(
                                            slot,
                                            new_win_it,
                                            stage,
                                            sw,
                                            constraint_shadows=sh,
                                            remaining_budget_div=_remaining_slot_budget_div(cur_st, slot, stage),
                                            top_k=3,
                                        )
                                    )
                                    if _literal_item_fingerprint(sp_it) not in seen_fp
                                ]
                                if sp_cands:
                                    w1_sp = _item_weapon_class(cur_st.items.get("Weapon1"))
                                    oa_sp = sum(
                                        _rare_explicit_attr_pts(it)
                                        for s_k, it in cur_st.items.items()
                                        if s_k != slot and it.rarity == "Rare"
                                    )
                                    sp_outs = sfb.map(
                                        [(slot, c_it, cur_st, w1_sp, oa_sp) for c_it in sp_cands],
                                        deadline=ab_dl,
                                    )
                                    best_sp_ok: tuple[float, sim.BuildState, sim.SimResult] | None = None
                                    for out_sp in sp_outs:
                                        if out_sp is None:
                                            continue
                                        ok_b2, _t2, sc2, dps2, ehp2, iir2, cost2, it2, st2, r2 = out_sp
                                        if ok_b2 and not (cur_res.legal and not r2.legal):
                                            slot_entries.append((it2, sc2, dps2, ehp2, iir2, cost2))
                                            if sc2 > cur_sc + 1e-7 and (
                                                best_sp_ok is None or sc2 > best_sp_ok[0] + 1e-7
                                            ):
                                                best_sp_ok = (sc2, st2, r2)
                                    if best_sp_ok is not None:
                                        cur_sc, cur_st, cur_res = best_sp_ok
                            except (KeyError, ValueError, RuntimeError, TypeError):
                                pass

                if not slot_entries and cur_it is not None:
                    inc_cost = _single_item_cost_div(cur_it, tier)
                    slot_entries.append(
                        (
                            cur_it,
                            cur_sc,
                            float(getattr(cur_res.boss, "dps", 0.0)),
                            float(getattr(cur_res, "pob_ehp_est", 0.0)),
                            _equip_item_rarity_pct(cur_res),
                            inc_cost,
                        )
                    )
                if slot_entries:
                    pareto_pool[slot] = _build_slot_pareto_shortlist(slot_entries, limit=8)
                    cheapest = sorted(slot_entries, key=lambda e: (e[5], -e[1]))[:2]
                    cheap_pool[slot] = [(e[0], e[5]) for e in cheapest]
                if slot_over:
                    slot_over.sort(key=lambda e: -e[1])
                    over_budget_hi[slot] = slot_over[:3]

            # Phase C1: Second single-slot sweep over merged Rare+Unique Pareto pools (reuses sfb pool).
            for _rnd in range(1):
                if ab_dl is not None and time.perf_counter() >= ab_dl:
                    break
                improved = False
                for slot in slots:
                    if ab_dl is not None and time.perf_counter() >= ab_dl:
                        break
                    p_list = [e[0] for e in pareto_pool.get(slot, ())]
                    if not p_list:
                        continue
                    w1_cls = _item_weapon_class(cur_st.items.get("Weapon1"))
                    other_attr_pts = sum(
                        _rare_explicit_attr_pts(it)
                        for s_k, it in cur_st.items.items()
                        if s_k != slot and it.rarity == "Rare"
                    )
                    outs2 = sfb.map(
                        [(slot, c_it, cur_st, w1_cls, other_attr_pts) for c_it in p_list],
                        deadline=ab_dl,
                    )
                    best_r2: tuple[float, sim.BuildState, sim.SimResult] | None = None
                    for out in outs2:
                        if out is None:
                            continue
                        ok_bud, _tot, sc_c, _dps, _ehp, _iir, _cost, _it_c, st_c, r_c = out
                        if not ok_bud or (cur_res.legal and not r_c.legal):
                            continue
                        if sc_c > cur_sc + 1e-7 and (best_r2 is None or sc_c > best_r2[0] + 1e-7):
                            best_r2 = (sc_c, st_c, r_c)
                    if best_r2 is not None:
                        cur_sc, cur_st, cur_res = best_r2
                        improved = True
                if not improved:
                    break

        # Phase C2: 12-pair coupled 2-slot sweep + Knapsack budget reallocation sweep.
        if deadline is None or time.perf_counter() < deadline:
            cur_st, cur_res = _run_coupled_2slot_and_knapsack_sweep(
                cur_st,
                cur_res,
                pareto_pool,
                over_budget_hi,
                cheap_pool,
                config,
                stage_attr_bud=stage_attr_bud,
                prev_travel_map=prev_travel_map,
                deadline=c2_dl,
                ehp_bonus_weight=ehp_bonus_weight,
                prev_result=prev_result,
            )
            cur_sc = _free_search_score(cur_res, stage, ehp_bonus_weight=ehp_bonus_weight)

    def _free_score_tuple(r_ev: Any) -> tuple[int, float, float]:
        legal = 1 if getattr(r_ev, "legal", True) else 0
        viols = getattr(r_ev, "violations", ()) or ()
        return (legal, -float(len(viols)), float(_free_search_score(r_ev, stage, ehp_bonus_weight=ehp_bonus_weight)))

    # Phase D1: Global socketables optimization across all sockets.
    if (
        gs_u is not None
        and (not stage.is_campaign or stage.stage_num >= 5 or stage.require_full_runes)
        and (deadline is None or time.perf_counter() < deadline)
    ):
        try:
            if cur_st is not last_sw_state:
                sw, sh = _compute_gear_stat_weights_and_shadows(
                    cur_st, cur_res, stage, attr_safety_margin=config.attr_safety_margin
                )
                last_sw_state = cur_st
            cur_ok_s, cur_tot_s, _ = _whole_build_cost_within_budget(cur_st, stage)

            def _soc_bud_ok_d1(st: Any, _ok0: bool = cur_ok_s, _tot0: float = cur_tot_s) -> bool:
                ok_t, tot_t, _ = _whole_build_cost_within_budget(st, stage)
                return ok_t or ((not _ok0) and tot_t <= _tot0 + 1e-6)

            _soc_kw_d1 = _supported_kwargs(
                gs_u.optimize_socketables_global,
                {
                    "budget_ok_fn": _soc_bud_ok_d1,
                    "score_fn": _free_score_tuple,
                    "deadline": deadline,
                },
            )
            soc_st, soc_res = gs_u.optimize_socketables_global(
                cur_st,
                stage,
                lambda st: sim.evaluate_build_state(st),
                stat_weights=sw,
                constraint_shadows=sh,
                max_rounds=(2 if is_full else 1),
                **_soc_kw_d1,
            )
            ok_bud, _, _ = _whole_build_cost_within_budget(soc_st, stage)
            soc_sc = _free_search_score(soc_res, stage, ehp_bonus_weight=ehp_bonus_weight)
            pins_ok_soc = all(soc_st.items.get(ps) == cur_st.items.get(ps) for ps in pinned_slots)
            if (
                ok_bud
                and pins_ok_soc
                and not (cur_res.legal and not soc_res.legal)
                and (
                    soc_sc > cur_sc + 1e-7
                    or (
                        (stage.stage_num >= 5 or stage.require_full_runes)
                        and soc_sc >= cur_sc - 1e-7
                        and sum(len(it.augments) for it in soc_st.items.values())
                        > sum(len(it.augments) for it in cur_st.items.values())
                    )
                )
            ):
                cur_st, cur_res, cur_sc = soc_st, soc_res, soc_sc
        except (KeyError, ValueError, RuntimeError, TypeError):
            pass

    # Phase D2: Exact 1-for-1 rare affix coordinate polish on Late/Chase (and Mid in full mode).
    if (
        gs_u is not None
        and (stage.tier in ("late", "chase") or (is_full and stage.tier == "mid"))
        and (deadline is None or time.perf_counter() < deadline)
    ):
        try:
            if cur_st is not last_sw_state:
                sw, sh = _compute_gear_stat_weights_and_shadows(
                    cur_st, cur_res, stage, attr_safety_margin=config.attr_safety_margin
                )
                last_sw_state = cur_st
            cur_ok_p, cur_tot_p, _ = _whole_build_cost_within_budget(cur_st, stage)

            def _pol_bud_ok_d2(st: Any, _ok0: bool = cur_ok_p, _tot0: float = cur_tot_p) -> bool:
                ok_t, tot_t, _ = _whole_build_cost_within_budget(st, stage)
                return ok_t or ((not _ok0) and tot_t <= _tot0 + 1e-6)

            _pol_kw_d2 = _supported_kwargs(
                gs_u.polish_rare_affixes_exact,
                {
                    "budget_ok_fn": _pol_bud_ok_d2,
                    "score_fn": _free_score_tuple,
                    "deadline": deadline,
                    "allowed_weapon_classes": spec.allowed_weapon_classes,
                    "mainhand_class": _item_weapon_class(cur_st.items.get("Weapon1")),
                },
            )
            pol_st, pol_res = gs_u.polish_rare_affixes_exact(
                cur_st,
                stage,
                lambda st: sim.evaluate_build_state(st),
                stat_weights=sw,
                constraint_shadows=sh,
                max_cands_per_slot=(8 if is_full else 4),
                max_rounds=(2 if is_full else 1),
                **_pol_kw_d2,
            )
            ok_bud, _, _ = _whole_build_cost_within_budget(pol_st, stage)
            pol_sc = _free_search_score(pol_res, stage, ehp_bonus_weight=ehp_bonus_weight)
            pins_ok_pol = all(pol_st.items.get(ps) == cur_st.items.get(ps) for ps in pinned_slots)
            if ok_bud and pins_ok_pol and not (cur_res.legal and not pol_res.legal) and pol_sc > cur_sc + 1e-7:
                cur_st, cur_res, cur_sc = pol_st, pol_res, pol_sc
        except (KeyError, ValueError, RuntimeError, TypeError):
            pass

    # Phase D3a: Repair whole-build budget BEFORE rarity floor safety net.
    ok_pre_r, _, _ = _whole_build_cost_within_budget(cur_st, stage)
    if not ok_pre_r:
        rep_st_d3a, rep_res_d3a = _repair_whole_build_budget(
            cur_st, cur_res, config, prev_travel_map=prev_travel_map, deadline=deadline, prev_result=prev_result
        )
        if all(rep_st_d3a.items.get(ps) == cur_st.items.get(ps) for ps in pinned_slots):
            cur_st, cur_res = rep_st_d3a, rep_res_d3a
            cur_sc = _free_search_score(cur_res, stage, ehp_bonus_weight=ehp_bonus_weight)

    # Phase D3b: Hard Equipment Item Rarity floor solver safety net.
    if min_iir > 0.0 and _equip_item_rarity_pct(cur_res) < min_iir:
        rep_st_d3b, rep_res_d3b = _ensure_stage_item_rarity(
            cur_st,
            cur_res,
            config,
            stat_weights=sw,
            constraint_shadows=sh,
            prev_travel_map=prev_travel_map,
            deadline=deadline,
            prev_result=prev_result,
        )
        if all(rep_st_d3b.items.get(ps) == cur_st.items.get(ps) for ps in pinned_slots):
            cur_st, cur_res = rep_st_d3b, rep_res_d3b

    # Phase D4: Final whole-build budget repair guarantee (preserves min_item_rarity legality).
    ok_fin, _, _ = _whole_build_cost_within_budget(cur_st, stage)
    if not ok_fin:
        rep_st_d4, rep_res_d4 = _repair_whole_build_budget(
            cur_st, cur_res, config, prev_travel_map=prev_travel_map, deadline=deadline, prev_result=prev_result
        )
        if all(rep_st_d4.items.get(ps) == cur_st.items.get(ps) for ps in pinned_slots):
            cur_st, cur_res = rep_st_d4, rep_res_d4

    return cur_st, cur_res


@dataclass(frozen=True, order=True)
class NicheKey:
    """MAP-Elites structural niche descriptor preventing cross-archetype basin starvation."""

    defence_archetype: str
    weapon_style: str
    ascendancy_id: str
    unique_cluster: str


_FLAGSHIP_UNIQUE_TAGS: tuple[tuple[str, str], ...] = (
    ("original sin", "osin"),
    ("mageblood", "mageblood"),
    ("kalandra's touch", "kalandra"),
    ("atziri's splendour", "atziri"),
    ("atziri's splendor", "atziri"),
    ("morior invictus", "morior"),
    ("ming's heart", "mings"),
    ("ingenuity", "ingenuity"),
    ("headhunter", "headhunter"),
    ("astramentis", "astramentis"),
    ("temporalis", "temporalis"),
    ("brass dome", "brass_dome"),
    ("aegis aurora", "aegis"),
    ("doryani's prototype", "doryani"),
)


def _classify_gear_niche(
    cand: sim.BuildState,
    arch: str,
    weapon_style: str = "phys_crit",
) -> NicheKey:
    """Classify ``cand`` into a deterministic MAP-Elites ``NicheKey``."""
    def_arch = "ci" if sim.KS_CHAOS_INOCULATION in {str(n) for n in cand.shared_nodes} else str(arch or "ev_es")
    w1 = cand.items.get("Weapon1")
    oh1 = cand.items.get("Offhand1")
    w1_cls = _item_weapon_class(w1)
    oh1_cls = _item_weapon_class(oh1)
    if w1_cls in _TWO_HAND_WEAPON_CLASSES:
        handed = "2h"
    elif oh1 is not None and oh1_cls in _ONE_HAND_WEAPON_CLASSES:
        handed = "dw"
    elif oh1 is not None:
        handed = "1h_oh"
    else:
        handed = "1h"
    w_key = f"{handed}:{weapon_style or 'phys_crit'!s}"

    flagships: list[str] = []
    other_core_u: list[str] = []
    for sl in (
        "Weapon1",
        "Offhand1",
        "BodyArmour1",
        "Helm1",
        "Gloves1",
        "Boots1",
        "Amulet1",
        "Ring1",
        "Ring2",
        "Belt1",
    ):
        it = cand.items.get(sl)
        if it is None or it.rarity != "Unique":
            continue
        nl = it.name.strip().lower()
        matched_tag = None
        for needle, tag in _FLAGSHIP_UNIQUE_TAGS:
            if needle in nl:
                matched_tag = tag
                break
        if matched_tag is not None:
            if matched_tag not in flagships:
                flagships.append(matched_tag)
        elif sl in ("BodyArmour1", "Weapon1", "Belt1", "Amulet1") and len(other_core_u) < 1:
            other_core_u.append(nl.replace(" ", "_")[:18])
    if flagships:
        u_cluster = "+".join(sorted(flagships)[:3])
    elif other_core_u:
        u_cluster = f"u:{other_core_u[0]}"
    else:
        u_cluster = "rare"
    return NicheKey(
        defence_archetype=def_arch,
        weapon_style=w_key,
        ascendancy_id=str(cand.ascendancy_id or ""),
        unique_cluster=u_cluster,
    )


def _repairable_bridge_deficit(
    cand: sim.BuildState,
    rc: sim.SimResult,
    stage: StageSpec,
    *,
    budget_ok: bool | None = None,
    budget_over_div: float = 0.0,
) -> tuple[bool, float]:
    """Return ``(is_repairable_only, phi)`` for FI-2Pop ``infeasible_bridge`` admission.

    Returns ``(False, inf)`` if any structural/hard violation is present (disallowed weapon,
    illegal pairing, level requirement, fatal 1-Life bypass, disconnected tree, etc.).
    """
    if _is_illegal_pair_items(cand.items):
        return False, float("inf")

    if budget_ok is None:
        ok_b, tot_b, bd_b = _whole_build_cost_within_budget(cand, stage)
        cap_b = (
            bd_b.budget_cap_div
            if (bd_b is not None and bd_b.budget_cap_div is not None)
            else getattr(stage, "budget_cap_div", None)
        )
        budget_ok = ok_b
        if (not ok_b) and cap_b is not None:
            budget_over_div = max(0.0, float(tot_b) - float(cap_b))
    else:
        cap_b = getattr(stage, "budget_cap_div", None)

    for v in rc.violations:
        vl = str(v).lower()
        is_soft = (
            "attributes (" in vl
            or "resistance" in vl
            or "res " in vl
            or "spirit" in vl
            or "mana unsustainable" in vl
            or "item rarity" in vl
            or "estimated pob ehp" in vl
            or "unique spend" in vl
            or "budget" in vl
        )
        if not is_soft:
            return False, float("inf")

    phi = 0.0
    if stage.require_ele_res_cap:
        min_f = min(float(rc.ws1_stats.fire_res_raw), float(rc.ws2_stats.fire_res_raw))
        min_c = min(float(rc.ws1_stats.cold_res_raw), float(rc.ws2_stats.cold_res_raw))
        min_l = min(float(rc.ws1_stats.light_res_raw), float(rc.ws2_stats.light_res_raw))
        phi += (max(0.0, 75.0 - min_f) + max(0.0, 75.0 - min_c) + max(0.0, 75.0 - min_l)) / 25.0
    attr_def = float(_hard_attr_deficit(cand, rc))
    if attr_def > 0.0:
        phi += attr_def / 20.0
    sp_over = max(
        0.0,
        -min(float(rc.spirit_ledger.unreserved_spirit), float(rc.spirit_ws2.unreserved_spirit)),
    )
    if sp_over > 0.0:
        phi += sp_over / 15.0
    min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
    if min_iir > 0.0:
        iir_def = max(0.0, min_iir - _equip_item_rarity_pct(rc))
        if iir_def > 0.0:
            phi += iir_def / 15.0
    min_ehp = float(getattr(stage, "min_pob_ehp", 0.0) or 0.0)
    if min_ehp > 0.0 and float(rc.pob_ehp_est) < min_ehp:
        phi += (min_ehp - float(rc.pob_ehp_est)) / max(1000.0, 0.25 * min_ehp)
    if any("mana unsustainable" in str(v).lower() for v in rc.violations):
        phi += 1.0
    if not budget_ok:
        denom = max(1.0, 0.15 * float(cap_b)) if cap_b is not None else 5.0
        phi += max(0.5, float(budget_over_div) / denom)
    return True, phi


def _repair_bridge_candidate(
    cand: sim.BuildState,
    rc: sim.SimResult,
    arch: str,
    config: OptimizerConfig,
    *,
    prev_travel_map: Mapping[str, str] | None = None,
    max_flips: int | None = None,
    deadline: float | None = None,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Coupled rune + travel-map + anoint + budget repair pass for an FI-2Pop bridge candidate."""
    stage = cand.stage
    cur_st, cur_res = copy.copy(cand), rc
    has_osin = any(it.name == "Original Sin" for it in cur_st.items.values())
    allow_cml = has_osin or ("25781" in cur_st.asc_nodes)

    # 1) Coupled resistance + rune socketable repair when ele res or IIR is short.
    if stage.require_ele_res_cap and any(
        ("res" in str(v).lower() or "resistance" in str(v).lower()) for v in cur_res.violations
    ):
        try:
            rep_res_st = _repair_late_resistances(cur_st, arch, allow_chaos_mana_leech=allow_cml)
            rep_res_r = sim.evaluate_build_state(rep_res_st)
            if rep_res_r.legal or len(rep_res_r.violations) <= len(cur_res.violations):
                cur_st, cur_res = rep_res_st, rep_res_r
        except (KeyError, ValueError, RuntimeError, TypeError):
            pass

    # Targeted single-rune swaps for remaining res/attr deficits on armour sockets.
    if not cur_res.legal and (deadline is None or time.perf_counter() < deadline):
        rune_targets: list[str] = []
        if stage.require_ele_res_cap:
            if min(cur_res.ws1_stats.fire_res_raw, cur_res.ws2_stats.fire_res_raw) < 75.0:
                rune_targets.append("Desert Rune")
            if min(cur_res.ws1_stats.cold_res_raw, cur_res.ws2_stats.cold_res_raw) < 75.0:
                rune_targets.append("Glacial Rune")
            if min(cur_res.ws1_stats.light_res_raw, cur_res.ws2_stats.light_res_raw) < 75.0:
                rune_targets.append("Storm Rune")
        if rune_targets:
            for r_name in rune_targets[:3]:
                if cur_res.legal:
                    break
                best_rn: tuple[tuple[int, int, float], sim.BuildState, sim.SimResult] | None = None
                for sl in ("Helm1", "Boots1", "Gloves1", "BodyArmour1"):
                    it_old = cur_st.items.get(sl)
                    if it_old is None or not it_old.augments:
                        continue
                    try:
                        bdef = cat.get_base_def(it_old.base_name)
                    except KeyError:
                        continue
                    if not _rune_allowed_on(r_name, bdef.item_class, stage.char_lv):
                        continue
                    if any("only soul cores" in str(ln).lower() for ln in it_old.all_explicit_lines()):
                        continue
                    for ai in range(len(it_old.augments)):
                        if it_old.augments[ai] == r_name:
                            continue
                        it_new = copy.copy(it_old)
                        new_augs = list(it_old.augments)
                        new_augs[ai] = r_name
                        it_new.augments = new_augs
                        try:
                            cat.finalize_unified_item(it_new)
                        except (KeyError, ValueError, RuntimeError, TypeError):
                            continue
                        c_try = copy.copy(cur_st)
                        c_try.items = {**cur_st.items, sl: it_new}
                        r_try = sim.evaluate_build_state(c_try)
                        if len(r_try.violations) < len(cur_res.violations) or (r_try.legal and not cur_res.legal):
                            rk = (1 if r_try.legal else 0, -len(r_try.violations), float(r_try.objective))
                            if best_rn is None or rk > best_rn[0]:
                                best_rn = (rk, c_try, r_try)
                if best_rn is not None:
                    cur_st, cur_res = best_rn[1], best_rn[2]

    # 2) Travel-map attribute replanning (respects zero-respec and bounded respec caps).
    if any("attributes (" in str(v) for v in cur_res.violations) or not cur_res.legal:
        c_tm = copy.copy(cur_st)
        c_tm.travel_map = _plan_travel_map_for_state(
            c_tm,
            prev_travel_map=prev_travel_map,
            lock_prev_travel=(stage.max_respec_from_prev == 0),
            max_travel_flips=max_flips,
            attr_safety_margin=config.attr_safety_margin,
        )
        r_tm = sim.evaluate_build_state(c_tm)
        if (
            r_tm.legal
            or len(r_tm.violations) < len(cur_res.violations)
            or (
                len(r_tm.violations) == len(cur_res.violations)
                and _hard_attr_deficit(c_tm, r_tm) < _hard_attr_deficit(cur_st, cur_res)
            )
        ):
            cur_st, cur_res = c_tm, r_tm

    # 3) Targeted Amulet anoint repair for remaining res/attr/mana deficits (endgame).
    if (
        not cur_res.legal
        and not stage.is_campaign
        and "Amulet1" in cur_st.items
        and (deadline is None or time.perf_counter() < deadline)
    ):
        am_old = cur_st.items["Amulet1"]
        forbids_an = any("cannot be anointed" in str(ln).lower() for ln in (am_old.unique_lines or ()))
        if not forbids_an:
            need_keys: list[str] = []
            if stage.require_ele_res_cap:
                if min(cur_res.ws1_stats.fire_res_raw, cur_res.ws2_stats.fire_res_raw) < 75.0:
                    need_keys.extend(("fire_res", "all_ele_res"))
                if min(cur_res.ws1_stats.cold_res_raw, cur_res.ws2_stats.cold_res_raw) < 75.0:
                    need_keys.extend(("cold_res", "all_ele_res"))
                if min(cur_res.ws1_stats.light_res_raw, cur_res.ws2_stats.light_res_raw) < 75.0:
                    need_keys.extend(("light_res", "all_ele_res"))
            rs_a, rd_a, ri_a = _calc_required_attrs(cur_st)
            cs_a, cd_a, ci_a = _min_ws_attrs(cur_res)
            if rs_a > cs_a:
                need_keys.extend(("str", "all_attr"))
            if rd_a > cd_a:
                need_keys.extend(("dex", "all_attr"))
            if ri_a > ci_a:
                need_keys.extend(("int", "all_attr"))
            if any("mana unsustainable" in str(v).lower() for v in cur_res.violations):
                need_keys.extend(("mana_regen_pct", "mana_flat", "mana_leech"))
            if need_keys:
                geom = je.get_default_geometry()
                _, an_ns = _preparsed_tree_node_stats(
                    cur_st.spec.class_name,
                    cur_st.ascendancy_id,
                    cur_st.spec.tree_root,
                    cur_st.spec.build_id,
                    cur_st.spec.allowed_weapon_classes,
                )
                alloc_set = {
                    str(n)
                    for n in (
                        *cur_st.shared_nodes,
                        *cur_st.ws1_nodes,
                        *cur_st.ws2_nodes,
                        *cur_st.ws3_nodes,
                        *cur_st.disconnected_nodes,
                    )
                }
                scored_an: list[tuple[float, str, str]] = []
                nk_set = set(need_keys)
                for nid, nd in geom.anointable_notables.items():
                    sid = str(nid)
                    if sid in alloc_set or sid in scoring.BANNED_PLAYFEEL_KEYSTONES:
                        continue
                    sd = an_ns.get(sid)
                    if not sd:
                        continue
                    gain = sum(float(sd.get(k, 0.0) or 0.0) for k in nk_set)
                    if gain > 0.0:
                        scored_an.append((gain, sid, str(nd.get("name", sid))))
                scored_an.sort(key=lambda t: (-t[0], t[1]))
                best_an: tuple[tuple[int, int, float], sim.BuildState, sim.SimResult] | None = None
                for _g, sid, nm in scored_an[:10]:
                    c_an = copy.copy(cur_st)
                    c_an.anoint_node = sid
                    am_new = copy.copy(am_old)
                    am_new.anoint_node, am_new.anoint_name = sid, nm
                    c_an.items = {**cur_st.items, "Amulet1": am_new}
                    if any("attributes (" in str(v) for v in cur_res.violations):
                        c_an.travel_map = _plan_travel_map_for_state(
                            c_an,
                            prev_travel_map=prev_travel_map,
                            lock_prev_travel=(stage.max_respec_from_prev == 0),
                            max_travel_flips=max_flips,
                            attr_safety_margin=config.attr_safety_margin,
                        )
                    r_an = sim.evaluate_build_state(c_an)
                    if r_an.legal or len(r_an.violations) < len(cur_res.violations):
                        rk = (1 if r_an.legal else 0, -len(r_an.violations), float(r_an.objective))
                        if best_an is None or rk > best_an[0]:
                            best_an = (rk, c_an, r_an)
                if best_an is not None:
                    cur_st, cur_res = best_an[1], best_an[2]

    # 3b) Equipment Item Rarity floor rescue if IIR fell below stage floor.
    min_iir_b = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
    if (
        min_iir_b > 0.0
        and _equip_item_rarity_pct(cur_res) < min_iir_b - 1e-6
        and (deadline is None or time.perf_counter() < deadline)
    ):
        try:
            sw_b, sh_b = _compute_gear_stat_weights_and_shadows(
                cur_st, cur_res, stage, attr_safety_margin=config.attr_safety_margin
            )
            iir_st, iir_res = _ensure_stage_item_rarity(
                cur_st,
                cur_res,
                config,
                stat_weights=sw_b,
                constraint_shadows=sh_b,
                prev_travel_map=prev_travel_map,
                deadline=deadline,
            )
            if iir_res.legal or len(iir_res.violations) < len(cur_res.violations):
                cur_st, cur_res = iir_st, iir_res
        except (KeyError, ValueError, RuntimeError, TypeError):
            pass

    # 4) Whole-build budget repair if over budget cap.
    ok_b, _, _ = _whole_build_cost_within_budget(cur_st, stage)
    if not ok_b and (deadline is None or time.perf_counter() < deadline):
        cur_st, cur_res = _repair_whole_build_budget(
            cur_st, cur_res, config, prev_travel_map=prev_travel_map, deadline=deadline
        )

    return cur_st, cur_res


def _optimize_gear_beam(
    state: sim.BuildState,
    config: OptimizerConfig,
    *,
    prev_travel_map: Mapping[str, str] | None = None,
    deadline: float | None = None,
    return_pool: bool = False,
    ehp_bonus_weight: float = 0.0,
    pin_weapon1: im.LiteralItem | None = None,
    pinned_slots: frozenset[str] = frozenset(),
    prev_result: UnifiedStageResult | None = None,
    exclude_weapon1_uniques: frozenset[str] = frozenset(),
) -> (
    tuple[sim.BuildState, sim.SimResult, str]
    | tuple[sim.BuildState, sim.SimResult, str, list[tuple[sim.BuildState, sim.SimResult, str]]]
):
    """Search weapons, armour archetypes, uniques, runes, WS3 offhand & jewellery via orthogonal beam search."""
    stage, spec = state.stage, state.spec
    max_lv = min(stage.ilvl_cap, stage.char_lv)
    weap_bases = cat.legal_weapon_bases(spec.allowed_weapon_classes, max_lv, stage=stage)
    if stage.tier in ("late", "chase") and weap_bases:
        high_wbs = [b for b in weap_bases if int(getattr(b, "req_lv", 0) or 0) >= 45]
        if high_wbs:
            weap_bases = high_wbs
    if not weap_bases:
        br, a0 = sim.evaluate_build_state(state), spec.default_armour_archetypes[0]
        return (state, br, a0, [(state, br, a0)]) if return_pool else (state, br, a0)

    clr_req_cls_gb, boss_req_cls_gb = _required_stage_weapon_classes(stage)
    strict_boss_2h = bool(boss_req_cls_gb) and not (boss_req_cls_gb - _TWO_HAND_CLASSES)
    is_full = config.mode == "full"
    sat_fs, sat_fd, sat_fi, sat_tpts = _satisfiable_attr_budget_detail(state)
    _gen_attr_bud = rp.stage_generic_rare_attr_budget(stage.stage_num, stage.tier) or 0
    eff_tpts = sat_tpts + _gen_attr_bud
    eff_sat_attrs = (sat_fs + eff_tpts, sat_fd + eff_tpts, sat_fi + eff_tpts)
    eff_joint_budget = (sat_fs, sat_fd, sat_fi, eff_tpts)
    cur_w = state.items.get("Weapon1")
    cur_wb = cur_w.base_name if (cur_w is not None and cur_w.rarity == "Rare") else None
    cur_oh = state.items.get("Offhand1")
    cur_ohb = cur_oh.base_name if (cur_oh is not None and cur_oh.rarity == "Rare") else None
    w_limit = 12 if is_full else 3
    all_ranked_wbs = _rank_weapon_bases(
        weap_bases,
        fit_attrs=eff_sat_attrs,
        joint_attr_budget=eff_joint_budget,
        limit=max(4, w_limit),
        required_bases=[b for b in (cur_wb,) if b],
    )
    cand_wbs = list(all_ranked_wbs[:w_limit])
    req_union_gb = boss_req_cls_gb | clr_req_cls_gb
    if req_union_gb:
        present_cls = {b.item_class for b in cand_wbs}
        for need_cls in sorted(req_union_gb):
            if need_cls not in present_cls:
                cls_match = [b for b in all_ranked_wbs if b.item_class == need_cls] or [
                    b for b in weap_bases if b.item_class == need_cls
                ]
                if cls_match:
                    cand_wbs.append(cls_match[0])
                    present_cls.add(need_cls)
    boss_2h_base_gb: str | None = None
    if boss_req_cls_gb:
        boss_wbs_gb = [b for b in all_ranked_wbs if b.item_class in boss_req_cls_gb] or [
            b for b in weap_bases if b.item_class in boss_req_cls_gb
        ]
        if boss_wbs_gb:
            boss_2h_base_gb = boss_wbs_gb[0].base_name
    # Dual-wield offhand rare base combinations (same base or alternate legal one-hand base).
    onehand_wbs = [b for b in all_ranked_wbs if b.item_class not in _TWO_HAND_CLASSES]
    oh_limit = 4 if is_full else 1
    offhand_bases = [None, *[b.base_name for b in onehand_wbs[:oh_limit]]]
    if cur_ohb and (cur_ohb in {b.base_name for b in onehand_wbs}):
        # Always keep matched dual-wield (`None`) ahead of `cur_ohb` so upgrades to dual top bases are never truncated!
        offhand_bases = list(dict.fromkeys([None, cur_ohb, *offhand_bases[1:]]))

    w_modes: list[tuple[str, bool, str | None]] = []
    if pin_weapon1 is not None:
        w_modes.append((pin_weapon1.base_name, False, None))
    else:
        # 1) Matched dual-wield modes first for all ranked one-hand bases (ensures dual Hexed Blade etc. are never dropped).
        for wb in cand_wbs:
            if spec.dual_wield_allowed and wb.item_class not in _TWO_HAND_CLASSES:
                wm = (wb.base_name, True, None)
                if wm not in w_modes:
                    w_modes.append(wm)
        # 2) Single-weapon and mixed-offhand dual-wield modes.
        for wb in cand_wbs:
            can_dw = bool(spec.dual_wield_allowed and wb.item_class not in _TWO_HAND_CLASSES)
            if can_dw:
                for ohb in offhand_bases:
                    if ohb is not None and ohb != wb.base_name:
                        wm = (wb.base_name, True, ohb)
                        if wm not in w_modes:
                            w_modes.append(wm)
            wm = (wb.base_name, False, None)
            if wm not in w_modes:
                w_modes.append(wm)

    ci_es_mode = sim.KS_CHAOS_INOCULATION in set(state.shared_nodes)
    archs = (
        (
            ["ev_es", "es"]
            if ci_es_mode
            else list(dict.fromkeys([*spec.default_armour_archetypes[:2], "ar", "ev_es"]))[:4]
        )
        if not is_full
        else (
            list(dict.fromkeys(["ev_es", "es", *ALL_ARMOUR_ARCHETYPES])) if ci_es_mode else list(ALL_ARMOUR_ARCHETYPES)
        )
    )
    u_slots = (
        "Weapon1",
        "Offhand1",
        "Offhand3",
        "BodyArmour1",
        "Helm1",
        "Gloves1",
        "Boots1",
        "Amulet1",
        "Ring1",
        "Ring2",
        "Belt1",
        "LifeFlask1",
        "ManaFlask1",
        "Charm1",
    )
    domains: dict[str, list[Any]] = {"archetype": archs, "weapon_mode": w_modes}
    if not stage.is_campaign:
        for sl in u_slots:
            if sl in pinned_slots and sl in state.items:
                p_it_d = state.items[sl]
                domains[f"u_{sl}"] = [p_it_d.name if p_it_d.rarity == "Unique" else None]
                continue
            uqs = [u.name for u in cat.legal_uniques_for_stage(sl, stage, spec)]
            if sl == "Weapon1" and exclude_weapon1_uniques:
                uqs = [u for u in uqs if u not in exclude_weapon1_uniques]
            if sl == "Belt1" and stage.tier == "chase" and "Mageblood" in uqs:
                combos = _MAGEBLOOD_LEGACY_COMBOS if is_full else _MAGEBLOOD_LEGACY_COMBOS[:2]
                uqs.extend(_mageblood_legacy_key(c) for c in combos)
            if uqs:
                if not is_full:
                    uqs = uqs[:2]
                domains[f"u_{sl}"] = [None, *uqs]
        if (
            "u_Ring1" in domains
            and "u_Ring2" in domains
            and "Ring1" not in pinned_slots
            and "Original Sin" in domains["u_Ring1"]
            and "Original Sin" in domains["u_Ring2"]
        ):
            # Canonicalize Original Sin exclusively in Ring2 so Ring1 stays free for mana-leech/res/other unique ring!
            domains["u_Ring1"] = [x for x in domains["u_Ring1"] if x != "Original Sin"]
        r_map = {
            "early": ["balanced", "res_focus", "life_focus"],
            "mid": ["balanced", "res_focus", "life_focus"],
            "late": ["balanced", "life_focus", "chaos_focus", "crit_focus"],
            "chase": ["balanced", "life_focus", "chaos_focus", "crit_focus"],
        }
        domains["rune_profile"] = r_map.get(stage.tier, ["balanced", "life_focus"])
        if stage.tier in ("late", "chase"):
            domains["need_life_leech"] = [False, True]
            domains["need_mana_leech"] = [True, False]
            domains["weapon_style"] = list(_NON_CAMPAIGN_WEAPON_STYLES if is_full else ("phys_crit", "tri_ele_crit"))
            if is_full:
                domains["es_hybrid_mode"] = [False, True]
    if sim.NODE_MANIFOLD_MASTER in {str(n) for n in state.asc_nodes}:
        ws3_u = [u.name for u in cat.legal_uniques_for_stage("Offhand3", stage, spec)] if not stage.is_campaign else []
        domains["ws3_offhand"] = [None, "rare_buckler", *(ws3_u if is_full else ws3_u[:2])]
    if legal_ams := _legal_jewellery_bases("Amulets", max_lv):
        domains["amulet_base"] = legal_ams[: (6 if is_full else 3)]
    if is_full:
        if rg_bases := _legal_jewellery_bases("Rings", max_lv):
            domains["ring1_base"] = rg_bases[:3]
            domains["ring2_base"] = rg_bases[:3]
        if bl_bases := _legal_jewellery_bases("Belts", max_lv):
            domains["belt_base"] = bl_bases[:2]

    max_flips = (
        _remaining_travel_flips(prev_result, state)
        if prev_result is not None
        else (stage.max_respec_from_prev if (stage.max_respec_from_prev and stage.max_respec_from_prev > 0) else None)
    )
    am_nm = state.items["Amulet1"].anoint_name if "Amulet1" in state.items else None
    min_fun = int(getattr(stage, "min_fun_criteria", 0) or 0)

    def _adapt_tri_ele_supports(cand_st: sim.BuildState, has_osin: bool) -> sim.BuildState:
        """Replace anti-synergy phys/single-ele supports on primary skills during tri_ele_crit gear evaluation."""
        sup_cat = cat._support_catalog()
        pref_base = (
            (
                "Close Combat II",
                "Rapid Attacks II",
                "Execute II",
                "Concentrated Area",
                "Close Combat I",
                "Rapid Attacks I",
                "Execute I",
            )
            if has_osin
            else (
                "Elemental Armament II",
                "Elemental Armament I",
                "Close Combat II",
                "Rapid Attacks II",
                "Execute II",
                "Concentrated Area",
                "Close Combat I",
                "Rapid Attacks I",
                "Execute I",
            )
        )
        new_skills: list[sim.EquippedSkill] = []
        changed = False
        for eq in cand_st.skills:
            if not eq.enabled or eq.role not in ("boss", "clear") or not eq.supports:
                new_skills.append(eq)
                continue
            bad_idxs = [
                i
                for i, sn in enumerate(eq.supports)
                if (se := sup_cat.get(sn)) is not None
                and (
                    se.less_ele < 1.0
                    or se.less_cold < 1.0
                    or se.less_fire < 1.0
                    or se.less_light < 1.0
                    or se.more_melee_phys > 1.0
                    or se.more_max_phys > 1.0
                )
            ]
            if not bad_idxs:
                new_skills.append(eq)
                continue
            legal_s = set(
                sks.datamined_legal_supports(
                    eq.name,
                    char_lv=stage.char_lv,
                    max_support_tier=stage.max_support_tier,
                    allow_lineage=stage.allow_lineage,
                    candidate_pool=tuple(sup_cat.keys()),
                    other_skills_supports=[e.supports for e in cand_st.skills if e is not eq],
                )
            )
            allow_conc = eq.role == "boss" and (1 not in eq.weapon_sets)
            kept = [sn for i, sn in enumerate(eq.supports) if i not in bad_idxs]
            used_fams = {f for sn in kept for f in gm.SUPPORT_GEM_FAMILIES.get(sn.lower(), ())}
            used_names = set(kept)
            repls: list[str] = list(kept)
            for _ in bad_idxs:
                pick = None
                for cand_sn in pref_base:
                    if cand_sn == "Concentrated Area" and not allow_conc:
                        continue
                    if cand_sn not in legal_s or cand_sn in used_names:
                        continue
                    fams = gm.SUPPORT_GEM_FAMILIES.get(cand_sn.lower(), ())
                    if fams and any(f in used_fams for f in fams):
                        continue
                    pick = cand_sn
                    used_names.add(cand_sn)
                    used_fams.update(fams)
                    break
                if pick is not None:
                    repls.append(pick)
            if tuple(repls) != eq.supports:
                changed = True
                new_skills.append(replace(eq, supports=tuple(repls)))
            else:
                new_skills.append(eq)
        if not changed:
            return cand_st
        out_st = copy.copy(cand_st)
        out_st.skills = tuple(new_skills)
        return out_st

    def _eval_one(cfg_d: dict[str, Any]) -> gs.EvaluatedState | None:
        try:
            arch = str(cfg_d.get("archetype") or spec.default_armour_archetypes[0])
            wm = cfg_d.get("weapon_mode")
            if isinstance(wm, (tuple, list)) and len(wm) >= 3:
                wb, dw, ohb = str(wm[0]), bool(wm[1]), (str(wm[2]) if wm[2] is not None else None)
            else:
                wb, dw, ohb = str(wm), False, None
            u_ov = {sl: str(cfg_d[f"u_{sl}"]) for sl in u_slots if cfg_d.get(f"u_{sl}") is not None}
            cand = copy.copy(state)
            w_style = str(cfg_d.get("weapon_style") or "phys_crit")
            es_hyb = bool(cfg_d.get("es_hybrid_mode", False))
            a_kw = {
                "archetype": arch,
                "weapon_base": wb,
                "dual_wield": dw,
                "offhand_weapon_base": ohb,
                "unique_overrides": u_ov,
                "amulet_base": cfg_d.get("amulet_base"),
                "ring1_base": cfg_d.get("ring1_base"),
                "ring2_base": cfg_d.get("ring2_base"),
                "belt_base": cfg_d.get("belt_base"),
                "need_life_leech": bool(cfg_d.get("need_life_leech", False)),
                "need_mana_leech": bool(cfg_d.get("need_mana_leech", True)),
                "anoint_node": state.anoint_node,
                "anoint_name": am_nm,
                "rune_profile": str(cfg_d.get("rune_profile") or "balanced"),
                "ws3_offhand": cfg_d.get("ws3_offhand"),
                "max_attrs": eff_sat_attrs if stage.tier in rp.GENERIC_ONLY_RARE_TIERS else None,
                "weapon_style": w_style,
                "ci_es_mode": ci_es_mode,
                "es_hybrid_mode": es_hyb,
                "chaos_mana_leech_active": ("25781" in state.asc_nodes),
            }
            cand.items = _assemble_stage_items(spec, stage, **a_kw)
            if pinned_slots:
                for p_sl in pinned_slots:
                    if p_sl in state.items:
                        cand.items[p_sl] = state.items[p_sl]
            if pin_weapon1 is not None:
                cand.items["Weapon1"] = pin_weapon1
                if _item_weapon_class(pin_weapon1) in _TWO_HAND_WEAPON_CLASSES:
                    cand.items.pop("Offhand1", None)
                if "Weapon2" in state.items:
                    cand.items["Weapon2"] = state.items["Weapon2"]
                    _w2_pin_cls = _item_weapon_class(state.items["Weapon2"])
                    if _w2_pin_cls in _TWO_HAND_WEAPON_CLASSES:
                        _oh2_pin = state.items.get("Offhand2")
                        if not (_w2_pin_cls == "Bows" and _item_weapon_class(_oh2_pin) == "Quivers"):
                            cand.items.pop("Offhand2", None)
                        elif _oh2_pin is not None:
                            cand.items["Offhand2"] = _oh2_pin
                    elif "Offhand2" in state.items:
                        cand.items["Offhand2"] = state.items["Offhand2"]
            else:
                _w1_cls_ev = _item_weapon_class(cand.items.get("Weapon1"))
                _w1_is_oro_ev = (
                    cand.items.get("Weapon1") is not None and cand.items["Weapon1"].name == "Oro's Sacrifice"
                )
                if (
                    boss_2h_base_gb is not None
                    and "Weapon2" not in cand.items
                    and (
                        (strict_boss_2h and _w1_cls_ev not in boss_req_cls_gb)
                        or (
                            _w1_is_oro_ev
                            and (
                                "Weapon2" in state.items
                                or any(eq.enabled and eq.role == "boss" and 2 in eq.weapon_sets for eq in state.skills)
                            )
                        )
                    )
                ):
                    if "Weapon2" in state.items and _item_weapon_class(state.items["Weapon2"]) in boss_req_cls_gb:
                        cand.items["Weapon2"] = state.items["Weapon2"]
                    else:
                        cand.items["Weapon2"] = _build_stage_rare_item(
                            "Weapon2",
                            boss_2h_base_gb,
                            stage,
                            arch,
                            augments=_carry_or_fill_rare_augments(
                                "Weapon2", cat.get_base_def(boss_2h_base_gb), None, stage
                            ),
                            weapon_style="phys_crit",
                            ci_es_mode=ci_es_mode,
                            es_hybrid_mode=es_hyb,
                        )
                    _w2_dec_cls = _item_weapon_class(cand.items.get("Weapon2"))
                    _oh2_dec_cls = _item_weapon_class(cand.items.get("Offhand2"))
                    if _w2_dec_cls in _TWO_HAND_WEAPON_CLASSES and not (
                        _w2_dec_cls == "Bows" and _oh2_dec_cls == "Quivers"
                    ):
                        cand.items.pop("Offhand2", None)
            has_osin = any(it.name == "Original Sin" for it in cand.items.values())
            _w1_c = cand.items.get("Weapon1")
            _is_ele_dom = w_style in ("tri_ele_crit", "ele_as_crit") or (
                _w1_c is not None
                and float(_w1_c.computed_local.get("edps", 0.0) or 0.0)
                > float(_w1_c.computed_local.get("pdps", 0.0) or 0.0)
            )
            if w_style in ("tri_ele_crit", "ele_as_crit"):
                cand = _adapt_tri_ele_supports(cand, has_osin)
            cand = (
                _repair_late_resistances(
                    cand,
                    arch,
                    es_hybrid_mode=es_hyb,
                    allow_chaos_mana_leech=(has_osin or ("25781" in cand.asc_nodes)),
                )
                if stage.require_ele_res_cap
                else cand
            )
            cand.travel_map = _plan_travel_map_for_state(
                cand,
                prev_travel_map=prev_travel_map,
                lock_prev_travel=(stage.max_respec_from_prev == 0),
                max_travel_flips=max_flips,
                attr_safety_margin=config.attr_safety_margin,
            )
            rc = sim.evaluate_build_state(cand)
            if stage.tier in ("late", "chase") and any("attributes (" in v for v in rc.violations):
                _allow_ml_attr = (not _is_ele_dom) or has_osin or ("25781" in cand.asc_nodes)
                swapped = 0
                for r_sl in ("Amulet1", "Helm1", "Ring1", "Ring2", "Belt1", "Boots1", "Gloves1"):
                    if swapped >= 3 or not any("attributes (" in v for v in rc.violations):
                        break
                    cur_it = cand.items.get(r_sl)
                    if cur_it is None or cur_it.rarity != "Rare":
                        continue
                    rs_a, rd_a, ri_a = _calc_required_attrs(cand)
                    cs_a, cd_a, ci_a = _min_ws_attrs(rc)
                    def_tags = [
                        tag
                        for tag, df in sorted(
                            (("int", ri_a - ci_a), ("dex", rd_a - cd_a), ("str", rs_a - cs_a)),
                            key=lambda kv: -kv[1],
                        )
                        if df > 0
                    ]
                    if not def_tags:
                        break
                    if r_sl == "Amulet1":
                        stags = tuple(dict.fromkeys(("all_attr", *def_tags[:1], "all_ele_res")))
                    elif r_sl == "Helm1":
                        try:
                            h_bd = cat.get_base_def(cur_it.base_name)
                            compat = [
                                a
                                for a, ok in (
                                    ("str", h_bd.base_armour > 0),
                                    ("dex", h_bd.base_evasion > 0),
                                    ("int", h_bd.base_es > 0),
                                )
                                if ok
                            ]
                        except KeyError:
                            compat = []
                        h_defs = [t for t in def_tags if not compat or t in compat]
                        if not h_defs:
                            continue
                        stags = tuple(dict.fromkeys((*h_defs[:2], "cold_res")))
                    elif r_sl == "Ring1" and a_kw["need_mana_leech"] and _allow_ml_attr:
                        stags = tuple(dict.fromkeys(("all_ele_res", "mana_leech", def_tags[0])))
                    elif r_sl in ("Ring1", "Ring2"):
                        stags = tuple(dict.fromkeys(("all_ele_res", def_tags[0], "mana_regen")))
                    elif r_sl == "Gloves1":
                        stags = tuple(dict.fromkeys(("attack_speed", def_tags[0], "crit_chance")))
                    else:
                        stags = tuple(dict.fromkeys((def_tags[0], "fire_res", "cold_res")))
                    cand_at = copy.copy(cand)
                    cand_at.items = dict(cand.items)
                    cand_at.items[r_sl] = _build_stage_rare_item(
                        r_sl,
                        cur_it.base_name,
                        stage,
                        arch,
                        augments=tuple(cur_it.augments),
                        suffix_tags=stags,
                        anoint_node=cur_it.anoint_node,
                        anoint_name=cur_it.anoint_name,
                        weapon_style=w_style,
                        ci_es_mode=ci_es_mode,
                        es_hybrid_mode=es_hyb,
                        allow_chaos_mana_leech=(has_osin or ("25781" in cand.asc_nodes)),
                    )
                    cand_at = (
                        _repair_late_resistances(
                            cand_at,
                            arch,
                            es_hybrid_mode=es_hyb,
                            allow_chaos_mana_leech=(has_osin or ("25781" in cand.asc_nodes)),
                        )
                        if stage.require_ele_res_cap
                        else cand_at
                    )
                    cand_at.travel_map = _plan_travel_map_for_state(
                        cand_at,
                        prev_travel_map=prev_travel_map,
                        lock_prev_travel=(stage.max_respec_from_prev == 0),
                        max_travel_flips=max_flips,
                        attr_safety_margin=config.attr_safety_margin,
                    )
                    rc_at = sim.evaluate_build_state(cand_at)
                    if (
                        rc_at.legal
                        or len(rc_at.violations) < len(rc.violations)
                        or (
                            len(rc_at.violations) <= len(rc.violations)
                            and _hard_attr_deficit(cand_at, rc_at) < _hard_attr_deficit(cand, rc)
                        )
                    ):
                        cand, rc = cand_at, rc_at
                        swapped += 1
            elif _gen_attr_bud > 0 and any("attributes (" in v for v in rc.violations):
                rs_a, rd_a, ri_a = _calc_required_attrs(cand)
                cs_a, cd_a, ci_a = _min_ws_attrs(rc)
                buf_g = _attr_margin_buffer(stage)
                for tgt_g in ((rs_a + buf_g, rd_a + buf_g, ri_a + buf_g), (rs_a + 1, rd_a + 1, ri_a + 1)):
                    cand_at = _allocate_generic_rare_attr_suffixes(
                        cand,
                        chosen_arch=arch,
                        target_attrs=tgt_g,
                        cur_attrs=(cs_a, cd_a, ci_a),
                    )
                    if cand_at is None:
                        continue
                    rc_dir = sim.evaluate_build_state(cand_at)
                    cand_tm = copy.copy(cand_at)
                    cand_tm.travel_map = _plan_travel_map_for_state(
                        cand_tm,
                        prev_travel_map=prev_travel_map,
                        lock_prev_travel=(stage.max_respec_from_prev == 0),
                        max_travel_flips=max_flips,
                        attr_safety_margin=config.attr_safety_margin,
                    )
                    rc_tm = sim.evaluate_build_state(cand_tm)
                    if (rc_tm.legal and not rc_dir.legal) or (
                        rc_tm.legal == rc_dir.legal
                        and (
                            len(rc_tm.violations) < len(rc_dir.violations)
                            or (len(rc_tm.violations) == len(rc_dir.violations) and rc_tm.objective > rc_dir.objective)
                        )
                    ):
                        cand_at, rc_at = cand_tm, rc_tm
                    else:
                        rc_at = rc_dir
                    if rc_at.legal or len(rc_at.violations) < len(rc.violations):
                        cand, rc = cand_at, rc_at
                    if not any("attributes (" in v for v in rc.violations):
                        break
            if any("attributes (" in v for v in rc.violations):
                cs, cd, ci = _min_ws_attrs(rc)
                cf = _fit_gem_levels_to_attrs(cand, cur_s=cs, cur_d=cd, cur_i=ci)
                if cf is not cand and len((rf := sim.evaluate_build_state(cf)).violations) < len(rc.violations):
                    cand, rc = cf, rf
            _has_chaos_dmg = (
                has_osin
                or bool(rc.ws2_stats.ele_to_chaos_100)
                or (rc.boss_hit_sample is not None and float(rc.boss_hit_sample.post_chaos) > 1.0)
            )
            if (
                stage.asc_pts > 0
                and cand.ascendancy_id
                and _has_chaos_dmg
                and any("mana unsustainable" in v for v in rc.violations)
                and "25781" not in cand.asc_nodes
            ):
                sap_subs = [s for s in _ascendancy_subtrees(cand.ascendancy_id, int(stage.asc_pts)) if "25781" in s]
                sap_sub = (
                    next((s for s in sap_subs if {"25781", "50098", "52395", "34817"}.issubset(s)), None)
                    or next((s for s in sap_subs if {"25781", "50098", "52395"}.issubset(s)), None)
                    or (sap_subs[0] if sap_subs else None)
                )
                if sap_sub is not None:
                    cand_sap = copy.copy(cand)
                    cand_sap.asc_nodes = sap_sub
                    if "52395" in sap_sub and "52395" not in cand_sap.asc_choices:
                        cand_sap.asc_choices = {
                            **cand_sap.asc_choices,
                            "Lucid Dreaming (52395)": "Effect 664",
                            "52395": 664,
                        }
                    sap_granted = _asc_node_granted_skills(sap_sub)
                    sap_sks = [
                        eq
                        for eq in cand_sap.skills
                        if (
                            (ow := cat.load_skill_spec(eq.name).ascendancy_owner) is None
                            and not eq.is_ascendancy_granted
                        )
                        or (ow == cand_sap.ascendancy_id and eq.name in sap_granted)
                    ]
                    sap_names = {eq.name for eq in sap_sks}
                    for g_name in sorted(sap_granted):
                        if g_name in sap_names:
                            continue
                        try:
                            g_sp = cat.load_skill_spec(g_name)
                        except (KeyError, ValueError, FileNotFoundError):
                            continue
                        if g_sp.reservation_spirit == 0 and g_sp.is_persistent and g_sp.req_lv_min <= stage.char_lv:
                            sap_sks.append(
                                sim.EquippedSkill(
                                    g_name,
                                    (),
                                    _max_gem_lv_for_stage(g_name, stage.char_lv),
                                    0,
                                    frozenset({1, 2}),
                                    "herald" if g_sp.is_herald else "spirit",
                                    True,
                                    True,
                                )
                            )
                            sap_names.add(g_name)
                    cand_sap.skills = tuple(sap_sks)
                    if (
                        max(
                            (
                                float(it.computed_global.get("phys_mana_leech", 0.0) or 0.0)
                                for it in cand_sap.items.values()
                            ),
                            default=0.0,
                        )
                        <= 0.0
                    ):
                        r_sl = next(
                            (
                                rs_
                                for rs_ in ("Ring1", "Ring2")
                                if rs_ in cand_sap.items and cand_sap.items[rs_].rarity == "Rare"
                            ),
                            None,
                        )
                        if r_sl is not None:
                            _r_cur = cand_sap.items[r_sl]
                            _keep_attr = next(
                                (
                                    at_k
                                    for at_k, at_v in (
                                        ("int", float(_r_cur.computed_global.get("int", 0.0) or 0.0)),
                                        ("dex", float(_r_cur.computed_global.get("dex", 0.0) or 0.0)),
                                        ("str", float(_r_cur.computed_global.get("str", 0.0) or 0.0)),
                                    )
                                    if at_v > 0.0
                                ),
                                "fire_res",
                            )
                            ml_ring = _build_stage_rare_item(
                                r_sl,
                                _r_cur.base_name,
                                stage,
                                arch,
                                suffix_tags=("all_ele_res", "mana_leech", _keep_attr),
                                weapon_style=w_style,
                                ci_es_mode=ci_es_mode,
                                es_hybrid_mode=es_hyb,
                                allow_chaos_mana_leech=True,
                            )
                            cand_sap.items = {**cand_sap.items, r_sl: ml_ring}
                            if stage.require_ele_res_cap:
                                cand_sap = _repair_late_resistances(
                                    cand_sap, arch, es_hybrid_mode=es_hyb, allow_chaos_mana_leech=True
                                )
                    cand_sap.travel_map = _plan_travel_map_for_state(
                        cand_sap,
                        prev_travel_map=prev_travel_map,
                        lock_prev_travel=(stage.max_respec_from_prev == 0),
                        max_travel_flips=max_flips,
                        attr_safety_margin=config.attr_safety_margin,
                    )
                    rc_sap = sim.evaluate_build_state(cand_sap)
                    if not dead_ascendancy_node_ids(sap_sub, cand_sap.skills, cand_sap.items) and (
                        rc_sap.legal or len(rc_sap.violations) < len(rc.violations)
                    ):
                        cand, rc = cand_sap, rc_sap
            # General mana co-repair for ANY build/weapon style: swap rare Ring/Amulet suffixes to live mana
            # suffixes (preserving any attribute suffix!) + re-plan travel_map so mana cliffs never kill upgrades!
            if stage.tier in ("late", "chase") and any("mana unsustainable" in v for v in rc.violations):
                _allow_ml_m = (not _is_ele_dom) or has_osin or ("25781" in cand.asc_nodes)
                for r_sl in ("Ring1", "Ring2", "Amulet1"):
                    if not any("mana unsustainable" in v for v in rc.violations):
                        break
                    cur_it = cand.items.get(r_sl)
                    if cur_it is None or cur_it.rarity != "Rare":
                        continue
                    _keep_at = next(
                        (
                            at_k
                            for at_k, at_v in (
                                ("all_attr", float(cur_it.computed_global.get("all_attr", 0.0) or 0.0)),
                                ("int", float(cur_it.computed_global.get("int", 0.0) or 0.0)),
                                ("dex", float(cur_it.computed_global.get("dex", 0.0) or 0.0)),
                                ("str", float(cur_it.computed_global.get("str", 0.0) or 0.0)),
                            )
                            if at_v > 0.0
                        ),
                        None,
                    )
                    if r_sl in ("Ring1", "Ring2"):
                        if _allow_ml_m:
                            m_tags = tuple(dict.fromkeys(("all_ele_res", "mana_leech", _keep_at or "mana_regen")))
                        else:
                            m_tags = tuple(
                                dict.fromkeys(
                                    ("all_ele_res", "mana_regen", _keep_at or ("int" if ci_es_mode else "fire_res"))
                                )
                            )
                    else:
                        m_tags = tuple(dict.fromkeys((_keep_at or "all_attr", "mana_regen", "all_ele_res")))
                    cand_m = copy.copy(cand)
                    cand_m.items = dict(cand.items)
                    cand_m.items[r_sl] = _build_stage_rare_item(
                        r_sl,
                        cur_it.base_name,
                        stage,
                        arch,
                        augments=tuple(cur_it.augments),
                        suffix_tags=m_tags,
                        anoint_node=cur_it.anoint_node,
                        anoint_name=cur_it.anoint_name,
                        weapon_style=w_style,
                        ci_es_mode=ci_es_mode,
                        es_hybrid_mode=es_hyb,
                        allow_chaos_mana_leech=(has_osin or ("25781" in cand.asc_nodes)),
                    )
                    cand_m = (
                        _repair_late_resistances(
                            cand_m,
                            arch,
                            es_hybrid_mode=es_hyb,
                            allow_chaos_mana_leech=(has_osin or ("25781" in cand.asc_nodes)),
                        )
                        if stage.require_ele_res_cap
                        else cand_m
                    )
                    cand_m.travel_map = _plan_travel_map_for_state(
                        cand_m,
                        prev_travel_map=prev_travel_map,
                        lock_prev_travel=(stage.max_respec_from_prev == 0),
                        max_travel_flips=max_flips,
                        attr_safety_margin=config.attr_safety_margin,
                    )
                    rc_m = sim.evaluate_build_state(cand_m)
                    if _hard_attr_deficit(cand_m, rc_m) <= _hard_attr_deficit(cand, rc) and (
                        rc_m.legal or len(rc_m.violations) < len(rc.violations)
                    ):
                        cand, rc = cand_m, rc_m
                if (
                    any("mana unsustainable" in v for v in rc.violations)
                    and "ManaFlask1" in cand.items
                    and cand.items["ManaFlask1"].rarity != "Unique"
                ):
                    for u_mf in cat.legal_uniques_for_stage("ManaFlask1", stage, spec):
                        if u_mf.name == "Lavianga's Spirits":
                            cand_mf = copy.copy(cand)
                            cand_mf.items = {**cand.items, "ManaFlask1": u_mf.builder(stage.tier)}
                            rc_mf = sim.evaluate_build_state(cand_mf)
                            if rc_mf.legal or len(rc_mf.violations) < len(rc.violations):
                                cand, rc = cand_mf, rc_mf
                            break
                if any("mana unsustainable" in v for v in rc.violations):
                    for _m_role, _m_ws, _m_keys in (
                        ("clear", 1, ("Clear mana unsustainable", "Expedition mana unsustainable")),
                        ("boss", 2, ("Boss mana unsustainable",)),
                    ):
                        if not any(mk in v for v in rc.violations for mk in _m_keys):
                            continue
                        _eq_m = sim._select_primary_skill(cand, _m_role, _m_ws)
                        if _eq_m is None or not _eq_m.supports:
                            continue
                        _legal_ms = sks.datamined_legal_supports(
                            _eq_m.name,
                            char_lv=stage.char_lv,
                            max_support_tier=stage.max_support_tier,
                            allow_lineage=False,
                            candidate_pool=("Efficiency II", "Efficiency I", "Inspiration"),
                        )
                        _fixed_m = False
                        for _ms_sup in ("Efficiency II", "Efficiency I", "Inspiration"):
                            if _ms_sup not in _legal_ms or _ms_sup in _eq_m.supports:
                                continue
                            _new_sups = (*_eq_m.supports[:-1], _ms_sup)
                            cand_ms = copy.copy(cand)
                            cand_ms.skills = tuple(
                                replace(e_x, supports=_new_sups) if e_x is _eq_m else e_x for e_x in cand.skills
                            )
                            rc_ms = sim.evaluate_build_state(cand_ms)
                            if rc_ms.legal or len(rc_ms.violations) < len(rc.violations):
                                cand, rc = cand_ms, rc_ms
                                _fixed_m = True
                                break
                        if _fixed_m and not any("mana unsustainable" in v for v in rc.violations):
                            break
            ehp_b = (ehp_bonus_weight * math.log(max(500.0, rc.pob_ehp_est))) if ehp_bonus_weight > 0.0 else 0.0
            soft_ehp = _soft_target_ehp_bonus(rc, stage)
            fun_pen = _fun_gate_penalty(rc, stage)
            fun_bonus = 0.0
            temp_only = (
                (not rc.legal)
                and bool(rc.violations)
                and all(("attributes (" in v or "mana unsustainable" in v) for v in rc.violations)
            )
            ok_bud_g, _tot_div_g, bd_g = _whole_build_cost_within_budget(cand, stage)
            bud_over_g = (
                max(0.0, float(_tot_div_g) - float(bd_g.budget_cap_div))
                if (not ok_bud_g and bd_g is not None and bd_g.budget_cap_div is not None)
                else 0.0
            )
            bud_pen = 0.0 if ok_bud_g else 5.0 * max(1, 0 if bd_g is None else len(bd_g.violations))
            bridge_ok, bridge_phi = _repairable_bridge_deficit(
                cand, rc, stage, budget_ok=ok_bud_g, budget_over_div=bud_over_g
            )
            niche_key = _classify_gear_niche(cand, arch, w_style)
            if temp_only and is_full and stage.tier in ("late", "chase") and ok_bud_g:
                rc_rel = (
                    sim.evaluate_build_state(cand, relax_attrs=True)
                    if any("attributes (" in v for v in rc.violations)
                    else rc
                )
                relaxed_obj = rc_rel.objective + ehp_b + soft_ehp + fun_bonus - fun_pen
                # Keep high-DPS/EHP temporary-attr/mana states alive in beam expansion (never slammed by -7.0 cliff!)
                # while keeping them strictly ranked below truly legal states of comparable score!
                obj = relaxed_obj - 0.65 * len(rc.violations)
                beam_hard_ok = True
            else:
                if bridge_ok and not rc.legal and any("attributes (" in v for v in rc.violations):
                    rc_rel_b = sim.evaluate_build_state(cand, relax_attrs=True)
                    relaxed_obj = rc_rel_b.objective + ehp_b + soft_ehp + fun_bonus - fun_pen
                else:
                    relaxed_obj = rc.objective + ehp_b + soft_ehp + fun_bonus - fun_pen
                obj = (
                    rc.objective
                    + ehp_b
                    + soft_ehp
                    + fun_bonus
                    - (0.0 if rc.legal else 5.0 * len(rc.violations))
                    - fun_pen
                    - bud_pen
                )
                beam_hard_ok = bool(rc.legal and ok_bud_g)
            met_fun = _fun_criteria_met(rc)
            passes_fun = min_fun <= 0 or met_fun >= min_fun
            exp_dps = float(getattr(rc.expedition, "dps", 0.0))
            if hasattr(rc, "expedition_clear_dps"):
                exp_dps = float(rc.expedition_clear_dps or exp_dps)
            return gs.EvaluatedState(
                state=cfg_d,
                objective=obj,
                hard_ok=beam_hard_ok,
                boss_dps=rc.boss.dps,
                clear_dps=rc.clear.dps,
                expedition_clear_dps=exp_dps,
                fun_score=_fun_score_of(rc),
                fun_criteria_count=met_fun,
                passes_fun_gate=bool(passes_fun),
                has_survival_headroom=_ehp_headroom_ok(rc, stage),
                diverse_bucket=niche_key,
                meta={
                    "build_state": cand,
                    "sim_res": rc,
                    "temp_only": temp_only,
                    "relaxed_obj": relaxed_obj,
                    "niche_key": niche_key,
                    "budget_ok": ok_bud_g,
                    "bridge_ok": bridge_ok,
                    "bridge_phi": bridge_phi,
                },
            )
        except (KeyError, ValueError, RuntimeError, TypeError):
            return None

    s0 = {k: v[0] for k, v in domains.items()}
    seeds = [s0, *({**s0, "archetype": a} for a in archs[1 : (3 if not is_full else len(archs))])]
    if is_full and stage.tier in ("late", "chase") and "weapon_style" in domains:
        ev_es_base = {**s0, "archetype": "ev_es"} if "ev_es" in archs else dict(s0)
        if "es_hybrid_mode" in domains and "ev_es" in archs:
            ev_es_base["es_hybrid_mode"] = True
        has_osin_dom = "u_Ring2" in domains and "Original Sin" in domains["u_Ring2"]
        dw_modes = [m for m in w_modes if isinstance(m, tuple) and m[1]]

        def _dw_crit_key(m: tuple[str, bool, str | None]) -> tuple[float, float, int]:
            b1 = cat.get_base_def(m[0])
            b2 = cat.get_base_def(m[2] or m[0])
            return (0.5 * (b1.base_crit + b2.base_crit), 0.5 * (b1.base_aps + b2.base_aps), 1 if m[2] is None else 0)

        top_crit_dw = max(dw_modes, key=_dw_crit_key) if dw_modes else None
        alt_dw = next((m for m in dw_modes if m[2] is not None and m[2] != m[0]), None)
        if "tri_ele_crit" in domains["weapon_style"]:
            for use_osin in (False, True) if has_osin_dom else (False,):
                for nml in (True, False) if "need_mana_leech" in domains else (True,):
                    if not use_osin and nml and "25781" not in state.asc_nodes:
                        continue
                    te_seed = {**ev_es_base, "weapon_style": "tri_ele_crit"}
                    if use_osin:
                        te_seed["u_Ring2"] = "Original Sin"
                    if "need_mana_leech" in domains:
                        te_seed["need_mana_leech"] = nml
                    if top_crit_dw is not None:
                        te_seed["weapon_mode"] = top_crit_dw
                    seeds.append(te_seed)
                    if ci_es_mode and "es" in archs:
                        seeds.append({**te_seed, "archetype": "es"})
                    if alt_dw is not None and (use_osin or not nml):
                        seeds.append({**te_seed, "weapon_mode": alt_dw})
        if stage.tier == "chase" and "u_Belt1" in domains and "Mageblood" in domains["u_Belt1"]:
            mb_cands = [
                b
                for b in (
                    "Mageblood",
                    _mageblood_legacy_key(("Diamond", "Diamond", "Quicksilver", "Bismuth")),
                    _mageblood_legacy_key(("Diamond", "Diamond", "Silver", "Bismuth")),
                    _mageblood_legacy_key(("Diamond", "Diamond", "Jade", "Bismuth")),
                )
                if b in domains["u_Belt1"]
            ]
            for ws_s in ("phys_crit", "phys_as_crit", "tri_ele_crit"):
                if ws_s not in domains["weapon_style"]:
                    continue
                for mb_b in mb_cands:
                    base_mb = ev_es_base if (ws_s == "tri_ele_crit" and "ev_es" in archs) else s0
                    mb_seed = {**base_mb, "weapon_style": ws_s, "u_Belt1": mb_b}
                    if ws_s == "tri_ele_crit":
                        if top_crit_dw is not None:
                            mb_seed["weapon_mode"] = top_crit_dw
                        if "need_mana_leech" in domains:
                            mb_seed["need_mana_leech"] = "25781" in state.asc_nodes
                        seeds.append(mb_seed)
                        if ci_es_mode and "es" in archs:
                            seeds.append({**mb_seed, "archetype": "es"})
                        if has_osin_dom:
                            osin_mb = {**mb_seed, "u_Ring2": "Original Sin"}
                            if "need_mana_leech" in domains:
                                osin_mb["need_mana_leech"] = True
                            seeds.append(osin_mb)
                            if ci_es_mode and "es" in archs:
                                seeds.append({**osin_mb, "archetype": "es"})
                            if alt_dw is not None:
                                seeds.append({**osin_mb, "weapon_mode": alt_dw})
                    else:
                        seeds.append(mb_seed)
                        if ci_es_mode and "es" in archs:
                            seeds.append({**mb_seed, "archetype": "es"})
    coupled = (
        [
            ("archetype", "u_BodyArmour1"),
            ("u_BodyArmour1", "u_Belt1"),
            ("u_Amulet1", "amulet_base"),
            ("u_Ring1", "u_Ring2"),
            ("u_Belt1", "need_life_leech"),
            ("weapon_mode", "weapon_style"),
            ("weapon_style", "rune_profile"),
            ("weapon_style", "u_Ring1"),
            ("weapon_style", "u_Ring2"),
            ("weapon_style", "u_ManaFlask1"),
            ("archetype", "weapon_style"),
            *(
                [("es_hybrid_mode", "weapon_mode"), ("es_hybrid_mode", "rune_profile")]
                if "es_hybrid_mode" in domains
                else []
            ),
        ]
        if (not stage.is_campaign and is_full)
        else []
    )
    beam_rounds_eff = (
        min(config.beam_rounds, 2)
        if (deadline is not None and (deadline - time.perf_counter()) < 25.0)
        else config.beam_rounds
    )
    bcfg = gs.GearBeamConfig(
        beam_rounds_eff,
        1 if not is_full else 4,
        1 if not is_full else 2,
        1,
        0 if not is_full else 1,
        0 if not is_full else 2,
        4 if not is_full else 12,
        4 if not is_full else 16,
    )
    if deadline is not None and is_full and time.perf_counter() < deadline:
        rem_gb = max(0.5, deadline - time.perf_counter())
        beam_dl = min(
            deadline,
            time.perf_counter() + (min(12.0, rem_gb * 0.35) if stage.tier in ("late", "chase") else rem_gb * 0.35),
        )
    else:
        beam_dl = deadline
    with _ForkBatch(_eval_one, config.max_workers, min_batch=16) as fb:

        def _eval_batch(cfgs: list[dict[str, Any]]) -> list[gs.EvaluatedState | None]:
            if beam_dl is not None and time.perf_counter() >= beam_dl:
                return [None for _ in cfgs]
            return fb.map([(c,) for c in cfgs], deadline=beam_dl)

        def _apply_gear_mut(base: dict[str, Any], delta: Mapping[str, Any]) -> dict[str, Any] | None:
            nxt = dict(base)
            nxt.update(delta)
            r1_u, r2_u = nxt.get("u_Ring1"), nxt.get("u_Ring2")
            if r1_u is not None and r1_u == r2_u:
                return None
            return nxt

        bres = gs.search_orthogonal_beam(
            seeds, domains, _eval_batch, coupled_pairs=coupled, apply_mutation_fn=_apply_gear_mut, config=bcfg
        )

    inc_res = sim.evaluate_build_state(state)
    inc_arch = archs[0]

    # MAP-Elites NicheKey archive (strict eps=0.0 legal & within-budget elites per niche)
    # + FI-2Pop infeasible_bridge archive (high-objective near-legal candidates queued for coupled repair).
    niche_archive: dict[NicheKey, tuple[sim.BuildState, sim.SimResult, str, float, bool]] = {}
    infeasible_bridge: dict[tuple[NicheKey, tuple[str, ...]], tuple[float, gs.EvaluatedState]] = {}
    phi_max_bridge = 6.0 if stage.tier in ("late", "chase") else 3.5

    for ev in bres.all_evaluated:
        ev_st: sim.BuildState = ev.meta["build_state"]
        ev_res: sim.SimResult = ev.meta["sim_res"]
        ev_arch = str(ev.state["archetype"])
        ev_nk: NicheKey = ev.meta.get("niche_key") or _classify_gear_niche(
            ev_st, ev_arch, str(ev.state.get("weapon_style") or "phys_crit")
        )
        ev_bud_ok = bool(ev.meta.get("budget_ok", True))
        if ev_res.legal and ev_bud_ok:
            prev_n = niche_archive.get(ev_nk)
            if prev_n is None or (ev.passes_fun_gate, ev.objective, ev.boss_dps) > (
                prev_n[4],
                prev_n[3],
                prev_n[1].boss.dps,
            ):
                niche_archive[ev_nk] = (ev_st, ev_res, ev_arch, float(ev.objective), bool(ev.passes_fun_gate))
        elif ev.meta.get("bridge_ok") and 0.0 < float(ev.meta.get("bridge_phi", 999.0)) <= phi_max_bridge:
            u_sig = tuple(sorted(it.name for it in ev_st.items.values() if it.rarity == "Unique"))
            b_key = (ev_nk, u_sig)
            b_rank = float(ev.meta.get("relaxed_obj", ev.objective)) - 0.25 * float(ev.meta.get("bridge_phi", 0.0))
            prev_b = infeasible_bridge.get(b_key)
            if prev_b is None or b_rank > prev_b[0]:
                infeasible_bridge[b_key] = (b_rank, ev)

    # Strict eps=0.0 legal winner before bridge repair.
    pool_sel = (
        [e for e in bres.all_evaluated if e.meta["sim_res"].legal and e.meta.get("budget_ok", True)]
        or [e for e in bres.all_evaluated if e.meta["sim_res"].legal]
        or [e for e in bres.all_evaluated if e.hard_ok]
        or list(bres.all_evaluated)
    )
    if min_fun > 0:
        fun_ok = [e for e in pool_sel if e.passes_fun_gate]
        if fun_ok:
            pool_sel = fun_ok
    win = max(pool_sel, key=lambda e: (e.objective, e.boss_dps), default=None)
    if win is None:
        if config.mode == "full" and stage.tier in ("late", "chase"):
            best_st_g, best_res_g, best_arch_g = state, inc_res, inc_arch
        else:
            return (
                (state, inc_res, inc_arch, [(state, inc_res, inc_arch)]) if return_pool else (state, inc_res, inc_arch)
            )
    else:
        best_st_g, best_res_g, best_arch_g = win.meta["build_state"], win.meta["sim_res"], str(win.state["archetype"])

    # FI-2Pop coupled repair on top infeasible_bridge elites before strict eps=0.0 selection!
    if infeasible_bridge and (deadline is None or time.perf_counter() < deadline):
        bridge_ranked = sorted(infeasible_bridge.values(), key=lambda kv: -kv[0])
        bridge_cap = 4 if is_full else 2
        for _b_sc, b_ev in bridge_ranked[:bridge_cap]:
            if deadline is not None and time.perf_counter() >= deadline:
                break
            # Skip bridges whose relaxed ceiling cannot realistically challenge current legal winner.
            if best_res_g.legal and float(b_ev.meta.get("relaxed_obj", -1e9)) < float(best_res_g.objective) - 0.15:
                continue
            b_st_in: sim.BuildState = b_ev.meta["build_state"]
            b_res_in: sim.SimResult = b_ev.meta["sim_res"]
            b_arch_in = str(b_ev.state["archetype"])
            rep_st, rep_res = _repair_bridge_candidate(
                b_st_in,
                b_res_in,
                b_arch_in,
                config,
                prev_travel_map=prev_travel_map,
                max_flips=max_flips,
                deadline=deadline,
            )
            rep_bud_ok, _, _ = _whole_build_cost_within_budget(rep_st, stage)
            if not (rep_res.legal and rep_bud_ok):
                continue
            rep_nk = _classify_gear_niche(rep_st, b_arch_in, str(b_ev.state.get("weapon_style") or "phys_crit"))
            rep_ehp_b = (
                (ehp_bonus_weight * math.log(max(500.0, rep_res.pob_ehp_est))) if ehp_bonus_weight > 0.0 else 0.0
            )
            rep_obj = (
                rep_res.objective
                + rep_ehp_b
                + _soft_target_ehp_bonus(rep_res, stage)
                - _fun_gate_penalty(rep_res, stage)
            )
            rep_fun_ok = min_fun <= 0 or _fun_criteria_met(rep_res) >= min_fun
            prev_n = niche_archive.get(rep_nk)
            if prev_n is None or (rep_fun_ok, rep_obj, rep_res.boss.dps) > (
                prev_n[4],
                prev_n[3],
                prev_n[1].boss.dps,
            ):
                niche_archive[rep_nk] = (rep_st, rep_res, b_arch_in, float(rep_obj), bool(rep_fun_ok))
            if (not best_res_g.legal) or (
                _is_strictly_better(rep_res, best_res_g, tol=1e-6, min_fun=min_fun)
                and (min_fun <= 0 or rep_fun_ok or not _fun_gate_ok(best_res_g, min_fun))
            ):
                best_st_g, best_res_g, best_arch_g = rep_st, rep_res, b_arch_in

    if (
        ehp_bonus_weight <= 0.0
        and _is_strictly_better(inc_res, best_res_g, tol=1e-6, min_fun=min_fun)
        and (min_fun <= 0 or _fun_gate_ok(inc_res, min_fun) or not _fun_gate_ok(best_res_g, min_fun))
    ):
        best_st_g, best_res_g, best_arch_g = state, inc_res, inc_arch
    eff_pinned = frozenset(pinned_slots) | (frozenset({"Weapon1"}) if pin_weapon1 is not None else frozenset())
    _free_dl = deadline
    if config.mode == "full" and stage.tier in ("late", "chase") and _free_dl is not None:
        _min_free_s = 36.0 if stage.tier == "chase" else 22.0
        _free_dl = max(float(_free_dl), time.perf_counter() + _min_free_s)
    best_st_g, best_res_g = _run_universal_free_gear_search(
        best_st_g,
        best_res_g,
        config,
        prev_travel_map=prev_travel_map,
        deadline=_free_dl,
        ehp_bonus_weight=ehp_bonus_weight,
        prev_result=prev_result,
        pinned_slots=eff_pinned,
        exclude_weapon1_uniques=exclude_weapon1_uniques,
    )
    if return_pool:
        # Preserve MAP-Elites diversity: include one legal elite per NicheKey plus top EHP specialists.
        pool_out: list[tuple[sim.BuildState, sim.SimResult, str]] = []
        seen_pool_sigs: set[int] = set()

        def _push_pool(st_p: sim.BuildState, res_p: sim.SimResult, arch_p: str) -> None:
            sig_p = id(st_p)
            if sig_p not in seen_pool_sigs:
                seen_pool_sigs.add(sig_p)
                pool_out.append((st_p, res_p, arch_p))

        if inc_res.legal:
            _push_pool(state, inc_res, inc_arch)
        for _nk, (n_st, n_res, n_arch, _n_obj, _n_fun) in sorted(
            niche_archive.items(),
            key=lambda kv: (kv[1][4], kv[1][3], kv[1][1].pob_ehp_est),
            reverse=True,
        )[:12]:
            _push_pool(n_st, n_res, n_arch)
        ranked = sorted(
            bres.all_evaluated,
            key=lambda x: (
                bool(x.meta["sim_res"].legal),
                x.passes_fun_gate if min_fun > 0 else True,
                x.meta["sim_res"].pob_ehp_est,
                x.objective,
            ),
            reverse=True,
        )[:16]
        for e in ranked:
            if len(pool_out) >= 20:
                break
            _push_pool(e.meta["build_state"], e.meta["sim_res"], str(e.state["archetype"]))
        # Also include top temporary-attr/mana high-DPS/EHP candidates so post-gear tree/ascendancy can legalize them!
        temp_top = sorted(
            (
                e
                for e in bres.all_evaluated
                if e.meta.get("temp_only") and float(e.meta.get("relaxed_obj", -1e9)) > best_res_g.objective + 0.05
            ),
            key=lambda x: -float(x.meta.get("relaxed_obj", -1e9)),
        )[:3]
        for te in temp_top:
            _push_pool(te.meta["build_state"], te.meta["sim_res"], str(te.state["archetype"]))
        return best_st_g, best_res_g, best_arch_g, pool_out
    return best_st_g, best_res_g, best_arch_g


# 4. Ascendancy, Active Skills, Spirit & Persistent Supports, Secondary Supports
# ===========================================================================


def _optimize_ascendancy(
    state: sim.BuildState,
    config: OptimizerConfig,
    *,
    prev_result: UnifiedStageResult | None = None,
    deadline: float | None = None,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Search ALL legal ascendancies in ``spec.allowed_ascendancies``, paid ``asc_pts`` subtrees & variants."""
    stage = state.stage
    if stage.asc_pts <= 0 or not state.spec.allowed_ascendancies:
        st0 = copy.copy(state)
        st0.ascendancy_id, st0.asc_nodes, st0.asc_choices = "", (), {}
        return st0, sim.evaluate_build_state(st0)

    is_full = config.mode == "full"
    lock_prev = bool(prev_result is not None and stage.max_respec_from_prev == 0)
    prev_aid, prev_an = (
        (prev_result.state.ascendancy_id, set(prev_result.state.asc_nodes)) if prev_result else ("", set())
    )
    max_r = stage.max_respec_from_prev if prev_result else None
    # Lock chosen ascendancy class only when respec budget forbids a full class switch.
    lock_class = bool(
        prev_aid
        and prev_aid in state.spec.allowed_ascendancies
        and (lock_prev or (max_r is not None and len(prev_an) > int(max_r)))
    )
    cand_aids = (prev_aid,) if lock_class else state.spec.allowed_ascendancies
    masteries = _manifold_weapon_masteries()
    prev_tm = prev_result.state.travel_map if prev_result else state.travel_map
    min_fun = int(getattr(stage, "min_fun_criteria", 0) or 0)
    max_pts = int(stage.asc_pts)

    # Build the full candidate list per ascendancy (subtrees x variant-effect choices x Threads of Chaos element).
    by_aid: dict[str, list[sim.BuildState]] = {}
    seen_sig: set[tuple[Any, ...]] = set()
    for asc_id in cand_aids:
        subs = list(_ascendancy_subtrees(asc_id, max_pts))
        if lock_prev and prev_an and asc_id == prev_aid:
            subs = [x for x in subs if prev_an.issubset(set(x))]
            if not subs:
                subs = [tuple(_sorted_nodes(prev_an))]
        elif max_r is not None and prev_an:
            subs = [
                x
                for x in subs
                if (max(len(prev_an) if (prev_aid and asc_id != prev_aid) else len(prev_an - set(x)), 0)) <= int(max_r)
            ]
            if not subs and asc_id == prev_aid:
                subs = [tuple(_sorted_nodes(prev_an))]
        kept_sub_cnt = 0
        for an in subs:
            if _paid_asc_count(an) > max_pts:
                continue
            an_kept = False
            variant_states = _asc_variant_states(an, max_states=12 if is_full else 4)
            toc_elems = ("cold",) if (not is_full or sim.NODE_THREADS_OF_CHAOS not in an) else ("cold", "fire", "light")
            for effects, var_choices in variant_states:
                granted = _asc_node_granted_skills(an, effects)
                for toc_el in toc_elems:
                    base_ch: dict[str, Any] = {}
                    if sim.NODE_THREADS_OF_CHAOS in an:
                        base_ch["threads_of_chaos_element"] = toc_el
                    if sim.NODE_MANIFOLD_MASTER in an and masteries:
                        dm = sim.NODE_MASTERY_CONVICTION if sim.NODE_MASTERY_CONVICTION in masteries else masteries[0]
                        base_ch.update(
                            {
                                "ws1_mastery": dm,
                                "ws2_mastery": dm,
                                "ws3_mastery": "32805" if "32805" in masteries else dm,
                            }
                        )
                    ch = {**base_ch, **var_choices}
                    cand = copy.copy(state)
                    cand.ascendancy_id, cand.asc_nodes = asc_id, an
                    cand.asc_choices = ch
                    kept_sks = [
                        eq
                        for eq in state.skills
                        if (ow := cat.load_skill_spec(eq.name).ascendancy_owner) is None
                        or (ow == asc_id and eq.name in granted)
                    ]
                    kept_names = {eq.name for eq in kept_sks}
                    for g_name in sorted(granted):
                        if g_name in kept_names:
                            continue
                        try:
                            g_sp = cat.load_skill_spec(g_name)
                        except (KeyError, ValueError, FileNotFoundError):
                            continue
                        if g_sp.reservation_spirit == 0 and g_sp.is_persistent and g_sp.req_lv_min <= stage.char_lv:
                            kept_sks.append(
                                sim.EquippedSkill(
                                    g_name,
                                    (),
                                    _max_gem_lv_for_stage(g_name, stage.char_lv),
                                    0,
                                    frozenset({1, 2}),
                                    "spirit",
                                    True,
                                    True,
                                )
                            )
                            kept_names.add(g_name)
                    cand.skills = tuple(kept_sks)
                    if dead_ascendancy_node_ids(an, cand.skills, cand.items):
                        continue
                    cand.travel_map = _plan_travel_map_for_state(
                        cand,
                        lock_prev_travel=lock_prev,
                        prev_travel_map=prev_tm,
                        attr_safety_margin=config.attr_safety_margin,
                    )
                    sig = (
                        asc_id,
                        an,
                        tuple(sorted((str(k), repr(v)) for k, v in ch.items())),
                        tuple((eq.name, eq.gem_lv) for eq in cand.skills),
                    )
                    if sig in seen_sig:
                        continue
                    seen_sig.add(sig)
                    by_aid.setdefault(asc_id, []).append(cand)
                    an_kept = True
                    if (
                        "25781" in an
                        and stage.tier in ("late", "chase")
                        and any(it.name == "Original Sin" for it in cand.items.values())
                    ):
                        r_slot = next(
                            (
                                rs_
                                for rs_ in ("Ring1", "Ring2")
                                if rs_ in cand.items
                                and cand.items[rs_].rarity == "Rare"
                                and float(cand.items[rs_].computed_global.get("phys_mana_leech", 0.0) or 0.0) <= 0.0
                            ),
                            None,
                        )
                        if r_slot is not None:
                            ml_ring = _build_stage_rare_item(
                                r_slot,
                                cand.items[r_slot].base_name,
                                stage,
                                state.spec.default_armour_archetypes[0],
                                suffix_tags=("all_ele_res", "mana_leech", "fire_res"),
                                ci_es_mode=(sim.KS_CHAOS_INOCULATION in set(cand.shared_nodes)),
                                allow_chaos_mana_leech=True,
                            )
                            ml_cand = copy.copy(cand)
                            ml_cand.items = {**cand.items, r_slot: ml_ring}
                            by_aid.setdefault(asc_id, []).append(ml_cand)
            if an_kept:
                kept_sub_cnt += 1
                if not is_full and kept_sub_cnt >= 8:
                    break

    aid_order: list[str] = (
        [state.ascendancy_id, *(a for a in cand_aids if a != state.ascendancy_id)]
        if state.ascendancy_id in cand_aids
        else list(cand_aids)
    )
    cand_states: list[sim.BuildState] = [
        c for row in itertools.zip_longest(*(by_aid.get(a, ()) for a in aid_order)) for c in row if c is not None
    ]

    _asc_sp_cfg = replace(config, max_workers=1)

    def _eval_asc(cand: sim.BuildState) -> tuple[sim.BuildState, sim.SimResult]:
        r = sim.evaluate_build_state(cand)
        if not (r.spirit_ledger.is_legal and r.spirit_ws2.is_legal):
            cand, r = _optimize_spirit_and_persistent_supports(cand, _asc_sp_cfg)
        return cand, r

    init_res = sim.evaluate_build_state(state)
    best_st: sim.BuildState | None = None
    best_res: sim.SimResult | None = None
    if (
        state.ascendancy_id in cand_aids
        and _paid_asc_count(state.asc_nodes) == max_pts
        and not dead_ascendancy_node_ids(state.asc_nodes, state.skills, state.items)
    ):
        best_st, best_res = state, init_res
    if cand_states:
        with _ForkBatch(_eval_asc, config.max_workers, min_batch=2) as fb:
            if deadline is not None and time.perf_counter() >= deadline:
                outs: list[Any] = [None] * min(len(cand_states), 8)
                eval_cands = cand_states[: len(outs)]
            else:
                eval_cands = cand_states
                outs = fb.map([(c,) for c in eval_cands], deadline=deadline)
            for out in outs:
                if out is None:
                    continue
                c_st, c_res = out
                if dead_ascendancy_node_ids(c_st.asc_nodes, c_st.skills, c_st.items):
                    continue
                if best_res is None or _is_strictly_better(c_res, best_res, tol=1e-7, min_fun=min_fun):
                    best_st, best_res = c_st, c_res
    if best_st is None or best_res is None:
        return state, init_res
    if (
        init_res.legal
        and not best_res.legal
        and state.ascendancy_id in cand_aids
        and not dead_ascendancy_node_ids(state.asc_nodes, state.skills, state.items)
    ):
        return state, init_res

    if sim.NODE_MANIFOLD_MASTER in {str(n) for n in best_st.asc_nodes} and masteries:
        has_emp = any(eq.enabled and cat.load_skill_spec(eq.name).is_warcry for eq in best_st.skills)
        ws_ks = ("ws1_mastery", "ws2_mastery", "ws3_mastery") if is_full else ("ws1_mastery", "ws2_mastery")
        m_cands: list[sim.BuildState] = []
        for wk in ws_ks:
            for m_nid in masteries:
                if (m_nid == sim.NODE_MASTERY_MALICE and not has_emp) or best_st.asc_choices.get(wk) == m_nid:
                    continue
                cand = copy.copy(best_st)
                cand.asc_choices = {**best_st.asc_choices, wk: m_nid}
                m_cands.append(cand)
        if m_cands:
            with _ForkBatch(lambda cand: sim.evaluate_build_state(cand), config.max_workers, min_batch=24) as mfb:
                m_outs = mfb.map([(c,) for c in m_cands], deadline=deadline)
            for cand, r in zip(m_cands, m_outs, strict=True):
                if r is not None and _is_strictly_better(r, best_res, tol=1e-7, min_fun=min_fun):
                    best_st, best_res = cand, r
    return best_st, best_res


def _optimize_active_skills(
    state: sim.BuildState,
    config: OptimizerConfig,
    *,
    prev_skills: Sequence[sim.EquippedSkill] = (),
    locked_nodes: frozenset[str] = frozenset(),
) -> tuple[sim.BuildState, sim.SimResult]:
    """Discover optimal Boss/Clear primary attacks, synergies, and 0-Spirit utility/mobility skills."""
    stage, stg = state.stage, state.stage
    eligible = _eligible_stage_skills(state.spec, stage, state.ascendancy_id, state.asc_nodes, items=state.items)
    allowed_clr = tuple(getattr(stage, "allowed_clear_skills", ()) or ())
    banned_clr = tuple(getattr(stage, "banned_clear_skills", ()) or ())
    allowed_boss = tuple(getattr(stage, "allowed_boss_skills", ()) or ())
    banned_boss = tuple(getattr(stage, "banned_boss_skills", ()) or ())

    def _is_legal_clear_skill(sk_x: cat.SkillSpec) -> bool:
        return (not allowed_clr or sk_x.name in allowed_clr) and (sk_x.name not in banned_clr)

    def _is_legal_boss_skill(sk_x: cat.SkillSpec) -> bool:
        return (not allowed_boss or sk_x.name in allowed_boss) and (sk_x.name not in banned_boss)

    eq_weap_classes: tuple[str, ...] = tuple(
        cls for sl in ("Weapon1", "Offhand1", "Weapon2", "Offhand2") if (cls := _item_weapon_class(state.items.get(sl)))
    )
    _intrinsic_frenzy_gen = any(it.name in ("Valako's Roar", "Oro's Sacrifice") for it in state.items.values()) or (
        sim.NODE_DEFENSIVE_STYLES in {str(n) for n in state.asc_nodes}
        and sim._extract_node_id_choice(
            state.asc_choices.get(sim.NODE_DEFENSIVE_STYLES)
            or state.asc_choices.get(f"Defensive Styles ({sim.NODE_DEFENSIVE_STYLES})")
        )
        == "25284"
    )
    _frenzy_gen_order = ("Sniper's Mark", "Rending Dash", "Cull The Weak")
    frenzy_gen_skills: list[cat.SkillSpec] = []
    for _fg_name in _frenzy_gen_order:
        _fg_sk = next((s for s in eligible if s.name == _fg_name), None)
        if _fg_sk is None or _fg_sk.reservation_spirit > 0 or _fg_sk.is_persistent:
            continue
        if _fg_sk.weapon_classes_required and (
            not eq_weap_classes or not cat.weapon_reqs_compatible(_fg_sk.weapon_classes_required, eq_weap_classes)
        ):
            continue
        frenzy_gen_skills.append(_fg_sk)
    _has_available_frenzy_gen = sim.has_frenzy_charge_generator(state) or bool(frenzy_gen_skills)
    _frenzy_gen_names_all = frozenset(("Sniper's Mark", "Combat Frenzy", "Cull The Weak", "Rending Dash"))

    min_fun = int(getattr(stage, "min_fun_criteria", 0) or 0)
    max_sups = max(0, stage.max_links - 1)

    _dead_locked_cache: dict[frozenset[str], int] = {}

    def _dead_locked_cnt(skills_t: Sequence[sim.EquippedSkill]) -> int:
        if not locked_nodes:
            return 0
        key = frozenset(e.name for e in skills_t if e.enabled)
        cnt = _dead_locked_cache.get(key)
        if cnt is None:
            cnt = len(locked_nodes & dead_archetype_node_ids(state.spec, skills_t, items=state.items))
            _dead_locked_cache[key] = cnt
        return cnt

    def _bar_better(c_st: sim.BuildState, c_res: sim.SimResult, b_st: sim.BuildState, b_res: sim.SimResult) -> bool:
        if c_res.legal != b_res.legal:
            return c_res.legal
        if locked_nodes:
            dc, db = _dead_locked_cnt(c_st.skills), _dead_locked_cnt(b_st.skills)
            if dc != db:
                return dc < db
        dac = len(dead_ascendancy_node_ids(c_st.asc_nodes, c_st.skills, c_st.items))
        dab = len(dead_ascendancy_node_ids(b_st.asc_nodes, b_st.skills, b_st.items))
        if dac != dab:
            return dac < dab
        return _is_strictly_better(c_res, b_res, min_fun=min_fun)

    def _is_prim(sk: cat.SkillSpec, spell: bool = False) -> bool:
        if sk.is_persistent:
            return False
        explicit_allowed = (sk.name in allowed_clr) or (sk.name in allowed_boss)
        if not explicit_allowed and (
            sk.is_herald
            or sk.is_warcry
            or sk.is_mark
            or sk.is_banner
            or sk.glory_cost > 0.0
            or sk.requires_impaled_target
            or sk.base_deals_no_damage
        ):
            return False
        if sk.is_travel and not (explicit_allowed or sk.special_flags.get("moves_while_using")):
            return False
        if sk.requires_frenzy_charges > 0 and not (explicit_allowed or _has_available_frenzy_gen):
            return False
        if spell:
            return sk.is_spell
        if not explicit_allowed and (
            not sk.is_attack or sk.special_flags.get("is_reactive_block") or sk.cooldown_s > 0.0 or sk.is_parry_opener
        ):
            return False
        return not sk.special_flags.get("requires_dual_wield") or (
            state.spec.dual_wield_allowed and "Offhand1" in state.items
        )

    atk_cands = [sk for sk in eligible if _is_prim(sk)] or [sk for sk in eligible if _is_prim(sk, True)]
    if not atk_cands:
        return state, sim.evaluate_build_state(state)

    keep_sp = tuple(
        eq
        for eq in state.skills
        if cat.load_skill_spec(eq.name).is_persistent or cat.load_skill_spec(eq.name).reservation_spirit > 0
    )
    sat_fs, sat_fd, sat_fi, sat_tpts = _satisfiable_attr_budget_detail(state)
    avs, avd, avi = sat_fs + sat_tpts, sat_fd + sat_tpts, sat_fi + sat_tpts
    sat_joint = (sat_fs, sat_fd, sat_fi, sat_tpts)

    def _mk(
        sk: cat.SkillSpec, role: sim.SkillRole, ws: frozenset[int], sups: tuple[str, ...] = ()
    ) -> sim.EquippedSkill:
        if sk.name == "Infernal Step":
            w1_oro = state.items.get("Weapon1") is not None and state.items["Weapon1"].name == "Oro's Sacrifice"
            w2_it = state.items.get("Weapon2")
            w2_oro = w2_it is not None and w2_it.name == "Oro's Sacrifice"
            if w2_it is not None and w1_oro and not w2_oro:
                ws = frozenset({1})
            elif not w1_oro and w2_oro:
                ws = frozenset({2})
            return sim.EquippedSkill(sk.name, sups[:max_sups], 13, _skill_quality(sk, stg), ws, role, True, False)
        lv = _max_attr_fitting_gem_lv(
            sk.name,
            stg,
            avs,
            avd,
            avi,
            is_ascendancy_granted=sk.ascendancy_owner is not None,
            allow_corrupt_21=(stg.tier == "chase" and role in ("boss", "clear")),
            joint_attr_budget=sat_joint,
        )
        return sim.EquippedSkill(
            sk.name, sups[:max_sups], lv, _skill_quality(sk, stg), ws, role, True, sk.ascendancy_owner is not None
        )

    def _eval_skills(skills: tuple[sim.EquippedSkill, ...]) -> tuple[float, dict[str, Any]] | None:
        cand = copy.copy(state)
        cand.skills = skills
        r = sim.evaluate_build_state(cand)
        val = r.objective - (0.0 if r.legal else 5.0 * len(r.violations)) - _fun_gate_penalty(r, stage)
        return (val, {"state": cand, "res": r})

    best_st, best_res = state, sim.evaluate_build_state(state)
    sup_cat_act = cat._support_catalog()
    act_bud_ok, act_bud_tot, act_bud_bd = _whole_build_cost_within_budget(best_st, stg)
    _act_cap_div = getattr(stg, "budget_cap_div", None)
    if _act_cap_div is None:
        _act_cap_div = rp.TIER_TOTAL_BUILD_DIV_CAP.get(str(getattr(stg, "tier", "") or ""))
    _rem_lin_budget_act: float | None = None
    if _act_cap_div is not None:
        _base_lin_div = float(getattr(act_bud_bd, "lineage_div", 0.0) or 0.0) if act_bud_bd is not None else 0.0
        _rem_lin_budget_act = max(0.0, float(_act_cap_div) - max(0.0, float(act_bud_tot) - _base_lin_div))

    def _adds_lineage_sup(base_skills: Sequence[sim.EquippedSkill], cand_skills: Sequence[sim.EquippedSkill]) -> bool:
        base_cnt: dict[str, int] = {}
        for eq_b in base_skills:
            if not eq_b.enabled:
                continue
            for sn_b in eq_b.supports:
                if _is_lineage_support(sup_cat_act, sn_b):
                    base_cnt[sn_b] = base_cnt.get(sn_b, 0) + 1
        cand_cnt: dict[str, int] = {}
        for eq_c in cand_skills:
            if not eq_c.enabled:
                continue
            for sn_c in eq_c.supports:
                if _is_lineage_support(sup_cat_act, sn_c):
                    cand_cnt[sn_c] = cand_cnt.get(sn_c, 0) + 1
        return any(cnt > base_cnt.get(sn_c, 0) for sn_c, cnt in cand_cnt.items())

    def _act_bud_allows(cand_st: sim.BuildState) -> tuple[bool, bool, float]:
        if not _adds_lineage_sup(best_st.skills, cand_st.skills):
            return True, act_bud_ok, act_bud_tot
        ok_a, tot_a, _ = _whole_build_cost_within_budget(cand_st, stg)
        return (ok_a or ((not act_bud_ok) and tot_a <= act_bud_tot + 1e-6)), ok_a, tot_a

    elig_names = {sk.name for sk in eligible}
    carried_non_sp: list[sim.EquippedSkill] = []
    if prev_skills:
        carried_non_sp = [
            replace(
                eq,
                supports=tuple(eq.supports[:max_sups]),
                gem_lv=(
                    13
                    if eq.name == "Infernal Step"
                    else max(
                        eq.gem_lv,
                        _max_gem_lv_for_stage(
                            eq.name,
                            stg.char_lv,
                            allow_corrupt_21=(stg.tier == "chase" and eq.role in ("boss", "clear")),
                        ),
                    )
                ),
                quality=_skill_quality(cat.load_skill_spec(eq.name), stg),
            )
            for eq in prev_skills
            if eq.enabled
            and eq.name in elig_names
            and not (cat.load_skill_spec(eq.name).is_persistent or cat.load_skill_spec(eq.name).reservation_spirit > 0)
        ]
        if carried_non_sp:
            c_prev = copy.copy(state)
            c_prev.skills = (*carried_non_sp, *keep_sp)
            prev_clr_eq = sim._select_primary_skill(c_prev, "clear", 1)
            prev_boss_eq = sim._select_primary_skill(c_prev, "boss", 2)
            prev_clr_ok = (not allowed_clr or (prev_clr_eq is not None and prev_clr_eq.name in allowed_clr)) and (
                not banned_clr or prev_clr_eq is None or prev_clr_eq.name not in banned_clr
            )
            prev_boss_ok = (not allowed_boss or (prev_boss_eq is not None and prev_boss_eq.name in allowed_boss)) and (
                not banned_boss or prev_boss_eq is None or prev_boss_eq.name not in banned_boss
            )
            if prev_clr_ok and prev_boss_ok:
                r_prev = sim.evaluate_build_state(c_prev)
                allow_p, ok_p, tot_p = _act_bud_allows(c_prev)
                if allow_p and _bar_better(c_prev, r_prev, best_st, best_res):
                    best_st, best_res = c_prev, r_prev
                    act_bud_ok, act_bud_tot = ok_p, tot_p

    prev_eq_by_name = {eq.name: eq for eq in carried_non_sp}
    _role_order = {"banner": 0, "warcry": 1, "mark": 2, "utility": 3}
    _util_seen: set[str] = set()
    _keep_util_list: list[sim.EquippedSkill] = []
    for eq in (*prev_skills, *state.skills):
        if not eq.enabled or eq.name in _util_seen or eq.name not in elig_names or eq.role in ("boss", "clear"):
            continue
        sk_u = cat.load_skill_spec(eq.name)
        if sk_u.is_persistent or sk_u.reservation_spirit > 0:
            continue
        _util_seen.add(eq.name)
        _keep_util_list.append(
            replace(
                eq,
                supports=tuple(eq.supports[:max_sups]),
                gem_lv=_max_attr_fitting_gem_lv(
                    eq.name, stg, avs, avd, avi, is_ascendancy_granted=sk_u.ascendancy_owner is not None
                ),
                quality=_skill_quality(sk_u, stg),
            )
        )
    _keep_util_list.sort(key=lambda eq: (_role_order.get(eq.role, 9), eq.name))
    keep_util = tuple(_keep_util_list)

    def _mk_fg_eq(fg_sk: cat.SkillSpec) -> sim.EquippedSkill:
        fg_role: sim.SkillRole = "travel" if fg_sk.is_travel else ("mark" if fg_sk.is_mark else "utility")
        return _mk(fg_sk, fg_role, frozenset({1, 2}))

    def _bar_with(
        prims: tuple[sim.EquippedSkill, ...], extra_utils: tuple[sim.EquippedSkill, ...] = ()
    ) -> tuple[sim.EquippedSkill, ...]:
        p_names = {p.name for p in prims}
        ex_names = {u.name for u in extra_utils}
        auto_fg: list[sim.EquippedSkill] = []
        need_fg = any(cat.load_skill_spec(p.name).requires_frenzy_charges > 0 for p in prims)
        if need_fg and not _intrinsic_frenzy_gen and frenzy_gen_skills:
            already_fg = any(eq.name in _frenzy_gen_names_all for eq in (*prims, *extra_utils, *keep_sp))
            if not already_fg and not any(u.name in _frenzy_gen_names_all for u in keep_util):
                auto_fg.append(_mk_fg_eq(frenzy_gen_skills[0]))
        ex_all = (*extra_utils, *auto_fg)
        used_names = p_names | ex_names | {u.name for u in auto_fg}
        max_u = max(0, best_res.skill_slots_max - len(prims) - len(ex_all) - len(keep_sp))
        u_keep = tuple(u for u in keep_util if u.name not in used_names)[:max_u]
        return (*prims, *ex_all, *u_keep, *keep_sp)

    # Evaluate every legal primary skill (plus sustain support variants) in parallel.
    sustain_pool = tuple(
        s
        for s in sup_cat_act
        if any(tok in s.lower() for tok in ("efficiency", "lifetap", "mana", "inspiration", "leech"))
        and s not in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS
        and (
            not _is_lineage_support(sup_cat_act, s)
            or _lineage_price_within_budget(s, stg, remaining_budget_div=_rem_lin_budget_act)
        )
    )
    first_jobs: list[tuple[cat.SkillSpec, sim.EquippedSkill]] = []
    for sk in atk_cands:
        first_jobs.append((sk, _mk(sk, "boss", frozenset({1, 2}))))
    with _ForkBatch(lambda skills: _eval_skills(skills), config.max_workers) as fb:
        first_outs = fb.map([(_bar_with((eq,)),) for _, eq in first_jobs])
        boss_r: list[tuple[float, int, cat.SkillSpec, tuple[str, ...], sim.BuildState, sim.SimResult]] = []
        clear_r: list[tuple[float, int, cat.SkillSpec, tuple[str, ...], sim.BuildState, sim.SimResult]] = []
        need_sustain: list[tuple[int, cat.SkillSpec, sim.EquippedSkill]] = []

        def _is_bad_endgame_clear(sk_x: cat.SkillSpec) -> bool:
            return (not stg.is_campaign) and sk_x.resets_channel_each_cast

        def _has_primary_atk(st_x: sim.BuildState) -> bool:
            return any(eq.enabled and eq.role in ("boss", "clear") for eq in st_x.skills)

        for idx, ((sk, eq), out) in enumerate(zip(first_jobs, first_outs, strict=True)):
            if out is None:
                continue
            _, meta = out
            cand, res = meta["state"], meta["res"]
            used = eq.supports
            boss_r.append((res.boss.dps, int(res.boss.mana_ok), sk, used, cand, res))
            clear_r.append((res.clear.dps + 0.5 * res.expedition.dps, int(res.clear.mana_ok), sk, used, cand, res))
            if (not (res.boss.mana_ok and res.clear.mana_ok)) and max_sups > 0:
                need_sustain.append((idx, sk, eq))
            if (
                _is_legal_clear_skill(sk)
                and _is_legal_boss_skill(sk)
                and (not _is_bad_endgame_clear(sk) or sk.name in allowed_clr or not _has_primary_atk(best_st))
                and _bar_better(cand, res, best_st, best_res)
            ):
                best_st, best_res = cand, res
        if need_sustain:
            sustain_jobs: list[tuple[int, cat.SkillSpec, sim.EquippedSkill]] = []
            other_base_sups = [e.supports for e in (*keep_util, *keep_sp)]
            has_ci_ns = sim.KS_CHAOS_INOCULATION in {str(n) for n in state.shared_nodes}
            for _, sk, eq in need_sustain:
                legal_s = sks.datamined_legal_supports(
                    sk.name,
                    char_lv=stg.char_lv,
                    max_support_tier=stg.max_support_tier,
                    allow_lineage=stg.allow_lineage,
                    candidate_pool=sustain_pool,
                    other_skills_supports=other_base_sups,
                )
                if has_ci_ns:
                    legal_s = [
                        sn
                        for sn in legal_s
                        if not bool(getattr(sup_cat_act.get(sn), "converts_mana_to_life_cost", False))
                    ]
                for sn in legal_s[: (6 if config.mode == "full" else 3)]:
                    sustain_jobs.append((0, sk, replace(eq, supports=(sn,))))
            if sustain_jobs:
                s_outs = fb.map([(_bar_with((eq,)),) for _, _, eq in sustain_jobs])
                for (_, sk, eq), out in zip(sustain_jobs, s_outs, strict=True):
                    if out is None:
                        continue
                    _, meta = out
                    cand, res = meta["state"], meta["res"]
                    if not (res.boss.mana_ok and res.clear.mana_ok):
                        continue
                    allow_ns, ok_ns, tot_ns = _act_bud_allows(cand)
                    if not allow_ns:
                        continue
                    used = eq.supports
                    cur_b = next((x for x in boss_r if x[2].name == sk.name), None)
                    if cur_b is None or (int(res.boss.mana_ok), res.boss.dps) > (cur_b[1], cur_b[0]):
                        boss_r = [x for x in boss_r if x[2].name != sk.name]
                        boss_r.append((res.boss.dps, int(res.boss.mana_ok), sk, used, cand, res))
                    cur_c = next((x for x in clear_r if x[2].name == sk.name), None)
                    if cur_c is None or (int(res.clear.mana_ok), res.clear.dps + 0.5 * res.expedition.dps) > (
                        cur_c[1],
                        cur_c[0],
                    ):
                        clear_r = [x for x in clear_r if x[2].name != sk.name]
                        clear_r.append(
                            (res.clear.dps + 0.5 * res.expedition.dps, int(res.clear.mana_ok), sk, used, cand, res)
                        )
                    if (
                        _is_legal_clear_skill(sk)
                        and _is_legal_boss_skill(sk)
                        and (not _is_bad_endgame_clear(sk) or sk.name in allowed_clr or not _has_primary_atk(best_st))
                        and _bar_better(cand, res, best_st, best_res)
                    ):
                        best_st, best_res = cand, res
                        act_bud_ok, act_bud_tot = ok_ns, tot_ns

        # Simulator-grounded marginal 1-support screen -> full max_sups bar assembly.
        boss_r.sort(key=lambda x: (x[1], x[0]), reverse=True)
        clear_r.sort(key=lambda x: (x[1], x[0]), reverse=True)
        boss_r_elig_pre = [row for row in boss_r if _is_legal_boss_skill(row[2])] or boss_r
        clear_r_elig_pre = (
            [
                row
                for row in clear_r
                if _is_legal_clear_skill(row[2]) and (not _is_bad_endgame_clear(row[2]) or row[2].name in allowed_clr)
            ]
            or [row for row in clear_r if _is_legal_clear_skill(row[2])]
            or clear_r
        )
        if max_sups > 0 and (boss_r or clear_r):
            sup_cat_sc = cat._support_catalog()
            all_sc = tuple(sup_cat_sc.keys())
            n_links_sc = max_sups
            screen_n = min(len(boss_r_elig_pre), 8 if config.mode == "full" else 4)
            clear_screen_n = min(len(clear_r_elig_pre), 6 if config.mode == "full" else 3)
            per_skill_probe = 18 if config.mode == "full" else 8
            has_ci_sk = sim.KS_CHAOS_INOCULATION in {str(n) for n in state.shared_nodes}
            used_lineage_base = {
                sn
                for eq_b in (*keep_util, *keep_sp)
                for sn in eq_b.supports
                if (
                    (sup_cat_sc.get(sn) is not None and sup_cat_sc[sn].is_lineage)
                    or getattr(gm.get_gem_meta(sn), "is_lineage", False)
                )
            }
            prev_prim_names = {eq.name for eq in prev_skills if eq.enabled and eq.role in ("boss", "clear")}
            forced_boss_names = set(allowed_boss)
            forced_clear_names = set(allowed_clr)
            screen_entries = (
                list(boss_r_elig_pre[:screen_n])
                + list(clear_r_elig_pre[:clear_screen_n])
                + [row for row in boss_r if row[2].name in forced_boss_names]
                + [row for row in clear_r if row[2].name in forced_clear_names]
                + [row for row in boss_r_elig_pre[screen_n:] if row[2].name in prev_prim_names]
                + [row for row in clear_r_elig_pre[clear_screen_n:] if row[2].name in prev_prim_names]
            )

            def _pick_unique_fams(seed: Sequence[str], pool: Sequence[str], limit: int) -> tuple[str, ...]:
                out_s: list[str] = []
                seen_s: set[str] = set()
                seen_f: set[str] = set()
                for sn in (*seed, *pool):
                    if len(out_s) >= limit:
                        break
                    if sn in seen_s:
                        continue
                    fams = gm.SUPPORT_GEM_FAMILIES.get(sn.lower(), ())
                    if fams and any(f in seen_f for f in fams):
                        continue
                    seen_s.add(sn)
                    seen_f.update(fams)
                    out_s.append(sn)
                return tuple(out_s)

            screen_meta: list[tuple[cat.SkillSpec, tuple[str, ...], set[str], list[str], int, int, list[str]]] = []
            p1_jobs: list[tuple[cat.SkillSpec, str, sim.EquippedSkill, int, int]] = []
            screen_seen: set[str] = set()
            for _, _, sk_sc, s_sc, _, r_sc in screen_entries:
                if sk_sc.name in screen_seen:
                    continue
                screen_seen.add(sk_sc.name)
                ls_sc = sks.datamined_legal_supports(
                    sk_sc.name,
                    char_lv=stg.char_lv,
                    max_support_tier=stg.max_support_tier,
                    allow_lineage=stg.allow_lineage,
                    candidate_pool=all_sc,
                )
                ls_sc_set = set(ls_sc)
                ranked_sc: list[str] = []
                for sn in ls_sc:
                    if sn in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS or sn in s_sc:
                        continue
                    se = sup_cat_sc.get(sn)
                    if se is None or se.combo_cost != 0 or se.requires_glory > 0.0:
                        continue
                    if se.requires_limit_skill and not sk_sc.has_limit:
                        continue
                    if se.converts_mana_to_life_cost and has_ci_sk:
                        continue
                    gm_s = gm.get_gem_meta(sn)
                    is_lin = bool(se.is_lineage or (gm_s is not None and getattr(gm_s, "is_lineage", False)))
                    if is_lin and (
                        sn in used_lineage_base
                        or not _lineage_price_within_budget(sn, stg, remaining_budget_div=_rem_lin_budget_act)
                    ):
                        continue
                    if gm_s is not None and (
                        gm_s.support_req_str > avs
                        or gm_s.support_req_dex > avd
                        or gm_s.support_req_int > avi
                        or not _attrs_jointly_satisfiable(
                            gm_s.support_req_str, gm_s.support_req_dex, gm_s.support_req_int, *sat_joint
                        )
                    ):
                        continue
                    ranked_sc.append(sn)
                _surr_sc = _surrounded_boss_active_from_res(r_sc)
                _mt_sc = (not r_sc.boss.mana_ok) or (not r_sc.clear.mana_ok) or _state_mana_is_tight(state, r_sc)
                ranked_sc.sort(
                    key=lambda sn: (
                        -_sup_static_rank(
                            sup_cat_sc,
                            sn,
                            surrounded_active=_surr_sc,
                            mana_tight=_mt_sc,
                        ),
                        sn,
                    )
                )
                _eff_toks_sc = (
                    ("efficiency", "inspiration", "mana", "defy") if _surr_sc else ("efficiency", "inspiration", "mana")
                )
                eff_cands = [sn for sn in ranked_sc if any(tok in sn.lower() for tok in _eff_toks_sc)]
                base_boss_viols = sum(1 for v in r_sc.violations if not v.startswith("Clear "))
                base_clear_viols = sum(1 for v in r_sc.violations if not v.startswith("Boss "))
                screen_meta.append((sk_sc, s_sc, ls_sc_set, ranked_sc, base_boss_viols, base_clear_viols, eff_cands))
                if len(s_sc) < n_links_sc:
                    probe_sups = list(_pick_unique_fams((), ranked_sc, per_skill_probe))
                    for lin_sn in ranked_sc:
                        if _is_lineage_support(sup_cat_sc, lin_sn) and lin_sn not in probe_sups:
                            probe_sups.append(lin_sn)
                    if eff_cands and eff_cands[0] not in probe_sups:
                        probe_sups.append(eff_cands[0])
                    if _surr_sc or _mt_sc:
                        for defy_sn in ("Defy II", "Defy I"):
                            if defy_sn in ls_sc_set and defy_sn in ranked_sc and defy_sn not in probe_sups:
                                probe_sups.append(defy_sn)
                    base_fams = {f for s0 in s_sc for f in gm.SUPPORT_GEM_FAMILIES.get(s0.lower(), ())}
                    for sn in probe_sups:
                        if sn in s_sc:
                            continue
                        sn_fams = gm.SUPPORT_GEM_FAMILIES.get(sn.lower(), ())
                        if sn_fams and any(f in base_fams for f in sn_fams):
                            continue
                        q1 = tuple(dict.fromkeys((*s_sc, sn)))[:n_links_sc]
                        p1_jobs.append(
                            (sk_sc, sn, _mk(sk_sc, "boss", frozenset({1, 2}), q1), base_boss_viols, base_clear_viols)
                        )

            sim_boss_scores: dict[str, list[tuple[int, float, str]]] = {}
            sim_clear_scores: dict[str, list[tuple[int, float, str]]] = {}
            if p1_jobs:
                p1_outs = fb.map([(_bar_with((eq,)),) for _, _, eq, _, _ in p1_jobs])
                for (sk_sc, sn, _, base_boss_viols, base_clear_viols), out_1 in zip(p1_jobs, p1_outs, strict=True):
                    if out_1 is None:
                        continue
                    _, meta_1 = out_1
                    res_1 = meta_1["res"]
                    b_viols_1 = sum(1 for v in res_1.violations if not v.startswith("Clear "))
                    c_viols_1 = sum(1 for v in res_1.violations if not v.startswith("Boss "))
                    se_1 = sup_cat_sc.get(sn)
                    is_life_conv = bool(se_1 is not None and se_1.converts_mana_to_life_cost)
                    if (
                        b_viols_1 <= base_boss_viols
                        and (res_1.boss.life_ok if base_boss_viols == 0 else res_1.boss.dps > 0.0)
                        and not (is_life_conv and not res_1.boss.life_ok)
                    ):
                        sim_boss_scores.setdefault(sk_sc.name, []).append(
                            (int(res_1.boss.mana_ok and res_1.boss.life_ok), res_1.boss.dps, sn)
                        )
                    if (
                        c_viols_1 <= base_clear_viols
                        and (res_1.clear.life_ok if base_clear_viols == 0 else res_1.clear.dps > 0.0)
                        and not (is_life_conv and not res_1.clear.life_ok)
                    ):
                        sim_clear_scores.setdefault(sk_sc.name, []).append(
                            (
                                int(res_1.clear.mana_ok and res_1.clear.life_ok),
                                res_1.clear.dps + 0.5 * res_1.expedition.dps,
                                sn,
                            )
                        )

            screen_jobs: list[tuple[cat.SkillSpec, sim.EquippedSkill, int, int]] = []
            for sk_sc, s_sc, ls_sc_set, ranked_sc, base_boss_viols, base_clear_viols, eff_cands in screen_meta:
                b_rows = sorted(sim_boss_scores.get(sk_sc.name, ()), key=lambda x: (x[0], x[1]), reverse=True)
                c_rows = sorted(sim_clear_scores.get(sk_sc.name, ()), key=lambda x: (x[0], x[1]), reverse=True)
                b_pool = [x[2] for x in b_rows] or ranked_sc
                c_pool = [x[2] for x in c_rows] or ranked_sc
                cand_tuples: list[tuple[str, ...]] = []
                q_boss = _pick_unique_fams(s_sc, b_pool, n_links_sc)
                if q_boss and q_boss != s_sc:
                    cand_tuples.append(q_boss)
                q_clear = _pick_unique_fams(s_sc, c_pool, n_links_sc)
                if q_clear and q_clear != s_sc and q_clear not in cand_tuples:
                    cand_tuples.append(q_clear)
                if eff_cands and eff_cands[0] not in q_boss:
                    q_sus = _pick_unique_fams((*s_sc, eff_cands[0]), b_pool, n_links_sc)
                    if q_sus and q_sus != s_sc and q_sus not in cand_tuples:
                        cand_tuples.append(q_sus)
                if sk_sc.name in prev_eq_by_name:
                    q_prev = tuple(
                        sn
                        for sn in prev_eq_by_name[sk_sc.name].supports
                        if sn in ls_sc_set
                        and sn not in used_lineage_base
                        and (
                            not _is_lineage_support(sup_cat_sc, sn)
                            or _lineage_price_within_budget(sn, stg, remaining_budget_div=_rem_lin_budget_act)
                        )
                    )[:max_sups]
                    if q_prev and q_prev != s_sc and q_prev not in cand_tuples:
                        cand_tuples.append(q_prev)
                for q_sups in cand_tuples:
                    screen_jobs.append(
                        (sk_sc, _mk(sk_sc, "boss", frozenset({1, 2}), q_sups), base_boss_viols, base_clear_viols)
                    )
            if screen_jobs:
                sc_outs = fb.map([(_bar_with((eq,)),) for _, eq, _, _ in screen_jobs])
                for (sk_sc, eq_sc, base_boss_viols, base_clear_viols), out_sc in zip(screen_jobs, sc_outs, strict=True):
                    if out_sc is None:
                        continue
                    _, meta_sc = out_sc
                    cand_sc, res_sc = meta_sc["state"], meta_sc["res"]
                    b_viols_sc = sum(1 for v in res_sc.violations if not v.startswith("Clear "))
                    c_viols_sc = sum(1 for v in res_sc.violations if not v.startswith("Boss "))
                    if b_viols_sc <= base_boss_viols:
                        cur_b = next((x for x in boss_r if x[2].name == sk_sc.name), None)
                        if cur_b is None or (int(res_sc.boss.mana_ok), res_sc.boss.dps) > (cur_b[1], cur_b[0]):
                            boss_r = [x for x in boss_r if x[2].name != sk_sc.name]
                            boss_r.append(
                                (res_sc.boss.dps, int(res_sc.boss.mana_ok), sk_sc, eq_sc.supports, cand_sc, res_sc)
                            )
                    if c_viols_sc <= base_clear_viols:
                        cur_c = next((x for x in clear_r if x[2].name == sk_sc.name), None)
                        c_score = res_sc.clear.dps + 0.5 * res_sc.expedition.dps
                        if cur_c is None or (int(res_sc.clear.mana_ok), c_score) > (cur_c[1], cur_c[0]):
                            clear_r = [x for x in clear_r if x[2].name != sk_sc.name]
                            clear_r.append((c_score, int(res_sc.clear.mana_ok), sk_sc, eq_sc.supports, cand_sc, res_sc))
                    if (
                        "Concentrated Area" not in eq_sc.supports
                        and _is_legal_clear_skill(sk_sc)
                        and _is_legal_boss_skill(sk_sc)
                        and (
                            not (not stg.is_campaign and sk_sc.resets_channel_each_cast)
                            or sk_sc.name in allowed_clr
                            or not _has_primary_atk(best_st)
                        )
                        and _bar_better(cand_sc, res_sc, best_st, best_res)
                    ):
                        allow_sc, ok_sc, tot_sc = _act_bud_allows(cand_sc)
                        if allow_sc:
                            best_st, best_res = cand_sc, res_sc
                            act_bud_ok, act_bud_tot = ok_sc, tot_sc

        boss_r.sort(key=lambda x: (x[1], x[0]), reverse=True)
        clear_r.sort(
            key=lambda x: (x[1], 0 if (_is_bad_endgame_clear(x[2]) and x[2].name not in allowed_clr) else 1, x[0]),
            reverse=True,
        )
        boss_r_elig = [row for row in boss_r if _is_legal_boss_skill(row[2])] or boss_r
        clear_r_elig = (
            [
                row
                for row in clear_r
                if _is_legal_clear_skill(row[2]) and (not _is_bad_endgame_clear(row[2]) or row[2].name in allowed_clr)
            ]
            or [row for row in clear_r if _is_legal_clear_skill(row[2])]
            or clear_r
        )
        tk = (8 if min_fun >= 5 else 5) if config.mode == "full" else (4 if min_fun >= 5 else 2)
        top_b = [(sk, s) for _, _, sk, s, _, _ in boss_r_elig[:tk]]
        top_c = [(sk, s) for _, _, sk, s, _, _ in clear_r_elig[:tk]]
        cmap_b = {sk.name: (sk, s) for _, _, sk, s, _, _ in boss_r_elig}
        cmap_c = {sk.name: (sk, s) for _, _, sk, s, _, _ in clear_r_elig}
        for _ab_nm in allowed_boss:
            if _ab_nm in cmap_b and all(x[0].name != _ab_nm for x in top_b):
                top_b.append(cmap_b[_ab_nm])
        for _ac_nm in allowed_clr:
            if _ac_nm in cmap_c and all(x[0].name != _ac_nm for x in top_c):
                top_c.append(cmap_c[_ac_nm])
        for eq in prev_skills:
            if eq.enabled and eq.role in ("boss", "clear"):
                if (
                    eq.name in cmap_b
                    and _is_legal_boss_skill(cmap_b[eq.name][0])
                    and all(x[0].name != eq.name for x in top_b)
                ):
                    top_b.append(cmap_b[eq.name])
                if (
                    eq.name in cmap_c
                    and _is_legal_clear_skill(cmap_c[eq.name][0])
                    and (not _is_bad_endgame_clear(cmap_c[eq.name][0]) or eq.name in allowed_clr)
                    and all(x[0].name != eq.name for x in top_c)
                ):
                    top_c.append(cmap_c[eq.name])

        _sup_cat_p = cat._support_catalog()

        def _is_lin_p(sn: str) -> bool:
            se_p = _sup_cat_p.get(sn)
            return bool((se_p is not None and se_p.is_lineage) or getattr(gm.get_gem_meta(sn), "is_lineage", False))

        def _boss_specialized_variants(b_sk: cat.SkillSpec, b_s: tuple[str, ...]) -> list[tuple[str, ...]]:
            out_v: list[tuple[str, ...]] = [b_s]
            if max_sups < 2:
                return out_v
            b_legal = {
                sn
                for sn in sks.datamined_legal_supports(
                    b_sk.name,
                    char_lv=stg.char_lv,
                    max_support_tier=stg.max_support_tier,
                    allow_lineage=stg.allow_lineage,
                    candidate_pool=tuple(_sup_cat_p.keys()),
                )
                if (
                    not _is_lin_p(sn) or _lineage_price_within_budget(sn, stg, remaining_budget_div=_rem_lin_budget_act)
                )
            }

            def _inject(base_s: tuple[str, ...], add_sn: str) -> tuple[str, ...] | None:
                if add_sn not in b_legal or add_sn in base_s:
                    return None
                add_fams = set(gm.SUPPORT_GEM_FAMILIES.get(add_sn.lower(), ()))
                lst = [
                    sn
                    for sn in base_s
                    if not (add_fams and any(f in add_fams for f in gm.SUPPORT_GEM_FAMILIES.get(sn.lower(), ())))
                ]
                if len(lst) < max_sups:
                    lst.append(add_sn)
                    return tuple(lst)
                # Prefer replacing clear-only/AoE supports when specializing a dedicated WS2 boss skill.
                clr_idx = next(
                    (
                        i
                        for i, sn in enumerate(lst)
                        if sn.startswith(("Magnified Area", "Ancestral Call")) or sn == "Mobility"
                    ),
                    len(lst) - 1,
                )
                lst[clr_idx] = add_sn
                return tuple(lst)

            v_conc = _inject(b_s, "Concentrated Area") if b_sk.is_area else None
            if v_conc is not None and v_conc not in out_v:
                out_v.append(v_conc)
            ex_cand = "Execute II" if "Execute II" in b_legal else ("Execute I" if "Execute I" in b_legal else None)
            if ex_cand is not None:
                v_ex = _inject(v_conc or b_s, ex_cand)
                if v_ex is not None and v_ex not in out_v:
                    out_v.append(v_ex)
            return out_v

        def _clean_clear_supports(
            c_sk: cat.SkillSpec, c_s: tuple[str, ...], b_sups_used: tuple[str, ...]
        ) -> list[tuple[str, ...]]:
            other_used_lin = {s for e in (*keep_util, *keep_sp) for s in e.supports if _is_lin_p(s)}
            b_lin = {s for s in b_sups_used if _is_lin_p(s)} | other_used_lin
            c_legal = sks.datamined_legal_supports(
                c_sk.name,
                char_lv=stg.char_lv,
                max_support_tier=stg.max_support_tier,
                allow_lineage=stg.allow_lineage,
                candidate_pool=tuple(_sup_cat_p.keys()),
                other_skills_supports=[b_sups_used, *(e.supports for e in (*keep_util, *keep_sp))],
            )
            c_legal_set = {
                sn
                for sn in c_legal
                if (
                    not _is_lin_p(sn) or _lineage_price_within_budget(sn, stg, remaining_budget_div=_rem_lin_budget_act)
                )
            }
            kept = [s for s in c_s if s not in b_lin and s != "Concentrated Area" and s in c_legal_set]
            used_fams = {f for s in kept for f in gm.SUPPORT_GEM_FAMILIES.get(s.lower(), ())}
            _surr_p = _surrounded_boss_active_from_res(best_res)
            _mt_p = (
                (not best_res.boss.mana_ok) or (not best_res.clear.mana_ok) or _state_mana_is_tight(best_st, best_res)
            )
            ranked_fill = sorted(
                (
                    sn
                    for sn in c_legal
                    if sn in c_legal_set
                    and sn not in kept
                    and sn != "Concentrated Area"
                    and sn not in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS
                    and (se_f := _sup_cat_p.get(sn)) is not None
                    and se_f.combo_cost == 0
                    and se_f.requires_glory <= 0.0
                    and not (se_f.requires_limit_skill and not c_sk.has_limit)
                ),
                key=lambda sn: (
                    -_sup_static_rank(_sup_cat_p, sn, surrounded_active=_surr_p, mana_tight=_mt_p),
                    sn,
                ),
            )
            for sn in ranked_fill:
                if len(kept) >= max_sups:
                    break
                fams = gm.SUPPORT_GEM_FAMILIES.get(sn.lower(), ())
                if fams and any(f in used_fams for f in fams):
                    continue
                kept.append(sn)
                used_fams.update(fams)
            base_c = tuple(kept)
            out_c = [base_c]
            eff_c = next(
                (sn for sn in ("Efficiency II", "Efficiency I") if sn in c_legal_set and sn not in base_c),
                None,
            )
            if eff_c is not None and base_c:
                ef_fams = set(gm.SUPPORT_GEM_FAMILIES.get(eff_c.lower(), ()))
                if not any(f in ef_fams for s in base_c for f in gm.SUPPORT_GEM_FAMILIES.get(s.lower(), ())):
                    sus_c = (*base_c[:-1], eff_c) if len(base_c) >= max_sups else (*base_c, eff_c)
                    if sus_c not in out_c:
                        out_c.append(sus_c)
            return out_c

        pair_jobs: list[tuple[sim.EquippedSkill, sim.EquippedSkill, tuple[sim.EquippedSkill, ...]]] = []
        seen_pair_sigs: set[tuple[str, tuple[str, ...], str, frozenset[int], tuple[str, ...], tuple[str, ...]]] = set()

        def _add_pair(
            b_eq: sim.EquippedSkill,
            c_eq: sim.EquippedSkill,
            extra_u: tuple[sim.EquippedSkill, ...] = (),
        ) -> None:
            sig = (b_eq.name, b_eq.supports, c_eq.name, c_eq.weapon_sets, c_eq.supports, tuple(u.name for u in extra_u))
            if sig not in seen_pair_sigs:
                seen_pair_sigs.add(sig)
                pair_jobs.append((b_eq, c_eq, extra_u))

        for b_sk, b_s in top_b:
            if not _is_legal_boss_skill(b_sk):
                continue
            b_vars = _boss_specialized_variants(b_sk, b_s)
            b_lin0 = {s for s in b_s if _is_lin_p(s)}
            for c_sk, c_s in top_c:
                if (
                    b_sk.name == c_sk.name
                    or not _is_legal_clear_skill(c_sk)
                    or (_is_bad_endgame_clear(c_sk) and c_sk.name not in allowed_clr)
                ):
                    continue
                fg_variants: list[tuple[sim.EquippedSkill, ...]] = [()]
                if (
                    c_sk.requires_frenzy_charges > 0
                    and frenzy_gen_skills
                    and not any(eq.name in _frenzy_gen_names_all for eq in keep_sp)
                ):
                    _active_fg_vars = [(_mk_fg_eq(fg_sk),) for fg_sk in frenzy_gen_skills]
                    if len(frenzy_gen_skills) >= 2 and 4 + len(keep_sp) <= best_res.skill_slots_max:
                        _active_fg_vars.append((_mk_fg_eq(frenzy_gen_skills[0]), _mk_fg_eq(frenzy_gen_skills[1])))
                    if _intrinsic_frenzy_gen:
                        # Keep empty option first under passive generators (e.g. Valako's Roar / Defensive Styles 25284)
                        # while still testing active Frenzy generators for fast-spending skills.
                        fg_variants = [(), *_active_fg_vars]
                    else:
                        fg_variants = _active_fg_vars
                c_lin = {s for s in c_s if _is_lin_p(s)}
                for vi, b_var in enumerate(b_vars):
                    c_vars = _clean_clear_supports(c_sk, c_s, b_var)
                    ws_opts = (frozenset({1}), frozenset({1, 2})) if vi == 0 else (frozenset({1}),)
                    for c_ws in ws_opts:
                        for c_sups in c_vars:
                            for fg_ex in fg_variants:
                                _add_pair(
                                    _mk(b_sk, "boss", frozenset({2}), b_var),
                                    _mk(c_sk, "clear", c_ws, c_sups),
                                    fg_ex,
                                )
                # Non-lineage fallback variant so remaining whole-build budget never starves legal pairs.
                if any(_is_lin_p(s) for s in b_s) or any(_is_lin_p(s) for s in c_s):
                    b_nl = tuple(s for s in b_s if not _is_lin_p(s))
                    c_nl = tuple(s for s in c_s if not _is_lin_p(s) and s != "Concentrated Area")
                    for c_ws in (frozenset({1}), frozenset({1, 2})):
                        for fg_ex in fg_variants[:1]:
                            _add_pair(
                                _mk(b_sk, "boss", frozenset({2}), b_nl),
                                _mk(c_sk, "clear", c_ws, c_nl),
                                fg_ex,
                            )
                # Reverse lineage-priority variant when both skills share a Limit-1 Lineage support.
                if b_lin0 & c_lin:
                    other_lin_rev = {s for e in (*keep_util, *keep_sp) for s in e.supports if _is_lin_p(s)}
                    c_s_rev = tuple(s for s in c_s if s not in other_lin_rev and s != "Concentrated Area")
                    c_lin_rev = {s for s in c_s_rev if _is_lin_p(s)}
                    b_s2 = tuple(s for s in b_s if s not in c_lin_rev and s not in other_lin_rev)
                    for c_ws in (frozenset({1}), frozenset({1, 2})):
                        for fg_ex in fg_variants[:1]:
                            _add_pair(
                                _mk(b_sk, "boss", frozenset({2}), b_s2),
                                _mk(c_sk, "clear", c_ws, c_s_rev),
                                fg_ex,
                            )
        if pair_jobs and (2 + len(keep_sp) <= best_res.skill_slots_max):
            pair_outs = fb.map([(_bar_with((b, c), ex_u),) for b, c, ex_u in pair_jobs])
            cur_p_ok, cur_p_tot, _ = _whole_build_cost_within_budget(best_st, stg)
            for out in pair_outs:
                if out is None:
                    continue
                _, meta = out
                r = meta["res"]
                cand_p_st = meta["state"]
                if r.skill_slots_used > r.skill_slots_max and best_res.skill_slots_used <= best_res.skill_slots_max:
                    continue
                ok_p, tot_p, _ = _whole_build_cost_within_budget(cand_p_st, stg)
                if not (ok_p or ((not cur_p_ok) and tot_p <= cur_p_tot + 1e-6)):
                    continue
                if _bar_better(cand_p_st, r, best_st, best_res):
                    best_st, best_res = cand_p_st, r
                    cur_p_ok, cur_p_tot = ok_p, tot_p

        # Utility + mobility skill sweep (all candidates evaluated in parallel; supports fun comfort parity).
        _has_manifold_master = sim.NODE_MANIFOLD_MASTER in {str(n) for n in best_st.asc_nodes}
        _swords_allowed = any("sword" in str(wc).lower() for wc in best_st.spec.allowed_weapon_classes)
        _greentusk_seed_it: im.LiteralItem | None = None
        if (
            _has_manifold_master
            and _swords_allowed
            and "Offhand3" not in best_st.items
            and any(sk.is_parry_engage for sk in eligible)
            and any(u.name == "Greentusk" for u in cat.legal_uniques_for_stage("Offhand3", stg, best_st.spec))
        ):
            try:
                _greentusk_seed_it = cat.make_greentusk(slot="Offhand3")
            except (KeyError, ValueError, RuntimeError, TypeError):
                _greentusk_seed_it = None

        ut_cands: list[cat.SkillSpec] = []
        cur_n = {eq.name for eq in best_st.skills}
        _has_infernal_clear = any(
            eq.enabled and eq.role == "clear" and eq.name == "Infernal Step" for eq in best_st.skills
        )
        for sk in eligible:
            is_u = (
                sk.reservation_spirit == 0
                and not sk.is_persistent
                and not sk.is_triggered
                and (
                    sk.is_warcry
                    or sk.is_mark
                    or sk.is_curse
                    or sk.is_banner
                    or sk.is_travel
                    or sk.glory_cost > 0.0
                    or sk.weakness_hp_pct > 0.0
                    or sk.is_parry_opener
                    or sk.is_eclipse_ambush_buff
                    or sk.is_parry_engage
                    or sk.grants_critical_weakness_stacks > 0
                    or (_has_infernal_clear and sk.name == "Eviscerate")
                )
            )
            _needs_oh3 = sk.is_parry_opener or sk.is_parry_engage
            if (
                is_u
                and sk.name not in cur_n
                and not (_needs_oh3 and "Offhand3" not in best_st.items and _greentusk_seed_it is None)
            ):
                if (
                    sk.name == "Ancestral Cry"
                    and best_res.boss.ignite_uptime <= 1e-4
                    and best_res.clear.ignite_uptime <= 1e-4
                    and not any(eq.name == "Herald of Ash" for eq in best_st.skills)
                ):
                    continue
                ut_cands.append(sk)
        # Evaluate Engage + Greentusk WS3 seed jointly if Offhand3 is open and Manifold Master is allocated.
        if _greentusk_seed_it is not None:
            for _eng_sk in [sk for sk in ut_cands if sk.is_parry_engage]:
                _eng_st = copy.copy(best_st)
                _eng_st.items = {**best_st.items, "Offhand3": _greentusk_seed_it}
                _eng_eq = _mk(_eng_sk, "utility", frozenset({3}))
                _eng_st.skills = (*best_st.skills, _eng_eq)
                if _whole_build_cost_within_budget(_eng_st, stg)[0]:
                    try:
                        _eng_res = sim.evaluate_build_state(_eng_st)
                        if _eng_res.skill_slots_used <= _eng_res.skill_slots_max and _bar_better(
                            _eng_st, _eng_res, best_st, best_res
                        ):
                            best_st, best_res = _eng_st, _eng_res
                    except (KeyError, ValueError, RuntimeError, TypeError):
                        pass
        # Evaluate individual utility additions; repeat greedily while a strictly-better addition exists.
        for _ in range(max(1, len(ut_cands))):
            cur_n = {eq.name for eq in best_st.skills}
            jobs: list[tuple[cat.SkillSpec, sim.EquippedSkill]] = []
            for sk in ut_cands:
                if sk.name in cur_n:
                    continue
                if (sk.is_parry_opener or sk.is_parry_engage) and "Offhand3" not in best_st.items:
                    continue
                role: sim.SkillRole = (
                    "travel"
                    if sk.is_travel
                    else (
                        "warcry"
                        if sk.is_warcry
                        else ("mark" if sk.is_mark else ("banner" if sk.is_banner else "utility"))
                    )
                )
                ws_u = (
                    frozenset({3})
                    if (sk.is_parry_opener or sk.is_parry_engage)
                    else (
                        frozenset({1, 2})
                        if (sk.is_travel or sk.is_mark or sk.is_curse)
                        else (frozenset({1}) if sk.name == "Eviscerate" else frozenset({2}))
                    )
                )
                eq = _mk(sk, role, ws_u)
                jobs.append((sk, eq))
            if not jobs:
                break
            outs = fb.map([((*best_st.skills, eq),) for _, eq in jobs])
            best_add: tuple[cat.SkillSpec, sim.BuildState, sim.SimResult] | None = None
            for (sk, eq), out in zip(jobs, outs, strict=True):
                if out is None:
                    continue
                _, meta = out
                r = meta["res"]
                if r.skill_slots_used > r.skill_slots_max:
                    continue
                if _bar_better(
                    meta["state"],
                    r,
                    best_add[1] if best_add else best_st,
                    best_add[2] if best_add else best_res,
                ):
                    best_add = (sk, meta["state"], r)
            if best_add is None:
                break
            best_st, best_res = best_add[1], best_add[2]

        # For fun-gated late/chase stages, also test pairs of top utility/mobility skills when slots allow.
        if min_fun >= 5 and best_res.skill_slots_used + 2 <= best_res.skill_slots_max:
            rem_ut = [sk for sk in ut_cands if sk.name not in {eq.name for eq in best_st.skills}]
            pairs_u = []
            for i in range(min(len(rem_ut), 8)):
                for j in range(i + 1, min(len(rem_ut), 8)):
                    a, b = rem_ut[i], rem_ut[j]
                    ea = _mk(
                        a,
                        "travel"
                        if a.is_travel
                        else (
                            "warcry"
                            if a.is_warcry
                            else ("mark" if a.is_mark else ("banner" if a.is_banner else "utility"))
                        ),
                        frozenset({3}) if a.is_parry_opener else (frozenset({1, 2}) if a.is_travel else frozenset({2})),
                    )
                    eb = _mk(
                        b,
                        "travel"
                        if b.is_travel
                        else (
                            "warcry"
                            if b.is_warcry
                            else ("mark" if b.is_mark else ("banner" if b.is_banner else "utility"))
                        ),
                        frozenset({3}) if b.is_parry_opener else (frozenset({1, 2}) if b.is_travel else frozenset({2})),
                    )
                    if not a.is_parry_opener and (a.is_mark or a.name == "Eviscerate"):
                        ea = replace(ea, weapon_sets=frozenset({1, 2}) if a.is_mark else frozenset({1}))
                    if not b.is_parry_opener and (b.is_mark or b.name == "Eviscerate"):
                        eb = replace(eb, weapon_sets=frozenset({1, 2}) if b.is_mark else frozenset({1}))
                    pairs_u.append((*best_st.skills, ea, eb))
            if pairs_u:
                u_outs = fb.map([(s,) for s in pairs_u])
                for out in u_outs:
                    if out is None:
                        continue
                    _, meta = out
                    r = meta["res"]
                    if r.skill_slots_used > r.skill_slots_max:
                        continue
                    if _bar_better(meta["state"], r, best_st, best_res):
                        best_st, best_res = meta["state"], r

    if best_res.skill_slots_used > best_res.skill_slots_max:
        eq_m = {eq.name: eq for eq in best_st.skills}
        locked = {eq.name for eq in best_st.skills if eq.role in ("boss", "clear") and eq.enabled}

        def _ev_sub(names: list[str]) -> tuple[float, dict[str, Any]]:
            tr = copy.copy(best_st)
            tr.skills = tuple(eq_m[n] for n in names if n in eq_m)
            r = sim.evaluate_build_state(tr)
            return (r.objective - 10.0 * len(r.violations), {"res": r, "state": tr})

        _, _, meta = sks.prune_skill_bar_by_value(
            [eq.name for eq in best_st.skills], _ev_sub, max_slots=best_res.skill_slots_max, locked_skills=locked
        )
        best_st, best_res = meta["state"], meta["res"]

    # Prune dead or net-negative non-required 0-Spirit skills (e.g. negative Marks, dead utility skills).
    best_st, best_res = _prune_dead_zero_spirit_skills(best_st, best_res, min_fun=min_fun)
    return best_st, best_res


def _prune_dead_zero_spirit_skills(
    state: sim.BuildState,
    res: sim.SimResult,
    *,
    locked_skills: frozenset[str] = frozenset(),
    min_fun: int = 0,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Drop any non-required 0-Spirit skill whose removal improves or ties objective without losing legality/fun."""
    cur_st, cur_res = state, res
    for _ in range(len(cur_st.skills)):
        cur_dead_asc = dead_ascendancy_node_ids(cur_st.asc_nodes, cur_st.skills, cur_st.items)
        best_drop: tuple[sim.BuildState, sim.SimResult] | None = None
        for idx, eq in enumerate(cur_st.skills):
            if eq.name in locked_skills or eq.role in ("boss", "clear", "travel") or eq.is_ascendancy_granted:
                continue
            try:
                sp = cat.load_skill_spec(eq.name)
            except (KeyError, ValueError, FileNotFoundError):
                sp = None
            if sp is not None and (sp.reservation_spirit > 0 or sp.is_persistent):
                continue
            cand = copy.copy(cur_st)
            cand.skills = (*cur_st.skills[:idx], *cur_st.skills[idx + 1 :])
            if dead_ascendancy_node_ids(cand.asc_nodes, cand.skills, cand.items) - cur_dead_asc:
                continue
            try:
                r_c = sim.evaluate_build_state(cand)
            except (KeyError, ValueError, RuntimeError, TypeError):
                continue
            if cur_res.legal and not r_c.legal:
                continue
            if len(r_c.violations) > len(cur_res.violations):
                continue
            if min_fun > 0 and _fun_criteria_met(r_c) < _fun_criteria_met(cur_res):
                continue
            improves_or_ties = (
                (r_c.legal and not cur_res.legal)
                or len(r_c.violations) < len(cur_res.violations)
                or r_c.objective >= cur_res.objective - 1e-6
            )
            if improves_or_ties and (best_drop is None or r_c.objective > best_drop[1].objective + 1e-7):
                best_drop = (cand, r_c)
        if best_drop is None:
            break
        cur_st, cur_res = best_drop
    return cur_st, cur_res


def _rebalance_lineage_supports(
    state: sim.BuildState,
    res: sim.SimResult,
    config: OptimizerConfig,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Re-evaluate moving/swapping Limit-1 Lineage supports across enabled primary and secondary skills."""
    stg = state.stage
    if not stg.allow_lineage:
        return state, res
    min_fun = int(getattr(stg, "min_fun_criteria", 0) or 0)
    sup_cat = cat._support_catalog()
    cur_st, cur_res = state, res
    for _ in range(4):
        best_swap: tuple[sim.BuildState, sim.SimResult] | None = None
        lineage_locs: list[tuple[int, int, str]] = [
            (si, ji, sn)
            for si, eq in enumerate(cur_st.skills)
            if eq.enabled
            for ji, sn in enumerate(eq.supports)
            if _is_lineage_support(sup_cat, sn)
        ]
        if not lineage_locs:
            break
        for src_i, src_j, lin_name in lineage_locs:
            src_eq = cur_st.skills[src_i]
            src_fams = _support_gem_families(lin_name)
            for dst_i, dst_eq in enumerate(cur_st.skills):
                if dst_i == src_i or not dst_eq.enabled or not dst_eq.supports:
                    continue
                others_dst = [e.supports for k, e in enumerate(cur_st.skills) if k not in (src_i, dst_i)]
                legal_dst = set(
                    sks.datamined_legal_supports(
                        dst_eq.name,
                        char_lv=stg.char_lv,
                        max_support_tier=stg.max_support_tier,
                        allow_lineage=stg.allow_lineage,
                        candidate_pool=(lin_name,),
                        other_skills_supports=others_dst,
                    )
                )
                if lin_name not in legal_dst:
                    continue
                for dst_j, dst_sup in enumerate(dst_eq.supports):
                    if dst_sup == lin_name:
                        continue
                    dst_rem_fams = {
                        f for k, s0 in enumerate(dst_eq.supports) if k != dst_j for f in _support_gem_families(s0)
                    }
                    if any(f in dst_rem_fams for f in src_fams):
                        continue
                    # Swap lin_name <-> dst_sup if dst_sup is legal on src_eq; else move lin_name and drop dst_sup.
                    src_rem = tuple(s0 for k, s0 in enumerate(src_eq.supports) if k != src_j)
                    src_rem_fams = {f for s0 in src_rem for f in _support_gem_families(s0)}
                    legal_src_swap = (
                        not _is_lineage_support(sup_cat, dst_sup)
                        and not any(f in src_rem_fams for f in _support_gem_families(dst_sup))
                        and dst_sup
                        in set(
                            sks.datamined_legal_supports(
                                src_eq.name,
                                char_lv=stg.char_lv,
                                max_support_tier=stg.max_support_tier,
                                allow_lineage=stg.allow_lineage,
                                candidate_pool=(dst_sup,),
                                other_skills_supports=others_dst,
                            )
                        )
                    )
                    new_src_sups = (*src_rem[:src_j], dst_sup, *src_rem[src_j:]) if legal_src_swap else src_rem
                    new_dst_sups = (*dst_eq.supports[:dst_j], lin_name, *dst_eq.supports[dst_j + 1 :])
                    sks_new = list(cur_st.skills)
                    sks_new[src_i] = replace(src_eq, supports=new_src_sups)
                    sks_new[dst_i] = replace(dst_eq, supports=new_dst_sups)
                    cand = copy.copy(cur_st)
                    cand.skills = tuple(sks_new)
                    if not _whole_build_cost_within_budget(cand, stg)[0]:
                        continue
                    try:
                        r_c = sim.evaluate_build_state(cand)
                    except (KeyError, ValueError, RuntimeError, TypeError):
                        continue
                    if not r_c.legal and cur_res.legal:
                        continue
                    cmp_r = best_swap[1] if best_swap is not None else cur_res
                    if _is_strictly_better(r_c, cmp_r, tol=1e-5, min_fun=min_fun):
                        best_swap = (cand, r_c)
        if best_swap is None:
            break
        cur_st, cur_res = best_swap
    return cur_st, cur_res


def _optimize_spirit_and_persistent_supports(
    state: sim.BuildState, config: OptimizerConfig
) -> tuple[sim.BuildState, sim.SimResult]:
    """Search additive Spirit skills, 30<->30 & 60<->30+30 swaps, per-WS Spirit splits, and persistent supports."""
    stg = state.stage
    min_fun = int(getattr(stg, "min_fun_criteria", 0) or 0)
    eligible = _eligible_stage_skills(state.spec, stg, state.ascendancy_id, state.asc_nodes)
    pool = [
        sk
        for sk in eligible
        if (sk.reservation_spirit > 0 or sk.is_meta or (sk.is_persistent and sk.ascendancy_owner is not None))
    ]
    if not pool:
        return state, sim.evaluate_build_state(state)

    is_sp = lambda eq: cat.load_skill_spec(eq.name).is_persistent or cat.load_skill_spec(eq.name).reservation_spirit > 0
    non_sp, cur = tuple(eq for eq in state.skills if not is_sp(eq)), [eq for eq in state.skills if is_sp(eq)]
    w1, w2 = sim.resolve_character_stats(state, 1), sim.resolve_character_stats(state, 2)
    avs, avd, avi = (
        min(w1.strength, w2.strength),
        min(w1.dexterity, w2.dexterity),
        min(w1.intelligence, w2.intelligence),
    )
    _ci_dead_ps = frozenset(
        {"Cannibalism I", "Cannibalism II", "Vitality I", "Vitality II", "Herbalism I", "Herbalism II"}
    )
    has_ci_sp = stg.tier in ("late", "chase") and sim.KS_CHAOS_INOCULATION in {str(n) for n in state.shared_nodes}
    cur = [
        replace(
            eq,
            supports=tuple(sn for sn in eq.supports if sn not in _ci_dead_ps) if has_ci_sp else eq.supports,
            gem_lv=max(
                eq.gem_lv,
                _max_attr_fitting_gem_lv(eq.name, stg, avs, avd, avi, is_ascendancy_granted=eq.is_ascendancy_granted),
            ),
        )
        for eq in cur
    ]

    def _mk(sk: cat.SkillSpec, sups: tuple[str, ...] = (), ws: frozenset[int] = frozenset({1, 2})) -> sim.EquippedSkill:
        role: sim.SkillRole = "herald" if sk.is_herald else ("banner" if sk.is_banner else "spirit")
        isa = sk.ascendancy_owner is not None
        return sim.EquippedSkill(
            sk.name,
            sups,
            _max_attr_fitting_gem_lv(sk.name, stg, avs, avd, avi, is_ascendancy_granted=isa),
            _skill_quality(sk, stg),
            ws,
            role,
            True,
            isa,
        )

    def _ev(sp_l: Sequence[sim.EquippedSkill]) -> tuple[sim.BuildState, sim.SimResult]:
        c = copy.copy(state)
        c.skills = (*non_sp, *tuple(sp_l))
        return c, sim.evaluate_build_state(c)

    sp_fb = _ForkBatch(lambda s_l: _ev(s_l), config.max_workers)

    def _eval_many(
        sp_lists: Sequence[Sequence[sim.EquippedSkill]],
    ) -> list[tuple[sim.BuildState, sim.SimResult] | None]:
        if not sp_lists:
            return []
        return sp_fb.map([(tuple(s),) for s in sp_lists])

    sp_ok = lambda r: r.spirit_ledger.is_legal and r.spirit_ws2.is_legal
    sp_rem = lambda r: min(r.spirit_ledger.unreserved_spirit, r.spirit_ws2.unreserved_spirit)
    sp_rem_ws = lambda r: (r.spirit_ledger.unreserved_spirit, r.spirit_ws2.unreserved_spirit)
    base_dead_asc = dead_ascendancy_node_ids(state.asc_nodes, state.skills, state.items)
    sup_cat_sp = cat._support_catalog()
    try:
        best_st, best_res = _ev(cur)
        bud_ok, bud_tot, _ = _whole_build_cost_within_budget(best_st, stg)

        def _sp_bud_allows(cst_s: sim.BuildState) -> tuple[bool, bool, float]:
            ok_s, tot_s, _ = _whole_build_cost_within_budget(cst_s, stg)
            return (ok_s or ((not bud_ok) and tot_s <= bud_tot + 1e-6)), ok_s, tot_s

        # Step 0: Repair Spirit over-reservation
        _step0_mutated = False
        while cur and not sp_ok(best_res):
            for i, eq in enumerate(cur):
                if ps := [s for s in eq.supports if s in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS]:
                    cur[i] = replace(eq, supports=tuple(s for s in eq.supports if s != ps[-1]))
                    best_st, best_res = _ev(cur)
                    _step0_mutated = True
                    break
            else:
                drops = [[x for k, x in enumerate(cur) if k != i] for i in range(len(cur))]
                outs_d = _eval_many(drops)
                vals = [(d_, s_, r_) for d_, o in zip(drops, outs_d, strict=True) if o is not None for s_, r_ in [o]]
                if not vals:
                    break
                clean_vals = [
                    t
                    for t in vals
                    if not (dead_ascendancy_node_ids(t[1].asc_nodes, t[1].skills, t[1].items) - base_dead_asc)
                ]
                cur, best_st, best_res = max(clean_vals or vals, key=lambda t: _score_state_tuple(t[2]))
                _step0_mutated = True
        if _step0_mutated:
            bud_ok, bud_tot, _ = _whole_build_cost_within_budget(best_st, stg)

        # Step A: Additive Spirit search (both shared WS1+WS2 and per-WS leftover capacity!)
        gains: dict[str, float] = {}
        rej: set[str] = set()
        for rnd in range(5):
            used, (rem1, rem2) = {eq.name for eq in cur}, sp_rem_ws(best_res)
            rem_max = max(rem1, rem2)
            trials: list[tuple[cat.SkillSpec, sim.EquippedSkill, list[sim.EquippedSkill]]] = []
            for sk in pool:
                if sk.name in used or sk.name in rej or sk.reservation_spirit > rem_max + 1e-6:
                    continue
                ws_opts: list[frozenset[int]] = []
                if sk.reservation_spirit <= min(rem1, rem2) + 1e-6:
                    ws_opts.append(frozenset({1, 2}))
                else:
                    if sk.reservation_spirit <= rem1 + 1e-6:
                        ws_opts.append(frozenset({1}))
                    if sk.reservation_spirit <= rem2 + 1e-6 and not sk.is_herald:
                        ws_opts.append(frozenset({2}))
                for ws_c in ws_opts:
                    eq_c = _mk(sk, ws=ws_c)
                    trials.append((sk, eq_c, [*cur, eq_c]))
            if not trials:
                break
            outs = _eval_many([t[2] for t in trials])
            best_a: tuple[sim.EquippedSkill, sim.BuildState, sim.SimResult, bool, float] | None = None
            for (sk, eq_c, _), out in zip(trials, outs, strict=True):
                if out is None:
                    continue
                cst, cres = out
                if cres.skill_slots_used > cres.skill_slots_max or not sp_ok(cres):
                    continue
                allow_a, ok_a, tot_a = _sp_bud_allows(cst)
                if not allow_a:
                    continue
                gains[sk.name] = max(gains.get(sk.name, -1e9), cres.objective - best_res.objective)
                if _is_strictly_better(cres, best_res, tol=1e-5, min_fun=min_fun) and (
                    best_a is None or _is_strictly_better(cres, best_a[2], tol=0.0, min_fun=min_fun)
                ):
                    best_a = (eq_c, cst, cres, ok_a, tot_a)
                elif (
                    config.mode == "fast"
                    and rnd == 0
                    and eq_c.weapon_sets == frozenset({1, 2})
                    and cres.objective - best_res.objective <= 1e-5
                    and _fun_criteria_met(cres) <= _fun_criteria_met(best_res)
                ):
                    rej.add(sk.name)
            if best_a is None:
                break
            cur.append(best_a[0])
            best_st, best_res = best_a[1], best_a[2]
            bud_ok, bud_tot = best_a[3], best_a[4]

        # Step B: Generalized 1-for-1, 1-for-2, and 2-for-1 Spirit swaps for arbitrary Spirit costs (batch-parallel)
        sw_p = (
            pool if config.mode == "full" else sorted(pool, key=lambda sk: gains.get(sk.name, -1e9), reverse=True)[:6]
        )
        sw_res = [sk for sk in sw_p if sk.reservation_spirit > 0]
        for _ in range(1 if config.mode == "fast" else 4):
            cur_n, rem = {eq.name for eq in cur}, sp_rem(best_res)
            trials_b: list[list[sim.EquippedSkill]] = []
            avail_res = [sk for sk in sw_res if sk.name not in cur_n]
            for i, eq in enumerate(cur):
                if (esp := cat.load_skill_spec(eq.name).reservation_spirit) <= 0:
                    continue
                budget_i = esp + rem + 1e-6
                trials_b.extend(
                    [*cur[:i], _mk(alt), *cur[i + 1 :]]
                    for alt in sw_p
                    if alt.name not in cur_n
                    and alt.reservation_spirit <= budget_i
                    and not any(e.name == alt.name for e in (*cur[:i], *cur[i + 1 :]))
                )
                rem_cur = [x for k, x in enumerate(cur) if k != i]
                for a in range(len(avail_res)):
                    ra = avail_res[a].reservation_spirit
                    if ra > budget_i:
                        continue
                    for b in range(a + 1, len(avail_res)):
                        if ra + avail_res[b].reservation_spirit <= budget_i:
                            trials_b.append([*rem_cur, _mk(avail_res[a]), _mk(avail_res[b])])
            res_idx = [
                (i, cat.load_skill_spec(eq.name).reservation_spirit)
                for i, eq in enumerate(cur)
                if cat.load_skill_spec(eq.name).reservation_spirit > 0
            ]
            for a in range(len(res_idx)):
                ia, ea = res_idx[a]
                for b in range(a + 1, len(res_idx)):
                    ib, eb = res_idx[b]
                    budget_ab = ea + eb + rem + 1e-6
                    rem_cur_ab = [x for k, x in enumerate(cur) if k not in (ia, ib)]
                    for alt in avail_res:
                        if alt.reservation_spirit <= budget_ab:
                            trials_b.append([*rem_cur_ab, _mk(alt)])
            # deduplicate trials by skill-name tuple
            uniq_trials: list[list[sim.EquippedSkill]] = []
            seen_ptr: set[tuple[str, ...]] = set()
            for tr in trials_b:
                key = tuple(e.name for e in tr)
                if key not in seen_ptr:
                    seen_ptr.add(key)
                    uniq_trials.append(tr)
            if not uniq_trials:
                break
            outs_b = _eval_many(uniq_trials)
            best_b: tuple[list[sim.EquippedSkill], sim.BuildState, sim.SimResult, bool, float] | None = None
            for tr, out in zip(uniq_trials, outs_b, strict=True):
                if out is None:
                    continue
                cst, cres = out
                if cres.skill_slots_used > cres.skill_slots_max or not sp_ok(cres):
                    continue
                if dead_ascendancy_node_ids(cst.asc_nodes, cst.skills, cst.items) - base_dead_asc:
                    continue
                allow_b, ok_b, tot_b = _sp_bud_allows(cst)
                if not allow_b:
                    continue
                if _is_strictly_better(cres, best_res, tol=1e-5, min_fun=min_fun) and (
                    best_b is None or _is_strictly_better(cres, best_b[2], tol=0.0, min_fun=min_fun)
                ):
                    best_b = (tr, cst, cres, ok_b, tot_b)
            if best_b is None:
                break
            cur, best_st, best_res = best_b[0], best_b[1], best_b[2]
            bud_ok, bud_tot = best_b[3], best_b[4]

        # Step B4: Generic WS1 Clear vs WS2 Boss Spirit split (prioritize freeing WS2 Spirit from Heralds
        # for Boss-only Berserk / Attrition / Charge Regulation / Blasphemy / Cast on Critical, including
        # co-optimizing travel_map attributes when a WS2 Spirit skill needs STR/DEX/INT!).
        if config.mode == "full":
            _boss_ws2_priority = (
                "Berserk",
                "Attrition",
                "Charge Regulation",
                "Blasphemy",
                "Cast on Critical",
                "Cast on Elemental Ailment",
            )
            _cur_ordered = sorted(
                cur,
                key=lambda x: (0 if cat.load_skill_spec(x.name).is_herald else 1, x.name),
            )
            for eq in _cur_ordered:
                cur_i = next((k for k, x in enumerate(cur) if x.name == eq.name), None)
                if cur_i is None:
                    continue
                eq = cur[cur_i]
                sp_eq = cat.load_skill_spec(eq.name)
                if eq.weapon_sets != frozenset({1, 2}) or sp_eq.reservation_spirit <= 0:
                    continue
                if has_ci_sp and eq.name == "Ghost Dance":
                    continue
                cur_n, best_sp = {x.name for x in cur}, None
                split_trials: list[list[sim.EquippedSkill]] = []
                for p_ws, a_ws in ((frozenset({1}), frozenset({2})), (frozenset({2}), frozenset({1}))):
                    avail = (
                        best_res.spirit_ws2 if 2 in a_ws else best_res.spirit_ledger
                    ).unreserved_spirit + sp_eq.reservation_spirit
                    for alt in sorted(
                        pool,
                        key=lambda s_: (
                            0 if (2 in a_ws and s_.name in _boss_ws2_priority) else 1,
                            s_.name,
                        ),
                    ):
                        if alt.name in cur_n or not (0 < alt.reservation_spirit <= avail + 1e-6):
                            continue
                        if 2 in a_ws and alt.is_herald:
                            continue
                        split_trials.append(
                            [*cur[:cur_i], replace(eq, weapon_sets=p_ws), *cur[cur_i + 1 :], _mk(alt, ws=a_ws)]
                        )
                if not split_trials:
                    continue
                s_outs = _eval_many(split_trials)
                for tr, out in zip(split_trials, s_outs, strict=True):
                    if out is None:
                        continue
                    cst, cres = out
                    # If moving a Herald to WS1 freed Spirit for e.g. Berserk which only failed attributes,
                    # co-optimize travel_map attributes before discarding!
                    if not cres.legal and cres.violations and all("attributes (" in v.lower() for v in cres.violations):
                        cst_tm = copy.copy(cst)
                        cst_tm.travel_map = _plan_travel_map_for_state(
                            cst_tm,
                            prev_travel_map=best_st.travel_map,
                            lock_prev_travel=(stg.max_respec_from_prev == 0),
                            max_travel_flips=(
                                stg.max_respec_from_prev
                                if (stg.max_respec_from_prev and stg.max_respec_from_prev > 0)
                                else None
                            ),
                            attr_safety_margin=config.attr_safety_margin,
                        )
                        try:
                            cres_tm = sim.evaluate_build_state(cst_tm)
                            if cres_tm.legal or len(cres_tm.violations) < len(cres.violations):
                                cst, cres = cst_tm, cres_tm
                        except (KeyError, ValueError, RuntimeError, TypeError):
                            pass
                    allow_sp, ok_sp, tot_sp = _sp_bud_allows(cst)
                    if not allow_sp:
                        continue
                    if (
                        cres.skill_slots_used <= cres.skill_slots_max
                        and sp_ok(cres)
                        and _is_strictly_better(cres, best_res, tol=1e-5, min_fun=min_fun)
                        and (best_sp is None or _is_strictly_better(cres, best_sp[2], tol=0.0, min_fun=min_fun))
                    ):
                        best_sp = (tr, cst, cres, ok_sp, tot_sp)
                if best_sp is not None:
                    cur, best_st, best_res = best_sp[0], best_sp[1], best_sp[2]
                    bud_ok, bud_tot = best_sp[3], best_sp[4]

        # Step D: Drop any zero-gain or unenabled persistent Spirit skill (batch-parallel)
        dropped_any = False
        for _ in range(12):
            if not cur:
                break
            drops = [
                [x for k, x in enumerate(cur) if k != i]
                for i in range(len(cur))
                if not (has_ci_sp and cur[i].name == "Ghost Dance" and best_res.ws1_stats.max_es > 0)
            ]
            if not drops:
                break
            outs_d = _eval_many(drops)
            best_drop: tuple[list[sim.EquippedSkill], sim.BuildState, sim.SimResult] | None = None
            for tr, out in zip(drops, outs_d, strict=True):
                if out is None:
                    continue
                cst, cres = out
                same_leg = cres.legal == best_res.legal and len(cres.violations) <= len(best_res.violations)
                better = (
                    (cres.legal and not best_res.legal)
                    or (len(cres.violations) < len(best_res.violations))
                    or (
                        same_leg
                        and cres.objective >= best_res.objective - 1e-6
                        and _fun_criteria_met(cres) >= _fun_criteria_met(best_res)
                    )
                )
                if better and (best_drop is None or _is_strictly_better(cres, best_drop[2], tol=0.0, min_fun=min_fun)):
                    best_drop = (tr, cst, cres)
            if best_drop is None:
                break
            cur, best_st, best_res = best_drop
            dropped_any = True

        if dropped_any:
            bud_ok, bud_tot, _ = _whole_build_cost_within_budget(best_st, stg)

        # Post-drop quick additive pass: fill any slot/Spirit freed up by Step D (or CI Ghost Dance).
        if dropped_any or (has_ci_sp and all(e.name != "Ghost Dance" for e in cur)):
            for _ in range(2):
                used_a2, (rem1_a2, rem2_a2) = {eq.name for eq in cur}, sp_rem_ws(best_res)
                rem_max_a2 = max(rem1_a2, rem2_a2)
                trials_a2: list[tuple[sim.EquippedSkill, list[sim.EquippedSkill]]] = []
                for sk in pool:
                    if sk.name in used_a2 or sk.reservation_spirit > rem_max_a2 + 1e-6:
                        continue
                    ws_opts_a2: list[frozenset[int]] = []
                    if sk.reservation_spirit <= min(rem1_a2, rem2_a2) + 1e-6:
                        ws_opts_a2.append(frozenset({1, 2}))
                    else:
                        if sk.reservation_spirit <= rem1_a2 + 1e-6:
                            ws_opts_a2.append(frozenset({1}))
                        if sk.reservation_spirit <= rem2_a2 + 1e-6 and not sk.is_herald:
                            ws_opts_a2.append(frozenset({2}))
                    for ws_c in ws_opts_a2:
                        eq_c = _mk(sk, ws=ws_c)
                        trials_a2.append((eq_c, [*cur, eq_c]))
                if not trials_a2:
                    break
                outs_a2 = _eval_many([t[1] for t in trials_a2])
                best_a2: tuple[sim.EquippedSkill, sim.BuildState, sim.SimResult, bool, float] | None = None
                for (eq_c, _), out in zip(trials_a2, outs_a2, strict=True):
                    if out is None:
                        continue
                    cst, cres = out
                    if cres.skill_slots_used > cres.skill_slots_max or not sp_ok(cres):
                        continue
                    allow_a2, ok_a2, tot_a2 = _sp_bud_allows(cst)
                    if not allow_a2:
                        continue
                    force_gd = has_ci_sp and eq_c.name == "Ghost Dance" and cres.legal and cres.ws1_stats.max_es > 0
                    if (force_gd or _is_strictly_better(cres, best_res, tol=1e-5, min_fun=min_fun)) and (
                        best_a2 is None or _is_strictly_better(cres, best_a2[2], tol=0.0, min_fun=min_fun)
                    ):
                        best_a2 = (eq_c, cst, cres, ok_a2, tot_a2)
                if best_a2 is None:
                    break
                cur.append(best_a2[0])
                best_st, best_res = best_a2[1], best_a2[2]
                bud_ok, bud_tot = best_a2[3], best_a2[4]
            if (
                has_ci_sp
                and best_res.ws1_stats.max_es > 0
                and any(sk.name == "Ghost Dance" for sk in pool)
                and not any(e.name == "Ghost Dance" and e.weapon_sets == frozenset({1, 2}) for e in cur)
            ):
                gd_sk = next(sk for sk in pool if sk.name == "Ghost Dance")
                gd_idx = next((i for i, e in enumerate(cur) if e.name == "Ghost Dance"), None)
                gd_base = cur[gd_idx] if gd_idx is not None else _mk(gd_sk, ws=frozenset({1, 2}))
                gd_both = replace(gd_base, weapon_sets=frozenset({1, 2}))
                gd_others = [e for k, e in enumerate(cur) if k != gd_idx]
                gd_trials: list[list[sim.EquippedSkill]] = [[*gd_others, gd_both]]
                # Also try stripping WS2-side persistent Spirit supports or swapping out 1 non-essential WS2 skill.
                for j, eo in enumerate(gd_others):
                    if 2 not in eo.weapon_sets:
                        continue
                    ps_on_eo = [sn for sn in eo.supports if sn in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS]
                    if ps_on_eo:
                        gd_trials.append(
                            [
                                *gd_others[:j],
                                replace(eo, supports=tuple(sn for sn in eo.supports if sn not in ps_on_eo)),
                                *gd_others[j + 1 :],
                                gd_both,
                            ]
                        )
                    if eo.role in ("spirit", "herald") and eo.name not in ("Into the Breach", "Herald of Chayula"):
                        gd_trials.append([*gd_others[:j], *gd_others[j + 1 :], gd_both])
                        if 1 in eo.weapon_sets:
                            gd_trials.append(
                                [*gd_others[:j], replace(eo, weapon_sets=frozenset({1})), *gd_others[j + 1 :], gd_both]
                            )
                gd_outs = _eval_many(gd_trials)
                best_gd: tuple[list[sim.EquippedSkill], sim.BuildState, sim.SimResult, bool, float] | None = None
                for tr_gd, out_gd in zip(gd_trials, gd_outs, strict=True):
                    if out_gd is None:
                        continue
                    cst_gd, cres_gd = out_gd
                    allow_gd, ok_gd, tot_gd = _sp_bud_allows(cst_gd)
                    if not allow_gd:
                        continue
                    if (
                        cres_gd.legal
                        and cres_gd.skill_slots_used <= cres_gd.skill_slots_max
                        and sp_ok(cres_gd)
                        and cres_gd.ws2_stats.ghost_dance_es_regen_s > 0.0
                        and (best_gd is None or _is_strictly_better(cres_gd, best_gd[2], tol=0.0, min_fun=min_fun))
                    ):
                        best_gd = (tr_gd, cst_gd, cres_gd, ok_gd, tot_gd)
                if best_gd is not None:
                    cur, best_st, best_res = best_gd[0], best_gd[1], best_gd[2]
                    bud_ok, bud_tot = best_gd[3], best_gd[4]
        # Step C: Attach persistent Spirit supports using per-WS leftover Spirit (`rem1`, `rem2`)
        max_sups = max(0, stg.max_links - 1)
        for _ in range(6 if (cur and max_sups > 0) else 0):
            rem1, rem2 = sp_rem_ws(best_res)
            if max(rem1, rem2) < 10.0 - 1e-6:
                break
            used_ps = {sn for eq in cur for sn in eq.supports if sn in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS}
            trials_c: list[tuple[list[sim.EquippedSkill], float]] = []
            for hi, heq in enumerate(cur):
                if len(heq.supports) >= max_sups or not cat.load_skill_spec(heq.name).is_persistent:
                    continue
                host_rem = min(rem1 if 1 in heq.weapon_sets else 1e9, rem2 if 2 in heq.weapon_sets else 1e9)
                if host_rem < 10.0 - 1e-6:
                    continue
                others = [e.supports for e in best_st.skills if e.name != heq.name]
                l_ps = sks.datamined_legal_supports(
                    heq.name,
                    char_lv=stg.char_lv,
                    max_support_tier=stg.max_support_tier,
                    allow_lineage=stg.allow_lineage,
                    candidate_pool=PERSISTENT_SPIRIT_SUPPORTS,
                    other_skills_supports=others,
                )
                used_fams_h = {f for s0 in heq.supports for f in gm.SUPPORT_GEM_FAMILIES.get(s0.lower(), ())}
                for psn in l_ps:
                    if (
                        psn in heq.supports
                        or psn in used_ps
                        or any(f in used_fams_h for f in gm.SUPPORT_GEM_FAMILIES.get(psn.lower(), ()))
                        or (has_ci_sp and psn in _ci_dead_ps)
                        or (_is_lineage_support(sup_cat_sp, psn) and not _lineage_price_within_budget(psn, stg))
                        or float(mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS[psn]["spirit"]) > host_rem + 1e-6
                    ):
                        continue
                    trials_c.append(
                        ([*cur[:hi], replace(heq, supports=(*heq.supports, psn)), *cur[hi + 1 :]], host_rem)
                    )
            if not trials_c:
                break
            outs_c = _eval_many([t[0] for t in trials_c])

            def _ps_tie_score(cres_t: sim.SimResult, base_r: sim.SimResult = best_res) -> float:
                tw1, tw2 = cres_t.ws1_stats, cres_t.ws2_stats
                bw1, bw2 = base_r.ws1_stats, base_r.ws2_stats
                return (
                    (tw1.mana_regen_s - bw1.mana_regen_s)
                    + (tw2.mana_regen_s - bw2.mana_regen_s)
                    + (tw1.life_regen_s - bw1.life_regen_s)
                    + (tw2.life_regen_s - bw2.life_regen_s)
                    + 2.0
                    * ((tw1.life_on_kill_pct - bw1.life_on_kill_pct) + (tw2.life_on_kill_pct - bw2.life_on_kill_pct))
                    + 0.5
                    * (
                        (
                            float(getattr(tw1, "life_flask_rec_inc_pct", 0.0))
                            - float(getattr(bw1, "life_flask_rec_inc_pct", 0.0))
                        )
                        + (
                            float(getattr(tw2, "life_flask_rec_inc_pct", 0.0))
                            - float(getattr(bw2, "life_flask_rec_inc_pct", 0.0))
                        )
                    )
                    + 0.05 * ((tw1.accuracy - bw1.accuracy) + (tw2.accuracy - bw2.accuracy))
                )

            best_m: tuple[list[sim.EquippedSkill], sim.BuildState, sim.SimResult, bool, float, float] | None = None
            for (tr, _), out in zip(trials_c, outs_c, strict=True):
                if out is None:
                    continue
                cst, cres = out
                if not sp_ok(cres):
                    continue
                allow_m, ok_m, tot_m = _sp_bud_allows(cst)
                if not allow_m:
                    continue
                cw1, bw1 = cres.ws1_stats, best_res.ws1_stats
                cw2, bw2 = cres.ws2_stats, best_res.ws2_stats
                s_gain = (
                    cres.legal == best_res.legal
                    and len(cres.violations) == len(best_res.violations)
                    and _fun_criteria_met(cres) >= _fun_criteria_met(best_res)
                    and cres.objective >= best_res.objective - 1e-6
                    and (
                        cw1.mana_regen_s > bw1.mana_regen_s + 0.1
                        or cw2.mana_regen_s > bw2.mana_regen_s + 0.1
                        or cw1.life_regen_s > bw1.life_regen_s + 0.1
                        or cw2.life_regen_s > bw2.life_regen_s + 0.1
                        or cw1.life_on_kill_pct > bw1.life_on_kill_pct + 0.1
                        or cw2.life_on_kill_pct > bw2.life_on_kill_pct + 0.1
                        or float(getattr(cw1, "life_flask_rec_inc_pct", 0.0))
                        > float(getattr(bw1, "life_flask_rec_inc_pct", 0.0)) + 0.1
                        or float(getattr(cw2, "life_flask_rec_inc_pct", 0.0))
                        > float(getattr(bw2, "life_flask_rec_inc_pct", 0.0)) + 0.1
                        or cw1.accuracy > bw1.accuracy + 1.0
                        or cw2.accuracy > bw2.accuracy + 1.0
                    )
                )
                tie_sc = _ps_tie_score(cres)
                if (_is_strictly_better(cres, best_res, tol=1e-6, min_fun=min_fun) or s_gain) and (
                    best_m is None
                    or _is_strictly_better(cres, best_m[2], tol=0.0, min_fun=min_fun)
                    or (
                        not _is_strictly_better(best_m[2], cres, tol=0.0, min_fun=min_fun) and tie_sc > best_m[5] + 1e-6
                    )
                ):
                    best_m = (tr, cst, cres, ok_m, tot_m, tie_sc)
            if best_m is None:
                break
            cur, best_st, best_res = best_m[0], best_m[1], best_m[2]
            bud_ok, bud_tot = best_m[3], best_m[4]

        return best_st, best_res
    finally:
        sp_fb.close()


def _fill_persistent_spirit_supports(
    state: sim.BuildState, res: sim.SimResult, config: OptimizerConfig
) -> tuple[sim.BuildState, sim.SimResult]:
    """Attach any beneficial legal persistent Spirit supports fitting within remaining per-WS Spirit."""
    stg = state.stage
    max_sups = max(0, stg.max_links - 1)
    if max_sups <= 0:
        return state, res
    min_fun = int(getattr(stg, "min_fun_criteria", 0) or 0)
    sup_cat_fp = cat._support_catalog()
    has_ci_fp = stg.tier in ("late", "chase") and sim.KS_CHAOS_INOCULATION in {str(n) for n in state.shared_nodes}
    ci_dead_fp = frozenset(
        {"Cannibalism I", "Cannibalism II", "Vitality I", "Vitality II", "Herbalism I", "Herbalism II"}
    )
    sp_ok = lambda r: r.spirit_ledger.is_legal and r.spirit_ws2.is_legal
    best_st, best_res = state, res
    for _ in range(6):
        rem1 = best_res.spirit_ledger.unreserved_spirit
        rem2 = best_res.spirit_ws2.unreserved_spirit
        if max(rem1, rem2) < 10.0 - 1e-6:
            break
        used_ps = {
            sn
            for eq in best_st.skills
            if eq.enabled
            for sn in eq.supports
            if sn in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS
        }
        trials: list[tuple[sim.BuildState, sim.SimResult]] = []
        for idx, heq in enumerate(best_st.skills):
            if not heq.enabled or len(heq.supports) >= max_sups:
                continue
            if not cat.load_skill_spec(heq.name).is_persistent:
                continue
            host_rem = min(rem1 if 1 in heq.weapon_sets else 1e9, rem2 if 2 in heq.weapon_sets else 1e9)
            if host_rem < 10.0 - 1e-6:
                continue
            others = [e.supports for e in best_st.skills if e.name != heq.name]
            l_ps = sks.datamined_legal_supports(
                heq.name,
                char_lv=stg.char_lv,
                max_support_tier=stg.max_support_tier,
                allow_lineage=stg.allow_lineage,
                candidate_pool=PERSISTENT_SPIRIT_SUPPORTS,
                other_skills_supports=others,
            )
            used_fams_fp = {f for s0 in heq.supports for f in _support_gem_families(s0)}
            for psn in l_ps:
                if (
                    psn in heq.supports
                    or psn in used_ps
                    or any(f in used_fams_fp for f in _support_gem_families(psn))
                    or (has_ci_fp and psn in ci_dead_fp)
                    or (_is_lineage_support(sup_cat_fp, psn) and not _lineage_price_within_budget(psn, stg))
                    or float(mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS[psn]["spirit"]) > host_rem + 1e-6
                ):
                    continue
                cand = copy.copy(best_st)
                sks_new = list(best_st.skills)
                sks_new[idx] = replace(heq, supports=(*heq.supports, psn))
                cand.skills = tuple(sks_new)
                if _is_lineage_support(sup_cat_fp, psn) and not _whole_build_cost_within_budget(cand, stg)[0]:
                    continue
                cres = sim.evaluate_build_state(cand)
                if not cres.legal or not sp_ok(cres):
                    continue
                cw1, bw1 = cres.ws1_stats, best_res.ws1_stats
                cw2, bw2 = cres.ws2_stats, best_res.ws2_stats
                s_gain = (
                    len(cres.violations) == len(best_res.violations)
                    and _fun_criteria_met(cres) >= _fun_criteria_met(best_res)
                    and cres.objective >= best_res.objective - 1e-6
                    and (
                        cw1.mana_regen_s > bw1.mana_regen_s + 0.1
                        or cw2.mana_regen_s > bw2.mana_regen_s + 0.1
                        or cw1.life_regen_s > bw1.life_regen_s + 0.1
                        or cw2.life_regen_s > bw2.life_regen_s + 0.1
                        or cw1.life_on_kill_pct > bw1.life_on_kill_pct + 0.1
                        or cw2.life_on_kill_pct > bw2.life_on_kill_pct + 0.1
                        or float(getattr(cw1, "life_flask_rec_inc_pct", 0.0))
                        > float(getattr(bw1, "life_flask_rec_inc_pct", 0.0)) + 0.1
                        or float(getattr(cw2, "life_flask_rec_inc_pct", 0.0))
                        > float(getattr(bw2, "life_flask_rec_inc_pct", 0.0)) + 0.1
                        or cw1.accuracy > bw1.accuracy + 1.0
                        or cw2.accuracy > bw2.accuracy + 1.0
                    )
                )
                if _is_strictly_better(cres, best_res, tol=1e-6, min_fun=min_fun) or s_gain:
                    trials.append((cand, cres))
        if not trials:
            break
        best_cand, best_cres = max(
            trials,
            key=lambda t: (
                (_fun_gate_ok(t[1], min_fun) if min_fun > 0 else True),
                (_fun_criteria_met(t[1]) if min_fun > 0 else 0),
                t[1].objective,
                (t[1].ws1_stats.mana_regen_s - best_res.ws1_stats.mana_regen_s)
                + (t[1].ws2_stats.mana_regen_s - best_res.ws2_stats.mana_regen_s)
                + (t[1].ws1_stats.life_regen_s - best_res.ws1_stats.life_regen_s)
                + (t[1].ws2_stats.life_regen_s - best_res.ws2_stats.life_regen_s)
                + 2.0
                * (
                    (t[1].ws1_stats.life_on_kill_pct - best_res.ws1_stats.life_on_kill_pct)
                    + (t[1].ws2_stats.life_on_kill_pct - best_res.ws2_stats.life_on_kill_pct)
                )
                + 0.5
                * (
                    (
                        float(getattr(t[1].ws1_stats, "life_flask_rec_inc_pct", 0.0))
                        - float(getattr(best_res.ws1_stats, "life_flask_rec_inc_pct", 0.0))
                    )
                    + (
                        float(getattr(t[1].ws2_stats, "life_flask_rec_inc_pct", 0.0))
                        - float(getattr(best_res.ws2_stats, "life_flask_rec_inc_pct", 0.0))
                    )
                )
                + 0.05
                * (
                    (t[1].ws1_stats.accuracy - best_res.ws1_stats.accuracy)
                    + (t[1].ws2_stats.accuracy - best_res.ws2_stats.accuracy)
                ),
            ),
        )
        best_st, best_res = best_cand, best_cres
    return best_st, best_res


def _optimize_secondary_skill_supports(
    state: sim.BuildState, config: OptimizerConfig
) -> tuple[sim.BuildState, sim.SimResult]:
    max_sups, cur_st, cur_res, stg = (
        max(0, state.stage.max_links - 1),
        state,
        sim.evaluate_build_state(state),
        state.stage,
    )
    if max_sups <= 0:
        return cur_st, cur_res
    min_fun = int(getattr(stg, "min_fun_criteria", 0) or 0)
    sup_cat_sec = cat._support_catalog()
    non_sp = tuple(
        k
        for k in sup_cat_sec
        if k not in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS
        and (not _is_lineage_support(sup_cat_sec, k) or _lineage_price_within_budget(k, stg))
    )

    def _ev_state(cand: sim.BuildState) -> tuple[float, dict[str, Any]] | None:
        r = sim.evaluate_build_state(cand)
        return (r.objective - (0.0 if r.legal else 5.0 * len(r.violations)), {"res": r, "state": cand})

    with _ForkBatch(_ev_state, config.max_workers) as fb:
        for idx in range(len(cur_st.skills)):
            eq = cur_st.skills[idx]
            if not eq.enabled or not (
                eq.role in ("warcry", "mark", "utility", "herald", "banner", "spirit") or eq.name == "Rending Dash"
            ):
                continue
            chosen = list(eq.supports)
            other_sups = [e.supports for j, e in enumerate(cur_st.skills) if j != idx]
            ls = sks.datamined_legal_supports(
                eq.name,
                char_lv=stg.char_lv,
                max_support_tier=stg.max_support_tier,
                allow_lineage=stg.allow_lineage,
                candidate_pool=non_sp,
                other_skills_supports=other_sups,
            )
            while len(chosen) < max_sups:
                eq = cur_st.skills[idx] if idx < len(cur_st.skills) else eq
                used_fams_sec = {f for s0 in chosen for f in _support_gem_families(s0)}
                trials: list[tuple[str, sim.BuildState]] = []
                for sn in ls:
                    if sn in chosen or any(f in used_fams_sec for f in _support_gem_families(sn)):
                        continue
                    tr = copy.copy(cur_st)
                    tr.skills = (*cur_st.skills[:idx], replace(eq, supports=(*chosen, sn)), *cur_st.skills[idx + 1 :])
                    trials.append((sn, tr))
                if not trials:
                    break
                outs = fb.map([(tr,) for _, tr in trials])
                best_a: tuple[str, sim.BuildState, sim.SimResult] | None = None
                for (sn, _), out in zip(trials, outs, strict=True):
                    if out is None:
                        continue
                    _, meta = out
                    r = meta["res"]
                    if (
                        _is_lineage_support(sup_cat_sec, sn)
                        and not _whole_build_cost_within_budget(meta["state"], stg)[0]
                    ):
                        continue
                    if r.legal and _is_strictly_better(
                        r,
                        best_a[2] if best_a else cur_res,
                        tol=1e-5,
                        min_fun=min_fun,
                    ):
                        best_a = (sn, meta["state"], r)
                if best_a is None:
                    break
                chosen.append(best_a[0])
                cur_st, cur_res = best_a[1], best_a[2]
                eq = cur_st.skills[idx] if idx < len(cur_st.skills) else eq
    return cur_st, cur_res


# ===========================================================================
# 5. Jewels, Anoints, Hygiene & Exact Passive Tree + WS Split
# ===========================================================================

_J_TOKS = _toks(
    "life es evasion armour crit attack speed phys melee ele dagger sword aoe mana acc rare_unique leech cdr "
    "chaos fire cold light bleed ignite poison rage deflect block spirit spell cast minion totem bow "
    "crossbow spear mace axe staff wand ward duration mom flask cost"
)


def _build_has_minion_skills(state: sim.BuildState) -> bool:
    """True if any enabled skill on ``state`` is a minion or companion skill."""
    for eq in state.skills:
        if not eq.enabled:
            continue
        nm_low = eq.name.lower()
        if any(
            tok in nm_low
            for tok in ("minion", "skeleton", "zombie", "spectre", "golem", "skeletal", "companion", "summon")
        ):
            return True
        try:
            meta = gm.get_gem_meta(eq.name)
        except KeyError:
            continue
        if meta is None:
            continue
        meta_toks = {
            str(t).lower()
            for t in (
                *(getattr(meta, "tags", ()) or ()),
                *(getattr(meta, "categories", ()) or ()),
                *(getattr(meta, "lower_skill_types", ()) or ()),
            )
        }
        if "minion" in meta_toks or "companion" in meta_toks:
            return True
    return False


def _state_mana_is_tight(state: sim.BuildState, res: sim.SimResult | None = None) -> bool:
    """True if any combat context fails mana_ok, has drain deficit, or dips below 25% pool."""
    if res is None:
        return False
    if bool(res.ws1_stats.blood_magic) and bool(res.ws2_stats.blood_magic):
        return False
    for rep in (res.boss, res.clear, res.expedition):
        if not rep.mana_ok:
            return True
        mr = rep.mana_report
        if mr is not None and (mr.total_drain_deficit > 0.0 or float(mr.min_pct_exact) < 25.0):
            return True
    return False


@functools.lru_cache(maxsize=64)
def _placeholder_rare_jewel_template(
    tier_key: str, base_type: Literal["Ruby", "Emerald", "Sapphire"], max_mods: int, roll_q: float
) -> tuple[je.RareJewelMod, ...]:
    pool = je.load_standard_rare_jewel_pool().get(base_type, {})
    if not pool:
        return ()
    p_toks, s_toks = (
        _toks("phys melee attack es evasion armour ele dagger sword rage"),
        _toks("attack_speed crit speed aoe mana life rage"),
    )
    prefs = [k for k, sp in pool.items() if sp.affix_type == "prefix" and any(t in k for t in p_toks)]
    suffs = [k for k, sp in pool.items() if sp.affix_type == "suffix" and any(t in k for t in s_toks)]
    picked: list[je.RareJewelMod] = []
    for mk in (*prefs[:2], *suffs[:2]):
        if len(picked) >= max_mods:
            break
        sp_m = pool[mk]
        v = round(sp_m.min_val + (sp_m.max_val - sp_m.min_val) * roll_q, 2)
        v = float(int(v)) if sp_m.max_val - sp_m.min_val >= 2.0 else v
        tj = je.recompute_standard_rare_jewel(
            je.StandardRareJewel(base_type, "0", (*picked, je.RareJewelMod(mk, v, sp_m.affix_type, roll_q)))
        )
        if not rp.validate_jewel_roll_realism(tj, tier_key):
            picked = list(tj.mods)
    return tuple(picked)


def _jewel_budget_for_stage(stage: StageSpec, *, placeholder: bool = False) -> tuple[int, float]:
    d = 0.05 if placeholder else 0.0
    if stage.is_campaign:
        return rp.CAMPAIGN_JEWEL_MAX_MODS, 0.50 - d
    if stage.tier == "early":
        return rp.EARLY_JEWEL_MAX_MODS, 0.50 - d
    if stage.tier == "mid":
        return 3, 0.55 - d
    if stage.tier == "late":
        return 3, 0.65 - d
    return (3 if placeholder else 4), 0.75 - d


def _placeholder_jewel_for_stage(stage: StageSpec, socket_nid: str, spec: BuildSpec) -> je.Jewel | None:
    if stage.act_num == 1:
        return None
    tk = f"act{stage.act_num}" if stage.act_num is not None else stage.tier
    mm, rq = _jewel_budget_for_stage(stage, placeholder=True)
    bt: Literal["Ruby", "Emerald", "Sapphire"] = (
        "Ruby"
        if any(k in " ".join(spec.allowed_weapon_classes).lower() for k in ("sword", "mace", "axe"))
        else "Emerald"
    )
    mods = _placeholder_rare_jewel_template(tk, bt, mm, rq)
    return je.StandardRareJewel(bt, str(socket_nid), mods) if mods else None


def _sync_socket_jewels(state: sim.BuildState) -> dict[str, je.Jewel]:
    if state.stage.act_num == 1:
        return {}
    socks = {
        str(n) for n in (*state.shared_nodes, *state.ws1_nodes, *state.ws2_nodes, *state.ws3_nodes)
    } & je.get_default_geometry().regular_jewel_sockets
    out = {sid: jw for sid, jw in state.jewels.items() if sid in socks}
    for sid in _sorted_nodes(socks):
        if sid not in out and (ph := _placeholder_jewel_for_stage(state.stage, sid, state.spec)) is not None:
            out[sid] = ph
    return out


def _jewel_roll_value(spec: Any, rq: float) -> float:
    lo = float(getattr(spec, "min_val", 0.0))
    hi = float(getattr(spec, "max_val", lo))
    return _roll_value_in_range(lo, hi, rq)


def _time_lost_grant(spec: Any, rq: float, *, base_type: str, is_desecrated: bool = False) -> je.TimeLostGrant:
    grants_pool = je.get_time_lost_mod_specs(base_type, desecrated_only=is_desecrated)
    same = [
        s
        for s in grants_pool
        if s.name == spec.name
        and s.mod_family == spec.mod_family
        and s.target == spec.target
        and s.affix_type == spec.affix_type
    ]
    desc_match = spec.description if (len(same) != 1 or is_desecrated) else ""
    return je.TimeLostGrant(
        stat_key=spec.canonical_stat_key,
        value=_jewel_roll_value(spec, rq),
        affix_type=spec.affix_type,
        target=spec.target,
        name=spec.name,
        mod_family=spec.mod_family,
        description_match=desc_match,
    )


def _time_lost_spec_rank(
    spec: Any,
    *,
    state: sim.BuildState,
    target: str,
    mana_tight: bool = False,
    has_minions: bool | None = None,
) -> float:
    low = " ".join(
        (
            str(getattr(spec, "description", "")),
            str(getattr(spec, "canonical_stat_key", "")),
            str(getattr(spec, "mod_family", "")),
            str(getattr(spec, "name", "")),
        )
    ).lower()
    if has_minions is None:
        has_minions = _build_has_minion_skills(state)
    # Heavily penalize minion/companion mods on non-minion builds so they never crowd out player crit/mana mods.
    if not has_minions and ("minion" in low or "companion" in low):
        return 0.05
    cl = state.spec.class_name.lower()
    wl = " ".join(state.spec.allowed_weapon_classes).lower()
    skill_txt = " ".join(f"{eq.name} {' '.join(eq.supports)}" for eq in state.skills if eq.enabled).lower()
    ctx = f"{cl} {wl} {skill_txt}"
    w = 0.0
    groups: tuple[tuple[tuple[str, ...], float], ...] = (
        (("attack damage", "increased attack", "melee damage", "physical damage", "phys"), 4.0),
        (("spell damage", "cast speed", "spell"), 3.0 if ("spell" in ctx or "cast" in ctx) else 0.8),
        (("critical", "crit"), 3.2 if ("crit" in ctx or "daggers" in wl or "sword" in wl) else 1.2),
        (("attack speed", "skill speed", "cast speed"), 3.5),
        (
            ("area of effect", "area"),
            2.8 if ("area" in ctx or "aoe" in ctx or "sweep" in ctx or "cyclone" in ctx) else 1.2,
        ),
        (
            ("projectile", "pierce", "fork", "chain"),
            2.4 if ("projectile" in ctx or "bow" in wl or "crossbow" in wl) else 0.2,
        ),
        (("ailment", "ignite", "bleed", "poison", "shock", "freeze", "chill"), 2.4),
        (("lightning damage", "cold damage", "fire damage", "chaos damage", "elemental damage"), 2.8),
        (("energy shield",), 2.5 if ("es" in ctx or "chaos inoculation" in ctx or "ev_es" in ctx) else 1.1),
        (("evasion",), 2.0 if ("ev" in ctx or "evasion" in ctx) else 0.8),
        (("armour",), 2.0 if ("armour" in ctx or "ar" in ctx or "shield" in ctx) else 0.8),
        (("life regeneration", "life recoup", "life on kill", "maximum life"), 2.2),
        (
            (
                "mana cost efficiency",
                "cost efficiency",
                "mana cost",
                "mana regeneration",
                "mana regen",
                "mana on kill",
                "recouped as mana",
                "mana recoup",
                "maximum mana",
                "mana leeched",
                "mana_cost_to_life",
                "mana_cost_efficiency",
                "recover_mana_on_kill",
            ),
            4.2 if mana_tight else 2.0,
        ),
        (("resistance",), 1.8),
        (("movement", "speed"), 2.0),
        (
            ("spirit",),
            2.7
            if any(sp.reservation_spirit > 0 for sp in (cat.load_skill_spec(e.name) for e in state.skills if e.enabled))
            else 1.5,
        ),
        (
            ("rage", "warcry", "banner", "glory"),
            1.8 if any(k in ctx for k in ("rage", "warcry", "banner", "melee")) else 0.7,
        ),
        (("flask", "charm"), 2.4 if mana_tight else 1.1),
        (("accuracy",), 1.2),
        (("stun", "freeze buildup", "pin", "daze"), 0.7),
        (("thorns", "light radius", "item rarity", "gold", "experience"), 0.05),
        (("block",), 1.0 if "shield" in wl or "buckler" in wl else 0.4),
    )
    for keys, weight in groups:
        if any(k in low for k in keys):
            w += weight
    if target == "notable":
        w *= 1.15
    # Prefer broader multiplicative/effect modifiers over narrow single-condition stats.
    if "increased effect" in low or "effect" in str(getattr(spec, "canonical_stat_key", "")):
        w *= 1.15
    return w


def _build_time_lost_candidates(
    state: sim.BuildState,
    sid: str,
    tk: str,
    rq: float,
    cfg: OptimizerConfig,
    *,
    mana_tight: bool = False,
) -> list[je.TimeLostJewel]:
    if state.stage.is_campaign:
        return []
    has_minions = _build_has_minion_skills(state)
    cap = float(rp.TIME_LOST_EFFECT_CAP.get(state.stage.tier, 20.0))
    is_full = cfg.mode == "full"
    out: list[je.TimeLostJewel] = []
    seen: set[tuple[Any, ...]] = set()

    def _add(jw: je.TimeLostJewel) -> None:
        key = (
            jw.base_type,
            jw.radius_tier,
            jw.small_effect_pct,
            jw.notable_effect_pct,
            tuple((g.stat_key, g.value, g.affix_type, g.target) for g in (*jw.small_grants, *jw.notable_grants)),
            (jw.desecrated_mod.stat_key, jw.desecrated_mod.value) if jw.desecrated_mod else None,
        )
        if key in seen:
            return
        seen.add(key)
        if jw.validate_affixes() or rp.validate_jewel_roll_realism(jw, tk):
            return
        out.append(jw)

    for bt_ in ("Emerald", "Ruby", "Sapphire", "Diamond"):
        if not is_full and bt_ == "Diamond":
            continue
        pool = je.get_time_lost_mod_specs(bt_)
        des_pool = je.get_time_lost_mod_specs(bt_, desecrated_only=True)
        ranked_notable = sorted(
            (sp for sp in pool if sp.target == "notable"),
            key=lambda sp: (
                -_time_lost_spec_rank(
                    sp, state=state, target="notable", mana_tight=mana_tight, has_minions=has_minions
                ),
                sp.name,
            ),
        )
        ranked_small = sorted(
            (sp for sp in pool if sp.target == "small"),
            key=lambda sp: (
                -_time_lost_spec_rank(sp, state=state, target="small", mana_tight=mana_tight, has_minions=has_minions),
                sp.name,
            ),
        )
        sel_n_p = [sp for sp in ranked_notable if sp.affix_type == "prefix"][: (3 if is_full else 2)]
        sel_n_s = [sp for sp in ranked_notable if sp.affix_type == "suffix"][: (2 if is_full else 1)]
        sel_s_p = [sp for sp in ranked_small if sp.affix_type == "prefix"][: (3 if is_full else 2)]
        sel_s_s = [sp for sp in ranked_small if sp.affix_type == "suffix"][: (2 if is_full else 1)]
        des_sorted = sorted(
            des_pool,
            key=lambda sp: (
                -_time_lost_spec_rank(
                    sp, state=state, target=sp.target, mana_tight=mana_tight, has_minions=has_minions
                ),
                sp.name,
            ),
        )
        sel_des = des_sorted[: (2 if is_full else 1)]
        if mana_tight:
            for sp_d in des_sorted:
                if getattr(sp_d, "canonical_stat_key", "") == "mana_cost_efficiency" and sp_d not in sel_des:
                    sel_des.append(sp_d)
                    break

        # 1) Small radius: can hold 2 prefixes + 2 suffixes; of Potency/Supremacy are suffixes.
        for eff_kind in ("both", "notable", "small"):
            small_eff = cap if eff_kind in ("both", "small") else 0.0
            notable_eff = cap if eff_kind in ("both", "notable") else 0.0
            suffix_slots = 2 - (1 if small_eff > 0 else 0) - (1 if notable_eff > 0 else 0)
            # Prefer one notable prefix + one small prefix when both fit.
            p_options = []
            if sel_n_p:
                p_options.append([sel_n_p[0]])
            if sel_s_p:
                p_options.append([sel_s_p[0]])
            if len(sel_n_p) > 1:
                p_options.append([sel_n_p[0], sel_n_p[1]])
            if sel_n_p and sel_s_p:
                p_options.append([sel_n_p[0], sel_s_p[0]])
            suffix_grants: list[list[Any]] = []
            if suffix_slots >= 1:
                if sel_n_s:
                    suffix_grants.append([sel_n_s[0]])
                if sel_s_s:
                    suffix_grants.append([sel_s_s[0]])
            if suffix_slots >= 2 and len(sel_n_s) + len(sel_s_s) >= 2:
                suffix_grants.append([*sel_n_s[:1], *sel_s_s[:1]])
            if not suffix_grants or suffix_slots == 0:
                suffix_grants.append([])
            for plist in p_options[: (4 if is_full else 2)]:
                seen_fams: set[str] = set()
                grants_p: list[list[je.TimeLostGrant]] = [[]]
                for sp in plist:
                    if sp.mod_family in seen_fams:
                        continue
                    seen_fams.add(sp.mod_family)
                    g = _time_lost_grant(sp, rq, base_type=bt_)
                    grants_p = [lst + [g] for lst in grants_p]
                for slist in suffix_grants[: (3 if is_full else 1)]:
                    seen_fams_s = set(seen_fams)
                    grants_s: list[list[je.TimeLostGrant]] = [[]]
                    for sp in slist:
                        if sp.mod_family in seen_fams_s:
                            continue
                        seen_fams_s.add(sp.mod_family)
                        g = _time_lost_grant(sp, rq, base_type=bt_)
                        grants_s = [lst + [g] for lst in grants_s]
                    for gp in grants_p:
                        for gs_lst in grants_s:
                            all_g = [*gp, *gs_lst]
                            if sum(1 for g in all_g if g.affix_type == "prefix") > 2:
                                continue
                            if sum(1 for g in all_g if g.affix_type == "suffix") > 2:
                                continue
                            p_grants = tuple(g for g in all_g if g.affix_type == "prefix")
                            s_grants = tuple(g for g in all_g if g.affix_type == "suffix")
                            try:
                                jw = je.TimeLostJewel(
                                    base_type=bt_,  # type: ignore[arg-type]
                                    socket_nid=sid,
                                    radius_tier="small",
                                    small_effect_pct=small_eff,
                                    notable_effect_pct=notable_eff,
                                    small_grants=tuple(g for g in (*p_grants, *s_grants) if g.target == "small"),
                                    notable_grants=tuple(g for g in (*p_grants, *s_grants) if g.target == "notable"),
                                )
                            except ValueError:
                                continue
                            _add(jw)

        # 2) Medium / Large radius: radius prefix + one effect suffix + one/two grants/desecrated.
        radii = (
            ("medium",) if state.stage.tier in ("early", "mid") else (("medium", "large") if is_full else ("medium",))
        )
        for radius in radii:
            for eff_kind in ("both", "notable", "small"):
                small_eff = cap if eff_kind in ("both", "small") else 0.0
                notable_eff = cap if eff_kind in ("both", "notable") else 0.0
                for gspec in (sel_n_p + sel_s_p + sel_n_s + sel_s_s)[: (5 if is_full else 2)]:
                    g1 = _time_lost_grant(gspec, rq, base_type=bt_)
                    grants = [g1]
                    for des in [None, *sel_des[:1]] if (is_full and sel_des) else [None]:
                        dg = _time_lost_grant(des, rq, base_type=bt_, is_desecrated=True) if des is not None else None
                        gs_all = [*grants, *([dg] if dg is not None else [])]
                        try:
                            jw = je.TimeLostJewel(
                                base_type=bt_,  # type: ignore[arg-type]
                                socket_nid=sid,
                                radius_tier=radius,  # type: ignore[arg-type]
                                small_effect_pct=small_eff,
                                notable_effect_pct=notable_eff,
                                small_grants=tuple(g for g in gs_all if g.target == "small"),
                                notable_grants=tuple(g for g in gs_all if g.target == "notable"),
                                desecrated_mod=dg,
                            )
                        except ValueError:
                            continue
                        _add(jw)

    # Keep a bounded, high-value candidate set sorted by heuristic rank.
    def _rank(j: je.TimeLostJewel) -> float:
        score = 0.0
        if j.small_effect_pct > 0:
            score += 5.0 + j.small_effect_pct / 10.0
        if j.notable_effect_pct > 0:
            score += 5.0 + j.notable_effect_pct / 10.0
        for g in (*j.small_grants, *j.notable_grants):
            sp = je.resolve_time_lost_grant_spec(g, base_type=j.base_type)
            if sp is not None:
                score += _time_lost_spec_rank(sp, state=state, target=g.target) * (
                    1.6 if g.target == "notable" else 0.8
                )
        if j.desecrated_mod is not None:
            sp = je.resolve_time_lost_grant_spec(j.desecrated_mod, base_type=j.base_type, is_desecrated=True)
            if sp is not None:
                score += _time_lost_spec_rank(sp, state=state, target=sp.target) * 1.2
        if j.base_type == "Diamond":
            score *= 1.08
        if j.radius_tier == "large":
            score *= 0.95
        return score

    cap_n = 18 if cfg.mode == "full" else 6
    return sorted(out, key=_rank, reverse=True)[:cap_n]


def _select_from_nothing_notables(
    state: sim.BuildState,
    keystone_name: str,
    geom: Any,
    *,
    max_pick: int = 2,
    weights: Mapping[str, float] | None = None,
    dead_nodes: frozenset[str] | set[str] | None = None,
) -> tuple[str, ...]:
    """Select up to ``max_pick`` legal, build-relevant disconnected notables around ``keystone_name``."""
    try:
        avail = set(geom.from_nothing_allocatable(keystone_name, ascendancy_id=state.ascendancy_id))
    except (KeyError, ValueError):
        return ()
    alloc_base = {str(n) for n in (*state.shared_nodes, *state.ws1_nodes, *state.ws2_nodes, *state.ws3_nodes)}
    dead_s = (
        dead_nodes if dead_nodes is not None else dead_archetype_node_ids(state.spec, state.skills, items=state.items)
    )
    avail -= alloc_base | set(dead_s) | set(scoring.BANNED_PLAYFEEL_KEYSTONES)
    if state.anoint_node:
        avail.discard(str(state.anoint_node))
    if not avail:
        return ()
    if weights is None:
        _, ns = _preparsed_tree_node_stats(
            state.spec.class_name,
            state.ascendancy_id,
            state.spec.tree_root,
            state.spec.build_id,
            state.spec.allowed_weapon_classes,
        )
        w_map: Mapping[str, float] = _node_weights_fallback(ns)
    else:
        w_map = weights
    notables = [n for n in avail if geom.nodes.get(n, {}).get("isNotable")]
    notables.sort(
        key=lambda n: (
            -float(w_map.get(n, 0.0)),
            -len(geom.nodes.get(n, {}).get("stats") or ()),
            _node_sort_key(n),
        )
    )
    return tuple(notables[: max(0, int(max_pick))])


def _trim_weakest_connected_leaves(
    shared_nodes: Sequence[str],
    ws1_nodes: Sequence[str],
    ws2_nodes: Sequence[str],
    ws3_nodes: Sequence[str],
    graph: tg.TreeGraph,
    root: str,
    need_trim: int,
    weights: Mapping[str, float],
    required_nodes: Iterable[str],
) -> tuple[str, ...] | None:
    """Trim ``need_trim`` weakest non-required leaves from ``shared_nodes`` preserving connectivity and hygiene."""
    cur_sh = {str(n) for n in shared_nodes}
    if need_trim <= 0:
        return tuple(_sorted_nodes(cur_sh))
    w1 = {str(n) for n in ws1_nodes}
    w2 = {str(n) for n in ws2_nodes}
    w3 = {str(n) for n in ws3_nodes}
    req = {str(n) for n in required_nodes} | {str(root)}

    def _hyg_cnt(ns: set[str]) -> int:
        if not ns:
            return 0
        h = ta.audit_attribute_node_hygiene(ns, graph.adj, graph.eff_nodes, root=root)
        return len(h.dead_end_attrs) + len(h.redundant_attrs) + len(h.zero_notable_sub_attrs)

    base_h1 = _hyg_cnt(cur_sh | w1)
    base_h2 = _hyg_cnt(cur_sh | w2)

    for step in range(int(need_trim)):
        rem = int(need_trim) - step
        cur_h_tot = _hyg_cnt(cur_sh | w1) + _hyg_cnt(cur_sh | w2)
        best_u: str | None = None
        best_key: tuple[int, int, int, float, int] | None = None
        for u in sorted(cur_sh - req, key=_node_sort_key):
            cand_sh = cur_sh - {u}
            if not prog.verify_connected(cand_sh, root, graph.adj):
                continue
            if w1 and not prog.verify_connected(cand_sh | w1, root, graph.adj):
                continue
            if w2 and not prog.verify_connected(cand_sh | w2, root, graph.adj):
                continue
            if w3 and not prog.verify_connected(cand_sh | w3, root, graph.adj):
                continue
            h1 = _hyg_cnt(cand_sh | w1)
            h2 = _hyg_cnt(cand_sh | w2)
            h_tot = h1 + h2
            if rem == 1 and (h1 > base_h1 or h2 > base_h2):
                continue
            if rem >= 2 and h_tot > cur_h_tot + 2:
                continue
            nd = graph.eff_nodes.get(u, {})
            key = (
                h_tot,
                1 if nd.get("isKeystone") else 0,
                1 if nd.get("isNotable") else 0,
                float(weights.get(u, 0.0)),
                _node_sort_key(u),
            )
            if best_key is None or key < best_key:
                best_key = key
                best_u = u
        if best_u is None:
            return None
        cur_sh.remove(best_u)

    if _hyg_cnt(cur_sh | w1) > base_h1 or _hyg_cnt(cur_sh | w2) > base_h2:
        return None
    return tuple(_sorted_nodes(cur_sh))


def _apply_from_nothing_allocation(
    base_state: sim.BuildState,
    fnj: je.FromNothingJewel | je.ControlledMetamorphosisJewel,
    sid: str,
    disc_nodes: Sequence[str],
    geom: Any,
    *,
    graph: tg.TreeGraph | None = None,
    weights: Mapping[str, float] | None = None,
    prev_result: UnifiedStageResult | None = None,
) -> sim.BuildState | None:
    """Pair a disconnected-allocation jewel (From Nothing / Controlled Metamorphosis) with ``disc_nodes``."""
    disc_t = tuple(_sorted_nodes({str(n) for n in disc_nodes}))
    if not disc_t:
        return None
    if graph is None or weights is None:
        g_loc, ns_loc = _preparsed_tree_node_stats(
            base_state.spec.class_name,
            base_state.ascendancy_id,
            base_state.spec.tree_root,
            base_state.spec.build_id,
            base_state.spec.allowed_weapon_classes,
        )
        graph = graph or g_loc
        weights = weights if weights is not None else _node_weights_fallback(ns_loc)

    # Preserve disconnected nodes unlocked by OTHER equipped jewels (if any), and add fnj's selections.
    other_unlocked: set[str] = set()
    for osid, ojw in base_state.jewels.items():
        if osid == sid:
            continue
        if isinstance(ojw, je.FromNothingJewel):
            try:
                other_unlocked.update(
                    geom.from_nothing_allocatable(ojw.keystone_name, ascendancy_id=base_state.ascendancy_id)
                )
            except (KeyError, ValueError):
                pass
        elif isinstance(ojw, je.ControlledMetamorphosisJewel):
            try:
                other_unlocked.update(
                    geom.controlled_metamorphosis_allocatable(
                        ojw.socket_nid, ojw.ring_name, ascendancy_id=base_state.ascendancy_id
                    )
                )
            except (KeyError, ValueError):
                pass
    kept_other_disc = {str(n) for n in base_state.disconnected_nodes} & other_unlocked
    new_disc = tuple(_sorted_nodes(kept_other_disc | set(disc_t)))
    base_alloc = {
        str(n) for n in (*base_state.shared_nodes, *base_state.ws1_nodes, *base_state.ws2_nodes, *base_state.ws3_nodes)
    }
    if set(new_disc) & base_alloc:
        return None

    eff_budget = _eff_passive_budget(base_state.stage, base_state.asc_nodes, graph)
    ws_max = max(len(base_state.ws1_nodes), len(base_state.ws2_nodes), len(base_state.ws3_nodes))
    need_trim = len(base_state.shared_nodes) + len(new_disc) + ws_max - eff_budget
    max_respec = base_state.stage.max_respec_from_prev
    if need_trim > 0:
        if max_respec is not None and (int(max_respec) == 0 or need_trim > int(max_respec)):
            return None
        req_nodes: set[str] = {str(base_state.spec.tree_root), str(sid)}
        req_nodes.update({str(n) for n in base_state.shared_nodes} & geom.regular_jewel_sockets)
        if sim.KS_CHAOS_INOCULATION in set(base_state.shared_nodes):
            req_nodes.add(sim.KS_CHAOS_INOCULATION)
        trimmed_sh = _trim_weakest_connected_leaves(
            base_state.shared_nodes,
            base_state.ws1_nodes,
            base_state.ws2_nodes,
            base_state.ws3_nodes,
            graph,
            base_state.spec.tree_root,
            need_trim,
            weights,
            req_nodes,
        )
        if trimmed_sh is None:
            return None
    else:
        trimmed_sh = tuple(_sorted_nodes(base_state.shared_nodes))

    tr = copy.copy(base_state)
    tr.shared_nodes = trimmed_sh
    tr.disconnected_nodes = new_disc
    tr.jewels = {**base_state.jewels, sid: fnj}
    tr_alloc = {str(n) for n in (*tr.shared_nodes, *tr.ws1_nodes, *tr.ws2_nodes, *tr.ws3_nodes)}
    removed_nodes = set(base_state.shared_nodes) - set(tr.shared_nodes)
    if removed_nodes:
        pruned_tm = {k: v for k, v in base_state.travel_map.items() if k in tr_alloc}
        tr.travel_map = pruned_tm
        if removed_nodes & set(base_state.travel_map):
            mf_fn = _remaining_travel_flips(prev_result, tr) if prev_result is not None else max_respec
            tr.travel_map = _plan_travel_map_for_state(
                tr,
                prev_travel_map=(prev_result.state.travel_map if prev_result is not None else pruned_tm),
                lock_prev_travel=(max_respec == 0),
                max_travel_flips=mf_fn,
            )
    if max_respec is not None:
        ref_st = prev_result.state if prev_result is not None else base_state
        if _total_stage_respec(ref_st, tr) > int(max_respec):
            return None

    rep = geom.validate_disconnected_allocations(
        tr_alloc,
        new_disc,
        list(tr.jewels.values()),
        ascendancy_id=tr.ascendancy_id,
    )
    if not rep.valid:
        return None
    if tr.stage.tier in je.TIER_JEWEL_BUDGETS:
        lv = je.validate_jewel_loadout(
            list(tr.jewels.values()),
            tier=tr.stage.tier,
            allocated_nodes=tr_alloc,
            geom=geom,
            disconnected_nodes=new_disc,
            ascendancy_id=tr.ascendancy_id,
            enforce_obtainability=True,
        )
        if not lv.valid:
            return None
    return tr


def _compute_live_jewel_node_weights(
    state: sim.BuildState,
    graph: tg.TreeGraph,
    node_stats: Mapping[str, Mapping[str, float]],
    *,
    candidate_nids: Iterable[str] | None = None,
) -> dict[str, float]:
    """Compute real-simulator smooth log-Jacobian node weights for From Nothing / Controlled Metamorphosis ranking."""
    try:
        br = sim.evaluate_build_state(state, relax_attrs=True)
    except (KeyError, ValueError, RuntimeError, TypeError):
        return _node_weights_fallback(node_stats)

    base_fatal = {
        v
        for v in br.violations
        if ("Spirit over-reserved" in v or "fatal 1-Life bypass" in v or "self-life drain unsustainable" in v)
    }

    def _metrics_of(r: sim.SimResult) -> dict[str, float]:
        pool = max(1.0, float(min(r.defense_ws1.total_hit_pool, r.defense_ws2.total_hit_pool)))
        regen = max(1.0, float(min(r.ws1_stats.mana_regen_s, r.ws2_stats.mana_regen_s)))
        m_val = 0.25 * math.log(regen)
        for rep in (r.boss, r.clear, r.expedition):
            mr = rep.mana_report
            if mr is not None:
                m_val += 0.50 * (float(mr.min_pct_exact) / 100.0)
                if mr.total_drain_deficit > 0.0:
                    m_val -= 0.50 * math.log1p(float(mr.total_drain_deficit) / max(1.0, float(mr.pool_max)))
        return {
            "boss": max(1.0, float(r.boss.dps)),
            "clear": max(1.0, float(r.clear.dps)),
            "exp_clear": max(1.0, float(r.expedition.dps)),
            "pool": pool,
            "ehp": max(1.0, float(r.pob_ehp_est)),
            "mana": m_val,
            "move_speed": float(r.ws1_stats.move_speed_pct),
        }

    base_m = _metrics_of(br)
    if candidate_nids is not None:
        target_ns = {str(n): node_stats[str(n)] for n in candidate_nids if str(n) in node_stats and node_stats[str(n)]}
    else:
        target_ns = {nid: sd for nid, sd in node_stats.items() if sd and graph.eff_nodes.get(nid, {}).get("isNotable")}
    if not target_ns:
        return _node_weights_fallback(node_stats)

    probe_cache: dict[tuple[tuple[str, float], ...], Mapping[str, float] | None] = {}

    def _delta(dm: Mapping[str, float]) -> Mapping[str, float] | None:
        if not dm:
            return base_m
        ck = tuple(sorted((str(k), round(float(v), 6)) for k, v in dm.items()))
        if ck in probe_cache:
            return probe_cache[ck]
        try:
            rp_sim = sim.evaluate_build_state(state, extra_tree_stats=dm, relax_attrs=True)
        except (KeyError, ValueError, RuntimeError, TypeError):
            probe_cache[ck] = None
            return None
        for v in rp_sim.violations:
            if (
                "Spirit over-reserved" in v or "fatal 1-Life bypass" in v or "self-life drain unsustainable" in v
            ) and v not in base_fatal:
                probe_cache[ck] = None
                return None
        out_m = _metrics_of(rp_sim)
        probe_cache[ck] = out_m
        return out_m

    try:
        jac, _ = ets.compute_smooth_stat_jacobian(target_ns, _delta)
        idx_g = ets.IndexedTreeGraph.from_tree_graph(graph, str(state.spec.tree_root))
        w_vec = ets.score_all_nodes_from_jacobian(idx_g, node_stats, jac, allow_sockets=True)
        return {nid: float(w_vec[i]) for i, nid in enumerate(idx_g.idx_to_nid)}
    except (KeyError, ValueError, RuntimeError, TypeError):
        return _node_weights_fallback(node_stats)


def _jewel_res_delta(jw: je.Jewel) -> tuple[float, float, float]:
    """Return approximate ``(fire_res, cold_res, light_res)`` delta for MMKP jewel screening."""
    if isinstance(jw, je.ControlledMetamorphosisJewel):
        ep_v = float(getattr(jw, "all_ele_res_penalty", 0.0) or 0.0)
        return (ep_v, ep_v, ep_v)
    if isinstance(jw, je.StandardRareJewel):
        fr = cr = lr = 0.0
        for m in jw.mods:
            sk = m.stat_key
            if sk == "all_ele_res":
                fr += float(m.value)
                cr += float(m.value)
                lr += float(m.value)
            elif sk == "fire_res":
                fr += float(m.value)
            elif sk == "cold_res":
                cr += float(m.value)
            elif sk == "light_res":
                lr += float(m.value)
        return (fr, cr, lr)
    return (0.0, 0.0, 0.0)


def _build_unique_jewel_candidates(
    state: sim.BuildState,
    sid: str,
    tk: str,
    rq: float,
    used: set[str],
    cfg: OptimizerConfig,
    *,
    from_nothing_plans: dict[tuple[str, str], list[tuple[str, ...]]] | None = None,
    from_nothing_states: dict[tuple[str, str, tuple[str, ...]], sim.BuildState] | None = None,
    node_weights: Mapping[str, float] | None = None,
    mana_tight: bool = False,
) -> list[je.Jewel]:
    if state.stage.is_campaign:
        return []
    geom = je.get_default_geometry()
    cands: list[je.Jewel] = []

    def _valid_one(jw: je.Jewel) -> bool:
        if jw.family in used and getattr(jw, "unique_limit", None) == 1:
            return False
        if rp.validate_jewel_roll_realism(jw, tk):
            return False
        return not je.validate_jewel_mechanics(jw, geom=geom)

    if "prism_of_belief" not in used:
        raw_max = int(rp.PRISM_OF_BELIEF_MAX_LEVEL.get(state.stage.tier, 3))
        mb = max(1, raw_max)
        skills_ranked = list(
            dict.fromkeys(
                e.name
                for e in sorted(
                    (e for e in state.skills if e.enabled),
                    key=lambda e: (0 if e.role == "boss" else (1 if e.role == "clear" else 2), e.name),
                )
            )
        )
        for pn in skills_ranked[: (6 if cfg.mode == "full" else 2)]:
            for b in (mb, max(1, mb - 1)):
                pj = je.PrismOfBeliefJewel(pn, b, sid)
                if _valid_one(pj):
                    cands.append(pj)
                    break

    if "against_the_darkness" not in used:
        has_ci = sim.KS_CHAOS_INOCULATION in {str(n) for n in state.shared_nodes}
        if has_ci:
            pairs = [
                ("notable_extra_cold", "notable_extra_chaos"),
                ("notable_extra_cold", "small_flat_es"),
                ("notable_extra_chaos", "small_flat_es"),
                ("notable_pct_dex", "notable_pct_int"),
                ("notable_extra_cold", "notable_extra_lightning"),
                ("notable_extra_fire", "notable_extra_chaos"),
                ("notable_extra_cold", "notable_pct_int"),
                ("notable_spirit", "small_flat_es"),
                ("notable_pct_str", "notable_pct_int"),
                ("small_flat_es", "small_flat_mana"),
            ]
            pairs = [p for p in pairs if "small_flat_life" not in p]
        else:
            pairs = [
                ("notable_extra_cold", "notable_extra_chaos"),
                ("notable_extra_lightning", "notable_extra_chaos"),
                ("notable_spirit", "notable_extra_cold"),
                ("notable_spirit", "notable_extra_lightning"),
                ("notable_spirit", "notable_extra_fire"),
                ("notable_spirit", "notable_extra_chaos"),
                ("notable_extra_cold", "small_flat_life"),
                ("notable_extra_lightning", "small_flat_life"),
                ("notable_extra_fire", "small_flat_life"),
                ("notable_extra_chaos", "small_flat_life"),
                ("notable_spirit", "small_flat_life"),
                ("notable_extra_cold", "notable_extra_lightning"),
                ("notable_extra_fire", "notable_extra_chaos"),
                ("notable_pct_str", "notable_pct_int"),
                ("notable_pct_dex", "notable_pct_int"),
                ("small_flat_life", "small_flat_mana"),
                ("small_cold_res", "small_chaos_res"),
                ("small_fire_res", "small_lightning_res"),
            ]
        if cfg.mode == "fast":
            pairs = pairs[:4]
        for k1, k2 in pairs:
            s1, s2 = je.AGAINST_THE_DARKNESS_MODS.get(k1), je.AGAINST_THE_DARKNESS_MODS.get(k2)
            if s1 is not None and s2 is not None:
                aj = je.AgainstTheDarknessJewel(
                    sid,
                    (
                        je.AgainstTheDarknessModRoll(k1, _jewel_roll_value(s1, rq)),
                        je.AgainstTheDarknessModRoll(k2, _jewel_roll_value(s2, rq)),
                    ),
                )
                if _valid_one(aj):
                    cands.append(aj)

    if "heart_of_the_well" not in used:
        has_minions_hotw = _build_has_minion_skills(state)
        pre_specs = list(je.HEART_OF_THE_WELL_PREFIXES.items())
        suf_specs = list(je.HEART_OF_THE_WELL_SUFFIXES.items())

        def _hotw_rank(kv: tuple[str, Any]) -> float:
            k, sp = kv
            return float(
                _time_lost_spec_rank(
                    sp, state=state, target="notable", mana_tight=mana_tight, has_minions=has_minions_hotw
                )
            ) + (0.8 if k.startswith("extra_") else 0.0)

        pre_top = [k for k, _ in sorted(pre_specs, key=_hotw_rank, reverse=True)[: (10 if cfg.mode == "full" else 3)]]
        suf_top = [k for k, _ in sorted(suf_specs, key=_hotw_rank, reverse=True)[: (10 if cfg.mode == "full" else 3)]]
        for mk_p in ("extra_fire", "attack_speed_presence", "all_max_ele_res", "instant_leech"):
            if mk_p in je.HEART_OF_THE_WELL_PREFIXES and mk_p not in pre_top:
                pre_top.append(mk_p)
        for mk_s in (
            "attack_speed",
            "cast_speed",
            "recover_mana_on_kill",
            "mana_regen_rate",
            "movement_speed",
            "rage_on_melee_hit",
        ):
            if mk_s in je.HEART_OF_THE_WELL_SUFFIXES and mk_s not in suf_top:
                suf_top.append(mk_s)
        if mana_tight:
            if "mana_cost_efficiency" in je.HEART_OF_THE_WELL_PREFIXES and "mana_cost_efficiency" not in pre_top:
                pre_top.append("mana_cost_efficiency")
            for mk_s in ("recover_mana_on_kill", "mana_regen_rate"):
                if mk_s in je.HEART_OF_THE_WELL_SUFFIXES and mk_s not in suf_top:
                    suf_top.append(mk_s)
        seed_pre = [
            (a, b)
            for a, b in (
                ("extra_chaos", "skill_speed"),
                ("extra_cold", "skill_speed"),
                ("extra_fire", "skill_speed"),
                ("extra_chaos", "extra_cold"),
                ("extra_fire", "extra_chaos"),
                ("extra_lightning", "skill_speed"),
                ("attack_speed_presence", "extra_fire"),
                ("attack_speed_presence", "all_max_ele_res"),
                ("instant_leech", "extra_chaos"),
            )
            if a in je.HEART_OF_THE_WELL_PREFIXES and b in je.HEART_OF_THE_WELL_PREFIXES
        ]
        seed_suf = [
            (a, b)
            for a, b in (
                ("crit_damage_bonus", "attack_speed"),
                ("crit_damage_bonus", "crit_chance"),
                ("attack_speed", "crit_chance"),
                ("attack_speed", "movement_speed"),
                ("attack_speed", "rage_on_melee_hit"),
                ("attack_speed", "mana_regen_rate"),
                ("attack_speed", "recover_mana_on_kill"),
                ("spell_crit_damage_bonus", "cast_speed"),
            )
            if a in je.HEART_OF_THE_WELL_SUFFIXES and b in je.HEART_OF_THE_WELL_SUFFIXES
        ]
        seed_combos: list[tuple[tuple[str, str], tuple[str, str]]] = [
            (pp, sp_pair) for pp in seed_pre for sp_pair in seed_suf
        ]
        pre_pairs = [
            (pre_top[i], pre_top[j]) for i in range(max(0, len(pre_top) - 1)) for j in range(i + 1, len(pre_top))
        ]
        suf_pairs = [
            (suf_top[a], suf_top[b]) for a in range(max(0, len(suf_top) - 1)) for b in range(a + 1, len(suf_top))
        ]
        dyn_combos: list[tuple[tuple[str, str], tuple[str, str]]] = [
            (pp, sp_pair) for sp_pair in suf_pairs for pp in pre_pairs
        ]
        combos: list[tuple[tuple[str, str], tuple[str, str]]] = []
        seen_combos: set[tuple[tuple[str, str], tuple[str, str]]] = set()
        for pair_grp in itertools.zip_longest(dyn_combos, seed_combos):
            for ck in pair_grp:
                if ck is not None and ck not in seen_combos:
                    seen_combos.add(ck)
                    combos.append(ck)
        combos = combos[: (48 if cfg.mode == "full" else 4)]
        for (pa, pb), (sa, sb) in combos:
            ps = tuple(
                je.HeartOfTheWellModRoll(k, _jewel_roll_value(je.HEART_OF_THE_WELL_PREFIXES[k], rq)) for k in (pa, pb)
            )
            ss = tuple(
                je.HeartOfTheWellModRoll(k, _jewel_roll_value(je.HEART_OF_THE_WELL_SUFFIXES[k], rq)) for k in (sa, sb)
            )
            hj = je.HeartOfTheWellJewel(sid, ps, ss)
            if _valid_one(hj):
                cands.append(hj)

    cands.extend(
        j for j in _build_time_lost_candidates(state, sid, tk, rq, cfg, mana_tight=mana_tight) if _valid_one(j)
    )

    # Grand Spectrum (ruby=Life, emerald=Spirit, sapphire=All Ele Res; Limit: 3 across all variants).
    if "grand_spectrum" not in je.UNTARGETABLE_RANDOM_COMBO_JEWEL_FAMILIES and hasattr(je, "GrandSpectrumJewel"):
        for gs_var in ("ruby", "emerald", "sapphire"):
            if gs_var in je.GRAND_SPECTRUM_VARIANT_STATS:
                gsj = je.GrandSpectrumJewel(gs_var, sid)  # type: ignore[arg-type]
                if _valid_one(gsj):
                    cands.append(gsj)

    # The Adorned (Limit: 1, Late/Chase) — amplifies Corrupted Magic StandardRareJewels.
    if (
        "the_adorned" not in used
        and "the_adorned" not in je.UNTARGETABLE_RANDOM_COMBO_JEWEL_FAMILIES
        and state.stage.tier in ("late", "chase")
        and hasattr(je, "TheAdornedJewel")
    ):
        ad_lo, ad_hi = je.THE_ADORNED_EFFECT_RANGE
        ad_val = _roll_value_in_range(ad_lo, ad_hi, rq)
        adj = je.TheAdornedJewel(ad_val, sid)
        if _valid_one(adj):
            cands.append(adj)

    # Flesh Crucible (Limit: 1, Late/Chase) — grants 1 Keystone with a (10-20)% less stat penalty.
    if (
        "flesh_crucible" not in used
        and "flesh_crucible" not in je.UNTARGETABLE_RANDOM_COMBO_JEWEL_FAMILIES
        and state.stage.tier in ("late", "chase")
        and hasattr(je, "FleshCrucibleJewel")
    ):
        fc_alloc = {str(n) for n in (*state.shared_nodes, *state.ws1_nodes, *state.ws2_nodes, *state.ws3_nodes)}
        fc_has_ci = sim.KS_CHAOS_INOCULATION in fc_alloc
        fc_has_bm = sim.KS_BLOOD_MAGIC in fc_alloc
        fc_ks_map = getattr(geom, "keystone_name_to_nid", None) or getattr(geom, "keystone_name_to_nids", None) or {}
        fc_prior_ks = (
            "Chaos Inoculation",
            "Blood Magic",
            "Mind Over Matter",
            "Resolute Technique",
            "Iron Reflexes",
            "Zealot's Oath",
            "Ancestral Bond",
            "Pain Attunement",
        )
        fc_pen_pool: list[str] = []
        if fc_has_ci:
            fc_pen_pool.append("less_life")
        if fc_has_bm:
            fc_pen_pool.append("less_mana")
        for _pp in ("less_mana", "less_life", "less_spirit", "less_defences"):
            if _pp not in fc_pen_pool and _pp in je.FLESH_CRUCIBLE_PENALTIES:
                fc_pen_pool.append(_pp)
        fc_picked = 0
        for _kname in fc_prior_ks:
            if _kname not in fc_ks_map or _kname in scoring.BANNED_PLAYFEEL_KEYSTONES:
                continue
            _knid_raw = fc_ks_map[_kname]
            _knids = {str(_knid_raw)} if isinstance(_knid_raw, (str, int)) else {str(x) for x in _knid_raw}
            if _knids & fc_alloc:
                continue
            for _ptype in fc_pen_pool[:2]:
                _plo, _phi = je.FLESH_CRUCIBLE_PENALTIES[_ptype]
                _pval = round(float(_phi) - (float(_phi) - float(_plo)) * min(1.0, max(0.0, float(rq))), 1)
                fcj = je.FleshCrucibleJewel(_kname, _ptype, _pval, sid)  # type: ignore[arg-type]
                if _valid_one(fcj):
                    cands.append(fcj)
                    fc_picked += 1
                    break
            if fc_picked >= (4 if cfg.mode == "full" else 2):
                break

    # Shared real-Jacobian weights for From Nothing & Controlled Metamorphosis notable ranking.
    need_fn = "from_nothing" not in used
    need_cm = "controlled_metamorphosis" not in used and hasattr(je, "ControlledMetamorphosisJewel")
    fn_cm_graph: tg.TreeGraph | None = None
    fn_cm_weights: Mapping[str, float] | None = node_weights
    if need_fn or need_cm:
        fn_cm_graph, fn_cm_ns = _preparsed_tree_node_stats(
            state.spec.class_name,
            state.ascendancy_id,
            state.spec.tree_root,
            state.spec.build_id,
            state.spec.allowed_weapon_classes,
        )
        if fn_cm_weights is None:
            cand_notable_ids: set[str] = set()
            if need_fn:
                ks_map_pre = (
                    getattr(geom, "keystone_name_to_nid", None) or getattr(geom, "keystone_name_to_nids", None) or {}
                )
                for kname in ks_map_pre:
                    try:
                        for un in geom.from_nothing_allocatable(kname, ascendancy_id=state.ascendancy_id):
                            if geom.nodes.get(str(un), {}).get("isNotable"):
                                cand_notable_ids.add(str(un))
                    except (KeyError, ValueError):
                        pass
            if need_cm:
                for ring_name in je.CONTROLLED_METAMORPHOSIS_BASE_RINGS:
                    try:
                        for un in geom.controlled_metamorphosis_allocatable(
                            sid, ring_name, ascendancy_id=state.ascendancy_id
                        ):
                            if geom.nodes.get(str(un), {}).get("isNotable"):
                                cand_notable_ids.add(str(un))
                    except (KeyError, ValueError):
                        pass
            fn_cm_weights = _compute_live_jewel_node_weights(
                state, fn_cm_graph, fn_cm_ns, candidate_nids=cand_notable_ids or None
            )

    # From Nothing: pair each candidate with budget-aware legal disconnected notable allocation(s).
    if need_fn and fn_cm_graph is not None and fn_cm_weights is not None:
        ks_map = getattr(geom, "keystone_name_to_nid", None) or getattr(geom, "keystone_name_to_nids", None) or {}
        all_keys = sorted(ks_map.keys(), key=str)
        if all_keys:
            fn_dead = dead_archetype_node_ids(state.spec, state.skills, items=state.items)
            max_pick = 2 if cfg.mode == "full" else 1
            scored_keys: list[tuple[float, str, tuple[str, ...]]] = []
            for kname in all_keys:
                sel = _select_from_nothing_notables(
                    state, kname, geom, max_pick=max_pick, weights=fn_cm_weights, dead_nodes=fn_dead
                )
                if not sel:
                    continue
                sc_k = sum(float(fn_cm_weights.get(n, 0.0)) for n in sel)
                scored_keys.append((sc_k, kname, sel))
            scored_keys.sort(key=lambda x: (-x[0], x[1]))
            for _, kname, sel in scored_keys[: (10 if cfg.mode == "full" else 4)]:
                fnj = je.FromNothingJewel(kname, sid)
                if not _valid_one(fnj):
                    continue
                valid_plans: list[tuple[str, ...]] = []
                cand_subsets = [sel[:1]] + ([sel[:2]] if len(sel) >= 2 else [])
                for sub in cand_subsets:
                    fn_tr = _apply_from_nothing_allocation(
                        state, fnj, sid, sub, geom, graph=fn_cm_graph, weights=fn_cm_weights
                    )
                    if fn_tr is not None:
                        valid_plans.append(sub)
                        if from_nothing_states is not None:
                            from_nothing_states[(sid, kname, sub)] = fn_tr
                if valid_plans:
                    cands.append(fnj)
                    if from_nothing_plans is not None:
                        from_nothing_plans[(sid, kname)] = valid_plans

    # Controlled Metamorphosis: ring-radius disconnected notable candidates around socket `sid`.
    if need_cm and fn_cm_graph is not None and fn_cm_weights is not None:
        cm_dead = dead_archetype_node_ids(state.spec, state.skills, items=state.items)
        cm_alloc = {str(n) for n in (*state.shared_nodes, *state.ws1_nodes, *state.ws2_nodes, *state.ws3_nodes)}
        if state.anoint_node:
            cm_alloc.add(str(state.anoint_node))
        ele_lo, ele_hi = je.CONTROLLED_METAMORPHOSIS_ELE_RES_RANGE
        cm_ele_pen = math.floor((float(ele_lo) + (float(ele_hi) - float(ele_lo)) * float(rq)) * 10.0) / 10.0
        cm_chaos_pen = 0.0
        max_pick_cm = 2 if cfg.mode == "full" else 1
        scored_rings: list[tuple[float, str, tuple[str, ...]]] = []
        for ring_name in sorted(je.CONTROLLED_METAMORPHOSIS_BASE_RINGS.keys()):
            try:
                unlocked = geom.controlled_metamorphosis_allocatable(sid, ring_name, ascendancy_id=state.ascendancy_id)
            except (KeyError, ValueError):
                continue
            notables = [
                str(n)
                for n in unlocked
                if str(n) not in cm_alloc
                and str(n) not in cm_dead
                and str(n) not in scoring.BANNED_PLAYFEEL_KEYSTONES
                and geom.nodes.get(str(n), {}).get("isNotable")
            ]
            if not notables:
                continue
            notables.sort(
                key=lambda n: (
                    -float(fn_cm_weights.get(n, 0.0)),
                    -len(geom.nodes.get(n, {}).get("stats") or ()),
                    _node_sort_key(n),
                )
            )
            sel_cm = tuple(notables[:max_pick_cm])
            sc_r = sum(float(fn_cm_weights.get(n, 0.0)) for n in sel_cm)
            scored_rings.append((sc_r, ring_name, sel_cm))
        scored_rings.sort(key=lambda x: (-x[0], x[1]))
        for _, ring_name, sel_cm in scored_rings[: (4 if cfg.mode == "full" else 2)]:
            cmj = je.ControlledMetamorphosisJewel(ring_name, sid, cm_ele_pen, cm_chaos_pen)
            if not _valid_one(cmj):
                continue
            valid_plans_cm: list[tuple[str, ...]] = []
            cand_subsets_cm = [sel_cm[:1]] + ([sel_cm[:2]] if len(sel_cm) >= 2 else [])
            for sub in cand_subsets_cm:
                cm_tr = _apply_from_nothing_allocation(
                    state, cmj, sid, sub, geom, graph=fn_cm_graph, weights=fn_cm_weights
                )
                if cm_tr is not None:
                    valid_plans_cm.append(sub)
                    if from_nothing_states is not None:
                        from_nothing_states[(sid, f"cm:{ring_name}", sub)] = cm_tr
            if valid_plans_cm:
                cands.append(cmj)
                if from_nothing_plans is not None:
                    from_nothing_plans[(sid, f"cm:{ring_name}")] = valid_plans_cm

    # Lightweight deterministic dedup by family & payload.
    out: list[je.Jewel] = []
    seen_k: set[Any] = set()
    for j in cands:
        key = (j.family, j.socket_nid, repr(j))
        if key not in seen_k:
            seen_k.add(key)
            out.append(j)
    return out


def _jewel_candidate_key(jw: je.Jewel) -> str:
    if isinstance(jw, je.StandardRareJewel):
        return repr(
            (
                jw.family,
                jw.base_type,
                jw.socket_nid,
                tuple((m.stat_key, m.value, m.affix_type, m.roll_quality) for m in jw.mods),
            )
        )
    return repr((jw.family, jw.socket_nid, jw))


def _socket_allocated_notable_density(
    sid: str,
    alloc_nodes: set[str],
    geom: Any,
    *,
    radius_name: str = "small",
) -> int:
    """Count allocated notable passives inside ``radius_name`` of jewel socket ``sid``."""
    try:
        in_r = geom.nodes_in_circle(sid, radius_name, include_small=False, include_notable=True, include_keystone=False)
    except (KeyError, ValueError, TypeError):
        return 0
    return sum(1 for n in in_r if str(n) in alloc_nodes)


def _optimize_jewels(
    state: sim.BuildState,
    config: OptimizerConfig,
    *,
    node_weights: Mapping[str, float] | None = None,
    joint_assign: bool | None = None,
) -> tuple[sim.BuildState, sim.SimResult]:
    stage, geom = state.stage, je.get_default_geometry()
    alloc = {str(n) for n in (*state.shared_nodes, *state.ws1_nodes, *state.ws2_nodes, *state.ws3_nodes)}
    raw_sockets = _sorted_nodes(alloc & geom.regular_jewel_sockets)
    if not raw_sockets or stage.act_num == 1:
        st0 = copy.copy(state)
        st0.jewels = {}
        return st0, sim.evaluate_build_state(st0)
    socket_density: dict[str, int] = {
        sid: _socket_allocated_notable_density(sid, alloc, geom, radius_name="small") for sid in raw_sockets
    }
    sockets = sorted(raw_sockets, key=lambda sid: (-socket_density[sid], _node_sort_key(sid)))

    tk = f"act{stage.act_num}" if stage.act_num is not None else stage.tier
    tier = str(getattr(stage, "tier", "mid") or "mid")
    mm, rq = _jewel_budget_for_stage(stage)
    mm = max(1, min(int(mm), 4 if stage.tier == "chase" else (3 if not stage.is_campaign else 1)))
    pool = je.load_standard_rare_jewel_pool()
    normal_jewel_pool: tuple[dict[str, Any], ...] = ()
    if stage.tier in ("late", "chase") and hasattr(je, "load_normal_jewel_mod_pool"):
        normal_jewel_pool = je.load_normal_jewel_mod_pool()
    min_fun = int(getattr(stage, "min_fun_criteria", 0) or 0)
    is_full = config.mode == "full"
    orig_st = state
    orig_res = sim.evaluate_build_state(state)
    cur_st = copy.copy(state)
    cur_st.jewels = {}
    if cur_st.disconnected_nodes:
        cur_st.disconnected_nodes = ()
    cur_res = sim.evaluate_build_state(cur_st)
    old_jewels = dict(state.jewels)
    old_disc = tuple(str(n) for n in state.disconnected_nodes)
    n_mods_eval = 10 if is_full else 5
    n_combo = 8 if is_full else 3

    # Precompute live real-Jacobian node weights once across all sockets (non-campaign).
    live_jw_graph: tg.TreeGraph | None = None
    live_jw_weights: Mapping[str, float] | None = node_weights
    if not stage.is_campaign:
        live_jw_graph, live_jw_ns = _preparsed_tree_node_stats(
            cur_st.spec.class_name,
            cur_st.ascendancy_id,
            cur_st.spec.tree_root,
            cur_st.spec.build_id,
            cur_st.spec.allowed_weapon_classes,
        )
        if live_jw_weights is None:
            live_jw_weights = _compute_live_jewel_node_weights(cur_st, live_jw_graph, live_jw_ns)

    def _cur_alloc(st_in: sim.BuildState) -> set[str]:
        return {str(n) for n in (*st_in.shared_nodes, *st_in.ws1_nodes, *st_in.ws2_nodes, *st_in.ws3_nodes)}

    def _validate_candidate_loadout(
        base_jewels: Mapping[str, je.Jewel],
        cand: je.Jewel,
        sid: str,
        *,
        cur_alloc_set: set[str],
        disc_nodes: Sequence[str] = (),
    ) -> bool:
        if rp.validate_jewel_roll_realism(cand, tk):
            return False
        if stage.tier not in je.TIER_JEWEL_BUDGETS:
            return True
        jm = {**base_jewels, sid: cand}
        return je.validate_jewel_loadout(
            list(jm.values()),
            tier=stage.tier,
            allocated_nodes=cur_alloc_set,
            geom=geom,
            disconnected_nodes=disc_nodes,
            ascendancy_id=cur_st.ascendancy_id,
            enforce_obtainability=True,
        ).valid

    def _score_candidates_for_socket(
        base_st_s: sim.BuildState,
        sid: str,
        used_fam_s: set[str],
    ) -> list[tuple[je.Jewel, tuple[str, ...] | None, float, sim.SimResult, sim.BuildState]]:
        cur_alloc_set = _cur_alloc(base_st_s)
        fn_tr_map: dict[tuple[str, tuple[str, ...] | None], sim.BuildState] = {}
        base_pairs: list[tuple[je.Jewel, tuple[str, ...] | None]] = []
        if (old_jw := old_jewels.get(sid)) is not None:
            if isinstance(old_jw, je.FromNothingJewel):
                try:
                    unlocked_old = set(
                        geom.from_nothing_allocatable(old_jw.keystone_name, ascendancy_id=base_st_s.ascendancy_id)
                    )
                except (KeyError, ValueError):
                    unlocked_old = set()
                old_fn_disc = tuple(_sorted_nodes(set(old_disc) & unlocked_old))
                old_fn_tr = (
                    _apply_from_nothing_allocation(
                        base_st_s,
                        old_jw,
                        sid,
                        old_fn_disc,
                        geom,
                        graph=live_jw_graph,
                        weights=live_jw_weights,
                    )
                    if old_fn_disc
                    else None
                )
                if old_fn_tr is not None:
                    base_pairs.append((old_jw, old_fn_disc))
                    fn_tr_map[(_jewel_candidate_key(old_jw), old_fn_disc)] = old_fn_tr
            elif isinstance(old_jw, je.ControlledMetamorphosisJewel):
                try:
                    unlocked_old_cm = set(
                        geom.controlled_metamorphosis_allocatable(
                            old_jw.socket_nid, old_jw.ring_name, ascendancy_id=base_st_s.ascendancy_id
                        )
                    )
                except (KeyError, ValueError):
                    unlocked_old_cm = set()
                old_cm_disc = tuple(_sorted_nodes(set(old_disc) & unlocked_old_cm))
                old_cm_tr = (
                    _apply_from_nothing_allocation(
                        base_st_s,
                        old_jw,
                        sid,
                        old_cm_disc,
                        geom,
                        graph=live_jw_graph,
                        weights=live_jw_weights,
                    )
                    if old_cm_disc
                    else None
                )
                if old_cm_tr is not None:
                    base_pairs.append((old_jw, old_cm_disc))
                    fn_tr_map[(_jewel_candidate_key(old_jw), old_cm_disc)] = old_cm_tr
            elif _validate_candidate_loadout(base_st_s.jewels, old_jw, sid, cur_alloc_set=cur_alloc_set):
                base_pairs.append((old_jw, None))

        _sock_st = base_st_s
        _sock_sid = sid
        _sock_alloc = cur_alloc_set
        _sock_fn_tr = fn_tr_map

        def _eval_sock(
            jw: je.Jewel,
            dn: tuple[str, ...] | None,
            _st: sim.BuildState = _sock_st,
            _sid: str = _sock_sid,
            _al: set[str] = _sock_alloc,
            _fn_map: dict[tuple[str, tuple[str, ...] | None], sim.BuildState] = _sock_fn_tr,
        ) -> tuple[float, sim.SimResult, sim.BuildState] | None:
            pre_tr = (
                _fn_map.get((_jewel_candidate_key(jw), dn))
                if isinstance(jw, (je.FromNothingJewel, je.ControlledMetamorphosisJewel))
                else None
            )
            return _eval_jewel_for_socket(
                jw,
                _st,
                _sid,
                _al,
                je.get_default_geometry(),
                disconnected_nodes=dn,
                precomputed_state=pre_tr,
            )

        evaluated: list[tuple[je.Jewel, tuple[str, ...] | None, float, sim.SimResult, sim.BuildState]] = []
        with _ForkBatch(_eval_sock, config.max_workers, min_batch=24) as jfb:
            # Rare jewel candidates: score relevant single mods per base with build-state-aware ranking.
            rare_cands: list[je.Jewel] = []
            mod_tokens = _J_TOKS
            mana_tight_j = _state_mana_is_tight(base_st_s, cur_res)
            has_minions_j = _build_has_minion_skills(base_st_s)
            has_mom_j = sim.KS_MIND_OVER_MATTER in cur_alloc_set or any(
                float(getattr(st_x, "mom_pct", 0.0) or 0.0) > 0.0 for st_x in (cur_res.ws1_stats, cur_res.ws2_stats)
            )
            has_ci_j = sim.KS_CHAOS_INOCULATION in cur_alloc_set
            has_mana_flask_j = base_st_s.items.get("ManaFlask1") is not None

            def _rare_jewel_key_rank(mk: str) -> tuple[float, int, str]:
                low = mk.lower()
                tok_hits = sum(1 for t in mod_tokens if t in low)
                sc_k = float(tok_hits)
                if mana_tight_j:
                    if any(
                        t in low for t in ("mana_on_kill", "mana_regen", "inc_mana_leeched", "mana_cost_to_life")
                    ) and not (has_ci_j and "mana_cost_to_life" in low):
                        sc_k += 4.0
                    if has_mana_flask_j and any(
                        t in low for t in ("flask_mana_recovery", "mana_flask_charges", "flask_charges_gained")
                    ):
                        sc_k += 3.5
                elif any(t in low for t in ("mana_on_kill", "mana_regen", "flask_mana_recovery")):
                    sc_k += 1.5
                if has_mom_j and "mom_pct" in low:
                    sc_k += 4.0
                elif mana_tight_j and "mom_pct" in low:
                    sc_k += 1.5
                if not has_minions_j and ("minion" in low or "companion" in low):
                    sc_k -= 10.0
                if has_ci_j:
                    if "mana_cost_to_life" in low:
                        sc_k -= 10.0
                    elif "life" in low:
                        sc_k -= 5.0
                return (-sc_k, -tok_hits, mk)

            singles_by_base: dict[str, list[tuple[float, je.StandardRareJewel]]] = {}
            single_list: list[je.StandardRareJewel] = []
            for bt in ("Ruby", "Emerald", "Sapphire"):
                bmap = pool.get(bt, {})
                keys = [k for k in bmap if any(t in k for t in mod_tokens)]
                keys.sort(key=_rare_jewel_key_rank)
                keys = keys[: n_mods_eval * 2]
                for mk in keys:
                    sm = bmap[mk]
                    v = _roll_value_in_range(sm.min_val, sm.max_val, rq)
                    jw = je.recompute_standard_rare_jewel(
                        je.StandardRareJewel(
                            bt,  # type: ignore[arg-type]
                            sid,
                            (je.RareJewelMod(mk, float(v), sm.affix_type, rq),),
                        )
                    )
                    if not rp.validate_jewel_roll_realism(jw, tk):
                        single_list.append(jw)  # type: ignore[arg-type]

            if single_list:
                single_out = jfb.map([(jw, None) for jw in single_list])
                for jw, ev in zip(single_list, single_out, strict=True):
                    if ev is not None and isinstance(jw, je.StandardRareJewel):
                        singles_by_base.setdefault(jw.base_type, []).append((ev[0], jw))
                for bt, lst in singles_by_base.items():
                    lst.sort(key=lambda x: -x[0])
                    prefs = [jw for _, jw in lst if jw.mods and jw.mods[0].affix_type == "prefix"][:3]
                    suffs = [jw for _, jw in lst if jw.mods and jw.mods[0].affix_type != "prefix"][:3]

                    def _mk_rare(
                        mods: list[je.RareJewelMod], _bt: str = bt, _sid: str = sid
                    ) -> je.StandardRareJewel | None:
                        try:
                            j = je.recompute_standard_rare_jewel(je.StandardRareJewel(_bt, _sid, tuple(mods)))  # type: ignore[arg-type]
                        except (KeyError, ValueError):
                            return None
                        if len(j.mods) == len(mods) and not rp.validate_jewel_roll_realism(j, tk):
                            return j
                        return None

                    combo_mods: list[list[je.RareJewelMod]] = []
                    top_el = [*(jw.mods[0] for jw in prefs[:2]), *(jw.mods[0] for jw in suffs[:2])]
                    top_el.sort(
                        key=lambda m: (
                            -next(
                                (sc for sc, jw in lst if jw.mods and jw.mods[0].stat_key == m.stat_key),
                                0.0,
                            )
                        )
                    )
                    for m in top_el:
                        combo_mods.append([m])
                    if mm >= 2:
                        for pi in range(len(prefs)):
                            for si in range(len(suffs)):
                                combo_mods.append([prefs[pi].mods[0], suffs[si].mods[0]])
                        for i in range(len(prefs) - 1):
                            combo_mods.append([prefs[i].mods[0], prefs[i + 1].mods[0]])
                        for i in range(len(suffs) - 1):
                            combo_mods.append([suffs[i].mods[0], suffs[i + 1].mods[0]])
                    if mm >= 3:
                        for pi in range(min(2, len(prefs))):
                            for si in range(min(2, len(suffs))):
                                combo_mods.append(
                                    [prefs[pi].mods[0], suffs[si].mods[0], prefs[(pi + 1) % len(prefs)].mods[0]]
                                )
                                combo_mods.append(
                                    [prefs[pi].mods[0], suffs[si].mods[0], suffs[(si + 1) % len(suffs)].mods[0]]
                                )
                    single_sc = {jw.mods[0].stat_key: sc for sc, jw in lst if jw.mods}
                    scored_combos: list[tuple[float, list[je.RareJewelMod]]] = []
                    seen_cm: set[tuple[Any, ...]] = set()
                    for mods in combo_mods:
                        sks_m = {m.stat_key for m in mods}
                        if len(sks_m) != len(mods):
                            continue
                        p_cnt = sum(1 for m in mods if m.affix_type == "prefix")
                        s_cnt = sum(1 for m in mods if m.affix_type != "prefix")
                        if je.validate_jewel_affix_counts("Rare", p_cnt, s_cnt, is_corrupted=False, is_abyss=False):
                            continue
                        key = tuple(m.stat_key for m in mods)
                        if key in seen_cm:
                            continue
                        seen_cm.add(key)
                        sc = sum(single_sc.get(m.stat_key, 0.0) for m in mods)
                        scored_combos.append((sc, mods))
                    scored_combos.sort(key=lambda x: -x[0])
                    for _, mods in scored_combos[:n_combo]:
                        j = _mk_rare(mods)
                        if (
                            j is not None
                            and not je.validate_standard_rare_jewel_publishability(j, tier=stage.tier)
                            and _validate_candidate_loadout(base_st_s.jewels, j, sid, cur_alloc_set=cur_alloc_set)
                        ):
                            rare_cands.append(j)
                    # Emit Corrupted Magic jewels (<=2 mods, <=1P & <=1S) in Late/Chase for The Adorned synergy.
                    if stage.tier in ("late", "chase") and prefs and suffs:
                        cm_pairs: list[tuple[je.RareJewelMod, ...]] = [
                            (prefs[0].mods[0], suffs[0].mods[0]),
                            (prefs[0].mods[0],),
                            (suffs[0].mods[0],),
                        ]
                        for cm_mods in cm_pairs:
                            try:
                                j_cm = je.recompute_standard_rare_jewel(
                                    je.StandardRareJewel(
                                        bt,  # type: ignore[arg-type]
                                        sid,
                                        cm_mods,
                                        is_corrupted=True,
                                    )
                                )
                            except (KeyError, ValueError):
                                continue
                            if (
                                je.is_corrupted_magic_jewel(j_cm)
                                and not rp.validate_jewel_roll_realism(j_cm, tk)
                                and _validate_candidate_loadout(
                                    base_st_s.jewels, j_cm, sid, cur_alloc_set=cur_alloc_set
                                )
                            ):
                                rare_cands.append(j_cm)
                if mm >= 4 or (stage.tier in ("late", "chase") and normal_jewel_pool):
                    for bt, lst in singles_by_base.items():
                        prefs = [jw for _, jw in lst if jw.mods and jw.mods[0].affix_type == "prefix"][:3]
                        suffs = [jw for _, jw in lst if jw.mods and jw.mods[0].affix_type != "prefix"][:3]
                        if len(prefs) >= 2 and len(suffs) >= 2:
                            four_mods = [prefs[0].mods[0], prefs[1].mods[0], suffs[0].mods[0], suffs[1].mods[0]]
                            if len({m.stat_key for m in four_mods}) == 4 and not je.validate_jewel_affix_counts(
                                "Rare", 2, 2, is_corrupted=False, is_abyss=False
                            ):
                                try:
                                    j4 = je.recompute_standard_rare_jewel(
                                        je.StandardRareJewel(bt, sid, tuple(four_mods))  # type: ignore[arg-type]
                                    )
                                except (KeyError, ValueError):
                                    j4 = None
                                if (
                                    j4 is not None
                                    and len(j4.mods) == 4
                                    and not je.validate_standard_rare_jewel_publishability(j4, tier=stage.tier)
                                    and not rp.validate_jewel_roll_realism(j4, tk)
                                    and _validate_candidate_loadout(
                                        base_st_s.jewels, j4, sid, cur_alloc_set=cur_alloc_set
                                    )
                                ):
                                    rare_cands.append(j4)

            fn_plans: dict[tuple[str, str], list[tuple[str, ...]]] = {}
            fn_states: dict[tuple[str, str, tuple[str, ...]], sim.BuildState] = {}
            unique_pairs: list[tuple[je.Jewel, tuple[str, ...] | None]] = []
            for uj in _build_unique_jewel_candidates(
                base_st_s,
                sid,
                tk,
                rq,
                used_fam_s,
                config,
                from_nothing_plans=fn_plans,
                from_nothing_states=fn_states,
                node_weights=live_jw_weights,
                mana_tight=mana_tight_j,
            ):
                if isinstance(uj, je.FromNothingJewel):
                    ukey = _jewel_candidate_key(uj)
                    for dn in fn_plans.get((sid, uj.keystone_name), ()):
                        unique_pairs.append((uj, dn))
                        pre_s = fn_states.get((sid, uj.keystone_name, dn))
                        if pre_s is not None:
                            fn_tr_map[(ukey, dn)] = pre_s
                elif isinstance(uj, je.ControlledMetamorphosisJewel):
                    ukey = _jewel_candidate_key(uj)
                    cm_key = f"cm:{uj.ring_name}"
                    for dn in fn_plans.get((sid, cm_key), ()):
                        unique_pairs.append((uj, dn))
                        pre_s = fn_states.get((sid, cm_key, dn))
                        if pre_s is not None:
                            fn_tr_map[(ukey, dn)] = pre_s
                elif _validate_candidate_loadout(base_st_s.jewels, uj, sid, cur_alloc_set=cur_alloc_set):
                    unique_pairs.append((uj, None))

            cand_pairs: list[tuple[je.Jewel, tuple[str, ...] | None]] = [
                *base_pairs,
                *((rc, None) for rc in rare_cands),
                *unique_pairs,
            ]
            uniq_pairs: list[tuple[je.Jewel, tuple[str, ...] | None]] = []
            seen_j: set[tuple[str, tuple[str, ...] | None]] = set()
            for jw, dn in cand_pairs:
                k = (_jewel_candidate_key(jw), dn)
                if k not in seen_j:
                    seen_j.add(k)
                    uniq_pairs.append((jw, dn))
            if not uniq_pairs:
                return []

            outs = jfb.map([(jw, dn) for jw, dn in uniq_pairs])
            for (jw, dn), ev in zip(uniq_pairs, outs, strict=True):
                if ev is not None:
                    val_e, r_e, tr_e = ev
                    evaluated.append((jw, dn, float(val_e), r_e, tr_e))
        return evaluated

    use_joint = (
        (is_full and len(sockets) >= 2 and not stage.is_campaign)
        if joint_assign is None
        else (bool(joint_assign) and len(sockets) >= 2)
    )

    joint_solved = False
    if use_joint:
        base_val = (
            cur_res.objective
            + _soft_target_ehp_bonus(cur_res, stage)
            - (0.0 if cur_res.legal else 5.0 * len(cur_res.violations))
            - _fun_gate_penalty(cur_res, stage)
            + (0.05 * _fun_score_of(cur_res) if min_fun > 0 else 0.0)
        )
        per_socket_shortlists: dict[str, list[tuple[je.Jewel, tuple[str, ...] | None, float, float]]] = {}
        for sid in sockets:
            # Score every socket independently with used=set() so Limit-1 uniques are never locked to socket #1!
            scored_s = _score_candidates_for_socket(cur_st, sid, set())
            if not scored_s:
                continue
            scored_s.sort(key=lambda t: (1 if t[3].legal else 0, t[2]), reverse=True)
            short_s: list[tuple[je.Jewel, tuple[str, ...] | None, float, float]] = []
            seen_sk: set[tuple[str, tuple[str, ...] | None]] = set()
            fam_counts: dict[str, int] = {}
            non_lim_count = 0

            def _keep_s(
                jw_k: je.Jewel,
                dn_k: tuple[str, ...] | None,
                val_k: float,
                _sid: str = sid,
                _seen: set[tuple[str, tuple[str, ...] | None]] = seen_sk,
                _out: list[tuple[je.Jewel, tuple[str, ...] | None, float, float]] = short_s,
            ) -> None:
                kk = (_jewel_candidate_key(jw_k), dn_k)
                if kk in _seen:
                    return
                _seen.add(kk)
                try:
                    jc = float(econ.estimate_jewels_cost_div({_sid: jw_k}, tier))
                except (KeyError, ValueError, TypeError):
                    jc = 0.0
                _out.append((jw_k, dn_k, float(val_k) - float(base_val), jc))

            # Always keep top 4 non-limit-1 jewels + best per Limit-1 family (top 2 for key unique families).
            # Prefer radius jewels (Against the Darkness, Time-Lost) in high-notable-density sockets,
            # and non-radius jewels (Heart of the Well) in lower-density sockets when multiple sockets exist.
            _sock_dens = socket_density.get(sid, 0)
            _max_dens = max(socket_density.values()) if socket_density else 0

            def _density_tie_bias(jw_b: je.Jewel, _sd: int = _sock_dens, _md: int = _max_dens) -> float:
                if len(sockets) < 2 or _md <= 0:
                    return 0.0
                if isinstance(jw_b, (je.AgainstTheDarknessJewel, je.TimeLostJewel)):
                    return 1e-4 * (_sd / _md)
                if isinstance(jw_b, je.HeartOfTheWellJewel):
                    return -1e-4 * (_sd / _md)
                return 0.0

            scored_s.sort(key=lambda t: (1 if t[3].legal else 0, t[2] + _density_tie_bias(t[0])), reverse=True)
            for jw_e, dn_e, val_e, _r_e, _tr_e in scored_s:
                if isinstance(jw_e, je.ControlledMetamorphosisJewel) and len(dn_e or ()) <= 1 and _sock_dens >= 8:
                    continue
                is_lim1 = getattr(jw_e, "unique_limit", None) == 1
                if not is_lim1:
                    if non_lim_count < 4:
                        _keep_s(jw_e, dn_e, val_e)
                        non_lim_count += 1
                else:
                    lim_cap = (
                        2
                        if jw_e.family
                        in ("from_nothing", "controlled_metamorphosis", "against_the_darkness", "heart_of_the_well")
                        else 1
                    )
                    if fam_counts.get(jw_e.family, 0) < lim_cap:
                        _keep_s(jw_e, dn_e, val_e)
                        fam_counts[jw_e.family] = fam_counts.get(jw_e.family, 0) + 1
            # Also retain the cheapest legal StandardRareJewel so tight whole-build budgets always stay feasible!
            cheap_rares = [t for t in scored_s if isinstance(t[0], je.StandardRareJewel)]
            if cheap_rares:
                cheapest_r = min(
                    cheap_rares,
                    key=lambda t: (
                        float(econ.estimate_jewels_cost_div({sid: t[0]}, tier)),
                        -t[2],
                    ),
                )
                _keep_s(cheapest_r[0], cheapest_r[1], cheapest_r[2])
            if short_s:
                per_socket_shortlists[sid] = short_s

        if len(per_socket_shortlists) == len(sockets):
            # Build joint MMKP across all S sockets with Limit-1 family bitmasks, disconnected-node uniqueness,
            # resistance floor, respec-trim cap, and remaining whole-build Div budget!
            bit_reg: dict[str, int] = {}

            def _j_bit(tag: str) -> int:
                b = bit_reg.get(tag)
                if b is None:
                    b = 1 << len(bit_reg)
                    bit_reg[tag] = b
                return b

            _, base_tot_div, base_bd = _whole_build_cost_within_budget(cur_st, stage)
            stage_cap = (
                base_bd.budget_cap_div
                if (base_bd is not None and base_bd.budget_cap_div is not None)
                else getattr(stage, "budget_cap_div", None)
            )
            jewel_cost_cap = (float(stage_cap) - float(base_tot_div)) if stage_cap is not None else None
            max_disc_cap = (
                float(stage.max_respec_from_prev)
                if (stage.max_respec_from_prev is not None)
                else float(max(4, len(sockets) * 2))
            )
            cur_f = min(float(cur_res.ws1_stats.fire_res_raw), float(cur_res.ws2_stats.fire_res_raw))
            cur_c = min(float(cur_res.ws1_stats.cold_res_raw), float(cur_res.ws2_stats.cold_res_raw))
            cur_l = min(float(cur_res.ws1_stats.light_res_raw), float(cur_res.ws2_stats.light_res_raw))
            res_slack = 10.0
            j_res_caps = (
                max_disc_cap,
                (cur_f - 75.0 + res_slack) if stage.require_ele_res_cap else 1e6,
                (cur_c - 75.0 + res_slack) if stage.require_ele_res_cap else 1e6,
                (cur_l - 75.0 + res_slack) if stage.require_ele_res_cap else 1e6,
            )

            j_groups: list[list[mmkp.MMKPCandidate]] = []
            for g_idx, sid in enumerate(sockets):
                grp_s: list[mmkp.MMKPCandidate] = []
                for j_idx, (jw_c, dn_c, dv_c, cost_c) in enumerate(per_socket_shortlists[sid]):
                    mask = 0
                    if getattr(jw_c, "unique_limit", None) == 1:
                        mask |= _j_bit(f"fam:{jw_c.family}")
                    for dn_node in dn_c or ():
                        mask |= _j_bit(f"disc:{dn_node}")
                    df, dc, dl = _jewel_res_delta(jw_c)
                    grp_s.append(
                        mmkp.MMKPCandidate(
                            cand_id=f"{sid}:{j_idx}",
                            group_idx=g_idx,
                            value=float(dv_c),
                            cost=float(cost_c),
                            resources=(float(len(dn_c or ())), -df, -dc, -dl),
                            limit_mask=mask,
                            payload=(sid, jw_c, dn_c),
                        )
                    )
                j_groups.append(grp_s)

            j_sols = mmkp.solve_mmkp_topk(
                j_groups,
                resource_caps=j_res_caps,
                cost_cap=jewel_cost_cap,
                top_k=12,
                min_hamming=1,
                node_limit=50000,
                time_limit_s=0.15,
            )
            if not j_sols:
                j_sols = mmkp.solve_mmkp_topk(
                    j_groups,
                    resource_caps=(max_disc_cap, 1e6, 1e6, 1e6),
                    cost_cap=jewel_cost_cap,
                    top_k=8,
                    min_hamming=1,
                    node_limit=25000,
                    time_limit_s=0.10,
                )

            best_joint: tuple[sim.BuildState, sim.SimResult] | None = None
            cur_bud_ok_j, cur_bud_tot_j, _ = _whole_build_cost_within_budget(cur_st, stage)
            for sol in j_sols:
                cand_j = copy.copy(cur_st)
                cand_j.jewels = {}
                cand_j.disconnected_nodes = ()
                regular_items: list[tuple[str, je.Jewel]] = []
                disc_items: list[
                    tuple[str, je.FromNothingJewel | je.ControlledMetamorphosisJewel, tuple[str, ...]]
                ] = []
                for g_idx, j_idx in enumerate(sol.indices):
                    sid_p, jw_p, dn_p = j_groups[g_idx][j_idx].payload
                    if isinstance(jw_p, (je.FromNothingJewel, je.ControlledMetamorphosisJewel)) and dn_p:
                        disc_items.append((sid_p, jw_p, dn_p))
                    else:
                        regular_items.append((sid_p, jw_p))
                cand_j.jewels = {sid_p: jw_p for sid_p, jw_p in regular_items}
                disc_ok = True
                for sid_p, jw_p, dn_p in disc_items:
                    applied_j = _apply_from_nothing_allocation(
                        cand_j,
                        jw_p,
                        sid_p,
                        dn_p,
                        geom,
                        graph=live_jw_graph,
                        weights=live_jw_weights,
                    )
                    if applied_j is None:
                        disc_ok = False
                        break
                    cand_j = applied_j
                if not disc_ok:
                    continue
                if any(rp.validate_jewel_roll_realism(jw_v, tk) for jw_v in cand_j.jewels.values()):
                    continue
                if stage.tier in je.TIER_JEWEL_BUDGETS:
                    j_val_rep = je.validate_jewel_loadout(
                        list(cand_j.jewels.values()),
                        tier=stage.tier,
                        allocated_nodes=_cur_alloc(cand_j),
                        geom=geom,
                        disconnected_nodes=cand_j.disconnected_nodes,
                        ascendancy_id=cand_j.ascendancy_id,
                        enforce_obtainability=True,
                    )
                    if not j_val_rep.valid:
                        continue
                if stage.max_respec_from_prev is not None and _total_stage_respec(orig_st, cand_j) > int(
                    stage.max_respec_from_prev
                ):
                    continue
                ev_bud_ok, ev_bud_tot, _ = _whole_build_cost_within_budget(cand_j, stage)
                if cur_bud_ok_j:
                    if not ev_bud_ok:
                        continue
                elif ev_bud_tot > cur_bud_tot_j + 1e-6:
                    continue
                try:
                    r_j = sim.evaluate_build_state(cand_j)
                    if any("attributes (" in v for v in r_j.violations):
                        max_fl = (
                            stage.max_respec_from_prev
                            if (stage.max_respec_from_prev and stage.max_respec_from_prev > 0)
                            else None
                        )
                        cand_j_tm = copy.copy(cand_j)
                        cand_j_tm.travel_map = _plan_travel_map_for_state(
                            cand_j_tm,
                            prev_travel_map=orig_st.travel_map,
                            lock_prev_travel=(stage.max_respec_from_prev == 0),
                            max_travel_flips=max_fl,
                            attr_safety_margin=config.attr_safety_margin,
                        )
                        if stage.max_respec_from_prev is None or _total_stage_respec(orig_st, cand_j_tm) <= int(
                            stage.max_respec_from_prev
                        ):
                            r_j_tm = sim.evaluate_build_state(cand_j_tm)
                            if r_j_tm.legal or len(r_j_tm.violations) < len(r_j.violations):
                                cand_j, r_j = cand_j_tm, r_j_tm
                except (KeyError, ValueError, RuntimeError, TypeError):
                    continue
                if best_joint is None or _is_strictly_better(r_j, best_joint[1], tol=1e-6, min_fun=min_fun):
                    best_joint = (cand_j, r_j)

            if best_joint is not None and (best_joint[1].legal or not cur_res.legal):
                cur_st, cur_res = best_joint
                joint_solved = True

    if not joint_solved:
        for sid in sockets:
            used_fam = {
                jw.family
                for jw in cur_st.jewels.values()
                if jw.socket_nid != sid and getattr(jw, "unique_limit", None) == 1
            }
            scored_sock = _score_candidates_for_socket(cur_st, sid, used_fam)
            if not scored_sock:
                continue

            best_st_sock: sim.BuildState | None = None
            best_r: sim.SimResult = cur_res
            best_val = -1e30
            has_existing = sid in cur_st.jewels
            cur_bud_ok, cur_bud_tot, _ = _whole_build_cost_within_budget(cur_st, stage)
            best_bud_ok, best_bud_tot = cur_bud_ok, cur_bud_tot
            for _jw, _dn, val_e, r, tr in scored_sock:
                ev_bud_ok, ev_bud_tot, _ = _whole_build_cost_within_budget(tr, stage)
                if cur_bud_ok:
                    if not ev_bud_ok:
                        continue
                elif ev_bud_tot > cur_bud_tot + 1e-6:
                    continue
                cost_improved = (not cur_bud_ok) and (
                    (ev_bud_ok and not best_bud_ok) or (ev_bud_tot < best_bud_tot - 1e-6)
                )
                better = (
                    cost_improved
                    or _is_strictly_better(r, best_r, tol=1e-6, min_fun=min_fun)
                    or (val_e > best_val + 1e-9 and (not r.legal and not best_r.legal))
                )
                if not has_existing and best_st_sock is None:
                    better = True
                if better and (r.legal or not best_r.legal):
                    best_st_sock, best_r, best_val = tr, r, val_e
                    best_bud_ok, best_bud_tot = ev_bud_ok, ev_bud_tot
            if best_st_sock is not None:
                cur_st = best_st_sock
                cur_res = best_r

    if len(cur_st.jewels) < len(sockets):
        # Fill any unfilled sockets with roll-valid placeholders so the exported loadout is complete.
        cur_st = copy.copy(cur_st)
        cur_st.jewels = _sync_socket_jewels(cur_st)
        cur_res = sim.evaluate_build_state(cur_st)

    # Roll back if the incoming legal jewel loadout is strictly better (unless new loadout fixed a budget overflow).
    orig_bud_ok, orig_bud_tot, _ = _whole_build_cost_within_budget(orig_st, stage)
    cur_bud_ok_fin, cur_bud_tot_fin, _ = _whole_build_cost_within_budget(cur_st, stage)
    orig_budget_acceptable = orig_bud_ok or (not cur_bud_ok_fin and orig_bud_tot <= cur_bud_tot_fin + 1e-6)
    if (
        orig_res.legal
        and orig_budget_acceptable
        and (not cur_res.legal or _is_strictly_better(orig_res, cur_res, tol=1e-6, min_fun=min_fun))
    ):
        return orig_st, orig_res
    return cur_st, cur_res


def _eval_jewel_for_socket(
    jw: je.Jewel,
    base_state: sim.BuildState,
    sid: str,
    alloc: set[str],
    geom: Any,
    *,
    disconnected_nodes: tuple[str, ...] | None = None,
    precomputed_state: sim.BuildState | None = None,
) -> tuple[float, sim.SimResult, sim.BuildState] | None:
    try:
        if isinstance(jw, (je.FromNothingJewel, je.ControlledMetamorphosisJewel)):
            tr: sim.BuildState | None = precomputed_state
            if tr is None:
                if disconnected_nodes is not None:
                    tr = _apply_from_nothing_allocation(base_state, jw, sid, disconnected_nodes, geom)
                elif isinstance(jw, je.FromNothingJewel):
                    sel = _select_from_nothing_notables(base_state, jw.keystone_name, geom, max_pick=2)
                    for sub in [sel, sel[:1]] if len(sel) >= 2 else ([sel] if sel else []):
                        tr = _apply_from_nothing_allocation(base_state, jw, sid, sub, geom)
                        if tr is not None:
                            break
            if tr is None:
                return None
        else:
            tr = copy.copy(base_state)
            tr.jewels = {**base_state.jewels, sid: jw}
        # Ensure existing jewels fit the socket allocation and remain realistic.
        r = sim.evaluate_build_state(tr)
        stage = base_state.stage
        pen = 0.0 if r.legal else 5.0 * len(r.violations)
        val = (
            r.objective
            + _soft_target_ehp_bonus(r, stage)
            - pen
            - _fun_gate_penalty(r, stage)
            + (0.05 * _fun_score_of(r) if int(getattr(stage, "min_fun_criteria", 0) or 0) > 0 else 0.0)
        )
        return (val, r, tr)
    except (KeyError, ValueError, TypeError, RuntimeError):
        return None


def _optimize_anoint(
    state: sim.BuildState, config: OptimizerConfig, node_stats: Mapping[str, Mapping[str, float]]
) -> tuple[sim.BuildState, sim.SimResult]:
    if state.stage.is_campaign or "Amulet1" not in state.items:
        return state, sim.evaluate_build_state(state)
    stage = state.stage
    min_fun = int(getattr(stage, "min_fun_criteria", 0) or 0)
    geom = je.get_default_geometry()
    alloc = {
        str(n)
        for n in (
            *state.shared_nodes,
            *state.ws1_nodes,
            *state.ws2_nodes,
            *state.ws3_nodes,
            *state.disconnected_nodes,
        )
    }
    sim_res = sim.evaluate_build_state(state)
    mana_tight_anoint = _state_mana_is_tight(state, sim_res)
    mana_w_anoint = 1.8 if mana_tight_anoint else 0.0
    has_mana_flask_anoint = state.items.get("ManaFlask1") is not None
    dead = dead_archetype_node_ids(state.spec, state.skills, items=state.items)
    ws1, wl = sim.resolve_character_stats(state, 1), " ".join(state.spec.allowed_weapon_classes).lower()
    surr_on = _surrounded_boss_active_from_res(sim_res)
    ew = 2.0 if stage.min_pob_ehp > 0.0 else 0.6
    w_pairs = (
        ("inc_phys", 1.0),
        ("inc_attack", 1.0),
        ("inc_melee", 1.0),
        ("inc_generic_dmg", 1.0),
        ("inc_ele", 0.8),
        ("inc_dagger", 1.2 if "dagger" in wl else 0.0),
        ("inc_sword", 1.2 if "sword" in wl else 0.0),
        ("inc_two_hand", 1.1 if "two hand" in wl else 0.0),
        ("attack_speed", 2.5),
        ("skill_speed", 2.5),
        ("crit_chance_inc", 1.1),
        ("crit_multi", 1.6),
        ("crit_dmg_bonus", 1.6),
        ("move_speed", 1.2),
        ("inc_atk_while_surrounded", 1.2 if surr_on else 0.25),
        ("inc_as_while_surrounded", 2.0 if surr_on else 0.35),
        ("move_speed_while_surrounded", 1.1 if surr_on else 0.20),
        ("life_regen_pct_while_surrounded", 0.9 * ew if surr_on else 0.15 * ew),
        ("inc_aoe", 0.8),
        ("inc_hit_boss", 1.5),
        ("dmg_vs_rare_unique", 1.5),
        ("extra_cold", 2.0),
        ("extra_fire", 2.0),
        ("extra_light", 2.0),
        ("extra_chaos", 2.0),
        ("extra_phys", 2.0),
        ("life_pct", 1.6 * ew),
        ("life_flat", 0.2 * ew),
        ("es_pct", (1.3 if ws1.max_es > 50 else 0.2) * ew),
        ("evasion_pct", (1.0 if ws1.evasion_effective > 200 else 0.1) * ew),
        ("armour_pct", (1.0 if ws1.armour > 200 else 0.1) * ew),
        ("armour_to_ele", (1.6 if ws1.armour > 200 else 0.0) * ew),
        ("ev_to_deflect", (1.4 if ws1.evasion_effective > 200 else 0.0) * ew),
        ("all_ele_res", 2.0 * ew),
        ("max_all_ele_res", 2.5 * ew),
        ("mana_regen_pct", 1.0 * mana_w_anoint),
        ("cost_efficiency", 1.6 * mana_w_anoint),
        ("mana_cost_eff", 1.6 * mana_w_anoint),
        ("mana_on_kill_pct", 1.4 * mana_w_anoint),
        ("mana_on_kill", 1.4 * mana_w_anoint * (100.0 / max(100.0, float(getattr(ws1, "max_mana", 0.0) or 0.0)))),
        ("flask_mana_rec_inc", 1.1 * mana_w_anoint if has_mana_flask_anoint else 0.0),
    )
    affordable: list[tuple[str, str]] = []
    seen_sid: set[str] = set()
    for nid, nd in geom.anointable_notables.items():
        sid = str(nid)
        if sid in alloc or sid in dead or sid in scoring.BANNED_PLAYFEEL_KEYSTONES or sid in seen_sid:
            continue
        sd = node_stats.get(sid)
        if not sd:
            continue
        # Every anointable notable with datamined stats is affordable; no top-N truncation.
        seen_sid.add(sid)
        affordable.append((sid, str(nd.get("name", sid))))
    if (
        has_mana_flask_anoint
        and "54425" in geom.anointable_notables
        and "54425" not in alloc
        and "54425" not in dead
        and "54425" not in seen_sid
    ):
        cc_nd = geom.anointable_notables["54425"]
        affordable.append(("54425", str(cc_nd.get("name", "Celestial Concoction"))))
        seen_sid.add("54425")
    if state.anoint_node:
        existing_sid = str(state.anoint_node)
        existing_nm = str(state.items["Amulet1"].anoint_name or existing_sid)
        if existing_sid not in seen_sid:
            affordable.append((existing_sid, existing_nm))
            seen_sid.add(existing_sid)

    # Deterministic cheap ordering (full evaluates 100% of affordable notables; fast caps to top 64).
    def _prior(sid: str) -> float:
        sd = node_stats.get(sid, {})
        return sum(w * sd.get(k, 0.0) for k, w in w_pairs)

    affordable.sort(key=lambda pair: -_prior(pair[0]))
    if config.mode == "fast" and len(affordable) > 64:
        cur_sid = str(state.anoint_node) if state.anoint_node else ""
        must_keep = {s_k for s_k in (cur_sid, "54425" if has_mana_flask_anoint else "") if s_k}
        top_aff = affordable[:64]
        top_ids = {sid for sid, _ in top_aff}
        extra_keep = [pair for pair in affordable[64:] if pair[0] in must_keep and pair[0] not in top_ids]
        if extra_keep:
            top_aff = [*top_aff, *extra_keep]
        affordable = top_aff

    def _eval_anoint(sid: str, nm: str) -> tuple[float, sim.BuildState, sim.SimResult] | None:
        try:
            cand = copy.copy(state)
            cand.anoint_node = sid
            am = copy.copy(state.items["Amulet1"])
            am.anoint_node, am.anoint_name = sid, nm
            cand.items = {**state.items, "Amulet1": am}
            r = sim.evaluate_build_state(cand)
            val = (
                r.objective
                + _soft_target_ehp_bonus(r, stage)
                - (0.0 if r.legal else 5.0 * len(r.violations))
                - _fun_gate_penalty(r, stage)
                + (0.05 * _fun_score_of(r) if min_fun > 0 else 0.0)
            )
            return (val, cand, r)
        except (KeyError, ValueError, TypeError, RuntimeError):
            return None

    best_val = (
        sim_res.objective
        + _soft_target_ehp_bonus(sim_res, stage)
        - (0.0 if sim_res.legal else 5.0 * len(sim_res.violations))
        - _fun_gate_penalty(sim_res, stage)
        + (0.05 * _fun_score_of(sim_res) if min_fun > 0 else 0.0)
    )
    best_st, best_res = state, sim_res
    base_anoint_bud_ok, base_anoint_tot, _ = _whole_build_cost_within_budget(state, stage)
    best_anoint_bud_ok, best_anoint_tot = base_anoint_bud_ok, base_anoint_tot
    if affordable:
        with _ForkBatch(_eval_anoint, config.max_workers, min_batch=24) as fb:
            outs = fb.map(affordable)
        for out in outs:
            if out is None:
                continue
            val, cand, r = out
            ok_a, tot_a, _ = _whole_build_cost_within_budget(cand, stage)
            if base_anoint_bud_ok:
                if not ok_a:
                    continue
            elif tot_a > base_anoint_tot + 1e-6:
                continue
            cost_improved_a = (
                (not base_anoint_bud_ok)
                and (r.legal or not best_res.legal)
                and ((ok_a and not best_anoint_bud_ok) or (tot_a < best_anoint_tot - 1e-6))
            )
            if (
                cost_improved_a
                or _is_strictly_better(r, best_res, tol=1e-5, min_fun=min_fun)
                or (
                    r.legal == best_res.legal
                    and _fun_criteria_met(r) >= _fun_criteria_met(best_res)
                    and (r.legal or len(r.violations) <= len(best_res.violations))
                    and val > best_val + 1e-6
                )
            ):
                best_val, best_st, best_res = val, cand, r
                best_anoint_bud_ok, best_anoint_tot = ok_a, tot_a
    return best_st, best_res


def _enforce_clean_hygiene(
    nodes: Sequence[str],
    graph: tg.TreeGraph,
    root: str,
    budget: int,
    weights: Mapping[str, float],
    *,
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
    max_sockets: int | None = None,
) -> list[str]:
    """Guarantee ZERO dead-end, redundant, or zero-notable attribute nodes (even around locked required nodes!)."""
    req_s = {str(n) for n in required_nodes} - {str(root)}
    init_ks = {str(n) for n in nodes if graph.eff_nodes.get(str(n), {}).get("isKeystone")} | req_s
    forb_s = (
        ({str(n) for n in forbidden_nodes} - {str(root)})
        | {nid for nid, nd in graph.eff_nodes.items() if nd.get("isKeystone") and nid not in init_ks}
    ) - req_s

    def _hyg(ns: set[str]) -> int:
        h = ta.audit_attribute_node_hygiene(ns, graph.adj, graph.eff_nodes, root=root)
        return len(h.dead_end_attrs) + len(h.redundant_attrs) + len(h.zero_notable_sub_attrs)

    def _sock_ok(nid: str, cur_s: int) -> bool:
        return max_sockets is None or not graph.eff_nodes.get(nid, {}).get("isJewelSocket") or cur_s < max_sockets

    def _frontier(ns: set[str]) -> set[str]:
        cs = sum(1 for n in ns if graph.eff_nodes.get(n, {}).get("isJewelSocket"))
        return {
            nb
            for u in (ns | {str(root)})
            for nb in graph.adj.get(u, ())
            if nb != str(root) and nb not in ns and nb not in forb_s and _sock_ok(nb, cs)
        }

    rep = ets.repair_tree_hygiene(
        list(nodes), graph, root, budget, weights, required_nodes=req_s, forbidden_nodes=forb_s, max_sockets=max_sockets
    )
    cur = {str(n) for n in (rep if rep is not None else nodes)} - {str(root)}
    # Trim excess non-required leaves if input/repair exceeded budget.
    while len(cur) > budget:
        rem_over = [
            u
            for u in sorted(cur - req_s, key=lambda s: (weights.get(s, 0.0), _node_sort_key(s)))
            if prog.verify_connected(cur - {u}, root, graph.adj)
        ]
        if not rem_over:
            break
        clean_over = [u for u in rem_over if _hyg(cur - {u}) == 0]
        cur.remove(clean_over[0] if clean_over else rem_over[0])
    # Only return early if clean, exact budget, and no multi-node non-required attribute chain remains contractible.
    if _hyg(cur) == 0 and len(cur) == budget:
        has_attr_chain = any(
            ta.is_attribute_node(n, graph.eff_nodes)
            and any(
                nb in cur and nb not in req_s and ta.is_attribute_node(nb, graph.eff_nodes)
                for nb in graph.adj.get(n, ())
            )
            for n in (cur - req_s)
        )
        if not has_attr_chain:
            return _sorted_nodes(cur)

    for _ in range(max(16, len(cur) - len(req_s) + 4)):
        if (cb := _hyg(cur)) == 0:
            break
        rem_u = [
            u
            for u in sorted(cur - req_s, key=lambda s: (weights.get(s, 0.0), _node_sort_key(s)))
            if prog.verify_connected(cur - {u}, root, graph.adj)
        ]
        if not rem_u:
            break
        better = [(nb, weights.get(u, 0.0), u) for u in rem_u if (nb := _hyg(cur - {u})) < cb]
        cur.remove(min(better)[2] if better else rem_u[0])

    def _refill_to_budget() -> None:
        nonlocal forb_s
        while len(cur) < budget and (fr := _frontier(cur)):
            if clean := [n for n in fr if not ta.is_attribute_node(n, graph.eff_nodes) and _hyg(cur | {n}) == 0]:
                cur.add(max(clean, key=lambda n: (weights.get(n, 0.0), -_node_sort_key(n))))
                continue
            rem_pts, best_p = budget - len(cur), None
            if rem_pts >= 2:
                cs = sum(1 for n in cur if graph.eff_nodes.get(n, {}).get("isJewelSocket"))
                q: deque[tuple[str, tuple[str, ...]]] = deque((f, (f,)) for f in _sorted_nodes(fr))
                seen = set(cur) | {str(root)} | fr
                while q:
                    u, p = q.popleft()
                    if len(p) >= 2 and not ta.is_attribute_node(u, graph.eff_nodes):
                        nd_u = graph.eff_nodes.get(u, {})
                        goal = bool(nd_u.get("isNotable") or nd_u.get("isKeystone") or nd_u.get("isJewelSocket"))
                        if (goal or len(p) <= 3) and _hyg(cur | set(p)) == 0:
                            sc_p = (sum(weights.get(x, 0.0) for x in p) + (5.0 if goal else 0.0)) / len(p)
                            best_p = (sc_p, p) if (best_p is None or sc_p > best_p[0]) else best_p
                            if goal:
                                continue
                    if len(p) < min(8, rem_pts):
                        for nb in graph.adj.get(u, ()):
                            if nb not in seen and nb not in forb_s and _sock_ok(nb, cs):
                                seen.add(nb)
                                q.append((nb, (*p, nb)))
            if best_p is not None:
                cur.update(best_p[1])
                continue
            peel = [
                u
                for u in sorted(cur - req_s, key=lambda s: (weights.get(s, 0.0), _node_sort_key(s)))
                if prog.verify_connected(cur - {u}, root, graph.adj) and _hyg(cur - {u}) == 0
            ]
            if peel and len(cur) > len(req_s):
                cur.remove(peel[0])
                forb_s = forb_s | {peel[0]}
                continue
            break

    _refill_to_budget()

    for _ in range(8):
        contracted, vis_a = False, set()
        attr_s = {n for n in cur if n not in req_s and ta.is_attribute_node(n, graph.eff_nodes)}
        for sa in _sorted_nodes(attr_s):
            if sa in vis_a:
                continue
            comp, dq = set(), deque([sa])
            vis_a.add(sa)
            while dq:
                comp.add(u := dq.popleft())
                for nb in graph.adj.get(u, ()):
                    if nb in attr_s and nb not in vis_a:
                        vis_a.add(nb)
                        dq.append(nb)
            eps = _sorted_nodes(
                {nb for u in comp for nb in graph.adj.get(u, ()) if nb in (cur | {str(root)}) and nb not in comp}
            )
            if len(comp) < 2 or len(eps) != 2:
                continue
            rem_tree = cur - comp
            base_socks = sum(1 for n in rem_tree if graph.eff_nodes.get(n, {}).get("isJewelSocket"))
            q_sp: deque[tuple[str, tuple[str, ...]]] = deque([(eps[0], ())])
            seen_sp, shorter = {eps[0]}, None
            while q_sp and shorter is None:
                u, path = q_sp.popleft()
                if len(path) >= len(comp):
                    continue
                cur_socks = base_socks + sum(
                    1 for x in path if x not in rem_tree and graph.eff_nodes.get(x, {}).get("isJewelSocket")
                )
                for nb in graph.adj.get(u, ()):
                    if nb == eps[1]:
                        shorter = path
                        break
                    if (
                        nb not in seen_sp
                        and nb not in forb_s
                        and nb not in comp
                        and nb != str(root)
                        and (nb in rem_tree or _sock_ok(nb, cur_socks))
                    ):
                        seen_sp.add(nb)
                        q_sp.append((nb, (*path, nb)))
            if (
                shorter is not None
                and prog.verify_connected(tr := (cur - comp) | set(shorter), root, graph.adj)
                and _hyg(tr) == 0
            ):
                cur, contracted = tr, True
                break
        if not contracted:
            break

    if len(cur) < budget:
        _refill_to_budget()
    return _sorted_nodes(cur)


def _compute_socket_radius_bonuses(
    state: sim.BuildState,
    graph: tg.TreeGraph,
    node_stats: Mapping[str, Mapping[str, float]],
    *,
    forbidden: set[str] | frozenset[str] = frozenset(),
) -> dict[str, float]:
    """Compute dimensionless per-socket radius-jewel value bonuses for ``exact_tree_solver``.

    Active in ``late``/``chase`` tiers (where radius jewels like Time-Lost, Against the Darkness,
    and Controlled Metamorphosis are available) or whenever a radius jewel is already equipped.
    Returns ``{}`` in Act 1 or when no radius-jewel potential applies.
    """
    stage = state.stage
    if stage.act_num == 1:
        return {}
    has_equipped_radius = any(
        isinstance(jw, (je.AgainstTheDarknessJewel, je.TimeLostJewel, je.ControlledMetamorphosisJewel))
        for jw in state.jewels.values()
    )
    if stage.tier not in ("late", "chase") and not has_equipped_radius:
        return {}

    geom = je.get_default_geometry()
    fb_w = _node_weights_fallback(node_stats)
    raw_scores: dict[str, float] = {}
    for nid, nd in graph.eff_nodes.items():
        if not nd.get("isJewelSocket") or nid in forbidden or nid not in geom.regular_jewel_sockets:
            continue
        try:
            in_rad = geom.nodes_in_circle(
                nid,
                "medium",
                include_small=True,
                include_attribute=False,
                include_notable=True,
                include_keystone=False,
                include_jewel_socket=False,
                ascendancy_id=state.ascendancy_id,
            )
        except (KeyError, ValueError):
            continue
        sc = 0.0
        for u in in_rad:
            us = str(u)
            if us in forbidden:
                continue
            w_u = max(0.0, float(fb_w.get(us, 0.0)))
            if w_u <= 0.0:
                continue
            is_not = bool(graph.eff_nodes.get(us, {}).get("isNotable"))
            sc += (1.0 if is_not else 0.25) * w_u
        raw_scores[nid] = sc

    if not raw_scores:
        return {}
    max_raw = max(raw_scores.values())
    bonuses: dict[str, float] = {}
    for nid, sc in raw_scores.items():
        b_val = (0.04 * (sc / max_raw)) if max_raw > 1e-9 else 0.0
        eq_jw = state.jewels.get(nid)
        if isinstance(eq_jw, (je.AgainstTheDarknessJewel, je.TimeLostJewel, je.ControlledMetamorphosisJewel)):
            b_val += 0.015
        if b_val > 1e-6:
            bonuses[nid] = round(b_val, 6)
    return bonuses


def _optimize_passive_tree(
    state: sim.BuildState,
    config: OptimizerConfig,
    *,
    prev_result: UnifiedStageResult | None = None,
    deadline: float | None = None,
    extra_required_nodes: Sequence[str] = (),
    ws_only: bool = False,
    do_local_polish: bool | None = None,
    target_spine_nodes: frozenset[str] = frozenset(),
    target_spine_bridges: frozenset[str] = frozenset(),
    weights_out: dict[str, float] | None = None,
) -> tuple[sim.BuildState, sim.SimResult, tg.TreeGraph, dict[str, dict[str, float]]]:
    """Optimize passive tree + travel attributes + WS split using ``core.exact_tree_solver`` & ``core.progression``."""
    spec, stage = state.spec, state.stage
    has_wc = any(eq.enabled and cat.load_skill_spec(eq.name).is_warcry for eq in state.skills)
    graph, node_stats = _preparsed_tree_node_stats(
        spec.class_name,
        state.ascendancy_id,
        spec.tree_root,
        spec.build_id,
        spec.allowed_weapon_classes,
        is_dual_wield=_is_dw_equipped(state.items),
        uses_warcry=has_wc,
    )

    kept_disc: tuple[str, ...] = ()
    if state.disconnected_nodes:
        raw_disc = tuple(_sorted_nodes({str(n) for n in state.disconnected_nodes}))
        if ws_only or not state.jewels:
            kept_disc = raw_disc
        else:
            geom_d = je.get_default_geometry()
            unlocked_d: set[str] = set()
            for jw_d in state.jewels.values():
                if isinstance(jw_d, je.FromNothingJewel):
                    try:
                        unlocked_d.update(
                            geom_d.from_nothing_allocatable(jw_d.keystone_name, ascendancy_id=state.ascendancy_id)
                        )
                    except (KeyError, ValueError):
                        pass
                elif isinstance(jw_d, je.ControlledMetamorphosisJewel):
                    try:
                        unlocked_d.update(
                            geom_d.controlled_metamorphosis_allocatable(
                                jw_d.socket_nid, jw_d.ring_name, ascendancy_id=state.ascendancy_id
                            )
                        )
                    except (KeyError, ValueError):
                        pass
            kept_disc = tuple(_sorted_nodes(set(raw_disc) & unlocked_d)) if unlocked_d else raw_disc
    dead = dead_archetype_node_ids(spec, state.skills, items=state.items)
    forb_base = (set(scoring.BANNED_PLAYFEEL_KEYSTONES) | set(dead)) - {spec.tree_root}
    if kept_disc:
        forb_base.update(kept_disc)
    if stage.act_num == 1:
        forb_base.update(
            nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket") and nid != spec.tree_root
        )

    eff_budget = max(0, _eff_passive_budget(stage, state.asc_nodes, graph) - len(kept_disc))
    prev_sh, prev_tm = (prev_result.state.shared_nodes, prev_result.state.travel_map) if prev_result else ((), None)
    lock_prev = bool(prev_result and stage.max_respec_from_prev == 0)
    bounded = bool(prev_result and stage.max_respec_from_prev is not None and stage.max_respec_from_prev > 0)
    ws_cap_pre = ws_point_cap_for_stage(stage, state.asc_nodes)
    if lock_prev and prev_result:
        pw1, pw2 = prev_result.state.ws1_nodes, prev_result.state.ws2_nodes
    elif bounded and prev_result:
        cand_pw1, cand_pw2 = prev_result.state.ws1_nodes, prev_result.state.ws2_nodes
        if (
            len(cand_pw1) <= ws_cap_pre
            and len(cand_pw2) <= ws_cap_pre
            and len(prev_sh) + max(len(cand_pw1), len(cand_pw2)) <= eff_budget
        ):
            pw1, pw2 = cand_pw1, cand_pw2
        else:
            pw1, pw2 = (), ()
    else:
        pw1, pw2 = (), ()

    req_nodes: tuple[str, ...] = prev_sh if (lock_prev and prev_sh) else ()
    if extra_required_nodes:
        req_nodes = tuple(_sorted_nodes((*req_nodes, *extra_required_nodes)))
    forb = (forb_base - set(req_nodes)) | set(pw1) | set(pw2) | set(kept_disc)
    if sim.KS_CHAOS_INOCULATION in set(req_nodes) or sim.KS_CHAOS_INOCULATION in {str(n) for n in state.shared_nodes}:
        forb.update(_CI_INCOMPATIBLE_NODES)
    max_s = 0 if stage.act_num == 1 else None
    max_flips = (
        stage.max_respec_from_prev if (bounded and prev_result and stage.max_respec_from_prev is not None) else None
    )
    min_fun = int(getattr(stage, "min_fun_criteria", 0) or 0)
    sh_budget = max(len(req_nodes), eff_budget - max(len(pw1), len(pw2)))
    inc_res_pt: sim.SimResult | None = None
    if not extra_required_nodes and not ws_only and state.shared_nodes:
        try:
            inc_res_pt = sim.evaluate_build_state(state)
        except (KeyError, ValueError, RuntimeError, TypeError):
            inc_res_pt = None

    def _mk_state_for_tree(sh: Sequence[str], w1: Sequence[str], w2: Sequence[str]) -> sim.BuildState:
        c = copy.copy(state)
        c.shared_nodes, c.ws1_nodes, c.ws2_nodes = tuple(sh), tuple(w1), tuple(w2)
        c.disconnected_nodes = kept_disc
        c.jewels = _sync_socket_jewels(c)
        if c.disconnected_nodes:
            if c.jewels:
                geom_mk = je.get_default_geometry()
                unlocked_mk: set[str] = set()
                for jw_mk in c.jewels.values():
                    if isinstance(jw_mk, je.FromNothingJewel):
                        try:
                            unlocked_mk.update(
                                geom_mk.from_nothing_allocatable(jw_mk.keystone_name, ascendancy_id=c.ascendancy_id)
                            )
                        except (KeyError, ValueError):
                            pass
                    elif isinstance(jw_mk, je.ControlledMetamorphosisJewel):
                        try:
                            unlocked_mk.update(
                                geom_mk.controlled_metamorphosis_allocatable(
                                    jw_mk.socket_nid, jw_mk.ring_name, ascendancy_id=c.ascendancy_id
                                )
                            )
                        except (KeyError, ValueError):
                            pass
                c.disconnected_nodes = tuple(_sorted_nodes(set(c.disconnected_nodes) & unlocked_mk))
            else:
                c.disconnected_nodes = ()
        c.travel_map = _plan_travel_map_for_state(
            c,
            prev_travel_map=prev_tm,
            lock_prev_travel=lock_prev,
            max_travel_flips=max_flips,
            attr_safety_margin=config.attr_safety_margin,
        )
        return c

    qualified_spine: frozenset[str] = frozenset()
    is_full = config.mode == "full"
    solve_dl = (
        (deadline - 6.0)
        if (
            config.enable_ws_split
            and ws_cap_pre > 0
            and is_full
            and deadline is not None
            and (deadline - time.perf_counter()) > 14.0
        )
        else deadline
    )

    def _eval_nodes(nl: list[str]) -> tuple[float, dict[str, Any]] | None:
        if solve_dl is not None and time.perf_counter() >= solve_dl:
            return None
        c = _mk_state_for_tree(nl, pw1, pw2)
        r = sim.evaluate_build_state(c)
        respec_pen = 0.0
        if bounded and prev_result and stage.max_respec_from_prev is not None:
            over = _total_stage_respec(prev_result.state, c) - int(stage.max_respec_from_prev)
            if over > 0:
                respec_pen = 25.0 * over
        ws_pen = 0.0
        if (pw1 or pw2) and prog.validate_weapon_set_split(
            nl, pw1, pw2, spec.tree_root, graph.adj, max_ws_points=ws_cap_pre
        ):
            ws_pen = 50.0
        spine_bonus = 0.0025 * sum(1 for n in nl if n in qualified_spine) if qualified_spine else 0.0
        sc_v = r.objective + spine_bonus - (0.0 if r.legal else 3.0 * len(r.violations)) - respec_pen - ws_pen
        return (sc_v, {"state": c, "res": r})

    def _make_delta(base_nodes: list[str]):
        bs = _mk_state_for_tree(base_nodes, pw1, pw2)
        br = sim.evaluate_build_state(bs, relax_attrs=True)
        base_fatal = {
            v
            for v in br.violations
            if ("Spirit over-reserved" in v or "fatal 1-Life bypass" in v or "self-life drain unsustainable" in v)
        }

        def _metrics_of(r: sim.SimResult) -> dict[str, float]:
            pool = max(1.0, float(min(r.defense_ws1.total_hit_pool, r.defense_ws2.total_hit_pool)))
            regen = max(1.0, float(min(r.ws1_stats.mana_regen_s, r.ws2_stats.mana_regen_s)))
            m_val = 0.25 * math.log(regen)
            for rep in (r.boss, r.clear, r.expedition):
                mr = rep.mana_report
                if mr is not None:
                    m_val += 0.50 * (float(mr.min_pct_exact) / 100.0)
                    if mr.total_drain_deficit > 0.0:
                        m_val -= 0.50 * math.log1p(float(mr.total_drain_deficit) / max(1.0, float(mr.pool_max)))
            ms = float(r.ws1_stats.move_speed_pct)
            ms_floor = 20.0 if stage.tier in ("late", "chase") else 10.0
            ms_comfort = 30.0 if stage.tier in ("late", "chase") else 20.0
            # Fold smooth sub-comfort / hard-floor MS penalty into exp_clear on log scale so
            # exact_tree_solver prices +MS nodes and penalizes -3% MS nodes like Resolute Reach.
            ms_pen = 0.0
            if ms < ms_comfort:
                ms_pen += 0.04 * (ms_comfort - ms) / 10.0
            if ms < ms_floor:
                ms_pen += 0.50 * (ms_floor - ms) / max(1.0, ms_floor)
            ms_log_adj = max(-8.0, -ms_pen / max(0.05, float(ets.UNIFIED_EXPEDITION_CLEAR_WEIGHT)))
            return {
                "boss": max(1.0, float(r.boss.dps)),
                "clear": max(1.0, float(r.clear.dps)),
                "exp_clear": max(1.0, float(r.expedition.dps) * math.exp(ms_log_adj)),
                "pool": pool,
                "ehp": max(1.0, float(r.pob_ehp_est)),
                "mana": m_val,
                "move_speed": ms,
            }

        base_m = _metrics_of(br)
        probe_cache: dict[tuple[tuple[str, float], ...], Mapping[str, float] | None] = {}

        def _delta(dm: Mapping[str, float]) -> Mapping[str, float] | None:
            if not dm:
                return base_m
            if "__spine_lookahead__" in dm:
                scale = math.exp(0.0025 * float(dm["__spine_lookahead__"]))
                return {
                    **base_m,
                    "boss": base_m["boss"] * scale,
                    "clear": base_m["clear"] * scale,
                    "exp_clear": base_m["exp_clear"] * scale,
                }
            ck = tuple(sorted((str(k), round(float(v), 6)) for k, v in dm.items()))
            if ck in probe_cache:
                return probe_cache[ck]
            rp_sim = sim.evaluate_build_state(bs, extra_tree_stats=dm, relax_attrs=True)
            for v in rp_sim.violations:
                if (
                    "Spirit over-reserved" in v or "fatal 1-Life bypass" in v or "self-life drain unsustainable" in v
                ) and v not in base_fatal:
                    probe_cache[ck] = None
                    return None
            out_m = _metrics_of(rp_sim)
            probe_cache[ck] = out_m
            return out_m

        return _delta

    dp_ns = dict(node_stats)
    if stage.act_num != 1:
        jp_c = {"inc_phys": 14.0, "inc_attack": 10.0, "es_pct": 8.0, "evasion_pct": 8.0}
        jp_e = {"inc_phys": 24.0, "attack_speed": 6.0, "es_pct": 14.0, "evasion_pct": 14.0, "armour_pct": 14.0}
        jp_l = {
            "inc_phys": 35.0,
            "attack_speed": 8.0,
            "crit_multi": 18.0,
            "es_pct": 20.0,
            "evasion_pct": 20.0,
            "armour_pct": 20.0,
        }
        jp = jp_c if stage.is_campaign else (jp_e if stage.tier == "early" else jp_l)
        for nid, nd in graph.eff_nodes.items():
            if nd.get("isJewelSocket") and nid not in forb:
                dp_ns[nid] = dict(jp)

    if (target_spine_nodes or target_spine_bridges) and not ws_only:
        seed_center = list(req_nodes) if req_nodes else list(state.shared_nodes)
        sp_delta = _make_delta(seed_center)
        sp_base = sp_delta({})
        if sp_base is not None:
            cand_keys = sorted({k for n in target_spine_nodes if n not in forb for k in dp_ns.get(n, {})})
            key_sens: dict[str, float] = {}
            for k in cand_keys:
                mp = sp_delta({k: 10.0})
                if mp is None:
                    key_sens[k] = -1.0
                    continue
                db = math.log(max(1.0, mp["boss"]) / max(1.0, sp_base["boss"]))
                dc = math.log(max(1.0, mp["clear"]) / max(1.0, sp_base["clear"]))
                de = math.log(max(1.0, mp["ehp"]) / max(1.0, sp_base["ehp"]))
                dp_v = math.log(max(1.0, mp["pool"]) / max(1.0, sp_base["pool"]))
                dm_v = float(mp["mana"]) - float(sp_base["mana"])
                dms_v = float(mp.get("move_speed", 0.0)) - float(sp_base.get("move_speed", 0.0))
                key_sens[k] = (0.5 * db + 0.5 * dc + 0.15 * de + 0.10 * dp_v + 0.10 * dm_v + 0.004 * dms_v) / 10.0
            qual_set: set[str] = set()
            for n in target_spine_bridges:
                if n not in forb and ta.is_attribute_node(n, graph.eff_nodes):
                    qual_set.add(n)
            for n in target_spine_nodes:
                if n in forb or ta.is_attribute_node(n, graph.eff_nodes):
                    continue
                st_n = dp_ns.get(n)
                if not st_n:
                    continue
                if sum(float(v) * key_sens.get(k, 0.0) for k, v in st_n.items()) > 1e-7:
                    qual_set.add(n)
            qualified_spine = frozenset(qual_set)
            for n in qualified_spine:
                if not graph.eff_nodes.get(n, {}).get("isJewelSocket"):
                    dp_ns[n] = {**dp_ns.get(n, {}), "__spine_lookahead__": 1.0}
    fb_w = _node_weights_fallback(dp_ns)
    sock_radius_bonuses = _compute_socket_radius_bonuses(state, graph, dp_ns, forbidden=forb)

    def _solve_tree(
        budget: int,
        required: tuple[str, ...],
        forbidden: set[str],
        initial: Sequence[str] | None,
    ) -> tuple[list[str], dict[str, float], sim.SimResult | None]:
        def _fallback_nodes() -> list[str]:
            req_s_set = {str(n) for n in required}
            init_list = [str(n) for n in initial if str(n) not in forbidden or str(n) in req_s_set] if initial else []
            seed_nodes: list[str] = list(init_list) if init_list else list(required)
            if required:
                root_s = str(spec.tree_root)
                connected_seed: set[str] = {root_s}

                def _bfs_path(target: str, blocked: set[str]) -> list[str] | None:
                    if target == root_s:
                        return [root_s]
                    q_b: deque[str] = deque([root_s])
                    prev_b: dict[str, str | None] = {root_s: None}
                    while q_b:
                        u_b = q_b.popleft()
                        for nb_b in graph.adj.get(u_b, ()):
                            nb_s = str(nb_b)
                            if nb_s in prev_b:
                                continue
                            if nb_s in blocked and nb_s != target:
                                continue
                            prev_b[nb_s] = u_b
                            if nb_s == target:
                                path_b: list[str] = []
                                cur_b: str | None = nb_s
                                while cur_b is not None:
                                    path_b.append(cur_b)
                                    cur_b = prev_b[cur_b]
                                return path_b
                            q_b.append(nb_s)
                    return None

                for req_n in required:
                    req_s = str(req_n)
                    if req_s in connected_seed:
                        continue
                    path_r = _bfs_path(req_s, forbidden)
                    if path_r is None:
                        path_r = _bfs_path(req_s, set())
                    if path_r is not None:
                        connected_seed.update(path_r)
                    else:
                        connected_seed.add(req_s)
                if init_list:
                    connected_seed.update(init_list)
                seed_nodes = list(connected_seed)
            return _enforce_clean_hygiene(
                seed_nodes,
                graph,
                spec.tree_root,
                budget,
                fb_w,
                required_nodes=required,
                forbidden_nodes=forbidden,
                max_sockets=max_s,
            )

        use_lp = is_full if do_local_polish is None else bool(do_local_polish)
        dp_kw = {
            "initial_nodes": list(initial) if initial else None,
            "required_nodes": required,
            "forbidden_nodes": forbidden,
            "max_sockets": max_s,
            "max_iters": config.dp_iters,
            "pareto_profile": config.dp_pareto_profile,
            "max_real_evals_per_iter": config.dp_max_real_evals,
            "do_local_polish": use_lp,
            "polish_max_rounds": 10 if use_lp else 0,
            "polish_branch_swaps": use_lp,
            "polish_max_1for1_evals": 240 if use_lp else 0,
            "polish_max_branch_evals": 64 if use_lp else 0,
            "socket_radius_bonuses": ({k: v for k, v in sock_radius_bonuses.items() if k not in forbidden} or None),
            "socket_value_mult": (
                3.0 if stage.tier == "chase" else 2.2 if stage.tier == "late" else 1.5 if stage.tier == "mid" else 1.0
            ),
            "enable_trust_region": is_full,
            "enable_path_relinking": is_full,
            "enable_lns": is_full,
            "lns_max_rounds": 2 if is_full else 0,
            "relink_max_guides": 4 if is_full else 0,
            "seed": config.seed + stage.stage_num * 97,
            "deadline": solve_dl,
        }
        try:
            with _ForkBatch(_eval_nodes, config.max_workers, min_batch=24) as fb:
                dp_kw["eval_batch_fn"] = lambda nls, _fb=fb: _fb.map([(nl,) for nl in nls], deadline=solve_dl)
                sres = ets.solve_global_passive_tree(
                    graph, spec.tree_root, budget, dp_ns, _eval_nodes, _make_delta, **dp_kw
                )
            nodes = list(sres.nodes)
            weights = dict(sres.node_weights)
            res_meta = sres.meta.get("res") if isinstance(sres.meta, Mapping) else None
            return nodes, weights, (res_meta if isinstance(res_meta, sim.SimResult) else None)
        except (RuntimeError, _DeadlineReached, OSError):
            return _fallback_nodes(), fb_w, None

    # Full shared tree candidate (or locked previous split skeleton).
    if ws_only:
        solved_w = dict(fb_w)
        best_st = copy.copy(state)
        best_st.travel_map = _plan_travel_map_for_state(
            best_st,
            prev_travel_map=prev_tm,
            lock_prev_travel=lock_prev,
            max_travel_flips=max_flips,
            attr_safety_margin=config.attr_safety_margin,
        )
        best_res = sim.evaluate_build_state(best_st)
    else:
        raw_best_nodes, solved_w, best_res_opt = _solve_tree(
            sh_budget,
            req_nodes,
            forb,
            prev_sh if (lock_prev and prev_sh) else (state.shared_nodes if state.shared_nodes else (prev_sh or None)),
        )
        best_nodes = _enforce_clean_hygiene(
            raw_best_nodes,
            graph,
            spec.tree_root,
            sh_budget,
            solved_w,
            required_nodes=req_nodes,
            forbidden_nodes=forb,
            max_sockets=max_s,
        )
        if tuple(best_nodes) != tuple(raw_best_nodes):
            best_res_opt = None
        if bounded and prev_result and stage.max_respec_from_prev is not None:
            cand = _mk_state_for_tree(best_nodes, pw1, pw2)
            ws_split_bad = bool(
                (pw1 or pw2)
                and prog.validate_weapon_set_split(
                    best_nodes, pw1, pw2, spec.tree_root, graph.adj, max_ws_points=ws_cap_pre
                )
            )
            if ws_split_bad or _total_stage_respec(prev_result.state, cand) > int(stage.max_respec_from_prev):
                keep = [n for n in prev_sh if n not in dead]
                keep_ok = (
                    len(set(prev_sh) - set(keep)) <= int(stage.max_respec_from_prev)
                    and prog.verify_connected(set(keep), spec.tree_root, graph.adj)
                    and (
                        not (pw1 or pw2)
                        or not prog.validate_weapon_set_split(
                            keep, pw1, pw2, spec.tree_root, graph.adj, max_ws_points=ws_cap_pre
                        )
                    )
                )
                req_f = tuple(keep) if keep_ok else tuple(prev_sh)
                forb_f = (forb_base - set(req_f)) | set(pw1) | set(pw2) | set(kept_disc)
                if sim.KS_CHAOS_INOCULATION in set(req_f) or sim.KS_CHAOS_INOCULATION in {
                    str(n) for n in state.shared_nodes
                }:
                    forb_f.update(_CI_INCOMPATIBLE_NODES)
                raw_fb_nodes, solved_w, best_res_opt = _solve_tree(sh_budget, req_f, forb_f, req_f)
                best_nodes = _enforce_clean_hygiene(
                    raw_fb_nodes,
                    graph,
                    spec.tree_root,
                    sh_budget,
                    solved_w,
                    required_nodes=req_f,
                    forbidden_nodes=forb_f,
                    max_sockets=max_s,
                )
                if tuple(best_nodes) != tuple(raw_fb_nodes):
                    best_res_opt = None
                req_nodes, forb = req_f, forb_f
        best_st = _mk_state_for_tree(best_nodes, pw1, pw2)
        best_res = sim.evaluate_build_state(best_st)
        if weights_out is not None:
            weights_out.update(solved_w)
        if (
            best_res_opt is not None
            and _is_strictly_better(best_res_opt, best_res, tol=1e-7, min_fun=min_fun)
            and tuple(best_nodes) == tuple(best_st.shared_nodes)
        ):
            # Prefer exact simulator result from solver metadata when hygiene left nodes unchanged.
            best_res = best_res_opt

    # Weapon Set split optimization: direct seed moves + dual-DP seeding compete against the full shared tree.
    ws_cap = ws_point_cap_for_stage(stage, best_st.asc_nodes)
    if (
        config.enable_ws_split
        and ws_cap > 0
        and eff_budget >= 2
        and (deadline is None or time.perf_counter() < deadline)
    ):
        ws_dl = min(deadline, time.perf_counter() + (45.0 if is_full else 4.0)) if deadline is not None else None
        if stage.is_campaign and deadline is not None:
            ws_dl = deadline
        _has_mm_ws = sim.NODE_MANIFOLD_MASTER in {str(n) for n in best_st.asc_nodes}
        p_sh_s = set(prev_sh) if lock_prev else set()
        p_w1_s = set(pw1) if lock_prev else set()
        p_w2_s = set(pw2) if lock_prev else set()

        def _eval_ws(sh: list[str], w1: list[str], w2: list[str]) -> tuple[float, dict[str, Any]] | None:
            if (
                (ws_dl is not None and time.perf_counter() >= ws_dl)
                or len(w1) > ws_cap
                or len(w2) > ws_cap
                or len(sh) + max(len(w1), len(w2)) > eff_budget
                or (
                    lock_prev
                    and not (p_sh_s.issubset(set(sh)) and p_w1_s.issubset(set(w1)) and p_w2_s.issubset(set(w2)))
                )
            ):
                return None
            if not (
                _hyg_clean(set(sh) | set(w1), graph, spec.tree_root)
                and _hyg_clean(set(sh) | set(w2), graph, spec.tree_root)
            ):
                return None
            c = _mk_state_for_tree(sh, w1, w2)
            if (
                prev_result is not None
                and stage.max_respec_from_prev is not None
                and _total_stage_respec(prev_result.state, c) > int(stage.max_respec_from_prev)
            ):
                return None
            r = sim.evaluate_build_state(c)
            return (r.objective - (0.0 if r.legal else 3.0 * len(r.violations)), {"state": c, "res": r})

        cb_w = (
            ("inc_aoe", 0.08),
            ("move_speed", 0.12),
            ("inc_area", 0.04),
            ("inc_atk_while_surrounded", 0.04),
            ("evasion_pct", 0.03),
        )
        bb_w = (
            ("inc_hit_boss", 0.10),
            ("dmg_vs_rare_unique", 0.08),
            ("inc_empowered", 0.06),
            ("crit_multi", 0.05),
            ("crit_dmg_bonus", 0.05),
            ("crit_chance_inc", 0.05),
            ("inc_phys", 0.04),
        )
        clr_w = {
            nid: float(bw) + sum(w * node_stats.get(nid, {}).get(k, 0.0) for k, w in cb_w)
            for nid, bw in solved_w.items()
        }
        bos_w = {
            nid: float(bw) + sum(w * node_stats.get(nid, {}).get(k, 0.0) for k, w in bb_w)
            for nid, bw in solved_w.items()
        }
        s_sh, s_w1, s_w2 = list(best_st.shared_nodes), list(best_st.ws1_nodes), list(best_st.ws2_nodes)
        if (
            _eval_ws(s_sh, s_w1, s_w2) is None
            and prev_result
            and stage.max_respec_from_prev is not None
            and len(prev_result.state.ws1_nodes) <= ws_cap
            and len(prev_result.state.ws2_nodes) <= ws_cap
        ):
            p1, p2 = list(prev_result.state.ws1_nodes), list(prev_result.state.ws2_nodes)
            p_tot = len(prev_result.state.shared_nodes) + max(len(p1), len(p2))
            if p_tot <= eff_budget and _eval_ws(list(prev_result.state.shared_nodes), p1, p2) is not None:
                s_sh, s_w1, s_w2 = list(prev_result.state.shared_nodes), p1, p2
                if p_tot < eff_budget:
                    target_sh = eff_budget - max(len(s_w1), len(s_w2))
                    filled_sh = _enforce_clean_hygiene(
                        s_sh,
                        graph,
                        spec.tree_root,
                        target_sh,
                        fb_w,
                        required_nodes=s_sh,
                        forbidden_nodes=forb | set(s_w1) | set(s_w2),
                        max_sockets=0 if stage.act_num == 1 else None,
                    )
                    if _eval_ws(filled_sh, s_w1, s_w2) is not None:
                        s_sh = filled_sh
        if _eval_ws(s_sh, s_w1, s_w2) is not None or (s_sh == list(best_st.shared_nodes) and not s_w1 and not s_w2):
            ws_forb = (forb - set(pw1) - set(pw2)) if bounded else forb
            # Dual-DP WS split seeding (when starting from empty split in full mode).
            if is_full and not s_w1 and not s_w2 and hasattr(ets, "seed_ws_split_from_dual_dp"):
                try:
                    _d_sh, _d_w1, _d_w2 = ets.seed_ws_split_from_dual_dp(
                        graph,
                        spec.tree_root,
                        clr_w,
                        bos_w,
                        eff_budget,
                        max_ws_points=ws_cap,
                        required_nodes=req_nodes,
                        forbidden_nodes=ws_forb | set(scoring.BANNED_PLAYFEEL_KEYSTONES),
                        use_cpp=True,
                    )
                    if (_d_w1 or _d_w2) and _eval_ws(_d_sh, _d_w1, _d_w2) is not None:
                        _ev_cur_ws = _eval_ws(s_sh, s_w1, s_w2)
                        _ev_dual_ws = _eval_ws(_d_sh, _d_w1, _d_w2)
                        if _ev_dual_ws is not None and (_ev_cur_ws is None or _ev_dual_ws[0] > _ev_cur_ws[0] - 0.15):
                            s_sh, s_w1, s_w2 = _d_sh, _d_w1, _d_w2
                            _d_st, _d_res = _ev_dual_ws[1]["state"], _ev_dual_ws[1]["res"]
                            if _is_strictly_better(_d_res, best_res, tol=1e-5, min_fun=min_fun):
                                best_st, best_res = _d_st, _d_res
                except (KeyError, ValueError, RuntimeError, TypeError, _DeadlineReached):
                    pass
            ws_kw = {
                "initial_ws1": s_w1,
                "initial_ws2": s_w2,
                "ws3_nodes": list(best_st.ws3_nodes) if _has_mm_ws else (),
                "allow_ws3": _has_mm_ws,
                "clear_node_weights": clr_w,
                "boss_node_weights": bos_w,
                "max_ws_points": ws_cap,
                "forbidden_nodes": ws_forb | set(scoring.BANNED_PLAYFEEL_KEYSTONES),
                "max_rounds": max(8, min(ws_cap + 4, 28)) if is_full else 2,
                "max_cands_per_round": 64 if is_full else 12,
                "allow_asymmetric": True,
                "seed_split_budget": True,
                "total_budget": eff_budget,
                "deadline": ws_dl,
            }
            with _ForkBatch(_eval_ws, config.max_workers, min_batch=24) as wfb:
                ws_kw["eval_batch_fn"] = lambda trs, _fb=wfb: _fb.map(
                    [(sh, w1, w2) for sh, w1, w2 in trs], deadline=ws_dl
                )
                try:
                    wr = ets.solve_ws_split_exact(s_sh, graph, spec.tree_root, _eval_ws, **ws_kw)
                except (RuntimeError, ValueError, _DeadlineReached):
                    wr = None
            if wr is not None and isinstance(wr.meta, Mapping) and "res" in wr.meta:
                w_st, w_res = wr.meta["state"], wr.meta["res"]
                ws_ok = not prog.validate_weapon_set_split(
                    wr.shared_nodes,
                    wr.ws1_nodes,
                    wr.ws2_nodes,
                    spec.tree_root,
                    graph.adj,
                    max_ws_points=ws_cap,
                )
                within_budget = len(wr.shared_nodes) + max(len(wr.ws1_nodes), len(wr.ws2_nodes)) <= eff_budget
                max_r_ws = (
                    int(stage.max_respec_from_prev)
                    if (prev_result is not None and stage.max_respec_from_prev is not None)
                    else None
                )
                inc_over_respec = bool(
                    max_r_ws is not None
                    and prev_result is not None
                    and _total_stage_respec(prev_result.state, best_st) > max_r_ws
                )
                cand_within_respec = bool(
                    max_r_ws is None or prev_result is None or _total_stage_respec(prev_result.state, w_st) <= max_r_ws
                )
                if (
                    ws_ok
                    and within_budget
                    and cand_within_respec
                    and _hyg_clean(set(wr.shared_nodes) | set(wr.ws1_nodes), graph, spec.tree_root)
                    and _hyg_clean(set(wr.shared_nodes) | set(wr.ws2_nodes), graph, spec.tree_root)
                    and (inc_over_respec or _is_strictly_better(w_res, best_res, tol=1e-5, min_fun=min_fun))
                ):
                    best_st, best_res = w_st, w_res

    actual_eff_budget = max(0, _eff_passive_budget(stage, best_st.asc_nodes, graph) - len(best_st.disconnected_nodes))
    cur_alloc = len(best_st.shared_nodes) + max(len(best_st.ws1_nodes), len(best_st.ws2_nodes), len(best_st.ws3_nodes))
    if cur_alloc < actual_eff_budget:
        f_sh_tgt = actual_eff_budget - max(len(best_st.ws1_nodes), len(best_st.ws2_nodes), len(best_st.ws3_nodes))
        f_forb = (
            (set(forb) - set(kept_disc))
            | set(scoring.BANNED_PLAYFEEL_KEYSTONES)
            | set(best_st.ws1_nodes)
            | set(best_st.ws2_nodes)
            | set(best_st.ws3_nodes)
            | set(best_st.disconnected_nodes)
        ) - set(best_st.shared_nodes)
        f_sh = _enforce_clean_hygiene(
            list(best_st.shared_nodes),
            graph,
            spec.tree_root,
            f_sh_tgt,
            fb_w,
            required_nodes=best_st.shared_nodes,
            forbidden_nodes=f_forb,
            max_sockets=0 if stage.act_num == 1 else None,
        )
        if (
            len(f_sh) > len(best_st.shared_nodes)
            and _hyg_clean(set(f_sh) | set(best_st.ws1_nodes), graph, spec.tree_root)
            and _hyg_clean(set(f_sh) | set(best_st.ws2_nodes), graph, spec.tree_root)
        ):
            fc = copy.copy(best_st)
            fc.shared_nodes = tuple(f_sh)
            fc.jewels = _sync_socket_jewels(fc)
            fc.travel_map = _plan_travel_map_for_state(
                fc,
                prev_travel_map=prev_result.state.travel_map if prev_result else None,
                lock_prev_travel=bool(prev_result and stage.max_respec_from_prev == 0),
                max_travel_flips=_remaining_travel_flips(prev_result, fc),
                attr_safety_margin=config.attr_safety_margin,
            )
            respec_ok = (
                prev_result is None
                or stage.max_respec_from_prev is None
                or _total_stage_respec(prev_result.state, fc) <= int(stage.max_respec_from_prev)
            )
            if respec_ok:
                f_res = sim.evaluate_build_state(fc)
                if f_res.legal or not best_res.legal:
                    best_st, best_res = fc, f_res

    if inc_res_pt is not None and inc_res_pt.legal:
        inc_respec_ok = (
            prev_result is None
            or stage.max_respec_from_prev is None
            or _total_stage_respec(prev_result.state, state) <= int(stage.max_respec_from_prev)
        )
        if inc_respec_ok and (
            not best_res.legal or _is_strictly_better(inc_res_pt, best_res, tol=1e-7, min_fun=min_fun)
        ):
            best_st, best_res = state, inc_res_pt

    return best_st, best_res, graph, node_stats


# ===========================================================================
# 6. Merged Fixed-Point Polish & Local-Optimality Certification
# ===========================================================================


def _surrounded_boss_active_from_res(res: sim.SimResult | None) -> bool:
    """Return True when the character satisfies Surrounded vs bosses (e.g. Constricting Command -4)."""
    if res is None:
        return False
    for ws in (res.ws1_stats, res.ws2_stats):
        if bool(getattr(ws, "surrounded_boss_active", False)):
            return True
        if float(ws.gear_stats.get("surrounded_fewer_enemies", 0.0) or 0.0) >= 4.0:
            return True
    return False


def _sup_static_rank(
    sup_cat: Mapping[str, cat.SupportEffect],
    name: str,
    *,
    surrounded_active: bool = False,
    mana_tight: bool = False,
) -> float:
    e = sup_cat.get(name)
    if e is None:
        return 0.0
    mults = (
        (e.more_damage - 1.0)
        + (e.more_phys - 1.0)
        + (e.more_melee_phys - 1.0)
        + (e.more_ele_attack - 1.0)
        + (e.more_area - 1.0)
        + (e.more_as - 1.0)
        + 0.35 * (e.momentum_more - 1.0)
        + 0.35 * (e.rageforged_more - 1.0)
        + 0.35 * (e.combo_finisher_more - 1.0)
        + (e.more_crit_chance - 1.0)
        + 0.5 * (e.more_max_phys - 1.0)
        + 0.5 * (e.execute_low_life_more - 1.0)
        + (e.meginord_more - 1.0)
        + 0.5 * (e.biting_frost_consume_more - 1.0)
    )
    adds = (
        e.inc_as
        + e.gain_extra_phys
        + e.gain_extra_cold
        + e.gain_extra_fire
        + e.gain_extra_light
        + e.gain_extra_chaos
        + e.close_combat_max_more
        + e.burgeon_cap
        + (e.inc_crit_dmg / 250.0)
        + e.open_wound_phys_taken_inc
        + e.atalui_max_extra_phys
        + e.ice_bite_extra_cold
        + e.crescendo_non_final_inc_as
    )
    extra = e.extra_fields or {}
    lm = str(getattr(e, "lineage_mechanic", "") or "")
    gem_lv_bonus = float(extra.get("gem_lv_bonus", 0.0) or 0.0)
    q_bonus = float(getattr(e, "quality_bonus", 0) or extra.get("gem_quality_bonus", 0.0) or 0.0)
    mana_ele_leech = bool(extra.get("mana_leech_from_elemental", False)) or lm == "oisins_oath"
    uhtred_bonus = (
        max(0.0, float(extra.get("life_flask_8s_more_dmg", 1.0) or 1.0) - 1.0)
        + 0.5 * float(extra.get("mana_flask_8s_inc_mana_cost_eff", 0.0) or 0.0)
        if (lm == "uhtreds_rite" or "life_flask_8s_more_dmg" in extra or "mana_flask_8s_inc_mana_cost_eff" in extra)
        else 0.0
    )
    atziri_comm_bonus = 0.25 if lm == "atziris_communion" else 0.0
    lucky_surr = bool(
        getattr(e, "lucky_hits_while_surrounded", False) or extra.get("lucky_hits_while_surrounded", False)
    )
    no_mana_surr = bool(
        getattr(e, "usable_without_mana_while_surrounded", False)
        or extra.get("usable_without_mana_while_surrounded", False)
    )
    defy_bonus = 0.0
    if lucky_surr:
        defy_bonus += 0.45 if surrounded_active else 0.15
    if no_mana_surr:
        defy_bonus += (0.40 if mana_tight else 0.25) if surrounded_active else (0.12 if mana_tight else 0.05)
    return (
        mults
        + adds
        + (0.35 if e.crescendo_double_final else 0.0)
        + 0.25 * float(e.extra_limit)
        + (0.30 if (e.more_cost < 0.95 or e.cost_mult < 0.95) else 0.0)
        + (0.05 if e.converts_mana_to_life_cost else 0.0)
        + (0.20 if e.rage_on_melee_hit > 0 else 0.0)
        + (0.20 if e.invert_ele_res_if_empowered else 0.0)
        + (0.20 if mana_ele_leech else 0.0)
        + uhtred_bonus
        + atziri_comm_bonus
        + defy_bonus
        + 0.15 * gem_lv_bonus
        + 0.01 * q_bonus
        + 0.80 * float(e.keep_charge_chance)
        + 0.80 * float(e.double_charge_benefit_chance)
        + 0.70 * float(e.extra_charge_chance)
        + 0.25 * float(e.mark_extra_activations)
        + 0.40 * (float(e.more_freeze_buildup) - 1.0)
        + (0.20 if e.shade_explosion_on_death else 0.0)
        + 0.015 * float(e.tier or 0)
    )


def _apply_passive_swap_lbl(
    sh_l: list[str], w1_l: list[str], w2_l: list[str], u: str, v: str
) -> tuple[list[str], list[str], list[str]]:
    ss, s1, s2 = set(sh_l), set(w1_l), set(w2_l)
    if u.startswith("ws1:") and v.startswith("ws1:"):
        s1 = (s1 - {u[4:]}) | {v[4:]}
    elif u.startswith("ws2:") and v.startswith("ws2:"):
        s2 = (s2 - {u[4:]}) | {v[4:]}
    elif u.startswith("ws1:") and v.startswith("ws2:"):
        s1, s2 = (s1 - {u[4:]}) | {v[4:]}, (s2 - {v[4:]}) | {u[4:]}
    else:
        ss = (ss - {u}) | {v}
    return _sorted_nodes(ss), _sorted_nodes(s1), _sorted_nodes(s2)


_CAMPAIGN_CHOICE_KEYS: tuple[str, ...] = (
    "clan_relic",
    "venom_draught",
    "karui_lesson",
    "tattoo_ngamahu",
    "tattoo_tasalio",
    "tattoo_tawhoa",
    "goddess_of_justice",
)


def _optimize_campaign_choices(
    state: sim.BuildState,
    cur_res: sim.SimResult,
    *,
    prev_result: UnifiedStageResult | None = None,
    attr_safety_margin: int = 10,
    min_fun: int = 0,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Fast coordinate + joint-tattoo search over all unlocked PoE2 1.0 campaign bonuses."""
    stage = state.stage
    act_num = stage.act_num
    if act_num == 1:
        return state, cur_res

    best_st, best_res = state, cur_res
    lock_perm_quests = prev_result is not None and prev_result.state.stage.tier == "late" and stage.tier == "chase"
    prev_tm = prev_result.state.travel_map if prev_result else None
    lock_prev = bool(prev_result and stage.max_respec_from_prev == 0)
    cc_cache: dict[tuple[mech.CampaignChoices, bool], tuple[sim.BuildState, sim.SimResult] | None] = {}

    def _eval_cc(
        cand_cc: mech.CampaignChoices, *, replan_tm: bool = False
    ) -> tuple[sim.BuildState, sim.SimResult] | None:
        if cand_cc == best_st.campaign_choices:
            return None
        ck = (cand_cc, replan_tm)
        if ck in cc_cache:
            return cc_cache[ck]
        cand = copy.copy(best_st)
        cand.campaign_choices = cand_cc
        if replan_tm:
            mf = _remaining_travel_flips(prev_result, cand)
            cand_tm = copy.copy(cand)
            cand_tm.travel_map = _plan_travel_map_for_state(
                cand_tm,
                prev_travel_map=prev_tm,
                lock_prev_travel=lock_prev or (mf == 0),
                max_travel_flips=mf,
                attr_safety_margin=attr_safety_margin,
                use_progression_planner=(mf is None),
            )
            if (
                prev_result is None
                or stage.max_respec_from_prev is None
                or _total_stage_respec(prev_result.state, cand_tm) <= int(stage.max_respec_from_prev)
            ):
                cand = cand_tm
        r_c = sim.evaluate_build_state(cand)
        if (
            replan_tm
            and r_c.legal
            and any(
                eq.enabled
                and eq.role in ("boss", "clear")
                and eq.gem_lv < _max_gem_lv_for_stage(eq.name, stage.char_lv, allow_corrupt_21=(stage.tier == "chase"))
                for eq in cand.skills
            )
        ):
            g_st, g_res = _restore_gem_levels(
                cand,
                r_c,
                min_fun=min_fun,
                prev_result=prev_result,
                attr_safety_margin=attr_safety_margin,
            )
            if _is_strictly_better(g_res, r_c, tol=1e-7, min_fun=min_fun):
                cand, r_c = g_st, g_res
        out_cc = (cand, r_c)
        cc_cache[ck] = out_cc
        return out_cc

    def _accept(r_c: sim.SimResult) -> bool:
        if best_res.legal and not r_c.legal:
            return False
        if not best_res.legal and r_c.legal:
            return True
        return _is_strictly_better(r_c, best_res, tol=1e-7, min_fun=min_fun)

    if lock_perm_quests and prev_result is not None:
        prev_cc = prev_result.state.campaign_choices
        locked_cc = replace(
            best_st.campaign_choices,
            venom_draught=prev_cc.venom_draught,
            karui_lesson=prev_cc.karui_lesson,
            tattoo_ngamahu=prev_cc.tattoo_ngamahu,
            tattoo_tasalio=prev_cc.tattoo_tasalio,
            tattoo_tawhoa=prev_cc.tattoo_tawhoa,
        )
        if locked_cc != best_st.campaign_choices:
            locked_out = _eval_cc(locked_cc, replan_tm=True)
            if locked_out is not None:
                best_st, best_res = locked_out

    non_tattoo: list[tuple[str, tuple[str, ...]]] = []
    if act_num is None or act_num >= 2:
        non_tattoo.append(("clan_relic", cc.CLAN_RELIC_OPTIONS))
    if not lock_perm_quests and (act_num is None or act_num >= 3):
        non_tattoo.append(("venom_draught", cc.VENOM_DRAUGHT_OPTIONS))
    if act_num is None or act_num >= 4:
        if not lock_perm_quests:
            non_tattoo.append(("karui_lesson", cc.KARUI_LESSON_OPTIONS))
        non_tattoo.append(("goddess_of_justice", cc.GODDESS_OF_JUSTICE_OPTIONS))

    for _ in range(2):
        changed = False
        for field_name, opts in non_tattoo:
            cur_val = getattr(best_st.campaign_choices, field_name)
            for opt_v in opts:
                if opt_v == cur_val:
                    continue
                out = _eval_cc(replace(best_st.campaign_choices, **{field_name: opt_v}), replan_tm=False)
                if out is not None and _accept(out[1]):
                    best_st, best_res, changed = out[0], out[1], True
                    cur_val = opt_v
        if not lock_perm_quests and (act_num is None or act_num >= 4):
            base_cc = best_st.campaign_choices
            best_t_out: tuple[sim.BuildState, sim.SimResult] | None = None
            for ng in cc.TATTOO_NGAMAHU_OPTIONS:
                for ts in cc.TATTOO_TASALIO_OPTIONS:
                    for tw in cc.TATTOO_TAWHOA_OPTIONS:
                        cand_cc = replace(
                            base_cc,
                            tattoo_ngamahu=ng,
                            tattoo_tasalio=ts,
                            tattoo_tawhoa=tw,
                        )
                        out = _eval_cc(cand_cc, replan_tm=True)
                        if out is None:
                            continue
                        if best_t_out is None:
                            if _accept(out[1]):
                                best_t_out = out
                        elif _is_strictly_better(out[1], best_t_out[1], tol=1e-7, min_fun=min_fun):
                            best_t_out = out
            if best_t_out is not None and _accept(best_t_out[1]):
                best_st, best_res, changed = best_t_out[0], best_t_out[1], True
        if not changed:
            break
    return best_st, best_res


def _polish_and_certify_stage(
    state: sim.BuildState,
    graph: tg.TreeGraph,
    node_stats: Mapping[str, Mapping[str, float]],
    config: OptimizerConfig,
    *,
    prev_result: UnifiedStageResult | None = None,
    deadline: float | None = None,
    min_ehp_est_floor: float | None = None,
) -> tuple[sim.BuildState, sim.SimResult, ep.StageOptimalityAudit | None]:
    """Run ``core.exact_polish.polish_stage_to_fixed_point`` + ``audit_stage_optimality`` to true local optimum."""
    stage, spec, sup_cat = state.stage, state.spec, cat._support_catalog()
    prev_sh, prev_tm = (prev_result.state.shared_nodes, prev_result.state.travel_map) if prev_result else ((), None)
    lock_prev = bool(prev_result and stage.max_respec_from_prev == 0)
    req_nodes = (set(prev_sh) if lock_prev else set()) | {str(sid) for sid in state.jewels}
    forb = (
        set(scoring.BANNED_PLAYFEEL_KEYSTONES) | set(dead_archetype_node_ids(spec, state.skills, items=state.items))
    ) - req_nodes
    forb.update(str(n) for n in state.disconnected_nodes)
    if stage.act_num == 1:
        forb.update(nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket"))
    if sim.KS_CHAOS_INOCULATION in req_nodes or sim.KS_CHAOS_INOCULATION in {str(n) for n in state.shared_nodes}:
        forb.update(_CI_INCOMPATIBLE_NODES)

    all_sups, max_sups = tuple(sup_cat.keys()), max(0, stage.max_links - 1)
    bars_init = {eq.name: tuple(eq.supports) for eq in state.skills if eq.enabled and eq.role in ("boss", "clear")}
    clear_prim_p = sim._select_primary_skill(state, "clear", 1)
    forb_sups_by_skill: dict[str, tuple[str, ...]] = {}
    for eq in state.skills:
        if (
            eq.enabled
            and eq.name in bars_init
            and (eq.role == "clear" or (clear_prim_p is not None and eq.name == clear_prim_p.name))
        ):
            forb_sups_by_skill[eq.name] = ("Concentrated Area",)
    _pol_res = sim.evaluate_build_state(state)
    _surr_pol = _surrounded_boss_active_from_res(_pol_res)
    _mt_pol = (not _pol_res.boss.mana_ok) or (not _pol_res.clear.mana_ok) or _state_mana_is_tight(state, _pol_res)
    pools_by_ranked: dict[str, tuple[str, ...]] = {}
    for skn, cur_bar in bars_init.items():
        ls = sks.datamined_legal_supports(
            skn,
            char_lv=stage.char_lv,
            max_support_tier=stage.max_support_tier,
            allow_lineage=stage.allow_lineage,
            candidate_pool=all_sups,
            forbidden_supports=forb_sups_by_skill.get(skn, ()),
        )
        rk = sorted(
            ls,
            key=lambda s: (-_sup_static_rank(sup_cat, s, surrounded_active=_surr_pol, mana_tight=_mt_pol), s),
        )
        lineage = [s for s in rk if _is_lineage_support(sup_cat, s) and _lineage_price_within_budget(s, stage)]
        pk = list(dict.fromkeys([*cur_bar, *rk[:28], *lineage]))
        pk.extend(
            [
                s
                for s in rk[28:]
                if s not in pk and any(tok in s.lower() for tok in ("efficiency", "inspiration", "mana", "lifetap"))
            ][:4]
        )
        if _surr_pol or _mt_pol:
            for defy_sn in ("Defy II", "Defy I"):
                if defy_sn in rk and defy_sn not in pk:
                    pk.append(defy_sn)
        for af in ("support_req_dex", "support_req_int", "support_req_str"):
            pk.extend([s for s in rk[28:] if s not in pk and getattr(gm.get_gem_meta(s), af, 0) > 0][:4])
        pools_by_ranked[skn] = tuple(pk)
    if len(all_sups) > 45 or (config.mode == "fast" and len(state.shared_nodes) > 25):
        pools_by = pools_by_ranked
    else:
        pools_by = {k: tuple(s for s in all_sups if s not in set(forb_sups_by_skill.get(k, ()))) for k in bars_init}
    max_links, min_links = dict.fromkeys(bars_init, max_sups), dict.fromkeys(bars_init, 0)

    lock_perm_quests_pol = prev_result is not None and prev_result.state.stage.tier == "late" and stage.tier == "chase"
    disc_ch, disc_dom = {}, {}
    if stage.act_num is None or stage.act_num >= 2:
        disc_ch["clan_relic"], disc_dom["clan_relic"] = state.campaign_choices.clan_relic, list(cc.CLAN_RELIC_OPTIONS)
    if not lock_perm_quests_pol and (stage.act_num is None or stage.act_num >= 3):
        disc_ch["venom_draught"], disc_dom["venom_draught"] = (
            state.campaign_choices.venom_draught,
            list(cc.VENOM_DRAUGHT_OPTIONS),
        )
    if stage.act_num is None or stage.act_num >= 4:
        if not lock_perm_quests_pol:
            disc_ch["karui_lesson"], disc_dom["karui_lesson"] = (
                state.campaign_choices.karui_lesson,
                list(cc.KARUI_LESSON_OPTIONS),
            )
            disc_ch["tattoo_ngamahu"], disc_dom["tattoo_ngamahu"] = (
                state.campaign_choices.tattoo_ngamahu,
                list(cc.TATTOO_NGAMAHU_OPTIONS),
            )
            disc_ch["tattoo_tasalio"], disc_dom["tattoo_tasalio"] = (
                state.campaign_choices.tattoo_tasalio,
                list(cc.TATTOO_TASALIO_OPTIONS),
            )
            disc_ch["tattoo_tawhoa"], disc_dom["tattoo_tawhoa"] = (
                state.campaign_choices.tattoo_tawhoa,
                list(cc.TATTOO_TAWHOA_OPTIONS),
            )
        disc_ch["goddess_of_justice"], disc_dom["goddess_of_justice"] = (
            state.campaign_choices.goddess_of_justice,
            list(cc.GODDESS_OF_JUSTICE_OPTIONS),
        )
    if sim.NODE_MANIFOLD_MASTER in {str(n) for n in state.asc_nodes} and state.asc_choices.get("ws2_mastery"):
        has_wc = any(eq.enabled and cat.load_skill_spec(eq.name).is_warcry for eq in state.skills)
        if lm := [m for m in _manifold_weapon_masteries() if m != sim.NODE_MASTERY_MALICE or has_wc]:
            disc_ch["ws2_mastery"], disc_dom["ws2_mastery"] = str(state.asc_choices["ws2_mastery"]), lm

    max_s = 0 if stage.act_num == 1 else None
    eff_budget = max(0, _eff_passive_budget(stage, state.asc_nodes, graph) - len(state.disconnected_nodes))
    min_fun = int(getattr(stage, "min_fun_criteria", 0) or 0)
    eval_cache: dict[Any, Any] = {}
    base_tm: list[dict[str, str]] = [dict(state.travel_map)]
    base_tm_sig: list[tuple[Any, ...]] = [
        (frozenset(state.shared_nodes), frozenset(state.ws1_nodes), frozenset(state.ws2_nodes), dict(bars_init))
    ]
    base_disc: list[dict[str, Any]] = [dict(disc_ch)]
    init_res = sim.evaluate_build_state(state)
    init_bud_ok, init_bud_tot, _ = _whole_build_cost_within_budget(state, stage)
    init_lin_cnt: dict[str, int] = {}
    for _b_sups in bars_init.values():
        for _s_b in _b_sups:
            if _is_lineage_support(sup_cat, _s_b):
                init_lin_cnt[_s_b] = init_lin_cnt.get(_s_b, 0) + 1

    tree_topo_memo: dict[tuple[frozenset[str], frozenset[str], frozenset[str]], tuple[bool, dict[str, je.Jewel]]] = {}
    _attr_stat_keys = frozenset({"str", "dex", "int", "all_attr", "pct_str", "pct_dex", "pct_int", "pct_all_attr"})
    delta_ctx_box: list[sim.EvalBaseContext | None] = [sim.prepare_passive_eval_context(state)]
    delta_ctx_sig: list[tuple[dict[str, tuple[str, ...]], dict[str, Any]]] = [(dict(bars_init), dict(disc_ch))]

    def _refresh_delta_ctx(
        st_in: sim.BuildState,
        bars_in: Mapping[str, tuple[str, ...]],
        disc_in: Mapping[str, Any],
    ) -> None:
        delta_ctx_box[0] = sim.prepare_passive_eval_context(st_in)
        delta_ctx_sig[0] = (dict(bars_in), dict(disc_in))

    def _apply(
        sh: list[str],
        w1: list[str],
        w2: list[str],
        bars: dict[str, tuple[str, ...]],
        disc: dict[str, Any],
        *,
        force_full: bool = False,
    ) -> tuple[sim.BuildState, sim.SimResult] | None:
        if len(sh) + max(len(w1), len(w2)) > eff_budget:
            return None
        topo_key = (frozenset(sh), frozenset(w1), frozenset(w2))
        cached_topo = tree_topo_memo.get(topo_key)
        if cached_topo is None:
            if not prog.verify_connected(set(sh), spec.tree_root, graph.adj):
                tree_topo_memo[topo_key] = (False, {})
                return None
            if not (
                _hyg_clean(set(sh) | set(w1), graph, spec.tree_root)
                and _hyg_clean(set(sh) | set(w2), graph, spec.tree_root)
            ):
                tree_topo_memo[topo_key] = (False, {})
                return None
            tmp_j = copy.copy(state)
            tmp_j.shared_nodes, tmp_j.ws1_nodes, tmp_j.ws2_nodes = tuple(sh), tuple(w1), tuple(w2)
            synced_j = _sync_socket_jewels(tmp_j)
            tree_topo_memo[topo_key] = (True, synced_j)
        else:
            ok_t, synced_j = cached_topo
            if not ok_t:
                return None
        c = copy.copy(state)
        c.shared_nodes, c.ws1_nodes, c.ws2_nodes = tuple(sh), tuple(w1), tuple(w2)
        c.jewels = dict(synced_j)
        if disc:
            cc_upd = {k: str(disc[k]) for k in _CAMPAIGN_CHOICE_KEYS if k in disc}
            if cc_upd:
                c.campaign_choices = replace(c.campaign_choices, **cc_upd)
            if disc.get("ws2_mastery"):
                c.asc_choices = {**c.asc_choices, "ws2_mastery": str(disc["ws2_mastery"])}
        c.skills = tuple(replace(eq, supports=bars.get(eq.name, eq.supports)) for eq in state.skills)
        if bars != bars_init:
            cand_lin_cnt: dict[str, int] = {}
            for _b_sups in bars.values():
                for _s_b in _b_sups:
                    if _is_lineage_support(sup_cat, _s_b):
                        cand_lin_cnt[_s_b] = cand_lin_cnt.get(_s_b, 0) + 1
            if any(cnt > init_lin_cnt.get(sn, 0) for sn, cnt in cand_lin_cnt.items()):
                c_ok, c_tot, _ = _whole_build_cost_within_budget(c, stage)
                if (init_bud_ok and not c_ok) or ((not init_bud_ok) and c_tot > init_bud_tot + 1e-6):
                    return None
        same_disc = all(disc.get(k, disc_ch.get(k)) == base_disc[0].get(k) for k in (set(disc_ch) | set(disc)))
        same_exact = (
            (frozenset(sh), frozenset(w1), frozenset(w2), bars) == base_tm_sig[0] and same_disc and bool(base_tm[0])
        )
        d_ctx = None if force_full else delta_ctx_box[0]
        ctx_bars, ctx_disc = delta_ctx_sig[0]
        same_disc_ctx = all(disc.get(k, disc_ch.get(k)) == ctx_disc.get(k) for k in (set(disc_ch) | set(disc)))
        can_delta_ctx = (
            d_ctx is not None
            and bars == ctx_bars
            and same_disc_ctx
            and frozenset(w1) == d_ctx.ws1_nodes
            and frozenset(w2) == d_ctx.ws2_nodes
            and c.jewels == d_ctx.base_state.jewels
        )
        if can_delta_ctx and d_ctx is not None:
            sh_fs = frozenset(sh)
            added_n = sh_fs - d_ctx.base_shared
            removed_n = d_ctx.base_shared - sh_fs
            touched_n = added_n | removed_n
            if not touched_n:
                c.travel_map = dict(d_ctx.travel_map)
                return c, d_ctx.base_result
            no_attr_touch = (
                d_ctx.base_result.legal
                and not (touched_n & d_ctx.sensitive_nodes)
                and not any(ta.is_attribute_node(n, graph.eff_nodes) for n in touched_n)
                and not any(k in _attr_stat_keys for n in touched_n for k in node_stats.get(n, ()))
            )
            if no_attr_touch:
                c.travel_map = dict(d_ctx.travel_map)
                if (
                    prev_result is not None
                    and stage.max_respec_from_prev is not None
                    and _total_stage_respec(prev_result.state, c) > int(stage.max_respec_from_prev)
                ):
                    return None
                return c, sim.evaluate_passive_swap_delta(d_ctx, added_n, removed_n)

        mf_c = _remaining_travel_flips(prev_result, c)
        c.travel_map = (
            dict(base_tm[0])
            if same_exact
            else _plan_travel_map_for_state(
                c,
                prev_travel_map=prev_tm,
                lock_prev_travel=lock_prev or (mf_c == 0),
                max_travel_flips=mf_c,
                attr_safety_margin=config.attr_safety_margin,
                use_progression_planner=(mf_c is None),
            )
        )
        if (
            prev_result is not None
            and stage.max_respec_from_prev is not None
            and not same_exact
            and _total_stage_respec(prev_result.state, c) > int(stage.max_respec_from_prev)
        ):
            return None
        if can_delta_ctx and d_ctx is not None and c.travel_map == d_ctx.travel_map:
            sh_fs = frozenset(sh)
            return c, sim.evaluate_passive_swap_delta(d_ctx, sh_fs - d_ctx.base_shared, d_ctx.base_shared - sh_fs)
        return c, sim.evaluate_build_state(c)

    def _eval_unconstrained(
        sh: list[str], w1: list[str], w2: list[str], bars: dict[str, tuple[str, ...]], disc: dict[str, Any]
    ) -> tuple[float, dict[str, Any]] | None:
        if (out := _apply(sh, w1, w2, bars, disc)) is None:
            return None
        c, r = out
        if bars != base_tm_sig[0][3] and not _whole_build_cost_within_budget(c, stage)[0]:
            return None
        illegal_pen = (100.0 if init_res.legal else 3.0) * (0 if r.legal else len(r.violations))
        return (r.objective - illegal_pen - _fun_gate_penalty(r, stage), {"state": c, "res": r})

    def _eval(
        sh: list[str], w1: list[str], w2: list[str], bars: dict[str, tuple[str, ...]], disc: dict[str, Any]
    ) -> tuple[float, dict[str, Any]] | None:
        ev = _eval_unconstrained(sh, w1, w2, bars, disc)
        if ev is None:
            return None
        if min_ehp_est_floor is not None and ev[1]["res"].pob_ehp_est < min_ehp_est_floor:
            return None
        return ev

    inc: list[Any] = [
        init_res.objective
        - (0.0 if init_res.legal else 3.0 * len(init_res.violations))
        - _fun_gate_penalty(init_res, stage),
        list(state.shared_nodes),
        list(state.ws1_nodes),
        list(state.ws2_nodes),
        dict(bars_init),
        state,
        init_res,
    ]
    p_calls = [0]

    def _eval_g(
        sh: list[str], w1: list[str], w2: list[str], bars: dict[str, tuple[str, ...]], disc: dict[str, Any]
    ) -> tuple[float, dict[str, Any]] | None:
        if p_calls[0] > 0 and deadline is not None and time.perf_counter() >= deadline:
            return None
        p_calls[0] += 1
        if (
            (ev := _eval(sh, w1, w2, bars, disc)) is not None
            and (not init_res.legal or ev[1]["res"].legal)
            and float(ev[0]) > float(inc[0]) + 1e-9
        ):
            inc[:] = [float(ev[0]), list(sh), list(w1), list(w2), dict(bars), ev[1]["state"], ev[1]["res"]]
        return ev

    eval_b = eval_b_audit = eval_b_g = None
    _pm_stack = contextlib.ExitStack()
    if config.max_workers > 1:
        pm_b = _pm_stack.enter_context(_ForkBatch(_eval, config.max_workers, min_batch=24))

        def _run_b(items: list[Any], score_only: bool = False) -> list[Any]:
            return pm_b.map(items, score_only=score_only, deadline=deadline)

        def _run_bg(items: list[Any]) -> list[Any]:
            if p_calls[0] > 0 and deadline is not None and time.perf_counter() >= deadline:
                return [None for _ in items]
            p_calls[0] += len(items)
            outs = _run_b(items)
            for (sh_i, w1_i, w2_i, b_i, _), ev in zip(items, outs, strict=True):
                if (
                    ev is not None
                    and (not init_res.legal or ev[1]["res"].legal)
                    and float(ev[0]) > float(inc[0]) + 1e-9
                ):
                    inc[:] = [
                        float(ev[0]),
                        list(sh_i),
                        list(w1_i),
                        list(w2_i),
                        dict(b_i),
                        ev[1]["state"],
                        ev[1]["res"],
                    ]
            return outs

        eval_b, eval_b_audit, eval_b_g = _run_b, (lambda xs: _run_b(xs, True)), _run_bg

    common_kw = {
        "required_nodes": req_nodes,
        "forbidden_nodes": forb,
        "max_sockets": max_s,
        "char_lv": stage.char_lv,
        "max_support_tier": stage.max_support_tier,
        "allow_lineage": stage.allow_lineage,
        "candidate_pools_by_skill": pools_by,
        "forbidden_supports_by_skill": forb_sups_by_skill,
        "max_links_by_skill": max_links,
    }
    try:
        p_dl = (
            (time.perf_counter() + max(1.0, (deadline - time.perf_counter()) * 0.55))
            if (deadline and time.perf_counter() < deadline)
            else deadline
        )
        exh, sres_evals = (config.mode == "full") or (len(state.shared_nodes) <= 25), 0
        if config.mode == "full":
            if deadline is None or time.perf_counter() < deadline:
                try:
                    p_kw = {
                        **common_kw,
                        "candidate_pools_by_skill": pools_by_ranked,
                        "initial_ws1": list(state.ws1_nodes),
                        "initial_ws2": list(state.ws2_nodes),
                        "eval_batch_fn": eval_b_g,
                        "min_links_by_skill": min_links,
                        "enable_2swap_supports": config.enable_2swap_supports,
                        "enable_ws_split": False,
                        "max_cycles": config.polish_max_cycles,
                        "deadline": p_dl,
                        "eval_cache": eval_cache,
                        **_supported_kwargs(ep.polish_stage_to_fixed_point, {"tier": stage.tier}),
                    }
                    pr = ep.polish_stage_to_fixed_point(
                        list(state.shared_nodes), bars_init, graph, spec.tree_root, _eval_g, **p_kw
                    )
                    cur_sh, cur_w1, cur_w2, cur_bars, cur_st, cur_res = (
                        list(pr.nodes),
                        list(pr.ws1_nodes),
                        list(pr.ws2_nodes),
                        dict(pr.skill_bars),
                        pr.meta["state"],
                        pr.meta["res"],
                    )
                    if init_res.legal and not cur_res.legal:
                        _, cur_sh, cur_w1, cur_w2, cur_bars, cur_st, cur_res = inc
                except _DeadlineReached:
                    _, cur_sh, cur_w1, cur_w2, cur_bars, cur_st, cur_res = inc
            else:
                _, cur_sh, cur_w1, cur_w2, cur_bars, cur_st, cur_res = inc
        else:
            cur_sh, cur_w1, cur_w2 = list(state.shared_nodes), list(state.ws1_nodes), list(state.ws2_nodes)
            s_kw = {
                "char_lv": stage.char_lv,
                "max_support_tier": stage.max_support_tier,
                "allow_lineage": stage.allow_lineage,
                "max_links_by_skill": max_links,
                "min_links_by_skill": min_links,
                "candidate_pools_by_skill": pools_by,
                "forbidden_by_skill": forb_sups_by_skill,
                **_supported_kwargs(sks.optimize_all_skill_supports_fixed_point, {"tier": stage.tier}),
            }
            sr = sks.optimize_all_skill_supports_fixed_point(
                bars_init,
                lambda b: _eval(cur_sh, cur_w1, cur_w2, b, {}),
                enable_2swap=config.enable_2swap_supports,
                max_outer_rounds=1,
                max_inner_rounds=max(2, max_sups + 2),
                **s_kw,
            )
            sres_evals, cur_bars, cur_st, cur_res = (
                int(sr.total_evals),
                dict(sr.skill_bars),
                sr.meta["state"],
                sr.meta["res"],
            )
            if not cur_w1 and not cur_w2 and exh:
                _refresh_delta_ctx(cur_st, cur_bars, disc_ch)
                pn, _, pm, _ = ets.exhaustive_local_polish(
                    cur_sh,
                    graph,
                    spec.tree_root,
                    lambda nl: _eval(nl, cur_w1, cur_w2, cur_bars, {}),
                    required_nodes=req_nodes,
                    forbidden_nodes=forb,
                    max_sockets=max_s,
                    max_rounds=3,
                    max_1for1_evals_per_round=100,
                    enable_branch_swaps=False,
                    exhaustive_uncapped=True,
                )
                if pm and "state" in pm:
                    cur_sh, cur_st, cur_res = list(pn), pm["state"], pm["res"]

        mf_fin = _remaining_travel_flips(prev_result, cur_st)
        ct = copy.copy(cur_st)
        ct.travel_map = _plan_travel_map_for_state(
            ct,
            prev_travel_map=prev_tm,
            lock_prev_travel=lock_prev or (mf_fin == 0),
            max_travel_flips=mf_fin,
            attr_safety_margin=config.attr_safety_margin,
            use_progression_planner=(mf_fin is None),
        )
        cr = sim.evaluate_build_state(ct)
        if not (cur_res.legal and not cr.legal) and (
            (not cur_res.legal and (cr.legal or len(cr.violations) < len(cur_res.violations)))
            or (
                cr.legal
                and (
                    cr.objective > cur_res.objective + 1e-9
                    or (_has_zero_attr_margin(cur_st, cur_res) and not _has_zero_attr_margin(ct, cr))
                    or (
                        prev_result is not None
                        and stage.max_respec_from_prev is not None
                        and _total_stage_respec(prev_result.state, cur_st) > int(stage.max_respec_from_prev)
                    )
                )
            )
        ):
            if ct.travel_map != cur_st.travel_map:
                base_tm[0] = dict(ct.travel_map)
                base_tm_sig[0] = (frozenset(cur_sh), frozenset(cur_w1), frozenset(cur_w2), dict(cur_bars))
                base_disc[0] = dict(disc_ch)
                _refresh_delta_ctx(ct, cur_bars, disc_ch)
                eval_cache.clear()
            cur_st, cur_res = ct, cr
        else:
            # Exact full re-verification of polished baseline before certification.
            cur_res = sim.evaluate_build_state(cur_st)
            _refresh_delta_ctx(cur_st, cur_bars, disc_ch)
        if any(len(cur_bars.get(k, ())) < max_links.get(k, max_sups) for k in cur_bars):
            sp_p = sks.optimize_all_skill_supports_fixed_point(
                cur_bars,
                lambda b: _eval(cur_sh, cur_w1, cur_w2, b, {}),
                char_lv=stage.char_lv,
                max_support_tier=stage.max_support_tier,
                allow_lineage=stage.allow_lineage,
                max_links_by_skill=max_links,
                min_links_by_skill=min_links,
                candidate_pools_by_skill=pools_by,
                forbidden_by_skill=forb_sups_by_skill,
                enable_2swap=False,
                max_outer_rounds=1,
                max_inner_rounds=max(2, max_sups + 1),
                **_supported_kwargs(sks.optimize_all_skill_supports_fixed_point, {"tier": stage.tier}),
            )
            if (
                sp_p.meta
                and "res" in sp_p.meta
                and _is_strictly_better(sp_p.meta["res"], cur_res, tol=1e-7, min_fun=min_fun)
            ):
                cur_bars, cur_st, cur_res, sres_evals = (
                    dict(sp_p.skill_bars),
                    sp_p.meta["state"],
                    sp_p.meta["res"],
                    sres_evals + int(sp_p.total_evals),
                )

        if init_res.legal and not cur_res.legal:
            return state, init_res, None
        if not config.run_optimality_audit:
            return cur_st, cur_res, None
        locked_cnt = len(req_nodes & (set(cur_sh) | set(cur_w1) | set(cur_w2)))
        if not exh:
            return (
                cur_st,
                cur_res,
                ep.StageOptimalityAudit(
                    stage.name,
                    float(cur_res.objective),
                    0,
                    sres_evals,
                    0,
                    0,
                    passive_audit_complete=False,
                    support_audit_complete=True,
                    locked_node_count=locked_cnt,
                ),
            )
        strict_dl = deadline is not None and (
            config.mode != "full" or (config.stage_time_budget_s is not None and config.stage_time_budget_s < 60.0)
        )
        if strict_dl and deadline is not None and time.perf_counter() >= deadline:
            return (
                cur_st,
                cur_res,
                ep.StageOptimalityAudit(
                    stage.name,
                    float(cur_res.objective),
                    0,
                    0,
                    0,
                    0,
                    passive_audit_complete=False,
                    support_audit_complete=False,
                    locked_node_count=locked_cnt,
                ),
            )

        cur_d = dict(disc_ch)

        def _sync_base_tm() -> None:
            base_tm[0] = dict(cur_st.travel_map)
            base_tm_sig[0] = (frozenset(cur_sh), frozenset(cur_w1), frozenset(cur_w2), dict(cur_bars))
            base_disc[0] = dict(cur_d)
            _refresh_delta_ctx(cur_st, cur_bars, cur_d)

        _sync_base_tm()

        def _audit(
            use_2: bool,
            cd: dict[str, Any] | None = None,
            *,
            no_deadline: bool = False,
            audit_discrete: bool = True,
        ) -> ep.StageOptimalityAudit:
            a_kw = {
                **common_kw,
                "ws1_nodes": cur_w1,
                "ws2_nodes": cur_w2,
                "discrete_choices": cd if (cd is not None and disc_dom) else None,
                "discrete_domains": disc_dom if (cd is not None and disc_dom and audit_discrete) else None,
                "eval_batch_fn": eval_b_audit or eval_b,
                "audit_passives": exh,
                "audit_2swap_supports": use_2,
                "top_m_2swap": config.audit_top_m_2swap if use_2 else None,
                "tol": 1e-6,
                "deadline": None if no_deadline else deadline,
                "eval_cache": eval_cache,
                **_supported_kwargs(
                    ep.audit_stage_optimality,
                    {"tier": stage.tier, "ws3_nodes": cur_st.ws3_nodes or None},
                ),
            }
            res_a = ep.audit_stage_optimality(stage.name, cur_sh, cur_bars, graph, spec.tree_root, _eval, **a_kw)
            if res_a.improving_support_swaps:
                kept_sw: list[tuple[str, tuple[str, ...], float]] = []
                for skn, ns_t, dv in res_a.improving_support_swaps:
                    nb = {**cur_bars, skn: tuple(ns_t)}
                    co = _apply(cur_sh, cur_w1, cur_w2, nb, cur_d if cd is None else cd)
                    if co is not None and _whole_build_cost_within_budget(co[0], stage)[0]:
                        kept_sw.append((skn, ns_t, dv))
                if len(kept_sw) != len(res_a.improving_support_swaps):
                    res_a = replace(res_a, improving_support_swaps=kept_sw)
            return res_a

        def _conv_fast() -> None:
            nonlocal cur_sh, cur_w1, cur_w2, cur_bars, cur_st, cur_res
            for _ in range(4 if config.mode == "full" else 0):
                if deadline is not None and time.perf_counter() >= deadline:
                    break
                _sync_base_tm()
                fa = _audit(False, cur_d, audit_discrete=False)
                if not fa.improving_passive_swaps and not fa.improving_support_swaps:
                    break
                applied, tn, ts = False, set(), set()
                for u, v, _ in fa.improving_passive_swaps:
                    ur, vr = u.split(":")[-1], v.split(":")[-1]
                    if ur not in tn and vr not in tn:
                        nsh, nw1, nw2 = _apply_passive_swap_lbl(cur_sh, cur_w1, cur_w2, u, v)
                        if (co := _apply(nsh, nw1, nw2, cur_bars, cur_d, force_full=True)) and _is_strictly_better(
                            co[1], cur_res, tol=1e-7, min_fun=min_fun
                        ):
                            cur_sh, cur_w1, cur_w2, cur_st, cur_res, applied = nsh, nw1, nw2, co[0], co[1], True
                            tn.update((ur, vr))
                for skn, ns_t, _ in fa.improving_support_swaps:
                    if (
                        skn not in ts
                        and (
                            co := _apply(
                                cur_sh, cur_w1, cur_w2, nb := {**cur_bars, skn: tuple(ns_t)}, cur_d, force_full=True
                            )
                        )
                        and _is_strictly_better(co[1], cur_res, tol=1e-7, min_fun=min_fun)
                    ):
                        cur_bars, cur_st, cur_res, applied = nb, co[0], co[1], True
                        ts.add(skn)
                if not applied:
                    break
                _sync_base_tm()

        _conv_fast()
        audit = None
        if strict_dl:
            for _ in range(4):
                if deadline is not None and audit is not None and time.perf_counter() >= deadline:
                    break
                _sync_base_tm()
                if (audit := _audit(config.enable_2swap_supports, cur_d)).is_provably_local_optimum:
                    break
                if audit.improving_passive_swaps:
                    nsh, nw1, nw2 = _apply_passive_swap_lbl(
                        cur_sh, cur_w1, cur_w2, *audit.improving_passive_swaps[0][:2]
                    )
                    co = _apply(nsh, nw1, nw2, cur_bars, cur_d, force_full=True)
                    if (
                        co is None
                        or not co[1].legal
                        or not _is_strictly_better(co[1], cur_res, tol=1e-7, min_fun=min_fun)
                    ):
                        break
                    cur_sh, cur_w1, cur_w2, cur_st, cur_res = nsh, nw1, nw2, co[0], co[1]
                elif audit.improving_support_swaps:
                    skn, ns_t, _ = audit.improving_support_swaps[0]
                    nb = {**cur_bars, skn: tuple(ns_t)}
                    co = _apply(cur_sh, cur_w1, cur_w2, nb, cur_d, force_full=True)
                    if (
                        co is None
                        or not co[1].legal
                        or not _is_strictly_better(co[1], cur_res, tol=1e-7, min_fun=min_fun)
                    ):
                        break
                    cur_bars, cur_st, cur_res = nb, co[0], co[1]
                elif audit.improving_discrete_swaps:
                    dk, dv, _ = audit.improving_discrete_swaps[0]
                    nd = {**cur_d, dk: dv}
                    co = _apply(cur_sh, cur_w1, cur_w2, cur_bars, nd, force_full=True)
                    if (
                        co is None
                        or not co[1].legal
                        or not _is_strictly_better(co[1], cur_res, tol=1e-7, min_fun=min_fun)
                    ):
                        break
                    cur_d, cur_st, cur_res = nd, co[0], co[1]
                else:
                    break
                _sync_base_tm()
                audit = None
                _conv_fast()
            if audit is None:
                audit = ep.StageOptimalityAudit(
                    stage.name,
                    float(cur_res.objective),
                    0,
                    0,
                    0,
                    0,
                    passive_audit_complete=False,
                    support_audit_complete=False,
                    locked_node_count=locked_cnt,
                )
        else:
            # Non-strict certification (full mode >= 60s or deadline=None): certify directly without
            # wasting a deadline-clipped pass that discards partial batches only to repeat uncapped.
            for _ in range(4):
                _sync_base_tm()
                audit = _audit(config.enable_2swap_supports, cur_d, no_deadline=True)
                if audit.is_provably_local_optimum:
                    break
                applied, used_nodes, used_skills = False, set(), set()
                for u, v, _ in audit.improving_passive_swaps:
                    ur, vr = u.split(":")[-1], v.split(":")[-1]
                    if ur not in used_nodes and vr not in used_nodes:
                        nsh, nw1, nw2 = _apply_passive_swap_lbl(cur_sh, cur_w1, cur_w2, u, v)
                        co = _apply(nsh, nw1, nw2, cur_bars, cur_d, force_full=True)
                        if (
                            co is not None
                            and co[1].legal
                            and _is_strictly_better(co[1], cur_res, tol=1e-7, min_fun=min_fun)
                        ):
                            cur_sh, cur_w1, cur_w2, cur_st, cur_res, applied = nsh, nw1, nw2, co[0], co[1], True
                            used_nodes.update((ur, vr))
                for skn, ns_t, _ in audit.improving_support_swaps:
                    if skn not in used_skills:
                        nb = {**cur_bars, skn: tuple(ns_t)}
                        co = _apply(cur_sh, cur_w1, cur_w2, nb, cur_d, force_full=True)
                        if (
                            co is not None
                            and co[1].legal
                            and _is_strictly_better(co[1], cur_res, tol=1e-7, min_fun=min_fun)
                        ):
                            cur_bars, cur_st, cur_res, applied = nb, co[0], co[1], True
                            used_skills.add(skn)
                if not applied and audit.improving_discrete_swaps:
                    for dk, dv, _ in audit.improving_discrete_swaps:
                        nd = {**cur_d, dk: dv}
                        co = _apply(cur_sh, cur_w1, cur_w2, cur_bars, nd, force_full=True)
                        if (
                            co is not None
                            and co[1].legal
                            and _is_strictly_better(co[1], cur_res, tol=1e-7, min_fun=min_fun)
                        ):
                            cur_d, cur_st, cur_res, applied = nd, co[0], co[1], True
                            break
                if not applied:
                    break
                _sync_base_tm()
                audit = None
            if audit is None:
                _sync_base_tm()
                audit = _audit(config.enable_2swap_supports, cur_d, no_deadline=True)
        if min_ehp_est_floor is not None and audit is not None:
            # Always issue the final StageOptimalityAudit under the true unconstrained stage so
            # floor-excluded improvements are never hidden behind a constrained local-optimum flag.
            _sync_base_tm()
            unc_cache: dict[Any, Any] = {}
            unc_kw = {
                **common_kw,
                "ws1_nodes": cur_w1,
                "ws2_nodes": cur_w2,
                "discrete_choices": cur_d if disc_dom else None,
                "discrete_domains": disc_dom if disc_dom else None,
                "audit_passives": exh,
                "audit_2swap_supports": config.enable_2swap_supports,
                "top_m_2swap": config.audit_top_m_2swap if config.enable_2swap_supports else None,
                "tol": 1e-6,
                "deadline": None if not strict_dl else deadline,
                "eval_cache": unc_cache,
                **_supported_kwargs(
                    ep.audit_stage_optimality,
                    {"tier": stage.tier, "ws3_nodes": cur_st.ws3_nodes or None},
                ),
            }
            if config.max_workers > 1:
                _pm_stack.close()
                with _ForkBatch(_eval_unconstrained, config.max_workers, min_batch=24) as pm_unc:
                    audit = ep.audit_stage_optimality(
                        stage.name,
                        cur_sh,
                        cur_bars,
                        graph,
                        spec.tree_root,
                        _eval_unconstrained,
                        eval_batch_fn=lambda xs: pm_unc.map(
                            xs, score_only=True, deadline=(None if not strict_dl else deadline)
                        ),
                        **unc_kw,
                    )
            else:
                audit = ep.audit_stage_optimality(
                    stage.name,
                    cur_sh,
                    cur_bars,
                    graph,
                    spec.tree_root,
                    _eval_unconstrained,
                    eval_batch_fn=None,
                    **unc_kw,
                )
            if audit.improving_support_swaps:
                kept_unc: list[tuple[str, tuple[str, ...], float]] = []
                for skn, ns_t, dv in audit.improving_support_swaps:
                    nb = {**cur_bars, skn: tuple(ns_t)}
                    co = _apply(cur_sh, cur_w1, cur_w2, nb, cur_d)
                    if co is not None and _whole_build_cost_within_budget(co[0], stage)[0]:
                        kept_unc.append((skn, ns_t, dv))
                if len(kept_unc) != len(audit.improving_support_swaps):
                    audit = replace(audit, improving_support_swaps=kept_unc)
        # Always re-verify the final certified baseline through full evaluate_build_state.
        cur_res = sim.evaluate_build_state(cur_st)
        if init_res.legal and not cur_res.legal:
            return state, init_res, None
        return cur_st, cur_res, audit
    finally:
        _pm_stack.close()


# ===========================================================================
# 7. Shared Attribute Repair, Generic Live PoB2 EHP Feedback & Public API
# ===========================================================================


def _has_zero_attr_margin(st: sim.BuildState, res: sim.SimResult) -> bool:
    rs, rd, ri = _calc_required_attrs(st)
    return any(
        (rs > 0 and w.strength == rs) or (rd > 0 and w.dexterity == rd) or (ri > 0 and w.intelligence == ri)
        for w in (res.ws1_stats, res.ws2_stats)
    )


def _attr_margin_buffer(stage: StageSpec) -> int:
    return 5 if stage.is_campaign else 10


def _hard_attr_deficit(st: sim.BuildState, res: sim.SimResult) -> int:
    """Total hard shortfall below required attributes (ignoring soft safety margin) across both weapon sets."""
    rs, rd, ri = _calc_required_attrs(st)
    tot = 0
    for w in (res.ws1_stats, res.ws2_stats):
        if rs > 0:
            tot += max(0, rs - w.strength)
        if rd > 0:
            tot += max(0, rd - w.dexterity)
        if ri > 0:
            tot += max(0, ri - w.intelligence)
    return tot


def _attr_margin_deficit(st: sim.BuildState, res: sim.SimResult, stage: StageSpec | None = None) -> int:
    """Total deficit below required attributes + safety buffer across both weapon sets."""
    stg = stage or st.stage
    buf = _attr_margin_buffer(stg)
    rs, rd, ri = _calc_required_attrs(st)
    tot = 0
    for w in (res.ws1_stats, res.ws2_stats):
        if rs > 0:
            tot += max(0, rs + buf - w.strength)
        if rd > 0:
            tot += max(0, rd + buf - w.dexterity)
        if ri > 0:
            tot += max(0, ri + buf - w.intelligence)
    return tot


def _attr_margin_ok(st: sim.BuildState, res: sim.SimResult, stage: StageSpec | None = None) -> bool:
    return _attr_margin_deficit(st, res, stage) == 0 and not any("attributes (" in v for v in res.violations)


def _repair_stage_attributes(
    state: sim.BuildState, chosen_arch: str, cfg: OptimizerConfig, prev_result: UnifiedStageResult | None
) -> tuple[sim.BuildState, sim.SimResult]:
    """Repair attribute deficits and guarantee legality plus campaign +5 / endgame +10 safety margins on all stages."""
    stage = state.stage
    min_fun = int(getattr(stage, "min_fun_criteria", 0) or 0)
    buf = _attr_margin_buffer(stage)
    res = sim.evaluate_build_state(state)
    needs = lambda s, r: any("attributes (" in v for v in r.violations) or not _attr_margin_ok(s, r, stage)
    hard_needs = lambda s, r: (
        any("attributes (" in v for v in r.violations) or not r.legal or _has_zero_attr_margin(s, r)
    )
    if not needs(state, res):
        return state, res

    lk = bool(prev_result and stage.max_respec_from_prev == 0)
    ptm, mf = (prev_result.state.travel_map if prev_result else None), _remaining_travel_flips(prev_result, state)
    state = copy.copy(state)
    state.travel_map = _plan_travel_map_for_state(
        state,
        prev_travel_map=ptm,
        lock_prev_travel=lk or (mf == 0),
        max_travel_flips=mf,
        attr_safety_margin=max(buf, int(cfg.attr_safety_margin)),
    )
    res = sim.evaluate_build_state(state)

    if not hard_needs(state, res):
        # Thin safety margins alone never justify sacrificing objective or gem links: only try free travel replanning.
        return _fill_primary_supports(state, res, stage, cfg)

    if needs(state, res) and stage.act_num == 4:
        rs, rd, ri = _calc_required_attrs(state)
        cs, cd, ci = _min_ws_attrs(res)
        c0 = state.campaign_choices
        state = copy.copy(state)
        state.campaign_choices = replace(
            c0,
            tattoo_ngamahu="str" if (rs > 0 and cs < rs + buf) else c0.tattoo_ngamahu,
            tattoo_tasalio="int" if (ri > 0 and ci < ri + buf) else c0.tattoo_tasalio,
            tattoo_tawhoa="dex" if (rd > 0 and cd < rd + buf) else c0.tattoo_tawhoa,
        )
        res = sim.evaluate_build_state(state)

    def _better(sx: sim.BuildState, rx: sim.SimResult, bx: sim.BuildState, brx: sim.SimResult) -> bool:
        if rx.legal and not brx.legal:
            return True
        if not rx.legal and brx.legal:
            return False
        if rx.legal and brx.legal:
            fd, bd = _attr_margin_deficit(sx, rx, stage), _attr_margin_deficit(bx, brx, stage)
            if fd != bd:
                return fd < bd
            if min_fun > 0 and _fun_criteria_met(rx) != _fun_criteria_met(brx):
                return _fun_criteria_met(rx) > _fun_criteria_met(brx)
            return _is_strictly_better(rx, brx, tol=0.0, min_fun=min_fun)
        if len(rx.violations) != len(brx.violations):
            return len(rx.violations) < len(brx.violations)
        hd_x, hd_b = _hard_attr_deficit(sx, rx), _hard_attr_deficit(bx, brx)
        if hd_x != hd_b:
            return hd_x < hd_b
        return _attr_margin_deficit(sx, rx, stage) < _attr_margin_deficit(bx, brx, stage)

    # 1) Prefer high-attribute implicit bases on Amulet when attributes are short.
    if hard_needs(state, res) and "Amulet1" in state.items and state.items["Amulet1"].rarity == "Rare":
        am0 = state.items["Amulet1"]
        mlv = min(stage.ilvl_cap, stage.char_lv)
        am_cands = sorted(
            _legal_jewellery_bases("Amulets", mlv),
            key=lambda bn: sum(
                cat.get_base_def(bn).implicit_effects.get(k, 0.0) for k in ("str", "dex", "int", "all_attr")
            ),
            reverse=True,
        )
        for bn in am_cands[: (6 if cfg.mode == "full" else 3)]:
            if bn == am0.base_name:
                continue
            s_tags = () if stage.tier in rp.GENERIC_ONLY_RARE_TIERS else ("all_attr", "all_ele_res", "mana_regen")
            tr = copy.copy(state)
            tr.items = {
                **state.items,
                "Amulet1": _build_stage_rare_item(
                    "Amulet1",
                    bn,
                    stage,
                    chosen_arch,
                    suffix_tags=s_tags,
                    anoint_node=am0.anoint_node,
                    anoint_name=am0.anoint_name,
                ),
            }
            tr = _repair_late_resistances(tr, chosen_arch) if stage.require_ele_res_cap else tr
            ra = sim.evaluate_build_state(tr)
            if _better(tr, ra, state, res):
                state, res = tr, ra
            if not hard_needs(state, res):
                break

    # 2) Re-roll rare suffixes on jewellery/armour slots to add the deficient attributes.
    if hard_needs(state, res) and stage.tier not in rp.GENERIC_ONLY_RARE_TIERS:
        rs, rd, ri = _calc_required_attrs(state)
        cs, cd, ci = _min_ws_attrs(res)
        nt = [
            k
            for k, g in sorted(
                (
                    ("str", rs + buf - cs if rs else -999),
                    ("dex", rd + buf - cd if rd else -999),
                    ("int", ri + buf - ci if ri else -999),
                ),
                key=lambda x: -x[1],
            )
            if g > 0
        ]
        slots_try = [
            sl for sl in ("Ring2", "Ring1", "Gloves1", "Amulet1", "Boots1", "Belt1", "Helm1") if sl in state.items
        ]
        for sl in slots_try:
            if not nt or not hard_needs(state, res):
                break
            it = state.items.get(sl)
            if it is None or it.rarity != "Rare":
                continue
            w1 = state.items.get("Weapon1")
            wstyle = (
                "tri_ele_crit"
                if (
                    w1 is not None
                    and float(w1.computed_local.get("edps", 0.0) or 0.0)
                    > float(w1.computed_local.get("pdps", 0.0) or 0.0)
                )
                else "phys_crit"
            )
            tag_opts: list[tuple[str, ...]] = [(*nt[:2], "all_ele_res"), (*nt[:2], "all_attr")]
            if len(nt) >= 1:
                tag_opts.append((nt[0], "all_attr", "all_ele_res"))
            tag_opts = list(dict.fromkeys(tag_opts))

            def _reroll(
                sl_: str = sl,
                it_: im.LiteralItem = it,
                wstyle_: str = wstyle,
                tags_c: tuple[str, ...] = (),
                _st: sim.BuildState = state,
            ) -> sim.BuildState:
                tr = copy.copy(_st)
                tr.items = {
                    **_st.items,
                    sl_: _build_stage_rare_item(
                        sl_,
                        it_.base_name,
                        stage,
                        chosen_arch,
                        augments=it_.augments,
                        suffix_tags=tags_c,
                        anoint_node=it_.anoint_node if sl_ == "Amulet1" else None,
                        anoint_name=it_.anoint_name if sl_ == "Amulet1" else None,
                        weapon_style=wstyle_,
                        ci_es_mode=(sim.KS_CHAOS_INOCULATION in set(_st.shared_nodes)),
                    ),
                }
                return _repair_late_resistances(tr, chosen_arch) if stage.require_ele_res_cap else tr

            best_rr: tuple[sim.BuildState, sim.SimResult] | None = None
            for tags_c in tag_opts[: (4 if cfg.mode == "full" else 2)]:
                tr = _reroll(tags_c=tags_c)
                rt = sim.evaluate_build_state(tr)
                if _better(tr, rt, best_rr[0], best_rr[1]) if best_rr is not None else _better(tr, rt, state, res):
                    best_rr = (tr, rt)
            if best_rr is not None and _better(best_rr[0], best_rr[1], state, res):
                state, res = best_rr
    elif hard_needs(state, res) and (rp.stage_generic_rare_attr_budget(stage.stage_num, stage.tier) or 0) > 0:
        rs, rd, ri = _calc_required_attrs(state)
        cs, cd, ci = _min_ws_attrs(res)
        for tgt in ((rs + buf, rd + buf, ri + buf), (rs + 1, rd + 1, ri + 1)):
            tr = _allocate_generic_rare_attr_suffixes(
                state,
                chosen_arch=chosen_arch,
                target_attrs=tgt,
                cur_attrs=(cs, cd, ci),
            )
            if tr is None:
                continue
            rt_dir = sim.evaluate_build_state(tr)
            if _better(tr, rt_dir, state, res):
                state, res = tr, rt_dir
            tr_tm = copy.copy(tr)
            tr_tm.travel_map = _plan_travel_map_for_state(
                tr_tm,
                prev_travel_map=ptm,
                lock_prev_travel=lk or (mf == 0),
                max_travel_flips=mf,
                attr_safety_margin=max(buf, int(cfg.attr_safety_margin)),
            )
            rt_tm = sim.evaluate_build_state(tr_tm)
            if _better(tr_tm, rt_tm, state, res):
                state, res = tr_tm, rt_tm
            if not hard_needs(state, res):
                break

    # 3) Swap all out-of-reach rare bases together to legal lower-requirement bases (never one slot at a time).
    if hard_needs(state, res) and (
        any("attributes (" in v for v in res.violations) or _has_zero_attr_margin(state, res)
    ):
        cs, cd, ci, mlv = *_min_ws_attrs(res), min(stage.ilvl_cap, stage.char_lv)
        stags = ("fire_res", "cold_res", "chaos_res") if stage.tier not in rp.GENERIC_ONLY_RARE_TIERS else ()
        w1_s3 = state.items.get("Weapon1")
        wstyle_s3 = (
            "tri_ele_crit"
            if (
                w1_s3 is not None
                and float(w1_s3.computed_local.get("edps", 0.0) or 0.0)
                > float(w1_s3.computed_local.get("pdps", 0.0) or 0.0)
            )
            else "phys_crit"
        )
        ci_s3 = sim.KS_CHAOS_INOCULATION in set(state.shared_nodes)

        def _base_alts(sl: str, it: im.LiteralItem, lim_s: int, lim_d: int, lim_i: int) -> list[im.BaseItemDef]:
            ic = cat.get_base_def(it.base_name).item_class
            pool = (
                cat.legal_weapon_bases([ic], mlv, stage=stage)
                if ic in im.WEAPON_CLASSES
                else (
                    cat.legal_armour_bases(sl, chosen_arch, mlv)
                    + [b for a in ALL_ARMOUR_ARCHETYPES for b in cat.legal_armour_bases(sl, a, mlv)]
                )
            )
            seen_bn: set[str] = set()
            out_alts: list[im.BaseItemDef] = []
            for b in pool:
                if (
                    b.base_name not in seen_bn
                    and b.req_lv <= mlv
                    and b.base_name != it.base_name
                    and (b.req_str <= lim_s or b.req_str == 0)
                    and (b.req_dex <= lim_d or b.req_dex == 0)
                    and (b.req_int <= lim_i or b.req_int == 0)
                ):
                    seen_bn.add(b.base_name)
                    out_alts.append(b)
            return out_alts

        cuts = (buf, 1, 0) if any("attributes (" in v for v in res.violations) else (buf, 1)
        for margin_cut in cuts:
            if not hard_needs(state, res) or not (
                any("attributes (" in v for v in res.violations) or _has_zero_attr_margin(state, res)
            ):
                break
            new_it = dict(state.items)
            fixed = False
            for sl, it in list(new_it.items()):
                if it.rarity != "Rare":
                    continue
                if not (it.req_str > cs or it.req_dex > cd or it.req_int > ci) and margin_cut == 0:
                    continue
                if margin_cut > 0 and not (
                    (it.req_str > 0 and it.req_str > max(0, cs - margin_cut))
                    or (it.req_dex > 0 and it.req_dex > max(0, cd - margin_cut))
                    or (it.req_int > 0 and it.req_int > max(0, ci - margin_cut))
                ):
                    continue
                alts = _base_alts(
                    sl,
                    it,
                    max(0, cs - margin_cut),
                    max(0, cd - margin_cut),
                    max(0, ci - margin_cut),
                )
                if not alts and margin_cut > 0:
                    continue
                if not alts:
                    alts = _base_alts(sl, it, cs, cd, ci)
                if alts:
                    best_alt_it: im.LiteralItem | None = None
                    best_alt_key: tuple[int, int, float] | None = None
                    for alt_b in alts[: (8 if cfg.mode == "full" else 4)]:
                        cand_it = _build_stage_rare_item(
                            sl,
                            alt_b.base_name,
                            stage,
                            chosen_arch,
                            augments=it.augments,
                            suffix_tags=stags,
                            anoint_node=it.anoint_node if sl == "Amulet1" else None,
                            anoint_name=it.anoint_name if sl == "Amulet1" else None,
                            weapon_style=wstyle_s3,
                            ci_es_mode=ci_s3,
                        )
                        if len(alts) == 1:
                            best_alt_it = cand_it
                            break
                        tr_a = copy.copy(state)
                        tr_a.items = {**new_it, sl: cand_it}
                        rt_a = sim.evaluate_build_state(tr_a, relax_attrs=True)
                        a_key = (int(rt_a.legal), -len(rt_a.violations), float(rt_a.objective))
                        if best_alt_key is None or a_key > best_alt_key:
                            best_alt_key = a_key
                            best_alt_it = cand_it
                    if best_alt_it is not None:
                        new_it[sl] = best_alt_it
                        fixed = True
            if fixed:
                tr = copy.copy(state)
                _apply_stage_runes(
                    new_it,
                    stage,
                    state.spec,
                    archetype=chosen_arch,
                    rune_profile="balanced",
                    weapon_style=wstyle_s3,
                    ci_es_mode=ci_s3,
                )
                tr.items = new_it
                tr = _repair_late_resistances(tr, chosen_arch) if stage.require_ele_res_cap else tr
                rt = sim.evaluate_build_state(tr)
                if _better(tr, rt, state, res):
                    state, res = tr, rt

    # 4) Iteratively lower gem levels / strip offending supports / drop non-primary utility skills until attributes fit.
    for _ in range(24):
        if not hard_needs(state, res):
            break
        cs, cd, ci = _min_ws_attrs(res)
        fitted = _fit_gem_levels_to_attrs(state, cur_s=cs, cur_d=cd, cur_i=ci, margin=1)
        if fitted is not state:
            rf = sim.evaluate_build_state(fitted)
            if _better(fitted, rf, state, res):
                state, res = fitted, rf
                continue
        if not res.legal and any("attributes (" in v for v in res.violations):
            ents = _bar_entries(state.skills)
            g1, g2 = gm.calc_global_support_reqs(ents, weapon_set=1), gm.calc_global_support_reqs(ents, weapon_set=2)
            p1 = gm.calc_per_skill_support_reqs(ents, stage.char_lv, weapon_set=1)
            p2 = gm.calc_per_skill_support_reqs(ents, stage.char_lv, weapon_set=2)
            rsg, rdg, rig = (
                max(g1[0], g2[0], p1[0], p2[0]),
                max(g1[1], g2[1], p1[1], p2[1]),
                max(g1[2], g2[2], p1[2], p2[2]),
            )
            if (rsg > 0 and rsg > cs) or (rdg > 0 and rdg > cd) or (rig > 0 and rig > ci):
                af = (
                    "support_req_dex"
                    if (rdg > 0 and rdg > cd)
                    else ("support_req_int" if (rig > 0 and rig > ci) else "support_req_str")
                )
                rem_jobs: list[tuple[int, int]] = []
                for i, eq in enumerate(state.skills):
                    if not eq.enabled or not eq.supports:
                        continue
                    for j, sn in enumerate(eq.supports):
                        if getattr(gm.get_gem_meta(sn), af, 0) > 0:
                            rem_jobs.append((i, j))

                def _rm(i: int, j: int, _st: sim.BuildState = state) -> sim.BuildState:
                    eq = _st.skills[i]
                    tr = copy.copy(_st)
                    tr.skills = (
                        *_st.skills[:i],
                        replace(eq, supports=tuple(x for k, x in enumerate(eq.supports) if k != j)),
                        *_st.skills[i + 1 :],
                    )
                    return tr

                best_rem: tuple[sim.BuildState, sim.SimResult] | None = None
                for i, j in rem_jobs[:36]:
                    tr = _rm(i, j)
                    rr = sim.evaluate_build_state(tr)
                    if (
                        _better(tr, rr, best_rem[0], best_rem[1])
                        if best_rem is not None
                        else _better(tr, rr, state, res)
                    ):
                        best_rem = (tr, rr)
                if best_rem is not None and _better(best_rem[0], best_rem[1], state, res):
                    state, res = best_rem
                    continue
        # Gate dropping non-primary skills strictly behind actual hard illegality (NEVER soft margin deficit!),
        # and NEVER drop CI Ghost Dance when max_es > 0.
        dropped = False
        if not res.legal:
            has_ci_es = (
                sim.KS_CHAOS_INOCULATION in {str(n) for n in state.shared_nodes}
                and max(res.ws1_stats.max_es, res.ws2_stats.max_es) > 0.0
            )
            cur_hard_def = _hard_attr_deficit(state, res)
            has_attr_viol = any("attributes (" in v for v in res.violations)
            cur_dead_asc = dead_ascendancy_node_ids(state.asc_nodes, state.skills, state.items)
            for require_no_new_dead in (True, False):
                for i, eq in enumerate(state.skills):
                    if eq.role in ("boss", "clear"):
                        continue
                    if has_ci_es and eq.name == "Ghost Dance":
                        continue
                    tr = copy.copy(state)
                    tr.skills = (*state.skills[:i], *state.skills[i + 1 :])
                    if require_no_new_dead and (
                        dead_ascendancy_node_ids(tr.asc_nodes, tr.skills, tr.items) - cur_dead_asc
                    ):
                        continue
                    rr = sim.evaluate_build_state(tr)
                    fixes_hard = (
                        rr.legal
                        or len(rr.violations) < len(res.violations)
                        or (
                            has_attr_viol
                            and len(rr.violations) <= len(res.violations)
                            and _hard_attr_deficit(tr, rr) < cur_hard_def
                        )
                    )
                    if fixes_hard and _better(tr, rr, state, res):
                        state, res, dropped = tr, rr, True
                        break
                if dropped:
                    break
        if not dropped:
            break
    if res.legal and _has_zero_attr_margin(state, res):

        def _zero_margin_cnt(st_z: sim.BuildState, r_z: sim.SimResult) -> int:
            rs_z, rd_z, ri_z = _calc_required_attrs(st_z)
            return sum(
                int(rs_z > 0 and w.strength == rs_z)
                + int(rd_z > 0 and w.dexterity == rd_z)
                + int(ri_z > 0 and w.intelligence == ri_z)
                for w in (r_z.ws1_stats, r_z.ws2_stats)
            )

        z_cur = _zero_margin_cnt(state, res)
        tr_tm = copy.copy(state)
        tr_tm.travel_map = _plan_travel_map_for_state(
            tr_tm,
            prev_travel_map=ptm,
            lock_prev_travel=lk or (mf == 0),
            max_travel_flips=mf,
            attr_safety_margin=max(5, int(cfg.attr_safety_margin)),
        )
        r_tm = sim.evaluate_build_state(tr_tm)
        if r_tm.legal and _zero_margin_cnt(tr_tm, r_tm) < z_cur:
            state, res = tr_tm, r_tm
            z_cur = _zero_margin_cnt(state, res)

        if stage.is_campaign and z_cur > 0:
            cs_z, cd_z, ci_z = _min_ws_attrs(res)
            mlv_z = min(stage.ilvl_cap, stage.char_lv)
            for sl_z in _ARMOUR_SLOTS:
                if z_cur <= 0:
                    break
                it_z = state.items.get(sl_z)
                if it_z is None or it_z.rarity != "Rare":
                    continue
                lim_s = cs_z - 2 if (it_z.req_str > 0 and it_z.req_str >= cs_z) else cs_z
                lim_d = cd_z - 2 if (it_z.req_dex > 0 and it_z.req_dex >= cd_z) else cd_z
                lim_i = ci_z - 2 if (it_z.req_int > 0 and it_z.req_int >= ci_z) else ci_z
                if (lim_s, lim_d, lim_i) == (cs_z, cd_z, ci_z):
                    continue
                alts_z = [
                    b
                    for b in (
                        cat.legal_armour_bases(sl_z, chosen_arch, mlv_z)
                        + [b for a in ALL_ARMOUR_ARCHETYPES for b in cat.legal_armour_bases(sl_z, a, mlv_z)]
                    )
                    if b.base_name != it_z.base_name
                    and b.req_lv <= mlv_z
                    and b.req_str <= lim_s
                    and b.req_dex <= lim_d
                    and b.req_int <= lim_i
                ]
                for alt_b in alts_z[:3]:
                    tr_z = copy.copy(state)
                    tr_z.items = {
                        **state.items,
                        sl_z: _build_stage_rare_item(sl_z, alt_b.base_name, stage, chosen_arch, augments=it_z.augments),
                    }
                    r_z = sim.evaluate_build_state(tr_z)
                    if r_z.legal and _zero_margin_cnt(tr_z, r_z) < z_cur and r_z.objective >= res.objective - 0.02:
                        state, res = tr_z, r_z
                        z_cur = _zero_margin_cnt(state, res)
                        cs_z, cd_z, ci_z = _min_ws_attrs(res)
                        break
    return _fill_primary_supports(state, res, stage, cfg)


def _fill_primary_supports(
    state: sim.BuildState, res: sim.SimResult, stage: StageSpec, cfg: OptimizerConfig
) -> tuple[sim.BuildState, sim.SimResult]:
    """Greedily add legal, objective-improving supports to primary boss/clear skills."""
    min_fun = int(getattr(stage, "min_fun_criteria", 0) or 0)
    max_sups = max(0, stage.max_links - 1)
    if not res.legal or max_sups <= 0:
        return state, res
    sup_cat_bf = cat._support_catalog()
    all_s = tuple(sup_cat_bf.keys())
    cur_bf_ok, cur_bf_tot, _ = _whole_build_cost_within_budget(state, stage)
    clear_prim_eq = sim._select_primary_skill(state, "clear", 1) if hasattr(sim, "_select_primary_skill") else None
    clear_prim_name = clear_prim_eq.name if clear_prim_eq is not None else ""
    with _ForkBatch(lambda s_: sim.evaluate_build_state(s_), cfg.max_workers, min_batch=24) as fb:
        for i in range(len(state.skills)):
            eq0 = state.skills[i]
            if not eq0.enabled or eq0.role not in ("boss", "clear") or len(eq0.supports) >= max_sups:
                continue
            other_sups = [e.supports for j, e in enumerate(state.skills) if j != i and e.enabled]
            forb_s = (
                ("Concentrated Area",)
                if (eq0.role == "clear" or (clear_prim_name and eq0.name == clear_prim_name))
                else ()
            )
            ls = [
                sn
                for sn in sks.datamined_legal_supports(
                    eq0.name,
                    char_lv=stage.char_lv,
                    max_support_tier=stage.max_support_tier,
                    allow_lineage=stage.allow_lineage,
                    candidate_pool=all_s,
                    other_skills_supports=other_sups,
                    forbidden_supports=forb_s,
                )
                if (not _is_lineage_support(sup_cat_bf, sn) or _lineage_price_within_budget(sn, stage))
            ]
            while i < len(state.skills):
                eq = state.skills[i]
                if len(eq.supports) >= max_sups:
                    break
                used_fams_bf = {f for s0 in eq.supports for f in gm.SUPPORT_GEM_FAMILIES.get(s0.lower(), ())}
                cs, cd, ci = _min_ws_attrs(res)
                trials: list[tuple[str, sim.BuildState]] = []
                for sn in ls:
                    if sn in eq.supports or any(f in used_fams_bf for f in gm.SUPPORT_GEM_FAMILIES.get(sn.lower(), ())):
                        continue
                    tr = copy.copy(state)
                    tr.skills = (*state.skills[:i], replace(eq, supports=(*eq.supports, sn)), *state.skills[i + 1 :])
                    trials.append((sn, tr))
                    tr_fit = _fit_gem_levels_to_attrs(tr, cur_s=cs, cur_d=cd, cur_i=ci, margin=1)
                    if tr_fit is not tr:
                        trials.append((sn, tr_fit))
                if not trials:
                    break
                outs_t = fb.map([(tr,) for _, tr in trials])
                best_bf: tuple[str, sim.BuildState, sim.SimResult, bool, float] | None = None
                for (sn, tr), rb in zip(trials, outs_t, strict=True):
                    if rb is None:
                        continue
                    ok_bf, tot_bf, _ = _whole_build_cost_within_budget(tr, stage)
                    if not (ok_bf or ((not cur_bf_ok) and tot_bf <= cur_bf_tot + 1e-6)):
                        continue
                    if (
                        rb.legal
                        and not _has_zero_attr_margin(tr, rb)
                        and _is_strictly_better(rb, best_bf[2] if best_bf else res, tol=1e-5, min_fun=min_fun)
                    ):
                        best_bf = (sn, tr, rb, ok_bf, tot_bf)
                if best_bf is None:
                    break
                state, res = best_bf[1], best_bf[2]
                cur_bf_ok, cur_bf_tot = best_bf[3], best_bf[4]
    return state, res


def _apply_live_pob_ehp_feedback(
    state: sim.BuildState,
    final_res: sim.SimResult,
    chosen_arch: str,
    gear_pool: list[tuple[sim.BuildState, sim.SimResult, str]],
    cfg: OptimizerConfig,
    prev_result: UnifiedStageResult | None,
    *,
    deadline: float | None = None,
) -> tuple[sim.BuildState, sim.SimResult, str, float | None, float | None, str | None, bool]:
    """Generic live PoB2 v0.26.0 dual-set EHP & Res parity feedback loop (ZERO named-item hacks!)."""
    stage, spec = state.stage, state.spec
    if stage.min_pob_ehp <= 0.0 or not cfg.use_live_pob_feedback:
        return state, final_res, chosen_arch, None, None, None, False
    from sebbuild_poe2.core import ehp_gate
    from sebbuild_poe2.core import pob_ehp as _pob_ehp
    from sebbuild_poe2.unified import export as uexp

    if not ehp_gate.has_live_pob_ehp_env():
        return state, final_res, chosen_arch, None, None, None, False
    tk = stage.tier

    def _measure(st_c: sim.BuildState, res_c: sim.SimResult) -> dict[str, Any] | None:
        try:
            content_sig = _state_content_key(st_c)
            pk = UnifiedBuildResults(
                spec, {stage.stage_num: UnifiedStageResult(stage.stage_num, stage.name, st_c, res_c)}
            )

            def _measure_ws(wn: int) -> dict[str, Any] | None:
                key = (content_sig, wn, tk)
                with _POB_MEASURE_LOCK:
                    if key in _POB_WS_MEASURE_CACHE:
                        return _POB_WS_MEASURE_CACHE[key]
                try:
                    xml_txt = uexp.build_unified_pob2_xml(pk, force_ws=wn, validate=True)
                    d_ws = _pob_ehp.measure_pob_ehp_detailed(
                        xml_txt,
                        expected_weapon_set=wn,
                        allow_partial_pack=True,
                    )[tk]
                    out_ws: dict[str, Any] | None = dict(d_ws)
                except (ValueError, RuntimeError, OSError, KeyError):
                    return None
                with _POB_MEASURE_LOCK:
                    _POB_WS_MEASURE_CACHE[key] = out_ws
                    if len(_POB_WS_MEASURE_CACHE) > 512:
                        _POB_WS_MEASURE_CACHE.clear()
                return out_ws

            # Parallelize live PoB2 WS1/WS2 export+measure with a bounded 2-worker pool and memoized per-WS cache.
            with ThreadPoolExecutor(max_workers=2) as tp_pob:
                dd = dict(zip((1, 2), tp_pob.map(_measure_ws, (1, 2)), strict=True))
            d = {wn: dd[wn] for wn in (1, 2)}
            if d[1] is None or d[2] is None:
                return None
            return {
                "ws1": float(d[1]["total_ehp"]),
                "ws2": float(d[2]["total_ehp"]),
                "fire": min(float(d[1]["fire_res"]), float(d[2]["fire_res"])),
                "cold": min(float(d[1]["cold_res"]), float(d[2]["cold_res"])),
                "light": min(float(d[1]["light_res"]), float(d[2]["light_res"])),
                "attrs_ok": all(
                    float(d[w][k]) >= float(d[w][f"req_{k}"]) for w in (1, 2) for k in ("str", "dex", "int")
                ),
                "spirit_ok": all(float(d[w]["spirit_reserved"]) <= float(d[w]["spirit"]) + 1e-6 for w in (1, 2)),
            }
        except (ValueError, RuntimeError, OSError, KeyError):
            return None

    def _res_ok(info: dict[str, Any]) -> bool:
        return (not stage.require_ele_res_cap) or all(float(info[k]) >= 75.0 - 1e-6 for k in ("fire", "cold", "light"))

    def _ok(info: dict[str, Any]) -> bool:
        mn = min(float(info["ws1"]), float(info["ws2"]))
        ehp_ok = (mn > stage.min_pob_ehp) if tk == "chase" else (mn >= stage.min_pob_ehp)
        return bool(ehp_ok and _res_ok(info) and info["attrs_ok"] and info["spirit_ok"])

    def _non_regressing_live_checks(cand_info: dict[str, Any], cur_info: dict[str, Any]) -> bool:
        return (
            (_res_ok(cand_info) >= _res_ok(cur_info))
            and (bool(cand_info["attrs_ok"]) >= bool(cur_info["attrs_ok"]))
            and (bool(cand_info["spirit_ok"]) >= bool(cur_info["spirit_ok"]))
        )

    def _fix_res(
        st_c: sim.BuildState, res_c: sim.SimResult, arch_c: str, info: dict[str, Any]
    ) -> tuple[sim.BuildState, sim.SimResult, dict[str, Any], bool]:
        if not stage.require_ele_res_cap or all(float(info[k]) >= 75.0 - 1e-6 for k in ("fire", "cold", "light")):
            return st_c, res_c, info, False
        ex = {k: (78.0 - float(info[k]) if float(info[k]) < 75.0 else 0.0) for k in ("fire", "cold", "light")}
        rst = _repair_late_resistances(st_c, arch_c, extra_target_res=ex)
        rr = sim.evaluate_build_state(rst)
        return (
            (rst, rr, ri, True) if (rr.legal and (ri := _measure(rst, rr)) is not None) else (st_c, res_c, info, False)
        )

    if (m_info := _measure(state, final_res)) is None:
        return state, final_res, chosen_arch, None, None, None, False
    state, final_res, m_info, changed = _fix_res(state, final_res, chosen_arch, m_info)
    if _ok(m_info):
        return state, final_res, chosen_arch, m_info["ws1"], m_info["ws2"], "v0.26.0", changed

    pool_c = list(gear_pool)
    if len(pool_c) < 4 or not any(r.legal and r.pob_ehp_est > final_res.pob_ehp_est + 500.0 for _, r, _ in pool_c):
        ptm = prev_result.state.travel_map if prev_result else None
        beam_dl_pob = time.perf_counter() + 22.0
        _, _, _, dp = _optimize_gear_beam(
            state,
            cfg,
            prev_travel_map=ptm,
            deadline=beam_dl_pob,
            return_pool=True,
            ehp_bonus_weight=0.8,
            prev_result=prev_result,
        )  # type: ignore[misc]
        pool_c.extend(dp)
    # Also inject generic defensive BodyArmour unique / life_focus candidates when live PoB2 EHP is below floor
    w1_cur = state.items.get("Weapon1")
    wb_def = (
        w1_cur.base_name
        if (w1_cur is not None and w1_cur.rarity == "Rare")
        else cat.legal_weapon_bases(state.spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv), stage=stage)[
            0
        ].base_name
    )
    cur_u_ov = {sl: it.name for sl, it in state.items.items() if it.rarity == "Unique"}
    _ci_live = sim.KS_CHAOS_INOCULATION in set(state.shared_nodes)
    for ba_u in [None, *(u.name for u in cat.legal_uniques_for_stage("BodyArmour1", stage, state.spec))]:
        for alt_a in (chosen_arch, *([a for a in ALL_ARMOUR_ARCHETYPES if a != chosen_arch][:2])):
            u_try = {**cur_u_ov}
            if ba_u is None:
                u_try.pop("BodyArmour1", None)
            else:
                u_try["BodyArmour1"] = ba_u
            def_st = copy.copy(state)
            def_st.items = _assemble_stage_items(
                state.spec,
                stage,
                archetype=alt_a,
                weapon_base=wb_def,
                dual_wield=_is_dw_equipped(state.items),
                unique_overrides=u_try,
                anoint_node=state.anoint_node,
                anoint_name=state.items["Amulet1"].anoint_name if "Amulet1" in state.items else None,
                rune_profile="life_focus",
                ci_es_mode=_ci_live,
            )
            def_st = _repair_late_resistances(def_st, alt_a) if stage.require_ele_res_cap else def_st
            pool_c.append((def_st, sim.evaluate_build_state(def_st), alt_a))

    # Inject pure-Rare defensive swap candidates replacing low-ES / negative-MS uniques (BodyArmour1 and/or Offhand1)
    gs_live = _load_gear_synth()
    _w1_cls_live = _item_weapon_class(w1_cur)
    _w1_is_1h_live = bool(_w1_cls_live and _w1_cls_live not in _TWO_HAND_WEAPON_CLASSES)
    _min_iir_live = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
    if gs_live is not None:
        sw_live, sh_live = _compute_gear_stat_weights_and_shadows(
            state, final_res, stage, attr_safety_margin=cfg.attr_safety_margin
        )
        _body_cur = state.items.get("BodyArmour1")
        _oh_cur = state.items.get("Offhand1")
        _swap_archs = list(dict.fromkeys(["ev_es", "es", chosen_arch]))
        _body_opts: list[tuple[str, im.LiteralItem]] = []
        if _body_cur is not None:
            for alt_a in _swap_archs:
                try:
                    b_bases = gs_live.all_legal_bases_for_slot(
                        "BodyArmour1", stage, allowed_weapon_classes=state.spec.allowed_weapon_classes, archetype=alt_a
                    )
                    if not b_bases:
                        continue
                    top_b = max(
                        b_bases,
                        key=lambda b: float(b.base_es) * 2.5 + float(b.base_evasion) + float(b.base_armour) * 0.5,
                    )
                    b_augs = _carry_or_fill_rare_augments("BodyArmour1", top_b, _body_cur, stage)
                    new_b = gs_live.synthesize_optimal_rare(
                        "BodyArmour1",
                        top_b,
                        stage,
                        sw_live,
                        constraint_shadows=sh_live,
                        augments=b_augs,
                        quality=int(getattr(_body_cur, "quality", 20) or 20),
                        focus_mode="ehp",
                    )
                    _body_opts.append((alt_a, new_b))
                    try:
                        _body_opts.append(
                            (
                                alt_a,
                                _build_stage_rare_item(
                                    "BodyArmour1",
                                    top_b.base_name,
                                    stage,
                                    alt_a,
                                    augments=b_augs,
                                    ci_es_mode=_ci_live,
                                ),
                            )
                        )
                    except (KeyError, ValueError, RuntimeError, TypeError):
                        pass
                except (KeyError, ValueError, RuntimeError, TypeError):
                    continue
        _oh_opts: list[im.LiteralItem] = []
        if _oh_cur is not None and _w1_is_1h_live:
            for alt_a in _swap_archs[:2]:
                try:
                    oh_bases = gs_live.all_legal_bases_for_slot(
                        "Offhand1", stage, allowed_weapon_classes=state.spec.allowed_weapon_classes, archetype=alt_a
                    )
                    # Filter to defensive offhands (shields/foci) and, when dual_wield_allowed, 1H weapons.
                    oh_def = [
                        b
                        for b in oh_bases
                        if b.item_class not in _TWO_HAND_WEAPON_CLASSES
                        and (state.spec.dual_wield_allowed or b.item_class not in im.WEAPON_CLASSES)
                    ]
                    if not oh_def:
                        continue
                    top_oh_def = max(
                        oh_def,
                        key=lambda b: float(b.base_es) * 2.5 + float(b.base_evasion) + float(b.base_armour) * 0.5,
                    )
                    oh_augs = _carry_or_fill_rare_augments("Offhand1", top_oh_def, _oh_cur, stage)
                    _oh_opts.append(
                        gs_live.synthesize_optimal_rare(
                            "Offhand1",
                            top_oh_def,
                            stage,
                            sw_live,
                            constraint_shadows=sh_live,
                            augments=oh_augs,
                            quality=int(getattr(_oh_cur, "quality", 20) or 20),
                            focus_mode="ehp",
                        )
                    )
                    if state.spec.dual_wield_allowed:
                        oh_w1h = [b for b in oh_def if b.item_class in im.WEAPON_CLASSES]
                        if oh_w1h:
                            top_dw = max(
                                oh_w1h,
                                key=lambda b: (
                                    float(getattr(b, "req_lv", 0) or 0),
                                    float(getattr(b, "base_damage_max", 0) or 0),
                                ),
                            )
                            _oh_opts.append(
                                _build_stage_rare_item(
                                    "Offhand1",
                                    top_dw.base_name,
                                    stage,
                                    alt_a,
                                    ci_es_mode=_ci_live,
                                )
                            )
                except (KeyError, ValueError, RuntimeError, TypeError):
                    continue
        _rare_swap_cands: list[tuple[dict[str, im.LiteralItem], str]] = []
        for alt_a, new_b in _body_opts:
            _rare_swap_cands.append(({**state.items, "BodyArmour1": new_b}, alt_a))
        for new_oh in _oh_opts:
            _rare_swap_cands.append(({**state.items, "Offhand1": new_oh}, chosen_arch))
        for alt_a, new_b in _body_opts[:2]:
            for new_oh in _oh_opts[:2]:
                _rare_swap_cands.append(({**state.items, "BodyArmour1": new_b, "Offhand1": new_oh}, alt_a))
        for items_rs, arch_rs in _rare_swap_cands:
            if not _whole_build_cost_within_budget(replace(state, items=items_rs), stage)[0]:
                continue
            def_rs = copy.copy(state)
            def_rs.items = items_rs
            if stage.require_ele_res_cap:
                def_rs = _repair_late_resistances(def_rs, arch_rs)
            rr_rs = sim.evaluate_build_state(def_rs)
            if _min_iir_live > 0.0 and _equip_item_rarity_pct(rr_rs) < _min_iir_live - 1e-6:
                def_rs, rr_rs = _repair_item_rarity(
                    def_rs,
                    rr_rs,
                    cfg,
                    prev_travel_map=(prev_result.state.travel_map if prev_result else None),
                    prev_result=prev_result,
                )
            if _whole_build_cost_within_budget(def_rs, stage)[0]:
                pool_c.append((def_rs, rr_rs, arch_rs))

    dl = time.perf_counter() + 30.0
    seen: set[Any] = set()
    ranked: list[tuple[sim.BuildState, sim.SimResult, str]] = []
    lk, ptm = (
        bool(prev_result and stage.max_respec_from_prev == 0),
        (prev_result.state.travel_map if prev_result else None),
    )

    def _live_respec_ok(st_c: sim.BuildState) -> bool:
        return (
            prev_result is None
            or stage.max_respec_from_prev is None
            or _total_stage_respec(prev_result.state, st_c) <= int(stage.max_respec_from_prev)
        )

    for alt_st, _, alt_arch in sorted(pool_c, key=lambda t: (-t[1].pob_ehp_est, -t[1].objective)):
        sig = (
            alt_arch,
            tuple((sl, it.name, it.base_name, tuple(it.augments)) for sl, it in sorted(alt_st.items.items())),
        )
        if sig in seen:
            continue
        seen.add(sig)
        tr = copy.copy(state)
        tr.items = copy.deepcopy(alt_st.items)
        if not _whole_build_cost_within_budget(tr, stage)[0]:
            continue
        tr = _repair_late_resistances(tr, alt_arch) if stage.require_ele_res_cap else tr
        tr.travel_map = _plan_travel_map_for_state(
            tr,
            prev_travel_map=ptm,
            lock_prev_travel=lk,
            max_travel_flips=_remaining_travel_flips(prev_result, tr),
            attr_safety_margin=cfg.attr_safety_margin,
        )
        if not _live_respec_ok(tr) or not _whole_build_cost_within_budget(tr, stage)[0]:
            continue
        rr = sim.evaluate_build_state(tr)
        if rr.legal or all("Estimated PoB EHP" in v for v in rr.violations):
            ranked.append((tr, rr, alt_arch))
    _cur_live_ehp = min(float(m_info["ws1"]), float(m_info["ws2"]))
    _ehp_ratio = (_cur_live_ehp / max(1.0, float(final_res.pob_ehp_est))) if _cur_live_ehp > 0.0 else 0.90
    _ehp_ratio = min(1.0, max(0.65, _ehp_ratio))
    _target_sim_ehp = (float(stage.min_pob_ehp) / _ehp_ratio) * 1.04
    if (
        cfg.mode == "full"
        and _cur_live_ehp < float(stage.min_pob_ehp)
        and (prev_result is None or stage.max_respec_from_prev is None or int(stage.max_respec_from_prev) > 0)
    ):
        try:
            st_cal = copy.copy(state)
            st_cal.stage = replace(stage, min_pob_ehp=max(float(stage.min_pob_ehp), float(_target_sim_ehp)))
            cal_cfg = replace(
                cfg,
                dp_iters=min(2, max(1, cfg.dp_iters)),
                dp_max_real_evals=min(24, max(12, cfg.dp_max_real_evals)),
            )
            t_cal_st, _, _, _ = _optimize_passive_tree(
                st_cal,
                cal_cfg,
                prev_result=prev_result,
                deadline=time.perf_counter() + 18.0,
                do_local_polish=False,
            )
            t_cal_st = copy.copy(t_cal_st)
            t_cal_st.stage = stage
            if _live_respec_ok(t_cal_st) and _whole_build_cost_within_budget(t_cal_st, stage)[0]:
                t_cal_res = sim.evaluate_build_state(t_cal_st)
                if t_cal_res.legal or all("Estimated PoB EHP" in v for v in t_cal_res.violations):
                    ranked.append((t_cal_st, t_cal_res, chosen_arch))
        except (KeyError, ValueError, RuntimeError, TypeError):
            pass
    ranked.sort(
        key=lambda t: (
            t[1].legal,
            t[1].pob_ehp_est >= _target_sim_ehp,
            t[1].objective if t[1].pob_ehp_est >= _target_sim_ehp else t[1].pob_ehp_est,
            t[1].objective,
            t[1].pob_ehp_est,
        ),
        reverse=True,
    )
    best_ok_live: tuple[sim.BuildState, sim.SimResult, str, dict[str, Any]] | None = None
    ok_live_tested = 0
    for tr, rr, alt_arch in ranked[:12]:
        if (dl is not None and time.perf_counter() >= dl) or (ai := _measure(tr, rr)) is None:
            continue
        tr, rr, ai, _ = _fix_res(tr, rr, alt_arch, ai)
        if _ok(ai):
            ok_live_tested += 1
            if best_ok_live is None or float(rr.objective) > float(best_ok_live[1].objective) + 1e-6:
                best_ok_live = (tr, rr, alt_arch, ai)
            if ok_live_tested >= 3:
                break
        elif (
            best_ok_live is None
            and not _ok(m_info)
            and _non_regressing_live_checks(ai, m_info)
            and min(ai["ws1"], ai["ws2"]) > min(m_info["ws1"], m_info["ws2"]) + 50.0
        ):
            state, final_res, chosen_arch, m_info, changed = tr, rr, alt_arch, ai, True
    if best_ok_live is not None:
        state, final_res, chosen_arch, m_info, changed = (*best_ok_live, True)
    if not _ok(m_info):
        ehp_st, ehp_res, ehp_arch = _repair_ehp_floor(
            state,
            final_res,
            chosen_arch,
            cfg,
            prev_result=prev_result,
            deadline=time.perf_counter() + 20.0,
        )
        if (
            ehp_st is not state
            and _live_respec_ok(ehp_st)
            and _whole_build_cost_within_budget(ehp_st, stage)[0]
            and (ri_ehp := _measure(ehp_st, ehp_res)) is not None
        ):
            ehp_st, ehp_res, ri_ehp, _ = _fix_res(ehp_st, ehp_res, ehp_arch, ri_ehp)
            if _ok(ri_ehp) or (
                _non_regressing_live_checks(ri_ehp, m_info)
                and min(ri_ehp["ws1"], ri_ehp["ws2"]) > min(m_info["ws1"], m_info["ws2"]) + 50.0
            ):
                state, final_res, chosen_arch, m_info, changed = ehp_st, ehp_res, ehp_arch, ri_ehp, True
    return state, final_res, chosen_arch, m_info["ws1"], m_info["ws2"], "v0.26.0", changed


def _make_seed_state(
    spec: BuildSpec, stage: StageSpec, prev_result: UnifiedStageResult | None, cfg: OptimizerConfig
) -> tuple[sim.BuildState, tg.TreeGraph, dict[str, dict[str, float]], str]:
    weaps = cat.legal_weapon_bases(spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv), stage=stage)
    if not weaps:
        raise ValueError(f"No legal weapon bases for {spec.build_id} at {stage.name} (ilvl_cap={stage.ilvl_cap})")
    ps = prev_result.state if prev_result else None
    arch = (
        str(prev_result.search_metadata.get("selected_armour_archetype") or spec.default_armour_archetypes[0])
        if prev_result
        else spec.default_armour_archetypes[0]
    )
    prev_w1 = ps.items.get("Weapon1") if ps else None
    seed_wstyle = (
        "tri_ele_crit"
        if (
            prev_w1 is not None
            and stage.tier in ("late", "chase")
            and float(prev_w1.computed_local.get("edps", 0.0) or 0.0)
            > float(prev_w1.computed_local.get("pdps", 0.0) or 0.0)
        )
        else "phys_crit"
    )
    seed_dw = _is_dw_equipped(ps.items) if ps else False
    seed_wbase = weaps[0].base_name
    clr_req_s, boss_req_s = _required_stage_weapon_classes(stage)
    need_req_s = boss_req_s if boss_req_s else clr_req_s
    if need_req_s and weaps[0].item_class not in need_req_s:
        req_weaps = [w for w in weaps if w.item_class in need_req_s]
        if req_weaps:
            seed_wbase = req_weaps[0].base_name
            if req_weaps[0].item_class in _TWO_HAND_CLASSES:
                seed_dw = False
    elif need_req_s and seed_dw and weaps[0].item_class in _TWO_HAND_CLASSES:
        seed_dw = False
    seed_ci = bool(ps and sim.KS_CHAOS_INOCULATION in set(ps.shared_nodes))
    seed_u_ov: dict[str, str] = {}
    if ps is not None:
        _r2_ps = ps.items.get("Ring2")
        if (
            _r2_ps is not None
            and _r2_ps.rarity == "Unique"
            and float((_r2_ps.computed_global or {}).get("ele_to_chaos_100", 0.0) or 0.0) >= 1.0
            and any(u.name == _r2_ps.name for u in cat.legal_uniques_for_stage("Ring2", stage, spec))
        ):
            seed_u_ov["Ring2"] = _r2_ps.name
        _h1_ps = ps.items.get("Helm1")
        if (
            _h1_ps is not None
            and _h1_ps.rarity == "Unique"
            and float((_h1_ps.computed_global or {}).get("surrounded_fewer_enemies", 0.0) or 0.0) >= 4.0
            and any(u.name == _h1_ps.name for u in cat.legal_uniques_for_stage("Helm1", stage, spec))
        ):
            seed_u_ov["Helm1"] = _h1_ps.name
    items = _assemble_stage_items(
        spec,
        stage,
        archetype=arch,
        weapon_base=seed_wbase,
        dual_wield=seed_dw,
        unique_overrides=(seed_u_ov or None),
        anoint_node=ps.anoint_node if ps else None,
        anoint_name=ps.items["Amulet1"].anoint_name if (ps and "Amulet1" in ps.items) else None,
        weapon_style=seed_wstyle,
        ci_es_mode=seed_ci,
    )
    asc_id = (
        ps.ascendancy_id
        if (ps and stage.asc_pts > 0 and ps.ascendancy_id)
        else (spec.allowed_ascendancies[0] if (stage.asc_pts > 0 and spec.allowed_ascendancies) else "")
    )
    asc_n = (
        ps.asc_nodes
        if (ps and stage.asc_pts > 0 and ps.ascendancy_id == asc_id and stage.asc_pts >= _paid_asc_count(ps.asc_nodes))
        else ()
    )
    graph, ns = _preparsed_tree_node_stats(
        spec.class_name, asc_id, spec.tree_root, spec.build_id, spec.allowed_weapon_classes
    )
    eff_budget_seed = _eff_passive_budget(stage, asc_n, graph)
    ws_cap_seed = ws_point_cap_for_stage(stage, asc_n)
    # Keep `sh` at `prev_sh` (partial `len < eff_budget_seed`) without pre-filling new stage points via
    # `_node_weights_fallback(ns)`, so `solve_global_passive_tree` grows all new points strictly from the
    # real-simulator Jacobian (zero seed poisoning with zero-impact `-0.0028` nodes!).
    sh = ps.shared_nodes if ps else ()
    w1, w2 = (ps.ws1_nodes, ps.ws2_nodes) if ps else ((), ())
    if (w1 or w2) and (
        len(w1) > ws_cap_seed or len(w2) > ws_cap_seed or len(sh) + max(len(w1), len(w2)) > eff_budget_seed
    ):
        w1, w2 = (), ()
    if ps and len(sh) > eff_budget_seed:
        sh = ()
    tmap = dict(ps.travel_map) if (ps and sh) else {}
    seed_jewels = {str(sid): j for sid, j in ps.jewels.items() if str(sid) in set(sh)} if (ps and sh) else {}
    st = sim.BuildState(
        spec,
        stage,
        asc_id,
        asc_n,
        sh,
        w1,
        w2,
        (),
        tmap,
        (),
        ps.anoint_node if ps else None,
        seed_jewels,
        items,
        (),
        ps.campaign_choices if ps else mech.CampaignChoices(),
        (dict(ps.asc_choices) if (ps and asc_n) else {}),
    )
    if sh:
        st.jewels = _sync_socket_jewels(st)
    st.travel_map = _plan_travel_map_for_state(
        st,
        prev_travel_map=ps.travel_map if ps else None,
        lock_prev_travel=bool(ps and stage.max_respec_from_prev == 0),
        max_travel_flips=_remaining_travel_flips(prev_result, st),
        attr_safety_margin=cfg.attr_safety_margin,
    )
    return st, graph, ns, arch


_SHORTEST_PATH_HOPS_CACHE: dict[tuple[str, str, str, str], int | None] = {}


def _shortest_path_hops(graph: Any, src: str, dst: str) -> int | None:
    """Return unweighted shortest-path hop count from ``src`` to ``dst`` over ``graph.adj``, or ``None``."""
    s_src, s_dst = str(src), str(dst)
    if s_src == s_dst:
        return 0
    adj = getattr(graph, "adj", None)
    if not adj or s_src not in adj:
        return None
    cls_n = str(getattr(graph, "class_name", "") or "")
    asc_n = str(getattr(graph, "ascendancy_id", "") or "")
    ckey = (cls_n, asc_n, s_src, s_dst) if (cls_n and asc_n) else None
    if ckey is not None and ckey in _SHORTEST_PATH_HOPS_CACHE:
        return _SHORTEST_PATH_HOPS_CACHE[ckey]
    q: deque[tuple[str, int]] = deque([(s_src, 0)])
    seen: set[str] = {s_src}
    ans: int | None = None
    while q:
        u, d = q.popleft()
        for nb in adj.get(u, ()):
            nb_s = str(nb)
            if nb_s == s_dst:
                ans = d + 1
                q.clear()
                break
            if nb_s not in seen:
                seen.add(nb_s)
                q.append((nb_s, d + 1))
    if ckey is not None:
        _SHORTEST_PATH_HOPS_CACHE[ckey] = ans
    return ans


def _fill_unspent_passives(
    state: sim.BuildState,
    final_res: sim.SimResult,
    graph: tg.TreeGraph,
    node_stats: Mapping[str, Mapping[str, float]],
    cfg: OptimizerConfig,
    prev_result: UnifiedStageResult | None = None,
) -> tuple[sim.BuildState, sim.SimResult, bool]:
    """Allocate any unspent connected passive points before final polish while respecting legality/respec caps."""
    stage = state.stage
    spec = state.spec
    eff_budget_pre = max(0, _eff_passive_budget(stage, state.asc_nodes, graph))
    ws_max = max(len(state.ws1_nodes), len(state.ws2_nodes), len(state.ws3_nodes))
    cur_tot_pas = len(state.shared_nodes) + len(state.disconnected_nodes) + ws_max
    if cur_tot_pas >= eff_budget_pre:
        return state, final_res, False
    target_sh = max(len(state.shared_nodes), eff_budget_pre - len(state.disconnected_nodes) - ws_max)
    forb_fill = (
        set(scoring.BANNED_PLAYFEEL_KEYSTONES)
        | set(dead_archetype_node_ids(spec, state.skills, items=state.items))
        | set(state.ws1_nodes)
        | set(state.ws2_nodes)
        | set(state.ws3_nodes)
        | {str(n) for n in state.disconnected_nodes}
    ) - set(state.shared_nodes)
    if stage.act_num == 1:
        forb_fill |= {nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket")}
    if sim.KS_CHAOS_INOCULATION in {str(n) for n in state.shared_nodes}:
        forb_fill.update(_CI_INCOMPATIBLE_NODES)

    w_fb = _node_weights_fallback(node_stats)
    lock_prev_travel = bool(prev_result is not None and stage.max_respec_from_prev == 0)
    prev_tm = prev_result.state.travel_map if prev_result is not None else None
    cur_st, cur_res = state, final_res
    cur_sh = list(state.shared_nodes)
    cur_sh_set = set(cur_sh)
    cur_fun = _fun_criteria_met(cur_res)
    cur_attr_ok = _attr_margin_ok(cur_st, cur_res, stage)
    orig_obj = float(final_res.objective)
    orig_viol_cnt = len(final_res.violations)
    changed = False

    def _eval_fill_cand(new_sh: tuple[str, ...]) -> tuple[sim.BuildState, sim.SimResult] | None:
        cand_f = copy.copy(cur_st)
        cand_f.shared_nodes = new_sh
        cand_f.jewels = _sync_socket_jewels(cand_f)
        mf = _remaining_travel_flips(prev_result, cand_f)
        cand_f.travel_map = _plan_travel_map_for_state(
            cand_f,
            prev_travel_map=prev_tm,
            lock_prev_travel=lock_prev_travel or (mf == 0),
            max_travel_flips=mf,
            attr_safety_margin=cfg.attr_safety_margin,
            use_progression_planner=(mf is None),
        )
        if (
            prev_result is not None
            and stage.max_respec_from_prev is not None
            and _total_stage_respec(prev_result.state, cand_f) > int(stage.max_respec_from_prev)
        ):
            return None
        cand_f_res = sim.evaluate_build_state(cand_f)
        return cand_f, cand_f_res

    def _fill_accept(cand_f: sim.BuildState, cand_f_res: sim.SimResult, obj_tol: float) -> bool:
        if final_res.legal:
            return bool(
                cand_f_res.legal
                and cand_f_res.objective >= orig_obj - obj_tol
                and _fun_criteria_met(cand_f_res) >= cur_fun
                and (not cur_attr_ok or _attr_margin_ok(cand_f, cand_f_res, stage))
            )
        return bool(
            cand_f_res.legal
            or (len(cand_f_res.violations) <= orig_viol_cnt and cand_f_res.objective >= orig_obj - obj_tol)
        )

    # Greedy 1-point-at-a-time connected frontier fill (avoids zero-value bulk nodes).
    ws1_set = {str(n) for n in state.ws1_nodes}
    ws2_set = {str(n) for n in state.ws2_nodes}
    while len(cur_sh) < target_sh:
        frontier: set[str] = set()
        for nid in cur_sh:
            for nb in graph.adj.get(nid, ()):
                nb_s = str(nb)
                if nb_s in cur_sh_set or nb_s in forb_fill:
                    continue
                nd = graph.eff_nodes.get(nb_s)
                if nd is None or nd.get("isKeystone") or nd.get("ascendancyName") or nd.get("isAscendancyStart"):
                    continue
                if stage.act_num == 1 and nd.get("isJewelSocket"):
                    continue
                frontier.add(nb_s)
        if not frontier:
            break
        ranked_nb = sorted(frontier, key=lambda nid: (-float(w_fb.get(nid, 0.0)), nid))
        best_step: tuple[sim.BuildState, sim.SimResult, str] | None = None
        tested = 0
        for nid in ranked_nb:
            if tested >= 12:
                break
            next_sh_set = cur_sh_set | {nid}
            if not (
                _hyg_clean(next_sh_set | ws1_set, graph, spec.tree_root)
                and _hyg_clean(next_sh_set | ws2_set, graph, spec.tree_root)
            ):
                continue
            tested += 1
            ev = _eval_fill_cand((*cur_sh, nid))
            if ev is None:
                continue
            c_st, c_res = ev
            if not _fill_accept(c_st, c_res, 0.05):
                continue
            if best_step is None or (c_res.legal, c_res.objective) > (best_step[1].legal, best_step[1].objective):
                best_step = (c_st, c_res, nid)
        if best_step is None:
            break
        cur_st, cur_res, pick_nid = best_step
        cur_sh.append(pick_nid)
        cur_sh_set.add(pick_nid)
        changed = True

    if len(cur_sh) >= target_sh and changed:
        return cur_st, cur_res, True

    # Fallback: bulk hygiene-clean fill from current greedy progress (allows tiny -0.05 tie-breaker dip).
    filled_sh = tuple(
        _enforce_clean_hygiene(
            list(cur_sh),
            graph,
            spec.tree_root,
            target_sh,
            w_fb,
            required_nodes=tuple(cur_sh),
            forbidden_nodes=forb_fill,
            max_sockets=0 if stage.act_num == 1 else None,
        )
    )
    if len(filled_sh) > len(cur_sh) and (
        _hyg_clean(set(filled_sh) | ws1_set, graph, spec.tree_root)
        and _hyg_clean(set(filled_sh) | ws2_set, graph, spec.tree_root)
    ):
        ev_bulk = _eval_fill_cand(filled_sh)
        if ev_bulk is not None and _fill_accept(ev_bulk[0], ev_bulk[1], 0.05):
            return ev_bulk[0], ev_bulk[1], True
    if changed:
        return cur_st, cur_res, True
    return state, final_res, False


def _fill_empty_item_sockets(
    state: sim.BuildState,
    final_res: sim.SimResult,
    *,
    respec_ok_fn: Callable[[sim.BuildState], bool] | None = None,
) -> tuple[sim.BuildState, sim.SimResult, bool]:
    """Fill ONLY under-filled item sockets without touching other slots' augments.

    Respects socket caps (including corrupted 2-socket limits vs ``audit.py``),
    level requirements, slot compatibility, ``can_socket_in_unique``, ``only_sc``/``only_ru``,
    Limit-1 / limit-group uniqueness per weapon set, whole-build budget, and respec caps.
    """
    stage = state.stage
    if stage.act_num == 1:
        return state, final_res, False

    augs_all = im.load_all_augments_data()
    limited_reg = val.load_limited_augments()
    gs_u = _load_gear_synth()
    tier = str(getattr(stage, "tier", "mid") or "mid")
    ci_es_mode = sim.KS_CHAOS_INOCULATION in {str(n) for n in state.shared_nodes}
    w1_sf = state.items.get("Weapon1")
    tri_ele = (
        not stage.is_campaign
        and tier in ("late", "chase")
        and w1_sf is not None
        and float(w1_sf.computed_local.get("edps", 0.0) or 0.0) > float(w1_sf.computed_local.get("pdps", 0.0) or 0.0)
    )

    def _slot_ws_ids(slot_name: str) -> tuple[int, ...]:
        if slot_name in ("Weapon1", "Offhand1"):
            return (1,)
        if slot_name in ("Weapon2", "Offhand2"):
            return (2,)
        if slot_name in ("Weapon3", "Offhand3"):
            return (3,)
        return (1, 2, 3)

    def _item_socket_restr(it: im.LiteralItem) -> tuple[bool, bool]:
        if gs_u is not None and callable(getattr(gs_u, "_item_socket_restrictions", None)):
            try:
                r_sr = gs_u._item_socket_restrictions(it)
                return (bool(r_sr[0]), bool(r_sr[1]))
            except (KeyError, ValueError, TypeError, AttributeError):
                pass
        only_sc = bool(it.computed_global.get("only_soul_cores", 0.0) > 0.0)
        only_ru = bool(it.computed_global.get("only_runes", 0.0) > 0.0)
        ln_low = it.name.lower()
        if "atziri's splendour" in ln_low or "atziri's splendor" in ln_low:
            only_sc = True
        if "runeseeker's call" in ln_low:
            only_ru = True
        for ln in it.all_explicit_lines():
            ll = ln.lower()
            if "only soul cores" in ll:
                only_sc = True
            if "only runes" in ll:
                only_ru = True
        return (only_sc, only_ru)

    def _aug_kind(name: str, ad: Any) -> str:
        at_low = str(getattr(ad, "aug_type", "") or "").lower()
        nm_low = name.lower()
        if at_low == "soulcore" or "soul core" in nm_low:
            return "soulcore"
        if at_low == "rune" or ("rune" in nm_low and "soul core" not in nm_low):
            return "rune"
        return at_low

    def _legal_aug_for_item(
        name: str,
        it: im.LiteralItem,
        bdef: im.BaseItemDef,
        only_sc: bool,
        only_ru: bool,
        extra_slots: frozenset[str],
    ) -> bool:
        if name not in augs_all:
            return False
        ad = im._resolve_augment(name)
        if ad is None:
            return False
        if _augment_level_req(name, bdef.item_class) > int(stage.char_lv):
            return False
        if it.rarity == "Unique" and not bool(getattr(ad, "can_socket_in_unique", True)):
            return False
        kind = _aug_kind(name, ad)
        if only_sc and kind != "soulcore":
            return False
        if only_ru and kind != "rune":
            return False
        try:
            im.validate_augment_slot_compatibility(
                name,
                bdef.item_class,
                additional_slot_types=extra_slots,
                base_item=bdef,
                item_name=it.name,
            )
        except (KeyError, ValueError, TypeError):
            return False
        return True

    def _limit_ok(
        name: str,
        ws_ids: tuple[int, ...],
        used_limited: Mapping[int, Mapping[str, int]],
        used_groups: Mapping[int, Mapping[str, int]],
        delta_limited: dict[str, int],
        delta_groups: dict[str, int],
    ) -> tuple[bool, str, str]:
        ck = _canonical_aug_key(name)
        entry = limited_reg.get(ck)
        if entry is None:
            ad = im._resolve_augment(name)
            if ad is not None and getattr(ad, "limit", None) == 1:
                lid = str(getattr(ad, "limit_id", "") or "")
                if any(used_limited[ws].get(ck, 0) + delta_limited.get(ck, 0) >= 1 for ws in ws_ids):
                    return (False, ck, lid)
                if lid and any(used_groups[ws].get(lid, 0) + delta_groups.get(lid, 0) >= 1 for ws in ws_ids):
                    return (False, ck, lid)
            return (True, ck, "")
        lim_n = int(entry.limit)
        if any(used_limited[ws].get(ck, 0) + delta_limited.get(ck, 0) >= lim_n for ws in ws_ids):
            return (False, ck, entry.limit_group or "")
        lg = entry.limit_group or ""
        if lg and any(used_groups[ws].get(lg, 0) + delta_groups.get(lg, 0) >= lim_n for ws in ws_ids):
            return (False, ck, lg)
        return (True, ck, lg)

    def _build_used_limits(
        items: Mapping[str, im.LiteralItem],
    ) -> tuple[dict[int, dict[str, int]], dict[int, dict[str, int]]]:
        ul: dict[int, dict[str, int]] = {1: {}, 2: {}, 3: {}}
        ug: dict[int, dict[str, int]] = {1: {}, 2: {}, 3: {}}
        for sk, it_k in items.items():
            if it_k is None or not it_k.augments:
                continue
            wsk = _slot_ws_ids(sk)
            for ak in it_k.augments:
                ck_k = _canonical_aug_key(ak)
                ent_k = limited_reg.get(ck_k)
                if ent_k is not None:
                    for ws in wsk:
                        ul[ws][ck_k] = ul[ws].get(ck_k, 0) + 1
                        if ent_k.limit_group:
                            ug[ws][ent_k.limit_group] = ug[ws].get(ent_k.limit_group, 0) + 1
                else:
                    ad_k = im._resolve_augment(ak)
                    if ad_k is not None and getattr(ad_k, "limit", None) == 1:
                        lid_k = str(getattr(ad_k, "limit_id", "") or "")
                        for ws in wsk:
                            ul[ws][ck_k] = ul[ws].get(ck_k, 0) + 1
                            if lid_k:
                                ug[ws][lid_k] = ug[ws].get(lid_k, 0) + 1
        return ul, ug

    def _seq_respects_limits(
        added: Sequence[str],
        ws_ids: tuple[int, ...],
        used_limited: Mapping[int, Mapping[str, int]],
        used_groups: Mapping[int, Mapping[str, int]],
    ) -> bool:
        d_lim: dict[str, int] = {}
        d_grp: dict[str, int] = {}
        for an in added:
            ok_l, ck_l, lg_l = _limit_ok(an, ws_ids, used_limited, used_groups, d_lim, d_grp)
            if not ok_l:
                return False
            d_lim[ck_l] = d_lim.get(ck_l, 0) + 1
            if lg_l:
                d_grp[lg_l] = d_grp.get(lg_l, 0) + 1
        return True

    def _canonical_sc_list() -> list[str]:
        sc_pref = (
            "Soul Core of Citaqualotl (Armour)",
            "Soul Core of Tacati (Armour)",
            "Soul Core of Cholotl (Armour)",
            "Soul Core of Atmohua (Armour)",
            "Soul Core of Zantipi (Armour)",
            "Soul Core of Topotante (Armour)",
            "Soul Core of Opiloti (Armour)",
            "Soul Core of Tzamoto (Armour)",
            "Soul Core of Puhuarte (Armour)",
            "Soul Core of Ticaba (Armour)",
            "Soul Core of Xopec (Armour)",
            "Soul Core of Opiloti (Helmet)",
            "Soul Core of Tzamoto (Helmet)",
            "Soul Core of Ticaba (Body Armour)",
            "Soul Core of Tacati",
        )
        extra_sc = [k for k in sorted(augs_all.keys()) if "soul core" in k.lower() and k not in sc_pref]
        return [r for r in (*sc_pref, *extra_sc) if r in augs_all]

    cur_st, cur_res = state, final_res
    changed_any = False

    for sl in list(cur_st.items.keys()):
        it = cur_st.items.get(sl)
        if it is None or it.rarity not in ("Rare", "Unique"):
            continue
        try:
            bdef = cat.get_base_def(it.base_name)
        except KeyError:
            continue
        innate_cap = int(it.computed_global.get("socket_count", 0) or 0) if it.rarity == "Unique" else 0
        caps = val.get_augment_socket_caps(
            bdef.item_class,
            sl,
            explicit_socket_override=innate_cap if innate_cap > 0 else None,
        )
        if caps is None:
            continue
        req_cap = min(innate_cap, int(caps[2])) if innate_cap > 0 else int(caps[0])
        if req_cap <= 0 or len(it.augments) >= req_cap:
            continue

        needed = req_cap - len(it.augments)
        prefix = tuple(it.augments)
        only_sc, only_ru = _item_socket_restr(it)
        extra_slots = (
            im.parse_additional_augment_slot_types(it.all_explicit_lines()) if it.rarity == "Unique" else frozenset()
        )
        ws_ids = _slot_ws_ids(sl)
        used_limited, used_groups = _build_used_limits(cur_st.items)
        cand_fills: list[tuple[str, ...]] = []
        seen_fills: set[tuple[str, ...]] = set()

        def _push_fill(
            added: Sequence[str],
            *,
            _needed: int = needed,
            _prefix: tuple[str, ...] = prefix,
            _seen: set[tuple[str, ...]] = seen_fills,
            _cands: list[tuple[str, ...]] = cand_fills,
            _it: im.LiteralItem = it,
            _bdef: im.BaseItemDef = bdef,
            _only_sc: bool = only_sc,
            _only_ru: bool = only_ru,
            _extra_slots: frozenset[str] = extra_slots,
            _ws_ids: tuple[int, ...] = ws_ids,
            _used_lim: Mapping[int, Mapping[str, int]] = used_limited,
            _used_grp: Mapping[int, Mapping[str, int]] = used_groups,
        ) -> None:
            if len(added) != _needed:
                return
            full = (*_prefix, *added)
            if full in _seen:
                return
            if not all(_legal_aug_for_item(a, _it, _bdef, _only_sc, _only_ru, _extra_slots) for a in added):
                return
            if not _seq_respects_limits(added, _ws_ids, _used_lim, _used_grp):
                return
            _seen.add(full)
            _cands.append(full)

        if only_sc:
            slot_cap_div = rp.TIER_PER_SLOT_DIV_CAP.get(tier)
            base_u_div = float(it.computed_global.get("_unique_price_div", 0.0) or 0.0)
            sc_cands = [
                sc_n for sc_n in _canonical_sc_list() if _legal_aug_for_item(sc_n, it, bdef, True, False, extra_slots)
            ]
            affordable_sc: list[str] = []
            for sc_n in sc_cands:
                if slot_cap_div is not None:
                    probe_it = copy.copy(it)
                    probe_it.augments = [sc_n]
                    unit_div = float(econ.estimate_socketables_cost_div({sl: probe_it}, tier=tier))
                    if base_u_div + unit_div > float(slot_cap_div) + 1e-6:
                        continue
                affordable_sc.append(sc_n)
            for sc_n in affordable_sc[:8]:
                _push_fill((sc_n,) * needed)
            mix_added: list[str] = []
            d_l: dict[str, int] = {}
            d_g: dict[str, int] = {}
            spent = base_u_div
            for sc_n in affordable_sc:
                if len(mix_added) >= needed:
                    break
                ok_l, ck_l, lg_l = _limit_ok(sc_n, ws_ids, used_limited, used_groups, d_l, d_g)
                if not ok_l:
                    continue
                if slot_cap_div is not None:
                    probe_it = copy.copy(it)
                    probe_it.augments = [sc_n]
                    unit_div = float(econ.estimate_socketables_cost_div({sl: probe_it}, tier=tier))
                    if spent + unit_div > float(slot_cap_div) + 1e-6:
                        continue
                    spent += unit_div
                mix_added.append(sc_n)
                d_l[ck_l] = d_l.get(ck_l, 0) + 1
                if lg_l:
                    d_g[lg_l] = d_g.get(lg_l, 0) + 1
            if len(mix_added) == needed:
                _push_fill(mix_added)
        elif bdef.item_class in im.WEAPON_CLASSES:
            w_singles = (
                "Perfect Iron Rune",
                "Greater Iron Rune",
                "Perfect Adept Rune",
                "Greater Glacial Rune (Weapon)",
            )
            for rn in w_singles:
                _push_fill((rn,) * needed)
            if needed >= 2:
                pair_tail = ("Greater Glacial Rune (Weapon)",) * (needed - 2)
                _push_fill((_SAQ, _FEN, *pair_tail))
                _push_fill((_FEN, _SAQ, *pair_tail))
            else:
                _push_fill((_SAQ,))
                _push_fill((_FEN,))
            fb_w = _rune_fallback_candidates(bdef.item_class, stage=stage, tri_ele=tri_ele)
            for rn in fb_w:
                _push_fill((rn,) * needed)
            if needed >= 2:
                fb_fill: list[str] = []
                d_l = {}
                d_g = {}
                for rn in fb_w:
                    if len(fb_fill) >= needed:
                        break
                    if not _legal_aug_for_item(rn, it, bdef, only_sc, only_ru, extra_slots):
                        continue
                    ok_l, ck_l, lg_l = _limit_ok(rn, ws_ids, used_limited, used_groups, d_l, d_g)
                    if not ok_l:
                        continue
                    fb_fill.append(rn)
                    d_l[ck_l] = d_l.get(ck_l, 0) + 1
                    if lg_l:
                        d_g[lg_l] = d_g.get(lg_l, 0) + 1
                if len(fb_fill) == needed:
                    _push_fill(fb_fill)
        else:
            no_base_armour_def = bdef.base_armour == 0 and (bdef.base_evasion > 0 or bdef.base_es > 0)
            a_singles = (
                "Perfect Body Rune (Armour)",
                "Perfect Iron Rune (Armour)",
                _PES,
                "Greater Storm Rune (Armour)",
                "Greater Desert Rune (Armour)",
                "Greater Glacial Rune (Armour)",
                "Soul Core of Tacati (Armour)",
            )
            for rn in a_singles:
                _push_fill((rn,) * needed)
            fb_a = _rune_fallback_candidates(
                bdef.item_class,
                stage=stage,
                ci_es_mode=ci_es_mode,
                has_armour=(not no_base_armour_def),
            )
            for rn in fb_a:
                _push_fill((rn,) * needed)
            if needed >= 2:
                fb_fill = []
                d_l = {}
                d_g = {}
                for rn in (*a_singles, *fb_a):
                    if len(fb_fill) >= needed:
                        break
                    if not _legal_aug_for_item(rn, it, bdef, only_sc, only_ru, extra_slots):
                        continue
                    ok_l, ck_l, lg_l = _limit_ok(rn, ws_ids, used_limited, used_groups, d_l, d_g)
                    if not ok_l:
                        continue
                    fb_fill.append(rn)
                    d_l[ck_l] = d_l.get(ck_l, 0) + 1
                    if lg_l:
                        d_g[lg_l] = d_g.get(lg_l, 0) + 1
                if len(fb_fill) == needed:
                    _push_fill(fb_fill)

        best_slot_key: tuple[int, int, float] | None = None
        best_slot_st: sim.BuildState | None = None
        best_slot_res: sim.SimResult | None = None
        for cand_augs in cand_fills:
            c_it = copy.copy(it)
            c_it.augments = list(cand_augs)
            try:
                cat.finalize_unified_item(c_it)
            except (KeyError, ValueError, RuntimeError, TypeError):
                continue
            cand_st = copy.copy(cur_st)
            cand_st.items = {**cur_st.items, sl: c_it}
            if not _whole_build_cost_within_budget(cand_st, stage)[0]:
                continue
            if respec_ok_fn is not None and not respec_ok_fn(cand_st):
                continue
            try:
                r_c = sim.evaluate_build_state(cand_st)
            except (KeyError, ValueError, RuntimeError, TypeError):
                continue
            if not (r_c.legal or not cur_res.legal):
                continue
            key_c = (1 if r_c.legal else 0, -len(r_c.violations), float(r_c.objective))
            if best_slot_key is None or key_c > best_slot_key:
                best_slot_key = key_c
                best_slot_st = cand_st
                best_slot_res = r_c

        if best_slot_st is not None and best_slot_res is not None:
            accept = False
            if best_slot_res.legal and not cur_res.legal:
                accept = True
            elif best_slot_res.legal and cur_res.legal:
                accept = best_slot_res.objective >= cur_res.objective - 1e-6
            elif not cur_res.legal:
                accept = len(best_slot_res.violations) <= len(cur_res.violations) and (
                    len(best_slot_res.violations) < len(cur_res.violations)
                    or best_slot_res.objective >= cur_res.objective - 1e-6
                )
            if accept:
                cur_st, cur_res = best_slot_st, best_slot_res
                changed_any = True

    return cur_st, cur_res, changed_any


_MAGEBLOOD_POST_SWEEP_COMBOS: tuple[tuple[str, ...], ...] = (
    ("Diamond", "Diamond", "Silver", "Bismuth"),
    ("Diamond", "Diamond", "Sulphur", "Bismuth"),
    ("Diamond", "Diamond", "Silver", "Sulphur"),
    ("Diamond", "Diamond", "Diamond", "Silver"),
    ("Diamond", "Diamond", "Gold", "Bismuth"),
    ("Diamond", "Diamond", "Quicksilver", "Bismuth"),
)


def _sweep_mageblood_legacies(
    state: sim.BuildState,
    res: sim.SimResult,
    config: OptimizerConfig,
    *,
    chosen_arch: str = "ev_es",
    prev_result: UnifiedStageResult | None = None,
    min_fun: int = 0,
    combos: Sequence[tuple[str, ...]] = _MAGEBLOOD_POST_SWEEP_COMBOS,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Post-res / post-tree offensive Mageblood legacy sweep across the 6 Pareto variants in Chase."""
    stage = state.stage
    if stage.tier != "chase":
        return state, res
    belt = state.items.get("Belt1")
    if belt is None or belt.name != "Mageblood":
        return state, res
    cur_st, cur_res = state, res
    prev_st = prev_result.state if prev_result is not None else None
    lock_prev = bool(prev_result and stage.max_respec_from_prev == 0)
    prev_tm = prev_st.travel_map if prev_st is not None else None
    for legs in combos:
        try:
            mb_it = _build_unified_mageblood("chase", slot="Belt1", legacies=legs)
        except (KeyError, ValueError, RuntimeError, TypeError):
            continue
        if cur_st.items.get("Belt1") == mb_it:
            continue
        cand = copy.copy(cur_st)
        cand.items = {**cur_st.items, "Belt1": mb_it}
        if not _whole_build_cost_within_budget(cand, stage)[0]:
            continue
        try:
            rc = sim.evaluate_build_state(cand)
            if not rc.legal and stage.require_ele_res_cap:
                cand_rep = _repair_late_resistances(cand, chosen_arch)
                cand_rep.travel_map = _plan_travel_map_for_state(
                    cand_rep,
                    prev_travel_map=prev_tm,
                    lock_prev_travel=lock_prev,
                    max_travel_flips=_remaining_travel_flips(prev_result, cand_rep),
                    attr_safety_margin=config.attr_safety_margin,
                )
                rc_rep = sim.evaluate_build_state(cand_rep)
                if rc_rep.legal or len(rc_rep.violations) < len(rc.violations):
                    cand, rc = cand_rep, rc_rep
        except (KeyError, ValueError, RuntimeError, TypeError):
            continue
        if (
            prev_st is not None
            and stage.max_respec_from_prev is not None
            and _total_stage_respec(prev_st, cand) > int(stage.max_respec_from_prev)
        ):
            continue
        if not _whole_build_cost_within_budget(cand, stage)[0]:
            continue
        if cur_res.legal and not rc.legal:
            continue
        if _is_strictly_better(rc, cur_res, tol=1e-6, min_fun=min_fun):
            cur_st, cur_res = cand, rc
    return cur_st, cur_res


def optimize_stage(
    spec: BuildSpec,
    stage: StageSpec,
    *,
    prev_result: UnifiedStageResult | None = None,
    config: OptimizerConfig | None = None,
    target_spine_nodes: frozenset[str] = frozenset(),
    target_spine_bridges: frozenset[str] = frozenset(),
) -> UnifiedStageResult:
    """Globally optimize a single ``StageSpec`` for any ``BuildSpec`` via fixed-point coordinate search."""
    cfg, t0 = config or OptimizerConfig.full(), time.perf_counter()
    eff_budget_s = cfg.stage_time_budget_s
    if eff_budget_s is not None and stage.is_campaign:
        eff_budget_s = min(float(eff_budget_s), 28.0)
    if cfg.mode == "full" and stage.tier in ("late", "chase") and eff_budget_s is not None:
        eff_budget_s = max(float(eff_budget_s), 320.0 if stage.tier == "chase" else 220.0)
    deadline = (t0 + eff_budget_s) if eff_budget_s is not None else None
    outer_dl = (t0 + eff_budget_s * 0.65) if eff_budget_s is not None else None

    def _dl_frac(base: float | None, f: float) -> float | None:
        if base is None:
            return None
        now = time.perf_counter()
        if now >= base:
            return base
        return now + (base - now) * f

    dl = _dl_frac

    # 1. Upgraded carry-forward candidate #0 + fresh stage seed
    carry_dl = min(t0 + 12.0, t0 + eff_budget_s * 0.08) if eff_budget_s is not None else None
    carry_best = _build_carry_forward_state(prev_result, stage, cfg, deadline=carry_dl) if prev_result else None
    state, graph, node_stats, chosen_arch = _make_seed_state(spec, stage, prev_result, cfg)
    _warmup_fork_caches(spec, stage, state)
    gear_pool: list[tuple[sim.BuildState, sim.SimResult, str]] = []
    prev_skills = prev_result.state.skills if prev_result else ()
    locked_prev_nodes: frozenset[str] = (
        frozenset(prev_result.state.shared_nodes)
        | frozenset(prev_result.state.ws1_nodes)
        | frozenset(prev_result.state.ws2_nodes)
        if (prev_result is not None and stage.max_respec_from_prev == 0)
        else frozenset()
    )
    last_outer_sig: tuple[Any, ...] | None = None
    last_sweep_key: dict[str, tuple[Any, ...]] = {}
    min_fun_stage = int(getattr(stage, "min_fun_criteria", 0) or 0)

    # Monotonic best-legal tracker: ensures extra rounds/time or late steps NEVER regress a legal optimum.
    best_legal_rec: tuple[sim.BuildState, sim.SimResult, str, tg.TreeGraph, dict[str, dict[str, float]]] | None = None

    def _respec_exceeded(st_x: sim.BuildState) -> bool:
        return bool(
            prev_result is not None
            and stage.max_respec_from_prev is not None
            and _total_stage_respec(prev_result.state, st_x) > int(stage.max_respec_from_prev)
        )

    def _record_best_legal(
        st_c: sim.BuildState,
        res_c: sim.SimResult | None,
        arch_c: str,
        g_c: tg.TreeGraph,
        ns_c: dict[str, dict[str, float]],
    ) -> sim.SimResult:
        nonlocal best_legal_rec
        r_c = res_c if res_c is not None else sim.evaluate_build_state(st_c)
        if not r_c.legal:
            return r_c
        if _respec_exceeded(st_c):
            return r_c
        if not _whole_build_cost_within_budget(st_c, stage)[0]:
            return r_c
        if best_legal_rec is None or _is_strictly_better(r_c, best_legal_rec[1], tol=1e-7, min_fun=min_fun_stage):
            best_legal_rec = (copy.copy(st_c), r_c, arch_c, g_c, ns_c)
        return r_c

    if carry_best is not None:
        _record_best_legal(carry_best[0], carry_best[1], chosen_arch, graph, node_stats)

    def _sweep_sig(st_s: sim.BuildState, *extra: Any) -> tuple[Any, ...]:
        return (
            _state_content_key(st_s),
            tuple(sorted((str(k), str(v)) for k, v in st_s.travel_map.items())),
            *extra,
        )

    def _run_restore_gems(st_in: sim.BuildState, res_in: sim.SimResult | None) -> tuple[sim.BuildState, sim.SimResult]:
        base_r = res_in if res_in is not None else sim.evaluate_build_state(st_in)
        sw_k = _sweep_sig(st_in, min_fun_stage, cfg.attr_safety_margin, bool(prev_result))
        if last_sweep_key.get("restore_gem_levels") == sw_k:
            return st_in, base_r
        out_st, out_r = _restore_gem_levels(
            st_in,
            base_r,
            min_fun=min_fun_stage,
            prev_result=prev_result,
            attr_safety_margin=cfg.attr_safety_margin,
        )
        last_sweep_key["restore_gem_levels"] = _sweep_sig(
            out_st, min_fun_stage, cfg.attr_safety_margin, bool(prev_result)
        )
        return out_st, out_r

    # 2. Outer coordinate ascent: Ascendancy -> Skills -> Spirit -> Gear Beam -> Passive Tree/WS -> Jewels & Anoint
    for outer_i in range(max(1, cfg.outer_rounds)):
        _force_second_chase_round = cfg.mode == "full" and stage.tier == "chase" and outer_i == 1
        if outer_dl is not None and outer_i > 0 and not _force_second_chase_round and time.perf_counter() >= outer_dl:
            break
        if outer_i > 0 and last_outer_sig is not None and _state_content_key(state) == last_outer_sig:
            break
        round_start_sig = _state_content_key(state)
        _round_dl = (
            max(outer_dl, time.perf_counter() + 45.0)
            if (_force_second_chase_round and outer_dl is not None)
            else outer_dl
        )
        cur_r: sim.SimResult | None = None
        if not state.skills and stage.asc_pts > 0:
            state, cur_r = _optimize_active_skills(state, cfg, prev_skills=prev_skills, locked_nodes=locked_prev_nodes)
        state, cur_r = _optimize_ascendancy(
            state,
            cfg,
            prev_result=prev_result,
            deadline=(min(_round_dl, time.perf_counter() + 10.0) if _round_dl is not None else None),
        )
        state, cur_r = _run_restore_gems(state, cur_r)
        if not state.skills or cfg.mode == "full" or stage.asc_pts > 0:
            state, cur_r = _optimize_active_skills(state, cfg, prev_skills=prev_skills, locked_nodes=locked_prev_nodes)
        sp_k = _sweep_sig(state, cfg.mode)
        if last_sweep_key.get("spirit") != sp_k:
            state, cur_r = _optimize_spirit_and_persistent_supports(state, cfg)
            last_sweep_key["spirit"] = _sweep_sig(state, cfg.mode)
        ptm = prev_result.state.travel_map if prev_result else None
        want_pool = bool(stage.min_pob_ehp > 0.0 or float(getattr(stage, "target_pob_ehp", None) or 0.0) > 0.0)
        if outer_i == 0 and stage.tier in ("late", "chase") and _round_dl is not None:
            now_g = time.perf_counter()
            _g_cap = 60.0 if stage.tier == "chase" else 42.0
            gear_dl = min(_round_dl - 26.0, now_g + _g_cap) if (_round_dl - now_g) > 30.0 else dl(_round_dl, 0.40)
        else:
            gear_dl = dl(_round_dl, 0.40)
        g_out = _optimize_gear_beam(
            state, cfg, prev_travel_map=ptm, deadline=gear_dl, return_pool=want_pool, prev_result=prev_result
        )
        if len(g_out) == 4:
            state, cur_r, chosen_arch, gear_pool = g_out  # type: ignore[misc]
        else:
            state, cur_r, chosen_arch = g_out  # type: ignore[misc]
        if any(
            it_u.rarity == "Unique" and int(it_u.computed_global.get("socket_count", 0) or 0) > len(it_u.augments)
            for it_u in state.items.values()
        ):
            _fi_items = dict(state.items)
            _w1_fi = _fi_items.get("Weapon1")
            _ws_fi = (
                "tri_ele_crit"
                if (
                    _w1_fi is not None
                    and float(_w1_fi.computed_local.get("edps", 0.0) or 0.0)
                    > float(_w1_fi.computed_local.get("pdps", 0.0) or 0.0)
                )
                else "phys_crit"
            )
            _apply_stage_runes(
                _fi_items,
                stage,
                spec,
                archetype=chosen_arch,
                rune_profile="balanced",
                weapon_style=_ws_fi,
                ci_es_mode=(sim.KS_CHAOS_INOCULATION in set(state.shared_nodes)),
            )
            if _fi_items != state.items:
                state = copy.copy(state)
                state.items = _fi_items
                cur_r = sim.evaluate_build_state(state)
        state, cur_r = _run_restore_gems(state, cur_r)
        dp_cfg = (
            cfg
            if outer_i == 0
            else replace(
                cfg,
                dp_iters=max(1, cfg.dp_iters - 1),
                dp_max_real_evals=max(16, cfg.dp_max_real_evals // 2),
            )
        )
        prev_sock_set = {n for n in state.shared_nodes if graph.eff_nodes.get(n, {}).get("isJewelSocket")}
        if outer_i == 0 and cfg.mode == "full" and stage.tier in ("late", "chase") and outer_dl is not None:
            now_t = time.perf_counter()
            if now_t < outer_dl - 8.0:
                tree_dl = min(outer_dl, now_t + 30.0)
            elif deadline is not None and deadline - now_t > 30.0:
                tree_dl = min(deadline - 25.0, now_t + 24.0)
            else:
                tree_dl = dl(outer_dl, 0.50)
        else:
            tree_dl = dl(outer_dl, 0.50)
        state, cur_r, graph, node_stats = _optimize_passive_tree(
            state,
            dp_cfg,
            prev_result=prev_result,
            deadline=tree_dl,
            do_local_polish=False,
            target_spine_nodes=target_spine_nodes,
            target_spine_bridges=target_spine_bridges,
        )
        new_sock_set = {n for n in state.shared_nodes if graph.eff_nodes.get(n, {}).get("isJewelSocket")}
        sockets_changed = new_sock_set != prev_sock_set
        state, cur_r = _run_restore_gems(state, cur_r)
        if (
            outer_i == 0
            and cfg.mode == "full"
            and stage.tier in ("late", "chase")
            and len(spec.allowed_ascendancies) > 1
            and stage.max_respec_from_prev is None
            and (outer_dl is None or time.perf_counter() < outer_dl)
        ):
            state, cur_r = _optimize_ascendancy(
                state,
                cfg,
                prev_result=prev_result,
                deadline=(min(outer_dl, time.perf_counter() + 18.0) if outer_dl is not None else None),
            )
            state, cur_r = _run_restore_gems(state, cur_r)
        if (
            (sockets_changed and (deadline is None or time.perf_counter() < deadline - 10.0))
            or outer_dl is None
            or time.perf_counter() < outer_dl
        ):
            jw_k = _sweep_sig(state, cfg.mode)
            if last_sweep_key.get("jewels") != jw_k:
                state, cur_r = _optimize_jewels(state, cfg)
                last_sweep_key["jewels"] = _sweep_sig(state, cfg.mode)
        if (
            (sockets_changed and (deadline is None or time.perf_counter() < deadline - 10.0))
            or outer_dl is None
            or time.perf_counter() < outer_dl
        ):
            an_k = _sweep_sig(state, cfg.mode)
            if last_sweep_key.get("anoint") != an_k:
                state, cur_r = _optimize_anoint(state, cfg, node_stats)
                last_sweep_key["anoint"] = _sweep_sig(state, cfg.mode)
        if outer_dl is None or time.perf_counter() < outer_dl:
            cc_k = _sweep_sig(state, min_fun_stage, cfg.attr_safety_margin, bool(prev_result))
            if last_sweep_key.get("campaign_choices") != cc_k:
                state, cur_r = _optimize_campaign_choices(
                    state,
                    cur_r if cur_r is not None else sim.evaluate_build_state(state),
                    prev_result=prev_result,
                    attr_safety_margin=cfg.attr_safety_margin,
                    min_fun=min_fun_stage,
                )
                last_sweep_key["campaign_choices"] = _sweep_sig(
                    state, min_fun_stage, cfg.attr_safety_margin, bool(prev_result)
                )
        if cfg.mode == "full" and outer_i == 0 and (outer_dl is None or time.perf_counter() < outer_dl):
            state, cur_r = _optimize_active_skills(state, cfg, prev_skills=prev_skills, locked_nodes=locked_prev_nodes)
        if cfg.mode == "full" and (outer_dl is None or time.perf_counter() < outer_dl):
            sp_k = _sweep_sig(state, cfg.mode)
            if last_sweep_key.get("spirit") != sp_k:
                state, cur_r = _optimize_spirit_and_persistent_supports(state, cfg)
                last_sweep_key["spirit"] = _sweep_sig(state, cfg.mode)
        if cfg.mode == "full" and (outer_dl is None or time.perf_counter() < outer_dl):
            sec_k = _sweep_sig(state, cfg.mode)
            if last_sweep_key.get("secondary_sups") != sec_k:
                state, cur_r = _optimize_secondary_skill_supports(state, cfg)
                state, cur_r = _rebalance_lineage_supports(state, cur_r, cfg)
                last_sweep_key["secondary_sups"] = _sweep_sig(state, cfg.mode)
        if stage.require_ele_res_cap:
            rep_st = _repair_late_resistances(state, chosen_arch)
            if rep_st is not state:
                state, cur_r = rep_st, None
        # If the gear beam found a high-DPS/EHP temporary-attr/mana candidate that only needed post-gear
        # ascendancy/tree to legalize, give the top one a fair post-gear tree+ascendancy pass!
        if (
            cfg.mode == "full"
            and outer_i == 0
            and stage.tier in ("late", "chase")
            and gear_pool
            and (outer_dl is None or time.perf_counter() < outer_dl)
        ):
            cur_step2_res = sim.evaluate_build_state(state)
            temp_cands = [
                (gs_st, gs_arch)
                for gs_st, gs_res, gs_arch in gear_pool
                if (not gs_res.legal)
                and gs_res.violations
                and all(("attributes (" in v or "mana unsustainable" in v) for v in gs_res.violations)
            ]
            if temp_cands:
                tc_st, tc_arch = temp_cands[0]
                tc_st, _ = _optimize_ascendancy(tc_st, cfg, prev_result=prev_result, deadline=dl(outer_dl, 0.25))
                tc_st, tc_res, tc_g, tc_ns = _optimize_passive_tree(
                    tc_st,
                    replace(
                        cfg,
                        dp_iters=max(1, cfg.dp_iters - 1),
                        dp_max_real_evals=max(16, cfg.dp_max_real_evals // 2),
                    ),
                    prev_result=prev_result,
                    deadline=dl(outer_dl, 0.50),
                    do_local_polish=False,
                )
                tc_st, tc_res = _restore_gem_levels(
                    tc_st,
                    tc_res,
                    min_fun=min_fun_stage,
                    prev_result=prev_result,
                    attr_safety_margin=cfg.attr_safety_margin,
                )
                if tc_res.legal and _is_strictly_better(tc_res, cur_step2_res, tol=0.0, min_fun=min_fun_stage):
                    state, graph, node_stats, chosen_arch = tc_st, tc_g, tc_ns, tc_arch
                    cur_r = tc_res
        cur_r = _record_best_legal(state, cur_r, chosen_arch, graph, node_stats)
        if best_legal_rec is not None and (
            not cur_r.legal
            or _respec_exceeded(state)
            or _is_strictly_better(best_legal_rec[1], cur_r, tol=1e-6, min_fun=min_fun_stage)
        ):
            state, cur_r, chosen_arch, graph, node_stats = best_legal_rec
        last_outer_sig = round_start_sig if _state_content_key(state) == round_start_sig else None

    # 2b. Late/Chase Chaos Inoculation (pure-ES) candidate evaluation (skipped when too far without ES archetype)
    _allowed_clr_2c = tuple(getattr(stage, "allowed_clear_skills", ()) or ())
    _step_2c_may_run = bool(
        cfg.mode == "full"
        and stage.char_lv >= 54
        and "Infernal Step" in _allowed_clr_2c
        and len(_allowed_clr_2c) >= 2
        and any(u.name == "Oro's Sacrifice" for u in cat.legal_uniques_for_stage("Weapon1", stage, spec))
    )
    ci_budget_ok = deadline is None or stage.tier == "late" or (deadline - time.perf_counter()) > 22.0
    _prev_had_ci = prev_result is not None and sim.KS_CHAOS_INOCULATION in {
        str(n) for n in prev_result.state.shared_nodes
    }
    ci_hops = _shortest_path_hops(graph, spec.tree_root, sim.KS_CHAOS_INOCULATION)
    ci_es_arch = ("es" in spec.default_armour_archetypes) or ("ev_es" in spec.default_armour_archetypes)
    if (
        cfg.mode == "full"
        and stage.tier in ("late", "chase")
        and sim.KS_CHAOS_INOCULATION in graph.eff_nodes
        and sim.KS_CHAOS_INOCULATION not in set(state.shared_nodes)
        and ci_budget_ok
        and ((ci_hops is not None and ci_hops <= 24) or ci_es_arch or _prev_had_ci)
    ):
        # Partition remaining budget cleanly before Step 2c / polish so Step 2b never starves them.
        if deadline is not None:
            ci_dl_cap = (
                max(deadline - 18.0, time.perf_counter() + 40.0)
                if stage.tier == "late"
                else deadline - (24.0 if _step_2c_may_run else 18.0)
            )
            _ci_frac = 0.78 if _step_2c_may_run else 0.86
            ci_dl = (
                max(ci_dl_cap, t0 + float(eff_budget_s) * _ci_frac)
                if (stage.tier == "late" and eff_budget_s is not None)
                else (min(ci_dl_cap, t0 + float(eff_budget_s) * _ci_frac) if eff_budget_s is not None else ci_dl_cap)
            )
        else:
            ci_dl = None
        seed_dl: float | None = ci_dl

        def _ci_sub_dl(frac: float, _min_s: float = 0.0) -> float | None:
            if seed_dl is None:
                return None
            now = time.perf_counter()
            if now >= seed_dl:
                return seed_dl
            return now + (seed_dl - now) * frac

        cur_res_pre = sim.evaluate_build_state(state)
        base_for_ci = (
            carry_best[0]
            if (
                carry_best is not None
                and _is_strictly_better(carry_best[1], cur_res_pre, tol=0.0, min_fun=min_fun_stage)
            )
            else state
        )
        w1_ci = base_for_ci.items.get("Weapon1")
        wb_ci = (
            w1_ci.base_name
            if (w1_ci is not None and w1_ci.rarity == "Rare")
            else cat.legal_weapon_bases(spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv), stage=stage)[
                0
            ].base_name
        )
        _ue_2b = _load_uniques_engine()
        _e2c_matches = _find_legal_uniques_by_stat(
            "Ring2", stage, spec, "ele_to_chaos_100", 1.0, ue=_ue_2b, max_variants=2
        )
        _osin_name = _e2c_matches[0][0] if _e2c_matches else None
        _mb_matches = (
            _find_legal_uniques_by_stat("Belt1", stage, spec, "mageblood_charm_slots", 1.0, ue=_ue_2b, max_variants=2)
            if stage.tier == "chase"
            else []
        )
        _mb_name = _mb_matches[0][0] if _mb_matches else None
        has_osin_legal = _osin_name is not None
        tri_u_ov: dict[str, str] = {}
        if _osin_name is not None:
            tri_u_ov["Ring2"] = _osin_name
        if _mb_name is not None:
            tri_u_ov["Belt1"] = _mb_name
        phys_u_ov: dict[str, str] = {"Belt1": _mb_name} if _mb_name is not None else {}
        ci_style_seeds: list[tuple[str, dict[str, str]]] = (
            [("tri_ele_crit", tri_u_ov), ("phys_crit", phys_u_ov)]
            if has_osin_legal
            else [("phys_crit", phys_u_ov), ("tri_ele_crit", tri_u_ov)]
        )

        best_ci_tuple: (
            tuple[sim.BuildState, sim.SimResult, tg.TreeGraph, dict[str, dict[str, float]], str, list[Any]] | None
        ) = None
        for idx_ci, (ci_wstyle, ci_u_ov) in enumerate(ci_style_seeds):
            if ci_dl is not None and time.perf_counter() >= ci_dl:
                break
            rem_seeds = max(1, len(ci_style_seeds) - idx_ci)
            seed_dl = (
                (time.perf_counter() + max(0.5, (ci_dl - time.perf_counter()) / rem_seeds))
                if ci_dl is not None
                else None
            )
            ci_seed = copy.copy(base_for_ci)
            ci_seed.disconnected_nodes = ()
            ci_seed.ws1_nodes = ()
            ci_seed.ws2_nodes = ()
            ci_seed.ws3_nodes = ()
            ci_seed.jewels = {}
            if prev_result is not None and prev_result.state.stage.tier == "late" and stage.tier == "chase":
                ci_seed.campaign_choices = replace(
                    ci_seed.campaign_choices,
                    goddess_of_justice="mana_flask",
                )
            else:
                ci_seed.campaign_choices = replace(
                    ci_seed.campaign_choices,
                    goddess_of_justice="mana_flask",
                    venom_draught="clarity",
                )
            _ci_anoint_node = (
                None if str(base_for_ci.anoint_node or "") in _CI_INCOMPATIBLE_NODES else base_for_ci.anoint_node
            )
            _ci_anoint_name = (
                base_for_ci.items["Amulet1"].anoint_name
                if (_ci_anoint_node is not None and "Amulet1" in base_for_ci.items)
                else None
            )
            ci_seed.anoint_node = _ci_anoint_node
            try:
                _wb_ci_is_1h = cat.get_base_def(wb_ci).item_class not in _TWO_HAND_CLASSES
            except KeyError:
                _wb_ci_is_1h = False
            ci_seed.items = _assemble_stage_items(
                spec,
                stage,
                archetype="ev_es",
                weapon_base=wb_ci,
                dual_wield=(
                    True
                    if (ci_wstyle == "tri_ele_crit" and spec.dual_wield_allowed and _wb_ci_is_1h)
                    else _is_dw_equipped(base_for_ci.items)
                ),
                unique_overrides=ci_u_ov,
                anoint_node=_ci_anoint_node,
                anoint_name=_ci_anoint_name,
                weapon_style=ci_wstyle,
                ci_es_mode=True,
            )
            ci_st, _, ci_g, ci_ns = _optimize_passive_tree(
                ci_seed,
                cfg,
                prev_result=prev_result,
                deadline=_ci_sub_dl(0.25, 20.0),
                extra_required_nodes=(sim.KS_CHAOS_INOCULATION,),
                do_local_polish=False,
            )
            _is_ci_osin_seed = (
                ci_wstyle == "tri_ele_crit" and _osin_name is not None and ci_u_ov.get("Ring2") == _osin_name
            )
            if _is_ci_osin_seed:
                ci_st, _ = _optimize_ascendancy(ci_st, cfg, prev_result=prev_result, deadline=_ci_sub_dl(0.15, 10.0))
                ci_st, _ = _optimize_spirit_and_persistent_supports(ci_st, cfg)
                if float(getattr(stage, "min_item_rarity", 0.0) or 0.0) > 0.0:
                    ci_st, _ = _repair_item_rarity(
                        ci_st,
                        sim.evaluate_build_state(ci_st),
                        cfg,
                        prev_travel_map=prev_result.state.travel_map if prev_result else None,
                        prev_result=prev_result,
                        pinned_slots=frozenset(ci_u_ov.keys()),
                    )
            ci_g_out = _optimize_gear_beam(
                ci_st,
                replace(cfg, beam_rounds=2),
                prev_travel_map=prev_result.state.travel_map if prev_result else None,
                deadline=_ci_sub_dl(0.35, 25.0),
                return_pool=True,
                prev_result=prev_result,
                pinned_slots=(frozenset({"Ring2"}) if _is_ci_osin_seed else frozenset()),
            )
            if len(ci_g_out) == 4:
                ci_st, _, ci_arch, ci_pool = ci_g_out  # type: ignore[misc]
            else:
                ci_st, _, ci_arch, ci_pool = (*ci_g_out, [])  # type: ignore[misc]
            # Evaluate top-2 diverse high-DPS/EHP temporary-attr/mana candidates from ci_pool through ascendancy + tree!
            ci_candidates: list[tuple[sim.BuildState, str]] = [(ci_st, ci_arch)]
            seen_ci_div: set[tuple[str, tuple[tuple[str, str], ...]]] = {
                (
                    ci_arch,
                    tuple(sorted((sl, it.name) for sl, it in ci_st.items.items() if it.rarity == "Unique")),
                )
            }
            added_ci_temp = 0
            for gp_st, gp_res, gp_arch in ci_pool:
                if added_ci_temp >= 2:
                    break
                if (
                    (not gp_res.legal)
                    and gp_res.violations
                    and all(("attributes (" in v or "mana unsustainable" in v) for v in gp_res.violations)
                ):
                    div_key = (
                        gp_arch,
                        tuple(sorted((sl, it.name) for sl, it in gp_st.items.items() if it.rarity == "Unique")),
                    )
                    if div_key in seen_ci_div:
                        continue
                    seen_ci_div.add(div_key)
                    ci_candidates.append((gp_st, gp_arch))
                    added_ci_temp += 1
            best_branch: tuple[sim.BuildState, sim.SimResult, tg.TreeGraph, dict[str, dict[str, float]], str] | None = (
                None
            )
            for cand_ci_st, cand_ci_arch in ci_candidates:
                cand_ci_st, _ = _optimize_ascendancy(
                    cand_ci_st, cfg, prev_result=prev_result, deadline=_ci_sub_dl(0.15, 10.0)
                )
                cand_ci_st, _ = _restore_gem_levels(
                    cand_ci_st,
                    sim.evaluate_build_state(cand_ci_st),
                    min_fun=min_fun_stage,
                    prev_result=prev_result,
                    attr_safety_margin=cfg.attr_safety_margin,
                )
                if seed_dl is not None and time.perf_counter() >= seed_dl:
                    cand_ci_g, cand_ci_ns = ci_g, ci_ns
                else:
                    cand_ci_st, _, cand_ci_g, cand_ci_ns = _optimize_passive_tree(
                        cand_ci_st,
                        cfg,
                        prev_result=prev_result,
                        deadline=_ci_sub_dl(0.35, 25.0),
                        extra_required_nodes=(sim.KS_CHAOS_INOCULATION,),
                        do_local_polish=False,
                    )
                cand_ci_st, _ = _restore_gem_levels(
                    cand_ci_st,
                    sim.evaluate_build_state(cand_ci_st),
                    min_fun=min_fun_stage,
                    prev_result=prev_result,
                    attr_safety_margin=cfg.attr_safety_margin,
                )
                cand_ci_st, _ = _optimize_active_skills(
                    cand_ci_st, cfg, prev_skills=prev_skills, locked_nodes=locked_prev_nodes
                )
                cand_ci_st, _ = _optimize_jewels(cand_ci_st, cfg)
                cand_ci_st, _ = _optimize_anoint(cand_ci_st, cfg, cand_ci_ns)
                cand_ci_st, _ = _optimize_spirit_and_persistent_supports(cand_ci_st, cfg)
                cand_ci_st, _ = _optimize_secondary_skill_supports(cand_ci_st, cfg)
                if stage.require_ele_res_cap:
                    cand_ci_st = _repair_late_resistances(cand_ci_st, cand_ci_arch)
                cand_ci_st, cand_ci_res = _optimize_campaign_choices(
                    cand_ci_st,
                    sim.evaluate_build_state(cand_ci_st),
                    prev_result=prev_result,
                    attr_safety_margin=cfg.attr_safety_margin,
                    min_fun=min_fun_stage,
                )
                cand_ci_st, cand_ci_res = _restore_gem_levels(
                    cand_ci_st,
                    cand_ci_res,
                    min_fun=min_fun_stage,
                    prev_result=prev_result,
                    attr_safety_margin=cfg.attr_safety_margin,
                )
                if not (cand_ci_res.spirit_ledger.is_legal and cand_ci_res.spirit_ws2.is_legal):
                    cand_ci_st, cand_ci_res = _optimize_spirit_and_persistent_supports(cand_ci_st, cfg)
                if any("attributes (" in v for v in cand_ci_res.violations):
                    cand_ci_st, cand_ci_res = _repair_stage_attributes(cand_ci_st, cand_ci_arch, cfg, prev_result)
                _ci_min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
                if _ci_min_iir > 0.0 and _equip_item_rarity_pct(cand_ci_res) < _ci_min_iir - 1e-6:
                    cand_ci_st, cand_ci_res = _repair_item_rarity(
                        cand_ci_st,
                        cand_ci_res,
                        cfg,
                        prev_travel_map=prev_result.state.travel_map if prev_result else None,
                        prev_result=prev_result,
                    )
                if not _whole_build_cost_within_budget(cand_ci_st, stage)[0]:
                    cand_ci_st, cand_ci_res = _repair_whole_build_budget(
                        cand_ci_st,
                        cand_ci_res,
                        cfg,
                        prev_travel_map=prev_result.state.travel_map if prev_result else None,
                        deadline=seed_dl,
                        prev_result=prev_result,
                    )
                if (
                    not _respec_exceeded(cand_ci_st)
                    and _whole_build_cost_within_budget(cand_ci_st, stage)[0]
                    and (
                        best_branch is None
                        or _is_strictly_better(cand_ci_res, best_branch[1], tol=0.0, min_fun=min_fun_stage)
                    )
                ):
                    best_branch = (cand_ci_st, cand_ci_res, cand_ci_g, cand_ci_ns, cand_ci_arch)
            if best_branch is not None and (
                best_ci_tuple is None
                or _is_strictly_better(best_branch[1], best_ci_tuple[1], tol=0.0, min_fun=min_fun_stage)
            ):
                best_ci_tuple = (*best_branch, ci_pool)

        if best_ci_tuple is not None:
            ci_st, ci_res, ci_g, ci_ns, ci_arch, ci_pool = best_ci_tuple
            _record_best_legal(ci_st, ci_res, ci_arch, ci_g, ci_ns)
            if (
                not _respec_exceeded(ci_st)
                and _whole_build_cost_within_budget(ci_st, stage)[0]
                and _is_strictly_better(ci_res, cur_res_pre, tol=0.0, min_fun=min_fun_stage)
            ):
                state, graph, node_stats, chosen_arch = ci_st, ci_g, ci_ns, ci_arch
                gear_pool = [*ci_pool, *gear_pool][:20]

    # 2c. Coupled Clear-Skill / Item-Granted-Skill Global Search Branch (mirrors Step 2b for CI)
    if _step_2c_may_run and (deadline is None or (deadline - time.perf_counter()) > 20.0):
        oro_dl = (
            min(deadline - 18.0, t0 + float(eff_budget_s) * 0.88)
            if (deadline is not None and eff_budget_s is not None)
            else ((deadline - 18.0) if deadline is not None else None)
        )
        cur_res_2c = sim.evaluate_build_state(state)
        cur_uses_oro = state.items.get("Weapon1") is not None and state.items["Weapon1"].name == "Oro's Sacrifice"
        _clr_r2c, _boss_r2c = _required_stage_weapon_classes(stage)
        _weaps_2c = cat.legal_weapon_bases(spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv), stage=stage)
        _boss_2h_wbs = [w for w in _weaps_2c if w.item_class in (_boss_r2c or _TWO_HAND_CLASSES)] or _weaps_2c
        _alt_2h_base = _boss_2h_wbs[0].base_name if _boss_2h_wbs else None
        oro_seeds: list[tuple[str, sim.BuildState, im.LiteralItem | None]] = []
        if not cur_uses_oro:
            oro_w1 = cat.make_oros_sacrifice(stage.tier, slot="Weapon1")
            # Seed 1: Hybrid WS1 Oro's Sacrifice + WS2 Rare 2H Sword
            if _alt_2h_base is not None:
                s_hyb = copy.copy(state)
                s_hyb.items = dict(state.items)
                s_hyb.items["Weapon1"] = oro_w1
                s_hyb.items.pop("Offhand1", None)
                s_hyb.items["Weapon2"] = _build_stage_rare_item(
                    "Weapon2",
                    _alt_2h_base,
                    stage,
                    chosen_arch,
                    augments=_carry_or_fill_rare_augments("Weapon2", cat.get_base_def(_alt_2h_base), None, stage),
                    weapon_style="phys_crit",
                )
                s_hyb.items.pop("Offhand2", None)
                oro_seeds.append(("oro_hybrid", s_hyb, oro_w1))
            # Seed 2: Shared pure-Fire Oro's Sacrifice on WS1+WS2
            s_sh = copy.copy(state)
            s_sh.items = dict(state.items)
            s_sh.items["Weapon1"] = oro_w1
            s_sh.items.pop("Offhand1", None)
            s_sh.items.pop("Weapon2", None)
            s_sh.items.pop("Offhand2", None)
            oro_seeds.append(("oro_shared", s_sh, oro_w1))
        elif _alt_2h_base is not None:
            # Symmetric basin: Rare 2H Sword + non-Oro allowed clear skill (+ Frenzy engine)
            s_rare = copy.copy(state)
            s_rare.items = dict(state.items)
            s_rare.items["Weapon1"] = _build_stage_rare_item(
                "Weapon1",
                _alt_2h_base,
                stage,
                chosen_arch,
                augments=_carry_or_fill_rare_augments("Weapon1", cat.get_base_def(_alt_2h_base), None, stage),
                weapon_style="phys_crit",
            )
            s_rare.items.pop("Offhand1", None)
            s_rare.items.pop("Weapon2", None)
            s_rare.items.pop("Offhand2", None)
            s_rare.skills = tuple(eq for eq in s_rare.skills if eq.name != "Infernal Step")
            oro_seeds.append(("rare_non_oro", s_rare, None))

        best_2c: (
            tuple[sim.BuildState, sim.SimResult, tg.TreeGraph, dict[str, dict[str, float]], str, list[Any]] | None
        ) = None
        for idx_2c, (_label_2c, b_seed, b_pin_w1) in enumerate(oro_seeds):
            if oro_dl is not None and time.perf_counter() >= oro_dl:
                break
            rem_2c = max(1, len(oro_seeds) - idx_2c)
            b_dl = (
                (time.perf_counter() + max(0.5, (oro_dl - time.perf_counter()) / rem_2c))
                if oro_dl is not None
                else None
            )

            def _b_sub_dl(frac: float, _b_dl: float | None = b_dl) -> float | None:
                if _b_dl is None:
                    return None
                now_b = time.perf_counter()
                return _b_dl if now_b >= _b_dl else now_b + (_b_dl - now_b) * frac

            b_st, _ = _optimize_active_skills(b_seed, cfg, prev_skills=prev_skills, locked_nodes=locked_prev_nodes)
            _excl_w1_2c: frozenset[str] = frozenset({"Oro's Sacrifice"}) if _label_2c == "rare_non_oro" else frozenset()
            b_g_out = _optimize_gear_beam(
                b_st,
                replace(cfg, beam_rounds=1),
                prev_travel_map=prev_result.state.travel_map if prev_result else None,
                deadline=_b_sub_dl(0.45),
                return_pool=True,
                pin_weapon1=b_pin_w1,
                prev_result=prev_result,
                exclude_weapon1_uniques=_excl_w1_2c,
            )
            if len(b_g_out) == 4:
                b_st, _, b_arch, b_pool = b_g_out  # type: ignore[misc]
            else:
                b_st, _, b_arch, b_pool = (*b_g_out, [])  # type: ignore[misc]
            if _label_2c == "rare_non_oro":
                b_pool = [
                    p
                    for p in b_pool
                    if p[0].items.get("Weapon1") is None or p[0].items["Weapon1"].name != "Oro's Sacrifice"
                ]
                if b_st.items.get("Weapon1") is not None and b_st.items["Weapon1"].name == "Oro's Sacrifice":
                    b_st = copy.copy(b_st)
                    b_st.items = {**b_st.items, "Weapon1": b_seed.items["Weapon1"]}
                    b_st.skills = tuple(eq for eq in b_st.skills if eq.name != "Infernal Step")
            b_st, _ = _optimize_ascendancy(b_st, cfg, prev_result=prev_result, deadline=_b_sub_dl(0.15))
            b_st, _, b_g, b_ns = _optimize_passive_tree(
                b_st, cfg, prev_result=prev_result, deadline=_b_sub_dl(0.50), do_local_polish=False
            )
            b_st, _ = _restore_gem_levels(
                b_st,
                sim.evaluate_build_state(b_st),
                min_fun=min_fun_stage,
                prev_result=prev_result,
                attr_safety_margin=cfg.attr_safety_margin,
            )
            b_st, _ = _optimize_active_skills(b_st, cfg, prev_skills=prev_skills, locked_nodes=locked_prev_nodes)
            b_st, _ = _optimize_jewels(b_st, cfg)
            b_st, _ = _optimize_anoint(b_st, cfg, b_ns)
            b_st, _ = _optimize_spirit_and_persistent_supports(b_st, cfg)
            b_st, _ = _optimize_secondary_skill_supports(b_st, cfg)
            if stage.require_ele_res_cap:
                b_st = _repair_late_resistances(b_st, b_arch)
            b_st, b_res = _optimize_campaign_choices(
                b_st,
                sim.evaluate_build_state(b_st),
                prev_result=prev_result,
                attr_safety_margin=cfg.attr_safety_margin,
                min_fun=min_fun_stage,
            )
            b_st, b_res = _restore_gem_levels(
                b_st,
                b_res,
                min_fun=min_fun_stage,
                prev_result=prev_result,
                attr_safety_margin=cfg.attr_safety_margin,
            )
            if any("attributes (" in v for v in b_res.violations):
                b_st, b_res = _repair_stage_attributes(b_st, b_arch, cfg, prev_result)
            _b_min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
            if _b_min_iir > 0.0 and _equip_item_rarity_pct(b_res) < _b_min_iir - 1e-6:
                b_st, b_res = _repair_item_rarity(
                    b_st,
                    b_res,
                    cfg,
                    prev_travel_map=prev_result.state.travel_map if prev_result else None,
                    prev_result=prev_result,
                )
            if stage.min_pob_ehp > 0.0 and b_res.pob_ehp_est < stage.min_pob_ehp - 1e-6:
                b_st, b_res, b_arch = _repair_ehp_floor(
                    b_st, b_res, b_arch, cfg, prev_result=prev_result, deadline=b_dl
                )
            if not _whole_build_cost_within_budget(b_st, stage)[0]:
                b_st, b_res = _repair_whole_build_budget(
                    b_st,
                    b_res,
                    cfg,
                    prev_travel_map=prev_result.state.travel_map if prev_result else None,
                    deadline=b_dl,
                    prev_result=prev_result,
                )
            if (
                not _respec_exceeded(b_st)
                and _whole_build_cost_within_budget(b_st, stage)[0]
                and (best_2c is None or _is_strictly_better(b_res, best_2c[1], tol=0.0, min_fun=min_fun_stage))
            ):
                best_2c = (b_st, b_res, b_g, b_ns, b_arch, b_pool)
        if best_2c is not None:
            o_st, o_res, o_g, o_ns, o_arch, o_pool = best_2c
            _record_best_legal(o_st, o_res, o_arch, o_g, o_ns)
            if (
                not _respec_exceeded(o_st)
                and _whole_build_cost_within_budget(o_st, stage)[0]
                and _is_strictly_better(o_res, cur_res_2c, tol=0.0, min_fun=min_fun_stage)
            ):
                state, graph, node_stats, chosen_arch = o_st, o_g, o_ns, o_arch
                gear_pool = [*o_pool, *gear_pool][:20]

    # 2d. Surrounded Basin Probe (capability-driven Helm1 with surrounded_fewer_enemies >= 4 + adaptation)
    _cur_helm_2d = state.items.get("Helm1")
    _cur_helm_fewer_2d = (
        float((_cur_helm_2d.computed_global or {}).get("surrounded_fewer_enemies", 0.0) or 0.0)
        if _cur_helm_2d is not None
        else 0.0
    )
    _cc_ue_2d = _load_uniques_engine()
    _cc_legal_2d = bool(
        cfg.mode == "full" and stage.tier in ("late", "chase") and _cur_helm_fewer_2d < 4.0 and _cc_ue_2d is not None
    )
    if _cc_legal_2d and (deadline is None or stage.tier == "chase" or (deadline - time.perf_counter()) > 10.0):
        cur_res_2d = sim.evaluate_build_state(state)
        _ok_pre_2d, _tot_pre_2d, _bd_pre_2d = _whole_build_cost_within_budget(state, stage)
        _helm_cur_cost_2d = float(_bd_pre_2d.per_slot_div.get("Helm1", 0.0) or 0.0) if _bd_pre_2d is not None else 0.0
        _cap_2d = getattr(stage, "budget_cap_div", None)
        _rem_bud_2d = (
            max(0.0, float(_cap_2d) - max(0.0, float(_tot_pre_2d) - _helm_cur_cost_2d)) if _cap_2d is not None else None
        )
        _cc_matches_2d = _find_legal_uniques_by_stat(
            "Helm1",
            stage,
            spec,
            "surrounded_fewer_enemies",
            4.0,
            ue=_cc_ue_2d,
            stat_weights={
                "inc_atk_while_surrounded": 0.02,
                "life_flat": 0.005,
                "es_flat": 0.005,
                "item_rarity": 0.005,
                "all_attrs": 0.005,
            },
            remaining_budget_div=_rem_bud_2d,
            max_variants=4,
            include_modeled_bespoke=True,
        )
        _cc_4fewer = [
            (nm_v, it_v, float(price_v), meta_v) for nm_v, vs_v in _cc_matches_2d for it_v, price_v, meta_v in vs_v
        ]
        if _cc_4fewer:
            # Prefer Cultivated -4 in Chase if affordable, else highest surrounded attack damage / lowest cost.
            def _cc_rank(row: tuple[str, im.LiteralItem, float, dict[str, Any]]) -> tuple[int, float, float]:
                _nm_r, it_r, price_r, meta_r = row
                glob_r = it_r.computed_global or {}
                is_cult = int(
                    stage.tier == "chase"
                    and (
                        bool(meta_r.get("is_cultivated"))
                        or "cult" in str(meta_r.get("variant_id", "")).lower()
                        or float(glob_r.get("inc_attack_dmg_surrounded", 0.0) or 0.0) > 0.0
                    )
                )
                return (is_cult, float(glob_r.get("inc_attack_dmg_surrounded", 0.0) or 0.0), -price_r)

            _cc_4fewer.sort(key=_cc_rank, reverse=True)
            _cc_helm_name_2d, _cc_helm_2d, _, _ = _cc_4fewer[0]
            _surr_now = time.perf_counter()
            surr_dl = (
                _surr_now + min(45.0, max(25.0, (deadline - _surr_now) * 0.40))
                if (deadline is not None and stage.tier == "chase")
                else (
                    _surr_now + min(45.0, max(12.0, (deadline - _surr_now) - 6.0))
                    if deadline is not None
                    else (_surr_now + 45.0)
                )
            )

            def _surr_sub_dl(frac: float, _s_dl: float = surr_dl) -> float | None:
                now_s = time.perf_counter()
                return _s_dl if now_s >= _s_dl else now_s + (_s_dl - now_s) * frac

            s_st = copy.copy(state)
            s_st.items = {**state.items, "Helm1": _cc_helm_2d}
            _s_arch = chosen_arch
            _pin_helm_2d = frozenset({"Helm1"})
            s_g, s_ns = graph, node_stats

            # Multi-round coupled tree + Defy II + Amanamu weapon desecration + gear beam co-optimization
            for _cc_rnd in range(2):
                if _cc_rnd > 0 and time.perf_counter() >= surr_dl - 4.0:
                    break
                s_st, _, s_g, s_ns = _optimize_passive_tree(
                    s_st, cfg, prev_result=prev_result, deadline=_surr_sub_dl(0.45), do_local_polish=False
                )
                s_st, _ = _restore_gem_levels(
                    s_st,
                    sim.evaluate_build_state(s_st),
                    min_fun=min_fun_stage,
                    prev_result=prev_result,
                    attr_safety_margin=cfg.attr_safety_margin,
                )
                if _cc_rnd == 0 and time.perf_counter() < surr_dl:
                    s_st, _ = _optimize_active_skills(
                        s_st, cfg, prev_skills=prev_skills, locked_nodes=locked_prev_nodes
                    )
                if time.perf_counter() < surr_dl - 2.0:
                    _s_g_out = _optimize_gear_beam(
                        s_st,
                        replace(cfg, beam_rounds=(2 if _cc_rnd == 0 else 1)),
                        prev_travel_map=prev_result.state.travel_map if prev_result else None,
                        deadline=_surr_sub_dl(0.55),
                        pinned_slots=_pin_helm_2d,
                        prev_result=prev_result,
                    )
                    s_st, _, _s_arch = _s_g_out[0], _s_g_out[1], _s_g_out[2]
                if _cc_rnd == 0 and time.perf_counter() < surr_dl:
                    s_st, _ = _optimize_anoint(s_st, cfg, s_ns)
                    s_st, _ = _optimize_spirit_and_persistent_supports(s_st, cfg)
                    s_st, _ = _optimize_secondary_skill_supports(s_st, cfg)
            if stage.require_ele_res_cap:
                s_st = _repair_late_resistances(s_st, _s_arch)
            s_st, s_res = _optimize_campaign_choices(
                s_st,
                sim.evaluate_build_state(s_st),
                prev_result=prev_result,
                attr_safety_margin=cfg.attr_safety_margin,
                min_fun=min_fun_stage,
            )
            s_st, s_res = _restore_gem_levels(
                s_st,
                s_res,
                min_fun=min_fun_stage,
                prev_result=prev_result,
                attr_safety_margin=cfg.attr_safety_margin,
            )
            if any("attributes (" in v for v in s_res.violations):
                s_st, s_res = _repair_stage_attributes(s_st, _s_arch, cfg, prev_result)
            _s_min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
            if _s_min_iir > 0.0 and _equip_item_rarity_pct(s_res) < _s_min_iir - 1e-6:
                s_st, s_res = _repair_item_rarity(
                    s_st,
                    s_res,
                    cfg,
                    prev_travel_map=prev_result.state.travel_map if prev_result else None,
                    prev_result=prev_result,
                    pinned_slots=_pin_helm_2d,
                )
            if stage.min_pob_ehp > 0.0 and s_res.pob_ehp_est < stage.min_pob_ehp - 1e-6:
                s_st, s_res, _s_arch = _repair_ehp_floor(
                    s_st, s_res, _s_arch, cfg, prev_result=prev_result, deadline=surr_dl
                )
            if not _whole_build_cost_within_budget(s_st, stage)[0]:
                s_st, s_res = _repair_whole_build_budget(
                    s_st,
                    s_res,
                    cfg,
                    prev_travel_map=prev_result.state.travel_map if prev_result else None,
                    deadline=surr_dl,
                    prev_result=prev_result,
                )
            _s_helm_fin = s_st.items.get("Helm1")
            if (
                _s_helm_fin is not None
                and _s_helm_fin.name == _cc_helm_name_2d
                and float((_s_helm_fin.computed_global or {}).get("surrounded_fewer_enemies", 0.0) or 0.0) >= 4.0
                and not _respec_exceeded(s_st)
                and _whole_build_cost_within_budget(s_st, stage)[0]
            ):
                _record_best_legal(s_st, s_res, _s_arch, s_g, s_ns)
                if _is_strictly_better(s_res, cur_res_2d, tol=0.0, min_fun=min_fun_stage):
                    state, graph, node_stats, chosen_arch = s_st, s_g, s_ns, _s_arch

    # 2e. Elemental-to-Chaos Conversion Basin Probe (capability-driven Ring2 with ele_to_chaos_100 >= 1.0)
    _has_e2c_2e = any(
        float((it.computed_global or {}).get("ele_to_chaos_100", 0.0) or 0.0) >= 1.0 for it in state.items.values()
    )
    _ue_2e = _load_uniques_engine()
    if (
        cfg.mode == "full"
        and stage.tier in ("mid", "late", "chase")
        and not _has_e2c_2e
        and _ue_2e is not None
        and (deadline is None or stage.tier in ("late", "chase") or (deadline - time.perf_counter()) > 10.0)
    ):
        cur_res_2e = sim.evaluate_build_state(state)
        _, _tot_pre_2e, _bd_pre_2e = _whole_build_cost_within_budget(state, stage)
        _r2_cost_2e = float(_bd_pre_2e.per_slot_div.get("Ring2", 0.0) or 0.0) if _bd_pre_2e is not None else 0.0
        _cap_2e = getattr(stage, "budget_cap_div", None)
        _rem_bud_2e = (
            max(0.0, float(_cap_2e) - max(0.0, float(_tot_pre_2e) - _r2_cost_2e)) if _cap_2e is not None else None
        )
        _e2c_matches_2e = _find_legal_uniques_by_stat(
            "Ring2",
            stage,
            spec,
            "ele_to_chaos_100",
            1.0,
            ue=_ue_2e,
            remaining_budget_div=_rem_bud_2e,
            max_variants=2,
            include_modeled_bespoke=True,
        )
        _e2c_cands_2e = [(nm_v, it_v, float(price_v)) for nm_v, vs_v in _e2c_matches_2e for it_v, price_v, _ in vs_v]
        if _e2c_cands_2e:
            _e2c_cands_2e.sort(key=lambda r: r[2])
            _e2c_name_2e, _e2c_ring_2e, _ = _e2c_cands_2e[0]
            _now_2e = time.perf_counter()
            e_dl = _now_2e + min(
                45.0,
                max(18.0, (deadline - _now_2e) * 0.40) if deadline is not None else 45.0,
            )

            def _e2c_sub_dl(frac: float, _e_dl: float = e_dl) -> float:
                now_e = time.perf_counter()
                return _e_dl if now_e >= _e_dl else now_e + (_e_dl - now_e) * frac

            e_st = copy.copy(state)
            _e_items_2e = {**state.items, "Ring2": _e2c_ring_2e}
            _w1_2e = state.items.get("Weapon1")
            if (
                (spec.dual_wield_allowed and not _is_dw_equipped(state.items))
                or _w1_2e is None
                or float(_w1_2e.computed_local.get("edps", 0.0) or 0.0)
                <= float(_w1_2e.computed_local.get("pdps", 0.0) or 0.0)
            ):
                _wbs_2e = cat.legal_weapon_bases(
                    spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv), stage=stage
                )
                if _wbs_2e:
                    _dw_2e = bool(spec.dual_wield_allowed and _wbs_2e[0].item_class not in _TWO_HAND_CLASSES)
                    _tri_2e = _assemble_stage_items(
                        spec,
                        stage,
                        archetype=chosen_arch,
                        weapon_base=_wbs_2e[0].base_name,
                        dual_wield=_dw_2e,
                        weapon_style="tri_ele_crit",
                        ci_es_mode=(sim.KS_CHAOS_INOCULATION in set(state.shared_nodes)),
                    )
                    if "Weapon1" in _tri_2e:
                        _e_items_2e["Weapon1"] = _tri_2e["Weapon1"]
                    if _dw_2e and "Offhand1" in _tri_2e:
                        _e_items_2e["Offhand1"] = _tri_2e["Offhand1"]
            e_st.items = _e_items_2e
            _e_arch = chosen_arch
            _pin_r2_2e = frozenset({"Ring2"})
            e_g, e_ns = graph, node_stats
            for _e_rnd in range(2):
                if _e_rnd > 0 and time.perf_counter() >= e_dl - 4.0:
                    break
                if _e_rnd == 0 and stage.asc_pts > 0 and time.perf_counter() < e_dl - 2.0:
                    e_st, _ = _optimize_ascendancy(e_st, cfg, prev_result=prev_result, deadline=_e2c_sub_dl(0.15))
                e_st, _, e_g, e_ns = _optimize_passive_tree(
                    e_st, cfg, prev_result=prev_result, deadline=_e2c_sub_dl(0.45), do_local_polish=False
                )
                e_st, _ = _restore_gem_levels(
                    e_st,
                    sim.evaluate_build_state(e_st),
                    min_fun=min_fun_stage,
                    prev_result=prev_result,
                    attr_safety_margin=cfg.attr_safety_margin,
                )
                if time.perf_counter() < e_dl - 2.0:
                    _e_g_out = _optimize_gear_beam(
                        e_st,
                        replace(cfg, beam_rounds=(2 if _e_rnd == 0 else 1)),
                        prev_travel_map=prev_result.state.travel_map if prev_result else None,
                        deadline=_e2c_sub_dl(0.55),
                        pinned_slots=_pin_r2_2e,
                        prev_result=prev_result,
                    )
                    e_st, _, _e_arch = _e_g_out[0], _e_g_out[1], _e_g_out[2]
                if time.perf_counter() < e_dl - 2.0:
                    e_st, _ = _optimize_active_skills(
                        e_st, cfg, prev_skills=prev_skills, locked_nodes=locked_prev_nodes
                    )
                if _e_rnd == 0 and time.perf_counter() < e_dl - 2.0:
                    e_st, _ = _optimize_jewels(e_st, cfg)
                    e_st, _ = _optimize_anoint(e_st, cfg, e_ns)
                    e_st, _ = _optimize_spirit_and_persistent_supports(e_st, cfg)
                    e_st, _ = _optimize_secondary_skill_supports(e_st, cfg)
            if stage.require_ele_res_cap:
                e_st = _repair_late_resistances(e_st, _e_arch)
            e_st, e_res = _optimize_campaign_choices(
                e_st,
                sim.evaluate_build_state(e_st),
                prev_result=prev_result,
                attr_safety_margin=cfg.attr_safety_margin,
                min_fun=min_fun_stage,
            )
            e_st, e_res = _restore_gem_levels(
                e_st,
                e_res,
                min_fun=min_fun_stage,
                prev_result=prev_result,
                attr_safety_margin=cfg.attr_safety_margin,
            )
            if any("attributes (" in v for v in e_res.violations):
                e_st, e_res = _repair_stage_attributes(e_st, _e_arch, cfg, prev_result)
            _e_min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
            if _e_min_iir > 0.0 and _equip_item_rarity_pct(e_res) < _e_min_iir - 1e-6:
                e_st, e_res = _repair_item_rarity(
                    e_st,
                    e_res,
                    cfg,
                    prev_travel_map=prev_result.state.travel_map if prev_result else None,
                    prev_result=prev_result,
                    pinned_slots=_pin_r2_2e,
                )
            if stage.min_pob_ehp > 0.0 and e_res.pob_ehp_est < stage.min_pob_ehp - 1e-6:
                e_st, e_res, _e_arch = _repair_ehp_floor(
                    e_st, e_res, _e_arch, cfg, prev_result=prev_result, deadline=e_dl
                )
            if not _whole_build_cost_within_budget(e_st, stage)[0]:
                e_st, e_res = _repair_whole_build_budget(
                    e_st,
                    e_res,
                    cfg,
                    prev_travel_map=prev_result.state.travel_map if prev_result else None,
                    deadline=e_dl,
                    prev_result=prev_result,
                )
            _e_r2_fin = e_st.items.get("Ring2")
            if (
                _e_r2_fin is not None
                and _e_r2_fin.name == _e2c_name_2e
                and float((_e_r2_fin.computed_global or {}).get("ele_to_chaos_100", 0.0) or 0.0) >= 1.0
                and not _respec_exceeded(e_st)
                and _whole_build_cost_within_budget(e_st, stage)[0]
            ):
                _record_best_legal(e_st, e_res, _e_arch, e_g, e_ns)
                if _is_strictly_better(e_res, cur_res_2e, tol=0.0, min_fun=min_fun_stage):
                    state, graph, node_stats, chosen_arch = e_st, e_g, e_ns, _e_arch

    # 3. Compare carry_best & run post-sweeps BEFORE the single final polish/certify pass.
    final_res = _record_best_legal(state, sim.evaluate_build_state(state), chosen_arch, graph, node_stats)
    opt_audit: ep.StageOptimalityAudit | None = None
    carry_won = False
    if carry_best is not None:
        cf_st, cf_res = carry_best
        asc_ok = _paid_asc_count(cf_st.asc_nodes) >= stage.asc_pts or not spec.allowed_ascendancies
        cf_eff_budget = _eff_passive_budget(stage, cf_st.asc_nodes, graph)
        pts_ok = (
            len(cf_st.shared_nodes)
            + len(cf_st.disconnected_nodes)
            + max(len(cf_st.ws1_nodes), len(cf_st.ws2_nodes), len(cf_st.ws3_nodes))
            >= cf_eff_budget
        )
        cf_respec_ok = (
            prev_result is None
            or stage.max_respec_from_prev is None
            or _total_stage_respec(prev_result.state, cf_st) <= int(stage.max_respec_from_prev)
        )
        if (
            asc_ok
            and pts_ok
            and cf_respec_ok
            and not (
                dead_ascendancy_node_ids(cf_st.asc_nodes, cf_st.skills, cf_st.items)
                - dead_ascendancy_node_ids(state.asc_nodes, state.skills, state.items)
            )
            and _is_strictly_better(cf_res, final_res, tol=1e-5, min_fun=min_fun_stage)
        ):
            state, final_res, carry_won = cf_st, cf_res, True
            _record_best_legal(state, final_res, chosen_arch, graph, node_stats)
    if (
        carry_won
        and cfg.mode == "full"
        and stage.tier in ("late", "chase")
        and (deadline is None or time.perf_counter() < deadline)
    ):
        # Never let a previous-tier carry_best win Chase/Late unchallenged without testing current-tier gear/uniques!
        ug_st, _, ug_arch = _optimize_gear_beam(
            state,
            replace(cfg, beam_rounds=2),
            prev_travel_map=prev_result.state.travel_map if prev_result else None,
            deadline=deadline,
            prev_result=prev_result,
        )
        ug_st, ug_res = _restore_gem_levels(
            ug_st,
            sim.evaluate_build_state(ug_st),
            min_fun=min_fun_stage,
            prev_result=prev_result,
            attr_safety_margin=cfg.attr_safety_margin,
        )
        ug_st, ug_res = _optimize_jewels(ug_st, cfg)
        if _is_strictly_better(ug_res, final_res, tol=1e-6, min_fun=min_fun_stage):
            state, final_res, chosen_arch = ug_st, ug_res, ug_arch
            _record_best_legal(state, final_res, chosen_arch, graph, node_stats)

    # Final post-polish sweep: Jewels + Anoint + Per-WS Spirit + Secondary/Herald Supports + WS Split
    post_improved = False
    _is_full_endgame = cfg.mode == "full" and stage.tier in ("late", "chase")

    def _jewel_ss_sig(st_j: sim.BuildState, g_j: tg.TreeGraph) -> tuple[Any, ...]:
        return (
            tuple((e.name, e.role, e.enabled) for e in st_j.skills),
            tuple(sorted(str(n) for n in st_j.shared_nodes if g_j.eff_nodes.get(str(n), {}).get("isJewelSocket"))),
        )

    if cfg.mode == "full" and stage.act_num != 1 and state.jewels and _is_full_endgame:
        _js_sig_now = _jewel_ss_sig(state, graph)
        if last_sweep_key.get("jewels_ss") != _js_sig_now:
            j_st, j_res = _optimize_jewels(state, cfg)
            if _is_strictly_better(j_res, final_res, tol=1e-6):
                state, final_res, post_improved = j_st, j_res, True
            last_sweep_key["jewels"] = _sweep_sig(state, cfg.mode)
            last_sweep_key["jewels_ss"] = _jewel_ss_sig(state, graph)
    ws_cap_f = ws_point_cap_for_stage(stage, state.asc_nodes)
    if _is_full_endgame and cfg.enable_ws_split and ws_cap_f > 0 and (not state.ws1_nodes and not state.ws2_nodes):
        ws_st_f, ws_res_f, _, _ = _optimize_passive_tree(
            state,
            replace(cfg, dp_iters=3, dp_max_real_evals=max(2, cfg.dp_max_real_evals)),
            prev_result=prev_result,
            deadline=time.perf_counter() + 45.0,
            ws_only=True,
        )
        if _is_strictly_better(ws_res_f, final_res, tol=1e-5):
            state, final_res, post_improved = ws_st_f, ws_res_f, True

    if cfg.mode == "full" and (deadline is None or stage.tier == "chase" or time.perf_counter() < deadline):
        if stage.act_num != 1 and state.jewels:
            jw_k = _sweep_sig(state, cfg.mode)
            if last_sweep_key.get("jewels") != jw_k:
                j_st, j_res = _optimize_jewels(state, cfg)
                if _is_strictly_better(j_res, final_res, tol=1e-6):
                    state, final_res, post_improved = j_st, j_res, True
                last_sweep_key["jewels"] = _sweep_sig(state, cfg.mode)
                last_sweep_key["jewels_ss"] = _jewel_ss_sig(state, graph)
        an_k = _sweep_sig(state, cfg.mode)
        if last_sweep_key.get("anoint") != an_k:
            a_st, a_res = _optimize_anoint(state, cfg, node_stats)
            if _is_strictly_better(a_res, final_res, tol=1e-6):
                state, final_res, post_improved = a_st, a_res, True
            last_sweep_key["anoint"] = _sweep_sig(state, cfg.mode)
        sp_k = _sweep_sig(state, cfg.mode)
        if last_sweep_key.get("spirit") != sp_k:
            sp_st, sp_res = _optimize_spirit_and_persistent_supports(state, cfg)
            if _is_strictly_better(sp_res, final_res, tol=1e-6):
                state, final_res, post_improved = sp_st, sp_res, True
            last_sweep_key["spirit"] = _sweep_sig(state, cfg.mode)
        sec_k = _sweep_sig(state, cfg.mode)
        if last_sweep_key.get("secondary_sups") != sec_k:
            sec_st, sec_res = _optimize_secondary_skill_supports(state, cfg)
            sec_st, sec_res = _rebalance_lineage_supports(sec_st, sec_res, cfg)
            if _is_strictly_better(sec_res, final_res, tol=1e-6):
                state, final_res, post_improved = sec_st, sec_res, True
            last_sweep_key["secondary_sups"] = _sweep_sig(state, cfg.mode)
        if cfg.enable_ws_split and ws_cap_f > 0 and (deadline is None or time.perf_counter() < deadline):
            ws_st, ws_res, _, _ = _optimize_passive_tree(
                state,
                replace(cfg, dp_iters=3, dp_max_real_evals=max(2, cfg.dp_max_real_evals)),
                prev_result=prev_result,
                deadline=min(deadline, time.perf_counter() + 45.0) if deadline else None,
                ws_only=True,
            )
            if _is_strictly_better(ws_res, final_res, tol=1e-5):
                state, final_res, post_improved = ws_st, ws_res, True
        # Post-res / post-tree offensive Mageblood legacy sweep in Chase across all 6 Pareto variants!
        if stage.tier == "chase":
            mb_st, mb_res = _sweep_mageblood_legacies(
                state,
                final_res,
                cfg,
                chosen_arch=chosen_arch,
                prev_result=prev_result,
                min_fun=min_fun_stage,
            )
            if _is_strictly_better(mb_res, final_res, tol=1e-6, min_fun=min_fun_stage):
                state, final_res, post_improved = mb_st, mb_res, True
        # Phase D3: Desecrated, Essence, combined, & Corrupted (+1 socket/implicits) with reserved sub-deadline!
        if stage.tier in ("late", "chase"):
            d3_dl: float | None = (
                (time.perf_counter() + max(35.0, (deadline - time.perf_counter()) if deadline is not None else 35.0))
                if stage.tier == "chase"
                else (time.perf_counter() + max(12.0, deadline - time.perf_counter()) if deadline is not None else None)
            )
            gs_d3 = _load_gear_synth()
            comb_fn_d3 = getattr(gs_d3, "synthesize_combined_special_upgrades", None) if gs_d3 is not None else None
            if callable(comb_fn_d3):
                sw_d3, sh_d3 = _compute_gear_stat_weights_and_shadows(
                    state, final_res, stage, attr_safety_margin=cfg.attr_safety_margin
                )
                prev_st_d3 = prev_result.state if prev_result is not None else None
                _d3_priority = (
                    "Weapon2",
                    "Weapon1",
                    "Offhand1",
                    "Amulet1",
                    "Gloves1",
                    "Ring1",
                    "Ring2",
                    "Boots1",
                    "Helm1",
                    "BodyArmour1",
                )
                _d3_slots = sorted(
                    state.items.items(),
                    key=lambda kv: (
                        0 if kv[0] in _d3_priority else 1,
                        _d3_priority.index(kv[0]) if kv[0] in _d3_priority else 99,
                        kv[0],
                    ),
                )
                for slot_d3, it_d3 in _d3_slots:
                    if d3_dl is not None and time.perf_counter() >= d3_dl:
                        break
                    if it_d3.rarity != "Rare":
                        continue
                    rem_b_d3 = _remaining_slot_budget_div(state, slot_d3, stage)
                    # Build source Rare(s): always try incumbent uncorrupted base first; for any Chase
                    # priority slot already prematurely corrupted without Desecrated/Essence affixes,
                    # also try a fresh uncorrupted base so Desecrate+Essence+Corrupt are never locked out!
                    _d3_sources: list[im.LiteralItem] = [it_d3]
                    _it_d3_corr = bool(
                        getattr(it_d3, "is_corrupted", False)
                        or getattr(it_d3, "corrupted", False)
                        or getattr(it_d3, "corrupted_implicit_lines", ())
                    )
                    _it_d3_has_special = any(
                        getattr(a, "is_desecrated", False) or getattr(a, "is_essence", False) for a in it_d3.affixes
                    )
                    if (
                        stage.tier == "chase"
                        and _it_d3_corr
                        and not _it_d3_has_special
                        and slot_d3 in _d3_priority
                        and gs_d3 is not None
                    ):
                        try:
                            _d3_bdef = cat.get_base_def(it_d3.base_name)
                            _d3_caps = val.get_augment_socket_caps(_d3_bdef.item_class, slot_d3)
                            _d3_unc_cap = int(_d3_caps[0]) if _d3_caps is not None else 0
                            _d3_augs = (
                                list(it_d3.augments[:_d3_unc_cap])
                                if (it_d3.augments and _d3_unc_cap > 0)
                                else _carry_or_fill_rare_augments(slot_d3, _d3_bdef, None, stage)
                            )
                            _d3_fresh = gs_d3.synthesize_optimal_rare(
                                slot_d3,
                                _d3_bdef,
                                stage,
                                sw_d3,
                                constraint_shadows=sh_d3,
                                augments=_d3_augs,
                                quality=max(20, int(it_d3.quality)),
                                anoint_node=(it_d3.anoint_node if slot_d3 == "Amulet1" else None),
                                anoint_name=(it_d3.anoint_name if slot_d3 == "Amulet1" else None),
                            )
                            _d3_sources.append(_d3_fresh)
                        except (KeyError, ValueError, RuntimeError, TypeError):
                            pass
                    cands_d3: list[im.LiteralItem] = []
                    for _src_d3 in _d3_sources:
                        try:
                            _res_c = comb_fn_d3(
                                slot_d3,
                                _src_d3,
                                stage,
                                sw_d3,
                                constraint_shadows=sh_d3,
                                remaining_budget_div=rem_b_d3,
                                top_k=(5 if stage.tier == "chase" else 3),
                            )
                            if _res_c:
                                cands_d3.extend(_res_c)
                            if _src_d3 is not it_d3:
                                cands_d3.append(_src_d3)
                        except (KeyError, ValueError, RuntimeError, TypeError):
                            continue
                    best_d3: tuple[sim.BuildState, sim.SimResult] | None = None
                    for cand_it_d3 in cands_d3:
                        cand_d3 = copy.copy(state)
                        cand_it_d3 = _sync_amulet_anoint_for_swap(cand_d3, state, slot_d3, cand_it_d3)
                        if state.items.get(slot_d3) == cand_it_d3:
                            continue
                        cand_d3.items = {**state.items, slot_d3: cand_it_d3}
                        if _is_illegal_pair_items(cand_d3.items) or _violates_kalandra_ring_pair(cand_d3.items):
                            continue
                        if not _whole_build_cost_within_budget(cand_d3, stage)[0]:
                            continue
                        if (
                            prev_st_d3 is not None
                            and stage.max_respec_from_prev is not None
                            and _total_stage_respec(prev_st_d3, cand_d3) > int(stage.max_respec_from_prev)
                        ):
                            continue
                        try:
                            res_d3 = sim.evaluate_build_state(cand_d3)
                        except (KeyError, ValueError, RuntimeError, TypeError):
                            continue
                        if final_res.legal and not res_d3.legal:
                            continue
                        cmp_base = best_d3[1] if best_d3 is not None else final_res
                        if _is_strictly_better(res_d3, cmp_base, tol=1e-6, min_fun=min_fun_stage):
                            best_d3 = (cand_d3, res_d3)
                    if best_d3 is not None:
                        state, final_res, post_improved = best_d3[0], best_d3[1], True
        if post_improved:
            opt_audit = None

    # Final Spirit, tree hygiene, dead-archetype, and attribute/zero-margin legality guarantees
    sp_rem_max = max(final_res.spirit_ledger.unreserved_spirit, final_res.spirit_ws2.unreserved_spirit)
    if (
        not (
            final_res.spirit_ledger.is_legal
            and final_res.spirit_ws2.is_legal
            and final_res.boss.mana_ok
            and final_res.clear.mana_ok
        )
        or sp_rem_max >= 10.0 - 1e-6
    ):
        state, final_res = _optimize_spirit_and_persistent_supports(state, cfg)

    def _repair_tree_hygiene_if_needed(*, strip_dead: bool = False) -> None:
        nonlocal state, final_res, opt_audit
        dead_fin = dead_archetype_node_ids(spec, state.skills, items=state.items) if strip_dead else set()
        rem_respec_h: int | None = None
        if prev_result is not None and stage.max_respec_from_prev is not None:
            rem_respec_h = max(0, int(stage.max_respec_from_prev) - _total_stage_respec(prev_result.state, state))
        can_strip = bool((set(state.shared_nodes) | set(state.ws1_nodes) | set(state.ws2_nodes)) & dead_fin) and (
            rem_respec_h is None or rem_respec_h > 0
        )
        if not can_strip and (
            _hyg_clean(set(state.shared_nodes) | set(state.ws1_nodes), graph, spec.tree_root)
            and _hyg_clean(set(state.shared_nodes) | set(state.ws2_nodes), graph, spec.tree_root)
        ):
            return
        if not can_strip:
            dead_fin = set()
        lk_h = bool(prev_result and stage.max_respec_from_prev == 0)
        eff_budget_fin = max(0, _eff_passive_budget(stage, state.asc_nodes, graph) - len(state.disconnected_nodes))
        ws_cap_fin = ws_point_cap_for_stage(stage, state.asc_nodes)
        if lk_h and prev_result is not None:
            keep_w1 = tuple(prev_result.state.ws1_nodes)[:ws_cap_fin]
            keep_w2 = tuple(prev_result.state.ws2_nodes)[:ws_cap_fin]
            keep_w3 = tuple(prev_result.state.ws3_nodes)
        else:
            keep_w1 = tuple(n for n in state.ws1_nodes if n not in dead_fin)[:ws_cap_fin]
            keep_w2 = tuple(n for n in state.ws2_nodes if n not in dead_fin)[:ws_cap_fin]
            keep_w3 = tuple(n for n in state.ws3_nodes if n not in dead_fin) if state.ws3_nodes else ()
        req_h = (set(prev_result.state.shared_nodes) if (lk_h and prev_result) else set()) | {
            str(s) for s in state.jewels
        }

        def _split_legal_h(sh: Sequence[str], w1: Sequence[str], w2: Sequence[str]) -> bool:
            if len(sh) + max(len(w1), len(w2)) > eff_budget_fin:
                return False
            if len(w1) > ws_cap_fin or len(w2) > ws_cap_fin:
                return False
            errs = prog.validate_weapon_set_split(sh, w1, w2, spec.tree_root, graph.adj, max_ws_points=ws_cap_fin)
            if errs:
                return False
            return _hyg_clean(set(sh) | set(w1), graph, spec.tree_root) and _hyg_clean(
                set(sh) | set(w2), graph, spec.tree_root
            )

        forb_h = (
            set(scoring.BANNED_PLAYFEEL_KEYSTONES)
            | set(dead_fin)
            | set(keep_w1)
            | set(keep_w2)
            | set(keep_w3)
            | {str(n) for n in state.disconnected_nodes}
        ) - req_h
        if stage.act_num == 1:
            forb_h.update(nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket"))
        if sim.KS_CHAOS_INOCULATION in req_h or sim.KS_CHAOS_INOCULATION in {str(n) for n in state.shared_nodes}:
            forb_h.update(_CI_INCOMPATIBLE_NODES)
        st_sh = [n for n in state.shared_nodes if n not in dead_fin or n in req_h]
        if rem_respec_h is not None and len(set(state.shared_nodes) - set(st_sh)) > rem_respec_h:
            st_sh = list(state.shared_nodes)
        if not prog.verify_connected(set(st_sh), spec.tree_root, graph.adj):
            cc_h, dq_h, ss_h = set(), deque([spec.tree_root]), set(st_sh)
            while dq_h:
                for nb in graph.adj.get(dq_h.popleft(), ()):
                    if nb in ss_h and nb not in cc_h:
                        cc_h.add(nb)
                        dq_h.append(nb)
            st_sh = _sorted_nodes(cc_h)
        sh_tgt_h = max(len(req_h), eff_budget_fin - max(len(keep_w1), len(keep_w2)))
        new_sh = tuple(
            _enforce_clean_hygiene(
                st_sh,
                graph,
                spec.tree_root,
                sh_tgt_h,
                _node_weights_fallback(node_stats),
                required_nodes=req_h,
                forbidden_nodes=forb_h,
                max_sockets=0 if stage.act_num == 1 else None,
            )
        )
        cand_h = copy.copy(state)
        if _split_legal_h(new_sh, keep_w1, keep_w2):
            cand_h.shared_nodes, cand_h.ws1_nodes, cand_h.ws2_nodes = new_sh, keep_w1, keep_w2
        elif lk_h and (keep_w1 or keep_w2):
            # Never drop pinned WS nodes when respec cap == 0.
            return
        else:
            # Try to keep the WS split with an explicitly budget-capped shared backbone (never over cap).
            sh_alt = tuple(
                _enforce_clean_hygiene(
                    st_sh,
                    graph,
                    spec.tree_root,
                    max(len(req_h), eff_budget_fin - max(len(keep_w1), len(keep_w2))),
                    _node_weights_fallback(node_stats),
                    required_nodes=req_h,
                    forbidden_nodes=forb_h,
                    max_sockets=0 if stage.act_num == 1 else None,
                )
            )
            if _split_legal_h(sh_alt, keep_w1, keep_w2):
                cand_h.shared_nodes, cand_h.ws1_nodes, cand_h.ws2_nodes = sh_alt, keep_w1, keep_w2
            else:
                # Only absorb the split when no legal WS split survives hygiene; fill full effective budget.
                no_ws_forb = (
                    set(scoring.BANNED_PLAYFEEL_KEYSTONES)
                    | set(dead_fin)
                    | set(keep_w3)
                    | {str(n) for n in state.disconnected_nodes}
                ) - req_h
                if stage.act_num == 1:
                    no_ws_forb.update(nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket"))
                if sim.KS_CHAOS_INOCULATION in req_h or sim.KS_CHAOS_INOCULATION in {
                    str(n) for n in state.shared_nodes
                }:
                    no_ws_forb.update(_CI_INCOMPATIBLE_NODES)
                full_sh = tuple(
                    _enforce_clean_hygiene(
                        list(new_sh),
                        graph,
                        spec.tree_root,
                        eff_budget_fin,
                        _node_weights_fallback(node_stats),
                        required_nodes=req_h,
                        forbidden_nodes=no_ws_forb,
                        max_sockets=0 if stage.act_num == 1 else None,
                    )
                )
                cand_h.shared_nodes, cand_h.ws1_nodes, cand_h.ws2_nodes = full_sh, (), ()
        if (
            keep_w3
            and set(keep_w3).isdisjoint(set(cand_h.shared_nodes) | set(cand_h.ws1_nodes) | set(cand_h.ws2_nodes))
            and _hyg_clean(set(cand_h.shared_nodes) | set(keep_w3), graph, spec.tree_root)
        ):
            cand_h.ws3_nodes = keep_w3
        elif not lk_h:
            cand_h.ws3_nodes = ()
        cand_h.jewels = _sync_socket_jewels(cand_h)
        mf_h = _remaining_travel_flips(prev_result, cand_h)
        cand_h.travel_map = _plan_travel_map_for_state(
            cand_h,
            prev_travel_map=prev_result.state.travel_map if prev_result else None,
            lock_prev_travel=lk_h or (mf_h == 0),
            max_travel_flips=mf_h,
            attr_safety_margin=cfg.attr_safety_margin,
        )
        if (
            prev_result is not None
            and stage.max_respec_from_prev is not None
            and _total_stage_respec(prev_result.state, cand_h) > int(stage.max_respec_from_prev)
        ):
            return
        cand_h_res = sim.evaluate_build_state(cand_h)
        if final_res.legal and not cand_h_res.legal:
            return
        if not final_res.legal and not cand_h_res.legal and len(cand_h_res.violations) > len(final_res.violations):
            return
        state, final_res, opt_audit = cand_h, cand_h_res, None

    _repair_tree_hygiene_if_needed(strip_dead=True)

    if any(
        it_u.rarity == "Unique" and int(it_u.computed_global.get("socket_count", 0) or 0) > len(it_u.augments)
        for it_u in state.items.values()
    ):
        _fi2 = dict(state.items)
        _w1_fi2 = _fi2.get("Weapon1")
        _ws_fi2 = (
            "tri_ele_crit"
            if (
                _w1_fi2 is not None
                and float(_w1_fi2.computed_local.get("edps", 0.0) or 0.0)
                > float(_w1_fi2.computed_local.get("pdps", 0.0) or 0.0)
            )
            else "phys_crit"
        )
        _apply_stage_runes(
            _fi2,
            stage,
            spec,
            archetype=chosen_arch,
            rune_profile="balanced",
            weapon_style=_ws_fi2,
            ci_es_mode=(sim.KS_CHAOS_INOCULATION in set(state.shared_nodes)),
        )
        if _fi2 != state.items:
            _tr_fi2 = copy.copy(state)
            _tr_fi2.items = _fi2
            state, final_res, opt_audit = _tr_fi2, sim.evaluate_build_state(_tr_fi2), None

    if not stage.is_campaign:
        _stale_changed = False
        _tr_stale = copy.copy(state)
        _stale_items = dict(_tr_stale.items)
        _ci_stale = sim.KS_CHAOS_INOCULATION in set(_tr_stale.shared_nodes)
        for _sl_s in ("Weapon1", "BodyArmour1", "Boots1"):
            _min_ilvl = (
                55
                if stage.tier == "early"
                else (55 if (_sl_s == "Boots1" and stage.tier == "mid") else (65 if stage.tier == "mid" else 75))
            )
            _it_s = _stale_items.get(_sl_s)
            if _it_s is not None and _it_s.rarity == "Rare" and _it_s.ilvl < _min_ilvl:
                _stale_items[_sl_s] = _build_stage_rare_item(
                    _sl_s,
                    _it_s.base_name,
                    stage,
                    chosen_arch,
                    augments=_it_s.augments,
                    ci_es_mode=_ci_stale,
                )
                _stale_changed = True
        if _stale_changed:
            _w1_stale = _stale_items.get("Weapon1")
            _ws_stale = (
                "tri_ele_crit"
                if (
                    _w1_stale is not None
                    and float(_w1_stale.computed_local.get("edps", 0.0) or 0.0)
                    > float(_w1_stale.computed_local.get("pdps", 0.0) or 0.0)
                )
                else "phys_crit"
            )
            _apply_stage_runes(
                _stale_items,
                stage,
                spec,
                archetype=chosen_arch,
                rune_profile="balanced",
                weapon_style=_ws_stale,
                ci_es_mode=_ci_stale,
            )
            _dedup_limited_augments(_stale_items, stage, ci_es_mode=_ci_stale, tri_ele=(_ws_stale == "tri_ele_crit"))
            _tr_stale.items = _stale_items
            if stage.require_ele_res_cap:
                _tr_stale = _repair_late_resistances(_tr_stale, chosen_arch)
            state, opt_audit = _tr_stale, None
            final_res = sim.evaluate_build_state(state)

    state, final_res = _repair_stage_attributes(state, chosen_arch, cfg, prev_result)
    state, final_res = _restore_gem_levels(
        state,
        final_res,
        min_fun=min_fun_stage,
        prev_result=prev_result,
        attr_safety_margin=cfg.attr_safety_margin,
    )
    if not final_res.legal:
        w1_cur = state.items.get("Weapon1")
        wb_fb = (
            w1_cur.base_name
            if (w1_cur is not None and w1_cur.rarity == "Rare")
            else cat.legal_weapon_bases(spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv), stage=stage)[
                0
            ].base_name
        )
        rare_tmpl = _assemble_stage_items(spec, stage, archetype=chosen_arch, weapon_base=wb_fb)
        for sl, it in list(state.items.items()):
            if it.rarity == "Unique" and sl in rare_tmpl and any(it.name in v for v in final_res.violations):
                tr = copy.copy(state)
                tr.items = {**state.items, sl: rare_tmpl[sl]}
                tr = _repair_late_resistances(tr, chosen_arch) if stage.require_ele_res_cap else tr
                tr, rr = _repair_stage_attributes(tr, chosen_arch, cfg, prev_result)
                if _is_strictly_better(rr, final_res, tol=0.0, min_fun=min_fun_stage):
                    state, final_res, opt_audit = tr, rr, None
    _pre_sp_skills = state.skills
    if (
        not final_res.legal
        or not (final_res.spirit_ledger.is_legal and final_res.spirit_ws2.is_legal)
        or max(final_res.spirit_ledger.unreserved_spirit, final_res.spirit_ws2.unreserved_spirit) >= 10.0 - 1e-6
    ):
        state, final_res = _optimize_spirit_and_persistent_supports(state, cfg)
        state, final_res = _repair_stage_attributes(state, chosen_arch, cfg, prev_result)
        state, final_res = _restore_gem_levels(
            state,
            final_res,
            min_fun=min_fun_stage,
            prev_result=prev_result,
            attr_safety_margin=cfg.attr_safety_margin,
        )
    has_empty_herald = any(eq.enabled and eq.role == "herald" and not eq.supports for eq in state.skills)
    if (cfg.mode == "full" or state.skills != _pre_sp_skills or has_empty_herald) and (
        deadline is None or time.perf_counter() < deadline
    ):
        sec_st1, sec_res1 = _optimize_secondary_skill_supports(state, cfg)
        sec_st1, sec_res1 = _rebalance_lineage_supports(sec_st1, sec_res1, cfg)
        if _is_strictly_better(sec_res1, final_res, tol=1e-6, min_fun=min_fun_stage):
            state, final_res = sec_st1, sec_res1
            if opt_audit is not None:
                opt_audit = replace(opt_audit, baseline_score=float(final_res.objective))
    if stage.min_pob_ehp > 0.0 and final_res.pob_ehp_est < stage.min_pob_ehp:
        for alt_st, _, alt_arch in gear_pool:
            tr = copy.copy(state)
            tr.items = copy.deepcopy(alt_st.items)
            tr = _repair_late_resistances(tr, alt_arch) if stage.require_ele_res_cap else tr
            tr.travel_map = _plan_travel_map_for_state(
                tr,
                prev_travel_map=(prev_result.state.travel_map if prev_result else None),
                lock_prev_travel=bool(prev_result and stage.max_respec_from_prev == 0),
                max_travel_flips=_remaining_travel_flips(prev_result, tr),
                attr_safety_margin=cfg.attr_safety_margin,
                use_progression_planner=True,
            )
            if _respec_exceeded(tr):
                continue
            if (rr := sim.evaluate_build_state(tr)).legal and rr.pob_ehp_est >= stage.min_pob_ehp:
                state, final_res, chosen_arch = tr, rr, alt_arch
                break
    if not final_res.legal or (stage.min_pob_ehp > 0.0 and final_res.pob_ehp_est < stage.min_pob_ehp):
        g_rec_st, g_rec_res, g_rec_arch = _optimize_gear_beam(
            state,
            replace(cfg, beam_rounds=1),
            prev_travel_map=prev_result.state.travel_map if prev_result else None,
            deadline=dl(deadline, 0.35),
            ehp_bonus_weight=0.50 if stage.min_pob_ehp > 0.0 else 0.0,
            prev_result=prev_result,
        )
        g_rec_g, g_rec_ns = graph, node_stats
        if (
            stage.min_pob_ehp > 0.0
            and g_rec_res.pob_ehp_est < stage.min_pob_ehp
            and (g_rec_arch != chosen_arch or g_rec_res.pob_ehp_est > final_res.pob_ehp_est + 200.0)
        ):
            g_rec_st, g_rec_res, g_rec_g, g_rec_ns = _optimize_passive_tree(
                g_rec_st,
                replace(cfg, dp_iters=1, dp_max_real_evals=16),
                prev_result=prev_result,
                deadline=dl(deadline, 0.25),
                do_local_polish=False,
            )
        if _is_strictly_better(g_rec_res, final_res, tol=0.0, min_fun=min_fun_stage):
            state, final_res, chosen_arch = g_rec_st, g_rec_res, g_rec_arch
            graph, node_stats, opt_audit = g_rec_g, g_rec_ns, None
            state, final_res = _repair_stage_attributes(state, chosen_arch, cfg, prev_result)
            state, final_res = _restore_gem_levels(
                state,
                final_res,
                min_fun=min_fun_stage,
                prev_result=prev_result,
                attr_safety_margin=cfg.attr_safety_margin,
            )
            if (
                not final_res.legal
                or max(final_res.spirit_ledger.unreserved_spirit, final_res.spirit_ws2.unreserved_spirit) >= 10.0 - 1e-6
            ):
                state, final_res = _optimize_spirit_and_persistent_supports(state, cfg)
                state, final_res = _repair_stage_attributes(state, chosen_arch, cfg, prev_result)
                state, final_res = _restore_gem_levels(
                    state,
                    final_res,
                    min_fun=min_fun_stage,
                    prev_result=prev_result,
                    attr_safety_margin=cfg.attr_safety_margin,
                )

    if stage.min_pob_ehp > 0.0 and final_res.pob_ehp_est < stage.min_pob_ehp - 1e-6:
        ehp_st, ehp_res, ehp_arch = _repair_ehp_floor(
            state, final_res, chosen_arch, cfg, prev_result=prev_result, deadline=deadline
        )
        if ehp_st is not state:
            state, final_res, chosen_arch, opt_audit = ehp_st, ehp_res, ehp_arch, None

    def _ci_needs_ghost_dance(st_c: sim.BuildState, r_c: sim.SimResult) -> bool:
        return (
            stage.tier in ("late", "chase")
            and sim.KS_CHAOS_INOCULATION in {str(n) for n in st_c.shared_nodes}
            and max(r_c.ws1_stats.max_es, r_c.ws2_stats.max_es) > 0.0
            and r_c.ws2_stats.ghost_dance_es_regen_s <= 1e-6
        )

    # Defensive illegal-state guard: retry legality repairs before export/live measurement.
    for _retry in range(2):
        if final_res.legal and _attr_margin_ok(state, final_res, stage) and not _ci_needs_ghost_dance(state, final_res):
            break
        state, final_res = _repair_stage_attributes(state, chosen_arch, cfg, prev_result)
        state, final_res = _restore_gem_levels(
            state,
            final_res,
            min_fun=min_fun_stage,
            prev_result=prev_result,
            attr_safety_margin=cfg.attr_safety_margin,
        )
        if (
            not (final_res.spirit_ledger.is_legal and final_res.spirit_ws2.is_legal)
            or max(final_res.spirit_ledger.unreserved_spirit, final_res.spirit_ws2.unreserved_spirit) >= 10.0 - 1e-6
            or _ci_needs_ghost_dance(state, final_res)
        ):
            _pre_sp_r = state.skills
            state, final_res = _optimize_spirit_and_persistent_supports(state, cfg)
            if state.skills != _pre_sp_r:
                state, final_res = _repair_stage_attributes(state, chosen_arch, cfg, prev_result)
                state, final_res = _restore_gem_levels(
                    state,
                    final_res,
                    min_fun=min_fun_stage,
                    prev_result=prev_result,
                    attr_safety_margin=cfg.attr_safety_margin,
                )
        if stage.require_ele_res_cap:
            state = _repair_late_resistances(state, chosen_arch)
            final_res = sim.evaluate_build_state(state)
        if final_res.legal and not _ci_needs_ghost_dance(state, final_res):
            break

    # Ensure any Herald with open support sockets after recovery/repair gets filled before final audit.
    _max_sec_sups = min(5, max(0, stage.max_links - 1))
    if any(eq.enabled and eq.role == "herald" and len(eq.supports) < _max_sec_sups for eq in state.skills) and (
        deadline is None or time.perf_counter() < deadline
    ):
        sec_st2, sec_res2 = _optimize_secondary_skill_supports(state, cfg)
        if _is_strictly_better(sec_res2, final_res, tol=1e-6, min_fun=min_fun_stage):
            state, final_res = sec_st2, sec_res2
            if opt_audit is not None:
                opt_audit = replace(opt_audit, baseline_score=float(final_res.objective))

    # 4. Generic live PoB2 dual-set EHP & Res feedback + final recertification (guarded against live regressions!)
    state, final_res, chosen_arch, pob_w1, pob_w2, pob_ver, live_ch = _apply_live_pob_ehp_feedback(
        state, final_res, chosen_arch, gear_pool, cfg, prev_result, deadline=deadline
    )
    opt_audit = None if live_ch else opt_audit
    # Once live PoB2 has evaluated the stage, only keep a live-verified state in best_legal_rec
    # so L19655 never rolls back a live-PoB2 rescue to an earlier higher-sim-objective state.
    if pob_ver is not None:
        if final_res.legal and not _respec_exceeded(state) and _whole_build_cost_within_budget(state, stage)[0]:
            best_legal_rec = (state, final_res, chosen_arch, graph, node_stats)
        else:
            best_legal_rec = None

    _ci_gd_missing_post = _ci_needs_ghost_dance(state, final_res)
    if (
        max(final_res.spirit_ledger.unreserved_spirit, final_res.spirit_ws2.unreserved_spirit) >= 10.0 - 1e-6
        or _ci_gd_missing_post
    ):
        sp_k_post = _sweep_sig(state, cfg.mode)
        if last_sweep_key.get("spirit") != sp_k_post:
            _pre_sp_post = state.skills
            sp_st_p, sp_res_p = _optimize_spirit_and_persistent_supports(state, cfg)
            if sp_st_p.skills != _pre_sp_post:
                sp_st_p, sp_res_p = _repair_stage_attributes(sp_st_p, chosen_arch, cfg, prev_result)
                sp_st_p, sp_res_p = _restore_gem_levels(
                    sp_st_p,
                    sp_res_p,
                    min_fun=min_fun_stage,
                    prev_result=prev_result,
                    attr_safety_margin=cfg.attr_safety_margin,
                )
                sec_st_p, sec_res_p = _optimize_secondary_skill_supports(sp_st_p, cfg)
                if _is_strictly_better(sec_res_p, sp_res_p, tol=1e-6, min_fun=min_fun_stage):
                    sp_st_p, sp_res_p = sec_st_p, sec_res_p
                _gained_gd = _ci_gd_missing_post and sp_res_p.ws2_stats.ghost_dance_es_regen_s > 1e-6
                _sp_used_new = sp_res_p.spirit_ledger.total_reserved + sp_res_p.spirit_ws2.total_reserved
                _sp_used_old = final_res.spirit_ledger.total_reserved + final_res.spirit_ws2.total_reserved
                if _is_strictly_better(sp_res_p, final_res, tol=1e-6, min_fun=min_fun_stage) or (
                    sp_res_p.legal
                    and (_gained_gd or _sp_used_new > _sp_used_old + 1e-6)
                    and sp_res_p.objective >= final_res.objective - 1e-6
                ):
                    state, final_res, opt_audit = sp_st_p, sp_res_p, None
            last_sweep_key["spirit"] = _sweep_sig(state, cfg.mode)
        if (
            final_res.legal
            and max(final_res.spirit_ledger.unreserved_spirit, final_res.spirit_ws2.unreserved_spirit) >= 10.0 - 1e-6
        ):
            state, final_res = _fill_persistent_spirit_supports(state, final_res, cfg)
            if opt_audit is not None and not opt_audit.passive_audit_complete and cfg.mode == "fast":
                opt_audit = replace(opt_audit, baseline_score=float(final_res.objective))
    if any(eq.enabled and eq.role == "herald" and len(eq.supports) < _max_sec_sups for eq in state.skills):
        sec_k_p3 = _sweep_sig(state, cfg.mode)
        if last_sweep_key.get("secondary_sups") != sec_k_p3:
            sec_st3, sec_res3 = _optimize_secondary_skill_supports(state, cfg)
            if _is_strictly_better(sec_res3, final_res, tol=1e-6, min_fun=min_fun_stage):
                state, final_res, opt_audit = sec_st3, sec_res3, None
            last_sweep_key["secondary_sups"] = _sweep_sig(state, cfg.mode)

    if cfg.mode == "full" and stage.act_num != 1:
        _alloc_s = {str(n) for n in (*state.shared_nodes, *state.ws1_nodes, *state.ws2_nodes, *state.ws3_nodes)}
        _has_j_sock = bool(state.jewels or (_alloc_s & je.get_default_geometry().regular_jewel_sockets))
        if _has_j_sock:
            jw_k_g = _sweep_sig(state, cfg.mode)
            if last_sweep_key.get("jewels") != jw_k_g:
                j_g_st, j_g_res = _optimize_jewels(state, cfg)
                if _is_strictly_better(j_g_res, final_res, tol=1e-6, min_fun=min_fun_stage):
                    state, final_res, opt_audit = j_g_st, j_g_res, None
                last_sweep_key["jewels"] = _sweep_sig(state, cfg.mode)
        an_k_g = _sweep_sig(state, cfg.mode)
        if last_sweep_key.get("anoint") != an_k_g:
            a_g_st, a_g_res = _optimize_anoint(state, cfg, node_stats)
            if _is_strictly_better(a_g_res, final_res, tol=1e-6, min_fun=min_fun_stage):
                state, final_res, opt_audit = a_g_st, a_g_res, None
            last_sweep_key["anoint"] = _sweep_sig(state, cfg.mode)
        _dead_pre = dead_archetype_node_ids(spec, state.skills, items=state.items) & (
            set(state.shared_nodes) | set(state.ws1_nodes) | set(state.ws2_nodes)
        )
        if _dead_pre and (prev_result is None or stage.max_respec_from_prev is None or stage.max_respec_from_prev > 0):
            dp_st, dp_res, dp_g, dp_ns = _optimize_passive_tree(
                state,
                replace(cfg, dp_iters=1, dp_max_real_evals=8),
                prev_result=prev_result,
                do_local_polish=False,
            )
            _dead_post = dead_archetype_node_ids(spec, dp_st.skills, items=dp_st.items) & (
                set(dp_st.shared_nodes) | set(dp_st.ws1_nodes) | set(dp_st.ws2_nodes)
            )
            if dp_res.legal and len(_dead_post) < len(_dead_pre):
                state, final_res, graph, node_stats, opt_audit = dp_st, dp_res, dp_g, dp_ns, None

    # Always restore gem levels & optimize all unlocked campaign choices unconditionally before final polish.
    _pre_gl_skills = state.skills
    state, final_res = _restore_gem_levels(
        state,
        final_res,
        min_fun=min_fun_stage,
        prev_result=prev_result,
        attr_safety_margin=cfg.attr_safety_margin,
    )
    if state.skills != _pre_gl_skills:
        opt_audit = None
    _pre_cc = state.campaign_choices
    state, final_res = _optimize_campaign_choices(
        state,
        final_res,
        prev_result=prev_result,
        attr_safety_margin=cfg.attr_safety_margin,
        min_fun=min_fun_stage,
    )
    if state.campaign_choices != _pre_cc:
        opt_audit = None
    if not final_res.legal or _has_zero_attr_margin(state, final_res):
        r_st, r_res = _repair_stage_attributes(state, chosen_arch, cfg, prev_result)
        if r_st is not state:
            state, final_res, opt_audit = r_st, r_res, None
    if (
        final_res.legal
        and max(final_res.spirit_ledger.unreserved_spirit, final_res.spirit_ws2.unreserved_spirit) >= 10.0 - 1e-6
    ):
        _pre_ps = state.skills
        state, final_res = _fill_persistent_spirit_supports(state, final_res, cfg)
        if state.skills != _pre_ps:
            opt_audit = None

    _pre_iir_items = state.items
    _pre_iir_tm = state.travel_map
    state, final_res = _repair_item_rarity(
        state,
        final_res,
        cfg,
        prev_travel_map=(prev_result.state.travel_map if prev_result else None),
        prev_result=prev_result,
    )
    if state.items != _pre_iir_items or state.travel_map != _pre_iir_tm:
        opt_audit = None

    state, final_res, _filled_pas = _fill_unspent_passives(
        state, final_res, graph, node_stats, cfg, prev_result=prev_result
    )
    if _filled_pas:
        opt_audit = None

    def _fill_empty_item_sockets_if_needed() -> bool:
        nonlocal state, final_res, opt_audit
        new_st, new_res, changed = _fill_empty_item_sockets(
            state,
            final_res,
            respec_ok_fn=lambda st_c: not _respec_exceeded(st_c),
        )
        if changed:
            state, final_res, opt_audit = new_st, new_res, None
        return changed

    _fill_empty_item_sockets_if_needed()

    _repair_tree_hygiene_if_needed(strip_dead=False)
    if prev_result is not None:
        _elig_ps = {
            sk.name
            for sk in _eligible_stage_skills(spec, stage, state.ascendancy_id, state.asc_nodes, items=state.items)
        }
        _allowed_clr_ps = tuple(getattr(stage, "allowed_clear_skills", ()) or ())
        _banned_clr_ps = tuple(getattr(stage, "banned_clear_skills", ()) or ())
        _allowed_boss_ps = tuple(getattr(stage, "allowed_boss_skills", ()) or ())
        _banned_boss_ps = tuple(getattr(stage, "banned_boss_skills", ()) or ())
        _max_sups_ps = max(0, int(stage.max_links) - 1)
        _ps_sks: list[sim.EquippedSkill] = []
        for _eq_ps in prev_result.state.skills:
            if not _eq_ps.enabled or _eq_ps.name not in _elig_ps:
                continue
            if _eq_ps.role in ("clear", "both") and (
                (_allowed_clr_ps and _eq_ps.name not in _allowed_clr_ps) or _eq_ps.name in _banned_clr_ps
            ):
                continue
            if _eq_ps.role in ("boss", "both") and (
                (_allowed_boss_ps and _eq_ps.name not in _allowed_boss_ps) or _eq_ps.name in _banned_boss_ps
            ):
                continue
            _ps_sks.append(replace(_eq_ps, supports=tuple(_eq_ps.supports[:_max_sups_ps])))
        _cand_ps_tuple = tuple(_ps_sks)
        if _cand_ps_tuple and _cand_ps_tuple != state.skills:
            _cand_ps = copy.copy(state)
            _cand_ps.skills = _cand_ps_tuple
            if (
                not (
                    dead_ascendancy_node_ids(_cand_ps.asc_nodes, _cand_ps.skills, _cand_ps.items)
                    - dead_ascendancy_node_ids(state.asc_nodes, state.skills, state.items)
                )
                and _whole_build_cost_within_budget(_cand_ps, stage)[0]
            ):
                try:
                    _cand_ps_res = sim.evaluate_build_state(_cand_ps)
                except (KeyError, ValueError, RuntimeError, TypeError):
                    _cand_ps_res = None
                if (
                    _cand_ps_res is not None
                    and _cand_ps_res.legal
                    and _is_strictly_better(_cand_ps_res, final_res, tol=1e-4, min_fun=min_fun_stage)
                ):
                    state, final_res, opt_audit = _cand_ps, _cand_ps_res, None
                    state, final_res = _restore_gem_levels(
                        state,
                        final_res,
                        min_fun=min_fun_stage,
                        prev_result=prev_result,
                        attr_safety_margin=cfg.attr_safety_margin,
                    )
                    state, final_res = _optimize_secondary_skill_supports(state, cfg)
    _record_best_legal(state, final_res, chosen_arch, graph, node_stats)
    if best_legal_rec is not None and (
        not final_res.legal
        or _respec_exceeded(state)
        or _is_strictly_better(best_legal_rec[1], final_res, tol=1e-6, min_fun=min_fun_stage)
    ):
        state, final_res, chosen_arch, graph, node_stats = best_legal_rec
        opt_audit = None
    if any(eq.enabled and eq.role == "herald" and not eq.supports for eq in state.skills):
        sec_st_h, sec_res_h = _optimize_secondary_skill_supports(state, cfg)
        sec_st_h, sec_res_h = _rebalance_lineage_supports(sec_st_h, sec_res_h, cfg)
        if sec_res_h.legal and _is_strictly_better(sec_res_h, final_res, tol=1e-6, min_fun=min_fun_stage):
            state, final_res, opt_audit = sec_st_h, sec_res_h, None

    if opt_audit is None and cfg.mode == "fast":
        p_st, p_res, p_aud = _polish_and_certify_stage(
            state, graph, node_stats, cfg, prev_result=prev_result, deadline=deadline
        )
        if p_res.legal or not final_res.legal:
            state, final_res, opt_audit = p_st, p_res, p_aud
    elif opt_audit is not None and not opt_audit.passive_audit_complete and cfg.mode == "fast":
        opt_audit = replace(opt_audit, baseline_score=float(final_res.objective))
    elif (
        cfg.run_optimality_audit
        and cfg.mode == "full"
        and (cfg.stage_time_budget_s is None or cfg.stage_time_budget_s >= 60.0)
    ):
        need_rc = (
            opt_audit is None
            or not (
                opt_audit.passive_audit_complete
                and opt_audit.support_audit_complete
                and opt_audit.is_provably_local_optimum
            )
            or abs(float(final_res.objective) - float(opt_audit.baseline_score)) > 1e-4
        )

        def _polish_with_live_ehp_guard(
            st_in: sim.BuildState,
            cert_dl: float,
            *,
            ehp_floor: float | None = None,
        ) -> tuple[sim.BuildState, sim.SimResult, ep.StageOptimalityAudit | None]:
            return _polish_and_certify_stage(
                st_in,
                graph,
                node_stats,
                cfg,
                prev_result=prev_result,
                deadline=cert_dl,
                min_ehp_est_floor=ehp_floor,
            )

        if need_rc:
            pre_st, pre_res, pre_live, pre_aud = state, final_res, (pob_w1, pob_w2), opt_audit
            _cert_dl = time.perf_counter() + (22.0 if stage.is_campaign else 45.0)
            # Pass 1: always polish & certify under the true stage (zero stage.min_pob_ehp distortion).
            p_st, p_res, p_aud = _polish_with_live_ehp_guard(state, _cert_dl)
            if p_res.legal or not pre_res.legal:
                state, final_res, opt_audit = p_st, p_res, p_aud
            if (
                stage.min_pob_ehp > 0.0
                and cfg.use_live_pob_feedback
                and pre_live[0] is not None
                and pre_live[1] is not None
            ):
                from sebbuild_poe2.core import ehp_gate as _eg
                from sebbuild_poe2.unified import export as _ux

                if _eg.has_live_pob_ehp_env():

                    def _ehp_regressed(p1: float, p2: float, n1: float, n2: float) -> bool:
                        pm, nm, fl = min(p1, p2), min(n1, n2), float(stage.min_pob_ehp)
                        bad = (pm > fl and nm <= fl) if stage.tier == "chase" else (pm >= fl and nm < fl)
                        return bad or (pm < fl and nm < pm - 100.0)

                    try:
                        dual = _ux.verify_dual_weapon_set_pob_ehp(
                            UnifiedBuildResults(
                                spec,
                                {stage.stage_num: UnifiedStageResult(stage.stage_num, stage.name, state, final_res)},
                            ),
                            enforce_floors=False,
                        )
                        nw1, nw2 = float(dual["ws1"][stage.tier]), float(dual["ws2"][stage.tier])
                        if _ehp_regressed(float(pre_live[0]), float(pre_live[1]), nw1, nw2):
                            # Pass 2 (only on live-EHP regression): feasibility-only floor without mutating stage.
                            _pol_ratio = min(
                                1.0,
                                max(
                                    0.65,
                                    min(float(pre_live[0]), float(pre_live[1])) / max(1.0, float(pre_res.pob_ehp_est)),
                                ),
                            )
                            _cal_pol_ehp = min(
                                float(pre_res.pob_ehp_est) - 1.0,
                                (float(stage.min_pob_ehp) / _pol_ratio) * 1.02,
                            )
                            if _cal_pol_ehp > float(stage.min_pob_ehp):
                                gp_st, gp_res, gp_aud = _polish_with_live_ehp_guard(
                                    pre_st, time.perf_counter() + 45.0, ehp_floor=_cal_pol_ehp
                                )
                                if gp_res.legal or not pre_res.legal:
                                    g_dual = _ux.verify_dual_weapon_set_pob_ehp(
                                        UnifiedBuildResults(
                                            spec,
                                            {
                                                stage.stage_num: UnifiedStageResult(
                                                    stage.stage_num, stage.name, gp_st, gp_res
                                                )
                                            },
                                        ),
                                        enforce_floors=False,
                                    )
                                    gw1, gw2 = float(g_dual["ws1"][stage.tier]), float(g_dual["ws2"][stage.tier])
                                    if not _ehp_regressed(float(pre_live[0]), float(pre_live[1]), gw1, gw2):
                                        state, final_res, pob_w1, pob_w2, opt_audit = gp_st, gp_res, gw1, gw2, gp_aud
                                    else:
                                        state, final_res, pob_w1, pob_w2, opt_audit = (
                                            pre_st,
                                            pre_res,
                                            pre_live[0],
                                            pre_live[1],
                                            pre_aud,
                                        )
                                else:
                                    state, final_res, pob_w1, pob_w2, opt_audit = (
                                        pre_st,
                                        pre_res,
                                        pre_live[0],
                                        pre_live[1],
                                        pre_aud,
                                    )
                            else:
                                state, final_res, pob_w1, pob_w2, opt_audit = (
                                    pre_st,
                                    pre_res,
                                    pre_live[0],
                                    pre_live[1],
                                    pre_aud,
                                )
                        else:
                            pob_w1, pob_w2 = nw1, nw2
                    except ValueError:
                        state, final_res, pob_w1, pob_w2, oa = pre_st, pre_res, pre_live[0], pre_live[1], pre_aud
                        opt_audit = (
                            oa
                            if (oa and oa.passive_audit_complete and oa.support_audit_complete)
                            else ep.StageOptimalityAudit(
                                stage.name,
                                float(final_res.objective),
                                oa.checked_passive_1for1 if oa else 0,
                                oa.checked_support_1swap if oa else 0,
                                oa.checked_support_2swap if oa else 0,
                                oa.checked_discrete if oa else 0,
                                passive_audit_complete=False,
                                support_audit_complete=False,
                                locked_node_count=oa.locked_node_count if oa else 0,
                            )
                        )
                    except (RuntimeError, OSError, KeyError):
                        pass
    elif (
        cfg.run_optimality_audit
        and opt_audit
        and opt_audit.passive_audit_complete
        and not opt_audit.is_provably_local_optimum
        and (deadline is None or time.perf_counter() < deadline)
    ):
        p_st, p_res, p_aud = _polish_and_certify_stage(
            state, graph, node_stats, cfg, prev_result=prev_result, deadline=deadline
        )
        if p_res.legal or not final_res.legal:
            state, final_res, opt_audit = p_st, p_res, p_aud

    _record_best_legal(state, final_res, chosen_arch, graph, node_stats)

    # Restore gem levels & run late repairs; invalidate stale certificate if state changes so we re-certify cleanly.
    _late_mutated = False
    _post_gl_st, _post_gl_res = _restore_gem_levels(
        state,
        final_res,
        min_fun=min_fun_stage,
        prev_result=prev_result,
        attr_safety_margin=cfg.attr_safety_margin,
    )
    if _post_gl_st.skills != state.skills:
        state, final_res = _post_gl_st, _post_gl_res
        opt_audit = None
        _late_mutated = True

    if any(eq.enabled and eq.role == "herald" and len(eq.supports) < _max_sec_sups for eq in state.skills):
        sec_k_f = _sweep_sig(state, cfg.mode)
        if last_sweep_key.get("secondary_sups") != sec_k_f:
            sec_st_f, sec_res_f = _optimize_secondary_skill_supports(state, cfg)
            if sec_res_f.legal and sec_res_f.objective > final_res.objective + 1e-5:
                state, final_res = sec_st_f, sec_res_f
                opt_audit = None
                _late_mutated = True
            last_sweep_key["secondary_sups"] = _sweep_sig(state, cfg.mode)

    if (
        final_res.legal
        and max(final_res.spirit_ledger.unreserved_spirit, final_res.spirit_ws2.unreserved_spirit) >= 10.0 - 1e-6
    ):
        _pre_ps2 = state.skills
        state, final_res = _fill_persistent_spirit_supports(state, final_res, cfg)
        if state.skills != _pre_ps2:
            opt_audit = None
            _late_mutated = True

    _ok_stage_bud, _, _ = _whole_build_cost_within_budget(state, stage)
    if not _ok_stage_bud:
        _rep_bud_dl = time.perf_counter() + 18.0
        rep_st, rep_res = _repair_whole_build_budget(
            state,
            final_res,
            cfg,
            prev_travel_map=(prev_result.state.travel_map if prev_result else None),
            deadline=_rep_bud_dl,
            **({"prev_result": prev_result} if prev_result is not None else {}),
        )
        if (rep_res.legal or not final_res.legal) and _state_content_key(rep_st) != _state_content_key(state):
            state, final_res = rep_st, rep_res
            opt_audit = None
            _late_mutated = True

    _min_iir_post = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
    if _min_iir_post > 0.0 and _equip_item_rarity_pct(final_res) < _min_iir_post - 1e-6:
        iir_st, iir_res = _repair_item_rarity(
            state,
            final_res,
            cfg,
            prev_travel_map=(prev_result.state.travel_map if prev_result else None),
            prev_result=prev_result,
        )
        if (iir_st.items != state.items or iir_st.travel_map != state.travel_map) and _whole_build_cost_within_budget(
            iir_st, stage
        )[0]:
            state, final_res = iir_st, iir_res
            opt_audit = None
            _late_mutated = True

    if _fill_empty_item_sockets_if_needed():
        _late_mutated = True

    _repair_tree_hygiene_if_needed(strip_dead=False)
    _record_best_legal(state, final_res, chosen_arch, graph, node_stats)
    if best_legal_rec is not None and (
        not final_res.legal
        or _respec_exceeded(state)
        or not _whole_build_cost_within_budget(state, stage)[0]
        or _is_strictly_better(best_legal_rec[1], final_res, tol=1e-6, min_fun=min_fun_stage)
    ):
        state, final_res, chosen_arch, graph, node_stats = best_legal_rec
        opt_audit = None
        _late_mutated = True

    state, final_res, _filled_post = _fill_unspent_passives(
        state, final_res, graph, node_stats, cfg, prev_result=prev_result
    )
    if _filled_post:
        opt_audit = None
        _late_mutated = True

    # Re-certify cleanly if any late mutation invalidated the certificate in full or fast mode.
    if (
        _late_mutated
        and opt_audit is None
        and cfg.run_optimality_audit
        and (
            cfg.mode == "fast"
            or (cfg.mode == "full" and (cfg.stage_time_budget_s is None or cfg.stage_time_budget_s >= 60.0))
        )
    ):
        _recert_dl = time.perf_counter() + (12.0 if stage.is_campaign else 25.0) if cfg.mode == "full" else deadline
        re_st, re_res, re_aud = _polish_and_certify_stage(
            state, graph, node_stats, cfg, prev_result=prev_result, deadline=_recert_dl
        )
        if re_res.legal or not final_res.legal:
            state, final_res, opt_audit = re_st, re_res, re_aud

    # Re-verify live PoB2 dual-set EHP if late mutations altered the state after Step 4.
    if _late_mutated and stage.min_pob_ehp > 0.0 and cfg.use_live_pob_feedback:
        _pre_pob2 = (state, final_res, chosen_arch, opt_audit)
        state, final_res, chosen_arch, pob_w1_2, pob_w2_2, pob_ver_2, live_ch2 = _apply_live_pob_ehp_feedback(
            state, final_res, chosen_arch, gear_pool, cfg, prev_result, deadline=time.perf_counter() + 45.0
        )
        if pob_ver_2 is not None:
            pob_w1, pob_w2, pob_ver = pob_w1_2, pob_w2_2, pob_ver_2
        if live_ch2:
            opt_audit = None
            if cfg.run_optimality_audit and (
                cfg.mode == "full" and (cfg.stage_time_budget_s is None or cfg.stage_time_budget_s >= 60.0)
            ):
                _re2_cert_dl = time.perf_counter() + 20.0
                if (
                    pob_w1 is not None
                    and pob_w2 is not None
                    and stage.min_pob_ehp > 0.0
                    and final_res.pob_ehp_est > stage.min_pob_ehp
                ):
                    _r2_ratio = min(
                        1.0, max(0.65, min(float(pob_w1), float(pob_w2)) / max(1.0, float(final_res.pob_ehp_est)))
                    )
                    _r2_cal = min(
                        float(final_res.pob_ehp_est) - 1.0,
                        (float(stage.min_pob_ehp) / _r2_ratio) * 1.02,
                    )
                    if _r2_cal > float(stage.min_pob_ehp):
                        _r2_guard = copy.copy(state)
                        _r2_guard.stage = replace(stage, min_pob_ehp=_r2_cal)
                        re2_st, _, re2_aud = _polish_and_certify_stage(
                            _r2_guard, graph, node_stats, cfg, prev_result=prev_result, deadline=_re2_cert_dl
                        )
                        re2_st = copy.copy(re2_st)
                        re2_st.stage = stage
                        re2_res = sim.evaluate_build_state(re2_st)
                        if re2_aud is not None:
                            re2_aud = replace(re2_aud, baseline_score=float(re2_res.objective))
                    else:
                        re2_st, re2_res, re2_aud = _polish_and_certify_stage(
                            state, graph, node_stats, cfg, prev_result=prev_result, deadline=_re2_cert_dl
                        )
                else:
                    re2_st, re2_res, re2_aud = _polish_and_certify_stage(
                        state, graph, node_stats, cfg, prev_result=prev_result, deadline=_re2_cert_dl
                    )
                if re2_res.legal or not final_res.legal:
                    _, _, _, pw1_c, pw2_c, pv_c, ch_c = _apply_live_pob_ehp_feedback(
                        re2_st,
                        re2_res,
                        chosen_arch,
                        (),
                        cfg,
                        prev_result,
                        deadline=time.perf_counter() + 15.0,
                    )
                    if pv_c is not None and not ch_c and pw1_c is not None and pw2_c is not None:
                        _mn_c = min(pw1_c, pw2_c)
                        _ehp_ok_c = (
                            (_mn_c > stage.min_pob_ehp) if stage.tier == "chase" else (_mn_c >= stage.min_pob_ehp)
                        )
                        if _ehp_ok_c:
                            state, final_res, opt_audit = re2_st, re2_res, re2_aud
                            pob_w1, pob_w2, pob_ver = pw1_c, pw2_c, pv_c
        elif pob_ver_2 is None:
            state, final_res, chosen_arch, opt_audit = _pre_pob2

    if opt_audit is None and cfg.run_optimality_audit:
        lk_fb = len(
            (set(prev_result.state.shared_nodes) if (prev_result and stage.max_respec_from_prev == 0) else set())
            | {str(sid) for sid in state.jewels}
        )
        opt_audit = ep.StageOptimalityAudit(
            stage.name,
            float(final_res.objective),
            0,
            0,
            0,
            0,
            passive_audit_complete=False,
            support_audit_complete=False,
            locked_node_count=lk_fb,
        )

    meta = {
        "mode": cfg.mode,
        "seed": cfg.seed,
        "elapsed_s": round(time.perf_counter() - t0, 3),
        "selected_armour_archetype": chosen_arch,
        "ws_point_cap": ws_point_cap_for_stage(stage, state.asc_nodes),
        "respec_from_prev": _total_stage_respec(prev_result.state, state) if prev_result else None,
    }
    return UnifiedStageResult(stage.stage_num, stage.name, state, final_res, opt_audit, meta, pob_w1, pob_w2, pob_ver)


def _resolve_stage_selection(spec: BuildSpec, stages: Sequence[int | str] | None) -> list[StageSpec]:
    if stages is None:
        return list(spec.stages)
    out, seen = [], set()
    for key in stages:
        if isinstance(key, str):
            norm = key.strip().lower().replace("_", " ")
            st = (
                spec.stage(int(norm[3:].strip()))
                if (norm.startswith("act") and len(norm) >= 4 and norm[3:].strip().isdigit())
                else spec.stage(norm)
            )
        else:
            st = spec.stage(int(key))
        if st.stage_num not in seen:
            seen.add(st.stage_num)
            out.append(st)
    return sorted(out, key=lambda s: s.stage_num)


def _compute_campaign_target_spine(
    spec: BuildSpec,
    act6_stage: StageSpec,
    cfg: OptimizerConfig,
    *,
    early_stage: StageSpec | None = None,
) -> tuple[frozenset[str], frozenset[str]]:
    """Run fast unconstrained Act 6 (+ optional Early) reference solves and extract positive-Jacobian spine & bridges."""

    def _solve_reference_spine(
        target_stage: StageSpec,
        budget_s: float,
    ) -> tuple[set[str], set[str], set[str], dict[str, float], tg.TreeGraph]:
        ref_cfg = replace(
            cfg,
            mode="fast",
            dp_iters=2,
            dp_max_real_evals=24,
            outer_rounds=1,
            enable_ws_split=False,
            run_optimality_audit=False,
            stage_time_budget_s=budget_s,
        )
        dl = time.perf_counter() + budget_s
        st_r, _, _, _ = _make_seed_state(spec, target_stage, None, ref_cfg)
        st_r, _ = _optimize_active_skills(st_r, ref_cfg, prev_skills=())
        st_r, _ = _optimize_spirit_and_persistent_supports(st_r, ref_cfg)
        if target_stage.asc_pts > 0 and spec.allowed_ascendancies:
            st_r, _ = _optimize_ascendancy(st_r, ref_cfg, prev_result=None, deadline=dl)
        w_r: dict[str, float] = {}
        st_r, _, g_r, _ = _optimize_passive_tree(
            st_r,
            ref_cfg,
            prev_result=None,
            deadline=dl,
            do_local_polish=False,
            weights_out=w_r,
        )
        node_set = {str(n) for n in st_r.shared_nodes}
        pos = {n for n in node_set if float(w_r.get(n, 0.0)) > 1e-6}
        pos_notables = {
            n
            for n in pos
            if (nd := g_r.eff_nodes.get(n, {}))
            and (nd.get("isNotable") or nd.get("isKeystone") or nd.get("isJewelSocket"))
        }
        bridges: set[str] = set()
        root_s = str(spec.tree_root)
        if pos_notables and node_set:
            parent: dict[str, str] = {}
            vis = {root_s}
            q_b: deque[str] = deque([root_s])
            sub = node_set | {root_s}
            while q_b:
                u = q_b.popleft()
                for nb in g_r.adj.get(u, ()):
                    if nb in sub and nb not in vis:
                        vis.add(nb)
                        parent[nb] = u
                        q_b.append(nb)
            for tn in pos_notables:
                cur_n = parent.get(tn)
                while cur_n is not None and cur_n != root_s:
                    if cur_n in node_set and ta.is_attribute_node(cur_n, g_r.eff_nodes):
                        bridges.add(cur_n)
                    cur_n = parent.get(cur_n)
        return node_set, pos, bridges, w_r, g_r

    tot_cap = min(30.0, float(cfg.stage_time_budget_s)) if cfg.stage_time_budget_s else 30.0
    a6_budget = tot_cap
    a6_set, pos_nodes, bridge_attrs, _a6_w, _a6_g = _solve_reference_spine(act6_stage, a6_budget)

    if early_stage is not None:
        e_budget = min(20.0, tot_cap)
        e_set, e_pos, e_bridges, e_w, e_g = _solve_reference_spine(early_stage, e_budget)
        # Smoothly incorporate Early lookahead alongside Act 6:
        # 1) All shared positive-Jacobian nodes in Act 6 ∩ Early (already in pos_nodes or boosted),
        # 2) Top positive-Jacobian Early notables/smalls (weighted toward high-leverage Early transition targets
        #    so Acts 1–5 stay aligned with the <=10-respec Act 6 -> Early transition without over-forcing Act 1-6).
        e_only_pos = sorted(
            (n for n in e_pos if n not in pos_nodes and not ta.is_attribute_node(n, e_g.eff_nodes)),
            key=lambda n: (-float(e_w.get(n, 0.0)), _node_sort_key(n)),
        )
        max_early_extra = max(8, len(a6_set) // 2)
        kept_early = set(e_only_pos[:max_early_extra]) | (e_pos & a6_set)
        pos_nodes = pos_nodes | kept_early
        # Include Early bridge attributes needed to reach kept Early notables.
        kept_e_notables = {
            n
            for n in kept_early
            if (nd := e_g.eff_nodes.get(n, {}))
            and (nd.get("isNotable") or nd.get("isKeystone") or nd.get("isJewelSocket"))
        }
        if kept_e_notables and e_set:
            root_s = str(spec.tree_root)
            parent_e: dict[str, str] = {}
            vis_e = {root_s}
            q_e: deque[str] = deque([root_s])
            sub_e = e_set | {root_s}
            while q_e:
                u = q_e.popleft()
                for nb in e_g.adj.get(u, ()):
                    if nb in sub_e and nb not in vis_e:
                        vis_e.add(nb)
                        parent_e[nb] = u
                        q_e.append(nb)
            for tn in kept_e_notables:
                cur_n = parent_e.get(tn)
                while cur_n is not None and cur_n != root_s:
                    if cur_n in e_bridges and ta.is_attribute_node(cur_n, e_g.eff_nodes):
                        bridge_attrs.add(cur_n)
                    cur_n = parent_e.get(cur_n)

    return frozenset(pos_nodes), frozenset(bridge_attrs)


def optimize_build(
    spec: BuildSpec, *, stages: Sequence[int | str] | None = None, config: OptimizerConfig | None = None
) -> UnifiedBuildResults:
    """Optimize all selected stages of ``spec`` in order with monotonic campaign & bounded respec progression."""
    cfg, results_by_num, prev = config or OptimizerConfig.full(), {}, None
    selected = _resolve_stage_selection(spec, stages)
    spine_nodes: frozenset[str] = frozenset()
    spine_bridges: frozenset[str] = frozenset()
    if cfg.mode == "full":
        act6_stg = next((s for s in selected if s.is_campaign and s.act_num == 6), None)
        early_stg = next(
            (s for s in selected if (not s.is_campaign) and str(getattr(s, "tier", "")).lower() == "early"),
            None,
        )
        has_early_acts = any(s.is_campaign and s.act_num is not None and 1 <= s.act_num <= 5 for s in selected)
        has_zero_respec = any(s.is_campaign and s.max_respec_from_prev == 0 for s in selected)
        if act6_stg is not None and has_early_acts and has_zero_respec:
            spine_nodes, spine_bridges = _compute_campaign_target_spine(spec, act6_stg, cfg, early_stage=early_stg)
    for st in selected:
        use_prev = prev if (prev is not None and (st.is_campaign or prev.stage_num == st.stage_num - 1)) else None
        use_spine = bool(st.is_campaign and st.act_num is not None and 1 <= st.act_num <= 5)
        sr = optimize_stage(
            spec,
            st,
            prev_result=use_prev,
            config=cfg,
            target_spine_nodes=spine_nodes if use_spine else frozenset(),
            target_spine_bridges=spine_bridges if use_spine else frozenset(),
        )
        results_by_num[st.stage_num] = prev = sr
        if cfg.mode == "full":
            el = float(sr.search_metadata.get("elapsed_s", 0.0))
            print(
                f"[{spec.build_id}] Stage {st.stage_num}/{len(spec.stages)} ({st.name}): {el:.1f}s | "
                f"boss={sr.sim.boss.dps:,.0f} clear={sr.sim.clear.dps:,.0f} ehp={sr.sim.pob_ehp_est:,.0f} "
                f"jewels={len(sr.state.jewels)} ws=({len(sr.state.ws1_nodes)}/{len(sr.state.ws2_nodes)}) legal={sr.sim.legal}",
                flush=True,
            )
    return UnifiedBuildResults(spec, results_by_num, cfg.to_dict())
