"""Comprehensive tests for Batch 3B: Invoker Dagger Price-Evaluated Unique & Time-Lost Jewel Engine Integration."""

from __future__ import annotations

import functools
import json
import xml.etree.ElementTree as ET

import jsonschema
import pytest

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.invoker import builder as inv_builder
from sebbuild_poe2.invoker import items as v7it
from sebbuild_poe2.invoker import optimizer as opt
from sebbuild_poe2.invoker import sim as v7sim
from sebbuild_poe2.invoker import sim_base as v10


@functools.lru_cache(maxsize=1)
def _v8_nested() -> dict:
    return json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]


@pytest.fixture(scope="module")
def chase_empty_eval() -> dict:
    chase_nodes, _ = _chase_base_and_sockets()
    res = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        jewel_loadout=[],
    )
    assert res is not None
    return res


@functools.lru_cache(maxsize=1)
def _chase_3sock_seed_nodes() -> tuple[str, ...]:
    """Deterministic 3-socket Chase tree containing sockets ['25809', '31683', '53779'] for jewel-family unit tests."""
    # Fixed geometry for radius and overlap tests, independent of the optimizer's current socket choices.
    ids = (
        "144 336 517 535 722 2254 3215 3463 3640 4157 4328 4346 4519 4552 4806 4850 5988 6891 7405 8569 "
        "8975 9642 10364 11604 11672 11836 11871 12253 12611 13724 13783 14262 14267 14658 14666 14725 "
        "15343 15671 15775 16387 16705 17088 17101 17215 17248 17668 17724 19808 20677 20820 21336 21746 "
        "23764 24647 25362 25809 26034 26598 27910 28963 28992 29306 29517 29959 30695 30808 31683 31950 "
        "32183 32701 32721 34168 34233 34324 34621 35503 36479 36778 36931 37304 38459 38676 39037 40166 "
        "41017 42379 42805 43691 43877 44628 45012 47177 47895 48030 49220 49356 51741 53150 53471 53779 "
        "53938 53960 55342 56045 56265 56493 56838 57821 58329 60239 60505 61196 61246 61373 61921 62436 "
        "62984 64213 64462 64543 65009"
    )
    return tuple(ids.split())


@pytest.fixture(scope="module")
def chase_default_empty_eval() -> dict:
    chase_nodes, _ = _chase_base_and_sockets()
    res = v7sim.eval_v7_build(
        chase_nodes, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True, jewel_loadout=[]
    )
    assert res is not None
    return res


def _chase_base_and_sockets() -> tuple[list[str], list[str]]:
    nodes = list(_chase_3sock_seed_nodes())
    geom = je.get_default_geometry()
    sockets = sorted([n for n in nodes if geom.is_regular_jewel_socket(n)], key=int)
    expected_3 = ["25809", "31683", "53779"]
    assert set(expected_3).issubset(sockets), f"Expected {expected_3} in {sockets}"
    return nodes, expected_3


def _trim_chase(n_trim: int) -> list[str]:
    nodes, sockets = _chase_base_and_sockets()
    trimmed = opt._trim_base_leaves_for_disconnected(nodes, n_trim, set(sockets))
    assert trimmed is not None and len(trimmed) == len(nodes) - n_trim
    return trimmed


# ---------------------------------------------------------------------------
# 1. From Nothing: Disconnected Notable, Point Budget, Out-of-Radius & Chaining
# ---------------------------------------------------------------------------


def test_from_nothing_unlocks_disconnected_notable_and_enforces_point_budget_and_radius():
    geom = je.get_default_geometry()
    chase_nodes, _ = _chase_base_and_sockets()
    trimmed_1 = _trim_chase(1)  # 118 base + 1 disconnected = 119 budget

    # Withering Disintegration (1.0 Div off-meta keystone) unlocks Patient Barrier (62230, +60% ES)
    assert "62230" in geom.from_nothing_allocatable("Withering Disintegration")
    assert "62230" not in trimmed_1

    fn_jewel = je.FromNothingJewel(keystone_name="Withering Disintegration", socket_nid="31683")
    res_no_disc = v7sim.eval_v7_build(
        trimmed_1,
        "v8_ele_honed",
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        jewel_loadout=[fn_jewel],
    )
    res_with_disc = v7sim.eval_v7_build(
        trimmed_1,
        "v8_ele_honed",
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        jewel_loadout=[fn_jewel],
        disconnected_nodes=["62230"],
    )
    assert res_no_disc is not None and res_with_disc is not None
    assert res_with_disc["points"] == len(chase_nodes)
    assert res_with_disc["disconnected_nodes"] == ["62230"]
    assert "Patient Barrier" in res_with_disc["notables"]
    assert res_with_disc["defenses"]["es"] > res_no_disc["defenses"]["es"] + 300
    assert res_with_disc["defenses"]["pool"] > res_no_disc["defenses"]["pool"] + 300

    # Exact point budget enforcement: Chase Lv98 budget is 121 -> 121 base + 1 disconnected = 122 > 121 -> rejected!
    need_pad = max(0, v7sim.STAGE_BUDGETS["chase"] - len(chase_nodes))
    extra_pad = [
        n
        for n in v10.EFF_NODES
        if n not in set(chase_nodes) and n not in {"62230", v10.START_ID} and not v10.EFF_NODES[n].get("isKeystone")
    ][:need_pad]
    chase_121 = chase_nodes + extra_pad
    assert len(chase_121) == v7sim.STAGE_BUDGETS["chase"]
    res_over_budget = v7sim.eval_v7_build(
        chase_121,
        "v8_ele_honed",
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        jewel_loadout=[fn_jewel],
        disconnected_nodes=["62230"],
    )
    assert res_over_budget is None

    # Out-of-radius disconnected node rejected cleanly (Chakra of Thought 29306 is near Resonance, not Withering Disintegration)
    assert "29306" not in geom.from_nothing_allocatable("Withering Disintegration")
    res_bad_radius = v7sim.eval_v7_build(
        trimmed_1,
        "v8_ele_honed",
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        jewel_loadout=[fn_jewel],
        disconnected_nodes=["29306"],
    )
    assert res_bad_radius is None

    # Outward chaining beyond Small radius rejected cleanly
    fn_unlocked = geom.from_nothing_allocatable("Withering Disintegration")
    chain_nb = next(
        nb
        for u in fn_unlocked
        for nb in geom.adj[u]
        if nb not in fn_unlocked and nb not in trimmed_1 and geom.is_small_passive(nb)
    )
    trimmed_2 = _trim_chase(2)
    res_chained = v7sim.eval_v7_build(
        trimmed_2,
        "v8_ele_honed",
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        jewel_loadout=[fn_jewel],
        disconnected_nodes=["62230", chain_nb],
    )
    assert res_chained is None

    # Duplicate disconnected_nodes MUST be rejected even when len(all_nodes) <= budget!
    res_dup_disc = v7sim.eval_v7_build(
        trimmed_2,
        "v8_ele_honed",
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        jewel_loadout=[fn_jewel],
        disconnected_nodes=["62230", "62230"],
    )
    assert res_dup_disc is None


# ---------------------------------------------------------------------------
# 2. Controlled Metamorphosis: Ring Notable + Strict -Ele Res Penalty
# ---------------------------------------------------------------------------


def test_controlled_metamorphosis_unlocks_ring_notable_and_enforces_ele_res_cap():
    geom = je.get_default_geometry()
    v8 = _v8_nested()
    chase_sup = "v8_chase_eff2_cc2_vorana_ea2_rig2"
    chase_nodes, _ = _chase_base_and_sockets()
    # Ensure Chakra of Thought (29306) is not already in the 118-node base so the ring legally unlocks it!
    trimmed_1 = [n for n in chase_nodes if n != "29306"] if "29306" in chase_nodes else _trim_chase(1)

    # Socket 25809 massive ring unlocks Chakra of Thought (29306: +15% AS while not Low Mana, 8% MoM)
    assert "29306" in geom.controlled_metamorphosis_allocatable("25809", "massive")
    cm_chase = je.ControlledMetamorphosisJewel(ring_name="massive", socket_nid="25809", all_ele_res_penalty=-14.0)
    res_base = v7sim.eval_v7_build(
        trimmed_1,
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        jewel_loadout=[cm_chase],
    )
    res_ring = v7sim.eval_v7_build(
        trimmed_1,
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        jewel_loadout=[cm_chase],
        disconnected_nodes=["29306"],
    )
    assert res_base is not None and res_ring is not None
    assert res_ring["offense"]["sustained_boss_dps"] > res_base["offense"]["sustained_boss_dps"]
    assert res_ring["defenses"]["mom_pool_static"] > res_base["defenses"]["mom_pool_static"]
    assert res_ring["conditional_uptimes"]["mom_pct"] == pytest.approx(8.0)

    # Strict -Ele Res penalty enforcement:
    # Early dropped the hard 75% Ele Res gate (generic-survival-rare policy): a cheap <=2 Div very_small -20% roll
    # evaluates and subtracts exact -20% from Fire/Cold/Lightning Res, while an expensive massive roll is price-gated.
    early_nodes = [n for n in v8["early"]["nodes"] if n != "34473"]
    early_sock = next(n for n in sorted(early_nodes, key=int) if n in v10.JEWEL_NODES)
    cm_early_cheap = je.ControlledMetamorphosisJewel(
        ring_name="very_small", socket_nid=early_sock, all_ele_res_penalty=-20.0
    )
    cm_early_pricey = je.ControlledMetamorphosisJewel(
        ring_name="massive", socket_nid=early_sock, all_ele_res_penalty=-14.0
    )
    r_early_base = v7sim.eval_v7_build(
        early_nodes,
        "v8_ele_early",
        "early",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
        jewel_loadout=[],
    )
    r_early_cm = v7sim.eval_v7_build(
        early_nodes,
        "v8_ele_early",
        "early",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
        jewel_loadout=[cm_early_cheap],
    )
    assert r_early_base is not None and r_early_cm is not None
    for res_k in ("fire", "cold", "light"):
        assert r_early_base["res"][res_k] - r_early_cm["res"][res_k] == 20
    assert (
        v7sim.eval_v7_build(
            early_nodes,
            "v8_ele_early",
            "early",
            "v8_eff2_cc2_ea2_rapid2_ib2",
            detailed=True,
            jewel_loadout=[cm_early_pricey],
        )
        is None
    )

    # Mid dropped the hard 75% Ele Res gate (generic-survival-rare policy), so both -10% and -15% evaluate
    # while still reducing reported Fire/Cold/Lightning Res by the exact -5% difference.
    mid_nodes = [n for n in v8["mid"]["nodes"] if n != "34473"]
    mid_sock = next(n for n in sorted(mid_nodes, key=int) if n in v10.JEWEL_NODES)
    cm_mid_10 = je.ControlledMetamorphosisJewel(ring_name="small", socket_nid=mid_sock, all_ele_res_penalty=-10.0)
    cm_mid_15 = je.ControlledMetamorphosisJewel(ring_name="small", socket_nid=mid_sock, all_ele_res_penalty=-15.0)
    r_mid_10 = v7sim.eval_v7_build(
        mid_nodes,
        "v8_ele_honed",
        "mid",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
        jewel_loadout=[cm_mid_10],
    )
    r_mid_15 = v7sim.eval_v7_build(
        mid_nodes,
        "v8_ele_honed",
        "mid",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
        jewel_loadout=[cm_mid_15],
    )
    assert r_mid_10 is not None and r_mid_15 is not None
    for res_k in ("fire", "cold", "light"):
        assert r_mid_10["res"][res_k] - r_mid_15["res"][res_k] == 5

    # Late enforces the hard 75% Ele Res gate under Zero Expedition Boons (-45%):
    # Late gear (123% raw Ele Res -> +3% headroom) + All Natural (58016, +5% All Ele Res -> +8% headroom):
    # -5% passes at 75/75/75, while -10% drops Fire Res to 73% (<75%) and is strictly rejected!
    late_res_base = opt._trim_base_leaves_for_disconnected(
        chase_nodes, len(chase_nodes) - (v7sim.STAGE_BUDGETS["late"] - 1), {"25809", "31683", "53779"}
    )
    assert late_res_base is not None
    late_res_nodes = [*late_res_base, "58016"]
    cm_late_ok = je.ControlledMetamorphosisJewel(ring_name="small", socket_nid="25809", all_ele_res_penalty=-5.0)
    cm_late_fail = je.ControlledMetamorphosisJewel(ring_name="small", socket_nid="25809", all_ele_res_penalty=-10.0)
    r_late_ok = v7sim.eval_v7_build(
        late_res_nodes,
        "v8_ele_honed",
        "late",
        "v8_late_eff2_cc2_vorana_ea2_rapid2",
        detailed=True,
        jewel_loadout=[cm_late_ok],
    )
    assert r_late_ok is not None
    assert (r_late_ok["res"]["fire"], r_late_ok["res"]["cold"], r_late_ok["res"]["light"]) == (75, 75, 75)
    assert (
        v7sim.eval_v7_build(
            late_res_nodes,
            "v8_ele_honed",
            "late",
            "v8_late_eff2_cc2_vorana_ea2_rapid2",
            detailed=True,
            jewel_loadout=[cm_late_fail],
        )
        is None
    )


