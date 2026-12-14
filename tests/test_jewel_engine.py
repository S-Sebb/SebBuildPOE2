"""Comprehensive tests for PoE2 1.0 verbatim jewel data, passive-tree geometry, jewel families, and price-tier gating."""

from __future__ import annotations

import json

import pytest

from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core.jewel_engine import (
    AGAINST_THE_DARKNESS_MODS,
    ASCENDANCY_SOCKET_IDS,
    CIRCLE_BASE_RADII,
    CIRCLE_EFFECTIVE_RADII,
    CONTROLLED_METAMORPHOSIS_BASE_RINGS,
    CONTROLLED_METAMORPHOSIS_EFFECTIVE_RINGS,
    FLESH_CRUCIBLE_PENALTIES,
    GRAND_TIME_LOST_SMALL_EFFECT_PENALTY_PCT,
    HEART_OF_THE_WELL_PREFIXES,
    HEART_OF_THE_WELL_SUFFIXES,
    JEWEL_DISTANCE_MULTIPLIER_1_0,
    ORPHANED_SOCKET_IDS,
    TIER_JEWEL_BUDGETS,
    AgainstTheDarknessJewel,
    AgainstTheDarknessModRoll,
    ControlledMetamorphosisJewel,
    CorruptImplicit,
    FleshCrucibleJewel,
    FromNothingJewel,
    HeartOfTheWellJewel,
    HeartOfTheWellModRoll,
    MegalomaniacJewel,
    PassiveTreeGeometry,
    PrismOfBeliefJewel,
    RareJewelMod,
    StandardRareJewel,
    TimeLostGrant,
    TimeLostJewel,
    estimate_jewel_price_div,
    evaluate_against_the_darkness,
    evaluate_heart_of_the_well,
    evaluate_megalomaniac,
    evaluate_time_lost_effects,
    get_default_geometry,
    is_jewel_legal_for_tier,
    load_time_lost_mod_pool,
    validate_jewel_loadout,
    validate_jewel_mechanics,
)


@pytest.fixture(scope="module")
def geom() -> PassiveTreeGeometry:
    return get_default_geometry()


# ---------------------------------------------------------------------------
# 1. Verbatim PoE2DB 1.0 Jewel Data Integrity
# ---------------------------------------------------------------------------


def test_poe2db_jewel_dumps_exist_and_parse_cleanly():
    expected_txt = [
        "From_Nothing.txt",
        "Controlled_Metamorphosis.txt",
        "Prism_of_Belief.txt",
        "Flesh_Crucible.txt",
        "Megalomaniac.txt",
        "Against_the_Darkness.txt",
        "Heart_of_the_Well.txt",
        "Jewels.txt",
        "Time-Lost_Emerald.txt",
        "Time-Lost_Ruby.txt",
        "Time-Lost_Sapphire.txt",
        "Time-Lost_Diamond.txt",
    ]
    for fn in expected_txt:
        fp = P.POE2DB_DIR / fn
        assert fp.exists(), f"Missing PoE2DB 1.0 dump: {fp}"
        txt = fp.read_text(encoding="utf-8")
        assert len(txt) > 1000, f"Unexpectedly small dump: {fn}"

    # Verify key 1.0 text signatures in verbatim dumps
    atd_txt = (P.POE2DB_DIR / "Against_the_Darkness.txt").read_text(encoding="utf-8")
    assert "6\n—\n8" in atd_txt or "+6-8 to Spirit" in atd_txt
    cm_txt = (P.POE2DB_DIR / "Controlled_Metamorphosis.txt").read_text(encoding="utf-8")
    assert "Controlled Metamorphosis no longer has" in cm_txt
    hotw_txt = (P.POE2DB_DIR / "Heart_of_the_Well.txt").read_text(encoding="utf-8")
    assert "Heart of the Well Modifiers /73" in hotw_txt

    # Verify all 8 Time-Lost JSON files exist, parse as non-empty lists, and contain Greater/Grand/Potency/Supremacy
    for base in ("Emerald", "Ruby", "Sapphire", "Diamond"):
        main_fp = P.MODS_DIR / f"Time-Lost_{base}.json"
        desc_fp = P.MODS_DIR / f"Time-Lost_{base}_desecrated.json"
        assert main_fp.exists(), f"Missing {main_fp}"
        assert desc_fp.exists(), f"Missing {desc_fp}"

        main_mods = json.loads(main_fp.read_text(encoding="utf-8"))
        desc_mods = json.loads(desc_fp.read_text(encoding="utf-8"))
        assert isinstance(main_mods, list) and len(main_mods) >= 50
        assert isinstance(desc_mods, list) and len(desc_mods) == 12

        names = {m["Name"] for m in main_mods}
        assert {"Greater", "Grand", "of Potency", "of Supremacy"} <= names

        combined = load_time_lost_mod_pool(base, include_desecrated=True)
        assert len(combined) == len(main_mods) + len(desc_mods)


