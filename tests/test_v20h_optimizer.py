"""Unit tests for Wave v20h Worker 4 optimizer fixes (mana, MS, jewels, supports, anoints)."""

from __future__ import annotations

import copy
import math
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs


def _make_seed(spec: specs.BuildSpec, stage_name: str) -> tuple[sim.BuildState, Any, Any, str]:
    stage = spec.stage(stage_name)
    cfg = opt.OptimizerConfig.fast()
    return opt._make_seed_state(spec, stage, None, cfg)


def test_stat_probe_deltas_include_mana_cost_leech_flask_and_spirit_keys() -> None:
    keys = {k for k, _ in opt._STAT_PROBE_DELTAS}
    required = {
        "mana_cost_eff",
        "cost_efficiency",
        "life_cost_eff",
        "attack_cost_efficiency",
        "phys_mana_leech",
        "inc_mana_leeched",
        "mana_on_kill_pct",
        "mana_cost_to_life_pct",
        "flask_mana_rec_inc",
        "flask_charges_gained_inc",
        "spirit_pct",
        "spirit_res_eff",
    }
    missing = required - keys
    assert not missing, f"Missing _STAT_PROBE_DELTAS keys: {sorted(missing)}"
    for k, d in opt._STAT_PROBE_DELTAS:
        if k in required:
            assert d > 0.0


def test_constraint_shadows_move_speed_smooth_between_25_and_35_and_monotonic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = specs.MONK_DAGGER_SPEC
    st, _g, _ns, arch = _make_seed(spec, "Chase")
    boots_base = cat.get_base_def("Daggerfoot Shoes")
    fast_boots = opt._build_stage_rare_item("Boots1", boots_base.base_name, st.stage, arch)
    st = copy.copy(st)
    st.items = {**st.items, "Boots1": fast_boots}

    base_res = sim.evaluate_build_state(st)

    def _shadow_at_ms(ms_val: float) -> float:
        r_ms = replace(base_res, ws1_stats=replace(base_res.ws1_stats, move_speed_pct=ms_val))
        monkeypatch.setattr(sim, "evaluate_build_state", lambda *_a, **_kw: r_ms)
        _w, sh = opt._compute_gear_stat_weights_and_shadows(st, r_ms, st.stage)
        return float(sh.get("move_speed", 0.0))

    s_15 = _shadow_at_ms(15.0)
    s_20 = _shadow_at_ms(20.0)
    s_25 = _shadow_at_ms(25.0)
    s_28 = _shadow_at_ms(28.0)
    s_30 = _shadow_at_ms(30.0)
    s_34 = _shadow_at_ms(34.0)
    s_35 = _shadow_at_ms(35.0)

    assert s_25 > 0.0
    assert s_28 > 0.0
    assert s_30 > 0.0
    assert s_34 > 0.0
    assert s_15 > s_20 > s_25 > s_28 > s_30 > s_34 > s_35 == 0.0


