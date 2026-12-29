"""Comprehensive PoE2 1.0.1 tests covering all 14/14 Unique Jewels end-to-end.

Exercises real `PassiveTreeGeometry`, `TreeGraph`, `item_model` (`ValidatedAffix.tags` + parsers),
`stage_export`, `roll_policy`, `unified.uniques_engine`, and `unified.sim` across:
1. Heroic Tragedy (Very Large 1260.0 radius, 3 Kalguur leaders, seed 100-8000, Historic mutual exclusion)
2. Undying Hate (Very Large 1260.0 radius, 5 Abyssal leaders, seed 79-30977, <=4 of 18 desecrated mods)
3. Voices (2/3/4 Sinister Jewel sockets from tree-1.0.0.json, corrupted by default, nested socket unlocking)
4. Split Personality (6 starting class hubs, TreeGraph extra_roots, cross-class passive reachability)
5. Pale Sovereign's Demand (97 GGPK affinities, Hotfix 1 all weapon sets, Hotfix 3 weapon mods, 1/item dedupe, unparsed tracking)
6. The Adorned polish (Magic vs Cultivated Rare exclusivity, 9 penalties in [-30, 30], chase pricing)
7. Grand Spectrum polish (defensive Limit: 3 enforcement in evaluate_grand_spectrum)
8. Full 14/14 unique jewel catalog, validation, serde, PoB2 export, and pricing sweep.
"""

from __future__ import annotations

import json

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.core.tree_graph import TreeGraph
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim, specs
from sebbuild_poe2.unified import uniques_engine as ue

ALL_14_UNIQUE_JEWELS: tuple[str, ...] = (
    "Against the Darkness",
    "Controlled Metamorphosis",
    "Flesh Crucible",
    "From Nothing",
    "Grand Spectrum",
    "Heart of the Well",
    "Heroic Tragedy",
    "Megalomaniac",
    "Pale Sovereign's Demand",
    "Prism of Belief",
    "Split Personality",
    "The Adorned",
    "Undying Hate",
    "Voices",
)


def _connected_non_sinister_sockets(geom: je.PassiveTreeGeometry, count: int = 6) -> list[str]:
    out = [
        sid
        for sid in sorted(geom.regular_jewel_sockets, key=int)
        if sid not in geom.sinister_jewel_sockets and len(geom.adj.get(sid, ())) > 0
    ]
    assert len(out) >= count
    return out[:count]


def _make_minimal_sim_state(
    *,
    class_name: str = "Monk",
    shared_nodes: tuple[str, ...] = (),
    disconnected_nodes: tuple[str, ...] = (),
    jewels: dict[str, je.Jewel] | None = None,
    items: dict[str, im.LiteralItem] | None = None,
) -> sim.BuildState:
    spec_key = "monk_dagger" if class_name == "Monk" else "duelist_sword"
    spec = specs.get_build_spec(spec_key)
    chase = next(s for s in spec.stages if s.tier == "chase")
    root = str(spec.tree_root)
    sh = shared_nodes if shared_nodes else (root,)
    return sim.BuildState(
        spec=spec,
        stage=chase,
        ascendancy_id="",
        asc_nodes=(),
        items=dict(items or {}),
        skills=(sim.EquippedSkill("Blade of Night", gem_lv=20, quality=20, role="clear"),),
        shared_nodes=tuple(sh),
        disconnected_nodes=tuple(disconnected_nodes),
        jewels=dict(jewels or {}),
    )


# ===========================================================================
# 1. Catalog & Uniques Engine: All 14/14 Unique Jewels Modeled & Safe
# ===========================================================================


def test_all_14_unique_jewels_catalog_and_uniques_engine() -> None:
    uniques = json.loads((_P.POE2DB_DIR / "uniques_1.0.json").read_text(encoding="utf-8"))["uniques"]
    jewel_entries = {k: v for k, v in uniques.items() if v.get("slot") == "Jewel"}
    assert tuple(sorted(jewel_entries)) == ALL_14_UNIQUE_JEWELS
    assert set(ue._JEWEL_ENGINE_UNIQUES) == set(ALL_14_UNIQUE_JEWELS)

    for name in ALL_14_UNIQUE_JEWELS:
        entry = jewel_entries[name]
        assert entry["classification"] == "bespoke_mechanic", f"{name} not bespoke_mechanic"
        assert entry["fail_closed_reasons"] == [], f"{name} still has fail_closed_reasons"
        assert ue.is_unique_modeled_and_safe(name) is True, f"{name} must be modeled & safe"


