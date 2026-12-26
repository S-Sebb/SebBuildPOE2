"""Focused behavioral & mathematical tests for Batch 2A MAA Sword conditionals and exact joint Tireless/Impale."""

from __future__ import annotations

import dataclasses
import json
import math

from sebbuild_poe2.core import paths as P
from sebbuild_poe2.maa_sword import builder, items_v4
from sebbuild_poe2.maa_sword import engine as v4
from sebbuild_poe2.maa_sword import sim_base as v2sim

FINALITY_NID = "51867"
DISPATCH_FOES_NID = "58939"
HALE_HEART_NID = "15374"
BLOODLETTING_NID = "54990"
ADRENALINE_RUSH_NID = "17340"


def _make_maa_blueprints():
    bps = v4.get_v3_blueprints()
    maa_v6 = next(b for b in bps if b.key == "master_at_arms_blood_sand_sword")
    maa_v7 = dataclasses.replace(
        maa_v6,
        asc_nodes=["34463", "50042", "8478", "32805", "45394", "30726", "1276", "57008", "27144", "34566", "49874"],
        lucky_phys=False,
        use_malice_impale=True,
        use_her_decl=False,
        v7_maa_supports=True,
        boss_all_ws2=True,
        cc2_dist_m=1.25,
        chase_use_atalui=False,
        karui_lesson="kaom",
    )
    maa_em = dataclasses.replace(maa_v7, v7_maa_supports=False)
    return maa_em, maa_v7


_BASELINE_CACHE: dict[str, dict] = {}


def _sim_tier(
    tier: str,
    *,
    extra_nodes: list[str] | None = None,
    extra_ws1_nodes: list[str] | None = None,
    bp_overrides: dict | None = None,
    items_override=None,
) -> dict:
    is_baseline = (not extra_nodes) and (not extra_ws1_nodes) and (not bp_overrides) and (items_override is None)
    if is_baseline and tier in _BASELINE_CACHE:
        return _BASELINE_CACHE[tier]
    v4_all = json.loads(P.MAA_RESULTS_JSON.read_text())
    raw = v4_all[tier]
    maa_em, maa_v7 = _make_maa_blueprints()
    bp = maa_v7 if tier in ("late", "chase") else maa_em
    if bp_overrides:
        bp = dataclasses.replace(bp, **bp_overrides)
    alloc = list(raw["alloc_nodes"])
    for nid in extra_nodes or []:
        if nid not in alloc:
            alloc.append(nid)
    ws1 = list(raw["weapon_set_1_nodes"])
    for nid in extra_ws1_nodes or []:
        if nid not in ws1:
            ws1.append(nid)
    its = items_override if items_override is not None else builder._rebuild_tier_items_from_raw(tier, raw)
    res = v4.simulate_v3_build_tier(
        bp,
        tier,
        fixed_alloc_nodes=alloc,
        travel_allocs_override=None,
        ws2_nodes_override=raw["weapon_set_2_nodes"],
        ws1_nodes_override=ws1,
        items_override=its,
        _allow_disconnected_probe=bool(extra_nodes or extra_ws1_nodes),
        relax_attributes=True,
    )
    if is_baseline:
        _BASELINE_CACHE[tier] = res
    return res


def test_conditional_passive_parsing_is_isolated_from_unconditional_buckets():
    nodes = v2sim.RAW_NODES

    st_fin, _ = v2sim.parse_passive_stats([FINALITY_NID], nodes)
    assert st_fin["low_life_enemy_hit_dmg"] == 60.0
    assert st_fin["inc_generic_dmg"] == 0.0 and st_fin["inc_attack"] == 0.0

    st_disp, _ = v2sim.parse_passive_stats([DISPATCH_FOES_NID], nodes)
    assert st_disp["low_life_enemy_crit_dmg"] == 50.0
    assert st_disp["inc_crit_dmg"] == 0.0 and st_disp["boss_only_crit_dmg"] == 0.0

    st_hale, _ = v2sim.parse_passive_stats([HALE_HEART_NID], nodes)
    assert st_hale["inc_life_recovery_rate"] == 15.0
    assert st_hale["inc_life_regen_rate"] == 0.0

    st_bl, _ = v2sim.parse_passive_stats([BLOODLETTING_NID], nodes)
    assert st_bl["bleeding_enemy_attack_dmg"] == 20.0
    assert st_bl["bleed_faster_pct"] == 10.0
    assert st_bl["inc_attack"] == 0.0 and st_bl["inc_generic_dmg"] == 0.0

    # Bleeding Critical Damage Bonus nodes (57227: +15%, 22864 Tainted Strike: +30%) stay isolated too
    st_bl_crit, _ = v2sim.parse_passive_stats(["57227", "22864"], nodes)
    assert st_bl_crit["bleeding_enemy_crit_dmg"] == 45.0
    assert st_bl_crit["inc_crit_dmg"] == 0.0 and st_bl_crit["boss_only_crit_dmg"] == 0.0

    st_ar, _ = v2sim.parse_passive_stats([ADRENALINE_RUSH_NID], nodes)
    assert st_ar["killed_recently_as"] == 8.0
    assert st_ar["killed_recently_ms"] == 4.0
    assert st_ar["inc_as"] == 0.0 and st_ar["inc_ms"] == 0.0

    # Guard nodes: player-on-Low-Life / minion / companion / missing-Life recovery lines must NEVER leak
    for guard_nid in ("56453", "59541", "37266", "62804"):
        st_g, _ = v2sim.parse_passive_stats([guard_nid], nodes)
        assert st_g["low_life_enemy_hit_dmg"] == 0.0
        assert st_g["inc_life_recovery_rate"] == 0.0
        assert st_g["inc_attack"] == 0.0


