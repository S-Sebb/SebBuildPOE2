"""Priority-1 regression tests for Monk Weapon Set 1/2 splitting, 62001 Sharpened Storm, and public tech."""

from __future__ import annotations

import json
from pathlib import Path

from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.invoker import items as v7it
from sebbuild_poe2.invoker import sim as v7sim
from sebbuild_poe2.invoker import sim_base as v10


def test_priority1_dagger_proj_decay_wither_archon_parsing_and_scoping() -> None:
    """Verify Priority-1 notables parse cleanly without leaking projectile stats into melee Shadow Assault."""
    inv_map = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)

    # 62001 Sharpened Storm: Dagger Skills have 20% chance to double number of Projectiles fired
    ss = inv_map["62001"]
    assert ss.name == "Sharpened Storm"
    assert ss.clear.get("dagger_proj_double_chance") == 20.0
    assert ss.unparsed_lines == ()
    assert "crit_multi" not in ss.flat_stats and "inc_attack" not in ss.flat_stats

    # 56366 Perandus Heirloom: +0.4m dagger strike range + 20% inc Projectile Speed while wielding a Dagger
    ph = inv_map["56366"]
    assert ph.utility.get("proj_speed_inc") == 20.0
    assert ph.unparsed_lines == ()

    # 2226 Apostle of Decay & 14799 Necrolyte
    assert inv_map["2226"].offence.get("inc_decay") == 41.0
    assert inv_map["14799"].clear.get("necrolyte_decay_spread") == 20.0

    # 44373 Wither Away & 4423 Blighted Blade
    wa = inv_map["44373"]
    assert wa.offence.get("wither_mag_inc") == 20.0
    assert wa.offence.get("wither_presence") == 1.0
    assert inv_map["4423"].offence.get("blighted_blade_wither") == 50.0

    # Projectile CDB/Damage notables MUST NOT leak into global crit_multi or inc_attack (Shadow Assault!)
    for nid, exp_key, exp_val in (
        ("4709", "proj_cdb_close_2m", 50.0),  # Near Sighted
        ("5802", "proj_cdb_close_2m", 25.0),  # Stand and Deliver
        ("47560", "proj_add_chance", 24.0),  # Multi Shot
    ):
        pn = inv_map[nid]
        assert pn.flat_stats.get(exp_key) == exp_val
        assert "crit_multi" not in pn.flat_stats
        assert "inc_attack" not in pn.flat_stats
        assert "inc_melee" not in pn.flat_stats

    # Archon notables strictly scoped
    assert inv_map["31773"].utility.get("archon_rec_faster") == 25.0
    assert inv_map["59070"].utility.get("archon_dur_inc") == 30.0
    assert "all_res" not in inv_map["41394"].flat_stats
    assert "move_speed" not in inv_map["41394"].flat_stats

    # Whole-tree zero-value audit stays 100% clean
    rep = ta.audit_tree_zero_value(tp.INVOKER_DAGGER_PROFILE)
    assert rep.passed, f"Unexpected audit failures: {rep.unexplained_zero_nodes[:5]}"


def test_winters_bite_and_benevolence_priority1_constructors() -> None:
    """Verify Priority-1 Winter's Bite (1.0.1 Runeforged) and Benevolence item constructors."""
    wb = v7it.make_winters_bite(runeforged=True)
    assert wb.base_name == "Runeforged Glass Shank"
    assert wb.computed_local["phys_min"] == 0.0 and wb.computed_local["phys_max"] == 0.0
    assert wb.computed_local["aps"] == 1.85
    assert wb.computed_local["crit_chance"] == 15.0
    assert wb.computed_global["cold_damage_can_impale"] == 1.0
    assert any("no more than once per enemy" in ln for ln in wb.unique_lines)

    ben = v7it.make_benevolence(tier="late")
    assert ben.base_name == "Commander Sword"
    assert ben.computed_local["chaos_min"] == 144.0 and ben.computed_local["chaos_max"] == 295.0
    assert ben.computed_global["chaos_incarnate"] == 1.0
    assert ben.computed_global["benevolence_ignite_mag_inc"] == 250.0


