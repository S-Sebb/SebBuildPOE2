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
    DEFAULT_META_NOTABLES,
    DEFAULT_META_SKILLS,
    FLESH_CRUCIBLE_PENALTIES,
    GRAND_TIME_LOST_SMALL_EFFECT_PENALTY_PCT,
    HEART_OF_THE_WELL_PREFIXES,
    HEART_OF_THE_WELL_SUFFIXES,
    JEWEL_DISTANCE_MULTIPLIER_1_0,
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
    canonicalize_poe2_skill_name,
    estimate_jewel_price_div,
    evaluate_against_the_darkness,
    evaluate_heart_of_the_well,
    evaluate_megalomaniac,
    evaluate_time_lost_effects,
    get_default_geometry,
    get_poe2_active_skills,
    get_time_lost_mod_specs,
    is_jewel_legal_for_tier,
    load_time_lost_mod_pool,
    scale_time_lost_stat_value,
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

    atd_txt = (P.POE2DB_DIR / "Against_the_Darkness.txt").read_text(encoding="utf-8")
    assert "6\n—\n8" in atd_txt or "+6-8 to Spirit" in atd_txt
    cm_txt = (P.POE2DB_DIR / "Controlled_Metamorphosis.txt").read_text(encoding="utf-8")
    assert "Controlled Metamorphosis no longer has" in cm_txt
    hotw_txt = (P.POE2DB_DIR / "Heart_of_the_Well.txt").read_text(encoding="utf-8")
    assert "Heart of the Well Modifiers /73" in hotw_txt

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

        # Normalized grant spec parser must parse every non-radius/non-effect entry cleanly
        main_specs = get_time_lost_mod_specs(base, desecrated_only=False)
        desc_specs = get_time_lost_mod_specs(base, desecrated_only=True)
        assert len(main_specs) == len(main_mods) - 4
        assert len(desc_specs) == 12


def test_mod_pool_cardinalities_and_meta_notables_match_poe2_1_0(geom: PassiveTreeGeometry):
    assert len(AGAINST_THE_DARKNESS_MODS) == 21
    assert len(HEART_OF_THE_WELL_PREFIXES) == 35
    assert len(HEART_OF_THE_WELL_SUFFIXES) == 38
    assert len(FLESH_CRUCIBLE_PENALTIES) == 6
    assert len(CONTROLLED_METAMORPHOSIS_BASE_RINGS) == 8
    assert len(CIRCLE_BASE_RADII) == 4
    assert JEWEL_DISTANCE_MULTIPLIER_1_0 == pytest.approx(0.84)
    assert CIRCLE_EFFECTIVE_RADII["small"] == pytest.approx((0.0, 840.0))
    assert CIRCLE_EFFECTIVE_RADII["medium"] == pytest.approx((0.0, 966.0))
    assert CIRCLE_EFFECTIVE_RADII["large"] == pytest.approx((0.0, 1092.0))
    assert CIRCLE_EFFECTIVE_RADII["very_large"] == pytest.approx((0.0, 1260.0))
    assert CONTROLLED_METAMORPHOSIS_EFFECTIVE_RINGS["very_small"] == pytest.approx((546.0, 798.0))
    assert CONTROLLED_METAMORPHOSIS_EFFECTIVE_RINGS["very_large"] == pytest.approx((1386.0, 1638.0))
    assert CONTROLLED_METAMORPHOSIS_EFFECTIVE_RINGS["massive"] == pytest.approx((1512.0, 1764.0))

    # Every default meta notable & skill must exist in committed PoE2 1.0 data
    assert DEFAULT_META_NOTABLES <= geom.anointable_notable_names
    assert DEFAULT_META_NOTABLES.isdisjoint(geom.ambiguous_anointable_notable_names)
    active_skills = get_poe2_active_skills()
    assert len(active_skills) >= 240
    assert DEFAULT_META_SKILLS <= active_skills


# ---------------------------------------------------------------------------
# 2. Exact PoE2 1.0 Passive-Tree (x, y) Geometry & unlockConstraint Enforcement
# ---------------------------------------------------------------------------


def test_geometry_node_classifications_match_tree_1_0(geom: PassiveTreeGeometry):
    assert len(geom.regular_jewel_sockets) == 66
    assert len(geom.keystones) == 38
    assert len(geom.anointable_notables) == 958
    assert len(geom.blighted_notables) == 17
    assert len(geom.constrained_nodes) == 225

    for asc_id in ASCENDANCY_SOCKET_IDS:
        assert asc_id not in geom.regular_jewel_sockets
        assert not geom.is_regular_jewel_socket(asc_id)


def test_0_84_multiplier_matches_ggg_keystones_in_radius_medium_966_both_directions(geom: PassiveTreeGeometry):
    """
    Verify both directions of PoE2 1.0 Medium radius (1150 * 0.84 = 966.0) against GGG's `keystonesInRadius`:
    1. Every keystone GGG lists is <= 966.0 (0 false negatives) with observed max distance ~964.66 near 966.0.
    2. No keystone strictly outside 966.0 ever appears in GGG's `keystonesInRadius` (min outside > 966.0).
    3. Overlapping keystones <= 966.0 that GGG drops are recovered by our exact Euclidean check.
    """
    checked = 0
    overlaps_recovered = 0
    max_ggg_dist = 0.0
    min_outside_dist = float("inf")

    for nid, n in geom.nodes.items():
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

        ggg_set = {str(x) for x in n.get("keystonesInRadius", ())}
        calc_set = geom.keystones_in_circle(nid, "medium")

        assert ggg_set <= calc_set, f"Node {nid}: GGG keystonesInRadius {ggg_set} not subset of 966.0 {calc_set}"
        for ks_id in ggg_set:
            d = geom.distance(nid, ks_id)
            assert d <= 966.0
            max_ggg_dist = max(max_ggg_dist, d)

        for extra_ks in calc_set - ggg_set:
            assert geom.distance(nid, extra_ks) <= 966.0
            overlaps_recovered += 1

        # Track closest keystone strictly outside 966.0 to confirm tight upper boundary
        if ggg_set:
            checked += 1
            for ks_id in geom.keystones:
                if ks_id not in calc_set:
                    d = geom.distance(nid, ks_id)
                    assert ks_id not in ggg_set
                    min_outside_dist = min(min_outside_dist, d)

    assert checked > 900
    assert overlaps_recovered > 0
    assert 960.0 < max_ggg_dist <= 966.0  # observed ~964.66
    assert min_outside_dist > 966.0


