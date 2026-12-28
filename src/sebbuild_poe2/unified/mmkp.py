"""Pure-stdlib Multi-Choice Multidimensional Knapsack (MMKP) solvers.

Zero external dependencies (Python 3.13 stdlib only). Provides:
- ``MMKPCandidate`` and ``MMKPSolution`` dataclasses.
- ``solve_mmkp_mheu``: Toyoda (1975) / Akbar et al. (2001) M-HEU constructive +
  upgrade + 1-up-N-down escape heuristic.
- ``solve_mmkp_topk``: Dominance-pruned Branch-and-Bound returning top-K diverse
  feasible solutions subject to ``resource_caps``, ``cost_cap``, ``limit_mask``
  disjointness, and optional ``min_hamming`` diversity.
- ``build_ring_pair_group``: Couples Ring1 x Ring2 into a single super-group
  modelling ``Kalandra's Touch`` reflection and preventing illegal pairs.

Sign convention
---------------
Feasibility requires ``sum(c.resources[m]) <= resource_caps[m]`` for every
dimension ``m in range(len(resource_caps))`` (and ``sum(c.cost) <= cost_cap``
when ``cost_cap is not None``).

For minimum-floor constraints (resistances, attributes, spirit, item rarity),
pass **negated** deltas/amounts:
``resources[m] = -delta_stat_m`` and ``resource_caps[m] = cur_stat_m - floor_m``.
That enforces ``cur_stat_m + sum(delta_stat_m) >= floor_m``.
"""

from __future__ import annotations

import heapq
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "MMKPCandidate",
    "MMKPSolution",
    "build_ring_pair_group",
    "solve_mmkp_mheu",
    "solve_mmkp_topk",
]

_EPS = 1e-9
_VAL_EPS = 1e-12


@dataclass(frozen=True)
class MMKPCandidate:
    """Single choice within an MMKP group.

    Feasibility requires ``sum(c.resources[m]) <= resource_caps[m]`` for every
    dimension ``m`` and ``(used_mask & c.limit_mask) == 0`` for all selected
    candidates across groups.
    """

    cand_id: str
    group_idx: int
    value: float
    cost: float
    resources: tuple[float, ...]
    limit_mask: int = 0
    payload: Any = None


@dataclass(frozen=True)
class MMKPSolution:
    """Selected candidate index per group along with aggregated totals."""

    indices: tuple[int, ...]
    value: float
    cost: float
    resources: tuple[float, ...]
    feasible: bool


def _validate_inputs(
    groups: Sequence[Sequence[MMKPCandidate]],
    resource_caps: Sequence[float],
) -> tuple[int, tuple[float, ...]]:
    caps = tuple(float(c) for c in resource_caps)
    num_res = len(caps)
    for g_idx, grp in enumerate(groups):
        for c in grp:
            if len(c.resources) != num_res:
                raise ValueError(
                    f"Candidate {c.cand_id!r} in group {g_idx} has {len(c.resources)} resources, expected {num_res}"
                )
    return num_res, caps


def _eval_selection(
    groups: Sequence[Sequence[MMKPCandidate]],
    indices: Sequence[int],
    caps: tuple[float, ...],
    cost_cap: float | None,
) -> MMKPSolution:
    num_res = len(caps)
    tot_val = 0.0
    tot_cost = 0.0
    tot_res = [0.0] * num_res
    used_mask = 0
    mask_ok = True
    for g_idx, j_idx in enumerate(indices):
        c = groups[g_idx][j_idx]
        tot_val += float(c.value)
        tot_cost += float(c.cost)
        for m in range(num_res):
            tot_res[m] += float(c.resources[m])
        if c.limit_mask:
            if used_mask & c.limit_mask:
                mask_ok = False
            used_mask |= c.limit_mask
    feasible = (
        mask_ok
        and (cost_cap is None or tot_cost <= cost_cap + _EPS)
        and all(tot_res[m] <= caps[m] + _EPS for m in range(num_res))
    )
    return MMKPSolution(
        indices=tuple(indices),
        value=tot_val,
        cost=tot_cost,
        resources=tuple(tot_res),
        feasible=feasible,
    )


def _compute_scales(
    groups: Sequence[Sequence[MMKPCandidate]],
    caps: tuple[float, ...],
    cost_cap: float | None,
) -> tuple[list[float], float]:
    num_res = len(caps)
    scales: list[float] = []
    for m in range(num_res):
        span = 0.0
        for grp in groups:
            lo = min(c.resources[m] for c in grp)
            hi = max(c.resources[m] for c in grp)
            span += hi - lo
        scales.append(max(1e-6, abs(caps[m]), span))
    cost_span = 0.0
    for grp in groups:
        lo_c = min(c.cost for c in grp)
        hi_c = max(c.cost for c in grp)
        cost_span += hi_c - lo_c
    cost_scale = max(1e-6, abs(cost_cap) if cost_cap is not None else 0.0, cost_span)
    return scales, cost_scale


