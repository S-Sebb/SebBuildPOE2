"""Focused regression tests for Monk fairness fixes, Blink, and Blasphemy (PoE2 1.0)."""

from __future__ import annotations

import copy
import inspect
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import pytest

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.invoker import budget as inv_budget
from sebbuild_poe2.invoker import builder as inv_b
from sebbuild_poe2.invoker import optimizer as opt
from sebbuild_poe2.invoker import passive_search as inv_ps
from sebbuild_poe2.invoker import sim
from sebbuild_poe2.search import invoker_search

RESULTS_PATH = Path(__file__).resolve().parents[1] / "data" / "results" / "invoker_results.json"


def _load_tier(tier: str) -> dict:
    pack = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    return copy.deepcopy(pack["v8_2_nested"][tier])


def _herald_passing_res(mode: str, score: float = 200.0) -> dict:
    return {
        "tier": "chase",
        "herald_mode": mode,
        "score": score,
        "clear_avg_swings_per_pack": 2.0,
        "clear_freeze_margin_packs": 8,
        "clear_packs_with_herald_damage": 8,
        "clear_2x_packs_with_herald_damage": 8,
        "clear_2x_sustained": True,
        "clear_damaging_ice_explosions": 20,
        "clear_ash_explosions": 20,
        "clear_thunder_bolts": 20.0,
        "clear_blood_explosions": 20,
        "clear_shatters": 20,
        "clear_ash_overkills": 20,
        "clear_2x_damaging_ice_explosions": 20,
        "clear_2x_damaging_ash_explosions": 20,
        "clear_2x_thunder_bolts": 20.0,
        "clear_2x_damaging_blood_explosions": 20,
        "freeze_profile": {
            "ambush": {
                "buildup_at_lethal_damage": 1.2,
                "hp3_threshold3": 1.2,
                "weak_crit_buildup_at_double_threshold": 1.2,
            }
        },
        "freeze_stress": {
            "hp1_threshold1": {"sustained": True, "packs_with_non_rare_shatter": 8},
            "hp1_threshold2": {"sustained": True, "packs_with_non_rare_shatter": 8},
            "hp2_threshold2": {
                "sustained": True,
                "packs_with_non_rare_shatter": 8,
                "packs_with_herald_damage": 8,
                "damaging_ice_explosions": 20,
            },
        },
        "alternate_clear_2x": {
            "packs_cleared_frac": 1.0,
            "packs_with_grasp_or_herald": 8,
            "packs_with_herald_damage": 8,
            "mana_sustained": True,
        },
        "sustain": {"sustain_ok": True, "oom_events": 0},
        "defenses": {"pool": 25000, "pob_default_total_ehp_est": 250000},
        "flashiness_sources": [f"herald_{mode}"],
    }


def test_ranking_is_unified_and_herald_symmetric() -> None:
    """_endgame_rank_key defaults to raw score (include_flash_bonus=False) and treats all Heralds symmetrically."""
    assert not hasattr(opt, "HERALD_ICE_PREFERENCE_BONUS")
    for mode in ("ice", "ash", "thunder", "blood"):
        r = _herald_passing_res(mode, score=321.5)
        assert opt._endgame_rank_key(r, "chase") == (1, 1, 321.5)
        assert opt.compute_flashiness_bonus(r) == opt.compute_flashiness_bonus(_herald_passing_res("ash", score=321.5))

    r_ice = _herald_passing_res("ice", score=300.0)
    r_ash = _herald_passing_res("ash", score=300.0)
    assert opt._endgame_rank_key(r_ice, "chase", include_flash_bonus=True) == opt._endgame_rank_key(
        r_ash, "chase", include_flash_bonus=True
    )
    assert opt._endgame_rank_key(r_ice, "chase", include_flash_bonus=True)[2] > 300.0

    # invoker_search._rank_key has no Herald of Ice preference bonus
    s_ice = {"ok": True, "def": 0.0, "score": 300.0, "her_ok": True, "herald_mode": "ice"}
    s_ash = {"ok": True, "def": 0.0, "score": 300.0, "her_ok": True, "herald_mode": "ash"}
    assert invoker_search._rank_key(s_ice) == invoker_search._rank_key(s_ash)

    # passive_search.search_campaign_links sorts purely by score (no Ice bias)
    src = inspect.getsource(inv_ps.search_campaign_links)
    assert "key=lambda pair: pair[0]" in src


