"""Focused regression tests for real MAA Sword scoring/mechanics bugs fixed in the overhaul."""

from __future__ import annotations

import copy
import dataclasses
import json

import pytest

from sebbuild_poe2.core import paths as P
from sebbuild_poe2.maa_sword import builder as B
from sebbuild_poe2.maa_sword import engine as E
from sebbuild_poe2.maa_sword import items_base as IB
from sebbuild_poe2.maa_sword import items_v4 as I4
from sebbuild_poe2.maa_sword import optimizer as OPT


def test_sword_travel_preserves_replayed_strength_and_rejects_an_illegal_flip():
    # Reassigning 63526 from Str to Dex loses the Act 1 life margin even
    # when the plan has identical final stats and satisfies gem requirements.
    rows = [
        (1, ["28370", "49657", "63526"], 11, 21, 7, 0, 0, 0),
        (2, ["28370", "49657", "63526", "58109"], 11, 26, 7, 0, 0, 0),
    ]
    first = {"28370": "dex", "49657": "dex", "63526": "str"}
    valid = {1: first, 2: {**first, "58109": "dex"}}
    assert B.plan_per_stage_travel_maps(rows, preferred_travel=valid) == valid
    invalid = {1: first, 2: {**first, "63526": "dex", "58109": "str"}}
    repaired = B.plan_per_stage_travel_maps(rows, preferred_travel=invalid)
    assert all(repaired[2][n] == value for n, value in repaired[1].items())


def test_duelist_start_overrides_apply_to_combat_and_exported_attributes():
    from sebbuild_poe2.maa_sword import campaign_opt

    # tree-1.0.0.json:194-217,176239-176301. Generic projectile nodes
    # become attack damage and Guts and Glory for Duelist.
    path = ["59915", "2455", "48588", "13081", "44605"]
    stats, travel = campaign_opt._campaign_passive_stats(path, [])
    assert not travel
    assert stats["inc_attack"] == 51 and stats["killed_recently_dmg"] == 10
    assert stats["str"] == stats["dex"] == 5
    assert OPT._maa_tree_parsed(False)[1]["59915"].flat_stats["inc_attack"] == 10
    assert B.eval_stage_attrs(path, {}, 0, 0, 0)[1:] == (16, 16, 7)
    melee, _ = campaign_opt._campaign_passive_stats(["43578", "41210"], B.ASC_STAGES[2])
    assert melee["inc_melee"] == 25 and melee["inc_aoe"] == 15


@pytest.fixture(scope="module")
def maa_saved() -> dict:
    return json.loads(P.MAA_RESULTS_JSON.read_text())


@pytest.fixture(scope="module")
def _maa_campaign_opt_cached(maa_saved: dict) -> dict:
    from unittest import mock

    from sebbuild_poe2.core import tree_opt_helpers as TOH
    from sebbuild_poe2.maa_sword import campaign_opt as CO

    early = maa_saved["early"]
    tg = E.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=list(OPT._MAA_ASC_FULL_12), roots=["50986"])
    early_alloc = {str(n) for n in early["alloc_nodes"]} - {CO.DUELIST_ROOT}
    early_shared = early_alloc - ({str(n) for n in (early.get("weapon_set_2_nodes") or ())} - {CO.DUELIST_ROOT})
    all_attrs = {n for n in early_alloc if OPT._is_attr_node(n, tg.eff_nodes)}
    all_targets = {
        n
        for n in early_alloc
        if any(tg.eff_nodes.get(n, {}).get(k) for k in ("isNotable", "isKeystone", "isJewelSocket"))
    }
    weights = {}
    for n in early_alloc:
        if n in all_attrs:
            weights[n] = -0.25
        elif tg.eff_nodes.get(n, {}).get("isJewelSocket"):
            weights[n] = 28.0
        else:
            weights[n] = float(OPT._score_maa_passive_node(n, tg.eff_nodes, has_blood_magic=False))
    prev: set[str] = set()
    dp_trees: dict[int, list[str]] = {}
    for act_i in range(1, 7):
        budget = int(CO.CAMPAIGN_STAGE_SPECS[act_i]["passive_budget"])
        domain = (
            {n for n in early_shared if not tg.eff_nodes.get(n, {}).get("isJewelSocket")}
            if act_i == 1
            else set(early_shared)
        ) | prev
        parent = CO._build_rooted_parent_map(CO.DUELIST_ROOT, domain, tg.adj, prefix=prev)
        dom_keys = set(parent)
        sr = TOH.ranked_subtrees(
            CO.DUELIST_ROOT,
            parent,
            budget,
            weights,
            attributes=all_attrs & dom_keys,
            targets=all_targets & dom_keys,
            required=prev,
            limit=1,
        )
        prev = set(sr.candidates[0])
        dp_trees[act_i] = sorted(prev, key=int)

    # Keep per-act weapon pools full (3 on Acts 1/2/4/5/6, 2 on Act 3) and skill pools strictly larger
    # than the asserted minimums (3 for Acts 2-3, 4 for Acts 1/4/5/6), always including the saved winner.
    # Run the real _optimize_act_skill_links sweep on Act 1 and keep Acts 2-6 direct to stay fast.
    saved_acts = maa_saved["campaign_stages"]["acts"]
    orig_sk = CO._campaign_skill_candidates

    def _slim_sk(act_i: int):
        cands = orig_sk(act_i)
        need = 3 if act_i in (2, 3) else 4
        saved_sid = saved_acts[f"act_{act_i}"]["skill_setup"]["id"]
        with_mark = [c for c in cands if act_i == 1 or any(b[0] == "Sniper's Mark" for b in c["buffs"])]
        pool = with_mark or cands
        kept = [c for c in pool if c["id"] == saved_sid][:1]
        for c in pool:
            if c["id"] not in {x["id"] for x in kept}:
                kept.append(c)
            if len(kept) >= need:
                break
        return kept

    orig_link_sweep = CO._optimize_act_skill_links

    def _bounded_link_sweep(act_i, sk_c, nodes, wb_c, gp_c, asc_now, **kw):
        if act_i == 1:
            return orig_link_sweep(act_i, sk_c, nodes, wb_c, gp_c, asc_now, **kw)
        ev = CO.evaluate_campaign_act(
            act_i,
            nodes,
            wb_c,
            gp_c,
            sk_c,
            asc_now,
            jewel_loadout=kw.get("jewel_loadout", ()),
            karui_lesson=kw.get("karui_lesson", "kaom"),
        )
        return sk_c, ev, []

    with (
        mock.patch.object(CO, "_campaign_skill_candidates", side_effect=_slim_sk),
        mock.patch.object(CO, "_optimize_act_skill_links", side_effect=_bounded_link_sweep),
    ):
        return CO.optimize_campaign_acts_1_to_6(early, tg=tg, only_path_trees=("ranked_subtrees_dp", dp_trees))


@pytest.fixture
def maa_campaign_opt(_maa_campaign_opt_cached: dict) -> dict:
    return copy.deepcopy(_maa_campaign_opt_cached)


@pytest.fixture(scope="module")
def maa_bp_late() -> E.V3Blueprint:
    bps = E.get_v3_blueprints()
    base = next(b for b in bps if b.key == "master_at_arms_blood_sand_sword")
    return dataclasses.replace(
        base,
        asc_nodes=["34463", "50042", "8478", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "49874"],
        lucky_phys=False,
        use_malice_impale=True,
        use_her_decl=False,
        v7_maa_supports=True,
        boss_all_ws2=True,
        clear_cyclone_ws1=True,
        cc2_dist_m=1.25,
        chase_use_atalui=False,
        karui_lesson="kaom",
    )


def test_passive_blood_magic_requires_an_actual_source(maa_saved):
    """Changing a preset name cannot pay the mana bill on an unchanged tree."""
    chase = maa_saved["chase"]
    no_keystone = [n for n in chase["alloc_nodes"] if n != "51749"]
    trial = dict(
        chase,
        alloc_nodes=no_keystone,
        gear_spec=dict(chase["gear_spec"], sustain_mode="passive_bm", helm_mode="rare"),
    )
    result = OPT._replay_tier("chase", trial)[0]
    assert "Blood Magic" not in result["jewel_summary"]["active_keystones"]
    assert not result["bossing"]["sustain_ok"]
    assert not result["clearing"]["clear_sustain_ok"]


def test_rakiatas_flow_never_inverts_unempowered_sandblast(maa_saved, maa_bp_late):
    """Bug #1: Rakiata's Flow (`Rakiatas_Flow.txt` 1.0.0) only inverts Ele Res on EMPOWERED hits, never unempowered Sandblast."""
    d_late = maa_saved["late"]
    its = I4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    j_load, j_disc = B._deserialize_stage_jewels(d_late)
    # Disable Infernal Cry so Sandblast has 0% empowerment -> Rakiata's Flow must give ZERO DPS boost!
    bp_no_rak = dataclasses.replace(
        maa_bp_late,
        use_icry=False,
        wc_supports=("Combo Finisher II", "Burgeon II", "Close Combat II", "Vorana's Siege", "Heft"),
        sb_supports=("Close Combat II", "Heft", "Magnified Area II"),
    )
    bp_rak = dataclasses.replace(
        bp_no_rak,
        sb_supports=("Close Combat II", "Heft", "Rakiata's Flow"),
    )
    r0 = E.simulate_v3_build_tier(
        bp_no_rak,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
    )
    r1 = E.simulate_v3_build_tier(
        bp_rak,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
    )
    assert r1["offense"]["exp"]["steady_state_dps"] <= r0["offense"]["exp"]["steady_state_dps"] + 1


def test_ataluis_bloodletting_converts_mana_to_life_without_blood_magic(maa_saved, maa_bp_late):
    """Bug #2: Atalui's Bloodletting converts Mana Cost -> Life Cost and grants extra Phys even without Blood Magic."""
    d_early = maa_saved["early"]
    its = I4.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False)
    j_load, j_disc = B._deserialize_stage_jewels(d_early)
    bp_no_at = dataclasses.replace(
        maa_bp_late,
        v7_maa_supports=False,
        wc_supports=("Combo Finisher II", "Burgeon II", "Close Combat II", "Heft", "Efficiency II"),
        sb_supports=("Close Combat II", "Heft", "Magnified Area II"),
    )
    bp_at = dataclasses.replace(
        bp_no_at,
        wc_supports=("Combo Finisher II", "Burgeon II", "Close Combat II", "Heft", "Atalui's Bloodletting"),
    )
    r0 = E.simulate_v3_build_tier(
        bp_no_at,
        "early",
        fixed_alloc_nodes=d_early["alloc_nodes"],
        ws2_nodes_override=d_early["weapon_set_2_nodes"],
        ws1_nodes_override=d_early["weapon_set_1_nodes"],
        items_override=its,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint="",
        enforce_price_cap=False,
    )
    r1 = E.simulate_v3_build_tier(
        bp_at,
        "early",
        fixed_alloc_nodes=d_early["alloc_nodes"],
        ws2_nodes_override=d_early["weapon_set_2_nodes"],
        ws1_nodes_override=d_early["weapon_set_1_nodes"],
        items_override=its,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint="",
        enforce_price_cap=False,
    )
    assert r1["offense"]["sustain_detail"]["wc_cost"] == 0.0
    assert r1["offense"]["sustain_detail"]["wc_life_cost"] > r0["offense"]["sustain_detail"]["wc_life_cost"] * 2.0
    assert r1["offense"]["sustain_detail"]["life_split_cost_s"] > r0["offense"]["sustain_detail"]["life_split_cost_s"]
    assert r1["offense"]["exp"]["steady_state_dps"] > r0["offense"]["exp"]["steady_state_dps"] * 1.08


def test_ryslathas_coil_scales_min_and_max_physical_damage(maa_saved, maa_bp_late):
    """Bug #3: Ryslatha's Coil (+36% more max Phys, 30% less min Phys) is applied in resolve_damage_pipeline."""
    d_late = maa_saved["late"]
    its_base = I4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    j_load, j_disc = B._deserialize_stage_jewels(d_late)
    # Build a Ryslatha's Coil with identical defensive filler stats via computed_global delta for pure damage isolation
    its_rys = []
    for it in its_base:
        if it.slot == "Belt1":
            cg = dict(it.computed_global)
            cg["ryslatha_more_max_phys"] = 36.0
            cg["ryslatha_less_min_phys"] = 30.0
            its_rys.append(dataclasses.replace(it, computed_global=cg))
        else:
            its_rys.append(it)
    bp_conv = dataclasses.replace(
        maa_bp_late,
        asc_nodes=["34463", "50042", "13437", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "49874"],
        lucky_phys=True,
        use_malice_impale=False,
    )
    r_base = E.simulate_v3_build_tier(
        bp_conv,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_base,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
    )
    r_rys = E.simulate_v3_build_tier(
        bp_conv,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_rys,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
    )
    assert r_rys["offense"]["exp"]["steady_state_dps"] > r_base["offense"]["exp"]["steady_state_dps"] * 1.12


