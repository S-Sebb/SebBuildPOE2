"""Regression & invariant tests for PR C (MAA unified 35/30/35 scoring, ban 14540,
zero fake multipliers, real Lightning Coil + Valako's Roar + Charm Belt engine, and exact 2-swap/tree opt)."""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import pytest

from sebbuild_poe2.core import fun_comfort as fc
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import scoring as core_scoring
from sebbuild_poe2.maa_sword import builder as B
from sebbuild_poe2.maa_sword import campaign_opt as CO
from sebbuild_poe2.maa_sword import engine as v4
from sebbuild_poe2.maa_sword import items_v4 as v4s
from sebbuild_poe2.maa_sword import optimizer as opt
from sebbuild_poe2.maa_sword import passive_search as ps


@pytest.fixture(scope="module")
def saved_maa_results() -> dict:
    return json.loads(Path(_P.MAA_RESULTS_JSON).read_text(encoding="utf-8"))


def test_unified_3axis_scoring_weights_and_capped_defense_tiebreak(saved_maa_results: dict) -> None:
    """`_maa_loadout_objective` uses `core.scoring.compute_unified_endgame_objective` (35/30/35) with <=0.010 def cap."""
    w = opt.MAA_OBJECTIVE_WEIGHTS
    assert w["boss_axis_weight"] == pytest.approx(0.35)
    assert w["clear_axis_weight"] == pytest.approx(0.30)
    assert w["expedition_clear_axis_weight"] == pytest.approx(0.35)
    assert w["max_defense_tiebreak_log"] == pytest.approx(core_scoring.MAX_DEFENSE_TIEBREAK_LOG)

    base = copy.deepcopy(saved_maa_results["early"])
    # Ensure all floors are met so we test pure above-floor sensitivity
    base["defenses"]["life"] = 5000.0
    base["defenses"]["static_phys_mh"] = 10000.0
    base["defenses"]["static_ele_mh"] = 25000.0
    base["defenses"]["static_chaos_mh"] = 25000.0
    base["defenses"]["pob_total_ehp_est"] = 25000.0
    j0 = opt._maa_loadout_objective(base)

    # +10% Expedition Clearing DPS alone must lift objective by exactly 0.35 * ln(1.10)
    exp_up = copy.deepcopy(base)
    exp_up["clearing"]["expedition_clear_dps"] = float(base["clearing"]["expedition_clear_dps"]) * 1.10
    assert opt._maa_loadout_objective(exp_up) - j0 == pytest.approx(0.35 * math.log(1.10), abs=1e-6)

    # Even 100x excess Life / MaxHit / EHP above met floors can NEVER add more than 0.010 log-DPS!
    tank_inf = copy.deepcopy(base)
    tank_inf["defenses"]["life"] = 500000.0
    tank_inf["defenses"]["static_phys_mh"] = 1000000.0
    tank_inf["defenses"]["static_ele_mh"] = 2500000.0
    tank_inf["defenses"]["static_chaos_mh"] = 2500000.0
    tank_inf["defenses"]["pob_total_ehp_est"] = 2500000.0
    assert opt._maa_loadout_objective(tank_inf) - j0 <= core_scoring.MAX_DEFENSE_TIEBREAK_LOG + 1e-9


