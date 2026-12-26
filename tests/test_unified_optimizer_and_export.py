"""Fast, deterministic end-to-end tests for the unified Wave 2 optimizer, exporter, 4-pillar auditor, and CLI.

Covers:
  1. Unified optimizer (`fast` mode) on MONK_DAGGER_SPEC, MAA_SWORD_SPEC, AND a custom Ranger BuildSpec
     (zero hardcoded Monk/MAA assumptions) across representative Campaign + Endgame stages, verifying
     legality, roll_policy, positive DPS, mana/life/self-drain sustain, Late >=75% Ele Res & >=12k EHP,
     0-respec campaign progression, lossless JSON round-trip, and 4-pillar audit pass.
  2. Adversarial auditor tests injecting 7 concrete bugs and asserting every single one fails with
     CRITICAL or HIGH findings.
  3. Unified EN (`monk_dagger`) and `zh_TW` (`maa_sword`) exporter tests (schema, balanced braces,
     valid PoB2 XML weapon-set attributes, dual-set EHP verification wiring, zero global `BASES` mutation).
  4. CLI smoke test (`sebbuild unified ... --fast --no-upload --skip-pob-ehp --stages act1,early` + `--audit-only`).
  5. Minimal `core/` regression tests (`Weapon3`/`Offhand3` in `roll_policy` + `skill_search` kwargs).
"""

from __future__ import annotations

import copy
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import jsonschema
import pytest

from sebbuild_poe2 import cli
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified import (
    MAA_SWORD_SPEC,
    MONK_DAGGER_SPEC,
    EquippedSkill,
    OptimizerConfig,
    UnifiedBuildResults,
    audit_unified_results,
    build_stage_build_doc,
    build_stage_rare_item,
    evaluate_build_state,
    export_unified_build,
    make_custom_build_spec,
    optimize_build,
    verify_dual_weapon_set_pob_ehp,
)

_REP_STAGES = ("act1", "act2", "act6", "early", "late")


@pytest.fixture(scope="module")
def monk_results() -> UnifiedBuildResults:
    return optimize_build(MONK_DAGGER_SPEC, stages=_REP_STAGES, config=OptimizerConfig.fast())


@pytest.fixture(scope="module")
def maa_results() -> UnifiedBuildResults:
    return optimize_build(MAA_SWORD_SPEC, stages=_REP_STAGES, config=OptimizerConfig.fast())


@pytest.fixture(scope="module")
def custom_ranger_results() -> UnifiedBuildResults:
    ranger_spec = make_custom_build_spec(
        build_id="ranger_1h_sword_test",
        display_name="Ranger Sword Test",
        class_name="Ranger",
        allowed_ascendancies=("Ranger1", "Ranger3"),
        allowed_weapon_classes=("One Hand Swords",),
        dual_wield_allowed=True,
        default_armour_archetypes=("ev", "ev_es"),
    )
    return optimize_build(ranger_spec, stages=("act1", "early"), config=OptimizerConfig.fast())


# ---------------------------------------------------------------------------
# 1. End-to-End Unified Optimizer (Monk, MAA, and Custom Ranger BuildSpec)
# ---------------------------------------------------------------------------


