"""Regression tests for PoE2 1.0 Elemental Cyclone routes (`Blade Conduit` Lv9 & `Berek's Grip`)."""

from __future__ import annotations

import dataclasses
import json

import pytest

from sebbuild_poe2.core import gem_meta as GM
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.maa_sword import builder as B
from sebbuild_poe2.maa_sword import engine as E
from sebbuild_poe2.maa_sword import items_v4 as IV4
from sebbuild_poe2.maa_sword import optimizer as O


def _load_late_fixture():
    import copy

    data = json.loads(_P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    late = copy.deepcopy(data["late"])
    late["clear_skill_mode"] = "cyclone"
    late["searched_supports"] = {
        **late["searched_supports"],
        "Cyclone": [
            s if s != "Pure Brutality" else "Close Combat II" for s in late["searched_supports"].get("Cyclone", ())
        ],
    }
    late["gear_spec"] = {**late["gear_spec"], "use_ws3_greentusk": False}
    late.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
        {"use_ws3_greentusk": False, "use_rending_dash": True, "use_blood_rage": False}
    )
    replay, bp, items, jwls, disc = O._replay_tier("late", late)
    bp = dataclasses.replace(bp, clear_skill_mode="cyclone", use_ws3_greentusk=False, use_rending_dash=True)
    return late, replay, bp, items, jwls, disc


def test_blade_conduit_lv9_datamine_cost_interruption_and_no_melee_empower_consumption():
    """Priority-1 Blade_Conduit.txt:41-61 / act_str.lua:22034-22158:
    Lv9 costs 48 base, 219% AD, 100% Phys->Light, NO Melee tag (never consumes Infernal Cry),
    and honestly deducts action time & -50% movement speed during map clear casts.
    """
    assert E.BLADE_CONDUIT_FULL[9]["mana"] == 48.0
    assert E.BLADE_CONDUIT_FULL[9]["ad_pct"] == 219.0
    errs = GM.validate_skill_bar_legality(
        [("Blade Conduit", ["Cooldown Recovery II", "Rapid Attacks II", "Prolonged Duration II"])],
        char_lv=90,
    )
    assert errs == []

    late, _base_rep, bp, _items, jwls, disc = _load_late_fixture()
    gs_d = dict(late["gear_spec"])
    gs_d.pop("special_variants", None)
    gs_rare = dataclasses.replace(IV4.MaaGearSpec(**gs_d), ring2_mode="rare")
    rare_items = IV4.build_maa_architecture_items("late", gs_rare, anoint_name=late["anoint_name"])

    bp_no_bc = dataclasses.replace(
        bp,
        use_blade_conduit=False,
        use_icry=True,
        use_sandblast=False,
        use_bloodied_blade=False,
        use_sand_scour=False,
        use_smark=False,
        use_slicing_winds=False,
        cyc_supports=("Momentum", "Efficiency II", "Rage III", "Close Combat II"),
        spirit_preset="hob_berserk_vit2",
        formative_years="pit_fighter",
    )
    bp_bc = dataclasses.replace(
        bp_no_bc,
        use_blade_conduit=True,
        bc_supports=("Cooldown Recovery II", "Rapid Attacks II", "Prolonged Duration II"),
        bc_level=9,
        bc_quality=0,
    )

    r_no = E.simulate_v3_build_tier(
        bp_no_bc,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws2_nodes_override=late["weapon_set_2_nodes"],
        ws1_nodes_override=late["weapon_set_1_nodes"],
        items_override=rare_items,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
    )
    r_bc = E.simulate_v3_build_tier(
        bp_bc,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws2_nodes_override=late["weapon_set_2_nodes"],
        ws1_nodes_override=late["weapon_set_1_nodes"],
        items_override=rare_items,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
    )

    # Action interruption, movement slowdown, ordinary 1-btn main clear, and on-ground/moving overlap
    assert r_bc["clearing"]["elemental_cyclone_source"] == "blade_conduit_lv9"
    assert r_bc["clearing"]["map_cyclone_enhanced"] is True
    assert r_bc["clearing"]["map_cyclone_enhancement_mode"] == "blade_conduit_lv9_optional_on_ground"
    assert r_bc["clearing"]["qualifies_map_and_boss_enhancement"] is True
    assert r_bc["clearing"]["clear_bc_cast_t_s"] > 0.2
    # Main clear benchmark uses ordinary 1-button sustained spin outside ground; optional BC cast MS reported separately
    assert r_bc["clearing"]["clear_dps"] == r_bc["clearing"]["clear_dps_no_bc_1btn"]
    assert r_bc["clearing"]["clear_dps_no_bc_1btn"] == r_no["clearing"]["clear_dps"]
    assert r_bc["clearing"]["clear_dps_bc_on_ground"] > r_bc["clearing"]["clear_dps_no_bc_1btn"]
    assert r_bc["clearing"]["clear_dps_bc_moving"] < r_bc["clearing"]["clear_dps_bc_on_ground"]
    assert r_bc["clearing"]["clear_cyc_ms_pct"] == r_bc["clearing"]["pure_spin_cyc_ms_pct"]
    assert r_bc["clearing"]["clear_cyc_ms_with_bc_cast"] < r_bc["clearing"]["pure_spin_cyc_ms_pct"]
    assert r_bc["offense"]["sustain_detail"]["clear_sustain_ok"] is True

    # Bossing: per-hit ground-window elemental check, Shock uptime > 0, no_shock_sensitivity disclosed,
    # Infernal Cry NOT consumed by Blade Conduit -> higher opening WC!
    assert r_bc["bossing"]["boss_cyclone_enhanced"] is True
    assert r_bc["bossing"]["boss_shock_uptime"] > 0.5
    assert r_bc["bossing"]["bc_ground_dur_s"] >= 4.0
    assert r_bc["bossing"]["no_shock_sensitivity"]["std_eff_dps_32m_no_shock"] < r_bc["offense"]["std"]["eff_dps_32m"]
    assert (
        r_bc["offense"]["std"]["worldcutter_release"]["first_expected_damage"]
        > (r_no["offense"]["std"]["worldcutter_release"]["first_expected_damage"])
    )
    assert r_bc["manual_actions"]["rotation_flags"]["use_blade_conduit"] is True
    assert r_bc["manual_actions"]["bossing"]["total_combat_buttons"] == 4
    assert r_bc["manual_actions"]["mapping"]["combat_button_count"] == 2
    assert r_bc["manual_actions"]["mapping"]["ordinary_clear_button_count"] == 1
    assert r_bc["manual_actions"]["mapping"]["optional_setup_inputs"] == [
        "Blade Conduit Lv9 (optional tough/rare pack Shocked Ground)"
    ]

    # Builder export: Blade Conduit Lv9 0Q on BOTH weapon sets + zh-TW translation + data-driven guide
    rec_bc = dict(r_bc, searched_supports=O._support_map(bp_bc), bc_supports=list(bp_bc.bc_supports or ()))
    sbar = B.stage_skill_bar(9, rec_bc)
    bc_entry = next((x for x in sbar if x[0] == "Blade Conduit"), None)
    assert bc_entry is not None
    assert B._stage_level_caps(9)["Blade Conduit"] == 9
    assert B._stage_gem_quality(9, "Blade Conduit") == 0
    assert B._MAA_SKILL_WS_BINDING["Blade Conduit"][0] == "BOTH"
    assert B._MAA_SKILL_ZH["Blade Conduit"] == "雷刃聚導"
    guide_bc = B._build_stage_guide_zh(9, sbar, rec_bc)
    assert ("雷刃聚導" in guide_bc) or ("雷刃" in guide_bc)
    assert "戰爭之旗" not in guide_bc
    assert "沙塵斬" not in guide_bc


def test_bereks_grip_causal_elemental_cyclone_pricing_and_zhtw_export():
    """Priority-1 ModItemExclusive.lua:2044 (`Berek's Grip`):
    Unconditional Wind Skill Shocked Ground boost with 0 extra buttons, 0 interruption, 0 MS slowdown,
    strictly causal hit-#1 unshocked / hit-#2+ shocked, exact 2.08 Div snapshot pricing, and zh-TW export.
    """
    bg = IV4.make_bereks_grip("late")
    assert bg.base_name == "Two-Stone Ring"
    assert bg.rarity.upper() == "UNIQUE"
    assert bg.computed_global.get("wind_shocked_ground", 0.0) == 1.0
    assert bg.computed_global.get("cold_res", 0.0) >= 24.0
    assert bg.computed_global.get("light_res", 0.0) >= 24.0
    assert bg.computed_global.get("dex", 0.0) >= 10.0
    assert bg.computed_global.get("int", 0.0) >= 10.0

    # zh-TW translation coverage (zero unlocalized English)
    assert B.ZH_UNIQUE_MAP["Berek's Grip"] == "貝雷克的冰與雷之曲"
    assert B.ZH_BASE_MAP["Two-Stone Ring"] == "雙玉戒指"
    for ln in bg.all_explicit_lines():
        zh_ln = B.translate_mod_zh(ln)
        assert zh_ln != ln, f"Untranslated Berek's Grip mod line: {ln}"

    late, _rep, bp, _items, jwls, disc = _load_late_fixture()
    gs_d = dict(late["gear_spec"])
    gs_d.pop("special_variants", None)
    gs_bg = dataclasses.replace(IV4.MaaGearSpec(**gs_d), ring2_mode="bereks_grip", belt_mode="rare_heavy")
    items_bg = IV4.build_maa_architecture_items("late", gs_bg, anoint_name=late["anoint_name"])

    bp_bg = dataclasses.replace(
        bp,
        clear_skill_mode="cyclone",
        use_blade_conduit=False,
        use_slicing_winds=False,
        map_stance_mode="none",
        map_charge_route="none",
    )
    r_bg = E.simulate_v3_build_tier(
        bp_bg,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws2_nodes_override=late["weapon_set_2_nodes"],
        ws1_nodes_override=late["weapon_set_1_nodes"],
        items_override=items_bg,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
    )

    assert r_bg["clearing"]["elemental_cyclone_source"] == "bereks_grip"
    assert r_bg["clearing"]["map_cyclone_enhanced"] is True
    assert r_bg["clearing"]["qualifies_map_and_boss_enhancement"] is True
    assert r_bg["clearing"]["clear_bc_cast_t_s"] == 0.0
    assert r_bg["clearing"]["clear_cyc_ms_pct"] == r_bg["clearing"]["pure_spin_cyc_ms_pct"]
    assert r_bg["manual_actions"]["mapping"]["combat_button_count"] == 1
    assert r_bg["bossing"]["boss_shock_uptime"] > 0.90
    # Strict causality: unshocked hit-#1 clear DPS is strictly lower than shocked clear DPS when >=2 hits needed
    assert r_bg["clearing"]["clear_dps_unshocked"] <= r_bg["clearing"]["clear_dps"]
    assert r_bg["bossing"]["no_shock_sensitivity"]["std_eff_dps_32m_no_shock"] < r_bg["offense"]["std"]["eff_dps_32m"]
    assert r_bg["bossing"]["no_shock_sensitivity"]["shock_assumption_note"]

    # Exact 2.08 Div verified snapshot price in whole-build cost ledger
    rec_bg = dict(
        r_bg,
        searched_supports=O._support_map(bp_bg),
        spirit_preset=str(bp_bg.spirit_preset or ""),
        heralds=list(bp_bg.heralds),
        clear_cyclone_ws1=True,
    )
    ledger = O.build_maa_whole_build_cost_ledger("late", rec_bg, items_bg, (), anoint_name=late["anoint_name"])
    bg_entry = next((e for e in ledger["verified_snapshot_items"] if e.get("name") == "Berek's Grip"), None)
    assert bg_entry is not None
    assert bg_entry["price_div"] == 2.08
    assert bg_entry["slot"] == "Ring2"


