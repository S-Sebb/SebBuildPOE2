"""Focused regression tests for `sebbuild_poe2.core.special_variants` (PoE2 1.0 special currencies & Vaal uniques)."""

from __future__ import annotations

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import special_variants as sv


def test_datamine_integrity_48_vaal_uniques_and_216_cultivated_mods() -> None:
    dm = sv.load_special_currencies_datamine()
    assert dm["vaal_cultivation_eligible_count"] == 48
    assert dm["vaal_cultivation_all_mods_count"] == 216
    assert len(sv.CULTIVATION_ELIGIBLE_UNIQUES) == 48
    assert len(sv.CULTIVATED_ALL_MODS_216) == 216
    for expected in (
        "Soul Tether",
        "Hateforge",
        "Atziri's Acuity",
        "Atziri's Step",
        "Powertread",
        "Constricting Command",
        "Zerphi's Serape",
        "Atziri's Splendour",
        "Idle Hands",
        "The Adorned",
        "Redflare Conduit",
        "Flesh Crucible",
    ):
        assert expected in sv.CULTIVATION_ELIGIBLE_UNIQUES
    for non_vaal in (
        "Hinekora's Sight",
        "Mageblood",
        "Sorrowshroud",
        "Fidelio",
        "Blood Price",
        "Cloak of Flame",
        "Agnar",
    ):
        assert non_vaal not in sv.CULTIVATION_ELIGIBLE_UNIQUES
    prices = sv.get_currency_prices_div()
    assert prices["Vaal Orb"] > 0.0
    assert prices["Vaal Cultivation Orb"] > 0.0
    assert prices["Omen of Sanctification"] > 0.0


def test_vaal_cultivation_rejects_non_vaal_uniques_uncorrupted_and_cross_item_mods() -> None:
    # Non-Vaal unique (Hinekora's Sight) CANNOT be cultivated
    errs_hinekora = sv.validate_vaal_cultivation(
        "Hinekora's Sight",
        ["Cannot be Blinded"],
        ["25% increased Attack Speed"],
        is_base_corrupted=True,
    )
    assert errs_hinekora and "NOT one of the 48 eligible" in errs_hinekora[0]

    # Uncorrupted Vaal unique rejected
    errs_uncorr = sv.validate_vaal_cultivation(
        "Soul Tether",
        ["You lose 5% of maximum Energy Shield per second"],
        ["13% increased Energy Shield Recovery rate"],
        is_base_corrupted=False,
    )
    assert any("already be Corrupted" in e for e in errs_uncorr)

    # Cross-item cultivated mod rejected (Hateforge 25% AS cannot roll on Soul Tether)
    errs_cross = sv.validate_vaal_cultivation(
        "Soul Tether",
        ["You lose 5% of maximum Energy Shield per second"],
        ["25% increased Attack Speed"],
        is_base_corrupted=True,
    )
    assert any("NOT in Soul Tether's" in e for e in errs_cross)

    # More than 2 replacements or mismatched lost/added rejected
    errs_mismatch = sv.validate_vaal_cultivation(
        "Soul Tether",
        ["You lose 5% of maximum Energy Shield per second"],
        ["13% increased Energy Shield Recovery rate", "Life Regeneration is applied to Energy Shield instead"],
        is_base_corrupted=True,
    )
    assert any("1-for-1" in e for e in errs_mismatch)


def test_vaal_cultivation_enforces_1_0_version_history_protections() -> None:
    # 1.0.0 Redflare Conduit: CANNOT remove 'Lose all Power Charges on reaching maximum Power Charges'
    errs_rf = sv.validate_vaal_cultivation(
        "Redflare Conduit",
        ["Lose all Power Charges on reaching maximum Power Charges"],
        ["220% increased Evasion and Energy Shield"],
        is_base_corrupted=True,
        tier="late",
    )
    assert any("PROTECTED in PoE2 1.0" in e for e in errs_rf)

    # 1.0.0 Atziri's Acuity: Vaal Pact and Leech 10% are protected; legacy Chance to Bleed was replaced by Bleed Magnitude
    errs_vp = sv.validate_vaal_cultivation(
        "Atziri's Acuity",
        ["Vaal Pact"],
        ["8% increased maximum Life"],
        is_base_corrupted=True,
        tier="late",
    )
    assert any("PROTECTED in PoE2 1.0" in e for e in errs_vp)

    errs_legacy_bleed = sv.validate_vaal_cultivation(
        "Atziri's Acuity",
        ["10% of Physical damage dealt by your Hits causes Blood Loss"],
        ["40% increased chance to inflict Bleeding"],
        is_base_corrupted=True,
        tier="late",
    )
    assert any("NOT in Atziri's Acuity's" in e for e in errs_legacy_bleed)

    ok_bleed_mag = sv.validate_vaal_cultivation(
        "Atziri's Acuity",
        ["10% of Physical damage dealt by your Hits causes Blood Loss"],
        ["40% increased Magnitude of Bleeding you inflict"],
        is_base_corrupted=True,
        tier="late",
    )
    assert ok_bleed_mag == []