def test_very_large_circle_radius_and_sinister_sockets() -> None:
    assert je.CIRCLE_BASE_RADII["very_large"] == (0.0, 1500.0)
    assert je.CIRCLE_EFFECTIVE_RADII["very_large"] == pytest.approx((0.0, 1260.0))

    geom = je.get_default_geometry()
    assert geom.sinister_jewel_sockets == frozenset({"3367", "23960", "26178", "39087", "62152"})
    assert len(geom.regular_jewel_sockets) == 66
    for snid in geom.sinister_jewel_sockets:
        assert geom.is_sinister_jewel_socket(snid) is True


# ===========================================================================
# 2. Heroic Tragedy & Undying Hate (`Historic` Mutual Exclusion + Sim)
# ===========================================================================


def test_heroic_tragedy_mechanics_radius_sim_and_serde() -> None:
    geom = je.get_default_geometry()
    # Find a non-Sinister regular socket that has a Keystone within Very Large (1260.0) radius
    sock_with_ks: tuple[str, str] | None = None
    for sid in _connected_non_sinister_sockets(geom, count=50):
        ks_in_rad = geom.conquered_nodes_in_very_large_radius(
            sid, include_small=False, include_attribute=False, include_notable=False, include_keystone=True
        )
        if ks_in_rad:
            sock_with_ks = (sid, min(ks_in_rad, key=int))
            break
    assert sock_with_ks is not None
    sid, ks_nid = sock_with_ks

    # Validation checks: bounds, bool rejection, leader canonicalization, corrupt_implicit allowed
    ht_ok = je.HeroicTragedyJewel(leader="vorana", seed=1337, socket_nid=sid)
    assert ht_ok.leader == "Vorana"
    assert ht_ok.keystone_name == "Black Scythe Training"
    assert je.validate_jewel_mechanics(ht_ok, geom) == []
    assert je.validate_jewel_mechanics(je.HeroicTragedyJewel("Vorana", 99, sid), geom)
    assert je.validate_jewel_mechanics(je.HeroicTragedyJewel("Vorana", 8001, sid), geom)
    assert je.validate_jewel_mechanics(je.HeroicTragedyJewel("Vorana", True, sid), geom)  # type: ignore[arg-type]
    assert je.validate_jewel_mechanics(je.HeroicTragedyJewel("UnknownLeader", 500, sid), geom)
    ht_ci = je.HeroicTragedyJewel("Olroth", 4200, sid, corrupt_implicit=je.CorruptImplicit("strength", 5.0))
    assert je.validate_jewel_mechanics(ht_ci, geom) == []

    # Conquered-radius evaluation with allocated keystone in Very Large radius
    in_rad = geom.conquered_nodes_in_very_large_radius(sid)
    ev_with_ks = je.evaluate_heroic_tragedy(ht_ok, {sid, ks_nid, *list(in_rad)[:5]}, geom)
    assert ks_nid in ev_with_ks.conquered_keystone_nodes
    assert ev_with_ks.converted_keystone == "Black Scythe Training"
    assert len(ev_with_ks.converted_keystone_effects) == 2

    ev_no_ks = je.evaluate_heroic_tragedy(ht_ok, {sid}, geom)
    assert ev_no_ks.converted_keystone is None
    assert ev_no_ks.converted_keystone_effects == ()

    # Sim integration: Black Scythe Training removes inherent STR->Life bonus & grants +1% inc ES per 2 STR
    body_base = next(b.base_name for b in cat.all_base_items().values() if b.item_class == "Body Armours")
    body_es = im.LiteralItem(
        slot="BodyArmour1",
        name="Test ES Vest",
        base_name=body_base,
        rarity="Rare",
        ilvl=82,
        quality=20,
        computed_local={"es": 200.0},
        computed_global={"str": 100.0},
    )
    st_plain = _make_minimal_sim_state(shared_nodes=(sid,), items={"BodyArmour1": body_es})
    st_vorana = _make_minimal_sim_state(shared_nodes=(sid, ks_nid), jewels={sid: ht_ok}, items={"BodyArmour1": body_es})
    ws_plain = sim.resolve_character_stats(st_plain, 1)
    ws_vorana = sim.resolve_character_stats(st_vorana, 1)
    assert ws_vorana.tree_stats.get("timeless_keystone:Black Scythe Training") == 1.0
    assert ws_vorana.max_life < ws_plain.max_life  # Lost inherent +2 life per STR
    assert ws_vorana.max_es > ws_plain.max_es  # Gained +1% inc ES per 2 STR

    # Serde + PoB2 formatting + roll_policy + pricing
    assert je.deserialize_jewel_dict(je.serialize_jewel_dict(ht_ci)) == ht_ci
    assert se.deserialize_jewel(se.serialize_jewel(ht_ci)) == ht_ci
    pob_txt = se.format_pob2_jewel(ht_ok)
    assert "Radius: Very Large" in pob_txt
    assert "Remembrancing 1337 songworthy deeds by the line of Vorana" in pob_txt
    assert "Historic" in pob_txt
    assert rp.validate_jewel_roll_realism(ht_ok, "early") == []
    assert je.estimate_jewel_price_div(ht_ok) == pytest.approx(0.30)