def test_mod_pool_cardinalities_match_poe2_1_0():
    assert len(AGAINST_THE_DARKNESS_MODS) == 21
    assert len(HEART_OF_THE_WELL_PREFIXES) == 35
    assert len(HEART_OF_THE_WELL_SUFFIXES) == 38
    assert len(FLESH_CRUCIBLE_PENALTIES) == 6
    assert len(CONTROLLED_METAMORPHOSIS_BASE_RINGS) == 8
    assert len(CIRCLE_BASE_RADII) == 3
    assert JEWEL_DISTANCE_MULTIPLIER_1_0 == pytest.approx(0.84)
    assert CIRCLE_EFFECTIVE_RADII["small"] == pytest.approx((0.0, 840.0))
    assert CIRCLE_EFFECTIVE_RADII["medium"] == pytest.approx((0.0, 966.0))
    assert CIRCLE_EFFECTIVE_RADII["large"] == pytest.approx((0.0, 1092.0))
    assert CONTROLLED_METAMORPHOSIS_EFFECTIVE_RINGS["very_small"] == pytest.approx((546.0, 798.0))
    assert CONTROLLED_METAMORPHOSIS_EFFECTIVE_RINGS["massive"] == pytest.approx((1512.0, 1764.0))


# ---------------------------------------------------------------------------
# 2. Exact PoE2 1.0 Passive-Tree (x, y) Geometry
# ---------------------------------------------------------------------------


def test_geometry_node_classifications_match_tree_1_0(geom: PassiveTreeGeometry):
    assert len(geom.regular_jewel_sockets) == 66
    assert len(geom.keystones) == 38
    assert len(geom.anointable_notables) == 958
    assert len(geom.blighted_notables) == 17

    for orphan_id in ORPHANED_SOCKET_IDS:
        assert orphan_id not in geom.regular_jewel_sockets
    for asc_id in ASCENDANCY_SOCKET_IDS:
        assert asc_id not in geom.regular_jewel_sockets
        assert not geom.is_regular_jewel_socket(asc_id)


def test_0_84_multiplier_matches_ggg_keystones_in_radius_medium_966(geom: PassiveTreeGeometry):
    """
    GGG's `node["keystonesInRadius"]` uses Medium (1150 * 0.84 = 966.0) and drops overlapping
    keystones on a subset of nodes. Every keystone GGG lists MUST be inside our exact Euclidean
    966.0 radius (0 false negatives), and every extra keystone we find is a genuine overlap <= 966.0.
    """
    checked = 0
    overlaps_recovered = 0
    for nid, n in geom.nodes.items():
        ggg_raw = n.get("keystonesInRadius")
        if not ggg_raw:
            continue
        if (
            n.get("ascendancyId")
            or n.get("isMastery")
            or n.get("isOnlyImage")
            or n.get("isBlighted")
            or n.get("classStartIndex") is not None
            or n.get("isKeystone")
            or n.get("isJewelSocket")
        ):
            continue
        ggg_set = {str(x) for x in ggg_raw}
        calc_set = geom.keystones_in_circle(nid, "medium")
        assert ggg_set <= calc_set, f"Node {nid}: GGG keystonesInRadius {ggg_set} not subset of 966.0 {calc_set}"
        for extra_ks in calc_set - ggg_set:
            assert geom.distance(nid, extra_ks) <= 966.0
            overlaps_recovered += 1
        checked += 1

    assert checked > 900
    assert overlaps_recovered > 0  # confirms GGG's field drops overlapping keystones that Euclidean recovers