# ---------------------------------------------------------------------------
# 3. Time-Lost Jewels: Greater + of Potency/Supremacy & Grand -25% Small Penalty
# ---------------------------------------------------------------------------


def test_time_lost_greater_potency_supremacy_and_grand_minus25_small_penalty(chase_default_empty_eval):
    chase_nodes, _ = _chase_base_and_sockets()
    res_empty = chase_default_empty_eval
    assert res_empty is not None
    chase_sup = res_empty["supports"]

    # Greater (Medium radius) Sapphire in socket 25809 (5 smalls + 2 notables: Silent Steps, Oath of the Brotherhood)
    # with of Potency (+24% small effect), of Supremacy (+24% notable effect), and Shimmering (+3% ES per small)
    g_es = je.TimeLostGrant(
        "energy_shield", 3.0, "prefix", "small", name="Shimmering", mod_family="EnergyShieldPercent"
    )
    tl_greater = je.TimeLostJewel(
        base_type="Sapphire",
        socket_nid="25809",
        radius_tier="medium",
        small_effect_pct=24.0,
        notable_effect_pct=24.0,
        small_grants=(g_es,),
    )
    res_greater = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        jewel_loadout=[tl_greater],
    )
    assert res_greater is not None
    assert res_greater["defenses"]["es"] > res_empty["defenses"]["es"]
    assert res_greater["offense"]["sustained_boss_dps"] > res_empty["offense"]["sustained_boss_dps"]
    geom = je.get_default_geometry()
    exp_sm_25809 = sum(
        1 for n in (geom.nodes_in_circle("25809", "medium") & set(chase_nodes)) if geom.is_small_passive(n)
    )
    exp_nt_25809 = sum(
        1
        for n in (geom.nodes_in_circle("25809", "medium") & set(chase_nodes))
        if v10.RAW_NODES.get(n, {}).get("isNotable")
    )
    tl_rep = res_greater["jewel_eval"]["time_lost"][0]
    assert tl_rep["small_count"] == exp_sm_25809 and tl_rep["notable_count"] == exp_nt_25809
    assert exp_sm_25809 >= 4 and exp_nt_25809 >= 1
    assert tl_rep["net_small_effect_pct"] == 24.0 and tl_rep["net_notable_effect_pct"] == 24.0

    # Grand (Large radius, -25% small passive effect penalty, 0% of Potency, 0 grants) in socket 53779
    # (5 genuine Small Passives in Large radius; selectable Attribute travel nodes 14262/14267 are excluded
    # per Keywords.txt:2708-2711 & CalcSetup.lua:394) MUST measurably reduce stats vs empty jewel loadout!
    tl_grand_pen = je.TimeLostJewel(
        base_type="Sapphire",
        socket_nid="53779",
        radius_tier="large",
        small_effect_pct=0.0,
        notable_effect_pct=0.0,
    )
    res_grand = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        jewel_loadout=[tl_grand_pen],
    )
    assert res_grand is not None
    assert res_grand["jewel_eval"]["time_lost"][0]["net_small_effect_pct"] == -25.0
    assert res_grand["jewel_eval"]["time_lost"][0]["small_count"] == 5
    assert (
        res_grand["offense"]["clear_uncond_dps"] < res_empty["offense"]["clear_uncond_dps"]
        or res_grand["offense"]["sustained_boss_dps"] < res_empty["offense"]["sustained_boss_dps"]
        or res_grand["defenses"]["es"] < res_empty["defenses"]["es"]
    )


# ---------------------------------------------------------------------------
# 4. Prism of Belief: +2/+3 Shadow Assault DPS & Tier Price Gating
# ---------------------------------------------------------------------------


def test_prism_of_belief_shadow_assault_dps_and_tier_gating(chase_default_empty_eval):
    v8 = _v8_nested()
    chase_nodes, _ = _chase_base_and_sockets()
    chase_sup = "v8_chase_eff2_cc2_vorana_ea2_rig2"
    late_sup = v8["late"].get("supports", "v8_late_eff2_cc2_vorana_ea2_rapid2")

    # Use Celestial Concoction + lavianga_roll_pct=50.0 so +3 Shadow Assault stays 0-OOM when isolating pure gem-level DPS scaling
    res_0 = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        lavianga_roll_pct=50.0,
        amulet_anoint="Celestial Concoction",
        jewel_loadout=[],
    )
    res_2 = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        lavianga_roll_pct=50.0,
        amulet_anoint="Celestial Concoction",
        jewel_loadout=[je.PrismOfBeliefJewel("Shadow Assault", 2, "31683")],
    )
    res_3 = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        lavianga_roll_pct=50.0,
        amulet_anoint="Celestial Concoction",
        jewel_loadout=[je.PrismOfBeliefJewel("Shadow Assault", 3, "31683")],
    )
    assert res_0 is not None and res_2 is not None and res_3 is not None
    assert res_2["offense"]["sa_lv"] == res_0["offense"]["sa_lv"] + 2
    assert res_3["offense"]["sa_lv"] == res_0["offense"]["sa_lv"] + 3
    assert (
        res_3["offense"]["sustained_boss_dps"]
        > res_2["offense"]["sustained_boss_dps"]
        > res_0["offense"]["sustained_boss_dps"]
    )

    # +3 Shadow Assault (68 Div) strictly REJECTED in Early (2 Div) and Mid (15 Div), ALLOWED in Late (75 Div) & Chase (400 Div)
    early_nodes_inv = [n for n in v8["early"]["nodes"] if n != "34473"]
    mid_nodes_inv = [n for n in v8["mid"]["nodes"] if n != "34473"]
    early_sock = next(n for n in sorted(early_nodes_inv, key=int) if n in v10.JEWEL_NODES)
    mid_sock = next(n for n in sorted(mid_nodes_inv, key=int) if n in v10.JEWEL_NODES)
    late_nodes_with_sock = list(v8["late"]["nodes"])
    late_sock = next((n for n in sorted(late_nodes_with_sock, key=int) if n in v10.JEWEL_NODES), None)
    if late_sock is None:
        late_nodes_with_sock = opt._trim_base_leaves_for_disconnected(
            chase_nodes, len(chase_nodes) - v7sim.STAGE_BUDGETS["late"], {"31683"}
        )
        assert late_nodes_with_sock is not None
        late_sock = "31683"
    p3_early = je.PrismOfBeliefJewel("Shadow Assault", 3, early_sock)
    p3_mid = je.PrismOfBeliefJewel("Shadow Assault", 3, mid_sock)
    p3_late = je.PrismOfBeliefJewel("Shadow Assault", 3, late_sock)
    assert (
        v7sim.eval_v7_build(
            early_nodes_inv, "v8_ele_early", "early", "v8_eff2_cc2_ea2_rapid2_ib2", jewel_loadout=[p3_early]
        )
        is None
    )
    assert (
        v7sim.eval_v7_build(mid_nodes_inv, "v8_ele_honed", "mid", "v8_eff2_cc2_ea2_rapid2_ib2", jewel_loadout=[p3_mid])
        is None
    )
    assert (
        v7sim.eval_v7_build(late_nodes_with_sock, "v8_ele_honed", "late", late_sup, jewel_loadout=[p3_late]) is not None
    )

    # +1 Shadow Assault (4 Div) rejected in Early (2 Div), allowed in Mid (15 Div)
    p1_e = je.PrismOfBeliefJewel("Shadow Assault", 1, early_sock)
    p1_m = je.PrismOfBeliefJewel("Shadow Assault", 1, mid_sock)
    assert (
        v7sim.eval_v7_build(
            early_nodes_inv, "v8_ele_early", "early", "v8_eff2_cc2_ea2_rapid2_ib2", jewel_loadout=[p1_e]
        )
        is None
    )
    assert (
        v7sim.eval_v7_build(mid_nodes_inv, "v8_ele_honed", "mid", "v8_eff2_cc2_ea2_rapid2_ib2", jewel_loadout=[p1_m])
        is not None
    )


# ---------------------------------------------------------------------------
# 5. Flesh Crucible: Keystone Mechanics + Multiplicative % less Penalties
# ---------------------------------------------------------------------------