def _norm_violation(
    res: Sequence[float],
    cost: float,
    caps: tuple[float, ...],
    cost_cap: float | None,
    scales: list[float],
    cost_scale: float,
) -> float:
    viol = 0.0
    for m, cap in enumerate(caps):
        ex = res[m] - cap
        if ex > _EPS:
            viol += ex / scales[m]
    if cost_cap is not None:
        ex_c = cost - cost_cap
        if ex_c > _EPS:
            viol += ex_c / cost_scale
    return viol


def _is_feasible_vec(
    res: Sequence[float],
    cost: float,
    caps: tuple[float, ...],
    cost_cap: float | None,
) -> bool:
    if cost_cap is not None and cost > cost_cap + _EPS:
        return False
    return all(res[m] <= caps[m] + _EPS for m in range(len(caps)))


def _toyoda_weights(
    res: Sequence[float],
    cost: float,
    caps: tuple[float, ...],
    cost_cap: float | None,
    scales: list[float],
    cost_scale: float,
) -> tuple[list[float], float]:
    w_res: list[float] = []
    for m, cap in enumerate(caps):
        rel_slack = (cap - res[m]) / scales[m]
        if rel_slack >= 0.0:
            w_res.append(1.0 / (rel_slack + 0.05))
        else:
            w_res.append(20.0 + 100.0 * abs(rel_slack))
    if cost_cap is None:
        w_cost = 0.0
    else:
        rel_slack_c = (cost_cap - cost) / cost_scale
        if rel_slack_c >= 0.0:
            w_cost = 1.0 / (rel_slack_c + 0.05)
        else:
            w_cost = 20.0 + 100.0 * abs(rel_slack_c)
    return w_res, w_cost


def _find_conflict_free_seed(
    groups: Sequence[Sequence[MMKPCandidate]],
    cand_orders: Sequence[Sequence[int]],
    step_limit: int = 20000,
) -> list[int] | None:
    """Return a limit_mask-disjoint candidate index per group respecting preferred ordering."""
    n_groups = len(groups)
    # Branch on groups with fewer candidates / more conflict bits first for fast feasibility.
    g_order = sorted(
        range(n_groups),
        key=lambda g: (
            sum(1 for c in groups[g] if c.limit_mask == 0) == 0,
            len(groups[g]),
            -max((c.limit_mask.bit_count() for c in groups[g]), default=0),
            g,
        ),
    )
    chosen = [-1] * n_groups
    steps = 0

    def _dfs(depth: int, used_mask: int) -> bool:
        nonlocal steps
        if depth == n_groups:
            return True
        g = g_order[depth]
        grp = groups[g]
        for j in cand_orders[g]:
            steps += 1
            if steps > step_limit:
                return False
            mask = grp[j].limit_mask
            if mask and (used_mask & mask):
                continue
            chosen[g] = j
            if _dfs(depth + 1, used_mask | mask):
                return True
        chosen[g] = -1
        return False

    return chosen if _dfs(0, 0) else None


