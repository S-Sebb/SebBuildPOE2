"""Tests for v13 free universal gear search, item rarity shadow/solver, and full Lineage support pool."""

from __future__ import annotations

import copy

import pytest

from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import CHAYULA_DAGGER_SPEC


def _has_sibling_modules() -> bool:
    return opt._load_gear_synth() is not None and opt._load_uniques_engine() is not None


def test_compute_gear_stat_weights_and_item_rarity_shadow() -> None:
    """``item_rarity`` shadow is positive below ``stage.min_item_rarity`` and 0.0 once satisfied."""
    spec = CHAYULA_DAGGER_SPEC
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


@pytest.mark.skipif(not _has_sibling_modules(), reason="Sibling gear_synth/uniques_engine not yet landed")
def test_free_search_chase_meets_rarity() -> None:
    """Free search on Chase (min_item_rarity=100.0) meets the 100% equipment rarity floor."""
    spec = CHAYULA_DAGGER_SPEC
    chase = spec.stage("Chase")
    cfg = opt.OptimizerConfig.fast()
    state, _graph, _ns, _arch = opt._make_seed_state(spec, chase, None, cfg)
    res = sim.evaluate_build_state(state)

    _best_st, best_res = opt._run_universal_free_gear_search(state, res, cfg)
    assert opt._equip_item_rarity_pct(best_res) >= chase.min_item_rarity
