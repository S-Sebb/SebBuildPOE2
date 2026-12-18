"""Deterministic two-phase Late/Chase fun & comfort selection contract.

Phase 1 (damage floor): a candidate must achieve at least ``threshold_frac`` (default ``0.75``)
of the same-archetype, same-budget, legal damage-first optimum **separately** for Boss DPS
and Clear DPS.

Phase 2 (fun & comfort): among qualifying (``hard_ok`` and passing both floors) candidates,
maximize a smooth, bounded/diminishing-return composite score covering mobility/blink,
clear feel, flashy verified triggers, button comfort, defensive headroom, sustain margin,
and a mild log-DPS tiebreak.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypeVar

T = TypeVar("T")

MIN_DAMAGE_FLOOR_FRAC: float = 0.75
_FLASHY_TRIGGER_WEIGHTS: tuple[float, ...] = (7.0, 6.0, 5.0, 4.0, 3.0)


def _finite_or(value: float, default: float = 0.0) -> float:
    return float(value) if math.isfinite(value) else default


@dataclass(frozen=True)
class DamageOptimumRef:
    """Same-archetype, same-budget, legal damage-first reference optimum for a stage."""

    stage: str
    boss_dps: float
    clear_dps: float
    boss_metric: str
    clear_metric: str
    threshold_frac: float = 0.75

    def __post_init__(self) -> None:
        if not math.isfinite(self.threshold_frac) or not (MIN_DAMAGE_FLOOR_FRAC <= self.threshold_frac <= 1.0):
            raise ValueError(
                f"threshold_frac must be finite and in [{MIN_DAMAGE_FLOOR_FRAC}, 1]; got {self.threshold_frac!r}"
            )
        if not math.isfinite(self.boss_dps) or self.boss_dps <= 0.0:
            raise ValueError(f"boss_dps must be finite and > 0; got {self.boss_dps!r}")
        if not math.isfinite(self.clear_dps) or self.clear_dps <= 0.0:
            raise ValueError(f"clear_dps must be finite and > 0; got {self.clear_dps!r}")


@dataclass(frozen=True)
class FunComfortMetrics:
    """Verified gameplay, mobility, comfort, and headroom metrics for one candidate."""

    boss_dps: float
    clear_dps: float
    clear_active_buttons: int
    boss_active_buttons: int
    clear_coverage_score: float
    herald_active_and_verified: bool
    flashy_trigger_count: int
    flashy_trigger_sources: tuple[str, ...] = ()
    has_blink: bool = False
    blink_cd_s: float = 4.0
    has_teleport_attack: bool = False
    net_move_speed_pct: float = 0.0
    ehp_headroom_ratio: float = 1.0
    phys_mh_headroom_ratio: float = 1.0
    sustain_margin_norm: float = 0.0
    auto_utility_comfort: bool = False
    extra_shade_bonus: float = 0.0


def passes_damage_floor(boss_dps: float, clear_dps: float, ref: DamageOptimumRef) -> bool:
    """Return True iff both DPS values are finite and separately meet ``ref.threshold_frac``."""
    return (
        math.isfinite(boss_dps)
        and math.isfinite(clear_dps)
        and boss_dps >= ref.threshold_frac * ref.boss_dps
        and clear_dps >= ref.threshold_frac * ref.clear_dps
    )


def damage_ratios(boss_dps: float, clear_dps: float, ref: DamageOptimumRef) -> tuple[float, float]:
    """Return ``(boss_dps / ref.boss_dps, clear_dps / ref.clear_dps)``."""
    return (boss_dps / ref.boss_dps, clear_dps / ref.clear_dps)


def compute_fun_comfort_score(metrics: FunComfortMetrics, ref: DamageOptimumRef) -> dict[str, float]:
    """Compute an itemized, finite fun & comfort score breakdown against ``ref``."""
    passes = passes_damage_floor(metrics.boss_dps, metrics.clear_dps, ref)
    boss_ratio, clear_ratio = damage_ratios(metrics.boss_dps, metrics.clear_dps, ref)

    blink_cd = _finite_or(metrics.blink_cd_s, 4.0)
    blink_pts = 18.0 * (1.0 + 0.15 * min(2.0, max(0.0, 3.5 / max(1.0, blink_cd) - 1.0))) if metrics.has_blink else 0.0
    tp_pts = 6.0 if metrics.has_teleport_attack else 0.0
    ms_pct = _finite_or(metrics.net_move_speed_pct, 0.0)
    ms_pts = 12.0 * math.log1p(ms_pct / 35.0) if ms_pct >= 0.0 else -20.0 * abs(ms_pct) / 30.0
    mobility_blink = blink_pts + tp_pts + ms_pts

    if metrics.clear_active_buttons <= 1:
        clear_btn_pts = 14.0
    elif metrics.clear_active_buttons == 2:
        clear_btn_pts = 10.0
    elif metrics.clear_active_buttons == 3:
        clear_btn_pts = 4.0
    else:
        clear_btn_pts = 0.0
    cov = _finite_or(metrics.clear_coverage_score, 0.0)
    clear_feel = clear_btn_pts + 12.0 * min(1.5, max(0.0, cov))

    herald_pts = 10.0 if metrics.herald_active_and_verified else 0.0
    trig_cnt = min(len(_FLASHY_TRIGGER_WEIGHTS), max(0, int(metrics.flashy_trigger_count)))
    trig_pts = sum(_FLASHY_TRIGGER_WEIGHTS[:trig_cnt])
    shade = _finite_or(metrics.extra_shade_bonus, 0.0)
    flashy_triggers = herald_pts + trig_pts + 4.0 * min(1.0, max(0.0, shade))

    boss_btn_pts = 10.0 * max(0.0, 1.0 - max(0, int(metrics.boss_active_buttons) - 2) * 0.20)
    comfort_buttons = boss_btn_pts + (5.0 if metrics.auto_utility_comfort else 0.0)

    ehp_ratio = _finite_or(metrics.ehp_headroom_ratio, 0.0)
    phys_ratio = _finite_or(metrics.phys_mh_headroom_ratio, 0.0)
    comfort_defense = 18.0 * math.log1p(max(0.0, ehp_ratio - 1.0)) + 10.0 * math.log1p(max(0.0, phys_ratio - 1.0))

    sustain = _finite_or(metrics.sustain_margin_norm, 0.0)
    comfort_sustain = 12.0 * min(1.5, max(0.0, sustain))

    if passes:
        dps_tiebreak = 6.0 * (
            math.log(max(ref.threshold_frac, boss_ratio) / ref.threshold_frac)
            + math.log(max(ref.threshold_frac, clear_ratio) / ref.threshold_frac)
        )
    else:
        dps_tiebreak = 0.0

    total = (
        mobility_blink
        + clear_feel
        + flashy_triggers
        + comfort_buttons
        + comfort_defense
        + comfort_sustain
        + dps_tiebreak
    )

    return {
        "total": total,
        "mobility_blink": mobility_blink,
        "clear_feel": clear_feel,
        "flashy_triggers": flashy_triggers,
        "comfort_buttons": comfort_buttons,
        "comfort_defense": comfort_defense,
        "comfort_sustain": comfort_sustain,
        "dps_tiebreak": dps_tiebreak,
        "boss_ratio": _finite_or(boss_ratio, 0.0),
        "clear_ratio": _finite_or(clear_ratio, 0.0),
        "passes_floor": 1.0 if passes else 0.0,
    }


def rank_fun_comfort_key(
    hard_ok: bool,
    metrics: FunComfortMetrics,
    ref: DamageOptimumRef,
    *,
    breakdown: dict[str, float] | None = None,
) -> tuple[bool, bool, float, float, float]:
    """Deterministic sort key (higher is better) for two-phase fun & comfort ranking."""
    bd = compute_fun_comfort_score(metrics, ref) if breakdown is None else breakdown
    passes = bd["passes_floor"] >= 0.5
    boss_key = metrics.boss_dps if math.isfinite(metrics.boss_dps) else 0.0
    clear_key = metrics.clear_dps if math.isfinite(metrics.clear_dps) else 0.0
    return (bool(hard_ok), passes, bd["total"], boss_key, clear_key)


def select_fun_comfort_winner(
    candidates: Sequence[tuple[T, bool, FunComfortMetrics]],
    ref: DamageOptimumRef,
) -> tuple[T, dict[str, float]] | None:
    """Return the highest-ranked candidate with ``hard_ok=True`` and ``passes_floor=True``."""
    best_item: T | None = None
    best_breakdown: dict[str, float] | None = None
    best_key: tuple[bool, bool, float, float, float, int] | None = None

    for idx, (item, hard_ok, metrics) in enumerate(candidates):
        if not hard_ok:
            continue
        breakdown = compute_fun_comfort_score(metrics, ref)
        if breakdown["passes_floor"] < 0.5:
            continue
        key = (*rank_fun_comfort_key(True, metrics, ref, breakdown=breakdown), -idx)
        if best_key is None or key > best_key:
            best_key = key
            best_item = item
            best_breakdown = breakdown

    if best_breakdown is None:
        return None
    return (best_item, best_breakdown)  # type: ignore[return-value]