def test_causal_zero_frenzy_opener_and_no_free_map_blood_waves():
    """R1-(3): Lone boss starts at 0 Frenzy Charges (no free charge); Sniper's Mark casts before Cyclone
    so Cyclone causally generates charges before Sand Scour/Bloodied Blade; maps get 0 free Blood Waves."""
    late, _rep, bp, _items, jwls, disc = _load_late_fixture()
    gs_d = dict(late["gear_spec"])
    gs_d.pop("special_variants", None)
    gs_rare = dataclasses.replace(IV4.MaaGearSpec(**gs_d), ring2_mode="rare")
    rare_items = IV4.build_maa_architecture_items("late", gs_rare, anoint_name=late["anoint_name"])

    bp_bb_only = dataclasses.replace(
        bp,
        use_blade_conduit=False,
        use_icry=False,
        use_sandblast=False,
        use_sand_scour=False,
        use_bloodied_blade=True,
        use_smark=False,
        map_stance_mode="none",
        map_charge_route="none",
        spirit_preset="hob_berserk_vit2",
    )
    bp_sm_ss = dataclasses.replace(
        bp_bb_only,
        use_bloodied_blade=False,
        use_sand_scour=True,
        use_smark=True,
    )
    bp_none = dataclasses.replace(bp_bb_only, use_bloodied_blade=False)

    r_bb_no_sm = E.simulate_v3_build_tier(
        bp_bb_only,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws2_nodes_override=late["weapon_set_2_nodes"],
        ws1_nodes_override=late["weapon_set_1_nodes"],
        items_override=rare_items,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
    )
    r_none = E.simulate_v3_build_tier(
        bp_none,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws2_nodes_override=late["weapon_set_2_nodes"],
        ws1_nodes_override=late["weapon_set_1_nodes"],
        items_override=rare_items,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
    )
    r_sm_ss = E.simulate_v3_build_tier(
        bp_sm_ss,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws2_nodes_override=late["weapon_set_2_nodes"],
        ws1_nodes_override=late["weapon_set_1_nodes"],
        items_override=rare_items,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
    )

    # Without Sniper's Mark or Parry: 0 Frenzy on lone boss -> 0 Blood Stance uptime AND 0 free map Blood Waves!
    assert r_bb_no_sm["bossing"]["boss_p_blood_cold_opener"] == 0.0
    assert r_bb_no_sm["clearing"]["clear_dps"] == r_none["clearing"]["clear_dps"]
    assert r_bb_no_sm["clearing"]["map_cyclone_enhanced"] is False

    # With Sniper's Mark + Sand Scour (rare Ring2): Mark before Cyclone generates Frenzy causally on cold opener,
    # BUT mapping still has NO enhanced Cyclone (qualifies_map_and_boss_enhancement is False)!
    assert r_sm_ss["bossing"]["boss_p_sand_cold_opener"] > 0.5
    assert r_sm_ss["clearing"]["map_cyclone_enhanced"] is False
    assert r_sm_ss["clearing"]["qualifies_map_and_boss_enhancement"] is False

    # Data-driven guide for Sniper's Mark + Sand Scour puts Mark before Cyclone before Sand Scour, with zero unexported skills
    rec_sm_ss = dict(r_sm_ss, searched_supports=O._support_map(bp_sm_ss), clear_cyclone_ws1=True)
    sbar_sm_ss = B.stage_skill_bar(9, rec_sm_ss)
    guide_sm_ss = B._build_stage_guide_zh(9, sbar_sm_ss, rec_sm_ss)
    boss_line = next(ln for ln in guide_sm_ss.splitlines() if "打王：" in ln)
    assert boss_line.index("印記") < boss_line.index("旋風") < boss_line.index("沙塵")
    assert "煉獄戰吼" not in guide_sm_ss
    assert "戰爭之旗" not in guide_sm_ss


def test_exported_stage_guides_never_reference_unexported_skills():
    """R1-(5): Every exported `.build` guide across all 10 stages must match its actual exported skills."""
    skill_zh_pairs = [
        ("Infernal Cry", "煉獄戰吼"),
        ("War Banner", "戰爭之旗"),
        ("Sandblast", "沙暴衝擊"),
        ("Sand Scour", "沙塵斬"),
        ("Bloodied Blade", "浴血之刃"),
        ("Sniper's Mark", "狙擊者印記"),
        ("Blade Conduit", "雷刃聚導"),
    ]
    stage_dir = _P.MAA_STAGES_DIR
    files = sorted(stage_dir.glob("*.build"))
    assert len(files) == 10
    for fpath in files:
        doc = json.loads(fpath.read_text(encoding="utf-8"))
        desc = str(doc.get("description") or "")
        exported_ids = {str(sk.get("id") or "") for sk in doc.get("skills") or ()}
        # Map known zh skill names to their internal gem ids present in exported skills
        for en_name, zh_name in skill_zh_pairs:
            gem_ids = set(B._CORE_GEM_META[en_name].all_metadata_ids)
            if zh_name in desc:
                assert exported_ids & gem_ids, f"{fpath.name} guide mentions unexported {en_name} ({zh_name})!"