def test_finality_and_dispatch_foes_use_exact_harmonic_mean_and_zero_clear():
    # 1. With Blood Price (Late tier: 10% enemy Life reserved -> 35/90 = 38.89% Low Life HP share)
    late_bp_items = items_v4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    base_late = _sim_tier("late", items_override=late_bp_items)
    ll_late = _sim_tier("late", extra_nodes=[FINALITY_NID, DISPATCH_FOES_NID], items_override=late_bp_items)

    cu = ll_late["conditional_uptimes"]
    assert math.isclose(cu["boss_low_life_hp_share"], 35.0 / 90.0, abs_tol=1e-4)
    assert cu["clear_low_life_uptime"] == 0.0
    assert cu["finality_parsed_pct"] == 60.0
    assert cu["dispatch_foes_parsed_pct"] == 50.0

    # High-life phase DPS must be IDENTICAL to baseline (zero unconditional leakage!)
    exp_base = base_late["offense"]["exp"]
    exp_ll = ll_late["offense"]["exp"]
    assert exp_ll["steady_state_dps_high_life"] == exp_base["steady_state_dps"]
    assert exp_ll["steady_state_dps_low_life"] > exp_ll["steady_state_dps_high_life"] * 1.12

    # Exact harmonic-mean check vs naive linear average & unconditional
    h_dps = float(exp_ll["steady_state_dps_high_life"])
    l_dps = float(exp_ll["steady_state_dps_low_life"])
    expected_harmonic = 1.0 / ((55.0 / 90.0) / h_dps + (35.0 / 90.0) / l_dps)
    naive_linear = (55.0 / 90.0) * h_dps + (35.0 / 90.0) * l_dps
    assert abs(exp_ll["steady_state_dps"] - expected_harmonic) <= 2.0
    assert exp_ll["steady_state_dps"] < naive_linear
    assert exp_ll["steady_state_dps"] < l_dps
    # Hits kill at the release timestamp. Higher low-life damage can leave
    # the lethal release unchanged in one encounter (engine._run_event_pass).
    assert exp_ll["raw_trace_dps"] > exp_base["raw_trace_dps"]
    times = [(ll_late["offense"][case]["ttk_s"], base_late["offense"][case]["ttk_s"]) for case in ("std", "exp")]
    assert all(after <= before for after, before in times)
    assert any(after < before for after, before in times)

    # Clear DPS (1-shot trash at 90-100% HP) must get strictly 0% from Finality & Dispatch Foes!
    assert ll_late["offense"]["clear_dps"] == base_late["offense"]["clear_dps"]

    # 2. Without Blood Price (Early tier with generic Rare Helm: 0% enemy Life reserved -> 35/100 = 35.0% Low Life HP share)
    early_nobp_items = items_v4.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False)
    base_early = _sim_tier("early", items_override=early_nobp_items)
    ll_early = _sim_tier("early", extra_nodes=[FINALITY_NID, DISPATCH_FOES_NID], items_override=early_nobp_items)
    cu_e = ll_early["conditional_uptimes"]
    assert math.isclose(cu_e["boss_low_life_hp_share"], 0.35, abs_tol=1e-4)
    assert cu_e["clear_low_life_uptime"] == 0.0
    assert ll_early["offense"]["clear_dps"] == base_early["offense"]["clear_dps"]

    h_e = float(ll_early["offense"]["exp"]["steady_state_dps_high_life"])
    l_e = float(ll_early["offense"]["exp"]["steady_state_dps_low_life"])
    expected_harm_e = 1.0 / (0.65 / h_e + 0.35 / l_e)
    assert abs(ll_early["offense"]["exp"]["steady_state_dps"] - expected_harm_e) <= 2.0
    assert ll_early["offense"]["exp"]["steady_state_dps"] < (0.65 * h_e + 0.35 * l_e)

    # 3. Apples-to-apples Blood Price comparison (Late items with Blood Price vs 0% boss_life_reserved_pct)
    late_items_no_res = items_v4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    for it in late_items_no_res:
        if "boss_life_reserved_pct" in it.computed_global:
            it.computed_global["boss_life_reserved_pct"] = 0.0
    base_no_res = _sim_tier("late", items_override=late_items_no_res)
    ll_no_res = _sim_tier("late", extra_nodes=[FINALITY_NID, DISPATCH_FOES_NID], items_override=late_items_no_res)
    assert math.isclose(ll_no_res["conditional_uptimes"]["boss_low_life_hp_share"], 0.35, abs_tol=1e-4)
    gain_with_bp = ll_late["offense"]["exp"]["steady_state_dps"] / base_late["offense"]["exp"]["steady_state_dps"]
    gain_without_bp = (
        ll_no_res["offense"]["exp"]["steady_state_dps"] / base_no_res["offense"]["exp"]["steady_state_dps"]
    )
    assert gain_with_bp > gain_without_bp > 1.0


