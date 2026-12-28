"""Unified diverse orthogonal coordinate beam search for gear, uniques, Spirit, skills & anoints.

Replaces hardcoded per-build archetype tuples (e.g. ``early_cloak_*`` / ``late_cloak_*`` menus) and
bespoke multi-axis combo lists with ONE central, build-agnostic global beam search:
  1. Operates over any declarative dict-like state ``state: dict[str, Any]`` and slot domain map
     ``slot_domains: Mapping[str, Sequence[Any]]`` (Weapon, Body, Helm, Gloves, Boots, Amulet,
     Ring1, Ring2, Belt, Runes, Spirit preset, Anoint, Ascendancy, Clear skill, Skill toggles...).
  2. Each round expands:
       - ALL orthogonal 1-slot mutations across every beam seed
       - Targeted 2-slot coupled moves for physically coupled pairs (e.g. ``(body, belt)``,
         ``(amulet, spirit_preset)``, ``(helm, sustain_mode)``, ``(ring2, skill_toggle)``)
  3. Maintains a **diverse Pareto beam** across:
       - Top overall objective (35/30/35 unified endgame or campaign objective)
       - Top per-axis specialists (pure Boss, pure Clear, pure Expedition Clear -> feeds exact
         ``DamageOptimumRef`` automatically!)
       - Top Fun/Comfort gate passers (``>= 5/7``) & near-passers (``>= 3/7``)
       - Top survival-headroom states (so tight-Life/EHP candidates never stall before swapping
         in Blink, Solar Amulet, or offensive uniques!)
       - Distinct archetype buckets (``diverse_key_fn``) so no ascendancy/chassis is crowded out early.
  4. Deduplicates every state by canonical fingerprint so no state is ever evaluated twice, and
     evaluates batches in parallel via ``eval_batch_fn``.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "EvaluatedState",
    "GearBeamConfig",
    "GearBeamResult",
    "canonical_state_key",
    "search_orthogonal_beam",
]


def _freeze(val: Any) -> Hashable:
    if isinstance(val, dict):
        return tuple(sorted((str(k), _freeze(v)) for k, v in val.items()))
    if isinstance(val, (list, tuple)):
        return tuple(_freeze(v) for v in val)
    if isinstance(val, (set, frozenset)):
        return tuple(sorted((_freeze(v) for v in val), key=repr))
    return val


def canonical_state_key(
    state: Mapping[str, Any], keys: Sequence[str] | None = None
) -> tuple[tuple[str, Hashable], ...]:
    """Return a deterministic hashable fingerprint for deduplicating discrete build states."""
    use_keys = sorted(keys) if keys is not None else sorted(state.keys())
    return tuple((str(k), _freeze(state.get(k))) for k in use_keys)


@dataclass
class EvaluatedState:
    """One evaluated build configuration in the orthogonal beam search."""

    state: dict[str, Any]
    objective: float
    hard_ok: bool
    boss_dps: float = 0.0
    clear_dps: float = 0.0
    expedition_clear_dps: float = 0.0
    fun_score: float = 0.0
    fun_criteria_count: int = 0
    passes_fun_gate: bool = False
    has_survival_headroom: bool = False
    diverse_bucket: Hashable = ()
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class GearBeamConfig:
    """Tuning parameters for ``search_orthogonal_beam``."""

    max_rounds: int = 5
    top_overall_seeds: int = 4
    top_per_axis_seeds: int = 2
    top_fun_seeds: int = 3
    top_near_fun_seeds: int = 2
    top_headroom_seeds: int = 2
    top_diverse_buckets: int = 6
    max_coupled_per_pair: int = 64
    tol: float = 1e-7


@dataclass
class GearBeamResult:
    """Result of ``search_orthogonal_beam``."""

    best_overall: EvaluatedState | None
    best_boss: EvaluatedState | None
    best_clear: EvaluatedState | None
    best_expedition_clear: EvaluatedState | None
    best_fun: EvaluatedState | None
    all_evaluated: list[EvaluatedState]
    rounds: int
    total_evals: int
    converged: bool


def _stratify_head_tail(vals: Sequence[Any]) -> list[Any]:
    """Order ``vals`` by alternating head and tail (``[0, -1, 1, -2, ...]``) so tail uniques are never starved."""
    out: list[Any] = []
    lo, hi = 0, len(vals) - 1
    while lo <= hi:
        out.append(vals[lo])
        if lo != hi:
            out.append(vals[hi])
        lo += 1
        hi -= 1
    return out


def _iter_coupled_indices(n1: int, n2: int) -> Iterable[tuple[int, int]]:
    """Yield ``(i, j)`` pairs in expanding balanced square shells ``max(i, j) = 0, 1, 2, ...``."""
    max_m = max(n1, n2)
    for m in range(max_m):
        if m < n2:
            for i in range(min(m, n1)):
                yield (i, m)
        if m < n1:
            for j in range(min(m, n2)):
                yield (m, j)
        if m < n1 and m < n2:
            yield (m, m)


def search_orthogonal_beam(
    initial_seeds: Sequence[Mapping[str, Any]],
    slot_domains: Mapping[str, Sequence[Any]],
    eval_batch_fn: Callable[[list[dict[str, Any]]], list[EvaluatedState | None]],
    *,
    coupled_pairs: Sequence[tuple[str, str]] = (),
    apply_mutation_fn: Callable[[dict[str, Any], Mapping[str, Any]], dict[str, Any] | None] | None = None,
    state_keys: Sequence[str] | None = None,
    config: GearBeamConfig = GearBeamConfig(),
) -> GearBeamResult:
    """Run diverse orthogonal coordinate beam search over ``slot_domains`` + ``coupled_pairs`` until convergence.

    ``apply_mutation_fn(base_state, delta_dict)`` is an optional hook for enforcing legality/coupling
    (e.g. resetting stale 5L supports when toggling an auxiliary skill on, or invalidating cached travel
    maps when gear/Spirit changes). Returning ``None`` skips an illegal mutation before simulation.
    """
    domain_items = [(str(slot), list(vals)) for slot, vals in slot_domains.items() if vals]
    dom_map = dict(domain_items)
    fp_keys = list(state_keys) if state_keys is not None else None

    evaluated_by_fp: dict[tuple[tuple[str, Hashable], ...], EvaluatedState | None] = {}
    all_valid: list[EvaluatedState] = []
    expanded_fps: set[tuple[tuple[str, Hashable], ...]] = set()
    total_evals = 0

    def _mutate(base: dict[str, Any], delta: Mapping[str, Any]) -> dict[str, Any] | None:
        if apply_mutation_fn is not None:
            return apply_mutation_fn(copy.deepcopy(base), delta)
        nxt = copy.deepcopy(base)
        nxt.update(delta)
        return nxt

    def _eval_new(raw_states: Iterable[dict[str, Any]]) -> list[EvaluatedState]:
        nonlocal total_evals
        batch_states: list[dict[str, Any]] = []
        batch_fps: list[tuple[tuple[str, Hashable], ...]] = []
        for st in raw_states:
            fp = canonical_state_key(st, fp_keys)
            if fp in evaluated_by_fp:
                continue
            evaluated_by_fp[fp] = None  # reserve immediately to dedup within same batch
            batch_states.append(st)
            batch_fps.append(fp)
        if not batch_states:
            return []
        outs = eval_batch_fn(batch_states)
        total_evals += len(batch_states)
        newly_ok: list[EvaluatedState] = []
        for fp, ev in zip(batch_fps, outs, strict=True):
            evaluated_by_fp[fp] = ev
            if ev is not None:
                all_valid.append(ev)
                newly_ok.append(ev)
        return newly_ok

    # Evaluate initial seed states
    _eval_new([copy.deepcopy(dict(s)) for s in initial_seeds])

    rounds = 0
    converged = False

    def _select_beam_seeds() -> list[tuple[tuple[tuple[str, Hashable], ...], EvaluatedState]]:
        legal = [ev for ev in all_valid if ev.hard_ok]
        pool = legal if legal else list(all_valid)
        if not pool:
            return []

        picked: list[tuple[tuple[tuple[str, Hashable], ...], EvaluatedState]] = []
        picked_fps: set[tuple[tuple[str, Hashable], ...]] = set()

        def _take(ranked: Iterable[EvaluatedState], limit: int) -> None:
            cnt = 0
            for ev in ranked:
                fp = canonical_state_key(ev.state, fp_keys)
                if fp in expanded_fps or fp in picked_fps:
                    continue
                picked_fps.add(fp)
                picked.append((fp, ev))
                cnt += 1
                if cnt >= limit:
                    break

        # 1. Top overall objective
        _take(sorted(pool, key=lambda e: (-e.objective, -e.boss_dps)), config.top_overall_seeds)
        # 2. Per-axis specialists (Boss, Clear, Expedition Clear) -> honest DamageOptimumRef!
        _take(sorted(pool, key=lambda e: (-e.boss_dps, -e.objective)), config.top_per_axis_seeds)
        _take(sorted(pool, key=lambda e: (-e.clear_dps, -e.objective)), config.top_per_axis_seeds)
        _take(sorted(pool, key=lambda e: (-e.expedition_clear_dps, -e.objective)), config.top_per_axis_seeds)
        # 3. Fun/Comfort passers & near-passers (bridges 2/7 -> 3/7 -> 5/7 cleanly!)
        fun_ok = [e for e in pool if e.passes_fun_gate]
        if fun_ok:
            _take(sorted(fun_ok, key=lambda e: (-e.fun_score, -e.objective)), config.top_fun_seeds)
        near_fun = [e for e in pool if (not e.passes_fun_gate) and e.fun_criteria_count >= 3]
        if near_fun:
            _take(sorted(near_fun, key=lambda e: (-e.fun_criteria_count, -e.objective)), config.top_near_fun_seeds)
        # 4. Survival-headroom states (prevents stalling on 3-HP margins before Blink/Solar/uniques!)
        headroom = [e for e in pool if e.has_survival_headroom]
        if headroom:
            _take(sorted(headroom, key=lambda e: (-e.objective, -e.fun_criteria_count)), config.top_headroom_seeds)
        # 5. Distinct archetype buckets (Ascendancy / Body / Weapon / Clear Skill diversity)
        best_by_bkt: dict[Hashable, EvaluatedState] = {}
        for ev in pool:
            bkt = ev.diverse_bucket
            if bkt not in best_by_bkt or ev.objective > best_by_bkt[bkt].objective:
                best_by_bkt[bkt] = ev
        _take(sorted(best_by_bkt.values(), key=lambda e: -e.objective), config.top_diverse_buckets)
        return picked

    for _ in range(config.max_rounds):
        seeds = _select_beam_seeds()
        if not seeds:
            converged = True
            break
        rounds += 1
        next_batch: list[dict[str, Any]] = []
        queued_fps: set[tuple[tuple[str, Hashable], ...]] = set()
        for fp, seed_ev in seeds:
            expanded_fps.add(fp)
            base_st = seed_ev.state
            # Axis 1: All orthogonal 1-slot mutations
            for slot, vals in domain_items:
                cur_v = base_st.get(slot)
                for v in vals:
                    if v == cur_v:
                        continue
                    nxt = _mutate(base_st, {slot: v})
                    if nxt is not None:
                        nxt_fp = canonical_state_key(nxt, fp_keys)
                        if nxt_fp not in evaluated_by_fp and nxt_fp not in queued_fps:
                            queued_fps.add(nxt_fp)
                            next_batch.append(nxt)
            # Axis 2: Physically coupled 2-slot moves (e.g. Body+Belt, Amulet+SpiritPreset)
            # Use head+tail stratified ordering + expanding square-shell traversal so tail uniques
            # (e.g. Mageblood, Original Sin) are ALWAYS explored even when len(v1)*len(v2) > max_coupled_per_pair!
            for s1, s2 in coupled_pairs:
                v1s = dom_map.get(s1)
                v2s = dom_map.get(s2)
                if not v1s or not v2s:
                    continue
                cur1, cur2 = base_st.get(s1), base_st.get(s2)
                cand1 = _stratify_head_tail([v for v in v1s if v != cur1])
                cand2 = _stratify_head_tail([v for v in v2s if v != cur2])
                if not cand1 or not cand2:
                    continue
                emitted = 0
                for i1, i2 in _iter_coupled_indices(len(cand1), len(cand2)):
                    nxt = _mutate(base_st, {s1: cand1[i1], s2: cand2[i2]})
                    if nxt is None:
                        continue
                    nxt_fp = canonical_state_key(nxt, fp_keys)
                    if nxt_fp in evaluated_by_fp or nxt_fp in queued_fps:
                        continue
                    queued_fps.add(nxt_fp)
                    next_batch.append(nxt)
                    emitted += 1
                    if emitted >= config.max_coupled_per_pair:
                        break
        newly_evaled = _eval_new(next_batch)
        if not newly_evaled and not _select_beam_seeds():
            converged = True
            break

    legal_all = [e for e in all_valid if e.hard_ok]
    best_overall = max(legal_all, key=lambda e: e.objective, default=None)
    best_boss = max(legal_all, key=lambda e: e.boss_dps, default=None)
    best_clear = max(legal_all, key=lambda e: e.clear_dps, default=None)
    best_exp_clear = max(legal_all, key=lambda e: e.expedition_clear_dps, default=None)
    fun_legal = [e for e in legal_all if e.passes_fun_gate]
    best_fun = max(fun_legal, key=lambda e: (e.fun_score, e.objective), default=None)

    return GearBeamResult(
        best_overall=best_overall,
        best_boss=best_boss,
        best_clear=best_clear,
        best_expedition_clear=best_exp_clear,
        best_fun=best_fun,
        all_evaluated=all_valid,
        rounds=rounds,
        total_evals=total_evals,
        converged=converged,
    )
