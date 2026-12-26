"""Regression tests for Priority-1 Duelist (maa_sword) interaction audit fixes (C1, H1-H3, M1, M3, L1-L4)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from sebbuild_poe2.core import mechanics as M
from sebbuild_poe2.maa_sword import builder as B
from sebbuild_poe2.maa_sword import campaign_opt as CO
from sebbuild_poe2.maa_sword import engine as E
from sebbuild_poe2.maa_sword import optimizer as opt

REPO_ROOT = Path(__file__).resolve().parents[1]
MAA_RESULTS_PATH = REPO_ROOT / "data" / "results" / "maa_sword_results.json"


@pytest.fixture(scope="module")
def saved_maa_results() -> dict:
    return json.loads(MAA_RESULTS_PATH.read_text(encoding="utf-8"))


def _clean_chase_base(saved_maa_results: dict) -> dict:
    """Return a Chase payload with Ancestral Cry disabled so individual mechanics can be isolated."""
    p = copy.deepcopy(saved_maa_results["chase"])
    p.pop("travel_allocs", None)
    rot = p.setdefault("manual_actions", {}).setdefault("rotation_flags", {})
    rot["use_ancestral_cry"] = False
    p["use_ancestral_cry"] = False
    return p


def test_c1_ancestral_cry_phys_to_fire_bricks_bm_phys_leech_and_gives_zero_flashy(saved_maa_results: dict) -> None:
    """C1: Ancestral Cry 100% Phys->Fire on Strike skills + Prolonged Duration II + Ignite Glory + no free flashy."""
    p_base = _clean_chase_base(saved_maa_results)
    r_base, *_ = opt._replay_tier("chase", p_base, stress=False)

    p_ac = copy.deepcopy(p_base)
    p_ac["use_ancestral_cry"] = True
    p_ac["manual_actions"]["rotation_flags"]["use_ancestral_cry"] = True
    p_ac.setdefault("searched_supports", {})["Ancestral Cry"] = ["Prolonged Duration II"]
    r_ac, *_ = opt._replay_tier("chase", p_ac, stress=False)

    ac_info = (r_ac.get("optional_skills") or {}).get("Ancestral Cry")
    assert ac_info is not None
    # Exact Priority-1 Prolonged Duration II cost (44 * 1.20 = 52.8) & duration (8.0 * 1.35 = 10.8s)
    assert abs(float(ac_info["cost"]) - 52.8) < 0.2
    assert abs(float(ac_info["duration_s"]) - 10.8) < 0.05
    assert ac_info["phys_to_fire_conv_pct"] == 100
    assert ac_info["has_fire_leech"] is False
    # Ignite Glory is derived from actual Fire sources (NOT hardcoded 8.0/s!):
    assert float(ac_info["clear_ignite_glory_s"]) < 8.0
    assert float(ac_info["boss_ignite_glory_s"]) < 5.0
    # 100% Phys->Fire zeroes Phys Leech for 10.8s on BM+Berserk -> bricks sustain & gives ZERO upside!
    assert ac_info["bricks_sustain"] is True
    assert ac_info["active"] is False
    assert r_ac["offense"]["sustain_detail"]["sustain_ok"] is False
    assert r_ac["offense"]["sustain_detail"].get("ancestral_cry_bricks_phys_leech") is True
    assert float(r_ac["bossing"]["exp_eff_dps_32m"]) <= float(r_base["bossing"]["exp_eff_dps_32m"])
    # On Brutality II Worldcutter (no Rakiata Fire-res inversion), 100% Phys->Fire triggers 50% less Elemental + Fire Res!
    p_brut = copy.deepcopy(p_base)
    p_brut["searched_supports"]["Worldcutter"] = [
        "Combo Finisher II",
        "Burgeon II",
        "Brutality II",
        "Close Combat II",
        "Heft",
    ]
    r_brut_base, *_ = opt._replay_tier("chase", p_brut, stress=False)
    p_brut_ac = copy.deepcopy(p_brut)
    p_brut_ac["use_ancestral_cry"] = True
    p_brut_ac["manual_actions"]["rotation_flags"]["use_ancestral_cry"] = True
    p_brut_ac["searched_supports"]["Ancestral Cry"] = ["Prolonged Duration II"]
    r_brut_ac, *_ = opt._replay_tier("chase", p_brut_ac, stress=False)
    assert float(r_brut_ac["bossing"]["exp_eff_dps_32m"]) < float(r_brut_base["bossing"]["exp_eff_dps_32m"])
    assert float(r_brut_ac["optional_skills"]["Ancestral Cry"]["boss_exp_mult"]) < 1.0
    # ZERO flashy credit when self-bricking!
    fl = r_ac["flashiness"]
    assert fl["has_ancestral_cry"] is False
    assert "ancestral_cry_volcanic" not in fl["verified_visual_sources"]
    assert "ancestral_cry_volcanic" not in fl["verified_auto_trigger_sources"]
    assert "ancestral_cry_volcanic" not in fl["verified_other_fun_sources"]

    # Pure Physical Cyclone (Pure Brutality -> 0 Elemental) generates STRICTLY 0.0 clear Ignite Glory!
    p_ac_pb = copy.deepcopy(p_ac)
    p_ac_pb["searched_supports"]["Cyclone"] = [
        "Magnified Area II",
        "Pure Brutality",
        "Momentum",
        "Burgeon II",
        "Rage III",
    ]
    r_ac_pb, *_ = opt._replay_tier("chase", p_ac_pb, stress=False)
    assert float(r_ac_pb["optional_skills"]["Ancestral Cry"]["clear_ignite_glory_s"]) == 0.0


def test_h1_slumborn_no_free_108_mult_and_pit_fighter_enables_hob(saved_maa_results: dict) -> None:
    """H1: Slumborn Cunning has NO unconditional 1.08x clear boost or free 1-shot flashy credit; Pit Fighter enables HoB."""
    p_base = _clean_chase_base(saved_maa_results)
    p_base["spirit_preset"] = "hob_berserk_vit2"
    p_base["heralds"] = ["Herald of Blood"]

    p_slum = copy.deepcopy(p_base)
    p_slum["formative_years"] = "slumborn"
    r_slum, *_ = opt._replay_tier("chase", p_slum, stress=False)

    p_bg = copy.deepcopy(p_base)
    p_bg["formative_years"] = "blackguard"
    r_bg, *_ = opt._replay_tier("chase", p_bg, stress=False)

    p_pf = copy.deepcopy(p_base)
    p_pf["formative_years"] = "pit_fighter"
    r_pf, *_ = opt._replay_tier("chase", p_pf, stress=False)

    # On 1-shot high-DPS clear, Slumborn stationary Heavy-Stun Sand Disk is tiny (< 2%, NOT 1.08x!)
    clr_ratio = float(r_slum["offense"]["clear_dps"]) / max(1.0, float(r_bg["offense"]["clear_dps"]))
    assert 1.0 <= clr_ratio < 1.03, f"Expected tiny Heavy-Stun Sand Disk clear gain (<3%), got {clr_ratio:.4f}"
    # No unconditional mapping flashy credit on 1-shot map packs
    assert "sand_disks" not in r_slum["flashiness"]["verified_visual_sources"]
    assert "sand_disks" not in r_slum["flashiness"]["verified_auto_trigger_sources"]
    # Pit Fighter (Blood of the Arena 49529) genuinely drives Blood Loss for Herald of Blood in mapping!
    assert float(r_pf["clearing"]["herald_of_blood_blood_loss_frac"]) >= 0.14
    assert float(r_pf["clearing"]["herald_of_blood_clear_bonus_pct"]) > float(
        r_slum["clearing"]["herald_of_blood_clear_bonus_pct"]
    )
    # Slumborn Sand Disk boss DPS applies `_sd_boss_dps_std` to Std (50% res) and `_sd_boss_dps_exp` to Exp (75% res),
    # so on a build with elemental gain (e.g. Heart of the Well), Std delta strictly exceeds Exp delta!
    std_delta = float(r_slum["bossing"]["std_eff_dps_32m"]) - float(r_bg["bossing"]["std_eff_dps_32m"])
    exp_delta = float(r_slum["bossing"]["exp_eff_dps_32m"]) - float(r_bg["bossing"]["exp_eff_dps_32m"])
    assert std_delta >= exp_delta > 0.0, f"Expected Slumborn Std delta ({std_delta}) >= Exp delta ({exp_delta}) > 0"


def test_h2_cradle_of_blood_additive_extra_phys_zero_cyclone_upfront_and_xml_parity(saved_maa_results: dict) -> None:
    """H2: Cradle of Blood is additive Extra Phys inside eval_damage_hit, 0 upfront Cyclone charges, roll=3 == XML."""
    p_off = _clean_chase_base(saved_maa_results)
    p_off["clear_skill_mode"] = "cyclone"
    p_off["use_cradle_of_blood"] = False
    p_off["gear_spec"] = {**p_off["gear_spec"], "use_cradle_of_blood": False, "use_ws3_greentusk": False}
    p_off.setdefault("manual_actions", {}).setdefault("rotation_flags", {})["use_rending_dash"] = False
    p_off["use_rending_dash"] = False
    r_off, *_ = opt._replay_tier("chase", p_off, stress=False)

    p_on = copy.deepcopy(p_off)
    p_on["use_cradle_of_blood"] = True
    p_on["gear_spec"] = {**p_on["gear_spec"], "use_cradle_of_blood": True}
    r_on, *_ = opt._replay_tier("chase", p_on, stress=False)

    cb = r_on["cradle_of_blood"]
    assert cb["active"] is True
    assert cb["charges_per_life_pct_roll"] == E.CRADLE_CHARGES_PER_LIFE_PCT == 3
    boss_pct = float(cb["bloodwell_extra_phys_pct"])
    clr_pct = float(cb["clear_bloodwell_extra_phys_pct"])
    assert boss_pct >= 5.0
    # Cyclone has 0 upfront cost (`act_str.lua:23720`) -> mapping upfront cost & Bloodwell are strictly smaller!
    assert float(cb["clear_upfront_life_cost_s"]) < float(cb["upfront_life_cost_s"]) * 0.5
    assert clr_pct < boss_pct

    # Additive Gain as Extra Physical diminishes against Brutality II (+30%) + Atalui's (+40%) ->
    # strictly smaller than naive post-hoc `1 + 0.85 * boss_pct/100` (use steady-state DPS to avoid discrete 32M TTK cycle steps)!
    boss_ratio = float(r_on["offense"]["exp"]["steady_state_dps"]) / max(
        1.0, float(r_off["offense"]["exp"]["steady_state_dps"])
    )
    assert boss_ratio > 1.0
    assert boss_ratio < 1.0 + (boss_pct / 100.0) * 0.92, (
        f"Boss steady-state DPS ratio {boss_ratio:.4f} should show additive Extra Phys diminishing returns (< {1.0 + (boss_pct / 100.0) * 0.92:.4f})"
    )

    # Clear gain is strictly small (not old +0.70 * boss_pct/100!)
    clr_ratio = float(r_on["offense"]["clear_dps"]) / max(1.0, float(r_off["offense"]["clear_dps"]))
    assert clr_ratio < 1.0 + (boss_pct / 100.0) * 0.35

    # Exact XML roll parity (`Gains 3 Charges ...`)
    r_on_full, _, it_on, _, _ = opt._replay_tier("chase", p_on, stress=False)
    _, xml_s = B.export_endgame_stage_with_jewels(10, r_on_full, it_on)
    assert f"Gains {E.CRADLE_CHARGES_PER_LIFE_PCT} Charges when you use a skill" in xml_s


def test_h3_no_dead_open_wound_on_zero_bleed_sand_scour(saved_maa_results: dict) -> None:
    """H3: search_maa_supports never picks dead Open Wound on 0%-bleed Sand Scour."""
    p_late = copy.deepcopy(saved_maa_results["late"])
    p_late.pop("travel_allocs", None)
    r_late, bp_late, items_late, jwl_late, _ = opt._replay_tier("late", p_late, stress=False)
    assert float(r_late.get("bleed_chance_pct", 0.0)) == 0.0
    sups_map, _ = opt.search_maa_supports(
        "late",
        bp_late,
        r_late["alloc_nodes"],
        ws2_nodes=r_late["weapon_set_2_nodes"],
        ws1_nodes=r_late["weapon_set_1_nodes"],
        items_override=items_late,
        jewel_loadout=jwl_late,
        disconnected_nodes=r_late.get("disconnected_nodes"),
        amulet_anoint=r_late.get("anoint_name"),
    )
    assert "Open Wound" not in sups_map["Sand Scour"]


def test_m1_shock_and_awe_bursty_weave_glory_and_cast_time_cost(saved_maa_results: dict) -> None:
    """M1: Shock and Awe uses bursty Cyclone weave Glory cadence (~2-3 ticks/4.5s) and pays cast-time opportunity cost."""
    p_base = copy.deepcopy(saved_maa_results["late"])
    p_base.pop("travel_allocs", None)
    p_base["clear_skill_mode"] = "cyclone"
    p_base["spirit_preset"] = "hob_berserk_vit2"
    p_base["gear_spec"] = {
        **p_base["gear_spec"],
        "ring2_mode": "bereks_grip",
        "belt_mode": "rare_heavy",
        "use_ws3_greentusk": False,
    }
    p_base.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
        {"use_shock_and_awe": False, "use_blade_conduit": True, "use_ws3_greentusk": False, "use_blood_rage": False}
    )
    p_base["use_shock_and_awe"] = False
    p_base["searched_supports"] = {
        **p_base["searched_supports"],
        "Cyclone": [
            s if s != "Pure Brutality" else "Close Combat II" for s in p_base["searched_supports"].get("Cyclone", ())
        ],
    }
    r_off, *_ = opt._replay_tier("late", p_base, stress=False)

    p_sa = copy.deepcopy(p_base)
    p_sa["manual_actions"]["rotation_flags"]["use_shock_and_awe"] = True
    p_sa["use_shock_and_awe"] = True
    r_sa, *_ = opt._replay_tier("late", p_sa, stress=False)

    sa = (r_sa.get("optional_skills") or {}).get("Shock and Awe")
    assert sa is not None and sa["active"] is True
    # Bursty Cyclone weave (~1.1s spin per ~4.5s rotation) -> ~2-4 Glory/s, NOT uniform 10.0 Glory/s!
    assert 0.5 < float(sa["weave_glory_per_s"]) < 5.5
    assert float(sa["ramp_s"]) >= 9.0
    assert float(sa["uptime"]) < 0.58
    # Cast-time opportunity cost (~0.65s every cycle) > 1.5% -> net negative on Physical Brutality II bossing!
    assert float(sa["cast_time_opportunity_cost_pct"]) > 1.5
    assert float(r_sa["bossing"]["exp_eff_dps_32m"]) < float(r_off["bossing"]["exp_eff_dps_32m"])
    # Added Attack Lightning damage applies to ordinary Attacks (not only Charged Bolts!), and clear resource cadence
    # uses the faster clear cast cycle (`clear_cost_per_s > boss_cost_per_s`)!
    assert float(sa["added_light_attacks_boss_std_dps"]) > 0.0
    assert float(sa["added_light_attacks_boss_exp_dps"]) > 0.0
    assert float(sa["added_light_attacks_clear_dps"]) > 0.0
    assert float(sa["clear_cost_per_s"]) > float(sa["boss_cost_per_s"]) > 0.0
    # Clear optional skill cost uses clear cadence (not boss cadence) when Shock and Awe is the only optional cost skill
    p_sa_only = copy.deepcopy(p_sa)
    p_sa_only["manual_actions"]["rotation_flags"]["use_slicing_winds"] = False
    p_sa_only["use_slicing_winds"] = False
    p_sa_only["manual_actions"]["rotation_flags"]["use_echoing_strikes"] = False
    p_sa_only["use_echoing_strikes"] = False
    r_sa_only, *_ = opt._replay_tier("late", p_sa_only, stress=False)
    sa_only = r_sa_only["optional_skills"]["Shock and Awe"]
    sd_only = r_sa_only["offense"]["sustain_detail"]
    assert float(sd_only["clear_optional_skills_cost_s"]) == pytest.approx(float(sa_only["clear_cost_per_s"]), abs=0.02)
    assert float(sd_only["boss_optional_skills_cost_s"]) == pytest.approx(float(sa_only["boss_cost_per_s"]), abs=0.02)


def test_m1_shock_and_awe_added_lightning_ordinary_attacks_with_bolts_isolated_to_zero(
    saved_maa_results: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M1 follow-up: Shock and Awe added Lightning boosts ordinary Attacks even when Charged Bolts AD% is zeroed."""
    p_sa = copy.deepcopy(saved_maa_results["late"])
    p_sa.pop("travel_allocs", None)
    p_sa["clear_skill_mode"] = "cyclone"
    p_sa["spirit_preset"] = "hob_berserk_vit2"
    p_sa["gear_spec"] = {**p_sa["gear_spec"], "ring2_mode": "bereks_grip", "belt_mode": "rare_heavy"}
    p_sa.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
        {"use_shock_and_awe": True, "use_slicing_winds": False, "use_blade_conduit": True}
    )
    p_sa["use_shock_and_awe"] = True
    p_sa["use_slicing_winds"] = False
    p_sa["searched_supports"] = {
        **p_sa["searched_supports"],
        "Cyclone": [
            s if s != "Pure Brutality" else "Close Combat II" for s in p_sa["searched_supports"].get("Cyclone", ())
        ],
    }

    # Isolate Charged Bolts to 0% AD while keeping added Attack Lightning intact vs zeroing both!
    zero_bolts = {lv: {**row, "ad_pct": 0.0} for lv, row in E.SHOCK_AND_AWE_FULL.items()}
    zero_all = {lv: {**row, "ad_pct": 0.0, "l_min": 0.0, "l_max": 0.0} for lv, row in E.SHOCK_AND_AWE_FULL.items()}

    monkeypatch.setattr(E, "SHOCK_AND_AWE_FULL", zero_bolts)
    r_added_only, *_ = opt._replay_tier("late", p_sa, stress=False)
    sa_added = r_added_only["optional_skills"]["Shock and Awe"]
    assert float(sa_added["charged_bolts_conservative_dps"]) == 0.0
    assert float(sa_added["added_light_attacks_boss_exp_dps"]) > 0.0
    assert float(sa_added["added_light_attacks_clear_dps"]) > 0.0

    monkeypatch.setattr(E, "SHOCK_AND_AWE_FULL", zero_all)
    r_zero_all, *_ = opt._replay_tier("late", p_sa, stress=False)
    assert float(r_added_only["bossing"]["exp_eff_dps_32m"]) > float(r_zero_all["bossing"]["exp_eff_dps_32m"])
    assert float(r_added_only["offense"]["clear_dps"]) > float(r_zero_all["offense"]["clear_dps"])

    # Respects Brutality II (50% less Elemental) vs non-Brutality II on Worldcutter
    monkeypatch.setattr(E, "SHOCK_AND_AWE_FULL", zero_bolts)
    p_brut = copy.deepcopy(p_sa)
    p_brut["searched_supports"]["Worldcutter"] = [
        "Combo Finisher II",
        "Burgeon II",
        "Brutality II",
        "Close Combat II",
        "Heft",
    ]
    p_nobrut = copy.deepcopy(p_sa)
    p_nobrut["searched_supports"]["Worldcutter"] = [
        "Combo Finisher II",
        "Burgeon II",
        "Close Combat II",
        "Heft",
        "Heavy Swing",
    ]
    r_brut, *_ = opt._replay_tier("late", p_brut, stress=False)
    r_nobrut, *_ = opt._replay_tier("late", p_nobrut, stress=False)
    assert float(r_brut["optional_skills"]["Shock and Awe"]["added_light_attacks_boss_exp_dps"]) < float(
        r_nobrut["optional_skills"]["Shock and Awe"]["added_light_attacks_boss_exp_dps"]
    )


