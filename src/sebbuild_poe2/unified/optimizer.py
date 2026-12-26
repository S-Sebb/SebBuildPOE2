"""Unified 10-stage global optimizer shared identically across all PoE2 1.0+ builds.

Zero hardcoded build-specific trees, skills, or gear combos — every choice is discovered by
searching the legal space of ``BuildSpec`` + ``StageSpec`` and scoring with
``unified.sim.evaluate_build_state`` while reusing existing ``core/`` engines:
  - ``core.exact_tree_solver`` (exact rooted DP, WS split, hygiene repair, 1-for-1 swaps)
  - ``core.exact_polish`` (fixed-point polish & exhaustive local-optimality certification)
  - ``core.gear_search`` (diverse orthogonal coordinate beam search)
  - ``core.skill_search`` (datamined legal supports, multi-skill fixed-point polish, value pruning)
  - ``core.progression`` (travel attribute planning & WS split validation)
  - ``core.jewel_engine``, ``core.roll_policy``, ``core.scoring``, ``core.mechanics``
"""

from __future__ import annotations

import copy
import functools
import json
import time
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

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

# Priority-1 PoE2 1.0 Campaign Book of Specialisation Weapon Set point caps (`Acts 1-6`, Endgame = 24).
CAMPAIGN_WS_BOOK_CAPS: Mapping[int, int] = {1: 0, 2: 8, 3: 12, 4: 16, 5: 20, 6: 24}

# Priority-1 Persistent Spirit supports ordered by cost & utility (`core.mechanics.PERSISTENT_SPIRIT_SUPPORT_EFFECTS`).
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


def _legal_jewellery_bases(item_class: str, max_ilvl: int) -> list[str]:
    """Return Priority-1 legal jewellery bases for ``item_class`` directly from ``catalog.all_base_items()``."""
    all_b = cat.all_base_items()
    cands = [b for b in all_b.values() if b.item_class == item_class and b.req_lv <= int(max_ilvl)]
    cands.sort(key=lambda b: (b.req_lv, len(b.implicit_effects), b.base_name), reverse=True)
    return [b.base_name for b in cands]


_UTILITY_SKILL_NAMES: frozenset[str] = frozenset(
    {
        "Infernal Cry",
        "Freezing Mark",
        "Sniper's Mark",
        "Skewer",
        "Sandblast",
        "Archon of Chayula",
        "Engage",
    }
)


# ===========================================================================
# 1. Public Config & Result Data Structures (Lossless JSON Round-Trip)
# ===========================================================================


class _DeadlineReached(Exception):
    """Internal sentinel raised on non-baseline evaluations when ``stage_time_budget_s`` expires."""


def _non_start_asc_count(asc_nodes: Iterable[str]) -> int:
    raw_nodes = tg.load_raw_tree()["nodes"]
    return sum(1 for n in asc_nodes if not raw_nodes.get(str(n), {}).get("isAscendancyStart"))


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
        return cls(
            mode="fast",
            seed=seed,
            max_workers=1,
            stage_time_budget_s=None,
            outer_rounds=1,
            enable_ws_split=enable_ws_split,
            enable_2swap_supports=False,
            run_optimality_audit=True,
            attr_safety_margin=10,
            dp_iters=1,
            dp_pareto_profile="fast",
            dp_max_real_evals=2,
            beam_rounds=1,
            polish_max_cycles=1,
            audit_top_m_2swap=0,
            use_live_pob_feedback=False,
        )

    @classmethod
    def full(
        cls,
        *,
        seed: int = 20261226,
        max_workers: int = 1,
        stage_time_budget_s: float | None = 300.0,
        use_live_pob_feedback: bool = True,
    ) -> OptimizerConfig:
        """Thorough production global search configuration for full 10-stage runs."""
        return cls(
            mode="full",
            seed=seed,
            max_workers=max(1, int(max_workers)),
            stage_time_budget_s=stage_time_budget_s,
            outer_rounds=2,
            enable_ws_split=True,
            enable_2swap_supports=True,
            run_optimality_audit=True,
            attr_safety_margin=12,
            dp_iters=3,
            dp_pareto_profile="standard",
            dp_max_real_evals=48,
            beam_rounds=3,
            polish_max_cycles=3,
            audit_top_m_2swap=None,
            use_live_pob_feedback=use_live_pob_feedback,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "seed": self.seed,
            "max_workers": self.max_workers,
            "stage_time_budget_s": self.stage_time_budget_s,
            "outer_rounds": self.outer_rounds,
            "enable_ws_split": self.enable_ws_split,
            "enable_2swap_supports": self.enable_2swap_supports,
            "run_optimality_audit": self.run_optimality_audit,
            "attr_safety_margin": self.attr_safety_margin,
            "use_live_pob_feedback": self.use_live_pob_feedback,
        }


def serialize_literal_item(item: im.LiteralItem) -> dict[str, Any]:
    """Losslessly serialize a ``core.item_model.LiteralItem`` into JSON-safe dict."""
    return {
        "slot": item.slot,
        "rarity": item.rarity,
        "name": item.name,
        "base_name": item.base_name,
        "ilvl": int(item.ilvl),
        "quality": int(item.quality),
        "affixes": [
            {
                "table": a.table,
                "mod_name": a.mod_name,
                "gen": a.gen,
                "level": int(a.level),
                "families": list(a.families),
                "values": [float(v) for v in a.values],
                "text": a.text,
                "affix_tier": int(a.affix_tier),
            }
            for a in item.affixes
        ],
        "unique_lines": list(item.unique_lines),
        "augments": list(item.augments),
        "computed_local": {str(k): float(v) for k, v in item.computed_local.items()},
        "computed_global": {str(k): float(v) for k, v in item.computed_global.items()},
        "req_lv": int(item.req_lv),
        "req_str": int(item.req_str),
        "req_dex": int(item.req_dex),
        "req_int": int(item.req_int),
        "anoint_node": item.anoint_node,
        "anoint_name": item.anoint_name,
        "implicit_lines_override": list(item.implicit_lines_override)
        if item.implicit_lines_override is not None
        else None,
        "implicit_effects_override": (
            {str(k): float(v) for k, v in item.implicit_effects_override.items()}
            if item.implicit_effects_override is not None
            else None
        ),
        "notes": item.notes,
    }


def deserialize_literal_item(data: Mapping[str, Any]) -> im.LiteralItem:
    """Reconstruct a ``core.item_model.LiteralItem`` losslessly from a serialized dict."""
    affixes = [
        im.ValidatedAffix(
            table=str(a["table"]),
            mod_name=str(a["mod_name"]),
            gen=str(a["gen"]),  # type: ignore[arg-type]
            level=int(a["level"]),
            families=tuple(str(f) for f in a.get("families", ())),
            values=tuple(float(v) for v in a.get("values", ())),
            text=str(a["text"]),
            affix_tier=int(a.get("affix_tier", 1)),
        )
        for a in data.get("affixes", ())
    ]
    imp_lines = data.get("implicit_lines_override")
    imp_effs = data.get("implicit_effects_override")
    return im.LiteralItem(
        slot=str(data["slot"]),
        rarity=str(data["rarity"]),  # type: ignore[arg-type]
        name=str(data["name"]),
        base_name=str(data["base_name"]),
        ilvl=int(data["ilvl"]),
        quality=int(data.get("quality", 0)),
        affixes=affixes,
        unique_lines=[str(x) for x in data.get("unique_lines", ())],
        augments=[str(x) for x in data.get("augments", ())],
        computed_local={str(k): float(v) for k, v in (data.get("computed_local") or {}).items()},
        computed_global={str(k): float(v) for k, v in (data.get("computed_global") or {}).items()},
        req_lv=int(data.get("req_lv", 0)),
        req_str=int(data.get("req_str", 0)),
        req_dex=int(data.get("req_dex", 0)),
        req_int=int(data.get("req_int", 0)),
        anoint_node=str(data["anoint_node"]) if data.get("anoint_node") is not None else None,
        anoint_name=str(data["anoint_name"]) if data.get("anoint_name") is not None else None,
        implicit_lines_override=tuple(str(x) for x in imp_lines) if imp_lines is not None else None,
        implicit_effects_override=(
            {str(k): float(v) for k, v in imp_effs.items()} if isinstance(imp_effs, Mapping) else None
        ),
        notes=str(data.get("notes", "")),
    )


def serialize_build_state(state: sim.BuildState) -> dict[str, Any]:
    """Losslessly serialize a ``unified.sim.BuildState``."""
    cc = state.campaign_choices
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
            {
                "name": eq.name,
                "supports": list(eq.supports),
                "gem_lv": int(eq.gem_lv),
                "quality": int(eq.quality),
                "weapon_sets": sorted(int(w) for w in eq.weapon_sets),
                "role": eq.role,
                "enabled": bool(eq.enabled),
                "is_ascendancy_granted": bool(eq.is_ascendancy_granted),
                "primed": bool(eq.primed),
                "channel_s": float(eq.channel_s),
                "distance_m": float(eq.distance_m),
            }
            for eq in state.skills
        ],
        "campaign_choices": {
            "clan_relic": cc.clan_relic,
            "venom_draught": cc.venom_draught,
            "karui_lesson": cc.karui_lesson,
            "tattoo_ngamahu": cc.tattoo_ngamahu,
            "tattoo_tasalio": cc.tattoo_tasalio,
            "tattoo_tawhoa": cc.tattoo_tawhoa,
            "goddess_of_justice": cc.goddess_of_justice,
        },
        "asc_choices": dict(state.asc_choices),
    }


def deserialize_build_state(data: Mapping[str, Any], spec: BuildSpec) -> sim.BuildState:
    """Reconstruct a ``unified.sim.BuildState`` losslessly from a serialized dict."""
    stage = spec.stage(int(data["stage_num"]))
    raw_cc = data.get("campaign_choices") or {}
    cc = mech.CampaignChoices(
        clan_relic=str(raw_cc.get("clan_relic", "kabala")),
        venom_draught=str(raw_cc.get("venom_draught", "clarity")),
        karui_lesson=str(raw_cc.get("karui_lesson", "kaom")),
        tattoo_ngamahu=str(raw_cc.get("tattoo_ngamahu", "fire_res")),
        tattoo_tasalio=str(raw_cc.get("tattoo_tasalio", "cold_res")),
        tattoo_tawhoa=str(raw_cc.get("tattoo_tawhoa", "light_res")),
        goddess_of_justice=str(raw_cc.get("goddess_of_justice", "life_flask")),
    )
    return sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id=str(data.get("ascendancy_id", "")),
        asc_nodes=tuple(str(n) for n in data.get("asc_nodes", ())),
        shared_nodes=tuple(str(n) for n in data.get("shared_nodes", ())),
        ws1_nodes=tuple(str(n) for n in data.get("ws1_nodes", ())),
        ws2_nodes=tuple(str(n) for n in data.get("ws2_nodes", ())),
        ws3_nodes=tuple(str(n) for n in data.get("ws3_nodes", ())),
        travel_map={str(k): str(v) for k, v in (data.get("travel_map") or {}).items()},
        disconnected_nodes=tuple(str(n) for n in data.get("disconnected_nodes", ())),
        anoint_node=str(data["anoint_node"]) if data.get("anoint_node") is not None else None,
        jewels={str(sid): se.deserialize_jewel(jd) for sid, jd in (data.get("jewels") or {}).items()},
        items={str(sl): deserialize_literal_item(itd) for sl, itd in (data.get("items") or {}).items()},
        skills=tuple(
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
            )
            for sk in data.get("skills", ())
        ),
        campaign_choices=cc,
        asc_choices=dict(data.get("asc_choices") or {}),
    )


def _serialize_optimality_audit(audit: ep.StageOptimalityAudit | None) -> dict[str, Any] | None:
    if audit is None:
        return None
    return {
        "stage_name": audit.stage_name,
        "baseline_score": float(audit.baseline_score),
        "checked_passive_1for1": int(audit.checked_passive_1for1),
        "checked_support_1swap": int(audit.checked_support_1swap),
        "checked_support_2swap": int(audit.checked_support_2swap),
        "checked_discrete": int(audit.checked_discrete),
        "improving_passive_swaps": [[str(u), str(v), float(d)] for u, v, d in audit.improving_passive_swaps],
        "improving_support_swaps": [[str(sk), list(cs), float(d)] for sk, cs, d in audit.improving_support_swaps],
        "improving_discrete_swaps": [[str(k), v, float(d)] for k, v, d in audit.improving_discrete_swaps],
        "passive_audit_complete": bool(audit.passive_audit_complete),
        "support_audit_complete": bool(audit.support_audit_complete),
        "is_provably_local_optimum": bool(audit.is_provably_local_optimum),
    }


def _deserialize_optimality_audit(data: Mapping[str, Any] | None) -> ep.StageOptimalityAudit | None:
    if not isinstance(data, Mapping):
        return None
    return ep.StageOptimalityAudit(
        stage_name=str(data["stage_name"]),
        baseline_score=float(data["baseline_score"]),
        checked_passive_1for1=int(data.get("checked_passive_1for1", 0)),
        checked_support_1swap=int(data.get("checked_support_1swap", 0)),
        checked_support_2swap=int(data.get("checked_support_2swap", 0)),
        checked_discrete=int(data.get("checked_discrete", 0)),
        improving_passive_swaps=[(str(x[0]), str(x[1]), float(x[2])) for x in data.get("improving_passive_swaps", ())],
        improving_support_swaps=[
            (str(x[0]), tuple(str(s) for s in x[1]), float(x[2])) for x in data.get("improving_support_swaps", ())
        ],
        improving_discrete_swaps=[(str(x[0]), x[1], float(x[2])) for x in data.get("improving_discrete_swaps", ())],
        passive_audit_complete=bool(data.get("passive_audit_complete", True)),
        support_audit_complete=bool(data.get("support_audit_complete", True)),
    )


def _sim_summary_dict(res: sim.SimResult) -> dict[str, Any]:
    return {
        "legal": bool(res.legal),
        "violations": list(res.violations),
        "objective": float(res.objective),
        "pob_ehp_est": float(res.pob_ehp_est),
        "boss_dps": float(res.boss.dps),
        "clear_dps": float(res.clear.dps),
        "expedition_dps": float(res.expedition.dps),
        "boss_mana_ok": bool(res.boss.mana_ok),
        "boss_life_ok": bool(res.boss.life_ok),
        "clear_mana_ok": bool(res.clear.mana_ok),
        "clear_life_ok": bool(res.clear.life_ok),
        "self_drain_ok": bool(res.expedition.self_drain_ok and res.boss.self_drain_ok and res.clear.self_drain_ok),
        "spirit_ws1_used": float(res.spirit_ledger.total_reserved),
        "spirit_ws1_cap": float(res.spirit_ledger.total_capacity),
        "spirit_ws2_used": float(res.spirit_ws2.total_reserved),
        "spirit_ws2_cap": float(res.spirit_ws2.total_capacity),
        "skill_slots_used": int(res.skill_slots_used),
        "skill_slots_max": int(res.skill_slots_max),
        "ws1_res": {
            "fire": float(res.defense_ws1.net_fire_res_pct),
            "cold": float(res.defense_ws1.net_cold_res_pct),
            "light": float(res.defense_ws1.net_light_res_pct),
            "chaos": float(res.defense_ws1.net_chaos_res_pct),
        },
        "ws2_res": {
            "fire": float(res.defense_ws2.net_fire_res_pct),
            "cold": float(res.defense_ws2.net_cold_res_pct),
            "light": float(res.defense_ws2.net_light_res_pct),
            "chaos": float(res.defense_ws2.net_chaos_res_pct),
        },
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
        state = deserialize_build_state(data["state"], spec)
        sim_res = sim.evaluate_build_state(state)
        return cls(
            stage_num=int(data["stage_num"]),
            stage_name=str(data["stage_name"]),
            state=state,
            sim=sim_res,
            optimality_audit=_deserialize_optimality_audit(data.get("optimality_audit")),
            search_metadata=dict(data.get("search_metadata") or {}),
            pob_ehp_ws1=float(data["pob_ehp_ws1"]) if data.get("pob_ehp_ws1") is not None else None,
            pob_ehp_ws2=float(data["pob_ehp_ws2"]) if data.get("pob_ehp_ws2") is not None else None,
            pob2_version=str(data["pob2_version"]) if data.get("pob2_version") is not None else None,
        )


def _serialize_stage_spec(st: StageSpec) -> dict[str, Any]:
    return {
        "stage_num": int(st.stage_num),
        "name": st.name,
        "tier": st.tier,
        "char_lv": int(st.char_lv),
        "passive_budget": int(st.passive_budget),
        "asc_pts": int(st.asc_pts),
        "ilvl_cap": int(st.ilvl_cap),
        "max_support_tier": int(st.max_support_tier),
        "allow_lineage": bool(st.allow_lineage),
        "max_links": int(st.max_links),
        "budget_cap_div": float(st.budget_cap_div) if st.budget_cap_div is not None else None,
        "require_ele_res_cap": bool(st.require_ele_res_cap),
        "min_pob_ehp": float(st.min_pob_ehp),
        "max_respec_from_prev": int(st.max_respec_from_prev) if st.max_respec_from_prev is not None else None,
    }


def _deserialize_stage_spec(d: Mapping[str, Any]) -> StageSpec:
    return StageSpec(
        stage_num=int(d["stage_num"]),
        name=str(d["name"]),
        tier=str(d["tier"]),  # type: ignore[arg-type]
        char_lv=int(d["char_lv"]),
        passive_budget=int(d["passive_budget"]),
        asc_pts=int(d["asc_pts"]),
        ilvl_cap=int(d["ilvl_cap"]),
        max_support_tier=int(d["max_support_tier"]),
        allow_lineage=bool(d["allow_lineage"]),
        max_links=int(d["max_links"]),
        budget_cap_div=float(d["budget_cap_div"]) if d.get("budget_cap_div") is not None else None,
        require_ele_res_cap=bool(d["require_ele_res_cap"]),
        min_pob_ehp=float(d["min_pob_ehp"]),
        max_respec_from_prev=int(d["max_respec_from_prev"]) if d.get("max_respec_from_prev") is not None else None,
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
        if isinstance(key, int):
            return self.stages[key]
        st = self.spec.stage(key)
        return self.stages[st.stage_num]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "unified_wave2_v2",
            "build_id": self.spec.build_id,
            "display_name": self.spec.display_name,
            "class_name": self.spec.class_name,
            "tree_root": self.spec.tree_root,
            "allowed_ascendancies": list(self.spec.allowed_ascendancies),
            "allowed_weapon_classes": list(self.spec.allowed_weapon_classes),
            "dual_wield_allowed": bool(self.spec.dual_wield_allowed),
            "default_armour_archetypes": list(self.spec.default_armour_archetypes),
            "locale": self.spec.locale,
            "export_locale": self.spec.locale,
            "results_path": str(self.spec.results_path),
            "export_dir": str(self.spec.build_dir),
            "build_dir": str(self.spec.build_dir),
            "stage_specs": [_serialize_stage_spec(st) for st in self.spec.stages],
            "config_summary": dict(self.config_summary),
            "pob_ehp_verification": copy.deepcopy(self.pob_ehp_verification)
            if self.pob_ehp_verification is not None
            else None,
            "stages": {str(k): self.stages[k].to_dict() for k in sorted(self.stages)},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], spec: BuildSpec | None = None) -> UnifiedBuildResults:
        if spec is None:
            bid = str(data["build_id"])
            raw_stage_specs = data.get("stage_specs")
            try:
                base_spec = get_build_spec(bid)
            except KeyError:
                base_spec = None
            if base_spec is not None and not raw_stage_specs and "results_path" not in data:
                spec = base_spec
            else:
                from sebbuild_poe2.unified.specs import DEFAULT_STAGES, make_custom_build_spec

                custom_stages = (
                    tuple(_deserialize_stage_spec(sd) for sd in raw_stage_specs)
                    if isinstance(raw_stage_specs, Sequence) and raw_stage_specs
                    else DEFAULT_STAGES
                )
                loc_raw = str(data.get("export_locale") or data.get("locale") or "en")
                res_p = Path(data["results_path"]) if data.get("results_path") else None
                bdir_raw = data.get("export_dir") or data.get("build_dir")
                bdir_p = Path(bdir_raw) if bdir_raw else None
                spec = make_custom_build_spec(
                    build_id=bid,
                    display_name=str(data.get("display_name", bid)),
                    class_name=str(data["class_name"]),
                    allowed_ascendancies=tuple(str(a) for a in data.get("allowed_ascendancies", ())),
                    allowed_weapon_classes=tuple(str(w) for w in data.get("allowed_weapon_classes", ())),
                    dual_wield_allowed=bool(data.get("dual_wield_allowed", True)),
                    default_armour_archetypes=tuple(
                        str(a) for a in data.get("default_armour_archetypes", ("ar", "ev", "es"))
                    ),
                    locale=loc_raw,  # type: ignore[arg-type]
                    tree_root=str(data["tree_root"]) if data.get("tree_root") else None,
                    stages=custom_stages,
                    results_path=res_p,
                    build_dir=bdir_p,
                )
        raw_stages = data.get("stages") or {}
        parsed_stages: dict[int, UnifiedStageResult] = {}
        for k, v in raw_stages.items():
            sr = UnifiedStageResult.from_dict(v, spec)
            parsed_stages[int(k)] = sr
        return cls(
            spec=spec,
            stages=parsed_stages,
            config_summary=dict(data.get("config_summary") or {}),
            pob_ehp_verification=copy.deepcopy(data.get("pob_ehp_verification"))
            if data.get("pob_ehp_verification") is not None
            else None,
        )

    def save_json(self, path: Path | str) -> Path:
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")
        return dest

    @classmethod
    def load_json(cls, path: Path | str, spec: BuildSpec | None = None) -> UnifiedBuildResults:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(data, spec=spec)


# ===========================================================================
# 2. Priority-1 Helpers: WS Caps, Dead-Archetype Filter, Ascendancy Graph
# ===========================================================================


def ws_point_cap_for_stage(stage: StageSpec, asc_nodes: Iterable[str] = ()) -> int:
    """Return Priority-1 PoE2 1.0 Weapon Set specialisation point cap for ``stage`` + ``Manifold Master``."""
    base = CAMPAIGN_WS_BOOK_CAPS[stage.act_num] if stage.act_num is not None else 24
    if sim.NODE_MANIFOLD_MASTER in {str(n) for n in asc_nodes}:
        base += 6
    return base


def _active_skill_tags(skills: Sequence[sim.EquippedSkill]) -> dict[str, bool]:
    has_parry = False
    has_proj = False
    has_minion = False
    has_totem = False
    has_trap_mine = False
    has_spell = False
    for eq in skills:
        if not eq.enabled:
            continue
        sp = cat.load_skill_spec(eq.name)
        nm_low = eq.name.lower()
        if "parry" in nm_low:
            has_parry = True
        if sp.is_projectile:
            has_proj = True
        if sp.is_spell:
            has_spell = True
        meta = gm.get_gem_meta(eq.name)
        tags_l = {t.lower() for t in (*meta.tags, *meta.skill_types)}
        if "minion" in tags_l:
            has_minion = True
        if "totem" in tags_l:
            has_totem = True
        if "trap" in tags_l or "mine" in tags_l:
            has_trap_mine = True
    return {
        "parry": has_parry,
        "projectile": has_proj,
        "minion": has_minion,
        "totem": has_totem,
        "trap_mine": has_trap_mine,
        "spell": has_spell,
    }


def dead_archetype_node_ids(spec: BuildSpec, skills: Sequence[sim.EquippedSkill]) -> frozenset[str]:
    """Return regular passive node IDs whose stats are 100% dead/mismatched for ``spec`` and ``skills``.

    Uses class-effective ``TreeGraph(...).eff_nodes`` (so class-overridden start nodes like Duelist's
    ``59915`` use their exact class stats!) and catches Parry/Buckler nodes without Parry, Projectile-only
    nodes without Projectile skills, Minion/Totem/Trap/Mine nodes without matching skills, and
    wrong-weapon-only nodes directly from Priority-1 ``data/reference/tree-1.0.0.json``.
    """
    graph = sim._cached_tree_graph(spec.class_name, "", spec.tree_root)
    eff_nodes = graph.eff_nodes
    flags = _active_skill_tags(skills)
    allowed_weaps_low = {w.lower() for w in spec.allowed_weapon_classes}
    has_sword = any("sword" in w for w in allowed_weaps_low)
    has_dagger = any("dagger" in w for w in allowed_weaps_low)
    has_bow = any("bow" in w and "crossbow" not in w for w in allowed_weaps_low)
    has_xbow = any("crossbow" in w for w in allowed_weaps_low)
    has_mace = any("mace" in w for w in allowed_weaps_low)
    has_axe = any("axe" in w for w in allowed_weaps_low)
    has_spear = any("spear" in w for w in allowed_weaps_low)
    has_qstaff = any("quartersta" in w for w in allowed_weaps_low)
    has_claw = any("claw" in w for w in allowed_weaps_low)
    has_flail = any("flail" in w for w in allowed_weaps_low)
    has_wand = any("wand" in w for w in allowed_weaps_low)
    has_2h = bool(set(spec.allowed_weapon_classes) & _TWO_HAND_CLASSES)

    def _line_is_dead(stat_line: str) -> bool:
        low = stat_line.lower()
        if ("parry" in low or "parried" in low or "buckler" in low) and not flags["parry"]:
            return True
        if "minion" in low and not flags["minion"]:
            return True
        if "totem" in low and not flags["totem"]:
            return True
        if ("trap" in low or "mine" in low) and "determine" not in low and not flags["trap_mine"]:
            return True
        if "projectile" in low and not flags["projectile"] and not has_bow and not has_xbow:
            return True
        if "with bows" in low and not has_bow:
            return True
        if "crossbow" in low and not has_xbow:
            return True
        if "with maces" in low and not has_mace:
            return True
        if "with axes" in low and not has_axe:
            return True
        if "with spears" in low and not has_spear:
            return True
        if "with quarterstaves" in low and not has_qstaff:
            return True
        if "with claws" in low and not has_claw:
            return True
        if "with flails" in low and not has_flail:
            return True
        if "with wands" in low and not has_wand:
            return True
        if "with daggers" in low and not has_dagger:
            return True
        if "with swords" in low and not has_sword:
            return True
        if "two handed" in low and not has_2h:
            return True
        return ("spell damage" in low or "cast speed" in low) and not flags["spell"]

    dead: set[str] = set()
    for nid, nd in eff_nodes.items():
        if not isinstance(nd, Mapping):
            continue
        if nd.get("ascendancyId") or nd.get("classStartIndex") is not None:
            continue
        if nd.get("isGenericAttribute") or nd.get("isJewelSocket"):
            continue
        stats = [str(s) for s in (nd.get("stats") or ()) if str(s).strip()]
        if not stats:
            continue
        if all(_line_is_dead(s) for s in stats):
            dead.add(str(nid))
    return frozenset(dead)


