"""Unit tests for Wave v20h Worker 1 core mana and movement-speed fixes."""

from __future__ import annotations

import json

import pytest

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_parser as tp


def _tree_nodes() -> dict[str, dict]:
    with open("data/reference/tree-1.0.0.json", encoding="utf-8") as f:
        return json.load(f)["nodes"]


def test_leech_sustain_ledger_rate_mult() -> None:
    """LeechSustainLedger applies PoB2 duration = 1 / max(0.01, mult) and rate = amt / duration."""
    common = {
        "pool_max": 1000.0,
        "start_pool": 200.0,
        "leech_pct": 0.08,
        "leech_amount_mult": 1.0,
        "monster_level": 82,
    }
    led_base = sc.LeechSustainLedger(**common, leech_rate_mult=1.0)
    led_fast = sc.LeechSustainLedger(**common, leech_rate_mult=1.10)
    led_slow = sc.LeechSustainLedger(**common, leech_rate_mult=0.80)

    _, rate_base = led_base.on_hit(0.0, total_hit=10_000.0, eligible_hit=10_000.0)
    _, rate_fast = led_fast.on_hit(0.0, total_hit=10_000.0, eligible_hit=10_000.0)
    _, rate_slow = led_slow.on_hit(0.0, total_hit=10_000.0, eligible_hit=10_000.0)

    assert rate_fast == pytest.approx(rate_base / (1.0 / 1.10))
    assert rate_slow == pytest.approx(rate_base / (1.0 / 0.80))
    assert led_fast._active_leeches[0][0] == pytest.approx(1.0 / 1.10)
    assert led_slow._active_leeches[0][0] == pytest.approx(1.0 / 0.80)

    # Clamped floor at 0.01 avoids division by zero / infinite duration
    led_clamped = sc.LeechSustainLedger(**common, leech_rate_mult=0.0)
    _, rate_clamped = led_clamped.on_hit(0.0, total_hit=10_000.0, eligible_hit=10_000.0)
    assert led_clamped._active_leeches[0][0] == pytest.approx(100.0)
    assert rate_clamped == pytest.approx(rate_base * 0.01)


def test_item_model_mana_mod_parsing() -> None:
    """item_model.parse_mod_line separates % mana on kill, leech speed, and attack/mana cost efficiency."""
    g_mok_pct: dict[str, float] = {}
    im.parse_mod_line("Recover 4% of maximum Mana on Kill", False, False, {}, g_mok_pct)
    assert g_mok_pct == {"mana_on_kill_pct": 4.0}

    g_mok_flat: dict[str, float] = {}
    im.parse_mod_line("Gain 15 Mana per enemy killed", False, False, {}, g_mok_flat)
    assert g_mok_flat == {"mana_on_kill": 15.0}

    g_faster: dict[str, float] = {}
    im.parse_mod_line("Leech Mana 10% faster", False, False, {}, g_faster)
    assert g_faster == {"mana_leech_speed_pct": 10.0}

    g_slower: dict[str, float] = {}
    im.parse_mod_line("Leech Mana 20% slower", False, False, {}, g_slower)
    assert g_slower == {"mana_leech_speed_pct": -20.0}

    g_atk_ce: dict[str, float] = {}
    im.parse_mod_line("12% increased Cost Efficiency of Attacks", False, False, {}, g_atk_ce)
    assert g_atk_ce == {"attack_cost_efficiency": 12.0}

    g_dodge_ce: dict[str, float] = {}
    im.parse_mod_line(
        "15% increased Mana Cost Efficiency if you haven't Dodge Rolled Recently", False, False, {}, g_dodge_ce
    )
    assert g_dodge_ce == {"mana_cost_eff": 15.0}