def test_hale_heart_scales_blood_magic_life_regen_and_leech_by_1_15x_not_mana():
    # Blood Magic (Late tier): Hale Heart multiplies Life Regen AND Life Leech recovery rate by 1.15x
    base_late = _sim_tier("late")
    hale_late = _sim_tier("late", extra_nodes=[HALE_HEART_NID])

    sd0 = base_late["offense"]["sustain_detail"]
    sd1 = hale_late["offense"]["sustain_detail"]
    assert sd0["life_recovery_rate_mult"] == 1.0
    assert sd1["life_recovery_rate_mult"] == 1.15
    assert hale_late["conditional_uptimes"]["hale_heart_life_recovery_rate_mult"] == 1.15
    assert math.isclose(sd1["avg_regen_s"], sd0["avg_regen_s"] * 1.15, abs_tol=0.15)
    assert math.isclose(sd1["peak_instance_leech_s"], sd0["peak_instance_leech_s"] * 1.15, abs_tol=0.25)
    assert math.isclose(hale_late["offense"]["recovery_s"], base_late["offense"]["recovery_s"] * 1.15, abs_tol=0.35)

    # Non-Blood-Magic (Early Mana tier with Rare Helm): Hale Heart scales Life recovery by 1.15x, NEVER Mana Regen or Mana Leech!
    early_mana_items = items_v4.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False)
    base_early = _sim_tier("early", items_override=early_mana_items)
    hale_early = _sim_tier("early", extra_nodes=[HALE_HEART_NID], items_override=early_mana_items)
    sd_e0 = base_early["offense"]["sustain_detail"]
    sd_e1 = hale_early["offense"]["sustain_detail"]
    assert sd_e1["base_m_regen_s"] == sd_e0["base_m_regen_s"]
    assert sd_e1["peak_inst_m_leech_s"] == sd_e0["peak_inst_m_leech_s"]
    assert math.isclose(
        hale_early["offense"]["life_recovery_s"],
        base_early["offense"]["life_recovery_s"] * 1.15,
        abs_tol=0.25,
    )


