"""Tests for PoE2 1.0+ Lineage support loading, Spirit reservation, DNT exclusion, tags, skill-type rules, and search gating."""

from __future__ import annotations

import shutil
from pathlib import Path

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.core import validators as V


def test_lineage_json_only_dir_loads_all_90(tmp_path: Path) -> None:
    src = _P.POE2DB_DIR / "lineage_supports_1.0.json"
    shutil.copy2(src, tmp_path / "lineage_supports_1.0.json")

    loaded_names = V.load_lineage_supports(tmp_path)
    assert len(loaded_names) == 90

    records = gm._load_lineage_records(tmp_path)
    assert len(records) == 90
    rec_names = {V._norm_key(str(r["name_en"])) for r in records}
    assert rec_names == loaded_names


def test_tangmazu_thurible_reserves_30_spirit() -> None:
    meta = gm.load_all_gem_meta()
    thurible = meta["Tangmazu's Thurible"]
    assert thurible.additional_reservation_spirit == 30

    # Attrition has 30 base Spirit; adding Tangmazu's Thurible (+30 Spirit) requires 60 total.
    # With total_spirit=59, validate_skill_bar_legality must report a Spirit violation.
    errs_short = gm.validate_skill_bar_legality(
        [("Attrition", ("Tangmazu's Thurible",))],
        total_spirit=59,
        check_poe2db_compatibility=False,
    )
    assert any("Spirit" in e or "spirit" in e for e in errs_short), errs_short
    assert any("60" in e for e in errs_short), errs_short

    errs_ok = gm.validate_skill_bar_legality(
        [("Attrition", ("Tangmazu's Thurible",))],
        total_spirit=60,
        check_poe2db_compatibility=False,
    )
    assert not any("Spirit" in e or "spirit" in e for e in errs_ok), errs_ok


def test_dnt_lineage_excluded_and_count_is_90() -> None:
    meta = gm.load_all_gem_meta()
    lineage = [v for v in meta.values() if v.is_lineage]
    assert len(lineage) == 90
    assert "Styrn's Anthem" not in meta
    assert "Atziri's Call" not in meta
    assert "Dreamer's Knell" not in meta


def test_header_tags_no_html_artifacts() -> None:
    meta = gm.load_all_gem_meta()
    for name in (
        "Archon of Chayula",
        "Atziri's Impatience",
        "Daresso's Passion",
        "Garukhan's Resolve",
        "Guatelitzi's Ablation",
        "Tasalio's Rhythm",
        "Xibaqua's Rending",
    ):
        tags = meta[name].tags
        assert tags, f"Expected non-empty tags for {name}"
        assert all('">' not in t for t in tags), f"HTML artifact in {name} tags: {tags}"
        assert all(V._norm_key(t) != V._norm_key(name) for t in tags), f"Gem name leaked into {name} tags: {tags}"


def test_empty_supported_by_hosts_reject_incompatible_lineage() -> None:
    meta = gm.load_all_gem_meta()
    incompatible_for_buffs = (
        "Hyrri's Draw",
        "Zarokh's Refrain",
        "Zarokh's Revolt",
        "Ngamahu's Fire",
        "Arbiter's Ignition",
        "Atziri's Allure",
        "Paquate's Pact",
        "Daresso's Passion",
        "Styrn's Ferocity",
        "Rigwald's Ferocity",
        "Dominus' Grasp",
        "Medved's Felling",
        "Meginord's Pride",
    )
    for host in ("Attrition", "Blood Rage", "Withering Presence"):
        assert not meta[host].supported_by
        for sup in incompatible_for_buffs:
            assert gm._support_matches_host_skill_types(meta[host], meta[sup]) is False, f"{host} should reject {sup}"
        errs = gm.validate_skill_bar_legality([(host, ("Hyrri's Draw",))])
        assert any("Hyrri's Draw" in e for e in errs), f"Expected {host} to reject Hyrri's Draw, got {errs}"

    # Persistent buff Lineage supports are allowed on Persistent Buff hosts, denied on non-Persistent Blood Rage.
    for sup in ("Atziri's Communion", "Her Declaration", "Seraph's Heart"):
        assert gm._support_matches_host_skill_types(meta["Attrition"], meta[sup]) is True
        assert gm._support_matches_host_skill_types(meta["Withering Presence"], meta[sup]) is True
        assert gm._support_matches_host_skill_types(meta["Blood Rage"], meta[sup]) is False


def test_datamined_legal_supports_enforces_req_level_obtainable_and_tier() -> None:
    # Unobtainable 1.0 Lineage supports must never appear even at high level / chase tier.
    pool = [
        "Brutus' Brain",
        "Catha's Brilliance",
        "Uruk's Smelting",
        "Atziri's Communion",
    ]
    res_chase = sks.datamined_legal_supports(
        "Attrition",
        char_lv=98,
        allow_lineage=True,
        tier="chase",
        candidate_pool=pool,
    )
    assert "Brutus' Brain" not in res_chase
    assert "Catha's Brilliance" not in res_chase
    assert "Uruk's Smelting" in res_chase
    assert "Atziri's Communion" in res_chase

    # Low char_lv filters out req_level=65 Lineage supports.
    res_low_lv = sks.datamined_legal_supports(
        "Attrition",
        char_lv=50,
        allow_lineage=True,
        tier="chase",
        candidate_pool=pool,
    )
    assert "Uruk's Smelting" not in res_low_lv
    assert "Atziri's Communion" not in res_low_lv

    # Campaign / early tier excludes mid/late/chase Lineage supports.
    res_early = sks.datamined_legal_supports(
        "Attrition",
        char_lv=98,
        allow_lineage=True,
        tier="early",
        candidate_pool=pool,
    )
    assert "Uruk's Smelting" not in res_early
    assert "Atziri's Communion" not in res_early

    # Default tier=None remains backwards-compatible.
    res_default = sks.datamined_legal_supports(
        "Attrition",
        char_lv=98,
        allow_lineage=True,
        candidate_pool=pool,
    )
    assert "Uruk's Smelting" in res_default
    assert "Atziri's Communion" in res_default
    assert "Brutus' Brain" not in res_default
    assert "Catha's Brilliance" not in res_default