def _assert_build_results_healthy(results: UnifiedBuildResults, *, expect_late: bool = True) -> None:
    ordered = results.ordered_stages()
    assert len(ordered) >= 2

    prev_sr = None
    for sr in ordered:
        st = sr.state
        s = sr.sim
        assert s.legal is True, f"{results.spec.build_id} {sr.stage_name} illegal: {s.violations}"
        assert s.violations == []
        assert s.boss.dps > 0.0
        assert s.clear.dps > 0.0
        assert s.boss.mana_ok is True
        assert s.boss.life_ok is True
        assert s.clear.mana_ok is True
        assert s.clear.life_ok is True
        assert s.expedition.self_drain_ok is True

        # Verify roll_policy on every rare item
        for sl, it in st.items.items():
            assert it.ilvl <= st.stage.ilvl_cap
            assert it.req_lv <= st.stage.char_lv
            if it.rarity == "Rare":
                errs = rp.validate_rare_item_policy(
                    st.stage.tier,
                    slot=sl,
                    item_name=it.name,
                    explicit_lines=it.all_explicit_lines(),
                    affix_tiers=[a.affix_tier for a in it.affixes],
                    affix_mod_count=len(it.affixes),
                )
                assert errs == [], f"{sr.stage_name} {sl} roll_policy failed: {errs}"

        if st.stage.require_ele_res_cap:
            for dsum in (s.defense_ws1, s.defense_ws2):
                assert dsum.net_fire_res_pct >= 75.0 - 1e-6
                assert dsum.net_cold_res_pct >= 75.0 - 1e-6
                assert dsum.net_light_res_pct >= 75.0 - 1e-6
            assert s.pob_ehp_est >= st.stage.min_pob_ehp

        # Monotonic Campaign respec (0 across Acts 1 -> 2 -> 6) and bounded Act 6 -> Early (<= 10)
        if (
            prev_sr is not None
            and st.stage.max_respec_from_prev is not None
            and (st.stage.is_campaign or prev_sr.stage_num == sr.stage_num - 1)
        ):
            rep = mech.measure_stage_respec(
                set(prev_sr.state.shared_nodes) | set(prev_sr.state.ws1_nodes) | set(prev_sr.state.ws2_nodes),
                set(st.shared_nodes) | set(st.ws1_nodes) | set(st.ws2_nodes),
                prev_sr.state.travel_map,
                st.travel_map,
            )
            assert rep.respec_points <= st.stage.max_respec_from_prev, (
                f"{prev_sr.stage_name}->{sr.stage_name} respec={rep.respec_points} > {st.stage.max_respec_from_prev}"
            )
        prev_sr = sr

    # Act 1 compact tree must be genuinely exhaustively certified
    act1 = results.stage("Act 1")
    assert act1.optimality_audit is not None
    assert act1.optimality_audit.passive_audit_complete is True
    assert act1.optimality_audit.is_provably_local_optimum is True

    if expect_late:
        late = results.stage("Late")
        assert late.sim.defense_ws1.net_fire_res_pct >= 75.0
        assert late.sim.defense_ws1.net_cold_res_pct >= 75.0
        assert late.sim.defense_ws1.net_light_res_pct >= 75.0
        assert late.sim.pob_ehp_est >= 12000.0

    # 4-pillar audit must pass cleanly
    report = audit_unified_results(results)
    assert report.passed is True, f"Audit failed: {[f for f in report.findings if f.severity in ('CRITICAL', 'HIGH')]}"


def test_unified_optimizer_monk_dagger_and_roundtrip(monk_results: UnifiedBuildResults, tmp_path: Path) -> None:
    _assert_build_results_healthy(monk_results, expect_late=True)

    # Lossless JSON round-trip (`to_dict`/`from_dict` & `save_json`/`load_json`)
    jpath = tmp_path / "monk_unified.json"
    monk_results.save_json(jpath)
    reloaded = UnifiedBuildResults.load_json(jpath, spec=MONK_DAGGER_SPEC)
    assert set(reloaded.stages.keys()) == set(monk_results.stages.keys())
    for k, orig in monk_results.stages.items():
        got = reloaded.stages[k]
        assert got.state.ascendancy_id == orig.state.ascendancy_id
        assert got.state.shared_nodes == orig.state.shared_nodes
        assert got.state.travel_map == orig.state.travel_map
        assert got.state.skills == orig.state.skills
        assert set(got.state.items.keys()) == set(orig.state.items.keys())
        assert got.sim.objective == pytest.approx(orig.sim.objective, rel=1e-6)
        assert got.sim.boss.dps == pytest.approx(orig.sim.boss.dps, rel=1e-6)


def test_unified_optimizer_maa_sword(maa_results: UnifiedBuildResults) -> None:
    _assert_build_results_healthy(maa_results, expect_late=True)


def test_unified_optimizer_custom_ranger_spec(custom_ranger_results: UnifiedBuildResults) -> None:
    _assert_build_results_healthy(custom_ranger_results, expect_late=False)
    # Also verify a custom Ranger Bow BuildSpec configures cleanly without Monk/MAA assumptions
    bow_spec = make_custom_build_spec(
        build_id="ranger_bow_smoke",
        display_name="Ranger Bow Smoke",
        class_name="Ranger",
        allowed_ascendancies=("Ranger1", "Ranger3"),
        allowed_weapon_classes=("Bows",),
        dual_wield_allowed=False,
    )
    assert bow_spec.class_name == "Ranger"
    assert bow_spec.allowed_weapon_classes == ("Bows",)
    assert bow_spec.dual_wield_allowed is False


# ---------------------------------------------------------------------------
# 2. Adversarial 4-Pillar Auditor Tests (Every Injected Bug Caught!)
# ---------------------------------------------------------------------------