def test_from_nothing_small_840_exclusions_and_bounds(geom: PassiveTreeGeometry):
    for ks_name in ("Chaos Inoculation", "Resonance", "Oasis", "Giant's Blood"):
        ks_nid = geom.resolve_keystone_nid(ks_name)
        alloc = geom.from_nothing_allocatable(ks_name)
        assert len(alloc) > 0
        assert ks_nid not in alloc
        for nid in alloc:
            n = geom.nodes[nid]
            assert not n.get("isKeystone")
            assert not n.get("isJewelSocket")
            assert not n.get("isBlighted")
            assert not n.get("ascendancyId")
            assert not n.get("isMastery")
            assert not n.get("isOnlyImage")
            assert n.get("classStartIndex") is None
            assert geom.distance(ks_nid, nid) <= 840.0 + 1e-9

    # Calling by nid returns identical set
    ci_nid = geom.resolve_keystone_nid("Chaos Inoculation")
    assert geom.from_nothing_allocatable(ci_nid) == geom.from_nothing_allocatable("Chaos Inoculation")


def test_controlled_metamorphosis_ring_boundaries_strict(geom: PassiveTreeGeometry):
    # Pick a well-populated connected regular socket
    socket_nid = next(sid for sid in sorted(geom.regular_jewel_sockets, key=int) if len(geom.adj[sid]) > 0)

    for ring_name, (eff_in, eff_out) in CONTROLLED_METAMORPHOSIS_EFFECTIVE_RINGS.items():
        ring_nodes = geom.controlled_metamorphosis_allocatable(socket_nid, ring_name)
        assert len(ring_nodes) > 0, f"Expected passives in {ring_name} ring around socket {socket_nid}"
        assert socket_nid not in ring_nodes

        for nid in ring_nodes:
            d = geom.distance(socket_nid, nid)
            assert eff_in - 1e-9 <= d <= eff_out + 1e-9
            n = geom.nodes[nid]
            assert not n.get("isKeystone")
            assert not n.get("isJewelSocket")
            assert not n.get("isBlighted")
            assert not n.get("ascendancyId")

        # Nodes strictly closer than inner boundary must NOT appear in the ring
        inner_nodes = geom.nodes_in_annulus(socket_nid, 0.0, CONTROLLED_METAMORPHOSIS_BASE_RINGS[ring_name][0] - 1.0)
        assert inner_nodes.isdisjoint(ring_nodes)

    # Non-regular socket (ascendancy 17788) must be rejected
    with pytest.raises(ValueError):
        geom.controlled_metamorphosis_allocatable("17788", "medium")


def test_validate_disconnected_allocations_blocks_outward_chaining(geom: PassiveTreeGeometry):
    socket_nid = next(sid for sid in sorted(geom.regular_jewel_sockets, key=int) if len(geom.adj[sid]) > 0)
    fn_jewel = FromNothingJewel(keystone_name="Resonance", socket_nid=socket_nid)
    fn_unlocked = geom.from_nothing_allocatable("Resonance")
    assert len(fn_unlocked) >= 2

    # Find a legal disconnected node that has an adjacent neighbor strictly OUTSIDE fn_unlocked
    legal_node = None
    chained_neighbor = None
    for nid in sorted(fn_unlocked, key=int):
        for nb in sorted(geom.adj[nid], key=int):
            if (
                nb not in fn_unlocked
                and nb != socket_nid
                and (geom.is_small_passive(nb) or geom.is_notable_passive(nb))
            ):
                legal_node = nid
                chained_neighbor = nb
                break
        if legal_node is not None:
            break
    assert legal_node is not None and chained_neighbor is not None

    base_tree = {socket_nid}

    # Legal disconnected allocation costs 1 passive point per node
    ok_report = geom.validate_disconnected_allocations(base_tree, [legal_node], [fn_jewel])
    assert ok_report.valid
    assert ok_report.passive_point_cost == 1
    assert not ok_report.illegal_nodes
    assert not ok_report.chained_nodes

    # Chaining outward to `chained_neighbor` MUST fail and classify it as chained!
    bad_report = geom.validate_disconnected_allocations(base_tree, [legal_node, chained_neighbor], [fn_jewel])
    assert not bad_report.valid
    assert chained_neighbor in bad_report.illegal_nodes
    assert chained_neighbor in bad_report.chained_nodes
    assert any("chaining" in e.lower() for e in bad_report.errors)

    # Unallocated socket cannot unlock disconnected nodes
    unalloc_report = geom.validate_disconnected_allocations(set(), [legal_node], [fn_jewel])
    assert not unalloc_report.valid

    # Controlled Metamorphosis unlocks passives in its own socket's annular ring (1 pt each, no chaining)
    cm_jewel = ControlledMetamorphosisJewel(ring_name="medium", socket_nid=socket_nid, all_ele_res_penalty=-12.0)
    cm_unlocked = geom.controlled_metamorphosis_allocatable(socket_nid, "medium")
    cm_legal = next(
        nid
        for nid in sorted(cm_unlocked, key=int)
        if any(
            nb not in cm_unlocked and nb != socket_nid and (geom.is_small_passive(nb) or geom.is_notable_passive(nb))
            for nb in geom.adj[nid]
        )
    )
    cm_chained = next(
        nb
        for nb in sorted(geom.adj[cm_legal], key=int)
        if nb not in cm_unlocked and nb != socket_nid and (geom.is_small_passive(nb) or geom.is_notable_passive(nb))
    )
    cm_ok = geom.validate_disconnected_allocations(base_tree, [cm_legal], [cm_jewel])
    assert cm_ok.valid and cm_ok.passive_point_cost == 1
    cm_bad = geom.validate_disconnected_allocations(base_tree, [cm_legal, cm_chained], [cm_jewel])
    assert not cm_bad.valid and cm_chained in cm_bad.chained_nodes