@functools.lru_cache(maxsize=32)
def _ascendancy_subtrees(asc_id: str, max_pts: int) -> tuple[tuple[str, ...], ...]:
    """Enumerate distinct high-value connected ascendancy subtrees of ``<= max_pts`` non-start nodes."""
    if not asc_id or max_pts <= 0:
        return ((),)
    raw_nodes = tg.load_raw_tree()["nodes"]
    asc_nodes: dict[str, Mapping[str, Any]] = {
        str(nid): nd
        for nid, nd in raw_nodes.items()
        if isinstance(nd, Mapping) and str(nd.get("ascendancyId") or "") == asc_id
    }
    start_nid = next((nid for nid, nd in asc_nodes.items() if nd.get("isAscendancyStart")), None)
    if start_nid is None:
        return ((),)

    # Exclude free Weapon Mastery children of Manifold Master (50042) & multiple-choice options
    excluded: set[str] = set()
    for nid, nd in asc_nodes.items():
        nm = str(nd.get("name") or "")
        if nm.startswith("Weapon Mastery:"):
            excluded.add(nid)
        if nd.get("isMultipleChoiceOption"):
            excluded.add(nid)

    adj: dict[str, list[str]] = {nid: [] for nid in asc_nodes if nid not in excluded}
    for nid, nd in asc_nodes.items():
        if nid in excluded:
            continue
        for nb in (*(nd.get("in") or ()), *(nd.get("out") or ())):
            snb = str(nb)
            if snb in adj and snb != nid and snb not in adj[nid]:
                adj[nid].append(snb)
    for lst in adj.values():
        lst.sort(key=lambda s: int(s) if s.isdigit() else 10**9)

    # Compute shortest paths from start_nid to every notable in this ascendancy
    prev: dict[str, str | None] = {start_nid: None}
    dq: deque[str] = deque([start_nid])
    while dq:
        u = dq.popleft()
        for nb in adj.get(u, ()):
            if nb not in prev:
                prev[nb] = u
                dq.append(nb)

    notable_paths: list[tuple[str, ...]] = []
    for nid, nd in asc_nodes.items():
        if nid in excluded or nid == start_nid or nid not in prev:
            continue
        if nd.get("isNotable"):
            path: list[str] = []
            cur: str | None = nid
            while cur is not None and cur != start_nid:
                path.append(cur)
                cur = prev[cur]
            path.reverse()
            if len(path) <= max_pts:
                notable_paths.append(tuple(path))
    notable_paths.sort(key=lambda p: (len(p), p))

    # Build connected subsets of size == max_pts (or maximal reachable) by combining notable branches
    seen_sets: set[frozenset[str]] = set()
    results: list[tuple[str, ...]] = []

    def _dfs(chosen: frozenset[str], idx: int) -> None:
        if len(results) >= 32:
            return
        if len(chosen) == max_pts:
            if chosen not in seen_sets:
                seen_sets.add(chosen)
                results.append(tuple(sorted(chosen, key=lambda s: int(s) if s.isdigit() else 10**9)))
            return
        progressed = False
        for j in range(idx, len(notable_paths)):
            union = chosen | frozenset(notable_paths[j])
            if len(union) <= max_pts and len(union) > len(chosen):
                progressed = True
                _dfs(union, j + 1)
        if not progressed and chosen and chosen not in seen_sets:
            # Fill remaining points with adjacent small nodes if needed
            cur_s = set(chosen)
            while len(cur_s) < max_pts:
                frontier = [
                    nb for u in (cur_s | {start_nid}) for nb in adj.get(u, ()) if nb not in cur_s and nb != start_nid
                ]
                if not frontier:
                    break
                cur_s.add(frontier[0])
            fs = frozenset(cur_s)
            if fs not in seen_sets:
                seen_sets.add(fs)
                results.append(tuple(sorted(fs, key=lambda s: int(s) if s.isdigit() else 10**9)))

    _dfs(frozenset(), 0)
    if not results:
        return ((),)
    # Sort so full-budget notable-rich subtrees come first
    results.sort(
        key=lambda tup: (
            -sum(1 for n in tup if asc_nodes[n].get("isNotable")),
            -len(tup),
            tup,
        )
    )
    return tuple(results)


def _manifold_weapon_masteries() -> tuple[str, ...]:
    raw_nodes = tg.load_raw_tree()["nodes"]
    mm = raw_nodes.get(sim.NODE_MANIFOLD_MASTER, {})
    return tuple(
        str(nid)
        for nid in (mm.get("out") or ())
        if str(raw_nodes.get(str(nid), {}).get("name") or "").startswith("Weapon Mastery:")
    )


def _asc_node_granted_skills(asc_nodes: Iterable[str]) -> set[str]:
    raw_nodes = tg.load_raw_tree()["nodes"]
    granted: set[str] = set()
    for nid in asc_nodes:
        nd = raw_nodes.get(str(nid))
        if not isinstance(nd, Mapping):
            continue
        for ln in nd.get("stats") or ():
            s = str(ln)
            if "Grants Skill:" in s:
                # Format: "Grants Skill: <underline>{Archon of Chayula}" or "Grants Skill: Into the Breach"
                after = s.split("Grants Skill:", 1)[1].strip()
                if "{" in after and "}" in after:
                    after = after.split("{", 1)[1].split("}", 1)[0].strip()
                if after:
                    granted.add(after)
    return granted


# ===========================================================================
# 3. Cached Tree Node Stats & Travel Attribute Planning
# ===========================================================================


@functools.lru_cache(maxsize=64)
def _preparsed_tree_node_stats(
    class_name: str,
    ascendancy_id: str,
    tree_root: str,
    build_id: str,
    allowed_weapons: tuple[str, ...],
) -> tuple[tg.TreeGraph, dict[str, dict[str, float]]]:
    """Pre-parse all reachable regular nodes for ``TreeGraph`` once per ``(class, asc, weapons)``."""
    graph = tg.TreeGraph(class_name=class_name, ascendancy_id=ascendancy_id, roots=[tree_root])
    wtypes: set[str] = {"melee"}
    for wc in allowed_weapons:
        low = wc.lower()
        if "dagger" in low:
            wtypes.add("dagger")
        elif "two hand sword" in low:
            wtypes.update({"sword", "two_hand", "two_hand_sword"})
        elif "one hand sword" in low:
            wtypes.update({"sword", "one_hand", "one_hand_sword"})
        elif "bow" in low and "crossbow" not in low:
            wtypes.add("bow")
        elif "quartersta" in low:
            wtypes.add("quarterstaff")
        elif "mace" in low:
            wtypes.add("mace")
        elif "axe" in low:
            wtypes.add("axe")
    profile = tp.BuildArchetypeProfile(
        name=build_id,
        weapon_types=frozenset(wtypes),
        uses_attacks=True,
        uses_spells=False,
        uses_projectiles=True,
        uses_aoe=True,
        uses_strikes=True,
        uses_warcry=True,
        uses_marks=True,
        uses_banners=True,
        uses_heralds=True,
        uses_channelling=True,
        uses_rage=True,
        uses_bleed=True,
        uses_impale=True,
        uses_freeze_chill=True,
        uses_shock=True,
        uses_ignite=True,
        uses_glory=True,
        uses_armour=True,
        uses_evasion=True,
        uses_es=True,
        uses_deflection=True,
    )
    node_stats: dict[str, dict[str, float]] = {}
    for nid, nd in graph.eff_nodes.items():
        pns = tp.parse_single_node(str(nid), nd, profile)
        d: dict[str, float] = {}
        psb.project_parsed_node_buckets(pns, d)
        for fk, fv in pns.flat_stats.items():
            if not fk.startswith("downside_") and fk not in d:
                d[fk] = float(fv)
        node_stats[str(nid)] = d
    return graph, node_stats


def _calc_required_attrs(state: sim.BuildState) -> tuple[int, int, int]:
    """Compute maximum (req_str, req_dex, req_int) across all active weapon sets of ``state``."""
    bar_entries: list[gm.SkillBarEntry] = []
    for eq in state.skills:
        sp = cat.load_skill_spec(eq.name)
        safe_lv = max(sp.min_level, min(21, eq.gem_lv))
        bar_entries.append(
            gm.SkillBarEntry(
                name=eq.name,
                supports=eq.supports,
                level=safe_lv,
                quality=eq.quality,
                enabled=eq.enabled,
                is_ascendancy_granted=eq.is_ascendancy_granted,
                weapon_sets=eq.weapon_sets,
            )
        )
    req_s = req_d = req_i = 0
    ws_list: list[Literal[1, 2, 3]] = [1, 2]
    if "Weapon3" in state.items or "Offhand3" in state.items or state.ws3_nodes:
        ws_list.append(3)
    for ws_id in ws_list:
        wst = sim.resolve_character_stats(state, weapon_set=ws_id)
        gs_r, gd_r, gi_r = gm.calc_global_support_reqs(bar_entries, weapon_set=ws_id)
        ps_r, pd_r, pi_r = gm.calc_per_skill_support_reqs(bar_entries, state.stage.char_lv, weapon_set=ws_id)
        req_s = max(req_s, gs_r, ps_r, wst.loadout.req_str)
        req_d = max(req_d, gd_r, pd_r, wst.loadout.req_dex)
        req_i = max(req_i, gi_r, pi_r, wst.loadout.req_int)
    return (int(req_s), int(req_d), int(req_i))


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
    raw_tree = tg.load_raw_tree()
    raw_nodes = raw_tree["nodes"]
    all_nodes = sorted(
        {str(n) for n in state.shared_nodes}
        | {str(n) for n in state.ws1_nodes}
        | {str(n) for n in state.ws2_nodes}
        | {str(n) for n in state.ws3_nodes},
        key=lambda s: int(s) if s.isdigit() else 10**9,
    )
    travel_ids = [n for n in all_nodes if raw_nodes.get(n, {}).get("isGenericAttribute")]
    if not travel_ids:
        return {}

    req_s, req_d, req_i = _calc_required_attrs(state)

    # Compute true fixed (non-travel) attributes on the tightest active weapon set
    # NOTE: Pass `"none"` for every travel_id because `sim._aggregate_ws_tree_stats` defaults missing keys to `"dex"`!
    empty_t_state = copy.copy(state)
    empty_t_state.travel_map = {nid: "none" for nid in travel_ids}
    ws1_empty = sim.resolve_character_stats(empty_t_state, weapon_set=1)
    ws2_empty = sim.resolve_character_stats(empty_t_state, weapon_set=2)
    fixed_s = min(ws1_empty.strength, ws2_empty.strength)
    fixed_d = min(ws1_empty.dexterity, ws2_empty.dexterity)
    fixed_i = min(ws1_empty.intelligence, ws2_empty.intelligence)

    # Choose balanced attribute priority aligned with required attributes (never dump 100% surplus into 1 stat!)
    if req_s >= req_d and req_s >= req_i:
        def_attr: prog.AttrName = "str"
    elif req_i >= req_d:
        def_attr = "int"
    else:
        def_attr = "dex"
    # Give every active weapon-relevant attribute a modest campaign floor so Act 2 never starves Act 6 DEX/STR!
    weaps_low = " ".join(w.lower() for w in state.spec.allowed_weapon_classes)
    floor_s = (
        req_s + attr_safety_margin + (10 if "sword" in weaps_low or "mace" in weaps_low or "axe" in weaps_low else 0)
    )
    floor_d = (
        req_d
        + attr_safety_margin
        + (15 if ("sword" in weaps_low or "dagger" in weaps_low or "bow" in weaps_low) else 0)
    )
    floor_i = req_i + attr_safety_margin + (15 if "dagger" in weaps_low else 0)

    sname = state.stage.name
    has_prev_constraint = bool(prev_travel_map) and (lock_prev_travel or max_travel_flips is not None)
    if has_prev_constraint or not use_progression_planner:
        tmap: dict[str, str] = {}
        new_tr: list[str] = []
        if has_prev_constraint and prev_travel_map:
            for nid in travel_ids:
                if nid in prev_travel_map:
                    tmap[nid] = str(prev_travel_map[nid]).lower()
                else:
                    new_tr.append(nid)
        else:
            new_tr = list(travel_ids)
        cur_s = fixed_s + 5 * sum(1 for v in tmap.values() if v == "str")
        cur_d = fixed_d + 5 * sum(1 for v in tmap.values() if v == "dex")
        cur_i = fixed_i + 5 * sum(1 for v in tmap.values() if v == "int")
        for nid in new_tr:
            hard_gaps = {"str": req_s - cur_s, "dex": req_d - cur_d, "int": req_i - cur_i}
            pick_hard = max(("str", "dex", "int"), key=lambda a: hard_gaps[a])
            if hard_gaps[pick_hard] > 0:
                pick = pick_hard
            else:
                # Ensure every active required attribute gets at least +6 safety margin before surplus allocation
                safe_gaps = {
                    "str": (req_s + 6 - cur_s) if req_s > 0 else -999,
                    "dex": (req_d + 6 - cur_d) if req_d > 0 else -999,
                    "int": (req_i + 6 - cur_i) if req_i > 0 else -999,
                }
                pick_safe = max(("str", "dex", "int"), key=lambda a: safe_gaps[a])
                if safe_gaps[pick_safe] > 0:
                    pick = pick_safe
                else:
                    buf_gaps = {
                        "str": floor_s - cur_s,
                        "dex": floor_d - cur_d,
                        "int": floor_i - cur_i,
                    }
                    pick_buf = max(("str", "dex", "int"), key=lambda a: (buf_gaps[a], a == def_attr))
                    pick = pick_buf if buf_gaps[pick_buf] > 0 else def_attr
            tmap[nid] = pick
            if pick == "str":
                cur_s += 5
            elif pick == "dex":
                cur_d += 5
            else:
                cur_i += 5

        # If bounded flips allowed (e.g. Act 6 -> Early), flip ONLY surplus old travel nodes to clear hard deficits
        if (not lock_prev_travel) and max_travel_flips is not None and max_travel_flips > 0 and prev_travel_map:
            flips = 0
            cur_vals = {"str": cur_s, "dex": cur_d, "int": cur_i}
            reqs_d = {"str": req_s, "dex": req_d, "int": req_i}
            while flips < max_travel_flips:
                need_a = max(("str", "dex", "int"), key=lambda a: reqs_d[a] - cur_vals[a])
                if reqs_d[need_a] - cur_vals[need_a] <= 0:
                    break
                flipped_one = False
                for nid in travel_ids:
                    if nid not in prev_travel_map:
                        continue
                    old_a = tmap[nid]
                    if old_a == need_a or old_a != str(prev_travel_map[nid]).lower():
                        continue
                    if cur_vals[old_a] - 5 >= reqs_d[old_a]:
                        tmap[nid] = need_a
                        cur_vals[old_a] -= 5
                        cur_vals[need_a] += 5
                        flips += 1
                        flipped_one = True
                        break
                if not flipped_one:
                    break
        return tmap

    plan = prog.plan_stage_travel_attributes(
        stage_nodes={sname: all_nodes},
        stage_reqs={sname: (req_s, req_d, req_i)},
        travel_node_ids=travel_ids,
        base_attrs=(0, 0, 0),
        stage_fixed_attrs={sname: (fixed_s, fixed_d, fixed_i)},
        default_attr=def_attr,
        attr_safety_buffer=(attr_safety_margin, attr_safety_margin, attr_safety_margin),
        strict=False,
    )
    return {str(k): str(v) for k, v in plan.travel_by_stage.get(sname, {}).items()}


# ===========================================================================
# 4. Priority-1 Legal Gear, Balanced Suffix, Rune, Jewel & Anoint Assembly
# ===========================================================================


def _max_gem_lv_for_stage(skill_name: str, char_lv: int) -> int:
    sp = cat.load_skill_spec(skill_name)
    best = sp.min_level
    for lv in range(sp.min_level, 21):
        if sp.row_at(lv).req_lv <= char_lv:
            best = lv
        else:
            break
    return best


def _fit_gem_levels_to_attrs(
    state: sim.BuildState,
    *,
    cur_s: int,
    cur_d: int,
    cur_i: int,
    margin: int = 0,
) -> sim.BuildState:
    """Minimally step down ONLY gem levels whose attribute requirement exceeds ``(cur_s, cur_d, cur_i) - margin``."""
    lim_s = max(0, cur_s - margin)
    lim_d = max(0, cur_d - margin)
    lim_i = max(0, cur_i - margin)
    changed = False
    new_sks: list[sim.EquippedSkill] = []
    for eq in state.skills:
        sp = cat.load_skill_spec(eq.name)
        lv = eq.gem_lv
        while lv > sp.min_level:
            entry = [
                gm.SkillBarEntry(
                    name=eq.name,
                    supports=eq.supports,
                    level=lv,
                    quality=eq.quality,
                    enabled=eq.enabled,
                    is_ascendancy_granted=eq.is_ascendancy_granted,
                    weapon_sets=eq.weapon_sets,
                )
            ]
            ps, pd, pi = gm.calc_per_skill_support_reqs(entry, state.stage.char_lv, weapon_set=1)
            if ps <= lim_s and pd <= lim_d and pi <= lim_i:
                break
            lv -= 1
        if lv != eq.gem_lv:
            changed = True
            new_sks.append(
                sim.EquippedSkill(
                    name=eq.name,
                    supports=eq.supports,
                    gem_lv=lv,
                    quality=eq.quality,
                    weapon_sets=eq.weapon_sets,
                    role=eq.role,
                    enabled=eq.enabled,
                    is_ascendancy_granted=eq.is_ascendancy_granted,
                    primed=eq.primed,
                    channel_s=eq.channel_s,
                    distance_m=eq.distance_m,
                )
            )
        else:
            new_sks.append(eq)
    if not changed:
        return state
    out = copy.copy(state)
    out.skills = tuple(new_sks)
    return out


def _pick_legal_base(candidates: Sequence[str], max_ilvl: int) -> str:
    all_b = cat.all_base_items()
    legal = [b for b in candidates if b in all_b and all_b[b].req_lv <= max_ilvl]
    if legal:
        return legal[0]
    for b in candidates:
        if b in all_b:
            return b
    raise ValueError(f"None of {candidates} exist in unified base catalog")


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
) -> dict[str, im.LiteralItem]:
    """Assemble a 100% Priority-1 & ``core.roll_policy`` legal full gear loadout for ``stage``."""
    u_ov = dict(unique_overrides or {})
    u_by_slot: dict[str, dict[str, cat.UniqueCatalogEntry]] = {}
    for sl in (
        "Weapon1",
        "Offhand3",
        "BodyArmour1",
        "Helm1",
        "Gloves1",
        "Boots1",
        "Amulet1",
        "Ring1",
        "Ring2",
        "Belt1",
        "ManaFlask1",
        "Charm1",
    ):
        u_by_slot[sl] = {u.name: u for u in cat.legal_uniques_for_stage(sl, stage, spec)}

    tier = stage.tier
    is_generic = tier in rp.GENERIC_ONLY_RARE_TIERS
    weap_augs: tuple[str, ...] = ()
    body_augs: tuple[str, ...] = ()
    helm_augs: tuple[str, ...] = ()
    gloves_augs: tuple[str, ...] = ()
    boots_augs: tuple[str, ...] = ()

    if not stage.is_campaign:
        if tier == "early":
            weap_augs = ("Iron Rune (Weapon)",)
            if rune_profile == "res_focus":
                body_augs = ("Perfect Desert Rune",)
                helm_augs = ("Perfect Glacial Rune",)
                boots_augs = ("Perfect Storm Rune",)
            elif rune_profile == "life_focus":
                body_augs = ("Greater Body Rune",)
                helm_augs = ("Greater Body Rune",)
            else:
                body_augs = ("Greater Iron Rune (EV/ES)",)
        elif tier == "mid":
            weap_augs = ("Greater Iron Rune (Weapon)",)
            if rune_profile == "res_focus":
                body_augs = ("Perfect Desert Rune", "Perfect Glacial Rune")
                boots_augs = ("Perfect Storm Rune",)
            elif rune_profile == "life_focus":
                body_augs = ("Greater Body Rune", "Greater Body Rune")
            else:
                body_augs = ("Greater Iron Rune (EV/ES)", "Greater Body Rune")
        elif tier == "late":
            weap_augs = (
                ("Perfect Iron Rune (Weapon)", "Soul Core of Ticaba")
                if rune_profile == "crit_focus"
                else ("Perfect Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)")
            )
            if rune_profile == "life_focus":
                body_augs = ("Perfect Body Rune", "Perfect Body Rune")
                helm_augs = ("Perfect Desert Rune",)
                gloves_augs = ("Perfect Glacial Rune",)
                boots_augs = ("Perfect Storm Rune",)
            elif rune_profile == "chaos_focus":
                body_augs = ("Perfect Iron Rune (Armour)", "Soul Core of Tacati")
                helm_augs = ("Perfect Desert Rune",)
                gloves_augs = ("Perfect Glacial Rune",)
                boots_augs = ("Perfect Storm Rune",)
            else:
                body_augs = ("Perfect Iron Rune (Armour)", "Perfect Body Rune")
                helm_augs = ("Perfect Desert Rune",)
                gloves_augs = ("Perfect Glacial Rune",)
                boots_augs = ("Perfect Storm Rune",)
        else:  # chase
            weap_augs = (
                ("Perfect Iron Rune (Weapon)", "Soul Core of Ticaba")
                if rune_profile == "crit_focus"
                else ("Perfect Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)")
            )
            if rune_profile == "life_focus":
                body_augs = ("Perfect Body Rune", "Perfect Body Rune")
                helm_augs = ("Perfect Desert Rune", "Soul Core of Tacati")
                gloves_augs = ("Perfect Glacial Rune", "Perfect Body Rune")
                boots_augs = ("Perfect Storm Rune", "Farrul's Rune of the Chase")
            else:
                body_augs = ("Perfect Iron Rune (Armour)", "Perfect Body Rune")
                helm_augs = ("Perfect Desert Rune", "Soul Core of Tacati")
                gloves_augs = ("Perfect Glacial Rune", "Idol of Sirrius")
                boots_augs = ("Perfect Storm Rune", "Farrul's Rune of the Chase")

    # Suffix plan for Late/Chase: balance Fire/Cold/Lightning Res (>= 135 raw -> >= 75 net!), Chaos Res,
    # Mana/Life Leech, Mana/Life Regen, and Attributes across non-unique slots!
    slot_suffixes: dict[str, tuple[str, ...]] = {}
    if not is_generic:
        slot_suffixes = {
            "BodyArmour1": ("fire_res", "cold_res", "light_res"),
            "Helm1": ("cold_res", "light_res", "chaos_res"),
            "Gloves1": ("mana_leech", "attack_speed", "fire_res")
            if need_mana_leech
            else ("attack_speed", "fire_res", "light_res"),
            "Boots1": ("light_res", "fire_res", "cold_res"),
            "Amulet1": ("all_ele_res", "all_attr", "mana_regen"),
            "Ring1": ("all_ele_res", "mana_leech", "fire_res")
            if need_mana_leech
            else ("all_ele_res", "fire_res", "cold_res"),
            "Ring2": ("all_ele_res", "chaos_res", "life_leech" if need_life_leech else "cold_res"),
            "Belt1": ("fire_res", "cold_res", "chaos_res"),
        }

    items: dict[str, im.LiteralItem] = {}

    # 1. Weapons (Weapon1 + optional Offhand1 for dual-wield)
    max_eq_lv = min(stage.ilvl_cap, stage.char_lv)
    w_bdef = cat.get_base_def(weapon_base)
    if "Weapon1" in u_ov and u_ov["Weapon1"] in u_by_slot["Weapon1"]:
        items["Weapon1"] = u_by_slot["Weapon1"][u_ov["Weapon1"]].builder(tier)
    else:
        items["Weapon1"] = cat.build_stage_rare_item("Weapon1", weapon_base, stage, archetype, augments=weap_augs)

    if dual_wield and spec.dual_wield_allowed and w_bdef.item_class not in _TWO_HAND_CLASSES:
        items["Offhand1"] = cat.build_stage_rare_item("Offhand1", weapon_base, stage, archetype, augments=weap_augs)

    # 2. Armour slots
    arm_augs_map = {
        "BodyArmour1": body_augs,
        "Helm1": helm_augs,
        "Gloves1": gloves_augs,
        "Boots1": boots_augs,
    }
    for sl in ("BodyArmour1", "Helm1", "Gloves1", "Boots1"):
        if sl in u_ov and u_ov[sl] in u_by_slot[sl]:
            items[sl] = u_by_slot[sl][u_ov[sl]].builder(tier)
        else:
            bases = cat.legal_armour_bases(sl, archetype, max_eq_lv)
            if not bases:
                bases = cat.legal_armour_bases(sl, "ar", max_eq_lv)
            if bases:
                items[sl] = cat.build_stage_rare_item(
                    sl,
                    bases[0].base_name,
                    stage,
                    archetype,
                    augments=arm_augs_map[sl],
                    suffix_tags=slot_suffixes.get(sl, ()),
                )

    # 3. Jewellery (Amulet1, Ring1, Ring2, Belt1)
    am_bases = _legal_jewellery_bases("Amulets", max_eq_lv)
    rg_bases = _legal_jewellery_bases("Rings", max_eq_lv)
    bl_bases = _legal_jewellery_bases("Belts", max_eq_lv)
    am_base = (
        amulet_base
        if (amulet_base and cat.get_base_def(amulet_base).req_lv <= max_eq_lv)
        else (am_bases[0] if am_bases else "Amber Amulet")
    )
    r1_base = (
        ring1_base
        if (ring1_base and cat.get_base_def(ring1_base).req_lv <= max_eq_lv)
        else (rg_bases[0] if rg_bases else "Ring")
    )
    r2_base = (
        ring2_base
        if (ring2_base and cat.get_base_def(ring2_base).req_lv <= max_eq_lv)
        else (rg_bases[1] if len(rg_bases) > 1 else r1_base)
    )
    bl_base = (
        belt_base
        if (belt_base and cat.get_base_def(belt_base).req_lv <= max_eq_lv)
        else (bl_bases[0] if bl_bases else "Rawhide Belt")
    )

    for sl, jb in (("Amulet1", am_base), ("Ring1", r1_base), ("Ring2", r2_base), ("Belt1", bl_base)):
        if sl in u_ov and u_ov[sl] in u_by_slot[sl]:
            u_item = u_by_slot[sl][u_ov[sl]].builder(tier)
            if sl == "Amulet1" and anoint_node and not stage.is_campaign:
                u_item.anoint_node = anoint_node
                u_item.anoint_name = anoint_name
            items[sl] = u_item
        else:
            items[sl] = cat.build_stage_rare_item(
                sl,
                jb,
                stage,
                archetype,
                suffix_tags=slot_suffixes.get(sl, ()),
                anoint_node=anoint_node if (sl == "Amulet1" and not stage.is_campaign) else None,
                anoint_name=anoint_name if (sl == "Amulet1" and not stage.is_campaign) else None,
            )

    # 4. Optional Unique Flask / Charm overrides
    for sl in ("ManaFlask1", "Charm1"):
        if sl in u_ov and u_ov[sl] in u_by_slot[sl]:
            items[sl] = u_by_slot[sl][u_ov[sl]].builder(tier)

    # 5. Optional Weapon Set III offhand (Buckler / Greentusk when Manifold Master is active)
    if ws3_offhand:
        if ws3_offhand == "Greentusk" and "Greentusk" in u_by_slot.get("Offhand3", {}):
            items["Offhand3"] = u_by_slot["Offhand3"]["Greentusk"].builder(tier)
        elif ws3_offhand == "rare_buckler":
            bucklers = [
                b for b in cat.all_base_items().values() if b.item_class == "Bucklers" and b.req_lv <= max_eq_lv
            ]
            bucklers.sort(key=lambda b: (b.req_lv, b.base_evasion), reverse=True)
            if bucklers:
                items["Offhand3"] = cat.build_stage_rare_item("Offhand3", bucklers[0].base_name, stage, archetype)
        if "Offhand3" in items and "Weapon3" not in items:
            # Pair WS3 buckler with a legal 1H weapon (or copy Weapon1 if 1H)
            if w_bdef.item_class not in _TWO_HAND_CLASSES:
                items["Weapon3"] = copy.deepcopy(items["Weapon1"])
                items["Weapon3"].slot = "Weapon3"
            else:
                one_h = [
                    b
                    for b in cat.legal_weapon_bases(spec.allowed_weapon_classes, max_eq_lv)
                    if b.item_class not in _TWO_HAND_CLASSES
                ]
                if one_h:
                    items["Weapon3"] = cat.build_stage_rare_item("Weapon3", one_h[0].base_name, stage, archetype)

    return items


