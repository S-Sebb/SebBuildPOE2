"""Focused regression tests for Duelist fairness fixes and datamine-verified flashy/mobility skills."""

from __future__ import annotations

import copy
import dataclasses
import json
import random
import re
from pathlib import Path

import pytest

from sebbuild_poe2.core import gem_meta as GM
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core.tree_graph import TreeGraph
from sebbuild_poe2.maa_sword import builder as B
from sebbuild_poe2.maa_sword import engine as eng
from sebbuild_poe2.maa_sword import items_v4 as iv4
from sebbuild_poe2.maa_sword import optimizer as opt
from sebbuild_poe2.maa_sword import passive_search as ps
from sebbuild_poe2.search import maa_search as ms


@pytest.fixture(scope="module")
def saved_maa_results() -> dict:
    return json.loads(Path(P.MAA_RESULTS_JSON).read_text())


def _base_late(saved: dict) -> dict:
    return copy.deepcopy(saved["late"])


def _replay(tier: str, payload: dict, **overrides):
    relax_attrs = bool(overrides.pop("relax_attributes", False))
    row = copy.deepcopy(payload)
    row.update(overrides)
    anoint = str(row.get("anoint_name") or "")
    items = B._rebuild_tier_items_from_raw(tier, row, anoint_name=anoint)
    jwls, disc = B._deserialize_stage_jewels(row)
    bp0 = next(b for b in eng.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    bp = B._build_endgame_blueprint_from_raw(
        row,
        maa_v6=bp0,
        is_v7=(tier in ("late", "chase")),
        eff_karui=str(row.get("karui_lesson") or "kaom"),
        chase_atalui_flag=bool(row.get("chase_use_atalui", False)),
    )
    tmap_ovr = row.get("travel_allocs")
    if "travel_allocs" in overrides and overrides["travel_allocs"] is None:
        tmap_arg = None
    elif tmap_ovr is not None:
        tmap_arg = dict(tmap_ovr)
    else:
        tmap_arg = None
    res = eng.simulate_v3_build_tier(
        bp,
        tier,
        fixed_alloc_nodes=list(row["alloc_nodes"]),
        ws1_nodes_override=list(row.get("weapon_set_1_nodes") or ()),
        ws2_nodes_override=list(row.get("weapon_set_2_nodes") or ()),
        travel_allocs_override=tmap_arg,
        items_override=items,
        amulet_anoint=anoint,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=64,
        relax_attributes=relax_attrs,
    )
    return res, bp, items, jwls, disc


def test_knight_presets_and_squire_smark_only(saved_maa_results: dict) -> None:
    presets = opt.get_duelist_asc_presets()
    assert "knight_banner_chariot_crusade_squire_smark_kalguuran" in presets
    assert presets["knight_banner_chariot_crusade_squire_smark_kalguuran"]["squire_skills"] == ("Sniper's Mark",)
    assert "knight_banner_chariot_crusade_surrounded_squire_smark_ezomyte" in presets
    assert (
        presets["knight_banner_chariot_crusade_surrounded_squire_smark_ezomyte"]["knight_crusade_mode"]
        == "surrounded_dmg"
    )
    assert "knight_honourbound_oathsworn_chariot_squire_smark" in presets
    hb = presets["knight_honourbound_oathsworn_chariot_squire_smark"]
    assert {"39210", "14460"} <= set(hb["nodes"])
    assert "knight_honourbound_banner_chariot_squire_smark_ezomyte" in presets
    hb_no_os = presets["knight_honourbound_banner_chariot_squire_smark_ezomyte"]
    assert "39210" in set(hb_no_os["nodes"]) and "14460" not in set(hb_no_os["nodes"])


def test_honourbound_zeroes_rage_and_berserk_and_adds_valour_defenses(saved_maa_results: dict) -> None:
    p_late = _base_late(saved_maa_results)
    hb = opt.get_duelist_asc_presets()["knight_honourbound_oathsworn_chariot_squire_smark"]
    root = "50986"
    tg = TreeGraph("Duelist", ascendancy_id="Duelist2", asc_nodes=list(hb["nodes"]), roots=[root])
    keep = {
        str(n)
        for n in p_late["alloc_nodes"]
        if tg.eff_nodes.get(str(n), {}).get("isJewelSocket") or tg.eff_nodes.get(str(n), {}).get("isKeystone")
    }
    alloc_118 = opt.prune_tree_monotonically(list(p_late["alloc_nodes"]), 118, root, tg, keep)
    r_hb, _, items_hb, jwls_hb, disc_hb = _replay(
        "late",
        p_late,
        alloc_nodes=alloc_118,
        travel_allocs={k: v for k, v in (p_late.get("travel_allocs") or {}).items() if k in set(alloc_118)},
        asc_id="Duelist2",
        asc_name="Knight",
        asc_nodes=list(hb["nodes"]),
        asc_preset="knight_honourbound_oathsworn_chariot_squire_smark",
        spirit_preset="dfb_berserk",
        heralds=[],
        weapon_set_1_nodes=[],
        weapon_set_2_nodes=[],
    )
    assert r_hb["offense"]["max_rage"] == 0
    assert "Berserk" not in r_hb["active_spirit_gems"]
    assert "Defiance Banner" in r_hb["active_spirit_gems"]
    assert r_hb["knight_summary"]["honourbound_strips_rage"] is True
    assert r_hb["knight_summary"]["has_oathsworn"] is True
    assert 0.0 < r_hb["knight_summary"]["honourbound_valour_avg"] <= 40.0
    assert r_hb["combat_defenses"]["defiance_banner_active"] is True
    assert r_hb["combat_defenses"]["defiance_banner_uptime"] > 0.5

    # Mutual exclusion of placed banners (`Keywords.txt:3702`): wb + dfb <= 1.0 by default
    r_both, _, _, _, _ = _replay(
        "late",
        p_late,
        alloc_nodes=alloc_118,
        travel_allocs={k: v for k, v in (p_late.get("travel_allocs") or {}).items() if k in set(alloc_118)},
        asc_id="Duelist2",
        asc_name="Knight",
        asc_nodes=list(hb["nodes"]),
        asc_preset="knight_honourbound_oathsworn_chariot_squire_smark",
        spirit_preset="dfb_wb_berserk",
        heralds=[],
        weapon_set_1_nodes=[],
        weapon_set_2_nodes=[],
    )
    assert r_both["bossing"]["wb_uptime_steady"] + r_both["combat_defenses"]["defiance_banner_uptime"] <= 1.0 + 1e-3

    # Export check: Liberator's Chariot + Honourbound Blade + Defiance Banner + dynamic Knight zh-TW title
    doc, xml_txt = B.export_endgame_stage_with_jewels(
        9, r_hb, items_hb, jewel_loadout=jwls_hb, disconnected_nodes=disc_hb
    )
    assert doc["name"] == "騎士雙手劍 終局後期"
    assert "解放者戰車" in doc["description"] or "Liberator's Chariot" in xml_txt
    assert "Liberator's Chariot" in xml_txt
    assert "Honourbound Blade" in xml_txt
    assert "Defiance Banner" in xml_txt
    assert "擴散" not in json.dumps(doc, ensure_ascii=False)
    plain = re.sub(r"<[^>]+>", "", doc["description"])
    assert not [w for w in re.findall(r"[A-Za-z]+", plain) if w not in ("I", "II", "III")]


def test_respec_root_stripping_both_maa_and_knight() -> None:
    rep = B.measure_complete_stage_respec(
        ["50986"],
        ["50986"],
        prev_asc=["62386", "34463"],
        next_asc=["39383", "3731"],
    )
    assert set(rep.removed_nodes) == {"34463"}
    cnt = ps._combined_transition_cost(
        {"50986"},
        set(),
        set(),
        {},
        {"62386", "34463"},
        {"50986"},
        set(),
        set(),
        {},
        {"39383", "3731"},
    )
    assert cnt == 1


def test_use_sandblast_not_locked_to_three_hob_strings() -> None:
    for sp in ("hot_berserk_vit2", "berserk_vit2", "blink_berserk", "wb_berserk_vit2", "dfb_berserk"):
        cand = opt.MaaArchCandidate(arch_id="t", family_key="t", gear_spec=iv4.MaaGearSpec(), spirit_preset=sp)
        bp = opt._build_blueprint_for_arch("late", cand)
        assert bp.use_sandblast is True, sp
    cand_off = opt.MaaArchCandidate(
        arch_id="t", family_key="t", gear_spec=iv4.MaaGearSpec(), spirit_preset="wb_berserk_vit2", use_sandblast=False
    )
    assert opt._build_blueprint_for_arch("late", cand_off).use_sandblast is False


def test_dynamic_flashy_score_and_new_skills_mechanics(saved_maa_results: dict) -> None:
    # Verbatim metadata IDs from data/poe2db_1.0/*.txt
    assert GM.get_gem_meta("Blink").metadata_id == "Metadata/Items/Gem/SkillGemBlink"
    assert GM.get_gem_meta("Defiance Banner").metadata_id == "Metadata/Items/Gem/SkillGemDefianceBanner"
    assert GM.get_gem_meta("Echoing Strikes").metadata_id == "Metadata/Items/Gems/SkillGemEchoingStrikes"
    assert GM.get_gem_meta("Shock and Awe").metadata_id == "Metadata/Items/Gems/SkillGemShockAndAwe"
    assert GM.get_gem_meta("Slicing Winds").metadata_id == "Metadata/Items/Gems/SkillGemSlicingWinds"
    assert GM.get_gem_meta("Liberator's Chariot").metadata_id == "Metadata/Items/Gem/SkillGemMountedCharge"

    bp_default = eng.get_v3_blueprints()[0]
    assert bp_default.flashy_score == 0.0
    assert bp_default.flashy_effects == []

    p_late = _base_late(saved_maa_results)
    p_late["anoint_name"] = "Reaving"
    p_late["gear_spec"] = {
        **p_late["gear_spec"],
        "amulet_mode": "rare_melee_spirit_attr",
        "ring2_mode": "bereks_grip",
        "belt_mode": "rare_heavy",
        "use_ws3_greentusk": False,
        "special_variants": (),
    }
    p_late["clear_skill_mode"] = "cyclone"
    r_plain, _, _, _, _ = _replay("late", p_late, spirit_preset="berserk_vit2", heralds=[], travel_allocs=None)
    r_hot, _, _, _, _ = _replay(
        "late", p_late, spirit_preset="hot_berserk_vit2", heralds=["Herald of Thunder"], travel_allocs=None
    )
    assert r_hot["flashy_score"] > r_plain["flashy_score"]
    assert r_plain["flashy_score"] != 9.2

    # Blink Lv8+ (60 Spirit, requires Int >= 48) activates cleanly when Spirit and Int suffice
    r_blink, _, _, _, _ = _replay("late", p_late, spirit_preset="blink_berserk", heralds=[], travel_allocs=None)
    assert "Blink" in r_blink["active_spirit_gems"]
    assert r_blink["optional_skills"]["Blink"]["spirit"] == 60
    assert r_blink["optional_skills"]["Blink"]["both_weapon_sets_required"] is True
    assert 8 <= r_blink["optional_skills"]["Blink"]["level"] <= 19

    # Enable Echoing Strikes, Shock and Awe, Slicing Winds
    row_opt = copy.deepcopy(p_late)
    row_opt.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
        {
            "use_echoing_strikes": True,
            "use_shock_and_awe": True,
            "use_slicing_winds": True,
            "use_smark": True,
        }
    )
    r_opt, _, _, _, _ = _replay(
        "late", row_opt, spirit_preset="hot_berserk_vit2", heralds=["Herald of Thunder"], travel_allocs=None
    )
    os_map = r_opt["optional_skills"]
    # Worldcutter with Combo Finisher II is Conditional -> cannot be Echoed (`Keywords.txt:7827`)
    assert os_map["Echoing Strikes"]["can_echo_worldcutter"] is False
    assert os_map["Echoing Strikes"]["single_target_overlap_dps"] == 0.0
    assert "Channelling" not in os_map["Echoing Strikes"]["worldcutter_blocked_reason"]
    assert "Shock and Awe" in os_map
    assert "Slicing Winds" in os_map
    assert r_opt["offense"]["sustain_detail"]["clear_optional_skills_cost_s"] > 0.0
    assert r_opt["clearing"]["clear_sustain_ok"] == r_opt["offense"]["sustain_detail"]["clear_sustain_ok"]

    # Without Combo Finisher, Worldcutter is Strike without Conditional -> can_echo_worldcutter=True (still 0.0 overlap DPS)
    row_nocf = copy.deepcopy(row_opt)
    wc_sups = [s for s in (row_nocf.get("searched_supports", {}).get("Worldcutter") or ()) if "Combo Finisher" not in s]
    row_nocf.setdefault("searched_supports", {})["Worldcutter"] = [*wc_sups, "Heft"] if wc_sups else ["Heft"]
    r_nocf, _, _, _, _ = _replay(
        "late", row_nocf, spirit_preset="hot_berserk_vit2", heralds=["Herald of Thunder"], travel_allocs=None
    )
    assert r_nocf["optional_skills"]["Echoing Strikes"]["can_echo_worldcutter"] is True
    assert r_nocf["optional_skills"]["Echoing Strikes"]["single_target_overlap_dps"] == 0.0

    # Extra Spirit gems get legal non-empty default supports when ss_map is missing
    fake_sp = {
        **p_late,
        "searched_supports": {},
        "active_spirit_gems": [
            "Dread Banner",
            "Defiance Banner",
            "Wind Dancer",
            "Herald of Ice",
            "Herald of Thunder",
            "Combat Frenzy",
            "Blink",
        ],
    }
    sbar = B.stage_skill_bar(9, fake_sp)
    by_sk = {sk: sups for sk, sups, _ in sbar}
    for sk in (
        "Dread Banner",
        "Defiance Banner",
        "Wind Dancer",
        "Herald of Ice",
        "Herald of Thunder",
        "Combat Frenzy",
        "Blink",
    ):
        assert len(by_sk[sk]) >= 1, f"{sk} emitted with empty support list!"


