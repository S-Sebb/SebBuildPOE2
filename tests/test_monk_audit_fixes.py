"""Unit tests for the 13 Priority-1 Monk interaction audit fixes + Volatile Shades spatial/honest-gate fixes."""

from __future__ import annotations

import copy
import dataclasses
import json

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.invoker import builder as inv_b
from sebbuild_poe2.invoker import fun_comfort_select as fcs
from sebbuild_poe2.invoker import items as inv_it
from sebbuild_poe2.invoker import items_base as dit
from sebbuild_poe2.invoker import optimizer as inv_opt
from sebbuild_poe2.invoker import sim as v7sim


def _load_stage_rec(tier: str) -> tuple[dict, dict[str, str]]:
    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(doc)
    st = {"early": 7, "mid": 8, "late": 9, "chase": 10}[tier]
    return copy.deepcopy(doc[tier]), tmaps[st]


def test_temporalis_and_nightwalker_local_es_key_aggregated() -> None:
    """Fix #1: Temporalis and Nightwalker populate computed_local['es'] so aggregate_dagger_loadout keeps their ES."""
    temp = inv_it.make_temporalis("chase")
    nw = inv_it.make_nightwalker("late")
    assert "es" in temp.computed_local and "energy_shield" not in temp.computed_local
    assert "es" in nw.computed_local and "energy_shield" not in nw.computed_local
    assert temp.computed_local["es"] > 300.0
    assert nw.computed_local["es"] == pytest.approx(38.4)

    # Verify full loadout aggregation preserves Temporalis & Nightwalker local ES (not silently dropped to 0.0).
    lo_temp = inv_it.build_v7_dagger_loadout("chase", body_mode="temporalis")
    lo_nw = inv_it.build_v7_dagger_loadout("late", boots_mode="nightwalker")
    agg_t = dit.aggregate_dagger_loadout(lo_temp, lead_me_through_grace=False)
    agg_n = dit.aggregate_dagger_loadout(lo_nw, lead_me_through_grace=False)
    assert agg_t["body_local_es"] == pytest.approx(temp.computed_local["es"])
    lo_nw_zero = [
        dataclasses.replace(it, computed_local={**it.computed_local, "es": 0.0}) if it.slot == "Boots1" else it
        for it in lo_nw
    ]
    agg_n0 = dit.aggregate_dagger_loadout(lo_nw_zero, lead_me_through_grace=False)
    assert agg_n["gear_local_es"] - agg_n0["gear_local_es"] == pytest.approx(38.4)


def test_apply_helm_quipolatl_flow_strips_iron_rune_es_and_adds_cdr_dur() -> None:
    """Fix #2: _apply_helm_quipolatl_flow strips the replaced Iron Rune's exact additive local %ES."""
    for tier in ("late", "chase"):
        loadout = inv_it.build_v7_dagger_loadout(tier)
        helm = next(it for it in loadout if it.slot == "Helm1")
        stripped = im.finalize_item(dataclasses.replace(helm, augments=[]))
        q_helm = inv_it._apply_helm_quipolatl_flow(helm)
        assert q_helm.augments == ["Quipolatl's Soul Core of Flow"]
        assert "energy_shield" not in q_helm.computed_local
        assert q_helm.computed_local["es"] == pytest.approx(stripped.computed_local["es"])
        assert q_helm.computed_local["es"] < helm.computed_local["es"]
        assert q_helm.computed_global["cdr_inc"] == pytest.approx(helm.computed_global.get("cdr_inc", 0.0) + 8.0)
        assert q_helm.computed_global["skill_dur_inc"] == pytest.approx(
            helm.computed_global.get("skill_dur_inc", 0.0) + 8.0
        )


