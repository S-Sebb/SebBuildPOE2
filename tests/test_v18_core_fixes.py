"""Wave 18 core fixes regression tests across item_model, roll_policy, jewel_engine, and gear_attributes."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from sebbuild_poe2.core import gear_attributes as ga
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import roll_policy as rp


@dataclass(frozen=True)
class _FakeAffix:
    gen: str | None
    is_desecrated: bool = False


def _parse(line: str, *, is_w: bool = False, is_a: bool = False) -> tuple[dict[str, float], dict[str, float]]:
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    im.parse_mod_line(line, is_w, is_a, loc, glob)
    return loc, glob


# ---------------------------------------------------------------------------
# 1. item_model.py
# ---------------------------------------------------------------------------


def test_pm_re_174_attr_req_is_global_and_applies_with_str_req() -> None:
    loc, glob = _parse("20% reduced Attribute Requirements", is_a=True)
    assert "attr_req_inc_pct" not in loc
    assert glob["attr_req_inc_pct"] == pytest.approx(-20.0)

    base = im.BASES["Abyssal Cuirass"]
    reduced = im.build_unique(
        slot="BodyArmour1",
        name="Test Reduced Req Chest",
        base_name="Abyssal Cuirass",
        ilvl=75,
        unique_lines=["20% reduced Attribute Requirements"],
    )
    assert reduced.req_str == int(base.req_str * 0.80)

    str_scaled = im.build_unique(
        slot="BodyArmour1",
        name="Test STR Req Chest",
        base_name="Abyssal Cuirass",
        ilvl=75,
        unique_lines=["25% increased Strength Requirement"],
    )
    assert str_scaled.req_str == int(base.req_str * 1.25)


@pytest.mark.parametrize(
    ("line", "expected_glob_key", "expected_val"),
    [
        ("15% Increased Mana Recovery Rate", "mana_recovery_rate_inc", 15.0),
        ("12% Reduced Mana Recovery Rate", "mana_recovery_rate_inc", -12.0),
        ("20% Increased amount of Mana Leeched", "inc_mana_leeched", 20.0),
        ("10% Increased Flask Charges used", "flask_charges_used_red", -10.0),
        ("10% Reduced Flask Charges used", "flask_charges_used_red", 10.0),
        ("15% Increased Effect of Socketed Runes", "socketed_rune_effect_pct", 15.0),
        ("25% Increased Charm Effect Duration", "charm_duration_inc", 25.0),
        ("30% Increased Flask Life Recovery rate", "flask_life_rec_inc", 30.0),
        ("30% Increased Flask Mana Recovery rate", "flask_mana_rec_inc", 30.0),
        ("20% Increased Amount Recovered", "flask_amount_recovered_inc", 20.0),
        ("15% Increased Recovery rate", "flask_recovery_rate_inc", 15.0),
        ("25% Increased Charges per use", "flask_charges_used_red", -25.0),
        ("40% Increased Maximum Charges", "flask_max_charges_inc", 40.0),
        ("35% Increased Charge recovery", "flask_charges_gained_inc", 35.0),
        ("18% Increased Duration", "flask_duration_inc", 18.0),
        ("22% Increased Life Regeneration rate", "inc_life_regen_rate", 22.0),
        ("24% Increased Elemental Damage with Attacks", "inc_ele_attack_dmg", 24.0),
        ("16% Increased Projectile Damage", "proj_dmg_inc", 16.0),
        ("14% Increased Crossbow Reload Speed", "crossbow_reload_speed_inc", 14.0),
        ("12% Increased Skill Speed", "inc_skill_speed", 12.0),
        ("10% Increased Attack Speed", "inc_as", 10.0),
        ("13% Increased Chaos Resistance", "chaos_res", 13.0),
        ("19% Increased maximum Energy Shield", "inc_es", 19.0),
        ("11% Increased maximum Life", "inc_life", 11.0),
        ("17% Increased maximum Mana", "inc_mana", 17.0),
        ("20% Increased Armour", "inc_armour", 20.0),
        ("20% Increased Evasion Rating", "inc_evasion", 20.0),
        ("15% Increased Block chance", "inc_block", 15.0),
        ("25% Increased Accuracy Rating", "acc_inc", 25.0),
    ],
)
def test_ignorecase_handlers_preserve_increased_polarity(
    line: str,
    expected_glob_key: str,
    expected_val: float,
) -> None:
    _, glob = _parse(line, is_a=False)
    assert glob[expected_glob_key] == pytest.approx(expected_val)


def test_ignorecase_hybrid_defences_preserve_polarity() -> None:
    loc, _ = _parse("30% Increased Armour and Evasion Rating", is_a=True)
    assert loc["ar_pct"] == pytest.approx(30.0)
    assert loc["ev_pct"] == pytest.approx(30.0)

    loc2, _ = _parse("25% Increased Armour and Energy Shield", is_a=True)
    assert loc2["ar_pct"] == pytest.approx(25.0)
    assert loc2["es_pct"] == pytest.approx(25.0)

    loc3, _ = _parse("20% Reduced Evasion Rating and Energy Shield", is_a=True)
    assert loc3["ev_pct"] == pytest.approx(-20.0)
    assert loc3["es_pct"] == pytest.approx(-20.0)


def test_pm_re_253_205_280_294_canonical_keys() -> None:
    _, g_spell = _parse("35% increased Spell Critical Hit Chance")
    assert g_spell["spell_crit_chance_inc"] == pytest.approx(35.0)
    assert "inc_crit" not in g_spell

    _, g_glob = _parse("35% reduced Critical Hit Chance")
    assert g_glob["inc_crit"] == pytest.approx(-35.0)
    assert "spell_crit_chance_inc" not in g_glob

    _, g_crit_taken = _parse("Hits against you have 20% reduced Critical Damage Bonus")
    assert g_crit_taken["reduced_crit_dmg_taken"] == pytest.approx(20.0)
    assert "crit_dmg_taken_red_pct" not in g_crit_taken

    _, g_chaos = _parse("15% increased Chaos Resistance")
    assert g_chaos["chaos_res"] == pytest.approx(15.0)
    assert "chaos_res_pct" not in g_chaos

    _, g_mana_atk = _parse("Gain 4 Mana per Enemy Hit with Attacks")
    assert g_mana_atk["attack_mana_on_hit"] == pytest.approx(4.0)
    assert "mana_on_hit" not in g_mana_atk

    _, g_mana_any = _parse("Gain 3 Mana per Enemy Hit")
    assert g_mana_any["mana_on_hit"] == pytest.approx(3.0)


def test_shield_classes_block_and_augment_compatibility() -> None:
    aug_shield = "__v18_test_shield_rune__"
    aug_targe = "__v18_test_targe_rune__"
    aug_crest = "__v18_test_crest_rune__"
    im.AUGMENTS[aug_shield] = im.AugmentDef(aug_shield, "shield", "+10 to Life", {"flat_life": 10.0})
    im.AUGMENTS[aug_targe] = im.AugmentDef(aug_targe, "targe", "+10 to Life", {"flat_life": 10.0})
    im.AUGMENTS[aug_crest] = im.AugmentDef(aug_crest, "crest shield", "+10 to Life", {"flat_life": 10.0})
    tmp_bases = {
        "__V18TestTarge__": im.BaseItemDef("__V18TestTarge__", "Targes", 50, 40, 40, 0, 100.0, 100.0, 0.0, 24.0, 0.0),
        "__V18TestCrest__": im.BaseItemDef(
            "__V18TestCrest__", "Crest Shields", 50, 40, 0, 40, 100.0, 0.0, 50.0, 27.0, 0.0
        ),
        "__V18TestBuckler__": im.BaseItemDef(
            "__V18TestBuckler__", "Bucklers", 50, 0, 70, 0, 0.0, 150.0, 0.0, 22.0, 0.0
        ),
    }
    im.BASES.update(tmp_bases)
    try:
        for bname, exp_blk in (
            ("__V18TestTarge__", 24.0),
            ("__V18TestCrest__", 27.0),
            ("__V18TestBuckler__", 22.0),
        ):
            base = im.BASES[bname]
            im.validate_augment_slot_compatibility(aug_shield, base.item_class, base_item=base)
            item = im.finalize_item(
                im.LiteralItem(slot="Offhand1", rarity="Rare", name=bname, base_name=bname, ilvl=50, quality=0)
            )
            agg = im.aggregate_loadout([item], enforce_limited_augments=False)
            assert agg.shield_block == pytest.approx(exp_blk)

        im.validate_augment_slot_compatibility(aug_targe, "Targes", base_item=im.BASES["__V18TestTarge__"])
        im.validate_augment_slot_compatibility(aug_crest, "Crest Shields", base_item=im.BASES["__V18TestCrest__"])
    finally:
        for bname in tmp_bases:
            im.BASES.pop(bname, None)
        im.AUGMENTS.pop(aug_shield, None)
        im.AUGMENTS.pop(aug_targe, None)
        im.AUGMENTS.pop(aug_crest, None)


def test_corrupted_implicit_lines_guard_in_finalize_item() -> None:
    uncorrupted = im.finalize_item(
        im.LiteralItem(
            slot="Ring1",
            rarity="Rare",
            name="Uncorrupted Ring",
            base_name="Ring",
            ilvl=75,
            quality=0,
            is_corrupted=False,
            corrupted_implicit_lines=("+10% to Chaos Resistance",),
        )
    )
    assert "chaos_res" not in uncorrupted.computed_global

    corrupted = im.finalize_item(
        im.LiteralItem(
            slot="Ring1",
            rarity="Rare",
            name="Corrupted Ring",
            base_name="Ring",
            ilvl=75,
            quality=0,
            is_corrupted=True,
            corrupted_implicit_lines=("+10% to Chaos Resistance",),
        )
    )
    assert corrupted.computed_global["chaos_res"] == pytest.approx(10.0)


def test_bonded_op_semantics_and_aggregate_fallback() -> None:
    aug_key = "__v18_test_bonded_ops__"
    im.AUGMENTS[aug_key] = im.AugmentDef(
        name=aug_key,
        slot_type="armour",
        text="+10 to maximum Life",
        effects={"flat_life": 10.0},
        bonded_lines=(
            "+20 to maximum Mana",
            "Cannot be Ignited",
            "50% increased Armour",
        ),
    )
    try:
        # Direct finalize_item with 50% increased augment effect + can_use_bonded=True
        base = im.BASES["Imperial Greathelm"]
        helm_on = im.finalize_item(
            im.LiteralItem(
                slot="Helm1",
                rarity="Rare",
                name="Bonded Helm",
                base_name="Imperial Greathelm",
                ilvl=80,
                quality=0,
                unique_lines=["50% increased effect of Socketed Augments"],
                augments=[aug_key],
            ),
            can_use_bonded=True,
        )
        # op=0 scaled by 1.5x
        assert helm_on.computed_global["flat_mana"] == pytest.approx(30.0)
        # op=1 flag NOT scaled by 1.5x
        assert helm_on.computed_global["cannot_be_ignited"] == pytest.approx(1.0)
        # local bonded armour% scaled by 1.5x -> +75% local armour
        expected_ar = round(base.base_armour * 1.75, 1)
        assert helm_on.computed_local["armour"] == pytest.approx(expected_ar)

        # Fallback path in aggregate_loadout (finalized without bonded, aggregated with bonded)
        helm_off = im.finalize_item(
            im.LiteralItem(
                slot="Helm1",
                rarity="Rare",
                name="Bonded Helm",
                base_name="Imperial Greathelm",
                ilvl=80,
                quality=0,
                unique_lines=["50% increased effect of Socketed Augments"],
                augments=[aug_key],
            ),
            can_use_bonded=False,
        )
        orig_ar = helm_off.computed_local["armour"]
        agg = im.aggregate_loadout([helm_off], enforce_limited_augments=False, can_use_bonded=True)
        assert agg.global_stats["flat_mana"] == pytest.approx(30.0)
        assert agg.global_stats["cannot_be_ignited"] == pytest.approx(1.0)
        assert agg.gear_local_armour == pytest.approx(expected_ar)
        # Original item was NOT mutated
        assert helm_off.computed_local["armour"] == pytest.approx(orig_ar)
        assert "flat_mana" not in helm_off.computed_global
    finally:
        im.AUGMENTS.pop(aug_key, None)


# ---------------------------------------------------------------------------
# 2. roll_policy.py
# ---------------------------------------------------------------------------


def test_special_affix_indices_bounds_and_max_two_cap() -> None:
    lines = ["+100 to Life", "+100 to Mana", "+40% to Fire Resistance", "+40% to Cold Resistance"]
    # Negative index
    errs_neg = rp.validate_rare_item_policy(
        "late",
        slot="BodyArmour",
        item_name="T",
        explicit_lines=lines,
        affix_tiers=[2, 2, 2, 2],
        special_affix_indices={-1},
    )
    assert any("out of bounds" in e for e in errs_neg)

    # Out of bounds index
    errs_oob = rp.validate_rare_item_policy(
        "late",
        slot="BodyArmour",
        item_name="T",
        explicit_lines=lines,
        affix_tiers=[2, 2, 2, 2],
        special_affix_indices={4},
    )
    assert any("out of bounds" in e for e in errs_oob)

    # > 2 special indices rejected AND fails closed on T1 density
    errs_many = rp.validate_rare_item_policy(
        "late",
        slot="BodyArmour",
        item_name="T",
        explicit_lines=lines,
        affix_tiers=[1, 1, 1, 2],
        special_affix_indices={0, 1, 2},
    )
    assert any("exceeds max 2" in e for e in errs_many)
    assert any("T1" in e for e in errs_many)


def test_normalized_gen_and_strict_int_quality_and_case_insensitive_class() -> None:
    assert rp.validate_desecrated_affix_policy("late", [_FakeAffix("prefix", True), _FakeAffix("suffix")]) == []
    assert rp.validate_desecrated_affix_policy("late", [_FakeAffix("p", True), _FakeAffix("s")]) == []
    bad_gen_des = rp.validate_desecrated_affix_policy("late", [_FakeAffix("P", True), _FakeAffix("unknown")])
    assert any("unrecognized/missing gen" in e for e in bad_gen_des)

    assert rp.validate_corruption_policy("late", "life flasks", True, False)
    assert rp.validate_corruption_policy("late", "CHARMS", True, False)

    assert (
        rp.validate_flask_charm_policy("late", "life flasks", [_FakeAffix("prefix"), _FakeAffix("s")], quality=20) == []
    )
    bad_gen_fc = rp.validate_flask_charm_policy("late", "Life Flasks", [_FakeAffix(None)], quality=0)
    assert any("unrecognized/missing gen" in e for e in bad_gen_fc)
    assert any("integer" in e for e in rp.validate_flask_charm_policy("late", "Life Flasks", [], quality=True))  # type: ignore[arg-type]
    assert any("integer" in e for e in rp.validate_flask_charm_policy("late", "Life Flasks", [], quality=10.5))  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 3. jewel_engine.py
# ---------------------------------------------------------------------------


def test_load_normal_jewel_mod_pool_filters_radius_and_unspawnable(tmp_path: Path) -> None:
    fixture = tmp_path / "special_mods.json"
    fixture.write_text(
        json.dumps(
            {
                "jewel_mods": [
                    {"id": "ValidMod", "weight_key": ["emerald", "jewel"], "weight_val": [100, 0]},
                    {"id": "RadiusFlagMod", "is_radius_jewel": True, "weight_key": ["jewel"], "weight_val": [100]},
                    {"id": "RadiusKeyMod", "weight_key": ["radius_jewel", "jewel"], "weight_val": [100, 0]},
                    {"id": "ZeroWeightMod", "weight_key": ["jewel"], "weight_val": [0, 0]},
                    {"id": "UnspawnableFlagMod", "spawnable": False, "weight_key": ["jewel"], "weight_val": [100]},
                ]
            }
        ),
        encoding="utf-8",
    )
    default_pool = je.load_normal_jewel_mod_pool(fixture)
    assert [m["id"] for m in default_pool] == ["ValidMod"]

    with_radius = je.load_normal_jewel_mod_pool(fixture, include_radius=True)
    assert {m["id"] for m in with_radius} == {"ValidMod", "RadiusFlagMod", "RadiusKeyMod"}

    with_all = je.load_normal_jewel_mod_pool(fixture, include_radius=True, include_unspawnable=True)
    assert len(with_all) == 5

    # Defensive copy prevents cache poisoning
    default_pool[0]["id"] = "MUTATED"
    assert je.load_normal_jewel_mod_pool(fixture)[0]["id"] == "ValidMod"


def test_load_abyss_desecrated_jewel_pools_categories_filtering_and_cache(tmp_path: Path) -> None:
    fixture = tmp_path / "special_mods_abyss.json"
    fixture.write_text(
        json.dumps(
            {
                "desecrated_jewel_mods": [
                    {"id": "UniqueWatcherVeiled1", "weight_key": ["watcher_abyss", "default"], "weight_val": [1, 0]},
                    {"id": "NormalAbyssMod1", "category": "normal_abyss_jewel", "weight_val": [10]},
                    {"id": "RadiusAbyssMod1", "category": "radius_abyss_jewel", "weight_val": [10]},
                    {"id": "DeadHeartMod", "category": "heart_unique_jewel", "weight_val": [0, 0]},
                ]
            }
        ),
        encoding="utf-8",
    )
    pools = je.load_abyss_desecrated_jewel_pools(fixture)
    assert set(pools.keys()) == {"watcher_abyss", "normal_abyss_jewel", "radius_abyss_jewel"}

    pools_all = je.load_abyss_desecrated_jewel_pools(fixture, include_unspawnable=True)
    assert "heart_unique_jewel" in pools_all

    # Defensive deep copy prevents cache poisoning
    pools["watcher_abyss"][0]["id"] = "MUTATED"
    assert je.load_abyss_desecrated_jewel_pools(fixture)["watcher_abyss"][0]["id"] == "UniqueWatcherVeiled1"

    # Overwriting file with new size/mtime evicts superseded cache entry
    resolved = fixture.resolve()
    old_keys = [k for k in je._ABYSS_DESECRATED_JEWEL_POOL_CACHE if k[0] == resolved]
    assert len(old_keys) == 1
    fixture.write_text(
        json.dumps(
            {
                "desecrated_jewel_mods": [
                    {"id": "UniqueWatcherVeiled2", "weight_key": ["watcher_abyss", "default"], "weight_val": [1, 0]},
                ]
            }
        ),
        encoding="utf-8",
    )
    os.utime(fixture, ns=(os.stat(fixture).st_atime_ns, os.stat(fixture).st_mtime_ns + 1_000_000))
    pools_reloaded = je.load_abyss_desecrated_jewel_pools(fixture)
    assert pools_reloaded["watcher_abyss"][0]["id"] == "UniqueWatcherVeiled2"
    new_keys = [k for k in je._ABYSS_DESECRATED_JEWEL_POOL_CACHE if k[0] == resolved]
    assert len(new_keys) == 1
    assert new_keys != old_keys


def test_jewel_affix_limits_unique_and_unknown_rarity() -> None:
    assert je.jewel_affix_limits("Ruby", rarity="Unique") == (0, 0, 0)
    with pytest.raises(ValueError, match="Unknown jewel rarity"):
        je.jewel_affix_limits("Ruby", rarity="Mythic")


# ---------------------------------------------------------------------------
# 4. gear_attributes.py
# ---------------------------------------------------------------------------


def test_gear_attributes_enriched_amulet_pob2_safe_fallback() -> None:
    assert ga.resolve_attribute_amulet_base("enriched_bloodstone") == "Bloodstone Amulet"
    assert ga.resolve_attribute_amulet_base("Enriched Bloodstone Amulet") == "Bloodstone Amulet"
    assert ga.resolve_attribute_amulet_base("enriched_crimson") == "Crimson Amulet"
    assert ga.resolve_attribute_amulet_base("Enriched Crimson Amulet") == "Crimson Amulet"
