"""Wave 18 unit tests for unique_primitives, catalog, and uniques_engine fixes."""

from __future__ import annotations

import pickle
from dataclasses import replace

import pytest

from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import specs
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified import uniques_engine as ue

_LATE = specs.DEFAULT_STAGES[8]
_CHASE = specs.DEFAULT_STAGES[9]

_WEIGHTS = {
    "flat_life": 1.0,
    "flat_es": 1.0,
    "fire_res": 1.0,
    "cold_res": 1.0,
    "light_res": 1.0,
    "chaos_res": 0.8,
    "spirit": 2.0,
    "dps": 1.5,
    "inc_attack": 1.0,
    "inc_ele": 1.0,
}


def test_frozen_mapping_immutability_and_catalog_pickle() -> None:
    fm = up.FrozenMapping({"a": 1, "b": up.FrozenMapping({"c": 2})})
    assert fm["a"] == 1
    assert "a" in fm
    assert len(fm) == 2
    assert list(fm) == ["a", "b"]
    assert fm == {"a": 1, "b": {"c": 2}}
    assert "FrozenMapping" in repr(fm)

    with pytest.raises(TypeError):
        fm["x"] = 9  # type: ignore[index]
    with pytest.raises(TypeError):
        del fm["a"]  # type: ignore[attr-defined]

    roundtrip = pickle.loads(pickle.dumps(fm))
    assert roundtrip == fm
    assert isinstance(roundtrip, up.FrozenMapping)

    prim_cat = up.load_unique_primitives_catalog()
    blob = pickle.dumps(prim_cat)
    restored = pickle.loads(blob)
    assert len(restored) == len(prim_cat)
    assert isinstance(restored, up.FrozenMapping)


def test_apply_pre_stat_primitives_multipass_and_self_conversion() -> None:
    # Pass 3 (no_spirit) always beats Pass 2 (spirit_set) and Pass 1 (spirit_flat) regardless of order.
    prims = (
        ("NoSpiritItem", {"type": "skill_cost_and_spirit", "params": {"kind": "no_spirit"}}),
        ("SetSpiritItem", {"type": "skill_cost_and_spirit", "params": {"kind": "spirit_set", "value": 150.0}}),
        ("FlatSpiritItem", {"type": "skill_cost_and_spirit", "params": {"kind": "spirit_flat", "value": 50.0}}),
        ("MaxResSetItem", {"type": "res_override_or_cap", "params": {"element": "fire", "max_res_set": 78.0}}),
        ("MaxResDeltaItem", {"type": "res_override_or_cap", "params": {"element": "fire", "max_res_delta": 5.0}}),
    )
    out = up.apply_pre_stat_primitives(prims, {"spirit": 100.0, "fire_max_res": 75.0})
    assert out["spirit"] == 0.0
    assert out["fire_max_res"] == 78.0

    # stat_conversion_pool with src_pool == dst_pool and remove_src=True must not clobber addition.
    conv_prims = (
        (
            "SelfConv",
            {
                "type": "stat_conversion_pool",
                "params": {"src_pool": "es", "dst_pool": "es", "pct": 100.0, "remove_src": True},
            },
        ),
    )
    out_conv = up.apply_pre_stat_primitives(conv_prims, {"es": 200.0})
    assert out_conv["es"] == pytest.approx(200.0)

    # spirit_per_stat runs in Pass 1 and adds to spirit.
    per_stat_prims = (
        (
            "SpiritPerStr",
            {
                "type": "skill_cost_and_spirit",
                "params": {"kind": "spirit_per_stat", "params": {"src_stat": "str", "per_amount": 10, "dst_amount": 2}},
            },
        ),
    )
    out_sp = up.apply_pre_stat_primitives(per_stat_prims, {"spirit": 30.0, "str": 55.0})
    assert out_sp["spirit"] == pytest.approx(40.0)


def test_scope_matches_fail_closed_on_empty_tags() -> None:
    assert up._scope_matches("spell", frozenset()) is False
    assert up._scope_matches("melee", frozenset()) is False
    assert up._scope_matches("spell", frozenset({"Spell", "Fire"})) is True
    for wc in ("", "all", "any", "hit", "hits", "damage", "global", None):
        assert up._scope_matches(wc, frozenset()) is True


