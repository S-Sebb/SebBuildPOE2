"""Wave 21 unit tests for gear_synth weight-key exclusions, crit-multi scaling, augment projections, crafting order, and Chase corruptions."""

from __future__ import annotations

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified.specs import StageSpec


def _stage(tier: str = "chase") -> StageSpec:
    is_chase = tier == "chase"
    return StageSpec(
        stage_num=10 if is_chase else 8,
        name="Chase" if is_chase else "Late",
        tier=tier,
        char_lv=100 if is_chase else 92,
        passive_budget=122 if is_chase else 112,
        asc_pts=8,
        ilvl_cap=85 if is_chase else 82,
        max_support_tier=5,
        allow_lineage=True,
        max_links=6,
        budget_cap_div=1000.0 if is_chase else 100.0,
        require_ele_res_cap=True,
        min_pob_ehp=10000.0,
        max_respec_from_prev=None,
    )


def test_entry_matches_weight_keys_first_match_order() -> None:
    """Priority-1 PoE2 first-match order blocks 1H sword mods on 2H swords and vice versa."""
    bases = gs._merged_bases_cached()
    one_h_sword = next(b for b in bases.values() if b.item_class == "One Hand Swords")
    two_h_sword = next(b for b in bases.values() if b.item_class == "Two Hand Swords")
    one_h_mace = next(b for b in bases.values() if b.item_class == "One Hand Maces")
    two_h_mace = next(b for b in bases.values() if b.item_class == "Two Hand Maces")
    buckler = next(b for b in bases.values() if b.item_class == "Bucklers")

    keys_1hs = gs._weight_keys_for_base(one_h_sword)
    keys_2hs = gs._weight_keys_for_base(two_h_sword)
    keys_1hm = gs._weight_keys_for_base(one_h_mace)
    keys_2hm = gs._weight_keys_for_base(two_h_mace)
    keys_buckler = gs._weight_keys_for_base(buckler)

    des_mods = gs._load_special_mods_1_0_ro()["desecrated_mods"]
    by_id = {e["id"]: e for e in des_mods if isinstance(e, dict) and e.get("id")}

    mod_1hs = by_id["AbyssMod1HSwordUlamanPrefixSkillFromReadyStanceDamage"]
    assert gs._entry_matches_weight_keys(mod_1hs, keys_1hs) is True
    assert gs._entry_matches_weight_keys(mod_1hs, keys_2hs) is False

    mod_2hs = by_id["AbyssMod2HSwordUlamanPrefixSkillFromReadyStanceDamage"]
    assert gs._entry_matches_weight_keys(mod_2hs, keys_2hs) is True
    assert gs._entry_matches_weight_keys(mod_2hs, keys_1hs) is False

    mod_1hm = by_id["AbyssMod1HMaceUlamanPrefixDamageWhileActiveTotem"]
    assert gs._entry_matches_weight_keys(mod_1hm, keys_1hm) is True
    assert gs._entry_matches_weight_keys(mod_1hm, keys_2hm) is False

    mod_2hm = by_id["AbyssMod2HMaceUlamanPrefixDamageWhileActiveTotem"]
    assert gs._entry_matches_weight_keys(mod_2hm, keys_2hm) is True
    assert gs._entry_matches_weight_keys(mod_2hm, keys_1hm) is False

    mod_body_shield = by_id["AbyssModBodyShieldAmanamuSuffixLifeRecoup"]
    assert gs._entry_matches_weight_keys(mod_body_shield, keys_buckler) is False

    # Invalid weight on the first matching key must fail closed rather than falling through.
    bad_entry = {"weight_key": ["two_hand_weapon", "sword"], "weight_val": ["bad", 1]}
    assert gs._entry_matches_weight_keys(bad_entry, keys_2hs) is False


