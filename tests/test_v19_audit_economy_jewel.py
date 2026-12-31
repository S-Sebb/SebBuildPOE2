"""Regression tests for Wave v19 fixes in economy, audit, and jewel_engine."""

from __future__ import annotations

import copy
import json

import pytest

from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified import audit, sim, specs
from sebbuild_poe2.unified import optimizer as opt


def _make_minimal_state(tier: str = "mid"):
    spec = specs.get_build_spec("chayula_dagger")
    stage = spec.stage(tier)
    st, graph, _ns, _arch = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    if not graph:
        graph = tg.TreeGraph(class_name=spec.class_name, ascendancy_id=st.ascendancy_id, roots=[spec.tree_root])
    return spec, stage, copy.copy(st), graph


def _affix(
    text: str,
    *,
    tier: int = 2,
    gen: str = "P",
    table: str = "Body_Armours_str_dex.json",
    mod_name: str = "TestMod",
    is_desecrated: bool = False,
    is_essence: bool = False,
) -> im.ValidatedAffix:
    return im.ValidatedAffix(
        table=table,
        mod_name=mod_name,
        gen=gen,  # type: ignore[arg-type]
        level=75,
        families=(),
        values=(),
        text=text,
        affix_tier=tier,
        is_desecrated=is_desecrated,
        is_essence=is_essence,
    )


# ---------------------------------------------------------------------------
# 1. Economy: typed jewel delegation, Desecrated/Essence combo pricing, Vaal odds
# ---------------------------------------------------------------------------


def test_economy_delegates_typed_jewels_to_jewel_engine() -> None:
    geom = je.get_default_geometry()
    sid = min(geom.regular_jewel_sockets, key=int)
    typed_jewels = [
        je.FromNothingJewel("Chaos Inoculation", sid),
        je.ControlledMetamorphosisJewel("massive", sid, -5.0),
        je.MegalomaniacJewel(("Pure Power", "Titanic", "Jack of all Trades"), sid),
        je.AgainstTheDarknessJewel(
            sid,
            (
                je.AgainstTheDarknessModRoll("notable_spirit", 8),
                je.AgainstTheDarknessModRoll("notable_extra_chaos", 4),
            ),
        ),
        je.HeartOfTheWellJewel(
            sid,
            (
                je.HeartOfTheWellModRoll("extra_chaos", 13),
                je.HeartOfTheWellModRoll("skill_speed", 8),
            ),
            (
                je.HeartOfTheWellModRoll("crit_chance", 8),
                je.HeartOfTheWellModRoll("attack_speed", 3),
            ),
        ),
        je.TimeLostJewel("Diamond", sid, "large", 24.0, 24.0),
        je.FleshCrucibleJewel("Chaos Inoculation", "less_life", 10, sid),
        je.PrismOfBeliefJewel("Lightning Arrow", 3, sid),
        je.PrismOfBeliefJewel("Some Obscure Skill Xyz", 3, sid),
    ]
    for jw in typed_jewels:
        expected = je.estimate_jewel_price_div(jw, geom=geom)
        actual = econ._single_jewel_cost(jw, "mid")
        assert actual >= expected - 1e-4, (type(jw).__name__, actual, expected)
        assert actual == pytest.approx(expected, abs=1e-2)

    # Confirm the 100x leaks from floor listings are eliminated in full build costing
    bd = econ.estimate_build_total_cost_div({}, "mid", jewels={sid: je.FromNothingJewel("Chaos Inoculation", sid)})
    assert bd.jewels_div == pytest.approx(85.0, abs=1e-2)
    assert bd.violations

    tl_cost = econ._single_jewel_cost(je.TimeLostJewel("Diamond", sid, "large", 24.0, 24.0), "chase")
    assert tl_cost > 150.0


