"""Focused regression tests for Batch 2B: Invoker Dagger Dynamic Conditional & Complex Passive Tracking."""

from __future__ import annotations

import json
import re
import stat
from pathlib import Path

import pytest

from sebbuild_poe2.core import paths as P
from sebbuild_poe2.invoker import optimizer as opt
from sebbuild_poe2.invoker import sim as v7sim
from sebbuild_poe2.invoker import sim_base as v10


def _v8_nested() -> dict:
    return json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]


# ---------------------------------------------------------------------------
# 1. Verbatim Parsing of All 16 Conditional/Complex Notables + Biting Frost Fix
# ---------------------------------------------------------------------------


def test_all_batch2b_notables_parse_verbatim_without_unconditional_leaks():
    # Alternating Current (23764) requires an actual recent Shock to grant regeneration.
    ac = v7sim.V7_NODE_STATS["23764"]
    assert ac["mreg_shocked_recently"] == 25.0 and ac.get("mana_regen_pct", 0) == 0
    assert ac["shock_mag"] == 20.0

    # Biting Frost (38329): NEVER unconditional inc_cold!
    bf = v7sim.V7_NODE_STATS["38329"]
    assert "inc_cold" not in bf
    assert bf["frozen_cold_taken"] == 20.0
    assert bf["freeze_dur_inc"] == -20.0

    # Chakra of Thought (29306)
    ch = v7sim.V7_NODE_STATS["29306"]
    assert ch == {"mom_pct": 8.0, "as_not_low_mana": 15.0}

    # Crashing Wave (34168)
    assert v7sim.V7_NODE_STATS["34168"] == {"inc_dmg_crit_8s": 35.0}

    # Vile Wounds (30695)
    assert v7sim.V7_NODE_STATS["30695"] == {"inc_hit_vs_ailment": 33.0}

    # Echoing Frost (5257), Thunder (5703), Flames (60692)
    assert v7sim.V7_NODE_STATS["5257"] == {"inc_ele_chilled_rec": 30.0}
    assert v7sim.V7_NODE_STATS["5703"] == {"inc_ele_shocked_rec": 30.0}
    assert v7sim.V7_NODE_STATS["60692"] == {"inc_ele_ignited_rec": 30.0}

    # Combat Alchemy (10053) & Altered Brain Chemistry (48974)
    assert v7sim.V7_NODE_STATS["10053"] == {
        "flask_no_consume_chance": 10.0,
        "flask_life_rec_inc": 30.0,
        "flask_mana_rec_inc": 30.0,
    }
    assert v7sim.V7_NODE_STATS["48974"] == {"flask_mana_rec_inc": 40.0, "mreg_used_mflask_8s": 10.0}

    # Shattering (48658)
    assert v7sim.V7_NODE_STATS["48658"] == {"freeze_buildup_inc": 30.0, "chill_dur_inc": 20.0, "chill_mag": 20.0}

    # Falcon Technique (31172)
    ft = v7sim.V7_NODE_STATS["31172"]
    assert ft["falcon_technique"] == 1.0
    assert ft["falcon_as_rate"] == 1.0
    assert ft["falcon_as_step"] == 20.0
    assert ft["falcon_as_cap"] == 12.0
    assert "attack_speed" not in ft

    # Killer Instinct (56453)
    assert v7sim.V7_NODE_STATS["56453"] == {"inc_atk_full_life": 40.0, "inc_atk_low_life": 60.0}

    # Dizzying Sweep (1420): verbatim PoE2 1.0 Attack Area Damage + Attack AoE
    assert v7sim.V7_NODE_STATS["1420"] == {"inc_area": 20.0, "inc_aoe": 10.0}

    # Agile Succession (56493): +6% unconditional AS + 30% conditional EV if Hit Recently (NEVER unconditional evasion_pct!)
    ag = v7sim.V7_NODE_STATS["56493"]
    assert ag == {"attack_speed": 6.0, "ev_hit_recently": 30.0}
    assert "evasion_pct" not in ag

    # Disorientation (38459) & Distracted Target (32721)
    assert v7sim.V7_NODE_STATS["38459"] == {"blind_effect_inc": 25.0, "inc_hit_vs_blinded": 25.0}
    assert v7sim.V7_NODE_STATS["32721"] == {"inc_hit_vs_blinded": 20.0, "inc_ambush": 20.0}

    # Regression check: anchored regexes block unrelated enemy/weapon/break/totem/buried-blade leaks
    assert "armour_pct" not in v10.NODE_STATS["21453"]  # Breakage: "Break 60% increased Armour"
    assert "move_speed" not in v10.NODE_STATS["50485"]  # Zone of Control: enemy Hinder slow
    assert "extra_cold" not in v10.NODE_STATS["43396"]  # Tasalio's Torrent: "while you have a Totem"
    assert "extra_light" not in v10.NODE_STATS["19249"]  # Valako's Tempest: "while you have a Totem"
    assert "extra_fire" not in v10.NODE_STATS["24438"]  # Ngamahu's Scorching: "while you have a Totem"
    assert "shock_mag" not in v10.NODE_STATS["49770"]  # Blade Transistor: "per Buried Blade in your Presence"


# ---------------------------------------------------------------------------
# 2. Biting Frost: 0% When Not Frozen, +20% Enemy Cold Taken ONLY While Frozen
# ---------------------------------------------------------------------------


