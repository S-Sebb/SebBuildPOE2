"""Regression tests for v14 optimizer fixes in ``sebbuild_poe2.unified.optimizer``."""

from __future__ import annotations

import copy
from types import SimpleNamespace

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs


def _make_stage(
    *,
    stage_num: int = 9,
    tier: str = "late",
    char_lv: int = 90,
    budget_cap_div: float | None = 20.0,
    min_fun_criteria: int = 0,
    min_item_rarity: float = 0.0,
) -> specs.StageSpec:
    return specs.StageSpec(
        stage_num=stage_num,
        name=f"Stage {stage_num}",
        tier=tier,  # type: ignore[arg-type]
        char_lv=char_lv,
        passive_budget=100,
        asc_pts=8,
        ilvl_cap=82,
        max_support_tier=3,
        allow_lineage=True,
        max_links=6,
        budget_cap_div=budget_cap_div,
        require_ele_res_cap=True,
        min_pob_ehp=10000.0,
        max_respec_from_prev=None,
        min_fun_criteria=min_fun_criteria,
        min_item_rarity=min_item_rarity,
    )


def _fake_sim_result(
    *,
    objective: float,
    legal: bool = True,
    violations: tuple[str, ...] = (),
    pob_ehp_est: float = 15000.0,
    fun_met: int = 0,
    item_rarity_pct: float = 0.0,
) -> SimpleNamespace:
    return SimpleNamespace(
        objective=objective,
        legal=legal,
        violations=list(violations),
        pob_ehp_est=pob_ehp_est,
        fun_criteria_met=fun_met,
        ws1_stats=SimpleNamespace(item_rarity_pct=item_rarity_pct, gear_stats={"item_rarity": item_rarity_pct}),
        ws2_stats=SimpleNamespace(item_rarity_pct=item_rarity_pct, gear_stats={"item_rarity": item_rarity_pct}),
    )


def test_select_diverse_rare_bases_offhand_weapon_and_armour() -> None:
    all_bases = list(cat.all_base_items().values())

    # Offhand1: Foci, Bucklers, Shields, Quivers all represented (not 6 Shields).
    oh_bases = [b for b in all_bases if b.item_class in ("Foci", "Bucklers", "Shields", "Quivers")]
    picked_oh = opt._select_diverse_rare_bases(oh_bases, "Offhand1", top_k=6)
    oh_classes = {b.item_class for b in picked_oh}
    assert {"Foci", "Bucklers", "Shields", "Quivers"}.issubset(oh_classes)

    # Multi-class Weapon1: all provided weapon classes represented.
    w_classes = ("One Hand Swords", "Daggers", "Two Hand Maces", "Bows")
    w_bases = [b for b in all_bases if b.item_class in w_classes]
    picked_w = opt._select_diverse_rare_bases(w_bases, "Weapon1", top_k=6)
    assert set(w_classes).issubset({b.item_class for b in picked_w})

    # BodyArmour1: pure-ES and pure-AR bases included alongside EV/hybrid.
    ba_bases = [b for b in all_bases if b.item_class == "Body Armours"]
    picked_ba = opt._select_diverse_rare_bases(ba_bases, "BodyArmour1", top_k=6)
    assert any(b.base_armour == 0 and b.base_evasion == 0 and b.base_es > 0 for b in picked_ba)
    assert any(b.base_evasion == 0 and b.base_es == 0 and b.base_armour > 0 for b in picked_ba)


def test_free_search_score_legality_and_fun_dominate_objective() -> None:
    stage = _make_stage(min_fun_criteria=2)
    legal_low = _fake_sim_result(objective=1.0, legal=True, fun_met=2)
    illegal_high = _fake_sim_result(objective=51.0, legal=False, violations=("LOW_RES",), fun_met=2)
    assert opt._free_search_score(legal_low, stage) > opt._free_search_score(illegal_high, stage)  # type: ignore[arg-type]

    fun_pass = _fake_sim_result(objective=1.0, legal=True, fun_met=2)
    fun_fail = _fake_sim_result(objective=51.0, legal=True, fun_met=1)
    assert opt._free_search_score(fun_pass, stage) > opt._free_search_score(fun_fail, stage)  # type: ignore[arg-type]


def test_kalandra_ring_pair_and_amulet_anoint_sync() -> None:
    kt = im.LiteralItem(slot="Ring1", rarity="Unique", name="Kalandra's Touch", base_name="Ring", ilvl=80, quality=0)
    kt2 = copy.copy(kt)
    kt2.slot = "Ring2"
    assert opt._violates_kalandra_ring_pair({"Ring1": kt, "Ring2": kt2}) is True

    am_old = im.LiteralItem(
        slot="Amulet1",
        rarity="Rare",
        name="Old Amulet",
        base_name="Gold Amulet",
        ilvl=80,
        quality=0,
        anoint_node="12345",
        anoint_name="Test Notable",
    )
    am_new = im.LiteralItem(
        slot="Amulet1", rarity="Unique", name="New Amulet", base_name="Gold Amulet", ilvl=80, quality=0
    )
    stage = _make_stage()
    cur_st = sim.BuildState(spec=specs.MAA_SWORD_SPEC, stage=stage, anoint_node="12345", items={"Amulet1": am_old})
    cand_st = copy.copy(cur_st)
    synced = opt._sync_amulet_anoint_for_swap(cand_st, cur_st, "Amulet1", am_new)
    assert synced.anoint_node == "12345"
    assert synced.anoint_name == "Test Notable"
    assert cand_st.anoint_node == "12345"
