"""Wave v19 regression tests for gear_synth.py and uniques_engine.py fixes (opt-fix-3)."""

from __future__ import annotations

import inspect
import time
from types import SimpleNamespace
from typing import Any

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import specs
from sebbuild_poe2.unified import uniques_engine as ue

_MID = specs.DEFAULT_STAGES[7]
_LATE = specs.DEFAULT_STAGES[8]
_CHASE = specs.DEFAULT_STAGES[9]


def test_locked_api_contracts() -> None:
    sig_soc = inspect.signature(gs.optimize_socketables_global)
    for kw in ("budget_ok_fn", "score_fn", "deadline"):
        assert kw in sig_soc.parameters
        assert sig_soc.parameters[kw].kind is inspect.Parameter.KEYWORD_ONLY

    sig_pol = inspect.signature(gs.polish_rare_affixes_exact)
    for kw in ("budget_ok_fn", "score_fn", "deadline", "allowed_weapon_classes", "mainhand_class"):
        assert kw in sig_pol.parameters
        assert sig_pol.parameters[kw].kind is inspect.Parameter.KEYWORD_ONLY

    for fn in (ue.prescreen_uniques_for_slot, ue.all_legal_uniques_for_slot):
        sig_u = inspect.signature(fn)
        assert "mainhand_class" in sig_u.parameters
        assert sig_u.parameters["mainhand_class"].kind is inspect.Parameter.KEYWORD_ONLY


def test_loreweave_exotic_pool_no_fabricated_mods_and_max_res_cap() -> None:
    pool = ue._loreweave_mod_pool_cached()
    assert len({fam for _ln, fam, _wc in pool}) >= 3
    pool_lines = {ln for ln, _fam, _wc in pool}
    # No fabricated flat Evasion/Life/Accuracy ring lines
    assert not any("Evasion Rating" in ln or "maximum Life" in ln or "Accuracy Rating" in ln for ln in pool_lines)

    lw_chase = ue.synthesize_unique_variants(
        "Loreweave",
        "BodyArmour1",
        _CHASE,
        {"evasion": 5.0, "max_life": 5.0, "extra_chaos": 2.0, "armour_to_chaos": 1.0},
    )
    assert len(lw_chase) == 1
    item, _price, meta = lw_chase[0]
    # L3: chase cap is 0.8 -> 75 + 5 * 0.8 = 79 (never 80)
    assert item.computed_global["loreweave_max_res"] == pytest.approx(79.0)
    chosen = meta["chosen_ring_mods"]
    assert len(chosen) == 3
    # No duplicate mod families and no flat Evasion lines
    fams: list[tuple[str, ...]] = []
    for ln in chosen:
        assert "Evasion Rating" not in ln
        loc: dict[str, float] = {}
        glob: dict[str, float] = {}
        im.parse_mod_line(ln, False, True, loc, glob)
        fams.append(tuple(sorted({*loc.keys(), *glob.keys()})))
    assert len(fams) == len(set(fams))

    lw_late = ue.synthesize_unique_variants("Loreweave", "BodyArmour1", _LATE, {"extra_chaos": 2.0})
    assert len(lw_late) == 1
    assert lw_late[0][0].computed_global["loreweave_max_res"] == pytest.approx(78.0)


def test_corrupted_unique_recomputes_local_totals(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ue,
        "_load_corrupted_implicits_by_key",
        lambda: {"body_armour": ("25% increased Armour",)},
    )
    variants = ue.synthesize_unique_variants(
        "Kaom's Heart",
        "BodyArmour1",
        _LATE,
        {"armour": 10.0, "ar_pct": 10.0},
        remaining_budget_div=20.0,
    )
    base_it = next(it for it, _p, _m in variants if not it.is_corrupted)
    corr_it = next(it for it, _p, _m in variants if it.is_corrupted)
    assert corr_it.corrupted_implicit_lines == ("25% increased Armour",)
    assert corr_it.computed_local.get("armour", 0.0) > base_it.computed_local.get("armour", 0.0)
    assert corr_it.computed_global.get("_unique_price_includes_corrupt") == 1.0


