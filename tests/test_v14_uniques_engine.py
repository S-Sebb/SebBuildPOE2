"""Tests for v14 wave-3 uniques_engine fixes and locked cross-worker contracts."""

from __future__ import annotations

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import specs
from sebbuild_poe2.unified import uniques_engine as ue


def _stage(name: str) -> specs.StageSpec:
    for st in specs.DEFAULT_STAGES:
        if st.name.lower() == name.lower() or st.tier.lower() == name.lower():
            return st
    raise KeyError(name)


def test_modeled_bespoke_uniques_exact_33_and_fail_closed() -> None:
    assert len(ue.MODELED_BESPOKE_UNIQUES) == 34
    expected = frozenset(
        {
            "Morior Invictus",
            "Atziri's Splendour",
            "Darkness Enthroned",
            "Ingenuity",
            "Kalandra's Touch",
            "Loreweave",
            "Mageblood",
            "Ventor's Gamble",
            "Hinekora's Sight",
            "Headhunter",
            "Soul Tether",
            "Ryslatha's Coil",
            "Temporalis",
            "Widowhail",
            "Hand of Wisdom and Action",
            "Ghostwrithe",
            "Kaom's Heart",
            "Original Sin",
            "Cloak of Flame",
            "Blood Price",
            "The Brass Dome",
            "Pillar of the Caged God",
            "Maligaro's Virtuosity",
            "Ming's Heart",
            "Abyssus",
            "Yoke of Suffering",
            "Xoph's Blood",
            "Atziri's Disdain",
            "Lightning Coil",
            "Cloak of Defiance",
            "Skin of the Loyal",
            "The Everlasting Gaze",
            "Oro's Sacrifice",
            "Constricting Command",
        }
    )
    assert ue.MODELED_BESPOKE_UNIQUES == expected

    for removed in (
        "Doryani's Prototype",
        "Svalinn",
        "Grand Spectrum",
        "Aurseize",
        "Makoto",
        "Kaom's Roots",
    ):
        assert removed not in ue.MODELED_BESPOKE_UNIQUES

    # Wave 18: unmodeled-downside uniques (Doryani's Prototype, Svalinn, The Bringer of Rain, Thief's Torment)
    # stay strictly fail-closed alongside Grand Spectrum / Aurseize / Makoto / Olroth's Resolve / Gloamgown / Arvil's Wheel.
    for still_blocked in (
        "Grand Spectrum",
        "Aurseize",
        "Makoto",
        "Olroth's Resolve",
        "Gloamgown",
        "Arvil's Wheel",
        "Doryani's Prototype",
        "Svalinn",
        "The Bringer of Rain",
        "Thief's Torment",
    ):
        assert ue.is_unique_modeled_and_safe(still_blocked) is False

    for primitive_modeled in ("Kaom's Roots", "Crown of Eyes", "The Coming Calamity"):
        assert ue.is_unique_modeled_and_safe(primitive_modeled) is True


def test_morior_invictus_no_fabricated_rarity_mod() -> None:
    entry = ue.load_uniques_catalog()["Morior Invictus"]
    real_pool = set(entry["random_mod_pool"])
    assert len(real_pool) == 10
    assert not hasattr(ue, "_MORIOR_RARITY_MOD")

    for stage_name in ("Late", "Chase"):
        variants = ue.synthesize_unique_variants(
            "Morior Invictus",
            "BodyArmour1",
            _stage(stage_name),
            {"fire_res": 1.0, "cold_res": 1.0, "light_res": 1.0, "spirit": 2.0},
            constraint_shadows={"item_rarity": 100.0},
        )
        assert len(variants) >= 1
        for item, _price, meta in variants:
            assert "item_rarity_per_socket" not in item.computed_global
            for line in item.unique_lines:
                assert "rarity of items found" not in line.lower()
            for tmpl in meta["chosen_mod_templates"]:
                assert tmpl in real_pool