def _clone_single_stage(results: UnifiedBuildResults, stage_key: str) -> UnifiedBuildResults:
    sr = results.stage(stage_key)
    data = UnifiedBuildResults(
        spec=results.spec, stages={sr.stage_num: sr}, config_summary=results.config_summary
    ).to_dict()
    return UnifiedBuildResults.from_dict(data, spec=results.spec)


def test_auditor_adversarial_all_seven_injected_bugs(monk_results: UnifiedBuildResults) -> None:
    """Adversarially inject all 7 audit failure modes onto valid Monk results and verify every single one fails."""
    # (a) Stale prose mentioning `Infernal Cry` when NOT on the skill bar
    sub_a1 = _clone_single_stage(monk_results, "Act 1")
    sr_a1 = sub_a1.stage("Act 1")
    doc = build_stage_build_doc(sr_a1, pob_url="https://poe.ninja/poe2/pob/local-test")
    assert all(eq.name != "Infernal Cry" for eq in sr_a1.state.skills)
    doc_stale = copy.deepcopy(doc)
    doc_stale["description"] = doc_stale["description"] + "\n<orange>{Warcry:} Infernal Cry"
    rep_stale = audit_unified_results(sub_a1, stage_docs={sr_a1.stage_num: doc_stale})
    assert rep_stale.passed is False
    assert any(f.code == "STALE_PROSE_SKILL" and f.severity in ("CRITICAL", "HIGH") for f in rep_stale.findings)

    # (b) Mislabeled Weapon Set (`Set II`-only skill listed under `Set I`)
    st_ws = copy.copy(sr_a1.state)
    eq0 = st_ws.skills[0]
    st_ws.skills = (
        EquippedSkill(
            name=eq0.name,
            supports=eq0.supports,
            gem_lv=eq0.gem_lv,
            quality=eq0.quality,
            weapon_sets=frozenset({2}),
            role=eq0.role,
            enabled=True,
        ),
        *st_ws.skills[1:],
    )
    sr_ws = copy.copy(sr_a1)
    sr_ws.state = st_ws
    sub_ws = UnifiedBuildResults(spec=sub_a1.spec, stages={sr_ws.stage_num: sr_ws})
    doc_mis = copy.deepcopy(doc)
    doc_mis["description"] = f"<rgb(110, 195, 255)>{{Set I:}} {eq0.name}"
    rep_mis = audit_unified_results(sub_ws, stage_docs={sr_ws.stage_num: doc_mis}, recheck_optimality=False)
    assert rep_mis.passed is False
    assert any(f.code == "MISLABELED_WEAPON_SET" and f.severity in ("CRITICAL", "HIGH") for f in rep_mis.findings)

    # (c) Dead Parry notable (`33400` Reverberating Parry) on a non-Parry build
    sub_parry = _clone_single_stage(monk_results, "Act 1")
    sr_parry = sub_parry.stage("Act 1")
    sr_parry.state.shared_nodes = (*sr_parry.state.shared_nodes[:-1], "33400")
    rep_parry = audit_unified_results(sub_parry, recheck_optimality=False)
    assert rep_parry.passed is False
    assert any(f.code == "DEAD_ARCHETYPE_PASSIVE" and f.severity in ("CRITICAL", "HIGH") for f in rep_parry.findings)

    # (d) Unspent >= 20 Spirit when `Clarity I` / `Vitality I` fits and improves score/sustain
    sub_sp = _clone_single_stage(monk_results, "Act 6")
    sr_sp = sub_sp.stage("Act 6")
    non_spirit = [e for e in sr_sp.state.skills if e.role in ("boss", "clear")]
    sr_sp.state.skills = (
        *non_spirit[:1],
        EquippedSkill(
            name="Wind Dancer", supports=(), gem_lv=4, quality=0, weapon_sets=frozenset({1, 2}), role="spirit"
        ),
    )
    sr_sp.sim = evaluate_build_state(sr_sp.state)
    assert sr_sp.sim.spirit_ledger.unreserved_spirit >= 20.0
    rep_sp = audit_unified_results(sub_sp, recheck_optimality=False)
    assert rep_sp.passed is False
    assert any(f.code == "UNSPENT_SPIRIT_CAPACITY" and f.severity in ("CRITICAL", "HIGH") for f in rep_sp.findings)

    # (e) Suboptimal passive tree where a legal 1-for-1 swap strictly improves score
    sub_opt = _clone_single_stage(monk_results, "Act 1")
    sr_opt = sub_opt.stage("Act 1")
    graph = tg.TreeGraph(
        class_name=sub_opt.spec.class_name, ascendancy_id=sr_opt.state.ascendancy_id, roots=[sub_opt.spec.tree_root]
    )
    swaps = ets.enumerate_all_legal_1for1_swaps(sr_opt.state.shared_nodes, sub_opt.spec.tree_root, graph)
    assert swaps
    base_obj = sr_opt.sim.objective
    worse_nodes = None
    cur_set = set(sr_opt.state.shared_nodes)
    for u, v in swaps[:40]:
        cand_nodes = tuple(sorted((cur_set - {u}) | {v}, key=lambda s: int(s) if s.isdigit() else 10**9))
        cand_st = copy.copy(sr_opt.state)
        cand_st.shared_nodes = cand_nodes
        r = evaluate_build_state(cand_st)
        if r.legal and r.objective < base_obj - 1e-3:
            worse_nodes = cand_nodes
            break
    assert worse_nodes is not None, "Could not construct a legal strictly suboptimal Act 1 tree"
    sr_opt.state.shared_nodes = worse_nodes
    sr_opt.sim = evaluate_build_state(sr_opt.state)
    sr_opt.optimality_audit = None
    rep_opt = audit_unified_results(sub_opt, recheck_optimality=True)
    assert rep_opt.passed is False
    assert any(f.code == "SUBOPTIMAL_PASSIVE_TREE" and f.severity in ("CRITICAL", "HIGH") for f in rep_opt.findings)

    # (f) Late stage with < 75% Elemental Resistance
    sub_late = _clone_single_stage(monk_results, "Late")
    sr_late = sub_late.stage("Late")
    for sl in ("BodyArmour1", "Helm1", "Gloves1", "Boots1", "Amulet1", "Ring1", "Ring2", "Belt1"):
        if sl in sr_late.state.items and sr_late.state.items[sl].rarity == "Rare":
            base_nm = sr_late.state.items[sl].base_name
            sr_late.state.items[sl] = build_stage_rare_item(sl, base_nm, MONK_DAGGER_SPEC.stage("Mid"), "ev_es")
    sr_late.sim = evaluate_build_state(sr_late.state)
    assert (
        min(
            sr_late.sim.defense_ws1.net_fire_res_pct,
            sr_late.sim.defense_ws1.net_cold_res_pct,
            sr_late.sim.defense_ws1.net_light_res_pct,
        )
        < 75.0
    )
    rep_late = audit_unified_results(sub_late, recheck_optimality=False)
    assert rep_late.passed is False
    assert any(f.code in ("ELE_RES_BELOW_75", "ELE_RES_UNCAP") and f.severity == "CRITICAL" for f in rep_late.findings)

    # (g) Campaign item exceeding stage.ilvl_cap
    sub_ilvl = _clone_single_stage(monk_results, "Act 1")
    sr_ilvl = sub_ilvl.stage("Act 1")
    bad_item = copy.deepcopy(sr_ilvl.state.items["Weapon1"])
    bad_item.ilvl = sr_ilvl.state.stage.ilvl_cap + 10
    sr_ilvl.state.items["Weapon1"] = bad_item
    sr_ilvl.sim = evaluate_build_state(sr_ilvl.state)
    rep_ilvl = audit_unified_results(sub_ilvl, recheck_optimality=False)
    assert rep_ilvl.passed is False
    assert any(f.code in ("ITEM_ILVL_CAP", "ILVL_EXCEEDED") and f.severity == "CRITICAL" for f in rep_ilvl.findings)