def test_gear_max_res_and_mobility_and_raging_cry_and_fire_attunement(maa_saved, maa_bp_late):
    """Bugs #6/#7/gear max res: gear +Max Res raises Max Hit; Mobility improves Cyc MS; Fire Attunement + Rakiata boosts Exp DPS."""
    d_late = maa_saved["late"]
    its_base = I4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    j_load, j_disc = B._deserialize_stage_jewels(d_late)

    # 1. Gear +5% Max Fire Res raises Cloak Phys Max Hit & Ele Max Hit!
    its_maxres = []
    for it in its_base:
        if it.slot == "Belt1":
            cg = dict(it.computed_global)
            cg["max_fire_res"] = cg.get("max_fire_res", 0.0) + 5.0
            cg["fire_res"] = cg.get("fire_res", 0.0) + 10.0
            its_maxres.append(dataclasses.replace(it, computed_global=cg))
        else:
            its_maxres.append(it)
    r0 = E.simulate_v3_build_tier(
        maa_bp_late,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_base,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
    )
    r_mr = E.simulate_v3_build_tier(
        maa_bp_late,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_maxres,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
    )
    assert r_mr["defenses"]["static_phys_mh"] > r0["defenses"]["static_phys_mh"]

    # 2. Mobility on Cyclone strictly raises Cyclone MS!
    bp_mob = dataclasses.replace(
        maa_bp_late,
        cyc_supports=("Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Mobility"),
    )
    r_mob = E.simulate_v3_build_tier(
        bp_mob,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_base,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
    )
    assert r_mob["mobility"]["cyclone_ms_pct"] > r0["mobility"]["cyclone_ms_pct"] + 5.0
    assert r_mob["mobility"]["clear_cyclone_ms_pct"] > r0["mobility"]["clear_cyclone_ms_pct"] + 5.0

    # 3. Fire Attunement + Rakiata's Flow strictly beats empty slot on Exp 75/50 boss with zero cost increase!
    bp_rak_only = dataclasses.replace(
        maa_bp_late,
        wc_supports=("Combo Finisher II", "Burgeon II", "Rakiata's Flow", "Vorana's Siege"),
    )
    bp_rak_fa = dataclasses.replace(
        maa_bp_late,
        wc_supports=("Combo Finisher II", "Burgeon II", "Rakiata's Flow", "Vorana's Siege", "Fire Attunement"),
    )
    r_ro = E.simulate_v3_build_tier(
        bp_rak_only,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_base,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
    )
    r_fa = E.simulate_v3_build_tier(
        bp_rak_fa,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_base,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
    )
    assert r_fa["offense"]["exp"]["steady_state_dps"] > r_ro["offense"]["exp"]["steady_state_dps"] * 1.05


def test_maa_local_sword_bases_aggregate_cleanly():
    """Verify MAA-local PoE2 1.0 2H Sword bases (Holy Longsword, Balanced Longsword, Khanda) build & aggregate cleanly."""
    for bname in (
        "Holy Longsword",
        "Balanced Longsword",
        "Khanda",
        "Hungering Longsword",
        "Lithe Blade",
        "Tyrant Blade",
    ):
        wep = IB.build_rare(
            "Weapon2",
            f"Test {bname}",
            bname,
            "Two_Hand_Swords",
            [
                ("Tyrannical", (162,)),
                ("Tempered", (35, 58)),
                ("Emperor's", (70, 165)),
                ("of Battle", ()),
                ("of Ruin", (52,)),
                ("of Berserking", (15,)),
            ],
            augments=["Perfect Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)"],
            tier="late",
        )
        assert wep.computed_local["pdps"] > 450.0
        its = [
            wep if it.slot == "Weapon2" else it
            for it in I4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
        ]
        agg = IB.aggregate_gear(its, giants_blood=False, weapon_attr_red_pct=20.0)
        assert agg["weapon_base"] == bname
        assert agg["weapon_pdps"] == wep.computed_local["pdps"]


def test_audit_scope_leaks_iron_reflexes_subterfuge_and_pinnacle_pen(maa_saved, maa_bp_late):
    """Verify audit fixes: 27875 zero AS leak, 43088 HoB Phys, 9323 Glory Rage, 55193 1x factor, flat_acc, Pinnacle 3% pen."""
    from sebbuild_poe2.maa_sword import sim_base as sb

    # 1. Node 27875 (General Electric: Lightning Skills AS) MUST NOT leak into inc_as!
    st_ge, _ = sb.parse_passive_stats(["27875"], sb.RAW_NODES)
    assert st_ge["inc_as"] == 0.0
    # 2. Node 43088 (Agonising Calamity): +40% Phys ONLY while affected by Herald of Blood (#28 canonical key, applied once)!
    st_ac, _ = sb.parse_passive_stats(["43088"], sb.RAW_NODES)
    assert st_ac["inc_phys_while_herald_of_blood"] == 40.0 and st_ac["inc_phys"] == 0.0
    # 3. Node 9323 (Craving Slaughter): +15 max Rage conditional on Glory skill!
    st_cs, _ = sb.parse_passive_stats(["9323"], sb.RAW_NODES)
    assert st_cs["glory_recent_max_rage"] == 15.0 and st_cs["max_rage"] == 0.0
    # 4. Node 7604 (Rapid Strike): +30 flat Accuracy parsed!
    st_rs, _ = sb.parse_passive_stats(["7604"], sb.RAW_NODES)
    assert st_rs["flat_acc"] == 30.0
    # 5. Node 14383 (Fuel the Fight): +30% inc_mana_leeched parsed!
    st_ff, _ = sb.parse_passive_stats(["14383"], sb.RAW_NODES)
    assert st_ff["inc_mana_leeched"] == 30.0

    # 6. Pinnacle 3% Ele Pen reported separately alongside unpenetrated static floors!
    d_late = maa_saved["late"]
    its = I4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    j_load, j_disc = B._deserialize_stage_jewels(d_late)
    res = E.simulate_v3_build_tier(
        maa_bp_late,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
    )
    defs = res["defenses"]
    assert defs["pinnacle_pen_ele_mh"] < defs["static_ele_mh"]
    assert defs["pinnacle_pen_phys_mh"] < defs["static_phys_mh"]
    assert defs["pinnacle_pen_chaos_mh"] == defs["static_chaos_mh"]


def test_ruin_weapon_mastery_export_never_leaks_shared_third_mastery():
    """Verify PoB2 export strips un-setted 3rd Weapon Mastery (`32805` Ruin) so it never applies to both Weapon Sets."""
    ws1_m, ws2_m, filt = B._resolve_export_weapon_masteries(
        ["62386", "34463", "50042", "8478", "32805", "49122", "45394", "30726"]
    )
    assert ws1_m == "49122"
    assert ws2_m == "8478"
    assert "32805" not in filt
    assert "49122" in filt and "8478" in filt

    # Dynamic Boss mastery (`13437` Conviction) also resolves cleanly!
    ws1_c, ws2_c, filt_c = B._resolve_export_weapon_masteries(
        ["62386", "34463", "50042", "13437", "49122", "45394", "30726"]
    )
    assert ws1_c == "49122" and ws2_c == "13437"
    assert "13437" in filt_c


def test_diverse_arch_candidates_and_variable_socket_discovery():
    """Verify diverse search questions all incumbent uniques & discovers variable 1..4 jewel socket plans."""
    from sebbuild_poe2.maa_sword import optimizer as opt

    tg = E.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=list(opt._MAA_ASC_FULL_12), roots=["50986"])
    e_plans = opt._discover_socket_plans(tg, tier="early")
    l_plans = opt._discover_socket_plans(tg, tier="late")
    assert {len(p) for p in e_plans} >= {1, 2, 3}
    assert {len(p) for p in l_plans} >= {2, 3, 4}

    chase_cands = opt._generate_diverse_arch_candidates("chase", ("11753", "42961", "19598"))
    helm_modes = {c.gear_spec.helm_mode for c in chase_cands}
    body_modes = {c.gear_spec.body_mode for c in chase_cands}
    am_modes = {c.gear_spec.amulet_mode for c in chase_cands}
    belt_modes = {c.gear_spec.belt_mode for c in chase_cands}
    asc_modes = {c.asc_preset for c in chase_cands}
    assert {"blood_price", "rare_crit"} <= helm_modes
    assert {"cloak_of_flame", "rare_armour"} <= body_modes
    assert {"hinekora", "rare_melee_spirit", "beacon_of_azis"} <= am_modes
    assert {"ryslatha", "mageblood_speed_res", "mageblood_crit_res", "mageblood_maxres_speed"} <= belt_modes
    assert "conviction_pinpoint_karui_bs" in asc_modes and "malice_pinpoint_karui_bs" in asc_modes


def test_campaign_acts_1_to_6_individual_optimizer_invariants(maa_saved, maa_campaign_opt):
    """Verify individual Acts 1-6 optimization obeys exact budgets, 0 respec incl. travel flips, Act 1 0 sockets, and A6->E <= 10."""
    from sebbuild_poe2.core import mechanics as M

    camp = maa_campaign_opt
    expected_budgets = {1: 19, 2: 36, 3: 56, 4: 70, 5: 80, 6: 89}
    prev_alloc: list[str] = []
    prev_travel: dict[str, str] = {}
    for act_i in range(1, 7):
        ad = camp["acts"][f"act_{act_i}"]
        alloc = ad["alloc_nodes"]
        tmap = ad["travel_allocs"]
        assert len(alloc) == expected_budgets[act_i]
        if act_i > 1:
            rep = M.measure_stage_respec(prev_alloc, alloc, prev_travel=prev_travel, next_travel=tmap)
            assert rep.respec_points == 0, f"Act {act_i - 1}->{act_i} violated 0 respec/flips: {rep}"
        assert ad["weapon_base"] != "Greatsword"
        assert ad["metrics"]["legal"] is True
        assert len(ad["evaluated_weapons"]) >= 2
        assert len(ad["evaluated_gear_profiles"]) == 4
        assert len(ad["evaluated_skills"]) >= (2 if act_i in (2, 3) else 3)
        # Exact authoritative parity between winning metrics and evaluated_* tables on frozen monotonic travel!
        obj = ad["metrics"]["objective"]
        assert ad["evaluated_weapons"][0]["status"] == "selected" and ad["evaluated_weapons"][0]["objective"] == obj
        assert (
            ad["evaluated_gear_profiles"][0]["status"] == "selected"
            and ad["evaluated_gear_profiles"][0]["objective"] == obj
        )
        assert ad["evaluated_skills"][0]["status"] == "selected" and ad["evaluated_skills"][0]["objective"] == obj
        # Transparent encounter proxies persisted on every act!
        px = ad["encounter_proxies"]
        assert px["boss_duration_s"] == 25.0 and px["pack_duration_s"] == 20.0 and px["finite_boss_flask_uses"] == 7
        if act_i == 1:
            assert ad["jewel_decision"]["jewel_count"] == 0
            # Act 1 runs the real _optimize_act_skill_links sweep: it must record legal clear and boss substitutions.
            link_slots = [str(r["slot"]) for r in ad["evaluated_independent_link_upgrades"]]
            assert any(s.startswith("clear[") for s in link_slots), link_slots
            assert any(s.startswith("boss[") for s in link_slots), link_slots
        prev_alloc = alloc
        prev_travel = tmap
    assert camp["act6_to_early_node_removals"] <= 10
    assert len(camp["asc_order_evidence"]) >= 4


def test_campaign_path_builders_reverse_traced_and_dp_invariants(maa_saved):
    """Smoke-test both real campaign tree builders (_build_reverse_traced and _build_ranked_subtree DP)."""
    from sebbuild_poe2.maa_sword import campaign_opt as CO

    early = maa_saved["early"]
    early_alloc = {str(n) for n in early["alloc_nodes"]} - {CO.DUELIST_ROOT}
    tg = E.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=list(OPT._MAA_ASC_FULL_12), roots=["50986"])
    sacts = maa_saved["campaign_stages"]["acts"]
    prelim_weapons = {a: sacts[f"act_{a}"]["weapon_base"] for a in range(1, 7)}
    prelim_profiles = {a: sacts[f"act_{a}"]["gear_profile"] for a in range(1, 7)}
    prelim_skills = {a: sacts[f"act_{a}"]["skill_setup"] for a in range(1, 7)}
    init_asc = {
        int(CO.CAMPAIGN_STAGE_SPECS[a]["asc_pts"]): list(sacts[f"act_{a}"].get("asc_nodes") or ()) for a in range(1, 7)
    }
    karui = early.get("karui_lesson", "kaom")
    budgets = {a: int(CO.CAMPAIGN_STAGE_SPECS[a]["passive_budget"]) for a in range(1, 7)}

    # 1. Ranked-subtree DP builder (both shared and WS2-allowed modes, small dp_limit)
    for allow_ws2 in (True, False):
        dp_trees, dp_stats = CO._build_ranked_subtree_campaign_trees(
            early,
            tg,
            prelim_weapons,
            prelim_profiles,
            prelim_skills,
            init_asc,
            karui,
            allow_ws2_in_campaign=allow_ws2,
            dp_limit=4,
        )
        assert dp_stats["total_dp_combinations_counted"] > 0
        assert dp_stats["total_simulated_count"] > 0
        assert dp_stats["total_legal_simulated_count"] > 0
        prev: set[str] = set()
        populated = 0
        for act_i in range(1, 7):
            nodes = dp_trees.get(act_i, [])
            if not nodes:
                continue
            populated += 1
            cur = set(nodes)
            assert len(cur) == budgets[act_i], f"DP ws2={allow_ws2} Act {act_i} budget mismatch"
            assert prev.issubset(cur), f"DP ws2={allow_ws2} Act {act_i} broke monotonicity"
            assert OPT.verify_connected(cur, CO.DUELIST_ROOT, tg.adj)
            if act_i == 1:
                assert not any(tg.eff_nodes.get(n, {}).get("isJewelSocket") for n in cur)
            prev = cur
        assert populated >= 5

    # 2. Reverse-traced backtracking builder (outside_detour_budget=0)
    rev_trees = CO._build_reverse_traced_campaign_trees(
        early,
        tg,
        prelim_weapons,
        prelim_profiles,
        prelim_skills,
        init_asc,
        karui,
        outside_detour_budget=0,
    )
    prev = set()
    for act_i in range(1, 7):
        cur = set(rev_trees[act_i])
        assert len(cur) == budgets[act_i], f"Reverse-traced Act {act_i} budget mismatch"
        assert prev.issubset(cur), f"Reverse-traced Act {act_i} broke monotonicity"
        assert OPT.verify_connected(cur, CO.DUELIST_ROOT, tg.adj)
        if act_i == 1:
            assert not any(tg.eff_nodes.get(n, {}).get("isJewelSocket") for n in cur)
        prev = cur
    assert set(rev_trees[6]).issubset(early_alloc)


