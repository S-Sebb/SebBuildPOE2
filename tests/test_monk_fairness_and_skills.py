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
    # Drop extra buffs so 60 Spirit for Blink fits cleanly on Late Grace Invoker; plain Blink (no CDR/Uhtred support).
    base_rec = dict(
        late,
        amulet_mode="solar",
        use_solar_amulet=True,
        herald_mode="none",
        use_wind_dancer=False,
        use_her_decl=False,
        extra_spirit_buff="none",
        clarity_tier=0,
        precision_tier=0,
        use_withering_presence=False,
        use_whirling_blades=False,
        use_wb_glory_battery=False,
        use_blade_vortex=False,
        use_mana_remnants=False,
        ring_original_sin=False,
        belt_cowards_legacy=False,
        gear_suffix_profile="balanced+dex_gloves",
        clear_skill_mode="blade_of_night",
        use_blink=False,
        use_blasphemy_curse=False,
        blink_support_mode="none",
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
    exp_blink_sp = mech.host_spirit_reservation(60, inc_eff=float(r_no["spirit"].get("global_inc_res_eff_pct", 0.0)))
    assert r_b8["spirit"]["used"] - r_no["spirit"]["used"] == exp_blink_sp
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
        ascendancy="invoker",
        asc_nodes=["9994", "23415", "8143"],
        asc_overrides={"use_grace": True},
        itb_supports=[],
        archon_supports=[],
        amulet_mode="amber",
        use_solar_amulet=False,
        herald_mode="none",
        use_wind_dancer=False,
        use_her_decl=False,
        extra_spirit_buff="none",
        clarity_tier=0,
        precision_tier=0,
        use_withering_presence=False,
        use_whirling_blades=False,
        use_wb_glory_battery=False,
        use_blade_vortex=False,
        use_mana_remnants=False,
        ring_original_sin=False,
        belt_cowards_legacy=False,
        gear_suffix_profile="balanced+dex_gloves",
        clear_skill_mode="blade_of_night",
        use_blink=False,
        use_blasphemy_curse=False,
        utility_gem_lv_cap=None,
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
    # Spirit cost: 60 base with +10% inc res eff at 20Q plus any allocated global tree Spirit Reservation Efficiency
    exp_blas_sp = mech.host_spirit_reservation(
        60, inc_eff=10.0 + float(r_man["spirit"].get("global_inc_res_eff_pct", 0.0))
    )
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
    # Pin BoN to 1-link Magnified Area II so Pack-TTK isn't quantized to the same integer swing count, and drop
    # Dimensional Weakspot (2344, 15% invert enemy Ele Res) so res inversion doesn't oppose EW on 25%-res clear mobs.
    _no_inv_nodes = [str(n) for n in base_rec["nodes"] if str(n) != "2344"]
    _no_inv_jnodes = [str(n) for n in base_rec.get("jewel_base_nodes", base_rec["nodes"]) if str(n) != "2344"]
    clr_base = dict(
        base_rec,
        nodes=_no_inv_nodes,
        jewel_base_nodes=_no_inv_jnodes,
        use_despair=False,
        clear_skill_mode="blade_of_night",
        use_volatile_shades=False,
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


def test_campaign_realistic_pack_spacing_and_sa_capsule_vs_bon_swathe_cpp_parity(monkeypatch) -> None:
    """Part 1: Realistic 2.06m + 1.40x spread campaign packs, SA directional capsule vs BoN swathe, and Python<->C++ parity."""
    doc = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))["v8_2_nested"]
    a4_nodes = doc["campaign_nodes"]["4"]
    a4_meta = doc["campaign_stage_meta"]["4"]

    # 1. Exact Python <-> C++ parity on campaign pack sim (both Blade of Night AND Shadow Assault capsule!)
    a4_cc = inv_b.resolve_pack_campaign_choices(doc)
    for mode in ("blade_of_night", "shadow_assault"):
        _sa_mode = (
            ["Cold Attunement" if s == "Concentrated Area" else s for s in a4_meta.get("sa_supports") or ()]
            if mode == "shadow_assault"
            else a4_meta.get("sa_supports")
        )
        _a4_kw = {
            "asc_nodes": a4_meta.get("asc_nodes"),
            "sa_supports": _sa_mode,
            "bon_supports": a4_meta.get("bon_supports") or None,  # SA-cleared acts store [] -> Act default BoN links
            "clear_skill_mode": mode,
            "travel_map": a4_meta.get("travel_map"),
            "herald_mode": a4_meta.get("herald_mode", "ash"),
            "use_wind_dancer": bool(a4_meta.get("use_wind_dancer", False)),
            "use_ghost_dance": bool(a4_meta.get("use_ghost_dance", False)),
            "use_jagged_edge": bool(a4_meta.get("use_jagged_edge", False)),
            "use_whispers": bool(a4_meta.get("has_whispers", False)),
            "use_eclipse": bool(a4_meta.get("has_eclipse", False)),
            "use_shroud_second_wind2": bool(a4_meta.get("use_shroud_second_wind2", False)),
            "use_ethereal_knives": bool(a4_meta.get("use_ethereal_knives", False)),
            "use_grim_bargain": bool(a4_meta.get("use_grim_bargain", False)),
            "use_elemental_conflux": bool(a4_meta.get("use_elemental_conflux", False)),
            "use_cloak_of_darkness": bool(a4_meta.get("use_cloak_of_darkness", False)),
            "boss_debuff_skill": str(a4_meta.get("boss_debuff_skill") or "none"),
            "clarity_tier": int(a4_meta.get("clarity_tier", 0)),
            "amulet_base": a4_meta.get("amulet_base"),
            "dagger_base": a4_meta.get("dagger_base"),
            "weapon_style": a4_meta.get("weapon_style"),
            "accessory_profile": a4_meta.get("accessory_profile"),
            "campaign_choices": a4_cc,
        }
        monkeypatch.setattr(sim, "_USE_CPP_CAMP_PACK", False)
        r_py = sim.eval_campaign_stage_build(4, a4_nodes, **_a4_kw)
        monkeypatch.setattr(sim, "_USE_CPP_CAMP_PACK", True)
        r_cpp = sim.eval_campaign_stage_build(4, a4_nodes, **_a4_kw)
        assert r_py is not None and r_cpp is not None
        assert r_py["score"] == pytest.approx(r_cpp["score"], abs=1e-9)
        assert r_py["clear_dps"] == pytest.approx(r_cpp["clear_dps"], abs=1e-9)
        assert r_py["clear_standard_dps"] == pytest.approx(r_cpp["clear_standard_dps"], abs=1e-9)
        assert r_py["clear_spread_dps"] == pytest.approx(r_cpp["clear_spread_dps"], abs=1e-9)
        assert r_py["clear_tough_pack_dps"] == pytest.approx(r_cpp["clear_tough_pack_dps"], abs=1e-9)
        assert r_py["clear_time_6packs_s"] == pytest.approx(r_cpp["clear_time_6packs_s"], abs=1e-9)

    # 2. Campaign 70/30 std/spread weighting: spread packs honestly reduce clear DPS vs standard packs,
    #    and adding Magnified Area II to Blade of Night boosts spread clear DPS cleanly!
    _a4_base_kw = {
        "sa_supports": a4_meta.get("sa_supports"),
        "travel_map": a4_meta.get("travel_map"),
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "use_jagged_edge": False,
        "use_whispers": False,
        "use_eclipse": False,
        "use_grim_bargain": False,
        "use_elemental_conflux": False,
        "use_cloak_of_darkness": False,
        "boss_debuff_skill": "none",
        "clarity_tier": 0,
        "amulet_base": a4_meta.get("amulet_base"),
        "dagger_base": a4_meta.get("dagger_base"),
        "weapon_style": a4_meta.get("weapon_style"),
        "accessory_profile": a4_meta.get("accessory_profile"),
    }
    r_bon_no_aoe = sim.eval_campaign_stage_build(
        4,
        a4_nodes,
        asc_nodes=[],
        bon_supports=["Efficiency II", "Cold Attunement", "Freeze", "Ice Bite II"],
        clear_skill_mode="blade_of_night",
        herald_mode="none",
        **_a4_base_kw,
    )
    r_bon_aoe = sim.eval_campaign_stage_build(
        4,
        a4_nodes,
        asc_nodes=[],
        bon_supports=["Magnified Area II", "Elemental Armament II", "Cold Attunement", "Ice Bite II"],
        clear_skill_mode="blade_of_night",
        herald_mode="none",
        **_a4_base_kw,
    )
    r_sa = sim.eval_campaign_stage_build(
        4,
        a4_nodes,
        asc_nodes=a4_meta.get("asc_nodes"),
        bon_supports=a4_meta.get("bon_supports") or None,  # SA-cleared acts store [] -> Act default BoN links
        clear_skill_mode="shadow_assault",
        herald_mode=a4_meta.get("herald_mode", "ash"),
        **_a4_base_kw,
    )
    assert r_bon_no_aoe is not None and r_bon_aoe is not None and r_sa is not None
    assert r_bon_no_aoe["clear_standard_dps"] > r_bon_no_aoe["clear_spread_dps"] > 0
    assert r_sa["clear_standard_dps"] > r_sa["clear_spread_dps"] > 0
    assert r_bon_aoe["clear_spread_dps"] > r_bon_no_aoe["clear_spread_dps"]

    # 3. Exact Python <-> C++ parity on endgame pack sim (SA capsule, BoN + Trampletoe + Volatile Shades + Frozen Spite)
    late = _load_tier("late")
    for cfg_kw in (
        {
            "clear_skill_mode": "shadow_assault",
            "bon_supports_override": None,
            "boots_mode": "rare",
            "herald_mode": "none",
            "use_volatile_shades": False,
            "use_frozen_spite": False,
        },
        {
            "clear_skill_mode": "blade_of_night",
            "boots_mode": "trampletoe",
            "use_volatile_shades": True,
            "use_frozen_spite": True,
            "bon_supports_override": ["Magnified Area II", "Close Combat II", "Elemental Armament II"],
            "herald_mode": "none",
        },
    ):
        eval_kw = dict(
            detailed=True,
            enforce_pool_floor=False,
            amulet_mode="amber",
            use_solar_amulet=False,
            gear_suffix_profile="balanced",
            rune_profile="default",
            sa_supports_override=late["supports_list"],
            **cfg_kw,
        )
        monkeypatch.setattr(sim, "_USE_CPP_PACK_CLEAR", False)
        e_py = sim.eval_v7_build(late["nodes"], late["variant"], "late", late["supports"], **eval_kw)
        monkeypatch.setattr(sim, "_USE_CPP_PACK_CLEAR", True)
        e_cpp = sim.eval_v7_build(late["nodes"], late["variant"], "late", late["supports"], **eval_kw)
        assert e_py is not None and e_cpp is not None
        assert e_py["score"] == pytest.approx(e_cpp["score"], abs=1e-9)
        assert e_py["clearing"]["clear_dps"] == pytest.approx(e_cpp["clearing"]["clear_dps"], abs=1e-9)
        assert e_py["clearing"]["clear_standard_dps"] == pytest.approx(
            e_cpp["clearing"]["clear_standard_dps"], abs=1e-9
        )
        assert e_py["clearing"]["clear_spread_dps"] == pytest.approx(e_cpp["clearing"]["clear_spread_dps"], abs=1e-9)
        assert e_py["monk_open_diag"]["trampletoe_procs"] == e_cpp["monk_open_diag"]["trampletoe_procs"]
        assert e_py["monk_open_diag"]["volatile_shades_procs"] == e_cpp["monk_open_diag"]["volatile_shades_procs"]
        assert e_py["monk_open_diag"]["frozen_spite_procs"] == e_cpp["monk_open_diag"]["frozen_spite_procs"]