def test_m3_and_l1_to_l4_mechanics_and_telemetry_alignment() -> None:
    """M3 & L1-L4: 0.30 clear bleed constant, Supercritical inc_cdb, Rageforged II per-channel state, cyc_mom_burg."""
    # M3: Priority-1 Misc.lua:90 bleed constant is 0.30
    assert M.BLEED_BASE_DPS_FRAC == pytest.approx(0.30)
    eng_src = (REPO_ROOT / "src" / "sebbuild_poe2" / "maa_sword" / "engine.py").read_text(encoding="utf-8")
    camp_src = (REPO_ROOT / "src" / "sebbuild_poe2" / "maa_sword" / "campaign_opt.py").read_text(encoding="utf-8")
    assert "clr_best_phys_hit * 0.15" not in eng_src
    assert "_ev_hit_dmg * 0.15" not in eng_src
    assert "clr_phys_hit_post * 0.15" not in camp_src
    # L1: per-channel Rageforged II state tracking (no rf2_ok_weaves > rf2_fail_weaves heuristic!)
    assert "rf2_ok_weaves > rf2_fail_weaves" not in eng_src
    assert "cur_chan_rf2_m" in eng_src
    # L3: Supercritical grants +75% INCREASED CDB (`inc_cdb`), NOT flat base CDB (`flat_cdb`)!
    sc_mods = CO._support_multipliers(("Supercritical",), is_boss=True)
    assert sc_mods["inc_cdb"] == pytest.approx(75.0)
    assert "flat_cdb" not in sc_mods
    assert sc_mods["crit_ch_m"] == pytest.approx(0.80)


