"""Tests for Wave 17a economy valuation engine (`core.economy`)."""

from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest

from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je


def _affix(
    text: str,
    *,
    tier: int = 2,
    gen: str = "P",
    table: str = "Body_Armours_str_dex.json",
    mod_name: str = "TestMod",
    level: int = 75,
    is_desecrated: bool = False,
    is_essence: bool = False,
) -> im.ValidatedAffix:
    return im.ValidatedAffix(
        table=table,
        mod_name=mod_name,
        gen=gen,  # type: ignore[arg-type]
        level=level,
        families=(),
        values=(),
        text=text,
        affix_tier=tier,
        is_desecrated=is_desecrated,
        is_essence=is_essence,
    )


def _rare(
    slot: str,
    base_name: str,
    affixes: list[im.ValidatedAffix],
    *,
    name: str = "Test Rare",
    rarity: str = "Rare",
    is_corrupted: bool = False,
    corrupted_implicit_lines: tuple[str, ...] = (),
    augments: list[str] | None = None,
) -> im.LiteralItem:
    return im.LiteralItem(
        slot=slot,
        rarity=rarity,  # type: ignore[arg-type]
        name=name,
        base_name=base_name,
        ilvl=82,
        quality=20,
        affixes=affixes,
        augments=list(augments or ()),
        is_corrupted=is_corrupted,
        corrupted=is_corrupted,
        corrupted_implicit_lines=corrupted_implicit_lines,
    )


def test_drop_chance_placeholder_tables_ignored() -> None:
    lookup, is_real = econ._load_drop_chance_lookup()
    assert len(is_real) > 0
    real_count = sum(1 for k, v in is_real.items() if k == k.lower() and v)
    placeholder_count = sum(1 for k, v in is_real.items() if k == k.lower() and not v)
    assert real_count >= 15
    assert placeholder_count >= 35
    # Verify Amulets is real and placeholder tables return None
    assert is_real.get("amulets") is True
    for k, v in is_real.items():
        if k == k.lower() and not v:
            assert econ._get_real_drop_chance(f"{k}.json", "anything") is None
            break
    assert len(lookup) > 0


def test_corrupted_item_cost_odds_and_floor() -> None:
    total_empty, added_empty = econ.estimate_corrupted_item_cost_div(3.5, "Body Armours", ())
    assert total_empty == 3.5
    assert added_empty == 0.0

    total_std, added_std = econ.estimate_corrupted_item_cost_div(1.0, "Body Armours", ["(15-25)% increased Armour"])
    assert total_std >= 2.5
    assert added_std == pytest.approx(total_std - 1.0, abs=1e-4)

    total_hi, added_hi = econ.estimate_corrupted_item_cost_div(1.0, "Body Armours", ["+1 to Level of all Skill Gems"])
    assert total_hi >= 3.0
    assert total_hi > total_std
    assert added_hi == pytest.approx(total_hi - 1.0, abs=1e-4)


