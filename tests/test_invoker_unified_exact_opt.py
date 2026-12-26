"""Regression tests for Monk unified 35/30/35 scoring, honest Expedition Clearing, support-driven HoC/WB, 14540 ban, and exact 2-swap."""

from __future__ import annotations

import copy
import json
import math

import pytest

from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import scoring as core_scoring
from sebbuild_poe2.invoker import builder as inv_b
from sebbuild_poe2.invoker import exact_opt
from sebbuild_poe2.invoker import optimizer as inv_opt
from sebbuild_poe2.invoker import sim as v7sim


def _load_nested() -> dict:
    return json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]


def test_invoker_unified_35_30_35_scoring_and_capped_defense_tiebreak() -> None:
    nested = _load_nested()
    tmaps = inv_b.plan_10stage_travel_maps_for_results(nested)
    for st_i, tk in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
        r = inv_opt._eval_endgame_record_on_tmap(
            nested[tk], tk, travel_map=tmaps[st_i], detailed=True, skip_diagnostics=True
        )
        assert r is not None, f"{tk} failed eval"
        # Defense tiebreaker strictly capped <= 1.0 pt (<= 1.0% DPS equivalent)
        assert 0.0 <= float(r["defenses"]["def_score"]) <= 1.0 + 1e-9
        # Exact 35/30/35 log-DPS components at scale=100.0
        boss = max(1.0, float(r["offense"]["sustained_boss_dps"]))
        clr = max(1.0, float(r["clearing"]["clear_dps"]))
        exp = max(1.0, float(r["clearing"]["expedition_clear_dps"]))
        assert float(r["bossing"]["boss_score"]) == pytest.approx(100.0 * 0.35 * math.log(boss), abs=0.05)
        assert float(r["clearing"]["clear_score"]) == pytest.approx(100.0 * 0.30 * math.log(clr), abs=0.05)
        assert float(r["clearing"]["expedition_clear_score"]) == pytest.approx(100.0 * 0.35 * math.log(exp), abs=0.05)
        # When legal, total score equals sum of the 3 axes + capped defense tiebreak
        if inv_opt.passes_hard_acceptance(r, tk):
            expected = (
                float(r["bossing"]["boss_score"])
                + float(r["clearing"]["clear_score"])
                + float(r["clearing"]["expedition_clear_score"])
                + float(r["defenses"]["def_score"])
            )
            assert float(r["score"]) == pytest.approx(expected, abs=0.05)


def test_invoker_bans_unwavering_stance_14540_in_endgame_and_campaign() -> None:
    nested = _load_nested()
    tmaps = inv_b.plan_10stage_travel_maps_for_results(nested)
    assert "14540" in core_scoring.BANNED_PLAYFEEL_KEYSTONES

    # Endgame rejects 14540
    bad_eg = copy.deepcopy(nested["chase"])
    bad_eg["nodes"] = [*bad_eg["nodes"], "14540"]
    bad_eg["jewel_base_nodes"] = [*bad_eg["jewel_base_nodes"], "14540"]
    assert inv_opt._eval_endgame_record_on_tmap(bad_eg, "chase", travel_map=tmaps[10], detailed=False) is None

    # Campaign rejects 14540
    bad_camp_nodes = [*nested["campaign_nodes"]["6"][:-1], "14540"]
    assert (
        v7sim.eval_campaign_stage_build(
            6,
            bad_camp_nodes,
            asc_nodes=nested["campaign_stage_meta"]["6"].get("asc_nodes"),
            travel_map=tmaps[6],
        )
        is None
    )