def test_monk_ws_split_legality_invariants() -> None:
    """Verify PoE2 1.0+ Monk Weapon Set 1/2 legality checks (caps, sockets, keystones, Belmund's Bane, connectivity)."""
    res_doc = json.loads(Path("data/results/invoker_results.json").read_text(encoding="utf-8"))
    late = res_doc["v8_2_nested"]["late"]
    nodes = list(late.get("jewel_base_nodes") or late["nodes"])
    disc = list(late.get("disconnected_nodes") or ())

    # Empty split is always legal
    ok, _ = v7sim.validate_monk_ws_split(nodes, [], [], max_ws_pts=24, disconnected_nodes=disc)
    assert ok

    # Unbalanced split rejected
    ok, err = v7sim.validate_monk_ws_split(nodes, ["62001"], [], max_ws_pts=24, disconnected_nodes=disc)
    assert not ok and "Unbalanced" in err

    # Belmund's Bane blocks combat WS1/WS2 split
    ok, err = v7sim.validate_monk_ws_split(
        nodes, ["62001"], [nodes[-1]], max_ws_pts=24, disconnected_nodes=disc, use_belmunds_bane=True
    )
    assert not ok and "Belmund" in err

    # Jewel socket in WS2 rejected
    sock = next(n for n in nodes if n in v10.JEWEL_NODES)
    ok, err = v7sim.validate_monk_ws_split(nodes, ["62001"], [sock], max_ws_pts=24, disconnected_nodes=disc)
    assert not ok and "Jewel" in err

    # Keystone in WS2 rejected
    ks = next((n for n in nodes if (v10.RAW_NODES.get(n) or {}).get("isKeystone")), None)
    if ks is not None:
        ok, err = v7sim.validate_monk_ws_split(nodes, ["62001"], [ks], max_ws_pts=24, disconnected_nodes=disc)
        assert not ok and "Keystone" in err


def test_sharpened_storm_strictly_scoped_to_projectile_whirling_blades() -> None:
    """Verify 62001 Sharpened Storm boosts Whirling Blades projectile count and leaves Blade of Night / SA melee untouched."""
    from sebbuild_poe2.invoker import builder as inv_b
    from sebbuild_poe2.invoker import optimizer as inv_opt

    res_doc = json.loads(Path("data/results/invoker_results.json").read_text(encoding="utf-8"))
    pack = res_doc["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(pack)

    # On Mid (clears with melee Blade of Night, bosses with melee Shadow Assault), adding 62001 MUST NOT change either DPS!
    mid = dict(pack["mid"])
    mid_base_nodes = list(mid.get("jewel_base_nodes") or mid["nodes"])
    r_mid_0 = inv_opt._eval_endgame_record_on_tmap(
        mid, "mid", travel_map=tmaps[8], detailed=True, skip_diagnostics=True
    )
    assert r_mid_0 is not None
    mid_plus = dict(mid)
    mid_plus["jewel_base_nodes"] = sorted(set(mid_base_nodes) | {"62001"}, key=int)
    mid_plus["nodes"] = sorted(set(mid_plus["jewel_base_nodes"]) | set(mid.get("disconnected_nodes") or ()), key=int)
    r_mid_1 = inv_opt._eval_endgame_record_on_tmap(
        mid_plus, "mid", travel_map=tmaps[8], detailed=True, skip_diagnostics=True
    )
    assert r_mid_1 is not None
    assert r_mid_1["offense"]["sustained_boss_dps"] == r_mid_0["offense"]["sustained_boss_dps"]
    assert r_mid_1["clearing"]["clear_dps"] == r_mid_0["clearing"]["clear_dps"]

    # On Chase (uses projectile Whirling Blades for clear & boss battery), adding 62001 increases BOTH Expedition Clear
    # and Boss battery DPS cleanly!
    chase = dict(pack["chase"])
    chase_base_nodes = list(chase.get("jewel_base_nodes") or chase["nodes"])
    r_chase_0 = inv_opt._eval_endgame_record_on_tmap(
        chase, "chase", travel_map=tmaps[10], detailed=True, skip_diagnostics=True
    )
    assert r_chase_0 is not None
    chase_ss = dict(chase)
    chase_ss["jewel_base_nodes"] = sorted(set(chase_base_nodes) | {"62001"}, key=int)
    chase_ss["nodes"] = sorted(set(chase_ss["jewel_base_nodes"]) | set(chase.get("disconnected_nodes") or ()), key=int)
    r_chase_1 = inv_opt._eval_endgame_record_on_tmap(
        chase_ss, "chase", travel_map=tmaps[10], detailed=True, skip_diagnostics=True
    )
    assert r_chase_1 is not None
    assert r_chase_1["clearing"]["expedition_clear_dps"] > r_chase_0["clearing"]["expedition_clear_dps"]
    assert r_chase_1["offense"]["sustained_boss_dps"] > r_chase_0["offense"]["sustained_boss_dps"]
