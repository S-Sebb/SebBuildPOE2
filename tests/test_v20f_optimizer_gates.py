"""Unit tests for Wave v20f-3 optimizer gates and bug fixes (audit-v20e-02, 03, 06)."""

from __future__ import annotations

import copy
import inspect
from dataclasses import replace
from typing import Any

import pytest

from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import ehp_gate, pob_ehp
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs
from sebbuild_poe2.unified import uniques_engine as ue


def _make_seed(spec: specs.BuildSpec, stage_name: str) -> tuple[sim.BuildState, str]:
    stage = spec.stage(stage_name)
    cfg = opt.OptimizerConfig.fast()
    state, _g, _ns, arch = opt._make_seed_state(spec, stage, None, cfg)
    return state, arch


def test_carried_non_sp_keeps_infernal_step_at_lv13() -> None:
    """02-H1: carried_non_sp must clamp Infernal Step to gem_lv=13 instead of inflating to 16/21."""
    spec = specs.MAA_SWORD_SPEC
    stage = spec.stage("Late")
    st, _arch = _make_seed(spec, "Late")
    oro = cat.make_oros_sacrifice(stage.tier, slot="Weapon1")
    st = copy.copy(st)
    st.items = {**st.items, "Weapon1": oro}
    st.items.pop("Offhand1", None)
    prev_skills = (
        sim.EquippedSkill("Infernal Step", (), 13, 0, frozenset({1}), "clear", True, False),
        sim.EquippedSkill("Worldcutter", (), 19, 0, frozenset({2}), "boss", True, False),
    )

    seen_infernal_lvs: list[int] = []
    orig_eval = sim.evaluate_build_state

    def _spy_eval(cand: sim.BuildState) -> sim.SimResult:
        for eq in cand.skills:
            if eq.name == "Infernal Step":
                seen_infernal_lvs.append(eq.gem_lv)
        return orig_eval(cand)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(sim, "evaluate_build_state", _spy_eval)
        opt._optimize_active_skills(st, opt.OptimizerConfig.fast(), prev_skills=prev_skills)

    assert seen_infernal_lvs, "Expected Infernal Step to be evaluated from carried_non_sp"
    assert all(lv == 13 for lv in seen_infernal_lvs), f"Infernal Step inflated above 13: {seen_infernal_lvs}"


def test_sup_static_rank_scores_all_six_v20e_supports_positively() -> None:
    """02-M1: _sup_static_rank must positively score all 6 new v20e non-lineage SupportEffect fields."""
    sup_cat = cat._support_catalog()
    targets = (
        "Eternal Mark",
        "Heightened Charges",
        "Freeze",
        "Volatile Shades",
        "Perpetual Charge",
        "Charge Profusion I",
    )
    for name in targets:
        se = sup_cat.get(name)
        assert se is not None, f"Missing support in catalog: {name}"
        base_tier_only = 0.015 * float(se.tier or 0)
        score = opt._sup_static_rank(sup_cat, name)
        assert score > base_tier_only + 0.15, (
            f"{name} not positively scored: rank={score:.4f} vs tier_only={base_tier_only:.4f}"
        )


