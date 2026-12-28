"""Regression tests for Wave v20f-2 fixes in gear_synth.py and uniques_engine.py."""

from __future__ import annotations

import dataclasses

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import specs
from sebbuild_poe2.unified import uniques_engine as ue


def _stage(tier: str) -> specs.StageSpec:
    for st in specs.DEFAULT_STAGES:
        if st.tier.lower() == tier.lower() or st.name.lower() == tier.lower():
            return st
    raise KeyError(tier)


def test_desecrated_upgrader_finds_affordable_candidate_past_24(monkeypatch: pytest.MonkeyPatch) -> None:
    """Top 24 unaffordable desecrated mods must not mask affordable candidate #25."""
    late_stage = _stage("late")
    dummy_item = im.LiteralItem(
        slot="Helm1",
        name="Test Helm",
        base_name="Fierce Greathelm",
        rarity="Rare",
        ilvl=82,
        req_lv=51,
        quality=20,
    )
    fake_desecrated = [
        {
            "id": f"fake_des_{i}",
            "affix": "Prefix",
            "group": f"FakeDesGrp{i}",
            "level": 1,
            "spawnable": True,
            "weight_key": ["helmet", "armour"],
            "weight_val": [100, 100],
            "lines": [f"+{200 - i} to maximum Life"],
        }
        for i in range(25)
    ]

    def fake_rare_cost(item: im.LiteralItem, tier: str) -> tuple[float, dict]:
        del tier
        if any("+176 to maximum Life" in ln for ln in item.all_explicit_lines()):
            return (0.05, {})
        return (999.0, {})

    monkeypatch.setattr(gs, "load_special_mods_1_0", lambda: {"desecrated_mods": fake_desecrated})
    monkeypatch.setattr(gs.econ, "estimate_rare_item_cost_div", fake_rare_cost)

    res = gs.synthesize_desecrated_upgrade(
        "Helm1",
        dummy_item,
        late_stage,
        {"flat_life": 1.0},
        remaining_budget_div=1.0,
        top_k=1,
    )
    assert len(res) == 1
    assert any("+176 to maximum Life" in ln for ln in res[0].all_explicit_lines())


def test_essence_upgrader_finds_affordable_candidate_past_24(monkeypatch: pytest.MonkeyPatch) -> None:
    """Top 24 unaffordable essence mods must not mask affordable candidate #25."""
    late_stage = _stage("late")
    dummy_item = im.LiteralItem(
        slot="Helm1",
        name="Test Helm",
        base_name="Fierce Greathelm",
        rarity="Rare",
        ilvl=82,
        req_lv=51,
        quality=20,
    )
    fake_essences = [
        {
            "tier_class": "Greater",
            "tier_level": 1,
            "slot_mods": [
                {
                    "resolved": True,
                    "slot": "Helmet",
                    "affix": "Prefix",
                    "group": f"FakeEssGrp{i}",
                    "mod_id": f"fake_ess_{i}",
                    "lines": [f"+{200 - i} to maximum Life"],
                }
            ],
        }
        for i in range(25)
    ]

    def fake_rare_cost(item: im.LiteralItem, tier: str) -> tuple[float, dict]:
        del tier
        if any("+176 to maximum Life" in ln for ln in item.all_explicit_lines()):
            return (0.05, {})
        return (999.0, {})

    monkeypatch.setattr(gs, "load_special_mods_1_0", lambda: {"essences": fake_essences})
    monkeypatch.setattr(gs.econ, "estimate_rare_item_cost_div", fake_rare_cost)

    res = gs.synthesize_essence_upgrade(
        "Helm1",
        dummy_item,
        late_stage,
        {"flat_life": 1.0},
        remaining_budget_div=1.0,
        top_k=1,
    )
    assert len(res) == 1
    assert any("+176 to maximum Life" in ln for ln in res[0].all_explicit_lines())