def test_vaal_cultivation_negative_reduced_roll_policy_enforced() -> None:
    # Powertread cultivated template: (-60—60)% reduced Critical Damage Bonus if you've consumed a Power Charge Recently
    # +36% increased (= -36% reduced) -> position (60 - (-36))/120 = 0.80 -> legal Chase, rejected Late (cap 0.70)!
    assert (
        sv.validate_vaal_cultivation(
            "Powertread",
            ["+15 to Intelligence"],
            ["36% increased Critical Damage Bonus if you've consumed a Power Charge Recently"],
            is_base_corrupted=True,
            tier="chase",
        )
        == []
    )
    errs_late = sv.validate_vaal_cultivation(
        "Powertread",
        ["+15 to Intelligence"],
        ["36% increased Critical Damage Bonus if you've consumed a Power Charge Recently"],
        is_base_corrupted=True,
        tier="late",
    )
    assert any("roll position 0.80 > late cap 0.70" in e for e in errs_late)

    # Perfect +60% increased (pos 1.00) rejected even in Chase
    errs_max = sv.validate_vaal_cultivation(
        "Powertread",
        ["+15 to Intelligence"],
        ["60% increased Critical Damage Bonus if you've consumed a Power Charge Recently"],
        is_base_corrupted=True,
        tier="chase",
    )
    assert any("roll position 1.00 > chase cap 0.80" in e for e in errs_max)


def test_corrupted_hinekoras_sight_builders_and_exclusivity() -> None:
    h_mana = sv.build_corrupted_hinekoras_sight("mana_leech_2pct", tier="late", anoint_name="Celestial Concoction")
    assert h_mana.name == "Hinekora's Sight"
    assert h_mana.req_lv == 24
    assert h_mana.computed_global["inevitable_attack_crits"] == 1.0
    assert h_mana.computed_global["cannot_be_blinded"] == 1.0
    assert h_mana.computed_global["phys_mana_leech"] == 2.0
    assert "Corrupted" in h_mana.unique_lines

    h_skills = sv.build_corrupted_hinekoras_sight("plus1_all_skills", tier="late")
    assert h_skills.computed_global["all_gem_lv"] == 1.0

    h_maxres = sv.build_corrupted_hinekoras_sight("max_ele_res_1pct", tier="late")
    assert h_maxres.computed_global["max_fire_res"] == 1.0
    assert h_maxres.computed_global["max_cold_res"] == 1.0
    assert h_maxres.computed_global["max_light_res"] == 1.0

    h_life = sv.build_corrupted_hinekoras_sight("life_leech_3pct", tier="mid")
    assert h_life.computed_global["phys_life_leech"] == 3.0

    # Ordinary corruption exclusivity & slot legality
    errs_slot = sv.validate_ordinary_corruption("Amulets", "+1 to Level of all Melee Skills")
    assert errs_slot
    errs_excl = sv.validate_ordinary_corruption(
        "Body Armours", "+1% to all Maximum Elemental Resistances", extra_socket=True
    )
    assert any("mutually exclusive" in e for e in errs_excl)
    assert (
        sv.validate_ordinary_corruption(
            "Body Armours",
            "+1% to all Maximum Elemental Resistances",
            extra_socket=True,
            already_corrupted=True,
            use_architect_orb=True,
        )
        == []
    )
    errs_sanct = sv.validate_ordinary_corruption(
        "Amulets", "Leech 2% of Physical Attack Damage as Mana", already_sanctified=True
    )
    assert any("Sanctified" in e for e in errs_sanct)


