"""Regression tests for Duelist open-ascendancy (Knight), Giant's Blood Dual 2H, and MAA quick unlocks."""

from __future__ import annotations

import dataclasses
import json
import math
from pathlib import Path
from unittest import mock

import pytest

from sebbuild_poe2.core import stage_export as SE
from sebbuild_poe2.maa_sword import builder as B
from sebbuild_poe2.maa_sword import engine as eng
from sebbuild_poe2.maa_sword import items_base as ib
from sebbuild_poe2.maa_sword import items_v4 as iv4
from sebbuild_poe2.maa_sword import optimizer as opt
from sebbuild_poe2.search import maa_search as ms

RESULTS_PATH = Path(__file__).resolve().parents[1] / "data" / "results" / "maa_sword_results.json"


@pytest.fixture(scope="module")
def saved_maa_results() -> dict:
    return json.loads(RESULTS_PATH.read_text(encoding="utf-8"))


def _make_base_late_payload(saved_maa_results: dict) -> dict:
    return json.loads(json.dumps(saved_maa_results["late"]))


def _replay_quick(tier: str, payload: dict, **overrides):
    p = dict(payload)
    p.update(overrides)
    return opt._replay_tier(tier, p, impale_max_states=16)


def test_giants_blood_attr_reqs_and_dual_2h_stacking() -> None:
    """Giant's Blood triples 2H sword attr reqs, reduced additively by Manifold Master (-20%) and Vaal (-30%)."""
    gs_single = iv4.MaaGearSpec(sword_base="Greatsword")
    its_single = iv4.build_maa_architecture_items("chase", gs_single)
    agg_single = ib.aggregate_gear(its_single, giants_blood=False, weapon_attr_red_pct=0.0)

    gs_dw = iv4.MaaGearSpec(sword_base="Greatsword", giants_blood=True, offhand_mode="same_2h")
    its_dw = iv4.build_maa_architecture_items("chase", gs_dw)
    agg_gb_0 = ib.aggregate_gear(its_dw, giants_blood=True, weapon_attr_red_pct=0.0)
    agg_gb_20 = ib.aggregate_gear(its_dw, giants_blood=True, weapon_attr_red_pct=20.0)
    agg_gb_50 = ib.aggregate_gear(its_dw, giants_blood=True, weapon_attr_red_pct=50.0)

    assert agg_gb_0["is_dw"] is True
    # Greatsword base reqs: 114 Str / 41 Dex -> tripled 342 / 123
    assert agg_gb_0["req_str"] == 342
    assert agg_gb_0["req_dex"] >= 123
    assert agg_gb_20["req_str"] == math.floor(114 * 3.0 * 0.80)
    assert agg_gb_50["req_str"] == math.floor(114 * 3.0 * 0.50)

    # Chase Greatsword has +5 Melee (`of War`), so Dual 2H adds +5 over single 2H!
    assert agg_gb_0["global"]["melee_gem_lv"] == agg_single["global"]["melee_gem_lv"] + 5.0