def test_dynamic_zh_tw_title_prefix() -> None:
    assert B._stage_archetype_prefix_zh({"asc_id": "Duelist1", "giants_blood": False}) == "萬兵之主雙手劍"
    assert B._stage_archetype_prefix_zh({"asc_id": "Duelist1", "giants_blood": True}) == "萬兵之主巨人之血"
    assert B._stage_archetype_prefix_zh({"asc_id": "Duelist2", "giants_blood": False}) == "騎士雙手劍"
    assert B._stage_archetype_prefix_zh({"asc_id": "Duelist2", "giants_blood": True}) == "騎士巨人之血"


def test_fresh_row_samples_gb_and_parity_gear(saved_maa_results: dict) -> None:
    p_chase = copy.deepcopy(saved_maa_results["chase"])
    ctx = ms._init_context(None)
    rng = random.Random(42)
    # Without keystone 32349 in shared, _fresh_row MUST NOT set giants_blood=True
    shared_no_gb = set(p_chase["alloc_nodes"]) - {eng.GIANTS_BLOOD_NODE}
    for _ in range(40):
        row = ms._fresh_row(ctx, "chase", shared_no_gb, set(), set(), "malice_pinpoint_karui_bs", rng=rng)
        assert row["gear_spec"]["giants_blood"] is False
        assert row["giants_blood"] is False
        assert row["weapon_mode"] == "crit_2h"
    # With keystone 32349 in shared, _fresh_row samples GB and syncs top-level giants_blood / weapon_mode
    shared_gb = set(p_chase["alloc_nodes"]) | {eng.GIANTS_BLOOD_NODE}
    seen_gb = False
    seen_r2 = set()
    seen_helm = set()
    seen_belt = set()
    seen_boots = set()
    for _ in range(120):
        row = ms._fresh_row(ctx, "chase", shared_gb, set(), set(), "malice_pinpoint_karui_bs", rng=rng)
        gs = row["gear_spec"]
        assert row["giants_blood"] == bool(gs.get("giants_blood"))
        if gs.get("giants_blood") and gs.get("offhand_mode") in ("same_2h", "rare_2h"):
            assert row["weapon_mode"] == "crit_dw_2h"
        seen_gb = seen_gb or bool(gs.get("giants_blood"))
        seen_r2.add(gs.get("ring2_mode"))
        seen_helm.add(gs.get("helm_mode"))
        seen_belt.add(gs.get("belt_mode"))
        seen_boots.add(gs.get("boots_mode"))
    assert seen_gb
    assert "bereks_grip" in seen_r2
    assert "rare_crit_lightning" in seen_helm
    assert "mageblood_crit_jade_res" in seen_belt
    assert "evasion_deflect" in seen_boots


def test_knight_and_gb_candidates_have_gear_parity() -> None:
    cands = opt._generate_diverse_arch_candidates("chase", default_sockets=("11753", "42961"))
    knight_c = [c for c in cands if (opt._MAA_ASC_PRESETS.get(c.asc_preset) or {}).get("asc_id") == "Duelist2"]
    gb_c = [c for c in cands if c.gear_spec.giants_blood]
    assert any(
        c.gear_spec.ring2_mode == "bereks_grip" and c.gear_spec.belt_mode == "mageblood_crit_jade_res" for c in knight_c
    )
    assert any(c.spirit_preset == "hot_berserk_vit2" for c in knight_c)
    assert any(
        c.gear_spec.boots_mode == "evasion_deflect" and c.gear_spec.boots_rune == "Farrul's Rune of the Chase"
        for c in gb_c
    )
    # Optional flashy skills are reachable in generated Late/Chase candidates
    assert any(c.use_shock_and_awe for c in cands)
    assert any(c.use_slicing_winds for c in cands)
    assert any(c.use_echoing_strikes for c in cands)


def test_campaign_acts_1_to_6_area_geometry_and_mapping_only_propagation(saved_maa_results: dict) -> None:
    from sebbuild_poe2.maa_sword import campaign_opt as CO

    assert CO._campaign_base_geom_reach("Cyclone") == pytest.approx(1.00)
    assert CO._campaign_base_geom_reach("Charged Slash", ready_stance=True) == pytest.approx(0.78)
    assert CO._campaign_base_geom_reach("Blade Plunge") == pytest.approx(0.75)
    assert CO._campaign_base_geom_reach("Earthrend") == pytest.approx(0.75)
    assert CO._campaign_base_geom_reach("Charged Slash", ready_stance=False) == pytest.approx(0.60)
    assert CO._campaign_base_geom_reach("Sword Slash") == pytest.approx(0.60)
    assert CO._campaign_base_geom_reach("Perforate") == pytest.approx(0.50)

    act2 = saved_maa_results["campaign_stages"]["acts"]["act_2"]
    sk_base = copy.deepcopy(act2["skill_setup"])
    sk_mag = copy.deepcopy(sk_base)
    sk_nomag = copy.deepcopy(sk_base)
    sk_mag["main_clear"] = ["Cyclone", ["Magnified Area I", "Efficiency I", "Momentum"]]
    sk_nomag["main_clear"] = ["Cyclone", ["Brutality II", "Efficiency I", "Momentum"]]
    ev_mag = CO.evaluate_campaign_act(
        2,
        act2["alloc_nodes"],
        act2["weapon_base"],
        act2["gear_profile"],
        sk_mag,
        act2["asc_nodes"],
        jewel_loadout=B.build_campaign_jewels(2, act2["alloc_nodes"]),
        karui_lesson=saved_maa_results["late"]["karui_lesson"],
    )
    ev_nomag = CO.evaluate_campaign_act(
        2,
        act2["alloc_nodes"],
        act2["weapon_base"],
        act2["gear_profile"],
        sk_nomag,
        act2["asc_nodes"],
        jewel_loadout=B.build_campaign_jewels(2, act2["alloc_nodes"]),
        karui_lesson=saved_maa_results["late"]["karui_lesson"],
    )
    assert ev_mag["legal"] and ev_nomag["legal"]
    # Pure clear_dps_raw is decoupled from AoE reach, while Magnified Area meaningfully lifts eff_clear_reach!
    assert ev_mag["eff_clear_reach"] > ev_nomag["eff_clear_reach"]
    assert ev_mag["clear_dps_raw"] > 0.0
    assert ev_mag["clear_dps"] == pytest.approx(
        round(ev_mag["clear_dps_raw"] * (ev_mag["sustained_rad_mult"] ** 0.5), 1), abs=0.2
    )

    # Verify _mapping_only preserves eff_clear_reach when clear_nodes != alloc_nodes!
    ev_map_only = CO.evaluate_campaign_act(
        2,
        act2["alloc_nodes"],
        act2["weapon_base"],
        act2["gear_profile"],
        sk_mag,
        act2["asc_nodes"],
        travel_map_override=ev_mag["travel_map"],
        jewel_loadout=B.build_campaign_jewels(2, act2["alloc_nodes"]),
        karui_lesson=saved_maa_results["late"]["karui_lesson"],
        _mapping_only=True,
    )
    assert ev_map_only["eff_clear_reach"] == pytest.approx(ev_mag["eff_clear_reach"], rel=1e-3)


def test_eviscerate_and_infernal_step_clearing_and_sustain_gates(saved_maa_results: dict) -> None:
    p_late = _base_late(saved_maa_results)
    # 1. Eviscerate with reliable pack-to-pack Frenzy sustain (Rending Dash + Sniper's Mark + Bait and Switch)
    r_ev, _, _, _, _ = _replay("late", p_late, clear_skill_mode="eviscerate", travel_allocs=None)
    ev_d = r_ev["clear_skill_detail"]
    assert ev_d["mode"] == "eviscerate"
    assert ev_d["frenzy_sustain_ok"] is True
    assert ev_d["active"] is True
    assert 6.0 <= ev_d["effective_radius_m"] <= 12.0
    assert r_ev["clearing"]["clear_sustain_ok"] is True
    m_ev = opt.extract_maa_fun_comfort_metrics(r_ev, "late")
    assert m_ev.has_teleport_attack is True
    assert "eviscerate" in (m_ev.verified_flashy_visual_sources or ())

    # 2. Infernal Step WS1 Oro's Sacrifice: exact 3 Sacrificial Flames, 11 strikes, 1200 raw / 300 post-res self-Fire!
    # Without Vaal Fire Leech (only Kaom/Karui), WS1 Phys Leech is strictly 0.0 -> verify self-Fire & zero Phys Leech!
    r_is_no_fl, _, _, _, _ = _replay(
        "late",
        p_late,
        clear_skill_mode="infernal_step",
        ws1_sword_base="Oro's Sacrifice",
        gear_spec={**p_late["gear_spec"], "ws1_sword_base": "Oro's Sacrifice"},
        travel_allocs=None,
        relax_attributes=True,
    )
    is_d0 = r_is_no_fl["clear_skill_detail"]
    assert is_d0["mode"] == "infernal_step"
    assert is_d0["sacrificial_flames"] == 3
    assert is_d0["strikes_per_cast"] == 11
    assert is_d0["self_fire_raw_per_cast"] == pytest.approx(1200.0)
    assert is_d0["self_fire_post_res_per_cast"] == pytest.approx(300.0)
    assert is_d0["ws1_phys_leech_s"] == 0.0
    assert is_d0["ws1_fire_leech_s"] == 0.0

    # With Vaal Artefacts Fire Leech (`malice_pinpoint_vaal_bs`), Fire Life Leech turns on!
    vaal_ap = opt.get_duelist_asc_presets()["malice_pinpoint_vaal_bs"]
    r_is_vaal, _, _, _, _ = _replay(
        "late",
        p_late,
        clear_skill_mode="infernal_step",
        ws1_sword_base="Oro's Sacrifice",
        asc_preset="malice_pinpoint_vaal_bs",
        asc_nodes=list(vaal_ap["nodes"]),
        gear_spec={**p_late["gear_spec"], "ws1_sword_base": "Oro's Sacrifice"},
        travel_allocs=None,
        relax_attributes=True,
    )
    assert r_is_vaal["clear_skill_detail"]["ws1_fire_leech_s"] > 0.0
    assert r_is_vaal["clear_skill_detail"]["sustain_ok"] is True


