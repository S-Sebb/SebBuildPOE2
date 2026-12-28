"""Regression tests for Wave v20j: greedy _fill_unspent_passives, live PoB2 best_legal_rec guard, and zh_TW notables."""

from __future__ import annotations

import inspect
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified import export, sim, specs
from sebbuild_poe2.unified import optimizer as opt


def test_deserialize_stage_spec_preserves_skill_limits() -> None:
    monk_late = opt._deserialize_stage_spec(asdict(specs.MONK_DAGGER_SPEC.stage("Late")))
    assert monk_late.banned_clear_skills == ("Shadow Assault",)
    maa_late = opt._deserialize_stage_spec(asdict(specs.MAA_SWORD_SPEC.stage("Late")))
    assert maa_late.allowed_clear_skills == ("Eviscerate", "Infernal Step")
    assert maa_late.allowed_boss_skills == ("Worldcutter",)


def test_zh_tw_notables_crypt_acolyte_and_spiral_into_mania() -> None:
    assert export._loc_anoint("Crypt Acolyte", "zh_TW") == "地穴侍僧"
    assert export._loc_anoint("Spiral into Mania", "zh_TW") == "狂熱漩渦"


def test_fill_unspent_passives_greedy_accepts_tiny_dip_and_respects_respec_zero() -> None:
    sp = specs.MAA_SWORD_SPEC
    st_act2 = sp.stage("Act 2")
    g = tg.TreeGraph(class_name=sp.class_name, roots={sp.tree_root})
    # Pick a tiny connected Duelist Act 2 tree with 1 unspent point.
    sh = [sp.tree_root]
    frontier = sorted(str(nb) for nb in g.adj[sp.tree_root] if not g.eff_nodes[str(nb)].get("ascendancyName"))
    assert frontier
    st = sim.BuildState(
        spec=sp,
        stage=st_act2,
        shared_nodes=tuple(sh),
        items=opt._assemble_stage_items(sp, st_act2, archetype="ev", weapon_base="Arced Blade"),
    )
    base_res = sim.evaluate_build_state(st)
    # Simulate a tiny -0.0005 objective dip on any added node — greedy fill must still allocate up to budget
    # (when legal and respec_cap allows), NOT leave unspent points behind.
    real_eval = sim.evaluate_build_state
    call_idx = {"n": 0}

    def _dipped_eval(state_arg: sim.BuildState, *a: object, **kw: object) -> sim.SimResult:
        res_arg = real_eval(state_arg, *a, **kw)
        if len(state_arg.shared_nodes) > len(sh) and call_idx["n"] < 200:
            call_idx["n"] += 1
            return sim.SimResult(
                **{
                    **res_arg.__dict__,
                    "objective": float(base_res.objective) - 0.0005,
                }
            )
        return res_arg

    with patch.object(sim, "evaluate_build_state", side_effect=_dipped_eval):
        filled_st, filled_res, chg = opt._fill_unspent_passives(
            st,
            base_res,
            g,
            {},
            opt.OptimizerConfig.fast(),
            prev_result=None,
        )
    assert chg is True
    assert len(filled_st.shared_nodes) > len(sh)
    assert filled_res.legal or len(filled_res.violations) <= len(base_res.violations)


def test_optimize_stage_resets_best_legal_rec_after_live_pob_feedback() -> None:
    src = Path(opt.__file__).read_text(encoding="utf-8")
    # Ensure the post-Step-4 live PoB2 verification reset and post-mutation live PoB2 re-verification are present.
    fn_src = inspect.getsource(opt.optimize_stage)
    assert "if pob_ver is not None:" in fn_src
    assert "best_legal_rec = (state, final_res, chosen_arch, graph, node_stats)" in fn_src
    assert "if _late_mutated and stage.min_pob_ehp > 0.0 and cfg.use_live_pob_feedback:" in fn_src
    assert "live_ch2" in src