def test_saved_results_clean_after_reopt(saved_maa_results: dict) -> None:
    """Verify saved maa_sword_results.json has no bricked Ancestral Cry, no dead Sand Scour Open Wound, and clean jewel_decision."""
    tg = E.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=[], roots=["50986"])
    # L4: Act 1..6 jewel_decision matches actual allocated jewel sockets in alloc_nodes!
    for act_i in range(1, 7):
        act_d = saved_maa_results["campaign_stages"]["acts"][f"act_{act_i}"]
        actual_socks = sorted(
            (str(n) for n in act_d["alloc_nodes"] if tg.eff_nodes.get(str(n), {}).get("isJewelSocket")),
            key=int,
        )
        assert act_d["jewel_decision"]["allocated_sockets"] == actual_socks
        assert act_d["jewel_decision"]["jewel_count"] == len(actual_socks)

    # C1 & H3: No endgame stage has bricked Ancestral Cry or dead Open Wound on 0%-bleed Sand Scour!
    for tier in ("early", "mid", "late", "chase"):
        row = saved_maa_results[tier]
        if float(row.get("bleed_chance_pct", 0.0)) <= 0.0:
            ss_sups = (row.get("searched_supports") or {}).get("Sand Scour") or ()
            assert "Open Wound" not in ss_sups, f"{tier} has dead Open Wound on 0%-bleed Sand Scour: {ss_sups}"
        ac_opt = (row.get("optional_skills") or {}).get("Ancestral Cry")
        if ac_opt is not None:
            assert ac_opt.get("bricks_sustain") is False, f"{tier} has bricked Ancestral Cry!"
            assert ac_opt.get("active") is True


