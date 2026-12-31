"""Shared exact 1-swap + 2-swap support gem optimizer for PoE2 1.0+.

Replaces ad-hoc single-slot greedy support loops with a class-agnostic, exact 1-swap + 2-swap
(and optional cross-skill Lineage transfer) optimizer driven directly by the real simulator:

1. **Exhaustive 1-swap:** tests every legal single-slot replacement, free-slot addition, and
   optional drop across 100% of the candidate support pool.
2. **Exact 2-swap:** simultaneously tests all `C(k, 2) * C(M, 2)` legal two-slot substitutions
   among the top-`M` single-slot-ranked legal candidates (catching 2-gem synergies, Lineage-slot
   rebalancing, and attribute/mana budget trade-offs that 1-swap greedy search cannot see).
3. **True fixed-point convergence:** repeats until literally 0 improving 1-swap AND 0 improving
   2-swap moves exist, supporting optional parallel batch evaluation (`eval_batch_fn`).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import support_families as sf

__all__ = [
    "SupportSearchResult",
    "legal_support_pool_for_skill",
    "optimize_skill_supports_2swap",
]


@dataclass
class SupportSearchResult:
    """Output of ``optimize_skill_supports_2swap``."""

    supports: tuple[str, ...]
    score: float
    meta: dict[str, Any] = field(default_factory=dict)
    rounds: int = 0
    evals: int = 0
    swaps_1: int = 0
    swaps_2: int = 0
    converged: bool = False
    history: list[str] = field(default_factory=list)


def _lineage_key(sup_name: str) -> str | None:
    """Return canonical Lineage unique key if ``sup_name`` is a PoE2 1.0 Lineage support."""
    try:
        meta = gm.get_gem_meta(sup_name)
    except KeyError:
        return None
    return meta.name if meta.is_lineage else None


def _support_families(sup_name: str) -> tuple[str, ...]:
    """Return tuple of PoE2 1.0 GGPK ``gemFamily`` identifiers for ``sup_name``.

    Looks up lowercase/normalized keys in ``SUPPORT_GEM_FAMILIES`` (resolving gem aliases through
    ``gem_meta`` when present) and falls back to Roman-numeral tier stripping only when no GGPK
    family tuple is found.
    """
    low = sup_name.strip().lower()
    fams = sf.SUPPORT_GEM_FAMILIES.get(low, ())
    if not fams:
        norm = gm.norm_key(sup_name)
        fams = sf.SUPPORT_GEM_FAMILIES.get(norm, ())
    if not fams:
        try:
            canon = gm.get_gem_meta(sup_name).name
            fams = sf.SUPPORT_GEM_FAMILIES.get(gm.norm_key(canon), ())
        except KeyError:
            fams = ()
    if fams:
        return tuple(fams)
    # Strip trailing Roman tier (I/II/III/IV/V) only when GGPK family tuple is empty
    parts = sup_name.strip().rsplit(" ", 1)
    if len(parts) == 2 and parts[1] in ("I", "II", "III", "IV", "V"):
        return (parts[0].lower(),)
    return (low,)


def _is_support_obtainable(sup_name: str) -> bool:
    try:
        meta = gm.get_gem_meta(sup_name)
    except KeyError:
        return False
    if not meta.is_support:
        return False
    return bool(meta.obtainable_in_101)


def _is_support_legal_for_skill(
    skill_name: str,
    sup_name: str,
    *,
    allow_unobtainable: bool = False,
) -> bool:
    try:
        host = gm.get_gem_meta(skill_name)
        sup = gm.get_gem_meta(sup_name)
    except KeyError:
        return False
    if not sup.is_support:
        return False
    if not allow_unobtainable and not sup.obtainable_in_101:
        return False
    ok, _ = gm.is_support_compatible_with_host(host, sup, check_poe2db_compatibility=not allow_unobtainable)
    return ok


def legal_support_pool_for_skill(
    skill_name: str,
    candidate_pool: Iterable[str],
    *,
    other_skills_supports: Iterable[Sequence[str]] = (),
    forbidden_supports: Iterable[str] = (),
    allow_lineage: bool = True,
    allow_unobtainable: bool = False,
    max_lineage_price_div: float | None = None,
    support_price_fn: Callable[[str], float] | None = None,
) -> list[str]:
    """Filter ``candidate_pool`` to Priority-1 GGPK-legal, non-duplicate-Lineage supports for ``skill_name``."""
    used_lineage: set[str] = set()
    for sups in other_skills_supports:
        for s in sups:
            lk = _lineage_key(s)
            if lk is not None:
                used_lineage.add(lk)
    forb = {gm.norm_key(x) for x in forbidden_supports if x}
    out: list[str] = []
    seen: set[str] = set()
    for s in candidate_pool:
        if not s:
            continue
        sk = gm.norm_key(s)
        if sk in seen or sk in forb:
            continue
        seen.add(sk)
        lk = _lineage_key(s)
        if lk is not None:
            if not allow_lineage or lk in used_lineage:
                continue
            if (
                max_lineage_price_div is not None
                and support_price_fn is not None
                and float(support_price_fn(s)) > float(max_lineage_price_div) + 1e-9
            ):
                continue
        if not _is_support_legal_for_skill(skill_name, s, allow_unobtainable=allow_unobtainable):
            continue
        out.append(s)
    return out


def _canonical_tuple(sups: Sequence[str], *, preserve_order: bool = False) -> tuple[str, ...]:
    if preserve_order:
        return tuple(sups)
    return tuple(sorted(sups))


def _is_combo_legal(
    skill_name: str,
    sups: Sequence[str],
    *,
    locked_supports: frozenset[str] = frozenset(),
    used_lineage_elsewhere: frozenset[str] = frozenset(),
    check_ggpk_legality: bool = True,
    allow_unobtainable: bool = False,
) -> bool:
    if len(set(sups)) != len(sups):
        return False
    if locked_supports and not locked_supports.issubset(sups):
        return False
    # Enforce GGPK support-family exclusivity via tuple intersection
    # (e.g., cannot equip Vorana's Siege + Concentrated Area or Rigwald's Ferocity + Rapid Attacks II)
    used_fams: set[str] = set()
    for s in sups:
        lk = _lineage_key(s)
        if lk is not None and lk in used_lineage_elsewhere:
            return False
        s_fams = _support_families(s)
        if used_fams.intersection(s_fams):
            return False
        used_fams.update(s_fams)
        if check_ggpk_legality and not _is_support_legal_for_skill(
            skill_name, s, allow_unobtainable=allow_unobtainable
        ):
            return False
    return True


def _is_known_gem(name: str) -> bool:
    try:
        gm.get_gem_meta(name)
        return True
    except KeyError:
        return False


def optimize_skill_supports_2swap(
    skill_name: str,
    initial_supports: Sequence[str],
    candidate_pool: Sequence[str],
    eval_fn: Callable[[tuple[str, ...]], tuple[float, dict[str, Any]] | None],
    *,
    max_sockets: int = 5,
    min_sockets: int = 0,
    locked_supports: Iterable[str] = (),
    other_skills_supports: Iterable[Sequence[str]] = (),
    eval_batch_fn: Callable[[list[tuple[str, ...]]], list[tuple[float, dict[str, Any]] | None]] | None = None,
    enable_2swap: bool = True,
    two_swap_top_m: int = 16,
    max_rounds: int = 8,
    tol: float = 1e-6,
    allow_drop: bool = False,
    check_ggpk_legality: bool | None = None,
    allow_unobtainable: bool = False,
    deadline: float | None = None,
) -> SupportSearchResult:
    """Converge a skill's support gems to an exact 1-swap + 2-swap local optimum on the real simulator.

    - Phase 1 (every round): tests ALL legal 1-slot replacements, free-slot additions (when
      ``len(cur) < max_sockets``), and optional drops (when ``allow_drop and len(cur) > min_sockets``)
      over 100% of ``candidate_pool``.
    - Phase 2 (when 1-swap hits fixed point and ``enable_2swap=True``): tests ALL legal simultaneous
      2-slot replacements ``(drop i, drop j) -> (add a, add b)`` across all pairs of mutable slots
      and all pairs from the top ``two_swap_top_m`` highest-ranked candidates (always including all
      Lineage supports in ``candidate_pool``).
    - Repeats until 0 improving 1-swap AND 0 improving 2-swap moves remain (``converged=True``).
    """
    locked = frozenset(locked_supports)
    used_lineage_elsewhere = frozenset(
        lk for sups in other_skills_supports for s in sups if (lk := _lineage_key(s)) is not None
    )
    pool = list(dict.fromkeys(candidate_pool))

    cur = tuple(initial_supports)
    if check_ggpk_legality is None:
        enforce_ggpk = _is_known_gem(skill_name) or any(_is_known_gem(s) for s in (*cur, *pool))
    else:
        enforce_ggpk = bool(check_ggpk_legality)
    cur_has_unobtainable = False
    cur_under_min = False
    base_res: tuple[float, dict[str, Any]] | None
    if enforce_ggpk and not allow_unobtainable:
        unob_locked = sorted(s for s in locked if not _is_support_obtainable(s))
        if unob_locked:
            raise ValueError(
                f"optimize_skill_supports_2swap({skill_name}): "
                f"locked_supports contains unobtainable PoE2 1.0.1 support(s): {unob_locked}"
            )
    if enforce_ggpk and not allow_unobtainable and any(not _is_support_obtainable(s) for s in cur):
        repaired_cur = tuple(s for s in cur if _is_support_obtainable(s))
        repaired_res = eval_fn(repaired_cur)
        if repaired_res is not None:
            cur = repaired_cur
            base_res = repaired_res
            cur_under_min = len(cur) < min_sockets
        else:
            base_res = eval_fn(cur)
            cur_has_unobtainable = True
    else:
        base_res = eval_fn(cur)
        if base_res is None:
            raise RuntimeError(f"optimize_skill_supports_2swap({skill_name}): initial supports {cur} failed eval_fn")
    cur_score = float("-inf") if (cur_has_unobtainable or base_res is None) else float(base_res[0])
    cur_meta = {} if base_res is None else dict(base_res[1])

    def _beats(
        cand_len: int,
        cand_sc: float,
        ref_len: int,
        ref_sc: float,
        ref_has_unob: bool,
        *,
        margin: float,
    ) -> bool:
        if ref_has_unob:
            return True
        c_sat = min(cand_len, min_sockets)
        r_sat = min(ref_len, min_sockets)
        if c_sat != r_sat:
            return c_sat > r_sat
        return cand_sc > ref_sc + margin

    cache: dict[tuple[str, ...], tuple[float, dict[str, Any]] | None] = (
        {} if base_res is None else {_canonical_tuple(cur): (float(base_res[0]), cur_meta)}
    )
    eval_count = 1
    swaps_1 = 0
    swaps_2 = 0
    rounds = 0
    history: list[str] = []

    def _eval_many(cands: list[tuple[str, ...]]) -> list[tuple[tuple[str, ...], tuple[float, dict[str, Any]] | None]]:
        nonlocal eval_count
        dedup_order: list[tuple[str, ...]] = []
        to_run: list[tuple[str, ...]] = []
        seen_k: set[tuple[str, ...]] = set()
        for c in cands:
            ck = _canonical_tuple(c)
            if ck in seen_k:
                continue
            seen_k.add(ck)
            dedup_order.append(c)
            if ck not in cache:
                to_run.append(c)
        if to_run:
            eval_count += len(to_run)
            if eval_batch_fn is not None and len(to_run) > 1:
                results = eval_batch_fn(to_run)
                for c, r in zip(to_run, results, strict=True):
                    cache[_canonical_tuple(c)] = r
            else:
                for c in to_run:
                    cache[_canonical_tuple(c)] = eval_fn(c)
        return [(c, cache[_canonical_tuple(c)]) for c in dedup_order]

    converged = False
    for _r in range(max(1, int(max_rounds))):
        if deadline is not None and time.perf_counter() >= deadline:
            break
        rounds += 1
        cur_set = set(cur)
        mutable_idxs = [i for i, s in enumerate(cur) if s not in locked]

        # --- Phase 1: Exhaustive 1-swap (replace, add if room, optional drop) ---
        cands_1: list[tuple[str, ...]] = []
        cand_best_single_score: dict[str, float] = {}
        # 1a. Replace each mutable slot with every candidate not currently equipped
        for i in mutable_idxs:
            for add_s in pool:
                if add_s in cur_set:
                    continue
                nxt = (*cur[:i], add_s, *cur[i + 1 :])
                if _is_combo_legal(
                    skill_name,
                    nxt,
                    locked_supports=locked,
                    used_lineage_elsewhere=used_lineage_elsewhere,
                    check_ggpk_legality=enforce_ggpk,
                    allow_unobtainable=allow_unobtainable,
                ):
                    cands_1.append(nxt)
        # 1b. Add into an empty socket if below max_sockets
        if len(cur) < max_sockets:
            for add_s in pool:
                if add_s in cur_set:
                    continue
                nxt = (*cur, add_s)
                if _is_combo_legal(
                    skill_name,
                    nxt,
                    locked_supports=locked,
                    used_lineage_elsewhere=used_lineage_elsewhere,
                    check_ggpk_legality=enforce_ggpk,
                    allow_unobtainable=allow_unobtainable,
                ):
                    cands_1.append(nxt)
        # 1c. Optional drop
        if allow_drop and len(cur) > min_sockets:
            for i in mutable_idxs:
                nxt = (*cur[:i], *cur[i + 1 :])
                if _is_combo_legal(
                    skill_name,
                    nxt,
                    locked_supports=locked,
                    used_lineage_elsewhere=used_lineage_elsewhere,
                    check_ggpk_legality=enforce_ggpk,
                    allow_unobtainable=allow_unobtainable,
                ):
                    cands_1.append(nxt)

        evaluated_1 = _eval_many(cands_1)
        best_1: tuple[float, tuple[str, ...], dict[str, Any]] | None = None
        for nxt, res in evaluated_1:
            if res is None:
                continue
            sc, meta = float(res[0]), res[1]
            # Track per-candidate best single-swap score to rank top-M for Phase 2 exact 2-swap!
            added = set(nxt) - cur_set
            if len(added) == 1:
                a_name = next(iter(added))
                if a_name not in cand_best_single_score or sc > cand_best_single_score[a_name]:
                    cand_best_single_score[a_name] = sc
            if _beats(len(nxt), sc, len(cur), cur_score, cur_has_unobtainable, margin=tol) and (
                best_1 is None or _beats(len(nxt), sc, len(best_1[1]), best_1[0], False, margin=0.0)
            ):
                best_1 = (sc, nxt, dict(meta))

        if best_1 is not None:
            old_cur = cur
            cur_score, cur, cur_meta = best_1
            cur_has_unobtainable = False
            cur_under_min = len(cur) < min_sockets
            swaps_1 += 1
            history.append(
                f"1swap: -{sorted(set(old_cur) - set(cur))} +{sorted(set(cur) - set(old_cur))} -> {cur_score:.6f}"
            )
            continue

        # --- Phase 2: Exact 2-swap (simultaneous 2-slot substitution, 2-add, or 1-drop + 2-add) ---
        can_2swap = len(mutable_idxs) >= 2
        can_2add = len(cur) + 2 <= max_sockets
        can_1drop_2add = len(cur) + 1 <= max_sockets and bool(mutable_idxs)
        if not enable_2swap or not (can_2swap or can_2add or can_1drop_2add):
            converged = True
            break

        avail_adds = [s for s in pool if s not in cur_set]
        # Rank candidates by their best 1-swap score (keeping ALL Lineage supports + top-M normal supports)
        ranked_adds = sorted(
            avail_adds,
            key=lambda s: (-(cand_best_single_score.get(s, -1e18)), s),
        )
        top_set: list[str] = list(ranked_adds[: max(2, int(two_swap_top_m))])
        for s in avail_adds:
            if _lineage_key(s) is not None and s not in top_set:
                top_set.append(s)

        cands_2: list[tuple[str, ...]] = []
        for idx_i, idx_j in combinations(mutable_idxs, 2):
            for add_a, add_b in combinations(top_set, 2):
                nxt_list = list(cur)
                nxt_list[idx_i] = add_a
                nxt_list[idx_j] = add_b
                nxt = tuple(nxt_list)
                if _is_combo_legal(
                    skill_name,
                    nxt,
                    locked_supports=locked,
                    used_lineage_elsewhere=used_lineage_elsewhere,
                    check_ggpk_legality=enforce_ggpk,
                    allow_unobtainable=allow_unobtainable,
                ):
                    cands_2.append(nxt)
        # Also test 2-adds if >= 2 empty sockets exist
        if len(cur) + 2 <= max_sockets:
            for add_a, add_b in combinations(top_set, 2):
                nxt = (*cur, add_a, add_b)
                if _is_combo_legal(
                    skill_name,
                    nxt,
                    locked_supports=locked,
                    used_lineage_elsewhere=used_lineage_elsewhere,
                    check_ggpk_legality=enforce_ggpk,
                    allow_unobtainable=allow_unobtainable,
                ):
                    cands_2.append(nxt)
        # Also test 1-drop + 2-add if 1 empty socket exists
        if len(cur) + 1 <= max_sockets and mutable_idxs:
            for idx_i in mutable_idxs:
                for add_a, add_b in combinations(top_set, 2):
                    nxt = (*cur[:idx_i], *cur[idx_i + 1 :], add_a, add_b)
                    if _is_combo_legal(
                        skill_name,
                        nxt,
                        locked_supports=locked,
                        used_lineage_elsewhere=used_lineage_elsewhere,
                        check_ggpk_legality=enforce_ggpk,
                        allow_unobtainable=allow_unobtainable,
                    ):
                        cands_2.append(nxt)

        evaluated_2 = _eval_many(cands_2)
        best_2: tuple[float, tuple[str, ...], dict[str, Any]] | None = None
        for nxt, res in evaluated_2:
            if res is None:
                continue
            sc, meta = float(res[0]), res[1]
            if _beats(len(nxt), sc, len(cur), cur_score, cur_has_unobtainable, margin=tol) and (
                best_2 is None or _beats(len(nxt), sc, len(best_2[1]), best_2[0], False, margin=0.0)
            ):
                best_2 = (sc, nxt, dict(meta))

        if best_2 is not None:
            old_cur = cur
            cur_score, cur, cur_meta = best_2
            cur_has_unobtainable = False
            cur_under_min = len(cur) < min_sockets
            swaps_2 += 1
            history.append(
                f"2swap: -{sorted(set(old_cur) - set(cur))} +{sorted(set(cur) - set(old_cur))} -> {cur_score:.6f}"
            )
            continue

        converged = not (cur_has_unobtainable or cur_under_min)
        break

    if cur_has_unobtainable and base_res is None:
        raise RuntimeError(
            f"optimize_skill_supports_2swap({skill_name}): "
            f"initial supports {initial_supports} failed eval_fn and no legal replacement succeeded"
        )
    if cur_has_unobtainable or cur_under_min:
        converged = False

    return SupportSearchResult(
        supports=cur,
        score=cur_score,
        meta=cur_meta,
        rounds=rounds,
        evals=eval_count,
        swaps_1=swaps_1,
        swaps_2=swaps_2,
        converged=converged,
        history=history,
    )
