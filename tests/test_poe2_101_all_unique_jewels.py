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
    spec_key = "chayula_dagger" if class_name == "Monk" else "duelist_sword"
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
    with pytest.raises(TypeError):
        je.HeroicTragedyJewel("Vorana", True, sid)  # type: ignore[arg-type]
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
    with pytest.raises(TypeError):
        je.UndyingHateJewel("Amanamu", False, sid)  # type: ignore[arg-type]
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
    assert ev.total_tribute >= 8
    assert ev.stat_totals["inc_phys"] == pytest.approx(10.0)
    assert ev.stat_totals["inc_es"] == pytest.approx(6.0)

    # Sim integration (`Undying Hate` replaces small passives with Tribute + applies desecrated mods)
    st_uh = _make_minimal_sim_state(shared_nodes=tuple(alloc), jewels={sid: uh_ok})
    ws_uh = sim.resolve_character_stats(st_uh, 1)
    assert ws_uh.tree_stats.get("timeless_keystone:Sacrifice of Flesh") == 1.0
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
    sin_order = je.SINISTER_JEWEL_SOCKET_ORDER
    assert sin_order == ("62152", "26178", "23960", "39087", "3367")

    v2 = je.VoicesJewel(sinister_sockets=2, socket_nid=s0)
    assert je.validate_jewel_mechanics(v2, geom) == []
    assert v2.effective_sinister_sockets() == sin_order[:2]
    ev = je.evaluate_voices(v2, geom)
    assert ev.unlocked_socket_nids == frozenset(sin_order[:2])

    # Validation failures: bad variant, bool, corrupt_implicit, Voices in Sinister socket, mismatched explicit list
    assert je.validate_jewel_mechanics(je.VoicesJewel(1, s0), geom)
    assert je.validate_jewel_mechanics(je.VoicesJewel(5, s0), geom)
    with pytest.raises(TypeError):
        je.VoicesJewel(True, s0)  # type: ignore[arg-type]
    assert je.validate_jewel_mechanics(
        je.VoicesJewel(3, s0, corrupt_implicit=je.CorruptImplicit("strength", 5.0)), geom
    )
    assert je.validate_jewel_mechanics(je.VoicesJewel(2, sin_order[0]), geom)
    assert je.validate_jewel_mechanics(je.VoicesJewel(2, s0, allocated_sinister_sockets=(sin_order[0],)), geom)
    assert je.validate_jewel_mechanics(je.VoicesJewel(2, s0, allocated_sinister_sockets=(sin_order[0], s0)), geom)

    # Loadout validation: Voices(2) unlocks 2 Sinister sockets for nested jewels without allocating them in tree
    j_nest1 = je.StandardRareJewel("Ruby", sin_order[0], (je.RareJewelMod("inc_phys", 10.0, "prefix", 0.5),))
    j_nest2 = je.StandardRareJewel("Ruby", sin_order[1], (je.RareJewelMod("inc_fire", 10.0, "prefix", 0.5),))
    j_nest3 = je.StandardRareJewel("Ruby", sin_order[2], (je.RareJewelMod("inc_cold", 10.0, "prefix", 0.5),))

    val_ok = je.validate_jewel_loadout([v2, j_nest1, j_nest2], "chase", {s0}, geom)
    assert val_ok.valid, val_ok.errors

    val_too_many = je.validate_jewel_loadout([v2, j_nest1, j_nest2, j_nest3], "chase", {s0}, geom)
    assert not val_too_many.valid
    assert any("Sinister" in e for e in val_too_many.errors)

    # Disconnected report: Sinister sockets unlocked by Voices cost 0 passive points
    disc_rep = geom.validate_disconnected_allocations({s0}, [sin_order[0], sin_order[1]], [v2])
    assert disc_rep.valid, disc_rep.errors
    assert disc_rep.passive_point_cost == 0

    # Serde + PoB2 formatting + roll_policy (Chase only) + pricing
    v3_exp = je.VoicesJewel(3, s0, allocated_sinister_sockets=(sin_order[0], sin_order[2], sin_order[4]))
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


# ===========================================================================
# 8. Consolidated Round 1 Regression Tests (Findings 1–11)
# ===========================================================================


def test_r1_finding1_deserialize_literal_item_preserves_and_recovers_affix_tags() -> None:
    import re

    from sebbuild_poe2.unified import optimizer as opt

    ring_tbl = im.load_mod_table("Rings")
    fire_mod = next(
        name
        for name, e in ring_tbl.items()
        if "fire" in (e.get("fossil_no") or ()) and "resistance" in (e.get("fossil_no") or ())
    )
    cleaned = im._clean_html(ring_tbl[fire_mod]["str"])
    vals = [float(m.group(1)) for m in re.finditer(r"\(([0-9.]+)[—–-]([0-9.]+)\)", cleaned)]
    afx = im.make_affix("Rings", fire_mod, vals)
    ring_base = next(b.base_name for b in cat.all_base_items().values() if b.item_class == "Rings")
    ring = im.LiteralItem(
        slot="Ring1", name="Fire Ring", base_name=ring_base, rarity="Rare", ilvl=80, quality=0, affixes=[afx]
    )

    # Full round-trip preserves tags
    ser = opt.serialize_literal_item(ring)
    restored = opt.deserialize_literal_item(ser)
    assert "fire" in restored.affixes[0].tags
    assert "resistance" in restored.affixes[0].tags
    assert je.count_affinity_items({"Ring1": restored}, "fire") == 1

    # Legacy serialized item missing "tags" recovers via resolve_affix_tags
    legacy_ser = json.loads(json.dumps(ser))
    legacy_ser["affixes"][0].pop("tags", None)
    recovered = opt.deserialize_literal_item(legacy_ser)
    assert "fire" in recovered.affixes[0].tags
    assert je.count_affinity_items({"Ring1": recovered}, "fire") == 1


