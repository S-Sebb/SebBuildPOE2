"""Tests for v18 catalog ilvl preservation during re-finalization and zh_TW notable dictionary entry."""

from __future__ import annotations

import json

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import paths as _paths
from sebbuild_poe2.unified import catalog, export


def test_finalize_unified_item_preserves_ilvl_on_late_assassin_garb() -> None:
    base = catalog.get_base_def("Assassin Garb")
    assert base.req_lv == 73
    assert base is im.BASES.get("Assassin Garb")

    affixes = [
        im.make_affix("Body_Armours_dex_int", "Virile", (130.0,)),
        im.make_affix("Body_Armours_dex_int", "of the Leopard", (26.0,)),
    ]
    assert all(a.level <= 71 for a in affixes)

    item = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Rare",
        name="Shadow Shroud",
        base_name="Assassin Garb",
        ilvl=82,
        quality=20,
        affixes=affixes,
        unique_lines=[],
        augments=["Greater Body Rune", "Perfect Iron Rune (Armour)"],
        computed_local={},
        computed_global={},
    )

    # Delegated im.finalize_item path
    finalized = catalog.finalize_unified_item(item)
    assert finalized.ilvl == 82
    assert finalized.req_lv == 73

    # Re-finalizing again with updated augments must still keep ilvl=82
    item.augments = ["Perfect Iron Rune (Armour)", "Perfect Iron Rune (Armour)"]
    refinalized = catalog.finalize_unified_item(item)
    assert refinalized.ilvl == 82

    # Local fallback path (triggered by explicit "Corrupted" line)
    corrupted_item = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Rare",
        name="Shadow Shroud",
        base_name="Assassin Garb",
        ilvl=82,
        quality=20,
        affixes=list(affixes),
        unique_lines=["Corrupted"],
        augments=["Greater Body Rune", "Perfect Iron Rune (Armour)"],
        computed_local={},
        computed_global={},
    )
    corrupted_final = catalog.finalize_unified_item(corrupted_item)
    assert corrupted_final.ilvl == 82
    assert corrupted_final.req_lv == 73


def test_fortified_flask_zh_tw_dictionary_and_export_lookup() -> None:
    dict_path = _paths.POE2DB_DIR / "zh_tw_dictionary_1.0.json"
    doc = json.loads(dict_path.read_text(encoding="utf-8"))
    assert doc["notables"]["Fortified Flask"] == "護體藥劑"

    # export.py exposes _loc_anoint (no _loc_notable exists), which reads dictionary["notables"].
    export._load_zh_tw_dictionary.cache_clear()
    assert export._loc_anoint("Fortified Flask", "zh_TW") == "護體藥劑"
    assert export._loc_anoint("Fortified Flask", "en") == "Fortified Flask"
    assert export._loc_anoint("Bestial Rage", "zh_TW") == "野獸狂怒"


def test_inspiring_leader_banner_res_is_conditional_not_permanent_defence() -> None:
    from sebbuild_poe2.core import tree_graph as tg
    from sebbuild_poe2.core import tree_parser as tp

    raw_nodes = tg.load_raw_tree()["nodes"]
    parsed = tp.parse_single_node(
        "4661",
        raw_nodes["4661"],
        tp.BuildArchetypeProfile(name="banner_test", uses_banners=True),
    )
    assert parsed.defence.get("fire_res", 0.0) == 0.0
    assert parsed.defence.get("cold_res", 0.0) == 0.0
    assert parsed.defence.get("light_res", 0.0) == 0.0
    assert parsed.conditionals.get("banner_all_ele_res") == 25.0