def test_corrupted_implicit_upgrader_finds_affordable_candidate_past_24(monkeypatch: pytest.MonkeyPatch) -> None:
    """Top 24 unaffordable corrupted implicits must not mask affordable candidate #25."""
    late_stage = _stage("late")
    dummy_item = im.LiteralItem(
        slot="Helm1",
        name="Test Helm",
        base_name="Fierce Greathelm",
        rarity="Rare",
        ilvl=82,
        req_lv=51,
        quality=20,
    )
    fake_corrupted = [
        {
            "id": f"fake_corr_{i}",
            "level": 1,
            "spawnable": True,
            "weight_key": ["helmet", "armour"],
            "weight_val": [100, 100],
            "lines": [f"+{200 - i} to maximum Life"],
        }
        for i in range(25)
    ]

    def fake_corrupt_cost(base_cost: float, ic: str, lines: tuple[str, ...]) -> tuple[float, float]:
        del ic
        if lines and "+176 to maximum Life" in lines[0]:
            return (base_cost + 0.01, 0.01)
        return (base_cost + 999.0, 999.0)

    monkeypatch.setattr(gs, "load_special_mods_1_0", lambda: {"corrupted_implicits": fake_corrupted})
    monkeypatch.setattr(gs.econ, "estimate_corrupted_item_cost_div", fake_corrupt_cost)

    res = gs.synthesize_corrupted_implicit_upgrade(
        "Helm1",
        dummy_item,
        late_stage,
        {"flat_life": 1.0},
        remaining_budget_div=1.0,
        top_k=1,
    )
    assert len(res) == 1
    assert res[0].corrupted_implicit_lines == ("+176 to maximum Life",)


def test_w_flat_chaos_fb_excludes_weapon_dps_fallback() -> None:
    """Passing only weapon_dps must leave w_flat_phys_fb, w_flat_ele_fb, and w_flat_chaos_fb at 0.0."""
    ew = gs._effective_weights({"weapon_dps": 1.0}, {}, "balanced")
    ctx = gs._build_scorer_ctx(ew)
    assert ctx.w_flat_phys_fb == 0.0
    assert ctx.w_flat_ele_fb == 0.0
    assert ctx.w_flat_chaos_fb == 0.0


def test_all_legal_uniques_preserves_atziris_splendour_targets() -> None:
    """all_legal_uniques_for_slot keeps all 4 distinct Atziri targets in late/chase and 2 in early/mid."""
    weights = {"inc_ms": 5.0, "attack_speed": 3.0}

    for tier in ("late", "chase"):
        stage = _stage(tier)
        all_legal = ue.all_legal_uniques_for_slot("BodyArmour1", stage, None, weights)
        atz_targets = [m["atziris_splendour_target"] for it, _p, m in all_legal if it.name == "Atziri's Splendour"]
        assert set(atz_targets) == {"Helmet", "Gloves", "Boots", "Shield"}
        assert len(atz_targets) == 4

    for tier in ("early", "mid"):
        stage = _stage(tier)
        all_legal = ue.all_legal_uniques_for_slot("BodyArmour1", stage, None, weights)
        atz_targets = [m["atziris_splendour_target"] for it, _p, m in all_legal if it.name == "Atziri's Splendour"]
        assert len(atz_targets) == 2
        assert len(set(atz_targets)) == 2


def test_oros_sacrifice_reachable_gated_and_loreweave_stays_banned() -> None:
    """Oro's Sacrifice is modeled, Bejewelled (0 sockets/augments), level-gated at 54, and Loreweave stays banned."""
    assert ue.is_unique_modeled_and_safe("Oro's Sacrifice") is True
    assert "Oro's Sacrifice" in ue.MODELED_BESPOKE_UNIQUES
    assert "Loreweave" in ue.BANNED_UNIQUES

    late = _stage("late")
    weights = {"edps": 1.0, "attack_speed": 0.8}
    all_legal = ue.all_legal_uniques_for_slot(
        "Weapon1",
        late,
        None,
        weights,
        allowed_weapon_classes=("Two Hand Swords",),
    )
    oros = [(it, p, m) for it, p, m in all_legal if it.name == "Oro's Sacrifice"]
    assert len(oros) == 1
    item, price_div, meta = oros[0]
    assert item.computed_global.get("bejewelled") == 1.0
    assert item.computed_global.get("socket_count") == 0.0
    assert item.augments == []
    assert meta.get("socket_count") == 0
    assert meta.get("variant_id") == "oros_sacrifice_late"
    assert price_div > 0.0
    assert item.computed_global.get("_unique_price_div") == pytest.approx(price_div)

    # Level < 54 excludes Oro's Sacrifice
    under_lv = dataclasses.replace(late, char_lv=53, ilvl_cap=53)
    all_legal_under = ue.all_legal_uniques_for_slot(
        "Weapon1",
        under_lv,
        None,
        weights,
        allowed_weapon_classes=("Two Hand Swords",),
    )
    assert "Oro's Sacrifice" not in {it.name for it, _p, _m in all_legal_under}
    assert ue.synthesize_unique_variants("Oro's Sacrifice", "Weapon1", under_lv, weights) == []

    # Loreweave remains excluded from body armour enumeration
    body_legal = ue.all_legal_uniques_for_slot("BodyArmour1", late, None, {"max_life": 1.0, "fire_res": 1.0})
    assert "Loreweave" not in {it.name for it, _p, _m in body_legal}
