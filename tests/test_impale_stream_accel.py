"""Differential parity and lifecycle tests for the C++17 impale stream accelerator."""

from __future__ import annotations

import random
import struct
import subprocess
import warnings
from pathlib import Path

import pytest

from sebbuild_poe2.maa_sword import _impale_stream as imp
from sebbuild_poe2.search.cache import compute_code_version_hash

PyTracker = imp._PyJointTirelessImpaleTracker
CppTracker = imp._CppJointTirelessImpaleTracker


def _fbits(val: float) -> bytes:
    return struct.pack("!d", val)


def _assert_same_float(a: float, b: float, label: str) -> None:
    assert _fbits(a) == _fbits(b), f"{label}: py={a!r} vs cpp={b!r}"


def _assert_same_state(tp: imp._PyJointTirelessImpaleTracker, tc: imp._CppJointTirelessImpaleTracker, ctx: str) -> None:
    _assert_same_float(tp.total_weight(), tc.total_weight(), f"{ctx} total_weight")
    _assert_same_float(tp.last_capped_phys, tc.last_capped_phys, f"{ctx} last_capped_phys")
    cdp = tp.charge_dist()
    cdc = tc.charge_dist()
    assert len(cdp) == len(cdc), f"{ctx} charge_dist len: {len(cdp)} vs {len(cdc)}"
    for idx, (vp, vc) in enumerate(zip(cdp, cdc, strict=True)):
        _assert_same_float(vp, vc, f"{ctx} charge_dist[{idx}]")
    sp = [(k, _fbits(v)) for k, v in tp.states.items()]
    sc = [(k, _fbits(v)) for k, v in tc.states.items()]
    assert sp == sc, f"{ctx} states mismatch (len {len(sp)} vs {len(sc)})"


def _assert_same_stats(tp: imp._PyJointTirelessImpaleTracker, tc: imp._CppJointTirelessImpaleTracker, ctx: str) -> None:
    for attr in ("stored_total", "extracted_total", "peak_stacks", "tail_merged_mass_max_step", "last_capped_phys"):
        _assert_same_float(getattr(tp, attr), getattr(tc, attr), f"{ctx} {attr}")
    assert tp.max_state_count == tc.max_state_count, f"{ctx} max_state_count"
    assert tp.tail_merge_steps == tc.tail_merge_steps, f"{ctx} tail_merge_steps"


def _require_accel() -> None:
    if imp._load_impale_accel() is None:
        pytest.skip("C++ impale accelerator unavailable (g++ missing or compile failed)")


def test_impale_accel_fixed_regressions_small_max_states_and_halfway_rounding() -> None:
    """Guard against pruning OOB read when len(states) < 16 and .xx5 double-rounding drift."""
    _require_accel()

    # 1. max_states=1 with only 2 states: keep_n must clamp to ranked.size() instead of reading 16 entries.
    tp1 = PyTracker(1.0, max_states=1)
    tc1 = CppTracker(1.0, max_states=1)
    _assert_same_float(tp1.start_cast(0, 0.5), tc1.start_cast(0, 0.5), "max_states=1 start_cast")
    assert len(tp1.states) == 2
    _assert_same_state(tp1, tc1, "max_states=1")

    # 2. Exact .xx5 boundary values (0.225, 2.675) during tail-merge rounding.
    for boundary_val in (2.675, 0.225, 0.005, 1.005, 9.995):
        tp = PyTracker(1.0, max_states=160)
        tc = CppTracker(1.0, max_states=160)
        tp.reset_charges()
        tc.reset_charges()
        tp.start_cast(0)
        tc.start_cast(0)
        for i in range(8):
            dmg = boundary_val / 0.30 if i == 1 else 1.0 / (i + 1)
            rp = tp.process_hit(0, 0.5, dmg)
            rc = tc.process_hit(0, 0.5, dmg)
            _assert_same_float(rp, rc, f"boundary={boundary_val} push {i}")  # type: ignore[arg-type]
        tp.finish_cast(0)
        tc.finish_cast(0)
        rp = tp.process_hit(0, 1.0, 0.0)
        rc = tc.process_hit(0, 1.0, 0.0)
        _assert_same_float(rp, rc, f"boundary={boundary_val} extract")  # type: ignore[arg-type]
        _assert_same_state(tp, tc, f"boundary={boundary_val}")


