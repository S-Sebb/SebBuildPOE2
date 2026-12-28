"""Wave v20g unit tests for gear_synth uncapped Chase Pareto, per-base augments, and weapon attr bans."""

from __future__ import annotations

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified.specs import StageSpec


def _chase_stage() -> StageSpec:
    return StageSpec(
        stage_num=10,
        name="Chase",
        tier="chase",
        char_lv=100,
        passive_budget=122,
        asc_pts=8,
        ilvl_cap=85,
        max_support_tier=5,
        allow_lineage=True,
        max_links=6,
        budget_cap_div=1000.0,
        require_ele_res_cap=True,
        min_pob_ehp=10000.0,
        max_respec_from_prev=None,
    )


def _attr_point_count(item: im.LiteralItem) -> int:
    lines = item.all_explicit_lines()
    pts = rp.count_rare_explicit_attr_points(lines)[3]
    for ln in lines:
        m_dual = gs._DUAL_ATTR_RE.fullmatch(ln.strip())
        if m_dual:
            pts += 2 * int(m_dual.group(1))
    return pts


def test_pareto_rares_uncapped_chase_skips_pruning_and_preserves_diversity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chase = _chase_stage()
    all_bases = gs._merged_bases_cached()

    prune_calls = 0
    orig_prune = gs._prune_rare_to_budget

    def _spy_prune(*args, **kwargs):
        nonlocal prune_calls
        prune_calls += 1
        return orig_prune(*args, **kwargs)

    monkeypatch.setattr(gs, "_prune_rare_to_budget", _spy_prune)

    # 1. Weapon (Dagger) slot
    dagger_names = ["Hexed Blade", "Crescent Dagger", "Ritual Dagger", "Ornate Knife"]
    dagger_bases = [all_bases[n] for n in dagger_names]
    wpn_weights = {
        "pdps": 2.0,
        "weapon_dps": 2.0,
        "crit_chance_inc": 1.5,
        "attack_speed": 1.5,
        "flat_phys": 1.0,
    }
    wpn_frontier = gs.synthesize_pareto_rares_for_slot(
        "Weapon1",
        dagger_bases,
        chase,
        wpn_weights,
        focus_modes=("balanced", "dps"),
        remaining_budget_div=None,
        include_special_mods=False,
    )
    assert prune_calls == 0, "Uncapped Chase must skip _prune_rare_to_budget completely"
    assert 0 < len(wpn_frontier) <= 14
    wpn_returned_bases = {it.base_name for it, _cost in wpn_frontier}
    assert wpn_returned_bases == set(dagger_names), f"Expected all dagger bases preserved, got {wpn_returned_bases}"
    for it, cost_div in wpn_frontier:
        assert cost_div >= 0.0
        assert len(it.affixes) >= 4, f"Expected unpruned Chase weapon, got {len(it.affixes)} affixes on {it.base_name}"
        tiers = [int(a.affix_tier) for a in it.affixes]
        assert not any(t >= 4 for t in tiers), (
            f"Unexpected T4+ downgraded affix on Chase weapon {it.base_name}: {tiers}"
        )
        assert _attr_point_count(it) == 0, f"Unexpected generic attribute suffix on Chase weapon {it.base_name}"

    # 2. BodyArmour slot
    body_names = ["Austere Garb", "Corsair Coat", "Feathered Raiment"]
    body_bases = [all_bases[n] for n in body_names]
    body_weights = {
        "flat_life": 1.5,
        "flat_es": 2.5,
        "inc_es": 2.0,
        "fire_res": 1.5,
        "cold_res": 1.5,
        "light_res": 1.5,
        "int": 1.0,
    }
    body_frontier = gs.synthesize_pareto_rares_for_slot(
        "BodyArmour",
        body_bases,
        chase,
        body_weights,
        focus_modes=("balanced", "ehp"),
        remaining_budget_div=None,
        include_special_mods=False,
    )
    assert prune_calls == 0, "Uncapped Chase must skip _prune_rare_to_budget completely for BodyArmour"
    assert 0 < len(body_frontier) <= 14
    body_returned_bases = {it.base_name for it, _cost in body_frontier}
    assert body_returned_bases == set(body_names), f"Expected all BodyArmour bases preserved, got {body_returned_bases}"
    for it, cost_div in body_frontier:
        assert cost_div >= 0.0
        assert len(it.affixes) >= 5, f"Expected unpruned Chase BodyArmour (not 3-affix stripped), got {len(it.affixes)}"
        tiers = [int(a.affix_tier) for a in it.affixes]
        assert not any(t >= 4 for t in tiers), (
            f"Unexpected T4+ downgraded affix on Chase BodyArmour {it.base_name}: {tiers}"
        )


def test_pareto_rares_uncapped_chase_fills_up_to_14_with_diverse_bases() -> None:
    chase = _chase_stage()
    all_bases = gs._merged_bases_cached()
    # Provide 2 bases with include_special_mods=True so prem_bucket exceeds 14 candidates.
    bases = [all_bases["Tasalian Focus"], all_bases["Sacred Focus"]]
    weights = {"flat_es": 2.0, "inc_es": 2.0, "fire_res": 1.5, "cold_res": 1.5, "light_res": 1.5}

    frontier = gs.synthesize_pareto_rares_for_slot(
        "Offhand1",
        bases,
        chase,
        weights,
        focus_modes=("balanced", "ehp"),
        remaining_budget_div=None,
        include_special_mods=True,
    )
    assert 2 <= len(frontier) <= 14
    returned_bases = {it.base_name for it, _cost in frontier}
    assert returned_bases == {"Tasalian Focus", "Sacred Focus"}
    seen_keys: set[tuple[str, tuple[str, ...], bool, tuple[str, ...]]] = set()
    for it, _cost in frontier:
        key = gs._item_dedup_key(it)
        assert key not in seen_keys
        seen_keys.add(key)