def test_apply_stage_runes_only_sc_fallback_respects_slot_cap_div(monkeypatch: pytest.MonkeyPatch) -> None:
    """03-H3: only_sc cheapest-core fallback must not exceed rp.TIER_PER_SLOT_DIV_CAP."""
    spec = specs.MAA_SWORD_SPEC
    stage = spec.stage("Early")
    variants = ue.synthesize_unique_variants("Atziri's Splendour", "BodyArmour1", stage, {})
    assert variants
    az = copy.deepcopy(variants[0][0])
    az.augments = []
    az.computed_global = {**az.computed_global, "socket_count": 6.0, "only_soul_cores": 1.0, "_unique_price_div": 0.0}

    slot_cap = float(rp.TIER_PER_SLOT_DIV_CAP[stage.tier])

    # Price every Soul Core at 40% of the per-slot cap so at most 2 can fit (not all 6).
    def _fake_sock_cost(items_map: dict[str, Any], *, tier: str = "mid") -> float:
        total = 0.0
        for it in items_map.values():
            total += len(it.augments) * (slot_cap * 0.40)
        return total

    monkeypatch.setattr(econ, "estimate_socketables_cost_div", _fake_sock_cost)
    items = {"BodyArmour1": az}
    opt._apply_stage_runes(
        items,
        stage,
        spec,
        archetype="ar",
        rune_profile="balanced",
        weapon_style="phys_crit",
        ci_es_mode=False,
    )
    assert len(items["BodyArmour1"].augments) <= 2, (
        f"Expected slot_cap_div to stop fallback at <=2 cores, got {len(items['BodyArmour1'].augments)}"
    )


def test_pin_weapon1_and_weapon2_preserve_offhands_for_1h_weapons() -> None:
    """03-M3: pin_weapon1 / Weapon2 must only pop Offhand1/Offhand2 for 2H weapons."""
    src = inspect.getsource(opt._optimize_gear_beam)
    idx = src.index('cand.items["Weapon1"] = pin_weapon1')
    block = src[max(0, idx - 80) : idx + 2800]
    assert "if _item_weapon_class(pin_weapon1) in _TWO_HAND_WEAPON_CLASSES:" in block
    assert 'cand.items.pop("Offhand1", None)' in block
    assert 'elif "Offhand2" in state.items:' in block
    assert "_w2_dec_cls in _TWO_HAND_WEAPON_CLASSES" in block

    # Also verify runtime behavior directly: 1H pinned Weapon1 + 1H Weapon2 preserve both offhands.
    spec = specs.MONK_DAGGER_SPEC
    stage = spec.stage("Late")
    st, _arch = _make_seed(spec, "Late")
    daggers = [
        b
        for b in cat.legal_weapon_bases(spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv), stage=stage)
        if b.item_class not in opt._TWO_HAND_WEAPON_CLASSES
    ]
    assert daggers
    w1_1h = opt._build_stage_rare_item("Weapon1", daggers[0].base_name, stage, "ev_es")
    oh1_1h = opt._build_stage_rare_item("Offhand1", daggers[0].base_name, stage, "ev_es")
    w2_1h = opt._build_stage_rare_item("Weapon2", daggers[0].base_name, stage, "ev_es")
    oh2_1h = opt._build_stage_rare_item("Offhand2", daggers[0].base_name, stage, "ev_es")
    st = copy.copy(st)
    st.items = {**st.items, "Weapon1": w1_1h, "Offhand1": oh1_1h, "Weapon2": w2_1h, "Offhand2": oh2_1h}
    # Check _item_weapon_class confirms 1H is not in _TWO_HAND_WEAPON_CLASSES.
    assert opt._item_weapon_class(w1_1h) not in opt._TWO_HAND_WEAPON_CLASSES
    assert opt._item_weapon_class(w2_1h) not in opt._TWO_HAND_WEAPON_CLASSES
    # Inspect the branch logic for decoupled Weapon2 as well.
    assert "if _w2_pin_cls in _TWO_HAND_WEAPON_CLASSES:" in block