def test_flesh_crucible_applies_keystone_and_multiplicative_less_penalties(chase_empty_eval):
    chase_nodes, _ = _chase_base_and_sockets()
    res_base = chase_empty_eval
    assert res_base is not None

    # Unmodeled/incomplete Flesh Crucible keystones MUST be rejected cleanly!
    for bad_ks in (
        "Iron Reflexes",
        "Oasis",
        "Pain Attunement",
        "Blood Magic",
        "Giant's Blood",
        "Glancing Blows",
        "Zealot's Oath",
    ):
        fc_bad = je.FleshCrucibleJewel(bad_ks, "less_ms", 12.0, "31683")
        assert (
            v7sim.eval_v7_build(
                chase_nodes,
                "v8_ele_honed",
                "chase",
                "v8_chase_cc2_vorana_ea2_rig2_ib2",
                detailed=True,
                jewel_loadout=[fc_bad],
            )
            is None
        ), f"Expected unmodeled Flesh Crucible keystone {bad_ks!r} to be rejected!"

    # Resolute Technique (supported: doubles Accuracy, 0% Crit) + 15% less Damage vs 10% less Damage -> DPS scales honestly!
    fc_rt_10 = je.FleshCrucibleJewel("Resolute Technique", "less_damage", 10.0, "31683")
    fc_rt_20 = je.FleshCrucibleJewel("Resolute Technique", "less_damage", 20.0, "31683")
    res_rt_10 = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        jewel_loadout=[fc_rt_10],
    )
    res_rt_20 = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        jewel_loadout=[fc_rt_20],
    )
    assert res_rt_10 is not None and res_rt_20 is not None
    assert "Resolute Technique" in res_rt_10["jewel_eval"]["active_keystones"]
    assert res_rt_20["clearing"]["clear_ambush_dmg"] == pytest.approx(
        res_rt_10["clearing"]["clear_ambush_dmg"] * (0.80 / 0.90), rel=1e-2
    )
    assert res_rt_20["offense"]["sustained_boss_dps"] < res_rt_10["offense"]["sustained_boss_dps"]

    # less_defences (20%) strictly slashes ES & EV and fails hard POOL_FLOORS when pool drops below 7000!
    ch = _v8_nested()["chase"]
    # Keep the baseline strictly on the threshold boundary [POOL_FLOORS["chase"], POOL_FLOORS["chase"] / 0.80)
    # so the 20% less Defences penalty ALWAYS crosses POOL_FLOORS["chase"] without failing the baseline check.
    chase_floor = float(v7sim.POOL_FLOORS["chase"])
    ch_real_nodes = list(ch["jewel_base_nodes"])
    if float(ch.get("defenses", {}).get("pool", 0.0)) >= chase_floor / 0.80:
        ch_real_nodes = [n for n in ch_real_nodes if n != "21336"]
    # Compare Flesh Crucible (20% less Defences) against the SAME remaining jewels (isolating the 0.80x multiplier
    # cleanly without conflating it with removing a defensive Megalomaniac like Enhanced Barrier + Patient Barrier!)
    fc_sock = next(
        (d["socket_nid"] for d in ch["jewel_loadout"] if d["family"] == "against_the_darkness"),
        next(
            (d["socket_nid"] for d in ch["jewel_loadout"] if d["family"] not in ("standard_rare", "megalomaniac")),
            ch["jewel_loadout"][-1]["socket_nid"],
        ),
    )
    ch_es_jws = [v7sim.deserialize_jewel(d) for d in ch["jewel_loadout"] if d["socket_nid"] != fc_sock]
    ch_vcfg = v7sim.V7_VARIANTS.get(ch["variant"], v7sim.V7_VARIANTS["v8_ele_honed"])
    ch_ext = inv_builder._extract_endgame_stage_kwargs(ch, "chase", ch_vcfg)
    ch_kw = {
        "amulet_anoint": ch.get("amulet_anoint", "Celestial Concoction"),
        "karui_lesson": ch.get("karui_lesson", "kaom"),
        "asc_overrides": ch.get("asc_overrides"),
        "use_solar_amulet": ch_ext["use_solar_amulet"],
        "amulet_mode": ch_ext["amulet_mode"],
        "ascendancy": ch_ext["ascendancy"],
        "asc_nodes_override": ch_ext["asc_nodes_override"],
        "weapon_base": ch_ext["weapon_base"],
        "oh_weapon_base": ch_ext["oh_weapon_base"],
        "weapon_style": ch_ext["weapon_style"],
        "extra_spirit_buff": ch_ext["extra_spirit_buff"],
        "gear_suffix_profile": ch_ext["gear_suffix_profile"],
        "rune_profile": ch_ext["rune_profile"],
        "mageblood_preset": ch_ext["mageblood_preset"],
        "herald_mode": ch_ext["herald_mode"],
        "use_wind_dancer": ch_ext["use_wind_dancer"],
        "use_ghost_dance": ch_ext["use_ghost_dance"],
        "clarity_tier": ch_ext["clarity_tier"],
        "precision_tier": ch_ext["precision_tier"],
        "use_her_decl": ch_ext["use_her_decl"],
        "use_cloak": ch_ext["use_cloak"],
        "sa_supports_override": ch_ext["sa_supports_override"],
        "utility_supports": ch_ext["utility_supports"],
        "travel_map_override": ch.get("travel_map"),
        "disconnected_nodes": ch.get("disconnected_nodes", ()),
    }
    res_base_def = v7sim.eval_v7_build(
        ch_real_nodes, ch["variant"], "chase", ch["supports"], detailed=True, jewel_loadout=ch_es_jws, **ch_kw
    )
    if res_base_def is not None and res_base_def["defenses"]["pool"] < chase_floor:
        # When Chase has only 2 sockets, replacing the ES Sapphire with Flesh Crucible leaves pool slightly
        # under 7000; add one legal +ES% notable so baseline sits cleanly inside [7000, 8750).
        es_nid = next(
            nid for nid, st in v7sim.V7_NODE_STATS.items() if nid not in ch_real_nodes and st.get("es_pct", 0.0) >= 15.0
        )
        ch_real_nodes = list(ch_real_nodes) + [es_nid]
        res_base_def = v7sim.eval_v7_build(
            ch_real_nodes, ch["variant"], "chase", ch["supports"], detailed=True, jewel_loadout=ch_es_jws, **ch_kw
        )
    assert res_base_def is not None and chase_floor <= res_base_def["defenses"]["pool"] < chase_floor / 0.80
    fc_def = je.FleshCrucibleJewel("Resolute Technique", "less_defences", 20.0, fc_sock)
    res_def = v7sim.eval_v7_build(
        ch_real_nodes,
        ch["variant"],
        "chase",
        ch["supports"],
        detailed=True,
        jewel_loadout=[*ch_es_jws, fc_def],
        **ch_kw,
    )
    assert res_def is not None
    assert res_def["defenses"]["es"] == pytest.approx(res_base_def["defenses"]["es"] * 0.80, rel=0.01)
    assert res_def["defenses"]["ev_static"] == pytest.approx(res_base_def["defenses"]["ev_static"] * 0.80, rel=0.01)
    assert res_def["defenses"]["pool"] < v7sim.POOL_FLOORS["chase"]
    # With enforce_pool_floor=True it MUST be hard-rejected!
    assert (
        v7sim.eval_v7_build(
            ch_real_nodes,
            ch["variant"],
            "chase",
            ch["supports"],
            enforce_pool_floor=True,
            jewel_loadout=[*ch_es_jws, fc_def],
            **ch_kw,
        )
        is None
    )

    # Chaos Inoculation sets Life == 1 and Chaos Res == 100
    fc_ci = je.FleshCrucibleJewel("Chaos Inoculation", "less_life", 15.0, "31683")
    res_ci = v7sim.eval_v7_build(
        chase_nodes, "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True, jewel_loadout=[fc_ci]
    )
    assert res_ci is not None
    assert res_ci["defenses"]["life"] == 1
    assert res_ci["res"]["chaos"] == 100

    # Mind Over Matter sets mom_pct == 100 and halves mana recovery rate
    fc_mom = je.FleshCrucibleJewel("Mind Over Matter", "less_damage", 10.0, "31683")
    res_mom = v7sim.eval_v7_build(
        chase_nodes, "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True, jewel_loadout=[fc_mom]
    )
    assert res_mom is not None
    # Alternating Current (23764) scales with dynamic shock uptime, which drops slightly under
    # MoM OOM + less_damage (0.966 -> 0.790), so rec_norm drops slightly below exact 0.50x.
    assert res_mom["sustain"]["rec_norm"] == pytest.approx(res_base["sustain"]["rec_norm"] * 0.50, rel=0.05)

    # less_spirit reduces spirit_avail multiplicatively (Chase 243 -> 194 >= 186; Late 227 -> 181 < 192 -> rejected!)
    fc_sp = je.FleshCrucibleJewel("Resolute Technique", "less_spirit", 20.0, "31683")
    res_sp_chase = v7sim.eval_v7_build(
        chase_nodes, "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True, jewel_loadout=[fc_sp]
    )
    assert res_sp_chase is not None
    assert res_sp_chase["spirit"]["avail"] == int(res_base["spirit"]["avail"] * 0.80)
    late_nodes = list(_v8_nested()["late"]["nodes"])
    fc_sp_heavy = je.FleshCrucibleJewel("Resolute Technique", "less_spirit", 35.0, "31683")
    assert (
        v7sim.eval_v7_build(
            late_nodes,
            "v8_ele_honed",
            "late",
            "v8_late_cc2_vorana_ea2_rapid2_ib2",
            detailed=True,
            jewel_loadout=[fc_sp_heavy],
        )
        is None
    )

    # less_ms MUST penalize move_speed_pct, clear_uncond_dps, AND score on a sustaining build (never zero-cost!)
    fc_ms_10 = je.FleshCrucibleJewel("Resolute Technique", "less_ms", 10.0, "31683")
    fc_ms_20 = je.FleshCrucibleJewel("Resolute Technique", "less_ms", 20.0, "31683")
    res_ms_10 = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        "v8_chase_eff2_cc2_vorana_ea2_rig2",
        detailed=True,
        jewel_loadout=[fc_ms_10],
    )
    res_ms_20 = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        "v8_chase_eff2_cc2_vorana_ea2_rig2",
        detailed=True,
        jewel_loadout=[fc_ms_20],
    )
    assert res_ms_10 is not None and res_ms_20 is not None
    assert (
        res_ms_20["offense"]["move_speed_pct"]
        < res_ms_10["offense"]["move_speed_pct"]
        < res_base["offense"]["move_speed_pct"]
    )
    assert res_ms_20["offense"]["clear_uncond_dps"] < res_ms_10["offense"]["clear_uncond_dps"]
    assert res_ms_20["score"] < res_ms_10["score"]


# ---------------------------------------------------------------------------
# 6. Megalomaniac: Deduplication by Canonical Node ID (Tree & Amulet Anoint)
# ---------------------------------------------------------------------------


def test_megalomaniac_deduplicates_already_allocated_notables_by_node_id(chase_default_empty_eval):
    chase_sup = "v8_chase_eff2_cc2_vorana_ea2_rig2"
    chase_nodes, _ = _chase_base_and_sockets()
    res_empty = chase_default_empty_eval
    assert res_empty is not None
    # Pick an anointable notable actually allocated on chase_nodes (tree-agnostic); Celestial Concoction is amulet anoint!
    alloc_notable_nid = next(
        n
        for n in chase_nodes
        if v10.RAW_NODES.get(n, {}).get("isNotable")
        and str(v10.RAW_NODES[n].get("name") or "") not in ("Celestial Concoction", "Patient Barrier")
        and v7sim._resolve_anoint_nid(str(v10.RAW_NODES[n].get("name") or "")) is not None
    )
    alloc_notable_name = str(v10.RAW_NODES[alloc_notable_nid]["name"])
    mg_dup = je.MegalomaniacJewel(notables=(alloc_notable_name, "Celestial Concoction"), socket_nid="31683")
    res_dup = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        jewel_loadout=[mg_dup],
        amulet_anoint="Celestial Concoction",
        enforce_jewel_obtainability=False,
    )
    assert res_dup is not None
    assert res_dup["jewel_eval"]["megalomaniac_granted"] == []
    assert set(res_dup["jewel_eval"]["megalomaniac_duplicates"]) == {alloc_notable_name, "Celestial Concoction"}
    assert res_dup["score"] == res_empty["score"]
    assert res_dup["defenses"]["es"] == res_empty["defenses"]["es"]

    # Adding an unallocated notable (Patient Barrier 62230) grants its stats while still deduplicating alloc_notable_nid!
    mg_mix = je.MegalomaniacJewel(notables=(alloc_notable_nid, "Patient Barrier"), socket_nid="31683")
    res_mix = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        jewel_loadout=[mg_mix],
        enforce_jewel_obtainability=False,
    )
    assert res_mix is not None
    assert res_mix["jewel_eval"]["megalomaniac_granted"] == ["Patient Barrier"]
    assert res_mix["jewel_eval"]["megalomaniac_duplicates"] == [alloc_notable_name]
    assert res_mix["defenses"]["es"] > res_empty["defenses"]["es"] + 300


# ---------------------------------------------------------------------------
# 7. Against the Darkness: Scales Strictly with Allocated Small/Notable Count
# ---------------------------------------------------------------------------