def test_ci_incompatible_nodes_exclude_life_cost_chaos_and_event_horizon() -> None:
    required_blocked = {
        "27491",
        "33570",
        "51749",
        "57513",
        "52191",
        "54297",
        "24993",
        "43721",
        "9554",
        "49258",
        "25678",
        "9908",
        "39083",
    }
    assert required_blocked.issubset(opt._CI_INCOMPATIBLE_NODES)

    spec = specs.MONK_DAGGER_SPEC
    g = tg.TreeGraph(class_name=spec.class_name, roots={spec.tree_root})
    root = str(spec.tree_root)
    # Shortest path to CI (56349)
    from collections import deque

    dq: deque[tuple[str, list[str]]] = deque([(root, [root])])
    seen = {root}
    path_ci: list[str] = []
    while dq:
        cur, p = dq.popleft()
        if cur == sim.KS_CHAOS_INOCULATION:
            path_ci = p
            break
        for nb in g.adj.get(cur, ()):
            nbs = str(nb)
            if nbs not in seen and not g.eff_nodes.get(nbs, {}).get("ascendancyName"):
                seen.add(nbs)
                dq.append((nbs, [*p, nbs]))
    seed_nodes = [n for n in path_ci if n != root]
    weights = {nid: 1.0 for nid in g.eff_nodes}
    weights["52191"] = 1e6
    weights["54297"] = 1e6
    out = opt._enforce_clean_hygiene(
        seed_nodes,
        g,
        root,
        len(seed_nodes) + 8,
        weights,
        required_nodes={sim.KS_CHAOS_INOCULATION},
        forbidden_nodes=set(opt._CI_INCOMPATIBLE_NODES),
    )
    assert sim.KS_CHAOS_INOCULATION in out
    assert "52191" not in out
    assert "54297" not in out


def test_live_pob_ehp_feedback_prefers_higher_objective_among_passing_candidates() -> None:
    from sebbuild_poe2.core import ehp_gate, pob_ehp
    from sebbuild_poe2.unified import export as uexp

    sp = specs.MONK_DAGGER_SPEC
    st_chase = sp.stage("Chase")
    base_items = opt._assemble_stage_items(sp, st_chase, archetype="ev_es", weapon_base="Hexed Blade")
    base_st = sim.BuildState(spec=sp, stage=st_chase, shared_nodes=(sp.tree_root,), items=base_items)
    base_res = sim.evaluate_build_state(base_st)

    def _mk_cand(label: str, obj: float, est_ehp: float) -> tuple[sim.BuildState, sim.SimResult, str]:
        c_st = sim.BuildState(
            spec=sp,
            stage=st_chase,
            shared_nodes=(sp.tree_root,),
            items={
                **base_items,
                "Helm1": base_items["Helm1"].__class__(**{**base_items["Helm1"].__dict__, "name": label}),
            },
        )
        c_res = sim.SimResult(
            **{**base_res.__dict__, "legal": True, "violations": (), "objective": obj, "pob_ehp_est": est_ehp}
        )
        return (c_st, c_res, "ev_es")

    cur_res = sim.SimResult(
        **{
            **base_res.__dict__,
            "legal": False,
            "violations": ("Estimated PoB EHP 13000 <= Chase floor 15000",),
            "objective": 15.0,
            "pob_ehp_est": 13000.0,
        }
    )
    high_ehp_low_dps = _mk_cand("LowDpsFocus", 15.1, 19800.0)
    high_dps_pass = _mk_cand("HighDpsDualWield", 16.0, 17600.0)

    def _fake_eval(st_arg: sim.BuildState, *a: object, **kw: object) -> sim.SimResult:
        hn = st_arg.items["Helm1"].name
        if hn == "LowDpsFocus":
            return high_ehp_low_dps[1]
        if hn == "HighDpsDualWield":
            return high_dps_pass[1]
        return cur_res

    def _fake_xml(pk: object, force_ws: int = 1, validate: bool = True) -> str:
        st_arg = next(iter(pk.stages.values())).state  # type: ignore[attr-defined]
        return st_arg.items["Helm1"].name

    def _fake_measure(
        xml_txt: str, expected_weapon_set: int = 1, allow_partial_pack: bool = True
    ) -> dict[str, dict[str, float]]:
        ehp_map = {"LowDpsFocus": 18100.0, "HighDpsDualWield": 15800.0}
        val = ehp_map.get(xml_txt, 13000.0)
        return {
            "chase": {
                "total_ehp": val,
                "fire_res": 75.0,
                "cold_res": 75.0,
                "light_res": 75.0,
                "str": 200.0,
                "req_str": 100.0,
                "dex": 200.0,
                "req_dex": 100.0,
                "int": 200.0,
                "req_int": 100.0,
                "spirit": 150.0,
                "spirit_reserved": 120.0,
            }
        }

    cfg = opt.OptimizerConfig.fast()
    cfg = opt.OptimizerConfig(**{**cfg.__dict__, "use_live_pob_feedback": True})
    with (
        patch.object(ehp_gate, "has_live_pob_ehp_env", return_value=True),
        patch.object(uexp, "build_unified_pob2_xml", side_effect=_fake_xml),
        patch.object(pob_ehp, "measure_pob_ehp_detailed", side_effect=_fake_measure),
        patch.object(sim, "evaluate_build_state", side_effect=_fake_eval),
        patch.object(opt, "_whole_build_cost_within_budget", return_value=(True, 100.0, None)),
        patch.object(opt, "_plan_travel_map_for_state", return_value={}),
        patch.object(opt, "_repair_late_resistances", side_effect=lambda st_r, *a, **kw: st_r),
        patch.object(opt, "_load_gear_synth", return_value=None),
    ):
        opt._POB_WS_MEASURE_CACHE.clear()
        out_st, out_res, _, ws1, ws2, ver, chg = opt._apply_live_pob_ehp_feedback(
            base_st,
            cur_res,
            "ev_es",
            [high_ehp_low_dps, high_dps_pass],
            cfg,
            None,
        )
    assert chg is True
    assert ver == "v0.26.0"
    assert out_st.items["Helm1"].name == "HighDpsDualWield"
    assert out_res.objective == 16.0
    assert min(ws1 or 0.0, ws2 or 0.0) == 15800.0


