"""Unified 10-stage global optimizer shared identically across all PoE2 1.0+ builds.

Zero hardcoded build-specific trees, skills, or gear workarounds — every choice is discovered by
searching the legal space of ``BuildSpec`` + ``StageSpec`` and scoring with
``unified.sim.evaluate_build_state`` while reusing existing ``core/`` engines.
"""

from __future__ import annotations

import copy
import functools
import json
import math
import multiprocessing
import os
import sys
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from sebbuild_poe2.core import campaign_choices as cc
from sebbuild_poe2.core import exact_polish as ep
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import gear_search as gs
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import scoring
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim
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
_TWO_HAND_CLASSES: frozenset[str] = frozenset(
    {"Two Hand Swords", "Two Hand Axes", "Two Hand Maces", "Quarterstaves", "Bows", "Crossbows", "Staves"}
)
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
    return ta.audit_attribute_node_hygiene(ns, graph.adj, graph.eff_nodes, root=root).is_clean


# ===========================================================================
# 1. Multiprocessing Helpers, Config & Lossless JSON Serialization
# ===========================================================================

_FORK_EVAL_FN: Callable[..., Any] | None = None


def _fork_worker_eval(args: tuple[Any, ...]) -> Any:
    assert _FORK_EVAL_FN is not None
    return _FORK_EVAL_FN(*args)


def _fork_worker_eval_score_only(args: tuple[Any, ...]) -> tuple[float, dict[str, Any]] | None:
    assert _FORK_EVAL_FN is not None
    out = _FORK_EVAL_FN(*args)
    return None if out is None else (float(out[0]), {})