def test_unpriced_unique_fails_closed_under_finite_budget() -> None:
    # Echo of Kalandra has no market price (resolves 0.0 Div).
    assert (
        ue.synthesize_unique_variants(
            "Echo of Kalandra",
            "Weapon1",
            _CHASE,
            {"dps": 1.0},
            remaining_budget_div=0.001,
        )
        == []
    )
    pre = ue.prescreen_uniques_for_slot(
        "Weapon1",
        _CHASE,
        None,
        {"dps": 1.0},
        remaining_budget_div=0.001,
        top_k=12,
    )
    assert all(it.name != "Echo of Kalandra" for it, _p, _m in pre)


def test_mainhand_class_filters_offhand_and_flagships_include_ventors_mings() -> None:
    # 2H non-Bow mainhand -> no offhand uniques
    assert (
        ue.prescreen_uniques_for_slot(
            "Offhand1",
            _CHASE,
            None,
            {"armour": 1.0, "life": 1.0},
            mainhand_class="Two Hand Swords",
            top_k=5,
        )
        == []
    )
    assert (
        ue.all_legal_uniques_for_slot(
            "Offhand1",
            _CHASE,
            None,
            {"armour": 1.0, "life": 1.0},
            mainhand_class="Two Hand Swords",
        )
        == []
    )

    # Bow mainhand -> Quivers only
    bow_off = ue.prescreen_uniques_for_slot(
        "Offhand1",
        _CHASE,
        None,
        {"dps": 1.0, "life": 1.0},
        mainhand_class="Bows",
        top_k=5,
    )
    cat_u = ue.load_uniques_catalog()
    assert bow_off
    assert all(cat_u[it.name]["item_class"] == "Quivers" for it, _p, _m in bow_off)

    # Ventor's Gamble and Ming's Heart are flagship uniques kept in Ring1 prescreen
    assert "Ventor's Gamble" in ue._FLAGSHIP_COMBO_UNIQUES
    assert "Ming's Heart" in ue._FLAGSHIP_COMBO_UNIQUES
    ring_pre = ue.prescreen_uniques_for_slot(
        "Ring1",
        _CHASE,
        None,
        {"dps": 1.0, "life": 1.0},
        top_k=12,
        remaining_budget_div=200.0,
    )
    ring_names = {it.name for it, _p, _m in ring_pre}
    assert "Ventor's Gamble" in ring_names
    assert "Ming's Heart" in ring_names

    # Ventor's Gamble uses datamined implicit (6—15)% at roll 0.8 -> 13% increased Rarity (not Gold Ring 10%)
    vg = ue.synthesize_unique_variants("Ventor's Gamble", "Ring1", _CHASE, {"item_rarity": 1.0})
    assert vg
    vg_item = vg[0][0]
    assert vg_item.implicit_lines_override is not None
    assert "13% increased Rarity" in vg_item.implicit_lines_override[0]
    assert vg_item.computed_global["item_rarity"] == pytest.approx(28.0)

    # L4: top_k=3 returns a bounded variant count (<= 4, never 9)
    off_k3 = ue.prescreen_uniques_for_slot("Offhand1", _CHASE, None, {"armour": 1.0}, top_k=3)
    assert 0 < len(off_k3) <= 4


def test_defensive_cache_copies_prevent_poisoning() -> None:
    u1 = ue.load_uniques_catalog()
    orig_req = u1["Loreweave"]["req_lv"]
    u1["Loreweave"]["req_lv"] = 999
    assert ue.load_uniques_catalog()["Loreweave"]["req_lv"] == orig_req

    b1 = gs.load_bases_1_0()
    sample_b = next(b for b in b1.values() if b.implicit_effects)
    sample_b.implicit_effects["__poison__"] = 123.0
    assert "__poison__" not in gs.load_bases_1_0()[sample_b.base_name].implicit_effects

    body = gs.all_legal_bases_for_slot("BodyArmour", _LATE, archetype="ar")[0]
    p1, _s1 = gs.all_legal_affixes_for_base("BodyArmour", body, _LATE)
    p1[0]["parsed_stats"]["__poison__"] = 9.0
    p2, _s2 = gs.all_legal_affixes_for_base("BodyArmour", body, _LATE)
    assert "__poison__" not in p2[0]["parsed_stats"]

    item = gs.synthesize_optimal_rare("BodyArmour", body, _LATE, {"life": 1.0, "armour": 1.0})
    a1 = gs.all_legal_augments_for_item("BodyArmour", item, _LATE)
    a1[0]["effects"]["__poison__"] = 9.0
    a2 = gs.all_legal_augments_for_item("BodyArmour", item, _LATE)
    assert "__poison__" not in a2[0]["effects"]