def test_bloodletting_gives_zero_with_no_bleed_sources_and_scales_with_real_bleed_uptime():
    # 1. Zero Bleed sources (no Bloodied Blade / Blood Waves, 0% Bleed chance) -> strictly 0% vs-Bleeding bonus!
    no_bleed_base = _sim_tier("late", bp_overrides={"stance_mode": "ice_sand_wc", "bleed_chance_pct": 0.0})
    no_bleed_bl = _sim_tier(
        "late",
        extra_nodes=[BLOODLETTING_NID],
        bp_overrides={"stance_mode": "ice_sand_wc", "bleed_chance_pct": 0.0},
    )
    assert no_bleed_bl["conditional_uptimes"]["boss_bleed_uptime_exp"] == 0.0
    assert no_bleed_bl["conditional_uptimes"]["clear_bleed_uptime"] == 0.0
    assert no_bleed_bl["offense"]["exp"]["steady_state_dps"] == no_bleed_base["offense"]["exp"]["steady_state_dps"]
    assert no_bleed_bl["offense"]["clear_dps"] == no_bleed_base["offense"]["clear_dps"]

    # 2. Explicit 25% Bleed chance on Phys hits -> rolling 8.0s/1.10 = 7.273s Bleed uptime -> Boss DPS gain!
    ch_bleed_base = _sim_tier("late", bp_overrides={"stance_mode": "ice_sand_wc", "bleed_chance_pct": 25.0})
    ch_bleed_bl = _sim_tier(
        "late",
        extra_nodes=[BLOODLETTING_NID],
        bp_overrides={"stance_mode": "ice_sand_wc", "bleed_chance_pct": 25.0},
    )
    cu_ch = ch_bleed_bl["conditional_uptimes"]
    assert 0.5 < cu_ch["boss_bleed_uptime_exp"] < 1.0
    assert math.isclose(cu_ch["bleed_duration_s"], 8.0 / 1.10, abs_tol=1e-3)
    assert ch_bleed_bl["offense"]["exp"]["steady_state_dps"] > ch_bleed_base["offense"]["exp"]["steady_state_dps"]
    assert ch_bleed_bl["offense"]["clear_dps"] == ch_bleed_base["offense"]["clear_dps"]

    # 3. Standard MAA Blood Stance (Bloodied Blade Explosion + Blood-Enhanced Cyclone Waves) -> dynamic rolling uptime
    maa_base = _sim_tier("late")
    maa_bl = _sim_tier("late", extra_nodes=[BLOODLETTING_NID])
    assert 0.7 < maa_bl["conditional_uptimes"]["boss_bleed_uptime_exp"] < 1.0
    assert maa_bl["offense"]["exp"]["steady_state_dps"] > maa_base["offense"]["exp"]["steady_state_dps"]
    assert maa_bl["offense"]["clear_dps"] == maa_base["offense"]["clear_dps"]


def test_adrenaline_rush_applies_on_set1_clear_and_is_strictly_zero_on_set2_boss():
    base_late = _sim_tier("late")

    # Test BOTH shared allocation and Set I-only allocation (relative to base_late's pre-existing Set I killed_recently MS)
    base_cu = base_late["conditional_uptimes"]
    for res_ar in (
        _sim_tier("late", extra_nodes=[ADRENALINE_RUSH_NID]),
        _sim_tier("late", extra_ws1_nodes=[ADRENALINE_RUSH_NID]),
    ):
        cu = res_ar["conditional_uptimes"]
        assert cu["adrenaline_rush_boss_uptime"] == 0.0
        assert cu["adrenaline_rush_clear_uptime"] == 1.0
        assert cu["adrenaline_rush_clear_as_pct"] >= 8.0
        assert cu["adrenaline_rush_clear_ms_pct"] >= 4.0

        # Set II single-target Pinnacle Boss: strictly 0% impact on DPS, TTK, and Boss MS!
        assert res_ar["offense"]["exp"]["steady_state_dps"] == base_late["offense"]["exp"]["steady_state_dps"]
        assert res_ar["offense"]["std"]["steady_state_dps"] == base_late["offense"]["std"]["steady_state_dps"]
        assert res_ar["offense"]["exp"]["ttk_s"] == base_late["offense"]["exp"]["ttk_s"]
        assert res_ar["mobility"]["walk_ms_pct"] == base_late["mobility"]["walk_ms_pct"]
        assert res_ar["mobility"]["cyclone_ms_pct"] == base_late["mobility"]["cyclone_ms_pct"]

        # Set I Clear: strictly higher Clear DPS and Clear Walk MS when Adrenaline Rush is added!
        if ADRENALINE_RUSH_NID not in (set(base_late["alloc_nodes"]) | set(base_late["weapon_set_1_nodes"])):
            assert res_ar["offense"]["clear_dps"] > base_late["offense"]["clear_dps"]
            assert res_ar["mobility"]["clear_walk_ms_pct"] > base_late["mobility"]["clear_walk_ms_pct"]
        else:
            assert cu["adrenaline_rush_clear_ms_pct"] == base_cu["adrenaline_rush_clear_ms_pct"]
        assert res_ar["mobility"]["clear_walk_ms_pct"] > res_ar["mobility"]["walk_ms_pct"]
        assert res_ar["mobility"]["clear_cyclone_ms_pct"] > res_ar["mobility"]["cyclone_ms_pct"]


