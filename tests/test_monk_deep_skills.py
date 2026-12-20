"""Focused regression tests for Monk P0/P1 deep skills, ascendancies, public-meta uniques, and R3 fixes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sebbuild_poe2.core import fun_comfort as fc
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.invoker import _combat_accel as ca
from sebbuild_poe2.invoker import builder, items, sim
from sebbuild_poe2.invoker import fun_comfort_select as fcs
from sebbuild_poe2.invoker import optimizer as opt

ROOT = Path(__file__).resolve().parents[1]
RESULTS_JSON = ROOT / "data" / "results" / "invoker_results.json"


def _load_chase_rec() -> dict:
    data = json.loads(RESULTS_JSON.read_text(encoding="utf-8"))
    return dict(data["v8_2_nested"]["chase"])


def test_priority1_tables_decay_passives_and_legal_hoc_supports() -> None:
    # Verified live PoB2 v0.26.0 (`Skills/other.lua:27599` statSets[2] override): Explosion base crit = 14.0%.
    assert sim.HERALD_OF_CHAYULA_EXPLOSION_BASE_CRIT == pytest.approx(14.0)
    assert sim.HERALD_OF_CHAYULA_DECAY_TABLE[1] == pytest.approx(4.0)
    assert sim.HERALD_OF_CHAYULA_DECAY_TABLE[20] == pytest.approx(108.0)
    assert len(sim.WHIRLING_BLADES_AD_TABLE) >= 35
    assert len(sim.BLADE_VORTEX_AD_TABLE) >= 35
    assert len(sim.ETHEREAL_KNIVES_STEALTH_AD_TABLE) >= 35
    assert len(sim.SHADOW_EXTRACTION_AD_TABLE) >= 35

    # All 12 Decay passives parsed in V7_NODE_STATS (9x 17% small, Apostle of Decay 41%, Necrolyte 20% spread).
    decay_smalls = [nid for nid, st in sim.V7_NODE_STATS.items() if st.get("inc_decay") == 17.0]
    assert len(decay_smalls) == 9
    assert sim.V7_NODE_STATS["2226"]["inc_decay"] == pytest.approx(41.0)
    assert sim.V7_NODE_STATS["14799"]["necrolyte_decay_spread"] == pytest.approx(0.20)

    # Priority-1 GGPK check: SupportDecayPlayer requires SkillType.AppliesDecay which HeraldOfChayulaPlayer lacks.
    meta = gm.load_all_gem_meta()
    hoc_sb = meta["Herald of Chayula"].supported_by
    assert "decay" not in hoc_sb
    for legal_sup in ("Concentrated Area", "Chaos Attunement", "Supercritical", "Execute II", "Chaos Mastery"):
        assert legal_sup.lower() in hoc_sb


def test_perma_eclipse_whirling_blades_and_python_cpp_parity() -> None:
    chase = _load_chase_rec()
    cha_all = sim.enumerate_chayula_ascendancies()
    ma_all = sim.enumerate_martial_ascendancies()
    cha_nodes = next(t["asc_nodes"] for t in cha_all if {"34817", "59759", "18826", "41076"} <= set(t["asc_nodes"]))
    ma_nodes = next(t["asc_nodes"] for t in ma_all if {"41751", "61586", "51546", "1739"} <= set(t["asc_nodes"]))

    cases = [
        ("Base", {"use_wb_glory_battery": False}),
        ("PermaEclipse_WB", {"use_wb_glory_battery": True, "clear_skill_mode": "whirling_blades"}),
        (
            "Chayula_Decay_Keeper",
            {
                "ascendancy": "Acolyte of Chayula",
                "asc_nodes": list(cha_nodes),
                "asc_overrides": None,
                "herald_mode": "none",
                "use_wind_dancer": False,
                "use_ghost_dance": False,
                "use_her_decl": False,
                "extra_spirit_buff": "none",
                "boss_skill_mode": "chayula_decay_bv_wb",
                "clear_skill_mode": "whirling_blades",
                "use_wb_glory_battery": True,
                "use_blade_vortex": True,
                "use_ethereal_knives": True,
                "use_despair": True,
            },
        ),
        (
            "ComingCalamity_Eventide",
            {
                "body_mode_override": "coming_calamity",
                "amulet_mode": "eventide_petals",
                "use_solar_amulet": False,
                "use_wind_dancer": False,
                "use_her_decl": False,
                "extra_spirit_buff": "none",
                "use_wb_glory_battery": True,
            },
        ),
        (
            "Fidelio_Gloomform_ShadowExt",
            {
                "helm_mode_override": "fidelio",
                "body_mode_override": "gloomform",
                "use_her_decl": False,
                "extra_spirit_buff": "none",
                "use_shadow_extraction": True,
            },
        ),
        (
            "LegacyWinter_BV_MA_Hollow",
            {
                "ascendancy": "Martial Artist",
                "asc_nodes": list(ma_nodes),
                "asc_overrides": None,
                "herald_mode": "none",
                "use_wind_dancer": False,
                "use_ghost_dance": False,
                "use_her_decl": False,
                "extra_spirit_buff": "none",
                "rune_profile": "legacy_winters_bite",
                "boots_mode": "rare",
                "use_blade_vortex": True,
                "use_hollow_form": True,
            },
        ),
    ]

    results: dict[str, dict] = {}
    for label, ov in cases:
        rec = dict(chase)
        rec.update(ov)
        nodes, kw = opt._canonical_endgame_eval_kwargs(rec, "chase", detailed=True)
        ca._ACCEL_ENABLED = True
        r_cpp = sim.eval_v7_build(nodes, **kw)
        ca._ACCEL_ENABLED = False
        r_py = sim.eval_v7_build(nodes, **kw)
        ca._ACCEL_ENABLED = True
        assert r_cpp is not None and r_py is not None, f"{label} returned None"
        b_cpp, b_py = r_cpp["offense"]["sustained_boss_dps"], r_py["offense"]["sustained_boss_dps"]
        c_cpp, c_py = r_cpp["clearing"]["clear_dps"], r_py["clearing"]["clear_dps"]
        assert abs(b_cpp - b_py) / max(1.0, b_py) < 1e-9, f"Boss C++/Py mismatch on {label}"
        assert abs(c_cpp - c_py) / max(1.0, c_py) < 1e-9, f"Clear C++/Py mismatch on {label}"
        results[label] = r_cpp

    # Perma-Eclipse battery raises Eclipse uptime significantly (>50% vs <35% baseline).
    assert results["PermaEclipse_WB"]["offense"]["ecl_uptime_pct"] > results["Base"]["offense"]["ecl_uptime_pct"] + 25.0
    assert (
        results["PermaEclipse_WB"]["offense"]["sustained_boss_dps"] > results["Base"]["offense"]["sustained_boss_dps"]
    )

    # Fun metrics: visual-only manual skills (Whirling Blades, Blade Vortex, Dreamer's Path, Hollow Form)
    # must NEVER enter verified_auto_trigger_sources; auto-triggers (Fidelio, Midnight Zenith, Gloomform, Tri-Herald) do.
    m_cha = fcs.extract_fun_comfort_metrics(results["Chayula_Decay_Keeper"], "chase")
    assert "whirling_blades" in fc.resolve_visual_sources(m_cha)
    assert "blade_vortex" in fc.resolve_visual_sources(m_cha)
    assert "dreamers_path" in fc.resolve_visual_sources(m_cha)
    assert "whirling_blades" not in fc.resolve_auto_trigger_sources(m_cha)
    assert "blade_vortex" not in fc.resolve_auto_trigger_sources(m_cha)
    assert "dreamers_path_swap" in fc.resolve_other_fun_sources(m_cha)
    assert m_cha.has_fast_travel_skill and m_cha.travel_skill_cd_s <= 1.0

    m_cc = fcs.extract_fun_comfort_metrics(results["ComingCalamity_Eventide"], "chase")
    assert "midnight_zenith" in fc.resolve_auto_trigger_sources(m_cc)
    m_fg = fcs.extract_fun_comfort_metrics(results["Fidelio_Gloomform_ShadowExt"], "chase")
    assert "fidelio_curtain_call" in fc.resolve_auto_trigger_sources(m_fg)
    assert "gloomform_shadow_illusion" in fc.resolve_auto_trigger_sources(m_fg)
    m_ma = fcs.extract_fun_comfort_metrics(results["LegacyWinter_BV_MA_Hollow"], "chase")
    assert "hollow_form" in fc.resolve_visual_sources(m_ma)
    assert "hollow_form" not in fc.resolve_auto_trigger_sources(m_ma)
    assert "hollow_form_clones" in fc.resolve_other_fun_sources(m_ma)


def test_aldurs_legacy_limit1_mutual_exclusion() -> None:
    # Legacy of Winter's Bite is legal with rare boots, but forbidden with Legacy of Trampletoe (AldursLegacyLimit1).
    its_ok = items.build_v7_dagger_loadout("chase", rune_profile="legacy_winters_bite", boots_mode="rare")
    assert any("Legacy of Winter's Bite" in a for it in its_ok for a in it.augments)
    with pytest.raises(ValueError, match="AldursLegacyLimit1"):
        items.build_v7_dagger_loadout("chase", rune_profile="legacy_winters_bite", boots_mode="rare_legacy_trampletoe")


def test_coming_calamity_zero_spirit_triherald_and_pob_xml_export() -> None:
    chase = _load_chase_rec()
    cha_all = sim.enumerate_chayula_ascendancies()
    cha_nodes = next(t["asc_nodes"] for t in cha_all if {"34817", "59759", "18826", "41076"} <= set(t["asc_nodes"]))
    rec = dict(chase)
    rec.update(
        {
            "ascendancy": "Acolyte of Chayula",
            "asc_nodes": list(cha_nodes),
            "asc_overrides": None,
            "body_mode_override": "coming_calamity",
            "gear_suffix_profile": "balanced",
            "herald_mode": "ice",
            "use_wind_dancer": False,
            "use_ghost_dance": False,
            "use_her_decl": False,
            "extra_spirit_buff": "none",
            "boss_skill_mode": "chayula_decay_bv_wb",
            "clear_skill_mode": "whirling_blades",
            "use_wb_glory_battery": True,
            "use_blade_vortex": True,
            "use_ethereal_knives": True,
            "use_shadow_extraction": True,
        }
    )
    nodes, kw = opt._canonical_endgame_eval_kwargs(rec, "chase", detailed=True)
    res = sim.eval_v7_build(nodes, **kw)
    assert res is not None
    sbar = builder.stage_skill_bar(10, res_stage=res)
    skill_names = {sk for sk, _, _ in sbar}
    for expected in (
        "Whirling Blades",
        "Blade Vortex",
        "Ethereal Knives",
        "Shadow Extraction",
        "Herald of Chayula",
        "Herald of Ice",
        "Herald of Thunder",
        "Herald of Ash",
    ):
        assert expected in skill_names
    hoc_sups = next(sups for sk, sups, _ in sbar if sk == "Herald of Chayula")
    assert "Decay" not in hoc_sups
    assert "Chaos Mastery" in hoc_sups

    xml = se.build_pob2_xml_with_weapon_sets(
        [
            se.PobStageSpec(
                title="Deep Skills Export Test",
                char_level=97,
                class_id=10,
                ascend_class_id=3,
                nodes=sorted(set(nodes) | set(res["asc_nodes"]), key=int),
                skills=[se.PobSkillSpec(name=sk, supports=tuple(su), level=20, quality=0) for sk, su, _ in sbar],
            )
        ],
        class_name="Monk",
        ascend_class_name="Acolyte of Chayula",
        validate=False,
    )
    assert "SkillGemWhirlingBlades" in xml
    assert "SkillGemBladeVortex" in xml
    assert "SkillGemEtherealKnives" in xml
    assert "SkillGemShadowExtraction" in xml
    assert "SkillGemHeraldOfChayula" in xml


def test_saved_damage_optimum_ref_local_optimum_and_head_to_head_evidence() -> None:
    data = json.loads(RESULTS_JSON.read_text(encoding="utf-8"))
    se_map = (data.get("v8_2_nested") or {}).get("search_evidence") or data.get("search_evidence") or {}
    for tier in ("late", "chase"):
        ev = se_map[tier]
        ref_d = ev["damage_optimum_ref"]
        bd = ev["fun_comfort_breakdown"]
        h2h = ev.get("deep_skills_head_to_head") or {}
        assert bd["passes_floor"] is True
        assert bd["passes_fun_gate"] is True
        assert bd["boss_ratio"] >= 0.75
        assert bd["clear_ratio"] >= 0.75
        assert bd["criteria_met_count"] >= 5
        # Verify zero invisible-buff fun credit in saved breakdown
        all_fun_tokens = (
            set(bd.get("verified_flashy_visual_sources") or ())
            | set(bd.get("verified_auto_trigger_sources") or ())
            | set(bd.get("verified_other_fun_sources") or ())
        )
        assert not (
            all_fun_tokens & {"unbound_avatar", "mageblood", "archon_of_chayula", "into_the_breach", "hollow_focus"}
        )
        assert h2h.get("invoker_perma_eclipse") is not None
        assert h2h.get("invoker_standard_eclipse") is not None
        if tier == "chase":
            assert h2h.get("acolyte_of_decay") is not None
            assert h2h.get("legacy_winters_bite") is not None
        # Verify saved boss/clear reference champions match or beat all single-node legal tree swaps
        champ_recs = ref_d.get("champion_recs") or []
        assert len(champ_recs) == 2
        boss_ref = float(ref_d["boss_dps"])
        clear_ref = float(ref_d["clear_dps"])
        for champ_rec, ref_val, is_boss in (
            (champ_recs[0], boss_ref, True),
            (champ_recs[1], clear_ref, False),
        ):
            # Spot-check a deterministic sample of legal single-node swaps (incl. non-articulation cycle nodes & 4552->49320)
            moves = fcs._tree_swap_moves(champ_rec, include_cycle_nodes=True)
            sample = [m for m in moves if m[1] == "tree_4552_49320"] + moves[:: max(1, len(moves) // 25)]
            for _, _, patch in sample:
                trial = fcs._apply_joint_patch(champ_rec, patch)
                if trial is None:
                    continue
                nodes, kw = opt._canonical_endgame_eval_kwargs(trial, tier, detailed=True)
                r = sim.eval_v7_build(nodes, **kw)
                if r is None or not opt.passes_endgame_acceptance(r, tier):
                    continue
                if tier == "late":
                    aud = builder.audit_stage_budget_from_record("late", trial, res_stage=r)
                    if not aud.get("passes_whole_build_budget_gate"):
                        continue
                val = r["offense"]["sustained_boss_dps"] if is_boss else r["clearing"]["clear_dps"]
                assert val <= ref_val * 1.005, (
                    f"{tier} {'boss' if is_boss else 'clear'} ref {ref_val:.0f} beaten by legal swap {patch}: {val:.0f}"
                )