def test_r1_finding2_affinity_tags_across_missing_tables_uniques_corrupted_and_implicits() -> None:
    import re

    # All 16 previously-missing fossil_no tables now populate ValidatedAffix.tags via resolve_affix_tags
    for tbl_name, expected_tag in (
        ("Bows", "physical"),
        ("Wands", "caster"),
        ("Shields_str", "armour"),
        ("Foci_int", "energy_shield"),
        ("One_Hand_Maces", "physical"),
        ("Sceptres", "minion"),
    ):
        tbl = im.load_mod_table(tbl_name)
        found = False
        for nm, entry in tbl.items():
            cleaned = im._clean_html(entry.get("str", ""))
            vals = [float(m.group(1)) for m in re.finditer(r"\(([0-9.]+)[—–-]([0-9.]+)\)", cleaned)]
            try:
                afx = im.make_affix(tbl_name, nm, vals)
            except ValueError:
                continue
            if expected_tag in afx.tags:
                found = True
                break
        assert found, f"{tbl_name} produced no affix tagged {expected_tag!r}"

    # count_affinity_items infers tags from unique_lines, corrupted_implicit_lines, and implicit_lines_override
    all_bases = cat.all_base_items()
    ring_base = next(b.base_name for b in all_bases.values() if b.item_class == "Rings")
    body_base = next(b.base_name for b in all_bases.values() if b.item_class == "Body Armours")
    helm_base = next(b.base_name for b in all_bases.values() if b.item_class == "Helmets")
    items = {
        "BodyArmour1": im.LiteralItem(
            slot="BodyArmour1",
            name="Unique Fire Chest",
            base_name=body_base,
            rarity="Unique",
            ilvl=80,
            quality=0,
            unique_lines=["+35% to Fire Resistance", "30% increased Fire Damage"],
        ),
        "Helm1": im.LiteralItem(
            slot="Helm1",
            name="Corrupted Cold Helm",
            base_name=helm_base,
            rarity="Rare",
            ilvl=80,
            quality=0,
            corrupted=True,
            corrupted_implicit_lines=("+15% to Cold Resistance",),
        ),
        "Ring1": im.LiteralItem(
            slot="Ring1",
            name="Implicit Lightning Ring",
            base_name=ring_base,
            rarity="Rare",
            ilvl=80,
            quality=0,
            implicit_lines_override=("+25% to Lightning Resistance",),
        ),
    }
    assert je.count_affinity_items(items, "fire") == 1  # deduped to 1 per item even with 2 fire lines
    assert je.count_affinity_items(items, "cold") == 1  # from corrupted_implicit_lines
    assert je.count_affinity_items(items, "lightning") == 1  # from implicit_lines_override
    assert je.count_affinity_items(items, "resistance") == 3


def test_r1_finding3_mom_pct_no_double_counting() -> None:
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    im.parse_mod_line("12% of Damage is taken from Mana before Life", False, False, loc, glob)
    assert glob["mom_pct"] == pytest.approx(12.0)

    # _normalize_jewel_stats and _normalize_gear_global_stats MUST NOT double-count to 24.0
    totals: dict[str, float] = {}
    sim._normalize_jewel_stats(glob, totals)
    assert totals["mom_pct"] == pytest.approx(12.0)
    norm_gear = sim._normalize_gear_global_stats(glob)
    assert norm_gear["mom_pct"] == pytest.approx(12.0)

    # End-to-end Pale Sovereign's Demand with Anima affinity granting 12% MoM
    geom = je.get_default_geometry()
    s0 = _connected_non_sinister_sockets(geom, count=1)[0]
    psd = je.PaleSovereignsDemandJewel(
        lesser_affinity="lesser impact affinity",
        moderate_affinity="moderate anima affinity",
        greater_affinity="greater anima affinity",
        socket_nid=s0,
    )
    ring_base = next(b.base_name for b in cat.all_base_items().values() if b.item_class == "Rings")
    mana_items = {
        f"Slot{i}": im.LiteralItem(
            slot=f"Ring{i}",
            name=f"Mana{i}",
            base_name=ring_base,
            rarity="Rare",
            ilvl=80,
            quality=0,
            affixes=[im.ValidatedAffix("Rings", "m", "P", 1, (), (10.0,), "+10 to maximum Mana", tags=("mana",))],
        )
        for i in range(1, 7)
    }
    ev = je.evaluate_pale_sovereigns_demand(psd, mana_items)
    assert "dmg_taken_from_mana_before_life_pct" not in ev.stat_totals
    st = _make_minimal_sim_state(shared_nodes=(s0,), jewels={s0: psd}, items=mana_items)
    ws = sim.resolve_character_stats(st, 1)
    assert ws.tree_stats.get("mom_pct", 0.0) == pytest.approx(ev.stat_totals.get("mom_pct", 0.0))