# ---------------------------------------------------------------------------
# 3. All 8 Unique & Time-Lost Jewel Families Mechanics
# ---------------------------------------------------------------------------


def test_time_lost_scaling_greater_grand_potency_supremacy(geom: PassiveTreeGeometry):
    socket_nid = next(sid for sid in sorted(geom.regular_jewel_sockets, key=int) if len(geom.adj[sid]) > 0)
    small_in_med = sorted(
        geom.nodes_in_circle(socket_nid, "medium", include_small=True, include_notable=False), key=int
    )
    notable_in_med = sorted(
        geom.nodes_in_circle(socket_nid, "medium", include_small=False, include_notable=True), key=int
    )
    assert len(small_in_med) >= 3 and len(notable_in_med) >= 2

    allocated = {socket_nid, *small_in_med[:3], *notable_in_med[:2]}

    def dummy_stats(nid: str) -> dict[str, float]:
        if geom.is_notable_passive(nid):
            return {"inc_damage": 30.0, "crit_chance": 20.0}
        return {"inc_damage": 10.0}

    # 1. Greater (Medium) with simultaneous of Potency (+20%) + of Supremacy (+24%) + 1 Prefix Notable Grant (2P/2S)
    greater_jewel = TimeLostJewel(
        base_type="Emerald",
        socket_nid=socket_nid,
        radius_tier="medium",
        small_effect_pct=20.0,
        notable_effect_pct=24.0,
        notable_grants=(TimeLostGrant(stat_key="attack_speed", value=2.0, affix_type="prefix", target="notable"),),
    )
    assert greater_jewel.validate_affixes() == []
    assert greater_jewel.prefix_count == 2 and greater_jewel.suffix_count == 2
    ev_med = evaluate_time_lost_effects(greater_jewel, allocated, geom, dummy_stats)
    assert ev_med.small_count == 3
    assert ev_med.notable_count == 2
    assert ev_med.net_small_effect_pct == pytest.approx(20.0)
    assert ev_med.net_notable_effect_pct == pytest.approx(24.0)
    # 3 smalls * 10 * 0.20 = 6.0; 2 notables * 30 * 0.24 = 14.4 -> total inc_damage = 20.4
    assert ev_med.scaled_stat_deltas["inc_damage"] == pytest.approx(20.4)
    assert ev_med.scaled_stat_deltas["crit_chance"] == pytest.approx(2 * 20.0 * 0.24)
    assert ev_med.grant_stat_deltas["attack_speed"] == pytest.approx(4.0)

    # 2. Grand (Large) enforces -25% small passive penalty additive with of Potency!
    grand_no_potency = TimeLostJewel(
        base_type="Emerald",
        socket_nid=socket_nid,
        radius_tier="large",
        small_effect_pct=0.0,
        notable_effect_pct=20.0,
    )
    assert grand_no_potency.net_small_effect_pct == pytest.approx(GRAND_TIME_LOST_SMALL_EFFECT_PENALTY_PCT)
    ev_grand_0 = evaluate_time_lost_effects(grand_no_potency, allocated, geom, dummy_stats)
    # 3 smalls * 10 * (-0.25) = -7.5; 2 notables * 30 * 0.20 = +12.0 -> net +4.5
    assert ev_grand_0.scaled_stat_deltas["inc_damage"] == pytest.approx(4.5)

    grand_with_potency = TimeLostJewel(
        base_type="Diamond",
        socket_nid=socket_nid,
        radius_tier="large",
        small_effect_pct=24.0,
        notable_effect_pct=24.0,
    )
    # -25% + 24% = -1% additive!
    assert grand_with_potency.net_small_effect_pct == pytest.approx(-1.0)
    assert grand_with_potency.net_notable_effect_pct == pytest.approx(24.0)

    # 3. Standard 2P/2S vs Liquid Contempt 3P/1S legality
    three_prefix_no_fracture = TimeLostJewel(
        base_type="Ruby",
        socket_nid=socket_nid,
        radius_tier="medium",  # 1P
        small_effect_pct=20.0,  # 1S
        small_grants=(TimeLostGrant("armour", 2.0, "prefix", "small"),),  # 1P
        notable_grants=(TimeLostGrant("melee_dmg", 4.0, "prefix", "notable"),),  # 1P -> 3P/1S
        has_liquid_contempt_fracture=False,
    )
    assert three_prefix_no_fracture.validate_affixes() != []

    three_prefix_fractured = TimeLostJewel(
        base_type="Ruby",
        socket_nid=socket_nid,
        radius_tier="medium",
        small_effect_pct=20.0,
        small_grants=(TimeLostGrant("armour", 2.0, "prefix", "small"),),
        notable_grants=(TimeLostGrant("melee_dmg", 4.0, "prefix", "notable"),),
        has_liquid_contempt_fracture=True,
    )
    assert three_prefix_fractured.validate_affixes() == []