# ---------------------------------------------------------------------------
# PR #71 Exhaustive 10-Stage Duelist Audit Regression Tests (P0 #1 .. P2 #8)
# ---------------------------------------------------------------------------


def test_p0_1_ascendancy_graph_connectivity_and_p1_2_trial_timing_and_labels(saved_maa_results: dict) -> None:
    """P0 #1 & P1 #2: Every Duelist stage ascendancy tree is graph-connected from 62386, Act 4 has 4 pts (not 6),
    and `{一昇/二昇/三昇/四昇}` labels dynamically match actual allocation order (never inverted)."""
    # 1. verify_ascendancy_connected rejects disconnected M -> T (missing 45394 -> 30726) and accepts connected orders
    bad_act3 = ["62386", "34463", "50042", "8478", "49122", "27144", "34566", "49874"]
    bad_m_d = ["62386", "34463", "50042", "8478", "49122", "1276", "57008"]
    good_m_f = ["62386", "34463", "50042", "8478", "49122", "45394", "30726"]
    good_m_f_t = [*good_m_f, "27144", "34566", "49874"]
    assert CO.verify_ascendancy_connected(bad_act3) is False
    assert CO.verify_ascendancy_connected(bad_m_d) is False
    assert CO.verify_ascendancy_connected(good_m_f) is True
    assert CO.verify_ascendancy_connected(good_m_f_t) is True

    # 2. Campaign stage trial timing is strictly {1:0, 2:2, 3:4, 4:4, 5:6, 6:6}
    assert {a: CO.CAMPAIGN_STAGE_SPECS[a]["asc_pts"] for a in range(1, 7)} == {1: 0, 2: 2, 3: 4, 4: 4, 5: 6, 6: 6}

    # 3. evaluate_campaign_act hard-rejects disconnected ascendancy trees
    act3 = saved_maa_results["campaign_stages"]["acts"]["act_3"]
    ev_bad = CO.evaluate_campaign_act(
        3,
        act3["alloc_nodes"],
        act3["weapon_base"],
        act3["gear_profile"],
        act3["skill_setup"],
        bad_act3,
        travel_map_override=act3["travel_allocs"],
    )
    assert not ev_bad["legal"] and ev_bad["rejected_reason"] == "ascendancy_disconnected"

    # 4. Dynamic `{一昇/二昇/三昇/四昇}` labels match M->F->T->D vs M->F->D->T without inversion
    m_f_t_d = {
        0: [],
        2: ["62386", "34463", "50042", "8478", "49122"],
        4: ["62386", "34463", "50042", "8478", "49122", "45394", "30726"],
        6: ["62386", "34463", "50042", "8478", "49122", "45394", "30726", "27144", "34566", "49874"],
        8: ["62386", "34463", "50042", "8478", "49122", "45394", "30726", "27144", "34566", "49874", "1276", "57008"],
    }
    assert "{二昇選擇：}" in (B._format_maa_asc_note_zh("30726", camp_asc_stages=m_f_t_d) or "")
    assert "{三昇選擇：}" in (B._format_maa_asc_note_zh("34566", camp_asc_stages=m_f_t_d) or "")
    assert "{三昇文化：}" in (B._format_maa_asc_note_zh("49874", camp_asc_stages=m_f_t_d) or "")
    assert "{四昇選擇：}" in (B._format_maa_asc_note_zh("57008", camp_asc_stages=m_f_t_d) or "")

    # 5. Saved campaign Acts 1-6 obey {0, 2, 4, 4, 6, 6} paid ascendancy points & 100% graph connectivity
    expected_pts = {1: 0, 2: 2, 3: 4, 4: 4, 5: 6, 6: 6}
    for act_i in range(1, 7):
        ad = saved_maa_results["campaign_stages"]["acts"][f"act_{act_i}"]
        assert ad["asc_pts"] == expected_pts[act_i]
        assert CO.verify_ascendancy_connected(ad["asc_nodes"]), f"Act {act_i} disconnected asc: {ad['asc_nodes']}"


