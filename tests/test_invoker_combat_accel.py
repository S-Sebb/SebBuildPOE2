"""Differential parity, edge-case, and lifecycle tests for the Invoker C++17 combat accelerator."""

from __future__ import annotations

import copy
import ctypes
import dataclasses
import json
import struct
import threading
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


def _ensure_camp_bon_links(meta: dict, stage: int, nodes: Any, tmap: Any, lesson: str) -> None:
    """Give a Blade-of-Night variant of a Shadow-Assault-cleared act (stored ``bon_supports == []``) the first
    Act-legal BoN link option that fits the act's fixed tree / travel map, so parity checks never compare None."""
    if meta.get("clear_skill_mode") != "blade_of_night" or meta.get("bon_supports"):
        return
    for links in v7sim.CAMPAIGN_BON_SUPPORT_OPTIONS[stage]:
        meta["bon_supports"] = list(links)
        if inv_opt.evaluate_campaign_links(stage, meta, nodes, tmap, lesson) is not None:
            return


def _spy_dispatch(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    counts = {"boss": 0, "pack": 0, "camp_boss": 0, "camp_pack": 0}
    for key, attr in (
        ("boss", "run_boss_loop_cpp"),
        ("pack", "run_pack_clear_cpp"),
        ("camp_boss", "run_camp_boss_cpp"),
        ("camp_pack", "run_camp_pack_cpp"),
    ):
        orig = getattr(ca, attr)

        def _wrap(*args: Any, _orig: Any = orig, _key: str = key, **kwargs: Any) -> Any:
            counts[_key] += 1
            return _orig(*args, **kwargs)

        monkeypatch.setattr(ca, attr, _wrap)
    return counts


def test_invoker_cpp_bit_exact_all_10_stages_and_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    """C++ boss loop, pack clear sim, campaign boss, and campaign pack match Python bit-for-bit."""
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(doc)
    lesson = doc["early"]["karui_lesson"]
    counts = _spy_dispatch(monkeypatch)

    for skip_diag in (True, False):
        _set_all_flags(monkeypatch, False)
        py_eg = {
            tk: inv_opt._eval_endgame_record_on_tmap(doc[tk], tk, tmaps[i], detailed=True, skip_diagnostics=skip_diag)
            for i, tk in enumerate(("early", "mid", "late", "chase"), 7)
        }
        assert counts["boss"] == 0 and counts["pack"] == 0
        _set_all_flags(monkeypatch, True)
        cpp_eg = {
            tk: inv_opt._eval_endgame_record_on_tmap(doc[tk], tk, tmaps[i], detailed=True, skip_diagnostics=skip_diag)
            for i, tk in enumerate(("early", "mid", "late", "chase"), 7)
        }
        assert counts["boss"] >= 4 and counts["pack"] >= 4
        counts["boss"] = counts["pack"] = 0
        for tk, py_val in py_eg.items():
            assert py_val is not None and cpp_eg[tk] is not None
        _assert_bit_exact(py_eg, cpp_eg, f"endgame(sd={skip_diag})")

    # Exercise herald modes, clear modes, weapon style, and extra spirit buff on early tier
    grace_asc = next(
        a for a in inv_opt.enumerate_invoker_ascendancies() if a["key"] == "asc_blizzard_grace_sunder_unbound"
    )
    base_early = copy.deepcopy(doc["early"])
    inv_opt.apply_ascendancy_to_record(
        base_early,
        grace_asc["key"],
        grace_asc["asc_overrides"],
        asc_nodes=grace_asc["asc_nodes"],
        ascendancy="invoker",
    )
    base_early["extra_spirit_buff"] = "none"
    base_early["use_wind_dancer"] = False
    base_early["use_ghost_dance"] = False
    base_early["clarity_tier"] = 0
    base_early["precision_tier"] = 0
    base_early["ring_original_sin"] = False
    base_early["use_withering_presence"] = False
    base_early["itb_supports"] = []
    base_early["archon_supports"] = []
    base_early["use_despair"] = False
    base_early.pop("travel_map", None)
    for patch in (
        {"clear_skill_mode": "shadow_assault", "herald_mode": "ash"},
        {"clear_skill_mode": "shadow_assault", "herald_mode": "thunder"},
        {"clear_skill_mode": "blade_of_night", "herald_mode": "blood"},
        {"clear_skill_mode": "blade_of_night", "herald_mode": "none", "extra_spirit_buff": "attrition"},
        {"clear_skill_mode": "blade_of_night", "herald_mode": "ice", "extra_spirit_buff": "ghost_dance"},
    ):
        rec = copy.deepcopy(base_early)
        rec.update(patch)
        if rec["clear_skill_mode"] == "blade_of_night":
            rec["bon_supports_override"] = ["Magnified Area II"]
        _set_all_flags(monkeypatch, False)
        r_py = inv_opt._eval_endgame_record_on_tmap(rec, "early", None, detailed=True, skip_diagnostics=True)
        _set_all_flags(monkeypatch, True)
        b0, p0 = counts["boss"], counts["pack"]
        r_cpp = inv_opt._eval_endgame_record_on_tmap(rec, "early", None, detailed=True, skip_diagnostics=True)
        assert counts["boss"] > b0 and counts["pack"] > p0
        assert r_py is not None and r_cpp is not None
        _assert_bit_exact(r_py, r_cpp, f"variant({patch})")

    # Exercise all 6 campaign acts + clear/herald variants (use raw evaluate_campaign_links so
    # gate-failing variants never collapse into vacuous None == None comparisons).
    pack_cc = inv_b.resolve_pack_campaign_choices(doc)
    counts["camp_boss"] = counts["camp_pack"] = 0
    _set_all_flags(monkeypatch, False)
    py_camp = {
        s: inv_opt.evaluate_campaign_links(
            s,
            doc["campaign_stage_meta"][str(s)],
            doc["campaign_nodes"][str(s)],
            tmaps[s],
            lesson,
            campaign_choices=pack_cc,
        )
        for s in range(1, 7)
    }
    assert counts["camp_boss"] == 0 and counts["camp_pack"] == 0
    _set_all_flags(monkeypatch, True)
    cpp_camp = {
        s: inv_opt.evaluate_campaign_links(
            s,
            doc["campaign_stage_meta"][str(s)],
            doc["campaign_nodes"][str(s)],
            tmaps[s],
            lesson,
            campaign_choices=pack_cc,
        )
        for s in range(1, 7)
    }
    assert counts["camp_boss"] >= 6 and counts["camp_pack"] >= 6
    for s in range(1, 7):
        assert py_camp[s] is not None and cpp_camp[s] is not None
    _assert_bit_exact(py_camp, cpp_camp, "campaign")

    for cm, hm in (("shadow_assault", "ash"), ("blade_of_night", "thunder"), ("blade_of_night", "none")):
        # First Act 4+ campaign tree whose fixed travel map can legally run this clear/Herald variant.
        _set_all_flags(monkeypatch, False)
        for s_v in (4, 5, 6, 3):
            meta = copy.deepcopy(doc["campaign_stage_meta"][str(s_v)])
            meta["clear_skill_mode"] = cm
            meta["herald_mode"] = hm
            if hm != "none":
                meta["use_wind_dancer"] = False
                meta["use_ghost_dance"] = False
                meta["use_grim_bargain"] = False
            _ensure_camp_bon_links(meta, s_v, doc["campaign_nodes"][str(s_v)], tmaps[s_v], lesson)
            c_py = inv_opt.evaluate_campaign_links(s_v, meta, doc["campaign_nodes"][str(s_v)], tmaps[s_v], lesson)
            if c_py is not None:
                break
        _set_all_flags(monkeypatch, True)
        cb0, cp0 = counts["camp_boss"], counts["camp_pack"]
        c_cpp = inv_opt.evaluate_campaign_links(s_v, meta, doc["campaign_nodes"][str(s_v)], tmaps[s_v], lesson)
        assert counts["camp_boss"] > cb0 and counts["camp_pack"] > cp0
        assert c_py is not None and c_cpp is not None
        _assert_bit_exact(c_py, c_cpp, f"camp{s_v}({cm},{hm})")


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
    cpinp = ca.CampPackInput(n_tmpl=t_n, tmpl_cap=len(t_arr), n_pk=0, max_swings=5, mana=100.0, tmpl=t_arr)
    cp_res = ca.run_camp_pack_cpp(cpinp, False, tmpl_arr=t_arr)
    assert cp_res is not None and cp_res["time_s"] == 0.0 and cp_res["dps"] == 0.0

    pinp = ca.PackClearInput(
        n_tmpl=t_n,
        tmpl_cap=len(t_arr),
        max_pack_swings=5,
        mana_max=100.0,
        pack_total_hp=100.0,
        hp_scale=1.0,
        tmpl=t_arr,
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
        tmpl_arr=t_arr,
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

    counts = _spy_dispatch(monkeypatch)
    tested_eg = 0
    for attempt in range(40):
        if tested_eg >= 8:
            break
        tk = tiers[attempt % len(tiers)]
        st = 7 + tiers.index(tk)
        rec = copy.deepcopy(doc[tk])
        rec["herald_mode"] = rng.choice(heralds)
        rec["clear_skill_mode"] = rng.choice(clear_modes)
        rec["extra_spirit_buff"] = rng.choice(buffs)
        rec["weapon_style"] = rng.choice(styles)
        sd = rng.choice((True, False))
        det = rng.choice((True, False))
        _set_all_flags(monkeypatch, False)
        r_py = inv_opt._eval_endgame_record_on_tmap(rec, tk, tmaps[st], detailed=det, skip_diagnostics=sd)
        if r_py is None:
            continue
        _set_all_flags(monkeypatch, True)
        b0, p0 = counts["boss"], counts["pack"]
        r_cpp = inv_opt._eval_endgame_record_on_tmap(rec, tk, tmaps[st], detailed=det, skip_diagnostics=sd)
        assert counts["boss"] > b0 and counts["pack"] > p0
        assert r_cpp is not None
        _assert_bit_exact(r_py, r_cpp, f"rand_eg[{tested_eg}]({tk})")
        tested_eg += 1
    assert tested_eg == 8

    tested_camp = 0
    for i in range(60):
        if tested_camp >= 6:
            break
        s = rng.randint(1, 6)
        meta = copy.deepcopy(doc["campaign_stage_meta"][str(s)])
        meta["clear_skill_mode"] = rng.choice(clear_modes)
        meta["herald_mode"] = "none" if s <= 2 else rng.choice(("ice", "ash", "thunder", "none"))
        _ensure_camp_bon_links(meta, s, doc["campaign_nodes"][str(s)], tmaps[s], lesson)
        _set_all_flags(monkeypatch, False)
        c_py = inv_opt.evaluate_campaign_links(s, meta, doc["campaign_nodes"][str(s)], tmaps[s], lesson)
        if c_py is None:  # Variant illegal on this act's fixed tree / travel map (e.g. attribute requirements)
            continue
        _set_all_flags(monkeypatch, True)
        cb0, cp0 = counts["camp_boss"], counts["camp_pack"]
        c_cpp = inv_opt.evaluate_campaign_links(s, meta, doc["campaign_nodes"][str(s)], tmaps[s], lesson)
        assert counts["camp_boss"] > cb0 and counts["camp_pack"] > cp0
        assert c_cpp is not None
        _assert_bit_exact(c_py, c_cpp, f"rand_camp[{i}](act{s})")
        tested_camp += 1
    assert tested_camp == 6

    # Verify inconsistent counts and null pointers are rejected at the Python boundary without UB,
    # and clamped cleanly at the raw C ABI.
    t_arr, _ = ca.pack_enemy_template((("white", 1.0, 1.0, 0.0, 0.0),))
    with pytest.raises(ValueError, match="out of bounds"):
        ca.run_camp_pack_cpp(
            ca.CampPackInput(n_tmpl=999, tmpl_cap=len(t_arr), n_pk=1, max_swings=0, mana=100.0, tmpl=t_arr),
            True,
            tmpl_arr=t_arr,
        )
    with pytest.raises(ValueError, match="owning array"):
        ca.run_camp_pack_cpp(ca.CampPackInput(n_tmpl=999, n_pk=1, max_swings=0, mana=100.0, tmpl=t_arr), True)
    # A caller-supplied capacity larger than the real buffer must not be trusted.
    with pytest.raises(ValueError, match="owning array"):
        ca.run_camp_pack_cpp(ca.CampPackInput(n_tmpl=2, tmpl_cap=2, n_pk=1, max_swings=0, mana=100.0, tmpl=t_arr), True)
    with pytest.raises(ValueError, match="out of bounds"):
        ca.run_camp_pack_cpp(
            ca.CampPackInput(n_tmpl=-1, tmpl_cap=len(t_arr), n_pk=1, max_swings=0, mana=100.0, tmpl=t_arr), True
        )
    with pytest.raises(ValueError, match="out of bounds"):
        ca.run_pack_clear_cpp(
            ca.PackClearInput(
                n_tmpl=999,
                tmpl_cap=len(t_arr),
                max_pack_swings=0,
                mana_max=100.0,
                pack_total_hp=1.0,
                hp_scale=1.0,
                tmpl=t_arr,
            ),
            ho_chayula_active=True,
            pack_total_hp=1.0,
            hp_scale=1.0,
            cl_mana=None,
            paid_casts=None,
            failed_casts=None,
            mana_spend_by_skill=None,
            tmpl_arr=t_arr,
        )
    with pytest.raises(ValueError, match="owning array"):
        ca.run_camp_pack_cpp(ca.CampPackInput(n_tmpl=1, tmpl_cap=1, n_pk=1, max_swings=0, mana=100.0), False)

    slots = ca._SA_SLOT_ARRAY()
    ee_b = ca._EE_BRANCH_ARRAY()
    with pytest.raises(ValueError, match="sa_slots"):
        ca.run_boss_loop_cpp(ca.BossLoopInput(mana_max=100.0))
    with pytest.raises(ValueError, match="n_ee_branches"):
        ca.run_boss_loop_cpp(ca.BossLoopInput(mana_max=100.0, sa_slots=slots, ee_branches=ee_b, n_ee_branches=999))
    with pytest.raises(ValueError, match="n_ee_branches_emp"):
        ca.run_boss_loop_cpp(
            ca.BossLoopInput(mana_max=100.0, sa_slots=slots, ee_branches_emp=ee_b, n_ee_branches_emp=4)
        )
    with pytest.raises(ValueError, match="p_slots"):
        ca.run_camp_boss_cpp(ca.CampBossInput(mana=100.0))

    # Raw C ABI enforces tmpl_cap and fixed branch caps without reading past buffers (checked under ASan/UBSan).
    lib = ca._load_combat_accel()
    assert lib is not None
    cp_out = ca.CampPackOutput()
    cp_in = ca.CampPackInput(n_tmpl=999, tmpl_cap=len(t_arr), n_pk=1, max_swings=0, mana=100.0, tmpl=t_arr)
    lib.inv_run_camp_pack_sim(ctypes.byref(cp_in), ctypes.byref(cp_out))
    cp_in_zero_cap = ca.CampPackInput(n_tmpl=999, tmpl_cap=0, n_pk=1, max_swings=0, mana=100.0, tmpl=t_arr)
    lib.inv_run_camp_pack_sim(ctypes.byref(cp_in_zero_cap), ctypes.byref(cp_out))
    pc_out = ca.PackClearOutput()
    pc_in = ca.PackClearInput(
        n_tmpl=999, tmpl_cap=len(t_arr), max_pack_swings=0, mana_max=100.0, pack_total_hp=1.0, hp_scale=1.0, tmpl=t_arr
    )
    lib.inv_run_pack_clear_sim(ctypes.byref(pc_in), ctypes.byref(pc_out))
    bo_out = ca.BossLoopOutput()
    bo_in = ca.BossLoopInput(
        mana_max=100.0,
        sim_dur=0.0,
        sa_slots=slots,
        ee_branches=ee_b,
        ee_branches_emp=ee_b,
        n_ee_branches=999,
        n_ee_branches_emp=999,
    )
    lib.inv_run_boss_loop(ctypes.byref(bo_in), ctypes.byref(bo_out))


def test_invoker_cpp_pow_rounding_matches_python(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two-hit crit probability `(1 - p) ** 2` matches CPython libm pow when `x ** 2 != x * x` (0.9477)."""
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    assert (0.9477**2) != (0.9477 * 0.9477)
    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(doc)
    orig_ece = v7sim.mech.effective_crit_expectation

    def _pinned_crit(*args: Any, **kwargs: Any) -> Any:
        ce = orig_ece(*args, **kwargs)
        return dataclasses.replace(ce, effective_crit_chance=0.0523)

    monkeypatch.setattr(v7sim.mech, "effective_crit_expectation", _pinned_crit)
    counts = _spy_dispatch(monkeypatch)
    _set_all_flags(monkeypatch, False)
    r_py = inv_opt._eval_endgame_record_on_tmap(doc["early"], "early", tmaps[7], detailed=True, skip_diagnostics=False)
    _set_all_flags(monkeypatch, True)
    r_cpp = inv_opt._eval_endgame_record_on_tmap(doc["early"], "early", tmaps[7], detailed=True, skip_diagnostics=False)
    assert counts["boss"] > 0 and counts["pack"] > 0
    _assert_bit_exact(r_py, r_cpp, "pow_rounding(0.9477**2)")


def test_invoker_cpp_loader_thread_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Concurrent callers wait for the first compile/load instead of observing an early None."""
    real_lib = ca._load_combat_accel()
    if real_lib is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    entered = threading.Event()
    release = threading.Event()
    orig_cdll = ca.ctypes.CDLL
    calls = 0

    def _slow_cdll(path: str) -> Any:
        nonlocal calls
        calls += 1
        entered.set()
        release.wait(timeout=5.0)
        return orig_cdll(path)

    monkeypatch.setattr(ca, "_ACCEL_LIB", None)
    monkeypatch.setattr(ca, "_ACCEL_TRIED", False)
    monkeypatch.delenv("SEBBUILD_NO_INVOKER_ACCEL", raising=False)
    monkeypatch.setattr(ca.ctypes, "CDLL", _slow_cdll)

    results: list[Any] = [None, None]
    t1 = threading.Thread(target=lambda: results.__setitem__(0, ca._load_combat_accel()))
    t2 = threading.Thread(target=lambda: results.__setitem__(1, ca._load_combat_accel()))
    t1.start()
    assert entered.wait(timeout=5.0)
    t2.start()
    release.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert calls == 1
    assert results[0] is not None and results[1] is results[0]


def _first_key(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            found = _first_key(v, key)
            if found is not None:
                return found
    return None


def test_volatile_shades_only_explodes_shades_of_the_supported_skill(monkeypatch: pytest.MonkeyPatch) -> None:
    """`Volatile_Shades.txt:13`: only Shades created by the SUPPORTED skill explode (Python == C++ bit-exact).

    Volatile Shades linked only to Shroud must not detonate Shadow Assault Final-Strike Shades: adding it to Shadow
    Assault as well must add explosions, and Shadow Assault alone must explode its own Shades.
    """
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")
    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    base = copy.deepcopy(doc["late"])
    base["clear_skill_mode"] = "shadow_assault"
    sups = [s for s in (base.get("sa_supports_override") or base.get("supports_list") or ()) if s != "Volatile Shades"]

    def _legal(cand: list[str]) -> bool:
        try:
            v7sim.build_sa_support_profile(cand, tier="late")
        except (KeyError, ValueError):
            return False
        return True

    with_vs = next(
        cand
        for i in range(len(sups) - 1, -1, -1)
        for cand in ([*sups[:i], "Volatile Shades", *sups[i + 1 :]],)
        if _legal(cand)
    )

    def _variant(shroud_vs: bool, sa_list: list[str]) -> dict[str, Any]:
        rec = copy.deepcopy(base)
        rec["use_volatile_shades"] = shroud_vs
        rec["sa_supports_override"] = list(sa_list)
        rec["supports_list"] = list(sa_list)
        rec["supports"] = v7sim.canonical_sa_support_key(sa_list, tier="late")
        return rec

    def _run(rec: dict[str, Any], tag: str) -> dict[str, Any]:
        _set_all_flags(monkeypatch, False)
        r_py = inv_opt._eval_endgame_record_on_tmap(rec, "late", None, detailed=True, skip_diagnostics=True)
        _set_all_flags(monkeypatch, True)
        r_cpp = inv_opt._eval_endgame_record_on_tmap(rec, "late", None, detailed=True, skip_diagnostics=True)
        assert r_py is not None and r_cpp is not None
        _assert_bit_exact(r_py, r_cpp, f"volatile_shades({tag})")
        return r_py

    _hit_keys = {
        "shroud_volatile_hit",
        "sa_volatile_hit",
        "shroud_volatile_boss_hit",
        "sa_volatile_boss_hit",
        "shroud_volatile_pct",
        "sa_volatile_pct",
    }

    def _strip(o: Any) -> Any:
        if isinstance(o, dict):
            return {k: _strip(v) for k, v in o.items() if k not in _hit_keys}
        if isinstance(o, (list, tuple)):
            return [_strip(v) for v in o]
        return o

    out: dict[str, tuple[int, float]] = {}
    res: dict[str, dict[str, Any]] = {}
    for name, rec in (
        ("none", _variant(False, sups)),
        ("shroud", _variant(True, sups)),
        ("sa", _variant(False, with_vs)),
        ("both", _variant(True, with_vs)),
    ):
        res[name] = _run(rec, name)
        out[name] = (int(_first_key(res[name], "volatile_shades_procs")), float(_first_key(res[name], "clear_dps")))

    # Off-pack spatial rule (`Shroud.txt:48-51`, `Shadow_Assault.txt:16`): Shades left behind at Pack N-1 or created by
    # Shroud at your previous location stay off-pack (`at_pack = False`) and do NOT detonate on Pack N (0 procs on fast
    # Chase packs, and on Late any low-share <1% Shroud chip stays below `VOLATILE_SHADES_MIN_CLEAR_SHARE_PCT` and earns
    # 0 fun-comfort credit).
    assert out["none"][0] == 0
    assert float(res["shroud"].get("volatile_shades_clear_share_pct", 0.0)) < v7sim.VOLATILE_SHADES_MIN_CLEAR_SHARE_PCT
    assert "volatile_shades" not in (res["shroud"].get("flashiness_sources") or ())
    chase_rec = copy.deepcopy(doc["chase"])
    chase_rec["clear_skill_mode"] = "shadow_assault"
    chase_rec["use_volatile_shades"] = True
    _set_all_flags(monkeypatch, False)
    r_ch_py = inv_opt._eval_endgame_record_on_tmap(chase_rec, "chase", None, detailed=True, skip_diagnostics=True)
    _set_all_flags(monkeypatch, True)
    r_ch_cpp = inv_opt._eval_endgame_record_on_tmap(chase_rec, "chase", None, detailed=True, skip_diagnostics=True)
    assert r_ch_py is not None and r_ch_cpp is not None
    _assert_bit_exact(r_ch_py, r_ch_cpp, "volatile_shades(chase_offpack)")
    # With locked narrow-line SA Shade Dash on wide-scattered packs, any Shroud recast mid-pack stays
    # strictly below the Volatile Shades clear-share floor and earns 0 fun-comfort credit (and on fast
    # BoN packs, off-pack Shroud Shades produce 0 procs).
    assert float(r_ch_py.get("volatile_shades_clear_share_pct", 0.0)) < v7sim.VOLATILE_SHADES_MIN_CLEAR_SHARE_PCT
    assert "volatile_shades" not in (r_ch_py.get("flashiness_sources") or ())

    # Fun-comfort gate: fewer than `VOLATILE_SHADES_MIN_CLEAR_PROCS` measured on-pack explosions earns zero visual /
    # auto-trigger / other-fun credit, even if the raw tag is injected.
    from sebbuild_poe2.invoker import fun_comfort_select as fcs

    low_vol = copy.deepcopy(res["shroud"])
    low_vol["volatile_shades_procs"] = v7sim.VOLATILE_SHADES_MIN_CLEAR_PROCS - 1
    if isinstance(low_vol.get("monk_open_diag"), dict):
        low_vol["monk_open_diag"]["volatile_shades_procs"] = v7sim.VOLATILE_SHADES_MIN_CLEAR_PROCS - 1
    low_vol["flashiness_sources"] = [*list(low_vol.get("flashiness_sources") or ()), "volatile_shades"]
    m_low = fcs.extract_fun_comfort_metrics(low_vol, "late")
    assert "volatile_shades" not in m_low.verified_flashy_visual_sources
    assert "volatile_shades" not in m_low.verified_auto_trigger_sources
    assert "volatile_shades" not in m_low.verified_other_fun_sources

    # `Volatile_Shades.txt:18-20,67-71`: the explosion copies the CREATOR gem's level (Lv20 245%, Lv30 516%, Lv31 556%).
    assert v7sim.VOLATILE_SHADES_AD_PCT[20] == 245
    assert v7sim.VOLATILE_SHADES_AD_PCT[30] == 516
    assert v7sim.VOLATILE_SHADES_AD_PCT[31] == 556
    lvls = _first_key(res["both"], "volatile_shades_creator_levels")
    shroud_lv, sa_lv = int(lvls["shroud"]), int(lvls["shadow_assault"])
    assert shroud_lv != sa_lv, "fixture must give Shroud and Shadow Assault distinct gem levels"
    both = res["both"]
    assert float(_first_key(both, "shroud_volatile_pct")) == float(v7sim.VOLATILE_SHADES_AD_PCT[shroud_lv])
    assert float(_first_key(both, "sa_volatile_pct")) == float(v7sim.VOLATILE_SHADES_AD_PCT[sa_lv])
    sh_hit, sa_hit = float(_first_key(both, "shroud_volatile_hit")), float(_first_key(both, "sa_volatile_hit"))
    assert sh_hit > 0.0 and sa_hit > 0.0
    # Distinct creator levels -> distinct explosion magnitudes, ordered by level (table is strictly increasing).
    assert (sh_hit < sa_hit) == (shroud_lv < sa_lv) and sh_hit != sa_hit
    # Unsupported creators carry no explosion hit.
    assert float(_first_key(res["shroud"], "sa_volatile_hit")) == 0.0
    assert float(_first_key(res["sa"], "shroud_volatile_hit")) == 0.0

    # Boss loop parity with the clear loop: the SAME per-creator Shade queue explodes on the boss when a volatile Shade
    # expires or is evicted, adding real boss DPS (previously Volatile Shades was a dead support on the boss).
    boss = {
        k: (int(_first_key(r, "boss_volatile_shades_procs")), int(_first_key(r, "volatile_shades_boss_dps")))
        for k, r in res.items()
    }
    assert boss["none"] == (0, 0)
    for k in ("shroud", "sa", "both"):
        assert boss[k][0] > 0 and boss[k][1] > 0, f"{k}: Volatile Shades dealt no boss damage"
    assert boss["both"][0] > max(boss["shroud"][0], boss["sa"][0])
    assert boss["both"][1] > max(boss["shroud"][1], boss["sa"][1])

    # Multi-Final-Strike tanky packs (10x HP with Overabundance II shorter Shade duration so both Shroud and SA
    # Shades expire/evict after Shade Dash teleports them onto Pack N, `at_pack = True`, Python == C++ bit-exact).
    # Blade of Night never teleports Shroud's off-pack Shade onto Pack N, so it still gets 0 clear procs even at 10x HP.
    from sebbuild_poe2.core import mechanics as _mech

    oa_sups = [
        "Efficiency II",
        "Close Combat II",
        "Rapid Attacks II",
        "Overabundance II",
        "Concentrated Area",
    ]
    oa_with_vs = [
        "Efficiency II",
        "Close Combat II",
        "Rapid Attacks II",
        "Overabundance II",
        "Volatile Shades",
    ]
    with monkeypatch.context() as mp_hp:
        mp_hp.setattr(_mech, "MONSTER_LIFE_TABLE", tuple(x * 25 for x in _mech.MONSTER_LIFE_TABLE))
        res_10x = {
            name: _run(rec, f"10x_{name}")
            for name, rec in (
                ("none", _variant(False, oa_sups)),
                ("shroud", _variant(True, oa_sups)),
                ("sa", _variant(False, oa_with_vs)),
                ("both", _variant(True, oa_with_vs)),
            )
        }
        p10 = {k: int(_first_key(r, "volatile_shades_procs")) for k, r in res_10x.items()}
        assert p10["none"] == 0
        assert p10["shroud"] > 0 and p10["sa"] > 0
        assert p10["both"] > p10["shroud"]
        assert _strip(res_10x["both"]) != _strip(res_10x["sa"])

        bon_shroud = _variant(True, sups)
        bon_shroud["clear_skill_mode"] = "blade_of_night"
        bon_shroud["bon_supports_override"] = [
            "Magnified Area II",
            "Chaos Attunement",
            "Close Combat II",
            "Rapid Attacks II",
            "Efficiency II",
        ]
        bon_shroud["bon_supports"] = list(bon_shroud["bon_supports_override"])
        r_bon_10x = _run(bon_shroud, "10x_bon_shroud_offpack")
        assert int(_first_key(r_bon_10x, "volatile_shades_procs")) == 0

        # Each Shade explodes with ITS creator's multiplier: inflating only the OTHER creator's level row leaves the
        # combat result bit-identical, while inflating the supported creator's row changes BOTH clear & boss combat.
        def _inflated(rec_name: str, lv_key: int) -> dict[str, Any]:
            rec = {"shroud": _variant(True, oa_sups), "sa": _variant(False, oa_with_vs)}[rec_name]
            with monkeypatch.context() as mp:
                mp.setitem(v7sim.VOLATILE_SHADES_AD_PCT, lv_key, 50 * v7sim.VOLATILE_SHADES_AD_PCT[lv_key])
                return _run(rec, f"10x_{rec_name}@lv{lv_key}x50")

        for rec_name, own_lv, other_lv in (("shroud", shroud_lv, sa_lv), ("sa", sa_lv, shroud_lv)):
            _assert_bit_exact(
                _inflated(rec_name, other_lv), res_10x[rec_name], f"{rec_name}: other-creator row inflated"
            )
            r_own = _inflated(rec_name, own_lv)
            own_key = "shroud_volatile_hit" if rec_name == "shroud" else "sa_volatile_hit"
            assert float(_first_key(r_own, own_key)) > float(_first_key(res_10x[rec_name], own_key))
            assert _strip(r_own) != _strip(res_10x[rec_name]), (
                f"{rec_name}: own-creator explosion level did not reach combat"
            )
            assert int(_first_key(r_own, "volatile_shades_boss_dps")) > int(
                _first_key(res_10x[rec_name], "volatile_shades_boss_dps")
            ), f"{rec_name}: own-creator explosion level did not reach the boss loop"

    # Chayula `Void Illusion` Shades (created by neither Shroud nor Shadow Assault) always carry 0.0 volatile hit
    # in the boss loop, matching Python == C++ bit-for-bit both with and without Shroud Volatile Shades.
    chayula_asc = next(
        a
        for a in inv_opt.get_monk_ascendancies(include_all_monk=True)
        if (a.get("asc_overrides") or {}).get("chayula_grasp_of_void")
    )
    chay_rec = _variant(False, sups)
    chay_rec.update(
        {
            "ascendancy_key": chayula_asc["key"],
            "asc_nodes": list(chayula_asc["asc_nodes"]),
            "asc_overrides": dict(chayula_asc["asc_overrides"]),
            "use_unbound": False,
            "extra_spirit_buff": "none",
            "use_blink": False,
            "herald_mode": "none",
            "use_ghost_dance": False,
            "use_wind_dancer": False,
            "use_her_decl": False,
            "use_blasphemy_curse": False,
            "use_mana_remnants": False,
            "meta_trigger_mode": "none",
        }
    )
    r_chay_none = _run(chay_rec, "chayula_void_illusion_no_vol")
    assert int(_first_key(r_chay_none, "boss_volatile_shades_procs")) == 0
    assert int(_first_key(r_chay_none, "volatile_shades_boss_dps")) == 0
    r_chay_shroud = _run({**chay_rec, "use_volatile_shades": True}, "chayula_void_illusion_shroud_vol")
    assert int(_first_key(r_chay_shroud, "boss_volatile_shades_procs")) > 0
    assert int(_first_key(r_chay_shroud, "volatile_shades_boss_dps")) > 0


def test_oisins_oath_honest_elemental_leech_and_cpp_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Oisin's Oath obeys zero-free-leech, Elemental-only replacement, Pinnacle 93.16% leech res, 40k cap, and bit-exact C++ parity."""
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    base_chase = copy.deepcopy(doc["chase"])
    base_chase["ascendancy"] = "invoker"
    base_chase["asc_nodes"] = list(doc["late"]["asc_nodes"])
    base_chase["asc_overrides"] = dict(doc["late"]["asc_overrides"])
    base_chase["use_withering_presence"] = False
    base_chase["use_mana_remnants"] = False
    base_chase["ring_original_sin"] = False
    base_chase["belt_cowards_legacy"] = False
    base_chase["use_whirling_blades"] = False
    base_chase["use_blade_vortex"] = False
    base_chase["clear_skill_mode"] = "blade_of_night"
    base_chase["bon_supports"] = [
        "Magnified Area II",
        "Elemental Armament II",
        "Close Combat II",
        "Rapid Attacks II",
        "Execute II",
    ]
    base_chase["bon_supports_override"] = list(base_chase["bon_supports"])
    base_chase["nodes"] = [n for n in base_chase["nodes"] if n not in {"34473", "59451"}]
    base_chase["jewel_base_nodes"] = [n for n in base_chase["jewel_base_nodes"] if n not in {"34473", "59451"}]
    base_chase.pop("travel_map", None)
    # Strip Oisin's Oath from Blade of Night if shipped there so testing it on Shadow Assault respects Lineage Limit: 1.
    for _bk in ("bon_supports", "bon_supports_override"):
        if base_chase.get(_bk) and "Oisin's Oath" in base_chase[_bk]:
            base_chase[_bk] = ["Rapid Attacks II" if s == "Oisin's Oath" else s for s in base_chase[_bk]]

    def _run_both(rec: dict[str, Any], label: str) -> dict[str, Any]:
        _set_all_flags(monkeypatch, False)
        r_py = inv_opt._eval_endgame_record_on_tmap(rec, "chase", None, detailed=True, skip_diagnostics=False)
        _set_all_flags(monkeypatch, True)
        r_cpp = inv_opt._eval_endgame_record_on_tmap(rec, "chase", None, detailed=True, skip_diagnostics=False)
        assert r_py is not None and r_cpp is not None, f"{label}: eval returned None"
        _assert_bit_exact(r_py, r_cpp, label)
        return r_py

    # 1. Zero leech source (`balanced` suffix = 0% leech) -> Oisin's Oath grants ZERO leech!
    sa_oisin = ["Oisin's Oath", "Elemental Armament II", "Close Combat II", "Concentrated Area", "Overabundance II"]
    r_zero = _run_both(
        {
            **base_chase,
            "supports_list": list(sa_oisin),
            "sa_supports_override": list(sa_oisin),
            "gear_suffix_profile": "balanced",
            "use_lavianga": True,
        },
        "oisin_zero_leech_source",
    )
    assert r_zero["sustain"]["boss_leech_mps"] == 0.0
    assert r_zero["sustain"]["clear_leech_mps"] == 0.0
    assert r_zero["monk_open_diag"]["sa_oisins_oath"] is True

    # 2. Real % Physical Attack Damage Leeched as Mana (`mana_leech_ring`) ->
    # Oisin's Oath replaces Physical hit base with Elemental hit base (dramatically higher leech, never double-counted)
    # and respects Lv82 Pinnacle leech res, 40k source cap, and clear-on-Full-Mana.
    sa_plain = ["Efficiency II", "Elemental Armament II", "Close Combat II", "Concentrated Area", "Overabundance II"]
    r_phys_leech = _run_both(
        {
            **base_chase,
            "supports_list": list(sa_plain),
            "sa_supports_override": list(sa_plain),
            "gear_suffix_profile": "mana_leech_ring",
            "use_lavianga": False,
        },
        "phys_only_leech_ring",
    )
    r_ele_leech = _run_both(
        {
            **base_chase,
            "supports_list": list(sa_oisin),
            "sa_supports_override": list(sa_oisin),
            "gear_suffix_profile": "mana_leech_ring",
            "use_lavianga": False,
        },
        "oisin_sa_ele_leech_ring",
    )
    assert r_ele_leech["sustain"]["boss_leech_mps"] > r_phys_leech["sustain"]["boss_leech_mps"] * 2.5
    assert r_ele_leech["sustain"]["boss_leech_mps"] > 35.0
    # 3. Oisin's Oath on Blade of Night also lifts clear leech and stays bit-exact Python == C++.
    bon_oisin = [
        "Magnified Area II",
        "Elemental Armament II",
        "Close Combat II",
        "Oisin's Oath",
        "Rapid Attacks II",
    ]
    r_bon_oisin = _run_both(
        {
            **base_chase,
            "clear_skill_mode": "blade_of_night",
            "supports_list": list(sa_plain),
            "sa_supports_override": list(sa_plain),
            "bon_supports": list(bon_oisin),
            "bon_supports_override": list(bon_oisin),
            "gear_suffix_profile": "mana_leech_ring",
            "use_lavianga": False,
        },
        "oisin_bon_ele_leech_ring",
    )
    assert r_bon_oisin["monk_open_diag"]["bon_oisins_oath"] is True
    assert r_bon_oisin["sustain"]["clear_leech_mps"] > 20.0


def test_breachlords_rift_dynamic_armour_break_and_cpp_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Breachlord's Rift tracks real 50%->100% Armour Break on Freeze/Electrocute, respects Elemental Focus, and matches C++ bit-exact."""
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(doc)
    base_late = copy.deepcopy(doc["late"])
    base_late["ring_original_sin"] = False
    base_late["belt_cowards_legacy"] = False
    base_late["gear_suffix_profile"] = "balanced+dex_gloves"
    base_late["use_whirling_blades"] = False
    base_late["use_wb_glory_battery"] = False
    base_late["use_blade_vortex"] = False
    base_late["clear_skill_mode"] = "blade_of_night"

    def _run_both(rec: dict[str, Any], label: str) -> dict[str, Any]:
        _set_all_flags(monkeypatch, False)
        r_py = inv_opt._eval_endgame_record_on_tmap(rec, "late", tmaps[9], detailed=True, skip_diagnostics=False)
        _set_all_flags(monkeypatch, True)
        r_cpp = inv_opt._eval_endgame_record_on_tmap(rec, "late", tmaps[9], detailed=True, skip_diagnostics=False)
        assert r_py is not None and r_cpp is not None, f"{label}: eval returned None"
        _assert_bit_exact(r_py, r_cpp, label)
        return r_py

    # 1. With Elemental Focus on SA: SA cannot Freeze/Electrocute -> 0 Armour Breaks, 0% Fully Broken uptime!
    sa_br_ef = [
        "Efficiency II",
        "Breachlord's Rift",
        "Elemental Focus",
        "Concentrated Area",
        "Overabundance II",
    ]
    r_ef = _run_both(
        {
            **base_late,
            "supports_list": list(sa_br_ef),
            "sa_supports_override": list(sa_br_ef),
        },
        "breachlord_elemental_focus_zero",
    )
    d_ef = r_ef["monk_open_diag"]
    assert d_ef["sa_breachlords_rift"] is True
    assert d_ef["breachlord_armour_breaks"] == 0
    assert d_ef["breachlord_full_breaks"] == 0
    assert d_ef["breachlord_fully_broken_uptime_pct"] == 0.0

    # 2. Cold-capable SA with Breachlord's Rift -> dynamic 50% -> 100% Fully Broken Armour (NOT 100% permanent!).
    from sebbuild_poe2.core import mechanics as _mech

    sa_br_cold = [
        "Efficiency II",
        "Breachlord's Rift",
        "Ice Bite II",
        "Concentrated Area",
        "Overabundance II",
    ]
    with monkeypatch.context() as mp_dyn:
        # Ensure consecutive Freezes land within 15s FBA duration regardless of Late ascendancy's Cold share
        mp_dyn.setattr(
            _mech,
            "MONSTER_POISE_THRESHOLD_TABLE",
            tuple(max(1, int(x * 0.08)) for x in _mech.MONSTER_POISE_THRESHOLD_TABLE),
        )
        r_cold = _run_both(
            {
                **base_late,
                "ascendancy": "invoker",
                "asc_nodes": ["9994", "23415", "8143"],
                "asc_overrides": {"use_grace": True},
                "weapon_style": "triple_ele",
                "supports_list": list(sa_br_cold),
                "sa_supports_override": list(sa_br_cold),
            },
            "breachlord_cold_dynamic",
        )
    d_cold = r_cold["monk_open_diag"]
    assert d_cold["sa_breachlords_rift"] is True
    assert d_cold["breachlord_armour_breaks"] >= 2
    assert 1 <= d_cold["breachlord_full_breaks"] <= d_cold["breachlord_armour_breaks"] // 2
    assert 0.0 < d_cold["breachlord_fully_broken_uptime_pct"] < 100.0

    # 3. Direct 1-Freeze vs 2+-Freeze verification (both Python and C++ bit-exact!):
    # Scaling Pinnacle poise threshold via MONSTER_LIFE_TABLE so exactly 1 Freeze lands in the steady window
    # breaks 50% Armour -> 0 full breaks, 0.0% Fully Broken uptime (NO +25% Cold/Light hit taken yet!).
    # Lowering threshold so 2+ Freezes land completes Fully Broken Armour (+25% Cold/Light hit taken for 15.0s).
    with monkeypatch.context() as mp_1f:
        mp_1f.setattr(_mech, "MONSTER_POISE_THRESHOLD_TABLE", tuple(x * 9 for x in _mech.MONSTER_POISE_THRESHOLD_TABLE))
        r_1f = _run_both(
            {
                **base_late,
                "ascendancy": "invoker",
                "asc_nodes": ["9994", "23415", "8143"],
                "asc_overrides": {"use_grace": True},
                "weapon_style": "phys",
                "supports_list": list(sa_br_cold),
                "sa_supports_override": list(sa_br_cold),
            },
            "breachlord_single_freeze_50pct_only",
        )
        d_1f = r_1f["monk_open_diag"]
        assert d_1f["breachlord_armour_breaks"] == 1
        assert d_1f["breachlord_full_breaks"] == 0
        assert d_1f["breachlord_fully_broken_uptime_pct"] == 0.0

    with monkeypatch.context() as mp_2f:
        mp_2f.setattr(
            _mech,
            "MONSTER_POISE_THRESHOLD_TABLE",
            tuple(max(1, int(x * 0.08)) for x in _mech.MONSTER_POISE_THRESHOLD_TABLE),
        )
        r_2f = _run_both(
            {
                **base_late,
                "ascendancy": "invoker",
                "asc_nodes": ["9994", "23415", "8143"],
                "asc_overrides": {"use_grace": True},
                "weapon_style": "triple_ele",
                "supports_list": list(sa_br_cold),
                "sa_supports_override": list(sa_br_cold),
            },
            "breachlord_two_freezes_full_break",
        )
        d_2f = r_2f["monk_open_diag"]
        assert d_2f["breachlord_armour_breaks"] >= 2
        assert d_2f["breachlord_full_breaks"] >= 1
        assert d_2f["breachlord_fully_broken_uptime_pct"] > 0.0


def test_weaving_fire_blackflame_chaos_ignite_wither_and_cpp_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Weaving Fire (63530) + Blackflame drives Chaos Ignite, pauses Wither expiry while Ignited, and matches C++ bit-exact."""
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    base_chase = copy.deepcopy(doc["chase"])
    cha_asc = next(
        a
        for a in inv_opt.get_monk_ascendancies(include_all_monk=True)
        if a.get("ascendancy") == "acolyte_of_chayula" and {"34817", "50098", "52395", "3781"} <= set(a["asc_nodes"])
    )
    # Remove Withering Disintegration (59451) if present and include Weaving Fire (63530) via threads_of_chaos="ignite".
    nodes_no_wd = [n for n in base_chase["nodes"] if str(n) != "59451"]

    def _run_both(rec: dict[str, Any], label: str) -> dict[str, Any]:
        _set_all_flags(monkeypatch, False)
        r_py = inv_opt._eval_endgame_record_on_tmap(rec, "chase", None, detailed=True, skip_diagnostics=False)
        _set_all_flags(monkeypatch, True)
        r_cpp = inv_opt._eval_endgame_record_on_tmap(rec, "chase", None, detailed=True, skip_diagnostics=False)
        assert r_py is not None and r_cpp is not None, f"{label}: eval returned None"
        _assert_bit_exact(r_py, r_cpp, label)
        return r_py

    cha_sa = [
        "Efficiency II",
        "Chaos Attunement",
        "Close Combat II",
        "Concentrated Area",
        "Overabundance II",
    ]
    cha_base = {
        **base_chase,
        "nodes": nodes_no_wd,
        "jewel_base_nodes": list(nodes_no_wd),
        "ascendancy": "acolyte_of_chayula",
        "ascendancy_key": cha_asc["key"],
        "asc_nodes": list(cha_asc["asc_nodes"]),
        "asc_overrides": dict(cha_asc["asc_overrides"]),
        "supports_list": list(cha_sa),
        "sa_supports_override": list(cha_sa),
        "threads_of_chaos": "ignite",
        "ring_original_sin": False,
        "ring_polcirkeln": False,
        "use_withering_presence": True,
        "withering_presence_prolonged": False,
        "use_despair": True,
        "use_unbound": False,
        "use_her_decl": False,
        "use_cloak": False,
        "clarity_tier": 0,
        "precision_tier": 0,
        "use_blasphemy_curse": False,
        "meta_trigger_mode": "none",
        "herald_mode": "none",
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "use_blink": False,
        "use_mana_remnants": False,
        "extra_spirit_buff": "none",
        "boots_mode": "rare",
    }
    r_no_bf = _run_both({**cha_base, "ring_blackflame": False}, "chayula_weaving_fire_no_blackflame")
    r_bf = _run_both({**cha_base, "ring_blackflame": True}, "chayula_weaving_fire_blackflame")
    d_no_bf = r_no_bf["monk_open_diag"]
    d_bf = r_bf["monk_open_diag"]
    assert d_bf["blackflame_active"] is True
    assert d_no_bf["blackflame_active"] is False
    assert d_bf["ignite_boss_dps"] > 0.0
    assert d_bf["blackflame_ignite_uptime_pct"] > 50.0
    # Blackflame pauses Wither expiration on Ignited enemies -> strictly higher Wither stack uptime than 4.0s bare WP!
    assert d_bf["blackflame_wither_avg_stacks"] > 5.0
    assert d_bf["ignite_boss_dps"] > d_no_bf["ignite_boss_dps"]


def test_breachlords_rift_partial_armour_reduction_and_clear_expiry_cpp_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Partial 50% Armour Break reduces phys DR before full break (boss & clear), unmitigates phys before +25%, and expires cleanly."""
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    from sebbuild_poe2.core import mechanics as _mech

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(doc)
    base_late = copy.deepcopy(doc["late"])
    base_late["ring_original_sin"] = False
    base_late["belt_cowards_legacy"] = False
    base_late["gear_suffix_profile"] = "balanced+dex_gloves"
    base_late["use_whirling_blades"] = False
    base_late["use_wb_glory_battery"] = False
    base_late["use_blade_vortex"] = False
    base_late["clear_skill_mode"] = "blade_of_night"

    def _run_both(rec: dict[str, Any], label: str) -> dict[str, Any]:
        _set_all_flags(monkeypatch, False)
        r_py = inv_opt._eval_endgame_record_on_tmap(rec, "late", tmaps[9], detailed=True, skip_diagnostics=True)
        _set_all_flags(monkeypatch, True)
        r_cpp = inv_opt._eval_endgame_record_on_tmap(rec, "late", tmaps[9], detailed=True, skip_diagnostics=True)
        assert r_py is not None and r_cpp is not None, f"{label}: eval returned None"
        _assert_bit_exact(r_py, r_cpp, label)
        return r_py

    sa_br_phys = ["Efficiency II", "Breachlord's Rift", "Ice Bite II", "Concentrated Area", "Overabundance II"]
    bon_br_phys = ["Magnified Area II", "Breachlord's Rift", "Close Combat II", "Rapid Attacks II", "Efficiency II"]
    phys_rec_sa = {
        **base_late,
        "ascendancy": "invoker",
        "asc_nodes": ["9994", "25434", "23587", "23415", "8143"],
        "asc_overrides": {"use_grace": True, "use_blizzard": True},
        "weapon_style": "phys",
        "clear_skill_mode": "shadow_assault",
        "supports_list": list(sa_br_phys),
        "sa_supports_override": list(sa_br_phys),
    }
    phys_rec_bon = {
        **base_late,
        "ascendancy": "invoker",
        "asc_nodes": ["9994", "25434", "23587", "23415", "8143"],
        "asc_overrides": {"use_grace": True, "use_blizzard": True},
        "weapon_style": "phys",
        "clear_skill_mode": "blade_of_night",
        "bon_supports": list(bon_br_phys),
        "bon_supports_override": list(bon_br_phys),
    }

    # 1. Boss 50% partial Armour Break reduces physical Armour mitigation BEFORE full break (0 full breaks!).
    # High Armour + high poise so exactly 1 Freeze lands -> 50% partial Armour Break only (no +25% FBA bonus).
    with monkeypatch.context() as mp_boss:
        mp_boss.setattr(_mech, "MONSTER_ARMOUR_TABLE", tuple(x * 20 for x in _mech.MONSTER_ARMOUR_TABLE))
        mp_boss.setattr(
            _mech, "MONSTER_POISE_THRESHOLD_TABLE", tuple(x * 16 for x in _mech.MONSTER_POISE_THRESHOLD_TABLE)
        )
        mp_boss.setattr(_mech, "FULLY_BROKEN_ARMOUR_DURATION_S", 0.0)
        r_boss_0s = _run_both(phys_rec_sa, "boss_partial_ab_dur0")
        mp_boss.setattr(_mech, "FULLY_BROKEN_ARMOUR_DURATION_S", 60.0)
        r_boss_60s = _run_both(phys_rec_sa, "boss_partial_ab_dur60")
        assert r_boss_60s["monk_open_diag"]["breachlord_armour_breaks"] == 1
        assert r_boss_60s["monk_open_diag"]["breachlord_full_breaks"] == 0
        assert r_boss_60s["monk_open_diag"]["breachlord_fully_broken_uptime_pct"] == 0.0
        assert r_boss_60s["offense"]["sustained_boss_dps"] > r_boss_0s["offense"]["sustained_boss_dps"]

    # 2. Clear mode (both Blade of Night & Shadow Assault):
    # - Physical Armour mitigation is genuinely reduced/removed BEFORE +25% FBA (even with FBA taken_inc = 0.0!).
    # - Per-enemy break state expires cleanly after FULLY_BROKEN_ARMOUR_DURATION_S (2s < 15s < 100s on high-HP pack).
    for mode_lbl, rec_cl in (("bon", phys_rec_bon), ("sa", phys_rec_sa)):
        with monkeypatch.context() as mp_cl:
            mp_cl.setattr(_mech, "MONSTER_LIFE_TABLE", tuple(x * 50 for x in _mech.MONSTER_LIFE_TABLE))
            mp_cl.setattr(_mech, "MONSTER_ARMOUR_TABLE", tuple(x * 20 for x in _mech.MONSTER_ARMOUR_TABLE))
            mp_cl.setattr(
                _mech,
                "MONSTER_POISE_THRESHOLD_TABLE",
                tuple(max(1, int(x * 0.25)) for x in _mech.MONSTER_POISE_THRESHOLD_TABLE),
            )
            mp_cl.setattr(_mech, "FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC", 0.0)
            mp_cl.setattr(_mech, "FULLY_BROKEN_ARMOUR_DURATION_S", 0.0)
            r_no_ar_red = _run_both(rec_cl, f"clear_{mode_lbl}_ar_unmit_0s")
            mp_cl.setattr(_mech, "FULLY_BROKEN_ARMOUR_DURATION_S", 15.0)
            r_ar_red_15s = _run_both(rec_cl, f"clear_{mode_lbl}_ar_unmit_15s")
            assert r_ar_red_15s["clearing"]["clear_dps"] > r_no_ar_red["clearing"]["clear_dps"]

            mp_cl.setattr(_mech, "FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC", 0.25)
            mp_cl.setattr(_mech, "FULLY_BROKEN_ARMOUR_DURATION_S", 1.5)
            r_exp_short = _run_both(rec_cl, f"clear_{mode_lbl}_expiry_1p5s")
            mp_cl.setattr(_mech, "FULLY_BROKEN_ARMOUR_DURATION_S", 15.0)
            r_exp_mid = _run_both(rec_cl, f"clear_{mode_lbl}_expiry_15s")
            mp_cl.setattr(_mech, "FULLY_BROKEN_ARMOUR_DURATION_S", 120.0)
            r_exp_long = _run_both(rec_cl, f"clear_{mode_lbl}_expiry_120s")
            assert r_exp_short["clearing"]["clear_dps"] < r_exp_mid["clearing"]["clear_dps"]
            assert r_exp_mid["clearing"]["clear_dps"] <= r_exp_long["clearing"]["clear_dps"]


def test_blackflame_overlapping_ignites_exact_coverage_and_wither_expiry_cpp_parity() -> None:
    """Overlapping active Ignites (0.4s & 0.6s within 1.0s) give exact 0.60s Ignited time and expire a 0.35s Wither stack."""
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    # 1. Exact deterministic overlap: Ignites expiring at 0.4s (200 dps) and 0.6s (100 dps) inside a 1.0s step.
    igs_det = [(0.4, 200.0, 1.0), (0.6, 100.0, 1.0)]
    py_dt, py_en = v7sim.eval_active_ignites_step(list(igs_det), 0.0, 1.0)
    cpp_res = ca.eval_active_ignites_step_cpp(list(igs_det), 0.0, 1.0)
    assert cpp_res is not None
    cpp_dt, cpp_en = cpp_res
    _assert_bit_exact((py_dt, py_en), (cpp_dt, cpp_en), "blackflame_overlap_deterministic")
    assert py_dt == pytest.approx(0.60, abs=1e-12)
    assert py_en == pytest.approx(200.0 * 0.4 + 100.0 * 0.2, abs=1e-12)

    # Un-ignited remainder is 1.0 - 0.60 = 0.40s -> a Wither stack with 0.35s remaining MUST expire cleanly!
    decay_dt = max(0.0, 1.0 - py_dt)
    assert decay_dt == pytest.approx(0.40, abs=1e-12)
    wither_q = [[0.35, 1.0], [0.55, 1.0]]
    wither_after = [[rem - decay_dt, amt] for rem, amt in wither_q if rem - decay_dt > 1e-9]
    assert len(wither_after) == 1
    assert wither_after[0][0] == pytest.approx(0.15, abs=1e-12)

    # 2. Probabilistic overlap: p_w = 0.5 on both -> [0, 0.4] has p=0.75, [0.4, 0.6] has p=0.50, [0.6, 1.0] has p=0.0.
    igs_prob = [(0.4, 200.0, 0.5), (0.6, 100.0, 0.5)]
    py_dt_p, py_en_p = v7sim.eval_active_ignites_step(list(igs_prob), 0.0, 1.0)
    cpp_res_p = ca.eval_active_ignites_step_cpp(list(igs_prob), 0.0, 1.0)
    assert cpp_res_p is not None
    _assert_bit_exact((py_dt_p, py_en_p), cpp_res_p, "blackflame_overlap_probabilistic")
    assert py_dt_p == pytest.approx(0.75 * 0.4 + 0.50 * 0.2, abs=1e-12)
    assert py_en_p == pytest.approx((0.5 * 200.0 + 0.25 * 100.0) * 0.4 + (0.5 * 100.0) * 0.2, abs=1e-12)


def test_campaign_elemental_weakness_1_5s_delay_and_finite_window_cpp_parity() -> None:
    """Campaign Elemental Weakness obeys 1.5s activation delay & finite duration with 0.0 Py vs C++17 delta."""
    assert ca._load_combat_accel() is not None
    v8 = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]

    # 1. Bit-exact Python vs C++17 parity on Acts 3, 5 & 6 with Elemental Weakness active
    pack_cc = inv_b.resolve_pack_campaign_choices(v8)
    for st in (3, 5, 6):
        sm = v8["campaign_stage_meta"][str(st)]
        nodes = v8["campaign_nodes"][str(st)]
        kw = {
            "sa_supports": sm["sa_supports"],
            "bon_supports": sm["bon_supports"],
            "clear_skill_mode": sm["clear_skill_mode"],
            "herald_mode": sm["herald_mode"],
            "use_wind_dancer": sm["use_wind_dancer"],
            "use_ghost_dance": sm["use_ghost_dance"],
            "clarity_tier": sm["clarity_tier"],
            "use_whispers": sm["has_whispers"],
            "use_eclipse": False,
            "use_shroud_second_wind2": sm["use_shroud_second_wind2"],
            "use_ethereal_knives": sm["use_ethereal_knives"],
            "use_blade_vortex": False,
            "use_shadow_extraction": False,
            "use_grim_bargain": sm["use_grim_bargain"],
            "use_elemental_conflux": sm["use_elemental_conflux"],
            "use_cloak_of_darkness": sm["use_cloak_of_darkness"],
            "use_jagged_edge": sm["use_jagged_edge"],
            "boss_debuff_skill": "elemental_weakness",
            "dagger_base": sm["dagger_base"],
            "weapon_style": sm["weapon_style"],
            "amulet_base": "Lapis Amulet" if st == 3 else sm["amulet_base"],
            "accessory_profile": sm["accessory_profile"],
            "asc_nodes": sm["asc_nodes"],
            "travel_map": None,
            "campaign_choices": pack_cc,
        }
        v7sim._USE_CPP_CAMP_BOSS = True
        r_cpp = v7sim.eval_campaign_stage_build(st, nodes, **kw)
        v7sim._USE_CPP_CAMP_BOSS = False
        try:
            r_py = v7sim.eval_campaign_stage_build(st, nodes, **kw)
        finally:
            v7sim._USE_CPP_CAMP_BOSS = True
        assert r_cpp is not None and r_py is not None
        assert r_cpp["boss_dps"] == r_py["boss_dps"]
        assert r_cpp["boss_dps_25s"] == r_py["boss_dps_25s"]
        assert r_cpp["boss_dps_120s"] == r_py["boss_dps_120s"]
        assert r_cpp["score"] == r_py["score"]
        assert r_cpp["paid_casts"] == r_py["paid_casts"]
        assert r_cpp["paid_casts"].get("elemental_weakness", 0) > 0

    # 2. Behavioral proof of 1.5s activation delay & finite duration directly on C++ CampBossInput
    slots_base = ca.CAMP_HIT_SLOT_ARRAY()
    slots_ew = ca.CAMP_HIT_SLOT_ARRAY()
    for i in range(16):
        for arr, ele_mult in ((slots_base, 1.0), (slots_ew, 1.5)):
            arr[i].valid = 1
            arr[i].hit_ch = 1.0
            arr[i].nc_w = 1.0
            arr[i].cr_w = 0.0
            arr[i].cr_m = 1.0
            arr[i].ce_dmg_mult = 1.0
            arr[i].chaos_mit = 1.0
            arr[i].has_dt[2] = 1
            arr[i].d_nc_pre_dark[2] = 100.0
            arr[i].rm_nc[2] = ele_mult
            arr[i].rm_cr[2] = ele_mult

    def _run_ew(window_s: float, ew_delay: float, ew_dur: float, recast_s: float) -> dict:
        inp = ca.CampBossInput(
            ac=ca._DEFAULT_AIL_CONSTS,
            leech_hit_cap=1e9,
            leech_res_mod=1.0,
            ail_thresh=1e9,
            poise_thresh=1e9,
            boss_poise_mult=1.0,
            camp_frz_mult=1.0,
            mana=10000.0,
            mreg_full_s=1000.0,
            mreg_low_s=1000.0,
            flask_dur_s=4.0,
            flask_mps=0.0,
            flask_cap=0,
            window_s=window_s,
            burst_T=min(window_s, 25.0),
            boss_T_bench=min(window_s, 60.0),
            max_dark=30,
            shades_lim=3,
            shade_dur_sa_s=4.0,
            shade_dur_shroud_s=4.0,
            shroud_max_uses=0,
            shroud_cd_s=9.0,
            shroud_cost=10.0,
            shroud_dt_boss=0.5,
            sa_cost=10.0,
            dt_boss_final=0.5,
            dt_boss_nonfinal=0.5,
            shade_dash_dt_boss=0.5,
            hit_ch_boss=1.0,
            p_slots=slots_base,
            debuff_idx=7,
            debuff_cast_cost=10.0,
            debuff_cast_dt=0.5,
            debuff_recast_s=recast_s,
            fm_frz_more=1.0,
            has_ew_window=1,
            ew_apply_delay_s=ew_delay,
            ew_dur_s=ew_dur,
            p_slots_ew=slots_ew,
        )
        res = ca.run_camp_boss_cpp(inp)
        assert res is not None
        return res

    # During [0, 0.5 + 1.5 = 2.0s), Elemental Weakness has NOT activated yet -> identical DPS to 0-duration curse!
    r_short_delay = _run_ew(window_s=1.9, ew_delay=1.5, ew_dur=8.2, recast_s=20.0)
    r_short_zero = _run_ew(window_s=1.9, ew_delay=1.5, ew_dur=0.0, recast_s=20.0)
    assert r_short_delay["boss_dps"] == r_short_zero["boss_dps"]

    # Over 20s with recast_s=30s (1 cast only): finite 8.2s duration yields strictly less DPS than permanent 60s dur
    # and strictly more than 0s dur!
    r_finite = _run_ew(window_s=20.0, ew_delay=1.5, ew_dur=8.2, recast_s=30.0)
    r_perm = _run_ew(window_s=20.0, ew_delay=0.0, ew_dur=60.0, recast_s=30.0)
    r_none = _run_ew(window_s=20.0, ew_delay=1.5, ew_dur=0.0, recast_s=30.0)
    assert r_none["boss_dps"] < r_finite["boss_dps"] < r_perm["boss_dps"]


def test_mana_remnants_blazing_crit_ancestral_call2_regular_flask_and_mana_on_kill_cpp_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bit-exact 0.0 Py vs C++17 parity and Priority-1 mechanics for Mana Remnants, Blazing Critical, Ancestral Call II, Ultimate Mana Flask, and Recover Mana on Kill."""
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    from sebbuild_poe2.core import jewel_engine as je
    from sebbuild_poe2.invoker import sim_base as v10

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    base_late = copy.deepcopy(doc["late"])

    def _run_both(rec: dict[str, Any], label: str, *, tmap: dict[str, str] | None = None) -> dict[str, Any]:
        _set_all_flags(monkeypatch, False)
        r_py = inv_opt._eval_endgame_record_on_tmap(rec, "late", tmap, detailed=True, skip_diagnostics=False)
        _set_all_flags(monkeypatch, True)
        r_cpp = inv_opt._eval_endgame_record_on_tmap(rec, "late", tmap, detailed=True, skip_diagnostics=False)
        assert r_py is not None and r_cpp is not None, f"{label}: eval returned None"
        _assert_bit_exact(r_py, r_cpp, label)
        return r_py

    # 1. Exact GGPK Lv20 20Q Mana Remnants constant check (281 + 40 = 321, 1.5x overflow)
    assert v10.MANA_REMNANTS_GLOBE_TABLE[20] == 281.0
    assert v10.MANA_REMNANTS_GLOBE_TABLE[20] + 20 * v10.MANA_REMNANTS_QUAL_PER_PCT == 321.0
    assert v10.MANA_REMNANTS_OVERFLOW_MULT == 1.5

    # 2. Mana Remnants 3-support vs 1-support vs 0-support vs Elemental Focus anti-synergy (0.0 Py vs C++ delta)
    # Strip Oath of the Brotherhood (20677) and Lucid Dreaming (52395) so this test isolates
    # Harmonic Remnants II + Abundant Remnants II + Remnant Potency support scaling cleanly.
    base_late_mr = {
        **base_late,
        "ascendancy": "invoker",
        "asc_nodes": ["9994", "23415", "8143"],
        "asc_overrides": {"use_grace": True},
        "herald_mode": "ice",
        "itb_supports": [],
        "archon_supports": [],
        "use_withering_presence": False,
        "jewel_base_nodes": [n for n in base_late.get("jewel_base_nodes", base_late["nodes"]) if str(n) != "20677"],
        "nodes": [n for n in base_late["nodes"] if str(n) != "20677"],
    }
    mr_3 = _run_both(
        {
            **base_late_mr,
            "use_mana_remnants": True,
            "mana_remnants_supports": ["Remnant Potency", "Abundant Remnants II", "Harmonic Remnants II"],
            "use_lavianga": False,
        },
        "mana_remnants_3sup",
    )
    mr_1 = _run_both(
        {
            **base_late_mr,
            "use_mana_remnants": True,
            "mana_remnants_supports": ["Remnant Potency"],
            "use_lavianga": False,
        },
        "mana_remnants_1sup",
    )
    # Direct 0-support eval_v7_build check (empty tuple bypasses default 3-support fill)
    _n0, _kw0 = inv_opt._canonical_endgame_eval_kwargs(
        {**base_late_mr, "use_mana_remnants": True, "use_lavianga": False}, "late", travel_map=None, detailed=True
    )
    _kw0["mana_remnants_supports"] = ()
    mr_0 = v7sim.eval_v7_build(_n0, **_kw0)
    assert mr_0 is not None
    assert mr_3["sustain"]["mana_remnants_active"] is True
    assert mr_3["sustain"]["mana_remnants_gain_per_spawn"] > mr_1["sustain"]["mana_remnants_gain_per_spawn"] * 1.4
    assert mr_1["sustain"]["mana_remnants_gain_per_spawn"] > mr_0["sustain"]["mana_remnants_gain_per_spawn"] * 1.2
    assert mr_3["sustain"]["boss_remnant_ecl_mps"] > mr_1["sustain"]["boss_remnant_ecl_mps"] * 1.3
    assert mr_3["sustain"]["reg_flask_active"] is True
    assert mr_3["sustain"]["reg_flask_steady_mps"] > 0.0

    # Strict Elemental Ailment gate: Elemental Focus on SA with no EE -> 0 Elemental Ailments -> 0.0 Boss Remnants!
    sa_ef = ["Close Combat II", "Execute II", "Concentrated Area", "Elemental Armament II", "Elemental Focus"]
    mr_ef = _run_both(
        {
            **base_late_mr,
            "ring_original_sin": False,
            "belt_cowards_legacy": False,
            "gear_suffix_profile": "balanced+dex_gloves",
            "use_whirling_blades": False,
            "use_wb_glory_battery": False,
            "use_blade_vortex": False,
            "clear_skill_mode": "blade_of_night",
            "asc_nodes": None,
            "asc_overrides": {**dict(base_late.get("asc_overrides") or {}), "use_ee": False},
            "use_mana_remnants": True,
            "mana_remnants_supports": ["Remnant Potency", "Abundant Remnants II", "Harmonic Remnants II"],
            "sa_supports_override": list(sa_ef),
            "supports_list": list(sa_ef),
            "use_lavianga": False,
        },
        "mana_remnants_ele_focus_zero_ailment",
    )
    assert mr_ef["sustain"]["boss_remnant_norm_mps"] == 0.0
    assert mr_ef["sustain"]["boss_remnant_ecl_mps"] == 0.0

    # 3. Blazing Critical on Shroud: 0% cost mult, live 5.0s +15% Extra Fire -> strictly boosts Boss DPS, 0.0 C++ delta
    us_no_bc = {**dict(base_late.get("utility_supports") or {}), "shroud_blazing_crit": False}
    us_bc = {**dict(base_late.get("utility_supports") or {}), "shroud_blazing_crit": True}
    r_no_bc = _run_both({**base_late, "utility_supports": us_no_bc}, "shroud_no_blazing_crit")
    r_bc = _run_both({**base_late, "utility_supports": us_bc}, "shroud_blazing_crit")
    assert r_no_bc["conditional_uptimes"]["blazing_critical_uptime"] == 0.0
    assert 0.005 < r_bc["conditional_uptimes"]["blazing_critical_uptime"] < 0.90
    assert r_bc["sustain"]["shroud_cost"] == r_no_bc["sustain"]["shroud_cost"]
    assert r_bc["offense"]["sustained_boss_dps"] > r_no_bc["offense"]["sustained_boss_dps"]

    # 4. Ancestral Call II on Blade of Night: Clear spirit echoes boost Clear DPS with ZERO single-target boss shotgunning!
    bon_no_ac = ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Elemental Focus"]
    bon_ac2 = ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Elemental Focus", "Ancestral Call II"]
    base_late_ac = {
        **base_late,
        "ascendancy": "invoker",
        "asc_nodes": ["9994", "23415", "8143"],
        "asc_overrides": {"use_grace": True},
        "bon_quality": 20,
        "ring_original_sin": False,
        "belt_cowards_legacy": False,
        "gear_suffix_profile": "balanced+dex_gloves",
        "use_wb_glory_battery": False,
        "use_blasphemy_curse": False,
        "blasphemy_curse": None,
        "use_frozen_spite": False,
        "extra_spirit_buff": "none",
    }
    r_no_ac = _run_both(
        {
            **base_late_ac,
            "clear_skill_mode": "blade_of_night",
            "bon_supports_override": bon_no_ac,
            "bon_supports": bon_no_ac,
        },
        "bon_no_ancestral_call2",
    )
    r_ac2 = _run_both(
        {
            **base_late_ac,
            "clear_skill_mode": "blade_of_night",
            "bon_supports_override": bon_ac2,
            "bon_supports": bon_ac2,
        },
        "bon_with_ancestral_call2",
    )
    assert r_ac2["offense"]["sustained_boss_dps"] == r_no_ac["offense"]["sustained_boss_dps"]
    assert r_ac2["clearing"]["clear_dps"] > r_no_ac["clearing"]["clear_dps"]

    # 5. Recover Mana on Kill (Time-Lost Sapphire 'of Osmosis'): Clear-only (ZERO effect on single-target Boss sustain!)
    mok_tier = "late"
    mok_base = base_late
    socks = sorted([str(n) for n in mok_base["nodes"] if str(n) in v10.JEWEL_NODES], key=int)
    if not socks:
        mok_tier = "chase"
        mok_base = copy.deepcopy(doc["chase"])
        socks = sorted([str(n) for n in mok_base["nodes"] if str(n) in v10.JEWEL_NODES], key=int)
    assert socks, "Expected at least one allocated jewel socket for Mana-on-Kill test"
    geom = je.get_default_geometry()
    # Pick socket with the most allocated notables in large radius so 'of Osmosis' grants >= 1% Mana on Kill
    s0 = max(
        socks,
        key=lambda sid: sum(
            1
            for n in geom.nodes_in_circle(sid, "large", include_small=False, include_notable=True)
            if n in set(mok_base["nodes"])
        ),
    )
    other_socks = [s for s in socks if s != s0]
    jw_empty = [
        je.TimeLostJewel(base_type="Sapphire", socket_nid=s0, radius_tier="large", notable_grants=()),
        *[je.StandardRareJewel(base_type="Sapphire", mods=(), socket_nid=s) for s in other_socks],
    ]
    jw_mok = [
        je.TimeLostJewel(
            base_type="Sapphire",
            socket_nid=s0,
            radius_tier="large",
            notable_grants=(
                je.TimeLostGrant(
                    "recover_mana_on_kill",
                    1.0,
                    "suffix",
                    "notable",
                    name="of Osmosis",
                    mod_family="ManaGainedOnKillPercentage",
                ),
            ),
        ),
        *[je.StandardRareJewel(base_type="Sapphire", mods=(), socket_nid=s) for s in other_socks],
    ]
    mok_bon = ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Rapid Attacks II", "Execute II"]
    mok_common = {
        **mok_base,
        "use_mana_remnants": False,
        "use_lavianga": False,
        "clear_skill_mode": "blade_of_night",
        "bon_supports": list(mok_bon),
        "bon_supports_override": list(mok_bon),
        "use_wb_glory_battery": False,
        "shroud_gem_lv_cap": None,
        "clarity_tier": 0,
        "amulet_anoint": "Celestial Concoction",
        "campaign_choices": {**dict(mok_base.get("campaign_choices") or {}), "venom_draught": "clarity"},
        "gear_suffix_profile": "balanced+dex_gloves",
        "ring_original_sin": False,
        "belt_cowards_legacy": False,
    }
    mok_common.pop("travel_map", None)
    rec_no_mok = {**mok_common, "jewel_loadout": [v7sim.serialize_jewel(j) for j in jw_empty]}
    rec_mok = {**mok_common, "jewel_loadout": [v7sim.serialize_jewel(j) for j in jw_mok]}
    _set_all_flags(monkeypatch, False)
    r_no_mok_py = inv_opt._eval_endgame_record_on_tmap(
        rec_no_mok, mok_tier, None, detailed=True, skip_diagnostics=False
    )
    _set_all_flags(monkeypatch, True)
    r_no_mok = inv_opt._eval_endgame_record_on_tmap(rec_no_mok, mok_tier, None, detailed=True, skip_diagnostics=False)
    assert r_no_mok_py is not None and r_no_mok is not None
    _assert_bit_exact(r_no_mok_py, r_no_mok, "no_mana_on_kill_jewel")
    _set_all_flags(monkeypatch, False)
    r_mok_py = inv_opt._eval_endgame_record_on_tmap(rec_mok, mok_tier, None, detailed=True, skip_diagnostics=False)
    _set_all_flags(monkeypatch, True)
    r_mok = inv_opt._eval_endgame_record_on_tmap(rec_mok, mok_tier, None, detailed=True, skip_diagnostics=False)
    assert r_mok_py is not None and r_mok is not None
    _assert_bit_exact(r_mok_py, r_mok, "with_mana_on_kill_sapphire_jewel")
    assert r_no_mok["sustain"]["mana_on_kill_pct"] == 0.0
    assert r_mok["sustain"]["mana_on_kill_pct"] >= 2.0
    assert r_mok["sustain"]["boss_oom_events"] == r_no_mok["sustain"]["boss_oom_events"]
    assert r_mok["offense"]["sustained_boss_dps"] == r_no_mok["offense"]["sustained_boss_dps"]
    assert r_mok["sustain"]["clear_min_mana_pct"] > r_no_mok["sustain"]["clear_min_mana_pct"] + 5.0


def test_pr88_review_fixes_priority1_mechanics_and_cpp_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression suite for PR #88 review fixes:
    1. Ancestral Call II Echo 50% less damage (`Keywords.txt:7822-7825`)
    2. Off-pack Shroud previous-location Shade does NOT award clear Blazing Critical (`Shroud.txt:47-82`)
    3. Blazing Critical applies globally to Elemental Expression (Boss & Clear) and Grasp of Darkness (`sup_int.lua:920-950`)
    4. Multiplicative Abundant flask recovery (`310 * 1.20 * 1.60 = 595.2`, `Item.lua:2810`, `ModFlask.lua:38`) + Priority-1 kill charges (`0.5/2.0/10.0`)
    5. Mana Remnants priced as Uncut Spirit Gem (`budget.py`) & clean low-prob proc / ordinary Clear Chill + ailment expiry
    All verified with bit-exact 0.0 Python vs C++17 parity.
    """
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    from sebbuild_poe2.invoker import budget as inv_budget
    from sebbuild_poe2.invoker import sim_base as v10

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    base_late = copy.deepcopy(doc["late"])

    def _run_both(rec: dict[str, Any], label: str, *, tier: str = "late") -> dict[str, Any]:
        _set_all_flags(monkeypatch, False)
        r_py = inv_opt._eval_endgame_record_on_tmap(rec, tier, None, detailed=True, skip_diagnostics=False)
        _set_all_flags(monkeypatch, True)
        r_cpp = inv_opt._eval_endgame_record_on_tmap(rec, tier, None, detailed=True, skip_diagnostics=False)
        assert r_py is not None and r_cpp is not None, f"{label}: eval returned None"
        _assert_bit_exact(r_py, r_cpp, label)
        return r_py

    # 1. Off-pack Shroud approach (`(0, -entry_dist - 3.0)`) does NOT award clear Blazing Critical on standard packs,
    #    while still boosting Boss DPS AND Boss Elemental Expression (Attack)!
    us_no_bc = {**dict(base_late.get("utility_supports") or {}), "shroud_blazing_crit": False}
    us_bc = {**dict(base_late.get("utility_supports") or {}), "shroud_blazing_crit": True}
    bon_plain = ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Rapid Attacks II", "Ice Bite II"]
    r_no_bc = _run_both(
        {
            **base_late,
            "utility_supports": us_no_bc,
            "clear_skill_mode": "blade_of_night",
            "bon_supports": list(bon_plain),
            "bon_supports_override": list(bon_plain),
        },
        "pr88_shroud_offpack_no_bc",
    )
    r_bc = _run_both(
        {
            **base_late,
            "utility_supports": us_bc,
            "clear_skill_mode": "blade_of_night",
            "bon_supports": list(bon_plain),
            "bon_supports_override": list(bon_plain),
        },
        "pr88_shroud_offpack_with_bc",
    )
    # Standard pack enemies sit within ~1.8m of (0,0), while Shroud's previous location is (0, -entry - 3.0) (> 2.5m away).
    assert r_bc["clearing"]["clear_dps"] == r_no_bc["clearing"]["clear_dps"]
    assert r_bc["offense"]["sustained_boss_dps"] > r_no_bc["offense"]["sustained_boss_dps"]
    # When EE is active (Invoker has 52448 Elemental Expression), Blazing Critical strictly increases Boss EE DPS!
    if "52448" in set(base_late.get("asc_nodes") or ()):
        assert r_bc["offense"]["ee_boss_dps"] > r_no_bc["offense"]["ee_boss_dps"]

    # 2. Direct C++17 unit checks on PackClearInput for:
    #    (a) Ancestral Call II Echo deals EXACTLY 50% less damage (0.50x) to echoed target
    #    (b) Blazing Critical boosts Clear Grasp of Darkness & Clear Elemental Expression
    #    (c) Priority-1 kill flask charges: 0.5 white / 2.0 magic / 10.0 rare
    tmpl_2, n_t2 = ca.pack_enemy_template((("rare", 10.0, 4.0, 0.0, 0.0), ("white", 10.0, 1.0, 2.2, 0.0)))
    base_pc_kw = {
        "n_tmpl": n_t2,
        "tmpl_cap": n_t2,
        "max_pack_swings": 1,
        "clear_mode": 1,  # blade_of_night
        "herald_mode": 0,
        "reset_mode": 2,
        "record_shared_ledgers": 0,
        "ho_chayula_active": 0,
        "ring_polcirkeln": 0,
        "has_wither_disint": 0,
        "compensated_sum": 1,
        "has_crescendo2": 0,
        "sa_has_lunaris": 0,
        "sa_can_ailment": 1,
        "player_low_life": 0,
        "has_celestial": 0,
        "freeze_dmg_scale": 1.0,
        "chill_eff_frac": 0.5,
        "chill_min_mag": 0.05,
        "shock_chance_mult_c": 1.0,
        "leech_hit_cap": 40000.0,
        "leech_res_mod": 1.0,
        "base_mana_regen_pct_per_s": 0.04,
        "conflux_ele_more": 1.0,
        "mana_max": 1000.0,
        "regen_mult_high": 1.0,
        "regen_mult_low": 1.0,
        "flask_rate_high": 0.0,
        "flask_rate_low": 0.0,
        "lav_base_mps": 0.0,
        "flask_rec_inc_tot": 0.0,
        "tot_mreg_pct": 0.0,
        "keystone_mana_rec_mult": 1.0,
        "leech_frac": 0.0,
        "leech_amount_mult": 1.0,
        "instant_leech_frac": 0.0,
        "cl_mon_life": 1000.0,
        "cl_ail_th": 1000.0,
        "cl_poise_th": 1000.0,
        "cl_frz_mult_base": 1.0,
        "chill_mag_mult": 1.0,
        "shock_chance_mult": 1.0,
        "fire_res_mult_clear": 0.75,
        "clear_hit_chance": 1.0,
        "player_base_move_mps": 5.0,
        "melee_reach_m": 1.25,
        "shade_echo_delay_s": 0.06,
        "remnant_pickup_rate": 0.5,
        "remnant_max_collect": 2.0,
        "hp_scale": 1.0,
        "coord_scale": 1.0,
        "freeze_threshold_scale": 1.0,
        "entry_dist_m": 0.0,
        "clear_travel_dt": 0.5,
        "clear_shroud_dt": 0.2,
        "shroud_cost": 10.0,
        "shroud_cd": 4.0,
        "shroud_max_uses_cl": 0,
        "max_dark": 30.0,
        "dark_more": 1.0,
        "dark_eff_factor": 1.0,
        "dark_tort_dmg_scale": 1.0,
        "shades_total": 0,
        "shade_dur": 4.0,
        "shroud_shade_dur": 4.0,
        "bon_present": 1,
        "bon_can_ail": 1,
        "bon_has_ice_bite2": 0,
        "bon_has_execute2": 0,
        "bon_has_execute3": 0,
        "bon_has_momentum": 0,
        "bon_frz_more": 1.0,
        "bon_cost": 10.0,
        "bon_dt_amb": 0.5,
        "bon_dt_norm": 0.5,
        "r_bon_amb_m": 1.0,
        "r_bon_norm_m": 1.0,
        "r_grasp_m": 3.0,
        "bon_amb_1w_base": 1000.0,
        "bon_amb_1w_ib_base": 1000.0,
        "bon_amb_c_base": 0.0,
        "bon_amb_c_ib_base": 0.0,
        "bon_amb_p_base": 0.0,
        "bon_amb_l_base": 0.0,
        "bon_norm_1": 1000.0,
        "bon_norm_1_ib": 1000.0,
        "bon_norm_c": 0.0,
        "bon_norm_c_ib": 0.0,
        "bon_norm_p": 0.0,
        "bon_norm_l": 0.0,
        "bon_pc_amb": 1.0,
        "bon_pc_norm": 1.0,
        "cl_grasp_hit_val": 500.0,
        "cl_grasp_hit_ib_val": 500.0,
        "cl_grasp_cold_val": 0.0,
        "cl_grasp_cold_ib_val": 0.0,
        "cl_grasp_hit_blaz_val": 750.0,
        "cl_grasp_hit_ib_blaz_val": 750.0,
        "cl_grasp_cold_blaz_val": 0.0,
        "cl_grasp_cold_ib_blaz_val": 0.0,
        "use_ee": 1,
        "ee_cost": 0.0,
        "ee_cd_s": 0.2,
        "ee_clear_hit": 200.0,
        "ee_clear_hit_blaz": 300.0,
        "r_ee_m": 3.0,
        "cl_freeze_dur_s": 4.0,
        "cl_chill_dur_s": 8.0,
        "cl_shock_dur_s": 8.0,
        "tmpl": tmpl_2,
    }
    _pc_extra = {
        "ho_chayula_active": False,
        "pack_total_hp": 20000.0,
        "hp_scale": 1.0,
        "cl_mana": None,
        "paid_casts": None,
        "failed_casts": None,
        "mana_spend_by_skill": None,
        "tmpl_arr": tmpl_2,
    }
    out_no_anc = ca.run_pack_clear_cpp(ca.PackClearInput(**{**base_pc_kw, "bon_has_ancestral_call2": 0}), **_pc_extra)
    out_with_anc = ca.run_pack_clear_cpp(ca.PackClearInput(**{**base_pc_kw, "bon_has_ancestral_call2": 1}), **_pc_extra)
    assert out_no_anc is not None and out_with_anc is not None
    # Each measured pack (4 packs) hits primary target for 1000.0; Ancestral Call II echoes onto enemy 2 for 50% (500.0)!
    # With 1.0s/pack across packs 0..5, AC II fires at t=0.5 (pack 0), t=3.5 (pack 3 -> 1st measured echo) => +500.0!
    anc_primary_delta = out_with_anc["cap_primary"] - out_no_anc["cap_primary"]
    assert anc_primary_delta == pytest.approx(500.0, abs=1e-6)

    # Blazing Critical on BoN (procs in-pack) strictly boosts Clear EE (200 -> 300) AND Clear Grasp (500 -> 750)!
    # With bon_norm_1=10000 (kills enemy 1 on swing 1), Grasp explodes onto enemy 2 at 500 vs 750 (x4 measured packs = 2000 vs 3000).
    out_no_blaz = ca.run_pack_clear_cpp(
        ca.PackClearInput(
            **{
                **base_pc_kw,
                "max_pack_swings": 1,
                "bon_norm_1": 10000.0,
                "bon_norm_1_ib": 10000.0,
                "bon_blazing_crit": 0,
                "blaz_tot_mult_amb": 1.0,
                "blaz_tot_mult_norm": 1.0,
            }
        ),
        **_pc_extra,
    )
    out_with_blaz = ca.run_pack_clear_cpp(
        ca.PackClearInput(
            **{
                **base_pc_kw,
                "max_pack_swings": 1,
                "bon_norm_1": 10000.0,
                "bon_norm_1_ib": 10000.0,
                "bon_blazing_crit": 1,
                "blaz_tot_mult_amb": 1.0,
                "blaz_tot_mult_norm": 1.0,
            }
        ),
        **_pc_extra,
    )
    assert out_no_blaz is not None and out_with_blaz is not None
    assert out_with_blaz["cap_ee"] > out_no_blaz["cap_ee"]
    assert out_no_blaz["cap_grasp"] == pytest.approx(2000.0, abs=1e-6)
    assert out_with_blaz["cap_grasp"] == pytest.approx(3000.0, abs=1e-6)

    # 3. Multiplicative Abundant flask recovery (`310 * 1.20 * 1.60 = 595.2` base) & Mana Remnants Spirit Gem pricing!
    assert v10.ULTIMATE_MANA_FLASK_BASE_MANA * (1.0 + v10.ULTIMATE_MANA_FLASK_QUAL_PCT / 100.0) * (
        1.0 + v10.ULTIMATE_MANA_FLASK_LOCAL_INC_PCT / 100.0
    ) == pytest.approx(595.2, abs=1e-9)
    assert "Mana Remnants" in inv_budget._SPIRIT_RESERVATION_SKILLS
    aud_mr = inv_b.audit_stage_budget_from_record(
        "late",
        {**base_late, "use_mana_remnants": True, "mana_remnants_supports": None, "use_lavianga": False},
        travel_map=None,
    )
    mr_lines = [row["name"] for row in aud_mr["verified_items"] if "Mana Remnants" in row["name"]]
    assert mr_lines and any("Uncut Spirit Gem" in s for s in mr_lines)
    flask_lines = [row["name"] for row in aud_mr["unknown_items"] if "Ultimate Mana Flask" in row["name"]]
    assert flask_lines and all("Abundant" in s and "Substantial" not in s for s in flask_lines)

    # Priority-1 monster-power kill flask charges (`Keywords.txt:945-952,1481-1491`: 0.5 white / 2.0 magic / 10.0 rare):
    # 2 enemies of rarity `rar` per pack, max_charges=10, use_charges=10, passive_cps=0, 300 mana/drink, bon_cost=310:
    # - White: 2 * 0.5 = 1.0 ch/pack (< 10 across packs) -> only 1 starting drink = 300.0 mana
    # - Magic: 2 * 2.0 = 4.0 ch/pack (hits 10 on pack 2 -> drinks on pack 3) -> 2 drinks = 600.0 mana
    # - Rare:  2 * 10.0 = 20.0 -> capped at 10.0 ch/pack (refills every pack; 11 completed drinks across 12 packs) = 3300.0 mana
    from sebbuild_poe2.core import sustain_combat as _sc

    def _flask_eff_depleted(rar: str) -> float:
        t2, n2 = ca.pack_enemy_template(((rar, 1.0, 1.0, 0.0, 0.0), (rar, 1.0, 1.0, 0.2, 0.0)))
        led = _sc.LeechSustainLedger(pool_max=1000.0)
        res_f = ca.run_pack_clear_cpp(
            ca.PackClearInput(
                **{
                    **base_pc_kw,
                    "n_tmpl": n2,
                    "tmpl_cap": n2,
                    "record_shared_ledgers": 1,
                    "max_pack_swings": 1,
                    "bon_norm_1": 5000.0,
                    "bon_norm_1_ib": 5000.0,
                    "bon_cost": 310.0,
                    "mana_max": 1000.0,
                    "regen_mult_high": 0.0,
                    "regen_mult_low": 0.0,
                    "reg_flask_active": 1,
                    "reg_flask_max_charges": 10.0,
                    "reg_flask_use_charges": 10.0,
                    "reg_flask_dur_s": 0.5,
                    "reg_flask_passive_cps": 0.0,
                    "reg_flask_mps": 600.0,
                    "flask_ch_gain_mult": 1.0,
                    "n_packs": 12,
                    "tmpl": t2,
                }
            ),
            ho_chayula_active=False,
            pack_total_hp=2000.0,
            hp_scale=1.0,
            cl_mana=led,
            paid_casts=None,
            failed_casts=None,
            mana_spend_by_skill=None,
            tmpl_arr=t2,
        )
        assert res_f is not None
        return float(led.total_flask_effective)

    f_white = _flask_eff_depleted("white")
    f_magic = _flask_eff_depleted("magic")
    f_rare = _flask_eff_depleted("rare")
    assert f_rare > f_magic > f_white
    assert f_white == pytest.approx(300.0, abs=1e-6)
    assert f_magic == pytest.approx(600.0, abs=1e-6)
    assert f_rare == pytest.approx(3300.0, abs=1e-6)

    # 4. Mana Remnants clear proc with ordinary Chill (WITHOUT Polcirkeln!) + low crit prob (< 0.20) + 0.0 Py/C++ parity
    r_ordinary_chill = _run_both(
        {
            **base_late,
            "use_mana_remnants": True,
            "mana_remnants_supports": None,
            "ring_polcirkeln": False,
            "use_lavianga": False,
        },
        "pr88_ordinary_chill_mana_remnants",
    )
    assert r_ordinary_chill["sustain"]["mana_remnants_active"] is True
    assert r_ordinary_chill["sustain"]["reg_flask_active"] is True
    # Exact multiplicative base (595.2) exceeds additive (558.0) -> steady_mps >= 0.25/10 * 595.2 = 14.88 before global mods
    assert r_ordinary_chill["sustain"]["reg_flask_steady_mps"] >= 14.88 - 1e-6


def test_clear_per_event_shock_expiration_and_grace_public_comparison_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Per-event Shock expiration (`Keywords.txt:574-587`: 8s per independent Shock) in both BoN and SA clear paths
    (exact t=0s, 5s, 10s 50% Shock -> 5.00, 7.50, 7.50 mana, NOT 8.75), bit-exact 0.0 Py vs C++17 parity over >8s
    clear Shock timelines, and `_record_uses_grace` gating on `public_build_comparison`.
    """
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    from sebbuild_poe2.core import mechanics as _mech
    from sebbuild_poe2.core import sustain_combat as _sc

    # 1. Exact t=0s, 5s, 10s 50% Shock scenario (`cl_shock_dur_s=8.0`, `mr_gain_per_spawn=10.0`, `mr_crit_cd_s=2.0`, 12 packs):
    #    - Blade of Night (1, 1, 1 hits): 5.00 + 7.50 + 7.50 = 20.00/pack (x12 = 240.0 -> cur=1440.0; NOT buggy 1455.0!)
    #    - Shadow Assault (2, 1, 2 hits): 7.50 + 8.75 + 8.75 = 25.00/pack (x12 = 300.0 -> cur=1500.0; NOT buggy 1511.25!)
    t_mob, n_mob = ca.pack_enemy_template((("rare", 100.0, 1.0, 0.0, 0.0),))
    for mode_id, mode_lbl, expected_cur in ((1, "blade_of_night", 1440.0), (0, "shadow_assault", 1500.0)):
        led = _sc.LeechSustainLedger(pool_max=3000.0)
        inp = ca.PackClearInput(
            n_tmpl=n_mob,
            tmpl_cap=n_mob,
            max_pack_swings=3,
            clear_mode=mode_id,
            herald_mode=0,
            reset_mode=2,
            record_shared_ledgers=1,
            ho_chayula_active=0,
            ring_polcirkeln=0,
            has_wither_disint=0,
            compensated_sum=1,
            has_crescendo2=0,
            sa_has_lunaris=0,
            sa_can_ailment=1,
            player_low_life=0,
            has_celestial=0,
            freeze_dmg_scale=1.0,
            chill_eff_frac=0.5,
            chill_min_mag=0.05,
            shock_chance_mult_c=0.25,
            leech_hit_cap=40000.0,
            leech_res_mod=1.0,
            base_mana_regen_pct_per_s=0.04,
            conflux_ele_more=1.0,
            mana_max=3000.0,
            regen_mult_high=0.0,
            regen_mult_low=0.0,
            flask_rate_high=0.0,
            flask_rate_low=0.0,
            lav_base_mps=0.0,
            flask_rec_inc_tot=0.0,
            tot_mreg_pct=0.0,
            keystone_mana_rec_mult=1.0,
            leech_frac=0.0,
            leech_amount_mult=1.0,
            instant_leech_frac=0.0,
            cl_mon_life=10000.0,
            cl_ail_th=1000.0,
            cl_poise_th=1000000.0,
            cl_frz_mult_base=1.0,
            chill_mag_mult=1.0,
            shock_chance_mult=1.0,
            fire_res_mult_clear=0.75,
            clear_hit_chance=1.0,
            player_base_move_mps=5.0,
            melee_reach_m=1.25,
            shade_echo_delay_s=0.06,
            remnant_pickup_rate=0.5,
            remnant_max_collect=2.0,
            hp_scale=1.0,
            coord_scale=1.0,
            freeze_threshold_scale=1.0,
            entry_dist_m=0.0,
            clear_travel_dt=5.0,
            clear_shroud_dt=0.2,
            shroud_cost=10.0,
            shroud_cd=4.0,
            shroud_max_uses_cl=0,
            max_dark=30.0,
            dark_more=1.0,
            dark_eff_factor=1.0,
            dark_tort_dmg_scale=1.0,
            shades_total=0,
            shade_dur=4.0,
            shroud_shade_dur=4.0,
            bon_present=1,
            bon_can_ail=1,
            bon_has_ice_bite2=0,
            bon_has_execute2=0,
            bon_has_execute3=0,
            bon_has_momentum=0,
            bon_frz_more=1.0,
            bon_cost=50.0,
            bon_dt_amb=5.0,
            bon_dt_norm=5.0,
            r_bon_amb_m=2.0,
            r_bon_norm_m=2.0,
            r_grasp_m=2.0,
            bon_amb_1w_base=100.0,
            bon_amb_1w_ib_base=100.0,
            bon_amb_c_base=0.0,
            bon_amb_c_ib_base=0.0,
            bon_amb_p_base=0.0,
            bon_amb_l_base=2000.0,
            bon_norm_1=100.0,
            bon_norm_1_ib=100.0,
            bon_norm_c=0.0,
            bon_norm_c_ib=0.0,
            bon_norm_p=0.0,
            bon_norm_l=2000.0,
            bon_pc_amb=1.0,
            bon_pc_norm=1.0,
            sa_cost=50.0,
            clear_sa_dt_nonfinal=5.0,
            clear_sa_dt_final=5.0,
            clear_shade_dt=0.5,
            r_sa_m=2.0,
            w_sa_dash_m=2.0,
            anc_clear_mult=1.0,
            clear_hit_amb=100.0,
            clear_phys_amb=0.0,
            clear_l_amb=2000.0,
            clear_c_amb=0.0,
            clear_pc_amb=1.0,
            clear_hit_norm=100.0,
            clear_phys_norm=0.0,
            clear_l_norm=2000.0,
            clear_c_norm=0.0,
            clear_pc_norm=1.0,
            clear_shade_hit=0.0,
            clear_shade_c=0.0,
            use_ee=0,
            mr_active=1,
            mr_gain_per_spawn=10.0,
            mr_crit_cd_s=2.0,
            mr_kill_chance=0.25,
            mr_overflow_mult=1.5,
            reg_flask_active=0,
            cl_freeze_dur_s=4.0,
            cl_chill_dur_s=8.0,
            cl_shock_dur_s=8.0,
            n_packs=12,
            tmpl=t_mob,
        )
        res = ca.run_pack_clear_cpp(
            inp,
            ho_chayula_active=False,
            pack_total_hp=1_000_000.0,
            hp_scale=1.0,
            cl_mana=led,
            paid_casts=None,
            failed_casts=None,
            mana_spend_by_skill=None,
            tmpl_arr=t_mob,
        )
        assert res is not None, mode_lbl
        assert led.cur == pytest.approx(expected_cur, abs=1e-9), f"{mode_lbl}: got {led.cur}"

    # 2. Full end-to-end Python vs C++17 0.0 parity over >8s multi-Shock clear packs (both BoN and SA)!
    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(doc)
    base_late = copy.deepcopy(doc["late"])
    base_late["ring_original_sin"] = False
    base_late["belt_cowards_legacy"] = False
    base_late["gear_suffix_profile"] = "balanced+dex_gloves"
    base_late["use_whirling_blades"] = False
    base_late["use_wb_glory_battery"] = False
    base_late["use_blade_vortex"] = False
    base_late["clear_skill_mode"] = "blade_of_night"
    with monkeypatch.context() as mp_sh:
        # High mob HP + high ailment threshold so mobs survive >8s and Shock probability stays strictly interior (0 < p < 1)
        mp_sh.setattr(_mech, "MONSTER_LIFE_TABLE", tuple(x * 80 for x in _mech.MONSTER_LIFE_TABLE))
        mp_sh.setattr(
            _mech, "MONSTER_AILMENT_THRESHOLD_TABLE", tuple(x * 15 for x in _mech.MONSTER_AILMENT_THRESHOLD_TABLE)
        )
        mp_sh.setattr(
            _mech, "MONSTER_POISE_THRESHOLD_TABLE", tuple(x * 500 for x in _mech.MONSTER_POISE_THRESHOLD_TABLE)
        )
        for csm in ("blade_of_night", "shadow_assault"):
            bon_s = ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Rapid Attacks II"]
            rec_sh = {
                **base_late,
                "clear_skill_mode": csm,
                "use_mana_remnants": True,
                "mana_remnants_supports": None,
                "use_lavianga": False,
                "bon_supports": list(bon_s),
                "bon_supports_override": list(bon_s),
            }
            _set_all_flags(monkeypatch, False)
            r_py = inv_opt._eval_endgame_record_on_tmap(rec_sh, "late", tmaps[9], detailed=True, skip_diagnostics=False)
            _set_all_flags(monkeypatch, True)
            r_cpp = inv_opt._eval_endgame_record_on_tmap(
                rec_sh, "late", tmaps[9], detailed=True, skip_diagnostics=False
            )
            assert r_py is not None and r_cpp is not None
            _assert_bit_exact(r_py, r_cpp, f"clear_per_event_shock_{csm}")

    # 3. Verify `Lead me through Grace` gating in shipped `public_build_comparison` matches `_record_uses_grace`!
    se = doc["search_evidence"]
    for tk in ("early", "mid", "late", "chase"):
        uses_g = inv_opt._record_uses_grace(doc[tk])
        pbc = se[tk]["ladder_support_benchmark"]["public_build_comparison"]
        assert pbc["our_setup"]["uses_lead_me_through_grace"] is uses_g
        cyc_txt = next(r["comparison"] for r in pbc["references"] if "Cyclone" in r["source"])
        if uses_g:
            assert "uses Lead me through Grace" in cyc_txt
        else:
            assert "without Lead me through Grace" in cyc_txt
            assert "uses Lead me through Grace" not in cyc_txt


def test_deep_audit_volatile_shades_cost_shroud_cap_and_parity(monkeypatch):
    """P0 #1: Volatile Shades 1.20x Shroud mana multiplier + independent Shroud raw level cap (0.0 Python vs C++17 parity)."""
    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(doc)
    base_late = copy.deepcopy(doc["late"])
    base_late["ring_original_sin"] = False
    base_late["belt_cowards_legacy"] = False
    base_late["gear_suffix_profile"] = "balanced+dex_gloves"
    base_late["use_whirling_blades"] = False
    base_late["use_wb_glory_battery"] = False
    base_late["use_blade_vortex"] = False
    base_late["clear_skill_mode"] = "blade_of_night"

    rec_no_vol = {**base_late, "use_volatile_shades": False, "shroud_gem_lv_cap": None}
    rec_vol_full = {**base_late, "use_volatile_shades": True, "shroud_gem_lv_cap": None}
    rec_vol_cap4 = {**base_late, "use_volatile_shades": True, "shroud_gem_lv_cap": 4}

    _set_all_flags(monkeypatch, True)
    r_no_vol = inv_opt._eval_endgame_record_on_tmap(rec_no_vol, "late", tmaps[9], detailed=True)
    r_vol_full = inv_opt._eval_endgame_record_on_tmap(rec_vol_full, "late", tmaps[9], detailed=True)
    r_vol_cap4_cpp = inv_opt._eval_endgame_record_on_tmap(rec_vol_cap4, "late", tmaps[9], detailed=True)
    _set_all_flags(monkeypatch, False)
    r_vol_cap4_py = inv_opt._eval_endgame_record_on_tmap(rec_vol_cap4, "late", tmaps[9], detailed=True)
    _set_all_flags(monkeypatch, True)

    assert r_no_vol and r_vol_full and r_vol_cap4_cpp and r_vol_cap4_py
    # Volatile Shades adds exact 1.20x cost multiplier on Shroud
    assert r_vol_full["sustain"]["shroud_cost"] > r_no_vol["sustain"]["shroud_cost"] * 1.15
    # Independent Shroud raw cap Lv4 reduces both Shroud mana cost AND Shroud Volatile Shades explosion scaling honestly
    assert r_vol_cap4_cpp["shroud_raw_lv"] == 4
    assert r_vol_cap4_cpp["sustain"]["shroud_cost"] < r_vol_full["sustain"]["shroud_cost"]
    assert r_vol_cap4_cpp["shroud_lv"] < r_vol_full["shroud_lv"]
    assert r_vol_cap4_cpp["monk_open_diag"]["shroud_volatile_pct"] < r_vol_full["monk_open_diag"]["shroud_volatile_pct"]
    _assert_bit_exact(r_vol_cap4_py, r_vol_cap4_cpp, "shroud_cap4_volatile_shades")

    # Builder skill_level_cap & Shroud tooltip reflect raw Lv4 cap
    assert inv_b.skill_level_cap(9, "Shroud", shroud_gem_lv_cap=4) == 4
    sbar_cap4 = inv_b.stage_skill_bar(9, res_stage=r_vol_cap4_cpp)
    shroud_note = next(note for nm, _sups, note in sbar_cap4 if nm == "Shroud")
    assert "KEEP AT LV4" in shroud_note and "STOP LEVELING FOR MANA" in shroud_note


def test_deep_audit_12pack_sustain_scattered_oom_and_mana_remnants_prob_cd(monkeypatch):
    """P1 #3 & #4: Extended 12-pack sustain, Scattered OOM/worst-layout min mana, & probabilistic Mana Remnants CD (0.0 parity)."""
    from sebbuild_poe2.core import mechanics as _mech

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(doc)
    base_chase = copy.deepcopy(doc["chase"])

    # High-cost Shroud + Volatile Shades without Efficiency/cap stress: verify Python vs C++17 0.0 parity on 12-pack sustain & Scattered OOM
    us_stress = {**dict(base_chase.get("utility_supports") or {}), "shroud_eff": "none", "shroud_cdr": True}
    rec_stress = {
        **base_chase,
        "use_volatile_shades": True,
        "shroud_gem_lv_cap": None,
        "use_mana_remnants": True,
        "utility_supports": us_stress,
    }
    _set_all_flags(monkeypatch, False)
    r_py = inv_opt._eval_endgame_record_on_tmap(rec_stress, "chase", tmaps[10], detailed=True, skip_diagnostics=False)
    _set_all_flags(monkeypatch, True)
    r_cpp = inv_opt._eval_endgame_record_on_tmap(rec_stress, "chase", tmaps[10], detailed=True, skip_diagnostics=False)
    assert r_py and r_cpp
    _assert_bit_exact(r_py, r_cpp, "chase_12pack_sustain_and_mr_prob_cd")

    # Verify Mana Remnants probabilistic cooldown under fractional crit/ailment probability (Python vs C++17 0.0 parity)
    with monkeypatch.context() as mp_mr:
        mp_mr.setattr(
            _mech, "MONSTER_AILMENT_THRESHOLD_TABLE", tuple(x * 40 for x in _mech.MONSTER_AILMENT_THRESHOLD_TABLE)
        )
        mp_mr.setattr(
            _mech, "MONSTER_POISE_THRESHOLD_TABLE", tuple(x * 500 for x in _mech.MONSTER_POISE_THRESHOLD_TABLE)
        )
        rec_mr = {
            **doc["late"],
            "use_mana_remnants": True,
            "mana_remnants_supports": None,
        }
        _set_all_flags(monkeypatch, False)
        rm_py = inv_opt._eval_endgame_record_on_tmap(rec_mr, "late", tmaps[9], detailed=True, skip_diagnostics=False)
        _set_all_flags(monkeypatch, True)
        rm_cpp = inv_opt._eval_endgame_record_on_tmap(rec_mr, "late", tmaps[9], detailed=True, skip_diagnostics=False)
        assert rm_py and rm_cpp
        _assert_bit_exact(rm_py, rm_cpp, "mana_remnants_probabilistic_cd_late")
        assert rm_cpp["sustain"]["boss_remnant_norm_mps"] > 0.0 or rm_cpp["sustain"]["boss_remnant_ecl_mps"] > 0.0


def test_deep_audit_all_five_conditional_passives_and_parity(monkeypatch):
    """P1 #5: Verify Chakra of Thought, Preemptive Strike, In Your Face, Harmonic Generator, and Unbound Forces (0.0 parity)."""
    from sebbuild_poe2.invoker import sim_base as v10

    # 1. Exact parser isolation for all 5 passives
    assert v10.NODE_STATS["29306"] == {"mom_pct": 8.0, "as_not_low_mana": 15.0}
    assert v10.NODE_STATS["21380"] == {"opening_blow_crit_multi": 45.0}
    assert v10.NODE_STATS["57379"] == {"inc_melee_within_2m": 40.0}
    assert v10.NODE_STATS["40480"] == {"shock_mag_crit": 40.0}
    assert v10.NODE_STATS["64543"]["shock_dur_inc"] == 40.0
    assert v10.NODE_STATS["64543"]["shock_mag"] == 25.0

    # 2. Harmonic Generator (40480): ZERO bonus on non-crit hits (`p_hit_crit=0.0`), full bonus on 100% crit (`p_hit_crit=1.0`)
    ail_nc = v7sim.AilmentTracker(shock_val=0.20, shock_val_crit=0.28, shock_dur_mult=1.0)
    ail_nc.on_hit_group(0.0, n_hits=1, total_dmg=500_000.0, light_dmg=500_000.0, p_hit_crit=0.0)
    assert ail_nc.enemy_damage_taken_mult(1.0) == pytest.approx(1.20, abs=1e-9)

    ail_cr = v7sim.AilmentTracker(shock_val=0.20, shock_val_crit=0.28, shock_dur_mult=1.0)
    ail_cr.on_hit_group(0.0, n_hits=1, total_dmg=500_000.0, light_dmg=500_000.0, p_hit_crit=1.0)
    assert ail_cr.enemy_damage_taken_mult(1.0) == pytest.approx(1.28, abs=1e-9)

    # 3. Unbound Forces (64543): +40% Shock duration extends Shock from 8.0s -> 11.2s
    ail_uf = v7sim.AilmentTracker(shock_val=0.25, shock_val_crit=0.25, shock_dur_mult=1.40)
    ail_uf.on_hit_group(0.0, n_hits=1, total_dmg=500_000.0, light_dmg=500_000.0, p_hit_crit=1.0)
    assert ail_uf._shock_prob_fast(10.0) > 0.99
    assert ail_uf._shock_prob_fast(11.3) == 0.0

    # 4. End-to-end 0.0 Python vs C++17 parity with ALL 5 conditional passives active simultaneously (both BoN & SA clear!)
    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    extra_5 = ["29306", "21380", "57379", "40480", "64543"]
    base_late = copy.deepcopy(doc["late"])
    nodes_5 = sorted(set(base_late["nodes"]) | set(extra_5), key=int)
    for csm in ("blade_of_night", "shadow_assault"):
        rec_5 = {
            **base_late,
            "nodes": nodes_5,
            "jewel_base_nodes": nodes_5,
            "clear_skill_mode": csm,
            "use_wb_glory_battery": False,
            "belt_cowards_legacy": False,
            "ring_original_sin": False,
            "gear_suffix_profile": "balanced+dex_gloves",
            "amulet_anoint": "In Your Face",
        }
        _set_all_flags(monkeypatch, False)
        r5_py = inv_opt._eval_endgame_record_on_tmap(rec_5, "late", None, detailed=True, skip_diagnostics=False)
        _set_all_flags(monkeypatch, True)
        r5_cpp = inv_opt._eval_endgame_record_on_tmap(rec_5, "late", None, detailed=True, skip_diagnostics=False)
        assert r5_py and r5_cpp
        _assert_bit_exact(r5_py, r5_cpp, f"all_five_conditionals_{csm}")
        assert "chakra_as_uptime_clear" in r5_cpp["conditional_uptimes"]

    # 5. Chakra of Thought Clear independence: forcing Clear Low Mana drops Clear uptime without altering Boss uptime!
    rec_lo_cl = {
        **doc["late"],
        "nodes": sorted(set(doc["late"]["nodes"]) | {"29306"}, key=int),
        "jewel_base_nodes": sorted(set(doc["late"]["nodes"]) | {"29306"}, key=int),
        "use_volatile_shades": True,
        "clear_skill_mode": "blade_of_night",
        "use_wb_glory_battery": False,
        "bon_supports": [
            "Magnified Area II",
            "Elemental Armament II",
            "Close Combat II",
            "Rapid Attacks II",
            "Ancestral Call II",
        ],
        "bon_supports_override": [
            "Magnified Area II",
            "Elemental Armament II",
            "Close Combat II",
            "Rapid Attacks II",
            "Ancestral Call II",
        ],
        "shroud_gem_lv_cap": None,
        "utility_supports": {
            **dict(doc["late"].get("utility_supports") or {}),
            "shroud_eff": "none",
            "shroud_cdr": True,
        },
    }
    rec_lo_cl.pop("travel_map", None)
    _set_all_flags(monkeypatch, True)
    r_ch = inv_opt._eval_endgame_record_on_tmap(rec_lo_cl, "late", None, detailed=True)
    assert r_ch is not None
    assert r_ch["conditional_uptimes"]["chakra_as_uptime"] == 1.0
    assert r_ch["conditional_uptimes"]["chakra_as_uptime_clear"] < 1.0


def test_deep_audit_seething_flask_attrition_lv18_ek_and_charm_parity():
    """P0 #2 + P1 #7 + P2s: Seething flask GGPK lines, Attrition Lv18/20Q (57/27), EK no Cold Attunement, Chase charm count."""
    from sebbuild_poe2.invoker import budget as inv_budget
    from sebbuild_poe2.invoker import items as inv_items

    # 1. Seething Ultimate Life Flask has exact GGPK lines (NO 'Instant Recovery on Low Life')
    early_i = inv_items.build_v7_dagger_loadout("early")
    mid_i = inv_items.build_v7_dagger_loadout("mid")
    late_i = inv_items.build_v7_dagger_loadout("late")
    chase_i = inv_items.build_v7_dagger_loadout("chase", belt_mode="default")
    for st in (1, 7, 8, 9, 10):
        slots = inv_b.stage_gear_slots(st, early_i, mid_i, late_i, chase_i)
        lf = next(sl["additional_text"] for sl in slots if sl["inventory_id"] == "Flask1" and sl["slot_x"] == 0)
        assert "Low Life" not in lf and "Seething" in lf and "Instant Recovery" in lf

    # 2. Acts 4-5 Stealth Ethereal Knives never sockets ineffective Cold Attunement / Chaos Attunement
    for act in (4, 5):
        cb = v7sim.resolve_campaign_skill_bar_config(act, use_ethereal_knives=True, spirit_avail=100)
        assert cb is not None
        ek_sups = next(sups for nm, sups, _lv, _note in cb["skill_entries"] if nm == "Ethereal Knives")
        assert "Cold Attunement" not in ek_sups and "Chaos Attunement" not in ek_sups

    # 3. Chase Mageblood charm count parity in budget.py (3x Magic Charms: 2 Mageblood + 1 Kabala)
    aud = inv_budget.audit_stage_whole_build_budget(
        "chase",
        items=chase_i,
        jewels=(),
        sbar=[],
        skill_levels={},
        skill_qualities={},
        amulet_anoint=None,
        use_lavianga=True,
    )
    charm_entry = next(x for x in aud["unknown_items"] if x["category"] == "charm")
    assert charm_entry["name"].startswith("3x Magic Charms")


def test_round1_review_60pack_sustain_preemptive_harmonic_empty_replay_and_shock_nodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #90 Round-1 review regression suite (0.0 Python vs C++17 parity):
    1. 60-pack steady-state clear sustain (0 OOM, >=5% min mana across all 3 layouts) on ALL 4 shipped tiers.
    2. Preemptive Strike Boss Opening Blow (>95% HP) + C++ `_RARITY_MAP['unique'] == 3` parity on single unique mob.
    3. Harmonic Generator + Shock damage-taken multiplier in Clear (BoN & SA, 0.0 Py/C++ parity).
    4. Empty-start boss replay (`sim.py`) preserves `shroud_gem_lv_cap`.
    5. Shock-duration parser covers nodes 65248, 39752, 39050, 7777 + Act 3 Herald of Ash Lv5 alignment.
    """
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    from sebbuild_poe2.core import mechanics as _mech

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(doc)

    def _run_both(rec: dict[str, Any], tier: str, st_i: int, label: str, *, use_tmap: bool = True) -> dict[str, Any]:
        tm = tmaps[st_i] if use_tmap else None
        _set_all_flags(monkeypatch, False)
        r_py = inv_opt._eval_endgame_record_on_tmap(rec, tier, tm, detailed=True)
        _set_all_flags(monkeypatch, True)
        r_cpp = inv_opt._eval_endgame_record_on_tmap(rec, tier, tm, detailed=True)
        assert r_py is not None and r_cpp is not None, f"{label}: eval returned None"
        _assert_bit_exact(r_py, r_cpp, label)
        return r_cpp

    # 1. All 4 shipped endgame tiers pass 60-pack steady-state clear sustain with 0 OOM and >= 5% min mana (0.0 parity).
    for st_i, tier in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
        r = _run_both(doc[tier], tier, st_i, f"round1_60pack_{tier}")
        assert r["sustain"]["oom_events"] == 0, f"{tier}: OOM={r['sustain']['oom_events']}"
        assert r["sustain"]["clear_oom_events"] == 0, f"{tier}: clear OOM={r['sustain']['clear_oom_events']}"
        assert r["sustain"]["clear_min_mana_pct"] >= 5.0, f"{tier}: clear min mana={r['sustain']['clear_min_mana_pct']}"
        assert r["sustain"]["sustain_ok"] is True

    # 2. Preemptive Strike (21380) Boss Opening Blow (>95% HP) + C++ `_RARITY_MAP["unique"] == 3` parity!
    assert ca._RARITY_MAP["unique"] == 3
    ch_base = copy.deepcopy(doc["chase"])
    ch_base.pop("travel_map", None)
    bn = [n for n in ch_base["jewel_base_nodes"] if n not in ("21380", "40480")]
    ch_base["jewel_base_nodes"] = bn
    ch_base["nodes"] = sorted(set(bn) | set(ch_base.get("disconnected_nodes") or ()), key=int)
    r_no_pre = _run_both(ch_base, "chase", 10, "round1_no_preemptive")
    r_pre = _run_both(
        {**ch_base, "jewel_base_nodes": [*bn, "21380"], "nodes": sorted({*ch_base["nodes"], "21380"}, key=int)},
        "chase",
        10,
        "round1_with_preemptive",
    )
    assert r_pre["bossing"]["sustained_dps"] > r_no_pre["bossing"]["sustained_dps"]

    # Direct C++ `"unique"` Opening Blow threshold check (`_RARITY_MAP["unique"] == 3` -> 95% HP threshold, NOT 65%!):
    # On a single ("unique", 24.0, 4.0, 0.0, 0.0) mob with 24,000 HP and 2,000 base hit + 2.0x Opening Blow mult:
    # - Hit 1 (at 100% HP >= 95%): deals 4,000 -> leaves 20,000 HP (83.3% HP < 95%, > 65%!).
    # - Hit 2 (at 83.3% HP): MUST deal 2,000 (NO Opening Blow at 95% threshold; buggy rarity=0 -> 65% would deal 4,000!).
    t_uniq, n_uniq = ca.pack_enemy_template((("unique", 24.0, 4.0, 0.0, 0.0),))
    assert t_uniq[0].rarity == 3
    res_u = ca.run_pack_clear_cpp(
        ca.PackClearInput(
            n_tmpl=n_uniq,
            tmpl_cap=n_uniq,
            max_pack_swings=2,
            clear_mode=1,
            herald_mode=0,
            reset_mode=2,
            record_shared_ledgers=0,
            ho_chayula_active=0,
            ring_polcirkeln=0,
            has_wither_disint=0,
            compensated_sum=1,
            has_crescendo2=0,
            sa_has_lunaris=0,
            sa_can_ailment=0,
            player_low_life=0,
            has_celestial=0,
            freeze_dmg_scale=1.0,
            chill_eff_frac=0.5,
            chill_min_mag=0.05,
            shock_chance_mult_c=1.0,
            leech_hit_cap=40000.0,
            leech_res_mod=1.0,
            base_mana_regen_pct_per_s=0.04,
            conflux_ele_more=1.0,
            mana_max=10000.0,
            regen_mult_high=1.0,
            regen_mult_low=1.0,
            flask_rate_high=0.0,
            flask_rate_low=0.0,
            lav_base_mps=0.0,
            flask_rec_inc_tot=0.0,
            tot_mreg_pct=0.0,
            keystone_mana_rec_mult=1.0,
            leech_frac=0.0,
            leech_amount_mult=1.0,
            instant_leech_frac=0.0,
            cl_mon_life=1000.0,
            cl_ail_th=1000.0,
            cl_poise_th=1_000_000.0,
            cl_frz_mult_base=1.0,
            chill_mag_mult=1.0,
            shock_chance_mult=1.0,
            fire_res_mult_clear=0.75,
            clear_hit_chance=1.0,
            player_base_move_mps=5.0,
            melee_reach_m=1.25,
            shade_echo_delay_s=0.06,
            remnant_pickup_rate=0.5,
            remnant_max_collect=2.0,
            hp_scale=1.0,
            coord_scale=1.0,
            freeze_threshold_scale=1.0,
            entry_dist_m=0.0,
            clear_travel_dt=0.5,
            clear_shroud_dt=0.2,
            shroud_cost=10.0,
            shroud_cd=4.0,
            shroud_max_uses_cl=0,
            max_dark=30.0,
            dark_more=1.0,
            dark_eff_factor=1.0,
            dark_tort_dmg_scale=1.0,
            shades_total=0,
            shade_dur=4.0,
            shroud_shade_dur=4.0,
            bon_present=1,
            bon_can_ail=0,
            bon_has_ice_bite2=0,
            bon_has_execute2=0,
            bon_has_execute3=0,
            bon_has_momentum=0,
            bon_frz_more=1.0,
            bon_cost=10.0,
            bon_dt_amb=0.5,
            bon_dt_norm=0.5,
            r_bon_amb_m=2.0,
            r_bon_norm_m=2.0,
            r_grasp_m=2.0,
            bon_amb_1w_base=2000.0,
            bon_amb_1w_ib_base=2000.0,
            bon_norm_1=2000.0,
            bon_norm_1_ib=2000.0,
            bon_open_mult_amb=2.0,
            bon_open_mult_norm=2.0,
            n_packs=6,
            tmpl=t_uniq,
        ),
        ho_chayula_active=False,
        pack_total_hp=24000.0,
        hp_scale=1.0,
        cl_mana=None,
        paid_casts=None,
        failed_casts=None,
        mana_spend_by_skill=None,
        tmpl_arr=t_uniq,
    )
    assert res_u is not None
    # 4 measured packs * (4000 hit 1 + 2000 hit 2) = 24000.0 total (NOT 32000.0 from buggy 65% threshold!)
    assert res_u["cap_primary"] == pytest.approx(24000.0, abs=1e-6)

    # 3. Harmonic Generator (40480) + Shock damage-taken multiplier in Clear (surviving mobs under 5x HP, 0.0 parity).
    bon_shock = ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Efficiency II", "Ice Bite II"]
    ch_sh = {
        **ch_base,
        "ring_original_sin": False,
        "clear_skill_mode": "blade_of_night",
        "bon_supports": list(bon_shock),
        "bon_supports_override": list(bon_shock),
    }
    ch_sh.pop("travel_map", None)
    with monkeypatch.context() as mp_hg:
        mp_hg.setattr(_mech, "MONSTER_LIFE_TABLE", tuple(x * 5 for x in _mech.MONSTER_LIFE_TABLE))
        r_hg0 = _run_both(ch_sh, "chase", 10, "round1_clear_shock_no_hg", use_tmap=False)
        r_hg1 = _run_both(
            {**ch_sh, "jewel_base_nodes": [*bn, "40480"], "nodes": sorted({*ch_sh["nodes"], "40480"}, key=int)},
            "chase",
            10,
            "round1_clear_shock_with_hg",
            use_tmap=False,
        )
    assert r_hg1["clearing"]["raw_uncapped_clear_dps"] > r_hg0["clearing"]["raw_uncapped_clear_dps"]
    assert r_hg1["clearing"]["clear_surviving_hp_frac"] < r_hg0["clearing"]["clear_surviving_hp_frac"]
    assert r_hg1["bossing"]["sustained_dps"] > r_hg0["bossing"]["sustained_dps"]

    # 4. Empty-start boss replay (`sim.py`) preserves `shroud_gem_lv_cap`!
    seen_caps: list[int | None] = []
    orig_eval = v7sim.eval_v7_build

    def _spy_eval(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("_ttk_22m_only"):
            seen_caps.append(kwargs.get("shroud_gem_lv_cap"))
        return orig_eval(*args, **kwargs)

    with monkeypatch.context() as mp_cap:
        mp_cap.setattr(v7sim, "eval_v7_build", _spy_eval)
        _set_all_flags(monkeypatch, True)
        r_cap = inv_opt._eval_endgame_record_on_tmap(
            {**doc["chase"], "shroud_gem_lv_cap": 14}, "chase", tmaps[10], detailed=True
        )
    assert r_cap is not None and seen_caps and all(c == 14 for c in seen_caps)

    # 5. Shock-duration parser covers unconditional nodes 65248, 39752, 39050, 7777 and excludes conditional nodes
    #    15839/48617 ("on Beasts"), 5594 ("against Cursed enemies"), and 10423/40990 ("against enemies with Exposure").
    assert v7sim.V7_NODE_STATS["65248"]["shock_dur_inc"] == 10.0
    assert v7sim.V7_NODE_STATS["39752"]["shock_dur_inc"] == 10.0
    assert v7sim.V7_NODE_STATS["39050"]["shock_dur_inc"] == 15.0
    assert v7sim.V7_NODE_STATS["7777"]["shock_dur_inc"] == 10.0
    for _cond_nid in ("15839", "48617", "5594", "10423", "40990"):
        assert v7sim.V7_NODE_STATS.get(_cond_nid, {}).get("shock_dur_inc", 0.0) == 0.0, (
            f"Conditional ailment-duration node {_cond_nid} must not grant unconditional shock_dur_inc"
        )
    sm3 = doc["campaign_stage_meta"]["3"]
    bar3 = v7sim.resolve_campaign_skill_bar_config(
        3,
        spirit_avail=60,
        sa_supports=sm3["sa_supports"],
        bon_supports=sm3["bon_supports"],
        herald_mode=sm3["herald_mode"],
        use_wind_dancer=sm3.get("use_wind_dancer", False),
        use_ghost_dance=sm3.get("use_ghost_dance", False),
        clarity_tier=sm3.get("clarity_tier", 0),
        use_jagged_edge=sm3.get("use_jagged_edge", False),
        use_ethereal_knives=sm3.get("use_ethereal_knives", False),
        boss_debuff_skill=sm3.get("boss_debuff_skill", "none"),
        clear_skill_mode=sm3.get("clear_skill_mode", "blade_of_night"),
        asc_nodes=sm3.get("asc_nodes", ()),
        attrs=(sm3["attrs"]["str"], sm3["attrs"]["dex"], sm3["attrs"]["int"]),
    )
    assert bar3 is not None and sm3.get("herald_lv") == bar3["herald_lv"]
    bar3_ash = v7sim.resolve_campaign_skill_bar_config(
        3,
        spirit_avail=60,
        sa_supports=sm3["sa_supports"],
        bon_supports=sm3["bon_supports"],
        herald_mode="ash",
        use_wind_dancer=False,
        use_ghost_dance=False,
        clarity_tier=0,
        use_jagged_edge=sm3.get("use_jagged_edge", False),
        use_ethereal_knives=sm3.get("use_ethereal_knives", False),
        boss_debuff_skill=sm3.get("boss_debuff_skill", "none"),
        clear_skill_mode=sm3.get("clear_skill_mode", "blade_of_night"),
        asc_nodes=sm3.get("asc_nodes", ()),
        attrs=(34, 75, 86),
    )
    assert bar3_ash is not None and bar3_ash["herald_lv"] == 5


def test_pack_clear_fixed_point_early_exit_exact_zero_diff(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lossless O(1) steady-state fixed-point early-exit must match brute-force 60 packs to exact 0.0
    in BOTH C++17 and Python on steady-state builds AND must NOT early-exit on slowly-draining builds."""
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")
    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(doc)

    # 1. Steady-state builds (Mid & Late): exact 0.0 diff across C++ FP, C++ BF, Py FP, Py BF (including 3 reset modes)
    for tier, st_idx in (("mid", 8), ("late", 9)):
        rec = doc[tier]
        results: dict[str, dict[str, Any]] = {}
        for use_cpp, disable_fp, lbl in (
            (True, True, "cpp_bf"),
            (True, False, "cpp_fp"),
            (False, True, "py_bf"),
            (False, False, "py_fp"),
        ):
            with monkeypatch.context() as mp:
                _set_all_flags(mp, use_cpp)
                mp.setattr(v7sim, "_DISABLE_PACK_CLEAR_FP_EXIT", disable_fp)
                res = inv_opt._eval_endgame_record_on_tmap(
                    rec, tier, tmaps[st_idx], detailed=True, skip_diagnostics=False
                )
            assert res is not None
            results[lbl] = res
        ref = results["cpp_bf"]
        for lbl in ("cpp_fp", "py_bf", "py_fp"):
            cur = results[lbl]
            assert cur["score"] == ref["score"], f"{tier} {lbl} score diff"
            assert cur["clearing"]["clear_dps"] == ref["clearing"]["clear_dps"], f"{tier} {lbl} clear_dps diff"
            assert cur["sustain"]["oom_events"] == ref["sustain"]["oom_events"], f"{tier} {lbl} oom diff"
            assert cur["sustain"]["clear_oom_events"] == ref["sustain"]["clear_oom_events"], f"{tier} {lbl} cl_oom diff"
            assert cur["sustain"]["clear_min_mana_pct"] == ref["sustain"]["clear_min_mana_pct"], (
                f"{tier} {lbl} clear_min_mana_pct diff"
            )
            assert cur["conditional_uptimes"].get("chakra_as_uptime_clear") == ref["conditional_uptimes"].get(
                "chakra_as_uptime_clear"
            ), f"{tier} {lbl} chakra_as_uptime_clear diff"
            assert cur["clearing"].get("shroud_reset_sensitivity") == ref["clearing"].get("shroud_reset_sensitivity"), (
                f"{tier} {lbl} shroud_reset_sensitivity diff"
            )

    # 2. Slowly-draining build (Late uncapped Shroud without Oisin's Oath): must NOT false-exit and MUST catch OOM!
    draining = {
        **doc["late"],
        "shroud_gem_lv_cap": None,
        "use_volatile_shades": True,
        "use_mana_remnants": False,
        "use_lavianga": False,
        "clarity_tier": 0,
        "utility_supports": {
            **dict(doc["late"].get("utility_supports") or {}),
            "shroud_eff": "none",
            "shroud_cdr": True,
        },
        "bon_supports": [
            "Magnified Area II",
            "Elemental Armament II",
            "Elemental Focus",
            "Blazing Critical",
            "Rapid Attacks II",
        ],
        "bon_supports_override": [
            "Magnified Area II",
            "Elemental Armament II",
            "Elemental Focus",
            "Blazing Critical",
            "Rapid Attacks II",
        ],
        "use_whirling_blades": False,
        "use_wb_glory_battery": False,
        "use_blade_vortex": False,
        "ring_original_sin": False,
        "belt_cowards_legacy": False,
        "gear_suffix_profile": "balanced+dex_gloves",
        "clear_skill_mode": "blade_of_night",
    }
    drain_res: dict[str, dict[str, Any]] = {}
    for use_cpp, disable_fp, lbl in ((True, True, "cpp_bf"), (True, False, "cpp_fp"), (False, False, "py_fp")):
        with monkeypatch.context() as mp:
            _set_all_flags(mp, use_cpp)
            mp.setattr(v7sim, "_DISABLE_PACK_CLEAR_FP_EXIT", disable_fp)
            res = inv_opt._eval_endgame_record_on_tmap(draining, "late", tmaps[9], detailed=True)
        assert res is not None
        drain_res[lbl] = res
    assert drain_res["cpp_bf"]["sustain"]["clear_oom_events"] > 0
    for lbl in ("cpp_fp", "py_fp"):
        assert drain_res[lbl]["sustain"]["clear_oom_events"] == drain_res["cpp_bf"]["sustain"]["clear_oom_events"]
        assert drain_res[lbl]["sustain"]["clear_min_mana_pct"] == drain_res["cpp_bf"]["sustain"]["clear_min_mana_pct"]
        assert drain_res[lbl]["conditional_uptimes"].get("chakra_as_uptime_clear") == drain_res["cpp_bf"][
            "conditional_uptimes"
        ].get("chakra_as_uptime_clear")


def test_round3_bridge_passive_swaps_fun_score_objective_and_pob2_item_granted_skill_binding() -> None:
    """Round-3 regressions:
    1) `_tree_swap_moves` explores reconnecting bridge passive replacements (e.g. `8975 -> 4157/32545/21336`).
    2) `_objective_value(..., "fun_score", ref)` ranks floor-passing finalists by actual `fun_score` rather than
       `min(boss_ratio, clear_ratio)`.
    3) Exported `invoker.xml` binds item-granted skills (`Batwing Brume` from `Belmund's Bane`) with PoB2's exact
       `source="Item:<id>:Belmund's Bane, Winged Dagger"` and `slot="Weapon 1 Swap"` attributes so PoB2 counts 9
       manual gem groups (zero `gemGroupCountWarning`).
    """
    import xml.etree.ElementTree as ET

    from sebbuild_poe2.core import fun_comfort as fc
    from sebbuild_poe2.invoker import fun_comfort_select as fcs

    # 1. Reconnecting bridge swap generation (even with include_cycle_nodes=False) on a tree with 8975 as a bridge
    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    rec_bridge = dict(doc["mid"])
    bb_m = set(rec_bridge["jewel_base_nodes"])
    if "8975" not in bb_m and "32545" in bb_m:
        bb_m = (bb_m - {"32545"}) | {"8975"}
        rec_bridge["jewel_base_nodes"] = sorted(bb_m, key=int)
        rec_bridge["nodes"] = sorted(bb_m | set(rec_bridge.get("disconnected_nodes") or ()), key=int)
    swaps = {
        m[2]["_tree_swap"] for m in fcs._tree_swap_moves(rec_bridge, include_cycle_nodes=False) if "_tree_swap" in m[2]
    }
    assert ("8975", "32545") in swaps
    from sebbuild_poe2.invoker import sim_base as v10

    def _tree_connected(nodes_s: set[str]) -> bool:
        seen = {v10.START_ID}
        stack = [v10.START_ID]
        while stack:
            cur = stack.pop()
            for nb in v10.ADJ.get(cur, ()):
                if nb in nodes_s and nb not in seen:
                    seen.add(nb)
                    stack.append(nb)
        return seen == nodes_s

    for _tgt in ("4157", "21336", "55088"):
        if _tgt not in bb_m and _tree_connected((bb_m - {"8975"}) | {_tgt}):
            assert ("8975", _tgt) in swaps
    assert sum(1 for src, _dst in swaps if src == "8975") >= 2
    patched = fcs._apply_joint_patch(rec_bridge, {"_tree_swap": ("8975", "32545")})
    assert patched is not None and "32545" in patched["jewel_base_nodes"] and "8975" not in patched["jewel_base_nodes"]

    # 2. `fun_score` objective ranks higher actual fun_score above higher min(boss_ratio, clear_ratio) once >=75%
    ref = fc.DamageOptimumRef(
        stage="late",
        boss_dps=5_000_000.0,
        clear_dps=750_000.0,
        boss_metric="sustained_boss_dps",
        clear_metric="clear_dps",
    )
    m_hi_ratio = fc.FunComfortMetrics(
        boss_dps=4_000_000.0,
        clear_dps=650_000.0,
        clear_active_buttons=2,
        boss_active_buttons=4,
        clear_coverage_score=0.35,
        herald_active_and_verified=False,
        flashy_trigger_count=3,
        flashy_trigger_sources=("elemental_expression", "grasp_of_darkness", "shade_swarm_5plus"),
        has_blink=False,
        blink_cd_s=4.0,
        has_teleport_attack=True,
        net_move_speed_pct=35.0,
        ehp_headroom_ratio=1.5,
        phys_mh_headroom_ratio=1.05,
        sustain_margin_norm=1.5,
        auto_utility_comfort=True,
        extra_shade_bonus=0.6,
        clear_effective_radius_m=5.0,
        has_screen_clear_chain=True,
    )
    m_hi_fun = fc.FunComfortMetrics(
        **{
            **m_hi_ratio.__dict__,
            "boss_dps": 3_900_000.0,
            "clear_dps": 600_000.0,
            "has_blink": True,
            "blink_cd_s": 2.0,
            "net_move_speed_pct": 60.0,
        }
    )
    assert fcs._objective_value({"metrics": m_hi_fun}, "fun_score", ref) > fcs._objective_value(
        {"metrics": m_hi_ratio}, "fun_score", ref
    )

    # 3. Exported invoker.xml binds Batwing Brume on Stage 10 to Belmund's Bane in Weapon 1 Swap
    xml_root = ET.fromstring((P.INVOKER_POB_DIR / "invoker.xml").read_text(encoding="utf-8"))
    ss10 = next(el for el in xml_root.findall("./Skills/SkillSet") if el.attrib.get("id") == "10")
    is10 = next(el for el in xml_root.findall("./Items/ItemSet") if el.attrib.get("id") == "10")
    items_by_id = {el.attrib.get("id"): (el.text or "") for el in xml_root.findall("./Items/Item")}
    belmund_slot = next(
        (sl for sl in is10.findall("Slot") if "Belmund's Bane" in items_by_id.get(sl.attrib.get("itemId"), "")),
        None,
    )
    if belmund_slot is not None:
        bb_skill = next(
            (
                sk
                for sk in ss10.findall("Skill")
                if sk.find("Gem") is not None and sk.find("Gem").attrib.get("nameSpec") == "Batwing Brume"
            ),
            None,
        )
        assert bb_skill is not None
        assert bb_skill.attrib.get("slot") == belmund_slot.attrib.get("name")
        assert bb_skill.attrib.get("source") == (
            f"Item:{belmund_slot.attrib.get('itemId')}:Belmund's Bane, Winged Dagger"
        )

    # 4. Converged Chase Clear reference cannot be beaten by `8975 -> 32545`, and shipped Chase Clear >= 75% of it!
    ch_ref_d = doc["search_evidence"]["chase"]["damage_optimum_ref"]
    ch_clear_ref = float(ch_ref_d["clear_dps"])
    ch_clear_champ = ch_ref_d["champion_recs"][1]
    assert ch_clear_ref >= 850_000.0, f"Expected converged Chase Clear ref >= 850,000, got {ch_clear_ref}"
    ch_ship_res = inv_opt._eval_endgame_record_on_tmap(
        doc["chase"], "chase", travel_map=doc["chase"].get("travel_map"), detailed=True, skip_diagnostics=True
    )
    assert ch_ship_res is not None
    assert float(ch_ship_res["clearing"]["clear_dps"]) >= 0.75 * ch_clear_ref
    if "8975" in set(ch_clear_champ.get("jewel_base_nodes") or ch_clear_champ.get("nodes") or ()):
        swapped = fcs._apply_joint_patch(ch_clear_champ, {"_tree_swap": ("8975", "32545")})
        if swapped is not None and not inv_opt.has_attribute_node_bloat(
            [str(n) for n in (swapped.get("jewel_base_nodes") or swapped.get("nodes") or ())]
        ):
            r_sw = inv_opt._eval_endgame_record_on_tmap(swapped, "chase", travel_map=None, detailed=True)
            if r_sw is not None and inv_opt.passes_endgame_acceptance(r_sw, "chase"):
                assert float(r_sw["clearing"]["clear_dps"]) <= ch_clear_ref + 1.0

    # 5. Shipped Chase winner is a strict 1-move local optimum under `_joint_damage_moves`: neither
    # `BoN Blazing Critical -> Execute II`, `use_volatile_shades=False`, nor ANY legal `shroud_eff="none"`
    # reset-safe 1-move beats its `fun_comfort` score!
    ch_ship = dict(doc["chase"])
    ch_ref_obj = fc.DamageOptimumRef(
        stage="chase",
        boss_dps=float(ch_ref_d["boss_dps"]),
        clear_dps=ch_clear_ref,
        boss_metric=str(ch_ref_d.get("boss_metric", "sustained_boss_dps")),
        clear_metric=str(ch_ref_d.get("clear_metric", "clear_dps")),
    )

    def _ch_row(rec_x: dict[str, Any], res_x: dict[str, Any]) -> dict[str, Any]:
        return {
            "rec": rec_x,
            "metrics": fcs.extract_fun_comfort_metrics(res_x, "chase"),
            "ascendancy": fcs.extract_ascendancy(res_x),
            "use_blink": bool(res_x.get("use_blink", False)),
            "use_wind_dancer": bool(res_x.get("use_wind_dancer", False)),
            "use_ghost_dance": bool(res_x.get("use_ghost_dance", False)),
            "use_blasphemy_curse": bool(res_x.get("use_blasphemy_curse", False)),
            "blasphemy_curse": res_x.get("blasphemy_curse"),
            "shroud_raw_lv": int(res_x.get("shroud_raw_lv") or rec_x.get("shroud_gem_lv_cap") or 1),
        }

    ch_ship_fun = fcs._invoker_fun_total(_ch_row(ch_ship, ch_ship_res), ch_ref_obj)
    probe_patches: list[tuple[str, dict[str, Any]]] = [
        ("toggle_volatile_shades", {"use_volatile_shades": not bool(ch_ship.get("use_volatile_shades", True))}),
    ]
    cur_bon_ch = list(ch_ship.get("bon_supports") or ())
    if "Blazing Critical" in cur_bon_ch and "Execute II" not in cur_bon_ch:
        bon_exec2 = [s if s != "Blazing Critical" else "Execute II" for s in cur_bon_ch]
        probe_patches.append(("bon_blazing_to_exec2", {"bon_supports": bon_exec2, "bon_supports_override": bon_exec2}))
    for _grp, _lbl, _patch in fcs._joint_damage_moves("chase", ch_ship):
        if _grp in ("sa", "bon", "vol", "gear", "flask"):
            probe_patches.append((_lbl, _patch))
    for _plbl, _ppatch in probe_patches:
        cand = fcs._apply_joint_patch(ch_ship, _ppatch)
        if cand is None:
            continue
        if str((cand.get("utility_supports") or {}).get("shroud_eff") or "none") != "none":
            continue
        r_p = inv_opt._eval_endgame_record_on_tmap(cand, "chase", travel_map=None, detailed=True, skip_diagnostics=True)
        if r_p is None or not inv_opt.passes_endgame_acceptance(r_p, "chase"):
            continue
        cand_row = _ch_row(cand, r_p)
        sc_p = fc.compute_fun_comfort_score(cand_row["metrics"], ch_ref_obj)
        if not (sc_p["passes_floor"] >= 0.5 and sc_p["passes_fun_gate"] >= 0.5):
            continue
        cand_fun = fcs._invoker_fun_total(cand_row, ch_ref_obj)
        if cand_fun > ch_ship_fun + 1e-3:
            r_pf = inv_opt._eval_endgame_record_on_tmap(
                cand, "chase", travel_map=None, detailed=True, skip_diagnostics=False
            )
            sens_pf = ((r_pf or {}).get("clearing") or {}).get("shroud_reset_sensitivity") or {}
            assert not (r_pf is not None and all(v.get("sustain_ok", True) for v in sens_pf.values())), (
                f"Chase winner ({ch_ship_fun:.4f}) beaten by legal 1-move {_plbl} ({cand_fun:.4f})"
            )


def test_shade_attacks_count_as_ambushing_when_ambushing_and_cpp_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Priority-1 (`Keywords.txt:7322-7422, 7820-7826`): Shade attacks during an Ambush count as Ambushing Attacks."""
    if ca._load_combat_accel() is None:
        pytest.skip("g++ / C++ combat accelerator unavailable")

    # 1. Lunaris Boosted applies to Shade Ambushing Strikes, never to non-Ambushing attacks
    assert v7sim.apply_lunaris_conversion(100.0, 25.0, amb=True, lunaris_boost=True, is_shade=True) == (
        0.0,
        125.0,
        True,
    )
    assert v7sim.apply_lunaris_conversion(100.0, 25.0, amb=False, lunaris_boost=True, is_shade=True) == (
        100.0,
        25.0,
        False,
    )

    # 2. Endgame & Campaign bit-exact Py == C++17 parity and strictly positive Shade Ambush scaling
    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(doc)
    base_chase = copy.deepcopy(doc["chase"])

    _set_all_flags(monkeypatch, False)
    r_py = inv_opt._eval_endgame_record_on_tmap(base_chase, "chase", tmaps[10], detailed=True, skip_diagnostics=False)
    _set_all_flags(monkeypatch, True)
    r_cpp = inv_opt._eval_endgame_record_on_tmap(base_chase, "chase", tmaps[10], detailed=True, skip_diagnostics=False)
    assert r_py is not None and r_cpp is not None
    _assert_bit_exact(r_py, r_cpp, "chase_shade_ambush_parity")
    # Adding Ambush Damage notable (Silent Steps, +40% Ambush Crit Damage Bonus) must strictly increase Shade boss DPS
    ss_nid = v7sim._resolve_anoint_nid("Silent Steps")
    base_no_ss = copy.deepcopy(base_chase)
    if ss_nid is not None:
        base_no_ss["nodes"] = [n for n in base_no_ss["nodes"] if n != ss_nid]
        base_no_ss["jewel_base_nodes"] = [n for n in base_no_ss["jewel_base_nodes"] if n != ss_nid]
    r_ss_base = inv_opt._eval_endgame_record_on_tmap(
        {**base_no_ss, "amulet_anoint": "Throatseeker"}, "chase", tmaps[10], detailed=True, skip_diagnostics=True
    )
    r_ss_amb = inv_opt._eval_endgame_record_on_tmap(
        {**base_no_ss, "amulet_anoint": "Silent Steps"}, "chase", tmaps[10], detailed=True, skip_diagnostics=True
    )
    assert r_ss_base is not None and r_ss_amb is not None
    assert r_ss_amb["offense"]["shade_echo_boss_dps"] > r_ss_base["offense"]["shade_echo_boss_dps"]
