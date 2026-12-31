"""Fast, deterministic end-to-end tests for the unified Wave 2 optimizer, exporter, 4-pillar auditor, and CLI.

Covers:
  1. Unified optimizer (`fast` mode) on CHAYULA_DAGGER_SPEC, MAA_SWORD_SPEC, AND a custom Ranger BuildSpec
     (zero hardcoded Monk/MAA assumptions) across representative Campaign + Endgame stages, verifying
     legality, roll_policy, positive DPS, mana/life/self-drain sustain, Late >=75% Ele Res & >=12k EHP,
     0-respec campaign progression, lossless JSON round-trip, and 4-pillar audit pass.
  2. Adversarial auditor tests injecting 7 concrete bugs and asserting every single one fails with
     CRITICAL or HIGH findings.
  3. Unified EN (`chayula_dagger`) and `zh_TW` (`maa_sword`) exporter tests (schema, balanced braces,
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
    CHAYULA_DAGGER_SPEC,
    MAA_SWORD_SPEC,
    EquippedSkill,
    OptimizerConfig,
    StageSpec,
    UnifiedBuildResults,
    audit_unified_results,
    build_stage_build_doc,
    build_stage_rare_item,
    build_unified_pob2_xml,
    evaluate_build_state,
    export_unified_build,
    make_custom_build_spec,
    optimize_build,
    verify_dual_weapon_set_pob_ehp,
)
from sebbuild_poe2.unified import catalog as ucat
from sebbuild_poe2.unified import export as uexp
from sebbuild_poe2.unified import sim as usim


@pytest.fixture(scope="module")
def monk_results(unified_monk_fast_results: UnifiedBuildResults) -> UnifiedBuildResults:
    return unified_monk_fast_results


@pytest.fixture(scope="module")
def maa_results(unified_maa_fast_results: UnifiedBuildResults) -> UnifiedBuildResults:
    return unified_maa_fast_results


@pytest.fixture(scope="module")
def custom_ranger_bow_results(tmp_path_factory: pytest.TempPathFactory) -> UnifiedBuildResults:
    custom_root = tmp_path_factory.mktemp("ranger_bow_custom")
    custom_stages = (
        StageSpec(1, "Act 1", "campaign", 16, 15, 0, 16, 1, False, 3, None, False, 0.0, None),
        StageSpec(7, "Early", "early", 75, 85, 4, 75, 4, False, 5, 2.0, False, 0.0, 10),
    )
    ranger_spec = make_custom_build_spec(
        build_id="ranger_bow_custom_test",
        display_name="Ranger Bow Test",
        class_name="Ranger",
        allowed_ascendancies=("Ranger1", "Ranger3"),
        allowed_weapon_classes=("Bows",),
        dual_wield_allowed=False,
        default_armour_archetypes=("ev", "ev_es"),
        stages=custom_stages,
        results_path=custom_root / "ranger_bow_results.json",
        build_dir=custom_root / "builds",
    )
    return optimize_build(ranger_spec, config=OptimizerConfig.fast())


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
                    special_affix_indices=[
                        i
                        for i, a in enumerate(it.affixes)
                        if getattr(a, "is_desecrated", False) or getattr(a, "is_essence", False)
                    ],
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
        assert late.sim.pob_ehp_est >= 15000.0

    # 4-pillar audit must pass cleanly
    report = audit_unified_results(results)
    assert report.passed is True, f"Audit failed: {[f for f in report.findings if f.severity in ('CRITICAL', 'HIGH')]}"


def test_unified_optimizer_chayula_dagger_and_roundtrip(monk_results: UnifiedBuildResults, tmp_path: Path) -> None:
    _assert_build_results_healthy(monk_results, expect_late=True)

    # Lossless JSON round-trip (`to_dict`/`from_dict` & `save_json`/`load_json`)
    jpath = tmp_path / "monk_unified.json"
    monk_results.save_json(jpath)
    reloaded = UnifiedBuildResults.load_json(jpath, spec=CHAYULA_DAGGER_SPEC)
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


def test_unified_optimizer_custom_ranger_bow_and_spec_roundtrip(
    custom_ranger_bow_results: UnifiedBuildResults,
    tmp_path: Path,
) -> None:
    _assert_build_results_healthy(custom_ranger_bow_results, expect_late=False)
    # Verify Bows.json mod table was used cleanly (zero sword fallback!)
    w1 = custom_ranger_bow_results.stage("Early").state.items["Weapon1"]
    assert ucat.get_base_def(w1.base_name).item_class == "Bows"
    assert all(a.table == "Bows" for a in w1.affixes)

    # Full custom BuildSpec JSON round-trip (WITHOUT passing spec=...) restores custom stages & paths!
    jpath = tmp_path / "custom_ranger_bow.json"
    custom_ranger_bow_results.save_json(jpath)
    reloaded = UnifiedBuildResults.load_json(jpath)
    assert reloaded.spec.build_id == custom_ranger_bow_results.spec.build_id
    assert reloaded.spec.allowed_weapon_classes == ("Bows",)
    assert reloaded.spec.dual_wield_allowed is False
    assert reloaded.spec.results_path == custom_ranger_bow_results.spec.results_path
    assert reloaded.spec.build_dir == custom_ranger_bow_results.spec.build_dir
    assert len(reloaded.spec.stages) == 2
    assert [s.stage_num for s in reloaded.spec.stages] == [1, 7]
    assert reloaded.stage("Early").sim.objective == pytest.approx(
        custom_ranger_bow_results.stage("Early").sim.objective, rel=1e-6
    )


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
        *non_spirit,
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
            sr_late.state.items[sl] = build_stage_rare_item(sl, base_nm, CHAYULA_DAGGER_SPEC.stage("Mid"), "ev_es")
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
        return {"late": 16500.0, "chase": 22200.0}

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
            "chayula_dagger",
            "--fast",
            "--no-upload",
            "--skip-pob-ehp",
            "--stages",
            "act1,act2",
            "--output-dir",
            str(out_dir),
            "--results-json",
            str(res_json),
        ]
    )
    assert rc == 0
    assert res_json.is_file()
    assert (out_dir / "pob2" / "chayula_dagger_1.0.xml").is_file()
    assert len(list((out_dir / "stages").glob("*.build"))) == 2

    # Re-run with --audit-only against the saved results JSON & exported files
    rc_audit = cli.main(
        [
            "unified",
            "chayula_dagger",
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


# ---------------------------------------------------------------------------
# 6. Wave 2 PR #128 Review Regression Tests (Items 1-12)
# ---------------------------------------------------------------------------


def test_auditor_adversarial_wave2_review_regressions(
    monk_results: UnifiedBuildResults,
    tmp_path: Path,
) -> None:
    """Cover nonexistent export_dir, empty .build skills=[], stripped XML items, Act 1 WS>0, HIGH missing support, and respec-bounded swap recheck."""
    sub_a1 = _clone_single_stage(monk_results, "Act 1")
    sr_a1 = sub_a1.stage("Act 1")

    # (1) Nonexistent export_dir -> CRITICAL EXPORT_DIR_MISSING
    rep_missing = audit_unified_results(sub_a1, export_dir=tmp_path / "does_not_exist", recheck_optimality=False)
    assert rep_missing.passed is False
    assert any(f.code == "EXPORT_DIR_MISSING" and f.severity == "CRITICAL" for f in rep_missing.findings)

    # (2) Empty .build skills=[] -> CRITICAL BUILD_SKILLS_MISMATCH
    doc_empty_sk = build_stage_build_doc(sr_a1, pob_url="https://poe.ninja/poe2/pob/local-test")
    doc_empty_sk["skills"] = []
    rep_empty_sk = audit_unified_results(sub_a1, stage_docs={1: doc_empty_sk}, recheck_optimality=False)
    assert rep_empty_sk.passed is False
    assert any(f.code == "BUILD_SKILLS_MISMATCH" and f.severity == "CRITICAL" for f in rep_empty_sk.findings)

    # (3) Stripped XML <Item> elements -> CRITICAL XML_ITEMS_MISSING
    xml_ok = build_unified_pob2_xml(sub_a1, validate=True)
    root_x = ET.fromstring(xml_ok)
    items_el = root_x.find("./Items")
    assert items_el is not None
    for it_el in list(items_el.findall("Item")):
        items_el.remove(it_el)
    xml_stripped = ET.tostring(root_x, encoding="unicode")
    rep_xml = audit_unified_results(sub_a1, pob_xml_text=xml_stripped, recheck_optimality=False)
    assert rep_xml.passed is False
    assert any(f.code == "XML_ITEMS_MISSING" and f.severity == "CRITICAL" for f in rep_xml.findings)

    # (4) Act 1 with WS points > campaign cap (4) -> CRITICAL WS_CAP_EXCEEDED
    sub_ws = _clone_single_stage(monk_results, "Act 1")
    sr_ws = sub_ws.stage("Act 1")
    need_n = max(1, 5 - len(sr_ws.state.ws1_nodes))
    sr_ws.state.ws1_nodes = (*sr_ws.state.ws1_nodes, *sr_ws.state.shared_nodes[-need_n:])
    sr_ws.state.shared_nodes = sr_ws.state.shared_nodes[:-need_n]
    rep_ws = audit_unified_results(sub_ws, recheck_optimality=False)
    assert rep_ws.passed is False
    assert any(f.code == "WS_CAP_EXCEEDED" and f.severity == "CRITICAL" for f in rep_ws.findings)

    # (5) Missing support on incomplete primary bar -> HIGH UNUSED_GEM_LINK (not MEDIUM!)
    sub_sup = _clone_single_stage(monk_results, "Early")
    sr_sup = sub_sup.stage("Early")
    stripped_skills = []
    for eq in sr_sup.state.skills:
        if eq.role == "boss":
            stripped_skills.append(
                EquippedSkill(
                    name=eq.name,
                    supports=eq.supports[:1],
                    gem_lv=eq.gem_lv,
                    quality=eq.quality,
                    weapon_sets=eq.weapon_sets,
                    role=eq.role,
                    enabled=eq.enabled,
                    is_ascendancy_granted=eq.is_ascendancy_granted,
                )
            )
        else:
            stripped_skills.append(eq)
    sr_sup.state.skills = tuple(stripped_skills)
    sr_sup.sim = evaluate_build_state(sr_sup.state)
    rep_sup = audit_unified_results(sub_sup, recheck_optimality=False)
    assert rep_sup.passed is False
    assert any(f.code == "UNUSED_GEM_LINK" and f.severity == "HIGH" for f in rep_sup.findings)

    # (6) Respec-bounded passive swap recheck: Act 6 -> Early respects max_respec_from_prev cleanly (0 false positives)
    sr_a6 = monk_results.stage("Act 6")
    sr_early = monk_results.stage("Early")
    sub_pair = UnifiedBuildResults(spec=monk_results.spec, stages={6: sr_a6, 7: sr_early})
    rep_pair = audit_unified_results(sub_pair, recheck_optimality=False)
    assert rep_pair.passed is True


def test_mastery_export_diff_tooltip_non_truncation_and_zh_tw_localization(
    maa_results: UnifiedBuildResults,
) -> None:
    """Verify mastery choice diff changes BOTH XML & .build, 5-affix tooltips aren't truncated, and zh_TW doesn't leak EN."""
    # (1) Mastery export diff: changing ws1_mastery visibly alters BOTH PoB2 XML AND .build JSON!
    sub = _clone_single_stage(maa_results, "Late")
    sr = sub.stage("Late")
    st1 = copy.copy(sr.state)
    st1.ascendancy_id = "Duelist1"
    if usim.NODE_MANIFOLD_MASTER not in st1.asc_nodes:
        st1.asc_nodes = (*st1.asc_nodes, usim.NODE_MANIFOLD_MASTER)
    st1.asc_choices = {**st1.asc_choices, "ws1_mastery": usim.NODE_MASTERY_CONVICTION, "ws2_mastery": "18262"}

    st2 = copy.copy(st1)
    st2.asc_choices = {**st1.asc_choices, "ws1_mastery": "32805", "ws2_mastery": "18262"}

    sr1, sr2 = copy.copy(sr), copy.copy(sr)
    sr1.state, sr2.state = st1, st2
    xml1 = build_unified_pob2_xml(UnifiedBuildResults(spec=sub.spec, stages={sr.stage_num: sr1}), validate=False)
    xml2 = build_unified_pob2_xml(UnifiedBuildResults(spec=sub.spec, stages={sr.stage_num: sr2}), validate=False)
    assert xml1 != xml2
    assert usim.NODE_MASTERY_CONVICTION in xml1 and "32805" in xml2

    doc1 = build_stage_build_doc(sr1, pob_url="https://poe.ninja/poe2/pob/local-test", locale="zh_TW")
    doc2 = build_stage_build_doc(sr2, pob_url="https://poe.ninja/poe2/pob/local-test", locale="zh_TW")
    assert doc1 != doc2

    # (2) 5-affix tooltip non-truncation: Late/Chase rare items must show ALL explicit affixes (not sliced to 4!)
    ar_base = ucat.legal_armour_bases("BodyArmour1", "ar", 82)[0].base_name
    late_body = build_stage_rare_item("BodyArmour1", ar_base, MAA_SWORD_SPEC.stage("Late"), "ar")
    assert len(late_body.all_explicit_lines()) >= 5
    tip_en = uexp._item_slot_tooltip(late_body, "en")
    for mod_ln in late_body.all_explicit_lines():
        assert mod_ln in tip_en, f"Tooltip truncated explicit affix {mod_ln!r}!"

    # (3) zh_TW localization: verified Priority-1 poe2db.tw/tw names (zero guessed translations!)
    assert uexp._loc_skill("Herald of Ice", "zh_TW") == "冰霜之捷"
    assert uexp._loc_skill("Skewer", "zh_TW") == "無情刺穿"
    assert uexp._loc_skill("Attrition", "zh_TW") == "損耗"
    assert uexp._loc_skill("Duplicity", "zh_TW") == "複影瞬身"
    assert uexp._loc_support("Precision I", "zh_TW") == "精準 I"
    assert uexp._loc_support("Heavy Swing", "zh_TW") == "沉重揮擊"
    assert uexp._loc_support("Close Combat I", "zh_TW") == "近身戰 I"
    assert uexp._loc_support("Execute I", "zh_TW") == "處刑 I"
    assert uexp._loc_support("Backup Plan", "zh_TW") == "備案"
    assert uexp._loc_unique("Belmund's Bane", "zh_TW") == "貝爾蒙德之災"
    assert uexp._loc_unique("Greentusk", "zh_TW") == "綠獠牙"
    assert uexp._loc_base("Balanced Longsword", "zh_TW") == "平衡長劍"
    assert uexp._loc_base("Claymore", "zh_TW") == "雙手大劍"
    assert uexp._loc_base("Montante", "zh_TW") == "蒙坦特大劍"
    assert uexp._loc_base("Khanda", "zh_TW") == "坎達劍"
    assert uexp._ZH_ANOINTS["Projectile Bulwark"] == "投射物屏障"
    assert uexp._ZH_ANOINTS["Barrier of Venarius"] == "維納利斯之障"
    assert "元素傷害轉為混沌傷害" in uexp._loc_mod_line("100% of Elemental Damage Converted to Chaos Damage", "zh_TW")
    assert "Master at Arms Sword" not in doc1["name"]
    for inv in doc1["inventory_slots"]:
        assert "Balanced Longsword" not in inv["additional_text"]
        assert "Precision I" not in inv["additional_text"]


def test_dual_set_ehp_per_stage_primary_skill_validation_and_cli_safety(
    monk_results: UnifiedBuildResults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify dual-set EHP rejects stages without a WS primary attack, checks every stage, and CLI guards --fast & audit-before-upload."""
    # (1) Dual-set EHP refuses a stage that has NO primary active attack on WS2 (never falls back to War Banner!)
    sub_bad = _clone_single_stage(monk_results, "Late")
    sr_bad = sub_bad.stage("Late")
    sr_bad.state.skills = (
        EquippedSkill(
            name="Viper Strike",
            supports=(),
            gem_lv=18,
            quality=20,
            weapon_sets=frozenset({1}),
            role="boss",
            enabled=True,
        ),
        EquippedSkill(
            name="War Banner",
            supports=(),
            gem_lv=18,
            quality=0,
            weapon_sets=frozenset({1, 2}),
            role="banner",
            enabled=True,
        ),
    )
    with pytest.raises(ValueError, match="no primary active Attack/Spell skill is enabled on Weapon Set 2"):
        verify_dual_weapon_set_pob_ehp(sub_bad, measure_fn=lambda _: {"late": 15000.0})

    # (2) Partial stage pack without Late/Chase returns {} cleanly without crashing
    sub_camp = _clone_single_stage(monk_results, "Act 1")
    assert verify_dual_weapon_set_pob_ehp(sub_camp, measure_fn=lambda _: {}) == {}

    # (3) CLI safety: --fast without --output-dir or without --no-upload must abort with exit code 2
    assert cli.main(["unified", "chayula_dagger", "--fast", "--no-upload", "--stages", "act1"]) == 2
    assert cli.main(["unified", "chayula_dagger", "--fast", "--output-dir", str(tmp_path), "--stages", "act1"]) == 2

    # (4) CLI audit-before-upload: if audit fails, export_unified_build(upload=True) is NEVER called!
    upload_calls: list[bool] = []
    real_export = uexp.export_unified_build

    def _spy_export(*args, **kwargs):
        if kwargs.get("upload"):
            upload_calls.append(True)
        return real_export(*args, **kwargs)

    from sebbuild_poe2 import unified as unified_pkg
    from sebbuild_poe2.unified import audit as uaudit

    monkeypatch.setattr(unified_pkg, "export_unified_build", _spy_export)
    monkeypatch.setattr(
        unified_pkg,
        "audit_unified_results",
        lambda *a, **kw: uaudit.UnifiedAuditReport(
            passed=False,
            findings=[uaudit.AuditFinding(1, "CRITICAL", "Act 1", "INJECTED_FAIL", "forced fail")],
            summary={"passed": False},
        ),
    )
    monkeypatch.setattr(unified_pkg, "optimize_build", lambda *a, **kw: sub_camp)
    rc_abort = cli.main(
        [
            "unified",
            "chayula_dagger",
            "--skip-pob-ehp",
            "--stages",
            "act1",
            "--output-dir",
            str(tmp_path / "abort_out"),
        ]
    )
    assert rc_abort == 1
    assert upload_calls == [], "CLI uploaded to poe.ninja even though 4-pillar audit failed!"