def test_unlock_constraint_excluded_by_default_and_allowed_when_unlocked(geom: PassiveTreeGeometry):
    """
    Regression test for P1 review finding: socket `344`, Small ring, node `40511`
    (which has `unlockConstraint: {"ascendancy": "Druid1", "nodes": [5571]}`).
    """
    assert "40511" in geom.constrained_nodes
    cm_jewel = ControlledMetamorphosisJewel(ring_name="small", socket_nid="344", all_ele_res_penalty=-14.0)

    # Default (no Oracle unlock): node 40511 MUST be excluded from ring and rejected by validation
    default_ring = geom.controlled_metamorphosis_allocatable("344", "small")
    assert "40511" not in default_ring
    rep_locked = geom.validate_disconnected_allocations({"344"}, ["40511"], [cm_jewel])
    assert not rep_locked.valid
    assert "40511" in rep_locked.illegal_nodes

    # Wrong ascendancy or missing prerequisite node 5571: STILL excluded
    assert "40511" not in geom.controlled_metamorphosis_allocatable("344", "small", ascendancy_id="Druid1")
    assert "40511" not in geom.controlled_metamorphosis_allocatable("344", "small", unlocked_nodes={"5571"})

    # Oracle Druid1 WITH node 5571 unlocked: node 40511 IS legally allocatable
    oracle_ring = geom.controlled_metamorphosis_allocatable(
        "344", "small", ascendancy_id="Druid1", unlocked_nodes={"5571"}
    )
    assert "40511" in oracle_ring
    rep_unlocked = geom.validate_disconnected_allocations(
        {"344"}, ["40511"], [cm_jewel], ascendancy_id="Druid1", unlocked_nodes={"5571"}
    )
    assert rep_unlocked.valid and rep_unlocked.passive_point_cost == 1

    # Explicit `eligible_nodes` (e.g. TreeGraph.eff_nodes) also permits node 40511
    elig_ring = geom.controlled_metamorphosis_allocatable("344", "small", eligible_nodes={"40511"})
    assert elig_ring == frozenset({"40511"})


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
            assert not n.get("unlockConstraint")
            assert n.get("classStartIndex") is None
            assert geom.distance(ks_nid, nid) <= 840.0 + 1e-9

    ci_nid = geom.resolve_keystone_nid("Chaos Inoculation")
    assert geom.from_nothing_allocatable(ci_nid) == geom.from_nothing_allocatable("Chaos Inoculation")


def test_controlled_metamorphosis_ring_boundaries_strict(geom: PassiveTreeGeometry):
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
            assert not n.get("unlockConstraint")

        inner_nodes = geom.nodes_in_annulus(socket_nid, 0.0, CONTROLLED_METAMORPHOSIS_BASE_RINGS[ring_name][0] - 1.0)
        assert inner_nodes.isdisjoint(ring_nodes)

    with pytest.raises(ValueError):
        geom.controlled_metamorphosis_allocatable("17788", "medium")


def test_validate_disconnected_allocations_blocks_outward_chaining_and_bad_ids(geom: PassiveTreeGeometry):
    socket_nid = next(sid for sid in sorted(geom.regular_jewel_sockets, key=int) if len(geom.adj[sid]) > 0)
    fn_jewel = FromNothingJewel(keystone_name="Resonance", socket_nid=socket_nid)
    fn_unlocked = geom.from_nothing_allocatable("Resonance")
    assert len(fn_unlocked) >= 2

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
    ok_report = geom.validate_disconnected_allocations(base_tree, [legal_node], [fn_jewel])
    assert ok_report.valid and ok_report.passive_point_cost == 1

    bad_report = geom.validate_disconnected_allocations(base_tree, [legal_node, chained_neighbor], [fn_jewel])
    assert not bad_report.valid
    assert chained_neighbor in bad_report.illegal_nodes
    assert chained_neighbor in bad_report.chained_nodes
    assert any("chaining" in e.lower() for e in bad_report.errors)

    # Non-numeric / unknown node ID must return structured error, never crash with ValueError
    non_num_report = geom.validate_disconnected_allocations(base_tree, ["bad"], [fn_jewel])
    assert not non_num_report.valid
    assert "bad" in non_num_report.illegal_nodes
    assert any("bad" in e for e in non_num_report.errors)

    # Overlapping node already in base_tree_nodes produces only the overlap error (no redundant 'not unlocked' error)
    overlap_report = geom.validate_disconnected_allocations(base_tree, [socket_nid], [fn_jewel])
    assert not overlap_report.valid
    assert len(overlap_report.errors) == 1
    assert "already present in base_tree_nodes" in overlap_report.errors[0]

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
# 3. All 8 Unique & Time-Lost Jewel Families Mechanics + PoE2DB Pool Validation
# ---------------------------------------------------------------------------


def test_time_lost_scaling_greater_grand_potency_supremacy_and_pool_validation(geom: PassiveTreeGeometry):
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

    # 1. Greater (Medium) with simultaneous of Potency (+20%) + of Supremacy (+24%) + verified Emerald prefix Acrimonious (2P/2S)
    greater_jewel = TimeLostJewel(
        base_type="Emerald",
        socket_nid=socket_nid,
        radius_tier="medium",
        small_effect_pct=20.0,
        notable_effect_pct=24.0,
        notable_grants=(
            TimeLostGrant(
                stat_key="ailment_magnitude",
                value=5.0,
                affix_type="prefix",
                target="notable",
                name="Acrimonious",
                mod_family="AilmentEffect",
            ),
        ),
    )
    assert greater_jewel.validate_affixes() == []
    assert greater_jewel.prefix_count == 2 and greater_jewel.suffix_count == 2
    ev_med = evaluate_time_lost_effects(greater_jewel, allocated, geom, dummy_stats)
    assert ev_med.small_count == 3 and ev_med.notable_count == 2
    assert ev_med.net_small_effect_pct == pytest.approx(20.0)
    assert ev_med.net_notable_effect_pct == pytest.approx(24.0)
    # Per-node truncation (`ModStore.lua:106-116`):
    # 3 smalls: trunc(10*1.20)-10 = +2 each (+6); 2 notables: trunc(30*1.24)-30 = trunc(37.2)-30 = +7 each (+14) -> +20
    assert ev_med.scaled_stat_deltas["inc_damage"] == pytest.approx(20.0)
    # 2 notables: trunc(20*1.24)-20 = trunc(24.8)-20 = +4 each -> +8
    assert ev_med.scaled_stat_deltas["crit_chance"] == pytest.approx(8.0)
    # Notable "also grant" scales with notable effect per node (`CalcSetup.lua:225-231, 394-406`):
    # 2 notables * trunc(5*1.24) = 2 * 6 = 12
    assert ev_med.grant_stat_deltas["ailment_magnitude"] == pytest.approx(12.0)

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
    # 3 smalls: trunc(10*0.75)-10 = trunc(7.5)-10 = -3 each (-9); 2 notables: trunc(30*1.20)-30 = +6 each (+12) -> +3
    assert ev_grand_0.scaled_stat_deltas["inc_damage"] == pytest.approx(3.0)

    grand_with_potency = TimeLostJewel(
        base_type="Diamond",
        socket_nid=socket_nid,
        radius_tier="large",
        small_effect_pct=24.0,
        notable_effect_pct=24.0,
    )
    assert grand_with_potency.net_small_effect_pct == pytest.approx(-1.0)
    assert grand_with_potency.net_notable_effect_pct == pytest.approx(24.0)

    # 3. Standard 2P/2S vs Liquid Contempt 3P/1S legality using real Ruby mods (Armoured + Clashing)
    armoured = TimeLostGrant(
        stat_key="armour",
        value=2.0,
        affix_type="prefix",
        target="small",
        name="Armoured",
        mod_family="IncreasedPhysicalDamageReductionRatingPercent",
    )
    clashing = TimeLostGrant(
        stat_key="melee_dmg",
        value=2.0,
        affix_type="prefix",
        target="small",
        name="Clashing",
        mod_family="MeleeDamage",
    )
    three_prefix_no_fracture = TimeLostJewel(
        base_type="Ruby",
        socket_nid=socket_nid,
        radius_tier="medium",
        small_effect_pct=20.0,
        small_grants=(armoured, clashing),
        has_liquid_contempt_fracture=False,
    )
    assert three_prefix_no_fracture.validate_affixes() != []

    three_prefix_fractured = TimeLostJewel(
        base_type="Ruby",
        socket_nid=socket_nid,
        radius_tier="medium",
        small_effect_pct=20.0,
        small_grants=(armoured, clashing),
        has_liquid_contempt_fracture=True,
    )
    assert three_prefix_fractured.validate_affixes() == []


