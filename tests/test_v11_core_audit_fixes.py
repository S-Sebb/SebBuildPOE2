"""Permanent regression tests for the v11 core audit fixes.

Covers real invariants without heavy mocking:
  1. `core.support_search`: lowercase + tuple-intersection GGPK family exclusivity and fail-closed `KeyError`.
  2. `core.exact_tree_solver`: `stub_leaves` sorted by ascending `node_weights` before `[:12]` slice,
     average value-per-point refill in `repair_tree_hygiene`, non-numeric node ID safety, and
     truncation-aware `converged` reporting in `exhaustive_local_polish`.
  3. `core.exact_polish`: `StageOptimalityAudit.discrete_audit_complete` gates `is_provably_local_optimum`.
  4. `core.gear_search`: head+tail stratified coupled pairs reach tail uniques (`Mageblood`/`Original Sin`)
     even when `len(v1) * len(v2) > 36`.
  5. `core.tree_parser` & `core.tree_audit`: all 9 verified conditional stats route to `conditionals.*`
     (never unconditional keys) and pass whole-tree zero-value audits.
  6. `core.passive_stat_bridge`: zero emitted `downsides` keys across `tree-1.0.0.json` missing from
     `COMMON_DOWNSIDE_RULES`, and all 29 canonical positive keys registered in `COMMON_BUCKET_KEY_MAPS`.
"""

from __future__ import annotations

import time
from dataclasses import fields, replace

from sebbuild_poe2.core import exact_polish as ep
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import gear_search as gs
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import support_search as ss
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.core.tree_graph import TreeGraph


def _make_graph(adj: dict[str, tuple[str, ...]], eff_nodes: dict[str, dict]) -> TreeGraph:
    tg = TreeGraph.__new__(TreeGraph)
    tg.adj = adj
    tg.eff_nodes = eff_nodes
    tg.unlock_prereqs = {}
    tg.is_legal_allocation = lambda _s: True  # type: ignore[method-assign]
    return tg


def test_support_search_family_exclusivity_and_fail_closed_keyerror() -> None:
    # Tuple-intersection exclusivity via lowercase GGPK `SUPPORT_GEM_FAMILIES`
    assert not ss._is_combo_legal("Cyclone", ("Vorana's Siege", "Concentrated Area"))
    assert not ss._is_combo_legal("Shadow Assault", ("Rigwald's Ferocity", "Rapid Attacks II"))
    # Distinct families remain legal
    assert ss._is_combo_legal("Shadow Assault", ("Close Combat II", "Rapid Attacks II"))

    # Fail closed on unknown skill or support gem (`KeyError` -> False)
    assert ss._is_support_legal_for_skill("Shadow Assault", "NonexistentFakeSupport") is False
    assert ss._is_support_legal_for_skill("NonexistentFakeSkill", "Rapid Attacks II") is False
    assert ss.legal_support_pool_for_skill("Shadow Assault", ["Rapid Attacks II", "NonexistentFakeSupport"]) == [
        "Rapid Attacks II"
    ]
    assert ss.legal_support_pool_for_skill("NonexistentFakeSkill", ["Rapid Attacks II"]) == []


def test_stub_leaves_sorted_by_ascending_node_weights_before_slice() -> None:
    # Star graph off root "0" with 16 small leaves: IDs "1".."14" have high weight (10.0),
    # while high-ID leaves "901" and "902" are the weakest (0.01, 0.02).
    leaf_ids = [str(i) for i in range(1, 15)] + ["901", "902"]
    adj = {"0": tuple(leaf_ids), **{nid: ("0",) for nid in leaf_ids}}
    eff = {"0": {}, **{nid: {"name": f"Small_{nid}"} for nid in leaf_ids}}
    tg = _make_graph(adj, eff)
    weights = {str(i): 10.0 for i in range(1, 15)}
    weights["901"] = 0.01
    weights["902"] = 0.02

    branches = ets._find_removable_small_branches(
        set(leaf_ids),
        "0",
        tg,
        required_nodes=set(),
        max_size=2,
        node_weights=weights,
    )
    assert ("901", "902") in branches