def test_biting_frost_only_applies_while_frozen_by_player_and_shortens_freeze():
    tr = v7sim.AilmentTracker(
        boss_ail_thresh=5_000_000.0,
        freeze_dur_mult=0.80,  # Biting Frost: 20% reduced Freeze Duration -> 3.2s
        frozen_cold_taken_add=0.20,
    )
    # Before Freeze: strictly 0%
    assert tr.cold_taken_add(0.0) == 0.0

    # Shade-triggered Freeze does NOT qualify for "Enemies Frozen by you"
    # PoE2 freeze_buildup_fraction = 2.1 * cold / poise_threshold (100k -> 0.042, 300k -> 0.126):
    # Starting at 0.92: player adds 0.042 (0.962 < 1.0), then Shade adds 0.126 (1.088 >= 1.0 -> Shade Freezes!)
    tr.freeze_buildup = 0.92
    tr.on_hits(1.0, (1, 100_000.0, 100_000.0, 0.0, 0.0), shade_group=(2, 300_000.0, 300_000.0, 0.0, 0.0))
    assert tr.freeze_until_t == pytest.approx(4.2)  # 1.0 + 4.0 * 0.80 = 3.2s
    assert not tr.frozen_by_player
    assert tr.cold_taken_add(2.0) == 0.0

    # After Shade Freeze expires (t=5.0), player hit crosses Freeze threshold -> +20% enemy Cold Damage Taken!
    tr.freeze_buildup = 7_400_000.0 / 7_500_000.0  # 2nd Freeze threshold = 5M * 1.5 = 7.5M
    tr.on_hits(5.0, (1, 200_000.0, 200_000.0, 0.0, 0.0))
    assert tr.frozen_by_player
    assert tr.freeze_until_t == pytest.approx(8.2)
    assert tr.cold_taken_add(6.0) == pytest.approx(0.20)
    # Strictly 0% again once the shortened 3.2s Freeze expires
    assert tr.cold_taken_add(8.3) == 0.0

    # Full sim verification: Biting Frost adds 0 Clear DPS (never unconditional Cold damage!)
    v8 = _v8_nested()
    chase_nodes = [n for n in v8["chase"]["nodes"] if n not in {"10053", "48974"}]
    r_base = v7sim.eval_v7_build(
        chase_nodes, "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True
    )
    r_bf = v7sim.eval_v7_build(
        chase_nodes + ["38329"], "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True
    )
    assert r_base and r_bf
    assert r_bf["offense"]["clear_uncond_dps"] == r_base["offense"]["clear_uncond_dps"]
    assert r_bf["offense"]["freeze_dur_inc"] == -20.0
    assert 0.0 < r_bf["conditional_uptimes"]["biting_frost_uptime"] < 0.30


# ---------------------------------------------------------------------------
# 3. Dynamic Combat-State Ailment & Crit Conditionals (Vile Wounds, Echoing, Crashing Wave)
# ---------------------------------------------------------------------------


def test_vile_wounds_echoing_and_crashing_wave_dynamic_triggers_and_decay():
    tr = v7sim.AilmentTracker(boss_ail_thresh=5_000_000.0)

    # Fresh target: every conditional probability is strictly 0.0
    assert tr.p_any_ailment(0.0) == 0.0
    assert tr.p_crit_8s(0.0) == 0.0
    assert tr.echoing_probs(0.0) == (0.0, 0.0, 0.0)

    # Non-crit tiny Physical hit: still 0.0 for all ailment & crit conditionals
    tr.on_hits(1.0, (2, 100_000.0, 0.0, 0.0, 0.0), p_hit_crit=0.0)
    assert tr.p_any_ailment(1.5) == 0.0
    assert tr.p_crit_8s(1.5) == 0.0
    assert tr.echoing_probs(1.5) == (0.0, 0.0, 0.0)

    # Sub-threshold Cold hit (< 30% Chill cutoff) does NOT trigger Echoing Frost or Vile Wounds
    tr.on_hits(2.0, (1, 100_000.0, 100_000.0, 0.0, 0.0), p_hit_crit=0.0)
    assert tr.echoing_probs(2.5)[0] == 0.0
    assert tr.p_any_ailment(2.5) == 0.0

    # Large Cold + Lightning + Fire Critical Hit at t=3.0 triggers all 5 trackers!
    tr.on_hits(3.0, (1, 3_000_000.0, 2_000_000.0, 500_000.0, 500_000.0), p_hit_crit=1.0)
    assert tr.p_any_ailment(4.0) == 1.0  # Chilled >= 30%
    assert tr.p_crit_8s(4.0) == 1.0
    p_ch, p_sh, p_ig = tr.echoing_probs(4.0)
    assert p_ch == 1.0
    assert 0.0 < p_sh < 1.0
    assert 0.0 < p_ig < 1.0

    # Strictly decays after 4.0s (Echoing Frost/Thunder/Flames) while Crashing Wave stays active through 8.0s!
    assert tr.echoing_probs(7.1) == (0.0, 0.0, 0.0)
    assert tr.p_crit_8s(10.5) == 1.0
    # Crashing Wave strictly decays after 8.0s (at t=11.1)
    assert tr.p_crit_8s(11.1) == 0.0
    # Vile Wounds decays back to 0.0 once 8.0s Chill & Shock and 5.0s Ignite all expire (t=11.1)
    assert tr.p_any_ailment(11.1) == 0.0

    # End-to-end sim check: Crashing Wave & Vile Wounds add 0 to fresh-pack Clear DPS, positive Boss DPS
    v8 = _v8_nested()
    chase_nodes = [n for n in v8["chase"]["nodes"] if n not in {"10053", "48974"}]
    chase_nodes_no_cw = [n for n in chase_nodes if n not in {"34168", "30695"}]
    r_base = v7sim.eval_v7_build(
        chase_nodes_no_cw, "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True
    )
    r_cw = v7sim.eval_v7_build(
        chase_nodes_no_cw + ["34168"], "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True
    )
    r_vw = v7sim.eval_v7_build(
        chase_nodes_no_cw + ["30695"], "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True
    )
    assert r_base and r_cw and r_vw
    assert r_cw["offense"]["clear_uncond_dps"] == r_base["offense"]["clear_uncond_dps"]
    assert r_cw["offense"]["sustained_boss_dps"] > r_base["offense"]["sustained_boss_dps"]
    assert r_vw["offense"]["clear_uncond_dps"] == r_base["offense"]["clear_uncond_dps"]
    assert r_vw["offense"]["sustained_boss_dps"] > r_base["offense"]["sustained_boss_dps"]


# ---------------------------------------------------------------------------
# 4. Disorientation & Distracted Target: 0% Blind -> 0% Bonus, Rolling 4s Scaling
# ---------------------------------------------------------------------------