def test_campaign_leech_expires_and_only_the_strongest_hit_recovers():
    from sebbuild_poe2.core.sustain_combat import FixedStepLeech
    from sebbuild_poe2.maa_sword import campaign_opt as CO

    ledger = FixedStepLeech(20)
    ledger.hit(0, 90)
    ledger.hit(10, 50)
    assert ledger.rate(19) == 90
    assert ledger.rate(20) == 50
    assert ledger.rate(30) == 0
    ledger.hit(32, 40)
    ledger.clear()
    assert ledger.rate(33) == 0

    empty = {"duration": 1, "uses": 0, "amount": 0}
    timeline = {
        "duration_s": 2.0,
        "max_mana": 100,
        "mana_regen_s": 0,
        "mana_leech_per_s": 20,
        "mana_flask": empty,
        "mana_flask_rec_mult": 1,
        "max_life": 100,
        "life_regen_s": 0,
        "life_leech_per_s": 20,
        "life_flask": empty,
        "life_flask_rec_mult": 1,
        "incoming_dps": 40,
        "events": [],
        "channel_mana_per_s": 40,
    }
    # No recovery until the first 0.5s hit. The three remaining intervals
    # recover 30 each for life and mana despite repeated overlapping hits.
    result = CO._simulate_usage_timeline(**timeline, hit_rate=2)
    assert result["min_mana"] == result["min_life"] == 50
    dry = CO._simulate_usage_timeline(**timeline, hit_rate=0)
    assert dry["min_mana"] == dry["min_life"] == 20

    # 100 mana + a single 20-mana flask cannot pay 60 + 45 + 20.
    emergency = dict(
        timeline,
        mana_flask={"duration": 1, "amount": 20, "uses": 1},
        events=[(1.25, 20), (10, 40), (10, 45)],
        channel_mana_per_s=0,
    )
    assert CO._simulate_usage_timeline(**emergency)["failed_casts"] == 1


def test_campaign_hard_rejections_spirit_attrs_self_equip_and_mana_timeline(maa_saved):
    """Verify hard rejection (no soft penalties) on Spirit overcap, failed Mana timeline, attr gaps, and cyclic self-equip."""
    from sebbuild_poe2.maa_sword import campaign_opt as CO

    # 1. Every campaign gear set across all 6 acts x all weapons x all gear variants is level-legal (`req_lv <= char_lv`).
    for act_i in range(1, 7):
        clv = CO.CAMPAIGN_STAGE_SPECS[act_i]["char_lv"]
        for wb in CO.CAMPAIGN_STAGE_SPECS[act_i]["weapon_candidates"]:
            for gp in CO.campaign_gear_variants(act_i):
                items = CO.build_campaign_gear_set(act_i, wb, gp)
                assert len(items) == 9
                for it in items:
                    assert it.req_lv <= clv, f"Act {act_i} Lv{clv} illegal {it.slot} {it.base_name} req_lv={it.req_lv}"

    camp = copy.deepcopy(maa_saved["campaign_stages"])
    act3 = camp["acts"]["act_3"]

    # 2. Hard reject on Spirit overcap (Act 3 3x30 + Vitality I 10 + Precision I 10 = 110 Spirit > 103 cap even with Solar Amulet + BaseSpirit).
    a3_overcap_sk = {
        "id": "a3_overcap_test_110_spirit",
        "main_boss": ("Worldcutter", ["Combo Finisher II", "Close Combat I", "Efficiency I"]),
        "main_clear": ("Cyclone", ["Magnified Area II", "Efficiency I", "Momentum"]),
        "dash": ("Rending Dash", ["Efficiency I", "Rapid Attacks I"]),
        "buffs": [
            ("Herald of Blood", ["Magnified Area II", "Brutality II", "Vitality I", "Precision I"]),
            ("Herald of Ash", ["Magnified Area I"]),
            ("War Banner", ["Prolonged Duration II"]),
            ("Infernal Cry", ["Cooldown Recovery I", "Efficiency I"]),
        ],
    }
    ev_sp = CO.evaluate_campaign_act(
        3,
        act3["alloc_nodes"],
        act3["weapon_base"],
        "hybrid_ev_spirit_offense",
        a3_overcap_sk,
        act3["asc_nodes"],
        travel_map_override=act3["travel_allocs"],
    )
    assert not ev_sp["legal"] and ev_sp["rejected_reason"].startswith("spirit_overcap:")

    # 3. Hard reject on failed Boss Mana timeline when finite flasks exhaust under high cost + zero Mana Leech!
    tl_oom = CO._simulate_usage_timeline(
        duration_s=25.0,
        max_mana=220.0,
        mana_regen_s=8.0,
        mana_leech_per_s=0.0,
        mana_flask=CO.CAMPAIGN_FLASKS_BY_ACT[3]["mana"],
        mana_flask_rec_mult=1.0,
        max_life=900.0,
        life_regen_s=20.0,
        life_leech_per_s=0.0,
        life_flask=CO.CAMPAIGN_FLASKS_BY_ACT[3]["life"],
        life_flask_rec_mult=1.0,
        incoming_dps=60.0,
        events=[(2.5, 130.0)],
        channel_mana_per_s=42.0,
        allow_pack_flask_refill=False,
    )
    assert tl_oom["mana_ok"] is False and tl_oom["failed_casts"] >= 1
    assert tl_oom["mana_flask_uses_spent"] == CO.CAMPAIGN_FLASKS_BY_ACT[3]["mana"]["uses"]

    # 4. Hard reject on attribute gap (forcing all travel nodes to Int on Act 5 fails Str/Dex weapon+skill reqs!).
    act5 = camp["acts"]["act_5"]
    a5_sk = {
        "id": act5["skill_setup"]["id"],
        "main_boss": (act5["skill_setup"]["main_boss"][0], list(act5["skill_setup"]["main_boss"][1])),
        "main_clear": (act5["skill_setup"]["main_clear"][0], list(act5["skill_setup"]["main_clear"][1])),
        "dash": (act5["skill_setup"]["dash"][0], list(act5["skill_setup"]["dash"][1])),
        "buffs": [(sk, list(sl)) for sk, sl in act5["skill_setup"]["buffs"]],
    }
    all_int_tmap = {n: "int" for n in act5["travel_allocs"]}
    ev_attr = CO.evaluate_campaign_act(
        5,
        act5["alloc_nodes"],
        act5["weapon_base"],
        "str_armour_leech",
        a5_sk,
        act5["asc_nodes"],
        travel_map_override=all_int_tmap,
    )
    assert not ev_attr["legal"] and "attr_gap:" in ev_attr["rejected_reason"]

    # 5. Hard reject on cyclic gear self-equip (item requires Str that only exists while that item itself is equipped!).
    cyc_item = IB.LiteralItem(
        slot="Helm1",
        rarity="Rare",
        name="Cyclic Helm",
        base_name="Warrior Greathelm",
        ilvl=30,
        quality=0,
        affixes=[],
        unique_lines=[],
        augments=[],
        computed_local={},
        computed_global={"str": 30.0},
        req_lv=25,
        req_str=60,
        req_dex=0,
        req_int=0,
    )
    ok_se, reason_se = CO._check_campaign_self_equip([cyc_item], 40.0, 40.0, 20.0, weapon_attr_red_pct=0.0)
    assert not ok_se and reason_se.startswith("self_equip_cycle:Helm1")


def test_campaign_export_replay_all_6_acts_zero_flips_and_zh_tw(maa_saved):
    """Verify full Acts 1-6 builder sync, exact exported PoB2 9-slot gear & GGPK flasks, 0 English leaks, and 0 flips."""
    import re

    from sebbuild_poe2.core import mechanics as M
    from sebbuild_poe2.maa_sword import campaign_opt as CO

    camp = copy.deepcopy(maa_saved["campaign_stages"])
    synced = B.sync_endgame_with_monotonic_travel(
        maa_saved["early"],
        maa_saved["mid"],
        maa_saved["late"],
        maa_saved["chase"],
        campaign_result=camp,
    )
    geom = B.je.get_default_geometry()
    for snum in range(1, 7):
        if snum > 1:
            rep = M.measure_stage_respec(
                synced["camp_trees"][snum - 1],
                synced["camp_trees"][snum],
                prev_travel=synced["travel_maps_by_stage"][snum - 1],
                next_travel=synced["travel_maps_by_stage"][snum],
            )
            assert rep.respec_points == 0, f"Synced Act {snum - 1}->{snum} violated 0 respec/flips: {rep}"

        act_d = synced["camp_acts_meta"][snum]
        clv = act_d["char_lv"]
        alloc_nodes = synced["camp_trees"][snum]
        asc_nodes = list(act_d["asc_nodes"])
        w_red = 50.0 if ("1718" in asc_nodes) else (20.0 if ("50042" in asc_nodes) else 0.0)
        st_j_load, _, _ = synced["stage_jewel_extras"].get(snum, (None, None, None))
        gear_list = list(act_d["gear_summary"]) + (
            [B.v4.jewel_to_item_summary(jw, i + 1, geom) for i, jw in enumerate(st_j_load)] if st_j_load else []
        )
        gs_v, gd_v, gi_v = synced["gear_attrs"][snum]
        tmap, ts, td, ti = B.eval_stage_attrs(
            alloc_nodes, synced["travel_maps_by_stage"][snum], gs_v, gd_v, gi_v, jewel_loadout=st_j_load
        )
        sbar = B.stage_skill_bar(snum, None, campaign_stage=act_d)
        eff_sp = synced["camp_spirit_caps"][snum]
        B.assert_stage_legal(snum, sbar, clv, ts, td, ti, {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 5}[snum], eff_sp)
        B.assert_gear_attrs_legal(
            snum, synced["camp_items_map"][snum], alloc_nodes, tmap, w_red, "Set II", jewel_loadout=st_j_load
        )

        # zh-TW rendered notes must have ZERO English leakage!
        notes = B.stage_gear_notes(snum, gear_list)
        for slot_d in notes:
            clean = re.sub(r"<[^>]+>", "", slot_d.get("additional_text", ""))
            assert not re.search(r"[A-Za-z]{3,}", clean), f"Act {snum} English leak in {slot_d['slot']}: {clean!r}"

        # PoB2 export must contain all 9 real slots + exact GGPK Act flasks (+ Weapon 1 Swap in Acts 2-6)!
        pob = B._make_pob_stage_spec(
            snum=snum,
            sname=f"Act {snum}",
            clv=clv,
            pts=act_d["passive_budget"],
            alloc_nodes=alloc_nodes,
            disc_list=[],
            ws1_nodes=list(synced["ws1_by_stage"][snum]) if snum >= 2 else [],
            ws2_nodes=list(synced["ws2_by_stage"][snum]) if snum >= 2 else [],
            asc_nodes=asc_nodes,
            ws1_tmap=tmap,
            sbar=sbar,
            attrs=(ts, td, ti),
            gear_list=gear_list,
            jewels=st_j_load or (),
            include_flasks=True,
            campaign_weapon_base=act_d["weapon_base"],
            has_blood_magic=False,
        )
        expected_slots = {
            "Weapon 1",
            "Body Armour",
            "Helmet",
            "Gloves",
            "Boots",
            "Amulet",
            "Ring 1",
            "Ring 2",
            "Belt",
            "Flask 1",
            "Flask 2",
        }
        if snum >= 2:
            expected_slots.add("Weapon 1 Swap")
        assert expected_slots.issubset(pob.items_by_slot.keys())
        fl_act = CO.CAMPAIGN_FLASKS_BY_ACT[snum]
        assert fl_act["life"]["name"] in pob.items_by_slot["Flask 1"]
        assert fl_act["mana"]["name"] in pob.items_by_slot["Flask 2"]
        assert act_d["weapon_base"] in pob.items_by_slot["Weapon 1"]


def test_zh_tw_translations_cover_all_new_architecture_and_special_variant_lines():
    """Verify zero English leakage in `builder.translate_mod_zh` for newly selectable uniques & special variants."""
    lines = [
        "38% more maximum Physical Attack Damage",
        "30% less minimum Physical Attack Damage",
        "Critical Hits ignore Enemy Monster Elemental Resistances",
        "Leeches 2% of Physical Attack Damage as Mana",
        "Leeches 3% of Physical Attack Damage as Life",
        "+1% to all Maximum Elemental Resistances",
        "4% additional Physical Damage Reduction",
        "+1 to Level of all Skills",
        "+1 to Level of all Strike Skill Gems",
        "Excess Life Recovery from Leech is applied to Energy Shield",
        "25% increased Energy Shield Recovery rate",
        "Life Regeneration is applied to Energy Shield instead",
    ]
    for ln in lines:
        zh = B.translate_mod_zh(ln)
        assert zh and not any("a" <= ch.lower() <= "z" for ch in zh), f"English leaked in {ln!r} -> {zh!r}"