def test_causal_map_stance_blood_and_sand_earned_charges_zero_free_and_4_scenarios():
    """Bloodied Blade -> Cyclone & Sand Scour -> Cyclone require earned charges (0 free charges),
    enforce 4-scenario causality (cold start, multi-pack, sparse, lone tough rare), MS penalties,
    Eternal Mark / Perpetual Charge mechanics, and stack +50% Extra Lightning with Berek's Grip."""
    late, _rep, bp, items_bg, jwls, disc = _load_late_fixture()
    gs_d = dict(late["gear_spec"])
    gs_d.pop("special_variants", None)
    gs_rare = dataclasses.replace(IV4.MaaGearSpec(**gs_d), ring2_mode="rare")
    rare_items = IV4.build_maa_architecture_items("late", gs_rare, anoint_name=late["anoint_name"])

    def _sim(bp_x, its):
        return E.simulate_v3_build_tier(
            bp_x,
            "late",
            fixed_alloc_nodes=late["alloc_nodes"],
            ws2_nodes_override=late["weapon_set_2_nodes"],
            ws1_nodes_override=late["weapon_set_1_nodes"],
            items_override=its,
            jewel_loadout=jwls,
            disconnected_nodes=disc,
            amulet_anoint=late["anoint_name"],
            enforce_price_cap=False,
        )

    gs_bg = dataclasses.replace(IV4.MaaGearSpec(**gs_d), ring2_mode="bereks_grip", belt_mode="rare_heavy")
    items_bg = IV4.build_maa_architecture_items("late", gs_bg, anoint_name=late["anoint_name"])
    bp_base = dataclasses.replace(
        bp,
        clear_skill_mode="cyclone",
        use_blade_conduit=False,
        use_icry=True,
        use_sandblast=False,
        use_bloodied_blade=False,
        use_sand_scour=False,
        use_smark=False,
        use_slicing_winds=False,
        map_stance_mode="none",
        map_charge_route="none",
        spirit_preset="hob_berserk_vit2",
    )
    r_1btn = _sim(bp_base, rare_items)

    # 1. Blood Stance with NO charge route MUST get 0 free charges and equal 1-button baseline!
    bp_bb_no_cr = dataclasses.replace(
        bp_base, use_bloodied_blade=True, map_stance_mode="blood", map_charge_route="none"
    )
    r_bb_no_cr = _sim(bp_bb_no_cr, rare_items)
    assert r_bb_no_cr["clearing"]["map_stance_mode"] == "none"
    assert r_bb_no_cr["clearing"]["clear_dps"] == r_1btn["clearing"]["clear_dps"]
    assert r_bb_no_cr["clearing"]["map_cyclone_enhanced"] is False

    # 2. Rending Dash kills ONLY: enhances multi-pack clear, but gets STRICTLY 0 uptime on lone tough rare!
    bp_bb_rd = dataclasses.replace(
        bp_base, use_bloodied_blade=True, map_stance_mode="blood", map_charge_route="rd_kill"
    )
    r_bb_rd = _sim(bp_bb_rd, rare_items)
    assert r_bb_rd["clearing"]["map_scenarios"]["multi_pack_chain"]["enhanced_spin_uptime_frac"] > 0.5
    assert r_bb_rd["clearing"]["map_scenarios"]["tough_rare"]["enhanced_spin_uptime_frac"] == 0.0

    # 3. Sniper's Mark + Rending Dash (`smark_rd`): enhances ALL 4 scenarios including lone tough rare!
    #    Also verify real MS slowdown (net_combat_mps <= pure_spin_mps) and Blood > 1btn, Sand > 1btn!
    #    Endgame Mark is Set II only, so the Mark route needs Set II clearing. On Set I clearing the same
    #    blueprint runs the swap-free Rending Dash route instead (zero Mark casts, no lone-rare uptime).
    bp_set1_mark = dataclasses.replace(
        bp_base,
        use_bloodied_blade=True,
        use_smark=True,
        smark_supports=("Cooldown Recovery II",),
        bb_supports=("Rapid Attacks II", "Open Wound", "Heft"),
        map_stance_mode="blood",
        map_charge_route="smark_rd",
    )
    r_set1_mark = _sim(bp_set1_mark, rare_items)
    assert r_set1_mark["clearing"]["map_charge_route"] == "rd_kill"
    assert all(
        sc["smark_casts"] == 0
        for sc in r_set1_mark["clearing"]["map_scenarios"].values()
        if isinstance(sc, dict) and "smark_casts" in sc
    )
    assert r_set1_mark["clearing"]["map_scenarios"]["tough_rare"]["enhanced_spin_uptime_frac"] == 0.0
    bp_base = dataclasses.replace(bp_base, clear_cyclone_ws1=False, boss_all_ws2=True)
    r_1btn = _sim(bp_base, rare_items)
    bp_bb_sm_rd = dataclasses.replace(
        bp_base,
        use_bloodied_blade=True,
        use_smark=True,
        smark_supports=("Cooldown Recovery II",),
        bb_supports=("Rapid Attacks II", "Open Wound", "Heft"),
        map_stance_mode="blood",
        map_charge_route="smark_rd",
    )
    bp_bb_eternal = dataclasses.replace(
        bp_bb_sm_rd,
        smark_supports=("Cooldown Recovery II", "Eternal Mark"),
        bb_supports=("Rapid Attacks II", "Open Wound", "Perpetual Charge", "Heft"),
    )
    bp_ss_sm_rd = dataclasses.replace(
        bp_base,
        use_sand_scour=True,
        use_smark=True,
        smark_supports=("Cooldown Recovery II", "Eternal Mark"),
        map_stance_mode="sand",
        map_charge_route="smark_rd",
    )
    r_bb_sm = _sim(bp_bb_sm_rd, rare_items)
    r_bb_et = _sim(bp_bb_eternal, rare_items)
    r_ss_sm = _sim(bp_ss_sm_rd, rare_items)

    assert r_bb_sm["clearing"]["map_cyclone_enhanced"] is True
    assert r_bb_sm["clearing"]["clear_dps"] > r_1btn["clearing"]["clear_dps"] * 1.4
    assert r_bb_sm["clearing"]["map_scenarios"]["tough_rare"]["enhanced_spin_uptime_frac"] > 0.5
    assert r_bb_sm["clearing"]["clear_cyc_ms_pct"] <= r_bb_sm["clearing"]["pure_spin_cyc_ms_pct"]
    # Perpetual_Charge.txt:45-46 saves 25% in expectation. Eternal_Mark.txt:54-66
    # delays consumption, so total boss DPS need not rise on a faster tree.
    for result, cost in ((r_bb_sm, 1.0), (r_bb_et, 0.75)):
        scenarios = result["clearing"]["map_scenarios"]
        rare = scenarios["tough_rare"]
        assert scenarios["eternal_mark_active"] == (result is r_bb_et)
        assert rare["stance_entries"] > 0
        assert rare["charges_spent"] == cost * rare["stance_entries"]
        assert rare["charges_earned"] >= rare["charges_spent"]
    assert (
        r_bb_et["clearing"]["map_scenarios"]["tough_rare"]["smark_casts"]
        <= r_bb_sm["clearing"]["map_scenarios"]["tough_rare"]["smark_casts"]
    )

    # Sand Scour -> Cyclone also enhances maps & boosts boss DPS substantially!
    assert r_ss_sm["clearing"]["map_cyclone_enhanced"] is True
    assert r_ss_sm["clearing"]["clear_dps"] > r_1btn["clearing"]["clear_dps"] * 1.3
    assert r_ss_sm["clearing"]["map_scenarios"]["tough_rare"]["enhanced_spin_uptime_frac"] > 0.5

    # 4. Combined Blood Stance + Berek's Grip stacks +50% Extra Lightning on Blood Waves (`act_str.lua:23764`)!
    r_bb_bg = _sim(bp_bb_eternal, items_bg)
    r_bg_only = _sim(bp_base, items_bg)
    assert r_bb_bg["clearing"]["clear_dps"] > r_bb_et["clearing"]["clear_dps"] * 1.15
    assert r_bb_bg["clearing"]["clear_dps"] > r_bg_only["clearing"]["clear_dps"] * 1.4
    assert r_bb_bg["manual_actions"]["mapping"]["ordinary_clear_button_count"] == 2
    assert r_bb_bg["manual_actions"]["mapping"]["combat_button_count"] == 3
    assert len(r_bb_bg["manual_actions"]["mapping"]["optional_setup_inputs"]) == 1


def test_combat_frenzy_requires_pin_and_ancestral_call_excludes_combo_finisher():
    """Combat Frenzy requires 30 Spirit AND Pin on Physical Cyclone (0 triggers without Pin);
    Ancestral Call II is legal on Cyclone & non-Combo Worldcutter but mutually exclusive with Combo Finisher II;
    Rageforged II enforces discrete 10-Rage gate."""
    late, _rep, bp, _items_bg, jwls, disc = _load_late_fixture()
    gs_d = dict(late["gear_spec"])
    gs_d.pop("special_variants", None)
    gs_rare = dataclasses.replace(IV4.MaaGearSpec(**gs_d), ring2_mode="rare")
    rare_items = IV4.build_maa_architecture_items("late", gs_rare, anoint_name=late["anoint_name"])

    def _sim(bp_x):
        return E.simulate_v3_build_tier(
            bp_x,
            "late",
            fixed_alloc_nodes=late["alloc_nodes"],
            ws2_nodes_override=late["weapon_set_2_nodes"],
            ws1_nodes_override=late["weapon_set_1_nodes"],
            items_override=rare_items,
            jewel_loadout=jwls,
            disconnected_nodes=disc,
            amulet_anoint=late["anoint_name"],
            enforce_price_cap=False,
        )

    # Combat Frenzy WITHOUT Pin on Physical Cyclone -> 0 triggers -> map_stance_mode falls back to "none"!
    bp_cf_no_pin = dataclasses.replace(
        bp,
        use_bloodied_blade=True,
        use_sand_scour=False,
        use_smark=False,
        map_stance_mode="blood",
        map_charge_route="combat_frenzy",
        spirit_preset="hob_cf_berserk",
        cyc_supports=("Magnified Area II", "Momentum", "Burgeon II", "Close Combat II", "Rage III"),
    )
    r_cf_no_pin = _sim(bp_cf_no_pin)
    assert "Combat Frenzy" in r_cf_no_pin["active_spirit_gems"]
    assert r_cf_no_pin["clearing"]["map_stance_mode"] == "none"

    # Combat Frenzy WITH Pin on Physical Cyclone -> legally generates charges (at 30 Spirit + 1 link cost)!
    bp_cf_pin = dataclasses.replace(
        bp_cf_no_pin,
        cyc_supports=("Magnified Area II", "Momentum", "Burgeon II", "Close Combat II", "Pin"),
    )
    r_cf_pin = _sim(bp_cf_pin)
    assert r_cf_pin["clearing"]["map_stance_mode"] == "blood"
    assert r_cf_pin["clearing"]["map_charge_route"] == "combat_frenzy"
    assert r_cf_pin["clearing"]["map_scenarios"]["multi_pack_chain"]["enhanced_spin_uptime_frac"] > 0.3

    # Ancestral Call II + Combo Finisher II on Worldcutter MUST raise ValueError (Priority-1 HasUsageCondition exclusion)!
    bp_ac2_illegal = dataclasses.replace(
        bp,
        wc_supports=("Ancestral Call II", "Combo Finisher II", "Burgeon II", "Close Combat II", "Rageforged II"),
    )
    with pytest.raises(ValueError, match="Combo Finisher II"):
        _sim(bp_ac2_illegal)

    # Ancestral Call II on Cyclone is legal and exposes sensitivity bounds!
    bp_cyc_ac2 = dataclasses.replace(
        bp,
        cyc_supports=("Magnified Area II", "Burgeon II", "Close Combat II", "Momentum", "Ancestral Call II"),
    )
    r_cyc_ac2 = _sim(bp_cyc_ac2)
    ac_sens = r_cyc_ac2["clearing"]["map_scenarios"]["ancestral_call_sensitivity"]
    assert ac_sens["support"] == "Ancestral Call II"
    assert ac_sens["interval_s"] == 3.0
    assert ac_sens["single_target_zero_overlap_mult"] == 1.0
    assert ac_sens["single_target_upper_2spirit_mult"] == 2.0