def test_rare_calibration_benchmarks() -> None:
    # 1. Generic 5xT2 Life + EV + 3x single Ele Res chest (2 core, 3 standard, 0 T1)
    chest = _rare(
        "BodyArmour",
        "Expert Waxed Jacket",
        [
            _affix("+120 to maximum Life", tier=2),
            _affix("90% increased Evasion Rating", tier=2),
            _affix("+38% to Fire Resistance", tier=2, gen="S"),
            _affix("+38% to Cold Resistance", tier=2, gen="S"),
            _affix("+38% to Lightning Resistance", tier=2, gen="S"),
        ],
    )
    chest_cost, chest_spec = econ.estimate_rare_item_cost_div(chest, "late")
    print(f"CALIB generic_5xT2_chest = {chest_cost:.4f} Div (spec={chest_spec:.4f})")
    assert 0.5 <= chest_cost <= 1.5
    assert chest_spec == 0.0

    # 2. 4xT2 good rare ring/boots (1 prem + 3 core, 0 T1)
    boots = _rare(
        "Boots",
        "Expert Lizardscale Boots",
        [
            _affix("30% increased Movement Speed", tier=2),
            _affix("+100 to maximum Life", tier=2),
            _affix("80% increased Evasion Rating", tier=2),
            _affix("+22% to Chaos Resistance", tier=2, gen="S"),
        ],
    )
    boots_cost, _ = econ.estimate_rare_item_cost_div(boots, "late")
    print(f"CALIB good_4xT2_boots = {boots_cost:.4f} Div")
    assert 2.0 <= boots_cost <= 4.5

    # 3. 5xT2 BiS Phys+Hybrid+Flat+AS+Crit weapon (0 T1)
    bis_wpn_late = _rare(
        "Weapon1",
        "Greatsword",
        [
            _affix("145% increased Physical Damage", tier=2),
            _affix("65% increased Physical Damage\n+120 to Accuracy Rating", tier=2),
            _affix("Adds 30 to 55 Physical Damage", tier=2),
            _affix("22% increased Attack Speed", tier=2, gen="S"),
            _affix("+3.5% to Critical Hit Chance", tier=2, gen="S"),
        ],
    )
    wpn_late_cost, _ = econ.estimate_rare_item_cost_div(bis_wpn_late, "late")
    print(f"CALIB bis_5xT2_weapon = {wpn_late_cost:.4f} Div")
    assert 7.0 <= wpn_late_cost <= 15.0

    # 4. 5xT2 +3 Skills + Spirit + Life + Crit + Rarity amulet (0 T1)
    amulet = _rare(
        "Amulet",
        "Gold Amulet",
        [
            _affix("+3 to Level of all Melee Skills", tier=2, table="Amulets.json"),
            _affix("+40 to Spirit", tier=2, table="Amulets.json"),
            _affix("+100 to maximum Life", tier=2, table="Amulets.json"),
            _affix("32% increased Critical Damage Bonus", tier=2, gen="S", table="Amulets.json"),
            _affix("22% increased Rarity of Items found", tier=2, gen="S", table="Amulets.json"),
        ],
    )
    amu_cost, _ = econ.estimate_rare_item_cost_div(amulet, "late")
    print(f"CALIB bis_5xT2_amulet = {amu_cost:.4f} Div")
    assert 7.5 <= amu_cost <= 16.0

    # 5. Chase 6-mod 2xT1 + 4xT2 BiS weapon
    bis_wpn_chase = _rare(
        "Weapon1",
        "Greatsword",
        [
            _affix("175% increased Physical Damage", tier=1),
            _affix("75% increased Physical Damage\n+170 to Accuracy Rating", tier=1),
            _affix("Adds 30 to 55 Physical Damage", tier=2),
            _affix("22% increased Attack Speed", tier=2, gen="S"),
            _affix("+3.5% to Critical Hit Chance", tier=2, gen="S"),
            _affix("+32% to Critical Damage Bonus", tier=2, gen="S"),
        ],
    )
    wpn_chase_cost, _ = econ.estimate_rare_item_cost_div(bis_wpn_chase, "chase")
    print(f"CALIB chase_6mod_2xT1_weapon = {wpn_chase_cost:.4f} Div")
    assert wpn_chase_cost >= 35.0