def test_undying_hate_mechanics_18_desecrated_mods_historic_exclusion_and_sim() -> None:
    geom = je.get_default_geometry()
    assert len(je.UNDYING_HATE_DESECRATED_MODS) == 18
    assert len(je.UNDYING_HATE_LEADERS) == 5

    # Pick a socket with allocated smalls, attributes, and a keystone in Very Large radius
    chosen: tuple[str, list[str], list[str], str] | None = None
    for sid in _connected_non_sinister_sockets(geom, count=50):
        in_rad = geom.conquered_nodes_in_very_large_radius(sid)
        smalls = [n for n in in_rad if geom.is_small_passive(n)]
        attrs = [n for n in in_rad if geom.is_attribute_passive(n)]
        kss = [n for n in in_rad if n in geom.keystones]
        if len(smalls) >= 2 and len(attrs) >= 2 and kss:
            chosen = (sid, sorted(smalls, key=int)[:2], sorted(attrs, key=int)[:2], min(kss, key=int))
            break
    assert chosen is not None
    sid, smalls, attrs, ks_nid = chosen

    uh_ok = je.UndyingHateJewel(
        leader="amanamu",
        seed=12345,
        socket_nid=sid,
        desecrated_mods=(
            je.UndyingHateDesecratedRoll("attr_all_attributes", 3.0),
            je.UndyingHateDesecratedRoll("attr_tribute", 4.0),
            je.UndyingHateDesecratedRoll("small_physical_damage", 5.0),
            je.UndyingHateDesecratedRoll("small_energy_shield", 3.0),
        ),
    )
    assert uh_ok.leader == "Amanamu"
    assert uh_ok.keystone_name == "Sacrifice of Flesh"
    assert je.validate_jewel_mechanics(uh_ok, geom) == []

    # Invalid seed, >4 desecrations, duplicate mod, out-of-range, non-integer
    assert je.validate_jewel_mechanics(je.UndyingHateJewel("Amanamu", 78, sid), geom)
    assert je.validate_jewel_mechanics(je.UndyingHateJewel("Amanamu", 30978, sid), geom)
    assert je.validate_jewel_mechanics(je.UndyingHateJewel("Amanamu", False, sid), geom)  # type: ignore[arg-type]
    five_mods = tuple(
        je.UndyingHateDesecratedRoll(k, sp.min_val) for k, sp in list(je.UNDYING_HATE_DESECRATED_MODS.items())[:5]
    )
    assert any("max 4" in e for e in je.validate_jewel_mechanics(je.UndyingHateJewel("Kurgal", 500, sid, five_mods)))
    dup_mods = (
        je.UndyingHateDesecratedRoll("small_armour", 2.0),
        je.UndyingHateDesecratedRoll("small_armour", 3.0),
    )
    assert any("duplicate" in e for e in je.validate_jewel_mechanics(je.UndyingHateJewel("Kurgal", 500, sid, dup_mods)))
    assert je.validate_jewel_mechanics(
        je.UndyingHateJewel("Kurgal", 500, sid, (je.UndyingHateDesecratedRoll("small_armour", 2.5),))
    )

    # Evaluation: 2 attributes * 3 all_attr = +6 str/dex/int, 2*4=8 tribute, 2 smalls * 5 = 10 inc_phys, 2*3 = 6 inc_es
    alloc = {sid, *smalls, *attrs, ks_nid}
    ev = je.evaluate_undying_hate(uh_ok, alloc, geom)
    assert ev.converted_keystone == "Sacrifice of Flesh"
    assert ev.stat_totals["str"] == pytest.approx(6.0)
    assert ev.stat_totals["dex"] == pytest.approx(6.0)
    assert ev.stat_totals["int"] == pytest.approx(6.0)
    assert ev.stat_totals["tribute"] == pytest.approx(8.0)
    assert ev.stat_totals["inc_phys"] == pytest.approx(10.0)
    assert ev.stat_totals["inc_es"] == pytest.approx(6.0)

    # Sim integration (including `tribute` passing through cleanly)
    st_uh = _make_minimal_sim_state(shared_nodes=tuple(alloc), jewels={sid: uh_ok})
    ws_uh = sim.resolve_character_stats(st_uh, 1)
    assert ws_uh.tree_stats.get("timeless_keystone:Sacrifice of Flesh") == 1.0
    assert ws_uh.tree_stats.get("tribute") == pytest.approx(8.0)
    assert ws_uh.tree_stats.get("inc_phys", 0.0) >= 10.0

    # Limited To: 1 Historic mutual exclusion between Heroic Tragedy and Undying Hate!
    other_sid = next(s for s in _connected_non_sinister_sockets(geom, count=5) if s != sid)
    ht = je.HeroicTragedyJewel("Vorana", 1000, other_sid)
    val_excl = je.validate_jewel_loadout([ht, uh_ok], "chase", {sid, other_sid}, geom)
    assert not val_excl.valid
    assert any("Historic" in e and "Limit: 1" in e for e in val_excl.errors)

    # Serde + PoB2 formatting + pricing
    assert je.deserialize_jewel_dict(je.serialize_jewel_dict(uh_ok)) == uh_ok
    assert se.deserialize_jewel(se.serialize_jewel(uh_ok)) == uh_ok
    pob_txt = se.format_pob2_jewel(uh_ok)
    assert "Glorifying the defilement of 12345 souls in tribute to Amanamu" in pob_txt
    assert "Desecration makes this item unstable" in pob_txt
    assert "Historic" in pob_txt
    assert je.estimate_jewel_price_div(uh_ok) > 1.13


