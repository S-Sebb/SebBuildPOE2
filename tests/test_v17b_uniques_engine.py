"""Wave 17b tests for ``unified.uniques_engine`` primitive prescreening, full enumeration, and economy pricing."""

from __future__ import annotations

from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import specs
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified import uniques_engine as ue

_LATE = specs.DEFAULT_STAGES[8]
_CHASE = specs.DEFAULT_STAGES[9]

_WEIGHTS = {
    "flat_life": 1.0,
    "flat_es": 1.0,
    "fire_res": 1.0,
    "cold_res": 1.0,
    "light_res": 1.0,
    "chaos_res": 0.8,
    "spirit": 2.0,
    "dps": 1.5,
    "inc_attack": 1.0,
    "inc_ele": 1.0,
}


def test_exports_include_v17b_api() -> None:
    assert "all_legal_uniques_for_slot" in ue.__all__
    assert "estimate_build_total_cost_div" in ue.__all__
    assert callable(ue.all_legal_uniques_for_slot)
    assert callable(ue.estimate_build_total_cost_div)


def test_primitive_only_unique_ranks_positively_and_enters_prescreen() -> None:
    idx = ue._precomputed_unique_index()
    # Find a real modeled unique that has primitives and an empty plain-stat parse
    prim_only = [(name, info) for name, info in idx.items() if info["has_primitives"] and not info["stats"]]
    assert prim_only, "Expected at least one primitive-only unique with empty plain-stat parse"

    sample_name, sample_info = prim_only[0]
    assert sample_info["has_primitives"] is True
    assert len(sample_info["primitive_types"]) >= 1
    assert isinstance(sample_info["primitive_tags"], frozenset)

    rel_score = ue._score_primitive_relevance(
        sample_info["has_primitives"],
        sample_info["primitive_types"],
        sample_info["primitive_tags"],
        {},
    )
    assert rel_score > 0.0, f"Primitive-only unique {sample_name} must never score 0.0"

    # Also verify prescreen_uniques_for_slot guarantees primitive-modeled uniques get slots
    target_slot = sample_info["slot"]
    if target_slot == "BodyArmour1" or target_slot in ("Helm1", "Gloves1", "Boots1", "Belt1", "Amulet1", "Ring1"):
        res = ue.prescreen_uniques_for_slot(
            target_slot,
            _CHASE,
            None,
            _WEIGHTS,
            top_k=12,
        )
        assert any(up.is_unique_primitive_modeled(it.name) for it, _p, _m in res)
    else:
        res = ue.prescreen_uniques_for_slot(
            "BodyArmour1",
            _CHASE,
            None,
            _WEIGHTS,
            top_k=12,
        )
        assert any(up.is_unique_primitive_modeled(it.name) for it, _p, _m in res)


def test_all_legal_uniques_for_slot_untruncated_and_skips_unmodeled() -> None:
    catalog = ue.load_uniques_catalog()
    fail_closed = {n for n, e in catalog.items() if e.get("classification") == "fail_closed_unmodeled"}

    res = ue.all_legal_uniques_for_slot(
        "BodyArmour1",
        _CHASE,
        None,
        _WEIGHTS,
        max_variants_per_unique=2,
    )
    unique_names = {it.name for it, _p, _m in res}
    assert len(unique_names) > 12
    assert unique_names.isdisjoint(fail_closed)

    # Verify deduplication on (name, variant_id)
    keys = [(it.name, str(m.get("variant_id", ""))) for it, _p, m in res]
    assert len(keys) == len(set(keys))

    # Verify max_variants_per_unique is respected
    from collections import Counter

    counts = Counter(it.name for it, _p, _m in res)
    assert counts.get("Atziri's Splendour", 0) <= 4
    assert max(c for nm, c in counts.items() if nm != "Atziri's Splendour") <= 2