def test_against_the_darkness_scales_with_allocated_notable_and_small_counts():
    chase_nodes, _ = _chase_base_and_sockets()
    # Socket 25809 has 2 allocated notables & 3 smalls in Small (840.0) radius;
    # Socket 31683 has 1 allocated notable & 2 smalls in Small (840.0) radius!
    mods = (
        je.AgainstTheDarknessModRoll("notable_extra_cold", 4.0),
        je.AgainstTheDarknessModRoll("small_flat_life", 8.0),
    )
    res_31683 = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        jewel_loadout=[je.AgainstTheDarknessJewel(socket_nid="31683", mods=mods)],
    )
    res_25809 = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        jewel_loadout=[je.AgainstTheDarknessJewel(socket_nid="25809", mods=mods)],
    )
    assert res_31683 is not None and res_25809 is not None
    geom = je.get_default_geometry()
    exp_n1 = sum(
        1
        for n in (geom.nodes_in_circle("31683", "small") & set(chase_nodes))
        if v10.RAW_NODES.get(n, {}).get("isNotable")
    )
    exp_s1 = sum(1 for n in (geom.nodes_in_circle("31683", "small") & set(chase_nodes)) if geom.is_small_passive(n))
    exp_n2 = sum(
        1
        for n in (geom.nodes_in_circle("25809", "small") & set(chase_nodes))
        if v10.RAW_NODES.get(n, {}).get("isNotable")
    )
    exp_s2 = sum(1 for n in (geom.nodes_in_circle("25809", "small") & set(chase_nodes)) if geom.is_small_passive(n))
    rep_1 = res_31683["jewel_eval"]["against_the_darkness"][0]
    rep_2 = res_25809["jewel_eval"]["against_the_darkness"][0]
    assert rep_1["notable_count"] == exp_n1 and rep_1["small_count"] == exp_s1
    assert rep_2["notable_count"] == exp_n2 and rep_2["small_count"] == exp_s2
    assert exp_n2 > exp_n1 and exp_s2 > exp_s1
    assert rep_2["stat_totals"]["gain_extra_cold_pct"] == pytest.approx(4.0 * exp_n2)
    assert rep_1["stat_totals"]["gain_extra_cold_pct"] == pytest.approx(4.0 * exp_n1)
    assert res_25809["offense"]["sustained_boss_dps"] > res_31683["offense"]["sustained_boss_dps"]
    assert res_25809["defenses"]["life"] > res_31683["defenses"]["life"]


# ---------------------------------------------------------------------------
# 8. Heart of the Well: Exact 2P+2S Mods & Tier Price Gating
# ---------------------------------------------------------------------------


def test_heart_of_the_well_applies_2p_2s_mods_and_tier_price_gating(chase_default_empty_eval):
    v8 = _v8_nested()
    chase_nodes, _ = _chase_base_and_sockets()
    res_empty = chase_default_empty_eval
    assert res_empty is not None

    # 4-BiS Chase Heart of the Well (180 Div): attack_speed_presence (boss only!) + lightning_lucky + crit_multi + max_cold_res
    hotw_chase = je.HeartOfTheWellJewel(
        socket_nid="31683",
        prefixes=(
            je.HeartOfTheWellModRoll("attack_speed_presence", 8.0),
            je.HeartOfTheWellModRoll("lightning_lucky", 25.0),
        ),
        suffixes=(
            je.HeartOfTheWellModRoll("crit_damage_bonus", 12.0),
            je.HeartOfTheWellModRoll("max_cold_res", 1.0),
        ),
    )
    chase_sup = "v8_chase_eff2_cc2_vorana_ea2_rig2"
    res_hotw = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        jewel_loadout=[hotw_chase],
    )
    assert res_hotw is not None
    assert res_hotw["offense"]["sustained_boss_dps"] > res_empty["offense"]["sustained_boss_dps"] * 1.05
    assert res_hotw["res"]["cold"] == 76  # +1% Max Cold Res honored!
    # Boss-only attack_speed_presence must NOT leak into Clear APS!
    assert res_hotw["offense"]["aps"] == res_empty["offense"]["aps"]

    # 4-BiS (180 Div) strictly blocked in Early (2 Div), Mid (15 Div), and Late (75 Div)!
    for tier_k, vk_k, spk_k in (
        ("early", "v8_ele_early", "v8_eff2_cc2_ea2_rapid2_ib2"),
        ("mid", "v8_ele_honed", "v8_eff2_cc2_ea2_rapid2_ib2"),
        ("late", "v8_ele_honed", "v8_late_cc2_vorana_ea2_rapid2_ib2"),
    ):
        assert v7sim.eval_v7_build(v8[tier_k]["nodes"], vk_k, tier_k, spk_k, jewel_loadout=[hotw_chase]) is None

    # Limit: 1 enforced cleanly (two Heart of the Wells rejected!)
    hotw_dup = je.HeartOfTheWellJewel(
        socket_nid="53779",
        prefixes=hotw_chase.prefixes,
        suffixes=hotw_chase.suffixes,
    )
    assert (
        v7sim.eval_v7_build(
            chase_nodes,
            "v8_ele_honed",
            "chase",
            "v8_chase_cc2_vorana_ea2_rig2_ib2",
            jewel_loadout=[hotw_chase, hotw_dup],
        )
        is None
    )


# ---------------------------------------------------------------------------
# 9. Serialization Round-Trip & Backward Compatibility
# ---------------------------------------------------------------------------


def test_jewel_serialization_roundtrip_all_9_families():
    g_es = je.TimeLostGrant(
        "energy_shield", 3.0, "prefix", "small", name="Shimmering", mod_family="EnergyShieldPercent"
    )
    samples: list[je.Jewel] = [
        je.FromNothingJewel("Withering Disintegration", "31683"),
        je.ControlledMetamorphosisJewel(
            "large", "25809", -12.0, corrupt_implicit=je.CorruptImplicit("intelligence", 6.0)
        ),
        je.TimeLostJewel(
            "Sapphire", "53779", "medium", small_effect_pct=20.0, notable_effect_pct=22.0, small_grants=(g_es,)
        ),
        je.PrismOfBeliefJewel("Shadow Assault", 3, "31683"),
        je.FleshCrucibleJewel("Mind Over Matter", "less_ms", 12.0, "25809"),
        je.MegalomaniacJewel(("Patient Barrier", "Wild Storm"), "53779"),
        je.AgainstTheDarknessJewel(
            "25809",
            (
                je.AgainstTheDarknessModRoll("notable_extra_cold", 4.0),
                je.AgainstTheDarknessModRoll("small_flat_life", 8.0),
            ),
        ),
        je.HeartOfTheWellJewel(
            "31683",
            (je.HeartOfTheWellModRoll("extra_cold", 15.0), je.HeartOfTheWellModRoll("es_body_armour", 60.0)),
            (je.HeartOfTheWellModRoll("crit_damage_bonus", 12.0), je.HeartOfTheWellModRoll("attack_speed", 3.0)),
        ),
        je.StandardRareJewel("Sapphire", "53779", (je.RareJewelMod("es_pct", 16.0, "prefix", 0.7),)),
    ]
    for jw in samples:
        ser = v7sim.serialize_jewel(jw)
        roundtripped = v7sim.deserialize_jewel(json.loads(json.dumps(ser)))
        assert roundtripped == jw


# ---------------------------------------------------------------------------
# 10. Tier-Gated Optimizer (`optimize_invoker_jewels`) Across All 4 Tiers
# ---------------------------------------------------------------------------


def _slim_invoker_jewel_candidates(
    monkeypatch,
    *,
    per_family: int = 1,
    max_total_by_tier: dict[str, int] | None = None,
    prefer_cheapest: bool = False,
) -> None:
    """Keep up to ``per_family`` candidates per jewel family so optimizer tests stay fast while covering every family."""
    orig_gen = opt._generate_socket_jewel_candidates

    def _limited(t, sid, base_list, *, geom=None, amulet_anoint=None, **kw):
        cands = orig_gen(t, sid, base_list, geom=geom, amulet_anoint=amulet_anoint, **kw)
        if prefer_cheapest:
            g = geom if geom is not None else je.get_default_geometry()
            cands = sorted(
                cands,
                key=lambda item: (
                    0 if item[0].family == "standard_rare" else 1,
                    float(je.estimate_jewel_price_div(item[0], geom=g)),
                ),
            )
        counts: dict[str, int] = {}
        out = []
        cap = (max_total_by_tier or {}).get(t)
        for jw, disc in cands:
            n = counts.get(jw.family, 0)
            fam_lim = max(per_family, 4) if (jw.family == "standard_rare" and t == "mid") else per_family
            if n < fam_lim:
                counts[jw.family] = n + 1
                out.append((jw, disc))
                if cap is not None and len(out) >= cap:
                    break
        return out

    monkeypatch.setattr(opt, "_generate_socket_jewel_candidates", _limited)


@pytest.mark.parametrize("tier", ["early", "mid", "late", "chase"])
def test_optimize_invoker_jewels_respects_tier_caps_limit1_and_hard_gates(tier: str, monkeypatch):
    _slim_invoker_jewel_candidates(monkeypatch, per_family=1, max_total_by_tier={"late": 4, "chase": 2})
    v8 = _v8_nested()
    geom = je.get_default_geometry()
    budget = je.TIER_JEWEL_BUDGETS[tier]

    r_obj = v8[tier]
    vcfg = v7sim.V7_VARIANTS.get(r_obj["variant"], v7sim.V7_VARIANTS["v8_ele_honed"])
    kw = inv_builder._extract_endgame_stage_kwargs(r_obj, tier, vcfg)
    extra_kw = {
        k: v
        for k, v in opt._extra_jewel_opt_kwargs({**r_obj, **kw}).items()
        if k
        not in {
            "use_blink",
            "blink_support_mode",
            "use_blasphemy_curse",
            "blasphemy_curse",
            "use_mana_remnants",
            "mana_remnants_supports",
        }
    }
    out = opt.optimize_invoker_jewels(
        tier,
        r_obj.get("jewel_base_nodes") or r_obj["nodes"],
        variant_key=r_obj["variant"],
        sup_key=r_obj["supports"],
        amulet_anoint=r_obj.get("amulet_anoint", "Celestial Concoction"),
        karui_lesson=r_obj.get("karui_lesson", "kaom"),
        campaign_choices=r_obj.get("campaign_choices"),
        asc_overrides=r_obj.get("asc_overrides"),
        use_solar_amulet=kw["use_solar_amulet"],
        amulet_mode=kw["amulet_mode"],
        weapon_base=kw["weapon_base"],
        oh_weapon_base=kw.get("oh_weapon_base"),
        weapon_style=kw["weapon_style"],
        use_lavianga=True if tier == "chase" else kw["use_lavianga"],
        extra_spirit_buff=kw["extra_spirit_buff"],
        gear_suffix_profile=kw["gear_suffix_profile"],
        rune_profile=kw["rune_profile"],
        mageblood_preset=kw["mageblood_preset"],
        herald_mode=kw["herald_mode"],
        clear_skill_mode=kw["clear_skill_mode"],
        bon_supports_override=kw["bon_supports_override"],
        use_wind_dancer=kw["use_wind_dancer"],
        use_ghost_dance=kw["use_ghost_dance"],
        clarity_tier=kw["clarity_tier"],
        precision_tier=kw["precision_tier"],
        use_her_decl=kw["use_her_decl"],
        use_cloak=kw["use_cloak"],
        sa_supports_override=kw["sa_supports_override"],
        utility_supports=kw["utility_supports"],
        ee_support_profile=r_obj.get("ee_support_profile"),
        ee_quality=int(r_obj.get("ee_quality", 20)),
        utility_gem_lv_cap=kw["utility_gem_lv_cap"],
        shroud_gem_lv_cap=kw.get("shroud_gem_lv_cap"),
        use_blink=bool(kw.get("use_blink", False)),
        blink_support_mode=str(kw.get("blink_support_mode") or "none"),
        use_blasphemy_curse=bool(kw.get("use_blasphemy_curse", False)),
        blasphemy_curse=kw.get("blasphemy_curse"),
        use_mana_remnants=bool(kw.get("use_mana_remnants", False)),
        mana_remnants_supports=kw.get("mana_remnants_supports"),
        travel_map=r_obj.get("travel_map"),
        top_per_socket=2,
        top_joint_full_verify=2,
        **extra_kw,
    )
    loadout = out["winning_loadout"]
    disc = out["disconnected_nodes"]
    base = out["base_nodes"]
    res = out["eval_result"]

    # Hard price caps & validation
    assert out["total_price_div"] <= budget.max_total_div
    assert all(p <= budget.max_single_div for p in out["per_jewel_prices"])
    val = je.validate_jewel_loadout(
        loadout,
        tier,
        base,
        geom,
        disconnected_nodes=disc,
        meta_skills=v7sim.INVOKER_META_SKILLS,
        build_dump_stats=v7sim.INVOKER_BUILD_DUMP_STATS,
        good_notables=v7sim.INVOKER_GOOD_NOTABLES,
    )
    assert val.valid, f"{tier} invalid loadout: {val.errors}"

    # Limit: 1 unique rule & distinct allocated sockets
    unique_fams = [j.family for j in loadout if j.unique_limit == 1]
    assert len(unique_fams) == len(set(unique_fams))
    assert len({j.socket_nid for j in loadout}) == len(loadout)

    # Exact point budget & hard acceptance gate (0 OOM + Pool >= POOL_FLOORS)
    assert len(base) + len(disc) == len(v8[tier]["nodes"])
    assert len(base) + len(disc) <= v7sim.STAGE_BUDGETS[tier]
    assert opt.passes_hard_acceptance(res, tier)
    assert opt._endgame_rank_key(res, tier) >= (
        1,
        0,
        out["baseline_rare_score"],
    )

    # Early/Mid allow cheap off-meta uniques (From Nothing 1D, budget Megalomaniac/Time-Lost/Whispers Prism) and block Chase rolls!
    if tier == "early":
        assert "from_nothing" in out["family_best_preview"]
        assert out["family_best_preview"]["from_nothing"]["est_price_div"] <= 2.0
        assert all(not (isinstance(j, je.PrismOfBeliefJewel) and j.skill_name == "Shadow Assault") for j in loadout)
        if "prism_of_belief" in out["family_best_preview"]:
            assert out["family_best_preview"]["prism_of_belief"]["est_price_div"] <= 2.0
    if tier == "mid":
        assert "from_nothing" in out["family_best_preview"]
        assert all(not (isinstance(j, je.PrismOfBeliefJewel) and j.level_bonus >= 2) for j in loadout)