def test_record_uses_grace_does_not_default_true_for_empty_invoker() -> None:
    assert opt._record_uses_grace({"ascendancy": "invoker", "asc_nodes": [], "asc_overrides": {}}) is False
    assert opt._record_uses_grace({}) is False
    assert opt._record_uses_grace({"ascendancy": "invoker", "asc_overrides": {"use_grace": True}}) is True
    assert opt._record_uses_grace({"asc_nodes": ["9994", "8143"]}) is True
    assert opt._record_uses_grace({"asc_nodes": ["9994", "52448"], "asc_overrides": {"use_grace": True}}) is False
    assert opt._record_uses_grace({"ascendancy": "acolyte_of_chayula", "asc_nodes": []}) is False


def test_herald_modes_and_open_option_patches_and_prescreen() -> None:
    assert opt._herald_modes_for_asc(["9994", "52448"]) == ("none", "ice", "ash", "thunder", "blood")
    assert "chayula" in opt._herald_modes_for_asc(["74", "34817"])
    assert "chayula" in opt._herald_modes_for_asc([], {"chayula_herald_of_dreamer": True})

    cha_arch = {
        "ascendancy": "acolyte_of_chayula",
        "asc_nodes": ["74", "34567", "52395", "3781"],
        "asc_overrides": {
            "chayula_archon": True,
            "chayula_lucid_dreaming": True,
            "chayula_threads_of_chaos": True,
        },
        "archon_quality": 20,
    }
    full_keys = {k for p in opt._iter_monk_open_option_patches(cha_arch) for k in p}
    assert {"use_rune_of_renown", "archon_quality", "lucid_flame", "threads_of_chaos", "use_despair"} <= full_keys
    cls_keys = {k for p in opt._iter_monk_open_option_patches(cha_arch, class_only=True) for k in p}
    assert {"archon_quality", "lucid_flame", "threads_of_chaos", "use_despair", "use_rune_of_renown"} <= cls_keys
    assert "belt_cowards_legacy" not in cls_keys
    assert "try_open_options=True" in inspect.getsource(invoker_search._polish_endgame_worker)

    # prescreen_polish_ascendancies with try_open_options=True lets a Chayula build pick its best patch
    pool = opt.get_monk_ascendancies(include_all_monk=True)
    target_cha = next(
        a
        for a in pool
        if a.get("ascendancy") == "acolyte_of_chayula" and (a.get("asc_overrides") or {}).get("chayula_lucid_dreaming")
    )
    base = _load_tier("late")
    calls = 0

    def _stub_eval(tr: dict) -> dict:
        nonlocal calls
        calls += 1
        sc = 500.0
        if tr.get("ascendancy_key") == target_cha["key"] and tr.get("lucid_flame") == "red":
            sc = 999.0
        return {"score": sc, "herald_mode": "none", "ascendancy": tr.get("ascendancy", "invoker")}

    with mock.patch.object(opt, "passes_hard_acceptance", return_value=True):
        shortlist = opt.prescreen_polish_ascendancies(
            base, "late", pool, _stub_eval, top_overall=3, top_per_class=1, try_open_options=True
        )
    assert calls > len(pool)
    assert target_cha["key"] in {a["key"] for a in shortlist[:3]}


def test_verify_ascendancy_connected_uses_actual_root() -> None:
    pool = opt.get_monk_ascendancies(include_all_monk=True)
    cha = next(a for a in pool if a.get("ascendancy") == "acolyte_of_chayula")
    mar = next(a for a in pool if a.get("ascendancy") == "martial_artist")
    inv_b._verify_ascendancy_connected({"cha": cha["asc_nodes"], "mar": mar["asc_nodes"]})

    # Disconnected node from Chayula must fail
    bad_cha = [n for n in cha["asc_nodes"] if n != "74"]
    with pytest.raises(AssertionError, match="Disconnected"):
        inv_b._verify_ascendancy_connected({"bad_cha": bad_cha})


def test_phase_a_seeds_and_pure_phys_supports_and_amber() -> None:
    with mock.patch.object(opt, "_worker_grow_arch_seed", side_effect=lambda t: (t["tier"], t["seed_key"], ["1"])):
        seeds = opt._build_diverse_arch_seeds(max_workers=1)
    for tk in ("early", "mid", "late", "chase"):
        assert {"seed_chayula_chaos", "seed_martial_phys", "seed_martial_ele"} <= set(seeds[tk].keys())

    src = inspect.getsource(opt._worker_phase_a_pack)
    assert '("amber", "hinekora", "solar")' in src
    assert "phys_cc2_over2_heavy_chaos_eff2" in src
    assert "phys_cc2_vor_over2_heavy_chaos" in src
    assert "phys_cc2_vor_rig_heavy_chaos" in src