def _run_mheu_from_seed(
    groups: Sequence[Sequence[MMKPCandidate]],
    seed: list[int],
    caps: tuple[float, ...],
    cost_cap: float | None,
    scales: list[float],
    cost_scale: float,
    max_iters: int,
) -> tuple[MMKPSolution, float]:
    num_res = len(caps)
    n_groups = len(groups)
    sel = list(seed)
    tot_val = 0.0
    tot_cost = 0.0
    tot_res = [0.0] * num_res
    used_mask = 0
    for g, j in enumerate(sel):
        c = groups[g][j]
        tot_val += float(c.value)
        tot_cost += float(c.cost)
        for m in range(num_res):
            tot_res[m] += float(c.resources[m])
        used_mask |= c.limit_mask

    def _apply(g: int, j_new: int) -> None:
        nonlocal tot_val, tot_cost, used_mask
        c_old = groups[g][sel[g]]
        c_new = groups[g][j_new]
        tot_val += float(c_new.value) - float(c_old.value)
        tot_cost += float(c_new.cost) - float(c_old.cost)
        for m in range(num_res):
            tot_res[m] += float(c_new.resources[m]) - float(c_old.resources[m])
        used_mask = (used_mask ^ c_old.limit_mask) | c_new.limit_mask
        sel[g] = j_new

    iters_left = max(1, max_iters)

    # Phase 1: Feasibility repair (minimize normalized excess).
    cur_viol = _norm_violation(tot_res, tot_cost, caps, cost_cap, scales, cost_scale)
    while cur_viol > 0.0 and iters_left > 0:
        iters_left -= 1
        best_move: tuple[float, float, int, int] | None = None
        for g in range(n_groups):
            j_cur = sel[g]
            c_cur = groups[g][j_cur]
            base_mask = used_mask ^ c_cur.limit_mask
            for j_new, c_new in enumerate(groups[g]):
                if j_new == j_cur:
                    continue
                if c_new.limit_mask and (base_mask & c_new.limit_mask):
                    continue
                nc = tot_cost + (c_new.cost - c_cur.cost)
                nv = 0.0
                for m in range(num_res):
                    ex = tot_res[m] + (c_new.resources[m] - c_cur.resources[m]) - caps[m]
                    if ex > _EPS:
                        nv += ex / scales[m]
                if cost_cap is not None:
                    ex_c = nc - cost_cap
                    if ex_c > _EPS:
                        nv += ex_c / cost_scale
                if nv + 1e-12 < cur_viol:
                    dv = c_new.value - c_cur.value
                    # Maximize violation drop per unit value loss (prefer positive dv first).
                    drop = cur_viol - nv
                    score = (1e9 + drop + dv) if dv >= -_VAL_EPS else (drop / max(1e-9, -dv))
                    cand_key = (score, drop, g, j_new)
                    if best_move is None or cand_key[0] > best_move[0]:
                        best_move = cand_key
        if best_move is None:
            break
        _, _, bg, bj = best_move
        _apply(bg, bj)
        cur_viol = _norm_violation(tot_res, tot_cost, caps, cost_cap, scales, cost_scale)

    # Phase 2 & 3: Toyoda aggregate-resource upgrade + 1-up-N-down escape.
    while cur_viol == 0.0 and iters_left > 0:
        # Phase 2: greedy feasible upgrade using Toyoda weights.
        upgraded = True
        while upgraded and iters_left > 0:
            upgraded = False
            w_res, w_cost = _toyoda_weights(tot_res, tot_cost, caps, cost_cap, scales, cost_scale)
            best_up: tuple[int, float, int, int] | None = None
            for g in range(n_groups):
                j_cur = sel[g]
                c_cur = groups[g][j_cur]
                base_mask = used_mask ^ c_cur.limit_mask
                for j_new, c_new in enumerate(groups[g]):
                    if j_new == j_cur:
                        continue
                    dv = c_new.value - c_cur.value
                    if dv <= _VAL_EPS:
                        continue
                    if c_new.limit_mask and (base_mask & c_new.limit_mask):
                        continue
                    nc = tot_cost + (c_new.cost - c_cur.cost)
                    if cost_cap is not None and nc > cost_cap + _EPS:
                        continue
                    feas = True
                    da = ((c_new.cost - c_cur.cost) / cost_scale) * w_cost if cost_cap is not None else 0.0
                    for m in range(num_res):
                        dr = c_new.resources[m] - c_cur.resources[m]
                        if tot_res[m] + dr > caps[m] + _EPS:
                            feas = False
                            break
                        da += (dr / scales[m]) * w_res[m]
                    if not feas:
                        continue
                    # Tier 1: non-increasing Toyoda aggregate consumption (free upgrade).
                    if da <= 1e-12:
                        key = (1, dv, g, j_new)
                    else:
                        key = (0, dv / da, g, j_new)
                    if best_up is None or (key[0], key[1]) > (best_up[0], best_up[1]):
                        best_up = key
            if best_up is not None:
                iters_left -= 1
                _apply(best_up[2], best_up[3])
                upgraded = True

        if iters_left <= 0:
            break

        # Phase 3: 1-up-N-down escape move.
        escape_candidates: list[tuple[float, int, int]] = []
        for g in range(n_groups):
            j_cur = sel[g]
            c_cur = groups[g][j_cur]
            for j_new, c_new in enumerate(groups[g]):
                if j_new == j_cur:
                    continue
                dv = c_new.value - c_cur.value
                if dv <= _VAL_EPS:
                    continue
                # Estimate excess caused by forcing (g, j_new) alone.
                nc = tot_cost + (c_new.cost - c_cur.cost)
                ex_sum = max(0.0, nc - cost_cap) / cost_scale if cost_cap is not None else 0.0
                for m in range(num_res):
                    ex_m = tot_res[m] + (c_new.resources[m] - c_cur.resources[m]) - caps[m]
                    if ex_m > _EPS:
                        ex_sum += ex_m / scales[m]
                # Include conflict penalty if mask collides with another group.
                base_mask = used_mask ^ c_cur.limit_mask
                has_conf = bool(c_new.limit_mask and (base_mask & c_new.limit_mask))
                if ex_sum > 0.0 or has_conf:
                    denom = max(1e-6, ex_sum + (0.25 if has_conf else 0.0))
                    escape_candidates.append((dv / denom, g, j_new))

        if not escape_candidates:
            break
        escape_candidates.sort(key=lambda t: t[0], reverse=True)

        accepted = False
        for _, g_star, j_star in escape_candidates[:16]:
            iters_left -= 1
            trial_sel = list(sel)
            trial_val = tot_val
            trial_cost = tot_cost
            trial_res = list(tot_res)
            # Track per-group limit masks for exact conflict resolution.
            c_old_star = groups[g_star][trial_sel[g_star]]
            c_new_star = groups[g_star][j_star]
            trial_val += c_new_star.value - c_old_star.value
            trial_cost += c_new_star.cost - c_old_star.cost
            for m in range(num_res):
                trial_res[m] += c_new_star.resources[m] - c_old_star.resources[m]
            trial_sel[g_star] = j_star
            fixed_groups = {g_star}

            # Resolve any limit_mask collisions introduced by (g_star, j_star).
            trial_mask = c_new_star.limit_mask
            conf_ok = True
            conf_groups: list[int] = []
            for g in range(n_groups):
                if g == g_star:
                    continue
                gm = groups[g][trial_sel[g]].limit_mask
                if gm and (trial_mask & gm):
                    conf_groups.append(g)
                else:
                    trial_mask |= gm
            for gc in conf_groups:
                c_old_c = groups[gc][trial_sel[gc]]
                best_fix: tuple[float, int] | None = None
                for j_fix, c_fix in enumerate(groups[gc]):
                    if j_fix == trial_sel[gc]:
                        continue
                    if c_fix.limit_mask and (trial_mask & c_fix.limit_mask):
                        continue
                    dv_fix = c_fix.value - c_old_c.value
                    if trial_val + dv_fix <= tot_val + _VAL_EPS:
                        continue
                    if best_fix is None or dv_fix > best_fix[0]:
                        best_fix = (dv_fix, j_fix)
                if best_fix is None:
                    conf_ok = False
                    break
                c_fix = groups[gc][best_fix[1]]
                trial_val += c_fix.value - c_old_c.value
                trial_cost += c_fix.cost - c_old_c.cost
                for m in range(num_res):
                    trial_res[m] += c_fix.resources[m] - c_old_c.resources[m]
                trial_mask |= c_fix.limit_mask
                trial_sel[gc] = best_fix[1]
                fixed_groups.add(gc)
            if not conf_ok:
                continue

            # Greedily downgrade other groups until feasible (or value gain vanishes).
            t_viol = _norm_violation(trial_res, trial_cost, caps, cost_cap, scales, cost_scale)
            while t_viol > 0.0 and trial_val > tot_val + _VAL_EPS:
                best_dn: tuple[float, int, int, float] | None = None
                for g in range(n_groups):
                    if g in fixed_groups:
                        continue
                    j_cur = trial_sel[g]
                    c_cur = groups[g][j_cur]
                    base_m = trial_mask ^ c_cur.limit_mask
                    for j_dn, c_dn in enumerate(groups[g]):
                        if j_dn == j_cur:
                            continue
                        if c_dn.limit_mask and (base_m & c_dn.limit_mask):
                            continue
                        dv_dn = c_dn.value - c_cur.value
                        if trial_val + dv_dn <= tot_val + _VAL_EPS:
                            continue
                        nc_t = trial_cost + (c_dn.cost - c_cur.cost)
                        nv_t = 0.0
                        for m in range(num_res):
                            ex = trial_res[m] + (c_dn.resources[m] - c_cur.resources[m]) - caps[m]
                            if ex > _EPS:
                                nv_t += ex / scales[m]
                        if cost_cap is not None:
                            ex_c = nc_t - cost_cap
                            if ex_c > _EPS:
                                nv_t += ex_c / cost_scale
                        drop = t_viol - nv_t
                        if drop <= 1e-12:
                            continue
                        if dv_dn >= -_VAL_EPS:
                            dn_score = 1e9 + drop + dv_dn
                        else:
                            dn_score = drop / max(1e-9, -dv_dn)
                        if best_dn is None or dn_score > best_dn[0]:
                            best_dn = (dn_score, g, j_dn, nv_t)
                if best_dn is None:
                    break
                _, dg, dj, new_tv = best_dn
                c_old_d = groups[dg][trial_sel[dg]]
                c_new_d = groups[dg][dj]
                trial_val += c_new_d.value - c_old_d.value
                trial_cost += c_new_d.cost - c_old_d.cost
                for m in range(num_res):
                    trial_res[m] += c_new_d.resources[m] - c_old_d.resources[m]
                trial_mask = (trial_mask ^ c_old_d.limit_mask) | c_new_d.limit_mask
                trial_sel[dg] = dj
                fixed_groups.add(dg)
                t_viol = new_tv

            if (
                t_viol == 0.0
                and trial_val > tot_val + _VAL_EPS
                and _is_feasible_vec(trial_res, trial_cost, caps, cost_cap)
            ):
                sel = trial_sel
                tot_val = trial_val
                tot_cost = trial_cost
                tot_res = trial_res
                used_mask = trial_mask
                accepted = True
                break

            if iters_left <= 0:
                break

        if not accepted:
            break

    sol = _eval_selection(groups, sel, caps, cost_cap)
    final_viol = _norm_violation(sol.resources, sol.cost, caps, cost_cap, scales, cost_scale)
    return sol, final_viol