def test_scorer_ctx_crit_mult_eff_and_nonlinear_crit_scaling() -> None:
    """_ScorerCtx.crit_mult_eff scales both _score_affix_combo and _score_finalized_item."""
    bases = gs._merged_bases_cached()
    dagger = bases["Hexed Blade"]
    weights = {"pdps": 1.0, "weapon_dps": 1.0}

    ctx_def = gs._build_scorer_ctx(weights, dagger, 20)
    assert ctx_def.crit_mult_eff == pytest.approx(1.5)

    # Explicit kwarg clamped to [1.0, 5.0]
    assert gs._build_scorer_ctx(weights, dagger, 20, crit_mult_eff=0.2).crit_mult_eff == pytest.approx(1.0)
    assert gs._build_scorer_ctx(weights, dagger, 20, crit_mult_eff=9.0).crit_mult_eff == pytest.approx(5.0)
    ctx_hi = gs._build_scorer_ctx(weights, dagger, 20, crit_mult_eff=3.5)
    ctx_lo = gs._build_scorer_ctx(weights, dagger, 20, crit_mult_eff=1.0)
    assert ctx_hi.crit_mult_eff == pytest.approx(3.5)
    assert ctx_lo.crit_mult_eff == pytest.approx(1.0)

    # Dynamic derivation from crit_dmg_bonus / inc_crit weights
    ctx_dyn = gs._build_scorer_ctx({"pdps": 1.0, "crit_dmg_bonus": 0.02, "inc_crit": 0.01}, dagger, 20)
    assert ctx_dyn.crit_mult_eff == pytest.approx(3.0)
    ctx_dyn_hi = gs._build_scorer_ctx({"pdps": 1.0, "crit_dmg_bonus": 1.0, "inc_crit": 0.01}, dagger, 20)
    assert ctx_dyn_hi.crit_mult_eff == pytest.approx(5.0)
    ctx_dyn_lo = gs._build_scorer_ctx({"pdps": 1.0, "crit_dmg_bonus": 0.001, "inc_crit": 0.05}, dagger, 20)
    assert ctx_dyn_lo.crit_mult_eff == pytest.approx(1.0)

    crit_aff = [{"local_stats": {"crit_flat": 3.0}, "parsed_stats": {}}]
    sc_lo = gs._score_affix_combo(crit_aff, dagger, 20, weights, ctx_lo, is_weapon=True, is_armour=False)
    sc_def = gs._score_affix_combo(crit_aff, dagger, 20, weights, ctx_def, is_weapon=True, is_armour=False)
    sc_hi = gs._score_affix_combo(crit_aff, dagger, 20, weights, ctx_hi, is_weapon=True, is_armour=False)
    assert sc_lo < sc_def < sc_hi
    assert sc_hi / sc_lo == pytest.approx(3.5, rel=1e-6)

    # Verify _score_finalized_item applies the exact same multiplier.
    base_phys_avg = 0.5 * (float(dagger.phys_min) + float(dagger.phys_max))
    base_ele_avg = 0.5 * (
        float(dagger.fire_min)
        + float(dagger.fire_max)
        + float(dagger.cold_min)
        + float(dagger.cold_max)
        + float(dagger.lightning_min)
        + float(dagger.lightning_max)
        + float(dagger.chaos_min)
        + float(dagger.chaos_max)
    )
    base_pdps = base_phys_avg * 1.2 * float(dagger.base_aps)
    base_edps = base_ele_avg * float(dagger.base_aps)
    fin_item = im.LiteralItem(
        slot="Weapon1",
        rarity="Rare",
        name="Test Dagger",
        base_name=dagger.base_name,
        ilvl=85,
        quality=20,
        affixes=[],
        unique_lines=[],
        augments=[],
        computed_local={
            "pdps": base_pdps,
            "edps": base_edps,
            "cdps": 0.0,
            "crit_chance": float(dagger.base_crit) + 4.0,
        },
        computed_global={},
    )
    f_lo = gs._score_finalized_item(fin_item, dagger, weights, True, False, crit_mult_eff=1.0)
    f_def = gs._score_finalized_item(fin_item, dagger, weights, True, False, crit_mult_eff=1.5)
    f_hi = gs._score_finalized_item(fin_item, dagger, weights, True, False, crit_mult_eff=3.5)
    assert f_lo < f_def < f_hi
    assert f_hi / f_lo == pytest.approx(3.5, rel=1e-6)


