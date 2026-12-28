"""Focused tests for v14 core/item_model.py and core/roll_policy.py upgrades."""

from __future__ import annotations

import json
import math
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
# 1. Classes, handedness exports, MOD_TABLE_COMPATIBILITY, Talismans duplicates
# ---------------------------------------------------------------------------


def test_bucklers_and_weapon_handedness_exports() -> None:
    assert "Bucklers" in im.ARMOUR_CLASSES
    assert im.TWO_HAND_WEAPON_CLASSES == frozenset(
        {
            "Two Hand Swords",
            "Two Hand Axes",
            "Two Hand Maces",
            "Quarterstaves",
            "Bows",
            "Crossbows",
            "Staves",
            "Talismans",
        }
    )
    assert im.ONE_HAND_WEAPON_CLASSES == frozenset(
        {
            "One Hand Swords",
            "One Hand Axes",
            "One Hand Maces",
            "Daggers",
            "Claws",
            "Flails",
            "Spears",
            "Wands",
            "Sceptres",
        }
    )


def test_mod_table_compatibility_shields_quivers_talismans() -> None:
    assert im.MOD_TABLE_COMPATIBILITY["Shields_str"] == ("Shields", "str")
    assert im.MOD_TABLE_COMPATIBILITY["Shields_str_dex"] == ("Shields", "str_dex")
    assert im.MOD_TABLE_COMPATIBILITY["Shields_str_int"] == ("Shields", "str_int")
    assert im.MOD_TABLE_COMPATIBILITY["Quivers"] == ("Quivers", None)
    assert im.MOD_TABLE_COMPATIBILITY["Talismans"] == ("Talismans", None)


def test_load_mod_table_preserves_talismans_duplicate_champion() -> None:
    tbl = im.load_mod_table("Talismans")
    matching = {k: v for k, v in tbl.items() if k.startswith("of the Champion")}
    assert len(matching) == 2
    fams = {tuple(v.get("ModFamilyList", [])) for v in matching.values()}
    assert ("GloryOnKill",) in fams
    assert ("LocalStunDamageIncrease",) in fams


# ---------------------------------------------------------------------------
# 2. Augment metadata, fail-closed partial parsing & sub-slot compatibility
# ---------------------------------------------------------------------------


def test_augment_metadata_and_legacy_of_quill_rain_full_parse() -> None:
    data = im.load_all_augments_data()
    qkey = "Legacy of Quill Rain (Bow)"
    assert qkey in data
    q = data[qkey]
    assert q.slot_type == "bow"
    assert q.aug_type == "Rune"
    assert q.limit == 1
    assert q.limit_id == "AldursLegacyLimit1"
    assert q.level_req == 65
    assert q.can_socket_in_unique is True
    assert q.bonded_lines == ("70% increased Arrow Speed",)
    assert q.unparsed_lines == ()
    assert q.effects["local_aps_pct"] == pytest.approx(50.0)
    assert q.effects["less_attack_dmg_pct"] == pytest.approx(20.0)


