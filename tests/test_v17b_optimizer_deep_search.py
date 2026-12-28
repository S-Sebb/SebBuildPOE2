"""Focused unit tests for Wave 17b optimizer deep search, budget enforcement, and lossless serialization."""

from __future__ import annotations

import copy
import json
import types
from typing import Any

from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import get_build_spec


def _make_base_late_state() -> sim.BuildState:
    spec = get_build_spec("monk_dagger")
    stage = spec.stage("late")
    st, _graph, _ns, _arch = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    return st


def _attach_expensive_lineage(st: sim.BuildState, support_name: str = "Atziri's Communion") -> None:
    sk_list = list(st.skills)
    if sk_list:
        first = sk_list[0]
        sk_list[0] = sim.EquippedSkill(
            first.name,
            (support_name, *first.supports),
            first.gem_lv,
            first.quality,
            first.weapon_sets,
            first.role,
            True,
        )
    else:
        legal = [sk for sk in cat.legal_skills_for_spec(st.spec, st.stage) if not sk.is_persistent]
        sk_name = legal[0].name
        sk_list.append(sim.EquippedSkill(sk_name, (support_name,), 20, 20, frozenset({1, 2}), "boss"))
    st.skills = tuple(sk_list)


def test_literal_item_serialization_roundtrip_wave16_fields() -> None:
    aff_des = im.ValidatedAffix(
        table="desecrated",
        mod_name="DesecratedTest",
        gen="P",
        level=75,
        families=("Desecrated",),
        values=(42.0,),
        text="+42% increased Physical Damage",
        affix_tier=1,
        is_desecrated=True,
        is_essence=False,
    )
    aff_ess = im.ValidatedAffix(
        table="essence",
        mod_name="EssenceTest",
        gen="S",
        level=70,
        families=("Essence",),
        values=(35.0,),
        text="+35% to Fire Resistance",
        affix_tier=1,
        is_desecrated=False,
        is_essence=True,
    )
    item = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Rare",
        name="Test Carapace",
        base_name="Sleek Jacket",
        ilvl=82,
        quality=20,
        affixes=[aff_des, aff_ess],
        corrupted=True,
        corrupted_implicit_lines=("+1 to Level of all Skill Gems",),
        is_corrupted=True,
        is_sanctified=True,
    )
    ser = opt.serialize_literal_item(item)
    assert isinstance(ser["corrupted_implicit_lines"], list)
    raw = json.dumps(ser)
    back = opt.deserialize_literal_item(json.loads(raw))
    assert back.is_corrupted is True
    assert back.corrupted is True
    assert back.is_sanctified is True
    assert back.corrupted_implicit_lines == ("+1 to Level of all Skill Gems",)
    assert back.affixes[0].is_desecrated is True
    assert back.affixes[0].is_essence is False
    assert back.affixes[1].is_desecrated is False
    assert back.affixes[1].is_essence is True

    # Old serialized JSON without Wave 16 keys should default cleanly to False / ().
    legacy_dict = dict(ser)
    for k in ("corrupted", "is_corrupted", "is_sanctified", "corrupted_implicit_lines"):
        legacy_dict.pop(k, None)
    legacy_dict["affixes"] = [
        {ak: av for ak, av in a.items() if ak not in ("is_desecrated", "is_essence")} for a in ser["affixes"]
    ]
    legacy_back = opt.deserialize_literal_item(legacy_dict)
    assert legacy_back.is_corrupted is False
    assert legacy_back.corrupted is False
    assert legacy_back.is_sanctified is False
    assert legacy_back.corrupted_implicit_lines == ()
    assert legacy_back.affixes[0].is_desecrated is False
    assert legacy_back.affixes[0].is_essence is False


def test_optimizer_config_full_tuned() -> None:
    cfg = opt.OptimizerConfig.full()
    assert cfg.outer_rounds == 3
    assert cfg.stage_time_budget_s == 120.0


def test_whole_build_cost_within_budget_rejects_expensive_lineage_and_rares() -> None:
    st = _make_base_late_state()
    assert st.stage.budget_cap_div == 40.0
    # Attach an expensive Lineage support (Atziri's Communion > 40 Div) onto a boss/primary skill.
    _attach_expensive_lineage(st)

    ok, total_div, bd = opt._whole_build_cost_within_budget(st)
    assert ok is False
    assert total_div > 40.0
    assert bd.lineage_div > 40.0
    assert any("total build cost" in v for v in bd.violations)


