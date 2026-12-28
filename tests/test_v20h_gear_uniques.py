"""Wave v20h unit tests for flask/charm parsing, mana/flask/Spirit weights, and Mageblood Quicksilver."""

from __future__ import annotations

from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import specs
from sebbuild_poe2.unified import uniques_engine as ue


def _stage(tier: str) -> specs.StageSpec:
    for st in specs.DEFAULT_STAGES:
        if st.tier.lower() == tier.lower() or st.name.lower() == tier.lower():
            return st
    raise KeyError(tier)


def test_parse_special_mod_lines_flask_and_charm_mods() -> None:
    cases = [
        (["(63-70)% increased Charges gained"], "flask_charges_gained_inc", 66.0),
        (["Gains 0.25 Charges per Second"], "flask_charges_per_second", 0.25),
        (
            ["(93-100)% increased Mana Recovered", "Removes 15% of Mana Recovered from Life when used"],
            "flask_mana_rec_inc",
            96.0,
        ),
        (["(91-100)% more Recovery if used while on Low Mana"], "flask_more_recovery_low_mana_pct", 95.0),
        (["(28-30)% of Recovery applied Instantly"], "instant_flask_recovery_pct", 29.0),
        (["50% reduced Amount Recovered", "Instant Recovery"], "instant_life_flask", 1.0),
        (["Recover (230-300) Mana when Used"], "charm_mana_on_use", 265.0),
        (["Also grants (355-500) Guard"], "charm_guard_on_use", 427.0),
    ]
    for lines, expected_key, expected_val in cases:
        parsed = gs._parse_special_mod_lines(lines, False, False, allow_flask_charm=True)
        assert parsed is not None, f"Failed to parse flask/charm mod lines: {lines}"
        _rendered, _loc, glob = parsed
        assert expected_key in glob, f"Expected {expected_key} in {glob} for {lines}"
        assert glob[expected_key] == expected_val


def test_synthesize_optimal_flask_or_charm_ranks_mana_and_charm_mods() -> None:
    chase = _stage("chase")

    # Caustic prefix + of the Eternal suffix on ManaFlask1
    mana_items = gs.synthesize_optimal_flask_or_charm(
        "ManaFlask1",
        chase,
        {"flask_mana_rec_inc": 2.0, "flask_charges_gained_inc": 2.0},
        top_k=4,
    )
    assert mana_items
    top_mana = mana_items[0]
    assert top_mana.computed_global.get("flask_mana_rec_inc", 0.0) >= 90.0
    assert top_mana.computed_global.get("flask_charges_gained_inc", 0.0) >= 60.0
    assert any("Mana Recovered" in a.text for a in top_mana.affixes)
    assert any("Charges gained" in a.text for a in top_mana.affixes)

    # of the Sylvan suffix ranks #1 when mana_flask_charges_per_s weight is positive
    sylvan_items = gs.synthesize_optimal_flask_or_charm(
        "ManaFlask1",
        chase,
        {"mana_flask_charges_per_s": 50.0, "flask_mana_rec_inc": 0.1},
        top_k=2,
    )
    assert sylvan_items
    assert sylvan_items[0].computed_global.get("flask_charges_per_second", 0.0) >= 0.25
    assert any("Charges per Second" in a.text for a in sylvan_items[0].affixes)

    # Seething prefix ranks #1 when instant_life_flask weight is positive
    seething_items = gs.synthesize_optimal_flask_or_charm(
        "ManaFlask1",
        chase,
        {"instant_life_flask": 100.0},
        top_k=2,
    )
    assert seething_items
    assert seething_items[0].computed_global.get("instant_life_flask", 0.0) == 1.0
    assert any("Instant Recovery" in a.text for a in seething_items[0].affixes)

    # Raindancer's prefix ranks #1 on Charm1 when mana/charm recovery weight is positive
    charm_items = gs.synthesize_optimal_flask_or_charm(
        "Charm1",
        chase,
        {"flask_mana_rec_inc": 1.0, "flask_charges_gained_inc": 1.0},
        top_k=2,
    )
    assert charm_items
    assert charm_items[0].quality == 0
    assert charm_items[0].computed_global.get("charm_mana_on_use", 0.0) >= 230.0
    assert any("Mana when Used" in a.text for a in charm_items[0].affixes)


