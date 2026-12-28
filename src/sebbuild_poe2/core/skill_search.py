"""Unified data-driven skill-bar & multi-skill 1+2-swap support optimizer for PoE2 1.0+.

Single central source of truth shared by Monk Dagger, Master at Arms Sword, and future builds:
  1. ``datamined_legal_supports`` — derives legal supports directly from ``core.gem_meta``
     (PoE2 1.0+ datamine dumps), enforcing ``tier <= max_support_tier``, ``min_level <= char_lv``,
     ``is_lineage`` legality (Limit: 1 across the entire build), and exact PoE2DB ``supported_by``
     compatibility instead of hand-maintained per-build support menus.
  2. ``optimize_all_skill_supports_fixed_point`` — runs ``core.support_search.optimize_skill_supports_2swap``
     across EVERY active skill on the bar (main boss, main clear, AND utility/buff/Herald skills)
     in alternating rounds until literally 0 improving 1-swap or 2-swap moves remain.
  3. ``prune_skill_bar_by_value`` — replaces hardcoded ``_prune_seq`` lists with real-simulator
     marginal value pruning whenever a candidate exceeds PoE2's 9 (+1 Unset Ring) skill slot cap.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import support_search as ss
from sebbuild_poe2.core import validators as _V

_TIER_RANK: dict[str, int] = {
    "campaign": 0,
    "act1": 0,
    "act2": 0,
    "act3": 0,
    "act4": 0,
    "act5": 0,
    "act6": 0,
    "early": 1,
    "mid": 2,
    "late": 3,
    "chase": 4,
}


def _tier_rank(tier: str | None) -> int | None:
    if tier is None:
        return None
    norm = "".join(str(tier).strip().lower().split())
    return _TIER_RANK.get(norm)


@functools.lru_cache(maxsize=4)
def _load_lineage_min_tiers(poe2db_dir: Path = _P.POE2DB_DIR) -> dict[str, str]:
    json_fp = poe2db_dir / "lineage_supports_1.0.json"
    if not json_fp.is_file():
        return {}
    payload = json.loads(json_fp.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        return {}
    raw = payload.get("lineage_supports")
    if isinstance(raw, Mapping):
        entries = list(raw.values())
    elif isinstance(raw, list):
        entries = raw
    else:
        entries = payload.get("entries", payload.get("supports", []))
    out: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        name = entry.get("name_en") or entry.get("name")
        min_tier = entry.get("min_tier")
        if name and min_tier:
            out[_V._norm_key(str(name))] = str(min_tier)
    return out


__all__ = [
    "MultiSkillSupportResult",
    "datamined_legal_supports",
    "optimize_all_skill_supports_fixed_point",
    "prune_skill_bar_by_value",
]


@dataclass
class MultiSkillSupportResult:
    """Output of ``optimize_all_skill_supports_fixed_point``."""

    skill_bars: dict[str, tuple[str, ...]]
    score: float
    meta: dict[str, Any] = field(default_factory=dict)
    outer_rounds: int = 0
    total_evals: int = 0
    total_swaps_1: int = 0
    total_swaps_2: int = 0
    converged: bool = False
    per_skill_history: dict[str, list[str]] = field(default_factory=dict)


@functools.lru_cache(maxsize=4)
def _load_lineage_min_tier_ranks(poe2db_dir: Path = _P.POE2DB_DIR) -> dict[str, int]:
    out: dict[str, int] = {}
    for name, min_t in _load_lineage_min_tiers(poe2db_dir).items():
        min_r = _tier_rank(min_t)
        if min_r is not None:
            out[name] = min_r
    return out


@functools.lru_cache(maxsize=64)
def _base_support_candidates(
    char_lv: int,
    max_support_tier: int,
    allow_lineage: bool,
    max_tier_rank: int | None,
) -> tuple[str, ...]:
    catalog = gm.load_all_gem_meta()
    lineage_min_ranks = _load_lineage_min_tier_ranks() if max_tier_rank is not None else {}
    raw_cands: list[str] = []
    seen_names: set[str] = set()
    for meta in catalog.values():
        if not meta.is_support:
            continue
        nm = meta.name
        if nm in seen_names:
            continue
        seen_names.add(nm)
        if meta.is_lineage:
            if not allow_lineage or not _V.is_obtainable_lineage_support(nm):
                continue
            if max_tier_rank is not None:
                min_r = lineage_min_ranks.get(meta.norm_name)
                if min_r is not None and min_r > max_tier_rank:
                    continue
        elif meta.tier is not None and int(meta.tier) > max_support_tier:
            continue
        if meta.min_level is not None and int(meta.min_level) > char_lv:
            continue
        if meta.req_level is not None and int(meta.req_level) > char_lv:
            continue
        raw_cands.append(nm)
    return tuple(raw_cands)


@functools.lru_cache(maxsize=256)
def _cached_legal_pool_for_skill(
    skill_name: str,
    char_lv: int,
    max_support_tier: int,
    allow_lineage: bool,
    max_tier_rank: int | None,
) -> tuple[str, ...]:
    base_cands = _base_support_candidates(char_lv, max_support_tier, allow_lineage, max_tier_rank)
    return tuple(
        ss.legal_support_pool_for_skill(
            skill_name,
            base_cands,
            other_skills_supports=(),
            forbidden_supports=(),
            allow_lineage=allow_lineage,
        )
    )


def datamined_legal_supports(
    skill_name: str,
    *,
    char_lv: int = 98,
    max_support_tier: int = 5,
    allow_lineage: bool = True,
    tier: str | None = None,
    candidate_pool: Iterable[str] | None = None,
    other_skills_supports: Iterable[Sequence[str]] = (),
    forbidden_supports: Iterable[str] = (),
) -> list[str]:
    """Return sorted legal support gem names for ``skill_name`` directly from PoE2 1.0+ datamine metadata.

    When ``candidate_pool`` is provided (e.g., supports explicitly modeled in a build's combat simulator),
    intersects the datamined legal catalog with ``candidate_pool`` while still enforcing strict PoE2DB
    compatibility, character level, support tier, Lineage limit, optional ``tier`` progression gate,
    and Limit-1 uniqueness across skills.
    """
    char_lv_i = int(char_lv)
    max_sup_tier_i = int(max_support_tier)
    max_tier_rank = _tier_rank(tier)

    if candidate_pool is None:
        base_pool = _cached_legal_pool_for_skill(skill_name, char_lv_i, max_sup_tier_i, allow_lineage, max_tier_rank)
        if not other_skills_supports and not forbidden_supports:
            return list(base_pool)
        return ss.legal_support_pool_for_skill(
            skill_name,
            base_pool,
            other_skills_supports=other_skills_supports,
            forbidden_supports=forbidden_supports,
            allow_lineage=allow_lineage,
        )

    catalog = gm.load_all_gem_meta()
    pool_filter = {str(s) for s in candidate_pool}
    lineage_min_ranks = _load_lineage_min_tier_ranks() if max_tier_rank is not None else {}
    raw_cands: list[str] = []
    seen_names: set[str] = set()

    def _lineage_allowed(name: str, norm_name: str) -> bool:
        if not allow_lineage:
            return False
        if not _V.is_obtainable_lineage_support(name):
            return False
        if max_tier_rank is not None:
            min_r = lineage_min_ranks.get(norm_name)
            if min_r is not None and min_r > max_tier_rank:
                return False
        return True

    for meta in catalog.values():
        if not meta.is_support:
            continue
        if meta.name in seen_names:
            continue
        seen_names.add(meta.name)
        if meta.name not in pool_filter:
            continue
        if meta.is_lineage and not _lineage_allowed(meta.name, meta.norm_name):
            continue
        if not meta.is_lineage and meta.tier is not None and int(meta.tier) > max_sup_tier_i:
            continue
        if meta.min_level is not None and int(meta.min_level) > char_lv_i:
            continue
        if meta.req_level is not None and int(meta.req_level) > char_lv_i:
            continue
        raw_cands.append(meta.name)
    # Include any candidate_pool entries whose canonical name uses an alias recognized by `gm.get_gem_meta`
    for nm in sorted(pool_filter):
        if nm in seen_names:
            continue
        try:
            meta = gm.get_gem_meta(nm)
        except KeyError:
            continue
        if not meta.is_support:
            continue
        if meta.is_lineage and not _lineage_allowed(meta.name, meta.norm_name):
            continue
        if not meta.is_lineage and meta.tier is not None and int(meta.tier) > max_sup_tier_i:
            continue
        if meta.min_level is not None and int(meta.min_level) > char_lv_i:
            continue
        if meta.req_level is not None and int(meta.req_level) > char_lv_i:
            continue
        seen_names.add(nm)
        raw_cands.append(nm)

    return ss.legal_support_pool_for_skill(
        skill_name,
        raw_cands,
        other_skills_supports=other_skills_supports,
        forbidden_supports=forbidden_supports,
        allow_lineage=allow_lineage,
    )


def optimize_all_skill_supports_fixed_point(
    initial_bars: Mapping[str, Sequence[str]],
    eval_bars_fn: Callable[[dict[str, tuple[str, ...]]], tuple[float, dict[str, Any]] | None],
    *,
    skill_order: Sequence[str] | None = None,
    eval_bars_batch_fn: Callable[[list[dict[str, tuple[str, ...]]]], list[tuple[float, dict[str, Any]] | None]]
    | None = None,
    char_lv: int = 98,
    max_support_tier: int = 5,
    allow_lineage: bool = True,
    max_links_by_skill: Mapping[str, int] | None = None,
    min_links_by_skill: Mapping[str, int] | None = None,
    candidate_pools_by_skill: Mapping[str, Iterable[str]] | None = None,
    forbidden_by_skill: Mapping[str, Iterable[str]] | None = None,
    enable_2swap: bool = True,
    top_m_2swap: int = 14,
    allow_add_drop: bool = True,
    max_outer_rounds: int = 4,
    max_inner_rounds: int = 8,
    tol: float = 1e-7,
) -> MultiSkillSupportResult:
    """Alternating exact 1-swap + 2-swap support optimization across EVERY skill until true fixed point.

    Runs ``core.support_search.optimize_skill_supports_2swap`` on each skill in ``skill_order``
    (default: all keys in ``initial_bars``), dynamically respecting cross-skill Limit-1 Lineage
    ownership at every step, and repeats until an entire outer cycle achieves 0 improvements.
    """
    bars: dict[str, tuple[str, ...]] = {str(sk): tuple(str(x) for x in sups) for sk, sups in initial_bars.items()}
    order = [str(sk) for sk in (skill_order if skill_order is not None else list(bars.keys())) if str(sk) in bars]
    max_links_map = {str(k): int(v) for k, v in (max_links_by_skill or {}).items()}
    min_links_map = {str(k): int(v) for k, v in (min_links_by_skill or {}).items()}
    pools_map = {str(k): list(v) for k, v in (candidate_pools_by_skill or {}).items()}
    forb_map = {str(k): list(v) for k, v in (forbidden_by_skill or {}).items()}

    init_eval = eval_bars_fn(dict(bars))
    if init_eval is None:
        raise RuntimeError("optimize_all_skill_supports_fixed_point: initial skill bars failed eval_bars_fn!")
    cur_score, cur_meta = float(init_eval[0]), dict(init_eval[1])

    outer_rounds = 0
    total_evals = 1
    total_s1 = 0
    total_s2 = 0
    converged = False
    history: dict[str, list[str]] = {sk: [] for sk in order}

    for _ in range(max_outer_rounds):
        outer_rounds += 1
        improved_outer = False
        for sk in order:
            other_sups = [sups for osk, sups in bars.items() if osk != sk]
            pool_sk = datamined_legal_supports(
                sk,
                char_lv=char_lv,
                max_support_tier=max_support_tier,
                allow_lineage=allow_lineage,
                candidate_pool=pools_map.get(sk),
                other_skills_supports=other_sups,
                forbidden_supports=forb_map.get(sk, ()),
            )
            if not pool_sk:
                continue

            def _eval_one(
                cand_sups: Sequence[str],
                _sk: str = sk,
                _base: dict[str, tuple[str, ...]] = bars,
            ) -> tuple[float, dict[str, Any]] | None:
                trial = dict(_base)
                trial[_sk] = tuple(cand_sups)
                return eval_bars_fn(trial)

            _batch_fn: Callable[[list[tuple[str, ...]]], list[tuple[float, dict[str, Any]] | None]] | None = None
            if eval_bars_batch_fn is not None:

                def _eval_many(
                    cands: list[tuple[str, ...]],
                    _sk: str = sk,
                    _base: dict[str, tuple[str, ...]] = bars,
                ) -> list[tuple[float, dict[str, Any]] | None]:
                    trials = [{**_base, _sk: tuple(c)} for c in cands]
                    return eval_bars_batch_fn(trials)

                _batch_fn = _eval_many

            cur_k = len(bars[sk])
            max_k = max_links_map.get(sk, max(cur_k, 5))
            min_k = min_links_map.get(sk, 0 if allow_add_drop else cur_k)

            sres = ss.optimize_skill_supports_2swap(
                sk,
                bars[sk],
                pool_sk,
                _eval_one,
                max_sockets=max_k,
                min_sockets=min_k,
                other_skills_supports=other_sups,
                eval_batch_fn=_batch_fn,
                enable_2swap=enable_2swap,
                two_swap_top_m=top_m_2swap,
                max_rounds=max_inner_rounds,
                tol=tol,
                allow_drop=allow_add_drop,
            )
            total_evals += int(sres.evals)
            total_s1 += int(sres.swaps_1)
            total_s2 += int(sres.swaps_2)
            if sres.score > cur_score + tol:
                bars[sk] = tuple(sres.supports)
                cur_score = float(sres.score)
                cur_meta = dict(sres.meta)
                history[sk].extend(sres.history)
                improved_outer = True

        if not improved_outer:
            converged = True
            break

    return MultiSkillSupportResult(
        skill_bars=bars,
        score=cur_score,
        meta=cur_meta,
        outer_rounds=outer_rounds,
        total_evals=total_evals,
        total_swaps_1=total_s1,
        total_swaps_2=total_s2,
        converged=converged,
        per_skill_history=history,
    )


def prune_skill_bar_by_value(
    active_skills: Sequence[str],
    eval_skills_fn: Callable[[list[str]], tuple[float, dict[str, Any]] | None],
    *,
    max_slots: int = gm.BASE_SKILL_GEM_SLOTS,
    locked_skills: Iterable[str] = (),
) -> tuple[list[str], float, dict[str, Any]]:
    """Trim an over-cap skill bar down to ``<= max_slots`` by dropping the lowest real-simulator-value skills.

    Replaces hardcoded ``_prune_seq`` priority lists: at each excess slot, evaluates dropping every
    unlocked skill in the real simulator and removes whichever retains the highest objective.
    """
    locked = {str(s) for s in locked_skills}
    cur = [str(s) for s in active_skills]
    while len(cur) > int(max_slots):
        droppable_idxs = [i for i, s in enumerate(cur) if s not in locked]
        if not droppable_idxs:
            raise ValueError(f"Cannot prune {len(cur)} skills to max_slots={max_slots}: all skills are locked!")
        best_next: tuple[float, list[str], dict[str, Any]] | None = None
        for idx in droppable_idxs:
            trial = [*cur[:idx], *cur[idx + 1 :]]
            ev = eval_skills_fn(trial)
            if ev is None:
                continue
            sc, meta = float(ev[0]), dict(ev[1])
            if best_next is None or sc > best_next[0]:
                best_next = (sc, trial, meta)
        if best_next is None:
            raise ValueError(f"prune_skill_bar_by_value: no legal subset of size {len(cur) - 1} survived eval!")
        cur = best_next[1]
        last_score, last_meta = best_next[0], best_next[2]
        if len(cur) <= int(max_slots):
            return cur, last_score, last_meta

    ev0 = eval_skills_fn(cur)
    if ev0 is None:
        raise ValueError("prune_skill_bar_by_value: input skill bar failed eval_skills_fn!")
    return cur, float(ev0[0]), dict(ev0[1])
