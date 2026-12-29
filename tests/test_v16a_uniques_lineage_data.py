"""Tests for Wave 16a updates to uniques_1.0.json, lineage_supports_1.0.json, and zh_tw_dictionary_1.0.json."""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data" / "poe2db_1.0"

DOWNSIDE_UNSAFE_6 = (
    "Arvil's Wheel",
    "Aurseize",
    "Coat of Red",
    "Doedre's Tenure",
    "Enfolding Dawn",
    "Gloamgown",
)

UNIQUE_JEWELS_6 = (
    "Against the Darkness",
    "Controlled Metamorphosis",
    "Flesh Crucible",
    "From Nothing",
    "Heart of the Well",
    "Megalomaniac",
)

RECLASSIFIED_BESPOKE_30 = (
    "Apron of Emiran",
    "Bones of Ullr",
    "Briarpatch",
    "Brynhand's Mark",
    "Bushwhack",
    "Candlemaker",
    "Carnage Heart",
    "Chainsting",
    "Couture of Crimson",
    "Daevata's Wind",
    "Fidelio",
    "Foxshade",
    "Ghostmarch",
    "Gifts from Above",
    "Hoghunt",
    "Hrimnor's Hymn",
    "Hyrri's Ire",
    "Irongrasp",
    "Legionstride",
    "Mist Whisper",
    "Nazir's Judgement",
    "Nightscale",
    "Radiant Grief",
    "Rise of the Phoenix",
    "Shyaba",
    "Splinterheart",
    "Taryn's Shiver",
    "The Blood Thorn",
    "The Honoured Dead",
    "Wondertrap",
)

NEW_GENERIC_LINEAGE_3 = (
    "Seraph's Heart",
    "Tacati's Ire",
    "Vilenta's Propulsion",
)

NEW_BESPOKE_LINEAGE_19 = (
    "Ailith's Chimes",
    "Arakaali's Lust",
    "Arbiter's Ignition",
    "Atziri's Allure",
    "Darktongue's Reproach",
    "Esh's Prowess",
    "Innocence's Ambition",
    "Khatal's Rejuvenation",
    "Ngamahu's Fire",
    "Paquate's Pact",
    "Sevira's Devotion",
    "Sevira's Malice",
    "Styrn's Ferocity",
    "Styrn's Mountain",
    "Uhtred's Constellation",
    "Uhtred's Rite",
    "Vruun's Inevitability",
    "Zarokh's Refrain",
    "Zarokh's Revolt",
)

V20E_BESPOKE_LINEAGE = ("Silas' Hunger",)

UNOBTAINABLE_2 = ("Brutus' Brain", "Catha's Brilliance")


def test_uniques_1_0_metadata_and_reclassifications() -> None:
    doc = json.loads((DATA_DIR / "uniques_1.0.json").read_text(encoding="utf-8"))
    for key in ("schema_version", "source", "pricing_policy", "uniques"):
        assert key in doc

    uniques = doc["uniques"]
    assert len(uniques) == 501

    for name in DOWNSIDE_UNSAFE_6:
        u = uniques[name]
        assert u["classification"] == "fail_closed_unmodeled", name
        assert u.get("fail_closed_reasons"), f"Missing fail_closed_reasons for {name}"

    for name in UNIQUE_JEWELS_6:
        u = uniques[name]
        assert u["classification"] == "bespoke_mechanic", name
        assert u.get("bespoke_spec"), f"Missing bespoke_spec for {name}"
        assert u.get("reclassification_note"), f"Missing reclassification_note for {name}"

    pob = uniques["Prism of Belief"]
    assert pob["classification"] == "bespoke_mechanic"
    assert pob.get("reclassification_note")

    v18_fail_closed_subset = {"Candlemaker", "Carnage Heart"}
    for name in RECLASSIFIED_BESPOKE_30:
        u = uniques[name]
        if name in v18_fail_closed_subset:
            assert u["classification"] == "fail_closed_unmodeled", name
        else:
            assert u["classification"] == "bespoke_mechanic", name
        assert u.get("reclassification_note"), f"Missing reclassification_note for {name}"


