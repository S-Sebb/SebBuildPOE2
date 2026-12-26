"""PR #16 fast bit-packed JointTirelessImpaleTracker and causal bleed/empowerment stream helpers."""

from __future__ import annotations

import ctypes
import hashlib
import operator
import os
import random
import shutil
import subprocess
import threading
import warnings
from pathlib import Path

from sebbuild_poe2.core import mechanics as M

_ITEMGETTER_1 = operator.itemgetter(1)

# Bit-packing layout for JointTirelessImpaleTracker state keys:
#   bits  0..14: 5 cast slots (3 bits each, storing flag + 1 in 0..4 for flags -1..3)
#   bits 15..17: 3 stance bits (0 or 1)
#   bits 18..25: emp_charges (0..255)
#   bits 26+   : interned impale queue ID (qid >= 0; qid == 0 is empty queue ())
_META_BITS = 26
_META_MASK = (1 << _META_BITS) - 1
_CHARGE_SHIFT = 18
_CHARGE_MASK = 0xFF << _CHARGE_SHIFT
_CHARGE_UNIT = 1 << _CHARGE_SHIFT
_INIT_META = (1 << 0) | (1 << 3) | (1 << 6) | (1 << 9) | (1 << 12)


def _impale_q_push_1_exact(
    q: tuple[tuple[float, float], ...],
    val: float,
    max_stacks: float,
    old_w: float,
) -> tuple[tuple[tuple[float, float], ...], float]:
    """Bit-exact fast path for pushing weight 1.0 into an integer-weight queue (zero list/sum allocations)."""
    if not q:
        return ((val, 1.0),), 1.0
    if old_w < max_stacks:
        n = len(q)
        for idx in range(n):
            s, sw = q[idx]
            diff = s - val
            if diff <= 1e-9:
                if diff >= -1e-9:
                    return q[:idx] + ((s, sw + 1.0),) + q[idx + 1 :], old_w + 1.0
                return q[:idx] + ((val, 1.0),) + q[idx:], old_w + 1.0
        return q + ((val, 1.0),), old_w + 1.0
    # old_w == max_stacks (all weights are positive integers summing to max_stacks)
    ls, lw = q[-1]
    if val <= ls + 1e-9:
        return q, max_stacks
    # val > ls + 1e-9 -> insert strictly before tail and trim 1.0 from tail
    n_m1 = len(q) - 1
    tail = ((ls, lw - 1.0),) if lw > 1.0 else ()
    for idx in range(n_m1):
        s, sw = q[idx]
        diff = s - val
        if diff <= 1e-9:
            if diff >= -1e-9:
                return q[:idx] + ((s, sw + 1.0),) + q[idx + 1 : n_m1] + tail, max_stacks
            return q[:idx] + ((val, 1.0),) + q[idx:n_m1] + tail, max_stacks
    return q[:n_m1] + ((val, 1.0),) + tail, max_stacks


def _impale_q_push_w(
    q: tuple[tuple[float, float], ...],
    val: float,
    w: float,
    max_stacks: float,
    old_w: float = -1.0,
) -> tuple[tuple[tuple[float, float], ...], float]:
    """Fast-path push returning (new_q, new_weight), preserving bit-exact trimming near max_stacks."""
    if val <= 1e-9 or w <= 1e-12:
        return q, old_w
    if not q and w <= max_stacks + 1e-12:
        return ((val, w),), w
    # O(1) no-op when queue is already at max_stacks and incoming stack is strictly weaker than tail!
    if old_w >= max_stacks - 1e-12 and q and val < q[-1][0] - 1e-9:
        return q, old_w
    # When strictly below max_stacks (with 1e-6 safety margin), no trimming can occur -> skip list/sum allocations!
    if old_w >= 0.0 and old_w + w <= max_stacks - 1e-6:
        for idx, (s, sw) in enumerate(q):
            diff = s - val
            if -1e-9 <= diff <= 1e-9:
                return q[:idx] + ((s, sw + w),) + q[idx + 1 :], old_w + w
            if diff < -1e-9:
                return q[:idx] + ((val, w),) + q[idx:], old_w + w
        return q + ((val, w),), old_w + w
    items = list(q)
    merged = False
    insert_idx = len(items)
    for idx, (s, sw) in enumerate(items):
        diff = s - val
        if -1e-9 <= diff <= 1e-9:
            items[idx] = (s, sw + w)
            merged = True
            break
        if diff < -1e-9:
            insert_idx = idx
            break
    if not merged:
        items.insert(insert_idx, (val, w))
    tot_w = sum([sw for _, sw in items])
    while tot_w > max_stacks + 1e-12 and items:
        excess = tot_w - max_stacks
        ls, lw = items[-1]
        if lw <= excess + 1e-12:
            tot_w -= lw
            items.pop()
        else:
            items[-1] = (ls, lw - excess)
            tot_w = max_stacks
    return tuple(items), tot_w


def _impale_q_extract_items(
    q: tuple[tuple[float, float], ...],
    want_w: float,
) -> tuple[tuple[tuple[float, float], ...], float, float, tuple[tuple[float, float], ...]]:
    """Extract up to `want_w` strongest Impale stack weight from descending queue.

    Returns ``(new_q, pre_dmg, extracted_w, extracted_items)`` where ``extracted_items`` is a tuple of
    ``(stack_strength, extracted_weight)`` pairs so nonlinear per-outcome Armour mitigation can be
    evaluated on ``base_hit + stack_strength`` BEFORE probability weighting across outcomes.
    """
    if not q or want_w <= 1e-12:
        return q, 0.0, 0.0, ()
    # Fast path for the overwhelmingly common single-head extraction (sw0 >= want_w - 1e-12)
    s0, sw0 = q[0]
    if sw0 > want_w + 1e-12:
        return ((s0, sw0 - want_w),) + q[1:], s0 * want_w, want_w, ((s0, want_w),)
    if sw0 >= want_w - 1e-12:
        return q[1:], s0 * sw0, sw0, ((s0, sw0),)
    rem = want_w
    pre_dmg = 0.0
    ext_w = 0.0
    idx = 0
    n = len(q)
    out: list[tuple[float, float]] = []
    ext_items: list[tuple[float, float]] = []
    while idx < n and rem > 1e-12:
        s, sw = q[idx]
        if sw <= rem + 1e-12:
            pre_dmg += s * sw
            ext_w += sw
            ext_items.append((s, sw))
            rem -= sw
            idx += 1
        else:
            pre_dmg += s * rem
            ext_w += rem
            ext_items.append((s, rem))
            out.append((s, sw - rem))
            rem = 0.0
            idx += 1
            break
    if idx < n:
        out.extend(q[idx:])
    return tuple(out), pre_dmg, ext_w, tuple(ext_items)


def _impale_q_extract(
    q: tuple[tuple[float, float], ...],
    want_w: float,
) -> tuple[tuple[tuple[float, float], ...], float, float]:
    """Extract up to `want_w` strongest Impale stack weight from descending queue; returns (new_q, pre_dmg, extracted_w)."""
    new_q, pre_dmg, ext_w, _ = _impale_q_extract_items(q, want_w)
    return new_q, pre_dmg, ext_w