def test_constraint_shadows_mana_sustain_propagates_when_tight_and_absent_when_comfortable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = specs.MAA_SWORD_SPEC
    st, _g, _ns, _arch = _make_seed(spec, "Chase")
    base_res = sim.evaluate_build_state(st)

    # Comfortable mana across all 3 contexts -> no mana_sustain shadow.
    ok_mr = (
        replace(base_res.clear.mana_report, min_pct_exact=65.0, total_drain_deficit=0.0)
        if base_res.clear.mana_report
        else None
    )
    r_ok = replace(
        base_res,
        ws1_stats=replace(base_res.ws1_stats, blood_magic=False),
        ws2_stats=replace(base_res.ws2_stats, blood_magic=False),
        boss=replace(base_res.boss, mana_ok=True, mana_report=ok_mr),
        clear=replace(base_res.clear, mana_ok=True, mana_report=ok_mr),
        expedition=replace(base_res.expedition, mana_ok=True, mana_report=ok_mr),
    )
    monkeypatch.setattr(sim, "evaluate_build_state", lambda *_a, **_kw: r_ok)
    _w_ok, sh_ok = opt._compute_gear_stat_weights_and_shadows(st, r_ok, st.stage)
    assert "mana_sustain" not in sh_ok

    # Failing expedition mana -> positive mana_sustain shadow and non-zero canonical mana weights.
    bad_mr = (
        replace(base_res.clear.mana_report, min_pct_exact=0.0, total_drain_deficit=120.0, pool_max=800.0)
        if base_res.clear.mana_report
        else None
    )
    r_bad = replace(
        base_res,
        ws1_stats=replace(base_res.ws1_stats, blood_magic=False),
        ws2_stats=replace(base_res.ws2_stats, blood_magic=False),
        boss=replace(base_res.boss, mana_ok=True, mana_report=ok_mr),
        clear=replace(base_res.clear, mana_ok=True, mana_report=ok_mr),
        expedition=replace(base_res.expedition, mana_ok=False, mana_report=bad_mr),
    )
    monkeypatch.setattr(sim, "evaluate_build_state", lambda *_a, **_kw: r_bad)
    w_bad, sh_bad = opt._compute_gear_stat_weights_and_shadows(st, r_bad, st.stage)
    assert sh_bad["mana_sustain"] > 0.0
    for ck in (
        "mana_regen_pct",
        "mana_cost_eff",
        "cost_efficiency",
        "attack_cost_efficiency",
        "phys_mana_leech",
        "mana_on_kill_pct",
        "flask_mana_rec_inc",
        "mana_flat",
    ):
        assert w_bad[ck] > 0.0, f"Expected positive canonical weight for {ck} when mana is failing"


def test_time_lost_spec_rank_penalizes_minions_and_boosts_mana_when_tight() -> None:
    spec = specs.MONK_DAGGER_SPEC
    st, _g, _ns, _arch = _make_seed(spec, "Chase")

    minion_sp = je.HEART_OF_THE_WELL_SUFFIXES["minions_attack_cast_speed"]
    crit_sp = je.HEART_OF_THE_WELL_SUFFIXES["crit_chance"]
    mana_eff_sp = je.HEART_OF_THE_WELL_PREFIXES["mana_cost_efficiency"]
    mana_kill_sp = je.HEART_OF_THE_WELL_SUFFIXES["recover_mana_on_kill"]

    r_minion = opt._time_lost_spec_rank(minion_sp, state=st, target="notable", mana_tight=False)
    r_crit = opt._time_lost_spec_rank(crit_sp, state=st, target="notable", mana_tight=False)
    r_mana_norm = opt._time_lost_spec_rank(mana_eff_sp, state=st, target="notable", mana_tight=False)
    r_mana_tight = opt._time_lost_spec_rank(mana_eff_sp, state=st, target="notable", mana_tight=True)
    r_mok_tight = opt._time_lost_spec_rank(mana_kill_sp, state=st, target="notable", mana_tight=True)

    assert r_minion == pytest.approx(0.05)
    assert r_crit > r_minion
    assert r_mana_norm > r_minion
    assert r_mana_tight > r_mana_norm
    assert r_mok_tight > r_minion

    # Ensure _J_TOKS retains mom, flask, and cost keywords.
    assert {"mom", "flask", "cost"} <= set(opt._J_TOKS)


def test_support_gem_families_diacritics_and_sup_static_rank() -> None:
    assert opt._support_gem_families("Oisín's Oath") == ("ManaLeech",)
    assert opt._support_gem_families("Oisin's Oath") == ("ManaLeech",)

    sc = cat._support_catalog()
    assert opt._sup_static_rank(sc, "Oisín's Oath") > 0.0
    assert opt._sup_static_rank(sc, "Uhtred's Rite") > 0.0
    assert opt._sup_static_rank(sc, "Atziri's Communion") > 0.0
    assert opt._sup_static_rank(sc, "Dialla's Desire") > 0.30


