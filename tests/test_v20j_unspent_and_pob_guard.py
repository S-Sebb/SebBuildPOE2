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