def test_rare_campaign_flask_early_mid_and_special_mods() -> None:
    chest = _rare("BodyArmour", "Expert Waxed Jacket", [_affix("+80 to maximum Life", tier=3)])
    assert econ.estimate_rare_item_cost_div(chest, "campaign") == (0.0, 0.0)
    assert econ.estimate_rare_item_cost_div(chest, "act4") == (0.0, 0.0)

    normal_charm = _rare("Charm1", "Ruby Charm", [], rarity="Normal")
    assert econ.estimate_rare_item_cost_div(normal_charm, "early") == (0.0, 0.0)
    assert econ.estimate_rare_item_cost_div(normal_charm, "late") == (0.0, 0.0)

    magic_flask_0 = _rare("LifeFlask1", "Ultimate Life Flask", [], rarity="Magic")
    assert econ.estimate_rare_item_cost_div(magic_flask_0, "early") == (0.0, 0.0)
    assert econ.estimate_rare_item_cost_div(magic_flask_0, "late") == (0.0, 0.0)

    magic_flask_1 = _rare(
        "LifeFlask1",
        "Ultimate Life Flask",
        [_affix("50% increased Recovery", tier=2)],
        rarity="Magic",
    )
    assert econ.estimate_rare_item_cost_div(magic_flask_1, "early") == (0.005, 0.0)
    assert econ.estimate_rare_item_cost_div(magic_flask_1, "mid") == (0.015, 0.0)
    assert econ.estimate_rare_item_cost_div(magic_flask_1, "late") == (0.05, 0.0)
    assert econ.estimate_rare_item_cost_div(magic_flask_1, "chase") == (0.125, 0.0)

    flask = _rare(
        "LifeFlask1",
        "Ultimate Life Flask",
        [_affix("50% increased Recovery", tier=2), _affix("30% reduced Charges used", tier=2, gen="S")],
        rarity="Magic",
    )
    assert econ.estimate_rare_item_cost_div(flask, "early") == (0.01, 0.0)
    assert econ.estimate_rare_item_cost_div(flask, "mid") == (0.03, 0.0)
    assert econ.estimate_rare_item_cost_div(flask, "late") == (0.10, 0.0)
    assert econ.estimate_rare_item_cost_div(flask, "chase") == (0.25, 0.0)

    early_rare = _rare(
        "BodyArmour",
        "Expert Waxed Jacket",
        [
            _affix("+80 to maximum Life", tier=2),
            _affix("60% increased Evasion Rating", tier=3),
            _affix("+40 to maximum Mana", tier=3),
        ],
    )
    e_cost, e_spec = econ.estimate_rare_item_cost_div(early_rare, "early")
    assert e_cost == pytest.approx(0.09, abs=1e-4)
    assert e_spec == 0.0

    # 9 generic 3-mod Early rares (0 T1, 1 T2 each) sum to < 1.0 Div
    nine_early_slots = [
        ("BodyArmour", "Expert Waxed Jacket"),
        ("Helmet", "Expert Hunter Hood"),
        ("Gloves", "Expert Spined Bracers"),
        ("Boots", "Expert Lizardscale Boots"),
        ("Belt", "Rawhide Belt"),
        ("Amulet", "Gold Amulet"),
        ("Ring1", "Iron Ring"),
        ("Ring2", "Ruby Ring"),
        ("Weapon1", "Greatsword"),
    ]
    nine_early_total = sum(
        econ.estimate_rare_item_cost_div(
            _rare(
                slot,
                base,
                [
                    _affix("+80 to maximum Life", tier=2),
                    _affix("60% increased Evasion Rating", tier=3),
                    _affix("+40 to maximum Mana", tier=3),
                ],
            ),
            "early",
        )[0]
        for slot, base in nine_early_slots
    )
    assert nine_early_total < 1.0

    mid_rare = _rare(
        "BodyArmour",
        "Expert Waxed Jacket",
        [
            _affix("+80 to maximum Life", tier=2),
            _affix("60% increased Evasion Rating", tier=2),
            _affix("+40 to maximum Mana", tier=3),
        ],
    )
    m_cost, m_spec = econ.estimate_rare_item_cost_div(mid_rare, "mid")
    assert m_cost == pytest.approx(0.195, abs=1e-4)
    assert m_spec == 0.0

    special_rare = _rare(
        "Amulet",
        "Gold Amulet",
        [
            _affix("+3 to Level of all Melee Skills", tier=2, table="Amulets.json", is_desecrated=True),
            _affix("+100 to maximum Life", tier=2, table="Amulets.json", mod_name="Greater Body", is_essence=True),
            _affix("80% increased Evasion Rating", tier=2, table="Amulets.json"),
            _affix("+22% to Chaos Resistance", tier=2, gen="S", table="Amulets.json"),
        ],
    )
    s_total, s_spec = econ.estimate_rare_item_cost_div(special_rare, "late")
    _, des_prem = econ._load_market_desecrated_anchors()
    _, ess_medians = econ._load_market_essence_prices()
    expected_spec = round(des_prem + ess_medians["greater"] + 0.35, 4)
    assert s_spec == pytest.approx(expected_spec, abs=1e-4)
    assert s_total > s_spec