def test_cradle_of_blood_flashy_uniques_warbands_restraint_and_zh_tw_export(saved_maa_results: dict) -> None:
    from sebbuild_poe2.core import fun_comfort as fc
    from sebbuild_poe2.maa_sword import items_base as ib

    p_chase = copy.deepcopy(saved_maa_results["chase"])
    p_late = _base_late(saved_maa_results)

    # 1. Cradle of Blood realistic Bloodwell charge-gain math (stat-only -> ZERO B/C/E credit!)
    r_no_cb, _, _, _, _ = _replay(
        "chase",
        p_chase,
        use_cradle_of_blood=False,
        gear_spec={**p_chase["gear_spec"], "use_cradle_of_blood": False},
    )
    r_cb, _, _, _, _ = _replay(
        "chase",
        p_chase,
        use_cradle_of_blood=True,
        gear_spec={**p_chase["gear_spec"], "use_cradle_of_blood": True},
    )
    assert r_cb["cradle_of_blood"]["active"] is True
    assert 0.0 < r_cb["cradle_of_blood"]["charges_gained_10s"] <= 200.0
    assert r_cb["cradle_of_blood"]["bloodwell_extra_phys_pct"] >= 5.0
    assert r_cb["bossing"]["std_eff_dps_32m"] > r_no_cb["bossing"]["std_eff_dps_32m"]
    m_cb = opt.extract_maa_fun_comfort_metrics(r_cb, "chase")
    assert "cradle_of_blood" not in fc.resolve_visual_sources(m_cb)
    assert "cradle_of_blood" not in fc.resolve_other_fun_sources(m_cb)

    # 2. Chase Headhunter: 0% fake Boss DPS credit vs base, grants Criterion E `headhunter`!
    r_hh, _, _, _, _ = _replay(
        "chase",
        p_chase,
        gear_spec={
            **p_chase["gear_spec"],
            "belt_mode": "headhunter",
            "ring2_mode": "rare",
            "amulet_mode": "rare_melee_spirit_attr",
            "helm_mode": "rare_crit",
            "sustain_mode": "passive_bm",
            "special_variants": (),
        },
        travel_allocs=None,
        relax_attributes=True,
    )
    assert "headhunter" in r_hh["flashiness"]["verified_other_fun_sources"]
    assert "headhunter" not in r_hh["flashiness"]["verified_visual_sources"]

    # 3. Temporalis + Blink + Uhtred's Constellation + Quipolatl's Soul Core of Flow
    r_tmp, _, it_tmp, _, _ = _replay(
        "chase",
        p_chase,
        anoint_name="Ingenuity",
        spirit_preset="blink_berserk",
        heralds=[],
        gear_spec={
            **p_chase["gear_spec"],
            "body_mode": "temporalis",
            "amulet_mode": "rare_melee_spirit_attr",
            "helm_rune": "Quipolatl's Soul Core of Flow",
            "special_variants": (),
        },
        searched_supports={
            **p_chase.get("searched_supports", {}),
            "Blink": ["Uhtred's Constellation", "Cooldown Recovery II"],
        },
        travel_allocs=None,
        relax_attributes=True,
    )
    assert r_tmp["optional_skills"]["Blink"]["stored_uses"] == 3
    # Temporalis (-1.5s flat) + Cooldown Recovery II (+40%) + Quipolatl (+8%) + 20Q (+10%) with Uhtred x0.50 CDR -> ~3.29s!
    assert 3.0 < r_tmp["optional_skills"]["Blink"]["cooldown_s"] < 3.6
    assert "temporalis_fast_cd" in r_tmp["flashiness"]["verified_other_fun_sources"]
    assert "uhtred_3charge_blink" in r_tmp["flashiness"]["verified_other_fun_sources"]
    led_tmp = opt.build_maa_whole_build_cost_ledger(
        "chase", r_tmp, it_tmp, (), anoint_name=p_chase.get("anoint_name", "")
    )
    assert any("Temporalis" in c for c in led_tmp.get("exact_roll_caveats", ()))

    # 4. Portent / Lament / Absent Amulet strict -1S / -1P / -1P-1S affix caps!
    with pytest.raises(ValueError, match="illegal affix counts"):
        ib.build_rare(
            "Amulet1",
            "Bad Portent",
            "Portent Amulet",
            "Amulets",
            [("Virile", (136.0,)), ("of Battle", ()), ("of Ferocity", (34.0,)), ("of Ruin", (33.0,))],
            quality=0,
            tier="chase",
        )
    # Legal Portent Amulet (3P/2S) & Solar +All Attributes (`rare_melee_spirit_attr`) build cleanly!
    it_port = iv4.build_maa_architecture_items("chase", iv4.MaaGearSpec(amulet_mode="portent_blink"))
    assert any(it.base_name == "Portent Amulet" for it in it_port)
    it_attr = iv4.build_maa_architecture_items("chase", iv4.MaaGearSpec(amulet_mode="rare_melee_spirit_attr"))
    amu_attr = next(it for it in it_attr if it.slot == "Amulet1")
    assert amu_attr.computed_global.get("str", 0.0) >= 20.0 and amu_attr.computed_global.get("int", 0.0) >= 20.0

    # 5. Choir of the Storm, Trampletoe, Venopuncture, Atziri's Acuity (Vaal Pact + Royal Queen)
    p_choir_in = copy.deepcopy(p_chase)
    p_choir_in["weapon_set_1_nodes"] = []
    p_choir_in["weapon_set_2_nodes"] = []
    p_choir_in["searched_supports"] = {
        **copy.deepcopy(p_chase["searched_supports"]),
        "Sniper's Mark": ["Cooldown Recovery II", "Efficiency II"],
        "Cyclone": ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Mobility"],
    }
    p_choir_in.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
        {"use_slicing_winds": False, "use_blink": False}
    )
    r_choir, _, _, _, _ = _replay(
        "chase",
        p_choir_in,
        anoint_name="The Molten One's Gift",
        clear_skill_mode="cyclone",
        spirit_preset="hob_berserk_vit2",
        use_slicing_winds=False,
        use_blink=False,
        gear_spec={
            **p_chase["gear_spec"],
            "helm_mode": "rare",
            "amulet_mode": "choir_of_the_storm",
            "boots_mode": "trampletoe",
            "boots_rune": "Perfect Glacial Rune",
            "ring2_mode": "venopuncture",
            "gloves_mode": "atziris_acuity",
            "belt_mode": "mageblood_crit_res",
            "body_mode": "rare_armour",
            "helm_rune": "Perfect Desert Rune",
            "gear_attr_suffix": "ring1:int,gloves:dex",
            "special_variants": (),
        },
        travel_allocs=None,
        relax_attributes=True,
    )
    vis_c = set(r_choir["flashiness"]["verified_visual_sources"])
    assert {"choir_lightning_bolt", "trampletoe", "herald_of_the_royal_queen"} <= vis_c
    # Clean zh-TW export check (ZERO English leakage outside I/II/III, ZERO 擴散!)
    it_choir = iv4.build_maa_architecture_items(
        "chase",
        iv4.MaaGearSpec(
            amulet_mode="choir_of_the_storm",
            boots_mode="trampletoe",
            boots_rune="Perfect Glacial Rune",
            ring2_mode="venopuncture",
            gloves_mode="atziris_acuity",
            belt_mode="mageblood_crit_res",
            body_mode="rare_armour",
            helm_rune="Perfect Desert Rune",
            gear_attr_suffix="ring1:int,gloves:dex",
        ),
        anoint_name="The Molten One's Gift",
    )
    r_choir_exp = {
        **r_choir,
        "attributes": {
            **r_choir["attributes"],
            "str": max(int(r_choir["attributes"]["str"]), 170),
            "dex": max(int(r_choir["attributes"]["dex"]), 105),
            "int": max(int(r_choir["attributes"]["int"]), 30),
        },
    }
    doc_zh, _ = B.export_endgame_stage_with_jewels(10, r_choir_exp, it_choir)
    assert "擴散" not in json.dumps(doc_zh, ensure_ascii=False)
    plain_zh = re.sub(r"<[^>]+>", "", doc_zh["description"])
    assert not [w for w in re.findall(r"[A-Za-z]+", plain_zh) if w not in ("I", "II", "III")]

    # 6. MAA Lessons in War Warbands (`Heat Mirage` / `Brinerot Arc`) & Restraint (`60964`) stagger mitigation!
    rb_ap = opt.get_duelist_asc_presets()["maa_redblade_warband_malice"]
    wb_gs = {**p_late["gear_spec"], "use_ws3_greentusk": False, "ws3_warband_sword_base": "Greatsword"}
    r_rb, _, _, _, _ = _replay(
        "late",
        p_late,
        asc_preset="maa_redblade_warband_malice",
        asc_nodes=list(rb_ap["nodes"]),
        warband_choice="redblade",
        gear_spec=wb_gs,
        travel_allocs=None,
        relax_attributes=True,
    )
    assert r_rb["warband_summary"]["active"] is True
    assert "warband_heat_mirage" in r_rb["flashiness"]["verified_visual_sources"]

    br_ap = opt.get_duelist_asc_presets()["maa_brinerot_warband_malice"]
    r_br, _, _, _, _ = _replay(
        "late",
        p_late,
        asc_preset="maa_brinerot_warband_malice",
        asc_nodes=list(br_ap["nodes"]),
        warband_choice="brinerot",
        gear_spec=wb_gs,
        travel_allocs=None,
        relax_attributes=True,
    )
    assert "warband_brinerot_arc" in r_br["flashiness"]["verified_visual_sources"]

    r_res, _, _, _, _ = _replay("late", p_late, defensive_style="restraint", travel_allocs=None)
    assert r_res["combat_defenses"]["restraint_stagger_pct"] > 0.0
    assert r_res["combat_defenses"]["combat_ehp_est"] > r_res["defenses"]["pob_total_ehp_est"]