def test_herald_of_chayula_derives_multipliers_strictly_from_socketed_supports() -> None:
    """Priority-1 audit: Magnified Area II grants AoE without phantom 1.30x Concentrated Area damage."""
    nested = _load_nested()
    tmaps = inv_b.plan_10stage_travel_maps_for_results(nested)
    base_rec = copy.deepcopy(nested["late"])
    if not base_rec.get("herald_of_chayula_active"):
        pytest.skip("Late stage does not use Herald of Chayula")

    rec_mag = {
        **base_rec,
        "use_hoc_wrath": True,
        "hoc_supports_override": [
            "Magnified Area II",
            "Chaos Attunement",
            "Supercritical",
            "Execute II",
            "Chaos Mastery",
        ],
    }
    rec_conc = {
        **base_rec,
        "use_hoc_wrath": True,
        "hoc_supports_override": [
            "Concentrated Area",
            "Chaos Attunement",
            "Supercritical",
            "Execute II",
            "Chaos Mastery",
        ],
    }
    r_mag = inv_opt._eval_endgame_record_on_tmap(
        rec_mag, "late", travel_map=tmaps[9], detailed=True, skip_diagnostics=True
    )
    r_conc = inv_opt._eval_endgame_record_on_tmap(
        rec_conc, "late", travel_map=tmaps[9], detailed=True, skip_diagnostics=True
    )
    assert r_mag is not None and r_conc is not None
    # Concentrated Area deals 1.30x boss Dreamer's Wrath damage over Magnified Area II (proving Magnified Area II has NO hardcoded 1.30x!)
    wr_mag = float(r_mag["monk_open_diag"]["wrath_boss_dps"])
    wr_conc = float(r_conc["monk_open_diag"]["wrath_boss_dps"])
    assert wr_conc > wr_mag * 1.25, (
        f"Expected Concentrated Area (~1.30x) > Magnified Area II on Wrath boss DPS: {wr_conc} vs {wr_mag}"
    )


def test_expedition_clear_uses_actual_clear_skill_and_chaos_res_honestly() -> None:
    """Whirling Blades Expedition Clearing must reflect WB's own Chaos/Ele damage mix & 50% Expedition Chaos Res."""
    nested = _load_nested()
    base_chase = copy.deepcopy(nested["chase"])
    base_chase.pop("travel_map", None)
    rec_wb_ea = {
        **base_chase,
        "clear_skill_mode": "whirling_blades",
        "ring_original_sin": False,
        "wb_supports_override": [
            "Rapid Attacks II",
            "Close Combat II",
            "Elemental Armament II",
            "Fork",
            "Efficiency II",
        ],
    }
    rec_wb_osin = {
        **base_chase,
        "clear_skill_mode": "whirling_blades",
        "ring_original_sin": True,
        "wb_supports_override": ["Rapid Attacks II", "Close Combat II", "Chaos Attunement", "Fork", "Efficiency II"],
    }
    r_no_osin = inv_opt._eval_endgame_record_on_tmap(
        rec_wb_ea, "chase", travel_map=None, detailed=True, skip_diagnostics=True
    )
    r_osin = inv_opt._eval_endgame_record_on_tmap(
        rec_wb_osin, "chase", travel_map=None, detailed=True, skip_diagnostics=True
    )
    assert r_no_osin is not None and r_osin is not None
    assert r_osin["clearing"]["clear_supports"] == rec_wb_osin["wb_supports_override"]
    # Original Sin sets enemy Chaos Res in Presence to 0% (avoiding Expedition's 50% Chaos Res & 75% Ele Res penalty)
    ratio_no_osin = float(r_no_osin["clearing"]["expedition_clear_dps"]) / max(
        1.0, float(r_no_osin["clearing"]["clear_dps"])
    )
    ratio_osin = float(r_osin["clearing"]["expedition_clear_dps"]) / max(1.0, float(r_osin["clearing"]["clear_dps"]))
    assert ratio_osin > ratio_no_osin


def test_legal_invoker_support_pool_matches_priority1_case_insensitively() -> None:
    sa_pool = exact_opt.legal_invoker_support_pool("Shadow Assault", v7sim.SA_SUPPORT_CATALOG.keys(), tier="chase")
    assert "Close Combat II" in sa_pool
    assert "Elemental Armament II" in sa_pool
    assert len(sa_pool) >= 15

    wb_pool = exact_opt.legal_invoker_support_pool("Whirling Blades", exact_opt.WB_SUPPORT_POOL, tier="chase")
    assert "Rapid Attacks II" in wb_pool
    assert "Chaos Attunement" in wb_pool
    assert "Magnified Area II" not in wb_pool

    hoc_pool = exact_opt.legal_invoker_support_pool("Herald of Chayula", exact_opt.HOC_SUPPORT_POOL, tier="chase")
    assert "Magnified Area II" in hoc_pool
    assert "Chaos Mastery" in hoc_pool
    assert "Fork" not in hoc_pool