def test_unique_pricing_no_double_count_corruption() -> None:
    u_base = im.LiteralItem(
        slot="BodyArmour",
        rarity="Unique",
        name="Cloak of Flame",
        base_name="Silk Robe",
        ilvl=82,
        quality=20,
        computed_global={"_unique_price_div": 2.0},
    )
    assert econ.estimate_unique_item_cost_div(u_base, "late") == (2.0, 0.0)

    u_corr_included = im.LiteralItem(
        slot="BodyArmour",
        rarity="Unique",
        name="Cloak of Flame",
        base_name="Silk Robe",
        ilvl=82,
        quality=20,
        is_corrupted=True,
        corrupted_implicit_lines=("+1 to Level of all Skill Gems",),
        computed_global={
            "_unique_price_div": 10.0,
            "_unique_base_price_div": 2.0,
            "_unique_price_includes_corrupt": 1.0,
        },
    )
    assert econ.estimate_unique_item_cost_div(u_corr_included, "late") == (10.0, 8.0)

    u_corr_added = im.LiteralItem(
        slot="BodyArmour",
        rarity="Unique",
        name="Cloak of Flame",
        base_name="Silk Robe",
        ilvl=82,
        quality=20,
        is_corrupted=True,
        corrupted_implicit_lines=("+1 to Level of all Skill Gems",),
        computed_global={"_unique_price_div": 2.0},
    )
    t_added, c_added = econ.estimate_unique_item_cost_div(u_corr_added, "late")
    assert t_added > 2.0
    assert c_added == pytest.approx(t_added - 2.0, abs=1e-4)

    # Live snapshot lookup takes priority over uniques_1.0.json when _unique_price_div is absent
    snap = econ.load_market_snapshot()
    live_name, live_entry = next(iter(snap["uniques"].items()))
    u_live = im.LiteralItem(
        slot="BodyArmour",
        rarity="Unique",
        name=live_name,
        base_name=live_entry.get("base_type") or "Silk Robe",
        ilvl=82,
        quality=20,
    )
    live_price, live_corr = econ.estimate_unique_item_cost_div(u_live, "late")
    assert live_price == pytest.approx(live_entry["price_div"], abs=1e-4)
    assert live_corr == 0.0

    # Explicit override wins even if item is in live snapshot
    u_override = im.LiteralItem(
        slot="BodyArmour",
        rarity="Unique",
        name=live_name,
        base_name=live_entry.get("base_type") or "Silk Robe",
        ilvl=82,
        quality=20,
        computed_global={"_unique_price_div": 42.0},
    )
    assert econ.estimate_unique_item_cost_div(u_override, "late") == (42.0, 0.0)


def test_market_snapshot_schema_and_live_prices() -> None:
    snap = econ.load_market_snapshot()
    assert snap["schema_version"] == 1
    assert snap["league"] == "Conquerors of Wraeclast"
    assert snap["snapshot_date"] == "2026-12-28"
    assert econ.MARKET_SNAPSHOT_DATE == "2026-12-28"
    assert snap["exchange_rates_to_div"]["divine"] == 1.0

    assert len(snap["lineage_supports"]) >= 80
    assert len(snap["essences"]) >= 80
    assert len(snap["runes"]) >= 140
    assert len(snap["soul_cores"]) >= 50
    assert len(snap["idols"]) >= 30
    assert len(snap["abyss"]) >= 14
    assert len(snap["omens"]) >= 35
    assert len(snap["delirium"]) >= 25
    assert len(snap["uniques"]) >= 400
    assert len(snap["unique_jewels"]) >= 10
    assert len(snap["anoint_recipes_div"]) >= 900

    assert snap["lineage_supports"]["Atziri's Communion"]["price_div"] > 50.0
    assert snap["lineage_supports"]["Dialla's Desire"]["price_div"] > 20.0
    assert snap["soul_cores"]["Raven-Touched Shard"]["price_div"] > 50.0
    assert snap["runes"]["Iron Rune"]["price_div"] < 0.2