# ---------------------------------------------------------------------------
# 11. Builder & PoB2 XML Export of Unique / Time-Lost Jewels & Disconnected Nodes
# ---------------------------------------------------------------------------


def test_pob2_xml_and_build_json_export_for_unique_and_time_lost_jewels():
    geom = je.get_default_geometry()
    schema = json.loads(P.BUILD_SCHEMA_JSON.read_text())
    chase_sup = "v8_chase_eff2_cc2_vorana_ea2_rig2"
    chase_nodes, _ = _chase_base_and_sockets()
    trimmed_1 = [n for n in chase_nodes if n != "29306"] if "29306" in chase_nodes else _trim_chase(1)

    g_es = je.TimeLostGrant(
        "energy_shield", 3.0, "prefix", "small", name="Shimmering", mod_family="EnergyShieldPercent"
    )
    custom_jewels: list[je.Jewel] = [
        je.HeartOfTheWellJewel(
            socket_nid="25809",
            prefixes=(je.HeartOfTheWellModRoll("extra_cold", 15.0), je.HeartOfTheWellModRoll("es_body_armour", 60.0)),
            suffixes=(
                je.HeartOfTheWellModRoll("crit_damage_bonus", 12.0),
                je.HeartOfTheWellModRoll("attack_speed", 3.0),
            ),
        ),
        je.TimeLostJewel(
            base_type="Sapphire",
            socket_nid="31683",
            radius_tier="large",
            notable_effect_pct=24.0,
            small_grants=(g_es,),
        ),
        je.FromNothingJewel(keystone_name="Resonance", socket_nid="53779"),
    ]
    disc_nodes = ["29306"]  # Chakra of Thought in Resonance Small radius

    # Verify all 8 unique/Time-Lost families format cleanly via format_pob2_jewel
    all_8: list[je.Jewel] = [
        *custom_jewels,
        je.ControlledMetamorphosisJewel("large", "25809", -10.0),
        je.PrismOfBeliefJewel("Shadow Assault", 3, "31683"),
        je.FleshCrucibleJewel("Mind Over Matter", "less_ms", 12.0, "53779"),
        je.MegalomaniacJewel(("Patient Barrier", "Wild Storm"), "31683"),
        je.AgainstTheDarknessJewel(
            "25809",
            (
                je.AgainstTheDarknessModRoll("notable_extra_cold", 4.0),
                je.AgainstTheDarknessModRoll("notable_spirit", 8.0),
            ),
        ),
    ]
    for jw in all_8:
        txt = inv_builder.format_pob2_jewel(jw, geom=geom)
        assert "Rarity: " in txt and "Implicits: " in txt
    grand_txt = inv_builder.format_pob2_jewel(custom_jewels[1], geom=geom)
    assert "Upgrades Radius to Large" in grand_txt
    assert "Only affects Passives in Large Ring" not in grand_txt
    assert "25% reduced Effect of Small Passive Skills in Radius" in grand_txt
    greater_txt = inv_builder.format_pob2_jewel(
        je.TimeLostJewel("Sapphire", "31683", "medium", notable_effect_pct=20.0), geom=geom
    )
    assert "Upgrades Radius to Medium" in greater_txt
    assert "Only affects Passives in Medium Ring" not in greater_txt
    assert "Passives in Radius of Resonance" in inv_builder.format_pob2_jewel(custom_jewels[2], geom=geom)

    # Full PoB2 XML export check (<Sockets><Socket nodeId="..." itemId="..."/> + disconnected node in Spec nodes)
    chase_items = v7it.build_v7_dagger_loadout("chase", weapon_style="triple_ele")
    res_chase = v7sim.eval_v7_build(
        trimmed_1,
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        jewel_loadout=custom_jewels,
        disconnected_nodes=disc_nodes,
    )
    assert res_chase is not None
    tmap = {n: "int" for n in trimmed_1 if n in v10.ATTR_NODES}
    stages_data = [
        {
            "stage": 10,
            "name": "Invoker Dagger Chase",
            "fname": "Invoker_Dagger_Chase.build",
            "char_lv": 96,
            "asc_nodes": inv_builder.ASC_STAGES[8],
            "reg_nodes": trimmed_1,
            "disconnected_nodes": disc_nodes,
            "custom_jewels": custom_jewels,
            "travel_map": tmap,
            "sbar": inv_builder.stage_skill_bar(10, res_stage=res_chase),
            "attrs": (res_chase["attrs"]["str"], res_chase["attrs"]["dex"], res_chase["attrs"]["int"]),
        }
    ]
    xml_str = inv_builder.generate_pob2_xml(stages_data, chase_items, chase_items, chase_items, chase_items, res_chase)
    root = ET.fromstring(xml_str)

    items_by_id = {el.attrib["id"]: (el.text or "") for el in root.findall("./Items/Item")}
    sockets_el = root.findall("./Tree/Spec/Sockets/Socket")
    sock_map = {el.attrib["nodeId"]: el.attrib["itemId"] for el in sockets_el}
    assert set(sock_map.keys()) == {"25809", "31683", "53779"}
    assert "Heart of the Well" in items_by_id[sock_map["25809"]]
    assert "Grand Time-Lost Sapphire" in items_by_id[sock_map["31683"]]
    assert "From Nothing" in items_by_id[sock_map["53779"]]

    spec_nodes = set(root.find("./Tree/Spec").attrib["nodes"].split(","))
    assert "29306" in spec_nodes

    # In-game .build JSON export check (Draft 2020-12 schema valid!)
    passives_arr = inv_builder.build_stage_passives_with_jewels(
        trimmed_1,
        inv_builder.ASC_STAGES[8],
        tmap,
        custom_jewels,
        disconnected_nodes=disc_nodes,
        geom=geom,
    )
    doc = {
        "name": "Invoker Dagger Chase",
        "author": "Test",
        "description": "Test export",
        "ascendancy": "Monk2",
        "passives": passives_arr,
        "skills": [],
        "inventory_slots": inv_builder.stage_gear_slots(10, chase_items, chase_items, chase_items, chase_items),
    }
    jsonschema.validate(doc, schema)
    by_pid = {p["id"]: p for p in passives_arr}
    assert by_pid[v10.RAW_NODES["25809"]["id"]]["unique_name"] == "Heart of the Well"
    assert by_pid[v10.RAW_NODES["53779"]["id"]]["unique_name"] == "From Nothing"
    assert "Resonance" in by_pid[v10.RAW_NODES["29306"]["id"]]["additional_text"]


# ---------------------------------------------------------------------------
# 12. Review-Fix Regression Tests (Findings #1-#7)
# ---------------------------------------------------------------------------


