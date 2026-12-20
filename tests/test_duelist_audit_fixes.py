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
    assert std_delta > exp_delta > 0.0, f"Expected Slumborn Std delta ({std_delta}) > Exp delta ({exp_delta}) > 0"


def test_h2_cradle_of_blood_additive_extra_phys_zero_cyclone_upfront_and_xml_parity(saved_maa_results: dict) -> None:
    """H2: Cradle of Blood is additive Extra Phys inside eval_damage_hit, 0 upfront Cyclone charges, roll=3 == XML."""
    p_off = _clean_chase_base(saved_maa_results)
    p_off["use_cradle_of_blood"] = False
    p_off["gear_spec"] = {**p_off["gear_spec"], "use_cradle_of_blood": False}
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
    # strictly smaller than naive post-hoc `1 + 0.85 * boss_pct/100`!
    boss_ratio = float(r_on["bossing"]["exp_eff_dps_32m"]) / max(1.0, float(r_off["bossing"]["exp_eff_dps_32m"]))
    assert boss_ratio > 1.0
    assert boss_ratio < 1.0 + (boss_pct / 100.0) * 0.85, (
        f"Boss DPS ratio {boss_ratio:.4f} should show additive Extra Phys diminishing returns (< {1.0 + (boss_pct / 100.0) * 0.85:.4f})"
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
    p_base.setdefault("manual_actions", {}).setdefault("rotation_flags", {})["use_shock_and_awe"] = False
    p_base["use_shock_and_awe"] = False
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
    p_sa.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
        {"use_shock_and_awe": True, "use_slicing_winds": False}
    )
    p_sa["use_shock_and_awe"] = True
    p_sa["use_slicing_winds"] = False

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