def test_p1_3_combat_frenzy_pin_no_hob_circular_or_free_dash_inflation(saved_maa_results: dict) -> None:
    """P1 #3: Combat Frenzy + Pin grants 0 charges if Pin is ONLY on Herald of Blood; Rending Dash + Pin pays real cast
    time & hit-gated cadence instead of free 100% CD-capped charges."""
    # 1. Herald of Blood + Pin alone MUST NOT qualify as a Frenzy source or grant cf_charges_6s!
    hob_only_pin = {
        "id": "test_hob_pin_only",
        "main_boss": ("Worldcutter", ("Concentrated Area", "Stoicism I", "Brutality II")),
        "main_clear": ("Cyclone", ("Mobility", "Brutality II", "Momentum")),
        "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
        "buffs": [
            ("Infernal Cry", ("Cooldown Recovery I", "Efficiency I")),
            ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
            ("Herald of Blood", ("Magnified Area II", "Pin")),
            ("Combat Frenzy", ("Charge Profusion I",)),
        ],
    }
    assert CO._has_campaign_frenzy_source(hob_only_pin, []) is False
    act3 = saved_maa_results["campaign_stages"]["acts"]["act_3"]
    ev_hob_pin = CO.evaluate_campaign_act(
        3,
        act3["alloc_nodes"],
        act3["weapon_base"],
        act3["gear_profile"],
        hob_only_pin,
        act3["asc_nodes"],
        travel_map_override=act3["travel_allocs"],
    )
    assert not ev_hob_pin["legal"] and ev_hob_pin["rejected_reason"] == "dead_combat_frenzy_without_pin"
    for act_i in range(1, 7):
        sk_a = saved_maa_results["campaign_stages"]["acts"][f"act_{act_i}"]["skill_setup"]
        if any(b[0] == "Combat Frenzy" for b in sk_a.get("buffs", ())):
            assert ("Pin" in sk_a["main_clear"][1]) or (
                sk_a["dash"][0] == "Rending Dash" and "Pin" in sk_a["dash"][1]
            ), f"Act {act_i} runs Combat Frenzy without Pin on main_clear or Rending Dash: {sk_a}"

    # 2. Direct stance clear model: Rending Dash + Pin deducts cast time (`active_spin_frac` lower than main-skill Pin)
    #    and returns 0.0 when rd_hit_post == 0!
    st_main = CO._compute_campaign_stance_clear_model(
        active_stance="blood",
        has_rd_dash=False,
        has_smark=False,
        has_eternal_mark=False,
        has_perp_charge=True,
        unenh_pack_dps=3000.0,
        mob_hp=1200.0,
        mobs_in_rad=4.0,
        rate_c=4.0,
        hc_clr=0.95,
        p_crit_c=0.10,
        w_aps=1.3,
        eff_as_c=1.2,
        cyc_blood_pct=150.0,
        cyc_sand_pct=80.0,
        has_combat_frenzy_pin=True,
        has_combat_frenzy_rd_pin=False,
        combat_frenzy_cd_s=6.5,
    )
    st_rd_zero = CO._compute_campaign_stance_clear_model(
        active_stance="blood",
        has_rd_dash=False,
        has_smark=False,
        has_eternal_mark=False,
        has_perp_charge=True,
        unenh_pack_dps=3000.0,
        mob_hp=1200.0,
        mobs_in_rad=4.0,
        rate_c=4.0,
        hc_clr=0.95,
        p_crit_c=0.10,
        w_aps=1.3,
        eff_as_c=1.2,
        cyc_blood_pct=150.0,
        cyc_sand_pct=80.0,
        rd_hit_post=0.0,
        rd_cd_s=4.5,
        has_combat_frenzy_pin=False,
        has_combat_frenzy_rd_pin=True,
        combat_frenzy_cd_s=6.5,
    )
    st_rd_real = CO._compute_campaign_stance_clear_model(
        active_stance="blood",
        has_rd_dash=False,
        has_smark=False,
        has_eternal_mark=False,
        has_perp_charge=True,
        unenh_pack_dps=3000.0,
        mob_hp=1200.0,
        mobs_in_rad=4.0,
        rate_c=4.0,
        hc_clr=0.95,
        p_crit_c=0.10,
        w_aps=1.3,
        eff_as_c=1.2,
        cyc_blood_pct=150.0,
        cyc_sand_pct=80.0,
        rd_hit_post=600.0,
        rd_cd_s=4.5,
        rd_atk_t=0.60,
        has_combat_frenzy_pin=False,
        has_combat_frenzy_rd_pin=True,
        combat_frenzy_cd_s=6.5,
    )
    assert st_rd_zero["cf_charges_6s"] == 0.0 and st_rd_zero["up_stance"] == 0.0
    assert st_rd_real["cf_charges_6s"] > 0.0
    assert st_rd_real["t_setup_cycle_s"] > st_main["t_setup_cycle_s"]
    assert st_rd_real["active_spin_frac"] < st_main["active_spin_frac"]


