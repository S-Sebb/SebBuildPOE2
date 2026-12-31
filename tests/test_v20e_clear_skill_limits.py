"""Tests for per-spec main clearing skill hard limits and zh_TW localization entries."""

from __future__ import annotations

import pytest

from sebbuild_poe2.unified import audit, export, optimizer, sim, specs


def _run_audit(
    spec: specs.BuildSpec, stage_name: str, skills: tuple[sim.EquippedSkill, ...]
) -> audit.UnifiedAuditReport:
    stage = spec.stage(stage_name)
    state = sim.BuildState(
        spec=spec,
        stage=stage,
        skills=skills,
    )
    sim_res = sim.evaluate_build_state(state)
    sr = optimizer.UnifiedStageResult(
        stage_num=stage.stage_num,
        stage_name=stage.name,
        state=state,
        sim=sim_res,
    )
    results = optimizer.UnifiedBuildResults(
        spec=spec,
        stages={stage.stage_num: sr},
    )
    return audit.audit_unified_results(results, recheck_optimality=False)


@pytest.mark.parametrize(
    ("spec", "stage_name", "clear_skill", "expected_detail_key", "expected_detail_val"),
    [
        (specs.MAA_SWORD_SPEC, "Late", "Perforate", "allowed_clear_skills", ["Eviscerate", "Infernal Step"]),
        (specs.MAA_SWORD_SPEC, "Chase", "Perforate", "allowed_clear_skills", ["Eviscerate", "Infernal Step"]),
        (specs.MAA_SWORD_SPEC, "Mid", "Perforate", "allowed_clear_skills", ["Cyclone"]),
        (specs.MAA_SWORD_SPEC, "Act 2", "Perforate", "allowed_clear_skills", ["Cyclone"]),
        (specs.CHAYULA_DAGGER_SPEC, "Late", "Shadow Assault", "banned_clear_skills", ["Shadow Assault"]),
        (specs.CHAYULA_DAGGER_SPEC, "Chase", "Shadow Assault", "banned_clear_skills", ["Shadow Assault"]),
    ],
)
def test_audit_flags_disallowed_clear_skill(
    spec: specs.BuildSpec,
    stage_name: str,
    clear_skill: str,
    expected_detail_key: str,
    expected_detail_val: list[str],
) -> None:
    report = _run_audit(
        spec,
        stage_name,
        (sim.EquippedSkill(name=clear_skill, role="clear", weapon_sets=frozenset({1})),),
    )
    findings = report.findings_with_code("DISALLOWED_CLEAR_SKILL")
    assert len(findings) == 1
    f = findings[0]
    assert f.pillar == 1
    assert f.severity == "CRITICAL"
    assert f.stage == stage_name
    assert f.details.get("clear_skill") == clear_skill
    assert f.details.get(expected_detail_key) == expected_detail_val
    assert not report.passed


@pytest.mark.parametrize(
    ("spec", "stage_name", "skills"),
    [
        (
            specs.MAA_SWORD_SPEC,
            "Late",
            (sim.EquippedSkill(name="Eviscerate", role="clear", weapon_sets=frozenset({1})),),
        ),
        (
            specs.MAA_SWORD_SPEC,
            "Late",
            (sim.EquippedSkill(name="Infernal Step", role="clear", weapon_sets=frozenset({1})),),
        ),
        (
            specs.MAA_SWORD_SPEC,
            "Chase",
            (sim.EquippedSkill(name="Eviscerate", role="clear", weapon_sets=frozenset({1})),),
        ),
        (
            specs.MAA_SWORD_SPEC,
            "Chase",
            (sim.EquippedSkill(name="Infernal Step", role="clear", weapon_sets=frozenset({1})),),
        ),
        (
            specs.MAA_SWORD_SPEC,
            "Act 2",
            (sim.EquippedSkill(name="Cyclone", role="clear", weapon_sets=frozenset({1})),),
        ),
        (
            specs.MAA_SWORD_SPEC,
            "Mid",
            (sim.EquippedSkill(name="Cyclone", role="clear", weapon_sets=frozenset({1})),),
        ),
        (
            specs.CHAYULA_DAGGER_SPEC,
            "Late",
            (
                sim.EquippedSkill(name="Whirling Blades", role="clear", weapon_sets=frozenset({1})),
                sim.EquippedSkill(name="Shadow Assault", role="boss", weapon_sets=frozenset({2})),
            ),
        ),
        (
            specs.CHAYULA_DAGGER_SPEC,
            "Chase",
            (
                sim.EquippedSkill(name="Whirling Blades", role="clear", weapon_sets=frozenset({1})),
                sim.EquippedSkill(name="Shadow Assault", role="boss", weapon_sets=frozenset({2})),
            ),
        ),
    ],
)
def test_audit_allows_valid_clear_skills(
    spec: specs.BuildSpec,
    stage_name: str,
    skills: tuple[sim.EquippedSkill, ...],
) -> None:
    report = _run_audit(spec, stage_name, skills)
    assert report.findings_with_code("DISALLOWED_CLEAR_SKILL") == []


@pytest.mark.parametrize(
    ("kind", "name"),
    [
        ("skill", "Eviscerate"),
        ("skill", "Infernal Step"),
        ("skill", "Cyclone"),
        ("skill", "Rending Dash"),
        ("unique", "Oro's Sacrifice"),
    ],
)
def test_zh_tw_entries_have_no_ascii_letters(kind: str, name: str) -> None:
    val = export._loc_skill(name, "zh_TW") if kind == "skill" else export._loc_unique(name, "zh_TW")
    assert val
    assert val != name
    assert not any(ch.isascii() and ch.isalpha() for ch in val), f"Unexpected ASCII letter in {name!r} -> {val!r}"


@pytest.mark.parametrize("stage_name", ["Late", "Chase"])
def test_audit_enforces_maa_boss_skill_worldcutter(stage_name: str) -> None:
    bad = _run_audit(
        specs.MAA_SWORD_SPEC,
        stage_name,
        (
            sim.EquippedSkill(name="Eviscerate", role="clear", weapon_sets=frozenset({1})),
            sim.EquippedSkill(name="Perforate", role="boss", weapon_sets=frozenset({2})),
        ),
    )
    findings = bad.findings_with_code("DISALLOWED_BOSS_SKILL")
    assert len(findings) == 1
    assert findings[0].pillar == 1
    assert findings[0].severity == "CRITICAL"
    assert findings[0].details.get("boss_skill") == "Perforate"

    good = _run_audit(
        specs.MAA_SWORD_SPEC,
        stage_name,
        (
            sim.EquippedSkill(name="Eviscerate", role="clear", weapon_sets=frozenset({1})),
            sim.EquippedSkill(name="Worldcutter", role="boss", weapon_sets=frozenset({2})),
        ),
    )
    assert good.findings_with_code("DISALLOWED_BOSS_SKILL") == []
    assert good.findings_with_code("DISALLOWED_CLEAR_SKILL") == []


def test_audit_does_not_restrict_maa_boss_skill_before_late() -> None:
    rep = _run_audit(
        specs.MAA_SWORD_SPEC,
        "Mid",
        (
            sim.EquippedSkill(name="Cyclone", role="clear", weapon_sets=frozenset({1})),
            sim.EquippedSkill(name="Perforate", role="boss", weapon_sets=frozenset({2})),
        ),
    )
    assert rep.findings_with_code("DISALLOWED_BOSS_SKILL") == []
    assert rep.findings_with_code("DISALLOWED_CLEAR_SKILL") == []
