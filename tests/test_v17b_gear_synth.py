"""Wave 17b tests for nonlinear gear scoring, policy-sealed special mods, and Pareto rares."""

from __future__ import annotations

import pytest

from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified.specs import StageSpec


def _stage(
    *,
    stage_num: int = 9,
    name: str = "Late Endgame",
    tier: str = "late",
    char_lv: int = 95,
    ilvl_cap: int = 82,
    budget_cap_div: float | None = 40.0,
) -> StageSpec:
    return StageSpec(
        stage_num=stage_num,
        name=name,
        tier=tier,  # type: ignore[arg-type]
        char_lv=char_lv,
        passive_budget=110,
        asc_pts=8,
        ilvl_cap=ilvl_cap,
        max_support_tier=5,
        allow_lineage=(tier == "chase"),
        max_links=6,
        budget_cap_div=budget_cap_div if budget_cap_div is not None else 1000.0,
        require_ele_res_cap=True,
        min_pob_ehp=10000.0,
        max_respec_from_prev=None,
    )


def _sample_rare_body(stage: StageSpec, archetype: str = "ar") -> im.LiteralItem:
    bases = gs.all_legal_bases_for_slot("BodyArmour", stage, archetype=archetype)
    assert bases
    return gs.synthesize_optimal_rare(
        "BodyArmour",
        bases[0],
        stage,
        {"life": 1.0, "armour": 1.0, "es": 1.0, "fire_res": 1.0, "cold_res": 1.0, "light_res": 1.0},
    )


def test_nonlinear_weapon_dps_synergy_beats_equal_linear_flats() -> None:
    sword = im.BaseItemDef(
        base_name="Test Sword",
        item_class="One Hand Swords",
        req_lv=60,
        phys_min=40.0,
        phys_max=60.0,
        base_crit=5.0,
        base_aps=1.5,
    )
    eff_w = {"weapon_dps": 1.0, "pdps": 1.0}
    # Linear pre-scores are intentionally tied (50.0 each) so naive additive scoring
    # is indifferent between (flat1 + flat2) and (flat1 + pct_phys).
    flat1 = {
        "mod_name": "FlatPhysA",
        "family": ("FlatPhysA",),
        "generation": "P",
        "affix_tier": 2,
        "attr_cost": 0,
        "local_stats": {"phys_min": 20.0, "phys_max": 30.0},
        "parsed_stats": {},
    }
    flat2 = {
        "mod_name": "FlatPhysB",
        "family": ("FlatPhysB",),
        "generation": "P",
        "affix_tier": 2,
        "attr_cost": 0,
        "local_stats": {"phys_min": 20.0, "phys_max": 30.0},
        "parsed_stats": {},
    }
    pct_phys = {
        "mod_name": "PctPhys",
        "family": ("PctPhys",),
        "generation": "P",
        "affix_tier": 2,
        "attr_cost": 0,
        "local_stats": {"phys_pct": 60.0},
        "parsed_stats": {},
    }
    # With nonlinear weapon scoring, flat + %phys MUST beat flat1 + flat2.
    chosen = gs._select_optimal_affixes(
        [(50.0, flat1), (50.0, flat2), (50.0, pct_phys)],
        [],
        max_p=2,
        max_s=0,
        max_mods=2,
        max_t1=0,
        max_t2=2,
        max_attr_cost=None,
        base_def=sword,
        quality=20,
        eff_w=eff_w,
        is_weapon=True,
        is_armour=False,
    )
    names = {a["mod_name"] for a in chosen}
    assert "PctPhys" in names
    assert len(names & {"FlatPhysA", "FlatPhysB"}) == 1