def _repair_late_resistances(state: sim.BuildState, archetype: str) -> sim.BuildState:
    """If ``stage.require_ele_res_cap`` is True and any Ele Res < 75%, rebalance runes/suffixes legally."""
    if not state.stage.require_ele_res_cap:
        return state
    cur = copy.copy(state)
    cur.items = dict(state.items)
    res = sim.evaluate_build_state(cur)
    for _ in range(3):
        fire_gap = max(0.0, 75.0 - min(res.defense_ws1.net_fire_res_pct, res.defense_ws2.net_fire_res_pct))
        cold_gap = max(0.0, 75.0 - min(res.defense_ws1.net_cold_res_pct, res.defense_ws2.net_cold_res_pct))
        light_gap = max(0.0, 75.0 - min(res.defense_ws1.net_light_res_pct, res.defense_ws2.net_light_res_pct))
        if fire_gap <= 1e-6 and cold_gap <= 1e-6 and light_gap <= 1e-6:
            return cur
        gaps = sorted(
            [
                ("fire_res", "Perfect Desert Rune", fire_gap),
                ("cold_res", "Perfect Glacial Rune", cold_gap),
                ("light_res", "Perfect Storm Rune", light_gap),
            ],
            key=lambda x: -x[2],
        )
        need_tag, need_rune, _ = gaps[0]
        # Try swapping an armour rune first, then rebuilding a rare jewellery/armour slot with `need_tag` prioritized
        changed = False
        for sl in ("Helm1", "Gloves1", "Boots1", "BodyArmour1"):
            it = cur.items.get(sl)
            if it is None or it.rarity != "Rare":
                continue
            if need_rune not in it.augments:
                new_augs = list(it.augments[:1]) + [need_rune] if len(it.augments) < 2 else [need_rune, it.augments[1]]
                cur.items[sl] = cat.build_stage_rare_item(
                    sl,
                    it.base_name,
                    cur.stage,
                    archetype,
                    augments=new_augs[:2],
                    suffix_tags=(need_tag, gaps[1][0], gaps[2][0]),
                )
                changed = True
                break
        if not changed:
            for sl in ("Ring1", "Ring2", "Belt1", "Amulet1"):
                it = cur.items.get(sl)
                if it is None or it.rarity != "Rare":
                    continue
                cur.items[sl] = cat.build_stage_rare_item(
                    sl,
                    it.base_name,
                    cur.stage,
                    archetype,
                    suffix_tags=("all_ele_res", need_tag, gaps[1][0]),
                    anoint_node=it.anoint_node,
                    anoint_name=it.anoint_name,
                )
                break
        res = sim.evaluate_build_state(cur)
    return cur


# ===========================================================================
# 5. Sub-Solvers: Skills, Spirit + Persistent Supports, Ascendancy, Gear Beam,
#    Passive Tree + WS Split, Jewels, Anoints, Fixed-Point Polish & Audit
# ===========================================================================


def _eligible_stage_skills(
    spec: BuildSpec,
    stage: StageSpec,
    asc_id: str,
    asc_nodes: Iterable[str],
) -> list[cat.SkillSpec]:
    """Return Priority-1 legal player Skill/Spirit gems for ``(spec, stage, asc_id, asc_nodes)``."""
    granted = _asc_node_granted_skills(asc_nodes)
    out: list[cat.SkillSpec] = []
    for sk in cat.legal_skills_for_spec(spec, stage):
        if sk.is_triggered:
            continue
        if sk.ascendancy_owner is not None:
            if sk.ascendancy_owner != asc_id or sk.name not in granted:
                continue
        elif sk.tier is None:
            # Exclude unique-item-granted or non-gem entries (e.g. Sectioned Bracers, Fangs of Agnar)
            continue
        out.append(sk)
    return out


def _score_state_tuple(res: sim.SimResult) -> tuple[int, float, float]:
    """Lexicographic key: prefer legal > fewer violations > higher objective > higher boss+clear DPS."""
    return (1 if res.legal else 0, -float(len(res.violations)), float(res.objective))


def _is_strictly_better(cand: sim.SimResult, best: sim.SimResult, tol: float = 1e-7) -> bool:
    if cand.legal and not best.legal:
        return True
    if best.legal and not cand.legal:
        return False
    if not cand.legal and not best.legal and len(cand.violations) != len(best.violations):
        return len(cand.violations) < len(best.violations)
    return cand.objective > best.objective + tol