def test_repair_tree_hygiene_refill_prefers_higher_avg_multihop_over_weak_1hop() -> None:
    # Root "0" connects to:
    #   - "1" (weak 1-hop small leaf, weight 0.1)
    #   - "2" (bridge small, weight 0.05) -> "3" (high-value notable, weight 5.0; 2-hop avg = 2.525)
    adj = {
        "0": ("1", "2"),
        "1": ("0",),
        "2": ("0", "3"),
        "3": ("2",),
    }
    eff = {
        "0": {},
        "1": {"name": "WeakLeaf"},
        "2": {"name": "BridgeSmall"},
        "3": {"name": "BigNotable", "isNotable": True},
    }
    tg = _make_graph(adj, eff)
    weights = {"1": 0.1, "2": 0.05, "3": 5.0}
    repaired = ets.repair_tree_hygiene([], tg, "0", 2, weights)
    assert repaired == ["2", "3"]


def test_exhaustive_local_polish_truncation_and_non_numeric_node_ids() -> None:
    adj = {
        "root": ("a", "b", "c", "d"),
        "a": ("root",),
        "b": ("root",),
        "c": ("root",),
        "d": ("root",),
    }
    eff = {
        "root": {},
        "a": {"name": "A", "isNotable": True},
        "b": {"name": "B"},
        "c": {"name": "C"},
        "d": {"name": "D"},
    }
    tg = _make_graph(adj, eff)
    # Truncating 1-for-1 moves at max_1for1_evals_per_round=1 must NOT report converged=1
    _, _, _, stats_trunc = ets.exhaustive_local_polish(
        ["a"],
        tg,
        "root",
        lambda nodes: (1.0, {}),
        node_weights={"a": 1.0, "b": 1.0, "c": 1.0, "d": 1.0},
        max_1for1_evals_per_round=1,
        enable_branch_swaps=False,
    )
    assert stats_trunc["converged"] == 0
    assert stats_trunc["truncated"] == 1

    # Uncapped run on same non-numeric IDs converges cleanly
    _, _, _, stats_full = ets.exhaustive_local_polish(
        ["a"],
        tg,
        "root",
        lambda nodes: (1.0, {}),
        node_weights={"a": 1.0, "b": 1.0, "c": 1.0, "d": 1.0},
        exhaustive_uncapped=True,
        enable_branch_swaps=False,
    )
    assert stats_full["converged"] == 1


def test_stage_optimality_audit_discrete_audit_complete_flag() -> None:
    aud_false = ep.StageOptimalityAudit(
        stage_name="s",
        baseline_score=100.0,
        checked_passive_1for1=10,
        checked_support_1swap=5,
        checked_support_2swap=5,
        checked_discrete=0,
        passive_audit_complete=True,
        support_audit_complete=True,
        discrete_audit_complete=False,
    )
    assert aud_false.is_provably_local_optimum is False

    # Expired deadline during audit_stage_optimality must mark discrete_audit_complete=False
    tg = _make_graph({"0": ("1",), "1": ("0",)}, {"0": {}, "1": {"name": "N1"}})
    aud_dl = ep.audit_stage_optimality(
        "deadline_test",
        ["1"],
        {},
        tg,
        "0",
        lambda nodes, w1, w2, bars, disc: (1.0, {}),
        discrete_choices={"anoint": "A"},
        discrete_domains={"anoint": ["A", "B", "C"]},
        deadline=time.perf_counter() - 1.0,
    )
    assert aud_dl.discrete_audit_complete is False
    assert aud_dl.is_provably_local_optimum is False

    # Cached baseline + past deadline reaches discrete loop directly and still marks discrete_audit_complete=False
    base_k = ep._state_cache_key(["1"], [], [], {}, {"anoint": "A"})
    aud_disc_dl = ep.audit_stage_optimality(
        "deadline_discrete_loop",
        ["1"],
        {},
        tg,
        "0",
        lambda nodes, w1, w2, bars, disc: (1.0, {}),
        discrete_choices={"anoint": "A"},
        discrete_domains={"anoint": ["A", "B", "C"]},
        audit_passives=False,
        eval_cache={base_k: (1.0, {})},
        deadline=time.perf_counter() - 1.0,
    )
    assert aud_disc_dl.baseline_score == 1.0
    assert aud_disc_dl.support_audit_complete is True
    assert aud_disc_dl.discrete_audit_complete is False
    assert aud_disc_dl.is_provably_local_optimum is False