def test_economy_late_chase_counts_desecrated_and_essence_in_synergy_and_t1() -> None:
    natural_only = im.LiteralItem(
        slot="Weapon1",
        rarity="Rare",
        name="Plain Blade",
        base_name="Greatsword",
        ilvl=82,
        quality=20,
        affixes=[
            _affix("175% increased Physical Damage", tier=1),
            _affix("Adds 30 to 55 Physical Damage", tier=2),
            _affix("22% increased Attack Speed", tier=2, gen="S"),
            _affix("+3.5% to Critical Hit Chance", tier=2, gen="S"),
        ],
    )
    with_desecrated_t1 = im.LiteralItem(
        slot="Weapon1",
        rarity="Rare",
        name="Desecrated Blade",
        base_name="Greatsword",
        ilvl=82,
        quality=20,
        affixes=[
            _affix("175% increased Physical Damage", tier=1),
            _affix("Adds 30 to 55 Physical Damage", tier=2),
            _affix("22% increased Attack Speed", tier=2, gen="S"),
            _affix("+3.5% to Critical Hit Chance", tier=2, gen="S"),
            _affix("75% increased Physical Damage\n+170 to Accuracy Rating", tier=1, is_desecrated=True),
        ],
    )
    nat_total, nat_spec = econ.estimate_rare_item_cost_div(natural_only, "chase")
    des_total, des_spec = econ.estimate_rare_item_cost_div(with_desecrated_t1, "chase")
    assert nat_spec == 0.0
    assert des_spec > 0.0
    # Base (excluding special surcharge) must strictly increase when adding a T1 synergy desecrated mod
    assert (des_total - des_spec) > (nat_total - nat_spec)


def test_economy_corrupted_rare_calibration_late_and_chase() -> None:
    # Modest 4 Div Late rare with a standard Vaal implicit adds ~1.5-4.0 Div (not +28 Div)
    _, added_late_std = econ.estimate_corrupted_item_cost_div(4.0, "Daggers", ["7% increased Attack Speed"])
    assert 1.5 <= added_late_std <= 4.0

    # Mirror-tier 87.65 Div Chase base retains substantial multi-tens-of-Div corruption cost (not +600 Div)
    _, added_chase_std = econ.estimate_corrupted_item_cost_div(87.65, "Two Hand Swords", ["7% increased Attack Speed"])
    assert 30.0 <= added_chase_std <= 120.0

    _, added_chase_hi = econ.estimate_corrupted_item_cost_div(87.65, "Rings", ["17% increased Critical Damage Bonus"])
    assert added_chase_hi > added_chase_std
    assert added_chase_hi <= 150.0


# ---------------------------------------------------------------------------
# 2. Audit: jewel loadout validation, WS3 checks, Lineage family scope, crashes
# ---------------------------------------------------------------------------


def test_audit_flags_illegal_jewel_loadout() -> None:
    _spec, stage, st, graph = _make_minimal_state("mid")
    geom = je.get_default_geometry()
    sockets = sorted(geom.regular_jewel_sockets, key=int)
    s1, s2 = sockets[0], sockets[1]
    # Put duplicate Limit:1 Prism of Belief in unallocated sockets + over Mid budget
    st.jewels = {
        s1: je.PrismOfBeliefJewel("Lightning Arrow", 3, s1),
        s2: je.PrismOfBeliefJewel("Lightning Arrow", 3, s2),
    }
    fresh = sim.evaluate_build_state(st)
    sr = opt.UnifiedStageResult(stage.stage_num, stage.name, st, fresh)
    findings: list[audit.AuditFinding] = []
    audit._audit_pillar_1_legality(sr, fresh, findings, graph=graph)
    jl_msgs = [f.message for f in findings if f.code == "JEWEL_LOADOUT_ILLEGAL" and f.severity == "CRITICAL"]
    assert jl_msgs
    assert any("Limit: 1" in m for m in jl_msgs)
    assert any("unallocated" in m for m in jl_msgs)
    assert any("exceeds mid single-jewel cap" in m for m in jl_msgs)