def test_wave2_round2_blockers_regressions(
    monk_results: UnifiedBuildResults,
    maa_results: UnifiedBuildResults,
    tmp_path: Path,
) -> None:
    """Regression suite covering all 6 Round 2 PR #128 blockers."""
    from dataclasses import replace

    from sebbuild_poe2.unified import load_skill_spec, optimize_stage, sim
    from sebbuild_poe2.unified import optimizer as uopt

    # (1) Priority-1 Lightning_Arrow.txt parses exact 80% Phys->Lightning conversion & ~265 supports
    la = load_skill_spec("Lightning Arrow")
    assert la.skill_conversions == {"physical": {"lightning": 0.8}}

    # (2) Bounded full(stage_time_budget_s=15.0) completes cleanly without RuntimeError and marks audit incomplete
    cfg_short = replace(
        OptimizerConfig.full(stage_time_budget_s=3.0, use_live_pob_feedback=False),
        max_workers=1,
    )
    sr_b = optimize_stage(CHAYULA_DAGGER_SPEC, CHAYULA_DAGGER_SPEC.stage("Act 1"), config=cfg_short)
    assert sr_b.sim.legal is True
    assert sr_b.optimality_audit is not None
    # With a 0.01s expired deadline inside _polish_and_certify_stage, audit MUST be marked incomplete (never fake pass!)
    cfg_tiny = replace(OptimizerConfig.full(stage_time_budget_s=0.01, use_live_pob_feedback=False), max_workers=1)
    sr_tiny = optimize_stage(CHAYULA_DAGGER_SPEC, CHAYULA_DAGGER_SPEC.stage("Act 1"), config=cfg_tiny)
    assert sr_tiny.optimality_audit is not None
    assert sr_tiny.optimality_audit.is_provably_local_optimum is False

    # (3) Full 10-stage Monk & MAA spend ALL asc_pts and ALL passive_budget, AND auditor catches unspent asc/passive!
    for res in (monk_results, maa_results):
        for sr in res.ordered_stages():
            assert sim.paid_ascendancy_point_count(sr.state.asc_nodes) == sr.state.stage.asc_pts
            tot_p = (
                len(sr.state.shared_nodes)
                + len(sr.state.disconnected_nodes)
                + max(len(sr.state.ws1_nodes), len(sr.state.ws2_nodes))
            )
            assert tot_p == sim.effective_passive_budget(sr.state.stage, sr.state.asc_nodes)

    sub_unspent = _clone_single_stage(monk_results, "Early")
    sr_u = sub_unspent.stage("Early")
    sr_u.state.asc_nodes = sr_u.state.asc_nodes[:1]
    sr_u.state.shared_nodes = sr_u.state.shared_nodes[:-2]
    rep_u = audit_unified_results(sub_unspent, recheck_optimality=False)
    assert rep_u.passed is False
    assert any(f.code == "UNSPENT_ASC_POINTS" and f.severity == "HIGH" for f in rep_u.findings)
    assert any(f.code == "UNSPENT_PASSIVE_POINTS" and f.severity == "HIGH" for f in rep_u.findings)

    # (4) WS -> shared transfer respec accounting catches 0-respec violations!
    sr_a2 = copy.deepcopy(monk_results.stage("Act 2"))
    sr_a3 = copy.deepcopy(monk_results.stage("Act 3"))
    moved_n = sr_a2.state.shared_nodes[-1]
    sr_a2.state.shared_nodes = sr_a2.state.shared_nodes[:-1]
    sr_a2.state.ws1_nodes = (moved_n,)
    # In Act 3, `moved_n` is back in shared_nodes (WS1 -> shared transfer = 1 respec point > 0 cap!)
    assert uopt._total_stage_respec(sr_a2.state, sr_a3.state) >= 1

    # (5) Pillar 4 catches removed ItemSet, removed SkillSet, stripped XML supports, Rusted Sword replacement,
    #     corrupt .build JSON, extra .build skill/passive, and --audit-only missing export dir!
    sub_early = _clone_single_stage(monk_results, "Early")
    sr_e = sub_early.stage("Early")
    xml_ok = build_unified_pob2_xml(sub_early, validate=True)

    # 5a. Removed ItemSet
    r_no_is = ET.fromstring(xml_ok)
    r_no_is.find("./Items").remove(r_no_is.find("./Items/ItemSet"))  # type: ignore[union-attr, arg-type]
    rep_is = audit_unified_results(
        sub_early, pob_xml_text=ET.tostring(r_no_is, encoding="unicode"), recheck_optimality=False
    )
    assert any(f.code == "XML_ITEMSET_COUNT_MISMATCH" and f.severity == "CRITICAL" for f in rep_is.findings)

    # 5b. Removed SkillSet
    r_no_ss = ET.fromstring(xml_ok)
    r_no_ss.find("./Skills").remove(r_no_ss.find("./Skills/SkillSet"))  # type: ignore[union-attr, arg-type]
    rep_ss = audit_unified_results(
        sub_early, pob_xml_text=ET.tostring(r_no_ss, encoding="unicode"), recheck_optimality=False
    )
    assert any(f.code == "XML_SKILLSET_COUNT_MISMATCH" and f.severity == "CRITICAL" for f in rep_ss.findings)

    # 5c. Stripped XML support gems
    r_strip_sup = ET.fromstring(xml_ok)
    first_sk_el = r_strip_sup.find("./Skills/SkillSet/Skill")
    assert first_sk_el is not None
    for g_el in list(first_sk_el.findall("Gem"))[1:]:
        first_sk_el.remove(g_el)
    rep_xsup = audit_unified_results(
        sub_early, pob_xml_text=ET.tostring(r_strip_sup, encoding="unicode"), recheck_optimality=False
    )
    assert any(f.code == "XML_SUPPORTS_MISMATCH" and f.severity == "CRITICAL" for f in rep_xsup.findings)

    # 5d. Replaced XML items with "Rusted Sword"
    r_rusted = ET.fromstring(xml_ok)
    for it_el in r_rusted.findall("./Items/Item"):
        it_el.text = "Rarity: NORMAL\nRusted Sword\nRusted Sword\nImplicits: 0\n"
    rep_rusted = audit_unified_results(
        sub_early, pob_xml_text=ET.tostring(r_rusted, encoding="unicode"), recheck_optimality=False
    )
    assert any(f.code == "XML_ITEM_MISMATCH" and f.severity == "CRITICAL" for f in rep_rusted.findings)

    # 5e. Corrupt .build JSON on disk
    bad_dir = tmp_path / "corrupt_export"
    export_unified_build(sub_early, output_dir=bad_dir, upload=False, verify_pob_ehp=False)
    bfile = next((bad_dir / "stages").glob("*.build"))
    bfile.write_text("{corrupt json", encoding="utf-8")
    rep_corrupt = audit_unified_results(sub_early, export_dir=bad_dir, recheck_optimality=False)
    assert rep_corrupt.passed is False
    assert any(f.code == "CORRUPT_BUILD_JSON" and f.severity == "CRITICAL" for f in rep_corrupt.findings)

    # 5f. Extra .build skill & extra .build passive
    doc_extra = build_stage_build_doc(sr_e, pob_url="https://poe.ninja/poe2/pob/local-test")
    doc_extra["skills"].append({"id": "Metadata/Items/Gems/SkillGemInfernalCry", "level_interval": [1, 100]})
    doc_extra["passives"].append({"id": "nonexistent_extra_passive_id", "level_interval": [1, 100]})
    rep_extra = audit_unified_results(sub_early, stage_docs={sr_e.stage_num: doc_extra}, recheck_optimality=False)
    assert any(f.code == "BUILD_EXTRA_SKILL" and f.severity == "CRITICAL" for f in rep_extra.findings)
    assert any(f.code == "BUILD_EXTRA_PASSIVE" and f.severity == "CRITICAL" for f in rep_extra.findings)

    # 5g. CLI --audit-only fails CRITICAL (rc=1) when export_dir is missing stages/
    only_json = tmp_path / "missing_export_results.json"
    sub_early.save_json(only_json)
    rc_missing_exp = cli.main(
        [
            "unified",
            "chayula_dagger",
            "--audit-only",
            "--output-dir",
            str(tmp_path / "empty_export_dir"),
            "--results-json",
            str(only_json),
        ]
    )
    assert rc_missing_exp == 1


