"""Wave 21 unit tests for Original Sin, Mageblood Pareto combos, prescreen, and Priority-1 uniques."""

from __future__ import annotations

from dataclasses import replace

import pytest

from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import specs
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified import uniques_engine as ue

_MID = next(s for s in specs.DEFAULT_STAGES if s.tier == "mid")
_LATE = next(s for s in specs.DEFAULT_STAGES if s.tier == "late")
_CHASE = next(s for s in specs.DEFAULT_STAGES if s.tier == "chase")


def test_original_sin_always_sets_ele_to_chaos_100_all_variants() -> None:
    weights = {"inc_ele": 2.0, "chaos_res": 1.0, "crit_multi": 3.0, "dps": 2.0}
    for stage in (_MID, _LATE, _CHASE):
        variants = ue.synthesize_unique_variants("Original Sin", "Ring1", stage, weights, remaining_budget_div=500.0)
        assert variants, f"Expected Original Sin variants in {stage.name}"
        for item, _price, meta in variants:
            assert item.computed_global.get("ele_to_chaos_100") == pytest.approx(1.0), (
                f"Missing ele_to_chaos_100 on {stage.name} variant {meta['variant_id']}: {item.computed_global}"
            )
            assert item.computed_global.get("chaos_res", 0.0) > 0.0
        if stage.tier in ("late", "chase"):
            # Verify corrupted Original Sin variants also preserve ele_to_chaos_100=1.0
            entry = ue._load_uniques_catalog_cached()["Original Sin"]
            corrupt_vars = ue._append_corrupted_variants(variants, entry, stage, weights, 500.0)
            assert any(it.is_corrupted for it, _p, _m in corrupt_vars), (
                f"Expected corrupted Original Sin variant in {stage.name}"
            )
            for item, _price, meta in corrupt_vars:
                assert item.computed_global.get("ele_to_chaos_100") == pytest.approx(1.0), (
                    f"Corrupted Original Sin lost ele_to_chaos_100 on {stage.name} {meta['variant_id']}"
                )

    # Direct static cache path also includes ele_to_chaos_100.
    cached = ue._synthesize_static_unique_cached(
        "Original Sin",
        "Ring1",
        _CHASE.tier,
        _CHASE.stage_num,
        _CHASE.char_lv,
        _CHASE.ilvl_cap,
        _CHASE.is_campaign,
    )
    assert cached
    assert cached[0][0].computed_global.get("ele_to_chaos_100") == pytest.approx(1.0)


def test_mageblood_pareto_diverse_up_to_six_variants() -> None:
    weights = {
        "inc_crit": 2.0,
        "inc_skill_speed": 2.0,
        "inc_generic_dmg": 1.5,
        "fire_res": 1.0,
        "cold_res": 1.0,
        "light_res": 1.0,
        "item_rarity": 1.5,
        "inc_ms": 1.0,
    }
    variants = ue.synthesize_unique_variants(
        "Mageblood",
        "Belt1",
        _CHASE,
        weights,
        remaining_budget_div=2000.0,
        max_variants=6,
    )
    assert len(variants) == 6

    multisets = [tuple(sorted(meta["legacies"])) for _it, _p, meta in variants]
    assert len(set(multisets)) == 6, f"Expected 6 distinct Mageblood tuples, got {multisets}"

    required = {
        tuple(sorted(("Diamond", "Diamond", "Silver", "Bismuth"))),
        tuple(sorted(("Diamond", "Diamond", "Sulphur", "Bismuth"))),
        tuple(sorted(("Diamond", "Diamond", "Gold", "Bismuth"))),
        tuple(sorted(("Diamond", "Diamond", "Quicksilver", "Bismuth"))),
    }
    assert required.issubset(set(multisets)), f"Missing required Pareto tuples from {multisets}"

    pure_off_opts = {
        tuple(sorted(("Diamond", "Diamond", "Silver", "Sulphur"))),
        tuple(sorted(("Diamond", "Diamond", "Diamond", "Silver"))),
    }
    assert set(multisets) & pure_off_opts, f"Expected pure offensive tuple in {multisets}"

    for item, _price, meta in variants:
        assert meta["duplicate_effect_pct"] <= rp.MAGEBLOOD_DUPLICATE_EFFECT_CAP
        assert meta["mageblood_charm_slots"] <= rp.MAGEBLOOD_CHARM_SLOTS_CAP
        assert item.computed_global["mageblood_charm_slots"] == float(rp.MAGEBLOOD_CHARM_SLOTS_CAP)
        assert not rp.validate_named_unique(
            "Mageblood",
            {
                "duplicate_effect": float(meta["duplicate_effect_pct"]),
                "charm_slots": float(meta["mageblood_charm_slots"]),
            },
            "chase",
        )

    # stage.min_item_rarity > 0 also unlocks Gold+Bismuth even when item_rarity weight is 0.
    iir_stage = replace(_CHASE, min_item_rarity=50.0)
    no_iir_weights = {"inc_crit": 2.0, "inc_skill_speed": 2.0, "inc_generic_dmg": 1.5}
    iir_vars = ue.synthesize_unique_variants(
        "Mageblood",
        "Belt1",
        iir_stage,
        no_iir_weights,
        remaining_budget_div=2000.0,
        max_variants=6,
    )
    iir_multisets = {tuple(sorted(meta["legacies"])) for _it, _p, meta in iir_vars}
    assert tuple(sorted(("Diamond", "Diamond", "Gold", "Bismuth"))) in iir_multisets