class _PyJointTirelessImpaleTracker:
    """Joint state distribution over `(emp_charges, active_casts, cycle_stances, impale_queue_tuple) -> prob`.

    Tracks Infernal Cry empowerment charges (with Tireless `p_tireless_keep` charge retention),
    per-cast empowerment + optional shared secondary/stance outcome flags for up to 5 overlapping skill slots
    (`wc=0, bb=1, cyc=2, ss=3, sb=4`), retained cycle stance channels (`blood=0, sand_even=1, sand_odd=2`)
    so dependent casts in the same cycle (`Bloodied Blade` -> `Cyclone` wave; `Sand Scour` -> `Worldcutter` sand)
    share the exact same stance activation outcome without independent resampling, and the Malice Impale stack queue.

    Slot flag encoding:
      - `-1`: cast skipped (`1 - p_used`, e.g. `cost_bb` when Blood Stance did not activate)
      - `0`: unempowered, secondary/stance ON
      - `1`: empowered, secondary/stance ON
      - `2`: unempowered, secondary/stance OFF (`1 - p_secondary`)
      - `3`: empowered, secondary/stance OFF (`1 - p_secondary`)

    Mode:
      - `max_states == 0` (default): unbounded exact joint distribution (zero approximation).
      - `max_states > 0` (production 48-cycle sim uses `160` as a soft pruning target): keeps the top
        `keep_n = max(16, max_states - 32)` states verbatim and merges only the remaining low-probability tail per
        `(emp_charges, active_casts, cycle_stances)` bucket (so total states can exceed `max_states` if >32 distinct
        buckets appear in the tail), preserving probability conservation and marginal distributions to machine
        precision (measured `<0.02%` steady-state DPS bias at `max_states=160`).
    """

    SLOT_WC = 0
    SLOT_BB = 1
    SLOT_CYC = 2
    SLOT_SS = 3
    SLOT_SB = 4

    STANCE_BLOOD = 0
    STANCE_SAND_EVEN = 1
    STANCE_SAND_ODD = 2

    def __init__(
        self,
        p_mit_imp: float,
        max_emp_charges: int = 2,
        p_tireless_keep: float = 0.0,
        max_stacks: float = 20.0,
        max_states: int = 0,
        impale_magnitude_pct: float = 0.0,
        fba_phys_taken_inc: float = M.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC,
        _shared_pool: _PyJointTirelessImpaleTracker | None = None,
    ) -> None:
        self.p_mit_imp = max(1e-6, float(p_mit_imp))
        self.max_emp_charges = int(max_emp_charges)
        if not (0 <= self.max_emp_charges < 256):
            raise ValueError(f"max_emp_charges out of range 0..255: {self.max_emp_charges}")
        self.p_tireless_keep = max(0.0, min(1.0, float(p_tireless_keep)))
        self.max_stacks = float(max_stacks)
        self.max_states = int(max_states)
        self.impale_store_frac = 0.30 * max(0.0, 1.0 + float(impale_magnitude_pct) / 100.0)
        self.fba_phys_taken_inc = float(fba_phys_taken_inc)
        # Interned impale queues: qid 0 is always empty queue () (optionally shared across trackers with same max_stacks)
        if _shared_pool is not None and abs(_shared_pool.max_stacks - self.max_stacks) <= 1e-12:
            self._q_tuples = _shared_pool._q_tuples
            self._q_weights = _shared_pool._q_weights
            self._q_exact = _shared_pool._q_exact
            self._q_full_tail = _shared_pool._q_full_tail
            self._q_to_id = _shared_pool._q_to_id
            self._ext1_cache = _shared_pool._ext1_cache
            self._push_by_val = _shared_pool._push_by_val
            self._round_cache = _shared_pool._round_cache
        else:
            self._q_tuples: list[tuple[tuple[float, float], ...]] = [()]
            self._q_weights: list[float] = [0.0]
            # True iff every weight in q is an exact positive integer summing to _q_weights[qid] (and max_stacks is integer)
            self._q_exact: list[bool] = [abs(self.max_stacks - round(self.max_stacks)) <= 1e-12]
            # Tail threshold for O(1) push no-op: when exact & full, skip if val <= tail + 1e-9 (stored as tail + 1e-9);
            # when non-exact & full, skip if val < tail - 1e-9 (stored as tail - 1e-9); else -1.0.
            self._q_full_tail: list[float] = [-1.0]
            self._q_to_id: dict[tuple[tuple[float, float], ...], int] = {(): 0}
            # Indexed directly by qid for O(1) list lookup; entry stores (qid_new << _META_BITS, pre_d, ew, s0, w0, ext_items)
            self._ext1_cache: list[tuple[int, float, float, float, float, tuple[tuple[float, float], ...]] | None] = [
                None
            ]
            # Maps emp_val -> {qid: (qid_hit << _META_BITS)}
            self._push_by_val: dict[float, dict[int, int]] = {}
            self._round_cache: dict[float, float] = {}
        # Bit-packed state key: (qid << _META_BITS) | meta
        self.states: dict[int, float] = {_INIT_META: 1.0}
        self.stored_total: float = 0.0
        self.extracted_total: float = 0.0
        self.peak_stacks: float = 0.0
        self.max_state_count: int = 1
        # Maximum single-step probability mass folded into per-(charges, active_casts, stances) tail buckets (in [0, 1])
        self.tail_merged_mass_max_step: float = 0.0
        self.tail_merge_steps: int = 0
        self.last_capped_phys: float = 0.0

    def _intern_q(self, q: tuple[tuple[float, float], ...], weight: float = -1.0, exact: bool = False) -> int:
        qid = self._q_to_id.get(q)
        if qid is None:
            qid = len(self._q_tuples)
            self._q_to_id[q] = qid
            self._q_tuples.append(q)
            self._q_weights.append(weight)
            self._q_exact.append(exact)
            self._ext1_cache.append(None)
            if q and weight >= self.max_stacks - 1e-12:
                self._q_full_tail.append((q[-1][0] + 1e-9) if exact else (q[-1][0] - 1e-9))
            else:
                self._q_full_tail.append(-1.0)
        elif weight >= 0.0 and self._q_weights[qid] < 0.0:
            self._q_weights[qid] = weight
            if exact:
                self._q_exact[qid] = True
            if q and weight >= self.max_stacks - 1e-12:
                self._q_full_tail[qid] = (q[-1][0] + 1e-9) if self._q_exact[qid] else (q[-1][0] - 1e-9)
        return qid

    @property
    def tail_merged_mass(self) -> float:
        """Backward-compatible alias for `tail_merged_mass_max_step`."""
        return self.tail_merged_mass_max_step

    def _prune_and_store(self, nxt: dict[int, float]) -> None:
        if self.max_states > 0 and len(nxt) > self.max_states:
            # Preserve top states verbatim and merge only the low-probability tail per (emp_charges, active_casts, stances),
            # keeping probability conservation and marginal distributions exact to 1e-15.
            ranked = sorted(nxt.items(), key=_ITEMGETTER_1, reverse=True)
            keep_n = max(16, self.max_states - 32)
            out: dict[int, float] = dict(ranked[:keep_n])
            tail_groups: dict[int, list[tuple[int, float]]] = {}
            step_merged_p = 0.0
            for sk, prob in ranked[keep_n:]:
                bk = sk & _META_MASK
                grp = tail_groups.get(bk)
                if grp is None:
                    tail_groups[bk] = [(sk >> _META_BITS, prob)]
                else:
                    grp.append((sk >> _META_BITS, prob))
            q_tuples = self._q_tuples
            max_st = self.max_stacks
            intern_q = self._intern_q
            round_cache = self._round_cache
            for bk, items in tail_groups.items():
                grp_p = sum([p for _, p in items])
                if grp_p <= 0.0:
                    continue
                step_merged_p += grp_p
                # Probability-weighted expected queue within the same (emp_charges, active_casts, stances) bucket
                acc: dict[float, float] = {}
                for qid, p in items:
                    if not qid:
                        continue
                    w_scale = p / grp_p
                    for s_val, s_w in q_tuples[qid]:
                        try:
                            rv = round_cache[s_val]
                        except KeyError:
                            rv = round(s_val, 2)
                            round_cache[s_val] = rv
                        w_add = s_w * w_scale
                        if rv > 1e-9 and w_add > 1e-12:
                            if rv in acc:
                                acc[rv] += w_add
                            else:
                                acc[rv] = w_add
                if acc:
                    m_items = sorted(acc.items(), reverse=True)
                    tot_w = sum([sw for _, sw in m_items])
                    while tot_w > max_st + 1e-12 and m_items:
                        excess = tot_w - max_st
                        ls, lw = m_items[-1]
                        if lw <= excess + 1e-12:
                            tot_w -= lw
                            m_items.pop()
                        else:
                            m_items[-1] = (ls, lw - excess)
                            tot_w = max_st
                    merged_qid = intern_q(tuple(m_items))
                else:
                    merged_qid = 0
                k = (merged_qid << _META_BITS) | bk
                if k in out:
                    out[k] += grp_p
                else:
                    out[k] = grp_p
            if step_merged_p > 0.0:
                self.tail_merged_mass_max_step = max(self.tail_merged_mass_max_step, step_merged_p)
                self.tail_merge_steps += 1
            nxt = out
        self.states = nxt
        self.max_state_count = max(self.max_state_count, len(nxt))

    def total_weight(self) -> float:
        q_weights = self._q_weights
        q_tuples = self._q_tuples
        tot = 0.0
        for sk, prob in self.states.items():
            qid = sk >> _META_BITS
            if qid:
                w = q_weights[qid]
                if w < 0.0:
                    w = sum([sw for _, sw in q_tuples[qid]])
                    q_weights[qid] = w
                tot += prob * w
        return tot

    def charge_dist(self) -> list[float]:
        dist = [0.0] * (self.max_emp_charges + 1)
        for sk, prob in self.states.items():
            dist[(sk >> _CHARGE_SHIFT) & 0xFF] += prob
        return dist

    def reset_charges(self, charges: int | None = None) -> None:
        target_c = self.max_emp_charges if charges is None else int(charges)
        if not (0 <= target_c <= self.max_emp_charges):
            raise ValueError(f"charges out of range 0..{self.max_emp_charges}: {target_c}")
        target_bits = target_c << _CHARGE_SHIFT
        clear_c = ~_CHARGE_MASK
        nxt: dict[int, float] = {}
        for sk, prob in self.states.items():
            k = (sk & clear_c) | target_bits
            if k in nxt:
                nxt[k] += prob
            else:
                nxt[k] = prob
        self._prune_and_store(nxt)

    def clear_stance(self, stance_ch: int) -> None:
        """Clear a retained cycle stance bit once all dependent casts in that cycle have completed."""
        if not (0 <= stance_ch < 3):
            raise IndexError(f"stance channel out of range 0..2: {stance_ch}")
        st_clear = ~(1 << (15 + stance_ch))
        nxt: dict[int, float] = {}
        for sk, prob in self.states.items():
            k = sk & st_clear
            if k in nxt:
                nxt[k] += prob
            else:
                nxt[k] = prob
        self._prune_and_store(nxt)

    def start_cast(
        self,
        slot: int,
        p_used: float = 1.0,
        p_secondary: float = 1.0,
        *,
        record_stance: int | None = None,
        record_secondary_stance: int | None = None,
        inherit_secondary_stance: int | None = None,
    ) -> float:
        """Consume an Infernal Cry charge (with Tireless retention) for `slot` and record cast empowerment & stance flags.

        - `record_stance`: stores whether this cast was used (`1`) vs skipped (`0`) in the given stance channel
          (e.g., `cost_bb` sets `STANCE_BLOOD` so `Cyclone` waves reuse the exact same Blood Stance outcome).
        - `record_secondary_stance`: stores this cast's sampled secondary outcome (`1` vs `0`) in the given stance
          channel (e.g., `ss_hit` sets `STANCE_SAND_EVEN`/`STANCE_SAND_ODD` for `Worldcutter` Sandstorm).
        - `inherit_secondary_stance`: reuses the retained cycle stance channel instead of independently resampling
          `p_secondary` (so `Cyclone` wave / `Worldcutter` sand stay 100% correlated with `Bloodied Blade` / `Sand Scour`).
        """
        if not (0 <= slot < 5):
            raise IndexError(f"slot out of range 0..4: {slot}")
        if record_stance is not None and not (0 <= record_stance < 3):
            raise IndexError(f"record_stance out of range 0..2: {record_stance}")
        if record_secondary_stance is not None and not (0 <= record_secondary_stance < 3):
            raise IndexError(f"record_secondary_stance out of range 0..2: {record_secondary_stance}")
        if inherit_secondary_stance is not None and not (0 <= inherit_secondary_stance < 3):
            raise IndexError(f"inherit_secondary_stance out of range 0..2: {inherit_secondary_stance}")
        pu = max(0.0, min(1.0, float(p_used)))
        ps = max(0.0, min(1.0, float(p_secondary)))
        pk = self.p_tireless_keep
        nxt: dict[int, float] = {}
        nxt_get = nxt.get
        p_emp_num = 0.0

        slot_shift = slot * 3
        slot_clear = ~(7 << slot_shift)
        # Pre-shifted flag values (flag + 1): -1->0, 0->1, 1->2, 2->3, 3->4
        fl_un_on = 1 << slot_shift
        fl_emp_on = 2 << slot_shift
        fl_un_off = 3 << slot_shift
        fl_emp_off = 4 << slot_shift

        rec_st_bit = (1 << (15 + record_stance)) if record_stance is not None else 0
        rec_st_clear = ~rec_st_bit
        rec_sec_bit = (1 << (15 + record_secondary_stance)) if record_secondary_stance is not None else 0
        rec_sec_clear = ~rec_sec_bit
        inh_sec_bit = (1 << (15 + inherit_secondary_stance)) if inherit_secondary_stance is not None else 0

        has_skip = pu < 1.0 - 1e-12
        has_use = pu > 1e-12
        p_skip_f = 1.0 - pu
        has_pk = pk > 1e-12
        p_n_pk = 1.0 - pk
        has_n_pk = p_n_pk > 1e-12
        has_ps = ps > 1e-12
        p_n_ps = 1.0 - ps
        has_n_ps = p_n_ps > 1e-12

        if inh_sec_bit:
            for sk, prob in self.states.items():
                if has_skip:
                    ks = (sk & slot_clear) & rec_st_clear
                    nxt[ks] = nxt_get(ks, 0.0) + prob * p_skip_f
                if has_use:
                    p_use = prob * pu
                    base = (sk | rec_st_bit) & slot_clear
                    c = (sk >> _CHARGE_SHIFT) & 0xFF
                    sec_on = bool(base & inh_sec_bit)
                    if sec_on:
                        base_sec = base | rec_sec_bit
                        if c <= 0:
                            k = base_sec | fl_un_on
                            nxt[k] = nxt_get(k, 0.0) + p_use
                        else:
                            p_emp_num += p_use
                            k_keep = base_sec | fl_emp_on
                            if has_pk:
                                nxt[k_keep] = nxt_get(k_keep, 0.0) + p_use * pk
                            if has_n_pk:
                                k_dec = k_keep - _CHARGE_UNIT
                                nxt[k_dec] = nxt_get(k_dec, 0.0) + p_use * p_n_pk
                    else:
                        base_sec = base & rec_sec_clear
                        if c <= 0:
                            k = base_sec | fl_un_off
                            nxt[k] = nxt_get(k, 0.0) + p_use
                        else:
                            p_emp_num += p_use
                            k_keep = base_sec | fl_emp_off
                            if has_pk:
                                nxt[k_keep] = nxt_get(k_keep, 0.0) + p_use * pk
                            if has_n_pk:
                                k_dec = k_keep - _CHARGE_UNIT
                                nxt[k_dec] = nxt_get(k_dec, 0.0) + p_use * p_n_pk
        else:
            for sk, prob in self.states.items():
                if has_skip:
                    ks = (sk & slot_clear) & rec_st_clear
                    nxt[ks] = nxt_get(ks, 0.0) + prob * p_skip_f
                if has_use:
                    p_use = prob * pu
                    base = (sk | rec_st_bit) & slot_clear
                    c = (sk >> _CHARGE_SHIFT) & 0xFF
                    if c <= 0:
                        if has_ps:
                            k_on = (base | rec_sec_bit) | fl_un_on
                            nxt[k_on] = nxt_get(k_on, 0.0) + p_use * ps
                        if has_n_ps:
                            k_off = (base & rec_sec_clear) | fl_un_off
                            nxt[k_off] = nxt_get(k_off, 0.0) + p_use * p_n_ps
                    else:
                        p_emp_num += p_use
                        if has_pk:
                            pm = p_use * pk
                            if has_ps:
                                k_on = (base | rec_sec_bit) | fl_emp_on
                                nxt[k_on] = nxt_get(k_on, 0.0) + pm * ps
                            if has_n_ps:
                                k_off = (base & rec_sec_clear) | fl_emp_off
                                nxt[k_off] = nxt_get(k_off, 0.0) + pm * p_n_ps
                        if has_n_pk:
                            pm = p_use * p_n_pk
                            base_dec = base - _CHARGE_UNIT
                            if has_ps:
                                k_on = (base_dec | rec_sec_bit) | fl_emp_on
                                nxt[k_on] = nxt_get(k_on, 0.0) + pm * ps
                            if has_n_ps:
                                k_off = (base_dec & rec_sec_clear) | fl_emp_off
                                nxt[k_off] = nxt_get(k_off, 0.0) + pm * p_n_ps
        self._prune_and_store(nxt)
        return (p_emp_num / pu) if has_use else 0.0

    def finish_cast(self, slot: int, *, clear_stance: int | None = None) -> None:
        """Clear in-flight cast flag (and optional cycle stance channel) once all hits of `slot` have resolved."""
        if not (0 <= slot < 5):
            raise IndexError(f"slot out of range 0..4: {slot}")
        if clear_stance is not None and not (0 <= clear_stance < 3):
            raise IndexError(f"clear_stance out of range 0..2: {clear_stance}")
        slot_shift = slot * 3
        clear_mask = ~(7 << slot_shift)
        if clear_stance is not None:
            clear_mask &= ~(1 << (15 + clear_stance))
        slot_zero = 1 << slot_shift
        nxt: dict[int, float] = {}
        for sk, prob in self.states.items():
            k = (sk & clear_mask) | slot_zero
            if k in nxt:
                nxt[k] += prob
            else:
                nxt[k] = prob
        self._prune_and_store(nxt)

    def process_hit(
        self,
        slot: int,
        hit_prob: float,
        emp_pre_mit_phys: float,
        *,
        can_push_emp: bool = True,
        use_slot_skip: bool = False,
        require_secondary: bool = False,
        base_extract_phys_hit: float | None = None,
        base_emp_phys_hit: float | None = None,
        boss_armour: float = 0.0,
        fully_broken_armour: bool = False,
        return_combined_phys: bool = False,
        phys_taken_mult: float = 1.0,
        leech_hit_cap: float = 0.0,
        nonphys_emp_hit: float = 0.0,
        nonphys_extract_hit: float = 0.0,
    ) -> float | tuple[float, float]:
        """Resolve one hit of `slot` across all joint states, branching cleanly on fractional hit occurrence (`hit_prob` vs `1 - hit_prob`).

        When ``base_extract_phys_hit`` is provided with ``boss_armour > 0``, evaluates PoE2 1.0 nonlinear
        Enemy Armour (``A / (A + 10 * D)``, 75% monster cap; ``Keywords.txt:3857-3863``: extracted Impale
        stored damage is added to Pre-mitigation Physical hit damage BEFORE Armour mitigation) on
        ``base_extract_phys_hit + impale_phys`` per tracker outcome BEFORE probability weighting across states.
        When ``return_combined_phys=True``, returns ``(total_phys_mit, impale_delta_mit)`` directly across
        empowered (``base_emp_phys_hit``) and unempowered (``base_extract_phys_hit + impale_phys``) outcomes.
        """
        if not (0 <= slot < 5):
            raise IndexError(f"slot out of range 0..4: {slot}")
        hp = max(0.0, min(1.0, float(hit_prob)))
        if hp <= 1e-9:
            self.last_capped_phys = 0.0
            return (0.0, 0.0) if return_combined_phys else 0.0
        emp_val = (
            self.impale_store_frac * float(emp_pre_mit_phys) if (can_push_emp and emp_pre_mit_phys > 1e-6) else 0.0
        )
        can_push = emp_val > 1e-9
        # Combined action+role code per encoded slot value raw in 0..4 (st_flag = raw - 1 in -1..3):
        #   0 = keep unchanged, role 0 (skipped)
        #   1 = push emp_val,   role 2 (empowered hit)
        #   2 = extract 1.0,    role 1 (unempowered hit)
        #   3 = keep unchanged, role 2 (empowered hit with can_push=False)
        push_code = 1 if can_push else 3
        if require_secondary:
            code_by_raw = (0, 2, push_code, 0, 0)
        elif use_slot_skip:
            code_by_raw = (0, 2, push_code, 2, push_code)
        else:
            code_by_raw = (push_code, 2, push_code, 2, push_code)

        ar = float(boss_armour)
        broken_m = ((1.0 + self.fba_phys_taken_inc) if fully_broken_armour else 1.0) * float(phys_taken_mult)
        use_nl_ar = (base_extract_phys_hit is not None) and (ar > 0.0) and (not fully_broken_armour)
        use_broken_scale = (base_extract_phys_hit is not None) or return_combined_phys
        cap_leech = float(leech_hit_cap)
        track_leech = cap_leech > 0.0
        np_e_hit = max(0.0, float(nonphys_emp_hit))
        np_u_hit = max(0.0, float(nonphys_extract_hit))
        out_scale = (broken_m if use_broken_scale else 1.0) * self.p_mit_imp
        h_unemp = max(0.0, float(base_extract_phys_hit)) if base_extract_phys_hit is not None else 0.0
        h_emp = max(0.0, float(base_emp_phys_hit)) if base_emp_phys_hit is not None else h_unemp
        if use_nl_ar:
            if h_unemp > 0.0:
                dr_u = min(ar / (ar + 10.0 * h_unemp), 0.75)
                mit_u_pre = h_unemp * (1.0 - dr_u)
            else:
                mit_u_pre = 0.0
            if return_combined_phys:
                if h_emp > 0.0:
                    dr_e = min(ar / (ar + 10.0 * h_emp), 0.75)
                    mit_e_pre = h_emp * (1.0 - dr_e)
                else:
                    mit_e_pre = 0.0
            else:
                mit_e_pre = 0.0
        else:
            mit_u_pre = h_unemp
            mit_e_pre = h_emp
        if track_leech:
            p_e_s = mit_e_pre * out_scale
            t_e_s = p_e_s + np_e_hit
            cap_e_pre = p_e_s if t_e_s <= cap_leech else (cap_leech * (p_e_s / t_e_s))
            p_u_s = mit_u_pre * out_scale
            t_u_s = p_u_s + np_u_hit
            cap_u_pre = p_u_s if t_u_s <= cap_leech else (cap_leech * (p_u_s / t_u_s))
        else:
            cap_e_pre = 0.0
            cap_u_pre = 0.0

        full_hp = hp >= 1.0 - 1e-12
        miss_hp = 1.0 - hp
        max_st = self.max_stacks
        max_st_m = max_st - 1e-12
        slot_shift = slot * 3
        q_tuples = self._q_tuples
        q_weights = self._q_weights
        q_exact = self._q_exact
        q_full_tail = self._q_full_tail
        q_to_id = self._q_to_id
        q_to_id_get = q_to_id.get
        ext1_cache = self._ext1_cache
        val_push_cache: dict[int, int]
        if can_push:
            val_push_cache = self._push_by_val.get(emp_val)  # type: ignore[assignment]
            if val_push_cache is None:
                val_push_cache = {}
                self._push_by_val[emp_val] = val_push_cache
        else:
            val_push_cache = {}
        vp_get = val_push_cache.get
        push_1_exact_fn = _impale_q_push_1_exact
        push_w_fn = _impale_q_push_w
        extract_items_fn = _impale_q_extract_items
        nxt: dict[int, float] = {}
        exp_pre = 0.0
        exp_base_phys = 0.0
        exp_capped_phys = 0.0
        exp_ext_w = 0.0
        exp_push_w = 0.0

        if full_hp:
            if return_combined_phys and use_nl_ar:
                for sk, prob in self.states.items():
                    code = code_by_raw[(sk >> slot_shift) & 7]
                    if code == 1:
                        exp_base_phys += prob * mit_e_pre
                        if track_leech:
                            exp_capped_phys += prob * cap_e_pre
                        qid = sk >> _META_BITS
                        if emp_val < q_full_tail[qid]:
                            if sk in nxt:
                                nxt[sk] += prob
                            else:
                                nxt[sk] = prob
                        else:
                            qid_sh = vp_get(qid)
                            if qid_sh is None:
                                is_ex = q_exact[qid]
                                if is_ex:
                                    q_new, new_w = push_1_exact_fn(q_tuples[qid], emp_val, max_st, q_weights[qid])
                                else:
                                    q_new, new_w = push_w_fn(q_tuples[qid], emp_val, 1.0, max_st, q_weights[qid])
                                qid_hit = q_to_id_get(q_new)
                                if qid_hit is None:
                                    qid_hit = len(q_tuples)
                                    q_to_id[q_new] = qid_hit
                                    q_tuples.append(q_new)
                                    q_weights.append(new_w)
                                    q_exact.append(is_ex)
                                    ext1_cache.append(None)
                                    if q_new and new_w >= max_st_m:
                                        q_full_tail.append((q_new[-1][0] + 1e-9) if is_ex else (q_new[-1][0] - 1e-9))
                                    else:
                                        q_full_tail.append(-1.0)
                                qid_sh = qid_hit << _META_BITS
                                val_push_cache[qid] = qid_sh
                            kh = qid_sh | (sk & _META_MASK)
                            if kh in nxt:
                                nxt[kh] += prob
                            else:
                                nxt[kh] = prob
                        exp_push_w += prob
                    elif code == 2:
                        exp_base_phys += prob * mit_u_pre
                        qid = sk >> _META_BITS
                        if not qid:
                            if track_leech:
                                exp_capped_phys += prob * cap_u_pre
                            if sk in nxt:
                                nxt[sk] += prob
                            else:
                                nxt[sk] = prob
                        else:
                            ext_res = ext1_cache[qid]
                            if ext_res is None:
                                q_new, pre_d, ew, ext_items = extract_items_fn(q_tuples[qid], 1.0)
                                qid_new = q_to_id_get(q_new)
                                if qid_new is None:
                                    qid_new = len(q_tuples)
                                    q_to_id[q_new] = qid_new
                                    q_tuples.append(q_new)
                                    is_ex = q_exact[qid]
                                    old_w = q_weights[qid]
                                    nw = (old_w - ew) if old_w >= 0.0 else -1.0
                                    q_weights.append(nw)
                                    q_exact.append(is_ex)
                                    ext1_cache.append(None)
                                    if q_new and nw >= max_st_m:
                                        q_full_tail.append((q_new[-1][0] + 1e-9) if is_ex else (q_new[-1][0] - 1e-9))
                                    else:
                                        q_full_tail.append(-1.0)
                                qid_new_sh = qid_new << _META_BITS
                                if len(ext_items) == 1:
                                    s0, w0 = ext_items[0]
                                    ext_res = (qid_new_sh, pre_d, ew, s0, w0, ext_items)
                                else:
                                    ext_res = (qid_new_sh, pre_d, ew, -1.0, 0.0, ext_items)
                                ext1_cache[qid] = ext_res
                            qid_sh, _, ew, s0, w0, ext_items = ext_res
                            kh = qid_sh | (sk & _META_MASK)
                            if kh in nxt:
                                nxt[kh] += prob
                            else:
                                nxt[kh] = prob
                            if s0 >= 0.0:
                                comb = h_unemp + s0
                                dr_c = ar / (ar + 10.0 * comb)
                                dr_c = min(dr_c, 0.75)
                                mit_c = comb * (1.0 - dr_c)
                                exp_pre += prob * w0 * (mit_c - mit_u_pre)
                                if track_leech:
                                    p_c_s = mit_c * out_scale
                                    t_c_s = p_c_s + np_u_hit
                                    c_c_s = p_c_s if t_c_s <= cap_leech else (cap_leech * (p_c_s / t_c_s))
                                    exp_capped_phys += prob * (w0 * c_c_s + (1.0 - w0) * cap_u_pre)
                            else:
                                delta_d = 0.0
                                cap_acc = 0.0
                                for s_i, w_i in ext_items:
                                    comb = h_unemp + s_i
                                    dr_c = ar / (ar + 10.0 * comb)
                                    dr_c = min(dr_c, 0.75)
                                    mit_c = comb * (1.0 - dr_c)
                                    delta_d += w_i * (mit_c - mit_u_pre)
                                    if track_leech:
                                        p_c_s = mit_c * out_scale
                                        t_c_s = p_c_s + np_u_hit
                                        cap_acc += w_i * (
                                            p_c_s if t_c_s <= cap_leech else (cap_leech * (p_c_s / t_c_s))
                                        )
                                exp_pre += prob * delta_d
                                if track_leech:
                                    exp_capped_phys += prob * (cap_acc + max(0.0, 1.0 - ew) * cap_u_pre)
                            exp_ext_w += prob * ew
                    elif code == 3:
                        exp_base_phys += prob * mit_e_pre
                        if track_leech:
                            exp_capped_phys += prob * cap_e_pre
                        nxt[sk] = prob
                    else:
                        nxt[sk] = prob
            else:
                for sk, prob in self.states.items():
                    code = code_by_raw[(sk >> slot_shift) & 7]
                    if code == 0:
                        nxt[sk] = prob
                    elif code == 3:
                        if return_combined_phys:
                            exp_base_phys += prob * mit_e_pre
                        if track_leech:
                            exp_capped_phys += prob * cap_e_pre
                        nxt[sk] = prob
                    elif code == 1:
                        if return_combined_phys:
                            exp_base_phys += prob * mit_e_pre
                        if track_leech:
                            exp_capped_phys += prob * cap_e_pre
                        qid = sk >> _META_BITS
                        if emp_val < q_full_tail[qid]:
                            if sk in nxt:
                                nxt[sk] += prob
                            else:
                                nxt[sk] = prob
                        else:
                            qid_sh = vp_get(qid)
                            if qid_sh is None:
                                is_ex = q_exact[qid]
                                if is_ex:
                                    q_new, new_w = push_1_exact_fn(q_tuples[qid], emp_val, max_st, q_weights[qid])
                                else:
                                    q_new, new_w = push_w_fn(q_tuples[qid], emp_val, 1.0, max_st, q_weights[qid])
                                qid_hit = q_to_id_get(q_new)
                                if qid_hit is None:
                                    qid_hit = len(q_tuples)
                                    q_to_id[q_new] = qid_hit
                                    q_tuples.append(q_new)
                                    q_weights.append(new_w)
                                    q_exact.append(is_ex)
                                    ext1_cache.append(None)
                                    if q_new and new_w >= max_st_m:
                                        q_full_tail.append((q_new[-1][0] + 1e-9) if is_ex else (q_new[-1][0] - 1e-9))
                                    else:
                                        q_full_tail.append(-1.0)
                                qid_sh = qid_hit << _META_BITS
                                val_push_cache[qid] = qid_sh
                            kh = qid_sh | (sk & _META_MASK)
                            if kh in nxt:
                                nxt[kh] += prob
                            else:
                                nxt[kh] = prob
                        exp_push_w += prob
                    else:
                        if return_combined_phys:
                            exp_base_phys += prob * mit_u_pre
                        qid = sk >> _META_BITS
                        if not qid:
                            if track_leech:
                                exp_capped_phys += prob * cap_u_pre
                            if sk in nxt:
                                nxt[sk] += prob
                            else:
                                nxt[sk] = prob
                        else:
                            ext_res = ext1_cache[qid]
                            if ext_res is None:
                                q_new, pre_d, ew, ext_items = extract_items_fn(q_tuples[qid], 1.0)
                                qid_new = q_to_id_get(q_new)
                                if qid_new is None:
                                    qid_new = len(q_tuples)
                                    q_to_id[q_new] = qid_new
                                    q_tuples.append(q_new)
                                    is_ex = q_exact[qid]
                                    old_w = q_weights[qid]
                                    nw = (old_w - ew) if old_w >= 0.0 else -1.0
                                    q_weights.append(nw)
                                    q_exact.append(is_ex)
                                    ext1_cache.append(None)
                                    if q_new and nw >= max_st_m:
                                        q_full_tail.append((q_new[-1][0] + 1e-9) if is_ex else (q_new[-1][0] - 1e-9))
                                    else:
                                        q_full_tail.append(-1.0)
                                qid_new_sh = qid_new << _META_BITS
                                if len(ext_items) == 1:
                                    s0, w0 = ext_items[0]
                                    ext_res = (qid_new_sh, pre_d, ew, s0, w0, ext_items)
                                else:
                                    ext_res = (qid_new_sh, pre_d, ew, -1.0, 0.0, ext_items)
                                ext1_cache[qid] = ext_res
                            qid_sh, pre_d, ew, s0, w0, ext_items = ext_res
                            kh = qid_sh | (sk & _META_MASK)
                            if kh in nxt:
                                nxt[kh] += prob
                            else:
                                nxt[kh] = prob
                            if use_nl_ar:
                                if s0 >= 0.0:
                                    comb = h_unemp + s0
                                    dr_c = ar / (ar + 10.0 * comb)
                                    dr_c = min(dr_c, 0.75)
                                    mit_c = comb * (1.0 - dr_c)
                                    exp_pre += prob * w0 * (mit_c - mit_u_pre)
                                    if track_leech:
                                        p_c_s = mit_c * out_scale
                                        t_c_s = p_c_s + np_u_hit
                                        c_c_s = p_c_s if t_c_s <= cap_leech else (cap_leech * (p_c_s / t_c_s))
                                        exp_capped_phys += prob * (w0 * c_c_s + (1.0 - w0) * cap_u_pre)
                                else:
                                    delta_d = 0.0
                                    cap_acc = 0.0
                                    for s_i, w_i in ext_items:
                                        comb = h_unemp + s_i
                                        dr_c = ar / (ar + 10.0 * comb)
                                        dr_c = min(dr_c, 0.75)
                                        mit_c = comb * (1.0 - dr_c)
                                        delta_d += w_i * (mit_c - mit_u_pre)
                                        if track_leech:
                                            p_c_s = mit_c * out_scale
                                            t_c_s = p_c_s + np_u_hit
                                            cap_acc += w_i * (
                                                p_c_s if t_c_s <= cap_leech else (cap_leech * (p_c_s / t_c_s))
                                            )
                                    exp_pre += prob * delta_d
                                    if track_leech:
                                        exp_capped_phys += prob * (cap_acc + max(0.0, 1.0 - ew) * cap_u_pre)
                            else:
                                exp_pre += prob * pre_d
                                if track_leech:
                                    if s0 >= 0.0:
                                        p_c_s = (h_unemp + s0) * out_scale
                                        t_c_s = p_c_s + np_u_hit
                                        c_c_s = p_c_s if t_c_s <= cap_leech else (cap_leech * (p_c_s / t_c_s))
                                        exp_capped_phys += prob * (w0 * c_c_s + (1.0 - w0) * cap_u_pre)
                                    else:
                                        cap_acc = 0.0
                                        for s_i, w_i in ext_items:
                                            p_c_s = (h_unemp + s_i) * out_scale
                                            t_c_s = p_c_s + np_u_hit
                                            cap_acc += w_i * (
                                                p_c_s if t_c_s <= cap_leech else (cap_leech * (p_c_s / t_c_s))
                                            )
                                        exp_capped_phys += prob * (cap_acc + max(0.0, 1.0 - ew) * cap_u_pre)
                            exp_ext_w += prob * ew
        else:
            for sk, prob in self.states.items():
                code = code_by_raw[(sk >> slot_shift) & 7]
                p_hit = prob * hp
                if code == 0:
                    if sk in nxt:
                        nxt[sk] += prob
                    else:
                        nxt[sk] = prob
                elif code == 3:
                    if return_combined_phys:
                        exp_base_phys += p_hit * mit_e_pre
                    if track_leech:
                        exp_capped_phys += p_hit * cap_e_pre
                    if sk in nxt:
                        nxt[sk] += prob
                    else:
                        nxt[sk] = prob
                elif code == 1:
                    if return_combined_phys:
                        exp_base_phys += p_hit * mit_e_pre
                    if track_leech:
                        exp_capped_phys += p_hit * cap_e_pre
                    qid = sk >> _META_BITS
                    if emp_val < q_full_tail[qid]:
                        if sk in nxt:
                            nxt[sk] += p_hit
                        else:
                            nxt[sk] = p_hit
                        nxt[sk] += prob * miss_hp
                    else:
                        qid_sh = vp_get(qid)
                        if qid_sh is None:
                            is_ex = q_exact[qid]
                            if is_ex:
                                q_new, new_w = push_1_exact_fn(q_tuples[qid], emp_val, max_st, q_weights[qid])
                            else:
                                q_new, new_w = push_w_fn(q_tuples[qid], emp_val, 1.0, max_st, q_weights[qid])
                            qid_hit = q_to_id_get(q_new)
                            if qid_hit is None:
                                qid_hit = len(q_tuples)
                                q_to_id[q_new] = qid_hit
                                q_tuples.append(q_new)
                                q_weights.append(new_w)
                                q_exact.append(is_ex)
                                ext1_cache.append(None)
                                if q_new and new_w >= max_st_m:
                                    q_full_tail.append((q_new[-1][0] + 1e-9) if is_ex else (q_new[-1][0] - 1e-9))
                                else:
                                    q_full_tail.append(-1.0)
                            qid_sh = qid_hit << _META_BITS
                            val_push_cache[qid] = qid_sh
                        kh = qid_sh | (sk & _META_MASK)
                        if kh in nxt:
                            nxt[kh] += p_hit
                        else:
                            nxt[kh] = p_hit
                        if sk in nxt:
                            nxt[sk] += prob * miss_hp
                        else:
                            nxt[sk] = prob * miss_hp
                    exp_push_w += p_hit
                else:
                    if return_combined_phys:
                        exp_base_phys += p_hit * mit_u_pre
                    qid = sk >> _META_BITS
                    if not qid:
                        if track_leech:
                            exp_capped_phys += p_hit * cap_u_pre
                        if sk in nxt:
                            nxt[sk] += prob
                        else:
                            nxt[sk] = prob
                    else:
                        ext_res = ext1_cache[qid]
                        if ext_res is None:
                            q_new, pre_d, ew, ext_items = extract_items_fn(q_tuples[qid], 1.0)
                            qid_new = q_to_id_get(q_new)
                            if qid_new is None:
                                qid_new = len(q_tuples)
                                q_to_id[q_new] = qid_new
                                q_tuples.append(q_new)
                                is_ex = q_exact[qid]
                                old_w = q_weights[qid]
                                nw = (old_w - ew) if old_w >= 0.0 else -1.0
                                q_weights.append(nw)
                                q_exact.append(is_ex)
                                ext1_cache.append(None)
                                if q_new and nw >= max_st_m:
                                    q_full_tail.append((q_new[-1][0] + 1e-9) if is_ex else (q_new[-1][0] - 1e-9))
                                else:
                                    q_full_tail.append(-1.0)
                            qid_new_sh = qid_new << _META_BITS
                            if len(ext_items) == 1:
                                s0, w0 = ext_items[0]
                                ext_res = (qid_new_sh, pre_d, ew, s0, w0, ext_items)
                            else:
                                ext_res = (qid_new_sh, pre_d, ew, -1.0, 0.0, ext_items)
                            ext1_cache[qid] = ext_res
                        qid_sh, pre_d, ew, s0, w0, ext_items = ext_res
                        kh = qid_sh | (sk & _META_MASK)
                        if kh in nxt:
                            nxt[kh] += p_hit
                        else:
                            nxt[kh] = p_hit
                        if sk in nxt:
                            nxt[sk] += prob * miss_hp
                        else:
                            nxt[sk] = prob * miss_hp
                        if use_nl_ar:
                            if s0 >= 0.0:
                                comb = h_unemp + s0
                                dr_c = ar / (ar + 10.0 * comb)
                                dr_c = min(dr_c, 0.75)
                                mit_c = comb * (1.0 - dr_c)
                                exp_pre += p_hit * w0 * (mit_c - mit_u_pre)
                                if track_leech:
                                    p_c_s = mit_c * out_scale
                                    t_c_s = p_c_s + np_u_hit
                                    c_c_s = p_c_s if t_c_s <= cap_leech else (cap_leech * (p_c_s / t_c_s))
                                    exp_capped_phys += p_hit * (w0 * c_c_s + (1.0 - w0) * cap_u_pre)
                            else:
                                delta_d = 0.0
                                cap_acc = 0.0
                                for s_i, w_i in ext_items:
                                    comb = h_unemp + s_i
                                    dr_c = ar / (ar + 10.0 * comb)
                                    dr_c = min(dr_c, 0.75)
                                    mit_c = comb * (1.0 - dr_c)
                                    delta_d += w_i * (mit_c - mit_u_pre)
                                    if track_leech:
                                        p_c_s = mit_c * out_scale
                                        t_c_s = p_c_s + np_u_hit
                                        cap_acc += w_i * (
                                            p_c_s if t_c_s <= cap_leech else (cap_leech * (p_c_s / t_c_s))
                                        )
                                exp_pre += p_hit * delta_d
                                if track_leech:
                                    exp_capped_phys += p_hit * (cap_acc + max(0.0, 1.0 - ew) * cap_u_pre)
                        else:
                            exp_pre += p_hit * pre_d
                            if track_leech:
                                if s0 >= 0.0:
                                    p_c_s = (h_unemp + s0) * out_scale
                                    t_c_s = p_c_s + np_u_hit
                                    c_c_s = p_c_s if t_c_s <= cap_leech else (cap_leech * (p_c_s / t_c_s))
                                    exp_capped_phys += p_hit * (w0 * c_c_s + (1.0 - w0) * cap_u_pre)
                                else:
                                    cap_acc = 0.0
                                    for s_i, w_i in ext_items:
                                        p_c_s = (h_unemp + s_i) * out_scale
                                        t_c_s = p_c_s + np_u_hit
                                        cap_acc += w_i * (
                                            p_c_s if t_c_s <= cap_leech else (cap_leech * (p_c_s / t_c_s))
                                        )
                                    exp_capped_phys += p_hit * (cap_acc + max(0.0, 1.0 - ew) * cap_u_pre)
                        exp_ext_w += p_hit * ew
        n_nxt = len(nxt)
        if self.max_states > 0 and n_nxt > self.max_states:
            self._prune_and_store(nxt)
        else:
            self.states = nxt
            self.max_state_count = max(self.max_state_count, n_nxt)
        if exp_push_w > 1e-12:
            self.stored_total += exp_push_w
            if self.peak_stacks < max_st_m:
                tw = self.total_weight()
                self.peak_stacks = max(self.peak_stacks, tw)
        if exp_ext_w > 1e-12:
            self.extracted_total += exp_ext_w
        self.last_capped_phys = exp_capped_phys
        imp_delta_out = exp_pre * out_scale
        if return_combined_phys:
            return (exp_base_phys + exp_pre) * out_scale, imp_delta_out
        return imp_delta_out