def test_herald_of_blood_no_gemling_alt_quality_phys_bonus() -> None:
    """Fix #3: Non-Gemling Herald of Blood does not grant Gemling alt-quality +20% increased Physical damage."""
    rec, tmap = _load_stage_rec("late")
    base_kw = {
        "weapon_style": "phys",
        "use_blink": False,
        "use_blasphemy_curse": False,
        "blasphemy_curse": None,
        "extra_spirit_buff": "none",
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "use_her_decl": False,
        "use_whirling_blades": False,
        "use_wb_glory_battery": False,
        "use_blade_vortex": False,
        "use_withering_presence": False,
        "ring_original_sin": False,
        "belt_cowards_legacy": False,
        "gear_suffix_profile": "balanced+dex_gloves",
        "clear_skill_mode": "blade_of_night",
    }
    r_none = inv_opt._eval_endgame_record_on_tmap(
        {**rec, **base_kw, "herald_mode": "none"}, "late", tmap, detailed=True, skip_diagnostics=True
    )
    r_blood = inv_opt._eval_endgame_record_on_tmap(
        {**rec, **base_kw, "herald_mode": "blood"}, "late", tmap, detailed=True, skip_diagnostics=True
    )
    assert r_none is not None and r_blood is not None
    assert r_blood["offense"]["sustained_boss_dps"] == r_none["offense"]["sustained_boss_dps"]


def test_archon_of_chayula_forced_zero_quality_in_sim_and_builder() -> None:
    """Fix #4: Ascendancy-granted Archon of Chayula is capped at 0% quality in sim and builder XML."""
    rec, tmap = _load_stage_rec("late")
    ascs = {a["key"]: a for a in inv_opt.get_monk_ascendancies(include_all_monk=True)}
    ch_key = next(k for k in ascs if "archon" in k)
    ch = ascs[ch_key]
    base = {
        **rec,
        "ascendancy": "acolyte_of_chayula",
        "ascendancy_key": ch_key,
        "asc_nodes": list(ch["asc_nodes"]),
        "asc_overrides": dict(ch["asc_overrides"]),
        "use_blink": False,
        "use_blasphemy_curse": False,
        "blasphemy_curse": None,
        "extra_spirit_buff": "none",
        "herald_mode": "none",
        "meta_trigger_mode": "none",
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "use_mana_remnants": False,
    }
    r0 = inv_opt._eval_endgame_record_on_tmap(
        {**base, "archon_quality": 0}, "late", tmap, detailed=True, skip_diagnostics=True
    )
    r20 = inv_opt._eval_endgame_record_on_tmap(
        {**base, "archon_quality": 20}, "late", tmap, detailed=True, skip_diagnostics=True
    )
    assert r0 is not None and r20 is not None
    assert r0["archon_quality"] == 0
    assert r20["archon_quality"] == 0
    assert r0["monk_open_diag"]["archon_more_pc_pct"] == r20["monk_open_diag"]["archon_more_pc_pct"]
    assert r0["offense"]["sustained_boss_dps"] == r20["offense"]["sustained_boss_dps"]
    assert "Archon of Chayula" in inv_b._ASC_ZERO_Q_SKILLS