def _run_random_parity(seed: int, max_states: int, steps: int = 80) -> None:
    rng = random.Random(seed)
    p_mit = rng.choice([0.5, 0.73, 1.0])
    max_ec = rng.randint(0, 4)
    p_tk = rng.choice([0.0, 0.25, 0.5, 0.77, 1.0])
    max_st = rng.choice([3.5, 5.0, 10.0, 20.0])
    mag = rng.choice([0.0, 15.0, 40.0])
    tp_pool = PyTracker(p_mit, max_ec, p_tk, max_st, max_states, mag)
    tc_pool = CppTracker(p_mit, max_ec, p_tk, max_st, max_states, mag)
    use_shared = seed % 2 == 1
    tp = PyTracker(p_mit, max_ec, p_tk, max_st, max_states, mag, _shared_pool=tp_pool if use_shared else None)
    tc = CppTracker(p_mit, max_ec, p_tk, max_st, max_states, mag, _shared_pool=tc_pool if use_shared else None)

    for step in range(steps):
        ctx = f"seed={seed} ms={max_states} step={step}"
        op = rng.random()
        if op < 0.08:
            c = rng.choice([None, 0, max_ec])
            tp.reset_charges(c)
            tc.reset_charges(c)
        elif op < 0.14:
            st = rng.randint(0, 2)
            tp.clear_stance(st)
            tc.clear_stance(st)
        elif op < 0.35:
            sl = rng.randint(0, 4)
            pu = rng.choice([0.0, 0.3, 0.5, 0.85, 1.0])
            ps = rng.choice([0.0, 0.4, 1.0])
            rs = rng.choice([None, 0, 1, 2])
            rss = rng.choice([None, 0, 1, 2])
            iss = rng.choice([None, 0, 1, 2])
            rp = tp.start_cast(sl, pu, ps, record_stance=rs, record_secondary_stance=rss, inherit_secondary_stance=iss)
            rc = tc.start_cast(sl, pu, ps, record_stance=rs, record_secondary_stance=rss, inherit_secondary_stance=iss)
            _assert_same_float(rp, rc, f"{ctx} start_cast")
        elif op < 0.45:
            sl = rng.randint(0, 4)
            cs = rng.choice([None, 0, 1, 2])
            tp.finish_cast(sl, clear_stance=cs)
            tc.finish_cast(sl, clear_stance=cs)
        else:
            sl = rng.randint(0, 4)
            hp = rng.choice([0.0, 0.3, 0.5, 0.75, 1.0])
            dmg = rng.choice(
                [0.0, 1.0, 10.0, 33.3, 100.0, 250.7, 2.675 / 0.30, 0.225 / 0.30, 0.005 / 0.30, 1.0 / 3.0, 1.0 / 7.0]
            )
            kw = {
                "can_push_emp": rng.choice([True, False]),
                "use_slot_skip": rng.choice([True, False]),
                "require_secondary": rng.choice([True, False]),
                "base_extract_phys_hit": rng.choice([None, 0.0, 50.0, 200.0]),
                "base_emp_phys_hit": rng.choice([None, 80.0]),
                "boss_armour": rng.choice([0.0, 500.0, 5000.0]),
                "fully_broken_armour": rng.choice([True, False]),
                "return_combined_phys": rng.choice([True, False]),
                "phys_taken_mult": rng.choice([1.0, 1.2]),
                "leech_hit_cap": rng.choice([0.0, 100.0]),
                "nonphys_emp_hit": rng.choice([0.0, 25.0]),
                "nonphys_extract_hit": rng.choice([0.0, 15.0]),
            }
            rp = tp.process_hit(sl, hp, dmg, **kw)  # type: ignore[arg-type]
            rc = tc.process_hit(sl, hp, dmg, **kw)  # type: ignore[arg-type]
            if isinstance(rp, tuple):
                assert isinstance(rc, tuple)
                _assert_same_float(rp[0], rc[0], f"{ctx} process_hit[0]")
                _assert_same_float(rp[1], rc[1], f"{ctx} process_hit[1]")
            else:
                assert not isinstance(rc, tuple)
                _assert_same_float(rp, rc, f"{ctx} process_hit")
        _assert_same_state(tp, tc, ctx)
    _assert_same_stats(tp, tc, f"seed={seed} ms={max_states}")