def test_time_lost_per_node_scaling_grants_rounding_negative_fractional_and_chase_58953(geom: PassiveTreeGeometry):
    """Verify PoB2 `CalcSetup.lua:225-231, 394-406` & `ModStore.lua:106-116` per-node scaling semantics."""
    # 1. Direct unit checks on `scale_time_lost_stat_value` (integer, negative, fractional, high-precision, zero-clamp)
    assert scale_time_lost_stat_value(8.0, 1.22, stat_key="inc_crit_dmg") == pytest.approx(9.0)
    assert scale_time_lost_stat_value(1.0, 1.22, stat_key="max_rage") == pytest.approx(1.0)
    assert scale_time_lost_stat_value(10.0, 1.20, stat_key="inc_damage") == pytest.approx(
        12.0
    )  # IEEE-754 boundary safe
    assert scale_time_lost_stat_value(6.0, 0.75, stat_key="inc_aoe") == pytest.approx(4.0)
    # Negative integer stats truncate TOWARD ZERO (matching Lua math.modf, NOT math.floor)
    assert scale_time_lost_stat_value(-5.0, 1.22, stat_key="attack_speed") == pytest.approx(-6.0)
    assert scale_time_lost_stat_value(-5.0, 0.75, stat_key="attack_speed") == pytest.approx(-3.0)
    # High-precision regen % (2 decimals, Data.lua:500) & flat regen (1 decimal, Data.lua:512) & fractional stats
    assert scale_time_lost_stat_value(0.5, 1.22, stat_key="life_regen_pct") == pytest.approx(0.61)
    assert scale_time_lost_stat_value(1.0, 1.22, stat_key="life_regen_pct") == pytest.approx(1.22)
    assert scale_time_lost_stat_value(0.5, 0.75, stat_key="life_regen_pct") == pytest.approx(0.37)
    assert scale_time_lost_stat_value(1.0, 1.22, stat_key="rage_regen_s") == pytest.approx(1.2)
    assert scale_time_lost_stat_value(0.5, 1.22, stat_key="glory_per_s_rare_unique") == pytest.approx(0.6)
    # High-precision negative values floor (`ModStore.lua:110`: floor(-0.5 * 1.22 * 10) / 10 = -0.7)
    assert scale_time_lost_stat_value(-0.5, 1.22, stat_key="some_frac") == pytest.approx(-0.7)
    # Unlisted fractional modifiers use `data.defaultHighPrecision = 1` (`Data.lua:491`, `ModStore.lua:107`)
    assert scale_time_lost_stat_value(0.125, 1.20, stat_key="es_per_helm_armour") == pytest.approx(0.1)
    assert scale_time_lost_stat_value(10.0, -0.5, stat_key="inc_damage") == pytest.approx(0.0)

    # 2. Exact MAA Chase Grand Time-Lost Ruby @ socket 58953 (4 notables, 3 smalls, +22% notable effect, -25% small effect)
    alloc_58953 = {"58953", "10474", "48121", "62216", "26070", "50562", "52348", "64443"}
    native_58953 = {
        "10474": {"inc_aoe": 6.0},
        "48121": {},
        "62216": {"inc_empowered": 16.0},
        "26070": {"inc_empowered": 30.0},
        "50562": {"inc_crit_dmg": 35.0, "mana_cost_inc": 10.0, "str": 15.0},
        "52348": {},
        "64443": {"inc_area_dmg": 25.0},
    }
    chase_tl = TimeLostJewel(
        base_type="Ruby",
        socket_nid="58953",
        radius_tier="large",
        small_effect_pct=0.0,
        notable_effect_pct=22.0,
        notable_grants=(
            TimeLostGrant("max_rage", 1.0, "prefix", "notable", "Angry", "MaximumRage"),
            TimeLostGrant("inc_crit_dmg", 8.0, "suffix", "notable", "of Potency", "CriticalStrikeMultiplier"),
        ),
    )
    ev = evaluate_time_lost_effects(chase_tl, alloc_58953, geom, lambda nid: native_58953.get(nid, {}))
    assert ev.small_count == 3 and ev.notable_count == 4
    # 4 notables * trunc(8 * 1.22) = 36% CDB; 4 notables * trunc(1 * 1.22) = 4 Max Rage
    assert ev.grant_stat_deltas["inc_crit_dmg"] == pytest.approx(36.0)
    assert ev.grant_stat_deltas["max_rage"] == pytest.approx(4.0)
    # Native per-node deltas: 50562 CDB +7, Str +3, Mana Cost +2; 64443 Area +5; 26070 Emp +6; 62216 Emp -4; 10474 AoE -2
    assert ev.scaled_stat_deltas["inc_crit_dmg"] == pytest.approx(7.0)
    assert ev.scaled_stat_deltas["str"] == pytest.approx(3.0)
    assert ev.scaled_stat_deltas["mana_cost_inc"] == pytest.approx(2.0)
    assert ev.scaled_stat_deltas["inc_area_dmg"] == pytest.approx(5.0)
    assert ev.scaled_stat_deltas["inc_empowered"] == pytest.approx(2.0)
    assert ev.scaled_stat_deltas["inc_aoe"] == pytest.approx(-2.0)
    assert ev.total_stat_deltas["inc_crit_dmg"] == pytest.approx(43.0)

    # 3. Small grant + desecrated grant + negative/fractional native stats under Grand (-25% small) & +22% notable
    mix_tl = TimeLostJewel(
        base_type="Ruby",
        socket_nid="58953",
        radius_tier="large",
        small_effect_pct=0.0,
        notable_effect_pct=22.0,
        small_grants=(TimeLostGrant("inc_melee", 2.0, "prefix", "small", "Clashing", "MeleeDamage"),),
        desecrated_mod=TimeLostGrant("inc_armour", 5.0, "suffix", "notable", "Lightless", "AbyssRadiusJewelMod"),
    )
    mix_stats = {
        "10474": {"attack_speed": -5.0, "life_regen_pct": 0.5},
        "50562": {"attack_speed": -5.0, "life_regen_pct": 0.5},
    }
    ev_mix = evaluate_time_lost_effects(mix_tl, {"58953", "10474", "50562"}, geom, lambda nid: mix_stats.get(nid, {}))
    # Small grant 2 * 0.75 = 1.5 -> trunc to 1 per small; desecrated notable grant 5 * 1.22 = 6.1 -> trunc to 6 per notable
    assert ev_mix.grant_stat_deltas["inc_melee"] == pytest.approx(1.0)
    assert ev_mix.grant_stat_deltas["inc_armour"] == pytest.approx(6.0)
    # Negative integer: small (-3 - (-5) = +2) + notable (-6 - (-5) = -1) = +1.0
    assert ev_mix.scaled_stat_deltas["attack_speed"] == pytest.approx(1.0)
    # Fractional high-precision life_regen_pct: small (0.37 - 0.50 = -0.13) + notable (0.61 - 0.50 = +0.11) = -0.02
    assert ev_mix.scaled_stat_deltas["life_regen_pct"] == pytest.approx(-0.02)