def test_comet_choir_and_campaign_hoc_use_real_tree_crit_keys() -> None:
    """Fix #5: Comet, Choir of the Storm, and campaign Herald of Chayula read crit_chance_inc / crit_multi."""
    rec, tmap = _load_stage_rec("late")
    # Pick an unallocated notable that grants crit_multi and test delta on Comet & Choir.
    base_nodes = [str(n) for n in rec["nodes"]]
    extra_crit_nid = next(
        nid for nid, st in v7sim.V7_NODE_STATS.items() if nid not in base_nodes and st.get("crit_multi", 0.0) >= 20.0
    )

    coc_patch = {
        "ascendancy": "invoker",
        "asc_nodes": ["9994", "23415", "8143"],
        "asc_overrides": {"use_grace": True},
        "itb_supports": [],
        "archon_supports": [],
        "use_withering_presence": False,
        "use_blade_vortex": False,
        "clear_skill_mode": "shadow_assault",
        "amulet_mode": "amber",
        "use_solar_amulet": False,
        "meta_trigger_mode": "coc_comet",
        "use_blink": False,
        "use_blasphemy_curse": False,
        "blasphemy_curse": None,
        "extra_spirit_buff": "none",
        "herald_mode": "none",
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "use_lavianga": True,
        "precision_tier": 0,
        "clarity_tier": 2,
    }
    r_coc_a = inv_opt._eval_endgame_record_on_tmap(
        {**rec, **coc_patch}, "late", None, detailed=True, skip_diagnostics=True
    )
    r_coc_b = inv_opt._eval_endgame_record_on_tmap(
        {**rec, **coc_patch, "nodes": base_nodes + [extra_crit_nid], "jewel_base_nodes": base_nodes + [extra_crit_nid]},
        "late",
        None,
        detailed=True,
        skip_diagnostics=True,
    )
    assert r_coc_a is not None and r_coc_b is not None
    assert r_coc_a["monk_open_diag"]["meta_comet_boss_dps"] > 0.0
    assert r_coc_b["monk_open_diag"]["meta_comet_boss_dps"] / max(1e-9, r_coc_b["meta_comet_triggers_s"]) > r_coc_a[
        "monk_open_diag"
    ]["meta_comet_boss_dps"] / max(1e-9, r_coc_a["meta_comet_triggers_s"])

    choir_patch = {
        "amulet_mode": "choir_of_the_storm",
        "use_blink": False,
        "use_blasphemy_curse": False,
        "blasphemy_curse": None,
        "extra_spirit_buff": "none",
        "herald_mode": "none",
        "meta_trigger_mode": "none",
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "use_mana_remnants": False,
        "use_whirling_blades": False,
        "use_wb_glory_battery": False,
        "use_blade_vortex": False,
        "use_withering_presence": False,
        "ring_original_sin": False,
        "belt_cowards_legacy": False,
        "gear_suffix_profile": "balanced+dex_gloves",
        "clear_skill_mode": "blade_of_night",
    }
    r_ch_a = inv_opt._eval_endgame_record_on_tmap(
        {**rec, **choir_patch}, "late", tmap, detailed=True, skip_diagnostics=True
    )
    r_ch_b = inv_opt._eval_endgame_record_on_tmap(
        {
            **rec,
            **choir_patch,
            "nodes": base_nodes + [extra_crit_nid],
            "jewel_base_nodes": base_nodes + [extra_crit_nid],
        },
        "late",
        tmap,
        detailed=True,
        skip_diagnostics=True,
    )
    assert r_ch_a is not None and r_ch_b is not None
    assert r_ch_b["choir_bolt_dps"] > r_ch_a["choir_bolt_dps"] > 0.0


def test_coc_coea_energy_scales_by_gem_level() -> None:
    """Fix #6: CoC/CoEA energy_generated_+% scales by actual legal gem level (3*(lv-1)) rather than fixed 57%."""
    rec, _tmap = _load_stage_rec("late")
    common = {
        "ascendancy": "invoker",
        "asc_nodes": ["9994", "23415", "8143"],
        "asc_overrides": {"use_grace": True},
        "itb_supports": [],
        "archon_supports": [],
        "use_withering_presence": False,
        "use_blade_vortex": False,
        "clear_skill_mode": "shadow_assault",
        "amulet_mode": "amber",
        "use_solar_amulet": False,
        "meta_trigger_mode": "coc_comet",
        "use_blink": False,
        "use_blasphemy_curse": False,
        "blasphemy_curse": None,
        "extra_spirit_buff": "none",
        "herald_mode": "none",
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "use_lavianga": True,
        "precision_tier": 0,
        "clarity_tier": 2,
        "gear_suffix_profile": "dual_leech_regen",
        "amulet_anoint": "Celestial Concoction",
    }
    r_lv14 = inv_opt._eval_endgame_record_on_tmap(
        {**rec, **common, "utility_gem_lv_cap": 14}, "late", None, detailed=True, skip_diagnostics=True
    )
    r_lv19 = inv_opt._eval_endgame_record_on_tmap(
        {**rec, **common, "utility_gem_lv_cap": 19}, "late", None, detailed=True, skip_diagnostics=True
    )
    assert r_lv14 is not None and r_lv19 is not None
    assert r_lv19["meta_comet_triggers_s"] > r_lv14["meta_comet_triggers_s"] > 0.0


