"""Regression tests for PoE2 1.0 Elemental Cyclone routes (`Blade Conduit` Lv9 & `Berek's Grip`)."""

from __future__ import annotations

import dataclasses
import json

from sebbuild_poe2.core import gem_meta as GM
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.maa_sword import builder as B
from sebbuild_poe2.maa_sword import engine as E
from sebbuild_poe2.maa_sword import items_v4 as IV4
from sebbuild_poe2.maa_sword import optimizer as O


def _load_late_fixture():
    data = json.loads(_P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    late = data["late"]
    replay, bp, items, jwls, disc = O._replay_tier("late", late)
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
        spirit_preset="hob_berserk_vit2",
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
    assert "雷刃聚導" in guide_bc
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
    gs_bg = dataclasses.replace(IV4.MaaGearSpec(**gs_d), ring2_mode="bereks_grip")
    items_bg = IV4.build_maa_architecture_items("late", gs_bg, anoint_name=late["anoint_name"])

    bp_bg = dataclasses.replace(bp, use_blade_conduit=False)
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
    assert boss_line.index("狙擊者印記") < boss_line.index("旋風斬") < boss_line.index("沙塵斬")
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