def test_socketables_lineage_jewels_and_anoints() -> None:
    snap = econ.load_market_snapshot()
    items = {
        "BodyArmour": _rare(
            "BodyArmour",
            "Expert Waxed Jacket",
            [],
            augments=[
                "Iron Rune (Body Armour)",
                "Soul Core of Azcapa",
                "Soul Core of Tacati",
                "Rabbit Idol",
                "Abyssal Eye",
            ],
        )
    }
    assert econ.estimate_socketables_cost_div(items, "campaign") == 0.0
    expected_sock = (
        snap["runes"]["Iron Rune"]["price_div"]
        + snap["soul_cores"]["Soul Core of Azcapa"]["price_div"]
        + snap["soul_cores"]["Soul Core of Tacati"]["price_div"]
        + snap["idols"]["Rabbit Idol"]["price_div"]
        + 1.0  # Abyssal Eye fallback (not a trade-exchange entry)
    )
    sock_cost = econ.estimate_socketables_cost_div(items, "late")
    assert sock_cost == pytest.approx(expected_sock, abs=1e-4)

    skills = [
        SimpleNamespace(supports=("Rakiata's Flow", "Martial Tempo")),
        {"supports": ["Mórrigan's Insight", "Ahn's Citadel"]},
        "Oisín's Oath",
    ]
    assert econ.estimate_lineage_supports_cost_div(skills, "early") == 0.0
    lin_late = econ.estimate_lineage_supports_cost_div(skills, "late")
    expected_lin = (
        snap["lineage_supports"]["Rakiata's Flow"]["price_div"]
        + snap["lineage_supports"]["Ahn's Citadel"]["price_div"]
        + snap["lineage_supports"]["Mórrigan's Insight"]["price_div"]
        + snap["lineage_supports"]["Oisín's Oath"]["price_div"]
    )
    assert lin_late == pytest.approx(expected_lin, abs=1e-4)

    jewels = {
        "j1": je.StandardRareJewel(
            base_type="Ruby",
            socket_nid="1",
            mods=(
                je.RareJewelMod("inc_life", 5.0, "prefix", 0.5),
                je.RareJewelMod("inc_dmg", 10.0, "prefix", 0.5),
                je.RareJewelMod("crit", 10.0, "suffix", 0.5),
            ),
        ),
        "j2": je.PrismOfBeliefJewel(skill_name="Ice Strike", level_bonus=2, socket_nid="2"),
        "j3": {
            "family": "TimeLostJewel",
            "small_grants": ["a", "b"],
            "notable_grants": ["c"],
            "desecrated_mod": "of Potency",
        },
        "j4": {"family": "AgainstTheDarknessJewel"},
    }
    assert econ.estimate_jewels_cost_div(jewels, "campaign") == 0.0
    j_cost_late = econ.estimate_jewels_cost_div(jewels, "late")
    expected_atd = snap["unique_jewels"]["Against the Darkness"]["price_div"]
    # 1.2 + 22.0 (Ice Strike meta +2 via jewel_engine) + (1.5 + 3.0 + 1.5) + live ATD
    assert j_cost_late == pytest.approx(29.2 + expected_atd, abs=1e-4)

    assert econ.estimate_anoint_cost_div("123", "Overcharge", "campaign") == 0.0
    assert econ.estimate_anoint_cost_div(None, None, "late") == 0.0
    assert econ.estimate_anoint_cost_div("123", "Random Notable", "early") == 0.05
    assert econ.estimate_anoint_cost_div("123", "Random Notable", "mid") == 0.15
    assert econ.estimate_anoint_cost_div("123", "Random Notable", "late") == 0.5
    recipe_name, recipe_price = next(iter(snap["anoint_recipes_div"].items()))
    assert econ.estimate_anoint_cost_div("123", recipe_name, "late") == pytest.approx(recipe_price, abs=1e-4)