_ACCEL_SRC = Path(__file__).resolve().with_name("_impale_stream_accel.cpp")
_ACCEL_LIB: ctypes.CDLL | None = None
_ACCEL_TRIED = False
_ACCEL_LOCK = threading.Lock()
_USE_COMPENSATED_SUM = sum([1.0, 1e-16, 1e-16]) != 1.0

_EVENT_KIND_MAP: dict[str, int] = {
    "cost_icry": 1,
    "cost_icry_echo": 1,
    "cost_wc": 2,
    "cost_sb": 3,
    "cost_bb": 4,
    "wc_strike": 5,
    "wc_sand_emp": 6,
    "wc_sand_un": 7,
    "cyc_hit": 8,
    "cyc_wave": 9,
    "bc_hit": 10,
    "ss_hit": 11,
    "ss_disk": 12,
    "bb_hit": 13,
    "bb_expl": 14,
    "sb_hit": 15,
    "eng_hit": 16,
}

_HIT_TRIPLE_KEYS: tuple[str, ...] = (
    "wc_st_e",
    "wc_st_u",
    "wc_sn_e",
    "wc_sn_u",
    "cyc_e",
    "cyc_u",
    "cyc_e_el",
    "cyc_u_el",
    "cyc_e_oh",
    "cyc_u_oh",
    "cyc_e_el_oh",
    "cyc_u_el_oh",
    "bc_u",
    "bw_e",
    "bw_u",
    "bw_e_el",
    "bw_u_el",
    "ss_e",
    "ss_u",
    "ssd_e",
    "ssd_u",
    "bbs_e",
    "bbs_u",
    "bbe_e",
    "bbe_u",
    "sb_e",
    "sb_u",
    "eng_s_u",
    "eng_e_u",
)
_HK_COUNT = len(_HIT_TRIPLE_KEYS)
_PHASE_MODE_MAP: dict[str, int] = {"high": 0, "low": 1, "causal_ttk": 2}
_C_DP = ctypes.POINTER(ctypes.c_double)
_C_I32P = ctypes.POINTER(ctypes.c_int32)
_C_U8P = ctypes.POINTER(ctypes.c_uint8)
_HIT_TBL_ARRAY = ctypes.c_double * (4 * _HK_COUNT * 3)
_CF_TBL_ARRAY = ctypes.c_double * _HK_COUNT