def test_banned_playfeel_keystone_14540_rejected_everywhere(saved_maa_results: dict) -> None:
    """`14540` (Unwavering Stance, Cannot Dodge Roll) is banned globally across Campaign Acts 1-6 & Endgame."""
    early = copy.deepcopy(saved_maa_results["early"])
    assert "14540" not in early["alloc_nodes"]
    assert "14540" not in (early.get("weapon_set_1_nodes") or ())

    # Endgame gate & objective hard-reject 14540
    bad_e = copy.deepcopy(early)
    bad_e["alloc_nodes"] = [*bad_e["alloc_nodes"], "14540"]
    assert not opt.meets_all_tier_gates(bad_e, "early")
    assert opt._maa_loadout_objective(bad_e) < opt._maa_loadout_objective(early) - 40.0

    # Passive search filters reject 14540
    tg = v4.TreeGraph("Duelist", roots=["50986"])
    assert not ps._allowed_target_node(
        "14540",
        "50986",
        tg.eff_nodes,
        v4.RAW_NODES,
        forbidden=set(),
        allow_keystones=True,
        allow_empty_sockets=False,
        excluded_names=set(),
    )
    assert not ps._is_valid_endgame_split(
        set(early["alloc_nodes"]) | {"14540"},
        set(),
        set(),
        "50986",
        tg.adj,
        v4.RAW_NODES,
    )

    # Campaign evaluator rejects 14540
    act6 = saved_maa_results["campaign_stages"]["acts"]["act_6"]
    ev_bad = CO.evaluate_campaign_act(
        6,
        [*act6["alloc_nodes"], "14540"],
        act6["weapon_base"],
        act6["gear_profile"],
        act6["skill_setup"],
        act6["asc_nodes"],
    )
    assert ev_bad["legal"] is False
    assert "banned_playfeel_keystones:14540" in str(ev_bad.get("rejected_reason"))


def test_preserves_fc_gate_enforces_expedition_clear_floor(saved_maa_results: dict) -> None:
    """`passive_search._preserves_fc_gate` passes `expedition_clear_dps` into `DamageOptimumRef` and blocks regressions."""
    late = copy.deepcopy(saved_maa_results["late"])
    cand_bad_exp = copy.deepcopy(late)
    rm = late["search_evidence"]["damage_optimum_ref"]
    opt_ec = float(rm.get("opt_expedition_clear") or rm["opt_clear"])
    # Drop expedition_clear_dps well below 75% floor while keeping boss & ordinary clear unchanged
    cand_bad_exp["clearing"]["expedition_clear_dps"] = round(opt_ec * 0.50)
    assert ps._preserves_fc_gate("late", late, cand_bad_exp) is False