# ===========================================================================
# 3. Voices (Sinister Jewel Sockets)
# ===========================================================================


def test_voices_sinister_sockets_loadout_validation_and_serde() -> None:
    geom = je.get_default_geometry()
    s0 = _connected_non_sinister_sockets(geom, count=1)[0]
    sin_sorted = sorted(geom.sinister_jewel_sockets, key=int)

    v2 = je.VoicesJewel(sinister_sockets=2, socket_nid=s0)
    assert je.validate_jewel_mechanics(v2, geom) == []
    assert v2.effective_sinister_sockets() == tuple(sin_sorted[:2])
    ev = je.evaluate_voices(v2, geom)
    assert ev.unlocked_socket_nids == frozenset(sin_sorted[:2])

    # Validation failures: bad variant, bool, corrupt_implicit, Voices in Sinister socket, mismatched explicit list
    assert je.validate_jewel_mechanics(je.VoicesJewel(1, s0), geom)
    assert je.validate_jewel_mechanics(je.VoicesJewel(5, s0), geom)
    assert je.validate_jewel_mechanics(je.VoicesJewel(True, s0), geom)  # type: ignore[arg-type]
    assert je.validate_jewel_mechanics(
        je.VoicesJewel(3, s0, corrupt_implicit=je.CorruptImplicit("strength", 5.0)), geom
    )
    assert je.validate_jewel_mechanics(je.VoicesJewel(2, sin_sorted[0]), geom)
    assert je.validate_jewel_mechanics(je.VoicesJewel(2, s0, allocated_sinister_sockets=(sin_sorted[0],)), geom)
    assert je.validate_jewel_mechanics(je.VoicesJewel(2, s0, allocated_sinister_sockets=(sin_sorted[0], s0)), geom)

    # Loadout validation: Voices(2) unlocks 2 Sinister sockets for nested jewels without allocating them in tree
    j_nest1 = je.StandardRareJewel("Ruby", sin_sorted[0], (je.RareJewelMod("inc_phys", 10.0, "prefix", 0.5),))
    j_nest2 = je.StandardRareJewel("Ruby", sin_sorted[1], (je.RareJewelMod("inc_fire", 10.0, "prefix", 0.5),))
    j_nest3 = je.StandardRareJewel("Ruby", sin_sorted[2], (je.RareJewelMod("inc_cold", 10.0, "prefix", 0.5),))

    val_ok = je.validate_jewel_loadout([v2, j_nest1, j_nest2], "chase", {s0}, geom)
    assert val_ok.valid, val_ok.errors

    val_too_many = je.validate_jewel_loadout([v2, j_nest1, j_nest2, j_nest3], "chase", {s0}, geom)
    assert not val_too_many.valid
    assert any("Sinister" in e for e in val_too_many.errors)

    # Disconnected report: Sinister sockets unlocked by Voices cost 0 passive points
    disc_rep = geom.validate_disconnected_allocations({s0}, [sin_sorted[0], sin_sorted[1]], [v2])
    assert disc_rep.valid, disc_rep.errors
    assert disc_rep.passive_point_cost == 0

    # Serde + PoB2 formatting + roll_policy (Chase only) + pricing
    v3_exp = je.VoicesJewel(3, s0, allocated_sinister_sockets=(sin_sorted[0], sin_sorted[2], sin_sorted[4]))
    assert je.validate_jewel_mechanics(v3_exp, geom) == []
    assert je.deserialize_jewel_dict(je.serialize_jewel_dict(v3_exp)) == v3_exp
    assert se.deserialize_jewel(se.serialize_jewel(v3_exp)) == v3_exp
    pob_txt = se.format_pob2_jewel(v3_exp)
    assert "Allocates 3 Sinister Jewel sockets" in pob_txt
    assert "Corrupted" in pob_txt
    assert rp.validate_jewel_roll_realism(v3_exp, "chase") == []
    assert rp.validate_jewel_roll_realism(v3_exp, "late")
    assert je.estimate_jewel_price_div(je.VoicesJewel(4, s0)) == pytest.approx(215.4)


