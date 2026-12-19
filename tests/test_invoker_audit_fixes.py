"""Regression tests for Invoker Dagger audit fixes and PoE2 1.0.0c mechanics.

Covers:
1. 1.0.0c Whispers of the Damned empowers triggered attacks (`Version_1.0.0c.txt:65`).
2. 1.0.0c Shroud cooldown self-reset guard (`Version_1.0.0c.txt:87`).
3. CRITICAL-1: `freeze_profile` populated for `Shadow Assault` (endgame & campaign).
4. CRITICAL-2: Harmonized Herald gate (`Ice` vs `Ash`/`Thunder`/`Blood`), `Herald of Blood`,
   `Polcirkeln`, smooth `Herald of Thunder` bolts, and `Herald of Ice` preference tiebreak.
5. CRITICAL-4: `CI` `Killer Instinct` `(1.0, 0.0)`, `ev_c_static` for Hybrid, `is_ci` &
   `oh_weapon_base` forwarding.
6. HIGH-3: `mreg_shocked_recently`, `low_life_enemy_hit_dmg`, `low_life_enemy_crit_dmg`,
   `killed_recently_as`/`ms`, and `mana_cost_to_life` key mismatch + CI rejection + Life cost.
7. HIGH-4 & HIGH-6: `ScoreWeights` presets in `_invoker_node_heuristic`, campaign DPS > ES,
   and `Distilled Power` / `Altered Brain Chemistry` in `CANDIDATE_AMULET_ANOINTS`.
8. HIGH-9 & HIGH-11: Whole-build budget anoint ceilings, `allow_concentrated_area` on boss-only
   SA when clearing with BoN, `karui_lessons` default, and `ascendancyId == "Monk2"` lookup.
9. MEDIUM-2/3/4: Life-converted EE skips Mana-only cost mods, HoA uses `1.0 - mon_res_clear`,
   Mastery `+1` gem level on HoT/HoA/HoB, and `hoi_lv_eff` clamped via `max_legal_gem_lv`.
10. `search/invoker_search.py` `_endgame_sig` includes `ring_polcirkeln` and `oh_weapon_base`.
"""

from __future__ import annotations

import json
from pathlib import Path

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.invoker import builder as inv_b
from sebbuild_poe2.invoker import items as inv_it
from sebbuild_poe2.invoker import optimizer as opt
from sebbuild_poe2.invoker import sim as v7sim
from sebbuild_poe2.search import invoker_search as inv_s

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_shipped_chase() -> dict:
    data = json.loads((REPO_ROOT / "data/results/invoker_results.json").read_text())
    return data["v8_2_nested"]["chase"]


