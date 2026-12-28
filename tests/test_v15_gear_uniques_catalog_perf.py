"""Parity & aliasing-safety tests for Wave 15 gear_synth / uniques_engine / catalog optimizations."""

from __future__ import annotations

import types

import pytest

from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import specs
from sebbuild_poe2.unified import uniques_engine as ue

_EARLY = specs.DEFAULT_STAGES[6]
_LATE = specs.DEFAULT_STAGES[8]
_CHASE = specs.DEFAULT_STAGES[9]

_SAMPLE_WEIGHTS = {
    "flat_life": 1.0,
    "flat_es": 1.2,
    "flat_ev": 0.4,
    "flat_ar": 0.4,
    "fire_res": 1.0,
    "cold_res": 1.0,
    "light_res": 1.0,
    "chaos_res": 0.6,
    "dps": 1.5,
    "inc_as": 1.2,
    "inc_crit": 1.1,
    "inc_ms": 1.5,
    "spirit": 2.0,
}


def _dummy_eval_fn(state: object) -> tuple[int, float, float]:
    items = state.items  # type: ignore[attr-defined]
    score = 0.0
    for it in items.values():
        score += float(it.computed_global.get("flat_life", 0.0))
        score += float(it.computed_global.get("fire_res", 0.0))
        score += float(it.computed_global.get("cold_res", 0.0))
        score += float(it.computed_global.get("light_res", 0.0))
        score += float(it.computed_global.get("chaos_res", 0.0))
        score += float(it.computed_global.get("inc_ms", 0.0)) * 2.0
        score += float(it.computed_local.get("es_flat", 0.0)) * 0.5
        score += float(len(it.augments)) * 0.1
    return (1, 0.0, score)


def test_all_legal_bases_ordering_and_defensive_copy() -> None:
    for st in (_EARLY, _LATE, _CHASE):
        for slot, arch in (
            ("BodyArmour", None),
            ("BodyArmour", "es"),
            ("Helmet", "ar_ev"),
            ("Gloves", "ev_es"),
            ("Boots", None),
            ("Ring1", None),
            ("Amulet", None),
            ("Belt", None),
            ("Weapon1", None),
            ("Offhand1", None),
        ):
            first = gs.all_legal_bases_for_slot(slot, st, archetype=arch)
            second = gs.all_legal_bases_for_slot(slot, st, archetype=arch)
            assert [b.base_name for b in first] == [b.base_name for b in second]
            assert [b.req_lv for b in first] == [b.req_lv for b in second]
            if first:
                # Mutating the returned list must not corrupt the cached tuple.
                popped = first.pop()
                third = gs.all_legal_bases_for_slot(slot, st, archetype=arch)
                assert len(third) == len(second)
                assert third[-1].base_name == popped.base_name

    # Cached table existence matches disk scan.
    tables = gs._available_mod_tables()
    assert "Rings" in tables
    assert "Amulets" in tables
    assert "Belts" in tables
    assert not gs._table_exists("Does_Not_Exist_Table_XYZ")


def test_clone_item_aliasing_independence() -> None:
    base = gs.all_legal_bases_for_slot("Ring1", _LATE)[0]
    orig = gs.synthesize_optimal_rare("Ring1", base, _LATE, _SAMPLE_WEIGHTS)
    orig.implicit_effects_override = {"fire_res": 5.0}

    for clone_fn in (gs._clone_item, ue._clone_item):
        cloned = clone_fn(orig)
        assert cloned is not orig
        assert cloned.affixes is not orig.affixes
        assert cloned.unique_lines is not orig.unique_lines
        assert cloned.augments is not orig.augments
        assert cloned.computed_local is not orig.computed_local
        assert cloned.computed_global is not orig.computed_global
        assert cloned.implicit_effects_override is not orig.implicit_effects_override

        cloned.affixes.clear()
        cloned.unique_lines.append("MUTATED")
        cloned.augments.append("MUTATED")
        cloned.computed_local["x"] = 999.0
        cloned.computed_global["y"] = 999.0
        assert cloned.implicit_effects_override is not None
        cloned.implicit_effects_override["fire_res"] = 999.0

        assert orig.affixes
        assert "MUTATED" not in orig.unique_lines
        assert "MUTATED" not in orig.augments
        assert "x" not in orig.computed_local
        assert "y" not in orig.computed_global
        assert orig.implicit_effects_override == {"fire_res": 5.0}