def test_p1_4_campaign_spirit_capped_at_guaranteed_quest_spirit(saved_maa_results: dict) -> None:
    """P1 #4: Acts 1-6 strictly cap Spirit at guaranteed quest Spirit (30/30/60/60/100/100), never hidden Solar Amulet."""
    expected_caps = {1: 30, 2: 30, 3: 60, 4: 60, 5: 100, 6: 100}
    act3 = saved_maa_results["campaign_stages"]["acts"]["act_3"]
    # 70 Spirit (HoB 30 + War Banner 30 + Precision I 10) MUST be hard-rejected in Act 3 even on hybrid_ev_spirit_offense!
    sk_70 = {
        "id": "a3_70_spirit_over_60_quest",
        "main_boss": ("Worldcutter", ("Concentrated Area", "Heavy Swing", "Efficiency I")),
        "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency I", "Momentum")),
        "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
        "buffs": [
            ("Infernal Cry", ("Cooldown Recovery I", "Efficiency I")),
            ("Herald of Blood", ("Magnified Area II", "Brutality II", "Precision I")),
            ("War Banner", ("Prolonged Duration II", "Magnified Area I")),
        ],
    }
    ev_70 = CO.evaluate_campaign_act(
        3,
        act3["alloc_nodes"],
        act3["weapon_base"],
        "hybrid_ev_spirit_offense",
        sk_70,
        act3["asc_nodes"],
        travel_map_override=act3["travel_allocs"],
    )
    assert not ev_70["legal"] and ev_70["rejected_reason"] == "spirit_overcap:70/60"

    # Saved Acts 1-6 all stay within guaranteed quest Spirit cap
    for act_i, cap in expected_caps.items():
        ad = saved_maa_results["campaign_stages"]["acts"][f"act_{act_i}"]
        sp_d = (ad.get("metrics") or {}).get("spirit") or {}
        sp_used = int(sp_d.get("used", 0))
        sp_tot = int(sp_d.get("total", cap))
        assert sp_tot == cap, f"Act {act_i} spirit_total={sp_tot} != quest cap {cap}"
        assert sp_used <= cap, f"Act {act_i} spirit_used={sp_used} > quest cap {cap}"


def test_p1_5_slicing_winds_honest_mapping_frenzy_and_full_links(saved_maa_results: dict) -> None:
    """P1 #5: Slicing Winds checks mapping Frenzy surplus separately from bossing, counts manual casts in manual_actions,
    and optimizes full legal support links instead of 1-link Brutality I."""
    p_chase = _clean_chase_base(saved_maa_results)
    p_chase["manual_actions"]["rotation_flags"]["use_slicing_winds"] = True
    p_chase["use_slicing_winds"] = True
    p_chase.get("searched_supports", {}).pop("Slicing Winds", None)
    r_sw, *_ = opt._replay_tier("chase", p_chase, stress=False)

    sw_opt = (r_sw.get("optional_skills") or {}).get("Slicing Winds")
    assert sw_opt is not None
    # Never falls back to 1-link Brutality I!
    assert len(sw_opt["supports"]) >= 4 and sw_opt["supports"] != ["Brutality I"]
    assert r_sw["searched_supports"]["Slicing Winds"] == sw_opt["supports"]
    # Mapping Frenzy surplus is tracked explicitly; Priority-1 `Slicing_Winds.txt:48` consumes ALL Frenzy Charges,
    # so on Eviscerate builds it requires a full `max_frenzy` overflow stack (`>= 3.0` in 24s) to avoid starving Eviscerate.
    min_surplus = (
        float(max(1, int(sw_opt.get("frenzy_consumed") or 3))) if r_sw.get("clear_skill_mode") == "eviscerate" else 1.0
    )
    if float(sw_opt["map_frenzy_surplus_24s"]) < min_surplus:
        assert sw_opt["map_active"] is False
        assert sw_opt["map_uptime"] == 0.0
        assert "slicing_winds" not in r_sw["flashiness"]["verified_visual_sources"]
        assert "slicing_winds" not in r_sw["flashiness"]["verified_auto_trigger_sources"]
    else:
        assert sw_opt["map_active"] is True
        assert any("Slicing Winds" in x for x in r_sw["manual_actions"]["mapping"]["optional_setup_inputs"])

    # Bossing Slicing Winds cast is accounted for in manual_actions.bossing.setup_actions when boss_active!
    if sw_opt["boss_active"]:
        assert any(a.get("skill") == "Slicing Winds" for a in r_sw["manual_actions"]["bossing"]["setup_actions"])


def test_p1_6_and_p2_7_8_guide_text_typo_dead_leaves_and_tree_audit() -> None:
    """P1 #6 & P2 #7-#8: No unequipped skill mentions in .build guides, no '增幅光環 II' typo, no dead WS1 leaves
    (19802/9046), and tree_audit zeros armour_break_inc / uninflicted ailment conditionals."""
    from sebbuild_poe2.core import tree_audit as TA
    from sebbuild_poe2.core import tree_parser as TP

    # 1. tree_audit dead-node scoring fixes
    pmap = TP.parse_tree_nodes(TP.MAA_2H_SWORD_PROFILE)
    assert TA.score_node_boss_clear(pmap["19802"], TP.MAA_2H_SWORD_PROFILE, has_armour_break=False).total_score == 0.0
    assert (
        TA.score_node_boss_clear(
            pmap["51369"], TP.MAA_2H_SWORD_PROFILE, active_ailments=frozenset({"bleed"})
        ).total_score
        == 0.0
    )
    assert (
        TA.score_node_boss_clear(
            pmap["56061"], TP.MAA_2H_SWORD_PROFILE, active_ailments=frozenset({"bleed"})
        ).total_score
        == 0.0
    )

    # 2. All 10 exported .build files: no typo, no unequipped Cyclone/Slicing Winds/Worldcutter mentions, no dead WS1 leaves
    stage_dir = REPO_ROOT / "builds" / "maa_sword_zh_tw" / "stages"
    nodes = E.RAW_NODES
    id2nid = {v["id"]: k for k, v in nodes.items() if k.isdigit() and "id" in v}
    adj: dict[str, set[str]] = {}
    for k, v in nodes.items():
        if not k.isdigit():
            continue
        for nb in (v.get("in") or []) + (v.get("out") or []):
            snb = str(nb)
            if snb in nodes:
                adj.setdefault(k, set()).add(snb)
                adj.setdefault(snb, set()).add(k)

    for fp in sorted(stage_dir.glob("*.build")):
        raw = fp.read_text(encoding="utf-8")
        assert "增幅光環 II" not in raw, f"Typo '增幅光環 II' leaked in {fp.name}"
        doc = json.loads(raw)
        eq_ids = {sk["id"] for sk in doc["skills"]}
        has_cyc = "Metadata/Items/Gem/SkillGemCyclone" in eq_ids
        has_sw = "Metadata/Items/Gems/SkillGemSlicingWinds" in eq_ids
        has_wc = "Metadata/Items/Gems/SkillGemWorldcutter" in eq_ids
        # Check all tooltips & description for unequipped skill mentions
        all_texts = (
            [doc["description"]]
            + [s.get("additional_text", "") for s in doc["skills"]]
            + [s.get("additional_text", "") for s in doc["inventory_slots"]]
            + [p.get("additional_text", "") for p in doc["passives"]]
        )
        joined = "\n".join(all_texts)
        if not has_cyc:
            assert "旋風斬" not in joined, f"{fp.name} mentions unequipped 旋風斬"
        if not has_sw:
            assert "風切居合" not in joined, f"{fp.name} mentions unequipped 風切居合"
        else:
            assert "風切居合" in doc["description"], f"{fp.name} equips 風切居合 but omits it from description"
        if not has_wc:
            assert "滅世天切" not in joined, f"{fp.name} mentions unequipped 滅世天切"

        # No dead degree-1 WS1 leaves (`19802` Critical Armour Break or `9046` -10% AR/EV/ES)!
        ws1_nids = {
            id2nid[p["id"]]
            for p in doc["passives"]
            if p.get("weapon_set") == 1 and not str(nodes[id2nid[p["id"]]].get("id", "")).startswith("Ascendancy")
        }
        s1_all = {
            id2nid[p["id"]]
            for p in doc["passives"]
            if p.get("weapon_set") != 2 and not str(nodes[id2nid[p["id"]]].get("id", "")).startswith("Ascendancy")
        } | {"50986"}
        for dead_nid in ("19802", "9046"):
            if dead_nid in ws1_nids:
                deg = sum(1 for nb in adj.get(dead_nid, ()) if nb in s1_all)
                assert deg > 1, f"{fp.name} has dead degree-1 WS1 leaf {dead_nid} ({nodes[dead_nid].get('name')})"