def test_nonlinear_armour_es_synergy_beats_equal_linear_flats() -> None:
    robe = im.BaseItemDef(
        base_name="Test Robe",
        item_class="Body Armours",
        req_lv=60,
        base_es=150.0,
    )
    eff_w = {"flat_es": 1.0}
    # Linear pre-scores are intentionally tied (100.0 each).
    flat_es_1 = {
        "mod_name": "FlatESA",
        "family": ("FlatESA",),
        "generation": "P",
        "affix_tier": 2,
        "attr_cost": 0,
        "local_stats": {"es_flat": 80.0},
        "parsed_stats": {},
    }
    flat_es_2 = {
        "mod_name": "FlatESB",
        "family": ("FlatESB",),
        "generation": "P",
        "affix_tier": 2,
        "attr_cost": 0,
        "local_stats": {"es_flat": 80.0},
        "parsed_stats": {},
    }
    # On base_es=150 with quality=20:
    # flat1 + flat2 => (150+160)*1.2 - 150*1.2 = 192.0
    # flat1 + 60% ES => (150+80)*1.8 - 150*1.2 = 414 - 180 = 234.0
    pct_es = {
        "mod_name": "PctES",
        "family": ("PctES",),
        "generation": "P",
        "affix_tier": 2,
        "attr_cost": 0,
        "local_stats": {"es_pct": 60.0},
        "parsed_stats": {},
    }
    # Also confirm hybrid inc_ar_es / inc_ev_es / inc_ar_ev_es keys are handled.
    hybrid_es = {
        "mod_name": "HybridAR_ES",
        "family": ("HybridAR_ES",),
        "generation": "P",
        "affix_tier": 2,
        "attr_cost": 0,
        "local_stats": {"inc_ar_es": 60.0},
        "parsed_stats": {},
    }
    chosen = gs._select_optimal_affixes(
        [(100.0, flat_es_1), (100.0, flat_es_2), (100.0, pct_es)],
        [],
        max_p=2,
        max_s=0,
        max_mods=2,
        max_t1=0,
        max_t2=2,
        max_attr_cost=None,
        base_def=robe,
        quality=20,
        eff_w=eff_w,
        is_weapon=False,
        is_armour=True,
    )
    names = {a["mod_name"] for a in chosen}
    assert "PctES" in names
    assert len(names & {"FlatESA", "FlatESB"}) == 1

    # Verify hybrid key contributes to ES delta equivalently (multiplicative quality: (150+80)*1.6*1.2 - 150*1.2 = 261.6).
    sctx = gs._build_scorer_ctx(eff_w, robe, 20)
    sc_pct = gs._score_affix_combo([flat_es_1, pct_es], robe, 20, eff_w, sctx, is_weapon=False, is_armour=True)
    sc_hyb = gs._score_affix_combo([flat_es_1, hybrid_es], robe, 20, eff_w, sctx, is_weapon=False, is_armour=True)
    assert sc_pct == pytest.approx(261.6)
    assert sc_hyb == pytest.approx(261.6)


def test_mid_rejects_desecrated_and_build_specific_essence() -> None:
    mid = _stage(stage_num=8, name="Mid Endgame", tier="mid", char_lv=85, ilvl_cap=75, budget_cap_div=10.0)
    body_mid = _sample_rare_body(mid)
    weights = {
        "life": 2.0,
        "armour": 1.0,
        "fire_res": 5.0,
        "cold_res": 5.0,
        "light_res": 5.0,
        "chaos_res": 5.0,
        "crit_chance_inc": 5.0,
        "attack_speed": 5.0,
        "spirit": 5.0,
    }
    assert gs.synthesize_desecrated_upgrade("BodyArmour", body_mid, mid, weights, top_k=3) == []

    # Even when build-specific offensive/res weights dominate, Mid Essence upgrades must obey roll_policy.
    ess_mid = gs.synthesize_essence_upgrade("BodyArmour", body_mid, mid, weights, top_k=5)
    for up in ess_mid:
        special_idxs = [i for i, a in enumerate(up.affixes) if a.is_desecrated or a.is_essence]
        errs = rp.validate_rare_item_policy(
            mid.tier,
            slot="BodyArmour",
            item_name=up.name,
            explicit_lines=up.all_explicit_lines(),
            affix_tiers=[a.affix_tier for a in up.affixes],
            special_affix_indices=special_idxs,
            fail_closed_missing_ranges=False,
            stage_num=mid.stage_num,
            allow_generic_attrs=True,
        )
        assert errs == [], f"Mid essence upgrade violated roll_policy: {errs}"


def test_corrupted_implicit_respects_budget_and_late_slot_cap() -> None:
    late = _stage(stage_num=9, name="Late Endgame", tier="late", char_lv=95, ilvl_cap=82, budget_cap_div=40.0)
    body = _sample_rare_body(late)
    weights = {"life": 2.0, "armour": 1.5, "fire_res": 1.5, "cold_res": 1.5, "light_res": 1.5}

    # Tiny remaining_budget_div must reject every corrupted upgrade.
    assert gs.synthesize_corrupted_implicit_upgrade("BodyArmour", body, late, weights, remaining_budget_div=0.1) == []

    # Late tier cap (TIER_PER_SLOT_DIV_CAP["late"]) must always be respected even with None remaining_budget_div.
    late_cap = rp.TIER_PER_SLOT_DIV_CAP["late"]
    assert late_cap is not None
    upgrades = gs.synthesize_corrupted_implicit_upgrade("BodyArmour", body, late, weights, top_k=5)
    for up in upgrades:
        cost_div, _ = econ.estimate_rare_item_cost_div(up, late.tier)
        assert cost_div <= late_cap + 1e-6