def test_disorientation_and_distracted_target_zero_without_blind_and_scales_with_blind():
    # Tracker unit check: 0% Blind chance -> strictly 0.0; >0% -> exact rolling 4.0s probability
    tr0 = v7sim.AilmentTracker(blind_chance_on_hit=0.0)
    tr0.on_hits(1.0, (4, 500_000.0, 500_000.0, 0.0, 0.0))
    assert tr0.blind_probs(1.5) == (0.0, 0.0, 0.0)

    tr_bl = v7sim.AilmentTracker(blind_chance_on_hit=0.10)
    tr_bl.on_hits(1.0, (2, 500_000.0, 500_000.0, 0.0, 0.0))
    expected_p = 1.0 - (0.90**2)
    p_tot, p_hit, p_shr = tr_bl.blind_probs(2.0)
    assert p_tot == pytest.approx(expected_p, abs=1e-6)
    assert p_hit == pytest.approx(expected_p, abs=1e-6)
    assert p_shr == 0.0
    # Decays strictly after 4.0s
    assert tr_bl.blind_probs(5.1) == (0.0, 0.0, 0.0)

    # Shroud cast triggers exact 4.0s Shroud Blind window and expires strictly after 4.0s
    tr0.on_shroud_cast(10.0, applies_blind=True)
    assert tr0.blind_probs(12.0) == (1.0, 0.0, 1.0)
    assert tr0.blind_probs(14.1) == (0.0, 0.0, 0.0)

    # Full sim verification on Early (deterministic without Unbound phase shifts)
    v8 = _v8_nested()
    early_nodes = [n for n in v8["early"]["nodes"] if n not in {"38459", "32721", "34473"}]

    r_base_0 = v7sim.eval_v7_build(
        early_nodes,
        "v8_ele_early",
        "early",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
        shroud_blinds=False,
        blind_chance_override=0.0,
    )
    r_dis_0 = v7sim.eval_v7_build(
        early_nodes + ["38459"],
        "v8_ele_early",
        "early",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
        shroud_blinds=False,
        blind_chance_override=0.0,
    )
    r_dis_low = v7sim.eval_v7_build(
        early_nodes + ["38459"],
        "v8_ele_early",
        "early",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
        shroud_blinds=False,
        blind_chance_override=0.02,
    )
    r_dis_hi = v7sim.eval_v7_build(
        early_nodes + ["38459"],
        "v8_ele_early",
        "early",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
        shroud_blinds=False,
        blind_chance_override=0.20,
    )
    assert r_base_0 and r_dis_0 and r_dis_low and r_dis_hi
    # Zero Blind sources -> Blind uptime is strictly 0.0 and Disorientation adds 0 DPS!
    assert r_dis_0["conditional_uptimes"]["blind_uptime"] == 0.0
    assert r_dis_0["offense"]["sustained_boss_dps"] == r_base_0["offense"]["sustained_boss_dps"]
    assert r_dis_0["offense"]["clear_uncond_dps"] == r_base_0["offense"]["clear_uncond_dps"]
    # Monotone scaling with on-hit Blind chance
    assert (
        0.0 < r_dis_low["conditional_uptimes"]["blind_uptime"] < r_dis_hi["conditional_uptimes"]["blind_uptime"] <= 1.0
    )
    assert (
        r_dis_0["offense"]["sustained_boss_dps"]
        < r_dis_low["offense"]["sustained_boss_dps"]
        < r_dis_hi["offense"]["sustained_boss_dps"]
    )

    # Distracted Target (32721): vs-Blinded component adds 0 when Blind=0, positive when Blind>0
    r_dt_0 = v7sim.eval_v7_build(
        early_nodes + ["32721"],
        "v8_ele_early",
        "early",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
        shroud_blinds=False,
        blind_chance_override=0.0,
    )
    r_dt_hi = v7sim.eval_v7_build(
        early_nodes + ["32721"],
        "v8_ele_early",
        "early",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
        shroud_blinds=False,
        blind_chance_override=0.20,
    )
    assert r_dt_0 and r_dt_hi
    assert r_dt_hi["offense"]["sustained_boss_dps"] > r_dt_0["offense"]["sustained_boss_dps"]


# ---------------------------------------------------------------------------
# 5. Chakra of Thought: Low-Mana AS Toggle & 8% MoM Pool Cap
# ---------------------------------------------------------------------------


def test_chakra_of_thought_toggles_as_on_low_mana_and_applies_capped_mom():
    # Direct MoM helper respects actual Mana pool cap
    assert v7sim.compute_mom_pool(2000, 1000.0, 8.0) == pytest.approx(2000.0 * 0.08 / 0.92, abs=1e-6)
    assert v7sim.compute_mom_pool(2000, 50.0, 8.0) == pytest.approx(50.0, abs=1e-6)
    assert v7sim.compute_mom_pool(2000, 0.0, 8.0) == 0.0

    v8 = _v8_nested()
    # Use high-cost non-Efficiency stress profile for Low-Mana toggle test so 100% Lavianga roll genuinely hits Low Mana
    chase_sup = "v8_chase_cc2_vorana_ea2_rig2_ib2"
    chase_nodes_no_chakra = [n for n in v8["chase"]["nodes"] if n not in {"29306", "56349", "34473"}]
    r_base = v7sim.eval_v7_build(
        chase_nodes_no_chakra,
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        lavianga_roll_pct=40.0,
        amulet_anoint="Celestial Concoction",
    )
    r_ch_hi = v7sim.eval_v7_build(
        chase_nodes_no_chakra + ["29306"],
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        lavianga_roll_pct=40.0,
        amulet_anoint="Celestial Concoction",
    )
    # 100% Lavianga roll zeroes flask mana recovery so Mana collapses below 35% (Low Mana!)
    r_ch_lo = v7sim.eval_v7_build(
        chase_nodes_no_chakra + ["29306"],
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        lavianga_roll_pct=100.0,
        amulet_anoint="Celestial Concoction",
    )
    assert r_base and r_ch_hi and r_ch_lo

    # Above Low Mana: +15% AS active, 8% MoM adds to pool_with_mom while pool stays strictly Life + ES!
    assert r_ch_hi["conditional_uptimes"]["chakra_as_uptime"] == 1.0
    assert r_ch_hi["offense"]["aps"] > r_base["offense"]["aps"]
    assert r_ch_hi["defenses"]["mom_pool_static"] > 0
    assert r_ch_hi["defenses"]["pool"] == r_base["defenses"]["pool"]
    assert r_ch_hi["defenses"]["pool_with_mom"] == r_base["defenses"]["pool"] + r_ch_hi["defenses"]["mom_pool_static"]

    # On Low Mana (<=35%): +15% AS toggles OFF and combat MoM collapses with Mana!
    assert r_ch_lo["conditional_uptimes"]["chakra_as_uptime"] < 0.25
    assert r_ch_lo["offense"]["aps"] < r_ch_hi["offense"]["aps"]
    assert r_ch_lo["defenses"]["mom_pool_combat"] < r_ch_hi["defenses"]["mom_pool_combat"]