def test_assemble_stage_items_ci_skips_scarlet_pendant() -> None:
    items = opt._assemble_stage_items(
        specs.MONK_DAGGER_SPEC,
        specs.MONK_DAGGER_SPEC.stage("Chase"),
        archetype="ev_es",
        weapon_base="Hexed Blade",
        ci_es_mode=True,
    )
    amu = items["Amulet1"]
    assert amu.base_name != "Scarlet Pendant"
    assert float((amu.computed_global or {}).get("mana_cost_to_life_pct", 0.0) or 0.0) == 0.0


def test_mageblood_chase_emits_bismuth_variant_with_max_variants_3() -> None:
    from sebbuild_poe2.unified import uniques_engine as ue

    variants = ue.synthesize_unique_variants(
        "Mageblood",
        "Belt1",
        specs.MONK_DAGGER_SPEC.stage("Chase"),
        {"inc_crit_chance": 10.0, "inc_as": 10.0},
        max_variants=3,
    )
    assert len(variants) == 3
    variant_ids = {meta["variant_id"] for _it, _p, meta in variants}
    assert len(variant_ids) == 3
    leg_lists = [meta["legacies"] for _it, _p, meta in variants]
    assert any("Quicksilver" in legs for legs in leg_lists)
    bis_items = [it for it, _p, meta in variants if "Bismuth" in meta["legacies"]]
    assert len(bis_items) == 1
    assert any("to all Elemental Resistances" in ln for ln in bis_items[0].all_explicit_lines())
    for rk in ("fire_res", "cold_res", "light_res"):
        assert float(bis_items[0].computed_global.get(rk, 0.0) or 0.0) >= 63.0


