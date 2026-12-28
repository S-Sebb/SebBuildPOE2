"""Tests verifying Loreweave is banned from optimizer selection and flagged by audit."""

from __future__ import annotations

from sebbuild_poe2.unified import audit, optimizer, sim, specs
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import uniques_engine as ue


def _stage(name: str) -> specs.StageSpec:
    for st in specs.DEFAULT_STAGES:
        if st.name.lower() == name.lower() or st.tier.lower() == name.lower():
            return st
    raise KeyError(name)


def test_loreweave_excluded_from_selection_helpers() -> None:
    assert "Loreweave" in ue.BANNED_UNIQUES

    for stage_name in ("Late", "Chase"):
        stage = _stage(stage_name)
        weights = {"fire_res": 2.0, "cold_res": 2.0, "light_res": 2.0, "max_life": 1.0}

        prescreened = ue.prescreen_uniques_for_slot("BodyArmour1", stage, None, weights, top_k=50)
        assert "Loreweave" not in {it.name for it, _, _ in prescreened}

        all_legal = ue.all_legal_uniques_for_slot("BodyArmour1", stage, None, weights)
        assert "Loreweave" not in {it.name for it, _, _ in all_legal}

        stage_legal = cat.legal_uniques_for_stage("BodyArmour1", stage, specs.MONK_DAGGER_SPEC)
        assert "Loreweave" not in {e.name for e in stage_legal}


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
        spec=specs.MONK_DAGGER_SPEC,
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
        spec=specs.MONK_DAGGER_SPEC,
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