class _EventPassInput(ctypes.Structure):
    _fields_ = [
        ("n_ev", ctypes.c_int32),
        ("n_cyc", ctypes.c_int32),
        ("n_bc_wins", ctypes.c_int32),
        ("phase_mode", ctypes.c_int32),
        ("track_leech_pass", ctypes.c_int32),
        ("disable_ele_shock", ctypes.c_int32),
        ("any_impale_active", ctypes.c_int32),
        ("eff_malice_impale", ctypes.c_int32),
        ("wc_has_impale", ctypes.c_int32),
        ("sb_has_impale", ctypes.c_int32),
        ("use_imp_cache", ctypes.c_int32),
        ("rec_imp_cache", ctypes.c_int32),
        ("has_cached_leech_f", ctypes.c_int32),
        ("use_imp_s_cache", ctypes.c_int32),
        ("rec_imp_s_cache", ctypes.c_int32),
        ("cold_leech_enabled", ctypes.c_int32),
        ("has_mixed_dw_ll", ctypes.c_int32),
        ("has_mixed_dw_ml", ctypes.c_int32),
        ("is_dw", ctypes.c_int32),
        ("has_bereks_grip", ctypes.c_int32),
        ("is_sand_wc_blood_cyc", ctypes.c_int32),
        ("enemy_fully_broken_armour", ctypes.c_int32),
        ("use_ws1_ruin", ctypes.c_int32),
        ("has_timed_inc", ctypes.c_int32),
        ("wc_has_combo_finisher", ctypes.c_int32),
        ("wc_has_culmination", ctypes.c_int32),
        ("cyc_has_mom", ctypes.c_int32),
        ("cyc_has_burg", ctypes.c_int32),
        ("can_bleed_phys", ctypes.c_int32),
        ("bleed_crimson_assault", ctypes.c_int32),
        ("max_emp_charges", ctypes.c_int32),
        ("hi_hb_diff", ctypes.c_int32),
        ("hi_h0s_diff", ctypes.c_int32),
        ("hi_hbs_diff", ctypes.c_int32),
        ("lo_hb_diff", ctypes.c_int32),
        ("lo_h0s_diff", ctypes.c_int32),
        ("lo_hbs_diff", ctypes.c_int32),
        ("releases_cap", ctypes.c_int32),
        ("tot_sched_t", ctypes.c_double),
        ("boss_eff_hp", ctypes.c_double),
        ("low_life_dmg_threshold", ctypes.c_double),
        ("eff_boss_armour", ctypes.c_double),
        ("broken_phys_m", ctypes.c_double),
        ("leech_cap_v", ctypes.c_double),
        ("alt_ll_ratio_life", ctypes.c_double),
        ("alt_ll_ratio_mana", ctypes.c_double),
        ("mh_ll_ratio", ctypes.c_double),
        ("mh_ml_ratio", ctypes.c_double),
        ("oh_ll_ratio", ctypes.c_double),
        ("oh_ml_ratio", ctypes.c_double),
        ("mark_cond_inc_frac", ctypes.c_double),
        ("mark_cond_inc_frac_ll", ctypes.c_double),
        ("mark_cond_inc_frac_ws1", ctypes.c_double),
        ("mark_cond_inc_frac_ws1_ll", ctypes.c_double),
        ("hit_chance", ctypes.c_double),
        ("hit_chance_ws1", ctypes.c_double),
        ("t_2m", ctypes.c_double),
        ("bleed_dur_s", ctypes.c_double),
        ("bleed_base_mag_mult", ctypes.c_double),
        ("bleed_aggravate_chance", ctypes.c_double),
        ("bleed_chance_frac_ws1", ctypes.c_double),
        ("bleed_chance_frac_ws2", ctypes.c_double),
        ("bb_20q_bleed_more", ctypes.c_double),
        ("init_imp_dmg_f", ctypes.c_double),
        ("init_imp_dmg_s", ctypes.c_double),
        ("imp_f", ctypes.c_void_p),
        ("imp_s", ctypes.c_void_p),
        ("ev_t", _C_DP),
        ("ev_k", _C_I32P),
        ("ev_v", _C_DP),
        ("ev_ws1", _C_U8P),
        ("ev_ci", _C_I32P),
        ("ev_buff_mults", _C_DP),
        ("ev_hc_mults", _C_DP),
        ("ev_mark_cons", _C_DP),
        ("ev_emp_probs", _C_DP),
        ("ev_bleed_probs", _C_DP),
        ("ev_ow_probs", _C_DP),
        ("ev_timed_inc", _C_DP),
        ("ev_is_last_cid", _C_U8P),
        ("cyc_p_blood", _C_DP),
        ("cyc_p_sand", _C_DP),
        ("cyc_combo_ready", _C_U8P),
        ("cyc_combo_stacks", _C_I32P),
        ("cyc_wc_burgeon_m", _C_DP),
        ("cyc_wc_rf2_m", _C_DP),
        ("cyc_wc_swing_t", _C_DP),
        ("cyc_t_cyc_start", _C_DP),
        ("cyc_cyc_ac_boosted", _C_U8P),
        ("cyc_cyc_rf2_m", _C_DP),
        ("bc_ws", _C_DP),
        ("bc_we", _C_DP),
        ("hits_hi", _C_DP),
        ("hits_lo", _C_DP),
        ("cf_hi", _C_DP),
        ("cf_lo", _C_DP),
        ("cached_phys_f", _C_DP),
        ("cached_leech_f", _C_DP),
        ("cached_phys_s", _C_DP),
        ("ev_leech_phys", _C_DP),
        ("ev_leech_life", _C_DP),
        ("ev_leech_mana", _C_DP),
        ("rel_t", _C_DP),
        ("rel_swing", _C_DP),
        ("rel_dmg", _C_DP),
        ("use_attrition", ctypes.c_int32),
        ("attr_max_pct", ctypes.c_double),
        ("attr_cull_s", ctypes.c_double),
        ("ev_bc_probs", _C_DP),
        ("bc_delta_hi", _C_DP),
        ("bc_delta_lo", _C_DP),
        ("ev_parried_mults", _C_DP),
    ]


