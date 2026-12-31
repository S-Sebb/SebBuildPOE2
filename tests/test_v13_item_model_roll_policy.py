"""Focused tests for v13 core/item_model.py and core/roll_policy.py upgrades."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp


def _parse(line: str, *, is_weapon: bool = False, is_armour: bool = False) -> tuple[dict[str, float], dict[str, float]]:
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    im.parse_mod_line(line, is_weapon, is_armour, loc, glob)
    return loc, glob


# ---------------------------------------------------------------------------
# 1. New parse_mod_line patterns
# ---------------------------------------------------------------------------


def test_parse_signed_and_dual_resistances() -> None:
    _, g1 = _parse("-15% to Fire Resistance")
    assert g1["fire_res"] == -15.0

    _, g2 = _parse("-10% to all Elemental Resistances")
    assert g2 == {"fire_res": -10.0, "cold_res": -10.0, "light_res": -10.0}

    _, g3 = _parse("-2% to all Maximum Elemental Resistances")
    assert g3 == {"max_fire_res": -2.0, "max_cold_res": -2.0, "max_light_res": -2.0}

    _, g4 = _parse("+18% to Fire and Lightning Resistances")
    assert g4 == {"fire_res": 18.0, "light_res": 18.0}


def test_parse_signed_dual_and_pct_attributes() -> None:
    _, g1 = _parse("+15 to Strength and Dexterity")
    assert g1 == {"str": 15.0, "dex": 15.0}

    _, g2 = _parse("-20 to Intelligence")
    assert g2 == {"int": -20.0}

    _, g3 = _parse("12% increased Strength")
    assert g3 == {"pct_str": 12.0}

    _, g4 = _parse("8% reduced Dexterity")
    assert g4 == {"pct_dex": -8.0}


def test_parse_extra_damage_speeds_recovery_degen_and_conversion() -> None:
    _, g_ext = _parse("Gain 25% of Physical Damage as Extra Fire Damage")
    assert g_ext["extra_phys_fire"] == 25.0

    _, g_ext_el = _parse("Gain 12% of Damage as Extra Chaos Damage")
    assert g_ext_el["extra_chaos"] == 12.0

    _, g_ms = _parse("10% reduced Movement Speed")
    assert g_ms["inc_ms"] == -10.0

    loc_w, g_w = _parse("15% reduced Attack Speed", is_weapon=True)
    assert loc_w["local_as_inc"] == -15.0
    assert loc_w["aps_pct"] == -15.0
    assert g_w == {}

    _, g_as = _parse("10% reduced Attack Speed", is_weapon=False)
    assert g_as["inc_as"] == -10.0

    _, g_cs = _parse("20% increased Cast Speed")
    assert g_cs["cast_speed"] == 20.0

    _, g_cdr = _parse("15% reduced Cooldown Recovery Rate")
    assert g_cdr["cdr_inc"] == -15.0

    _, g_dur = _parse("25% increased Skill Effect Duration")
    assert g_dur["skill_dur_inc"] == 25.0

    _, g_degen = _parse("Lose 5% of maximum Life per second")
    assert g_degen["self_life_degen_pct"] == 5.0

    _, g_lrr = _parse("20% reduced Life Recovery Rate")
    assert g_lrr["life_recovery_rate_inc"] == -20.0

    _, g_esr = _parse("30% increased Energy Shield Recharge Rate")
    assert g_esr["es_recharge_rate_inc"] == 30.0

    _, g_conv = _parse("25% of Maximum Life Converted to Energy Shield")
    assert g_conv["life_to_es_conv_pct"] == 25.0

    _, g_ptc = _parse("15% of Physical Damage from Hits taken as Cold Damage")
    assert g_ptc["phys_taken_as_cold"] == 15.0

    _, g_lok = _parse("Gain 40 Life per Enemy Killed")
    assert g_lok["life_on_kill"] == 40.0

    _, g_mok = _parse("Gain 15 Mana per enemy killed")
    assert g_mok["mana_on_kill"] == 15.0


def test_parse_spirit_rarity_and_flask_lines() -> None:
    _, g_ns = _parse("You have no Spirit")
    assert g_ns["no_spirit"] == 1.0

    _, g_sp = _parse("15% reduced Spirit")
    assert g_sp["spirit_pct"] == -15.0

    _, g_sre = _parse("20% increased Spirit Reservation Efficiency")
    assert g_sre["spirit_res_eff"] == 20.0

    _, g_rar_pos = _parse("18% increased Rarity of Items found")
    assert g_rar_pos["item_rarity"] == 18.0

    _, g_rar_neg = _parse("20% reduced Rarity of Items found")
    assert g_rar_neg["item_rarity"] == -20.0

    _, g_rar_sock = _parse("10% increased Rarity of Items found per Socket filled")
    assert g_rar_sock["item_rarity_per_socket"] == 10.0

    _, g_rar_sc = _parse("10% increased Rarity of Items found per Socketed Rune or Soul Core")
    assert g_rar_sc["item_rarity_per_socket"] == 10.0

    _, g_fl = _parse("25% increased Flask Life Recovery rate")
    assert g_fl["flask_life_rec_rate_inc"] == 25.0

    _, g_fc = _parse("Life Flasks gain 0.4 charges per Second")
    assert g_fc["life_flask_charges_per_s"] == pytest.approx(0.4)


# ---------------------------------------------------------------------------
# 2. Silent-skip regression tests
# ---------------------------------------------------------------------------


def test_silent_skip_regressions_and_exact_metadata() -> None:
    # Wave 16a now parses Flammability Magnitude cleanly; PoE2 1.0.1 Pale Sovereign parser parses Stun Buildup cleanly
    _, g_flam = _parse("35% increased Flammability Magnitude")
    assert g_flam["flammability_mag_inc"] == pytest.approx(35.0)
    _, g_stun = _parse("35% increased Stun Buildup")
    assert g_stun["stun_buildup_inc"] == pytest.approx(35.0)

    for line in (
        "50% reduced additional Life Loss from Corrupted Blood",
        "Corrupted Blood cannot be inflicted on you",
        "99% increased Completely Bogus Stat",
    ):
        with pytest.raises(ValueError, match="Unrecognized affix line"):
            _parse(line)

    # Exact standalone metadata lines remain safely ignored
    for meta in ("Corrupted", "Mirrored", "Sanctified", "Unmodifiable"):
        loc, glob = _parse(meta)
        assert loc == {}
        assert glob == {}


# ---------------------------------------------------------------------------
# 3. finalize_item: attr_req_inc_pct, Morior per-socket, Darkness Enthroned, dynamic augments
# ---------------------------------------------------------------------------


def test_finalize_item_attr_req_inc_and_morior_per_socket() -> None:
    base = im.BASES["Abyssal Cuirass"]
    item = im.build_unique(
        slot="BodyArmour1",
        name="Test Heavy Chest",
        base_name="Abyssal Cuirass",
        ilvl=75,
        unique_lines=[
            "25% increased Attribute Requirements",
            "10% increased Rarity of Items found per Socket filled",
        ],
        augments=["Greater Body Rune", "Soul Core of Tacati"],
    )
    assert item.req_str == int(base.req_str * 1.25)
    assert item.computed_global["item_rarity"] == pytest.approx(20.0)


def test_finalize_item_darkness_enthroned_scales_body_augments() -> None:
    belt = im.build_unique(
        slot="Belt1",
        name="Darkness Enthroned",
        base_name="Long Belt",
        ilvl=62,
        unique_lines=[
            "Has 2 Augment Sockets (Hidden)",
            "This item gains bonuses from Socketed Items as though it was a Body Armour",
            "80% increased effect of Socketed Augments",
        ],
        augments=["Greater Body Rune", "Perfect Desert Rune"],
    )
    assert belt.computed_global["flat_life"] == pytest.approx(135.0)
    assert belt.computed_global["fire_res"] == pytest.approx(39.0)


def test_load_all_augments_data_resolves_custom_json(tmp_path: Path) -> None:
    aug_file = tmp_path / "augments_1.0.json"
    aug_file.write_text(
        json.dumps(
            {
                "Rabbit Idol": {
                    "name": "Rabbit Idol",
                    "slot_type": "body",
                    "text": "12% increased Rarity of Items found",
                }
            }
        ),
        encoding="utf-8",
    )
    data = im.load_all_augments_data(aug_file)
    assert "Rabbit Idol" in data
    assert data["Rabbit Idol"].effects["item_rarity"] == pytest.approx(12.0)


# ---------------------------------------------------------------------------
# 4. roll_policy: Item Rarity floors & unique variant policy
# ---------------------------------------------------------------------------


def test_stage_min_item_rarity_floors() -> None:
    assert rp.stage_min_item_rarity("campaign") == 0.0
    assert rp.stage_min_item_rarity("act3") == 0.0
    assert rp.stage_min_item_rarity("early") == 0.0
    assert rp.stage_min_item_rarity("mid") == 0.0
    assert rp.stage_min_item_rarity("late") == 30.0
    assert rp.stage_min_item_rarity("chase") == 100.0


def test_unique_roll_cap_for_tier_by_sensitivity() -> None:
    assert rp.unique_roll_cap_for_tier("early", "normal") == pytest.approx(0.55)
    assert rp.unique_roll_cap_for_tier("late", "normal") == pytest.approx(0.70)
    assert rp.unique_roll_cap_for_tier("early", "high_roll_dependent") == pytest.approx(0.45)
    assert rp.unique_roll_cap_for_tier("late", "high_roll_dependent") == pytest.approx(0.60)
    assert rp.unique_roll_cap_for_tier("early", "high_combo_and_socket_dependent") == pytest.approx(0.40)
    assert rp.unique_roll_cap_for_tier("mid", "high_combo_and_socket_dependent") == pytest.approx(0.50)
    assert rp.unique_roll_cap_for_tier("chase", "high_combo_and_socket_dependent") == pytest.approx(0.80)


def test_validate_unique_variant_policy_morior_invictus_and_cultivated() -> None:
    # 4-socket mid-roll Morior Invictus (2 synergy mods, 8 div) is legal in Late
    assert (
        rp.validate_unique_variant_policy(
            "late",
            name="Morior Invictus",
            price_div=8.0,
            sensitivity="high_combo_and_socket_dependent",
            has_vaal_extra_socket=False,
            combo_synergy_count=2,
            roll_positions=(0.50, 0.55),
        )
        == []
    )

    # 5-socket Vaal +1 socket Morior Invictus is rejected in Late, legal in Chase
    late_errs = rp.validate_unique_variant_policy(
        "late",
        name="Morior Invictus",
        price_div=12.0,
        sensitivity="high_combo_and_socket_dependent",
        has_vaal_extra_socket=True,
        combo_synergy_count=3,
        roll_positions=(0.75,),
    )
    assert any("Vaal +1" in e for e in late_errs)
    assert any("3-mod combo" in e for e in late_errs)
    assert any("0.60" in e for e in late_errs)

    assert (
        rp.validate_unique_variant_policy(
            "chase",
            name="Morior Invictus",
            price_div=120.0,
            sensitivity="high_combo_and_socket_dependent",
            has_vaal_extra_socket=True,
            combo_synergy_count=3,
            roll_positions=(0.75,),
        )
        == []
    )

    # Unpriced Cultivated variant is blocked in Late, allowed in Chase
    cult_late = rp.validate_unique_variant_policy(
        "late",
        name="Atziri's Splendour",
        price_div=None,
        sensitivity="high_combo_and_socket_dependent",
        is_cultivated=True,
    )
    assert any("unpriced Cultivated" in e for e in cult_late)
    assert (
        rp.validate_unique_variant_policy(
            "chase",
            name="Atziri's Splendour",
            price_div=None,
            sensitivity="high_combo_and_socket_dependent",
            is_cultivated=True,
        )
        == []
    )
