"""Wave 17a tests for updated budget caps, Desecrated stage gating, and special-affix tier-density handling."""

from __future__ import annotations

from dataclasses import dataclass

from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import specs


@dataclass(frozen=True)
class _FakeAffix:
    gen: str
    is_desecrated: bool = False


def test_tier_div_caps_and_default_stage_budgets() -> None:
    assert rp.TIER_TOTAL_BUILD_DIV_CAP == {
        "campaign": 0.5,
        "early": 5.0,
        "mid": 10.0,
        "late": 40.0,
        "chase": None,
    }
    assert rp.TIER_PER_SLOT_DIV_CAP == {
        "campaign": 0.25,
        "early": 1.5,
        "mid": 4.5,
        "late": 20.0,
        "chase": None,
    }
    by_name = {st.name: st.budget_cap_div for st in specs.DEFAULT_STAGES}
    assert by_name["Early"] == 5.0
    assert by_name["Mid"] == 10.0
    assert by_name["Late"] == 40.0
    assert by_name["Chase"] is None


def test_desecrated_affix_policy_rejects_campaign_early_mid_and_accepts_late_chase() -> None:
    one_desecrated = [_FakeAffix(gen="P", is_desecrated=True), _FakeAffix(gen="S")]

    for blocked in ("campaign", "early", "mid"):
        errs = rp.validate_desecrated_affix_policy(blocked, one_desecrated)
        assert errs, f"Expected Desecrated affix to be rejected in {blocked}"
        assert any("disallowed" in e.lower() for e in errs)

    for allowed in ("late", "chase"):
        assert rp.validate_desecrated_affix_policy(allowed, one_desecrated) == []

    # Multiple Desecrated affixes and >3P/3S still rejected even in late/chase
    two_desecrated = [_FakeAffix(gen="P", is_desecrated=True), _FakeAffix(gen="S", is_desecrated=True)]
    assert rp.validate_desecrated_affix_policy("late", two_desecrated)
    over_cap = [
        _FakeAffix(gen="P", is_desecrated=True),
        _FakeAffix(gen="P"),
        _FakeAffix(gen="P"),
        _FakeAffix(gen="P"),
    ]
    assert rp.validate_desecrated_affix_policy("chase", over_cap)


def test_rare_policy_special_affix_indices_late_passes_with_4_t2_and_1_special() -> None:
    errs = rp.validate_rare_item_policy(
        "late",
        slot="BodyArmour",
        item_name="Test Plate",
        explicit_lines=[
            "+90 to maximum Life",
            "+120 to Armour",
            "+40% to Fire Resistance",
            "+40% to Cold Resistance",
            "+1 to Level of all Skill Gems",
        ],
        affix_tiers=[2, 2, 2, 2, 1],
        special_affix_indices={4},
    )
    assert errs == []


def test_rare_policy_special_affix_indices_still_enforces_natural_t1_cap() -> None:
    errs = rp.validate_rare_item_policy(
        "late",
        slot="BodyArmour",
        item_name="Test Plate",
        explicit_lines=[
            "+100 to maximum Life",
            "+120 to Armour",
            "+40% to Fire Resistance",
            "+40% to Cold Resistance",
            "+1 to Level of all Skill Gems",
        ],
        affix_tiers=[1, 2, 2, 2, 1],
        special_affix_indices={4},
    )
    assert any("T1" in e for e in errs)


def test_rare_policy_special_affix_indices_still_enforces_mid_generic_only_lines() -> None:
    errs = rp.validate_rare_item_policy(
        "mid",
        slot="Amulet",
        item_name="Test Amulet",
        explicit_lines=[
            "+50 to maximum Life",
            "+30 to maximum Mana",
            "+1 to Level of all Skill Gems",
        ],
        affix_tiers=[3, 3, 1],
        special_affix_indices={2},
    )
    assert any("skill_level" in e or "disallowed" in e for e in errs)


def test_rare_policy_special_affix_indices_still_enforces_total_mod_count() -> None:
    late_errs = rp.validate_rare_item_policy(
        "late",
        slot="BodyArmour",
        item_name="Test Plate",
        explicit_lines=[
            "+90 to maximum Life",
            "+120 to Armour",
            "+40% to Fire Resistance",
            "+40% to Cold Resistance",
            "+40% to Lightning Resistance",
            "+1 to Level of all Skill Gems",
        ],
        affix_tiers=[2, 2, 2, 2, 2, 1],
        special_affix_indices={5},
    )
    assert any("6 explicit mods exceeds late max 5" in e for e in late_errs)

    chase_errs = rp.validate_rare_item_policy(
        "chase",
        slot="BodyArmour",
        item_name="Test Plate",
        explicit_lines=[
            "+90 to maximum Life",
            "+120 to Armour",
            "+40% to Fire Resistance",
            "+40% to Cold Resistance",
            "+40% to Lightning Resistance",
            "+30% to Chaos Resistance",
            "+1 to Level of all Skill Gems",
        ],
        affix_tiers=[2, 2, 2, 2, 2, 2, 1],
        special_affix_indices={6},
    )
    assert any("7 explicit mods exceeds chase max 6" in e for e in chase_errs)