def test_hit_and_defense_new_primitive_fields_and_luck_cancellation() -> None:
    # Lucky + unlucky on the same scope cancel to neutral (lucky_damage=None, unlucky_damage=False).
    cancel_prims = (
        ("L1", {"type": "damage_luck_roll", "params": {"scope": "lightning", "lucky": True}}),
        ("L2", {"type": "damage_luck_roll", "params": {"scope": "lightning", "lucky": False}}),
    )
    hit_cancel = up.compute_hit_primitive_mods(cancel_prims)
    assert hit_cancel["lucky_damage"] is None
    assert hit_cancel["unlucky_damage"] is False
    assert hit_cancel["lucky_damage_scopes"] == set()
    assert hit_cancel["unlucky_damage_scopes"] == set()

    # Global lucky + unlucky also cancel cleanly.
    hit_global_cancel = up.compute_hit_primitive_mods(
        (
            ("G1", {"type": "damage_luck_roll", "params": {"scope": "damage", "lucky": True}}),
            ("G2", {"type": "damage_luck_roll", "params": {"scope": "hit", "lucky": False}}),
        )
    )
    assert hit_global_cancel["lucky_damage"] is None
    assert hit_global_cancel["unlucky_damage"] is False

    # Hit mods expose ignore_enemy_res, enemy_res_lowest, pen_floor, and set_base_weapon_crit.
    hit_res = up.compute_hit_primitive_mods(
        (
            (
                "ResMod",
                {
                    "type": "res_override_or_cap",
                    "params": {
                        "element": "lightning",
                        "ignore_enemy_res": True,
                        "enemy_res_lowest": True,
                        "pen_floor": -50.0,
                    },
                },
            ),
            (
                "CritMod",
                {"type": "crit_override", "params": {"kind": "set_base_weapon_crit", "value": 9.5}},
            ),
        )
    )
    assert hit_res["ignore_enemy_res"] == ["lightning"]
    assert hit_res["enemy_res_lowest"] is True
    assert hit_res["pen_floor"] == pytest.approx(-50.0)
    assert hit_res["crit_mods"]["set_base_weapon_crit"] == pytest.approx(9.5)

    # Defense mods handle defence_mechanic_override flags and life_recovery_rate_red_pct.
    def_mods = up.compute_defense_primitive_mods(
        (
            ("D1", {"type": "defence_mechanic_override", "params": {"kind": "cannot_block"}}),
            ("D2", {"type": "defence_mechanic_override", "params": {"kind": "cannot_evade"}}),
            ("D3", {"type": "defence_mechanic_override", "params": {"kind": "no_life_regen"}}),
            ("D4", {"type": "defence_mechanic_override", "params": {"kind": "no_mana_regen"}}),
            ("D5", {"type": "self_damage_or_downside", "params": {"kind": "life_recovery_rate_red_pct", "value": -25}}),
        )
    )
    assert def_mods["cannot_block"] is True
    assert def_mods["cannot_evade"] is True
    assert def_mods["no_life_regen"] is True
    assert def_mods["no_mana_regen"] is True
    assert def_mods["life_recovery_rate_red_pct"] == pytest.approx(25.0)


def test_catalog_bonded_local_branch_valakos_roar_bases_and_lineage(monkeypatch: pytest.MonkeyPatch) -> None:
    assert len(cat._MODELED_LINEAGE_SUPPORTS) == 49

    # Valako's Roar is a Charm and cannot have quality.
    vr = cat.make_valakos_roar()
    assert vr.quality == 0

    # All 12 PoB2-unsupported bases are excluded.
    expected_12 = {
        "Enriched Bloodstone Amulet",
        "Enriched Crimson Amulet",
        "Intelligence Assassin Garb",
        "Presence Glorious Plate",
        "Stealth Umbral Garb",
        "Warcry Conqueror Plate",
        "Nailed Fist",
        "Rusted Hatchet",
        "Stone Axe",
        "Speed Austere Garb",
        "Stunned Champion Cuirass",
        "Threshold Warlord Cuirass",
    }
    assert expected_12.issubset(cat.POB2_UNSUPPORTED_BASES)

    # Flattened extra_fields on Tacati's Ire & Vilenta's Propulsion (no nested "extra_fields").
    tacati = cat.get_support_effect("Tacati's Ire")
    assert tacati.extra_fields.get("poison_faster_per_rage") == pytest.approx(0.02)
    assert "extra_fields" not in tacati.extra_fields
    vilenta = cat.get_support_effect("Vilenta's Propulsion")
    assert vilenta.extra_fields.get("cast_speed_to_proj_speed_pct") == pytest.approx(0.75)
    assert "extra_fields" not in vilenta.extra_fields

    # Local branch of finalize_unified_item applies bonded_lines with eff_mult and op semantics.
    fake_aug = im.AugmentDef(
        name="Test Bonded Idol",
        slot_type="Armour",
        text="",
        effects={},
        bonded_lines=("B_ADD", "B_SET", "B_MAX"),
    )
    monkeypatch.setitem(im.AUGMENTS, "Test Bonded Idol", fake_aug)
    orig_ops = im._parse_mod_line_ops

    def _fake_ops(s: str, is_w: bool, is_a: bool):
        if s == "50% increased effect of Socketed Augment Items":
            return ((True, 0, "socketed_augment_effect_pct", 50.0),)
        if s == "B_ADD":
            return ((True, 0, "test_add", 10.0),)
        if s == "B_SET":
            return ((True, 1, "test_flag", 7.0),)
        if s == "B_MAX":
            return ((True, 2, "test_max", 20.0),)
        return orig_ops(s, is_w, is_a)

    monkeypatch.setattr(im, "_parse_mod_line_ops", _fake_ops)
    monkeypatch.setattr(im, "validate_augment_slot_compatibility", lambda *a, **kw: None)

    base = replace(cat.get_base_def("Silk Robe"))  # non-identical object -> forces local branch
    item = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Unique",
        name="Bonded Test Vest",
        base_name="Silk Robe",
        ilvl=80,
        quality=0,
        unique_lines=["50% increased effect of Socketed Augment Items", "Corrupted"],
        augments=["Test Bonded Idol"],
    )
    finalized = cat.finalize_unified_item(item, base_def=base, can_use_bonded=True)
    assert finalized.computed_global["_bonded_applied"] == 1.0
    # eff_mult = 1.5 -> op=0 scaled (10 * 1.5 = 15)
    assert finalized.computed_global["test_add"] == pytest.approx(15.0)
    # op=1 is unscaled overwrite/flag (7.0, NOT 10.0)
    assert finalized.computed_global["test_flag"] == pytest.approx(7.0)
    # op=2 is max merge (20 * 1.5 = 30)
    assert finalized.computed_global["test_max"] == pytest.approx(30.0)