def test_gear_search_coupled_pairs_reach_tail_uniques_beyond_36() -> None:
    # 10 belts (tail = Mageblood) x 10 rings (tail = Original Sin) -> 81 non-current pairs (> 36 and > 64)
    belts = [f"belt_{i}" for i in range(9)] + ["Mageblood"]
    rings = [f"ring_{i}" for i in range(9)] + ["Original Sin"]

    def _eval_batch(states: list[dict]) -> list[gs.EvaluatedState]:
        out: list[gs.EvaluatedState] = []
        for st in states:
            b, r = st["belt"], st["ring"]
            # Coupled synergy ONLY when BOTH tail uniques are equipped together; either alone loses score!
            if b == "Mageblood" and r == "Original Sin":
                obj = 500.0
            elif b == "Mageblood" or r == "Original Sin":
                obj = 50.0
            else:
                obj = 100.0
            out.append(
                gs.EvaluatedState(
                    state=st,
                    objective=obj,
                    hard_ok=True,
                    boss_dps=obj,
                    clear_dps=obj,
                    expedition_clear_dps=obj,
                    diverse_bucket=(b, r),
                )
            )
        return out

    # Even with tight cap=36, stratified head+tail coupling must immediately reach (Mageblood, Original Sin)!
    res = gs.search_orthogonal_beam(
        [{"belt": "belt_0", "ring": "ring_0"}],
        {"belt": belts, "ring": rings},
        _eval_batch,
        coupled_pairs=[("belt", "ring")],
        config=gs.GearBeamConfig(max_rounds=2, max_coupled_per_pair=36),
    )
    assert res.best_overall is not None
    assert res.best_overall.state == {"belt": "Mageblood", "ring": "Original Sin"}
    assert res.best_overall.objective == 500.0


def test_all_9_conditional_parser_routes_land_in_conditionals_only() -> None:
    raw_nodes = tp.load_tree_data()["nodes"]
    prof_maa = tp.MAA_2H_SWORD_PROFILE
    prof_inv = tp.INVOKER_DAGGER_PROFILE

    # 1. Imbibed Power (50912) & Stimulants (7163) -> conditionals.as_if_flask_recent
    for nid, expected_val in (("50912", 6.0), ("7163", 10.0)):
        pn = tp.parse_single_node(nid, raw_nodes[nid], prof_maa)
        assert pn.conditionals.get("as_if_flask_recent") == expected_val
        assert "attack_speed" not in pn.offence

    # 2. Shattering Blow (53527), Mauling Stuns (11886), Smash (45363) -> conditionals.inc_melee_vs_heavy_stunned
    for nid, cond_val, uncond_melee in (("53527", 50.0, None), ("11886", 20.0, None), ("45363", 40.0, 20.0)):
        pn = tp.parse_single_node(nid, raw_nodes[nid], prof_maa)
        assert pn.conditionals.get("inc_melee_vs_heavy_stunned") == cond_val
        assert pn.offence.get("inc_melee") == uncond_melee

    # 3. Crystal Elixir (38895) -> conditionals.inc_ele_atk_flask_recent
    pn_38895 = tp.parse_single_node("38895", raw_nodes["38895"], prof_inv)
    assert pn_38895.conditionals.get("inc_ele_atk_flask_recent") == 50.0
    assert "inc_ele_attack" not in pn_38895.offence

    # 4. Call Upon the Deep (18081) -> conditionals.pen_ele_per_glory_skill_6s
    pn_18081 = tp.parse_single_node("18081", raw_nodes["18081"], prof_maa)
    assert pn_18081.conditionals.get("pen_ele_per_glory_skill_6s") == 20.0
    assert "pen_ele" not in pn_18081.offence

    # 5. Craving Slaughter (9323) -> conditionals.max_rage_if_glory_skill_20s
    pn_9323 = tp.parse_single_node("9323", raw_nodes["9323"], prof_maa)
    assert pn_9323.conditionals.get("max_rage_if_glory_skill_20s") == 15.0
    assert "max_rage" not in pn_9323.offence

    # 6. Tainted Strike (22864) & 57227 -> conditionals.crit_multi_vs_bleeding
    for nid, expected_val in (("22864", 30.0), ("57227", 15.0)):
        pn = tp.parse_single_node(nid, raw_nodes[nid], prof_maa)
        assert pn.conditionals.get("crit_multi_vs_bleeding") == expected_val
        assert "crit_multi" not in pn.offence

    # 7. Channelling Defences (12232, 36556, 872) -> conditionals.global_defences_channelling_pct
    for nid, expected_val in (("12232", 4.0), ("36556", 8.0), ("872", 8.0)):
        pn = tp.parse_single_node(nid, raw_nodes[nid], prof_maa)
        assert pn.conditionals.get("global_defences_channelling_pct") == expected_val
        assert not ({"armour_pct", "evasion_pct", "es_pct"} & set(pn.defence.keys()))

    # 8. Life Regeneration on Low Life (23650, 43895) -> conditionals.inc_life_regen_rate_low_life
    for nid in ("23650", "43895"):
        pn = tp.parse_single_node(nid, raw_nodes[nid], prof_maa)
        assert pn.conditionals.get("inc_life_regen_rate_low_life") == 15.0
        assert "inc_life_regen_rate" not in pn.sustain

    # 9. Gem Studded (30996) -> conditionals.ms_penalty_red_if_green_supports
    pn_30996 = tp.parse_single_node("30996", raw_nodes["30996"], prof_maa)
    assert pn_30996.conditionals.get("ms_penalty_red_if_green_supports") == 40.0
    assert "ms_penalty_red" not in pn_30996.utility

    # Every one of the 16 nodes must score > 0 under tree_audit (zero-value audit stays green)
    for nid in (
        "50912",
        "7163",
        "53527",
        "11886",
        "45363",
        "38895",
        "18081",
        "9323",
        "22864",
        "57227",
        "12232",
        "36556",
        "872",
        "23650",
        "43895",
        "30996",
    ):
        pn = tp.parse_single_node(nid, raw_nodes[nid], prof_maa)
        bd = ta.score_node_boss_clear(pn, prof_maa)
        assert bd.max_abs_component > 0.0, f"Node {nid} evaluated to 0.0 after conditional routing!"