def test_soul_springs_coea_comet_export_and_budget_lv17_pricing() -> None:
    """Part 3: The Soul Springs Eternal (63236) + CoEA + Comet, single <Skill> XML export, and Lv1..17 budget lookup."""
    assert sim.INVOKER_ASC_NOTABLE_FLAGS["63236"] == "use_soul_springs"
    assert len(opt.enumerate_invoker_ascendancies(include_meta_spell_branch=True)) == 56

    late = _load_tier("late")
    # Build an Invoker with Grace + The Soul Springs Eternal (63236) + Sunder + Unbound (no EE mana drain)
    ss_asc = next(
        a
        for a in opt.get_monk_ascendancies(include_all_monk=False, include_meta_spell_branch=True)
        if a["asc_overrides"].get("use_soul_springs")
        and a["asc_overrides"].get("use_grace")
        and a["asc_overrides"].get("use_sunder")
        and not a["asc_overrides"].get("use_ee")
    )
    coea_rec = dict(
        late,
        ascendancy="invoker",
        weapon_style="triple_ele",
        itb_supports=[],
        archon_supports=[],
        use_withering_presence=False,
        asc_nodes=list(ss_asc["asc_nodes"]),
        asc_overrides=dict(ss_asc["asc_overrides"]),
        meta_trigger_mode="coea_comet",
        herald_mode="none",
        use_wind_dancer=False,
        use_her_decl=False,
        use_blink=False,
        use_blasphemy_curse=False,
        extra_spirit_buff="none",
        clarity_tier=2,
        precision_tier=0,
        shroud_gem_lv_cap=1,
        # CoEA requires Elemental Ailments: ensure SA does not inherit Elemental Focus from shipped Late.
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Elemental Armament II",
            "Ice Bite II",
            "Concentrated Area",
        ],
        supports_list=[
            "Efficiency II",
            "Close Combat II",
            "Elemental Armament II",
            "Ice Bite II",
            "Concentrated Area",
        ],
        # Comet triggers are throttled by boss Mana headroom; Lavianga's Spirits guarantees some on any Late tree.
        use_lavianga=True,
    )
    r_coea = opt._eval_endgame_record_on_tmap(coea_rec, "late", travel_map=late.get("travel_map"), detailed=True)
    assert r_coea is not None
    diag = r_coea["monk_open_diag"]
    assert diag["meta_trigger_mode"] == "coea_comet"
    assert diag["meta_comet_triggers_s"] > 0.0
    assert diag["meta_comet_boss_dps"] > 0.0
    assert diag["meta_comet_clear_procs"] == 0.0  # No manufactured clear procs when unsimulated in clear loop
    # Fix 2: Unscaled spell CoEA Comet on an attack dagger build (<5% boss DPS share, 0 clear procs)
    # MUST NOT receive fake flashiness_sources credit!
    assert diag["meta_comet_boss_share_pct"] < sim.META_COMET_MIN_BOSS_SHARE_PCT
    assert diag["meta_comet_flashy_verified"] is False
    assert "coea_comet" not in r_coea["flashiness_sources"]
    # GGPK act_int.lua:2541-2546: CoEA +2%/Q Res Eff is Gemling-ONLY altQualityStats!
    # Monk CoEA gets +50% Meta Res Eff from The Soul Springs Eternal ONLY -> lua_round(100 / 1.50) = 67 Spirit!
    r_no_coea = opt._eval_endgame_record_on_tmap(
        dict(coea_rec, meta_trigger_mode="none"), "late", travel_map=late.get("travel_map"), detailed=True
    )
    assert r_no_coea is not None
    expected_coea_sp = mech.host_spirit_reservation(
        100, inc_eff=50.0 + float(r_no_coea["spirit"].get("global_inc_res_eff_pct", 0.0))
    )
    assert r_coea["spirit"]["used"] - r_no_coea["spirit"]["used"] == expected_coea_sp
    # Cast on Critical keeps its legal +10% 20Q normal quality (`act_int.lua:2075-2077`) + 50% Soul Springs = 60% -> 62 Sp
    r_coc = opt._eval_endgame_record_on_tmap(
        dict(coea_rec, meta_trigger_mode="coc_comet"), "late", travel_map=late.get("travel_map"), detailed=True
    )
    assert r_coc is not None
    assert r_coc["spirit"]["used"] - r_no_coea["spirit"]["used"] == mech.host_spirit_reservation(
        100, inc_eff=60.0 + float(r_no_coea["spirit"].get("global_inc_res_eff_pct", 0.0))
    )
    # Spell Cascade conservative single-target boss overlap (0.70 * 1.15 = 0.805x < 1.0x vs no Spell Cascade)
    r_coea_nocasc = opt._eval_endgame_record_on_tmap(
        dict(coea_rec, meta_comet_supports=["Boundless Energy II"]),
        "late",
        travel_map=late.get("travel_map"),
        detailed=True,
    )
    assert r_coea_nocasc is not None
    assert diag["meta_comet_boss_dps"] < r_coea_nocasc["monk_open_diag"]["meta_comet_boss_dps"]

    # GGPK other.lua:19782-19788: Uhtred's Constellation is ILLEGAL on Meta/Triggered CoEA/CoC + Comet!
    with pytest.raises(ValueError, match="illegal on Meta/Triggered"):
        sim.resolve_endgame_skill_bar_config(
            "late",
            sa_supports=late["supports_list"],
            meta_trigger_mode="coea_comet",
            meta_comet_supports=["Boundless Energy II", "Uhtred's Constellation"],
            herald_mode="none",
            use_wind_dancer=False,
            use_ee=True,
            ee_supports=["Mobility"],
            use_unbound=False,
        )
    assert (
        opt._eval_endgame_record_on_tmap(
            dict(coea_rec, meta_comet_supports=["Boundless Energy II", "Uhtred's Constellation"]),
            "late",
            travel_map=late.get("travel_map"),
        )
        is None
    )

    # Single <Skill> group export for CoEA + Comet + Spell Cascade
    sbar = inv_b.stage_skill_bar(9, res_stage=r_coea)
    bar_map = {sk: sups for sk, sups, _ in sbar}
    names = [sk for sk, _, _ in sbar]
    assert names.count("Cast on Elemental Ailment") == 1
    assert names.count("Comet") == 0
    assert "Comet" in bar_map["Cast on Elemental Ailment"]

    sm_map = copy.deepcopy(inv_b.STAGE_META)
    t_sp = list(sm_map[9])
    t_sp[5] = r_coea["spirit"]["avail"]
    sm_map[9] = tuple(t_sp)
    sp_used, _ = inv_b.assert_stage_legal(
        9,
        sbar,
        r_coea["attrs"]["str"],
        r_coea["attrs"]["dex"],
        r_coea["attrs"]["int"],
        stage_meta=sm_map,
        use_soul_springs=True,
        global_inc_res_eff_pct=float(r_coea["spirit"].get("global_inc_res_eff_pct", 0.0)),
    )
    assert sp_used == r_coea["spirit"]["used"]
    # assert_stage_legal must ALSO reject Uhtred's Constellation on Cast on Elemental Ailment!
    bad_meta_bar = [
        (sk, ["Comet", "Uhtred's Constellation"] if sk == "Cast on Elemental Ailment" else sups, note)
        for sk, sups, note in sbar
    ]
    with pytest.raises(AssertionError, match="illegal on Meta/Triggered"):
        inv_b.assert_stage_legal(
            9,
            bad_meta_bar,
            r_coea["attrs"]["str"],
            r_coea["attrs"]["dex"],
            r_coea["attrs"]["int"],
            stage_meta=sm_map,
            use_soul_springs=True,
        )

    # Budget pricing: CoEA priced as Uncut Spirit Gem + Comet as Uncut Skill Gem (no double-count), AND Lv<=17 lookup works
    aud = inv_b.audit_stage_budget_from_record("late", coea_rec, res_stage=r_coea)
    assert aud is not None
    ver_names = [str(x.get("name") or "") for x in aud["verified_items"]]
    assert any("Cast on Elemental Ailment" in n for n in ver_names)
    assert any("Comet" in n for n in ver_names)
    assert sum(1 for n in ver_names if "Comet" in n) == 1

    # Lv<=17 gem lookup: Wind Dancer Lv12 must resolve to a verified Uncut Spirit Gem price, NOT unpriced LowLevelGem!
    aud_lv12 = inv_budget.audit_stage_whole_build_budget(
        "early",
        items=[],
        jewels=[],
        sbar=[("Wind Dancer", ["Blind II"], "")],
        skill_levels={"Wind Dancer": 12},
        skill_qualities={"Wind Dancer": 0},
        amulet_anoint=None,
        use_lavianga=False,
    )
    wd_ver = [x for x in aud_lv12["verified_items"] if "Wind Dancer" in str(x.get("name", ""))]
    wd_unk = [x for x in aud_lv12["unknown_items"] if "Wind Dancer" in str(x.get("name", ""))]
    assert len(wd_ver) == 1 and wd_ver[0]["total_div"] > 0.0
    assert len(wd_unk) == 0


