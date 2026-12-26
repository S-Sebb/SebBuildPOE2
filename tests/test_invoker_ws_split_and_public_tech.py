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

    # Archon notables strictly scoped — ZERO leak into unconditional resists or ES recharge start!
    assert inv_map["31773"].utility.get("archon_rec_faster") == 25.0
    assert inv_map["59070"].utility.get("archon_dur_inc") == 30.0
    assert inv_map["41394"].defence.get("archon_all_res") == 20.0
    for k_leak in ("all_res", "fire_res", "cold_res", "light_res", "move_speed"):
        assert k_leak not in inv_map["41394"].flat_stats
    assert inv_map["43633"].defence.get("archon_es_start") == 20.0
    assert "faster_es_recharge_start" not in inv_map["43633"].flat_stats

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
    pack = res_doc["v8_2_nested"]
    # Pick a stage that allocates at least one jewel socket (Chase has 4 sockets; Late may have 0 sockets).
    stage_rec = next(
        pack[tk]
        for tk in ("chase", "mid", "early", "late")
        if any(n in v10.JEWEL_NODES for n in (pack[tk].get("jewel_base_nodes") or pack[tk]["nodes"]))
    )
    nodes = list(stage_rec.get("jewel_base_nodes") or stage_rec["nodes"])
    disc = list(stage_rec.get("disconnected_nodes") or ())
    ext_ws1 = next(
        n
        for n in sorted((k for k in v10.RAW_NODES if k.isdigit()), key=int)
        if n not in nodes
        and n not in disc
        and n not in v10.JEWEL_NODES
        and not (v10.RAW_NODES.get(n) or {}).get("isKeystone")
    )

    # Empty split is always legal
    ok, _ = v7sim.validate_monk_ws_split(nodes, [], [], max_ws_pts=24, disconnected_nodes=disc)
    assert ok

    # Unbalanced split rejected
    ok, err = v7sim.validate_monk_ws_split(nodes, [ext_ws1], [], max_ws_pts=24, disconnected_nodes=disc)
    assert not ok and "Unbalanced" in err

    # Belmund's Bane blocks combat WS1/WS2 split
    ok, err = v7sim.validate_monk_ws_split(
        nodes, [ext_ws1], [nodes[-1]], max_ws_pts=24, disconnected_nodes=disc, use_belmunds_bane=True
    )
    assert not ok and "Belmund" in err

    # Jewel socket in WS2 rejected
    sock = next(n for n in nodes if n in v10.JEWEL_NODES)
    ok, err = v7sim.validate_monk_ws_split(nodes, [ext_ws1], [sock], max_ws_pts=24, disconnected_nodes=disc)
    assert not ok and "Jewel" in err

    # Keystone in WS2 rejected
    ks = next((n for n in nodes if (v10.RAW_NODES.get(n) or {}).get("isKeystone")), None)
    if ks is not None:
        ok, err = v7sim.validate_monk_ws_split(nodes, [ext_ws1], [ks], max_ws_pts=24, disconnected_nodes=disc)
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

    # On Chase (uses projectile Whirling Blades for clear & boss battery), having 62001 vs without 62001
    # strictly increases uncapped Whirling Blades clear DPS and never reduces boss DPS!
    chase = dict(pack["chase"])
    chase_base_nodes = list(chase.get("jewel_base_nodes") or chase["nodes"])
    chase_no_ss = dict(chase)
    chase_no_ss["jewel_base_nodes"] = sorted(set(chase_base_nodes) - {"62001"}, key=int)
    chase_no_ss["nodes"] = sorted(
        set(chase_no_ss["jewel_base_nodes"]) | set(chase.get("disconnected_nodes") or ()), key=int
    )
    r_chase_0 = inv_opt._eval_endgame_record_on_tmap(
        chase_no_ss, "chase", travel_map=tmaps[10], detailed=True, skip_diagnostics=True
    )
    assert r_chase_0 is not None
    chase_ss = dict(chase)
    chase_ss["jewel_base_nodes"] = sorted(set(chase_base_nodes) | {"62001"}, key=int)
    chase_ss["nodes"] = sorted(set(chase_ss["jewel_base_nodes"]) | set(chase.get("disconnected_nodes") or ()), key=int)
    r_chase_1 = inv_opt._eval_endgame_record_on_tmap(
        chase_ss, "chase", travel_map=tmaps[10], detailed=True, skip_diagnostics=True
    )
    assert r_chase_1 is not None
    assert r_chase_1["clearing"]["raw_uncapped_clear_dps"] > r_chase_0["clearing"]["raw_uncapped_clear_dps"]
    assert r_chase_1["offense"]["sustained_boss_dps"] >= r_chase_0["offense"]["sustained_boss_dps"]
    assert r_chase_1["clearing"]["expedition_clear_dps"] >= r_chase_0["clearing"]["expedition_clear_dps"]

    # On Late: if Late clears with melee Blade of Night, 62001 leaves it untouched;
    # when configured with projectile Whirling Blades clear, adding 62001 strictly increases WB clear DPS!
    from sebbuild_poe2.invoker import fun_comfort_select as fcs

    late = dict(pack["late"])
    l_ws1 = set(late.get("weapon_set_1_nodes") or ())
    l_ws2 = set(late.get("weapon_set_2_nodes") or ())
    set1_base = sorted((set(late["nodes"]) - l_ws2) | l_ws1, key=int)
    if str(late.get("clear_skill_mode") or "blade_of_night") != "whirling_blades":
        l_melee0 = dict(
            late,
            nodes=sorted(set(set1_base) - {"62001"}, key=int),
            jewel_base_nodes=sorted(set(set1_base) - {"62001"}, key=int),
            weapon_set_1_nodes=[],
            weapon_set_2_nodes=[],
        )
        l_melee1 = dict(
            l_melee0,
            nodes=sorted(set(set1_base) | {"62001"}, key=int),
            jewel_base_nodes=sorted(set(set1_base) | {"62001"}, key=int),
        )
        r_lm0 = inv_opt._eval_endgame_record_on_tmap(
            l_melee0, "late", travel_map=tmaps[9], detailed=True, skip_diagnostics=True
        )
        r_lm1 = inv_opt._eval_endgame_record_on_tmap(
            l_melee1, "late", travel_map=tmaps[9], detailed=True, skip_diagnostics=True
        )
        assert r_lm0 is not None and r_lm1 is not None
        assert r_lm1["offense"]["sustained_boss_dps"] == r_lm0["offense"]["sustained_boss_dps"]
        assert r_lm1["clearing"]["clear_dps"] == r_lm0["clearing"]["clear_dps"]

    l0 = fcs._apply_patch(
        late,
        {
            "nodes": sorted(set(set1_base) - {"62001"}, key=int),
            "jewel_base_nodes": sorted(set(set1_base) - {"62001"}, key=int),
            "weapon_set_1_nodes": [],
            "weapon_set_2_nodes": [],
            "clear_skill_mode": "whirling_blades",
            "use_whirling_blades": True,
            "use_wb_glory_battery": False,
            "use_blade_vortex": False,
            "extra_spirit_buff": "none",
            "bon_supports": [],
            "bon_supports_override": None,
            "wb_supports": ["Rapid Attacks II", "Efficiency II"],
            "wb_supports_override": ["Rapid Attacks II", "Efficiency II"],
        },
    )
    l1 = dict(
        l0,
        nodes=sorted(set(l0["nodes"]) | {"62001"}, key=int),
        jewel_base_nodes=sorted(set(l0["nodes"]) | {"62001"}, key=int),
    )
    r_l0 = inv_opt._eval_endgame_record_on_tmap(l0, "late", travel_map=None, detailed=True, skip_diagnostics=True)
    r_l1 = inv_opt._eval_endgame_record_on_tmap(l1, "late", travel_map=None, detailed=True, skip_diagnostics=True)
    assert r_l0 is not None and r_l1 is not None
    # Adding 62001 either increases raw uncapped clear DPS or cuts pack TTK (fewer swings -> higher real clear_dps).
    assert (
        r_l1["clearing"]["clear_dps"] > r_l0["clearing"]["clear_dps"]
        or r_l1["clearing"]["raw_uncapped_clear_dps"] > r_l0["clearing"]["raw_uncapped_clear_dps"]
    )
    assert r_l1["clearing"]["clear_dps"] >= r_l0["clearing"]["clear_dps"]