class _EventPassOutput(ctypes.Structure):
    _fields_ = [
        ("imp_dmg_f", ctypes.c_double),
        ("imp_dmg_s", ctypes.c_double),
        ("cum_d", ctypes.c_double),
        ("cum_ds", ctypes.c_double),
        ("tail_d", ctypes.c_double),
        ("tail_ds", ctypes.c_double),
        ("tail_hit_base", ctypes.c_double),
        ("tail_hit_base_s", ctypes.c_double),
        ("tail_bleed_d", ctypes.c_double),
        ("ttk_v", ctypes.c_double),
        ("wc_tot", ctypes.c_double),
        ("sec_tot", ctypes.c_double),
        ("sb_tot", ctypes.c_double),
        ("bleed_dps", ctypes.c_double),
        ("imp_f_prob_sum", ctypes.c_double),
        ("shock_ev_hit_cnt", ctypes.c_int32),
        ("shock_ev_tot_cnt", ctypes.c_int32),
        ("cyc_el_hits_pass", ctypes.c_int32),
        ("cyc_tot_hits_pass", ctypes.c_int32),
        ("n_releases", ctypes.c_int32),
    ]


class PackedEventStream:
    """Reusable flat ctypes buffers for a MAA event stream across `_run_event_pass` calls."""

    __slots__ = (
        "bc_we",
        "bc_ws",
        "cyc_combo_ready",
        "cyc_combo_stacks",
        "cyc_cyc_ac_boosted",
        "cyc_cyc_rf2_m",
        "cyc_p_blood",
        "cyc_p_sand",
        "cyc_t_cyc_start",
        "cyc_wc_burgeon_m",
        "cyc_wc_rf2_m",
        "cyc_wc_swing_t",
        "ev_bc_probs",
        "ev_bleed_probs",
        "ev_buff_mults",
        "ev_ci",
        "ev_emp_probs",
        "ev_hc_mults",
        "ev_is_last_cid",
        "ev_k",
        "ev_mark_cons",
        "ev_ow_probs",
        "ev_parried_mults",
        "ev_t",
        "ev_timed_inc",
        "ev_v",
        "ev_ws1",
        "n_bc_wins",
        "n_cyc",
        "n_ev",
        "out_ll",
        "out_lm",
        "out_lp",
        "rel_cap",
        "rel_dmg",
        "rel_swing",
        "rel_t",
    )

    def __init__(
        self,
        all_events: list[tuple[float, str, float, bool, int]],
        cycle_records: list[dict],
        ev_buff_mults: list[float],
        ev_hc_mults: list[float],
        ev_mark_cons: list[float],
        ev_emp_probs: list[float],
        ev_cast_ids: list[int],
        last_idx_for_cid: dict[int, int],
        ev_bleed_probs: list[float],
        ev_ow_probs: list[float],
        ev_timed_inc: list[float],
        bc_ground_windows: tuple[tuple[float, float], ...] | list[tuple[float, float]],
        ev_bc_probs: list[float] | None = None,
        ev_parried_mults: list[float] | None = None,
    ) -> None:
        n_ev = len(all_events)
        for name, seq in (
            ("ev_buff_mults", ev_buff_mults),
            ("ev_hc_mults", ev_hc_mults),
            ("ev_mark_cons", ev_mark_cons),
            ("ev_emp_probs", ev_emp_probs),
            ("ev_cast_ids", ev_cast_ids),
            ("ev_bleed_probs", ev_bleed_probs),
            ("ev_ow_probs", ev_ow_probs),
            ("ev_timed_inc", ev_timed_inc),
        ):
            if len(seq) != n_ev:
                raise ValueError(f"{name} length ({len(seq)}) must match all_events length ({n_ev})")
        n_cyc = len(cycle_records)
        n_bc = len(bc_ground_windows)
        self.n_ev = n_ev
        self.n_cyc = n_cyc
        self.n_bc_wins = n_bc

        d_ev = ctypes.c_double * n_ev
        i_ev = ctypes.c_int32 * n_ev
        u_ev = ctypes.c_uint8 * n_ev
        kmap = _EVENT_KIND_MAP
        ev_k_list = [kmap.get(e[1], 0) for e in all_events]
        n_wc = ev_k_list.count(5)

        self.ev_t = d_ev(*(e[0] for e in all_events))
        self.ev_k = i_ev(*ev_k_list)
        self.ev_v = d_ev(*(e[2] for e in all_events))
        self.ev_ws1 = u_ev(*(1 if e[3] else 0 for e in all_events))
        self.ev_ci = i_ev(*(e[4] for e in all_events))
        self.ev_buff_mults = d_ev(*ev_buff_mults)
        self.ev_hc_mults = d_ev(*ev_hc_mults)
        self.ev_mark_cons = d_ev(*ev_mark_cons)
        self.ev_emp_probs = d_ev(*ev_emp_probs)
        self.ev_bleed_probs = d_ev(*ev_bleed_probs)
        self.ev_ow_probs = d_ev(*ev_ow_probs)
        self.ev_timed_inc = d_ev(*ev_timed_inc)
        self.ev_bc_probs = d_ev(*ev_bc_probs) if (ev_bc_probs is not None and len(ev_bc_probs) == n_ev) else None
        self.ev_parried_mults = (
            d_ev(*ev_parried_mults) if (ev_parried_mults is not None and len(ev_parried_mults) == n_ev) else None
        )
        self.ev_is_last_cid = u_ev(
            *(1 if (cid >= 0 and last_idx_for_cid.get(cid) == idx) else 0 for idx, cid in enumerate(ev_cast_ids))
        )

        d_c = ctypes.c_double * n_cyc
        i_c = ctypes.c_int32 * n_cyc
        u_c = ctypes.c_uint8 * n_cyc
        self.cyc_p_blood = d_c(*(float(cr.get("p_blood", 0.0)) for cr in cycle_records))
        self.cyc_p_sand = d_c(*(float(cr.get("p_sand", 0.0)) for cr in cycle_records))
        self.cyc_combo_ready = u_c(*(1 if cr.get("combo_ready") else 0 for cr in cycle_records))
        self.cyc_combo_stacks = i_c(*(int(cr.get("combo_stacks", 0)) for cr in cycle_records))
        self.cyc_wc_burgeon_m = d_c(*(float(cr.get("wc_burgeon_m", 1.0)) for cr in cycle_records))
        self.cyc_wc_rf2_m = d_c(*(float(cr.get("wc_rf2_m", 1.0)) for cr in cycle_records))
        self.cyc_wc_swing_t = d_c(*(float(cr.get("wc_swing_t", 0.0)) for cr in cycle_records))
        self.cyc_t_cyc_start = d_c(*(float(cr.get("t_cyc_start", 0.0)) for cr in cycle_records))
        self.cyc_cyc_ac_boosted = u_c(*(1 if cr.get("cyc_ac_boosted") else 0 for cr in cycle_records))
        self.cyc_cyc_rf2_m = d_c(*(float(cr.get("cyc_rf2_m", 1.0)) for cr in cycle_records))

        d_b = ctypes.c_double * n_bc
        self.bc_ws = d_b(*(float(w[0]) for w in bc_ground_windows))
        self.bc_we = d_b(*(float(w[1]) for w in bc_ground_windows))

        self.rel_cap = max(1, n_wc)
        d_r = ctypes.c_double * self.rel_cap
        self.rel_t = d_r()
        self.rel_swing = d_r()
        self.rel_dmg = d_r()

        self.out_lp = d_ev()
        self.out_ll = d_ev()
        self.out_lm = d_ev()


def _pack_hit_quad(h0: dict, hb: dict, h0_s: dict, hb_s: dict):
    arr = _HIT_TBL_ARRAY()
    tables = (h0, hb, h0_s, hb_s)
    stride = _HK_COUNT * 3
    for ti, tbl in enumerate(tables):
        base = ti * stride
        if ti == 1 and hb is h0:
            continue
        if ti == 2 and h0_s is h0:
            continue
        if ti == 3 and (h0_s is h0 or hb_s is h0_s):
            continue
        for ki, key in enumerate(_HIT_TRIPLE_KEYS):
            val = tbl.get(key)
            if val is not None:
                off = base + ki * 3
                arr[off] = val[0]
                arr[off + 1] = val[1]
                arr[off + 2] = val[2]
    cf_arr = _CF_TBL_ARRAY(*(-1.0,) * _HK_COUNT)
    cf_dict = h0.get("_cf")
    if cf_dict:
        for ki, key in enumerate(_HIT_TRIPLE_KEYS):
            cv = cf_dict.get(key)
            if cv is not None:
                cf_arr[ki] = float(cv)
    if h0.get("_bc_delta") is not None:
        bc_arr = (ctypes.c_double * (4 * _HK_COUNT))()
        for ti, tbl in enumerate(tables):
            if ti == 1 and hb is h0:
                continue
            if ti == 2 and h0_s is h0:
                continue
            if ti == 3 and (h0_s is h0 or hb_s is h0_s):
                continue
            bd_d = tbl.get("_bc_delta") or {}
            base_bc = ti * _HK_COUNT
            for ki, key in enumerate(_HIT_TRIPLE_KEYS):
                bv = bd_d.get(key)
                if bv is not None:
                    bc_arr[base_bc + ki] = float(bv)
        return arr, cf_arr, bc_arr
    return arr, cf_arr


def _warn_accel_fallback(reason: str) -> None:
    warnings.warn(
        f"JointTirelessImpaleTracker falling back to Python implementation ({reason}).",
        RuntimeWarning,
        stacklevel=3,
    )


def _load_impale_accel() -> ctypes.CDLL | None:
    """Compile (once, cached) and load the C++17 accelerator when g++ is available."""
    global _ACCEL_LIB, _ACCEL_TRIED
    if _ACCEL_TRIED:
        return _ACCEL_LIB
    with _ACCEL_LOCK:
        if _ACCEL_TRIED:
            return _ACCEL_LIB
        try:
            if os.environ.get("SEBBUILD_NO_IMPALE_ACCEL", "").strip() in ("1", "true", "yes"):
                return None
            gxx = shutil.which("g++")
            if not gxx:
                _warn_accel_fallback("g++ not found on PATH")
                return None
            if not _ACCEL_SRC.is_file():
                _warn_accel_fallback(f"missing source {_ACCEL_SRC}")
                return None
            try:
                from sebbuild_poe2.search.cache import default_scratch_dir

                target_dir = default_scratch_dir() / "cache" / "bin"
                target_dir.mkdir(parents=True, exist_ok=True)
                compile_flags = ["-O3", "-std=c++17", "-shared", "-fPIC", "-ffp-contract=off"]
                digest = hashlib.sha256(_ACCEL_SRC.read_bytes() + " ".join(compile_flags).encode()).hexdigest()[:12]
                so_path = target_dir / f"impale_stream_accel_{digest}.so"
                if not so_path.is_file():
                    lock_path = target_dir / f".impale_stream_accel_{digest}.lock"
                    import fcntl

                    with lock_path.open("w") as _lf:
                        fcntl.flock(_lf.fileno(), fcntl.LOCK_EX)
                        if not so_path.is_file():
                            tmp_so = target_dir / f".tmp_isa_{digest}_{os.getpid()}_{random.randint(0, 1_000_000)}.so"
                            env = dict(os.environ, TMPDIR=str(target_dir))
                            try:
                                subprocess.run(
                                    [gxx, *compile_flags, "-o", str(tmp_so), str(_ACCEL_SRC)],
                                    check=True,
                                    capture_output=True,
                                    text=True,
                                    env=env,
                                )
                                os.replace(tmp_so, so_path)
                            except subprocess.CalledProcessError as exc:
                                tmp_so.unlink(missing_ok=True)
                                if not so_path.is_file():
                                    stderr_lines = (exc.stderr or "").strip().splitlines()
                                    stderr_tail = stderr_lines[-1] if stderr_lines else f"exit {exc.returncode}"
                                    _warn_accel_fallback(f"g++ compile failed: {stderr_tail}")
                                    return None
                            except (OSError, subprocess.SubprocessError) as exc:
                                tmp_so.unlink(missing_ok=True)
                                if not so_path.is_file():
                                    _warn_accel_fallback(f"g++ invocation failed: {exc}")
                                    return None
                lib = ctypes.CDLL(str(so_path))
                c_d = ctypes.c_double
                c_i = ctypes.c_int
                c_vp = ctypes.c_void_p
                c_dp = ctypes.POINTER(c_d)
                c_ip = ctypes.POINTER(c_i)
                c_u64p = ctypes.POINTER(ctypes.c_uint64)

                lib.impale_tracker_new.argtypes = [c_d, c_i, c_d, c_d, c_i, c_d, c_d, c_i, c_vp]
                lib.impale_tracker_new.restype = c_vp
                lib.impale_tracker_free.argtypes = [c_vp]
                lib.impale_tracker_free.restype = None
                lib.impale_tracker_reset_charges.argtypes = [c_vp, c_i]
                lib.impale_tracker_reset_charges.restype = None
                lib.impale_tracker_clear_stance.argtypes = [c_vp, c_i]
                lib.impale_tracker_clear_stance.restype = None
                lib.impale_tracker_start_cast.argtypes = [c_vp, c_i, c_d, c_d, c_i, c_i, c_i]
                lib.impale_tracker_start_cast.restype = c_d
                lib.impale_tracker_finish_cast.argtypes = [c_vp, c_i, c_i]
                lib.impale_tracker_finish_cast.restype = None
                lib.impale_tracker_process_hit.argtypes = [
                    c_vp,
                    c_i,
                    c_d,
                    c_d,
                    c_i,
                    c_i,
                    c_i,
                    c_i,
                    c_d,
                    c_i,
                    c_d,
                    c_d,
                    c_i,
                    c_i,
                    c_d,
                    c_d,
                    c_d,
                    c_d,
                    c_dp,
                    c_dp,
                    c_dp,
                ]
                lib.impale_tracker_process_hit.restype = None
                lib.impale_tracker_total_weight.argtypes = [c_vp]
                lib.impale_tracker_total_weight.restype = c_d
                lib.impale_tracker_charge_dist.argtypes = [c_vp, c_dp, c_i]
                lib.impale_tracker_charge_dist.restype = None
                lib.impale_tracker_get_stats.argtypes = [c_vp, c_dp, c_dp, c_dp, c_ip, c_dp, c_ip, c_dp]
                lib.impale_tracker_get_stats.restype = None
                lib.impale_tracker_state_count.argtypes = [c_vp]
                lib.impale_tracker_state_count.restype = c_i
                lib.impale_tracker_get_states.argtypes = [c_vp, c_u64p, c_dp, c_i]
                lib.impale_tracker_get_states.restype = None
                lib.impale_run_event_pass.argtypes = [ctypes.POINTER(_EventPassInput), ctypes.POINTER(_EventPassOutput)]
                lib.impale_run_event_pass.restype = None
                _ACCEL_LIB = lib
            except (OSError, AttributeError, ImportError, subprocess.SubprocessError) as exc:
                _warn_accel_fallback(f"load failed: {exc}")
                _ACCEL_LIB = None
            return _ACCEL_LIB
        finally:
            _ACCEL_TRIED = True