def test_corrupted_variants_multiplicative_pricing_no_double_count() -> None:
    variants = ue.synthesize_unique_variants(
        "Black Sun Crest",
        "Helm1",
        _CHASE,
        _WEIGHTS,
        remaining_budget_div=500.0,
    )
    base_vars = [(it, p, m) for it, p, m in variants if not it.is_corrupted and not it.corrupted]
    corr_vars = [(it, p, m) for it, p, m in variants if it.is_corrupted]
    assert base_vars and corr_vars

    _base_item, base_price, _base_meta = base_vars[0]
    for c_item, c_price, c_meta in corr_vars:
        assert len(c_item.corrupted_implicit_lines) == 1
        expected_total, expected_added = econ.estimate_corrupted_item_cost_div(
            base_price,
            "Helmets",
            c_item.corrupted_implicit_lines,
        )
        assert abs(c_price - expected_total) < 1e-6
        assert c_item.computed_global["_unique_price_div"] == c_price
        assert c_item.computed_global["_unique_base_price_div"] == base_price
        assert c_item.computed_global["_unique_price_includes_corrupt"] == 1.0
        assert c_meta.get("price_includes_corrupt") is True

        # econ.estimate_unique_item_cost_div must NOT double-count corruption surcharge
        econ_total, econ_corr = econ.estimate_unique_item_cost_div(c_item, _CHASE.tier)
        assert abs(econ_total - expected_total) < 1e-4
        assert abs(econ_corr - expected_added) < 1e-4

    # Verify per-slot cap filtering in Late tier
    slot_cap = rp.TIER_PER_SLOT_DIV_CAP.get("late")
    late_vars = ue.synthesize_unique_variants("Black Sun Crest", "Helm1", _LATE, _WEIGHTS)
    if slot_cap is not None:
        for it, price, _meta in late_vars:
            if it.is_corrupted:
                assert price <= slot_cap + 1e-9


def test_live_snapshot_prices_override_stale_uniques_json(monkeypatch) -> None:
    target = "Black Sun Crest"
    sentinel_price = 17.5
    fake_snap = {
        "uniques": {
            target: {"price_div": sentinel_price},
        }
    }
    monkeypatch.setattr(econ, "load_market_snapshot", lambda: fake_snap)
    ue._precomputed_unique_index.cache_clear()
    ue._synthesize_static_unique_cached.cache_clear()
    try:
        idx = ue._precomputed_unique_index()
        assert idx[target]["price_div"] == sentinel_price

        variants = ue.synthesize_unique_variants(target, "Helm1", _CHASE, _WEIGHTS, remaining_budget_div=500.0)
        base_item, base_price, _meta = next(v for v in variants if not v[0].is_corrupted)
        assert base_price == sentinel_price
        assert base_item.computed_global["_unique_price_div"] == sentinel_price
        assert base_item.computed_global["_unique_base_price_div"] == sentinel_price

        # Special combo unique keeps its combo variant pricing
        morior_vars = ue.synthesize_unique_variants(
            "Morior Invictus",
            "BodyArmour1",
            _CHASE,
            _WEIGHTS,
            remaining_budget_div=500.0,
        )
        assert any(m.get("variant_id") == "morior_invictus_5s_meta_3mod" and p == 50.0 for _it, p, m in morior_vars)
    finally:
        ue._precomputed_unique_index.cache_clear()
        ue._synthesize_static_unique_cached.cache_clear()


def test_estimate_build_total_cost_div_delegates_to_economy() -> None:
    item = im.LiteralItem(
        slot="Helm1",
        rarity="Unique",
        name="Black Sun Crest",
        base_name="Wrapped Greathelm",
        ilvl=82,
        quality=20,
        computed_global={"_unique_price_div": 2.5, "_unique_base_price_div": 2.5},
    )
    items = {"Helm1": item}
    via_ue = ue.estimate_build_total_cost_div(items, _CHASE)
    via_econ = econ.estimate_build_total_cost_div(items, _CHASE)
    assert isinstance(via_ue, econ.BuildCostBreakdown)
    assert via_ue == via_econ
    assert via_ue.uniques_div == 2.5
    assert via_ue.total_div == 2.5