def test_everlasting_gaze_requires_cold_spell_not_attack_ee() -> None:
    """Fix #7: Everlasting Gaze Blessing of Lunaris triggers strictly on Cold Spells, never on Attack-tagged EE."""
    rec, _tmap = _load_stage_rec("late")
    rec.pop("travel_map", None)
    ascs = {a["key"]: a for a in inv_opt.get_monk_ascendancies(include_all_monk=True)}
    ee_key = "asc_blizzard_ee_grace_sunder"
    ee_spec = ascs[ee_key]
    sa_coc = ["Efficiency II", "Close Combat II", "Elemental Armament II", "Overabundance II", "Concentrated Area"]
    base = {
        **rec,
        "ascendancy": "invoker",
        "ascendancy_key": ee_key,
        "asc_nodes": list(ee_spec["asc_nodes"]),
        "asc_overrides": dict(ee_spec["asc_overrides"]),
        "amulet_mode": "everlasting_gaze",
        "use_solar_amulet": False,
        "gear_suffix_profile": "balanced+dex_gloves",
        "amulet_anoint": "Celestial Concoction",
        "sa_supports_override": sa_coc,
        "supports_list": sa_coc,
        "use_blink": False,
        "use_blasphemy_curse": False,
        "blasphemy_curse": None,
        "extra_spirit_buff": "none",
        "herald_mode": "none",
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "use_lavianga": True,
        "use_whirling_blades": False,
        "use_blade_vortex": False,
        "use_withering_presence": False,
        "use_mana_remnants": False,
        "ring_original_sin": False,
    }
    r_ee_only = inv_opt._eval_endgame_record_on_tmap(
        {**base, "meta_trigger_mode": "none"}, "late", None, detailed=True, skip_diagnostics=True
    )
    r_with_comet = inv_opt._eval_endgame_record_on_tmap(
        {**base, "meta_trigger_mode": "coc_comet", "precision_tier": 0, "clarity_tier": 2},
        "late",
        None,
        detailed=True,
        skip_diagnostics=True,
    )
    assert r_ee_only is not None and r_with_comet is not None
    assert r_ee_only["offense"]["ee_boss_dps"] > 0.0
    assert r_ee_only["everlasting_moonbeams_active"] is False
    assert r_with_comet["meta_comet_triggers_s"] > 0.0
    assert r_with_comet["everlasting_moonbeams_active"] is True


def test_cooldowns_routed_through_effective_skill_cd() -> None:
    """Fix #8: Quipolatl's Flow (+8% gear CDR) and Temporalis (-1.5s flat CD) apply to Hollow Focus & Hollow Resonance."""
    rec, _ = _load_stage_rec("chase")
    ascs = {a["key"]: a for a in inv_opt.get_monk_ascendancies(include_all_monk=True)}
    ma_key = next(
        k
        for k, a in ascs.items()
        if a["ascendancy"] == "martial_artist" and "19370" in a["asc_nodes"] and "17356" in a["asc_nodes"]
    )
    ma = ascs[ma_key]
    base = {
        **rec,
        "ascendancy": "martial_artist",
        "ascendancy_key": ma_key,
        "asc_nodes": list(ma["asc_nodes"]),
        "asc_overrides": dict(ma["asc_overrides"]),
        "use_blink": False,
        "use_blasphemy_curse": False,
        "blasphemy_curse": None,
        "extra_spirit_buff": "none",
        "herald_mode": "none",
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "boots_mode": "rare",
        "belt_mode": "default",
        "amulet_mode": "solar",
        "use_solar_amulet": True,
        "use_belmunds_bane": False,
        "use_mana_remnants": False,
        "use_whirling_blades": False,
        "use_wb_glory_battery": False,
        "use_blade_vortex": False,
        "use_withering_presence": False,
        "ring_original_sin": False,
        "belt_cowards_legacy": False,
        "gear_suffix_profile": "balanced+dex_gloves",
        "clear_skill_mode": "blade_of_night",
        "clarity_tier": 1,
        "precision_tier": 0,
    }
    r_rare = inv_opt._eval_endgame_record_on_tmap(
        {**base, "body_mode_override": "rare_garb", "rune_profile": "default"},
        "chase",
        None,
        detailed=True,
        skip_diagnostics=True,
    )
    r_temp = inv_opt._eval_endgame_record_on_tmap(
        {**base, "body_mode_override": "temporalis", "rune_profile": "flow"},
        "chase",
        None,
        detailed=True,
        skip_diagnostics=True,
    )
    assert r_rare is not None and r_temp is not None
    # Temporalis -1.50s flat CD + Quipolatl +8% CDR dramatically accelerates Hollow Focus (2.05s -> 0.55s) and Hollow Resonance!
    assert r_temp["monk_open_diag"]["hollow_focus_dps"] > r_rare["monk_open_diag"]["hollow_focus_dps"] * 2.0
    assert r_temp["monk_open_diag"]["hollow_resonance_rate_s"] > r_rare["monk_open_diag"]["hollow_resonance_rate_s"]


