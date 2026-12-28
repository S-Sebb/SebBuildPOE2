"""Focused tests for the universal PoE2 1.0+ Uniques Engine."""

from __future__ import annotations

import time

from sebbuild_poe2.unified import specs
from sebbuild_poe2.unified import uniques_engine as ue


def _stage(name: str) -> specs.StageSpec:
    for st in specs.DEFAULT_STAGES:
        if st.name.lower() == name.lower() or st.tier.lower() == name.lower():
            return st
    raise KeyError(name)


def test_catalog_loads_all_501_and_fail_closed() -> None:
    cat = ue.load_uniques_catalog()
    assert len(cat) == 501

    for name in (
        "Morior Invictus",
        "Atziri's Splendour",
        "Darkness Enthroned",
        "Ingenuity",
        "Loreweave",
        "Mageblood",
        "Ventor's Gamble",
        "Goldrim",
        "Hinekora's Sight",
    ):
        assert ue.is_unique_modeled_and_safe(name), f"Expected modeled & safe: {name}"
    assert not ue.is_unique_modeled_and_safe("Aurseize")

    assert not ue.is_unique_modeled_and_safe("Does Not Exist Unique")
    fc_names = [n for n, u in cat.items() if u.get("classification") == "fail_closed_unmodeled"]
    assert len(fc_names) > 0
    for name in fc_names[:20]:
        assert not ue.is_unique_modeled_and_safe(name), f"Must fail closed on {name}"


def test_resolve_roll_ranges_directionality() -> None:
    txt_fwd, vals_fwd = ue.resolve_roll_ranges("+(10—20)% to all Elemental Resistances", 0.5)
    assert vals_fwd == [15.0]
    assert "+15% to all Elemental Resistances" == txt_fwd

    txt_neg, vals_neg = ue.resolve_roll_ranges("(-40—-30)% to Fire Resistance", 1.0)
    assert vals_neg == [-30.0]
    assert "-30% to Fire Resistance" == txt_neg

    txt_inv, vals_inv = ue.resolve_roll_ranges("(25—-25)% reduced Rarity of Items found", 1.0)
    assert vals_inv == [-25.0]
    assert "-25% reduced Rarity of Items found" == txt_inv

    txt_less, vals_less = ue.resolve_roll_ranges("(50—0)% less Damage", 1.0)
    assert vals_less == [0.0]
    assert "0% less Damage" == txt_less


def test_morior_invictus_late_vs_chase_and_rarity_shadow() -> None:
    late = _stage("Late")
    chase = _stage("Chase")

    late_vars = ue.synthesize_unique_variants(
        "Morior Invictus",
        "BodyArmour1",
        late,
        {"fire_res": 1.0, "cold_res": 1.0, "light_res": 1.0},
        constraint_shadows={"item_rarity": 10.0},
    )
    assert len(late_vars) == 1
    item_l, price_l, meta_l = late_vars[0]
    assert meta_l["socket_count"] == 4
    assert not meta_l["has_vaal_extra_socket"]
    assert meta_l["roll_pos"] <= 0.60
    assert 3.0 <= price_l <= 15.0
    assert item_l.computed_global.get("socket_count") == 4.0
    assert "item_rarity_per_socket" not in item_l.computed_global
    assert any(k.endswith("_per_socket") for k in item_l.computed_global)

    chase_vars = ue.synthesize_unique_variants(
        "Morior Invictus",
        "BodyArmour1",
        chase,
        {"fire_res": 1.0, "cold_res": 1.0, "light_res": 1.0, "spirit": 3.0, "all_attributes": 2.0},
    )
    variant_ids = {m["variant_id"] for _, _, m in chase_vars}
    assert "morior_invictus_5s_meta_3mod" in variant_ids
    v5 = next((it, p, m) for it, p, m in chase_vars if m["variant_id"] == "morior_invictus_5s_meta_3mod")
    assert v5[2]["socket_count"] == 5
    assert v5[2]["has_vaal_extra_socket"] is True
    assert v5[0].computed_global.get("socket_count") == 5.0


def test_atziris_splendour_variants_and_target() -> None:
    early = _stage("Early")
    late = _stage("Late")
    chase = _stage("Chase")

    early_vars = ue.synthesize_unique_variants("Atziri's Splendour", "BodyArmour1", early, {"inc_ms": 5.0})
    assert len(early_vars) == 2
    it_e, price_e, meta_e = early_vars[0]
    assert price_e <= 0.05
    assert meta_e["socket_count"] == 6
    assert meta_e["atziris_splendour_target"] == "Boots"
    assert not meta_e["is_cultivated"]
    assert it_e.computed_global.get("mana_cost_to_life_corrupted") == 50.0
    assert it_e.computed_global.get("socket_count") == 6.0

    late_vars = ue.synthesize_unique_variants("Atziri's Splendour", "BodyArmour1", late, {"inc_attack_speed": 5.0})
    late_ids = {m["variant_id"] for _, _, m in late_vars}
    assert "atziris_splendour_base_6s" in late_ids
    assert "atziris_splendour_cult_cost_eff" in late_ids
    assert "atziris_splendour_cult_soul_core_effect" in late_ids
    assert late_vars[0][2]["atziris_splendour_target"] == "Gloves"
    assert {m["atziris_splendour_target"] for _, _, m in late_vars} == {"Helmet", "Gloves", "Boots", "Shield"}

    chase_vars = ue.synthesize_unique_variants("Atziri's Splendour", "BodyArmour1", chase, {"spirit": 5.0})
    chase_ids = {m["variant_id"] for _, _, m in chase_vars}
    assert "atziris_splendour_chase_cult" in chase_ids


