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


def _replay(tier: str, payload: dict, *, extra_attrs: dict[str, float] | None = None, **overrides):
    row = copy.deepcopy(payload)
    row.update(overrides)
    anoint = str(row.get("anoint_name") or "")
    items = B._rebuild_tier_items_from_raw(tier, row, anoint_name=anoint)
    if extra_attrs:
        items = [
            dataclasses.replace(
                it,
                computed_global={
                    **it.computed_global,
                    **{k: it.computed_global.get(k, 0.0) + v for k, v in extra_attrs.items()},
                },
            )
            if it.slot == "Ring1"
            else it
            for it in items
        ]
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
    attr_pad = {"dex": 40.0, "int": 40.0}
    r_plain, _, _, _, _ = _replay(
        "late", p_late, spirit_preset="berserk_vit2", heralds=[], travel_allocs=None, extra_attrs=attr_pad
    )
    r_hot, _, _, _, _ = _replay(
        "late",
        p_late,
        spirit_preset="hot_berserk_vit2",
        heralds=["Herald of Thunder"],
        travel_allocs=None,
        extra_attrs=attr_pad,
    )
    assert r_hot["flashy_score"] > r_plain["flashy_score"]
    assert r_plain["flashy_score"] != 9.2

    # Blink Lv8+ (60 Spirit, requires Int >= 48) activates cleanly when Spirit and Int suffice
    r_blink, _, _, _, _ = _replay(
        "late", p_late, spirit_preset="blink_berserk", heralds=[], travel_allocs=None, extra_attrs=attr_pad
    )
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
        "late",
        row_opt,
        spirit_preset="hot_berserk_vit2",
        heralds=["Herald of Thunder"],
        travel_allocs=None,
        extra_attrs=attr_pad,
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
        "late",
        row_nocf,
        spirit_preset="hot_berserk_vit2",
        heralds=["Herald of Thunder"],
        travel_allocs=None,
        extra_attrs=attr_pad,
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