def test_combined_special_upgrades_chase_and_late_budget() -> None:
    late = _stage(stage_num=9, name="Late Endgame", tier="late", char_lv=95, ilvl_cap=82, budget_cap_div=40.0)
    chase = _stage(stage_num=10, name="Chase", tier="chase", char_lv=100, ilvl_cap=85, budget_cap_div=None)
    weights = {
        "life": 2.0,
        "armour": 1.5,
        "fire_res": 1.5,
        "cold_res": 1.5,
        "light_res": 1.5,
        "str": 1.5,
        "spirit": 2.0,
    }

    body_chase = _sample_rare_body(chase)
    combos_chase = gs.synthesize_combined_special_upgrades(
        "BodyArmour",
        body_chase,
        chase,
        weights,
        top_k=8,
    )
    assert combos_chase, "Expected combined special upgrades in Chase"
    for up in combos_chase:
        assert sum(1 for a in up.affixes if a.is_desecrated) <= 1
        assert sum(1 for a in up.affixes if a.gen == "P") <= 3
        assert sum(1 for a in up.affixes if a.gen == "S") <= 3
        assert rp.validate_desecrated_affix_policy(chase.tier, up.affixes) == []
        if up.is_corrupted or up.corrupted_implicit_lines:
            assert (
                rp.validate_corruption_policy(
                    chase.tier,
                    gs._lookup_base_def(up.base_name).item_class,  # type: ignore[union-attr]
                    up.is_corrupted,
                    up.is_sanctified,
                    up.corrupted_implicit_lines,
                )
                == []
            )
    # At least one candidate should combine special upgrades (desecrated + essence, or special + corrupted).
    assert any(
        (any(a.is_desecrated for a in up.affixes) and any(a.is_essence for a in up.affixes))
        or ((any(a.is_desecrated for a in up.affixes) or any(a.is_essence for a in up.affixes)) and up.is_corrupted)
        for up in combos_chase
    ), "Expected at least one combined Desecrated+Essence or Special+Corrupted candidate in Chase"

    # In Late with an explicit budget cap, every returned combo must stay within remaining_budget_div.
    body_late = _sample_rare_body(late)
    cap = 6.0
    combos_late = gs.synthesize_combined_special_upgrades(
        "BodyArmour",
        body_late,
        late,
        weights,
        remaining_budget_div=cap,
        top_k=4,
    )
    for up in combos_late:
        cost_div, _ = econ.estimate_rare_item_cost_div(up, late.tier)
        assert cost_div <= cap + 1e-6


def test_synthesize_pareto_rares_for_slot_stratified_and_legal() -> None:
    chase = _stage(stage_num=10, name="Chase", tier="chase", char_lv=100, ilvl_cap=85, budget_cap_div=None)
    bases = gs.all_legal_bases_for_slot("BodyArmour", chase, archetype="es")[:2]
    assert bases
    weights = {"life": 1.5, "es": 2.5, "fire_res": 1.5, "cold_res": 1.5, "light_res": 1.5, "int": 1.0}

    cap = 25.0
    frontier = gs.synthesize_pareto_rares_for_slot(
        "BodyArmour",
        bases,
        chase,
        weights,
        focus_modes=("balanced", "ehp"),
        remaining_budget_div=cap,
        include_special_mods=True,
    )
    assert frontier, "Expected non-empty Pareto frontier"

    seen_keys: set[tuple[str, tuple[str, ...], bool, tuple[str, ...]]] = set()
    costs: list[float] = []
    for item, cost_div in frontier:
        key = gs._item_dedup_key(item)
        assert key not in seen_keys, "Duplicate item in Pareto frontier"
        seen_keys.add(key)
        assert cost_div <= cap + 1e-6
        priced, _ = econ.estimate_rare_item_cost_div(item, chase.tier)
        assert abs(priced - cost_div) <= 1e-4
        costs.append(cost_div)

        special_idxs = [i for i, a in enumerate(item.affixes) if a.is_desecrated or a.is_essence]
        assert rp.validate_desecrated_affix_policy(chase.tier, item.affixes) == []
        errs = rp.validate_rare_item_policy(
            chase.tier,
            slot="BodyArmour",
            item_name=item.name,
            explicit_lines=item.all_explicit_lines(),
            affix_tiers=[a.affix_tier for a in item.affixes],
            special_affix_indices=special_idxs,
            fail_closed_missing_ranges=False,
            stage_num=chase.stage_num,
            allow_generic_attrs=True,
        )
        assert errs == [], f"Pareto rare violated roll_policy: {errs}"

    assert any(c <= 2.0 + 1e-6 for c in costs), f"Expected at least one budget rare (<= 2.0 Div), got costs={costs}"
    assert max(costs) > min(costs), f"Expected stratified cost spread in frontier, got costs={costs}"
