"""Wave 21 Batch 1 tests: core parsers, 4-mod Chase rare jewels, Grand Spectrum, The Adorned, and WS3/dual-DP helpers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core.tree_graph import TreeGraph

REPO_ROOT = Path(__file__).resolve().parent.parent


def _parse(line: str, *, is_weapon: bool = False, is_armour: bool = False) -> tuple[dict[str, float], dict[str, float]]:
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    im.parse_mod_line(line, is_weapon, is_armour, loc, glob)
    return loc, glob


# ---------------------------------------------------------------------------
# 1. item_model._parse_mod_line_ops — Original Sin, augments, desecrated dual res
# ---------------------------------------------------------------------------


def test_parse_original_sin_ele_to_chaos_100():
    _, g1 = _parse("100% of Elemental Damage Converted to Chaos Damage")
    _, g2 = _parse("100% of elemental damage converted to chaos damage")
    assert g1 == {"ele_to_chaos_100": 1.0}
    assert g2 == {"ele_to_chaos_100": 1.0}


def test_parse_dropped_augments_and_desecrated_dual_res():
    cases = [
        ("50% increased Attack Damage against Rare or Unique Enemies", {"inc_attack_dmg_vs_rare_unique": 50.0}),
        ("Attacks with this Weapon Penetrate 25% Elemental Resistances", {"ele_pen_all": 25.0}),
        ("Hits with this Weapon Penetrate 20% Fire Resistance", {"fire_pen": 20.0}),
        ("Hits with this Weapon Penetrate 18% Cold Resistance", {"cold_pen": 18.0}),
        ("Hits with this Weapon Penetrate 25% Lightning Resistance", {"light_pen": 25.0}),
        ("+1 to Level of all Strike Skill Gems", {"strike_gem_lv": 1.0}),
        ("1% increased Skill Speed for each Corrupted Item Equipped", {"inc_skill_speed_per_corrupted": 1.0}),
        ("1% increased Spirit for each Corrupted Item Equipped", {"inc_spirit_per_corrupted": 1.0}),
        ("+2% to Chaos Resistance for each Corrupted Item Equipped", {"chaos_res_per_corrupted": 2.0}),
        (
            "Gain 1% of Damage as Extra Damage of a random Element per Rune Socketed in Equipped Items",
            {"extra_random_ele_per_rune": 1.0},
        ),
        (
            "Gain 1% of Damage as Extra Damage of a random Element per\nRune Socketed in Equipped Items",
            {"extra_random_ele_per_rune": 1.0},
        ),
        ("+3 to Spirit per Idol socketed in your Equipment", {"spirit_per_idol": 3.0}),
        ("Enemies you Curse take 6% increased Damage", {"cursed_enemies_inc_dmg_taken": 6.0}),
        ("+15% to Fire and Chaos Resistances", {"fire_res": 15.0, "chaos_res": 15.0}),
        ("+17% to Cold and Chaos Resistances", {"cold_res": 17.0, "chaos_res": 17.0}),
        ("+13% to Lightning and Chaos Resistances", {"light_res": 13.0, "chaos_res": 13.0}),
    ]
    for line, expected in cases:
        loc, glob = _parse(line, is_weapon=True)
        assert loc == {}, f"unexpected local stats for {line!r}: {loc}"
        assert glob == expected, f"mismatch for {line!r}: {glob} != {expected}"


def test_parse_actual_poe2db_augments_json_lines():
    aug_path = REPO_ROOT / "data" / "poe2db_1.0" / "augments_1.0.json"
    augments = json.loads(aug_path.read_text(encoding="utf-8"))["augments"]

    def _slot_line(name: str, slot: str) -> str:
        return " ".join(augments[name]["slots"][slot]["lines"])

    _, g = _parse(_slot_line("Farrul's Rune of the Hunt", "weapon"), is_weapon=True)
    assert g["inc_attack_dmg_vs_rare_unique"] == 50.0
    _, g = _parse(_slot_line("Soul Core of Topotante", "weapon"), is_weapon=True)
    assert g["ele_pen_all"] == 25.0
    _, g = _parse(_slot_line("Jiquani's Soul Core of Severing", "weapon"), is_weapon=True)
    assert g["strike_gem_lv"] == 1.0
    _, g = _parse(_slot_line("Emergent Possibility", "gloves"))
    assert g["extra_random_ele_per_rune"] == 1.0
    _, g = _parse(_slot_line("Carved Majesty", "body armour"))
    assert g["spirit_per_idol"] == 3.0
    _, g = _parse(_slot_line("Idol of Egrin", "helmet"))
    assert g["cursed_enemies_inc_dmg_taken"] == 6.0


# ---------------------------------------------------------------------------
# 2. 4-mod Chase rare jewels, Grand Spectrum, The Adorned
# ---------------------------------------------------------------------------


def _sapphire_4mod() -> je.StandardRareJewel:
    return je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid="1",
            mods=(
                je.RareJewelMod("inc_es", 15.0, "prefix"),
                je.RareJewelMod("inc_ele", 10.0, "prefix"),
                je.RareJewelMod("inc_crit_dmg", 15.0, "suffix"),
                je.RareJewelMod("mana_regen_pct", 10.0, "suffix"),
            ),
        )
    )


def test_four_mod_standard_rare_jewel_tier_gating():
    assert je.STANDARD_RARE_PUBLISHABLE_MAX_MODS == 3
    assert je.CHASE_RARE_PUBLISHABLE_MAX_MODS == 4

    j4 = _sapphire_4mod()
    assert je.validate_standard_rare_jewel_publishability(j4)
    assert je.validate_standard_rare_jewel_publishability(j4, tier="late")
    assert je.validate_standard_rare_jewel_publishability(j4, tier="chase") == []

    assert rp.validate_jewel_roll_realism(j4, "campaign")
    assert rp.validate_jewel_roll_realism(j4, "early")
    assert rp.validate_jewel_roll_realism(j4, "mid")
    assert rp.validate_jewel_roll_realism(j4, "late")
    assert rp.validate_jewel_roll_realism(j4, "chase") == []

    # 3P+1S still rejected without fracture even in chase
    bad_split = je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid="1",
            mods=(
                je.RareJewelMod("inc_es", 15.0, "prefix"),
                je.RareJewelMod("inc_ele", 10.0, "prefix"),
                je.RareJewelMod("inc_cold", 10.0, "prefix"),
                je.RareJewelMod("inc_crit_dmg", 15.0, "suffix"),
            ),
        )
    )
    assert any("illegal split" in e for e in je.validate_standard_rare_jewel_publishability(bad_split, tier="chase"))


def test_grand_spectrum_priority1_stats_limit_pricing_and_serde():
    geom = je.get_default_geometry()
    sockets = sorted(geom.regular_jewel_sockets - je.ALL_SINISTER_JEWEL_SOCKET_IDS)[:4]

    gs_r = je.GrandSpectrumJewel("ruby", sockets[0])
    gs_e = je.GrandSpectrumJewel("emerald", sockets[1])
    gs_s = je.GrandSpectrumJewel("sapphire", sockets[2])
    gs_extra = je.GrandSpectrumJewel("ruby", sockets[3])

    assert je.validate_jewel_mechanics(gs_r) == []
    assert je.validate_jewel_mechanics(gs_e) == []
    assert je.validate_jewel_mechanics(gs_s) == []
    assert je.validate_jewel_mechanics(je.GrandSpectrumJewel("diamond", sockets[0]))  # type: ignore[arg-type]

    # Exact PoE2 1.0 Priority-1 scaling: 3 socketed -> 3x per-jewel bonus
    assert je.evaluate_grand_spectrum([gs_r]) == {"inc_life": 2.0}
    assert je.evaluate_grand_spectrum([gs_r, gs_e, gs_s]) == {
        "inc_life": 6.0,
        "inc_spirit": 6.0,
        "all_ele_res": 18.0,
    }
    assert je.aggregate_jewel_loadout_stats([gs_r, gs_e, gs_s]) == {
        "inc_life": 6.0,
        "inc_spirit": 6.0,
        "all_ele_res": 18.0,
    }

    # Limit 3 total across all Grand Spectrum variants
    val_ok = je.validate_jewel_loadout([gs_r, gs_e, gs_s], "chase", sockets, geom)
    assert val_ok.valid, val_ok.errors
    val_bad = je.validate_jewel_loadout([gs_r, gs_e, gs_s, gs_extra], "chase", sockets, geom)
    assert not val_bad.valid
    assert any("exceeds Limit: 3" in e for e in val_bad.errors)

    # Campaign rejects Grand Spectrum; endgame accepts
    assert rp.validate_jewel_roll_realism(gs_r, "campaign")
    assert rp.validate_jewel_roll_realism(gs_r, "early") == []
    assert je.estimate_jewel_price_div(gs_e) > je.estimate_jewel_price_div(gs_s) > 0.0

    # Lossless serde round-trip (including optional string corrupt_implicit)
    gs_ci = je.GrandSpectrumJewel("sapphire", sockets[2], corrupt_implicit="immune_maim")
    assert je.validate_jewel_mechanics(gs_ci) == []
    assert je.deserialize_jewel_dict(je.serialize_jewel_dict(gs_ci)) == gs_ci


def test_the_adorned_priority1_roll_policy_and_corrupted_magic_boost():
    geom = je.get_default_geometry()
    sockets = sorted(geom.regular_jewel_sockets - je.ALL_SINISTER_JEWEL_SOCKET_IDS)[:4]

    # Bounds [13, 127] and drops Corrupted
    assert je.validate_jewel_mechanics(je.TheAdornedJewel(12.0, sockets[0]))
    assert je.validate_jewel_mechanics(je.TheAdornedJewel(128.0, sockets[0]))
    assert je.validate_jewel_mechanics(
        je.TheAdornedJewel(100.0, sockets[0], corrupt_implicit=je.CorruptImplicit("strength", 5.0))
    )
    assert je.validate_jewel_mechanics(je.TheAdornedJewel(70.0, sockets[0])) == []

    # Roll-policy cap: chase cap 0.80 -> 13 + 0.80 * 114 = 104.2
    assert rp.validate_jewel_roll_realism(je.TheAdornedJewel(104.0, sockets[0]), "chase") == []
    assert rp.validate_jewel_roll_realism(je.TheAdornedJewel(105.0, sockets[0]), "chase")
    # early cap 0.55 -> 13 + 0.55 * 114 = 75.7
    assert rp.validate_jewel_roll_realism(je.TheAdornedJewel(75.0, sockets[0]), "early") == []
    assert rp.validate_jewel_roll_realism(je.TheAdornedJewel(76.0, sockets[0]), "early")
    assert rp.validate_jewel_roll_realism(je.TheAdornedJewel(50.0, sockets[0]), "campaign")

    # Limit 1
    adorned = je.TheAdornedJewel(100.0, sockets[0])
    adorned_cult = je.TheAdornedJewel(
        100.0,
        sockets[0],
        rare_effect_pct=20.0,
        is_cultivated=True,
        cultivated_penalty_key="reduced_armour",
        cultivated_penalty_value=10.0,
    )
    val_dup = je.validate_jewel_loadout([adorned, je.TheAdornedJewel(50.0, sockets[1])], "chase", sockets, geom)
    assert not val_dup.valid
    assert any("exceeds Limit: 1" in e for e in val_dup.errors)

    # Cultivated rare_effect_pct range [3, 29], integer enforcement, penalty bounds [-30, 30], and roll-policy cap
    assert je.validate_jewel_mechanics(
        je.TheAdornedJewel(
            70.0, sockets[0], rare_effect_pct=2.0, is_cultivated=True, cultivated_penalty_key="reduced_armour"
        )
    )
    assert je.validate_jewel_mechanics(
        je.TheAdornedJewel(
            70.0, sockets[0], rare_effect_pct=30.0, is_cultivated=True, cultivated_penalty_key="reduced_armour"
        )
    )
    assert je.validate_jewel_mechanics(je.TheAdornedJewel(70.5, sockets[0]))
    assert je.validate_jewel_mechanics(
        je.TheAdornedJewel(
            70.0, sockets[0], rare_effect_pct=16.5, is_cultivated=True, cultivated_penalty_key="reduced_armour"
        )
    )
    assert rp.validate_jewel_roll_realism(
        je.TheAdornedJewel(
            100.0, sockets[0], rare_effect_pct=24.0, is_cultivated=True, cultivated_penalty_key="reduced_armour"
        ),
        "chase",
    )

    # Magic vs Cultivated Rare exclusivity: base Adorned boosts ONLY Corrupted Magic; cultivated boosts ONLY Corrupted Rare
    cm = je.StandardRareJewel(
        base_type="Sapphire",
        socket_nid=sockets[1],
        is_corrupted=True,
        mods=(
            je.RareJewelMod("inc_es", 15.0, "prefix", 0.5),
            je.RareJewelMod("inc_crit_dmg", 15.0, "suffix", 0.5),
        ),
    )
    um = je.StandardRareJewel(
        base_type="Sapphire",
        socket_nid=sockets[2],
        is_corrupted=False,
        mods=(je.RareJewelMod("inc_ele", 10.0, "prefix", 0.5),),
    )
    cr3 = je.StandardRareJewel(
        base_type="Sapphire",
        socket_nid=sockets[3],
        is_corrupted=True,
        mods=(
            je.RareJewelMod("inc_cold", 10.0, "prefix", 0.5),
            je.RareJewelMod("inc_ele", 10.0, "prefix", 0.5),
            je.RareJewelMod("mana_regen_pct", 10.0, "suffix", 0.5),
        ),
    )
    assert je.is_corrupted_magic_jewel(cm) is True
    assert je.is_corrupted_magic_jewel(um) is False
    assert je.is_corrupted_magic_jewel(cr3) is False
    assert je.is_corrupted_rare_jewel(cr3) is True
    assert je.is_corrupted_rare_jewel(cm) is False
    assert je.is_corrupted_rare_jewel(um) is False

    stats_magic = je.aggregate_jewel_loadout_stats([adorned, cm, um, cr3])
    assert stats_magic["inc_es"] == pytest.approx(30.0)  # 15 * 2.0 (Corrupted Magic)
    assert stats_magic["inc_crit_dmg"] == pytest.approx(30.0)  # 15 * 2.0 (Corrupted Magic)
    assert stats_magic["inc_ele"] == pytest.approx(20.0)  # 10 (uncorrupted) + 10 * 1.0 (rare NOT boosted by base)
    assert stats_magic["inc_cold"] == pytest.approx(10.0)

    stats_cult = je.aggregate_jewel_loadout_stats([adorned_cult, cm, um, cr3])
    assert stats_cult["inc_es"] == pytest.approx(15.0)  # Magic NOT boosted by cultivated
    assert stats_cult["inc_ele"] == pytest.approx(22.0)  # 10 (uncorrupted) + 10 * 1.2 (Corrupted Rare)
    assert stats_cult["inc_cold"] == pytest.approx(12.0)  # 10 * 1.2
    assert stats_cult["mana_regen_pct"] == pytest.approx(12.0)  # 10 * 1.2
    assert stats_cult["inc_armour"] == pytest.approx(-10.0)  # cultivated penalty

    # Serde round-trips base & cultivated TheAdornedJewel and StandardRareJewel.is_corrupted
    assert je.deserialize_jewel_dict(je.serialize_jewel_dict(adorned)) == adorned
    assert je.deserialize_jewel_dict(je.serialize_jewel_dict(adorned_cult)) == adorned_cult
    assert je.deserialize_jewel_dict(je.serialize_jewel_dict(cm)) == cm
    assert je.estimate_jewel_price_div(je.TheAdornedJewel(100.0, sockets[0])) > je.estimate_jewel_price_div(
        je.TheAdornedJewel(20.0, sockets[0])
    )
    assert je.estimate_jewel_price_div(adorned_cult) >= 80.0


# ---------------------------------------------------------------------------
# 3. exact_tree_solver: ws3 tracking + seed_ws_split_from_dual_dp
# ---------------------------------------------------------------------------


def _branch_graph() -> TreeGraph:
    # 0 -- 1 -- 2 -- 3 (clear branch)
    #       \-- 4 -- 5 (boss branch)
    #        \- 6 (ws3 branch)
    tg = TreeGraph.__new__(TreeGraph)
    tg.adj = {
        "0": ("1",),
        "1": ("0", "2", "4", "6"),
        "2": ("1", "3"),
        "3": ("2",),
        "4": ("1", "5"),
        "5": ("4",),
        "6": ("1",),
    }
    tg.eff_nodes = {nid: {"name": f"N{nid}", "stats": []} for nid in tg.adj}
    tg.unlock_prereqs = {}
    tg.is_legal_allocation = lambda _s: True  # type: ignore[method-assign]
    return tg


def test_seed_ws_split_from_dual_dp_connected_and_disjoint():
    tg = _branch_graph()
    cw = {"1": 10.0, "2": 10.0, "3": 20.0, "4": 1.0, "5": 1.0, "6": 0.0}
    bw = {"1": 10.0, "2": 1.0, "3": 1.0, "4": 10.0, "5": 20.0, "6": 0.0}

    shared, ws1, ws2 = ets.seed_ws_split_from_dual_dp(
        tg,
        "0",
        cw,
        bw,
        total_budget=3,
        max_ws_points=2,
    )
    sh, w1, w2 = set(shared), set(ws1), set(ws2)
    assert sh == {"1"}
    assert w1 == {"2", "3"}
    assert w2 == {"4", "5"}
    assert not (sh & w1) and not (sh & w2) and not (w1 & w2)
    assert len(w1) <= 2 and len(w2) <= 2
    assert len(sh) + max(len(w1), len(w2)) <= 3
    assert ets._connected_component(sh | w1 | {"0"}, "0", tg.adj) == sh | w1 | {"0"}
    assert ets._connected_component(sh | w2 | {"0"}, "0", tg.adj) == sh | w2 | {"0"}


def test_solve_ws_split_exact_ws3_backward_compat_and_preservation():
    tg = _branch_graph()

    def _eval_split(sh, w1, w2):
        s1 = set(sh) | set(w1)
        s2 = set(sh) | set(w2)
        clr = 10.0 * ("1" in s1) + 10.0 * ("2" in s1) + 10.0 * ("3" in s1)
        boss = 10.0 * ("1" in s2) + 10.0 * ("4" in s2) + 10.0 * ("5" in s2)
        return clr + boss, {}

    # Default allow_ws3=False leaves ws3_nodes empty
    res_default = ets.solve_ws_split_exact(
        ["1", "2", "4"],
        tg,
        "0",
        _eval_split,
        clear_node_weights={"2": 10.0, "3": 10.0},
        boss_node_weights={"4": 10.0, "5": 10.0},
    )
    assert res_default.ws3_nodes == []

    # allow_ws3=True preserves ws3_nodes disjoint from shared/ws1/ws2 and connected via shared
    res_ws3 = ets.solve_ws_split_exact(
        ["1", "2", "4"],
        tg,
        "0",
        _eval_split,
        ws3_nodes=["6"],
        allow_ws3=True,
        clear_node_weights={"2": 10.0, "3": 10.0},
        boss_node_weights={"4": 10.0, "5": 10.0},
        max_ws_points=2,
    )
    assert res_ws3.ws3_nodes == ["6"]
    sh, w1, w2, w3 = (
        set(res_ws3.shared_nodes),
        set(res_ws3.ws1_nodes),
        set(res_ws3.ws2_nodes),
        set(res_ws3.ws3_nodes),
    )
    assert not (w3 & sh) and not (w3 & w1) and not (w3 & w2)
    assert ets._connected_component(sh | w3 | {"0"}, "0", tg.adj) == sh | w3 | {"0"}
