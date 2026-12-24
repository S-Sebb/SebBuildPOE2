"""Unit tests for Duelist Late/Chase two-phase `core.fun_comfort` selection."""

from __future__ import annotations

import pytest

from sebbuild_poe2.maa_sword import optimizer as opt


def _base_res(
    *,
    std_dps: float = 1_000_000.0,
    exp_dps: float = 1_000_000.0,
    clear_dps: float = 400_000.0,
    radius_m: float = 3.5,
    cyc_ms_pct: float = 0.0,
    ehp: float = 12_500.0,
    life: float = 3100.0,
    phys_mh: float = 5600.0,
    min_life_pct: float = 75.0,
    sustain_ok: bool = True,
    clear_sustain_ok: bool = True,
    active_spirit_gems: list[str] | None = None,
    hob_bonus_pct: float = 2.0,
    hoa_bonus_pct: float = 0.0,
    clear_shock_mult: float = 1.0,
    optional_skills: dict | None = None,
    map_stance_mode: str = "none",
    use_bb: bool = False,
    use_ss: bool = False,
    boss_cyc_enh: bool = False,
    boss_wc_sand: bool = False,
    ordinary_clear_btns: int = 1,
    boss_total_btns: int = 3,
    squire_skills: list[str] | None = None,
    squire_smark_casts: int = 0,
    knight_standard: str = "none",
    knight_banner_uptime: float = 0.0,
    honourbound_uptime: float = 0.0,
    asc_nodes: list[str] | None = None,
    asc_id: str = "Duelist1",
    asc_name: str = "Master at Arms",
    giants_blood: bool = False,
    sword_base: str = "Greatsword",
    arch_id: str = "test_arch",
) -> dict:
    return {
        "arch_id": arch_id,
        "asc_id": asc_id,
        "asc_name": asc_name,
        "asc_nodes": asc_nodes if asc_nodes is not None else ["62386", "50042", "8478"],
        "giants_blood": giants_blood,
        "gear_spec": {"sword_base": sword_base, "giants_blood": giants_blood},
        "active_spirit_gems": active_spirit_gems if active_spirit_gems is not None else ["Herald of Blood", "Berserk"],
        "spirit": {"used": 90, "total": 100},
        "offense": {
            "std": {"eff_dps_32m": std_dps},
            "exp": {"eff_dps_32m": exp_dps},
            "sustain_detail": {"sustain_ok": sustain_ok},
        },
        "bossing": {
            "std_eff_dps_32m": std_dps,
            "exp_eff_dps_32m": exp_dps,
            "boss_cyclone_enhanced": boss_cyc_enh,
            "boss_wc_sand_enhanced": boss_wc_sand,
        },
        "clearing": {
            "clear_dps": clear_dps,
            "clear_cyc_radius_m": radius_m,
            "clear_cyc_ms_pct": cyc_ms_pct,
            "clear_sustain_ok": clear_sustain_ok,
            "herald_of_blood_clear_bonus_pct": hob_bonus_pct,
            "herald_of_ash_clear_bonus_pct": hoa_bonus_pct,
            "clear_shock_mult": clear_shock_mult,
            "map_stance_mode": map_stance_mode,
            "map_cyclone_enhanced": map_stance_mode in ("blood", "sand"),
        },
        "defenses": {
            "life": life,
            "static_phys_mh": phys_mh,
            "pob_total_ehp_est": ehp,
            "stress_diagnostics": {"observed_min_life_pct": min_life_pct},
        },
        "mobility": {"clear_cyclone_ms_pct": cyc_ms_pct},
        "manual_actions": {
            "mapping": {
                "movement_inputs": ["Rending Dash"],
                "ordinary_clear_button_count": ordinary_clear_btns,
                "combat_button_count": ordinary_clear_btns,
            },
            "bossing": {
                "setup_actions": [],
                "total_combat_buttons": boss_total_btns,
            },
            "rotation_flags": {
                "use_bloodied_blade": use_bb,
                "use_sand_scour": use_ss,
            },
        },
        "duelist_mechanics": {
            "squire_automated_skills": squire_skills or [],
            "squire_smark_casts_48cyc": squire_smark_casts,
        },
        **(
            {
                "knight_summary": {
                    "standard": knight_standard,
                    "banner_uptime": knight_banner_uptime,
                    "honourbound_uptime": honourbound_uptime,
                    "honourbound_wave_conservative_dps": 1000.0 if honourbound_uptime > 0 else 0.0,
                }
            }
            if asc_id == "Duelist2"
            else {}
        ),
        **({"optional_skills": optional_skills} if optional_skills is not None else {}),
    }