# ===========================================================================
# 4. Split Personality (Cross-Class Starting Hub + TreeGraph extra_roots)
# ===========================================================================


def test_split_personality_tree_graph_extra_roots_and_sim() -> None:
    geom = je.get_default_geometry()
    s0 = _connected_non_sinister_sockets(geom, count=1)[0]

    assert len(je.SPLIT_PERSONALITY_CLASS_ROOTS) == 6
    sp_sorc = je.SplitPersonalityJewel(starting_class="sorceress", socket_nid=s0)
    assert sp_sorc.starting_class == "Sorceress"
    assert sp_sorc.starting_root_nid == "54447"
    assert je.validate_jewel_mechanics(sp_sorc, geom) == []
    assert je.validate_jewel_mechanics(je.SplitPersonalityJewel("InvalidClass", s0), geom)
    assert je.validate_jewel_mechanics(
        je.SplitPersonalityJewel("Sorceress", s0, corrupt_implicit=je.CorruptImplicit("strength", 5.0)), geom
    )

    # Real TreeGraph (Monk starts at 44683) with Sorceress extra_root (54447)
    tg = TreeGraph("Monk", roots=("44683",))
    monk_nb = tg.adj["44683"][0]
    sorc_nb1 = tg.adj["54447"][0]
    sorc_nb2 = next(nb for nb in tg.adj[sorc_nb1] if nb != "54447")
    alloc_cross = {"44683", monk_nb, sorc_nb1, sorc_nb2}

    assert tg.is_connected(alloc_cross) is False
    assert tg.is_connected(alloc_cross, extra_roots=("54447",)) is True
    assert tg.is_legal_allocation(alloc_cross, extra_roots=("54447",)) is True

    # shortest_path with extra_roots finds 2-hop path to sorc_nb2 directly from 54447
    path_with_extra = tg.shortest_path({"44683"}, sorc_nb2, extra_roots=("54447",))
    assert path_with_extra is not None
    assert len(path_with_extra) == 3  # 54447 -> sorc_nb1 -> sorc_nb2

    # PassiveTreeGeometry disconnected validation allows connected subtree from Sorceress root
    disc_ok = geom.validate_disconnected_allocations({s0}, [sorc_nb1, sorc_nb2], [sp_sorc])
    assert disc_ok.valid, disc_ok.errors
    assert disc_ok.passive_point_cost == 2

    # Unconnected node far from Sorceress root is rejected
    warrior_nb = tg.adj["47175"][0]
    disc_bad = geom.validate_disconnected_allocations({s0}, [sorc_nb1, warrior_nb], [sp_sorc])
    assert not disc_bad.valid

    # Evaluation + sim tree validator integration
    ev = je.evaluate_split_personality(sp_sorc, alloc_cross, geom, tree_graph=tg)
    assert ev.unlocked_root_nid == "54447"
    assert {sorc_nb1, sorc_nb2} <= ev.reachable_allocated_nodes
    assert ev.shortest_path_to_socket is not None and ev.shortest_path_to_socket > 0

    # Real connected Monk tree reaching a socket + Split Personality + Sorceress subtree in sim validation
    path_to_s0 = tg.shortest_path({"44683"}, s0)
    assert path_to_s0 is not None
    st_sp = _make_minimal_sim_state(
        class_name="Monk",
        shared_nodes=tuple(path_to_s0),
        disconnected_nodes=(sorc_nb1, sorc_nb2),
        jewels={s0: sp_sorc},
    )
    viols: list[str] = []
    sim._validate_tree_ascendancy_and_disconnected(st_sp, viols)
    assert viols == [], viols

    # Serde + PoB2 formatting + roll_policy
    assert je.deserialize_jewel_dict(je.serialize_jewel_dict(sp_sorc)) == sp_sorc
    assert se.deserialize_jewel(se.serialize_jewel(sp_sorc)) == sp_sorc
    pob_txt = se.format_pob2_jewel(sp_sorc)
    assert "Can Allocate Passive Skills from the Sorceress's starting point" in pob_txt
    assert "Corrupted" in pob_txt
    assert rp.validate_jewel_roll_realism(sp_sorc, "early") == []


# ===========================================================================
# 5. Pale Sovereign's Demand & ValidatedAffix.tags (Hotfix 1 & 3 + Dedupe)
# ===========================================================================


