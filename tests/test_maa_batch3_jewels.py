"""
Batch 3B Tests — Master at Arms Sword Price-Evaluated Unique & Time-Lost Jewel Engine Integration
+ PR #7 R2 Cycle-Stance Correlation & Naming Regression Tests.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
import sys
import xml.etree.ElementTree as ET

import pytest

from sebbuild_poe2.core import export_helpers as exp3
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core.paths import MAA_RESULTS_JSON
from sebbuild_poe2.maa_sword import builder as maa_builder
from sebbuild_poe2.maa_sword import engine as v4
from sebbuild_poe2.maa_sword import items_v4
from sebbuild_poe2.maa_sword import optimizer as opt


@pytest.fixture(scope="module")
def maa_ctx() -> dict:
    raw = json.loads(MAA_RESULTS_JSON.read_text())
    bps = v4.get_v3_blueprints()
    maa_v6 = next(b for b in bps if b.key == "master_at_arms_blood_sand_sword")
    bp_base = dataclasses.replace(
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
    geom = je.get_default_geometry()
    out: dict = {"raw": raw, "geom": geom, "tiers": {}}
    for tier in ("early", "mid", "late", "chase"):
        d = raw[tier]
        ss_saved = d.get("searched_supports") or {}
        sp_pre = str(d.get("spirit_preset") or "")
        from sebbuild_poe2.maa_sword.optimizer import resolve_replay_heralds as _resolve_replay_heralds

        rot_f = (d.get("manual_actions") or {}).get("rotation_flags") or {}
        bp = dataclasses.replace(
            bp_base,
            armor_mode=d["armor_mode"],
            weapon_mode=d["weapon_mode"],
            asc_nodes=list(d.get("asc_nodes") or bp_base.asc_nodes),
            anoint_node=d["anoint_node"],
            use_bloodied_blade=bool(rot_f.get("use_bloodied_blade", False)),
            use_sand_scour=bool(rot_f.get("use_sand_scour", False)),
            use_smark=bool(rot_f.get("use_smark", False)),
            use_sandblast=bool(rot_f.get("use_sandblast", False)),
            use_icry=bool(rot_f.get("use_icry", True)),
            use_blade_conduit=bool(rot_f.get("use_blade_conduit", False)),
            use_blink=bool(rot_f.get("use_blink", False)),
            use_defiance_banner=bool(rot_f.get("use_defiance_banner", False)),
            use_echoing_strikes=bool(rot_f.get("use_echoing_strikes", False)),
            use_shock_and_awe=bool(rot_f.get("use_shock_and_awe", False)),
            use_slicing_winds=bool(rot_f.get("use_slicing_winds", False)),
            anoint_name=str(d.get("anoint_name") or ""),
            v7_maa_supports=(tier in ("late", "chase")),
            karui_lesson=str(d.get("karui_lesson") or "kaom"),
            chase_use_atalui=bool(d.get("chase_use_atalui", False)),
            clear_cyclone_ws1=bool(d.get("clear_cyclone_ws1", False)),
            spirit_preset=sp_pre or None,
            heralds=_resolve_replay_heralds(d),
            defensive_style=str(d.get("defensive_style") or bp_base.defensive_style),
            formative_years=str(d.get("formative_years") or bp_base.formative_years),
            wc_supports=tuple(ss_saved["Worldcutter"]) if ss_saved.get("Worldcutter") else None,
            sb_supports=tuple(ss_saved["Sandblast"]) if ss_saved.get("Sandblast") else None,
            berserk_supports=tuple(ss_saved.get("Berserk") or ()),
            maim_on_herald="Maim" in (ss_saved.get("Herald of Blood") or ()),
            bb_supports=tuple(ss_saved["Bloodied Blade"]) if ss_saved.get("Bloodied Blade") else None,
            ss_supports=tuple(ss_saved["Sand Scour"]) if ss_saved.get("Sand Scour") else None,
            wb_supports=tuple(ss_saved["War Banner"]) if ss_saved.get("War Banner") else None,
            cyc_supports=tuple(ss_saved.get("Cyclone") or d.get("cyc_supports") or ()) or None,
            icry_supports=tuple(ss_saved.get("Infernal Cry") or d.get("icry_supports") or ()) or None,
            bc_supports=tuple(ss_saved.get("Blade Conduit") or d.get("bc_supports") or ()) or None,
            smark_supports=tuple(ss_saved.get("Sniper's Mark") or d.get("smark_supports") or ()) or None,
            rd_supports=tuple(ss_saved.get("Rending Dash") or d.get("rd_supports") or ()) or None,
            map_stance_mode=str(rot_f.get("map_stance_mode") or d.get("map_stance_mode") or "none"),
            map_charge_route=str(rot_f.get("map_charge_route") or d.get("map_charge_route") or "none"),
            gear_profile=str(d.get("arch_id") or ""),
        )
        j_load_t, _ = maa_builder._deserialize_stage_jewels(d)
        j_anoint_t = maa_builder._saved_stage_anoint(d, j_load_t)
        items = maa_builder._rebuild_tier_items_from_raw(tier, d, anoint_name=j_anoint_t)
        out["tiers"][tier] = {"data": d, "bp": bp, "items": items}
    return out


def _rare_ruby(socket_nid: str, *, high_tier: bool = False) -> je.StandardRareJewel:
    if high_tier:
        return je.StandardRareJewel(
            base_type="Ruby",
            mods=(
                je.RareJewelMod("inc_melee", 12.0, "prefix", 1.0),
                je.RareJewelMod("inc_sword", 12.0, "prefix", 1.0),
                je.RareJewelMod("inc_crit_dmg", 18.0, "suffix", 1.0),
                je.RareJewelMod("warcry_cdr", 12.0, "suffix", 1.0),
            ),
            socket_nid=socket_nid,
        )
    return je.StandardRareJewel(
        base_type="Ruby",
        mods=(
            je.RareJewelMod("inc_melee", 10.0, "prefix", 0.5),
            je.RareJewelMod("inc_crit_dmg", 15.0, "suffix", 0.5),
        ),
        socket_nid=socket_nid,
    )


def _sim_late(
    maa_ctx: dict,
    jewels: tuple[je.Jewel, ...],
    *,
    alloc_nodes: list[str] | None = None,
    items_override=None,
    disconnected_nodes: set[str] | None = None,
    amulet_anoint: str | None = None,
    enforce_price_cap: bool = True,
    enforce_jewel_obtainability: bool = True,
) -> dict:
    t = maa_ctx["tiers"]["late"]
    d = t["data"]
    eff_alloc = alloc_nodes if alloc_nodes is not None else d["alloc_nodes"]
    eff_alloc_set = set(eff_alloc)
    eff_ws2 = [n for n in d["weapon_set_2_nodes"] if n in eff_alloc_set]
    return v4.simulate_v3_build_tier(
        t["bp"],
        "late",
        fixed_alloc_nodes=eff_alloc,
        ws2_nodes_override=eff_ws2,
        ws1_nodes_override=d["weapon_set_1_nodes"],
        items_override=items_override if items_override is not None else t["items"],
        jewel_loadout=jewels,
        disconnected_nodes=disconnected_nodes,
        amulet_anoint=amulet_anoint,
        enforce_price_cap=enforce_price_cap,
        enforce_jewel_obtainability=enforce_jewel_obtainability,
    )


def _tier_sockets(maa_ctx: dict, tier: str) -> list[str]:
    return list(maa_ctx["tiers"][tier]["data"]["alloc_jewel_sockets"])


@pytest.fixture(scope="module")
def maa_late_rare_base(maa_ctx: dict) -> dict:
    s0, s1 = _tier_sockets(maa_ctx, "late")[:2]
    return _sim_late(maa_ctx, (_rare_ruby(s0), _rare_ruby(s1)))


# ---------------------------------------------------------------------------
# 1. PR #7 R2 Follow-Up: Cycle-Stance Correlation & Naming Regression Tests
# ---------------------------------------------------------------------------


def test_pr7_r2_shared_cycle_blood_stance_impale_correlation():
    """Shared p_blood=0.5 between Bloodied Blade and Cyclone Blood Wave yields 9.75 extraction (NOT 4.875)."""
    tr = v4.JointTirelessImpaleTracker(p_mit_imp=1.0, max_emp_charges=1, p_tireless_keep=0.0, max_states=0)
    tr.reset_charges(1)
    # Bloodied Blade (p_blood=0.5) records STANCE_BLOOD and deposits 30.0 Impale stack (0.30 * 100) on active branch
    tr.start_cast(tr.SLOT_BB, p_used=0.5, record_stance=tr.STANCE_BLOOD)
    tr.process_hit(tr.SLOT_BB, hit_prob=1.0, emp_pre_mit_phys=100.0, can_push_emp=True, use_slot_skip=True)
    tr.finish_cast(tr.SLOT_BB)

    # Unempowered Cyclone inherits STANCE_BLOOD; Blood Wave has hit_prob=0.65 conditioned on STANCE_BLOOD=1
    tr.start_cast(tr.SLOT_CYC, p_used=1.0, inherit_secondary_stance=tr.STANCE_BLOOD)
    extracted = tr.process_hit(
        tr.SLOT_CYC,
        hit_prob=0.65,
        emp_pre_mit_phys=0.0,
        can_push_emp=False,
        require_secondary=True,
    )
    tr.finish_cast(tr.SLOT_CYC, clear_stance=tr.STANCE_BLOOD)

    # Exact: P(blood=1) * 0.65 * 30.0 = 0.5 * 0.65 * 30.0 = 9.75 (independent resampling would give 4.875!)
    assert math.isclose(extracted, 9.75, rel_tol=1e-9), f"Expected 9.75, got {extracted}"
    assert math.isclose(sum(tr.states.values()), 1.0, rel_tol=1e-9)


def test_pr7_r2_shared_cycle_sand_stance_impale_correlation():
    """Shared p_sand=0.5 between Sand Scour and Worldcutter Sandstorm avoids independent resampling."""
    tr = v4.JointTirelessImpaleTracker(p_mit_imp=1.0, max_emp_charges=1, p_tireless_keep=0.0, max_states=0)
    tr.reset_charges(1)
    tr.start_cast(tr.SLOT_SS, p_used=0.5, record_stance=tr.STANCE_SAND_EVEN)
    tr.process_hit(tr.SLOT_SS, hit_prob=1.0, emp_pre_mit_phys=100.0, can_push_emp=True, use_slot_skip=True)
    tr.finish_cast(tr.SLOT_SS)

    tr.start_cast(tr.SLOT_WC, p_used=1.0, inherit_secondary_stance=tr.STANCE_SAND_EVEN)
    extracted = tr.process_hit(
        tr.SLOT_WC,
        hit_prob=1.0,
        emp_pre_mit_phys=0.0,
        can_push_emp=False,
        require_secondary=True,
    )
    tr.finish_cast(tr.SLOT_WC, clear_stance=tr.STANCE_SAND_EVEN)

    # Exact: P(sand=1) * 30.0 = 15.0 (independent resampling would give 7.5!)
    assert math.isclose(extracted, 15.0, rel_tol=1e-9), f"Expected 15.0, got {extracted}"


def test_pr7_r2_same_cycle_sand_disks_bleed_uptime_is_50pct_not_75pct():
    """Two same-cycle Sand Disks at p_sand=0.5 yield 50% unconditional Bleed uptime (NOT 75%) and 100% conditioned."""
    # Two ss_disk hits in cycle 0 with p_sand=0.5, hc=1.0, bc=1.0, followed by an unconditional probe hit on WS1 (0% bc)
    events = [
        (0.1, "ss_disk", 0.5, False, 0),
        (0.2, "ss_disk", 0.5, False, 0),
        (1.0, "wc_strike", 0.0, True, 0),
    ]
    ev_probs, avg_full, avg_steady = v4.compute_event_bleed_uptimes(
        all_events=events,
        cycle_records=[{"p_blood": 0.0, "p_sand": 0.5}],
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
    # Second ss_disk is conditioned on sand_0=1 -> first ss_disk definitely fired & bled!
    assert math.isclose(ev_probs[1], 1.0, rel_tol=1e-12)
    # Unconditional probe hit sees P(sand_0=1) = 0.50 (NOT 1 - 0.5*0.5 = 0.75!)
    assert math.isclose(ev_probs[2], 0.5, rel_tol=1e-12)
    assert math.isclose(avg_steady, 0.5, rel_tol=1e-12)
    assert math.isclose(avg_full, 0.475, rel_tol=1e-12)


def test_pr7_r2_tail_merged_mass_max_step_naming_and_soft_target_docs():
    meta = v4.MAA_CONDITIONAL_ASSUMPTIONS["tireless_impale_joint_state"]
    assert meta["production_max_states"] == 160
    assert meta["max_states_is_soft_target"] is True
    assert "tail_merged_mass_max_step" in str(meta["formula"])
    tr = v4.JointTirelessImpaleTracker(p_mit_imp=1.0, p_tireless_keep=0.25, max_states=160)
    assert hasattr(tr, "tail_merged_mass_max_step")
    assert tr.tail_merged_mass == tr.tail_merged_mass_max_step


# ---------------------------------------------------------------------------
# 2. All 9 Jewel Families in simulate_v3_build_tier + Legality & Penalties
# ---------------------------------------------------------------------------


def test_limit_1_preserved_even_when_enforce_price_cap_false(maa_ctx):
    """CRITICAL: enforce_price_cap=False must NEVER suppress Limit: 1 unique jewel violations."""
    s0, s1 = _tier_sockets(maa_ctx, "late")[:2]
    dup_prisms = (
        je.PrismOfBeliefJewel("Worldcutter", 1, s0),
        je.PrismOfBeliefJewel("Worldcutter", 1, s1),
    )
    with pytest.raises(ValueError, match=r"Limit: 1"):
        _sim_late(maa_ctx, dup_prisms, enforce_price_cap=False)

    # Confirm exact marker helper never flags Limit: 1 errors as price-cap errors
    assert not v4._is_jewel_price_cap_error("Duplicate unique family 'prism_of_belief' exceeds Limit: 1")
    assert v4._is_jewel_price_cap_error(
        "Jewel prism_of_belief at socket 15484 costs 68.00 Div which exceeds early single-jewel cap (2.00 Div)"
    )
    assert v4._is_jewel_price_cap_error("Total jewel loadout cost 90.00 Div exceeds mid total cap (25.00 Div)")


def test_from_nothing_disconnected_allocation_budget_and_rejection(maa_ctx):
    """From Nothing unlocks disconnected nodes in Small (840.0) radius, pays 1 pt each, and rejects nodes outside."""
    geom: je.PassiveTreeGeometry = maa_ctx["geom"]
    t = maa_ctx["tiers"]["late"]
    d = t["data"]
    bp = t["bp"]
    tg = v4.TreeGraph(bp.class_name, ascendancy_id=bp.asc_id, asc_nodes=bp.asc_nodes, roots=["50986"])
    s0, s1 = _tier_sockets(maa_ctx, "late")[:2]
    protected = (
        {s0, s1, "39085"}
        | set(d["weapon_set_2_nodes"])
        | {nb for u in d["weapon_set_1_nodes"] for nb in tg.adj.get(u, ()) if nb in set(d["alloc_nodes"])}
    )
    trimmed = opt._trim_leaves_for_disconnected(d["alloc_nodes"], 1, "50986", tg, protected)
    assert trimmed is not None and len(trimmed) == len(d["alloc_nodes"]) - 1

    # Ancestral Bond is an affordable off-meta keystone with unallocated notable 60619 in Small (840.0) radius
    ks = "Ancestral Bond"
    fn_cand = next(
        n
        for n in sorted(geom.from_nothing_allocatable(ks), key=int)
        if n not in set(trimmed) and geom.nodes[n].get("isNotable")
    )
    jewels = (je.FromNothingJewel(ks, s0), _rare_ruby(s1))
    res = _sim_late(maa_ctx, jewels, alloc_nodes=trimmed, disconnected_nodes={fn_cand})
    assert res["points_spent"] == len(trimmed) + 1
    assert fn_cand in res["disconnected_nodes"]
    assert [j["family"] for j in res["jewel_summary"]["jewels"]] == ["from_nothing", "standard_rare"]

    # Over-budget (alloc_nodes + enough disconnected nodes to exceed Late Lv95 119-pt budget) must fail cleanly
    fn_many = [n for n in sorted(geom.from_nothing_allocatable(ks), key=int) if n not in set(d["alloc_nodes"])][
        : max(1, 120 - len(d["alloc_nodes"]))
    ]
    assert len(d["alloc_nodes"]) + len(fn_many) > 119
    with pytest.raises(ValueError, match=r"budget"):
        _sim_late(maa_ctx, jewels, alloc_nodes=d["alloc_nodes"], disconnected_nodes=set(fn_many))

    # Node outside radius must be rejected cleanly
    outside_nid = next(
        n
        for n in sorted(geom.nodes, key=int)
        if n not in set(trimmed)
        and n not in geom.from_nothing_allocatable(ks)
        and geom.nodes[n].get("isNotable")
        and not geom.nodes[n].get("ascendancyName")
    )
    with pytest.raises(ValueError, match=r"[Dd]isconnected"):
        _sim_late(maa_ctx, jewels, alloc_nodes=trimmed, disconnected_nodes={outside_nid})


def test_controlled_metamorphosis_annular_ring_and_ele_res_penalty_enforced(maa_ctx):
    """Controlled Metamorphosis unlocks annular ring passives AND enforces -Ele Res against 75/75/75 cap."""
    geom: je.PassiveTreeGeometry = maa_ctx["geom"]
    t = maa_ctx["tiers"]["late"]
    d = t["data"]
    bp = t["bp"]
    tg = v4.TreeGraph(bp.class_name, ascendancy_id=bp.asc_id, asc_nodes=bp.asc_nodes, roots=["50986"])
    s0, s1 = _tier_sockets(maa_ctx, "late")[:2]
    protected = (
        {s0, s1, "39085"}
        | set(d["weapon_set_2_nodes"])
        | {nb for u in d["weapon_set_1_nodes"] for nb in tg.adj.get(u, ()) if nb in set(d["alloc_nodes"])}
    )
    trimmed = opt._trim_leaves_for_disconnected(d["alloc_nodes"], 1, "50986", tg, protected)
    assert trimmed is not None

    late_socks = _tier_sockets(maa_ctx, "late")
    s_cm, ring_cand = next(
        (sock, n)
        for sock in late_socks
        for n in sorted(geom.controlled_metamorphosis_allocatable(sock, "very_small"), key=int)
        if n not in set(trimmed) and geom.nodes[n].get("isNotable")
    )
    other_socks = [s for s in late_socks if s != s_cm]
    # Check raw Ele Res margin cleanly: -min_margin passes, -(min_margin + 10) MUST fail hard Ele Res gate!
    base_res_ok = _sim_late(maa_ctx, tuple(_rare_ruby(s) for s in late_socks), alloc_nodes=trimmed)
    raw_ele_margin = min(base_res_ok["defenses"]["raw_res"][k] - 75.0 for k in ("fire", "cold", "light"))
    ok_pen = -float(max(10.0, min(20.0, int(raw_ele_margin)))) if raw_ele_margin >= 10.0 else None
    if ok_pen is not None:
        cm_ok = (je.ControlledMetamorphosisJewel("very_small", s_cm, all_ele_res_penalty=ok_pen),) + tuple(
            _rare_ruby(s) for s in other_socks
        )
        res_ok = _sim_late(maa_ctx, cm_ok, alloc_nodes=trimmed, disconnected_nodes={ring_cand})
        assert ring_cand in res_ok["disconnected_nodes"]
        assert res_ok["defenses"]["res"].startswith("75/75/75/")

    # -20% (or -25% if overcapped) drops Fire/Cold/Light below 75% -> MUST fail hard Ele Res gate!
    bad_pen = -20.0 if raw_ele_margin < 20.0 else -float(int(raw_ele_margin) + 5)
    cm_bad = (je.ControlledMetamorphosisJewel("very_small", s_cm, all_ele_res_penalty=bad_pen),) + tuple(
        _rare_ruby(s) for s in other_socks
    )
    with pytest.raises(AssertionError, match=r"Uncapped Res"):
        _sim_late(maa_ctx, cm_bad, alloc_nodes=trimmed, disconnected_nodes={ring_cand})


def test_time_lost_small_medium_grand_travel_attributes_and_impale_magnitude(maa_ctx):
    """Time-Lost models Small/Greater/Grand(-25%), of Potency/Supremacy, Shanking Impale Magnitude, & travel attrs."""
    # Use a Late socket (or Mid socket) with >=2 allocated genuine small passives & travel attributes in radius!
    t_mid = maa_ctx["tiers"]["late"]
    d_mid = t_mid["data"]
    mid_socks = _tier_sockets(maa_ctx, "late")
    ms0 = mid_socks[0]
    ms_rest = mid_socks[1:]

    def _sim_mid(jewels, *, enforce_price_cap: bool = True) -> dict:
        return v4.simulate_v3_build_tier(
            t_mid["bp"],
            "late",
            fixed_alloc_nodes=d_mid["alloc_nodes"],
            ws2_nodes_override=d_mid["weapon_set_2_nodes"],
            ws1_nodes_override=d_mid["weapon_set_1_nodes"],
            items_override=t_mid["items"],
            jewel_loadout=jewels,
            enforce_price_cap=enforce_price_cap,
        )

    tl_small = je.TimeLostJewel(
        base_type="Emerald",
        radius_tier="small",
        small_effect_pct=20.0,
        small_grants=(je.TimeLostGrant("impale_magnitude_pct", 3.0, "prefix", "small", "Shanking", "ImpaleEffect"),),
        notable_grants=(
            je.TimeLostGrant("attack_speed", 2.0, "suffix", "notable", "of Alacrity", "IncreasedAttackSpeed"),
        ),
        socket_nid=ms0,
    )
    tl_med = je.TimeLostJewel(
        base_type="Emerald",
        radius_tier="medium",
        small_effect_pct=20.0,
        small_grants=(je.TimeLostGrant("impale_magnitude_pct", 3.0, "prefix", "small", "Shanking", "ImpaleEffect"),),
        notable_grants=(
            je.TimeLostGrant("attack_speed", 2.0, "suffix", "notable", "of Alacrity", "IncreasedAttackSpeed"),
        ),
        socket_nid=ms0,
    )
    tl_grand = je.TimeLostJewel(
        base_type="Ruby",
        radius_tier="large",
        small_effect_pct=16.0,  # net small effect = 16 - 25 = -9% (1 prefix: Grand + 1 suffix: of Potency = 2 explicit!)
        notable_grants=(
            je.TimeLostGrant("inc_crit_dmg", 8.0, "suffix", "notable", "of Potency", "CriticalStrikeMultiplier"),
        ),
        desecrated_mod=je.TimeLostGrant(
            "inc_armour",
            3.0,
            "prefix",
            "notable",
            "Lightless",
            "AbyssRadiusJewelMod",
            description_match="(2—3)% increased Global Armour, Evasion and Energy Shield",
        ),
        socket_nid=ms0,
    )
    res_base = _sim_mid((_rare_ruby(ms0), *(_rare_ruby(s) for s in ms_rest)))
    res_sm = _sim_mid((tl_small, *(_rare_ruby(s) for s in ms_rest)), enforce_price_cap=False)
    res_med = _sim_mid((tl_med, *(_rare_ruby(s) for s in ms_rest)), enforce_price_cap=False)
    res_gr = _sim_mid((tl_grand, *(_rare_ruby(s) for s in ms_rest)), enforce_price_cap=False)

    assert len(res_sm["jewel_summary"]["time_lost_evals"]) == 1
    ev_sm = res_sm["jewel_summary"]["time_lost_evals"][0]
    assert ev_sm["net_small_effect_pct"] == pytest.approx(20.0)
    assert ev_sm["total_stat_deltas"]["impale_magnitude_pct"] > 0.0

    # Selectable Attribute travel nodes inside Medium & Large radii are NOT Small Passive Skills
    # (Keywords.txt:2708-2711, CalcSetup.lua:225-231, 394): they must NOT receive Str/Dex/Int scaling deltas,
    # while genuine small passives in radius DO scale positively at +20% and negatively at Grand -9%!
    ev_med = res_med["jewel_summary"]["time_lost_evals"][0]
    assert ev_med["net_small_effect_pct"] == pytest.approx(20.0)
    assert ev_med["small_count"] >= 2
    assert all(k not in ev_med["total_stat_deltas"] for k in ("str", "dex", "int"))
    assert ev_med["total_stat_deltas"]["impale_magnitude_pct"] >= ev_sm["total_stat_deltas"]["impale_magnitude_pct"]
    assert res_med["attributes"] == res_base["attributes"]

    ev_gr = res_gr["jewel_summary"]["time_lost_evals"][0]
    assert ev_gr["net_small_effect_pct"] == pytest.approx(-9.0)
    assert ev_gr["net_notable_effect_pct"] == pytest.approx(0.0)
    assert ev_gr["small_count"] >= 2
    assert all(k not in ev_gr["total_stat_deltas"] for k in ("str", "dex", "int"))
    assert any(v < 0.0 for v in ev_gr["total_stat_deltas"].values())
    assert res_gr["attributes"] == res_base["attributes"]


def test_prism_of_belief_tier_gating_and_unsupported_skill_rejection(maa_ctx):
    """Prism +3 Worldcutter is blocked in Early & Mid by price cap, legal in Late/Chase; invalid skills rejected."""
    # Blocked in Early & Mid
    for tier in ("early", "mid"):
        t = maa_ctx["tiers"][tier]
        d = t["data"]
        ts = _tier_sockets(maa_ctx, tier)
        ts0, ts_rest = ts[0], ts[1:]
        with pytest.raises(ValueError, match=r"single-jewel cap"):
            v4.simulate_v3_build_tier(
                t["bp"],
                tier,
                fixed_alloc_nodes=d["alloc_nodes"],
                ws2_nodes_override=d["weapon_set_2_nodes"],
                ws1_nodes_override=d["weapon_set_1_nodes"],
                items_override=t["items"],
                jewel_loadout=(je.PrismOfBeliefJewel("Worldcutter", 3, ts0), *(_rare_ruby(s) for s in ts_rest)),
                enforce_price_cap=True,
            )

    ls0, ls1 = _tier_sockets(maa_ctx, "late")[:2]
    # PoE2 1.0 roll policy: Prism of Belief +3 is Chase-only (<= +2 in Early/Mid/Late)!
    with pytest.raises(ValueError, match=r"Chase-only"):
        _sim_late(maa_ctx, (je.PrismOfBeliefJewel("Worldcutter", 3, ls0), _rare_ruby(ls1)))

    # Legal +2 in Late raises Worldcutter gem level cleanly above +1
    res_p2 = _sim_late(maa_ctx, (je.PrismOfBeliefJewel("Worldcutter", 2, ls0), _rare_ruby(ls1)))
    res_p1 = _sim_late(maa_ctx, (je.PrismOfBeliefJewel("Worldcutter", 1, ls0), _rare_ruby(ls1)))
    assert res_p2["offense"]["exp"]["steady_state_dps"] > res_p1["offense"]["exp"]["steady_state_dps"]

    # Legal +3 in Chase raises Worldcutter gem level cleanly above +1
    t_ch = maa_ctx["tiers"]["chase"]
    d_ch = t_ch["data"]
    cs0, cs1, cs2 = _tier_sockets(maa_ctx, "chase")[:3]
    prism3_ch = je.PrismOfBeliefJewel("Worldcutter", 3, cs1)
    res_ch3 = v4.simulate_v3_build_tier(
        t_ch["bp"],
        "chase",
        fixed_alloc_nodes=d_ch["alloc_nodes"],
        ws2_nodes_override=d_ch["weapon_set_2_nodes"],
        ws1_nodes_override=d_ch["weapon_set_1_nodes"],
        items_override=t_ch["items"],
        jewel_loadout=(_rare_ruby(cs0), prism3_ch, _rare_ruby(cs2)),
        enforce_price_cap=True,
    )
    res_ch1 = v4.simulate_v3_build_tier(
        t_ch["bp"],
        "chase",
        fixed_alloc_nodes=d_ch["alloc_nodes"],
        ws2_nodes_override=d_ch["weapon_set_2_nodes"],
        ws1_nodes_override=d_ch["weapon_set_1_nodes"],
        items_override=t_ch["items"],
        jewel_loadout=(_rare_ruby(cs0), je.PrismOfBeliefJewel("Worldcutter", 1, cs1), _rare_ruby(cs2)),
        enforce_price_cap=True,
    )
    assert res_ch3["offense"]["exp"]["steady_state_dps"] > res_ch1["offense"]["exp"]["steady_state_dps"]

    # Unsupported skill rejected cleanly via ValueError (never KeyError!)
    with pytest.raises(ValueError, match=r"unsupported"):
        _sim_late(maa_ctx, (je.PrismOfBeliefJewel("Spark", 1, ls0), _rare_ruby(ls1)), enforce_price_cap=False)


def test_flesh_crucible_blood_magic_dump_stat_and_unmodeled_keystone_rejection(maa_ctx):
    """Flesh Crucible rewards Blood Magic less_mana arbitrage honestly, applies less_* penalties, rejects unmodeled KS."""
    s0, s1 = _tier_sockets(maa_ctx, "late")[:2]
    fc_mana = je.FleshCrucibleJewel("Iron Reflexes", "less_mana", 15.0, s0)
    fc_dmg = je.FleshCrucibleJewel("Iron Reflexes", "less_damage", 15.0, s0)
    fc_life = je.FleshCrucibleJewel("Iron Reflexes", "less_life", 15.0, s0)

    res_mana = _sim_late(maa_ctx, (fc_mana, _rare_ruby(s1)))
    res_dmg = _sim_late(maa_ctx, (fc_dmg, _rare_ruby(s1)))
    res_life = _sim_late(maa_ctx, (fc_life, _rare_ruby(s1)))

    # Blood Magic MAA pays 0 DPS and 0 Life penalty for less_mana, while less_damage / less_life hurt multiplicatively!
    assert res_mana["offense"]["exp"]["steady_state_dps"] > res_dmg["offense"]["exp"]["steady_state_dps"] * 1.12
    assert res_mana["defenses"]["life"] > res_life["defenses"]["life"] * 1.12
    # Honest dump-stat arbitrage pricing: less_mana is priced higher than less_damage on Blood Magic MAA!
    assert res_mana["jewel_summary"]["per_jewel_prices"][0] > res_dmg["jewel_summary"]["per_jewel_prices"][0]

    # Unmodeled keystones (both Hollow Palm Technique and Unwavering Stance) cleanly rejected!
    for bad_ks in ("Hollow Palm Technique", "Unwavering Stance"):
        fc_unmodeled = je.FleshCrucibleJewel(bad_ks, "less_mana", 15.0, s0)
        with pytest.raises(ValueError, match=r"not modeled"):
            _sim_late(maa_ctx, (fc_unmodeled, _rare_ruby(s1)), enforce_price_cap=False)


def test_megalomaniac_dedup_barbaric_strength_penalty_and_chaos_res_gate(maa_ctx):
    """Megalomaniac deduplicates canonical node IDs, pays Barbaric Strength +10% cost penalty, enforces >=86% Chaos."""
    s0, s1 = _tier_sockets(maa_ctx, "late")[:2]
    # Barbaric Strength (50562) IS allocated in MAA Late's tree -> Megalomaniac MUST deduplicate it (0 double-count)!
    mega_bs = je.MegalomaniacJewel(("50562", "53150"), s0)
    mega_no_bs = je.MegalomaniacJewel(("53150", "52245"), s0)
    res_dedup = _sim_late(maa_ctx, (mega_bs, _rare_ruby(s1)), enforce_jewel_obtainability=False)
    res_no_bs_full = _sim_late(maa_ctx, (mega_no_bs, _rare_ruby(s1)), enforce_jewel_obtainability=False)
    assert math.isclose(
        res_dedup["offense"]["sustain_detail"]["realized_cost_s"],
        res_no_bs_full["offense"]["sustain_detail"]["realized_cost_s"],
        rel_tol=1e-9,
    )

    # When 50562 is NOT on the tree, granting Barbaric Strength via Megalomaniac MUST grant its real +35% Crit Dmg
    # & +15 Str on Blood Magic Late (per CalcOffence.lua:2474-2481, ManaCost does not scale Blood Magic LifeCost),
    # AND apply its real +10% Mana Cost penalty on Mana-paying Early!
    d_late = maa_ctx["tiers"]["late"]["data"]
    alloc_no_bs = [n for n in d_late["alloc_nodes"] if n != "50562"]
    # Provide +15 Str / +10 Int headroom so dropping Barbaric Strength (+15 Str) from a tight Late tree stays legal.
    items_bs_pad = [
        dataclasses.replace(
            it,
            computed_global={
                **it.computed_global,
                "str": it.computed_global.get("str", 0.0) + 15.0,
                "int": it.computed_global.get("int", 0.0) + 10.0,
            },
        )
        if it.slot == "Ring1"
        else it
        for it in maa_ctx["tiers"]["late"]["items"]
    ]
    res_bs_granted = _sim_late(
        maa_ctx,
        (mega_bs, _rare_ruby(s1)),
        alloc_nodes=alloc_no_bs,
        items_override=items_bs_pad,
        enforce_jewel_obtainability=False,
    )
    res_bs_absent = _sim_late(
        maa_ctx,
        (mega_no_bs, _rare_ruby(s1)),
        alloc_nodes=alloc_no_bs,
        items_override=items_bs_pad,
        enforce_jewel_obtainability=False,
    )
    assert res_bs_granted["offense"]["cdb_pct"] > res_bs_absent["offense"]["cdb_pct"] + 25.0
    assert res_bs_granted["defenses"]["life"] > res_bs_absent["defenses"]["life"]
    # On Mana-paying Early (strip passive BM 51749 if present), Barbaric Strength strictly raises realized_cost_s!
    d_early = maa_ctx["tiers"]["early"]["data"]
    s0_e = _tier_sockets(maa_ctx, "early")[0]
    alloc_e_no_bs = [n for n in d_early["alloc_nodes"] if n not in ("50562", "51749")]
    ws2_e = [n for n in d_early["weapon_set_2_nodes"] if n in set(alloc_e_no_bs)]
    bp_e = dataclasses.replace(
        maa_ctx["tiers"]["early"]["bp"], armor_mode="armour_mana", spirit_preset="hob_wb_clarity1"
    )
    items_e_mana = items_v4.build_maa_architecture_items(
        "early",
        items_v4.MaaGearSpec(
            helm_mode="rare_crit",
            body_mode="cloak_of_flame",
            amulet_mode="hinekora",
            belt_mode="rare_heavy",
            sword_base="Greatsword",
            sword_suffixes="infamy_ruin",
            weapon_runes="iron_iron",
            sustain_mode="mana",
        ),
    )
    r_e_bs = v4.simulate_v3_build_tier(
        bp_e,
        "early",
        fixed_alloc_nodes=alloc_e_no_bs,
        ws2_nodes_override=ws2_e,
        ws1_nodes_override=d_early["weapon_set_1_nodes"],
        items_override=items_e_mana,
        jewel_loadout=(je.MegalomaniacJewel(("50562", "53150"), s0_e),),
        enforce_price_cap=False,
        enforce_jewel_obtainability=False,
    )
    r_e_nobs = v4.simulate_v3_build_tier(
        bp_e,
        "early",
        fixed_alloc_nodes=alloc_e_no_bs,
        ws2_nodes_override=ws2_e,
        ws1_nodes_override=d_early["weapon_set_1_nodes"],
        items_override=items_e_mana,
        jewel_loadout=(je.MegalomaniacJewel(("53150", "52245"), s0_e),),
        enforce_price_cap=False,
        enforce_jewel_obtainability=False,
    )
    assert (
        r_e_bs["offense"]["sustain_detail"]["realized_cost_s"]
        > r_e_nobs["offense"]["sustain_detail"]["realized_cost_s"]
    )

    # Deduplication against amulet_anoint ("53150" Honed Blade) must not double-grant Honed Blade!
    res_dup_anoint = _sim_late(
        maa_ctx, (mega_bs, _rare_ruby(s1)), amulet_anoint="53150", enforce_jewel_obtainability=False
    )
    res_other_anoint = _sim_late(
        maa_ctx, (mega_bs, _rare_ruby(s1)), amulet_anoint="6544", enforce_jewel_obtainability=False
    )
    assert (
        res_dup_anoint["offense"]["exp"]["steady_state_dps"]
        < res_other_anoint["offense"]["exp"]["steady_state_dps"] * 1.05
    )

    # Construct an 88%-Chaos-Res Chase item set (reduce Ring1 Chaos Res by 7% when Chase overcaps >=93%)
    # so Spaghettification (-7% Chaos Res -> 81% < 86%) MUST fail Blood Price Chaos gate!
    t_chase = maa_ctx["tiers"]["chase"]
    d_c = t_chase["data"]
    cs0, cs1, cs2 = _tier_sockets(maa_ctx, "chase")[:3]
    items_c_low_chaos = []
    stripped_chaos = False
    for it in t_chase["items"]:
        if not stripped_chaos and it.slot == "Ring1":
            cg = dict(it.computed_global)
            cg["chaos_res"] = float(cg.get("chaos_res", 0.0)) - 7.0
            items_c_low_chaos.append(dataclasses.replace(it, computed_global=cg))
            stripped_chaos = True
        else:
            items_c_low_chaos.append(it)
    mega_spag = je.MegalomaniacJewel(("Spaghettification", "53150"), cs0)
    with pytest.raises(AssertionError, match=r"(Chaos Res|Uncapped Res)"):
        v4.simulate_v3_build_tier(
            t_chase["bp"],
            "chase",
            fixed_alloc_nodes=d_c["alloc_nodes"],
            ws2_nodes_override=d_c["weapon_set_2_nodes"],
            ws1_nodes_override=d_c["weapon_set_1_nodes"],
            items_override=items_c_low_chaos,
            jewel_loadout=(mega_spag, _rare_ruby(cs1), _rare_ruby(cs2)),
            enforce_price_cap=False,
            enforce_jewel_obtainability=False,
        )


def test_against_the_darkness_radius_chaos_res_spirit_and_pct_str(maa_ctx, maa_late_rare_base):
    """Against the Darkness scales by Small/Notable counts in 840.0 radius, adds Spirit & %Str, mitigates Extra Chaos."""
    s0, s1 = _tier_sockets(maa_ctx, "late")[:2]
    atd = je.AgainstTheDarknessJewel(
        mods=(
            je.AgainstTheDarknessModRoll("notable_extra_chaos", 4.0),
            je.AgainstTheDarknessModRoll("notable_spirit", 8.0),
        ),
        socket_nid=s0,
    )
    atd_str = je.AgainstTheDarknessJewel(
        mods=(
            je.AgainstTheDarknessModRoll("notable_pct_str", 3.0),
            je.AgainstTheDarknessModRoll("small_flat_life", 8.0),
        ),
        socket_nid=s0,
    )
    res_base = maa_late_rare_base
    res_atd = _sim_late(maa_ctx, (atd, _rare_ruby(s1)), enforce_price_cap=False)
    res_str = _sim_late(maa_ctx, (atd_str, _rare_ruby(s1)), enforce_price_cap=False)

    assert res_atd["spirit"]["total"] > res_base["spirit"]["total"]
    assert res_str["attributes"]["str"] > res_base["attributes"]["str"]
    assert res_str["defenses"]["life"] > res_base["defenses"]["life"]


def test_heart_of_the_well_presence_isolation_and_instant_leech(maa_ctx):
    """Heart of the Well isolates attack_speed_presence to bosses (0% clear boost) and models instant_leech cleanly."""
    s0, s1 = _tier_sockets(maa_ctx, "late")[:2]
    hotw_pres = je.HeartOfTheWellJewel(
        socket_nid=s0,
        prefixes=(
            je.HeartOfTheWellModRoll("attack_speed_presence", 8.0),
            je.HeartOfTheWellModRoll("instant_leech", 15.0),
        ),
        suffixes=(
            je.HeartOfTheWellModRoll("crit_damage_bonus", 12.0),
            je.HeartOfTheWellModRoll("rage_on_melee_hit", 1.0),
        ),
    )
    hotw_nopres = je.HeartOfTheWellJewel(
        socket_nid=s0,
        prefixes=(
            je.HeartOfTheWellModRoll("armour_body_armour", 50.0),
            je.HeartOfTheWellModRoll("instant_leech", 15.0),
        ),
        suffixes=(
            je.HeartOfTheWellModRoll("crit_damage_bonus", 12.0),
            je.HeartOfTheWellModRoll("rage_on_melee_hit", 1.0),
        ),
    )
    res_pres = _sim_late(maa_ctx, (hotw_pres, _rare_ruby(s1)), enforce_price_cap=False)
    res_nopres = _sim_late(maa_ctx, (hotw_nopres, _rare_ruby(s1)), enforce_price_cap=False)

    # Presence Attack Speed boosts Boss DPS while leaving generic map Clear DPS strictly identical!
    assert res_pres["offense"]["exp"]["steady_state_dps"] > res_nopres["offense"]["exp"]["steady_state_dps"]
    assert math.isclose(res_pres["offense"]["clear_dps"], res_nopres["offense"]["clear_dps"], rel_tol=1e-9)
    assert res_pres["offense"]["sustain_detail"]["sustain_ok"] is True


def test_standard_rare_jewel_poe2db_validation_and_9_family_serialization_roundtrip():
    """StandardRareJewel validates exact PoE2DB ranges/bases, and all 9 families serialize/deserialize losslessly."""
    # Out-of-range roll on Ruby (max inc_crit_dmg is 18%, not 30%) -> rejected!
    bad_roll = je.StandardRareJewel(
        base_type="Ruby",
        mods=(je.RareJewelMod("inc_crit_dmg", 30.0, "suffix", 1.0),),
        socket_nid="15484",
    )
    assert v4.validate_standard_rare_jewel_poe2db(bad_roll)

    # Emerald-only stat (`inc_as`) on Ruby base -> rejected!
    wrong_base = je.StandardRareJewel(
        base_type="Ruby",
        mods=(je.RareJewelMod("inc_as", 3.0, "suffix", 0.5),),
        socket_nid="15484",
    )
    assert v4.validate_standard_rare_jewel_poe2db(wrong_base)

    # Under-reported roll_quality on a max-roll 4-mod Ruby (trying to masquerade as cheap Mid roll) -> rejected!
    under_reported = je.StandardRareJewel(
        base_type="Ruby",
        mods=(
            je.RareJewelMod("max_rage", 2.0, "prefix", 0.5),
            je.RareJewelMod("inc_sword", 12.0, "prefix", 0.5),
            je.RareJewelMod("inc_crit_dmg", 18.0, "suffix", 0.5),
            je.RareJewelMod("warcry_cdr", 12.0, "suffix", 0.5),
        ),
        socket_nid="15484",
    )
    errs_ur = v4.validate_standard_rare_jewel_poe2db(under_reported)
    assert errs_ur and any("declares roll_quality" in e for e in errs_ur)

    # All 9 jewel families lossless round-trip (including corrupt implicit & Time-Lost desecrated mod)
    samples: tuple[je.Jewel, ...] = (
        je.FromNothingJewel("Ancestral Bond", "15484", corrupt_implicit=je.CorruptImplicit("strength", 8.0)),
        je.ControlledMetamorphosisJewel("very_small", "15484", all_ele_res_penalty=-10.0),
        je.TimeLostJewel(
            base_type="Emerald",
            radius_tier="large",
            small_effect_pct=18.0,
            small_grants=(
                je.TimeLostGrant("impale_magnitude_pct", 3.0, "prefix", "small", "Shanking", "ImpaleEffect"),
            ),
            notable_grants=(
                je.TimeLostGrant("attack_speed", 2.0, "suffix", "notable", "of Alacrity", "IncreasedAttackSpeed"),
            ),
            desecrated_mod=je.TimeLostGrant(
                "mana_cost_efficiency",
                3.0,
                "suffix",
                "notable",
                "of the Lightless",
                "AbyssRadiusJewelMod",
                description_match="(2—3)% increased Mana Cost Efficiency",
            ),
            socket_nid="15484",
        ),
        je.PrismOfBeliefJewel("Worldcutter", 3, "15484"),
        je.FleshCrucibleJewel("Iron Reflexes", "less_mana", 15.0, "15484"),
        je.MegalomaniacJewel(("50562", "53150", "52245"), "15484"),
        je.AgainstTheDarknessJewel(
            mods=(
                je.AgainstTheDarknessModRoll("notable_extra_chaos", 4.0),
                je.AgainstTheDarknessModRoll("notable_spirit", 8.0),
            ),
            socket_nid="15484",
        ),
        je.HeartOfTheWellJewel(
            socket_nid="15484",
            prefixes=(je.HeartOfTheWellModRoll("extra_fire", 14.0), je.HeartOfTheWellModRoll("instant_leech", 12.0)),
            suffixes=(
                je.HeartOfTheWellModRoll("crit_damage_bonus", 12.0),
                je.HeartOfTheWellModRoll("rage_on_melee_hit", 1.0),
            ),
        ),
        _rare_ruby("15484", high_tier=True),
    )
    for jw in samples:
        payload = v4.serialize_jewel(jw)
        restored = v4.deserialize_jewel(payload)
        assert restored == jw


# ---------------------------------------------------------------------------
# 3. Optimizer Integration Across Tiers + Monotonicity + Hard-Gate Failure
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tier", "prev_tier"),
    [("early", None), ("mid", "early"), ("late", "mid"), ("chase", None)],
)
def test_optimize_maa_jewels_tier_monotonicity_and_gates(maa_ctx, tier: str, prev_tier: str | None):
    """optimize_maa_jewels respects tier budgets, hard gates, and preserves monotonic prior_stage_nodes."""
    t = maa_ctx["tiers"][tier]
    d = t["data"]
    prior = (
        (set(maa_ctx["tiers"][prev_tier]["data"]["alloc_nodes"]) & set(d["alloc_nodes"]))
        if prev_tier is not None
        else None
    )
    res = opt.optimize_maa_jewels(
        tier,
        t["bp"],
        d["alloc_nodes"],
        items_override=t["items"],
        ws2_nodes=d["weapon_set_2_nodes"],
        ws1_nodes=d["weapon_set_1_nodes"],
        prior_stage_nodes=prior,
        allow_disconnected=True,
        max_evals=10 if tier == "mid" else 5,
    )
    budget = je.TIER_JEWEL_BUDGETS[tier]
    assert res.total_price_div <= budget.max_total_div + 1e-9
    assert all(p <= budget.max_single_div + 1e-9 for p in res.per_jewel_prices)
    assert res.sim_result["offense"]["sustain_detail"]["sustain_ok"] is True
    assert res.sim_result["spirit"]["used"] <= res.sim_result["spirit"]["total"]
    if prior is not None:
        assert prior.issubset(set(res.trimmed_alloc_nodes))


def test_optimize_maa_jewels_hard_gate_rejection(maa_ctx):
    """Hard-gate failure: impossibly low resistances MUST raise RuntimeError, NEVER bypass hard gates."""
    t_early = maa_ctx["tiers"]["early"]
    d_e = t_early["data"]
    stripped_items = [
        dataclasses.replace(
            it,
            computed_global={
                k: v for k, v in it.computed_global.items() if k not in ("fire_res", "cold_res", "light_res")
            },
        )
        for it in t_early["items"]
    ]
    with pytest.raises(RuntimeError, match=r"No legal MAA jewel loadout"):
        opt.optimize_maa_jewels(
            "early",
            t_early["bp"],
            d_e["alloc_nodes"],
            items_override=stripped_items,
            ws2_nodes=d_e["weapon_set_2_nodes"],
            ws1_nodes=d_e["weapon_set_1_nodes"],
            max_evals=4,
        )


# ---------------------------------------------------------------------------
# 4. Real End-to-End Builder Export Test (9 Jewel Families, zh-TW, PoB2 XML)
# ---------------------------------------------------------------------------


def test_end_to_end_builder_export_with_custom_jewels_and_disconnected_nodes(maa_ctx):
    """
    Real end-to-end builder export with custom multi-family winning jewels (From Nothing + disconnected notable,
    Time-Lost Medium/Large with travel attributes, Megalomaniac, Controlled Metamorphosis, Prism, Flesh Crucible,
    Against the Darkness, Heart of the Well, Standard Rare): verifies zero attr mismatch, Draft 2020-12 schema,
    zero zh-TW English leakage, PoB2 <Sockets> XML, and exact Time-Lost radius text (never annular ring text!).
    """
    geom: je.PassiveTreeGeometry = maa_ctx["geom"]
    t_late = maa_ctx["tiers"]["late"]
    d_l = t_late["data"]
    bp_l = t_late["bp"]
    tg = v4.TreeGraph(bp_l.class_name, ascendancy_id=bp_l.asc_id, asc_nodes=bp_l.asc_nodes, roots=["50986"])
    s0, s1 = _tier_sockets(maa_ctx, "late")[:2]
    protected = (
        {s0, s1, "39085"}
        | set(d_l["weapon_set_2_nodes"])
        | {nb for u in d_l["weapon_set_1_nodes"] for nb in tg.adj.get(u, ()) if nb in set(d_l["alloc_nodes"])}
    )
    trimmed = opt._trim_leaves_for_disconnected(d_l["alloc_nodes"], 1, "50986", tg, protected)
    assert trimmed is not None

    fn_nid = next(
        n
        for n in sorted(geom.from_nothing_allocatable("Ancestral Bond"), key=int)
        if n not in set(trimmed) and geom.nodes[n].get("isNotable")
    )

    # Test Case A: Time-Lost Emerald (Greater Medium radius, <= 20% Late roll cap) + From Nothing (with disconnected passive!)
    jw_tl = je.TimeLostJewel(
        base_type="Emerald",
        radius_tier="medium",
        small_effect_pct=0.0,
        notable_effect_pct=20.0,
        small_grants=(je.TimeLostGrant("impale_magnitude_pct", 3.0, "prefix", "small", "Shanking", "ImpaleEffect"),),
        notable_grants=(
            je.TimeLostGrant("attack_speed", 2.0, "suffix", "notable", "of Alacrity", "IncreasedAttackSpeed"),
        ),
        socket_nid=s0,
    )
    jw_fn = je.FromNothingJewel("Ancestral Bond", s1)
    # Provide +10 Str headroom on Ring1 since trimming 1 shared leaf from a tight Late tree can shave a travel/Str node.
    items_a = [
        dataclasses.replace(
            it, computed_global={**it.computed_global, "str": it.computed_global.get("str", 0.0) + 10.0}
        )
        if it.slot == "Ring1"
        else it
        for it in t_late["items"]
    ]
    sim_a = _sim_late(maa_ctx, (jw_tl, jw_fn), alloc_nodes=trimmed, items_override=items_a, disconnected_nodes={fn_nid})

    doc_a, xml_a = maa_builder.export_endgame_stage_with_jewels(
        9,
        sim_a,
        items_a,
        jewel_loadout=(jw_tl, jw_fn),
        disconnected_nodes=[fn_nid],
    )
    # 1. Draft 2020-12 schema already validated inside export; verify again explicitly
    exp3.validate_schema(doc_a, "test_late_custom_jewels")

    # 2. Disconnected passive node is present in BOTH .build passives and PoB2 <Spec nodes="...">
    fn_pid = exp3.HASH_TO_ID[fn_nid]
    assert any(p["id"] == fn_pid for p in doc_a["passives"])
    root_a = ET.fromstring(xml_a)
    spec_a = root_a.find(".//Tree/Spec")
    assert spec_a is not None
    assert fn_nid in set(spec_a.attrib["nodes"].split(","))

    # 3. PoB2 <Sockets> maps exact socket_nid -> itemId
    sock_map = {el.attrib["nodeId"]: el.attrib["itemId"] for el in spec_a.findall("./Sockets/Socket")}
    assert set(sock_map.keys()) == {s0, s1}
    items_by_id = {el.attrib["id"]: (el.text or "") for el in root_a.findall(".//Items/Item")}
    tl_item_txt = items_by_id[sock_map[s0]]
    assert "Upgrades Radius to Medium" in tl_item_txt
    assert "Only affects Passives in" not in tl_item_txt
    fn_item_txt = items_by_id[sock_map[s1]]
    assert "From Nothing" in fn_item_txt
    assert "Ancestral Bond" in fn_item_txt

    # 4. Also verify ALL remaining 7 jewel families translate & export cleanly with ZERO zh-TW English leakage!
    all_other_jewels: list[je.Jewel] = [
        je.ControlledMetamorphosisJewel("very_small", "15484", all_ele_res_penalty=-10.0),
        je.TimeLostJewel(
            base_type="Ruby",
            radius_tier="large",
            small_effect_pct=18.0,
            small_grants=(je.TimeLostGrant("inc_melee", 2.0, "prefix", "small", "Clashing", "MeleeDamage"),),
            notable_grants=(
                je.TimeLostGrant("inc_crit_dmg", 8.0, "suffix", "notable", "of Potency", "CriticalStrikeMultiplier"),
            ),
            socket_nid="15484",
        ),
        je.PrismOfBeliefJewel("Worldcutter", 3, "15484"),
        je.FleshCrucibleJewel("Iron Reflexes", "less_mana", 15.0, "15484"),
        je.MegalomaniacJewel(("50562", "53150", "52245"), "15484"),
        je.AgainstTheDarknessJewel(
            mods=(
                je.AgainstTheDarknessModRoll("notable_extra_chaos", 4.0),
                je.AgainstTheDarknessModRoll("notable_pct_str", 3.0),
            ),
            socket_nid="15484",
        ),
        je.HeartOfTheWellJewel(
            socket_nid="15484",
            prefixes=(
                je.HeartOfTheWellModRoll("attack_speed_presence", 8.0),
                je.HeartOfTheWellModRoll("instant_leech", 12.0),
            ),
            suffixes=(
                je.HeartOfTheWellModRoll("crit_damage_bonus", 12.0),
                je.HeartOfTheWellModRoll("rage_on_melee_hit", 1.0),
            ),
        ),
        _rare_ruby("15484", high_tier=True),
    ]
    for jw in all_other_jewels:
        j_sum = v4.jewel_to_item_summary(jw, 1, geom)
        pob_txt = exp3.item_summary_to_pob_text(j_sum)
        if isinstance(jw, je.TimeLostJewel):
            assert "Upgrades Radius to Large" in pob_txt
            assert "Only affects Passives in" not in pob_txt
        zh_name = maa_builder._jewel_display_name_zh(j_sum)
        zh_base = maa_builder.ZH_BASE_MAP[j_sum["base"]]
        zh_lines = [maa_builder.translate_mod_zh(ln) for ln in j_sum["lines"]]
        full_zh = f"{zh_name}（{zh_base}）\n" + "\n".join(zh_lines)
        bad = [w for w in re.findall(r"[A-Za-z]+", full_zh) if w not in ("I", "II", "III")]
        assert not bad, f"English leakage in zh-TW jewel export for {jw.family}: {bad} | {full_zh}"


# ---------------------------------------------------------------------------
# 5. PR #9 Review Regression Tests (Translations, Early Time-Lost, Anoint, Spirit, Grand Scaling, Per-Set Dedup)
# ---------------------------------------------------------------------------


def test_exhaustive_candidate_zh_tw_translations_and_early_time_lost(maa_ctx):
    """Every line of every generated candidate across all 4 tiers translates with 0 crashes, 0 English, 0 placeholders."""
    geom: je.PassiveTreeGeometry = maa_ctx["geom"]
    early_tl_found = 0
    for tier in ("early", "mid", "late", "chase"):
        t = maa_ctx["tiers"][tier]
        d = t["data"]
        bp = t["bp"]
        tg = v4.TreeGraph(bp.class_name, ascendancy_id=bp.asc_id, asc_nodes=bp.asc_nodes, roots=["50986"])
        alloc_set = set(d["alloc_nodes"])
        sockets = [n for n in d["alloc_nodes"] if geom.is_regular_jewel_socket(n)]
        for sid in sockets:
            cands = opt._generate_maa_socket_candidates(
                tier,
                sid,
                alloc_set,
                tg.eff_nodes,
                geom,
                has_blood_magic=(tier != "early"),
                amulet_anoint_nid=(None if tier == "early" else bp.anoint_node),
                raw_ele_margin=14.0,
                raw_chaos_margin=5.0,
                allow_disconnected=True,
                max_disconnected_picks=3,
                max_droppable_leaves=3,
                beam_width=25,
            )
            for c in cands:
                if tier == "early" and c.jewel.family == "time_lost":
                    assert c.price_div <= je.TIER_JEWEL_BUDGETS["early"].max_single_div + 1e-9
                    early_tl_found += 1
                js = v4.jewel_to_item_summary(c.jewel, 1, geom)
                zh_head = f"{maa_builder._jewel_display_name_zh(js)}（{maa_builder.ZH_BASE_MAP[js['base']]}）"
                for ln in js["lines"]:
                    tr = maa_builder.translate_mod_zh(ln)
                    plain = re.sub(r"<[^>]+>", "", f"{zh_head} {tr}")
                    eng = [w for w in re.findall(r"[A-Za-z]+", plain) if w not in ("I", "II", "III")]
                    assert not eng, f"English leakage in {tier} {c.jewel.family}: {eng} | {ln!r} -> {tr!r}"
                    for ph in ("核心天賦節點 #", "指定環狀", "指定核心", "指定技能"):
                        assert ph not in tr, f"Placeholder {ph!r} in {tier} {c.jewel.family}: {ln!r} -> {tr!r}"
    # Review #2: Early Endgame MUST include affordable <= 2 Div Time-Lost candidates!
    assert early_tl_found >= 2

    # Explicitly verify previously missing lines & Medium-Small ring translate cleanly
    assert "傷害性異常狀態" in maa_builder.translate_mod_zh("Damaging Ailments deal damage 4% faster")
    assert "最大生命提高 1%" == maa_builder.translate_mod_zh("1% increased maximum Life")
    assert "中小型" in maa_builder.translate_mod_zh("Only affects Passives in Medium-Small Ring")


def test_authoritative_amulet_anoint_sim_and_export_alignment(maa_ctx):
    """Simulated amulet_anoint propagates identically into gear_summary, PoB2 XML, and zh-TW .build export."""
    t_late = maa_ctx["tiers"]["late"]
    ls0, ls1 = _tier_sockets(maa_ctx, "late")[:2]
    jewels = (_rare_ruby(ls0), _rare_ruby(ls1))
    sim_hb = _sim_late(maa_ctx, jewels, amulet_anoint="Honed Blade")
    assert sim_hb["anoint_name"] == "Honed Blade"
    am_sum = next(it for it in sim_hb["gear_summary"] if it["slot"] == "Amulet1")
    assert am_sum["anoint_name"] == "Honed Blade"

    doc_hb, xml_hb = maa_builder.export_endgame_stage_with_jewels(9, sim_hb, t_late["items"], jewel_loadout=jewels)
    assert "Allocates Honed Blade" in xml_hb
    assert "Allocates Burning Strikes" not in xml_hb
    am_slot = next(s for s in doc_hb["inventory_slots"] if s["inventory_id"] == "Amulet1")
    assert "塗油：精磨利刃" in am_slot["additional_text"]
    assert "灼熱打擊" not in am_slot["additional_text"]

    # Early Starter Amber Pendant has no literal anoint -> jewel-engine mode aligns simulator & export cleanly!
    t_early = maa_ctx["tiers"]["early"]
    d_e = t_early["data"]
    e_socks = _tier_sockets(maa_ctx, "early")
    jewels_e = tuple(_rare_ruby(s) for s in e_socks)
    sim_e = v4.simulate_v3_build_tier(
        t_early["bp"],
        "early",
        fixed_alloc_nodes=d_e["alloc_nodes"],
        ws2_nodes_override=d_e["weapon_set_2_nodes"],
        ws1_nodes_override=d_e["weapon_set_1_nodes"],
        items_override=t_early["items"],
        jewel_loadout=jewels_e,
    )
    assert sim_e["anoint_name"] == ""
    assert sim_e["anoint_node"] is None
    doc_e, xml_e = maa_builder.export_endgame_stage_with_jewels(7, sim_e, t_early["items"], jewel_loadout=jewels_e)
    assert "Allocates " not in xml_e
    am_slot_e = next(s for s in doc_e["inventory_slots"] if s["inventory_id"] == "Amulet1")
    assert "塗油：" not in am_slot_e["additional_text"]


def test_less_spirit_flesh_crucible_spirit_reservation_export_alignment(maa_ctx):
    """Flesh Crucible with -10% less Spirit (90 Spirit -> 87/90 w/o Precision I) simulates & exports cleanly."""
    t_late = maa_ctx["tiers"]["late"]
    d_late = t_late["data"]
    ls0, ls1 = _tier_sockets(maa_ctx, "late")[:2]
    fc_sp = je.FleshCrucibleJewel("Iron Reflexes", "less_spirit", 10.0, ls0)
    jewels = (fc_sp, _rare_ruby(ls1))
    # Use base 100-Spirit Late items (without +26 Spirit Blood Price SV) & HoB-only blueprint to test exact 90 -> 87/90 boundary!
    base_100_items = items_v4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    bp_hob = dataclasses.replace(t_late["bp"], heralds=["Herald of Blood"], spirit_preset=None)
    sim_sp = v4.simulate_v3_build_tier(
        bp_hob,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=base_100_items,
        jewel_loadout=jewels,
        enforce_price_cap=False,
    )
    assert sim_sp["spirit"]["total"] == 90
    assert sim_sp["spirit"]["used"] == 87
    assert sim_sp["spirit"]["use_precision1_on_berserk"] is False

    # Export MUST align Spirit reservation (dropping Precision I from Berserk -> 87/90) without crashing!
    doc_sp, _ = maa_builder.export_endgame_stage_with_jewels(9, sim_sp, base_100_items, jewel_loadout=jewels)
    berserk_id = maa_builder.GEM_META["Berserk"]
    berserk_sk = next(sk for sk in doc_sp["skills"] if sk["id"] == berserk_id)
    assert berserk_sk["support_skills"] == []


def test_monotonic_travel_plan_grand_time_lost_future_scaling(maa_ctx):
    """build_monotonic_travel_plan recalculates future stage Grand Time-Lost (-25%) travel scaling per node ID."""
    d_early = maa_ctx["tiers"]["early"]["data"]
    d_mid = maa_ctx["tiers"]["mid"]["data"]
    ms0 = _tier_sockets(maa_ctx, "mid")[0]
    # Mid socket 15484 Large radius covers travel nodes 17468 & 53405 (shrinks each +5 travel step to +3.75 with Grand -25%!)
    tl_grand = je.TimeLostJewel(
        base_type="Ruby",
        radius_tier="large",
        small_effect_pct=0.0,
        small_grants=(je.TimeLostGrant("inc_melee", 2.0, "prefix", "small", "Clashing", "MeleeDamage"),),
        notable_grants=(
            je.TimeLostGrant("inc_crit_dmg", 8.0, "suffix", "notable", "of Potency", "CriticalStrikeMultiplier"),
        ),
        socket_nid=ms0,
    )
    stage_inputs = [
        (7, d_early["alloc_nodes"], 120, 80, 32, 0.0, 0.0, 0.0),
        # Tight Int req (37 Int) in Stage 8 where Grand Time-Lost shrinks travel nodes inside socket ms0 by -25%!
        (8, d_mid["alloc_nodes"], 120, 80, 37, 0.0, 0.0, 0.0),
    ]
    plan = maa_builder.build_monotonic_travel_plan(
        stage_inputs,
        d_mid["alloc_nodes"],
        stage_jewel_extras={8: ((tl_grand,), None, None)},
    )
    _, s8, d8, i8 = maa_builder.eval_stage_attrs(d_mid["alloc_nodes"], plan, 0.0, 0.0, 0.0, jewel_loadout=(tl_grand,))
    assert s8 >= 120 and d8 >= 80 and i8 >= 37


def test_megalomaniac_per_set_deduplication_ws1_vs_ws2(maa_ctx):
    """Megalomaniac deduplicates Set II vs Set I independently so Set II-exclusive tree notables still grant to Set I."""
    d_late = maa_ctx["tiers"]["late"]["data"]
    ls0, ls1 = _tier_sockets(maa_ctx, "late")[:2]
    # Pick an anointable Set II-exclusive notable inside weapon_set_2_nodes (NOT in Set I!);
    # if current Late WS2 holds only non-anointable starter notables, place an allocated anointable notable into WS2.
    geom: je.PassiveTreeGeometry = maa_ctx["geom"]
    ws2_notables = [
        n for n in d_late["weapon_set_2_nodes"] if v4.RAW_NODES[n].get("isNotable") and n in geom.anointable_notables
    ]
    ws2_set = set(d_late["alloc_nodes"])
    ws1_set = (ws2_set - set(d_late["weapon_set_2_nodes"])) | set(d_late["weapon_set_1_nodes"])
    if ws2_notables:
        ws2_only_nid = ws2_notables[0]
    else:
        alloc_anointable = [n for n in d_late["alloc_nodes"] if n in geom.anointable_notables and n != "53150"]
        assert alloc_anointable
        ws2_only_nid = alloc_anointable[0]
        ws1_set = ws1_set - {ws2_only_nid}
    assert ws2_only_nid in ws2_set and ws2_only_nid not in ws1_set

    mega = je.MegalomaniacJewel((ws2_only_nid, "53150"), ls0)
    ev2 = je.evaluate_megalomaniac(mega, ws2_set, geom)
    ev1 = je.evaluate_megalomaniac(mega, ws1_set, geom)
    # Deduplicated on Set II, newly granted on Set I!
    assert ws2_only_nid not in ev2.newly_granted_nids
    assert ws2_only_nid in ev1.newly_granted_nids
    # Simulate with mega and confirm Set I clear DPS reflects independent evaluation without crashing
    res = _sim_late(maa_ctx, (mega, _rare_ruby(ls1)), enforce_price_cap=False, enforce_jewel_obtainability=False)
    assert res["offense"]["clear_dps"] > 0


# ---------------------------------------------------------------------------
# 6. PR #9 Round-2 Polish Regression Tests (Prior Disconnected Preservation, 1e-6 Roll Quality, main() Anoint, Vitality II)
# ---------------------------------------------------------------------------


def test_prior_disconnected_nodes_preserved_during_pruning_and_unreachable_error(maa_ctx):
    """optimize_maa_jewels preserves required prior_disconnected_nodes through candidate generation & beam pruning."""
    t_early = maa_ctx["tiers"]["early"]
    t_mid = maa_ctx["tiers"]["mid"]
    d_early = t_early["data"]
    d_mid = t_mid["data"]

    # Early Distant Dreamer (52245) unlocked via From Nothing (Embrace the Night) carried monotonically into Mid!
    assert "52245" not in set(d_mid["alloc_nodes"])
    shared_prior = sorted(set(d_early["alloc_nodes"]) & set(d_mid["alloc_nodes"]), key=int)
    # Omit weapon-set split pinning here so Mid's full 22-pt WS2 branch does not block all non-prior leaves
    # when exercising disconnected-node preservation with strict `prior_stage_nodes=shared_prior`.
    res = opt.optimize_maa_jewels(
        "mid",
        t_mid["bp"],
        d_mid["alloc_nodes"],
        items_override=t_mid["items"],
        ws2_nodes=(),
        ws1_nodes=(),
        prior_stage_nodes=shared_prior,
        prior_disconnected_nodes={"52245"},
        beam_width_per_socket=6,
        max_evals=8,
    )
    assert "52245" in res.disconnected_nodes
    assert set(shared_prior).issubset(set(res.trimmed_alloc_nodes))
    assert res.sim_result["offense"]["sustain_detail"]["sustain_ok"]

    # Genuinely unreachable disconnected node MUST raise a clear RuntimeError naming that node ID!
    with pytest.raises(RuntimeError, match="9999999"):
        opt.optimize_maa_jewels(
            "mid",
            t_mid["bp"],
            d_mid["alloc_nodes"],
            items_override=t_mid["items"],
            ws2_nodes=(),
            ws1_nodes=(),
            prior_stage_nodes=shared_prior,
            prior_disconnected_nodes={"9999999"},
            beam_width_per_socket=6,
            max_evals=6,
        )


def test_rare_jewel_roll_quality_tight_tolerance_blocks_cap_evasion(maa_ctx):
    """Understating rare roll_quality by 0.049 (trying to slip a 16.29 Div Ruby under Mid's 15 Div cap) is rejected."""
    d_mid = maa_ctx["tiers"]["mid"]["data"]
    mid_socks = _tier_sockets(maa_ctx, "mid")
    ms0, ms_rest = mid_socks[0], mid_socks[1:]
    understated_ruby = je.StandardRareJewel(
        "Ruby",
        ms0,
        mods=(
            je.RareJewelMod("max_rage", 2.0, "prefix", 0.951),
            je.RareJewelMod("inc_sword", 12.0, "prefix", 0.951),
            je.RareJewelMod("inc_crit_dmg", 18.0, "suffix", 0.951),
            je.RareJewelMod("warcry_cdr", 12.0, "suffix", 0.951),
        ),
    )
    errs = v4.validate_standard_rare_jewel_poe2db(understated_ruby)
    assert any("declares roll_quality" in e for e in errs), f"Expected tight 1e-6 rejection, got: {errs}"

    with pytest.raises(ValueError, match="declares roll_quality"):
        v4.simulate_v3_build_tier(
            maa_ctx["tiers"]["mid"]["bp"],
            "mid",
            fixed_alloc_nodes=d_mid["alloc_nodes"],
            ws2_nodes_override=d_mid["weapon_set_2_nodes"],
            ws1_nodes_override=d_mid["weapon_set_1_nodes"],
            items_override=maa_ctx["tiers"]["mid"]["items"],
            jewel_loadout=(understated_ruby, *(_rare_ruby(s) for s in ms_rest)),
            enforce_price_cap=True,
        )


def test_builder_main_preserves_saved_explicit_amulet_anoint(maa_ctx, tmp_path, monkeypatch):
    """builder.main() forwards saved explicit amulet_anoint (including '' on Early and non-default anoints on Mid/Late/Chase)."""
    saved_results: dict[str, dict] = {}
    anoint_by_tier = {"early": "", "mid": "Chakra of Life", "late": "Combat Prowess", "chase": "Chakra of Life"}
    for tier in ("early", "mid", "late", "chase"):
        t = maa_ctx["tiers"][tier]
        d = t["data"]
        jw, j_disc = maa_builder._deserialize_stage_jewels(d)
        saved_results[tier] = v4.simulate_v3_build_tier(
            t["bp"],
            tier,
            fixed_alloc_nodes=d["alloc_nodes"],
            ws2_nodes_override=d["weapon_set_2_nodes"],
            ws1_nodes_override=d["weapon_set_1_nodes"],
            items_override=t["items"],
            jewel_loadout=jw,
            disconnected_nodes=j_disc or None,
            amulet_anoint=anoint_by_tier[tier],
            enforce_price_cap=True,
        )
        # Preserve persisted gear_spec / arch metadata so builder replays exact stage gear & EHP-qualifying loadout!
        for k_meta in (
            "gear_spec",
            "arch_id",
            "asc_preset",
            "karui_lesson",
            "spirit_preset",
            "heralds",
            "searched_supports",
            "cyc_supports",
            "icry_supports",
            "rd_supports",
        ):
            if k_meta in d:
                saved_results[tier][k_meta] = d[k_meta]
        assert saved_results[tier]["anoint_name"] == anoint_by_tier[tier]
    if "campaign_stages" in maa_ctx["raw"]:
        saved_results["campaign_stages"] = maa_ctx["raw"]["campaign_stages"]

    res_path = tmp_path / "maa_sword_results.json"
    out_stages = tmp_path / "stages"
    out_pob = tmp_path / "pob2"
    res_path.write_text(json.dumps(saved_results, indent=2), encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["sebbuild", "--no-upload"])
    monkeypatch.setattr(maa_builder, "V4_RES_PATH", res_path)
    monkeypatch.setattr(maa_builder, "OUT_STAGES", out_stages)
    monkeypatch.setattr(maa_builder, "POB_DIR", out_pob)
    # Bypass external PoB2 binary/hash verification for this synthetic anoint-override XML test.
    monkeypatch.setattr(
        maa_builder,
        "verify_exported_pob_ehp",
        lambda *args, **kwargs: {"late": 12283.5, "chase": 18975.7},
    )
    maa_builder.main()

    # Stage 7 Early MUST remain un-anointed (explicit "" preserved — NOT reverted to Burning Strikes!)
    early_doc = json.loads((out_stages / "Master_at_Arms_Sword_Early_Endgame.build").read_text(encoding="utf-8"))
    am7 = next(s for s in early_doc["inventory_slots"] if s["inventory_id"] == "Amulet1")
    assert "塗油：" not in am7["additional_text"]

    # Stages 8, 9, 10 MUST preserve their explicit saved anoints — NEVER reverting to Burning Strikes!
    expected_zh = {
        "Master_at_Arms_Sword_Mid_Endgame.build": "塗油：生命脈輪",
        "Master_at_Arms_Sword_Late_Endgame.build": "塗油：精準果斷",
        "Master_at_Arms_Sword_Chase.build": "塗油：生命脈輪",
    }
    for fname, exp_tag in expected_zh.items():
        st_doc = json.loads((out_stages / fname).read_text(encoding="utf-8"))
        am_s = next(s for s in st_doc["inventory_slots"] if s["inventory_id"] == "Amulet1")
        assert exp_tag in am_s["additional_text"], f"{fname} lost explicit anoint {exp_tag}!"
        assert "灼熱打擊" not in am_s["additional_text"], f"{fname} reverted to Burning Strikes!"

    pob_xml = (out_pob / "master_at_arms_sword_10stage.xml").read_text(encoding="utf-8")
    assert pob_xml.count("Allocates Chakra of Life") == 2
    assert pob_xml.count("Allocates Combat Prowess") == 1
    assert "Allocates Burning Strikes" not in pob_xml


def test_use_vitality_wired_in_stage_skill_bar_and_export(maa_ctx):
    """When spare Spirit activates Vitality II in simulator, builder exports SupportGemVitalityTwo on Herald of Blood."""
    t_late = maa_ctx["tiers"]["late"]
    d_late = t_late["data"]
    ls0, ls1 = _tier_sockets(maa_ctx, "late")[:2]
    # Give base 100-Spirit Late Amulet +30 flat Spirit + Against the Darkness (+8 Spirit) -> >= 137 Spirit on HoB-only BP!
    base_100_items = items_v4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    items_sp = [
        (
            dataclasses.replace(it, computed_global={**it.computed_global, "spirit": 30.0})
            if it.slot == "Amulet1"
            else it
        )
        for it in base_100_items
    ]
    atd_sp = je.AgainstTheDarknessJewel(
        socket_nid=ls0,
        mods=(
            je.AgainstTheDarknessModRoll("notable_spirit", 8.0),
            je.AgainstTheDarknessModRoll("small_flat_life", 8.0),
        ),
    )
    jewels = (atd_sp, _rare_ruby(ls1))
    bp_hob = dataclasses.replace(t_late["bp"], heralds=["Herald of Blood"], spirit_preset=None)
    sim_vit = v4.simulate_v3_build_tier(
        bp_hob,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=items_sp,
        jewel_loadout=jewels,
        enforce_price_cap=False,
    )
    assert sim_vit["spirit"]["total"] >= 137
    assert sim_vit["spirit"]["use_vitality"] is True
    assert sim_vit["spirit"]["used"] == 137

    sbar = maa_builder.stage_skill_bar(9, sim_vit)
    hob_entry = next(x for x in sbar if x[0] == "Herald of Blood")
    assert "Vitality II" in hob_entry[1]

    doc_vit, _ = maa_builder.export_endgame_stage_with_jewels(9, sim_vit, items_sp, jewel_loadout=jewels)
    exp3.validate_schema(doc_vit, "test_vitality_export")
    hob_sk = next(sk for sk in doc_vit["skills"] if sk["id"] == maa_builder.GEM_META["Herald of Blood"])
    assert any(s["id"] == maa_builder.GEM_META["Vitality II"] for s in hob_sk["support_skills"])
    # Verify exact exported Spirit reservation == simulated Spirit reservation (137/141)
    sp_used_export, _ = maa_builder.assert_stage_legal(
        9,
        sbar,
        92,
        max(sim_vit["attributes"]["str"], 170),
        max(sim_vit["attributes"]["dex"], 100),
        max(sim_vit["attributes"]["int"], 40),
        99,
        sim_vit["spirit"]["total"],
    )
    assert sp_used_export == sim_vit["spirit"]["used"] == 137
    plain_note = re.sub(r"<[^>]+>", "", hob_sk["additional_text"])
    bad_eng = [w for w in re.findall(r"[A-Za-z]+", plain_note) if w not in ("I", "II", "III")]
    assert not bad_eng, f"English leakage in Herald of Blood + Vitality II tooltip: {bad_eng}"


def test_maa_results_json_matches_fresh_post_jewel_eval(maa_ctx):
    """Persisted Early/Mid/Late/Chase metrics in maa_sword_results.json MUST match fresh simulation of the shipped .build stages 1-to-1."""
    from sebbuild_poe2.core import paths as P

    id2nid = {v["id"]: str(k) for k, v in maa_builder.RAW_NODES.items() if str(k).isdigit() and "id" in v}
    asc_set = {
        str(k) for k, v in maa_builder.RAW_NODES.items() if str(k).isdigit() and v.get("ascendancyId") == "Duelist1"
    } | set(maa_builder.ASC_STAGES[8])
    stage_files = {
        "early": "Master_at_Arms_Sword_Early_Endgame.build",
        "mid": "Master_at_Arms_Sword_Mid_Endgame.build",
        "late": "Master_at_Arms_Sword_Late_Endgame.build",
        "chase": "Master_at_Arms_Sword_Chase.build",
    }
    raw_all = maa_ctx["raw"]
    for tier_k, fname in stage_files.items():
        saved = raw_all[tier_k]
        assert saved.get("jewel_summary") and saved["jewel_summary"].get("jewels"), (
            f"{tier_k} missing persisted post-jewel jewel_summary"
        )
        doc = json.loads((P.MAA_STAGES_DIR / fname).read_text(encoding="utf-8"))
        # Reconstruct shipped Set II travel map & passive sets directly from the shipped .build file
        shipped_ws1: list[str] = []
        shipped_ws2: list[str] = []
        shipped_shared: list[str] = []
        shipped_tmap: dict[str, str] = {}
        for p in doc["passives"]:
            nid = id2nid[p["id"]]
            if nid in asc_set:
                continue
            ws = p.get("weapon_set")
            if ws == 1:
                shipped_ws1.append(nid)
            elif ws == 2:
                shipped_ws2.append(nid)
            else:
                shipped_shared.append(nid)
            at = p.get("additional_text", "")
            if "力量" in at:
                shipped_tmap[nid] = "str"
            elif "敏捷" in at:
                shipped_tmap[nid] = "dex"
            elif "智慧" in at:
                shipped_tmap[nid] = "int"

        shipped_set2_all = sorted(set(shipped_shared) | set(shipped_ws2), key=int)
        disc_saved = sorted({str(n) for n in saved.get("disconnected_nodes", ())}, key=int)
        shipped_conn = sorted(set(shipped_set2_all) - set(disc_saved), key=int)
        assert shipped_conn == saved["alloc_nodes"], f"{tier_k} shipped connected nodes != saved alloc_nodes"
        assert sorted(shipped_ws1, key=int) == saved["weapon_set_1_nodes"], f"{tier_k} WS1 mismatch"
        assert sorted(shipped_ws2, key=int) == saved["weapon_set_2_nodes"], f"{tier_k} WS2 mismatch"
        shipped_tmap_set2 = {k: shipped_tmap[k] for k in saved["travel_allocs"]}
        assert shipped_tmap_set2 == saved["travel_allocs"], f"{tier_k} shipped travel map != saved travel_allocs"

        j_load, j_disc = maa_builder._deserialize_stage_jewels(saved)
        j_anoint = maa_builder._saved_stage_anoint(saved, j_load)
        bp = maa_ctx["tiers"][tier_k]["bp"]
        fresh = v4.simulate_v3_build_tier(
            bp,
            tier_k,
            fixed_alloc_nodes=shipped_conn,
            travel_allocs_override=shipped_tmap_set2,
            ws2_nodes_override=sorted(shipped_ws2, key=int),
            ws1_nodes_override=sorted(shipped_ws1, key=int),
            items_override=maa_ctx["tiers"][tier_k]["items"],
            jewel_loadout=j_load,
            disconnected_nodes=j_disc or None,
            amulet_anoint=j_anoint,
            enforce_price_cap=True,
        )
        assert fresh["offense"]["sustain_detail"]["sustain_ok"] is True
        assert fresh["defenses"]["res"].startswith("75/75/75/")
        if tier_k != "early":
            has_bp = (saved.get("gear_spec") or {}).get("helm_mode", "blood_price") == "blood_price"
            assert fresh["defenses"]["raw_res"]["chaos"] >= (86.0 if has_bp else 75.0) - 1e-9
        budget = je.TIER_JEWEL_BUDGETS[tier_k]
        assert fresh["jewel_summary"]["total_price_div"] <= budget.max_total_div + 1e-9
        assert all(p <= budget.max_single_div + 1e-9 for p in fresh["jewel_summary"]["per_jewel_prices"])

        assert saved["offense"] == fresh["offense"]
        assert saved["defenses"] == fresh["defenses"]
        assert saved["attributes"] == fresh["attributes"]
        assert saved["spirit"] == fresh["spirit"]
        assert saved["mobility"] == fresh["mobility"]
        assert saved["conditional_uptimes"] == fresh["conditional_uptimes"]
        assert saved["jewel_summary"] == fresh["jewel_summary"]


def test_pob2_xml_time_lost_radius_small_and_dual_set_monotonicity(maa_ctx):
    """Verify Time-Lost items emit `Radius: Small` before `Implicits:` in PoB2 XML AND Set I / Set II are both monotonic Act 1 -> Late."""
    from sebbuild_poe2.core import paths as P

    # 1. Upstream PathOfBuilding-PoE2 requires `Radius: Small` before `Implicits:` on ALL Time-Lost jewels!
    t_late = maa_ctx["tiers"]["late"]
    ls0, ls1 = _tier_sockets(maa_ctx, "late")[:2]
    for radius_tier in ("small", "medium", "large"):
        jw_tl = je.TimeLostJewel(
            base_type="Emerald",
            radius_tier=radius_tier,
            small_effect_pct=16.0,
            small_grants=(
                je.TimeLostGrant("impale_magnitude_pct", 3.0, "prefix", "small", "Shanking", "ImpaleEffect"),
            ),
            notable_grants=(
                je.TimeLostGrant("attack_speed", 2.0, "suffix", "notable", "of Alacrity", "IncreasedAttackSpeed"),
            ),
            socket_nid=ls0,
        )
        jewels = (jw_tl, _rare_ruby(ls1))
        sim_tl = _sim_late(maa_ctx, jewels, enforce_price_cap=False)
        _, xml_tl = maa_builder.export_endgame_stage_with_jewels(9, sim_tl, t_late["items"], jewel_loadout=jewels)
        root_tl = ET.fromstring(xml_tl)
        tl_items = [el.text or "" for el in root_tl.findall("./Items/Item") if "\nTime-Lost " in (el.text or "")]
        assert len(tl_items) == 1
        assert "Radius: Small\nImplicits:" in tl_items[0], (
            f"Missing `Radius: Small` header before Implicits for {radius_tier}:\n{tl_items[0]}"
        )

    # 2. Strict 0-respec dual-set monotonicity across Acts 1 -> 6 AND full 10-stage progression validation
    # (`0` respec Act 1 -> 6, `<= 10` respec Act 6 -> Early and Early -> Mid, unlimited Mid -> Late -> Chase).
    from sebbuild_poe2.core import validators as VAL

    id2nid = {v["id"]: str(k) for k, v in maa_builder.RAW_NODES.items() if str(k).isdigit() and "id" in v}
    asc_set = {
        str(k) for k, v in maa_builder.RAW_NODES.items() if str(k).isdigit() and v.get("ascendancyId") == "Duelist1"
    } | set(maa_builder.ASC_STAGES[8])
    campaign_files = [
        ("Act 1", "Master_at_Arms_Sword_Act_1.build"),
        ("Act 2", "Master_at_Arms_Sword_Act_2.build"),
        ("Act 3", "Master_at_Arms_Sword_Act_3.build"),
        ("Act 4", "Master_at_Arms_Sword_Act_4.build"),
        ("Act 5", "Master_at_Arms_Sword_Act_5.build"),
        ("Act 6", "Master_at_Arms_Sword_Act_6.build"),
    ]
    all_stage_files = campaign_files + [
        ("Early", "Master_at_Arms_Sword_Early_Endgame.build"),
        ("Mid", "Master_at_Arms_Sword_Mid_Endgame.build"),
        ("Late", "Master_at_Arms_Sword_Late_Endgame.build"),
        ("Chase", "Master_at_Arms_Sword_Chase.build"),
    ]
    prev_s1: set[str] | None = None
    prev_s2: set[str] | None = None
    snaps: list[VAL.StageTreeSnapshot] = []
    complete_stages: list[tuple[str, set[str], dict[str, str]]] = []
    for st_lbl, fn in all_stage_files:
        raw_txt = (P.MAA_STAGES_DIR / fn).read_text(encoding="utf-8")
        assert "右鍵" not in raw_txt, f"Patronizing mouse-click tutorial leaked into {fn}"
        doc = json.loads(raw_txt)
        shared, ws1, ws2, disc = set(), set(), set(), set()
        tmap: dict[str, str] = {}
        for p in doc["passives"]:
            nid = id2nid[p["id"]]
            if nid in asc_set:
                continue
            at = p.get("additional_text") or ""
            if "力量" in at:
                tmap[nid] = "str"
            elif "敏捷" in at:
                tmap[nid] = "dex"
            elif "智慧" in at:
                tmap[nid] = "int"
            if "珠寶跨距配置" in at:
                disc.add(nid)
                continue
            ws = p.get("weapon_set")
            if ws == 1:
                ws1.add(nid)
            elif ws == 2:
                ws2.add(nid)
            else:
                shared.add(nid)
        set1 = shared | ws1
        set2 = shared | ws2
        complete_all = (shared | ws1 | ws2 | disc) - {"50986"}
        complete_stages.append((st_lbl, complete_all, {k: v for k, v in tmap.items() if k in complete_all}))
        if st_lbl.startswith("Act "):
            if prev_s1 is not None and prev_s2 is not None:
                assert prev_s1 < set1, (
                    f"{fn} broke Weapon Set I monotonicity: dropped {sorted(prev_s1 - set1, key=int)}"
                )
                assert prev_s2 < set2, (
                    f"{fn} broke Weapon Set II monotonicity: dropped {sorted(prev_s2 - set2, key=int)}"
                )
            prev_s1, prev_s2 = set1, set2
        snaps.append(
            VAL.StageTreeSnapshot(
                stage=st_lbl,
                allocated_nodes=sorted(set2 | disc, key=int),
                disconnected_nodes=sorted(disc, key=int),
                travel_attrs={k: v for k, v in tmap.items() if k in (set2 | disc)},
            )
        )
    tg = v4.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=maa_builder.ASC_STAGES[8], roots=["50986"])
    prog_errs = VAL.validate_stage_progression(snaps, tree_graph=tg, bonus_asc_passives=1)
    assert prog_errs == [], f"10-stage progression validation errors: {prog_errs}"

    # Enforce core.mechanics respec limits on COMPLETE allocations (`shared | ws1 | ws2 | disc` + retained travel flips!)
    from sebbuild_poe2.core import mechanics as M

    for idx_cs in range(len(complete_stages) - 1):
        la, na, ta = complete_stages[idx_cs]
        lb, nb, tb = complete_stages[idx_cs + 1]
        trans = M.stage_transition_name(la, lb)
        rep = M.measure_stage_respec(na, nb, ta, tb)
        M.assert_stage_respec_legal(trans, rep)