def test_no_fake_valako_multiplier_and_real_valako_roar_charm_belt_engine(saved_maa_results: dict) -> None:
    """Verify:
    1. Lightning Coil alone has tiny real Lv12 Valako's Charge spell DPS (~few k, NOT +8% more!) and ZERO
       `valako_charge_bolts` / `valako_roar_frenzy_engine` in `verified_other_fun_sources`.
    2. Real Lightning Coil + Valako's Roar + Bijouborne / Zerphi's Genesis generates real passive Frenzy Charges
       (higher map rate with Bijouborne's reduced charm duration; higher boss sustain with Zerphi's Genesis 50% Life
       Flask <-> Charm loop), feeds Charge Regulation (+18-19% increased Skill Speed), tags `valako_roar_frenzy_engine`,
       and exports `Valako's Roar` cleanly to PoB2 XML & zh-TW `.build`!"""
    chase = copy.deepcopy(saved_maa_results["chase"])

    # 1. Lightning Coil alone (no Valako's Roar)
    p_coil = opt._make_fc_variant_payload(
        chase,
        gs_override={
            "body_mode": "lightning_coil",
            "belt_mode": "mageblood_crit_jade_res",
            "use_valakos_roar": False,
        },
        drop_travel=True,
    )
    r_coil, _, _, _, _ = opt._replay_tier("chase", p_coil, impale_max_states=16, stress=False)
    vr_coil = r_coil["combat_defenses"]["valako_roar_engine"]
    assert vr_coil["active"] is False
    assert vr_coil["combo_belt_active"] is False
    vc_clr = float(vr_coil["valako_charge_clear_dps"])
    vc_boss = float(vr_coil["valako_charge_boss_dps"])
    assert 500.0 < vc_clr < 25000.0  # Real Lv12 spell DPS, never +8% more!
    # Cosmetic-only trigger gate (< 1.0% of clear_dps AND < 1.0% of boss_dps) MUST NOT earn flashy/auto/other-fun credit!
    assert vc_clr < 0.01 * float(r_coil["clearing"]["clear_dps"])
    assert vc_boss < 0.01 * float(r_coil["offense"]["std"]["eff_dps_32m"])
    vis_coil = set(r_coil["flashiness"]["verified_visual_sources"])
    auto_coil = set(r_coil["flashiness"]["verified_auto_trigger_sources"])
    ofun_coil = set(r_coil["flashiness"]["verified_other_fun_sources"])
    assert "valako_charge_bolts" not in vis_coil
    assert "valako_charge_bolts" not in auto_coil
    assert "valako_charge_bolts" not in ofun_coil
    assert "valako_roar_frenzy_engine" not in ofun_coil
    m_coil = opt.extract_maa_fun_comfort_metrics(r_coil, "chase")
    assert "valako_charge_bolts" not in m_coil.verified_flashy_visual_sources
    assert "valako_charge_bolts" not in m_coil.verified_auto_trigger_sources

    # 2. Real Lightning Coil + Valako's Roar + Bijouborne (with Rare Helm + Polymathy anoint to cap res & attrs cleanly)
    p_bijou = opt._make_fc_variant_payload(
        chase,
        gs_override={
            "body_mode": "lightning_coil",
            "belt_mode": "bijouborne",
            "helm_mode": "rare_crit",
            "ring2_mode": "rare",
            "sustain_mode": "passive_bm",
            "use_valakos_roar": True,
            "boots_rune": "Perfect Desert Rune",
            "gloves_rune": "Perfect Glacial Rune",
            "special_variants": (),
        },
        anoint_override="Polymathy",
        sp_pre="hob_cr_berserk_vit2",
        drop_travel=True,
    )
    p_bijou_cc = dict(chase.get("campaign_choices") or {}, tattoo_tasalio="cold_res", tattoo_ngamahu="fire_res")
    p_bijou["campaign_choices"] = p_bijou_cc
    r_bijou, _, its_bijou, _, _ = opt._replay_tier(
        "chase", p_bijou, impale_max_states=16, stress=False, relax_attributes=True
    )
    vr_b = r_bijou["combat_defenses"]["valako_roar_engine"]
    cr_b = r_bijou["combat_defenses"]["charge_regulation"]
    assert vr_b["active"] is True
    assert vr_b["combo_belt_active"] is True
    assert vr_b["has_bijouborne"] is True
    assert vr_b["eff_charm_duration_s"] < 3.0  # Bijouborne cuts 4.0s duration!
    # Steady-state 20/40 charge ledger (`Misc.lua:391` 50% Monster Power + Bijouborne/Valako inc charges gained):
    assert 0.05 < vr_b["map_frenzy_per_s"] < 0.15
    assert vr_b["boss_max_triggers"] == pytest.approx(2.0)
    ev_sc_b = (r_bijou.get("clearing") or {}).get("map_scenarios") or {}
    if isinstance(ev_sc_b.get("tough_rare"), dict):
        # Cold steady-state charge ledger: 0 kills on lone tough_rare -> 0 free Valako's Roar triggers!
        assert int(ev_sc_b["tough_rare"].get("vr_triggers", 0)) == 0
    assert cr_b["active"] is True
    assert 17.5 <= cr_b["boss_inc_skill_speed_pct"] <= 19.5
    assert "valako_roar_frenzy_engine" in r_bijou["flashiness"]["verified_other_fun_sources"]
    assert "valako_charge_bolts" not in r_bijou["flashiness"]["verified_other_fun_sources"]

    # 3. Real Lightning Coil + Valako's Roar + Zerphi's Genesis (exact 50% Life Flask -> Charm = 5.0 triggers, NOT 8.0!)
    p_zerphi = opt._make_fc_variant_payload(
        chase,
        gs_override={
            "body_mode": "lightning_coil",
            "belt_mode": "zerphis_genesis",
            "helm_mode": "rare_crit",
            "ring2_mode": "rare",
            "sustain_mode": "passive_bm",
            "use_valakos_roar": True,
            "boots_rune": "Perfect Desert Rune",
            "gloves_rune": "Perfect Glacial Rune",
            "special_variants": (),
        },
        anoint_override="Polymathy",
        sp_pre="hob_cr_berserk_vit2",
        drop_travel=True,
    )
    p_bijou_cc = dict(chase.get("campaign_choices") or {}, tattoo_tasalio="cold_res", tattoo_ngamahu="fire_res")
    p_bijou["campaign_choices"] = p_bijou_cc
    r_zerphi, _, _its_zerphi, _, _ = opt._replay_tier(
        "chase", p_zerphi, impale_max_states=16, stress=False, relax_attributes=True
    )
    vr_z = r_zerphi["combat_defenses"]["valako_roar_engine"]
    assert vr_z["active"] is True
    assert vr_z["has_zerphis_genesis"] is True
    assert vr_z["boss_max_triggers"] == pytest.approx(5.0)  # 2 base + (120 * 0.50) / 20 = 5.0!
    assert vr_z["boss_frenzy_per_s"] > vr_b["boss_frenzy_per_s"]  # Zerphi sustains solo-boss Valako's Roar!
    assert "valako_roar_frenzy_engine" in r_zerphi["flashiness"]["verified_other_fun_sources"]

    # 4. Real Valako's Roar (0% Quality -> 4.0s duration matching engine!) + Bijouborne export cleanly!
    vr_txt = v4s.make_valakos_roar_pob_text("chase")
    assert "Quality: 0" in vr_txt
    doc_b, xml_b = B.export_endgame_stage_with_jewels(10, {**p_bijou, **r_bijou}, its_bijou)
    assert "Valako's Roar" in xml_b
    assert "Quality: 0" in xml_b
    assert "Bijouborne" in xml_b
    assert "瓦拉庫的咆哮" in json.dumps(doc_b, ensure_ascii=False)
    assert "珠光之源" in json.dumps(doc_b, ensure_ascii=False)
    assert "charge_regulation" not in fc.ALLOWED_VISUAL_SOURCES
    assert "valako_roar_frenzy_engine" in fc.ALLOWED_OTHER_FUN_SOURCES
    assert v4s.make_bijouborne("chase").base_name == "Double Belt"
    assert v4s.make_zerphis_genesis("chase").base_name == "Heavy Belt"