def test_ee_rakiata_profile_applies_resistance_inversion(monkeypatch: pytest.MonkeyPatch) -> None:
    """R3 Blocker #1: Rakiata's Flow inverts boss Ele Res on EMPOWERED EE hits only, NOT unempowered EE hits."""
    rec, tmap = _load_stage_rec("late")
    ascs = {a["key"]: a for a in inv_opt.get_monk_ascendancies(include_all_monk=True)}
    ee_spec = ascs["asc_blizzard_ee_grace_sunder"]
    base_kw_rec = {
        **rec,
        "ascendancy": "invoker",
        "ascendancy_key": ee_spec["key"],
        "asc_nodes": list(ee_spec["asc_nodes"]),
        "asc_overrides": {**ee_spec["asc_overrides"], "use_sunder": False},
        "use_blink": False,
        "use_blasphemy_curse": False,
        "blasphemy_curse": None,
        "extra_spirit_buff": "none",
        "herald_mode": "none",
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "use_mana_remnants": False,
        "utility_supports": {**dict(rec.get("utility_supports") or {}), "whispers_cast_mode": "on_cooldown"},
    }
    nodes, kw_base = inv_opt._canonical_endgame_eval_kwargs(
        base_kw_rec,
        "late",
        travel_map=tmap,
        detailed=True,
        skip_diagnostics=True,
    )
    kw_emp = {**kw_base, "boss_enemy_power": 20}
    kw_unemp = {**kw_base, "boss_enemy_power": 0}
    # 1. Empowered EE (Whispers active): Rakiata's Flow strictly raises ee_boss_dps (Python AND C++ parity!).
    r_emp_rak = v7sim.eval_v7_build(nodes, **{**kw_emp, "ee_support_profile": "ee_rakiata_5link"})
    # 2. Unempowered EE (no Whispers): Rakiata's Flow MUST NOT invert resistance!
    r_unemp_rak = v7sim.eval_v7_build(nodes, **{**kw_unemp, "ee_support_profile": "ee_rakiata_5link"})
    monkeypatch.setenv("SEBBUILD_NO_INVOKER_ACCEL", "1")
    monkeypatch.setattr(v7sim._inv_accel, "_ACCEL_TRIED", False)
    monkeypatch.setattr(v7sim._inv_accel, "_ACCEL_LIB", None)
    r_emp_rak_py = v7sim.eval_v7_build(nodes, **{**kw_emp, "ee_support_profile": "ee_rakiata_5link"})
    r_unemp_rak_py = v7sim.eval_v7_build(nodes, **{**kw_unemp, "ee_support_profile": "ee_rakiata_5link"})

    prof_no_rak = {**v7sim.EE_SUPPORT_PROFILES["ee_rakiata_5link"], "rakiata": False}
    monkeypatch.setitem(v7sim.EE_SUPPORT_PROFILES, "ee_rakiata_5link", prof_no_rak)
    r_emp_no_rak = v7sim.eval_v7_build(nodes, **{**kw_emp, "ee_support_profile": "ee_rakiata_5link"})
    r_unemp_no_rak = v7sim.eval_v7_build(nodes, **{**kw_unemp, "ee_support_profile": "ee_rakiata_5link"})

    assert r_emp_rak is not None and r_emp_no_rak is not None and r_emp_rak_py is not None
    assert r_unemp_rak is not None and r_unemp_no_rak is not None and r_unemp_rak_py is not None
    assert r_emp_rak["offense"]["ee_boss_dps"] > r_emp_no_rak["offense"]["ee_boss_dps"] > 0.0
    assert r_unemp_rak["offense"]["ee_boss_dps"] == pytest.approx(r_unemp_no_rak["offense"]["ee_boss_dps"], rel=1e-9)
    assert r_emp_rak["offense"]["ee_boss_dps"] == pytest.approx(r_emp_rak_py["offense"]["ee_boss_dps"], rel=1e-9)
    assert r_unemp_rak["offense"]["ee_boss_dps"] == pytest.approx(r_unemp_rak_py["offense"]["ee_boss_dps"], rel=1e-9)