def test_r1_finding4_pale_sovereign_body_es_parsers_and_warnings() -> None:
    geom = je.get_default_geometry()
    s0 = _connected_non_sinister_sockets(geom, count=1)[0]
    body_base = next(b.base_name for b in cat.all_base_items().values() if b.item_class == "Body Armours")
    ring_base = next(b.base_name for b in cat.all_base_items().values() if b.item_class == "Rings")

    # 1. Greater Aegis Affinity ("70% increased Energy Shield from Equipped Body Armour") increases max_es + surfaces conditional warning
    psd_aegis = je.PaleSovereignsDemandJewel(
        lesser_affinity="lesser aegis affinity",
        moderate_affinity="moderate aegis affinity",
        greater_affinity="greater aegis affinity",
        socket_nid=s0,
    )
    body_es = im.LiteralItem(
        slot="BodyArmour1",
        name="ES Chest",
        base_name=body_base,
        rarity="Rare",
        ilvl=82,
        quality=20,
        affixes=[
            im.ValidatedAffix(
                "Body_Armours_int", "m", "P", 1, (), (200.0,), "+200 to maximum Energy Shield", tags=("energy_shield",)
            )
        ],
        computed_local={"es": 200.0},
    )
    es_items = {"BodyArmour1": body_es}
    for sl in ("Helm1", "Gloves1", "Boots1", "Amulet1", "Ring1"):
        es_items[sl] = im.LiteralItem(
            slot=sl,
            name=sl,
            base_name=ring_base,
            rarity="Rare",
            ilvl=80,
            quality=0,
            affixes=[
                im.ValidatedAffix(
                    "Rings", "m", "P", 1, (), (10.0,), "+10 to maximum Energy Shield", tags=("energy_shield",)
                )
            ],
        )
    st_plain = _make_minimal_sim_state(shared_nodes=(s0,), items=es_items)
    st_aegis = _make_minimal_sim_state(shared_nodes=(s0,), jewels={s0: psd_aegis}, items=es_items)
    ws_plain = sim.resolve_character_stats(st_plain, 1)
    ws_aegis = sim.resolve_character_stats(st_aegis, 1)
    assert ws_aegis.tree_stats.get("body_es_pct", 0.0) == pytest.approx(70.0)
    assert ws_aegis.max_es > ws_plain.max_es + 140.0
    assert any("Pale Sovereign's Demand unparsed/conditional bonus line" in w for w in ws_aegis.warnings)

    # 2. High-value unconditional Pale Sovereign lines parse cleanly and are preserved (never dropped to None)
    for line, expected_key in (
        ("+1% to all maximum Resistances", "max_chaos_res"),
        ("33% increased Elemental Resistances", "inc_ele_res_pct"),
        ("10% increased Deflection Rating", "deflect_rating_inc"),
        ("40% increased Stun Buildup", "stun_buildup_inc"),
        ("Add 20% of maximum Energy Shield to your Stun Threshold", "es_to_stun_threshold"),
        ("5% increased Attack and Cast Speed with Fire Skills", "inc_fire_skill_speed"),
        ("12% increased Damage with Bone Skills", "inc_bone_dmg"),
        ("12% increased Spell Area Damage", "inc_spell_area_dmg"),
        ("+0.2 metres to Melee Strike Range", "melee_strike_range_m"),
        ("12% increased Bleeding Duration", "bleed_dur_inc"),
    ):
        loc: dict[str, float] = {}
        glob: dict[str, float] = {}
        im.parse_mod_line(line, False, False, loc, glob)
        assert expected_key in glob, f"Failed to parse {line!r} -> {expected_key!r}"
        assert sim.GEAR_STAT_KEY_MAP.get(expected_key, expected_key) is not None

    # cc_ambush & instant_max_rage_chance_pct are NOT mapped to None
    assert sim.GEAR_STAT_KEY_MAP.get("cc_ambush") == "cc_ambush"
    assert sim.GEAR_STAT_KEY_MAP.get("instant_max_rage_chance_pct") == "instant_max_rage_chance_pct"

    # 33% increased Elemental Resistances scales uncapped net elemental res in _compute_defense_for_ws
    ws_res_base = sim.resolve_character_stats(st_plain, 1, extra_tree_stats={"fire_res": 90.0})
    ws_res_inc = sim.resolve_character_stats(st_plain, 1, extra_tree_stats={"fire_res": 90.0, "inc_ele_res_pct": 33.0})
    def_base = sim._compute_defense_for_ws(st_plain, ws_res_base)
    def_inc = sim._compute_defense_for_ws(st_plain, ws_res_inc)
    assert def_inc.net_fire_res_pct > def_base.net_fire_res_pct