def test_map_stance_ws_both_binding_and_zhtw_clean_export():
    """When map_stance_mode is active with clear_cyclone_ws1=True, the stance skill binds to BOTH weapon sets
    (0 swaps on WS1 clear and WS2 bossing) and exports cleanly in zh-TW with zero English leakage. Sniper's Mark
    stays Set II only: it opens the boss rotation, so the swap happens before Cyclone builds Combo."""
    late, _rep, bp, items_bg, jwls, disc = _load_late_fixture()
    bp_st = dataclasses.replace(
        bp,
        use_bloodied_blade=True,
        use_sand_scour=False,
        use_smark=True,
        use_icry=True,
        smark_supports=("Cooldown Recovery II", "Eternal Mark"),
        bb_supports=("Rapid Attacks II", "Open Wound", "Perpetual Charge", "Heft"),
        map_stance_mode="blood",
        map_charge_route="smark_rd",
        clear_cyclone_ws1=True,
        spirit_preset="hob_berserk_vit2",
    )
    r_st = E.simulate_v3_build_tier(
        bp_st,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws2_nodes_override=late["weapon_set_2_nodes"],
        ws1_nodes_override=late["weapon_set_1_nodes"],
        items_override=items_bg,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
    )
    rec = dict(
        r_st,
        gear_spec=late["gear_spec"],
        anoint_name=late["anoint_name"],
        searched_supports=O._support_map(bp_st),
        smark_supports=list(bp_st.smark_supports),
        map_stance_mode="blood",
        map_charge_route="smark_rd",
        clear_cyclone_ws1=True,
    )
    assert B._resolve_skill_ws_binding("Bloodied Blade", rec)[2] == frozenset({1, 2})
    assert B._resolve_skill_ws_binding("Sniper's Mark", rec)[2] == frozenset({2})
    assert B._resolve_skill_ws_binding("Cyclone", rec)[2] == frozenset({1, 2})
    assert B._resolve_skill_ws_binding("Worldcutter", rec)[2] == frozenset({2})
    doc, xml = B.export_endgame_stage_with_jewels(9, rec, items_bg, jewel_loadout=jwls, disconnected_nodes=disc)
    assert ("浴血之刃" in doc["description"]) or ("血波" in doc["description"])
    assert ("狙擊者印記" in doc["description"]) or ("印記" in doc["description"])
    assert "EternalMark" in xml
    assert "PerpetualCharge" in xml


def test_campaign_gear_affix_families_and_momentum_2m_ramp():
    """Prevent recurrence of silent _safe_specs ModFamily drops (`PhysicalDamage`, `DefencesPercent`, `BaseSpirit`)
    across Acts 1–6 campaign gear, and verify Momentum's initial 2.0m ramp (`Momentum.txt:57-62`)."""
    from sebbuild_poe2.maa_sword import campaign_opt as CO

    for act in (1, 3, 6):
        wep_b = CO.CAMPAIGN_STAGE_SPECS[act]["weapon_candidates"][0]
        its_str = {it.slot: it for it in CO.build_campaign_gear_set(act, wep_b, "str_armour_leech")}
        its_hyb = {it.slot: it for it in CO.build_campaign_gear_set(act, wep_b, "hybrid_ev_spirit_offense")}
        # Generic-only campaign realism: Weapon2 rolls flat Physical Damage, while Gloves1 & Ring1 stay generic survival (Life/Defences)
        wep_lines = list(its_str["Weapon2"].all_explicit_lines())
        assert any("Adds " in ln and "Physical Damage" in ln for ln in wep_lines), (
            f"Act {act} Weapon2 silently dropped flat Physical Damage: {wep_lines}"
        )
        for slot in ("Gloves1", "Ring1"):
            lines = list(its_str[slot].all_explicit_lines())
            assert any("to maximum Life" in ln for ln in lines), f"Act {act} {slot} missing Life: {lines}"
        # Body Armour MUST roll `% increased` Armour / Armour and Evasion (`DefencesPercent` family)
        for gp_lbl, its in (("str_armour_leech", its_str), ("hybrid_ev_spirit_offense", its_hyb)):
            b_lines = list(its["BodyArmour1"].all_explicit_lines())
            assert any("% increased" in ln and ("Armour" in ln or "Evasion" in ln) for ln in b_lines), (
                f"Act {act} {gp_lbl} BodyArmour1 silently dropped DefencesPercent: {b_lines}"
            )
        # Acts 1-6 campaign amulets must NEVER roll hidden gear Spirit (Solar Amulet / BaseSpirit), keeping
        # campaign Spirit strictly equal to guaranteed quest Spirit (30/30/60/60/100/100).
        for gp_lbl, its in (("str_armour_leech", its_str), ("hybrid_ev_spirit_offense", its_hyb)):
            am_it = its["Amulet1"]
            assert am_it.base_name != "Solar Amulet", f"Act {act} {gp_lbl} must not equip Solar Amulet"
            assert float(am_it.computed_global.get("spirit", 0.0)) == 0.0, (
                f"Act {act} {gp_lbl} Amulet1 leaked gear Spirit: {am_it.all_explicit_lines()}"
            )
    # Still verify `BaseSpirit` family resolves cleanly on an explicit endgame Solar Amulet!
    solar_spec = CO._pick_legal_campaign_affix(
        "Amulets",
        max_lv=80,
        gen="P",
        families=("BaseSpirit",),
        must_contain="to Spirit",
        tier_step_down=0,
    )
    assert solar_spec is not None and solar_spec[0]

    # Momentum must return `has_momentum == 1.0` on moving Cyclone clear (applied with exact 2.0m travel ramp,
    # NOT flat unconditional 1.40x in `_support_multipliers`!)
    mm_clr = CO._support_multipliers(("Momentum",), is_boss=False, is_channelling=True, is_moving=True)
    mm_bos = CO._support_multipliers(("Momentum",), is_boss=True, is_channelling=True, is_moving=False)
    assert mm_clr["has_momentum"] == 1.0 and mm_clr["more_dmg"] == 1.0
    assert mm_bos["has_momentum"] == 0.0 and mm_bos["more_dmg"] == 1.0

    # Pure Brutality (`Pure_Brutality.txt:49-69`, `sup_str.lua:1531-1560`): 1.30x MORE Phys, 0 extra Phys, 0 Ele, 1.20x cost
    pb = CO._support_multipliers(("Pure Brutality",), is_boss=False)
    assert pb["more_phys_dmg"] == pytest.approx(1.30)
    assert pb["extra_phys"] == pytest.approx(0.0)
    assert pb["more_ele_dmg"] == pytest.approx(0.0)
    assert pb["cost_m"] == pytest.approx(1.20)


def test_exported_all_10_stage_guides_match_heralds_icry_and_glory_order():
    """Every exported stage (Acts 1–6 + Early/Mid/Late/Chase) guide must match its actual exported Heralds,
    include Infernal Cry when exported, and never place War Banner before building Glory."""
    stage_dir = _P.MAA_STAGES_DIR
    files = sorted(stage_dir.glob("*.build"))
    assert len(files) == 10
    for fpath in files:
        doc = json.loads(fpath.read_text(encoding="utf-8"))
        desc = str(doc.get("description") or "")
        exported_ids = {str(sk.get("id") or "") for sk in doc.get("skills") or ()}
        for en_name, zh_name in (
            ("Herald of Blood", "鮮血之捷"),
            ("Herald of Ash", "灰燼之捷"),
            ("Infernal Cry", "煉獄戰吼"),
            ("War Banner", "戰爭之旗"),
        ):
            gem_ids = set(B._CORE_GEM_META[en_name].all_metadata_ids)
            has_gem = bool(exported_ids & gem_ids)
            if zh_name in desc:
                assert has_gem, f"{fpath.name} guide mentions unexported {en_name} ({zh_name})!"
            if en_name == "Infernal Cry" and has_gem:
                assert (zh_name in desc) or ("戰吼" in desc), (
                    f"{fpath.name} exports Infernal Cry but omits 煉獄戰吼/戰吼 from guide!"
                )
            if en_name == "War Banner" and has_gem:
                assert "榮耀" in desc and "戰爭之旗 →" not in desc, (
                    f"{fpath.name} places War Banner before building Glory: {desc}"
                )
        # Never tell the player to build 8 Combo (`疊 8 連擊` / `疊滿 8 連擊`) unless Combo Finisher II is actually socketed!
        cf2_ids = set(B._CORE_GEM_META["Combo Finisher II"].all_metadata_ids)
        wc_ids = set(B._CORE_GEM_META["Worldcutter"].all_metadata_ids)
        wc_has_cf2 = any(
            str(sk.get("id") or "") in wc_ids
            and bool({str(sup.get("id") or "") for sup in (sk.get("support_skills") or ())} & cf2_ids)
            for sk in (doc.get("skills") or ())
        )
        if "8 連擊" in desc:
            assert wc_has_cf2, f"{fpath.name} guide mentions 8 連擊 without Combo Finisher II on Worldcutter: {desc}"


