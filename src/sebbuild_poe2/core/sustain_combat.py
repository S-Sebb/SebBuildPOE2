"""
Shared PoE2 1.0 Combat, Defence, Sustain, Ailment, Glory & Spirit Modules.

Every formula in this module is wired directly to `sebbuild_poe2.core.mechanics` (single source of truth for PoE2 1.0
monster tables, leech resistance, hit/evade/deflect/armour/shifted mitigation, ailments, Bleed, Spirit reservation, and
campaign rewards).

Components:
  1. `AilmentTracker` + `HitSourceFlags` (fast rolling queues, Chill `<30%` ignored, Freeze / Biting Frost, Shock,
     8s Flammability -> 5s Ignite, Bleed `30%/s` 8s `×2` Aggravated bypassing ES, Blind `-20%` EV/Acc, Unbound Fury +
     PoE2 1.0 `Unbound Avatar` 50% more Ele with zero ailment bonus, Echoing*, Crashing Wave, Agile Succession,
     Vile Wounds, Elemental Expression feeds, and strict NO Herald self-chaining).
  2. `LeechSustainLedger` (chronological PoE2 1.0 Life/Mana/Blood-Magic simulator with Lv82 `93.16%` leech res,
     instant leech split BEFORE `Hale Heart` recovery-rate scaling, flat+pct regen combined BEFORE regen-rate scaling,
     full-pool clearing, exact expiry timestamps, Recoup, On-Hit, Flasks with `Lavianga's Spirits` `tot_mreg_pct`
     strictly gated on `Celestial Concoction` `54425`, and unrounded float sustain gates).
  3. `sim_glory_uptime` + `eclipse_duration_stepped` (War Banner 0.5s ICD + Eclipse ordinary 20Q 25% retain 40%
     Glory, 3.0s grace, stepped 1000ms drain, and `Glorious Anticipation` `+1 Glory/2s` vs Rare/Unique).
  4. `compute_defense_summary` + `campaign_ledger` (Early=75/Mid=85/Late=95/Chase=98, zero Expedition Boons -> `-45%`
     Ele Res with 3 Resistance Tattoos, Lv82 monster tables, `...and Protect me from Harm` 25% less EV, `Cloak of
     Flame` pre-Armour Phys-to-Fire shift + pre-res Armour-to-Ele via `mitigate_shifted_hit`/`shifted_max_hit`,
     3-part `Rakiata's Lesson`, CI `life=1`/`chaos_max_hit=math.inf`, MoM, Deflection, Evasion, Blind).
  5. `compute_spirit_ledger` (`host_spirit_reservation`, `Lead me through Grace` stripping ALL equipment & jewel-item
     flat Spirit while preserving passive-area Spirit, and `Flesh Crucible` `less Spirit`).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from sebbuild_poe2.core import mechanics as mech

#: PoE2 1.0 `Unbound Avatar` (`data/poe2db_1.0/Unbound_Avatar.txt:91-116`): 50% more Ele, ZERO ailment chance/buildup bonus.
UNBOUND_AVATAR_MORE_ELE: float = 1.50
UNBOUND_AVATAR_AILMENT_BONUS: float = 0.0

#: PoE2 1.0 `Blind` (`data/poe2db_1.0/Keywords.txt:182-187`): 20% less Accuracy & Evasion Rating for 4.0s.
BLIND_LESS_EV_ACC_FRAC: float = 0.20
BLIND_BASE_DURATION_S: float = 4.0

#: PoE2 1.0 `...and Protect me from Harm` (`tree-1.0.0.json` node `65173`): 25% less Evasion Rating.
PROTECT_ME_FROM_HARM_EV_MULT: float = 0.75

#: `Celestial Concoction` passive tree node ID (`tree-1.0.0.json` node `54425`).
CELESTIAL_CONCOCTION_NODE_ID: str = "54425"

# Module-level cached constants from `core.mechanics` for hot-loop access
_FREEZE_DMG_SCALE: float = mech.FREEZE_DAMAGE_SCALE
_CHILL_EFF_FRAC: float = mech.CHILL_EFFECT_MULTIPLIER / 100.0
_CHILL_MIN_MAG: float = mech.CHILL_MIN_MAGNITUDE
_SHOCK_CHANCE_MULT: float = mech.SHOCK_CHANCE_MULTIPLIER
_IGNITE_CHANCE_MULT: float = mech.IGNITE_CHANCE_MULTIPLIER
_FLAM_DUR_S: float = mech.BASE_FLAMMABILITY_DURATION_S
_MATH_FLOOR = math.floor
_MATH_PROD = math.prod


# ===========================================================================
# 1. Unified Fast Rolling Ailment, Bleed, Blind & Combat-State Tracker
# ===========================================================================


@dataclass(frozen=True)
class HitSourceFlags:
    """Per-source ailment capability flags — enforces strict NO Herald self-chaining (`Herald_of_*.txt`)."""

    can_chill: bool = True
    can_freeze: bool = True
    can_shock: bool = True
    can_ignite: bool = True
    can_bleed: bool = True
    can_blind: bool = True
    can_grant_unbound_fury: bool = True
    is_player: bool = True
    is_shade: bool = False
    source_skill: str | None = None


DEFAULT_PLAYER_FLAGS: HitSourceFlags = HitSourceFlags()
#: Shade Echoes/Dashes are actor-distinct (`is_player=False, is_shade=True`) while preserving their originating skill
#: provenance via `source_skill` (`data/poe2db_1.0/Shade.txt:252`, `Shadow_Assault.txt:40-49`).
SHADE_HIT_FLAGS: HitSourceFlags = HitSourceFlags(is_player=False, is_shade=True, can_grant_unbound_fury=False)
ELEMENTAL_EXPRESSION_FLAGS: HitSourceFlags = HitSourceFlags(
    is_player=True, can_bleed=False, source_skill="elemental_expression"
)
#: PoE2 1.0 Herald self-chain bans verified in Priority 1 datamines:
#: - `Herald of Ice`: `data/poe2db_1.0/Herald_of_Ice.txt:139` (`never freeze [1]`)
#: - `Herald of Thunder`: `data/poe2db_1.0/Herald_of_Thunder.txt:37` (`never shock [1]`)
#: - `Herald of Blood`: PoB2 GGPK `Data/Skills/act_str.lua:7650` (`cannot_cause_bleeding` on Explosion statSet[2])
HERALD_OF_ICE_FLAGS: HitSourceFlags = HitSourceFlags(can_freeze=False, source_skill="herald_of_ice")
HERALD_OF_THUNDER_FLAGS: HitSourceFlags = HitSourceFlags(can_shock=False, source_skill="herald_of_thunder")
HERALD_OF_BLOOD_FLAGS: HitSourceFlags = HitSourceFlags(can_bleed=False, source_skill="herald_of_blood")


class _TrackedEventList(list):
    """Lightweight `list` subclass with a mutation counter so `AilmentTracker` caches never go stale."""

    __slots__ = ("_ver",)

    def __new__(cls, *args, **kwargs):
        obj = super().__new__(cls)
        obj._ver = 0
        return obj

    def __init__(self, iterable=()):
        super().__init__(iterable)
        self._ver = 0

    def __setitem__(self, idx, val):
        super().__setitem__(idx, val)
        self._ver += 1

    def __delitem__(self, idx):
        super().__delitem__(idx)
        self._ver += 1

    def append(self, val):
        super().append(val)
        self._ver += 1

    def extend(self, vals):
        super().extend(vals)
        self._ver += 1

    def insert(self, idx, val):
        super().insert(idx, val)
        self._ver += 1

    def pop(self, idx=-1):
        res = super().pop(idx)
        self._ver += 1
        return res

    def remove(self, val):
        super().remove(val)
        self._ver += 1

    def clear(self):
        super().clear()
        self._ver += 1

    def sort(self, *, key=None, reverse=False):
        super().sort(key=key, reverse=reverse)
        self._ver += 1

    def reverse(self):
        super().reverse()
        self._ver += 1

    def __iadd__(self, other):
        res = super().__iadd__(other)
        self._ver += 1
        return res

    def __imul__(self, n):
        res = super().__imul__(n)
        self._ver += 1
        return res


@dataclass
class AilmentTracker:
    """Fast rolling PoE2 1.0 ailment, Bleed, Blind, Crit-history, Hit-history & Unbound Fury tracker.

    Preserves PR #16's fast-paths and exact piecewise-constant integration (`_queue_prob`, `_integrate_queue`,
    `_integrate_two_queues`, `integrate_uptimes`) while wiring Chill, Freeze, Shock, Flammability, Ignite, and Bleed
    directly to `sebbuild_poe2.core.mechanics`.
    """

    ailment_threshold: float = 71_303.0  # Lv82 monsterAilmentThresholdTable
    poise_threshold: float = 236_905.0  # Lv82 monsterPoiseThresholdTable
    boss_poise_mult: float = mech.POISE_MORE_PINNACLE
    freeze_buildup_mult: float = 1.0
    freeze_dur_mult: float = 1.0
    chill_dur_mult: float = 1.0
    chill_mag_mult: float = 1.0
    shock_chance_mult: float = 1.0
    shock_val: float = 0.20
    ignite_chance_mult: float = 1.0
    bleed_chance: float = 0.0
    bleed_mag_mult: float = 1.0
    bleed_dur_mult: float = 1.0
    bleed_faster_mult: float = 1.0
    bleed_aggravated: bool = False
    frozen_cold_taken_add: float = 0.0
    blind_chance_on_hit: float = 0.0
    blind_effect_mult: float = 1.0
    blind_dur: float = BLIND_BASE_DURATION_S
    use_unbound: bool = False
    has_ice_bite2: bool = False
    has_harness: bool = False
    track_echoing: bool = True
    track_crit_8s: bool = True
    #: Optional keyword-only skill identifier restricting `Ice Bite` buff triggers strictly to Freezes inflicted by the
    #: supported skill (`data/poe2db_1.0/Ice_Bite_II.txt:65-88`). Kept `kw_only=True` so positional `AilmentTracker`
    #: construction never shifts, and defaulting to `None` preserves backward compatibility for legacy callers.
    ice_bite_source_skill: str | None = field(default=None, kw_only=True)
    ignite_dur: float = field(default=5.0, kw_only=True)
    shock_dur: float = field(default=8.0, kw_only=True)

    # Dynamic combat state
    unb_fury: float = 0.0
    freeze_buildup: float = 0.0
    freeze_count: int = 0
    ss_freezes: int = 0
    last_freeze_t: float = -100.0
    freeze_start_t: float = -100.0
    frozen_by_player: bool = False
    chill_until_t: float = -1.0
    chilled_ground_until_t: float = -1.0
    freeze_until_t: float = -1.0
    ice_bite_until_t: float = -1.0
    last_player_chill_t: float = -1e9
    last_player_shock_t: float = -1e9
    last_player_ignite_t: float = -1e9
    last_crit_t: float = -1e9
    last_hit_t: float = -1e9
    shroud_blind_start_t: float = -1e9
    shroud_blind_until_t: float = -1.0
    shroud_blind_windows: list[tuple[float, float]] = field(default_factory=list)

    # Exact active `(start_t, end_t)` intervals (preventing retroactive uptime before a hit occurred!)
    chill_windows: list[tuple[float, float]] = field(default_factory=list)
    chilled_ground_windows: list[tuple[float, float]] = field(default_factory=list)
    freeze_windows: list[tuple[float, float]] = field(default_factory=list)
    player_freeze_windows: list[tuple[float, float]] = field(default_factory=list)
    hit_rec_windows: list[tuple[float, float]] = field(default_factory=list)
    player_chill_rec_windows: list[tuple[float, float]] = field(default_factory=list)

    # Rolling queues: (expiry_t, q_not_active) or (expiry_t, magnitude)
    shock_events: list[tuple[float, float]] = field(default_factory=_TrackedEventList)
    flam_events: list[tuple[float, float]] = field(default_factory=_TrackedEventList)
    ignite_events: list[tuple[float, float, float]] = field(default_factory=list)  # (expiry_t, q_not_ig, start_t)
    bleed_events: list[tuple[float, float, float, float]] = field(
        default_factory=list
    )  # (expiry_t, q_not_bl, bleed_dps, start_t)
    player_shock_rec_events: list[tuple[float, float]] = field(default_factory=list)
    player_ignite_rec_events: list[tuple[float, float]] = field(default_factory=list)
    crit_8s_events: list[tuple[float, float]] = field(default_factory=list)
    blind_events: list[tuple[float, float]] = field(default_factory=list)

    # Internal fast-path caches (auto-invalidated on any external rebind or in-place mutation)
    _last_pruned_t: float = field(default=-1e18, init=False, repr=False, compare=False)
    _flam_sum: float = field(default=0.0, init=False, repr=False, compare=False)
    _flam_list_ref: _TrackedEventList | None = field(default=None, init=False, repr=False, compare=False)
    _flam_ver: int = field(default=-1, init=False, repr=False, compare=False)
    _flam_monotonic: bool = field(default=True, init=False, repr=False, compare=False)
    _flam_last_ex: float = field(default=-1e18, init=False, repr=False, compare=False)
    _shock_qs: list[float] = field(default_factory=list, init=False, repr=False, compare=False)
    _shock_list_ref: _TrackedEventList | None = field(default=None, init=False, repr=False, compare=False)
    _shock_ver: int = field(default=-1, init=False, repr=False, compare=False)
    _shock_monotonic: bool = field(default=True, init=False, repr=False, compare=False)
    _shock_last_ex: float = field(default=-1e18, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.shock_events, _TrackedEventList):
            self.shock_events = _TrackedEventList(self.shock_events)
        if not isinstance(self.flam_events, _TrackedEventList):
            self.flam_events = _TrackedEventList(self.flam_events)
        ev = self.shock_events
        self._shock_list_ref = ev
        self._shock_ver = ev._ver
        if ev:
            self._shock_qs = [q for _, q in ev]
            self._shock_monotonic = all(ev[i][0] <= ev[i + 1][0] for i in range(len(ev) - 1))
            self._shock_last_ex = ev[-1][0]
        fl = self.flam_events
        self._flam_list_ref = fl
        self._flam_ver = fl._ver
        if fl:
            self._flam_sum = sum(m for _, m in fl)
            self._flam_monotonic = all(fl[i][0] <= fl[i + 1][0] for i in range(len(fl) - 1))
            self._flam_last_ex = fl[-1][0]

    @classmethod
    def for_monster(cls, monster: mech.MonsterProfile, **kwargs: object) -> AilmentTracker:
        """Create an `AilmentTracker` pre-populated with exact PoB2 Lv-matched `MonsterProfile` thresholds."""
        return cls(
            ailment_threshold=float(monster.ailment_threshold),
            poise_threshold=float(monster.poise_threshold),
            boss_poise_mult=float(monster.poise_threshold_mult),
            **kwargs,  # type: ignore[arg-type]
        )

    @staticmethod
    def _prune_ev_list(events: list, cutoff: float) -> None:
        """Out-of-order-safe queue prune: O(1)/slice when monotonic, exact filter otherwise."""
        if not events:
            return
        n = len(events)
        if n == 1:
            if events[0][0] <= cutoff:
                events.clear()
            return
        prev_ex = events[0][0]
        mono = True
        has_exp = prev_ex <= cutoff
        for j in range(1, n):
            ex = events[j][0]
            if ex < prev_ex:
                mono = False
            if ex <= cutoff:
                has_exp = True
            prev_ex = ex
        if not has_exp:
            return
        if not mono:
            events[:] = [e for e in events if e[0] > cutoff]
            return
        if events[-1][0] <= cutoff:
            events.clear()
            return
        i = 1
        while i < n and events[i][0] <= cutoff:
            i += 1
        del events[:i]

    def _prune(self, now_t: float) -> None:
        if not self.shock_events and (not self._shock_monotonic or self._shock_qs or self._shock_last_ex > -1e17):
            self._shock_qs.clear()
            self._shock_monotonic = True
            self._shock_last_ex = -1e18
            self._shock_ver = self.shock_events._ver if self.shock_events is self._shock_list_ref else -1
        if not self.flam_events and (not self._flam_monotonic or self._flam_sum != 0.0 or self._flam_last_ex > -1e17):
            self._flam_sum = 0.0
            self._flam_monotonic = True
            self._flam_last_ex = -1e18
            self._flam_ver = self.flam_events._ver if self.flam_events is self._flam_list_ref else -1
        cutoff = now_t + 1e-9
        # Direct short-circuit checks avoid generator/tuple allocations on every hit.
        if (
            now_t == self._last_pruned_t
            and self.shock_events is self._shock_list_ref
            and self.flam_events is self._flam_list_ref
            and self.shock_events._ver == self._shock_ver
            and self.flam_events._ver == self._flam_ver
            and not self.ignite_events
            and not self.bleed_events
            and not self.player_shock_rec_events
            and not self.player_ignite_rec_events
            and not self.crit_8s_events
            and not self.blind_events
        ):
            return
        self._last_pruned_t = now_t
        ev = self.shock_events
        if ev:
            sh_synced = ev is self._shock_list_ref and ev._ver == self._shock_ver
            if sh_synced and self._shock_monotonic:
                if ev[0][0] <= cutoff:
                    if ev[-1][0] <= cutoff:
                        ev.clear()
                        self._shock_qs.clear()
                        self._shock_monotonic = True
                        self._shock_ver = ev._ver
                        self._shock_last_ex = -1e18
                    else:
                        i = 1
                        n = len(ev)
                        while i < n and ev[i][0] <= cutoff:
                            i += 1
                        del ev[:i]
                        del self._shock_qs[:i]
                        self._shock_ver = ev._ver
            else:
                if any(e[0] <= cutoff for e in ev):
                    ev[:] = [e for e in ev if e[0] > cutoff]
                    if ev is self._shock_list_ref:
                        self._shock_qs = [q for _, q in ev]
                        self._shock_monotonic = all(ev[i][0] <= ev[i + 1][0] for i in range(len(ev) - 1))
                        self._shock_last_ex = ev[-1][0] if ev else -1e18
                        self._shock_ver = ev._ver
                    else:
                        self._shock_qs.clear()
                elif ev is self._shock_list_ref:
                    self._shock_qs = [q for _, q in ev]
                    self._shock_monotonic = all(ev[i][0] <= ev[i + 1][0] for i in range(len(ev) - 1))
                    self._shock_last_ex = ev[-1][0]
                    self._shock_ver = ev._ver
        ev = self.flam_events
        if ev:
            fl_synced = ev is self._flam_list_ref and ev._ver == self._flam_ver
            if fl_synced and self._flam_monotonic:
                if ev[0][0] <= cutoff:
                    if ev[-1][0] <= cutoff:
                        ev.clear()
                        self._flam_sum = 0.0
                        self._flam_monotonic = True
                        self._flam_last_ex = -1e18
                        self._flam_ver = ev._ver
                    else:
                        i = 1
                        n = len(ev)
                        while i < n and ev[i][0] <= cutoff:
                            i += 1
                        sub = 0.0
                        for j in range(i):
                            sub += ev[j][1]
                        del ev[:i]
                        self._flam_sum -= sub
                        if self._flam_sum < 1.5:
                            s = 0.0
                            for _, m in ev:
                                s += m
                            self._flam_sum = s
                        self._flam_ver = ev._ver
            else:
                if any(e[0] <= cutoff for e in ev):
                    ev[:] = [e for e in ev if e[0] > cutoff]
                if ev is self._flam_list_ref:
                    s = 0.0
                    mono = True
                    prev_ex = -1e18
                    for ex_fl, m_fl in ev:
                        s += m_fl
                        if ex_fl < prev_ex:
                            mono = False
                        prev_ex = ex_fl
                    self._flam_sum = s
                    self._flam_monotonic = mono
                    self._flam_last_ex = prev_ex
                    self._flam_ver = ev._ver
                else:
                    self._flam_ver = -1
        if self.ignite_events:
            self._prune_ev_list(self.ignite_events, cutoff)
        if self.bleed_events:
            self._prune_ev_list(self.bleed_events, cutoff)
        if self.player_shock_rec_events:
            self._prune_ev_list(self.player_shock_rec_events, cutoff)
        if self.player_ignite_rec_events:
            self._prune_ev_list(self.player_ignite_rec_events, cutoff)
        if self.crit_8s_events:
            self._prune_ev_list(self.crit_8s_events, cutoff)
        if self.blind_events:
            self._prune_ev_list(self.blind_events, cutoff)

    @staticmethod
    def _record_recent_window(windows: list[tuple[float, float]], now_t: float) -> None:
        end_t = now_t + 4.0
        if windows and windows[-1][0] <= now_t <= windows[-1][1]:
            if end_t > windows[-1][1]:
                windows[-1] = (windows[-1][0], end_t)
        else:
            windows.append((now_t, end_t))

    def on_shroud_cast(self, now_t: float, *, applies_blind: bool = True, hits_target: bool = True) -> None:
        """Record a Shroud cast separating <=2.5m hit radius from <=8.0m Unique Blind radius."""
        if hits_target:
            self.last_hit_t = max(self.last_hit_t, now_t)
            self._record_recent_window(self.hit_rec_windows, now_t)
        if applies_blind:
            if self.shroud_blind_start_t <= -1e8 or now_t > self.shroud_blind_until_t:
                self.shroud_blind_start_t = now_t
            end_b = now_t + self.blind_dur
            self.shroud_blind_until_t = max(self.shroud_blind_until_t, end_b)
            wins_b = self.shroud_blind_windows
            if wins_b and wins_b[-1][0] <= now_t <= wins_b[-1][1]:
                if end_b > wins_b[-1][1]:
                    wins_b[-1] = (wins_b[-1][0], end_b)
            else:
                wins_b.append((now_t, end_b))

    def _on_hit_group_pos(
        self,
        now_t: float,
        n_hits: int,
        total_dmg: float,
        cold_dmg: float,
        fire_dmg: float,
        light_dmg: float,
        phys_pre_mit_dmg: float,
        flags: HitSourceFlags,
        unb_on: bool,
        in_steady: bool,
        p_hit_crit: float,
        bleed_chance_override: float | None,
        enemy_moving: bool,
        source_skill: str | None = None,
        ignite_dur_override: float | None = None,
    ) -> None:
        self._prune(now_t)
        n_h = int(n_hits)
        if n_h <= 0 or total_dmg <= 0.0:
            return

        is_player = flags.is_player
        if is_player:
            self.last_hit_t = max(self.last_hit_t, now_t)
            self._record_recent_window(self.hit_rec_windows, now_t)
            if p_hit_crit > 0.0:
                self.last_crit_t = max(self.last_crit_t, now_t)
                if self.track_crit_8s:
                    q_nc = (1.0 - (min(1.0, p_hit_crit))) ** n_h
                    ex_c = now_t + 8.0
                    c_ev = self.crit_8s_events
                    if c_ev and c_ev[-1][0] == ex_c:
                        c_ev[-1] = (ex_c, c_ev[-1][1] * q_nc)
                    else:
                        c_ev.append((ex_c, q_nc))

        # Unbound Avatar (PoE2 1.0): All Hit damage contributes to Chill/Freeze/Shock/Ignite; ZERO ailment bonus!
        # Use direct division (not reciprocal multiplication) for bit-exact threshold parity!
        per_tot = total_dmg / n_h
        per_cold = per_tot if unb_on else (cold_dmg / n_h if cold_dmg > 0.0 else 0.0)
        per_fire = per_tot if unb_on else (fire_dmg / n_h if fire_dmg > 0.0 else 0.0)
        per_light = per_tot if unb_on else (light_dmg / n_h if light_dmg > 0.0 else 0.0)
        per_phys = phys_pre_mit_dmg / n_h if phys_pre_mit_dmg > 0.0 else 0.0

        # 1. Freeze buildup (`core.mechanics.freeze_buildup_fraction`); strictly gated on `flags.can_freeze`!
        if flags.can_freeze and now_t >= self.freeze_until_t and per_cold > 0.0:
            if now_t - self.last_freeze_t > 30.0:
                self.freeze_count = 0
            diminish = 1.5**self.freeze_count
            diminish = min(diminish, 4.0)
            eff_th = _MATH_FLOOR(self.poise_threshold * (self.boss_poise_mult * diminish))
            step_frac = (
                (_FREEZE_DMG_SCALE * (per_cold * n_h) * self.freeze_buildup_mult / eff_th) if eff_th > 0 else 0.0
            )
            if step_frac > 0.0:
                self.freeze_buildup += step_frac
                if self.freeze_buildup >= 1.0:
                    self.freeze_buildup = 0.0
                    self.freeze_count += 1
                    if in_steady:
                        self.ss_freezes += 1
                    self.last_freeze_t = now_t
                    self.freeze_start_t = now_t
                    f_dur = max(0.1, self.freeze_dur_mult)
                    f_end = now_t + 4.0 * f_dur
                    self.freeze_until_t = f_end
                    self.freeze_windows.append((now_t, f_end))
                    self.frozen_by_player = is_player
                    if is_player:
                        self.player_freeze_windows.append((now_t, f_end))
                    cg_end = now_t + 6.0
                    self.chilled_ground_until_t = max(self.chilled_ground_until_t, cg_end)
                    cg_w = self.chilled_ground_windows
                    if cg_w and cg_w[-1][0] <= now_t <= cg_w[-1][1]:
                        if cg_end > cg_w[-1][1]:
                            cg_w[-1] = (cg_w[-1][0], cg_end)
                    else:
                        cg_w.append((now_t, cg_end))
                    # PoE2 1.0 Ice Bite (`data/poe2db_1.0/Ice_Bite_II.txt:65-88`):
                    # Supported Skills grant Ice Bite Buff when Freezing a target (50% more duration vs Unique -> 9.0s).
                    if self.has_ice_bite2:
                        eff_source = source_skill if source_skill is not None else flags.source_skill
                        if self.ice_bite_source_skill is None or eff_source == self.ice_bite_source_skill:
                            ib_end = now_t + 9.0
                            self.ice_bite_until_t = max(self.ice_bite_until_t, ib_end)
                    if is_player and flags.can_grant_unbound_fury and self.use_unbound and not unb_on:
                        uf = self.unb_fury + 6.0
                        self.unb_fury = min(uf, 100.0)

        ail_th = self.ailment_threshold
        # 2. Chill (`core.mechanics.chill_magnitude`: linear `(CHILL_EFFECT_MULTIPLIER / 100) * (cold / thresh) * mult`, `<30%` ignored!)
        did_chill = False
        if flags.can_chill and per_cold > 0.0 and ail_th > 0.0:
            cmag = _CHILL_EFF_FRAC * (per_cold / ail_th) * self.chill_mag_mult
            if cmag >= _CHILL_MIN_MAG:
                did_chill = True
                c_dur = max(0.1, self.chill_dur_mult)
                c_end = now_t + 8.0 * c_dur
                self.chill_until_t = max(self.chill_until_t, c_end)
                cw = self.chill_windows
                if cw and cw[-1][0] <= now_t <= cw[-1][1]:
                    if c_end > cw[-1][1]:
                        cw[-1] = (cw[-1][0], c_end)
                else:
                    cw.append((now_t, c_end))
                if is_player:
                    self.last_player_chill_t = max(self.last_player_chill_t, now_t)
                    self._record_recent_window(self.player_chill_rec_windows, now_t)

        # 3. Shock (`core.mechanics.shock_chance`: `min(1, SHOCK_CHANCE_MULTIPLIER * (light / thresh) * mult)`, rolling 8.0s)
        p_sh_1 = 0.0
        if flags.can_shock and per_light > 0.0 and ail_th > 0.0:
            p_sh_1 = _SHOCK_CHANCE_MULT * (per_light / ail_th) * self.shock_chance_mult
            p_sh_1 = min(p_sh_1, 1.0)
            if p_sh_1 > 0.0:
                q_sh = (1.0 - p_sh_1) ** n_h
                ex_sh = now_t + self.shock_dur
                sh_ev = self.shock_events
                sh_qs = self._shock_qs
                sh_synced = sh_ev is self._shock_list_ref and sh_ev._ver == self._shock_ver
                if sh_ev and sh_ev[-1][0] == ex_sh:
                    nq = sh_ev[-1][1] * q_sh
                    sh_ev[-1] = (ex_sh, nq)
                    if sh_synced:
                        sh_qs[-1] = nq
                        self._shock_ver = sh_ev._ver
                else:
                    if ex_sh < self._shock_last_ex:
                        self._shock_monotonic = False
                    else:
                        self._shock_last_ex = ex_sh
                    sh_ev.append((ex_sh, q_sh))
                    if sh_synced:
                        sh_qs.append(q_sh)
                        self._shock_ver = sh_ev._ver
                if is_player:
                    self.last_player_shock_t = max(self.last_player_shock_t, now_t)
                    if self.track_echoing:
                        ex_sr = now_t + 4.0
                        sr_ev = self.player_shock_rec_events
                        if sr_ev and sr_ev[-1][0] == ex_sr:
                            sr_ev[-1] = (ex_sr, sr_ev[-1][1] * q_sh)
                        else:
                            sr_ev.append((ex_sr, q_sh))

        # 4. Flammability (8.0s rolling) -> Ignite (5.0s rolling); exact mirror of `mech.flammability_gain`
        sum_p_ig = 0.0
        if flags.can_ignite and per_fire > 0.0 and ail_th > 0.0:
            flam_ev = self.flam_events
            fl_synced = flam_ev is self._flam_list_ref and flam_ev._ver == self._flam_ver
            if not fl_synced:
                s_fl = 0.0
                for _, m in flam_ev:
                    s_fl += m
                cur_flam = s_fl
                if flam_ev is self._flam_list_ref:
                    self._flam_sum = s_fl
                    self._flam_ver = flam_ev._ver
                    fl_synced = True
            else:
                cur_flam = self._flam_sum
            flam_1 = _IGNITE_CHANCE_MULT * (per_fire / ail_th) * self.ignite_chance_mult
            if flam_1 > 0.0:
                if cur_flam >= 1.0:
                    q_ig = 0.0
                    sum_p_ig = float(n_h)
                else:
                    q_ig = 1.0
                    for _ in range(n_h):
                        cur_flam += flam_1
                        p_ig_k = min(1.0, cur_flam)
                        q_ig *= 1.0 - p_ig_k
                        sum_p_ig += p_ig_k
                ex_fl = now_t + _FLAM_DUR_S
                fl_add = n_h * flam_1
                if flam_ev and flam_ev[-1][0] == ex_fl:
                    flam_ev[-1] = (ex_fl, flam_ev[-1][1] + fl_add)
                else:
                    if ex_fl < self._flam_last_ex:
                        self._flam_monotonic = False
                    else:
                        self._flam_last_ex = ex_fl
                    flam_ev.append((ex_fl, fl_add))
                if fl_synced:
                    self._flam_sum += fl_add
                    self._flam_ver = flam_ev._ver
                if q_ig < 1.0 - 1e-12:
                    eff_ig_dur = (
                        self.ignite_dur if ignite_dur_override is None else max(0.05, float(ignite_dur_override))
                    )
                    ex_ig = now_t + eff_ig_dur
                    ig_ev = self.ignite_events
                    if ig_ev and ig_ev[-1][0] == ex_ig and len(ig_ev[-1]) == 3 and ig_ev[-1][2] == now_t:
                        ig_ev[-1] = (ex_ig, ig_ev[-1][1] * q_ig, now_t)
                    else:
                        ig_ev.append((ex_ig, q_ig, now_t))
                    if is_player:
                        self.last_player_ignite_t = max(self.last_player_ignite_t, now_t)
                        if self.track_echoing:
                            ex_ir = now_t + 4.0
                            ir_ev = self.player_ignite_rec_events
                            if ir_ev and ir_ev[-1][0] == ex_ir:
                                ir_ev[-1] = (ex_ir, ir_ev[-1][1] * q_ig)
                            else:
                                ir_ev.append((ex_ir, q_ig))

        # 5. Bleed (`core.mechanics`: 30%/s, 8.0s on monsters, x2 moving/Aggravated, bypasses ES); gated on `flags.can_bleed`!
        p_bleed = self.bleed_chance if bleed_chance_override is None else float(bleed_chance_override)
        if flags.can_bleed and p_bleed > 0.0 and per_phys > 0.0:
            p_b = max(0.0, min(1.0, p_bleed))
            q_b = (1.0 - p_b) ** n_h
            agg_mult = mech.BLEED_AGGRAVATED_MULT if (self.bleed_aggravated or enemy_moving) else 1.0
            eff_faster = max(0.1, self.bleed_faster_mult)
            bleed_dps = per_phys * mech.BLEED_BASE_DPS_FRAC * self.bleed_mag_mult * eff_faster * agg_mult
            bleed_dur = mech.BLEED_DURATION_MONSTER_S * max(0.1, self.bleed_dur_mult) / eff_faster
            self.bleed_events.append((now_t + bleed_dur, q_b, bleed_dps, now_t))

        # 6. Rolling 4.0s on-hit Blind
        if flags.can_blind and self.blind_chance_on_hit > 0.0:
            q_bl = (1.0 - (min(1.0, self.blind_chance_on_hit))) ** n_h
            ex_bl = now_t + self.blind_dur
            bl_ev = self.blind_events
            if bl_ev and bl_ev[-1][0] == ex_bl:
                bl_ev[-1] = (ex_bl, bl_ev[-1][1] * q_bl)
            else:
                bl_ev.append((ex_bl, q_bl))

        # 7. Unbound Fury (+1 per actual player Elemental Ailment inflicted; never while Unbound!)
        if is_player and flags.can_grant_unbound_fury and self.use_unbound and not unb_on:
            fury_gain = (float(n_h) if did_chill else 0.0) + (n_h * p_sh_1) + sum_p_ig
            uf = self.unb_fury + fury_gain
            self.unb_fury = min(uf, 100.0)

    def on_hit_group(
        self,
        now_t: float,
        *,
        n_hits: int,
        total_dmg: float,
        cold_dmg: float = 0.0,
        fire_dmg: float = 0.0,
        light_dmg: float = 0.0,
        phys_pre_mit_dmg: float = 0.0,
        flags: HitSourceFlags = DEFAULT_PLAYER_FLAGS,
        unb_on: bool = False,
        in_steady: bool = False,
        p_hit_crit: float = 0.0,
        bleed_chance_override: float | None = None,
        enemy_moving: bool = False,
        source_skill: str | None = None,
        ignite_dur_override: float | None = None,
    ) -> None:
        """Process one group of hits with full PoE2 1.0 ailment, Bleed, Blind & Herald self-chain rules."""
        self._on_hit_group_pos(
            now_t,
            n_hits,
            total_dmg,
            cold_dmg,
            fire_dmg,
            light_dmg,
            phys_pre_mit_dmg,
            flags,
            unb_on,
            in_steady,
            p_hit_crit,
            bleed_chance_override,
            enemy_moving,
            source_skill,
            ignite_dur_override,
        )

    def on_hits(
        self,
        now_t: float,
        player_group: tuple[int, float, float, float, float],
        shade_group: tuple[int, float, float, float, float] | None = None,
        *,
        unb_on: bool = False,
        in_steady: bool = False,
        p_hit_crit: float = 0.0,
        player_source_skill: str | None = None,
        shade_source_skill: str | None = None,
    ) -> None:
        """Backward-compatible Invoker `(n, tot, cold, fire, light)` player + Shade batch hit interface.

        Per `data/poe2db_1.0/Shade.txt:252` & `Shadow_Assault.txt:40-49`, Shade Echoes/Dashes belong to the originating
        skill being performed, so `shade_group` inherits `player_source_skill` unless `shade_source_skill` is given.
        """
        pn, ptot, pcold, pfire, plight = player_group
        if pn > 0 and ptot > 0.0:
            self._on_hit_group_pos(
                now_t,
                pn,
                ptot,
                pcold,
                pfire,
                plight,
                0.0,
                DEFAULT_PLAYER_FLAGS,
                unb_on,
                in_steady,
                p_hit_crit,
                None,
                False,
                player_source_skill,
            )
        if shade_group is not None and shade_group[0] > 0 and shade_group[1] > 0.0:
            sn, stot, scold, sfire, slight = shade_group
            eff_shade_source = shade_source_skill if shade_source_skill is not None else player_source_skill
            self._on_hit_group_pos(
                now_t,
                sn,
                stot,
                scold,
                sfire,
                slight,
                0.0,
                SHADE_HIT_FLAGS,
                unb_on,
                in_steady,
                0.0,
                None,
                False,
                eff_shade_source,
            )

    def on_elemental_expression_hit(
        self,
        now_t: float,
        *,
        cold_dmg: float = 0.0,
        fire_dmg: float = 0.0,
        light_dmg: float = 0.0,
        unb_on: bool = False,
        in_steady: bool = False,
        p_hit_crit: float = 0.0,
    ) -> None:
        """Feed an `Elemental Expression` triggered elemental hit into the shared ailment tracker."""
        tot = max(0.0, cold_dmg) + max(0.0, fire_dmg) + max(0.0, light_dmg)
        self.on_hit_group(
            now_t,
            n_hits=1,
            total_dmg=tot,
            cold_dmg=cold_dmg,
            fire_dmg=fire_dmg,
            light_dmg=light_dmg,
            flags=ELEMENTAL_EXPRESSION_FLAGS,
            unb_on=unb_on,
            in_steady=in_steady,
            p_hit_crit=p_hit_crit,
        )

    def on_herald_hit(
        self,
        now_t: float,
        herald: Literal["ice", "thunder", "blood"],
        *,
        total_dmg: float,
        cold_dmg: float = 0.0,
        fire_dmg: float = 0.0,
        light_dmg: float = 0.0,
        phys_pre_mit_dmg: float = 0.0,
        unb_on: bool = False,
    ) -> None:
        """Feed a Herald explosion hit enforcing strict NO Herald self-chaining (`can_freeze/shock/bleed=False`)."""
        fmap = {
            "ice": HERALD_OF_ICE_FLAGS,
            "thunder": HERALD_OF_THUNDER_FLAGS,
            "blood": HERALD_OF_BLOOD_FLAGS,
        }
        self.on_hit_group(
            now_t,
            n_hits=1,
            total_dmg=total_dmg,
            cold_dmg=cold_dmg,
            fire_dmg=fire_dmg,
            light_dmg=light_dmg,
            phys_pre_mit_dmg=phys_pre_mit_dmg,
            flags=fmap[herald],
            unb_on=unb_on,
        )

    # --- Read-only PR #16 fast-path probability & piecewise-constant integration ---
    @staticmethod
    def _queue_prob(events: Sequence[tuple[Any, ...]], now_t: float, dur: float) -> float:
        if not events:
            return 0.0
        q_tot = 1.0
        for ev_t in reversed(events):
            ex, q = ev_t[0], ev_t[1]
            st = ev_t[2] if len(ev_t) >= 3 else (ex - dur)
            if st - 1e-9 <= now_t < ex - 1e-9:
                if q == 0.0:
                    return 1.0
                q_tot *= q
                if q_tot == 0.0:
                    return 1.0
        return 1.0 - q_tot

    @staticmethod
    def _integrate_queues(
        queues: tuple[tuple[Sequence[tuple[Any, ...]], float], ...],
        t_start: float,
        t_end: float,
    ) -> float:
        dt = t_end - t_start
        if dt <= 1e-12 or not any(ev for ev, _ in queues):
            return 0.0
        lo_ex, hi_st = t_start + 5e-10, t_end + 2e-9
        full_st, full_ex = t_start - 2e-9, t_end + 2e-9
        cut_lo, cut_hi = t_start + 1e-12, t_end - 1e-12
        base_q = 1.0
        partial: list[tuple[float, float, float]] = []
        cuts: list[float] | None = None
        for events, dur in queues:
            if not events:
                continue
            last_ev = events[-1]
            last_ex, last_q = last_ev[0], last_ev[1]
            last_st = last_ev[2] if len(last_ev) >= 3 else (last_ex - dur)
            if last_q == 0.0 and last_ex >= full_ex and last_st <= full_st:
                return dt
            for ev_t in events:
                ex, q = ev_t[0], ev_t[1]
                if ex <= lo_ex:
                    continue
                st = ev_t[2] if len(ev_t) >= 3 else (ex - dur)
                if st >= hi_st:
                    continue
                if st <= full_st and ex >= full_ex:
                    base_q *= q
                    if base_q == 0.0:
                        return dt
                else:
                    partial.append((st, ex, q))
                    if cut_lo < st < cut_hi:
                        if cuts is None:
                            cuts = [t_start, t_end, st]
                        else:
                            cuts.append(st)
                    if cut_lo < ex < cut_hi:
                        if cuts is None:
                            cuts = [t_start, t_end, ex]
                        else:
                            cuts.append(ex)
        if not partial:
            return dt * (1.0 - base_q)
        if cuts is None:
            m = 0.5 * (t_start + t_end)
            q_tot = base_q
            for st, ex, q in partial:
                if st - 1e-9 <= m < ex - 1e-9:
                    q_tot *= q
            return dt * (1.0 - q_tot)
        cuts.sort()
        total = 0.0
        prev = cuts[0]
        for cur in cuts[1:]:
            w = cur - prev
            if w > 1e-12:
                m = 0.5 * (prev + cur)
                q_tot = base_q
                for st, ex, q in partial:
                    if st - 1e-9 <= m < ex - 1e-9:
                        q_tot *= q
                total += w * (1.0 - q_tot)
            prev = cur
        return total

    @classmethod
    def _integrate_queue(cls, events: list[tuple[float, float]], dur: float, t_start: float, t_end: float) -> float:
        return cls._integrate_queues(((events, dur),), t_start, t_end)

    @classmethod
    def _integrate_two_queues(
        cls,
        ev1: list[tuple[float, float]],
        dur1: float,
        ev2: list[tuple[float, float]],
        dur2: float,
        t_start: float,
        t_end: float,
    ) -> float:
        return cls._integrate_queues(((ev1, dur1), (ev2, dur2)), t_start, t_end)

    def _shock_prob_fast(self, now_t: float) -> float:
        ev = self.shock_events
        if not ev:
            return 0.0
        if (
            self._shock_monotonic
            and ev is self._shock_list_ref
            and ev._ver == self._shock_ver
            and ev[0][0] - 1e-9 > now_t
            and (ev[-1][0] - self.shock_dur) - 1e-9 <= now_t
        ):
            return 1.0 - _MATH_PROD(self._shock_qs)
        return self._queue_prob(ev, now_t, self.shock_dur)

    def ailment_probs(self, now_t: float) -> tuple[float, float]:
        return (
            self._shock_prob_fast(now_t),
            self._queue_prob(self.ignite_events, now_t, self.ignite_dur),
        )

    def bleed_prob(self, now_t: float) -> float:
        """Read-only probability enemy is currently Bleeding at `now_t` (bypasses ES)."""
        if not self.bleed_events:
            return 0.0
        bleed_dur = mech.BLEED_DURATION_MONSTER_S * max(0.1, self.bleed_dur_mult) / max(0.1, self.bleed_faster_mult)
        q_tot = 1.0
        for ev_b in self.bleed_events:
            ex, q = ev_b[0], ev_b[1]
            st = ev_b[3] if len(ev_b) >= 4 else (ex - bleed_dur)
            if st - 1e-9 <= now_t < ex - 1e-9:
                q_tot *= q
                if q_tot == 0.0:
                    return 1.0
        return 1.0 - q_tot

    def active_bleed_dps(self, now_t: float) -> float:
        """Expected active highest-stack Bleeding DPS at `now_t` (bypasses Energy Shield per `Keywords.txt`)."""
        ev_b = self.bleed_events
        if not ev_b:
            return 0.0
        bleed_dur = mech.BLEED_DURATION_MONSTER_S * max(0.1, self.bleed_dur_mult) / max(0.1, self.bleed_faster_mult)
        active = [
            (e[1], e[2]) for e in ev_b if (e[3] if len(e) >= 4 else (e[0] - bleed_dur)) - 1e-9 <= now_t < e[0] - 1e-9
        ]
        n = len(active)
        if n == 0:
            return 0.0
        if n == 1:
            q, dps = active[0]
            return (1.0 - q) * dps
        active.sort(key=lambda x: -x[1])
        # Exact expected maximum of independent Bernoulli bleed stacks
        exp_dps = 0.0
        prob_none_higher = 1.0
        for q, dps in active:
            p = 1.0 - q
            exp_dps += prob_none_higher * p * dps
            prob_none_higher *= q
        return exp_dps

    @staticmethod
    def _in_any_window(windows: Sequence[tuple[float, float]], now_t: float) -> bool:
        if not windows:
            return False
        for st, ex in reversed(windows):
            if st - 1e-9 <= now_t < ex - 1e-9:
                return True
        return False

    @staticmethod
    def _integrate_windows_union(windows: Sequence[tuple[float, float]], t_start: float, t_end: float) -> float:
        """Exact union length of `(start_t, end_t)` intervals clipped to `[t_start, t_end]`."""
        if not windows or t_end <= t_start + 1e-12:
            return 0.0
        clipped = sorted(
            (max(t_start, st), min(t_end, ex)) for st, ex in windows if ex > t_start + 1e-12 and st < t_end - 1e-12
        )
        if not clipped:
            return 0.0
        tot = 0.0
        cur_a, cur_b = clipped[0]
        for a, b in clipped[1:]:
            if a <= cur_b + 1e-12:
                cur_b = max(cur_b, b)
            else:
                tot += max(0.0, cur_b - cur_a)
                cur_a, cur_b = a, b
        tot += max(0.0, cur_b - cur_a)
        return tot

    @staticmethod
    def _integrate_joint_union(
        certain_windows: Sequence[tuple[float, float]],
        prob_queues: Sequence[tuple[Sequence[tuple[float, float]], float]],
        t_start: float,
        t_end: float,
    ) -> float:
        """Exact piecewise-constant integral of `1 - prod(q_i(t))` over `[t_start, t_end]` across all windows & queues."""
        dt = t_end - t_start
        if dt <= 1e-12:
            return 0.0
        lo_ex, hi_st = t_start + 5e-10, t_end + 2e-9
        full_st, full_ex = t_start - 2e-9, t_end + 2e-9
        cut_lo, cut_hi = t_start + 1e-12, t_end - 1e-12
        cuts: list[float] | None = None
        active_wins: list[tuple[float, float]] = []
        for st, ex in certain_windows:
            if ex <= lo_ex or st >= hi_st:
                continue
            if st <= full_st and ex >= full_ex:
                return dt
            active_wins.append((st, ex))
            if cut_lo < st < cut_hi:
                if cuts is None:
                    cuts = [t_start, t_end, st]
                else:
                    cuts.append(st)
            if cut_lo < ex < cut_hi:
                if cuts is None:
                    cuts = [t_start, t_end, ex]
                else:
                    cuts.append(ex)

        active_events: list[tuple[float, float, float]] = []
        for events, dur in prob_queues:
            if not events:
                continue
            last_ev = events[-1]
            last_ex, last_q = last_ev[0], last_ev[1]
            last_st = last_ev[2] if len(last_ev) >= 3 else (last_ex - dur)
            if last_q == 0.0 and last_ex >= full_ex and last_st <= full_st:
                return dt
            for ev_t in events:
                ex, q = ev_t[0], ev_t[1]
                if ex <= lo_ex:
                    continue
                st = ev_t[2] if len(ev_t) >= 3 else (ex - dur)
                if st >= hi_st:
                    continue
                if q == 0.0 and st <= full_st and ex >= full_ex:
                    return dt
                active_events.append((st, ex, q))
                if not (st <= full_st and ex >= full_ex):
                    if cut_lo < st < cut_hi:
                        if cuts is None:
                            cuts = [t_start, t_end, st]
                        else:
                            cuts.append(st)
                    if cut_lo < ex < cut_hi:
                        if cuts is None:
                            cuts = [t_start, t_end, ex]
                        else:
                            cuts.append(ex)

        if not active_wins and not active_events:
            return 0.0
        if cuts is None:
            m = 0.5 * (t_start + t_end)
            if any(st - 1e-9 <= m < ex - 1e-9 for st, ex in active_wins):
                return dt
            q_tot = 1.0
            for st, ex, q in active_events:
                if st - 1e-9 <= m < ex - 1e-9:
                    q_tot *= q
                    if q_tot == 0.0:
                        return dt
            return dt * (1.0 - q_tot)
        cuts.sort()
        total = 0.0
        prev = cuts[0]
        for cur in cuts[1:]:
            w = cur - prev
            if w > 1e-12:
                m = 0.5 * (prev + cur)
                if any(st - 1e-9 <= m < ex - 1e-9 for st, ex in active_wins):
                    total += w
                else:
                    q_tot = 1.0
                    for st, ex, q in active_events:
                        if st - 1e-9 <= m < ex - 1e-9:
                            q_tot *= q
                            if q_tot == 0.0:
                                break
                    total += w * (1.0 - q_tot)
            prev = cur
        return total

    def is_frozen_by_player(self, now_t: float) -> bool:
        if self.player_freeze_windows:
            return self._in_any_window(self.player_freeze_windows, now_t)
        return bool(self.frozen_by_player and self.freeze_start_t <= now_t < self.freeze_until_t - 1e-9)

    def cold_taken_add(self, now_t: float) -> float:
        return self.frozen_cold_taken_add if self.is_frozen_by_player(now_t) else 0.0

    def p_any_ailment(self, now_t: float) -> float:
        if (
            self._in_any_window(self.chill_windows, now_t)
            or self._in_any_window(self.chilled_ground_windows, now_t)
            or self._in_any_window(self.freeze_windows, now_t)
        ):
            return 1.0
        p_sh, p_ig = self.ailment_probs(now_t)
        p_bl = self.bleed_prob(now_t)
        return 1.0 - (1.0 - p_sh) * (1.0 - p_ig) * (1.0 - p_bl)

    def p_crit_8s(self, now_t: float) -> float:
        ev = self.crit_8s_events
        if not ev:
            return 0.0
        last_ex, last_q = ev[-1]
        if last_q == 0.0 and (last_ex - 8.0) - 1e-9 <= now_t < last_ex - 1e-9:
            return 1.0
        return self._queue_prob(ev, now_t, 8.0)

    def echoing_probs(self, now_t: float) -> tuple[float, float, float]:
        if self.player_chill_rec_windows:
            p_ch = 1.0 if self._in_any_window(self.player_chill_rec_windows, now_t) else 0.0
        else:
            p_ch = (
                1.0 if (self.last_player_chill_t <= now_t and (now_t - self.last_player_chill_t) <= 4.0 + 1e-9) else 0.0
            )
        p_sh = self._queue_prob(self.player_shock_rec_events, now_t, 4.0)
        p_ig = self._queue_prob(self.player_ignite_rec_events, now_t, 4.0)
        return p_ch, p_sh, p_ig

    def blind_probs(self, now_t: float) -> tuple[float, float, float]:
        p_on_hit = self._queue_prob(self.blind_events, now_t, self.blind_dur)
        if self.shroud_blind_windows:
            p_shroud = 1.0 if self._in_any_window(self.shroud_blind_windows, now_t) else 0.0
        else:
            p_shroud = 1.0 if (self.shroud_blind_start_t <= now_t < self.shroud_blind_until_t - 1e-9) else 0.0
        return (1.0 if p_shroud >= 1.0 else p_on_hit), p_on_hit, p_shroud

    def blind_evasion_mult(self, now_t: float) -> float:
        """Effective enemy Evasion & Accuracy multiplier under Blind (`-20% * blind_effect_mult` scaled by uptime)."""
        p_bl, _, _ = self.blind_probs(now_t)
        less_frac = min(0.95, BLIND_LESS_EV_ACC_FRAC * max(0.0, self.blind_effect_mult))
        return 1.0 - p_bl * less_frac

    def hit_recently(self, now_t: float) -> bool:
        if self.hit_rec_windows:
            return self._in_any_window(self.hit_rec_windows, now_t)
        return bool(self.last_hit_t <= now_t and (now_t - self.last_hit_t) <= 4.0 + 1e-9)

    def integrate_combat_uptimes(self, t_start: float, t_end: float) -> tuple[float, float]:
        """Fast bit-exact integral of only ``(agile_rec, blind)`` over ``[t_start, t_end]``."""
        dt = t_end - t_start
        if dt <= 1e-12:
            return 0.0, 0.0
        cut_lo, cut_hi = t_start + 1e-12, t_end - 1e-12
        if self.hit_rec_windows:
            agile_rec = self._integrate_windows_union(self.hit_rec_windows, t_start, t_end)
        else:
            a_lh = self.last_hit_t
            if a_lh <= -1e8:
                agile_rec = 0.0
            else:
                b_lh = a_lh + 4.0
                if b_lh <= t_start - 2e-9 or a_lh >= t_end + 2e-9:
                    agile_rec = 0.0
                elif a_lh <= t_start - 2e-9 and b_lh >= t_end + 2e-9:
                    agile_rec = dt
                else:
                    pts = [t_start]
                    if cut_lo < a_lh < cut_hi:
                        pts.append(a_lh)
                    if cut_lo < b_lh < cut_hi:
                        pts.append(b_lh)
                    pts.append(t_end)
                    agile_rec = 0.0
                    for i in range(len(pts) - 1):
                        u, v = pts[i], pts[i + 1]
                        w = v - u
                        m = 0.5 * (u + v)
                        if w > 1e-12 and a_lh <= m and (m - a_lh) <= 4.0 + 1e-9:
                            agile_rec += w

        if self.shroud_blind_windows:
            blind_shroud = self._integrate_windows_union(self.shroud_blind_windows, t_start, t_end)
            if not self.blind_events:
                blind_total = blind_shroud
            else:
                clipped_sh = [
                    (max(t_start, a), min(t_end, b))
                    for a, b in self.shroud_blind_windows
                    if b > t_start + 1e-12 and a < t_end - 1e-12
                ]
                if not clipped_sh:
                    blind_total = self._integrate_queue(self.blind_events, self.blind_dur, t_start, t_end)
                else:
                    clipped_sh.sort()
                    merged_sh: list[tuple[float, float]] = [clipped_sh[0]]
                    for a, b in clipped_sh[1:]:
                        if a <= merged_sh[-1][1] + 1e-12:
                            if b > merged_sh[-1][1]:
                                merged_sh[-1] = (merged_sh[-1][0], b)
                        else:
                            merged_sh.append((a, b))
                    blind_total = 0.0
                    cursor = t_start
                    for a, b in merged_sh:
                        if a > cursor + 1e-12:
                            blind_total += self._integrate_queue(self.blind_events, self.blind_dur, cursor, a)
                        blind_total += max(0.0, b - a)
                        cursor = b
                    if t_end > cursor + 1e-12:
                        blind_total += self._integrate_queue(self.blind_events, self.blind_dur, cursor, t_end)
        else:
            sh_a, sh_b = self.shroud_blind_start_t, self.shroud_blind_until_t
            has_sh = sh_a > -1e8 and sh_b > sh_a
            if not self.blind_events:
                if not has_sh or sh_b <= t_start - 2e-9 or sh_a >= t_end + 2e-9:
                    blind_total = 0.0
                elif sh_a <= t_start - 2e-9 and sh_b >= t_end + 2e-9:
                    blind_total = dt
                else:
                    pts = [t_start]
                    if cut_lo < sh_a < cut_hi:
                        pts.append(sh_a)
                    if cut_lo < sh_b < cut_hi:
                        pts.append(sh_b)
                    pts.append(t_end)
                    if len(pts) == 4 and pts[1] > pts[2]:
                        pts[1], pts[2] = pts[2], pts[1]
                    blind_total = 0.0
                    for i in range(len(pts) - 1):
                        u, v = pts[i], pts[i + 1]
                        w = v - u
                        if w > 1e-12 and sh_a <= 0.5 * (u + v) < sh_b - 1e-9:
                            blind_total += w
            else:
                blind_on_hit = self._integrate_queue(self.blind_events, self.blind_dur, t_start, t_end)
                if not has_sh or sh_b <= t_start - 2e-9 or sh_a >= t_end + 2e-9:
                    blind_total = blind_on_hit
                elif sh_a <= t_start - 2e-9 and sh_b >= t_end + 2e-9:
                    blind_total = dt
                else:
                    pts = [t_start]
                    if cut_lo < sh_a < cut_hi:
                        pts.append(sh_a)
                    if cut_lo < sh_b < cut_hi:
                        pts.append(sh_b)
                    pts.append(t_end)
                    blind_total = 0.0
                    for i in range(len(pts) - 1):
                        u, v = pts[i], pts[i + 1]
                        w = v - u
                        if w > 1e-12:
                            if sh_a <= 0.5 * (u + v) < sh_b - 1e-9:
                                blind_total += w
                            else:
                                blind_total += self._integrate_queue(self.blind_events, self.blind_dur, u, v)
        return agile_rec, blind_total

    def integrate_uptimes(self, t_start: float, t_end: float) -> dict[str, float]:
        """Exact piecewise-constant integral of all tracked conditional probabilities over `[t_start, t_end]`."""
        dt = t_end - t_start
        if dt <= 1e-12:
            return {
                k: 0.0
                for k in (
                    "biting_frost",
                    "agile_rec",
                    "crashing_wave",
                    "vile_wounds",
                    "echoing_frost",
                    "echoing_thunder",
                    "echoing_flames",
                    "blind",
                    "blind_on_hit",
                    "blind_shroud",
                    "bleed",
                )
            }
        cut_lo, cut_hi = t_start + 1e-12, t_end - 1e-12

        def _window_strict(a: float, b: float) -> float:
            if b <= t_start - 2e-9 or a >= t_end + 2e-9:
                return 0.0
            if a <= t_start - 2e-9 and b >= t_end + 2e-9:
                return dt
            pts = [t_start]
            if cut_lo < a < cut_hi:
                pts.append(a)
            if cut_lo < b < cut_hi:
                pts.append(b)
            pts.append(t_end)
            if len(pts) == 4 and pts[1] > pts[2]:
                pts[1], pts[2] = pts[2], pts[1]
            tot = 0.0
            for i in range(len(pts) - 1):
                u, v = pts[i], pts[i + 1]
                w = v - u
                if w > 1e-12 and a <= 0.5 * (u + v) < b - 1e-9:
                    tot += w
            return tot

        def _window_recent(a: float) -> float:
            b = a + 4.0
            if b <= t_start - 2e-9 or a >= t_end + 2e-9:
                return 0.0
            if a <= t_start - 2e-9 and b >= t_end + 2e-9:
                return dt
            pts = [t_start]
            if cut_lo < a < cut_hi:
                pts.append(a)
            if cut_lo < b < cut_hi:
                pts.append(b)
            pts.append(t_end)
            tot = 0.0
            for i in range(len(pts) - 1):
                u, v = pts[i], pts[i + 1]
                w = v - u
                m = 0.5 * (u + v)
                if w > 1e-12 and a <= m and (m - a) <= 4.0 + 1e-9:
                    tot += w
            return tot

        biting_frost = (
            self._integrate_windows_union(self.player_freeze_windows, t_start, t_end)
            if self.player_freeze_windows
            else (_window_strict(self.freeze_start_t, self.freeze_until_t) if self.frozen_by_player else 0.0)
        )
        agile_rec = (
            self._integrate_windows_union(self.hit_rec_windows, t_start, t_end)
            if self.hit_rec_windows
            else (_window_recent(self.last_hit_t) if self.last_hit_t > -1e8 else 0.0)
        )
        echoing_frost = (
            self._integrate_windows_union(self.player_chill_rec_windows, t_start, t_end)
            if self.player_chill_rec_windows
            else (_window_recent(self.last_player_chill_t) if self.last_player_chill_t > -1e8 else 0.0)
        )
        crashing_wave = self._integrate_queue(self.crit_8s_events, 8.0, t_start, t_end)
        echoing_thunder = self._integrate_queue(self.player_shock_rec_events, 4.0, t_start, t_end)
        echoing_flames = self._integrate_queue(self.player_ignite_rec_events, 4.0, t_start, t_end)
        bleed_dur = mech.BLEED_DURATION_MONSTER_S * max(0.1, self.bleed_dur_mult) / max(0.1, self.bleed_faster_mult)
        if self.bleed_events:
            bleed_q = [(e[0], e[1], e[3] if len(e) >= 4 else (e[0] - bleed_dur)) for e in self.bleed_events]
            bleed_u = self._integrate_queue(bleed_q, bleed_dur, t_start, t_end)
            prob_queues: list[tuple[Sequence[tuple[float, ...]], float]] = [
                (self.shock_events, self.shock_dur),
                (self.ignite_events, self.ignite_dur),
                (bleed_q, bleed_dur),
            ]
        else:
            bleed_u = 0.0
            prob_queues = [(self.shock_events, self.shock_dur), (self.ignite_events, self.ignite_dur)]

        # True joint probability union `∫ 1 - q_chill * q_cg * q_freeze * q_shock * q_ignite * q_bleed dt`
        certain_ail_wins = [*self.chill_windows, *self.chilled_ground_windows, *self.freeze_windows]
        vile_wounds = self._integrate_joint_union(
            certain_ail_wins,
            prob_queues,
            t_start,
            t_end,
        )

        if self.shroud_blind_windows:
            blind_shroud = self._integrate_windows_union(self.shroud_blind_windows, t_start, t_end)
            if not self.blind_events:
                blind_on_hit = 0.0
                blind_total = blind_shroud
            else:
                blind_on_hit = self._integrate_queue(self.blind_events, self.blind_dur, t_start, t_end)
                clipped_sh = [
                    (max(t_start, a), min(t_end, b))
                    for a, b in self.shroud_blind_windows
                    if b > t_start + 1e-12 and a < t_end - 1e-12
                ]
                if not clipped_sh:
                    blind_total = blind_on_hit
                else:
                    clipped_sh.sort()
                    merged_sh = [clipped_sh[0]]
                    for a, b in clipped_sh[1:]:
                        if a <= merged_sh[-1][1] + 1e-12:
                            if b > merged_sh[-1][1]:
                                merged_sh[-1] = (merged_sh[-1][0], b)
                        else:
                            merged_sh.append((a, b))
                    blind_total = 0.0
                    cursor = t_start
                    for a, b in merged_sh:
                        if a > cursor + 1e-12:
                            blind_total += self._integrate_queue(self.blind_events, self.blind_dur, cursor, a)
                        blind_total += max(0.0, b - a)
                        cursor = b
                    if t_end > cursor + 1e-12:
                        blind_total += self._integrate_queue(self.blind_events, self.blind_dur, cursor, t_end)
        else:
            sh_a, sh_b = self.shroud_blind_start_t, self.shroud_blind_until_t
            has_sh = sh_a > -1e8 and sh_b > sh_a
            blind_shroud = _window_strict(sh_a, sh_b) if has_sh else 0.0
            if not self.blind_events:
                blind_on_hit = 0.0
                blind_total = blind_shroud
            else:
                blind_on_hit = self._integrate_queue(self.blind_events, self.blind_dur, t_start, t_end)
                if not has_sh or sh_b <= t_start - 2e-9 or sh_a >= t_end + 2e-9:
                    blind_total = blind_on_hit
                elif sh_a <= t_start - 2e-9 and sh_b >= t_end + 2e-9:
                    blind_total = dt
                else:
                    pts = [t_start]
                    if cut_lo < sh_a < cut_hi:
                        pts.append(sh_a)
                    if cut_lo < sh_b < cut_hi:
                        pts.append(sh_b)
                    pts.append(t_end)
                    blind_total = 0.0
                    for i in range(len(pts) - 1):
                        u, v = pts[i], pts[i + 1]
                        w = v - u
                        if w > 1e-12:
                            if sh_a <= 0.5 * (u + v) < sh_b - 1e-9:
                                blind_total += w
                            else:
                                blind_total += self._integrate_queue(self.blind_events, self.blind_dur, u, v)

        return {
            "biting_frost": biting_frost,
            "agile_rec": agile_rec,
            "crashing_wave": crashing_wave,
            "vile_wounds": vile_wounds,
            "echoing_frost": echoing_frost,
            "echoing_thunder": echoing_thunder,
            "echoing_flames": echoing_flames,
            "blind": blind_total,
            "blind_on_hit": blind_on_hit,
            "blind_shroud": blind_shroud,
            "bleed": bleed_u,
        }


# ===========================================================================
# 2. Chronological PoE2 1.0 Leech / Life / Mana / Blood-Magic Sustain Ledger
# ===========================================================================


def compute_laviangas_spirits_rate(
    base_mps: float,
    *,
    flask_recovery_inc_pct: float = 0.0,
    mana_regen_inc_pct: float = 0.0,
    has_celestial_concoction: bool = False,
    recovery_rate_mult: float = 1.0,
) -> float:
    """Compute PoE2 1.0 `Lavianga's Spirits` continuous Mana/s recovery.

    * `mana_regen_inc_pct` (`tot_mreg_pct`) is STRICTLY gated on `has_celestial_concoction=True` (passive node
      `54425` `Celestial Concoction`: "Increases and Reductions to Mana Regeneration Rate also apply to amount of Mana
      Recovered by Flasks"). Without `Celestial Concoction`, `mana_regen_inc_pct` contributes `0.0`!
    """
    if base_mps <= 0.0:
        return 0.0
    mreg_add = float(mana_regen_inc_pct) if has_celestial_concoction else 0.0
    inc_mult = max(0.0, 1.0 + (float(flask_recovery_inc_pct) + mreg_add) / 100.0)
    return float(base_mps) * inc_mult * max(0.0, float(recovery_rate_mult))


@dataclass(frozen=True)
class SustainLedgerReport:
    """Unrounded float sustain report from `LeechSustainLedger`."""

    pool_max: float
    min_pool: float
    end_pool: float
    min_pct_exact: float
    end_pct_exact: float
    oom_events: int
    total_spent: float
    total_drain_deficit: float
    total_regen_effective: float
    total_leech_effective: float
    total_instant_leech: float
    total_recoup_effective: float
    total_on_hit_effective: float
    total_flask_effective: float
    energy_residual: float
    is_sustainable: bool

    @classmethod
    def from_blood_report(
        cls,
        rep: Any,
        pool_max: float,
        *,
        min_pool_pct_gate: float = 0.0,
        allow_oom: bool = False,
    ) -> SustainLedgerReport:
        pmax = max(1.0, float(pool_max))
        min_p = float(rep.min_pool)
        end_p = float(rep.end_pool)
        min_pct_exact = 100.0 * min_p / pmax
        end_pct_exact = 100.0 * end_p / pmax
        oom = int(rep.oom_events)
        deficit = float(rep.total_drain_deficit)
        sustainable = (allow_oom or (oom == 0 and deficit <= 1e-9)) and (min_pct_exact >= float(min_pool_pct_gate))
        return cls(
            pool_max=pmax,
            min_pool=min_p,
            end_pool=end_p,
            min_pct_exact=min_pct_exact,
            end_pct_exact=end_pct_exact,
            oom_events=oom,
            total_spent=float(rep.total_spent),
            total_drain_deficit=deficit,
            total_regen_effective=float(rep.total_regen_effective),
            total_leech_effective=float(rep.total_leech_effective),
            total_instant_leech=float(rep.total_instant_leech),
            total_recoup_effective=float(rep.total_recoup_effective),
            total_on_hit_effective=float(rep.total_on_hit_effective),
            total_flask_effective=float(rep.total_flask_effective),
            energy_residual=float(rep.energy_residual),
            is_sustainable=sustainable,
        )


class LeechSustainLedger:
    """Chronological PoE2 1.0 Life / Mana / Blood-Magic sustain simulator wired 100% to `core.mechanics.leech_hit_amount`.

    Exact PoE2 1.0 ordering invariants:
      1. Instant Leech is split BEFORE `Hale Heart` (`recovery_rate_mult`) scaling — instant recovery never gets
         multiplied by Recovery Rate!
      2. Flat + Percent Regeneration are combined BEFORE Regen-Rate scaling AND before `recovery_rate_mult`.
      3. Full-pool clearing: reaching `cur >= pool_max` clears all active Leech instances (unless `vaal_pact=True`).
      4. Single-highest-instance over-time Leech active at any instant (`Keywords.txt`), with exact expiry splits.
      5. `Lavianga's Spirits` `tot_mreg_pct` scaling is strictly gated on `has_celestial_concoction=True` (`54425`).
      6. Sustain gates (`is_sustainable`, `min_pct_exact`, `end_pct_exact`) are evaluated strictly on unrounded floats.
    """

    def __init__(
        self,
        pool_max: float,
        *,
        flat_regen_s: float = 0.0,
        pct_regen_per_s: float = 0.0,
        regen_rate_mult: float = 1.0,
        recovery_rate_mult: float = 1.0,
        regen_eff_mult: float | None = None,
        regen_pool_max: float | None = None,
        non_regen_recovery_s: float = 0.0,
        drain_s: float = 0.0,
        leech_pct: float = 0.0,
        leech_amount_mult: float = 1.0,
        leech_rate_mult: float = 1.0,
        instant_leech_frac: float = 0.0,
        monster_level: int = 82,
        vaal_pact: bool = False,
        laviangas_base_mps: float = 0.0,
        flask_recovery_inc_pct: float = 0.0,
        mana_regen_inc_pct: float = 0.0,
        has_celestial_concoction: bool = False,
        recoup_duration_s: float = 8.0,
        start_pool: float | None = None,
    ) -> None:
        self.pool_max = max(1.0, float(pool_max))
        self.regen_pool_max = self.pool_max if regen_pool_max is None else max(0.0, float(regen_pool_max))
        self.non_regen_recovery_s = max(0.0, float(non_regen_recovery_s))
        self.cur = self.pool_max if start_pool is None else max(0.0, min(self.pool_max, float(start_pool)))
        self.start_pool = self.cur
        self.min_pool = self.cur
        self.now_t = 0.0
        self.oom_events = 0

        self.flat_regen_s = float(flat_regen_s)
        self.pct_regen_per_s = float(pct_regen_per_s)
        self.regen_rate_mult = max(0.0, float(regen_rate_mult))
        self.recovery_rate_mult = max(0.0, float(recovery_rate_mult))
        self.regen_eff_mult = None if regen_eff_mult is None else max(0.0, float(regen_eff_mult))
        self.drain_s = max(0.0, float(drain_s))

        self.leech_pct = max(0.0, float(leech_pct))
        self.leech_amount_mult = max(0.0, float(leech_amount_mult))
        self.leech_rate_mult = max(0.01, float(leech_rate_mult))
        _inst_raw = float(instant_leech_frac)
        if not math.isfinite(_inst_raw):
            raise ValueError(f"instant_leech_frac must be finite, got {instant_leech_frac!r}")
        self.instant_leech_frac = max(0.0, min(1.0, _inst_raw))
        self.monster_level = int(monster_level)
        self._leech_res_mod = max(1.0 - mech.monster_leech_resistance(self.monster_level), 0.0)
        self.vaal_pact = bool(vaal_pact)
        self.recoup_duration_s = max(0.1, float(recoup_duration_s))

        self.flask_rate_s = compute_laviangas_spirits_rate(
            laviangas_base_mps,
            flask_recovery_inc_pct=flask_recovery_inc_pct,
            mana_regen_inc_pct=mana_regen_inc_pct,
            has_celestial_concoction=has_celestial_concoction,
            recovery_rate_mult=self.recovery_rate_mult,
        )

        self._active_leeches: list[tuple[float, float]] = []  # (expiry_t, rate_per_s)
        self._active_recoups: list[tuple[float, float]] = []  # (expiry_t, rate_per_s)

        self.total_spent = 0.0
        self.total_drain_deficit = 0.0
        self.total_regen_effective = 0.0
        self.total_leech_effective = 0.0
        self.total_instant_leech = 0.0
        self.total_recoup_effective = 0.0
        self.total_on_hit_effective = 0.0
        self.total_flask_effective = 0.0

    @property
    def regen_per_s(self) -> float:
        """Exact PoE2 1.0 combined regen + pre-scaled non-regen recovery.

        Uses explicit `regen_eff_mult` when supplied (exact PoB2 `CalcDefence.lua:1740-1755` additive INC bucket),
        else multiplies `regen_rate_mult * recovery_rate_mult` (exact MORE recovery rate, e.g. Hale Heart 1.50x).
        `non_regen_recovery_s` (e.g. Time of Need, Dustbloom) is added un-scaled by regen/recovery mults.
        """
        base_combined = self.flat_regen_s + self.regen_pool_max * (self.pct_regen_per_s / 100.0)
        if self.regen_eff_mult is not None:
            eff_m = self.regen_eff_mult
        else:
            eff_m = self.regen_rate_mult * self.recovery_rate_mult
        return max(0.0, base_combined * eff_m) + self.non_regen_recovery_s

    def advance_to(self, target_t: float) -> None:
        """Advance chronological state to `target_t`, splitting exactly at every leech/recoup expiry and full-pool hit."""
        t_p = self.now_t
        if target_t <= t_p + 1e-12:
            return
        pool_max = self.pool_max
        pool_max_m = pool_max - 1e-9
        cur = self.cur
        min_pool = self.min_pool
        drain_s = self.drain_s
        vaal_pact = self.vaal_pact
        reg_s = self.regen_per_s
        flk_s = self.flask_rate_s
        leeches = self._active_leeches
        recoups = self._active_recoups

        # Fast path: no active leeches and no active recoups -> single continuous segment!
        if not leeches and not recoups:
            seg = target_t - t_p
            inflow_s = reg_s + flk_s
            net_s = inflow_s - drain_s
            if cur < pool_max_m and net_s > 1e-9 and cur + net_s * seg >= pool_max_m:
                t_fill = (pool_max - cur) / net_s
                if t_fill < 0.0:
                    t_fill = 0.0
                elif t_fill > seg:
                    t_fill = seg
                self.total_spent += drain_s * t_fill
                self.total_regen_effective += reg_s * t_fill
                self.total_flask_effective += flk_s * t_fill
                cur = pool_max
                rem_after = seg - t_fill
                if rem_after > 1e-12:
                    self.total_spent += drain_s * rem_after
                    if inflow_s > 1e-12:
                        frac = (drain_s * rem_after) / (inflow_s * rem_after)
                        frac = min(frac, 1.0)
                        self.total_regen_effective += reg_s * rem_after * frac
                        self.total_flask_effective += flk_s * rem_after * frac
            elif net_s < -1e-9 and cur + net_s * seg < -1e-9:
                if cur > 1e-9:
                    t_empty = cur / (-net_s)
                    t_empty = min(t_empty, seg)
                    self.total_spent += drain_s * t_empty
                    self.total_regen_effective += reg_s * t_empty
                    self.total_flask_effective += flk_s * t_empty
                    cur = 0.0
                    min_pool = 0.0
                    rem = seg - t_empty
                else:
                    rem = seg
                if rem > 1e-12:
                    self.total_spent += drain_s * rem
                    self.total_drain_deficit += (-net_s) * rem
                    self.total_regen_effective += reg_s * rem
                    self.total_flask_effective += flk_s * rem
                    cur = 0.0
                    min_pool = 0.0
                    self.oom_events += 1
            else:
                self.total_spent += drain_s * seg
                if cur + net_s * seg >= pool_max_m:
                    eff_needed = drain_s * seg + (pool_max - cur if pool_max > cur else 0.0)
                    if inflow_s > 1e-12:
                        frac = eff_needed / (inflow_s * seg)
                        frac = min(frac, 1.0)
                        self.total_regen_effective += reg_s * seg * frac
                        self.total_flask_effective += flk_s * seg * frac
                    cur = pool_max
                else:
                    self.total_regen_effective += reg_s * seg
                    self.total_flask_effective += flk_s * seg
                    cur = cur + net_s * seg
                    cur = max(cur, 0.0)
                    min_pool = min(min_pool, cur)
            self.cur = cur
            self.min_pool = min_pool
            self.now_t = target_t
            return

        target_m = target_t - 1e-12
        while t_p < target_m:
            t_p_eps = t_p + 1e-9
            if leeches:
                has_exp_l = False
                for ex, _ in leeches:
                    if ex <= t_p_eps:
                        has_exp_l = True
                        break
                if has_exp_l:
                    leeches = [x for x in leeches if x[0] > t_p_eps]
                    self._active_leeches = leeches
            if recoups:
                has_exp_r = False
                for ex, _ in recoups:
                    if ex <= t_p_eps:
                        has_exp_r = True
                        break
                if has_exp_r:
                    recoups = [x for x in recoups if x[0] > t_p_eps]
                    self._active_recoups = recoups

            t_nxt = target_t
            if leeches:
                for ex, _ in leeches:
                    if t_p_eps < ex < target_m and ex < t_nxt:
                        t_nxt = ex
            if recoups:
                for ex, _ in recoups:
                    if t_p_eps < ex < target_m and ex < t_nxt:
                        t_nxt = ex
            seg = t_nxt - t_p

            leech_s = 0.0
            if leeches and (cur < pool_max_m or vaal_pact):
                for _, rt in leeches:
                    leech_s = max(leech_s, rt)
            recoup_s = 0.0
            if recoups:
                for _, rt in recoups:
                    recoup_s += rt
            inflow_s = reg_s + flk_s + leech_s + recoup_s
            net_s = inflow_s - drain_s

            # Case 1: Pool fills to `pool_max` mid-segment
            if cur < pool_max_m and net_s > 1e-9 and cur + net_s * seg >= pool_max_m:
                t_fill = (pool_max - cur) / net_s
                if t_fill < 0.0:
                    t_fill = 0.0
                elif t_fill > seg:
                    t_fill = seg
                self.total_spent += drain_s * t_fill
                self.total_regen_effective += reg_s * t_fill
                self.total_flask_effective += flk_s * t_fill
                self.total_leech_effective += leech_s * t_fill
                self.total_recoup_effective += recoup_s * t_fill
                cur = pool_max
                if not vaal_pact:
                    leeches.clear()
                # Advance by t_fill (even when t_fill <= 1e-12) so the remaining segment
                # rem_after = seg - t_fill runs at cur = pool_max on the next iteration instead of jumping over it.
                t_p += t_fill
                continue

            # Case 2: Continuous drain exhausts pool (`cur -> 0`) mid-segment or while already at `0`!
            if net_s < -1e-9 and cur + net_s * seg < -1e-9:
                if cur > 1e-9:
                    t_empty = cur / (-net_s)
                    t_empty = min(t_empty, seg)
                    self.total_spent += drain_s * t_empty
                    self.total_regen_effective += reg_s * t_empty
                    self.total_flask_effective += flk_s * t_empty
                    self.total_leech_effective += leech_s * t_empty
                    self.total_recoup_effective += recoup_s * t_empty
                    cur = 0.0
                    min_pool = 0.0
                    rem = seg - t_empty
                else:
                    rem = seg
                if rem > 1e-12:
                    self.total_spent += drain_s * rem
                    self.total_drain_deficit += (-net_s) * rem
                    self.total_regen_effective += reg_s * rem
                    self.total_flask_effective += flk_s * rem
                    self.total_leech_effective += leech_s * rem
                    self.total_recoup_effective += recoup_s * rem
                    cur = 0.0
                    min_pool = 0.0
                    self.oom_events += 1
                t_p = t_nxt
                continue

            self.total_spent += drain_s * seg
            if cur + net_s * seg >= pool_max_m:
                eff_needed = drain_s * seg + (pool_max - cur if pool_max > cur else 0.0)
                if inflow_s > 1e-12:
                    frac = eff_needed / (inflow_s * seg)
                    frac = min(frac, 1.0)
                    self.total_regen_effective += reg_s * seg * frac
                    self.total_flask_effective += flk_s * seg * frac
                    self.total_leech_effective += leech_s * seg * frac
                    self.total_recoup_effective += recoup_s * seg * frac
                cur = pool_max
                if not vaal_pact:
                    leeches.clear()
            else:
                self.total_regen_effective += reg_s * seg
                self.total_flask_effective += flk_s * seg
                self.total_leech_effective += leech_s * seg
                self.total_recoup_effective += recoup_s * seg
                cur = cur + net_s * seg
                cur = max(cur, 0.0)
                min_pool = min(min_pool, cur)
            t_p = t_nxt
        self.cur = cur
        self.min_pool = min_pool
        self.now_t = target_t

    def spend(self, t: float, cost: float) -> bool:
        """Pay a skill Life/Mana cost at timestamp `t`. Returns True iff pool covered the full cost."""
        self.advance_to(t)
        _cost_raw = float(cost)
        if not math.isfinite(_cost_raw):
            raise ValueError(f"cost must be finite, got {cost!r}")
        c = max(0.0, _cost_raw)
        self.total_spent += c
        ok = self.cur >= c - 1e-9
        if not ok:
            self.oom_events += 1
            self.total_drain_deficit += max(0.0, c - self.cur)
        self.cur = max(0.0, self.cur - c)
        self.min_pool = min(self.min_pool, self.cur)
        return ok

    def on_hit(
        self,
        t: float,
        *,
        total_hit: float,
        eligible_hit: float,
        on_hit_flat: float = 0.0,
        leech_pct_override: float | None = None,
    ) -> tuple[float, float]:
        """Record one hit's Leech (`core.mechanics.leech_hit_amount`) + flat Life/Mana on Hit at timestamp `t`.

        Returns `(instant_leech_applied, over_time_leech_rate_s)`.
        CRITICAL PoE2 1.0 ORDERING: instant leech is split BEFORE `Hale Heart` (`recovery_rate_mult`) scaling!
        """
        if t < self.now_t - 1e-12:
            return 0.0, 0.0
        self.advance_to(t)
        lp = self.leech_pct if leech_pct_override is None else float(leech_pct_override)
        if total_hit <= 0.0 or eligible_hit <= 0.0 or lp <= 0.0:
            raw_leech = 0.0
        else:
            share = min(1.0, eligible_hit / total_hit)
            leechable = min(mech.LEECH_HIT_DAMAGE_CAP, total_hit) * share
            raw_leech = leechable * lp * self.leech_amount_mult * self._leech_res_mod

        # Flat Life/Mana on Hit (instant, never scaled by recovery_rate_mult)
        if on_hit_flat > 0.0 and self.cur < self.pool_max - 1e-9:
            gain_oh = min(self.pool_max - self.cur, float(on_hit_flat))
            self.cur += gain_oh
            self.total_on_hit_effective += gain_oh
            if self.cur >= self.pool_max - 1e-9:
                self.cur = self.pool_max
                if not self.vaal_pact:
                    self._active_leeches.clear()

        # Instant Leech split BEFORE recovery_rate_mult scaling!
        inst_applied = 0.0
        if raw_leech > 0.0 and self.instant_leech_frac > 0.0 and self.cur < self.pool_max - 1e-9:
            inst_raw = raw_leech * self.instant_leech_frac
            inst_applied = min(self.pool_max - self.cur, inst_raw)
            self.cur += inst_applied
            self.total_instant_leech += inst_applied
            self.total_leech_effective += inst_applied
            if self.cur >= self.pool_max - 1e-9:
                self.cur = self.pool_max
                if not self.vaal_pact:
                    self._active_leeches.clear()

        # Over-time Leech (remaining fraction scaled by recovery_rate_mult; duration = 1.0 / max(0.01, leech_rate_mult))
        rem_amt = raw_leech * (1.0 - self.instant_leech_frac) * self.recovery_rate_mult
        duration = 1.0 / max(0.01, self.leech_rate_mult)
        rem_rate = rem_amt / duration
        if rem_rate > 0.0 and (self.cur < self.pool_max - 1e-9 or self.vaal_pact):
            ex = t + duration
            leeches = self._active_leeches
            if leeches and leeches[-1][0] == ex:
                if rem_rate > leeches[-1][1]:
                    leeches[-1] = (ex, rem_rate)
            else:
                leeches.append((ex, rem_rate))
        return inst_applied, rem_rate

    def on_damage_taken_recoup(self, t: float, damage_taken: float, recoup_frac: float) -> float:
        """Register a Recoup instance (`damage_taken * recoup_frac / recoup_duration_s * recovery_rate_mult`)."""
        if t < self.now_t - 1e-12:
            return 0.0
        self.advance_to(t)
        if damage_taken <= 0.0 or recoup_frac <= 0.0:
            return 0.0
        rate = (float(damage_taken) * float(recoup_frac) / self.recoup_duration_s) * self.recovery_rate_mult
        self._active_recoups.append((t + self.recoup_duration_s, rate))
        return rate

    def report(self, *, min_pool_pct_gate: float = 0.0, allow_oom: bool = False) -> SustainLedgerReport:
        """Return exact unrounded float sustain report & sustainability gate evaluation."""
        min_pct_exact = 100.0 * self.min_pool / self.pool_max
        end_pct_exact = 100.0 * self.cur / self.pool_max
        inflow_tot = (
            self.total_regen_effective
            + self.total_flask_effective
            + self.total_leech_effective
            + self.total_recoup_effective
            + self.total_on_hit_effective
        )
        covered_spent = self.total_spent - self.total_drain_deficit
        energy_residual = (inflow_tot - covered_spent) - (self.cur - self.start_pool)
        # Strictly evaluate gate on UNROUNDED floats; uncovered continuous drain ALWAYS fails sustainability!
        sustainable = (allow_oom or (self.oom_events == 0 and self.total_drain_deficit <= 1e-9)) and (
            min_pct_exact >= float(min_pool_pct_gate)
        )
        return SustainLedgerReport(
            pool_max=self.pool_max,
            min_pool=self.min_pool,
            end_pool=self.cur,
            min_pct_exact=min_pct_exact,
            end_pct_exact=end_pct_exact,
            oom_events=self.oom_events,
            total_spent=self.total_spent,
            total_drain_deficit=self.total_drain_deficit,
            total_regen_effective=self.total_regen_effective,
            total_leech_effective=self.total_leech_effective,
            total_instant_leech=self.total_instant_leech,
            total_recoup_effective=self.total_recoup_effective,
            total_on_hit_effective=self.total_on_hit_effective,
            total_flask_effective=self.total_flask_effective,
            energy_residual=energy_residual,
            is_sustainable=sustainable,
        )


# ===========================================================================
# 3. Shared Glory ICD, War Banner & Eclipse Stepped-Drain Simulator
# ===========================================================================


def eclipse_duration_stepped(
    start_darkness: float,
    darkness_regen_per_s: float,
    *,
    skill_level: int = 20,
    quality: int = 20,
    gemling_quality: bool = False,
    max_darkness: float | None = None,
) -> float:
    """Exact analytical PoE2 1.0 `Eclipse` duration (`act_int.lua:26997-27099`).

    * Base grace period: `3.0s` (`ECLIPSE_BASE_DRAIN_DELAY_MS = 3000`). Only Gemling `altQualityStats` adds
      `+0.1s * Q` grace and `+0.1/s * Q` base drain!
    * Base drain at Lv20: `438 / 60 = 7.3` Darkness/s (Lv `L`: `(558 - 6 * L) / 60`).
    * Darkness gained while active is `80% less` (`0.20x * darkness_regen_per_s`).
    * Stepped `1000ms` drain (`eclipse_darkness_drain_update_delay_ms = 1000`, `eclipse_darkness_drain_+% = 100`):
      during each 1.0s step `k = 0, 1, 2, ...` after `grace_s`, drain rate is `base_drain * (1 + k)`.
    """
    q_stats = mech.get_skill_quality_effects("Eclipse", quality=quality, gemling_quality=gemling_quality)
    grace_s = (
        mech.ECLIPSE_BASE_DRAIN_DELAY_MS + q_stats.get("eclipse_duration_until_darkness_drain_starts_ms", 0)
    ) / 1000.0
    base_drain_per_min = max(60.0, 558.0 - 6.0 * int(skill_level)) + q_stats.get(
        "eclipse_base_darkness_drain_per_minute", 0
    )
    base_drain_s = base_drain_per_min / 60.0

    net_gain_s = max(0.0, float(darkness_regen_per_s)) * 0.20
    dark = float(start_darkness) + grace_s * net_gain_s
    if max_darkness is not None:
        dark = min(float(max_darkness), dark)
    if dark <= 0.0:
        return grace_s

    t = grace_s
    for step_k in range(120):
        drain_rate = base_drain_s * (1.0 + step_k)
        net_drain = drain_rate - net_gain_s
        if net_drain <= 0.0:
            dark = dark - net_drain * 1.0
            if max_darkness is not None:
                dark = min(float(max_darkness), dark)
            t += 1.0
            continue
        if dark <= net_drain * 1.0:
            t += dark / net_drain
            return t
        dark -= net_drain * 1.0
        t += 1.0
    return t


@dataclass(frozen=True)
class GloryUptimeResult:
    """Deterministic Glory charge cycle and uptime summary for War Banner or Eclipse."""

    mode: Literal["war_banner", "eclipse"]
    uptime: float
    cycle_period_s: float
    charge_time_s: float
    active_duration_s: float
    expected_glory_retained: float
    effective_glory_per_s: float


def _eclipse_expected_active_time(
    fight_dur_s: float,
    first_charge_t: float,
    charge_no_retain_t: float,
    charge_retain_t: float,
    cast_t: float,
    active_dur: float,
    retain_prob: float,
    can_gen_while_active: bool,
) -> float:
    """Exact probabilistic Markov/branching expected active time over `[0, fight_dur_s]` for Eclipse Glory retention."""
    if active_dur <= 0.0 or fight_dur_s <= 0.0:
        return 0.0
    p = max(0.0, min(1.0, float(retain_prob)))
    memo: dict[int, float] = {}

    def _from_post_cast(t_cast_start: float) -> float:
        # Active window starts after cast_t
        t_act_start = t_cast_start + cast_t
        if t_act_start >= fight_dur_s - 1e-12:
            return 0.0
        key = round(t_cast_start * 1_000_000)
        if key in memo:
            return memo[key]
        act_here = min(active_dur, fight_dur_s - t_act_start)
        t_act_end = t_act_start + active_dur
        if t_act_end >= fight_dur_s - 1e-12:
            memo[key] = act_here
            return act_here

        # Next cast timestamp depends on whether Glory was retained on THIS cast (prob p vs 1-p)
        if can_gen_while_active:
            next_ret = t_act_start + max(active_dur, charge_retain_t)
            next_no = t_act_start + max(active_dur, charge_no_retain_t)
        else:
            next_ret = t_act_end + charge_retain_t
            next_no = t_act_end + charge_no_retain_t

        future = 0.0
        if p > 0.0 and next_ret > t_cast_start + 1e-12 and next_ret < fight_dur_s - 1e-12:
            future += p * _from_post_cast(next_ret)
        if p < 1.0 and next_no > t_cast_start + 1e-12 and next_no < fight_dur_s - 1e-12:
            future += (1.0 - p) * _from_post_cast(next_no)
        ans = act_here + future
        memo[key] = ans
        return ans

    return _from_post_cast(first_charge_t)


def _war_banner_discrete_charge_time(
    hits_per_s: float,
    max_glory: float,
    glory_per_hit_eff: float,
    icd_s: float,
    passive_glory_s: float,
    *,
    start_glory: float = 0.0,
) -> float:
    """Exact time to reach `max_glory` from `start_glory` under discrete hit timestamps `t_k = k / hits_per_s` + Glory ICD."""
    if start_glory >= max_glory - 1e-12:
        return 0.0
    if hits_per_s <= 0.0 or glory_per_hit_eff <= 0.0:
        if passive_glory_s <= 0.0:
            return 999.0
        return (max_glory - start_glory) / passive_glory_s

    hit_dt = 1.0 / float(hits_per_s)
    # Discrete step between eligible Glory-generating hits: smallest multiple of `hit_dt` >= `icd_s`
    # e.g. hits_per_s=0.1 -> hit_dt=10s >= 0.5s -> eligible hits at t=0, 10, 20, ..., 90s (90s for 10 hits)!
    hits_per_icd = max(1, math.ceil(icd_s / hit_dt - 1e-12))
    elig_step = hits_per_icd * hit_dt

    glory = float(start_glory)
    t_now = 0.0
    # First eligible hit lands at t = 0.0
    glory += glory_per_hit_eff
    if glory >= max_glory - 1e-12:
        return 0.0

    for _ in range(100_000):
        t_next_hit = t_now + elig_step
        if passive_glory_s > 0.0:
            g_before_hit = glory + passive_glory_s * elig_step
            if g_before_hit >= max_glory - 1e-12:
                return t_now + (max_glory - glory) / passive_glory_s
            glory = g_before_hit
        t_now = t_next_hit
        glory += glory_per_hit_eff
        if glory >= max_glory - 1e-12:
            return t_now
    return t_now


def sim_glory_uptime(
    *,
    mode: Literal["war_banner", "eclipse"] = "war_banner",
    hits_per_s: float = 4.0,
    duration_s: float | None = None,
    max_glory: float = 100.0,
    glory_per_hit: float = 10.0,
    icd_s: float = 0.5,
    glory_gen_inc_pct: float = 0.0,
    can_gen_while_active: bool | None = None,
    fight_dur_s: float = 180.0,
    cast_time_s: float | None = None,
    # Glorious Anticipation (+1 Glory every 2s per Rare/Unique in Presence)
    has_glorious_anticipation: bool = False,
    rare_unique_in_presence: int = 1,
    # Eclipse-specific inputs
    start_darkness: float = 100.0,
    max_darkness: float | None = None,
    darkness_regen_per_s: float = 3.0,
    eclipse_level: int = 20,
    quality: int = 20,
    gemling_quality: bool = False,
) -> GloryUptimeResult:
    """Shared PoE2 1.0 Glory ICD & uptime simulator for BOTH `War Banner` and `Eclipse`.

    * `War Banner`: discrete eligible hit timestamps respecting Glory ICD (`Keywords.txt:4443`), `glory_per_hit=10`
      vs Unique Boss (`War_Banner.txt:111-115`), `can_gen_while_active=True` (`War_Banner.txt:154`), plus optional
      `Glorious Anticipation` (`+0.5 Glory/s` per Rare/Unique in Presence).
    * `Eclipse`: exact probabilistic branching over ordinary 20Q `25%` chance to retain `40%` Glory (`Eclipse.txt:31`),
      `3.0s` grace, stepped `1000ms` drain via `eclipse_duration_stepped`, Darkness-driven Glory generation + optional
      `Glorious Anticipation` (`+0.5 Glory/s` per Rare/Unique in Presence).
    """
    gen_mult = max(0.0, 1.0 + float(glory_gen_inc_pct) / 100.0)
    passive_glory_s = (0.5 * max(0, int(rare_unique_in_presence)) * gen_mult) if has_glorious_anticipation else 0.0

    if mode == "eclipse":
        q_stats = mech.get_skill_quality_effects("Eclipse", quality=quality, gemling_quality=gemling_quality)
        retain_chance = q_stats.get("chance_to_retain_40%_of_glory_on_use_%", 0) / 100.0
        retained_amt = 0.40 * max_glory
        exp_retained = retained_amt * retain_chance
        active_dur = (
            float(duration_s)
            if duration_s is not None
            else eclipse_duration_stepped(
                start_darkness,
                darkness_regen_per_s,
                skill_level=eclipse_level,
                quality=quality,
                gemling_quality=gemling_quality,
                max_darkness=max_darkness,
            )
        )
        cast_t = 0.75 if cast_time_s is None else float(cast_time_s)
        can_gen = False if can_gen_while_active is None else bool(can_gen_while_active)
        glory_rate_s = max(0.0, float(darkness_regen_per_s)) * gen_mult + passive_glory_s
        if glory_rate_s <= 0.0 or fight_dur_s <= 0.0 or (max_glory <= 0.0 and active_dur <= 0.0):
            return GloryUptimeResult("eclipse", 0.0, 999.0, 999.0, active_dur, exp_retained, 0.0)
        first_charge_t = max_glory / glory_rate_s
        charge_no_ret_t = max_glory / glory_rate_s
        charge_ret_t = max(0.0, max_glory - retained_amt) / glory_rate_s
        steady_charge_t = max(0.0, max_glory - exp_retained) / glory_rate_s
        period = (max(active_dur, steady_charge_t) + cast_t) if can_gen else (steady_charge_t + cast_t + active_dur)
        active_time = _eclipse_expected_active_time(
            fight_dur_s=float(fight_dur_s),
            first_charge_t=first_charge_t,
            charge_no_retain_t=charge_no_ret_t,
            charge_retain_t=charge_ret_t,
            cast_t=cast_t,
            active_dur=active_dur,
            retain_prob=retain_chance,
            can_gen_while_active=can_gen,
        )
        return GloryUptimeResult(
            mode="eclipse",
            uptime=min(1.0, active_time / fight_dur_s),
            cycle_period_s=period,
            charge_time_s=steady_charge_t,
            active_duration_s=active_dur,
            expected_glory_retained=exp_retained,
            effective_glory_per_s=glory_rate_s,
        )

    # War Banner mode: exact discrete eligible hit timestamps respecting Glory ICD (`Keywords.txt:4443`)
    active_dur = 10.0 if duration_s is None else float(duration_s)
    cast_t = 0.45 if cast_time_s is None else float(cast_time_s)
    can_gen = True if can_gen_while_active is None else bool(can_gen_while_active)
    g_per_hit_eff = float(glory_per_hit) * gen_mult
    hit_glory_s = 0.0
    if hits_per_s > 0.0 and g_per_hit_eff > 0.0:
        hit_dt = 1.0 / float(hits_per_s)
        elig_step = max(1, math.ceil(icd_s / hit_dt - 1e-12)) * hit_dt
        hit_glory_s = g_per_hit_eff / elig_step
    tot_glory_s = hit_glory_s + passive_glory_s
    if tot_glory_s <= 0.0 or fight_dur_s <= 0.0:
        return GloryUptimeResult("war_banner", 0.0, 999.0, 999.0, active_dur, 0.0, 0.0)
    charge_t = _war_banner_discrete_charge_time(
        hits_per_s=float(hits_per_s),
        max_glory=float(max_glory),
        glory_per_hit_eff=g_per_hit_eff,
        icd_s=float(icd_s),
        passive_glory_s=passive_glory_s,
    )
    period = (max(active_dur, charge_t) + cast_t) if can_gen else (charge_t + cast_t + active_dur)
    rem = max(0.0, fight_dur_s - (charge_t + cast_t))
    if rem <= 0.0:
        return GloryUptimeResult("war_banner", 0.0, period, charge_t, active_dur, 0.0, tot_glory_s)
    if period <= 0.0:
        return GloryUptimeResult(
            mode="war_banner",
            uptime=1.0 if active_dur > 0.0 else 0.0,
            cycle_period_s=0.0,
            charge_time_s=charge_t,
            active_duration_s=active_dur,
            expected_glory_retained=0.0,
            effective_glory_per_s=tot_glory_s,
        )
    n_full = int(rem // period)
    tail = rem - n_full * period
    active_time = n_full * active_dur + min(active_dur, tail)
    return GloryUptimeResult(
        mode="war_banner",
        uptime=min(1.0, active_time / fight_dur_s),
        cycle_period_s=period,
        charge_time_s=charge_t,
        active_duration_s=active_dur,
        expected_glory_retained=0.0,
        effective_glory_per_s=tot_glory_s,
    )


# ===========================================================================
# 4. Unified Defence, EHP & Max-Hit Calculator
# ===========================================================================


def campaign_ledger(
    level: int,
    *,
    choices: mech.CampaignChoices | None = None,
    boons: mech.ExpeditionBoons = mech.DEFAULT_ENDGAME_BOONS,
) -> tuple[mech.BaseStats, mech.CampaignRewards]:
    """Return `(base_stats(level), resolve_campaign_rewards(choices, boons))` with zero Expedition Boons by default."""
    return mech.base_stats(level), mech.resolve_campaign_rewards(choices=choices, boons=boons)


def compute_mom_pool(life: float, available_mana: float, mom_frac: float) -> float:
    """Effective Life+Mana hit pool under Mind Over Matter (`mom_frac` in `[0, 1]`)."""
    lf_raw = float(life)
    mn_raw = float(available_mana)
    f_raw = float(mom_frac)
    if not (math.isfinite(lf_raw) and math.isfinite(mn_raw) and math.isfinite(f_raw)):
        raise ValueError(
            f"compute_mom_pool arguments must be finite (life={life!r}, available_mana={available_mana!r}, mom_frac={mom_frac!r})"
        )
    lf = max(0.0, lf_raw)
    mn = max(0.0, mn_raw)
    f = max(0.0, min(1.0, f_raw))
    if f <= 0.0 or mn <= 0.0:
        return lf
    if f >= 1.0:
        return lf + mn
    # Pool H satisfies min(H * f, mn) absorbed by mana and remainder by life: H = min(lf / (1 - f), lf + mn)
    return min(lf / (1.0 - f), lf + mn)


@dataclass(frozen=True)
class DefenseSummary:
    """Complete PoE2 1.0 defensive snapshot wired 100% to `sebbuild_poe2.core.mechanics`."""

    level: int
    effective_life: float
    energy_shield: float
    mom_effective_life: float
    total_hit_pool: float
    armour: float
    effective_armour_for_phys: float
    evasion: float
    deflection_rating: float
    evade_chance: float
    deflect_chance: float
    net_fire_res_pct: float
    net_cold_res_pct: float
    net_light_res_pct: float
    net_chaos_res_pct: float
    phys_max_hit: float
    fire_max_hit: float
    cold_max_hit: float
    light_max_hit: float
    ele_max_hit: float
    chaos_max_hit: float
    phys_ehp: float
    ele_ehp: float
    chaos_ehp: float
    campaign_net_ele_res_pct: dict[str, int]
    armour_applies_to_ele_pct: float
    faster_es_recharge_start_pct: float
    enemy_accuracy_eff: float


def compute_defense_summary(
    *,
    level: int = 95,
    life: float = 2500.0,
    energy_shield: float = 0.0,
    armour: float = 0.0,
    evasion: float = 0.0,
    raw_fire_res_pct: float = 120.0,
    raw_cold_res_pct: float = 120.0,
    raw_light_res_pct: float = 120.0,
    raw_chaos_res_pct: float = 75.0,
    max_fire_res_pct: float = 75.0,
    max_cold_res_pct: float = 75.0,
    max_light_res_pct: float = 75.0,
    max_chaos_res_pct: float = 75.0,
    armour_applies_to_ele_pct: float = 0.0,
    deflection_pct_of_evasion: float = 0.0,
    flat_deflection: float = 0.0,
    faster_es_recharge_start_pct: float = 0.0,
    phys_taken_as_fire_pct: float = 0.0,
    hit_conversions: Mapping[str, Mapping[str, float]] | None = None,
    protect_me_from_harm: bool = False,
    chaos_inoculation: bool = False,
    mind_over_matter_pct: float = 0.0,
    available_mana: float = 0.0,
    lucky_deflect: bool = False,
    enemy_blinded: bool = False,
    blind_effect_mult: float = 1.0,
    cannot_evade: bool = False,
    campaign_choices: mech.CampaignChoices | None = None,
    boons: mech.ExpeditionBoons = mech.DEFAULT_ENDGAME_BOONS,
    monster_level: int = 82,
    monster_profile: mech.MonsterProfileName = "pinnacle",
    include_boss_ele_pen: bool = False,
    resistance_penalty_override: int | None = None,
) -> DefenseSummary:
    """Compute PoE2 1.0 Max Hits, EHP, Evade, Deflect & Resistances via `core.mechanics`.

    * Campaign ledger defaults to `DEFAULT_ENDGAME_BOONS` (zero Expedition Boons -> `-45%` net Ele Res with 3 Res
      Tattoos) and applies all 3 parts of `Rakiata's Lesson` (`15%` Armour→Ele, `12%` EV→Deflection, `12%` faster ES
      recharge start) when `campaign_choices.karui_lesson == "rakiata"`.
    * `protect_me_from_harm=True` applies PoE2 1.0's `25% less Evasion Rating` (`0.75x`, NOT 50%!) and evaluates
      Armour Physical DR against combined `armour + effective_evasion` (`tree-1.0.0.json` node `65173`).
    * `phys_taken_as_fire_pct` (e.g. `Cloak of Flame` 50%) routes pre-Armour via `mitigate_shifted_hit` /
      `shifted_max_hit`, while `armour_applies_to_ele_pct` evaluates Armour pre-resistance on each routed Ele hit!
    * `chaos_inoculation=True` enforces `effective_life = 1.0` and `chaos_max_hit = math.inf`.
    """
    rewards = mech.resolve_campaign_rewards(choices=campaign_choices, boons=boons)
    monster = mech.monster_stats(level=monster_level, profile=monster_profile)

    eff_ev = max(0.0, float(evasion)) * (PROTECT_ME_FROM_HARM_EV_MULT if protect_me_from_harm else 1.0)
    eff_armour = max(0.0, float(armour))
    phys_armour = eff_armour + eff_ev if protect_me_from_harm else eff_armour

    tot_armour_to_ele = float(armour_applies_to_ele_pct) + float(rewards.armour_applies_to_ele_pct)
    tot_defl_pct = float(deflection_pct_of_evasion) + float(rewards.deflection_pct_of_evasion)
    tot_es_start = float(faster_es_recharge_start_pct) + float(rewards.faster_es_recharge_start_pct)
    defl_rating = float(flat_deflection) + eff_ev * (tot_defl_pct / 100.0)

    # Resistances: raw + campaign net_res_pct (optional per-act penalty override for campaign Acts 1-6)
    res_pen_delta = (
        int(resistance_penalty_override) - int(rewards.ele_res_penalty_pct)
        if resistance_penalty_override is not None
        else 0
    )
    net_fire = min(float(max_fire_res_pct), float(raw_fire_res_pct) + rewards.net_res_pct["fire"] + res_pen_delta)
    net_cold = min(float(max_cold_res_pct), float(raw_cold_res_pct) + rewards.net_res_pct["cold"] + res_pen_delta)
    net_light = min(
        float(max_light_res_pct), float(raw_light_res_pct) + rewards.net_res_pct["lightning"] + res_pen_delta
    )
    net_chaos = min(float(max_chaos_res_pct), float(raw_chaos_res_pct) + rewards.net_res_pct["chaos"])

    eff_life = 1.0 if chaos_inoculation else max(1.0, float(life))
    eff_es = max(0.0, float(energy_shield))
    mom_life = (
        eff_life if chaos_inoculation else compute_mom_pool(eff_life, available_mana, mind_over_matter_pct / 100.0)
    )

    # Enemy accuracy under Blind (-20% * blind_effect_mult)
    blind_mult = (1.0 - min(0.95, BLIND_LESS_EV_ACC_FRAC * max(0.0, blind_effect_mult))) if enemy_blinded else 1.0
    enemy_acc_eff = monster.accuracy * blind_mult
    evade_c = 0.0 if cannot_evade else mech.player_evade_chance(eff_ev, enemy_acc_eff)
    defl_c = mech.deflect_chance(defl_rating, enemy_acc_eff)
    if lucky_deflect and defl_c > 0.0:
        defl_c = mech.lucky_prob(defl_c)

    # Build hit_conversions map (summing case-insensitive source/destination keys + Cloak of Flame)
    merged_conv: dict[str, dict[str, float]] = {}
    for src, dsts in (hit_conversions or {}).items():
        s_row = merged_conv.setdefault(src.lower(), {})
        for k, v in dsts.items():
            dl = k.lower()
            s_row[dl] = s_row.get(dl, 0.0) + float(v)
    if phys_taken_as_fire_pct > 0.0:
        p_row = merged_conv.setdefault("physical", {})
        p_row["fire"] = p_row.get("fire", 0.0) + float(phys_taken_as_fire_pct) / 100.0

    # Single unified `DefenceProfile`: under `...and Protect me from Harm`, ALL routed Physical damage (including
    # elemental hits shifted to Physical!) uses combined `eff_armour + eff_ev`, while Elemental damage uses ONLY
    # `eff_armour * tot_armour_to_ele / 100` (via scaling `armour_applies_to_ele_pct` by `eff_armour / phys_armour`).
    ele_armour_pct_eff = (
        (tot_armour_to_ele * eff_armour / phys_armour)
        if (protect_me_from_harm and phys_armour > 0.0)
        else tot_armour_to_ele
    )
    ele_pen = monster.ele_pen_vs_player_pct if include_boss_ele_pen else 0.0
    # Avoidance + Deflection EHP multiplier: hit_mult = (1 - evade) * (1 - deflect * 0.40)
    avg_taken_mult = max(0.05, (1.0 - evade_c) * (1.0 - defl_c * mech.BASE_DEFLECT_DR))

    from sebbuild_poe2.core import _blood_bridge as _bb

    _conv_flat = (ctypes_conv := [0.0] * 25)
    _dt_idx = {"physical": 0, "fire": 1, "cold": 2, "lightning": 3, "chaos": 4}
    for _s_k, _dsts in merged_conv.items():
        _si = _dt_idx.get(_s_k)
        if _si is None:
            raise KeyError(f"Unknown damage type {_s_k!r}; expected one of {mech.DAMAGE_TYPES}")
        for _d_k, _fv in _dsts.items():
            _di = _dt_idx.get(_d_k)
            if _di is None:
                raise KeyError(f"Unknown damage type {_d_k!r}; expected one of {mech.DAMAGE_TYPES}")
            if _di != _si and _fv > 0.0:
                ctypes_conv[_si * 5 + _di] += float(_fv)
    import ctypes as _ct

    _b_inp = _bb.DefenseInputC(
        effective_life=mom_life,
        energy_shield=eff_es,
        armour=phys_armour,
        armour_applies_to_ele_pct=ele_armour_pct_eff,
        armour_defence_inc=0.0,
        max_dr=0.90,
        res=(_ct.c_double * 5)(0.0, net_fire / 100.0, net_cold / 100.0, net_light / 100.0, net_chaos / 100.0),
        ele_pen_pct=ele_pen,
        enemy_overwhelm=0.0,
        avg_taken_mult=avg_taken_mult,
        conv=(_ct.c_double * 25)(*_conv_flat),
        chaos_inoculation=1 if chaos_inoculation else 0,
        _pad=0,
    )
    _b_out = _bb.compute_defense_max_hits_blood(_b_inp)
    if _b_out is None:
        raise RuntimeError("Blood compute_defense_max_hits_blood returned None")
    phys_mh = float(_b_out.phys_max_hit)
    fire_mh = float(_b_out.fire_max_hit)
    cold_mh = float(_b_out.cold_max_hit)
    light_mh = float(_b_out.light_max_hit)
    ele_mh = float(_b_out.ele_max_hit)
    chaos_mh = float(_b_out.chaos_max_hit)
    phys_ehp = float(_b_out.phys_ehp)
    ele_ehp = float(_b_out.ele_ehp)
    chaos_ehp = float(_b_out.chaos_ehp)

    return DefenseSummary(
        level=int(level),
        effective_life=eff_life,
        energy_shield=eff_es,
        mom_effective_life=mom_life,
        total_hit_pool=mom_life + eff_es,
        armour=eff_armour,
        effective_armour_for_phys=phys_armour,
        evasion=eff_ev,
        deflection_rating=defl_rating,
        evade_chance=evade_c,
        deflect_chance=defl_c,
        net_fire_res_pct=net_fire,
        net_cold_res_pct=net_cold,
        net_light_res_pct=net_light,
        net_chaos_res_pct=net_chaos,
        phys_max_hit=phys_mh,
        fire_max_hit=fire_mh,
        cold_max_hit=cold_mh,
        light_max_hit=light_mh,
        ele_max_hit=ele_mh,
        chaos_max_hit=chaos_mh,
        phys_ehp=phys_ehp,
        ele_ehp=ele_ehp,
        chaos_ehp=chaos_ehp,
        campaign_net_ele_res_pct={
            "fire": rewards.net_res_pct["fire"],
            "cold": rewards.net_res_pct["cold"],
            "lightning": rewards.net_res_pct["lightning"],
        },
        armour_applies_to_ele_pct=tot_armour_to_ele,
        faster_es_recharge_start_pct=tot_es_start,
        enemy_accuracy_eff=enemy_acc_eff,
    )


# ===========================================================================
# 5. Unified Spirit Capacity & Reservation Ledger
# ===========================================================================


@dataclass(frozen=True)
class PersistentSpiritSkill:
    """One persistent Spirit-reserving skill entry for `compute_spirit_ledger`."""

    name: str
    base_spirit: float
    extra_spirit: float = 0.0
    res_mult: float = 1.0
    inc_res: float = 0.0
    more_res: float = 1.0
    inc_eff: float = 0.0
    more_eff: float = 1.0


@dataclass(frozen=True)
class SpiritLedger:
    """Complete Spirit capacity, Grace/equipment/passive-area audit & reservation breakdown."""

    campaign_spirit: int
    equipment_spirit_effective: int
    jewel_item_spirit_effective: int
    passive_area_spirit: int
    grace_body_spirit: int
    stripped_item_spirit: int
    less_spirit_mult: float
    total_capacity: int
    reservations: dict[str, int]
    total_reserved: int
    unreserved_spirit: int
    is_legal: bool


def compute_spirit_ledger(
    skills: Sequence[PersistentSpiritSkill],
    *,
    campaign_spirit: int = mech.CAMPAIGN_SPIRIT,
    equipment_flat_spirit: float = 0.0,
    jewel_item_flat_spirit: float = 0.0,
    passive_area_spirit: float = 0.0,
    lead_me_through_grace: bool = False,
    body_local_evasion: float = 0.0,
    body_local_es: float = 0.0,
    global_inc_res_eff_pct: float = 0.0,
    less_spirit_pct: float = 0.0,
    inc_spirit_pct: float = 0.0,
    has_no_spirit: bool = False,
    less_spirit_res_eff_pct: float = 0.0,
) -> SpiritLedger:
    """Compute exact Spirit capacity & reservations (`CalcSetup.lua:1522-1530`, `CalcDefence.lua:202-268`).

    * When `has_no_spirit=True` (e.g. `Embrace the Night` `14793`: "You have no Spirit"):
        - Total Spirit capacity is forced to `0` (`total_capacity = 0`).
    * When `lead_me_through_grace=True` (`CannotGainSpiritFromEquipment`):
        - Flat Spirit from ALL item slots — BOTH regular equipment AND socketed jewel items — is stripped (`0`),
        - Passive-area Spirit (from `Against the Darkness` / `Time-Lost` added onto passive nodes) IS KEPT,
        - Body Armour grants `floor(body_local_evasion / 20) + floor(body_local_es / 8)` Spirit (`tree-1.0.0.json:8143`).
    * `less_spirit_pct` (e.g. `Flesh Crucible` `less Spirit`) scales final Spirit capacity via `floor(raw * mult)`.
    * `less_spirit_res_eff_pct` (e.g. `Lord of the Wilds` 50% less Spirit Reservation Efficiency) scales `more_eff`.
    """
    if has_no_spirit:
        stripped = math.floor(max(0.0, equipment_flat_spirit) + max(0.0, jewel_item_flat_spirit))
        eq_eff = 0
        jwl_eff = 0
        grace_sp = 0
        area_sp = 0
        less_mult = 0.0
        total_cap = 0
    else:
        if lead_me_through_grace:
            stripped = math.floor(max(0.0, equipment_flat_spirit) + max(0.0, jewel_item_flat_spirit))
            eq_eff = 0
            jwl_eff = 0
            grace_sp = math.floor(max(0.0, body_local_evasion) / 20.0) + math.floor(max(0.0, body_local_es) / 8.0)
        else:
            stripped = 0
            eq_eff = math.floor(max(0.0, equipment_flat_spirit))
            jwl_eff = math.floor(max(0.0, jewel_item_flat_spirit))
            grace_sp = 0

        area_sp = math.floor(max(0.0, passive_area_spirit))
        raw_cap = int(campaign_spirit) + eq_eff + jwl_eff + area_sp + grace_sp
        less_mult = max(0.0, 1.0 - float(less_spirit_pct) / 100.0)
        inc_mult = max(0.0, 1.0 + float(inc_spirit_pct) / 100.0)
        # Round to 9 dp before flooring so IEEE-754 artefacts like `100 * (1 - 0.34) = 65.99999999999999` floor to 66!
        total_cap = max(0, math.floor(round(raw_cap * inc_mult * less_mult, 9)))

    res_eff_more_mult = max(0.01, 1.0 - float(less_spirit_res_eff_pct) / 100.0)
    res_map: dict[str, int] = {}
    tot_res = 0
    for sk in skills:
        if sk.name in res_map:
            raise ValueError(f"Duplicate persistent Spirit skill reservation name: {sk.name!r}")
        cost = mech.host_spirit_reservation(
            base=sk.base_spirit,
            extra=sk.extra_spirit,
            res_mult=sk.res_mult,
            inc_res=sk.inc_res,
            more_res=sk.more_res,
            inc_eff=sk.inc_eff + global_inc_res_eff_pct,
            more_eff=sk.more_eff * res_eff_more_mult,
        )
        res_map[sk.name] = cost
        tot_res += cost
    unres = total_cap - tot_res
    return SpiritLedger(
        campaign_spirit=int(campaign_spirit),
        equipment_spirit_effective=eq_eff,
        jewel_item_spirit_effective=jwl_eff,
        passive_area_spirit=area_sp,
        grace_body_spirit=grace_sp,
        stripped_item_spirit=stripped,
        less_spirit_mult=less_mult,
        total_capacity=total_cap,
        reservations=res_map,
        total_reserved=tot_res,
        unreserved_spirit=unres,
        is_legal=tot_res <= total_cap,
    )