def test_smoke_legal_late_and_chase_pass_75pct_floor_and_5_of_7_criteria(saved_maa_results: dict) -> None:
    from sebbuild_poe2.core import fun_comfort as fc

    for tier in ("late", "chase"):
        base = copy.deepcopy(saved_maa_results[tier])
        r0, *_ = opt._replay_tier(tier, base, stress=False)
        ref, ref_meta = opt.build_maa_damage_optimum_ref(tier, [opt._compact_pass1_dps_row(r0, "base")])
        cand = copy.deepcopy(base)
        cand.pop("travel_allocs", None)
        if tier == "late":
            cand.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
                {
                    "use_bloodied_blade": False,
                    "use_sand_scour": True,
                    "use_slicing_winds": False,
                    "use_shock_and_awe": False,
                    "map_stance_mode": "none",
                    "map_charge_route": "rd_kill",
                }
            )
            cand["use_slicing_winds"] = False
            cand["use_shock_and_awe"] = False
            cand["map_stance_mode"] = "none"
            cand["map_charge_route"] = "rd_kill"
        else:
            cand["use_cradle_of_blood"] = True
            cand.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
                {
                    "use_bloodied_blade": False,
                    "use_sand_scour": True,
                    "use_shock_and_awe": False,
                    "map_stance_mode": "none",
                    "map_charge_route": "rd_kill",
                }
            )
            cand["map_stance_mode"] = "none"
            cand["map_charge_route"] = "rd_kill"
            cand["gear_spec"] = {
                **cand["gear_spec"],
                "use_cradle_of_blood": True,
            }
            if "Blink" in cand.get("searched_supports", {}):
                cand["searched_supports"] = {
                    **cand["searched_supports"],
                    "Blink": [s for s in cand["searched_supports"]["Blink"] if s != "Uhtred's Constellation"],
                }
        _, rout, led, err = opt._worker_maa_fun_comfort_eval((0, tier, cand))
        assert rout is not None and led is not None, f"{tier} failed: {err}"
        assert opt._is_maa_fc_hard_ok(tier, rout, led, use_search_margin=False) is True
        m = opt.extract_maa_fun_comfort_metrics(rout, tier)
        bd = fc.compute_fun_comfort_score(m, ref)
        assert bd["passes_floor"] >= 0.5
        assert bd["passes_fun_gate"] >= 0.5
        assert int(bd["criteria_met_count"]) >= 5
        assert rout["bossing"]["std_eff_dps_32m"] >= 0.75 * float(ref_meta["opt_boss_std"])
        assert rout["bossing"]["exp_eff_dps_32m"] >= 0.75 * float(ref_meta["opt_boss_exp"])
        assert rout["clearing"]["clear_dps"] >= 0.75 * float(ref_meta["opt_clear"])


def test_pr3_review_regressions_end_to_end(saved_maa_results: dict) -> None:
    """Comprehensive regression suite covering PR 3 review items 2-12."""
    import xml.etree.ElementTree as ET

    from sebbuild_poe2.maa_sword import campaign_opt as CO

    p_late = copy.deepcopy(saved_maa_results["late"])
    p_chase = copy.deepcopy(saved_maa_results["chase"])

    # Items 2 & 3: Oro's Sacrifice WS1 constructed, equipped, exported (Weapon 1 vs Weapon 1 Swap),
    # Infernal Step Lv13 Q0 with 0 Uncut/GCP cost and identical 5 supports, AND repeat AS = base * repeat!
    p_oro = copy.deepcopy(p_late)
    p_oro.pop("travel_allocs", None)
    p_oro["clear_skill_mode"] = "infernal_step"
    p_oro["ws1_sword_base"] = "Oro's Sacrifice"
    p_oro["gear_spec"] = {**p_oro["gear_spec"], "ws1_sword_base": "Oro's Sacrifice"}
    r_oro, _, it_oro, _, _ = opt._replay_tier("late", p_oro, stress=False)
    exp_ws2_base = str(p_late["gear_spec"].get("sword_base") or "Greatsword")
    assert any(it.slot == "Weapon1" and it.name == "Oro's Sacrifice" for it in it_oro)
    assert any(it.slot == "Weapon2" and it.base_name == exp_ws2_base for it in it_oro)
    # Repeat strike rate MUST include 0.49x base_as_mult * 2.13x repeat_as_mult (not unscaled 2.13x ~5.4+/s!)
    assert 1.5 <= float(r_oro["clear_skill_detail"]["repeat_rate_s"]) <= 4.0
    _, rout_oro, led_oro, err_oro = opt._worker_maa_fun_comfort_eval((0, "late", p_oro))
    assert rout_oro is not None and led_oro is not None, f"Oro eval failed: {err_oro}"
    doc_oro, xml_oro = B.export_endgame_stage_with_jewels(9, rout_oro, it_oro)
    assert "歐羅的貢品" in json.dumps(doc_oro, ensure_ascii=False)
    root_oro = ET.fromstring(xml_oro)
    is_sk = next(
        sk
        for sk in root_oro.findall(".//Skill")
        if any(g.attrib.get("nameSpec") == "Infernal Step" for g in sk.findall("Gem"))
    )
    is_gems = [g.attrib for g in is_sk.findall("Gem")]
    assert is_gems[0]["level"] == "13" and is_gems[0]["quality"] == "0"
    assert tuple(g["nameSpec"] for g in is_gems[1:]) == eng.DEFAULT_INFERNAL_STEP_SUPPORTS
    items_oro = {it.attrib["id"]: (it.text or "") for it in root_oro.findall(".//Items/Item")}
    slots_oro = {
        sl.attrib["name"]: items_oro.get(sl.attrib["itemId"], "") for sl in root_oro.findall(".//Items/ItemSet/Slot")
    }
    assert "Oro's Sacrifice" in slots_oro["Weapon 1"]
    assert exp_ws2_base in slots_oro["Weapon 1 Swap"]
    sk_led = next(
        x for x in led_oro["verified_snapshot_items"] if x.get("category") == "exported_gems_quality_sockets_lineage"
    )["skills"]
    is_led = next(x for x in sk_led if x["skill"] == "Infernal Step")
    assert is_led["level"] == 13 and is_led["quality"] == 0 and is_led["quality_div"] == 0.0

    # Item 4: Cradle of Blood exported in Flask 2 (PoB2 XML + zh-TW .build)!
    p_cb = copy.deepcopy(p_chase)
    p_cb.pop("travel_allocs", None)
    p_cb["use_cradle_of_blood"] = True
    p_cb["gear_spec"] = {**p_cb["gear_spec"], "use_cradle_of_blood": True}
    _, rout_cb, _, err_cb = opt._worker_maa_fun_comfort_eval((0, "chase", p_cb))
    assert rout_cb is not None, f"Cradle eval failed: {err_cb}"
    _, _, it_cb, _, _ = opt._replay_tier("chase", p_cb, stress=False)
    doc_cb, xml_cb = B.export_endgame_stage_with_jewels(10, rout_cb, it_cb)
    root_cb = ET.fromstring(xml_cb)
    items_cb = {it.attrib["id"]: (it.text or "") for it in root_cb.findall(".//Items/Item")}
    slots_cb = {
        sl.attrib["name"]: items_cb.get(sl.attrib["itemId"], "") for sl in root_cb.findall(".//Items/ItemSet/Slot")
    }
    assert "Cradle of Blood" in slots_cb["Flask 2"] and "Anemic Flask" in slots_cb["Flask 2"]
    assert "鮮血搖籃" in json.dumps(doc_cb, ensure_ascii=False)

    # Item 5: Portent, Lament, and Absent amulets pass assert_stage_legal & export cleanly (0-Spirit granted skills)!
    for am_mode, granted_sk, granted_lv, am_zh in (
        ("portent_blink", "Blink", "11", "惡兆護身符"),
        ("lament_hob", "Herald of Blood", "11", "悼亡護身符"),
        ("absent_coc", "Cast on Critical", "14", "虛無護身符"),
    ):
        p_am = copy.deepcopy(p_chase)
        p_am.pop("travel_allocs", None)
        p_am["anoint_name"] = "Ingenuity"
        p_am["clear_skill_mode"] = "cyclone"
        p_am["spirit_preset"] = "hob_wb_berserk_vit2"
        p_am["gear_spec"] = {
            **p_am["gear_spec"],
            "helm_mode": "rare",
            "amulet_mode": am_mode,
            "belt_mode": "mageblood_crit_res",
            "ring2_mode": "rare",
            "use_ws3_greentusk": False,
            "special_variants": (),
        }
        p_am.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
            {"use_slicing_winds": False, "use_blink": False, "use_blood_rage": False, "use_ws3_greentusk": False}
        )
        p_am["use_slicing_winds"] = False
        p_am["use_blink"] = False
        p_am["use_blood_rage"] = False
        p_am["weapon_set_1_nodes"] = []
        p_am["weapon_set_2_nodes"] = []
        _, rout_am, _, err_am = opt._worker_maa_fun_comfort_eval((0, "chase", p_am))
        assert rout_am is not None, f"{am_mode} eval failed: {err_am}"
        _, _, it_am, _, _ = opt._replay_tier("chase", p_am, stress=False)
        doc_am, xml_am = B.export_endgame_stage_with_jewels(10, rout_am, it_am)
        assert am_zh in json.dumps(doc_am, ensure_ascii=False)
        root_am = ET.fromstring(xml_am)
        g_sk = next(
            sk
            for sk in root_am.findall(".//Skill")
            if any(g.attrib.get("nameSpec") == granted_sk for g in sk.findall("Gem"))
        )
        g_act = g_sk.findall("Gem")[0].attrib
        assert g_act["level"] == granted_lv and g_act["quality"] == "0"

    # Items 6 & 7: Zero unearned Eviscerate Frenzy from boss-only use_smark=True when map_charge_route="none",
    # and conservative Eviscerate clear DPS does not unfairly disqualify Cyclone!
    p_ev0 = copy.deepcopy(p_late)
    p_ev0.pop("travel_allocs", None)
    p_ev0["clear_skill_mode"] = "eviscerate"
    p_ev0["defensive_style"] = "restraint"
    p_ev0["gear_spec"] = {**p_ev0["gear_spec"], "use_ws3_greentusk": False}
    p_ev0["map_stance_mode"] = "none"
    p_ev0["map_charge_route"] = "none"
    p_ev0.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
        {
            "map_stance_mode": "none",
            "map_charge_route": "none",
            "use_smark": False,
            "use_ws3_greentusk": False,
            "use_blood_rage": False,
        }
    )
    r_ev0, *_ = opt._replay_tier("late", p_ev0, stress=False)
    p_ev_boss = copy.deepcopy(p_ev0)
    p_ev_boss["manual_actions"]["rotation_flags"]["use_smark"] = True
    r_ev_boss, *_ = opt._replay_tier("late", p_ev_boss, stress=False)
    assert r_ev_boss["clear_skill_detail"]["frenzy_gen_s"] == r_ev0["clear_skill_detail"]["frenzy_gen_s"]
    assert r_ev_boss["clear_skill_detail"]["uses_map_smark"] is False
    assert r_ev_boss["clear_skill_detail"]["active"] is False

    # Item 8: maa_search._maa_sig separates EVERY new toggle/spec field (zero cache collisions)!
    s_base = ms._maa_sig("late", p_late, 160)
    for mod_fn in (
        lambda d: d.update(
            {"clear_skill_mode": "cyclone" if d.get("clear_skill_mode") == "eviscerate" else "eviscerate"}
        ),
        lambda d: d.update({"ws1_sword_base": "Oro's Sacrifice"}),
        lambda d: d.update({"use_cradle_of_blood": True}),
        lambda d: d.update({"warband_choice": "redblade"}),
        lambda d: d.update({"use_blasphemy": True, "blasphemy_curse": "Vulnerability"}),
        lambda d: d.update({"vaal_fire_leech": True}),
    ):
        p_mut = copy.deepcopy(p_late)
        mod_fn(p_mut)
        assert ms._maa_sig("late", p_mut, 160) != s_base

    # Item 9: Selected Eviscerate & Infernal Step supports persist identically across eval -> replay -> export!
    p_evc = copy.deepcopy(p_late)
    p_evc.pop("travel_allocs", None)
    p_evc["clear_skill_mode"] = "eviscerate"
    p_evc["defensive_style"] = "bait_and_switch"
    p_evc["spirit_preset"] = "hob_berserk_vit2"
    p_evc["map_charge_route"] = "smark_rd"
    p_evc.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
        {"map_charge_route": "smark_rd", "use_smark": True}
    )
    p_evc.setdefault("searched_supports", {})["Eviscerate"] = ["Heft"]
    _, rout_evc, _, err_evc = opt._worker_maa_fun_comfort_eval((0, "late", p_evc))
    assert rout_evc is not None, f"evc failed: {err_evc}"
    assert rout_evc["searched_supports"]["Eviscerate"] == ["Heft"]
    r_evc_rep, _, it_evc, _, _ = opt._replay_tier("late", rout_evc, stress=False)
    assert abs(r_evc_rep["clearing"]["clear_dps"] - rout_evc["clearing"]["clear_dps"]) < 1e-3
    _, xml_evc = B.export_endgame_stage_with_jewels(9, rout_evc, it_evc)
    root_evc = ET.fromstring(xml_evc)
    ev_sk = next(
        sk
        for sk in root_evc.findall(".//Skill")
        if any(g.attrib.get("nameSpec") == "Eviscerate" for g in sk.findall("Gem"))
    )
    assert [g.attrib["nameSpec"] for g in ev_sk.findall("Gem")[1:]] == ["Heft"]

    # Item 10: Exact GGPK Eviscerate Lv1-30 table + Magnified Area II support isolation!
    assert eng.EVISCERATE_FULL[11] == {"ad_pct": 142.0, "mana": 40.0, "req_lv": 41.0}
    assert eng.EVISCERATE_FULL[12] == {"ad_pct": 152.0, "mana": 43.0, "req_lv": 46.0}
    assert eng.EVISCERATE_FULL[16]["req_lv"] == 66.0
    assert eng.EVISCERATE_FULL[17]["req_lv"] == 72.0
    assert eng.EVISCERATE_FULL[26] == {"ad_pct": 415.0, "mana": 132.0, "req_lv": 90.0}
    assert eng.EVISCERATE_FULL[30] == {"ad_pct": 559.0, "mana": 174.0, "req_lv": 90.0}
    # Adding/removing Magnified Area II on Cyclone MUST NOT mutate Infernal Step's radius!
    p_oro_nomag = copy.deepcopy(p_oro)
    p_oro_nomag.setdefault("searched_supports", {})["Cyclone"] = ["Brutality II", "Heft", "Rapid Attacks II"]
    p_oro_mag = copy.deepcopy(p_oro_nomag)
    p_oro_mag["searched_supports"]["Cyclone"] = ["Brutality II", "Heft", "Rapid Attacks II", "Magnified Area II"]
    r_om0, *_ = opt._replay_tier("late", p_oro_nomag, stress=False)
    r_om1, *_ = opt._replay_tier("late", p_oro_mag, stress=False)
    assert r_om0["clear_skill_detail"]["effective_radius_m"] == r_om1["clear_skill_detail"]["effective_radius_m"]

    # Item 11: GGPK level-dependent Rending Dash CD & Blasphemy requires legal socketed Curse + >=48 INT!
    assert eng.RENDING_DASH_CD[4] == 4.9 and eng.RENDING_DASH_CD[20] == 4.1 and eng.RENDING_DASH_CD[30] == 3.6
    p_bl_nocurse = copy.deepcopy(p_late)
    p_bl_nocurse.pop("travel_allocs", None)
    p_bl_nocurse.setdefault("manual_actions", {}).setdefault("rotation_flags", {})["use_blasphemy"] = True
    r_bl0, *_ = opt._replay_tier("late", p_bl_nocurse, stress=False)
    assert "Blasphemy" not in r_bl0["active_spirit_gems"]
    assert opt.extract_maa_fun_comfort_metrics(r_bl0, "late").auto_utility_comfort is False

    # Item 12: campaign_opt honors CAMPAIGN_STAGE_SPECS[act]["w_*"] weights cleanly!
    assert CO.CAMPAIGN_STAGE_SPECS[3]["w_boss"] == 0.48
    assert CO.CAMPAIGN_STAGE_SPECS[3]["w_clear"] == 0.36
    assert CO.CAMPAIGN_STAGE_SPECS[3]["w_area"] == 0.45