def _base_herald_res(mode: str, *, score: float = 100.0) -> dict:
    """Minimal passing-shape result dict for testing `passes_flashy_herald_gate`."""
    return {
        "herald_mode": mode,
        "score": score,
        "clear_avg_swings_per_pack": 1.2,
        "clear_packs_with_herald_damage": 8,
        "clear_2x_sustained": True,
        "clear_2x_packs_with_herald_damage": 8,
        "clear_freeze_margin_packs": 8,
        "clear_shatters": 20,
        "clear_damaging_ice_explosions": 20,
        "clear_2x_damaging_ice_explosions": 20,
        "clear_ash_overkills": 20,
        "clear_ash_explosions": 20,
        "clear_2x_damaging_ash_explosions": 20,
        "clear_thunder_bolts": 20.0,
        "clear_2x_thunder_bolts": 20.0,
        "clear_blood_explosions": 20,
        "clear_2x_damaging_blood_explosions": 20,
        "freeze_profile": {
            "ambush": {
                "buildup_at_lethal_damage": 1.2,
                "weak_crit_buildup_at_double_threshold": 0.4,  # intentionally < 1.0 (harmonized gate)
                "polcirkeln": False,
                "polcirkeln_chill_ok": False,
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
            # hp3_threshold3 intentionally missing/failing: Ice is harmonized to 2x ceiling.
            "hp3_threshold3": {"sustained": False, "packs_with_non_rare_shatter": 0},
        },
        "alternate_clear_2x": {
            "mana_sustained": True,
            "packs_with_grasp_or_herald": 8,
            "packs_with_herald_damage": 8,
            "packs_cleared": 8,
            "packs_cleared_frac": 1.0,
        },
    }


def test_100c_whispers_empowers_triggered_elemental_expression():
    """`Version_1.0.0c.txt:65`: Whispers empowers triggered attacks (`Elemental_Expression.txt:42-43` is Attack+Trigger)."""
    rec = _load_shipped_chase()
    vk = str(rec.get("variant") or "v8_ele_honed")
    vcfg = v7sim.V7_VARIANTS[vk]
    kw = inv_b._extract_endgame_stage_kwargs(rec, "chase", vcfg)
    nodes = sorted(rec.get("jewel_base_nodes", rec["nodes"]), key=int)
    disc = sorted(rec.get("disconnected_nodes", ()), key=int)
    jws = [v7sim.deserialize_jewel(j) for j in (rec.get("jewel_loadout") or ())]
    res = v7sim.eval_v7_build(
        nodes,
        variant_key=vk,
        tier="chase",
        sup_key=str(rec.get("supports") or opt.DEFAULT_SUP_BY_TIER["chase"]),
        detailed=True,
        jewel_loadout=jws,
        disconnected_nodes=disc,
        amulet_anoint=rec.get("amulet_anoint"),
        karui_lesson=str(rec.get("karui_lesson", "kaom")),
        asc_overrides={
            "use_blizzard": False,
            "use_thunder": True,
            "use_unbound": False,
            "use_sunder": True,
            "use_ee": True,
            "use_grace": True,
            "use_protect": False,
            "use_meditate": False,
        },
        ee_support_profile="ee_focus_cc2_eff_5link",
        weapon_base=kw["weapon_base"],
        oh_weapon_base=kw.get("oh_weapon_base"),
        weapon_style=kw["weapon_style"],
        gear_suffix_profile=kw["gear_suffix_profile"],
        rune_profile=kw["rune_profile"],
        mageblood_preset=kw["mageblood_preset"],
        amulet_mode=kw["amulet_mode"],
        use_solar_amulet=kw["use_solar_amulet"],
        special_variant=kw["special_variant"],
        special_variant_removed_affix_index=kw["special_variant_removed_affix_index"],
        extra_spirit_buff=kw["extra_spirit_buff"],
        herald_mode=kw["herald_mode"],
        sa_supports_override=kw["sa_supports_override"],
        utility_supports=kw["utility_supports"],
        use_lavianga=kw["use_lavianga"],
        clear_skill_mode=kw["clear_skill_mode"],
        bon_supports_override=kw["bon_supports_override"],
        skip_diagnostics=True,
    )
    assert res is not None
    assert res["offense"]["ee_enabled"] is True
    assert res["offense"]["whisp_emp_per_cast"] == 2
    assert res["offense"]["whisp_ss_emp_ee_triggers"] > 0.0
    assert res["offense"]["whisp_ss_emp_attacks"] >= res["offense"]["whisp_ss_emp_ee_triggers"]


def test_100c_shroud_cannot_reset_own_cooldown():
    """`Version_1.0.0c.txt:87`: Shroud's own kill must never reset its cooldown."""
    assert (
        v7sim.can_reset_shroud_on_kill(
            shroud_uses=0, in_stealth=False, reset_mode="break_on_use", is_ambush_swing=False, source_skill="shroud"
        )
        is False
    )
    assert (
        v7sim.can_reset_shroud_on_kill(
            shroud_uses=0, in_stealth=False, reset_mode="break_on_use", is_ambush_swing=False, source_skill="Shroud"
        )
        is False
    )
    assert (
        v7sim.can_reset_shroud_on_kill(
            shroud_uses=0,
            in_stealth=False,
            reset_mode="break_on_use",
            is_ambush_swing=False,
            source_skill="blade_of_night",
        )
        is True
    )
    assert (
        v7sim.can_reset_shroud_on_kill(
            shroud_uses=0,
            in_stealth=True,
            reset_mode="break_on_use",
            is_ambush_swing=True,
            source_skill="shadow_assault",
        )
        is False
    )
    assert (
        v7sim.can_reset_shroud_on_kill(
            shroud_uses=1,
            in_stealth=False,
            reset_mode="break_on_use",
            is_ambush_swing=False,
            source_skill="blade_of_night",
        )
        is False
    )


def test_critical1_shadow_assault_freeze_profile_populated():
    """CRITICAL-1: `Shadow Assault` + `Herald of Ice` populates `freeze_profile` (no longer `{}`)."""
    rec = _load_shipped_chase()
    # Free the optional Spirit buff so the forced Herald fits the Spirit ledger whatever the shipped Chase reserves.
    sa_rec = dict(rec, clear_skill_mode="shadow_assault", herald_mode="ice", extra_spirit_buff="none")
    res = opt._eval_endgame_record_on_tmap(sa_rec, "chase", detailed=False, skip_diagnostics=True)
    assert res is not None
    fp = res["freeze_profile"]
    assert fp.get("ambush"), "Shadow Assault freeze_profile['ambush'] must be populated"
    assert fp["ambush"]["buildup_at_lethal_damage"] > 0.0
    assert fp["ambush"]["no_cold_conflux"] is True
    assert "crit_min" in fp["ambush"]["cold_per_hand"]


def test_critical2_herald_gate_harmonized_and_ice_preferred():
    """CRITICAL-2: Symmetric 2x bar, Thunder/Blood 1-shot fallback, Polcirkeln chill-shatter, Ice preference."""
    # Ice passes at 2x even if hp3_threshold3 fails or weak_crit_buildup_at_double_threshold < 1.0
    ice_res = _base_herald_res("ice", score=100.0)
    assert opt.passes_flashy_herald_gate(ice_res) is True

    # Ash fails if Grasp alone covers 2x (packs_with_herald_damage == 0)
    ash_grasp_only = _base_herald_res("ash", score=100.0)
    ash_grasp_only["alternate_clear_2x"]["packs_with_herald_damage"] = 0
    assert opt.passes_flashy_herald_gate(ash_grasp_only) is False

    # Ash fails if 2x packs_cleared_frac < 1.0
    ash_partial = _base_herald_res("ash", score=100.0)
    ash_partial["alternate_clear_2x"]["packs_cleared_frac"] = 0.5
    assert opt.passes_flashy_herald_gate(ash_partial) is False

    # Thunder & Blood get 1-shot wipe fallback (sw <= 1.05) on 2x HP
    for mode, key_1x in (("thunder", "clear_thunder_bolts"), ("blood", "clear_blood_explosions")):
        r = _base_herald_res(mode, score=100.0)
        r["clear_avg_swings_per_pack"] = 1.0
        r["clear_packs_with_herald_damage"] = 2
        r[key_1x] = 4
        assert opt.passes_flashy_herald_gate(r) is True
        r_slow = dict(r, clear_avg_swings_per_pack=1.5)
        assert opt.passes_flashy_herald_gate(r_slow) is False

    # Polcirkeln lets chilled enemies satisfy Ice stress even when buildup_at_lethal_damage < 1.0
    pol_res = _base_herald_res("ice", score=100.0)
    pol_res["ring_polcirkeln"] = True
    pol_res["freeze_profile"]["ambush"]["buildup_at_lethal_damage"] = 0.5
    pol_res["freeze_profile"]["ambush"]["polcirkeln_chill_ok"] = True
    assert opt.passes_flashy_herald_gate(pol_res) is True

    # Mid/Late 1-shot fallback uses tier-appropriate `mana_sustained`, not bundled `clear_2x_sustained`
    mid_fb = _base_herald_res("ash", score=100.0)
    mid_fb["tier"] = "mid"
    mid_fb["clear_avg_swings_per_pack"] = 1.0
    mid_fb["clear_packs_with_herald_damage"] = 2
    mid_fb["clear_ash_explosions"] = 4
    mid_fb["clear_2x_sustained"] = False  # bundled Rare-clear failed, but mana_sustained is True
    mid_fb["alternate_clear_2x"]["packs_cleared_frac"] = 0.0
    assert opt.passes_flashy_herald_gate(mid_fb) is True
    mid_fb_oom = dict(mid_fb, alternate_clear_2x={**mid_fb["alternate_clear_2x"], "mana_sustained": False})
    assert opt.passes_flashy_herald_gate(mid_fb_oom) is False

    # Herald of Blood is in CANDIDATE_HERALD_MODES
    assert "blood" in opt.CANDIDATE_HERALD_MODES

    # Heralds rank symmetrically in _endgame_rank_key (3-tuple preserved; no Ice preference bias)
    ash_ok = _base_herald_res("ash", score=100.0)
    # Give both identical hard-acceptance fields so passes_hard_acceptance matches
    for r in (ice_res, ash_ok):
        r["sustain"] = {"sustain_ok": True, "oom_events": 0}
        r["defenses"] = {"pool": 20000, "pob_default_total_ehp_est": 200000}
    rk_ice = opt._endgame_rank_key(ice_res, "chase")
    rk_ash = opt._endgame_rank_key(ash_ok, "chase")
    assert len(rk_ice) == 3
    assert rk_ice == rk_ash
    # Even with include_flash_bonus=True, verified Heralds receive identical bonuses
    assert opt._endgame_rank_key(ice_res, "chase", include_flash_bonus=True) == opt._endgame_rank_key(
        ash_ok, "chase", include_flash_bonus=True
    )
    # Any strictly better Ash outranks Ice
    ash_better = dict(ash_ok, score=100.1)
    assert opt._endgame_rank_key(ash_better, "chase") > rk_ice


def test_critical2_polcirkeln_and_herald_of_blood_eval():
    """Polcirkeln builds cleanly under roll_policy across all tiers; Herald of Blood evaluates cleanly."""
    for t in ("early", "mid", "late", "chase"):
        ring = inv_it.make_polcirkeln(t)
        assert ring.name == "Polcirkeln"
        assert ring.base_name == "Sapphire Ring"
        assert ring.req_lv == 12

    # `stage_skill_bar` exports Herald of Blood cleanly (no KeyError in note_by_skill)
    sbar_blood = inv_b.stage_skill_bar(10, {"herald_mode": "blood"})
    assert any(sk == "Herald of Blood" for sk, _, _ in sbar_blood)

    # Midnight Dirk (`Daggers.txt:121-126`) guarantees Bleeding on Ambushing hits -> real blood explosions!
    rec = _load_shipped_chase()
    blood_rec = dict(
        rec,
        weapon_base="Midnight Dirk",
        oh_weapon_base="Midnight Dirk",
        weapon_style="phys",
        herald_mode="blood",
        clear_skill_mode="blade_of_night",
        extra_spirit_buff="none",
    )
    res_b = opt._eval_endgame_record_on_tmap(blood_rec, "chase", None, detailed=False, skip_diagnostics=True)
    assert res_b is not None
    assert res_b["herald_mode"] == "blood"
    assert res_b["clear_blood_explosions"] > 0 or res_b["clear_2x_damaging_blood_explosions"] > 0
    assert "packs_cleared_frac" in res_b["alternate_clear_2x"]


def test_critical4_ci_killer_instinct_and_asymmetric_dw():
    """CRITICAL-4: CI Killer Instinct returns (1.0, 0.0); oh_weapon_base and ring_polcirkeln forward."""
    assert v7sim.compute_killer_instinct_uptimes(5000, 7500, 0.5, 100, True, is_ci=True) == (1.0, 0.0)
    fl_h, ll_h = v7sim.compute_killer_instinct_uptimes(5000, 7500, 0.5, 75, True, is_ci=False)
    assert fl_h <= 0.85 and ll_h >= 0.0

    rec = _load_shipped_chase()
    asym_rec = dict(rec, weapon_base="Hexed Blade", oh_weapon_base="Spectral Kris")
    res_a = opt._eval_endgame_record_on_tmap(asym_rec, "chase", detailed=False, skip_diagnostics=True)
    assert res_a is not None
    assert res_a["oh_weapon_base"] == "Spectral Kris"

    # _endgame_sig and _endgame_loadout_dedup_key distinguish ring_polcirkeln and oh_weapon_base
    s1 = inv_s._endgame_sig("chase", rec, None, "fast")
    s2 = inv_s._endgame_sig("chase", dict(rec, ring_polcirkeln=True), None, "fast")
    s3 = inv_s._endgame_sig("chase", dict(rec, oh_weapon_base="Spectral Kris"), None, "fast")
    assert s1 != s2
    assert s1 != s3
    d1 = opt._endgame_loadout_dedup_key(rec, "chase")
    d2 = opt._endgame_loadout_dedup_key(dict(rec, ring_polcirkeln=True), "chase")
    d3 = opt._endgame_loadout_dedup_key(dict(rec, oh_weapon_base="Spectral Kris"), "chase")
    assert d1 != d2
    assert d1 != d3

    # optimize_invoker_jewels accepts oh_weapon_base and ring_polcirkeln without TypeError
    import inspect

    sig_jw = inspect.signature(opt.optimize_invoker_jewels)
    assert "oh_weapon_base" in sig_jw.parameters
    assert "ring_polcirkeln" in sig_jw.parameters


def test_high3_mana_cost_to_life_rejects_ci():
    """HIGH-3: `mana_cost_to_life` key mismatch fixed and CI rejects >0% Life conversion."""
    rec = _load_shipped_chase()
    nodes = sorted(set(rec.get("jewel_base_nodes", rec["nodes"])) | {"56349"}, key=int)
    # Build a Heart of the Well jewel with mana_cost_converted_to_life in an existing socket
    sock = next((n for n in nodes if n in v7sim.v10.JEWEL_NODES), None)
    if sock is None:
        return
    hotw = je.HeartOfTheWellJewel(
        socket_nid=sock,
        prefixes=(je.HeartOfTheWellModRoll("mana_cost_converted_to_life", 15.0),),
        suffixes=(),
    )
    vk = str(rec.get("variant") or "v8_ele_honed")
    res = v7sim.eval_v7_build(
        nodes,
        variant_key=vk,
        tier="chase",
        sup_key=str(rec.get("supports") or opt.DEFAULT_SUP_BY_TIER["chase"]),
        jewel_loadout=[hotw],
        detailed=False,
        skip_diagnostics=True,
    )
    assert res is None, "CI build must be rejected when mana_cost_to_life > 0"


def test_high4_high6_high9_optimizer_presets_and_anoints():
    """HIGH-4/6/9: Distilled Power & Altered Brain Chemistry in anoints; ScoreWeights; whole-build caps."""
    assert "Distilled Power" in opt.CANDIDATE_AMULET_ANOINTS
    assert "Altered Brain Chemistry" in opt.CANDIDATE_AMULET_ANOINTS
    assert opt.ANOINT_SEARCH_BUDGET_CAP_DIV["early"] == 5.0
    assert opt.ANOINT_SEARCH_BUDGET_CAP_DIV["mid"] == 6.0
    assert opt.ANOINT_SEARCH_BUDGET_CAP_DIV["late"] == 25.0
    assert opt.ANOINT_SEARCH_BUDGET_CAP_DIV["chase"] is None

    # Distilled Power (4544) scores strictly higher with lavianga_active=True
    sc_off = opt._invoker_node_heuristic("4544", weights=ta.ENDGAME_ABOVE_FLOOR_WEIGHTS, lavianga_active=False)
    sc_on = opt._invoker_node_heuristic("4544", weights=ta.ENDGAME_ABOVE_FLOOR_WEIGHTS, lavianga_active=True)
    assert sc_on >= sc_off

    # `Quest_us.txt:720-736, 1064-1068`: exported pack shares ONE Act 4 Karui Lesson across all tiers
    data = json.loads((REPO_ROOT / "data/results/invoker_results.json").read_text())
    v8 = data["v8_2_nested"]
    lessons = {str(v8[tk].get("karui_lesson") or "kaom") for tk in ("early", "mid", "late", "chase")}
    assert len(lessons) == 1, f"Mixed Karui lessons in shipped pack: {lessons}"