def test_controlled_metamorphosis_ele_res_penalty_and_no_chaos_penalty(geom: PassiveTreeGeometry):
    sid = next(iter(sorted(geom.regular_jewel_sockets, key=int)))
    cm = ControlledMetamorphosisJewel(ring_name="medium", socket_nid=sid, all_ele_res_penalty=-12.0)
    assert validate_jewel_mechanics(cm, geom) == []
    assert cm.resistance_deltas() == {
        "fire_res": -12.0,
        "cold_res": -12.0,
        "lightning_res": -12.0,
        "chaos_res": 0.0,
    }

    # Legacy pre-0.4.0 chaos res penalty is rejected in PoE2 1.0
    cm_legacy = ControlledMetamorphosisJewel(
        ring_name="medium", socket_nid=sid, all_ele_res_penalty=-10.0, chaos_res_penalty=-10.0
    )
    assert validate_jewel_mechanics(cm_legacy, geom) != []

    # Out-of-range ele res penalty rejected
    cm_bad = ControlledMetamorphosisJewel(ring_name="medium", socket_nid=sid, all_ele_res_penalty=-3.0)
    assert validate_jewel_mechanics(cm_bad, geom) != []


def test_megalomaniac_anointable_only_and_deduplication(geom: PassiveTreeGeometry):
    sid = next(iter(sorted(geom.regular_jewel_sockets, key=int)))
    # Pick 3 verified anointable notables
    anoint_names = sorted(geom.anointable_notable_names)[:3]
    mega = MegalomaniacJewel(notables=tuple(anoint_names), socket_nid=sid)
    assert validate_jewel_mechanics(mega, geom) == []

    # Deduplicates against tree-allocated notable AND amulet anoint
    n0_id = geom.notable_name_to_nids[anoint_names[0]][0]
    ev = evaluate_megalomaniac(mega, {sid, n0_id}, geom, amulet_anoint=anoint_names[1])
    assert ev.newly_granted_notables == (anoint_names[2],)
    assert set(ev.duplicate_notables) == {anoint_names[0], anoint_names[1]}

    # Non-anointable starting-area notable (no recipe) must be rejected
    non_anoint_name = next(
        str(n["name"])
        for n in geom.nodes.values()
        if n.get("isNotable") is True
        and not n.get("ascendancyId")
        and not n.get("recipe")
        and str(n.get("name", "")) not in geom.anointable_notable_names
    )
    bad_mega = MegalomaniacJewel(notables=(anoint_names[0], non_anoint_name), socket_nid=sid)
    assert validate_jewel_mechanics(bad_mega, geom) != []

    # Duplicate notables on same Megalomaniac rejected
    dup_mega = MegalomaniacJewel(notables=(anoint_names[0], anoint_names[0]), socket_nid=sid)
    assert validate_jewel_mechanics(dup_mega, geom) != []