def test_time_lost_rejects_forged_out_of_range_wrong_slot_and_duplicate_family_grants(geom: PassiveTreeGeometry):
    sid = next(iter(sorted(geom.regular_jewel_sockets, key=int)))

    # 1. Forged grant with no mod_family / name
    forged = TimeLostJewel(
        base_type="Emerald",
        socket_nid=sid,
        notable_grants=(TimeLostGrant("fake_stat", 99.0, "prefix", "notable"),),
    )
    assert forged.validate_affixes() != []

    # 2. Wrong affix slot: `of Alacrity` (IncreasedAttackSpeed) is a SUFFIX, not a PREFIX!
    wrong_slot = TimeLostJewel(
        base_type="Emerald",
        socket_nid=sid,
        notable_grants=(
            TimeLostGrant(
                "attack_speed", 2.0, "prefix", "notable", name="of Alacrity", mod_family="IncreasedAttackSpeed"
            ),
        ),
    )
    assert any("affix_type" in e for e in wrong_slot.validate_affixes())

    # Valid suffix `of Alacrity` passes
    valid_alacrity = TimeLostJewel(
        base_type="Emerald",
        socket_nid=sid,
        notable_grants=(
            TimeLostGrant(
                "attack_speed", 2.0, "suffix", "notable", name="of Alacrity", mod_family="IncreasedAttackSpeed"
            ),
        ),
    )
    assert valid_alacrity.validate_affixes() == []

    # 3. Wrong target: `Combat` (AttackDamage) targets SMALL passives (1-2%), NOT notables!
    wrong_target = TimeLostJewel(
        base_type="Emerald",
        socket_nid=sid,
        notable_grants=(
            TimeLostGrant("attack_damage", 2.0, "prefix", "notable", name="Combat", mod_family="AttackDamage"),
        ),
    )
    assert any("target" in e for e in wrong_target.validate_affixes())

    # 4. Out-of-range value: `Combat` is (1-2)%, so 4.0% MUST fail
    out_of_range = TimeLostJewel(
        base_type="Emerald",
        socket_nid=sid,
        small_grants=(
            TimeLostGrant("attack_damage", 4.0, "prefix", "small", name="Combat", mod_family="AttackDamage"),
        ),
    )
    assert any("outside PoE2DB 1.0 range" in e for e in out_of_range.validate_affixes())

    # 5. Duplicate mod family conflict (two SpecificWeaponDamage mods on Diamond)
    dup_fam = TimeLostJewel(
        base_type="Diamond",
        socket_nid=sid,
        small_grants=(
            TimeLostGrant("bow_dmg", 2.0, "prefix", "small", name="Perforating", mod_family="SpecificWeaponDamage"),
            TimeLostGrant("dagger_dmg", 2.0, "prefix", "small", name="Lethal", mod_family="SpecificWeaponDamage"),
        ),
    )
    assert any("Duplicate Time-Lost mod family" in e for e in dup_fam.validate_affixes())

    # 6. Desecrated mod pool validation (valid Lightless with description_match vs non-desecrated vs ambiguous)
    valid_desc = TimeLostJewel(
        base_type="Emerald",
        socket_nid=sid,
        desecrated_mod=TimeLostGrant(
            stat_key="global_defences",
            value=3.0,
            affix_type="prefix",
            target="notable",
            name="Lightless",
            mod_family="AbyssRadiusJewelMod",
            description_match="Global Armour, Evasion and Energy Shield",
        ),
    )
    assert valid_desc.validate_affixes() == []

    ambiguous_desc = TimeLostJewel(
        base_type="Emerald",
        socket_nid=sid,
        desecrated_mod=TimeLostGrant(
            stat_key="global_defences",
            value=3.0,
            affix_type="prefix",
            target="notable",
            name="Lightless",
            mod_family="AbyssRadiusJewelMod",
        ),
    )
    assert any("ambiguously" in e for e in ambiguous_desc.validate_affixes())

    wrong_pool_desc = TimeLostJewel(
        base_type="Emerald",
        socket_nid=sid,
        desecrated_mod=TimeLostGrant(
            stat_key="attack_damage",
            value=2.0,
            affix_type="prefix",
            target="small",
            name="Combat",
            mod_family="AttackDamage",
        ),
    )
    assert wrong_pool_desc.validate_affixes() != []

    # 7. Require len(affix_matches) == 1 even when multiple mods share identical value range (Life vs Mana recoup)
    ambig_recoup = TimeLostJewel(
        base_type="Emerald",
        socket_nid=sid,
        desecrated_mod=TimeLostGrant(
            stat_key="life_recoup",
            value=1.0,
            affix_type="prefix",
            target="notable",
            name="Lightless",
            mod_family="AbyssRadiusJewelMod",
            description_match="Recouped",
        ),
    )
    assert any("ambiguously" in e for e in ambig_recoup.validate_affixes())

    # 8. Bind stat_key strictly to resolved PoE2DB mod (forged stat_key on real mod MUST be rejected!)
    forged_spirit_on_armoured = TimeLostJewel(
        base_type="Ruby",
        socket_nid=sid,
        small_grants=(TimeLostGrant("spirit", 3.0, "prefix", "small", name="Armoured"),),
    )
    assert any("does not match resolved PoE2DB mod" in e for e in forged_spirit_on_armoured.validate_affixes())

    mismatched_recoup_key = TimeLostJewel(
        base_type="Emerald",
        socket_nid=sid,
        desecrated_mod=TimeLostGrant(
            stat_key="mana_recoup",
            value=1.0,
            affix_type="prefix",
            target="notable",
            name="Lightless",
            mod_family="AbyssRadiusJewelMod",
            description_match="Recouped as Life",
        ),
    )
    assert any("does not match resolved PoE2DB mod" in e for e in mismatched_recoup_key.validate_affixes())

    exact_life_recoup = TimeLostJewel(
        base_type="Emerald",
        socket_nid=sid,
        desecrated_mod=TimeLostGrant(
            stat_key="life_recoup",
            value=1.0,
            affix_type="prefix",
            target="notable",
            name="Lightless",
            mod_family="AbyssRadiusJewelMod",
            description_match="Recouped as Life",
        ),
    )
    assert exact_life_recoup.validate_affixes() == []


def test_corrupted_drop_jewels_reject_vaal_corrupt_implicit(geom: PassiveTreeGeometry):
    sid = next(iter(sorted(geom.regular_jewel_sockets, key=int)))
    imp = CorruptImplicit("fire_res", 8.0)

    # Jewels that drop already Corrupted in PoE2 1.0 MUST reject corrupt_implicit
    corrupted_drops = [
        FromNothingJewel(keystone_name="Oasis", socket_nid=sid, corrupt_implicit=imp),
        PrismOfBeliefJewel(skill_name="Spark", level_bonus=2, socket_nid=sid, corrupt_implicit=imp),
        FleshCrucibleJewel(
            keystone_name="Oasis", penalty_type="less_mana", penalty_pct=15.0, socket_nid=sid, corrupt_implicit=imp
        ),
        MegalomaniacJewel(notables=("Pure Power", "Wild Storm"), socket_nid=sid, corrupt_implicit=imp),
    ]
    for j in corrupted_drops:
        errs = validate_jewel_mechanics(j, geom)
        assert any("drops already Corrupted" in e for e in errs), f"Expected Corrupted rejection for {j}"

    # Uncorrupted drops CAN legally receive a Vaal Orb corrupt_implicit
    uncorrupted_drops = [
        ControlledMetamorphosisJewel(
            ring_name="small", socket_nid=sid, all_ele_res_penalty=-16.0, corrupt_implicit=imp
        ),
        AgainstTheDarknessJewel(
            socket_nid=sid,
            mods=(AgainstTheDarknessModRoll("notable_spirit", 7.0), AgainstTheDarknessModRoll("small_flat_life", 8.0)),
            corrupt_implicit=imp,
        ),
        HeartOfTheWellJewel(
            socket_nid=sid,
            prefixes=(HeartOfTheWellModRoll("extra_cold", 12.0), HeartOfTheWellModRoll("skill_speed", 6.0)),
            suffixes=(HeartOfTheWellModRoll("crit_chance", 6.0), HeartOfTheWellModRoll("attack_speed", 2.0)),
            corrupt_implicit=imp,
        ),
        TimeLostJewel(base_type="Emerald", socket_nid=sid, corrupt_implicit=imp),
        StandardRareJewel(base_type="Emerald", socket_nid=sid, corrupt_implicit=imp),
    ]
    for j in uncorrupted_drops:
        assert validate_jewel_mechanics(j, geom) == [], f"Unexpected error on {j}"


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

    cm_legacy = ControlledMetamorphosisJewel(
        ring_name="medium", socket_nid=sid, all_ele_res_penalty=-10.0, chaos_res_penalty=-10.0
    )
    assert validate_jewel_mechanics(cm_legacy, geom) != []

    cm_bad = ControlledMetamorphosisJewel(ring_name="medium", socket_nid=sid, all_ele_res_penalty=-3.0)
    assert validate_jewel_mechanics(cm_bad, geom) != []