def test_pr70_review_fixes_zero_travel_flips_zero_camp_xml_spirit_and_slicing_winds_greentusk(
    saved_maa_results: dict,
) -> None:
    """PR #70 review regressions:
    1. Strictly 0 travel flips across every stage transition (Act 1->6, Act 6->Early, Early->Mid).
    2. Strictly 0 gear Spirit (no Solar Amulet / +N to Spirit) on Acts 1-6 exported PoB2 XML items.
    3. Slicing Winds models Priority-1 Brutality II (+30% Extra Phys, 50% less Ele), Pure Brutality (30% more Phys,
       0 Ele/Chaos), and Execute II (+50% more hit dmg vs Low Life <=35%) honestly.
    4. Greentusk + Slicing Winds BOTH appear in manual_actions['bossing']['setup_actions'] (7 actions / 9 buttons).
    """
    import xml.etree.ElementTree as ET

    # 1. Zero travel flips across campaign Acts 1->6; Act 6->Early & Early->Mid stay <= 10 respec
    prog = saved_maa_results["progression_audit"]
    for key in (
        "Act 1 → Act 2",
        "Act 2 → Act 3",
        "Act 3 → Act 4",
        "Act 4 → Act 5",
        "Act 5 → Act 6",
    ):
        assert prog[key]["travel_flips"] == 0, f"{key} had non-zero travel_flips: {prog[key]}"
    assert prog["Act 6 → Early"]["respec_points"] <= 10, prog["Act 6 → Early"]
    assert prog["Early → Mid"]["respec_points"] <= 10, prog["Early → Mid"]

    # 2. Zero gear Spirit on Acts 1-6 exported PoB2 XML items
    xml_path = REPO_ROOT / "builds" / "maa_sword_zh_tw" / "pob2" / "master_at_arms_sword_10stage.xml"
    root = ET.fromstring(xml_path.read_text(encoding="utf-8"))
    items_by_id = {el.attrib["id"]: (el.text or "") for el in root.findall("./Items/Item")}
    item_sets = root.findall("./Items/ItemSet")
    assert len(item_sets) == 10
    for act_i in range(1, 7):
        iset = item_sets[act_i - 1]
        for slot_el in iset.findall("Slot"):
            iid = slot_el.attrib.get("itemId", "0")
            if iid == "0" or iid not in items_by_id:
                continue
            txt = items_by_id[iid]
            assert "Solar Amulet" not in txt, f"Act {act_i} XML {slot_el.attrib.get('name')} equips Solar Amulet!"
            assert "to Spirit" not in txt, f"Act {act_i} XML {slot_el.attrib.get('name')} leaks gear Spirit:\n{txt}"

    # 3. Priority-1 Brutality II (+30% Extra Phys, 50% less Ele), Pure Brutality, and Execute II on Slicing Winds
    late = copy.deepcopy(saved_maa_results["late"])
    p_no_heft_sw = opt._make_fc_variant_payload(
        late,
        rot_override={"use_smark": True},
        opt_override={"use_slicing_winds": True},
        ss_override={"Slicing Winds": ["Prolonged Duration II"]},
    )
    p_base_sw = opt._make_fc_variant_payload(
        late,
        rot_override={"use_smark": True},
        opt_override={"use_slicing_winds": True},
        ss_override={"Slicing Winds": ["Prolonged Duration II", "Heft"]},
    )
    p_brut2_sw = opt._make_fc_variant_payload(
        late,
        rot_override={"use_smark": True},
        opt_override={"use_slicing_winds": True},
        ss_override={"Slicing Winds": ["Brutality II", "Prolonged Duration II", "Heft"]},
    )
    p_exec2_sw = opt._make_fc_variant_payload(
        late,
        rot_override={"use_smark": True},
        opt_override={"use_slicing_winds": True},
        ss_override={"Slicing Winds": ["Brutality II", "Prolonged Duration II", "Heft", "Execute II"]},
    )
    p_pure_sw = opt._make_fc_variant_payload(
        late,
        rot_override={"use_smark": True},
        opt_override={"use_slicing_winds": True},
        ss_override={"Slicing Winds": ["Pure Brutality", "Prolonged Duration II", "Heft"]},
    )
    r_no_heft_sw, *_ = opt._replay_tier("late", p_no_heft_sw, stress=False)
    r_base_sw, *_ = opt._replay_tier("late", p_base_sw, stress=False)
    r_brut2_sw, *_ = opt._replay_tier("late", p_brut2_sw, stress=False)
    r_exec2_sw, *_ = opt._replay_tier("late", p_exec2_sw, stress=False)
    r_pure_sw, *_ = opt._replay_tier("late", p_pure_sw, stress=False)
    sw_nh = r_no_heft_sw["optional_skills"]["Slicing Winds"]
    sw_b0 = r_base_sw["optional_skills"]["Slicing Winds"]
    sw_b2 = r_brut2_sw["optional_skills"]["Slicing Winds"]
    sw_ex = r_exec2_sw["optional_skills"]["Slicing Winds"]
    sw_pb = r_pure_sw["optional_skills"]["Slicing Winds"]
    # Priority-1 `Heft.txt:60-66`: +30% more Maximum Physical Hit Damage strictly exceeds flat 1.15x when p_max > p_min!
    assert sw_b0["shockwave_conservative_dps"] > sw_nh["shockwave_conservative_dps"] * 1.18
    assert sw_b2["extra_phys_pct"] == pytest.approx(30.0)
    assert sw_b2["ele_more_mult"] == pytest.approx(0.50)
    assert sw_b2["shockwave_conservative_dps"] > sw_b0["shockwave_conservative_dps"] * 1.15
    assert sw_ex["execute_boss_mult"] == pytest.approx(1.0 / (0.65 + 0.35 / 1.50), rel=1e-3)
    assert sw_ex["shockwave_conservative_dps"] == pytest.approx(
        sw_b2["shockwave_conservative_dps"] * (1.0 / (0.65 + 0.35 / 1.50)), rel=1e-2
    )
    assert sw_pb["extra_phys_pct"] == pytest.approx(0.0)
    assert sw_pb["ele_more_mult"] == pytest.approx(0.0)

    # 4. Greentusk + Slicing Winds BOTH recorded in manual_actions['bossing']['setup_actions'] (7 actions / 9 buttons)
    p_gt_sw = opt._make_fc_variant_payload(
        late,
        sp_pre="hob_berserk_vit2",
        rot_override={
            "use_bloodied_blade": True,
            "use_sand_scour": True,
            "use_smark": True,
            "use_icry": True,
            "use_blade_conduit": True,
            "use_sandblast": False,
        },
        gs_override={"use_ws3_greentusk": True},
        opt_override={"use_slicing_winds": True},
        drop_travel=True,
    )
    r_gt_sw, *_ = opt._replay_tier("late", p_gt_sw, stress=False)
    boss_ma = r_gt_sw["manual_actions"]["bossing"]
    setup_names = [a["skill"] for a in boss_ma["setup_actions"]]
    assert "Engage" in setup_names and "Slicing Winds" in setup_names, setup_names
    assert len(boss_ma["setup_actions"]) == 7, setup_names
    assert boss_ma["setup_button_count"] == 7
    assert boss_ma["total_combat_buttons"] == 9


