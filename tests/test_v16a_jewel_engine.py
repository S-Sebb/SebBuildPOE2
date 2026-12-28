"""Tests for Wave 16a jewel_engine additions: special mod loaders and affix-limit validators."""

from __future__ import annotations

import json
from pathlib import Path

from sebbuild_poe2.core import jewel_engine as je


def test_loaders_gracefully_return_empty_when_missing(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.json"
    assert je.load_normal_jewel_mod_pool(missing) == ()
    assert je.load_abyss_desecrated_jewel_pools(missing) == {}


def test_loaders_gracefully_return_empty_on_invalid_json_or_missing_keys(tmp_path: Path) -> None:
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    assert je.load_normal_jewel_mod_pool(bad_json) == ()
    assert je.load_abyss_desecrated_jewel_pools(bad_json) == {}

    empty_obj = tmp_path / "empty.json"
    empty_obj.write_text("{}", encoding="utf-8")
    assert je.load_normal_jewel_mod_pool(empty_obj) == ()
    assert je.load_abyss_desecrated_jewel_pools(empty_obj) == {}


def test_load_normal_jewel_mod_pool_from_synthetic_fixture(tmp_path: Path) -> None:
    fixture = tmp_path / "special_mods_1.0.json"
    payload = {
        "jewel_mods": [
            {
                "id": "JewelAxeDamage1",
                "type": "Prefix",
                "affix": "Slicing",
                "level": 1,
                "stats": ["(8-12)% increased Damage with Axes"],
                "weights": {"axe": 1000, "jewel": 1000},
            },
            {
                "id": "JewelAttackSpeed1",
                "type": "Suffix",
                "affix": "of Alacrity",
                "level": 1,
                "stats": ["(2-4)% increased Attack Speed"],
                "weights": {"emerald": 1000},
            },
        ]
    }
    fixture.write_text(json.dumps(payload), encoding="utf-8")

    loaded = je.load_normal_jewel_mod_pool(fixture)
    assert isinstance(loaded, tuple)
    assert len(loaded) == 2
    assert loaded[0]["id"] == "JewelAxeDamage1"
    assert loaded[1]["type"] == "Suffix"

    # Second call hits cache and returns an equal defensive copy (preventing cache poisoning)
    second = je.load_normal_jewel_mod_pool(fixture)
    assert second == loaded
    assert second is not loaded


def test_load_normal_jewel_mod_pool_supports_mapping_shape(tmp_path: Path) -> None:
    fixture = tmp_path / "special_mods_map.json"
    payload = {
        "jewel_mods": {
            "JewelCritChance1": {
                "type": "Suffix",
                "stats": ["(9-12)% increased Critical Hit Chance for Attacks"],
            }
        }
    }
    fixture.write_text(json.dumps(payload), encoding="utf-8")

    loaded = je.load_normal_jewel_mod_pool(fixture)
    assert len(loaded) == 1
    assert loaded[0]["id"] == "JewelCritChance1"


def test_load_abyss_desecrated_jewel_pools_grouping(tmp_path: Path) -> None:
    fixture = tmp_path / "special_mods_desecrated.json"
    payload = {
        "desecrated_jewel_mods": [
            {
                "id": "HistoricAbyssJewelStr1",
                "weight_keys": ["historic_abyss_jewel_1", "default"],
                "stats": ["+10 to Strength"],
            },
            {
                "id": "HistoricAbyssJewelCrit2",
                "weight_keys": ["historic_abyss_jewel_2", "default"],
                "stats": ["(6-10)% increased Critical Damage Bonus"],
            },
            {
                "id": "UniqueHeartPrefix1",
                "weight_keys": ["heart_unique_jewel_prefix", "default"],
                "stats": ["Gain (9-15)% of Damage as Extra Cold Damage"],
            },
            {
                "id": "UniqueHeartSuffix1",
                "weight_keys": ["heart_unique_jewel_suffix", "default"],
                "stats": ["(4-8)% increased Critical Hit Chance"],
            },
            {
                "id": "WatcherAbyssSuffix1",
                "weight_keys": ["watcher_abyss_suffix", "default"],
                "stats": ["+1% to Maximum Fire Resistance"],
            },
            {
                "id": "KulemakAbyssSpecialPrefix1",
                "weight_keys": ["kulemak_abyss_special_prefix", "default"],
                "stats": ["Gain (5-8)% of Damage as Extra Chaos Damage"],
            },
        ]
    }
    fixture.write_text(json.dumps(payload), encoding="utf-8")

    pools = je.load_abyss_desecrated_jewel_pools(fixture)
    assert set(pools.keys()) == {
        "historic_abyss_jewel",
        "heart_unique_jewel",
        "watcher_abyss",
        "kulemak_abyss_special_prefix",
    }
    assert len(pools["historic_abyss_jewel"]) == 2
    assert len(pools["heart_unique_jewel"]) == 2
    assert len(pools["watcher_abyss"]) == 1
    assert len(pools["kulemak_abyss_special_prefix"]) == 1


def test_load_abyss_desecrated_jewel_pools_supports_pregrouped_mapping(tmp_path: Path) -> None:
    fixture = tmp_path / "special_mods_pregrouped.json"
    payload = {
        "desecrated_jewel_mods": {
            "historic_abyss_jewel": [{"id": "HistoricAbyssJewel1", "stats": ["test"]}],
            "heart_unique_jewel": [{"id": "UniqueHeartPrefix1", "stats": ["test"]}],
        }
    }
    fixture.write_text(json.dumps(payload), encoding="utf-8")

    pools = je.load_abyss_desecrated_jewel_pools(fixture)
    assert len(pools["historic_abyss_jewel"]) == 1
    assert len(pools["heart_unique_jewel"]) == 1


def test_jewel_affix_limits_by_rarity_and_corruption() -> None:
    assert je.jewel_affix_limits("Ruby", rarity="Normal") == (0, 0, 0)
    assert je.jewel_affix_limits("Ruby", rarity="Magic") == (1, 1, 2)
    assert je.jewel_affix_limits("Ruby", rarity="Rare") == (2, 2, 4)
    assert je.jewel_affix_limits("Emerald", rarity="Rare", is_corrupted=True) == (2, 2, 4)

    # Non-corrupted Abyss jewel is capped at 4 (2P/2S) per Classes/Item.lua:1845
    assert je.jewel_affix_limits("Ruby", rarity="Rare", is_abyss=True, is_corrupted=False) == (2, 2, 4)
    assert je.jewel_affix_limits("Abyss Jewel", rarity="Rare", is_corrupted=False) == (2, 2, 4)

    # Corrupted Abyss jewel allows 6 (3P/3S) per Classes/Item.lua:1845
    assert je.jewel_affix_limits("Ruby", rarity="Rare", is_abyss=True, is_corrupted=True) == (3, 3, 6)
    assert je.jewel_affix_limits("Abyss Jewel", rarity="Rare", is_corrupted=True) == (3, 3, 6)


def test_validate_jewel_affix_counts() -> None:
    # Legal cases
    assert je.validate_jewel_affix_counts("Magic", 1, 1) == []
    assert je.validate_jewel_affix_counts("Rare", 2, 2) == []
    assert je.validate_jewel_affix_counts("Rare", 2, 2, is_abyss=True, is_corrupted=False) == []
    assert je.validate_jewel_affix_counts("Rare", 3, 3, is_abyss=True, is_corrupted=True) == []

    # Magic overflow
    magic_errs = je.validate_jewel_affix_counts("Magic", 2, 1)
    assert any("prefixes" in e for e in magic_errs)
    assert any("total affixes" in e for e in magic_errs)

    # Normal Rare overflow (2P/2S max)
    rare_errs = je.validate_jewel_affix_counts("Rare", 3, 2)
    assert any("prefixes" in e for e in rare_errs)
    assert any("total affixes" in e for e in rare_errs)

    # Non-corrupted Abyss overflow (still 2P/2S max)
    abyss_unc_errs = je.validate_jewel_affix_counts("Rare", 3, 3, is_abyss=True, is_corrupted=False)
    assert any("prefixes" in e for e in abyss_unc_errs)
    assert any("suffixes" in e for e in abyss_unc_errs)
    assert any("total affixes" in e for e in abyss_unc_errs)

    # Corrupted Abyss overflow (>3P or >3S)
    abyss_cor_errs = je.validate_jewel_affix_counts("Rare", 4, 2, is_abyss=True, is_corrupted=True)
    assert any("prefixes" in e for e in abyss_cor_errs)

    # Negative counts
    neg_errs = je.validate_jewel_affix_counts("Rare", -1, -2)
    assert len(neg_errs) == 2


def test_backward_compatibility_existing_symbols() -> None:
    assert je.JEWEL_DISTANCE_MULTIPLIER_1_0 == 0.84
    assert len(je.AGAINST_THE_DARKNESS_MODS) == 21
    assert len(je.HEART_OF_THE_WELL_PREFIXES) == 35
    assert "corrupted_blood_immunity" in je.CORRUPTED_JEWEL_IMPLICITS
    assert hasattr(je, "PassiveTreeGeometry")
    assert hasattr(je, "FromNothingJewel")
    assert hasattr(je, "AgainstTheDarknessJewel")
    assert hasattr(je, "MegalomaniacJewel")
    assert hasattr(je, "ControlledMetamorphosisJewel")
    assert hasattr(je, "HeartOfTheWellJewel")
    assert hasattr(je, "FleshCrucibleJewel")