def test_build_total_cost_exact_sum_violations_and_warm_speed() -> None:
    items = {
        "BodyArmour": _rare(
            "BodyArmour",
            "Expert Waxed Jacket",
            [
                _affix("+120 to maximum Life", tier=2),
                _affix("90% increased Evasion Rating", tier=2),
                _affix("+38% to Fire Resistance", tier=2, gen="S"),
                _affix("+38% to Cold Resistance", tier=2, gen="S"),
                _affix("+38% to Lightning Resistance", tier=2, gen="S"),
            ],
            augments=["Iron Rune (Body Armour)"],
        ),
        "Amulet": im.LiteralItem(
            slot="Amulet",
            rarity="Unique",
            name="Hinekora's Sight",
            base_name="Gold Amulet",
            ilvl=82,
            quality=0,
            anoint_node="999",
            anoint_name="Random Notable",
            computed_global={"_unique_price_div": 2.5},
        ),
    }
    stage = SimpleNamespace(tier="late", budget_cap_div=10.0)
    skills = (SimpleNamespace(supports=("Rakiata's Flow",)),)
    jewels = {"j1": {"family": "PrismOfBeliefJewel", "level_bonus": 1}}

    state = SimpleNamespace(
        items=items,
        stage=stage,
        skills=skills,
        jewels=jewels,
        anoint_node="999",
        anoint_name="Random Notable",
    )

    bd = econ.estimate_build_total_cost_div(state)
    component_sum = (
        bd.rares_div
        + bd.uniques_div
        + bd.special_mods_div
        + bd.socketables_div
        + bd.lineage_div
        + bd.jewels_div
        + bd.anoint_div
    )
    assert bd.total_div == pytest.approx(component_sum, abs=1e-4)
    assert bd.budget_cap_div == 10.0
    assert bd.per_slot_cap_div is not None

    # Tight budget triggers violation
    tight = econ.estimate_build_total_cost_div(items, SimpleNamespace(tier="early", budget_cap_div=0.1))
    assert any("budget cap" in v for v in tight.violations)
    assert any("per-slot cap" in v for v in tight.violations)

    # Warm timing check (< 25 us/call on 10,000 iterations: 9 rares + 1 unique + 1 rune/slot + 2 lineage + 2 jewels + 1 anoint)
    perf_items = {
        "BodyArmour": _rare(
            "BodyArmour",
            "Expert Waxed Jacket",
            [
                _affix("+120 to maximum Life"),
                _affix("90% increased Evasion Rating"),
                _affix("+38% to Fire Resistance", gen="S"),
            ],
            augments=["Iron Rune (Body Armour)"],
        ),
        "Helmet": _rare(
            "Helmet",
            "Expert Hunter Hood",
            [
                _affix("+80 to maximum Life"),
                _affix("70% increased Evasion Rating"),
                _affix("+35% to Cold Resistance", gen="S"),
            ],
            augments=["Iron Rune (Helmet)"],
        ),
        "Gloves": _rare(
            "Gloves",
            "Expert Spined Bracers",
            [
                _affix("+70 to maximum Life"),
                _affix("18% increased Attack Speed", gen="S"),
                _affix("+30% to Lightning Resistance", gen="S"),
            ],
            augments=["Iron Rune (Gloves)"],
        ),
        "Boots": _rare(
            "Boots",
            "Expert Lizardscale Boots",
            [
                _affix("30% increased Movement Speed"),
                _affix("+90 to maximum Life"),
                _affix("+20% to Chaos Resistance", gen="S"),
            ],
            augments=["Iron Rune (Boots)"],
        ),
        "Belt": _rare(
            "Belt",
            "Rawhide Belt",
            [
                _affix("+90 to maximum Life"),
                _affix("+30% to Fire Resistance", gen="S"),
                _affix("+30% to Cold Resistance", gen="S"),
            ],
            augments=["Iron Rune (Belt)"],
        ),
        "Ring1": _rare(
            "Ring1",
            "Iron Ring",
            [
                _affix("+70 to maximum Life"),
                _affix("+35% to Fire Resistance", gen="S"),
                _affix("+10 to all Attributes", gen="S"),
            ],
            augments=["Iron Rune (Ring)"],
        ),
        "Ring2": _rare(
            "Ring2",
            "Ruby Ring",
            [
                _affix("+70 to maximum Life"),
                _affix("+35% to Cold Resistance", gen="S"),
                _affix("+10 to all Attributes", gen="S"),
            ],
            augments=["Iron Rune (Ring)"],
        ),
        "Weapon1": _rare(
            "Weapon1",
            "Greatsword",
            [
                _affix("145% increased Physical Damage"),
                _affix("Adds 30 to 55 Physical Damage"),
                _affix("22% increased Attack Speed", gen="S"),
            ],
            augments=["Iron Rune (Weapon)"],
        ),
        "Weapon2": _rare(
            "Weapon2",
            "Expert Waxed Jacket",
            [
                _affix("+80 to maximum Life"),
                _affix("+30% to Lightning Resistance", gen="S"),
                _affix("60% increased Evasion Rating"),
            ],
            augments=["Iron Rune (Weapon)"],
        ),
        "Amulet1": im.LiteralItem(
            slot="Amulet1",
            rarity="Unique",
            name="Hinekora's Sight",
            base_name="Gold Amulet",
            ilvl=82,
            quality=0,
            augments=["Iron Rune (Amulet)"],
            anoint_node="47569",
            anoint_name=None,
            computed_global={"_unique_price_div": 2.5},
        ),
    }
    perf_state = SimpleNamespace(
        items=perf_items,
        stage=SimpleNamespace(tier="late", budget_cap_div=100.0),
        skills=(SimpleNamespace(supports=("Rakiata's Flow", "Ahn's Citadel")),),
        jewels={
            "j1": je.StandardRareJewel(
                base_type="Ruby",
                socket_nid="1",
                mods=(
                    je.RareJewelMod("inc_life", 5.0, "prefix", 0.5),
                    je.RareJewelMod("inc_dmg", 10.0, "prefix", 0.5),
                    je.RareJewelMod("crit", 10.0, "suffix", 0.5),
                ),
            ),
            "j2": je.PrismOfBeliefJewel(skill_name="Ice Strike", level_bonus=2, socket_nid="2"),
        },
        anoint_node="47569",
        anoint_name=None,
    )
    for _ in range(100):
        econ.estimate_build_total_cost_div(perf_state)
    n_iters = 10000
    t0 = time.perf_counter()
    for _ in range(n_iters):
        econ.estimate_build_total_cost_div(perf_state)
    us_per_call = (time.perf_counter() - t0) * 1e6 / n_iters
    print(f"PERF warm estimate_build_total_cost_div = {us_per_call:.2f} us/call")
    max_us = 150.0 if os.environ.get("CI") else 45.0
    assert us_per_call < max_us


