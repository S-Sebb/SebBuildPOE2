"""Regression tests for PoE2 1.0+ Lineage Support sync and StageSpec min_item_rarity floors."""

from __future__ import annotations

import json
from pathlib import Path

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import validators as v
from sebbuild_poe2.unified import specs


def test_stage_spec_min_item_rarity_defaults_and_tiers():
    manual = specs.StageSpec(
        stage_num=1,
        name="Act 1",
        tier="campaign",
        char_lv=16,
        passive_budget=19,
        asc_pts=0,
        ilvl_cap=16,
        max_support_tier=1,
        allow_lineage=False,
        max_links=3,
        budget_cap_div=None,
        require_ele_res_cap=False,
        min_pob_ehp=0.0,
        max_respec_from_prev=None,
    )
    assert manual.min_item_rarity == 0.0

    for build_spec in (specs.CHAYULA_DAGGER_SPEC, specs.MAA_SWORD_SPEC):
        for name in ("Act 1", "Act 2", "Act 3", "Act 4", "Act 5", "Act 6", "Early", "Mid"):
            assert build_spec.stage(name).min_item_rarity == 0.0
        assert build_spec.stage("Late").min_item_rarity == 30.0
        assert build_spec.stage("Chase").min_item_rarity == 100.0


def test_validators_lineage_supports_active_90_and_obtainability():
    lineage = v.load_lineage_supports()
    assert len(lineage) == 90

    for active_name in (
        "bhatair's vengeance",
        "daresso's passion",
        "lundara's gale",
        "zarokh's revolt",
    ):
        assert active_name in lineage

    for dnt_name in ("atziri's call", "dreamer's knell", "styrn's anthem"):
        assert dnt_name not in lineage
        assert not v.is_obtainable_lineage_support(dnt_name)

    assert not v.is_obtainable_lineage_support("Brutus' Brain")
    assert not v.is_obtainable_lineage_support("Catha's Brilliance")
    assert v.UNOBTAINABLE_LINEAGE_1_0 == frozenset({"brutus' brain", "catha's brilliance"})
    assert gm.UNOBTAINABLE_LINEAGE_1_0 == v.UNOBTAINABLE_LINEAGE_1_0

    obtainable = [name for name in lineage if v.is_obtainable_lineage_support(name)]
    assert len(obtainable) == 88


def test_gem_meta_resolves_all_90_lineage_supports_and_diacritics():
    all_meta = gm.load_all_gem_meta()
    norm_keys = {gm._norm_key(k) for k in all_meta}
    missing = gm._GGPK_LINEAGE_SUPPORTS - norm_keys
    assert missing == frozenset()

    for name in (
        "Dialla's Desire",
        "Rigwald's Ferocity",
        "Medved's Felling",
        "Uul-Netol's Embrace",
        "Vorana's Siege",
        "Uhtred's Rite",
        "Mórrigan's Insight",
        "Morrigan's Insight",
        "Oisín's Oath",
        "Oisin's Oath",
        "Innocence's Ambition",
        "Bhatair's Vengeance",
        "Lundara's Gale",
        "Zarokh's Revolt",
    ):
        meta = gm.get_gem_meta(name)
        assert meta.is_support is True
        assert meta.is_lineage is True
        assert meta.req_level is not None and meta.req_level > 0
        assert meta.cost_multiplier_pct is not None and meta.cost_multiplier_pct > 0
        assert meta.tags and "Lineage" in meta.tags


def test_lineage_json_overlay_is_loaded_when_present(tmp_path: Path):
    payload = {
        "entries": [
            {
                "name_en": "Zarokh's Revolt",
                "slug": "Zarokhs_Revolt",
                "req_lv": 65,
                "cost_mult": 2.0,
                "spirit_cost_flat": 0,
                "tags": ["Support", "Spell"],
                "compatibility_rules": {"attr_req": {"str": 0, "dex": 0, "int": 5}, "gem_family": ["Seal"]},
            }
        ]
    }
    (tmp_path / "lineage_supports_1.0.json").write_text(json.dumps(payload), encoding="utf-8")
    meta = gm.get_gem_meta("Zarokh's Revolt", poe2db_dir=tmp_path)
    assert meta.is_lineage is True
    assert meta.req_level == 65
    assert meta.cost_multiplier_pct == 200
    assert "Lineage" in meta.tags
    assert meta.support_req_int == 5
    assert "zarokh's revolt" in v.load_lineage_supports(tmp_path)
