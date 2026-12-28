"""Wave v20e tests: Atziri's Splendour cross-slot enumeration, zh_TW supports, and Loreweave ban."""

from __future__ import annotations

import json
import re

from sebbuild_poe2.core import paths as _paths
from sebbuild_poe2.unified import specs
from sebbuild_poe2.unified import uniques_engine as ue

_EXPECTED_TARGETS = ("Helmet", "Gloves", "Boots", "Shield")
_ASCII_ALPHA_RE = re.compile(r"[A-Za-z]")
_TIER_SUFFIX_RE = re.compile(r"\s+(?:I|II|III|IV|V)$")


def _stage(tier: str) -> specs.StageSpec:
    for st in specs.DEFAULT_STAGES:
        if st.tier.lower() == tier.lower() or st.name.lower() == tier.lower():
            return st
    raise KeyError(tier)


def test_atziris_splendour_late_and_chase_emit_all_four_targets() -> None:
    weights = {"inc_ms": 5.0, "attack_speed": 3.0}
    best = ue._pick_atziri_target(weights)
    assert best == "Boots"

    for tier in ("late", "chase"):
        stage = _stage(tier)
        variants = ue.synthesize_unique_variants("Atziri's Splendour", "BodyArmour1", stage, weights)
        assert variants
        # Best-scoring target stays first with canonical variant_id.
        assert variants[0][2]["atziris_splendour_target"] == best
        assert variants[0][2]["variant_id"] == "atziris_splendour_base_6s"

        targets_seen = {m["atziris_splendour_target"] for _, _, m in variants}
        assert targets_seen == set(_EXPECTED_TARGETS)

        variant_ids = [m["variant_id"] for _, _, m in variants]
        assert len(variant_ids) == len(set(variant_ids))

        cross_slot_lines: set[str] = set()
        for item, _price, meta in variants:
            target = meta["atziris_splendour_target"]
            phrase = target if target in ("Gloves", "Boots") else f"a {target}"
            expected_line = f"This item gains bonuses from Socketed Soul Cores as though it was also {phrase}"
            assert expected_line in item.unique_lines
            assert "Only Soul Cores can be Socketed in this item" in item.unique_lines
            assert item.computed_global.get("only_soul_cores") == 1.0
            assert item.computed_global.get("socket_count") == 6.0
            cross_slot_lines.add(expected_line)

        assert len(cross_slot_lines) == 4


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


def test_v20e_zh_tw_supports_dictionary_entries() -> None:
    dict_path = _paths.POE2DB_DIR / "zh_tw_dictionary_1.0.json"
    raw = dict_path.read_bytes()
    assert b"\r\n" not in raw
    doc = json.loads(raw.decode("utf-8"))

    # Expected official PoE2 1.0+ zh_TW names from live poe2db.tw/tw/<Slug>
    expected_supports = {
        "Perpetual Charge": "永恆充能",
        "Heightened Charges": "能量球增強",
        "Charge Profusion I": "充能滿盈 I",  # official poe2db.tw uses ASCII Roman numeral I
        "Eternal Mark": "永恆印記",
        "Pure Brutality": "純粹殘暴",
        "Freeze": "冰凍",
        "Volatile Shades": "幽影爆炸",
    }
    supports_sec = doc["supports"]
    for en, zh in expected_supports.items():
        assert supports_sec[en] == zh
        stem = _TIER_SUFFIX_RE.sub("", zh)
        assert stem
        assert not _ASCII_ALPHA_RE.search(stem), f"{en!r} -> {zh!r} contains unexpected ASCII letters"

    # Silas' Hunger stays in lineage_supports (90 entries preserved).
    assert len(doc["lineage_supports"]) == 90
    silas_zh = doc["lineage_supports"]["Silas' Hunger"]
    assert silas_zh == "賽拉斯的饑渴"
    assert not _ASCII_ALPHA_RE.search(silas_zh)


def test_loreweave_remains_banned_from_selection_helpers() -> None:
    assert "Loreweave" in ue.BANNED_UNIQUES
    for tier in ("late", "chase"):
        stage = _stage(tier)
        weights = {"fire_res": 2.0, "cold_res": 2.0, "light_res": 2.0, "max_life": 1.0}
        pre = ue.prescreen_uniques_for_slot("BodyArmour1", stage, None, weights, top_k=50)
        assert "Loreweave" not in {it.name for it, _, _ in pre}
        all_legal = ue.all_legal_uniques_for_slot("BodyArmour1", stage, None, weights)
        assert "Loreweave" not in {it.name for it, _, _ in all_legal}