def test_audit_enforces_ws3_cap_and_resistance_checks() -> None:
    spec, stage, st, graph = _make_minimal_state("late")
    # Pick 31 arbitrary nodes to exceed even Manifold Master WS cap (30)
    all_nids = sorted(graph.eff_nodes.keys())
    st.ws3_nodes = tuple(n for n in all_nids if n != spec.tree_root)[:31]
    fresh = sim.evaluate_build_state(st)
    sr = opt.UnifiedStageResult(stage.stage_num, stage.name, st, fresh)
    findings: list[audit.AuditFinding] = []
    audit._audit_pillar_1_legality(sr, fresh, findings, graph=graph)
    ws_cap_msgs = [f.message for f in findings if f.code == "WS_CAP_EXCEEDED" and f.severity == "CRITICAL"]
    assert ws_cap_msgs and "WS3=31" in ws_cap_msgs[0]


def test_audit_lineage_family_scope_per_skill_and_all_supports() -> None:
    _spec, stage, st, _graph = _make_minimal_state("chase")

    # (a) Vorana's Siege + Concentrated Area on SAME skill -> CRITICAL LINEAGE_FAMILY_CONFLICT
    st_same = copy.copy(st)
    st_same.skills = (
        sim.EquippedSkill(
            name="Shadow Assault",
            supports=("Vorana's Siege", "Concentrated Area"),
            gem_lv=20,
            quality=20,
            weapon_sets=frozenset({1, 2}),
            role="boss",
            enabled=True,
        ),
    )
    f_same: list[audit.AuditFinding] = []
    audit._audit_lineage_supports(st_same, stage.name, f_same, stage=stage)
    assert any(f.code == "LINEAGE_FAMILY_CONFLICT" and f.severity == "CRITICAL" for f in f_same)

    # (b) Esh's Radiance + Tul's Stillness on DIFFERENT skills -> NO LINEAGE_FAMILY_CONFLICT
    st_diff = copy.copy(st)
    st_diff.skills = (
        sim.EquippedSkill(
            name="Shadow Assault",
            supports=("Esh's Radiance",),
            gem_lv=20,
            quality=20,
            weapon_sets=frozenset({1, 2}),
            role="boss",
            enabled=True,
        ),
        sim.EquippedSkill(
            name="Whirling Slash",
            supports=("Tul's Stillness",),
            gem_lv=20,
            quality=20,
            weapon_sets=frozenset({1, 2}),
            role="clear",
            enabled=True,
        ),
    )
    f_diff: list[audit.AuditFinding] = []
    audit._audit_lineage_supports(st_diff, stage.name, f_diff, stage=stage)
    assert not any(f.code == "LINEAGE_FAMILY_CONFLICT" for f in f_diff)
    assert not any(f.code == "DUPLICATE_LIMIT1_LINEAGE" for f in f_diff)

    # (c) Same Limit-1 Lineage support on DIFFERENT skills -> CRITICAL DUPLICATE_LIMIT1_LINEAGE
    st_dup = copy.copy(st)
    st_dup.skills = (
        sim.EquippedSkill(
            name="Shadow Assault",
            supports=("Esh's Radiance",),
            gem_lv=20,
            quality=20,
            weapon_sets=frozenset({1, 2}),
            role="boss",
            enabled=True,
        ),
        sim.EquippedSkill(
            name="Whirling Slash",
            supports=("Esh's Radiance",),
            gem_lv=20,
            quality=20,
            weapon_sets=frozenset({1, 2}),
            role="clear",
            enabled=True,
        ),
    )
    f_dup: list[audit.AuditFinding] = []
    audit._audit_lineage_supports(st_dup, stage.name, f_dup, stage=stage)
    assert any(f.code == "DUPLICATE_LIMIT1_LINEAGE" and f.severity == "CRITICAL" for f in f_dup)


