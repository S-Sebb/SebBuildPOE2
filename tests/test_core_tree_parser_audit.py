"""Permanent Priority-1 regression suite for PR A (`core/tree_graph.py` & `core/tree_parser.py` 6-batch audit).

Verifies every shared graph `unlockConstraint`, passive stat parser, Keystone, and narrow adapter
compatibility fix against verbatim PoE2 1.0.0 nodes in `data/reference/tree-1.0.0.json`.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.invoker import sim_base as inv_sb
from sebbuild_poe2.maa_sword import sim_base as maa_sb

RAW_NODES = tp.load_tree_data()["nodes"]

REGULAR_UNLOCK_NOTABLES: dict[str, frozenset[str]] = {
    "10451": frozenset({"20677"}),  # Teachings of the Brotherhood
    "22247": frozenset({"8827", "6475"}),  # Vial of Tainted Blood
    "27512": frozenset({"28272", "1594"}),  # Viridi's Boon
    "42078": frozenset({"59657", "49356"}),  # The Hollowkeeper
    "48549": frozenset({"24344", "29530", "53835"}),  # Aspect of the Sisters
    "49819": frozenset({"10451"}),  # Commandments of Silence
    "51850": frozenset({"50239", "9535", "61309"}),  # Path of the Renegade
    "55483": frozenset({"23537", "43370"}),  # Master of the Arena
    "60267": frozenset({"19195", "4914", "56156"}),  # The Cup Runneth Over
}

DRUID1_ORACLE_SAMPLE: tuple[str, ...] = (
    "479",
    "3281",
    "3896",
    "6088",
    "7553",
    "8723",
    "11160",
    "11428",
    "45400",
    "53910",
    "64239",
)


def _maa_nonzero(nid: str) -> dict[str, float]:
    st, _ = maa_sb.parse_passive_stats([nid], maa_sb.RAW_NODES)
    return {k: v for k, v in st.items() if abs(v) > 1e-12}


# ===========================================================================
# 1. core/tree_graph.py: Regular-node unlockConstraint & Druid1 Exclusion
# ===========================================================================


def test_tree_graph_keeps_regular_unlock_constraints_and_excludes_druid1() -> None:
    g_monk = tg.TreeGraph("Monk", roots=("44683",))
    g_duel = tg.TreeGraph("Duelist", roots=("50986",))

    for g in (g_monk, g_duel):
        for nid, expected_reqs in REGULAR_UNLOCK_NOTABLES.items():
            assert nid in g.eff_nodes, f"Regular unlockConstraint notable {nid} missing from eff_nodes"
            assert g.unlock_prereqs.get(nid) == expected_reqs

        # Brotherhood smalls also remain reachable with exact prerequisites
        for small_nid, req_nid in (
            ("12080", "20677"),
            ("25226", "20677"),
            ("40171", "20677"),
            ("2024", "10451"),
            ("20445", "10451"),
            ("35965", "10451"),
        ):
            assert small_nid in g.eff_nodes
            assert g.unlock_prereqs.get(small_nid) == frozenset({req_nid})

        # All Druid1 Oracle Unseen Path nodes stay strictly excluded for non-Druid1 builds
        for druid_nid in DRUID1_ORACLE_SAMPLE:
            assert druid_nid not in g.eff_nodes, f"Druid1 node {druid_nid} leaked into {g.roots}"

    # Druid1 without ascendancy node 5571 still excludes Oracle nodes; with 5571 includes them
    g_druid_no = tg.TreeGraph("Druid", ascendancy_id="Druid1", asc_nodes=(), roots=("47175",))
    g_druid_yes = tg.TreeGraph("Druid", ascendancy_id="Druid1", asc_nodes=("5571",), roots=("47175",))
    assert "479" not in g_druid_no.eff_nodes
    assert "479" in g_druid_yes.eff_nodes


def test_tree_graph_unlock_constraint_validation_helpers() -> None:
    g = tg.TreeGraph("Monk", roots=("44683",))

    # Missing prerequisite fails satisfies_unlock_constraints & reports exact missing set
    assert not g.satisfies_unlock_constraints({"44683", "10451"})
    assert g.unmet_unlock_constraints({"44683", "10451"}) == {"10451": frozenset({"20677"})}
    assert g.satisfies_unlock_constraints({"44683", "20677", "10451"})
    assert g.unmet_unlock_constraints({"44683", "20677", "10451"}) == {}

    # Multi-prerequisite node (Vial of Tainted Blood 22247 requires BOTH 8827 and 6475)
    assert not g.satisfies_unlock_constraints({"44683", "8827", "22247"})
    assert g.unmet_unlock_constraints({"44683", "8827", "22247"}) == {"22247": frozenset({"6475"})}
    assert g.satisfies_unlock_constraints({"44683", "8827", "6475", "22247"})

    # Optimizer _is_legal rejects unmet unlockConstraint prerequisites
    opt = tg.PassiveTreeOptimizer(
        g,
        point_budget=10,
        eval_fn=lambda alloc: float(len(alloc)),
        candidate_pool=("20677", "10451"),
    )
    assert not opt._is_legal({"44683", "10451"})
    assert opt._is_legal({"44683", "20677", "10451"})


def test_validate_stage_progression_enforces_unlock_constraints() -> None:
    g = tg.TreeGraph("Monk", roots=("44683",))

    def _connect(targets: tuple[str, ...]) -> frozenset[str]:
        cur: set[str] = {"44683"}
        for tgt in targets:
            path = g.shortest_path(cur, tgt)
            assert path is not None, f"Could not route to {tgt}"
            cur.update(path)
        return frozenset(cur)

    # 42078 The Hollowkeeper requires BOTH 59657 and 49356: missing 49356 must fail
    alloc_42078_missing = _connect(("59657", "42078"))
    assert "49356" not in alloc_42078_missing
    errs_42078_bad = val.validate_stage_progression(
        [val.StageTreeSnapshot("Late", alloc_42078_missing)],
        tree_graph=g,
    )
    assert any("unmet passive unlockConstraint" in e and "42078" in e and "49356" in e for e in errs_42078_bad)

    alloc_42078_ok = _connect(("59657", "49356", "42078"))
    assert val.validate_stage_progression([val.StageTreeSnapshot("Late", alloc_42078_ok)], tree_graph=g) == []

    # 22247 Vial of Tainted Blood requires BOTH 8827 and 6475: missing 6475 must fail
    alloc_22247_missing = _connect(("8827", "22247"))
    assert "6475" not in alloc_22247_missing
    errs_22247_bad = val.validate_stage_progression(
        [val.StageTreeSnapshot("Late", alloc_22247_missing)],
        tree_graph=g,
    )
    assert any("unmet passive unlockConstraint" in e and "22247" in e and "6475" in e for e in errs_22247_bad)

    alloc_22247_ok = _connect(("8827", "6475", "22247"))
    assert val.validate_stage_progression([val.StageTreeSnapshot("Late", alloc_22247_ok)], tree_graph=g) == []

    # Weapon Set I effective tree also enforces unlockConstraint prerequisites
    errs_ws1_bad = val.validate_stage_progression(
        [
            val.StageTreeSnapshot(
                "Late",
                alloc_22247_ok,
                ws1_nodes=frozenset({"22247"}),
                ws2_nodes=frozenset({"6475"}),
            )
        ],
        tree_graph=g,
    )
    assert any("Set I" in e and "unmet passive unlockConstraint" in e and "22247" in e for e in errs_ws1_bad)


def test_optimizer_expands_unlock_prereqs_for_mandatory_targets() -> None:
    g = tg.TreeGraph("Monk", roots=("44683",))
    opt = tg.PassiveTreeOptimizer(
        g,
        point_budget=50,
        eval_fn=lambda alloc: float(len(alloc)),
        mandatory_targets=("22247",),
        max_target_dist=40,
        max_candidates=25,
        seed=42,
    )
    # Recursive expansion must pull BOTH prerequisites of 22247 (6475 and 8827) into mandatory
    assert {"22247", "6475", "8827"}.issubset(set(opt.mandatory))
    res = opt.optimize(n_sectors=2, ils_rounds=1)
    alloc_set = set(res.alloc_nodes) | set(g.roots)
    assert {"22247", "6475", "8827"}.issubset(alloc_set)
    assert g.is_legal_allocation(alloc_set)


def test_simulators_and_searchers_reject_unmet_unlock_constraints() -> None:
    from sebbuild_poe2.invoker import sim as inv_sim
    from sebbuild_poe2.maa_sword import passive_search as maa_ps

    g_monk = tg.TreeGraph("Monk", roots=("44683",))
    cur_m: set[str] = {"44683"}
    for tgt in ("8827", "22247"):
        p = g_monk.shortest_path(cur_m, tgt)
        assert p is not None
        cur_m.update(p)
    assert "6475" not in cur_m
    bad_monk_nodes = sorted(cur_m - {"44683"}, key=int)
    vkey = next(iter(inv_sim.V7_VARIANTS))
    skey = next(k for k, v in inv_sim.V7_SUPPORT_PROFILES.items() if "late" in v["tiers"])
    assert inv_sim.eval_v7_build(bad_monk_nodes, vkey, "late", skey) is None

    # MAA _is_valid_endgame_split rejects a gated node whose prerequisite is missing on Set I or Set II
    g_duel = tg.TreeGraph("Duelist", roots=("50986",))
    cur_d: set[str] = {"50986"}
    for tgt in ("59657", "42078"):
        p = g_duel.shortest_path(cur_d, tgt)
        assert p is not None
        cur_d.update(p)
    assert "49356" not in cur_d
    shared_bad = cur_d - {"50986"}
    assert not maa_ps._is_valid_endgame_split(shared_bad, set(), set(), "50986", g_duel.adj, RAW_NODES)


def test_retime_campaign_and_campaign_evaluators_block_unmet_unlock_constraints() -> None:
    from sebbuild_poe2.core import tree_opt_helpers as toh
    from sebbuild_poe2.invoker import optimizer as inv_opt
    from sebbuild_poe2.invoker import sim as inv_sim
    from sebbuild_poe2.maa_sword import campaign_opt as maa_co

    g = tg.TreeGraph("Monk", roots=("44683",))
    # Build a legal 2-stage nested campaign where Act 2 has 59657 + 49356 + 42078, while Act 1 reaches the
    # neighbor of 42078 (plus one swappable leaf) WITHOUT 42078 and WITHOUT 49356.
    path_59657 = g.shortest_path({"44683"}, "59657")
    assert path_59657 is not None
    base_to_59657 = set(path_59657)
    path_42078 = g.shortest_path(base_to_59657, "42078")
    assert path_42078 is not None
    # Everything up to (but excluding) 42078, plus one removable leaf adjacent to the backbone
    pre_42078 = (base_to_59657 | set(path_42078[:-1])) - {"44683"}
    assert "42078" not in pre_42078 and "49356" not in pre_42078
    extra_leaf = next(
        nb
        for u in sorted(pre_42078 | {"44683"}, key=int)
        for nb in sorted(g.adj[u], key=int)
        if nb != "44683" and nb not in pre_42078 and nb not in {"42078", "49356"} and nb not in g.unlock_prereqs
    )
    act1_no_49356 = sorted(pre_42078 | {extra_leaf}, key=int)
    path_49356 = g.shortest_path(set(act1_no_49356) | {"44683", "42078"}, "49356")
    assert path_49356 is not None
    act2_full = sorted((set(act1_no_49356) | {"42078"} | set(path_49356)) - {"44683"}, key=int)
    assert set(act1_no_49356) < set(act2_full)
    assert g.satisfies_unlock_constraints(act1_no_49356)
    assert g.satisfies_unlock_constraints(act2_full)

    # Evaluator strongly rewards pulling 42078 early, so only the unlockConstraint guard stops it.
    def _prefer_42078(_stage: int, choices: list[list[str]]) -> list[float]:
        return [1000.0 if "42078" in ids else 1.0 for ids in choices]

    # Without unlockConstraint guard, retiming WOULD illegally pull 42078 into Act 1 without 49356
    chosen_unguarded, _ = toh.retime_campaign(
        "44683", g.adj, [act1_no_49356, act2_full], (), lambda _n: True, _prefer_42078
    )
    assert "42078" in chosen_unguarded[0] and "49356" not in chosen_unguarded[0]

    # With satisfies_unlock_constraints (as wired in invoker & MAA retime_campaign), 42078 is NEVER moved early without 49356
    chosen_guarded, _ = toh.retime_campaign(
        "44683",
        g.adj,
        [act1_no_49356, act2_full],
        (),
        lambda nodes: g.satisfies_unlock_constraints(nodes),
        _prefer_42078,
    )
    assert not ("42078" in chosen_guarded[0] and "49356" not in chosen_guarded[0])
    assert g.satisfies_unlock_constraints(chosen_guarded[0])

    # Campaign evaluators themselves also hard-reject trees with 42078 missing 49356
    bad_camp_nodes = sorted((pre_42078 | {"42078"}), key=int)
    assert inv_sim.eval_campaign_stage_build(6, bad_camp_nodes, _allow_over_budget_preview=True) is None
    assert inv_opt.replay_campaign_clear(6, {}, bad_camp_nodes, {}, "kaom") is None
    maa_res = maa_co.evaluate_campaign_act(
        6,
        bad_camp_nodes,
        "Broad Greatsword",
        "str_ar",
        {"main_skill": "Cyclone", "main_sups": (), "clear_skill": "Rending Dash", "clear_sups": ()},
        (),
    )
    assert maa_res["legal"] is False
    assert "unmet_unlock_constraints" in maa_res["rejected_reason"]


# ===========================================================================
# 2. Range Accuracy Penalty & Flat Added Attack Elemental Damage
# ===========================================================================


@pytest.mark.parametrize("profile", (tp.INVOKER_DAGGER_PROFILE, tp.MAA_2H_SWORD_PROFILE), ids=["inv", "maa"])
def test_range_accuracy_penalty_and_flat_added_attack_damage(profile: tp.BuildArchetypeProfile) -> None:
    pmap = tp.parse_tree_nodes(profile)

    # 4709 Near Sighted: range penalty is a downside, NEVER +30% acc_pct
    ns = pmap["4709"]
    assert ns.downsides.get("acc_range_penalty_inc") == 30.0
    assert "acc_pct" not in ns.offence and "acc_pct" not in ns.flat_stats

    # 35477 Far Sighted: reduced range penalty, NEVER unconditional +30% acc_pct
    fs = pmap["35477"]
    assert fs.offence.get("acc_range_penalty_red") == 30.0
    assert "acc_pct" not in fs.offence and "acc_pct" not in fs.flat_stats

    # 64239 Innate Rune & 48935/61367: flat added Lightning damage to Attacks, NEVER inc_light: 1.0
    ir = pmap["64239"]
    assert ir.offence.get("flat_atk_light_min") == 1.0
    assert ir.offence.get("flat_atk_light_max") == 37.0
    assert "inc_light" not in ir.offence

    for small_nid in ("48935", "61367"):
        sm = pmap[small_nid]
        assert sm.offence.get("flat_atk_light_min") == 1.0
        assert sm.offence.get("flat_atk_light_max") == 7.0
        assert "inc_light" not in sm.offence

    # Adapters never over-credit acc_pct/inc_acc or inc_light
    assert "acc_pct" not in inv_sb.parse_node_stats(RAW_NODES["4709"], "4709")
    assert "acc_pct" not in inv_sb.parse_node_stats(RAW_NODES["35477"], "35477")
    assert "inc_acc" not in _maa_nonzero("4709")
    assert "inc_acc" not in _maa_nonzero("35477")
    assert "inc_light" not in inv_sb.parse_node_stats(RAW_NODES["64239"], "64239")
    assert "inc_light" not in _maa_nonzero("64239")


# ===========================================================================
# 3. Source/Dest-Scoped & Conditional "Gain X% of <src> as Extra <dst>"
# ===========================================================================


def test_gain_as_extra_source_destination_ordering_and_conditionals() -> None:
    inv_map = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)
    maa_map = tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE)

    for pmap in (inv_map, maa_map):
        assert pmap["23907"].offence.get("gain_cold_as_lightning") == 6.0
        assert "extra_cold" not in pmap["23907"].offence

        assert pmap["40073"].offence.get("gain_lightning_as_cold") == 5.0
        assert "extra_cold" not in pmap["40073"].offence

        assert pmap["60878"].offence.get("gain_lightning_as_cold") == 6.0
        assert "extra_cold" not in pmap["60878"].offence

        assert pmap["19715"].offence.get("gain_ele_as_fire") == 6.0
        assert "extra_fire" not in pmap["19715"].offence

        assert pmap["41972"].offence.get("gain_ele_as_cold") == 6.0
        assert "extra_cold" not in pmap["41972"].offence

        assert pmap["55708"].offence.get("gain_ele_as_lightning") == 6.0
        assert "extra_light" not in pmap["55708"].offence

    # Climate Change (4627): Cold -> Fire against Frozen (Invoker)
    assert inv_map["4627"].offence.get("gain_cold_as_fire_frozen") == 25.0
    assert "extra_cold" not in inv_map["4627"].offence

    # MAA adapter must NEVER map element-only or ele-to-ele extra into global Physical-included extra_*_all!
    for nid in ("19715", "23907", "40073", "41972", "55708", "60878"):
        m_st = _maa_nonzero(nid)
        for bad_k in ("extra_cold_all", "extra_fire_all", "extra_light_all"):
            assert bad_k not in m_st, f"MAA node {nid} leaked {bad_k}: {m_st}"

    # Conditional Frenzy-consumed, Empowered, Readied, Ground, Heat extra gains stay in conditionals
    assert maa_map["24344"].conditionals.get("extra_light_consumed_frenzy") == 15.0
    assert "extra_light" not in maa_map["24344"].offence
    assert maa_map["29530"].conditionals.get("extra_fire_consumed_frenzy") == 15.0
    assert "extra_fire" not in maa_map["29530"].offence
    assert maa_map["53835"].conditionals.get("extra_cold_consumed_frenzy") == 15.0
    assert "extra_cold" not in maa_map["53835"].offence

    assert maa_map["20511"].conditionals.get("emp_extra_phys_fire") == 15.0
    assert "extra_phys_fire" not in maa_map["20511"].offence
    assert maa_map["44974"].conditionals.get("emp_extra_cold") == 16.0
    assert "extra_cold" not in maa_map["44974"].offence

    assert maa_map["23227"].conditionals.get("extra_phys_while_readied") == 5.0
    assert maa_map["23227"].conditionals.get("aoe_while_readied") == 10.0
    assert not inv_map["23227"].has_relevant_stats

    assert inv_map["13515"].conditionals.get("extra_light_on_shocked_ground") == 15.0
    assert "extra_light" not in inv_map["13515"].offence
    assert inv_map["48699"].conditionals.get("extra_cold_on_chilled_ground") == 15.0
    assert "extra_cold" not in inv_map["48699"].offence
    assert inv_map["62963"].conditionals.get("extra_fire_on_ignited_ground") == 15.0
    assert "extra_fire" not in inv_map["62963"].offence
    assert inv_map["64326"].conditionals.get("extra_fire_consuming_heat") == 15.0
    assert "extra_fire" not in inv_map["64326"].offence


# ===========================================================================
# 4. Flask Recovery, Charges, Guard, Instant, Cross-Apply, Conditional
# ===========================================================================


def test_flask_recovery_and_charge_parsing_fixes() -> None:
    inv_map = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)
    maa_map = tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE)

    # 15617 Heavy Drinker: 30% recovery (NOT 34%!) + 8% Guard
    for pmap in (inv_map, maa_map):
        hd = pmap["15617"]
        assert hd.sustain.get("flask_life_rec_inc") == 30.0
        assert hd.defence.get("life_flask_guard_pct") == 8.0

    # 23685 Emergency Cork: 40% Low-Life instant recovery, NOT +40% flask_life_rec_inc
    ec = inv_map["23685"]
    assert ec.conditionals.get("life_flask_instant_low_life_pct") == 40.0
    assert "flask_life_rec_inc" not in ec.sustain

    # 2021 Wellspring: 40% Mana Flask recovery (NOT 70%!) + 30% Mana-to-Life cross-apply
    ws = inv_map["2021"]
    assert ws.sustain.get("flask_mana_rec_inc") == 40.0
    assert ws.sustain.get("flask_mana_rec_to_life_pct") == 30.0

    # 50362 Spring Well: 30% Life Flask recovery + 10% Life-to-Mana cross-apply (NEVER flask_mana_rec_inc!)
    sw = inv_map["50362"]
    assert sw.sustain.get("flask_life_rec_inc") == 30.0
    assert sw.sustain.get("life_flask_rec_to_mana_pct") == 10.0
    assert "flask_mana_rec_inc" not in sw.sustain

    # 46692 Efficient Alchemy: Charm-conditional recovery, NOT unconditional +60% flask_mana_rec_inc
    ea = inv_map["46692"]
    assert ea.sustain.get("flask_charges_gained_inc") == 20.0
    assert ea.conditionals.get("flask_life_rec_active_charm") == 60.0
    assert ea.conditionals.get("flask_mana_rec_active_charm") == 60.0
    assert "flask_mana_rec_inc" not in ea.sustain
    assert "flask_life_rec_inc" not in ea.sustain

    # 10053 Combat Alchemy: BOTH Life and Mana Flask recovery when uses_mana=True; Life only when uses_mana=False
    ca_inv = inv_map["10053"]
    assert ca_inv.sustain.get("flask_life_rec_inc") == 30.0
    assert ca_inv.sustain.get("flask_mana_rec_inc") == 30.0
    assert ca_inv.sustain.get("flask_no_consume_chance") == 10.0
    ca_maa = maa_map["10053"]
    assert ca_maa.sustain.get("flask_life_rec_inc") == 30.0
    assert "flask_mana_rec_inc" not in ca_maa.sustain

    # 44914 Eye for Trouble: on-kill High Alert flask charges NEVER become unconditional flask_charges_gained_inc
    eft = inv_map["44914"]
    assert eft.clear.get("flask_charges_on_kill_high_alert") == 30.0
    assert "flask_charges_gained_inc" not in inv_sb.parse_node_stats(RAW_NODES["44914"], "44914")

    # Flat charges/s strictly split from % increased charges gained
    assert inv_map["1594"].sustain.get("mana_flask_charges_per_s") == pytest.approx(0.25)
    assert "flask_charges_gained" not in inv_map["1594"].sustain
    assert inv_map["5780"].sustain.get("mana_flask_charges_per_s") == pytest.approx(0.25)
    assert inv_map["5780"].sustain.get("life_flask_charges_per_s") == pytest.approx(0.25)
    assert inv_map["4914"].sustain.get("mana_flask_charges_gained_inc") == 15.0
    assert inv_map["45244"].sustain.get("life_flask_charges_per_s") == pytest.approx(0.33)
    assert inv_map["52803"].sustain.get("life_flask_charges_per_s") == pytest.approx(0.25)
    assert inv_map["52803"].sustain.get("life_flask_charges_gained_inc") == 25.0
    assert inv_map["60267"].conditionals.get("mana_flask_low_charges_per_s") == pytest.approx(0.5)


# ===========================================================================
# 5. Damage-Type-Scoped & Conditional Recoup
# ===========================================================================


def test_damage_type_scoped_and_conditional_recoup() -> None:
    inv_map = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)
    maa_map = tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE)

    for pmap in (inv_map, maa_map):
        assert pmap["13542"].sustain.get("ele_life_recoup_pct") == 20.0
        assert "life_recoup_pct" not in pmap["13542"].sustain

        assert pmap["15443"].sustain.get("phys_life_recoup_pct") == 12.0
        assert "life_recoup_pct" not in pmap["15443"].sustain

        assert pmap["48774"].sustain.get("phys_life_recoup_pct") == 20.0
        assert "life_recoup_pct" not in pmap["48774"].sustain

        assert pmap["44952"].sustain.get("phys_prevented_life_recoup_pct") == 5.0
        assert "life_recoup_pct" not in pmap["44952"].sustain

        assert pmap["1603"].sustain.get("ele_es_recoup_pct") == 15.0
        assert "es_recoup_pct" not in pmap["1603"].sustain

        # Generic unscoped recoup stays in life_recoup_pct / mana_recoup_pct / es_recoup_pct
        assert pmap["23939"].sustain.get("life_recoup_pct") == 4.0
        assert pmap["23939"].sustain.get("es_recoup_pct") == 4.0

    # Meditative Focus (34940): Channelling-only Life recoup & Stun threshold
    assert maa_map["34940"].conditionals.get("life_recoup_while_channelling_pct") == 30.0
    assert maa_map["34940"].conditionals.get("stun_thresh_channelling_pct") == 60.0
    assert "life_recoup_pct" not in maa_map["34940"].sustain

    # MAA adapter must NOT leak Physical-only recoup into generic life_recoup_pct (Infernal Step self-Fire!)
    for nid in ("15443", "44952", "48774"):
        assert "life_recoup_pct" not in _maa_nonzero(nid)


# ===========================================================================
# 6. Remnant Passives Decoupled (`uses_remnants=True`)
# ===========================================================================


def test_remnant_passives_decoupled_from_spells_and_infusions() -> None:
    assert tp.INVOKER_DAGGER_PROFILE.uses_remnants is True
    assert tp.INVOKER_DAGGER_PROFILE.uses_spells is False
    assert tp.INVOKER_DAGGER_PROFILE.uses_infusions is False
    assert tp.MAA_2H_SWORD_PROFILE.uses_remnants is False

    inv_map = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)
    maa_map = tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE)

    assert inv_map["20677"].utility.get("collect_remnants_on_stealth_break") == 1.0
    assert inv_map["20677"].utility.get("remnant_effect_inc") == 20.0
    assert not maa_map["20677"].has_relevant_stats

    assert inv_map["40985"].utility.get("remnant_double_chance") == 15.0
    assert not maa_map["40985"].has_relevant_stats

    assert inv_map["46124"].conditionals.get("mana_regen_pct_max_if_remnant_recent") == 2.0
    assert "mana_regen_pct" not in inv_map["46124"].sustain
    assert not maa_map["46124"].has_relevant_stats

    assert inv_map["63739"].conditionals.get("life_regen_pct_recent_remnant") == 2.0
    assert "life_regen_pct" not in inv_map["63739"].sustain
    assert not maa_map["63739"].has_relevant_stats

    assert inv_map["1506"].utility.get("extra_remnant_chance") == 10.0
    assert inv_map["1506"].utility.get("remnant_pickup_range_inc") == 50.0
    assert not maa_map["1506"].has_relevant_stats

    assert inv_map["64046"].utility.get("remnant_pickup_range_inc") == 30.0
    # 49189 Storm's Recollection & 8415 Sanguimancy: zero newly unparsed Remnant clauses
    sr = inv_map["49189"]
    assert sr.utility.get("remnant_pickup_range_inc") == 50.0
    assert sr.utility.get("remnant_reappear_once") == 1.0
    assert sr.unparsed_lines == ()
    sg = inv_map["8415"]
    assert sg.utility.get("grants_life_remnants") == 1.0
    assert not any("life remnants" in u.lower() for u in sg.unparsed_lines)
    # 10451 Teachings of the Brotherhood: stealth-conditional recharge delay stays conditional
    tb = inv_map["10451"]
    assert tb.conditionals.get("es_recharge_delay_flat_red_on_stealth") == 1.0
    assert "es_recharge_delay_flat_red" not in tb.sustain
    assert "es_recharge_delay_flat_red" not in tb.flat_stats
    # Elemental Infusion Remnants (46742 Elemental Equilibrium) remain infusion_only when uses_infusions=False
    assert not inv_map["46742"].has_relevant_stats


def test_fast_acting_toxins_poison_only_and_no_damaging_ailment_profiles() -> None:
    poison_only = replace(
        tp.INVOKER_DAGGER_PROFILE,
        name="poison_only_test",
        uses_bleed=False,
        uses_ignite=False,
        uses_poison=True,
        uses_damage_over_time=True,
    )
    res_poison = tp.parse_single_node("55", RAW_NODES["55"], poison_only)
    assert res_poison.offence.get("poison_faster_pct") == 12.0
    assert "ignite_faster_pct" not in res_poison.offence
    assert "bleed_faster_pct" not in res_poison.offence
    assert res_poison.unparsed_lines == ()

    non_ailment_dot = replace(
        tp.INVOKER_DAGGER_PROFILE,
        name="non_ailment_dot_test",
        uses_bleed=False,
        uses_ignite=False,
        uses_poison=False,
        uses_damage_over_time=True,
    )
    res_none = tp.parse_single_node("55", RAW_NODES["55"], non_ailment_dot)
    assert not res_none.offence
    assert "ignite_faster_pct" not in res_none.flat_stats
    assert res_none.unparsed_lines == ()


# ===========================================================================
# 7. Conditionals, Downsides, Modifiers & Keystones (Batches 1-6)
# ===========================================================================


def test_conditional_overcredits_and_scoped_modifiers_fixed() -> None:
    inv_map = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)
    maa_map = tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE)

    # 48014 Honourless: melee-hit-recently Armour stays conditional
    assert maa_map["48014"].conditionals.get("armour_if_melee_hit_recently") == 25.0
    assert "armour_pct" not in maa_map["48014"].defence

    # 47490 For Honour & 13524 Everlasting Glory: never corrupt glory_gen_inc
    assert inv_map["47490"].conditionals.get("glory_on_boosted_skill_use") == 1.0
    assert "glory_gen_inc" not in inv_map["47490"].utility
    assert inv_map["13524"].utility.get("glory_no_consume_chance") == 15.0
    assert "glory_gen_inc" not in inv_map["13524"].utility

    # 48617 Hunter: Beasts-only ailment duration & Constructs-only immobilisation stay conditional
    assert inv_map["48617"].conditionals.get("ailment_dur_on_beasts") == 50.0
    assert inv_map["48617"].conditionals.get("immob_buildup_vs_constructs") == 50.0
    assert "ailment_dur_inc" not in inv_map["48617"].offence
    assert "immob_buildup_inc" not in inv_map["48617"].offence

    # 6898 Relentless Vindicator: generic damage -> inc_generic_dmg; stunned-recently threshold -> conditional
    assert inv_map["6898"].offence.get("inc_generic_dmg") == 10.0
    assert "inc_attack" not in inv_map["6898"].offence
    assert inv_map["6898"].conditionals.get("stun_threshold_if_stunned_recently") == 15.0
    assert "stun_threshold_pct" not in inv_map["6898"].defence
    assert _maa_nonzero("6898")["inc_generic_dmg"] == 10.0

    # 30392 Succour & 42760/48240 on-stun regen: never leak into unconditional inc_life_regen_rate
    assert inv_map["30392"].conditionals.get("inc_life_regen_rate_if_life_flask_recent") == 40.0
    assert "inc_life_regen_rate" not in inv_map["30392"].sustain
    assert inv_map["42760"].conditionals.get("life_regen_on_stun_pct") == 3.0
    assert inv_map["42760"].defence.get("stun_threshold_per_dex") == 1.0
    assert "stun_threshold_pct" not in inv_map["42760"].defence
    assert inv_map["48240"].conditionals.get("life_regen_on_stun_pct") == 5.0
    assert "inc_life_regen_rate" not in inv_map["48240"].sustain

    # Threshold splits: 934, 4031, 1352, 48418, 53935, 54031, 19546
    assert inv_map["934"].defence.get("stun_threshold_per_str") == 2.0
    assert inv_map["934"].defence.get("ailment_threshold_per_dex") == 2.0
    assert "stun_threshold_pct" not in inv_map["934"].defence
    assert inv_map["4031"].defence.get("es_to_freeze_threshold") == 50.0
    assert "freeze_threshold_pct" not in inv_map["4031"].defence
    assert inv_map["1352"].conditionals.get("stun_threshold_per_recent_hit") == 10.0
    assert "stun_threshold_pct" not in inv_map["1352"].defence
    assert inv_map["48418"].defence.get("stun_threshold_per_str") == 3.0
    assert inv_map["53935"].conditionals.get("stun_thresh_per_recent_stun") == 100.0
    assert inv_map["54031"].defence.get("stun_threshold_per_dex") == 1.0
    assert inv_map["19546"].conditionals.get("stun_and_ailment_threshold_surrounded") == 40.0

    # Readied passives (8827, 49618, 52308) excluded on Invoker, conditional on MAA
    assert "inc_life_leeched" not in inv_map["8827"].sustain
    assert maa_map["8827"].conditionals.get("inc_leech_while_readied") == 30.0
    assert not inv_map["49618"].has_relevant_stats
    assert inv_sb.parse_node_stats(RAW_NODES["49618"], "49618") == {}
    assert maa_map["49618"].conditionals.get("crit_multi_while_readied") == 50.0
    assert not inv_map["52308"].has_relevant_stats
    assert maa_map["52308"].conditionals.get("ms_penalty_red_while_readied") == 25.0

    # 51129 Pile On, 8831, 27513, 28542: fully_broken_armour_effect_inc vs armour_break_inc
    for nid, expected_eff in (("51129", 30.0), ("8831", 15.0), ("27513", 15.0), ("28542", 15.0)):
        assert maa_map[nid].offence.get("fully_broken_armour_effect_inc") == expected_eff
        assert "armour_break_inc" not in maa_map[nid].offence

    # 18262 Weapon Mastery: Consideration & 54814 Profane Commander: inc_spirit (NOT spirit_flat!)
    assert inv_map["18262"].sustain.get("inc_spirit") == 10.0
    assert "spirit_flat" not in inv_map["18262"].sustain
    assert inv_map["54814"].sustain.get("inc_spirit") == 4.0
    assert "spirit_flat" not in inv_map["54814"].sustain

    # 17788 Crystalline Phylactery: more Mana Cost is a downside, NEVER positive mana_cost_eff!
    assert inv_map["17788"].downsides.get("more_mana_cost_no_es") == 50.0
    assert "mana_cost_eff" not in inv_map["17788"].sustain

    # 37778 Self Sacrificing, 34473 Spaghettification, 27491 Heavy Buffer, 35918 One For All, 50062 Barrier of Venarius
    assert inv_sb.parse_node_stats(RAW_NODES["37778"], "37778")["spirit_res_eff"] == -20.0
    assert _maa_nonzero("37778")["spirit_res_eff"] == -20.0
    assert inv_sb.parse_node_stats(RAW_NODES["34473"], "34473")["chaos_res"] == -7.0
    hb_inv = inv_sb.parse_node_stats(RAW_NODES["27491"], "27491")
    assert hb_inv["es_pct"] == 40.0 and hb_inv["damage_bypasses_es_pct"] == 5.0
    assert inv_sb.parse_node_stats(RAW_NODES["35918"], "35918")["inc_aoe"] == -8.0
    assert inv_sb.parse_node_stats(RAW_NODES["50062"], "50062")["es_pct"] == 20.0
    assert "acc_pct" not in inv_sb.parse_node_stats(RAW_NODES["59208"], "59208")

    # Additional Batch 1-5 core parser precision fixes
    assert maa_map["10873"].offence.get("inc_phys_per_10_rage") == 12.0
    assert maa_map["32932"].offence.get("fire_dmg_pct_per_rage") == 1.0
    assert maa_map["35792"].conditionals.get("rage_on_life_flask") == 8.0
    assert maa_map["10201"].conditionals.get("rage_on_melee_hit_frenzy_recent") == 5.0
    assert maa_map["55"].offence.get("bleed_faster_pct") == 12.0
    assert maa_map["55"].offence.get("ignite_faster_pct") == 12.0
    assert maa_map["39050"].offence.get("ailment_dur_inc") == 15.0
    assert inv_map["31326"].offence.get("ignite_mag_inc") == 20.0
    assert inv_map["52669"].offence.get("ignite_mag_inc") == 15.0
    assert inv_map["11392"].defence.get("phys_taken_as_fire") == 5.0
    assert inv_map["31433"].defence.get("phys_taken_as_random_ele_pct") == 5.0
    assert inv_map["42070"].offence.get("inc_ele_attack") == 20.0
    assert "inc_ele" not in inv_map["42070"].offence
    assert inv_map["19955"].offence.get("cold_skill_level_bonus") == 1.0
    assert inv_map["63074"].offence.get("chaos_skill_level_bonus") == 1.0
    assert maa_map["18357"].conditionals.get("impale_mag_per_extracted_8s") == 4.0
    assert maa_map["31755"].offence.get("max_impales_add") == 5.0
    assert maa_map["37742"].offence.get("max_impales_add") == 2.0
    assert maa_map["37742"].offence.get("impale_extra_extract_chance") == 25.0
    assert maa_map["63365"].offence.get("impale_extra_extract_chance") == 25.0
    assert maa_map["63365"].utility.get("enemy_life_regen_red_per_impale") == 20.0
    assert "inc_life_regen_rate" not in maa_map["63365"].sustain
    assert "reduced_life_regeneration_rate" not in maa_map["63365"].downsides
    assert maa_map["27290"].clear.get("killed_recently_aoe_per_kill") == 3.0
    assert maa_map["27290"].clear.get("killed_recently_aoe_cap") == 30.0
    assert maa_map["59263"].clear.get("killed_recently_as_per_kill") == 2.0
    assert maa_map["59263"].clear.get("killed_recently_as_cap") == 20.0
    assert inv_map["40213"].clear.get("flat_life_on_kill") == 20.0
    assert inv_map["40213"].clear.get("chance_recover_all_life_on_kill") == 2.0
    assert "life_on_kill" not in inv_map["40213"].clear
    assert inv_map["49819"].conditionals.get("blind_eff_per_dark_spent_8s") == 1.0
    assert inv_map["49819"].conditionals.get("inc_chaos_per_dark_spent_8s") == 1.0
    assert inv_map["64327"].defence.get("player_heavy_stun_decay_inc") == 50.0
    assert "stun_buildup_inc" not in inv_map["64327"].offence
    assert inv_map["64525"].conditionals.get("hits_cannot_be_evaded_vs_heavy_stunned") == 1.0
    assert "hits_cannot_be_evaded" not in inv_map["64525"].offence
    assert inv_map["56893"].conditionals.get("mana_recover_pct_on_charm") == 5.0
    assert "mana_recovery_inc" not in inv_map["56893"].sustain
    assert inv_map["65193"].conditionals.get("as_per_enemy_within_2m") == 3.0
    assert "attack_speed" not in inv_map["65193"].offence
    assert inv_map["52684"].offence.get("inc_phys_per_blinded_in_presence") == 5.0
    assert "inc_hit_vs_blinded" not in inv_map["52684"].offence
    assert inv_map["28441"].defence.get("blinded_enemy_crit_chance_red") == 30.0
    assert "reduced_crit_dmg_taken" not in inv_map["28441"].defence
    assert inv_map["27388"].sustain.get("arcane_surge_on_crit_chance") == 10.0
    assert maa_map["7847"].utility.get("charge_duration_inc") == 40.0
    assert maa_map["7847"].utility.get("charge_retain_chance_pct") == 10.0
    assert maa_map["63255"].utility.get("frenzy_extra_gain_chance") == 20.0
    assert inv_map["32976"].conditionals.get("mana_pct_if_blue_supports") == 5.0
    assert "mana_pct" not in inv_map["32976"].sustain
    assert inv_map["16981"].conditionals.get("boosted_intimidate_chance") == 50.0
    assert inv_map["16981"].conditionals.get("boosted_intimidate_effect_inc") == 30.0
    assert inv_map["63830"].offence.get("marked_enemy_dmg_taken_inc") == 10.0
    assert inv_map["63830"].defence.get("marked_enemy_acc_red") == 10.0
    assert inv_map["16330"].conditionals.get("life_on_kill_recent_lflask_8s") == 3.0
    assert inv_map["14265"].utility.get("fire_ms_penalty_red") == 5.0
    assert "ms_penalty_red" not in inv_map["14265"].utility
    assert inv_map["31189"].conditionals.get("acc_while_moving") == 30.0
    assert "acc_pct" not in inv_map["31189"].offence


def test_keystone_poe2_1_0_parsing_fixes() -> None:
    inv_map = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)
    maa_map = tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE)

    # 33369 Vaal Pact: 50% MORE leech amount, 67% less quickly speed downside, overleech, leech-only recovery
    vp = maa_map["33369"]
    assert vp.sustain.get("more_life_leeched_pct") == 50.0
    assert "inc_life_leeched" not in vp.sustain
    assert vp.sustain.get("vaal_pact_overleech") == 1.0
    assert vp.downsides.get("less_life_leech_speed_pct") == 67.0
    assert vp.downsides.get("leech_only_life_recovery") == 1.0

    # 44017 Resolute Technique: Accuracy doubled (NOT hits cannot be evaded) + never crit
    rt = inv_map["44017"]
    assert rt.offence.get("resolute_technique_acc") == 100.0
    assert "hits_cannot_be_evaded" not in rt.offence
    assert rt.downsides.get("never_crit") == 1.0

    # 9085 Crimson Assault: 50% MORE Bleed Magnitude (NOT additive bleed_mag_inc)
    ca = maa_map["9085"]
    assert ca.offence.get("crimson_assault_aggravate") == 1.0
    assert ca.offence.get("more_bleed_mag_pct") == 50.0
    assert "bleed_mag_inc" not in ca.offence
    assert ca.downsides.get("short_base_bleed_dur") == 1.0

    # 56605 Bulwark: dodge-roll-only less hit damage, NEVER unconditional damage_taken_red_pct
    bw = inv_map["56605"]
    assert bw.conditionals.get("hit_dmg_taken_less_while_dodge_rolling") == 30.0
    assert "damage_taken_red_pct" not in bw.defence
    assert bw.downsides.get("dodge_roll_no_avoid") == 1.0

    # 25100 Oasis: 30% MORE Recovery from Flasks (NOT additive flask_rec_inc)
    oa = inv_map["25100"]
    assert oa.sustain.get("more_flask_recovery_pct") == 30.0
    assert "flask_rec_inc" not in oa.sustain
    assert oa.downsides.get("cannot_use_charms") == 1.0

    # 49547 Scarred Faith: per-monster-Power Phys prevented recoup stays conditional (NEVER unconditional es_recoup_pct)
    sf = inv_map["49547"]
    assert sf.conditionals.get("phys_prevented_es_recoup_per_power") == 5.0
    assert "es_recoup_pct" not in sf.sustain

    # 55048 Pain Attunement: conditional hit-on-low-life more damage + enemy crit damage bonus downside
    pa = inv_map["55048"]
    assert pa.conditionals.get("more_dmg_hit_on_low_life_8s") == 20.0
    assert "more_dmg_low_life" not in pa.offence
    assert pa.downsides.get("enemy_crit_dmg_more_pct") == 50.0

    # 19288 Glancing Blows: Lucky Deflect + Unlucky Evade downside
    gb = inv_map["19288"]
    assert gb.defence.get("lucky_deflect") == 1.0
    assert gb.downsides.get("evade_unlucky") == 1.0


def test_whole_tree_zero_value_audit_clean_after_pr_a() -> None:
    for profile in (tp.INVOKER_DAGGER_PROFILE, tp.MAA_2H_SWORD_PROFILE):
        rep = ta.audit_tree_zero_value(profile)
        assert rep.passed, (
            f"Whole-tree audit failed for {profile.name}: "
            f"zeros={rep.unexplained_zero_nodes[:5]}, unparsed={rep.unparsed_line_nodes[:5]}"
        )
