"""Focused regression tests for v20d optimizer fixes."""

from __future__ import annotations

import copy
import time
from dataclasses import replace
from typing import Any

from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import get_build_spec


def test_unspent_point_fill_recomputes_budget_after_disconnected_cleanup(monkeypatch: Any) -> None:
    """When disconnected_nodes are cleared after tree solve, unspent point fill uses actual_eff_budget."""
    spec = get_build_spec("chayula_dagger")
    stage = spec.stage("late")
    cfg = replace(opt.OptimizerConfig.fast(), enable_ws_split=False)
    st, graph, _ns, _arch = opt._make_seed_state(spec, stage, None, cfg)
    geom = je.get_default_geometry()
    kname = next(iter(geom.keystone_name_to_nid.keys()))
    fn_notables = [
        str(n)
        for n in geom.from_nothing_allocatable(kname, ascendancy_id=st.ascendancy_id)
        if geom.nodes.get(str(n), {}).get("isNotable")
    ]
    assert fn_notables
    disc_nid = fn_notables[0]
    sock_nid = min(geom.regular_jewel_sockets - je.ALL_SINISTER_JEWEL_SOCKET_IDS)
    st.jewels = {sock_nid: je.FromNothingJewel(kname, sock_nid)}
    st.disconnected_nodes = (disc_nid,)

    full_budget = opt._eff_passive_budget(stage, st.asc_nodes, graph)
    shrunk_budget = full_budget - 1

    # Return a connected tree of length shrunk_budget that omits sock_nid so _sync_socket_jewels
    # drops the FromNothingJewel and _mk_state_for_tree clears disconnected_nodes -> 1 unspent point.
    root = spec.tree_root
    base_nodes = list(
        opt._enforce_clean_hygiene(
            [],
            graph,
            root,
            shrunk_budget,
            {n: 1.0 for n in graph.eff_nodes},
            forbidden_nodes={disc_nid, sock_nid},
        )
    )
    assert len(base_nodes) == shrunk_budget
    assert sock_nid not in set(base_nodes)

    def _fake_solve(g: Any, rt: str, budget: int, node_stats: Any, eval_nodes: Any, make_delta: Any, **kw: Any) -> Any:
        assert budget == shrunk_budget
        return ets.GlobalTreeSolveResult(
            nodes=base_nodes,
            score=1.0,
            meta={},
            node_weights={n: 1.0 for n in graph.eff_nodes},
        )

    monkeypatch.setattr(ets, "solve_global_passive_tree", _fake_solve)
    out_st, _out_res, out_g, _out_ns = opt._optimize_passive_tree(st, cfg, ws_only=False, do_local_polish=False)

    assert out_st.disconnected_nodes == ()
    actual_budget = opt._eff_passive_budget(stage, out_st.asc_nodes, out_g)
    alloc_count = len(out_st.shared_nodes) + max(len(out_st.ws1_nodes), len(out_st.ws2_nodes), len(out_st.ws3_nodes))
    assert alloc_count == actual_budget


def test_expired_deadline_still_runs_budget_repair_and_restores_best_legal(monkeypatch: Any) -> None:
    """_repair_whole_build_budget gets a fresh future deadline even when stage deadline has already expired."""
    spec = get_build_spec("chayula_dagger")
    stage = spec.stage("late")
    assert stage.budget_cap_div is not None
    cfg = replace(
        opt.OptimizerConfig.fast(),
        stage_time_budget_s=0.001,
        outer_rounds=1,
        enable_ws_split=False,
        run_optimality_audit=False,
        use_live_pob_feedback=False,
    )

    seen_deadlines: list[float | None] = []
    real_within = opt._whole_build_cost_within_budget
    real_repair = opt._repair_whole_build_budget
    calls = {"n": 0}

    def _fake_within(state: sim.BuildState, stg: Any = None) -> tuple[bool, float, Any]:
        # Report over-budget once inside the late budget repair check (after main loop finishes)
        # while allowing earlier calls to behave normally.
        calls["n"] += 1
        ok, tot, bd = real_within(state, stg)
        if state.stage.tier == "late" and calls["n"] >= 3 and not seen_deadlines:
            # Force the budget repair branch cleanly on the late-stage check.
            return False, float(stage.budget_cap_div) + 3.97, bd
        return ok, tot, bd

    def _spy_repair(
        state: sim.BuildState,
        res: sim.SimResult,
        config: opt.OptimizerConfig,
        *,
        prev_travel_map: Any = None,
        deadline: float | None = None,
    ) -> tuple[sim.BuildState, sim.SimResult]:
        seen_deadlines.append(deadline)
        assert deadline is not None
        assert deadline > time.perf_counter() + 5.0
        return real_repair(state, res, config, prev_travel_map=prev_travel_map, deadline=deadline)

    monkeypatch.setattr(opt, "_whole_build_cost_within_budget", _fake_within)
    monkeypatch.setattr(opt, "_repair_whole_build_budget", _spy_repair)

    res = opt.optimize_stage(spec, stage, config=cfg)
    assert seen_deadlines, "Expected _repair_whole_build_budget to run even after stage deadline expired"
    assert seen_deadlines[0] is not None
    # Verify real whole-build budget check passes or best_legal_rec was restored.
    ok_final, tot_final, _bd_final = real_within(res.state, stage)
    assert ok_final, f"Expected final state within budget, got {tot_final:.2f} > {stage.budget_cap_div:.2f}"


def test_late_to_chase_locks_permanent_campaign_choices() -> None:
    """Late -> Chase locks permanent Act 3-4 quest choices inside _optimize_campaign_choices."""
    spec = get_build_spec("chayula_dagger")
    late_stage = spec.stage("late")
    chase_stage = spec.stage("chase")
    cfg = opt.OptimizerConfig.fast()

    late_st, _lg, _lns, _larch = opt._make_seed_state(spec, late_stage, None, cfg)
    late_cc = mech.CampaignChoices(
        clan_relic="kabala",
        venom_draught="stone",
        karui_lesson="kaom",
        tattoo_ngamahu="fire_res",
        tattoo_tasalio="cold_res",
        tattoo_tawhoa="light_res",
        goddess_of_justice="life_flask",
    )
    late_st.campaign_choices = late_cc
    late_res = opt.UnifiedStageResult(
        late_stage.stage_num,
        late_stage.name,
        late_st,
        sim.evaluate_build_state(late_st),
    )

    chase_st = copy.deepcopy(late_st)
    chase_st.stage = chase_stage
    chase_st.campaign_choices = mech.CampaignChoices(
        clan_relic="sun",
        venom_draught="clarity",
        karui_lesson="rakiata",
        tattoo_ngamahu="str",
        tattoo_tasalio="int",
        tattoo_tawhoa="dex",
        goddess_of_justice="mana_flask",
    )
    chase_res = sim.evaluate_build_state(chase_st)

    out_st, _out_res = opt._optimize_campaign_choices(
        chase_st,
        chase_res,
        prev_result=late_res,
        attr_safety_margin=cfg.attr_safety_margin,
        min_fun=int(getattr(chase_stage, "min_fun_criteria", 0) or 0),
    )
    out_cc = out_st.campaign_choices
    assert out_cc.venom_draught == late_cc.venom_draught
    assert out_cc.karui_lesson == late_cc.karui_lesson
    assert out_cc.tattoo_ngamahu == late_cc.tattoo_ngamahu
    assert out_cc.tattoo_tasalio == late_cc.tattoo_tasalio
    assert out_cc.tattoo_tawhoa == late_cc.tattoo_tawhoa