def test_v18_amulet1_and_anoint_node_resolution() -> None:
    snap = econ.load_market_snapshot()
    expected_price = snap["anoint_recipes_div"]["A Debt to Darkness"]

    # Case 1: Amulet1 slot holds anoint_name (no top-level state anoint)
    items_named = {
        "Amulet1": im.LiteralItem(
            slot="Amulet1",
            rarity="Unique",
            name="Hinekora's Sight",
            base_name="Gold Amulet",
            ilvl=82,
            quality=0,
            anoint_node="47569",
            anoint_name="A Debt to Darkness",
            computed_global={"_unique_price_div": 2.0},
        ),
    }
    st_named = SimpleNamespace(items=items_named, stage=SimpleNamespace(tier="late", budget_cap_div=50.0))
    assert econ.estimate_build_total_cost_div(st_named).anoint_div == pytest.approx(expected_price, abs=1e-4)

    # Case 2: Only state.anoint_node is set (anoint_name is None on both state and Amulet1)
    items_no_anoint = {
        "Amulet1": im.LiteralItem(
            slot="Amulet1",
            rarity="Unique",
            name="Hinekora's Sight",
            base_name="Gold Amulet",
            ilvl=82,
            quality=0,
            computed_global={"_unique_price_div": 2.0},
        ),
    }
    st_node_only = SimpleNamespace(
        items=items_no_anoint,
        stage=SimpleNamespace(tier="late", budget_cap_div=50.0),
        anoint_node="47569",
        anoint_name=None,
    )
    assert econ.estimate_build_total_cost_div(st_node_only).anoint_div == pytest.approx(expected_price, abs=1e-4)
    assert econ.estimate_anoint_cost_div("47569", None, "late") == pytest.approx(expected_price, abs=1e-4)


def test_v18_erian_cobble_priced_as_idol() -> None:
    assert econ._single_augment_cost("Legacy of Erian's Cobble") == 1.5
    items = {"Weapon1": _rare("Weapon1", "Greatsword", [], augments=["Legacy of Erian's Cobble"])}
    assert econ.estimate_socketables_cost_div(items, "late") == 1.5


def test_v18_unique_jewel_fallback_to_uniques_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(econ, "_load_market_unique_jewel_prices", dict)
    monkeypatch.setattr(econ, "_load_market_unique_prices", lambda: {"custom unique jewel": 12.34})
    econ._jewel_cost_cached.cache_clear()
    try:
        j = {"family": "OtherUniqueJewel", "name": "Custom Unique Jewel"}
        assert econ.estimate_jewels_cost_div([j], "late") == pytest.approx(12.34, abs=1e-4)
    finally:
        econ._jewel_cost_cached.cache_clear()