def test_exact_joint_tireless_impale_matches_brute_force_outcome_replay():
    # 1. Multi-cast Tireless scenario (max_emp_charges=2, p_tireless_keep=0.25) compared against exact brute-force
    #    enumeration over ALL possible Tireless retention trajectories!
    p_keep = 0.25
    max_c = 2
    # Sequence: iCry(reset->2) -> Cast 1 (WC, 1 hit, 1000) -> Cast 2 (BB, 1 hit, 500) ->
    #           Cast 3 (Cyc, 2 hits, 200 each; marginal p_emp = 1 - 0.75^2 = 0.4375!) ->
    #           Cast 4 (SS, 1 hit, 400) -> Cast 5 (unemp follow-up after 0-charge drain)
    script = [
        ("icry", None, 0, 0.0),
        ("cast", v4.JointTirelessImpaleTracker.SLOT_WC, 1, 1000.0),
        ("cast", v4.JointTirelessImpaleTracker.SLOT_BB, 1, 500.0),
        ("cast", v4.JointTirelessImpaleTracker.SLOT_CYC, 2, 200.0),
        ("cast", v4.JointTirelessImpaleTracker.SLOT_SS, 1, 400.0),
        ("cast", v4.JointTirelessImpaleTracker.SLOT_WC, 1, 300.0),
    ]

    tracker = v4.JointTirelessImpaleTracker(
        p_mit_imp=1.0, max_emp_charges=max_c, p_tireless_keep=p_keep, max_stacks=20.0
    )
    tracker_damages: list[float] = []
    for kind, slot, n_hits, pre_phys in script:
        if kind == "icry":
            tracker.reset_charges()
        else:
            tracker.start_cast(slot, 1.0)
            for _ in range(n_hits):
                tracker_damages.append(tracker.process_hit(slot, 1.0, pre_phys, can_push_emp=True))
            tracker.finish_cast(slot)

    # Brute-force recursive trajectory enumeration
    bf_damages = [0.0] * len(tracker_damages)
    bf_end_weight = 0.0
    bf_charge_dist = [0.0] * (max_c + 1)

    def _replay(step_i: int, hit_cursor: int, charges: int, q: list[float], prob: float) -> None:
        nonlocal bf_end_weight
        if step_i == len(script):
            bf_end_weight += prob * len(q)
            bf_charge_dist[charges] += prob
            return
        kind, _slot, n_hits, pre_phys = script[step_i]
        if kind == "icry":
            _replay(step_i + 1, hit_cursor, max_c, q, prob)
            return
        if charges == 0:
            q2 = list(q)
            for h in range(n_hits):
                if q2:
                    q2.sort(reverse=True)
                    bf_damages[hit_cursor + h] += prob * q2.pop(0)
            _replay(step_i + 1, hit_cursor + n_hits, 0, q2, prob)
        else:
            q2 = list(q)
            for _h in range(n_hits):
                q2.append(0.30 * pre_phys)
                q2.sort(reverse=True)
                q2 = q2[:20]
            _replay(step_i + 1, hit_cursor + n_hits, charges, q2, prob * p_keep)
            _replay(step_i + 1, hit_cursor + n_hits, charges - 1, q2, prob * (1.0 - p_keep))

    _replay(0, 0, 0, [], 1.0)

    for idx_h, (d_tr, d_bf) in enumerate(zip(tracker_damages, bf_damages, strict=True)):
        assert math.isclose(d_tr, d_bf, rel_tol=1e-12, abs_tol=1e-12), (
            f"Hit {idx_h} mismatch: tracker={d_tr} vs brute_force={d_bf}"
        )
    assert math.isclose(tracker.total_weight(), bf_end_weight, rel_tol=1e-12)
    for c_i in range(max_c + 1):
        assert math.isclose(tracker.charge_dist()[c_i], bf_charge_dist[c_i], rel_tol=1e-12)
    assert math.isclose(sum(tracker.states.values()), 1.0, rel_tol=1e-12)

    # 2. Exact 131.25 damage / 0.875 remaining weight scenario directly on JointTirelessImpaleTracker:
    #    1 existing stack (300) + Cast at p_emp=0.4375 (2 hits pushing 60 each if empowered) + unemp follow-up!
    jt = v4.JointTirelessImpaleTracker(p_mit_imp=1.0, max_emp_charges=2, p_tireless_keep=0.25, max_stacks=20.0)
    jt.reset_charges(2)
    # Cast A (WC, 100% empowered -> pushes 300; charges: 2 w/ 0.25, 1 w/ 0.75)
    jt.start_cast(jt.SLOT_WC, 1.0)
    assert jt.process_hit(jt.SLOT_WC, 1.0, 1000.0, can_push_emp=True) == 0.0
    jt.finish_cast(jt.SLOT_WC)
    # Cast B (BB, 100% empowered, no push -> charges: 2 w/ 0.0625, 1 w/ 0.375, 0 w/ 0.5625 => P(c>0) = 0.4375!)
    jt.start_cast(jt.SLOT_BB, 1.0)
    jt.finish_cast(jt.SLOT_BB)
    assert math.isclose(sum(jt.charge_dist()[1:]), 0.4375, rel_tol=1e-12)
    # Cast C (2-hit Cyclone at p_emp = 0.4375)
    p_cyc = jt.start_cast(jt.SLOT_CYC, 1.0)
    assert math.isclose(p_cyc, 0.4375, rel_tol=1e-12)
    d_c1 = jt.process_hit(jt.SLOT_CYC, 1.0, 200.0, can_push_emp=True)
    d_c2 = jt.process_hit(jt.SLOT_CYC, 1.0, 200.0, can_push_emp=True)
    jt.finish_cast(jt.SLOT_CYC)
    assert math.isclose(d_c1, 0.5625 * 300.0, rel_tol=1e-12)
    assert math.isclose(d_c2, 0.0, abs_tol=1e-12)
    # Force charges -> 0 for deterministic unempowered Cast D
    jt.reset_charges(0)
    jt.start_cast(jt.SLOT_SS, 1.0)
    d_next = jt.process_hit(jt.SLOT_SS, 1.0, 0.0, can_push_emp=False)
    jt.finish_cast(jt.SLOT_SS)
    assert math.isclose(d_next, 131.25, rel_tol=1e-12)
    assert math.isclose(jt.total_weight(), 0.875, rel_tol=1e-12)