def test_campaign_no_dead_wither_disintegration_and_remnant_scaling() -> None:
    """Verify Acts 4-6 drop dead 59451, allocate 20677 Oath of the Brotherhood, and campaign sim scales Remnants/Stealth MS."""
    from sebbuild_poe2.invoker import builder as inv_b
    from sebbuild_poe2.invoker import optimizer as inv_opt

    res_doc = json.loads(Path("data/results/invoker_results.json").read_text(encoding="utf-8"))
    pack = res_doc["v8_2_nested"]
    for st in ("1", "2", "3", "4", "5", "6"):
        nodes = set(pack["campaign_nodes"][st])
        assert "59451" not in nodes, f"Act {st} must not allocate dead Withering Disintegration (59451)"
    for st in ("3", "4", "5", "6"):
        assert "20677" in set(pack["campaign_nodes"][st]), f"Act {st} should allocate Oath of the Brotherhood (20677)"
    for tk in ("early", "mid", "chase"):
        rec = pack[tk]
        all_n = set(rec["nodes"]) | set(rec.get("weapon_set_1_nodes") or []) | set(rec.get("weapon_set_2_nodes") or [])
        assert "59451" in all_n, f"{tk} should keep Withering Disintegration (59451)"
        assert "20677" in all_n, f"{tk} should allocate Oath of the Brotherhood (20677)"
    assert "44373" in set(pack["chase"]["nodes"]), "Chase should allocate Wither Away (44373)"

    # Verify campaign sim genuinely rewards 20677 (Remnant Effect + Stealth-break collection) on Act 6
    tmaps = inv_b.plan_10stage_travel_maps_for_results(pack)
    sm6 = (pack.get("campaign_stage_meta") or {}).get("6") or {}
    nodes6 = list(pack["campaign_nodes"]["6"])
    karui = str(pack["early"].get("karui_lesson") or "kaom")
    cc = inv_b.resolve_pack_campaign_choices(pack)
    rc_with = inv_opt.replay_campaign_clear(6, sm6, nodes6, tmaps[6], karui, campaign_choices=cc)
    rc_without = inv_opt.replay_campaign_clear(
        6, sm6, [n for n in nodes6 if n != "20677"], tmaps[6], karui, campaign_choices=cc
    )
    assert rc_with is not None and rc_without is not None
    assert rc_with["boss_dps"] > rc_without["boss_dps"]
    assert rc_with["clear_dps"] > rc_without["clear_dps"]