def test_against_the_darkness_count_scaling_and_1_0_spirit_range(geom: PassiveTreeGeometry):
    sid = next(s for s in sorted(geom.regular_jewel_sockets, key=int) if len(geom.adj[s]) > 0)
    smalls = sorted(geom.nodes_in_circle(sid, "small", include_small=True, include_notable=False), key=int)
    notables = sorted(geom.nodes_in_circle(sid, "small", include_small=False, include_notable=True), key=int)
    assert len(smalls) >= 2 and len(notables) >= 1

    atd = AgainstTheDarknessJewel(
        socket_nid=sid,
        mods=(
            AgainstTheDarknessModRoll("notable_spirit", 8.0),
            AgainstTheDarknessModRoll("small_chaos_res", 3.0),
        ),
    )
    assert validate_jewel_mechanics(atd, geom) == []
    ev = evaluate_against_the_darkness(atd, {sid, *smalls[:2], *notables[:1]}, geom)
    assert ev.small_count == 2
    assert ev.notable_count == 1
    assert ev.stat_totals["flat_spirit"] == pytest.approx(8.0)
    assert ev.stat_totals["chaos_res"] == pytest.approx(6.0)

    # Pre-1.0 Spirit roll (+12) MUST be rejected (PoE2 1.0 nerfed to +6..8)
    atd_pre_1_0 = AgainstTheDarknessJewel(
        socket_nid=sid,
        mods=(
            AgainstTheDarknessModRoll("notable_spirit", 12.0),
            AgainstTheDarknessModRoll("notable_extra_cold", 4.0),
        ),
    )
    assert validate_jewel_mechanics(atd_pre_1_0, geom) != []


def test_heart_of_the_well_evaluation_and_pool_bounds(geom: PassiveTreeGeometry):
    sid = next(iter(sorted(geom.regular_jewel_sockets, key=int)))
    hotw = HeartOfTheWellJewel(
        socket_nid=sid,
        prefixes=(
            HeartOfTheWellModRoll("extra_lightning", 15.0),
            HeartOfTheWellModRoll("skill_speed", 8.0),
        ),
        suffixes=(
            HeartOfTheWellModRoll("crit_chance", 8.0),
            HeartOfTheWellModRoll("crit_damage_bonus", 12.0),
        ),
    )
    assert validate_jewel_mechanics(hotw, geom) == []
    totals = evaluate_heart_of_the_well(hotw)
    assert totals == {
        "extra_lightning": 15.0,
        "skill_speed": 8.0,
        "crit_chance": 8.0,
        "crit_damage_bonus": 12.0,
    }

    # Too many prefixes (3) rejected
    bad_hotw = HeartOfTheWellJewel(
        socket_nid=sid,
        prefixes=(
            HeartOfTheWellModRoll("extra_lightning", 12.0),
            HeartOfTheWellModRoll("extra_cold", 12.0),
            HeartOfTheWellModRoll("extra_fire", 12.0),
        ),
    )
    assert validate_jewel_mechanics(bad_hotw, geom) != []


def test_flesh_crucible_dump_stat_arbitrage_pricing(geom: PassiveTreeGeometry):
    sid = next(iter(sorted(geom.regular_jewel_sockets, key=int)))
    # Same meta keystone: dump-stat 10% penalty is FAR more expensive than painful 20% less_damage
    fc_dump_10 = FleshCrucibleJewel(
        keystone_name="Pain Attunement",
        penalty_type="less_mana",
        penalty_pct=10.0,
        socket_nid=sid,
    )
    fc_painful_20 = FleshCrucibleJewel(
        keystone_name="Pain Attunement",
        penalty_type="less_damage",
        penalty_pct=20.0,
        socket_nid=sid,
    )
    assert validate_jewel_mechanics(fc_dump_10, geom) == []
    assert fc_dump_10.penalty_multiplier() == pytest.approx(0.90)
    assert fc_painful_20.penalty_multiplier() == pytest.approx(0.80)

    p_dump = estimate_jewel_price_div(fc_dump_10, build_dump_stats={"less_mana"})
    p_painful = estimate_jewel_price_div(fc_painful_20, build_dump_stats={"less_mana"})
    assert p_dump > p_painful * 10.0
    assert not is_jewel_legal_for_tier(fc_dump_10, "early", geom=geom, build_dump_stats={"less_mana"})
    assert not is_jewel_legal_for_tier(fc_dump_10, "mid", geom=geom, build_dump_stats={"less_mana"})
    assert is_jewel_legal_for_tier(fc_dump_10, "chase", geom=geom, build_dump_stats={"less_mana"})


