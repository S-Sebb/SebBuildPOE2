"""Regression tests for MAA Sword audit fixes (CRITICAL-3, HIGH-1..4, HIGH-9, HIGH-11)."""

from __future__ import annotations

import copy
import dataclasses
import json
import math

import pytest

from sebbuild_poe2.core import paths as P
from sebbuild_poe2.maa_sword import engine as v4
from sebbuild_poe2.maa_sword import optimizer as opt


@pytest.fixture(scope="module")
def maa_saved() -> dict:
    return json.loads(P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))


def _drop_safe_nodes(alloc: list[str], count: int, forbid: set[str]) -> list[str]:
    """Drop `count` non-attribute, non-res, non-socket, non-keystone nodes so probes stay within point budget."""
    out = list(alloc)
    dropped = 0
    for cand in reversed(alloc):
        if dropped >= count:
            break
        if cand in forbid or cand in ("50986", "51749", "34168"):
            continue
        nd = v4.RAW_NODES.get(cand, {})
        if nd.get("isJewelSocket") or nd.get("isKeystone") or nd.get("isGenericAttribute"):
            continue
        st, _ = v4.parse_v3_passive_stats([cand], v4.RAW_NODES)
        if any(
            st.get(k, 0.0) > 0.0
            for k in ("str", "dex", "int", "pct_attr", "fire_res", "cold_res", "light_res", "chaos_res")
        ):
            continue
        out.remove(cand)
        dropped += 1
    assert dropped == count, f"Could only drop {dropped}/{count} safe nodes"
    return out


def _replay_base_late(maa_saved: dict) -> tuple[object, dict]:
    late = maa_saved["late"]
    _, bp_l, items_l, jwls_l, disc_l = opt._replay_tier("late", late, impale_max_states=16)
    base_kw = {
        "fixed_alloc_nodes": list(late["alloc_nodes"]),
        "travel_allocs_override": dict(late["travel_allocs"]),
        "ws2_nodes_override": list(late["weapon_set_2_nodes"]),
        "ws1_nodes_override": list(late["weapon_set_1_nodes"]),
        "items_override": items_l,
        "jewel_loadout": jwls_l,
        "disconnected_nodes": disc_l or None,
        "enforce_price_cap": False,
        "impale_max_states": 48,
    }
    return bp_l, base_kw


