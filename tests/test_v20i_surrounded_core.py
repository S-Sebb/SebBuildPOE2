"""Tests for Wave v20i-1: Surrounded passive bridge, tree_audit weights, and Priority-1 zh_TW dictionary."""

from __future__ import annotations

import json

from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import export

EXPECTED_NEW_SURROUNDED_KEYS: dict[str, tuple[str, ...]] = {
    "conditionals": (
        "evasion_while_surrounded",
        "armour_while_surrounded",
        "ar_ev_while_surrounded",
        "move_speed_while_surrounded",
        "deflect_rating_while_surrounded",
        "stun_and_ailment_threshold_surrounded",
    ),
    "sustain": ("life_regen_pct_while_surrounded",),
    "utility": ("surrounded_aoe_inc",),
}


def _surrounded_test_profile() -> tp.BuildArchetypeProfile:
    return tp.BuildArchetypeProfile(
        name="surrounded_test",
        weapon_types=frozenset({"sword", "dagger", "axe", "mace", "spear", "quarterstaff", "bow", "crossbow"}),
        uses_armour=True,
        uses_evasion=True,
        uses_deflection=True,
    )


def test_surrounded_keys_bridged_and_weighted() -> None:
    for bucket, keys in EXPECTED_NEW_SURROUNDED_KEYS.items():
        bmap = psb.COMMON_BUCKET_KEY_MAPS[bucket]
        for key in keys:
            assert bmap.get(key) == key, f"Missing or non-canonical bridge for {bucket}.{key}"

    assert ta._CONDITIONAL_KEY_WEIGHT["evasion_while_surrounded"] > 0.0
    assert ta._CONDITIONAL_KEY_WEIGHT["armour_while_surrounded"] > 0.0
    assert ta._CONDITIONAL_KEY_WEIGHT["ar_ev_while_surrounded"] > 0.0
    assert ta._CONDITIONAL_KEY_WEIGHT["deflect_rating_while_surrounded"] > 0.0
    assert ta._CONDITIONAL_KEY_WEIGHT["stun_and_ailment_threshold_surrounded"] > 0.0
    assert ta._CONDITIONAL_UTILITY_KEY_WEIGHT["move_speed_while_surrounded"] > 0.0
    assert ta._CONDITIONAL_OFFENCE_KEY_WEIGHT["inc_as_while_surrounded"] > 0.0
    assert ta._SUSTAIN_KEY_WEIGHT["life_regen_pct_while_surrounded"] > 0.0
    assert ta._UTILITY_KEY_WEIGHT["surrounded_aoe_inc"] > 0.0


def test_all_21_surrounded_tree_nodes_parse_bridge_and_score_nonzero() -> None:
    raw = json.loads(_P.TREE_JSON.read_text(encoding="utf-8"))
    nodes = raw["nodes"]
    surrounded_nodes = [
        (str(nid), nd)
        for nid, nd in nodes.items()
        if any("surround" in s.lower() for s in (nd.get("stats") or ()))
        or "surround" in str(nd.get("name", "")).lower()
    ]
    assert len(surrounded_nodes) == 21

    profile = _surrounded_test_profile()
    projected_seen: dict[str, float] = {}
    for nid, nd in sorted(surrounded_nodes, key=lambda pair: pair[0]):
        pn = tp.parse_single_node(nid, nd, profile)
        assert not pn.unparsed_lines, f"Node {nid} ({pn.name}) has unparsed lines: {pn.unparsed_lines}"

        out: dict[str, float] = {}
        psb.project_parsed_node_buckets(pn, out)
        for key, val in out.items():
            projected_seen[key] = projected_seen.get(key, 0.0) + val

        for bucket, bmap in psb.COMMON_BUCKET_KEY_MAPS.items():
            for ck in getattr(pn, bucket):
                if "surround" in ck:
                    assert ck in bmap, f"Node {nid} ({pn.name}) emitted unmapped surrounded key {bucket}.{ck}"
                    assert ck in out, f"Node {nid} ({pn.name}) dropped surrounded key {bucket}.{ck}"
        for dk in pn.downsides:
            if "surround" in dk:
                assert dk in psb.COMMON_DOWNSIDE_RULES, f"Node {nid} ({pn.name}) emitted unmapped downside {dk}"

        breakdown = ta.score_node_boss_clear(pn, profile)
        assert breakdown.max_abs_component > 0.0, f"Node {nid} ({pn.name}) scored 0.0"

    # ar_ev_while_surrounded is a bridge/audit key for combined armour+evasion lines;
    # tree-1.0.0.json splits nodes 29914/45585/55617 into separate armour_while_surrounded & evasion_while_surrounded.
    for key in (
        "evasion_while_surrounded",
        "armour_while_surrounded",
        "move_speed_while_surrounded",
        "deflect_rating_while_surrounded",
        "stun_and_ailment_threshold_surrounded",
        "life_regen_pct_while_surrounded",
        "surrounded_aoe_inc",
        "inc_as_while_surrounded",
        "inc_atk_while_surrounded",
        "acc_while_surrounded",
    ):
        assert key in projected_seen, f"Expected projected key {key} across the 21 Surrounded nodes"
    assert projected_seen["acc_while_surrounded"] < 0.0


def test_zh_tw_dictionary_defy_and_surrounded_entries() -> None:
    dict_path = _P.POE2DB_DIR / "zh_tw_dictionary_1.0.json"
    doc = json.loads(dict_path.read_text(encoding="utf-8"))

    assert doc["supports"]["Defy I"] == "違抗 I"
    assert doc["supports"]["Defy II"] == "違抗 II"
    assert list(doc["supports"].keys()) == sorted(doc["supports"].keys())

    assert doc["uniques"]["Constricting Command"] == "限制之令"

    mt = doc["mod_templates"]
    assert mt["#% increased attack damage while surrounded"] == "被包圍時，增加{0}%攻擊傷害"
    assert mt["require # fewer enemies to be surrounded"] == "視為被包圍的敵人需求數量減少{0}個"
    assert mt["regenerate #% of maximum life per second while surrounded"] == "被包圍時，每秒回復{0}%生命"
    assert mt["#% increased surrounded area of effect"] == "增加{0}%被包圍的範圍效果"
    assert list(mt.keys()) == sorted(mt.keys())

    export._load_zh_tw_dictionary.cache_clear()
    assert export._loc_support("Defy I", "zh_TW") == "違抗 I"
    assert export._loc_support("Defy II", "zh_TW") == "違抗 II"
    assert export._loc_unique("Constricting Command", "zh_TW") == "限制之令"
    assert export._loc_via_mod_templates("25% increased Attack Damage while Surrounded") == "被包圍時，增加25%攻擊傷害"
    assert (
        export._loc_via_mod_templates("Require 3 fewer enemies to be Surrounded") == "視為被包圍的敵人需求數量減少3個"
    )
    assert (
        export._loc_via_mod_templates("Regenerate 2.5% of maximum Life per second while Surrounded")
        == "被包圍時，每秒回復2.5%生命"
    )
    assert export._loc_via_mod_templates("50% increased Surrounded Area of Effect") == "增加50%被包圍的範圍效果"