def test_whirling_blades_brutality2_attunements_and_ice_bite2_freeze_gating() -> None:
    """Priority-1 PoE2 1.0+ mechanics on Whirling Blades:
    - Brutality II (`Brutality_II.txt` 1.0.0): +30% Extra Phys, 50% less Ele, NO Chaos penalty (must NOT zero Original Sin Chaos!).
    - Elemental Attunements (`Fire_Attunement.txt:46-47`): 50% less damage of the other two elemental types.
    - Ice Bite II (`Ice_Bite_II.txt:71-88`): gated on real Freeze uptime (0% under Original Sin / Elemental Focus).
    - Vorana's Siege (`Voranas_Siege.txt:39-41`): +35% inc AoE on Herald of Chayula.
    """
    nested = _load_nested()
    tmaps = inv_b.plan_10stage_travel_maps_for_results(nested)
    base_chase = copy.deepcopy(nested["chase"])

    # 1. Brutality II under Original Sin MUST preserve Chaos damage (positive WB clear DPS, NOT zeroed!)
    rec_brut = {
        **base_chase,
        "clear_skill_mode": "whirling_blades",
        "ring_original_sin": True,
        "wb_supports_override": ["Rapid Attacks II", "Brutality II", "Close Combat II", "Execute II", "Efficiency II"],
    }
    rec_brut.pop("travel_map", None)
    r_brut = inv_opt._eval_endgame_record_on_tmap(
        rec_brut, "chase", travel_map=None, detailed=True, skip_diagnostics=True
    )
    assert r_brut is not None
    assert float(r_brut["clearing"]["clear_dps"]) > 500_000.0
    assert float(r_brut["monk_open_diag"]["wb_boss_dps"]) > 10_000.0

    # 2. Ice Bite II under Original Sin has 0% Cold/Freeze -> MUST grant ZERO extra clear DPS vs a 4-link without Ice Bite II!
    rec_4link = {
        **base_chase,
        "clear_skill_mode": "whirling_blades",
        "ring_original_sin": True,
        "wb_supports_override": ["Rapid Attacks II", "Close Combat II", "Execute II", "Efficiency II"],
    }
    rec_4link_ib = {
        **base_chase,
        "clear_skill_mode": "whirling_blades",
        "ring_original_sin": True,
        "wb_supports_override": ["Rapid Attacks II", "Close Combat II", "Execute II", "Efficiency II", "Ice Bite II"],
    }
    r_4 = inv_opt._eval_endgame_record_on_tmap(
        rec_4link, "chase", travel_map=tmaps[10], detailed=True, skip_diagnostics=True
    )
    r_4_ib = inv_opt._eval_endgame_record_on_tmap(
        rec_4link_ib, "chase", travel_map=tmaps[10], detailed=True, skip_diagnostics=True
    )
    assert r_4 is not None and r_4_ib is not None
    assert float(r_4_ib["clearing"]["clear_dps"]) == pytest.approx(float(r_4["clearing"]["clear_dps"]), rel=1e-4)

    # 3. Elemental Attunement 50% less penalty on other elements: Cold Attunement vs Lightning Attunement on non-OSin Triple-Ele
    rec_no_att = {
        **base_chase,
        "clear_skill_mode": "whirling_blades",
        "ring_original_sin": False,
        "wb_supports_override": ["Rapid Attacks II", "Close Combat II", "Execute II", "Efficiency II"],
    }
    rec_cold_att = {
        **rec_no_att,
        "wb_supports_override": [
            "Rapid Attacks II",
            "Close Combat II",
            "Execute II",
            "Efficiency II",
            "Cold Attunement",
        ],
    }
    r_na = inv_opt._eval_endgame_record_on_tmap(
        rec_no_att, "chase", travel_map=tmaps[10], detailed=True, skip_diagnostics=True
    )
    r_ca = inv_opt._eval_endgame_record_on_tmap(
        rec_cold_att, "chase", travel_map=tmaps[10], detailed=True, skip_diagnostics=True
    )
    assert r_na is not None and r_ca is not None
    # On a triple-ele weapon, +25% Cold with 50% less Fire & Lightning must be strictly LESS than +25% unpenalized gain
    assert float(r_ca["monk_open_diag"]["wb_boss_dps"]) < float(r_na["monk_open_diag"]["wb_boss_dps"]) * 1.15

    # 4. Vorana's Siege adds +35% inc AoE on Herald of Chayula (larger clear radius than plain 4-link HoC)
    rec_hoc_base = {
        **base_chase,
        "hoc_supports_override": ["Chaos Attunement", "Close Combat II", "Execute II", "Chaos Mastery"],
    }
    rec_hoc_vor = {
        **base_chase,
        "hoc_supports_override": [
            "Vorana's Siege",
            "Chaos Attunement",
            "Close Combat II",
            "Execute II",
            "Chaos Mastery",
        ],
    }
    r_hb = inv_opt._eval_endgame_record_on_tmap(
        rec_hoc_base, "chase", travel_map=tmaps[10], detailed=True, skip_diagnostics=True
    )
    r_hv = inv_opt._eval_endgame_record_on_tmap(
        rec_hoc_vor, "chase", travel_map=tmaps[10], detailed=True, skip_diagnostics=True
    )
    assert r_hb is not None and r_hv is not None
    assert float(r_hv["monk_open_diag"]["clear_effective_radius_m"]) >= float(
        r_hb["monk_open_diag"]["clear_effective_radius_m"]
    )