def test_live_pob_ehp_feedback_adds_calibrated_passive_tree_candidate() -> None:
    from sebbuild_poe2.core import ehp_gate, pob_ehp
    from sebbuild_poe2.unified import export as uexp

    sp = specs.MONK_DAGGER_SPEC
    st_chase = sp.stage("Chase")
    base_items = opt._assemble_stage_items(sp, st_chase, archetype="ev_es", weapon_base="Hexed Blade")
    base_st = sim.BuildState(spec=sp, stage=st_chase, shared_nodes=(sp.tree_root,), items=base_items)
    base_res = sim.evaluate_build_state(base_st)

    cur_res = sim.SimResult(
        **{
            **base_res.__dict__,
            "legal": True,
            "violations": (),
            "objective": 16.15,
            "pob_ehp_est": 15431.0,
        }
    )
    cal_res = sim.SimResult(
        **{
            **base_res.__dict__,
            "legal": True,
            "violations": (),
            "objective": 16.17,
            "pob_ehp_est": 17273.0,
        }
    )
    seen_min_ehps: list[float] = []

    def _fake_opt_tree(
        st_in: sim.BuildState, *a: object, **kw: object
    ) -> tuple[sim.BuildState, sim.SimResult, None, dict[str, dict[str, float]]]:
        seen_min_ehps.append(float(st_in.stage.min_pob_ehp))
        out_st = sim.BuildState(
            spec=sp,
            stage=st_in.stage,
            shared_nodes=(sp.tree_root,),
            items={
                **base_items,
                "Helm1": base_items["Helm1"].__class__(**{**base_items["Helm1"].__dict__, "name": "CalTreeWin"}),
            },
        )
        return out_st, cal_res, None, {}

    def _fake_eval(st_arg: sim.BuildState, *a: object, **kw: object) -> sim.SimResult:
        if st_arg.items["Helm1"].name == "CalTreeWin":
            return cal_res
        return cur_res

    def _fake_xml(pk: object, force_ws: int = 1, validate: bool = True) -> str:
        return next(iter(pk.stages.values())).state.items["Helm1"].name  # type: ignore[attr-defined]

    def _fake_measure(
        xml_txt: str, expected_weapon_set: int = 1, allow_partial_pack: bool = True
    ) -> dict[str, dict[str, float]]:
        ehp_val = 15821.5 if xml_txt == "CalTreeWin" else 14189.9
        return {
            "chase": {
                "total_ehp": ehp_val,
                "fire_res": 75.0,
                "cold_res": 75.0,
                "light_res": 75.0,
                "str": 200.0,
                "req_str": 100.0,
                "dex": 200.0,
                "req_dex": 100.0,
                "int": 200.0,
                "req_int": 100.0,
                "spirit": 150.0,
                "spirit_reserved": 120.0,
            }
        }

    cfg = opt.OptimizerConfig.full(max_workers=1)
    with (
        patch.object(ehp_gate, "has_live_pob_ehp_env", return_value=True),
        patch.object(uexp, "build_unified_pob2_xml", side_effect=_fake_xml),
        patch.object(pob_ehp, "measure_pob_ehp_detailed", side_effect=_fake_measure),
        patch.object(sim, "evaluate_build_state", side_effect=_fake_eval),
        patch.object(opt, "_optimize_passive_tree", side_effect=_fake_opt_tree),
        patch.object(opt, "_optimize_gear_beam", return_value=(base_st, cur_res, "ev_es", [])),
        patch.object(opt, "_whole_build_cost_within_budget", return_value=(True, 100.0, None)),
        patch.object(opt, "_plan_travel_map_for_state", return_value={}),
        patch.object(opt, "_repair_late_resistances", side_effect=lambda st_r, *a, **kw: st_r),
        patch.object(opt, "_load_gear_synth", return_value=None),
    ):
        opt._POB_WS_MEASURE_CACHE.clear()
        out_st, out_res, _, ws1, ws2, ver, chg = opt._apply_live_pob_ehp_feedback(
            base_st,
            cur_res,
            "ev_es",
            [],
            cfg,
            None,
        )
    assert seen_min_ehps and seen_min_ehps[0] > st_chase.min_pob_ehp
    assert out_st.stage == st_chase
    assert out_st.items["Helm1"].name == "CalTreeWin"
    assert out_res.objective == 16.17
    assert chg is True
    assert ver == "v0.26.0"
    assert min(ws1 or 0.0, ws2 or 0.0) == 15821.5