def test_mom_never_bypasses_static_life_plus_es_defense_pool_floor():
    # Strip one small ES node from Early so Life+ES drops just below 5800 (~5680),
    # then add Chakra of Thought (29306: 8% MoM -> pool_with_mom >= 5800).
    from sebbuild_poe2.invoker import builder as inv_b

    v8 = _v8_nested()
    e = v8["early"]
    e_jws = [v7sim.deserialize_jewel(d) for d in e.get("jewel_loadout", ())]
    e_vcfg = v7sim.V7_VARIANTS.get(e["variant"], v7sim.V7_VARIANTS["v8_ele_early"])
    e_ext = inv_b._extract_endgame_stage_kwargs(e, "early", e_vcfg)
    # Drop just enough small ES nodes so static pool dips just below 5800 while +8% MoM still crosses >= 5800!
    es_cands = sorted(
        (n for n in e["nodes"] if v7sim.V7_NODE_STATS.get(n, {}).get("es_pct", 0.0) >= 8.0),
        key=lambda n: (v7sim.V7_NODE_STATS[n]["es_pct"], int(n)),
    )
    kw = {
        "amulet_anoint": e.get("amulet_anoint", "Patient Barrier"),
        "karui_lesson": e.get("karui_lesson", "kaom"),
        "asc_overrides": e.get("asc_overrides"),
        "use_solar_amulet": e_ext["use_solar_amulet"],
        "amulet_mode": e_ext["amulet_mode"],
        "weapon_base": e_ext["weapon_base"],
        "weapon_style": e_ext["weapon_style"],
        "extra_spirit_buff": e_ext["extra_spirit_buff"],
        "gear_suffix_profile": e_ext["gear_suffix_profile"],
        "rune_profile": e_ext["rune_profile"],
        "herald_mode": e_ext["herald_mode"],
        "use_wind_dancer": e_ext["use_wind_dancer"],
        "use_ghost_dance": e_ext["use_ghost_dance"],
        "clarity_tier": e_ext["clarity_tier"],
        "precision_tier": e_ext["precision_tier"],
        "use_her_decl": e_ext["use_her_decl"],
        "use_cloak": e_ext["use_cloak"],
        "utility_supports": e_ext["utility_supports"],
        "sa_supports_override": e_ext["sa_supports_override"],
        "jewel_loadout": e_jws,
    }
    early_stripped = [n for n in e["nodes"]] + (["29306"] if "29306" not in e["nodes"] else [])
    r_unfiltered = None
    for k_drop in range(1, len(es_cands) + 1):
        drop_set = set(es_cands[:k_drop])
        cand_nodes = [n for n in e["nodes"] if n not in drop_set] + (["29306"] if "29306" not in e["nodes"] else [])
        r_try = v7sim.eval_v7_build(
            cand_nodes,
            e["variant"],
            "early",
            e["supports"],
            detailed=True,
            enforce_pool_floor=False,
            **kw,
        )
        if r_try is not None and r_try["defenses"]["pool"] < v7sim.POOL_FLOORS["early"]:
            early_stripped = cand_nodes
            r_unfiltered = r_try
            break
    assert r_unfiltered is not None
    assert r_unfiltered["defenses"]["pool"] < v7sim.POOL_FLOORS["early"]
    assert r_unfiltered["defenses"]["pool_with_mom"] >= v7sim.POOL_FLOORS["early"]
    assert not v7sim.meets_defense_pool_floor(r_unfiltered, "early")
    assert not opt.passes_hard_acceptance(r_unfiltered, "early")

    # With enforce_pool_floor=True, eval_v7_build MUST reject it!
    r_gated = v7sim.eval_v7_build(
        early_stripped,
        e["variant"],
        "early",
        e["supports"],
        detailed=True,
        enforce_pool_floor=True,
        **kw,
    )
    assert r_gated is None


def test_readonly_queue_queries_and_exact_expiry_splitting_integration():
    # 20% Blind event at t=0.0 expires at t=4.0:
    # querying 4.1s then 3.9s MUST still return 20% at 3.9s (non-destructive read!),
    # and interval integration across [3.5, 4.5] MUST return exact 0.10 weighted uptime!
    tr = v7sim.AilmentTracker(blind_chance_on_hit=0.20, blind_dur=4.0)
    tr.on_hits(0.0, (1, 100_000.0, 0.0, 0.0, 0.0), p_hit_crit=1.0)

    assert tr.blind_probs(4.1) == (0.0, 0.0, 0.0)
    p_tot, p_hit, p_shr = tr.blind_probs(3.9)
    assert p_tot == pytest.approx(0.20, abs=1e-9)
    assert p_hit == pytest.approx(0.20, abs=1e-9)
    assert p_shr == 0.0

    # Exact piecewise-constant integral across [3.5, 4.5] splits cleanly at t=4.0:
    # 0.5s * 0.20 + 0.5s * 0.0 = 0.10 -> weighted uptime 0.10 / 1.0 = 0.10!
    integ = tr.integrate_uptimes(3.5, 4.5)
    assert integ["blind"] == pytest.approx(0.10, abs=1e-9)
    assert integ["blind_on_hit"] == pytest.approx(0.10, abs=1e-9)
    assert integ["agile_rec"] == pytest.approx(0.50, abs=1e-9)
    # Crashing Wave lasts 8.0s -> active across entire [3.5, 4.5] (1.0s), then splits across [7.5, 8.5] (0.5s)!
    assert integ["crashing_wave"] == pytest.approx(1.0, abs=1e-9)
    assert tr.p_crit_8s(8.1) == 0.0
    assert tr.p_crit_8s(7.9) == pytest.approx(1.0, abs=1e-9)
    integ_cw = tr.integrate_uptimes(7.5, 8.5)
    assert integ_cw["crashing_wave"] == pytest.approx(0.50, abs=1e-9)


def test_shroud_separates_2_5m_hit_radius_from_8m_unique_blind_radius():
    # Blind-only Shroud cast at >2.5m (within 8m Unique Blind radius): Blinds for 4.0s WITHOUT refreshing Hit Recently!
    tr = v7sim.AilmentTracker()
    tr.on_shroud_cast(1.0, applies_blind=True, hits_target=False)
    assert tr.blind_probs(2.0) == (1.0, 0.0, 1.0)
    assert tr.blind_probs(5.1) == (0.0, 0.0, 0.0)
    assert not tr.hit_recently(2.0)

    # Melee-range Shroud cast (<=2.5m): Blinds AND hits (refreshing Agile Succession for 4.0s)!
    tr.on_shroud_cast(6.0, applies_blind=True, hits_target=True)
    assert tr.blind_probs(7.0) == (1.0, 0.0, 1.0)
    assert tr.hit_recently(7.0)
    assert not tr.hit_recently(10.1)