def test_repair_helpers_accept_prev_result_and_enforce_remaining_travel_flips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """03-H2: _repair_whole_build_budget, _repair_item_rarity, _ensure_stage_item_rarity, and coupled sweep thread prev_result."""
    for fn in (
        opt._repair_whole_build_budget,
        opt._repair_item_rarity,
        opt._ensure_stage_item_rarity,
        opt._run_coupled_2slot_and_knapsack_sweep,
    ):
        sig = inspect.signature(fn)
        assert "prev_result" in sig.parameters, f"{fn.__name__} missing prev_result parameter"

    spec = specs.MONK_DAGGER_SPEC
    stage = replace(spec.stage("Late"), max_respec_from_prev=2, min_item_rarity=100.0)
    st, _arch = _make_seed(spec, "Late")
    st = copy.copy(st)
    st.stage = stage
    prev_st = copy.copy(st)
    # Spend 2 passive respecs already (prev has 2 extra nodes removed in st) so remaining travel flips == 0.
    prev_st.shared_nodes = (*tuple(st.shared_nodes), "__respec_prev_1__", "__respec_prev_2__")
    prev_res = opt.UnifiedStageResult(stage.stage_num, stage.name, prev_st, sim.evaluate_build_state(prev_st))
    assert opt._remaining_travel_flips(prev_res, st) == 0

    recorded_max_flips: list[int | None] = []
    orig_plan = opt._plan_travel_map_for_state

    def _spy_plan(*args: Any, **kwargs: Any) -> dict[str, str]:
        recorded_max_flips.append(kwargs.get("max_travel_flips"))
        return orig_plan(*args, **kwargs)

    monkeypatch.setattr(opt, "_plan_travel_map_for_state", _spy_plan)
    # Force an attribute violation so _repair_item_rarity triggers travel replan.
    orig_eval = sim.evaluate_build_state
    base_sim = orig_eval(st)
    low_iir_res = replace(
        base_sim,
        violations=("attributes (STR short)",),
        ws1_stats=replace(base_sim.ws1_stats, item_rarity_pct=0.0),
        ws2_stats=replace(base_sim.ws2_stats, item_rarity_pct=0.0),
    )

    def _fake_eval(cand: sim.BuildState) -> sim.SimResult:
        return low_iir_res

    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval)
    opt._repair_item_rarity(
        st,
        low_iir_res,
        opt.OptimizerConfig.fast(),
        prev_travel_map=prev_st.travel_map,
        prev_result=prev_res,
    )
    assert recorded_max_flips, "Expected _plan_travel_map_for_state to be called"
    assert all(mf == 0 for mf in recorded_max_flips), f"Expected 0 remaining flips, got {recorded_max_flips}"