def test_crashing_wave_rolling_crit_8s_causality_and_rt(maa_saved: dict) -> None:
    """CRITICAL-3: Crashing Wave (34168) is 0 on hit 1, 0 on RT/0% crit, 0 on clear, positive in sustained crit."""
    # 1. Late has NO Crashing Wave; compare with and without Crashing Wave (34168) allocated.
    late = maa_saved["late"]
    assert "34168" not in set(late["alloc_nodes"])
    bp_l, base_kw = _replay_base_late(maa_saved)
    items_l = base_kw["items_override"]
    jwls_l = base_kw["jewel_loadout"]
    disc_l = base_kw["disconnected_nodes"]
    # Compare against the same trimmed base tree (dropping 2 safe nodes) so only 34168 / RT differ within budget.
    forbid = set(late["weapon_set_1_nodes"]) | set(late["weapon_set_2_nodes"])
    alloc_base = _drop_safe_nodes(list(late["alloc_nodes"]), 2, forbid)
    alloc_cw = alloc_base + ["34168"]
    r_no_cw = v4.simulate_v3_build_tier(
        bp_l,
        "late",
        fixed_alloc_nodes=alloc_base,
        travel_allocs_override=dict(late["travel_allocs"]),
        ws2_nodes_override=list(late["weapon_set_2_nodes"]),
        ws1_nodes_override=list(late["weapon_set_1_nodes"]),
        items_override=items_l,
        jewel_loadout=jwls_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint="",
        enforce_price_cap=False,
        _allow_disconnected_probe=True,
        impale_max_states=48,
    )
    r_cw = v4.simulate_v3_build_tier(
        bp_l,
        "late",
        fixed_alloc_nodes=alloc_cw,
        travel_allocs_override=dict(late["travel_allocs"]),
        ws2_nodes_override=list(late["weapon_set_2_nodes"]),
        ws1_nodes_override=list(late["weapon_set_1_nodes"]),
        items_override=items_l,
        jewel_loadout=jwls_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint="",
        enforce_price_cap=False,
        _allow_disconnected_probe=True,
        impale_max_states=48,
    )
    assert r_cw["conditional_uptimes"]["crashing_wave_parsed_pct"] == 35.0
    assert r_cw["conditional_uptimes"]["crashing_wave_first_hit_prob"] == 0.0
    assert r_cw["conditional_uptimes"]["crashing_wave_clear_uptime"] == 0.0
    assert r_cw["conditional_uptimes"]["crashing_wave_boss_uptime_exp"] > 0.9
    # Fresh 1-shot clear DPS must be strictly unchanged
    assert r_cw["clearing"]["clear_dps"] == r_no_cw["clearing"]["clear_dps"]
    # Sustained crit boss DPS must strictly increase (check continuous steady-state DPS to avoid discrete 32M kill-step ties)
    assert r_cw["offense"]["exp"]["steady_state_dps"] > r_no_cw["offense"]["exp"]["steady_state_dps"]

    # 2. Resolute Technique -> 0% crit -> strictly 0.0 uptime and 0 DPS gain from Crashing Wave
    rt_nid = next(nid for nid, nd in v4.RAW_NODES.items() if nd.get("name") == "Resolute Technique")
    alloc_rt_no = alloc_base + [rt_nid]
    alloc_rt_cw = alloc_rt_no + ["34168"]
    r_rt_no = v4.simulate_v3_build_tier(
        bp_l,
        "late",
        fixed_alloc_nodes=alloc_rt_no,
        ws2_nodes_override=list(late["weapon_set_2_nodes"]),
        ws1_nodes_override=list(late["weapon_set_1_nodes"]),
        items_override=items_l,
        jewel_loadout=jwls_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint="",
        enforce_price_cap=False,
        _allow_disconnected_probe=True,
        impale_max_states=48,
    )
    r_rt_cw = v4.simulate_v3_build_tier(
        bp_l,
        "late",
        fixed_alloc_nodes=alloc_rt_cw,
        ws2_nodes_override=list(late["weapon_set_2_nodes"]),
        ws1_nodes_override=list(late["weapon_set_1_nodes"]),
        items_override=items_l,
        jewel_loadout=jwls_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint="",
        enforce_price_cap=False,
        _allow_disconnected_probe=True,
        impale_max_states=48,
    )
    assert r_rt_cw["conditional_uptimes"]["crashing_wave_boss_uptime_exp"] == 0.0
    assert r_rt_cw["conditional_uptimes"]["crashing_wave_first_hit_prob"] == 0.0
    assert r_rt_cw["bossing"]["exp_eff_dps_32m"] == r_rt_no["bossing"]["exp_eff_dps_32m"]
    assert r_rt_cw["bossing"]["std_eff_dps_32m"] == r_rt_no["bossing"]["std_eff_dps_32m"]


def test_worldcutter_concentrated_area_not_overpenalized(maa_saved: dict) -> None:
    """HIGH-1: Concentrated Area on Worldcutter must beat an empty slot and use smooth share-scaled coverage."""
    # Proxy bounds and smoothness (0% inc AoE -> r = sqrt(0.5) ~ 0.7071)
    cov_conc = v4.compute_wc_moving_boss_coverage_proxy(math.sqrt(0.5))
    cov_base = v4.compute_wc_moving_boss_coverage_proxy(1.0)
    cov_wide = v4.compute_wc_moving_boss_coverage_proxy(1.25)
    assert 0.85 <= cov_conc < cov_base < cov_wide <= 1.0
    # Even at 100% WC share, coverage loss must be far smaller than Concentrated Area's +30% more multiplier
    assert math.log(cov_conc / cov_base) + math.log(1.30) > 0.10

    # End-to-end check on Early: Concentrated Area vs empty support slot on Worldcutter
    early = maa_saved["early"]
    sups = list(early["searched_supports"]["Worldcutter"])
    base_sups = [s for s in sups if s != "Concentrated Area"][:3]
    conc_sups = [*base_sups, "Concentrated Area"]
    r_empty = opt._replay_tier(
        "early",
        {**early, "searched_supports": {**early["searched_supports"], "Worldcutter": base_sups}},
        impale_max_states=48,
    )[0]
    r_conc = opt._replay_tier(
        "early",
        {**early, "searched_supports": {**early["searched_supports"], "Worldcutter": conc_sups}},
        impale_max_states=48,
    )[0]
    assert r_conc["bossing"]["wc_moving_boss_coverage_proxy"] < r_empty["bossing"]["wc_moving_boss_coverage_proxy"]
    assert opt._maa_loadout_objective(r_conc) > opt._maa_loadout_objective(r_empty)

    # Share scaling: if wc_dps_share is 0%, wc_moving_boss_coverage_proxy has 0 effect on objective
    synth_a = copy.deepcopy(r_empty)
    synth_b = copy.deepcopy(r_empty)
    synth_a["bossing"]["wc_dps_share"] = 0.0
    synth_b["bossing"]["wc_dps_share"] = 0.0
    synth_a["bossing"]["wc_moving_boss_coverage_proxy"] = 1.0
    synth_b["bossing"]["wc_moving_boss_coverage_proxy"] = 0.85
    assert opt._maa_loadout_objective(synth_a) == pytest.approx(opt._maa_loadout_objective(synth_b), abs=1e-12)