def test_r1_finding5_undying_hate_all_5_abyssal_keystones_and_life_regen_rate() -> None:
    geom = je.get_default_geometry()
    chosen: tuple[str, list[str], str] | None = None
    for sid in _connected_non_sinister_sockets(geom, count=50):
        in_rad = geom.conquered_nodes_in_very_large_radius(sid)
        smalls = sorted((n for n in in_rad if geom.is_small_passive(n)), key=int)
        kss = sorted((n for n in in_rad if n in geom.keystones), key=int)
        if len(smalls) >= 3 and kss:
            chosen = (sid, smalls[:3], kss[0])
            break
    assert chosen is not None
    sid, smalls3, ks_nid = chosen
    alloc = (sid, *smalls3, ks_nid)

    # 1. small_life_regen_rate (3 * 3% = +9%) actually increases life_regen_rate_mult and life_regen_s (100 -> 109)
    uh_regen = je.UndyingHateJewel(
        leader="Kurgal",
        seed=500,
        socket_nid=sid,
        desecrated_mods=(
            je.UndyingHateDesecratedRoll("small_life_regen_rate", 3.0),
            je.UndyingHateDesecratedRoll("small_minion_damage", 4.0),
        ),
    )
    st_plain = _make_minimal_sim_state(shared_nodes=(sid, *smalls3))
    st_kurgal = _make_minimal_sim_state(shared_nodes=alloc, jewels={sid: uh_regen})
    ws_plain = sim.resolve_character_stats(st_plain, 1, extra_tree_stats={"life_regen_flat": 100.0})
    ws_kurgal = sim.resolve_character_stats(st_kurgal, 1, extra_tree_stats={"life_regen_flat": 100.0})
    # Exact PoE2 1.0 Undying Hate rule: non-attribute small passives in radius are replaced with +5 Tribute
    # (losing their original passive stats), while desecrated small_life_regen_rate adds 3 * 3% = +9%.
    st_kurgal_base = _make_minimal_sim_state(
        shared_nodes=alloc,
        jewels={sid: je.UndyingHateJewel(leader="Kurgal", seed=500, socket_nid=sid)},
    )
    ws_kurgal_base = sim.resolve_character_stats(st_kurgal_base, 1, extra_tree_stats={"life_regen_flat": 100.0})
    assert ws_kurgal.life_regen_rate_mult == pytest.approx(ws_kurgal_base.life_regen_rate_mult + 0.09, rel=1e-4)
    assert ws_kurgal.life_regen_s - ws_kurgal_base.life_regen_s == pytest.approx(9.0, abs=0.5)
    assert ws_kurgal.tree_stats.get("minion_inc_dmg") == pytest.approx(12.0)

    # 2. Sacrifice of Mind (Kurgal): 50% less Mana Regen Rate + overflow flag/cap
    assert ws_kurgal.mana_regen_rate_mult == pytest.approx(0.50)
    assert ws_kurgal.mana_regen_overflow is True
    assert ws_kurgal.mana_regen_overflow_cap == pytest.approx(2.0 * ws_kurgal.max_mana)
    assert ws_kurgal.mana_regen_s < ws_plain.mana_regen_s * 0.60

    # 3. Sacrifice of Blood (Tecrod): 1.20x life cost + steady-state regen (life_spent_per_s * 4 / 16)
    uh_tecrod = je.UndyingHateJewel(leader="Tecrod", seed=500, socket_nid=sid)
    st_tecrod = _make_minimal_sim_state(shared_nodes=alloc, jewels={sid: uh_tecrod})
    ws_tecrod = sim.resolve_character_stats(st_tecrod, 1, extra_tree_stats={"life_spent_per_s": 80.0})
    assert ws_tecrod.life_cost_mult == pytest.approx(1.20)
    assert ws_tecrod.life_regen_s >= 20.0  # (80 * 4) / 16 = 20.0 life/s

    # 4. Sacrifice of Flesh (Amanamu): 1/0.80 1-shot life EHP buffer + 0.30/4s deferred drain
    uh_amanamu = je.UndyingHateJewel(leader="Amanamu", seed=500, socket_nid=sid)
    st_amanamu = _make_minimal_sim_state(shared_nodes=alloc, jewels={sid: uh_amanamu})
    ws_am_base = sim.resolve_character_stats(st_plain, 1)
    ws_am = sim.resolve_character_stats(st_amanamu, 1)
    assert ws_am.has_sacrifice_of_flesh is True
    assert ws_am.sacrifice_of_flesh_deferred_drain_per_s(1000.0) == pytest.approx(75.0)
    def_am_base = sim._compute_defense_for_ws(st_plain, ws_am_base)
    def_am = sim._compute_defense_for_ws(st_amanamu, ws_am)
    ehp_base = sim._estimate_pob2_total_ehp(def_am_base, ws_am_base, is_campaign=False)
    ehp_am = sim._estimate_pob2_total_ehp(def_am, ws_am, is_campaign=False)
    assert ehp_am == pytest.approx(ehp_base * 1.25, rel=0.05)

    # 5. Sacrifice of Loyalty (Kulemak): 0.75x undead minion life, 0% more dmg without minions, 1% per 2 power with minions
    uh_kulemak = je.UndyingHateJewel(leader="Kulemak", seed=500, socket_nid=sid)
    st_kulemak = _make_minimal_sim_state(shared_nodes=alloc, jewels={sid: uh_kulemak})
    ws_kul_0 = sim.resolve_character_stats(st_kulemak, 1)
    ws_kul_20 = sim.resolve_character_stats(st_kulemak, 1, extra_tree_stats={"undead_minion_power": 20.0})
    assert ws_kul_0.undead_minion_life_mult == pytest.approx(0.75)
    assert ws_kul_0.sacrifice_of_loyalty_more_dmg_mult == pytest.approx(1.0)
    assert ws_kul_20.sacrifice_of_loyalty_more_dmg_mult == pytest.approx(1.10)

    # 6. Sacrifice of Sight (Ulaman): 0.75x projectile hit mult + fork/chain/terrain-chain 0.25 metadata
    uh_ulaman = je.UndyingHateJewel(leader="Ulaman", seed=500, socket_nid=sid)
    st_ulaman = _make_minimal_sim_state(shared_nodes=alloc, jewels={sid: uh_ulaman})
    ws_ul = sim.resolve_character_stats(st_ulaman, 1)
    assert ws_ul.sacrifice_of_sight_proj_hit_mult == pytest.approx(0.75)
    assert ws_ul.sacrifice_of_sight_fork_chance == pytest.approx(0.25)
    assert ws_ul.sacrifice_of_sight_chain_chance == pytest.approx(0.25)
    assert ws_ul.sacrifice_of_sight_terrain_chain_chance == pytest.approx(0.25)
    # Non-projectile melee skill unaffected; projectile skill multiplied by 0.75
    tpl_melee_base = sim._build_skill_hit_template(ws_am_base, st_plain.skills[0], context="boss")
    tpl_melee_ul = sim._build_skill_hit_template(ws_ul, st_ulaman.skills[0], context="boss")
    assert tpl_melee_ul.base_global_more == pytest.approx(tpl_melee_base.base_global_more)
    proj_eq = sim.EquippedSkill("Whirling Blades", gem_lv=20, quality=20, role="clear")
    if not cat.load_skill_spec(proj_eq.name).is_projectile:
        proj_eq = sim.EquippedSkill("Lightning Arrow", gem_lv=20, quality=20, role="clear")
    assert cat.load_skill_spec(proj_eq.name).is_projectile
    tpl_proj_base = sim._build_skill_hit_template(ws_am_base, proj_eq, context="boss")
    tpl_proj_ul = sim._build_skill_hit_template(ws_ul, proj_eq, context="boss")
    assert tpl_proj_ul.base_global_more == pytest.approx(tpl_proj_base.base_global_more * 0.75, rel=1e-5)