def test_blink_spirit_level_cd_dist_budget_and_legality() -> None:
    late = _load_tier("late")
    # Drop extra buffs so 60 Spirit for Blink fits cleanly on Late Grace Invoker.
    base_rec = dict(
        late,
        herald_mode="none",
        use_wind_dancer=False,
        use_her_decl=False,
        extra_spirit_buff="none",
        use_blink=False,
        use_blasphemy_curse=False,
    )
    r_no = opt._eval_endgame_record_on_tmap(base_rec, "late", detailed=True, skip_diagnostics=True)
    assert r_no is not None
    assert r_no["use_blink"] is False
    assert r_no["blink_cd_s"] is None
    assert r_no["blink_dist_m"] is None

    # Explicit Lv8, 20Q Blink (Blink.txt + GGPK act_int.lua: Lv8 = 48 Int, 4.1s CD, 4.3m dist;
    # normal qualityStats = +0.5%/Q CDR only; travel distance altQualityStats is Gemling-only).
    assert 21 not in sim.BLINK_LEVEL_TABLE
    assert sim.BLINK_LEVEL_TABLE[8][2] == 4.1
    assert sim.BLINK_LEVEL_TABLE[9][2] == 4.1
    assert sim.BLINK_LEVEL_TABLE[20][2] == 3.5
    blink8_rec = dict(base_rec, use_blink=True, blink_level=8, blink_quality=20)
    r_b8 = opt._eval_endgame_record_on_tmap(blink8_rec, "late", detailed=True, skip_diagnostics=True)
    assert r_b8 is not None
    assert r_b8["use_blink"] is True
    assert r_b8["blink_level"] == 8
    assert r_b8["spirit"]["used"] - r_no["spirit"]["used"] == 60
    assert r_b8["blink_dist_m"] == pytest.approx(4.3, abs=0.01)
    assert 3.0 < r_b8["blink_cd_s"] <= 3.8

    # Auto level selects higher level when Int allows
    blink_auto = dict(base_rec, use_blink=True, blink_level=None, blink_quality=20)
    r_ba = opt._eval_endgame_record_on_tmap(blink_auto, "late", detailed=True, skip_diagnostics=True)
    assert r_ba is not None
    assert r_ba["blink_level"] > 8
    assert r_ba["blink_dist_m"] >= r_b8["blink_dist_m"]

    # Budget & skill-bar legality
    assert "Blink" in inv_budget._SPIRIT_RESERVATION_SKILLS
    sbar = inv_b.stage_skill_bar(9, res_stage=r_b8)
    assert any(sk == "Blink" for sk, _, _ in sbar)
    sm_map = copy.deepcopy(inv_b.STAGE_META)
    t_sp = list(sm_map[9])
    t_sp[5] = r_b8["spirit"]["avail"]
    sm_map[9] = tuple(t_sp)
    sp_used, _ = inv_b.assert_stage_legal(
        9,
        sbar,
        r_b8["attrs"]["str"],
        r_b8["attrs"]["dex"],
        r_b8["attrs"]["int"],
        stage_meta=sm_map,
        blink_level=8,
        blink_quality=20,
        global_inc_res_eff_pct=float(r_b8["spirit"].get("global_inc_res_eff_pct", 0.0)),
    )
    assert sp_used == r_b8["spirit"]["used"]
    aud = inv_b.audit_stage_budget_from_record("late", blink8_rec, res_stage=r_b8)
    assert aud is not None

    # Exact metadata ID from Blink.txt (`Gem` singular)
    assert gm.load_all_gem_meta()["Blink"].metadata_id == "Metadata/Items/Gem/SkillGemBlink"