def test_nightwalker_trampletoe_hh_belmunds_temporalis_chase_amulets_original_sin_and_mountain() -> None:
    """Part 3: Verify Nightwalker 8 Shades, Trampletoe, HH (0 Boss mods), Belmund's Bane, Temporalis, Chase Amulets, Original Sin, Way of the Mountain."""
    from sebbuild_poe2.invoker import items as inv_items

    late = _load_tier("late")
    # These checks swap in Spirit-granting/-costing Chase items & skills: free the optional Spirit buff and Mana Remnants
    # slot the shipped Chase may reserve so every variant fits the Spirit & <=9-slot ledger.
    chase = dict(_load_tier("chase"), extra_spirit_buff="none", use_mana_remnants=False)

    # 1. Nightwalker: +2 Shade Limit -> 8 Shades (honestly reflects Lv5 Frayed Shoes ES trade-off vs rare boots)
    r_nw = sim.eval_v7_build(
        list(dict.fromkeys([*late["nodes"], "5207", "19206"])),
        late["variant"],
        "late",
        late["supports"],
        detailed=True,
        enforce_pool_floor=False,
        amulet_mode="solar",
        use_solar_amulet=True,
        gear_suffix_profile="balanced",
        rune_profile="default",
        boots_mode="nightwalker",
        herald_mode="none",
        use_wind_dancer=False,
        use_ghost_dance=False,
        clarity_tier=0,
        precision_tier=0,
        # Exercise the eight-Shade combination even when the elected Late links omit Overabundance.
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Overabundance II",
            "Elemental Armament II",
            "Ice Bite II",
        ],
        bon_supports_override=late["bon_supports"] or None,
        clear_skill_mode="shadow_assault",
    )
    assert r_nw is not None
    assert r_nw["offense"]["shades_total"] == 8
    assert "nightwalker_8shades" in r_nw["flashiness_sources"]

    # 2. Trampletoe (30% Overkill) & Legacy of Trampletoe (10% Overkill, priced via Aldur's Legacy)
    r_tt = sim.eval_v7_build(
        late["nodes"],
        late["variant"],
        "late",
        late["supports"],
        detailed=True,
        enforce_pool_floor=False,
        amulet_mode="amber",
        use_solar_amulet=False,
        gear_suffix_profile="balanced",
        rune_profile="default",
        boots_mode="trampletoe",
        herald_mode="none",
        sa_supports_override=late["supports_list"],
        bon_supports_override=late["bon_supports"],
        clear_skill_mode=late["clear_skill_mode"],
    )
    assert r_tt is not None
    assert r_tt["monk_open_diag"]["trampletoe_procs"] > 0
    assert "trampletoe" in r_tt["flashiness_sources"]

    lt_its = inv_items.build_v7_dagger_loadout("chase", boots_mode="rare_legacy_trampletoe")
    aud_lt = inv_budget.audit_stage_whole_build_budget(
        "chase",
        items=lt_its,
        jewels=[],
        sbar=[],
        skill_levels={},
        skill_qualities={},
        amulet_anoint=None,
        use_lavianga=False,
    )
    assert any(
        "Legacy of Trampletoe" in str(x.get("name", "")) and x["total_div"] > 10.0 for x in aud_lt["verified_items"]
    )

    # 3. Headhunter: ZERO Boss Arena stolen mods (Boss DPS <= Mageblood), boosts sustained_map_ms_pct
    ch_hh_base = dict(
        chase,
        blink_level=None,
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Elemental Armament II",
            "Crescendo II",
            "Ice Bite II",
        ],
        supports_list=[
            "Efficiency II",
            "Close Combat II",
            "Elemental Armament II",
            "Crescendo II",
            "Ice Bite II",
        ],
    )
    r_ch_rare_belt = opt._eval_endgame_record_on_tmap(
        dict(ch_hh_base, belt_mode="default"),
        "chase",
        travel_map=None,
        detailed=True,
    )
    r_ch_hh = opt._eval_endgame_record_on_tmap(
        dict(ch_hh_base, belt_mode="headhunter", gear_suffix_profile="balanced", ring_original_sin=False),
        "chase",
        travel_map=None,
        detailed=True,
    )
    assert r_ch_rare_belt is not None and r_ch_hh is not None
    assert r_ch_hh["offense"]["sustained_boss_dps"] <= r_ch_rare_belt["offense"]["sustained_boss_dps"]
    # Zero fabricated Headhunter MS bonus (stolen rare mods must NOT feed Criteria F/G!)
    assert r_ch_hh["sustained_map_ms_pct"] == r_ch_hh["offense"]["move_speed_pct"]
    assert r_ch_hh["monk_open_diag"]["belt_mode"] == "headhunter"
    assert r_ch_hh["belt_mode"] == "headhunter"

    # 4. Belmund's Bane: WS2 Winged Dagger (strictly Dagger-only on both WS1 & WS2), conflicts with Rigwald's Ferocity
    ch_no_rig = dict(
        chase,
        use_belmunds_bane=True,
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Elemental Armament II",
            "Crescendo II",
            "Ice Bite II",
        ],
        supports_list=[
            "Efficiency II",
            "Close Combat II",
            "Elemental Armament II",
            "Crescendo II",
            "Ice Bite II",
        ],
    )
    r_bb = opt._eval_endgame_record_on_tmap(ch_no_rig, "chase", travel_map=chase.get("travel_map"), detailed=True)
    assert r_bb is not None
    assert r_bb["monk_open_diag"]["batwing_brume_active"] is True
    assert "batwing_brume" in r_bb["flashiness_sources"]
    bb_its = inv_items.build_v7_dagger_loadout("chase", use_belmunds_bane=True)
    ws2 = [it for it in bb_its if it.slot == "Weapon2"]
    assert len(ws2) == 1 and ws2[0].name == "Belmund's Bane" and ws2[0].base_name == "Winged Dagger"
    # Rigwald's Ferocity + Belmund's Bane must be rejected cleanly
    rig_sups = [
        "Efficiency II",
        "Close Combat II",
        "Vorana's Siege",
        "Elemental Armament II",
        "Rigwald's Ferocity",
    ]
    ch_rig_conflict = dict(ch_no_rig, sa_supports_override=rig_sups, supports_list=rig_sups)
    assert opt._eval_endgame_record_on_tmap(ch_rig_conflict, "chase", travel_map=chase.get("travel_map")) is None

    # 5. Temporalis: pooled-roll caveat flagged in budget.py + -1.50s flat CD reduction
    temp_its = inv_items.build_v7_dagger_loadout("chase", body_mode="temporalis")
    aud_temp = inv_budget.audit_stage_whole_build_budget(
        "chase",
        items=temp_its,
        jewels=[],
        sbar=[],
        skill_levels={},
        skill_qualities={},
        amulet_anoint=None,
        use_lavianga=False,
    )
    assert any("pooled-roll" in str(n).lower() for n in aud_temp.get("uncertainty_notes", []))

    # 6. Chase-only Portent / Lament / Absent Amulets: strict affix caps, 0-Sp no_reservation_grant, Chase-only guard
    for am_mode, max_p, max_s in (("portent_blink", 3, 2), ("lament_herald", 2, 3), ("absent_coea", 2, 2)):
        with pytest.raises(ValueError, match="Chase-only"):
            inv_items.build_v7_dagger_loadout("late", amulet_mode=am_mode)
        am_it = inv_items.make_chase_spirit_grant_amulet(am_mode)
        assert sum(1 for a in am_it.affixes if a.gen == "P") <= max_p
        assert sum(1 for a in am_it.affixes if a.gen == "S") <= max_s
        aud_am = inv_budget.audit_stage_whole_build_budget(
            "chase",
            items=[am_it],
            jewels=[],
            sbar=[],
            skill_levels={},
            skill_qualities={},
            amulet_anoint=None,
            use_lavianga=False,
        )
        assert any("unpriced chase" in str(n).lower() for n in aud_am.get("uncertainty_notes", []))

    r_portent = opt._eval_endgame_record_on_tmap(
        dict(
            chase,
            amulet_mode="portent_blink",
            use_blink=True,
            blink_level=None,
            use_solar_amulet=False,
            use_withering_presence=False,
            clarity_tier=0,
            gear_suffix_profile="balanced",
        ),
        "chase",
        travel_map=None,
        detailed=True,
    )
    assert r_portent is not None
    assert r_portent["use_blink"] is True
    # Portent grants 0-Spirit Blink!
    r_portent_noblink = opt._eval_endgame_record_on_tmap(
        dict(
            chase,
            amulet_mode="portent_blink",
            use_blink=False,
            blink_level=None,
            use_solar_amulet=False,
            use_withering_presence=False,
            clarity_tier=0,
            gear_suffix_profile="balanced",
        ),
        "chase",
        travel_map=None,
        detailed=True,
    )
    assert r_portent_noblink is not None
    assert r_portent["spirit"]["used"] == r_portent_noblink["spirit"]["used"]

    # 7. Original Sin (100% Ele->Chaos + Enemy Chaos Res in Presence is 0) & Way of the Mountain (51546)
    osin_its = inv_items.build_v7_dagger_loadout("late", ring_original_sin=True)
    osin_ring = next(it for it in osin_its if it.slot == "Ring2")
    assert osin_ring.name == "Original Sin"
    assert osin_ring.computed_global["ele_to_chaos_conv_pct"] == 100.0
    assert osin_ring.computed_global["enemy_chaos_res_zero"] == 1.0

    mar_with_mtn = next(
        a
        for a in sim.enumerate_martial_ascendancies()
        if a["asc_overrides"].get("martial_mountain") and a["asc_overrides"].get("martial_runic_meridians")
    )
    mar_no_mtn = next(
        a
        for a in sim.enumerate_martial_ascendancies()
        if (not a["asc_overrides"].get("martial_mountain"))
        and a["asc_overrides"].get("martial_runic_meridians")
        and a["asc_overrides"].get("martial_stonefist") == mar_with_mtn["asc_overrides"].get("martial_stonefist")
    )
    mar_base = dict(
        late,
        ascendancy="martial_artist",
        amulet_mode="solar",
        use_solar_amulet=True,
        fists_preset="dps_phys",
        herald_mode="none",
        use_wind_dancer=False,
        use_ghost_dance=True,
        use_cloak=False,
        clarity_tier=0,
        precision_tier=0,
        use_her_decl=False,
        use_blink=False,
        use_blasphemy_curse=False,
        blasphemy_curse=None,
        extra_spirit_buff="none",
        meta_trigger_mode="none",
        shroud_gem_lv_cap=1,
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Elemental Armament II",
            "Rapid Attacks II",
            "Concentrated Area",
        ],
        supports_list=[
            "Efficiency II",
            "Close Combat II",
            "Elemental Armament II",
            "Rapid Attacks II",
            "Concentrated Area",
        ],
    )
    r_mtn = opt._eval_endgame_record_on_tmap(
        dict(mar_base, asc_nodes=mar_with_mtn["asc_nodes"], asc_overrides=mar_with_mtn["asc_overrides"]),
        "late",
        travel_map=None,
        detailed=True,
    )
    r_no_mtn = opt._eval_endgame_record_on_tmap(
        dict(mar_base, asc_nodes=mar_no_mtn["asc_nodes"], asc_overrides=mar_no_mtn["asc_overrides"]),
        "late",
        travel_map=None,
        detailed=True,
    )
    assert r_mtn is not None and r_no_mtn is not None
    assert r_mtn["monk_open_diag"]["mountain_uptime"] > 0.0
    assert r_no_mtn["monk_open_diag"]["mountain_uptime"] == 0.0
    assert r_mtn["defenses"]["pob_default_total_ehp_est"] > r_no_mtn["defenses"]["pob_default_total_ehp_est"]


