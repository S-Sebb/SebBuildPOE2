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
    rec["nodes"] = [str(n) for n in rec.get("nodes") or () if str(n) != "56349"]
    rec["jewel_base_nodes"] = [str(n) for n in rec.get("jewel_base_nodes") or rec["nodes"] if str(n) != "56349"]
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
    rec["use_blink"] = False
    rec["use_blasphemy_curse"] = False
    rec["blasphemy_curse"] = None
    rec["meta_trigger_mode"] = "none"
    rec["utility_gem_lv_cap"] = None
    rec["use_whirling_blades"] = False
    rec["use_wb_glory_battery"] = False
    rec["clear_skill_mode"] = "blade_of_night"
    rec["use_blade_vortex"] = False
    rec["use_withering_presence"] = False
    rec["use_mana_remnants"] = False
    rec["use_lavianga"] = False
    rec["ring_original_sin"] = False
    rec["belt_cowards_legacy"] = False
    rec["gear_suffix_profile"] = "balanced+dex_gloves"
    rec["rune_profile"] = "default"
    rec["archon_supports"] = []
    rec["use_despair"] = despair
    if dominion:
        rec["amulet_anoint"] = "Dominion"
    return rec


def _martial_base_rec(tier: str = "late", *, preset: str = "fists_triple_extra_onslaught_crit") -> dict:
    rec = _load_saved_tier(tier)
    rec["nodes"] = [str(n) for n in rec.get("nodes") or () if str(n) != "56349"]
    rec["jewel_base_nodes"] = [str(n) for n in rec.get("jewel_base_nodes") or rec["nodes"] if str(n) != "56349"]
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
    rec["use_blink"] = False
    rec["use_blasphemy_curse"] = False
    rec["blasphemy_curse"] = None
    rec["meta_trigger_mode"] = "none"
    rec["utility_gem_lv_cap"] = None
    rec["clarity_tier"] = 0
    rec["precision_tier"] = 0
    rec["use_her_decl"] = False
    rec["use_mana_remnants"] = False
    rec["use_whirling_blades"] = False
    rec["use_wb_glory_battery"] = False
    rec["clear_skill_mode"] = "blade_of_night"
    rec["use_blade_vortex"] = False
    rec["use_withering_presence"] = False
    rec["use_lavianga"] = False
    rec["ring_original_sin"] = False
    rec["belt_cowards_legacy"] = False
    rec["gear_suffix_profile"] = "balanced+dex_gloves"
    rec["rune_profile"] = "default"
    rec["amulet_anoint"] = "Spiral into Mania"
    rec.pop("travel_map", None)
    return rec


def test_unbound_avatar_unlocked_and_chase_asc_opts_non_empty() -> None:
    assert opt.REQUIRE_EE_NO_UNBOUND is False
    all_opts = opt.get_monk_ascendancies(include_all_monk=True)
    assert len(all_opts) == 141  # 31 Invoker + 74 Chayula (incl. Keeper) + 36 Martial Artist (incl. Hollow Form)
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

    # Actually evaluate Unbound Avatar on saved Chase Invoker (comparing explicitly against EE baseline).
    base = _load_saved_tier("chase")
    base["ascendancy"] = "invoker"
    base["weapon_style"] = "triple_ele"
    base["itb_supports"] = []
    base["archon_supports"] = []
    base["use_withering_presence"] = False
    # Ensure Shadow Assault can inflict Elemental Ailments so Unbound Avatar actually charges Unbound Fury!
    _sa_unb = ["Efficiency II", "Close Combat II", "Elemental Armament II", "Concentrated Area", "Overabundance II"]
    base["sa_supports_override"] = list(_sa_unb)
    base["supports_list"] = list(_sa_unb)
    base.pop("travel_map", None)
    base["asc_overrides"] = {
        "use_blizzard": False,
        "use_thunder": True,
        "use_unbound": False,
        "use_sunder": True,
        "use_ee": True,
        "use_grace": True,
        "use_protect": False,
        "use_meditate": False,
    }
    base.pop("asc_nodes", None)
    base["herald_mode"] = "ice"
    base["use_whirling_blades"] = False
    base["use_wb_glory_battery"] = False
    base["use_blade_vortex"] = False
    base["use_withering_presence"] = False
    base["use_mana_remnants"] = False
    base["clear_skill_mode"] = "blade_of_night"
    base["use_withering_presence"] = False
    base["ring_original_sin"] = False
    base["ee_support_profile"] = "ee_focus_cc2_eff_5link"
    base["extra_spirit_buff"] = "none"  # Leave Spirit headroom for the Elemental Expression baseline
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
    r_base = opt._eval_endgame_record_on_tmap(base, "chase", None, detailed=True, skip_diagnostics=True)
    r_unb = opt._eval_endgame_record_on_tmap(unb, "chase", None, detailed=True, skip_diagnostics=True)
    assert r_base is not None and r_unb is not None
    assert "64031" in r_unb["asc_nodes"]
    assert r_unb["offense"]["sustained_boss_dps"] > r_base["offense"]["sustained_boss_dps"]