def test_blasphemy_despair_and_elemental_weakness_and_buttons() -> None:
    late = _load_tier("late")
    base_rec = dict(
        late,
        herald_mode="none",
        use_wind_dancer=False,
        use_her_decl=False,
        extra_spirit_buff="none",
        use_blink=False,
        use_blasphemy_curse=False,
        use_despair=True,
    )
    r_man = opt._eval_endgame_record_on_tmap(base_rec, "late", detailed=True, skip_diagnostics=True)
    assert r_man is not None
    assert r_man["monk_open_diag"]["despair_paid_casts"] > 0

    blas_desp_rec = dict(base_rec, use_blasphemy_curse=True, blasphemy_curse="despair", blasphemy_quality=20)
    r_bd = opt._eval_endgame_record_on_tmap(blas_desp_rec, "late", detailed=True, skip_diagnostics=True)
    assert r_bd is not None
    assert r_bd["use_blasphemy_curse"] is True
    assert r_bd["blasphemy_curse"] == "despair"
    # Zero cast time / zero mana cost / zero paid casts; 100% uptime aura; 1 fewer boss active button!
    assert r_bd["monk_open_diag"]["despair_paid_casts"] == 0
    assert r_bd["monk_open_diag"]["despair_mana_spent"] == 0.0
    assert r_bd["monk_open_diag"]["despair_uptime"] == 1.0
    assert r_bd["boss_active_buttons"] == r_man["boss_active_buttons"] - 1
    assert r_bd["clear_active_buttons"] >= 1
    # Spirit cost: 60 base with +10% inc res eff at 20Q
    exp_blas_sp = mech.host_spirit_reservation(60, inc_eff=10.0)
    assert r_bd["spirit"]["used"] - r_man["spirit"]["used"] == exp_blas_sp
    # Blasphemy less-magnitude penalty reduces enemy Chaos res pen below manual Despair (at 100% uptime vs 41% less mag + 20% inc mag)
    assert (
        0.0
        < r_bd["monk_open_diag"]["despair_enemy_res_pen_pct"]
        < r_man["monk_open_diag"]["despair_enemy_res_pen_pct"] / 0.80
    )

    # Skill-bar legality: Despair is socketed INSIDE Blasphemy (single <Skill> group, no standalone duplicate)
    sbar = inv_b.stage_skill_bar(9, res_stage=r_bd)
    bar_map = {sk: sups for sk, sups, _ in sbar}
    names = [sk for sk, _, _ in sbar]
    assert names.count("Blasphemy") == 1
    assert names.count("Despair") == 0
    assert bar_map["Blasphemy"] == ["Despair"]
    assert "Blasphemy" in inv_budget._SPIRIT_RESERVATION_SKILLS
    sm_map = copy.deepcopy(inv_b.STAGE_META)
    t_sp = list(sm_map[9])
    t_sp[5] = r_bd["spirit"]["avail"]
    sm_map[9] = tuple(t_sp)
    sp_used, _ = inv_b.assert_stage_legal(
        9,
        sbar,
        r_bd["attrs"]["str"],
        r_bd["attrs"]["dex"],
        r_bd["attrs"]["int"],
        stage_meta=sm_map,
        blasphemy_quality=20,
        global_inc_res_eff_pct=float(r_bd["spirit"].get("global_inc_res_eff_pct", 0.0)),
    )
    assert sp_used == r_bd["spirit"]["used"]
    # Budget audit prices Despair as Uncut Skill Gem (not Support Gem) with no double-counting
    aud_bd = inv_b.audit_stage_budget_from_record("late", blas_desp_rec, res_stage=r_bd)
    assert aud_bd is not None
    all_desc = " ".join(
        str(x.get("label") or x.get("item") or x.get("name") or "")
        for x in (*aud_bd.get("verified_items", []), *aud_bd.get("unknown_items", []))
    )
    assert "Blasphemy" in all_desc and "Despair" in all_desc

    # Round-trip PoB2 XML check: Blasphemy <Skill> contains both <Gem> elements with exact levels & qualities
    c_lv_exp = r_bd["monk_open_diag"]["blasphemy_active_lv"]
    xml_str = se.build_pob2_xml_with_weapon_sets(
        [
            se.PobStageSpec(
                title="Late Test",
                char_level=95,
                class_id=10,
                ascend_class_id=2,
                nodes=list(late["nodes"]),
                skills=[
                    se.PobSkillSpec(
                        name="Blasphemy",
                        level=c_lv_exp,
                        quality=20,
                        supports=("Despair",),
                        support_level=1,
                        support_quality=0,
                        support_level_overrides={"Despair": 19},
                        support_quality_overrides={"Despair": 20},
                    )
                ],
                items_by_slot={},
            )
        ],
        class_name="Monk",
        ascend_class_name="Invoker",
        gem_meta_map=gm.load_all_gem_meta(),
        validate=True,
    )
    root = ET.fromstring(xml_str)
    sk_elems = root.findall(".//SkillSet/Skill")
    assert len(sk_elems) == 1
    gems = sk_elems[0].findall("Gem")
    assert [(g.attrib["nameSpec"], g.attrib["gemId"], g.attrib["level"], g.attrib["quality"]) for g in gems] == [
        ("Blasphemy", "Metadata/Items/Gems/SkillGemBlasphemy", str(c_lv_exp), "20"),
        ("Despair", "Metadata/Items/Gems/SkillGemDespair", "19", "20"),
    ]

    # Dual-curse limit bypass must be rejected (Keywords.txt:1565 default limit = 1)
    dual_rec = dict(base_rec, use_despair=True, use_blasphemy_curse=True, blasphemy_curse="elemental_weakness")
    assert opt._eval_endgame_record_on_tmap(dual_rec, "late", detailed=False, skip_diagnostics=True) is None

    # Elemental Weakness via Blasphemy
    blas_ew_rec = dict(
        base_rec,
        use_despair=False,
        use_blasphemy_curse=True,
        blasphemy_curse="elemental_weakness",
        blasphemy_quality=20,
    )
    r_ew = opt._eval_endgame_record_on_tmap(blas_ew_rec, "late", detailed=True, skip_diagnostics=True)
    assert r_ew is not None
    assert r_ew["blasphemy_curse"] == "elemental_weakness"
    assert r_ew["monk_open_diag"]["ew_enemy_res_pen_pct"] > 0.0
    assert r_ew["monk_open_diag"]["ew_blocked_by_level_cap"] is False

    # Clear curse effectiveness uses explicit is_clear (0.70 rare mult) rather than unique 0.50 on 0.25 res clear mobs.
    # Pin BoN to 1-link Magnified Area II so Pack-TTK isn't quantized to the same integer swing count.
    clr_base = dict(
        base_rec,
        use_despair=False,
        bon_supports=["Magnified Area II"],
        bon_supports_override=["Magnified Area II"],
    )
    r_no_ew = opt._eval_endgame_record_on_tmap(clr_base, "late", detailed=True, skip_diagnostics=True)
    r_ew_clr = opt._eval_endgame_record_on_tmap(
        dict(clr_base, use_blasphemy_curse=True, blasphemy_curse="elemental_weakness", blasphemy_quality=20),
        "late",
        detailed=True,
        skip_diagnostics=True,
    )
    assert r_no_ew is not None and r_ew_clr is not None
    assert r_ew_clr["offense"]["clear_uncond_dps"] > r_no_ew["offense"]["clear_uncond_dps"]

    # utility_gem_lv_cap=15 caps Blasphemy + Elemental Weakness + Blink in sim (matching builder):
    # Lv15 EW max_enemy_lv=74 < 82 boss -> 0 boss res pen!
    r_ew_cap = opt._eval_endgame_record_on_tmap(
        dict(blas_ew_rec, utility_gem_lv_cap=15), "late", detailed=True, skip_diagnostics=True
    )
    assert r_ew_cap is not None
    assert r_ew_cap["monk_open_diag"]["blasphemy_active_lv"] == 15
    assert r_ew_cap["monk_open_diag"]["ew_active_lv"] == 15
    assert r_ew_cap["monk_open_diag"]["ew_blocked_by_level_cap"] is True
    assert r_ew_cap["monk_open_diag"]["ew_enemy_res_pen_pct"] == 0.0
    r_bl_cap = opt._eval_endgame_record_on_tmap(
        dict(base_rec, use_despair=False, use_blink=True, blink_level=None, utility_gem_lv_cap=15),
        "late",
        detailed=True,
        skip_diagnostics=True,
    )
    assert r_bl_cap is not None
    assert r_bl_cap["blink_level"] == 15

    # Non-Grace Solar Late presets include Blink and Blasphemy candidates
    ng_presets = opt._default_spirit_presets_for("late", False, "solar")
    assert any(p.get("use_blink") for p in ng_presets)
    assert any(p.get("use_blasphemy_curse") for p in ng_presets)

    # Verified flashiness_sources: no herald_none when herald is off
    assert all(not s.startswith("herald_") for s in r_ew["flashiness_sources"])