def test_herald_no_fake_credit_for_hoa_or_unshocked_hot() -> None:
    hoa_zero = _base_res(active_spirit_gems=["Herald of Ash"], hob_bonus_pct=0.0, hoa_bonus_pct=0.0)
    assert opt.extract_maa_fun_comfort_metrics(hoa_zero, "late").herald_active_and_verified is False

    hot_unshocked = _base_res(active_spirit_gems=["Herald of Thunder"], clear_shock_mult=1.0)
    assert opt.extract_maa_fun_comfort_metrics(hot_unshocked, "late").herald_active_and_verified is False

    hot_shocked = _base_res(active_spirit_gems=["Herald of Thunder"], clear_shock_mult=1.2)
    assert opt.extract_maa_fun_comfort_metrics(hot_shocked, "late").herald_active_and_verified is True

    hob_zero_bleed = _base_res(active_spirit_gems=["Herald of Blood"], hob_bonus_pct=0.0)
    assert opt.extract_maa_fun_comfort_metrics(hob_zero_bleed, "late").herald_active_and_verified is False

    hob_ok = _base_res(active_spirit_gems=["Herald of Blood"], hob_bonus_pct=1.8)
    assert opt.extract_maa_fun_comfort_metrics(hob_ok, "late").herald_active_and_verified is True


def test_optional_skills_and_knight_auto_utility_metrics() -> None:
    res = _base_res(
        asc_id="Duelist2",
        asc_name="Knight",
        asc_nodes=["39383", "39210", "36189", "52006"],
        active_spirit_gems=["Blink", "Berserk"],
        optional_skills={
            "Blink": {"active": True, "cooldown_s": 2.4},
            "Echoing Strikes": {"active": False, "can_echo_worldcutter": False},
            "Shock and Awe": {"active": True, "uptime": 0.45},
            "Slicing Winds": {"active": False, "uptime": 0.0},
        },
        squire_skills=["Sniper's Mark"],
        squire_smark_casts=12,
        knight_standard="ezomyte",
        knight_banner_uptime=0.8,
        honourbound_uptime=0.6,
        ordinary_clear_btns=1,
        boss_total_btns=2,
    )
    m = opt.extract_maa_fun_comfort_metrics(res, "late")
    assert m.has_blink is True
    assert m.blink_cd_s == pytest.approx(2.4)
    assert m.herald_active_and_verified is False
    assert set(m.flashy_trigger_sources) == {"shock_and_awe", "honourbound_blade"}
    assert m.flashy_trigger_count == 2
    # Shock and Awe is a 13s periodic buff -> counted in periodic_buff_buttons, NOT inflating every-pack clear_active_buttons
    assert m.clear_active_buttons == 1
    assert m.periodic_buff_buttons == 1
    assert m.boss_active_buttons == 3  # 2 base + Shock and Awe
    assert m.auto_utility_comfort is True
    # Strict Criterion D: Rending Dash is a travel skill, NOT a teleport attack (only active Eviscerate / Infernal Step)
    assert m.has_teleport_attack is False
    assert m.has_fast_travel_skill is True