def test_barbaric_strength_mana_cost_increase_parsed_and_enforced():
    # Finding #1: "% increased Mana Cost of Skills" MUST be parsed and applied before sustain checks!
    assert v10.NODE_STATS["50562"]["mana_cost_inc"] == 10.0  # Barbaric Strength
    assert v10.NODE_STATS["3567"]["mana_cost_inc"] == 10.0  # Raw Mana
    assert v10.NODE_STATS["10295"]["mana_cost_inc"] == 15.0  # Overzealous

    v8 = _v8_nested()
    # Part 1: Isolated Late Megalomaniac test (use deterministic 118-node Late tree if shipped Late has 0 sockets).
    late_cfg = v8["late"]
    late_nodes = list(late_cfg["nodes"])
    late_socks = sorted([n for n in late_nodes if n in v10.JEWEL_NODES], key=int)
    if late_socks:
        late_test_sock = late_socks[0]
    else:
        chase_seed, _ = _chase_base_and_sockets()
        late_nodes = opt._trim_base_leaves_for_disconnected(
            chase_seed, len(chase_seed) - v7sim.STAGE_BUDGETS["late"], {"25809", "31683", "53779"}
        )
        assert late_nodes is not None
        late_test_sock = "25809"
    late_sup = "v8_late_eff2_cc2_vorana_ea2_rapid2"
    res_base = v7sim.eval_v7_build(
        late_nodes,
        "v8_ele_honed",
        "late",
        late_sup,
        detailed=True,
        jewel_loadout=[],
        enforce_pool_floor=False,
    )
    mg_barbaric = je.MegalomaniacJewel(notables=("Barbaric Strength", "Patient Barrier"), socket_nid=late_test_sock)
    res_barb = v7sim.eval_v7_build(
        late_nodes,
        "v8_ele_honed",
        "late",
        late_sup,
        detailed=True,
        jewel_loadout=[mg_barbaric],
        enforce_jewel_obtainability=False,
        enforce_pool_floor=False,
    )
    assert res_base is not None and res_barb is not None
    # +10% increased Mana Cost raises Shadow Assault mana cost AND peak steady-state mana/sec
    # (normal-phase spend/s can stay flat when Eclipse absorbs the extra spend rate, so check max across phases).
    assert res_barb["sustain"]["sa_cost"] > res_base["sustain"]["sa_cost"]
    assert (
        max(res_barb["sustain"]["mana_cost_norm"], res_barb["sustain"]["mana_cost_ecl"])
        > max(res_base["sustain"]["mana_cost_norm"], res_base["sustain"]["mana_cost_ecl"]) * 1.01
    )
    # Part 2: Verify Barbaric Strength's +10% mana cost on a shipped endgame build with an allocated socket under 75% Lavianga.
    ship_tier = next(
        tk
        for tk in ("late", "chase")
        if any(n in v10.JEWEL_NODES for n in v8[tk].get("jewel_base_nodes", v8[tk]["nodes"]))
    )
    ship_cfg = v8[ship_tier]
    ship_nodes = list(ship_cfg.get("jewel_base_nodes") or ship_cfg["nodes"])
    ship_sock = next(n for n in sorted(ship_nodes, key=int) if n in v10.JEWEL_NODES)
    alloc_dup_notable = next(
        v10.RAW_NODES[n]["name"]
        for n in ship_nodes
        if v10.RAW_NODES.get(n, {}).get("isNotable")
        and v10.RAW_NODES[n].get("name") in je.get_default_geometry().notable_name_to_nids
    )
    ship_jws = [v7sim.deserialize_jewel(d) for d in ship_cfg["jewel_loadout"]]
    other_ship_jws = [j for j in ship_jws if j.socket_nid != ship_sock]
    _, ship_canon_kw = opt._canonical_endgame_eval_kwargs(
        ship_cfg, ship_tier, travel_map=ship_cfg.get("travel_map"), detailed=True, skip_diagnostics=True
    )
    ship_kw = {
        **ship_canon_kw,
        "enforce_jewel_tier_budget": False,
        "enforce_jewel_obtainability": False,
        "lavianga_roll_pct": 75.0,
    }
    ship_kw.pop("jewel_loadout", None)
    ship_kw.pop("variant_key", None)
    ship_kw.pop("tier", None)
    ship_kw.pop("sup_key", None)
    ship_kw.pop("detailed", None)
    res_marg_base = v7sim.eval_v7_build(
        ship_nodes,
        ship_cfg["variant"],
        ship_tier,
        ship_cfg["supports"],
        detailed=True,
        jewel_loadout=[
            *other_ship_jws,
            je.MegalomaniacJewel(notables=(alloc_dup_notable, "Enhanced Barrier"), socket_nid=ship_sock),
        ],
        **ship_kw,
    )
    res_marg_barb = v7sim.eval_v7_build(
        ship_nodes,
        ship_cfg["variant"],
        ship_tier,
        ship_cfg["supports"],
        detailed=True,
        jewel_loadout=[
            *other_ship_jws,
            je.MegalomaniacJewel(notables=("Barbaric Strength", "Enhanced Barrier"), socket_nid=ship_sock),
        ],
        **ship_kw,
    )
    assert res_marg_barb is not None and res_marg_base is not None
    assert res_marg_barb["sustain"]["sa_cost"] > res_marg_base["sustain"]["sa_cost"]
    assert max(res_marg_barb["sustain"]["mana_cost_norm"], res_marg_barb["sustain"]["mana_cost_ecl"]) > max(
        res_marg_base["sustain"]["mana_cost_norm"], res_marg_base["sustain"]["mana_cost_ecl"]
    )
    assert res_marg_base["sustain"]["oom_events"] == 0
    assert opt.passes_hard_acceptance(res_marg_base, ship_tier)


def test_limit1_never_bypassed_when_tier_budget_disabled_and_fallback_hardened(monkeypatch):
    # Finding #4: enforce_jewel_tier_budget=False MUST ONLY exempt price-cap errors, NEVER Limit: 1!
    v8 = _v8_nested()
    chase_nodes = list(v8["chase"]["nodes"])
    p3_a = je.PrismOfBeliefJewel("Shadow Assault", 3, "31683")
    p3_b = je.PrismOfBeliefJewel("Shadow Assault", 3, "53779")
    assert (
        v7sim.eval_v7_build(
            chase_nodes,
            "v8_ele_honed",
            "chase",
            "v8_chase_cc2_vorana_ea2_rig2_ib2",
            detailed=True,
            jewel_loadout=[p3_a, p3_b],
            enforce_jewel_tier_budget=False,
        )
        is None
    )

    # Single +3 Shadow Assault in Early: rejected with budget enforced, allowed when budget enforcement disabled.
    early_nodes = [n for n in v8["early"]["nodes"] if n != "34473"]
    early_sock = next(n for n in sorted(early_nodes, key=int) if n in v10.JEWEL_NODES)
    p3_e = je.PrismOfBeliefJewel("Shadow Assault", 3, early_sock)
    assert (
        v7sim.eval_v7_build(
            early_nodes,
            "v8_ele_early",
            "early",
            "v8_eff2_cc2_ea2_rapid2_ib2",
            detailed=True,
            jewel_loadout=[p3_e],
            enforce_jewel_tier_budget=True,
        )
        is None
    )
    assert (
        v7sim.eval_v7_build(
            early_nodes,
            "v8_ele_early",
            "early",
            "v8_eff2_cc2_ea2_rapid2_ib2",
            detailed=True,
            jewel_loadout=[p3_e],
            enforce_jewel_tier_budget=False,
        )
        is not None
    )

    # Hardened fallback: optimize_invoker_jewels MUST raise RuntimeError if no legal loadout passes hard acceptance!
    monkeypatch.setattr(opt, "passes_hard_acceptance", lambda res, tier: False)
    with pytest.raises(RuntimeError, match="No legal jewel loadout passed hard acceptance"):
        opt.optimize_invoker_jewels("early", early_nodes, top_per_socket=2, top_joint_full_verify=2)


def test_prism_of_belief_early_whispers_and_all_supported_skills_no_keyerror():
    # Finding #6: +1 Whispers of the Damned (0.8 Div, Early legal) must NOT crash with KeyError: 18!
    v8 = _v8_nested()
    early_nodes = [n for n in v8["early"]["nodes"] if n != "34473"]
    res_base = v7sim.eval_v7_build(
        early_nodes, "v8_ele_early", "early", "v8_eff2_cc2_ea2_rapid2_ib2", detailed=True, jewel_loadout=[]
    )
    early_sock = next(n for n in sorted(early_nodes, key=int) if n in v10.JEWEL_NODES)
    p1_whisp = je.PrismOfBeliefJewel("Whispers of the Damned", 1, early_sock)
    res_whisp = v7sim.eval_v7_build(
        early_nodes, "v8_ele_early", "early", "v8_eff2_cc2_ea2_rapid2_ib2", detailed=True, jewel_loadout=[p1_whisp]
    )
    assert res_base is not None and res_whisp is not None
    assert res_whisp["offense"]["opener_ecl_burst_dps"] > res_base["offense"]["opener_ecl_burst_dps"]

    # Verify +1/+2/+3 across Eclipse, Grim Bargain, Shroud, and Whispers never raises KeyError in any tier!
    for sk_nm in ("Whispers of the Damned", "Eclipse", "Grim Bargain", "Shroud"):
        for lv_b in (1, 2, 3):
            res_sk = v7sim.eval_v7_build(
                early_nodes,
                "v8_ele_early",
                "early",
                "v8_eff2_cc2_ea2_rapid2_ib2",
                detailed=True,
                jewel_loadout=[je.PrismOfBeliefJewel(sk_nm, lv_b, early_sock)],
                enforce_jewel_tier_budget=False,
            )
            assert res_sk is not None


def test_time_lost_travel_scaling_cast_speed_and_emerald_bounds():
    # Finding #7: Time-Lost small passive effect scales selected travel attribute nodes inside socket radius!
    chase_nodes, _ = _chase_base_and_sockets()
    geom = je.get_default_geometry()
    # Socket 53779 Medium radius contains 1 allocated ATTR_NODE (14267); Large radius contains 2 (14262, 14267)
    in_med = geom.nodes_in_circle("53779", "medium")
    in_large = geom.nodes_in_circle("53779", "large")
    attr_in_med = [n for n in chase_nodes if n in in_med and n in v10.ATTR_NODES]
    attr_in_large = [n for n in chase_nodes if n in in_large and n in v10.ATTR_NODES]
    assert len(attr_in_med) >= 1 and len(attr_in_large) >= 2

    # Assign all travel nodes inside 53779 Large radius to "int", preserving the base split
    res_empty = v7sim.eval_v7_build(
        chase_nodes, "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True, jewel_loadout=[]
    )
    assert res_empty is not None
    base_split = tuple(res_empty["attrs"]["split"])
    tmap = v7sim.default_travel_map(chase_nodes, base_split)
    outside_ints = [n for n, ch in tmap.items() if ch == "int" and n not in in_large]
    for nid in attr_in_large:
        if tmap[nid] != "int" and outside_ints:
            other = outside_ints.pop()
            tmap[other] = tmap[nid]
            tmap[nid] = "int"

    tl_pot = je.TimeLostJewel("Sapphire", "53779", "medium", small_effect_pct=24.0)
    tl_grand = je.TimeLostJewel("Sapphire", "53779", "large", small_effect_pct=0.0)
    res_tl_empty = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        attr_split_override=base_split,
        travel_map=tmap,
        jewel_loadout=[],
    )
    res_tl_pot = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        attr_split_override=base_split,
        travel_map=tmap,
        jewel_loadout=[tl_pot],
    )
    res_tl_grand = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        attr_split_override=base_split,
        travel_map=tmap,
        jewel_loadout=[tl_grand],
    )
    assert res_tl_empty is not None and res_tl_pot is not None and res_tl_grand is not None
    # Per PoE2 1.0 Keywords.txt:2708-2711 & PoB2 CalcSetup.lua:225-231, 394:
    # selectable Attribute travel nodes (14262, 14267) are NOT Small Passive Skills, so neither
    # +24% Potency nor Grand -25% may alter their selected +5 Int, while genuine Small Passives
    # in Large radius (5 nodes) ARE scaled!
    assert res_tl_pot["attrs"]["int"] == res_tl_empty["attrs"]["int"]
    assert res_tl_grand["attrs"]["int"] == res_tl_empty["attrs"]["int"]
    assert res_tl_grand["jewel_eval"]["time_lost"][0]["small_count"] == 5
    assert (
        res_tl_grand["offense"]["clear_uncond_dps"] < res_tl_empty["offense"]["clear_uncond_dps"]
        or res_tl_grand["offense"]["sustained_boss_dps"] < res_tl_empty["offense"]["sustained_boss_dps"]
        or res_tl_grand["defenses"]["es"] < res_tl_empty["defenses"]["es"]
    )
    # Shared compute_build_stage_attrs MUST match eval_v7_build 1-to-1 for both +24% and Grand -25%!
    g_chase = v7sim.V7_GEAR_CACHE_NO_JEWELS[("chase", "v8_ele_honed")]
    for tl_jw, r_tl in ((tl_pot, res_tl_pot), (tl_grand, res_tl_grand)):
        shared_attrs = v7sim.compute_build_stage_attrs(
            chase_nodes,
            (),
            tmap,
            (int(g_chase["flat_str"]), int(g_chase["flat_dex"]), int(g_chase["flat_int"])),
            custom_jewels=[tl_jw],
        )
        assert shared_attrs == (r_tl["attrs"]["str"], r_tl["attrs"]["dex"], r_tl["attrs"]["int"])

    # Heart of the Well cast_speed speeds up Whispers/Eclipse cast times, lowering prepared-opener boss TTK
    chase_sup = _v8_nested()["chase"].get("supports", "v8_chase_eff2_cc2_vorana_ea2_rig2")
    hotw_cs = je.HeartOfTheWellJewel(
        socket_nid="31683",
        prefixes=(je.HeartOfTheWellModRoll("extra_cold", 10.0), je.HeartOfTheWellModRoll("mana_cost_efficiency", 10.0)),
        suffixes=(je.HeartOfTheWellModRoll("cast_speed", 3.0), je.HeartOfTheWellModRoll("stun_threshold", 8.0)),
    )
    hotw_no_cs = je.HeartOfTheWellJewel(
        socket_nid="31683",
        prefixes=(je.HeartOfTheWellModRoll("extra_cold", 10.0), je.HeartOfTheWellModRoll("mana_cost_efficiency", 10.0)),
        suffixes=(
            je.HeartOfTheWellModRoll("ele_ailment_threshold", 10.0),
            je.HeartOfTheWellModRoll("stun_threshold", 8.0),
        ),
    )
    r_cs = v7sim.eval_v7_build(chase_nodes, "v8_ele_honed", "chase", chase_sup, detailed=True, jewel_loadout=[hotw_cs])
    r_nocs = v7sim.eval_v7_build(
        chase_nodes,
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        jewel_loadout=[hotw_no_cs],
    )
    assert r_cs is not None and r_nocs is not None
    # Faster Whispers + Eclipse cast times strictly lower prepared-opener boss TTK!
    assert r_cs["offense"]["ttk_arbiter_5m"] < r_nocs["offense"]["ttk_arbiter_5m"]
    assert r_cs["offense"]["ttk_uber_22m"] < r_nocs["offense"]["ttk_uber_22m"]

    # All generated Standard Rare Emerald candidates MUST respect Emerald.json max Attack Speed <= 4.0%!
    v8 = _v8_nested()
    for tier_k in ("early", "mid", "late", "chase"):
        cands = opt._generate_socket_jewel_candidates(tier_k, "31683", v8[tier_k]["nodes"], geom)
        for jw, _ in cands:
            if isinstance(jw, je.StandardRareJewel) and jw.base_type == "Emerald":
                for mod in jw.mods:
                    if mod.stat_key == "attack_speed":
                        assert 2.0 <= mod.value <= 4.0, f"Illegal Emerald attack_speed {mod.value} in {tier_k}"