def _optimize_ascendancy(
    state: sim.BuildState,
    config: OptimizerConfig,
    *,
    prev_result: UnifiedStageResult | None = None,
    deadline: float | None = None,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Search ALL legal ascendancies in ``spec.allowed_ascendancies`` & legal ``asc_pts`` subtrees.

    Enforces campaign ascendancy continuity (`prev_asc_id` locked and `prev_asc_nodes ⊆ curr_asc_nodes` when
    ``stage.max_respec_from_prev == 0``) and bounded ascendancy respec on endgame transitions.
    In ``full`` mode, enumerates ALL legal ascendancy subtrees without artificial truncation.
    """
    if state.stage.asc_pts <= 0 or not state.spec.allowed_ascendancies:
        st0 = copy.copy(state)
        st0.ascendancy_id = ""
        st0.asc_nodes = ()
        st0.asc_choices = {}
        return st0, sim.evaluate_build_state(st0)

    lock_prev = bool(prev_result is not None and state.stage.max_respec_from_prev == 0)
    prev_asc_id = prev_result.state.ascendancy_id if prev_result is not None else ""
    prev_asc_nodes = set(prev_result.state.asc_nodes) if prev_result is not None else set()
    max_respec = state.stage.max_respec_from_prev if prev_result is not None else None

    if lock_prev and prev_asc_id and prev_asc_id in state.spec.allowed_ascendancies:
        cand_asc_ids: tuple[str, ...] = (prev_asc_id,)
    else:
        cand_asc_ids = state.spec.allowed_ascendancies

    best_st: sim.BuildState | None = None
    best_res: sim.SimResult | None = None
    max_subtrees_per_asc = 8 if config.mode == "fast" else None
    masteries = _manifold_weapon_masteries()

    for asc_id in cand_asc_ids:
        all_subtrees = _ascendancy_subtrees(asc_id, state.stage.asc_pts)
        if lock_prev and prev_asc_nodes and asc_id == prev_asc_id:
            filtered = [st_n for st_n in all_subtrees if prev_asc_nodes.issubset(set(st_n))]
            if filtered:
                all_subtrees = filtered
        elif max_respec is not None and prev_asc_nodes:
            # Filter subtrees that alone already exceed total respec budget
            filtered = []
            for st_n in all_subtrees:
                if prev_asc_id and asc_id != prev_asc_id:
                    asc_cost = len(prev_asc_nodes)
                else:
                    asc_cost = len(prev_asc_nodes - set(st_n))
                if asc_cost <= max_respec:
                    filtered.append(st_n)
            if filtered:
                all_subtrees = filtered

        subtrees = all_subtrees[:max_subtrees_per_asc] if max_subtrees_per_asc is not None else all_subtrees
        for anode_tup in subtrees:
            if deadline is not None and best_st is not None and time.perf_counter() >= deadline:
                break
            cand = copy.copy(state)
            cand.ascendancy_id = asc_id
            cand.asc_nodes = anode_tup
            choices: dict[str, Any] = {}
            if sim.NODE_THREADS_OF_CHAOS in anode_tup:
                choices["threads_of_chaos_element"] = "cold"
            if sim.NODE_MANIFOLD_MASTER in anode_tup and masteries:
                default_m = sim.NODE_MASTERY_CONVICTION if sim.NODE_MASTERY_CONVICTION in masteries else masteries[0]
                choices["ws1_mastery"] = default_m
                choices["ws2_mastery"] = default_m
                choices["ws3_mastery"] = "32805" if "32805" in masteries else default_m
            cand.asc_choices = choices
            cand.skills = tuple(
                eq
                for eq in state.skills
                if cat.load_skill_spec(eq.name).ascendancy_owner in (None, asc_id)
                and (
                    cat.load_skill_spec(eq.name).ascendancy_owner is None
                    or eq.name in _asc_node_granted_skills(anode_tup)
                )
            )
            cand.travel_map = _plan_travel_map_for_state(
                cand,
                lock_prev_travel=lock_prev,
                prev_travel_map=prev_result.state.travel_map if prev_result is not None else state.travel_map,
                attr_safety_margin=config.attr_safety_margin,
            )
            res = sim.evaluate_build_state(cand)
            if best_res is None or _is_strictly_better(res, best_res):
                best_st, best_res = cand, res

    if best_st is None or best_res is None:
        return state, sim.evaluate_build_state(state)

    # If Manifold Master won, search Weapon Masteries for WS1, WS2, and WS3 independently!
    if sim.NODE_MANIFOLD_MASTER in best_st.asc_nodes and masteries:
        has_empower = any(eq.enabled and cat.load_skill_spec(eq.name).is_warcry for eq in best_st.skills)
        ws_keys = (
            ("ws1_mastery", "ws2_mastery", "ws3_mastery") if config.mode == "full" else ("ws1_mastery", "ws2_mastery")
        )
        for ws_key in ws_keys:
            if deadline is not None and time.perf_counter() >= deadline:
                break
            for m_nid in masteries:
                if m_nid == sim.NODE_MASTERY_MALICE and not has_empower:
                    continue
                if best_st.asc_choices.get(ws_key) == m_nid:
                    continue
                cand = copy.copy(best_st)
                cand.asc_choices = {**best_st.asc_choices, ws_key: m_nid}
                res = sim.evaluate_build_state(cand)
                if _is_strictly_better(res, best_res):
                    best_st, best_res = cand, res

    return best_st, best_res


def _optimize_active_skills(
    state: sim.BuildState,
    config: OptimizerConfig,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Discover optimal Boss/Clear primary attacks, synergies, and 0-Spirit utility skills."""
    eligible = _eligible_stage_skills(state.spec, state.stage, state.ascendancy_id, state.asc_nodes)
    atk_cands = [
        sk
        for sk in eligible
        if sk.is_attack
        and not sk.is_persistent
        and not sk.is_herald
        and not sk.is_warcry
        and not sk.is_mark
        and not sk.is_banner
        and sk.glory_cost <= 0.0
        and not sk.special_flags.get("is_reactive_block")
        and sk.cooldown_s <= 0.0
        and sk.name != "Engage"
        and (
            not sk.special_flags.get("requires_dual_wield")
            or (state.spec.dual_wield_allowed and state.items.get("Offhand1") is not None)
        )
    ]
    if not atk_cands:
        # Fallback for weapon classes whose PoE2DB dumps only contain spell gems (e.g. custom Bow spec)
        atk_cands = [
            sk
            for sk in eligible
            if sk.is_spell
            and not sk.is_persistent
            and not sk.is_herald
            and not sk.is_warcry
            and not sk.is_mark
            and not sk.is_banner
            and sk.glory_cost <= 0.0
        ]
    if not atk_cands:
        return state, sim.evaluate_build_state(state)

    # Preserve existing persistent / spirit skills while testing active attack choices
    keep_spirit = tuple(
        eq
        for eq in state.skills
        if cat.load_skill_spec(eq.name).is_persistent or cat.load_skill_spec(eq.name).reservation_spirit > 0
    )
    q_default = 0 if state.stage.is_campaign else 20

    def _make_eq(sk: cat.SkillSpec, *, role: sim.SkillRole, ws: frozenset[int]) -> sim.EquippedSkill:
        lv = _max_gem_lv_for_stage(sk.name, state.stage.char_lv)
        return sim.EquippedSkill(
            name=sk.name,
            supports=(),
            gem_lv=lv,
            quality=q_default,
            weapon_sets=ws,
            role=role,
            enabled=True,
            is_ascendancy_granted=(sk.ascendancy_owner is not None),
        )

    # 1. Score every candidate as single-skill primary (boss + clear) to rank top Boss & top Clear candidates
    boss_ranked: list[tuple[float, int, cat.SkillSpec]] = []
    clear_ranked: list[tuple[float, int, cat.SkillSpec]] = []
    best_st = state
    best_res = sim.evaluate_build_state(state)

    for sk in atk_cands:
        cand = copy.copy(state)
        cand.skills = (_make_eq(sk, role="boss", ws=frozenset({1, 2})), *keep_spirit)
        res = sim.evaluate_build_state(cand)
        boss_ranked.append((res.boss.dps, 1 if res.boss.mana_ok else 0, sk))
        clear_ranked.append((res.clear.dps + 0.5 * res.expedition.dps, 1 if res.clear.mana_ok else 0, sk))
        if _is_strictly_better(res, best_res):
            best_st, best_res = cand, res

    boss_ranked.sort(key=lambda x: (x[1], x[0]), reverse=True)
    clear_ranked.sort(key=lambda x: (x[1], x[0]), reverse=True)
    top_k = 2 if config.mode == "fast" else 5
    top_boss = [sk for _, _, sk in boss_ranked[:top_k]]
    top_clear = [sk for _, _, sk in clear_ranked[:top_k]]

    # 2. Test distinct Boss (WS2) + Clear (WS1) pairings AND Impale/Combo feeder+payoff pairs!
    for b_sk in top_boss:
        for c_sk in top_clear:
            if b_sk.name == c_sk.name:
                continue
            cand = copy.copy(state)
            # Keep both usable across sets when synergies (Impale extraction / Combo generation) benefit WS2
            cand.skills = (
                _make_eq(b_sk, role="boss", ws=frozenset({2})),
                _make_eq(c_sk, role="clear", ws=frozenset({1, 2})),
                *keep_spirit,
            )
            res = sim.evaluate_build_state(cand)
            if _is_strictly_better(res, best_res):
                best_st, best_res = cand, res

            # Also test pure WS2 boss + pure WS1 clear (zero button overlap)
            cand_iso = copy.copy(state)
            cand_iso.skills = (
                _make_eq(b_sk, role="boss", ws=frozenset({2})),
                _make_eq(c_sk, role="clear", ws=frozenset({1})),
                *keep_spirit,
            )
            res_iso = sim.evaluate_build_state(cand_iso)
            if _is_strictly_better(res_iso, best_res):
                best_st, best_res = cand_iso, res_iso

    # 3. Greedily test 0-Spirit utility / Warcry / Mark / Glory payoff skills (keep ONLY if strictly improves!)
    util_cands = [
        sk
        for sk in eligible
        if sk.name in _UTILITY_SKILL_NAMES
        and sk.reservation_spirit == 0
        and sk.name not in {eq.name for eq in best_st.skills}
    ]
    for usk in util_cands:
        if usk.name == "Engage" and "Offhand3" not in best_st.items:
            continue
        role: sim.SkillRole = (
            "warcry" if usk.is_warcry else ("mark" if usk.is_mark else ("banner" if usk.is_banner else "utility"))
        )
        ws_use = frozenset({3}) if usk.name == "Engage" else frozenset({2})
        cand = copy.copy(best_st)
        cand.skills = (*best_st.skills, _make_eq(usk, role=role, ws=ws_use))
        res = sim.evaluate_build_state(cand)
        if _is_strictly_better(res, best_res, tol=1e-4):
            best_st, best_res = cand, res

    # 4. Enforce skill gem slot cap via `core.skill_search.prune_skill_bar_by_value`
    if best_res.skill_slots_used > best_res.skill_slots_max:
        primary_names = {eq.name for eq in best_st.skills if eq.role in ("boss", "clear") and eq.enabled}
        eq_by_name = {eq.name: eq for eq in best_st.skills}
        all_names = [eq.name for eq in best_st.skills]

        def _eval_subset(names: list[str]) -> tuple[float, dict[str, Any]] | None:
            trial = copy.copy(best_st)
            trial.skills = tuple(eq_by_name[n] for n in names if n in eq_by_name)
            r = sim.evaluate_build_state(trial)
            return (r.objective - 10.0 * len(r.violations), {"res": r, "state": trial})

        _, _, meta = sks.prune_skill_bar_by_value(
            all_names,
            _eval_subset,
            max_slots=best_res.skill_slots_max,
            locked_skills=primary_names,
        )
        best_st = meta["state"]
        best_res = meta["res"]

    return best_st, best_res


def _optimize_spirit_and_persistent_supports(
    state: sim.BuildState,
    config: OptimizerConfig,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Search additive Spirit skills, paired 30<->30 & 60<->30+30 Spirit swaps, AND persistent Spirit supports."""
    eligible = _eligible_stage_skills(state.spec, state.stage, state.ascendancy_id, state.asc_nodes)
    spirit_pool = [
        sk
        for sk in eligible
        if (sk.reservation_spirit > 0 or (sk.is_persistent and sk.ascendancy_owner is not None))
        and sk.name not in ("Cast on Critical", "Cast on Elemental Ailment", "Blasphemy", "Reaper's Invocation")
    ]
    if not spirit_pool:
        return state, sim.evaluate_build_state(state)

    q_default = 0 if state.stage.is_campaign else 20
    non_spirit = tuple(
        eq
        for eq in state.skills
        if not (cat.load_skill_spec(eq.name).is_persistent or cat.load_skill_spec(eq.name).reservation_spirit > 0)
    )

    def _mk_spirit(sk: cat.SkillSpec, sups: tuple[str, ...] = ()) -> sim.EquippedSkill:
        role: sim.SkillRole = "herald" if sk.is_herald else ("banner" if sk.is_banner else "spirit")
        return sim.EquippedSkill(
            name=sk.name,
            supports=sups,
            gem_lv=_max_gem_lv_for_stage(sk.name, state.stage.char_lv),
            quality=q_default,
            weapon_sets=frozenset({1, 2}),
            role=role,
            enabled=True,
            is_ascendancy_granted=(sk.ascendancy_owner is not None),
        )

    def _eval_spirit_set(sp_list: Sequence[sim.EquippedSkill]) -> tuple[sim.BuildState, sim.SimResult]:
        cand = copy.copy(state)
        cand.skills = (*non_spirit, *sp_list)
        return cand, sim.evaluate_build_state(cand)

    cur_spirit: list[sim.EquippedSkill] = [
        eq
        for eq in state.skills
        if cat.load_skill_spec(eq.name).is_persistent or cat.load_skill_spec(eq.name).reservation_spirit > 0
    ]
    best_st, best_res = _eval_spirit_set(cur_spirit)

    # Step 0: Repair any Spirit over-reservation (e.g. if gear/amulet swap reduced Spirit cap!)
    while cur_spirit and not (best_res.spirit_ledger.is_legal and best_res.spirit_ws2.is_legal):
        # First strip a persistent Spirit support if any is attached
        stripped = False
        for idx, eq in enumerate(cur_spirit):
            ps_sups = [s for s in eq.supports if s in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS]
            if ps_sups:
                drop_s = ps_sups[-1]
                cur_spirit[idx] = sim.EquippedSkill(
                    name=eq.name,
                    supports=tuple(s for s in eq.supports if s != drop_s),
                    gem_lv=eq.gem_lv,
                    quality=eq.quality,
                    weapon_sets=eq.weapon_sets,
                    role=eq.role,
                    enabled=eq.enabled,
                    is_ascendancy_granted=eq.is_ascendancy_granted,
                )
                stripped = True
                break
        if not stripped:
            # Drop whichever single Spirit skill leaves the highest objective
            best_drop: tuple[list[sim.EquippedSkill], sim.BuildState, sim.SimResult] | None = None
            for idx in range(len(cur_spirit)):
                trial = [x for k, x in enumerate(cur_spirit) if k != idx]
                c_st, c_res = _eval_spirit_set(trial)
                if best_drop is None or _is_strictly_better(c_res, best_drop[2], tol=0.0):
                    best_drop = (trial, c_st, c_res)
            if best_drop is None:
                break
            cur_spirit, best_st, best_res = best_drop
        else:
            best_st, best_res = _eval_spirit_set(cur_spirit)

    # Step A: Additive Spirit skill search (within Spirit capacity and skill slot cap!)
    # In fast mode, rank & skip Spirit skills that yielded no improvement on round 1.
    step_a_gains: dict[str, float] = {}
    rejected_fast: set[str] = set()
    for add_round in range(5):
        used_names = {eq.name for eq in cur_spirit}
        rem_spirit = min(best_res.spirit_ledger.unreserved_spirit, best_res.spirit_ws2.unreserved_spirit)
        best_add: tuple[sim.EquippedSkill, sim.BuildState, sim.SimResult] | None = None
        for sk in spirit_pool:
            if sk.name in used_names or sk.name in rejected_fast:
                continue
            if sk.reservation_spirit > rem_spirit + 1e-6:
                continue
            cand_list = [*cur_spirit, _mk_spirit(sk)]
            c_st, c_res = _eval_spirit_set(cand_list)
            if c_res.skill_slots_used > c_res.skill_slots_max:
                continue
            if not (c_res.spirit_ledger.is_legal and c_res.spirit_ws2.is_legal):
                continue
            gain = c_res.objective - best_res.objective
            if sk.name not in step_a_gains or gain > step_a_gains[sk.name]:
                step_a_gains[sk.name] = gain
            if _is_strictly_better(c_res, best_res, tol=1e-5):
                if best_add is None or _is_strictly_better(c_res, best_add[2], tol=0.0):
                    best_add = (_mk_spirit(sk), c_st, c_res)
            elif config.mode == "fast" and add_round == 0 and gain <= 1e-5:
                rejected_fast.add(sk.name)
        if best_add is None:
            break
        cur_spirit.append(best_add[0])
        best_st, best_res = best_add[1], best_add[2]

    # Step B: Paired 30<->30 and 60<->30+30 Spirit swaps!
    # In fast mode, focus paired swaps on top-ranked Spirit candidates from Step A.
    if config.mode == "full":
        swap_pool = spirit_pool
    else:
        swap_pool = sorted(spirit_pool, key=lambda sk: step_a_gains.get(sk.name, -1e9), reverse=True)[:6]
    cands_30 = [sk for sk in swap_pool if sk.reservation_spirit == 30]
    cands_60 = [sk for sk in swap_pool if sk.reservation_spirit == 60]
    improved_swap = True
    swap_passes = 0
    while improved_swap and swap_passes < (1 if config.mode == "fast" else 4):
        improved_swap = False
        swap_passes += 1
        cur_names = {eq.name for eq in cur_spirit}

        # B1: 30 <-> 30 (and general 1-for-1 Spirit swaps)
        for idx, eq in enumerate(list(cur_spirit)):
            eq_sp = cat.load_skill_spec(eq.name).reservation_spirit
            if eq_sp <= 0:
                continue
            for alt in swap_pool:
                if alt.name in cur_names:
                    continue
                if alt.reservation_spirit > eq_sp + min(
                    best_res.spirit_ledger.unreserved_spirit, best_res.spirit_ws2.unreserved_spirit
                ):
                    continue
                trial = list(cur_spirit)
                trial[idx] = _mk_spirit(alt)
                c_st, c_res = _eval_spirit_set(trial)
                if not (c_res.spirit_ledger.is_legal and c_res.spirit_ws2.is_legal):
                    continue
                if _is_strictly_better(c_res, best_res, tol=1e-5):
                    cur_spirit = trial
                    best_st, best_res = c_st, c_res
                    cur_names = {x.name for x in cur_spirit}
                    improved_swap = True
                    break

        # B2: 60 -> 30 + 30 swaps
        for idx, eq in enumerate(list(cur_spirit)):
            if cat.load_skill_spec(eq.name).reservation_spirit != 60:
                continue
            avail_30 = [sk for sk in cands_30 if sk.name not in cur_names]
            for i in range(len(avail_30)):
                for j in range(i + 1, len(avail_30)):
                    trial = [x for k, x in enumerate(cur_spirit) if k != idx] + [
                        _mk_spirit(avail_30[i]),
                        _mk_spirit(avail_30[j]),
                    ]
                    c_st, c_res = _eval_spirit_set(trial)
                    if c_res.skill_slots_used > c_res.skill_slots_max:
                        continue
                    if not (c_res.spirit_ledger.is_legal and c_res.spirit_ws2.is_legal):
                        continue
                    if _is_strictly_better(c_res, best_res, tol=1e-5):
                        cur_spirit = trial
                        best_st, best_res = c_st, c_res
                        cur_names = {x.name for x in cur_spirit}
                        improved_swap = True
                        break
                if improved_swap:
                    break

        # B3: 30 + 30 -> 60 swaps
        idx_30s = [i for i, eq in enumerate(cur_spirit) if cat.load_skill_spec(eq.name).reservation_spirit == 30]
        if len(idx_30s) >= 2 and cands_60:
            for a_i in range(len(idx_30s)):
                for b_i in range(a_i + 1, len(idx_30s)):
                    ia, ib = idx_30s[a_i], idx_30s[b_i]
                    for alt60 in cands_60:
                        if alt60.name in cur_names:
                            continue
                        trial = [x for k, x in enumerate(cur_spirit) if k not in (ia, ib)] + [_mk_spirit(alt60)]
                        c_st, c_res = _eval_spirit_set(trial)
                        if not (c_res.spirit_ledger.is_legal and c_res.spirit_ws2.is_legal):
                            continue
                        if _is_strictly_better(c_res, best_res, tol=1e-5):
                            cur_spirit = trial
                            best_st, best_res = c_st, c_res
                            cur_names = {x.name for x in cur_spirit}
                            improved_swap = True
                            break
                    if improved_swap:
                        break
                if improved_swap:
                    break

    # Step C: Attach persistent Spirit supports (`Clarity/Vitality/Cannibalism/Herbalism/Precision I/II`)
    # using any leftover Spirit so ZERO beneficial Spirit goes wasted!
    max_sups = max(0, state.stage.max_links - 1)
    if cur_spirit and max_sups > 0:
        for _ in range(4):
            rem_sp = min(best_res.spirit_ledger.unreserved_spirit, best_res.spirit_ws2.unreserved_spirit)
            if rem_sp < 10.0 - 1e-6:
                break
            used_ps = {sn for eq in cur_spirit for sn in eq.supports if sn in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS}
            best_ps_move: tuple[list[sim.EquippedSkill], sim.BuildState, sim.SimResult] | None = None
            for host_idx, host_eq in enumerate(cur_spirit):
                if len(host_eq.supports) >= max_sups:
                    continue
                if not cat.load_skill_spec(host_eq.name).is_persistent:
                    continue
                legal_ps = sks.datamined_legal_supports(
                    host_eq.name,
                    char_lv=state.stage.char_lv,
                    max_support_tier=state.stage.max_support_tier,
                    allow_lineage=state.stage.allow_lineage,
                    candidate_pool=PERSISTENT_SPIRIT_SUPPORTS,
                    other_skills_supports=[eq.supports for eq in best_st.skills if eq.name != host_eq.name],
                )
                for ps_name in legal_ps:
                    if ps_name in host_eq.supports or ps_name in used_ps:
                        continue
                    cost = float(mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS[ps_name]["spirit"])
                    if cost > rem_sp + 1e-6:
                        continue
                    trial = list(cur_spirit)
                    trial[host_idx] = sim.EquippedSkill(
                        name=host_eq.name,
                        supports=(*host_eq.supports, ps_name),
                        gem_lv=host_eq.gem_lv,
                        quality=host_eq.quality,
                        weapon_sets=host_eq.weapon_sets,
                        role=host_eq.role,
                        enabled=host_eq.enabled,
                        is_ascendancy_granted=host_eq.is_ascendancy_granted,
                    )
                    c_st, c_res = _eval_spirit_set(trial)
                    if not (c_res.spirit_ledger.is_legal and c_res.spirit_ws2.is_legal):
                        continue
                    # Accept if strictly better OR improves mana_regen/life_regen/life_on_kill/accuracy at zero cost
                    better = _is_strictly_better(c_res, best_res, tol=1e-7)
                    if (
                        not better
                        and c_res.legal == best_res.legal
                        and len(c_res.violations) == len(best_res.violations)
                        and (
                            c_res.ws1_stats.mana_regen_s > best_res.ws1_stats.mana_regen_s + 0.1
                            or c_res.ws1_stats.life_regen_s > best_res.ws1_stats.life_regen_s + 0.1
                            or c_res.ws1_stats.life_on_kill_pct > best_res.ws1_stats.life_on_kill_pct + 0.1
                            or c_res.ws1_stats.accuracy > best_res.ws1_stats.accuracy + 1.0
                        )
                        and c_res.objective >= best_res.objective - 1e-6
                    ):
                        better = True
                    if better and (best_ps_move is None or _is_strictly_better(c_res, best_ps_move[2], tol=0.0)):
                        best_ps_move = (trial, c_st, c_res)
            if best_ps_move is None:
                break
            cur_spirit, best_st, best_res = best_ps_move

    return best_st, best_res


def _optimize_gear_beam(
    state: sim.BuildState,
    config: OptimizerConfig,
    *,
    prev_travel_map: Mapping[str, str] | None = None,
    deadline: float | None = None,
    return_pool: bool = False,
) -> (
    tuple[sim.BuildState, sim.SimResult, str]
    | tuple[sim.BuildState, sim.SimResult, str, list[tuple[sim.BuildState, sim.SimResult, str]]]
):
    """Search weapons, armour archetypes, uniques (incl. Weapon1/Ring2/Charm1/WS3 Offhand3), runes & jewellery."""
    stage = state.stage
    spec = state.spec
    max_eq_lv = min(stage.ilvl_cap, stage.char_lv)
    weap_bases = cat.legal_weapon_bases(spec.allowed_weapon_classes, max_eq_lv)
    if not weap_bases:
        base_res = sim.evaluate_build_state(state)
        if return_pool:
            return (
                state,
                base_res,
                spec.default_armour_archetypes[0],
                [(state, base_res, spec.default_armour_archetypes[0])],
            )
        return state, base_res, spec.default_armour_archetypes[0]

    # Candidate weapon modes: top legal bases (1H, DW if allowed, 2H)
    weap_modes: list[tuple[str, bool]] = []
    seen_wm: set[tuple[str, bool]] = set()
    for wb in weap_bases[: (2 if config.mode == "fast" else 4)]:
        is_2h = wb.item_class in _TWO_HAND_CLASSES
        if (wb.base_name, False) not in seen_wm:
            weap_modes.append((wb.base_name, False))
            seen_wm.add((wb.base_name, False))
        if spec.dual_wield_allowed and not is_2h and (wb.base_name, True) not in seen_wm:
            weap_modes.append((wb.base_name, True))
            seen_wm.add((wb.base_name, True))

    # Discover armour archetype purely by score (NEVER hardcoded per build!)
    if config.mode == "fast":
        arch_cands = list(dict.fromkeys([*spec.default_armour_archetypes[:2], "ar", "ev_es"]))[:3]
    else:
        arch_cands = list(ALL_ARMOUR_ARCHETYPES)

    # Legal unique options per slot (empty on Campaign, budget-capped on Early/Mid/Late)
    # Includes Weapon1, BodyArmour1, Amulet1, Belt1, Ring1, Ring2, ManaFlask1, Charm1!
    unique_slots = (
        ("Weapon1", "BodyArmour1", "Amulet1", "Belt1", "Ring1", "Ring2", "ManaFlask1", "Charm1")
        if config.mode == "full"
        else ("Weapon1", "BodyArmour1", "Amulet1", "Belt1", "Ring1", "Ring2", "Charm1")
    )
    slot_domains: dict[str, list[Any]] = {
        "archetype": arch_cands,
        "weapon_mode": weap_modes,
    }
    if not stage.is_campaign:
        for sl in unique_slots:
            uniqs = [u.name for u in cat.legal_uniques_for_stage(sl, stage, spec)]
            if uniqs:
                slot_domains[f"u_{sl}"] = [None, *uniqs[: (2 if config.mode == "fast" else 4)]]
        # Search runes/soul core profiles rather than hardcoding per tier
        if stage.tier in ("early", "mid"):
            slot_domains["rune_profile"] = ["balanced", "res_focus", "life_focus"]
        elif stage.tier == "late":
            slot_domains["rune_profile"] = ["balanced", "life_focus", "chaos_focus"]
        else:
            slot_domains["rune_profile"] = ["balanced", "life_focus"]
    # WS3 buckler/shield search when Manifold Master is active so Engage is genuinely searchable!
    has_mm = sim.NODE_MANIFOLD_MASTER in {str(n) for n in state.asc_nodes}
    if has_mm:
        ws3_opts: list[Any] = [None, "rare_buckler"]
        if not stage.is_campaign and any(
            u.name == "Greentusk" for u in cat.legal_uniques_for_stage("Offhand3", stage, spec)
        ):
            ws3_opts.append("Greentusk")
        slot_domains["ws3_offhand"] = ws3_opts

    # Jewellery base choices (helps Campaign/Early/Mid attributes via Amber/Stellar implicits!)
    legal_ams = _legal_jewellery_bases("Amulets", max_eq_lv)
    if legal_ams:
        slot_domains["amulet_base"] = legal_ams[: (3 if config.mode == "fast" else 6)]

    def _build_from_cfg(cfg_dict: Mapping[str, Any]) -> tuple[sim.BuildState, sim.SimResult]:
        arch = str(cfg_dict["archetype"])
        w_base, dw = cfg_dict["weapon_mode"]
        u_ov = {sl: str(cfg_dict[f"u_{sl}"]) for sl in unique_slots if cfg_dict.get(f"u_{sl}") is not None}
        # Never equip duplicate Original Sin rings (100% Ele->Chaos conversion does not stack; 2nd ring is pure waste!)
        if u_ov.get("Ring1") == "Original Sin" and u_ov.get("Ring2") == "Original Sin":
            u_ov.pop("Ring2", None)
        cand = copy.copy(state)
        cand.items = _assemble_stage_items(
            spec,
            stage,
            archetype=arch,
            weapon_base=str(w_base),
            dual_wield=bool(dw),
            unique_overrides=u_ov,
            amulet_base=cfg_dict.get("amulet_base"),
            anoint_node=state.anoint_node,
            anoint_name=state.items.get("Amulet1").anoint_name if "Amulet1" in state.items else None,
            rune_profile=str(cfg_dict.get("rune_profile") or "balanced"),
            ws3_offhand=cfg_dict.get("ws3_offhand"),
        )
        if stage.require_ele_res_cap:
            cand = _repair_late_resistances(cand, arch)
        cand.travel_map = _plan_travel_map_for_state(
            cand,
            prev_travel_map=prev_travel_map,
            lock_prev_travel=(stage.max_respec_from_prev == 0),
            max_travel_flips=(
                stage.max_respec_from_prev
                if (stage.max_respec_from_prev is not None and stage.max_respec_from_prev > 0)
                else None
            ),
            attr_safety_margin=config.attr_safety_margin,
        )
        res_cand = sim.evaluate_build_state(cand)
        # On Campaign/Early/Mid, if a higher-tier weapon/armour slightly squeezes gem attributes, minimally step down
        # ONLY the offending gem level(s) so stage-appropriate weapon upgrades aren't rejected by a single skill level!
        if stage.tier in rp.GENERIC_ONLY_RARE_TIERS and any("attributes (" in v for v in res_cand.violations):
            cur_s = min(res_cand.ws1_stats.strength, res_cand.ws2_stats.strength)
            cur_d = min(res_cand.ws1_stats.dexterity, res_cand.ws2_stats.dexterity)
            cur_i = min(res_cand.ws1_stats.intelligence, res_cand.ws2_stats.intelligence)
            cand_fit = _fit_gem_levels_to_attrs(cand, cur_s=cur_s, cur_d=cur_d, cur_i=cur_i, margin=0)
            if cand_fit is not cand:
                res_fit = sim.evaluate_build_state(cand_fit)
                if len(res_fit.violations) < len(res_cand.violations):
                    return cand_fit, res_fit
        return cand, res_cand

    def _eval_batch(cfgs: list[dict[str, Any]]) -> list[gs.EvaluatedState | None]:
        out: list[gs.EvaluatedState | None] = []
        for idx_c, cfg_d in enumerate(cfgs):
            if deadline is not None and idx_c > 0 and time.perf_counter() >= deadline:
                out.append(None)
                continue
            st_c, res_c = _build_from_cfg(cfg_d)
            out.append(
                gs.EvaluatedState(
                    state=cfg_d,
                    objective=res_c.objective - (0.0 if res_c.legal else 5.0 * len(res_c.violations)),
                    hard_ok=res_c.legal,
                    boss_dps=res_c.boss.dps,
                    clear_dps=res_c.clear.dps,
                    expedition_clear_dps=res_c.expedition.dps,
                    has_survival_headroom=(stage.min_pob_ehp <= 0.0 or res_c.pob_ehp_est >= stage.min_pob_ehp * 1.05),
                    diverse_bucket=(cfg_d["archetype"], cfg_d["weapon_mode"]),
                    meta={"build_state": st_c, "sim_res": res_c},
                )
            )
        return out

    init_seed: dict[str, Any] = {
        "archetype": arch_cands[0],
        "weapon_mode": weap_modes[0],
        "amulet_base": slot_domains["amulet_base"][0] if "amulet_base" in slot_domains else None,
    }
    if "rune_profile" in slot_domains:
        init_seed["rune_profile"] = slot_domains["rune_profile"][0]
    if "ws3_offhand" in slot_domains:
        init_seed["ws3_offhand"] = None
    for sl in unique_slots:
        if f"u_{sl}" in slot_domains:
            init_seed[f"u_{sl}"] = None

    seeds = [init_seed]
    for arch in arch_cands[1 : (3 if config.mode == "fast" else len(arch_cands))]:
        seeds.append({**init_seed, "archetype": arch})

    coupled = (
        [("archetype", "u_BodyArmour1"), ("u_BodyArmour1", "u_Belt1"), ("u_Ring1", "u_Ring2")]
        if (not stage.is_campaign and config.mode == "full")
        else []
    )
    beam_cfg = gs.GearBeamConfig(
        max_rounds=config.beam_rounds,
        top_overall_seeds=1 if config.mode == "fast" else 4,
        top_per_axis_seeds=1 if config.mode == "fast" else 2,
        top_fun_seeds=1,
        top_near_fun_seeds=0 if config.mode == "fast" else 1,
        top_headroom_seeds=0 if config.mode == "fast" else 2,
        top_diverse_buckets=2 if config.mode == "fast" else 6,
        max_coupled_per_pair=4 if config.mode == "fast" else 16,
    )
    beam_res = gs.search_orthogonal_beam(
        seeds,
        slot_domains,
        _eval_batch,
        coupled_pairs=coupled,
        config=beam_cfg,
    )
    winner = beam_res.best_overall or (
        max(beam_res.all_evaluated, key=lambda e: e.objective) if beam_res.all_evaluated else None
    )
    if winner is None:
        base_res = sim.evaluate_build_state(state)
        if return_pool:
            return state, base_res, arch_cands[0], [(state, base_res, arch_cands[0])]
        return state, base_res, arch_cands[0]
    if return_pool:
        pool_out = [
            (e.meta["build_state"], e.meta["sim_res"], str(e.state["archetype"]))
            for e in sorted(
                beam_res.all_evaluated,
                key=lambda x: (x.hard_ok, x.meta["sim_res"].pob_ehp_est, x.objective),
                reverse=True,
            )[:12]
        ]
        return winner.meta["build_state"], winner.meta["sim_res"], str(winner.state["archetype"]), pool_out
    return winner.meta["build_state"], winner.meta["sim_res"], str(winner.state["archetype"])


def _optimize_jewels(
    state: sim.BuildState,
    config: OptimizerConfig,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Optimize stage-legal jewels for every allocated regular jewel socket strictly respecting ``core.roll_policy``."""
    stage = state.stage
    geom = je.get_default_geometry()
    alloc_all = (
        {str(n) for n in state.shared_nodes} | {str(n) for n in state.ws1_nodes} | {str(n) for n in state.ws2_nodes}
    )
    sockets = sorted(
        (nid for nid in alloc_all if nid in geom.regular_jewel_sockets),
        key=lambda s: int(s) if s.isdigit() else 10**9,
    )
    if not sockets or (stage.act_num == 1):
        st0 = copy.copy(state)
        st0.jewels = {}
        return st0, sim.evaluate_build_state(st0)

    tier_key = f"act{stage.act_num}" if stage.act_num is not None else stage.tier
    if stage.is_campaign:
        max_mods = rp.CAMPAIGN_JEWEL_MAX_MODS  # 1
        roll_q = 0.50
    elif stage.tier == "early":
        max_mods = rp.EARLY_JEWEL_MAX_MODS  # 2
        roll_q = 0.50
    elif stage.tier == "mid":
        max_mods = 3
        roll_q = 0.55
    elif stage.tier == "late":
        max_mods = 3
        roll_q = 0.65
    else:
        max_mods = 3
        roll_q = 0.75

    pool = je.load_standard_rare_jewel_pool()
    cur_st = copy.copy(state)
    cur_st.jewels = {}
    cur_res = sim.evaluate_build_state(cur_st)

    for sid in sockets:
        # Build 1 legal candidate StandardRareJewel per base_type (`Ruby`, `Emerald`, `Sapphire`)
        best_j: je.Jewel | None = None
        best_j_res = cur_res
        for base_t in ("Ruby", "Emerald", "Sapphire"):
            bmap = pool.get(base_t, {})
            if not bmap:
                continue
            # Rank single mods by marginal sim gain
            scored_mods: list[tuple[float, str, je.RareJewelMod]] = []
            # Pick a focused set of legal mods from PoE2DB pool (prefixes & suffixes)
            sample_keys = [
                k
                for k, sp_m in bmap.items()
                if any(
                    tok in k
                    for tok in (
                        "life",
                        "es",
                        "evasion",
                        "armour",
                        "crit",
                        "attack",
                        "speed",
                        "phys",
                        "melee",
                        "ele",
                        "dagger",
                        "sword",
                        "aoe",
                        "mana",
                    )
                )
            ][: (8 if config.mode == "fast" else 16)]
            for mk in sample_keys:
                sp_m = bmap[mk]
                val = round(sp_m.min_val + (sp_m.max_val - sp_m.min_val) * roll_q, 2)
                if sp_m.max_val - sp_m.min_val >= 2.0:
                    val = float(int(val))
                mod = je.RareJewelMod(stat_key=mk, value=val, affix_type=sp_m.affix_type, roll_quality=roll_q)
                jw = je.StandardRareJewel(base_type=base_t, socket_nid=sid, mods=(mod,))
                if rp.validate_jewel_roll_realism(jw, tier_key):
                    continue
                trial = copy.copy(cur_st)
                trial.jewels = {**cur_st.jewels, sid: jw}
                r = sim.evaluate_build_state(trial)
                scored_mods.append((r.objective - (0.0 if r.legal else 5.0 * len(r.violations)), mk, mod))
            scored_mods.sort(key=lambda x: -x[0])
            chosen_mods: list[je.RareJewelMod] = []
            p_c = s_c = 0
            for _, _, m_cand in scored_mods:
                if len(chosen_mods) >= max_mods:
                    break
                if m_cand.affix_type == "prefix" and p_c >= 2:
                    continue
                if m_cand.affix_type == "suffix" and s_c >= 2:
                    continue
                chosen_mods.append(m_cand)
                if m_cand.affix_type == "prefix":
                    p_c += 1
                else:
                    s_c += 1
            if not chosen_mods:
                continue
            jw_full = je.StandardRareJewel(base_type=base_t, socket_nid=sid, mods=tuple(chosen_mods))
            if rp.validate_jewel_roll_realism(jw_full, tier_key):
                continue
            trial = copy.copy(cur_st)
            trial.jewels = {**cur_st.jewels, sid: jw_full}
            r = sim.evaluate_build_state(trial)
            if best_j is None or _is_strictly_better(r, best_j_res, tol=0.0):
                best_j = jw_full
                best_j_res = r
        if best_j is not None:
            cur_st = copy.copy(cur_st)
            cur_st.jewels = {**cur_st.jewels, sid: best_j}
            cur_res = best_j_res

    return cur_st, cur_res


def _optimize_anoint(
    state: sim.BuildState,
    config: OptimizerConfig,
    node_stats: Mapping[str, Mapping[str, float]],
) -> tuple[sim.BuildState, sim.SimResult]:
    """Search legal Amulet anoint notables on Late/Chase stages purely by ``evaluate_build_state``."""
    if state.stage.tier not in ("late", "chase") or "Amulet1" not in state.items:
        return state, sim.evaluate_build_state(state)

    geom = je.get_default_geometry()
    alloc = set(state.shared_nodes) | set(state.ws1_nodes) | set(state.ws2_nodes) | set(state.ws3_nodes)
    dead = dead_archetype_node_ids(state.spec, state.skills)

    # Pre-rank unallocated anointable notables by total relevant stat magnitude (both offence & defence!)
    cands: list[tuple[float, str, str]] = []
    for nid, nd in geom.anointable_notables.items():
        sid = str(nid)
        if sid in alloc or sid in dead or sid in scoring.BANNED_PLAYFEEL_KEYSTONES:
            continue
        st_d = node_stats.get(sid)
        if not st_d:
            continue
        mag = sum(abs(v) for k, v in st_d.items() if not k.startswith("downside_"))
        if mag > 0.0:
            cands.append((mag, sid, str(nd.get("name", sid))))
    cands.sort(key=lambda x: -x[0])
    top_n = 12 if config.mode == "fast" else 36

    best_st = state
    best_res = sim.evaluate_build_state(state)
    for _, sid, nname in cands[:top_n]:
        cand = copy.copy(state)
        cand.anoint_node = sid
        am = copy.copy(state.items["Amulet1"])
        am.anoint_node = sid
        am.anoint_name = nname
        cand.items = {**state.items, "Amulet1": am}
        res = sim.evaluate_build_state(cand)
        if _is_strictly_better(res, best_res, tol=1e-6):
            best_st, best_res = cand, res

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

    def _hyg_count(ns: set[str]) -> int:
        h = ta.audit_attribute_node_hygiene(ns, graph.adj, graph.eff_nodes, root=root)
        return len(h.dead_end_attrs) + len(h.redundant_attrs) + len(h.zero_notable_sub_attrs)

    repaired = ets.repair_tree_hygiene(
        list(nodes),
        graph,
        root,
        budget,
        weights,
        required_nodes=req_s,
        forbidden_nodes=forb_s,
        max_sockets=max_sockets,
    )
    cur = {str(n) for n in (repaired if repaired is not None else nodes)} - {str(root)}
    if _hyg_count(cur) == 0 and len(cur) >= budget:
        return sorted(cur, key=lambda s: int(s) if s.isdigit() else 10**9)

    # If locked `req_s` attribute nodes became redundant because newly added non-required node(s) closed a cycle,
    # remove the cycle-closing / stub non-required node(s) and re-grow cleanly up to `budget`!
    for _ in range(max(16, len(cur) - len(req_s) + 4)):
        cur_bad = _hyg_count(cur)
        if cur_bad == 0:
            break
        removable = [
            u
            for u in sorted(cur - req_s, key=lambda s: (weights.get(s, 0.0), int(s) if s.isdigit() else 10**9))
            if prog.verify_connected(cur - {u}, root, graph.adj)
        ]
        if not removable:
            break
        best_u = None
        best_score = (cur_bad, 1e18)
        for u in removable:
            rem = cur - {u}
            nbad = _hyg_count(rem)
            sc_u = (nbad, weights.get(u, 0.0))
            if nbad < cur_bad and sc_u < best_score:
                best_score = sc_u
                best_u = u
        if best_u is None:
            # Drop the lowest-weight removable leaf to break multi-node cycles/stubs cleanly
            best_u = removable[0]
        cur.remove(best_u)

    # Re-grow cleanly up to `budget` ONLY adding nodes that keep hygiene clean (or non-attr nodes!)
    while len(cur) < budget:
        cur_socks = sum(1 for n in cur if graph.eff_nodes.get(n, {}).get("isJewelSocket"))
        frontier = {
            nb
            for u in (cur | {str(root)})
            for nb in graph.adj.get(u, ())
            if nb != str(root)
            and nb not in cur
            and nb not in forb_s
            and (max_sockets is None or not graph.eff_nodes.get(nb, {}).get("isJewelSocket") or cur_socks < max_sockets)
        }
        if not frontier:
            break
        clean_non_attr = [
            n for n in frontier if not ta.is_attribute_node(n, graph.eff_nodes) and _hyg_count(cur | {n}) == 0
        ]
        if clean_non_attr:
            pick = max(clean_non_attr, key=lambda n: (weights.get(n, 0.0), -(int(n) if n.isdigit() else 10**9)))
            cur.add(pick)
            continue
        # Otherwise BFS up to min(8, remaining budget) steps to reach a Notable/Keystone/Socket (or non-attr node)
        # that keeps attribute-node hygiene 100% clean (0 dead_end, 0 redundant, 0 zero_notable)!
        rem_pts = budget - len(cur)
        best_path: tuple[float, tuple[str, ...]] | None = None
        if rem_pts >= 2:
            max_d = min(8, rem_pts)
            q_bfs: deque[tuple[str, tuple[str, ...]]] = deque()
            seen_bfs: set[str] = set(cur) | {str(root)}
            for f_n in sorted(frontier, key=lambda s: int(s) if s.isdigit() else 10**9):
                q_bfs.append((f_n, (f_n,)))
                seen_bfs.add(f_n)
            while q_bfs:
                u_n, path_u = q_bfs.popleft()
                if len(path_u) >= 2 and not ta.is_attribute_node(u_n, graph.eff_nodes):
                    nd_u = graph.eff_nodes.get(u_n, {})
                    is_goal = bool(nd_u.get("isNotable") or nd_u.get("isKeystone") or nd_u.get("isJewelSocket"))
                    if (is_goal or len(path_u) <= 3) and _hyg_count(cur | set(path_u)) == 0:
                        score_p = (sum(weights.get(x, 0.0) for x in path_u) + (5.0 if is_goal else 0.0)) / len(path_u)
                        if best_path is None or score_p > best_path[0]:
                            best_path = (score_p, path_u)
                        if is_goal:
                            continue
                if len(path_u) >= max_d:
                    continue
                for nb in graph.adj.get(u_n, ()):
                    if nb in seen_bfs or nb in forb_s:
                        continue
                    if (
                        max_sockets is not None
                        and graph.eff_nodes.get(nb, {}).get("isJewelSocket")
                        and cur_socks >= max_sockets
                    ):
                        continue
                    seen_bfs.add(nb)
                    q_bfs.append((nb, (*path_u, nb)))
        if best_path is not None:
            cur.update(best_path[1])
            continue
        # If rem_pts == 1 (or tight) and no clean single-step non-attr frontier exists, peel 1 removable leaf
        # so the 2-step BFS can extend cleanly to the exact target budget without stopping 1 point short!
        peel_cands = [
            u
            for u in sorted(cur - req_s, key=lambda s: (weights.get(s, 0.0), int(s) if s.isdigit() else 10**9))
            if prog.verify_connected(cur - {u}, root, graph.adj) and _hyg_count(cur - {u}) == 0
        ]
        if peel_cands and len(cur) > len(req_s):
            cur.remove(peel_cands[0])
            # Mark peeled leaf forbidden for this fill pass to prevent re-adding the exact same stuck leaf
            forb_s = forb_s | {peel_cands[0]}
            continue
        break

    return sorted(cur, key=lambda s: int(s) if s.isdigit() else 10**9)


def _optimize_passive_tree(
    state: sim.BuildState,
    config: OptimizerConfig,
    *,
    prev_result: UnifiedStageResult | None = None,
    deadline: float | None = None,
) -> tuple[sim.BuildState, sim.SimResult, tg.TreeGraph, dict[str, dict[str, float]]]:
    """Optimize passive tree + travel attributes + WS split using ``core.exact_tree_solver`` & ``core.progression``."""
    spec = state.spec
    stage = state.stage
    graph, node_stats = _preparsed_tree_node_stats(
        spec.class_name,
        state.ascendancy_id,
        spec.tree_root,
        spec.build_id,
        spec.allowed_weapon_classes,
    )
    dead_nodes = dead_archetype_node_ids(spec, state.skills)
    # On melee-weapon specs during campaign, also forbid Projectile-only nodes so an early projectile skill
    # never traps later 0-respec campaign acts with dead Projectile passives!
    if stage.is_campaign and not any("bow" in w.lower() for w in spec.allowed_weapon_classes):
        dead_nodes = dead_nodes | dead_archetype_node_ids(spec, ())
    forbidden: set[str] = set(scoring.BANNED_PLAYFEEL_KEYSTONES) | set(dead_nodes)
    # Act 1 allows 0 jewels (CAMPAIGN_JEWEL_MIN_ACT = 2) -> forbid jewel sockets on Act 1
    if stage.act_num == 1:
        forbidden.update(nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket"))

    prev_shared: tuple[str, ...] = prev_result.state.shared_nodes if prev_result is not None else ()
    prev_tmap: Mapping[str, str] | None = prev_result.state.travel_map if prev_result is not None else None
    lock_prev_nodes = bool(prev_result is not None and stage.max_respec_from_prev == 0)
    bounded_from_prev = bool(
        prev_result is not None
        and stage.max_respec_from_prev is not None
        and stage.max_respec_from_prev > 0
        and prev_shared
    )
    # On 0-respec AND bounded-respec transitions (Act 2-6 and Early/Mid), grow from prev_shared via DP first so
    # DP actually optimizes the newly unlocked points instead of blowing past the respec cap into greedy fallback!
    required_nodes: tuple[str, ...] = prev_shared if (lock_prev_nodes or bounded_from_prev) else ()
    # Ensure required nodes are never forbidden; preserve prev WS1/WS2 buckets on 0-respec campaign transitions
    prev_ws1_locked: tuple[str, ...] = (
        prev_result.state.ws1_nodes if (lock_prev_nodes and prev_result is not None) else ()
    )
    prev_ws2_locked: tuple[str, ...] = (
        prev_result.state.ws2_nodes if (lock_prev_nodes and prev_result is not None) else ()
    )
    ws_locked_budget = max(len(prev_ws1_locked), len(prev_ws2_locked))
    shared_budget = max(len(required_nodes), stage.passive_budget - ws_locked_budget)
    forbidden -= set(required_nodes)
    forbidden |= set(prev_ws1_locked) | set(prev_ws2_locked)

    tree_eval_calls = [0]
    tree_best_incumbent: list[Any] = [None]

    def _eval_nodes(node_list: list[str]) -> tuple[float, dict[str, Any]] | None:
        if tree_eval_calls[0] > 0 and deadline is not None and time.perf_counter() >= deadline:
            raise _DeadlineReached()
        tree_eval_calls[0] += 1
        cand = copy.copy(state)
        cand.shared_nodes = tuple(node_list)
        cand.ws1_nodes = prev_ws1_locked
        cand.ws2_nodes = prev_ws2_locked
        cand.travel_map = _plan_travel_map_for_state(
            cand,
            prev_travel_map=prev_tmap,
            lock_prev_travel=lock_prev_nodes,
            attr_safety_margin=config.attr_safety_margin,
        )
        r = sim.evaluate_build_state(cand)
        # Smooth score even when soft floors aren't yet met so DP climbs toward legality!
        sc_val = r.objective - (0.0 if r.legal else 3.0 * len(r.violations))
        if tree_best_incumbent[0] is None or sc_val > tree_best_incumbent[0][0]:
            tree_best_incumbent[0] = (sc_val, list(node_list))
        return (sc_val, {"state": cand, "res": r})

    def _make_stat_delta_eval(base_nodes: list[str]):
        base_st = copy.copy(state)
        base_st.shared_nodes = tuple(base_nodes)
        base_st.ws1_nodes = ()
        base_st.ws2_nodes = ()
        base_st.travel_map = _plan_travel_map_for_state(
            base_st,
            prev_travel_map=prev_tmap,
            lock_prev_travel=lock_prev_nodes,
            attr_safety_margin=config.attr_safety_margin,
        )
        base_ws1 = sim.resolve_character_stats(base_st, 1)
        base_ws2 = sim.resolve_character_stats(base_st, 2)
        base_res = sim.evaluate_build_state(base_st)
        req_s_d, req_d_d, req_i_d = _calc_required_attrs(base_st)
        def_s = max(0, req_s_d + config.attr_safety_margin - min(base_ws1.strength, base_ws2.strength))
        def_d = max(0, req_d_d + config.attr_safety_margin - min(base_ws1.dexterity, base_ws2.dexterity))
        def_i = max(0, req_i_d + config.attr_safety_margin - min(base_ws1.intelligence, base_ws2.intelligence))
        b_boss = max(1.0, base_res.boss.dps)
        b_clear = max(1.0, base_res.clear.dps)
        b_exp = max(1.0, base_res.expedition.dps)
        b_pool = max(1.0, base_ws1.max_life + base_ws1.max_es)
        b_ehp = max(1.0, base_res.pob_ehp_est)
        b_mreg = max(1.0, base_ws1.mana_regen_s)

        def _delta_eval(delta_map: Mapping[str, float]) -> Mapping[str, float] | None:
            # Fast smooth sensitivity estimate on key character stats (+ strong pull toward deficit attrs!)
            d_attr = (
                (5.0 if def_s > 0 else 0.0) * delta_map.get("str", 0.0)
                + (5.0 if def_d > 0 else 0.0) * delta_map.get("dex", 0.0)
                + (5.0 if def_i > 0 else 0.0) * delta_map.get("int", 0.0)
                + (5.0 if (def_s > 0 or def_d > 0 or def_i > 0) else 0.0) * delta_map.get("all_attr", 0.0)
            )
            d_off = (
                delta_map.get("inc_phys", 0.0)
                + delta_map.get("inc_attack", 0.0)
                + delta_map.get("inc_melee", 0.0)
                + delta_map.get("inc_generic_dmg", 0.0)
                + delta_map.get("inc_dagger", 0.0)
                + delta_map.get("inc_sword", 0.0)
                + delta_map.get("inc_two_hand", 0.0)
                + delta_map.get("inc_ele", 0.0)
                + 1.6 * delta_map.get("attack_speed", 0.0)
                + 1.6 * delta_map.get("skill_speed", 0.0)
                + 0.7 * delta_map.get("crit_chance_inc", 0.0)
                + 1.1 * delta_map.get("crit_multi", 0.0)
                + 1.1 * delta_map.get("crit_dmg_bonus", 0.0)
                + 0.4 * delta_map.get("acc_pct", 0.0)
                + d_attr
            )
            d_clear_extra = 0.6 * delta_map.get("inc_aoe", 0.0) + 0.8 * delta_map.get("move_speed", 0.0)
            d_def = (
                1.5 * delta_map.get("life_pct", 0.0)
                + 0.15 * delta_map.get("life_flat", 0.0)
                + 1.2 * delta_map.get("es_pct", 0.0)
                + 0.9 * delta_map.get("evasion_pct", 0.0)
                + 0.9 * delta_map.get("armour_pct", 0.0)
                + 1.5 * delta_map.get("armour_to_ele", 0.0)
                + 1.2 * delta_map.get("ev_to_deflect", 0.0)
                + 2.0 * delta_map.get("all_ele_res", 0.0)
                + 0.8
                * (delta_map.get("fire_res", 0.0) + delta_map.get("cold_res", 0.0) + delta_map.get("light_res", 0.0))
            )
            d_mana = (
                delta_map.get("mana_regen_pct", 0.0)
                + 0.6 * delta_map.get("mana_pct", 0.0)
                + 2.0 * delta_map.get("cost_efficiency", 0.0)
                + 3.0 * delta_map.get("phys_mana_leech", 0.0)
            )
            # Scale proportionally so smooth log-Jacobian yields accurate dimensionless gradients
            s_boss = b_boss * max(0.1, 1.0 + d_off / 250.0)
            s_clear = b_clear * max(0.1, 1.0 + (d_off + d_clear_extra) / 250.0)
            s_exp = b_exp * max(0.1, 1.0 + (d_off + 0.5 * d_clear_extra) / 250.0)
            s_pool = b_pool * max(0.1, 1.0 + d_def / 220.0)
            s_ehp = b_ehp * max(0.1, 1.0 + d_def / 180.0)
            s_mana = b_mreg * max(0.1, 1.0 + d_mana / 150.0)
            return {
                "boss_dps": s_boss,
                "clear_dps": s_clear,
                "expedition_clear_dps": s_exp,
                "effective_pool": s_pool,
                "ehp": s_ehp,
                "mana_margin": s_mana,
            }

        return _delta_eval

    initial_nodes: list[str] | None = None
    if state.shared_nodes:
        initial_nodes = list(state.shared_nodes)
    elif prev_shared:
        initial_nodes = list(prev_shared)

    def _greedy_grow_fallback(seed_nodes: Iterable[str], weights: Mapping[str, float]) -> list[str]:
        """Guaranteed connected, hygiene-clean fallback grower from ``seed_nodes`` up to ``stage.passive_budget``."""
        cur = {str(n) for n in seed_nodes} - {spec.tree_root}
        req_s = set(cur)
        while len(cur) < stage.passive_budget:
            frontier = {
                nb
                for u in (cur | {spec.tree_root})
                for nb in graph.adj.get(u, ())
                if nb != spec.tree_root and nb not in cur and nb not in forbidden
            }
            if not frontier:
                break
            # Prefer clean non-attribute nodes when available, else allow crossing a travel node (NEVER dead nodes!)
            non_attr = {n for n in frontier if not ta.is_attribute_node(n, graph.eff_nodes)}
            clean_non_attr = {
                n
                for n in non_attr
                if ta.audit_attribute_node_hygiene(cur | {n}, graph.adj, graph.eff_nodes, root=spec.tree_root).is_clean
            }
            if clean_non_attr:
                pool_f = clean_non_attr
            else:
                attr_f = {n for n in frontier if ta.is_attribute_node(n, graph.eff_nodes)}
                pool_f = attr_f if attr_f else frontier
            pick = max(
                pool_f,
                key=lambda nid: (
                    weights.get(nid, 0.0),
                    -(int(nid) if nid.isdigit() else 10**9),
                ),
            )
            cur.add(pick)
        # Peel any removable dead-end/redundant attribute nodes and replace with clean non-attribute frontier nodes
        for _ in range(16):
            hyg = ta.audit_attribute_node_hygiene(cur, graph.adj, graph.eff_nodes, root=spec.tree_root)
            if hyg.is_clean:
                break
            bad = (set(hyg.dead_end_attrs) | set(hyg.redundant_attrs) | set(hyg.zero_notable_sub_attrs)) - req_s
            if not bad:
                break
            removed_any = False
            for u in sorted(bad, key=lambda s: int(s) if s.isdigit() else 10**9):
                rem = cur - {u}
                if not prog.verify_connected(rem, spec.tree_root, graph.adj):
                    continue
                repl_cands = [
                    nb
                    for x in (rem | {spec.tree_root})
                    for nb in graph.adj.get(x, ())
                    if nb != spec.tree_root
                    and nb not in cur
                    and nb not in forbidden
                    and not ta.is_attribute_node(nb, graph.eff_nodes)
                ]
                if repl_cands:
                    best_v = max(repl_cands, key=lambda n: (weights.get(n, 0.0), -(int(n) if n.isdigit() else 10**9)))
                    cur = rem | {best_v}
                    removed_any = True
                    break
            if not removed_any:
                break
        return sorted(cur, key=lambda s: int(s) if s.isdigit() else 10**9)

    # Give regular jewel sockets a realistic stage-calibrated stat proxy during DP (ONLY in DP node_stats,
    # never in `sim.py`!) for Acts 2-6 and Endgame so DP naturally allocates reachable jewel sockets!
    dp_node_stats: dict[str, dict[str, float]] = dict(node_stats)
    if stage.act_num != 1:
        if stage.is_campaign:
            j_proxy = {"inc_phys": 14.0, "inc_attack": 10.0, "es_pct": 8.0, "evasion_pct": 8.0}
        elif stage.tier == "early":
            j_proxy = {
                "inc_phys": 24.0,
                "attack_speed": 6.0,
                "es_pct": 14.0,
                "evasion_pct": 14.0,
                "armour_pct": 14.0,
            }
        else:
            j_proxy = {
                "inc_phys": 35.0,
                "attack_speed": 8.0,
                "crit_multi": 18.0,
                "es_pct": 20.0,
                "evasion_pct": 20.0,
                "armour_pct": 20.0,
            }
        for nid, nd in graph.eff_nodes.items():
            if nd.get("isJewelSocket") and nid not in forbidden:
                dp_node_stats[nid] = dict(j_proxy)

    fallback_weights = {
        nid: sum(v for k, v in d.items() if not k.startswith("downside_") and v > 0) for nid, d in dp_node_stats.items()
    }
    try:
        solve_res = ets.solve_global_passive_tree(
            graph,
            spec.tree_root,
            shared_budget,
            dp_node_stats,
            _eval_nodes,
            _make_stat_delta_eval,
            initial_nodes=initial_nodes,
            required_nodes=required_nodes,
            forbidden_nodes=forbidden,
            max_sockets=0 if stage.act_num == 1 else None,
            max_iters=config.dp_iters,
            pareto_profile=config.dp_pareto_profile,
            max_real_evals_per_iter=config.dp_max_real_evals,
            do_local_polish=(config.mode == "full"),
            polish_max_rounds=0 if config.mode == "fast" else 10,
            polish_branch_swaps=(config.mode == "full"),
            polish_max_1for1_evals=0 if config.mode == "fast" else 240,
            polish_max_branch_evals=0 if config.mode == "fast" else 64,
            seed=config.seed + stage.stage_num * 97,
        )
        best_nodes = list(solve_res.nodes)
        node_weights_solved = dict(solve_res.node_weights)
    except (_DeadlineReached, RuntimeError):
        if tree_best_incumbent[0] is not None and len(tree_best_incumbent[0][1]) == shared_budget:
            best_nodes = list(tree_best_incumbent[0][1])
        else:
            best_nodes = _greedy_grow_fallback(required_nodes, fallback_weights)[:shared_budget]
        node_weights_solved = fallback_weights

    # Enforce bounded respec (regular + travel + ascendancy <= max_respec_from_prev) when applicable!
    bounded_max_flips: int | None = None
    if bounded_from_prev and prev_result is not None:
        asc_used = len(set(prev_result.state.asc_nodes) - set(state.asc_nodes)) + (
            len(prev_result.state.asc_nodes)
            if (
                prev_result.state.ascendancy_id
                and state.ascendancy_id
                and prev_result.state.ascendancy_id != state.ascendancy_id
            )
            else 0
        )
        rem_respec = max(0, int(stage.max_respec_from_prev) - asc_used)  # type: ignore[arg-type]
        bounded_max_flips = rem_respec
        cand_tmp = copy.copy(state)
        cand_tmp.shared_nodes = tuple(best_nodes)
        cand_tmap = _plan_travel_map_for_state(
            cand_tmp,
            prev_travel_map=prev_tmap,
            lock_prev_travel=(rem_respec == 0),
            max_travel_flips=bounded_max_flips,
            attr_safety_margin=config.attr_safety_margin,
        )
        cand_tmp.travel_map = cand_tmap
        if _total_stage_respec(prev_result.state, cand_tmp) > int(stage.max_respec_from_prev):  # type: ignore[arg-type]
            best_nodes = _greedy_grow_fallback(prev_shared, node_weights_solved)
            required_nodes = tuple(prev_shared)
            # Re-compute remaining travel flips after keeping all prev_shared
            bounded_max_flips = rem_respec

    # Hygiene repair (0 dead leaves, 0 redundant attribute bridges, 0 zero-notable attribute stubs!)
    best_nodes = _enforce_clean_hygiene(
        best_nodes,
        graph,
        spec.tree_root,
        shared_budget,
        node_weights_solved,
        required_nodes=required_nodes,
        forbidden_nodes=forbidden,
        max_sockets=0 if stage.act_num == 1 else None,
    )

    best_st = copy.copy(state)
    best_st.shared_nodes = tuple(best_nodes)
    best_st.ws1_nodes = prev_ws1_locked
    best_st.ws2_nodes = prev_ws2_locked
    best_st.travel_map = _plan_travel_map_for_state(
        best_st,
        prev_travel_map=prev_tmap,
        lock_prev_travel=lock_prev_nodes,
        max_travel_flips=bounded_max_flips,
        attr_safety_margin=config.attr_safety_margin,
    )
    best_res = sim.evaluate_build_state(best_st)

    # If any attribute deficit remains on Act 4+ (e.g. Act 6 generic-only rares), enable Act 4 attribute tattoos
    # and if still short, swap in the highest attribute-granting frontier notable / lower excess utility gem level!
    if any("attributes (" in v for v in best_res.violations):
        req_s_f, req_d_f, req_i_f = _calc_required_attrs(best_st)
        cc_cur = best_st.campaign_choices
        if stage.act_num is None or stage.act_num >= 4:
            best_st = copy.copy(best_st)
            best_st.campaign_choices = mech.CampaignChoices(
                clan_relic=cc_cur.clan_relic,
                venom_draught=cc_cur.venom_draught,
                karui_lesson=cc_cur.karui_lesson,
                tattoo_ngamahu="str"
                if min(best_res.ws1_stats.strength, best_res.ws2_stats.strength) < req_s_f
                else cc_cur.tattoo_ngamahu,
                tattoo_tasalio="int"
                if min(best_res.ws1_stats.intelligence, best_res.ws2_stats.intelligence) < req_i_f
                else cc_cur.tattoo_tasalio,
                tattoo_tawhoa="dex"
                if min(best_res.ws1_stats.dexterity, best_res.ws2_stats.dexterity) < req_d_f
                else cc_cur.tattoo_tawhoa,
                goddess_of_justice=cc_cur.goddess_of_justice,
            )
            best_st.travel_map = _plan_travel_map_for_state(
                best_st,
                prev_travel_map=prev_tmap,
                lock_prev_travel=lock_prev_nodes,
                max_travel_flips=bounded_max_flips,
                attr_safety_margin=config.attr_safety_margin,
            )
            best_res = sim.evaluate_build_state(best_st)

        # If a generic-only stage still has an attribute deficit from high-req weapon/armour/gem, step down req cleanly
        if any("attributes (" in v for v in best_res.violations) and stage.tier in rp.GENERIC_ONLY_RARE_TIERS:
            best_st = copy.copy(best_st)
            # 1) Try Stellar/Amber amulet implicit if rare amulet doesn't cover it
            if "Amulet1" in best_st.items and best_st.items["Amulet1"].rarity == "Rare":
                am_target = (
                    "Stellar Amulet" if cat.get_base_def("Stellar Amulet").req_lv <= stage.ilvl_cap else "Amber Amulet"
                )
                if cat.get_base_def(am_target).req_lv <= stage.ilvl_cap:
                    best_st.items = {
                        **best_st.items,
                        "Amulet1": cat.build_stage_rare_item(
                            "Amulet1", am_target, stage, spec.default_armour_archetypes[0]
                        ),
                    }
            # 2) If weapon/armour base req_lv > affordable attr, pick a slightly lower-req legal weapon/armour base
            best_res = sim.evaluate_build_state(best_st)
            if any("attributes (" in v for v in best_res.violations):
                cur_w = best_st.items.get("Weapon1")
                if cur_w is not None and cur_w.rarity == "Rare":
                    for wb_alt in cat.legal_weapon_bases(spec.allowed_weapon_classes, stage.ilvl_cap)[1:5]:
                        if (
                            wb_alt.req_dex <= cur_w.req_dex
                            and wb_alt.req_str <= cur_w.req_str
                            and wb_alt.req_int <= cur_w.req_int
                        ):
                            trial_i = dict(best_st.items)
                            trial_i["Weapon1"] = cat.build_stage_rare_item(
                                "Weapon1", wb_alt.base_name, stage, spec.default_armour_archetypes[0]
                            )
                            if (
                                "Offhand1" in trial_i
                                and trial_i["Offhand1"].rarity == "Rare"
                                and wb_alt.item_class not in _TWO_HAND_CLASSES
                            ):
                                trial_i["Offhand1"] = cat.build_stage_rare_item(
                                    "Offhand1", wb_alt.base_name, stage, spec.default_armour_archetypes[0]
                                )
                            cand_w = copy.copy(best_st)
                            cand_w.items = trial_i
                            r_w = sim.evaluate_build_state(cand_w)
                            if not any("attributes (" in v for v in r_w.violations):
                                best_st, best_res = cand_w, r_w
                                break
            # 3) If gem level requirement still exceeds attributes, step down high-attr gem levels minimally
            for _ in range(10):
                if not any("attributes (" in v for v in best_res.violations):
                    break
                lowered = False
                new_sks: list[sim.EquippedSkill] = []
                for eq in best_st.skills:
                    sp_g = cat.load_skill_spec(eq.name)
                    if eq.gem_lv > sp_g.min_level and eq.gem_lv > 1:
                        new_sks.append(
                            sim.EquippedSkill(
                                name=eq.name,
                                supports=eq.supports,
                                gem_lv=eq.gem_lv - 1,
                                quality=eq.quality,
                                weapon_sets=eq.weapon_sets,
                                role=eq.role,
                                enabled=eq.enabled,
                                is_ascendancy_granted=eq.is_ascendancy_granted,
                            )
                        )
                        lowered = True
                    else:
                        new_sks.append(eq)
                if not lowered:
                    break
                best_st = copy.copy(best_st)
                best_st.skills = tuple(new_sks)
                best_st.travel_map = _plan_travel_map_for_state(
                    best_st,
                    prev_travel_map=prev_tmap,
                    lock_prev_travel=lock_prev_nodes,
                    max_travel_flips=bounded_max_flips,
                    attr_safety_margin=config.attr_safety_margin,
                )
                best_res = sim.evaluate_build_state(best_st)

    # Optional Weapon Set I / II specialization split respecting Priority-1 Book of Specialisation caps!
    # Works on BOTH endgame AND chained campaign Acts 2-6 (preserving `prev_shared` in `shared` when `lock_prev_nodes`
    # so campaign respec stays strictly 0 while newly added points can specialize between WS1 clear & WS2 boss!).
    ws_cap = ws_point_cap_for_stage(stage, best_st.asc_nodes)
    if config.enable_ws_split and ws_cap > 0 and (deadline is None or time.perf_counter() < deadline):
        prev_sh_set = set(prev_shared) if lock_prev_nodes else set()

        def _eval_ws(sh: list[str], w1: list[str], w2: list[str]) -> tuple[float, dict[str, Any]] | None:
            if deadline is not None and time.perf_counter() >= deadline:
                return None
            if len(w1) > ws_cap or len(w2) > ws_cap:
                return None
            if len(sh) + max(len(w1), len(w2)) > stage.passive_budget:
                return None
            if lock_prev_nodes and not prev_sh_set.issubset(set(sh)):
                return None
            eff1 = set(sh) | set(w1)
            eff2 = set(sh) | set(w2)
            if not ta.audit_attribute_node_hygiene(eff1, graph.adj, graph.eff_nodes, root=spec.tree_root).is_clean:
                return None
            if not ta.audit_attribute_node_hygiene(eff2, graph.adj, graph.eff_nodes, root=spec.tree_root).is_clean:
                return None
            cand = copy.copy(best_st)
            cand.shared_nodes = tuple(sh)
            cand.ws1_nodes = tuple(w1)
            cand.ws2_nodes = tuple(w2)
            cand.travel_map = _plan_travel_map_for_state(
                cand,
                prev_travel_map=prev_tmap,
                lock_prev_travel=lock_prev_nodes,
                max_travel_flips=bounded_max_flips,
                attr_safety_margin=config.attr_safety_margin,
            )
            r = sim.evaluate_build_state(cand)
            return (r.objective - (0.0 if r.legal else 3.0 * len(r.violations)), {"state": cand, "res": r})

        # Build distinct Clear vs Boss node weights so `solve_ws_split_exact` sees real specialization tradeoffs
        # (WS1 Clear favors AoE/Move Speed/Attack Speed/Area vs WS2 Boss favors Single-Target/Crit/Empowered/Impale/Bleed).
        clear_weights: dict[str, float] = {}
        boss_weights: dict[str, float] = {}
        for nid, bw in node_weights_solved.items():
            ns = node_stats.get(nid, {})
            clear_bias = (
                0.08 * ns.get("inc_aoe", 0.0)
                + 0.12 * ns.get("move_speed", 0.0)
                + 0.04 * ns.get("inc_area", 0.0)
                + 0.04 * ns.get("inc_atk_while_surrounded", 0.0)
                + 0.03 * ns.get("evasion_pct", 0.0)
            )
            boss_bias = (
                0.10 * ns.get("inc_hit_boss", 0.0)
                + 0.08 * ns.get("dmg_vs_rare_unique", 0.0)
                + 0.06 * ns.get("inc_empowered", 0.0)
                + 0.05 * ns.get("crit_multi", 0.0)
                + 0.05 * ns.get("crit_dmg_bonus", 0.0)
                + 0.05 * ns.get("crit_chance_inc", 0.0)
                + 0.04 * ns.get("inc_phys", 0.0)
            )
            clear_weights[nid] = float(bw) + clear_bias
            boss_weights[nid] = float(bw) + boss_bias

        ws_res = ets.solve_ws_split_exact(
            list(best_st.shared_nodes),
            graph,
            spec.tree_root,
            _eval_ws,
            clear_node_weights=clear_weights,
            boss_node_weights=boss_weights,
            max_ws_points=ws_cap,
            forbidden_nodes=forbidden,
            max_rounds=1 if config.mode == "fast" else 8,
            max_cands_per_round=8 if config.mode == "fast" else 40,
        )
        if ws_res.meta and _is_strictly_better(ws_res.meta["res"], best_res, tol=1e-5):
            # Validate WS split legality via `core.progression.validate_weapon_set_split` + hygiene on BOTH sets!
            ws_errs = prog.validate_weapon_set_split(
                ws_res.shared_nodes,
                ws_res.ws1_nodes,
                ws_res.ws2_nodes,
                spec.tree_root,
                graph.adj,
                max_ws_points=ws_cap,
            )
            h1 = ta.audit_attribute_node_hygiene(
                set(ws_res.shared_nodes) | set(ws_res.ws1_nodes), graph.adj, graph.eff_nodes, root=spec.tree_root
            )
            h2 = ta.audit_attribute_node_hygiene(
                set(ws_res.shared_nodes) | set(ws_res.ws2_nodes), graph.adj, graph.eff_nodes, root=spec.tree_root
            )
            if not ws_errs and h1.is_clean and h2.is_clean:
                best_st = ws_res.meta["state"]
                best_res = ws_res.meta["res"]

    return best_st, best_res, graph, node_stats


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
    stage = state.stage
    spec = state.spec
    dead_nodes = dead_archetype_node_ids(spec, state.skills)
    prev_shared = prev_result.state.shared_nodes if prev_result is not None else ()
    prev_tmap = prev_result.state.travel_map if prev_result is not None else None
    lock_prev = bool(prev_result is not None and stage.max_respec_from_prev == 0)
    required_nodes: set[str] = set(prev_shared) if lock_prev else set()
    # Keep occupied jewel sockets locked during passive polish so jewels stay legally socketed!
    required_nodes.update(str(sid) for sid in state.jewels)
    forbidden = (set(scoring.BANNED_PLAYFEEL_KEYSTONES) | set(dead_nodes)) - required_nodes
    if stage.act_num == 1:
        forbidden.update(nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket"))

    # Candidate support pool = ALL supports modeled in `unified.catalog._support_catalog()`
    # In fast mode on large trees, filter per-skill AFTER `datamined_legal_supports` so every skill gets 14 legal
    # compatible supports instead of globally truncating to 8 (which could leave a skill with 1/5 supports!).
    sup_cat = cat._support_catalog()

    def _sup_static_score(se_obj: cat.SupportEffect) -> float:
        return (
            (se_obj.more_damage - 1.0)
            + (se_obj.more_phys - 1.0)
            + (se_obj.more_melee_phys - 1.0)
            + (se_obj.more_ele_attack - 1.0)
            + (se_obj.more_area - 1.0)
            + (se_obj.more_as - 1.0)
            + se_obj.inc_as
            + se_obj.gain_extra_phys
            + se_obj.gain_extra_cold
            + se_obj.gain_extra_fire
            + se_obj.gain_extra_light
            + se_obj.gain_extra_chaos
            + se_obj.close_combat_max_more
            + se_obj.burgeon_cap
            + (se_obj.momentum_more - 1.0)
            + (se_obj.rageforged_more - 1.0)
            + (se_obj.combo_finisher_more - 1.0)
            + (0.30 if se_obj.cost_mult < 0.95 else 0.0)
            + (0.25 if se_obj.converts_mana_to_life_cost else 0.0)
            + (0.20 if se_obj.rage_on_melee_hit > 0 else 0.0)
            + (0.20 if se_obj.invert_ele_res_if_empowered else 0.0)
        )

    all_modeled_supports = tuple(sup_cat.keys())
    max_sups = max(0, stage.max_links - 1)
    primary_names = {eq.name for eq in state.skills if eq.enabled and eq.role in ("boss", "clear")}
    bars_init: dict[str, tuple[str, ...]] = {
        eq.name: tuple(eq.supports) for eq in state.skills if eq.enabled and eq.name in primary_names
    }
    if config.mode == "fast" and len(state.shared_nodes) > 25:
        pools_by_skill: dict[str, tuple[str, ...]] = {}
        for sk_name in bars_init:
            legal_sk = sks.datamined_legal_supports(
                sk_name,
                char_lv=stage.char_lv,
                max_support_tier=stage.max_support_tier,
                allow_lineage=stage.allow_lineage,
                candidate_pool=all_modeled_supports,
            )
            ranked_sk = sorted(
                legal_sk,
                key=lambda s: (-_sup_static_score(sup_cat[s]) if s in sup_cat else 0.0, s),
            )
            # Keep top 16 overall plus top 4 per attribute (STR/DEX/INT) so attr-constrained builds never run out of legal options
            picked_sk: list[str] = list(ranked_sk[:16])
            for attr_f in ("support_req_dex", "support_req_int", "support_req_str"):
                added_a = 0
                for s_c in ranked_sk[16:]:
                    if s_c in picked_sk:
                        continue
                    if getattr(gm.get_gem_meta(s_c), attr_f, 0) > 0:
                        picked_sk.append(s_c)
                        added_a += 1
                        if added_a >= 4:
                            break
            pools_by_skill[sk_name] = tuple(picked_sk)
    else:
        pools_by_skill = {sk_name: all_modeled_supports for sk_name in bars_init}
    max_links_by_skill = {sk_name: max_sups for sk_name in bars_init}
    min_links_by_skill = {sk_name: 0 for sk_name in bars_init}

    def _apply_polish_tuple(
        sh: list[str],
        w1: list[str],
        w2: list[str],
        bars: dict[str, tuple[str, ...]],
        _disc: dict[str, Any],
    ) -> tuple[sim.BuildState, sim.SimResult] | None:
        if len(sh) + max(len(w1), len(w2)) > stage.passive_budget:
            return None
        cand = copy.copy(state)
        cand.shared_nodes = tuple(sh)
        cand.ws1_nodes = tuple(w1)
        cand.ws2_nodes = tuple(w2)
        cand.skills = tuple(
            sim.EquippedSkill(
                name=eq.name,
                supports=bars.get(eq.name, eq.supports),
                gem_lv=eq.gem_lv,
                quality=eq.quality,
                weapon_sets=eq.weapon_sets,
                role=eq.role,
                enabled=eq.enabled,
                is_ascendancy_granted=eq.is_ascendancy_granted,
                primed=eq.primed,
                channel_s=eq.channel_s,
                distance_m=eq.distance_m,
            )
            for eq in state.skills
        )
        # Reuse existing travel_map when tree nodes are unchanged; only replan when nodes change or attrs fail
        same_tree = (
            tuple(sh) == state.shared_nodes
            and tuple(w1) == state.ws1_nodes
            and tuple(w2) == state.ws2_nodes
            and bool(state.travel_map)
        )
        max_flips = (
            stage.max_respec_from_prev
            if (prev_result is not None and stage.max_respec_from_prev is not None and stage.max_respec_from_prev > 0)
            else None
        )
        if same_tree:
            cand.travel_map = state.travel_map
        else:
            cand.travel_map = _plan_travel_map_for_state(
                cand,
                prev_travel_map=prev_tmap,
                lock_prev_travel=lock_prev,
                max_travel_flips=max_flips,
                attr_safety_margin=config.attr_safety_margin,
            )
        # Respect bounded respec (regular + travel + WS + ascendancy!) if transitioning from prev stage with finite cap > 0
        if (
            prev_result is not None
            and stage.max_respec_from_prev is not None
            and stage.max_respec_from_prev > 0
            and not same_tree
            and _total_stage_respec(prev_result.state, cand) > stage.max_respec_from_prev
        ):
            return None
        r = sim.evaluate_build_state(cand)
        return cand, r

    def _eval_polish(
        sh: list[str],
        w1: list[str],
        w2: list[str],
        bars: dict[str, tuple[str, ...]],
        disc: dict[str, Any],
    ) -> tuple[float, dict[str, Any]] | None:
        out = _apply_polish_tuple(sh, w1, w2, bars, disc)
        if out is None:
            return None
        cand, r = out
        sc_val = r.objective - (0.0 if r.legal else 3.0 * len(r.violations))
        return (sc_val, {"state": cand, "res": r})

    # Baseline-safe guarded evaluator for polish inner loops:
    # NEVER returns None for baseline or raises on call #0; raises `_DeadlineReached` cleanly on subsequent
    # calls when `deadline` expires so the best legal incumbent is always preserved without crashing!
    init_res = sim.evaluate_build_state(state)
    init_sc = init_res.objective - (0.0 if init_res.legal else 3.0 * len(init_res.violations))
    polish_incumbent: list[Any] = [
        init_sc,
        list(state.shared_nodes),
        list(state.ws1_nodes),
        list(state.ws2_nodes),
        dict(bars_init),
        state,
        init_res,
    ]
    polish_calls = [0]

    def _eval_polish_guarded(
        sh: list[str],
        w1: list[str],
        w2: list[str],
        bars: dict[str, tuple[str, ...]],
        disc: dict[str, Any],
    ) -> tuple[float, dict[str, Any]] | None:
        if polish_calls[0] > 0 and deadline is not None and time.perf_counter() >= deadline:
            raise _DeadlineReached()
        polish_calls[0] += 1
        res_ev = _eval_polish(sh, w1, w2, bars, disc)
        if res_ev is not None and float(res_ev[0]) > float(polish_incumbent[0]) + 1e-9:
            polish_incumbent[:] = [
                float(res_ev[0]),
                list(sh),
                list(w1),
                list(w2),
                dict(bars),
                res_ev[1]["state"],
                res_ev[1]["res"],
            ]
        return res_ev

    eval_batch = None
    if config.max_workers > 1:

        def _batch_fn(
            items: list[tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]],
        ) -> list[tuple[float, dict[str, Any]] | None]:
            with ThreadPoolExecutor(max_workers=config.max_workers) as pool:
                return list(pool.map(lambda it: _eval_polish(*it), items))

        eval_batch = _batch_fn

    eval_batch_guarded = None
    if config.max_workers > 1:

        def _batch_fn_guarded(
            items: list[tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]],
        ) -> list[tuple[float, dict[str, Any]] | None]:
            if polish_calls[0] > 0 and deadline is not None and time.perf_counter() >= deadline:
                raise _DeadlineReached()
            polish_calls[0] += len(items)
            with ThreadPoolExecutor(max_workers=config.max_workers) as pool:
                outs = list(pool.map(lambda it: _eval_polish(*it), items))
            for (sh_i, w1_i, w2_i, b_i, _), ev in zip(items, outs, strict=True):
                if ev is not None and float(ev[0]) > float(polish_incumbent[0]) + 1e-9:
                    polish_incumbent[:] = [
                        float(ev[0]),
                        list(sh_i),
                        list(w1_i),
                        list(w2_i),
                        dict(b_i),
                        ev[1]["state"],
                        ev[1]["res"],
                    ]
            return outs

        eval_batch_guarded = _batch_fn_guarded

    # 1. Fixed-point support + passive polish (reserve 45% of remaining time for certification when deadline active!)
    polish_dl = (
        time.perf_counter() + max(1.0, (deadline - time.perf_counter()) * 0.55)
        if (deadline is not None and time.perf_counter() < deadline)
        else deadline
    )
    exhaustive_passives_here = (config.mode == "full") or (len(state.shared_nodes) <= 25)
    sres_evals = 0
    if config.mode == "full":
        if deadline is None or time.perf_counter() < deadline:
            try:
                pres = ep.polish_stage_to_fixed_point(
                    list(state.shared_nodes),
                    bars_init,
                    graph,
                    spec.tree_root,
                    _eval_polish_guarded,
                    initial_ws1=list(state.ws1_nodes),
                    initial_ws2=list(state.ws2_nodes),
                    eval_batch_fn=eval_batch_guarded,
                    required_nodes=required_nodes,
                    forbidden_nodes=forbidden,
                    max_sockets=0 if stage.act_num == 1 else None,
                    char_lv=stage.char_lv,
                    max_support_tier=stage.max_support_tier,
                    allow_lineage=stage.allow_lineage,
                    max_links_by_skill=max_links_by_skill,
                    min_links_by_skill=min_links_by_skill,
                    candidate_pools_by_skill=pools_by_skill,
                    enable_2swap_supports=config.enable_2swap_supports,
                    enable_ws_split=False,
                    max_cycles=config.polish_max_cycles,
                    deadline=polish_dl,
                )
                cur_sh = list(pres.nodes)
                cur_w1 = list(pres.ws1_nodes)
                cur_w2 = list(pres.ws2_nodes)
                cur_bars = dict(pres.skill_bars)
                cur_st: sim.BuildState = pres.meta["state"]
                cur_res: sim.SimResult = pres.meta["res"]
            except _DeadlineReached:
                _, cur_sh, cur_w1, cur_w2, cur_bars, cur_st, cur_res = polish_incumbent
        else:
            _, cur_sh, cur_w1, cur_w2, cur_bars, cur_st, cur_res = polish_incumbent
    else:
        # Fast mode: 100% deterministic support fixed-point polish + passive 1-for-1 local polish
        cur_sh = list(state.shared_nodes)
        cur_w1 = list(state.ws1_nodes)
        cur_w2 = list(state.ws2_nodes)
        sres = sks.optimize_all_skill_supports_fixed_point(
            bars_init,
            lambda b: _eval_polish(cur_sh, cur_w1, cur_w2, b, {}),
            char_lv=stage.char_lv,
            max_support_tier=stage.max_support_tier,
            allow_lineage=stage.allow_lineage,
            max_links_by_skill=max_links_by_skill,
            min_links_by_skill=min_links_by_skill,
            candidate_pools_by_skill=pools_by_skill,
            enable_2swap=config.enable_2swap_supports,
            max_outer_rounds=1,
            max_inner_rounds=max(2, max_sups + 2),
        )
        sres_evals = int(sres.total_evals)
        cur_bars = dict(sres.skill_bars)
        cur_st = sres.meta["state"]
        cur_res = sres.meta["res"]
        if not cur_w1 and not cur_w2 and exhaustive_passives_here:
            p_nodes, _, p_meta, _ = ets.exhaustive_local_polish(
                cur_sh,
                graph,
                spec.tree_root,
                lambda nl: _eval_polish(nl, cur_w1, cur_w2, cur_bars, {}),
                required_nodes=required_nodes,
                forbidden_nodes=forbidden,
                max_sockets=0 if stage.act_num == 1 else None,
                max_rounds=3,
                max_1for1_evals_per_round=100,
                enable_branch_swaps=False,
                exhaustive_uncapped=True,
            )
            if p_meta and "state" in p_meta:
                cur_sh = list(p_nodes)
                cur_st = p_meta["state"]
                cur_res = p_meta["res"]

    # Finalize travel map via full `core.progression.plan_stage_travel_attributes`!
    max_flips_fin: int | None = None
    if prev_result is not None and stage.max_respec_from_prev is not None and stage.max_respec_from_prev > 0:
        # Subtract regular + ascendancy removals from total respec budget before allowing travel flips
        base_no_flip = copy.copy(cur_st)
        base_no_flip.travel_map = {
            k: v
            for k, v in (prev_tmap or {}).items()
            if k in set(cur_st.shared_nodes) | set(cur_st.ws1_nodes) | set(cur_st.ws2_nodes)
        }
        non_flip_used = _total_stage_respec(prev_result.state, base_no_flip)
        max_flips_fin = max(0, int(stage.max_respec_from_prev) - non_flip_used)
    cur_st = copy.copy(cur_st)
    cur_st.travel_map = _plan_travel_map_for_state(
        cur_st,
        prev_travel_map=prev_tmap,
        lock_prev_travel=lock_prev or (max_flips_fin == 0),
        max_travel_flips=max_flips_fin,
        attr_safety_margin=config.attr_safety_margin,
        use_progression_planner=(max_flips_fin is None),
    )
    cur_res = sim.evaluate_build_state(cur_st)

    if not config.run_optimality_audit:
        return cur_st, cur_res, None

    if not exhaustive_passives_here:
        # In fast mode on >25-node trees, supports already converged via `optimize_all_skill_supports_fixed_point`;
        # avoid duplicate re-sweep and record honest `passive_audit_complete=False`!
        fast_audit = ep.StageOptimalityAudit(
            stage_name=stage.name,
            baseline_score=float(cur_res.objective),
            checked_passive_1for1=0,
            checked_support_1swap=sres_evals,
            checked_support_2swap=0,
            checked_discrete=0,
            passive_audit_complete=False,
            support_audit_complete=True,
        )
        return cur_st, cur_res, fast_audit

    # If an explicit short deadline (< 60s, e.g. tight budget tests) or non-full deadline already expired
    # before certification, return an honest incomplete certificate (NEVER crash or fake pass!)
    strict_cert_dl = deadline is not None and (
        config.mode != "full" or (config.stage_time_budget_s is not None and config.stage_time_budget_s < 60.0)
    )
    if strict_cert_dl and deadline is not None and time.perf_counter() >= deadline:
        incomplete_audit = ep.StageOptimalityAudit(
            stage_name=stage.name,
            baseline_score=float(cur_res.objective),
            checked_passive_1for1=0,
            checked_support_1swap=0,
            checked_support_2swap=0,
            checked_discrete=0,
            passive_audit_complete=False,
            support_audit_complete=False,
        )
        return cur_st, cur_res, incomplete_audit

    # 2. Local-optimality certification via `core.exact_polish.audit_stage_optimality`
    # In production `full` mode (`stage_time_budget_s is None` or `>= 60s`), FIRST converge all 1-for-1 passive swaps
    # & 1-swap supports to 0 improving moves WITHOUT repeating the expensive 2-swap support sweep on every passive
    # swap, THEN run full 1-swap + 2-swap certification to completion!
    cert_deadline = deadline if strict_cert_dl else None
    _sn = lambda xs: sorted(xs, key=lambda s: int(s) if s.isdigit() else 10**9)

    def _apply_passive_swap_lbl(
        sh_l: list[str], w1_l: list[str], w2_l: list[str], u_lbl: str, v_lbl: str
    ) -> tuple[list[str], list[str], list[str]]:
        sh_s, w1_s, w2_s = set(sh_l), set(w1_l), set(w2_l)
        if u_lbl.startswith("ws1:") and v_lbl.startswith("ws1:"):
            w1_s = (w1_s - {u_lbl[4:]}) | {v_lbl[4:]}
        elif u_lbl.startswith("ws2:") and v_lbl.startswith("ws2:"):
            w2_s = (w2_s - {u_lbl[4:]}) | {v_lbl[4:]}
        elif u_lbl.startswith("ws1:") and v_lbl.startswith("ws2:"):
            u_n, v_n = u_lbl[4:], v_lbl[4:]
            w1_s = (w1_s - {u_n}) | {v_n}
            w2_s = (w2_s - {v_n}) | {u_n}
        else:
            sh_s = (sh_s - {u_lbl}) | {v_lbl}
        return _sn(sh_s), _sn(w1_s), _sn(w2_s)

    def _converge_passives_and_1swap() -> None:
        nonlocal cur_sh, cur_w1, cur_w2, cur_bars, cur_st, cur_res
        if not exhaustive_passives_here:
            return
        # Fast uncapped passive local polish first when single-set (handles dozens of swaps in one pass!)
        if not cur_w1 and not cur_w2 and config.mode == "full":
            p_nodes, _, p_meta, _ = ets.exhaustive_local_polish(
                cur_sh,
                graph,
                spec.tree_root,
                lambda nl: _eval_polish(nl, cur_w1, cur_w2, cur_bars, {}),
                required_nodes=required_nodes,
                forbidden_nodes=forbidden,
                max_sockets=0 if stage.act_num == 1 else None,
                max_rounds=25,
                max_1for1_evals_per_round=4000,
                enable_branch_swaps=False,
                exhaustive_uncapped=True,
            )
            if p_meta and "state" in p_meta:
                cur_sh = list(p_nodes)
                cur_st = p_meta["state"]
                cur_res = p_meta["res"]
        # Then converge any remaining WS1/WS2/shared 1-for-1 passive swaps & 1-swap supports cleanly
        for _ in range(40):
            if cert_deadline is not None and time.perf_counter() >= cert_deadline:
                break
            fast_a = ep.audit_stage_optimality(
                stage.name,
                cur_sh,
                cur_bars,
                graph,
                spec.tree_root,
                _eval_polish,
                ws1_nodes=cur_w1,
                ws2_nodes=cur_w2,
                eval_batch_fn=eval_batch,
                required_nodes=required_nodes,
                forbidden_nodes=forbidden,
                max_sockets=0 if stage.act_num == 1 else None,
                char_lv=stage.char_lv,
                max_support_tier=stage.max_support_tier,
                allow_lineage=stage.allow_lineage,
                candidate_pools_by_skill=pools_by_skill,
                max_links_by_skill=max_links_by_skill,
                audit_passives=True,
                audit_2swap_supports=False,
                tol=1e-6,
                deadline=cert_deadline,
            )
            if not fast_a.improving_passive_swaps and not fast_a.improving_support_swaps:
                break
            applied_inner = False
            if fast_a.improving_passive_swaps:
                # Apply top improving passive swaps greedily (try up to 8 non-overlapping in sequence)
                for u_lbl, v_lbl, _ in fast_a.improving_passive_swaps[:8]:
                    n_sh, n_w1, n_w2 = _apply_passive_swap_lbl(cur_sh, cur_w1, cur_w2, u_lbl, v_lbl)
                    cand_out = _apply_polish_tuple(n_sh, n_w1, n_w2, cur_bars, {})
                    if cand_out is not None and _is_strictly_better(cand_out[1], cur_res, tol=1e-7):
                        cur_sh, cur_w1, cur_w2 = n_sh, n_w1, n_w2
                        cur_st, cur_res = cand_out
                        applied_inner = True
                        break
            if not applied_inner and fast_a.improving_support_swaps:
                sk_name, new_sups, _ = fast_a.improving_support_swaps[0]
                new_bars = {**cur_bars, sk_name: tuple(new_sups)}
                cand_out = _apply_polish_tuple(cur_sh, cur_w1, cur_w2, new_bars, {})
                if cand_out is not None and _is_strictly_better(cand_out[1], cur_res, tol=1e-7):
                    cur_bars = new_bars
                    cur_st, cur_res = cand_out
                    applied_inner = True
            if not applied_inner:
                break

    if config.mode == "full":
        _converge_passives_and_1swap()

    audit: ep.StageOptimalityAudit | None = None
    audit_iters = 4 if exhaustive_passives_here else 2
    for _ in range(audit_iters):
        if cert_deadline is not None and audit is not None and time.perf_counter() >= cert_deadline:
            break
        audit = ep.audit_stage_optimality(
            stage.name,
            cur_sh,
            cur_bars,
            graph,
            spec.tree_root,
            _eval_polish,
            ws1_nodes=cur_w1,
            ws2_nodes=cur_w2,
            eval_batch_fn=eval_batch,
            required_nodes=required_nodes,
            forbidden_nodes=forbidden,
            max_sockets=0 if stage.act_num == 1 else None,
            char_lv=stage.char_lv,
            max_support_tier=stage.max_support_tier,
            allow_lineage=stage.allow_lineage,
            candidate_pools_by_skill=pools_by_skill,
            max_links_by_skill=max_links_by_skill,
            audit_passives=exhaustive_passives_here,
            audit_2swap_supports=config.enable_2swap_supports,
            top_m_2swap=config.audit_top_m_2swap if config.enable_2swap_supports else None,
            tol=1e-6,
            deadline=cert_deadline,
        )
        if audit.is_provably_local_optimum or (not exhaustive_passives_here and not audit.improving_support_swaps):
            break
        applied = False
        if audit.improving_passive_swaps:
            u_lbl, v_lbl, _ = audit.improving_passive_swaps[0]
            n_sh, n_w1, n_w2 = _apply_passive_swap_lbl(cur_sh, cur_w1, cur_w2, u_lbl, v_lbl)
            cand_out = _apply_polish_tuple(n_sh, n_w1, n_w2, cur_bars, {})
            if cand_out is not None:
                cur_sh, cur_w1, cur_w2 = n_sh, n_w1, n_w2
                cur_st, cur_res = cand_out
                applied = True
        elif audit.improving_support_swaps:
            sk_name, new_sups, _ = audit.improving_support_swaps[0]
            new_bars = {**cur_bars, sk_name: tuple(new_sups)}
            cand_out = _apply_polish_tuple(cur_sh, cur_w1, cur_w2, new_bars, {})
            if cand_out is not None:
                cur_bars = new_bars
                cur_st, cur_res = cand_out
                applied = True
        if not applied:
            break
        if config.mode == "full":
            _converge_passives_and_1swap()

    return cur_st, cur_res, audit


# ===========================================================================
# 6. Public Stage & Multi-Stage Global Optimization Entrypoints
# ===========================================================================


def _optimize_secondary_skill_supports(
    state: sim.BuildState,
    config: OptimizerConfig,
) -> tuple[sim.BuildState, sim.SimResult]:
    """Greedily optimize legal non-Spirit supports for secondary skills (Warcry, Mark, Utility, Herald)."""
    stage = state.stage
    max_sups = max(0, stage.max_links - 1)
    if max_sups <= 0:
        return state, sim.evaluate_build_state(state)
    sup_cat = cat._support_catalog()
    non_spirit_pool = tuple(k for k in sup_cat if k not in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS)
    cur_st = state
    cur_res = sim.evaluate_build_state(cur_st)
    for idx, eq in enumerate(cur_st.skills):
        if not eq.enabled or eq.role not in ("warcry", "mark", "utility", "herald"):
            continue
        legal_sups = sks.datamined_legal_supports(
            eq.name,
            char_lv=stage.char_lv,
            max_support_tier=stage.max_support_tier,
            allow_lineage=stage.allow_lineage,
            candidate_pool=non_spirit_pool,
        )
        if not legal_sups:
            continue
        chosen = list(eq.supports)
        while len(chosen) < max_sups:
            best_add: tuple[str, sim.BuildState, sim.SimResult] | None = None
            for sn in legal_sups:
                if sn in chosen:
                    continue
                sks_l = list(cur_st.skills)
                sks_l[idx] = sim.EquippedSkill(
                    name=eq.name,
                    supports=(*chosen, sn),
                    gem_lv=eq.gem_lv,
                    quality=eq.quality,
                    weapon_sets=eq.weapon_sets,
                    role=eq.role,
                    enabled=eq.enabled,
                    is_ascendancy_granted=eq.is_ascendancy_granted,
                    primed=eq.primed,
                    channel_s=eq.channel_s,
                    distance_m=eq.distance_m,
                )
                trial = copy.copy(cur_st)
                trial.skills = tuple(sks_l)
                r = sim.evaluate_build_state(trial)
                if r.legal and _is_strictly_better(r, best_add[2] if best_add else cur_res, tol=1e-5):
                    best_add = (sn, trial, r)
            if best_add is None:
                break
            chosen.append(best_add[0])
            cur_st, cur_res = best_add[1], best_add[2]
    return cur_st, cur_res


def _build_carry_forward_state(
    prev_result: UnifiedStageResult,
    stage: StageSpec,
    config: OptimizerConfig,
    *,
    deadline: float | None = None,
) -> tuple[sim.BuildState, sim.SimResult] | None:
    """Build a legal upgraded carry-forward candidate from ``prev_result.state`` for ``stage`` (candidate #0).

    Monotonically extends ascendancy points (preserving ``prev_st.ascendancy_id``) and regular passives up to
    ``stage.passive_budget``, upgrades rare bases legally when attributes allow, and steps down only offending
    gem levels minimally so a later stage NEVER gets frozen on an earlier act's weapon or gem level.
    """
    prev_st = prev_result.state
    cand = copy.copy(prev_st)
    cand.stage = stage
    cand.items = copy.deepcopy(prev_st.items)
    # Upgrade gem levels legally up to the new stage's `char_lv`
    upgraded_sks: list[sim.EquippedSkill] = []
    for eq in prev_st.skills:
        new_lv = max(eq.gem_lv, _max_gem_lv_for_stage(eq.name, stage.char_lv))
        upgraded_sks.append(
            sim.EquippedSkill(
                name=eq.name,
                supports=eq.supports,
                gem_lv=new_lv,
                quality=eq.quality if stage.is_campaign else max(eq.quality, 20),
                weapon_sets=eq.weapon_sets,
                role=eq.role,
                enabled=eq.enabled,
                is_ascendancy_granted=eq.is_ascendancy_granted,
                primed=eq.primed,
                channel_s=eq.channel_s,
                distance_m=eq.distance_m,
            )
        )
    cand.skills = tuple(upgraded_sks)

    # 1) Spend any newly unlocked ascendancy points monotonically (preserving chosen ascendancy class!)
    if stage.asc_pts > _non_start_asc_count(cand.asc_nodes) and cand.spec.allowed_ascendancies:
        if cand.ascendancy_id:
            all_subs = _ascendancy_subtrees(cand.ascendancy_id, stage.asc_pts)
            prev_an = set(cand.asc_nodes)
            mono_subs = [s for s in all_subs if prev_an.issubset(set(s))]
            if mono_subs:
                best_asc_st: sim.BuildState | None = None
                best_asc_res: sim.SimResult | None = None
                for sub in mono_subs[: (8 if config.mode == "fast" else len(mono_subs))]:
                    t_st = copy.copy(cand)
                    t_st.asc_nodes = sub
                    t_res = sim.evaluate_build_state(t_st)
                    if best_asc_res is None or _is_strictly_better(t_res, best_asc_res, tol=0.0):
                        best_asc_st, best_asc_res = t_st, t_res
                if best_asc_st is not None:
                    cand = best_asc_st
        else:
            cand_asc, _ = _optimize_ascendancy(cand, config, prev_result=prev_result, deadline=deadline)
            if _non_start_asc_count(cand_asc.asc_nodes) >= _non_start_asc_count(cand.asc_nodes):
                cand = cand_asc

    # 2) Spend any newly unlocked passive budget monotonically (keeping prev shared/WS1/WS2 intact & hygiene-clean!)
    cur_tot_pts = len(cand.shared_nodes) + max(len(cand.ws1_nodes), len(cand.ws2_nodes), len(cand.ws3_nodes))
    if cur_tot_pts < stage.passive_budget:
        graph, node_stats = _preparsed_tree_node_stats(
            cand.spec.class_name,
            cand.ascendancy_id,
            cand.spec.tree_root,
            cand.spec.build_id,
            cand.spec.allowed_weapon_classes,
        )
        fb_w = {
            nid: sum(v for k, v in d.items() if not k.startswith("downside_") and v > 0)
            for nid, d in node_stats.items()
        }
        dead_nodes = dead_archetype_node_ids(cand.spec, cand.skills)
        ws_lock_set = set(cand.ws1_nodes) | set(cand.ws2_nodes) | set(cand.ws3_nodes)
        forb = (set(scoring.BANNED_PLAYFEEL_KEYSTONES) | set(dead_nodes) | ws_lock_set) - set(cand.shared_nodes)
        if stage.act_num == 1:
            forb.update(nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket"))
        target_shared = max(
            len(cand.shared_nodes),
            stage.passive_budget - max(len(cand.ws1_nodes), len(cand.ws2_nodes), len(cand.ws3_nodes)),
        )
        grown_sh = _enforce_clean_hygiene(
            list(cand.shared_nodes),
            graph,
            cand.spec.tree_root,
            target_shared,
            fb_w,
            required_nodes=cand.shared_nodes,
            forbidden_nodes=forb,
            max_sockets=0 if stage.act_num == 1 else None,
        )
        cand = copy.copy(cand)
        cand.shared_nodes = tuple(grown_sh)
        cand.travel_map = _plan_travel_map_for_state(
            cand,
            prev_travel_map=prev_st.travel_map,
            lock_prev_travel=(stage.max_respec_from_prev == 0),
            max_travel_flips=(
                stage.max_respec_from_prev
                if (stage.max_respec_from_prev is not None and stage.max_respec_from_prev > 0)
                else None
            ),
            attr_safety_margin=config.attr_safety_margin,
        )

    # 3) Upgrade rare weapon base legally up to current stage ilvl_cap when attributes allow!
    arch_cf = str(
        prev_result.search_metadata.get("selected_armour_archetype") or cand.spec.default_armour_archetypes[0]
    )
    max_eq_lv = min(stage.ilvl_cap, stage.char_lv)
    cur_res_pre = sim.evaluate_build_state(cand)
    if any("attributes (" in v for v in cur_res_pre.violations):
        cur_s = min(cur_res_pre.ws1_stats.strength, cur_res_pre.ws2_stats.strength)
        cur_d = min(cur_res_pre.ws1_stats.dexterity, cur_res_pre.ws2_stats.dexterity)
        cur_i = min(cur_res_pre.ws1_stats.intelligence, cur_res_pre.ws2_stats.intelligence)
        cand = _fit_gem_levels_to_attrs(cand, cur_s=cur_s, cur_d=cur_d, cur_i=cur_i, margin=0)
        cur_res_pre = sim.evaluate_build_state(cand)

    w1_cur = cand.items.get("Weapon1")
    if w1_cur is not None and w1_cur.rarity == "Rare":
        cur_s = min(cur_res_pre.ws1_stats.strength, cur_res_pre.ws2_stats.strength)
        cur_d = min(cur_res_pre.ws1_stats.dexterity, cur_res_pre.ws2_stats.dexterity)
        cur_i = min(cur_res_pre.ws1_stats.intelligence, cur_res_pre.ws2_stats.intelligence)
        for wb in cat.legal_weapon_bases(cand.spec.allowed_weapon_classes, max_eq_lv)[:6]:
            if wb.req_str <= cur_s and wb.req_dex <= cur_d and wb.req_int <= cur_i:
                if wb.base_name != w1_cur.base_name or w1_cur.ilvl < max_eq_lv:
                    trial_it = dict(cand.items)
                    trial_it["Weapon1"] = cat.build_stage_rare_item("Weapon1", wb.base_name, stage, arch_cf)
                    if (
                        "Offhand1" in trial_it
                        and trial_it["Offhand1"].rarity == "Rare"
                        and wb.item_class not in _TWO_HAND_CLASSES
                    ):
                        trial_it["Offhand1"] = cat.build_stage_rare_item("Offhand1", wb.base_name, stage, arch_cf)
                    t_cf = copy.copy(cand)
                    t_cf.items = trial_it
                    r_cf = sim.evaluate_build_state(t_cf)
                    if r_cf.legal and _is_strictly_better(r_cf, cur_res_pre, tol=0.0):
                        cand, cur_res_pre = t_cf, r_cf
                break

    res = cur_res_pre
    if not res.legal:
        # Fallback: keep previous gem levels only if minimal step-down wasn't enough
        cand_same_lv = copy.copy(cand)
        cand_same_lv.skills = prev_st.skills
        res_same = sim.evaluate_build_state(cand_same_lv)
        if res_same.legal:
            return cand_same_lv, res_same
        return None
    return cand, res


def _total_stage_respec(prev_st: sim.BuildState, cur_st: sim.BuildState) -> int:
    """Total respec cost including regular passives, explicit WS1/WS2 transfers, travel flips, and ascendancy removals."""
    prev_all = set(prev_st.shared_nodes) | set(prev_st.ws1_nodes) | set(prev_st.ws2_nodes)
    cur_all = set(cur_st.shared_nodes) | set(cur_st.ws1_nodes) | set(cur_st.ws2_nodes)
    rep = mech.measure_stage_respec(
        prev_all,
        cur_all,
        prev_st.travel_map,
        cur_st.travel_map,
        prev_asc_nodes=prev_st.asc_nodes,
        next_asc_nodes=cur_st.asc_nodes,
        prev_ws1_nodes=set(prev_st.ws1_nodes),
        prev_ws2_nodes=set(prev_st.ws2_nodes),
        next_ws1_nodes=set(cur_st.ws1_nodes),
        next_ws2_nodes=set(cur_st.ws2_nodes),
    )
    return int(rep.respec_points)


def optimize_stage(
    spec: BuildSpec,
    stage: StageSpec,
    *,
    prev_result: UnifiedStageResult | None = None,
    config: OptimizerConfig | None = None,
) -> UnifiedStageResult:
    """Globally optimize a single ``StageSpec`` for any ``BuildSpec`` via fixed-point coordinate search."""
    cfg = config if config is not None else OptimizerConfig.full()
    t0 = time.perf_counter()
    deadline: float | None = (t0 + cfg.stage_time_budget_s) if cfg.stage_time_budget_s is not None else None

    def _phase_deadline(frac_remaining: float) -> float | None:
        if deadline is None:
            return None
        rem = max(0.5, deadline - time.perf_counter())
        return time.perf_counter() + rem * frac_remaining

    # Candidate #0: Legal upgraded carry-forward from previous stage (extended to spend full asc_pts & passive_budget!)
    carry_best: tuple[sim.BuildState, sim.SimResult] | None = None
    if prev_result is not None:
        carry_best = _build_carry_forward_state(prev_result, stage, cfg, deadline=_phase_deadline(0.15))

    # Initialize seed gear + skills from Priority-1 catalog (zero hardcoded build assumptions!)
    weap_bases = cat.legal_weapon_bases(spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv))
    if not weap_bases:
        raise ValueError(f"No legal weapon bases for {spec.build_id} at {stage.name} (ilvl_cap={stage.ilvl_cap})")
    init_arch = (
        str(prev_result.search_metadata.get("selected_armour_archetype") or spec.default_armour_archetypes[0])
        if prev_result is not None
        else spec.default_armour_archetypes[0]
    )
    init_items = _assemble_stage_items(spec, stage, archetype=init_arch, weapon_base=weap_bases[0].base_name)

    # Pre-grow initial passive tree to full `stage.passive_budget` BEFORE outer_rounds so Ascendancy,
    # Active Skills, Spirit, and Gear Beam NEVER evaluate stage-appropriate weapons/gems on a 0-node or stale tree!
    init_asc_id = (
        prev_result.state.ascendancy_id
        if (prev_result is not None and stage.asc_pts > 0 and prev_result.state.ascendancy_id)
        else (spec.allowed_ascendancies[0] if (stage.asc_pts > 0 and spec.allowed_ascendancies) else "")
    )
    init_asc_nodes: tuple[str, ...] = (
        prev_result.state.asc_nodes
        if (
            prev_result is not None
            and stage.max_respec_from_prev is not None
            and stage.asc_pts >= _non_start_asc_count(prev_result.state.asc_nodes)
        )
        else ()
    )
    seed_sh: tuple[str, ...] = (
        prev_result.state.shared_nodes if (prev_result is not None and stage.max_respec_from_prev is not None) else ()
    )
    seed_w1: tuple[str, ...] = (
        prev_result.state.ws1_nodes if (prev_result is not None and stage.max_respec_from_prev == 0) else ()
    )
    seed_w2: tuple[str, ...] = (
        prev_result.state.ws2_nodes if (prev_result is not None and stage.max_respec_from_prev == 0) else ()
    )
    seed_tmap: dict[str, str] = (
        dict(prev_result.state.travel_map)
        if (prev_result is not None and stage.max_respec_from_prev is not None)
        else {}
    )
    # Only pre-grow `seed_sh` when chaining from `prev_result` with a finite respec cap (Acts 2-6, Early, Mid)
    # so stage-appropriate weapons/gems see the extended campaign/mid tree instead of an older smaller tree.
    # On unconstrained stages (Act 1, Late, Chase), let DP grow the tree freely from scratch!
    init_graph, init_ns = _preparsed_tree_node_stats(
        spec.class_name, init_asc_id, spec.tree_root, spec.build_id, spec.allowed_weapon_classes
    )
    if prev_result is not None and stage.max_respec_from_prev is not None:
        init_fb_w = {
            nid: sum(v for k, v in d.items() if not k.startswith("downside_") and v > 0) for nid, d in init_ns.items()
        }
        init_forb = (
            set(scoring.BANNED_PLAYFEEL_KEYSTONES)
            | set(dead_archetype_node_ids(spec, ()))
            | set(seed_w1)
            | set(seed_w2)
        ) - set(seed_sh)
        if stage.act_num == 1:
            init_forb.update(nid for nid, nd in init_graph.eff_nodes.items() if nd.get("isJewelSocket"))
        init_target_sh = max(len(seed_sh), stage.passive_budget - max(len(seed_w1), len(seed_w2)))
        if len(seed_sh) < init_target_sh:
            seed_sh = tuple(
                _enforce_clean_hygiene(
                    list(seed_sh),
                    init_graph,
                    spec.tree_root,
                    init_target_sh,
                    init_fb_w,
                    required_nodes=seed_sh,
                    forbidden_nodes=init_forb,
                    max_sockets=0 if stage.act_num == 1 else None,
                )
            )

    state = sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id=init_asc_id,
        asc_nodes=init_asc_nodes,
        shared_nodes=seed_sh,
        ws1_nodes=seed_w1,
        ws2_nodes=seed_w2,
        travel_map=seed_tmap,
        items=init_items,
        skills=(),
        campaign_choices=prev_result.state.campaign_choices if prev_result is not None else mech.CampaignChoices(),
    )
    state.travel_map = _plan_travel_map_for_state(
        state,
        prev_travel_map=prev_result.state.travel_map if prev_result is not None else None,
        lock_prev_travel=(prev_result is not None and stage.max_respec_from_prev == 0),
        max_travel_flips=(
            stage.max_respec_from_prev
            if (prev_result is not None and stage.max_respec_from_prev is not None and stage.max_respec_from_prev > 0)
            else None
        ),
        attr_safety_margin=cfg.attr_safety_margin,
    )

    graph: tg.TreeGraph | None = init_graph
    node_stats: dict[str, dict[str, float]] = init_ns
    chosen_arch = init_arch
    gear_pool: list[tuple[sim.BuildState, sim.SimResult, str]] = []

    outer_deadline: float | None = t0 + cfg.stage_time_budget_s * 0.55 if cfg.stage_time_budget_s is not None else None

    def _outer_phase_dl(frac: float) -> float | None:
        if outer_deadline is None:
            return None
        rem = max(0.5, outer_deadline - time.perf_counter())
        return time.perf_counter() + rem * frac

    for outer_i in range(max(1, cfg.outer_rounds)):
        if outer_deadline is not None and outer_i > 0 and time.perf_counter() >= outer_deadline:
            break

        # 1. Active skill bar & synergy search (seed first before ascendancy if asc_pts > 0)
        if not state.skills and stage.asc_pts > 0:
            state, _ = _optimize_active_skills(state, cfg)

        # 2. Ascendancy & Weapon Mastery search (strictly respecting campaign continuity & full enumeration!)
        state, _ = _optimize_ascendancy(state, cfg, prev_result=prev_result, deadline=_outer_phase_dl(0.20))

        # 3. Search active skill bar (now seeing ascendancy-granted skills!)
        if not state.skills or cfg.mode == "full" or stage.asc_pts > 0:
            state, _ = _optimize_active_skills(state, cfg)

        # 4. Spirit buff (additive + 30<->30 & 60<->30+30 swaps) + persistent Spirit supports
        state, _ = _optimize_spirit_and_persistent_supports(state, cfg)

        # 5. Orthogonal beam search over weapons, armour archetypes, uniques, runes, WS3 & jewellery
        gear_out = _optimize_gear_beam(
            state,
            cfg,
            prev_travel_map=prev_result.state.travel_map if prev_result is not None else None,
            deadline=_outer_phase_dl(0.35),
            return_pool=(stage.min_pob_ehp > 0.0),
        )
        if len(gear_out) == 4:
            state, _, chosen_arch, gear_pool = gear_out  # type: ignore[misc]
        else:
            state, _, chosen_arch = gear_out  # type: ignore[misc]

        # 6. Exact passive tree + travel attribute planning + WS1/WS2 split + hygiene repair
        state, _, graph, node_stats = _optimize_passive_tree(
            state, cfg, prev_result=prev_result, deadline=_outer_phase_dl(0.50)
        )

        # 7. Stage-legal jewels + Late/Chase Amulet anoints + re-check active skills on the real tree & gear!
        state, _ = _optimize_jewels(state, cfg)
        state, _ = _optimize_anoint(state, cfg, node_stats)
        if cfg.mode == "full" and outer_i == 0:
            state, _ = _optimize_active_skills(state, cfg)

        # 8. Re-run Spirit & persistent Spirit supports + secondary skill supports in full mode
        if cfg.mode == "full" and (outer_deadline is None or time.perf_counter() < outer_deadline):
            state, _ = _optimize_spirit_and_persistent_supports(state, cfg)
            state, _ = _optimize_secondary_skill_supports(state, cfg)
        if stage.require_ele_res_cap:
            state = _repair_late_resistances(state, chosen_arch)

    assert graph is not None
    # Carry-forward candidate #0 comparison BEFORE polish:
    # Only accept a regrown tree over carry_best if it strictly improves (or is required for legality/full budget)!
    if carry_best is not None:
        cf_st, cf_res = carry_best
        cur_pre_res = sim.evaluate_build_state(state)
        cf_hyg1 = ta.audit_attribute_node_hygiene(
            set(cf_st.shared_nodes) | set(cf_st.ws1_nodes), graph.adj, graph.eff_nodes, root=spec.tree_root
        ).is_clean
        cf_hyg2 = ta.audit_attribute_node_hygiene(
            set(cf_st.shared_nodes) | set(cf_st.ws2_nodes), graph.adj, graph.eff_nodes, root=spec.tree_root
        ).is_clean
        if cf_hyg1 and cf_hyg2 and _is_strictly_better(cf_res, cur_pre_res, tol=1e-5):
            # Keep carry_best directly (already extended to full asc_pts & passive_budget!), and polish Spirit!
            state = cf_st
            cf_sp, cf_sp_res = _optimize_spirit_and_persistent_supports(state, cfg)
            if _is_strictly_better(cf_sp_res, cf_res, tol=0.0):
                state = cf_sp
                carry_best = (cf_sp, cf_sp_res)

    # 9. Exact fixed-point support + passive polish & local-optimality certification
    state, final_res, opt_audit = _polish_and_certify_stage(
        state,
        graph,
        node_stats,
        cfg,
        prev_result=prev_result,
        deadline=_phase_deadline(0.85),
    )

    # Post-polish regression guard: NEVER let polish/fresh search score worse than legal full-budget carry_best!
    if carry_best is not None:
        cf_st, cf_res = carry_best
        cf_asc_ok = _non_start_asc_count(cf_st.asc_nodes) >= stage.asc_pts or not spec.allowed_ascendancies
        cf_pts_ok = (len(cf_st.shared_nodes) + max(len(cf_st.ws1_nodes), len(cf_st.ws2_nodes))) >= stage.passive_budget
        if cf_asc_ok and cf_pts_ok and _is_strictly_better(cf_res, final_res, tol=1e-5):
            state, final_res = cf_st, cf_res
            # Re-certify the promoted carry_best cleanly so its StageOptimalityAudit stays complete!
            state, final_res, opt_audit = _polish_and_certify_stage(
                state,
                graph,
                node_stats,
                cfg,
                prev_result=prev_result,
                deadline=deadline,
            )

    # Final Spirit repair / leftover pass (ALWAYS fixes over-reservation if gear/amulet swap lowered Spirit cap!)
    rem_sp = min(final_res.spirit_ledger.unreserved_spirit, final_res.spirit_ws2.unreserved_spirit)
    spirit_bad = not (final_res.spirit_ledger.is_legal and final_res.spirit_ws2.is_legal)
    if spirit_bad or rem_sp >= 10.0 - 1e-6 or not final_res.boss.mana_ok or not final_res.clear.mana_ok:
        state, final_res = _optimize_spirit_and_persistent_supports(state, cfg)

    # Final attribute-deficit guard:
    #   1) Re-plan travel map first (strictly respecting remaining respec flips!)
    #   2) On Late/Chase, add missing attribute suffix on a rare Ring/Gloves/Belt if still short
    #   3) Step down over-req rare bases (Campaign/Early/Mid), then gem levels if still short!
    if any("attributes (" in v for v in final_res.violations):
        lock_prev_fin = bool(prev_result is not None and stage.max_respec_from_prev == 0)
        prev_tmap_fin = prev_result.state.travel_map if prev_result is not None else None
        max_flips_fin: int | None = None
        if prev_result is not None and stage.max_respec_from_prev is not None and stage.max_respec_from_prev > 0:
            base_nf = copy.copy(state)
            all_cur_s = set(state.shared_nodes) | set(state.ws1_nodes) | set(state.ws2_nodes)
            base_nf.travel_map = {k: v for k, v in (prev_tmap_fin or {}).items() if k in all_cur_s}
            non_flip_used = _total_stage_respec(prev_result.state, base_nf)
            max_flips_fin = max(0, int(stage.max_respec_from_prev) - non_flip_used)

        # Step 1: Re-plan travel attributes to cover post-polish skill/support reqs
        state = copy.copy(state)
        state.travel_map = _plan_travel_map_for_state(
            state,
            prev_travel_map=prev_tmap_fin,
            lock_prev_travel=lock_prev_fin or (max_flips_fin == 0),
            max_travel_flips=max_flips_fin,
            attr_safety_margin=cfg.attr_safety_margin,
        )
        final_res = sim.evaluate_build_state(state)

        # Step 1b: Enable Act 4+ attribute tattoos & Stellar Amulet (+6 STR/DEX/INT) if still short!
        if any("attributes (" in v for v in final_res.violations):
            req_s_f, req_d_f, req_i_f = _calc_required_attrs(state)
            cc_cur = state.campaign_choices
            if stage.act_num is None or stage.act_num >= 4:
                state = copy.copy(state)
                state.campaign_choices = mech.CampaignChoices(
                    clan_relic=cc_cur.clan_relic,
                    venom_draught=cc_cur.venom_draught,
                    karui_lesson=cc_cur.karui_lesson,
                    tattoo_ngamahu="str"
                    if min(final_res.ws1_stats.strength, final_res.ws2_stats.strength) < req_s_f
                    else cc_cur.tattoo_ngamahu,
                    tattoo_tasalio="int"
                    if min(final_res.ws1_stats.intelligence, final_res.ws2_stats.intelligence) < req_i_f
                    else cc_cur.tattoo_tasalio,
                    tattoo_tawhoa="dex"
                    if min(final_res.ws1_stats.dexterity, final_res.ws2_stats.dexterity) < req_d_f
                    else cc_cur.tattoo_tawhoa,
                    goddess_of_justice=cc_cur.goddess_of_justice,
                )
                final_res = sim.evaluate_build_state(state)
            if (
                any("attributes (" in v for v in final_res.violations)
                and "Amulet1" in state.items
                and state.items["Amulet1"].rarity == "Rare"
                and state.items["Amulet1"].base_name != "Stellar Amulet"
                and cat.get_base_def("Stellar Amulet").req_lv <= min(stage.ilvl_cap, stage.char_lv)
            ):
                am_old = state.items["Amulet1"]
                trial_am = copy.copy(state)
                trial_am.items = {
                    **state.items,
                    "Amulet1": cat.build_stage_rare_item(
                        "Amulet1",
                        "Stellar Amulet",
                        stage,
                        chosen_arch,
                        anoint_node=am_old.anoint_node,
                        anoint_name=am_old.anoint_name,
                    ),
                }
                r_am = sim.evaluate_build_state(trial_am)
                if len(r_am.violations) <= len(final_res.violations):
                    state, final_res = trial_am, r_am

        # Step 2: On Late/Chase, inject needed attribute suffix on rare jewellery/gloves while keeping Ele Res >= 75%
        if any("attributes (" in v for v in final_res.violations) and stage.tier not in rp.GENERIC_ONLY_RARE_TIERS:
            req_s_f, req_d_f, req_i_f = _calc_required_attrs(state)
            gaps_attr = [
                ("str", req_s_f - min(final_res.ws1_stats.strength, final_res.ws2_stats.strength)),
                ("dex", req_d_f - min(final_res.ws1_stats.dexterity, final_res.ws2_stats.dexterity)),
                ("int", req_i_f - min(final_res.ws1_stats.intelligence, final_res.ws2_stats.intelligence)),
            ]
            need_tags = [k for k, g in sorted(gaps_attr, key=lambda x: -x[1]) if g > 0]
            if need_tags:
                for sl in ("Ring2", "Ring1", "Gloves1", "Amulet1"):
                    it = state.items.get(sl)
                    if it is None or it.rarity != "Rare":
                        continue
                    trial_st = copy.copy(state)
                    trial_st.items = {
                        **state.items,
                        sl: cat.build_stage_rare_item(
                            sl,
                            it.base_name,
                            stage,
                            chosen_arch,
                            augments=it.augments,
                            suffix_tags=(*need_tags[:2], "all_ele_res"),
                            anoint_node=it.anoint_node,
                            anoint_name=it.anoint_name,
                        ),
                    }
                    if stage.require_ele_res_cap:
                        trial_st = _repair_late_resistances(trial_st, chosen_arch)
                    r_t = sim.evaluate_build_state(trial_st)
                    old_attr_v = sum(1 for v in final_res.violations if "attributes (" in v)
                    new_attr_v = sum(1 for v in r_t.violations if "attributes (" in v)
                    if new_attr_v < old_attr_v and len(r_t.violations) <= len(final_res.violations):
                        state, final_res = trial_st, r_t
                    if not any("attributes (" in v for v in final_res.violations):
                        break

        cur_s = min(final_res.ws1_stats.strength, final_res.ws2_stats.strength)
        cur_d = min(final_res.ws1_stats.dexterity, final_res.ws2_stats.dexterity)
        cur_i = min(final_res.ws1_stats.intelligence, final_res.ws2_stats.intelligence)
        max_eq_lv = min(stage.ilvl_cap, stage.char_lv)

        # Step 3: Step down any rare armour/weapon base whose Str/Dex/Int req exceeds current pool
        if any("attributes (" in v for v in final_res.violations):
            new_items = dict(state.items)
            gear_fixed = False
            for sl, it in list(new_items.items()):
                if it.rarity != "Rare":
                    continue
                if it.req_str <= cur_s and it.req_dex <= cur_d and it.req_int <= cur_i:
                    continue
                bdef = cat.get_base_def(it.base_name)
                if bdef.item_class in im.WEAPON_CLASSES:
                    alts = [
                        b
                        for b in cat.legal_weapon_bases(spec.allowed_weapon_classes, max_eq_lv)
                        if b.req_str <= cur_s and b.req_dex <= cur_d and b.req_int <= cur_i
                    ]
                else:
                    alts = [
                        b
                        for b in cat.legal_armour_bases(sl, chosen_arch, max_eq_lv)
                        if b.req_str <= cur_s and b.req_dex <= cur_d and b.req_int <= cur_i
                    ]
                    if not alts:
                        alts = [
                            b
                            for a_fb in ALL_ARMOUR_ARCHETYPES
                            for b in cat.legal_armour_bases(sl, a_fb, max_eq_lv)
                            if b.req_str <= cur_s and b.req_dex <= cur_d and b.req_int <= cur_i
                        ]
                if alts:
                    step_suffs = (
                        ("fire_res", "cold_res", "chaos_res") if stage.tier not in rp.GENERIC_ONLY_RARE_TIERS else ()
                    )
                    new_items[sl] = cat.build_stage_rare_item(
                        sl,
                        alts[0].base_name,
                        stage,
                        chosen_arch,
                        augments=it.augments,
                        suffix_tags=step_suffs,
                    )
                    gear_fixed = True
            if gear_fixed:
                state = copy.copy(state)
                state.items = new_items
                if stage.require_ele_res_cap:
                    state = _repair_late_resistances(state, chosen_arch)
                final_res = sim.evaluate_build_state(state)

        # Step 4: Drop global-support-attr-causing support gems OR step down offending gem levels!
        for _ in range(16):
            if not any("attributes (" in v for v in final_res.violations):
                break
            cur_s = min(final_res.ws1_stats.strength, final_res.ws2_stats.strength)
            cur_d = min(final_res.ws1_stats.dexterity, final_res.ws2_stats.dexterity)
            cur_i = min(final_res.ws1_stats.intelligence, final_res.ws2_stats.intelligence)
            bar_entries = [
                gm.SkillBarEntry(
                    name=eq.name,
                    supports=eq.supports,
                    level=max(cat.load_skill_spec(eq.name).min_level, min(21, eq.gem_lv)),
                    quality=eq.quality,
                    enabled=eq.enabled,
                    is_ascendancy_granted=eq.is_ascendancy_granted,
                    weapon_sets=eq.weapon_sets,
                )
                for eq in state.skills
            ]
            gs1, gd1, gi1 = gm.calc_global_support_reqs(bar_entries, weapon_set=1)
            gs2, gd2, gi2 = gm.calc_global_support_reqs(bar_entries, weapon_set=2)
            global_short = (max(gs1, gs2) > cur_s) or (max(gd1, gd2) > cur_d) or (max(gi1, gi2) > cur_i)

            if global_short:
                # Drop a single support gem contributing to the short attribute
                short_attr = "dex" if max(gd1, gd2) > cur_d else ("int" if max(gi1, gi2) > cur_i else "str")
                dropped_s = False
                for idx_e, eq in enumerate(state.skills):
                    for s_idx, sn in enumerate(eq.supports):
                        smeta = gm.get_gem_meta(sn)
                        req_flag = (
                            (short_attr == "dex" and smeta.support_req_dex > 0)
                            or (short_attr == "int" and smeta.support_req_int > 0)
                            or (short_attr == "str" and smeta.support_req_str > 0)
                        )
                        if req_flag or not dropped_s:
                            if not req_flag:
                                continue
                            sks_l = list(state.skills)
                            sks_l[idx_e] = sim.EquippedSkill(
                                name=eq.name,
                                supports=tuple(x for j, x in enumerate(eq.supports) if j != s_idx),
                                gem_lv=eq.gem_lv,
                                quality=eq.quality,
                                weapon_sets=eq.weapon_sets,
                                role=eq.role,
                                enabled=eq.enabled,
                                is_ascendancy_granted=eq.is_ascendancy_granted,
                            )
                            state = copy.copy(state)
                            state.skills = tuple(sks_l)
                            final_res = sim.evaluate_build_state(state)
                            dropped_s = True
                            break
                    if dropped_s:
                        break
                if dropped_s:
                    continue

            lowered = False
            new_sks: list[sim.EquippedSkill] = []
            for eq in state.skills:
                sp_g = cat.load_skill_spec(eq.name)
                if eq.gem_lv > sp_g.min_level and eq.gem_lv > 1:
                    new_sks.append(
                        sim.EquippedSkill(
                            name=eq.name,
                            supports=eq.supports,
                            gem_lv=eq.gem_lv - 1,
                            quality=eq.quality,
                            weapon_sets=eq.weapon_sets,
                            role=eq.role,
                            enabled=eq.enabled,
                            is_ascendancy_granted=eq.is_ascendancy_granted,
                        )
                    )
                    lowered = True
                else:
                    new_sks.append(eq)
            if not lowered:
                # Drop a non-primary skill whose min_level requirement exceeds current attributes
                dropped_opt = False
                for idx_e, eq in enumerate(state.skills):
                    if eq.role in ("boss",):
                        continue
                    sp_g = cat.load_skill_spec(eq.name)
                    # Check if dropping this optional skill reduces attribute violations
                    trial_drop = copy.copy(state)
                    trial_drop.skills = tuple(x for j, x in enumerate(state.skills) if j != idx_e)
                    r_drop = sim.evaluate_build_state(trial_drop)
                    old_av = sum(1 for v in final_res.violations if "attributes (" in v)
                    new_av = sum(1 for v in r_drop.violations if "attributes (" in v)
                    if new_av < old_av:
                        state, final_res = trial_drop, r_drop
                        dropped_opt = True
                        break
                if not dropped_opt:
                    break
                continue
            state = copy.copy(state)
            state.skills = tuple(new_sks)
            state.travel_map = _plan_travel_map_for_state(
                state,
                prev_travel_map=prev_tmap_fin,
                lock_prev_travel=lock_prev_fin,
                max_travel_flips=max_flips_fin,
                attr_safety_margin=cfg.attr_safety_margin,
            )
            final_res = sim.evaluate_build_state(state)

        # After attr repair, backfill any primary skill left with unused links using legal attribute-safe supports!
        max_sups_bf = max(0, stage.max_links - 1)
        if final_res.legal and max_sups_bf > 0:
            sup_cat_bf = cat._support_catalog()
            all_sups_bf = tuple(sup_cat_bf.keys())
            for idx_e, eq in enumerate(state.skills):
                if not eq.enabled or eq.role not in ("boss", "clear") or len(eq.supports) >= max_sups_bf:
                    continue
                legal_bf = sks.datamined_legal_supports(
                    eq.name,
                    char_lv=stage.char_lv,
                    max_support_tier=stage.max_support_tier,
                    allow_lineage=stage.allow_lineage,
                    candidate_pool=all_sups_bf,
                )
                chosen_bf = list(eq.supports)
                while len(chosen_bf) < max_sups_bf:
                    best_bf: tuple[str, sim.BuildState, sim.SimResult] | None = None
                    for sn in legal_bf:
                        if sn in chosen_bf:
                            continue
                        sks_l = list(state.skills)
                        sks_l[idx_e] = sim.EquippedSkill(
                            name=eq.name,
                            supports=(*chosen_bf, sn),
                            gem_lv=eq.gem_lv,
                            quality=eq.quality,
                            weapon_sets=eq.weapon_sets,
                            role=eq.role,
                            enabled=eq.enabled,
                            is_ascendancy_granted=eq.is_ascendancy_granted,
                            primed=eq.primed,
                            channel_s=eq.channel_s,
                            distance_m=eq.distance_m,
                        )
                        tr_bf = copy.copy(state)
                        tr_bf.skills = tuple(sks_l)
                        r_bf = sim.evaluate_build_state(tr_bf)
                        if r_bf.legal and _is_strictly_better(r_bf, best_bf[2] if best_bf else final_res, tol=1e-5):
                            best_bf = (sn, tr_bf, r_bf)
                    if best_bf is None:
                        break
                    chosen_bf.append(best_bf[0])
                    state, final_res = best_bf[1], best_bf[2]

    # Final tree hygiene guarantee: 0 DEAD_ATTRIBUTE_LEAF on BOTH WS1 and WS2!
    h_ws1 = ta.audit_attribute_node_hygiene(
        set(state.shared_nodes) | set(state.ws1_nodes), graph.adj, graph.eff_nodes, root=spec.tree_root
    )
    h_ws2 = ta.audit_attribute_node_hygiene(
        set(state.shared_nodes) | set(state.ws2_nodes), graph.adj, graph.eff_nodes, root=spec.tree_root
    )
    if not (h_ws1.is_clean and h_ws2.is_clean):
        lock_prev_h = bool(prev_result is not None and stage.max_respec_from_prev == 0)
        req_h: set[str] = set(prev_result.state.shared_nodes) if lock_prev_h else set()
        req_h.update(str(sid) for sid in state.jewels)
        forb_h = (set(scoring.BANNED_PLAYFEEL_KEYSTONES) | set(dead_archetype_node_ids(spec, state.skills))) - req_h
        if stage.act_num == 1:
            forb_h.update(nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket"))
        fb_w = {
            nid: sum(v for k, v in d.items() if not k.startswith("downside_") and v > 0)
            for nid, d in node_stats.items()
        }
        cleaned_sh = _enforce_clean_hygiene(
            list(state.shared_nodes),
            graph,
            spec.tree_root,
            stage.passive_budget,
            fb_w,
            required_nodes=req_h,
            forbidden_nodes=forb_h,
            max_sockets=0 if stage.act_num == 1 else None,
        )
        state = copy.copy(state)
        state.shared_nodes = tuple(cleaned_sh)
        state.ws1_nodes = ()
        state.ws2_nodes = ()
        state.travel_map = _plan_travel_map_for_state(
            state,
            prev_travel_map=prev_result.state.travel_map if prev_result is not None else None,
            lock_prev_travel=lock_prev_h,
            max_travel_flips=(
                stage.max_respec_from_prev
                if (
                    prev_result is not None
                    and stage.max_respec_from_prev is not None
                    and stage.max_respec_from_prev > 0
                )
                else None
            ),
            attr_safety_margin=cfg.attr_safety_margin,
        )
        final_res = sim.evaluate_build_state(state)
        opt_audit = None

    # If Late/Chase estimated PoB EHP is still below stage floor (e.g. after fast-mode gear/attr touchup),
    # promote the highest-EHP legal candidate from `gear_pool` (with fresh travel_map!) before live PoB2 verification!
    if stage.min_pob_ehp > 0.0 and final_res.pob_ehp_est < stage.min_pob_ehp:
        ehp_cands: list[tuple[sim.BuildState, str]] = [(alt_st, alt_arch) for alt_st, _, alt_arch in gear_pool]
        # Also test assembling a clean defensive `ev_es` / `es` loadout with current weapon if pool lacked one
        cur_w = state.items.get("Weapon1")
        if cur_w is not None:
            for fb_arch in ("ev_es", "es", "ar_es"):
                fb_st = copy.copy(state)
                fb_st.items = _assemble_stage_items(
                    spec,
                    stage,
                    archetype=fb_arch,
                    weapon_base=cur_w.base_name,
                    dual_wield=("Offhand1" in state.items),
                    anoint_node=state.anoint_node,
                    anoint_name=state.items.get("Amulet1").anoint_name if "Amulet1" in state.items else None,
                    rune_profile="chaos_focus" if stage.tier == "late" else "life_focus",
                )
                ehp_cands.append((fb_st, fb_arch))
        for alt_st, alt_arch in ehp_cands:
            trial_st = copy.copy(state)
            trial_st.items = copy.deepcopy(alt_st.items)
            if stage.require_ele_res_cap:
                trial_st = _repair_late_resistances(trial_st, alt_arch)
            trial_st.travel_map = _plan_travel_map_for_state(
                trial_st,
                attr_safety_margin=cfg.attr_safety_margin,
                use_progression_planner=True,
            )
            trial_res = sim.evaluate_build_state(trial_st)
            if trial_res.legal and trial_res.pob_ehp_est >= stage.min_pob_ehp:
                state, final_res, chosen_arch = trial_st, trial_res, alt_arch
                break

    # Optional live headless PoB2 v0.26.0 dual-set EHP feedback loop (Late/Chase in `full` mode when PoB2 env present!)
    pob_ehp_ws1: float | None = None
    pob_ehp_ws2: float | None = None
    pob2_version: str | None = None
    if stage.min_pob_ehp > 0.0 and cfg.use_live_pob_feedback:
        from sebbuild_poe2.core import ehp_gate
        from sebbuild_poe2.unified import export as uexp

        if ehp_gate.has_live_pob_ehp_env():
            tier_k = stage.tier

            def _measure_single_stage(cand_st: sim.BuildState, cand_res: sim.SimResult) -> tuple[float, float] | None:
                try:
                    tmp_sr = UnifiedStageResult(
                        stage_num=stage.stage_num,
                        stage_name=stage.name,
                        state=cand_st,
                        sim=cand_res,
                    )
                    tmp_pack = UnifiedBuildResults(spec=spec, stages={stage.stage_num: tmp_sr})
                    dual = uexp.verify_dual_weapon_set_pob_ehp(tmp_pack, enforce_floors=False)
                    w1_v = float(dual["ws1"][tier_k])
                    w2_v = float(dual["ws2"][tier_k])
                    return (w1_v, w2_v)
                except (ValueError, RuntimeError, OSError, KeyError):
                    return None

            m_live = _measure_single_stage(state, final_res)
            if m_live is not None:
                pob_ehp_ws1, pob_ehp_ws2 = m_live
                pob2_version = "v0.26.0"
                # If below floor (`>= 12000` Late, `> 15000` Chase), promote a higher-defense legal candidate from gear_pool!
                floor_ok = (
                    (min(pob_ehp_ws1, pob_ehp_ws2) > stage.min_pob_ehp)
                    if tier_k == "chase"
                    else (min(pob_ehp_ws1, pob_ehp_ws2) >= stage.min_pob_ehp)
                )
                if not floor_ok and gear_pool:
                    for alt_st, _, alt_arch in gear_pool:
                        if deadline is not None and time.perf_counter() >= deadline:
                            break
                        trial_st = copy.copy(state)
                        trial_st.items = copy.deepcopy(alt_st.items)
                        if stage.require_ele_res_cap:
                            trial_st = _repair_late_resistances(trial_st, alt_arch)
                        trial_res = sim.evaluate_build_state(trial_st)
                        if not trial_res.legal:
                            continue
                        alt_live = _measure_single_stage(trial_st, trial_res)
                        if alt_live is None:
                            continue
                        alt_min = min(alt_live[0], alt_live[1])
                        cur_min = min(pob_ehp_ws1, pob_ehp_ws2)
                        if alt_min > cur_min + 100.0:
                            state, final_res, chosen_arch = trial_st, trial_res, alt_arch
                            pob_ehp_ws1, pob_ehp_ws2 = alt_live
                            opt_audit = None
                            if (alt_min > stage.min_pob_ehp) if tier_k == "chase" else (alt_min >= stage.min_pob_ehp):
                                break

    # Keep fast-mode audit baseline synced with final post-Spirit/attr/hygiene touchup state
    if opt_audit is not None and not opt_audit.passive_audit_complete and cfg.mode == "fast":
        opt_audit = ep.StageOptimalityAudit(
            stage_name=opt_audit.stage_name,
            baseline_score=float(final_res.objective),
            checked_passive_1for1=opt_audit.checked_passive_1for1,
            checked_support_1swap=opt_audit.checked_support_1swap,
            checked_support_2swap=opt_audit.checked_support_2swap,
            checked_discrete=opt_audit.checked_discrete,
            improving_passive_swaps=opt_audit.improving_passive_swaps,
            improving_support_swaps=opt_audit.improving_support_swaps,
            improving_discrete_swaps=opt_audit.improving_discrete_swaps,
            passive_audit_complete=False,
            support_audit_complete=opt_audit.support_audit_complete,
        )
    if (
        cfg.run_optimality_audit
        and cfg.mode == "full"
        and (cfg.stage_time_budget_s is None or cfg.stage_time_budget_s >= 60.0)
    ):
        need_recert = (
            opt_audit is None
            or not opt_audit.passive_audit_complete
            or not opt_audit.support_audit_complete
            or not opt_audit.is_provably_local_optimum
            or abs(float(final_res.objective) - float(opt_audit.baseline_score)) > 1e-4
        )
        if need_recert:
            state, final_res, opt_audit = _polish_and_certify_stage(
                state,
                graph,
                node_stats,
                cfg,
                prev_result=prev_result,
                deadline=deadline,
            )
    elif (
        cfg.run_optimality_audit
        and opt_audit is not None
        and opt_audit.passive_audit_complete
        and not opt_audit.is_provably_local_optimum
        and (deadline is None or time.perf_counter() < deadline)
    ):
        state, final_res, opt_audit = _polish_and_certify_stage(
            state,
            graph,
            node_stats,
            cfg,
            prev_result=prev_result,
            deadline=deadline,
        )

    respec_from_prev: int | None = None
    if prev_result is not None:
        respec_from_prev = _total_stage_respec(prev_result.state, state)

    elapsed = round(time.perf_counter() - t0, 3)
    return UnifiedStageResult(
        stage_num=stage.stage_num,
        stage_name=stage.name,
        state=state,
        sim=final_res,
        optimality_audit=opt_audit,
        search_metadata={
            "mode": cfg.mode,
            "seed": cfg.seed,
            "elapsed_s": elapsed,
            "selected_armour_archetype": chosen_arch,
            "ws_point_cap": ws_point_cap_for_stage(stage, state.asc_nodes),
            "respec_from_prev": respec_from_prev,
        },
        pob_ehp_ws1=pob_ehp_ws1,
        pob_ehp_ws2=pob_ehp_ws2,
        pob2_version=pob2_version,
    )


def _resolve_stage_selection(spec: BuildSpec, stages: Sequence[int | str] | None) -> list[StageSpec]:
    if stages is None:
        return list(spec.stages)
    out: list[StageSpec] = []
    seen: set[int] = set()
    for key in stages:
        if isinstance(key, str):
            norm = key.strip().lower().replace("_", " ")
            if norm.startswith("act") and len(norm) >= 4 and norm[3:].strip().isdigit():
                st = spec.stage(int(norm[3:].strip()))
            else:
                st = spec.stage(norm)
        else:
            st = spec.stage(int(key))
        if st.stage_num not in seen:
            seen.add(st.stage_num)
            out.append(st)
    out.sort(key=lambda s: s.stage_num)
    return out


def optimize_build(
    spec: BuildSpec,
    *,
    stages: Sequence[int | str] | None = None,
    config: OptimizerConfig | None = None,
) -> UnifiedBuildResults:
    """Optimize all selected stages of ``spec`` in order with monotonic campaign & bounded respec progression."""
    cfg = config if config is not None else OptimizerConfig.full()
    selected = _resolve_stage_selection(spec, stages)
    results_by_num: dict[int, UnifiedStageResult] = {}
    prev: UnifiedStageResult | None = None
    for st in selected:
        # Only enforce prev_result respec coupling when transitioning from an immediately preceding or earlier stage
        use_prev = prev if (prev is not None and (st.is_campaign or prev.stage_num == st.stage_num - 1)) else None
        sr = optimize_stage(spec, st, prev_result=use_prev, config=cfg)
        results_by_num[st.stage_num] = sr
        prev = sr

    return UnifiedBuildResults(
        spec=spec,
        stages=results_by_num,
        config_summary=cfg.to_dict(),
    )