def test_prescreen_zeroes_dead_ele_ignore_enemy_res_under_ele_to_chaos_100() -> None:
    idx = ue._precomputed_unique_index()
    cc_info = idx["The Coming Calamity"]
    assert cc_info["has_ele_only_ignore_enemy_res"] is True

    base_weights = {"ignore_enemy_res": 500.0, "inc_ele": 2.0, "flat_es": 1.0, "flat_ev": 1.0}
    score_normal = ue._score_primitive_relevance(
        cc_info["has_primitives"],
        cc_info["primitive_types"],
        cc_info["primitive_tags"],
        base_weights,
        ele_to_chaos_active=False,
        has_ele_only_ignore_enemy_res=True,
    )
    score_chaos = ue._score_primitive_relevance(
        cc_info["has_primitives"],
        cc_info["primitive_types"],
        cc_info["primitive_tags"],
        {**base_weights, "ele_to_chaos_100": 1.0},
        ele_to_chaos_active=True,
        has_ele_only_ignore_enemy_res=True,
    )
    assert score_normal > 0.0
    assert score_chaos == 0.0

    # End-to-end prescreen with ele_to_chaos_100 shadow does not put The Coming Calamity ahead of EV/ES chests.
    pre_chaos = ue.prescreen_uniques_for_slot(
        "BodyArmour1",
        _CHASE,
        None,
        {"flat_es": 5.0, "flat_ev": 5.0, "es_pct": 3.0, "ev_pct": 3.0, "ignore_enemy_res": 500.0},
        constraint_shadows={"ele_to_chaos_100": 1.0},
        top_k=5,
        remaining_budget_div=500.0,
    )
    assert pre_chaos
    assert pre_chaos[0][0].name != "The Coming Calamity"