def test_r1_finding6_conquered_notables_stripped_and_warned() -> None:
    geom = je.get_default_geometry()
    # Find a socket with an allocated notable in Very Large radius that actually has numeric tree stats
    chosen: tuple[str, str] | None = None
    spec = specs.get_build_spec("chayula_dagger")
    profile = sim._build_archetype_profile(spec, (sim.EquippedSkill("Blade of Night", 20, 20, role="clear"),))
    for sid in _connected_non_sinister_sockets(geom, count=50):
        in_rad = geom.conquered_nodes_in_very_large_radius(
            sid, include_small=False, include_attribute=False, include_notable=True, include_keystone=False
        )
        for nnid in sorted(in_rad, key=int):
            _, pairs = sim._cached_node_delta(nnid, profile, spec.class_name, spec.tree_root)
            if pairs and any(abs(v) > 0.0 for _, v in pairs):
                chosen = (sid, nnid)
                break
        if chosen is not None:
            break
    assert chosen is not None
    sid, notable_nid = chosen

    st_plain = _make_minimal_sim_state(shared_nodes=(sid, notable_nid))
    ht = je.HeroicTragedyJewel("Vorana", 1337, sid)
    uh = je.UndyingHateJewel("Amanamu", 1337, sid)
    ws_plain = sim.resolve_character_stats(st_plain, 1)
    ws_ht = sim.resolve_character_stats(_make_minimal_sim_state(shared_nodes=(sid, notable_nid), jewels={sid: ht}), 1)
    ws_uh = sim.resolve_character_stats(_make_minimal_sim_state(shared_nodes=(sid, notable_nid), jewels={sid: uh}), 1)

    _, pairs = sim._cached_node_delta(notable_nid, profile, spec.class_name, spec.tree_root)
    k0, v0 = next((k, v) for k, v in pairs if abs(v) > 0.0)
    assert ws_plain.tree_stats.get(k0, 0.0) == pytest.approx(v0)
    ht_eval = je.evaluate_heroic_tragedy(ht, (sid, notable_nid), geom)
    uh_eval = je.evaluate_undying_hate(uh, (sid, notable_nid), geom)
    assert notable_nid in ht_eval.replaced_notables
    assert notable_nid in uh_eval.replaced_notables
    assert not any("per-seed notable replacements are unmodeled" in w for w in ws_ht.warnings)
    assert not any("per-seed notable replacements are unmodeled" in w for w in ws_uh.warnings)


def test_r1_finding7_stage_export_shares_voices_and_historic_legality() -> None:
    geom = je.get_default_geometry()
    s0, s1 = _connected_non_sinister_sockets(geom, count=2)
    sin0 = je.SINISTER_JEWEL_SOCKET_ORDER[0]

    # Accepts valid Voices-unlocked Sinister sockets
    v2 = je.VoicesJewel(2, s0)
    nested = je.StandardRareJewel("Ruby", sin0, (je.RareJewelMod("inc_phys", 10.0, "prefix", 0.5),))
    jmap = se._validate_exported_jewels([v2, nested], {s0}, geom)
    assert sin0 in jmap and s0 in jmap

    # Rejects Sinister socket NOT unlocked by Voices
    nested_bad = je.StandardRareJewel(
        "Ruby", je.SINISTER_JEWEL_SOCKET_ORDER[2], (je.RareJewelMod("inc_phys", 10.0, "prefix", 0.5),)
    )
    with pytest.raises(ValueError, match="Sinister"):
        se._validate_exported_jewels([v2, nested_bad], {s0}, geom)

    # Rejects Heroic Tragedy + Undying Hate together (Historic Limit: 1)
    ht = je.HeroicTragedyJewel("Vorana", 1000, s0)
    uh = je.UndyingHateJewel("Amanamu", 1000, s1)
    with pytest.raises(ValueError, match="Historic"):
        se._validate_exported_jewels([ht, uh], {s0, s1}, geom)