def test_tree_parser_and_passive_stat_bridge_mana_fixes() -> None:
    """Tree parser + bridge separate % mana on kill, conditional Fortified Flask MoM, and Well of Power."""
    nodes = _tree_nodes()
    prof = tp.BuildArchetypeProfile(uses_mana=True, uses_power_charges=True)

    # 15829 Siphon: Recover 2% of maximum Mana on Kill
    siphon_p = tp.parse_single_node("15829", nodes["15829"], prof)
    assert siphon_p.clear.get("mana_on_kill_pct") == 2.0
    assert "mana_on_kill" not in siphon_p.clear
    siphon_d: dict[str, float] = {}
    psb.project_parsed_node_buckets(siphon_p, siphon_d)
    assert siphon_d.get("mana_on_kill_pct") == 2.0
    assert "mana_on_kill" not in siphon_d

    # Flat mana on kill stays distinct
    flat_p = tp.parse_single_node("flat_mok", {"name": "Flat MoK", "stats": ["Gain 5 Mana on Kill"]}, prof)
    assert flat_p.clear.get("mana_on_kill") == 5.0
    assert "mana_on_kill_pct" not in flat_p.clear

    # 29875 Fortified Flask: conditional on Mana Flask usage, NOT unconditional mom_pct
    ff_p = tp.parse_single_node("29875", nodes["29875"], prof)
    assert ff_p.conditionals.get("fortified_flask_mom_pct") == 20.0
    assert "mom_pct" not in ff_p.defence
    ff_d: dict[str, float] = {}
    psb.project_parsed_node_buckets(ff_p, ff_d)
    assert ff_d.get("fortified_flask_mom_pct") == 20.0
    assert "mom_pct" not in ff_d

    # 58198 Well of Power (and 25890): no unconditional mana_recovery_inc
    wop_p = tp.parse_single_node("58198", nodes["58198"], prof)
    assert "mana_recovery_inc" not in wop_p.sustain
    assert wop_p.conditionals.get("mana_recover_pct_on_power_charge_consume") == 3.0
    wop_d: dict[str, float] = {}
    psb.project_parsed_node_buckets(wop_p, wop_d)
    assert "mana_recovery_inc" not in wop_d

    pc_small_p = tp.parse_single_node("25890", nodes["25890"], prof)
    assert "mana_recovery_inc" not in pc_small_p.sustain
    assert pc_small_p.conditionals.get("mana_recover_pct_on_power_charge_consume") == 1.0

    # 14383 Fuel the Fight bridges mana_leech_speed_pct
    ftf_p = tp.parse_single_node("14383", nodes["14383"], prof)
    assert ftf_p.sustain.get("mana_leech_speed_pct") == 10.0
    ftf_d: dict[str, float] = {}
    psb.project_parsed_node_buckets(ftf_p, ftf_d)
    assert ftf_d.get("mana_leech_speed_pct") == 10.0

    # ignore_armour_ms_penalty (real node 44765 Momentum) and ms_penalty_red bridge cleanly
    arm_prof = tp.BuildArchetypeProfile(uses_mana=True, uses_armour=True)
    ign_p = tp.parse_single_node("44765", nodes["44765"], arm_prof)
    ign_d: dict[str, float] = {}
    psb.project_parsed_node_buckets(ign_p, ign_d)
    assert ign_d.get("ignore_armour_ms_penalty") == 1.0

    red_p = tp.parse_single_node(
        "red_ms",
        {"name": "Agile", "stats": ["10% reduced Movement Speed Penalty from using Skills while moving"]},
        prof,
    )
    red_d: dict[str, float] = {}
    psb.project_parsed_node_buckets(red_p, red_d)
    assert red_d.get("ms_penalty_red") == 10.0


def test_gem_meta_diacritic_folded_support_families() -> None:
    """Both accented 'Oisín's Oath' and ASCII 'Oisin's Oath' map to ('ManaLeech',)."""
    assert gm.get_support_gem_families("Oisín's Oath") == ("ManaLeech",)
    assert gm.get_support_gem_families("Oisin's Oath") == ("ManaLeech",)
    assert gm.SUPPORT_GEM_FAMILIES.get("Oisín's Oath") == ("ManaLeech",)
    assert gm.SUPPORT_GEM_FAMILIES.get("oisín's oath") == ("ManaLeech",)
    assert gm.SUPPORT_GEM_FAMILIES.get("Oisin's Oath") == ("ManaLeech",)
    assert gm.SUPPORT_GEM_FAMILIES.get("oisin's oath") == ("ManaLeech",)
    assert "Oisín's Oath" in gm.SUPPORT_GEM_FAMILIES
    assert "Oisin's Oath" in gm.SUPPORT_GEM_FAMILIES


def test_jewel_engine_mana_keys() -> None:
    """Time-Lost desecrated max mana emits mana_pct; Sapphire of Osmosis & HotW emit mana_on_kill_pct."""
    desec_sapphire = je.get_time_lost_mod_specs("Sapphire", desecrated_only=True)
    max_mana_specs = [s for s in desec_sapphire if s.description == "1% increased maximum Mana"]
    assert max_mana_specs
    assert all(s.canonical_stat_key == "mana_pct" for s in max_mana_specs)

    reg_sapphire = je.get_time_lost_mod_specs("Sapphire", desecrated_only=False)
    osmosis_specs = [s for s in reg_sapphire if s.name == "of Osmosis"]
    assert osmosis_specs
    assert all(s.canonical_stat_key == "mana_on_kill_pct" for s in osmosis_specs)

    assert je.STANDARD_RARE_POE2DB_TO_STAT_KEY[("of Osmosis", "ManaGainedOnKillPercentage")] == "mana_on_kill_pct"

    hotw = je.HeartOfTheWellJewel(
        socket_nid="26725",
        prefixes=(),
        suffixes=(je.HeartOfTheWellModRoll("recover_mana_on_kill", 2.0),),
    )
    assert je.evaluate_heart_of_the_well(hotw) == {"mana_on_kill_pct": 2.0}