def test_cyclone_aoe_not_double_counted(maa_saved: dict) -> None:
    """HIGH-1: map_scenarios uses constant 2.2m baseline radius; Cyclone reach is scored ONCE via clear_cyc_reach_log."""
    w_reach = opt.MAA_OBJECTIVE_WEIGHTS["clear_cyc_reach_log"]
    assert w_reach > 0.0
    late = maa_saved["late"]
    bp_l, base_kw = _replay_base_late(maa_saved)
    bp_l = dataclasses.replace(bp_l, clear_skill_mode="cyclone")
    forbid = set(late["weapon_set_1_nodes"]) | set(late["weapon_set_2_nodes"])
    alloc_trim = _drop_safe_nodes(list(late["alloc_nodes"]), 1, forbid)
    # Find a pure inc_aoe passive node (no damage, speed, cost, or attribute deltas) not already allocated
    aoe_only_nid = next(
        nid
        for nid, nd in v4.RAW_NODES.items()
        if nid not in set(late["alloc_nodes"])
        and not nd.get("isKeystone")
        and not nd.get("isJewelSocket")
        and {k: v for k, v in v4.parse_v3_passive_stats([nid], v4.RAW_NODES)[0].items() if abs(v) > 1e-12}.keys()
        == {"inc_aoe"}
    )
    probe_kw = {**base_kw, "_allow_disconnected_probe": True}
    r_lo = v4.simulate_v3_build_tier(bp_l, "late", amulet_anoint="", **{**probe_kw, "fixed_alloc_nodes": alloc_trim})
    r_hi = v4.simulate_v3_build_tier(
        bp_l, "late", amulet_anoint="", **{**probe_kw, "fixed_alloc_nodes": alloc_trim + [aoe_only_nid]}
    )
    # Radius strictly increases, while map_scenarios (sparse_packs & multi_pack_chain) remain strictly invariant!
    assert r_hi["clearing"]["sustained_cyc_radius_mult"] > r_lo["clearing"]["sustained_cyc_radius_mult"]
    assert (
        r_hi["clearing"]["map_scenarios"]["sparse_packs"]["effective_dps"]
        == r_lo["clearing"]["map_scenarios"]["sparse_packs"]["effective_dps"]
    )
    assert (
        r_hi["clearing"]["map_scenarios"]["multi_pack_chain"]["effective_dps"]
        == r_lo["clearing"]["map_scenarios"]["multi_pack_chain"]["effective_dps"]
    )
    # Objective positively scores the larger sustained radius strictly once via clear_cyc_reach_log
    assert opt._maa_loadout_objective(r_hi) > opt._maa_loadout_objective(r_lo)
    r_mod = copy.deepcopy(r_lo)
    r_mod["clearing"]["clear_cyc_reach_proxy"] = 2.5
    r_mod["clearing"]["sustained_cyc_radius_mult"] = 2.5
    assert opt._maa_loadout_objective(r_mod) > opt._maa_loadout_objective(r_lo)