def test_r1_finding8_voices_official_slot_order_and_invalid_variant_rejection() -> None:
    geom = je.get_default_geometry()
    s0 = _connected_non_sinister_sockets(geom, count=1)[0]
    assert je.SINISTER_JEWEL_SOCKET_ORDER == ("62152", "26178", "23960", "39087", "3367")
    assert je.VoicesJewel(3, s0).effective_sinister_sockets() == ("62152", "26178", "23960")

    # Invalid variants return () from effective_sinister_sockets and raise ValueError in pricing/serde
    for bad_v in (1, 5):
        vj = je.VoicesJewel(bad_v, s0)
        assert vj.effective_sinister_sockets() == ()
        with pytest.raises(ValueError):
            je.estimate_jewel_price_div(vj)
        with pytest.raises(ValueError):
            je.serialize_jewel_dict(vj)
        disc_rep = geom.validate_disconnected_allocations({s0}, ["62152"], [vj])
        assert not disc_rep.valid
    for bad_t in (True, 2.5):
        with pytest.raises(TypeError):
            je.VoicesJewel(bad_t, s0)  # type: ignore[arg-type]

    # Mismatched allocated_sinister_sockets length also returns () from effective_sinister_sockets
    v_mis = je.VoicesJewel(3, s0, allocated_sinister_sockets=("62152", "26178"))
    assert v_mis.effective_sinister_sockets() == ()
    assert not geom.validate_disconnected_allocations({s0}, ["62152"], [v_mis]).valid


def test_r1_finding9_split_personality_per_ws_scoping_no_bootstrap_and_voices_sinister() -> None:
    geom = je.get_default_geometry()
    tg = TreeGraph("Monk", roots=("44683",))
    monk_root = "44683"
    sorc_root = "54447"
    sorc_nb = tg.adj[sorc_root][0]

    # Pick a socket reachable from Monk root, and a socket closer to Sorceress root
    s_monk = _connected_non_sinister_sockets(geom, count=1)[0]
    path_monk_to_s0 = tg.shortest_path({monk_root}, s_monk)
    assert path_monk_to_s0 is not None
    # 1. WS1-only Split Personality MUST NOT leak to WS2
    sp_ws1 = je.SplitPersonalityJewel("Sorceress", s_monk)
    st_leak = sim.BuildState(
        spec=specs.get_build_spec("chayula_dagger"),
        stage=next(s for s in specs.get_build_spec("chayula_dagger").stages if s.tier == "chase"),
        ascendancy_id="",
        asc_nodes=(),
        items={},
        skills=(sim.EquippedSkill("Blade of Night", gem_lv=20, quality=20, role="clear"),),
        shared_nodes=(monk_root,),
        ws1_nodes=tuple(n for n in path_monk_to_s0 if n != monk_root) + (sorc_nb,),
        ws2_nodes=(sorc_nb,),  # WS2 does NOT allocate s_monk!
        jewels={s_monk: sp_ws1},
    )
    viols_leak: list[str] = []
    sim._validate_tree_ascendancy_and_disconnected(st_leak, viols_leak)
    assert any("WS2 passive tree disconnected" in v for v in viols_leak), viols_leak
    assert not any("WS1 passive tree disconnected" in v for v in viols_leak), viols_leak

    # 2. Self-bootstrapping Split Personality (socket only connected to Sorceress root, NOT Monk root) MUST fail
    s_sorc = min(
        _connected_non_sinister_sockets(geom, count=50),
        key=lambda sid: len(tg.shortest_path({sorc_root}, sid) or [0] * 999),
    )
    path_sorc_to_s = tg.shortest_path({sorc_root}, s_sorc)
    assert path_sorc_to_s is not None
    st_boot = _make_minimal_sim_state(
        class_name="Monk",
        shared_nodes=(monk_root, *(n for n in path_sorc_to_s if n != sorc_root)),
        jewels={s_sorc: je.SplitPersonalityJewel("Sorceress", s_sorc)},
    )
    viols_boot: list[str] = []
    sim._validate_tree_ascendancy_and_disconnected(st_boot, viols_boot)
    assert any("disconnected" in v for v in viols_boot), viols_boot

    # 3. PoE2 1.0 (Jewels.txt:1323 / Keywords.txt:6382): Unique Jewels cannot be socketed in Sinister Jewel Sockets.
    #    Voices-unlocked Sinister socket rejects Split Personality, while accepting a StandardRareJewel.
    sin0 = je.SINISTER_JEWEL_SOCKET_ORDER[0]
    v2 = je.VoicesJewel(2, s_monk)
    sp_sin = je.SplitPersonalityJewel("Sorceress", sin0)
    val_vsp = je.validate_jewel_loadout([v2, sp_sin], "chase", set(path_monk_to_s0), geom, disconnected_nodes=[sorc_nb])
    assert not val_vsp.valid
    assert any("Sinister Jewel socket" in e for e in val_vsp.errors), val_vsp.errors
    st_vsp = _make_minimal_sim_state(
        class_name="Monk",
        shared_nodes=tuple(path_monk_to_s0),
        disconnected_nodes=(sorc_nb,),
        jewels={s_monk: v2, sin0: sp_sin},
    )
    viols_vsp: list[str] = []
    sim._validate_tree_ascendancy_and_disconnected(st_vsp, viols_vsp)
    assert viols_vsp, "Expected Split Personality inside Voices-unlocked Sinister socket to be rejected"

    rare_sin = je.StandardRareJewel(
        base_type="Emerald",
        socket_nid=sin0,
        mods=(je.RareJewelMod("attack_speed", 3.0, "suffix", 0.5),),
    )
    val_rare = je.validate_jewel_loadout([v2, rare_sin], "chase", set(path_monk_to_s0), geom)
    assert val_rare.valid, val_rare.errors
    st_rare = _make_minimal_sim_state(
        class_name="Monk",
        shared_nodes=tuple(path_monk_to_s0),
        jewels={s_monk: v2, sin0: rare_sin},
    )
    viols_rare: list[str] = []
    sim._validate_tree_ascendancy_and_disconnected(st_rare, viols_rare)
    assert viols_rare == [], viols_rare