def test_zero_invisible_buff_credit_and_no_passive_oro_infernal_step_credit() -> None:
    from sebbuild_poe2.core import fun_comfort as fc

    # Equipped Oro's Sacrifice + War/Dread/Defiance Banner + Berserk + Giant's Blood + Mageblood + Cradle of Blood
    # with NO active Infernal Step and NO verified Herald -> ZERO visual / auto-trigger / other-fun credit!
    res = _base_res(
        active_spirit_gems=["War Banner", "Dread Banner", "Defiance Banner", "Berserk"],
        hob_bonus_pct=0.0,
        hoa_bonus_pct=0.0,
        clear_shock_mult=1.0,
        giants_blood=True,
        sword_base="Oro's Sacrifice",
    )
    res["gear_spec"].update(
        {"belt_mode": "mageblood_crit_jade_res", "ring2_mode": "bereks_grip", "use_cradle_of_blood": True}
    )
    res["cradle_of_blood"] = {"active": True, "bloodwell_extra_phys_pct": 14.0}
    res["manual_actions"]["mapping"]["movement_inputs"] = []
    res["flashiness"] = {
        "verified_visual_sources": [
            "berserk",
            "war_banner",
            "dread_banner",
            "defiance_banner",
            "giants_blood",
            "mageblood",
            "cradle_of_blood",
            "bereks_grip",
        ],
        "verified_auto_trigger_sources": ["berserk", "bannerlord", "sand_scour", "blood_stance", "echoing_strikes"],
        "verified_other_fun_sources": [
            "mageblood",
            "cradle_of_blood",
            "ryslathas_coil",
            "sable_edge",
            "meginords_girdle",
        ],
    }
    m = opt.extract_maa_fun_comfort_metrics(res, "chase")
    assert fc.resolve_visual_sources(m) == ()
    assert fc.resolve_auto_trigger_sources(m) == ()
    assert fc.resolve_other_fun_sources(m) == ()
    assert m.has_teleport_attack is False
    crit = fc.evaluate_fun_criteria(m)
    assert crit["B"] is False and crit["C"] is False and crit["E"] is False


def test_select_winner_enforces_separate_std_exp_and_clear_floors() -> None:
    # Unified 3-axis optimum: boss=1.0M, clear=400k, expedition_clear=200k -> 75% floor is boss>=750k, clear>=300k, exp_clear>=150k
    ref_rows = [
        {
            "label": "opt",
            "std_eff_dps_32m": 1_000_000.0,
            "exp_eff_dps_32m": 1_000_000.0,
            "clear_dps": 400_000.0,
            "expedition_clear_dps": 200_000.0,
        },
    ]
    ref, ref_meta = opt.build_maa_damage_optimum_ref("late", ref_rows)

    # Candidate A: huge comfort (Blink + HoB + high MS) passes Boss (950k) & Clear (380k) but fails Expedition Clear (130k < 150k)
    cand_cheese = _base_res(
        arch_id="cheese_exp",
        std_dps=950_000.0,
        exp_dps=950_000.0,
        clear_dps=380_000.0,
        cyc_ms_pct=45.0,
        active_spirit_gems=["Blink", "Herald of Blood"],
        optional_skills={"Blink": {"active": True, "cooldown_s": 2.0}},
    )
    cand_cheese["clearing"]["expedition_clear_dps"] = 130_000.0
    # Candidate B: passes Boss, Clear, Expedition Clear with Blink, Blood Waves + HoB, EHP headroom, & 1-btn clear (>= 5/7 criteria)
    cand_fun = _base_res(
        arch_id="fun_ok",
        std_dps=780_000.0,
        exp_dps=780_000.0,
        clear_dps=320_000.0,
        cyc_ms_pct=20.0,
        ehp=12_800.0,
        map_stance_mode="blood",
        active_spirit_gems=["Blink", "Herald of Blood"],
        optional_skills={"Blink": {"active": True, "cooldown_s": 2.5, "uhtred_constellation": True}},
    )
    cand_fun["clearing"]["expedition_clear_dps"] = 160_000.0
    cand_fun["mobility"]["clear_walk_ms_pct"] = 30.0
    # Candidate C: raw damage winner (1M/400k/200k) without Blink and slow MS (fails fun gate!)
    cand_dmg = _base_res(
        arch_id="dmg_opt",
        std_dps=1_000_000.0,
        exp_dps=1_000_000.0,
        clear_dps=400_000.0,
        cyc_ms_pct=-5.0,
        active_spirit_gems=["Berserk"],
        hob_bonus_pct=0.0,
    )
    cand_dmg["clearing"]["expedition_clear_dps"] = 200_000.0
    # Candidate D: fails hard_ok despite highest score
    cand_illegal = _base_res(
        arch_id="illegal",
        std_dps=1_000_000.0,
        exp_dps=1_000_000.0,
        clear_dps=400_000.0,
        cyc_ms_pct=80.0,
        map_stance_mode="blood",
        active_spirit_gems=["Blink", "Herald of Blood"],
        optional_skills={"Blink": {"active": True, "cooldown_s": 1.5, "uhtred_constellation": True}},
    )
    cand_illegal["clearing"]["expedition_clear_dps"] = 200_000.0

    win, bd, summary = opt.select_maa_fun_comfort_winner(
        "late",
        [
            (cand_cheese, True, "cheese"),
            (cand_fun, True, "fun"),
            (cand_dmg, True, "dmg"),
            (cand_illegal, False, "illegal"),
        ],
        ref,
        ref_meta,
    )
    assert win["arch_id"] == "fun_ok"
    assert bd["std_ratio"] == pytest.approx(0.78)
    assert bd["exp_ratio"] == pytest.approx(0.78)
    assert bd["clear_ratio"] == pytest.approx(0.80)
    assert bd["expedition_clear_ratio"] == pytest.approx(0.80)
    assert int(bd["criteria_met_count"]) >= 5
    assert isinstance(bd["criteria"], dict) and set(bd["criteria"].keys()) == {"A", "B", "C", "D", "E", "F", "G"}
    assert summary["pool_hard_ok"] == 3
    assert summary["pool_passing_floor"] == 2
    assert summary["pool_passing_fun_gate"] == 2
    assert summary["pool_passing_both"] == 1


