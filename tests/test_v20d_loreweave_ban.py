"""Tests verifying Loreweave is flagged by audit as a banned unique."""

from __future__ import annotations

from sebbuild_poe2.unified import audit, optimizer, sim, specs
from sebbuild_poe2.unified import uniques_engine as ue


def _stage(name: str) -> specs.StageSpec:
    for st in specs.DEFAULT_STAGES:
        if st.name.lower() == name.lower() or st.tier.lower() == name.lower():
            return st
    raise KeyError(name)


def test_audit_flags_loreweave_as_critical_banned_unique() -> None:
    stage = _stage("Late")
    lw_variants = ue.synthesize_unique_variants(
        "Loreweave",
        "BodyArmour1",
        stage,
        {"fire_res": 2.0, "max_life": 1.0},
    )
    assert len(lw_variants) == 1
    lw_item = lw_variants[0][0]

    state = sim.BuildState(
        spec=specs.CHAYULA_DAGGER_SPEC,
        stage=stage,
        items={"BodyArmour1": lw_item},
    )
    sim_res = sim.evaluate_build_state(state)
    sr = optimizer.UnifiedStageResult(
        stage_num=stage.stage_num,
        stage_name=stage.name,
        state=state,
        sim=sim_res,
    )
    results = optimizer.UnifiedBuildResults(
        spec=specs.CHAYULA_DAGGER_SPEC,
        stages={stage.stage_num: sr},
    )

    report = audit.audit_unified_results(results, recheck_optimality=False)
    banned_findings = report.findings_with_code("BANNED_UNIQUE_EQUIPPED")
    assert len(banned_findings) == 1
    f = banned_findings[0]
    assert f.pillar == 1
    assert f.severity == "CRITICAL"
    assert f.stage == stage.name
    assert f.details.get("item_name") == "Loreweave"
    assert not report.passed