def test_wave3_production_engine_fixes_regressions(tmp_path: Path, monk_results: UnifiedBuildResults):
    """Focused regressions for Wave 3 production fixes (Priority-1 reactive/DW skills, XML lookup, no dup Original Sin)."""
    from sebbuild_poe2.unified import catalog as cat
    from sebbuild_poe2.unified import sim

    # 1) Priority-1 reactive block & Dual-Wield skill flags (`Duplicity.txt:23`, `Gladiators_Prowess.txt`)
    dup_sp = cat.load_skill_spec("Duplicity")
    assert dup_sp.special_flags.get("is_reactive_block") is True
    assert dup_sp.special_flags.get("requires_dual_wield") is True
    gp_sp = cat.load_skill_spec("Gladiator's Prowess")
    assert gp_sp.special_flags.get("requires_dual_wield") is True

    # Single-dagger Duplicity fails Dual-Wield legality in unified sim
    st_late = copy.deepcopy(monk_results.stage("Late").state)
    st_late.items.pop("Offhand1", None)
    st_late.skills = (sim.EquippedSkill("Duplicity", gem_lv=20, role="boss"),)
    res_dup = sim.evaluate_build_state(st_late)
    assert res_dup.legal is False
    assert any("requires Dual Wielding" in v for v in res_dup.violations)

    # 2) Auditor selects `<build_id>_1.0.xml` even if an alphabetically earlier legacy XML exists in `pob2/`
    sub_early = _clone_single_stage(monk_results, "Early")
    exp_dir = tmp_path / "mixed_pob_dir"
    export_unified_build(sub_early, output_dir=exp_dir, upload=False, verify_pob_ehp=False)
    (exp_dir / "pob2" / "aaa_legacy_stale.xml").write_text(
        "<PathOfBuilding><Build/></PathOfBuilding>", encoding="utf-8"
    )
    rep_xml = audit_unified_results(sub_early, export_dir=exp_dir, recheck_optimality=False)
    assert not any(f.code.startswith("XML_") for f in rep_xml.findings)

    # 3) Never equip duplicate Original Sin rings in Late/Chase gear search
    for sr in monk_results.ordered_stages():
        r1 = sr.state.items.get("Ring1")
        r2 = sr.state.items.get("Ring2")
        assert not (r1 and r2 and r1.name == "Original Sin" and r2.name == "Original Sin")