def test_offhand_archetype_filter_and_tristat_priority1_legality() -> None:
    off_armour_classes = {"Shields", "Bucklers", "Foci"}
    str_off = gs.all_legal_bases_for_slot("Offhand1", _CHASE, archetype="ar")
    str_arm = [b for b in str_off if b.item_class in off_armour_classes]
    assert str_arm
    assert all(gs._armour_defence_tag(b) == "str" for b in str_arm)

    ev_off = gs.all_legal_bases_for_slot("Offhand1", _CHASE, archetype="ev")
    ev_arm = [b for b in ev_off if b.item_class in off_armour_classes]
    assert ev_arm
    assert all(gs._armour_defence_tag(b) == "dex" for b in ev_arm)

    # Priority-1 check: tri-stat bases (Grand Regalia unique-only, Grasping Mail ring-mod-only)
    # must stay None in mod_table_for_base rather than generating illegal Body_Armours_str_dex rares.
    bases = gs.load_bases_1_0()
    for nm in ("Grand Regalia", "Grasping Mail", "Grand Visage", "Grand Manchettes", "Grand Cuisses"):
        assert gs.mod_table_for_base("BodyArmour1", bases[nm]) is None


def test_flask_and_charm_slot_normalization() -> None:
    for slot in ("LifeFlask", "LifeFlask1", "ManaFlask", "ManaFlask1", "Charm1", "Charm2", "Charm3"):
        cands = gs.synthesize_optimal_flask_or_charm(slot, _LATE, {"flask_duration_inc": 1.0, "life": 1.0}, top_k=2)
        assert cands, f"Expected synthesized candidates for {slot}"


def test_build_rare_with_replaced_affix_allows_same_family_as_weakest() -> None:
    body_def = gs.all_legal_bases_for_slot("BodyArmour", _LATE, archetype="ar")[0]
    body = gs.synthesize_optimal_rare("BodyArmour", body_def, _LATE, {"life": 2.0, "armour": 1.5})
    assert len([a for a in body.affixes if a.gen == "P"]) == 3
    eff_w = {"life": 2.0, "armour": 1.5}
    sctx = gs._build_scorer_ctx(eff_w, body_def, body.quality)
    prefixes = [a for a in body.affixes if a.gen == "P"]
    weakest = min(prefixes, key=lambda a: gs._score_affix_obj(a, False, True, eff_w, sctx))
    replacement = im.ValidatedAffix(
        table=weakest.table,
        mod_name=f"{weakest.mod_name}_rep",
        gen="P",
        level=weakest.level,
        families=weakest.families,
        values=weakest.values,
        text=weakest.text,
        affix_tier=1,
    )
    out = gs._build_rare_with_replaced_affix(body, body_def, replacement, False, True, eff_w, sctx)
    assert out is not None
    assert any(a.mod_name == replacement.mod_name for a in out.affixes)