def test_resolve_roll_ranges_inverted_downsides_and_cooldown_recovery() -> None:
    downsides = (
        "(10—20)% reduced Charm Effect Duration",
        "(10—20)% reduced Cold Damage",
        "(15—25)% reduced Presence Area of Effect",
        "(20—30)% reduced Energy Shield Recharge Rate",
        "(10—20)% reduced Flask Life Recovery rate",
        "(10—20)% reduced Reload speed",
        "(10—20)% less Armour",
        "(10—20)% reduced Cooldown Recovery Rate",
        "(-15—15)% reduced Cooldown Recovery Rate",
    )
    for line in downsides:
        _txt0, vals0 = ue.resolve_roll_ranges(line, 0.0)
        _txt1, vals1 = ue.resolve_roll_ranges(line, 1.0)
        assert vals1[0] < vals0[0], f"Expected inverted downside for {line!r}, got 0.0->{vals0}, 1.0->{vals1}"

    # Forward buffs still interpolate lo -> hi.
    _c0, c_vals0 = ue.resolve_roll_ranges("(10—20)% reduced Cooldown of Skills", 0.0)
    _c1, c_vals1 = ue.resolve_roll_ranges("(10—20)% reduced Cooldown of Skills", 1.0)
    assert c_vals1[0] > c_vals0[0]

    _m0, m_vals0 = ue.resolve_roll_ranges("(15—30)% reduced Magnitude of Ignite on you", 0.0)
    _m1, m_vals1 = ue.resolve_roll_ranges("(15—30)% reduced Magnitude of Ignite on you", 1.0)
    assert m_vals1[0] > m_vals0[0]


def test_combo_unique_live_price_floors(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_snap = {
        "uniques": {
            "Mageblood": {"price_div": 610.0},
            "Morior Invictus": {"price_div": 18.0},
            "Ventor's Gamble": {"price_div": 7.0},
            "Darkness Enthroned": {"price_div": 4.0},
            "Ingenuity": {"price_div": 3.0},
            "Loreweave": {"price_div": 12.0},
        }
    }
    monkeypatch.setattr(econ, "load_market_snapshot", lambda: fake_snap)
    ue._precomputed_unique_index.cache_clear()
    ue._synthesize_static_unique_cached.cache_clear()
    try:
        mb = ue.synthesize_unique_variants("Mageblood", "Belt1", _CHASE, _WEIGHTS, remaining_budget_div=1000.0)
        assert mb and all(p >= 610.0 for _it, p, _m in mb)

        morior = ue.synthesize_unique_variants(
            "Morior Invictus", "BodyArmour1", _LATE, _WEIGHTS, remaining_budget_div=500.0
        )
        assert morior and all(p >= 18.0 for _it, p, _m in morior)

        ventor = ue.synthesize_unique_variants("Ventor's Gamble", "Ring1", _LATE, _WEIGHTS, remaining_budget_div=500.0)
        assert ventor and all(p >= 7.0 for _it, p, _m in ventor)

        de = ue.synthesize_unique_variants("Darkness Enthroned", "Belt1", _LATE, _WEIGHTS, remaining_budget_div=500.0)
        assert de and all(p >= 4.0 for _it, p, _m in de)

        ing = ue.synthesize_unique_variants("Ingenuity", "Belt1", _LATE, _WEIGHTS, remaining_budget_div=500.0)
        assert ing and all(p >= 3.0 for _it, p, _m in ing)

        lw = ue.synthesize_unique_variants("Loreweave", "BodyArmour1", _LATE, _WEIGHTS, remaining_budget_div=500.0)
        assert lw and all(p >= 12.0 for _it, p, _m in lw)
    finally:
        ue._precomputed_unique_index.cache_clear()
        ue._synthesize_static_unique_cached.cache_clear()


def test_kalandras_touch_no_corrupted_variants_and_prescreen_distinct_top_k() -> None:
    kt = ue.synthesize_unique_variants("Kalandra's Touch", "Ring1", _CHASE, _WEIGHTS, remaining_budget_div=500.0)
    assert kt
    assert all(not it.is_corrupted and not it.corrupted for it, _p, _m in kt)

    res = ue.prescreen_uniques_for_slot("Helm1", _CHASE, None, _WEIGHTS, top_k=12, remaining_budget_div=500.0)
    distinct_names = {it.name for it, _p, _m in res}
    assert len(distinct_names) == 12