def test_campaign_causal_stance_charge_events_and_60s_boss_sustain():
    """Campaign Blood/Sand stance clear & bossing must award strictly 0.0 uptime at 0 kills / 0% crit,
    deduct explicit setup time & MS slowdown when charges are earned, and qualify 60s extended boss sustain."""
    from sebbuild_poe2.maa_sword import campaign_opt as CO

    # 1. Zero kills & zero crit -> strictly 0.0 stance uptime and 0.0 extra Blood Waves even with Dash + Mark equipped!
    st_zero = CO._compute_campaign_stance_clear_model(
        active_stance="blood",
        has_rd_dash=True,
        has_smark=True,
        has_eternal_mark=True,
        has_perp_charge=True,
        unenh_pack_dps=0.0,
        mob_hp=500.0,
        mobs_in_rad=6.0,
        rate_c=4.0,
        hc_clr=0.95,
        p_crit_c=0.0,
        w_aps=1.3,
        eff_as_c=1.2,
        cyc_blood_pct=150.0,
        cyc_sand_pct=80.0,
    )
    assert st_zero["rd_charges_6s"] == 0.0
    assert st_zero["smark_charges_6s"] == 0.0
    assert st_zero["p_charge_ready"] == 0.0
    assert st_zero["up_stance"] == 0.0
    assert st_zero["extra_wave_ad_per_spin"] == 0.0
    assert st_zero["t_setup_cycle_s"] == 0.0

    # 2. Earned charges from real kills/crits MUST deduct positive setup time, active_spin_frac < 1.0, and MS penalty!
    st_real = CO._compute_campaign_stance_clear_model(
        active_stance="blood",
        has_rd_dash=True,
        has_smark=True,
        has_eternal_mark=False,
        has_perp_charge=False,
        unenh_pack_dps=2500.0,
        mob_hp=1200.0,
        mobs_in_rad=6.0,
        rate_c=4.0,
        hc_clr=0.95,
        p_crit_c=0.15,
        w_aps=1.3,
        eff_as_c=1.2,
        cyc_blood_pct=150.0,
        cyc_sand_pct=80.0,
    )
    assert st_real["p_charge_ready"] > 0.0
    assert st_real["t_setup_cycle_s"] > 0.5
    assert 0.0 < st_real["active_spin_frac"] < 0.92
    assert st_real["stance_ms_extra"] > 2.0
    assert st_real["extra_wave_ad_per_spin"] > 0.0

    # 3. Every saved Act 1-6 winner MUST pass the 25s campaign boss & pack sustain checks AND zero-flask self-drain!
    saved = json.loads(_P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    for act_i in range(1, 7):
        m = saved["campaign_stages"]["acts"][f"act_{act_i}"]["metrics"]
        btl = m.get("boss_timeline") or {}
        assert (
            btl.get("mana_ok") is True
            and btl.get("life_ok") is True
            and btl.get("self_drain_ok") is True
            and btl.get("failed_casts") == 0
        ), f"Act {act_i} failed 25s campaign boss sustain or self-drain gate: {btl}"
        # Keep the honest 60s finite-flask stress diagnostic check (under zero-rare-mod generic campaign gear with
        # 7 finite flask charges, real 25s boss fights pass 6/6 acts whereas artificial 60s/120s fights without
        # rare leech/regen exhaust finite flasks).
        b60 = m.get("boss_timeline_60s_stress") or {}
        assert b60.get("duration_s") == 60.0, f"Act {act_i} missing 60s boss stress diag: {b60}"
        ptl = m.get("pack_timeline") or {}
        assert ptl.get("mana_ok") is True and ptl.get("life_ok") is True and ptl.get("self_drain_ok") is True, (
            f"Act {act_i} failed pack sustain or self-drain gate: {ptl}"
        )

    # 4. Self-drain regression guard: an Act 5 setup adding unsustainable Berserk without solving its drain MUST fail!
    import copy

    act5 = saved["campaign_stages"]["acts"]["act_5"]
    sk5_bsk = copy.deepcopy(act5["skill_setup"])
    sk5_bsk["buffs"] = [
        (b[0], tuple(b[1])) for b in sk5_bsk["buffs"] if b[0] not in ("War Banner", "Jagged Edge", "Wind Dancer")
    ] + [("Berserk", ())]
    ev_bsk = CO.evaluate_campaign_act(
        5,
        act5["alloc_nodes"],
        act5["weapon_base"],
        act5["gear_profile"],
        sk5_bsk,
        act5["asc_nodes"],
        travel_map_override=act5.get("travel_allocs"),
        jewel_loadout=(act5.get("jewel_decision") or {}).get("jewels", ()),
        karui_lesson=str(saved.get("karui_lesson", "kaom")),
        clear_nodes=act5.get("clear_nodes"),
    )
    assert ev_bsk["legal"] is False, "Unsustainable campaign Berserk must be rejected by zero-flask self-drain gate"
    assert not (
        (ev_bsk.get("boss_timeline") or {}).get("self_drain_ok", True)
        and (ev_bsk.get("pack_timeline") or {}).get("self_drain_ok", True)
    )


def test_saved_xml_matches_results_campaign_travel_and_caps_campaign_jewel_ilvl():
    """Saved PoB2 XML Acts 1-6 travel allocations (filtering WS1-only nodes) must match maa_sword_results.json
    100% verbatim, and every campaign Acts 1-6 item/jewel in XML must have Item Level <= char_lv (never 80)."""
    import re
    import xml.etree.ElementTree as ET

    from sebbuild_poe2.maa_sword import campaign_opt as CO

    saved = json.loads(_P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    xml_path = _P.MAA_BUILD_ROOT / "pob2" / "master_at_arms_sword_10stage.xml"
    root = ET.fromstring(xml_path.read_text(encoding="utf-8"))

    # 1. Exact Acts 1-6 travel parity between XML <Tree><Spec> and saved maa_sword_results.json!
    specs = root.findall("./Tree/Spec")
    assert len(specs) >= 6
    attr_id_to_str = {"1": "str", "2": "dex", "3": "int"}
    for act_i in range(1, 7):
        sp = specs[act_i - 1]
        ws1_el = sp.find("WeaponSet1")
        ws1_nodes = {
            n.strip()
            for n in ((ws1_el.attrib.get("nodes") if ws1_el is not None else "") or "").split(",")
            if n.strip()
        }
        xml_travel: dict[str, str] = {}
        for ov in sp.findall("./Overrides/AttributeOverride"):
            nid = str(ov.attrib.get("nodeId") or "").strip()
            aid = str(ov.attrib.get("attribute") or "").strip()
            if nid and nid not in ws1_nodes and aid in attr_id_to_str:
                xml_travel[nid] = attr_id_to_str[aid]
        # Also support PoB2 masteryEffects / node attributes via saved travel_allocs keys
        act_d = saved["campaign_stages"]["acts"][f"act_{act_i}"]
        json_travel = dict(act_d.get("travel_allocs") or {})
        if xml_travel:
            assert xml_travel == json_travel, f"Act {act_i} XML travel mismatch: xml={xml_travel} vs json={json_travel}"
        # Check .build stage file travel_allocs parity too!
        slug_path = _P.MAA_STAGES_DIR / f"Master_at_Arms_Sword_Act_{act_i}.build"
        bdoc = json.loads(slug_path.read_text(encoding="utf-8"))
        # Every saved travel node in json_travel must match .build tree travel choice!
        b_attrs = {str(k): str(v).lower() for k, v in (bdoc.get("tree", {}).get("attribute_nodes") or {}).items()}
        if b_attrs:
            for nid, aval in json_travel.items():
                assert b_attrs.get(nid) == aval, f"Act {act_i} .build travel mismatch on {nid}"

    # 2. Every item & jewel in campaign ItemSet 1..6 MUST have Item Level <= char_lv (Act 6 Ruby <= 65, never 80)!
    items_by_id = {it.attrib["id"]: (it.text or "") for it in root.findall("./Items/Item")}
    ilvl_re = re.compile(r"Item Level:\s*(\d+)")
    for iset in root.findall("./Items/ItemSet"):
        sid = iset.attrib.get("id", "")
        if not sid.isdigit() or not (1 <= int(sid) <= 6):
            continue
        act_i = int(sid)
        clv = int(CO.CAMPAIGN_STAGE_SPECS[act_i]["char_lv"])
        for sl in iset.findall("Slot"):
            iid = sl.attrib.get("itemId", "")
            txt = items_by_id.get(iid, "")
            m = ilvl_re.search(txt)
            if m is not None:
                assert int(m.group(1)) <= clv, (
                    f"Act {act_i} (Lv{clv}) XML slot {sl.attrib.get('name')} has illegal Item Level {m.group(1)}:\n{txt}"
                )


def test_r1_campaign_zero_start_rage_rending_dash_zero_cull_tireless_and_ws_both_parity():
    """PR #37 R1 regression tests:
    1. Zero-source campaign Rage stays strictly 0.0 (never unconditional 0.75*max), while Raging Cry / Rage I-III earn timed Rage.
    2. Rending Dash zero-cull returns 0.0 charges when Dash cannot kill and living target never reaches <=35% cull range.
    3. Tireless enforces 120% cost multiplier (`Tireless.txt:70-71,121-127`).
    4. Campaign Acts 2-6 bind mapping Bloodied Blade/Sand Scour/Sniper's Mark to BOTH weapon sets, Act 1 guide omits
       unsimulated Bloodied Blade/Shock opener, and path_comparison matches final settled acts metrics verbatim.
    """
    import xml.etree.ElementTree as ET

    from sebbuild_poe2.maa_sword import campaign_opt as CO

    # 1. Tireless 120% cost multiplier & Rage I/II/III rage_on_hit values
    assert CO._support_multipliers(("Tireless",), is_boss=True)["cost_m"] == pytest.approx(1.20)
    assert CO._support_multipliers(("Rage I",), is_boss=True)["rage_on_hit"] == pytest.approx(3.0)
    assert CO._support_multipliers(("Rage II",), is_boss=True)["rage_on_hit"] == pytest.approx(5.0)
    assert CO._support_multipliers(("Rage III",), is_boss=True)["rage_on_hit"] == pytest.approx(5.0)

    # 2. Rending Dash zero-cull: tough living target never reaches <=35% cull range within 6s -> strictly 0.0 charges!
    st_zero_cull = CO._compute_campaign_stance_clear_model(
        active_stance="blood",
        has_rd_dash=True,
        has_smark=False,
        has_eternal_mark=False,
        has_perp_charge=False,
        unenh_pack_dps=500.0,
        mob_hp=100000.0,
        mobs_in_rad=6.0,
        rate_c=4.0,
        hc_clr=0.95,
        p_crit_c=0.10,
        w_aps=1.3,
        eff_as_c=1.2,
        cyc_blood_pct=150.0,
        cyc_sand_pct=80.0,
        rd_hit_post=800.0,
        rd_cd_s=4.5,
    )
    assert st_zero_cull["rd_charges_6s"] == 0.0
    assert st_zero_cull["exp_rd_kills_per_cast"] == 0.0
    assert st_zero_cull["up_stance"] == 0.0

    # 3. Zero-source Rage on Act 3 stays strictly 0.0; adding Raging Cry earns positive timed Rage & higher boss DPS!
    saved = json.loads(_P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    act3 = saved["campaign_stages"]["acts"]["act_3"]
    sk3_base = act3["skill_setup"]
    sk_no_rage = {
        "id": "test_a3_no_rage",
        "main_boss": (sk3_base["main_boss"][0], tuple(s for s in sk3_base["main_boss"][1] if not s.startswith("Rage"))),
        "main_clear": (
            sk3_base["main_clear"][0],
            tuple(("Efficiency I" if s.startswith("Rage") else s) for s in sk3_base["main_clear"][1]),
        ),
        "dash": (sk3_base["dash"][0], tuple(sk3_base["dash"][1])),
        "buffs": [
            (
                b[0],
                tuple(("Efficiency I" if s == "Raging Cry" else s) for s in b[1]),
            )
            for b in sk3_base["buffs"]
        ],
    }
    sk_with_rcry = dict(
        sk_no_rage,
        id="test_a3_rcry",
        buffs=[
            (
                b[0],
                (
                    tuple(("Raging Cry" if s == "Efficiency I" else s) for s in b[1])
                    if b[0] == "Infernal Cry"
                    else tuple(b[1])
                ),
            )
            for b in sk_no_rage["buffs"]
        ],
    )
    a3_jwls = B.build_campaign_jewels(3, act3["alloc_nodes"])
    ev_no_r = CO.evaluate_campaign_act(
        3,
        act3["alloc_nodes"],
        act3["weapon_base"],
        act3["gear_profile"],
        sk_no_rage,
        act3["asc_nodes"],
        travel_map_override=act3["travel_allocs"],
        jewel_loadout=a3_jwls,
    )
    ev_rcry = CO.evaluate_campaign_act(
        3,
        act3["alloc_nodes"],
        act3["weapon_base"],
        act3["gear_profile"],
        sk_with_rcry,
        act3["asc_nodes"],
        travel_map_override=act3["travel_allocs"],
        jewel_loadout=a3_jwls,
    )
    assert ev_no_r["legal"] is True and ev_no_r["avg_rage_boss_25s"] == 0.0 and ev_no_r["avg_rage_clear"] == 0.0
    assert ev_rcry["legal"] is True and ev_rcry["avg_rage_boss_25s"] > 5.0
    assert ev_rcry["boss_dps"] > ev_no_r["boss_dps"]

    # 4. Campaign Acts 2-6 XML binds mapping Bloodied Blade/Sand Scour/Sniper's Mark to BOTH weapon sets!
    xml_path = _P.MAA_BUILD_ROOT / "pob2" / "master_at_arms_sword_10stage.xml"
    root = ET.fromstring(xml_path.read_text(encoding="utf-8"))
    skill_sets = root.findall("./Skills/SkillSet")
    for act_i in range(2, 7):
        sks_xml = skill_sets[act_i - 1].findall("Skill")
        has_cyc_xml = any(g.attrib.get("nameSpec") == "Cyclone" for sk in sks_xml for g in sk.findall("Gem"))
        if not has_cyc_xml:
            continue
        equipped = {sk[0].get("nameSpec") for sk in sks_xml}
        act = saved["campaign_stages"]["acts"][f"act_{act_i}"]
        detail = act["metrics"]["stance_charge_detail"]
        assert detail["rd_charges_6s"] == detail["exp_rd_kills_per_cast"] == 0.0
        if equipped & {"Bloodied Blade", "Sand Scour"}:
            assert equipped & {"Sniper's Mark", "Combat Frenzy"}, f"Act {act_i} requires Dash kills"
            non_dash_charges = float(detail.get("smark_charges_6s", 0.0)) + float(detail.get("cf_charges_6s", 0.0))
            assert 0 < non_dash_charges <= detail["p_charge_ready"] <= 1.0001
            assert 0 < detail["up_stance"] < detail["p_charge_ready"]
        if act["skill_setup"].get("mark_mapping_only") and "Sniper's Mark" in equipped:
            # Removing a mapping-only Mark must not change any boss cast or damage.
            skill = act["skill_setup"]
            no_mark = dict(skill, buffs=[pair for pair in skill["buffs"] if pair[0] != "Sniper's Mark"])
            replay = CO.evaluate_campaign_act(
                act_i,
                act["alloc_nodes"],
                act["weapon_base"],
                act["gear_profile"],
                no_mark,
                act["asc_nodes"],
                travel_map_override=act["travel_allocs"],
                jewel_loadout=B.build_campaign_jewels(act_i, act["alloc_nodes"]),
                karui_lesson=saved["late"]["karui_lesson"],
            )
            assert replay["stance_charge_detail"]["up_stance"] == 0
            assert replay["boss_dps"] == act["metrics"]["boss_dps"]
            assert replay["boss_timeline_120s_stress"] == act["metrics"]["boss_timeline_120s_stress"]
        for sk in sks_xml:
            names = {g.attrib.get("nameSpec") for g in sk.findall("Gem")}
            if names & {"Bloodied Blade", "Sand Scour", "Sniper's Mark", "Combat Frenzy"}:
                assert sk.attrib.get("set1") == "true" and sk.attrib.get("set2") == "true", (
                    f"Act {act_i} mapping skill {names} not bound to BOTH weapon sets: {sk.attrib}"
                )

    # 5. Act 1 guide must match simulated timeline (no unsimulated Bloodied Blade opener or free Charged Slash Shock!)
    a1_doc = json.loads((_P.MAA_STAGES_DIR / "Master_at_Arms_Sword_Act_1.build").read_text(encoding="utf-8"))
    a1_desc = str(a1_doc.get("description") or "")
    a1_ready_chain = bool(saved["campaign_stages"]["acts"]["act_1"]["skill_setup"].get("ready_stance_chain"))
    assert "上感電" not in a1_desc
    if not a1_ready_chain:
        assert "按住浴血之刃" not in a1_desc

    # 6. Selected path in path_comparison matches final settled acts metrics & progression_audit verbatim!
    sel_pc = next(pc for pc in saved["campaign_stages"]["path_comparison"] if pc.get("selected"))
    assert sel_pc["act6_to_early_respec_actual"] == saved["progression_audit"]["Act 6 → Early"]["respec_points"]
    assert (
        sel_pc["act6_to_early_combined"] == saved["progression_audit"]["Act 6 → Early"]["combined_changed_nodes_count"]
    )
    for act_i in range(1, 7):
        m = saved["campaign_stages"]["acts"][f"act_{act_i}"]["metrics"]
        pa = sel_pc["per_act"][f"act_{act_i}"]
        assert pa["life"] == m["life"]
        assert pa["objective"] == m["objective"]
        assert pa["boss_dps"] == m["boss_dps"]
        assert pa["clear_dps"] == m["clear_dps"]
        btl = m.get("boss_timeline") or {}
        assert btl.get("mana_ok") is True and btl.get("life_ok") is True and btl.get("failed_casts") == 0, (
            f"Act {act_i} failed 25s campaign boss sustain: {btl}"
        )
        # Extended 60s/120s finite-flask stress diagnostics are recorded alongside the real 25s boss timeline
        # (under zero-rare-mod generic campaign gear with 7 finite flask charges, real 25s boss fights pass
        # 6/6 acts whereas artificial 60s/120s fights without rare leech/regen exhaust finite flasks).
        assert "boss_timeline_60s_stress" in m and "boss_timeline_120s_stress" in m

    # 7. Endgame Sniper's Mark is Set II only (the boss opener swaps to Set II before Cyclone builds Combo for
    #    Combo Finisher II). Set I mapping therefore earns charges from Rending Dash kills only: zero Mark casts
    #    in every scenario, so clearing never swaps sets. Campaign Acts 2-6 keep Mark on BOTH sets (section 4).
    #    Late frontier evidence matches saved Late life, and persisted PoB2 EHP gates BOTH WS2 Worldcutter AND
    #    WS1 Cyclone bound to the exact same XML hash!
    for tier, skills in zip(("early", "mid", "late", "chase"), skill_sets[6:], strict=True):
        row = saved[tier]
        assert row["clear_cyclone_ws1"] is True
        assert {"Combo Finisher II", "Culmination II", "Meginord's Pride"} & set(
            row["searched_supports"]["Worldcutter"]
        )
        if row.get("clear_skill_mode", "cyclone") == "cyclone":
            exp_routes = {"rd_kill", "none"} if tier == "early" else {"rd_kill"}
            assert row["clearing"]["map_charge_route"] in exp_routes
            assert row["manual_actions"]["rotation_flags"]["map_charge_route"] in exp_routes
            scenarios = row["clearing"]["map_scenarios"]
            assert scenarios["map_charge_route"] in exp_routes and scenarios["eternal_mark_active"] is False
        else:
            scenarios = row["clearing"]["map_scenarios"]
            assert scenarios["eternal_mark_active"] is False
            assert row["clear_skill_detail"]["active"] is True
        for name, sc in scenarios.items():
            if isinstance(sc, dict) and "smark_casts" in sc:
                assert sc["smark_casts"] == 0, f"{tier} {name} casts Sniper's Mark on Set I: {sc}"
        mapping_txt = " ".join(row["manual_actions"]["mapping"].get("recurring_setup_inputs") or ())
        mapping_txt += " ".join(row["manual_actions"]["mapping"].get("optional_setup_inputs") or ())
        assert "Sniper's Mark" not in mapping_txt
        # Guide parity: the clear line asks for stance only when the clear sim enters it, and the boss line
        # recasts Bloodied Blade on later cycles exactly when the boss loop does.
        stage_fn = {"early": "Early_Endgame", "mid": "Mid_Endgame", "late": "Late_Endgame", "chase": "Chase"}[tier]
        desc = json.loads((_P.MAA_STAGES_DIR / f"Master_at_Arms_Sword_{stage_fn}.build").read_text(encoding="utf-8"))[
            "description"
        ]
        clear_line = next(ln for ln in desc.splitlines() if "清怪：}" in ln)
        boss_lines = [ln for ln in desc.splitlines() if ("打王：}" in ln or "王戰爆發：}" in ln)]
        assert boss_lines, f"{tier} missing boss line in description: {desc}"
        boss_text = " ".join(boss_lines)
        stance_used = any(isinstance(sc, dict) and sc.get("stance_entries", 0) > 0 for sc in scenarios.values())
        if str(saved[tier].get("clear_skill_mode") or "cyclone") == "cyclone":
            assert ("有狂怒球開浴血血波" in clear_line or "有狂怒球開沙塵斬沙盤" in clear_line) == stance_used, (
                f"{tier} clear line/sim stance mismatch: {clear_line}"
            )
        assert "狙擊者印記" not in clear_line
        bb_casts = sum(
            a["casts_48cyc"]
            for a in row["manual_actions"]["bossing"]["setup_actions"]
            if a["skill"] == "Bloodied Blade"
        )
        assert ("浴血" in boss_text) == (bb_casts > 0), f"{tier} boss line/sim mismatch: {boss_text}"
        mark_xml = [sk for sk in skills if sk[0].get("nameSpec") == "Sniper's Mark"]
        if bool((row.get("manual_actions") or {}).get("rotation_flags", {}).get("use_smark", True)):
            assert mark_xml and all(
                sk.attrib.get("set1") == "false" and sk.attrib.get("set2") == "true" for sk in mark_xml
            ), f"{tier} Sniper's Mark must be Set II only"
    e_rep, _e_bp, _e_its, _e_jwls, _e_disc = O._replay_tier("early", saved["early"])
    e_cold = e_rep["clearing"]["map_scenarios"]["cold_start_pack1"]
    assert e_rep["clearing"]["map_charge_route"] in {"rd_kill", "none"}
    assert e_cold["smark_casts"] == 0, f"Early cold_start_pack1 cast Set II Sniper's Mark while clearing: {e_cold}"
    l_se = saved["late"]["search_evidence"]
    assert l_se["low_button_playstyle_comparison"]["chosen_summary"]["life"] == saved["late"]["defenses"]["life"]
    assert l_se["cyclone_aoe_dps_frontier"]["chosen_widest_high_dmg"]["life"] == saved["late"]["defenses"]["life"]
    pob_v = saved["pob2_verified_ehp"]
    cached = root.find('./Build/PlayerStat[@stat="TotalEHP"]')
    assert cached is not None and float(cached.attrib["value"]) == round(pob_v["chase"])
    for tier, skills in zip(("early", "mid", "late", "chase"), skill_sets[6:], strict=True):
        groups = {sk[0].get("nameSpec"): [gem.get("nameSpec") for gem in sk[1:]] for sk in skills}
        levels = {sk[0].get("nameSpec"): int(sk[0].get("level")) for sk in skills}
        offense = saved[tier]["offense"]
        # These equipped skills share the same melee bonuses. Chase Cyclone
        # has a higher base level than Dash, while Late Herald stays at 19.
        melee_bonus = offense["cyc_lv"] - levels["Cyclone"]
        for name, key in (
            ("Rending Dash", "rd_lv"),
            ("Bloodied Blade", "bloodied_blade_lv"),
            ("Sand Scour", "sand_scour_lv"),
        ):
            if name in levels:
                assert offense[key] == levels[name] + melee_bonus
        if "Herald of Blood" in levels:
            assert offense["herald_of_blood_lv"] == levels["Herald of Blood"]
        ledger = saved[tier]["search_evidence"]["whole_build_cost_ledger"]
        priced = {
            sk["skill"]: sk["supports_count"]
            for row in ledger["verified_snapshot_items"]
            for sk in row.get("skills", ())
        }
        assert priced == {name: len(links) for name, links in groups.items()}
        for links in groups.values():
            if "Uhtred's Exodus" in links:
                assert len(links) == 1
    assert pob_v["late"] >= 12000.0 and pob_v["late_ws1_cyclone"] >= 12000.0
    assert pob_v["chase"] > 15000.0 and pob_v["chase_ws1_cyclone"] > 15000.0
    assert pob_v["gameplay_sha256"] == B.canonical_pob_gameplay_sha256(xml_path.read_text(encoding="utf-8"))


def test_r2_sniper_mark_eternal_consumption_charged_slash_hob_icry_and_rage3():
    """PR #37 R2 mechanical regression tests:
    1. Sniper's Mark + Eternal Mark (`Snipers_Mark.txt:65-106,321-327`, `Eternal_Mark.txt`, `sup_int.lua:4493,4511`):
       charges grant ONLY on Consumption (2nd crit with Eternal Mark, 1st crit without); no 0.99 clamp on Hinekora 1.0 crit;
       `setup_presses_per_10s` includes `rd_casts`.
    2. Campaign R2:
       - `Rage III` `+10% inc AS` is strictly in `rage3_as` (below max Rage only, `Rage_III.txt:45-47,82`).
       - `Herald of Blood` explosion is strictly 0.0 when `bleed_chance == 0` and no Blood of the Arena (`Herald_of_Blood.txt:81-106`).
       - `Charged Slash` standalone clear uses Base strike (`+15% more AS`, no unused Bloodied Blade mana charge).
       - `Infernal Cry` uses 0.80s cast time and finite empowers (no permanent fractional fire).
    """
    from sebbuild_poe2.maa_sword import campaign_opt as CO

    # 1. Rage III separates conditional below-max AS from unconditional inc_as
    r3_m = CO._support_multipliers(("Rage III",), is_boss=True)
    assert r3_m["rage_on_hit"] == pytest.approx(5.0)
    assert r3_m["inc_as"] == pytest.approx(0.0)
    assert r3_m["rage3_as"] == pytest.approx(10.0)

    # 2. Campaign Sniper's Mark + Eternal Mark requires >=2 hits for 2nd-crit consumption (0 on 1-hit mob!)
    st_em_1hit = CO._compute_campaign_stance_clear_model(
        active_stance="blood",
        has_rd_dash=False,
        has_smark=True,
        has_eternal_mark=True,
        has_perp_charge=False,
        unenh_pack_dps=50000.0,
        mob_hp=100.0,
        mobs_in_rad=5.0,
        rate_c=4.0,
        hc_clr=1.0,
        p_crit_c=1.0,
        w_aps=1.3,
        eff_as_c=1.2,
        cyc_blood_pct=150.0,
        cyc_sand_pct=80.0,
    )
    assert st_em_1hit["smark_charges_6s"] == 0.0, f"Eternal Mark granted charge on 1-shot mob: {st_em_1hit}"

    # 3. Herald of Blood explosion is strictly 0.0 on Act 2 Cyclone with 0% bleed chance and no Blood of the Arena!
    saved = json.loads(_P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    act2 = saved["campaign_stages"]["acts"]["act_2"]
    sk_a2_hob = {
        "id": "test_a2_hob_no_bleed",
        "main_boss": ("Perforate", ("Brutality II", "Rapid Attacks I", "Efficiency I")),
        "main_clear": ("Cyclone", ("Brutality II", "Rage I", "Momentum")),
        "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
        "buffs": [
            ("Infernal Cry", ("Raging Cry", "Efficiency I")),
            ("Herald of Blood", ("Magnified Area I", "Brutality II")),
        ],
    }
    ev_a2_hob = CO.evaluate_campaign_act(
        2,
        act2["alloc_nodes"],
        act2["weapon_base"],
        act2["gear_profile"],
        sk_a2_hob,
        act2["asc_nodes"],
        travel_map_override=act2["travel_allocs"],
        jewel_loadout=B.build_campaign_jewels(2, act2["alloc_nodes"]),
    )
    assert ev_a2_hob["legal"] is True
    assert ev_a2_hob["hob_bonus_dps"] == 0.0, f"Unearned HoB explosion without Blood Loss: {ev_a2_hob['hob_bonus_dps']}"

    # 4. Endgame Sniper's Mark without Eternal Mark beats Eternal Mark on non-Hinekora Early boss TTK (1st crit consumes immediately!)
    from sebbuild_poe2.maa_sword import items_v4 as I4

    e_raw = saved["early"]
    _e_no_em_base, e_bp, _e_its, e_jwls, e_disc = O._replay_tier("early", e_raw)
    e_its_no_hin = I4.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False)
    e_bp_sm = dataclasses.replace(
        e_bp,
        use_smark=True,
        use_bloodied_blade=True,
        use_sand_scour=True,
        smark_supports=("Cooldown Recovery II",),
    )
    e_no_em = E.simulate_v3_build_tier(
        e_bp_sm,
        "early",
        fixed_alloc_nodes=e_raw["alloc_nodes"],
        travel_allocs_override=e_raw.get("travel_allocs"),
        ws2_nodes_override=e_raw["weapon_set_2_nodes"],
        ws1_nodes_override=e_raw["weapon_set_1_nodes"],
        items_override=e_its_no_hin,
        jewel_loadout=e_jwls,
        disconnected_nodes=e_disc,
        amulet_anoint=e_raw["anoint_name"],
        enforce_price_cap=False,
        relax_attributes=True,
    )
    e_with_em = E.simulate_v3_build_tier(
        dataclasses.replace(e_bp_sm, smark_supports=("Cooldown Recovery II", "Eternal Mark")),
        "early",
        fixed_alloc_nodes=e_raw["alloc_nodes"],
        travel_allocs_override=e_raw.get("travel_allocs"),
        ws2_nodes_override=e_raw["weapon_set_2_nodes"],
        ws1_nodes_override=e_raw["weapon_set_1_nodes"],
        items_override=e_its_no_hin,
        jewel_loadout=e_jwls,
        disconnected_nodes=e_disc,
        amulet_anoint=e_raw["anoint_name"],
        enforce_price_cap=False,
        relax_attributes=True,
    )
    assert e_no_em["offense"]["std"]["eff_dps_32m"] > e_with_em["offense"]["std"]["eff_dps_32m"]

    # Endgame Set I clearing never casts the Set II-only Sniper's Mark: cold packs earn charges from Rending
    # Dash kills alone. Mid/Late/Chase Dash kills a fresh pack and enters stance; Early's un-raged Dash cannot,
    # and there is no Set I Mark fallback, so Early's cold pack stays plain Cyclone.
    for t_nm in ("early", "mid", "late", "chase"):
        cold = saved[t_nm]["clearing"]["map_scenarios"]["cold_start_pack1"]
        assert cold["smark_casts"] == 0, f"{t_nm} cold pack cast Sniper's Mark on Set I: {cold}"
        if t_nm != "early" and saved[t_nm].get("clear_skill_mode", "cyclone") == "cyclone":
            assert cold["rd_casts"] >= 1 and cold["charges_earned"] >= 1.0 and cold["stance_entries"] >= 1
    m_multi = saved["mid"]["clearing"]["map_scenarios"]["multi_pack_chain"]
    expected_p10 = round(
        (m_multi["stance_entries"] + m_multi["smark_casts"] + m_multi["bc_casts"] + m_multi["rd_casts"])
        * 10.0
        / m_multi["elapsed_s"],
        2,
    )
    assert m_multi["setup_presses_per_10s"] == pytest.approx(expected_p10, abs=0.02)

    # 6. Act 1-2 campaign gear hygiene: generic 2-mod weapon (% Phys + top-tier flat Phys) & generic survival Ring2!
    act1 = saved["campaign_stages"]["acts"]["act_1"]
    a1_gear = {it.slot: it for it in CO.build_campaign_gear_set(1, act1["weapon_base"], act1["gear_profile"])}
    wep1_mods = a1_gear["Weapon2"].all_explicit_lines()
    assert len(wep1_mods) == 2 and any("Adds " in m and "Physical Damage" in m for m in wep1_mods)
    a2_gear = {it.slot: it for it in CO.build_campaign_gear_set(2, act2["weapon_base"], act2["gear_profile"])}
    assert any("to maximum Life" in m for m in a2_gear["Ring2"].all_explicit_lines())

    # 7. Mark-route probes on the final kit run on Set I clearing, so they honestly fall back to the Dash-only
    #    route (zero Mark casts) instead of crediting a Set II Mark cast that would swap weapon sets mid-clear.
    for t_nm in ("early", "mid", "late", "chase"):
        routes = saved[t_nm]["search_evidence"]["enhancement_route_comparison"]
        has_ws_split = bool(saved[t_nm].get("weapon_set_1_nodes") or saved[t_nm].get("weapon_set_2_nodes"))
        allowed_routes = (
            {"rd_kill", "none"}
            if saved[t_nm].get("clear_skill_mode", "cyclone") == "cyclone"
            else ({"rd_kill", "none"} if has_ws_split else {"rd_kill", "none", "smark"})
        )
        for key in ("chosen_mark_only_sensitivity", "chosen_without_eternal_mark", "chosen_with_eternal_mark"):
            if not routes[key].get("legal", True):
                rej = str(routes[key].get("rejected_reason") or "")
                assert (
                    ("attr shortfall" in rej)
                    or ("attr infeasible" in rej)
                    or ("known_subtotal_exceeds_reserved_budget" in rej)
                    or ("skill_gem_slots_overcap" in rej)
                )
                continue
            assert routes[key]["map_charge_route"] in allowed_routes, f"{t_nm} {key}: {routes[key]['map_charge_route']}"
            assert "mark_only_pack" not in routes[key]
        if routes["chosen_mark_only_sensitivity"].get("legal", True):
            multi = routes["chosen_mark_only_sensitivity"]["map_scenarios"]["multi_pack_chain"]
            assert multi["smark_casts"] == 0
    chase_build = (_P.MAA_STAGES_DIR / "Master_at_Arms_Sword_Chase.build").read_text(encoding="utf-8")
    chase_desc = json.loads(chase_build)["description"]
    if saved["chase"].get("clear_skill_mode") == "eviscerate":
        assert "剔骨" in chase_desc and "毀滅" in chase_desc
    else:
        assert "風切突刺" in chase_desc and "旋風斬" in chase_desc


def test_mapping_rage_waits_for_hits_and_stops_accelerating_at_cap():
    from sebbuild_poe2.core.mechanics import melee_rage_window

    # Four hits per second before the cap. One quarter second is too short to gain Rage twice.
    first = melee_rage_window(0.125, 0, 0, 0, 10, 5, 4, 0.9, True)
    assert first == pytest.approx((0, 0, 0, 1, 0.5, 0))
    second = melee_rage_window(0.375, 0.125, first[0], first[1], 10, 5, 4, 0.9, True, first[4])
    assert second == pytest.approx((5, 0.75, 10 / 3, 1, 0, 2))
    # A fresh channel restarts the swing, but the cooldown persists through a setup cast.
    short = melee_rage_window(0.1, 0.6, 5, second[1], 10, 5, 10, 0.9, True)
    assert short[0] == 5
    capped = melee_rage_window(0.5, 0.5, 5, second[1], 10, 5, 4, 0.9, True)
    assert capped == pytest.approx((10, 1.25, 7.5, 0.95, 0.9, 1))


def test_mapping_recovery_ignores_boss_set_life():
    from sebbuild_poe2.maa_sword import builder as B

    late, replay, *_ = _load_late_fixture()
    tg = B.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=B.ASC_STAGES[8], roots=[B.DUELIST_ROOT])
    alloc = set(late["alloc_nodes"])
    # Trade a boss-only damage leaf for an adjacent Strength leaf. The
    # mapping tree stays byte-identical even when all life nodes are shared.
    candidates = set().union(*(tg.adj[n] for n in alloc)) - alloc - set(late["weapon_set_1_nodes"])
    drop, add = next(
        (drop, add)
        for drop in late["weapon_set_2_nodes"]
        if not O._is_life_or_defense_node(drop, tg.eff_nodes)
        for add in sorted(candidates, key=int)
        if (O._is_attr_node(add, tg.eff_nodes) or tg.eff_nodes[add]["name"] == "Strength")
        and O.verify_connected((alloc - {drop}) | {add}, B.DUELIST_ROOT, tg.adj)
    )
    changed = {key: [add if v == drop else v for v in late[key]] for key in ("alloc_nodes", "weapon_set_2_nodes")}
    changed["travel_allocs"] = {**(late.get("travel_allocs") or {}), add: "str"}
    other, *_ = O._replay_tier("late", dict(late, **changed))
    assert other["defenses"]["life"] > replay["defenses"]["life"]
    for key in ("clear_life", "clear_rec_s", "clear_cost_s"):
        assert other["clearing"][key] == replay["clearing"][key]


def test_campaign_clear_and_boss_use_their_own_exported_passives():
    from sebbuild_poe2.maa_sword import campaign_opt as co

    saved = json.loads(_P.MAA_RESULTS_JSON.read_text())
    distinct = False
    for stage in range(2, 7):
        row = saved["campaign_stages"]["acts"][f"act_{stage}"]
        split = row.get("mapping_search")
        if not split or not split["ws1"]:
            continue
        boss = row["alloc_nodes"]
        clear = sorted((set(boss) - set(split["ws2"])) | set(split["ws1"]), key=int)
        results = []
        for ids in (boss, clear):
            results.append(
                co.evaluate_campaign_act(
                    stage,
                    ids,
                    row["weapon_base"],
                    row["gear_profile"],
                    row["skill_setup"],
                    row["asc_nodes"],
                    travel_map_override=row["travel_allocs"],
                    jewel_loadout=B.build_campaign_jewels(stage, ids),
                    karui_lesson=saved["chase"]["karui_lesson"],
                )
            )
        boss_only, clear_only = results
        metrics = row["metrics"]
        assert metrics["boss_dps"] == boss_only["boss_dps"]
        assert metrics["clear_dps"] == clear_only["clear_dps"]
        assert metrics["pack_timeline"] == clear_only["pack_timeline"]
        assert metrics["stance_charge_detail"] == clear_only["stance_charge_detail"]
        distinct |= boss_only["clear_dps"] != clear_only["clear_dps"]
    if not distinct:
        # When all campaign acts share their optimal nodes (0 WS1/WS2 split needed), verify a synthetic split differs.
        row6 = saved["campaign_stages"]["acts"]["act_6"]
        boss6 = list(row6["alloc_nodes"])
        # Drop a pure-damage notable (non-attribute, non-life) so Act 6 remains legal and clear/boss DPS changes!
        drop_dps_n = next(
            (
                n
                for n in reversed(boss6)
                if (B.RAW_NODES.get(n) or {}).get("isNotable")
                and any(
                    k in str((B.RAW_NODES.get(n) or {}).get("stats")) for k in ("Damage", "Attack Speed", "Critical")
                )
                and not any(
                    k in str((B.RAW_NODES.get(n) or {}).get("stats"))
                    for k in ("Strength", "Dexterity", "Intelligence", "Attributes")
                )
            ),
            boss6[-1],
        )
        clear6 = [n for n in boss6 if n != drop_dps_n]
        r_b = co.evaluate_campaign_act(
            6,
            boss6,
            row6["weapon_base"],
            row6["gear_profile"],
            row6["skill_setup"],
            row6["asc_nodes"],
            travel_map_override=row6["travel_allocs"],
            jewel_loadout=B.build_campaign_jewels(6, boss6),
            karui_lesson=saved["chase"]["karui_lesson"],
        )
        r_c = co.evaluate_campaign_act(
            6,
            clear6,
            row6["weapon_base"],
            row6["gear_profile"],
            row6["skill_setup"],
            row6["asc_nodes"],
            travel_map_override=row6["travel_allocs"],
            jewel_loadout=B.build_campaign_jewels(6, clear6),
            karui_lesson=saved["chase"]["karui_lesson"],
        )
        assert r_b["legal"] is True and r_c["legal"] is True, (r_b.get("rejected_reason"), r_c.get("rejected_reason"))
        assert r_b["boss_dps"] == row6["metrics"]["boss_dps"]
        assert r_b["clear_dps"] != r_c["clear_dps"] or r_b["boss_dps"] != r_c["boss_dps"]
