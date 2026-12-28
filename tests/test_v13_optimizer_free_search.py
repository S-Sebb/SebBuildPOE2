"""Tests for v13 free universal gear search, item rarity shadow/solver, and full Lineage support pool."""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import MONK_DAGGER_SPEC


def _has_sibling_modules() -> bool:
    return opt._load_gear_synth() is not None and opt._load_uniques_engine() is not None


def test_compute_gear_stat_weights_and_item_rarity_shadow() -> None:
    """``item_rarity`` shadow is positive below ``stage.min_item_rarity`` and 0.0 once satisfied."""
    spec = MONK_DAGGER_SPEC
    late = spec.stage("Late")
    assert late.min_item_rarity == 30.0
    chase = spec.stage("Chase")
    assert chase.min_item_rarity == 100.0

    state, _graph, _ns, _arch = opt._make_seed_state(spec, late, None, opt.OptimizerConfig.fast())
    base_res = sim.evaluate_build_state(state)

    # Below Late floor (0% < 30%) -> strictly positive shadow.
    low_res = copy.copy(base_res)
    low_res.equip_item_rarity_pct = 0.0  # type: ignore[attr-defined]
    weights, shadows_low = opt._compute_gear_stat_weights_and_shadows(state, low_res, late)
    assert weights, "Expected non-empty marginal stat weights"
    assert shadows_low["item_rarity"] > 0.0

    # At Late floor (30% >= 30%) -> zero shadow.
    ok_res = copy.copy(base_res)
    ok_res.equip_item_rarity_pct = 30.0  # type: ignore[attr-defined]
    _, shadows_ok = opt._compute_gear_stat_weights_and_shadows(state, ok_res, late)
    assert shadows_ok["item_rarity"] == 0.0

    # Below Chase floor (65% < 100%) -> strictly positive shadow; >= 100% -> 0.0.
    chase_low = copy.copy(base_res)
    chase_low.equip_item_rarity_pct = 65.0  # type: ignore[attr-defined]
    _, sh_c_low = opt._compute_gear_stat_weights_and_shadows(state, chase_low, chase)
    assert sh_c_low["item_rarity"] > 0.0

    chase_ok = copy.copy(base_res)
    chase_ok.equip_item_rarity_pct = 110.0  # type: ignore[attr-defined]
    _, sh_c_ok = opt._compute_gear_stat_weights_and_shadows(state, chase_ok, chase)
    assert sh_c_ok["item_rarity"] == 0.0


def test_lineage_supports_included_late_chase_and_excluded_campaign_early() -> None:
    """ALL modeled compatible Lineage supports are legal on Late/Chase and excluded on Campaign/Early."""
    spec = MONK_DAGGER_SPEC
    act3 = spec.stage("Act 3")
    early = spec.stage("Early")
    late = spec.stage("Late")
    chase = spec.stage("Chase")

    assert act3.allow_lineage is False
    assert early.allow_lineage is False
    assert late.allow_lineage is True
    assert chase.allow_lineage is True

    sup_cat = cat._support_catalog()
    modeled_lineage = {name for name in sup_cat if opt._is_lineage_support(sup_cat, name)}
    assert modeled_lineage, "Expected modeled Lineage supports in catalog"

    # Use a broadly compatible attack skill.
    skill_name = "Cyclone"
    c_act3 = set(opt._legal_supports_for_skill(skill_name, act3, sup_cat=sup_cat))
    c_early = set(opt._legal_supports_for_skill(skill_name, early, sup_cat=sup_cat))
    c_late = set(opt._legal_supports_for_skill(skill_name, late, sup_cat=sup_cat))
    c_chase = set(opt._legal_supports_for_skill(skill_name, chase, sup_cat=sup_cat))

    assert not (c_act3 & modeled_lineage), "Lineage supports must be excluded on Act 3"
    assert not (c_early & modeled_lineage), "Lineage supports must be excluded on Early"
    assert c_late & modeled_lineage, "Expected Lineage supports in Late legal candidate pool"
    assert c_chase & modeled_lineage, "Expected Lineage supports in Chase legal candidate pool"
    # Verify named PoE2 1.0+ Lineage supports present in catalog are never dropped from Late/Chase.
    named_check = {
        "Dialla's Desire",
        "Rigwald's Ferocity",
        "Vorana's Siege",
        "Uhtred's Rite",
        "Uul-Netol's Embrace",
    }
    present_named = named_check & modeled_lineage
    assert present_named, "Expected named Lineage supports to be modeled in catalog"
    assert present_named & c_late, f"Expected named Lineage supports in Late pool, got {present_named & c_late}"