def test_canonical_mana_flask_and_spirit_weight_keys_exposed() -> None:
    required_keys = (
        "mana_flat",
        "mana_regen_pct",
        "mana_cost_eff",
        "cost_efficiency",
        "attack_cost_efficiency",
        "life_cost_eff",
        "phys_mana_leech",
        "inc_mana_leeched",
        "mana_on_kill_pct",
        "mana_on_kill",
        "mana_on_hit",
        "mana_cost_to_life_pct",
        "flask_mana_rec_inc",
        "flask_charges_gained_inc",
        "mana_flask_charges_per_s",
        "spirit",
        "spirit_pct",
        "spirit_res_eff",
    )
    for key in required_keys:
        assert key in gs._PROBE_TO_CANONICAL_WEIGHTS, f"Missing {key} in _PROBE_TO_CANONICAL_WEIGHTS"
        assert key in gs._STAT_BUCKET_CHAMPION_KEYS, f"Missing {key} in _STAT_BUCKET_CHAMPION_KEYS"

    # Verify projection + _score_with_ctx handle mana, cost efficiency, leech, kill, flask, and Spirit stats.
    proj = gs._project_stat_weights(
        {
            "mana_flat": 1.0,
            "cost_efficiency": 2.0,
            "phys_mana_leech": 3.0,
            "mana_on_kill_pct": 4.0,
            "flask_mana_rec_inc": 5.0,
            "spirit": 6.0,
        }
    )
    sctx = gs._build_scorer_ctx(proj)
    assert proj["flat_mana"] == 1.0
    assert proj["mana_cost_efficiency"] == 2.0
    assert proj["spirit_res_eff"] == 6.0
    score = gs._score_with_ctx(
        {},
        {
            "mana_cost_efficiency": 10.0,
            "phys_mana_leech": 5.0,
            "recover_mana_on_kill_pct": 2.0,
            "flask_amount_recovered_inc": 4.0,
            "spirit_res_eff": 3.0,
        },
        proj,
        sctx,
    )
    assert score == 10.0 * 2.0 + 5.0 * 3.0 + 2.0 * 4.0 + 4.0 * 5.0 + 3.0 * 6.0


def test_mageblood_chase_includes_quicksilver_variant_with_max_variants_ge_2() -> None:
    chase = _stage("chase")
    # Strongly favor resistance/evasion with zero MS weight so top tuple has no Quicksilver.
    low_ms_weights = {"all_ele_res": 10.0, "fire_res": 5.0, "cold_res": 5.0, "light_res": 5.0, "inc_evasion": 4.0}
    variants = ue.synthesize_unique_variants(
        "Mageblood",
        "Belt1",
        chase,
        low_ms_weights,
        max_variants=2,
    )
    assert len(variants) == 2
    leg_lists = [meta["legacies"] for _it, _p, meta in variants]
    assert "Quicksilver" not in leg_lists[0]
    assert any("Quicksilver" in legs for legs in leg_lists)
    # Variant IDs must be distinct so all_legal_uniques_for_slot keeps both.
    variant_ids = {meta["variant_id"] for _it, _p, meta in variants}
    assert len(variant_ids) == 2
    assert ue.all_legal_uniques_for_slot("Belt1", chase, None, low_ms_weights, max_variants_per_unique=2)
    belt_mb = [
        meta["legacies"]
        for it, _p, meta in ue.all_legal_uniques_for_slot(
            "Belt1", chase, None, low_ms_weights, max_variants_per_unique=2
        )
        if it.name == "Mageblood"
    ]
    assert len(belt_mb) == 2
    assert any("Quicksilver" in legs for legs in belt_mb)