def test_r1_finding10_grand_spectrum_3_cap_consistency_in_sim() -> None:
    geom = je.get_default_geometry()
    sockets = _connected_non_sinister_sockets(geom, count=4)
    tg = TreeGraph("Monk", roots=("44683",))
    tree_nodes: set[str] = {"44683"}
    for sid in sockets:
        p = tg.shortest_path(tree_nodes, sid)
        assert p is not None
        tree_nodes.update(p)

    # 4 Grand Spectrums where the 4th has a unique corrupt_implicit (+10 chaos_res)
    gs_map = {
        sockets[0]: je.GrandSpectrumJewel("ruby", sockets[0]),
        sockets[1]: je.GrandSpectrumJewel("emerald", sockets[1]),
        sockets[2]: je.GrandSpectrumJewel("sapphire", sockets[2]),
        sockets[3]: je.GrandSpectrumJewel("ruby", sockets[3], corrupt_implicit=je.CorruptImplicit("chaos_res", 7.0)),
    }
    st = _make_minimal_sim_state(shared_nodes=tuple(tree_nodes), jewels=gs_map)
    ws = sim.resolve_character_stats(st, 1)
    # 4th copy's corrupted implicit MUST NOT be applied beyond GRAND_SPECTRUM_LIMIT (3)
    assert ws.tree_stats.get("chaos_res", 0.0) == pytest.approx(0.0)
    # Structural validation flags Limit: 3 violation
    viols: list[str] = []
    sim._validate_tree_ascendancy_and_disconnected(st, viols)
    assert any("grand_spectrum" in v and "Limit: 3" in v for v in viols), viols


def test_r1_finding11_the_adorned_validation_and_max_es_clamp() -> None:
    geom = je.get_default_geometry()
    s0 = _connected_non_sinister_sockets(geom, count=1)[0]

    # 1. Uncultivated The Adorned rejects non-zero rare_effect_pct in BOTH validate_jewel_mechanics & roll_policy
    bad_uncult = je.TheAdornedJewel(effect_pct=70.0, socket_nid=s0, rare_effect_pct=16.0, is_cultivated=False)
    assert je.validate_jewel_mechanics(bad_uncult, geom)
    assert rp.validate_jewel_roll_realism(bad_uncult, "chase")

    # Valid uncultivated The Adorned defaults rare_effect_pct=0.0 and passes both
    ok_uncult = je.TheAdornedJewel(effect_pct=70.0, socket_nid=s0)
    assert ok_uncult.rare_effect_pct == 0.0
    assert je.validate_jewel_mechanics(ok_uncult, geom) == []
    assert rp.validate_jewel_roll_realism(ok_uncult, "late") == []

    # 2. Negative flat_max_es from cultivated The Adorned on a 0-ES build clamps max_es >= 0.0 (even with EB)
    cult_neg_es = je.TheAdornedJewel(
        effect_pct=13.0,
        socket_nid=s0,
        rare_effect_pct=20.0,
        is_cultivated=True,
        cultivated_penalty_key="flat_max_es",
        cultivated_penalty_value=-30.0,
    )
    st_0es = _make_minimal_sim_state(shared_nodes=(s0,), jewels={s0: cult_neg_es})
    ws_0es = sim.resolve_character_stats(st_0es, 1)
    assert ws_0es.max_es == pytest.approx(0.0)
    st_0es_eb = _make_minimal_sim_state(shared_nodes=(s0, sim.KS_ELDRITCH_BATTERY), jewels={s0: cult_neg_es})
    ws_plain = sim.resolve_character_stats(_make_minimal_sim_state(shared_nodes=(s0,)), 1)
    ws_eb = sim.resolve_character_stats(st_0es_eb, 1)
    assert ws_eb.max_es == pytest.approx(0.0)
    assert ws_eb.max_mana == pytest.approx(ws_plain.max_mana)