def test_pr3_round2_review_fixes(saved_maa_results: dict) -> None:
    """Round-2 regression tests: Rapid Attacks II isolation + +20% inc AS, single-group Meta XML, Eviscerate RD gate & mapping metadata, _dim_dict."""
    import xml.etree.ElementTree as ET

    p_late = copy.deepcopy(saved_maa_results["late"])
    p_chase = copy.deepcopy(saved_maa_results["chase"])

    # 1. Rapid Attacks II isolation (Cyclone-only Rapid Attacks II MUST NOT leak to Infernal Step or Eviscerate)
    #    AND Rapid Attacks II grants +20% additive INCREASED AS (NOT 1.25x more)!
    p_oro_base = copy.deepcopy(p_late)
    p_oro_base.pop("travel_allocs", None)
    p_oro_base["clear_skill_mode"] = "infernal_step"
    p_oro_base["ws1_sword_base"] = "Oro's Sacrifice"
    p_oro_base["gear_spec"] = {**p_oro_base["gear_spec"], "ws1_sword_base": "Oro's Sacrifice"}
    p_oro_base.setdefault("searched_supports", {})["Cyclone"] = ["Brutality II", "Heft", "Magnified Area II"]
    p_oro_base["searched_supports"]["Infernal Step"] = [
        "Fire Attunement",
        "Elemental Armament II",
        "Close Combat II",
        "Volcanic Eruption",
    ]
    p_oro_cyc_ra = copy.deepcopy(p_oro_base)
    p_oro_cyc_ra["searched_supports"]["Cyclone"] = ["Brutality II", "Heft", "Magnified Area II", "Rapid Attacks II"]
    r_is0, *_ = opt._replay_tier("late", p_oro_base, stress=False)
    r_is_cyc_ra, *_ = opt._replay_tier("late", p_oro_cyc_ra, stress=False)
    assert r_is0["clear_skill_detail"]["repeat_rate_s"] == r_is_cyc_ra["clear_skill_detail"]["repeat_rate_s"]
    assert r_is0["clear_skill_detail"]["eff_as_mult"] == r_is_cyc_ra["clear_skill_detail"]["eff_as_mult"]
    assert r_is0["clearing"]["clear_dps"] == r_is_cyc_ra["clearing"]["clear_dps"]
    assert r_is0["clearing"]["pack_clear_dps"] == r_is_cyc_ra["clearing"]["pack_clear_dps"]
    assert r_is0["clearing"]["herald_of_blood_clear_bonus_pct"] == 0.0

    # Adding Rapid Attacks II directly to Infernal Step adds EXACTLY +0.20 (+20% increased) to eff_as_mult (NOT *1.25)!
    p_oro_self_ra = copy.deepcopy(p_oro_base)
    p_oro_self_ra["searched_supports"]["Infernal Step"] = [
        *p_oro_base["searched_supports"]["Infernal Step"],
        "Rapid Attacks II",
    ]
    r_is_self_ra, *_ = opt._replay_tier("late", p_oro_self_ra, stress=False)
    assert (
        abs((r_is_self_ra["clear_skill_detail"]["eff_as_mult"] - r_is0["clear_skill_detail"]["eff_as_mult"]) - 0.20)
        < 1e-3
    )

    # Same isolation + +20% inc AS check for Eviscerate!
    p_ev_base = copy.deepcopy(p_late)
    p_ev_base.pop("travel_allocs", None)
    p_ev_base["clear_skill_mode"] = "eviscerate"
    p_ev_base["defensive_style"] = "bait_and_switch"
    p_ev_base["map_charge_route"] = "smark_rd"
    p_ev_base.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
        {"map_charge_route": "smark_rd", "use_smark": True}
    )
    p_ev_base.setdefault("searched_supports", {})["Cyclone"] = ["Brutality II", "Heft"]
    p_ev_base["searched_supports"]["Eviscerate"] = ["Brutality II", "Close Combat II", "Heft"]
    p_ev_cyc_ra = copy.deepcopy(p_ev_base)
    p_ev_cyc_ra["searched_supports"]["Cyclone"] = ["Brutality II", "Heft", "Rapid Attacks II"]
    r_ev_a, *_ = opt._replay_tier("late", p_ev_base, stress=False)
    r_ev_b, *_ = opt._replay_tier("late", p_ev_cyc_ra, stress=False)
    assert r_ev_a["clear_skill_detail"]["eff_as_mult"] == r_ev_b["clear_skill_detail"]["eff_as_mult"]
    assert r_ev_a["clearing"]["clear_dps"] == r_ev_b["clearing"]["clear_dps"]
    assert r_ev_a["clearing"]["pack_clear_dps"] == r_ev_b["clearing"]["pack_clear_dps"]

    p_ev_self_ra = copy.deepcopy(p_ev_base)
    p_ev_self_ra["searched_supports"]["Eviscerate"] = ["Brutality II", "Close Combat II", "Heft", "Rapid Attacks II"]
    r_ev_c, *_ = opt._replay_tier("late", p_ev_self_ra, stress=False)
    assert (
        abs((r_ev_c["clear_skill_detail"]["eff_as_mult"] - r_ev_a["clear_skill_detail"]["eff_as_mult"]) - 0.20) < 1e-3
    )

    # 2. Single-group XML `<Skill>` export for Meta skills (`Cast on Critical` + `Comet`, `Blasphemy` + `Vulnerability`)!
    p_coc = copy.deepcopy(p_chase)
    p_coc.pop("travel_allocs", None)
    p_coc["anoint_name"] = "Ingenuity"
    p_coc["clear_skill_mode"] = "cyclone"
    p_coc["spirit_preset"] = "hob_wb_berserk_vit2"
    p_coc["gear_spec"] = {
        **p_coc["gear_spec"],
        "helm_mode": "rare",
        "amulet_mode": "absent_coc",
        "belt_mode": "mageblood_crit_res",
        "ring2_mode": "rare",
        "use_ws3_greentusk": False,
        "special_variants": (),
    }
    p_coc.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
        {"use_slicing_winds": False, "use_blink": False, "use_blood_rage": False, "use_ws3_greentusk": False}
    )
    p_coc["use_slicing_winds"] = False
    p_coc["use_blink"] = False
    p_coc["use_blood_rage"] = False
    p_coc["weapon_set_1_nodes"] = []
    p_coc["weapon_set_2_nodes"] = []
    _, rout_coc, _, err_coc = opt._worker_maa_fun_comfort_eval((0, "chase", p_coc))
    assert rout_coc is not None, f"absent_coc failed: {err_coc}"
    _, _, it_coc, _, _ = opt._replay_tier("chase", p_coc, stress=False)
    _, xml_coc = B.export_endgame_stage_with_jewels(10, rout_coc, it_coc)
    root_coc = ET.fromstring(xml_coc)
    coc_groups = [
        sk
        for sk in root_coc.findall(".//Skill")
        if any(g.attrib.get("nameSpec") == "Cast on Critical" for g in sk.findall("Gem"))
    ]
    comet_groups = [
        sk for sk in root_coc.findall(".//Skill") if any(g.attrib.get("nameSpec") == "Comet" for g in sk.findall("Gem"))
    ]
    assert len(coc_groups) == 1 and len(comet_groups) == 1 and coc_groups[0] is comet_groups[0]
    coc_gems = {g.attrib["nameSpec"]: g.attrib for g in coc_groups[0].findall("Gem")}
    assert coc_gems["Cast on Critical"]["level"] == "14" and coc_gems["Cast on Critical"]["quality"] == "0"
    assert int(coc_gems["Comet"]["level"]) >= 11 and coc_gems["Comet"]["quality"] == "20"

    p_blasp = copy.deepcopy(p_chase)
    p_blasp.pop("travel_allocs", None)
    p_blasp["spirit_preset"] = "hob_blasphemy_berserk"
    p_blasp["blasphemy_curse"] = "Vulnerability"
    p_blasp["gear_spec"] = {**p_blasp["gear_spec"], "use_ws3_greentusk": False}
    p_blasp.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
        {"use_blasphemy": True, "blasphemy_curse": "Vulnerability", "use_ws3_greentusk": False}
    )
    _, rout_bl, _, err_bl = opt._worker_maa_fun_comfort_eval((0, "chase", p_blasp))
    assert rout_bl is not None, f"blasphemy failed: {err_bl}"
    assert "Blasphemy" in rout_bl["active_spirit_gems"]
    _, _, it_bl, _, _ = opt._replay_tier("chase", p_blasp, stress=False)
    _, xml_bl = B.export_endgame_stage_with_jewels(10, rout_bl, it_bl)
    root_bl = ET.fromstring(xml_bl)
    bl_groups = [
        sk
        for sk in root_bl.findall(".//Skill")
        if any(g.attrib.get("nameSpec") == "Blasphemy" for g in sk.findall("Gem"))
    ]
    vuln_groups = [
        sk
        for sk in root_bl.findall(".//Skill")
        if any(g.attrib.get("nameSpec") == "Vulnerability" for g in sk.findall("Gem"))
    ]
    assert len(bl_groups) == 1 and len(vuln_groups) == 1 and bl_groups[0] is vuln_groups[0]

    # 3. Eviscerate `map_charge_route="none"` MUST get 0.0 Rending Dash Frenzy (even with Bait & Switch -> active=False),
    #    AND Eviscerate / Infernal Step accurately populate `core_inputs`, `map_charge_route`, and `setup_presses_per_10s`!
    p_ev_none = copy.deepcopy(p_ev_base)
    p_ev_none["gear_spec"] = {**p_ev_none["gear_spec"], "use_ws3_greentusk": False}
    p_ev_none["map_stance_mode"] = "none"
    p_ev_none["map_charge_route"] = "none"
    p_ev_none["manual_actions"]["rotation_flags"].update(
        {
            "map_stance_mode": "none",
            "map_charge_route": "none",
            "use_smark": True,
            "use_blood_rage": False,
            "use_ws3_greentusk": False,
        }
    )
    r_ev_none, *_ = opt._replay_tier("late", p_ev_none, stress=False)
    assert r_ev_none["clear_skill_detail"]["uses_rd_frenzy"] is False
    assert "rending_dash" not in r_ev_none["clear_skill_detail"]["frenzy_sources"]
    # Realistic Bait & Switch deflection exposure outside Eviscerate (< 0.25/s, strictly < 0.35 -> inactive!)
    assert 0.0 < float(r_ev_none["clear_skill_detail"]["frenzy_gen_s"]) < 0.25
    assert r_ev_none["clear_skill_detail"]["active"] is False
    assert r_ev_none["manual_actions"]["mapping"]["core_inputs"] == ["Eviscerate"]
    assert r_ev_none["manual_actions"]["mapping"]["map_charge_route"] == "none"

    assert r_ev_a["manual_actions"]["mapping"]["core_inputs"] == ["Eviscerate"]
    # Late clears on Set I and endgame Sniper's Mark is Set II only, so a requested `smark_rd` runs as `rd_kill`.
    assert r_ev_a["manual_actions"]["mapping"]["map_charge_route"] == "rd_kill"
    assert r_ev_a["manual_actions"]["rotation_flags"]["map_charge_route"] == "rd_kill"
    assert "snipers_mark" not in r_ev_a["clear_skill_detail"]["frenzy_sources"]
    assert r_ev_a["manual_actions"]["mapping"]["setup_presses_per_10s"] > 0.0
    # Replaying emitted manual_actions with map_stance_mode="none" MUST preserve Eviscerate's charge route!
    p_ev_nostance = copy.deepcopy(p_ev_base)
    p_ev_nostance["map_stance_mode"] = "none"
    p_ev_nostance["manual_actions"]["rotation_flags"]["map_stance_mode"] = "none"
    r_ev_ns, *_ = opt._replay_tier("late", p_ev_nostance, stress=False)
    assert r_ev_ns["manual_actions"]["mapping"]["map_charge_route"] == "rd_kill"
    assert r_ev_ns["manual_actions"]["rotation_flags"]["map_charge_route"] == "rd_kill"
    p_ev_ns_rt = copy.deepcopy(p_ev_nostance)
    p_ev_ns_rt.pop("map_charge_route", None)
    p_ev_ns_rt["manual_actions"] = copy.deepcopy(r_ev_ns["manual_actions"])
    r_ev_ns_rt, *_ = opt._replay_tier("late", p_ev_ns_rt, stress=False)
    assert r_ev_ns_rt["clear_skill_detail"]["active"] is True
    assert r_is0["manual_actions"]["mapping"]["core_inputs"] == ["Infernal Step"]

    # 4. maa_search._dim_dict tracks all new search dimensions!
    ctx = ms._init_context(None)
    d_base = ms._dim_dict(ctx, p_late)
    for mut in (
        lambda r: r.update({"warband_choice": "redblade"}),
        lambda r: r.update({"use_blasphemy": True, "blasphemy_curse": "Vulnerability"}),
        lambda r: r.update({"use_coc_comet": True}),
        lambda r: r.update({"vaal_fire_leech": True}),
        lambda r: r.update(
            {"map_charge_route": "combat_frenzy" if r.get("map_charge_route") == "rd_kill" else "rd_kill"}
        ),
        lambda r: r.setdefault("gear_spec", {}).update({"boots_mode": "trampletoe"}),
        lambda r: r.setdefault("gear_spec", {}).update({"amulet_mode": "choir_of_the_storm"}),
    ):
        r_m = copy.deepcopy(p_late)
        mut(r_m)
        assert ms._dim_dict(ctx, r_m) != d_base