def test_megalomaniac_anointable_only_disambiguation_and_deduplication(geom: PassiveTreeGeometry):
    sid = next(iter(sorted(geom.regular_jewel_sockets, key=int)))
    unambiguous = sorted(geom.anointable_notable_names - geom.ambiguous_anointable_notable_names)[:3]
    mega = MegalomaniacJewel(notables=tuple(unambiguous), socket_nid=sid)
    assert validate_jewel_mechanics(mega, geom) == []

    # Deduplicates against tree-allocated notable AND amulet anoint by canonical node ID
    n0_id = geom.resolve_anointable_notable_nid(unambiguous[0])
    ev = evaluate_megalomaniac(mega, {sid, n0_id}, geom, amulet_anoint=unambiguous[1])
    assert ev.newly_granted_notables == (unambiguous[2],)
    assert set(ev.duplicate_notables) == {unambiguous[0], unambiguous[1]}

    # Ambiguous duplicate display names (`Devastation`, `Strike True`) MUST be rejected when bare
    ambig_mega = MegalomaniacJewel(notables=("Devastation", "Pure Power"), socket_nid=sid)
    assert any("Ambiguous" in e for e in validate_jewel_mechanics(ambig_mega, geom))

    # Disambiguated by explicit node ID (`1155` vs `48006` for Devastation) PASSES and deduplicates by node ID!
    disambig_mega = MegalomaniacJewel(notables=("1155", "48006"), socket_nid=sid)
    assert validate_jewel_mechanics(disambig_mega, geom) == []
    ev_dup_name = evaluate_megalomaniac(disambig_mega, {sid, "1155"}, geom)
    assert ev_dup_name.newly_granted_nids == ("48006",)
    assert ev_dup_name.duplicate_nids == ("1155",)

    # Same notable specified once by name and once by its node ID MUST be caught as duplicate
    pp_nid = geom.resolve_anointable_notable_nid("Pure Power")
    dup_by_id = MegalomaniacJewel(notables=("Pure Power", pp_nid), socket_nid=sid)
    assert any("duplicate" in e.lower() for e in validate_jewel_mechanics(dup_by_id, geom))

    # effective_notables resolves canonical node IDs (allocated "Pure Power" deduplicates against pp_nid)
    mega_by_id = MegalomaniacJewel(notables=(pp_nid, "Wild Storm"), socket_nid=sid)
    assert mega_by_id.effective_notables({"Pure Power"}, geom=geom) == ("Wild Storm",)

    # Pricing resolves notable node IDs so duplicate-name nodes (1155 vs 48006) never collide
    p_dev_1155 = estimate_jewel_price_div(
        MegalomaniacJewel(("1155", "Wild Storm"), sid),
        geom=geom,
        meta_notables={"1155", "Wild Storm"},
    )
    p_dev_48006 = estimate_jewel_price_div(
        MegalomaniacJewel(("48006", "Wild Storm"), sid),
        geom=geom,
        meta_notables={"1155", "Wild Storm"},
    )
    assert p_dev_1155 == 38.0 and p_dev_48006 == 1.8

    # Non-anointable starting-area notable (no recipe) must be rejected
    non_anoint_name = next(
        str(n["name"])
        for n in geom.nodes.values()
        if n.get("isNotable") is True
        and not n.get("ascendancyId")
        and not n.get("recipe")
        and str(n.get("name", "")) not in geom.anointable_notable_names
    )
    bad_mega = MegalomaniacJewel(notables=(unambiguous[0], non_anoint_name), socket_nid=sid)
    assert validate_jewel_mechanics(bad_mega, geom) != []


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
    assert ev.small_count == 2 and ev.notable_count == 1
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


def test_heart_of_the_well_evaluation_and_complete_2p_2s_split(geom: PassiveTreeGeometry):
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
    assert evaluate_heart_of_the_well(hotw) == {
        "extra_lightning": 15.0,
        "skill_speed": 8.0,
        "crit_chance": 8.0,
        "crit_damage_bonus": 12.0,
    }

    # Incomplete splits (1P+0S, 2P+1S, 1P+2S) MUST be rejected per Heart_of_the_Well.txt
    for incomplete in (
        HeartOfTheWellJewel(socket_nid=sid, prefixes=(HeartOfTheWellModRoll("extra_cold", 12.0),)),
        HeartOfTheWellJewel(
            socket_nid=sid,
            prefixes=(HeartOfTheWellModRoll("extra_cold", 12.0), HeartOfTheWellModRoll("skill_speed", 6.0)),
            suffixes=(HeartOfTheWellModRoll("crit_chance", 6.0),),
        ),
        HeartOfTheWellJewel(
            socket_nid=sid,
            prefixes=(HeartOfTheWellModRoll("extra_cold", 12.0),),
            suffixes=(HeartOfTheWellModRoll("crit_chance", 6.0), HeartOfTheWellModRoll("attack_speed", 2.0)),
        ),
    ):
        assert validate_jewel_mechanics(incomplete, geom) != []


def test_prism_of_belief_skill_validation_and_canonical_pricing(geom: PassiveTreeGeometry):
    sid = next(iter(sorted(geom.regular_jewel_sockets, key=int)))

    # Valid PoE2 1.0 skills (both Prism_of_Belief.txt and 1.0 Dagger/Sword gems) pass
    for skill in ("Lightning Arrow", "lightning arrow", "Whirling Blades", "Cyclone"):
        pob = PrismOfBeliefJewel(skill_name=skill, level_bonus=3, socket_nid=sid)
        assert validate_jewel_mechanics(pob, geom) == []
    assert canonicalize_poe2_skill_name("lightning arrow") == "Lightning Arrow"

    # Lowercase meta skill cannot bypass meta-skill pricing
    p_upper = estimate_jewel_price_div(PrismOfBeliefJewel("Lightning Arrow", 3, sid), geom=geom)
    p_lower = estimate_jewel_price_div(PrismOfBeliefJewel("lightning arrow", 3, sid), geom=geom)
    assert p_upper == p_lower == 68.0

    # Fabricated skill name MUST be rejected by mechanics validation & tier legality
    fake_pob = PrismOfBeliefJewel(skill_name="Super Fake Laser", level_bonus=3, socket_nid=sid)
    assert validate_jewel_mechanics(fake_pob, geom) != []
    assert not is_jewel_legal_for_tier(fake_pob, "chase", geom=geom)