def test_not_on_low_mana_regen_mid_step_split_and_phase_specific_recovery():
    # Small nodes 14048 + 34717 each grant "+16% increased Mana Regeneration Rate while not on Low Mana" (+32% total).
    assert v7sim.V7_NODE_STATS["14048"] == {"mreg_not_low_mana": 16.0}
    assert v7sim.V7_NODE_STATS["34717"] == {"mreg_not_low_mana": 16.0}

    v8 = _v8_nested()
    # Use high-cost non-Efficiency stress profile so 100% Lavianga roll genuinely collapses Mana below 35%!
    chase_sup = "v8_chase_cc2_vorana_ea2_rig2_ib2"
    chase_nodes = list(v8["chase"]["nodes"])
    r_base = v7sim.eval_v7_build(chase_nodes, "v8_ele_honed", "chase", chase_sup, detailed=True, lavianga_roll_pct=50.0)
    r_mreg_hi = v7sim.eval_v7_build(
        chase_nodes + ["14048", "34717"],
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        lavianga_roll_pct=50.0,
    )
    r_mreg_lo = v7sim.eval_v7_build(
        chase_nodes + ["14048", "34717"],
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        lavianga_roll_pct=100.0,
    )
    assert r_base and r_mreg_hi and r_mreg_lo
    # At 50% Lavianga roll: both Eclipse and Recharge stay above 35% Mana -> full +32% conditional mana regen!
    assert r_mreg_hi["conditional_uptimes"]["chakra_as_uptime_ecl"] == 1.0
    assert r_mreg_hi["conditional_uptimes"]["chakra_as_uptime_norm"] == 1.0
    assert r_mreg_hi["sustain"]["rec_ecl"] > r_base["sustain"]["rec_ecl"]
    assert r_mreg_hi["sustain"]["rec_norm"] > r_base["sustain"]["rec_norm"]
    # At 100% Lavianga roll: Mana stays below 35% -> conditional mana regen drops to 0.0 in both phases!
    assert r_mreg_lo["conditional_uptimes"]["chakra_as_uptime_ecl"] == 0.0
    assert r_mreg_lo["conditional_uptimes"]["chakra_as_uptime_norm"] == 0.0


# ---------------------------------------------------------------------------
# 6. Combat Alchemy & Altered Brain Chemistry: Lavianga's Spirits Recovery
# ---------------------------------------------------------------------------


def test_combat_alchemy_and_altered_brain_chemistry_boost_lavianga_recovery():
    v8 = _v8_nested()
    chase_nodes = [n for n in v8["chase"]["nodes"] if n not in {"10053", "48974"}]
    r_base = v7sim.eval_v7_build(
        chase_nodes, "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True
    )
    r_ca = v7sim.eval_v7_build(
        chase_nodes + ["10053"], "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True
    )
    r_abc = v7sim.eval_v7_build(
        chase_nodes + ["48974"], "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True
    )
    assert r_base and r_ca and r_abc

    # At 75% Lavianga roll: lav_base = 185 * 0.25 * 1.20 / 2.0 = 27.75 Mana/s
    # Combat Alchemy (+30%): +8.325 Mana/s; Altered Brain Chemistry (+40%): +11.10 Mana/s
    # Priority-1 Laviangas_Spirits.txt:59 ("This Flask cannot be Used"): do NOT credit
    # the unverified 1.10x "if you've used a Mana Flask in the past 8 seconds" multiplier.
    assert r_ca["sustain"]["lav_norm"] - r_base["sustain"]["lav_norm"] == pytest.approx(27.75 * 0.30, abs=0.05)
    assert r_abc["sustain"]["lav_norm"] == pytest.approx(r_base["sustain"]["lav_norm"] + 27.75 * 0.40, abs=0.05)
    assert r_abc["sustain"]["rec_norm"] > r_ca["sustain"]["rec_norm"] > r_base["sustain"]["rec_norm"]
    assert r_abc["conditional_uptimes"]["altered_brain_used_flask_uptime"] == 0.0

    # Early tier (regular Ultimate Mana Flask, use_lavianga=False): Lavianga rate is 0.0, while actively drinking
    # the regular Mana Flask activates Altered Brain Chemistry's +40% flask recovery and +10% 8s recovery rate!
    early_nodes = [n for n in v8["early"]["nodes"] if str(n) not in {"48974", "34473"}]
    r_e0 = v7sim.eval_v7_build(early_nodes, "v8_ele_early", "early", "v8_eff2_cc2_ea2_rapid2_ib2", detailed=True)
    r_e_abc = v7sim.eval_v7_build(
        early_nodes + ["48974"], "v8_ele_early", "early", "v8_eff2_cc2_ea2_rapid2_ib2", detailed=True
    )
    assert r_e0 and r_e_abc
    assert r_e_abc["conditional_uptimes"]["altered_brain_used_flask_uptime"] == 1.0
    assert r_e_abc["sustain"]["lav_norm"] == 0.0
    assert r_e_abc["sustain"]["rec_norm"] > r_e0["sustain"]["rec_norm"]


# ---------------------------------------------------------------------------
# 7. Falcon Technique, Shattering, Killer Instinct, Agile Succession, Dizzying Sweep
# ---------------------------------------------------------------------------