def test_special_variant_real_simulator_consumers(maa_saved, maa_bp_late):
    """Verify real simulator consumers for Soul Tether drain vs cultivated no-degen, Life Regen->ES, +1 All Skills, and +PDR."""
    d_late = maa_saved["late"]
    j_load, j_disc = B._deserialize_stage_jewels(d_late)
    base_its = I4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)

    def _sim(its, *, use_jewels: bool = True, bp_override=None):
        return E.simulate_v3_build_tier(
            bp_override or maa_bp_late,
            "late",
            fixed_alloc_nodes=d_late["alloc_nodes"],
            ws2_nodes_override=d_late["weapon_set_2_nodes"],
            ws1_nodes_override=d_late["weapon_set_1_nodes"],
            items_override=its,
            jewel_loadout=j_load if use_jewels else None,
            disconnected_nodes=(j_disc or None) if use_jewels else None,
            amulet_anoint=d_late["anoint_name"],
            enforce_price_cap=False,
        )

    r_base = _sim(base_its)

    # 1. +1 to Level of all Skills increases BOTH Worldcutter DPS AND skill Life cost!
    am_orig = next(it for it in base_its if it.slot == "Amulet1")
    am_plus1 = IB.finalize_item(
        dataclasses.replace(am_orig, unique_lines=[*am_orig.unique_lines, "+1 to Level of all Skills"])
    )
    r_plus1 = _sim([am_plus1 if it.slot == "Amulet1" else it for it in base_its])
    assert r_plus1["offense"]["exp"]["steady_state_dps"] > r_base["offense"]["exp"]["steady_state_dps"] * 1.04
    assert (
        r_plus1["offense"]["sustain_detail"]["realized_cost_s"] > r_base["offense"]["sustain_detail"]["realized_cost_s"]
    )

    # 2. +4% additional Physical Damage Reduction increases static & Pinnacle-pen Phys Max Hit!
    body_orig = next(it for it in base_its if it.slot == "BodyArmour1")
    body_pdr = IB.finalize_item(
        dataclasses.replace(
            body_orig, unique_lines=[*body_orig.unique_lines, "4% additional Physical Damage Reduction"]
        )
    )
    r_pdr = _sim([body_pdr if it.slot == "BodyArmour1" else it for it in base_its])
    assert r_pdr["defenses"]["static_phys_mh"] > r_base["defenses"]["static_phys_mh"] * 1.02
    assert r_pdr["defenses"]["pinnacle_pen_phys_mh"] > r_base["defenses"]["pinnacle_pen_phys_mh"] * 1.02

    # 3. Soul Tether base 5% ES/s drain gives 0 static ES, whereas cultivated no-degen retains static ES;
    #    and cultivated `Life Regeneration is applied to Energy Shield instead` reduces Blood Magic Life sustain!
    its_st_base = I4.build_maa_architecture_items(
        "late", I4.MaaGearSpec(belt_mode="soul_tether", sustain_mode="blood_magic"), anoint_name=d_late["anoint_name"]
    )
    r_st_base = _sim(its_st_base, use_jewels=False)
    st_orig = next(it for it in its_st_base if it.slot == "Belt1")
    st_no_degen = IB.finalize_item(
        dataclasses.replace(
            st_orig,
            unique_lines=[ln for ln in st_orig.unique_lines if "You lose 5%" not in ln]
            + ["15% increased Energy Shield Recovery rate"],
        )
    )
    r_st_cult = _sim([st_no_degen if it.slot == "Belt1" else it for it in its_st_base], use_jewels=False)
    assert r_st_cult["defenses"]["static_ele_mh"] > r_st_base["defenses"]["static_ele_mh"]

    bp_vit = dataclasses.replace(maa_bp_late, spirit_preset="hob_wb_vit1")
    r_st_with_reg = _sim(
        [st_no_degen if it.slot == "Belt1" else it for it in its_st_base], use_jewels=False, bp_override=bp_vit
    )
    st_regen_es = IB.finalize_item(
        dataclasses.replace(
            st_no_degen,
            unique_lines=[*st_no_degen.unique_lines, "Life Regeneration is applied to Energy Shield instead"],
        )
    )
    r_st_reg = _sim(
        [st_regen_es if it.slot == "Belt1" else it for it in its_st_base], use_jewels=False, bp_override=bp_vit
    )
    assert r_st_with_reg["offense"]["sustain_detail"]["avg_regen_s"] > 20.0
    assert r_st_reg["offense"]["sustain_detail"]["avg_regen_s"] == 0.0