@pytest.mark.parametrize("max_states", [0, 1, 16, 160])
def test_impale_accel_differential_parity_bit_exact(max_states: int) -> None:
    """Seeded-random differential parity across max_states values (including 0, 1, 16, 160)."""
    _require_accel()
    n_seeds = 6 if max_states == 0 else 12
    steps = 50 if max_states == 0 else 80
    for seed in range(n_seeds):
        _run_random_parity(100 + seed, max_states, steps=steps)


def test_impale_accel_uncompensated_sum_mode_matches_python_311(monkeypatch: pytest.MonkeyPatch) -> None:
    """When compensated_sum is disabled (Python 3.11 semantics), C++ matches naive left-to-right sum()."""
    _require_accel()

    def _naive_sum(it, start=0):  # type: ignore[no-untyped-def]
        total = start
        for item in it:
            total += item
        return total

    monkeypatch.setattr(imp, "_USE_COMPENSATED_SUM", False)
    monkeypatch.setattr(imp, "sum", _naive_sum, raising=False)
    for seed in range(6):
        _run_random_parity(500 + seed, 16, steps=60)


def test_impale_accel_fallback_emits_one_time_warning(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Fallback warns once on missing g++ or compile failure, and stays silent on explicit opt-out."""
    # Explicit opt-out: silent
    monkeypatch.setattr(imp, "_ACCEL_TRIED", False)
    monkeypatch.setattr(imp, "_ACCEL_LIB", None)
    monkeypatch.setenv("SEBBUILD_NO_IMPALE_ACCEL", "1")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert imp._load_impale_accel() is None
    assert caught == []

    # Missing g++: warns once, second call silent
    monkeypatch.delenv("SEBBUILD_NO_IMPALE_ACCEL", raising=False)
    monkeypatch.setattr(imp, "_ACCEL_TRIED", False)
    monkeypatch.setattr(imp, "_ACCEL_LIB", None)
    monkeypatch.setattr(imp.shutil, "which", lambda _name: None)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert imp._load_impale_accel() is None
        assert imp._load_impale_accel() is None
    assert len(caught) == 1
    assert issubclass(caught[0].category, RuntimeWarning)
    assert "g++ not found" in str(caught[0].message)

    # Compile failure: warns once with stderr tail
    monkeypatch.setattr(imp, "_ACCEL_TRIED", False)
    monkeypatch.setattr(imp, "_ACCEL_LIB", None)
    monkeypatch.setattr(imp.shutil, "which", lambda _name: "/usr/bin/g++")
    monkeypatch.setenv("SEBBUILD_SCRATCH_DIR", str(tmp_path))

    def _fail_compile(*_a, **_kw):  # type: ignore[no-untyped-def]
        raise subprocess.CalledProcessError(1, ["g++"], stderr="error: synthetic compile failure\n")

    monkeypatch.setattr(imp.subprocess, "run", _fail_compile)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert imp._load_impale_accel() is None
    assert len(caught) == 1
    assert "synthetic compile failure" in str(caught[0].message)


def test_code_version_hash_includes_impale_accel_cpp(tmp_path: Path) -> None:
    """Changing _impale_stream_accel.cpp must invalidate compute_code_version_hash."""
    cpp_path = tmp_path / "src" / "sebbuild_poe2" / "maa_sword" / "_impale_stream_accel.cpp"
    cpp_path.parent.mkdir(parents=True)
    cpp_path.write_text("// v1\n")
    h1 = compute_code_version_hash(tmp_path)
    cpp_path.write_text("// v2\n")
    h2 = compute_code_version_hash(tmp_path)
    assert h1 != h2


def test_native_tracker_rejects_copy_and_out_of_range_charges() -> None:
    """Copying would double-free the native handle; charges above max_emp_charges must fail in both trackers."""
    import copy
    import pickle

    if imp._load_impale_accel() is None:
        pytest.skip("impale accelerator unavailable")
    tc = CppTracker(1.0, max_emp_charges=2)
    for fn in (copy.copy, copy.deepcopy, pickle.dumps):
        with pytest.raises(TypeError):
            fn(tc)
    for tr in (PyTracker(1.0, max_emp_charges=2), tc):
        tr.reset_charges(2)
        with pytest.raises(ValueError):
            tr.reset_charges(3)
        with pytest.raises(ValueError):
            tr.reset_charges(-1)


def test_impale_shared_pool_prewarmed_hit_damage_invariance() -> None:
    """Hit/damage outputs are invariant to sharing a pre-warmed queue pool; total_weight stays within <=1e-13."""
    _require_accel()
    warm_rng = random.Random(1337)
    for max_st in (5.0, 20.0):
        warm_pool = CppTracker(0.73, 3, 0.4, max_st, 160, 15.0)
        for _ in range(400):
            op = warm_rng.random()
            if op < 0.2:
                warm_pool.reset_charges(warm_rng.randint(0, 3))
            elif op < 0.4:
                warm_pool.start_cast(warm_rng.randint(0, 1), warm_rng.choice([0.0, 0.5, 1.0]))
            elif op < 0.85:
                warm_pool.process_hit(
                    warm_rng.randint(0, 1),
                    warm_rng.choice([0.25, 0.5, 0.75, 1.0]),
                    warm_rng.choice([0.0, 1.5, 12.3, 100.0]),
                )
            else:
                warm_pool.finish_cast(warm_rng.randint(0, 1))

        for seed in range(60):
            rng = random.Random(5000 + seed + int(max_st * 100))
            p_mit = rng.choice([0.5, 0.73, 1.0])
            max_ec = rng.randint(0, 3)
            p_tk = rng.choice([0.0, 0.35, 0.7, 1.0])
            mag = rng.choice([0.0, 15.0, 40.0])
            fresh = CppTracker(p_mit, max_ec, p_tk, max_st, 160, mag)
            shared = CppTracker(p_mit, max_ec, p_tk, max_st, 160, mag, _shared_pool=warm_pool)
            for step in range(50):
                op = rng.random()
                if op < 0.15:
                    ch = rng.randint(0, max_ec)
                    fresh.reset_charges(ch)
                    shared.reset_charges(ch)
                elif op < 0.35:
                    sid = rng.randint(0, 1)
                    pf = rng.choice([0.0, 0.5, 1.0])
                    _assert_same_float(fresh.start_cast(sid, pf), shared.start_cast(sid, pf), f"s={seed} t={step} sc")
                elif op < 0.85:
                    sid = rng.randint(0, 1)
                    ph = rng.choice([0.2, 0.5, 0.8, 1.0])
                    dmg = rng.choice([0.0, 3.3, 17.5, 85.0])
                    _assert_same_float(
                        fresh.process_hit(sid, ph, dmg), shared.process_hit(sid, ph, dmg), f"s={seed} t={step} hit"
                    )
                else:
                    sid = rng.randint(0, 1)
                    fresh.finish_cast(sid)
                    shared.finish_cast(sid)
            for attr in ("stored_total", "extracted_total", "last_capped_phys"):
                _assert_same_float(getattr(fresh, attr), getattr(shared, attr), f"s={seed} {attr}")
            assert fresh.charge_dist() == shared.charge_dist(), f"s={seed} charge_dist"
            assert fresh.total_weight() == pytest.approx(shared.total_weight(), rel=1e-13, abs=1e-14)
            assert fresh.peak_stacks == pytest.approx(shared.peak_stacks, rel=1e-13, abs=1e-14)