def test_wither_clear_chaos_taken_mult_applies_to_whirling_blades_clear() -> None:
    """Verify Wither Away (44373) boosts Whirling Blades clear/expedition DPS when Withering Disintegration (59451) is active."""
    from sebbuild_poe2.invoker import builder as inv_b
    from sebbuild_poe2.invoker import optimizer as inv_opt

    res_doc = json.loads(Path("data/results/invoker_results.json").read_text(encoding="utf-8"))
    pack = res_doc["v8_2_nested"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(pack)
    chase = dict(pack["chase"])
    r_with = inv_opt._eval_endgame_record_on_tmap(
        chase, "chase", travel_map=tmaps[10], detailed=True, skip_diagnostics=True
    )
    chase_no_wa = dict(chase)
    base_no_wa = [n for n in (chase.get("jewel_base_nodes") or chase["nodes"]) if n != "44373"]
    chase_no_wa["jewel_base_nodes"] = base_no_wa
    chase_no_wa["nodes"] = sorted(set(base_no_wa) | set(chase.get("disconnected_nodes") or ()), key=int)
    r_without = inv_opt._eval_endgame_record_on_tmap(
        chase_no_wa, "chase", travel_map=tmaps[10], detailed=True, skip_diagnostics=True
    )
    assert r_with is not None and r_without is not None
    assert r_with["clearing"]["expedition_clear_dps"] > r_without["clearing"]["expedition_clear_dps"]
    assert r_with["clearing"]["raw_uncapped_clear_dps"] > r_without["clearing"]["raw_uncapped_clear_dps"]


def test_pob2_xml_lucid_dreaming_variant_override_and_build_notes() -> None:
    """Verify invoker.xml emits VariantOverride 52395->664 & {52395,664} masteryEffects, and .build emits notes/Archon line."""
    import xml.etree.ElementTree as ET

    xml_path = Path("builds/invoker_dagger_en/pob2/invoker.xml")
    root = ET.fromstring(xml_path.read_text(encoding="utf-8"))
    specs = root.find("Tree").findall("Spec")
    assert len(specs) == 10
    seen_52395 = 0
    for sp in specs:
        nodes_set = set((sp.attrib.get("nodes") or "").split(","))
        me = sp.attrib.get("masteryEffects") or ""
        vo_pairs = {(v.attrib.get("nodeId"), v.attrib.get("effectId")) for v in sp.findall(".//VariantOverride")}
        if "52395" in nodes_set:
            seen_52395 += 1
            assert "{52395,664}" in me
            assert ("52395", "664") in vo_pairs
    assert seen_52395 == 5  # Act 6 + Early/Mid/Late/Chase

    for fn in sorted(Path("builds/invoker_dagger_en/stages").glob("*.build")):
        b = json.loads(fn.read_text(encoding="utf-8"))
        desc_lines = [ln for ln in (b.get("description") or "").splitlines() if ln.strip()]
        assert len(desc_lines) <= 8, f"{fn.name} description exceeds 8 lines"
        by_id = {str(p.get("id")): p for p in (b.get("passives") or []) if isinstance(p, dict)}
        if "52395" in by_id:
            assert "Choice of Power" in str(by_id["52395"].get("additional_text") or "")
        if "34567" in by_id:
            assert "Hive Colony" in str(by_id["34567"].get("additional_text") or "")
            assert any("Hive Colony" in ln for ln in desc_lines)


def test_late_blade_vortex_set1_whirling_blades_boss_battery_and_dual_set_pob_flip() -> None:
    """Verify Blocker 1 & 2: dual-set Late binds Blade Vortex & Whirling Blades to Set I and Shadow Assault to Set II,
    boss WB battery uses Set I passives, and `_flip_xml_weapon_set_for_ehp_check` flips `<Skill set1/set2>` so PoB2
    evaluates BOTH distinct weapon sets.
    """
    import copy
    import xml.etree.ElementTree as ET

    from sebbuild_poe2.invoker import builder as inv_b
    from sebbuild_poe2.invoker import ehp_gate
    from sebbuild_poe2.invoker import fun_comfort_select as fcs
    from sebbuild_poe2.invoker import optimizer as inv_opt

    raw_doc = json.loads(Path("data/results/invoker_results.json").read_text(encoding="utf-8"))
    pack = raw_doc["v8_2_nested"]
    late = copy.deepcopy(pack["late"])
    has_live_split = bool(late.get("weapon_set_1_nodes") and late.get("weapon_set_2_nodes"))

    if has_live_split and late.get("clear_skill_mode") == "whirling_blades" and late.get("use_blade_vortex"):
        xml_text = Path("builds/invoker_dagger_en/pob2/invoker.xml").read_text(encoding="utf-8")
        late_ws = late
        tmap_late = inv_b.plan_10stage_travel_maps_for_results(pack)[9]
    else:
        # Published Late currently ships 0 WS split + Blade of Night; build a legal dual-set WB+BV Late
        # record & XML to test Set I/II bindings, `_flip_xml_weapon_set_for_ehp_check`, and Set I WB battery.
        base_set = set(late["nodes"])
        leaves = [
            n
            for n in sorted(base_set, key=int)
            if n not in v10.JEWEL_NODES
            and n not in v10.ATTR_NODES
            and not (v10.RAW_NODES.get(n) or {}).get("isKeystone")
            and sum(1 for nb in v10.TREE_GRAPH.adj.get(n, ()) if nb in base_set) == 1
        ]
        # Prefer a defensive leaf for WS2 (ES/EV) so flipping WS1/WS2 measurably shifts live PoB2 EHP.
        ws2_leaf = next(
            (
                n
                for n in leaves
                if v7sim.V7_NODE_STATS.get(n, {}).get("es_pct", 0.0) > 0
                or v7sim.V7_NODE_STATS.get(n, {}).get("ev_pct", 0.0) > 0
            ),
            leaves[0],
        )
        shared_set = base_set - {ws2_leaf}
        ws1_leaf = next(
            nb
            for u in sorted(shared_set, key=int)
            for nb in v10.TREE_GRAPH.adj.get(u, ())
            if nb not in base_set
            and nb not in v10.JEWEL_NODES
            and nb not in v10.ATTR_NODES
            and not (v10.RAW_NODES.get(nb) or {}).get("isKeystone")
            and nb != "62001"
            and v7sim.V7_NODE_STATS.get(nb, {}).get("es_pct", 0.0) == 0
            and v7sim.V7_NODE_STATS.get(nb, {}).get("ev_pct", 0.0) == 0
        )
        ok_ws, err_ws = v7sim.validate_monk_ws_split(late["nodes"], [ws1_leaf], [ws2_leaf], max_ws_pts=24)
        assert ok_ws, f"Synthetic WS split invalid: {err_ws}"
        late_ws = fcs._apply_patch(
            late,
            {
                "clear_skill_mode": "whirling_blades",
                "use_whirling_blades": True,
                "use_wb_glory_battery": True,
                "use_blade_vortex": True,
                "extra_spirit_buff": "none",
                "utility_gem_lv_cap": 18,
                "gear_suffix_profile": "balanced+dex_gloves",
                "bon_supports": [],
                "bon_supports_override": None,
                "wb_supports": ["Rapid Attacks II", "Efficiency II"],
                "wb_supports_override": ["Rapid Attacks II", "Efficiency II"],
                "weapon_set_1_nodes": [ws1_leaf],
                "weapon_set_2_nodes": [ws2_leaf],
            },
        )
        sim_doc = copy.deepcopy(raw_doc)
        sim_doc["v8_2_nested"]["late"] = copy.deepcopy(late_ws)
        assembled = inv_b.assemble_invoker_pack(results_doc=sim_doc)
        xml_text = assembled["xml_text"]
        tmap_late = None

    root = ET.fromstring(xml_text)

    # 1. Verify Late (SkillSet id="9") binds Blade Vortex & Whirling Blades to Set I and Shadow Assault to Set II
    ss9 = next(ss for ss in root.findall("./Skills/SkillSet") if ss.attrib.get("id") == "9")
    by_label = {sk.attrib.get("label"): sk.attrib for sk in ss9.findall("Skill")}
    assert by_label["Shadow Assault"].get("set1") == "false" and by_label["Shadow Assault"].get("set2") == "true"
    assert by_label["Whirling Blades"].get("set1") == "true" and by_label["Whirling Blades"].get("set2") == "false"
    assert by_label["Blade Vortex"].get("set1") == "true" and by_label["Blade Vortex"].get("set2") == "false"

    # 2. Verify `_flip_xml_weapon_set_for_ehp_check` flips <Skill set1/set2> on SkillSet id="9" (not just useSecondWeaponSet)
    flipped_xml, split_ids = inv_b._flip_xml_weapon_set_for_ehp_check(xml_text)
    assert "9" in split_ids
    f_root = ET.fromstring(flipped_xml)
    f_ss9 = next(ss for ss in f_root.findall("./Skills/SkillSet") if ss.attrib.get("id") == "9")
    f_by_label = {sk.attrib.get("label"): sk.attrib for sk in f_ss9.findall("Skill")}
    assert f_by_label["Shadow Assault"].get("set1") == "true" and f_by_label["Shadow Assault"].get("set2") == "false"
    assert f_by_label["Whirling Blades"].get("set1") == "false" and f_by_label["Whirling Blades"].get("set2") == "true"
    if ehp_gate.has_live_pob_ehp_env():
        m_act = ehp_gate.assert_pob_ehp(xml_text)
        m_opp = ehp_gate.assert_pob_ehp(flipped_xml)
        assert abs(float(m_opp["late"]) - float(m_act["late"])) > 1.0

    # 3. Verify eval_v7_build evaluates boss Whirling Blades battery on Set I passives when WS1/WS2 split is active
    r0 = inv_opt._eval_endgame_record_on_tmap(
        late_ws, "late", travel_map=tmap_late, detailed=True, skip_diagnostics=True
    )
    # Swap a Set-1-only passive with +20% double-proj (62001 Sharpened Storm) into WS1 and verify Set 2 boss wb_boss_dps changes!
    late_ws1_ss = dict(late_ws)
    ws1_orig = list(late_ws["weapon_set_1_nodes"])
    late_ws1_ss["weapon_set_1_nodes"] = sorted(set(ws1_orig[:-1]) | {"62001"}, key=int)
    r1 = inv_opt._eval_endgame_record_on_tmap(
        late_ws1_ss, "late", travel_map=tmap_late, detailed=True, skip_diagnostics=True
    )
    assert r0 is not None and r1 is not None
    assert r1["monk_open_diag"]["wb_boss_dps"] != r0["monk_open_diag"]["wb_boss_dps"]
    assert r1["offense"]["sustained_boss_dps"] != r0["offense"]["sustained_boss_dps"]