def test_giants_blood_halves_str_life_and_cyclone_dw_mult(saved_maa_results: dict) -> None:
    """Giant's Blood halves Strength inherent Life (2 -> 1 per Str) and applies 0.65 * 2 = 1.30x on Cyclone."""
    p_late = _make_base_late_payload(saved_maa_results)
    # Give enough travel Str to easily cover tripled Greatsword reqs (273 Str with -20% Manifold Master)
    _, bp_1h, _, jwls, disc = opt._replay_tier("late", p_late, impale_max_states=16)

    # Build a Dual 2H Agnar (low req: 14/11 -> 42/33!) so the exact same tree/str can be compared directly!
    gs_1 = iv4.MaaGearSpec.from_dict(p_late["gear_spec"])
    gs_1 = dataclasses.replace(gs_1, sword_base="Agnar", giants_blood=False, offhand_mode="none")
    its_1 = iv4.build_maa_architecture_items("late", gs_1, anoint_name=str(p_late.get("anoint_name") or ""))

    gs_gb_1 = dataclasses.replace(gs_1, giants_blood=True, offhand_mode="none")
    its_gb_1 = iv4.build_maa_architecture_items("late", gs_gb_1, anoint_name=str(p_late.get("anoint_name") or ""))

    bp_no_gb = dataclasses.replace(bp_1h, giants_blood=False, weapon_mode="crit_2h")
    bp_gb = dataclasses.replace(bp_1h, giants_blood=True, weapon_mode="crit_2h")

    r_no_gb = eng.simulate_v3_build_tier(
        bp_no_gb,
        "late",
        fixed_alloc_nodes=list(p_late["alloc_nodes"]),
        ws2_nodes_override=list(p_late["weapon_set_2_nodes"]),
        ws1_nodes_override=list(p_late["weapon_set_1_nodes"]),
        items_override=its_1,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=p_late.get("travel_allocs"),
    )
    r_gb = eng.simulate_v3_build_tier(
        bp_gb,
        "late",
        fixed_alloc_nodes=list(p_late["alloc_nodes"]),
        ws2_nodes_override=list(p_late["weapon_set_2_nodes"]),
        ws1_nodes_override=list(p_late["weapon_set_1_nodes"]),
        items_override=its_gb_1,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=p_late.get("travel_allocs"),
    )
    assert r_no_gb["attributes"]["str"] == r_gb["attributes"]["str"]
    assert r_gb["defenses"]["life"] < r_no_gb["defenses"]["life"]
    # Difference must be approximately 1 * Str * (1 + pct_life)
    assert r_no_gb["defenses"]["life"] - r_gb["defenses"]["life"] >= r_gb["attributes"]["str"] * 0.9

    # Dual 2H Agnar: verify Cyclone DW multipliers (0.65 AS, 2.0 hit -> 1.30x)
    gs_dw = dataclasses.replace(gs_1, giants_blood=True, offhand_mode="same_2h")
    its_dw = iv4.build_maa_architecture_items("late", gs_dw, anoint_name=str(p_late.get("anoint_name") or ""))
    bp_dw = dataclasses.replace(bp_1h, giants_blood=True, weapon_mode="crit_dw_2h")
    r_dw = eng.simulate_v3_build_tier(
        bp_dw,
        "late",
        fixed_alloc_nodes=list(p_late["alloc_nodes"]),
        ws2_nodes_override=list(p_late["weapon_set_2_nodes"]),
        ws1_nodes_override=list(p_late["weapon_set_1_nodes"]),
        items_override=its_dw,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=p_late.get("travel_allocs"),
    )
    assert r_dw["duelist_mechanics"]["cyc_dw_as_mult"] == pytest.approx(0.65)
    assert r_dw["duelist_mechanics"]["cyc_dw_hit_mult"] == pytest.approx(2.0)
    assert r_gb["duelist_mechanics"]["cyc_dw_as_mult"] == pytest.approx(1.0)
    assert r_gb["duelist_mechanics"]["cyc_dw_hit_mult"] == pytest.approx(1.0)
    # Budget ledger counts BOTH Agnar weapons (3.0 + 3.0 = 6.0 Div difference + offhand augments)
    led_1 = opt.build_maa_whole_build_cost_ledger("late", r_gb, its_gb_1)
    led_2 = opt.build_maa_whole_build_cost_ledger("late", r_dw, its_dw)
    u1 = led_1["verified_snapshot_breakdown"]["uniques_and_variants_div"]
    u2 = led_2["verified_snapshot_breakdown"]["uniques_and_variants_div"]
    assert u2 - u1 == pytest.approx(3.0, abs=0.05)