def test_validated_affix_tags_and_pale_sovereigns_demand() -> None:
    # 1. Verify ValidatedAffix.tags populated from mods_json fossil_no
    ring_tbl = im.load_mod_table("Rings")
    fire_mod = next(
        name
        for name, e in ring_tbl.items()
        if "fire" in (e.get("fossil_no") or ()) and "resistance" in (e.get("fossil_no") or ())
    )
    entry = ring_tbl[fire_mod]
    import re

    cleaned_str = im._clean_html(entry["str"])
    ranges = list(re.finditer(r"\(([0-9.]+)[—–-]([0-9.]+)\)", cleaned_str))
    vals = [float(m.group(1)) for m in ranges]
    afx = im.make_affix("Rings", fire_mod, vals)
    assert "fire" in afx.tags
    assert "resistance" in afx.tags

    # 2. Verify all 97 affinities load cleanly
    affs = je.load_pale_sovereign_affinities()
    assert len(affs) == 97
    assert sum(1 for a in affs.values() if a.tier == "lesser") == 19
    assert sum(1 for a in affs.values() if a.tier == "moderate") == 59
    assert sum(1 for a in affs.values() if a.tier == "greater") == 19

    # 3. Validation
    geom = je.get_default_geometry()
    s0 = _connected_non_sinister_sockets(geom, count=1)[0]
    psd = je.PaleSovereignsDemandJewel(
        lesser_affinity="lesser impact affinity",  # physical tag -> 12% inc Global Physical Damage, ...
        moderate_affinity="moderate molten affinity",  # fire tag
        greater_affinity="greater aegis affinity",  # energy_shield tag (has unparsed conditional lines too)
        socket_nid=s0,
    )
    assert je.validate_jewel_mechanics(psd, geom) == []
    # Wrong tier in slot must fail
    assert je.validate_jewel_mechanics(
        je.PaleSovereignsDemandJewel("moderate molten affinity", "moderate molten affinity", s0), geom
    )
    assert je.validate_jewel_mechanics(
        je.PaleSovereignsDemandJewel("lesser impact affinity", "lesser impact affinity", s0), geom
    )
    assert je.validate_jewel_mechanics(
        je.PaleSovereignsDemandJewel("lesser impact affinity", "moderate molten affinity", s0, "lesser aegis affinity"),
        geom,
    )

    # 4. Hotfix 1 (all weapon sets), Hotfix 3 (weapon mods count), & max 1 per equipped item per affinity!
    all_bases = cat.all_base_items()
    slot_base = {
        "Weapon1": next(b.base_name for b in all_bases.values() if b.item_class == "Daggers"),
        "Weapon2": next(b.base_name for b in all_bases.values() if b.item_class == "Daggers"),
        "Ring1": next(b.base_name for b in all_bases.values() if b.item_class == "Rings"),
        "BodyArmour1": next(b.base_name for b in all_bases.values() if b.item_class == "Body Armours"),
        "Helm1": next(b.base_name for b in all_bases.values() if b.item_class == "Helmets"),
        "Gloves1": next(b.base_name for b in all_bases.values() if b.item_class == "Gloves"),
        "Boots1": next(b.base_name for b in all_bases.values() if b.item_class == "Boots"),
        "Amulet1": next(b.base_name for b in all_bases.values() if b.item_class == "Amulets"),
        "LifeFlask1": "Ultimate Life Flask",
    }

    def _dummy_item(slot: str, tag_lists: list[tuple[str, ...]]) -> im.LiteralItem:
        afxs = tuple(
            im.ValidatedAffix("Test", f"m{i}", "P", 1, (), (1.0,), "dummy", tags=tl) for i, tl in enumerate(tag_lists)
        )
        return im.LiteralItem(
            slot=slot, name=slot, base_name=slot_base[slot], rarity="Rare", ilvl=80, quality=0, affixes=afxs
        )

    items = {
        # Weapon1 (WS1) with 2 physical mods -> counts ONCE for physical! (Hotfix 3 + dedupe)
        "Weapon1": _dummy_item("Weapon1", [("physical", "attack"), ("physical",)]),
        # Weapon2 (WS2) with physical + fire -> counts across ALL weapon sets! (Hotfix 1 + 3)
        "Weapon2": _dummy_item("Weapon2", [("physical",), ("fire",)]),
        # Ring1 with 2 fire mods -> counts ONCE for fire! (dedupe)
        "Ring1": _dummy_item("Ring1", [("fire", "resistance"), ("fire",)]),
        # BodyArmour1..Boots1 with energy_shield -> 5 ES items trigger parsed AND unparsed conditional lines
        "BodyArmour1": _dummy_item("BodyArmour1", [("energy_shield",)]),
        "Helm1": _dummy_item("Helm1", [("energy_shield",)]),
        "Gloves1": _dummy_item("Gloves1", [("energy_shield",)]),
        "Boots1": _dummy_item("Boots1", [("energy_shield",)]),
        "Amulet1": _dummy_item("Amulet1", [("energy_shield",)]),
        # Flask must NOT be counted as an equipped gear item
        "LifeFlask1": _dummy_item("LifeFlask1", [("physical", "fire", "energy_shield")]),
    }

    ev = je.evaluate_pale_sovereigns_demand(psd, items)
    assert ev.tag_counts["physical"] == 2  # Weapon1 + Weapon2 (deduped, flask excluded)
    assert ev.tag_counts["fire"] == 2  # Weapon2 + Ring1 (deduped, flask excluded)
    assert ev.tag_counts["energy_shield"] == 5  # 5 armour/amulet items (flask excluded)
    # Lesser Impact Affinity bonus #1: "12% increased Global Physical Damage" -> parsed as inc_phys!
    assert ev.stat_totals["inc_phys"] == pytest.approx(12.0)
    # Greater Aegis Affinity bonus #2: "+100 to maximum Energy Shield" -> global_flat_es
    assert ev.stat_totals["global_flat_es"] == pytest.approx(100.0)
    # Greater Aegis Affinity bonus #5 is conditional ("-0.3 seconds to Energy Shield Recharge delay if all Equipped Armour Items grant Energy Shield") -> fail-closed recorded in unparsed_bonus_lines!
    assert any("if all Equipped Armour Items grant Energy Shield" in u for u in ev.unparsed_bonus_lines)

    # Sim integration: WS1 stats receive Pale Sovereign bonuses counted across BOTH WS1 & WS2 weapons
    st_psd = _make_minimal_sim_state(shared_nodes=(s0,), jewels={s0: psd}, items=items)
    ws1 = sim.resolve_character_stats(st_psd, 1)
    assert ws1.tree_stats.get("inc_phys", 0.0) == pytest.approx(12.0)
    assert ws1.tree_stats.get("es_flat", 0.0) == pytest.approx(100.0)

    # Serde + PoB2 formatting + pricing (9 Div base vs 30 Div with Greater) + roll_policy
    assert je.deserialize_jewel_dict(je.serialize_jewel_dict(psd)) == psd
    assert se.deserialize_jewel(se.serialize_jewel(psd)) == psd
    pob_txt = se.format_pob2_jewel(psd)
    assert "Pale Sovereign's Demand" in pob_txt
    assert "Grants Lesser Impact Affinity" in pob_txt
    assert "Grants Greater Aegis Affinity" in pob_txt
    assert je.estimate_jewel_price_div(psd) == pytest.approx(30.0)
    psd_no_greater = je.PaleSovereignsDemandJewel("lesser impact affinity", "moderate molten affinity", s0)
    assert je.estimate_jewel_price_div(psd_no_greater) == pytest.approx(9.0)
    assert rp.validate_jewel_roll_realism(psd, "late") == []
    assert rp.validate_jewel_roll_realism(psd, "mid")