def _default_full_workers() -> int:
    return min(24, max(1, (os.cpu_count() or 1) // 4))


class _DeadlineReached(Exception):
    """Sentinel raised on non-baseline evaluations when ``stage_time_budget_s`` expires."""


def _open_fork_pool(eval_fn: Callable[..., Any], max_workers: int) -> Any:
    if max_workers <= 1 or sys.platform != "linux":
        return None
    global _FORK_EVAL_FN
    _FORK_EVAL_FN = eval_fn
    return multiprocessing.get_context("fork").Pool(processes=max_workers)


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
        stage_time_budget_s: float | None = 180.0,
        use_live_pob_feedback: bool = True,
    ) -> OptimizerConfig:
        """Thorough production global search configuration for full 10-stage runs."""
        w = _default_full_workers() if max_workers is None else max(1, int(max_workers))
        return cls(
            "full",
            seed,
            w,
            stage_time_budget_s,
            2,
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
        {**a, "families": list(a["families"]), "values": [float(v) for v in a["values"]]} for a in d["affixes"]
    ]
    for k in ("computed_local", "computed_global"):
        d[k] = {str(mk): float(mv) for mk, mv in d[k].items()}
    if d["implicit_lines_override"] is not None:
        d["implicit_lines_override"] = list(d["implicit_lines_override"])
    if d["implicit_effects_override"] is not None:
        d["implicit_effects_override"] = {str(mk): float(mv) for mk, mv in d["implicit_effects_override"].items()}
    return d


def deserialize_literal_item(data: Mapping[str, Any]) -> im.LiteralItem:
    """Reconstruct a ``core.item_model.LiteralItem`` losslessly from a serialized dict."""
    affs = [
        im.ValidatedAffix(
            str(a["table"]),
            str(a["mod_name"]),
            str(a["gen"]),  # type: ignore[arg-type]
            int(a["level"]),
            tuple(str(f) for f in a.get("families", ())),
            tuple(float(v) for v in a.get("values", ())),
            str(a["text"]),
            int(a.get("affix_tier", 1)),
        )
        for a in data.get("affixes", ())
    ]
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
    )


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
            str(sk["name"]),
            tuple(str(s) for s in sk.get("supports", ())),
            int(sk.get("gem_lv", 20)),
            int(sk.get("quality", 20)),
            frozenset(int(w) for w in sk.get("weapon_sets", (1, 2))),
            str(sk.get("role", "boss")),  # type: ignore[arg-type]
            bool(sk.get("enabled", True)),
            bool(sk.get("is_ascendancy_granted", False)),
            bool(sk.get("primed", False)),
            float(sk.get("channel_s", 0.0)),
            float(sk.get("distance_m", 1.0)),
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
    return ep.StageOptimalityAudit(
        str(d["stage_name"]), float(d["baseline_score"]), c1, c2, c3, c4, p_sw, s_sw, d_sw, pc, sc_f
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
    return StageSpec(
        int(d["stage_num"]),
        str(d["name"]),
        str(d["tier"]),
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
            "results_path": str(sp.results_path),
            "export_dir": str(sp.build_dir),
            "build_dir": str(sp.build_dir),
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
                    "results_path": Path(data["results_path"]) if data.get("results_path") else None,
                    "build_dir": Path(bdir) if bdir else None,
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
    flags = dict.fromkeys(_toks("parry projectile minion totem trap_mine spell warcry"), False)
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
    return flags


def dead_archetype_node_ids(
    spec: BuildSpec, skills: Sequence[sim.EquippedSkill], *, items: Mapping[str, im.LiteralItem] | None = None
) -> frozenset[str]:
    """Return regular passive node IDs whose stats are 100% dead/mismatched for ``spec``, ``skills``, and ``items``."""
    eff_nodes = sim._cached_tree_graph(spec.class_name, "", spec.tree_root).eff_nodes
    flags, al = _active_skill_tags(skills), {w.lower() for w in spec.allowed_weapon_classes}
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
    has_2h = bool(set(spec.allowed_weapon_classes) & _TWO_HAND_CLASSES)
    has_dw = bool(spec.dual_wield_allowed)
    has_1h = any(w not in _TWO_HAND_CLASSES for w in spec.allowed_weapon_classes)
    if items:
        wslots = ("Weapon1", "Weapon2", "Offhand1", "Offhand2")
        eq_cls = {cat.get_base_def(it.base_name).item_class for sl in wslots if (it := items.get(sl)) is not None}
        if eq_cls:
            has_2h = bool(eq_cls & _TWO_HAND_CLASSES)
            has_dw = any(
                (o := items.get(sl)) is not None and cat.get_base_def(o.base_name).item_class in im.WEAPON_CLASSES
                for sl in ("Offhand1", "Offhand2")
            )
            has_1h = any(c in im.WEAPON_CLASSES and c not in _TWO_HAND_CLASSES for c in eq_cls)

    def _dead_line(line: str) -> bool:
        low = line.lower()
        if any(k in low for k in ("parry", "parried", "buckler")) and not flags["parry"]:
            return True
        if any(k in low for k in ("warcry", "warcries", "exerted")) and not flags["warcry"]:
            return True
        if any(k in low for k in ("dual wield", "off hand", "off-hand")) and not has_dw:
            return True
        if ("one handed" in low and not has_1h) or ("two handed" in low and not has_2h):
            return True
        if ("minion" in low and not flags["minion"]) or ("totem" in low and not flags["totem"]):
            return True
        if ("trap" in low or "mine" in low) and "determine" not in low and not flags["trap_mine"]:
            return True
        if "projectile" in low and not (flags["projectile"] or w_has["with bows"] or w_has["crossbow"]):
            return True
        if any(tok in low and not ok for tok, ok in w_has.items()):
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
    has_shield = any(cat.get_base_def(it.base_name).item_class in ("Shields", "Bucklers") for it in items.values())
    has_freeze_consume = any(cat.get_support_effect(sn).biting_frost_consume_more > 1.0 for sn in en_sups)

    dead: set[str] = set()
    for nid in an_set:
        nd = raw.get(nid)
        if not isinstance(nd, Mapping) or not nd.get("isNotable"):
            continue
        nm = str(nd.get("name") or "")
        if nm.startswith("Weapon Mastery:"):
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
    """Enumerate distinct high-value connected ascendancy subtrees of ``<= max_pts`` non-start nodes."""
    if not asc_id or max_pts <= 0:
        return ((),)
    raw = tg.load_raw_tree()["nodes"]
    anodes = {
        str(k): nd for k, nd in raw.items() if isinstance(nd, Mapping) and str(nd.get("ascendancyId") or "") == asc_id
    }
    start = next((k for k, nd in anodes.items() if nd.get("isAscendancyStart")), None)
    if start is None:
        return ((),)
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
        or nd.get("isMultipleChoiceOption")
        or (
            nd.get("isNotable")
            and any(tok in " ".join(str(s) for s in (nd.get("stats") or ())).lower() for tok in _DEAD_ASC_STATIC_TOKS)
        )
    }
    adj = {k: [] for k in anodes if k not in excl}
    for k, nd in anodes.items():
        if k not in excl:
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
    paths: list[tuple[str, ...]] = []
    for k, nd in anodes.items():
        if k not in excl and k != start and k in prev and nd.get("isNotable"):
            p, cur = [], k
            while cur is not None and cur != start:
                p.append(cur)
                cur = prev[cur]
            p.reverse()
            if len(p) <= max_pts:
                paths.append(tuple(p))
    paths.sort(key=lambda p: (len(p), p))

    seen: set[frozenset[str]] = set()
    out: list[tuple[str, ...]] = []

    def _dfs(chosen: frozenset[str], idx: int) -> None:
        if len(out) >= 32:
            return
        if len(chosen) == max_pts:
            if chosen not in seen:
                seen.add(chosen)
                out.append(tuple(_sorted_nodes(chosen)))
            return
        progressed = False
        for j in range(idx, len(paths)):
            u = chosen | frozenset(paths[j])
            if len(chosen) < len(u) <= max_pts:
                progressed = True
                _dfs(u, j + 1)
        if not progressed and chosen and chosen not in seen:
            cs = set(chosen)
            while len(cs) < max_pts:
                fr = [nb for u in (cs | {start}) for nb in adj.get(u, ()) if nb not in cs and nb != start]
                if not fr:
                    break
                cs.add(fr[0])
            if (fs := frozenset(cs)) not in seen:
                seen.add(fs)
                out.append(tuple(_sorted_nodes(fs)))

    _dfs(frozenset(), 0)
    if not out:
        return ((),)
    out.sort(key=lambda t: (-sum(1 for n in t if anodes[n].get("isNotable")), -len(t), t))
    return tuple(out)


def _manifold_weapon_masteries() -> tuple[str, ...]:
    raw = tg.load_raw_tree()["nodes"]
    out = raw.get(sim.NODE_MANIFOLD_MASTER, {}).get("out") or ()
    return tuple(str(n) for n in out if str(raw.get(str(n), {}).get("name") or "").startswith("Weapon Mastery:"))


def _asc_node_granted_skills(asc_nodes: Iterable[str]) -> set[str]:
    raw, out = tg.load_raw_tree()["nodes"], set()
    for nid in asc_nodes:
        nd = raw.get(str(nid))
        if isinstance(nd, Mapping):
            for ln in nd.get("stats") or ():
                if "Grants Skill:" in str(ln):
                    after = str(ln).split("Grants Skill:", 1)[1].strip()
                    if "{" in after and "}" in after:
                        after = after.split("{", 1)[1].split("}", 1)[0].strip()
                    if after:
                        out.add(after)
    return out


_TREE_PROF_FLAGS = _toks(
    "uses_attacks uses_projectiles uses_aoe uses_strikes uses_marks uses_banners uses_heralds "
    "uses_channelling uses_rage uses_bleed uses_impale uses_freeze_chill uses_shock uses_ignite "
    "uses_glory uses_armour uses_evasion uses_es uses_deflection"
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
    if prev_result is None or cap is None or cap <= 0:
        return None
    all_cur = set(state.shared_nodes) | set(state.ws1_nodes) | set(state.ws2_nodes)
    base = copy.copy(state)
    base.travel_map = {k: v for k, v in prev_result.state.travel_map.items() if k in all_cur}
    return max(0, int(cap) - _total_stage_respec(prev_result.state, base))


def _plan_travel_map_for_state(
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
    w1, w2 = sim.resolve_character_stats(empty_st, 1), sim.resolve_character_stats(empty_st, 2)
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
    skill_name: str, stage: StageSpec, cur_s: int, cur_d: int, cur_i: int, *, is_ascendancy_granted: bool = False
) -> int:
    """Return the highest legal gem level for ``skill_name`` whose STR/DEX/INT reqs fit ``(cur_s, cur_d, cur_i)``."""
    sp, max_lv = cat.load_skill_spec(skill_name), _max_gem_lv_for_stage(skill_name, stage.char_lv)
    if is_ascendancy_granted or sp.ascendancy_owner is not None:
        return max_lv
    q = _skill_quality(sp, stage)
    for lv in range(max_lv, sp.min_level - 1, -1):
        ps, pd, pi = gm.calc_per_skill_support_reqs(
            [gm.SkillBarEntry(skill_name, (), lv, q, True, False, frozenset({1, 2}))], stage.char_lv, weapon_set=1
        )
        if ps <= cur_s and pd <= cur_d and pi <= cur_i:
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
            if max(r[0] for r in reqs) <= ls and max(r[1] for r in reqs) <= ld and max(r[2] for r in reqs) <= li:
                break
            lv -= 1
        changed |= lv != eq.gem_lv
        new_sks.append(replace(eq, gem_lv=lv) if lv != eq.gem_lv else eq)
    if not changed:
        return state
    out = copy.copy(state)
    out.skills = tuple(new_sks)
    return out


def _eligible_stage_skills(
    spec: BuildSpec, stage: StageSpec, asc_id: str, asc_nodes: Iterable[str]
) -> list[cat.SkillSpec]:
    granted = _asc_node_granted_skills(asc_nodes)
    return [
        sk
        for sk in cat.legal_skills_for_spec(spec, stage)
        if not sk.is_triggered
        and (
            (sk.ascendancy_owner == asc_id and sk.name in granted)
            if sk.ascendancy_owner is not None
            else sk.tier is not None
        )
    ]


def _score_state_tuple(res: sim.SimResult) -> tuple[int, float, float]:
    return (1 if res.legal else 0, -float(len(res.violations)), float(res.objective))


def _is_strictly_better(cand: sim.SimResult, best: sim.SimResult, tol: float = 1e-7) -> bool:
    if cand.legal != best.legal:
        return cand.legal
    if not cand.legal and len(cand.violations) != len(best.violations):
        return len(cand.violations) < len(best.violations)
    return cand.objective > best.objective + tol


def _total_stage_respec(prev_st: sim.BuildState, cur_st: sim.BuildState) -> int:
    p_all = set(prev_st.shared_nodes) | set(prev_st.ws1_nodes) | set(prev_st.ws2_nodes)
    c_all = set(cur_st.shared_nodes) | set(cur_st.ws1_nodes) | set(cur_st.ws2_nodes)
    kw = {
        "prev_asc_nodes": prev_st.asc_nodes,
        "next_asc_nodes": cur_st.asc_nodes,
        "prev_ws1_nodes": set(prev_st.ws1_nodes),
        "prev_ws2_nodes": set(prev_st.ws2_nodes),
        "next_ws1_nodes": set(cur_st.ws1_nodes),
        "next_ws2_nodes": set(cur_st.ws2_nodes),
    }
    return int(mech.measure_stage_respec(p_all, c_all, prev_st.travel_map, cur_st.travel_map, **kw).respec_points)


# ===========================================================================
# 3. Unified Gear Assembly, Carry-Forward Upgrade & Orthogonal Gear Beam
# ===========================================================================

_RW, _RG, _RP = "Iron Rune (Weapon)", "Greater Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)"
_RE, _RA, _GB, _PB = "Greater Iron Rune (EV/ES)", "Perfect Iron Rune (Armour)", "Greater Body Rune", "Perfect Body Rune"
_RD, _RC, _RS = "Perfect Desert Rune", "Perfect Glacial Rune", "Perfect Storm Rune"
_ST, _IS, _FC = "Soul Core of Tacati", "Idol of Sirrius", "Farrul's Rune of the Chase"

_RUNE_PRESETS: Mapping[tuple[str, str], tuple[tuple[str, ...], ...]] = {
    ("early", "balanced"): ((_RW,), (_RE,), (), (), ()),
    ("early", "res_focus"): ((_RW,), (_RD,), (_RC,), (), (_RS,)),
    ("early", "life_focus"): ((_RW,), (_GB,), (_GB,), (), ()),
    ("mid", "balanced"): ((_RG,), (_RE, _GB), (), (), ()),
    ("mid", "res_focus"): ((_RG,), (_RD, _RC), (), (), (_RS,)),
    ("mid", "life_focus"): ((_RG,), (_GB, _GB), (), (), ()),
    ("late", "balanced"): ((_RP, _RP), (_RA, _PB), (_RD,), (_RC,), (_RS,)),
    ("late", "life_focus"): ((_RP, _RP), (_PB, _PB), (_RD,), (_RC,), (_RS,)),
    ("late", "chaos_focus"): ((_RP, _RP), (_RA, _ST), (_RD,), (_RC,), (_RS,)),
    ("chase", "balanced"): ((_RP, _RP), (_RA, _PB), (_RD, _ST), (_RC, _IS), (_RS, _FC)),
    ("chase", "life_focus"): ((_RP, _RP), (_PB, _PB), (_RD, _ST), (_RC, _PB), (_RS, _FC)),
}


def _assemble_stage_items(
    spec: BuildSpec,
    stage: StageSpec,
    *,
    archetype: str,
    weapon_base: str,
    dual_wield: bool = False,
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
) -> dict[str, im.LiteralItem]:
    """Assemble a 100% Priority-1 & ``core.roll_policy`` legal full gear loadout for ``stage``."""
    u_ov = dict(unique_overrides or {})
    if u_ov.get("Ring1") and u_ov.get("Ring1") == u_ov.get("Ring2"):
        u_ov.pop("Ring2", None)
    u_slots = ("Weapon1", "Offhand3", *_ARMOUR_SLOTS, *_JEWELLERY_SLOTS, "ManaFlask1", "Charm1")
    u_by = {sl: {u.name: u for u in cat.legal_uniques_for_stage(sl, stage, spec)} for sl in u_slots}
    tier, max_lv = stage.tier, min(stage.ilvl_cap, stage.char_lv)

    if stage.is_campaign:
        w_augs = oh_augs = b_augs = h_augs = g_augs = bo_augs = ()
    else:
        w_augs, b_augs, h_augs, g_augs, bo_augs = _RUNE_PRESETS.get(
            (tier, rune_profile), _RUNE_PRESETS.get((tier, "balanced"), ((),) * 5)
        )
        oh_augs = w_augs
        if tier in ("late", "chase") and weapon_style == "tri_ele_crit":
            _GG = "Greater Glacial Rune (Weapon)"
            w_augs = ("Fenumus' Rune of Agony", _GG) if tier == "chase" else (_GG, _GG)
            oh_augs = ("Saqawal's Rune of the Sky", _GG) if tier == "chase" else (_GG, _GG)
        elif tier in ("late", "chase") and rune_profile == "crit_focus":
            w_augs = oh_augs = (_RP, "Soul Core of Ticaba")
        if ci_es_mode and tier in ("late", "chase"):
            _PES = "Perfect Iron Rune (EV/ES)"
            b_augs = (_PES, _PES)
            h_augs = (_PES,) if tier == "late" else (_PES, _RD)
            g_augs = (_RC,) if tier == "late" else (_RC, _IS)
            bo_augs = (_RS,) if tier == "late" else (_RS, _FC)

    suffs: dict[str, tuple[str, ...]] = {}
    if tier not in rp.GENERIC_ONLY_RARE_TIERS:
        gl_s = (
            ("attack_speed", "mana_leech")
            if (need_mana_leech and weapon_style != "tri_ele_crit")
            else ("attack_speed", "crit_chance")
        )
        r1_s = (
            ("all_ele_res", "mana_leech", "fire_res")
            if (need_mana_leech and weapon_style != "tri_ele_crit")
            else ("all_ele_res", "mana_regen", "fire_res")
        )
        r2_s = (
            ("all_ele_res", "int", "mana_regen")
            if ci_es_mode
            else ("all_ele_res", "chaos_res", "life_leech" if need_life_leech else "life_regen")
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

    items: dict[str, im.LiteralItem] = {}
    w_cls = cat.get_base_def(weapon_base).item_class
    if "Weapon1" in u_ov and u_ov["Weapon1"] in u_by["Weapon1"]:
        items["Weapon1"] = u_by["Weapon1"][u_ov["Weapon1"]].builder(tier)
    else:
        items["Weapon1"] = cat.build_stage_rare_item(
            "Weapon1", weapon_base, stage, archetype, augments=w_augs, weapon_style=weapon_style, ci_es_mode=ci_es_mode
        )
    if dual_wield and spec.dual_wield_allowed and w_cls not in _TWO_HAND_CLASSES:
        items["Offhand1"] = cat.build_stage_rare_item(
            "Offhand1",
            weapon_base,
            stage,
            archetype,
            augments=oh_augs,
            weapon_style=weapon_style,
            ci_es_mode=ci_es_mode,
        )

    arm_augs = dict(zip(_ARMOUR_SLOTS, (b_augs, h_augs, g_augs, bo_augs), strict=True))
    for sl in _ARMOUR_SLOTS:
        if sl in u_ov and u_ov[sl] in u_by[sl]:
            items[sl] = u_by[sl][u_ov[sl]].builder(tier)
            continue
        bases = cat.legal_armour_bases(sl, archetype, max_lv) or cat.legal_armour_bases(sl, "ar", max_lv)
        if bases and max_attrs is not None:
            ms, md, mi = max_attrs
            fit = [b for b in bases if b.req_str <= ms and b.req_dex <= md and b.req_int <= mi]
            if not fit:
                alt_a = [b for a in ALL_ARMOUR_ARCHETYPES for b in cat.legal_armour_bases(sl, a, max_lv)]
                fit = sorted(
                    [b for b in alt_a if b.req_str <= ms and b.req_dex <= md and b.req_int <= mi],
                    key=lambda b: (b.req_lv, b.base_armour + b.base_evasion + b.base_es),
                    reverse=True,
                )
            bases = fit or sorted(bases, key=lambda b: (b.req_str + b.req_dex + b.req_int, -b.req_lv))
        if bases:
            items[sl] = cat.build_stage_rare_item(
                sl,
                bases[0].base_name,
                stage,
                archetype,
                augments=arm_augs[sl],
                suffix_tags=suffs.get(sl, ()),
                weapon_style=weapon_style,
                ci_es_mode=ci_es_mode,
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
    r1_b = _pj(ring1_base, rg_p, 0, "Ring")
    for sl, jb in (
        ("Amulet1", _pj(amulet_base, am_p, 0, "Amber Amulet")),
        ("Ring1", r1_b),
        ("Ring2", _pj(ring2_base, rg_p, 1, r1_b)),
        ("Belt1", _pj(belt_base, bl_p, 0, "Rawhide Belt")),
    ):
        an_n = anoint_node if (sl == "Amulet1" and not stage.is_campaign) else None
        an_nm = anoint_name if an_n else None
        if sl in u_ov and u_ov[sl] in u_by[sl]:
            u_it = u_by[sl][u_ov[sl]].builder(tier)
            if an_n:
                u_it.anoint_node, u_it.anoint_name = an_n, an_nm
            items[sl] = u_it
        else:
            items[sl] = cat.build_stage_rare_item(
                sl,
                jb,
                stage,
                archetype,
                suffix_tags=suffs.get(sl, ()),
                anoint_node=an_n,
                anoint_name=an_nm,
                weapon_style=weapon_style,
                ci_es_mode=ci_es_mode,
            )

    for sl in ("ManaFlask1", "Charm1"):
        if sl in u_ov and u_ov[sl] in u_by[sl]:
            items[sl] = u_by[sl][u_ov[sl]].builder(tier)

    if ws3_offhand:
        if ws3_offhand in u_by.get("Offhand3", {}):
            items["Offhand3"] = u_by["Offhand3"][ws3_offhand].builder(tier)
        elif ws3_offhand == "rare_buckler":
            bks = sorted(
                (b for b in cat.all_base_items().values() if b.item_class == "Bucklers" and b.req_lv <= max_lv),
                key=lambda b: (b.req_lv, b.base_evasion),
                reverse=True,
            )
            if bks:
                items["Offhand3"] = cat.build_stage_rare_item("Offhand3", bks[0].base_name, stage, archetype)
        if "Offhand3" in items and "Weapon3" not in items:
            if w_cls not in _TWO_HAND_CLASSES:
                items["Weapon3"] = copy.deepcopy(items["Weapon1"])
                items["Weapon3"].slot = "Weapon3"
            elif one_h := [
                b
                for b in cat.legal_weapon_bases(spec.allowed_weapon_classes, max_lv)
                if b.item_class not in _TWO_HAND_CLASSES
            ]:
                items["Weapon3"] = cat.build_stage_rare_item("Weapon3", one_h[0].base_name, stage, archetype)
    return items


def _repair_late_resistances(
    state: sim.BuildState, archetype: str, *, extra_target_res: Mapping[str, float] | None = None
) -> sim.BuildState:
    if not state.stage.require_ele_res_cap:
        return state
    cur = copy.copy(state)
    cur.items = dict(state.items)
    res, ex = sim.evaluate_build_state(cur), extra_target_res or {}
    tgts = {k: 75.0 + float(ex.get(k, 0.0)) for k in ("fire", "cold", "light")}
    for _ in range(4):
        _, rw = sim.sc.campaign_ledger(cur.stage.char_lv, choices=cur.campaign_choices)
        w1, w2 = res.ws1_stats, res.ws2_stats
        f_g = max(0.0, tgts["fire"] - (min(w1.fire_res_raw, w2.fire_res_raw) + rw.net_res_pct["fire"]))
        c_g = max(0.0, tgts["cold"] - (min(w1.cold_res_raw, w2.cold_res_raw) + rw.net_res_pct["cold"]))
        l_g = max(0.0, tgts["light"] - (min(w1.light_res_raw, w2.light_res_raw) + rw.net_res_pct["lightning"]))
        gaps = sorted([("fire_res", _RD, f_g), ("cold_res", _RC, c_g), ("light_res", _RS, l_g)], key=lambda x: -x[2])
        if gaps[0][2] <= 1e-6:
            return cur
        need_t, need_r, done = gaps[0][0], gaps[0][1], False
        ci_rep = sim.KS_CHAOS_INOCULATION in set(cur.shared_nodes)
        w1_rep = cur.items.get("Weapon1")
        ws_rep = (
            "tri_ele_crit"
            if (w1_rep and w1_rep.computed_local.get("edps", 0.0) > w1_rep.computed_local.get("pdps", 0.0))
            else "phys_crit"
        )
        for sl in ("Helm1", "Gloves1", "Boots1", "BodyArmour1"):
            it = cur.items.get(sl)
            if it is not None and it.rarity == "Rare" and need_r not in it.augments:
                augs = ([*it.augments[:1], need_r] if len(it.augments) < 2 else [need_r, it.augments[1]])[:2]
                cur.items[sl] = cat.build_stage_rare_item(
                    sl,
                    it.base_name,
                    cur.stage,
                    archetype,
                    augments=augs,
                    suffix_tags=(need_t, gaps[1][0], gaps[2][0]),
                    weapon_style=ws_rep,
                    ci_es_mode=ci_rep,
                )
                done = True
                break
        if not done:
            for sl in ("Ring1", "Ring2", "Belt1", "Amulet1"):
                if (it := cur.items.get(sl)) is not None and it.rarity == "Rare":
                    cur.items[sl] = cat.build_stage_rare_item(
                        sl,
                        it.base_name,
                        cur.stage,
                        archetype,
                        suffix_tags=("all_ele_res", need_t, gaps[1][0]),
                        anoint_node=it.anoint_node,
                        anoint_name=it.anoint_name,
                        weapon_style=ws_rep,
                        ci_es_mode=ci_rep,
                    )
                    break
        res = sim.evaluate_build_state(cur)
    return cur


def _build_carry_forward_state(
    prev_result: UnifiedStageResult, stage: StageSpec, config: OptimizerConfig, *, deadline: float | None = None
) -> tuple[sim.BuildState, sim.SimResult] | None:
    """Build a legal upgraded carry-forward candidate from ``prev_result.state`` for ``stage`` (candidate #0)."""
    prev_st = prev_result.state
    cand = copy.copy(prev_st)
    cand.stage, cand.items = stage, copy.deepcopy(prev_st.items)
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
        fit_lv = (
            _max_attr_fitting_gem_lv(eq.name, stage, ps_a, pd_a, pi_a, is_ascendancy_granted=eq.is_ascendancy_granted)
            if is_sp_e
            else _max_gem_lv_for_stage(
                eq.name, stage.char_lv, allow_corrupt_21=(stage.tier == "chase" and eq.role in ("boss", "clear"))
            )
        )
        new_skills.append(
            replace(
                eq,
                gem_lv=max(eq.gem_lv, fit_lv),
                quality=_skill_quality(sp_e, stage),
            )
        )
    cand.skills = tuple(new_skills)
    if stage.asc_pts > _non_start_asc_count(cand.asc_nodes) and cand.spec.allowed_ascendancies:
        if cand.ascendancy_id:
            pan = set(cand.asc_nodes)
            subs = [s for s in _ascendancy_subtrees(cand.ascendancy_id, stage.asc_pts) if pan.issubset(set(s))]
            best_a: tuple[sim.BuildState, sim.SimResult] | None = None
            for sub in subs[: (8 if config.mode == "fast" else len(subs))]:
                ts = copy.copy(cand)
                ts.asc_nodes = sub
                tr = sim.evaluate_build_state(ts)
                if best_a is None or _is_strictly_better(tr, best_a[1], tol=0.0):
                    best_a = (ts, tr)
            if best_a is not None:
                cand = best_a[0]
        else:
            ca, _ = _optimize_ascendancy(cand, config, prev_result=prev_result, deadline=deadline)
            if _non_start_asc_count(ca.asc_nodes) >= _non_start_asc_count(cand.asc_nodes):
                cand = ca

    cur_pts = len(cand.shared_nodes) + max(len(cand.ws1_nodes), len(cand.ws2_nodes), len(cand.ws3_nodes))
    dead_p = dead_archetype_node_ids(cand.spec, cand.skills, items=cand.items)
    has_d = bool(set(cand.shared_nodes) & dead_p) and (
        stage.max_respec_from_prev is None or stage.max_respec_from_prev > 0
    )
    if cur_pts < stage.passive_budget or has_d:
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
        bsh = [n for n in cand.shared_nodes if n not in dead_p] if has_d else list(cand.shared_nodes)
        if not prog.verify_connected(set(bsh), cand.spec.tree_root, g.adj):
            bsh = list(cand.shared_nodes)
        forb = (
            set(scoring.BANNED_PLAYFEEL_KEYSTONES)
            | set(dead_p)
            | set(cand.ws1_nodes)
            | set(cand.ws2_nodes)
            | set(cand.ws3_nodes)
        ) - set(bsh)
        if stage.act_num == 1:
            forb.update(k for k, nd in g.eff_nodes.items() if nd.get("isJewelSocket"))
        tgt = max(len(bsh), stage.passive_budget - max(len(cand.ws1_nodes), len(cand.ws2_nodes), len(cand.ws3_nodes)))
        cand = copy.copy(cand)
        cand.shared_nodes = tuple(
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
        cand.travel_map = _plan_travel_map_for_state(
            cand,
            prev_travel_map=prev_st.travel_map,
            lock_prev_travel=(stage.max_respec_from_prev == 0),
            max_travel_flips=_remaining_travel_flips(prev_result, cand),
            attr_safety_margin=config.attr_safety_margin,
        )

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
    wbs = cat.legal_weapon_bases(cand.spec.allowed_weapon_classes, max_lv)
    fit_w = [wb for wb in wbs if wb.req_str <= cs and wb.req_dex <= cd and wb.req_int <= ci]
    wp = (
        fit_w[0].base_name
        if (w1_c and w1_c.rarity == "Rare" and fit_w)
        else (w1_c.base_name if w1_c else wbs[0].base_name)
    )
    am_nm = cand.items["Amulet1"].anoint_name if "Amulet1" in cand.items else None
    tmpl = _assemble_stage_items(
        cand.spec,
        stage,
        archetype=arch,
        weapon_base=wp,
        dual_wield=_is_dw_equipped(cand.items),
        anoint_node=cand.anoint_node,
        anoint_name=am_nm,
        max_attrs=(cs, cd, ci),
    )

    tier_changed = stage.tier != prev_st.stage.tier
    for sl in _ALL_RARE_SLOTS:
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
        if sl == "Weapon1" and "Offhand1" in tr.items and tr.items["Offhand1"].rarity == "Rare" and "Offhand1" in tmpl:
            tr.items["Offhand1"] = tmpl["Offhand1"]
        if stage.require_ele_res_cap:
            tr = _repair_late_resistances(tr, arch)
        rt = sim.evaluate_build_state(tr)
        need_up = (not stage.is_campaign) and (tier_changed or ni.ilvl > oi.ilvl or len(ni.augments) > len(oi.augments))
        if rt.legal and (_is_strictly_better(rt, res, tol=0.0) or (need_up and rt.objective >= res.objective - 0.02)):
            cand, res = tr, rt
        elif need_up:
            sb = copy.copy(cand)
            sb.items = {
                **cand.items,
                sl: cat.build_stage_rare_item(
                    sl,
                    oi.base_name,
                    stage,
                    arch,
                    augments=ni.augments,
                    anoint_node=oi.anoint_node,
                    anoint_name=oi.anoint_name,
                ),
            }
            sb = _repair_late_resistances(sb, arch) if stage.require_ele_res_cap else sb
            if (rsb := sim.evaluate_build_state(sb)).legal:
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
            )
            tr = copy.copy(cand)
            tr.items = {
                **cand.items,
                **{
                    sl: alt_tmpl[sl]
                    for sl in ("BodyArmour1", "Helmet1", "Gloves1", "Boots1")
                    if sl in alt_tmpl and (sl not in cand.items or cand.items[sl].rarity == "Rare")
                },
            }
            tr = _repair_late_resistances(tr, alt_arch) if stage.require_ele_res_cap else tr
            tr.travel_map = _plan_travel_map_for_state(
                tr,
                prev_travel_map=prev_st.travel_map,
                lock_prev_travel=(stage.max_respec_from_prev == 0),
                max_travel_flips=_remaining_travel_flips(prev_result, tr),
                attr_safety_margin=config.attr_safety_margin,
            )
            rr = sim.evaluate_build_state(tr)
            if (
                rr.legal
                and rr.pob_ehp_est > res.pob_ehp_est
                and (rr.pob_ehp_est >= stage.min_pob_ehp or _is_strictly_better(rr, res, tol=0.0))
            ):
                cand, res, arch = tr, rr, alt_arch
                if res.pob_ehp_est >= stage.min_pob_ehp:
                    break

    if not res.legal:
        cs_st = copy.copy(cand)
        cs_st.skills = prev_st.skills
        return (cs_st, r_s) if (r_s := sim.evaluate_build_state(cs_st)).legal else None
    return cand, res


def _optimize_gear_beam(
    state: sim.BuildState,
    config: OptimizerConfig,
    *,
    prev_travel_map: Mapping[str, str] | None = None,
    deadline: float | None = None,
    return_pool: bool = False,
    ehp_bonus_weight: float = 0.0,
) -> (
    tuple[sim.BuildState, sim.SimResult, str]
    | tuple[sim.BuildState, sim.SimResult, str, list[tuple[sim.BuildState, sim.SimResult, str]]]
):
    """Search weapons, armour archetypes, uniques, runes, WS3 offhand & jewellery via orthogonal beam search."""
    stage, spec = state.stage, state.spec
    max_lv = min(stage.ilvl_cap, stage.char_lv)
    weap_bases = cat.legal_weapon_bases(spec.allowed_weapon_classes, max_lv)
    if not weap_bases:
        br, a0 = sim.evaluate_build_state(state), spec.default_armour_archetypes[0]
        return (state, br, a0, [(state, br, a0)]) if return_pool else (state, br, a0)

    w1_s, w2_s = sim.resolve_character_stats(state, 1), sim.resolve_character_stats(state, 2)
    es, ed, ei = (
        min(w1_s.strength, w2_s.strength) + 35,
        min(w1_s.dexterity, w2_s.dexterity) + 35,
        min(w1_s.intelligence, w2_s.intelligence) + 35,
    )
    fit_w = [b for b in weap_bases if b.req_str <= es and b.req_dex <= ed and b.req_int <= ei]
    lim = 2 if config.mode == "fast" else 4
    cand_wbs = list({b.base_name: b for b in (*fit_w[:lim], *weap_bases[:lim])}.values())
    if (
        (cw := state.items.get("Weapon1"))
        and cw.rarity == "Rare"
        and (cwd := cat.all_base_items().get(cw.base_name))
        and cwd.req_lv <= max_lv
        and cwd.item_class in spec.allowed_weapon_classes
        and all(x.base_name != cwd.base_name for x in cand_wbs)
    ):
        cand_wbs.append(cwd)

    w_modes: list[tuple[str, bool]] = []
    for wb in cand_wbs[: (3 if config.mode == "fast" else 6)]:
        for dw in (False, True) if (spec.dual_wield_allowed and wb.item_class not in _TWO_HAND_CLASSES) else (False,):
            if (wb.base_name, dw) not in w_modes:
                w_modes.append((wb.base_name, dw))

    ci_es_mode = sim.KS_CHAOS_INOCULATION in set(state.shared_nodes)
    archs = (
        (
            ["ev_es", "es"]
            if ci_es_mode
            else list(dict.fromkeys([*spec.default_armour_archetypes[:2], "ar", "ev_es"]))[:3]
        )
        if config.mode == "fast"
        else (["ev_es", "es"] if ci_es_mode else list(ALL_ARMOUR_ARCHETYPES))
    )
    u_slots = (
        ("Weapon1", "BodyArmour1", "Helm1", "Amulet1", "Belt1", "Ring1", "Ring2", "ManaFlask1", "Charm1")
        if config.mode == "full"
        else ("Weapon1", "BodyArmour1", "Helm1", "Amulet1", "Belt1", "Ring1", "Ring2", "Charm1")
    )
    domains: dict[str, list[Any]] = {"archetype": archs, "weapon_mode": w_modes}
    if not stage.is_campaign:
        for sl in u_slots:
            if uq := [u.name for u in cat.legal_uniques_for_stage(sl, stage, spec)]:
                domains[f"u_{sl}"] = [None, *uq[: (2 if config.mode == "fast" else 4)]]
        r_map = {
            "early": ["balanced", "res_focus", "life_focus"],
            "mid": ["balanced", "res_focus", "life_focus"],
            "late": ["balanced", "life_focus", "chaos_focus"],
        }
        domains["rune_profile"] = r_map.get(stage.tier, ["balanced", "life_focus"])
        if stage.tier in ("late", "chase"):
            domains["need_life_leech"] = [False, True]
            domains["weapon_style"] = ["phys_crit", "tri_ele_crit"]
    if sim.NODE_MANIFOLD_MASTER in {str(n) for n in state.asc_nodes}:
        ws3_u = [u.name for u in cat.legal_uniques_for_stage("Offhand3", stage, spec)] if not stage.is_campaign else []
        domains["ws3_offhand"] = [None, "rare_buckler", *ws3_u[:2]]
    if legal_ams := _legal_jewellery_bases("Amulets", max_lv):
        domains["amulet_base"] = legal_ams[: (3 if config.mode == "fast" else 6)]

    max_flips = stage.max_respec_from_prev if (stage.max_respec_from_prev and stage.max_respec_from_prev > 0) else None
    am_nm = state.items["Amulet1"].anoint_name if "Amulet1" in state.items else None

    def _eval_one(cfg_d: dict[str, Any]) -> gs.EvaluatedState:
        arch, (wb, dw) = str(cfg_d["archetype"]), cfg_d["weapon_mode"]
        u_ov = {sl: str(cfg_d[f"u_{sl}"]) for sl in u_slots if cfg_d.get(f"u_{sl}") is not None}
        cand = copy.copy(state)
        a_kw = {
            "archetype": arch,
            "weapon_base": str(wb),
            "dual_wield": bool(dw),
            "unique_overrides": u_ov,
            "amulet_base": cfg_d.get("amulet_base"),
            "need_life_leech": bool(cfg_d.get("need_life_leech", False)),
            "anoint_node": state.anoint_node,
            "anoint_name": am_nm,
            "rune_profile": str(cfg_d.get("rune_profile") or "balanced"),
            "ws3_offhand": cfg_d.get("ws3_offhand"),
            "max_attrs": (es, ed, ei) if stage.tier in rp.GENERIC_ONLY_RARE_TIERS else None,
            "weapon_style": str(cfg_d.get("weapon_style") or "phys_crit"),
            "ci_es_mode": ci_es_mode,
        }
        cand.items = _assemble_stage_items(spec, stage, **a_kw)
        cand = _repair_late_resistances(cand, arch) if stage.require_ele_res_cap else cand
        cand.travel_map = _plan_travel_map_for_state(
            cand,
            prev_travel_map=prev_travel_map,
            lock_prev_travel=(stage.max_respec_from_prev == 0),
            max_travel_flips=max_flips,
            attr_safety_margin=config.attr_safety_margin,
        )
        rc = sim.evaluate_build_state(cand)
        if stage.tier in rp.GENERIC_ONLY_RARE_TIERS and any("attributes (" in v for v in rc.violations):
            cs, cd, ci = _min_ws_attrs(rc)
            cf = _fit_gem_levels_to_attrs(cand, cur_s=cs, cur_d=cd, cur_i=ci)
            if cf is not cand and len((rf := sim.evaluate_build_state(cf)).violations) < len(rc.violations):
                cand, rc = cf, rf
        ehp_b = (ehp_bonus_weight * math.log(max(500.0, rc.pob_ehp_est))) if ehp_bonus_weight > 0.0 else 0.0
        obj = rc.objective + ehp_b - (0.0 if rc.legal else 5.0 * len(rc.violations))
        hr = stage.min_pob_ehp <= 0.0 or rc.pob_ehp_est >= stage.min_pob_ehp * 1.05
        return gs.EvaluatedState(
            state=cfg_d,
            objective=obj,
            hard_ok=rc.legal,
            boss_dps=rc.boss.dps,
            clear_dps=rc.clear.dps,
            expedition_clear_dps=rc.expedition.dps,
            has_survival_headroom=hr,
            diverse_bucket=(arch, cfg_d["weapon_mode"]),
            meta={"build_state": cand, "sim_res": rc},
        )

    pool = _open_fork_pool(_eval_one, config.max_workers)

    def _eval_batch(cfgs: list[dict[str, Any]]) -> list[gs.EvaluatedState | None]:
        if pool is not None and len(cfgs) >= 8:
            if deadline is not None and time.perf_counter() >= deadline:
                return [None for _ in cfgs]
            return list(
                pool.map(
                    _fork_worker_eval, [(c,) for c in cfgs], chunksize=max(1, len(cfgs) // (config.max_workers * 3))
                )
            )
        return [
            None if (deadline is not None and i > 0 and time.perf_counter() >= deadline) else _eval_one(c)
            for i, c in enumerate(cfgs)
        ]

    s0 = {k: v[0] for k, v in domains.items()}
    seeds = [s0, *({**s0, "archetype": a} for a in archs[1 : (3 if config.mode == "fast" else len(archs))])]
    if "weapon_style" in domains and "tri_ele_crit" in domains["weapon_style"] and config.mode == "full":
        te_seed = {**s0, "weapon_style": "tri_ele_crit"}
        if "u_Ring2" in domains and "Original Sin" in domains["u_Ring2"]:
            te_seed["u_Ring2"] = "Original Sin"
        if "u_ManaFlask1" in domains and "Lavianga's Spirits" in domains["u_ManaFlask1"]:
            te_seed["u_ManaFlask1"] = "Lavianga's Spirits"
        if "u_Belt1" in domains and "Mageblood" in domains["u_Belt1"]:
            te_seed["u_Belt1"] = "Mageblood"
        seeds.append(te_seed)
    coupled = (
        [
            ("archetype", "u_BodyArmour1"),
            ("u_BodyArmour1", "u_Belt1"),
            ("u_Ring1", "u_Ring2"),
            ("u_Belt1", "need_life_leech"),
            *(
                [
                    ("weapon_style", "u_Ring1"),
                    ("weapon_style", "u_Ring2"),
                    ("weapon_style", "u_ManaFlask1"),
                    ("archetype", "weapon_style"),
                ]
                if "weapon_style" in domains
                else []
            ),
        ]
        if (not stage.is_campaign and config.mode == "full")
        else []
    )
    is_f = config.mode == "fast"
    bcfg = gs.GearBeamConfig(
        config.beam_rounds,
        1 if is_f else 4,
        1 if is_f else 2,
        1,
        0 if is_f else 1,
        0 if is_f else 2,
        2 if is_f else 6,
        4 if is_f else 16,
    )
    try:
        bres = gs.search_orthogonal_beam(seeds, domains, _eval_batch, coupled_pairs=coupled, config=bcfg)
    finally:
        if pool is not None:
            pool.close()
            pool.join()

    inc_res = sim.evaluate_build_state(state)
    inc_arch = archs[0]
    win = bres.best_overall or (max(bres.all_evaluated, key=lambda e: e.objective) if bres.all_evaluated else None)
    if win is None:
        return (state, inc_res, inc_arch, [(state, inc_res, inc_arch)]) if return_pool else (state, inc_res, inc_arch)
    best_st_g, best_res_g, best_arch_g = win.meta["build_state"], win.meta["sim_res"], str(win.state["archetype"])
    if ehp_bonus_weight <= 0.0 and _is_strictly_better(inc_res, best_res_g, tol=1e-6):
        best_st_g, best_res_g, best_arch_g = state, inc_res, inc_arch
    if return_pool:
        ranked = sorted(
            bres.all_evaluated, key=lambda x: (x.hard_ok, x.meta["sim_res"].pob_ehp_est, x.objective), reverse=True
        )[:16]
        pool_out = [(e.meta["build_state"], e.meta["sim_res"], str(e.state["archetype"])) for e in ranked]
        if inc_res.legal:
            pool_out.insert(0, (state, inc_res, inc_arch))
        return best_st_g, best_res_g, best_arch_g, pool_out
    return best_st_g, best_res_g, best_arch_g


# ===========================================================================
# 4. Ascendancy, Active Skills, Spirit & Persistent Supports, Secondary Supports
# ===========================================================================


def _optimize_ascendancy(
    state: sim.BuildState,
    config: OptimizerConfig,
    *,
    prev_result: UnifiedStageResult | None = None,
    deadline: float | None = None,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Search ALL legal ascendancies in ``spec.allowed_ascendancies`` & legal ``asc_pts`` subtrees."""
    if state.stage.asc_pts <= 0 or not state.spec.allowed_ascendancies:
        st0 = copy.copy(state)
        st0.ascendancy_id, st0.asc_nodes, st0.asc_choices = "", (), {}
        return st0, sim.evaluate_build_state(st0)

    lock_prev = bool(prev_result is not None and state.stage.max_respec_from_prev == 0)
    prev_aid, prev_an = (
        (prev_result.state.ascendancy_id, set(prev_result.state.asc_nodes)) if prev_result else ("", set())
    )
    max_r = state.stage.max_respec_from_prev if prev_result else None
    # Lock chosen ascendancy class once picked in Act 2+ (eliminates Duelist1 -> Duelist2 -> Duelist1 thrashing).
    cand_aids = (
        (prev_aid,) if (prev_aid and prev_aid in state.spec.allowed_ascendancies) else state.spec.allowed_ascendancies
    )
    best_st, best_res, masteries = None, None, _manifold_weapon_masteries()
    prev_tm = prev_result.state.travel_map if prev_result else state.travel_map

    for asc_id in cand_aids:
        subs = list(_ascendancy_subtrees(asc_id, state.stage.asc_pts))
        if lock_prev and prev_an and asc_id == prev_aid:
            subs = [s for s in subs if prev_an.issubset(set(s))] or subs
        elif max_r is not None and prev_an:
            subs = [
                s
                for s in subs
                if (len(prev_an) if (prev_aid and asc_id != prev_aid) else len(prev_an - set(s))) <= max_r
            ] or subs
        for an in subs[:8] if config.mode == "fast" else subs:
            if deadline is not None and best_st is not None and time.perf_counter() >= deadline:
                break
            cand = copy.copy(state)
            cand.ascendancy_id, cand.asc_nodes = asc_id, an
            ch: dict[str, Any] = {"threads_of_chaos_element": "cold"} if sim.NODE_THREADS_OF_CHAOS in an else {}
            if sim.NODE_MANIFOLD_MASTER in an and masteries:
                dm = sim.NODE_MASTERY_CONVICTION if sim.NODE_MASTERY_CONVICTION in masteries else masteries[0]
                ch.update(
                    {"ws1_mastery": dm, "ws2_mastery": dm, "ws3_mastery": "32805" if "32805" in masteries else dm}
                )
            cand.asc_choices, granted = ch, _asc_node_granted_skills(an)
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
                if g_sp.reservation_spirit == 0 and g_sp.is_persistent and g_sp.req_lv_min <= state.stage.char_lv:
                    kept_sks.append(
                        sim.EquippedSkill(
                            g_name,
                            (),
                            _max_gem_lv_for_stage(g_name, state.stage.char_lv),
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
                cand, lock_prev_travel=lock_prev, prev_travel_map=prev_tm, attr_safety_margin=config.attr_safety_margin
            )
            r = sim.evaluate_build_state(cand)
            if not (r.spirit_ledger.is_legal and r.spirit_ws2.is_legal):
                cand, r = _optimize_spirit_and_persistent_supports(cand, config)
            if best_res is None or _is_strictly_better(r, best_res):
                best_st, best_res = cand, r

    if best_st is None or best_res is None:
        return state, sim.evaluate_build_state(state)
    if sim.NODE_MANIFOLD_MASTER in best_st.asc_nodes and masteries:
        has_emp = any(eq.enabled and cat.load_skill_spec(eq.name).is_warcry for eq in best_st.skills)
        ws_ks = (
            ("ws1_mastery", "ws2_mastery", "ws3_mastery") if config.mode == "full" else ("ws1_mastery", "ws2_mastery")
        )
        for wk in ws_ks:
            if deadline is not None and time.perf_counter() >= deadline:
                break
            for m_nid in masteries:
                if (m_nid == sim.NODE_MASTERY_MALICE and not has_emp) or best_st.asc_choices.get(wk) == m_nid:
                    continue
                cand = copy.copy(best_st)
                cand.asc_choices = {**best_st.asc_choices, wk: m_nid}
                if _is_strictly_better((r := sim.evaluate_build_state(cand)), best_res):
                    best_st, best_res = cand, r
    return best_st, best_res


def _optimize_active_skills(
    state: sim.BuildState, config: OptimizerConfig, *, prev_skills: Sequence[sim.EquippedSkill] = ()
) -> tuple[sim.BuildState, sim.SimResult]:
    """Discover optimal Boss/Clear primary attacks, synergies, and 0-Spirit utility skills."""
    eligible = _eligible_stage_skills(state.spec, state.stage, state.ascendancy_id, state.asc_nodes)

    def _is_prim(sk: cat.SkillSpec, spell: bool = False) -> bool:
        if (
            sk.is_persistent
            or sk.is_herald
            or sk.is_warcry
            or sk.is_mark
            or sk.is_banner
            or sk.glory_cost > 0.0
            or sk.requires_frenzy_charges > 0
            or sk.requires_impaled_target
        ):
            return False
        if spell:
            return sk.is_spell
        if not sk.is_attack or sk.special_flags.get("is_reactive_block") or sk.cooldown_s > 0.0 or sk.is_parry_opener:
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
    max_sups, stg = max(0, state.stage.max_links - 1), state.stage

    def _mk(
        sk: cat.SkillSpec, role: sim.SkillRole, ws: frozenset[int], sups: tuple[str, ...] = ()
    ) -> sim.EquippedSkill:
        lv = _max_gem_lv_for_stage(
            sk.name, stg.char_lv, allow_corrupt_21=(stg.tier == "chase" and role in ("boss", "clear"))
        )
        return sim.EquippedSkill(
            sk.name, sups[:max_sups], lv, _skill_quality(sk, stg), ws, role, True, sk.ascendancy_owner is not None
        )

    boss_r, clear_r = [], []
    best_st, best_res = state, sim.evaluate_build_state(state)
    if prev_skills:
        elig_names = {sk.name for sk in eligible}
        carried_non_sp = [
            replace(
                eq,
                supports=tuple(eq.supports[:max_sups]),
                gem_lv=max(eq.gem_lv, _max_gem_lv_for_stage(eq.name, stg.char_lv)),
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
            r_prev = sim.evaluate_build_state(c_prev)
            if _is_strictly_better(r_prev, best_res):
                best_st, best_res = c_prev, r_prev
    for sk in atk_cands:
        cand = copy.copy(state)
        cand.skills = (_mk(sk, "boss", frozenset({1, 2})), *keep_sp)
        res = sim.evaluate_build_state(cand)
        if not (res.boss.mana_ok and res.clear.mana_ok) and max_sups > 0:
            s_pool = ("Efficiency II", "Efficiency I", "Lifetap")
            for sn in sks.datamined_legal_supports(
                sk.name,
                char_lv=stg.char_lv,
                max_support_tier=stg.max_support_tier,
                allow_lineage=stg.allow_lineage,
                candidate_pool=s_pool,
            ):
                tc = copy.copy(cand)
                tc.skills = (_mk(sk, "boss", frozenset({1, 2}), (sn,)), *keep_sp)
                if _is_strictly_better((tr := sim.evaluate_build_state(tc)), res, tol=0.0):
                    cand, res = tc, tr
        used = cand.skills[0].supports if cand.skills else ()
        boss_r.append((res.boss.dps, int(res.boss.mana_ok), sk, used))
        clear_r.append((res.clear.dps + 0.5 * res.expedition.dps, int(res.clear.mana_ok), sk, used))
        if (stg.is_campaign or not sk.resets_channel_each_cast) and _is_strictly_better(res, best_res):
            best_st, best_res = cand, res

    boss_r.sort(key=lambda x: (x[1], x[0]), reverse=True)
    clear_r.sort(
        key=lambda x: (x[1], 0 if (not stg.is_campaign and x[2].resets_channel_each_cast) else 1, x[0]), reverse=True
    )
    tk = 2 if config.mode == "fast" else 5
    top_b, top_c = [(sk, s) for _, _, sk, s in boss_r[:tk]], [(sk, s) for _, _, sk, s in clear_r[:tk]]
    cmap = {sk.name: (sk, s) for _, _, sk, s in boss_r}
    for eq in prev_skills:
        if eq.enabled and eq.name in cmap and eq.role in ("boss", "clear"):
            for lst in (top_b, top_c):
                if all(x[0].name != eq.name for x in lst):
                    lst.append(cmap[eq.name])

    for b_sk, b_s in top_b:
        for c_sk, c_s in top_c:
            if b_sk.name == c_sk.name:
                continue
            cded = tuple(s for s in c_s if s not in set(b_s))
            for c_ws in (frozenset({1, 2}), frozenset({1})):
                cand = copy.copy(state)
                cand.skills = (_mk(b_sk, "boss", frozenset({2}), b_s), _mk(c_sk, "clear", c_ws, cded), *keep_sp)
                if _is_strictly_better((r := sim.evaluate_build_state(cand)), best_res):
                    best_st, best_res = cand, r

    cur_n = {eq.name for eq in best_st.skills}
    for sk in eligible:
        is_u = (
            sk.reservation_spirit == 0
            and not sk.is_persistent
            and (sk.is_warcry or sk.is_mark or sk.glory_cost > 0.0 or sk.weakness_hp_pct > 0.0 or sk.is_parry_opener)
        )
        if not is_u or sk.name in cur_n or (sk.is_parry_opener and "Offhand3" not in best_st.items):
            continue
        role: sim.SkillRole = (
            "warcry" if sk.is_warcry else ("mark" if sk.is_mark else ("banner" if sk.is_banner else "utility"))
        )
        cand = copy.copy(best_st)
        cand.skills = (*best_st.skills, _mk(sk, role, frozenset({3}) if sk.is_parry_opener else frozenset({2})))
        if _is_strictly_better((r := sim.evaluate_build_state(cand)), best_res, tol=0.02):
            best_st, best_res = cand, r
            cur_n.add(sk.name)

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
    return best_st, best_res


def _optimize_spirit_and_persistent_supports(
    state: sim.BuildState, config: OptimizerConfig
) -> tuple[sim.BuildState, sim.SimResult]:
    """Search additive Spirit skills, 30<->30 & 60<->30+30 swaps, per-WS Spirit splits, and persistent supports."""
    stg = state.stage
    eligible = _eligible_stage_skills(state.spec, stg, state.ascendancy_id, state.asc_nodes)
    pool = [
        sk
        for sk in eligible
        if not sk.is_meta and (sk.reservation_spirit > 0 or (sk.is_persistent and sk.ascendancy_owner is not None))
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
        c.skills = (*non_sp, *sp_l)
        return c, sim.evaluate_build_state(c)

    sp_ok = lambda r: r.spirit_ledger.is_legal and r.spirit_ws2.is_legal
    sp_rem = lambda r: min(r.spirit_ledger.unreserved_spirit, r.spirit_ws2.unreserved_spirit)
    sp_rem_ws = lambda r: (r.spirit_ledger.unreserved_spirit, r.spirit_ws2.unreserved_spirit)
    best_st, best_res = _ev(cur)

    # Step 0: Repair Spirit over-reservation
    while cur and not sp_ok(best_res):
        for i, eq in enumerate(cur):
            if ps := [s for s in eq.supports if s in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS]:
                cur[i] = replace(eq, supports=tuple(s for s in eq.supports if s != ps[-1]))
                best_st, best_res = _ev(cur)
                break
        else:
            drops = [
                ([x for k, x in enumerate(cur) if k != i], *_ev([x for k, x in enumerate(cur) if k != i]))
                for i in range(len(cur))
            ]
            cur, best_st, best_res = max(drops, key=lambda t: _score_state_tuple(t[2]))

    # Step A: Additive Spirit search (both shared WS1+WS2 and per-WS leftover capacity!)
    gains, rej = {}, set()
    for rnd in range(5):
        used, (rem1, rem2), best_a = {eq.name for eq in cur}, sp_rem_ws(best_res), None
        rem_max = max(rem1, rem2)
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
                cst, cres = _ev([*cur, eq_c])
                if cres.skill_slots_used > cres.skill_slots_max or not sp_ok(cres):
                    continue
                gains[sk.name] = max(gains.get(sk.name, -1e9), cres.objective - best_res.objective)
                if _is_strictly_better(cres, best_res, tol=1e-5) and (
                    best_a is None or _is_strictly_better(cres, best_a[2], tol=0.0)
                ):
                    best_a = (eq_c, cst, cres)
                elif (
                    config.mode == "fast"
                    and rnd == 0
                    and ws_c == frozenset({1, 2})
                    and cres.objective - best_res.objective <= 1e-5
                ):
                    rej.add(sk.name)
        if best_a is None:
            break
        cur.append(best_a[0])
        best_st, best_res = best_a[1], best_a[2]

    # Step B: 1-for-1, 60->30+30, and 30+30->60 Spirit swaps
    sw_p = pool if config.mode == "full" else sorted(pool, key=lambda sk: gains.get(sk.name, -1e9), reverse=True)[:6]
    c30, c60 = [sk for sk in sw_p if sk.reservation_spirit == 30], [sk for sk in sw_p if sk.reservation_spirit == 60]
    for _ in range(1 if config.mode == "fast" else 4):
        cur_n, rem, trials, imp = {eq.name for eq in cur}, sp_rem(best_res), [], False
        for i, eq in enumerate(cur):
            if (esp := cat.load_skill_spec(eq.name).reservation_spirit) <= 0:
                continue
            trials.extend(
                [*cur[:i], _mk(alt), *cur[i + 1 :]]
                for alt in sw_p
                if alt.name not in cur_n and alt.reservation_spirit <= esp + rem
            )
            if esp == 60:
                a30 = [sk for sk in c30 if sk.name not in cur_n]
                trials.extend(
                    [*(x for k, x in enumerate(cur) if k != i), _mk(a30[a]), _mk(a30[b])]
                    for a in range(len(a30))
                    for b in range(a + 1, len(a30))
                )
        i30 = [i for i, eq in enumerate(cur) if cat.load_skill_spec(eq.name).reservation_spirit == 30]
        trials.extend(
            [*(x for k, x in enumerate(cur) if k not in (i30[a], i30[b])), _mk(alt)]
            for a in range(len(i30))
            for b in range(a + 1, len(i30))
            for alt in c60
            if alt.name not in cur_n
        )
        for tr in trials:
            cst, cres = _ev(tr)
            if (
                cres.skill_slots_used <= cres.skill_slots_max
                and sp_ok(cres)
                and _is_strictly_better(cres, best_res, tol=1e-5)
            ):
                cur, best_st, best_res, imp = tr, cst, cres, True
                break
        if not imp:
            break

    # Step B4: Generic WS1 Clear vs WS2 Boss Spirit split
    for i, eq in enumerate(list(cur) if config.mode == "full" else ()):
        sp_eq = cat.load_skill_spec(eq.name)
        if eq.weapon_sets != frozenset({1, 2}) or sp_eq.reservation_spirit <= 0:
            continue
        cur_n, best_sp = {x.name for x in cur}, None
        for p_ws, a_ws in ((frozenset({1}), frozenset({2})), (frozenset({2}), frozenset({1}))):
            avail = (
                best_res.spirit_ws2 if 2 in a_ws else best_res.spirit_ledger
            ).unreserved_spirit + sp_eq.reservation_spirit
            for alt in pool:
                if alt.name in cur_n or not (0 < alt.reservation_spirit <= avail + 1e-6):
                    continue
                if (2 in a_ws and alt.is_herald) or (1 in a_ws and not alt.is_herald and not sp_eq.is_herald):
                    continue
                tr = [*cur[:i], replace(eq, weapon_sets=p_ws), *cur[i + 1 :], _mk(alt, ws=a_ws)]
                cst, cres = _ev(tr)
                if (
                    cres.skill_slots_used <= cres.skill_slots_max
                    and sp_ok(cres)
                    and _is_strictly_better(cres, best_res, tol=0.005)
                    and (best_sp is None or _is_strictly_better(cres, best_sp[2], tol=0.0))
                ):
                    best_sp = (tr, cst, cres)
        if best_sp is not None:
            cur, best_st, best_res = best_sp

    # Step C: Attach persistent Spirit supports using per-WS leftover Spirit (`rem1`, `rem2`)
    max_sups = max(0, stg.max_links - 1)
    for _ in range(6 if (cur and max_sups > 0) else 0):
        rem1, rem2 = sp_rem_ws(best_res)
        if max(rem1, rem2) < 10.0 - 1e-6:
            break
        used_ps = {sn for eq in cur for sn in eq.supports if sn in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS}
        best_m: tuple[list[sim.EquippedSkill], sim.BuildState, sim.SimResult] | None = None
        for hi, heq in enumerate(cur):
            if len(heq.supports) >= max_sups or not cat.load_skill_spec(heq.name).is_persistent:
                continue
            host_rem = min(
                rem1 if 1 in heq.weapon_sets else 1e9,
                rem2 if 2 in heq.weapon_sets else 1e9,
            )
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
            for psn in l_ps:
                if (
                    psn in heq.supports
                    or psn in used_ps
                    or float(mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS[psn]["spirit"]) > host_rem + 1e-6
                ):
                    continue
                tr = [*cur[:hi], replace(heq, supports=(*heq.supports, psn)), *cur[hi + 1 :]]
                cst, cres = _ev(tr)
                if not sp_ok(cres):
                    continue
                cw1, bw1 = cres.ws1_stats, best_res.ws1_stats
                cw2, bw2 = cres.ws2_stats, best_res.ws2_stats
                s_gain = (
                    cres.legal == best_res.legal
                    and len(cres.violations) == len(best_res.violations)
                    and cres.objective >= best_res.objective - 1e-6
                    and (
                        cw1.mana_regen_s > bw1.mana_regen_s + 0.1
                        or cw2.mana_regen_s > bw2.mana_regen_s + 0.1
                        or cw1.life_regen_s > bw1.life_regen_s + 0.1
                        or cw2.life_regen_s > bw2.life_regen_s + 0.1
                        or cw1.life_on_kill_pct > bw1.life_on_kill_pct + 0.1
                        or cw1.accuracy > bw1.accuracy + 1.0
                        or cw2.accuracy > bw2.accuracy + 1.0
                    )
                )
                if (_is_strictly_better(cres, best_res, tol=1e-4) or s_gain) and (
                    best_m is None or _is_strictly_better(cres, best_m[2], tol=0.0)
                ):
                    best_m = (tr, cst, cres)
        if best_m is None:
            break
        cur, best_st, best_res = best_m

    # Step D: Drop any zero-gain or unenabled persistent Spirit skill (e.g., lingering after support swap)
    while cur:
        dropped = False
        for i, eq in enumerate(cur):
            if eq.supports:
                continue
            tr = [x for k, x in enumerate(cur) if k != i]
            cst, cres = _ev(tr)
            same_leg = cres.legal == best_res.legal and len(cres.violations) <= len(best_res.violations)
            if (
                (cres.legal and not best_res.legal)
                or (len(cres.violations) < len(best_res.violations))
                or (same_leg and cres.objective >= best_res.objective - 1e-6)
            ):
                cur, best_st, best_res, dropped = tr, cst, cres, True
                break
        if not dropped:
            break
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
    non_sp = tuple(k for k in cat._support_catalog() if k not in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS)
    for idx, eq in enumerate(cur_st.skills):
        if not eq.enabled or not (
            eq.role in ("warcry", "mark", "utility", "herald") or (eq.role == "spirit" and eq.is_ascendancy_granted)
        ):
            continue
        chosen = list(eq.supports)
        ls = sks.datamined_legal_supports(
            eq.name,
            char_lv=stg.char_lv,
            max_support_tier=stg.max_support_tier,
            allow_lineage=stg.allow_lineage,
            candidate_pool=non_sp,
        )
        while len(chosen) < max_sups and ls:
            best_a: tuple[str, sim.BuildState, sim.SimResult] | None = None
            for sn in ls:
                if sn in chosen:
                    continue
                tr = copy.copy(cur_st)
                tr.skills = (*cur_st.skills[:idx], replace(eq, supports=(*chosen, sn)), *cur_st.skills[idx + 1 :])
                if (r := sim.evaluate_build_state(tr)).legal and _is_strictly_better(
                    r, best_a[2] if best_a else cur_res, tol=1e-5
                ):
                    best_a = (sn, tr, r)
            if best_a is None:
                break
            chosen.append(best_a[0])
            cur_st, cur_res = best_a[1], best_a[2]
    return cur_st, cur_res


# ===========================================================================
# 5. Jewels, Anoints, Hygiene & Exact Passive Tree + WS Split
# ===========================================================================

_J_TOKS = _toks(
    "life es evasion armour crit attack speed phys melee ele dagger sword aoe mana acc rare_unique leech cdr"
)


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
    return (3, 0.55 - d) if stage.tier == "mid" else ((3, 0.65 - d) if stage.tier == "late" else (3, 0.75 - d))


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


def _build_unique_jewel_candidates(
    state: sim.BuildState, sid: str, tk: str, rq: float, used: set[str], cfg: OptimizerConfig
) -> list[je.Jewel]:
    if state.stage.tier not in ("late", "chase"):
        return []
    cands: list[je.Jewel] = []
    if "Prism of Belief" not in used:
        mb = 3 if state.stage.tier == "chase" else 2
        for pn in list(dict.fromkeys(e.name for e in state.skills if e.enabled and e.role in ("boss", "clear")))[:2]:
            for b in (mb, max(1, mb - 1)):
                if not rp.validate_jewel_roll_realism(pj := je.PrismOfBeliefJewel(pn, b, sid), tk):
                    cands.append(pj)
                    break
    if "Against the Darkness" not in used:
        pairs = [
            ("notable_extra_cold", "small_flat_life"),
            ("notable_extra_lightning", "small_flat_life"),
            ("notable_extra_fire", "small_flat_life"),
            ("notable_extra_chaos", "small_flat_life"),
            ("notable_extra_cold", "notable_extra_lightning"),
            ("notable_spirit", "notable_extra_cold"),
            ("notable_extra_chaos", "small_chaos_res"),
        ]
        for k1, k2 in pairs[: (3 if cfg.mode == "fast" else len(pairs))]:
            if (s1 := je.AGAINST_THE_DARKNESS_MODS.get(k1)) and (s2 := je.AGAINST_THE_DARKNESS_MODS.get(k2)):
                v1, v2 = (
                    float(round(s1.min_val + (s1.max_val - s1.min_val) * rq)),
                    float(round(s2.min_val + (s2.max_val - s2.min_val) * rq)),
                )
                aj = je.AgainstTheDarknessJewel(
                    sid, (je.AgainstTheDarknessModRoll(k1, v1), je.AgainstTheDarknessModRoll(k2, v2))
                )
                if not rp.validate_jewel_roll_realism(aj, tk):
                    cands.append(aj)
    if "Heart of the Well" not in used:
        combos = [
            (("extra_cold", "attack_speed_presence"), ("crit_damage_bonus", "attack_speed")),
            (("extra_lightning", "skill_speed"), ("crit_damage_bonus", "crit_chance")),
            (("extra_chaos", "attack_speed_presence"), ("crit_damage_bonus", "movement_speed")),
            (("extra_fire", "skill_speed"), ("attack_speed", "life_regen_rate")),
            (("evasion_body_armour", "es_body_armour"), ("crit_damage_bonus", "movement_speed")),
            (("armour_body_armour", "extra_fire"), ("attack_speed", "life_regen_rate")),
        ]
        for pks, sks_h in combos[: (2 if cfg.mode == "fast" else len(combos))]:
            ps = [
                je.HeartOfTheWellModRoll(k, float(round(m.min_val + (m.max_val - m.min_val) * rq)))
                for k in pks
                if (m := je.HEART_OF_THE_WELL_PREFIXES.get(k))
            ]
            ss = [
                je.HeartOfTheWellModRoll(k, float(round(m.min_val + (m.max_val - m.min_val) * rq)))
                for k in sks_h
                if (m := je.HEART_OF_THE_WELL_SUFFIXES.get(k))
            ]
            if (
                len(ps) == len(pks)
                and len(ss) == len(sks_h)
                and not rp.validate_jewel_roll_realism(hj := je.HeartOfTheWellJewel(sid, tuple(ps), tuple(ss)), tk)
            ):
                cands.append(hj)
    if cfg.mode == "full":
        ec = float(rp.TIME_LOST_EFFECT_CAP.get(state.stage.tier, 10.0))
        ev = float(int(min(ec, max(5.0, ec - 1.0))))
        for bt in ("Emerald", "Ruby", "Sapphire"):
            if not rp.validate_jewel_roll_realism(tj := je.TimeLostJewel(bt, sid, "medium", ev, ev), tk):  # type: ignore[arg-type]
                cands.append(tj)
    return cands


def _optimize_jewels(state: sim.BuildState, config: OptimizerConfig) -> tuple[sim.BuildState, sim.SimResult]:
    stage, geom = state.stage, je.get_default_geometry()
    alloc = {str(n) for n in (*state.shared_nodes, *state.ws1_nodes, *state.ws2_nodes)}
    sockets = _sorted_nodes(alloc & geom.regular_jewel_sockets)
    if not sockets or stage.act_num == 1:
        st0 = copy.copy(state)
        st0.jewels = {}
        return st0, sim.evaluate_build_state(st0)

    tk = f"act{stage.act_num}" if stage.act_num is not None else stage.tier
    mm, rq = _jewel_budget_for_stage(stage)
    pool, cur_st = je.load_standard_rare_jewel_pool(), copy.copy(state)
    cur_st.jewels = {}
    cur_res, used_fam = sim.evaluate_build_state(cur_st), set()
    for sid in sockets:
        best_j, best_r = None, cur_res
        for bt in ("Ruby", "Emerald", "Sapphire"):
            bmap, scored = pool.get(bt, {}), []
            for mk in [k for k in bmap if any(t in k for t in _J_TOKS)][: (10 if config.mode == "fast" else 24)]:
                sm = bmap[mk]
                v = round(sm.min_val + (sm.max_val - sm.min_val) * rq, 2)
                v = float(int(v)) if sm.max_val - sm.min_val >= 2.0 else v
                jw = je.recompute_standard_rare_jewel(
                    je.StandardRareJewel(bt, sid, (je.RareJewelMod(mk, v, sm.affix_type, rq),))
                )
                if rp.validate_jewel_roll_realism(jw, tk):
                    continue
                tr = copy.copy(cur_st)
                tr.jewels = {**cur_st.jewels, sid: jw}
                r = sim.evaluate_build_state(tr)
                scored.append((r.objective - (0.0 if r.legal else 5.0 * len(r.violations)), jw.mods[0]))
            scored.sort(key=lambda x: -x[0])
            chosen, pc, sc_c = [], 0, 0
            for _, mc in scored:
                if (
                    len(chosen) >= mm
                    or (mc.affix_type == "prefix" and pc >= 2)
                    or (mc.affix_type == "suffix" and sc_c >= 2)
                ):
                    continue
                ct = je.recompute_standard_rare_jewel(je.StandardRareJewel(bt, sid, (*chosen, mc)))
                if not rp.validate_jewel_roll_realism(ct, tk):
                    chosen, pc, sc_c = (
                        list(ct.mods),
                        pc + (mc.affix_type == "prefix"),
                        sc_c + (mc.affix_type != "prefix"),
                    )
            if chosen and not rp.validate_jewel_roll_realism(
                jf := je.recompute_standard_rare_jewel(je.StandardRareJewel(bt, sid, tuple(chosen))), tk
            ):
                tr = copy.copy(cur_st)
                tr.jewels = {**cur_st.jewels, sid: jf}
                if best_j is None or _is_strictly_better((r := sim.evaluate_build_state(tr)), best_r, tol=0.0):
                    best_j, best_r = jf, sim.evaluate_build_state(tr) if best_j is None else r
        for uj in _build_unique_jewel_candidates(cur_st, sid, tk, rq, used_fam, config):
            jm = {**cur_st.jewels, sid: uj}
            if je.validate_jewel_loadout(list(jm.values()), tier=stage.tier, allocated_nodes=alloc, geom=geom).valid:
                tr = copy.copy(cur_st)
                tr.jewels = jm
                r = sim.evaluate_build_state(tr)
                if best_j is None or _is_strictly_better(r, best_r, tol=1e-5):
                    best_j, best_r = uj, r
        if best_j is not None:
            cur_st = copy.copy(cur_st)
            cur_st.jewels, cur_res = {**cur_st.jewels, sid: best_j}, best_r
            if getattr(best_j, "unique_limit", None) == 1:
                used_fam.add(best_j.family)
    return cur_st, cur_res


def _optimize_anoint(
    state: sim.BuildState, config: OptimizerConfig, node_stats: Mapping[str, Mapping[str, float]]
) -> tuple[sim.BuildState, sim.SimResult]:
    if state.stage.is_campaign or "Amulet1" not in state.items:
        return state, sim.evaluate_build_state(state)
    geom = je.get_default_geometry()
    alloc = set(state.shared_nodes) | set(state.ws1_nodes) | set(state.ws2_nodes) | set(state.ws3_nodes)
    dead = dead_archetype_node_ids(state.spec, state.skills, items=state.items)
    ws1, wl = sim.resolve_character_stats(state, 1), " ".join(state.spec.allowed_weapon_classes).lower()
    ew = 2.0 if state.stage.min_pob_ehp > 0.0 else 0.6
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
    )
    cands = sorted(
        (
            (sum(w * sd.get(k, 0.0) for k, w in w_pairs), str(nid), str(nd.get("name", nid)))
            for nid, nd in geom.anointable_notables.items()
            if str(nid) not in alloc
            and str(nid) not in dead
            and str(nid) not in scoring.BANNED_PLAYFEEL_KEYSTONES
            and (sd := node_stats.get(str(nid)))
        ),
        key=lambda x: -x[0],
    )
    top_n = 12 if config.mode == "fast" else (24 if state.stage.tier in ("early", "mid") else 48)
    best_st, best_res = state, sim.evaluate_build_state(state)
    for mag, sid, nm in cands[:top_n]:
        if mag <= 0.0:
            break
        cand = copy.copy(state)
        cand.anoint_node = sid
        am = copy.copy(state.items["Amulet1"])
        am.anoint_node, am.anoint_name = sid, nm
        cand.items = {**state.items, "Amulet1": am}
        if _is_strictly_better((r := sim.evaluate_build_state(cand)), best_res, tol=1e-5):
            best_st, best_res = cand, r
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
    forb_s = ({str(n) for n in forbidden_nodes} - {str(root)}) - req_s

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
    if _hyg(cur) == 0 and len(cur) >= budget:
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
            q_sp: deque[tuple[str, tuple[str, ...]]] = deque([(eps[0], ())])
            seen_sp, shorter = {eps[0]}, None
            while q_sp and shorter is None:
                u, path = q_sp.popleft()
                if len(path) >= len(comp):
                    continue
                for nb in graph.adj.get(u, ()):
                    if nb == eps[1]:
                        shorter = path
                        break
                    if (
                        nb not in seen_sp
                        and nb not in forb_s
                        and nb not in comp
                        and nb != str(root)
                        and _sock_ok(nb, 999)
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

    while len(cur) < budget and (
        clean := [n for n in _frontier(cur) if not ta.is_attribute_node(n, graph.eff_nodes) and _hyg(cur | {n}) == 0]
    ):
        cur.add(max(clean, key=lambda n: (weights.get(n, 0.0), -_node_sort_key(n))))
    return _sorted_nodes(cur)


def _optimize_passive_tree(
    state: sim.BuildState,
    config: OptimizerConfig,
    *,
    prev_result: UnifiedStageResult | None = None,
    deadline: float | None = None,
    extra_required_nodes: Sequence[str] = (),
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

    dead = dead_archetype_node_ids(spec, state.skills, items=state.items)
    if stage.is_campaign and not any("bow" in w.lower() for w in spec.allowed_weapon_classes):
        dead |= dead_archetype_node_ids(spec, (), items=state.items)
    forb = set(scoring.BANNED_PLAYFEEL_KEYSTONES) | set(dead)
    if stage.act_num == 1:
        forb.update(nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket"))

    prev_sh, prev_tm = (prev_result.state.shared_nodes, prev_result.state.travel_map) if prev_result else ((), None)
    lock_prev = bool(prev_result and stage.max_respec_from_prev == 0)
    bounded = bool(prev_result and stage.max_respec_from_prev and prev_sh)
    if lock_prev:
        req_nodes: tuple[str, ...] = prev_sh
    elif bounded:
        # Bounded respec (`max_respec_from_prev > 0`): do NOT lock 100% of `prev_sh`! Only enforce budget in `_eval_nodes`.
        req_nodes = ()
    else:
        req_nodes = ()

    if extra_required_nodes:
        req_nodes = tuple(_sorted_nodes((*req_nodes, *extra_required_nodes)))
    pw1, pw2 = (
        (prev_result.state.ws1_nodes, prev_result.state.ws2_nodes)
        if (prev_result and stage.max_respec_from_prev is not None)
        else ((), ())
    )
    sh_budget = max(len(req_nodes), stage.passive_budget - max(len(pw1), len(pw2)))
    forb = (forb - set(req_nodes)) | set(pw1) | set(pw2)
    max_s = 0 if stage.act_num == 1 else None
    eval_n, inc = [0], [None]

    def _eval_nodes(nl: list[str]) -> tuple[float, dict[str, Any]]:
        if eval_n[0] > 0 and deadline is not None and time.perf_counter() >= deadline:
            raise _DeadlineReached()
        eval_n[0] += 1
        c = copy.copy(state)
        c.shared_nodes, c.ws1_nodes, c.ws2_nodes = tuple(nl), pw1, pw2
        c.jewels = _sync_socket_jewels(c)
        c.travel_map = _plan_travel_map_for_state(
            c,
            prev_travel_map=prev_tm,
            lock_prev_travel=lock_prev,
            max_travel_flips=_remaining_travel_flips(prev_result, c) if bounded else None,
            attr_safety_margin=config.attr_safety_margin,
        )
        r = sim.evaluate_build_state(c)
        respec_pen = 0.0
        if bounded and prev_result and stage.max_respec_from_prev is not None:
            over = _total_stage_respec(prev_result.state, c) - int(stage.max_respec_from_prev)
            if over > 0:
                respec_pen = 25.0 * over
        sc_v = r.objective - (0.0 if r.legal else 3.0 * len(r.violations)) - respec_pen
        if inc[0] is None or sc_v > inc[0][0]:
            inc[0] = (sc_v, list(nl))
        return (sc_v, {"state": c, "res": r})

    def _make_delta(base_nodes: list[str]):
        bs = copy.copy(state)
        bs.shared_nodes, bs.ws1_nodes, bs.ws2_nodes = tuple(base_nodes), (), ()
        bs.travel_map = _plan_travel_map_for_state(
            bs, prev_travel_map=prev_tm, lock_prev_travel=lock_prev, attr_safety_margin=config.attr_safety_margin
        )
        w1, w2, br = (
            sim.resolve_character_stats(bs, 1),
            sim.resolve_character_stats(bs, 2),
            sim.evaluate_build_state(bs),
        )
        rs, rd, ri = _calc_required_attrs(bs)
        ds, dd, di = (
            rs + config.attr_safety_margin > min(w1.strength, w2.strength),
            rd + config.attr_safety_margin > min(w1.dexterity, w2.dexterity),
            ri + config.attr_safety_margin > min(w1.intelligence, w2.intelligence),
        )
        b0 = (
            max(1.0, br.boss.dps),
            max(1.0, br.clear.dps),
            max(1.0, br.expedition.dps),
            max(1.0, w1.max_life + w1.max_es),
            max(1.0, br.pob_ehp_est),
            max(1.0, w1.mana_regen_s),
        )
        ok = _toks("inc_phys inc_attack inc_melee inc_generic_dmg inc_dagger inc_sword inc_two_hand inc_ele")

        def _delta(dm: Mapping[str, float]) -> Mapping[str, float]:
            g = dm.get
            d_at = 5.0 * (
                ds * g("str", 0.0) + dd * g("dex", 0.0) + di * g("int", 0.0) + (ds or dd or di) * g("all_attr", 0.0)
            )
            d_off = (
                d_at
                + sum(g(k, 0.0) for k in ok)
                + 1.6 * (g("attack_speed", 0.0) + g("skill_speed", 0.0))
                + 0.7 * g("crit_chance_inc", 0.0)
                + 1.1 * (g("crit_multi", 0.0) + g("crit_dmg_bonus", 0.0))
                + 0.4 * g("acc_pct", 0.0)
            )
            d_cl = 0.6 * g("inc_aoe", 0.0) + 0.8 * g("move_speed", 0.0)
            d_df = (
                1.5 * (g("life_pct", 0.0) + g("armour_to_ele", 0.0))
                + 0.15 * g("life_flat", 0.0)
                + 1.2 * (g("es_pct", 0.0) + g("ev_to_deflect", 0.0))
                + 0.9 * (g("evasion_pct", 0.0) + g("armour_pct", 0.0))
                + 2.0 * g("all_ele_res", 0.0)
                + 0.8 * (g("fire_res", 0.0) + g("cold_res", 0.0) + g("light_res", 0.0))
            )
            d_m = (
                g("mana_regen_pct", 0.0)
                + 0.6 * g("mana_pct", 0.0)
                + 2.0 * g("cost_efficiency", 0.0)
                + 3.0 * g("phys_mana_leech", 0.0)
            )
            return {
                "boss_dps": b0[0] * max(0.1, 1.0 + d_off / 250.0),
                "clear_dps": b0[1] * max(0.1, 1.0 + (d_off + d_cl) / 250.0),
                "expedition_clear_dps": b0[2] * max(0.1, 1.0 + (d_off + 0.5 * d_cl) / 250.0),
                "effective_pool": b0[3] * max(0.1, 1.0 + d_df / 220.0),
                "ehp": b0[4] * max(0.1, 1.0 + d_df / 180.0),
                "mana_margin": b0[5] * max(0.1, 1.0 + d_m / 150.0),
            }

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
    fb_w, is_full = _node_weights_fallback(dp_ns), config.mode == "full"
    dp_kw = {
        "initial_nodes": list(state.shared_nodes) if state.shared_nodes else (list(prev_sh) if prev_sh else None),
        "required_nodes": req_nodes,
        "forbidden_nodes": forb,
        "max_sockets": max_s,
        "max_iters": config.dp_iters,
        "pareto_profile": config.dp_pareto_profile,
        "max_real_evals_per_iter": config.dp_max_real_evals,
        "do_local_polish": is_full,
        "polish_max_rounds": 10 if is_full else 0,
        "polish_branch_swaps": is_full,
        "polish_max_1for1_evals": 240 if is_full else 0,
        "polish_max_branch_evals": 64 if is_full else 0,
        "seed": config.seed + stage.stage_num * 97,
    }
    try:
        sres = ets.solve_global_passive_tree(graph, spec.tree_root, sh_budget, dp_ns, _eval_nodes, _make_delta, **dp_kw)
        best_nodes, solved_w = list(sres.nodes), dict(sres.node_weights)
    except (_DeadlineReached, RuntimeError):
        best_nodes = (
            list(inc[0][1])
            if (inc[0] is not None and len(inc[0][1]) == sh_budget)
            else _enforce_clean_hygiene(
                req_nodes,
                graph,
                spec.tree_root,
                sh_budget,
                fb_w,
                required_nodes=req_nodes,
                forbidden_nodes=forb,
                max_sockets=max_s,
            )
        )
        solved_w = fb_w

    b_flips: int | None = None
    if bounded and prev_result and stage.max_respec_from_prev is not None:
        p_st = prev_result.state
        asc_u = len(set(p_st.asc_nodes) - set(state.asc_nodes)) + (
            len(p_st.asc_nodes)
            if (p_st.ascendancy_id and state.ascendancy_id and p_st.ascendancy_id != state.ascendancy_id)
            else 0
        )
        b_flips = max(0, int(stage.max_respec_from_prev) - asc_u)
        ct = copy.copy(state)
        ct.shared_nodes = tuple(best_nodes)
        ct.travel_map = _plan_travel_map_for_state(
            ct,
            prev_travel_map=prev_tm,
            lock_prev_travel=(b_flips == 0),
            max_travel_flips=b_flips,
            attr_safety_margin=config.attr_safety_margin,
        )
        if _total_stage_respec(p_st, ct) > int(stage.max_respec_from_prev):
            keep = [n for n in prev_sh if n not in dead]
            req_nodes = tuple(keep) if prog.verify_connected(set(keep), spec.tree_root, graph.adj) else tuple(prev_sh)
            best_nodes = _enforce_clean_hygiene(
                req_nodes,
                graph,
                spec.tree_root,
                sh_budget,
                solved_w,
                required_nodes=req_nodes,
                forbidden_nodes=forb,
                max_sockets=max_s,
            )

    best_nodes = _enforce_clean_hygiene(
        best_nodes,
        graph,
        spec.tree_root,
        sh_budget,
        solved_w,
        required_nodes=req_nodes,
        forbidden_nodes=forb,
        max_sockets=max_s,
    )
    best_st = copy.copy(state)
    best_st.shared_nodes, best_st.ws1_nodes, best_st.ws2_nodes = tuple(best_nodes), pw1, pw2
    best_st.travel_map = _plan_travel_map_for_state(
        best_st,
        prev_travel_map=prev_tm,
        lock_prev_travel=lock_prev,
        max_travel_flips=b_flips,
        attr_safety_margin=config.attr_safety_margin,
    )
    best_res = sim.evaluate_build_state(best_st)

    ws_cap = ws_point_cap_for_stage(stage, best_st.asc_nodes)
    if (
        config.enable_ws_split
        and ws_cap > 0
        and ((not stage.is_campaign) or deadline is None or time.perf_counter() < deadline)
    ):
        ws_dl = (time.perf_counter() + (25.0 if is_full else 4.0)) if not stage.is_campaign else deadline
        p_sh_s = set(prev_sh) if lock_prev else set()

        def _eval_ws(sh: list[str], w1: list[str], w2: list[str]) -> tuple[float, dict[str, Any]] | None:
            if (
                (ws_dl is not None and time.perf_counter() >= ws_dl)
                or len(w1) > ws_cap
                or len(w2) > ws_cap
                or len(sh) + max(len(w1), len(w2)) > stage.passive_budget
                or (lock_prev and not p_sh_s.issubset(set(sh)))
            ):
                return None
            if not (
                _hyg_clean(set(sh) | set(w1), graph, spec.tree_root)
                and _hyg_clean(set(sh) | set(w2), graph, spec.tree_root)
            ):
                return None
            c = copy.copy(best_st)
            c.shared_nodes, c.ws1_nodes, c.ws2_nodes = tuple(sh), tuple(w1), tuple(w2)
            c.jewels = _sync_socket_jewels(c)
            c.travel_map = _plan_travel_map_for_state(
                c,
                prev_travel_map=prev_tm,
                lock_prev_travel=lock_prev,
                max_travel_flips=b_flips,
                attr_safety_margin=config.attr_safety_margin,
            )
            if bounded and prev_result and _total_stage_respec(prev_result.state, c) > int(stage.max_respec_from_prev):  # type: ignore[arg-type]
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
            and (prev_result.state.ws1_nodes or prev_result.state.ws2_nodes)
        ):
            p1, p2 = list(prev_result.state.ws1_nodes), list(prev_result.state.ws2_nodes)
            if len(p1) <= ws_cap and len(p2) <= ws_cap:
                t_ps = max(len(prev_result.state.shared_nodes), stage.passive_budget - max(len(p1), len(p2)))
                g_sh = _enforce_clean_hygiene(
                    list(prev_result.state.shared_nodes),
                    graph,
                    spec.tree_root,
                    t_ps,
                    solved_w,
                    required_nodes=prev_result.state.shared_nodes,
                    forbidden_nodes=forb | set(p1) | set(p2),
                    max_sockets=max_s,
                )
                if _eval_ws(g_sh, p1, p2) is not None:
                    s_sh, s_w1, s_w2 = g_sh, p1, p2
        if _eval_ws(s_sh, s_w1, s_w2) is not None:
            ws_pool = _open_fork_pool(_eval_ws, config.max_workers)
            ws_b = (
                (
                    lambda trs: (
                        list(
                            ws_pool.map(_fork_worker_eval, trs, chunksize=max(1, len(trs) // (config.max_workers * 3)))
                        )
                        if len(trs) >= 8
                        else [_eval_ws(*t) for t in trs]
                    )
                )
                if ws_pool
                else None
            )
            ws_kw = {
                "initial_ws1": s_w1,
                "initial_ws2": s_w2,
                "eval_batch_fn": ws_b,
                "clear_node_weights": clr_w,
                "boss_node_weights": bos_w,
                "max_ws_points": ws_cap,
                "forbidden_nodes": forb,
                "max_rounds": 8 if is_full else 1,
                "max_cands_per_round": 40 if is_full else 8,
            }
            try:
                wr = ets.solve_ws_split_exact(s_sh, graph, spec.tree_root, _eval_ws, **ws_kw)
            finally:
                if ws_pool is not None:
                    ws_pool.close()
                    ws_pool.join()
            if wr and wr.meta and _is_strictly_better(wr.meta["res"], best_res, tol=1e-5):
                ws_ok = not prog.validate_weapon_set_split(
                    wr.shared_nodes, wr.ws1_nodes, wr.ws2_nodes, spec.tree_root, graph.adj, max_ws_points=ws_cap
                )
                if (
                    ws_ok
                    and _hyg_clean(set(wr.shared_nodes) | set(wr.ws1_nodes), graph, spec.tree_root)
                    and _hyg_clean(set(wr.shared_nodes) | set(wr.ws2_nodes), graph, spec.tree_root)
                ):
                    best_st, best_res = wr.meta["state"], wr.meta["res"]

    return best_st, best_res, graph, node_stats


# ===========================================================================
# 6. Merged Fixed-Point Polish & Local-Optimality Certification
# ===========================================================================


def _sup_static_rank(sup_cat: Mapping[str, cat.SupportEffect], name: str) -> float:
    e = sup_cat.get(name)
    if e is None:
        return 0.0
    mults = (
        e.more_damage
        + e.more_phys
        + e.more_melee_phys
        + e.more_ele_attack
        + e.more_area
        + e.more_as
        + e.momentum_more
        + e.rageforged_more
        + e.combo_finisher_more
        + e.more_crit_chance
        - 10.0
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
        + e.inc_crit_dmg
    )
    return (
        mults
        + adds
        + (0.30 if e.cost_mult < 0.95 else 0.0)
        + (0.25 if e.converts_mana_to_life_cost else 0.0)
        + (0.20 if e.rage_on_melee_hit > 0 else 0.0)
        + (0.20 if e.invert_ele_res_if_empowered else 0.0)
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


def _polish_and_certify_stage(
    state: sim.BuildState,
    graph: tg.TreeGraph,
    node_stats: Mapping[str, Mapping[str, float]],
    config: OptimizerConfig,
    *,
    prev_result: UnifiedStageResult | None = None,
    deadline: float | None = None,
) -> tuple[sim.BuildState, sim.SimResult, ep.StageOptimalityAudit | None]:
    """Run ``core.exact_polish.polish_stage_to_fixed_point`` + ``audit_stage_optimality`` to true local optimum."""
    stage, spec, sup_cat = state.stage, state.spec, cat._support_catalog()
    prev_sh, prev_tm = (prev_result.state.shared_nodes, prev_result.state.travel_map) if prev_result else ((), None)
    lock_prev = bool(prev_result and stage.max_respec_from_prev == 0)
    req_nodes = (set(prev_sh) if lock_prev else set()) | {str(sid) for sid in state.jewels}
    forb = (
        set(scoring.BANNED_PLAYFEEL_KEYSTONES) | set(dead_archetype_node_ids(spec, state.skills, items=state.items))
    ) - req_nodes
    if stage.act_num == 1:
        forb.update(nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket"))

    all_sups, max_sups = tuple(sup_cat.keys()), max(0, stage.max_links - 1)
    bars_init = {eq.name: tuple(eq.supports) for eq in state.skills if eq.enabled and eq.role in ("boss", "clear")}
    if config.mode == "fast" and len(state.shared_nodes) > 25:
        pools_by = {}
        for skn in bars_init:
            ls = sks.datamined_legal_supports(
                skn,
                char_lv=stage.char_lv,
                max_support_tier=stage.max_support_tier,
                allow_lineage=stage.allow_lineage,
                candidate_pool=all_sups,
            )
            rk = sorted(ls, key=lambda s: (-_sup_static_rank(sup_cat, s), s))
            pk = list(rk[:16])
            for af in ("support_req_dex", "support_req_int", "support_req_str"):
                pk.extend([s for s in rk[16:] if s not in pk and getattr(gm.get_gem_meta(s), af, 0) > 0][:4])
            pools_by[skn] = tuple(pk)
    else:
        pools_by = dict.fromkeys(bars_init, all_sups)
    max_links, min_links = dict.fromkeys(bars_init, max_sups), dict.fromkeys(bars_init, 0)

    disc_ch, disc_dom = {}, {}
    if stage.act_num is None or stage.act_num >= 2:
        disc_ch["clan_relic"], disc_dom["clan_relic"] = state.campaign_choices.clan_relic, list(cc.CLAN_RELIC_OPTIONS)
    if stage.act_num is None or stage.act_num >= 3:
        disc_ch["venom_draught"], disc_dom["venom_draught"] = (
            state.campaign_choices.venom_draught,
            list(cc.VENOM_DRAUGHT_OPTIONS),
        )
    if sim.NODE_MANIFOLD_MASTER in {str(n) for n in state.asc_nodes} and state.asc_choices.get("ws2_mastery"):
        has_wc = any(eq.enabled and cat.load_skill_spec(eq.name).is_warcry for eq in state.skills)
        if lm := [m for m in _manifold_weapon_masteries() if m != sim.NODE_MASTERY_MALICE or has_wc]:
            disc_ch["ws2_mastery"], disc_dom["ws2_mastery"] = str(state.asc_choices["ws2_mastery"]), lm

    max_flips = (
        stage.max_respec_from_prev
        if (prev_result and stage.max_respec_from_prev and stage.max_respec_from_prev > 0)
        else None
    )
    max_s = 0 if stage.act_num == 1 else None

    def _apply(
        sh: list[str], w1: list[str], w2: list[str], bars: dict[str, tuple[str, ...]], disc: dict[str, Any]
    ) -> tuple[sim.BuildState, sim.SimResult] | None:
        if len(sh) + max(len(w1), len(w2)) > stage.passive_budget:
            return None
        c = copy.copy(state)
        c.shared_nodes, c.ws1_nodes, c.ws2_nodes = tuple(sh), tuple(w1), tuple(w2)
        c.jewels = _sync_socket_jewels(c)
        if disc:
            if "clan_relic" in disc or "venom_draught" in disc:
                c.campaign_choices = replace(
                    c.campaign_choices,
                    clan_relic=str(disc.get("clan_relic", c.campaign_choices.clan_relic)),
                    venom_draught=str(disc.get("venom_draught", c.campaign_choices.venom_draught)),
                )
            if disc.get("ws2_mastery"):
                c.asc_choices = {**c.asc_choices, "ws2_mastery": str(disc["ws2_mastery"])}
        c.skills = tuple(replace(eq, supports=bars.get(eq.name, eq.supports)) for eq in state.skills)
        same_t = (
            tuple(sh) == state.shared_nodes
            and tuple(w1) == state.ws1_nodes
            and tuple(w2) == state.ws2_nodes
            and bool(state.travel_map)
        )
        c.travel_map = (
            state.travel_map
            if same_t
            else _plan_travel_map_for_state(
                c,
                prev_travel_map=prev_tm,
                lock_prev_travel=lock_prev,
                max_travel_flips=max_flips,
                attr_safety_margin=config.attr_safety_margin,
            )
        )
        if (
            max_flips is not None
            and not same_t
            and prev_result
            and _total_stage_respec(prev_result.state, c) > max_flips
        ):
            return None
        return c, sim.evaluate_build_state(c)

    def _eval(
        sh: list[str], w1: list[str], w2: list[str], bars: dict[str, tuple[str, ...]], disc: dict[str, Any]
    ) -> tuple[float, dict[str, Any]] | None:
        if (out := _apply(sh, w1, w2, bars, disc)) is None:
            return None
        c, r = out
        return (r.objective - (0.0 if r.legal else 3.0 * len(r.violations)), {"state": c, "res": r})

    init_res = sim.evaluate_build_state(state)
    inc: list[Any] = [
        init_res.objective - (0.0 if init_res.legal else 3.0 * len(init_res.violations)),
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
            raise _DeadlineReached()
        p_calls[0] += 1
        if (ev := _eval(sh, w1, w2, bars, disc)) is not None and float(ev[0]) > float(inc[0]) + 1e-9:
            inc[:] = [float(ev[0]), list(sh), list(w1), list(w2), dict(bars), ev[1]["state"], ev[1]["res"]]
        return ev

    fork_pool = _open_fork_pool(_eval, config.max_workers)
    eval_b = eval_b_audit = eval_b_g = None
    if config.max_workers > 1:

        def _run_b(items: list[Any], score_only: bool = False) -> list[Any]:
            if fork_pool is not None and len(items) >= 8:
                fn = _fork_worker_eval_score_only if score_only else _fork_worker_eval
                return list(fork_pool.map(fn, items, chunksize=max(1, len(items) // (config.max_workers * 4))))
            if fork_pool is not None:
                return [_fork_worker_eval_score_only(x) if score_only else _eval(*x) for x in items]
            with ThreadPoolExecutor(max_workers=config.max_workers) as tp_ex:
                return list(tp_ex.map(lambda x: _eval(*x), items))

        def _run_bg(items: list[Any]) -> list[Any]:
            if p_calls[0] > 0 and deadline is not None and time.perf_counter() >= deadline:
                raise _DeadlineReached()
            p_calls[0] += len(items)
            outs = _run_b(items)
            for (sh_i, w1_i, w2_i, b_i, _), ev in zip(items, outs, strict=True):
                if ev is not None and float(ev[0]) > float(inc[0]) + 1e-9:
                    inc[:] = [float(ev[0]), list(sh_i), list(w1_i), list(w2_i), dict(b_i), ev[1]["state"], ev[1]["res"]]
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
                        "initial_ws1": list(state.ws1_nodes),
                        "initial_ws2": list(state.ws2_nodes),
                        "eval_batch_fn": eval_b_g,
                        "min_links_by_skill": min_links,
                        "enable_2swap_supports": config.enable_2swap_supports,
                        "enable_ws_split": False,
                        "max_cycles": config.polish_max_cycles,
                        "deadline": p_dl,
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
        if (
            cr.legal
            or len(cr.violations) <= len(cur_res.violations)
            or (
                prev_result
                and stage.max_respec_from_prev is not None
                and _total_stage_respec(prev_result.state, cur_st) > int(stage.max_respec_from_prev)
            )
        ):
            cur_st, cur_res = ct, cr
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
                enable_2swap=False,
                max_outer_rounds=1,
                max_inner_rounds=max(2, max_sups + 1),
            )
            if sp_p.meta and "res" in sp_p.meta and _is_strictly_better(sp_p.meta["res"], cur_res, tol=1e-7):
                cur_bars, cur_st, cur_res, sres_evals = (
                    dict(sp_p.skill_bars),
                    sp_p.meta["state"],
                    sp_p.meta["res"],
                    sres_evals + int(sp_p.total_evals),
                )

        if not config.run_optimality_audit:
            return cur_st, cur_res, None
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
                ),
            )

        def _audit(use_2: bool, cd: dict[str, Any] | None = None) -> ep.StageOptimalityAudit:
            a_kw = {
                **common_kw,
                "ws1_nodes": cur_w1,
                "ws2_nodes": cur_w2,
                "discrete_choices": cd if (cd is not None and disc_dom) else None,
                "discrete_domains": disc_dom if (cd is not None and disc_dom) else None,
                "eval_batch_fn": eval_b_audit or eval_b,
                "audit_passives": exh,
                "audit_2swap_supports": use_2,
                "top_m_2swap": config.audit_top_m_2swap if use_2 else None,
                "tol": 1e-6,
                "deadline": deadline,
            }
            return ep.audit_stage_optimality(stage.name, cur_sh, cur_bars, graph, spec.tree_root, _eval, **a_kw)

        def _conv_fast() -> None:
            nonlocal cur_sh, cur_w1, cur_w2, cur_bars, cur_st, cur_res
            for _ in range(15 if config.mode == "full" else 0):
                if deadline is not None and time.perf_counter() >= deadline:
                    break
                fa = _audit(False)
                if not fa.improving_passive_swaps and not fa.improving_support_swaps:
                    break
                applied, tn, ts = False, set(), set()
                for u, v, _ in fa.improving_passive_swaps:
                    ur, vr = u.split(":")[-1], v.split(":")[-1]
                    if ur not in tn and vr not in tn:
                        nsh, nw1, nw2 = _apply_passive_swap_lbl(cur_sh, cur_w1, cur_w2, u, v)
                        if (co := _apply(nsh, nw1, nw2, cur_bars, {})) and _is_strictly_better(
                            co[1], cur_res, tol=1e-7
                        ):
                            cur_sh, cur_w1, cur_w2, cur_st, cur_res, applied = nsh, nw1, nw2, co[0], co[1], True
                            tn.update((ur, vr))
                for skn, ns_t, _ in fa.improving_support_swaps:
                    if (
                        skn not in ts
                        and (co := _apply(cur_sh, cur_w1, cur_w2, nb := {**cur_bars, skn: tuple(ns_t)}, {}))
                        and _is_strictly_better(co[1], cur_res, tol=1e-7)
                    ):
                        cur_bars, cur_st, cur_res, applied = nb, co[0], co[1], True
                        ts.add(skn)
                if not applied:
                    break

        _conv_fast()
        audit, cur_d = None, dict(disc_ch)
        for _ in range(4 if exh else 2):
            if deadline is not None and audit is not None and time.perf_counter() >= deadline:
                break
            if (audit := _audit(config.enable_2swap_supports, cur_d)).is_provably_local_optimum:
                break
            if audit.improving_passive_swaps:
                nsh, nw1, nw2 = _apply_passive_swap_lbl(cur_sh, cur_w1, cur_w2, *audit.improving_passive_swaps[0][:2])
                if (co := _apply(nsh, nw1, nw2, cur_bars, cur_d)) is None:
                    break
                cur_sh, cur_w1, cur_w2, cur_st, cur_res = nsh, nw1, nw2, co[0], co[1]
            elif audit.improving_support_swaps:
                skn, ns_t, _ = audit.improving_support_swaps[0]
                if (co := _apply(cur_sh, cur_w1, cur_w2, nb := {**cur_bars, skn: tuple(ns_t)}, cur_d)) is None:
                    break
                cur_bars, cur_st, cur_res = nb, co[0], co[1]
            elif audit.improving_discrete_swaps:
                dk, dv, _ = audit.improving_discrete_swaps[0]
                if (co := _apply(cur_sh, cur_w1, cur_w2, cur_bars, nd := {**cur_d, dk: dv})) is None:
                    break
                cur_d, cur_st, cur_res = nd, co[0], co[1]
            else:
                break
            _conv_fast()
        return cur_st, cur_res, audit
    finally:
        if fork_pool is not None:
            fork_pool.close()
            fork_pool.join()


# ===========================================================================
# 7. Shared Attribute Repair, Generic Live PoB2 EHP Feedback & Public API
# ===========================================================================


def _has_zero_attr_margin(st: sim.BuildState, res: sim.SimResult) -> bool:
    rs, rd, ri = _calc_required_attrs(st)
    return any(
        (rs > 0 and w.strength == rs) or (rd > 0 and w.dexterity == rd) or (ri > 0 and w.intelligence == ri)
        for w in (res.ws1_stats, res.ws2_stats)
    )


def _repair_stage_attributes(
    state: sim.BuildState, chosen_arch: str, cfg: OptimizerConfig, prev_result: UnifiedStageResult | None
) -> tuple[sim.BuildState, sim.SimResult]:
    """Repair any post-polish attribute deficit or zero-margin condition generically across all stages."""
    res, stage = sim.evaluate_build_state(state), state.stage
    needs = lambda s, r: any("attributes (" in v for v in r.violations) or _has_zero_attr_margin(s, r)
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
        attr_safety_margin=cfg.attr_safety_margin,
    )
    res = sim.evaluate_build_state(state)

    if needs(state, res) and stage.act_num == 4:
        rs, rd, ri = _calc_required_attrs(state)
        cs, cd, ci = _min_ws_attrs(res)
        c0 = state.campaign_choices
        state = copy.copy(state)
        state.campaign_choices = replace(
            c0,
            tattoo_ngamahu="str" if (rs > 0 and cs <= rs) else c0.tattoo_ngamahu,
            tattoo_tasalio="int" if (ri > 0 and ci <= ri) else c0.tattoo_tasalio,
            tattoo_tawhoa="dex" if (rd > 0 and cd <= rd) else c0.tattoo_tawhoa,
        )
        res = sim.evaluate_build_state(state)

    def _adef(sx: sim.BuildState, rx: sim.SimResult) -> int:
        rsx, rdx, rix = _calc_required_attrs(sx)
        return sum(
            max(0, rsx - w.strength) + max(0, rdx - w.dexterity) + max(0, rix - w.intelligence)
            for w in (rx.ws1_stats, rx.ws2_stats)
        )

    if needs(state, res) and "Amulet1" in state.items and state.items["Amulet1"].rarity == "Rare":
        am0, all_b, mlv = state.items["Amulet1"], cat.all_base_items(), min(stage.ilvl_cap, stage.char_lv)
        s_tags = ("all_ele_res", "all_attr", "mana_regen") if stage.tier not in rp.GENERIC_ONLY_RARE_TIERS else ()
        am_cands = sorted(
            _legal_jewellery_bases("Amulets", mlv),
            key=lambda bn: sum(all_b[bn].implicit_effects.get(k, 0.0) for k in ("str", "dex", "int", "all_attr")),
            reverse=True,
        )
        for bn in am_cands:
            if bn == am0.base_name:
                continue
            tr = copy.copy(state)
            tr.items = {
                **state.items,
                "Amulet1": cat.build_stage_rare_item(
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
            if len(ra.violations) < len(res.violations) or (
                len(ra.violations) == len(res.violations)
                and (
                    _adef(tr, ra) < _adef(state, res)
                    or (_has_zero_attr_margin(state, res) and not _has_zero_attr_margin(tr, ra))
                )
            ):
                state, res = tr, ra
                if not needs(state, res):
                    break

    if needs(state, res) and stage.tier not in rp.GENERIC_ONLY_RARE_TIERS:
        rs, rd, ri = _calc_required_attrs(state)
        cs, cd, ci = _min_ws_attrs(res)
        nt = [
            k
            for k, g in sorted(
                (
                    ("str", rs + 10 - cs if rs else -999),
                    ("dex", rd + 10 - cd if rd else -999),
                    ("int", ri + 10 - ci if ri else -999),
                ),
                key=lambda x: -x[1],
            )
            if g > 0
        ]
        for sl in ("Ring2", "Ring1", "Gloves1", "Amulet1"):
            if not nt or not needs(state, res) or (it := state.items.get(sl)) is None or it.rarity != "Rare":
                continue
            tr = copy.copy(state)
            tr.items = {
                **state.items,
                sl: cat.build_stage_rare_item(
                    sl,
                    it.base_name,
                    stage,
                    chosen_arch,
                    augments=it.augments,
                    suffix_tags=(*nt[:2], "all_ele_res"),
                    anoint_node=it.anoint_node,
                    anoint_name=it.anoint_name,
                ),
            }
            tr = _repair_late_resistances(tr, chosen_arch) if stage.require_ele_res_cap else tr
            rt = sim.evaluate_build_state(tr)
            ov, nv = sum("attributes (" in v for v in res.violations), sum("attributes (" in v for v in rt.violations)
            if (nv < ov or (_has_zero_attr_margin(state, res) and not _has_zero_attr_margin(tr, rt))) and len(
                rt.violations
            ) <= len(res.violations):
                state, res = tr, rt

    if needs(state, res):
        cs, cd, ci, mlv = *_min_ws_attrs(res), min(stage.ilvl_cap, stage.char_lv)
        new_it, fixed = dict(state.items), False
        for sl, it in list(new_it.items()):
            if it.rarity != "Rare" or (
                it.req_str <= cs - (it.req_str > 0)
                and it.req_dex <= cd - (it.req_dex > 0)
                and it.req_int <= ci - (it.req_int > 0)
            ):
                continue
            ic = cat.get_base_def(it.base_name).item_class
            pb = (
                cat.legal_weapon_bases([ic], mlv)
                if ic in im.WEAPON_CLASSES
                else (
                    cat.legal_armour_bases(sl, chosen_arch, mlv)
                    + [b for a in ALL_ARMOUR_ARCHETYPES for b in cat.legal_armour_bases(sl, a, mlv)]
                )
            )
            alts = [
                b
                for b in pb
                if b.req_str <= max(0, cs - 1) and b.req_dex <= max(0, cd - 1) and b.req_int <= max(0, ci - 1)
            ] or [b for b in pb if b.req_str <= cs and b.req_dex <= cd and b.req_int <= ci]
            if alts:
                stags = ("fire_res", "cold_res", "chaos_res") if stage.tier not in rp.GENERIC_ONLY_RARE_TIERS else ()
                new_it[sl] = cat.build_stage_rare_item(
                    sl, alts[0].base_name, stage, chosen_arch, augments=it.augments, suffix_tags=stags
                )
                fixed = True
        if fixed:
            state = copy.copy(state)
            state.items = new_it
            state = _repair_late_resistances(state, chosen_arch) if stage.require_ele_res_cap else state
            res = sim.evaluate_build_state(state)

    for _ in range(16):
        if not needs(state, res):
            break
        cs, cd, ci, ents = *_min_ws_attrs(res), _bar_entries(state.skills)
        g1, g2 = gm.calc_global_support_reqs(ents, weapon_set=1), gm.calc_global_support_reqs(ents, weapon_set=2)
        p1 = gm.calc_per_skill_support_reqs(ents, stage.char_lv, weapon_set=1)
        p2 = gm.calc_per_skill_support_reqs(ents, stage.char_lv, weapon_set=2)
        rsg, rdg, rig = (
            max(g1[0], g2[0], p1[0], p2[0]),
            max(g1[1], g2[1], p1[1], p2[1]),
            max(g1[2], g2[2], p1[2], p2[2]),
        )
        if (rsg > 0 and rsg >= cs) or (rdg > 0 and rdg >= cd) or (rig > 0 and rig >= ci):
            af = (
                "support_req_dex"
                if (rdg > 0 and rdg >= cd)
                else ("support_req_int" if (rig > 0 and rig >= ci) else "support_req_str")
            )
            # Prefer stripping a support from the skill whose per-skill req is actually hitting the attr ceiling!
            hit = None
            for i, eq in enumerate(state.skills):
                if not eq.enabled or not eq.supports:
                    continue
                e_req = max(
                    (
                        gm.calc_per_skill_support_reqs([ents[i]], stage.char_lv, weapon_set=w)[
                            1 if af == "support_req_dex" else (2 if af == "support_req_int" else 0)
                        ]
                        for w in (eq.weapon_sets or frozenset({1}))
                    ),
                    default=0,
                )
                lim_v = cd if af == "support_req_dex" else (ci if af == "support_req_int" else cs)
                if e_req >= lim_v:
                    for j, sn in enumerate(eq.supports):
                        if getattr(gm.get_gem_meta(sn), af, 0) > 0:
                            hit = (i, j)
                            break
                if hit is not None:
                    break
            if hit is None:
                hit = next(
                    (
                        (i, j)
                        for i, eq in enumerate(state.skills)
                        for j, sn in enumerate(eq.supports)
                        if getattr(gm.get_gem_meta(sn), af, 0) > 0
                    ),
                    None,
                )
            if hit is not None:
                i, j = hit
                eq = state.skills[i]
                state = copy.copy(state)
                state.skills = (
                    *state.skills[:i],
                    replace(eq, supports=tuple(x for k, x in enumerate(eq.supports) if k != j)),
                    *state.skills[i + 1 :],
                )
                res = sim.evaluate_build_state(state)
                continue
        if (fitted := _fit_gem_levels_to_attrs(state, cur_s=cs, cur_d=cd, cur_i=ci, margin=1)) is not state:
            state, res = fitted, sim.evaluate_build_state(fitted)
            continue
        dropped = False
        for i, eq in enumerate(state.skills):
            if eq.role in ("boss", "clear"):
                continue
            tr = copy.copy(state)
            tr.skills = (*state.skills[:i], *state.skills[i + 1 :])
            rr = sim.evaluate_build_state(tr)
            ov, nv = sum("attributes (" in v for v in res.violations), sum("attributes (" in v for v in rr.violations)
            if nv < ov or (
                ov == 0 and nv == 0 and _has_zero_attr_margin(state, res) and not _has_zero_attr_margin(tr, rr)
            ):
                state, res, dropped = tr, rr, True
                break
        if not dropped:
            break

    max_sups = max(0, stage.max_links - 1)
    if res.legal and max_sups > 0:
        all_s = tuple(cat._support_catalog().keys())
        for i, eq in enumerate(state.skills):
            if not eq.enabled or eq.role not in ("boss", "clear") or len(eq.supports) >= max_sups:
                continue
            chosen = list(eq.supports)
            ls = sks.datamined_legal_supports(
                eq.name,
                char_lv=stage.char_lv,
                max_support_tier=stage.max_support_tier,
                allow_lineage=stage.allow_lineage,
                candidate_pool=all_s,
            )
            while len(chosen) < max_sups:
                best_bf: tuple[str, sim.BuildState, sim.SimResult] | None = None
                for sn in ls:
                    if sn in chosen:
                        continue
                    tr = copy.copy(state)
                    tr.skills = (*state.skills[:i], replace(eq, supports=(*chosen, sn)), *state.skills[i + 1 :])
                    rb = sim.evaluate_build_state(tr)
                    if (
                        rb.legal
                        and not _has_zero_attr_margin(tr, rb)
                        and _is_strictly_better(rb, best_bf[2] if best_bf else res, tol=1e-5)
                    ):
                        best_bf = (sn, tr, rb)
                if best_bf is None:
                    break
                chosen.append(best_bf[0])
                state, res = best_bf[1], best_bf[2]
    return state, res


def _apply_live_pob_ehp_feedback(
    state: sim.BuildState,
    final_res: sim.SimResult,
    chosen_arch: str,
    gear_pool: list[tuple[sim.BuildState, sim.SimResult, str]],
    cfg: OptimizerConfig,
    prev_result: UnifiedStageResult | None,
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
            pk = UnifiedBuildResults(
                spec, {stage.stage_num: UnifiedStageResult(stage.stage_num, stage.name, st_c, res_c)}
            )
            d = {
                wn: _pob_ehp.measure_pob_ehp_detailed(
                    uexp.build_unified_pob2_xml(pk, force_ws=wn, validate=True),
                    expected_weapon_set=wn,
                    allow_partial_pack=True,
                )[tk]
                for wn in (1, 2)
            }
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

    def _ok(info: dict[str, Any]) -> bool:
        mn = min(float(info["ws1"]), float(info["ws2"]))
        ehp_ok = (mn > stage.min_pob_ehp) if tk == "chase" else (mn >= stage.min_pob_ehp)
        res_ok = (not stage.require_ele_res_cap) or all(
            float(info[k]) >= 75.0 - 1e-6 for k in ("fire", "cold", "light")
        )
        return bool(ehp_ok and res_ok and info["attrs_ok"] and info["spirit_ok"])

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
        _, _, _, dp = _optimize_gear_beam(
            state, cfg, prev_travel_map=ptm, deadline=time.perf_counter() + 25.0, return_pool=True, ehp_bonus_weight=0.8
        )  # type: ignore[misc]
        pool_c.extend(dp)
    # Also inject generic defensive BodyArmour unique / life_focus candidates when live PoB2 EHP is below floor
    w1_cur = state.items.get("Weapon1")
    wb_def = (
        w1_cur.base_name
        if (w1_cur is not None and w1_cur.rarity == "Rare")
        else cat.legal_weapon_bases(state.spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv))[0].base_name
    )
    cur_u_ov = {sl: it.name for sl, it in state.items.items() if it.rarity == "Unique"}
    for ba_u in [None, *(u.name for u in cat.legal_uniques_for_stage("BodyArmour1", stage, state.spec))]:
        for alt_a in (chosen_arch, *([a for a in ("ar", "ar_ev", "ev_es", "es") if a != chosen_arch][:2])):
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
                ci_es_mode=(sim.KS_CHAOS_INOCULATION in set(state.shared_nodes)),
            )
            def_st = _repair_late_resistances(def_st, alt_a) if stage.require_ele_res_cap else def_st
            pool_c.append((def_st, sim.evaluate_build_state(def_st), alt_a))

    dl, seen, ranked = time.perf_counter() + 45.0, set(), []
    lk, ptm = (
        bool(prev_result and stage.max_respec_from_prev == 0),
        (prev_result.state.travel_map if prev_result else None),
    )
    for alt_st, _, alt_arch in sorted(pool_c, key=lambda t: (-t[1].objective, -t[1].pob_ehp_est)):
        sig = (
            alt_arch,
            tuple((sl, it.name, it.base_name, tuple(it.augments)) for sl, it in sorted(alt_st.items.items())),
        )
        if sig in seen:
            continue
        seen.add(sig)
        tr = copy.copy(state)
        tr.items = copy.deepcopy(alt_st.items)
        tr = _repair_late_resistances(tr, alt_arch) if stage.require_ele_res_cap else tr
        tr.travel_map = _plan_travel_map_for_state(
            tr,
            prev_travel_map=ptm,
            lock_prev_travel=lk,
            max_travel_flips=_remaining_travel_flips(prev_result, tr),
            attr_safety_margin=cfg.attr_safety_margin,
        )
        rr = sim.evaluate_build_state(tr)
        if rr.legal or all("Estimated PoB EHP" in v for v in rr.violations):
            ranked.append((tr, rr, alt_arch))
    ranked.sort(
        key=lambda t: (t[1].legal, t[1].pob_ehp_est >= stage.min_pob_ehp, t[1].objective, t[1].pob_ehp_est),
        reverse=True,
    )
    for tr, rr, alt_arch in ranked[:12]:
        if time.perf_counter() >= dl or (ai := _measure(tr, rr)) is None:
            continue
        tr, rr, ai, _ = _fix_res(tr, rr, alt_arch, ai)
        if _ok(ai) or (min(ai["ws1"], ai["ws2"]) > min(m_info["ws1"], m_info["ws2"]) + 50.0 and not _ok(m_info)):
            state, final_res, chosen_arch, m_info, changed = tr, rr, alt_arch, ai, True
            if _ok(m_info):
                break
    return state, final_res, chosen_arch, m_info["ws1"], m_info["ws2"], "v0.26.0", changed


def _make_seed_state(
    spec: BuildSpec, stage: StageSpec, prev_result: UnifiedStageResult | None, cfg: OptimizerConfig
) -> tuple[sim.BuildState, tg.TreeGraph, dict[str, dict[str, float]], str]:
    weaps = cat.legal_weapon_bases(spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv))
    if not weaps:
        raise ValueError(f"No legal weapon bases for {spec.build_id} at {stage.name} (ilvl_cap={stage.ilvl_cap})")
    ps = prev_result.state if prev_result else None
    arch = (
        str(prev_result.search_metadata.get("selected_armour_archetype") or spec.default_armour_archetypes[0])
        if prev_result
        else spec.default_armour_archetypes[0]
    )
    items = _assemble_stage_items(spec, stage, archetype=arch, weapon_base=weaps[0].base_name)
    asc_id = (
        ps.ascendancy_id
        if (ps and stage.asc_pts > 0 and ps.ascendancy_id)
        else (spec.allowed_ascendancies[0] if (stage.asc_pts > 0 and spec.allowed_ascendancies) else "")
    )
    asc_n = (
        ps.asc_nodes
        if (ps and stage.max_respec_from_prev is not None and stage.asc_pts >= _non_start_asc_count(ps.asc_nodes))
        else ()
    )
    sh = ps.shared_nodes if (ps and stage.max_respec_from_prev is not None) else ()
    w1, w2 = (ps.ws1_nodes, ps.ws2_nodes) if (ps and stage.max_respec_from_prev is not None) else ((), ())
    graph, ns = _preparsed_tree_node_stats(
        spec.class_name, asc_id, spec.tree_root, spec.build_id, spec.allowed_weapon_classes
    )
    if (
        ps
        and stage.max_respec_from_prev is not None
        and len(sh) < (tgt := max(len(sh), stage.passive_budget - max(len(w1), len(w2))))
    ):
        forb = (
            set(scoring.BANNED_PLAYFEEL_KEYSTONES)
            | set(dead_archetype_node_ids(spec, ps.skills, items=items))
            | set(w1)
            | set(w2)
        ) - set(sh)
        if stage.act_num == 1:
            forb.update(nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket"))
        sh = tuple(
            _enforce_clean_hygiene(
                list(sh),
                graph,
                spec.tree_root,
                tgt,
                _node_weights_fallback(ns),
                required_nodes=sh,
                forbidden_nodes=forb,
                max_sockets=0 if stage.act_num == 1 else None,
            )
        )
    tmap = dict(ps.travel_map) if (ps and stage.max_respec_from_prev is not None) else {}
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
        None,
        {},
        items,
        (),
        ps.campaign_choices if ps else mech.CampaignChoices(),
    )
    st.travel_map = _plan_travel_map_for_state(
        st,
        prev_travel_map=ps.travel_map if ps else None,
        lock_prev_travel=bool(ps and stage.max_respec_from_prev == 0),
        max_travel_flips=_remaining_travel_flips(prev_result, st),
        attr_safety_margin=cfg.attr_safety_margin,
    )
    return st, graph, ns, arch


def optimize_stage(
    spec: BuildSpec,
    stage: StageSpec,
    *,
    prev_result: UnifiedStageResult | None = None,
    config: OptimizerConfig | None = None,
) -> UnifiedStageResult:
    """Globally optimize a single ``StageSpec`` for any ``BuildSpec`` via fixed-point coordinate search."""
    cfg, t0 = config or OptimizerConfig.full(), time.perf_counter()
    deadline = (t0 + cfg.stage_time_budget_s) if cfg.stage_time_budget_s is not None else None
    outer_dl = (t0 + cfg.stage_time_budget_s * 0.55) if cfg.stage_time_budget_s is not None else None
    dl = lambda base, f: None if base is None else time.perf_counter() + max(0.5, base - time.perf_counter()) * f

    # 1. Upgraded carry-forward candidate #0 + fresh stage seed
    carry_best = (
        _build_carry_forward_state(prev_result, stage, cfg, deadline=dl(deadline, 0.15)) if prev_result else None
    )
    state, graph, node_stats, chosen_arch = _make_seed_state(spec, stage, prev_result, cfg)
    gear_pool: list[tuple[sim.BuildState, sim.SimResult, str]] = []
    prev_skills = prev_result.state.skills if prev_result else ()

    # 2. Outer coordinate ascent: Ascendancy -> Skills -> Spirit -> Gear Beam -> Passive Tree/WS -> Jewels & Anoint
    for outer_i in range(max(1, cfg.outer_rounds)):
        if outer_dl is not None and outer_i > 0 and time.perf_counter() >= outer_dl:
            break
        if not state.skills and stage.asc_pts > 0:
            state, _ = _optimize_active_skills(state, cfg, prev_skills=prev_skills)
        state, _ = _optimize_ascendancy(state, cfg, prev_result=prev_result, deadline=dl(outer_dl, 0.20))
        if not state.skills or cfg.mode == "full" or stage.asc_pts > 0:
            state, _ = _optimize_active_skills(state, cfg, prev_skills=prev_skills)
        state, _ = _optimize_spirit_and_persistent_supports(state, cfg)
        ptm = prev_result.state.travel_map if prev_result else None
        g_out = _optimize_gear_beam(
            state, cfg, prev_travel_map=ptm, deadline=dl(outer_dl, 0.35), return_pool=(stage.min_pob_ehp > 0.0)
        )
        if len(g_out) == 4:
            state, _, chosen_arch, gear_pool = g_out  # type: ignore[misc]
        else:
            state, _, chosen_arch = g_out  # type: ignore[misc]
        state, _, graph, node_stats = _optimize_passive_tree(
            state, cfg, prev_result=prev_result, deadline=dl(outer_dl, 0.50)
        )
        state, _ = _optimize_jewels(state, cfg)
        state, _ = _optimize_anoint(state, cfg, node_stats)
        if cfg.mode == "full" and outer_i == 0:
            state, _ = _optimize_active_skills(state, cfg, prev_skills=prev_skills)
        if cfg.mode == "full" and (outer_dl is None or time.perf_counter() < outer_dl):
            state, _ = _optimize_spirit_and_persistent_supports(state, cfg)
        if outer_dl is None or time.perf_counter() < outer_dl:
            state, _ = _optimize_secondary_skill_supports(state, cfg)
        if stage.require_ele_res_cap:
            state = _repair_late_resistances(state, chosen_arch)

    # 2b. Late/Chase Chaos Inoculation (pure-ES) candidate evaluation whenever CI is within 25 hops of tree_root
    if (
        cfg.mode == "full"
        and stage.tier in ("late", "chase")
        and sim.KS_CHAOS_INOCULATION in graph.eff_nodes
        and sim.KS_CHAOS_INOCULATION not in set(state.shared_nodes)
        and (outer_dl is None or time.perf_counter() < outer_dl + 25.0)
    ):
        ci_vis, ci_dq, ci_dist = {spec.tree_root: 0}, deque([spec.tree_root]), 999
        while ci_dq:
            u = ci_dq.popleft()
            du = ci_vis[u]
            if u == sim.KS_CHAOS_INOCULATION:
                ci_dist = du
                break
            if du >= 25:
                continue
            for nb in graph.adj.get(u, ()):
                if nb not in ci_vis:
                    ci_vis[nb] = du + 1
                    ci_dq.append(nb)
        if ci_dist <= 25:
            # First assemble clean CI ES gear and solve a CONNECTED passive tree containing CI,
            # then run gear beam + skills + jewels + anoint + spirit on the legal CI tree!
            ci_seed = copy.copy(state)
            w1_ci = state.items.get("Weapon1")
            wb_ci = (
                w1_ci.base_name
                if (w1_ci is not None and w1_ci.rarity == "Rare")
                else cat.legal_weapon_bases(spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv))[
                    0
                ].base_name
            )
            ci_seed.items = _assemble_stage_items(
                spec,
                stage,
                archetype="ev_es",
                weapon_base=wb_ci,
                dual_wield=_is_dw_equipped(state.items),
                anoint_node=state.anoint_node,
                anoint_name=state.items["Amulet1"].anoint_name if "Amulet1" in state.items else None,
                ci_es_mode=True,
            )
            ci_st, _, ci_g, ci_ns = _optimize_passive_tree(
                ci_seed,
                cfg,
                prev_result=prev_result,
                deadline=dl(deadline, 0.35),
                extra_required_nodes=(sim.KS_CHAOS_INOCULATION,),
            )
            ci_g_out = _optimize_gear_beam(
                ci_st,
                replace(cfg, beam_rounds=2),
                prev_travel_map=prev_result.state.travel_map if prev_result else None,
                deadline=dl(deadline, 0.45),
                return_pool=(stage.min_pob_ehp > 0.0),
            )
            if len(ci_g_out) == 4:
                ci_st, _, ci_arch, ci_pool = ci_g_out  # type: ignore[misc]
            else:
                ci_st, _, ci_arch, ci_pool = (*ci_g_out, [])  # type: ignore[misc]
            ci_st, _ = _optimize_active_skills(ci_st, cfg, prev_skills=prev_skills)
            ci_st, _, ci_g, ci_ns = _optimize_passive_tree(
                ci_st,
                cfg,
                prev_result=prev_result,
                deadline=dl(deadline, 0.55),
                extra_required_nodes=(sim.KS_CHAOS_INOCULATION,),
            )
            ci_st, _ = _optimize_jewels(ci_st, cfg)
            ci_st, _ = _optimize_anoint(ci_st, cfg, ci_ns)
            ci_st, _ = _optimize_spirit_and_persistent_supports(ci_st, cfg)
            ci_st, _ = _optimize_secondary_skill_supports(ci_st, cfg)
            if stage.require_ele_res_cap:
                ci_st = _repair_late_resistances(ci_st, ci_arch)
            ci_res = sim.evaluate_build_state(ci_st)
            cur_res_pre = sim.evaluate_build_state(state)
            if _is_strictly_better(ci_res, cur_res_pre, tol=0.0):
                state, graph, node_stats, chosen_arch = ci_st, ci_g, ci_ns, ci_arch
                gear_pool = [*ci_pool, *gear_pool][:20]

    # 3. Fixed-point support + passive polish & certification (compare carry_best AFTER polish!)
    pre_socks = frozenset(state.jewels.keys())
    state, final_res, opt_audit = _polish_and_certify_stage(
        state, graph, node_stats, cfg, prev_result=prev_result, deadline=dl(deadline, 0.85)
    )
    if stage.act_num != 1 and state.jewels and frozenset(state.jewels.keys()) != pre_socks:
        j_st, j_res = _optimize_jewels(state, cfg)
        if _is_strictly_better(j_res, final_res, tol=1e-6):
            state, final_res = j_st, j_res
            opt_audit = (
                None
                if cfg.mode == "full"
                else (
                    replace(
                        opt_audit,
                        baseline_score=float(final_res.objective),
                        improving_passive_swaps=(),
                        improving_support_swaps=(),
                        improving_discrete_swaps=(),
                    )
                    if opt_audit
                    else None
                )
            )

    if carry_best is not None:
        cf_st, cf_res = carry_best
        asc_ok = _non_start_asc_count(cf_st.asc_nodes) >= stage.asc_pts or not spec.allowed_ascendancies
        pts_ok = len(cf_st.shared_nodes) + max(len(cf_st.ws1_nodes), len(cf_st.ws2_nodes)) >= stage.passive_budget
        if asc_ok and pts_ok and _is_strictly_better(cf_res, final_res, tol=1e-5):
            rec_dl = max(deadline, time.perf_counter() + 45.0) if deadline is not None else None
            state, final_res, opt_audit = _polish_and_certify_stage(
                cf_st, graph, node_stats, cfg, prev_result=prev_result, deadline=rec_dl
            )
            if cf_res.legal and not final_res.legal:
                state, final_res = cf_st, cf_res

    if deadline is None or time.perf_counter() < deadline:
        sec_st0, sec_res0 = _optimize_secondary_skill_supports(state, cfg)
        if _is_strictly_better(sec_res0, final_res, tol=1e-6):
            state, final_res = sec_st0, sec_res0
            if opt_audit is not None:
                opt_audit = replace(opt_audit, baseline_score=float(final_res.objective))

    # Final post-polish sweep: Jewels + Anoint + Per-WS Spirit + Secondary/Herald Supports + WS Split
    post_improved = False
    if cfg.mode == "full" and (deadline is None or time.perf_counter() < deadline):
        if stage.act_num != 1 and state.jewels:
            j_st, j_res = _optimize_jewels(state, cfg)
            if _is_strictly_better(j_res, final_res, tol=1e-6):
                state, final_res, post_improved = j_st, j_res, True
        a_st, a_res = _optimize_anoint(state, cfg, node_stats)
        if _is_strictly_better(a_res, final_res, tol=1e-6):
            state, final_res, post_improved = a_st, a_res, True
        sp_st, sp_res = _optimize_spirit_and_persistent_supports(state, cfg)
        if _is_strictly_better(sp_res, final_res, tol=1e-6):
            state, final_res, post_improved = sp_st, sp_res, True
        sec_st, sec_res = _optimize_secondary_skill_supports(state, cfg)
        if _is_strictly_better(sec_res, final_res, tol=1e-6):
            state, final_res, post_improved = sec_st, sec_res, True
        ws_cap_f = ws_point_cap_for_stage(stage, state.asc_nodes)
        if cfg.enable_ws_split and ws_cap_f > 0 and (deadline is None or time.perf_counter() < deadline):
            ws_st, ws_res, _, _ = _optimize_passive_tree(
                state,
                replace(cfg, dp_iters=1, dp_max_real_evals=1),
                prev_result=prev_result,
                deadline=min(deadline, time.perf_counter() + 15.0) if deadline else None,
            )
            if _is_strictly_better(ws_res, final_res, tol=1e-5):
                state, final_res, post_improved = ws_st, ws_res, True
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

    dead_fin = dead_archetype_node_ids(spec, state.skills, items=state.items)
    can_strip = bool((set(state.shared_nodes) | set(state.ws1_nodes) | set(state.ws2_nodes)) & dead_fin) and (
        prev_result is None or stage.max_respec_from_prev is None or stage.max_respec_from_prev > 0
    )
    if can_strip or not (
        _hyg_clean(set(state.shared_nodes) | set(state.ws1_nodes), graph, spec.tree_root)
        and _hyg_clean(set(state.shared_nodes) | set(state.ws2_nodes), graph, spec.tree_root)
    ):
        lk_h = bool(prev_result and stage.max_respec_from_prev == 0)
        keep_w1 = tuple(n for n in state.ws1_nodes if n not in dead_fin)
        keep_w2 = tuple(n for n in state.ws2_nodes if n not in dead_fin)
        req_h = (set(prev_result.state.shared_nodes) if (lk_h and prev_result) else set()) | {
            str(s) for s in state.jewels
        }
        forb_h = (set(scoring.BANNED_PLAYFEEL_KEYSTONES) | set(dead_fin) | set(keep_w1) | set(keep_w2)) - req_h
        if stage.act_num == 1:
            forb_h.update(nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket"))
        st_sh = [n for n in state.shared_nodes if n not in dead_fin or n in req_h]
        if not prog.verify_connected(set(st_sh), spec.tree_root, graph.adj):
            cc_h, dq_h, ss_h = set(), deque([spec.tree_root]), set(st_sh)
            while dq_h:
                for nb in graph.adj.get(dq_h.popleft(), ()):
                    if nb in ss_h and nb not in cc_h:
                        cc_h.add(nb)
                        dq_h.append(nb)
            st_sh = _sorted_nodes(cc_h)
        sh_tgt_h = max(len(req_h), stage.passive_budget - max(len(keep_w1), len(keep_w2)))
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
        # Keep WS1/WS2 branches whenever still connected & clean; otherwise clear and fill shared budget.
        ws_still_ok = _hyg_clean(set(new_sh) | set(keep_w1), graph, spec.tree_root) and _hyg_clean(
            set(new_sh) | set(keep_w2), graph, spec.tree_root
        )
        state = copy.copy(state)
        if ws_still_ok:
            state.shared_nodes, state.ws1_nodes, state.ws2_nodes = new_sh, keep_w1, keep_w2
        else:
            state.shared_nodes = tuple(
                _enforce_clean_hygiene(
                    list(new_sh),
                    graph,
                    spec.tree_root,
                    stage.passive_budget,
                    _node_weights_fallback(node_stats),
                    required_nodes=req_h,
                    forbidden_nodes=(set(scoring.BANNED_PLAYFEEL_KEYSTONES) | set(dead_fin)) - req_h,
                    max_sockets=0 if stage.act_num == 1 else None,
                )
            )
            state.ws1_nodes, state.ws2_nodes = (), ()
        mf_h = _remaining_travel_flips(prev_result, state)
        state.travel_map = _plan_travel_map_for_state(
            state,
            prev_travel_map=prev_result.state.travel_map if prev_result else None,
            lock_prev_travel=lk_h or (mf_h == 0),
            max_travel_flips=mf_h,
            attr_safety_margin=cfg.attr_safety_margin,
        )
        state, final_res, opt_audit = _polish_and_certify_stage(
            state, graph, node_stats, cfg, prev_result=prev_result, deadline=deadline
        )

    state, final_res = _repair_stage_attributes(state, chosen_arch, cfg, prev_result)
    if not final_res.legal:
        w1_cur = state.items.get("Weapon1")
        wb_fb = (
            w1_cur.base_name
            if (w1_cur is not None and w1_cur.rarity == "Rare")
            else cat.legal_weapon_bases(spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv))[0].base_name
        )
        rare_tmpl = _assemble_stage_items(spec, stage, archetype=chosen_arch, weapon_base=wb_fb)
        for sl, it in list(state.items.items()):
            if it.rarity == "Unique" and sl in rare_tmpl and any(it.name in v for v in final_res.violations):
                tr = copy.copy(state)
                tr.items = {**state.items, sl: rare_tmpl[sl]}
                tr = _repair_late_resistances(tr, chosen_arch) if stage.require_ele_res_cap else tr
                tr, rr = _repair_stage_attributes(tr, chosen_arch, cfg, prev_result)
                if _is_strictly_better(rr, final_res, tol=0.0):
                    state, final_res, opt_audit = tr, rr, None
    if (
        not final_res.legal
        or not (final_res.spirit_ledger.is_legal and final_res.spirit_ws2.is_legal)
        or max(final_res.spirit_ledger.unreserved_spirit, final_res.spirit_ws2.unreserved_spirit) >= 10.0 - 1e-6
    ):
        state, final_res = _optimize_spirit_and_persistent_supports(state, cfg)
        state, final_res = _repair_stage_attributes(state, chosen_arch, cfg, prev_result)
    if deadline is None or time.perf_counter() < deadline:
        sec_st1, sec_res1 = _optimize_secondary_skill_supports(state, cfg)
        if _is_strictly_better(sec_res1, final_res, tol=1e-6):
            state, final_res = sec_st1, sec_res1
            if opt_audit is not None:
                opt_audit = replace(opt_audit, baseline_score=float(final_res.objective))
    if stage.min_pob_ehp > 0.0 and final_res.pob_ehp_est < stage.min_pob_ehp:
        for alt_st, _, alt_arch in gear_pool:
            tr = copy.copy(state)
            tr.items = copy.deepcopy(alt_st.items)
            tr = _repair_late_resistances(tr, alt_arch) if stage.require_ele_res_cap else tr
            tr.travel_map = _plan_travel_map_for_state(
                tr, attr_safety_margin=cfg.attr_safety_margin, use_progression_planner=True
            )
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
        )
        if _is_strictly_better(g_rec_res, final_res, tol=0.0):
            state, final_res, chosen_arch = g_rec_st, g_rec_res, g_rec_arch
            state, final_res = _repair_stage_attributes(state, chosen_arch, cfg, prev_result)
            if (
                not final_res.legal
                or max(final_res.spirit_ledger.unreserved_spirit, final_res.spirit_ws2.unreserved_spirit) >= 10.0 - 1e-6
            ):
                state, final_res = _optimize_spirit_and_persistent_supports(state, cfg)
                state, final_res = _repair_stage_attributes(state, chosen_arch, cfg, prev_result)

    # 4. Generic live PoB2 dual-set EHP & Res feedback + final recertification (guarded against live regressions!)
    state, final_res, chosen_arch, pob_w1, pob_w2, pob_ver, live_ch = _apply_live_pob_ehp_feedback(
        state, final_res, chosen_arch, gear_pool, cfg, prev_result
    )
    opt_audit = None if live_ch else opt_audit

    if opt_audit is not None and not opt_audit.passive_audit_complete and cfg.mode == "fast":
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
        if need_rc:
            pre_st, pre_res, pre_live = state, final_res, (pob_w1, pob_w2)
            rec_dl = max(deadline, time.perf_counter() + 90.0) if deadline is not None else None
            state, final_res, opt_audit = _polish_and_certify_stage(
                state, graph, node_stats, cfg, prev_result=prev_result, deadline=rec_dl
            )
            if pre_res.legal and not final_res.legal:
                state, final_res = pre_st, pre_res
            if (
                stage.min_pob_ehp > 0.0
                and cfg.use_live_pob_feedback
                and pre_live[0] is not None
                and pre_live[1] is not None
            ):
                from sebbuild_poe2.core import ehp_gate as _eg
                from sebbuild_poe2.unified import export as _ux

                if _eg.has_live_pob_ehp_env():
                    try:
                        dual = _ux.verify_dual_weapon_set_pob_ehp(
                            UnifiedBuildResults(
                                spec,
                                {stage.stage_num: UnifiedStageResult(stage.stage_num, stage.name, state, final_res)},
                            ),
                            enforce_floors=True,
                        )
                        pob_w1, pob_w2 = float(dual["ws1"][stage.tier]), float(dual["ws2"][stage.tier])
                    except ValueError:
                        state, final_res, pob_w1, pob_w2 = pre_st, pre_res, pre_live[0], pre_live[1]
                        oa = opt_audit
                        opt_audit = ep.StageOptimalityAudit(
                            stage.name,
                            float(final_res.objective),
                            oa.checked_passive_1for1 if oa else 0,
                            oa.checked_support_1swap if oa else 0,
                            oa.checked_support_2swap if oa else 0,
                            oa.checked_discrete if oa else 0,
                            passive_audit_complete=True,
                            support_audit_complete=True,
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
        state, final_res, opt_audit = _polish_and_certify_stage(
            state, graph, node_stats, cfg, prev_result=prev_result, deadline=deadline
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


def optimize_build(
    spec: BuildSpec, *, stages: Sequence[int | str] | None = None, config: OptimizerConfig | None = None
) -> UnifiedBuildResults:
    """Optimize all selected stages of ``spec`` in order with monotonic campaign & bounded respec progression."""
    cfg, results_by_num, prev = config or OptimizerConfig.full(), {}, None
    for st in _resolve_stage_selection(spec, stages):
        use_prev = prev if (prev is not None and (st.is_campaign or prev.stage_num == st.stage_num - 1)) else None
        sr = optimize_stage(spec, st, prev_result=use_prev, config=cfg)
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