def test_passive_stat_bridge_covers_all_emitted_downsides_and_29_canonical_keys() -> None:
    raw_nodes = tp.load_tree_data()["nodes"]
    base = tp.INVOKER_DAGGER_PROFILE
    broad_kwargs = {"name": "all_broad"}
    for f in fields(tp.BuildArchetypeProfile):
        if isinstance(getattr(base, f.name), bool):
            broad_kwargs[f.name] = True
    broad_prof = replace(base, **broad_kwargs)

    emitted_downsides: set[str] = set()
    for prof in (tp.INVOKER_DAGGER_PROFILE, tp.MAA_2H_SWORD_PROFILE, broad_prof):
        for nid, nd in raw_nodes.items():
            if not isinstance(nd, dict):
                continue
            pn = tp.parse_single_node(str(nid), nd, prof)
            emitted_downsides.update(pn.downsides.keys())

    missing_ds = sorted(emitted_downsides - set(psb.COMMON_DOWNSIDE_RULES.keys()))
    assert missing_ds == [], f"Emitted downside keys missing from COMMON_DOWNSIDE_RULES: {missing_ds}"
    assert "reduced_freeze_duration_on_enemies" in psb.COMMON_DOWNSIDE_RULES
    assert "reduced_freeze_duration" not in psb.COMMON_DOWNSIDE_RULES

    all_mapped_positive = {k for bmap in psb.COMMON_BUCKET_KEY_MAPS.values() for k in bmap}
    expected_29 = {
        "crit_multi",
        "added_phys_pct_of_life_cost",
        "bleed_chance",
        "blighted_blade_wither",
        "ignore_enemy_res",
        "inc_atk_full_life",
        "inc_atk_low_life",
        "inc_dagger",
        "inc_dmg_recent_crit_8s",
        "wither_chaos_hit_taken",
        "wither_mag_inc",
        "wither_presence",
        "inc_proj",
        "body_ev_pct",
        "helm_es_pct",
        "spectral_ward",
        "subterfuge_mask",
        "flask_charges_gained_inc",
        "flask_charges_used_red",
        "flask_mana_rec_inc",
        "inc_life_leeched",
        "inc_mana_leeched",
        "life_regen_pct",
        "extra_remnant_chance",
        "max_darkness",
        "remnant_effect_inc",
        "remnant_pickup_range_inc",
        "shade_dur_inc",
        "shade_limit",
    }
    assert expected_29.issubset(all_mapped_positive), sorted(expected_29 - all_mapped_positive)