def test_keystone_canonicalization_in_pricing(geom: PassiveTreeGeometry):
    sid = next(iter(sorted(geom.regular_jewel_sockets, key=int)))
    res_nid = geom.resolve_keystone_nid("Resonance")

    # From Nothing: canonical name, lowercase, and numeric node ID MUST produce identical price
    p_exact = estimate_jewel_price_div(FromNothingJewel("Resonance", sid), geom=geom)
    p_lower = estimate_jewel_price_div(FromNothingJewel("resonance", sid), geom=geom)
    p_nid = estimate_jewel_price_div(FromNothingJewel(res_nid, sid), geom=geom)
    assert p_exact == p_lower == p_nid == 85.0

    # Custom `meta_keystones` / `ultra_meta_keystones` properly elevate an off-meta keystone (including lowercase)
    oasis_fn = FromNothingJewel("oasis", sid)
    assert estimate_jewel_price_div(oasis_fn, geom=geom) == 1.0
    assert estimate_jewel_price_div(oasis_fn, geom=geom, meta_keystones={"oasis"}) == 48.0
    assert estimate_jewel_price_div(oasis_fn, geom=geom, ultra_meta_keystones={"Oasis"}) == 85.0

    # Flesh Crucible: case-insensitive & numeric ID canonicalize identically AND trigger universal dump-stat synergy
    bm_nid = geom.resolve_keystone_nid("Blood Magic")
    fc_exact = FleshCrucibleJewel("Blood Magic", "less_mana", 10.0, sid)
    fc_lower = FleshCrucibleJewel("blood magic", "less_mana", 10.0, sid)
    fc_nid = FleshCrucibleJewel(bm_nid, "less_mana", 10.0, sid)
    assert (
        estimate_jewel_price_div(fc_exact, geom=geom)
        == estimate_jewel_price_div(fc_lower, geom=geom)
        == estimate_jewel_price_div(fc_nid, geom=geom)
        > 80.0
    )


def test_flesh_crucible_dump_stat_arbitrage_pricing(geom: PassiveTreeGeometry):
    sid = next(iter(sorted(geom.regular_jewel_sockets, key=int)))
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
# 4. Price-Evaluated Tier Gating, Structured Errors & Loadout Enforcement
# ---------------------------------------------------------------------------


def test_price_evaluated_tier_gating_early_mid_vs_late_chase(geom: PassiveTreeGeometry):
    sockets = sorted(geom.regular_jewel_sockets, key=int)
    s0, s1, s2, s3 = sockets[:4]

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
        small_grants=(
            TimeLostGrant("evasion", 2.0, "prefix", "small", name="Evasive", mod_family="EvasionRatingPercent"),
            TimeLostGrant("attack_damage", 2.0, "prefix", "small", name="Combat", mod_family="AttackDamage"),
        ),
    )
    unambiguous = sorted(geom.anointable_notable_names - geom.ambiguous_anointable_notable_names)
    cheap_mega = MegalomaniacJewel(notables=(unambiguous[0], unambiguous[1]), socket_nid=s3)

    for j in (cheap_fn, cheap_cm, budget_tl):
        assert validate_jewel_mechanics(j, geom) == [], f"Unexpected mechanics error on {j}"
        price = estimate_jewel_price_div(j)
        assert price <= 2.0, f"Expected budget jewel {j} <= 2.0 Div, got {price}"
        assert is_jewel_legal_for_tier(j, "early", geom=geom)
        assert is_jewel_legal_for_tier(j, "mid", geom=geom)

    # Exact-pair Megalomaniac is mechanically valid and priced <= 2.0 Div, but unobtainable without market evidence.
    assert validate_jewel_mechanics(cheap_mega, geom) == []
    assert estimate_jewel_price_div(cheap_mega) <= 2.0
    assert not is_jewel_legal_for_tier(cheap_mega, "early", geom=geom)
    assert is_jewel_legal_for_tier(cheap_mega, "early", geom=geom, enforce_obtainability=False)
    assert is_jewel_legal_for_tier(cheap_mega, "mid", geom=geom, enforce_obtainability=False)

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
        notable_grants=(
            TimeLostGrant("ailment_mag", 6.0, "prefix", "notable", name="Acrimonious", mod_family="AilmentEffect"),
        ),
    )

    for j in (chase_prism, chase_cm_massive, chase_atd, chase_hotw, chase_tl_diamond):
        assert validate_jewel_mechanics(j, geom) == [], f"Unexpected mechanics error on {j}"
        assert not is_jewel_legal_for_tier(j, "early", geom=geom), f"{j} should be rejected in early"
        assert not is_jewel_legal_for_tier(j, "mid", geom=geom), f"{j} should be rejected in mid"
        assert is_jewel_legal_for_tier(j, "chase", geom=geom), f"{j} should be allowed in chase"

    assert is_jewel_legal_for_tier(chase_prism, "late", geom=geom)


def test_validate_jewel_loadout_limit_1_sockets_total_cap_generators_and_no_crashes(geom: PassiveTreeGeometry):
    sockets = sorted(geom.regular_jewel_sockets, key=int)
    s0, s1, s2 = sockets[:3]
    allocated = {s0, s1, s2}

    # 1. Valid Early loadout (3 cheap jewels totaling <= 4.0 Div)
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

    # 2. Limit: 1 violation
    fn_dup = FromNothingJewel(keystone_name="Bulwark", socket_nid=s1)
    res_lim = validate_jewel_loadout([fn_ok, fn_dup], "early", allocated, geom)
    assert not res_lim.valid
    assert any("Limit: 1" in e for e in res_lim.errors)

    # 3. Multiple Time-Lost jewels ARE allowed
    tl_a = TimeLostJewel(base_type="Emerald", socket_nid=s0, radius_tier="small")
    tl_b = TimeLostJewel(base_type="Ruby", socket_nid=s1, radius_tier="small")
    res_tl = validate_jewel_loadout([tl_a, tl_b], "early", allocated, geom)
    assert res_tl.valid, f"Multiple Time-Lost jewels should be allowed: {res_tl.errors}"

    # 4. Duplicate socket occupied by two jewels MUST fail
    tl_same_sock = TimeLostJewel(base_type="Sapphire", socket_nid=s0, radius_tier="small")
    res_sock = validate_jewel_loadout([tl_a, tl_same_sock], "early", allocated, geom)
    assert not res_sock.valid
    assert any("Duplicate jewel socket" in e for e in res_sock.errors)

    # 5. Total budget cap violation (3 valid Early jewels each <= 2.0 Div, sum > 4.0 Div)
    cm_imp = ControlledMetamorphosisJewel(
        ring_name="small",
        socket_nid=s0,
        all_ele_res_penalty=-17.0,
        corrupt_implicit=CorruptImplicit("fire_res", 9.0),  # ~1.99 Div (valid uncorrupted drop)
    )
    tl_c = TimeLostJewel(
        base_type="Emerald",
        socket_nid=s1,
        radius_tier="small",
        small_effect_pct=16.0,
        small_grants=(
            TimeLostGrant("evasion", 2.0, "prefix", "small", name="Evasive", mod_family="EvasionRatingPercent"),
            TimeLostGrant("attack_damage", 2.0, "prefix", "small", name="Combat", mod_family="AttackDamage"),
        ),  # ~1.80 Div
    )
    unambiguous = sorted(geom.anointable_notable_names - geom.ambiguous_anointable_notable_names)
    mega_b = MegalomaniacJewel(notables=("Pure Power", unambiguous[0]), socket_nid=s2)  # 1.80 Div
    assert is_jewel_legal_for_tier(cm_imp, "early", geom=geom)
    assert is_jewel_legal_for_tier(tl_c, "early", geom=geom)
    assert not is_jewel_legal_for_tier(mega_b, "early", geom=geom)
    assert is_jewel_legal_for_tier(mega_b, "early", geom=geom, enforce_obtainability=False)
    res_total_cap = validate_jewel_loadout(
        [cm_imp, tl_c, mega_b], "early", allocated, geom, enforce_obtainability=False
    )
    assert not res_total_cap.valid
    assert any("total cap" in e for e in res_total_cap.errors)

    # 6. Structured error (never crash) on invalid radius_tier="huge"
    bad_tl = TimeLostJewel(base_type="Emerald", socket_nid=s0, radius_tier="huge")  # type: ignore[arg-type]
    res_bad_tl = validate_jewel_loadout([bad_tl], "early", allocated, geom)
    assert not res_bad_tl.valid
    assert any("radius_tier" in e for e in res_bad_tl.errors)

    # 7. Unknown tier handled consistently without crashing in BOTH APIs
    assert is_jewel_legal_for_tier(fn_ok, "uber", geom=geom) is False
    res_bad_tier = validate_jewel_loadout([fn_ok], "uber", allocated, geom)
    assert not res_bad_tier.valid
    assert any("Unknown endgame tier" in e for e in res_bad_tier.errors)

    # 8. Single-use generator arguments are materialized once and applied to EVERY jewel in the loadout
    fc_1 = FleshCrucibleJewel("Pain Attunement", "less_mana", 10.0, s1)
    fn_meta = FromNothingJewel("Oasis", s0)
    res_gen = validate_jewel_loadout(
        [fn_meta, fc_1],
        "chase",
        allocated,
        geom,
        meta_keystones=(k for k in ("Oasis", "Pain Attunement")),
        build_dump_stats=(s for s in ("less_mana",)),
    )
    assert res_gen.valid
    assert res_gen.per_jewel_prices[0] == 48.0  # Oasis elevated via generator
    assert res_gen.per_jewel_prices[1] > 100.0  # Pain Attunement + dump stat still saw generator on jewel #2!