def test_atziris_splendour_base_zero_reqs_and_canonical_keys() -> None:
    late_vars = ue.synthesize_unique_variants(
        "Atziri's Splendour",
        "BodyArmour1",
        _stage("Late"),
        {"attack_speed": 5.0},
    )
    assert late_vars
    base_item, _price, base_meta = next(
        (it, p, m) for it, p, m in late_vars if m["variant_id"] == "atziris_splendour_base_6s"
    )
    assert base_item.req_str == 0
    assert base_item.req_dex == 0
    assert base_item.req_int == 0
    assert base_item.computed_global.get("no_attr_requirements") == 1.0
    assert base_meta["atziris_splendour_target"] == "Gloves"

    for item, _p, _m in late_vars:
        assert "cost_efficiency_pct" not in item.computed_global
        assert "socketed_soul_core_effect_pct" not in item.computed_global
        assert "atziris_splendour_target_idx" not in item.computed_global

    cult_ce = next(it for it, _p, m in late_vars if m["variant_id"] == "atziris_splendour_cult_cost_eff")
    assert cult_ce.computed_global.get("cost_efficiency") == 16.0

    cult_sc = next(it for it, _p, m in late_vars if m["variant_id"] == "atziris_splendour_cult_soul_core_effect")
    assert cult_sc.computed_global.get("soul_core_effect_pct") == 16.0

    # Gloves / Helmet / Boots are all fairly selected depending on weights.
    assert ue._pick_atziri_target({"move_speed": 5.0}) == "Boots"
    assert ue._pick_atziri_target({"attack_speed": 5.0}) == "Gloves"
    assert ue._pick_atziri_target({"crit_chance_inc": 5.0, "spirit": 5.0}) == "Helmet"


def test_darkness_enthroned_and_ingenuity_lines() -> None:
    de_vars = ue.synthesize_unique_variants("Darkness Enthroned", "Belt1", _stage("Late"), {})
    assert len(de_vars) == 1
    de_item = de_vars[0][0]
    assert de_item.computed_global.get("augment_also_body") == 1.0

    ing_vars = ue.synthesize_unique_variants("Ingenuity", "Belt1", _stage("Late"), {})
    assert len(ing_vars) == 1
    ing_item = ing_vars[0][0]
    assert ing_item.computed_global.get("instant_flask_recovery_pct") == 20.0
    assert ing_item.computed_global.get("ingenuity_ring_eff_pct") == 26.0
    assert any("charm charges" in ln.lower() for ln in ing_item.unique_lines)


def test_resolve_roll_ranges_polarity_and_reversed() -> None:
    # Forward buffs: higher roll_pos -> higher magnitude
    txt_ld, vals_ld = ue.resolve_roll_ranges("(10—20)% less Damage taken", 1.0)
    assert vals_ld == [20.0]
    assert txt_ld == "20% less Damage taken"

    txt_attr, vals_attr = ue.resolve_roll_ranges("(15—30)% reduced Attribute Requirements", 1.0)
    assert vals_attr == [30.0]
    assert txt_attr == "30% reduced Attribute Requirements"

    txt_cost, vals_cost = ue.resolve_roll_ranges("(10—20)% reduced Mana Cost", 1.0)
    assert vals_cost == [20.0]
    assert txt_cost == "20% reduced Mana Cost"

    # Downsides: higher roll_pos -> lower magnitude
    txt_ms, vals_ms = ue.resolve_roll_ranges("(10—20)% reduced Movement Speed", 1.0)
    assert vals_ms == [10.0]
    assert txt_ms == "10% reduced Movement Speed"

    txt_life, vals_life = ue.resolve_roll_ranges("(15—25)% reduced maximum Life", 1.0)
    assert vals_life == [15.0]
    assert txt_life == "15% reduced maximum Life"

    txt_dt, vals_dt = ue.resolve_roll_ranges("(10—20)% increased Damage taken", 1.0)
    assert vals_dt == [10.0]
    assert txt_dt == "10% increased Damage taken"

    txt_blk, vals_blk = ue.resolve_roll_ranges("take (0—20)% of damage from Blocked Hits", 1.0)
    assert vals_blk == [0.0]
    assert txt_blk == "take 0% of damage from Blocked Hits"

    txt_ail, vals_ail = ue.resolve_roll_ranges("(30—50)% reduced Duration of Ignite, Shock and Chill", 1.0)
    assert vals_ail == [30.0]
    assert txt_ail == "30% reduced Duration of Ignite, Shock and Chill"

    # Reversed range (hi—lo)
    txt_rev, vals_rev = ue.resolve_roll_ranges("(60—40)% increased Armour", 1.0)
    assert vals_rev == [60.0]
    assert txt_rev == "60% increased Armour"
    txt_rev0, vals_rev0 = ue.resolve_roll_ranges("(60—40)% increased Armour", 0.0)
    assert vals_rev0 == [40.0]
    assert txt_rev0 == "40% increased Armour"