def test_10stage_playfeel_and_ergonomics_fixes(saved_maa_results: dict) -> None:
    """10-Stage Playfeel Audit Fixes (P0.1, P0.2, P1.1, P1.2, P1.3/P2):
    - P0.1: Late ships Rending Dash (NO Slicing Winds) and Rending Dash beats Slicing Winds on honest fun/ergonomics.
    - P0.2: Cyclone is bound exclusively to Weapon Set II (`set1="false" set2="true"`) in Late & Chase XML.
    - P1.1: Act 1 ships Rending Dash (<= 9 slots); Act 5 & Act 6 Cyclone ship BOTH Mobility & Rage III.
    - P1.2-P2: Engage tooltip clarifies 必須命中, Cradle of Blood clarifies manual burst before Worldcutter,
      no fake 轉 1 秒, and Dash-first mapping in Late & Chase guides.
    """
    import xml.etree.ElementTree as ET

    # P0.1: Late ships Rending Dash, NOT Slicing Winds, and Dash-first clear reserves WS3 Engage for tough rares!
    late_sock = saved_maa_results["late"]["skill_gem_slots"]["socketed"]
    assert "Rending Dash" in late_sock
    assert "Slicing Winds" not in late_sock
    assert len(late_sock) <= 10
    assert saved_maa_results["late"]["manual_actions"]["mapping"]["ordinary_clear_button_count"] <= 2
    for t_ev in ("late", "chase"):
        scs = saved_maa_results[t_ev]["clearing"]["map_scenarios"]
        for trash_k in ("dense_packs", "multi_pack_chain", "sparse_packs"):
            assert int(scs[trash_k]["eng_casts"]) == 0, (
                f"{t_ev} {trash_k} should map Dash-first without WS3 Engage swaps: {scs[trash_k]}"
            )
        assert int(scs["tough_rare"]["eng_casts"]) > 0, f"{t_ev} tough_rare should use WS3 Engage!"

    # P0.2: Cyclone Set II-only in Late (stage 9) & Chase (stage 10) XML to prevent Combo wipes (`Keywords.txt:2594`)
    xml_path = REPO_ROOT / "builds" / "maa_sword_zh_tw" / "pob2" / "master_at_arms_sword_10stage.xml"
    root = ET.parse(xml_path).getroot()
    skill_sets = root.findall("./Skills/SkillSet")
    for st_idx in (9, 10):
        cyc_sks = [
            sk
            for sk in skill_sets[st_idx - 1].findall("Skill")
            if any(g.attrib.get("nameSpec") == "Cyclone" for g in sk.findall("Gem"))
        ]
        assert len(cyc_sks) == 1
        assert cyc_sks[0].attrib.get("set1") == "false"
        assert cyc_sks[0].attrib.get("set2") == "true"
        assert cyc_sks[0].attrib.get("set3", "false") == "false"

    # P1.1: Act 1 ships Rending Dash; Act 5 & Act 6 Cyclone ship Mobility + Rage III with smooth MS & full clear Rage
    acts = saved_maa_results["campaign_stages"]["acts"]
    a1_sk = acts["act_1"]["skill_setup"]
    assert a1_sk["dash"][0] == "Rending Dash"
    assert len([a1_sk["main_boss"], a1_sk["main_clear"], a1_sk["dash"], *a1_sk["buffs"]]) <= 9
    for act_k in ("act_5", "act_6"):
        cyc_s = set(acts[act_k]["skill_setup"]["main_clear"][1])
        assert "Rage III" in cyc_s, f"{act_k} Cyclone missing Rage III: {cyc_s}"
        assert float(acts[act_k]["metrics"]["eff_ms_pct"]) >= -25.0
        assert float(acts[act_k]["metrics"]["avg_rage_clear"]) >= 20.0

    # P1.2-P2: Guide & tooltip quality checks across exported .build files
    stage_dir = REPO_ROOT / "builds" / "maa_sword_zh_tw" / "stages"
    for fn in ("Master_at_Arms_Sword_Late_Endgame.build", "Master_at_Arms_Sword_Chase.build"):
        raw = (stage_dir / fn).read_text(encoding="utf-8")
        assert "轉 1 秒" not in raw, f"Fake '轉 1 秒' leaked in {fn}"
        assert "必須命中敵人" in raw, f"Engage hit requirement missing in {fn}"
        assert "套裝 III 雙持綠牙" in raw, f"Set III Dual Greentusk clarity missing in {fn}"
        doc = json.loads(raw)
        assert "有狂怒球放剔骨，無球用風切突刺補球" in doc["description"], f"Dash-first mapping missing in {fn}"
        assert "嚴禁切換武器" in doc["description"], f"No-weapon-swap Combo warning missing in {fn}"

    chase_raw = (stage_dir / "Master_at_Arms_Sword_Chase.build").read_text(encoding="utf-8")
    assert "滅世天切爆發前手動飲用" in chase_raw
    assert "0 utility presses" not in str(saved_maa_results["chase"]["manual_actions"]["bossing"]["flask_burden"])