def test_lineage_supports_reconciles_27_3_19_39_plus_2() -> None:
    doc = json.loads((DATA_DIR / "lineage_supports_1.0.json").read_text(encoding="utf-8"))
    supports = doc["lineage_supports"]
    assert len(supports) == 90

    obtainable = {k: v for k, v in supports.items() if v.get("obtainable_in_1_0") is True}
    unobtainable = {k: v for k, v in supports.items() if v.get("obtainable_in_1_0") is False}
    assert len(obtainable) == 88
    assert sorted(unobtainable.keys()) == sorted(UNOBTAINABLE_2)
    for name in UNOBTAINABLE_2:
        assert supports[name]["classification"] == "fail_closed_unmodeled"

    for name in NEW_GENERIC_LINEAGE_3:
        s = supports[name]
        assert s["classification"] == "generic_support_effect", name
        assert isinstance(s["cost_mult"], (int, float))
        assert s["req_lv"] == 65
        assert s["lineage_mechanic"] is None
        assert isinstance(s.get("generic_effects"), dict)
        assert s.get("fail_closed_reasons") == []

    for name in (*NEW_BESPOKE_LINEAGE_19, *V20E_BESPOKE_LINEAGE):
        s = supports[name]
        assert s["classification"] == "bespoke_primitive", name
        assert isinstance(s["cost_mult"], (int, float))
        assert s["req_lv"] == 65
        assert isinstance(s.get("lineage_mechanic"), str) and s["lineage_mechanic"]
        assert s.get("limit_global") is True
        assert isinstance(s.get("gem_family"), list) and s["gem_family"]
        assert s.get("fail_closed_reasons") == []

    for name in ("Paquate's Pact", "Darktongue's Reproach", "Sevira's Devotion"):
        mp = supports[name].get("mechanic_params") or {}
        table = mp.get("level_table_1_20")
        assert isinstance(table, dict) and len(table) == 20, f"{name} missing 1-20 table"

    fc_obtainable = [k for k, v in obtainable.items() if v["classification"] == "fail_closed_unmodeled"]
    already_modeled = [
        k
        for k, v in obtainable.items()
        if v["classification"] in ("generic_support_effect", "bespoke_sim_mechanic", "bespoke_primitive")
        and k not in NEW_GENERIC_LINEAGE_3
        and k not in NEW_BESPOKE_LINEAGE_19
        and k not in V20E_BESPOKE_LINEAGE
    ]
    assert len(fc_obtainable) == 0
    assert len(NEW_GENERIC_LINEAGE_3) == 3
    assert len(NEW_BESPOKE_LINEAGE_19) == 19
    assert len(V20E_BESPOKE_LINEAGE) == 1
    assert len(already_modeled) == 65  # 27 original + 38 PR 2 newly modeled obtainable Lineage supports
    assert (
        len(already_modeled)
        + len(NEW_GENERIC_LINEAGE_3)
        + len(NEW_BESPOKE_LINEAGE_19)
        + len(V20E_BESPOKE_LINEAGE)
        + len(fc_obtainable)
        == 88
    )


def test_zh_tw_dictionary_preserved_and_valid() -> None:
    doc = json.loads((DATA_DIR / "zh_tw_dictionary_1.0.json").read_text(encoding="utf-8"))
    for key in (
        "schema_version",
        "uniques",
        "lineage_supports",
        "bases",
        "augments",
        "notables",
        "mod_templates",
    ):
        assert key in doc

    assert len(doc["uniques"]) == 501
    assert len(doc["lineage_supports"]) == 90
    assert len(doc["bases"]) == 1801
    assert len(doc["augments"]) == 342
    assert len(doc["mod_templates"]) >= 1421
    assert doc["mod_templates"]["-# physical damage taken from attack hits"] == "-{0}受到的攻擊擊中物理傷害"