def test_score_line_with_optimizer_probe_keys() -> None:
    assert ue._score_line("+100 to maximum Life", False, True, {"life": 1.0}) > 0.0
    assert ue._score_line("10% increased Attack Speed", False, True, {"attack_speed": 1.0}) > 0.0
    assert ue._score_line("+15% to all Elemental Resistances", False, True, {"all_ele_res": 1.0}) > 0.0
    assert ue._score_line("+3 to Level of all Melee Skills", False, True, {"dps": 1.0}) > 0.0


def test_slot_matches_rejects_two_hand_weapons_in_offhand() -> None:
    for cls in ue._TWO_HAND_WEAPON_CLASSES:
        assert ue._slot_matches("Weapon1", cls, "Offhand1", set(ue._TWO_HAND_WEAPON_CLASSES)) is False
        assert ue._slot_matches("Weapon1", cls, "Offhand2", set(ue._TWO_HAND_WEAPON_CLASSES)) is False

    for cls in ue._ONE_HAND_WEAPON_CLASSES:
        assert ue._slot_matches("Weapon1", cls, "Offhand1", {cls}) is True


def test_estimate_build_unique_cost_div_forwards_policy_flags() -> None:
    mid = _stage("Mid")
    item_vaal = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Unique",
        name="Morior Invictus",
        base_name="Grand Regalia",
        ilvl=80,
        quality=20,
        computed_global={
            "_unique_price_div": 1.0,
            "_unique_has_vaal_extra_socket": 1.0,
            "_unique_combo_synergy_count": 3.0,
        },
    )
    item_cult = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Unique",
        name="Atziri's Splendour",
        base_name="Sacrificial Regalia",
        ilvl=80,
        quality=20,
        computed_global={
            "_unique_price_div": 1.0,
            "_unique_is_cultivated": 1.0,
        },
    )
    _, errs_vaal = ue.estimate_build_unique_cost_div({"BodyArmour1": item_vaal}, mid)
    assert any("Vaal +1 extra socket" in e for e in errs_vaal)
    assert any("3-mod combo" in e for e in errs_vaal)

    _, errs_cult = ue.estimate_build_unique_cost_div({"BodyArmour1": item_cult}, mid)
    assert any("Cultivated variant" in e for e in errs_cult)


def test_normalize_tier_variant_canonical_and_legacy_aliases() -> None:
    canon = ue._normalize_tier_variant(
        {
            "variant_id": "v1",
            "min_tier": "late",
            "price_div": 5.0,
            "roll_position_cap": 0.7,
            "description": "Canonical variant",
        }
    )
    assert canon == {
        "variant_id": "v1",
        "min_tier": "late",
        "price_div": 5.0,
        "roll_position_cap": 0.7,
        "description": "Canonical variant",
    }

    legacy = ue._normalize_tier_variant(
        {
            "variant_id": "v2",
            "min_tier": "chase",
            "approx_price_div": None,
            "est_price_div": 12.5,
            "roll_cap": 0.8,
            "roll_note": "Legacy note",
        }
    )
    assert legacy == {
        "variant_id": "v2",
        "min_tier": "chase",
        "price_div": 12.5,
        "roll_position_cap": 0.8,
        "description": "Legacy note",
    }