# ---------------------------------------------------------------------------
# 4. Price-Evaluated Tier Gating & Loadout Limit: 1 Enforcement
# ---------------------------------------------------------------------------


def test_price_evaluated_tier_gating_early_mid_vs_late_chase(geom: PassiveTreeGeometry):
    sockets = sorted(geom.regular_jewel_sockets, key=int)
    s0, s1, s2, s3 = sockets[:4]

    # Verify exact tier caps
    assert TIER_JEWEL_BUDGETS["early"].max_single_div == 2.0
    assert TIER_JEWEL_BUDGETS["early"].max_total_div == 4.0
    assert TIER_JEWEL_BUDGETS["mid"].max_single_div == 15.0
    assert TIER_JEWEL_BUDGETS["mid"].max_total_div == 25.0
    assert TIER_JEWEL_BUDGETS["late"].max_single_div == 75.0
    assert TIER_JEWEL_BUDGETS["late"].max_total_div == 130.0
    assert TIER_JEWEL_BUDGETS["chase"].max_single_div == 400.0
    assert TIER_JEWEL_BUDGETS["chase"].max_total_div == 800.0

    # --- Budget / off-meta jewels that MUST PASS in Early AND Mid ---
    cheap_fn = FromNothingJewel(keystone_name="Oasis", socket_nid=s0)
    cheap_cm = ControlledMetamorphosisJewel(ring_name="small", socket_nid=s1, all_ele_res_penalty=-18.0)
    budget_tl = TimeLostJewel(
        base_type="Emerald",
        socket_nid=s2,
        radius_tier="small",
        small_effect_pct=16.0,
        small_grants=(TimeLostGrant("evasion", 2.0, "prefix", "small"),),
        notable_grants=(TimeLostGrant("attack_damage", 4.0, "prefix", "notable"),),
    )
    anoint_names = sorted(geom.anointable_notable_names)
    cheap_mega = MegalomaniacJewel(notables=(anoint_names[0], anoint_names[1]), socket_nid=s3)

    for j in (cheap_fn, cheap_cm, budget_tl, cheap_mega):
        price = estimate_jewel_price_div(j)
        assert price <= 2.0, f"Expected budget jewel {j} <= 2.0 Div, got {price}"
        assert is_jewel_legal_for_tier(j, "early", geom=geom)
        assert is_jewel_legal_for_tier(j, "mid", geom=geom)

    # --- Chase / meta jewels that MUST BE REJECTED in Early & Mid and ALLOWED in Late / Chase ---
    chase_prism = PrismOfBeliefJewel(skill_name="Lightning Arrow", level_bonus=3, socket_nid=s0)
    chase_cm_massive = ControlledMetamorphosisJewel(ring_name="massive", socket_nid=s1, all_ele_res_penalty=-5.0)
    chase_atd = AgainstTheDarknessJewel(
        socket_nid=s2,
        mods=(
            AgainstTheDarknessModRoll("notable_spirit", 8.0),
            AgainstTheDarknessModRoll("notable_extra_lightning", 4.0),
        ),
    )
    chase_hotw = HeartOfTheWellJewel(
        socket_nid=s3,
        prefixes=(
            HeartOfTheWellModRoll("extra_lightning", 15.0),
            HeartOfTheWellModRoll("skill_speed", 8.0),
        ),
        suffixes=(
            HeartOfTheWellModRoll("crit_chance", 8.0),
            HeartOfTheWellModRoll("crit_damage_bonus", 12.0),
        ),
    )
    chase_tl_diamond = TimeLostJewel(
        base_type="Diamond",
        socket_nid=s0,
        radius_tier="large",
        small_effect_pct=24.0,
        notable_effect_pct=24.0,
        notable_grants=(TimeLostGrant("attack_speed", 2.0, "prefix", "notable"),),
    )

    for j in (chase_prism, chase_cm_massive, chase_atd, chase_hotw, chase_tl_diamond):
        assert not is_jewel_legal_for_tier(j, "early", geom=geom), f"{j} should be rejected in early"
        assert not is_jewel_legal_for_tier(j, "mid", geom=geom), f"{j} should be rejected in mid"
        assert is_jewel_legal_for_tier(j, "chase", geom=geom), f"{j} should be allowed in chase"

    # +3 meta Prism of Belief specifically fits Late & Chase
    assert is_jewel_legal_for_tier(chase_prism, "late", geom=geom)