# ---------------------------------------------------------------------------
# 3. Exporter Tests (EN & zh_TW, Schema, PoB2 XML, Dual-Set EHP, Global State)
# ---------------------------------------------------------------------------


def _assert_export_valid(
    results: UnifiedBuildResults,
    expected_locale: str,
    out_dir: Path,
) -> None:
    schema = se.load_build_schema()
    validator = jsonschema.Draft202012Validator(schema)

    summary = export_unified_build(results, output_dir=out_dir, upload=False, verify_pob_ehp=False)
    assert summary.locale == expected_locale
    assert summary.uploaded is False
    assert summary.xml_path.is_file()
    assert summary.code_path.is_file()
    assert len(summary.stage_files) == len(results.stages)

    # Verify every .build file against Draft 2020-12 schema & balanced braces
    for fpath in summary.stage_files.values():
        doc = json.loads(fpath.read_text(encoding="utf-8"))
        assert list(validator.iter_errors(doc)) == []
        se.check_balanced_braces(doc["description"], label=str(fpath))
        assert len([ln for ln in doc["description"].splitlines() if ln.strip()]) <= 8

    # Verify PoB2 XML parses cleanly with lowercase set1/set2 attributes
    xml_text = summary.xml_path.read_text(encoding="utf-8")
    root = ET.fromstring(xml_text)
    assert len(root.findall("./Tree/Spec")) == len(results.stages)
    for sk_el in root.findall("./Skills/SkillSet/Skill"):
        assert sk_el.attrib.get("set1") in ("true", "false")
        assert sk_el.attrib.get("set2") in ("true", "false")

    # Full 4-pillar audit including Pillar 4 (exported files on disk!) must pass
    rep = audit_unified_results(results, export_dir=out_dir)
    assert rep.passed is True, f"{results.spec.build_id} export audit failed: {rep.findings}"