def test_darkness_ingenuity_loreweave_mageblood_tier_gating() -> None:
    early = _stage("Early")
    mid = _stage("Mid")
    late = _stage("Late")
    chase = _stage("Chase")

    # Darkness Enthroned scaling 70/75/80/90%
    for st, expected in ((early, 70.0), (mid, 75.0), (late, 80.0), (chase, 90.0)):
        vs = ue.synthesize_unique_variants("Darkness Enthroned", "Belt1", st, {})
        assert len(vs) == 1
        assert vs[0][0].computed_global["augment_also_body"] == 1.0
        assert vs[0][0].computed_global["socketed_augment_effect_pct"] == expected
        assert vs[0][0].computed_global["socket_count"] == 2.0

    # Ingenuity scaling 24/25/26/28%
    for st, expected in ((early, 24.0), (mid, 25.0), (late, 26.0), (chase, 28.0)):
        vs = ue.synthesize_unique_variants("Ingenuity", "Belt1", st, {})
        assert len(vs) == 1
        assert vs[0][0].computed_global["ingenuity_ring_eff_pct"] == expected

    # Loreweave 78% Late / 79% Chase (capped at chase roll position 0.8)
    assert ue.synthesize_unique_variants("Loreweave", "BodyArmour1", mid, {}) == []
    lw_late = ue.synthesize_unique_variants("Loreweave", "BodyArmour1", late, {"fire_res": 2.0, "max_life": 1.0})
    assert len(lw_late) == 1
    assert lw_late[0][0].computed_global["loreweave_max_res"] == 78.0
    assert len(lw_late[0][2]["chosen_ring_mods"]) == 3

    lw_chase = ue.synthesize_unique_variants("Loreweave", "BodyArmour1", chase, {"fire_res": 2.0, "max_life": 1.0})
    assert len(lw_chase) == 1
    assert lw_chase[0][0].computed_global["loreweave_max_res"] == 79.0

    # Mageblood Chase-only
    assert ue.synthesize_unique_variants("Mageblood", "Belt1", late, {"inc_ms": 5.0}) == []
    mb_chase = ue.synthesize_unique_variants("Mageblood", "Belt1", chase, {"inc_ms": 5.0, "inc_skill_speed": 4.0})
    assert len(mb_chase) == 1
    assert mb_chase[0][0].computed_global["mageblood_charm_slots"] == 2.0
    assert len(mb_chase[0][2]["legacies"]) == 4


def test_prescreen_speed_and_diversity() -> None:
    late = _stage("Late")
    # Warm caches first
    _ = ue.prescreen_uniques_for_slot("BodyArmour1", late, None, {"max_life": 1.0})

    t0 = time.perf_counter()
    cands = ue.prescreen_uniques_for_slot(
        "BodyArmour1",
        late,
        None,
        {"max_life": 1.0, "fire_res": 1.0},
        constraint_shadows={"item_rarity": 10.0},
        top_k=12,
        remaining_budget_div=15.0,
    )
    dt_ms = (time.perf_counter() - t0) * 1000.0
    assert dt_ms < 50.0, f"prescreen too slow: {dt_ms:.1f}ms"
    names = {it.name for it, _, _ in cands}
    assert 0 < len(names) <= 12
    assert "Morior Invictus" in names
    assert "Atziri's Splendour" in names
    # Loreweave is banned from optimizer selection per user request.
    assert "Loreweave" not in names
    for _it, price_div, _meta in cands:
        assert price_div <= 15.0 + 1e-9


def test_estimate_build_unique_cost_div() -> None:
    early = _stage("Early")
    mid = _stage("Mid")
    late = _stage("Late")
    chase = _stage("Chase")

    mb = ue.synthesize_unique_variants("Mageblood", "Belt1", chase, {"inc_ms": 5.0})[0][0]
    morior_l = ue.synthesize_unique_variants("Morior Invictus", "BodyArmour1", late, {"fire_res": 2.0})[0][0]
    atz_e = ue.synthesize_unique_variants("Atziri's Splendour", "BodyArmour1", early, {})[0][0]

    # Over-budget on Early/Mid/Late
    total_e, errs_e = ue.estimate_build_unique_cost_div({"Belt1": mb}, early)
    assert total_e >= 250.0
    assert len(errs_e) > 0

    _, errs_m = ue.estimate_build_unique_cost_div({"Belt1": mb}, mid)
    assert len(errs_m) > 0

    _, errs_l = ue.estimate_build_unique_cost_div({"Belt1": mb, "BodyArmour1": morior_l}, late)
    assert len(errs_l) > 0

    # Affordable Early item passes Early
    total_ok, errs_ok = ue.estimate_build_unique_cost_div({"BodyArmour1": atz_e}, early)
    assert total_ok < 1.0
    assert errs_ok == []

    # Chase is uncapped
    _, errs_c = ue.estimate_build_unique_cost_div({"Belt1": mb}, chase)
    assert errs_c == []
