"""Tests for Wave 18 audit Lineage budget guard, disconnected_nodes forb, and Late/Chase eHP targets."""

from __future__ import annotations

import copy
from typing import Any

from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified import audit, sim, specs
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt


def test_default_stages_target_pob_ehp_late_and_chase() -> None:
    by_name = {st.name: st for st in specs.DEFAULT_STAGES}
    assert by_name["Late"].target_pob_ehp == 14000.0
    assert by_name["Chase"].target_pob_ehp == 17500.0
    assert by_name["Late"].min_pob_ehp == 12000.0
    assert by_name["Chase"].min_pob_ehp == 15000.0
    assert specs.MONK_DAGGER_SPEC.stage("late").min_pob_ehp == 12000.0


def test_audit_recheck_skips_unaffordable_lineage_supports_near_late_cap(monkeypatch: Any) -> None:
    spec = specs.get_build_spec("monk_dagger")
    stage = spec.stage("late")
    assert stage.budget_cap_div == 40.0

    st, graph, _ns, _arch = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    if not graph:
        graph = tg.TreeGraph(class_name=spec.class_name, ascendancy_id=st.ascendancy_id, roots=[spec.tree_root])
    # Give the build a minimal legal connected passive node so need_recheck executes.
    nbrs = sorted(graph.adj.get(spec.tree_root, ()))
    assert nbrs
    disc_id = "999999999"

    st = copy.copy(st)
    st.shared_nodes = (str(nbrs[0]),)
    st.disconnected_nodes = (disc_id,)
    # Equip Shadow Assault missing Vorana's Siege (and Dialla's Desire) with a spare link slot.
    st.skills = (
        sim.EquippedSkill(
            name="Shadow Assault",
            supports=(),
            gem_lv=18,
            quality=20,
            weapon_sets=frozenset({1, 2}),
            role="boss",
            enabled=True,
        ),
    )

    base_bd = econ.estimate_build_total_cost_div(st, stage)
    assert not base_bd.violations
    assert base_bd.total_div <= 40.0

    # Confirm both Lineage supports are legal on Shadow Assault and actually exceed the 40 Div cap.
    for lin_name in ("Vorana's Siege", "Dialla's Desire"):
        cand_lin = copy.copy(st)
        cand_lin.skills = (
            sim.EquippedSkill(
                name="Shadow Assault",
                supports=(lin_name,),
                gem_lv=18,
                quality=20,
                weapon_sets=frozenset({1, 2}),
                role="boss",
                enabled=True,
            ),
        )
        lin_bd = econ.estimate_build_total_cost_div(cand_lin, stage)
        assert lin_bd.total_div > 40.0 or lin_bd.violations

    # Track forbidden_nodes passed to audit_stage_optimality and confirm disconnected_nodes are included.
    captured_forb: list[set[str]] = []
    captured_audits: list[Any] = []
    orig_audit_stage = audit.ep.audit_stage_optimality

    def _spy_audit_stage(*a: Any, **kw: Any) -> Any:
        captured_forb.append(set(kw.get("forbidden_nodes") or ()))
        out = orig_audit_stage(*a, **kw)
        captured_audits.append(out)
        return out

    monkeypatch.setattr(audit.ep, "audit_stage_optimality", _spy_audit_stage)

    # Strongly reward Vorana's Siege / Dialla's Desire in sim.evaluate_build_state so ONLY the
    # budget guard in need_recheck prevents SUBOPTIMAL_SUPPORTS from flagging them.
    orig_eval = sim.evaluate_build_state

    def _favor_expensive_lineage(cand_st: sim.BuildState, *a: Any, **kw: Any) -> sim.SimResult:
        r = orig_eval(cand_st, *a, **kw)
        if any(sn in ("Vorana's Siege", "Dialla's Desire") for eq in cand_st.skills for sn in eq.supports):
            r = copy.copy(r)
            r.objective = float(r.objective) + 500.0
            r.legal = True
            r.violations = ()
        return r

    monkeypatch.setattr(sim, "evaluate_build_state", _favor_expensive_lineage)

    base_res = orig_eval(st)
    sr = opt.UnifiedStageResult(stage.stage_num, stage.name, st, base_res, optimality_audit=None)
    results = opt.UnifiedBuildResults(spec=spec, stages={stage.stage_num: sr})

    report = audit.audit_unified_results(results, recheck_optimality=True)

    assert captured_forb and disc_id in captured_forb[0]
    assert captured_audits
    improving_swaps = captured_audits[0].improving_support_swaps
    for _sk, sups, _delta in improving_swaps:
        assert "Vorana's Siege" not in sups, improving_swaps
        assert "Dialla's Desire" not in sups, improving_swaps
    subopt_msgs = [f.message for f in report.findings if f.code == "SUBOPTIMAL_SUPPORTS"]
    assert all("Vorana's Siege" not in msg for msg in subopt_msgs), subopt_msgs
    assert all("Dialla's Desire" not in msg for msg in subopt_msgs), subopt_msgs

    assert "Vorana's Siege" in cat._support_catalog()
    assert "Dialla's Desire" in cat._support_catalog()