def test_final_polish_and_validation_strictly_reject_below_5_of_7_fun_gate() -> None:
    """PR 3 Review Item 1: final polish AND final validation MUST reject criteria_met_count < 5 even if passes_floor == 1.0."""
    ref_meta = {
        "opt_boss_std": 1_000_000.0,
        "opt_boss_exp": 1_000_000.0,
        "opt_boss_min": 1_000_000.0,
        "opt_clear": 400_000.0,
        "threshold_frac": 0.75,
    }
    # Fails fun gate (criteria_met_count < 5) despite 100% damage floors (passes_floor == 1.0)!
    boring_high_dps = _base_res(
        arch_id="boring_high_dps",
        std_dps=1_000_000.0,
        exp_dps=1_000_000.0,
        clear_dps=400_000.0,
        cyc_ms_pct=-5.0,
        active_spirit_gems=["Berserk"],
        hob_bonus_pct=0.0,
    )
    boring_high_dps["search_evidence"] = {"damage_optimum_ref": dict(ref_meta)}
    assert opt._passes_fc_polish_gate("late", boring_high_dps) is False
    with pytest.raises(AssertionError, match="fun_comfort gate"):
        opt.validate_final_fun_comfort_gate("late", boring_high_dps)

    # Passes BOTH damage floors AND >= 5/7 fun criteria!
    fun_ok = _base_res(
        arch_id="fun_ok",
        std_dps=850_000.0,
        exp_dps=850_000.0,
        clear_dps=340_000.0,
        cyc_ms_pct=20.0,
        ehp=12_800.0,
        map_stance_mode="blood",
        active_spirit_gems=["Blink", "Herald of Blood"],
        optional_skills={"Blink": {"active": True, "cooldown_s": 2.5, "uhtred_constellation": True}},
    )
    fun_ok["mobility"]["clear_walk_ms_pct"] = 30.0
    fun_ok["search_evidence"] = {"damage_optimum_ref": dict(ref_meta)}
    assert opt._passes_fc_polish_gate("late", fun_ok) is True
    bd_out = opt.validate_final_fun_comfort_gate("late", fun_ok)
    assert bd_out is not None
    assert int(bd_out["criteria_met_count"]) >= 5
    assert isinstance(bd_out["criteria"], dict) and set(bd_out["criteria"].keys()) == {
        "A",
        "B",
        "C",
        "D",
        "E",
        "F",
        "G",
    }
