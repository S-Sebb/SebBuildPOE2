"""Parity and performance regression tests for Wave 15 (v15) export, audit, and PoB2 EHP optimizations."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from sebbuild_poe2.core import pob_ehp
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified import audit
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified.optimizer import UnifiedBuildResults

_HAS_LIVE_POB2 = bool(os.environ.get(pob_ehp.ENV_POB2_SRC, "").strip())


# ---------------------------------------------------------------------------
# export.py localization parity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "expected_zh"),
    [
        ("+85 to maximum Life", "+85 最大生命"),
        ("+42% to Fire and Cold Resistances", "+42% 火焰與冰冷抗性"),
        ("+20 to Strength and Intelligence", "+20 力量與智慧"),
        ("Gain 12% of Physical Damage as Extra Fire Damage", "獲得 12% 物理傷害的額外火焰傷害"),
        ("Adds 15 to 28 Cold Damage to Attacks", "攻擊附加 15 至 28 冰冷傷害"),
        ("120% increased Physical Damage", "物理傷害提高 120%"),
        ("-1% to all Maximum Elemental Resistances", "全部最大元素抗性 -1%"),
        ("+3 to Level of all Melee Skills", "所有近戰技能等級 +3"),
        ("Corrupted", "已汙染"),
        ("Sanctified", "已聖化"),
        ("Grants Skill: Level 12 War Banner", "賦予技能：等級 12 戰爭之旗"),
        ("15% reduced Charm Charges used", "護符充能消耗減少 15%"),
    ],
)
def test_loc_mod_line_parity_en_and_zh_tw(line: str, expected_zh: str) -> None:
    assert exp._loc_mod_line(line, "en") == line
    assert exp._loc_mod_line(line, "zh_TW") == expected_zh
    # Repeated call hits lru_cache and returns identical bytes
    assert exp._loc_mod_line(line, "zh_TW") == expected_zh


def test_loc_jewel_line_parity_including_being_edge_case() -> None:
    assert exp._loc_jewel_line("10% increased Attack Damage per 10 Strength", "en") == (
        "10% increased Attack Damage per 10 Strength"
    )
    assert exp._loc_jewel_line("10% increased Attack Damage per 10 Strength", "zh_TW") == (
        "每 10 點力量：攻擊傷害提高 10%"
    )
    assert exp._loc_jewel_line("8% increased Attack Speed with Swords", "zh_TW") == "劍類攻擊速度提高 8%"
    assert exp._loc_jewel_line("12% increased Critical Hit Chance for Attacks", "zh_TW") == "增加12%攻擊暴擊率"
    # Exact sequential fallback order: "being" is stripped to "" before "connected" -> "連線"
    being_line = "without being connected to your tree"
    zh_being = exp._loc_jewel_line(being_line, "zh_TW")
    assert "being" not in zh_being.lower()
    assert "無需" in zh_being
    assert "連線" in zh_being
    assert "你的" in zh_being
    assert "天賦樹" in zh_being
    # Cache hit parity
    assert exp._loc_jewel_line(being_line, "zh_TW") == zh_being


# ---------------------------------------------------------------------------
# audit.py Pillar 4 alias parity & graph/travel cache parity
# ---------------------------------------------------------------------------


def test_pillar4_mention_present_overlapping_aliases_en_and_cjk() -> None:
    # Word boundaries prevent false EN substring hits while matching exact phrases
    assert audit._mention_present("Use War Banner on boss", "war banner") is True
    assert audit._mention_present("Use Shroud of the Lightless", "shroud") is True
    assert audit._mention_present("Equipped Sorrowshroud chest", "shroud") is False
    assert audit._mention_present("Double Slash -> Flicker Strike", "double slash") is True
    assert audit._mention_present("Double Slash -> Flicker Strike", "slash") is True
    # CJK plain substring matching preserves overlapping alias semantics
    assert audit._mention_present("使用戰爭旌旗增傷", "戰爭旌旗") is True
    assert audit._mention_present("使用戰爭旌旗增傷", "旌旗") is True
    assert audit._mention_present("使用戰爭旌旗增傷", "冰霜之刃") is False


def test_alias_caches_are_lru_cached() -> None:
    a1 = audit._known_skill_aliases()
    a2 = audit._known_skill_aliases()
    assert a1 is a2
    u1 = audit._known_unique_aliases()
    u2 = audit._known_unique_aliases()
    assert u1 is u2


def test_audit_unified_results_shares_tree_graph_cache() -> None:
    sample_path = Path("builds/unified_monk_dagger_en/monk_dagger_unified_results.json")
    if not sample_path.is_file():
        pytest.skip("Sample unified results JSON not present")
    results = UnifiedBuildResults.load_json(sample_path)
    orig_init = tg.TreeGraph.__init__
    init_calls: list[tuple[str, str, tuple[str, ...]]] = []

    def _counting_init(self, class_name, *args, ascendancy_id="", roots=None, **kwargs):
        init_calls.append((class_name, ascendancy_id, tuple(roots or ())))
        return orig_init(self, class_name, *args, ascendancy_id=ascendancy_id, roots=roots, **kwargs)

    with patch.object(tg.TreeGraph, "__init__", _counting_init):
        rep = audit.audit_unified_results(results, recheck_optimality=False)

    assert rep.summary["stages_audited"] == len(results.ordered_stages())
    # Distinct (class, ascendancy, root) keys should be built only once across all 10 stages
    assert len(init_calls) == len(set(init_calls))


# ---------------------------------------------------------------------------
# export.py verify_dual_weapon_set_pob_ehp(..., default_xml=...) parity
# ---------------------------------------------------------------------------


def test_verify_dual_ws_reuses_default_xml() -> None:
    sample_path = Path("builds/unified_monk_dagger_en/monk_dagger_unified_results.json")
    if not sample_path.is_file():
        pytest.skip("Sample unified results JSON not present")
    results = UnifiedBuildResults.load_json(sample_path)
    default_xml = exp.build_unified_pob2_xml(results, validate=True)

    calls: list[int | None] = []
    orig_build = exp.build_unified_pob2_xml

    def _spy_build(res, *, force_ws=None, validate=True, **kwargs):
        calls.append(force_ws)
        return orig_build(res, force_ws=force_ws, validate=validate, **kwargs)

    def _fake_measure(_xml: str) -> dict[str, float]:
        return {"late": 13000.0, "chase": 16000.0}

    with patch.object(exp, "build_unified_pob2_xml", side_effect=_spy_build):
        out = exp.verify_dual_weapon_set_pob_ehp(
            results,
            measure_fn=_fake_measure,
            enforce_floors=True,
            default_xml=default_xml,
        )

    assert out["ws1"] == {"late": 13000.0, "chase": 16000.0}
    assert out["ws2"] == {"late": 13000.0, "chase": 16000.0}
    # Only WS1 and WS2 XMLs should be rebuilt; default XML (force_ws=None) is reused!
    assert calls == [1, 2]
    assert results.pob_ehp_verification is not None


# ---------------------------------------------------------------------------
# pob_ehp.py measure_pob_ehp_batch parity
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{pob_ehp.ENV_POB2_SRC} not set")
def test_measure_pob_ehp_batch_matches_detailed_bit_for_bit() -> None:
    xml_paths = sorted(Path("builds").glob("unified_*/pob2/*.xml"))[:2]
    if not xml_paths:
        pytest.skip("No unified PoB2 XML fixtures found under builds/")
    xml_texts = [p.read_text(encoding="utf-8") for p in xml_paths]

    batch_out = pob_ehp.measure_pob_ehp_batch([(txt, None, False) for txt in xml_texts])
    assert len(batch_out) == len(xml_texts)
    for txt, b_res in zip(xml_texts, batch_out, strict=True):
        s_res = pob_ehp.measure_pob_ehp_detailed(txt, expected_weapon_set=None, allow_partial_pack=False)
        assert b_res == s_res