def test_orb_of_sacrifice_rare_only_and_explicit_removal() -> None:
    # Uniques are strictly illegal for Orbs of Sacrifice
    errs_uniq = sv.validate_orb_of_sacrifice(
        "Unique",
        "Amulets",
        "Leech 2% of Physical Attack Damage as Mana",
        "Leech 6% of Physical Attack Damage as Mana",
        "Cannot be Blinded",
    )
    assert any("ONLY to Corrupted Rare" in e for e in errs_uniq)

    # Legal Rare Gloves Kopec's Sacrifice (+1 -> +2 Melee Skills, 5 remaining explicits)
    assert (
        sv.validate_orb_of_sacrifice(
            "Rare",
            "Gloves",
            "+1 to Level of all Melee Skills",
            "+2 to Level of all Melee Skills",
            "of the Lynx",
            remaining_explicit_count=5,
            tier="chase",
        )
        == []
    )
    # 6 remaining explicits rejected (must lose 1 explicit!)
    errs_6 = sv.validate_orb_of_sacrifice(
        "Rare",
        "Gloves",
        "+1 to Level of all Melee Skills",
        "+2 to Level of all Melee Skills",
        "of the Lynx",
        remaining_explicit_count=6,
        tier="chase",
    )
    assert any("<= 5" in e for e in errs_6)

    # Applying Kopec's Sacrifice to a 6-mod Rare Gloves drops 1 explicit and adds +2 Melee Skills
    rare_gloves = im.build_rare(
        "Gloves1",
        "Test Grips",
        "Secured Wraps",
        "Gloves_dex_int",
        [
            ("Tempered", (15.0, 26.0)),
            ("Unreal", (90.0,)),
            ("Virile", (138.0,)),
            ("of Dueling", ()),
            ("of Renown", (16.0,)),
            ("of Calamity", (29.0,)),
        ],
        tier="chase",
    )
    assert len(rare_gloves.affixes) == 6
    sac_variant = sv.get_all_special_variants()["rare_gloves_kopec_plus2_melee"]
    sac_gloves = sv.apply_special_variant(rare_gloves, sac_variant, tier="chase")
    assert len(sac_gloves.affixes) == 5
    assert sac_gloves.computed_global["melee_gem_lv"] == 4.0  # +2 explicit + +2 upgraded enchant!


def test_infuser_and_sanctification_mechanics() -> None:
    rare_dagger = im.build_rare(
        "Weapon1",
        "Test Fang",
        "Honed Dagger",
        "Daggers",
        [
            ("Merciless", (175.0,)),
            ("Tempered", (30.0, 51.0)),
            ("Entombing", (68.0, 104.0)),
            ("of War", ()),
            ("of Infamy", (25.0,)),
            ("of Ruin", (55.0,)),
        ],
        tier="chase",
    )
    base_pdps = rare_dagger.computed_local["pdps"]
    inf_var = sv.get_all_special_variants()["rare_dagger_infuser_26q"]
    infused = sv.apply_special_variant(rare_dagger, inf_var, tier="chase")
    assert infused.quality == 26
    assert infused.computed_local["pdps"] == pytest.approx(base_pdps * (1.26 / 1.20), rel=0.01)

    # Sanctification: Rare-only, 0.78..1.22 range, mutually exclusive with Corruption
    assert sv.validate_sanctification("Rare", scale_factor=1.08, tier="late") == []
    assert any("ONLY to Rare" in e for e in sv.validate_sanctification("Unique", scale_factor=1.08, tier="late"))
    assert any("Corrupted" in e for e in sv.validate_sanctification("Rare", already_corrupted=True, scale_factor=1.08))
    assert any(
        "outside PoE2 1.0 range" in e for e in sv.validate_sanctification("Rare", scale_factor=1.30, tier="chase")
    )


def test_all_catalog_variants_valid_and_cultivated_items_build_cleanly() -> None:
    catalog = sv.get_all_special_variants()
    assert len(catalog) >= 25
    for vid, v in catalog.items():
        errs = sv.validate_special_variant(v)
        assert errs == [], f"Variant {vid} failed validation: {errs}"
        if v.mechanism == "vaal_cultivation":
            item = sv.build_cultivated_unique_item(vid, tier=v.min_tier)
            agg = im.aggregate_loadout([item], enforce_limited_augments=False)
            assert item.name == v.item_name
            assert "Corrupted" in item.unique_lines
            assert agg.req_lv >= 1

    # Concrete Soul Tether cultivation removes ES degen & retains ES overleech
    st = sv.build_cultivated_unique_item("soul_tether_cult_es_recovery_no_degen", tier="mid")
    assert st.computed_global["soul_tether"] == 1.0
    assert st.computed_global["inc_es_recovery_rate"] == 13.0
    assert not any("lose 5%" in ln.lower() for ln in st.unique_lines)

    # Concrete Cultivated Hateforge keeps Rage on Hit & adds 25% AS while removing 'Lose all Rage'
    hf = sv.build_cultivated_unique_item("hateforge_cult_25as_no_rage_loss", tier="late")
    assert hf.computed_global["inc_as"] == 25.0
    assert hf.computed_global["rage_on_hit"] == 5.0
    assert "lose_all_rage_at_max" not in hf.computed_global