def test_beam_pool_augments_with_stat_bucket_champions() -> None:
    filler = [
        (
            100.0 - i,
            {
                "mod_name": f"Filler_{i}",
                "family": (f"Fam_{i}",),
                "generation": "S",
                "affix_tier": 3,
                "attr_cost": 0,
                "parsed_stats": {"accuracy": 10.0},
                "local_stats": {},
            },
        )
        for i in range(30)
    ]
    champ_res = (
        0.5,
        {
            "mod_name": "LowRankFireRes",
            "family": ("FireRes",),
            "generation": "S",
            "affix_tier": 2,
            "attr_cost": 0,
            "parsed_stats": {"fire_res": 40.0},
            "local_stats": {},
        },
    )
    pool = gs._augment_pool_with_bucket_champions([*filler, champ_res], base_limit=24)
    assert any(a["mod_name"] == "LowRankFireRes" for _sc, a in pool)


def test_corrupted_rare_incremental_budget_and_tier_downgrade_prune() -> None:
    body_def = gs.all_legal_bases_for_slot("BodyArmour", _LATE, archetype="ar")[0]
    body = gs.synthesize_optimal_rare("BodyArmour", body_def, _LATE, {"life": 2.0, "armour": 1.5})
    # With incremental cost gating, still fails closed for tiny budget 0.1 Div
    assert (
        gs.synthesize_corrupted_implicit_upgrade(
            "BodyArmour", body, _LATE, {"life": 2.0, "armour": 1.5}, remaining_budget_div=0.1
        )
        == []
    )
    # _prune_rare_to_budget downgrades tiers before dropping whole affixes when possible
    from sebbuild_poe2.core import economy as econ

    eff_w = gs._effective_weights({"life": 2.0, "armour": 1.5, "fire_res": 1.0}, {}, "balanced")
    sctx = gs._build_scorer_ctx(eff_w, body_def, body.quality)
    full_cost, _ = econ.estimate_rare_item_cost_div(body, _MID.tier)
    if full_cost > 0.5:
        res = gs._prune_rare_to_budget(
            "BodyArmour",
            body,
            body_def,
            _MID,
            eff_w,
            sctx,
            max(0.5, full_cost * 0.6),
            allow_generic_attrs=True,
        )
        assert res is not None
        pruned_it, pruned_cost = res
        assert pruned_cost <= max(0.5, full_cost * 0.6) + 1e-6
        assert len(pruned_it.affixes) >= 1


def test_socketables_and_polish_honor_score_fn_budget_and_deadline() -> None:
    body_def = gs.all_legal_bases_for_slot("BodyArmour", _LATE, archetype="ar")[0]
    body = gs.synthesize_optimal_rare("BodyArmour", body_def, _LATE, {"life": 2.0, "armour": 1.5})
    state = SimpleNamespace(items={"BodyArmour": body})
    eval_calls = 0

    def _eval(st: Any) -> Any:
        nonlocal eval_calls
        eval_calls += 1
        n_aug = len(st.items["BodyArmour"].augments)
        return SimpleNamespace(legal=True, violations=(), objective=float(n_aug))

    # Already-expired deadline stops immediately after initial baseline eval
    eval_calls = 0
    gs.optimize_socketables_global(
        state,
        _LATE,
        _eval,
        stat_weights={"life": 1.0},
        score_fn=lambda r: float(r.objective),
        deadline=time.perf_counter() - 1.0,
    )
    assert eval_calls == 1

    # polish_rare_affixes_exact enforces budget_ok_fn per step and respects expired deadline
    eval_calls = 0
    gs.polish_rare_affixes_exact(
        state,
        _LATE,
        _eval,
        stat_weights={"life": 1.0},
        budget_ok_fn=lambda _st: False,
        score_fn=lambda r: float(r.objective),
        deadline=time.perf_counter() - 1.0,
    )
    assert eval_calls == 1

    # With budget_ok_fn=False and live deadline, no trial replacement is evaluated/accepted
    eval_calls = 0
    pol_st, _ = gs.polish_rare_affixes_exact(
        state,
        _LATE,
        _eval,
        stat_weights={"life": 2.0, "armour": 1.5},
        budget_ok_fn=lambda _st: False,
        score_fn=lambda r: float(r.objective),
        max_cands_per_slot=3,
        max_rounds=1,
    )
    assert eval_calls == 1
    assert pol_st.items["BodyArmour"].affixes == body.affixes

    # Avoid unused import warnings
    assert cat is not None