def test_new_extra_and_augment_keys_projected_and_ranked() -> None:
    """All Wave 21 extra_*_all / augment keys are projected, bucketed, and score target augments positively."""
    required_keys = (
        "extra_phys_all",
        "extra_fire_all",
        "extra_cold_all",
        "extra_light_all",
        "extra_chaos_all",
        "inc_attack_dmg_vs_rare_unique",
        "ele_pen_all",
        "fire_pen",
        "cold_pen",
        "light_pen",
        "strike_gem_lv",
        "inc_skill_speed_per_corrupted",
        "inc_spirit_per_corrupted",
        "chaos_res_per_corrupted",
        "extra_random_ele_per_rune",
        "spirit_per_idol",
        "cursed_enemies_inc_dmg_taken",
    )
    for k in required_keys:
        assert k in gs._STAT_BUCKET_CHAMPION_KEYS, f"Missing {k} in _STAT_BUCKET_CHAMPION_KEYS"

    proj_dps = gs._project_stat_weights({"dps": 0.01, "spirit": 0.01, "chaos_res": 0.01})
    for k in required_keys:
        assert proj_dps.get(k, 0.0) > 0.0, f"Expected {k} > 0 after projecting dps/spirit/chaos_res"

    # Specific probe projections (Gain % as Extra scales by _EXTRA_FROM_INC_SCALE relative to 1% increased)
    assert gs._project_stat_weights({"inc_phys": 0.005})["extra_phys_all"] == pytest.approx(
        0.005 * gs._EXTRA_FROM_INC_SCALE
    )
    assert gs._project_stat_weights({"inc_chaos": 0.005})["extra_chaos_all"] == pytest.approx(
        0.005 * gs._EXTRA_FROM_INC_SCALE
    )
    proj_ele = gs._project_stat_weights({"inc_ele": 0.005})
    for k in ("extra_fire_all", "extra_cold_all", "extra_light_all"):
        assert proj_ele[k] == pytest.approx(0.005 * gs._EXTRA_FROM_INC_SCALE)
    for k in ("ele_pen_all", "extra_random_ele_per_rune"):
        assert proj_ele[k] == pytest.approx(0.005)
    # Direct extra_* keys stay 1:1 (no extra scaling).
    assert gs._project_stat_weights({"extra_phys": 0.005})["extra_phys_all"] == pytest.approx(0.005)

    # Target augments must all load cleanly and score > 0 under realistic DPS/spirit/res weights.
    loaded_by_name: dict[str, list[dict]] = {}
    for entry in gs._load_augments_raw_cached():
        loaded_by_name.setdefault(entry["name"], []).append(entry)

    target_augs = (
        "Saqawal's Rune of the Sky",
        "Fenumus' Rune of Agony",
        "Farrul's Rune of the Hunt",
        "Soul Core of Topotante",
        "Jiquani's Soul Core of Severing",
        "Atziri's Soul Core of Alacrity",
        "Atziri's Soul Core of Devotion",
        "Atziri's Soul Core of Inoculation",
        "Emergent Possibility",
        "Carved Majesty",
    )
    sctx = gs._build_scorer_ctx(proj_dps)
    for name in target_augs:
        entries = loaded_by_name.get(name, [])
        assert entries, f"Expected augment {name!r} to load in _load_augments_raw_cached"
        best_sc = max(gs._score_with_ctx(e["local_stats"], e["global_stats"], proj_dps, sctx) for e in entries)
        assert best_sc > 0.0, f"Expected positive score for {name!r}, got {best_sc}"

    # Perfect Essence of Abrasion/Flames/Ice/Electricity rank high on 2H sword in Chase.
    chase = _stage("chase")
    two_h_sword = next(b for b in gs._merged_bases_cached().values() if b.item_class == "Two Hand Swords")
    sw_2h = {"inc_phys": 0.002, "inc_ele": 0.002, "pdps": 0.0005, "edps": 0.0005, "dps": 0.0005}
    base_sword = gs.synthesize_optimal_rare("Weapon1", two_h_sword, chase, sw_2h)
    ess_up = gs.synthesize_essence_upgrade("Weapon1", base_sword, chase, sw_2h, top_k=3)
    assert ess_up, "Expected Perfect Essence upgrade candidates on 2H Sword"
    assert any("as Extra" in ln for it in ess_up for ln in it.all_explicit_lines()), (
        f"Expected Gain X% of Damage as Extra ... from Perfect Essence, got "
        f"{[it.all_explicit_lines() for it in ess_up]}"
    )