def test_partial_multiline_augment_fails_closed(tmp_path: Path) -> None:
    aug_file = tmp_path / "augments_partial.json"
    aug_file.write_text(
        json.dumps(
            {
                "augments": {
                    "Partial Test Rune": {
                        "name": "Partial Test Rune",
                        "slots": {
                            "weapon": {
                                "type": "Rune",
                                "limit": 1,
                                "limit_id": None,
                                "local_mod": False,
                                "level_req": 10,
                                "can_socket_in_unique": True,
                                "lines": [
                                    "20% increased Physical Damage",
                                    "Some completely unparseable downside line",
                                ],
                                "bonded_lines": [],
                            }
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    loaded = im.load_all_augments_data(aug_file)
    p = loaded["Partial Test Rune (Weapon)"]
    assert p.effects == {}
    assert p.unparsed_lines == ("Some completely unparseable downside line",)


def test_augment_subslot_compatibility(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    aug_file = tmp_path / "augments_slots.json"
    aug_file.write_text(
        json.dumps(
            {
                "augments": {
                    "Caster Test Rune": {
                        "name": "Caster Test Rune",
                        "slots": {"caster": {"type": "Rune", "lines": ["10% increased Spell Damage"]}},
                    },
                    "Trap Test Rune": {
                        "name": "Trap Test Rune",
                        "slots": {"trap": {"type": "Rune", "lines": ["10% increased Damage"]}},
                    },
                    "Sword Test Rune": {
                        "name": "Sword Test Rune",
                        "slots": {"sword": {"type": "Rune", "lines": ["10% increased Physical Damage"]}},
                    },
                    "Targe Test Rune": {
                        "name": "Targe Test Rune",
                        "slots": {"targe": {"type": "Rune", "lines": ["+10% to Fire Resistance"]}},
                    },
                    "Crest Test Rune": {
                        "name": "Crest Test Rune",
                        "slots": {"crest shield": {"type": "Rune", "lines": ["+10% to Cold Resistance"]}},
                    },
                    "Tower Test Rune": {
                        "name": "Tower Test Rune",
                        "slots": {"tower shield": {"type": "Rune", "lines": ["+10% to Lightning Resistance"]}},
                    },
                    "Buckler Test Rune": {
                        "name": "Buckler Test Rune",
                        "slots": {"buckler": {"type": "Rune", "lines": ["+10% to Chaos Resistance"]}},
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    custom = im.load_all_augments_data(aug_file)
    monkeypatch.setattr(im, "load_all_augments_data", lambda path=None: custom)

    # caster ONLY matches Wands, Staves, Sceptres (NEVER Foci!)
    for cls in ("Wands", "Staves", "Sceptres"):
        im.validate_augment_slot_compatibility("Caster Test Rune (Caster)", cls)
    for cls in ("Foci", "Daggers", "Bows"):
        with pytest.raises(ValueError, match="incompatible"):
            im.validate_augment_slot_compatibility("Caster Test Rune (Caster)", cls)

    # weapon ONLY matches martial weapons
    im.validate_augment_slot_compatibility("Iron Rune (Weapon)", "Daggers")
    for cls in ("Wands", "Staves", "Sceptres"):
        with pytest.raises(ValueError, match="incompatible"):
            im.validate_augment_slot_compatibility("Iron Rune (Weapon)", cls)

    # sword matches 1H and 2H swords only
    im.validate_augment_slot_compatibility("Sword Test Rune (Sword)", "One Hand Swords")
    im.validate_augment_slot_compatibility("Sword Test Rune (Sword)", "Two Hand Swords")
    with pytest.raises(ValueError, match="incompatible"):
        im.validate_augment_slot_compatibility("Sword Test Rune (Sword)", "Daggers")

    # shield sub-slots via base_item ar/ev/es
    tower = im.BaseItemDef("Tower", "Shields", 1, base_armour=100.0)
    targe = im.BaseItemDef("Targe", "Shields", 1, base_armour=50.0, base_evasion=50.0)
    crest = im.BaseItemDef("Crest", "Shields", 1, base_armour=50.0, base_es=20.0)
    buckler = im.BaseItemDef("Buckler", "Bucklers", 1, base_evasion=100.0)

    im.validate_augment_slot_compatibility("Tower Test Rune (Tower Shield)", "Shields", base_item=tower)
    im.validate_augment_slot_compatibility("Targe Test Rune (Targe)", "Shields", base_item=targe)
    im.validate_augment_slot_compatibility("Crest Test Rune (Crest Shield)", "Shields", base_item=crest)
    im.validate_augment_slot_compatibility("Buckler Test Rune (Buckler)", "Bucklers", base_item=buckler)
    with pytest.raises(ValueError, match="incompatible"):
        im.validate_augment_slot_compatibility("Targe Test Rune (Targe)", "Shields", base_item=tower)
    with pytest.raises(ValueError, match="incompatible"):
        im.validate_augment_slot_compatibility("Buckler Test Rune (Buckler)", "Shields", base_item=tower)

    # trap rejects cleanly on non-Trap equipment
    for cls in ("Body Armours", "Bows", "Wands", "Foci"):
        with pytest.raises(ValueError, match="trap"):
            im.validate_augment_slot_compatibility("Trap Test Rune (Trap)", cls)


# ---------------------------------------------------------------------------
# 3. parse_mod_line fixes: reduced AS/MS, Morior 10x, unique mechanics, extra_*
# ---------------------------------------------------------------------------


def test_parse_reduced_as_ms_polarity_and_extra_scope() -> None:
    _, g_as = _parse("10% reduced Attack Speed", is_weapon=False)
    assert g_as["inc_as"] == pytest.approx(-10.0)
    assert "attack_speed" not in g_as

    _, g_ms = _parse("12% reduced Movement Speed")
    assert g_ms["inc_ms"] == pytest.approx(-12.0)
    assert "move_speed" not in g_ms

    _, g_phys_extra = _parse("Gain 25% of Physical Damage as Extra Fire Damage")
    assert g_phys_extra == {"extra_phys_fire": 25.0}

    _, g_ele_extra = _parse("Gain 10% of Elemental Damage as Extra Cold Damage")
    assert g_ele_extra == {"extra_ele_cold": 10.0}

    _, g_all_extra = _parse("Gain 15% of Damage as Extra Chaos Damage")
    assert g_all_extra == {"extra_chaos": 15.0}


def test_morior_invictus_all_10_per_socket_lines_expanded() -> None:
    lines = [
        "+6 to all Attributes per Socket filled",
        "+9% to all Elemental Resistances per Socket filled",
        "+50 to maximum Life per Socket filled",
        "+55 to maximum Mana per Socket filled",
        "+12% to Chaos Resistance per Socket filled",
        "10% increased Global Armour, Evasion and Energy Shield per Socket filled",
        "10 Life Regeneration per second per Socket filled",
        "Hits against you have 18% reduced Critical Damage Bonus per Socket filled",
        "+12 to Spirit per Socket filled",
        "+80 to Stun Threshold per Socket filled",
        "10% increased Rarity of Items found per Socket filled",
    ]
    chest = im.build_unique(
        slot="BodyArmour1",
        name="Morior Invictus",
        base_name="Abyssal Cuirass",
        ilvl=80,
        unique_lines=lines,
        augments=["Greater Body Rune", "Soul Core of Tacati"],
    )
    g = chest.computed_global
    # 2 sockets filled -> each per-socket mod expanded x2 (plus Greater Body Rune +75 life and Tacati +13 chaos_res)
    assert g["str"] == pytest.approx(12.0)
    assert g["dex"] == pytest.approx(12.0)
    assert g["int"] == pytest.approx(12.0)
    assert g["fire_res"] == pytest.approx(18.0)
    assert g["cold_res"] == pytest.approx(18.0)
    assert g["light_res"] == pytest.approx(18.0)
    assert g["flat_life"] == pytest.approx(75.0 + 100.0)
    assert g["flat_mana"] == pytest.approx(110.0)
    assert g["chaos_res"] == pytest.approx(13.0 + 24.0)
    assert g["inc_armour"] == pytest.approx(20.0)
    assert g["inc_evasion"] == pytest.approx(20.0)
    assert g["inc_es"] == pytest.approx(20.0)
    assert g["life_regen_flat"] == pytest.approx(20.0)
    assert g["reduced_crit_dmg_taken"] == pytest.approx(36.0)
    assert g["spirit"] == pytest.approx(24.0)
    assert g["stun_threshold"] == pytest.approx(160.0)
    assert g["item_rarity"] == pytest.approx(20.0)


def test_parse_new_unique_lines() -> None:
    _, g = _parse("20% reduced maximum Life")
    assert g["inc_life"] == -20.0

    _, g = _parse("30% reduced Global Armour, Evasion and Energy Shield")
    assert g == {"inc_armour": -30.0, "inc_evasion": -30.0, "inc_es": -30.0}

    _, g = _parse("Skills have -1.5 seconds to Cooldown")
    assert g["flat_cd_s"] == pytest.approx(-1.5)

    _, g = _parse("200% increased bonuses gained from Equipped Quiver")
    assert g["widowhail_quiver_eff_pct"] == 200.0

    _, g = _parse("35% more maximum Physical Attack Damage")
    assert g["ryslatha_more_max_phys_pct"] == 35.0
    _, g = _parse("30% less minimum Physical Attack Damage")
    assert g["ryslatha_less_min_phys_pct"] == 30.0

    _, g = _parse("Enemies take 18% increased Damage for each Elemental Ailment type among your Ailments on them")
    assert g["yoke_inc_dmg_per_ailment"] == 18.0
    _, g = _parse("35% reduced Duration of Ignite, Shock and Chill on Enemies")
    assert g["reduced_ele_ailment_dur_pct"] == 35.0

    _, g = _parse("15% of Non-Fire Damage is taken as Fire damage")
    assert g["non_fire_taken_as_fire_pct"] == 15.0
    _, g = _parse("Enemies in your Presence have -25% to Fire Resistance")
    assert g["presence_enemy_fire_res"] == -25.0
    _, g = _parse("Avatar of Fire")
    assert g["avatar_of_fire"] == 1.0

    _, g = _parse("10% of Damage taken bypasses Energy Shield")
    assert g["dmg_bypasses_es_pct"] == 10.0

    _, g = _parse("Gain 5% of maximum Mana as Extra maximum Energy Shield")
    assert g["mana_as_extra_es_pct"] == 5.0

    _, g = _parse("Your Critical Hit Chance cannot be Rerolled")
    assert g["cannot_reroll_crit"] == 1.0

    _, g = _parse("40% of Physical damage from Hits taken as Lightning damage")
    assert g["phys_taken_as_light"] == 40.0

    _, g = _parse("50% of Damage is taken from Mana before Life")
    assert g["mom_pct"] == 50.0

    _, g = _parse("Armour is increased by Uncapped Fire Resistance")
    assert g["uncapped_fire_res_to_armour"] == 1.0
    _, g = _parse("Energy Shield is increased by Uncapped Cold Resistance")
    assert g["uncapped_cold_res_to_es"] == 1.0
    _, g = _parse("Evasion Rating is increased by Uncapped Lightning Resistance")
    assert g["uncapped_light_res_to_evasion"] == 1.0
    _, g = _parse("Elemental Ailment Threshold is increased by Uncapped Chaos Resistance")
    assert g["uncapped_chaos_res_to_ailment_thresh"] == 1.0

    _, g = _parse("Every Rage also grants 1 to 3 Added Physical Damage to Melee Attacks")
    assert g["abyssus_phys_min_per_rage"] == 1.0
    assert g["abyssus_phys_max_per_rage"] == 3.0
    _, g = _parse("Every Rage also grants 1% increased physical Damage Taken")
    assert g["abyssus_inc_phys_taken_per_rage"] == 1.0
    _, g = _parse("Every Rage also grants 1 Life gained per enemy killed")
    assert g["abyssus_life_on_kill_per_rage"] == 1.0

    _, g = _parse("40% increased Spell Damage")
    assert g["inc_spell"] == 40.0

    loc_lr, glob_lr = _parse("25% increased Light Radius")
    assert loc_lr == {} and glob_lr == {}


# ---------------------------------------------------------------------------
# 4. finalize_item local augment routing & Kalandra's Touch metadata mirroring
# ---------------------------------------------------------------------------


def test_finalize_item_routes_local_augments_to_local(monkeypatch: pytest.MonkeyPatch) -> None:
    custom = {
        **im.AUGMENTS,
        "Local Test Wep Rune": im.AugmentDef(
            name="Local Test Wep Rune",
            slot_type="weapon",
            text="",
            effects={"local_aps_pct": 10.0, "local_crit_flat": 1.5, "local_phys_pct": 20.0},
        ),
        "Local Test Arm Rune": im.AugmentDef(
            name="Local Test Arm Rune",
            slot_type="armour",
            text="",
            effects={"local_ar_flat": 100.0, "local_ev_flat": 50.0, "local_es_flat": 25.0},
        ),
    }
    monkeypatch.setattr(im, "load_all_augments_data", lambda path=None: custom)

    wep = im.build_unique(
        slot="Weapon1",
        name="Test Blade",
        base_name="Temporal Blade",
        ilvl=76,
        unique_lines=[],
        augments=["Local Test Wep Rune"],
        quality=0,
    )
    assert wep.computed_local["aps"] == pytest.approx(1.40 * 1.10, abs=0.002)
    assert wep.computed_local["crit_chance"] == pytest.approx(8.5)
    assert "local_aps_pct" not in wep.computed_global
    assert "local_crit_flat" not in wep.computed_global
    assert "local_phys_pct" not in wep.computed_global

    arm = im.build_unique(
        slot="BodyArmour1",
        name="Test Plate",
        base_name="Abyssal Cuirass",
        ilvl=73,
        unique_lines=[],
        augments=["Local Test Arm Rune"],
        quality=0,
    )
    assert arm.computed_local["armour"] == pytest.approx(670.0)
    assert arm.computed_local["evasion"] == pytest.approx(50.0)
    assert arm.computed_local["es"] == pytest.approx(25.0)
    assert "local_ar_flat" not in arm.computed_global
    assert "local_ev_flat" not in arm.computed_global
    assert "local_es_flat" not in arm.computed_global


def test_kalandras_touch_mirrors_ignoring_underscore_metadata() -> None:
    r1 = im.build_unique(
        slot="Ring1",
        name="Test Ring",
        base_name="Ring",
        ilvl=75,
        unique_lines=["+50 to maximum Life", "+20% to Fire Resistance"],
        quality=0,
    )
    r1.computed_global["_unique_price_div"] = 5.0

    kt = im.make_kalandras_touch(slot="Ring2")
    kt.computed_global["_unique_price_div"] = 40.0
    kt.computed_global["_unique_is_cultivated"] = 0.0

    agg = im.aggregate_loadout([r1, kt])
    assert agg.global_stats["flat_life"] == pytest.approx(100.0)
    assert agg.global_stats["fire_res"] == pytest.approx(40.0)
    # Metadata must NOT be doubled by mirroring
    assert agg.global_stats["_unique_price_div"] == pytest.approx(45.0)


# ---------------------------------------------------------------------------
# 5. roll_policy guards: NaN/inf/negative, campaign cap, Cultivated dedup, dual-attr
# ---------------------------------------------------------------------------


def test_roll_policy_nan_inf_negative_and_campaign_cap() -> None:
    assert rp.unique_roll_cap_for_tier("campaign") == pytest.approx(0.50)

    camp_errs = rp.validate_unique_variant_policy(
        "campaign",
        name="Test Unique",
        price_div=0.1,
        roll_positions=(0.60,),
    )
    assert any("0.50" in e for e in camp_errs)

    bad_errs = rp.validate_unique_variant_policy(
        "late",
        name="Bad Unique",
        price_div=math.nan,
        roll_positions=(math.inf, -0.1),
    )
    assert any("price_div" in e for e in bad_errs)
    assert any("roll[0]" in e for e in bad_errs)
    assert any("roll[1]" in e for e in bad_errs)


def test_roll_policy_cultivated_late_single_price_violation() -> None:
    errs = rp.validate_unique_variant_policy(
        "late",
        name="Expensive Cultivated",
        price_div=30.0,
        is_cultivated=True,
    )
    price_errs = [e for e in errs if "exceeds late per-slot cap" in e]
    assert len(price_errs) == 1


def test_count_rare_explicit_attr_points_dual_attributes() -> None:
    s, d, i, tot = rp.count_rare_explicit_attr_points(
        [
            "+20 to Strength and Dexterity",
            "+15 to Strength and Intelligence",
            "+10 to Dexterity and Intelligence",
            "+5 to all Attributes",
        ]
    )
    assert (s, d, i, tot) == (40, 35, 30, 105)