def test_audit_handles_unknown_support_and_unknown_base_without_crashing() -> None:
    spec, stage, st, _graph = _make_minimal_state("late")

    # Unknown support inside _audit_lineage_supports -> CRITICAL finding (no raise)
    st_bad_sup = copy.copy(st)
    st_bad_sup.skills = (
        sim.EquippedSkill(
            name="Shadow Assault",
            supports=("Definitely Fake Support Xyz",),
            gem_lv=18,
            quality=20,
            weapon_sets=frozenset({1, 2}),
            role="boss",
            enabled=True,
        ),
    )
    f_sup: list[audit.AuditFinding] = []
    audit._audit_lineage_supports(st_bad_sup, stage.name, f_sup, stage=stage)
    assert any(f.code == "UNKNOWN_SUPPORT" and f.severity == "CRITICAL" for f in f_sup)

    # Unknown base inside audit_unified_results -> CRITICAL SIM_EVAL_ERROR (no raise)
    st_bad_base = copy.copy(st)
    bad_items = dict(st_bad_base.items)
    bad_items["BodyArmour1"] = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Rare",
        name="Bogus Chest",
        base_name="Nonexistent Base Item Xyz",
        ilvl=82,
        quality=20,
    )
    st_bad_base.items = bad_items
    dummy_res = sim.evaluate_build_state(st)
    sr = opt.UnifiedStageResult(stage.stage_num, stage.name, st_bad_base, dummy_res)
    results = opt.UnifiedBuildResults(spec=spec, stages={stage.stage_num: sr})
    report = audit.audit_unified_results(results, recheck_optimality=False)
    assert not report.passed
    assert any(f.code == "SIM_EVAL_ERROR" and f.severity == "CRITICAL" for f in report.findings)


# ---------------------------------------------------------------------------
# 3. Jewel Engine: ambiguous Megalomaniac notables + expanded rare jewel pool
# ---------------------------------------------------------------------------


def test_jewel_engine_ambiguous_megalomaniac_eval_and_price_deterministic() -> None:
    geom = je.get_default_geometry()
    sid = min(geom.regular_jewel_sockets, key=int)
    for ambig_name in ("Devastation", "Strike True"):
        jw = je.MegalomaniacJewel((ambig_name, "Pure Power"), sid)
        ev1 = je.evaluate_megalomaniac(jw, (), geom)
        ev2 = je.evaluate_megalomaniac(jw, (), geom)
        assert ev1 == ev2
        expected_min_nid = min(
            geom.notable_name_to_nids[ambig_name],
            key=lambda s: (int(s) if s.isdigit() else float("inf"), s),
        )
        assert expected_min_nid in ev1.newly_granted_nids
        px = je.estimate_jewel_price_div(jw, geom=geom)
        assert px > 0.0

    # Strict mechanics validator must still reject bare ambiguous names
    assert any(
        "Ambiguous" in e
        for e in je.validate_jewel_mechanics(je.MegalomaniacJewel(("Devastation", "Pure Power"), sid), geom)
    )


def test_standard_rare_jewel_pool_covers_all_poe2db_mods() -> None:
    pool = je.load_standard_rare_jewel_pool()
    for base in ("Ruby", "Emerald", "Sapphire"):
        raw = json.loads((je._P.MODS_DIR / f"{base}.json").read_text(encoding="utf-8"))
        assert len(pool[base]) == len(raw), (base, len(pool[base]), len(raw))

    # Spot-check newly mapped legal PoE2 1.0 rare jewel mods pass validate_standard_rare_jewel_poe2db
    sample_ruby = je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            "Ruby",
            "344",
            (
                je.RareJewelMod("inc_block", 5.0, "prefix", 0.0),
                je.RareJewelMod("pen_fire", 8.0, "prefix", 0.0),
                je.RareJewelMod("stun_buildup", 15.0, "suffix", 0.0),
            ),
        )
    )
    assert je.validate_standard_rare_jewel_poe2db(sample_ruby) == []
