"""Wave v20e tests: Atziri's Splendour cross-slot enumeration."""

from __future__ import annotations

from sebbuild_poe2.unified import specs
from sebbuild_poe2.unified import uniques_engine as ue

_EXPECTED_TARGETS = ("Helmet", "Gloves", "Boots", "Shield")


def _stage(tier: str) -> specs.StageSpec:
    for st in specs.DEFAULT_STAGES:
        if st.tier.lower() == tier.lower() or st.name.lower() == tier.lower():
            return st
    raise KeyError(tier)


def test_atziris_splendour_early_and_mid_emit_top_two_targets() -> None:
    weights = {"inc_ms": 5.0, "attack_speed": 3.0}
    ranked = ue._rank_atziri_targets(weights)
    assert ranked[:2] == ["Boots", "Gloves"]

    for tier in ("early", "mid"):
        stage = _stage(tier)
        variants = ue.synthesize_unique_variants("Atziri's Splendour", "BodyArmour1", stage, weights)
        assert len(variants) == 2
        assert [m["atziris_splendour_target"] for _, _, m in variants] == ranked[:2]
        assert variants[0][2]["variant_id"] == "atziris_splendour_base_6s"
        assert variants[1][2]["variant_id"] == "atziris_splendour_base_6s_gloves"
