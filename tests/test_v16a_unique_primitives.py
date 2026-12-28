"""Tests for the composable PoE2 1.0+ unique primitive interpreter (Wave 16a)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from sebbuild_poe2.unified import unique_primitives as up

EXPECTED_22_PRIMITIVES: frozenset[str] = frozenset(
    {
        "stat_per_stat",
        "stat_conversion_pool",
        "stat_modifier_applies_to",
        "damage_conversion_global",
        "extra_damage_as",
        "damage_taken_as",
        "flat_damage_added",
        "res_override_or_cap",
        "defence_mechanic_override",
        "ailment_interaction",
        "crit_override",
        "skill_cost_and_spirit",
        "leech_and_recoup",
        "keystone_grant",
        "presence_or_enemy_debuff",
        "conditional_state_override",
        "socket_or_equipment_override",
        "weapon_local_override",
        "flask_or_charm_mechanic",
        "rage_or_charge_mechanic",
        "damage_luck_roll",
        "self_damage_or_downside",
    }
)


@dataclass(frozen=True)
class _StubItem:
    rarity: str
    name: str
    slot: str = "Ring"


def _make_record(
    primitives: list[dict[str, Any]],
    *,
    slot: str = "Body Armour",
    generic_lines_ok: bool = True,
    generic_only: bool = False,
) -> dict[str, Any]:
    rec: dict[str, Any] = {
        "slot": slot,
        "primitives": primitives,
        "downside_lines": [],
        "generic_lines_ok": generic_lines_ok,
        "roll_sensitivity": "low",
        "source_evidence": "test_fixture",
    }
    if generic_only:
        rec["generic_only"] = True
    return rec


def test_canonical_primitives_exact_22() -> None:
    assert len(up.CANONICAL_PRIMITIVES) == 22
    assert up.CANONICAL_PRIMITIVES == EXPECTED_22_PRIMITIVES


def test_load_catalog_missing_and_synthetic_fixture(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.json"
    assert up.load_unique_primitives_catalog(missing) == {}

    fixture_path = tmp_path / "unique_primitives_1.0.json"
    payload = {
        "uniques": {
            "Synthetic Charm": _make_record(
                [
                    {
                        "type": "stat_per_stat",
                        "params": {
                            "src_stat": "str",
                            "per_amount": 10,
                            "dst_stat": "life",
                            "dst_amount": 5,
                            "cap": 20,
                        },
                        "downside": False,
                    }
                ],
                slot="Amulet",
            ),
            "Bad Unknown": _make_record(
                [{"type": "not_a_real_primitive", "params": {}, "downside": False}],
            ),
            "Unmodeled Line": _make_record(
                [{"type": "keystone_grant", "params": {"keystone_name": "Zealot's Oath"}, "downside": False}],
                generic_lines_ok=False,
            ),
            "Empty Disallowed": _make_record([]),
            "Generic Only OK": _make_record([], generic_only=True),
            "Bad Params Type": _make_record(
                [{"type": "keystone_grant", "params": "invalid", "downside": False}],
            ),
        }
    }
    fixture_path.write_text(json.dumps(payload), encoding="utf-8")

    cat = up.load_unique_primitives_catalog(fixture_path)
    assert "Synthetic Charm" in cat
    assert up.is_unique_primitive_modeled("Synthetic Charm", catalog=cat) is True
    assert up.is_unique_primitive_modeled("Generic Only OK", catalog=cat) is True
    assert up.is_unique_primitive_modeled("Bad Unknown", catalog=cat) is False
    assert up.is_unique_primitive_modeled("Unmodeled Line", catalog=cat) is False
    assert up.is_unique_primitive_modeled("Empty Disallowed", catalog=cat) is False
    assert up.is_unique_primitive_modeled("Bad Params Type", catalog=cat) is False
    assert up.is_unique_primitive_modeled("Missing Unique", catalog=cat) is False
    assert up.get_unique_primitives("Bad Unknown", catalog=cat) == ()

    # Read-only cache prevents external mutation.
    with pytest.raises(TypeError):
        cat["Injected"] = {}  # type: ignore[index]


def test_zero_overhead_fast_path() -> None:
    cat = {
        "Test Unique": _make_record(
            [{"type": "keystone_grant", "params": {"keystone_name": "Chaos Inoculation"}, "downside": False}]
        )
    }
    assert up.extract_equipped_primitives({}, catalog=cat) == ()
    assert (
        up.extract_equipped_primitives(
            {"Ring": _StubItem(rarity="Rare", name="Test Unique")},
            catalog=cat,
        )
        == ()
    )
    assert (
        up.collect_granted_keystones(
            {"Ring": _StubItem(rarity="Rare", name="Test Unique")},
            catalog=cat,
        )
        == frozenset()
    )

    base = {"life": 2000.0, "es": 500.0}
    out = up.apply_pre_stat_primitives((), base)
    assert out is base

    hit = up.compute_hit_primitive_mods(())
    assert hit["dmg_more_mult"] == 1.0
    assert hit["conversions"] == []

    defn = up.compute_defense_primitive_mods(())
    assert defn["ehp_taken_mult"] == 1.0
    assert defn["max_life_mult"] == 1.0

    spirit = up.compute_spirit_primitive_mods(())
    assert spirit["no_spirit"] is False
    assert spirit["spirit_set"] is None


def test_expected_lucky_math() -> None:
    assert up.expected_lucky_range(10.0, 40.0, lucky=True) == pytest.approx(30.0)
    assert up.expected_lucky_range(10.0, 40.0, lucky=False) == pytest.approx(20.0)
    # Order-independent bounds.
    assert up.expected_lucky_range(40.0, 10.0, lucky=True) == pytest.approx(30.0)
    assert up.expected_lucky_range(40.0, 10.0, lucky=False) == pytest.approx(20.0)

    assert up.expected_lucky_prob(0.2, lucky=True) == pytest.approx(0.36)
    assert up.expected_lucky_prob(0.2, lucky=False) == pytest.approx(0.04)
    # Clamped to [0, 1].
    assert up.expected_lucky_prob(-0.5, lucky=True) == pytest.approx(0.0)
    assert up.expected_lucky_prob(1.5, lucky=True) == pytest.approx(1.0)
    assert up.expected_lucky_prob(-0.5, lucky=False) == pytest.approx(0.0)
    assert up.expected_lucky_prob(1.5, lucky=False) == pytest.approx(1.0)


def test_pre_stat_and_conditional_uptime_primitives() -> None:
    equipped = (
        (
            "Conversion Armour",
            {
                "type": "stat_conversion_pool",
                "params": {"src_pool": "life", "dst_pool": "es", "pct": 50.0, "remove_src": True},
                "downside": False,
            },
        ),
        (
            "Cross Mod",
            {
                "type": "stat_modifier_applies_to",
                "params": {"src_mod": "inc_spell_dmg", "dst_mod": "inc_attack_dmg", "pct": 100.0},
                "downside": False,
            },
        ),
        (
            "Str Scaler",
            {
                "type": "stat_per_stat",
                "params": {
                    "src_stat": "str",
                    "per_amount": 10.0,
                    "dst_stat": "flat_phys",
                    "dst_amount": 4.0,
                    "cap": 30.0,
                },
                "downside": False,
            },
        ),
        (
            "Max Res Helm",
            {
                "type": "res_override_or_cap",
                "params": {"element": "ele", "max_res_delta": 5.0},
                "downside": False,
            },
        ),
        (
            "Spirit Belt",
            {
                "type": "skill_cost_and_spirit",
                "params": {"kind": "spirit_flat", "value": 40.0},
                "downside": False,
            },
        ),
        (
            "Rage Ring",
            {
                "type": "rage_or_charge_mechanic",
                "params": {"kind": "max_rage_delta", "value": 10.0},
                "downside": False,
            },
        ),
        (
            "Socket Chest",
            {
                "type": "socket_or_equipment_override",
                "params": {"kind": "all_stats_inc_pct", "value": 10.0},
                "downside": False,
            },
        ),
        (
            "Clear Buff",
            {
                "type": "conditional_state_override",
                "params": {
                    "condition": "on_kill_clear_only",
                    "effects": {"inc_attack_dmg": 80.0},
                },
                "downside": False,
            },
        ),
    )

    base = {
        "life": 1000.0,
        "es": 200.0,
        "str": 100.0,
        "inc_spell_dmg": 50.0,
        "inc_attack_dmg": 20.0,
        "spirit": 100.0,
        "max_rage": 30.0,
        "fire_max_res": 75.0,
    }
    boss_stats = up.apply_pre_stat_primitives(equipped, base, context="boss")
    assert base["life"] == 1000.0  # original untouched
    assert boss_stats["life"] == pytest.approx(500.0)
    assert boss_stats["es"] == pytest.approx(700.0)
    assert boss_stats["flat_phys"] == pytest.approx(30.0)  # capped from 40 -> 30
    assert boss_stats["inc_attack_dmg"] == pytest.approx(70.0)  # on_kill_clear_only = 0% on boss
    assert boss_stats["fire_max_res"] == pytest.approx(80.0)
    assert boss_stats["cold_max_res"] == pytest.approx(80.0)
    assert boss_stats["spirit"] == pytest.approx(140.0)
    assert boss_stats["max_rage"] == pytest.approx(40.0)
    assert boss_stats["str"] == pytest.approx(110.0)

    clear_stats = up.apply_pre_stat_primitives(equipped, base, context="clear")
    assert clear_stats["inc_attack_dmg"] == pytest.approx(150.0)  # +80% active on clear

    exp_stats = up.apply_pre_stat_primitives(equipped, base, context="expedition")
    assert exp_stats["inc_attack_dmg"] == pytest.approx(150.0)


def test_all_remaining_canonical_primitives_and_downsides() -> None:
    cat = {
        "Keystone Unique": _make_record(
            [
                {
                    "type": "keystone_grant",
                    "params": {"keystone_name": "Mind Over Matter", "node_id": "12345"},
                    "downside": False,
                }
            ],
            slot="Amulet",
        ),
        "Full Test Kit": _make_record(
            [
                {
                    "type": "damage_conversion_global",
                    "params": {"src_type": "physical", "dst_type": "lightning", "pct": 50.0},
                    "downside": False,
                },
                {
                    "type": "extra_damage_as",
                    "params": {"src_type": "physical", "dst_type": "fire", "pct": 25.0, "scope": "attack"},
                    "downside": False,
                },
                {
                    "type": "extra_damage_as",
                    "params": {"src_type": "physical", "dst_type": "cold", "pct": 99.0, "scope": "spell"},
                    "downside": False,
                },
                {
                    "type": "flat_damage_added",
                    "params": {"dmg_type": "lightning", "min_val": 10.0, "max_val": 50.0, "scope": "all"},
                    "downside": False,
                },
                {
                    "type": "ailment_interaction",
                    "params": {"kind": "more_dmg_per_ailment", "ailment": "all", "value": 10.0},
                    "downside": False,
                },
                {
                    "type": "crit_override",
                    "params": {"kind": "set_crit_multi", "value": 300.0},
                    "downside": False,
                },
                {
                    "type": "weapon_local_override",
                    "params": {"kind": "base_crit_override", "value": 12.0},
                    "downside": False,
                },
                {
                    "type": "presence_or_enemy_debuff",
                    "params": {"kind": "enemy_res_delta", "value": -15.0, "params": {"element": "ele"}},
                    "downside": False,
                },
                {
                    "type": "damage_luck_roll",
                    "params": {"scope": "damage", "lucky": True},
                    "downside": False,
                },
                {
                    "type": "damage_taken_as",
                    "params": {"src_type": "physical", "dst_type": "fire", "pct": 40.0, "hit_only": True},
                    "downside": False,
                },
                {
                    "type": "defence_mechanic_override",
                    "params": {"kind": "evasion_to_deflection", "value": 50.0},
                    "downside": False,
                },
                {
                    "type": "leech_and_recoup",
                    "params": {"kind": "life_recoup_pct", "value": 15.0},
                    "downside": False,
                },
                {
                    "type": "flask_or_charm_mechanic",
                    "params": {"kind": "permanent_flask_count", "value": 4.0},
                    "downside": False,
                },
            ]
        ),
    }

    items = {
        "Amulet": _StubItem(rarity="Unique", name="Keystone Unique", slot="Amulet"),
        "Body Armour": _StubItem(rarity="Unique", name="Full Test Kit", slot="Body Armour"),
    }
    assert up.collect_granted_keystones(items, catalog=cat) == frozenset({"Mind Over Matter"})
    equipped = up.extract_equipped_primitives(items, catalog=cat)

    hit = up.compute_hit_primitive_mods(
        equipped,
        context="boss",
        skill_tags=frozenset({"attack"}),
        enemy_ailments=frozenset({"shock", "ignite"}),
    )
    assert hit["conversions"] == [("physical", "lightning", 50.0)]
    assert hit["extra_as"] == [("physical", "fire", 25.0, "attack")]  # spell-scoped excluded
    assert hit["flat_added"]["lightning"] == (10.0, 50.0)
    assert hit["dmg_more_mult"] == pytest.approx(1.20)  # 2 ailments * 10%
    assert hit["crit_mods"]["set_crit_multi"] == pytest.approx(300.0)
    assert len(hit["weapon_mods"]) == 1
    assert hit["enemy_res_delta"] == {"fire": -15.0, "cold": -15.0, "lightning": -15.0}
    assert hit["lucky_damage"] is True

    defn = up.compute_defense_primitive_mods(equipped, context="boss")
    assert defn["damage_taken_as"] == [("physical", "fire", 40.0, True)]
    assert len(defn["defence_overrides"]) == 1
    assert len(defn["leech_recoup"]) == 1
    assert len(defn["flask_charm"]) == 1


def test_downsides_strictly_reduce_stats_dps_ehp_and_spirit() -> None:
    downsides = (
        (
            "D",
            {"type": "self_damage_or_downside", "params": {"kind": "res_penalty_all", "value": 20.0}, "downside": True},
        ),
        (
            "D",
            {
                "type": "self_damage_or_downside",
                "params": {"kind": "max_life_less_pct", "value": 25.0},
                "downside": True,
            },
        ),
        (
            "D",
            {"type": "self_damage_or_downside", "params": {"kind": "max_es_less_pct", "value": 10.0}, "downside": True},
        ),
        (
            "D",
            {
                "type": "self_damage_or_downside",
                "params": {"kind": "max_mana_less_pct", "value": 15.0},
                "downside": True,
            },
        ),
        ("D", {"type": "self_damage_or_downside", "params": {"kind": "dmg_less_pct", "value": 20.0}, "downside": True}),
        (
            "D",
            {
                "type": "self_damage_or_downside",
                "params": {"kind": "attack_speed_less_pct", "value": 10.0},
                "downside": True,
            },
        ),
        (
            "D",
            {
                "type": "self_damage_or_downside",
                "params": {"kind": "cast_speed_less_pct", "value": 12.0},
                "downside": True,
            },
        ),
        (
            "D",
            {
                "type": "self_damage_or_downside",
                "params": {"kind": "crit_multi_less_pct", "value": 30.0},
                "downside": True,
            },
        ),
        (
            "D",
            {
                "type": "self_damage_or_downside",
                "params": {"kind": "dmg_taken_inc_pct", "value": 15.0},
                "downside": True,
            },
        ),
        (
            "D",
            {
                "type": "self_damage_or_downside",
                "params": {"kind": "ele_dmg_taken_inc_pct", "value": 10.0},
                "downside": True,
            },
        ),
        (
            "D",
            {
                "type": "self_damage_or_downside",
                "params": {"kind": "phys_dmg_taken_inc_pct", "value": 8.0},
                "downside": True,
            },
        ),
        (
            "D",
            {
                "type": "self_damage_or_downside",
                "params": {"kind": "chaos_dmg_taken_inc_pct", "value": 12.0},
                "downside": True,
            },
        ),
        (
            "D",
            {
                "type": "self_damage_or_downside",
                "params": {"kind": "life_drain_per_s_pct", "value": 5.0},
                "downside": True,
            },
        ),
        ("D", {"type": "self_damage_or_downside", "params": {"kind": "no_life_regen", "value": 1.0}, "downside": True}),
        ("D", {"type": "self_damage_or_downside", "params": {"kind": "no_mana_regen", "value": 1.0}, "downside": True}),
        ("D", {"type": "self_damage_or_downside", "params": {"kind": "cannot_evade", "value": 1.0}, "downside": True}),
        ("D", {"type": "self_damage_or_downside", "params": {"kind": "cannot_block", "value": 1.0}, "downside": True}),
        ("D", {"type": "self_damage_or_downside", "params": {"kind": "no_spirit", "value": 1.0}, "downside": True}),
        (
            "D",
            {
                "type": "skill_cost_and_spirit",
                "params": {"kind": "blood_magic_life_cost", "value": 1.0},
                "downside": True,
            },
        ),
    )

    base = {
        "fire_res": 75.0,
        "cold_res": 75.0,
        "lightning_res": 75.0,
        "life": 2000.0,
        "es": 1000.0,
        "mana": 500.0,
        "life_regen": 50.0,
        "mana_regen": 20.0,
        "spirit": 100.0,
    }
    after = up.apply_pre_stat_primitives(downsides, base)
    assert after["fire_res"] == pytest.approx(55.0)
    assert after["cold_res"] == pytest.approx(55.0)
    assert after["lightning_res"] == pytest.approx(55.0)
    assert after["life"] == pytest.approx(1500.0)
    assert after["es"] == pytest.approx(900.0)
    assert after["mana"] == pytest.approx(425.0)
    assert after["life_regen"] == 0.0
    assert after["mana_regen"] == 0.0
    assert after["spirit"] == 0.0

    hit = up.compute_hit_primitive_mods(downsides)
    assert hit["dmg_more_mult"] == pytest.approx(0.80)
    assert hit["speed_more_mult"] == pytest.approx(0.90)
    assert hit["cast_speed_less_pct"] == pytest.approx(12.0)
    assert hit["crit_multi_less_pct"] == pytest.approx(30.0)

    defn = up.compute_defense_primitive_mods(downsides)
    assert defn["dmg_taken_inc_pct"] == pytest.approx(15.0)
    assert defn["ele_dmg_taken_inc_pct"] == pytest.approx(10.0)
    assert defn["phys_dmg_taken_inc_pct"] == pytest.approx(8.0)
    assert defn["chaos_dmg_taken_inc_pct"] == pytest.approx(12.0)
    assert defn["max_life_mult"] == pytest.approx(0.75)
    assert defn["max_es_mult"] == pytest.approx(0.90)
    assert defn["max_mana_mult"] == pytest.approx(0.85)
    assert defn["ehp_taken_mult"] == pytest.approx(1.15)
    assert defn["life_drain_per_s_pct"] == pytest.approx(5.0)
    assert defn["res_penalty_all"] == pytest.approx(20.0)
    assert defn["no_life_regen"] is True
    assert defn["no_mana_regen"] is True
    assert defn["cannot_evade"] is True
    assert defn["cannot_block"] is True

    spirit = up.compute_spirit_primitive_mods(downsides)
    assert spirit["no_spirit"] is True
    assert spirit["blood_magic_life_cost"] is True