def test_selectable_attribute_passives_excluded_from_smalls_but_geographically_reachable(
    geom: PassiveTreeGeometry,
):
    """PoE2 1.0 Keywords.txt:2708-2711 & PoB2 CalcSetup.lua:225-231, 394:
    Selectable Attribute passives (`isGenericAttribute`) are NOT Small Passive Skills,
    but remain geographically reachable by non-type-scoped radius mechanics (`From Nothing`,
    `Controlled Metamorphosis`) and distinct explicit Attribute-target grants.
    """
    # 1. Exact tree partition: 305 selectable attribute passives strictly disjoint from 3014 genuine smalls (PoE2 1.0.1)
    raw_attr_nids = {
        nid
        for nid, n in geom.nodes.items()
        if n.get("isGenericAttribute") is True and not n.get("ascendancyId") and nid in geom.coords
    }
    assert len(raw_attr_nids) == 305
    assert geom.all_attribute_passives == raw_attr_nids
    assert len(geom.all_small_passives) == 3014
    assert geom.all_small_passives.isdisjoint(geom.all_attribute_passives)
    assert geom.all_notable_passives.isdisjoint(geom.all_attribute_passives)
    for nid in raw_attr_nids:
        assert geom.is_attribute_passive(nid) is True
        assert geom.is_small_passive(nid) is False

    # 2. Geographic reachability intact for From Nothing & Controlled Metamorphosis & default nodes_in_circle
    fn_with_attr = next(
        ks_nid
        for ks_nid in sorted(geom.keystones, key=int)
        if geom.from_nothing_allocatable(ks_nid) & geom.all_attribute_passives
    )
    fn_pool = geom.from_nothing_allocatable(fn_with_attr)
    assert len(fn_pool & geom.all_attribute_passives) >= 1

    cm_sock = next(
        sid
        for sid in sorted(geom.regular_jewel_sockets, key=int)
        if geom.controlled_metamorphosis_allocatable(sid, "medium") & geom.all_attribute_passives
    )
    cm_pool = geom.controlled_metamorphosis_allocatable(cm_sock, "medium")
    assert len(cm_pool & geom.all_attribute_passives) >= 1

    # Default nodes_in_circle includes selectable attributes; small-only query excludes them; attribute-only isolates them
    all_in_med = geom.nodes_in_circle(cm_sock, "medium")
    small_only = geom.nodes_in_circle(cm_sock, "medium", include_small=True, include_notable=False)
    attr_only = geom.nodes_in_circle(
        cm_sock, "medium", include_small=False, include_attribute=True, include_notable=False
    )
    assert len(attr_only) >= 1
    assert attr_only <= all_in_med
    assert attr_only.isdisjoint(small_only)

    # 3. PoE2DB Time-Lost pool has ZERO attribute-targeted grants among all 387 specs;
    #    unsupported TimeLostGrant(target="attribute") and TimeLostJewel(attribute_grants=...) MUST be rejected.
    all_tl_specs = [
        spec
        for bt in ("Emerald", "Ruby", "Sapphire", "Diamond")
        for desc_only in (False, True)
        for spec in get_time_lost_mod_specs(bt, desecrated_only=desc_only)
    ]
    assert len(all_tl_specs) == 387
    assert {s.target for s in all_tl_specs} == {"small", "notable"}
    with pytest.raises(ValueError, match="Unsupported TimeLostGrant target"):
        TimeLostGrant("flat_str", 5.0, "suffix", "attribute", "Bad", "Bad")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        TimeLostJewel(base_type="Emerald", socket_nid=cm_sock, attribute_grants=())  # type: ignore[call-arg]

    # 4. Time-Lost & Against the Darkness strictly exclude selectable attribute nodes from small scaling/grants.
    socket_with_both = next(
        sid
        for sid in sorted(geom.regular_jewel_sockets, key=int)
        if (
            len(geom.nodes_in_circle(sid, "small", include_small=True, include_notable=False)) >= 2
            and len(
                geom.nodes_in_circle(sid, "small", include_small=False, include_attribute=True, include_notable=False)
            )
            >= 2
        )
    )
    gen_smalls = sorted(
        geom.nodes_in_circle(socket_with_both, "small", include_small=True, include_notable=False), key=int
    )[:2]
    attr_nodes = sorted(
        geom.nodes_in_circle(
            socket_with_both, "small", include_small=False, include_attribute=True, include_notable=False
        ),
        key=int,
    )[:2]
    allocated = {socket_with_both, *gen_smalls, *attr_nodes}

    def stat_fn(nid: str) -> dict[str, float]:
        if geom.is_attribute_passive(nid):
            return {"str": 5.0}
        return {"inc_damage": 10.0}

    tl = TimeLostJewel(
        base_type="Emerald",
        socket_nid=socket_with_both,
        radius_tier="small",
        small_effect_pct=20.0,
        small_grants=(TimeLostGrant("inc_attack", 2.0, "prefix", "small", "Combat", "AttackDamage"),),
    )
    ev_tl = evaluate_time_lost_effects(tl, allocated, geom, stat_fn)
    assert ev_tl.small_count == 2
    assert ev_tl.small_nodes == frozenset(gen_smalls)
    # Only the 2 genuine smalls get scaled (+2 each = +4) & small_grants (2 * trunc(2*1.2)=2 -> 4)
    assert "str" not in ev_tl.scaled_stat_deltas
    assert ev_tl.scaled_stat_deltas == {"inc_damage": 4.0}
    assert ev_tl.grant_stat_deltas == {"inc_attack": 4.0}

    # Against the Darkness strictly excludes selectable attribute passives from small_count
    atd = AgainstTheDarknessJewel(
        socket_nid=socket_with_both,
        mods=(AgainstTheDarknessModRoll("small_flat_life", 8.0),),
    )
    ev_atd = evaluate_against_the_darkness(atd, allocated, geom)
    assert ev_atd.small_count == 2
    assert ev_atd.small_nodes == frozenset(gen_smalls)
    assert ev_atd.stat_totals == {"flat_life": 16.0}