def test_reconnecting_bridge_1for1_passive_swap_discovered(saved_maa_results: dict) -> None:
    """`_generate_exhaustive_1for1_tree_swaps` discovers articulation/bridge 1-for-1 swaps that reconnect the tree."""
    tg = v4.TreeGraph("Duelist", roots=["50986"])
    chase = saved_maa_results["chase"]
    s2 = set(chase["alloc_nodes"]) - {"50986"}
    w2 = set(chase.get("weapon_set_2_nodes") or ()) - {"50986"}
    sh = s2 - w2
    cands = opt._generate_exhaustive_1for1_tree_swaps(
        chase,
        tg,
        root="50986",
        has_blood_magic=True,
    )
    # Verify at least one articulation-node bridge swap (where dropping drop_n alone disconnects sh,
    # yet adding add_n reconnects it!) is present in cands when such a bridge exists on the tree.
    bridge_swaps = []
    for tag, _ns2, _nw1, _nw2 in cands:
        if tag.startswith("sh:"):
            dn = tag[3:].split("->", 1)[0]
            if not opt.verify_connected(sh - {dn}, "50986", tg.adj):
                bridge_swaps.append(tag)
    assert len(bridge_swaps) >= 1, "Expected reconnecting bridge 1-for-1 swaps to be generated!"


def test_early_mid_4link_cap_and_no_dead_fan_the_flames_on_late_eviscerate(saved_maa_results: dict) -> None:
    """Early/Mid active skills stay <=4 links and Late Eviscerate Cyclone carries no dead `Fan The Flames II`."""
    for tier in ("early", "mid"):
        ss = saved_maa_results[tier].get("searched_supports") or {}
        for sk, sups in ss.items():
            if sups:
                assert len(sups) <= 4, f"{tier} {sk} exceeded 4-link cap: {sups}"
    late = saved_maa_results["late"]
    if str(late.get("clear_skill_mode") or "").lower() == "eviscerate":
        cyc_sups = (late.get("searched_supports") or {}).get("Cyclone") or ()
        assert "Fan The Flames II" not in cyc_sups
        assert "Fan The Flames I" not in cyc_sups
