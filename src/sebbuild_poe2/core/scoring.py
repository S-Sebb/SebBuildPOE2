"""Unified 3-axis scoring contract, shared endgame target profiles, and global play-feel invariants.

Both Monk Dagger and Master at Arms Sword share ONE canonical endgame scoring law and ONE
canonical set of enemy target profiles (verified against Priority-1 `poe2db.tw` & PoB2 `ConfigOptions.lua`):
- **35% Bossing** (`boss_dps`: Lv82 Pinnacle Boss, 32M HP, 50% Ele Res, 0% Chaos Res — Arbiter/Xesht/Olroth)
- **30% Clearing** (`clear_dps`: ordinary T15/T16 map packs, 25% Ele Res / 0% Chaos Res)
- **35% Expedition Clearing** (`expedition_clear_dps`: dense waves of tougher 4.0x HP,
  1.75x Armour, 75% Ele Res, 50% Chaos Res Runic/Rare monsters; no Pinnacle bosses)
- **Strict capped defense tiebreaker** (`<= 0.010` log-DPS, i.e. <= 1.0% DPS equivalent max)
  strictly ABOVE hard survivability & PoB2 EHP floors — excess tankiness above met floors
  NEVER trades away meaningful DPS.
- **Global banned play-feel keystones:** `14540` (`Unwavering Stance`, PoE2 1.0: Movement Speed bonus from Sprinting is halved).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence

from sebbuild_poe2.core.mechanics import MonsterProfile, MonsterProfileName, monster_stats

__all__ = [
    "BANNED_PLAYFEEL_KEYSTONES",
    "BANNED_PLAYFEEL_KEYSTONE_NAMES",
    "ENDGAME_BOSS_CHAOS_RES",
    "ENDGAME_BOSS_ELE_RES",
    "ENDGAME_BOSS_HP",
    "ENDGAME_BOSS_LEVEL",
    "ENDGAME_BOSS_PROFILE",
    "ENDGAME_CLEAR_CHAOS_RES",
    "ENDGAME_CLEAR_ELE_RES",
    "EXPEDITION_CLEAR_ARMOUR_MULT",
    "EXPEDITION_CLEAR_CHAOS_RES",
    "EXPEDITION_CLEAR_ELE_RES",
    "EXPEDITION_CLEAR_HP_MULT",
    "MAX_DEFENSE_TIEBREAK_LOG",
    "UNIFIED_BOSS_WEIGHT",
    "UNIFIED_CLEAR_WEIGHT",
    "UNIFIED_EXPEDITION_CLEAR_WEIGHT",
    "capped_defense_tiebreak",
    "compute_unified_endgame_objective",
    "endgame_boss_profile",
    "find_banned_playfeel_keystones",
]

UNIFIED_BOSS_WEIGHT: float = 0.35
UNIFIED_CLEAR_WEIGHT: float = 0.30
UNIFIED_EXPEDITION_CLEAR_WEIGHT: float = 0.35
assert abs((UNIFIED_BOSS_WEIGHT + UNIFIED_CLEAR_WEIGHT + UNIFIED_EXPEDITION_CLEAR_WEIGHT) - 1.0) < 1e-12

# Canonical shared PoE2 1.0+ Endgame Target Profiles (consumed identically by Monk & MAA):
# 1. Bossing: Lv82 Pinnacle Boss (`poe2db.tw` Arbiter/Xesht/Olroth & PoB2 `ConfigOptions.lua:2117-2121,2162` = 50% Ele / 0% Chaos).
ENDGAME_BOSS_LEVEL: int = 82
ENDGAME_BOSS_PROFILE: MonsterProfileName = "pinnacle"
ENDGAME_BOSS_HP: float = 32_000_000.0
_PINNACLE_LV82_REF: MonsterProfile = monster_stats(ENDGAME_BOSS_LEVEL, ENDGAME_BOSS_PROFILE)
ENDGAME_BOSS_ELE_RES: float = float(_PINNACLE_LV82_REF.fire_res)  # 0.50
ENDGAME_BOSS_CHAOS_RES: float = float(_PINNACLE_LV82_REF.chaos_res)  # 0.00

# 2. Ordinary T15/T16 Map Clearing baseline resistances.
ENDGAME_CLEAR_ELE_RES: float = 0.25
ENDGAME_CLEAR_CHAOS_RES: float = 0.00

# 3. Expedition Clearing monster toughness profile (no Pinnacle bosses — dense waves of tougher Runic/Rare monsters).
EXPEDITION_CLEAR_HP_MULT: float = 4.0
EXPEDITION_CLEAR_ARMOUR_MULT: float = 1.75
EXPEDITION_CLEAR_ELE_RES: float = 0.75
EXPEDITION_CLEAR_CHAOS_RES: float = 0.50


def endgame_boss_profile() -> MonsterProfile:
    """Return the canonical shared Lv82 Pinnacle Boss `MonsterProfile` (50% Ele / 0% Chaos Res)."""
    return monster_stats(ENDGAME_BOSS_LEVEL, ENDGAME_BOSS_PROFILE)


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
    if (
        isinstance(cap, bool)
        or not isinstance(cap, (int, float))
        or not math.isfinite(float(cap))
        or float(cap) <= 0.0
        or not headroom_ratios
    ):
        return 0.0
    total = 0.0
    per_axis = float(cap) / float(len(headroom_ratios))
    for r in headroom_ratios:
        if math.isinf(r) and r > 0.0:
            total += per_axis
            continue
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
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(float(scale)):
        raise ValueError(f"scale must be a finite number, got {scale!r}")
    return float(scale) * (base + def_tb + qol - pen)
