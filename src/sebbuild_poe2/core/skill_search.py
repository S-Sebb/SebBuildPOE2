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
import time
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
    if norm not in _TIER_RANK:
        raise ValueError(f"Unknown progression tier {tier!r}; expected one of {sorted(_TIER_RANK)}")
    return _TIER_RANK[norm]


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
                if (min_r is None and lineage_min_ranks) or (min_r is not None and min_r > max_tier_rank):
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


@functools.lru_cache(maxsize=1)
def _all_support_canonical_names() -> frozenset[str]:
    return frozenset(meta.name for meta in gm.load_all_gem_meta().values() if meta.is_support)


@functools.lru_cache(maxsize=1)
def _support_filter_maps() -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(norm_by_name, lineage_by_name)`` for PoE2 1.0+ support gems."""
    norm_by_name: dict[str, str] = {}
    lineage_by_name: dict[str, str] = {}
    for key, meta in gm.load_all_gem_meta().items():
        if meta.is_support:
            norm_by_name[key] = gm.norm_key(key)
            if meta.is_lineage:
                lineage_by_name[key] = meta.name
    return norm_by_name, lineage_by_name


def _filter_validated_supports(
    candidates: Sequence[str],
    *,
    other_skills_supports: Iterable[Sequence[str]],
    forbidden_supports: Iterable[str],
    allow_lineage: bool,
    dedupe_norm: bool,
) -> list[str]:
    """Apply ``forbidden_supports`` + Limit-1 Lineage exclusion (and optional norm dedup) without re-checking host compatibility."""
    norm_by_name, lineage_by_name = _support_filter_maps()
    used_lineage: set[str] = set()
    for sups in other_skills_supports:
        for s in sups:
            if not s:
                continue
            lk = lineage_by_name.get(s) if s in norm_by_name else ss._lineage_key(s)
            if lk is not None:
                used_lineage.add(lk)
    forb: set[str] = set()
    for x in forbidden_supports:
        if x:
            xk = norm_by_name.get(x)
            forb.add(xk if xk is not None else gm.norm_key(x))
    if not dedupe_norm and not forb and not used_lineage:
        return list(candidates)
    if not dedupe_norm:
        if not forb:
            return [
                s
                for s in candidates
                if (lineage_by_name.get(s) if s in norm_by_name else ss._lineage_key(s)) not in used_lineage
            ]
        if not used_lineage:
            return [s for s in candidates if (norm_by_name[s] if s in norm_by_name else gm.norm_key(s)) not in forb]
        return [
            s
            for s in candidates
            if (norm_by_name[s] if s in norm_by_name else gm.norm_key(s)) not in forb
            and (lineage_by_name.get(s) if s in norm_by_name else ss._lineage_key(s)) not in used_lineage
        ]
    out: list[str] = []
    seen: set[str] = set()
    for s in candidates:
        if not s:
            continue
        sk = norm_by_name.get(s)
        if sk is None:
            sk = gm.norm_key(s)
            lk = ss._lineage_key(s)
        else:
            lk = lineage_by_name.get(s)
        if sk in seen or sk in forb:
            continue
        seen.add(sk)
        if lk is not None and (not allow_lineage or lk in used_lineage):
            continue
        out.append(s)
    return out


@functools.lru_cache(maxsize=64)
def _cached_pool_index(pool_tuple: tuple[str, ...]) -> tuple[frozenset[str], tuple[str, ...]]:
    pool_set = frozenset(pool_tuple)
    canon = _all_support_canonical_names()
    aliases = tuple(sorted(pool_set - canon))
    return pool_set, aliases


def _resolve_matched_for_pool(
    skill_name: str,
    char_lv_i: int,
    max_sup_tier_i: int,
    allow_lineage: bool,
    max_tier_rank: int | None,
    pool_filter: frozenset[str],
    alias_cands: tuple[str, ...],
) -> tuple[str, ...]:
    base_pool = _cached_legal_pool_for_skill(skill_name, char_lv_i, max_sup_tier_i, allow_lineage, max_tier_rank)
    matched: list[str] = [nm for nm in base_pool if nm in pool_filter]
    if alias_cands:
        lineage_min_ranks = _load_lineage_min_tier_ranks() if max_tier_rank is not None else {}
        norm_by_name, _ = _support_filter_maps()
        seen_in_matched = set(matched)
        seen_lower = {nm.lower() for nm in matched}
        seen_norms: set[str] | None = None
        extra_raw: list[str] = []
        for nm in alias_cands:
            nm_low = nm.lower()
            if nm in seen_in_matched or nm_low in seen_lower:
                continue
            try:
                meta = gm.get_gem_meta(nm)
            except KeyError:
                continue
            if not meta.is_support:
                continue
            if meta.name in seen_in_matched:
                continue
            if seen_norms is None:
                seen_norms = set()
                for m in matched:
                    if m in norm_by_name:
                        seen_norms.add(norm_by_name[m])
                    else:
                        try:
                            seen_norms.add(gm.get_gem_meta(m).norm_name)
                        except KeyError:
                            pass
            # Deduplicate case-insensitive / alias duplicates (`("Acute Affliction", "acute affliction")`).
            if meta.norm_name in seen_norms:
                continue
            if meta.is_lineage:
                if not allow_lineage or not _V.is_obtainable_lineage_support(meta.name):
                    continue
                if max_tier_rank is not None:
                    min_r = lineage_min_ranks.get(meta.norm_name)
                    if (min_r is None and lineage_min_ranks) or (min_r is not None and min_r > max_tier_rank):
                        continue
            elif meta.tier is not None and int(meta.tier) > max_sup_tier_i:
                continue
            if meta.min_level is not None and int(meta.min_level) > char_lv_i:
                continue
            if meta.req_level is not None and int(meta.req_level) > char_lv_i:
                continue
            seen_lower.add(nm_low)
            seen_norms.add(meta.norm_name)
            extra_raw.append(nm)
        if extra_raw:
            seen_norm_keys = {norm_by_name[m] if m in norm_by_name else gm.norm_key(m) for m in matched}
            # Preserve exact deterministic order (`base_pool` order followed by `sorted(alias_cands)`).
            for ex_nm in ss.legal_support_pool_for_skill(
                skill_name,
                extra_raw,
                other_skills_supports=(),
                forbidden_supports=(),
                allow_lineage=allow_lineage,
            ):
                ex_nk = norm_by_name.get(ex_nm) or gm.norm_key(ex_nm)
                if ex_nm not in seen_in_matched and ex_nk not in seen_norm_keys:
                    matched.append(ex_nm)
                    seen_in_matched.add(ex_nm)
                    seen_norm_keys.add(ex_nk)
    return tuple(matched)


@functools.lru_cache(maxsize=256)
def _cached_matched_for_pool(
    skill_name: str,
    char_lv_i: int,
    max_sup_tier_i: int,
    allow_lineage: bool,
    max_tier_rank: int | None,
    pool_tuple: tuple[str, ...],
) -> tuple[str, ...]:
    pool_filter, alias_cands = _cached_pool_index(pool_tuple)
    return _resolve_matched_for_pool(
        skill_name, char_lv_i, max_sup_tier_i, allow_lineage, max_tier_rank, pool_filter, alias_cands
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
        return _filter_validated_supports(
            base_pool,
            other_skills_supports=other_skills_supports,
            forbidden_supports=forbidden_supports,
            allow_lineage=allow_lineage,
            dedupe_norm=False,
        )

    if isinstance(candidate_pool, tuple) and len(candidate_pool) >= 16:
        matched_t = _cached_matched_for_pool(
            skill_name, char_lv_i, max_sup_tier_i, allow_lineage, max_tier_rank, candidate_pool
        )
    else:
        if isinstance(candidate_pool, tuple):
            pool_filter, alias_cands = _cached_pool_index(candidate_pool)
        elif isinstance(candidate_pool, frozenset):
            pool_filter = candidate_pool
            alias_cands = tuple(sorted(pool_filter - _all_support_canonical_names()))
        else:
            pool_filter = frozenset(str(s) for s in candidate_pool)
            alias_cands = tuple(sorted(pool_filter - _all_support_canonical_names()))
        matched_t = _resolve_matched_for_pool(
            skill_name, char_lv_i, max_sup_tier_i, allow_lineage, max_tier_rank, pool_filter, alias_cands
        )

    if not other_skills_supports and not forbidden_supports:
        return list(matched_t)

    return _filter_validated_supports(
        matched_t,
        other_skills_supports=other_skills_supports,
        forbidden_supports=forbidden_supports,
        allow_lineage=allow_lineage,
        dedupe_norm=False,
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
    tier: str | None = None,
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
    deadline: float | None = None,
) -> MultiSkillSupportResult:
    """Alternating exact 1-swap + 2-swap + cross-skill Lineage transfer optimization across EVERY skill until fixed point.

    Runs ``core.support_search.optimize_skill_supports_2swap`` on each skill in ``skill_order``
    (default: all keys in ``initial_bars``), dynamically respecting cross-skill Limit-1 Lineage
    ownership and optional ``tier`` progression gating at every step, tests coordinated cross-skill
    Lineage transfers (moving a Limit-1 Lineage gem from owner skill A to receiver skill B while
    refilling A's freed slot with its best legal regular support or drop), and repeats until an
    entire outer cycle achieves 0 improvements.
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

    def _eval_trials(trials: list[dict[str, tuple[str, ...]]]) -> list[tuple[float, dict[str, Any]] | None]:
        nonlocal total_evals
        if not trials:
            return []
        total_evals += len(trials)
        if eval_bars_batch_fn is not None and len(trials) > 1:
            return eval_bars_batch_fn(trials)
        return [eval_bars_fn(t) for t in trials]

    for _ in range(max_outer_rounds):
        if deadline is not None and time.perf_counter() >= deadline:
            break
        outer_rounds += 1
        improved_outer = False
        hit_deadline = False
        for sk in order:
            if deadline is not None and time.perf_counter() >= deadline:
                hit_deadline = True
                break
            other_sups = [sups for osk, sups in bars.items() if osk != sk]
            pool_sk = datamined_legal_supports(
                sk,
                char_lv=char_lv,
                max_support_tier=max_support_tier,
                allow_lineage=allow_lineage,
                tier=tier,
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
                deadline=deadline,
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

        # Coordinated cross-skill Limit-1 Lineage transfer:
        # When skill A owns a Lineage gem, test transferring it to skill B while replacing A's freed
        # slot with the best legal non-Lineage replacement (or dropping it if allowed).
        if not hit_deadline and allow_lineage and len(order) >= 2:
            best_transfer: tuple[float, str, tuple[str, ...], str, tuple[str, ...], str, dict[str, Any]] | None = None
            for sk_src in order:
                if deadline is not None and time.perf_counter() >= deadline:
                    hit_deadline = True
                    break
                src_sups = bars[sk_src]
                src_lineage_idxs = [(i, g) for i, g in enumerate(src_sups) if ss._lineage_key(g) is not None]
                if not src_lineage_idxs:
                    continue
                min_k_src = min_links_map.get(sk_src, 0 if allow_add_drop else len(src_sups))
                src_other_with_lin = [sups for osk, sups in bars.items() if osk != sk_src]
                for idx_src, lin_gem in src_lineage_idxs:
                    if deadline is not None and time.perf_counter() >= deadline:
                        hit_deadline = True
                        break
                    lin_key = ss._lineage_key(lin_gem)
                    if lin_key is None:
                        continue
                    # Legal receivers for `lin_gem` (excluding `lin_gem` from `sk_src`'s other-skills mask)
                    src_without_lin = (*src_sups[:idx_src], *src_sups[idx_src + 1 :])
                    dst_options: list[tuple[str, list[tuple[str, ...]]]] = []
                    for sk_dst in order:
                        if sk_dst == sk_src:
                            continue
                        dst_sups = bars[sk_dst]
                        if lin_gem in dst_sups:
                            continue
                        other_for_dst = [
                            src_without_lin if osk == sk_src else sups for osk, sups in bars.items() if osk != sk_dst
                        ]
                        dst_pool = datamined_legal_supports(
                            sk_dst,
                            char_lv=char_lv,
                            max_support_tier=max_support_tier,
                            allow_lineage=allow_lineage,
                            tier=tier,
                            candidate_pool=pools_map.get(sk_dst),
                            other_skills_supports=other_for_dst,
                            forbidden_supports=forb_map.get(sk_dst, ()),
                        )
                        if lin_gem not in dst_pool:
                            continue
                        used_lin_dst = frozenset(
                            lk for osk_s in other_for_dst for s in osk_s if (lk := ss._lineage_key(s)) is not None
                        )
                        max_k_dst = max_links_map.get(sk_dst, max(len(dst_sups), 5))
                        dst_cands: list[tuple[str, ...]] = []
                        seen_dst: set[frozenset[str]] = set()
                        if len(dst_sups) < max_k_dst:
                            cand_add = (*dst_sups, lin_gem)
                            fs = frozenset(cand_add)
                            if fs not in seen_dst and ss._is_combo_legal(
                                sk_dst, cand_add, used_lineage_elsewhere=used_lin_dst
                            ):
                                seen_dst.add(fs)
                                dst_cands.append(cand_add)
                        for j_dst in range(len(dst_sups)):
                            cand_rep = (*dst_sups[:j_dst], lin_gem, *dst_sups[j_dst + 1 :])
                            fs = frozenset(cand_rep)
                            if fs not in seen_dst and ss._is_combo_legal(
                                sk_dst, cand_rep, used_lineage_elsewhere=used_lin_dst
                            ):
                                seen_dst.add(fs)
                                dst_cands.append(cand_rep)
                        if dst_cands:
                            dst_options.append((sk_dst, dst_cands))
                    if not dst_options:
                        continue

                    # Candidate replacements for `sk_src`'s freed slot (holding `lin_gem` reserved by receiver)
                    src_pool = datamined_legal_supports(
                        sk_src,
                        char_lv=char_lv,
                        max_support_tier=max_support_tier,
                        allow_lineage=allow_lineage,
                        tier=tier,
                        candidate_pool=pools_map.get(sk_src),
                        other_skills_supports=[*src_other_with_lin, (lin_gem,)],
                        forbidden_supports=forb_map.get(sk_src, ()),
                    )
                    used_lin_src = frozenset(
                        lk
                        for osk_s in (*src_other_with_lin, (lin_gem,))
                        for s in osk_s
                        if (lk := ss._lineage_key(s)) is not None
                    )
                    src_set = set(src_sups)
                    src_cands: list[tuple[str, ...]] = []
                    seen_src: set[frozenset[str]] = set()
                    if (
                        allow_add_drop
                        and len(src_without_lin) >= min_k_src
                        and ss._is_combo_legal(sk_src, src_without_lin, used_lineage_elsewhere=used_lin_src)
                    ):
                        seen_src.add(frozenset(src_without_lin))
                        src_cands.append(src_without_lin)
                    for rep_g in src_pool:
                        if rep_g in src_set or ss._lineage_key(rep_g) is not None:
                            continue
                        cand_src = (*src_sups[:idx_src], rep_g, *src_sups[idx_src + 1 :])
                        fs = frozenset(cand_src)
                        if fs not in seen_src and ss._is_combo_legal(
                            sk_src, cand_src, used_lineage_elsewhere=used_lin_src
                        ):
                            seen_src.add(fs)
                            src_cands.append(cand_src)
                    if not src_cands:
                        continue

                    # Rank `sk_src` replacements quickly when the pool is large so joint pairing stays compact
                    if len(src_cands) > 4:
                        if deadline is not None and time.perf_counter() >= deadline:
                            hit_deadline = True
                            break
                        solo_outs = _eval_trials([{**bars, sk_src: sc} for sc in src_cands])
                        ranked_src = sorted(
                            (
                                (float(ev[0]) if ev is not None else -1e300, idx_c, sc)
                                for idx_c, (sc, ev) in enumerate(zip(src_cands, solo_outs, strict=True))
                            ),
                            key=lambda x: (-x[0], x[1]),
                        )
                        top_src = [sc for _, _, sc in ranked_src[:3]]
                        if src_without_lin in src_cands and src_without_lin not in top_src:
                            top_src.append(src_without_lin)
                    else:
                        top_src = src_cands

                    # Build and evaluate joint transfer trials `(sk_src -> src_bar, sk_dst -> dst_bar)`
                    joint_specs: list[tuple[str, tuple[str, ...], str, tuple[str, ...]]] = []
                    joint_trials: list[dict[str, tuple[str, ...]]] = []
                    for sk_dst, dst_cands in dst_options:
                        for sc in top_src:
                            for dc in dst_cands:
                                joint_specs.append((sk_src, sc, sk_dst, dc))
                                joint_trials.append({**bars, sk_src: sc, sk_dst: dc})
                    if not joint_trials:
                        continue
                    if deadline is not None and time.perf_counter() >= deadline:
                        hit_deadline = True
                        break
                    joint_outs = _eval_trials(joint_trials)
                    for (s_from, s_bar, s_to, d_bar), ev in zip(joint_specs, joint_outs, strict=True):
                        if ev is None:
                            continue
                        sc_v = float(ev[0])
                        if sc_v > cur_score + tol and (best_transfer is None or sc_v > best_transfer[0]):
                            best_transfer = (sc_v, s_from, s_bar, s_to, d_bar, lin_gem, dict(ev[1]))

            if best_transfer is not None:
                t_sc, s_from, s_bar, s_to, d_bar, lin_gem, t_meta = best_transfer
                bars[s_from] = s_bar
                bars[s_to] = d_bar
                cur_score = t_sc
                cur_meta = t_meta
                total_s2 += 1
                msg = f"lineage_transfer: {lin_gem} ({s_from} -> {s_to}) -> {t_sc:.6f}"
                history[s_from].append(msg)
                history[s_to].append(msg)
                improved_outer = True

        if hit_deadline or (deadline is not None and time.perf_counter() >= deadline):
            break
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