def test_herald_embitter_converts_extra_damage_to_cold() -> None:
    """Fix #10: Embitter on a Herald converts non-Cold extra damage to Cold in _compute_herald_attack_hit."""
    rec, _tmap = _load_stage_rec("late")
    nodes, kw = inv_opt._canonical_endgame_eval_kwargs(
        {
            **rec,
            "amulet_mode": "solar",
            "use_solar_amulet": True,
            "herald_mode": "ice",
            "meta_trigger_mode": "none",
            "use_blink": False,
            "use_blasphemy_curse": False,
            "blasphemy_curse": None,
            "extra_spirit_buff": "elemental_conflux",
            "use_wind_dancer": False,
            "use_ghost_dance": False,
            "use_whirling_blades": False,
            "use_wb_glory_battery": False,
            "use_blade_vortex": False,
            "use_withering_presence": False,
            "use_mana_remnants": False,
            "ring_original_sin": False,
            "belt_cowards_legacy": False,
            "gear_suffix_profile": "balanced+dex_gloves",
            "clear_skill_mode": "blade_of_night",
            "clarity_tier": 0,
            "precision_tier": 0,
        },
        "late",
        travel_map=None,
        detailed=True,
        skip_diagnostics=True,
    )
    r_no_emb = v7sim.eval_v7_build(nodes, **kw, herald_supports_override=("Elemental Armament II",))
    r_emb = v7sim.eval_v7_build(nodes, **kw, herald_supports_override=("Elemental Armament II", "Embitter"))
    assert r_no_emb is not None and r_emb is not None
    # With Embitter converting Extra Lightning/Fire/Chaos to Cold, Herald of Ice hit changes cleanly (Cold scaling).
    assert r_emb["clearing"]["herald_ice_hit"] > 0.0
    assert r_emb["clearing"]["herald_ice_hit"] != r_no_emb["clearing"]["herald_ice_hit"]


def test_chase_spirit_grant_amulet_subtracts_exact_14_str() -> None:
    """Fix #11: Chase spirit-grant amulets subtract the full +14 Amber Amulet implicit Str (no +1 ghost Str)."""
    for mode in inv_it.CHASE_SPIRIT_GRANT_AMULET_MODES:
        am = inv_it.make_chase_spirit_grant_amulet(mode)
        assert am.computed_global.get("str", 0.0) == pytest.approx(0.0)


def test_build_bon_support_profile_includes_frozen_spite_default() -> None:
    """Fix #12: build_bon_support_profile always includes 'frozen_spite' in its returned flag dict."""
    p_def = v7sim.build_bon_support_profile(["Magnified Area II", "Close Combat II", "Efficiency II"], tier="early")
    p_fs = v7sim.build_bon_support_profile(
        ["Magnified Area II", "Close Combat II", "Efficiency II", "Frozen Spite"], tier="late"
    )
    assert p_def["frozen_spite"] is False
    assert p_fs["frozen_spite"] is True