def test_conditional_passives_ev_hit_rec_vile_wounds_falcon_chakra(maa_saved: dict) -> None:
    """HIGH-2/HIGH-3: ev_hit_recently (static=0, combat>0), Vile Wounds (bleed-gated), Falcon, Chakra (BM-safe)."""
    late = maa_saved["late"]
    assert late["tier"] == "late"
    bp_l, base_kw = _replay_base_late(maa_saved)
    r_base = v4.simulate_v3_build_tier(bp_l, "late", amulet_anoint="", **base_kw)

    # 1. ev_hit_recently (Afterimage 4716: +60% EV if hit an enemy recently)
    # Late has >2000 Evasion, so static must stay identical while combat evasion rises strictly.
    r_after = v4.simulate_v3_build_tier(bp_l, "late", amulet_anoint="Afterimage", **base_kw)
    assert r_after["defenses"]["evasion"] == r_base["defenses"]["evasion"]
    assert r_after["defenses"]["combat_evasion"] > r_base["defenses"]["evasion"]
    assert r_after["conditional_uptimes"]["ev_hit_recently_static_uptime"] == 0.0
    assert r_after["conditional_uptimes"]["ev_hit_recently_boss_uptime"] > 0.9

    # 2. Vile Wounds (30695: +33% inc hit dmg vs enemies affected by ailments) & Wasting (51213: +15% dur, +30% hit)
    forbid = set(late["weapon_set_1_nodes"]) | set(late["weapon_set_2_nodes"])
    alloc_trim = _drop_safe_nodes(list(late["alloc_nodes"]), 1, forbid)
    probe_kw = {**base_kw, "_allow_disconnected_probe": True}
    r_trim = v4.simulate_v3_build_tier(bp_l, "late", amulet_anoint="", **{**probe_kw, "fixed_alloc_nodes": alloc_trim})
    r_vw = v4.simulate_v3_build_tier(
        bp_l, "late", amulet_anoint="", **{**probe_kw, "fixed_alloc_nodes": alloc_trim + ["30695"]}
    )
    assert r_vw["conditional_uptimes"]["vile_wounds_parsed_pct"] == 33.0
    assert r_vw["clearing"]["clear_dps"] == r_trim["clearing"]["clear_dps"]
    if r_trim["conditional_uptimes"]["boss_bleed_uptime_exp"] > 0.0:
        assert r_vw["offense"]["exp"]["steady_state_dps"] > r_trim["offense"]["exp"]["steady_state_dps"]
        assert r_vw["bossing"]["std_eff_dps_32m"] > r_trim["bossing"]["std_eff_dps_32m"]
    r_wast = v4.simulate_v3_build_tier(
        bp_l, "late", amulet_anoint="", **{**probe_kw, "fixed_alloc_nodes": alloc_trim + ["51213"]}
    )
    assert r_wast["conditional_uptimes"]["bleed_duration_s"] > r_trim["conditional_uptimes"]["bleed_duration_s"]

    # 3. Falcon Technique (31172: 1% AS per 20 Dex, cap 12%)
    assert v4.compute_falcon_as_pct(0, {"falcon_technique": 1.0}) == 0.0
    assert v4.compute_falcon_as_pct(19, {"falcon_technique": 1.0}) == 0.0
    assert v4.compute_falcon_as_pct(20, {"falcon_technique": 1.0}) == 1.0
    assert v4.compute_falcon_as_pct(239, {"falcon_technique": 1.0}) == 11.0
    assert v4.compute_falcon_as_pct(240, {"falcon_technique": 1.0}) == 12.0
    assert v4.compute_falcon_as_pct(500, {"falcon_technique": 1.0}) == 12.0
    assert v4.compute_falcon_as_pct(500, {"falcon_technique": 0.0}) == 0.0
    bp_cyc = dataclasses.replace(bp_l, clear_skill_mode="cyclone")
    r_base_cyc = v4.simulate_v3_build_tier(bp_cyc, "late", amulet_anoint="", **base_kw)
    r_falc = v4.simulate_v3_build_tier(bp_cyc, "late", amulet_anoint="Falcon Technique", **base_kw)
    expected_falc = min(12.0, float(r_falc["attributes"]["dex"] // 20))
    assert r_falc["conditional_uptimes"]["falcon_technique_as_pct"] == expected_falc
    if expected_falc > 0:
        # Continuous clear DPS increases strictly with AS (boss TTK DPS can step on discrete Worldcutter release boundaries)
        assert r_falc["clearing"]["clear_dps"] > r_base_cyc["clearing"]["clear_dps"]

    # 4. Chakra of Thought (29306) on Blood Magic -> 0% AS, 0% MoM, no crash, bit-identical DPS
    r_chakra_bm = v4.simulate_v3_build_tier(bp_l, "late", amulet_anoint="Chakra of Thought", **base_kw)
    assert r_chakra_bm["conditional_uptimes"]["chakra_of_thought_as_pct"] == 0.0
    assert r_chakra_bm["conditional_uptimes"]["chakra_of_thought_mom_pct"] == 0.0
    assert r_chakra_bm["bossing"]["exp_eff_dps_32m"] == r_base["bossing"]["exp_eff_dps_32m"]

    # 5. Killer Instinct (56453) on Blood Magic -> 0% Full Life, 0% Low Life
    r_ki_bm = v4.simulate_v3_build_tier(bp_l, "late", amulet_anoint="Killer Instinct", **base_kw)
    assert r_ki_bm["conditional_uptimes"]["killer_instinct_full_life_uptime"] == 0.0
    assert r_ki_bm["conditional_uptimes"]["killer_instinct_low_life_uptime"] == 0.0
    assert r_ki_bm["bossing"]["exp_eff_dps_32m"] == r_base["bossing"]["exp_eff_dps_32m"]


def test_fast_eval_pmh_capped_above_floor() -> None:
    """HIGH-4: fast_eval pmh surplus above MAA_SURVIVABILITY_FLOORS is capped at 0.005."""
    for tier, (_, f_pmh) in v4.MAA_FAST_EVAL_SURVIVABILITY_FLOORS.items():
        # Verify sync with optimizer.MAA_SURVIVABILITY_FLOORS
        assert f_pmh == opt.MAA_SURVIVABILITY_FLOORS[tier][1]
        v_below = v4.fast_eval_pmh_term(f_pmh * 0.7, tier)
        v_floor = v4.fast_eval_pmh_term(f_pmh, tier)
        v_above_1 = v4.fast_eval_pmh_term(f_pmh * 1.1, tier)
        v_huge = v4.fast_eval_pmh_term(f_pmh * 10.0, tier)
        assert v_below < v_floor < v_above_1 <= v_huge
        assert v_huge - v_floor == pytest.approx(v4.MAA_FAST_EVAL_PMH_SURPLUS_CAP, abs=1e-12)
        assert v4.fast_eval_pmh_term(f_pmh * 100.0, tier) == pytest.approx(v_huge, abs=1e-12)
    assert v4.MAA_PASSIVE_OPT_MAX_CANDIDATES >= 160


def test_unified_whole_build_budget_and_zero_early_mid_lineage(maa_saved: dict) -> None:
    """HIGH-9: Unified whole-build budget with no rigid per-slot sub-caps; strictly 0 Lineage in Early & Mid."""
    assert opt.MAA_WHOLE_BUILD_TARGETS_DIV == {"early": 5.0, "mid": 6.0, "late": 25.0, "chase": None}
    assert opt.MAA_LINEAGE_SUPPORT_BUDGET_DIV["early"] == 0.0
    assert opt.MAA_LINEAGE_SUPPORT_BUDGET_DIV["mid"] == 0.0
    assert opt.MAA_LINEAGE_SUPPORT_BUDGET_DIV["late"] == opt.MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV["late"]
    # Late jewels and anoints are NOT capped at the old rigid 4.5 / 2.0 Div sub-caps
    assert opt.MAA_WHOLE_BUILD_JEWEL_SUBCAPS_DIV["late"] == 25.0
    assert opt.MAA_ANOINT_BUDGET_DIV["late"] == 25.0
    # Remaining budget helper lets cheap Late gear (e.g. 2 Div spent) flow >4.5 Div into jewels
    assert opt.compute_maa_remaining_budget_div("late", 2.0, use_known_subtotal_cap=True) == 13.0
    assert opt.compute_maa_remaining_budget_div("late", 2.0, use_known_subtotal_cap=False) == 23.0
    assert opt.compute_maa_remaining_budget_div("chase", 999.0) is None
    # Remaining Lineage headroom subtracts non-Lineage known cost on Late and is strictly 0.0 on Early/Mid
    r_l, bp_l, it_l, *_ = opt._replay_tier("late", maa_saved["late"], impale_max_states=16)
    rem_lin_l = opt._remaining_lineage_budget_div(
        "late", r_l, bp_l, it_l, str(maa_saved["late"].get("anoint_name") or "")
    )
    assert rem_lin_l is not None and 0.0 <= rem_lin_l < opt.MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV["late"]
    assert opt._remaining_lineage_budget_div("early", None, bp_l, it_l) == 0.0
    assert opt._remaining_lineage_budget_div("mid", None, bp_l, it_l) == 0.0

    # Injecting a cheap Lineage support in Early/Mid must fail within_known_budget_gate even when under Div cap
    for tier in ("early", "mid"):
        row = copy.deepcopy(maa_saved[tier])
        row["searched_supports"]["Worldcutter"] = ["Combo Finisher II", "Vorana's Siege"]
        _, _, items, *_ = opt._replay_tier(tier, maa_saved[tier], impale_max_states=16)
        led = opt.build_maa_whole_build_cost_ledger(tier, row, items, (), anoint_name=str(row.get("anoint_name") or ""))
        assert led["within_known_budget_gate"] is False


def test_karui_lesson_shared_across_tiers(maa_saved: dict) -> None:
    """Act 4 Karui Lesson is a one-time blessing: all 4 saved tiers share one lesson & joint selector picks one."""
    lessons = {str(maa_saved[t].get("karui_lesson") or "kaom") for t in ("early", "mid", "late", "chase")}
    assert len(lessons) == 1
    chosen = opt.select_joint_maa_karui_lesson({t: maa_saved[t] for t in ("early", "mid", "late", "chase")})
    assert chosen in ("kaom", "rakiata")
