"""Comprehensive tests for Centralization PR B core modules:
- `sebbuild_poe2.core.gem_meta`
- `sebbuild_poe2.core.progression`
- `sebbuild_poe2.core.stage_export`
- `sebbuild_poe2.core.tree_opt_helpers`
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as m
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.core import tree_opt_helpers as topt
from sebbuild_poe2.core import validators as v
from sebbuild_poe2.core.tree_graph import TreeGraph

# ===========================================================================
# 1. core/gem_meta.py tests
# ===========================================================================


def test_gem_meta_loading_caching_and_fields():
    all_meta = gm.load_all_gem_meta()
    assert gm.load_all_gem_meta() is all_meta  # lru_cache identity
    assert len(all_meta) >= 200

    wc = gm.get_gem_meta("Worldcutter")
    assert not wc.is_support
    assert wc.metadata_id.startswith("Metadata/Items/Gem")
    assert wc.min_level == 11
    assert wc.req_at_level(11) == gm.GemLevelReq(11, 41, 41, 41, 0)
    assert wc.req_at_level(20) == gm.GemLevelReq(20, 90, 86, 86, 0)
    # Corrupted Lv21 inherits Lv20 requirements (not shifted Mana column!)
    assert wc.req_at_level(21) == gm.GemLevelReq(21, 90, 86, 86, 0)
    assert "heft" in wc.supported_by
    assert "rakiata's flow" in wc.supported_by
    assert wc.quality_effects  # parsed Additional Effects From Quality

    rak = gm.get_gem_meta("Rakiata's Flow")
    assert rak.is_support
    assert rak.is_lineage
    assert rak.support_req_dex == 5
    assert rak.support_colors == ("dex",)

    hoi = gm.get_gem_meta("Herald of Ice")
    assert hoi.reservation_spirit == 30
    assert hoi.req_at_level(4).req_dex == 13
    assert hoi.req_at_level(4).req_int == 13

    # Case-insensitive lookup works
    assert gm.get_gem_meta("worldcutter").metadata_id == wc.metadata_id


def test_max_legal_gem_lv_and_support_reqs():
    # Worldcutter min Lv11 requires char Lv41, 41 Str, 41 Dex
    assert gm.max_legal_gem_lv("Worldcutter", 41, 41, 41, 0) == 11
    assert gm.max_legal_gem_lv("Worldcutter", 90, 86, 86, 0) == 20
    assert gm.max_legal_gem_lv("Worldcutter", 95, 86, 86, 0, allow_corrupt_21=True) == 21
    assert gm.max_legal_gem_lv("Worldcutter", 95, 86, 86, 0, cap_override=15) == 15
    # Attribute bottleneck caps Sniper's Mark (single Dex) at Lv12 (82 Dex) when Dex=85
    assert gm.max_legal_gem_lv("Sniper's Mark", 90, 100, 85, 50) == 12
    # Unmet min requirement raises ValueError
    with pytest.raises(ValueError, match="No legal gem level"):
        gm.max_legal_gem_lv("Worldcutter", 30, 100, 100, 100)

    bar = [
        gm.SkillBarEntry("Worldcutter", ("Heft", "Combo Finisher II", "Rakiata's Flow"), weapon_sets=frozenset({2})),
        gm.SkillBarEntry("Herald of Blood", ("Magnified Area II", "Heft"), weapon_sets=frozenset({1, 2})),
    ]
    # Heft (+5 Str) x2 = 10 Str; Combo Finisher II (+5 Dex) + Rakiata's Flow (+5 Dex) = 10 Dex; Magnified Area II (+5 Int)
    assert gm.calc_global_support_reqs(bar) == (10, 10, 5)
    assert gm.calc_global_support_reqs(bar, weapon_set=1) == (5, 0, 5)
    assert gm.calc_global_support_reqs(bar, exclude_skills=("Worldcutter",)) == (5, 0, 5)

    # Per-skill additive: Worldcutter Lv20 (86S/86D) + Heft(+5S) + Combo Finisher II(+5D) + Rakiata(+5D) = 91S/96D
    ps_s, ps_d, ps_i = gm.calc_per_skill_support_reqs(bar, char_lv=90)
    assert ps_s == 91
    assert ps_d == 96
    assert ps_i == 5


def test_validate_skill_bar_legality_catches_all_violations():
    # Legal baseline bar passes cleanly
    legal_bar = [
        gm.SkillBarEntry(
            "Worldcutter",
            ("Rakiata's Flow", "Close Combat II", "Rigwald's Ferocity", "Combo Finisher II", "Burgeon II"),
            level=21,
            quality=20,
        ),
        gm.SkillBarEntry("Cyclone", ("Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Heft"), level=21),
        gm.SkillBarEntry("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft"), level=20),
        gm.SkillBarEntry("Berserk", (), level=20),
    ]
    assert gm.validate_skill_bar_legality(legal_bar, char_lv=98, attrs=(180, 140, 80), total_spirit=100) == []

    grim = gm.SkillBarEntry("Grim Bargain", ("Dialla's Desire",), level=21, spirit_res_mult=0.90)
    assert gm.validate_skill_bar_legality([grim], char_lv=98, attrs=(61, 86, 161), total_spirit=54) == []

    # 1. Duplicate Lineage support across two skills
    dup_lineage = [
        gm.SkillBarEntry("Worldcutter", ("Rakiata's Flow",), level=20),
        gm.SkillBarEntry("Cyclone", ("Rakiata's Flow",), level=20),
    ]
    errs_lin = gm.validate_skill_bar_legality(dup_lineage, char_lv=95, attrs=(150, 150, 150))
    assert any("Lineage support" in e and "Rakiata's Flow" in e for e in errs_lin)

    # 2. GGPK support-family mutual exclusion on same host (IncreasedAreaOfEffect: Magnified Area II + Vorana's Siege)
    fam_clash = [
        gm.SkillBarEntry("Worldcutter", ("Magnified Area II", "Vorana's Siege"), level=20),
    ]
    errs_fam = gm.validate_skill_bar_legality(fam_clash, char_lv=95, attrs=(150, 150, 150))
    assert any("conflicting support family" in e and "increasedareaofeffect" in e for e in errs_fam)

    # 3. PoE2DB incompatible support on skill (Heft on Ghost Dance; Pin on Eclipse)
    incompat = [
        gm.SkillBarEntry("Ghost Dance", ("Heft",), level=20),
        gm.SkillBarEntry("Eclipse", ("Pin",), level=20),
    ]
    errs_inc = gm.validate_skill_bar_legality(incompat, char_lv=95, attrs=(150, 150, 150))
    assert any("Ghost Dance" in e and "Heft" in e and "not compatible" in e for e in errs_inc)
    assert any("Eclipse" in e and "Pin" in e and "not compatible" in e for e in errs_inc)

    # 4. Attribute shortfall (active gem req + cumulative +5/support)
    low_attrs = gm.validate_skill_bar_legality(legal_bar, char_lv=98, attrs=(60, 60, 5), total_spirit=100)
    assert any("Worldcutter" in e and "unmet requirement" in e for e in low_attrs)
    assert any("cumulative support gem attribute requirement" in e for e in low_attrs)

    # 5. Exceeding 5 support sockets & Spirit overflow & Ascendancy Lv21/Q20 violation
    bad_misc = [
        gm.SkillBarEntry(
            "Worldcutter",
            ("Heft", "Burgeon II", "Close Combat II", "Combo Finisher II", "Momentum", "Rage III"),
            level=20,
        ),
        gm.SkillBarEntry("Herald of Blood", (), level=20),
        gm.SkillBarEntry("Herald of Ice", (), level=20),
        gm.SkillBarEntry("Unbound Avatar", (), level=21, quality=20, is_ascendancy_granted=True),
    ]
    errs_misc = gm.validate_skill_bar_legality(
        bad_misc, char_lv=98, attrs=(200, 200, 200), total_spirit=50, check_poe2db_compatibility=False
    )
    assert any("exceeding max 5" in e for e in errs_misc)
    assert any("reserved Spirit 60 exceeds available Spirit 50" in e for e in errs_misc)
    assert any("Ascendancy-granted skill" in e and "exceeds Lv20" in e for e in errs_misc)
    assert any("Ascendancy-granted skill" in e and "must be 0%" in e for e in errs_misc)


# ===========================================================================
# 2. core/progression.py tests
# ===========================================================================


def _build_chain_graph(n_nodes: int = 30) -> tuple[str, dict[str, list[str]], list[str]]:
    """Build a synthetic tree graph: root '0' -> chain '1'..'n_nodes' with side branches for deterministic testing."""
    adj: dict[str, list[str]] = {"0": ["1"]}
    adj["1"] = ["0", "2"]
    for i in range(2, n_nodes):
        adj[str(i)] = [str(i - 1), str(i + 1)]
    adj[str(n_nodes)] = [str(n_nodes - 1)]
    # Add two side branches off node '3': '101'->'102'->'103' and '201'->'202'->'203'
    adj["3"].extend(["101", "201"])
    adj["101"] = ["3", "102"]
    adj["102"] = ["101", "103"]
    adj["103"] = ["102"]
    adj["201"] = ["3", "202"]
    adj["202"] = ["201", "203"]
    adj["203"] = ["202"]
    return "0", adj, [str(i) for i in range(1, n_nodes + 1)]


def test_connectivity_path_and_exclusive_branch():
    root, adj, chain = _build_chain_graph(12)
    nodes = set(chain[:6]) | {"101", "102", "103"}
    assert prog.verify_connected(nodes, root, adj)
    assert prog.connected_component(nodes, root, adj) == nodes | {root}

    # Disconnected node fails unless allowed
    nodes_disc = nodes | {"203"}
    assert not prog.verify_connected(nodes_disc, root, adj)
    assert prog.verify_connected(nodes_disc, root, adj, disconnected_allowed={"203"})
    with pytest.raises(ValueError, match="Disconnected passive tree"):
        prog.verify_connected(nodes_disc, root, adj, strict=True)

    # path_within_allowed respects allowed set
    assert prog.path_within_allowed({"0", "1"}, "103", nodes, adj) == ["2", "3", "101", "102", "103"]
    assert prog.path_within_allowed("0", "103", nodes, adj, include_src=True) == [
        "0",
        "1",
        "2",
        "3",
        "101",
        "102",
        "103",
    ]
    assert prog.path_within_allowed({"0", "1"}, "203", nodes, adj) is None

    # exclusive_branch peels 101-102-103 when pruning leaf 103 (with 6 protected)
    br = prog.exclusive_branch(nodes, "103", root, adj, protected={"6"})
    assert br == {"101", "102", "103"}


def test_grow_campaign_progression_zero_respec_nesting():
    root, adj, chain = _build_chain_graph(20)
    anchor = set(chain) | {"101", "102", "103", "201", "202", "203"}
    budgets = {
        "Act 1": 5,
        "Act 2": 9,
        "Act 3": 13,
        "Act 4": 17,
        "Act 5": 21,
        "Act 6": 25,
    }
    stages = prog.grow_campaign_progression(
        anchor,
        budgets,
        root,
        adj,
        priority_order=["103", "203"],
        excluded_nodes_by_stage={"Act 1": {"201", "202", "203"}},
    )
    prev: set[str] = set()
    for sname, bud in budgets.items():
        cur = set(stages[sname])
        assert len(cur) == bud
        assert prog.verify_connected(cur, root, adj)
        assert prev.issubset(cur)  # strictly 0 respec Act 1 -> Act 6
        prev = cur
    # Act 1 excluded 201..203 and prioritized 103
    assert "103" not in stages["Act 1"] or len(stages["Act 1"]) == 5
    assert not (set(stages["Act 1"]) & {"201", "202", "203"})
    assert "103" in stages["Act 2"]
    assert "203" in stages["Act 3"]


def test_progression_respec_policy_0_campaign_10_early_mid_unlimited_late_chase():
    # Verify exact user-confirmed tier budgets (zero Expedition Boons)
    assert m.stage_passive_budget("Early") == 98
    assert m.stage_passive_budget("Mid") == 108
    assert m.stage_passive_budget("Late") == 118
    assert m.stage_passive_budget("Chase") == 121
    assert m.stage_passive_budget("Late", extra_asc_pts=1) == 119

    # Build 20 travel nodes '1'..'20'
    tr_ids = [str(i) for i in range(1, 21)]

    # 1. Act 1 -> Act 6: 0 respec with lookahead (Act 6 needs 25 Str even though Act 1 only needs 5 Str)
    camp_nodes = {
        "Act 1": tr_ids[:4],
        "Act 2": tr_ids[:6],
        "Act 3": tr_ids[:8],
        "Act 4": tr_ids[:10],
        "Act 5": tr_ids[:12],
        "Act 6": tr_ids[:14],
    }
    camp_reqs = {
        "Act 1": (5, 5, 5),
        "Act 2": (10, 10, 10),
        "Act 3": (15, 15, 10),
        "Act 4": (20, 15, 15),
        "Act 5": (25, 20, 15),
        "Act 6": (30, 20, 20),
    }
    res_camp = prog.plan_stage_travel_attributes(
        camp_nodes,
        camp_reqs,
        travel_node_ids=tr_ids,
        base_attrs=(10, 10, 10),
        default_attr="int",
        strict=True,
    )
    assert res_camp.errors == []
    for trans, rep in res_camp.respec_reports.items():
        assert rep.respec_points == 0, f"Expected 0 respec on {trans}, got {rep.respec_points}"

    # 2. Act 6 -> Early: EXACTLY 10 respec points PASSES (4 node removals + 6 travel flips = 10 <= 10!)
    # Act 6 has 14 travel nodes (all Str -> 70 Str from travel), Early removes 4 nodes ('11'..'14') and needs 30 Int (6 flips)
    a6_nodes = tr_ids[:14]
    early_10_nodes = tr_ids[:10]  # 4 removed nodes from Act 6!
    res_10 = prog.plan_stage_travel_attributes(
        {"Act 6": a6_nodes, "Early": early_10_nodes},
        {"Act 6": (70, 0, 0), "Early": (20, 0, 30)},
        travel_node_ids=tr_ids,
        base_attrs=(0, 0, 0),
        default_attr="str",
        strict=True,
    )
    assert res_10.errors == []
    rep_10 = res_10.respec_reports["Act 6 → Early"]
    assert rep_10.removed_count == 4
    assert rep_10.travel_flip_count == 6
    assert rep_10.respec_points == 10

    # 3. Act 6 -> Early: 11 respec points REJECTED (5 node removals + 6 travel flips = 11 > 10!)
    early_11_nodes = tr_ids[:9]  # 5 removed nodes; needs 30 Int (6 flips) -> only 5 flips permitted -> shortfall!
    res_11 = prog.plan_stage_travel_attributes(
        {"Act 6": a6_nodes, "Early": early_11_nodes},
        {"Act 6": (70, 0, 0), "Early": (15, 0, 30)},
        travel_node_ids=tr_ids,
        base_attrs=(0, 0, 0),
        default_attr="str",
    )
    assert any("shortfall" in e for e in res_11.errors)

    # Also test 11 node removals on Early -> Mid explicitly raises StageRespecError under strict=True
    early_full = tr_ids[:15]
    mid_11_removed = tr_ids[11:20]  # removes 11 nodes ('1'..'11')
    with pytest.raises(m.StageRespecError, match="exceeds limit 10"):
        prog.plan_stage_travel_attributes(
            {"Early": early_full, "Mid": mid_11_removed},
            {"Early": (10, 10, 10), "Mid": (10, 10, 10)},
            travel_node_ids=tr_ids,
            base_attrs=(10, 10, 10),
            strict=True,
        )

    # 4. Mid -> Late and Late -> Chase: UNLIMITED respec (>10 removals + flips passes!)
    res_unlim = prog.plan_stage_travel_attributes(
        {
            "Mid": tr_ids[:14],
            "Late": [str(i) for i in range(13, 27)],  # 12 node removals + complete travel re-plan
            "Chase": [str(i) for i in range(25, 39)],  # 12 node removals + complete travel re-plan
        },
        {"Mid": (60, 0, 0), "Late": (0, 60, 0), "Chase": (0, 0, 60)},
        travel_node_ids=[str(i) for i in range(1, 40)],
        base_attrs=(0, 0, 0),
        default_attr="int",
        strict=True,
    )
    assert res_unlim.errors == []
    assert res_unlim.respec_reports["Mid → Late"].removed_count == 12
    assert res_unlim.respec_reports["Late → Chase"].removed_count == 12


def test_time_lost_travel_attr_deltas_and_gear_fixpoint():
    geom = je.get_default_geometry()
    # Pick a real jewel socket with generic attribute travel nodes in Small radius
    sock_nid = None
    in_radius_attrs: list[str] = []
    for sid in sorted(geom.regular_jewel_sockets, key=int):
        attrs_here = [nid for nid in geom.nodes_in_circle(sid, "small") if geom.nodes[nid].get("isGenericAttribute")]
        if len(attrs_here) >= 4:
            sock_nid = sid
            in_radius_attrs = attrs_here[:4]
            break
    assert sock_nid is not None

    # Per PoE2 1.0 Keywords.txt:2708-2711 and PoB2 CalcSetup.lua:225-231, 394:
    # selectable Attribute travel passives (`isGenericAttribute`) are NOT Small Passive Skills,
    # so Time-Lost small-passive effect modifiers (+20% Potency or Grand -25%) must NOT scale them.
    tl_potency = je.TimeLostJewel(base_type="Emerald", socket_nid=sock_nid, radius_tier="small", small_effect_pct=20.0)
    tmap = {nid: "str" for nid in in_radius_attrs}
    assert prog.compute_time_lost_travel_ratios(in_radius_attrs + [sock_nid], [tl_potency], geom) == {}
    ds, dd, di = prog.compute_time_lost_travel_attr_deltas(in_radius_attrs + [sock_nid], tmap, [tl_potency], geom)
    assert (ds, dd, di) == (0, 0, 0)

    # Grand Time-Lost (-25% small penalty, 0% Potency) on 4 Int selectable travel nodes -> (0, 0, 0)
    tl_grand = je.TimeLostJewel(base_type="Sapphire", socket_nid=sock_nid, radius_tier="large", small_effect_pct=0.0)
    tmap_i = {nid: "int" for nid in in_radius_attrs[:4]}
    assert prog.compute_time_lost_travel_ratios(in_radius_attrs[:4] + [sock_nid], [tl_grand], geom) == {}
    ds2, dd2, di2 = prog.compute_time_lost_travel_attr_deltas(
        in_radius_attrs[:4] + [sock_nid], tmap_i, [tl_grand], geom
    )
    assert (ds2, dd2, di2) == (0, 0, 0)

    # Attribute fixpoint check catches self-equip loop in plan_stage_travel_attributes
    bad_gear = [v.GearAttributeSpec("BodyArmour1", "Self-Equip Plate", req_str=100, grant_str=60)]
    res_loop = prog.plan_stage_travel_attributes(
        {"Early": in_radius_attrs},
        {"Early": (100, 0, 0)},
        travel_node_ids=in_radius_attrs,
        base_attrs=(20, 20, 20),
        stage_gear_specs={"Early": bad_gear},
    )
    assert any("cannot self-equip" in e for e in res_loop.errors)


def test_weapon_set_leaf_selection_and_validation():
    root, adj, chain = _build_chain_graph(10)
    alloc = set(chain[:6]) | {"101", "102", "103"}
    ws2 = prog.pick_ws_leaves(alloc, 3, root, adj, protected={"6"}, preferred={"103", "102", "101"})
    assert ws2 == ["101", "102", "103"]
    shared = alloc - set(ws2)
    ws1 = ["201", "202", "203"]

    assert prog.validate_weapon_set_split(shared, ws1, ws2, root, adj, max_ws_points=6) == []

    # Catch overlapping WS1/WS2, exceeding max_ws_points, and disconnected WS1
    errs_bad = prog.validate_weapon_set_split(shared, ["201", "101", "203"], ws2, root, adj, max_ws_points=2)
    assert any("overlap" in e for e in errs_bad)
    assert any("exceeding max 2" in e for e in errs_bad)
    assert any("Weapon Set 1 passive tree" in e and "disconnected" in e for e in errs_bad)


# ===========================================================================
# 3. core/stage_export.py tests
# ===========================================================================


def test_jewel_serialization_round_trip_all_9_families():
    geom = je.get_default_geometry()
    sid = min(geom.regular_jewel_sockets, key=int)
    ks = min(geom.keystones.keys())
    nots = sorted(geom.anointable_notables.keys())[:2]
    tl_specs = je.get_time_lost_mod_specs("Emerald", desecrated_only=False)
    tl_desc_specs = je.get_time_lost_mod_specs("Emerald", desecrated_only=True)
    sp_p = next(s for s in tl_specs if s.affix_type == "prefix" and s.target == "notable")
    sp_d = next(s for s in tl_desc_specs if s.affix_type == "suffix")

    all_9: list[je.Jewel] = [
        je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid=sid,
            mods=(
                je.RareJewelMod("es_pct", 15.0, "prefix", 0.50),
                je.RareJewelMod("crit_multi", 15.0, "suffix", 0.50),
            ),
            corrupt_implicit=je.CorruptImplicit("cold_res", 8.0),
        ),
        je.TimeLostJewel(
            base_type="Emerald",
            socket_nid=sid,
            radius_tier="medium",
            small_effect_pct=20.0,
            notable_effect_pct=0.0,
            notable_grants=(
                je.TimeLostGrant(
                    stat_key=sp_p.canonical_stat_key,
                    value=sp_p.min_val,
                    affix_type="prefix",
                    target="notable",
                    name=sp_p.name,
                    mod_family=sp_p.mod_family,
                ),
            ),
            desecrated_mod=je.TimeLostGrant(
                stat_key=sp_d.canonical_stat_key,
                value=sp_d.min_val,
                affix_type="suffix",
                target=sp_d.target,
                name=sp_d.name,
                mod_family=sp_d.mod_family,
            ),
            corrupt_implicit=je.CorruptImplicit("dexterity", 5.0),
        ),
        je.AgainstTheDarknessJewel(
            socket_nid=sid,
            mods=(
                je.AgainstTheDarknessModRoll("notable_extra_cold", 3.0),
                je.AgainstTheDarknessModRoll("notable_spirit", 7.0),
            ),
            corrupt_implicit=je.CorruptImplicit("corrupted_blood_immunity", 1.0),
        ),
        je.HeartOfTheWellJewel(
            socket_nid=sid,
            prefixes=(
                je.HeartOfTheWellModRoll("extra_lightning", 13.0),
                je.HeartOfTheWellModRoll("extra_cold", 13.0),
            ),
            suffixes=(
                je.HeartOfTheWellModRoll("crit_chance", 12.0),
                je.HeartOfTheWellModRoll("crit_damage_bonus", 12.0),
            ),
        ),
        je.FromNothingJewel(keystone_name=ks, socket_nid=sid),
        je.ControlledMetamorphosisJewel(
            ring_name="large",
            socket_nid=sid,
            all_ele_res_penalty=-12.0,
            chaos_res_penalty=-5.0,
        ),
        je.PrismOfBeliefJewel(skill_name="Worldcutter", level_bonus=2, socket_nid=sid),
        je.MegalomaniacJewel(notables=(nots[0], nots[1]), socket_nid=sid),
        je.FleshCrucibleJewel(keystone_name=ks, penalty_type="less_mana", penalty_pct=14.0, socket_nid=sid),
    ]

    assert len({j.family for j in all_9}) == 9
    for jw in all_9:
        payload = json.loads(json.dumps(se.serialize_jewel(jw)))
        restored = se.deserialize_jewel(payload)
        assert restored == jw
        pob_txt = se.format_pob2_jewel(jw, geom=geom)
        assert "Implicits:" in pob_txt
        if isinstance(jw, (je.TimeLostJewel, je.AgainstTheDarknessJewel, je.FromNothingJewel)):
            assert "Radius: Small" in pob_txt


def test_stage_passives_with_jewels_disconnected_verification_and_build_schema():
    geom = je.get_default_geometry()
    tg = TreeGraph("Monk", ascendancy_id="Monk2", roots=["44683"])
    # Pick a socket & a Keystone with allocatable nodes for From Nothing
    sid = min(
        (n for n in tg.eff_nodes if tg.eff_nodes[n].get("isJewelSocket") and tg.root_dist.get(n, 999) <= 12),
        key=int,
    )
    backbone = topt.route_steiner_tree("44683", [sid], tg.adj)
    ks_name = next(
        name for name in sorted(geom.keystones) if len(geom.from_nothing_allocatable(name) - set(backbone)) >= 1
    )
    legal_disc = min(geom.from_nothing_allocatable(ks_name) - set(backbone), key=int)
    illegal_disc = next(
        nid
        for nid in sorted(tg.eff_nodes, key=int)
        if nid not in set(backbone)
        and nid not in geom.from_nothing_allocatable(ks_name)
        and tg.root_dist.get(nid, 999) >= 15
    )

    fn_jw = je.FromNothingJewel(keystone_name=ks_name, socket_nid=sid)
    travel_map = {n: "int" for n in backbone if geom.nodes[n].get("isGenericAttribute")}

    # EN passives with legal disconnected node
    passives_en = se.build_stage_passives_with_jewels(
        backbone,
        ["9994"],
        travel_map,
        [fn_jw],
        disconnected_nodes=[legal_disc],
        geom=geom,
    )
    assert any(p.get("unique_name") == "From Nothing" for p in passives_en)
    assert any("Allocated via From Nothing" in str(p.get("additional_text", "")) for p in passives_en)

    # zh-TW passives with translator callback & zh-TW travel labels
    passives_zh = se.build_stage_passives_with_jewels(
        backbone,
        ["9994"],
        travel_map,
        [fn_jw],
        disconnected_nodes=[legal_disc],
        travel_labels=se.DEFAULT_TRAVEL_LABELS_ZH_TW,
        translator=lambda s: f"[ZH]{s}",
        geom=geom,
    )
    if travel_map:
        assert any(p.get("additional_text") == "選擇智慧（+5 智慧）" for p in passives_zh)
    assert any("[ZH]" in str(p.get("additional_text", "")) for p in passives_zh)

    # Illegal disconnected node raises ValueError
    with pytest.raises(ValueError, match="Illegal disconnected passive"):
        se.build_stage_passives_with_jewels(
            backbone,
            ["9994"],
            travel_map,
            [fn_jw],
            disconnected_nodes=[illegal_disc],
            geom=geom,
        )

    # Assemble & schema-validate .build doc
    inv_slots = se.build_inventory_slots(
        [("Helm1", "<green>{HELM:} High ES Tiara"), ("Ring1", "Resist Ring", 0, 0, None)]
    )
    skills = [
        {
            "id": gm.get_gem_meta("Shadow Assault").metadata_id,
            "level_interval": [1, 100],
            "additional_text": "<orange>{MAIN:} Shadow Assault",
            "support_skills": [{"id": gm.get_gem_meta("Close Combat II").metadata_id, "level_interval": [1, 100]}],
        }
    ]
    doc = se.assemble_build_stage_doc(
        name="Test Invoker Stage",
        author="UnitTest",
        link="https://poe.ninja/poe2/pob/test",
        description="<green>{OVERVIEW:} Clean test stage.",
        ascendancy="Monk2",
        passives=passives_en,
        skills=skills,
        inventory_slots=inv_slots,
    )
    assert doc["name"] == "Test Invoker Stage"

    # Unbalanced braces rejected
    with pytest.raises(ValueError, match="Unbalanced"):
        se.assemble_build_stage_doc(
            name="Bad Braces",
            ascendancy="Monk2",
            passives=passives_en,
            skills=skills,
            inventory_slots=inv_slots,
            description="<green>{UNCLOSED",
        )

    # Schema-invalid doc rejected (invalid gem metadata ID pattern)
    with pytest.raises(ValueError, match="schema validation failed"):
        se.assemble_build_stage_doc(
            name="Bad Schema",
            ascendancy="Monk2",
            passives=passives_en,
            skills=[{"id": "NOT_A_VALID_METADATA_ID"}],
            inventory_slots=inv_slots,
        )


def test_pob2_xml_weapon_sets_self_validation_and_sync(tmp_path: Path):
    geom = je.get_default_geometry()
    tg = TreeGraph("Duelist", ascendancy_id="Duelist1", roots=["50986"])
    sid = min(
        (n for n in tg.eff_nodes if tg.eff_nodes[n].get("isJewelSocket") and tg.root_dist.get(n, 999) <= 12),
        key=int,
    )
    nodes = topt.route_steiner_tree("50986", [sid], tg.adj)
    tmap = {n: "str" for n in nodes if geom.nodes[n].get("isGenericAttribute")}
    prism = je.PrismOfBeliefJewel(skill_name="Worldcutter", level_bonus=2, socket_nid=sid)

    stage_spec = se.PobStageSpec(
        title="Late Endgame (Lv95)",
        char_level=95,
        class_id=3,
        ascend_class_id=1,
        nodes=nodes,
        travel_map=tmap,
        skills=[
            se.PobSkillSpec("Rending Dash", level=20, supports=("Momentum",), weapon_sets=frozenset({1})),
            se.PobSkillSpec("Worldcutter", level=20, supports=("Heft", "Burgeon II"), weapon_sets=frozenset({2})),
            se.PobSkillSpec(
                "Herald of Blood", level=20, supports=("Magnified Area II",), weapon_sets=frozenset({1, 2})
            ),
        ],
        jewels=[prism],
        use_second_weapon_set=True,
    )

    xml_text = se.build_pob2_xml_with_weapon_sets(
        [stage_spec],
        class_name="Duelist",
        ascend_class_name="Master at Arms",
        player_stats={"TotalDPS": 5_000_000, "Life": 4200},
        notes="Unit test PoB2 XML",
        geom=geom,
        validate=True,
    )

    # Verify strict lowercase set1/set2 attributes directly in XML
    root = ET.fromstring(xml_text)
    skills_found = {
        sk.find("Gem").attrib["nameSpec"]: (sk.attrib["set1"], sk.attrib["set2"])  # type: ignore[union-attr]
        for sk in root.findall("./Skills/SkillSet/Skill")
    }
    assert skills_found["Rending Dash"] == ("true", "false")
    assert skills_found["Worldcutter"] == ("false", "true")
    assert skills_found["Herald of Blood"] == ("true", "true")

    # Explicit validation through core.validators.validate_pob_xml_export
    code = se.encode_pob_code(xml_text)
    assert se.decode_pob_code(code) == xml_text
    assert (
        v.validate_pob_xml_export(
            xml_text,
            pob2_code_path_or_text=code,
            declared_skill_bindings={"1": {"Rending Dash": {1}, "Worldcutter": {2}, "Herald of Blood": {1, 2}}},
        )
        == []
    )

    # sync_pob_links_and_manifest offline (--no-upload) vs live upload
    pob_dir = tmp_path / "pob2"
    r_off1 = se.sync_pob_links_and_manifest(
        xml_text, pob_dir=pob_dir, stem="maa_test", link_key="maa_late", upload=False
    )
    assert not r_off1.uploaded
    assert r_off1.pob_url == "https://poe.ninja/poe2/pob/local-dry-run"
    assert r_off1.xml_path.read_text(encoding="utf-8") == xml_text

    r_live = se.sync_pob_links_and_manifest(
        xml_text,
        pob_dir=pob_dir,
        stem="maa_test",
        link_key="maa_late",
        alias_keys=("maa",),
        upload=True,
        upload_fn=lambda _c: "https://poe.ninja/poe2/pob/mock123",
    )
    assert r_live.uploaded
    assert r_live.pob_url == "https://poe.ninja/poe2/pob/mock123"
    saved_links = json.loads((pob_dir / "pob_links.json").read_text(encoding="utf-8"))
    assert saved_links == {
        "maa": "https://poe.ninja/poe2/pob/mock123",
        "maa_late": "https://poe.ninja/poe2/pob/mock123",
    }

    # Subsequent offline run deterministically reuses persisted URL
    r_off2 = se.sync_pob_links_and_manifest(
        xml_text, pob_dir=pob_dir, stem="maa_test", link_key="maa_late", upload=False
    )
    assert not r_off2.uploaded
    assert r_off2.pob_url == "https://poe.ninja/poe2/pob/mock123"


# ===========================================================================
# 4. core/tree_opt_helpers.py tests
# ===========================================================================


def test_steiner_prune_local_search_and_trim_disconnected():
    root, adj, _chain = _build_chain_graph(12)
    # 1. Steiner tree routes targets deterministically
    st = topt.route_steiner_tree(root, ["103", "203"], adj)
    assert set(st) == {"1", "2", "3", "101", "102", "103", "201", "202", "203"}
    assert prog.verify_connected(st, root, adj)

    # 2. prune_tree_to_budget drops lowest-value leaves while keeping protected & disconnected nodes
    weights = {n: 1.0 for n in adj}
    weights.update({"101": 5.0, "102": 5.0, "103": 50.0, "201": 0.1, "202": 0.1, "203": 0.1, "12": 100.0})
    pruned = topt.prune_tree_to_budget(
        set(st) | {"12"},
        budget=7,
        start_nid=root,
        adj=adj,
        eval_fn=lambda ns: sum(weights.get(x, 0.0) for x in ns),
        protected={"103"},
        disconnected_allowed={"12"},
    )
    assert len(pruned) == 7
    assert "103" in pruned
    assert "12" in pruned
    assert "203" not in pruned
    assert prog.verify_connected(pruned, root, adj, disconnected_allowed={"12"})

    # 3. local_branch_swap_search swaps weak branch (201..203) for strong branch (101..103)
    start_weak = ["1", "2", "3", "201", "202", "203"]
    ls_res = topt.local_branch_swap_search(
        start_weak,
        budget=6,
        candidate_pool=["103", "203", "6"],
        start_nid=root,
        adj=adj,
        eval_fn=lambda ns: sum(weights.get(x, 0.0) for x in ns),
    )
    assert "103" in ls_res.alloc_nodes
    assert "203" not in ls_res.alloc_nodes
    assert ls_res.score > sum(weights[x] for x in start_weak)
    assert prog.verify_connected(ls_res.alloc_nodes, root, adj)

    # 4. trim_leaves_for_disconnected avoids dead-end travel leaf and keeps connectivity
    # Tree: 0-1-2-3-(4, 101-102). Suppose '101' is an avoid_dead_end travel node; trimming 1 leaf should drop '4', NOT '102'!
    base = ["1", "2", "3", "4", "101", "102"]
    trimmed = topt.trim_leaves_for_disconnected(
        base,
        add_disconnected=["12"],
        start_nid=root,
        adj=adj,
        score_fn=lambda u: 0.1 if u == "102" else 1.0,
        avoid_dead_end_nodes={"101"},
    )
    assert trimmed == ["1", "2", "3", "101", "102"]
    assert prog.verify_connected(trimmed, root, adj)


def test_generate_jewel_candidates_and_optimize_loadout_roll_policy():
    geom = je.get_default_geometry()
    sockets = sorted(geom.regular_jewel_sockets, key=int)[:2]
    profile = topt.JewelProfileSpec(
        rare_base_types=("Sapphire",),
        rare_prefix_keys=("es_pct", "inc_ele"),
        rare_suffix_keys=("crit_multi", "mana_regen_pct"),
        prism_skills=("Worldcutter",),
        time_lost_bases=("Emerald",),
        time_lost_radius_tiers=("small",),
        hotw_prefix_pairs=(("extra_lightning", "extra_chaos"),),
        hotw_suffix_pairs=(("crit_chance", "crit_damage_bonus"),),
    )

    # Early / Mid / Late: Prism <= +2, Time-Lost <= 20%, HotW <= 13%/11%/10%, StandardRare <= 3 mods
    for tier in ("early", "mid", "late"):
        cands_map = topt.generate_jewel_candidates(tier, sockets, profile, enforce_roll_policy=True, geom=geom)
        all_cands = [jw for lst in cands_map.values() for jw in lst]
        assert all_cands
        for jw in all_cands:
            assert rp.validate_jewel_roll_realism(jw, tier) == []
            if isinstance(jw, je.PrismOfBeliefJewel):
                assert jw.level_bonus <= 2
            elif isinstance(jw, je.TimeLostJewel):
                assert jw.small_effect_pct <= 20.0
                assert jw.notable_effect_pct <= 20.0
            elif isinstance(jw, je.HeartOfTheWellJewel):
                for r in jw.prefixes:
                    if r.mod_key == "extra_lightning":
                        assert r.value <= 13.0
                    elif r.mod_key == "extra_chaos":
                        assert r.value <= (10.0 if tier in ("early", "mid") else 11.0)
            elif isinstance(jw, je.StandardRareJewel):
                assert len(jw.mods) <= 3

    # Chase: Prism +3 IS allowed, Time-Lost <= 22%
    chase_cands = topt.generate_jewel_candidates("chase", sockets, profile, enforce_roll_policy=True, geom=geom)
    chase_all = [jw for lst in chase_cands.values() for jw in lst]
    assert any(isinstance(jw, je.PrismOfBeliefJewel) and jw.level_bonus == 3 for jw in chase_all)
    for jw in chase_all:
        assert rp.validate_jewel_roll_realism(jw, "chase") == []
        if isinstance(jw, je.TimeLostJewel):
            assert jw.small_effect_pct <= 22.0

    # optimize_jewel_loadout enforces Limit: 1 unique exclusivity across the 2 sockets
    def _score(combo: tuple[je.Jewel, ...]) -> float:
        s = 0.0
        for jw in combo:
            if isinstance(jw, je.PrismOfBeliefJewel):
                s += 100.0 * jw.level_bonus
            elif isinstance(jw, je.HeartOfTheWellJewel):
                s += 200.0
            elif isinstance(jw, je.TimeLostJewel):
                s += 150.0
            else:
                s += 50.0
        return s

    opt_res = topt.optimize_jewel_loadout(
        chase_cands,
        "chase",
        allocated_nodes=sockets,
        eval_fn=_score,
        geom=geom,
        profile_specs=profile,
        enforce_roll_policy=True,
    )
    assert len(opt_res.jewels) == 2
    # Must NOT equip two Prism of Belief or two Heart of the Well (Limit: 1!)
    unique_fams = [jw.family for jw in opt_res.jewels if jw.unique_limit == 1]
    assert len(unique_fams) == len(set(unique_fams))
    assert any(isinstance(jw, je.PrismOfBeliefJewel) and jw.level_bonus == 3 for jw in opt_res.jewels)
    assert any(isinstance(jw, je.HeartOfTheWellJewel) for jw in opt_res.jewels)


# ===========================================================================
# 5. Adversarial regression tests for PR #17 dual-review fixes (Items 1-18)
# ===========================================================================


def test_review_a1_a2_a3_gem_meta_min_level_variable_width_and_wrapped_quality():
    # A.1: Explicit gem level below min_level rejected (Worldcutter min Lv11, req char Lv41)
    wc = gm.get_gem_meta("Worldcutter")
    with pytest.raises(ValueError, match="below minimum gem level"):
        wc.req_at_level(1)
    errs_lv1 = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Worldcutter", (), level=1)], char_lv=1, attrs=(10, 10, 10)
    )
    assert any("below minimum gem level Lv11" in e for e in errs_lv1)
    assert any("requires character Lv41" in e for e in errs_lv1)

    # A.2: Variable-width level table (Bloodied Blade drops a column at Lv8) parses ALL levels 1..20
    bb = gm.get_gem_meta("Bloodied Blade")
    assert set(bb.level_table.keys()) == set(range(1, 21))
    assert bb.level_table[8] == gm.GemLevelReq(8, 26, 28, 28, 0)
    assert bb.level_table[20] == gm.GemLevelReq(20, 90, 86, 86, 0)
    all_meta = gm.load_all_gem_meta()
    assert [x.name for x in all_meta.values() if not x.is_support and x.level_table and max(x.level_table) < 20] == []

    # A.3: Wrapped multi-line quality effects rejoin cleanly without bare range fragments
    hoi = gm.get_gem_meta("Herald of Ice")
    assert hoi.quality_effects == (
        "Explosion radius is (0 — 0.4) metres",
        "Buff grants (0 — 20)% increased Cold damage",
    )
    bon = gm.get_gem_meta("Blade of Night")
    assert bon.quality_effects == ("Gains (0 — 20)% of damage as Chaos damage",)
    for gem in all_meta.values():
        for q_line in gem.quality_effects:
            assert q_line not in ("—", "(0", "+(0", "(-")


def test_review_b4_b5_b6_b7_b8_progression_adversarial():
    # B.4: Disconnected passive removal counts toward respec & flip budget
    tr_ids = [str(i) for i in range(1, 20)]
    res_disc_a12 = prog.plan_stage_travel_attributes(
        {"Act 1": tr_ids[:4], "Act 2": tr_ids[:5]},
        {"Act 1": (5, 5, 5), "Act 2": (5, 5, 5)},
        travel_node_ids=tr_ids,
        base_attrs=(10, 10, 10),
        stage_disconnected_nodes={"Act 1": ["999"], "Act 2": []},
    )
    assert res_disc_a12.respec_reports["Act 1 → Act 2"].removed_count == 1
    assert any("exceeds limit 0" in e for e in res_disc_a12.errors)
    with pytest.raises(m.StageRespecError, match="exceeds limit 0"):
        prog.plan_stage_travel_attributes(
            {"Act 1": tr_ids[:4], "Act 2": tr_ids[:5]},
            {"Act 1": (5, 5, 5), "Act 2": (5, 5, 5)},
            travel_node_ids=tr_ids,
            base_attrs=(10, 10, 10),
            stage_disconnected_nodes={"Act 1": ["999"], "Act 2": []},
            strict=True,
        )

    # B.5: Independent WS1 & WS2 validation catches WS2-only self-equip & WS2-only gem shortfall (no cross-set grant leak)
    ws2_self_loop = [
        v.GearAttributeSpec("Weapon2", "WS2 Greatsword", req_str=100, grant_str=100, weapon_sets=frozenset({2})),
    ]
    res_ws2 = prog.plan_stage_travel_attributes(
        {"Early": tr_ids[:4]},
        {"Early": (0, 0, 0)},
        travel_node_ids=tr_ids,
        base_attrs=(0, 0, 0),
        stage_gear_specs={"Early": ws2_self_loop},
        stage_active_gems={
            "Early": [v.ActiveGemRequirement("Worldcutter", level=20, req_dex=120, weapon_sets=frozenset({2}))]
        },
    )
    assert any("Weapon Set 2" in e and "cannot self-equip" in e for e in res_ws2.errors)
    assert any("Weapon Set 2" in e and "Worldcutter" in e for e in res_ws2.errors)

    # B.5b: With gear_grants_included_in_fixed=True and WS1-only +100 Str gear, WS2 must NOT inherit WS1 Str!
    ws1_ws2_gear = [
        v.GearAttributeSpec("Weapon1", "WS1 Sword", req_str=0, grant_str=100, weapon_sets=frozenset({1})),
        v.GearAttributeSpec("Weapon2", "WS2 Greatsword", req_str=100, grant_str=0, weapon_sets=frozenset({2})),
    ]
    res_ws2_fixed = prog.plan_stage_travel_attributes(
        {"Early": tr_ids[:4]},
        {"Early": (0, 0, 0)},
        travel_node_ids=tr_ids,
        base_attrs=(0, 0, 0),
        stage_fixed_attrs={"Early": (100, 0, 0)},
        stage_gear_specs={"Early": ws1_ws2_gear},
        gear_grants_included_in_fixed=True,
        stage_active_gems={
            "Early": [v.ActiveGemRequirement("Worldcutter", level=20, req_str=100, weapon_sets=frozenset({2}))]
        },
    )
    assert any("Weapon Set 2" in e and "WS2 Greatsword" in e for e in res_ws2_fixed.errors)
    assert any("Weapon Set 2" in e and "Worldcutter" in e for e in res_ws2_fixed.errors)

    # B.6: validate_stage_progression ALWAYS runs even without tree_graph:
    #   - rejects 99 Early passives (budget 98, zero Expedition Boons)
    #   - rejects Act 1 -> Act 2 removal even if respec_limits passes None to try to loosen it
    #   - rejects unknown stage transition
    over_99 = [str(i) for i in range(1, 100)]
    res_over = prog.plan_stage_travel_attributes(
        {"Early": over_99},
        {"Early": (0, 0, 0)},
        travel_node_ids=[],
        base_attrs=(10, 10, 10),
    )
    assert any("exceeds budget 98" in e for e in res_over.errors)

    res_loosen = prog.plan_stage_travel_attributes(
        {"Act 1": tr_ids[:4], "Act 2": tr_ids[:3]},
        {"Act 1": (0, 0, 0), "Act 2": (0, 0, 0)},
        travel_node_ids=tr_ids,
        base_attrs=(10, 10, 10),
        respec_limits={"Act 1 -> Act 2": None},
    )
    assert any("exceeds limit 0" in e for e in res_loosen.errors)

    res_unk = prog.plan_stage_travel_attributes(
        {"FooStage": tr_ids[:2], "BarStage": tr_ids[:2]},
        {"FooStage": (0, 0, 0), "BarStage": (0, 0, 0)},
        travel_node_ids=tr_ids,
        base_attrs=(10, 10, 10),
    )
    assert any("unknown stage transition" in e for e in res_unk.errors)

    # grow_campaign_progression rejects duplicate stage names
    root, adj, chain = _build_chain_graph(12)
    with pytest.raises(ValueError, match="Duplicate stage name"):
        prog.grow_campaign_progression(chain[:10], [("Act 1", 3), ("Act 1", 5)], root, adj)

    # B.7: Unallocated / duplicate / non-regular jewel socket rejected for Time-Lost deltas
    geom = je.get_default_geometry()
    sid = min(geom.regular_jewel_sockets, key=int)
    attr_near = next(nid for nid in geom.nodes_in_circle(sid, "small") if geom.nodes[nid].get("isGenericAttribute"))
    tl_unalloc = je.TimeLostJewel(base_type="Emerald", socket_nid=sid, radius_tier="small", small_effect_pct=20.0)
    with pytest.raises(ValueError, match="not allocated"):
        prog.compute_time_lost_travel_ratios([attr_near], [tl_unalloc], geom=geom)
    # Duplicate socket rejected
    with pytest.raises(ValueError, match="duplicate occupancy"):
        prog.compute_time_lost_travel_ratios([sid, attr_near], [tl_unalloc, tl_unalloc], geom=geom)
    # In plan_stage_travel_attributes, unallocated socket fails strict validation AND grants 0 delta
    res_unalloc_tl = prog.plan_stage_travel_attributes(
        {"Early": [attr_near]},
        {"Early": (5, 0, 0)},
        travel_node_ids=[attr_near],
        base_attrs=(0, 0, 0),
        stage_jewels={"Early": [tl_unalloc]},
        geom=geom,
    )
    assert any("not allocated" in e for e in res_unalloc_tl.errors)
    assert res_unalloc_tl.attrs_by_stage["Early"][0] == 5  # NOT 6!

    # B.8: exclusive_branch ONLY strips removed target's stem (never unrelated leaves) & refuses to drop protected descendants
    nodes_two_wings = set(chain[:6]) | {"101", "102", "103", "201", "202", "203"}
    # No protected nodes on other leaves ('6', '203') — pruning '103' MUST still leave '6' and '201..203' untouched!
    assert prog.exclusive_branch(nodes_two_wings, "103", root, adj) == {"101", "102", "103"}
    # Removing ancestor '101' when descendant '103' is protected MUST return empty set (refuse to prune!)
    assert prog.exclusive_branch(nodes_two_wings, "101", root, adj, protected={"103"}) == set()


def test_review_c9_c10_c11_c12_c13_stage_export_adversarial(tmp_path: Path):
    geom = je.get_default_geometry()
    tg = TreeGraph("Duelist", ascendancy_id="Duelist1", roots=["50986"])
    sid = min(
        (n for n in tg.eff_nodes if tg.eff_nodes[n].get("isJewelSocket") and tg.root_dist.get(n, 999) <= 12),
        key=int,
    )
    backbone = topt.route_steiner_tree("50986", [sid], tg.adj)
    ks_name = next(
        name for name in sorted(geom.keystones) if len(geom.from_nothing_allocatable(name) - set(backbone)) >= 1
    )
    legal_disc = min(geom.from_nothing_allocatable(ks_name) - set(backbone), key=int)

    # C.9: RareJewelPoolSpec.template used cleanly (no AttributeError) & verbatim PoE2DB text prioritized
    ruby_rare = je.StandardRareJewel(
        base_type="Ruby",
        socket_nid=sid,
        mods=(
            je.RareJewelMod("inc_phys", 10.0, "prefix", 0.5),
            je.RareJewelMod("max_rage", 2.0, "prefix", 0.5),
        ),
    )
    pob_rare = se.format_pob2_jewel(ruby_rare, geom=geom)
    assert "10% increased Global Physical Damage" in pob_rare
    assert "+2 to Maximum Rage" in pob_rare

    # C.10: Duplicate sockets & Limit: 1 violations rejected BEFORE building socket map
    fn_jw = je.FromNothingJewel(keystone_name=ks_name, socket_nid=sid)
    prism_dup_sock = je.PrismOfBeliefJewel(skill_name="Worldcutter", level_bonus=2, socket_nid=sid)
    with pytest.raises(ValueError, match="Duplicate jewel socket"):
        se.build_stage_passives_with_jewels(
            backbone, [], {}, [fn_jw, prism_dup_sock], disconnected_nodes=[legal_disc], geom=geom
        )

    # Disconnected node overlapping reg_nodes rejected
    with pytest.raises(ValueError, match="Illegal disconnected passive"):
        se.build_stage_passives_with_jewels(
            backbone + [legal_disc], [], {}, [fn_jw], disconnected_nodes=[legal_disc], geom=geom
        )

    # From Nothing socket allocated on WS2 IS recognized for disconnected-node validation
    shared_no_sid = [n for n in backbone if n != sid]
    p_ws2_fn = se.build_stage_passives_with_jewels(
        shared_no_sid, [], {}, [fn_jw], disconnected_nodes=[legal_disc], ws2_nodes=[sid], geom=geom
    )
    assert any(p.get("unique_name") == "From Nothing" and p.get("weapon_set") == 2 for p in p_ws2_fn)

    # C.13: zh-TW dmg label, invalid travel code rejection, unknown node rejection, int asc_notes keys, support braces
    assert "dmg" in se.DEFAULT_TRAVEL_LABELS_ZH_TW
    attr_nid = next(n for n in backbone if geom.nodes[n].get("isGenericAttribute"))
    with pytest.raises(ValueError, match="Invalid travel attribute code"):
        se.build_stage_passives_with_jewels(backbone, [], {attr_nid: "bogus"}, geom=geom)
    with pytest.raises(ValueError, match="Unknown passive node ID"):
        se.build_stage_passives_with_jewels(backbone + ["999999999"], [], {}, geom=geom)
    p_asc = se.build_stage_passives_with_jewels(backbone, [62386], {}, asc_notes={62386: "Start note"}, geom=geom)
    assert any(p.get("additional_text") == "Start note" for p in p_asc)

    # Unbalanced braces inside support_skills[*].additional_text caught
    with pytest.raises(ValueError, match="support_skills"):
        se.assemble_build_stage_doc(
            name="Bad Support Brace",
            ascendancy="Duelist1",
            passives=p_asc,
            skills=[
                {
                    "id": gm.get_gem_meta("Worldcutter").metadata_id,
                    "support_skills": [
                        {"id": gm.get_gem_meta("Heft").metadata_id, "additional_text": "<orange>{UNCLOSED"}
                    ],
                }
            ],
            inventory_slots=[],
        )

    # C.11 & C.13: Repeated skill names across weapon sets validated per-occurrence + point_budget enforced
    rep_stage = se.PobStageSpec(
        title="Repeated Skills Stage",
        char_level=95,
        class_id=3,
        ascend_class_id=1,
        nodes=backbone,
        travel_map={attr_nid: "STR"},  # uppercase normalized case-insensitively
        skills=[
            se.PobSkillSpec("Worldcutter", level=20, supports=("Heft",), weapon_sets=frozenset({1}), label="WC Set I"),
            se.PobSkillSpec(
                "Worldcutter", level=20, supports=("Burgeon II",), weapon_sets=frozenset({2}), label="WC Set II"
            ),
        ],
        point_budget=len(backbone),
    )
    xml_rep = se.build_pob2_xml_with_weapon_sets(
        [rep_stage], class_name="Duelist", ascend_class_name="Master at Arms", geom=geom, validate=True
    )
    parsed_sks = ET.fromstring(xml_rep).findall("./Skills/SkillSet/Skill")
    assert [(e.attrib["set1"], e.attrib["set2"]) for e in parsed_sks] == [("true", "false"), ("false", "true")]

    # point_budget overflow rejected
    over_budget_stage = se.PobStageSpec(
        title="Over Budget",
        char_level=95,
        class_id=3,
        ascend_class_id=1,
        nodes=backbone,
        skills=[],
        point_budget=1,
    )
    with pytest.raises(ValueError, match="exceeding point_budget"):
        se.build_pob2_xml_with_weapon_sets(
            [over_budget_stage], class_name="Duelist", ascend_class_name="Master at Arms", geom=geom
        )

    # C.12 & C.13: sync_pob_links_and_manifest validates IN MEMORY before touching disk & preserves key order
    pob_dir = tmp_path / "pob2_atomic"
    pob_dir.mkdir()
    existing_xml = pob_dir / "keep.xml"
    existing_xml.write_text("SENTINEL_EXISTING_XML", encoding="utf-8")
    with pytest.raises(ValueError, match="PoB2 export verification failed"):
        se.sync_pob_links_and_manifest("<NotValidXml", pob_dir=pob_dir, stem="keep", link_key="k", upload=False)
    assert existing_xml.read_text(encoding="utf-8") == "SENTINEL_EXISTING_XML"

    links_fp = pob_dir / "pob_links.json"
    links_fp.write_text(json.dumps({"z_first": "https://a", "a_second": "https://b"}, indent=2) + "\n")
    se.sync_pob_links_and_manifest(
        xml_rep,
        pob_dir=pob_dir,
        stem="keep",
        link_key="m_third",
        upload=True,
        upload_fn=lambda _c: "https://c",
    )
    assert list(json.loads(links_fp.read_text()).keys()) == ["z_first", "a_second", "m_third"]


def test_review_d14_d15_d16_d17_d18_tree_opt_helpers_adversarial():
    root, adj, _chain = _build_chain_graph(12)

    # D.14: route_steiner_tree rejects unknown, unreachable (max_hops), or over-budget mandatory targets
    with pytest.raises(ValueError, match="Unknown mandatory"):
        topt.route_steiner_tree(root, ["999999"], adj)
    with pytest.raises(ValueError, match="Unable to route mandatory"):
        topt.route_steiner_tree(root, ["10"], adj, max_hops=3)
    with pytest.raises(ValueError, match="Unable to route mandatory"):
        topt.route_steiner_tree(root, ["103", "203"], adj, point_budget=5)
    # Optional targets ARE skipped gracefully when over budget
    st_opt = topt.route_steiner_tree(root, ["3"], adj, opt_targets=["12"], point_budget=4)
    assert set(st_opt) == {"1", "2", "3"}

    # D.15: prune_tree_to_budget works cleanly on a pure cycle (0 degree-1 leaves!)
    cyc_adj = {"0": ["1", "3"], "1": ["0", "2"], "2": ["1", "3"], "3": ["2", "0"]}
    pruned_cyc = topt.prune_tree_to_budget(
        {"1", "2", "3"},
        budget=2,
        start_nid="0",
        adj=cyc_adj,
        eval_fn=lambda ns: sum({"1": 10.0, "2": 1.0, "3": 10.0}[x] for x in ns),
    )
    assert pruned_cyc == ["1", "3"]
    assert prog.verify_connected(pruned_cyc, "0", cyc_adj)

    # D.16: local_branch_swap_search keeps protected descendants intact & does NOT double-count disconnected nodes
    # Linear chain 0-1-2-3-4 where '3' is already allocated as disconnected; budget=4 should be able to reach '4' via '2','3'!
    lin_adj = {"0": ["1"], "1": ["0", "2"], "2": ["1", "3"], "3": ["2", "4"], "4": ["3"]}
    ls_disc = topt.local_branch_swap_search(
        {"1", "3"},
        budget=4,
        candidate_pool=["4"],
        start_nid="0",
        adj=lin_adj,
        eval_fn=lambda ns: sum({"1": 1.0, "2": 1.0, "3": 10.0, "4": 100.0}[x] for x in ns),
        disconnected_allowed={"3"},
    )
    assert set(ls_disc.alloc_nodes) == {"1", "2", "3", "4"}
    # Protected descendant '103' cannot be dropped when swapping ancestor '101'
    ls_prot = topt.local_branch_swap_search(
        {"1", "2", "3", "101", "102", "103"},
        budget=6,
        candidate_pool=["101", "203"],
        start_nid=root,
        adj=adj,
        eval_fn=lambda ns: sum({"203": 500.0, "202": 1.0, "201": 1.0}.get(x, 1.0) for x in ns),
        protected={"103"},
    )
    assert "103" in ls_prot.alloc_nodes

    # D.17: trim_leaves_for_disconnected guards bare str, protects base & disc overlap, enforces dead-end at every step
    with pytest.raises(TypeError, match="bare str"):
        topt.trim_leaves_for_disconnected(["1", "2", "3"], "103", root, adj, lambda _u: 1.0)
    # Overlap: '103' is in BOTH base and add_disconnected -> must NOT trim '103' away when trimming 1 for '203'!
    trimmed_ov = topt.trim_leaves_for_disconnected(
        ["1", "2", "3", "4", "101", "102", "103"],
        add_disconnected=["103", "203"],
        start_nid=root,
        adj=adj,
        score_fn=lambda u: 0.01 if u == "103" else 5.0,
        protect_sockets_and_keystones=False,
    )
    assert trimmed_ov is not None
    assert "103" in trimmed_ov
    assert len(set(trimmed_ov) | {"103", "203"}) == 7  # exact original budget preserved!

    # Multi-step dead-end enforcement: n_trim=2 on 0-1-2-3-(4-5, 101-102) with '101' in avoid_dead_end_nodes and protected
    # Even on step 1 (rem=2), '102' must NOT be peeled since '101' is protected & avoid_dead!
    trimmed_2 = topt.trim_leaves_for_disconnected(
        ["1", "2", "3", "4", "5", "101", "102"],
        add_disconnected=2,
        start_nid=root,
        adj=adj,
        score_fn=lambda u: 0.01 if u == "102" else 2.0,
        protected={"101"},
        avoid_dead_end_nodes={"101"},
        protect_sockets_and_keystones=False,
    )
    assert trimmed_2 == ["1", "2", "3", "101", "102"]

    # D.18: fractional realistic_roll_value + optimize_jewel_loadout edge cases
    assert topt.realistic_roll_value(1.0, 1.5, "late") == pytest.approx(1.3)
    assert topt.realistic_roll_value(1.0, 1.5, "chase") == pytest.approx(1.4)

    geom = je.get_default_geometry()
    sid = min(geom.regular_jewel_sockets, key=int)
    far_notable = min(geom.anointable_notables.keys(), key=int)
    far_notable_name = str(geom.anointable_notables[far_notable]["name"])

    # Empty candidates MUST NOT bypass disconnected_nodes legality!
    with pytest.raises(ValueError, match="No legal jewel loadout"):
        topt.optimize_jewel_loadout(
            {}, "chase", allocated_nodes=[sid], eval_fn=lambda _c: 1.0, geom=geom, disconnected_nodes=[far_notable]
        )

    # Empty socket candidate list raises clearly unless allow_empty_sockets=True
    with pytest.raises(ValueError, match="empty jewel candidate list"):
        topt.optimize_jewel_loadout({sid: []}, "chase", allocated_nodes=[sid], eval_fn=lambda _c: 1.0, geom=geom)
    res_allow_empty = topt.optimize_jewel_loadout(
        {sid: []}, "chase", allocated_nodes=[sid], eval_fn=lambda _c: 42.0, geom=geom, allow_empty_sockets=True
    )
    assert res_allow_empty.jewels == () and res_allow_empty.score == 42.0

    # Integer socket keys + top_k_per_socket without proxy_score_fn
    c1 = je.PrismOfBeliefJewel("Worldcutter", 1, sid)
    c2 = je.PrismOfBeliefJewel("Worldcutter", 2, sid)
    res_topk = topt.optimize_jewel_loadout(
        {int(sid): [c1, c2]},
        "chase",
        allocated_nodes=[sid],
        eval_fn=lambda combo: float(combo[0].level_bonus),  # type: ignore[union-attr]
        geom=geom,
        top_k_per_socket=1,
    )
    assert res_topk.evaluated_count == 1
    assert res_topk.jewels == (c1,)

    # Duplicate amulet_anoint vs tree notable rejected EVEN when enforce_roll_policy=False
    with pytest.raises(ValueError, match="No legal jewel loadout"):
        topt.optimize_jewel_loadout(
            {sid: [c1]},
            "chase",
            allocated_nodes=[sid, far_notable],
            eval_fn=lambda _c: 1.0,
            geom=geom,
            amulet_anoint=far_notable_name,
            enforce_roll_policy=False,
        )


def test_pob2_xml_overrides_attribute_variant_weapon_sets_and_mastery_compat():
    """Verify <Overrides> (<AttributeOverride> + <VariantOverride>) survive XML & share-code serialization
    across all specs (including empty, weapon-set travel nodes, and legacy masteryEffects consumers)."""
    geom = je.get_default_geometry()
    tg = TreeGraph("Duelist", ascendancy_id="Duelist1", roots=["50986"])
    # Pick 6 distinct real generic-attribute travel nodes reachable from Duelist start
    attr_nodes = sorted(
        (n for n in tg.eff_nodes if geom.nodes[n].get("isGenericAttribute") and tg.root_dist.get(n, 999) <= 15),
        key=int,
    )[:6]
    assert len(attr_nodes) == 6
    a_str, a_dex, a_int, a_dmg, a_ws1_str, a_ws2_int = attr_nodes

    # MAA ascendancy multi-choice variant nodes from tree-1.0.0.json:
    # 30726 (Formative Years -> 49529 Pit Fighter / Blood of the Arena)
    # 57008 (Defensive Styles -> 25284 Bait and Switch)
    asc_nodes = ["62386", "34463", "50042", "45394", "30726", "1276", "57008"]

    # Stage 1: zero travel_map, zero variants — PoB2 PassiveSpec.lua:245-259 still expects <Overrides><AttributeOverride>
    s1 = se.PobStageSpec(
        title="Stage 1 Empty Overrides",
        char_level=16,
        class_id=3,
        ascend_class_id=0,
        nodes=["50986"],
        skills=[se.PobSkillSpec("Sword Slash", level=5, weapon_sets=frozenset({1, 2}))],
    )

    # Stage 2: shared Str/Dex/Int/Dmg travel nodes + ascendancy variants via extra_mastery_effects
    s2_nodes = sorted({"50986", a_str, a_dex, a_int, a_dmg, *asc_nodes}, key=int)
    s2 = se.PobStageSpec(
        title="Stage 2 Shared Attrs and Asc Variants",
        char_level=75,
        class_id=3,
        ascend_class_id=1,
        nodes=s2_nodes,
        travel_map={
            a_str: "str",
            a_dex: "DEX",
            a_int: "int",
            a_dmg: "dmg",
            a_ws2_int: "int",  # unallocated in Stage 2 -> must NOT leak into overrides
        },
        extra_mastery_effects=[(30726, 49529), (57008, 25284)],
        skills=[se.PobSkillSpec("Worldcutter", level=20, supports=("Heft",), weapon_sets=frozenset({2}))],
        use_second_weapon_set=True,
    )

    # Stage 3: weapon-set-bound travel nodes (a_ws1_str ONLY in ws1_nodes, a_ws2_int ONLY in ws2_nodes)
    # + explicit variant_overrides alongside extra_mastery_effects deduplication
    s3_shared = sorted({"50986", a_dex, "62386", "34463", "50042", "45394", "30726"}, key=int)
    s3 = se.PobStageSpec(
        title="Stage 3 Weapon Set Travel Overrides",
        char_level=95,
        class_id=3,
        ascend_class_id=1,
        nodes=s3_shared,
        ws1_nodes=[a_ws1_str],
        ws2_nodes=[a_ws2_int],
        travel_map={a_dex: "dex", a_ws1_str: "str", a_ws2_int: "int"},
        extra_mastery_effects=[(30726, 49529)],
        variant_overrides={30726: 49529, 57008: 25284},  # 57008 unallocated in Stage 3 -> omitted cleanly
        skills=[
            se.PobSkillSpec("Rending Dash", level=20, weapon_sets=frozenset({1})),
            se.PobSkillSpec("Worldcutter", level=20, supports=("Heft",), weapon_sets=frozenset({2})),
        ],
        use_second_weapon_set=True,
    )

    xml_text = se.build_pob2_xml_with_weapon_sets(
        [s1, s2, s3],
        class_name="Duelist",
        ascend_class_name="Master at Arms",
        geom=geom,
        validate=True,
    )
    # Survive full .pob2.txt share-code round-trip byte-identically
    decoded_xml = se.decode_pob_code(se.encode_pob_code(xml_text))
    assert decoded_xml == xml_text

    root = ET.fromstring(decoded_xml)
    specs = root.findall("./Tree/Spec")
    assert len(specs) == 3

    # Spec 1: empty <Overrides><AttributeOverride strNodes="" dexNodes="" intNodes=""/>
    ov1 = specs[0].find("Overrides")
    assert ov1 is not None
    ao1 = ov1.find("AttributeOverride")
    assert ao1 is not None
    assert ao1.attrib == {"strNodes": "", "dexNodes": "", "intNodes": ""}
    assert ov1.findall("VariantOverride") == []

    # Spec 2: all 4 travel attr categories + both MAA VariantOverrides + masteryEffects compatibility
    ov2 = specs[1].find("Overrides")
    assert ov2 is not None
    ao2 = ov2.find("AttributeOverride")
    assert ao2 is not None
    assert ao2.attrib == {"strNodes": a_str, "dexNodes": a_dex, "intNodes": a_int}
    assert [(o.attrib["id"], o.attrib["dn"]) for o in ao2.findall("other")] == [(a_dmg, "Damage")]
    assert [(vo.attrib["nodeId"], vo.attrib["effectId"]) for vo in ov2.findall("VariantOverride")] == [
        ("30726", "49529"),
        ("57008", "25284"),
    ]
    me2 = dict(re.findall(r"\{(\d+),(\d+)\}", specs[1].attrib.get("masteryEffects", "")))
    assert me2[a_str] == str(se.TRAVEL_EFFECT_ID["str"])
    assert me2[a_dex] == str(se.TRAVEL_EFFECT_ID["dex"])
    assert me2[a_int] == str(se.TRAVEL_EFFECT_ID["int"])
    assert me2[a_dmg] == str(se.TRAVEL_EFFECT_ID["dmg"])
    assert me2["30726"] == "49529" and me2["57008"] == "25284"
    assert a_ws2_int not in me2

    # Spec 3: weapon-set travel nodes preserved in nodes, WeaponSet1/2, <AttributeOverride>, and masteryEffects
    sp3_nodes = set(specs[2].attrib["nodes"].split(","))
    assert {a_dex, a_ws1_str, a_ws2_int} <= sp3_nodes
    assert specs[2].find("WeaponSet1").attrib["nodes"] == a_ws1_str  # type: ignore[union-attr]
    assert specs[2].find("WeaponSet2").attrib["nodes"] == a_ws2_int  # type: ignore[union-attr]
    ov3 = specs[2].find("Overrides")
    assert ov3 is not None
    ao3 = ov3.find("AttributeOverride")
    assert ao3 is not None
    assert ao3.attrib == {"strNodes": a_ws1_str, "dexNodes": a_dex, "intNodes": a_ws2_int}
    assert [(vo.attrib["nodeId"], vo.attrib["effectId"]) for vo in ov3.findall("VariantOverride")] == [
        ("30726", "49529"),
    ]
    me3_pairs = re.findall(r"\{(\d+),(\d+)\}", specs[2].attrib.get("masteryEffects", ""))
    assert len(me3_pairs) == len(set(me3_pairs))  # deduplicated across extra_mastery_effects + variant_overrides
    assert dict(me3_pairs) == {
        a_dex: str(se.TRAVEL_EFFECT_ID["dex"]),
        a_ws1_str: str(se.TRAVEL_EFFECT_ID["str"]),
        a_ws2_int: str(se.TRAVEL_EFFECT_ID["int"]),
        "30726": "49529",
    }

    # Invalid variant effectId / non-variant node / conflicting overrides rejected fail-fast
    with pytest.raises(ValueError, match="invalid variant effectId"):
        se.build_pob2_xml_with_weapon_sets(
            [
                se.PobStageSpec(
                    title="Bad Variant Effect",
                    char_level=75,
                    class_id=3,
                    ascend_class_id=1,
                    nodes=["50986", "30726"],
                    skills=[],
                    extra_mastery_effects=[(30726, 99999)],
                )
            ],
            class_name="Duelist",
            ascend_class_name="Master at Arms",
            geom=geom,
        )
    with pytest.raises(ValueError, match="not a multi-choice variant node"):
        se.build_pob2_xml_with_weapon_sets(
            [
                se.PobStageSpec(
                    title="Non-Variant Node",
                    char_level=75,
                    class_id=3,
                    ascend_class_id=1,
                    nodes=["50986", a_str],
                    skills=[],
                    variant_overrides={a_str: 49529},
                )
            ],
            class_name="Duelist",
            ascend_class_name="Master at Arms",
            geom=geom,
        )
    with pytest.raises(ValueError, match="conflicting variant override"):
        se.build_pob2_xml_with_weapon_sets(
            [
                se.PobStageSpec(
                    title="Conflicting Variant",
                    char_level=75,
                    class_id=3,
                    ascend_class_id=1,
                    nodes=["50986", "30726"],
                    skills=[],
                    extra_mastery_effects=[(30726, 49529)],
                    variant_overrides={30726: 19496},
                )
            ],
            class_name="Duelist",
            ascend_class_name="Master at Arms",
            geom=geom,
        )


def test_time_lost_jewel_pob2_wording_matches_datamine_and_parser():
    """Time-Lost Potency/Supremacy/Greater/Grand lines match PoE2DB/ModJewel.lua & PoB2 ModParser.lua."""
    geom = je.get_default_geometry()
    tg = TreeGraph("Duelist", ascendancy_id="Duelist1", roots=["50986"])
    sid = min(
        (n for n in tg.eff_nodes if tg.eff_nodes[n].get("isJewelSocket") and tg.root_dist.get(n, 999) <= 12),
        key=int,
    )
    nodes = topt.route_steiner_tree("50986", [sid], tg.adj)
    tl_specs = je.get_time_lost_mod_specs("Emerald", desecrated_only=False)
    tl_desc_specs = je.get_time_lost_mod_specs("Emerald", desecrated_only=True)
    small_sp = next(sp for sp in tl_specs if sp.target == "small" and sp.affix_type == "prefix")
    notable_sp = next(sp for sp in tl_specs if sp.target == "notable" and sp.affix_type == "prefix")
    desc_sp = next(sp for sp in tl_desc_specs if sp.affix_type == "suffix")

    # Small radius with both of Potency & of Supremacy
    tl_small = je.TimeLostJewel(
        base_type="Emerald",
        socket_nid=sid,
        radius_tier="small",
        small_effect_pct=20.0,
        notable_effect_pct=18.0,
        small_grants=(
            je.TimeLostGrant(
                stat_key=small_sp.canonical_stat_key,
                value=small_sp.min_val,
                affix_type=small_sp.affix_type,
                target="small",
                name=small_sp.name,
                mod_family=small_sp.mod_family,
            ),
        ),
        notable_grants=(
            je.TimeLostGrant(
                stat_key=notable_sp.canonical_stat_key,
                value=notable_sp.min_val,
                affix_type=notable_sp.affix_type,
                target="notable",
                name=notable_sp.name,
                mod_family=notable_sp.mod_family,
            ),
        ),
    )
    txt_small = se.format_pob2_jewel(tl_small, geom=geom)
    lines_small = txt_small.splitlines()
    assert "20% increased Effect of Small Passive Skills in Radius" in lines_small
    assert "18% increased Effect of Notable Passive Skills in Radius" in lines_small
    assert "Small Passive Skills in Radius have" not in txt_small
    assert "Notable Passive Skills in Radius have" not in txt_small
    assert lines_small.index("Radius: Small") < lines_small.index("Implicits: 0")

    # Grand (Large) radius with of Supremacy + desecrated grant serialized into PoB2 XML
    tl_grand = je.TimeLostJewel(
        base_type="Emerald",
        socket_nid=sid,
        radius_tier="large",
        notable_effect_pct=20.0,
        desecrated_mod=je.TimeLostGrant(
            stat_key=desc_sp.canonical_stat_key,
            value=desc_sp.min_val,
            affix_type=desc_sp.affix_type,
            target=desc_sp.target,
            name=desc_sp.name,
            mod_family=desc_sp.mod_family,
            description_match=desc_sp.description,
        ),
    )
    xml_text = se.build_pob2_xml_with_weapon_sets(
        [
            se.PobStageSpec(
                title="Time-Lost XML Test",
                char_level=95,
                class_id=3,
                ascend_class_id=1,
                nodes=nodes,
                skills=[se.PobSkillSpec("Worldcutter", level=20, weapon_sets=frozenset({1, 2}))],
                jewels=[tl_grand],
            )
        ],
        class_name="Duelist",
        ascend_class_name="Master at Arms",
        geom=geom,
        validate=True,
    )
    root = ET.fromstring(xml_text)
    item_texts = [el.text or "" for el in root.findall("./Items/Item")]
    assert len(item_texts) == 1
    item_lines = [ln.strip() for ln in item_texts[0].splitlines() if ln.strip()]
    assert "Radius: Small" in item_lines
    assert item_lines.index("Radius: Small") < item_lines.index("Implicits: 0")
    assert "Upgrades Radius to Large" in item_lines
    assert "25% reduced Effect of Small Passive Skills in Radius" in item_lines
    assert "20% increased Effect of Notable Passive Skills in Radius" in item_lines
    assert "Notable Passive Skills in Radius have" not in item_texts[0]


def test_recursive_passive_budget_matches_brute_force():
    """A travel leaf must not crowd out a complete lower-ranked route."""
    from itertools import combinations

    parent = {"1": "0", "2": "1", "3": "1", "4": "0", "5": "4", "6": "5", "7": "4", "8": "0"}
    weights = {i: float(int(i) ** 2) for i in parent}
    attrs, goals = {"1", "5", "8"}, {"2", "6", "7"}
    for budget in range(9):
        expected = {
            frozenset(s)
            for s in combinations(parent, budget)
            if "4" in s
            and all(parent[i] == "0" or parent[i] in s for i in s)
            and "8" not in s
            and ("1" not in s or "2" in s)
            and ("5" not in s or "6" in s)
        }
        for cap in (None, 2):
            out = topt.ranked_subtrees(
                "0", parent, budget, weights, attributes=attrs, targets=goals, required={"4"}, limit=cap
            )
            assert out.count == len(expected)
            assert set(out.candidates) <= expected
            assert [sum(weights[i] for i in s) for s in out.candidates] == sorted(
                (sum(weights[i] for i in s) for s in expected), reverse=True
            )[:cap]


def test_complete_passive_search_includes_alternate_parents_and_weak_early_choices():
    from itertools import combinations, product

    adj = {"0": "12", "1": "034", "2": "03", "3": "125", "4": "1", "5": "3"}
    base = {"1", "3", "4"}
    for radius in (0, 1, 2, None):
        expected = {
            frozenset(s)
            for s in combinations("12345", 3)
            if "3" in s and (radius is None or len(base.difference(s)) <= radius) and prog.verify_connected(s, "0", adj)
        }
        found = list(topt.connected_allocations("0", adj, base, adj, required={"3"}, max_changes=radius))
        assert len(found) == len(expected) and set(found) == expected
    scores = [[10, 9], [4, 6], [5, 25]]

    def legal(stage, a, b):
        return a == b or (stage == 2 and a == 1)

    actual = topt.best_progression(scores, legal)
    paths = [p for p in product(range(2), repeat=3) if all(legal(i, p[i - 1], p[i]) for i in (1, 2))]
    assert actual.feasible_paths == len(paths)
    assert actual.indices == (1, 1, 1)
    assert actual.score == max(sum(scores[i][j] for i, j in enumerate(p)) for p in paths)


def test_region_exchanges_reconnect_through_fixed_exterior():
    # A new class start may connect to a different end of the same outer branch.
    # Node 4 is reached through the fixed 5-6 link even when node 3 is absent.
    adj = {"0": "12", "1": "05", "2": "06", "3": "45", "4": "36", "5": "136", "6": "245"}
    base = set("1356")
    region = set("1234")
    routes = list(topt.region_exchanges("0", adj, base, region))
    brute = set(topt.connected_allocations("0", adj, base, base | region, required=base - region))
    assert routes[0] == base
    assert frozenset("2456") in brute
    assert len(routes) == len(brute) and set(routes) == brute


def test_recombined_swaps_preserve_size_and_respec_identity():
    # 4 and 5 both replace 1. Combining those two would overspend a
    # passive. Only the exchange of 2 for 6 can accompany either one.
    layer = [frozenset(x) for x in ("123", "423", "523", "163")]
    tokens = {v: 1 << i for i, v in enumerate("123456")}

    def encode(nodes):
        return sum(tokens[n] for n in nodes)

    masks = {(1, row): encode(row) for row in layer}
    candidates = topt.recombine_exchanges(
        [layer], [[1.0, 3.0, 2.0, 4.0]], masks, lambda stage, nodes: "3" in nodes, per_stage=2
    )
    assert set(candidates) == {(1, frozenset("463")), (1, frozenset("563"))}
    for stage, row in candidates:
        assert masks[stage, row] == encode(row)


def test_campaign_timing_resolves_incompatible_gains_and_preserves_sockets():
    adj = {"0": "1234", **{n: "0" for n in "1234"}}

    def scores(stage, choices):
        # Act 1 wants 2 early. Taking 3 instead of 2 in Act 2 wins more.
        for ids in choices:
            yield float("2" in ids) if stage == 1 else 5.0 * ("3" in ids)

    chosen, history = topt.retime_campaign("0", adj, ["1", "12", "1234"], "4", lambda _: True, scores)
    assert chosen == [["1"], ["1", "3"], ["1", "2", "3", "4"]]
    assert history[0]["score"] == 5 and history[-1]["stages"][0]["complete"]
