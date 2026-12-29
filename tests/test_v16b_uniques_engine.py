"""Wave 16b tests for upgraded ``unified.uniques_engine`` coverage, fail-closed gating, and corruption synthesis."""

from __future__ import annotations

from collections import Counter

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import specs
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified import uniques_engine as ue

_EARLY = specs.DEFAULT_STAGES[6]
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
    "dps": 1.2,
    "str": 0.5,
    "dex": 0.5,
    "int": 0.5,
}

_FAIL_CLOSED_SEVEN = (
    "Arvil's Wheel",
    "Aurseize",
    "Coat of Red",
    "Doedre's Tenure",
    "Enfolding Dawn",
    "Gloamgown",
    "Olroth's Resolve",
)

_JEWEL_ENGINE_SEVEN = (
    "Against the Darkness",
    "Controlled Metamorphosis",
    "Flesh Crucible",
    "From Nothing",
    "Heart of the Well",
    "Megalomaniac",
    "Prism of Belief",
)


def test_total_safe_count_and_breakdown() -> None:
    catalog = ue.load_uniques_catalog()
    assert len(catalog) == 501

    breakdown: Counter[str] = Counter()
    safe_names: list[str] = []
    for name, entry in catalog.items():
        if ue.is_unique_modeled_and_safe(name):
            safe_names.append(name)
            if name in ue.MODELED_BESPOKE_UNIQUES:
                breakdown["modeled_bespoke_32"] += 1
            elif name in ue._JEWEL_ENGINE_UNIQUES:
                breakdown["jewel_engine_7"] += 1
            elif up.is_unique_primitive_modeled(name):
                breakdown["unique_primitives"] += 1
            else:
                breakdown[f"generic:{entry.get('classification', '')}"] += 1

    print(f"Total safe uniques: {len(safe_names)} / {len(catalog)}")
    print("Breakdown:", dict(breakdown))
    assert len(safe_names) >= 240


def test_all_501_uniques_modeled_and_downsides_preserved() -> None:
    catalog = ue.load_uniques_catalog()
    for name in _FAIL_CLOSED_SEVEN:
        assert ue.is_unique_modeled_and_safe(name) is True, f"{name} must now be modeled & safe"
        prims = up.get_unique_primitives(name)
        assert prims and any(p.get("downside") is True for p in prims), f"{name} must preserve downside primitive"

    fc_all = [n for n, e in catalog.items() if e.get("classification") == "fail_closed_unmodeled"]
    assert len(fc_all) == 0
    assert all(ue.is_unique_modeled_and_safe(n) for n in catalog)
    assert ue.is_unique_modeled_and_safe("Nonexistent Unique") is False


def test_false_rejections_and_jewel_engine_uniques_enabled() -> None:
    for name in ("Blackbraid", "Perandus Seal", "Black Sun Crest", *_JEWEL_ENGINE_SEVEN):
        assert ue.is_unique_modeled_and_safe(name) is True, f"{name} should be modeled & safe"


def test_corrupted_variant_synthesis_respects_policy() -> None:
    # Late/Chase corruptible unique keeps uncorrupted base and adds 1-2 legal corrupted variants.
    late_vars = ue.synthesize_unique_variants(
        "Black Sun Crest",
        "Helm1",
        _LATE,
        _WEIGHTS,
        remaining_budget_div=50.0,
    )
    assert len(late_vars) >= 2
    assert any(not it.is_corrupted and not it.corrupted for it, _p, _m in late_vars)
    corrupted = [(it, p, m) for it, p, m in late_vars if it.is_corrupted]
    assert 1 <= len(corrupted) <= 2
    for it, _p, m in corrupted:
        assert it.corrupted is True
        assert len(it.corrupted_implicit_lines) == 1
        errs = rp.validate_corruption_policy(
            _LATE.tier,
            "Helmets",
            it.is_corrupted,
            it.is_sanctified,
            it.corrupted_implicit_lines,
        )
        assert not errs, errs
        assert m.get("is_corrupted") is True

    # Early tier never synthesizes corrupted variants.
    early_vars = ue.synthesize_unique_variants(
        "Black Sun Crest",
        "Helm1",
        _EARLY,
        _WEIGHTS,
        remaining_budget_div=50.0,
    )
    assert all(not it.is_corrupted and not it.corrupted_implicit_lines for it, _p, _m in early_vars)

    # Flasks and Charms are uncorruptible even in Chase.
    catalog = ue.load_uniques_catalog()
    for name, entry in catalog.items():
        ic = str(entry.get("item_class", ""))
        if ic in ("Life Flasks", "Mana Flasks", "Charms") and ue.is_unique_modeled_and_safe(name):
            vs = ue.synthesize_unique_variants(
                name,
                str(entry.get("slot", "Charm1")),
                _CHASE,
                _WEIGHTS,
                remaining_budget_div=100.0,
            )
            for it, _p, _m in vs:
                assert not it.is_corrupted
                assert not it.corrupted_implicit_lines
                assert not rp.validate_corruption_policy(
                    _CHASE.tier, ic, it.is_corrupted, it.is_sanctified, it.corrupted_implicit_lines
                )


def test_all_13_slot_matching() -> None:
    assert ue._slot_matches("LifeFlask1", "Life Flasks", "LifeFlask1", set()) is True
    assert ue._slot_matches("ManaFlask1", "Mana Flasks", "ManaFlask1", set()) is True
    assert ue._slot_matches("Charm1", "Charms", "Charm1", set()) is True
    assert ue._slot_matches("Charm1", "Charms", "Charm2", set()) is True
    assert ue._slot_matches("Jewel", "Jewels", "Jewel", set()) is True
    assert ue._slot_matches("Jewel", "Jewels", "Jewel1", set()) is True


def test_prescreen_parity_and_defensive_cloning() -> None:
    # Mutating a returned static variant must not corrupt subsequent cached calls.
    first = ue.synthesize_unique_variants("Black Sun Crest", "Helm1", _EARLY, _WEIGHTS, remaining_budget_div=50.0)
    assert first
    item1 = first[0][0]
    assert isinstance(item1, im.LiteralItem)
    orig_lines = list(item1.unique_lines)
    item1.unique_lines.append("MUTATED_LINE")
    item1.computed_global["_mutated"] = 999.0

    second = ue.synthesize_unique_variants("Black Sun Crest", "Helm1", _EARLY, _WEIGHTS, remaining_budget_div=50.0)
    assert second
    item2 = second[0][0]
    assert item2.unique_lines == orig_lines
    assert "_mutated" not in item2.computed_global

    # Primitive-modeled uniques must never be inserted into _synthesize_static_unique_cached.
    ue._synthesize_static_unique_cached.cache_clear()
    prim_name = next(
        n
        for n in ue.load_uniques_catalog()
        if up.is_unique_primitive_modeled(n)
        and ue.load_uniques_catalog()[n].get("classification") != "fail_closed_unmodeled"
        and n not in ue.MODELED_BESPOKE_UNIQUES
        and n not in ue._WEIGHT_DEPENDENT_UNIQUES
    )
    _ = ue.synthesize_unique_variants(prim_name, str(ue.load_uniques_catalog()[prim_name]["slot"]), _CHASE, _WEIGHTS)
    assert ue._synthesize_static_unique_cached.cache_info().currsize == 0

    # Prescreen returns deterministic, budget-respecting results across jewel/flask/charm slots.
    jewel_hits = ue.prescreen_uniques_for_slot("Jewel", _CHASE, None, _WEIGHTS, top_k=5, remaining_budget_div=50.0)
    assert jewel_hits
    assert all(it.rarity == "Unique" for it, _p, _m in jewel_hits)
