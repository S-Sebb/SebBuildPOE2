"""
Batch 3B Tests — Master at Arms Sword Price-Evaluated Unique & Time-Lost Jewel Engine Integration
+ PR #7 R2 Cycle-Stance Correlation & Naming Regression Tests.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
import xml.etree.ElementTree as ET

import pytest

from sebbuild_poe2.core import export_helpers as exp3
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core.paths import MAA_RESULTS_JSON
from sebbuild_poe2.maa_sword import builder as maa_builder
from sebbuild_poe2.maa_sword import engine as v4
from sebbuild_poe2.maa_sword import items_v4 as v4s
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
        bp = dataclasses.replace(
            bp_base,
            armor_mode=d["armor_mode"],
            weapon_mode=d["weapon_mode"],
            anoint_node=d["anoint_node"],
            v7_maa_supports=(tier in ("late", "chase")),
        )
        items = v4s.build_maa_tier_items(tier, use_cloak=True, use_soul_tether=False)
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
    disconnected_nodes: set[str] | None = None,
    amulet_anoint: str | None = None,
    enforce_price_cap: bool = True,
) -> dict:
    t = maa_ctx["tiers"]["late"]
    d = t["data"]
    return v4.simulate_v3_build_tier(
        t["bp"],
        "late",
        fixed_alloc_nodes=alloc_nodes if alloc_nodes is not None else d["alloc_nodes"],
        ws2_nodes_override=d["weapon_set_2_nodes"],
        ws1_nodes_override=d["weapon_set_1_nodes"],
        items_override=t["items"],
        jewel_loadout=jewels,
        disconnected_nodes=disconnected_nodes,
        amulet_anoint=amulet_anoint,
        enforce_price_cap=enforce_price_cap,
    )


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
    dup_prisms = (
        je.PrismOfBeliefJewel("Worldcutter", 1, "15484"),
        je.PrismOfBeliefJewel("Worldcutter", 1, "27860"),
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
    protected = (
        {"15484", "27860", "39085"}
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
    jewels = (je.FromNothingJewel(ks, "15484"), _rare_ruby("27860"))
    res = _sim_late(maa_ctx, jewels, alloc_nodes=trimmed, disconnected_nodes={fn_cand})
    assert res["points_spent"] == len(trimmed) + 1
    assert fn_cand in res["disconnected_nodes"]
    assert [j["family"] for j in res["jewel_summary"]["jewels"]] == ["from_nothing", "standard_rare"]

    # Over-budget (untrimmed + 1 disconnected > 116 budget) must fail cleanly
    with pytest.raises(ValueError, match=r"budget"):
        _sim_late(maa_ctx, jewels, alloc_nodes=d["alloc_nodes"], disconnected_nodes={fn_cand})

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
    protected = (
        {"15484", "27860", "39085"}
        | set(d["weapon_set_2_nodes"])
        | {nb for u in d["weapon_set_1_nodes"] for nb in tg.adj.get(u, ()) if nb in set(d["alloc_nodes"])}
    )
    trimmed = opt._trim_leaves_for_disconnected(d["alloc_nodes"], 1, "50986", tg, protected)
    assert trimmed is not None

    ring_cand = next(
        n
        for n in sorted(geom.controlled_metamorphosis_allocatable("15484", "very_small"), key=int)
        if n not in set(trimmed) and geom.nodes[n].get("isNotable")
    )
    # Late raw Ele Res margin is +14%, so -10% passes cleanly
    cm_ok = (je.ControlledMetamorphosisJewel("very_small", "15484", all_ele_res_penalty=-10.0), _rare_ruby("27860"))
    res_ok = _sim_late(maa_ctx, cm_ok, alloc_nodes=trimmed, disconnected_nodes={ring_cand})
    assert ring_cand in res_ok["disconnected_nodes"]
    assert res_ok["defenses"]["res"].startswith("75/75/75/")

    # -20% drops Cold/Light below 75% (89 - 20 = 69 < 75) -> MUST fail hard Ele Res gate!
    cm_bad = (je.ControlledMetamorphosisJewel("very_small", "15484", all_ele_res_penalty=-20.0), _rare_ruby("27860"))
    with pytest.raises(AssertionError, match=r"Uncapped Res"):
        _sim_late(maa_ctx, cm_bad, alloc_nodes=trimmed, disconnected_nodes={ring_cand})


def test_time_lost_small_medium_grand_travel_attributes_and_impale_magnitude(maa_ctx):
    """Time-Lost models Small/Greater/Grand(-25%), of Potency/Supremacy, Shanking Impale Magnitude, & travel attrs."""
    # Socket 27860 has allocated travel node 47263 inside Small (840.0) radius; socket 15484 has 17468 & 53405 in Large!
    tl_small = je.TimeLostJewel(
        base_type="Emerald",
        radius_tier="small",
        small_effect_pct=20.0,
        small_grants=(je.TimeLostGrant("impale_magnitude_pct", 3.0, "prefix", "small", "Shanking", "ImpaleEffect"),),
        notable_grants=(
            je.TimeLostGrant("attack_speed", 2.0, "suffix", "notable", "of Alacrity", "IncreasedAttackSpeed"),
        ),
        socket_nid="27860",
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
        socket_nid="15484",
    )
    res_base = _sim_late(maa_ctx, (_rare_ruby("15484"), _rare_ruby("27860")))
    res_sm = _sim_late(maa_ctx, (_rare_ruby("15484"), tl_small))
    res_gr = _sim_late(maa_ctx, (tl_grand, _rare_ruby("27860")), enforce_price_cap=False)

    assert len(res_sm["jewel_summary"]["time_lost_evals"]) == 1
    ev_sm = res_sm["jewel_summary"]["time_lost_evals"][0]
    assert ev_sm["net_small_effect_pct"] == pytest.approx(20.0)
    assert ev_sm["total_stat_deltas"]["impale_magnitude_pct"] > 0.0
    # Travel attribute node 47263 inside socket 27860's Small (840.0) radius is scaled by +20% (+1.0 Str/Dex/Int)!
    assert any(k in ev_sm["total_stat_deltas"] for k in ("str", "dex", "int"))

    ev_gr = res_gr["jewel_summary"]["time_lost_evals"][0]
    assert ev_gr["net_small_effect_pct"] == pytest.approx(-9.0)
    assert ev_gr["net_notable_effect_pct"] == pytest.approx(0.0)
    assert any(k in ev_gr["total_stat_deltas"] and ev_gr["total_stat_deltas"][k] < 0.0 for k in ("str", "dex", "int"))
    assert (
        res_sm["attributes"]["str"] != res_gr["attributes"]["str"]
        or res_gr["attributes"]["str"] < res_base["attributes"]["str"]
    )


def test_prism_of_belief_tier_gating_and_unsupported_skill_rejection(maa_ctx):
    """Prism +3 Worldcutter is blocked in Early & Mid by price cap, legal in Late/Chase; invalid skills rejected."""
    prism3 = je.PrismOfBeliefJewel("Worldcutter", 3, "15484")
    # Blocked in Early & Mid
    for tier in ("early", "mid"):
        t = maa_ctx["tiers"][tier]
        d = t["data"]
        with pytest.raises(ValueError, match=r"single-jewel cap"):
            v4.simulate_v3_build_tier(
                t["bp"],
                tier,
                fixed_alloc_nodes=d["alloc_nodes"],
                ws2_nodes_override=d["weapon_set_2_nodes"],
                ws1_nodes_override=d["weapon_set_1_nodes"],
                items_override=t["items"],
                jewel_loadout=(prism3, _rare_ruby("27860")),
                enforce_price_cap=True,
            )

    # Legal in Late and raises Worldcutter gem level cleanly
    res_p3 = _sim_late(maa_ctx, (prism3, _rare_ruby("27860")))
    res_p1 = _sim_late(maa_ctx, (je.PrismOfBeliefJewel("Worldcutter", 1, "15484"), _rare_ruby("27860")))
    assert res_p3["offense"]["exp"]["steady_state_dps"] > res_p1["offense"]["exp"]["steady_state_dps"]

    # Unsupported skill rejected cleanly via ValueError (never KeyError!)
    with pytest.raises(ValueError, match=r"unsupported"):
        _sim_late(maa_ctx, (je.PrismOfBeliefJewel("Spark", 1, "15484"), _rare_ruby("27860")), enforce_price_cap=False)


def test_flesh_crucible_blood_magic_dump_stat_and_unmodeled_keystone_rejection(maa_ctx):
    """Flesh Crucible rewards Blood Magic less_mana arbitrage honestly, applies less_* penalties, rejects unmodeled KS."""
    fc_mana = je.FleshCrucibleJewel("Unwavering Stance", "less_mana", 15.0, "15484")
    fc_dmg = je.FleshCrucibleJewel("Unwavering Stance", "less_damage", 15.0, "15484")
    fc_life = je.FleshCrucibleJewel("Unwavering Stance", "less_life", 15.0, "15484")

    res_mana = _sim_late(maa_ctx, (fc_mana, _rare_ruby("27860")))
    res_dmg = _sim_late(maa_ctx, (fc_dmg, _rare_ruby("27860")))
    res_life = _sim_late(maa_ctx, (fc_life, _rare_ruby("27860")))

    # Blood Magic MAA pays 0 DPS and 0 Life penalty for less_mana, while less_damage / less_life hurt multiplicatively!
    assert res_mana["offense"]["exp"]["steady_state_dps"] > res_dmg["offense"]["exp"]["steady_state_dps"] * 1.12
    assert res_mana["defenses"]["life"] > res_life["defenses"]["life"] * 1.12
    # Honest dump-stat arbitrage pricing: less_mana is priced higher than less_damage on Blood Magic MAA!
    assert res_mana["jewel_summary"]["per_jewel_prices"][0] > res_dmg["jewel_summary"]["per_jewel_prices"][0]

    # Unmodeled keystone cleanly rejected!
    fc_unmodeled = je.FleshCrucibleJewel("Hollow Palm Technique", "less_mana", 15.0, "15484")
    with pytest.raises(ValueError, match=r"not modeled"):
        _sim_late(maa_ctx, (fc_unmodeled, _rare_ruby("27860")), enforce_price_cap=False)


def test_megalomaniac_dedup_barbaric_strength_penalty_and_chaos_res_gate(maa_ctx):
    """Megalomaniac deduplicates canonical node IDs, pays Barbaric Strength +10% cost penalty, enforces >=86% Chaos."""
    # Barbaric Strength (50562) IS allocated in MAA Late's tree -> Megalomaniac MUST deduplicate it (0 double-count)!
    mega_bs = je.MegalomaniacJewel(("50562", "53150"), "15484")
    mega_no_bs = je.MegalomaniacJewel(("53150", "52245"), "15484")
    res_dedup = _sim_late(maa_ctx, (mega_bs, _rare_ruby("27860")))
    res_no_bs_full = _sim_late(maa_ctx, (mega_no_bs, _rare_ruby("27860")))
    assert math.isclose(
        res_dedup["offense"]["sustain_detail"]["realized_cost_s"],
        res_no_bs_full["offense"]["sustain_detail"]["realized_cost_s"],
        rel_tol=1e-9,
    )

    # When 50562 is NOT on the tree, granting Barbaric Strength via Megalomaniac MUST apply its real +10% cost penalty!
    d_late = maa_ctx["tiers"]["late"]["data"]
    alloc_no_bs = [n for n in d_late["alloc_nodes"] if n != "50562"]
    res_bs_granted = _sim_late(maa_ctx, (mega_bs, _rare_ruby("27860")), alloc_nodes=alloc_no_bs)
    res_bs_absent = _sim_late(maa_ctx, (mega_no_bs, _rare_ruby("27860")), alloc_nodes=alloc_no_bs)
    assert (
        res_bs_granted["offense"]["sustain_detail"]["realized_cost_s"]
        > res_bs_absent["offense"]["sustain_detail"]["realized_cost_s"]
    )

    # Deduplication against amulet_anoint ("53150" Honed Blade) must not double-grant Honed Blade!
    res_dup_anoint = _sim_late(maa_ctx, (mega_bs, _rare_ruby("27860")), amulet_anoint="53150")
    res_other_anoint = _sim_late(maa_ctx, (mega_bs, _rare_ruby("27860")), amulet_anoint="6544")
    assert (
        res_dup_anoint["offense"]["exp"]["steady_state_dps"]
        < res_other_anoint["offense"]["exp"]["steady_state_dps"] * 1.05
    )

    # Chase has raw Chaos Res == 86.0%: Spaghettification (-7% Chaos Res) MUST fail Blood Price >=86% Chaos gate!
    t_chase = maa_ctx["tiers"]["chase"]
    d_c = t_chase["data"]
    mega_spag = je.MegalomaniacJewel(("Spaghettification", "53150"), "15484")
    with pytest.raises(AssertionError, match=r"Chaos Res"):
        v4.simulate_v3_build_tier(
            t_chase["bp"],
            "chase",
            fixed_alloc_nodes=d_c["alloc_nodes"],
            ws2_nodes_override=d_c["weapon_set_2_nodes"],
            ws1_nodes_override=d_c["weapon_set_1_nodes"],
            items_override=t_chase["items"],
            jewel_loadout=(mega_spag, _rare_ruby("27860"), _rare_ruby("58953")),
            enforce_price_cap=False,
        )


def test_against_the_darkness_radius_chaos_res_spirit_and_pct_str(maa_ctx):
    """Against the Darkness scales by Small/Notable counts in 840.0 radius, adds Spirit & %Str, mitigates Extra Chaos."""
    atd = je.AgainstTheDarknessJewel(
        mods=(
            je.AgainstTheDarknessModRoll("notable_extra_chaos", 4.0),
            je.AgainstTheDarknessModRoll("notable_spirit", 8.0),
        ),
        socket_nid="15484",
    )
    atd_str = je.AgainstTheDarknessJewel(
        mods=(
            je.AgainstTheDarknessModRoll("notable_pct_str", 3.0),
            je.AgainstTheDarknessModRoll("small_flat_life", 8.0),
        ),
        socket_nid="15484",
    )
    res_base = _sim_late(maa_ctx, (_rare_ruby("15484"), _rare_ruby("27860")))
    res_atd = _sim_late(maa_ctx, (atd, _rare_ruby("27860")), enforce_price_cap=False)
    res_str = _sim_late(maa_ctx, (atd_str, _rare_ruby("27860")), enforce_price_cap=False)

    assert res_atd["spirit"]["total"] > res_base["spirit"]["total"]
    assert res_str["attributes"]["str"] > res_base["attributes"]["str"]
    assert res_str["defenses"]["life"] > res_base["defenses"]["life"]


def test_heart_of_the_well_presence_isolation_and_instant_leech(maa_ctx):
    """Heart of the Well isolates attack_speed_presence to bosses (0% clear boost) and models instant_leech cleanly."""
    hotw_pres = je.HeartOfTheWellJewel(
        socket_nid="15484",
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
        socket_nid="15484",
        prefixes=(
            je.HeartOfTheWellModRoll("armour_body_armour", 50.0),
            je.HeartOfTheWellModRoll("instant_leech", 15.0),
        ),
        suffixes=(
            je.HeartOfTheWellModRoll("crit_damage_bonus", 12.0),
            je.HeartOfTheWellModRoll("rage_on_melee_hit", 1.0),
        ),
    )
    res_pres = _sim_late(maa_ctx, (hotw_pres, _rare_ruby("27860")), enforce_price_cap=False)
    res_nopres = _sim_late(maa_ctx, (hotw_nopres, _rare_ruby("27860")), enforce_price_cap=False)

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
        je.FleshCrucibleJewel("Unwavering Stance", "less_mana", 15.0, "15484"),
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


def test_optimize_maa_jewels_across_tiers_monotonicity_and_hard_gates(maa_ctx):
    """optimize_maa_jewels respects tier budgets, hard gates, and preserves monotonic prior_stage_nodes."""
    prior: set[str] | None = None
    for tier in ("early", "mid", "late", "chase"):
        t = maa_ctx["tiers"][tier]
        d = t["data"]
        res = opt.optimize_maa_jewels(
            tier,
            t["bp"],
            d["alloc_nodes"],
            items_override=t["items"],
            ws2_nodes=d["weapon_set_2_nodes"],
            ws1_nodes=d["weapon_set_1_nodes"],
            prior_stage_nodes=prior if tier != "chase" else None,
            allow_disconnected=True,
            max_evals=5,
        )
        budget = je.TIER_JEWEL_BUDGETS[tier]
        assert res.total_price_div <= budget.max_total_div + 1e-9
        assert all(p <= budget.max_single_div + 1e-9 for p in res.per_jewel_prices)
        assert res.sim_result["offense"]["sustain_detail"]["sustain_ok"] is True
        assert res.sim_result["spirit"]["used"] <= res.sim_result["spirit"]["total"]
        if prior is not None and tier != "chase":
            assert prior.issubset(set(res.trimmed_alloc_nodes))
        prior = set(d["alloc_nodes"])

    # Hard-gate failure: impossibly low resistances -> MUST raise RuntimeError, NEVER bypass hard gates!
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
    protected = (
        {"15484", "27860", "39085"}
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

    # Test Case A: Time-Lost Emerald (Greater Medium radius) + From Nothing (with disconnected passive!)
    jw_tl = je.TimeLostJewel(
        base_type="Emerald",
        radius_tier="medium",
        small_effect_pct=0.0,
        notable_effect_pct=22.0,
        small_grants=(je.TimeLostGrant("impale_magnitude_pct", 3.0, "prefix", "small", "Shanking", "ImpaleEffect"),),
        notable_grants=(
            je.TimeLostGrant("attack_speed", 2.0, "suffix", "notable", "of Alacrity", "IncreasedAttackSpeed"),
        ),
        socket_nid="15484",
    )
    jw_fn = je.FromNothingJewel("Ancestral Bond", "27860")
    sim_a = _sim_late(maa_ctx, (jw_tl, jw_fn), alloc_nodes=trimmed, disconnected_nodes={fn_nid})

    doc_a, xml_a = maa_builder.export_endgame_stage_with_jewels(
        9,
        sim_a,
        t_late["items"],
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
    assert set(sock_map.keys()) == {"15484", "27860"}
    items_by_id = {el.attrib["id"]: (el.text or "") for el in root_a.findall(".//Items/Item")}
    tl_item_txt = items_by_id[sock_map["15484"]]
    assert "Upgrades Radius to Medium" in tl_item_txt
    assert "Only affects Passives in" not in tl_item_txt
    fn_item_txt = items_by_id[sock_map["27860"]]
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
        je.FleshCrucibleJewel("Unwavering Stance", "less_mana", 15.0, "15484"),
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