def solve_mmkp_mheu(
    groups: Sequence[Sequence[MMKPCandidate]],
    *,
    resource_caps: Sequence[float],
    cost_cap: float | None = None,
    max_iters: int = 200,
) -> MMKPSolution | None:
    """Solve MMKP approximately via Toyoda / Akbar M-HEU + 1-up-N-down search.

    Returns ``None`` if any group is empty or no ``limit_mask``-disjoint
    assignment exists. If a conflict-free assignment exists but violates
    ``resource_caps`` or ``cost_cap``, returns the lowest-violation solution
    with ``feasible=False``.
    """
    num_res, caps = _validate_inputs(groups, resource_caps)
    if not groups:
        feas = (cost_cap is None or 0.0 <= cost_cap + _EPS) and all(0.0 <= c + _EPS for c in caps)
        return MMKPSolution(indices=(), value=0.0, cost=0.0, resources=(0.0,) * num_res, feasible=feas)
    if any(len(grp) == 0 for grp in groups):
        return None

    eff_cost_cap = float(cost_cap) if cost_cap is not None else None
    scales, cost_scale = _compute_scales(groups, caps, eff_cost_cap)

    # Multi-start candidate orderings for robustness on tight resource/cost instances.
    seed_orders: list[list[list[int]]] = [
        # 1. Lowest normalized sum of resources + cost (best feasibility baseline)
        [
            sorted(
                range(len(grp)),
                key=lambda j, grp=grp: (
                    sum(grp[j].resources[m] / scales[m] for m in range(num_res))
                    + (grp[j].cost / cost_scale if eff_cost_cap is not None else 0.0),
                    -grp[j].value,
                ),
            )
            for grp in groups
        ],
        # 2. Highest value first (repaired downward)
        [sorted(range(len(grp)), key=lambda j, grp=grp: (-grp[j].value, grp[j].cost)) for grp in groups],
    ]
    if eff_cost_cap is not None:
        seed_orders.append(
            [sorted(range(len(grp)), key=lambda j, grp=grp: (grp[j].cost, -grp[j].value)) for grp in groups]
        )
    # Add per-dimension minimum ordering when there are few dimensions.
    for m in range(min(num_res, 8)):
        seed_orders.append(
            [
                sorted(range(len(grp)), key=lambda j, grp=grp, m=m: (grp[j].resources[m], -grp[j].value))
                for grp in groups
            ]
        )

    best_sol: MMKPSolution | None = None
    best_viol = float("inf")
    seen_seeds: set[tuple[int, ...]] = set()
    per_seed_iters = max(20, max_iters // max(1, len(seed_orders))) if max_iters > 0 else 0

    for order in seed_orders:
        seed = _find_conflict_free_seed(groups, order)
        if seed is None:
            return None
        seed_key = tuple(seed)
        if seed_key in seen_seeds:
            continue
        seen_seeds.add(seed_key)
        sol, viol = _run_mheu_from_seed(
            groups,
            seed,
            caps,
            eff_cost_cap,
            scales,
            cost_scale,
            max(1, per_seed_iters) if max_iters > 0 else 1,
        )
        if sol.feasible:
            if (
                best_sol is None
                or not best_sol.feasible
                or sol.value > best_sol.value + _VAL_EPS
                or (abs(sol.value - best_sol.value) <= _VAL_EPS and sol.cost < best_sol.cost - _EPS)
            ):
                best_sol = sol
                best_viol = 0.0
        elif best_sol is None or (
            not best_sol.feasible
            and (viol < best_viol - 1e-12 or (abs(viol - best_viol) <= 1e-12 and sol.value > best_sol.value))
        ):
            best_sol = sol
            best_viol = viol

    return best_sol


def _prune_dominated_group(
    grp: Sequence[MMKPCandidate],
    num_res: int,
) -> list[tuple[int, MMKPCandidate]]:
    """Remove strictly dominated candidates within one group, preserving original indices."""
    ordered = sorted(
        enumerate(grp),
        key=lambda pair: (
            -pair[1].value,
            pair[1].cost,
            pair[1].resources,
            pair[1].limit_mask.bit_count(),
            pair[0],
        ),
    )
    kept: list[tuple[int, MMKPCandidate]] = []
    for orig_j, cand in ordered:
        dominated = False
        c_val = cand.value
        c_cost = cand.cost
        c_res = cand.resources
        c_mask = cand.limit_mask
        for _, k_cand in kept:
            if k_cand.value < c_val - _VAL_EPS:
                continue
            if k_cand.cost > c_cost + _EPS:
                continue
            if (k_cand.limit_mask | c_mask) != c_mask:
                continue
            if all(k_cand.resources[m] <= c_res[m] + _EPS for m in range(num_res)):
                dominated = True
                break
        if not dominated:
            kept.append((orig_j, cand))
    return kept


def _hamming_distance(a: Sequence[int], b: Sequence[int]) -> int:
    return sum(1 for x, y in zip(a, b, strict=True) if x != y)


def _select_diverse_topk(
    pool: Sequence[MMKPSolution],
    top_k: int,
    min_hamming: int,
) -> list[MMKPSolution]:
    ranked = sorted(pool, key=lambda s: (-s.value, s.cost, s.indices))
    selected: list[MMKPSolution] = []
    seen: set[tuple[int, ...]] = set()
    for sol in ranked:
        if sol.indices in seen:
            continue
        if min_hamming > 0 and any(_hamming_distance(sol.indices, prev.indices) < min_hamming for prev in selected):
            continue
        selected.append(sol)
        seen.add(sol.indices)
        if len(selected) >= top_k:
            break
    return selected


def solve_mmkp_topk(
    groups: Sequence[Sequence[MMKPCandidate]],
    *,
    resource_caps: Sequence[float],
    cost_cap: float | None = None,
    top_k: int = 8,
    min_hamming: int = 0,
    node_limit: int = 200000,
    time_limit_s: float | None = None,
) -> list[MMKPSolution]:
    """Solve MMKP for the top-K diverse feasible solutions via dominance-pruned B&B.

    Strict dominance pruning runs per group first (keeping only candidates not
    dominated in value, cost, every resource, and ``limit_mask`` subset), then
    exact suffix max-value and min-resource/cost bounds prune infeasible and
    suboptimal branches. Returned ``indices`` map back to the caller's original
    ``groups`` order and candidate indices.

    When ``min_hamming > 0``, every pair of returned solutions differs in at
    least ``min_hamming`` groups (greedy descending-value selection over the
    discovered feasible pool; the #1 solution is still the proven optimum when
    neither ``node_limit`` nor ``time_limit_s`` is hit).
    """
    if top_k <= 0:
        return []
    num_res, caps = _validate_inputs(groups, resource_caps)
    eff_cost_cap = float(cost_cap) if cost_cap is not None else None
    if not groups:
        feas = (eff_cost_cap is None or 0.0 <= eff_cost_cap + _EPS) and all(0.0 <= c + _EPS for c in caps)
        return (
            [MMKPSolution(indices=(), value=0.0, cost=0.0, resources=(0.0,) * num_res, feasible=feas)] if feas else []
        )
    if any(len(grp) == 0 for grp in groups):
        return []

    n_groups = len(groups)
    pruned: list[list[tuple[int, MMKPCandidate]]] = [_prune_dominated_group(grp, num_res) for grp in groups]

    # Iteratively strip individually infeasible candidates against min sums of other groups.
    changed = True
    while changed:
        changed = False
        min_costs = [min(c.cost for _, c in pg) for pg in pruned]
        tot_min_cost = sum(min_costs)
        min_res = [[min(c.resources[m] for _, c in pg) for m in range(num_res)] for pg in pruned]
        tot_min_res = [sum(min_res[g][m] for g in range(n_groups)) for m in range(num_res)]

        if eff_cost_cap is not None and tot_min_cost > eff_cost_cap + _EPS:
            return []
        if any(tot_min_res[m] > caps[m] + _EPS for m in range(num_res)):
            return []

        for g in range(n_groups):
            other_cost = tot_min_cost - min_costs[g]
            other_res = [tot_min_res[m] - min_res[g][m] for m in range(num_res)]
            kept_g: list[tuple[int, MMKPCandidate]] = []
            for orig_j, c in pruned[g]:
                if eff_cost_cap is not None and c.cost + other_cost > eff_cost_cap + _EPS:
                    changed = True
                    continue
                if any(c.resources[m] + other_res[m] > caps[m] + _EPS for m in range(num_res)):
                    changed = True
                    continue
                kept_g.append((orig_j, c))
            if not kept_g:
                return []
            pruned[g] = kept_g

    # Seed incumbent pool with M-HEU primal solution (never dropped even if limits hit).
    seed_pool: list[MMKPSolution] = []
    mheu_sol = solve_mmkp_mheu(groups, resource_caps=caps, cost_cap=eff_cost_cap)
    if mheu_sol is not None and mheu_sol.feasible:
        seed_pool.append(mheu_sol)

    # Order groups fail-first: smallest domain, then largest value/cost spread.
    g_order = sorted(
        range(n_groups),
        key=lambda g: (
            len(pruned[g]),
            -(max(c.value for _, c in pruned[g]) - min(c.value for _, c in pruned[g])),
            -(max(c.cost for _, c in pruned[g]) - min(c.cost for _, c in pruned[g])),
            g,
        ),
    )
    ordered_groups = [pruned[g] for g in g_order]

    # Exact suffix bounds for depth d..n_groups-1.
    suf_max_val = [0.0] * (n_groups + 1)
    suf_min_cost = [0.0] * (n_groups + 1)
    suf_min_res = [[0.0] * num_res for _ in range(n_groups + 1)]
    for d in range(n_groups - 1, -1, -1):
        og = ordered_groups[d]
        suf_max_val[d] = suf_max_val[d + 1] + max(c.value for _, c in og)
        suf_min_cost[d] = suf_min_cost[d + 1] + min(c.cost for _, c in og)
        for m in range(num_res):
            suf_min_res[d][m] = suf_min_res[d + 1][m] + min(c.resources[m] for _, c in og)

    # Fast exact heap for min_hamming <= 0; diverse bounded pool for min_hamming > 0.
    use_diverse = min_hamming > 0
    # Min-heap items: (value, -cost, indices_rev_sentinel, sol) — smallest item is worst of top-K.
    heap: list[tuple[float, float, tuple[int, ...], MMKPSolution]] = []
    heap_seen: set[tuple[int, ...]] = set()
    diverse_pool: list[MMKPSolution] = []
    diverse_seen: set[tuple[int, ...]] = set()
    diverse_selected: list[MMKPSolution] = []
    pool_cap = max(1024, top_k * 32)
    cutoff_val = -float("inf")

    def _neg_tuple(idxs: tuple[int, ...]) -> tuple[int, ...]:
        return tuple(-x for x in idxs)

    def _record_solution(sol: MMKPSolution) -> None:
        nonlocal cutoff_val, diverse_selected, diverse_pool
        if not use_diverse:
            if sol.indices in heap_seen:
                return
            item = (sol.value, -sol.cost, _neg_tuple(sol.indices), sol)
            if len(heap) < top_k:
                heapq.heappush(heap, item)
                heap_seen.add(sol.indices)
                if len(heap) == top_k:
                    cutoff_val = heap[0][0]
            elif (item[0], item[1], item[2]) > (heap[0][0], heap[0][1], heap[0][2]):
                evicted = heapq.heapreplace(heap, item)
                heap_seen.discard(evicted[3].indices)
                heap_seen.add(sol.indices)
                cutoff_val = heap[0][0]
        else:
            if sol.indices in diverse_seen:
                return
            diverse_seen.add(sol.indices)
            diverse_pool.append(sol)
            if len(diverse_selected) < top_k or sol.value >= cutoff_val - _VAL_EPS:
                diverse_selected = _select_diverse_topk(diverse_pool, top_k, min_hamming)
                if len(diverse_selected) == top_k:
                    cutoff_val = diverse_selected[-1].value
            if len(diverse_pool) > pool_cap:
                diverse_pool.sort(key=lambda s: (-s.value, s.cost, s.indices))
                # Always retain currently selected diverse winners plus best remaining leaves.
                keep_idxs = {s.indices for s in diverse_selected}
                new_pool = [s for s in diverse_pool if s.indices in keep_idxs]
                for s in diverse_pool:
                    if len(new_pool) >= pool_cap:
                        break
                    if s.indices not in keep_idxs:
                        new_pool.append(s)
                diverse_pool = new_pool
                diverse_seen.clear()
                diverse_seen.update(s.indices for s in diverse_pool)

    for s in seed_pool:
        _record_solution(s)

    chosen_orig = [0] * n_groups
    cur_res = [0.0] * num_res
    deadline = (time.perf_counter() + time_limit_s) if time_limit_s is not None else None
    nodes_visited = 0
    aborted = False

    def _branch(depth: int, cur_val: float, cur_cost: float, used_mask: int) -> None:
        nonlocal nodes_visited, aborted
        if aborted:
            return
        nodes_visited += 1
        if nodes_visited > node_limit:
            aborted = True
            return
        if deadline is not None and (nodes_visited & 255) == 0 and time.perf_counter() >= deadline:
            aborted = True
            return

        if cutoff_val > -float("inf") and cur_val + suf_max_val[depth] < cutoff_val - _VAL_EPS:
            return
        if eff_cost_cap is not None and cur_cost + suf_min_cost[depth] > eff_cost_cap + _EPS:
            return
        s_min_r = suf_min_res[depth]
        for m in range(num_res):
            if cur_res[m] + s_min_r[m] > caps[m] + _EPS:
                return

        if depth == n_groups:
            sol = MMKPSolution(
                indices=tuple(chosen_orig),
                value=cur_val,
                cost=cur_cost,
                resources=tuple(cur_res),
                feasible=True,
            )
            _record_solution(sol)
            return

        orig_g = g_order[depth]
        next_d = depth + 1
        next_max_v = suf_max_val[next_d]
        next_min_c = suf_min_cost[next_d]
        next_min_r = suf_min_res[next_d]

        for orig_j, cand in ordered_groups[depth]:
            if cand.limit_mask and (used_mask & cand.limit_mask):
                continue
            n_val = cur_val + cand.value
            if cutoff_val > -float("inf") and n_val + next_max_v < cutoff_val - _VAL_EPS:
                # ordered_groups[depth] is sorted by descending value, so later choices only have <= value.
                break
            n_cost = cur_cost + cand.cost
            if eff_cost_cap is not None and n_cost + next_min_c > eff_cost_cap + _EPS:
                continue
            c_res = cand.resources
            ok = True
            for m in range(num_res):
                if cur_res[m] + c_res[m] + next_min_r[m] > caps[m] + _EPS:
                    ok = False
                    break
            if not ok:
                continue
            chosen_orig[orig_g] = orig_j
            for m in range(num_res):
                cur_res[m] += c_res[m]
            _branch(next_d, n_val, n_cost, used_mask | cand.limit_mask)
            for m in range(num_res):
                cur_res[m] -= c_res[m]
            if aborted:
                return

    _branch(0, 0.0, 0.0, 0)

    if use_diverse:
        return _select_diverse_topk(diverse_pool, top_k, min_hamming)
    return sorted((item[3] for item in heap), key=lambda s: (-s.value, s.cost, s.indices))


def build_ring_pair_group(
    ring1_cands: Sequence[MMKPCandidate],
    ring2_cands: Sequence[MMKPCandidate],
    *,
    is_kalandra_fn: Callable[[MMKPCandidate], bool],
    make_pair_fn: Callable[[MMKPCandidate, MMKPCandidate], MMKPCandidate | None] | None = None,
) -> list[MMKPCandidate]:
    """Pair ``Ring1`` and ``Ring2`` candidates into one coupled super-group.

    Models ``Kalandra's Touch`` ("Reflects your other Ring") by mirroring the
    other ring's ``value`` and ``resources`` (``2 * other``) while summing both
    rings' ``cost`` and OR-ing their ``limit_mask`` bits.

    Excludes illegal double-``Kalandra's Touch`` pairs and any pair with
    overlapping ``limit_mask`` bits (preventing duplicate ``Limit: 1`` rings).
    When ``make_pair_fn`` is provided, it is invoked for each legal pair
    ``(r1, r2)``; returning ``None`` excludes that pair.
    """
    if not ring1_cands or not ring2_cands:
        return []
    group_idx = ring1_cands[0].group_idx
    paired: list[MMKPCandidate] = []
    for r1 in ring1_cands:
        k1 = bool(is_kalandra_fn(r1))
        for r2 in ring2_cands:
            if len(r1.resources) != len(r2.resources):
                raise ValueError(
                    f"Ring candidate resource length mismatch: {r1.cand_id!r} ({len(r1.resources)}) "
                    f"vs {r2.cand_id!r} ({len(r2.resources)})"
                )
            k2 = bool(is_kalandra_fn(r2))
            if k1 and k2:
                continue
            if r1.limit_mask and r2.limit_mask and (r1.limit_mask & r2.limit_mask):
                continue
            if make_pair_fn is not None:
                custom = make_pair_fn(r1, r2)
                if custom is not None:
                    paired.append(custom)
                continue
            if k1:
                value = 2.0 * float(r2.value)
                resources = tuple(2.0 * float(x) for x in r2.resources)
            elif k2:
                value = 2.0 * float(r1.value)
                resources = tuple(2.0 * float(x) for x in r1.resources)
            else:
                value = float(r1.value) + float(r2.value)
                resources = tuple(float(a) + float(b) for a, b in zip(r1.resources, r2.resources, strict=True))
            paired.append(
                MMKPCandidate(
                    cand_id=f"{r1.cand_id}+{r2.cand_id}",
                    group_idx=group_idx,
                    value=value,
                    cost=float(r1.cost) + float(r2.cost),
                    resources=resources,
                    limit_mask=r1.limit_mask | r2.limit_mask,
                    payload=(r1.payload, r2.payload),
                )
            )
    return paired