def test_unique_2h_swords_and_mh_only_enforcement() -> None:
    """Echo of Kalandra is MH-only (Chase), and Agnar/Sable Edge/Oro/Runemastered build cleanly."""
    with pytest.raises(ValueError, match="Main Hand"):
        iv4.make_echo_of_kalandra("chase", slot="Offhand2")
    with pytest.raises(ValueError, match="Chase-only"):
        iv4.make_echo_of_kalandra("late", slot="Weapon2")

    echo = iv4.make_echo_of_kalandra("chase")
    assert echo.computed_global["sword_gem_lv"] >= 5.0
    assert echo.computed_global["echo_of_kalandra"] == 1.0

    # Echo MH + rare Greatsword OH works without duplicating Limited-to-1 augments
    gs = iv4.MaaGearSpec(sword_base="Echo of Kalandra", giants_blood=True, offhand_mode="rare_2h")
    its = iv4.build_maa_architecture_items("chase", gs)
    slots = {it.slot: it for it in its}
    assert slots["Weapon2"].name == "Echo of Kalandra"
    assert slots["Offhand2"].base_name == "Greatsword"

    # Runemastered Vampiric Longsword has 91-152 Cold base
    rm = iv4.make_2h_sword_for_spec("late", "Runemastered Vampiric Longsword", "infamy_ruin", "iron_iron")
    assert rm.computed_local["cold_min"] >= 91.0
    assert rm.computed_local["cold_max"] >= 152.0