def test_validate_jewel_loadout_limit_1_sockets_and_total_cap(geom: PassiveTreeGeometry):
    sockets = sorted(geom.regular_jewel_sockets, key=int)
    s0, s1, s2 = sockets[:3]
    allocated = {s0, s1, s2}

    # 1. Valid Early loadout (2 cheap jewels totaling <= 4.0 Div)
    fn_ok = FromNothingJewel(keystone_name="Oasis", socket_nid=s0)
    cm_ok = ControlledMetamorphosisJewel(ring_name="very_small", socket_nid=s1, all_ele_res_penalty=-18.0)
    rare_ok = StandardRareJewel(
        base_type="Emerald",
        socket_nid=s2,
        mods=(
            RareJewelMod("attack_speed", 5.0, "suffix", 0.5),
            RareJewelMod("crit_chance", 12.0, "suffix", 0.5),
            RareJewelMod("inc_damage", 14.0, "prefix", 0.5),
        ),
    )
    res_ok = validate_jewel_loadout([fn_ok, cm_ok, rare_ok], "early", allocated, geom)
    assert res_ok.valid, f"Unexpected errors: {res_ok.errors}"
    assert res_ok.total_price_div <= 4.0

    # 2. Limit: 1 violation (two From Nothing jewels in distinct sockets)
    fn_dup = FromNothingJewel(keystone_name="Bulwark", socket_nid=s1)
    res_lim = validate_jewel_loadout([fn_ok, fn_dup], "early", allocated, geom)
    assert not res_lim.valid
    assert any("Limit: 1" in e for e in res_lim.errors)

    # 3. Multiple Time-Lost jewels ARE allowed (no Limit: 1)
    tl_a = TimeLostJewel(base_type="Emerald", socket_nid=s0, radius_tier="small")
    tl_b = TimeLostJewel(base_type="Ruby", socket_nid=s1, radius_tier="small")
    res_tl = validate_jewel_loadout([tl_a, tl_b], "early", allocated, geom)
    assert res_tl.valid, f"Multiple Time-Lost jewels should be allowed: {res_tl.errors}"

    # 4. Duplicate socket occupied by two jewels MUST fail
    tl_same_sock = TimeLostJewel(base_type="Sapphire", socket_nid=s0, radius_tier="small")
    res_sock = validate_jewel_loadout([tl_a, tl_same_sock], "early", allocated, geom)
    assert not res_sock.valid
    assert any("Duplicate jewel socket" in e for e in res_sock.errors)

    # 5. Total budget cap violation (3 jewels each <= 2.0 Div individually, sum > 4.0 Div)
    fn_cb = FromNothingJewel(
        keystone_name="Oasis",
        socket_nid=s0,
        corrupt_implicit=CorruptImplicit("fire_res", 9.0),  # ~1.9 Div
    )
    cm_b = ControlledMetamorphosisJewel(
        ring_name="medium_small",
        socket_nid=s1,
        all_ele_res_penalty=-16.0,  # ~1.47 Div
    )
    mega_b = MegalomaniacJewel(
        notables=("Pure Power", min(geom.anointable_notable_names)),
        socket_nid=s2,  # ~1.8 Div
    )
    assert is_jewel_legal_for_tier(fn_cb, "early", geom=geom)
    assert is_jewel_legal_for_tier(cm_b, "early", geom=geom)
    assert is_jewel_legal_for_tier(mega_b, "early", geom=geom)
    res_total_cap = validate_jewel_loadout([fn_cb, cm_b, mega_b], "early", allocated, geom)
    assert not res_total_cap.valid
    assert any("total cap" in e for e in res_total_cap.errors)