def test_free_gear_search_gets_minimum_floor_and_fair_slot_slice() -> None:
    import time

    sp = specs.MONK_DAGGER_SPEC
    st_chase = sp.stage("Chase")
    items = opt._assemble_stage_items(sp, st_chase, archetype="ev_es", weapon_base="Hexed Blade")
    st = sim.BuildState(spec=sp, stage=st_chase, shared_nodes=(sp.tree_root,), items=items)
    seen_deadlines: list[float | None] = []

    def _capture_free(
        st_in: sim.BuildState, res_in: sim.SimResult, *a: object, **kw: object
    ) -> tuple[sim.BuildState, sim.SimResult]:
        seen_deadlines.append(kw.get("deadline"))  # type: ignore[arg-type]
        return st_in, res_in

    expired_dl = time.perf_counter() - 10.0
    cfg = opt.OptimizerConfig.full(max_workers=1)
    cfg = opt.OptimizerConfig(**{**cfg.__dict__, "beam_rounds": 1})
    with patch.object(opt, "_run_universal_free_gear_search", side_effect=_capture_free):
        opt._optimize_gear_beam(st, cfg, deadline=expired_dl)

    assert len(seen_deadlines) == 1
    assert seen_deadlines[0] is not None
    assert seen_deadlines[0] >= time.perf_counter() + 30.0


def test_free_gear_search_pairs_mana_flask_for_mana_only_upgrade() -> None:
    from sebbuild_poe2.unified import gear_synth as gs
    from sebbuild_poe2.unified import uniques_engine as ue

    sp = specs.MONK_DAGGER_SPEC
    st_chase = sp.stage("Chase")
    base_items = opt._assemble_stage_items(sp, st_chase, archetype="ev_es", weapon_base="Hexed Blade")
    st = sim.BuildState(spec=sp, stage=st_chase, shared_nodes=(sp.tree_root,), items=base_items)
    base_res = sim.evaluate_build_state(st)
    r_inc = sim.SimResult(
        **{**base_res.__dict__, "legal": True, "violations": (), "objective": 15.5, "pob_ehp_est": 17000.0}
    )
    r_mana_bad = sim.SimResult(
        **{
            **base_res.__dict__,
            "legal": False,
            "violations": ("Boss mana unsustainable",),
            "objective": 13.5,
            "pob_ehp_est": 16500.0,
        }
    )
    r_rescued = sim.SimResult(
        **{**base_res.__dict__, "legal": True, "violations": (), "objective": 16.2, "pob_ehp_est": 16500.0}
    )
    cand_belt = base_items["Belt1"].__class__(**{**base_items["Belt1"].__dict__, "name": "SpeedBeltTest"})
    rescue_flask = base_items["ManaFlask1"].__class__(
        **{**base_items["ManaFlask1"].__dict__, "name": "RescuedManaFlask"}
    )

    def _fake_eval(st_arg: sim.BuildState, *a: object, **kw: object) -> sim.SimResult:
        if st_arg.items["Belt1"].name == "SpeedBeltTest":
            if st_arg.items["ManaFlask1"].name == "RescuedManaFlask":
                return r_rescued
            return r_mana_bad
        return r_inc

    def _fake_uniques(slot: str, *a: object, **kw: object) -> list[object]:
        return [(cand_belt, 10.0, {})] if slot == "Belt1" else []

    def _fake_flask(slot: str, *a: object, **kw: object) -> list[object]:
        return [rescue_flask] if slot == "ManaFlask1" else []

    cfg = opt.OptimizerConfig.full(max_workers=1)
    with (
        patch.object(ue, "all_legal_uniques_for_slot", side_effect=_fake_uniques),
        patch.object(gs, "synthesize_optimal_flask_or_charm", side_effect=_fake_flask),
        patch.object(gs, "synthesize_pareto_rares_for_slot", return_value=[]),
        patch.object(gs, "synthesize_combined_special_upgrades", return_value=[]),
        patch.object(sim, "evaluate_build_state", side_effect=_fake_eval),
        patch.object(opt, "_whole_build_cost_within_budget", return_value=(True, 10.0, None)),
        patch.object(opt, "_compute_gear_stat_weights_and_shadows", return_value=({}, {})),
    ):
        out_st, out_res = opt._run_universal_free_gear_search(st, r_inc, cfg, deadline=None)

    assert out_res.legal
    assert out_res.objective == 16.2
    assert out_st.items["Belt1"].name == "SpeedBeltTest"
    assert out_st.items["ManaFlask1"].name == "RescuedManaFlask"