def test_sequential_nesting_and_builder_main_end_to_end_custom_jewels(tmp_path, monkeypatch):
    # Findings #2 & #3: Sequential Early -> Mid -> Late -> Chase 0-respec nesting + real builder.main() export!
    import sys

    _slim_invoker_jewel_candidates(
        monkeypatch, per_family=1, max_total_by_tier={"late": 3, "chase": 2}, prefer_cheapest=True
    )
    v8_orig = json.loads(P.INVOKER_RESULTS_JSON.read_text())
    v8_copy = json.loads(json.dumps(v8_orig))
    nested = v8_copy["v8_2_nested"]
    camp6 = set(nested["campaign_nodes"]["6"])

    # Run sequential protected optimization Early -> Mid -> Late -> Chase respecting PoE2 1.0 respec policy
    from sebbuild_poe2.core import validators as val

    id2nid_all = {v["id"]: k for k, v in v10.RAW_NODES.items() if "id" in v}
    lbl2attr = {
        "Select Strength (+5 Str)": "str",
        "Select Dexterity (+5 Dex)": "dex",
        "Select Intelligence (+5 Int)": "int",
    }
    shipped_stage_files = {
        "early": "Invoker_Dagger_Early_Endgame.build",
        "mid": "Invoker_Dagger_Mid_Endgame.build",
        "late": "Invoker_Dagger_Late_Endgame.build",
        "chase": "Invoker_Dagger_Chase.build",
    }
    prev_base: set[str] = set(camp6)
    prev_disc: set[str] = set()
    for tier_k in ("early", "mid", "late", "chase"):
        r_obj = nested[tier_k]
        if tier_k == "chase":
            # Slim synthetic jewel pool (2 cheapest jewels) lowers clear damage/leech;
            # keep Shroud at raw Lv1 so the synthetic end-to-end build stays OOM-free.
            r_obj["shroud_gem_lv_cap"] = 1
        prot = (prev_base & set(r_obj["nodes"])) if tier_k in ("early", "mid") else set()
        req_disc = prev_disc if tier_k in ("early", "mid") else set()
        ship_doc = json.loads((P.INVOKER_STAGES_DIR / shipped_stage_files[tier_k]).read_text())
        ship_tmap = {
            id2nid_all[p["id"]]: lbl2attr[p["additional_text"]]
            for p in ship_doc["passives"]
            if p.get("additional_text") in lbl2attr
        }
        r_vcfg = v7sim.V7_VARIANTS.get(r_obj["variant"], v7sim.V7_VARIANTS["v8_ele_honed"])
        r_kw = inv_builder._extract_endgame_stage_kwargs(r_obj, tier_k, r_vcfg)
        _cur_aud = inv_builder.audit_stage_budget_from_record(tier_k, r_obj, travel_map=ship_tmap)
        _targ = _cur_aud.get("target_whole_build_div")
        _prov = _cur_aud.get("provisional_whole_build_ceiling_div")
        _mod = float(_cur_aud.get("modeled_total_div") or 0.0)
        _max_jw_div = max(0.0, (_targ - _prov) + _mod) if (_targ is not None and _prov is not None) else None
        r_extra_kw = {
            k: v
            for k, v in opt._extra_jewel_opt_kwargs({**r_obj, **r_kw}).items()
            if k
            not in {
                "use_blink",
                "blink_support_mode",
                "use_blasphemy_curse",
                "blasphemy_curse",
                "use_mana_remnants",
                "mana_remnants_supports",
            }
        }
        jopt = opt.optimize_invoker_jewels(
            tier_k,
            r_obj.get("jewel_base_nodes") or r_obj["nodes"],
            variant_key=r_obj["variant"],
            sup_key=r_obj["supports"],
            amulet_anoint=r_obj.get("amulet_anoint", "Celestial Concoction"),
            karui_lesson=r_obj.get("karui_lesson", "kaom"),
            campaign_choices=r_obj.get("campaign_choices"),
            asc_overrides=r_obj.get("asc_overrides"),
            use_solar_amulet=r_kw["use_solar_amulet"],
            amulet_mode=r_kw["amulet_mode"],
            weapon_base=r_kw["weapon_base"],
            oh_weapon_base=r_kw.get("oh_weapon_base"),
            weapon_style=r_kw["weapon_style"],
            extra_spirit_buff=r_kw["extra_spirit_buff"],
            gear_suffix_profile=r_kw["gear_suffix_profile"],
            rune_profile=r_kw["rune_profile"],
            mageblood_preset=r_kw["mageblood_preset"],
            herald_mode=r_kw["herald_mode"],
            use_wind_dancer=r_kw["use_wind_dancer"],
            use_ghost_dance=r_kw["use_ghost_dance"],
            clarity_tier=r_kw["clarity_tier"],
            use_lavianga=r_kw["use_lavianga"],
            precision_tier=r_kw["precision_tier"],
            use_her_decl=r_kw["use_her_decl"],
            use_cloak=r_kw["use_cloak"],
            sa_supports_override=r_kw["sa_supports_override"],
            utility_supports=r_kw["utility_supports"],
            utility_gem_lv_cap=r_kw["utility_gem_lv_cap"],
            shroud_gem_lv_cap=r_kw.get("shroud_gem_lv_cap"),
            clear_skill_mode=r_kw["clear_skill_mode"],
            bon_supports_override=r_kw["bon_supports_override"],
            bon_quality=r_kw["bon_quality"],
            ee_support_profile=r_obj.get("ee_support_profile"),
            ee_quality=int(r_obj.get("ee_quality", 20)),
            use_blink=bool(r_kw.get("use_blink", False)),
            blink_support_mode=str(r_kw.get("blink_support_mode") or "none"),
            use_blasphemy_curse=bool(r_kw.get("use_blasphemy_curse", False)),
            blasphemy_curse=r_kw.get("blasphemy_curse"),
            use_mana_remnants=bool(r_kw.get("use_mana_remnants", False)),
            mana_remnants_supports=r_kw.get("mana_remnants_supports"),
            travel_map=ship_tmap,
            top_per_socket=2,
            top_joint_full_verify=2,
            protected_nodes=prot,
            required_disconnected_nodes=req_disc,
            max_jewel_total_div=_max_jw_div,
            **r_extra_kw,
        )
        if _max_jw_div is not None and float(jopt.get("total_price_div", 0.0)) > _max_jw_div + 1e-6:
            raise AssertionError(
                f"{tier_k} jewel optimizer exceeded budget {_max_jw_div:.4f} Div: {jopt.get('total_price_div')}"
            )
        r_obj["jewel_loadout"] = jopt["serialized_loadout"]
        r_obj["jewel_base_nodes"] = jopt["base_nodes"]
        r_obj["disconnected_nodes"] = jopt["disconnected_nodes"]
        r_obj["nodes"] = sorted({*jopt["base_nodes"], *jopt["disconnected_nodes"]}, key=int)
        prev_base = set(r_obj["jewel_base_nodes"])
        prev_disc = set(r_obj["disconnected_nodes"])

    # Also ensure Chase exercises a jewel with flat/pct attrs + Time-Lost + disconnected notable if optimizer picked none:
    # (The sequential run already puts real optimized jewels in Early/Mid/Late/Chase; verify builder.main() runs cleanly!)
    custom_res_json = tmp_path / "invoker_v7_results.json"
    custom_res_json.write_text(json.dumps(v8_copy, indent=2) + "\n")
    stages_dir = tmp_path / "stages"
    pob_dir = tmp_path / "pob2"
    out_root = tmp_path / "root"
    out_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(inv_builder, "RES_JSON", custom_res_json)
    monkeypatch.setattr(inv_builder, "STAGES_DIR", stages_dir)
    monkeypatch.setattr(inv_builder, "POB_DIR", pob_dir)
    monkeypatch.setattr(inv_builder, "OUT_ROOT", out_root)
    monkeypatch.setattr(
        inv_builder.ehp_gate,
        "verify_export_pob_ehp_gate",
        lambda *_a, **_kw: {"late": 20000.0, "chase": 22000.0},
    )
    monkeypatch.setattr(sys, "argv", ["builder", "--no-upload"])
    from sebbuild_poe2.invoker import budget as _inv_bud

    monkeypatch.setitem(_inv_bud.WHOLE_BUILD_BUDGET_TARGETS_DIV, "early", 10.0)
    monkeypatch.setitem(_inv_bud.WHOLE_BUILD_BUDGET_TARGETS_DIV, "mid", 12.0)

    # Run the REAL builder.main() end-to-end (must hit ZERO attr mismatch, ZERO nesting violation, valid schema & XML!)
    inv_builder.main()

    schema = json.loads(P.BUILD_SCHEMA_JSON.read_text())
    stage_files = [
        "Invoker_Dagger_Act_1.build",
        "Invoker_Dagger_Act_2.build",
        "Invoker_Dagger_Act_3.build",
        "Invoker_Dagger_Act_4.build",
        "Invoker_Dagger_Act_5.build",
        "Invoker_Dagger_Act_6.build",
        "Invoker_Dagger_Early_Endgame.build",
        "Invoker_Dagger_Mid_Endgame.build",
        "Invoker_Dagger_Late_Endgame.build",
        "Invoker_Dagger_Chase.build",
    ]
    id2nid = {v["id"]: k for k, v in v10.RAW_NODES.items() if "id" in v}
    asc_ids = {v["id"] for v in v10.RAW_NODES.values() if str(v.get("id") or "").startswith("Ascendancy")}
    stage_canon = ["Act 1", "Act 2", "Act 3", "Act 4", "Act 5", "Act 6", "Early", "Mid", "Late", "Chase"]
    snaps: list[val.StageTreeSnapshot] = []
    for st_name, fn in zip(stage_canon, stage_files, strict=True):
        doc = json.loads((stages_dir / fn).read_text())
        jsonschema.validate(doc, schema)
        reg_entries = [p for p in doc["passives"] if p["id"] not in asc_ids]
        ws1_s = frozenset(id2nid[p["id"]] for p in reg_entries if p.get("weapon_set") == 1)
        ws2_s = frozenset(id2nid[p["id"]] for p in reg_entries if p.get("weapon_set") == 2)
        shared_s = frozenset(id2nid[p["id"]] for p in reg_entries if p.get("weapon_set") not in (1, 2))
        reg = shared_s | ws2_s
        tmap_s = {
            id2nid[p["id"]]: lbl2attr[p["additional_text"]]
            for p in doc["passives"]
            if p.get("additional_text") in lbl2attr
        }
        disc_s = frozenset(str(x) for x in (nested.get(st_name.lower(), {}).get("disconnected_nodes") or ()))
        snaps.append(
            val.StageTreeSnapshot(
                stage=st_name,
                allocated_nodes=reg,
                travel_attrs=tmap_s,
                disconnected_nodes=disc_s,
                ws1_nodes=ws1_s if ws1_s else None,
                ws2_nodes=ws2_s if ws2_s else None,
            )
        )
    prog_errs = val.validate_stage_progression(snaps, tree_graph=v10.TREE_GRAPH, allow_disconnected_nodes=True)
    assert not prog_errs, f"Exported custom jewels broke stage progression policy: {prog_errs}"

    xml_root = ET.fromstring((pob_dir / "invoker.xml").read_text())
    chase_spec = xml_root.findall("./Tree/Spec")[-1]
    chase_socks = {el.attrib["nodeId"]: el.attrib["itemId"] for el in chase_spec.findall("./Sockets/Socket")}
    exp_chase_socks = {j["socket_nid"] for j in nested["chase"]["jewel_loadout"]}
    assert set(chase_socks.keys()) == exp_chase_socks
    # Ensure Time-Lost XML never uses annular ring wording
    xml_raw = (pob_dir / "invoker.xml").read_text()
    assert "Only affects Passives in Medium Ring" not in xml_raw
    assert "Only affects Passives in Large Ring" not in xml_raw