def test_repair_whole_build_budget_repairs_over_budget_state() -> None:
    st = _make_base_late_state()
    # Add expensive Lineage support + corrupted/desecrated/essence rare item.
    _attach_expensive_lineage(st)

    body = copy.copy(st.items["BodyArmour1"])
    body.is_corrupted = True
    body.corrupted = True
    body.is_sanctified = True
    body.corrupted_implicit_lines = ("+1 to Level of all Skill Gems",)
    body.affixes = [
        *body.affixes,
        im.ValidatedAffix(
            table="desecrated",
            mod_name="ExpensiveDes",
            gen="P",
            level=82,
            families=("Life",),
            values=(120.0,),
            text="+120 to maximum Life",
            affix_tier=1,
            is_desecrated=True,
        ),
    ]
    st.items = {**st.items, "BodyArmour1": body}

    ok_before, tot_before, _ = opt._whole_build_cost_within_budget(st)
    assert ok_before is False
    assert tot_before > 40.0

    res_before = sim.evaluate_build_state(st)
    repaired_st, _repaired_res = opt._repair_whole_build_budget(st, res_before, opt.OptimizerConfig.fast())
    ok_after, tot_after, bd_after = opt._whole_build_cost_within_budget(repaired_st)
    assert tot_after < tot_before
    assert ok_after is True, f"Expected repaired cost <= 40 Div, got {tot_after:.2f}, violations={bd_after.violations}"
    assert tot_after <= float(st.stage.budget_cap_div) + 1e-6


def test_coupled_2slot_and_knapsack_sweep_accepts_legal_upgrade(monkeypatch: Any) -> None:
    st = _make_base_late_state()
    base_res = sim.evaluate_build_state(st)
    cfg = opt.OptimizerConfig.fast()

    # Build a synthetic high-value ring and cheap replacement belt.
    ring_hi = copy.copy(st.items["Ring1"])
    ring_hi.name = "Synthetic Knapsack Ring"
    belt_lo = copy.copy(st.items["Belt1"])
    belt_lo.name = "Synthetic Budget Belt"

    def _fake_eval(cand: sim.BuildState) -> sim.SimResult:
        r_obj = float(base_res.objective)
        if cand.items.get("Ring1") is not None and cand.items["Ring1"].name == "Synthetic Knapsack Ring":
            r_obj += 5.0
        return types.SimpleNamespace(
            objective=r_obj,
            legal=True,
            violations=(),
            boss=base_res.boss,
            clear=base_res.clear,
            expedition=base_res.expedition,
            pob_ehp_est=base_res.pob_ehp_est,
            item_rarity_pct=0.0,
        )  # type: ignore[return-value]

    def _fake_cost(state_or_items: Any, stage: Any = None, **_kw: Any) -> econ.BuildCostBreakdown:
        items = state_or_items.items if hasattr(state_or_items, "items") else state_or_items
        has_hi = items.get("Ring1") is not None and items["Ring1"].name == "Synthetic Knapsack Ring"
        has_lo = items.get("Belt1") is not None and items["Belt1"].name == "Synthetic Budget Belt"
        total = 35.0 + (15.0 if has_hi else 0.0) - (12.0 if has_lo else 0.0)
        viols = () if total <= 40.0 else (f"total {total} > 40",)
        return econ.BuildCostBreakdown(
            rares_div=total,
            uniques_div=0.0,
            special_mods_div=0.0,
            socketables_div=0.0,
            lineage_div=0.0,
            jewels_div=0.0,
            anoint_div=0.0,
            total_div=total,
            budget_cap_div=40.0,
            per_slot_cap_div=15.0,
            per_slot_div={"Ring1": 20.0 if has_hi else 5.0, "Belt1": 3.0 if has_lo else 15.0},
            itemized_notes=(),
            violations=viols,
        )

    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval)
    monkeypatch.setattr(econ, "estimate_build_total_cost_div", _fake_cost)
    monkeypatch.setattr(
        opt, "_single_item_cost_div", lambda it, _t: 3.0 if it.name == "Synthetic Budget Belt" else 15.0
    )

    out_st, out_res = opt._run_coupled_2slot_and_knapsack_sweep(
        st,
        _fake_eval(st),
        pareto_pool={},
        over_budget_hi={"Ring1": [(ring_hi, float(base_res.objective) + 5.0, 50.0)]},
        cheap_pool={"Belt1": [(belt_lo, 3.0)]},
        config=cfg,
        stage_attr_bud=None,
    )
    assert out_st.items["Ring1"].name == "Synthetic Knapsack Ring"
    assert out_st.items["Belt1"].name == "Synthetic Budget Belt"
    assert float(out_res.objective) == float(base_res.objective) + 5.0
