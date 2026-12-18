"""Differential parity, edge-case, and lifecycle tests for the Invoker C++17 combat accelerator."""

from __future__ import annotations

import copy
import json
import struct
import warnings
from pathlib import Path
from typing import Any

import pytest

from sebbuild_poe2.core import paths as P
from sebbuild_poe2.invoker import _combat_accel as ca
from sebbuild_poe2.invoker import builder as inv_b
from sebbuild_poe2.invoker import optimizer as inv_opt
from sebbuild_poe2.invoker import sim as v7sim
from sebbuild_poe2.search.cache import compute_code_version_hash


def _assert_bit_exact(a: Any, b: Any, path: str = "") -> None:
    if isinstance(a, float) and isinstance(b, float):
        assert struct.pack("!d", a) == struct.pack("!d", b), f"{path}: py={a!r} vs cpp={b!r}"
    elif isinstance(a, dict) and isinstance(b, dict):
        assert set(a.keys()) == set(b.keys()), f"{path}: key diff {set(a.keys()) ^ set(b.keys())}"
        for k in a:
            _assert_bit_exact(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        assert len(a) == len(b), f"{path}: len {len(a)} vs {len(b)}"
        for i, (xa, xb) in enumerate(zip(a, b, strict=True)):
            _assert_bit_exact(xa, xb, f"{path}[{i}]")
    else:
        assert a == b, f"{path}: {a!r} vs {b!r}"


def _set_all_flags(monkeypatch: pytest.MonkeyPatch, val: bool) -> None:
    monkeypatch.setattr(v7sim, "_USE_CPP_BOSS_LOOP", val)
    monkeypatch.setattr(v7sim, "_USE_CPP_PACK_CLEAR", val)
    monkeypatch.setattr(v7sim, "_USE_CPP_CAMP_BOSS", val)
    monkeypatch.setattr(v7sim, "_USE_CPP_CAMP_PACK", val)


def test_invoker_cpp_bit_exact_all_10_stages_and_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    """C++ boss loop, pack clear sim, campaign boss, and campaign pack match Python bit-for-bit."""
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(doc)
    lesson = doc["early"]["karui_lesson"]

    for skip_diag in (True, False):
        _set_all_flags(monkeypatch, False)
        py_eg = {
            tk: inv_opt._eval_endgame_record_on_tmap(doc[tk], tk, tmaps[i], detailed=True, skip_diagnostics=skip_diag)
            for i, tk in enumerate(("early", "mid", "late", "chase"), 7)
        }
        _set_all_flags(monkeypatch, True)
        cpp_eg = {
            tk: inv_opt._eval_endgame_record_on_tmap(doc[tk], tk, tmaps[i], detailed=True, skip_diagnostics=skip_diag)
            for i, tk in enumerate(("early", "mid", "late", "chase"), 7)
        }
        _assert_bit_exact(py_eg, cpp_eg, f"endgame(sd={skip_diag})")

    # Exercise herald modes, clear modes, empty_start, and extra spirit buff on early tier
    base_early = copy.deepcopy(doc["early"])
    for patch in (
        {"clear_skill_mode": "shadow_assault", "herald_mode": "ash"},
        {"clear_skill_mode": "shadow_assault", "herald_mode": "thunder"},
        {"clear_skill_mode": "blade_of_night", "herald_mode": "blood"},
        {"clear_skill_mode": "blade_of_night", "herald_mode": "none", "extra_spirit_buff": "attrition"},
        {"ring_polcirkeln": True},
    ):
        rec = copy.deepcopy(base_early)
        rec.update(patch)
        _set_all_flags(monkeypatch, False)
        r_py = inv_opt._eval_endgame_record_on_tmap(rec, "early", tmaps[7], detailed=True, skip_diagnostics=True)
        _set_all_flags(monkeypatch, True)
        r_cpp = inv_opt._eval_endgame_record_on_tmap(rec, "early", tmaps[7], detailed=True, skip_diagnostics=True)
        _assert_bit_exact(r_py, r_cpp, f"variant({patch})")

    # Exercise all 6 campaign acts + clear/herald variants
    _set_all_flags(monkeypatch, False)
    py_camp = {
        s: inv_opt.replay_campaign_clear(
            s, doc["campaign_stage_meta"][str(s)], doc["campaign_nodes"][str(s)], tmaps[s], lesson
        )
        for s in range(1, 7)
    }
    _set_all_flags(monkeypatch, True)
    cpp_camp = {
        s: inv_opt.replay_campaign_clear(
            s, doc["campaign_stage_meta"][str(s)], doc["campaign_nodes"][str(s)], tmaps[s], lesson
        )
        for s in range(1, 7)
    }
    _assert_bit_exact(py_camp, cpp_camp, "campaign")

    for cm, hm in (("shadow_assault", "ash"), ("blade_of_night", "thunder"), ("blade_of_night", "none")):
        meta = copy.deepcopy(doc["campaign_stage_meta"]["4"])
        meta["clear_skill_mode"] = cm
        meta["herald_mode"] = hm
        _set_all_flags(monkeypatch, False)
        c_py = inv_opt.replay_campaign_clear(4, meta, doc["campaign_nodes"]["4"], tmaps[4], lesson)
        _set_all_flags(monkeypatch, True)
        c_cpp = inv_opt.replay_campaign_clear(4, meta, doc["campaign_nodes"]["4"], tmaps[4], lesson)
        _assert_bit_exact(c_py, c_cpp, f"camp4({cm},{hm})")


def test_invoker_cpp_edge_cases_and_empty_inputs() -> None:
    """Zero-duration boss loop and empty enemy template pack sims execute cleanly."""
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    slots = ca._SA_SLOT_ARRAY()
    ee_b = ca._EE_BRANCH_ARRAY()
    binp = ca.BossLoopInput(
        mana_max=100.0,
        sim_dur=0.0,
        steady_start=0.0,
        empty_start=1,
        max_dark=10.0,
        eff_dark=10.0,
        dark_more=1.2,
        whisp_charge_step=1.0,
        base_sa_aps=1.5,
        sa_as_more_mult=1.0,
        sa_slots=slots,
        ee_branches=ee_b,
        ee_branches_emp=ee_b,
    )
    ret = ca.run_boss_loop_cpp(binp)
    assert ret is not None
    bo, paid, failed, spend, up_acc = ret
    assert bo.ss_dmg_tot == 0.0 and bo.ttk_5m < 0.0 and bo.ttk_22m < 0.0
    assert not paid and not failed and not spend and not up_acc

    t_arr, t_n = ca.pack_enemy_template(())
    cpinp = ca.CampPackInput(n_tmpl=t_n, n_pk=0, max_swings=5, mana=100.0, tmpl=t_arr)
    cp_res = ca.run_camp_pack_cpp(cpinp, False)
    assert cp_res is not None and cp_res["time_s"] == 0.0 and cp_res["dps"] == 0.0

    pinp = ca.PackClearInput(
        n_tmpl=t_n, max_pack_swings=5, mana_max=100.0, pack_total_hp=100.0, hp_scale=1.0, tmpl=t_arr
    )
    p_res = ca.run_pack_clear_cpp(
        pinp,
        ho_chayula_active=False,
        pack_total_hp=100.0,
        hp_scale=1.0,
        cl_mana=None,
        paid_casts=None,
        failed_casts=None,
        mana_spend_by_skill=None,
    )
    assert p_res is not None and p_res["cap_tot"] == 0.0 and p_res["clear_dps"] == 0.0


def test_invoker_cpp_fallback_warning_and_code_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fallback emits a RuntimeWarning once when g++ is absent, and cache hash tracks _combat_accel.cpp."""
    monkeypatch.setattr(ca, "_ACCEL_LIB", None)
    monkeypatch.setattr(ca, "_ACCEL_TRIED", False)
    monkeypatch.delenv("SEBBUILD_NO_INVOKER_ACCEL", raising=False)
    monkeypatch.setattr(ca.shutil, "which", lambda _name: None)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert ca._load_combat_accel() is None
        assert ca._load_combat_accel() is None
    assert sum(1 for w in caught if issubclass(w.category, RuntimeWarning)) == 1

    pkg = tmp_path / "src" / "sebbuild_poe2" / "invoker"
    pkg.mkdir(parents=True)
    cpp = pkg / "_combat_accel.cpp"
    cpp.write_text("// v1\n", encoding="utf-8")
    h1 = compute_code_version_hash(tmp_path)
    cpp.write_text("// v2\n", encoding="utf-8")
    h2 = compute_code_version_hash(tmp_path)
    assert h1 != h2


def test_invoker_cpp_seeded_random_and_index_clamping(monkeypatch: pytest.MonkeyPatch) -> None:
    """Seeded-random Invoker build variants match Python bit-for-bit, and extreme counts clamp safely."""
    import random

    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    rng = random.Random(20261218)
    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(doc)
    lesson = doc["early"]["karui_lesson"]

    tiers = ("early", "mid", "late", "chase")
    heralds = ("ice", "ash", "thunder", "blood", "none")
    clear_modes = ("blade_of_night", "shadow_assault")
    buffs = ("none", "attrition", "ghost_dance", "wind_dancer")
    styles = ("phys", "triple_ele")

    for i in range(8):
        tk = tiers[i % len(tiers)]
        st = 7 + tiers.index(tk)
        rec = copy.deepcopy(doc[tk])
        rec["herald_mode"] = rng.choice(heralds)
        rec["clear_skill_mode"] = rng.choice(clear_modes)
        rec["extra_spirit_buff"] = rng.choice(buffs)
        rec["weapon_style"] = rng.choice(styles)
        rec["ring_polcirkeln"] = rng.choice((False, True))
        sd = rng.choice((True, False))
        det = rng.choice((True, False))
        _set_all_flags(monkeypatch, False)
        r_py = inv_opt._eval_endgame_record_on_tmap(rec, tk, tmaps[st], detailed=det, skip_diagnostics=sd)
        _set_all_flags(monkeypatch, True)
        r_cpp = inv_opt._eval_endgame_record_on_tmap(rec, tk, tmaps[st], detailed=det, skip_diagnostics=sd)
        _assert_bit_exact(r_py, r_cpp, f"rand_eg[{i}]({tk})")

    for i in range(6):
        s = rng.randint(1, 6)
        meta = copy.deepcopy(doc["campaign_stage_meta"][str(s)])
        meta["clear_skill_mode"] = rng.choice(clear_modes)
        meta["herald_mode"] = rng.choice(("ice", "ash", "thunder", "none"))
        _set_all_flags(monkeypatch, False)
        c_py = inv_opt.replay_campaign_clear(s, meta, doc["campaign_nodes"][str(s)], tmaps[s], lesson)
        _set_all_flags(monkeypatch, True)
        c_cpp = inv_opt.replay_campaign_clear(s, meta, doc["campaign_nodes"][str(s)], tmaps[s], lesson)
        _assert_bit_exact(c_py, c_cpp, f"rand_camp[{i}](act{s})")

    # Verify out-of-range counts are clamped cleanly without UB/OOB
    t_arr, _ = ca.pack_enemy_template(((100.0, 0.0, 1.0, False, False),))
    cp_res = ca.run_camp_pack_cpp(ca.CampPackInput(n_tmpl=999, n_pk=999, max_swings=0, mana=0.0, tmpl=t_arr), True)
    assert cp_res is not None
    p_res = ca.run_pack_clear_cpp(
        ca.PackClearInput(n_tmpl=999, max_pack_swings=0, mana_max=0.0, pack_total_hp=1.0, hp_scale=1.0, tmpl=t_arr),
        ho_chayula_active=True,
        pack_total_hp=1.0,
        hp_scale=1.0,
        cl_mana=None,
        paid_casts=None,
        failed_casts=None,
        mana_spend_by_skill=None,
    )
    assert p_res is not None