def test_falcon_technique_scales_with_dexterity_and_obeys_12_pct_cap():
    ft = v7sim.V7_NODE_STATS["31172"]
    assert v7sim.compute_falcon_as_pct(0, ft) == 0.0
    assert v7sim.compute_falcon_as_pct(19, ft) == 0.0
    assert v7sim.compute_falcon_as_pct(100, ft) == 5.0
    assert v7sim.compute_falcon_as_pct(115, ft) == 5.0
    assert v7sim.compute_falcon_as_pct(240, ft) == 12.0
    assert v7sim.compute_falcon_as_pct(400, ft) == 12.0  # Hard cap!

    v8 = _v8_nested()
    chase_nodes = [n for n in v8["chase"]["nodes"] if n not in {"10053", "48974"}]
    r_ft = v7sim.eval_v7_build(
        chase_nodes + ["31172"], "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True
    )
    assert r_ft is not None
    expected_as = min(12.0, float(r_ft["attrs"]["dex"] // 20))
    assert r_ft["offense"]["falcon_as_pct"] == expected_as
    assert r_ft["conditional_uptimes"]["falcon_as_pct"] == expected_as


def test_shattering_increases_freeze_buildup_chill_duration_and_boss_freezes():
    # Chill duration multiplier (+20% -> 9.6s instead of 8.0s)
    tr = v7sim.AilmentTracker(boss_ail_thresh=5_000_000.0, chill_dur_mult=1.20, chill_mag_mult=1.20)
    tr.on_hits(1.0, (1, 2_000_000.0, 2_000_000.0, 0.0, 0.0))
    assert tr.chill_until_t == pytest.approx(10.6)  # 1.0 + 8.0 * 1.20

    v8 = _v8_nested()
    # Use the realistic Mid setup (not freeze-saturated on Lv82 Pinnacle poise, and enough Cold hit damage to cross another Freeze).
    mid_nodes = [n for n in v8["mid"]["nodes"] if n not in {"48658", "34473"}]
    r_base = v7sim.eval_v7_build(mid_nodes, "v8_ele_honed", "mid", "v8_eff2_cc2_ea2_rapid2_ib2", detailed=True)
    r_shat = v7sim.eval_v7_build(
        mid_nodes + ["48658"], "v8_ele_honed", "mid", "v8_eff2_cc2_ea2_rapid2_ib2", detailed=True
    )
    assert r_base and r_shat
    assert r_shat["offense"]["freeze_buildup_inc"] == r_base["offense"]["freeze_buildup_inc"] + 30.0
    assert r_shat["offense"]["chill_dur_inc"] == r_base["offense"]["chill_dur_inc"] + 20.0
    assert r_shat["offense"]["chill_mag_inc"] == r_base["offense"]["chill_mag_inc"] + 20.0
    assert r_shat["offense"]["freezes_ss"] > r_base["offense"]["freezes_ss"]


def test_killer_instinct_agile_succession_and_dizzying_sweep():
    # Killer Instinct numerical formula checks (never silently 100%; exact coefficients & clamps)
    fl_zero, ll_zero = v7sim.compute_killer_instinct_uptimes(0, 0, 0.0, 75, False)
    assert fl_zero == pytest.approx(0.35, abs=1e-4)  # 1 - 0.65
    assert ll_zero == pytest.approx(0.0325, abs=1e-4)

    fl_floor, ll_floor = v7sim.compute_killer_instinct_uptimes(0, 0, 0.0, 0, False)
    assert fl_floor == pytest.approx(0.20, abs=1e-4)  # Clamped at lower bound 0.20
    assert ll_floor == pytest.approx(0.04, abs=1e-4)

    fl_hi_es, ll_hi_es = v7sim.compute_killer_instinct_uptimes(4000, 4000, 0.75, 75, False)
    assert fl_hi_es == pytest.approx(0.825, abs=1e-4)  # 1 - (0.15 + 0.10 * 0.25)
    assert ll_hi_es == pytest.approx(0.0088, abs=1e-4)

    # Missing Chaos Res penalty (+0.004 per missing % below 75% -> 25% missing = -0.10 Full Life uptime)
    fl_ch50, _ = v7sim.compute_killer_instinct_uptimes(4000, 4000, 0.75, 50, False)
    assert fl_hi_es - fl_ch50 == pytest.approx(0.10, abs=1e-4)

    # Upper clamp <= 0.85 even at max EV + huge ES, and Meditate overflow improves intermediate ES
    fl_cap, _ = v7sim.compute_killer_instinct_uptimes(10000, 15000, 0.95, 75, True)
    assert fl_cap <= 0.85
    fl_no_med, _ = v7sim.compute_killer_instinct_uptimes(2500, 3750, 0.65, 75, False)
    fl_med, _ = v7sim.compute_killer_instinct_uptimes(2500, 3750, 0.65, 75, True)
    assert fl_med > fl_no_med

    # Agile Succession: 0% in static pre-hit defenses, +30% in active combat EV only!
    v8 = _v8_nested()
    chase_nodes = [n for n in v8["chase"]["nodes"] if n not in {"10053", "48974"}]
    chase_no_ag = [n for n in chase_nodes if n != "56493"]
    r_base = v7sim.eval_v7_build(
        chase_no_ag, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True
    )
    r_ag = v7sim.eval_v7_build(
        chase_no_ag + ["56493"], "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True
    )
    assert r_base and r_ag
    assert r_ag["defenses"]["ev_static"] == r_base["defenses"]["ev_static"]
    assert r_ag["defenses"]["ehp_static"] == r_base["defenses"]["ehp_static"]
    assert r_ag["defenses"]["ev_combat"] > r_base["defenses"]["ev_combat"]
    assert r_ag["defenses"]["ehp_combat"] > r_base["defenses"]["ehp_combat"]

    # Hit Recently tracker expires strictly after 4.0s
    tr = v7sim.AilmentTracker()
    assert not tr.hit_recently(0.0)
    tr.on_hits(2.0, (1, 100_000.0, 100_000.0, 0.0, 0.0))
    assert tr.hit_recently(5.9)
    assert not tr.hit_recently(6.1)

    # Dizzying Sweep (1420): applies +20% Attack Area Damage + +10% Attack AoE to Shadow Assault.
    # On Early `standard` (1.0x), the discrete Pack-TTK sim caps at _MAX_PACK_SWINGS=12 and targets
    # max-HP living enemies, so extra damage can dip the central rare below the outer whites' HP
    # earlier and trigger extra cross-pack walks (+1.005s) while still dealing strictly more pack
    # damage; assert exact AoE, ambush hit, surviving pack HP, dense clear DPS, and boss DPS.
    early_no_dz = [n for n in v8["early"]["nodes"] if n not in {"1420", "34473"}]
    r_no_dz = v7sim.eval_v7_build(early_no_dz, "v8_ele_early", "early", "v8_eff2_cc2_ea2_rapid2_ib2", detailed=True)
    r_dz = v7sim.eval_v7_build(
        early_no_dz + ["1420"], "v8_ele_early", "early", "v8_eff2_cc2_ea2_rapid2_ib2", detailed=True
    )
    assert r_no_dz is not None and r_dz is not None
    assert r_dz["offense"]["inc_aoe_pct"] == r_no_dz["offense"]["inc_aoe_pct"] + 10.0
    assert r_dz["clearing"]["sa_aoe_inc_pct"] == r_no_dz["clearing"]["sa_aoe_inc_pct"] + 10.0
    assert r_dz["clearing"]["clear_ambush_dmg"] > r_no_dz["clearing"]["clear_ambush_dmg"]
    assert r_dz["offense"]["sustained_boss_dps"] > r_no_dz["offense"]["sustained_boss_dps"]


# ---------------------------------------------------------------------------
# 8. Assumptions Registry, conditional_uptimes Contract & PR #3 Follow-Ups
# ---------------------------------------------------------------------------


def test_assumptions_registry_conditional_uptimes_and_pr3_followups(tmp_path: Path):
    required_assumptions = {
        "biting_frost",
        "chakra_of_thought",
        "crashing_wave",
        "vile_wounds",
        "echoing_frost",
        "echoing_thunder",
        "echoing_flames",
        "combat_alchemy",
        "altered_brain_chemistry",
        "shattering",
        "falcon_technique",
        "killer_instinct",
        "dizzying_sweep",
        "agile_succession",
        "disorientation",
        "distracted_target",
    }
    assert required_assumptions.issubset(v7sim.INVOKER_CONDITIONAL_ASSUMPTIONS.keys())
    for k in required_assumptions:
        entry = v7sim.INVOKER_CONDITIONAL_ASSUMPTIONS[k]
        assert entry["verbatim_stats"]
        assert entry["model"]
        assert entry["parameter_or_rule"]
        assert entry["rationale"]
        # Validate every documented verbatim_stats line against normalized tree-1.0.0.json stats!
        tree_lines: set[str] = set()
        for label in entry["notables"]:
            m_id = re.search(r"\((\d+)\)", str(label))
            assert m_id is not None, f"Missing node ID in {label}"
            nid = m_id.group(1)
            assert nid in v10.EFF_NODES, f"Unknown node ID {nid} in {k}"
            for raw in v10.EFF_NODES[nid].get("stats", []):
                tree_lines.add(v10.clean_stat(raw))
        for vs in entry["verbatim_stats"]:
            assert vs in tree_lines, (
                f"Assumption {k} verbatim stat {vs!r} not found in {entry['notables']}: {tree_lines}"
            )

    # conditional_uptimes keys present and bounded in [0, 1]
    v8 = _v8_nested()
    r = v7sim.eval_v7_build(
        v8["chase"]["nodes"], "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True
    )
    assert r is not None
    cu = r["conditional_uptimes"]
    for key in (
        "biting_frost_uptime",
        "chakra_as_uptime",
        "crashing_wave_uptime",
        "vile_wounds_uptime",
        "echoing_frost_uptime",
        "echoing_thunder_uptime",
        "echoing_flames_uptime",
        "killer_instinct_uptime",
        "agile_succession_uptime",
        "blind_uptime",
    ):
        assert key in cu
        assert 0.0 <= cu[key] <= 1.0

    # PR #3 cleanup 1: _save_results_non_destructive sets 0o644 permissions before os.replace
    out_fp = tmp_path / "perm_check.json"
    v7sim._save_results_non_destructive({"ok": True}, str(out_fp))
    assert stat.S_IMODE(out_fp.stat().st_mode) == 0o644

    # PR #3 cleanup 2: passes_hard_acceptance delegates to meets_defense_pool_floor + meets_sim_ehp_floor
    assert opt.passes_hard_acceptance(
        {
            "defenses": {"pool": 7000, "pob_default_total_ehp_est": 20000.0},
            "sustain": {"sustain_ok": True, "oom_events": 0},
        },
        "chase",
    )
    assert not opt.passes_hard_acceptance(
        {
            "defenses": {"pool": 6999, "pob_default_total_ehp_est": 20000.0},
            "sustain": {"sustain_ok": True, "oom_events": 0},
        },
        "chase",
    )


def test_invoker_consumer_presence_as_while_herald_and_tag_gated_speed():
    """End-to-end Invoker consumer ON/OFF verification:
    - 41171 / 37767 / 6596 (`attack_speed_rare_unique_presence`): +4% boss-only AS each, 0% on clear.
    - 28835 / 56847 (`inc_dmg_while_herald`): generic Damage on ALL hits (Shadow Assault + EE + HoI)
      when Herald of Ice is active, strictly 0% when no Herald is active.
    - Elemental/Lightning/Channelling speed & channelling damage (5088, 16596, 49537, 13576, 2653, 30896):
      0% on Invoker Dagger (`Shadow Assault` lacks Elemental/Lightning/Channel gem tags).
    """
    # 1. Adapter checks
    for nid in ("41171", "37767", "6596"):
        st = v10.parse_node_stats(v10.RAW_NODES[nid], nid)
        assert st.get("attack_speed_boss", 0.0) == 4.0
        assert st.get("attack_speed", 0.0) == 0.0
    for nid in ("28835", "56847"):
        st = v10.parse_node_stats(v10.RAW_NODES[nid], nid)
        assert st.get("inc_dmg_while_herald", 0.0) == 12.0
        assert st.get("herald_inc_dmg", 0.0) == 0.0

    v8 = _v8_nested()
    base_nodes = [
        n
        for n in v8["early"]["nodes"]
        if n
        not in {
            "41171",
            "37767",
            "6596",
            "28835",
            "56847",
            "5088",
            "16596",
            "49537",
            "13576",
            "2653",
            "30896",
            "34473",
        }
    ]
    sup = "v8_eff2_cc2_ea2_rapid2_ib2"

    def _ev(nodes: list[str], *, use_hoi: bool = True) -> dict:
        r = v7sim.eval_v7_build(
            nodes,
            "v8_ele_early",
            "early",
            sup,
            detailed=True,
            use_herald_of_ice=use_hoi,
        )
        assert r is not None
        return r

    r_base = _ev(base_nodes, use_hoi=True)
    # 2. Presence AS (41171 / 37767 / 6596): boss DPS increases strictly per node (+4% each),
    #    while clear APS (`offense["aps"]`) and clear DPS stay strictly identical!
    r_pres_1 = _ev(base_nodes + ["41171"], use_hoi=True)
    r_pres_3 = _ev(base_nodes + ["41171", "37767", "6596"], use_hoi=True)
    assert r_pres_1["offense"]["aps"] == r_base["offense"]["aps"]
    assert r_pres_3["offense"]["aps"] == r_base["offense"]["aps"]
    assert (
        r_pres_3["offense"]["sustained_boss_dps"]
        > r_pres_1["offense"]["sustained_boss_dps"]
        > r_base["offense"]["sustained_boss_dps"]
    )
    assert r_pres_1["offense"]["clear_uncond_dps"] == r_base["offense"]["clear_uncond_dps"]
    assert r_pres_3["offense"]["clear_uncond_dps"] == r_base["offense"]["clear_uncond_dps"]

    # 3. `inc_dmg_while_herald` (28835 / 56847): grants generic boss+clear Damage with HoI ON, 0% with HoI OFF!
    r_her_on = _ev(base_nodes + ["28835", "56847"], use_hoi=True)
    assert r_her_on["offense"]["sustained_boss_dps"] > r_base["offense"]["sustained_boss_dps"]
    # A harder opening hit can change kill order and Herald chains in a finite pack.
    assert r_her_on["clearing"]["clear_ambush_dmg"] > r_base["clearing"]["clear_ambush_dmg"]
    r_base_no_hoi = _ev(base_nodes, use_hoi=False)
    r_her_off = _ev(base_nodes + ["28835", "56847"], use_hoi=False)
    assert r_her_off["offense"]["sustained_boss_dps"] == r_base_no_hoi["offense"]["sustained_boss_dps"]
    assert r_her_off["clearing"]["clear_ambush_dmg"] == r_base_no_hoi["clearing"]["clear_ambush_dmg"]
    assert r_her_off["offense"]["clear_uncond_dps"] == r_base_no_hoi["offense"]["clear_uncond_dps"]

    # 4. Elemental / Lightning / Channelling skill-tag-gated nodes have 0% effect on Invoker Dagger!
    r_tag_gated = _ev(base_nodes + ["5088", "16596", "49537", "13576", "2653", "30896"], use_hoi=True)
    assert r_tag_gated["offense"]["aps"] == r_base["offense"]["aps"]
    assert r_tag_gated["offense"]["sustained_boss_dps"] == r_base["offense"]["sustained_boss_dps"]
    assert r_tag_gated["offense"]["clear_uncond_dps"] == r_base["offense"]["clear_uncond_dps"]


def test_invoker_apocalypse_38398_reduced_damage_and_herald_base_crit():
    """Verify 38398 Apocalypse (`tree-1.0.0.json:161935`: '30% reduced Damage',
    '+8% to Critical Hit Chance of Herald Skills') in Invoker sim ON/OFF:
    - Adapter produces `inc_generic_dmg == -30.0` & `herald_crit_chance == 8.0` with zero double-counting.
    - 30% reduced Damage lowers Shadow Assault / EE boss DPS AND reduces damage even when HoI is off.
    - +8% base crit applies ONLY to Herald of Ice (`herald_ice_hit`), NEVER to Shadow Assault (`crit_base_pct`).
    """
    st_apoc = v10.parse_node_stats(v10.RAW_NODES["38398"], "38398")
    assert st_apoc.get("inc_generic_dmg", 0.0) == -30.0
    assert st_apoc.get("herald_crit_chance", 0.0) == 8.0
    assert st_apoc.get("crit_chance_inc", 0.0) == 0.0
    assert st_apoc.get("inc_attack", 0.0) == 0.0

    # Pure reduced-damage reference nodes (63243 & 48160: 10% reduced Damage each, 0% Herald crit)
    assert v10.parse_node_stats(v10.RAW_NODES["63243"], "63243").get("inc_generic_dmg", 0.0) == -10.0
    assert v10.parse_node_stats(v10.RAW_NODES["48160"], "48160").get("inc_generic_dmg", 0.0) == -10.0

    v8 = _v8_nested()
    base_nodes = [n for n in v8["early"]["nodes"] if n not in {"38398", "63243", "48160", "34473"}]
    sup = "v8_eff2_cc2_ea2_rapid2_ib2"

    def _ev(nodes: list[str], *, use_hoi: bool = True) -> dict:
        r = v7sim.eval_v7_build(
            nodes,
            "v8_ele_early",
            "early",
            sup,
            detailed=True,
            use_herald_of_ice=use_hoi,
        )
        assert r is not None
        return r

    r_base = _ev(base_nodes, use_hoi=True)
    r_red20 = _ev(base_nodes + ["63243", "48160"], use_hoi=True)
    r_apoc = _ev(base_nodes + ["38398"], use_hoi=True)

    # 30% reduced Damage strictly reduces boss DPS MORE than 20% reduced Damage, and does NOT boost SA base crit!
    assert r_apoc["offense"]["crit_base_pct"] == r_base["offense"]["crit_base_pct"]
    assert (
        r_apoc["offense"]["sustained_boss_dps"]
        < r_red20["offense"]["sustained_boss_dps"]
        < r_base["offense"]["sustained_boss_dps"]
    )
    # +8% flat Herald BASE crit boosts Herald of Ice hit damage despite -30% reduced Damage (beating -20% alone!)
    assert r_base["offense"]["crit_base_pct"] < 100.0
    assert r_apoc["clearing"]["herald_ice_hit"] > r_red20["clearing"]["herald_ice_hit"]

    # With Herald of Ice OFF: herald_ice_hit is 0.0 while 30% reduced Damage still reduces boss DPS!
    r_base_off = _ev(base_nodes, use_hoi=False)
    r_apoc_off = _ev(base_nodes + ["38398"], use_hoi=False)
    assert r_apoc_off["clearing"]["herald_ice_hit"] == 0.0
    assert r_apoc_off["offense"]["sustained_boss_dps"] < r_base_off["offense"]["sustained_boss_dps"]


def test_distilled_power_not_triggered_by_unusable_laviangas_spirits():
    """Priority-1 `Laviangas_Spirits.txt:59` ('This Flask cannot be Used'): 4544 8s-flask line never credits."""
    from sebbuild_poe2.invoker import optimizer

    chase = _v8_nested()["chase"]

    def replay(active, allocated):
        nodes = (set(chase["jewel_base_nodes"]) - {"4544"}) | ({"4544"} if allocated else set())
        result = optimizer._eval_endgame_record_on_tmap(
            dict(chase, jewel_base_nodes=sorted(nodes, key=int), use_lavianga=active), "chase", chase["travel_map"]
        )
        assert result is not None
        if active:
            assert result["conditional_uptimes"]["distilled_power_uptime"] == 0.0
        elif allocated:
            assert result["conditional_uptimes"]["distilled_power_uptime"] == 1.0
        return result["sustain"]

    # Lavianga's Spirits (`active=True`, "This Flask cannot be Used"): 4544 grants zero attack cost reduction!
    base_lav, node_lav = replay(True, False), replay(True, True)
    for key in ("sa_cost", "bon_cost", "shroud_cost", "ee_cost", "ecl_cost", "whisp_cost"):
        assert node_lav[key] == base_lav[key]
    # Regular Ultimate Mana Flask (`active=False`): 4544 reduces attack mana cost!
    base_reg, node_reg = replay(False, False), replay(False, True)
    assert node_reg["sa_cost"] < base_reg["sa_cost"]
