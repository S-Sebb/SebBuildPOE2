"""Unified 3-axis scoring contract and global play-feel invariants shared by all builds.

Both Monk Dagger and Master at Arms Sword share ONE canonical endgame scoring law:
- **35% Bossing** (`boss_dps`: Lv82 Pinnacle Boss, 32M HP, 50% Ele Res, 30% Chaos Res)
- **30% Clearing** (`clear_dps`: ordinary T15/T16 map packs)
- **35% Expedition Clearing** (`expedition_clear_dps`: dense waves of tougher 4.0x HP,
  1.75x Armour, 75% Ele Res, 50% Chaos Res Runic/Rare monsters; no Pinnacle bosses)
- **Strict capped defense tiebreaker** (`<= 0.010` log-DPS, i.e. <= 1.0% DPS equivalent max)
  strictly ABOVE hard survivability & PoB2 EHP floors — excess tankiness above met floors
  NEVER trades away meaningful DPS.
- **Global banned play-feel keystones:** `14540` (`Unwavering Stance`, Cannot Dodge Roll).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence

__all__ = [
    "BANNED_PLAYFEEL_KEYSTONES",
    "BANNED_PLAYFEEL_KEYSTONE_NAMES",
    "MAX_DEFENSE_TIEBREAK_LOG",
    "UNIFIED_BOSS_WEIGHT",
    "UNIFIED_CLEAR_WEIGHT",
    "UNIFIED_EXPEDITION_CLEAR_WEIGHT",
    "capped_defense_tiebreak",
    "compute_unified_endgame_objective",
    "find_banned_playfeel_keystones",
]

UNIFIED_BOSS_WEIGHT: float = 0.35
UNIFIED_CLEAR_WEIGHT: float = 0.30
UNIFIED_EXPEDITION_CLEAR_WEIGHT: float = 0.35
assert abs((UNIFIED_BOSS_WEIGHT + UNIFIED_CLEAR_WEIGHT + UNIFIED_EXPEDITION_CLEAR_WEIGHT) - 1.0) < 1e-12

# Strictly capped near-tie defensive tiebreaker above met hard floors (<= 1.0% DPS equivalent total).
MAX_DEFENSE_TIEBREAK_LOG: float = 0.010

# PoE2 1.0+ keystones banned globally for mandatory play-feel reasons.
# 14540 = Unwavering Stance ("Cannot be Light Stunned; Movement Speed bonus from Sprinting is halved",
# tree-1.0.0.json:53201-53212).
BANNED_PLAYFEEL_KEYSTONES: frozenset[str] = frozenset({"14540"})
BANNED_PLAYFEEL_KEYSTONE_NAMES: dict[str, str] = {
    "14540": "Unwavering Stance (halves Sprint Movement Speed bonus)",
}


def find_banned_playfeel_keystones(nodes: Iterable[str]) -> list[str]:
    """Return sorted banned play-feel keystone node IDs present in ``nodes``."""
    return sorted({str(n) for n in nodes} & BANNED_PLAYFEEL_KEYSTONES, key=int)


def capped_defense_tiebreak(
    headroom_ratios: Sequence[float],
    *,
    cap: float = MAX_DEFENSE_TIEBREAK_LOG,
) -> float:
    """Smooth, strictly capped ``[0, cap]`` near-tie defense bonus above hard floors.

    Each ratio ``r`` is ``actual / floor``; ratios ``<= 1.0`` contribute ``0.0``.
    Even infinite excess EHP/Life/MaxHit can never exceed ``cap`` (default ``0.010``,
    i.e. ``<= 1.0%`` DPS equivalent), preventing excess tankiness from overriding DPS.
    """
    if cap <= 0.0 or not headroom_ratios:
        return 0.0
    total = 0.0
    per_axis = float(cap) / float(len(headroom_ratios))
    for r in headroom_ratios:
        rv = float(r) if math.isfinite(r) else 0.0
        excess = max(0.0, rv - 1.0)
        if excess > 0.0:
            total += per_axis * (1.0 - math.exp(-2.0 * excess))
    return min(float(cap), total)


def compute_unified_endgame_objective(
    boss_dps: float,
    clear_dps: float,
    expedition_clear_dps: float,
    *,
    def_headroom_ratios: Sequence[float] = (),
    qol_bonus: float = 0.0,
    floor_penalty: float = 0.0,
    scale: float = 1.0,
) -> float:
    """Compute the canonical 3-axis endgame objective shared across Monk and Master at Arms.

    ``J = 0.35 * ln(boss_dps) + 0.30 * ln(clear_dps) + 0.35 * ln(expedition_clear_dps)``
    ``    + capped_defense_tiebreak(def_headroom_ratios) + qol_bonus - floor_penalty``

    When ``scale == 1.0``, a ``+1%`` uniform DPS gain adds ``+0.010`` to the objective.
    """
    b = max(1.0, float(boss_dps) if math.isfinite(boss_dps) else 1.0)
    c = max(1.0, float(clear_dps) if math.isfinite(clear_dps) else 1.0)
    ec = max(1.0, float(expedition_clear_dps) if math.isfinite(expedition_clear_dps) else 1.0)
    base = (
        UNIFIED_BOSS_WEIGHT * math.log(b)
        + UNIFIED_CLEAR_WEIGHT * math.log(c)
        + UNIFIED_EXPEDITION_CLEAR_WEIGHT * math.log(ec)
    )
    def_tb = capped_defense_tiebreak(def_headroom_ratios)
    qol = float(qol_bonus) if math.isfinite(qol_bonus) else 0.0
    pen = float(floor_penalty) if math.isfinite(floor_penalty) else 0.0
    return float(scale) * (base + def_tb + qol - pen)