def test_uhtred_constellation_blink_50pct_less_cdr_penalty(saved_maa_results: dict) -> None:
    """GGPK Skills/other.lua:19802-19805: Uhtred's Constellation applies base_cooldown_speed_+%_final = -50 (x0.50 CDR)."""
    p_base = opt._make_fc_variant_payload(
        saved_maa_results["chase"],
        asc_preset_override="malice_pinpoint_karui_bs",
        sp_pre="blink_hob_berserk_vit2",
        gs_override={"amulet_mode": "rare_melee_spirit_attr", "special_variants": ()},
        anoint_override="",
        drop_travel=True,
    )
    p_base.setdefault("manual_actions", {}).setdefault("rotation_flags", {})["use_blink"] = True

    p_fast = copy.deepcopy(p_base)
    p_fast["searched_supports"] = {**p_fast["searched_supports"], "Blink": ["Cooldown Recovery II"]}
    r_fast, *_ = opt._replay_tier("chase", p_fast, stress=False)

    p_uhtred = copy.deepcopy(p_base)
    p_uhtred["searched_supports"] = {
        **p_uhtred["searched_supports"],
        "Blink": ["Uhtred's Constellation", "Cooldown Recovery II"],
    }
    r_uhtred, *_ = opt._replay_tier("chase", p_uhtred, stress=False)

    cd_fast = float(r_fast["optional_skills"]["Blink"]["cooldown_s"])
    cd_uhtred = float(r_uhtred["optional_skills"]["Blink"]["cooldown_s"])
    assert 2.4 <= cd_fast <= 2.85
    assert cd_uhtred == pytest.approx(2.0 * cd_fast, rel=0.01)
    assert r_fast["optional_skills"]["Blink"]["stored_uses"] == 1
    assert r_uhtred["optional_skills"]["Blink"]["stored_uses"] == 3