def test_fractional_hit_occurrence_branches_in_joint_impale_tracker():
    # Two-hit counterexample: 50% empowered 1000-phys hit (strength 300) followed by an independent 50%
    # unempowered hit must yield exact 0.5 * 0.5 * 300 = 75.0 damage and 0.25 expected stacks remaining
    # (NOT 150.0 damage / 0.0 stacks from deterministic fractional stack weights!).
    jt = v4.JointTirelessImpaleTracker(p_mit_imp=1.0, max_emp_charges=1, p_tireless_keep=0.0, max_stacks=20.0)
    jt.reset_charges(1)
    jt.start_cast(jt.SLOT_WC, 1.0)
    assert jt.process_hit(jt.SLOT_WC, 0.5, 1000.0, can_push_emp=True) == 0.0
    jt.finish_cast(jt.SLOT_WC)
    assert math.isclose(jt.total_weight(), 0.5, rel_tol=1e-12)
    assert math.isclose(sum(jt.states.values()), 1.0, rel_tol=1e-12)

    jt.start_cast(jt.SLOT_SS, 1.0)
    dmg = jt.process_hit(jt.SLOT_SS, 0.5, 0.0, can_push_emp=False)
    jt.finish_cast(jt.SLOT_SS)
    assert math.isclose(dmg, 75.0, rel_tol=1e-12)
    assert math.isclose(jt.total_weight(), 0.25, rel_tol=1e-12)
    assert math.isclose(sum(jt.states.values()), 1.0, rel_tol=1e-12)


def test_bleed_bb_hit_shares_cycle_blood_activation_group_with_bb_expl():
    # With p_blood = 0.5, 100% accuracy, and 100% explicit Bleed chance on WS2: 2 bb_hit + 1 bb_expl all depend on
    # the SAME cycle Blood activation, so a subsequent hit sees exactly 50% Bleeding uptime (NOT 87.5%!).
    events = [
        (0.1, "bb_hit", 0.5, False, 0),
        (0.2, "bb_hit", 0.5, False, 0),
        (0.3, "bb_expl", 0.5, False, 0),
        # Probe hit on WS1 (0% WS1 explicit bleed chance) so only the Blood-group events can inflict Bleed
        (1.0, "wc_strike", 0.0, True, 0),
    ]
    cyc_recs = [{"p_blood": 0.5}]
    ev_probs, avg_full, avg_steady = v4.compute_event_bleed_uptimes(
        all_events=events,
        cycle_records=cyc_recs,
        bleed_dur_s=8.0,
        can_bleed_phys=True,
        bleed_chance_frac_ws1=0.0,
        bleed_chance_frac_ws2=1.0,
        hit_chance_ws1=1.0,
        hit_chance_ws2=1.0,
        stance_mode="sand_wc_blood_cyc",
        tot_sched_t=2.0,
    )
    assert math.isclose(ev_probs[0], 0.0, abs_tol=1e-12)
    # Within the same cycle, bb_hit #2 and bb_expl ONLY occur when cycle 0 Blood activation succeeded, so
    # conditioned on the attacking hit occurring, prior bb_hit #1 definitely occurred and bled (P = 1.0)!
    assert math.isclose(ev_probs[1], 1.0, rel_tol=1e-12)
    assert math.isclose(ev_probs[2], 1.0, rel_tol=1e-12)
    # Unconditional subsequent hit (wc_strike) sees exact 50% Bleeding uptime (NOT 87.5%!).
    assert math.isclose(ev_probs[3], 0.5, rel_tol=1e-12)
    # Bleed active on [0.1, 2.0] with prob 0.5 -> full average = 0.5 * 1.9 / 2.0 = 0.475, steady [1.0, 2.0] = 0.5
    assert math.isclose(avg_full, 0.475, rel_tol=1e-12)
    assert math.isclose(avg_steady, 0.5, rel_tol=1e-12)