def test_wave21_priority1_uniques_modeled_and_synthesize() -> None:
    expected = {
        "The Fall of the Axe": ("Charm1", {"onslaught_charm": 1.0}),
        "Alpha's Howl": ("Helm1", {"spirit": 60.0, "presence_radius_mult": 2.0}),
        "Bursting Decay": ("Ring1", {"added_phys_pct_max_life": 3.0, "self_life_degen_pct": 5.0}),
        "Svalinn": ("Offhand1", {"lucky_block": 1.0}),
        "Chernobog's Pillar": ("Offhand1", {"fire_extra_per_block_pct": 1.0}),
        "Agnar": ("Weapon1", {"cold_pen_vs_frozen": 50.0}),
        "Sable Edge": ("Weapon1", {"bleed_faster_pct": 100.0, "inc_as_while_leeching": 25.0}),
        "Makoto": ("Weapon1", {"phys_to_chaos_pct": 73.0}),
        "Sine Aequo": ("Gloves1", {"immobilise_threshold_pct": 50.0}),
        "Greentusk": ("Offhand3", {"greentusk_parry_engage": 1.0}),
    }
    for name, (slot, req_globals) in expected.items():
        assert up.is_unique_primitive_modeled(name) is True, f"{name} not primitive-modeled"
        assert ue.is_unique_modeled_and_safe(name) is True, f"{name} not modeled_and_safe"
        variants = ue.synthesize_unique_variants(
            name, slot, _CHASE, {"dps": 2.0, "ehp": 2.0}, remaining_budget_div=500.0
        )
        assert variants, f"No variants synthesized for {name} in {slot}"
        base_item = variants[0][0]
        for gk, gv in req_globals.items():
            assert base_item.computed_global.get(gk) == pytest.approx(gv), (
                f"{name}.{gk}: expected {gv}, got {base_item.computed_global.get(gk)}"
            )

    # Agnar scales flat Cold damage per player level and adds +(5-8)% base crit (5% base + 5-8% = 10-13%).
    agnar_item = ue.synthesize_unique_variants("Agnar", "Weapon1", _CHASE, {"dps": 2.0}, remaining_budget_div=500.0)[0][
        0
    ]
    assert agnar_item.computed_local.get("cold_min", 0.0) >= 2.0 * _CHASE.char_lv
    assert agnar_item.computed_local.get("cold_max", 0.0) >= 5.0 * _CHASE.char_lv
    assert agnar_item.computed_local.get("crit_chance", 0.0) >= 10.0

    # Svalinn inverted blocked-hit damage taken roll (0-20%, lower is better).
    sval_item = ue.synthesize_unique_variants("Svalinn", "Offhand1", _CHASE, {"ehp": 2.0}, remaining_budget_div=500.0)[
        0
    ][0]
    assert 0.0 <= sval_item.computed_global["block_dmg_taken_pct"] <= 20.0
    sval_prims = up.get_unique_primitives("Svalinn")
    sval_def = up.compute_defense_primitive_mods(tuple(("Svalinn", p) for p in sval_prims))
    assert sval_def["lucky_block"] is True
    assert sval_def["block_dmg_taken_pct"] == pytest.approx(10.0)

    # Bursting Decay life drain downside is visible to defense primitive mods.
    bd_prims = up.get_unique_primitives("Bursting Decay")
    bd_def = up.compute_defense_primitive_mods(tuple(("Bursting Decay", p) for p in bd_prims))
    assert bd_def["life_drain_per_s_pct"] == pytest.approx(5.0)
    bd_hit = up.compute_hit_primitive_mods(tuple(("Bursting Decay", p) for p in bd_prims))
    assert bd_hit["added_phys_pct_max_life"] == pytest.approx(3.0)

    # Chernobog's Pillar does not dump unconditional 1% extra fire into extra_as.
    cp_prims = up.get_unique_primitives("Chernobog's Pillar")
    cp_hit = up.compute_hit_primitive_mods(tuple(("Chernobog's Pillar", p) for p in cp_prims))
    assert cp_hit["fire_extra_per_block_pct"] == pytest.approx(1.0)
    assert cp_hit["extra_as"] == []

    # Greentusk matches Offhand1, Offhand2, Offhand3 cleanly even without weapon-class filter.
    for oh_slot in ("Offhand1", "Offhand2", "Offhand3"):
        all_oh = ue.all_legal_uniques_for_slot(oh_slot, _CHASE, None, {"dps": 1.0}, remaining_budget_div=500.0)
        assert any(it.name == "Greentusk" for it, _p, _m in all_oh), f"Greentusk missing in {oh_slot}"
        # Greentusk (Ezomyte One Hand Sword) must be excluded on Dagger-only weapon filters,
        # and included when One Hand Swords are allowed.
        all_oh_dagger = ue.all_legal_uniques_for_slot(
            oh_slot,
            _CHASE,
            None,
            {"dps": 1.0},
            allowed_weapon_classes=("Daggers",),
            remaining_budget_div=500.0,
        )
        assert not any(it.name == "Greentusk" for it, _p, _m in all_oh_dagger), (
            f"Greentusk leaked in {oh_slot} (Daggers)"
        )
        all_oh_sword = ue.all_legal_uniques_for_slot(
            oh_slot,
            _CHASE,
            None,
            {"dps": 1.0},
            allowed_weapon_classes=("One Hand Swords",),
            remaining_budget_div=500.0,
        )
        assert any(it.name == "Greentusk" for it, _p, _m in all_oh_sword), (
            f"Greentusk missing in {oh_slot} (One Hand Swords)"
        )


def test_loreweave_banned_and_echo_of_kalandra_gated_under_budget() -> None:
    assert "Loreweave" in ue.BANNED_UNIQUES
    lw_pre = ue.prescreen_uniques_for_slot("BodyArmour1", _CHASE, None, {"fire_res": 2.0, "max_life": 1.0}, top_k=50)
    assert "Loreweave" not in {it.name for it, _p, _m in lw_pre}

    # Unpriced Echo of Kalandra stays gated under finite budgets.
    assert (
        ue.synthesize_unique_variants("Echo of Kalandra", "Weapon1", _CHASE, {"dps": 2.0}, remaining_budget_div=1000.0)
        == []
    )
    eok_pre = ue.prescreen_uniques_for_slot(
        "Weapon1", _CHASE, None, {"dps": 2.0}, top_k=50, remaining_budget_div=1000.0
    )
    assert "Echo of Kalandra" not in {it.name for it, _p, _m in eok_pre}