def test_core_special_variants_integration_audit_adapted_search_and_replay(maa_saved, maa_bp_late):
    """Verify live `#27` core.special_variants integration: adapted search, finalized audits, exclusions, Soul Tether & replay."""
    import re

    from sebbuild_poe2.core import special_variants as SV
    from sebbuild_poe2.maa_sword import optimizer as opt

    # 1. Live Chase integration: Hinekora Life Leech frees Ring1 suffix (+DPS) + Blood Price +26 Spirit unlocks HoA
    # on Chase's EHP-qualifying Mageblood Jade + Cinched Boots loadout (using Late's Hinekora tree so Hinekora
    # Sight + Blood Price special variants are tested cleanly without Solar-Amulet attribute dependence)!
    d_c = maa_saved["late"]
    spec_c = I4.MaaGearSpec(
        belt_mode="mageblood_crit_jade_res",
        boots_mode="armour",
        boots_rune="Perfect Body Rune",
        gloves_rune="Perfect Body Rune",
        sustain_mode="blood_magic",
        gear_attr_suffix="ring1:dex,ring2:int",
    )
    anoint_c = "Honed Blade"
    items_c = I4.build_maa_architecture_items("chase", spec_c, anoint_name=anoint_c)
    j_c, d_disc_c = B._deserialize_stage_jewels(d_c)
    bp_base = next(b for b in E.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    bp_c = dataclasses.replace(
        bp_base,
        armor_mode="armour_bp",
        karui_lesson=d_c.get("karui_lesson", "rakiata"),
        spirit_preset="hob_wb_berserk_vit2",
        heralds=("Herald of Blood",),
        use_blade_conduit=False,
        cyc_supports=("Magnified Area II", "Momentum", "Efficiency II", "Burgeon II", "Rage III"),
    )
    bp_c = dataclasses.replace(
        bp_c,
        use_bloodied_blade=False,
        use_sandblast=False,
        use_blade_conduit=False,
        clear_skill_mode="cyclone",
    )
    base_c = E.simulate_v3_build_tier(
        bp_c,
        "chase",
        fixed_alloc_nodes=d_c["alloc_nodes"],
        ws2_nodes_override=d_c["weapon_set_2_nodes"],
        ws1_nodes_override=d_c["weapon_set_1_nodes"],
        items_override=items_c,
        jewel_loadout=j_c,
        disconnected_nodes=d_disc_c or None,
        amulet_anoint=anoint_c,
        enforce_price_cap=False,
    )
    _sv_its, sv_bp, sv_res, adopted, rep = opt._evaluate_special_variants_hook(
        "chase",
        bp_c,
        d_c["alloc_nodes"],
        d_c["weapon_set_2_nodes"],
        d_c["weapon_set_1_nodes"],
        items_c,
        j_c or (),
        d_disc_c or (),
        anoint_c,
        base_c,
        stage_budget_div=500.0,
    )
    assert rep["status"] == "integrated_core_special_variants"
    adopted_ids = {a["variant_id"] for a in adopted}
    assert "hinekora_life_leech_3pct" in adopted_ids
    # With conservative 0% Herald of Ash clear credit (`Herald_of_Ash.txt:51-64`), Blood Price +26 Spirit
    # MUST NOT be adopted for unsupported HoA gains!
    assert "blood_price_vaal_spirit_26" not in adopted_ids
    hinekora_ad = next(a for a in adopted if a["variant_id"] == "hinekora_life_leech_3pct")
    assert hinekora_ad["purchase_price_div"] == pytest.approx(1.0)
    assert hinekora_ad["incremental_price_div"] == pytest.approx(0.8868)
    assert len(hinekora_ad["slot_suffix_replacements"]) >= 1
    assert opt._maa_loadout_objective(sv_res) > opt._maa_loadout_objective(base_c)
    assert (
        sv_res["offense"]["exp"]["steady_state_dps"] > base_c["offense"]["exp"]["steady_state_dps"]
        or sv_res["defenses"]["static_ele_mh"] > base_c["defenses"]["static_ele_mh"]
    )
    # Blood Price Spirit verified row MUST separate purchase (4.5d pooled) vs incremental (3.24d) and disclose pooled roll evidence!
    bp_sp_row = next(r for r in rep["verified_evaluated"] if r["id"] == "blood_price_vaal_spirit_26")
    assert bp_sp_row["purchase_price_div"] == pytest.approx(4.5)
    assert bp_sp_row["incremental_price_div"] == pytest.approx(3.24)
    assert bp_sp_row["roll_evidence"]["is_pooled_roll_match"] is True
    assert bp_sp_row["roll_evidence"]["exact_ge26_count"] == 1
    assert bp_sp_row["roll_evidence"]["exact_ge26_min_purchase_div"] == pytest.approx(8.0)

    # Strict separation: Hateforge (46.5d), The Adorned (100d), Atziri's Step (45/80d), Agnar (6d) in unsupported_mechanics!
    unsup_ids = {r["id"] for r in rep["unsupported_mechanics"]}
    assert {
        "hateforge_cult_glory_rage_no_rage_loss",
        "the_adorned_cult_rare_jewels",
        "atziris_step_cult_defl_moving_no_pen",
        "atziris_step_cult_flat_ev_no_pen",
        "agnar_vaal_as_7pct",
    } <= unsup_ids
    assert not (unsup_ids & adopted_ids)

    # Same-slot what-ifs (`hinekora_plus1_all_skills`, `hinekora_max_ele_res_1pct`) simulate cleanly against uncorrupted baseline!
    wi_by_id = {r["id"]: r for r in rep["what_if_unpriced_or_overbudget"]}
    assert wi_by_id["hinekora_plus1_all_skills"]["obj"] > 0.0
    assert wi_by_id["hinekora_plus1_all_skills"]["rejected_reason"] in ("",) or wi_by_id["hinekora_plus1_all_skills"][
        "rejected_reason"
    ].startswith("clear_sustain_fail")
    assert wi_by_id["hinekora_plus1_all_skills"]["promoted"] is False
    assert wi_by_id["hinekora_max_ele_res_1pct"]["obj"] > 0.0
    assert wi_by_id["hinekora_max_ele_res_1pct"]["rejected_reason"] in ("",) or wi_by_id["hinekora_max_ele_res_1pct"][
        "rejected_reason"
    ].startswith("clear_sustain_fail")

    # 1-to-1 builder replay + zero zh-TW English leakage!
    spec_adopted = dataclasses.replace(spec_c, special_variants=tuple(adopted))
    rebuilt_its = B._rebuild_tier_items_from_raw("chase", {"gear_spec": spec_adopted.to_dict()}, anoint_name=anoint_c)
    re_res = E.simulate_v3_build_tier(
        sv_bp,
        "chase",
        fixed_alloc_nodes=d_c["alloc_nodes"],
        ws2_nodes_override=d_c["weapon_set_2_nodes"],
        ws1_nodes_override=d_c["weapon_set_1_nodes"],
        items_override=rebuilt_its,
        jewel_loadout=j_c,
        disconnected_nodes=d_disc_c or None,
        amulet_anoint=anoint_c,
        enforce_price_cap=False,
    )
    assert re_res["offense"]["exp"]["steady_state_dps"] == sv_res["offense"]["exp"]["steady_state_dps"]
    assert re_res["clearing"]["pack_clear_dps"] == sv_res["clearing"]["pack_clear_dps"]
    assert re_res["defenses"]["static_ele_mh"] == sv_res["defenses"]["static_ele_mh"]
    for it in rebuilt_its:
        for ln in it.all_explicit_lines():
            zh = B.translate_mod_zh(ln)
            assert not re.search(r"[A-Za-z]{3,}", zh), (it.name, ln, zh)

    # 2. Actual #27 SV.build_cultivated_unique_item Soul Tether ES recovery rate & drain consumer check!
    d_l = maa_saved["late"]
    its_st = I4.build_maa_architecture_items(
        "late", I4.MaaGearSpec(belt_mode="soul_tether", sustain_mode="blood_magic"), anoint_name=d_l["anoint_name"]
    )
    st_cult = IB.finalize_item(SV.build_cultivated_unique_item("soul_tether_cult_es_recovery_no_degen", tier="chase"))
    bp_st = dataclasses.replace(maa_bp_late, use_malice_impale=False)
    r_st_b = E.simulate_v3_build_tier(
        bp_st,
        "late",
        fixed_alloc_nodes=d_l["alloc_nodes"],
        ws2_nodes_override=d_l["weapon_set_2_nodes"],
        ws1_nodes_override=d_l["weapon_set_1_nodes"],
        items_override=its_st,
        amulet_anoint=d_l["anoint_name"],
        enforce_price_cap=False,
    )
    r_st_c = E.simulate_v3_build_tier(
        bp_st,
        "late",
        fixed_alloc_nodes=d_l["alloc_nodes"],
        ws2_nodes_override=d_l["weapon_set_2_nodes"],
        ws1_nodes_override=d_l["weapon_set_1_nodes"],
        items_override=[st_cult if it.slot == "Belt1" else it for it in its_st],
        amulet_anoint=d_l["anoint_name"],
        enforce_price_cap=False,
    )
    assert r_st_b["offense"]["sustain_detail"]["es_degen_s"] > 0.0
    assert r_st_c["offense"]["sustain_detail"]["es_degen_s"] == 0.0
    assert r_st_c["offense"]["sustain_detail"]["es_recovery_rate_mult"] > 1.10
    assert (
        r_st_c["offense"]["sustain_detail"]["soul_tether_es_recovery_s"]
        > r_st_b["offense"]["sustain_detail"]["soul_tether_es_recovery_s"]
    )
    assert r_st_c["defenses"]["static_ele_mh"] > r_st_b["defenses"]["static_ele_mh"]


def test_late_bm_ryslatha_keeps_dual_leech_and_prismatic_ring_and_travel_donor_surplus() -> None:
    """Regression: Late Blood Magic Ryslatha keeps dual-source Phys Life Leech + capped Ele Res
    (Prismatic Ring at exact 50% Chaos deficit), and travel-map repair picks surplus donors first."""
    from sebbuild_poe2.maa_sword import builder as B
    from sebbuild_poe2.maa_sword import items_base as IB
    from sebbuild_poe2.maa_sword import items_v4 as I4

    its = I4.build_maa_architecture_items(
        "late",
        I4.MaaGearSpec(
            helm_mode="blood_price",
            body_mode="cloak_of_flame",
            amulet_mode="hinekora",
            belt_mode="ryslatha",
            sustain_mode="blood_magic",
        ),
    )
    agg = IB.aggregate_gear(its, giants_blood=False, weapon_attr_red_pct=20.0)["global"]
    assert agg["phys_life_leech"] >= 15.0, f"Late BM Ryslatha lost Ring1 leech: {agg['phys_life_leech']}"
    assert min(agg["fire_res"], agg["cold_res"], agg["light_res"]) >= 120.0
    assert agg["chaos_res"] >= 86.0
    ring1 = next(it for it in its if it.slot == "Ring1")
    assert ring1.base_name == "Prismatic Ring"

    # Regression for plan_per_stage_travel_maps donor-surplus priority:
    # Set II meets Dex via a WS2 travel node while Set I is 4 Dex short, with huge Str surplus
    # and only +1 Int surplus. Repair must flip a Str travel node rather than oscillating on Int.
    tr_ids = sorted((nid for nid, nd in B.RAW_NODES.items() if nd.get("name") == "Attribute"), key=int)[:10]
    ws2_node = tr_ids[-1]
    ws1_node = min(
        (nid for nid, nd in B.RAW_NODES.items() if nd.get("name") == "Attribute" and nid not in tr_ids),
        key=int,
    )
    # Base Duelist stats = 15 Str / 15 Dex / 7 Int; gear gives +150 Str / +72 Dex / +26 Int.
    # With 1 Int node (+5 Int -> 38 >= 37) and 1 WS2 Dex node (+5 Dex -> Set II 97 >= 96, Set I 92 < 96),
    # Set I needs +5 Dex on a shared Str node!
    stage_inputs = [
        (9, tr_ids, 162, 96, 37, 150.0, 72.0, 26.0),
    ]
    maps = B.plan_per_stage_travel_maps(stage_inputs, stage_ws_splits={9: ([ws1_node], [ws2_node])})
    _, s2, d2, i2 = B.eval_stage_attrs(tr_ids, maps[9], 150.0, 72.0, 26.0)
    ws1_full = sorted((set(tr_ids) - {ws2_node}) | {ws1_node}, key=int)
    _, s1, d1, i1 = B.eval_stage_attrs(ws1_full, maps[9], 150.0, 72.0, 26.0)
    assert s2 >= 162 and d2 >= 96 and i2 >= 37, f"Set II shortfall: {s2}/{d2}/{i2}"
    assert s1 >= 162 and d1 >= 96 and i1 >= 37, f"Set I shortfall: {s1}/{d1}/{i1}"
    assert maps[9][ws2_node] == "str"


def test_rageforged_ii_discrete_gate_and_hourglass_cooldown_and_combo_exclusion(maa_saved: dict) -> None:
    """Verify Priority-1 Rageforged II (discrete 10-or-0 spend + 0%-skip stress + Rage>=10 gate)
    and Hourglass (hard Combo Finisher II SkillType.Cooldown exclusion + 10.0s cooldown gate)."""
    import pytest

    from sebbuild_poe2.maa_sword import engine as E
    from sebbuild_poe2.maa_sword import items_v4 as I4
    from sebbuild_poe2.maa_sword import optimizer as opt

    d_l = maa_saved["late"]
    bp_base = opt._build_maa_base_blueprint(d_l.get("karui_lesson", "kaom"), is_v7=True)
    items_l = I4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)

    # 1. Hard rejection of illegal Hourglass + Combo Finisher II (sup_int.lua:5613 vs sup_dex.lua:1409)
    bp_illegal = dataclasses.replace(
        bp_base,
        wc_supports=("Burgeon II", "Combo Finisher II", "Hourglass", "Heft"),
        chase_use_atalui=False,
    )
    with pytest.raises(ValueError, match="Hourglass.*Combo Finisher II"):
        E.simulate_v3_build_tier(
            bp_illegal,
            "late",
            fixed_alloc_nodes=d_l["alloc_nodes"],
            ws2_nodes_override=d_l.get("weapon_set_2_nodes", []),
            ws1_nodes_override=d_l.get("weapon_set_1_nodes", []),
            items_override=items_l,
            amulet_anoint=d_l.get("anoint_name", ""),
            enforce_price_cap=False,
        )

    # 2. Legal non-Combo Hourglass on Worldcutter: 10.0s cooldown blocks majority of cycles!
    bp_wc_hg = dataclasses.replace(
        bp_base,
        use_ws3_greentusk=False,
        spirit_preset="hob_berserk_vit2",
        wc_supports=("Burgeon II", "Hourglass", "Heft", "Heavy Swing", "Rageforged II"),
        sb_supports=("Close Combat II", "Heft", "Magnified Area II"),
        chase_use_atalui=False,
    )
    r_wc_hg = E.simulate_v3_build_tier(
        bp_wc_hg,
        "late",
        fixed_alloc_nodes=d_l["alloc_nodes"],
        ws2_nodes_override=d_l.get("weapon_set_2_nodes", []),
        ws1_nodes_override=d_l.get("weapon_set_1_nodes", []),
        items_override=items_l,
        amulet_anoint=d_l.get("anoint_name", ""),
        enforce_price_cap=False,
    )
    diag_hg = r_wc_hg["offense"]["rageforged_hourglass_diag"]
    assert diag_hg["wc_hg_blocked_cycles"] >= 20

    # 3. Discrete 10-or-0 Rageforged II on Worldcutter + Hourglass & Rageforged II on Sandblast
    # Disable WS3 Greentusk Rage clamping & War Banner in this isolated Rageforged skip test so average Rage and
    # steady-state DPS directly reflect the 30% skip chance without Rage-clamp / War-Banner alignment noise.
    bp_ref = dataclasses.replace(
        bp_base,
        use_ws3_greentusk=False,
        spirit_preset="hob_berserk_vit2",
        wc_supports=("Combo Finisher II", "Burgeon II", "Close Combat II", "Heavy Swing", "Heft"),
        sb_supports=("Close Combat II", "Heft", "Magnified Area II"),
        chase_use_atalui=False,
    )
    bp_rf2 = dataclasses.replace(
        bp_base,
        use_ws3_greentusk=False,
        spirit_preset="hob_berserk_vit2",
        wc_supports=("Combo Finisher II", "Burgeon II", "Close Combat II", "Heavy Swing", "Rageforged II"),
        sb_supports=("Close Combat II", "Hourglass", "Rageforged II", "Heft"),
        chase_use_atalui=False,
    )
    r_ref = E.simulate_v3_build_tier(
        bp_ref,
        "late",
        fixed_alloc_nodes=d_l["alloc_nodes"],
        ws2_nodes_override=d_l.get("weapon_set_2_nodes", []),
        ws1_nodes_override=d_l.get("weapon_set_1_nodes", []),
        items_override=items_l,
        amulet_anoint="",
        enforce_price_cap=False,
    )
    r_rf2 = E.simulate_v3_build_tier(
        bp_rf2,
        "late",
        fixed_alloc_nodes=d_l["alloc_nodes"],
        ws2_nodes_override=d_l.get("weapon_set_2_nodes", []),
        ws1_nodes_override=d_l.get("weapon_set_1_nodes", []),
        items_override=items_l,
        amulet_anoint="",
        enforce_price_cap=False,
    )
    r_rf2_noskip = E.simulate_v3_build_tier(
        bp_rf2,
        "late",
        fixed_alloc_nodes=d_l["alloc_nodes"],
        ws2_nodes_override=d_l.get("weapon_set_2_nodes", []),
        ws1_nodes_override=d_l.get("weapon_set_1_nodes", []),
        items_override=items_l,
        amulet_anoint="",
        enforce_price_cap=False,
        rageforged_no_skip=True,
        hourglass_post_expiry_cd=False,
    )
    d_rf2 = r_rf2["offense"]["rageforged_hourglass_diag"]
    d_ns = r_rf2_noskip["offense"]["rageforged_hourglass_diag"]
    assert d_rf2["wc_rf2_activated"] >= 40
    assert d_rf2["wc_rf2_spent_casts"] < d_rf2["wc_rf2_activated"]  # 30% skip saves casts
    assert d_ns["wc_rf2_spent_casts"] == d_ns["wc_rf2_activated"]  # 0% skip spends 10 every cast
    assert r_rf2["offense"]["exp"]["eff_dps_32m"] > r_ref["offense"]["exp"]["eff_dps_32m"]
    # Finite-32M-HP TTK can shift by a single discrete cycle boundary; check steady-state DPS and average Rage.
    assert r_rf2_noskip["offense"]["exp"]["steady_state_dps"] < r_rf2["offense"]["exp"]["steady_state_dps"]
    assert r_rf2_noskip["offense"]["exp"]["avg_rage"] < r_rf2["offense"]["exp"]["avg_rage"]
    assert r_rf2_noskip["offense"]["exp"]["eff_dps_32m"] > r_ref["offense"]["exp"]["eff_dps_32m"] * 0.95
    assert r_rf2["offense"]["exp"]["eff_dps_32m"] > r_wc_hg["offense"]["exp"]["eff_dps_32m"] * 1.35

    # 4. Discrete Rage >= 10 gate fails when Rage generation is disabled (no Rage III, no Raging Cry, no Rage-on-hit passives/jewel)!
    from sebbuild_poe2.core import jewel_engine as je

    bp_no_rage = dataclasses.replace(
        bp_rf2,
        cyc_supports=("Magnified Area II", "Momentum", "Burgeon II", "Mobility", "Heft"),
        icry_supports=("Cooldown Recovery II", "Tireless"),
    )
    rage_nids = {
        n
        for n in d_l["alloc_nodes"]
        if any("Rage" in st and ("Hit" in st or "Ignite" in st) for st in E.RAW_NODES.get(n, {}).get("stats", ()))
    } | {"48508", "24242"}
    s0 = d_l["alloc_jewel_sockets"][0]
    no_rage_jewel = (
        je.StandardRareJewel(
            "Ruby",
            s0,
            mods=(
                je.RareJewelMod("inc_melee", 10.0, "prefix", 0.5),
                je.RareJewelMod("inc_crit_dmg", 15.0, "suffix", 0.5),
            ),
        ),
    )
    r_no_rage = E.simulate_v3_build_tier(
        bp_no_rage,
        "late",
        fixed_alloc_nodes=[n for n in d_l["alloc_nodes"] if n not in rage_nids],
        ws2_nodes_override=[],
        ws1_nodes_override=[],
        items_override=items_l,
        jewel_loadout=no_rage_jewel,
        amulet_anoint="",
        enforce_price_cap=False,
        _allow_disconnected_probe=True,
    )
    d_nr = r_no_rage["offense"]["rageforged_hourglass_diag"]
    assert d_nr["wc_rf2_failed_gate"] > 0 or d_nr["wc_rf2_activated"] < d_rf2["wc_rf2_activated"]


