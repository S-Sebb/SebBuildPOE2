"""Focused regression tests for `sebbuild_poe2.core.special_variants` (PoE2 1.0 special currencies & Vaal uniques)."""

from __future__ import annotations

import json
import statistics

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import special_variants as sv


def _sample_chase_rare_gloves() -> im.LiteralItem:
    return im.build_rare(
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


def _sample_chase_rare_dagger() -> im.LiteralItem:
    return im.build_rare(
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


def test_fail_closed_on_undatamined_pools_and_fabricated_losses() -> None:
    # Vaal unique without a datamined replaceable-explicit table (Greed's Embrace) MUST fail closed
    errs_empty_repl = sv.validate_vaal_cultivation(
        "Greed's Embrace",
        ["Some fabricated mod"],
        ["100% reduced Presence Area of Effect"],
        is_base_corrupted=True,
    )
    assert any("failing closed" in e for e in errs_empty_repl)

    # Fabricated / placeholder lost modifier rejected on both cultivation and sacrifice
    errs_fab_cult = sv.validate_vaal_cultivation(
        "Soul Tether",
        ["1 random explicit modifier removed by orb"],
        ["13% increased Energy Shield Recovery rate"],
        is_base_corrupted=True,
    )
    assert any("fabricated" in e.lower() for e in errs_fab_cult)

    errs_fab_sac = sv.validate_orb_of_sacrifice(
        "Rare",
        "Gloves",
        "+1 to Level of all Melee Skills",
        "+2 to Level of all Melee Skills",
        "1 random explicit modifier removed by Kopec's Orb of Sacrifice",
        remaining_explicit_count=5,
        tier="chase",
    )
    assert any("concrete removed explicit" in e for e in errs_fab_sac)

    # Unknown / unmapped item class for Sacrifice MUST fail closed
    errs_unknown_cls = sv.validate_orb_of_sacrifice(
        "Rare",
        "Jewels",
        "+5 to Strength",
        "+10 to Strength",
        "of the Lynx",
        remaining_explicit_count=2,
        tier="late",
    )
    assert any("failing closed" in e for e in errs_unknown_cls)


def test_vaal_cultivation_rejects_non_vaal_uncorrupted_cross_item_and_1_0_protections() -> None:
    # Non-Vaal unique (Hinekora's Sight) CANNOT be cultivated
    errs_hinekora = sv.validate_vaal_cultivation(
        "Hinekora's Sight",
        ["Cannot be Blinded"],
        ["25% increased Attack Speed"],
        is_base_corrupted=True,
    )
    assert errs_hinekora and "NOT one of the 48 eligible" in errs_hinekora[0]

    # Uncorrupted Vaal unique rejected both in validator AND in apply_special_variant
    errs_uncorr = sv.validate_vaal_cultivation(
        "Soul Tether",
        ["You lose 5% of maximum Energy Shield per second"],
        ["13% increased Energy Shield Recovery rate"],
        is_base_corrupted=False,
    )
    assert any("already be Corrupted" in e for e in errs_uncorr)

    st_uncorrupted = im.make_soul_tether(tier="mid")
    st_var = sv.get_all_special_variants()["soul_tether_cult_es_recovery_no_degen"]
    with pytest.raises(ValueError, match="already-Corrupted Vaal Unique"):
        sv.apply_special_variant(st_uncorrupted, st_var, tier="mid")

    # After marking Corrupted, cultivation succeeds once and rejects double-cultivation
    st_corrupted = sv.mark_item_corrupted(st_uncorrupted)
    st_cultivated = sv.apply_special_variant(st_corrupted, st_var, tier="mid")
    assert st_cultivated.computed_global["soul_tether"] == 1.0
    assert st_cultivated.computed_global["inc_es_recovery_rate"] == 13.0
    assert not any("lose 5%" in ln.lower() for ln in st_cultivated.unique_lines)
    with pytest.raises(ValueError, match="already-Cultivated"):
        sv.apply_special_variant(st_cultivated, st_var, tier="mid")

    # Cross-item cultivated mod rejected
    errs_cross = sv.validate_vaal_cultivation(
        "Soul Tether",
        ["You lose 5% of maximum Energy Shield per second"],
        ["25% increased Attack Speed"],
        is_base_corrupted=True,
    )
    assert any("NOT in Soul Tether's" in e for e in errs_cross)

    # 1.0.0 Redflare Conduit protection & 1.0.0 Atziri's Acuity protections
    errs_rf = sv.validate_vaal_cultivation(
        "Redflare Conduit",
        ["Lose all Power Charges on reaching maximum Power Charges"],
        ["220% increased Evasion and Energy Shield"],
        is_base_corrupted=True,
        tier="late",
    )
    assert any("PROTECTED in PoE2 1.0" in e for e in errs_rf)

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

    assert (
        sv.validate_vaal_cultivation(
            "Atziri's Acuity",
            ["10% of Physical damage dealt by your Hits causes Blood Loss"],
            ["40% increased Magnitude of Bleeding you inflict"],
            is_base_corrupted=True,
            tier="late",
        )
        == []
    )


def test_corrupted_hinekora_no_stacking_and_exclusivity() -> None:
    catalog = sv.get_all_special_variants()
    h_mana = sv.build_corrupted_hinekoras_sight("mana_leech_2pct", tier="late", anoint_name="Celestial Concoction")
    assert h_mana.req_lv == 24
    assert h_mana.computed_global["inevitable_attack_crits"] == 1.0
    assert h_mana.computed_global["phys_mana_leech"] == 2.0
    assert "Corrupted" in h_mana.unique_lines

    # Stacking a second Hinekora mana enchant (or any other enchant) onto already-corrupted Hinekora MUST fail!
    with pytest.raises(ValueError, match="already Corrupted"):
        sv.apply_special_variant(h_mana, catalog["hinekora_mana_leech_2pct"], tier="late")
    with pytest.raises(ValueError, match="already Corrupted"):
        sv.apply_special_variant(h_mana, catalog["hinekora_life_leech_3pct"], tier="late")

    # Even if an uncorrupted item somehow already has an enchant line, reject stacking
    h_pre = im.make_hinekoras_sight(tier="late")
    h_pre.unique_lines.append("Leech 2% of Physical Attack Damage as Mana")
    with pytest.raises(ValueError, match="already has Corrupted Enchantment"):
        sv.apply_special_variant(h_pre, catalog["hinekora_mana_leech_2pct"], tier="late")

    # Exact item class enforcement (Dagger infuser/sanctify rejected on Greatsword!)
    sword = im.build_rare(
        "Weapon2",
        "Test Blade",
        "Greatsword",
        "Two_Hand_Swords",
        [
            ("Merciless", (174.0,)),
            ("Tempered", (38.0, 64.0)),
            ("Emperor's", (72.0, 168.0)),
            ("of Ruin", (54.0,)),
            ("of Ferocity", (22.0,)),
            ("of War", ()),
        ],
        tier="chase",
    )
    with pytest.raises(ValueError, match="item_class='Daggers'"):
        sv.apply_special_variant(sword, catalog["rare_dagger_infuser_26q"], tier="chase")
    with pytest.raises(ValueError, match="item_class='Daggers'"):
        sv.apply_special_variant(sword, catalog["rare_dagger_sanctified_108"], tier="chase")


def test_orb_of_sacrifice_replaces_predecessor_enumerates_losses_and_blocks_stacking() -> None:
    catalog = sv.get_all_special_variants()
    rare_gloves = _sample_chase_rare_gloves()
    assert len(rare_gloves.affixes) == 6
    assert rare_gloves.computed_global["melee_gem_lv"] == 2.0

    sac_var = catalog["rare_gloves_kopec_plus2_melee"]
    # 1. Uncorrupted Rare Gloves rejected
    with pytest.raises(ValueError, match="uncorrupted"):
        sv.apply_special_variant(rare_gloves, sac_var, tier="chase", removed_affix_name="of Calamity")

    # 2. Corrupted Rare Gloves WITHOUT predecessor '+1 Melee Skills' rejected
    corr_bare = sv.mark_item_corrupted(rare_gloves)
    with pytest.raises(ValueError, match="missing required predecessor"):
        sv.apply_special_variant(corr_bare, sac_var, tier="chase", removed_affix_name="of Calamity")

    # 3. Corrupted Rare Gloves WITH predecessor '+1 Melee Skills'
    gloves_p1 = sv.apply_special_variant(rare_gloves, catalog["rare_gloves_vaal_plus1_melee"], tier="chase")
    assert gloves_p1.computed_global["melee_gem_lv"] == 3.0

    # Must NOT silently drop last affix when caller omits removed_affix_index/name
    with pytest.raises(ValueError, match="must explicitly pass removed_affix_index or removed_affix_name"):
        sv.apply_special_variant(gloves_p1, sac_var, tier="chase")

    # Enumerate ALL 6 actual explicit-lost outcomes: predecessor '+1' is REMOVED & REPLACED by '+2' (NEVER +5!)
    outcomes = sv.enumerate_orb_of_sacrifice_outcomes(gloves_p1, sac_var, tier="chase")
    assert len(outcomes) == 6
    by_lost = dict(outcomes)
    # Losing 'of Calamity' keeps 'of Dueling' (+2) + upgraded enchant (+2) = +4 Melee (NOT +5!)
    g_lost_calamity = by_lost["of Calamity"]
    assert len(g_lost_calamity.affixes) == 5
    assert g_lost_calamity.computed_global["melee_gem_lv"] == 4.0
    assert "+1 to Level of all Melee Skills" not in g_lost_calamity.unique_lines
    assert "+2 to Level of all Melee Skills" in g_lost_calamity.unique_lines
    # Losing 'of Dueling' drops the explicit +2 Melee -> only upgraded enchant (+2) remains!
    g_lost_dueling = by_lost["of Dueling"]
    assert len(g_lost_dueling.affixes) == 5
    assert g_lost_dueling.computed_global["melee_gem_lv"] == 2.0

    # Re-applying Orb of Sacrifice to already-Sacrificed item rejected
    with pytest.raises(ValueError, match="already-Sacrificed"):
        sv.apply_special_variant(g_lost_calamity, sac_var, tier="chase", removed_affix_index=0)


def test_sanctification_and_infuser_state_incompatibilities() -> None:
    catalog = sv.get_all_special_variants()
    dagger = _sample_chase_rare_dagger()

    # Infuser scales 20Q -> 26Q (+5% MORE local phys DPS) and supports BOTH corrupted and uncorrupted outcomes!
    base_pdps = dagger.computed_local["pdps"]
    infused_uncorr = sv.apply_special_variant(
        dagger, catalog["rare_dagger_infuser_26q"], tier="chase", corrupt_outcome=False
    )
    assert infused_uncorr.quality == 26
    assert "Corrupted" not in infused_uncorr.unique_lines
    assert sv.inspect_item_special_state(infused_uncorr).is_corrupted is False
    assert infused_uncorr.computed_local["pdps"] == pytest.approx(base_pdps * (1.26 / 1.20), rel=0.01)
    # An uncorrupted infused item can still legally receive a Vaal Orb corruption afterward!
    infused_then_sock = sv.apply_special_variant(
        infused_uncorr,
        catalog["rare_dagger_vaal_extra_socket"],
        tier="chase",
        extra_augment="Perfect Iron Rune (Weapon)",
    )
    assert sv.inspect_item_special_state(infused_then_sock).is_corrupted is True
    assert len(infused_then_sock.augments) == 1

    # Corrupted Infuser outcome blocks subsequent Sanctify or re-Infuse
    infused = sv.apply_special_variant(dagger, catalog["rare_dagger_infuser_26q"], tier="chase", corrupt_outcome=True)
    assert infused.quality == 26
    assert "Corrupted" in infused.unique_lines
    assert sv.inspect_item_special_state(infused).is_corrupted is True
    with pytest.raises(ValueError, match="already-Corrupted"):
        sv.apply_special_variant(infused, catalog["rare_dagger_sanctified_108"], tier="chase")
    with pytest.raises(ValueError, match="already-Corrupted"):
        sv.apply_special_variant(infused, catalog["rare_dagger_infuser_26q"], tier="chase")

    # Sanctified item marks 'Sanctified', keeps aff.values == displayed text == finalized numeric stats, and blocks re-modding
    sanct = sv.apply_special_variant(dagger, catalog["rare_dagger_sanctified_108"], tier="chase")
    assert "Sanctified" in sanct.unique_lines
    assert sv.inspect_item_special_state(sanct).is_sanctified is True
    for aff in sanct.affixes:
        for val_num in aff.values:
            tok = str(int(val_num)) if float(val_num).is_integer() else f"{val_num:.1f}"
            assert tok in aff.text, f"Sanctified aff.values {aff.values} disagrees with displayed text {aff.text!r}"
    # Verify finalized local stats match exact parsed Sanctified affix rolls (175*1.08=189, 30*1.08=32, 51*1.08=55)
    merc = next(a for a in sanct.affixes if a.mod_name == "Merciless")
    temp = next(a for a in sanct.affixes if a.mod_name == "Tempered")
    assert merc.values == (189.0,)
    assert merc.text == "189% increased Physical Damage"
    assert temp.values == (32.0, 55.0)
    assert temp.text == "Adds 32 to 55 Physical Damage"
    with pytest.raises(ValueError, match="already Sanctified"):
        sv.apply_special_variant(sanct, catalog["rare_dagger_vaal_extra_socket"], tier="chase")
    with pytest.raises(ValueError, match="already Sanctified"):
        sv.apply_special_variant(sanct, catalog["rare_dagger_infuser_26q"], tier="chase")
    with pytest.raises(ValueError, match="Sanctified items cannot be Corrupted"):
        sv.mark_item_corrupted(sanct)


def test_standalone_cultivated_builders_preserve_all_surviving_mods_and_restrictions() -> None:
    catalog = sv.get_all_special_variants()
    for vid, v in catalog.items():
        errs = sv.validate_special_variant(v)
        assert errs == [], f"Variant {vid} failed validation: {errs}"
        if v.mechanism == "vaal_cultivation":
            item = sv.build_cultivated_unique_item(vid, tier=v.min_tier)
            # Concrete builder rolls must match catalog added_lines & kept_lines 1-to-1
            for ln in v.added_lines:
                assert ln in item.unique_lines
            for ln in v.kept_lines:
                assert ln in item.unique_lines
            im.aggregate_loadout([item], enforce_limited_augments=True)

    # 1. Soul Tether preserves Charm Slots & Charm Effect Duration
    st = sv.build_cultivated_unique_item("soul_tether_cult_es_recovery_no_degen", tier="mid")
    assert "Has 2 Charm Slots" in st.unique_lines
    assert "18% increased Charm Effect Duration" in st.unique_lines
    assert st.computed_global["soul_tether"] == 1.0
    assert st.computed_global["inc_es_recovery_rate"] == 13.0

    # 2. Powertread preserves Level 9 Power Leylines
    pt = sv.build_cultivated_unique_item("powertread_cult_crit_dmg_pc", tier="late")
    assert "Grants Skill: Level 9 Power Leylines" in pt.unique_lines
    assert pt.computed_global["max_power_charges"] == 1.0
    assert pt.computed_global["inc_crit_dmg_power_charge_recent"] == 24.0

    # 3. Atziri's Acuity preserves Herald of the Royal Queen + Vaal Pact + 10% Leech
    aa = sv.build_cultivated_unique_item("atziris_acuity_cult_pct_life", tier="mid")
    assert "Grants Skill: Level 9 Herald of the Royal Queen" in aa.unique_lines
    assert aa.computed_global["vaal_pact"] == 1.0
    assert aa.computed_global["phys_life_leech"] == 10.0

    # 4. Idle Hands preserves Level 8 Idle Hands
    ih = sv.build_cultivated_unique_item("idle_hands_cult_mana_leech", tier="mid")
    assert "Grants Skill: Level 8 Idle Hands" in ih.unique_lines
    assert ih.computed_global["phys_mana_leech"] == 5.0

    # 5. Atziri's Splendour: 6 Soul-Core-only sockets, protected Helmet line, restored 72 attr reqs, & Soul Core effect scaling
    spl_eff = sv.build_cultivated_unique_item("atziris_splendour_cult_soul_core_effect", tier="late")
    assert len(spl_eff.augments) == 6
    assert "Only Soul Cores can be Socketed in this item" in spl_eff.unique_lines
    assert "This item gains bonuses from Socketed Soul Cores as though it was also a Helmet" in spl_eff.unique_lines
    assert "Has 6 Augment Sockets (Hidden)" in spl_eff.unique_lines
    assert (spl_eff.req_str, spl_eff.req_dex, spl_eff.req_int) == (72, 72, 72)
    # 6x Soul Core of Tacati (+13% Chaos Res each) * 1.16 = floor(15.08) = 15 * 6 = 90% Chaos Res!
    assert spl_eff.computed_global["chaos_res"] == 90.0
    # Non-Soul-Core augment and >6 sockets MUST be rejected
    with pytest.raises(ValueError, match="Only Soul Cores"):
        sv.build_cultivated_unique_item(
            "atziris_splendour_cult_cost_eff", tier="late", augments=["Perfect Iron Rune (EV/ES)"]
        )
    with pytest.raises(ValueError, match="exceeding socket cap 6"):
        sv.build_cultivated_unique_item(
            "atziris_splendour_cult_cost_eff", tier="late", augments=["Soul Core of Tacati"] * 7
        )


def test_anonymized_market_evidence_quartiles_n_lt_3_indicative_and_no_secrets() -> None:
    snap = json.loads(sv.MARKET_SNAPSHOT_JSON.read_text(encoding="utf-8"))
    catalog = sv.get_all_special_variants()
    counts = sv.summarize_catalog_pricing()
    assert counts["priced_verified"] == 11
    assert counts["indicative_low_sample"] == 5
    assert counts["unpriced_what_if"] >= 20
    # Verify Glory Hateforge is priced_verified from 4 pure full-multiset listings (median 46.5 Div)
    hf_glory = catalog["hateforge_cult_glory_rage_no_rage_loss"]
    assert hf_glory.pricing.status == "priced_verified"
    assert hf_glory.pricing.verified_sample_size == 4
    assert hf_glory.pricing.price_div == pytest.approx(46.5)
    # Ensure no unsupported "equal-weight" spawn claims remain in catalog notes
    for vid, v in catalog.items():
        assert "equal-weight" not in v.notes.lower(), f"Unsupported equal-weight claim in {vid}: {v.notes!r}"

    # Audit every verified snapshot record with FULL retained/lost/added template multiset validation
    for vid, v in catalog.items():
        if v.pricing.status == "priced_verified":
            assert v.pricing.is_verified_priced is True
            assert v.pricing.verified_sample_size >= 3
            assert v.pricing.listing_count >= 3
            assert v.pricing.price_min_div is not None
            assert v.pricing.price_p25_div is not None
            assert v.pricing.price_div == pytest.approx(round(statistics.median(v.pricing.full_prices_div), 4))
            assert (
                v.pricing.price_min_div
                <= v.pricing.price_p25_div
                <= v.pricing.price_div
                <= v.pricing.price_p75_div
                <= v.pricing.price_max_div
            )  # type: ignore[operator]
            assert v.pricing.outcome_probability is None
            assert v.pricing.expected_craft_cost_floor_div is None
            assert v.pricing.roll_matching_scope == "pooled_legal_roll_range_vs_exact_sim_roll"
            assert (
                "pooled" in v.pricing.break_even_note.lower()
                or "pools qualifying listings" in v.pricing.break_even_note.lower()
            )
            rec = snap["variants"][vid]
            assert (
                sv.validate_market_evidence_record(
                    rec,
                    mechanism=v.mechanism,
                    item_name=v.item_name,
                    item_class=v.item_class,
                    base_name=v.base_name,
                    added_lines=v.added_lines,
                    kept_lines=v.kept_lines,
                    lost_lines=v.lost_lines,
                    min_sample_size=3,
                )
                == []
            )

    # n < 3 outcomes are INDICATIVE ONLY, never verified wins
    for ind_id in (
        "hinekora_max_ele_res_1pct",
        "hinekora_all_ele_res_8pct",
        "soul_tether_cult_regen_to_es_no_degen",
        "fidelio_vaal_spirit_26",
        "sorrowshroud_vaal_max_ele_res_1pct",
    ):
        v = catalog[ind_id]
        assert v.pricing.status == "indicative_low_sample"
        assert v.pricing.is_verified_priced is False
        rep = sv.compute_break_even_threshold(
            v,
            delta_dps_pct=10.0,
            delta_ehp_pct=10.0,
            baseline_div_per_1pct_upgrade=20.0,
            stage_budget_div=200.0,
        )
        assert rep.is_verified_affordable_win is False
        assert rep.verdict.startswith("indicative_low_sample_")

    # Mismatched / zero-qualifying outcomes are strictly downgraded to unpriced_what_if
    for unp_id in (
        "hateforge_cult_25as_no_rage_loss",
        "atziris_acuity_cult_pct_life",
        "powertread_cult_crit_dmg_pc",
    ):
        assert catalog[unp_id].pricing.status == "unpriced_what_if"
        assert catalog[unp_id].pricing.price_div is None

    # Stage budget filtering strictly separates verified affordable vs over-budget / indicative / unpriced
    late_aff, late_what_if = sv.get_candidates_for_build(
        "invoker_dagger", "late", max_price_div=15.0, include_unpriced=True
    )
    late_aff_ids = {v.variant_id for v in late_aff}
    late_what_if_ids = {v.variant_id for v in late_what_if}
    assert {"fidelio_vaal_power_charge", "hinekora_mana_leech_2pct", "hinekora_life_leech_3pct"}.issubset(late_aff_ids)
    assert "hinekora_max_ele_res_1pct" not in late_aff_ids  # n=2 indicative -> excluded!
    assert "hinekora_max_ele_res_1pct" in late_what_if_ids
    assert "soul_tether_cult_es_recovery_no_degen" not in late_aff_ids  # 18.0 Div > 15.0 Div Late budget!
    assert "soul_tether_cult_es_recovery_no_degen" in late_what_if_ids
    assert "atziris_step_cult_defl_moving_no_pen" not in late_aff_ids  # 45.0 Div > 15.0 Div Late budget!

    chase_aff, _ = sv.get_candidates_for_build("invoker_dagger", "chase", max_price_div=150.0, include_unpriced=True)
    chase_aff_ids = {v.variant_id for v in chase_aff}
    assert "soul_tether_cult_es_recovery_no_degen" in chase_aff_ids
    assert "atziris_step_cult_defl_moving_no_pen" in chase_aff_ids
    assert "atziris_step_cult_flat_ev_no_pen" in chase_aff_ids
    assert "the_adorned_cult_rare_jewels" in chase_aff_ids
    assert "powertread_cult_crit_dmg_pc" not in chase_aff_ids  # unpriced -> excluded even at Chase!

    # Evidence validator rejects missing overleech, seller PII keys, or fabricated median
    bad_rec = {
        "price_div": 18.0,
        "query_filters": {"name": "Soul Tether"},
        "full_prices_div": [13.0, 15.0, 18.0],
        "anonymized_listings": [
            {
                "price_div": 13.0,
                "corrupted": True,
                "explicit_mods": ["11% increased Energy Shield Recovery rate"],
                "seller": "leaked",
            },
            {"price_div": 15.0, "corrupted": True, "explicit_mods": ["12% increased Energy Shield Recovery rate"]},
            {"price_div": 18.0, "corrupted": True, "explicit_mods": ["13% increased Energy Shield Recovery rate"]},
        ],
    }
    bad_errs = sv.validate_market_evidence_record(
        bad_rec,
        required_present_substrings=("excess life recovery from leech is applied to energy shield",),
    )
    assert any("forbidden secret/seller" in e for e in bad_errs)
    assert any("!= median" in e for e in bad_errs)
    assert any("missing required present mod" in e for e in bad_errs)


def test_full_multiset_rejects_mismatched_hateforge_step_powertread_acuity() -> None:
    catalog = sv.get_all_special_variants()

    # 1. Hateforge: 699 Div 2-mod cultivation losing random-charge for +8 Glory Rage MUST be rejected!
    hf = catalog["hateforge_cult_25as_no_rage_loss"]
    hf_2mod_listing = {
        "price_div": 699.0,
        "corrupted": True,
        "enchant_mods": [],
        "mutated_mods": [
            "25% increased Attack Speed",
            "+8 maximum Rage if you've used a Skill that Requires Glory in the past 20 seconds",
        ],
        "explicit_mods": [
            "350% increased Armour",
            "Gain 5 Rage on Hit",
            "+4 to Maximum Rage",
        ],
    }
    assert (
        sv.verify_listing_template_multiset(
            hf_2mod_listing,
            mechanism=hf.mechanism,
            item_name=hf.item_name,
            item_class=hf.item_class,
            base_name=hf.base_name,
            added_lines=hf.added_lines,
            kept_lines=hf.kept_lines,
            lost_lines=hf.lost_lines,
        )
        != []
    )
    # Hateforge: Vaal-divined Gain 7 Rage on Hit (outside legal 3-6 range) MUST also be rejected!
    hf_7rage_listing = {
        "price_div": 90.0,
        "corrupted": True,
        "enchant_mods": [],
        "mutated_mods": ["25% increased Attack Speed"],
        "explicit_mods": [
            "350% increased Armour",
            "Gain 7 Rage on Hit",
            "Gain a random Charge on reaching Maximum Rage, no more than once every 4 seconds",
            "+4 to Maximum Rage",
        ],
    }
    assert (
        sv.verify_listing_template_multiset(
            hf_7rage_listing,
            mechanism=hf.mechanism,
            item_name=hf.item_name,
            item_class=hf.item_class,
            base_name=hf.base_name,
            added_lines=hf.added_lines,
            kept_lines=hf.kept_lines,
            lost_lines=hf.lost_lines,
        )
        != []
    )

    # 2. Atziri's Step: 2-mod cultivation also replacing (80-120)% EV with +(50-150) EV MUST be rejected!
    step = catalog["atziris_step_cult_defl_moving_no_pen"]
    step_2mod_listing = {
        "price_div": 28.0,
        "corrupted": True,
        "enchant_mods": [],
        "mutated_mods": [
            "20% increased Deflection Rating while moving",
            "+110 to Evasion Rating",
        ],
        "explicit_mods": [
            "30% increased Movement Speed",
            "Gain Deflection Rating equal to 50% of Evasion Rating",
            "+85 to maximum Life",
            "Cannot be Light Stunned by Deflected Hits",
        ],
    }
    assert (
        sv.verify_listing_template_multiset(
            step_2mod_listing,
            mechanism=step.mechanism,
            item_name=step.item_name,
            item_class=step.item_class,
            base_name=step.base_name,
            added_lines=step.added_lines,
            kept_lines=step.kept_lines,
            lost_lines=step.lost_lines,
        )
        != []
    )

    # 3. Powertread: listing retaining +(10-20) Intelligence (lost EV/ES instead) MUST be rejected!
    pt = catalog["powertread_cult_crit_dmg_pc"]
    pt_kept_int = {
        "price_div": 50.0,
        "corrupted": True,
        "enchant_mods": [],
        "mutated_mods": ["24% increased Critical Damage Bonus if you've consumed a Power Charge Recently"],
        "explicit_mods": [
            "18% increased Movement Speed",
            "+15 to Intelligence",
            "+1 to Maximum Power Charges",
            "20% chance when you spawn a Remnant for it to be a Power Charge Remnant instead",
        ],
    }
    assert (
        sv.verify_listing_template_multiset(
            pt_kept_int,
            mechanism=pt.mechanism,
            item_name=pt.item_name,
            item_class=pt.item_class,
            base_name=pt.base_name,
            added_lines=pt.added_lines,
            kept_lines=pt.kept_lines,
            lost_lines=pt.lost_lines,
        )
        != []
    )

    # 4. Atziri's Acuity: 2-mod cultivation also replacing +(100-150) Life with Bleed Magnitude MUST be rejected!
    aa = catalog["atziris_acuity_cult_pct_life"]
    aa_2mod = {
        "price_div": 0.222,
        "corrupted": True,
        "enchant_mods": [],
        "mutated_mods": [
            "8% increased maximum Life",
            "36% increased Magnitude of Bleeding you inflict",
        ],
        "explicit_mods": [
            "180% increased Armour",
            "Leech 10% of Physical Attack Damage as Life",
            "Vaal Pact",
        ],
    }
    assert (
        sv.verify_listing_template_multiset(
            aa_2mod,
            mechanism=aa.mechanism,
            item_name=aa.item_name,
            item_class=aa.item_class,
            base_name=aa.base_name,
            added_lines=aa.added_lines,
            kept_lines=aa.kept_lines,
            lost_lines=aa.lost_lines,
        )
        != []
    )


def test_reconciled_socket_caps_and_augment_slot_type_enforcement() -> None:
    from sebbuild_poe2.core import validators as val

    # Conflicting BASE_MAX_SOCKETS_BY_CLASS must be removed
    assert not hasattr(sv, "BASE_MAX_SOCKETS_BY_CLASS")

    # Priority-1 reconciled socket caps: never double-add +1 past GGPK socketLimit!
    assert val.get_augment_socket_caps("Body Armours") == (2, 3, 4)
    assert val.get_augment_socket_caps("Two Hand Swords") == (2, 3, 4)
    assert val.get_augment_socket_caps("Daggers") == (1, 2, 3)
    assert val.get_augment_socket_caps("One Hand Swords") == (1, 2, 3)
    assert val.get_augment_socket_caps("Amulets") == (0, 0, 0)
    assert val.get_augment_socket_caps("Body Armours", explicit_socket_override=6) == (6, 6, 6)

    # Weapon-only Jiquani's Soul Core of Severing MUST be rejected on Helmet-bonus Atziri's Splendour!
    with pytest.raises(ValueError, match="slot_type='weapon'"):
        sv.build_cultivated_unique_item(
            "atziris_splendour_cult_cost_eff",
            tier="late",
            augments=["Jiquani's Soul Core of Severing"],
        )

    # Armour-only Soul Core of Tacati MUST be rejected on a Dagger (both finalize_item & Vaal +1 extra_augment)!
    dagger = _sample_chase_rare_dagger()
    with pytest.raises(ValueError, match="slot_type='armour'"):
        im.build_rare(
            "Weapon1",
            "Bad Dagger",
            "Honed Dagger",
            "Daggers",
            [("Merciless", (175.0,))],
            augments=["Soul Core of Tacati"],
        )
    with pytest.raises(ValueError, match="slot_type='armour'"):
        sv.apply_special_variant(
            dagger,
            sv.get_all_special_variants()["rare_dagger_vaal_extra_socket"],
            tier="chase",
            extra_augment="Soul Core of Tacati",
        )
    # And never double-add +1 past hard socketLimit=3 on a 3-socket Exceptional Dagger!
    dagger_3sock = im.build_rare(
        "Weapon1",
        "Max Socket Dagger",
        "Honed Dagger",
        "Daggers",
        [("Merciless", (175.0,))],
        augments=["Perfect Iron Rune (Weapon)", "Greater Iron Rune (Weapon)", "Iron Rune (Weapon)"],
    )
    with pytest.raises(ValueError, match="hard socket cap"):
        sv.apply_special_variant(
            dagger_3sock,
            sv.get_all_special_variants()["rare_dagger_vaal_extra_socket"],
            tier="chase",
            extra_augment="Greater Glacial Rune (Weapon)",
        )


def test_attribute_typed_armour_enchant_pools_and_fail_closed_ambiguity() -> None:
    # Ambiguous armour class without base_name/attr_tag MUST fail closed
    assert sv.get_ordinary_enchant_templates_for_class("Helmets") == []
    assert sv.get_ordinary_enchant_templates_for_class("Body Armours") == []
    assert sv.validate_ordinary_corruption("Helmets", "20% increased Armour") != []

    # STR-only '20% increased Armour' MUST be REJECTED on DEX/INT Fidelio (Shaded Mask)!
    assert sv.validate_ordinary_corruption("Helmets", "20% increased Armour", base_name="Shaded Mask") != []
    assert (
        sv.validate_ordinary_corruption("Helmets", "20% increased Evasion and Energy Shield", base_name="Shaded Mask")
        == []
    )
    # Meanwhile STR-only '20% increased Armour' IS legal on STR Blood Price (Fierce Greathelm)
    assert sv.validate_ordinary_corruption("Helmets", "20% increased Armour", base_name="Fierce Greathelm") == []

    # Tri-attribute Sacrificial Regalia (STR_DEX_INT) has 8 shared enchants and rejects single/dual local defence mods
    regalia_pool = sv.get_ordinary_enchant_templates_for_class("Body Armours", base_name="Sacrificial Regalia")
    assert len(regalia_pool) == 8
    assert (
        sv.validate_ordinary_corruption("Body Armours", "20% increased Armour", base_name="Sacrificial Regalia") != []
    )
    assert (
        sv.validate_ordinary_corruption(
            "Body Armours", "+1% to all Maximum Elemental Resistances", base_name="Sacrificial Regalia"
        )
        == []
    )


def test_simulator_support_audit_finalized_item_and_no_pseudo_key_false_positives() -> None:
    catalog = sv.get_all_special_variants()

    # 1. Atziri's Splendour MUST audit retained 50% mana-to-life conversion + Helmet Soul Core line from finalized item!
    spl_var = catalog["atziris_splendour_cult_cost_eff"]
    stat_deltas_only_support = {"cost_efficiency", "fire_res", "cold_res", "light_res", "corrupted_gem_lv"}
    aud_spl = sv.audit_variant_sim_support(spl_var, stat_deltas_only_support)
    assert aud_spl.audited_from_finalized_item is True
    assert aud_spl.is_fully_supported is False
    assert "corrupted_gem_mana_to_life_pct" in aud_spl.retained_effects
    assert "soul_core_also_helmet" in aud_spl.retained_effects
    assert "corrupted_gem_mana_to_life_pct" in aud_spl.unsupported_effects
    assert "soul_core_also_helmet" in aud_spl.unsupported_effects

    # 2. Pseudo-keys (like 'es_degen_removed') MUST NOT produce a false-positive audit!
    st_var = catalog["soul_tether_cult_es_recovery_no_degen"]
    aud_st_pseudo = sv.audit_variant_sim_support(st_var, {"inc_es_recovery_rate", "soul_tether", "es_degen_removed"})
    assert aud_st_pseudo.is_fully_supported is False
    assert "es_degen_pct_per_sec" in aud_st_pseudo.removed_effects
    assert "es_degen_pct_per_sec" in aud_st_pseudo.unsupported_effects
    assert "es_degen_removed" not in aud_st_pseudo.supported_effects

    # 3. Full Invoker sim support passes Hinekora's Sight while keeping unmodeled Zerphi/Hateforge/Splendour out of ranking
    invoker_supported = {
        "phys_mana_leech",
        "phys_life_leech",
        "all_gem_lv",
        "max_fire_res",
        "max_cold_res",
        "max_light_res",
        "flat_acc",
        "global_flat_ev",
        "str",
        "dex",
        "int",
        "cannot_be_blinded",
        "inevitable_attack_crits",
    }
    supported, unsupported = sv.filter_supported_candidates(
        [
            catalog["hinekora_mana_leech_2pct"],
            catalog["zerphis_serape_cult_boss_soul_eater"],
            catalog["hateforge_cult_glory_rage_no_rage_loss"],
            catalog["atziris_splendour_cult_cost_eff"],
        ],
        invoker_supported,
    )
    assert [v.variant_id for v in supported] == ["hinekora_mana_leech_2pct"]
    unsup_map = {a.variant_id: a.unsupported_effects for a in unsupported}
    assert "boss_soul_eater" in unsup_map["zerphis_serape_cult_boss_soul_eater"]
    assert "glory_max_rage" in unsup_map["hateforge_cult_glory_rage_no_rage_loss"]
    assert "corrupted_gem_mana_to_life_pct" in unsup_map["atziris_splendour_cult_cost_eff"]


def test_break_even_separates_absolute_cap_from_marginal_credit_and_sacrifice_template_vs_applied() -> None:
    catalog = sv.get_all_special_variants()
    h_mana = catalog["hinekora_mana_leech_2pct"]  # verified median = 3.0 Div

    # 1. Not already owning same unique: zero credit! Passing baseline_credit_div > 0 raises ValueError.
    with pytest.raises(ValueError, match="already_owns_same_unique=False"):
        sv.compute_break_even_threshold(
            h_mana,
            delta_dps_pct=2.0,
            delta_ehp_pct=0.0,
            baseline_div_per_1pct_upgrade=1.0,
            stage_budget_div=5.0,
            already_owns_same_unique=False,
            baseline_credit_div=1.5,
        )
    # Without credit: 3.0 Div > 2.0 Div marginal break-even -> overpriced (even though 3.0 <= 5.0 absolute cap)
    rep_no_credit = sv.compute_break_even_threshold(
        h_mana,
        delta_dps_pct=2.0,
        delta_ehp_pct=0.0,
        baseline_div_per_1pct_upgrade=1.0,
        stage_budget_div=5.0,
        already_owns_same_unique=False,
    )
    assert rep_no_credit.baseline_credit_div == 0.0
    assert rep_no_credit.effective_net_cost_div == 3.0
    assert rep_no_credit.passes_absolute_cap is True
    assert rep_no_credit.passes_marginal_break_even is False
    assert rep_no_credit.is_verified_affordable_win is False

    # 2. Already owning same unique with explicit 1.5 Div resale credit: net cost 1.5 <= 2.0 marginal AND 3.0 <= 5.0 cap -> WIN!
    rep_with_credit = sv.compute_break_even_threshold(
        h_mana,
        delta_dps_pct=2.0,
        delta_ehp_pct=0.0,
        baseline_div_per_1pct_upgrade=1.0,
        stage_budget_div=5.0,
        already_owns_same_unique=True,
        baseline_credit_div=1.5,
    )
    assert rep_with_credit.baseline_credit_div == 1.5
    assert rep_with_credit.effective_net_cost_div == 1.5
    assert rep_with_credit.passes_absolute_cap is True
    assert rep_with_credit.passes_marginal_break_even is True
    assert rep_with_credit.is_verified_affordable_win is True

    # 3. Absolute purchase cap STILL enforced independently even when credit covers marginal break-even!
    rep_over_cap = sv.compute_break_even_threshold(
        h_mana,
        delta_dps_pct=2.0,
        delta_ehp_pct=0.0,
        baseline_div_per_1pct_upgrade=1.0,
        stage_budget_div=2.5,  # sticker price 3.0 > 2.5 absolute cap!
        already_owns_same_unique=True,
        baseline_credit_div=1.5,
    )
    assert rep_over_cap.passes_marginal_break_even is True
    assert rep_over_cap.passes_absolute_cap is False
    assert rep_over_cap.is_verified_affordable_win is False

    # 4. Distinguish Sacrifice template validity from applied actual loss
    sac_var = catalog["rare_gloves_kopec_plus2_melee"]
    assert sv.validate_special_variant(sac_var, require_applied_loss=False) == []
    applied_errs = sv.validate_special_variant(sac_var, require_applied_loss=True)
    assert any("concrete lost_lines explicit" in e for e in applied_errs)