def test_builder_main_end_to_end_with_disconnected_from_nothing_node(tmp_path, monkeypatch):
    # Round-2 Blocker #1: prove builder.main() validates & exports custom loadouts WITH disconnected nodes!
    import sys

    v8_orig = json.loads(P.INVOKER_RESULTS_JSON.read_text())
    v8_copy = json.loads(json.dumps(v8_orig))
    nested = v8_copy["v8_2_nested"]
    chase_nodes = list(nested["chase"]["nodes"])

    # Trim 1 non-ES Chase-only leaf while protecting Chase's allocated sockets -> 120 connected base nodes (+1 disconnected = 121)!
    actual_chase_socks = sorted([n for n in chase_nodes if n in v10.JEWEL_NODES], key=int)
    es_nodes = {
        n
        for n in chase_nodes
        if any(
            float((v7sim.V7_NODE_STATS.get(n) or {}).get(k, 0.0)) > 0.0
            for k in (
                "es_pct",
                "es_flat",
                "life_pct",
                "life_flat",
                "body_es_inc",
                "helm_es_inc",
                "spectral_ward",
                "subterfuge_mask",
            )
        )
    }
    protected = set(actual_chase_socks) | es_nodes
    chase_base_trimmed = opt._trim_base_leaves_for_disconnected(chase_nodes, 1, protected)
    assert chase_base_trimmed is not None and len(chase_base_trimmed) == len(chase_nodes) - 1

    # Replace the jewel with lowest ES/Grace-Spirit impact (so swapping to FromNothing preserves Chase's 7000 pool & Spirit).
    chase = nested["chase"]

    def _jewel_es(j_dict: dict) -> float:
        es_mods = sum(float(m.get("value", 0.0)) for m in (j_dict.get("mods") or ()) if m.get("stat_key") == "inc_es")
        es_pref = sum(
            float(p.get("value", 0.0))
            for p in (j_dict.get("prefixes") or ())
            if p.get("mod_key") in ("es_body_armour", "inc_es")
        )
        return es_mods + es_pref

    fn_sock = min(
        actual_chase_socks,
        key=lambda sn: (_jewel_es(next((j for j in chase["jewel_loadout"] if j["socket_nid"] == sn), {})), int(sn)),
    )
    geom_fn = je.get_default_geometry()
    fn_disc_nid = next(
        n
        for n in (
            ["62230"]
            + sorted(
                (
                    x
                    for x in geom_fn.from_nothing_allocatable("Withering Disintegration")
                    if v10.RAW_NODES.get(x, {}).get("isNotable")
                ),
                key=int,
            )
        )
        if n not in set(chase_base_trimmed)
    )
    fn = je.FromNothingJewel(keystone_name="Withering Disintegration", socket_nid=fn_sock)
    chase["jewel_loadout"] = [
        v7sim.serialize_jewel(fn) if j["socket_nid"] == fn_sock else j for j in chase["jewel_loadout"]
    ]
    chase["jewel_base_nodes"] = chase_base_trimmed
    chase["disconnected_nodes"] = [fn_disc_nid]
    chase["nodes"] = sorted(set(chase_base_trimmed) | {fn_disc_nid}, key=int)
    chase["use_lavianga"] = True
    chase.pop("travel_map", None)
    nested.pop("settled_endgame_travel_maps", None)

    custom_res_json = tmp_path / "invoker_v7_results.json"
    custom_res_json.write_text(json.dumps(v8_copy, indent=2) + "\n")
    stages_dir = tmp_path / "stages"
    pob_dir = tmp_path / "pob2"
    out_root = tmp_path / "root"
    out_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(inv_builder, "RES_JSON", custom_res_json)
    monkeypatch.setattr(inv_builder, "STAGES_DIR", stages_dir)
    monkeypatch.setattr(inv_builder, "POB_DIR", pob_dir)
    monkeypatch.setattr(inv_builder, "OUT_ROOT", out_root)
    monkeypatch.setattr(
        inv_builder.ehp_gate,
        "verify_export_pob_ehp_gate",
        lambda *_a, **_kw: {"late": 20000.0, "chase": 22000.0},
    )
    monkeypatch.setattr(sys, "argv", ["builder", "--no-upload"])

    inv_builder.main()

    schema = json.loads(P.BUILD_SCHEMA_JSON.read_text())
    chase_doc = json.loads((stages_dir / "Invoker_Dagger_Chase.build").read_text())
    jsonschema.validate(chase_doc, schema)
    by_pid = {p["id"]: p for p in chase_doc["passives"]}
    pb_id = v10.RAW_NODES[fn_disc_nid]["id"]
    fn_sock_id = v10.RAW_NODES[fn_sock]["id"]
    assert pb_id in by_pid
    assert "Withering Disintegration" in by_pid[pb_id]["additional_text"]
    assert by_pid[fn_sock_id]["unique_name"] == "From Nothing"

    xml_root = ET.fromstring((pob_dir / "invoker.xml").read_text())
    chase_spec = xml_root.findall("./Tree/Spec")[-1]
    assert fn_disc_nid in set(chase_spec.attrib["nodes"].split(","))


def test_invoker_results_json_matches_fresh_post_jewel_eval():
    """Persisted Early/Mid/Late/Chase metrics in invoker_results.json MUST match fresh eval_v7_build() on the shipped travel map 1-to-1."""
    tree = json.loads(P.TREE_JSON.read_text())
    id2nid = {v["id"]: str(k) for k, v in tree["nodes"].items() if str(k).isdigit() and "id" in v}
    lbl2attr = {
        "Select Strength (+5 Str)": "str",
        "Select Dexterity (+5 Dex)": "dex",
        "Select Intelligence (+5 Int)": "int",
    }
    stage_files = {
        "early": "Invoker_Dagger_Early_Endgame.build",
        "mid": "Invoker_Dagger_Mid_Endgame.build",
        "late": "Invoker_Dagger_Late_Endgame.build",
        "chase": "Invoker_Dagger_Chase.build",
    }
    v8 = _v8_nested()
    for tier_k, fname in stage_files.items():
        saved = v8[tier_k]
        assert "jewel_loadout" in saved, f"{tier_k} missing persisted jewel_loadout key"
        alloc_socks = {n for n in saved["nodes"] if n in v10.JEWEL_NODES}
        assert {j["socket_nid"] for j in saved["jewel_loadout"]} == alloc_socks, (
            f"{tier_k} persisted jewel_loadout sockets mismatch allocated sockets {sorted(alloc_socks)}"
        )
        doc = json.loads((P.INVOKER_STAGES_DIR / fname).read_text())
        tmap = {
            id2nid[p["id"]]: lbl2attr[p["additional_text"]]
            for p in doc["passives"]
            if p.get("additional_text") in lbl2attr
        }
        fresh = opt._eval_endgame_record_on_tmap(saved, tier_k, travel_map=tmap, detailed=True)
        assert fresh is not None, f"{tier_k} fresh eval failed hard acceptance!"
        assert saved["defenses"] == fresh["defenses"]
        assert saved["sustain"] == fresh["sustain"]
        assert saved["res"] == fresh["res"]
        assert saved["attrs"] == json.loads(json.dumps(fresh["attrs"]))
        assert saved["score"] == pytest.approx(fresh["score"], abs=1e-6)
        assert saved["jewel_eval_score"] == pytest.approx(fresh["score"], abs=1e-6)
        assert saved["offense"] == fresh["offense"]


def test_pob2_jewel_radius_header_precedes_implicits():
    """PoB2 requires `Radius: Small` (or `Radius: Variable` on Controlled Metamorphosis) immediately before `Implicits:`."""
    geom = je.get_default_geometry()

    def _assert_radius_before_implicits(text: str, expected_radius: str) -> None:
        lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
        imp_idx = next(i for i, ln in enumerate(lines) if ln.startswith("Implicits:"))
        assert imp_idx > 0 and lines[imp_idx - 1] == f"Radius: {expected_radius}", (
            f"Expected 'Radius: {expected_radius}' immediately before 'Implicits:' in:\n{text}"
        )

    atd_txt = inv_builder.format_pob2_jewel(
        je.AgainstTheDarknessJewel(
            "25809",
            (
                je.AgainstTheDarknessModRoll("notable_extra_cold", 4.0),
                je.AgainstTheDarknessModRoll("notable_extra_lightning", 4.0),
            ),
        ),
        geom=geom,
    )
    _assert_radius_before_implicits(atd_txt, "Small")

    for tier, expected_upgrade in (
        ("small", None),
        ("medium", "Upgrades Radius to Medium"),
        ("large", "Upgrades Radius to Large"),
    ):
        tl_txt = inv_builder.format_pob2_jewel(
            je.TimeLostJewel("Sapphire", "31683", tier, notable_effect_pct=20.0),
            geom=geom,
        )
        _assert_radius_before_implicits(tl_txt, "Small")
        if expected_upgrade is not None:
            assert expected_upgrade in tl_txt

    fn_txt = inv_builder.format_pob2_jewel(je.FromNothingJewel("Resonance", "53779"), geom=geom)
    _assert_radius_before_implicits(fn_txt, "Small")

    cm_txt = inv_builder.format_pob2_jewel(je.ControlledMetamorphosisJewel("large", "25809", -10.0), geom=geom)
    _assert_radius_before_implicits(cm_txt, "Variable")

    # Verify every radius jewel present in shipped invoker.xml emits Radius: immediately before Implicits:
    xml_root = ET.fromstring((P.INVOKER_POB_DIR / "invoker.xml").read_text())
    for el in xml_root.findall("./Items/Item"):
        txt = el.text or ""
        item_lines = [ln.strip() for ln in txt.strip().splitlines() if ln.strip()]
        if "Against the Darkness" in txt or "From Nothing" in txt:
            _assert_radius_before_implicits(txt, "Small")
        elif "Controlled Metamorphosis" in txt:
            _assert_radius_before_implicits(txt, "Variable")
        elif len(item_lines) >= 3 and item_lines[2].startswith("Time-Lost "):
            _assert_radius_before_implicits(txt, "Small")
