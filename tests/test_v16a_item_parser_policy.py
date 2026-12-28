"""Wave 16a tests for core item parser expansion, safe non-combat classification, bonded lines & roll policy."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp


def _sample_line(raw: str) -> str:
    s = re.sub(r"<[^>]+>", "", str(raw))
    s = re.sub(r"\((\d+(?:\.\d+)?)\s*[-–—]\s*(\d+(?:\.\d+)?)\)", r"\1", s)
    return s.strip()


def test_armour_classes_include_targes_and_crest_shields() -> None:
    assert "Targes" in im.ARMOUR_CLASSES
    assert "Crest Shields" in im.ARMOUR_CLASSES

    targe_base = im.BaseItemDef(
        "Hardwood Targe Test",
        "Targes",
        10,
        base_armour=50.0,
        base_evasion=40.0,
        base_block=25.0,
    )
    crest_base = im.BaseItemDef(
        "Jingling Crest Test",
        "Crest Shields",
        10,
        base_armour=60.0,
        base_es=20.0,
        base_block=25.0,
    )
    orig_t = im.BASES.get(targe_base.base_name)
    orig_c = im.BASES.get(crest_base.base_name)
    try:
        im.BASES[targe_base.base_name] = targe_base
        im.BASES[crest_base.base_name] = crest_base

        it_t = im.finalize_item(
            im.LiteralItem(
                slot="Offhand1",
                rarity="Unique",
                name="Test Targe",
                base_name=targe_base.base_name,
                ilvl=10,
                quality=20,
                unique_lines=["100% increased Armour and Evasion"],
            )
        )
        assert it_t.computed_local["armour"] == pytest.approx(120.0)
        assert it_t.computed_local["evasion"] == pytest.approx(96.0)

        it_c = im.finalize_item(
            im.LiteralItem(
                slot="Offhand1",
                rarity="Unique",
                name="Test Crest",
                base_name=crest_base.base_name,
                ilvl=10,
                quality=20,
                unique_lines=["100% increased Armour and Energy Shield", "Grants Skill: Raise Shield"],
            )
        )
        assert it_c.computed_local["armour"] == pytest.approx(144.0)
        assert it_c.computed_local["es"] == pytest.approx(48.0)
    finally:
        if orig_t is None:
            im.BASES.pop(targe_base.base_name, None)
        else:
            im.BASES[targe_base.base_name] = orig_t
        if orig_c is None:
            im.BASES.pop(crest_base.base_name, None)
        else:
            im.BASES[crest_base.base_name] = orig_c


def test_grip_of_winter_emits_canonical_glob_cold_only() -> None:
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    im.parse_mod_line("Adds 5 to 11 Cold damage to Attacks", False, True, loc, glob)
    assert glob["glob_cold_min"] == pytest.approx(5.0)
    assert glob["glob_cold_max"] == pytest.approx(11.0)
    assert "flat_cold_min" not in glob
    assert "flat_cold_max" not in glob

    im.parse_mod_line("45% increased Freeze Buildup", False, True, loc, glob)
    im.parse_mod_line("25% increased Magnitude of Chill you inflict", False, True, loc, glob)
    assert glob["freeze_buildup_inc"] == pytest.approx(45.0)
    assert glob["chill_mag_inc"] == pytest.approx(25.0)


def test_parser_polarity_and_key_reuse() -> None:
    def _parse(line: str, is_w: bool = False, is_a: bool = False) -> tuple[dict[str, float], dict[str, float]]:
        loc: dict[str, float] = {}
        glob: dict[str, float] = {}
        im.parse_mod_line(line, is_w, is_a, loc, glob)
        return loc, glob

    _, g = _parse("25% more Spell Damage")
    assert g["more_spell_dmg_pct"] == pytest.approx(25.0)
    _, g = _parse("15% less Spell Damage")
    assert g["more_spell_dmg_pct"] == pytest.approx(-15.0)

    _, g = _parse("12% reduced maximum Mana")
    assert g["inc_mana"] == pytest.approx(-12.0)
    _, g = _parse("10% reduced Skill Speed")
    assert g["inc_skill_speed"] == pytest.approx(-10.0)
    _, g = _parse("20% reduced Damage")
    assert g["inc_generic_dmg"] == pytest.approx(-20.0)
    _, g = _parse("15% reduced Mana Cost Efficiency")
    assert g["mana_cost_efficiency"] == pytest.approx(-15.0)
    _, g = _parse("20% increased Global Armour, Evasion and Energy Shield")
    assert g["inc_armour"] == pytest.approx(20.0)
    assert g["inc_evasion"] == pytest.approx(20.0)
    assert g["inc_es"] == pytest.approx(20.0)
    _, g = _parse("10% reduced Global Armour, Evasion and Energy Shield")
    assert g["inc_armour"] == pytest.approx(-10.0)
    assert g["inc_evasion"] == pytest.approx(-10.0)
    assert g["inc_es"] == pytest.approx(-10.0)

    loc, _ = _parse("20% reduced Attribute Requirements", is_a=True)
    assert loc["attr_req_inc_pct"] == pytest.approx(-20.0)

    _, g = _parse("18% increased Life and Mana Recovery from Flasks")
    assert g["flask_life_rec_inc"] == pytest.approx(18.0)
    assert g["flask_mana_rec_inc"] == pytest.approx(18.0)

    _, g = _parse("+120 to Stun Threshold")
    assert g["stun_threshold_flat"] == pytest.approx(120.0)
    _, g = _parse("10 to 20 Physical Thorns damage")
    assert g["thorns_phys_min"] == pytest.approx(10.0)
    assert g["thorns_phys_max"] == pytest.approx(20.0)
    _, g = _parse("15% increased Quantity of Gold Dropped by Slain Enemies")
    assert g["gold_quantity_inc"] == pytest.approx(15.0)
    _, g = _parse("-10 Physical Damage taken from Attack Hits")
    assert g["flat_phys_taken_from_attacks"] == pytest.approx(10.0)
    _, g = _parse("Cannot be Ignited")
    assert g["cannot_be_ignited"] == pytest.approx(1.0)
    _, g = _parse("Flammability cannot be inflicted on you")
    assert g["flammability_immune"] == pytest.approx(1.0)
    _, g = _parse("Cannot be Light Stunned")
    assert g["cannot_be_light_stunned"] == pytest.approx(1.0)
    _, g = _parse("Your speed is unaffected by Slows")
    assert g["unaffected_by_slows"] == pytest.approx(1.0)
    _, g = _parse("+5% to maximum Block chance")
    assert g["max_block_pct"] == pytest.approx(5.0)
    _, g = _parse("+15% of Armour also applies to Chaos Damage")
    assert g["armour_to_chaos"] == pytest.approx(15.0)
    _, g = _parse("12% of Evasion Rating also grants Chaos Damage reduction")
    assert g["ev_to_chaos_dr"] == pytest.approx(12.0)


def test_is_safe_non_combat_line() -> None:
    safe_lines = [
        "20% reduced Light Radius",
        "15% increased Light Radius",
        "18% increased Quantity of Gold Dropped by Slain Enemies",
        "5% increased Experience gain",
        "Surprise enemies in your Presence when you break Stealth",
        "Corrupting will always result in change",
        "Grants Skill: Raise Shield",
        "Grants Skill: Parry",
        "Grants Skill: Spear Throw",
        "Grants Skill: Chaos Bolt",
        "Corrupted",
    ]
    for ln in safe_lines:
        assert im.is_safe_non_combat_line(ln), f"Expected safe non-combat: {ln!r}"

    unsafe_lines = [
        "Lose 1% of maximum Life on Kill",
        "20% reduced Damage",
        "Cannot be Ignited",
        "+50 to maximum Life",
        "25% chance to be inflicted with Bleeding when Hit",
        "Grants Skill: Level 14 Impurity",
        "50% of Physical Damage taken as Fire Damage",
        "",
    ]
    for ln in unsafe_lines:
        assert not im.is_safe_non_combat_line(ln), f"Expected NOT safe non-combat: {ln!r}"


def test_corrupted_implicits_and_bonded_lines_flow() -> None:
    # Verify default fields are backward compatible
    aff = im.ValidatedAffix("Rings", "Test", "P", 1, (), (), "+10 to maximum Life")
    assert aff.is_desecrated is False
    assert aff.is_essence is False

    it = im.finalize_item(
        im.LiteralItem(
            slot="Ring1",
            rarity="Rare",
            name="Corrupted Ring",
            base_name="Ring",
            ilvl=75,
            quality=0,
            is_corrupted=True,
            is_sanctified=False,
            corrupted_implicit_lines=("+8% to Chaos Resistance",),
        )
    )
    assert it.computed_global["chaos_res"] == pytest.approx(8.0)

    agg = im.aggregate_loadout([it], enforce_limited_augments=False)
    assert agg.global_stats["chaos_res"] == pytest.approx(8.0)

    # Bonded augment test with fake augment entry
    aug_key = "__v16a_test_bonded_idol__"
    im.AUGMENTS[aug_key] = im.AugmentDef(
        name="__v16a_test_bonded_idol__",
        slot_type="armour",
        text="+10 to maximum Life",
        effects={"flat_life": 10.0},
        bonded_lines=("+25 to maximum Mana",),
    )
    try:
        helmet_off = im.finalize_item(
            im.LiteralItem(
                slot="Helm1",
                rarity="Rare",
                name="Test Helm",
                base_name="Imperial Greathelm",
                ilvl=80,
                quality=0,
                augments=[aug_key],
            ),
            can_use_bonded=False,
        )
        assert helmet_off.computed_global["flat_life"] == pytest.approx(10.0)
        assert "flat_mana" not in helmet_off.computed_global

        agg_off = im.aggregate_loadout([helmet_off], enforce_limited_augments=False, can_use_bonded=False)
        assert "flat_mana" not in agg_off.global_stats

        # Enabling can_use_bonded at aggregate_loadout activates bonded line
        agg_on = im.aggregate_loadout([helmet_off], enforce_limited_augments=False, can_use_bonded=True)
        assert agg_on.global_stats["flat_mana"] == pytest.approx(25.0)

        # Enabling can_use_bonded at BOTH finalize_item and aggregate_loadout must NOT double-count
        helmet_on = im.finalize_item(
            im.LiteralItem(
                slot="Helm1",
                rarity="Rare",
                name="Test Helm",
                base_name="Imperial Greathelm",
                ilvl=80,
                quality=0,
                augments=[aug_key],
            ),
            can_use_bonded=True,
        )
        assert helmet_on.computed_global["flat_mana"] == pytest.approx(25.0)
        agg_both = im.aggregate_loadout([helmet_on], enforce_limited_augments=False, can_use_bonded=True)
        assert agg_both.global_stats["flat_mana"] == pytest.approx(25.0)
    finally:
        im.AUGMENTS.pop(aug_key, None)


def test_roll_policy_special_mod_validators() -> None:
    # 1. Desecrated affix policy
    p_norm = im.ValidatedAffix("Rings", "P1", "P", 70, ("f1",), (1.0,), "x")
    p_des1 = im.ValidatedAffix("Rings", "D1", "P", 70, ("f2",), (1.0,), "x", is_desecrated=True)
    p_des2 = im.ValidatedAffix("Rings", "D2", "P", 70, ("f3",), (1.0,), "x", is_desecrated=True)
    assert rp.validate_desecrated_affix_policy("late", [p_norm, p_des1]) == []
    assert rp.validate_desecrated_affix_policy("early", [p_des1])
    assert rp.validate_desecrated_affix_policy("campaign", [p_des1])
    assert rp.validate_desecrated_affix_policy("late", [p_des1, p_des2])
    assert rp.validate_desecrated_affix_policy("chase", [p_norm, p_norm, p_norm, p_des1])

    # 2. Essence policy
    assert rp.validate_essence_policy("campaign", "Lesser")
    assert rp.validate_essence_policy("early", "Lesser") == []
    assert rp.validate_essence_policy("early", "Regular")
    assert rp.validate_essence_policy("mid", "Regular") == []
    assert rp.validate_essence_policy("mid", "Greater")
    assert rp.validate_essence_policy("late", "Greater") == []
    assert rp.validate_essence_policy("late", "Perfect")
    assert rp.validate_essence_policy("chase", "Perfect") == []
    assert rp.validate_essence_policy("chase", "Corrupted") == []

    # 3. Corruption policy (Classes/Item.lua:1913)
    assert rp.validate_corruption_policy("late", "Body Armours", True, False, ("+1% to max Fire Res",)) == []
    assert rp.validate_corruption_policy("late", "Body Armours", True, True)
    assert rp.validate_corruption_policy("late", "Flask", True, False)
    assert rp.validate_corruption_policy("late", "Charm", True, False)
    assert rp.validate_corruption_policy("late", "Transcendent Limb", True, False)
    assert rp.validate_corruption_policy("campaign", "Body Armours", True, False)
    assert rp.validate_corruption_policy("late", "Body Armours", False, False, ("+1% to max Fire Res",))

    # 4. Flask & Charm policy (Classes/Item.lua:1985)
    s_norm = im.ValidatedAffix("Rings", "S1", "S", 10, ("sf1",), (1.0,), "x")
    assert rp.validate_flask_charm_policy("late", "Life Flasks", [p_norm, s_norm], quality=20) == []
    assert rp.validate_flask_charm_policy("late", "Life Flasks", [p_norm, p_norm], quality=20)
    assert rp.validate_flask_charm_policy("late", "Charms", [p_norm, s_norm], quality=0) == []
    assert rp.validate_flask_charm_policy("late", "Charms", [p_norm], quality=10)


def test_non_jewel_mods_json_parse_rate_above_95_pct() -> None:
    mods_dir = Path("data/poe2db_1.0/mods_json")
    nj_tot = 0
    nj_ok = 0
    for p in sorted(mods_dir.glob("*.json")):
        if any(k in p.name for k in ("Ruby", "Sapphire", "Emerald", "Diamond")):
            continue
        is_w = any(
            k in p.name
            for k in (
                "Sword",
                "Axe",
                "Mace",
                "Dagger",
                "Claw",
                "Bow",
                "Crossbow",
                "Spear",
                "Quarterstaff",
                "Flail",
                "Wand",
                "Staves",
                "Sceptre",
                "Talisman",
            )
        )
        is_a = any(k in p.name for k in ("Body_Armour", "Helmet", "Gloves", "Boots", "Shield", "Buckler", "Foci"))
        for entry in json.loads(p.read_text(encoding="utf-8")):
            raw_html = entry.get("str", "")
            lines = [_sample_line(x) for x in re.split(r"<br\s*/?>", raw_html, flags=re.IGNORECASE) if _sample_line(x)]
            if not lines:
                continue
            nj_tot += 1
            ok = True
            for ln in lines:
                try:
                    im.parse_mod_line(ln, is_w, is_a, {}, {})
                except ValueError:
                    ok = False
                    break
            if ok:
                nj_ok += 1
    pct = nj_ok * 100.0 / max(1, nj_tot)
    assert pct >= 95.0, f"Non-jewel mods_json parse rate {pct:.2f}% ({nj_ok}/{nj_tot}) < 95%"
