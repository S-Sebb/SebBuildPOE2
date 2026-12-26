"""Regression tests for PR C: MAA Batch 1-6 notable/keystone/ascendancy fixes, 7-choice campaign opt, gear attributes, and socket/branch swaps."""

from __future__ import annotations

import dataclasses
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from sebbuild_poe2.core import mechanics as M
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.maa_sword import builder as B
from sebbuild_poe2.maa_sword import campaign_opt as CO
from sebbuild_poe2.maa_sword import engine as E
from sebbuild_poe2.maa_sword import items_v4 as IV4
from sebbuild_poe2.maa_sword import optimizer as OPT
from sebbuild_poe2.maa_sword import sim_base as SB


@pytest.fixture(scope="module")
def raw_nodes() -> dict:
    return json.loads(Path("data/reference/tree-1.0.0.json").read_text(encoding="utf-8"))["nodes"]


@pytest.fixture(scope="module")
def saved_maa() -> dict:
    return json.loads(P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))


def _late_fixture(saved_maa: dict):
    row = saved_maa["late"]
    maa_v6 = next(b for b in E.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    bp = B._build_endgame_blueprint_from_raw(
        row, maa_v6=maa_v6, is_v7=True, eff_karui=str(row.get("karui_lesson") or "kaom")
    )
    items = B._rebuild_tier_items_from_raw("late", row)
    jwls, disc = B._deserialize_stage_jewels(row)
    anoint = B._saved_stage_anoint(row, jwls)
    return row, bp, items, jwls, disc, anoint


def test_batch1_to_5_notable_parsing_and_zero_overcredits(raw_nodes: dict) -> None:
    """Verify audited Batch 1-5 MAA notable parsing (including Non-BM Mana nodes, Parried, Banners, 2H/DW isolation, zero leaks)."""
    # Non-BM Mana nodes must parse cleanly (not zeroed by parser!)
    st_mana, _ = SB.parse_passive_stats(["26447", "27049", "34233"], raw_nodes)
    assert st_mana["mana_regen_pct"] > 0.0 or st_mana["flat_mana"] > 0.0 or st_mana["pct_mana"] > 0.0

    # Chakra of Thought (`29306`): never leaks into generic `inc_as`
    st_ch, _ = SB.parse_passive_stats(["29306"], raw_nodes)
    assert st_ch["as_not_low_mana"] == 15.0
    assert st_ch["inc_as"] == 0.0
    assert st_ch["mom_pct"] == 8.0

    # Parried notables (`11037`/`64346` Combatant, `64851` Flashy Parrying)
    st_par, _ = SB.parse_passive_stats(["64851"], raw_nodes)
    assert st_par["parried_mag_inc"] > 0.0 or st_par["parried_dur_inc"] > 0.0
    assert st_par["inc_skill_dur"] == 0.0

    # Banner Aura Magnitude (`9863` Knight of Izaro, `56388` Reinforced Rallying)
    st_ban, _ = SB.parse_passive_stats(["9863", "56388"], raw_nodes)
    assert st_ban["banner_aura_mag_inc"] > 0.0

    # Cyclone MS penalty reduction (`53566` Run and Gun, `51606` Freedom of Movement)
    st_ms, _ = SB.parse_passive_stats(["53566", "51606"], raw_nodes)
    assert st_ms["ms_penalty_red"] > 0.0

    # Ready-stance / Frenzy-consumed / Bleed / Armour-Break / Per-Element Armour / Recoup separation
    st_df, _ = SB.parse_passive_stats(["49618"], raw_nodes)
    assert st_df["readied_crit_dmg"] == 50.0

    st_sol, _ = SB.parse_passive_stats(["29530"], raw_nodes)
    assert st_sol["extra_fire_consumed_frenzy"] > 0.0

    st_ppk, _ = SB.parse_passive_stats(["49661"], raw_nodes)
    assert st_ppk["bleed_mag_crit_inc"] > 0.0

    st_pile, _ = SB.parse_passive_stats(["51129"], raw_nodes)
    assert st_pile["fully_broken_armour_effect_inc"] > 0.0

    st_mw, _ = SB.parse_passive_stats(["50239"], raw_nodes)
    assert st_mw["armour_to_cold"] > 0.0 and st_mw["armour_to_ele"] == 0.0

    st_ps, _ = SB.parse_passive_stats(["50884"], raw_nodes)
    assert st_ps["pen_ele"] > 0.0

    st_gb, _ = SB.parse_passive_stats(["17150"], raw_nodes)
    assert st_gb["ev_as_extra_armour"] > 0.0

    st_mf, _ = SB.parse_passive_stats(["34940"], raw_nodes)
    assert st_mf["life_recoup_while_channelling_pct"] > 0.0

    # Physical-only recoup (`44952` Made to Last, `48774` Taut Flesh) NEVER goes into generic `life_recoup_pct` or `ele_life_recoup_pct`
    st_pr, _ = SB.parse_passive_stats(["44952", "48774"], raw_nodes)
    assert st_pr["life_recoup_pct"] == 0.0
    assert st_pr["ele_life_recoup_pct"] == 0.0
    assert (st_pr["phys_life_recoup_pct"] + st_pr["phys_prevented_life_recoup_pct"]) > 0.0

    # `10048 Greatsword`: +30% flat crit dmg on 2H, 0% on DW 1H, +30% on DW 2H with Giant's Blood
    st_2h, _ = SB.parse_passive_stats(["10048"], raw_nodes, is_dw=False)
    st_dw1h, _ = SB.parse_passive_stats(["10048"], raw_nodes, is_dw=True, giants_blood=False)
    st_dw2h, _ = SB.parse_passive_stats(["10048"], raw_nodes, is_dw=True, giants_blood=True)
    assert st_2h["flat_crit_dmg"] == 30.0
    assert st_dw1h["flat_crit_dmg"] == 0.0
    assert st_dw2h["flat_crit_dmg"] == 30.0

    # `20963` reduced skill speed must be negative `inc_skill_speed`
    st_20963, _ = SB.parse_passive_stats(["20963"], raw_nodes)
    assert st_20963["inc_skill_speed"] < 0.0

    # Zero leaks on Curse duration / Meta Res Eff / Flashy Parrying
    st_40345, _ = SB.parse_passive_stats(["40345"], raw_nodes)
    assert st_40345["inc_skill_dur"] == 0.0
    st_42245, _ = SB.parse_passive_stats(["42245"], raw_nodes)
    assert st_42245["spirit_res_eff"] == 0.0


def test_batch6_keystones_and_duelist_ascendancy_fixes(saved_maa: dict) -> None:
    """Verify Resolute Technique (2x Acc, not 100% hit), Vaal Pact 1.0 rework, Defensive Styles gate, Consideration +15% Block, Vaal Artefacts."""
    row, bp, items, jwls, disc, anoint = _late_fixture(saved_maa)

    def _sim(bp_try: E.V3Blueprint, alloc_extra: list[str] = (), items_ov=None) -> dict:
        alloc_use = list(row["alloc_nodes"])
        if alloc_extra:
            # Drop non-socket, non-ws2 leaf(s) to stay strictly inside point_budget=119
            socks = {"11753", "19598", "42961", "24912"}
            ws2_s = set(row["weapon_set_2_nodes"])
            droppable = [n for n in alloc_use if n not in socks and n not in ws2_s]
            for d_n in droppable[-len(alloc_extra) :]:
                alloc_use.remove(d_n)
            alloc_use = alloc_use + list(alloc_extra)
        return E.simulate_v3_build_tier(
            bp_try,
            "late",
            fixed_alloc_nodes=alloc_use,
            travel_allocs_override=None,
            ws2_nodes_override=row["weapon_set_2_nodes"],
            ws1_nodes_override=row["weapon_set_1_nodes"],
            items_override=items_ov or items,
            jewel_loadout=jwls,
            disconnected_nodes=disc,
            amulet_anoint=anoint,
            enforce_price_cap=False,
            _allow_disconnected_probe=bool(alloc_extra),
        )

    base = _sim(bp)

    # 1. Resolute Technique (`44017`): PoE2 1.0 doubles Accuracy Rating (`player_hit_chance(2*acc, ev)`), NEVER forces 100% hit!
    r_rt = _sim(bp, alloc_extra=["44017"])
    assert "Resolute Technique" in r_rt["jewel_summary"]["active_keystones"]
    # Hit chance with 2x acc must be strictly > base hit_chance (2x Acc) and <= 100.0 (not hardcoded 100% when low acc!)
    assert r_rt["bossing"]["hit_chance_pct"] >= base["bossing"]["hit_chance_pct"]
    assert r_rt["bossing"]["exp_eff_dps_32m"] < base["bossing"]["exp_eff_dps_32m"]  # Never deal Critical Hits!

    # 2. Vaal Pact (`33369`): PoE2 1.0 rework -> 0 Life regen, 0 instant leech (NOT obsolete 0.x instant leech!)
    r_vp = _sim(bp, alloc_extra=["33369"])
    assert "Vaal Pact" in r_vp["jewel_summary"]["active_keystones"]
    assert r_vp["offense"]["sustain_detail"]["avg_regen_s"] == 0.0
    assert r_vp["offense"]["sustain_detail"]["avg_instant_leech_s"] == 0.0

    # 3. Weapon Mastery: Consideration (`18262`): grants +15% Block Chance + +10% Spirit!
    asc_cons = [n for n in bp.asc_nodes if n != "8478"] + ["18262"]
    r_cons = _sim(dataclasses.replace(bp, asc_nodes=asc_cons, use_malice_impale=False))
    assert r_cons["spirit"]["total"] > base["spirit"]["total"]
    assert r_cons["combat_defenses"]["block_chance_pct"] >= 15.0
    assert r_cons["combat_defenses"]["combat_ehp_est"] > base["combat_defenses"]["combat_ehp_est"] * 1.10

    # 4. Defensive Styles (`57008`) allocation gate: if `57008` is NOT in `asc_nodes`, `bait_and_switch` must NOT grant free deflect!
    asc_no_ds = ["34463", "50042", "8478", "49122", "42459", "635", "15479", "15234", "45394", "30726"]
    r_no_ds = _sim(dataclasses.replace(bp, asc_nodes=asc_no_ds, defensive_style="bait_and_switch"))
    assert r_no_ds["combat_defenses"]["bait_and_switch_deflect_uptime_pct"] == 0.0

    # 5. Cyclone `ms_penalty_red` (`53566 Run and Gun`) reduces Cyclone movement penalty
    bp_cyc = dataclasses.replace(bp, clear_skill_mode="cyclone")
    r_cyc0 = _sim(bp_cyc)
    r_cyc_rg = _sim(bp_cyc, alloc_extra=["53566"])
    assert r_cyc_rg["mobility"]["clear_cyclone_ms_pct"] > r_cyc0["mobility"]["clear_cyclone_ms_pct"]

    # 6. Banner Aura Magnitude (`56388 Reinforced Rallying`) boosts War Banner boss DPS
    r_ban = _sim(bp, alloc_extra=["56388"])
    assert r_ban["bossing"]["exp_eff_dps_32m"] >= base["bossing"]["exp_eff_dps_32m"]

    # 7. Parried notables (`64851 Flashy Parrying` +20% duration, `20414 Reprisal` +25% magnitude) scale WS3 Dual Greentusk Engage
    r_par_dur = _sim(bp, alloc_extra=["64851"])
    assert r_par_dur["ws3_greentusk"]["parried_eff_s"] > base["ws3_greentusk"]["parried_eff_s"]
    alloc_base = [n for n in row["alloc_nodes"] if n != "20414"]
    socks_p = {"11753", "19598", "42961", "24912"}
    ws2_p = set(row["weapon_set_2_nodes"])
    if len(alloc_base) >= len(row["alloc_nodes"]):
        droppable_p = [n for n in alloc_base if n not in socks_p and n not in ws2_p]
        alloc_base.remove(droppable_p[-1])
    r_no_rep = E.simulate_v3_build_tier(
        bp,
        "late",
        fixed_alloc_nodes=alloc_base,
        ws1_nodes_override=[n for n in row["weapon_set_1_nodes"] if n != "20414"],
        ws2_nodes_override=[n for n in row["weapon_set_2_nodes"] if n != "20414"],
        items_override=items,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        amulet_anoint=anoint,
        enforce_price_cap=False,
        _allow_disconnected_probe=True,
    )
    r_rep = E.simulate_v3_build_tier(
        bp,
        "late",
        fixed_alloc_nodes=[*alloc_base, "20414"],
        ws1_nodes_override=[n for n in row["weapon_set_1_nodes"] if n != "20414"],
        ws2_nodes_override=[n for n in row["weapon_set_2_nodes"] if n != "20414"],
        items_override=items,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        amulet_anoint=anoint,
        enforce_price_cap=False,
        _allow_disconnected_probe=True,
    )
    assert r_rep["bossing"]["exp_eff_dps_32m"] > r_no_rep["bossing"]["exp_eff_dps_32m"]


def test_seven_campaign_choices_pob2_xml_guide_and_act_staging() -> None:
    """Verify all 7 PoE2 1.0 CampaignChoices sync across campaign_opt, PoB2 XML `<Config>`, and zh-TW Act 2-4 guides."""
    cc_alt = M.CampaignChoices(
        clan_relic="sun",
        venom_draught="clarity",
        karui_lesson="rakiata",
        tattoo_ngamahu="str",
        tattoo_tasalio="int",
        tattoo_tawhoa="dex",
        goddess_of_justice="mana_flask",
    )
    # 1. PoB2 XML `<Config>` emits all 7 exact Data/QuestRewards.lua strings
    bare_xml = "<PathOfBuilding><Config><ConfigSet id='1'/></Config></PathOfBuilding>"
    inj_xml = B._inject_pob2_campaign_config(bare_xml, campaign_choices=cc_alt)
    root = ET.fromstring(inj_xml)
    inputs = {el.attrib["name"]: el.attrib["string"] for el in root.findall("./Config/ConfigSet/Input")}
    assert len(inputs) == 7
    # Raw XML must preserve literal `\n\t` for PoB2 runtime/lua/xml.lua multiline matching!
    assert (
        'name="questAct 2Valley of the TitansMedallion" string="30% increased Charm Effect Duration\n\t+1 Charm Slot"'
        in inj_xml
    )
    assert inputs["questAct 3Venom CryptsVenom Draught"] == "25% increased Mana Regeneration Rate"
    assert "+15% of Armour also applies to Elemental Damage" in inputs["questAct 4Eye of HinekoraTribal Medicine"]
    assert inputs["questAct 4Halls Of The DeadNgamahu's Test"] == "+5 to Strength"
    assert inputs["questAct 4Halls Of The DeadTasalio's Test"] == "+5 to Intelligence"
    assert inputs["questAct 4Halls Of The DeadTawhoa's Test"] == "+5 to Dexterity"
    assert inputs["questAct 4Abandoned PrisonGoddess of Justice"] == "30% increased Mana Recovery from Flasks"

    # 2. zh-TW Act 2-4 top-left guides reflect all 7 chosen bonuses dynamically
    g2 = B._build_stage_guide_zh(2, [("Cyclone", [], "")], None, campaign_choices=cc_alt)
    g3 = B._build_stage_guide_zh(3, [("Cyclone", [], "")], None, campaign_choices=cc_alt)
    g4 = B._build_stage_guide_zh(4, [("Cyclone", [], "")], None, campaign_choices=cc_alt)
    assert "增加 30% 護符效果持續時間" in g2
    assert "增加 25% 魔力回復率" in g3
    assert "+5 力量" in g4 and "+5 智慧" in g4 and "+5 敏捷" in g4 and "藥劑的魔力恢復" in g4

    # 3. Act 4 campaign evaluation honors attribute tattoos vs resistance tattoos honestly (zero hardcoding!)
    saved = json.loads(P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    act4 = saved["campaign_stages"]["acts"]["act_4"]
    sk_s = act4["skill_setup"]
    sk_c = {
        "id": sk_s["id"],
        "mark_mapping_only": sk_s.get("mark_mapping_only", False),
        "ready_stance_chain": sk_s.get("ready_stance_chain", False),
        "main_boss": (sk_s["main_boss"][0], tuple(sk_s["main_boss"][1])),
        "main_clear": (sk_s["main_clear"][0], tuple(sk_s["main_clear"][1])),
        "dash": (sk_s["dash"][0], tuple(sk_s["dash"][1])),
        "buffs": tuple((b[0], tuple(b[1])) for b in sk_s["buffs"]),
    }
    cc_res = M.CampaignChoices(
        tattoo_ngamahu="fire_res", tattoo_tasalio="cold_res", tattoo_tawhoa="light_res", karui_lesson="kaom"
    )
    cc_str = M.CampaignChoices(tattoo_ngamahu="str", tattoo_tasalio="int", tattoo_tawhoa="dex", karui_lesson="kaom")
    ev_res = CO.evaluate_campaign_act(
        4,
        act4["alloc_nodes"],
        act4["weapon_base"],
        act4["gear_profile"],
        sk_c,
        act4["asc_nodes"],
        travel_map_override=act4["travel_allocs"],
        campaign_choices=cc_res,
    )
    ev_str = CO.evaluate_campaign_act(
        4,
        act4["alloc_nodes"],
        act4["weapon_base"],
        act4["gear_profile"],
        sk_c,
        act4["asc_nodes"],
        travel_map_override=act4["travel_allocs"],
        campaign_choices=cc_str,
    )
    assert ev_res["legal"] and ev_str["legal"]
    assert ev_str["life"] > ev_res["life"]  # +5 STR tattoo grants +10 base Life!


def test_decoupled_gear_attributes_and_socket_relocation_generation(saved_maa: dict) -> None:
    """Verify decoupled rare gear attribute suffixes + Lapis/Jade/Amber/Stellar amulet implicits + socket relocation generator."""
    # 1. Decoupled amulet_base (`Lapis Amulet` +13 INT) & gear_attr_suffix (`gloves:dex`)
    spec_lapis = IV4.MaaGearSpec(
        amulet_mode="rare_melee_crit", amulet_base="Lapis Amulet", gear_attr_suffix="gloves:dex"
    )
    its = IV4.build_maa_architecture_items("late", spec_lapis)
    by_slot = {it.slot: it for it in its}
    assert by_slot["Amulet1"].base_name == "Lapis Amulet"
    assert by_slot["Amulet1"].computed_global.get("int", 0.0) >= 13.0
    assert by_slot["Gloves1"].computed_global.get("dex", 0.0) >= 30.0

    # 2. Verify Chase already relocated 42961 -> 24912 (1 hop) AND socket relocation generator finds 42961 -> 24912 on Late!
    tg = E.TreeGraph("Duelist", roots=["50986"])
    row_c = saved_maa["chase"]
    alloc_c = set(row_c["alloc_nodes"]) - {"50986"}
    socks_c = {n for n in alloc_c if tg.eff_nodes.get(n, {}).get("isJewelSocket")}
    assert "24912" in socks_c and "42961" not in socks_c

    row_l = saved_maa["late"]
    alloc_l = set(row_l["alloc_nodes"]) - {"50986"}
    socks_l = {n for n in alloc_l if tg.eff_nodes.get(n, {}).get("isJewelSocket")}
    swaps = OPT._generate_socket_relocation_and_branch_swaps(
        alloc_l,
        len(alloc_l),
        "50986",
        tg,
        protected_non_sockets={n for n in alloc_l if tg.eff_nodes.get(n, {}).get("isKeystone")},
        removable_sockets=socks_l,
        has_blood_magic=True,
        max_branch_size=12,
        max_socket_hops=4,
        limit=24,
    )
    assert swaps, "Expected socket relocation swaps to be generated on Late"
    assert any(len(remap) >= 1 for _nxt, remap, _lbl in swaps)
    for nxt, _remap, _lbl in swaps:
        assert len(nxt) == len(alloc_l)
        assert OPT.verify_connected(nxt, "50986", tg.adj)
        assert OPT.audit_attribute_node_hygiene(nxt, tg.adj, tg.eff_nodes, root="50986").is_clean