def test_non_herald_build_not_hard_rejected_and_soft_flashiness_bounded() -> None:
    rec = _load_saved_tier("late")
    rec["ascendancy"] = "invoker"
    rec["asc_nodes"] = ["9994", "23415", "8143"]
    rec["asc_overrides"] = {"use_grace": True}
    rec["itb_supports"] = []
    rec["archon_supports"] = []
    rec["use_withering_presence"] = False
    rec["herald_mode"] = "none"
    rec["shroud_gem_lv_cap"] = 1
    # Stripping ascendancy to Grace-only drops damage/leech; use Efficiency II on SA & BoN so the Grace-only fixture
    # stays OOM-free and above the >=50% clear_min_mana_pct floor.
    _no_her_sups = [
        "Efficiency II",
        "Close Combat II",
        "Elemental Armament II",
        "Overabundance II",
        "Concentrated Area",
    ]
    _no_her_bon = [
        "Magnified Area II",
        "Efficiency II",
        "Elemental Armament II",
        "Close Combat II",
        "Embitter",
    ]
    rec["sa_supports_override"] = list(_no_her_sups)
    rec["supports_list"] = list(_no_her_sups)
    rec["bon_supports_override"] = list(_no_her_bon)
    rec["bon_supports"] = list(_no_her_bon)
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
    nodes_with_flask = list(
        dict.fromkeys([str(n) for n in base["nodes"] if str(n) != "56349"] + ["38895", "7163", "50912", "29875"])
    )
    _, common_kw = opt._canonical_endgame_eval_kwargs(
        base, "late", travel_map=None, detailed=True, skip_diagnostics=True
    )
    common_kw.pop("use_lavianga", None)
    common_kw["ring_original_sin"] = False
    common_kw["belt_cowards_legacy"] = False
    common_kw["gear_suffix_profile"] = "balanced+dex_gloves"
    common_kw["rune_profile"] = "default"
    common_kw["amulet_mode"] = "solar"
    common_kw["use_solar_amulet"] = True
    common_kw["extra_spirit_buff"] = "none"
    common_kw["use_blink"] = False
    common_kw["use_blasphemy_curse"] = False
    common_kw["blasphemy_curse"] = None
    common_kw["herald_mode"] = "none"
    common_kw["use_wind_dancer"] = False
    common_kw["use_ghost_dance"] = False
    common_kw["use_mana_remnants"] = True
    common_kw["use_withering_presence"] = False
    common_kw["use_wb_glory_battery"] = False
    common_kw["clear_skill_mode"] = "blade_of_night"
    common_kw["clarity_tier"] = 0
    common_kw["amulet_anoint"] = "Spiral into Mania"
    # Priority-1 `Laviangas_Spirits.txt:59` ("This Flask cannot be Used"): Lavianga's Spirits is passively active
    # and MUST NOT satisfy "if you've used a (Mana) Flask in the past 8 seconds" passives (38895, 7163, 50912, 29875).
    r_on = sim.eval_v7_build(nodes_with_flask, use_lavianga=True, **common_kw)
    r_off = sim.eval_v7_build(nodes_with_flask, use_lavianga=False, **common_kw)
    assert r_on is not None and r_off is not None
    d_on, d_off = r_on["monk_open_diag"], r_off["monk_open_diag"]
    # Lavianga's Spirits (`use_lavianga=True`, "This Flask cannot be Used") MUST keep all 8s-flask passives at 0.0!
    assert d_on["flask_ele_atk_8s"] == 0.0
    assert d_on["flask_as_8s"] == 0.0
    assert d_on["flask_mom_8s"] == 0.0
    # Regular Ultimate Mana Flask (`use_lavianga=False`) actively drinks and triggers 8s-flask passives!
    assert d_off["flask_ele_atk_8s"] == 50.0
    assert d_off["flask_as_8s"] == 16.0
    assert d_off["flask_mom_8s"] == 20.0
    assert r_off["defenses"]["mom_pool_static"] > r_on["defenses"]["mom_pool_static"]
    assert r_off["offense"]["sustained_boss_dps"] > r_on["offense"]["sustained_boss_dps"]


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
        out["g"]["chaos_res"] = max(out["g"]["chaos_res"], 150.0)
        return out

    hyb_nodes = [str(n) for n in base["nodes"] if str(n) != "56349"]
    with mock.patch.object(sim, "_get_v7_gear", side_effect=_res_capped_gear):
        r_hyb = sim.eval_v7_build(
            hyb_nodes,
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
            gear_suffix_profile="balanced+dex_gloves",
        )
        r_hyb_nocl = sim.eval_v7_build(
            hyb_nodes,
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
            gear_suffix_profile="balanced+dex_gloves",
        )
        # Exclude Heavy Buffer (27491, 5% damage bypasses ES), which eval_v7_build legally rejects under CI (1 Life).
        r_ci = sim.eval_v7_build(
            [str(n) for n in base["nodes"] if str(n) != "27491"] + ["56349"],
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
            gear_suffix_profile="balanced+dex_gloves",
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
    base["herald_mode"] = "none"  # Free Spirit for Jagged Edge
    base["extra_spirit_buff"] = "none"
    base["meta_trigger_mode"] = "none"
    base["use_blasphemy_curse"] = False
    base["blasphemy_curse"] = None
    base["use_whirling_blades"] = False
    base["use_wb_glory_battery"] = False
    base["use_blade_vortex"] = False
    base["use_withering_presence"] = False
    base["use_mana_remnants"] = False
    base["clear_skill_mode"] = "blade_of_night"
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
    # Keeper of the Flame (18826 / 41076) is unbanned for non-Stealth / Eclipse kits and honestly sets stealth_blocked_by_minion=True.
    cha_all = sim.enumerate_chayula_ascendancies()
    assert len(cha_all) == 74
    assert any(set(a["asc_nodes"]) & sim.CHAYULA_KEEPER_NOTABLES for a in cha_all)

    keeper_rec = _chayula_base_rec("late")
    keeper_rec["asc_overrides"] = {"chayula_order_of_keepers": True, "chayula_waking_dream": True}
    keeper_rec["asc_nodes"] = next(a["asc_nodes"] for a in cha_all if {"18826", "50098"} <= set(a["asc_nodes"]))
    assert opt.passes_endgame_ascendancy_policy(keeper_rec) is True
    r_keeper = opt._eval_endgame_record_on_tmap(keeper_rec, "late", None, detailed=True, skip_diagnostics=True)
    assert r_keeper is not None
    assert r_keeper["monk_open_diag"]["stealth_blocked_by_minion"] is True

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
    # Base 10s Archon + Rune of Renown (1.5x Glory gen -> 1.67s charge) + 1.0s cast:
    # Dominion (0s rec) = 10 / 12.67 = 0.7895 vs non-Dominion (20s rec) = 10 / 32.67 = 0.3061.
    assert d_d["archon_uptime"] > 0.75 and d_nd["archon_uptime"] < 0.40
    assert d_d["archon_uptime"] > d_nd["archon_uptime"] * 2.0
    assert d_nd["archon_more_pc_pct"] == pytest.approx(20.0, abs=0.1)  # Ascendancy-granted 0%Q Archon
    assert d_d["archon_more_pc_pct"] == pytest.approx(6.8, abs=0.1)  # 66% less effect (20 * 0.34)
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
    assert len(mar_all) == 36
    assert any("1739" in a["asc_nodes"] for a in mar_all)  # Hollow Form unbanned with honest 0.595x non-Shade model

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
    # Use Elemental Focus + OOM-free links so bigger player hits do not indirectly shift Shock or mana timing on Shade echoes.
    rec_base = _martial_base_rec("chase")
    rec_base["shroud_gem_lv_cap"] = 1
    rec_base["use_lavianga"] = True
    _mtn_sups = ["Efficiency II", "Close Combat II", "Elemental Armament II", "Elemental Focus", "Concentrated Area"]
    rec_base["sa_supports_override"] = list(_mtn_sups)
    rec_base["supports_list"] = list(_mtn_sups)
    rec_base["asc_overrides"] = {
        "martial_stonefist": True,
        "martial_runic_meridians": True,
        "martial_hollow_focus": True,
    }
    rec_mtn = copy.deepcopy(rec_base)
    rec_mtn["asc_overrides"]["martial_mountain"] = True
    r_b = opt._eval_endgame_record_on_tmap(rec_base, "chase", None, detailed=True, skip_diagnostics=True)
    r_m = opt._eval_endgame_record_on_tmap(rec_mtn, "chase", None, detailed=True, skip_diagnostics=True)
    assert r_b is not None and r_m is not None
    player_ratio = r_m["offense"]["player_boss_dps"] / r_b["offense"]["player_boss_dps"]
    shade_ratio = r_m["offense"]["shade_echo_boss_dps"] / r_b["offense"]["shade_echo_boss_dps"]
    shade_ecl_ratio = r_m["bossing"]["shade_echo_ecl_dps"] / r_b["bossing"]["shade_echo_ecl_dps"]
    assert player_ratio > 1.02
    assert abs(shade_ecl_ratio - 1.0) < 0.005
    assert abs(shade_ratio - 1.0) < 0.01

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
    base = {
        **_load_saved_tier("late"),
        "ascendancy": "invoker",
        "belt_cowards_legacy": False,
        "use_jagged_edge": False,
        "use_rune_of_renown": True,
        "use_despair": False,
        "lucid_flame": "purple",
        "threads_of_chaos": "none",
    }
    base_sig = invoker_search._endgame_sig("late", base, None, "fast")
    base_dedup = opt._endgame_loadout_dedup_key(base, "late")

    mutations = [
        {"ascendancy": "acolyte_of_chayula"},
        {"ascendancy": "martial_artist"},
        {"belt_cowards_legacy": True},
        {
            "ascendancy": "martial_artist",
            "asc_overrides": {"martial_stonefist": True},
            "asc_nodes": ["11495", "39595"],
            "fists_preset": "fists_extra_qual_res",
        },
        {"use_jagged_edge": True},
        {"use_rune_of_renown": False},
        {"use_despair": True},
        {"lucid_flame": "blue"},
        {"threads_of_chaos": "freeze"},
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
    # Ascendancy-granted Archon of Chayula is forced 0% quality, so archon_quality=20 canonicalizes to archon_quality=0.
    mut_aq = {**base, "archon_quality": 20}
    assert invoker_search._endgame_sig("late", mut_aq, None, "fast") == base_sig
    assert opt._endgame_loadout_dedup_key(mut_aq, "late") == base_dedup


def test_builder_export_accepts_empty_supports_and_passes_archon_quality() -> None:
    """Items #1 & #11: real builder validation accepts intentionally unsupported skills and passes archon_quality."""
    rec_0 = _chayula_base_rec("late", dominion=True, despair=True)
    rec_0["archon_quality"] = 0
    rec_0["itb_supports"] = []
    rec_0["archon_supports"] = []
    r_0 = opt._eval_endgame_record_on_tmap(rec_0, "late", None, detailed=True, skip_diagnostics=True)
    assert r_0 is not None
    assert r_0["archon_quality"] == 0
    sbar_c = builder.stage_skill_bar(9, r_0)
    bar_map = {sk: sups for sk, sups, _ in sbar_c}
    assert bar_map["Into the Breach"] == []
    assert bar_map["Despair"] == []
    assert bar_map["Archon of Chayula"] == []

    st_meta = dict(builder.STAGE_META)
    row9 = list(st_meta[9])
    row9[5] = int(r_0["spirit"]["avail"])
    st_meta[9] = tuple(row9)
    attrs_c = (int(r_0["attrs"]["str"]), int(r_0["attrs"]["dex"]), int(r_0["attrs"]["int"]))
    builder.assert_stage_legal(
        9,
        sbar_c,
        *attrs_c,
        stage_meta=st_meta,
        archon_quality=0,
        global_inc_res_eff_pct=float(r_0["spirit"].get("global_inc_res_eff_pct", 0.0)),
    )

    # Real Martial Artist skill bar with Hollow Focus + Hollow Resonance + Jagged Edge
    rec_m = _martial_base_rec("late")
    rec_m["use_jagged_edge"] = True
    rec_m["use_ghost_dance"] = False
    r_m = opt._eval_endgame_record_on_tmap(rec_m, "late", None, detailed=True, skip_diagnostics=True)
    assert r_m is not None
    sbar_m = builder.stage_skill_bar(9, r_m)
    m_map = {sk: sups for sk, sups, _ in sbar_m}
    assert m_map["Hollow Focus"] == []
    assert m_map["Jagged Edge"] == []
    row9_m = list(builder.STAGE_META[9])
    row9_m[5] = int(r_m["spirit"]["avail"])
    st_meta_m = {**builder.STAGE_META, 9: tuple(row9_m)}
    attrs_m = (int(r_m["attrs"]["str"]), int(r_m["attrs"]["dex"]), int(r_m["attrs"]["int"]))
    builder.assert_stage_legal(
        9,
        sbar_m,
        *attrs_m,
        stage_meta=st_meta_m,
        all_skill_quality_bonus=int(r_m["monk_open_diag"]["fists_all_skill_qual"]),
        global_inc_res_eff_pct=float(r_m["spirit"].get("global_inc_res_eff_pct", 0.0)),
    )

    # Core skills like Shadow Assault are still rejected if empty.
    bad_bar = [("Shadow Assault", [], "")] + [e for e in sbar_c if e[0] != "Shadow Assault"]
    with pytest.raises(AssertionError, match="EMPTY support list"):
        builder.assert_stage_legal(9, bad_bar, *attrs_c, stage_meta=st_meta)

    # Real generate_pob2_xml derives ascendClassName/ascendClassId and respects archon_quality=0 vs 20.
    base_items = items.build_v7_dagger_loadout("late")
    tmap_c = r_0.get("travel_map") or {n: "int" for n in r_0["nodes"] if n in v10.ATTR_NODES}

    def _make_sd(arch_q: int, rr: dict, sb: list, tm: dict) -> dict:
        return {
            "stage": 9,
            "name": "Late",
            "fname": "late",
            "char_lv": 95,
            "asc_nodes": list(rr["asc_nodes"]),
            "reg_nodes": list(rr["nodes"]),
            "disconnected_nodes": [],
            "custom_jewels": [],
            "travel_map": tm,
            "sbar": sb,
            "ee_quality": 0,
            "bon_quality": int(rr.get("bon_quality", 20)),
            "archon_quality": arch_q,
            "attrs": (int(rr["attrs"]["str"]), int(rr["attrs"]["dex"]), int(rr["attrs"]["int"])),
            "sp_used": int(rr["spirit"]["used"]),
            "sp_cap": int(rr["spirit"]["avail"]),
        }

    xml_0 = builder.generate_pob2_xml(
        [_make_sd(0, r_0, sbar_c, tmap_c)], base_items, base_items, base_items, base_items, r_0
    )
    xml_20 = builder.generate_pob2_xml(
        [_make_sd(20, r_0, sbar_c, tmap_c)], base_items, base_items, base_items, base_items, r_0
    )
    assert 'ascendClassName="Acolyte of Chayula"' in xml_0
    assert 'ascendClassId="3"' in xml_0
    assert 'nameSpec="Archon of Chayula"' in xml_0
    assert 'nameSpec="Archon of Chayula" quality="0"' in xml_0 or (
        'quality="0"' in xml_0.split('nameSpec="Archon of Chayula"')[1].split(">")[0]
    )
    # Ascendancy-granted `Archon of Chayula` (`Tree:54313`) is forced to 0% quality per `CalcSetup.lua:2032-2038`.
    assert 'quality="0"' in xml_20.split('nameSpec="Archon of Chayula"')[1].split(">")[0]

    tmap_m = r_m.get("travel_map") or {n: "int" for n in r_m["nodes"] if n in v10.ATTR_NODES}
    xml_m = builder.generate_pob2_xml(
        [_make_sd(20, r_m, sbar_m, tmap_m)], base_items, base_items, base_items, base_items, r_m
    )
    assert 'ascendClassName="Martial Artist"' in xml_m
    assert 'ascendClassId="1"' in xml_m


def test_campaign_unbound_connector_stays_fixed_and_no_disconnected_generated() -> None:
    """Item #2: Unbound's connector stays fixed when later branches are added; disconnected Unbound is never generated."""
    a2 = opt.build_campaign_asc_list(["thunder"])
    a4 = opt.build_campaign_asc_list(["thunder", "unbound"])
    a6 = opt.build_campaign_asc_list(["thunder", "unbound", "blizzard"])
    assert "55611" in a4 and "64031" in a4
    assert "55611" in a6 and "29133" not in a6
    assert set(a2) < set(a4) < set(a6)  # Strictly monotonic append (0 asc respec)
    assert sim.validate_ascendancy_tree(a4, max_points=4)[0]
    assert sim.validate_ascendancy_tree(a6, max_points=6)[0]

    b4 = opt.build_campaign_asc_list(["blizzard", "unbound"])
    b6 = opt.build_campaign_asc_list(["blizzard", "unbound", "thunder"])
    assert "29133" in b4 and "29133" in b6 and "55611" not in b6
    assert set(b4) < set(b6)

    # Disconnected Unbound prefixes are rejected before tree validation.
    assert opt.can_take_campaign_asc_branch([], "unbound") is False
    for k in opt.CAMPAIGN_ASC_BRANCH_PAIRS:
        if k in ("blizzard", "thunder", "unbound"):
            continue
        assert opt.can_take_campaign_asc_branch([k], "unbound") is False
    assert opt.can_take_campaign_asc_branch(["thunder"], "unbound") is True
    assert opt.can_take_campaign_asc_branch(["blizzard"], "unbound") is True


def test_apply_ascendancy_to_record_clears_stale_nodes() -> None:
    """Item #3: stale asc_nodes never win over changed asc_overrides."""
    base = _load_saved_tier("early")
    base["nodes"] = [n for n in base["nodes"] if n != "34473"]
    if "jewel_base_nodes" in base:
        base["jewel_base_nodes"] = [n for n in base["jewel_base_nodes"] if n != "34473"]
    base.pop("travel_map", None)
    ee_spec = next(
        a for a in opt.ENUMERATED_ASCENDANCIES if "52448" in a["asc_nodes"] and a["asc_overrides"].get("use_grace")
    )
    base["ascendancy"] = "invoker"
    base["ascendancy_key"] = ee_spec["key"]
    base["asc_nodes"] = list(ee_spec["asc_nodes"])
    base["asc_overrides"] = dict(ee_spec["asc_overrides"])
    base["itb_supports"] = []
    base["archon_supports"] = []
    base["extra_spirit_buff"] = "none"
    base["use_wind_dancer"] = False
    base["use_ghost_dance"] = False
    base["use_mana_remnants"] = False
    base["precision_tier"] = 0
    assert "52448" in set(base["asc_nodes"])  # Stale EE node
    r_ee = opt._eval_endgame_record_on_tmap(base, "early", base.get("travel_map"), detailed=True, skip_diagnostics=True)
    assert r_ee is not None

    unb_spec = next(a for a in opt.ENUMERATED_ASCENDANCIES if a["key"] == "asc_blizzard_sunder_thunder_unbound")
    rec_with_nodes = copy.deepcopy(base)
    opt.apply_ascendancy_to_record(
        rec_with_nodes,
        unb_spec["key"],
        unb_spec["asc_overrides"],
        asc_nodes=unb_spec["asc_nodes"],
        ascendancy=unb_spec.get("ascendancy"),
    )
    assert "52448" not in rec_with_nodes["asc_nodes"]
    assert "64031" in rec_with_nodes["asc_nodes"]
    r_unb = opt._eval_endgame_record_on_tmap(rec_with_nodes, "early", None, detailed=True, skip_diagnostics=True)
    assert r_unb is not None
    assert "64031" in r_unb["asc_nodes"] and "52448" not in r_unb["asc_nodes"]
    assert r_unb["score"] != r_ee["score"]

    # Without explicit asc_nodes, stale asc_nodes is popped so overrides take effect.
    rec_no_nodes = copy.deepcopy(base)
    opt.apply_ascendancy_to_record(rec_no_nodes, unb_spec["key"], unb_spec["asc_overrides"])
    assert "asc_nodes" not in rec_no_nodes
    r_unb2 = opt._eval_endgame_record_on_tmap(rec_no_nodes, "early", None, detailed=True, skip_diagnostics=True)
    assert r_unb2 is not None and r_unb2["score"] == pytest.approx(r_unb["score"], abs=1e-4)


def test_open_search_pool_prescreen_and_new_options() -> None:
    """Items #4, #7, #8: deterministic pre-screen across all 3 classes, real evals in Phase A, 6 new options, shared shortlist."""
    import inspect

    pool = opt.get_monk_ascendancies(include_all_monk=True)
    assert len(pool) == 141
    base = _load_saved_tier("chase")
    rank_by_key = {a["key"]: idx for idx, a in enumerate(sorted(pool, key=lambda x: x["key"]))}
    calls = 0

    def _det_eval(tr: dict) -> dict | None:
        nonlocal calls
        calls += 1
        ak = str(tr.get("ascendancy_key") or "")
        cls = str(tr.get("ascendancy") or "invoker")
        base_sc = {"invoker": 500.0, "acolyte_of_chayula": 490.0, "martial_artist": 480.0}[cls]
        return {"score": base_sc + rank_by_key[ak] * 0.01, "ascendancy": cls, "herald_mode": "none"}

    with mock.patch.object(opt, "passes_hard_acceptance", return_value=True):
        shortlist = opt.prescreen_polish_ascendancies(base, "chase", pool, _det_eval, top_overall=6, top_per_class=2)
    assert calls == 141
    assert len(shortlist) <= 11  # Much smaller than brute-force 83
    classes = {str(a.get("ascendancy") or sim.infer_ascendancy_from_nodes(a["asc_nodes"])) for a in shortlist}
    assert classes == {"invoker", "acolyte_of_chayula", "martial_artist"}

    # All 6 new options appear when their prerequisite notables are allocated.
    inv_base = {
        **base,
        "ascendancy": "invoker",
        "asc_nodes": ["9994", "23415", "8143"],
        "asc_overrides": {"use_grace": True},
        "ring_original_sin": False,
    }
    patches_inv = opt._iter_monk_open_option_patches(inv_base)
    keys_inv = {k for p in patches_inv for k in p}
    assert {"belt_cowards_legacy", "use_despair", "use_jagged_edge"} <= keys_inv
    assert "fists_preset" not in keys_inv and "lucid_flame" not in keys_inv and "threads_of_chaos" not in keys_inv

    mar_rec = _martial_base_rec("late")
    keys_mar = {k for p in opt._iter_monk_open_option_patches(mar_rec) for k in p}
    assert "fists_preset" in keys_mar

    cha_rec = _chayula_base_rec("late")
    cha_rec["asc_overrides"]["chayula_threads_of_chaos"] = True
    keys_cha = {k for p in opt._iter_monk_open_option_patches(cha_rec) for k in p}
    assert {"lucid_flame", "threads_of_chaos"} <= keys_cha

    # Run at least one REAL _eval_cfg evaluation per new Monk class inside _worker_phase_a_pack (no full-stub!).
    cha_spec = next(
        a
        for a in pool
        if a.get("ascendancy") == "acolyte_of_chayula" and (a.get("asc_overrides") or {}).get("chayula_waking_dream")
    )
    mar_spec = next(
        a
        for a in pool
        if a.get("ascendancy") == "martial_artist" and (a.get("asc_overrides") or {}).get("martial_stonefist")
    )
    late_base = _load_saved_tier("late")
    seeds = {"seed_2sock_ele": list(late_base["nodes"]), "seed_phys_leech": list(late_base["nodes"])}
    real_eval_cfg = opt._eval_cfg
    real_done: dict[str, int] = {}

    def _first_real_per_class(nodes, cfg, **kw):
        cls = str(cfg.get("ascendancy") or "")
        if real_done.get(cls, 0) < 1 and cfg.get("amulet_mode") == "solar" and cfg.get("weapon_style") == "triple_ele":
            real_done[cls] = real_done.get(cls, 0) + 1
            return real_eval_cfg(
                nodes,
                {
                    **cfg,
                    "herald_mode": "none",
                    "use_wind_dancer": False,
                    "use_cloak": False,
                    "use_her_decl": False,
                    "clarity_tier": 0,
                    "precision_tier": 0,
                    "buff": "none",
                },
                **kw,
            )
        return None

    with mock.patch.object(opt, "_eval_cfg", side_effect=_first_real_per_class):
        rows_c = opt._worker_phase_a_pack({"tier": "late", "seeds_map": seeds, "asc_spec": cha_spec})
        rows_m = opt._worker_phase_a_pack({"tier": "late", "seeds_map": seeds, "asc_spec": mar_spec})
    assert real_done["acolyte_of_chayula"] == 1 and len(rows_c) == 1
    assert real_done["martial_artist"] == 1 and len(rows_m) == 1
    assert rows_c[0]["score"] > 0.0 and rows_m[0]["score"] > 0.0

    # Item #8: _polish_endgame_worker delegates shortlist selection to prescreen_polish_ascendancies.
    assert "prescreen_polish_ascendancies" in inspect.getsource(invoker_search._polish_endgame_worker)


def test_cowards_legacy_killer_instinct_low_life_uptime_stacks_with_ci() -> None:
    """Item #5: Coward's Legacy grants Low Life uptime 1.0 and stacks with Full Life under CI."""
    assert sim.compute_killer_instinct_uptimes(5000, 5000, 0.5, 75, False, is_ci=True, always_low_life=True) == (
        1.0,
        1.0,
    )
    assert sim.compute_killer_instinct_uptimes(5000, 5000, 0.5, 75, False, is_ci=True, always_low_life=False) == (
        1.0,
        0.0,
    )
    fl_h, ll_h = sim.compute_killer_instinct_uptimes(2000, 2000, 0.5, 75, False, is_ci=False, always_low_life=True)
    assert 0.2 <= fl_h <= 0.85 and ll_h == 1.0


def test_despair_in_ledger_mana_cast_time_and_per_level_res() -> None:
    """Item #6 & R2 #3: Despair charges mana & 0.70s cast time, enforces enemy-level cap, and applies 1.5s delay."""
    assert sim.DESPAIR_LEVEL_TABLE[9] == (89.0, 8.4, 0.41, 47)
    assert sim.DESPAIR_LEVEL_TABLE[15] == (134.0, 8.8, 0.45, 74)
    assert sim.DESPAIR_LEVEL_TABLE[16] == (142.0, 8.8, 0.46, 76)
    assert sim.DESPAIR_LEVEL_TABLE[17] == (151.0, 8.8, 0.47, 78)
    assert sim.DESPAIR_LEVEL_TABLE[18] == (160.0, 9.0, 0.47, 0)
    assert sim.DESPAIR_LEVEL_TABLE[20] == (178.0, 9.0, 0.49, 0)

    r_on = opt._eval_endgame_record_on_tmap(
        _chayula_base_rec("late", despair=True), "late", None, detailed=True, skip_diagnostics=True
    )
    r_off = opt._eval_endgame_record_on_tmap(
        _chayula_base_rec("late", despair=False), "late", None, detailed=True, skip_diagnostics=True
    )
    assert r_on is not None and r_off is not None
    d_on = r_on["monk_open_diag"]
    assert d_on["despair_paid_casts"] > 0
    assert d_on["despair_mana_spent"] > 0.0
    assert d_on["despair_blocked_by_level_cap"] is False
    # 1.5s application delay + 0.70s cast time reduces effective uptime strictly below 1.0 (and pen below 26.95%).
    assert 0.70 < d_on["despair_uptime"] < 0.90
    assert 0.0 < d_on["despair_enemy_res_pen_pct"] < 26.0
    assert r_on["bossing"]["ss_player_swings"] < r_off["bossing"]["ss_player_swings"]

    # Early tier caps gems at Lv17 (Despair cap 78 < Lv82 Pinnacle boss): 0 penalty and 0 mana spent.
    early_c = _chayula_base_rec("early", dominion=False, despair=True)
    early_c["gear_suffix_profile"] = "balanced"
    early_c["clarity_tier"] = 0
    early_c["precision_tier"] = 0
    early_c["use_her_decl"] = False
    early_c["use_ghost_dance"] = False
    r_early = opt._eval_endgame_record_on_tmap(early_c, "early", None, detailed=True, skip_diagnostics=True)
    assert r_early is not None
    de = r_early["monk_open_diag"]
    assert de["despair_blocked_by_level_cap"] is True
    assert de["despair_max_enemy_lv"] == 78
    assert de["despair_enemy_res_pen_pct"] == 0.0
    assert de["despair_paid_casts"] == 0
    assert de["despair_mana_spent"] == 0.0


def test_herald_of_chayula_decay_and_explosions_simulated() -> None:
    """Item #7: Herald of Chayula inflicts Decay and fires killing-blow explosions counted by the flashy gate."""
    rec = _chayula_base_rec("late", dominion=False, despair=False)
    rec["asc_overrides"] = {
        "chayula_waking_dream": True,
        "chayula_lucid_dreaming": True,
        "chayula_gift": True,
        "chayula_herald_of_dreamer": True,
    }
    rec["herald_mode"] = "none"
    r = opt._eval_endgame_record_on_tmap(rec, "late", None, detailed=True, skip_diagnostics=True)
    assert r is not None
    assert r["herald_of_chayula_active"] is True
    assert r["clear_chayula_explosions"] > 0
    assert r["monk_open_diag"]["clear_chayula_decay_consumed"] > 0.0
    # Gate rejects when explosions are zeroed out.
    r_zero = copy.deepcopy(r)
    r_zero["clear_damaging_chayula_explosions"] = 0
    r_zero["clear_chayula_explosions"] = 0
    assert opt.passes_flashy_herald_gate(r_zero) is False


def test_stonefist_default_preset_matches_sim_budget_and_export() -> None:
    """Item #8: effective Fists of Stone preset resolves identically across sim, budget, and export."""
    rec = _martial_base_rec("late")
    rec.pop("fists_preset")
    kw = builder._extract_endgame_stage_kwargs(rec, "late", sim.V7_VARIANTS[rec["variant"]])
    r = opt._eval_endgame_record_on_tmap(rec, "late", None, detailed=True, skip_diagnostics=True)
    assert r is not None
    assert kw["fists_preset"] == items.DEFAULT_FISTS_OF_STONE_PRESET == r["monk_open_diag"]["fists_preset"]

    inv_rec = _load_saved_tier("late")
    assert items.resolve_effective_fists_preset(None, asc_nodes=inv_rec["asc_nodes"]) is None


def test_runic_meridians_respects_disabled_rune_of_renown() -> None:
    """Item #9: Runic Meridians must not re-add Rune of Renown when explicitly disabled."""
    its = items.build_v7_dagger_loadout("late", runic_meridians=True, use_rune_of_renown=False)
    assert not any("Rune of Renown" in a for it in its for a in it.augments)
    base_its = items.build_v7_dagger_loadout("late")
    assert sum(len(i.augments) for i in its) - sum(len(i.augments) for i in base_its) == 5


def test_campaign_herald_mode_chayula_preserved_and_zero_spirit() -> None:
    """Item #10 & R2 #4: herald_mode='chayula' requires node 34817 (Herald of the Dreamer) in campaign & endgame."""
    # Rejected without node 34817.
    assert (
        sim.resolve_campaign_skill_bar_config(2, herald_mode="chayula", use_wind_dancer=False, spirit_avail=0) is None
    )
    assert (
        sim.resolve_campaign_skill_bar_config(
            2, herald_mode="chayula", use_wind_dancer=False, spirit_avail=30, asc_nodes=["9994", "25434", "23587"]
        )
        is None
    )
    inv_late = _load_saved_tier("late")
    inv_late["ascendancy"] = "invoker"
    inv_late["asc_nodes"] = ["9994", "23415", "8143"]
    inv_late["asc_overrides"] = {"use_grace": True}
    inv_late["herald_mode"] = "chayula"
    assert opt._eval_endgame_record_on_tmap(inv_late, "late", None, detailed=False, skip_diagnostics=True) is None

    # Allowed with node 34817 at 0 Spirit.
    cb = sim.resolve_campaign_skill_bar_config(
        2, herald_mode="chayula", use_wind_dancer=False, spirit_avail=0, asc_nodes=["74", "32771", "34817"]
    )
    assert cb is not None
    assert cb["herald_mode"] == "chayula"
    names = [e[0] for e in cb["skill_entries"]]
    assert "Herald of Chayula" in names
    assert "Herald of Ice" not in names


def test_fists_all_skill_quality_affects_multiple_skills() -> None:
    """Item #12 & R2 #6: Fists of Stone '+% Quality of all Skills' changes observed sim outputs across skills."""
    rec_q = _martial_base_rec("late", preset="fists_extra_qual_res")
    rec_q["use_ghost_dance"] = True
    rec_q["use_wind_dancer"] = False
    rec_q["extra_spirit_buff"] = "attrition"
    rec_0 = _martial_base_rec("late", preset="fists_lowlife_dr_crit")
    rec_0["use_ghost_dance"] = True
    rec_0["use_wind_dancer"] = False
    rec_0["extra_spirit_buff"] = "attrition"

    r_q = opt._eval_endgame_record_on_tmap(rec_q, "late", None, detailed=True, skip_diagnostics=True)
    r_0 = opt._eval_endgame_record_on_tmap(rec_0, "late", None, detailed=True, skip_diagnostics=True)
    assert r_q is not None and r_0 is not None
    dq, d0 = r_q["monk_open_diag"], r_0["monk_open_diag"]
    assert dq["fists_all_skill_qual"] == 11 and d0["fists_all_skill_qual"] == 0
    # Ghost Dance 30 Spirit at (20+11)% inc res eff saves 2 Spirit (23 vs 25).
    assert r_q["spirit"]["used"] == r_0["spirit"]["used"] - 2
    # Herald of Ice radius (+0.02m/Q), Herald of Thunder bolts (+0.1/Q), Attrition cull stacks (-0.25/Q).
    assert dq["r_hoi_m"] > d0["r_hoi_m"]
    assert dq["hot_bolts_per_kill"] == 6.0 and d0["hot_bolts_per_kill"] == 5.0
    assert dq["attrition_cull_s"] == 24.0 and d0["attrition_cull_s"] == 26.0


def test_hollow_resonance_rate_derived_from_cooldown_bucket() -> None:
    """Item #13: Hollow Resonance trigger rate comes from 0.50s CD / 3 stored uses, not an unsourced x2.0."""
    rec = _martial_base_rec("late")
    r = opt._eval_endgame_record_on_tmap(rec, "late", None, detailed=True, skip_diagnostics=True)
    assert r is not None
    rate = float(r["monk_open_diag"]["hollow_resonance_rate_s"])
    assert 0.0 < rate <= 2.5  # Capped near 1 / 0.50s = 2.0/s (with tiny CDR/initial stored-use margin)


def test_passes_endgame_ascendancy_policy_no_dead_branch() -> None:
    """Item #14: empty or disconnected records are rejected by passes_endgame_ascendancy_policy."""
    assert opt.passes_endgame_ascendancy_policy(None) is False
    assert opt.passes_endgame_ascendancy_policy({}) is False
    assert opt.passes_endgame_ascendancy_policy({"ascendancy": "martial_artist"}) is True
    assert opt.passes_endgame_ascendancy_policy({"asc_nodes": ["9994", "64031"]}) is False


def test_kept_herald_gate_enforced_while_heralds_remain_optional() -> None:
    """R2 #1: Heralds are optional, but any kept Herald (including Chayula alongside another Herald) must pass."""
    for tk in ("early", "mid", "late"):
        rec = _load_saved_tier(tk)
        rec["herald_mode"] = "thunder"
        r_th = opt._eval_endgame_record_on_tmap(rec, tk, None, detailed=True, skip_diagnostics=True)
        if r_th is not None and not opt.passes_flashy_herald_gate(r_th):
            assert opt.passes_endgame_acceptance(r_th, tk) is False, f"{tk} failing Thunder must not pass acceptance"

        rec_none = _load_saved_tier(tk)
        rec_none["herald_mode"] = "none"
        r_none = opt._eval_endgame_record_on_tmap(rec_none, tk, None, detailed=True, skip_diagnostics=True)
        if r_none is not None and opt.passes_hard_acceptance(r_none, tk):
            assert opt.passes_kept_herald_gate(r_none) is True
            assert opt.passes_endgame_acceptance(r_none, tk) is True

    # Herald of Chayula is checked independently when another (passing) Herald is also equipped: start from the
    # first shipped endgame tier whose kept Herald passes the flashy gate on its own.
    r_ice = None
    for tk in ("chase", "late", "mid", "early"):
        rec_kept = _load_saved_tier(tk)
        if str(rec_kept.get("herald_mode") or "none") == "none":
            continue
        r_kept = opt._eval_endgame_record_on_tmap(
            rec_kept, tk, rec_kept.get("travel_map"), detailed=True, skip_diagnostics=True
        )
        if r_kept is not None and opt.passes_flashy_herald_gate(r_kept):
            r_ice = r_kept
            break
    if r_ice is None:
        # When all shipped tiers genuinely choose herald_mode='none', evaluate the pinned passing Herald of Ice fixture.
        fx_path = Path(__file__).resolve().parent / "fixtures" / "monk_chase_herald_ice_embitter.json"
        rec_fx = json.loads(fx_path.read_text(encoding="utf-8"))
        rec_fx["shroud_gem_lv_cap"] = 1
        r_ice = opt._eval_endgame_record_on_tmap(
            rec_fx, "chase", rec_fx.get("travel_map"), detailed=True, skip_diagnostics=True
        )
    assert r_ice is not None and opt.passes_flashy_herald_gate(r_ice) is True
    r_both_fail_hoc = copy.deepcopy(r_ice)
    r_both_fail_hoc["herald_of_chayula_active"] = True
    r_both_fail_hoc["clear_packs_with_chayula_damage"] = 0
    r_both_fail_hoc["clear_2x_packs_with_chayula_damage"] = 0
    r_both_fail_hoc["clear_damaging_chayula_explosions"] = 0
    r_both_fail_hoc["clear_chayula_explosions"] = 0
    assert opt.passes_flashy_herald_gate(r_both_fail_hoc) is False
    assert opt.passes_endgame_acceptance(r_both_fail_hoc, "late") is False

    # Campaign replay rejects a failing kept Herald while permitting herald_mode='none'.
    doc = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    v8 = copy.deepcopy(doc["v8_2_nested"])
    tmaps = builder.plan_10stage_travel_maps_for_results(v8)
    lesson = str(v8["early"].get("karui_lesson") or "kaom")
    m4 = copy.deepcopy(v8["campaign_stage_meta"]["4"])
    m4_ash = {**m4, "herald_mode": "ash"}
    r4_ash = opt.evaluate_campaign_links(4, m4_ash, v8["campaign_nodes"]["4"], tmaps[4], lesson)
    if r4_ash is not None and not opt.passes_campaign_flashy_herald_gate(r4_ash, require_herald=False):
        assert opt.replay_campaign_clear(4, m4_ash, v8["campaign_nodes"]["4"], tmaps[4], lesson) is None
    m4_none = {**m4, "herald_mode": "none"}
    r4_none = opt.evaluate_campaign_links(4, m4_none, v8["campaign_nodes"]["4"], tmaps[4], lesson)
    if (
        r4_none is not None
        and r4_none["sustain_ok"]
        and r4_none["steady_no_flask_sustain_ok"]
        and not (r4_none["clear_packs_failed"] or r4_none["clear_tough_pack_failed"])
    ):
        assert opt.replay_campaign_clear(4, m4_none, v8["campaign_nodes"]["4"], tmaps[4], lesson) is not None


def test_production_campaign_replays_preserve_clear_mode_bon_and_karui() -> None:
    """R2 #2: evaluate_incumbent_snapshot reuses evaluate_campaign_links (preserving clear_skill_mode, bon_supports, karui_lesson)."""
    doc = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    v8 = copy.deepcopy(doc["v8_2_nested"])
    v8["early"]["karui_lesson"] = "rakiata"
    m4 = v8["campaign_stage_meta"]["4"]
    m4["clear_skill_mode"] = "shadow_assault"
    m4["sa_supports"] = ["Cold Attunement" if s == "Concentrated Area" else s for s in m4["sa_supports"]]
    m4["bon_supports"] = []
    tmaps = builder.plan_10stage_travel_maps_for_results(v8)
    cc_r = sim.normalize_campaign_choices(
        {**sim.campaign_choices_to_dict(builder.resolve_pack_campaign_choices(v8)), "karui_lesson": "rakiata"},
        karui_lesson="rakiata",
    )
    expected = opt.evaluate_campaign_links(
        4, m4, v8["campaign_nodes"]["4"], tmaps[4], "rakiata", enforce_sustain=False, campaign_choices=cc_r
    )
    assert expected is not None
    snap = opt.evaluate_incumbent_snapshot(v8)
    assert snap["act_4"]["valid"] is True
    assert snap["act_4"]["score"] == pytest.approx(float(expected["score"]), abs=1e-4)


def test_prescreen_fallback_keeps_non_grace_classes_and_no_assumed_grace() -> None:
    """R2 #5: pre-screen neutral fallback keeps Chayula & Martial Artist on shipped Late; _record_uses_grace never assumes Grace."""
    assert opt._record_uses_grace({"ascendancy": "acolyte_of_chayula", "asc_overrides": {}}) is False
    assert opt._record_uses_grace({"ascendancy": "martial_artist", "asc_overrides": {}}) is False
    assert opt._record_uses_grace({"asc_overrides": {"chayula_waking_dream": True}}) is False
    assert opt._record_uses_grace({"asc_overrides": {"use_grace": False}}) is False
    assert opt._record_uses_grace({"asc_nodes": ["9994", "23415", "8143"]}) is True

    late = _load_saved_tier("late")
    pool = opt.get_monk_ascendancies(include_all_monk=True)
    # Build a 9-entry subset (3 Invoker + 3 Chayula + 3 Martial) so pre-screen runs quickly and must invoke fallback.
    inv_3 = [
        a
        for a in pool
        if a.get("ascendancy", "invoker") == "invoker" and (a.get("asc_overrides") or {}).get("use_grace")
    ][:3]
    cha_3 = [
        a
        for a in pool
        if a.get("ascendancy") == "acolyte_of_chayula" and (a.get("asc_overrides") or {}).get("chayula_gift")
    ][:3]
    mar_3 = [
        a
        for a in pool
        if a.get("ascendancy") == "martial_artist" and (a.get("asc_overrides") or {}).get("martial_stonefist")
    ][:3]
    subset = inv_3 + cha_3 + mar_3
    cached_eval = opt._make_cached_polish_eval("late")
    shortlist = opt.prescreen_polish_ascendancies(late, "late", subset, cached_eval, top_overall=3, top_per_class=1)
    classes = {str(a.get("ascendancy") or sim.infer_ascendancy_from_nodes(a["asc_nodes"])) for a in shortlist}
    assert "acolyte_of_chayula" in classes
    assert "martial_artist" in classes