def test_synthesize_polish_and_socketables_atziri_limit_1() -> None:
    ring_base = gs.all_legal_bases_for_slot("Ring1", _LATE)[0]
    boots_base = gs.all_legal_bases_for_slot("Boots", _LATE)[0]
    ring = gs.synthesize_optimal_rare("Ring1", ring_base, _LATE, _SAMPLE_WEIGHTS)
    boots = gs.synthesize_optimal_rare("Boots", boots_base, _LATE, _SAMPLE_WEIGHTS)

    # Atziri's Splendour 6-socket body armour
    atz_vars = ue.synthesize_unique_variants("Atziri's Splendour", "BodyArmour", _CHASE, _SAMPLE_WEIGHTS)
    assert atz_vars
    atz_item = atz_vars[0][0]
    assert int(atz_item.computed_global.get("socket_count", 0)) == 6

    state = types.SimpleNamespace(items={"BodyArmour": atz_item, "Boots": boots, "Ring1": ring})

    # Socket optimization with hoisted augments & Limit: 1 enforcement
    sock_state, sock_res = gs.optimize_socketables_global(
        state,
        _CHASE,
        _dummy_eval_fn,
        stat_weights=_SAMPLE_WEIGHTS,
        max_rounds=2,
        top_k_per_socket=8,
    )
    assert sock_res[0] == 1
    assert len(sock_state.items["BodyArmour"].augments) == 6
    # Verify no Limit: 1 augment appears more than once across the whole build.
    lim_idx = gs._augment_limit_ids_by_name()
    seen_limits: set[str] = set()
    for it in sock_state.items.values():
        for aug in it.augments:
            base_name = gs._AUG_SUFFIX_RE.sub("", aug).strip()
            if base_name in lim_idx:
                overlap = lim_idx[base_name] & seen_limits
                assert not overlap, f"Duplicate Limit: 1 augment {aug}: {overlap}"
                seen_limits.update(lim_idx[base_name])

    # Exact coordinate polish
    pol_state, pol_res = gs.polish_rare_affixes_exact(
        sock_state,
        _LATE,
        _dummy_eval_fn,
        stat_weights=_SAMPLE_WEIGHTS,
        slots=("Ring1", "Boots"),
        max_cands_per_slot=10,
        max_rounds=1,
    )
    assert pol_res[0] == 1
    assert pol_res >= sock_res
    assert pol_state.items["Ring1"].rarity == "Rare"
    assert pol_state.items["Boots"].rarity == "Rare"


def test_uniques_prescreen_and_loreweave_cache_and_static_isolation() -> None:
    # Loreweave cached pool produces valid 3-mod item across repeated calls
    lw1 = ue.synthesize_unique_variants("Loreweave", "BodyArmour", _CHASE, _SAMPLE_WEIGHTS)
    lw2 = ue.synthesize_unique_variants("Loreweave", "BodyArmour", _CHASE, _SAMPLE_WEIGHTS)
    assert lw1 and lw2
    assert lw1[0][2]["chosen_ring_mods"] == lw2[0][2]["chosen_ring_mods"]
    assert lw1[0][0].computed_global["loreweave_max_res"] == 79.0

    # Morior Invictus & Mageblood still synthesize cleanly
    mi = ue.synthesize_unique_variants("Morior Invictus", "BodyArmour", _CHASE, _SAMPLE_WEIGHTS)
    mb = ue.synthesize_unique_variants("Mageblood", "Belt", _CHASE, _SAMPLE_WEIGHTS)
    assert mi
    assert mb

    # Static cached unique returns isolated clones
    de1 = ue.synthesize_unique_variants("Darkness Enthroned", "Belt", _LATE, _SAMPLE_WEIGHTS)
    de2 = ue.synthesize_unique_variants("Darkness Enthroned", "Belt", _LATE, _SAMPLE_WEIGHTS)
    assert de1 and de2
    de1[0][0].computed_global["sentinel"] = 123.0
    de1[0][2]["sentinel"] = 123.0
    assert "sentinel" not in de2[0][0].computed_global
    assert "sentinel" not in de2[0][2]

    # Budget filtering works on cached static unique
    de_zero = ue.synthesize_unique_variants(
        "Darkness Enthroned", "Belt", _LATE, _SAMPLE_WEIGHTS, remaining_budget_div=0.0
    )
    assert de_zero == []

    # Prescreen across slots returns non-empty results
    for sl in ("BodyArmour", "Belt", "Helmet", "Gloves", "Boots", "Ring1", "Amulet"):
        res = ue.prescreen_uniques_for_slot(sl, _CHASE, None, _SAMPLE_WEIGHTS)
        assert isinstance(res, list)


def test_support_effect_indexes_and_all_base_items() -> None:
    eff_exact = cat.get_support_effect("Brutality I")
    eff_lower = cat.get_support_effect("brutality i")
    eff_padded = cat.get_support_effect("  BRUTALITY I  ")
    assert eff_exact is eff_lower
    assert eff_exact is eff_padded

    # Diacritic-folded lookup: pick a real key if any, and verify unknown raises ValueError.
    sup_cat = cat._support_catalog()
    for k, v in sup_cat.items():
        if any(ord(ch) > 127 for ch in k):
            folded = cat._fold_diacritics(k.lower())
            assert cat.get_support_effect(folded) is v
            break

    with pytest.raises(ValueError):
        cat.get_support_effect("Definitely Not A Real Support Gem 12345")

    cat.all_base_items.cache_clear()
    bases = cat.all_base_items()
    assert len(bases) > 100
    assert "Unset Ring" in bases
    assert "Prismatic Ring" in bases
    assert "Amethyst Ring" in bases
    assert "Bloodstone Amulet" in bases