# ===========================================================================
# 6. Grand Spectrum 3-Cap & The Adorned Cultivated Polish
# ===========================================================================


def test_grand_spectrum_defensive_limit_and_adorned_cultivated_penalties() -> None:
    geom = je.get_default_geometry()
    sockets = _connected_non_sinister_sockets(geom, count=4)
    four_gs = [
        je.GrandSpectrumJewel("ruby", sockets[0]),
        je.GrandSpectrumJewel("emerald", sockets[1]),
        je.GrandSpectrumJewel("sapphire", sockets[2]),
        je.GrandSpectrumJewel("ruby", sockets[3]),
    ]
    with pytest.raises(ValueError, match="Limit: 3"):
        je.evaluate_grand_spectrum(four_gs)

    # All 9 cultivated penalty keys validate & evaluate cleanly
    assert len(je.THE_ADORNED_CULTIVATED_PENALTIES) == 9
    for pkey in je.THE_ADORNED_CULTIVATED_PENALTIES:
        j_pos = je.TheAdornedJewel(
            effect_pct=13.0,
            rare_effect_pct=20.0,
            is_cultivated=True,
            cultivated_penalty_key=pkey,
            cultivated_penalty_value=15.0,
            socket_nid=sockets[0],
        )
        assert je.validate_jewel_mechanics(j_pos, geom) == []
        assert je.evaluate_the_adorned_multiplier([j_pos]) == pytest.approx(1.0)
        assert je.evaluate_the_adorned_rare_multiplier([j_pos]) == pytest.approx(1.20)
        pen = je.evaluate_the_adorned_cultivated_penalty(j_pos)
        assert len(pen) == 1

    # Invalid cultivated Adorned cases
    assert je.validate_jewel_mechanics(
        je.TheAdornedJewel(13.0, sockets[0], rare_effect_pct=20.0, is_cultivated=True), geom
    )  # missing penalty_key
    assert je.validate_jewel_mechanics(
        je.TheAdornedJewel(
            13.0,
            sockets[0],
            rare_effect_pct=20.0,
            is_cultivated=True,
            cultivated_penalty_key="reduced_armour",
            cultivated_penalty_value=31.0,
        ),
        geom,
    )  # out of [-30, 30]
    assert je.validate_jewel_mechanics(
        je.TheAdornedJewel(
            70.0, sockets[0], is_cultivated=False, cultivated_penalty_key="reduced_armour", cultivated_penalty_value=5.0
        ),
        geom,
    )  # penalty on uncultivated
    assert rp.validate_jewel_roll_realism(
        je.TheAdornedJewel(
            13.0,
            sockets[0],
            rare_effect_pct=15.0,
            is_cultivated=True,
            cultivated_penalty_key="flat_max_es",
            cultivated_penalty_value=10.0,
        ),
        "late",
    )  # cultivated is Chase-only