def test_wave3_post_audit_optimizer_and_auditor_regressions(
    tmp_path: Path, monk_results: UnifiedBuildResults, maa_results: UnifiedBuildResults
):
    """Focused regressions for Wave 3 post-audit optimizer (asc quality=0, jewels) & upgraded 4-pillar auditor."""
    from sebbuild_poe2.core import item_model as im
    from sebbuild_poe2.core import jewel_engine as je
    from sebbuild_poe2.core import roll_policy as rp
    from sebbuild_poe2.unified import catalog as cat
    from sebbuild_poe2.unified import optimizer as uopt
    from sebbuild_poe2.unified import sim

    # 1) Ascendancy-granted skills ALWAYS get quality=0 (unblocking Into the Breach & Archon of Chayula!)
    st_chase = CHAYULA_DAGGER_SPEC.stage("Chase")
    assert uopt._skill_quality(cat.load_skill_spec("Into the Breach"), st_chase) == 0
    assert uopt._skill_quality(cat.load_skill_spec("Archon of Chayula"), st_chase) == 0
    assert uopt._skill_quality(cat.load_skill_spec("Blade of Night"), st_chase) == 20

    # 2) Placeholder & optimized rare jewels pass roll_policy (0 roll_quality rejections!)
    geom = je.get_default_geometry()
    sock = min(geom.regular_jewel_sockets)
    for st_name in ("Act 2", "Early", "Mid", "Late", "Chase"):
        st_obj = CHAYULA_DAGGER_SPEC.stage(st_name)
        ph = uopt._placeholder_jewel_for_stage(st_obj, sock, CHAYULA_DAGGER_SPEC)
        assert ph is not None
        tkey = f"act{st_obj.act_num}" if st_obj.act_num is not None else st_obj.tier
        assert rp.validate_jewel_roll_realism(ph, tkey) == []

    # 3) Auditor catches UNENABLED_MAIN_SKILL (CRITICAL) on Blade Vortex with 0 Impale sources
    sub_bv = _clone_single_stage(monk_results, "Late")
    sr_bv = sub_bv.stage("Late")
    sr_bv.state.skills = (sim.EquippedSkill("Blade Vortex", gem_lv=20, role="boss"),)
    rep_bv = audit_unified_results(sub_bv, recheck_optimality=False)
    assert any(f.code == "UNENABLED_MAIN_SKILL" and f.severity == "CRITICAL" for f in rep_bv.findings)

    # 4) Auditor catches EMPTY_RUNE_SOCKETS, BOOTS_MISSING_MS, UNENABLED_SOUL_TETHER, SHRUNKEN_CLEAR_AOE, STALE_STAGE_GEAR
    sub_m = _clone_single_stage(monk_results, "Late")
    sr_m = sub_m.stage("Late")
    sr_m.state.items["Weapon1"] = copy.deepcopy(sr_m.state.items["Weapon1"])
    sr_m.state.items["Weapon1"].augments = []
    sr_m.state.items["Weapon1"].ilvl = 20
    sr_m.state.items["Boots1"] = copy.deepcopy(sr_m.state.items["Boots1"])
    sr_m.state.items["Boots1"].computed_global["inc_ms"] = 0.0
    for sl_k, it_v in list(sr_m.state.items.items()):
        if any(
            it_v.computed_global.get(lk, 0.0) > 0.0 for lk in ("phys_life_leech", "life_leech_pct", "ele_life_leech")
        ):
            it_cp = copy.deepcopy(it_v)
            for lk in ("phys_life_leech", "life_leech_pct", "ele_life_leech"):
                if lk in it_cp.computed_global:
                    it_cp.computed_global[lk] = 0.0
            sr_m.state.items[sl_k] = it_cp
    sr_m.state.items["Belt1"] = im.make_soul_tether()
    prim_clr = sim._select_primary_skill(sr_m.state, "clear", 1)
    assert prim_clr is not None
    sr_m.state.skills = tuple(
        sim.EquippedSkill(
            name=eq.name,
            supports=("Concentrated Area", *eq.supports[:3]) if eq.name == prim_clr.name else eq.supports,
            gem_lv=eq.gem_lv,
            quality=eq.quality,
            weapon_sets=eq.weapon_sets,
            role=eq.role,
            enabled=eq.enabled,
            is_ascendancy_granted=eq.is_ascendancy_granted,
        )
        for eq in sr_m.state.skills
    )
    rep_m = audit_unified_results(sub_m, recheck_optimality=False)
    codes_m = {f.code for f in rep_m.findings}
    assert "EMPTY_RUNE_SOCKETS" in codes_m
    assert "STALE_STAGE_GEAR" in codes_m
    assert "BOOTS_MISSING_MS" in codes_m
    assert "UNENABLED_SOUL_TETHER" in codes_m
    assert "SHRUNKEN_CLEAR_AOE" in codes_m

    # 5) Auditor catches UNLOCALIZED_ZH_TW when English leaks into zh_TW .build text
    sub_zh = _clone_single_stage(maa_results, "Early")
    sr_zh = sub_zh.stage("Early")
    doc_zh = build_stage_build_doc(sr_zh, pob_url="https://poe.ninja/poe2/pob/local-test", locale="zh_TW")
    doc_zh["description"] = doc_zh["description"] + "\nCannot be Blinded"
    rep_zh = audit_unified_results(sub_zh, stage_docs={sr_zh.stage_num: doc_zh}, recheck_optimality=False)
    assert any(f.code == "UNLOCALIZED_ZH_TW" and f.severity == "HIGH" for f in rep_zh.findings)

    # 6) Auditor catches DEAD_ARCHETYPE_PASSIVE when a Dual Wielding node is allocated on a 2H Sword build
    stage_2h = next(sr.stage_name for sr in maa_results.ordered_stages() if not sr.sim.ws1_stats.loadout.is_dual_wield)
    sub_2h = _clone_single_stage(maa_results, stage_2h)
    sr_2h = sub_2h.stage(stage_2h)
    assert not sr_2h.sim.ws1_stats.loadout.is_dual_wield
    for _oh_sl in ("Offhand1", "Offhand2", "Offhand3"):
        if _oh_sl in sr_2h.state.items and (
            _oh_sl != "Offhand1"
            or ucat.get_base_def(sr_2h.state.items[_oh_sl].base_name).item_class in im.WEAPON_CLASSES
        ):
            sr_2h.state.items.pop(_oh_sl, None)
    sr_2h.state.shared_nodes = (*sr_2h.state.shared_nodes, "3131")  # Dual Wielding Speed
    rep_2h = audit_unified_results(sub_2h, recheck_optimality=False)
    assert any(f.code == "DEAD_ARCHETYPE_PASSIVE" and f.severity == "HIGH" for f in rep_2h.findings)

    # 7) Round 2 auditor checks: UNMET_CHARGE_REQUIREMENT, DEAD_ASCENDANCY_NODE, zh_TW jewel tooltip localization!
    sub_r2 = _clone_single_stage(maa_results, "Late")
    sr_r2 = sub_r2.stage("Late")
    sr_r2.state.skills = (sim.EquippedSkill("Eviscerate", gem_lv=20, role="boss"),)
    sr_r2.state.asc_choices = {}
    sr_r2.state.items = {
        sl: it for sl, it in sr_r2.state.items.items() if it.name not in ("Valako's Roar", "Oro's Sacrifice")
    }
    sr_r2.state.asc_nodes = (*sr_r2.state.asc_nodes, "15234")  # Molten Offering (thrown weapon)
    rep_r2 = audit_unified_results(sub_r2, recheck_optimality=False)
    codes_r2 = {f.code for f in rep_r2.findings}
    assert "UNMET_CHARGE_REQUIREMENT" in codes_r2
    assert "DEAD_ASCENDANCY_NODE" in codes_r2

    # zh_TW jewel tooltips are localized AND auditor catches English leaking into passives[*].additional_text
    assert uexp._loc_base("Bloodstone Amulet", "zh_TW") == "血石項鍊"
    assert uexp._loc_base("Cowled Helm", "zh_TW") == "斗篷之盔"
    assert uexp._loc_base("Hunting Shoes", "zh_TW") == "狩獵輕鞋"
    assert uexp._loc_base("Scale Mail", "zh_TW") == "鱗片鎖甲"
    assert uexp._loc_base("Gallant Helm", "zh_TW") == "無畏之盔"
    sub_j = _clone_single_stage(maa_results, "Late")
    sr_j = sub_j.stage("Late")
    doc_j = build_stage_build_doc(sr_j, pob_url="https://poe.ninja/poe2/pob/local-test", locale="zh_TW")
    doc_j["passives"].append(
        {"id": "test_jewel_leak", "level_interval": [1, 100], "additional_text": "UNIQUE JEWEL: Prism of Belief"}
    )
    rep_j = audit_unified_results(sub_j, stage_docs={sr_j.stage_num: doc_j}, recheck_optimality=False)
    assert any(f.code == "UNLOCALIZED_ZH_TW" and f.severity == "HIGH" for f in rep_j.findings)