def test_pr62_review_fixes_frozen_spite_item_exports_choir_trampletoe_cache_and_ee() -> None:
    """Regression suite for PR #62 reviewer fixes #2, #4, #5, #7, #8, #9, #11, #13."""
    from sebbuild_poe2.invoker import items as inv_items

    late = _load_tier("late")
    # These checks swap in Spirit-granting/-costing Chase items & skills: free the optional Spirit buff and Mana Remnants
    # slot the shipped Chase may reserve so every variant fits the Spirit & <=9-slot ledger.
    chase = dict(_load_tier("chase"), extra_spirit_buff="none", use_mana_remnants=False)

    # #2: Frozen Spite MUST produce ZERO procs/damage/fun credit when NOT socketed on active clearing skill (SA)
    sa_fs_unsock = dict(
        chase,
        clear_skill_mode="shadow_assault",
        bon_supports_override=None,
        bon_supports=[],
        use_frozen_spite=True,
    )
    sa_fs_off = dict(sa_fs_unsock, use_frozen_spite=False)
    r_unsock = opt._eval_endgame_record_on_tmap(sa_fs_unsock, "chase", travel_map=None, detailed=True)
    r_off = opt._eval_endgame_record_on_tmap(sa_fs_off, "chase", travel_map=None, detailed=True)
    assert r_unsock is not None and r_off is not None
    assert r_unsock["monk_open_diag"]["frozen_spite_procs"] == 0
    assert "frozen_spite" not in r_unsock["flashiness_sources"]
    assert r_unsock["clearing"]["clear_dps"] == r_off["clearing"]["clear_dps"]

    # #4: Legacy of Trampletoe exports cleanly via builder.format_pob_item (exact ModRunes.lua:8172-8188 text!)
    lt_boots = next(
        it
        for it in inv_items.build_v7_dagger_loadout("chase", boots_mode="rare_legacy_trampletoe")
        if it.slot == "Boots1"
    )
    lt_txt = inv_b.format_pob_item(lt_boots)
    assert "{crafted}Deal 10% of Overkill damage to enemies within 2 metres of the enemy killed" in lt_txt

    # #5: The Everlasting Gaze passes eval + stage_skill_bar + assert_stage_legal + XML export without crashing gem_meta
    eg_rec = dict(
        late,
        amulet_mode="everlasting_gaze",
        use_solar_amulet=False,
        herald_mode="none",
        use_wind_dancer=False,
        use_blink=False,
        use_blasphemy_curse=False,
        extra_spirit_buff="none",
        use_whirling_blades=False,
        use_wb_glory_battery=False,
        use_blade_vortex=False,
        use_withering_presence=False,
        use_mana_remnants=False,
        ring_original_sin=False,
        belt_cowards_legacy=False,
        gear_suffix_profile="balanced+dex_gloves",
        clear_skill_mode="blade_of_night",
    )
    r_eg = opt._eval_endgame_record_on_tmap(eg_rec, "late", travel_map=None, detailed=True)
    assert r_eg is not None
    sbar_eg = inv_b.stage_skill_bar(9, res_stage=r_eg)
    assert all(sk != "Blessing of Lunaris" for sk, _, _ in sbar_eg)
    sm_eg = copy.deepcopy(inv_b.STAGE_META)
    row_eg = list(sm_eg[9])
    row_eg[5] = r_eg["spirit"]["avail"]
    sm_eg[9] = tuple(row_eg)
    inv_b.assert_stage_legal(
        9,
        sbar_eg,
        r_eg["attrs"]["str"],
        r_eg["attrs"]["dex"],
        r_eg["attrs"]["int"],
        stage_meta=sm_eg,
        amulet_mode="everlasting_gaze",
    )
    if r_eg["monk_open_diag"]["everlasting_moonbeams_active"]:
        assert r_eg["periodic_buff_buttons"] >= 1

    # #7: Item-granted skills export at exact granted level, 0% quality, and 0 Spirit in .build notes
    lament_ice = inv_items.make_chase_spirit_grant_amulet("lament_herald", herald_mode="ice")
    lament_ash = inv_items.make_chase_spirit_grant_amulet("lament_herald", herald_mode="ash")
    assert "Grants Skill: Level 18 Herald of Ice" in (lament_ice.implicit_lines_override or ())
    assert "Grants Skill: Level 18 Herald of Ash" in (lament_ash.implicit_lines_override or ())
    assert not any(ln == "Grants Skill: Level 18 Herald" for ln in (lament_ice.implicit_lines_override or ()))

    # Portent Blink: 0% Q (no +10% 20Q CDR), Lv18 (137 INT), 0 Spirit in .build note
    r_port = opt._eval_endgame_record_on_tmap(
        dict(
            chase,
            amulet_mode="portent_blink",
            use_blink=True,
            blink_level=None,
            use_solar_amulet=False,
            use_withering_presence=False,
            clarity_tier=0,
            gear_suffix_profile="balanced",
        ),
        "chase",
        travel_map=None,
        detailed=True,
    )
    assert r_port is not None
    assert r_port["blink_level"] == 18
    sbar_port = inv_b.stage_skill_bar(10, res_stage=r_port)
    blink_note = next(note for sk, _, note in sbar_port if sk == "Blink")
    assert "0 SPIRIT" in blink_note and "PORTENT AMULET Lv18 / 0% Quality" in blink_note

    # Belmund's Bane: Batwing Brume exported at exact Lv18 / 0% Q in XML & assert_stage_legal
    ch_bb = dict(
        chase,
        use_belmunds_bane=True,
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Elemental Armament II",
            "Crescendo II",
            "Ice Bite II",
        ],
        supports_list=["Efficiency II", "Close Combat II", "Elemental Armament II", "Crescendo II", "Ice Bite II"],
    )
    r_bb = opt._eval_endgame_record_on_tmap(ch_bb, "chase", travel_map=None, detailed=True)
    assert r_bb is not None
    sbar_bb = inv_b.stage_skill_bar(10, res_stage=r_bb)
    bb_note = next(note for sk, _, note in sbar_bb if sk == "Batwing Brume")
    assert "Lv18 / 0% Quality" in bb_note

    # End-to-end XML export check: Batwing Brume Lv18/0Q, Portent Blink Lv20/0Q, Lament Herald Lv20/0Q, Absent CoEA Lv20/0Q,
    # Legacy of Trampletoe boots, and The Everlasting Gaze amulet ALL serialize cleanly to valid PoB2 XML!
    xml_bb_port = inv_b.generate_pob2_xml(
        stages_data=[
            {
                "stage": 10,
                "name": "Chase Belmunds + Portent",
                "fname": "chase.build",
                "char_lv": 97,
                "asc_nodes": list(r_bb["asc_nodes"]),
                "reg_nodes": list(chase["nodes"]),
                "travel_map": dict(chase["travel_map"]),
                "sbar": [
                    ("Batwing Brume", ["Cooldown Recovery II"], ""),
                    ("Blink", [], ""),
                ],
                "attrs": (r_bb["attrs"]["str"], r_bb["attrs"]["dex"], r_bb["attrs"]["int"]),
                "amulet_mode": "portent_blink",
                "use_blink": True,
                "blink_quality": 20,
                "use_lavianga": True,
            },
            {
                "stage": 10,
                "name": "Chase Lament + Absent",
                "fname": "chase2.build",
                "char_lv": 97,
                "asc_nodes": list(r_bb["asc_nodes"]),
                "reg_nodes": list(chase["nodes"]),
                "travel_map": dict(chase["travel_map"]),
                "sbar": [("Herald of Ice", ["Magnified Area II"], "")],
                "attrs": (r_bb["attrs"]["str"], r_bb["attrs"]["dex"], r_bb["attrs"]["int"]),
                "amulet_mode": "lament_herald",
                "use_lavianga": True,
            },
            {
                "stage": 10,
                "name": "Chase Absent CoEA",
                "fname": "chase3.build",
                "char_lv": 97,
                "asc_nodes": list(r_bb["asc_nodes"]),
                "reg_nodes": list(chase["nodes"]),
                "travel_map": dict(chase["travel_map"]),
                "sbar": [("Cast on Elemental Ailment", ["Comet", "Boundless Energy II"], "")],
                "attrs": (r_bb["attrs"]["str"], r_bb["attrs"]["dex"], r_bb["attrs"]["int"]),
                "amulet_mode": "absent_coea",
                "use_lavianga": True,
            },
        ],
        early_items=[],
        mid_items=[],
        late_items=[],
        chase_items=inv_items.build_v7_dagger_loadout(
            "chase", boots_mode="rare_legacy_trampletoe", amulet_mode="portent_blink", use_belmunds_bane=True
        ),
        res_chase=r_bb,
    )
    root_xml = ET.fromstring(xml_bb_port)
    gems_by_name = {g.attrib["nameSpec"]: (g.attrib["level"], g.attrib["quality"]) for g in root_xml.findall(".//Gem")}
    assert gems_by_name["Batwing Brume"] == ("18", "0")
    assert gems_by_name["Blink"] == ("18", "0")
    assert gems_by_name["Herald of Ice"] == ("18", "0")
    assert gems_by_name["Cast on Elemental Ailment"] == ("14", "0")
    assert "Deal 10% of Overkill damage to enemies within 2 metres of the enemy killed" in xml_bb_port

    # Round-2 regressions:
    # (A) Portent Blink (Lv18, 137 INT) & Absent CoEA (Lv14, 103 INT) stay consistent at 156 INT even with blink_level=20!
    r_port_20 = opt._eval_endgame_record_on_tmap(
        dict(
            chase,
            amulet_mode="portent_blink",
            use_blink=True,
            blink_level=20,
            use_solar_amulet=False,
            use_withering_presence=False,
            clarity_tier=0,
            gear_suffix_profile="balanced",
        ),
        "chase",
        travel_map=None,
        detailed=True,
    )
    assert r_port_20 is not None and r_port_20["blink_level"] == 18
    inv_b.assert_stage_legal(
        10,
        [("Blink", [], "")],
        r_port_20["attrs"]["str"],
        r_port_20["attrs"]["dex"],
        min(156, r_port_20["attrs"]["int"]),
        amulet_mode="portent_blink",
        blink_level=20,
    )
    inv_b.assert_stage_legal(
        10,
        [("Cast on Elemental Ailment", ["Comet", "Boundless Energy II"], "")],
        r_bb["attrs"]["str"],
        r_bb["attrs"]["dex"],
        min(156, r_bb["attrs"]["int"]),
        amulet_mode="absent_coea",
    )

    # (B) Frozen Spite replacing 5th Blade of Night support MUST rebuild bon_sp (cannot retain displaced support damage!)
    bon_5 = ["Magnified Area II", "Close Combat II", "Embitter", "Blazing Critical", "Elemental Armament II"]
    r_bon_nofs = opt._eval_endgame_record_on_tmap(
        dict(
            late,
            clear_skill_mode="blade_of_night",
            weapon_set_1_nodes=[],
            weapon_set_2_nodes=[],
            ring_original_sin=False,
            belt_cowards_legacy=False,
            gear_suffix_profile="balanced+dex_gloves",
            bon_supports_override=bon_5,
            bon_supports=bon_5,
            use_frozen_spite=False,
        ),
        "late",
        travel_map=None,
        detailed=True,
    )
    r_bon_fs = opt._eval_endgame_record_on_tmap(
        dict(
            late,
            clear_skill_mode="blade_of_night",
            weapon_set_1_nodes=[],
            weapon_set_2_nodes=[],
            ring_original_sin=False,
            belt_cowards_legacy=False,
            gear_suffix_profile="balanced+dex_gloves",
            bon_supports_override=bon_5,
            bon_supports=bon_5,
            use_frozen_spite=True,
        ),
        "late",
        travel_map=None,
        detailed=True,
    )
    r_bon_explicit = opt._eval_endgame_record_on_tmap(
        dict(
            late,
            clear_skill_mode="blade_of_night",
            weapon_set_1_nodes=[],
            weapon_set_2_nodes=[],
            ring_original_sin=False,
            belt_cowards_legacy=False,
            gear_suffix_profile="balanced+dex_gloves",
            bon_supports_override=[*bon_5[:4], "Frozen Spite"],
            bon_supports=[*bon_5[:4], "Frozen Spite"],
            use_frozen_spite=True,
        ),
        "late",
        travel_map=None,
        detailed=True,
    )
    assert r_bon_nofs is not None and r_bon_fs is not None and r_bon_explicit is not None
    assert r_bon_fs["clearing"]["clear_dps"] < r_bon_nofs["clearing"]["clear_dps"]
    assert abs(r_bon_fs["clearing"]["clear_dps"] - r_bon_explicit["clearing"]["clear_dps"]) < 1e-6
    # Chase Freeze displacement parity: use_frozen_spite=True matches explicit Frozen Spite on acceptance & shatters!
    ch_bon = list(chase["bon_supports"]) or [
        "Magnified Area II",
        "Close Combat II",
        "Elemental Armament II",
        "Ice Bite II",
        "Freeze",
    ]
    ch_bon_rec = dict(
        chase,
        clear_skill_mode="blade_of_night",
        use_wb_glory_battery=False,
        use_blade_vortex=False,
        bon_supports_override=list(ch_bon),
        bon_supports=list(ch_bon),
    )
    c_fs = opt._eval_endgame_record_on_tmap(
        dict(ch_bon_rec, use_frozen_spite=True), "chase", travel_map=None, detailed=True
    )
    c_exp = opt._eval_endgame_record_on_tmap(
        dict(
            ch_bon_rec,
            bon_supports_override=[*ch_bon[:4], "Frozen Spite"],
            bon_supports=[*ch_bon[:4], "Frozen Spite"],
            use_frozen_spite=True,
        ),
        "chase",
        travel_map=None,
        detailed=True,
    )
    assert c_fs is not None and c_exp is not None
    assert opt.passes_endgame_acceptance(c_fs, "chase") == opt.passes_endgame_acceptance(c_exp, "chase")
    assert c_fs["clear_shatters"] == c_exp["clear_shatters"]

    # (C) Comet supports truncated to [:4] non-Comet supports identically in sim and export!
    mc_4 = ["Boundless Energy II", "Cold Mastery", "Efficiency II", "Magnified Area II"]
    mc_5 = [*mc_4, "Spell Cascade"]
    mc_sa = ["Efficiency II", "Close Combat II", "Elemental Armament II", "Concentrated Area", "Ice Bite II"]
    r_mc4 = opt._eval_endgame_record_on_tmap(
        dict(
            chase,
            travel_map=None,
            amulet_mode="absent_coea",
            use_solar_amulet=False,
            use_withering_presence=False,
            ring_original_sin=False,
            gear_suffix_profile="balanced",
            meta_trigger_mode="coea_comet",
            meta_comet_supports=mc_4,
            sa_supports_override=mc_sa,
            supports_list=mc_sa,
            use_mana_remnants=True,
            use_wind_dancer=False,
            clarity_tier=0,
            precision_tier=0,
            use_blink=False,
        ),
        "chase",
        travel_map=None,
        detailed=True,
    )
    r_mc5 = opt._eval_endgame_record_on_tmap(
        dict(
            chase,
            travel_map=None,
            amulet_mode="absent_coea",
            use_solar_amulet=False,
            use_withering_presence=False,
            ring_original_sin=False,
            gear_suffix_profile="balanced",
            meta_trigger_mode="coea_comet",
            meta_comet_supports=mc_5,
            sa_supports_override=mc_sa,
            supports_list=mc_sa,
            use_mana_remnants=True,
            use_wind_dancer=False,
            clarity_tier=0,
            precision_tier=0,
            use_blink=False,
        ),
        "chase",
        travel_map=None,
        detailed=True,
    )
    assert r_mc4 is not None and r_mc5 is not None
    assert r_mc4["monk_open_diag"]["meta_comet_boss_dps"] > 0.0
    assert r_mc4["monk_open_diag"]["meta_comet_boss_dps"] == r_mc5["monk_open_diag"]["meta_comet_boss_dps"]

    # #8: Choir of the Storm grants Level 13 Lightning Bolt (12-221, avg 116.5), NOT Level 18
    choir = inv_items.make_choir_of_the_storm("late")
    assert "Grants Skill: Level 13 Lightning Bolt" in choir.unique_lines
    assert not any("Level 18 Lightning Bolt" in ln for ln in choir.unique_lines)

    # #9: Trampletoe req_str is 57 (NOT double-multiplied 86!)
    tt = inv_items.make_trampletoe("late")
    assert tt.req_str == 57

    # #11: Cache/dedup key MUST distinguish meta_comet_supports=None vs [] in BOTH optimizer and invoker_search
    rec_none = dict(late, meta_trigger_mode="coea_comet", meta_comet_supports=None)
    rec_empty = dict(late, meta_trigger_mode="coea_comet", meta_comet_supports=[])
    assert opt._endgame_loadout_dedup_key(rec_none, "late") != opt._endgame_loadout_dedup_key(rec_empty, "late")
    assert invoker_search._endgame_sig("late", rec_none, None, "det") != invoker_search._endgame_sig(
        "late", rec_empty, None, "det"
    )

    # #13: Dominus' Grasp vs Nova Projectiles EE profiles produce distinct clear radius and clear hit
    ee_base = dict(
        late,
        ascendancy="invoker",
        weapon_style="triple_ele",
        asc_nodes=["9994", "25434", "23587", "44357", "63713", "57181", "52448", "23415", "8143"],
        asc_overrides={
            "use_blizzard": True,
            "use_sunder": True,
            "use_ee": True,
            "use_grace": True,
            "use_unbound": False,
        },
        herald_mode="none",
        use_wind_dancer=False,
        use_blink=False,
        use_blasphemy_curse=False,
        extra_spirit_buff="none",
        use_whirling_blades=False,
        use_wb_glory_battery=False,
        use_blade_vortex=False,
        use_withering_presence=False,
        use_mana_remnants=False,
        ring_original_sin=False,
        belt_cowards_legacy=False,
        gear_suffix_profile="balanced+dex_gloves",
        clear_skill_mode="blade_of_night",
    )
    r_dom = opt._eval_endgame_record_on_tmap(
        dict(ee_base, ee_support_profile="ee_dominus_grasp_5link"), "late", travel_map=None, detailed=True
    )
    r_nova = opt._eval_endgame_record_on_tmap(
        dict(ee_base, ee_support_profile="ee_nova_5link"), "late", travel_map=None, detailed=True
    )
    assert r_dom is not None and r_nova is not None
    assert r_nova["clearing"]["ee_clear_radius_m"] > r_dom["clearing"]["ee_clear_radius_m"]
    assert r_dom["clearing"]["ee_clear_hit"] > r_nova["clearing"]["ee_clear_hit"]