def test_make_delta_includes_expedition_mana_and_move_speed_sensitivity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = specs.MAA_SWORD_SPEC
    st, _graph, _ns, _arch = _make_seed(spec, "Chase")
    base_res = sim.evaluate_build_state(st)

    ok_mr = SimpleNamespace(min_pct_exact=80.0, total_drain_deficit=0.0, pool_max=800.0)
    bad_exp_mr = SimpleNamespace(min_pct_exact=0.0, total_drain_deficit=240.0, pool_max=800.0)

    # Capture _make_delta from _optimize_passive_tree without running the full DP search.
    captured: dict[str, Any] = {}

    def _fake_solve(
        g: Any,
        root: str,
        budget: int,
        dp_ns: Any,
        eval_fn: Any,
        make_delta_fn: Any,
        **_kw: Any,
    ) -> Any:
        captured["make_delta"] = make_delta_fn
        captured["base_nodes"] = list(st.shared_nodes)
        raise RuntimeError("stop after capture")

    monkeypatch.setattr(ets, "solve_global_passive_tree", _fake_solve)
    opt._optimize_passive_tree(st, opt.OptimizerConfig.fast())
    assert "make_delta" in captured

    cur_sim_res: dict[str, sim.SimResult] = {"r": base_res}
    monkeypatch.setattr(sim, "evaluate_build_state", lambda *_a, **_kw: cur_sim_res["r"])

    # 1) Baseline (comfortable expedition mana, MS = 28%).
    r_base = replace(
        base_res,
        ws1_stats=replace(base_res.ws1_stats, move_speed_pct=28.0),
        boss=replace(base_res.boss, mana_report=ok_mr),
        clear=replace(base_res.clear, mana_report=ok_mr),
        expedition=replace(base_res.expedition, dps=100_000.0, mana_report=ok_mr),
    )
    cur_sim_res["r"] = r_base
    delta_fn = captured["make_delta"](captured["base_nodes"])
    m_base = delta_fn({})
    assert m_base is not None
    assert "move_speed" in m_base
    assert m_base["move_speed"] == pytest.approx(28.0)

    # 2) Perturb ONLY expedition mana deficit -> mana metric must drop strictly.
    cur_sim_res["r"] = replace(
        r_base,
        expedition=replace(r_base.expedition, mana_report=bad_exp_mr),
    )
    m_bad_exp = delta_fn({"__probe_exp_mana__": 1.0})
    assert m_bad_exp is not None
    assert m_bad_exp["mana"] < m_base["mana"]

    # 3) Perturb ONLY move_speed (28% -> 25%, e.g. Resolute Reach) -> move_speed & exp_clear drop.
    cur_sim_res["r"] = replace(
        r_base,
        ws1_stats=replace(r_base.ws1_stats, move_speed_pct=25.0),
    )
    m_slow = delta_fn({"__probe_ms_25__": 1.0})
    assert m_slow is not None
    assert m_slow["move_speed"] == pytest.approx(25.0)
    assert m_slow["exp_clear"] < m_base["exp_clear"]

    # 4) Perturb move_speed below hard floor (25% -> 18%) -> steeper exp_clear penalty than 28% -> 25%.
    cur_sim_res["r"] = replace(
        r_base,
        ws1_stats=replace(r_base.ws1_stats, move_speed_pct=18.0),
    )
    m_floor = delta_fn({"__probe_ms_18__": 1.0})
    assert m_floor is not None
    log_drop_comfort = math.log(m_base["exp_clear"] / m_slow["exp_clear"])
    log_drop_floor = math.log(m_slow["exp_clear"] / m_floor["exp_clear"])
    assert log_drop_floor > log_drop_comfort


def test_optimize_anoint_retains_celestial_concoction_with_mana_flask_in_fast_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = specs.MONK_DAGGER_SPEC
    st, _g, ns, _arch = _make_seed(spec, "Chase")
    assert st.items.get("ManaFlask1") is not None
    assert "54425" in je.get_default_geometry().anointable_notables

    base_res = sim.evaluate_build_state(st)
    seen_anoints: set[str] = set()

    def _spy_eval(cand: sim.BuildState) -> sim.SimResult:
        if cand.anoint_node:
            seen_anoints.add(str(cand.anoint_node))
        if str(cand.anoint_node) == "54425":
            return replace(base_res, legal=True, violations=(), objective=base_res.objective + 1.0)
        return base_res

    monkeypatch.setattr(sim, "evaluate_build_state", _spy_eval)
    cfg = replace(opt.OptimizerConfig.fast(), max_workers=1)
    out_st, _out_res = opt._optimize_anoint(st, cfg, ns)
    assert "54425" in seen_anoints
    assert str(out_st.anoint_node) == "54425"
