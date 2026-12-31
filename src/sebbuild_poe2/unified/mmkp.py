"""Multi-Choice Multidimensional Knapsack (MMKP) solvers backed by native Blood (`mmkp_engine`).

Provides:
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

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from sebbuild_poe2.core import _blood_bridge as _bb

__all__ = [
    "MMKPCandidate",
    "MMKPSolution",
    "build_ring_pair_group",
    "solve_mmkp_mheu",
    "solve_mmkp_topk",
]

_EPS = 1e-9
_U64_MAX = (1 << 64) - 1
_I32_MAX = (1 << 31) - 1


def _pack_mmkp_csr(
    groups: Sequence[Sequence[MMKPCandidate]],
    num_res: int,
) -> tuple[list[int], list[float], list[float], list[float], list[int]] | None:
    """Pack groups into CSR buffers for Blood, or return None if unsupported (e.g. mask > u64)."""
    if len(groups) > _I32_MAX or num_res > _I32_MAX:
        return None
    group_off: list[int] = [0]
    cand_val: list[float] = []
    cand_cost: list[float] = []
    cand_res_flat: list[float] = []
    cand_mask: list[int] = []
    for grp in groups:
        for c in grp:
            mask = int(c.limit_mask)
            if mask < 0 or mask > _U64_MAX:
                return None
            cand_val.append(float(c.value))
            cand_cost.append(float(c.cost))
            if num_res:
                cand_res_flat.extend(float(r) for r in c.resources)
            cand_mask.append(mask)
        group_off.append(len(cand_val))
    if group_off[-1] > _I32_MAX:
        return None
    return group_off, cand_val, cand_cost, cand_res_flat, cand_mask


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


def solve_mmkp_mheu(
    groups: Sequence[Sequence[MMKPCandidate]],
    *,
    resource_caps: Sequence[float],
    cost_cap: float | None = None,
    max_iters: int = 200,
) -> MMKPSolution | None:
    """Solve MMKP approximately via native Blood Toyoda / Akbar M-HEU + 1-up-N-down search."""
    num_res, caps = _validate_inputs(groups, resource_caps)
    if not groups:
        feas = (cost_cap is None or 0.0 <= cost_cap + _EPS) and all(0.0 <= c + _EPS for c in caps)
        return MMKPSolution(indices=(), value=0.0, cost=0.0, resources=(0.0,) * num_res, feasible=feas)
    if any(len(grp) == 0 for grp in groups):
        return None
    eff_cost_cap = float(cost_cap) if cost_cap is not None else None
    csr = _pack_mmkp_csr(groups, num_res)
    if csr is None:
        raise ValueError("MMKP instance exceeds native Blood CSR/u64 limits")
    group_off, cand_val, cand_cost, cand_res_flat, cand_mask = csr
    eff_max_iters = max(0, min(int(max_iters), _I32_MAX))
    blood_res = _bb.solve_mmkp_mheu_blood(
        len(groups),
        num_res,
        group_off,
        cand_val,
        cand_cost,
        cand_res_flat,
        cand_mask,
        caps,
        eff_cost_cap,
        max_iters=eff_max_iters,
    )
    if blood_res is None:
        raise RuntimeError("Blood solve_mmkp_mheu returned None")
    out_res, out_indices = blood_res
    if out_res.status == 0:
        return None
    if out_res.status == 1 and len(out_indices) == len(groups):
        return _eval_selection(groups, out_indices, caps, eff_cost_cap)
    raise RuntimeError(f"Blood solve_mmkp_mheu returned unexpected status={out_res.status}")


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
    """Solve MMKP for the top-K diverse feasible solutions via native Blood dominance-pruned B&B."""
    del time_limit_s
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
    csr = _pack_mmkp_csr(groups, num_res)
    if csr is None:
        raise ValueError("MMKP instance exceeds native Blood CSR/u64 limits")
    group_off, cand_val, cand_cost, cand_res_flat, cand_mask = csr
    blood_res = _bb.solve_mmkp_topk_blood(
        n_groups,
        num_res,
        group_off,
        cand_val,
        cand_cost,
        cand_res_flat,
        cand_mask,
        caps,
        eff_cost_cap,
        top_k=min(int(top_k), _I32_MAX),
        min_hamming=max(0, min(int(min_hamming), _I32_MAX)),
        node_limit=max(0, min(int(node_limit), _I32_MAX)),
    )
    if blood_res is None:
        raise RuntimeError("Blood solve_mmkp_topk returned None")
    return [
        MMKPSolution(
            indices=orig_idxs,
            value=math.fsum(groups[g][orig_idxs[g]].value for g in range(n_groups)),
            cost=math.fsum(groups[g][orig_idxs[g]].cost for g in range(n_groups)),
            resources=tuple(
                math.fsum(groups[g][orig_idxs[g]].resources[m] for g in range(n_groups)) for m in range(num_res)
            ),
            feasible=True,
        )
        for orig_idxs, _b_val, _b_cost in blood_res
    ]


def build_ring_pair_group(
    ring1_cands: Sequence[MMKPCandidate],
    ring2_cands: Sequence[MMKPCandidate],
    *,
    is_kalandra_fn: Callable[[MMKPCandidate], bool],
    make_pair_fn: Callable[[MMKPCandidate, MMKPCandidate], MMKPCandidate | None] | None = None,
    reflect_dims: int | None = None,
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
                resources = tuple(
                    (2.0 * float(b)) if (reflect_dims is None or i < reflect_dims) else (float(a) + float(b))
                    for i, (a, b) in enumerate(zip(r1.resources, r2.resources, strict=True))
                )
            elif k2:
                value = 2.0 * float(r1.value)
                resources = tuple(
                    (2.0 * float(a)) if (reflect_dims is None or i < reflect_dims) else (float(a) + float(b))
                    for i, (a, b) in enumerate(zip(r1.resources, r2.resources, strict=True))
                )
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