def test_skill_dur_inc_applies_to_shade_durations() -> None:
    """Fix #13: Quipolatl's Flow (+8% skill_dur_inc) increases Shade duration and average active Shades."""
    rec, tmap = _load_stage_rec("late")
    oa_sups = ["Efficiency II", "Elemental Armament II", "Ice Bite II", "Overabundance II", "Concentrated Area"]
    base = {
        **rec,
        "use_blink": False,
        "use_blasphemy_curse": False,
        "blasphemy_curse": None,
        "extra_spirit_buff": "none",
        "herald_mode": "none",
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "use_whirling_blades": False,
        "use_wb_glory_battery": False,
        "use_blade_vortex": False,
        "use_withering_presence": False,
        "ring_original_sin": False,
        "belt_cowards_legacy": False,
        "gear_suffix_profile": "balanced+dex_gloves",
        "clear_skill_mode": "blade_of_night",
        "sa_supports_override": oa_sups,
        "supports_list": oa_sups,
        "supports": v7sim.canonical_sa_support_key(oa_sups, tier="late"),
    }
    r_def = inv_opt._eval_endgame_record_on_tmap(
        {**base, "rune_profile": "default"}, "late", tmap, detailed=True, skip_diagnostics=True
    )
    r_quip = inv_opt._eval_endgame_record_on_tmap(
        {**base, "rune_profile": "flow"}, "late", tmap, detailed=True, skip_diagnostics=True
    )
    assert r_def is not None and r_quip is not None
    # Quipolatl's Soul Core of Flow adds +8% Skill Effect Duration directly into shade_dur_s!
    assert r_quip["offense"]["shade_dur_s"] > r_def["offense"]["shade_dur_s"]


def test_volatile_shades_spatial_at_pack_and_honest_clear_share_gate() -> None:
    """Volatile Shades spatial at_pack + honest clear damage share gate reject off-pack / spread-only credit."""
    rec, tmap = _load_stage_rec("late")
    r_shroud_only = inv_opt._eval_endgame_record_on_tmap(
        {
            **rec,
            "use_volatile_shades": True,
            "sa_supports_override": [
                "Efficiency II",
                "Embitter",
                "Ice Bite II",
                "Rapid Attacks II",
                "Concentrated Area",
            ],
            "supports_list": [
                "Efficiency II",
                "Embitter",
                "Ice Bite II",
                "Rapid Attacks II",
                "Concentrated Area",
            ],
            "supports": v7sim.canonical_sa_support_key(
                ["Efficiency II", "Embitter", "Ice Bite II", "Rapid Attacks II", "Concentrated Area"],
                tier="late",
            ),
        },
        "late",
        tmap,
        detailed=True,
        skip_diagnostics=True,
    )
    assert r_shroud_only is not None
    assert r_shroud_only["volatile_shades_clear_share_pct"] < v7sim.VOLATILE_SHADES_MIN_CLEAR_SHARE_PCT
    assert "volatile_shades" not in r_shroud_only["flashiness_sources"]
    m = fcs.extract_fun_comfort_metrics(r_shroud_only, "late")
    assert "volatile_shades" not in m.verified_flashy_visual_sources
    assert "volatile_shades" not in m.verified_auto_trigger_sources
    assert "volatile_shades" not in m.verified_other_fun_sources
    # On fast-clearing Chase packs (<=3 swings/pack), off-pack Shroud / Pack N-1 Shades never detonate on Pack N (0 procs).
    chase_rec, _chase_tmap = _load_stage_rec("chase")
    r_chase_shroud = inv_opt._eval_endgame_record_on_tmap(
        {
            **chase_rec,
            "clear_skill_mode": "blade_of_night",
            "use_whirling_blades": False,
            "use_wb_glory_battery": False,
            "use_blade_vortex": False,
            "bon_supports": [
                "Magnified Area II",
                "Close Combat II",
                "Rapid Attacks II",
                "Chaos Attunement",
                "Execute II",
            ],
            "bon_supports_override": [
                "Magnified Area II",
                "Close Combat II",
                "Rapid Attacks II",
                "Chaos Attunement",
                "Execute II",
            ],
            "use_volatile_shades": True,
        },
        "chase",
        None,
        detailed=True,
        skip_diagnostics=True,
    )
    assert r_chase_shroud is not None
    assert r_chase_shroud["volatile_shades_procs"] == 0