def test_time_lost_rounding_fractional_and_negative_effects_match_pob2(geom: PassiveTreeGeometry):
    """Confirm PoB2 `ModStore.lua:106-116` & `Data.lua:491-614` rounding rules:
    - Integer & INC rate stats (`mana_regen_pct` on real node 4970 in socket 344, `es_regen_pct`,
      negative integers) truncate toward zero (`m_modf(round(v * scale, 2))`).
    - True BASE high-precision stats (`life_regen_pct`, `life_degen_pct`, `mana_regen_pct_max`,
      `es_regen_pct_max`, flat `*regen`) and non-integer values **floor** at precision
      (`m_floor(v * scale * 10**p) / 10**p`), so `-0.5 * 0.75 = -0.375 -> -0.38` (NOT `-0.37`).
    """
    from sebbuild_poe2.core import tree_parser as tp
    from sebbuild_poe2.core.jewel_engine import scale_time_lost_stat_value

    # Positive scaling (+22%, scale=1.22): integer & INC rate stats truncate to integers
    assert scale_time_lost_stat_value(8.0, 1.22, stat_key="inc_crit_dmg") == 9.0
    assert scale_time_lost_stat_value(-5.0, 1.22, stat_key="move_speed") == -6.0
    assert scale_time_lost_stat_value(10.0, 1.22, stat_key="mana_regen_pct") == 12.0  # INC rate, NOT 12.2!
    assert scale_time_lost_stat_value(10.0, 1.22, stat_key="es_regen_pct") == 12.0  # INC rate, NOT 12.2!
    assert scale_time_lost_stat_value(0.15, 1.22, stat_key="life_regen_pct") == pytest.approx(0.18)
    assert scale_time_lost_stat_value(-0.5, 1.22, stat_key="life_degen_pct") == pytest.approx(-0.61)
    assert scale_time_lost_stat_value(0.1, 1.22, stat_key="flask_charges_gained") == pytest.approx(0.1)
    # Unlisted fractional modifiers use `data.defaultHighPrecision = 1` (`Data.lua:491`, `ModStore.lua:107`,
    # `ModParser.lua:5622` `LifeFlaskChargesGenerated`): 0.25 * 1.18 = 0.295 -> floor(2.95)/10 = 0.2 (NOT 0.29)!
    assert scale_time_lost_stat_value(0.25, 1.18, stat_key="flask_charges_gained") == pytest.approx(0.2)
    assert scale_time_lost_stat_value(0.25, 1.22, stat_key="flask_charges_gained") == pytest.approx(0.3)
    assert scale_time_lost_stat_value(1.0, 1.15, stat_key="life_regen_pct") == pytest.approx(1.15)  # no IEEE drift

    # Real tree check: socket 38296 + notable 26363 Weary Traveller ("Life Flasks gain 0.25 charges per Second")
    # at +18% notable effect -> effective 0.2 charges/s (delta = -0.05, NOT +0.04 / 0.29)!
    assert "26363" in geom.nodes_in_circle("38296", "small")
    tl_38296 = TimeLostJewel(base_type="Emerald", socket_nid="38296", radius_tier="small", notable_effect_pct=18.0)

    def _inv_stats(nid: str) -> dict[str, float]:
        return dict(tp.parse_single_node(nid, geom.nodes[nid], tp.INVOKER_DAGGER_PROFILE).flat_stats)

    ev_38296 = evaluate_time_lost_effects(tl_38296, {"38296", "26363"}, geom, _inv_stats)
    assert 0.25 + ev_38296.scaled_stat_deltas["life_flask_charges_per_s"] == pytest.approx(0.2)
    assert ev_38296.scaled_stat_deltas["flask_life_rec_inc"] == 4.0  # trunc(25 * 1.18) - 25 = 29 - 25 = +4.0

    # Real tree check: socket 344 + node 4970 ("10% increased Life Regeneration rate", "10% increased Mana Regeneration Rate")
    assert "4970" in geom.nodes_in_circle("344", "small")
    tl_344_pos = TimeLostJewel(base_type="Sapphire", socket_nid="344", radius_tier="small", small_effect_pct=22.0)
    tl_344_grand = TimeLostJewel(base_type="Sapphire", socket_nid="344", radius_tier="large", small_effect_pct=0.0)

    ev_344_pos = evaluate_time_lost_effects(tl_344_pos, {"344", "4970"}, geom, _inv_stats)
    assert ev_344_pos.scaled_stat_deltas["mana_regen_pct"] == 2.0  # trunc(10*1.22)-10 = 12-10 = +2.0 (NOT +2.2!)
    assert ev_344_pos.scaled_stat_deltas["inc_life_regen_rate"] == 2.0
    ev_344_grand = evaluate_time_lost_effects(tl_344_grand, {"344", "4970"}, geom, _inv_stats)
    assert ev_344_grand.scaled_stat_deltas["mana_regen_pct"] == -3.0  # trunc(10*0.75)-10 = 7-10 = -3.0 (NOT -2.5!)

    # Negative net effect (Grand -25% -> scale=0.75; Grand -25% + 16% -> scale=0.91; Grand -25% + 24% -> scale=0.99)
    # Integer negatives truncate toward zero (`ModStore.lua:114`); high-precision negatives floor (`ModStore.lua:110`)!
    assert scale_time_lost_stat_value(6.0, 0.75, stat_key="inc_damage") == 4.0
    assert scale_time_lost_stat_value(2.0, 0.75, stat_key="impale_magnitude_pct") == 1.0
    assert scale_time_lost_stat_value(-5.0, 0.75, stat_key="attack_speed") == -3.0  # integer trunc toward 0
    assert scale_time_lost_stat_value(0.2, 0.75, stat_key="life_regen_pct") == pytest.approx(0.15)
    assert scale_time_lost_stat_value(-0.5, 0.75, stat_key="life_degen_pct") == pytest.approx(-0.38)  # HP floor!
    assert scale_time_lost_stat_value(-0.5, 0.75, stat_key="mana_regen_pct_max") == pytest.approx(-0.38)
    assert scale_time_lost_stat_value(-0.5, 0.75, stat_key="es_regen_pct_max") == pytest.approx(-0.38)
    assert scale_time_lost_stat_value(15.0, 0.91, stat_key="inc_crit_dmg") == 13.0
    assert scale_time_lost_stat_value(10.0, 0.99, stat_key="inc_damage") == 9.0
    assert scale_time_lost_stat_value(-5.0, 0.99, stat_key="move_speed") == -4.0

    # Extreme reduction clamps at 0.0 without inverting sign
    assert scale_time_lost_stat_value(10.0, -0.25, stat_key="inc_damage") == 0.0
    assert scale_time_lost_stat_value(-5.0, -0.25, stat_key="move_speed") == 0.0