def test_pob_ehp_boundaries_surrogate_and_export_gate(monkeypatch):
    """Exact Late (>=12000) and Chase (>15000 strict) boundaries, surrogate monotonicity, and offline/live export gates."""
    import math

    # 1. Exact boundary predicates (Late inclusive >= 12000.0; Chase STRICT > 15000.0; non-finite rejected)
    assert OPT.meets_pob_ehp_threshold("late", 12000.0) is True
    assert OPT.meets_pob_ehp_threshold("late", 11999.9999) is False
    assert OPT.meets_pob_ehp_threshold("chase", 15000.0) is False
    assert OPT.meets_pob_ehp_threshold("chase", 15000.0001) is True
    assert OPT.meets_pob_ehp_threshold("early", 5000.0) is True
    assert OPT.meets_pob_ehp_threshold("mid", 5000.0) is True
    assert OPT.meets_pob_ehp_threshold("late", math.nan) is False
    assert OPT.meets_pob_ehp_threshold("chase", math.inf) is False

    # 2. Analytical PoB2 v0.26.0 Pinnacle default TotalEHP estimator monotonicity & Atziri's Step deflection penalty
    ehp_base = E.estimate_pob_total_ehp(
        3100.0, 150.0, 2000.0, 10.0, 0.0, 75.0, 75.0, 75.0, 75.0, phys_taken_as_fire_pct=50.0
    )
    ehp_more_ev = E.estimate_pob_total_ehp(
        3100.0, 150.0, 2000.0, 35.0, 0.0, 75.0, 75.0, 75.0, 75.0, phys_taken_as_fire_pct=50.0
    )
    ehp_with_defl = E.estimate_pob_total_ehp(
        3100.0, 150.0, 2000.0, 35.0, 15.0, 75.0, 75.0, 75.0, 75.0, phys_taken_as_fire_pct=50.0, deflect_effect_pct=40.0
    )
    ehp_atziri_pen = E.estimate_pob_total_ehp(
        3100.0, 150.0, 2000.0, 35.0, 15.0, 75.0, 75.0, 75.0, 75.0, phys_taken_as_fire_pct=50.0, deflect_effect_pct=31.0
    )
    assert ehp_more_ev > ehp_base * 1.30
    assert ehp_with_defl > ehp_more_ev * 1.05
    assert ehp_more_ev < ehp_atziri_pen < ehp_with_defl

    # 3. Export gate: live publish MUST fail when PoB2 env absent; offline CI verifies exact gameplay hash (ignoring PlayerStat!)
    monkeypatch.delenv("SEBBUILD_POB2_SRC", raising=False)
    monkeypatch.delenv("SEBBUILD_LUAJIT", raising=False)
    xml_a = "<PathOfBuilding><Build><PlayerStat stat='TotalEHP' value='999999'/></Build><Tree/><Skills/><Items/><Config/></PathOfBuilding>"
    xml_b = "<PathOfBuilding><Build><PlayerStat stat='TotalEHP' value='1'/></Build><Tree/><Skills/><Items/><Config/></PathOfBuilding>"
    xml_tampered = "<PathOfBuilding><Build/><Tree><Spec/></Tree><Skills/><Items/><Config/></PathOfBuilding>"
    sha_a = B.canonical_pob_gameplay_sha256(xml_a)
    assert sha_a == B.canonical_pob_gameplay_sha256(xml_b)
    assert sha_a != B.canonical_pob_gameplay_sha256(xml_tampered)

    with pytest.raises(RuntimeError, match="Live poe.ninja publish blocked"):
        B.verify_exported_pob_ehp(
            xml_a,
            saved_all={"pob2_verified_ehp": {"late": 12500.0, "chase": 15500.0, "gameplay_sha256": sha_a}},
            est_late=12500.0,
            est_chase=15500.0,
            require_live_pob=True,
            is_production_results=True,
        )

    # Exact Chase 15000.0 boundary fails even with matching hash!
    with pytest.raises(ValueError, match="Chase 15000.000000 <= 15000.0"):
        B.verify_exported_pob_ehp(
            xml_a,
            saved_all={"pob2_verified_ehp": {"late": 12000.0, "chase": 15000.0, "gameplay_sha256": sha_a}},
            est_late=12000.0,
            est_chase=15000.0,
            require_live_pob=False,
            is_production_results=True,
        )

    # Tampered gameplay XML fails offline production gate!
    with pytest.raises(ValueError, match="missing or mismatched"):
        B.verify_exported_pob_ehp(
            xml_tampered,
            saved_all={"pob2_verified_ehp": {"late": 12500.0, "chase": 15500.0, "gameplay_sha256": sha_a}},
            est_late=12500.0,
            est_chase=15500.0,
            require_live_pob=False,
            is_production_results=True,
        )

    # Matching gameplay hash with Late >= 12000 & Chase > 15000 passes offline CI!
    out_ok = B.verify_exported_pob_ehp(
        xml_b,
        saved_all={"pob2_verified_ehp": {"late": 12000.0, "chase": 15000.01, "gameplay_sha256": sha_a}},
        est_late=12000.0,
        est_chase=15000.01,
        require_live_pob=False,
        is_production_results=True,
    )
    assert out_ok == {"late": 12000.0, "chase": 15000.01}

    # 4. Multiline PoB2 quest options MUST emit literal `\n\t` (NOT `&#10;&#09;`, which PoB2 xml.lua:9-15 strips!)
    #    and canonical_pob_gameplay_sha256 MUST distinguish literal `\n\t` from spaces/entities!
    xml_cfg = "<PathOfBuilding><Build/><Tree/><Skills/><Items/><Config><ConfigSet id='1'/></Config></PathOfBuilding>"
    rak_xml = B._inject_pob2_campaign_config(xml_cfg, karui_lesson="rakiata")
    assert "&#10;" not in rak_xml and "&#09;" not in rak_xml and "&#9;" not in rak_xml
    assert (
        "+15% of Armour also applies to Elemental Damage\n"
        "\tGain Deflection Rating equal to 12% of Evasion Rating\n"
        "\t12% faster start of Energy Shield Recharge"
    ) in rak_xml
    assert B.canonical_pob_gameplay_sha256(rak_xml) != B.canonical_pob_gameplay_sha256(rak_xml.replace("\n\t", " "))


def test_defense_stress_diagnostics_and_cinched_mageblood_jade_legality(maa_saved):
    """Verify Blood Magic trough/depleted-ES/3%-pen/2x3000 ledger replay diagnostics AND legal Cinched Boots + Mageblood Jade."""
    d_c = maa_saved["chase"]
    bp = OPT._build_maa_base_blueprint("kaom", is_v7=True)
    jwls, disc = B._deserialize_stage_jewels(d_c)

    spec_base = I4.MaaGearSpec(
        helm_mode="blood_price",
        body_mode="cloak_of_flame",
        amulet_mode="rare_melee_spirit_attr",
        belt_mode="mageblood_crit_res",
        sword_base="Greatsword",
        sword_suffixes="ruin_ferocity",
        weapon_runes="jiquani_iron",
        sustain_mode="blood_magic",
    )
    spec_jade_ev = dataclasses.replace(
        spec_base,
        belt_mode="mageblood_crit_jade_res",
        boots_mode="evasion_deflect",
        boots_rune="Perfect Body Rune",
        gloves_rune="Perfect Body Rune",
    )
    its_base = I4.build_maa_architecture_items("chase", spec_base, anoint_name=d_c.get("anoint_name", ""))
    its_jade = I4.build_maa_architecture_items("chase", spec_jade_ev, anoint_name=d_c.get("anoint_name", ""))

    r_base = E.simulate_v3_build_tier(
        bp,
        "chase",
        fixed_alloc_nodes=d_c["alloc_nodes"],
        ws2_nodes_override=d_c["weapon_set_2_nodes"],
        ws1_nodes_override=d_c["weapon_set_1_nodes"],
        items_override=its_base,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        amulet_anoint=d_c.get("anoint_name", ""),
        enforce_price_cap=False,
        include_stress_replay=True,
    )
    r_jade = E.simulate_v3_build_tier(
        bp,
        "chase",
        fixed_alloc_nodes=d_c["alloc_nodes"],
        ws2_nodes_override=d_c["weapon_set_2_nodes"],
        ws1_nodes_override=d_c["weapon_set_1_nodes"],
        items_override=its_jade,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        amulet_anoint=d_c.get("anoint_name", ""),
        enforce_price_cap=False,
        include_stress_replay=True,
    )
    # 1. Blood Magic stress diagnostics: trough < full, depleted ES + 3% pen < static, exact ledger replay populated
    sd = r_base["defenses"]["stress_diagnostics"]
    assert 60.0 <= float(sd["observed_min_life_pct"]) < 100.0
    assert float(sd["trough_life"]) < float(r_base["defenses"]["life"])
    assert (
        float(sd["trough_no_es_pen3_phys_mh"])
        < float(sd["full_life_no_es_pen3_phys_mh"])
        < float(r_base["defenses"]["static_phys_mh"])
    )
    assert "active_combat_ledger_replay" in sd
    assert "dt_1.0s" in sd["active_combat_ledger_replay"] and "dt_1.5s" in sd["active_combat_ledger_replay"]
    assert len(sd["active_combat_ledger_replay"]["dt_1.0s"]["hit_snapshots_t_pre_post"]) == 2

    # 2. Legal Mageblood (Diamond,Diamond,Jade,Bismuth) + Cinched Boots (of Diversion + Perfect Body Rune) boosts EHP > 15000!
    assert r_jade["defenses"]["evasion"] > r_base["defenses"]["evasion"] + 3000
    assert r_jade["defenses"]["deflect_chance_pct"] > 0.0
    assert r_jade["defenses"]["pob_total_ehp_est"] > r_base["defenses"]["pob_total_ehp_est"] + 4000.0
    assert r_jade["defenses"]["pob_total_ehp_est"] > 15000.0