def test_ensure_stage_item_rarity_repairs_with_mocked_engines(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_ensure_stage_item_rarity`` invokes socketables, rare synthesis, and unique prescreen within budget."""
    spec = MONK_DAGGER_SPEC
    late = spec.stage("Late")
    state, _graph, _ns, _arch = opt._make_seed_state(spec, late, None, opt.OptimizerConfig.fast())

    called: dict[str, int] = {"socketables": 0, "bases": 0, "synth": 0, "uniques": 0}
    orig_eval = sim.evaluate_build_state

    def _fake_eval(st: sim.BuildState, **kw):  # type: ignore[no-untyped-def]
        r = orig_eval(st, **kw)
        iir = 0.0
        for it in st.items.values():
            iir += float(it.computed_global.get("item_rarity", 0.0) or 0.0)
        r.equip_item_rarity_pct = iir  # type: ignore[attr-defined]
        return r

    def _fake_soc(st, stage, eval_fn, **kw):  # type: ignore[no-untyped-def]
        called["socketables"] += 1
        return st, _fake_eval(st)

    def _fake_bases(slot, stage, **kw):  # type: ignore[no-untyped-def]
        called["bases"] += 1
        it = state.items.get(slot)
        if it is None:
            return []
        return [cat.get_base_def(it.base_name)]

    def _fake_synth(slot, base_def, stage, sw, **kw):  # type: ignore[no-untyped-def]
        called["synth"] += 1
        it = copy.deepcopy(state.items[slot])
        it.computed_global = {**it.computed_global, "item_rarity": 35.0}
        return it

    def _fake_uniques(slot, stage, st, sw, **kw):  # type: ignore[no-untyped-def]
        called["uniques"] += 1
        return []

    def _fake_cost(items, stage):  # type: ignore[no-untyped-def]
        return 5.0, []

    fake_gs = SimpleNamespace(
        optimize_socketables_global=_fake_soc,
        all_legal_bases_for_slot=_fake_bases,
        synthesize_optimal_rare=_fake_synth,
    )
    fake_ue = SimpleNamespace(
        prescreen_uniques_for_slot=_fake_uniques,
        estimate_build_unique_cost_div=_fake_cost,
    )

    monkeypatch.setattr(opt, "_load_gear_synth", lambda: fake_gs)
    monkeypatch.setattr(opt, "_load_uniques_engine", lambda: fake_ue)
    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval)

    low_res = _fake_eval(state)
    assert opt._equip_item_rarity_pct(low_res) < late.min_item_rarity

    repaired_st, repaired_res = opt._ensure_stage_item_rarity(state, low_res, opt.OptimizerConfig.fast())
    assert called["socketables"] >= 1
    assert called["synth"] >= 1
    assert opt._equip_item_rarity_pct(repaired_res) >= late.min_item_rarity
    ok_bud, cost = opt._unique_cost_within_budget(repaired_st.items, late, fake_ue)
    assert ok_bud and cost <= (late.budget_cap_div or 1e9)


@pytest.mark.skipif(not _has_sibling_modules(), reason="Sibling gear_synth/uniques_engine not yet landed")
def test_free_search_late_meets_rarity_and_budget() -> None:
    """Free search on Late (min_item_rarity=30.0) meets rarity floor within 25.0 div unique budget."""
    spec = MONK_DAGGER_SPEC
    late = spec.stage("Late")
    cfg = opt.OptimizerConfig.fast()
    state, _graph, _ns, _arch = opt._make_seed_state(spec, late, None, cfg)
    res = sim.evaluate_build_state(state)

    best_st, best_res = opt._run_universal_free_gear_search(state, res, cfg)
    assert opt._equip_item_rarity_pct(best_res) >= late.min_item_rarity
    ue_u = opt._load_uniques_engine()
    ok_bud, cost = opt._unique_cost_within_budget(best_st.items, late, ue_u)
    assert ok_bud, f"Late unique cost {cost:.2f} div exceeded {late.budget_cap_div} div cap"


@pytest.mark.skipif(not _has_sibling_modules(), reason="Sibling gear_synth/uniques_engine not yet landed")
def test_free_search_chase_meets_rarity() -> None:
    """Free search on Chase (min_item_rarity=100.0) meets the 100% equipment rarity floor."""
    spec = MONK_DAGGER_SPEC
    chase = spec.stage("Chase")
    cfg = opt.OptimizerConfig.fast()
    state, _graph, _ns, _arch = opt._make_seed_state(spec, chase, None, cfg)
    res = sim.evaluate_build_state(state)

    _best_st, best_res = opt._run_universal_free_gear_search(state, res, cfg)
    assert opt._equip_item_rarity_pct(best_res) >= chase.min_item_rarity
