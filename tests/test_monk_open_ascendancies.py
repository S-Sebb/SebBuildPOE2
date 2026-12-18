"""Focused regression tests for Monk open ascendancies, Coward's Legacy + Execute III,
Jagged Edge, Rune of Renown, 8s-flask passives, and soft flashiness ranking.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from unittest import mock

import pytest

from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.invoker import budget, builder, items, sim
from sebbuild_poe2.invoker import optimizer as opt
from sebbuild_poe2.invoker import sim_base as v10
from sebbuild_poe2.search import invoker_search

RESULTS_PATH = Path(__file__).resolve().parents[1] / "data" / "results" / "invoker_results.json"


def _load_saved_tier(tier: str = "late") -> dict:
    doc = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    return copy.deepcopy(doc["v8_2_nested"][tier])


def _chayula_base_rec(tier: str = "late", *, dominion: bool = True, despair: bool = True) -> dict:
    rec = _load_saved_tier(tier)
    rec["ascendancy"] = "acolyte_of_chayula"
    rec["asc_overrides"] = {
        "chayula_waking_dream": True,
        "chayula_lucid_dreaming": True,
        "chayula_gift": True,
        "chayula_archon": True,
    }
    rec.pop("asc_nodes", None)
    rec["amulet_mode"] = "solar"
    rec["use_solar_amulet"] = True
    rec["herald_mode"] = "none"
    rec["use_wind_dancer"] = False
    rec["extra_spirit_buff"] = "none"
    rec["use_cloak"] = False
    rec["use_despair"] = despair
    if dominion:
        rec["amulet_anoint"] = "Dominion"
    return rec


def _martial_base_rec(tier: str = "late", *, preset: str = "fists_triple_extra_onslaught_crit") -> dict:
    rec = _load_saved_tier(tier)
    rec["ascendancy"] = "martial_artist"
    rec["asc_overrides"] = {
        "martial_stonefist": True,
        "martial_runic_meridians": True,
        "martial_hollow_focus": True,
        "martial_hollow_resonance": True,
    }
    rec.pop("asc_nodes", None)
    rec["fists_preset"] = preset
    rec["amulet_mode"] = "solar"
    rec["use_solar_amulet"] = True
    rec["herald_mode"] = "none"
    rec["use_wind_dancer"] = False
    rec["extra_spirit_buff"] = "none"
    rec["use_cloak"] = False
    rec["clarity_tier"] = 0
    rec["precision_tier"] = 0
    rec["use_her_decl"] = False
    return rec


def test_unbound_avatar_unlocked_and_chase_asc_opts_non_empty() -> None:
    assert opt.REQUIRE_EE_NO_UNBOUND is False
    all_opts = opt.get_monk_ascendancies(include_all_monk=True)
    assert len(all_opts) == 83  # 31 Invoker + 34 Chayula + 18 Martial Artist
    inv_opts = opt.get_monk_ascendancies(include_all_monk=False)
    assert any("64031" in a["asc_nodes"] for a in inv_opts)
    assert any("52448" not in a["asc_nodes"] for a in inv_opts)

    unb_rec = {
        "ascendancy": "invoker",
        "asc_nodes": ["9994", "17268", "7621", "55611", "64031", "44357", "63713", "23415", "8143"],
    }
    assert opt.passes_endgame_ascendancy_policy(unb_rec) is True

    # Toggling REQUIRE_EE_NO_UNBOUND=True still enforces the legacy policy.
    with mock.patch.object(opt, "REQUIRE_EE_NO_UNBOUND", True):
        assert opt.passes_endgame_ascendancy_policy(unb_rec) is False
        assert opt.get_monk_ascendancies() == opt.EE_NO_UNBOUND_ASCENDANCIES

    # Actually evaluate Unbound Avatar on saved Chase Invoker (replacing EE).
    base = _load_saved_tier("chase")
    unb = copy.deepcopy(base)
    unb["asc_overrides"] = {
        "use_blizzard": False,
        "use_thunder": True,
        "use_unbound": True,
        "use_sunder": True,
        "use_ee": False,
        "use_grace": True,
        "use_protect": False,
        "use_meditate": False,
    }
    unb.pop("asc_nodes", None)
    r_base = opt._eval_endgame_record_on_tmap(
        base, "chase", base.get("travel_map"), detailed=True, skip_diagnostics=True
    )
    r_unb = opt._eval_endgame_record_on_tmap(unb, "chase", base.get("travel_map"), detailed=True, skip_diagnostics=True)
    assert r_base is not None and r_unb is not None
    assert "64031" in r_unb["asc_nodes"]
    assert r_unb["offense"]["sustained_boss_dps"] > r_base["offense"]["sustained_boss_dps"]


def test_non_herald_build_not_hard_rejected_and_soft_flashiness_bounded() -> None:
    rec = _load_saved_tier("late")
    rec["herald_mode"] = "none"
    r_no_her = opt._eval_endgame_record_on_tmap(
        rec, "late", rec.get("travel_map"), detailed=True, skip_diagnostics=True
    )
    assert r_no_her is not None
    assert opt.passes_flashy_herald_gate(r_no_her) is False
    assert opt.passes_hard_acceptance(r_no_her, "late") is True
    assert opt.passes_endgame_acceptance(r_no_her, "late") is True

    # Soft flashiness bonus is strictly bounded <= 1.5% score (and <= 10 pts).
    r_flashy = copy.deepcopy(r_no_her)
    r_flashy["herald_mode"] = "ice"
    r_flashy["flashiness_sources"] = [
        "herald_ice",
        "elemental_expression",
        "unbound_avatar",
        "archon_of_chayula",
        "hollow_focus",
    ]
    bonus = opt.compute_flashiness_bonus(r_flashy)
    assert 0.0 < bonus <= min(10.0, r_flashy["score"] * 0.015 + 1e-6)

    # A meaningfully stronger non-Herald build MUST outrank a weaker flashy build.
    r_strong_plain = copy.deepcopy(r_no_her)
    r_strong_plain["score"] = r_flashy["score"] + 25.0
    rk_plain = opt._endgame_rank_key(r_strong_plain, "late")
    rk_flashy = opt._endgame_rank_key(r_flashy, "late")
    assert len(rk_plain) == 3 and len(rk_flashy) == 3
    assert rk_plain > rk_flashy


def test_eight_second_flask_passives_gate_on_lavianga() -> None:
    assert v10.parse_node_stats(v10.RAW_NODES["38895"], "38895")["inc_ele_atk_used_flask_8s"] == 50.0
    assert v10.parse_node_stats(v10.RAW_NODES["7163"], "7163")["as_used_flask_8s"] == 10.0
    p_imb = v10.parse_node_stats(v10.RAW_NODES["50912"], "50912")
    assert p_imb["as_used_flask_8s"] == 6.0
    assert p_imb["inc_dmg_recent_life_flask"] == 25.0  # Life Flask line stays separate
    p_ff = v10.parse_node_stats(v10.RAW_NODES["29875"], "29875")
    assert p_ff["mom_used_mflask_8s"] == 20.0
    assert p_ff.get("mom_pct", 0.0) == 0.0  # Must NOT be unconditional!

    base = _load_saved_tier("late")
    nodes_with_flask = list(dict.fromkeys(list(base["nodes"]) + ["38895", "7163", "50912", "29875"]))
    common_kw = {
        "variant_key": base["variant"],
        "tier": "late",
        "sup_key": base["supports"] if base["supports"] in sim.V7_SUPPORT_PROFILES else opt.DEFAULT_SUP_BY_TIER["late"],
        "sa_supports_override": base.get("supports_list"),
        "detailed": True,
        "skip_diagnostics": True,
        "travel_map": base.get("travel_map"),
        "amulet_anoint": base.get("amulet_anoint"),
        "weapon_base": base.get("weapon_base"),
        "weapon_style": base.get("weapon_style"),
        "clear_skill_mode": "blade_of_night",
        "bon_supports_override": base.get("bon_supports"),
        "asc_nodes_override": base.get("asc_nodes"),
    }
    r_on = sim.eval_v7_build(nodes_with_flask, use_lavianga=True, **common_kw)
    r_off = sim.eval_v7_build(nodes_with_flask, use_lavianga=False, **common_kw)
    assert r_on is not None and r_off is not None
    d_on, d_off = r_on["monk_open_diag"], r_off["monk_open_diag"]
    assert d_on["flask_ele_atk_8s"] >= 50.0 and d_off["flask_ele_atk_8s"] == 0.0
    assert d_on["flask_as_8s"] >= 16.0 and d_off["flask_as_8s"] == 0.0
    assert d_on["flask_mom_8s"] >= 20.0 and d_off["flask_mom_8s"] == 0.0
    assert r_on["defenses"]["mom_pool_static"] > r_off["defenses"]["mom_pool_static"]
    assert r_on["offense"]["sustained_boss_dps"] > r_off["offense"]["sustained_boss_dps"]


def test_cowards_legacy_and_execute_iii_and_ci_vs_hybrid_despair() -> None:
    cl = items.make_cowards_legacy("late")
    assert cl.name == "Coward's Legacy"
    assert cl.base_name == "Mail Belt"
    assert cl.computed_global["always_low_life"] == 1.0
    assert cl.computed_global["cursed_with_despair"] == 1.0
    assert cl.computed_global["str"] < 0

    # Category exclusivity: Execute II and Execute III cannot be combined.
    with pytest.raises(ValueError):
        sim.build_sa_support_profile(["Execute II", "Execute III", "Close Combat II"], tier="late")
    with pytest.raises(ValueError):
        sim.build_bon_support_profile(["Magnified Area II", "Execute II", "Execute III"], tier="late")

    ex3 = sim.build_sa_support_profile(["Close Combat II", "Execute III", "Efficiency II"], tier="late")
    assert ex3["execute3"] is True

    # Budget prices Coward's Legacy honestly from special_variant_market snapshot (NOT 0 Div!).
    cl_its = items.build_v7_dagger_loadout("late", belt_cowards_legacy=True)
    aud = budget.audit_stage_whole_build_budget(
        "late",
        items=cl_its,
        jewels=[],
        sbar=[],
        skill_levels={},
        skill_qualities={},
        amulet_anoint=None,
        use_lavianga=False,
    )
    cl_rows = [x for x in aud["verified_items"] if "Coward's Legacy" in x["name"]]
    assert len(cl_rows) == 1 and cl_rows[0]["total_div"] > 0.0

    # CI ignores Despair's Chaos res penalty; Hybrid takes -49% Chaos res.
    # Use fists_extra_qual_res + enough ele res on tree or mocked res check by testing CI vs Hybrid on a res-covered gearset.
    base = _load_saved_tier("late")
    # Build CI tree (add 56349) + Chayula Gift (85% Chaos res) with Coward's Legacy
    g_raw = sim._norm_v7_gear(
        "late",
        "rare_garb",
        "rare_tiara",
        "triple_ele",
        include_jewels=False,
        use_solar_amulet=True,
        amulet_mode="solar",
        is_ci=True,
        belt_cowards_legacy=True,
    )
    assert g_raw["g"]["always_low_life"] == 1.0
    assert g_raw["g"]["cursed_with_despair"] == 1.0

    # Test with patched raw ele res in _get_v7_gear so Ele res stays capped while isolating Despair + Execute III.
    orig_get_gear = sim._get_v7_gear

    def _res_capped_gear(*args, **kwargs):
        out = copy.deepcopy(orig_get_gear(*args, **kwargs))
        out["g"]["fire_res"] = max(out["g"]["fire_res"], 130.0)
        out["g"]["cold_res"] = max(out["g"]["cold_res"], 130.0)
        out["g"]["light_res"] = max(out["g"]["light_res"], 130.0)
        out["g"]["chaos_res"] = max(out["g"]["chaos_res"], 130.0)
        return out

    with mock.patch.object(sim, "_get_v7_gear", side_effect=_res_capped_gear):
        r_hyb = sim.eval_v7_build(
            base["nodes"],
            variant_key=base["variant"],
            tier="late",
            sup_key=opt.DEFAULT_SUP_BY_TIER["late"],
            sa_supports_override=[
                "Efficiency II",
                "Close Combat II",
                "Execute III",
                "Elemental Armament II",
                "Ice Bite II",
            ],
            detailed=True,
            skip_diagnostics=True,
            travel_map=None,
            amulet_mode="solar",
            use_solar_amulet=True,
            herald_mode="none",
            use_wind_dancer=False,
            belt_cowards_legacy=True,
        )
        r_hyb_nocl = sim.eval_v7_build(
            base["nodes"],
            variant_key=base["variant"],
            tier="late",
            sup_key=opt.DEFAULT_SUP_BY_TIER["late"],
            sa_supports_override=[
                "Efficiency II",
                "Close Combat II",
                "Execute III",
                "Elemental Armament II",
                "Ice Bite II",
            ],
            detailed=True,
            skip_diagnostics=True,
            travel_map=None,
            amulet_mode="solar",
            use_solar_amulet=True,
            herald_mode="none",
            use_wind_dancer=False,
            belt_cowards_legacy=False,
        )
        r_ci = sim.eval_v7_build(
            list(base["nodes"]) + ["56349"],
            variant_key=base["variant"],
            tier="late",
            sup_key=opt.DEFAULT_SUP_BY_TIER["late"],
            sa_supports_override=[
                "Efficiency II",
                "Close Combat II",
                "Execute III",
                "Elemental Armament II",
                "Ice Bite II",
            ],
            detailed=True,
            skip_diagnostics=True,
            travel_map=None,
            amulet_mode="solar",
            use_solar_amulet=True,
            herald_mode="none",
            use_wind_dancer=False,
            belt_cowards_legacy=True,
        )
    assert r_hyb is not None and r_hyb_nocl is not None and r_ci is not None
    assert r_hyb["monk_open_diag"]["despair_self_res_pen"] == -49.0
    assert r_ci["monk_open_diag"]["despair_self_res_pen"] == 0.0
    assert r_ci["res"]["chaos"] == 100
    # Coward's Legacy activates Execute III's +30% more player-Low-Life damage!
    assert r_hyb["offense"]["sustained_boss_dps"] > r_hyb_nocl["offense"]["sustained_boss_dps"] * 1.25


def test_jagged_edge_zero_without_impale_and_rune_of_renown() -> None:
    base = _load_saved_tier("late")
    base["use_jagged_edge"] = True
    base["herald_mode"] = "none"  # Free 30 Spirit for Jagged Edge
    r_je = opt._eval_endgame_record_on_tmap(base, "late", base.get("travel_map"), detailed=True, skip_diagnostics=True)
    assert r_je is not None
    assert r_je["monk_open_diag"]["jagged_edge_shards"] == 0

    # Rune of Renown on Early increases Glory generation by +50%
    g_off = sim._norm_v7_gear(
        "early", "rare_garb", "rare_tiara", "triple_ele", include_jewels=False, use_rune_of_renown=False
    )
    g_on = sim._norm_v7_gear(
        "early", "rare_garb", "rare_tiara", "triple_ele", include_jewels=False, use_rune_of_renown=True
    )
    assert g_on["g"]["inc_glory_gen"] == g_off["g"]["inc_glory_gen"] + 50.0


def test_acolyte_of_chayula_sim_wither_dominion_keeper_and_export() -> None:
    # Keeper of the Flame (18826 / 41076) is excluded from enumeration and rejected in sim.
    cha_all = sim.enumerate_chayula_ascendancies()
    assert len(cha_all) == 34
    assert not any(set(a["asc_nodes"]) & sim.CHAYULA_KEEPER_NOTABLES for a in cha_all)

    keeper_rec = _chayula_base_rec("late")
    keeper_rec["asc_overrides"] = {"chayula_order_of_keepers": True, "chayula_waking_dream": True}
    assert opt.passes_endgame_ascendancy_policy(keeper_rec) is False
    assert opt._eval_endgame_record_on_tmap(keeper_rec, "late", None, detailed=True, skip_diagnostics=True) is None

    # Normal Chayula vs Dominion: Dominion gives higher Archon uptime, scales buff stats down (25% -> 8.5%),
    # and keeps Chayula's Will tornado DPS unscaled while recording dominion_tornado_scaled_dps.
    r_nodom = opt._eval_endgame_record_on_tmap(
        _chayula_base_rec("late", dominion=False), "late", None, detailed=True, skip_diagnostics=True
    )
    r_dom = opt._eval_endgame_record_on_tmap(
        _chayula_base_rec("late", dominion=True), "late", None, detailed=True, skip_diagnostics=True
    )
    assert r_nodom is not None and r_dom is not None
    d_nd, d_d = r_nodom["monk_open_diag"], r_dom["monk_open_diag"]
    assert r_dom["ascendancy"] == "acolyte_of_chayula"
    assert r_dom["res"]["chaos"] == 85  # Chayula's Gift +10% max Chaos Res & doubled
    assert d_d["purple_flame_stacks"] > 0 and d_d["purple_flame_stacks"] < 10.0  # Conservative pickup uptime
    assert d_d["archon_uptime"] > 0.85 and d_nd["archon_uptime"] < 0.40
    assert d_nd["archon_more_pc_pct"] == pytest.approx(25.0, abs=0.1)  # 20Q Archon
    assert d_d["archon_more_pc_pct"] == pytest.approx(8.5, abs=0.1)  # 66% less effect
    assert d_d["chayula_tornado_dps"] > d_nd["chayula_tornado_dps"] * 2.0  # Unscaled tornado * higher uptime
    assert d_d["dominion_tornado_scaled_dps"] == pytest.approx(d_d["chayula_tornado_dps"] * 0.34, rel=0.01)

    # Withering Disintegration (59451) increases Chaos hit damage taken and zeroes DoT.
    rec_dom = _chayula_base_rec("late", dominion=True)
    r_wd = sim.eval_v7_build(
        list(rec_dom["nodes"]) + ["59451"],
        variant_key=rec_dom["variant"],
        tier="late",
        sup_key=opt.DEFAULT_SUP_BY_TIER["late"],
        sa_supports_override=rec_dom.get("supports_list"),
        detailed=True,
        skip_diagnostics=True,
        amulet_anoint="Dominion",
        amulet_mode="solar",
        use_solar_amulet=True,
        herald_mode="none",
        use_wind_dancer=False,
        extra_spirit_buff="none",
        use_cloak=False,
        use_despair=True,
        ascendancy="acolyte_of_chayula",
        asc_overrides=rec_dom["asc_overrides"],
    )
    assert r_wd is not None
    assert r_wd["monk_open_diag"]["withering_disintegration"] is True
    assert r_wd["monk_open_diag"]["dot_dps"] == 0.0
    assert r_wd["monk_open_diag"]["wither_chaos_taken_mult"] > 1.0

    # PoB2 XML export for Acolyte of Chayula (ascendClassName="Acolyte of Chayula", ascendClassId=3)
    sbar = builder.stage_skill_bar(9, r_dom)
    xml = se.build_pob2_xml_with_weapon_sets(
        [
            se.PobStageSpec(
                title="Chayula Test",
                char_level=95,
                class_id=10,
                ascend_class_id=3,
                nodes=sorted(set(rec_dom["nodes"]) | set(r_dom["asc_nodes"]), key=int),
                skills=[se.PobSkillSpec(name=sk, supports=tuple(su), level=20, quality=0) for sk, su, _ in sbar],
            )
        ],
        class_name="Monk",
        ascend_class_name="Acolyte of Chayula",
        validate=False,
    )
    assert 'ascendClassName="Acolyte of Chayula"' in xml
    assert 'ascendClassId="3"' in xml


def test_martial_artist_fists_runic_hollow_mountain_and_export() -> None:
    mar_all = sim.enumerate_martial_ascendancies()
    assert len(mar_all) == 18
    assert not any("1739" in a["asc_nodes"] for a in mar_all)  # Hollow Form excluded

    rec_mar = _martial_base_rec("late")
    r_mar = opt._eval_endgame_record_on_tmap(rec_mar, "late", None, detailed=True, skip_diagnostics=True)
    assert r_mar is not None
    d = r_mar["monk_open_diag"]
    assert r_mar["ascendancy"] == "martial_artist"
    assert d["runic_meridians_sockets"] == 5
    assert d["hollow_focus_dps"] > 0.0
    assert d["hollow_resonance_dps"] > 0.0
    assert d["onslaught_uptime"] > 0.5

    # Runic Meridians adds +5 rune sockets and budget.py prices ALL 5 extra runes!
    base_its = items.build_v7_dagger_loadout("late")
    rm_its = items.build_v7_dagger_loadout("late", runic_meridians=True)
    assert sum(len(i.augments) for i in rm_its) - sum(len(i.augments) for i in base_its) == 5
    a_base = budget.audit_stage_whole_build_budget(
        "late",
        items=base_its,
        jewels=[],
        sbar=[],
        skill_levels={},
        skill_qualities={},
        amulet_anoint=None,
        use_lavianga=False,
    )
    a_rm = budget.audit_stage_whole_build_budget(
        "late",
        items=rm_its,
        jewels=[],
        sbar=[],
        skill_levels={},
        skill_qualities={},
        amulet_anoint=None,
        use_lavianga=False,
    )
    assert a_rm["verified_total_div"] > a_base["verified_total_div"] + 3.0

    # Way of the Mountain (51546) applies ONLY to player-used attacks & ascendancy skills, NOT Shade Dash echoes!
    rec_base = _martial_base_rec("late")
    rec_base["asc_overrides"] = {
        "martial_stonefist": True,
        "martial_runic_meridians": True,
        "martial_hollow_focus": True,
    }
    rec_mtn = copy.deepcopy(rec_base)
    rec_mtn["asc_overrides"]["martial_mountain"] = True
    r_b = opt._eval_endgame_record_on_tmap(rec_base, "late", None, detailed=True, skip_diagnostics=True)
    r_m = opt._eval_endgame_record_on_tmap(rec_mtn, "late", None, detailed=True, skip_diagnostics=True)
    assert r_b is not None and r_m is not None
    player_ratio = r_m["offense"]["player_boss_dps"] / r_b["offense"]["player_boss_dps"]
    shade_ratio = r_m["offense"]["shade_echo_boss_dps"] / r_b["offense"]["shade_echo_boss_dps"]
    assert player_ratio > 1.02
    assert abs(shade_ratio - 1.0) < 0.005

    # PoB2 XML export for Martial Artist (ascendClassName="Martial Artist", ascendClassId=1)
    sbar = builder.stage_skill_bar(9, r_mar)
    xml = se.build_pob2_xml_with_weapon_sets(
        [
            se.PobStageSpec(
                title="Martial Artist Test",
                char_level=95,
                class_id=10,
                ascend_class_id=1,
                nodes=sorted(set(rec_mar["nodes"]) | set(r_mar["asc_nodes"]), key=int),
                skills=[se.PobSkillSpec(name=sk, supports=tuple(su), level=20, quality=0) for sk, su, _ in sbar],
            )
        ],
        class_name="Monk",
        ascend_class_name="Martial Artist",
        validate=False,
    )
    assert 'ascendClassName="Martial Artist"' in xml
    assert 'ascendClassId="1"' in xml


def test_sig_and_dedup_key_distinguish_all_new_fields() -> None:
    base = _load_saved_tier("late")
    base_sig = invoker_search._endgame_sig("late", base, None, "fast")
    base_dedup = opt._endgame_loadout_dedup_key(base, "late")

    mutations = [
        {"ascendancy": "acolyte_of_chayula"},
        {"ascendancy": "martial_artist"},
        {"belt_cowards_legacy": True},
        {"fists_preset": "fists_extra_qual_res"},
        {"use_jagged_edge": True},
        {"use_rune_of_renown": False},
        {"use_despair": True},
        {"lucid_flame": "blue"},
        {"threads_of_chaos": "freeze"},
        {"archon_quality": 0},
    ]
    seen_sigs = {base_sig}
    seen_dedups = {base_dedup}
    for patch in mutations:
        mut = {**base, **patch}
        s = invoker_search._endgame_sig("late", mut, None, "fast")
        d = opt._endgame_loadout_dedup_key(mut, "late")
        assert s not in seen_sigs, f"_endgame_sig collided for {patch}"
        assert d not in seen_dedups, f"_endgame_loadout_dedup_key collided for {patch}"
        seen_sigs.add(s)
        seen_dedups.add(d)