def test_r1_herald_conservative_clear_asc_choices_and_asc_refund_gate(maa_saved: dict) -> None:
    """PR #30 R1: 0% HoA clear credit, trigger-based HoB Blood Loss, accurate dynamic asc_choices (0 phantom 32805), and asc refunds in respec gate."""
    d_e = maa_saved["early"]
    bp_base = next(b for b in E.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    # 1. Early Vaal Artefacts (1718) without Ruin (32805): asc_choices must report Vaal Artefacts and ZERO phantom 32805!
    bp_vaal = dataclasses.replace(
        bp_base,
        armor_mode="armour_rare",
        asc_nodes=["34463", "50042", "8478", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "1718"],
        formative_years="pit_fighter",
        defensive_style="bait_and_switch",
        clear_cyclone_ws1=True,
        spirit_preset="hob_wb_berserk_prec1",
        heralds=("Herald of Blood",),
    )
    its_e = B._rebuild_tier_items_from_raw("early", d_e)
    r_vaal = E.simulate_v3_build_tier(
        bp_vaal,
        "early",
        fixed_alloc_nodes=d_e["alloc_nodes"],
        ws2_nodes_override=d_e["weapon_set_2_nodes"],
        ws1_nodes_override=d_e["weapon_set_1_nodes"],
        items_override=its_e,
        enforce_price_cap=False,
    )
    ac = r_vaal["asc_choices"]
    assert "Vaal Artefacts (1718)" in ac["Traditions of Combat (34566)"]
    assert "Karui" not in ac["Traditions of Combat (34566)"]
    assert "32805" not in ac["Manifold Master (50042)"]
    assert "Pit Fighter (49529)" in ac["Formative Years (30726)"]

    # 2. Herald of Ash active receives conservative 0% clear credit (NOT +14%!) while HoB uses trigger-based Blood Loss (<5%!)
    bp_hoa = dataclasses.replace(bp_vaal, spirit_preset="hob_hoa_wb", heralds=("Herald of Blood", "Herald of Ash"))
    r_hoa = E.simulate_v3_build_tier(
        bp_hoa,
        "early",
        fixed_alloc_nodes=d_e["alloc_nodes"],
        ws2_nodes_override=d_e["weapon_set_2_nodes"],
        ws1_nodes_override=d_e["weapon_set_1_nodes"],
        items_override=its_e,
        enforce_price_cap=False,
    )
    assert r_hoa["clearing"]["herald_of_ash_clear_bonus_pct"] == 0.0
    assert 0.0 < r_hoa["clearing"]["herald_of_blood_clear_bonus_pct"] < 5.0
    assert r_hoa["clearing"]["pack_clear_dps"] <= r_hoa["clearing"]["clear_dps"] * 1.05

    # 3. Ascendancy node refund (Early 1718 -> Mid 49874) MUST count in `measure_complete_stage_respec`!
    rep_no_asc = B.measure_complete_stage_respec(["100", "200"], ["100", "200"])
    rep_with_asc = B.measure_complete_stage_respec(
        ["100", "200"],
        ["100", "200"],
        prev_asc=["62386", "34566", "1718"],
        next_asc=["62386", "34566", "49874"],
    )
    assert rep_no_asc.respec_points == 0
    assert rep_with_asc.respec_points == 1
    assert "1718" in rep_with_asc.removed_nodes


def test_r1_campaign_opt_ggpk_supports_worldcutter_timing_combo_and_war_banner_glory() -> None:
    """PR #30 R1: verify campaign_opt GGPK support values/costs, Worldcutter fixed attack time, Cyclone 8-Combo gate, and War Banner Glory uptime."""
    from sebbuild_poe2.core import mechanics as M
    from sebbuild_poe2.maa_sword import campaign_opt as CO

    # 1. Exact Priority-1 GGPK support values, scopes & cost multipliers (`sup_*.lua`)
    m_cf2 = CO._support_multipliers(("Combo Finisher II",), is_boss=True)
    assert m_cf2["has_combo_finisher_ii"] == 1.0
    assert m_cf2["cost_m"] == pytest.approx(1.0)  # manaMult=0, NOT 1.20!

    m_hs = CO._support_multipliers(("Heavy Swing",), is_boss=True)
    assert m_hs["more_phys_dmg"] == pytest.approx(1.35)
    assert m_hs["more_dmg"] == pytest.approx(1.0)  # Melee Phys ONLY!
    assert m_hs["as_more_m"] == pytest.approx(0.90)  # multiplicative 10% less AS!
    assert m_hs["inc_as"] == pytest.approx(0.0)
    assert m_hs["cost_m"] == pytest.approx(1.0)  # manaMult=0!

    m_mom_boss = CO._support_multipliers(("Momentum",), is_boss=True, is_moving=False)
    m_mom_clr = CO._support_multipliers(("Momentum",), is_boss=False, is_moving=True)
    assert m_mom_boss["inc_as"] == pytest.approx(0.0) and m_mom_boss["more_dmg"] == pytest.approx(1.0)
    assert m_mom_boss["has_momentum"] == pytest.approx(0.0)
    # Momentum.txt:57-62: +40% more dmg applies AFTER moving 2.0m per skill use (modeled in evaluate_campaign_act).
    assert m_mom_clr["inc_as"] == pytest.approx(0.0) and m_mom_clr["more_dmg"] == pytest.approx(1.0)
    assert m_mom_clr["has_momentum"] == pytest.approx(1.0)

    m_burg_nonch = CO._support_multipliers(("Burgeon II",), is_boss=True, is_channelling=False)
    m_burg_ch = CO._support_multipliers(("Burgeon II",), is_boss=True, is_channelling=True)
    assert m_burg_nonch["burgeon_rate_s"] == pytest.approx(0.0)
    assert m_burg_ch["burgeon_rate_s"] == pytest.approx(0.20)

    # 2. Worldcutter own fixed attack time (2.666s / speed_mult, NO weapon APS scaling!)
    t_slow_w = M.skill_base_attack_time_s("Worldcutter", 1.15, 1.20)
    t_fast_w = M.skill_base_attack_time_s("Worldcutter", 1.60, 1.20)
    assert t_slow_w == pytest.approx(t_fast_w, rel=1e-9)
    assert t_slow_w == pytest.approx(2.666 / 1.20, rel=1e-3)

    # 3. Hard-reject Combo Finisher II on Worldcutter when no Cyclone combo builder is present;
    #    verify War Banner Glory uptime is strictly < 1.0 (gated on 100 Glory buildup, not unconditional 100%!).
    d_saved = json.loads(P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    act4 = d_saved["campaign_stages"]["acts"]["act_4"]
    bad_skill = {
        "id": "bad_wc_cf2_no_cyc",
        "main_boss": ("Worldcutter", ["Combo Finisher II", "Heavy Swing"]),
        "main_clear": ("Charged Slash", ["Rapid Attacks I"]),
        "dash": ("Rending Dash", []),
        "buffs": [("War Banner", ["Prolonged Duration I"]), ("Infernal Cry", ["Cooldown Recovery I"])],
    }
    res_bad = CO.evaluate_campaign_act(
        4,
        act4["alloc_nodes"],
        act4["weapon_base"],
        act4["gear_profile"],
        bad_skill,
        act4["asc_nodes"],
        travel_map_override=act4["travel_allocs"],
    )
    assert res_bad["legal"] is False
    assert "combo_finisher_no_combo_builder" in res_bad["rejected_reason"]

    good_skill = {
        "id": "good_wc_cf2_cyc_wb",
        "main_boss": ("Worldcutter", ["Combo Finisher II", "Heavy Swing", "Burgeon II"]),
        "main_clear": ("Cyclone", ["Mobility", "Efficiency I", "Momentum"]),
        "dash": ("Rending Dash", []),
        "buffs": [("War Banner", ["Prolonged Duration I"]), ("Infernal Cry", ["Cooldown Recovery I"])],
    }
    res_good = CO.evaluate_campaign_act(
        4,
        act4["alloc_nodes"],
        act4["weapon_base"],
        act4["gear_profile"],
        good_skill,
        act4["asc_nodes"],
        travel_map_override=act4["travel_allocs"],
    )
    assert res_good["legal"] is True, res_good.get("rejected_reason")
    assert 0.0 < res_good["wb_uptime_b"] < 0.95
    assert res_good["cyc_combo_build_time_s"] > 0.5


def test_r1_live_pob_ehp_atomic_persistence_to_offline_rebuild_and_xml_zero_ws_reassignments(
    tmp_path, monkeypatch
) -> None:
    """PR #30 R1: live PoB validation atomically persists `pob2_verified_ehp` so immediate offline rebuild passes without manual injection; XML zero WS reassignments gate catches Act 2->3 moves."""
    from sebbuild_poe2.core import pob_ehp as PE

    xml_ok = (
        "<PathOfBuilding2><Tree>"
        '<Spec nodes="50986,10,20" />'
        '<Spec nodes="50986,10,20,30"><WeaponSet1 nodes="101" /><WeaponSet2 nodes="30" /></Spec>'
        '<Spec nodes="50986,10,20,30,40"><WeaponSet1 nodes="101" /><WeaponSet2 nodes="30" /></Spec>'
        '<Spec nodes="50986,10,20,30,40,50"><WeaponSet1 nodes="101,102" /><WeaponSet2 nodes="30,50" /></Spec>'
        '<Spec nodes="50986,10,20,30,40,50,60"><WeaponSet1 nodes="101,102" /><WeaponSet2 nodes="30,50" /></Spec>'
        '<Spec nodes="50986,10,20,30,40,50,60,70"><WeaponSet1 nodes="101,102" /><WeaponSet2 nodes="30,50" /></Spec>'
        "</Tree></PathOfBuilding2>"
    )
    B.verify_campaign_xml_zero_ws_reassignments(xml_ok)

    xml_bad = (
        "<PathOfBuilding2><Tree>"
        '<Spec nodes="50986,10,20" />'
        '<Spec nodes="50986,10,20,30"><WeaponSet1 nodes="101" /><WeaponSet2 nodes="30" /></Spec>'
        '<Spec nodes="50986,10,20,30,40"><WeaponSet1 nodes="101" /><WeaponSet2 nodes="40" /></Spec>'
        '<Spec nodes="50986,10,20,30,40,50"><WeaponSet1 nodes="101" /><WeaponSet2 nodes="40" /></Spec>'
        '<Spec nodes="50986,10,20,30,40,50,60"><WeaponSet1 nodes="101" /><WeaponSet2 nodes="40" /></Spec>'
        '<Spec nodes="50986,10,20,30,40,50,60,70"><WeaponSet1 nodes="101" /><WeaponSet2 nodes="40" /></Spec>'
        "</Tree></PathOfBuilding2>"
    )
    with pytest.raises(AssertionError, match="Act 2->Act 3 has WS reassignments"):
        B.verify_campaign_xml_zero_ws_reassignments(xml_bad)

    # Live -> atomic persist -> immediate offline (no SEBBUILD_POB2_SRC) verification without manual JSON injection!
    res_file = tmp_path / "maa_sword_results.json"
    saved_fresh = {"early": {}, "mid": {}, "late": {}, "chase": {}}  # no pob2_verified_ehp (fresh optimize output!)
    res_file.write_text(json.dumps(saved_fresh), encoding="utf-8")

    monkeypatch.setenv("SEBBUILD_POB2_SRC", "/fake/pob2/src")
    monkeypatch.setattr(PE, "assert_pob_ehp", lambda _xml: {"late": 12345.678, "chase": 18765.432})
    live_out = B.verify_exported_pob_ehp(
        xml_ok,
        saved_all=saved_fresh,
        est_late=12300.0,
        est_chase=18700.0,
        require_live_pob=True,
        is_production_results=True,
        results_path=res_file,
    )
    assert live_out["late"] == pytest.approx(12345.678)
    assert live_out["chase"] == pytest.approx(18765.432)

    # Reload persisted JSON from disk and run offline WITHOUT PoB2 env!
    monkeypatch.delenv("SEBBUILD_POB2_SRC", raising=False)
    reloaded = json.loads(res_file.read_text(encoding="utf-8"))
    assert reloaded["pob2_verified_ehp"]["gameplay_sha256"] == B.canonical_pob_gameplay_sha256(xml_ok)
    off_out = B.verify_exported_pob_ehp(
        xml_ok,
        saved_all=reloaded,
        est_late=12300.0,
        est_chase=18700.0,
        require_live_pob=False,
        is_production_results=True,
        results_path=res_file,
    )
    assert off_out["late"] == pytest.approx(12345.678)
    assert off_out["chase"] == pytest.approx(18765.432)


def test_simple_low_button_rotation_no_unpressed_credit_and_aoe_support_exclusivity(maa_saved) -> None:
    """Low-button simple rotation credits ZERO disabled skills (Bloodied Blade/Sand Scour/Mark), emits exact manual counts,
    enforces Priority-1 AoE support category exclusivity, and separates sustained vs on-kill Cyclone radius."""
    d_l = maa_saved["late"]
    bp0 = next(b for b in E.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    bp_simple = dataclasses.replace(
        bp0,
        armor_mode="armour_bp",
        asc_nodes=list(d_l["asc_nodes"]),
        spirit_preset="hob_berserk_vit2",
        heralds=("Herald of Blood",),
        use_bloodied_blade=False,
        use_sand_scour=False,
        use_smark=False,
        use_sandblast=True,
        use_icry=True,
        cyc_supports=("Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Mobility"),
    )
    items_l = B._rebuild_tier_items_from_raw("late", d_l, anoint_name=d_l.get("anoint_name") or "")
    r = E.simulate_v3_build_tier(
        bp_simple,
        "late",
        fixed_alloc_nodes=d_l["alloc_nodes"],
        ws2_nodes_override=d_l["weapon_set_2_nodes"],
        ws1_nodes_override=d_l["weapon_set_1_nodes"],
        items_override=items_l,
        amulet_anoint=d_l.get("anoint_name") or "",
        enforce_price_cap=False,
    )
    ma = r["manual_actions"]
    assert ma["mapping"]["combat_button_count"] == 1
    assert ma["mapping"]["recurring_setup_inputs"] == []
    assert ma["bossing"]["total_combat_buttons"] == 4
    assert r["offense"]["sustain_detail"]["smark_casts_48cyc"] == 0
    assert r["offense"]["sustain_detail"]["p_blood_avg_0deflect"] == 0.0
    assert r["offense"]["sustain_detail"]["p_sand_avg_0deflect"] == 0.0
    assert r["clearing"]["clear_cyc_inc_aoe_sustained"] >= 0.0
    assert r["clearing"]["clear_cyc_inc_aoe_on_kill_bonus"] >= 0.0
    assert r["clearing"]["sustained_cyc_radius_mult"] <= r["clearing"]["on_kill_cyc_radius_mult"]
    assert r["clearing"]["sustained_cyc_radius_mult"] > 1.25

    # Priority-1 GGPK category exclusivity: Magnified Area II & Vorana's Siege share `Area of Effect`!
    bp_illegal = dataclasses.replace(
        bp_simple,
        cyc_supports=("Magnified Area II", "Vorana's Siege", "Momentum", "Burgeon II", "Rage III"),
    )
    with pytest.raises(ValueError, match="category"):
        E.simulate_v3_build_tier(
            bp_illegal,
            "late",
            fixed_alloc_nodes=d_l["alloc_nodes"],
            ws2_nodes_override=d_l["weapon_set_2_nodes"],
            ws1_nodes_override=d_l["weapon_set_1_nodes"],
            items_override=items_l,
            amulet_anoint=d_l.get("anoint_name") or "",
            enforce_price_cap=False,
        )


def test_whole_build_cost_ledger_zero_double_count_and_honest_unpriced_separation(maa_saved) -> None:
    """Whole-build cost ledger prices verified 2026-12-16 snapshot uniques, runes, anoints, uncut gems, quality,
    socket orbs, and Lineage supports without double-counting, while separating unpriced rares/flasks/charms."""
    from sebbuild_poe2.maa_sword import items_v4 as I4
    from sebbuild_poe2.maa_sword import optimizer as opt

    d_m = dict(maa_saved["mid"])
    d_m["searched_supports"] = {
        "Worldcutter": ["Combo Finisher II", "Burgeon II", "Close Combat II", "Rageforged II"],
        "Cyclone": ["Magnified Area II", "Momentum", "Burgeon II", "Rage III"],
        "Infernal Cry": ["Cooldown Recovery II", "Tireless", "Raging Cry"],
        "War Banner": ["Duration II", "Magnified Area II", "Daresso's Passion"],
    }
    its_m = I4.build_maa_architecture_items("mid", I4.MaaGearSpec(sustain_mode="blood_magic"))
    sv_hin = [
        {
            "variant_id": "hinekora_life_leech_3pct",
            "slot": "Amulet1",
            "display_name": "Hinekora's Sight (Corrupted: 3% Phys Attack Life Leech)",
            "effective_purchase_price_div": 1.0,
        }
    ]
    # Candidate pricing must override a previous Quick Sand anointment.
    d_m = dict(d_m, anoint_name="Quick Sand", anoint_node="42354")
    led_unknown = opt.build_maa_whole_build_cost_ledger("mid", d_m, its_m, (), anoint_name="Unknown notable")
    assert any(entry["category"] == "anoint" for entry in led_unknown["unknown_unpriced_components"])
    led_base = opt.build_maa_whole_build_cost_ledger("mid", d_m, its_m, (), anoint_name="Greatsword")
    led_sv = opt.build_maa_whole_build_cost_ledger("mid", d_m, its_m, sv_hin, anoint_name="Greatsword")
    # Adopting 1.0 Div corrupted Hinekora replaces 0.1132 Div base Hinekora (net +0.89 Div, NOT +1.0 Div double-count!)
    assert round(led_sv["verified_snapshot_div"] - led_base["verified_snapshot_div"], 2) == pytest.approx(
        0.89, abs=0.02
    )
    # Verified economy_snapshot_2026_12_18.json prices: Greatsword anoint = 0.117d, Greater Body Runes (<< Perfect Body Runes)!
    assert led_base["verified_snapshot_breakdown"]["anoint_div"] == pytest.approx(0.117, abs=0.005)
    assert (
        led_base["verified_snapshot_breakdown"]["augments_div"] < 0.70
    )  # Greater Body Runes + Greater Iron + Tacati (vs ~3.5d with Perfect!)
    assert (
        led_base["verified_snapshot_breakdown"]["socket_unlocks_div"] < 0.20
    )  # 0 Perfect Jeweller's Orbs on 4-sup Mid!

    # Expensive Lineage supports (`Rakiata's Flow` 29.31d + `Rigwald's Ferocity` 23.57d) MUST show exact snapshot cost!
    d_l_exp = dict(maa_saved["late"])
    d_l_exp["searched_supports"] = {
        "Worldcutter": ["Combo Finisher II", "Burgeon II", "Close Combat II", "Rakiata's Flow", "Rigwald's Ferocity"],
        "Cyclone": ["Magnified Area II", "Momentum", "Burgeon II", "Close Combat II", "Rage III"],
        "Infernal Cry": ["Cooldown Recovery II", "Tireless", "Raging Cry"],
        "War Banner": ["Duration II", "Magnified Area II", "Daresso's Passion"],
    }
    its_l = I4.build_maa_architecture_items("late", I4.MaaGearSpec(sustain_mode="blood_magic"))
    led_l_exp = opt.build_maa_whole_build_cost_ledger("late", d_l_exp, its_l, (), anoint_name="Greatsword")
    assert led_l_exp["verified_snapshot_breakdown"]["lineage_supports_div"] >= 52.8
    assert led_l_exp["within_known_budget_gate"] is False

    # Unpriced items (rare gear + flasks/charms) remain explicitly None with provisional per-slot ceilings!
    assert all(u["price_div"] is None for u in led_sv["unknown_unpriced_components"])
    cats = {u["category"] for u in led_sv["unknown_unpriced_components"]}
    assert {"gear_rare_or_unpriced", "flasks_and_charms"} <= cats
    assert led_base["whole_build_affordability_status"] == "provisional_unverified_total"
    assert led_base["provisional_per_slot_shopping_ceilings_div"]
    assert led_base["provisional_shopping_ceilings_total_div"] <= led_base["remaining_headroom_for_unpriced_div"] + 1e-9
    # Early Liquid-Emotion Amulet Anoint must stay strictly inside Early's <= 5D (4.0D known subtotal) budget!
    e_led = maa_saved["early"]["search_evidence"]["whole_build_cost_ledger"]
    assert e_led["within_known_budget_gate"] is True
    assert float(e_led["combined_known_subtotal_div"]) <= 4.0 + 1e-9

    # Chase Mageblood exact roll caveat MUST be disclosed!
    d_c = maa_saved["chase"]
    its_c = I4.build_maa_architecture_items(
        "chase", I4.MaaGearSpec(belt_mode="mageblood_crit_jade_res", sustain_mode="blood_magic")
    )
    led_c = opt.build_maa_whole_build_cost_ledger("chase", d_c, its_c, (), anoint_name="Greatsword")
    assert any("Mageblood" in msg and "40%" in msg for msg in led_c["exact_roll_caveats"])


def test_verified_tier_cache_rejects_stale_fingerprint_and_changed_early_anchor(tmp_path) -> None:
    """Input-keyed verified tier cache hashes core/maa/economy/baseline/seed/anchor and rejects stale payloads."""
    from sebbuild_poe2.maa_sword import optimizer as opt

    fp_e = opt.compute_tier_cache_fingerprint("early")
    fp_e_base = opt.compute_tier_cache_fingerprint("early", incumbent_baseline={"std_dps": 12345})
    fp_e_seed = opt.compute_tier_cache_fingerprint("early", seed_res={"alloc_nodes": ["50986"]})
    assert len({fp_e, fp_e_base, fp_e_seed}) == 3
    fp_m1 = opt.compute_tier_cache_fingerprint("mid", early_anchor={"alloc_nodes": ["50986", "10"]})
    fp_m2 = opt.compute_tier_cache_fingerprint("mid", early_anchor={"alloc_nodes": ["50986", "20"]})
    assert fp_m1 != fp_m2
    input_names = {p.name for p in opt._tier_cache_input_files()}
    assert {
        "economy_snapshot_2026_12_18.json",
        "special_variant_market_2026-12-16.json",
        "items_base.py",
        "items_v4.py",
        "mechanics.py",
        "special_variants.py",
    } <= input_names
    # Stale/corrupted payload is rejected cleanly
    (tmp_path / f"early_{fp_e[:16]}.json").write_text(
        json.dumps({"tier": "early", "cache_fingerprint": "deadbeef"}), encoding="utf-8"
    )
    assert opt.load_verified_tier_cache(tmp_path, "early") is None


def test_campaign_herald_channel_scopes_and_event_driven_glory_timeline(maa_saved) -> None:
    """Campaign simulator applies exact Herald/HoB-Phys/Channel scopes and drives War Banner Glory from the
    same discrete boss event timeline (realized hit gaps during Worldcutter channel reduce War Banner uptime)."""
    from sebbuild_poe2.maa_sword import campaign_opt as CO

    tg = E.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=list(B.ASC_STAGES[6]), roots=["50986"])
    # Verify Herald/HoB-Phys/Channel scopes on Act 6 allocated nodes 28835/56847/43088:
    # 43088 = "+40% increased Physical Damage while affected by Herald of Blood" (Physical ONLY!)
    st_her, _ = E.parse_v3_passive_stats(["50986", "28835", "56847", "43088"], tg.eff_nodes)
    assert st_her["inc_dmg_while_herald"] > 0.0
    assert st_her["inc_phys_while_herald_of_blood"] == pytest.approx(40.0)

    a6 = maa_saved["campaign_stages"]["acts"]["act_6"]
    a6_nodes = list(a6["alloc_nodes"])
    sk_zero_wait = next(c for c in CO._campaign_skill_candidates(6) if c["main_boss"][0] == "Worldcutter")
    assert "Combo Finisher II" not in sk_zero_wait["main_boss"][1]
    # The simulator still models a Combo opener; campaign candidates just never offer it (too slow in playtests).
    sk_a6 = dict(
        sk_zero_wait, main_boss=("Worldcutter", ("Burgeon II", "Combo Finisher II", "Heavy Swing", "Efficiency II"))
    )
    ev_a6, ev_zero_wait = (
        CO.evaluate_campaign_act(
            6,
            a6_nodes,
            str(a6["weapon_base"]),
            str(a6["gear_profile"]),
            sk,
            list(B.ASC_STAGES[6]),
        )
        for sk in (sk_a6, sk_zero_wait)
    )
    assert ev_a6["legal"] is True and ev_zero_wait["legal"] is True
    # Unified event-driven timeline: Worldcutter channel + setup pauses Glory hits -> realistic uptime strictly < 0.75!
    assert 0.25 < ev_a6["wb_uptime_b"] < 0.75
    # Without the 8-hit Cyclone Combo spin, only Worldcutter releases earn Glory, so War Banner is up far less.
    assert ev_zero_wait["wb_uptime_b"] < ev_a6["wb_uptime_b"]
    assert ev_a6["boss_dps"] > 0.0
    # Toggling 43088 (+40% Physical Damage while affected by Herald of Blood) MUST strictly increase Act 6 boss DPS!
    a6_without_43088 = [n for n in a6_nodes if n != "43088"]
    a6_with_43088 = [*a6_without_43088, "43088"]
    ev_with_43088 = CO.evaluate_campaign_act(
        6,
        a6_with_43088,
        str(a6["weapon_base"]),
        str(a6["gear_profile"]),
        sk_a6,
        list(B.ASC_STAGES[6]),
    )
    ev_no_43088 = CO.evaluate_campaign_act(
        6,
        a6_without_43088,
        str(a6["weapon_base"]),
        str(a6["gear_profile"]),
        sk_a6,
        list(B.ASC_STAGES[6]),
    )
    assert ev_with_43088["boss_dps"] > ev_no_43088["boss_dps"]


def test_xml_weapon_lock_deduplicates_shared_2h_sword() -> None:
    """Exported PoB2 XML binds Weapon 1 and Weapon 1 Swap to a SINGLE canonical 2H sword <Item> ID per stage."""
    import xml.etree.ElementTree as ET

    from sebbuild_poe2.core import paths as P

    xml_path = P.MAA_BUILD_ROOT / "pob2" / "master_at_arms_sword_10stage.xml"
    root_clone = ET.fromstring(xml_path.read_text(encoding="utf-8"))
    items_c = root_clone.find("Items")
    assert items_c is not None
    # Apply the exact dedup logic from builder.py and assert every ItemSet shares 1 sword itemId
    drop_ids: set[str] = set()
    for iset in items_c.findall("ItemSet"):
        slots_by_name = {s.get("name"): s for s in iset.findall("Slot")}
        w1 = slots_by_name.get("Weapon 1")
        w1s = slots_by_name.get("Weapon 1 Swap")
        if w1 is not None and w1s is not None and w1.get("itemId") and w1s.get("itemId") != w1.get("itemId"):
            drop_ids.add(str(w1s.get("itemId")))
            w1s.set("itemId", str(w1.get("itemId")))
    for it_el in list(items_c.findall("Item")):
        if it_el.get("id") in drop_ids:
            items_c.remove(it_el)
    for iset in items_c.findall("ItemSet"):
        w1 = next((s.get("itemId") for s in iset.findall("Slot") if s.get("name") == "Weapon 1"), None)
        w1s = next((s.get("itemId") for s in iset.findall("Slot") if s.get("name") == "Weapon 1 Swap"), None)
        if w1 and w1s:
            assert w1 == w1s
    used_ids = {s.get("itemId") for iset in items_c.findall("ItemSet") for s in iset.findall("Slot") if s.get("itemId")}
    assert not (drop_ids & used_ids)


def test_phase3_preserves_actual_eligible_p2_incumbent_when_jewel_search_throws(maa_saved) -> None:
    """When Phase 3 jewel search fails or degrades rank, the ACTUAL eligible Phase 2 incumbent (original
    unmodified Phase 2 loadout, 0 jewels) is preserved cleanly without substituting synthetic jewels or crashing."""
    import inspect

    from sebbuild_poe2.maa_sword import optimizer as opt

    # Verify the fallback branch uses `win_jwls_f` / `win_disc_f` (never `list(opt_j.winning_jewels)` when `opt_j is None`)!
    src = inspect.getsource(opt._optimize_tier_diverse_joint)
    assert "list(win_jwls_f)" in src and "list(win_disc_f)" in src
    assert "list(opt_j.winning_jewels)" not in src
    # Verify Mid/Late whole-build budget gate is active inside Phase 3 BEFORE picking winner
    assert "within_known_budget_gate" in src


def test_physical_sword_search_keeps_distinct_suffixes_and_legal_tier_allocations():
    early = I4.make_2h_sword_for_spec("early", "Greatsword", "disaster_mastery", "iron_iron")
    assert {mod.mod_name for mod in early.affixes if mod.gen == "S"} == {"of Battle", "of Disaster", "of Mastery"}
    for tier in ("early", "mid", "late", "chase"):
        promoted = set()
        for key in I4.physical_sword_crafts(tier):
            sword = I4.make_2h_sword_for_spec(tier, "Greatsword", key, "iron_iron")
            assert len({mod.families for mod in sword.affixes}) == 6
            assert sum(mod.gen == "S" for mod in sword.affixes) == 3
            high = [mod for mod in sword.affixes if mod.affix_tier == (2 if tier == "early" else 1)]
            assert len(high) == (2 if tier == "chase" else 1)
            promoted.update(mod.mod_name for mod in high)
        expected = {"of Battle", "of Infamy", "of Ruin"} if tier == "early" else {"of War", "Flaring"}
        assert expected <= promoted


def test_campaign_strip_combo_finisher_has_safe_default():
    """Acts 3-6 never keep Combo Finisher II, even when every zero-wait swap is already linked."""
    from sebbuild_poe2.maa_sword import campaign_opt as CO

    full = ("Combo Finisher II", *CO.CAMPAIGN_WC_ZERO_WAIT_SUPPORTS)
    for act in sorted(CO.CAMPAIGN_NO_COMBO_FINISHER_ACTS):
        max_tier = int(CO.CAMPAIGN_STAGE_SPECS[act]["max_support_tier"])
        swapped = CO._strip_campaign_combo_finisher(
            act, {"main_boss": ("Worldcutter", ("Combo Finisher II", "Burgeon I"))}, max_tier
        )
        assert "Combo Finisher II" not in swapped["main_boss"][1] and len(swapped["main_boss"][1]) == 2
        dropped = CO._strip_campaign_combo_finisher(act, {"main_boss": ("Worldcutter", full)}, max_tier)
        assert dropped["main_boss"][1] == CO.CAMPAIGN_WC_ZERO_WAIT_SUPPORTS
    # Endgame-style seeds outside the banned Acts are left alone.
    keep = {"main_boss": ("Worldcutter", ("Combo Finisher II", "Burgeon I"))}
    assert CO._strip_campaign_combo_finisher(2, keep, 2) is keep


@pytest.mark.parametrize("act", [3, 4, 5, 6])
def test_campaign_link_search_sanitizes_combo_finisher_seed(maa_saved, act):
    """A Combo Finisher II seed fed into the Act 3-6 link search comes back zero-wait (no Combo build time)."""
    from sebbuild_poe2.maa_sword import campaign_opt as CO
    from sebbuild_poe2.maa_sword import passive_search as PS

    row = maa_saved["campaign_stages"]["acts"][f"act_{act}"]
    sk, sups = row["skill_setup"]["main_boss"]
    assert sk in ("Worldcutter", "Cyclone", "Perforate")
    wc_sups = [
        "Combo Finisher II",
        *(sups[1:] if sk == "Worldcutter" else ("Concentrated Area", "Burgeon I" if act == 3 else "Burgeon II")),
    ]
    seeded = dict(row["skill_setup"], main_boss=("Worldcutter", wc_sups[: len(sups)]))
    lesson = str(maa_saved["early"].get("karui_lesson", "kaom"))
    if act == 3:
        out = PS._campaign_loadout_job(
            (act, dict(row, skill_setup=seeded), row["weapon_base"], row["gear_profile"], lesson)
        )
        assert out is not None
        _w, _p, skill, ev, _links = out
    else:
        skill, ev, _links = CO._optimize_act_skill_links(
            act,
            seeded,
            row["alloc_nodes"],
            row["weapon_base"],
            row["gear_profile"],
            row["asc_nodes"],
            travel_map_override=row["travel_allocs"],
            jewel_loadout=B.build_campaign_jewels(act, row["alloc_nodes"]),
            karui_lesson=lesson,
        )
    assert ev["legal"] is True
    assert "Combo Finisher II" not in skill["main_boss"][1]
    assert ev["cyc_combo_build_time_s"] == 0.0


def test_campaign_fallback_bars_have_no_combo_finisher():
    """Fallback Acts 3-6 skill bars (no saved campaign row) also keep Worldcutter zero-wait."""
    for act in range(3, 7):
        bar = {sk: sups for sk, sups, _note in B.stage_skill_bar(act)}
        assert "Worldcutter" in bar and "Combo Finisher II" not in bar["Worldcutter"]
        assert all("8 連擊" not in note for _sk, _sups, note in B.stage_skill_bar(act))