def test_synthesize_combined_special_upgrades_orders_desecrate_and_essence_before_corrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Desecrated and Essence upgrades always run strictly before Corrupted upgrades."""
    chase = _stage("chase")
    body = next(b for b in gs._merged_bases_cached().values() if b.item_class == "Body Armours")
    base_item = gs.synthesize_optimal_rare(
        "BodyArmour1",
        body,
        chase,
        {"flat_life": 1.0, "fire_res": 1.0, "cold_res": 1.0},
    )
    sw = {"flat_life": 1.0, "inc_life": 1.0, "fire_res": 1.0, "all_ele_res": 1.0}

    order: list[str] = []
    orig_des = gs.synthesize_desecrated_upgrade
    orig_ess = gs.synthesize_essence_upgrade
    orig_corr = gs.synthesize_corrupted_implicit_upgrade

    def _spy_des(*args, **kwargs):
        order.append("des")
        return orig_des(*args, **kwargs)

    def _spy_ess(*args, **kwargs):
        order.append("ess")
        return orig_ess(*args, **kwargs)

    def _spy_corr(*args, **kwargs):
        order.append("corr")
        parent = args[1]
        assert not getattr(parent, "is_corrupted", False)
        return orig_corr(*args, **kwargs)

    monkeypatch.setattr(gs, "synthesize_desecrated_upgrade", _spy_des)
    monkeypatch.setattr(gs, "synthesize_essence_upgrade", _spy_ess)
    monkeypatch.setattr(gs, "synthesize_corrupted_implicit_upgrade", _spy_corr)

    out = gs.synthesize_combined_special_upgrades("BodyArmour1", base_item, chase, sw, top_k=4)
    assert out
    assert "corr" in order
    first_corr_idx = order.index("corr")
    assert all(tag in ("des", "ess") for tag in order[:first_corr_idx])
    assert all(tag == "corr" for tag in order[first_corr_idx:])

    # Already-corrupted item is locked out of Desecration, Essence, and combined crafting.
    corr_item = gs._clone_item(base_item)
    corr_item.is_corrupted = True
    corr_item.corrupted = True
    assert gs.synthesize_desecrated_upgrade("BodyArmour1", corr_item, chase, sw) == []
    assert gs.synthesize_essence_upgrade("BodyArmour1", corr_item, chase, sw) == []
    assert gs.synthesize_combined_special_upgrades("BodyArmour1", corr_item, chase, sw) == []


def test_corrupted_extra_socket_and_upgraded_implicits_chase_only() -> None:
    """Chase emits clean +1 extra socket and upgraded_corrupted_implicits; Late does not."""
    chase = _stage("chase")
    late = _stage("late")
    bases = gs._merged_bases_cached()
    body = bases["Austere Garb"]
    dagger = bases["Hexed Blade"]
    amulet = next(b for b in bases.values() if b.item_class == "Amulets")
    quiver = next(b for b in bases.values() if b.item_class == "Quivers")

    sw_body = {"flat_life": 2.0, "inc_es": 2.0, "fire_res": 1.0, "max_fire_res": 5.0}
    body_item = gs.synthesize_optimal_rare("BodyArmour1", body, chase, sw_body)

    # _item_socket_count gating
    assert gs._item_socket_count(body_item, tier="chase") == 2
    corr_clean = gs._clone_item(body_item)
    corr_clean.is_corrupted = True
    corr_clean.corrupted = True
    corr_clean.corrupted_implicit_lines = ()
    # Bare corrupted item without corrupted_extra_socket flag stays at base socket count (2).
    assert gs._item_socket_count(corr_clean, tier="chase") == 2
    assert gs._item_socket_count(corr_clean, tier="late") == 2

    corr_clean_flag = gs._clone_item(corr_clean)
    corr_clean_flag.computed_global["corrupted_extra_socket"] = 1.0
    assert gs._item_socket_count(corr_clean_flag, tier="chase") == 3
    assert gs._item_socket_count(corr_clean_flag, tier="late") == 2

    corr_with_imp = gs._clone_item(corr_clean)
    corr_with_imp.corrupted_implicit_lines = ("+1% to all Maximum Elemental Resistances",)
    assert gs._item_socket_count(corr_with_imp, tier="chase") == 2

    corr_with_flag = gs._clone_item(corr_with_imp)
    corr_with_flag.computed_global["corrupted_extra_socket"] = 1.0
    # Conflicting corrupted implicit blocks extra socket.
    assert gs._item_socket_count(corr_with_flag, tier="chase") == 2

    # Chase socketable slots emit a clean (+1 extra rune socket, is_corrupted=True) candidate.
    for slot, bdef, sw in (
        ("BodyArmour1", body, sw_body),
        ("Weapon1", dagger, {"pdps": 1.0, "inc_phys": 1.0}),
    ):
        it = gs.synthesize_optimal_rare(slot, bdef, chase, sw)
        cands = gs.synthesize_corrupted_implicit_upgrade(slot, it, chase, sw, top_k=3)
        assert cands
        sock_cands = [
            c
            for c in cands
            if c.is_corrupted
            and not c.corrupted_implicit_lines
            and c.computed_global.get("corrupted_extra_socket", 0.0) > 0.0
        ]
        assert len(sock_cands) == 1, f"Expected clean +1 extra socket candidate for {slot} in Chase"
        caps = val.get_augment_socket_caps(bdef.item_class, slot)
        assert caps is not None
        assert gs._item_socket_count(sock_cands[0], tier="chase") == caps[1]
        for c in cands:
            assert (
                rp.validate_corruption_policy(
                    "chase", bdef.item_class, c.is_corrupted, False, c.corrupted_implicit_lines
                )
                == []
            )
            assert (
                val.validate_limited_augments(
                    [
                        val.ItemAugmentSpec(
                            slot=slot, augments=tuple(c.augments), item_class=bdef.item_class, max_sockets=caps[1]
                        )
                    ]
                )
                == []
            )

    # Non-socketable slots (Amulet, Quiver) and Late tier must NOT emit +1 extra socket.
    amulet_it = gs.synthesize_optimal_rare("Amulet1", amulet, chase, {"flat_life": 1.0, "fire_res": 1.0})
    amu_cands = gs.synthesize_corrupted_implicit_upgrade("Amulet1", amulet_it, chase, {"flat_life": 1.0}, top_k=3)
    assert not any(c.computed_global.get("corrupted_extra_socket", 0.0) > 0.0 for c in amu_cands)

    quiver_it = gs.synthesize_optimal_rare("Offhand1", quiver, chase, {"flat_life": 1.0, "fire_res": 1.0})
    quiv_cands = gs.synthesize_corrupted_implicit_upgrade("Offhand1", quiver_it, chase, {"flat_life": 1.0}, top_k=3)
    assert not any(c.computed_global.get("corrupted_extra_socket", 0.0) > 0.0 for c in quiv_cands)

    body_late = gs.synthesize_optimal_rare("BodyArmour1", body, late, sw_body)
    late_cands = gs.synthesize_corrupted_implicit_upgrade("BodyArmour1", body_late, late, sw_body, top_k=5)
    assert not any(c.computed_global.get("corrupted_extra_socket", 0.0) > 0.0 for c in late_cands)
    assert not any("upgraded_corrupted_implicit" in str(c.notes or "") for c in late_cands)

    # Upgraded corrupted implicits appear in Chase when scored highest.
    chase_upg = gs.synthesize_corrupted_implicit_upgrade(
        "BodyArmour1",
        body_item,
        chase,
        {"flat_life": 10.0},
        top_k=3,
    )
    assert any("upgraded_corrupted_implicit" in str(c.notes or "") for c in chase_upg), (
        f"Expected upgraded_corrupted_implicit in Chase, got {[(c.corrupted_implicit_lines, c.notes) for c in chase_upg]}"
    )

    # Sanctified items must never be corrupted even in Chase.
    sanc_body = gs._clone_item(body_item)
    sanc_body.is_sanctified = True
    assert gs.synthesize_corrupted_implicit_upgrade("BodyArmour1", sanc_body, chase, sw_body, top_k=3) == []

    # Finalize guard: verify catalog accepts upgraded corrupted implicit cleanly.
    cat.finalize_unified_item(chase_upg[0], base_def=body)