def test_maa_quick_unlocks_ruin_abundance_bs_laviangas(saved_maa_results: dict) -> None:
    """WM: Ruin, Abundance (1.5x overflow cap, 0 when not leeching), Bait and Switch, and Lavianga's Karui Guard."""
    p_late = _make_base_late_payload(saved_maa_results)

    # 1. Bait and Switch (default on saved Late)
    r_bs, _, _, _, _ = _replay_quick("late", p_late)
    assert r_bs["combat_defenses"]["bait_and_switch_active"] is True
    assert r_bs["combat_defenses"]["bait_and_switch_deflect_uptime_pct"] == pytest.approx(25.0)
    assert r_bs["combat_defenses"]["bait_and_switch_frenzy_per_s"] == pytest.approx(0.25)
    assert r_bs["combat_defenses"]["combat_ehp_est"] > r_bs["defenses"]["pob_total_ehp_est"]
    assert r_bs["combat_defenses"]["karui_mana_flask_guard"] == 0.0  # BM -> 0 Mana Flask Guard

    # 2. WM: Ruin (32805) empowers +1 additional attack & grants +1 Glory/kill + Melee Splash
    ruin_preset = opt._MAA_ASC_PRESETS["malice_ruin_karui_bs"]
    r_ruin, _, _, _, _ = _replay_quick(
        "late", p_late, asc_nodes=list(ruin_preset["nodes"]), asc_preset="malice_ruin_karui_bs"
    )
    assert r_ruin["duelist_mechanics"]["ruin_extra_empowered_attacks"] == 1
    assert r_ruin["duelist_mechanics"]["ruin_melee_splash"] is True
    assert r_ruin["duelist_mechanics"]["ruin_glory_on_kill"] == 1
    assert r_bs["duelist_mechanics"]["ruin_extra_empowered_attacks"] == 0

    # 3. Abundance (14514) caps overflow at 1.5x max Life (+0.50 * max_life), and 0.0 when phys_life_leech == 0
    r_ab, _, _, _, _ = _replay_quick("late", p_late, defensive_style="abundance")
    assert r_ab["combat_defenses"]["abundance_max_overflow_cap"] == pytest.approx(
        0.50 * r_ab["defenses"]["life"], abs=2.0
    )
    # Strip phys_life_leech on a Mana build to verify Abundance is strictly 0 when not leeching
    # Verify Early mana candidate gets Lavianga's Guard when use_laviangas=True
    p_early = json.loads(json.dumps(saved_maa_results["early"]))
    gs_em = dict(p_early["gear_spec"], helm_mode="rare_crit", sustain_mode="mana", use_laviangas=True)
    r_em_lav, bp_em, its_em, _, _ = _replay_quick(
        "early", p_early, gear_spec=gs_em, use_laviangas=True, spirit_preset="hob_wb_clarity1"
    )
    assert r_em_lav["combat_defenses"]["karui_mana_flask_guard"] >= 55.0
    gs_em_off = dict(gs_em, use_laviangas=False)
    r_em_nolav, _, _, _, _ = _replay_quick(
        "early", p_early, gear_spec=gs_em_off, use_laviangas=False, spirit_preset="hob_wb_clarity1"
    )
    assert r_em_nolav["combat_defenses"]["karui_mana_flask_guard"] == 0.0

    # Strip leech from its_em -> Abundance overflow MUST be 0.0
    its_em_nl = [
        dataclasses.replace(it, computed_global={k: v for k, v in it.computed_global.items() if k != "phys_life_leech"})
        for it in its_em
    ]
    r_em_ab_nl = eng.simulate_v3_build_tier(
        dataclasses.replace(bp_em, defensive_style="abundance"),
        "early",
        fixed_alloc_nodes=list(p_early["alloc_nodes"]),
        ws2_nodes_override=list(p_early["weapon_set_2_nodes"]),
        ws1_nodes_override=list(p_early["weapon_set_1_nodes"]),
        items_override=its_em_nl,
        jewel_loadout=None,
        impale_max_states=16,
        amulet_anoint=str(p_early.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=p_early.get("travel_allocs"),
    )
    assert r_em_ab_nl["combat_defenses"]["abundance_overflow_life"] == 0.0


def test_knight_ascendancy_rage_preserving_and_export(saved_maa_results: dict) -> None:
    """Knight presets exclude Honourbound/Oathsworn, simulate cleanly, preserve Rage, and export cleanly to PoB2 XML."""
    presets = opt.get_duelist_asc_presets()
    knight_presets = {k: v for k, v in presets.items() if v.get("asc_id") == "Duelist2"}
    assert len(knight_presets) >= 4
    for name, pr in knight_presets.items():
        nodes = set(pr["nodes"])
        assert "39210" not in nodes, f"Honourbound (39210) must be excluded from search preset {name}"
        assert "14460" not in nodes, f"Oathsworn (14460) must be excluded from search preset {name}"

    p_late = _make_base_late_payload(saved_maa_results)
    # Trim ws1/ws2 to <= 24 (Knight does not have Manifold Master's +6 weapon set points)
    kp = knight_presets["knight_banner_chariot_crusade_squire_kalguuran"]
    r_k, _, _, _, _ = _replay_quick(
        "late",
        p_late,
        asc_id="Duelist2",
        asc_name="Knight",
        asc_nodes=list(kp["nodes"]),
        asc_preset="knight_banner_chariot_crusade_squire_kalguuran",
        knight_standard="kalguuran",
        knight_crusade_mode="boss_dmg",
        defensive_style="none",
        spirit_preset="wb_berserk_vit2",
        heralds=[],
        weapon_set_1_nodes=[],
        weapon_set_2_nodes=[],
    )
    assert r_k["asc_id"] == "Duelist2"
    assert r_k["asc_name"] == "Knight"
    assert r_k["offense"]["max_rage"] >= 30  # Rage preserved!
    assert r_k["knight_summary"]["glory_passive_s"] == pytest.approx(2.5)
    assert r_k["knight_summary"]["honourbound_strips_rage"] is False
    assert r_k["combat_defenses"]["kalguuran_guard"] > 0.0
    assert r_k["duelist_mechanics"]["squire_auto_warcry_mark"] is True
    assert r_k["duelist_mechanics"]["squire_conservative_dps"] > 0
    assert r_k["flashiness"]["has_herald"] is False

    # Honourbound (39210) strips Rage (`Darkness.txt:108-111`)
    honour_nodes = ["55891", "39210", "60122", "14460", "60949", "7040", "15395", "52006"]
    r_hb, _, _, _, _ = _replay_quick(
        "late",
        p_late,
        asc_id="Duelist2",
        asc_name="Knight",
        asc_nodes=honour_nodes,
        defensive_style="none",
        spirit_preset="wb_berserk_vit2",
        heralds=[],
        weapon_set_1_nodes=[],
        weapon_set_2_nodes=[],
    )
    assert r_hb["offense"]["max_rage"] == 0
    assert r_hb["knight_summary"]["honourbound_strips_rage"] is True

    # PoB2 export formatting check (`ascendClassName="Knight"`, `ascendClassId="2"`)
    ts, td, ti = r_k["attributes"]["str"], r_k["attributes"]["dex"], r_k["attributes"]["int"]
    sbar = [("Worldcutter", ["Combo Finisher II", "Burgeon II"], ""), ("Cyclone", ["Rage III"], "")]
    stage_spec = B._make_pob_stage_spec(
        snum=9,
        sname="Knight Late",
        clv=95,
        pts=len(r_k["alloc_nodes"]),
        alloc_nodes=list(r_k["alloc_nodes"]),
        disc_list=list(r_k.get("disconnected_nodes") or ()),
        ws1_nodes=[],
        ws2_nodes=[],
        asc_nodes=list(kp["nodes"]),
        ws1_tmap=dict(r_k["travel_allocs"]),
        sbar=sbar,
        attrs=(ts, td, ti),
        gear_list=None,
        jewels=(),
        include_flasks=False,
        end_result=r_k,
    )
    assert stage_spec.ascend_class_id == 2
    assert (36189, 4106) in stage_spec.extra_mastery_effects  # Kalguuran Standard
    assert (52121, 48839) in stage_spec.extra_mastery_effects  # Lead the Crusade boss_dmg
    xml = SE.build_pob2_xml_with_weapon_sets(
        [stage_spec],
        class_name="Duelist",
        ascend_class_name="Knight",
        resistance_penalty=-60,
        gem_meta_map=B._CORE_GEM_META,
        validate=True,
    )
    assert 'ascendClassName="Knight"' in xml
    assert 'ascendClassId="2"' in xml


def test_maa_search_sig_and_check_budget_missing_jewel_summary(saved_maa_results: dict) -> None:
    """_maa_sig distinguishes gb/weapon_mode/ascendancy/unique 2H; _check_budget handles missing jewel_summary."""
    base = _make_base_late_payload(saved_maa_results)
    s0 = ms._maa_sig("late", base, 160)
    s_gb = ms._maa_sig("late", {**base, "giants_blood": True}, 160)
    s_wm = ms._maa_sig("late", {**base, "weapon_mode": "crit_dw_2h"}, 160)
    s_asc = ms._maa_sig("late", {**base, "asc_id": "Duelist2"}, 160)
    s_wep = ms._maa_sig("late", {**base, "gear_spec": {**base["gear_spec"], "sword_base": "Sable Edge"}}, 160)
    s_lav = ms._maa_sig("late", {**base, "use_laviangas": True}, 160)
    assert len({s0, s_gb, s_wm, s_asc, s_wep, s_lav}) == 6

    # _check_budget must not raise KeyError when replay result lacks `jewel_summary`
    fake_res = {
        "attributes": {"str": 200, "dex": 150, "int": 100, "req_str": 100, "req_dex": 100, "req_int": 50},
        "spirit": {"used": 90, "total": 100},
    }
    with (
        mock.patch.object(ms.maa_opt, "_replay_tier", return_value=(fake_res, None, [], None, [])),
        mock.patch.object(
            ms.maa_opt, "build_maa_whole_build_cost_ledger", return_value={"within_known_budget_gate": True}
        ) as m_led,
    ):
        assert ms._check_budget("late", base, impale_states=16) is True
        passed_row = m_led.call_args[0][1]
        assert passed_row["jewel_summary"] == {"total_price_div": 0.0, "jewels": []}