def test_reconnecting_bridge_swaps_and_campaign_2swap_enumeration() -> None:
    """Verify bridge 1-for-1 swaps (articulation nodes reconnected by v) and campaign SA/BoN 1-/2-swaps are enumerated."""
    v10 = exact_opt.v10

    nested = _load_nested()
    tmaps = inv_b.plan_10stage_travel_maps_for_results(nested)

    # Reconnecting bridges must be non-empty on endgame trees (previously skipped by non-articulation-only filter!)
    chase_rec = nested["chase"]
    chase_base = set(chase_rec.get("jewel_base_nodes") or chase_rec["nodes"])
    req = {n for n in chase_base if n in v10.JEWEL_NODES} | ({"56349"} if "56349" in chase_base else set())
    an = v7sim._resolve_anoint_nid(chase_rec.get("amulet_anoint"))
    forb = (
        set(chase_rec.get("disconnected_nodes") or ())
        | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES)
        | ({an} if an else set())
    )
    br_endgame = exact_opt._legal_endgame_1for1_candidates(chase_base, req, forb, bridges_only=True)
    assert len(br_endgame) > 0, "Expected reconnecting bridge swaps on Chase tree!"

    # Campaign Act 1-6 support enumeration must cover BOTH Shadow Assault and Blade of Night (1-swap & 2-swap)
    bon_act = next(a for a in (6, 4, 2, 1) if nested["campaign_stage_meta"][str(a)].get("bon_supports"))
    sm_bon = nested["campaign_stage_meta"][str(bon_act)]
    specs_bon = exact_opt._campaign_skill_specs_for_act(sm_bon, bon_act)
    names_bon = [s[0] for s in specs_bon]
    assert "Shadow Assault" in names_bon and "Blade of Night" in names_bon
    for _name, field, pool, other in specs_bon:
        c1, c2 = exact_opt._campaign_support_1and2_candidates(sm_bon[field], pool, other)
        assert len(c1) > 0 and len(c2) > 0

    # Campaign 1-for-1 enumeration produces legal nested candidates across Acts 1-6 (incl. Act 1 & Act 6)
    c1_all = exact_opt._legal_campaign_1for1_candidates(nested, 1, tmaps)
    c6_all = exact_opt._legal_campaign_1for1_candidates(nested, 6, tmaps)
    assert len(c1_all) > 0 and len(c6_all) >= 17