def test_r2_nit1_stage_export_voices_strict_sinister_sockets_validation() -> None:
    geom = je.get_default_geometry()
    s0 = _connected_non_sinister_sockets(geom, count=1)[0]

    # Valid variants round-trip cleanly
    for valid_ss in (2, 3, 4):
        vj = je.VoicesJewel(sinister_sockets=valid_ss, socket_nid=s0)
        payload = se.serialize_jewel(vj)
        assert payload["sinister_sockets"] == valid_ss
        assert type(payload["sinister_sockets"]) is int
        roundtrip = se.deserialize_jewel(payload)
        assert isinstance(roundtrip, je.VoicesJewel)
        assert roundtrip.sinister_sockets == valid_ss

    # Non-int types raise TypeError; out-of-range ints raise ValueError (matching VoicesJewel.__post_init__).
    for bad_type in (2.5, True, False):
        bad_jewel = je.VoicesJewel(sinister_sockets=2, socket_nid=s0)
        object.__setattr__(bad_jewel, "sinister_sockets", bad_type)
        with pytest.raises(TypeError, match="sinister_sockets"):
            se.serialize_jewel(bad_jewel)
        with pytest.raises(TypeError, match="sinister_sockets"):
            se.deserialize_jewel({"family": "voices", "socket_nid": s0, "sinister_sockets": bad_type})
    for bad_int in (1, 5, 0, -1):
        bad_jewel = je.VoicesJewel(sinister_sockets=2, socket_nid=s0)
        object.__setattr__(bad_jewel, "sinister_sockets", bad_int)
        with pytest.raises(ValueError, match="sinister_sockets"):
            se.serialize_jewel(bad_jewel)
        with pytest.raises(ValueError, match="sinister_sockets"):
            se.deserialize_jewel({"family": "voices", "socket_nid": s0, "sinister_sockets": bad_int})


def test_r2_nit2_sim_warns_on_unconsumed_pale_sovereign_stat_keys() -> None:
    geom = je.get_default_geometry()
    s0 = _connected_non_sinister_sockets(geom, count=1)[0]
    ring_base = next(b.base_name for b in cat.all_base_items().values() if b.item_class == "Rings")

    def _gear(tag: str, count: int) -> dict[str, im.LiteralItem]:
        return {
            f"Slot{i}": im.LiteralItem(
                slot=f"Ring{i}",
                name=f"Item{i}",
                base_name=ring_base,
                rarity="Rare",
                ilvl=80,
                quality=0,
                affixes=[im.ValidatedAffix("Rings", "m", "P", 1, (), (10.0,), "+10 test", tags=(tag,))],
            )
            for i in range(1, count + 1)
        }

    # Verify es_to_ailment_threshold, es_to_stun_threshold, instant_max_rage_chance_pct, cc_ambush all warn cleanly
    cases = (
        ("moderate aegis affinity", "energy_shield", 4, {"es_to_ailment_threshold", "es_to_stun_threshold"}),
        ("moderate berserk affinity", "attack", 3, {"instant_max_rage_chance_pct"}),
        ("moderate skulking affinity", "critical", 3, {"cc_ambush"}),
    )
    for mod_aff, tag, n_items, expected_keys in cases:
        psd = je.PaleSovereignsDemandJewel(
            lesser_affinity="lesser impact affinity",
            moderate_affinity=mod_aff,
            socket_nid=s0,
        )
        st = _make_minimal_sim_state(shared_nodes=(s0,), jewels={s0: psd}, items=_gear(tag, n_items))
        ws = sim.resolve_character_stats(st, 1)
        for key in expected_keys:
            assert any(
                "Pale Sovereign's Demand unmodeled/unconsumed stat key in sim" in w and key in w for w in ws.warnings
            ), (mod_aff, key, ws.warnings)


def test_r2_nit3_affinity_eligibility_excludes_jewel_slots_and_bases() -> None:
    ring_base = next(b.base_name for b in cat.all_base_items().values() if b.item_class == "Rings")
    ring_item = im.LiteralItem(
        slot="Ring1",
        name="Fire Ring",
        base_name=ring_base,
        rarity="Rare",
        ilvl=80,
        quality=0,
        affixes=[im.ValidatedAffix("Rings", "f", "S", 1, (), (20.0,), "+20% to Fire Resistance", tags=("fire",))],
    )
    jewel_slot_item = im.LiteralItem(
        slot="jewel_1",
        name="Crimson Jewel",
        base_name="Ruby",
        rarity="Rare",
        ilvl=80,
        quality=0,
        affixes=[im.ValidatedAffix("Jewels", "f", "S", 1, (), (10.0,), "+10% to Fire Resistance", tags=("fire",))],
    )
    jewel_base_non_jewel_slot = im.LiteralItem(
        slot="Misc1",
        name="Misplaced Ruby",
        base_name="Ruby",
        rarity="Rare",
        ilvl=80,
        quality=0,
        affixes=[im.ValidatedAffix("Jewels", "f", "S", 1, (), (10.0,), "+10% to Fire Resistance", tags=("fire",))],
    )
    assert je._is_affinity_eligible_item(ring_item) is True
    assert je._is_affinity_eligible_item(jewel_slot_item) is False
    assert je._is_affinity_eligible_item(jewel_base_non_jewel_slot) is False
    assert je.count_affinity_items([jewel_slot_item], "fire") == 0
    assert je.count_affinity_items([jewel_base_non_jewel_slot], "fire") == 0
    assert je.count_affinity_items([ring_item, jewel_slot_item, jewel_base_non_jewel_slot], "fire") == 1