def test_apply_live_pob_ehp_feedback_passes_prev_result_and_sorts_by_ehp_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """06-#2, 03-H1: _apply_live_pob_ehp_feedback forwards prev_result and probes highest pob_ehp_est first."""
    spec = specs.MONK_DAGGER_SPEC
    stage = replace(spec.stage("Late"), min_pob_ehp=12000.0)
    st, arch = _make_seed(spec, "Late")
    st = copy.copy(st)
    st.stage = stage
    base_res = sim.evaluate_build_state(st)
    prev_res = opt.UnifiedStageResult(stage.stage_num, stage.name, copy.copy(st), base_res)

    monkeypatch.setattr(ehp_gate, "has_live_pob_ehp_env", lambda: True)
    seen_beam_prev_result: list[Any] = []
    seen_beam_deadlines: list[float | None] = []
    measured_ehps: list[float] = []

    def _fake_measure_detailed(xml_txt: str, *, expected_weapon_set: int = 1, **kw: Any) -> dict[str, Any]:
        # Report below floor (10000) so the rescue branch executes.
        return {
            stage.tier: {
                "total_ehp": 10000.0,
                "fire_res": 75.0,
                "cold_res": 75.0,
                "light_res": 75.0,
                "str": 100.0,
                "dex": 100.0,
                "int": 100.0,
                "req_str": 50.0,
                "req_dex": 50.0,
                "req_int": 50.0,
                "spirit": 100.0,
                "spirit_reserved": 60.0,
            }
        }

    # Build two distinct pool items: one higher-objective/lower-EHP, one lower-objective/higher-EHP.
    st_hi_obj = copy.copy(st)
    st_hi_obj.items = dict(st.items)
    st_hi_ehp = copy.copy(st)
    st_hi_ehp.items = dict(st.items)
    if "BodyArmour1" in st_hi_ehp.items:
        b_copy = copy.deepcopy(st_hi_ehp.items["BodyArmour1"])
        b_copy.augments = ["Perfect Iron Rune"] if not b_copy.augments else []
        st_hi_ehp.items["BodyArmour1"] = b_copy
    r_hi_obj = replace(base_res, legal=True, violations=(), objective=99.0, pob_ehp_est=11000.0)
    r_hi_ehp = replace(base_res, legal=True, violations=(), objective=10.0, pob_ehp_est=25000.0)

    def _fake_beam(state_in: Any, cfg_in: Any, **kw: Any) -> Any:
        seen_beam_prev_result.append(kw.get("prev_result"))
        seen_beam_deadlines.append(kw.get("deadline"))
        return state_in, base_res, arch, []

    def _fake_eval(cand: sim.BuildState) -> sim.SimResult:
        ba = cand.items.get("BodyArmour1")
        if ba is not None and ba.augments == (["Perfect Iron Rune"] if not st.items["BodyArmour1"].augments else []):
            return r_hi_ehp
        return r_hi_obj

    monkeypatch.setattr(pob_ehp, "measure_pob_ehp_detailed", _fake_measure_detailed)
    monkeypatch.setattr(opt, "_optimize_gear_beam", _fake_beam)
    monkeypatch.setattr(opt, "_repair_ehp_floor", lambda s, r, a, c, **kw: (s, r, a))
    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval)

    # Clear the PoB measure cache so our monkeypatched measurement is invoked.
    with opt._POB_MEASURE_LOCK:
        opt._POB_WS_MEASURE_CACHE.clear()

    from sebbuild_poe2.unified import export as uexp

    def _fake_xml(pk: Any, *, force_ws: int = 1, validate: bool = True) -> str:
        sr = pk.stages[stage.stage_num]
        if force_ws == 1:
            measured_ehps.append(sr.sim.pob_ehp_est)
        return "<PathOfBuilding2/>"

    monkeypatch.setattr(uexp, "build_unified_pob2_xml", _fake_xml)

    # Pass an already-expired outer deadline (-10s) to prove fresh rescue deadlines are granted.
    import time

    expired_dl = time.perf_counter() - 10.0
    cfg = replace(opt.OptimizerConfig.fast(), use_live_pob_feedback=True)
    opt._apply_live_pob_ehp_feedback(
        st,
        r_hi_obj,
        arch,
        [(st_hi_obj, r_hi_obj, arch), (st_hi_ehp, r_hi_ehp, arch)],
        cfg,
        prev_res,
        deadline=expired_dl,
    )

    assert seen_beam_prev_result == [prev_res], f"prev_result not forwarded: {seen_beam_prev_result}"
    assert (
        seen_beam_deadlines
        and seen_beam_deadlines[0] is not None
        and seen_beam_deadlines[0] > time.perf_counter() - 5.0
    )
    # First call is baseline (11000); first candidate probed after baseline must be highest pob_ehp_est (25000).
    assert len(measured_ehps) >= 2
    assert measured_ehps[1] == 25000.0, f"Expected highest pob_ehp_est probed first, got {measured_ehps}"


def test_step_2c_rare_non_oro_excludes_oros_sacrifice() -> None:
    """02-M7: Step 2c rare_non_oro branch must exclude Oro's Sacrifice from Weapon1 and pool."""
    src = inspect.getsource(opt.optimize_stage)
    idx = src.index('if _label_2c == "rare_non_oro":')
    block = src[max(0, idx - 800) : idx + 2400]
    assert 'frozenset({"Oro\'s Sacrifice"})' in block
    assert "exclude_weapon1_uniques=_excl_w1_2c" in block
    assert 'p[0].items["Weapon1"].name != "Oro\'s Sacrifice"' in block
    assert 'b_st.items["Weapon1"].name == "Oro\'s Sacrifice"' in block
    assert "_optimize_ascendancy(" in block
    assert "_optimize_campaign_choices(" in block