def test_joint_tracker_matches_compute_event_emp_probs_and_bounded_cap_invariants():
    # 1. Verify compute_event_emp_probs and JointTirelessImpaleTracker marginal empowerment probabilities agree
    #    across a multi-cycle schedule with p_blood < 1.0, Tireless p_keep=0.25, and bounded max_states=160!
    all_ev: list[tuple[float, str, float, bool, int]] = []
    cyc_recs: list[dict] = []
    t = 0.0
    for ci in range(16):
        pb = 0.85 if ci % 2 == 0 else 0.92
        ps = 0.90 if ci % 3 == 0 else 1.0
        cyc_recs.append({"p_blood": pb, "p_sand": ps})
        all_ev.append((t + 0.0, "cost_bb", 10.0, False, ci))
        all_ev.append((t + 0.1, "bb_hit", pb, False, ci))
        all_ev.append((t + 0.2, "bb_expl", pb, False, ci))
        all_ev.append((t + 0.3, "cyc_hit", 10.0, True, ci))
        all_ev.append((t + 0.4, "cyc_wave", pb * 0.65, True, ci))
        all_ev.append((t + 0.5, "cyc_hit", 10.0, True, ci))
        if ci % 4 == 1:
            all_ev.append((t + 0.6, "cost_sb", 10.0, False, ci))
            all_ev.append((t + 0.75, "sb_hit", 0.0, False, ci))
        all_ev.append((t + 0.8, "ss_hit", 10.0, False, ci))
        all_ev.append((t + 0.95, "ss_disk", ps, False, ci))
        if ci % 2 == 0:
            all_ev.append((t + 1.0, "cost_icry", 10.0, True, ci))
        all_ev.append((t + 1.1, "cost_wc", 10.0, False, ci))
        all_ev.append((t + 1.3, "wc_strike", 1.0, False, ci))
        all_ev.append((t + 1.45, "wc_sand_emp", ps, False, ci))
        t += 2.0

    ev_emp_probs, ev_cast_ids, _ = v4.compute_event_emp_probs(all_ev, cyc_recs, max_emp_charges=2, p_tireless_keep=0.25)
    last_idx: dict[int, int] = {}
    for idx_e, cid in enumerate(ev_cast_ids):
        if cid >= 0:
            last_idx[cid] = idx_e

    jt = v4.JointTirelessImpaleTracker(
        p_mit_imp=1.0, max_emp_charges=2, p_tireless_keep=0.25, max_stacks=20.0, max_states=160
    )
    cyc_started = -1
    for idx_e, (_ev_t, ev_k, _ev_v, _ws1, ev_ci) in enumerate(all_ev):
        cr = cyc_recs[ev_ci]
        done_slot = -1
        if ev_k == "cost_icry":
            jt.reset_charges()
        elif ev_k == "cost_bb":
            p_j = jt.start_cast(jt.SLOT_BB, cr["p_blood"])
            assert math.isclose(p_j, ev_emp_probs[idx_e], rel_tol=1e-11, abs_tol=1e-11)
        elif ev_k == "cost_wc":
            p_j = jt.start_cast(jt.SLOT_WC, 1.0, p_secondary=cr["p_sand"])
            assert math.isclose(p_j, ev_emp_probs[idx_e], rel_tol=1e-11, abs_tol=1e-11)
        elif ev_k == "cost_sb":
            p_j = jt.start_cast(jt.SLOT_SB, 1.0)
            assert math.isclose(p_j, ev_emp_probs[idx_e], rel_tol=1e-11, abs_tol=1e-11)
        elif ev_k in ("cyc_hit", "cyc_wave"):
            if ev_ci != cyc_started:
                cyc_started = ev_ci
                p_j = jt.start_cast(jt.SLOT_CYC, 1.0, p_secondary=cr["p_blood"])
                assert math.isclose(p_j, ev_emp_probs[idx_e], rel_tol=1e-11, abs_tol=1e-11)
            done_slot = jt.SLOT_CYC
            if ev_k == "cyc_hit":
                jt.process_hit(jt.SLOT_CYC, 1.0, 200.0 + ev_ci, can_push_emp=True)
            else:
                jt.process_hit(jt.SLOT_CYC, 0.65, 180.0 + ev_ci, can_push_emp=True, require_secondary=True)
        elif ev_k == "ss_hit":
            p_j = jt.start_cast(jt.SLOT_SS, 1.0, p_secondary=cr["p_sand"])
            assert math.isclose(p_j, ev_emp_probs[idx_e], rel_tol=1e-11, abs_tol=1e-11)
            done_slot = jt.SLOT_SS
            jt.process_hit(jt.SLOT_SS, 1.0, 300.0 + ev_ci, can_push_emp=True)
        elif ev_k == "ss_disk":
            done_slot = jt.SLOT_SS
            jt.process_hit(jt.SLOT_SS, 1.0, 120.0 + ev_ci, can_push_emp=True, require_secondary=True)
        elif ev_k in ("bb_hit", "bb_expl"):
            done_slot = jt.SLOT_BB
            jt.process_hit(jt.SLOT_BB, 1.0, 250.0 + ev_ci, can_push_emp=True, use_slot_skip=True)
        elif ev_k == "sb_hit":
            done_slot = jt.SLOT_SB
            jt.process_hit(jt.SLOT_SB, 1.0, 400.0 + ev_ci, can_push_emp=True)
        elif ev_k == "wc_strike":
            done_slot = jt.SLOT_WC
            jt.process_hit(jt.SLOT_WC, 1.0, 1000.0 + ev_ci, can_push_emp=True)
        elif ev_k == "wc_sand_emp":
            done_slot = jt.SLOT_WC
            jt.process_hit(jt.SLOT_WC, 1.0, 350.0 + ev_ci, can_push_emp=True, require_secondary=True)

        cid = ev_cast_ids[idx_e]
        if done_slot >= 0 and cid >= 0 and last_idx.get(cid) == idx_e:
            jt.finish_cast(done_slot)

    assert jt.max_state_count <= 160
    assert math.isclose(sum(jt.states.values()), 1.0, rel_tol=1e-12)
    assert 0.0 <= jt.tail_merged_mass <= 1.0

    # 2. Verify production Late tier exposes tail_merged_mass and respects the 160-state bound
    res_late = _sim_tier("late")
    imp_d = res_late["offense"]["exp"]["impale_diag"]
    cu = res_late["conditional_uptimes"]
    assert imp_d["joint_max_states"] <= 160
    assert "tail_merged_mass" in imp_d and 0.0 <= imp_d["tail_merged_mass"] <= 1.0
    assert "impale_tail_merged_mass_exp" in cu and 0.0 <= cu["impale_tail_merged_mass_exp"] <= 1.0


def test_assumptions_registry_and_conditional_uptimes_keys():
    required = {
        "finality",
        "dispatch_foes",
        "hale_heart",
        "bloodletting",
        "adrenaline_rush",
        "tireless_impale_joint_state",
    }
    assert required.issubset(set(v4.MAA_CONDITIONAL_ASSUMPTIONS.keys()))
    for k in required:
        entry = v4.MAA_CONDITIONAL_ASSUMPTIONS[k]
        assert entry.get("verbatim_stats"), f"Missing verbatim_stats in {k}"
        assert entry.get("rationale"), f"Missing rationale in {k}"

    # Verify explicit Hale Heart stream transparency & bounded tail-merging transparency
    hh = v4.MAA_CONDITIONAL_ASSUMPTIONS["hale_heart"]
    assert hh["applied_streams"] == ["life_regen", "life_leech"]
    assert hh["diagnostic_only_streams"] == ["life_flask"]
    assert hh["unmodeled_streams"] == ["recoup"]

    ti = v4.MAA_CONDITIONAL_ASSUMPTIONS["tireless_impale_joint_state"]
    assert ti["production_max_states"] == 160
    assert "0.02%" in str(ti["measured_tail_bias_pct"])
    assert "exact" not in str(ti["name"]).lower()