class _CppJointTirelessImpaleTracker:
    """ctypes wrapper over `_impale_stream_accel.cpp` matching `_PyJointTirelessImpaleTracker`."""

    SLOT_WC = 0
    SLOT_BB = 1
    SLOT_CYC = 2
    SLOT_SS = 3
    SLOT_SB = 4

    STANCE_BLOOD = 0
    STANCE_SAND_EVEN = 1
    STANCE_SAND_ODD = 2

    def __init__(
        self,
        p_mit_imp: float,
        max_emp_charges: int = 2,
        p_tireless_keep: float = 0.0,
        max_stacks: float = 20.0,
        max_states: int = 0,
        impale_magnitude_pct: float = 0.0,
        fba_phys_taken_inc: float = M.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC,
        _shared_pool: _CppJointTirelessImpaleTracker | None = None,
    ) -> None:
        self.p_mit_imp = max(1e-6, float(p_mit_imp))
        self.max_emp_charges = int(max_emp_charges)
        if not (0 <= self.max_emp_charges < 256):
            raise ValueError(f"max_emp_charges out of range 0..255: {self.max_emp_charges}")
        self.p_tireless_keep = max(0.0, min(1.0, float(p_tireless_keep)))
        self.max_stacks = float(max_stacks)
        self.max_states = int(max_states)
        self.impale_store_frac = 0.30 * max(0.0, 1.0 + float(impale_magnitude_pct) / 100.0)
        self.fba_phys_taken_inc = float(fba_phys_taken_inc)
        self.last_capped_phys = 0.0
        lib = _ACCEL_LIB if _ACCEL_TRIED else _load_impale_accel()
        assert lib is not None
        self._lib = lib
        self._free_fn = lib.impale_tracker_free
        self._proc_fn = lib.impale_tracker_process_hit
        self._start_fn = lib.impale_tracker_start_cast
        self._fin_fn = lib.impale_tracker_finish_cast
        self._v1 = ctypes.c_double(0.0)
        self._v2 = ctypes.c_double(0.0)
        self._lc = ctypes.c_double(0.0)
        self._v1_p = ctypes.byref(self._v1)
        self._v2_p = ctypes.byref(self._v2)
        self._lc_p = ctypes.byref(self._lc)
        shared_ptr = _shared_pool._ptr if isinstance(_shared_pool, _CppJointTirelessImpaleTracker) else None
        self._ptr = lib.impale_tracker_new(
            self.p_mit_imp,
            self.max_emp_charges,
            self.p_tireless_keep,
            self.max_stacks,
            self.max_states,
            self.impale_store_frac,
            self.fba_phys_taken_inc,
            1 if _USE_COMPENSATED_SUM else 0,
            shared_ptr,
        )

    def __copy__(self) -> _CppJointTirelessImpaleTracker:
        # Both wrappers would own (and free) the same native pointer.
        raise TypeError("_CppJointTirelessImpaleTracker owns a native handle and cannot be copied")

    def __deepcopy__(self, memo: dict) -> _CppJointTirelessImpaleTracker:
        raise TypeError("_CppJointTirelessImpaleTracker owns a native handle and cannot be copied")

    def __reduce__(self):  # pickling would also duplicate the native handle
        raise TypeError("_CppJointTirelessImpaleTracker owns a native handle and cannot be pickled")

    def __del__(self) -> None:
        ptr = getattr(self, "_ptr", None)
        if ptr:
            self._ptr = None
            try:
                self._free_fn(ptr)
            except (OSError, TypeError, AttributeError):
                return

    def _stats(self) -> tuple[float, float, float, int, float, int, float]:
        s = ctypes.c_double()
        e = ctypes.c_double()
        p = ctypes.c_double()
        ms = ctypes.c_int()
        tm = ctypes.c_double()
        ts = ctypes.c_int()
        lc = ctypes.c_double()
        self._lib.impale_tracker_get_stats(
            self._ptr,
            ctypes.byref(s),
            ctypes.byref(e),
            ctypes.byref(p),
            ctypes.byref(ms),
            ctypes.byref(tm),
            ctypes.byref(ts),
            ctypes.byref(lc),
        )
        return s.value, e.value, p.value, ms.value, tm.value, ts.value, lc.value

    @property
    def stored_total(self) -> float:
        return self._stats()[0]

    @property
    def extracted_total(self) -> float:
        return self._stats()[1]

    @property
    def peak_stacks(self) -> float:
        return self._stats()[2]

    @property
    def max_state_count(self) -> int:
        return self._stats()[3]

    @property
    def tail_merged_mass_max_step(self) -> float:
        return self._stats()[4]

    @property
    def tail_merge_steps(self) -> int:
        return self._stats()[5]

    @property
    def tail_merged_mass(self) -> float:
        return self._stats()[4]

    @property
    def states(self) -> dict[int, float]:
        n = self._lib.impale_tracker_state_count(self._ptr)
        if n <= 0:
            return {}
        ks = (ctypes.c_uint64 * n)()
        ps = (ctypes.c_double * n)()
        self._lib.impale_tracker_get_states(self._ptr, ks, ps, n)
        return {int(ks[i]): float(ps[i]) for i in range(n)}

    def total_weight(self) -> float:
        return float(self._lib.impale_tracker_total_weight(self._ptr))

    def charge_dist(self) -> list[float]:
        n = self.max_emp_charges + 1
        buf = (ctypes.c_double * n)()
        self._lib.impale_tracker_charge_dist(self._ptr, buf, n)
        return [float(buf[i]) for i in range(n)]

    def reset_charges(self, charges: int | None = None) -> None:
        target_c = self.max_emp_charges if charges is None else int(charges)
        if not (0 <= target_c <= self.max_emp_charges):
            raise ValueError(f"charges out of range 0..{self.max_emp_charges}: {target_c}")
        self._lib.impale_tracker_reset_charges(self._ptr, target_c)

    def clear_stance(self, stance_ch: int) -> None:
        if not (0 <= stance_ch < 3):
            raise IndexError(f"stance channel out of range 0..2: {stance_ch}")
        self._lib.impale_tracker_clear_stance(self._ptr, stance_ch)

    def start_cast(
        self,
        slot: int,
        p_used: float = 1.0,
        p_secondary: float = 1.0,
        *,
        record_stance: int | None = None,
        record_secondary_stance: int | None = None,
        inherit_secondary_stance: int | None = None,
    ) -> float:
        if not (0 <= slot < 5):
            raise IndexError(f"slot out of range 0..4: {slot}")
        if record_stance is not None and not (0 <= record_stance < 3):
            raise IndexError(f"record_stance out of range 0..2: {record_stance}")
        if record_secondary_stance is not None and not (0 <= record_secondary_stance < 3):
            raise IndexError(f"record_secondary_stance out of range 0..2: {record_secondary_stance}")
        if inherit_secondary_stance is not None and not (0 <= inherit_secondary_stance < 3):
            raise IndexError(f"inherit_secondary_stance out of range 0..2: {inherit_secondary_stance}")
        pu = max(0.0, min(1.0, float(p_used)))
        ps = max(0.0, min(1.0, float(p_secondary)))
        return float(
            self._start_fn(
                self._ptr,
                slot,
                pu,
                ps,
                -1 if record_stance is None else int(record_stance),
                -1 if record_secondary_stance is None else int(record_secondary_stance),
                -1 if inherit_secondary_stance is None else int(inherit_secondary_stance),
            )
        )

    def finish_cast(self, slot: int, *, clear_stance: int | None = None) -> None:
        if not (0 <= slot < 5):
            raise IndexError(f"slot out of range 0..4: {slot}")
        if clear_stance is not None and not (0 <= clear_stance < 3):
            raise IndexError(f"clear_stance out of range 0..2: {clear_stance}")
        self._fin_fn(self._ptr, slot, -1 if clear_stance is None else int(clear_stance))

    def process_hit(
        self,
        slot: int,
        hit_prob: float,
        emp_pre_mit_phys: float,
        *,
        can_push_emp: bool = True,
        use_slot_skip: bool = False,
        require_secondary: bool = False,
        base_extract_phys_hit: float | None = None,
        base_emp_phys_hit: float | None = None,
        boss_armour: float = 0.0,
        fully_broken_armour: bool = False,
        return_combined_phys: bool = False,
        phys_taken_mult: float = 1.0,
        leech_hit_cap: float = 0.0,
        nonphys_emp_hit: float = 0.0,
        nonphys_extract_hit: float = 0.0,
    ) -> float | tuple[float, float]:
        if not (0 <= slot < 5):
            raise IndexError(f"slot out of range 0..4: {slot}")
        hp = float(hit_prob)
        if hp < 0.0:
            hp = 0.0
        elif hp > 1.0:
            hp = 1.0
        if hp <= 1e-9:
            self.last_capped_phys = 0.0
            return (0.0, 0.0) if return_combined_phys else 0.0
        self._proc_fn(
            self._ptr,
            slot,
            hp,
            float(emp_pre_mit_phys),
            1 if can_push_emp else 0,
            1 if use_slot_skip else 0,
            1 if require_secondary else 0,
            0 if base_extract_phys_hit is None else 1,
            0.0 if base_extract_phys_hit is None else float(base_extract_phys_hit),
            0 if base_emp_phys_hit is None else 1,
            0.0 if base_emp_phys_hit is None else float(base_emp_phys_hit),
            float(boss_armour),
            1 if fully_broken_armour else 0,
            1 if return_combined_phys else 0,
            float(phys_taken_mult),
            float(leech_hit_cap),
            float(nonphys_emp_hit),
            float(nonphys_extract_hit),
            self._v1_p,
            self._v2_p,
            self._lc_p,
        )
        self.last_capped_phys = self._lc.value
        if return_combined_phys:
            return self._v1.value, self._v2.value
        return self._v1.value


JointTirelessImpaleTracker: type[_PyJointTirelessImpaleTracker | _CppJointTirelessImpaleTracker] = (
    _CppJointTirelessImpaleTracker if _load_impale_accel() is not None else _PyJointTirelessImpaleTracker
)