def test_v18_early_mid_rare_excludes_special_affixes_from_base() -> None:
    des_core, _ = econ._load_market_desecrated_anchors()
    _, ess_medians = econ._load_market_essence_prices()

    # 2 natural affixes (1 T2 + 1 T3) + 1 desecrated T1 + 1 essence T2
    item = _rare(
        "BodyArmour",
        "Expert Waxed Jacket",
        [
            _affix("+80 to maximum Life", tier=2),
            _affix("+40 to maximum Mana", tier=3),
            _affix("+35% to Fire Resistance", tier=1, gen="S", is_desecrated=True),
            _affix("60% increased Evasion Rating", tier=2, mod_name="Greater Evasion", is_essence=True),
        ],
    )
    expected_spec = round(des_core + ess_medians["greater"], 4)

    # Early: base = 0.02 + 0.015 * 2 + 0.025 * 1 = 0.075
    e_total, e_spec = econ.estimate_rare_item_cost_div(item, "early")
    assert e_spec == pytest.approx(expected_spec, abs=1e-4)
    assert e_total - e_spec == pytest.approx(0.075, abs=1e-4)

    # Mid: base = 0.04 + 0.025 * 2 + 0.04 * 1 = 0.13
    m_total, m_spec = econ.estimate_rare_item_cost_div(item, "mid")
    assert m_spec == pytest.approx(expected_spec, abs=1e-4)
    assert m_total - m_spec == pytest.approx(0.13, abs=1e-4)


def test_v18_per_slot_cap_includes_socketables_without_double_count() -> None:
    items = {
        "BodyArmour": _rare(
            "BodyArmour",
            "Expert Waxed Jacket",
            [_affix("+80 to maximum Life", tier=2)],
            augments=["Legacy of Erian's Cobble"],
        ),
    }
    r_total, r_spec = econ.estimate_rare_item_cost_div(items["BodyArmour"], "early")
    assert r_total < 0.2
    bd = econ.estimate_build_total_cost_div(items, SimpleNamespace(tier="early", budget_cap_div=10.0))

    assert bd.socketables_div == pytest.approx(1.5, abs=1e-4)
    assert bd.per_slot_div["BodyArmour"] == pytest.approx(r_total + 1.5, abs=1e-4)
    assert bd.rares_div == pytest.approx(r_total - r_spec, abs=1e-4)
    component_sum = (
        bd.rares_div
        + bd.uniques_div
        + bd.special_mods_div
        + bd.socketables_div
        + bd.lineage_div
        + bd.jewels_div
        + bd.anoint_div
    )
    assert bd.total_div == pytest.approx(component_sum, abs=1e-4)
    assert any("BodyArmour" in v and "per-slot cap" in v for v in bd.violations)


def test_v18_multiline_rare_affix_classification() -> None:
    assert econ._classify_rare_affix("12% increased Movement Speed\n+15% increased Movement Speed", "", "", False) == (
        "premium",
        False,
    )
    assert econ._classify_rare_affix(
        "10% increased Rarity of Items found\n12% increased Rarity of Items found", "", "", False
    ) == ("premium", False)
    assert econ._classify_rare_affix(
        "+7% to all Elemental Resistances\n+7% to all Elemental Resistances", "", "", False
    ) == ("premium", False)
    assert econ._classify_rare_affix("70% increased Physical Damage\n65% increased Physical Damage", "", "", True) == (
        "premium",
        True,
    )


def test_v18_corrupted_unknown_class_fallback_and_mutation_safety() -> None:
    # Empty or unknown item class uses conservative 1.45x fallback
    assert econ.estimate_corrupted_item_cost_div(10.0, "", ["(15-25)% increased Armour"]) == (14.5, 4.5)
    assert econ.estimate_corrupted_item_cost_div(10.0, "UnknownWidget", ["unknown implicit"]) == (14.5, 4.5)
    # Unknown line on recognized class also uses conservative 1.45x fallback
    assert econ.estimate_corrupted_item_cost_div(10.0, "Body Armours", ["totally unknown line"]) == (14.5, 4.5)
    # Recognized class + matched corrupted implicit keeps multiplicative Vaal odds (> 1.45x)
    known_total, known_added = econ.estimate_corrupted_item_cost_div(10.0, "Body Armours", ["+15% to Chaos Resistance"])
    assert known_total > 14.5
    assert known_added == pytest.approx(known_total - 10.0, abs=1e-4)

    # In-place mutation of an item must NOT return a stale cached value keyed by id(item)
    mutable_item = _rare("BodyArmour", "Expert Waxed Jacket", [_affix("+80 to maximum Life", tier=3)])
    cost_before, _ = econ.estimate_rare_item_cost_div(mutable_item, "early")
    mutable_item.affixes.append(_affix("60% increased Evasion Rating", tier=2))
    cost_after, _ = econ.estimate_rare_item_cost_div(mutable_item, "early")
    assert cost_after > cost_before