# ===========================================================================
# 7. All 14/14 Unique Jewel Instances: Full Serde + Export + Pricing Sweep
# ===========================================================================


def test_all_14_unique_jewel_families_roundtrip_and_export() -> None:
    geom = je.get_default_geometry()
    s0 = _connected_non_sinister_sockets(geom, count=1)[0]
    anoint_nids = sorted(geom.anointable_notables, key=int)[:2]

    all_14_instances: list[je.Jewel] = [
        je.AgainstTheDarknessJewel(
            socket_nid=s0,
            mods=(
                je.AgainstTheDarknessModRoll("small_fire_res", 3.0),
                je.AgainstTheDarknessModRoll("small_cold_res", 3.0),
            ),
        ),
        je.ControlledMetamorphosisJewel(ring_name="medium", socket_nid=s0, all_ele_res_penalty=-10.0),
        je.FleshCrucibleJewel(
            keystone_name="Chaos Inoculation", penalty_type="less_life", penalty_pct=15.0, socket_nid=s0
        ),
        je.FromNothingJewel(keystone_name="Chaos Inoculation", socket_nid=s0),
        je.GrandSpectrumJewel(variant="ruby", socket_nid=s0),
        je.HeartOfTheWellJewel(
            socket_nid=s0,
            prefixes=tuple(
                je.HeartOfTheWellModRoll(sp.key, sp.min_val) for sp in list(je.HEART_OF_THE_WELL_PREFIXES.values())[:2]
            ),
            suffixes=tuple(
                je.HeartOfTheWellModRoll(sp.key, sp.min_val) for sp in list(je.HEART_OF_THE_WELL_SUFFIXES.values())[:2]
            ),
        ),
        je.HeroicTragedyJewel(leader="Medved", seed=2025, socket_nid=s0),
        je.MegalomaniacJewel(notables=tuple(anoint_nids), socket_nid=s0),
        je.PaleSovereignsDemandJewel(
            lesser_affinity="lesser molten affinity",
            moderate_affinity="moderate molten affinity",
            greater_affinity="greater molten affinity",
            socket_nid=s0,
        ),
        je.PrismOfBeliefJewel(skill_name="Ice Strike", level_bonus=2, socket_nid=s0),
        je.SplitPersonalityJewel(starting_class="Warrior", socket_nid=s0),
        je.TheAdornedJewel(
            effect_pct=13.0,
            rare_effect_pct=18.0,
            is_cultivated=True,
            cultivated_penalty_key="flat_max_es",
            cultivated_penalty_value=20.0,
            socket_nid=s0,
        ),
        je.UndyingHateJewel(
            leader="Tecrod",
            seed=9001,
            socket_nid=s0,
            desecrated_mods=(je.UndyingHateDesecratedRoll("small_attack_damage", 4.0),),
        ),
        je.VoicesJewel(sinister_sockets=4, socket_nid=s0),
    ]

    assert len({j.family for j in all_14_instances}) == 14
    for jw in all_14_instances:
        assert je.validate_jewel_mechanics(jw, geom) == [], f"{jw.family} failed mechanics"
        assert je.deserialize_jewel_dict(je.serialize_jewel_dict(jw)) == jw, f"{jw.family} jewel_engine serde mismatch"
        assert se.deserialize_jewel(se.serialize_jewel(jw)) == jw, f"{jw.family} stage_export serde mismatch"
        pob_txt = se.format_pob2_jewel(jw, geom=geom)
        assert "Rarity: UNIQUE" in pob_txt, f"{jw.family} PoB2 export missing UNIQUE header"
        assert je.estimate_jewel_price_div(jw, geom=geom) > 0.0