def run_event_pass_cpp(
    stream: PackedEventStream,
    *,
    phase_mode: str,
    track_leech_pass: bool,
    disable_ele_shock: bool,
    any_impale_active: bool,
    eff_malice_impale: bool,
    wc_has_impale: bool,
    sb_has_impale: bool,
    use_imp_cache: bool,
    rec_imp_cache: bool,
    use_imp_s_cache: bool,
    rec_imp_s_cache: bool,
    cached_phys_f,
    cached_leech_f,
    cached_phys_s,
    imp_f: _CppJointTirelessImpaleTracker | None,
    imp_s: _CppJointTirelessImpaleTracker | None,
    init_imp_dmg_f: float,
    init_imp_dmg_s: float,
    hits_hi_packed: tuple,
    hits_lo_packed: tuple,
    hi_hb_diff: bool,
    hi_h0s_diff: bool,
    hi_hbs_diff: bool,
    lo_hb_diff: bool,
    lo_h0s_diff: bool,
    lo_hbs_diff: bool,
    cold_leech_enabled: bool,
    has_mixed_dw_ll: bool,
    has_mixed_dw_ml: bool,
    is_dw: bool,
    has_bereks_grip: bool,
    is_sand_wc_blood_cyc: bool,
    enemy_fully_broken_armour: bool,
    use_ws1_ruin: bool,
    has_timed_inc: bool,
    wc_has_combo_finisher: bool,
    wc_has_culmination: bool,
    cyc_has_mom: bool,
    cyc_has_burg: bool,
    can_bleed_phys: bool,
    bleed_crimson_assault: bool,
    max_emp_charges: int,
    tot_sched_t: float,
    boss_eff_hp: float,
    low_life_dmg_threshold: float,
    eff_boss_armour: float,
    broken_phys_m: float,
    leech_cap_v: float,
    alt_ll_ratio_life: float,
    alt_ll_ratio_mana: float,
    mh_ll_ratio: float,
    mh_ml_ratio: float,
    oh_ll_ratio: float,
    oh_ml_ratio: float,
    mark_cond_inc_frac: float,
    mark_cond_inc_frac_ll: float,
    mark_cond_inc_frac_ws1: float,
    mark_cond_inc_frac_ws1_ll: float,
    hit_chance: float,
    hit_chance_ws1: float,
    t_2m: float,
    bleed_dur_s: float,
    bleed_base_mag_mult: float,
    bleed_aggravate_chance: float,
    bleed_chance_frac_ws1: float,
    bleed_chance_frac_ws2: float,
    bb_20q_bleed_more: float,
    use_attrition: bool = False,
    attr_max_pct: float = 0.0,
    attr_cull_s: float = 1e18,
) -> dict | None:
    """Execute MAA `_run_event_pass` inside `_impale_stream_accel.cpp` with zero per-hit ctypes calls."""
    lib = _ACCEL_LIB if _ACCEL_TRIED else _load_impale_accel()
    if lib is None:
        return None
    pm = _PHASE_MODE_MAP.get(phase_mode)
    if pm is None:
        return None
    n_ev = len(stream.ev_t)
    n_cyc = len(stream.cyc_p_blood)
    n_bc_wins = len(stream.bc_ws)
    rel_cap = len(stream.rel_t)
    if stream.n_ev != n_ev or stream.n_cyc != n_cyc or stream.n_bc_wins != n_bc_wins or stream.rel_cap != rel_cap:
        raise ValueError("PackedEventStream counts do not match owned buffer lengths")
    if not (0 <= int(max_emp_charges) < 256):
        raise ValueError(f"max_emp_charges out of range 0..255: {max_emp_charges}")
    for _trk in (imp_f, imp_s):
        if _trk is not None and int(max_emp_charges) > _trk.max_emp_charges:
            raise ValueError(
                f"max_emp_charges ({max_emp_charges}) exceeds tracker max_emp_charges ({_trk.max_emp_charges})"
            )
    if any_impale_active and n_ev > 0:
        if not use_imp_cache and imp_f is None:
            raise ValueError("imp_f must be provided when any_impale_active and not use_imp_cache")
        if not use_imp_s_cache and imp_s is None:
            raise ValueError("imp_s must be provided when any_impale_active and not use_imp_s_cache")
    d_ev = ctypes.c_double * n_ev

    cpf_arr = cached_phys_f
    if any_impale_active and (use_imp_cache or rec_imp_cache):
        if isinstance(cpf_arr, ctypes.Array):
            if len(cpf_arr) < n_ev:
                raise ValueError(f"cached_phys_f length ({len(cpf_arr)}) < n_ev ({n_ev})")
        elif use_imp_cache:
            if cpf_arr is None or len(cpf_arr) != n_ev:
                raise ValueError(f"cached_phys_f length must equal n_ev ({n_ev})")
            cpf_arr = d_ev(*cpf_arr)
        else:
            cpf_arr = d_ev()
    clf_arr = cached_leech_f
    has_clf = bool(
        track_leech_pass and cached_leech_f is not None and (len(cached_leech_f) > 0 if not rec_imp_cache else True)
    )
    if any_impale_active and track_leech_pass and (rec_imp_cache or (use_imp_cache and has_clf)):
        if isinstance(clf_arr, ctypes.Array):
            if len(clf_arr) < n_ev:
                raise ValueError(f"cached_leech_f length ({len(clf_arr)}) < n_ev ({n_ev})")
        elif use_imp_cache and has_clf:
            if len(clf_arr) != n_ev:
                raise ValueError(f"cached_leech_f length ({len(clf_arr)}) must equal n_ev ({n_ev})")
            clf_arr = d_ev(*clf_arr)
        else:
            clf_arr = d_ev()
    else:
        clf_arr = None
    cps_arr = cached_phys_s
    if any_impale_active and (use_imp_s_cache or rec_imp_s_cache):
        if isinstance(cps_arr, ctypes.Array):
            if len(cps_arr) < n_ev:
                raise ValueError(f"cached_phys_s length ({len(cps_arr)}) < n_ev ({n_ev})")
        elif use_imp_s_cache:
            if cps_arr is None or len(cps_arr) != n_ev:
                raise ValueError(f"cached_phys_s length must equal n_ev ({n_ev})")
            cps_arr = d_ev(*cps_arr)
        else:
            cps_arr = d_ev()

    if len(hits_hi_packed) == 3:
        hits_hi, cf_hi, bc_hi = hits_hi_packed
    else:
        hits_hi, cf_hi = hits_hi_packed
        bc_hi = None
    if len(hits_lo_packed) == 3:
        hits_lo, cf_lo, bc_lo = hits_lo_packed
    else:
        hits_lo, cf_lo = hits_lo_packed
        bc_lo = None
    if len(hits_hi) < 4 * _HK_COUNT * 3 or len(hits_lo) < 4 * _HK_COUNT * 3:
        raise ValueError("Packed hit table shorter than expected _HIT_TBL_ARRAY size")
    if len(cf_hi) < _HK_COUNT or len(cf_lo) < _HK_COUNT:
        raise ValueError("Packed cf table shorter than expected _CF_TBL_ARRAY size")
    inp = _EventPassInput(
        n_ev=n_ev,
        n_cyc=stream.n_cyc,
        n_bc_wins=stream.n_bc_wins,
        phase_mode=pm,
        track_leech_pass=1 if track_leech_pass else 0,
        disable_ele_shock=1 if disable_ele_shock else 0,
        any_impale_active=1 if any_impale_active else 0,
        eff_malice_impale=1 if eff_malice_impale else 0,
        wc_has_impale=1 if wc_has_impale else 0,
        sb_has_impale=1 if sb_has_impale else 0,
        use_imp_cache=1 if use_imp_cache else 0,
        rec_imp_cache=1 if rec_imp_cache else 0,
        has_cached_leech_f=1 if (use_imp_cache and has_clf and clf_arr is not None) else 0,
        use_imp_s_cache=1 if use_imp_s_cache else 0,
        rec_imp_s_cache=1 if rec_imp_s_cache else 0,
        cold_leech_enabled=1 if cold_leech_enabled else 0,
        has_mixed_dw_ll=1 if has_mixed_dw_ll else 0,
        has_mixed_dw_ml=1 if has_mixed_dw_ml else 0,
        is_dw=1 if is_dw else 0,
        has_bereks_grip=1 if has_bereks_grip else 0,
        is_sand_wc_blood_cyc=1 if is_sand_wc_blood_cyc else 0,
        enemy_fully_broken_armour=1 if enemy_fully_broken_armour else 0,
        use_ws1_ruin=1 if use_ws1_ruin else 0,
        has_timed_inc=1 if has_timed_inc else 0,
        wc_has_combo_finisher=1 if wc_has_combo_finisher else 0,
        wc_has_culmination=1 if wc_has_culmination else 0,
        cyc_has_mom=1 if cyc_has_mom else 0,
        cyc_has_burg=1 if cyc_has_burg else 0,
        can_bleed_phys=1 if can_bleed_phys else 0,
        bleed_crimson_assault=1 if bleed_crimson_assault else 0,
        max_emp_charges=int(max_emp_charges),
        hi_hb_diff=1 if hi_hb_diff else 0,
        hi_h0s_diff=1 if hi_h0s_diff else 0,
        hi_hbs_diff=1 if hi_hbs_diff else 0,
        lo_hb_diff=1 if lo_hb_diff else 0,
        lo_h0s_diff=1 if lo_h0s_diff else 0,
        lo_hbs_diff=1 if lo_hbs_diff else 0,
        releases_cap=stream.rel_cap if pm == 0 else 0,
        tot_sched_t=float(tot_sched_t),
        boss_eff_hp=float(boss_eff_hp),
        low_life_dmg_threshold=float(low_life_dmg_threshold),
        eff_boss_armour=float(eff_boss_armour),
        broken_phys_m=float(broken_phys_m),
        leech_cap_v=float(leech_cap_v),
        alt_ll_ratio_life=float(alt_ll_ratio_life),
        alt_ll_ratio_mana=float(alt_ll_ratio_mana),
        mh_ll_ratio=float(mh_ll_ratio),
        mh_ml_ratio=float(mh_ml_ratio),
        oh_ll_ratio=float(oh_ll_ratio),
        oh_ml_ratio=float(oh_ml_ratio),
        mark_cond_inc_frac=float(mark_cond_inc_frac),
        mark_cond_inc_frac_ll=float(mark_cond_inc_frac_ll),
        mark_cond_inc_frac_ws1=float(mark_cond_inc_frac_ws1),
        mark_cond_inc_frac_ws1_ll=float(mark_cond_inc_frac_ws1_ll),
        hit_chance=float(hit_chance),
        hit_chance_ws1=float(hit_chance_ws1),
        t_2m=float(t_2m),
        bleed_dur_s=float(bleed_dur_s),
        bleed_base_mag_mult=float(bleed_base_mag_mult),
        bleed_aggravate_chance=float(bleed_aggravate_chance),
        bleed_chance_frac_ws1=float(bleed_chance_frac_ws1),
        bleed_chance_frac_ws2=float(bleed_chance_frac_ws2),
        bb_20q_bleed_more=float(bb_20q_bleed_more),
        init_imp_dmg_f=float(init_imp_dmg_f),
        init_imp_dmg_s=float(init_imp_dmg_s),
        imp_f=imp_f._ptr if (any_impale_active and not use_imp_cache and imp_f is not None) else None,
        imp_s=imp_s._ptr if (any_impale_active and not use_imp_s_cache and imp_s is not None) else None,
        ev_t=stream.ev_t,
        ev_k=stream.ev_k,
        ev_v=stream.ev_v,
        ev_ws1=stream.ev_ws1,
        ev_ci=stream.ev_ci,
        ev_buff_mults=stream.ev_buff_mults,
        ev_hc_mults=stream.ev_hc_mults,
        ev_mark_cons=stream.ev_mark_cons,
        ev_emp_probs=stream.ev_emp_probs,
        ev_bleed_probs=stream.ev_bleed_probs,
        ev_ow_probs=stream.ev_ow_probs,
        ev_timed_inc=stream.ev_timed_inc,
        ev_is_last_cid=stream.ev_is_last_cid,
        cyc_p_blood=stream.cyc_p_blood if stream.n_cyc else None,
        cyc_p_sand=stream.cyc_p_sand if stream.n_cyc else None,
        cyc_combo_ready=stream.cyc_combo_ready if stream.n_cyc else None,
        cyc_combo_stacks=stream.cyc_combo_stacks if stream.n_cyc else None,
        cyc_wc_burgeon_m=stream.cyc_wc_burgeon_m if stream.n_cyc else None,
        cyc_wc_rf2_m=stream.cyc_wc_rf2_m if stream.n_cyc else None,
        cyc_wc_swing_t=stream.cyc_wc_swing_t if stream.n_cyc else None,
        cyc_t_cyc_start=stream.cyc_t_cyc_start if stream.n_cyc else None,
        cyc_cyc_ac_boosted=stream.cyc_cyc_ac_boosted if stream.n_cyc else None,
        cyc_cyc_rf2_m=stream.cyc_cyc_rf2_m if stream.n_cyc else None,
        bc_ws=stream.bc_ws if stream.n_bc_wins else None,
        bc_we=stream.bc_we if stream.n_bc_wins else None,
        hits_hi=hits_hi,
        hits_lo=hits_lo,
        cf_hi=cf_hi,
        cf_lo=cf_lo,
        cached_phys_f=cpf_arr if (any_impale_active and (use_imp_cache or rec_imp_cache)) else None,
        cached_leech_f=clf_arr,
        cached_phys_s=cps_arr if (any_impale_active and (use_imp_s_cache or rec_imp_s_cache)) else None,
        ev_leech_phys=stream.out_lp if track_leech_pass else None,
        ev_leech_life=stream.out_ll if (track_leech_pass and (cold_leech_enabled or has_mixed_dw_ll)) else None,
        ev_leech_mana=stream.out_lm if (track_leech_pass and has_mixed_dw_ml) else None,
        rel_t=stream.rel_t if pm == 0 else None,
        rel_swing=stream.rel_swing if pm == 0 else None,
        rel_dmg=stream.rel_dmg if pm == 0 else None,
        use_attrition=1 if use_attrition else 0,
        attr_max_pct=float(attr_max_pct),
        attr_cull_s=float(attr_cull_s),
        ev_bc_probs=stream.ev_bc_probs,
        bc_delta_hi=bc_hi,
        bc_delta_lo=bc_lo,
        ev_parried_mults=stream.ev_parried_mults,
    )
    out = _EventPassOutput()
    lib.impale_run_event_pass(ctypes.byref(inp), ctypes.byref(out))

    if any_impale_active and not use_imp_cache and imp_f is not None:
        assert abs(out.imp_f_prob_sum - 1.0) < 1e-6

    n_rel = min(max(0, int(out.n_releases)), rel_cap) if pm == 0 else 0
    releases = [(stream.rel_t[i], stream.rel_swing[i], stream.rel_dmg[i]) for i in range(n_rel)]
    track_ll = track_leech_pass and (cold_leech_enabled or has_mixed_dw_ll)
    track_ml = track_leech_pass and has_mixed_dw_ml
    return {
        "imp_f": imp_f,
        "imp_s": imp_s,
        "imp_dmg_f": out.imp_dmg_f,
        "imp_dmg_s": out.imp_dmg_s,
        "cum_d": out.cum_d,
        "cum_ds": out.cum_ds,
        "tail_d": out.tail_d,
        "tail_ds": out.tail_ds,
        "tail_hit_base": out.tail_hit_base,
        "tail_hit_base_s": out.tail_hit_base_s,
        "tail_bleed_d": out.tail_bleed_d,
        "ttk_v": out.ttk_v,
        "wc_tot": out.wc_tot,
        "releases": releases,
        "sec_tot": out.sec_tot,
        "sb_tot": out.sb_tot,
        "bleed_dps": out.bleed_dps,
        "ev_leech_phys": list(stream.out_lp) if track_leech_pass else [],
        "ev_leech_life": list(stream.out_ll) if track_ll else [],
        "ev_leech_mana": list(stream.out_lm) if track_ml else [],
        "shock_uptime": out.shock_ev_hit_cnt / max(1, out.shock_ev_tot_cnt),
        "cyc_ele_hit_frac": out.cyc_el_hits_pass / max(1, out.cyc_tot_hits_pass),
        "_cached_phys_f": cpf_arr if rec_imp_cache else None,
        "_cached_leech_f": clf_arr if (rec_imp_cache and track_leech_pass) else None,
        "_cached_phys_s": cps_arr if rec_imp_s_cache else None,
    }