def test_slumborn_formative_years_exports_52303_and_zh_tw_prose(saved_maa_results: dict) -> None:
    """GGPK TreeData/1_0/tree.lua:81861-81874: formative_years='slumborn' MUST export effectId=52303 + 沙丘之沙."""
    import xml.etree.ElementTree as ET

    from sebbuild_poe2.core import paths as P
    from sebbuild_poe2.maa_sword import builder as B

    p_slum = copy.deepcopy(saved_maa_results["late"])
    p_slum["formative_years"] = "slumborn"
    r_slum, _, items_slum, _, _ = opt._replay_tier("late", p_slum, stress=False)
    r_slum["formative_years"] = "slumborn"
    assert "52303" in str(r_slum["asc_choices"]["Formative Years (30726)"])

    doc_slum, xml_slum = B.export_endgame_stage_with_jewels(9, r_slum, items_slum)
    root = ET.fromstring(xml_slum)
    spec = root.find(".//Tree/Spec")
    assert spec is not None
    assert "{30726,52303}" in spec.attrib.get("masteryEffects", "")
    assert "{30726,49529}" not in spec.attrib.get("masteryEffects", "")
    vo_30726 = [
        vo.attrib.get("effectId") for vo in spec.findall(".//VariantOverride") if vo.attrib.get("nodeId") == "30726"
    ]
    assert vo_30726 == ["52303"]

    id_30726 = B.RAW_NODES["30726"]["id"]
    p_entry = next(p for p in doc_slum["passives"] if p["id"] == id_30726)
    assert "沙丘之沙" in p_entry.get("additional_text", "")
    assert "競技場之血" not in p_entry.get("additional_text", "")

    # Also verify shipped XML & .build files match each tier's saved `formative_years` 1-to-1!
    shipped_xml = ET.fromstring((P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml").read_text(encoding="utf-8"))
    shipped_specs = shipped_xml.findall(".//Tree/Spec")
    for idx, tier_k, fname in (
        (8, "late", "Master_at_Arms_Sword_Late_Endgame.build"),
        (9, "chase", "Master_at_Arms_Sword_Chase.build"),
    ):
        fy = str(saved_maa_results[tier_k].get("formative_years") or "pit_fighter").strip().lower()
        expected_eff = {"blackguard": "19496", "pit_fighter": "49529", "slumborn": "52303"}[fy]
        sp_el = shipped_specs[idx]
        assert f"{{30726,{expected_eff}}}" in sp_el.attrib.get("masteryEffects", "")
        vos = [
            vo.attrib.get("effectId")
            for vo in sp_el.findall(".//VariantOverride")
            if vo.attrib.get("nodeId") == "30726"
        ]
        assert vos == [expected_eff]
        build_doc = json.loads((P.MAA_STAGES_DIR / fname).read_text(encoding="utf-8"))
        b_entry = next(p for p in build_doc["passives"] if p["id"] == id_30726)
        if fy == "slumborn":
            assert "沙丘之沙" in b_entry.get("additional_text", "")
            assert "競技場之血" not in b_entry.get("additional_text", "")


def test_damage_optimum_ref_includes_pure_clear_cc2_rf2_and_winners_pass_75pct(saved_maa_results: dict) -> None:
    """DamageOptimumRef.opt_clear MUST include pure-Clear Close Combat II + Rageforged II and saved winners >= 75%."""
    for tier_k in ("late", "chase"):
        saved = saved_maa_results[tier_k]
        se = saved["search_evidence"]
        ref = se["damage_optimum_ref"]
        bd = se["fun_comfort_breakdown"]

        p_pure = copy.deepcopy(saved)
        p_pure.pop("search_evidence", None)
        p_pure["searched_supports"] = {
            **p_pure["searched_supports"],
            "Cyclone": ["Close Combat II", "Rageforged II", "Momentum", "Burgeon II", "Rage III"],
        }
        _, r_pure, led_pure, err = opt._worker_maa_fun_comfort_eval((0, tier_k, p_pure))
        assert r_pure is not None and err == "", f"{tier_k} pure-clear probe failed: {err}"
        if opt._is_maa_fc_hard_ok(tier_k, r_pure, led_pure, use_search_margin=False):
            pure_clr = float(r_pure["clearing"]["clear_dps"])
            assert float(ref["opt_clear"]) >= pure_clr * 0.99, (
                f"{tier_k} DamageOptimumRef.opt_clear ({ref['opt_clear']}) under-searched pure-clear CC2+RF2 ({pure_clr})!"
            )
            assert float(saved["clearing"]["clear_dps"]) >= 0.75 * pure_clr, (
                f"{tier_k} saved clear_dps ({saved['clearing']['clear_dps']}) < 75% of legal pure-clear CC2+RF2 ({pure_clr})!"
            )

        assert float(bd["std_ratio"]) >= 0.75
        assert float(bd["exp_ratio"]) >= 0.75
        assert float(bd["clear_ratio"]) >= 0.75
        assert int(bd["criteria_met_count"]) >= 5


def test_sevira_devotion_25pct_current_life_drain_and_stress_replay(saved_maa_results: dict) -> None:
    """GGPK Skills/sup_str.lua:10644-10674: Sevira's Devotion consumes 25% of current Life every 4s."""
    p_base = copy.deepcopy(saved_maa_results["chase"])
    p_no_sev = copy.deepcopy(p_base)
    p_no_sev["clear_skill_mode"] = "cyclone"
    p_no_sev.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
        {"map_stance_mode": "blood", "map_charge_route": "rd_kill"}
    )
    p_no_sev["searched_supports"] = {
        **p_no_sev["searched_supports"],
        "Cyclone": ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Mobility"],
    }
    p_sev = copy.deepcopy(p_no_sev)
    p_sev["searched_supports"] = {
        **p_sev["searched_supports"],
        "Cyclone": ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Sevira's Devotion"],
    }

    r_no, *_ = opt._replay_tier("chase", p_no_sev, stress=True)
    r_sev, *_ = opt._replay_tier("chase", p_sev, stress=True)

    sd_no = r_no["offense"]["sustain_detail"]
    sd_sev = r_sev["offense"]["sustain_detail"]
    assert float(sd_no["sevira_life_drain_s"]) == 0.0
    assert float(sd_sev["sevira_life_drain_s"]) > 100.0
    assert float(sd_sev["clear_cost_s"]) > float(sd_no["clear_cost_s"]) + 100.0
    assert float(sd_sev["realized_cost_s"]) > float(sd_no["realized_cost_s"]) + 50.0
    assert float(sd_sev["min_life_pct_exact"]) < float(sd_no["min_life_pct_exact"]) - 1.0

    # Secondary attack hits (Bloodied Blade, Sand Scour, Rending Dash) MUST NOT bypass Sevira's 25% Life cost!
    for sec_sk in ("Bloodied Blade", "Rending Dash"):
        p_sec = copy.deepcopy(p_no_sev)
        if sec_sk == "Bloodied Blade":
            p_sec.setdefault("manual_actions", {}).setdefault("rotation_flags", {})["use_bloodied_blade"] = True
        cur_sec = list(p_sec["searched_supports"].get(sec_sk) or ["Rapid Attacks II", "Efficiency II"])
        p_sec["searched_supports"] = {
            **p_sec["searched_supports"],
            sec_sk: [*cur_sec[: max(0, len(cur_sec) - 1)], "Sevira's Devotion"],
        }
        r_sec, *_ = opt._replay_tier("chase", p_sec, stress=True)
        sd_sec = r_sec["offense"]["sustain_detail"]
        assert float(sd_sec["sevira_life_drain_s"]) > 100.0, f"{sec_sk} bypassed sevira_life_drain_s!"
        assert float(sd_sec["clear_cost_s"]) > float(sd_no["clear_cost_s"]) + 100.0, f"{sec_sk} bypassed clear_cost_s!"
    st_no_snap = r_no["defenses"]["stress_diagnostics"]["active_combat_ledger_replay"]["dt_1.0s"][
        "hit_snapshots_t_pre_post"
    ][0]
    st_sev_snap = r_sev["defenses"]["stress_diagnostics"]["active_combat_ledger_replay"]["dt_1.0s"][
        "hit_snapshots_t_pre_post"
    ][0]
    # Sevira's 25% current-Life drain strictly lowers the pre-hit & post-first-hit trough Life!
    assert float(st_sev_snap[1]) < float(st_no_snap[1]) - 50.0
    assert float(st_sev_snap[2]) < float(st_no_snap[2]) - 50.0


def test_uruks_smelting_dynamic_armour_break_ramp_and_exclusions(saved_maa_results: dict) -> None:
    """Priority-1 `Uruk's Smelting` (`Uruks_Smelting.txt`, `sup_str.lua:8418-8454`, `Keywords.txt:1759-1771`):
    - 0 Armour Break source -> 0 Full Armour Breaks, 0 permanent Phys damage taken stacks, 0 fake DPS!
    - Real Armour Break (`armour_break_phys_pct > 0`) respects 15s Fully Broken Armour duration (`Data/Misc.lua:199`)
      and ramps dynamically (`0% -> 5% -> 10% -> 15% -> 20%`, never instant +20%).
    - `Exploit Weakness` consumes Fully Broken Armour for 40% more damage and unlocks faster Uruk re-breaks.
    - Enforces `"Armour Demolisher"` category conflict (`Armour Demolisher I/II`) and `Limit: 1` Lineage.
    """
    r_late = saved_maa_results["late"]
    maa_v6 = next(b for b in eng.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    bp0 = B._build_endgame_blueprint_from_raw(
        r_late, maa_v6=maa_v6, is_v7=True, eff_karui=r_late.get("karui_lesson", "kaom")
    )
    items0 = B._rebuild_tier_items_from_raw("late", r_late)
    jw0, disc0 = B._deserialize_stage_jewels(r_late)
    an0 = B._saved_stage_anoint(r_late, jw0)

    def _sim(bp_try: eng.V3Blueprint) -> dict:
        return eng.simulate_v3_build_tier(
            bp_try,
            "late",
            fixed_alloc_nodes=r_late["alloc_nodes"],
            travel_allocs_override=r_late.get("travel_allocs"),
            ws2_nodes_override=r_late.get("weapon_set_2_nodes"),
            ws1_nodes_override=r_late.get("weapon_set_1_nodes"),
            items_override=items0,
            jewel_loadout=jw0,
            disconnected_nodes=disc0,
            amulet_anoint=an0,
            enforce_price_cap=False,
        )

    base = _sim(bp0)
    cyc_u = (*bp0.cyc_supports[:4], "Uruk's Smelting")

    # 1. Zero Armour Break source -> 0 stacks, 0% permanent Phys taken, 0 DPS gain
    r_u0 = _sim(dataclasses.replace(bp0, cyc_supports=cyc_u, armour_break_phys_pct=0.0))
    u0 = r_u0["offense"]["std"]["uruk_smelting"]
    assert u0["any_uruk_socketed"] is True
    assert u0["dynamic_ab_active"] is False
    assert u0["uruk_stacks_at_ttk"] == 0
    assert u0["avg_uruk_phys_taken_pct_to_ttk"] == 0.0
    assert u0["full_breaks_to_ttk"] == 0
    assert r_u0["offense"]["std"]["eff_dps_32m"] <= base["offense"]["std"]["eff_dps_32m"]

    # 1b. Partial Armour Break BEFORE reaching Fully Broken Armour (`Keywords.txt:1755-1764, 1793-1799`):
    # Tiny Armour Break (`0.005%` of Phys -> < 5k Armour broken over 32M HP, never reaching 8,063 FBA!)
    # still reduces remaining enemy Armour continuously and strictly raises Physical hit DPS!
    r_partial = _sim(dataclasses.replace(bp0, armour_break_phys_pct=0.005))
    u_part = r_partial["offense"]["std"]["uruk_smelting"]
    assert u_part["dynamic_ab_active"] is True
    assert u_part["full_breaks_to_ttk"] == 0
    assert u_part["fba_uptime_to_ttk"] == 0.0
    assert 0.0 < u_part["avg_remaining_armour_to_ttk"] < 8063.0
    assert r_partial["offense"]["std"]["steady_state_dps"] > base["offense"]["std"]["steady_state_dps"]

    # 2. Real Armour Break WITHOUT Exploit Weakness -> respects 15s base Fully Broken Armour lock
    # (scaled by passive `armour_break_dur_inc`, e.g. `35739 Crushing Judgement` +25% -> 18.75s; never instant +20%!)
    r_u10 = _sim(dataclasses.replace(bp0, cyc_supports=cyc_u, armour_break_phys_pct=10.0))
    u10 = r_u10["offense"]["std"]["uruk_smelting"]
    st_u10, _ = eng.parse_v3_passive_stats(
        sorted(set(r_late["alloc_nodes"]) | set(r_late.get("weapon_set_2_nodes") or ()), key=int), eng.RAW_NODES
    )
    exp_fba_dur = 15.0 * (1.0 + float(st_u10.get("armour_break_dur_inc", 0.0)) / 100.0)
    assert u10["dynamic_ab_active"] is True
    assert u10["fba_duration_s"] == pytest.approx(exp_fba_dur, abs=0.05)
    assert 1 <= u10["uruk_stacks_at_ttk"] <= 2
    assert 0.0 < u10["avg_uruk_phys_taken_pct_to_ttk"] < 10.0
    assert u10["exploit_weakness_consumes"] == 0
    assert r_u10["offense"]["std"]["eff_dps_32m"] > r_u0["offense"]["std"]["eff_dps_32m"]

    # 3. Real Armour Break WITH Exploit Weakness on Worldcutter -> consumes FBA, ramps Uruk faster up to 4 stacks!
    wc_ew = (*bp0.wc_supports[:4], "Exploit Weakness")
    r_u10_ew = _sim(dataclasses.replace(bp0, cyc_supports=cyc_u, wc_supports=wc_ew, armour_break_phys_pct=10.0))
    u10_ew = r_u10_ew["offense"]["std"]["uruk_smelting"]
    assert u10_ew["exploit_weakness_consumes"] > 0
    assert u10_ew["uruk_stacks_at_ttk"] > u10["uruk_stacks_at_ttk"]
    assert u10_ew["uruk_stacks_final"] == 4
    assert u10["avg_uruk_phys_taken_pct_to_ttk"] < u10_ew["avg_uruk_phys_taken_pct_to_ttk"] < 20.0

    # 4. "Armour Demolisher" family/category exclusion with Armour Demolisher I/II on the same skill
    from sebbuild_poe2.core import support_families as SF

    assert SF.SUPPORT_GEM_FAMILIES["uruk's smelting"] == ("ArmourDemolisher",)
    assert SF.SUPPORT_GEM_FAMILIES["armour demolisher i"] == ("ArmourDemolisher",)
    assert SF.SUPPORT_GEM_FAMILIES["armour demolisher ii"] == ("ArmourDemolisher",)
    assert GM.get_gem_meta("Uruk's Smelting").categories == ("Armour Demolisher",)
    assert GM.get_gem_meta("Uruk's Smelting").is_lineage is True

    # 5. Limit: 1 Lineage enforcement across skills
    errs = GM.validate_skill_bar_legality(
        [("Cyclone", ["Momentum", "Uruk's Smelting"]), ("Worldcutter", ["Burgeon II", "Uruk's Smelting"])],
        char_lv=95,
        max_lineage_count=1,
    )
    assert any("lineage" in e.lower() or "uruk" in e.lower() for e in errs), f"Expected Limit:1 error, got {errs}"


def test_zerphis_infamy_glory_cadence_other_life_and_pricing(saved_maa_results: dict) -> None:
    """Priority-1 `Zerphi's Infamy` (`sup_str.lua:8916-8959`, live `poe2db.tw/us/Zerphis_Infamy`):
    - 0 other-skill Life spend (non-BM) -> cannot fire (0 WC casts, 0 WC DPS).
    - Worldcutter's own Life cost (via Atalui's Bloodletting without BM) NEVER builds its own Glory -> 0 casts.
    - Blood Magic with <1,000 other-skill Life per base cycle adds exact `extra_glory_wait_s` and sustain cost.
    - Grants +50% more Damage & +50% increased AoE (raising `wc_aoe_radius_mult`).
    - Honestly gates Eviscerate clear, Infernal Cry, Cyclone clear, and Sandblast (`100 + 50 = 150` Glory req).
    - Enforces `Limit: 1` Lineage and non-zero verified pricing on Late (never `0.0D`!).
    """
    r_late = saved_maa_results["late"]
    r_chase = saved_maa_results["chase"]
    maa_v6 = next(b for b in eng.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    bp_late = B._build_endgame_blueprint_from_raw(
        r_late, maa_v6=maa_v6, is_v7=True, eff_karui=r_late.get("karui_lesson", "kaom")
    )
    items_late = B._rebuild_tier_items_from_raw("late", r_late)
    jw_late, disc_late = B._deserialize_stage_jewels(r_late)
    an_late = B._saved_stage_anoint(r_late, jw_late)

    def _sim_late(bp_try: eng.V3Blueprint, *, nodes=None, items=None) -> dict:
        return eng.simulate_v3_build_tier(
            bp_try,
            "late",
            fixed_alloc_nodes=nodes if nodes is not None else r_late["alloc_nodes"],
            travel_allocs_override=None,
            ws2_nodes_override=r_late.get("weapon_set_2_nodes"),
            ws1_nodes_override=r_late.get("weapon_set_1_nodes"),
            items_override=items if items is not None else items_late,
            jewel_loadout=jw_late,
            disconnected_nodes=disc_late,
            amulet_anoint=an_late,
            enforce_price_cap=False,
        )

    base_late = _sim_late(dataclasses.replace(bp_late, wc_supports=(*bp_late.wc_supports[:4],)))
    wc_z = (*bp_late.wc_supports[:4], "Zerphi's Infamy")

    # 1. 0 other-skill Life spend (strip Blood Magic from helm & tree while keeping resistances intact) -> WC CANNOT fire!
    items_nobm = [
        dataclasses.replace(it, computed_global={k: v for k, v in it.computed_global.items() if k != "blood_magic"})
        for it in items_late
    ]
    nodes_nobm = [n for n in r_late["alloc_nodes"] if str(n) != "51749"]
    r_nobm = _sim_late(dataclasses.replace(bp_late, wc_supports=wc_z), nodes=nodes_nobm, items=items_nobm)
    z_nobm = r_nobm["offense"]["std"]["zerphi_infamy"]
    assert z_nobm["wc_zerphi_casts"] == 0
    assert z_nobm["wc_zerphi_blocked_cycles"] == 48
    assert r_nobm["offense"]["std"]["wc_dps"] == 0

    # 2. Worldcutter's OWN Life cost (Atalui's Bloodletting without BM) excluded from its own Glory -> STILL 0 casts!
    wc_z_at = ("Combo Finisher II", "Burgeon II", "Close Combat II", "Atalui's Bloodletting", "Zerphi's Infamy")
    r_own_life = _sim_late(dataclasses.replace(bp_late, wc_supports=wc_z_at), nodes=nodes_nobm, items=items_nobm)
    assert r_own_life["offense"]["std"]["zerphi_infamy"]["wc_zerphi_casts"] == 0
    assert r_own_life["offense"]["std"]["wc_dps"] == 0

    # 3. Late Blood Magic (<1,000 other-skill Life in base weave) -> positive opener & cycle Glory wait + bigger AoE
    # AND exact time-integrated Cyclone channeling Life spend (`sum(cyc_life) == channel_s * cyc_life_s`,
    # strictly invariant to weapon APS / Attack Speed / 3.30) AND 1.20s Sandstorm wind-wall Glory lockout!
    r_bm_z = _sim_late(dataclasses.replace(bp_late, wc_supports=wc_z))
    z_bm = r_bm_z["offense"]["std"]["zerphi_infamy"]
    assert 46 <= z_bm["wc_zerphi_casts"] <= 48
    assert z_bm["wc_zerphi_opener_extra_wait_s"] > 0.5
    assert z_bm["wc_zerphi_mean_extra_wait_s"] > 0.5
    assert z_bm["wc_zerphi_mean_other_life_per_cycle"] >= 1000.0
    assert z_bm["wc_linger_lockout_s"] == pytest.approx(1.20, abs=1e-6)
    assert z_bm["wc_zerphi_lockout_blocked_life"] > 4000.0
    assert z_bm["cyc_zerphi_life_tot"] == pytest.approx(z_bm["cyc_zerphi_chan_s_tot"] * z_bm["cyc_life_s"], rel=1e-5)
    assert z_bm["cyc_sustain_cost_tot"] == pytest.approx(z_bm["cyc_zerphi_life_tot"], abs=1e-3)
    assert r_bm_z["bossing"]["wc_aoe_radius_mult"] > base_late["bossing"]["wc_aoe_radius_mult"] + 0.10
    assert (
        r_bm_z["offense"]["std"]["worldcutter_release"]["first_expected_damage"]
        > base_late["offense"]["std"]["worldcutter_release"]["first_expected_damage"]
    )

    # 3b. Time-integrated Cyclone Life spend (BOTH Glory & Sustain ledger!) MUST stay invariant to weapon APS!
    items_fast_aps = [
        dataclasses.replace(
            it,
            computed_global={**it.computed_global, "inc_as": float(it.computed_global.get("inc_as", 0.0)) + 40.0},
        )
        if it.slot == "Weapon 1"
        else it
        for it in items_late
    ]
    r_bm_z_fast = _sim_late(dataclasses.replace(bp_late, wc_supports=wc_z), items=items_fast_aps)
    z_fast = r_bm_z_fast["offense"]["std"]["zerphi_infamy"]
    assert z_fast["cyc_life_s"] == pytest.approx(z_bm["cyc_life_s"], rel=1e-6)
    assert z_fast["cyc_zerphi_life_tot"] == pytest.approx(
        z_fast["cyc_zerphi_chan_s_tot"] * z_fast["cyc_life_s"], rel=1e-5
    )
    assert z_fast["cyc_sustain_cost_tot"] == pytest.approx(z_fast["cyc_zerphi_life_tot"], abs=1e-3)

    # 3c. Disabling Sand Scour removes Worldcutter's 1.20s Sandstorm wind wall -> wc_linger_lockout_s == 0.0 & 0 blocked
    r_bm_z_noss = _sim_late(dataclasses.replace(bp_late, wc_supports=wc_z, use_sand_scour=False))
    z_noss = r_bm_z_noss["offense"]["std"]["zerphi_infamy"]
    assert z_noss["wc_linger_lockout_s"] == 0.0
    assert z_noss["wc_zerphi_lockout_blocked_life"] == 0.0

    # 3c-ii. Blood-stance Worldcutter (`stance_mode="blood_wc_sand_cyc"`) creates 8.0s Blood Ground (`Worldcutter.txt:70`)
    # -> MUST activate the 8.0s active-instance Glory lockout (`Keywords.txt:4444`) and block Glory during [t_rel, t_rel+8.0]!
    r_bm_z_blood = _sim_late(dataclasses.replace(bp_late, wc_supports=wc_z, stance_mode="blood_wc_sand_cyc"))
    z_blood = r_bm_z_blood["offense"]["std"]["zerphi_infamy"]
    assert z_blood["wc_linger_lockout_s"] == pytest.approx(8.0, abs=1e-6)
    assert z_blood["wc_zerphi_lockout_blocked_life"] > z_bm["wc_zerphi_lockout_blocked_life"]
    assert z_blood["wc_zerphi_mean_extra_wait_s"] > z_bm["wc_zerphi_mean_extra_wait_s"] + 5.0

    # 3d. Cyclone + Zerphi's Infamy: self-channel lockout (`Keywords.txt:4444`) blocks Cyclone from gaining Glory
    # while channeling AND fails Cyclone clear sustain / cuts boss weaves when Cyclone cannot earn 50 Glory!
    cyc_z = (*bp_late.cyc_supports[:4], "Zerphi's Infamy")
    r_cyc_z = _sim_late(dataclasses.replace(bp_late, cyc_supports=cyc_z))
    assert r_cyc_z["offense"]["std"]["zerphi_infamy"]["cyc_zerphi_blocked_cycles"] >= 1

    # 4. Eviscerate clear + Zerphi's Infamy: extended cycle_s waiting on 1,000 other-skill Life -> brutal clear drop
    ev_z = ("Heavy Swing", "Close Combat II", "Brutality II", "Perpetual Charge", "Zerphi's Infamy")
    r_ev_z = _sim_late(dataclasses.replace(bp_late, eviscerate_supports=ev_z))
    assert r_ev_z["clear_skill_detail"]["cycle_s"] > base_late["clear_skill_detail"]["cycle_s"] * 2.0
    assert r_ev_z["clearing"]["pack_clear_dps"] < base_late["clearing"]["pack_clear_dps"] * 0.60

    # 5. Infernal Cry + Zerphi's Infamy: 0% bonus to exerted attacks + Glory gate lowers boss DPS
    base_late_ic = _sim_late(dataclasses.replace(bp_late, use_icry=True))
    ic_z = ("Cooldown Recovery II", "Tireless", "Zerphi's Infamy")
    r_ic_z = _sim_late(dataclasses.replace(bp_late, use_icry=True, icry_supports=ic_z))
    assert r_ic_z["offense"]["std"]["zerphi_infamy"]["icry_zerphi_blocked_cycles"] >= 1
    assert r_ic_z["offense"]["std"]["emp_diag"]["wc_emp_avg"] < base_late_ic["offense"]["std"]["emp_diag"]["wc_emp_avg"]

    # 6. Sandblast + Zerphi's Infamy: stacks +50 Glory onto Sandblast's 100 -> 150 Glory req
    sb_z = ("Close Combat II", "Hourglass", "Rageforged II", "Zerphi's Infamy")
    r_sb_z = _sim_late(dataclasses.replace(bp_late, sb_supports=sb_z))
    assert r_sb_z["offense"]["std"]["zerphi_infamy"]["sb_glory_req"] == 150.0

    # 7. Limit: 1 Lineage enforcement across skills
    errs = GM.validate_skill_bar_legality(
        [("Worldcutter", ["Burgeon II", "Zerphi's Infamy"]), ("Sandblast", ["Hourglass", "Zerphi's Infamy"])],
        char_lv=95,
        max_lineage_count=1,
    )
    assert any("lineage" in e.lower() or "zerphi" in e.lower() for e in errs), f"Expected Limit:1 error, got {errs}"

    # 8. Pricing honesty: verified snapshot prices > 0.0D for both Uruk's Smelting and Zerphi's Infamy (never 0.0D!)
    lin_prices = (opt._load_maa_economy_snapshot().get("categories") or {}).get("LineageSupportGems") or {}
    assert float(lin_prices["Uruk's Smelting"]["price_div"]) > 0.0
    assert float(lin_prices["Zerphi's Infamy"]["price_div"]) > 5.0
    assert r_chase["offense"]["std"]["eff_dps_32m"] > 0