def test_pareto_rares_augments_for_base_mixed_focus_and_dagger() -> None:
    chase = _chase_stage()
    all_bases = gs._merged_bases_cached()
    focus_def = all_bases["Tasalian Focus"]
    dagger_def = all_bases["Hexed Blade"]
    assert focus_def.item_class in im.ARMOUR_CLASSES
    assert dagger_def.item_class in im.WEAPON_CLASSES

    focus_augs = ("Charging Rune",)
    dagger_augs = ("Greater Iron Rune",)

    def _aug_cb(base_def: im.BaseItemDef) -> tuple[str, ...]:
        if base_def.item_class in im.WEAPON_CLASSES:
            return dagger_augs
        return focus_augs

    weights = {
        "pdps": 1.5,
        "crit_chance_inc": 1.0,
        "attack_speed": 1.0,
        "flat_es": 1.5,
        "inc_es": 1.5,
        "fire_res": 1.0,
    }
    frontier = gs.synthesize_pareto_rares_for_slot(
        "Offhand1",
        [focus_def, dagger_def],
        chase,
        weights,
        focus_modes=("balanced",),
        remaining_budget_div=None,
        include_special_mods=False,
        augments_for_base=_aug_cb,
    )
    assert frontier, "Expected non-empty mixed Offhand1 frontier"
    focus_items = [it for it, _c in frontier if it.base_name == focus_def.base_name]
    dagger_items = [it for it, _c in frontier if it.base_name == dagger_def.base_name]
    assert focus_items, "Focus bases must not be dropped"
    assert dagger_items, "Dagger bases must not be dropped"
    for it in focus_items:
        assert tuple(it.augments) == focus_augs
        assert len(it.augments) > 0
    for it in dagger_items:
        assert tuple(it.augments) == dagger_augs
        assert len(it.augments) > 0

    # Backward compatibility: augments= still works when augments_for_base is None.
    compat_frontier = gs.synthesize_pareto_rares_for_slot(
        "Offhand1",
        [focus_def],
        chase,
        weights,
        focus_modes=("balanced",),
        remaining_budget_div=None,
        include_special_mods=False,
        augments=("Charging Rune",),
    )
    assert compat_frontier
    assert all(tuple(it.augments) == ("Charging Rune",) for it, _c in compat_frontier)


def test_synthesize_optimal_rare_weapon_forbids_generic_attr_suffixes() -> None:
    chase = _chase_stage()
    hexed_blade = gs._merged_bases_cached()["Hexed Blade"]
    item = gs.synthesize_optimal_rare(
        "Weapon1",
        hexed_blade,
        chase,
        {"pdps": 0.1, "attack_speed": 0.1},
        constraint_shadows={"dex": 5.0, "str": 5.0, "int": 5.0},
    )
    assert _attr_point_count(item) == 0, f"Weapon must not roll generic attr suffixes: {item.all_explicit_lines()}"
    errs = rp.validate_rare_item_policy(
        chase.tier,
        slot="Weapon1",
        item_name=item.name,
        explicit_lines=item.all_explicit_lines(),
        affix_tiers=[a.affix_tier for a in item.affixes],
        fail_closed_missing_ranges=False,
        stage_num=chase.stage_num,
        allow_generic_attrs=False,
    )
    assert errs == [], f"Synthesized weapon violated roll_policy: {errs}"


def test_prune_rare_to_budget_weapon_never_introduces_generic_attr_suffixes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chase = _chase_stage()
    hexed_blade = gs._merged_bases_cached()["Hexed Blade"]
    base_item = gs.synthesize_optimal_rare(
        "Weapon1",
        hexed_blade,
        chase,
        {"pdps": 2.0, "weapon_dps": 2.0, "crit_chance_inc": 1.5, "attack_speed": 1.5},
    )
    assert _attr_point_count(base_item) == 0

    seen_caps: list[int | None] = []
    orig_ro = gs._all_legal_affixes_for_base_ro

    def _spy_ro(slot, base_def, stage, *, max_attr_suffix_points=None):
        seen_caps.append(max_attr_suffix_points)
        return orig_ro(slot, base_def, stage, max_attr_suffix_points=max_attr_suffix_points)

    monkeypatch.setattr(gs, "_all_legal_affixes_for_base_ro", _spy_ro)

    heavy_attr_w = {"dex": 50.0, "str": 50.0, "int": 50.0, "pdps": 0.01}
    sctx = gs._build_scorer_ctx(heavy_attr_w, hexed_blade, 20)
    pruned_res = gs._prune_rare_to_budget(
        "Weapon1",
        base_item,
        hexed_blade,
        chase,
        heavy_attr_w,
        sctx,
        6.0,
        allow_generic_attrs=False,
    )
    assert seen_caps == [0], (
        f"Expected _prune_rare_to_budget to pass max_attr_suffix_points=0 on weapons, got {seen_caps}"
    )
    if pruned_res is not None:
        pruned_item, cost_div = pruned_res
        assert cost_div <= 6.0 + 1e-6
        assert _attr_point_count(pruned_item) == 0, (
            f"Pruned weapon must never introduce generic attr suffixes: {pruned_item.all_explicit_lines()}"
        )