def test_pricing_separation_excludes_unpriced_from_verified_affordable_wins() -> None:
    # Verify real dated Conquerors of Wraeclast (2026-12-16) snapshot prices are loaded cleanly
    catalog = sv.get_all_special_variants()
    h_mana = catalog["hinekora_mana_leech_2pct"]
    assert h_mana.pricing.is_verified_priced is True
    assert h_mana.pricing.league == "Conquerors of Wraeclast"
    assert h_mana.pricing.snapshot_date == "2026-12-16"
    assert h_mana.pricing.price_div == pytest.approx(3.0)
    assert h_mana.pricing.listing_count == 4

    # 0-listing Hinekora +1 All Skills MUST stay unpriced_what_if
    h_p1 = catalog["hinekora_plus1_all_skills"]
    assert h_p1.pricing.is_verified_priced is False
    assert h_p1.pricing.price_div is None

    # Cultivated Soul Tether (16.0 Div verified) is over-budget at Late (15.0 Div) and affordable at Chase (150.0 Div)
    st_cult = catalog["soul_tether_cult_es_recovery_no_degen"]
    assert st_cult.pricing.is_verified_priced is True
    assert st_cult.pricing.price_div == pytest.approx(16.0)
    assert st_cult.pricing.listing_count == 11

    late_aff, late_what_if = sv.get_candidates_for_build(
        "invoker_dagger", "late", max_price_div=15.0, include_unpriced=True
    )
    assert "hinekora_mana_leech_2pct" in {v.variant_id for v in late_aff}
    assert "soul_tether_cult_es_recovery_no_degen" not in {v.variant_id for v in late_aff}
    assert "soul_tether_cult_es_recovery_no_degen" in {v.variant_id for v in late_what_if}
    assert "hinekora_plus1_all_skills" not in {v.variant_id for v in late_aff}

    chase_aff, chase_what_if = sv.get_candidates_for_build(
        "invoker_dagger", "chase", max_price_div=150.0, include_unpriced=True
    )
    assert "soul_tether_cult_es_recovery_no_degen" in {v.variant_id for v in chase_aff}
    assert "hinekora_plus1_all_skills" not in {v.variant_id for v in chase_aff}
    assert "hinekora_plus1_all_skills" in {v.variant_id for v in chase_what_if}

    for arch in ("invoker_dagger", "maa_sword"):
        verified_aff, what_if = sv.get_candidates_for_build(arch, "late", max_price_div=15.0, include_unpriced=True)
        # No unpriced or over-budget variant may EVER appear in verified_aff
        for v in verified_aff:
            assert v.pricing.is_verified_priced is True
            assert v.pricing.price_div is not None and v.pricing.price_div <= 15.0
            assert v.pricing.listing_count > 0
            assert v.pricing.confidence != "none"
        # Unpriced what-if variants are exposed separately
        assert any(not v.pricing.is_verified_priced for v in what_if)

    # Break-even evaluator strictly forbids unpriced variants from returning is_verified_affordable_win=True
    unpriced = sv.get_all_special_variants()["rare_gloves_kopec_plus2_melee"]
    assert not unpriced.pricing.is_verified_priced
    rep_u = sv.compute_break_even_threshold(
        unpriced,
        delta_dps_pct=12.0,
        delta_ehp_pct=0.0,
        baseline_div_per_1pct_upgrade=2.0,
        stage_budget_div=50.0,
    )
    assert rep_u.is_verified_affordable_win is False
    assert rep_u.verdict == "unpriced_what_if_promising"
    assert rep_u.max_justified_price_div == pytest.approx(24.0)

    # Synthetic verified affordable win vs overpriced check
    cheap_verified = sv.SpecialVariantCandidate(
        variant_id="test_cheap",
        display_name="Test Cheap",
        archetypes=("invoker_dagger",),
        slot="Amulet1",
        item_name="Hinekora's Sight",
        base_name="Stellar Amulet",
        item_class="Amulets",
        rarity="Unique",
        mechanism="ordinary_vaal_enchant",
        currency_used=("Vaal Orb",),
        min_tier="mid",
        added_lines=("Leech 2% of Physical Attack Damage as Mana",),
        pricing=sv.MarketPriceEvidence(
            status="priced_verified",
            price_div=1.5,
            price_low_div=1.0,
            price_high_div=2.0,
            base_item_price_div=0.11,
            incremental_price_div=1.39,
            listing_count=25,
            source="pathofexile.com/api/trade2 (securable)",
            league="Conquerors of Wraeclast",
            snapshot_date="2026-12-16",
            confidence="high",
        ),
    )
    rep_win = sv.compute_break_even_threshold(
        cheap_verified,
        delta_dps_pct=4.0,
        delta_ehp_pct=2.0,
        baseline_div_per_1pct_upgrade=1.0,
        stage_budget_div=10.0,
    )
    assert rep_win.is_verified_affordable_win is True
    assert rep_win.verdict == "verified_affordable_win"

    rep_over = sv.compute_break_even_threshold(
        cheap_verified,
        delta_dps_pct=0.5,
        delta_ehp_pct=0.0,
        baseline_div_per_1pct_upgrade=1.0,
        stage_budget_div=10.0,
    )
    assert rep_over.is_verified_affordable_win is False
    assert rep_over.verdict == "verified_overpriced"