def compute_event_bleed_uptimes(
    all_events: list[tuple[float, str, float, bool, int]],
    cycle_records: list[dict],
    bleed_dur_s: float,
    can_bleed_phys: bool,
    bleed_chance_frac_ws1: float,
    bleed_chance_frac_ws2: float,
    hit_chance_ws1: float,
    hit_chance_ws2: float,
    stance_mode: str,
    tot_sched_t: float,
    *,
    no_bleed_kinds: frozenset[str] = frozenset(),
) -> tuple[list[float], float, float]:
    """Causal rolling-window Bleeding probability per event + time-averaged boss Bleeding uptime.

    Tracks ONLY real Physical Bleed sources, sharing one single-source-of-truth event classifier between
    per-event evaluation and piecewise-constant time integration:
      - Cycle-conditioned Blood activation group (all sharing cycle `p_blood` in `sand_wc_blood_cyc`):
          * Bloodied Blade Explosion (`bb_expl`, Bloodied_Blade.txt:66 "Inflicts Bleeding", q_cond = hit_chance_ws2)
          * Bloodied Blade Strikes (`bb_hit`, explicit bleed_chance, q_cond = hit_chance_ws2 * bleed_chance_frac_ws2)
          * Blood-Enhanced Cyclone Waves (`cyc_wave`, Cyclone.txt:94 "Inflicts Bleeding", q_cond = 0.65 * hit_chance_ws1)
      - Cycle-conditioned Sand activation group (all sharing cycle `p_sand`):
          * Sand Scour Disks (`ss_disk`) and Worldcutter Sandstorm (`wc_sand_emp`, `wc_sand_un`),
            each with explicit bleed_chance `q_cond = hit_chance * bleed_chance`
      - Independent Physical attack hits (`cyc_hit`, `ss_hit`, `wc_strike`, `sb_hit`):
          * Explicit gear/tree/support `bleed_chance`
    Stance-dependent hits (`bb_hit`, `bb_expl`, `cyc_wave`; `ss_disk`, `wc_sand_*`) evaluate `ev_bleed_probs`
    conditioned on their own cycle's stance activation (`blood_ci = 1` or `sand_ci = 1`) so
    `E[1_stance * dmg(bleed)] = P(stance) * E[dmg(bleed) | stance]` is exact, while time-averaged uptimes
    remain unconditional. Strictly excludes the current hit itself (so Hit 1 starts at 0.0% Bleeding uptime).
    Returns `(ev_bleed_probs, avg_uptime_full, avg_uptime_steady)`.
    """
    n_ev = len(all_events)
    if (
        not can_bleed_phys
        or bleed_dur_s <= 1e-9
        or (stance_mode != "sand_wc_blood_cyc" and bleed_chance_frac_ws1 <= 1e-12 and bleed_chance_frac_ws2 <= 1e-12)
    ):
        return [0.0] * n_ev, 0.0, 0.0

    p_blood_arr = [max(0.0, min(1.0, float(cr.get("p_blood", 0.0)))) for cr in cycle_records]
    p_sand_arr = [max(0.0, min(1.0, float(cr.get("p_sand", 0.0)))) for cr in cycle_records]
    is_sand_wc_blood_cyc = stance_mode == "sand_wc_blood_cyc"
    q_bb_hit = hit_chance_ws2 * bleed_chance_frac_ws2
    q_cw_hit = 0.65 * hit_chance_ws1
    q_indep_ws1 = hit_chance_ws1 * bleed_chance_frac_ws1
    q_indep_ws2 = hit_chance_ws2 * bleed_chance_frac_ws2

    def _eval_bleed_prob_at(
        t_q: float,
        indep_src: list[tuple[float, float]],
        blood_src: dict[int, list[tuple[float, float]]],
        sand_src: dict[int, list[tuple[float, float]]],
        *,
        strict_before: bool,
        cond_blood_ci: int | None = None,
        cond_sand_ci: int | None = None,
    ) -> float:
        t_cut = t_q - bleed_dur_s
        hi_lim = (t_q - 1e-12) if strict_before else t_q
        p_no = 1.0
        for th, qh in indep_src:
            if t_cut < th < hi_lim:
                p_no *= 1.0 - qh
        for ci_k, hlist in blood_src.items():
            p_no_given_b = 1.0
            any_act = False
            for th, qcond in hlist:
                if t_cut < th < hi_lim:
                    p_no_given_b *= 1.0 - qcond
                    any_act = True
            if any_act:
                pb_k = 1.0 if (cond_blood_ci is not None and ci_k == cond_blood_ci) else p_blood_arr[ci_k]
                p_no *= (1.0 - pb_k) + pb_k * p_no_given_b
        for ci_k, hlist in sand_src.items():
            p_no_given_s = 1.0
            any_act = False
            for th, qcond in hlist:
                if t_cut < th < hi_lim:
                    p_no_given_s *= 1.0 - qcond
                    any_act = True
            if any_act:
                ps_k = 1.0 if (cond_sand_ci is not None and ci_k == cond_sand_ci) else p_sand_arr[ci_k]
                p_no *= (1.0 - ps_k) + ps_k * p_no_given_s
        res = 1.0 - p_no
        if res < 0.0:
            return 0.0
        if res > 1.0:
            return 1.0
        return res

    ev_bleed_probs = [0.0] * n_ev
    # Rolling active windows for O(1) causal per-event lookup + chronological source stream for O(N) integration
    indep_active: list[tuple[float, float]] = []
    blood_active: dict[int, list[tuple[float, float]]] = {}
    sand_active: dict[int, list[tuple[float, float]]] = {}
    bleed_events_chrono: list[tuple[float, int, int, float]] = []  # (t, grp_id: 0=indep,1=blood,2=sand, ci, q)
    cuts_set: set[float] = {0.0, tot_sched_t, 0.5 * tot_sched_t}
    _indep_kinds = ("cyc_hit", "ss_hit", "wc_strike", "sb_hit")
    _sand_kinds = ("wc_sand_emp", "wc_sand_un", "ss_disk")
    _blood_kinds = ("bb_hit", "bb_expl", "cyc_wave")

    for idx_e, (ev_t, ev_k, ev_v, ev_ws1, ev_ci) in enumerate(all_events):
        t_cut = ev_t - bleed_dur_s
        if indep_active and indep_active[0][0] <= t_cut:
            i_p = 1
            n_ia = len(indep_active)
            while i_p < n_ia and indep_active[i_p][0] <= t_cut:
                i_p += 1
            del indep_active[:i_p]
        if blood_active:
            dead_cis = []
            for ci_k, hlist in blood_active.items():
                if hlist[0][0] <= t_cut:
                    i_p = 1
                    n_hl = len(hlist)
                    while i_p < n_hl and hlist[i_p][0] <= t_cut:
                        i_p += 1
                    if i_p >= n_hl:
                        dead_cis.append(ci_k)
                    else:
                        del hlist[:i_p]
            for ci_k in dead_cis:
                del blood_active[ci_k]
        if sand_active:
            dead_s_cis = []
            for ci_k, hlist in sand_active.items():
                if hlist[0][0] <= t_cut:
                    i_p = 1
                    n_hl = len(hlist)
                    while i_p < n_hl and hlist[i_p][0] <= t_cut:
                        i_p += 1
                    if i_p >= n_hl:
                        dead_s_cis.append(ci_k)
                    else:
                        del hlist[:i_p]
            for ci_k in dead_s_cis:
                del sand_active[ci_k]

        if indep_active or blood_active or sand_active:
            cond_b = ev_ci if (is_sand_wc_blood_cyc and ev_k in _blood_kinds and ev_v > 1e-9) else None
            cond_s = ev_ci if (ev_k in _sand_kinds and ev_v > 1e-9) else None
            ev_bleed_probs[idx_e] = _eval_bleed_prob_at(
                ev_t,
                indep_active,
                blood_active,
                sand_active,
                strict_before=True,
                cond_blood_ci=cond_b,
                cond_sand_ci=cond_s,
            )

        # Record Bleed infliction AFTER evaluating current hit's damage!
        if ev_k in no_bleed_kinds:
            continue
        grp_id = -1
        q_val = 0.0
        if is_sand_wc_blood_cyc and ev_v > 1e-9:
            if ev_k == "bb_expl" and hit_chance_ws2 > 1e-12:
                grp_id = 1
                q_val = hit_chance_ws2
            elif ev_k == "bb_hit" and q_bb_hit > 1e-12:
                grp_id = 1
                q_val = q_bb_hit
            elif ev_k == "cyc_wave" and q_cw_hit > 1e-12:
                grp_id = 1
                q_val = q_cw_hit
        if grp_id < 0:
            if ev_k in _indep_kinds:
                q_hit = q_indep_ws1 if ev_ws1 else q_indep_ws2
                if q_hit > 1e-12:
                    grp_id = 0
                    q_val = q_hit
            elif ev_k in _sand_kinds and ev_v > 1e-9:
                q_cond = q_indep_ws1 if ev_ws1 else q_indep_ws2
                if q_cond > 1e-12:
                    grp_id = 2
                    q_val = q_cond

        if grp_id >= 0:
            bleed_events_chrono.append((ev_t, grp_id, ev_ci, q_val))
            if grp_id == 1:
                hl = blood_active.get(ev_ci)
                if hl is None:
                    blood_active[ev_ci] = [(ev_t, q_val)]
                else:
                    hl.append((ev_t, q_val))
            elif grp_id == 2:
                hl = sand_active.get(ev_ci)
                if hl is None:
                    sand_active[ev_ci] = [(ev_t, q_val)]
                else:
                    hl.append((ev_t, q_val))
            else:
                indep_active.append((ev_t, q_val))
            cuts_set.add(ev_t)
            if ev_t + bleed_dur_s < tot_sched_t:
                cuts_set.add(ev_t + bleed_dur_s)

    # Time-weighted average Bleed uptime across [0, tot_sched_t] and steady-state [0.5*tot_sched_t, tot_sched_t]
    # Use a monotonic sliding window over `bleed_events_chrono` for exact O(N) integration;
    # sort if any input timestamps regress out of chronological order.
    cuts = sorted(t for t in cuts_set if 0.0 <= t <= tot_sched_t)
    t_mid = 0.5 * tot_sched_t
    area_full = 0.0
    area_steady = 0.0
    int_indep: list[tuple[float, float]] = []
    int_blood: dict[int, list[tuple[float, float]]] = {}
    int_sand: dict[int, list[tuple[float, float]]] = {}
    ev_ptr = 0
    n_be = len(bleed_events_chrono)
    if n_be > 1 and any(bleed_events_chrono[i][0] > bleed_events_chrono[i + 1][0] for i in range(n_be - 1)):
        bleed_events_chrono.sort(key=lambda e: e[0])
    for i_c in range(len(cuts) - 1):
        t0, t1 = cuts[i_c], cuts[i_c + 1]
        if t1 <= t0 + 1e-12:
            continue
        t_q = 0.5 * (t0 + t1)
        # Add all bleed events with th < t_q
        while ev_ptr < n_be and bleed_events_chrono[ev_ptr][0] < t_q:
            th, g_id, g_ci, qv = bleed_events_chrono[ev_ptr]
            if g_id == 0:
                int_indep.append((th, qv))
            elif g_id == 1:
                hl = int_blood.get(g_ci)
                if hl is None:
                    int_blood[g_ci] = [(th, qv)]
                else:
                    hl.append((th, qv))
            else:
                hl = int_sand.get(g_ci)
                if hl is None:
                    int_sand[g_ci] = [(th, qv)]
                else:
                    hl.append((th, qv))
            ev_ptr += 1
        # Prune expired events with th <= t_q - bleed_dur_s
        t_cut = t_q - bleed_dur_s
        if int_indep and int_indep[0][0] <= t_cut:
            i_p = 1
            n_ia = len(int_indep)
            while i_p < n_ia and int_indep[i_p][0] <= t_cut:
                i_p += 1
            del int_indep[:i_p]
        if int_blood:
            dead_cis = []
            for ci_k, hlist in int_blood.items():
                if hlist[0][0] <= t_cut:
                    i_p = 1
                    n_hl = len(hlist)
                    while i_p < n_hl and hlist[i_p][0] <= t_cut:
                        i_p += 1
                    if i_p >= n_hl:
                        dead_cis.append(ci_k)
                    else:
                        del hlist[:i_p]
            for ci_k in dead_cis:
                del int_blood[ci_k]
        if int_sand:
            dead_s_cis = []
            for ci_k, hlist in int_sand.items():
                if hlist[0][0] <= t_cut:
                    i_p = 1
                    n_hl = len(hlist)
                    while i_p < n_hl and hlist[i_p][0] <= t_cut:
                        i_p += 1
                    if i_p >= n_hl:
                        dead_s_cis.append(ci_k)
                    else:
                        del hlist[:i_p]
            for ci_k in dead_s_cis:
                del int_sand[ci_k]
        if int_indep or int_blood or int_sand:
            p_b = _eval_bleed_prob_at(t_q, int_indep, int_blood, int_sand, strict_before=False)
            seg = t1 - t0
            area_full += p_b * seg
            if t1 > t_mid + 1e-12:
                area_steady += p_b * (t1 - (max(t_mid, t0)))
    avg_full = area_full / max(0.01, tot_sched_t)
    avg_steady = area_steady / max(0.01, tot_sched_t - t_mid)
    return ev_bleed_probs, avg_full, avg_steady


def compute_event_emp_probs(
    all_events: list[tuple[float, str, float, bool, int]],
    cycle_records: list[dict],
    max_emp_charges: int,
    p_tireless_keep: float,
) -> tuple[list[float], list[int], dict[str, float]]:
    """Exact discrete Markov tracker for Infernal Cry empowerment charges (incl. Tireless 25% retention).

    Returns per-event `(ev_emp_probs, ev_cast_ids, emp_avgs)` so DPS/Impale evaluation and resource/leech replay
    consume identical single-source-of-truth empowerment probabilities.
    """
    emp_dist: list[float] = [1.0] + [0.0] * max_emp_charges
    ev_emp_probs = [0.0] * len(all_events)
    ev_cast_ids = [-1] * len(all_events)

    wc_emp_prob = bb_emp_prob = cyc_emp_prob = ss_emp_prob = sb_emp_prob = 0.0
    cast_seq = 0
    wc_cid = bb_cid = cyc_cid = ss_cid = sb_cid = -1
    cyc_started_ci = -1
    sums = {"wc": 0.0, "bb": 0.0, "cyc": 0.0, "ss": 0.0, "sb": 0.0}
    cnts = {"wc": 0, "bb": 0, "cyc": 0, "ss": 0, "sb": 0}

    def _consume(p_used: float = 1.0) -> float:
        nonlocal emp_dist
        p_emp = sum(emp_dist[1:])
        if p_used > 1e-12:
            pu = min(1.0, max(0.0, p_used))
            nxt = [0.0] * (max_emp_charges + 1)
            nxt[0] = emp_dist[0] + pu * emp_dist[1] * (1.0 - p_tireless_keep)
            for k_c in range(1, max_emp_charges):
                nxt[k_c] = (1.0 - pu) * emp_dist[k_c] + pu * (
                    emp_dist[k_c] * p_tireless_keep + emp_dist[k_c + 1] * (1.0 - p_tireless_keep)
                )
            nxt[max_emp_charges] = (1.0 - pu) * emp_dist[max_emp_charges] + pu * emp_dist[
                max_emp_charges
            ] * p_tireless_keep
            emp_dist = nxt
        return p_emp

    for idx_e, (_, ev_k, _, _, ev_ci) in enumerate(all_events):
        if ev_k in ("cost_icry", "cost_icry_echo"):
            emp_dist = [0.0] * max_emp_charges + [1.0]
        elif ev_k == "cost_wc":
            cast_seq += 1
            wc_cid = cast_seq
            wc_emp_prob = _consume(1.0)
            sums["wc"] += wc_emp_prob
            cnts["wc"] += 1
            ev_emp_probs[idx_e] = wc_emp_prob
            ev_cast_ids[idx_e] = wc_cid
        elif ev_k == "cost_sb":
            cast_seq += 1
            sb_cid = cast_seq
            sb_emp_prob = _consume(1.0)
            sums["sb"] += sb_emp_prob
            cnts["sb"] += 1
            ev_emp_probs[idx_e] = sb_emp_prob
            ev_cast_ids[idx_e] = sb_cid
        elif ev_k == "cost_bb":
            cast_seq += 1
            bb_cid = cast_seq
            pb = cycle_records[ev_ci]["p_blood"]
            bb_emp_prob = _consume(pb)
            if pb > 1e-9:
                sums["bb"] += bb_emp_prob * pb
                cnts["bb"] += 1
            ev_emp_probs[idx_e] = bb_emp_prob
            ev_cast_ids[idx_e] = bb_cid
        elif ev_k in ("wc_strike", "wc_sand_emp", "wc_sand_un"):
            ev_emp_probs[idx_e] = wc_emp_prob
            ev_cast_ids[idx_e] = wc_cid
        elif ev_k in ("cyc_hit", "cyc_wave"):
            if ev_ci != cyc_started_ci:
                cyc_started_ci = ev_ci
                cast_seq += 1
                cyc_cid = cast_seq
                cyc_emp_prob = _consume(1.0)
                sums["cyc"] += cyc_emp_prob
                cnts["cyc"] += 1
            ev_emp_probs[idx_e] = cyc_emp_prob
            ev_cast_ids[idx_e] = cyc_cid
        elif ev_k == "ss_hit":
            cast_seq += 1
            ss_cid = cast_seq
            ss_emp_prob = _consume(1.0)
            sums["ss"] += ss_emp_prob
            cnts["ss"] += 1
            ev_emp_probs[idx_e] = ss_emp_prob
            ev_cast_ids[idx_e] = ss_cid
        elif ev_k == "ss_disk":
            ev_emp_probs[idx_e] = ss_emp_prob
            ev_cast_ids[idx_e] = ss_cid
        elif ev_k in ("bb_hit", "bb_expl"):
            ev_emp_probs[idx_e] = bb_emp_prob
            ev_cast_ids[idx_e] = bb_cid
        elif ev_k == "sb_hit":
            ev_emp_probs[idx_e] = sb_emp_prob
            ev_cast_ids[idx_e] = sb_cid

    avgs = {f"{k}_emp_avg": round(sums[k] / max(1, cnts[k]), 4) for k in sums}
    return ev_emp_probs, ev_cast_ids, avgs