def test_exporter_en_monk_dual_ehp_and_zero_global_mutation(
    monk_results: UnifiedBuildResults,
    tmp_path: Path,
) -> None:
    bases_before = set(im.BASES.keys())
    _assert_export_valid(monk_results, "en", tmp_path / monk_results.spec.build_id)

    # Verify dual-set PoB EHP gate checks BOTH WS1 and WS2 XMLs with matching main skill bindings
    seen_xmls: list[str] = []

    def _mock_measure(xml_str: str) -> dict[str, float]:
        seen_xmls.append(xml_str)
        return {"late": 14500.0, "chase": 18200.0}

    dual_res = verify_dual_weapon_set_pob_ehp(monk_results, measure_fn=_mock_measure)
    assert set(dual_res.keys()) == {"ws1", "ws2"}
    assert len(seen_xmls) == 2

    # Global `core.item_model.BASES` must NEVER be mutated
    assert set(im.BASES.keys()) == bases_before


def test_exporter_zh_tw_maa(
    maa_results: UnifiedBuildResults,
    tmp_path: Path,
) -> None:
    bases_before = set(im.BASES.keys())
    _assert_export_valid(maa_results, "zh_TW", tmp_path / maa_results.spec.build_id)
    assert set(im.BASES.keys()) == bases_before


# ---------------------------------------------------------------------------
# 4. CLI Smoke Test (`sebbuild unified ...`)
# ---------------------------------------------------------------------------


def test_cli_unified_smoke_and_audit_only(tmp_path: Path) -> None:
    out_dir = tmp_path / "cli_out"
    res_json = tmp_path / "cli_results.json"

    rc = cli.main(
        [
            "unified",
            "monk_dagger",
            "--fast",
            "--no-upload",
            "--skip-pob-ehp",
            "--stages",
            "act1,early",
            "--output-dir",
            str(out_dir),
            "--results-json",
            str(res_json),
        ]
    )
    assert rc == 0
    assert res_json.is_file()
    assert (out_dir / "pob2" / "monk_dagger_1.0.xml").is_file()
    assert len(list((out_dir / "stages").glob("*.build"))) == 2

    # Re-run with --audit-only against the saved results JSON & exported files
    rc_audit = cli.main(
        [
            "unified",
            "monk_dagger",
            "--audit-only",
            "--output-dir",
            str(out_dir),
            "--results-json",
            str(res_json),
        ]
    )
    assert rc_audit == 0


# ---------------------------------------------------------------------------
# 5. Core Regression Tests (`Weapon3`/`Offhand3` + `skill_search` kwargs)
# ---------------------------------------------------------------------------


def test_core_roll_policy_recognizes_weapon3_offhand3_as_weapon_slots() -> None:
    for slot in ("Weapon3", "Offhand3"):
        errs = rp.validate_rare_item_policy(
            "campaign",
            slot=slot,
            item_name="Test WS3 Weapon",
            explicit_lines=["50% increased Physical Damage", "Adds 5 to 10 Physical Damage"],
            affix_mod_count=2,
        )
        assert errs == [], f"{slot} should be validated as a weapon slot, got {errs}"


def test_core_skill_search_fixed_point_kwargs_regression() -> None:
    def _eval_bars(bars: dict[str, tuple[str, ...]]) -> tuple[float, dict]:
        sups = bars["Viper Strike"]
        return (1.0 + 0.25 * len(sups), {})

    res = sks.optimize_all_skill_supports_fixed_point(
        {"Viper Strike": ()},
        _eval_bars,
        char_lv=16,
        max_support_tier=1,
        allow_lineage=False,
        max_links_by_skill={"Viper Strike": 2},
        candidate_pools_by_skill={"Viper Strike": ("Rage I", "Brutality I", "Fire Attunement")},
        enable_2swap=False,
    )
    assert len(res.skill_bars["Viper Strike"]) == 2
    assert res.converged is True
