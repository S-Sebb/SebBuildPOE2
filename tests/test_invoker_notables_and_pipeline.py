"""Unit, pipeline, and Python==C++17 parity tests for PR B Invoker overhaul & notable audit fixes."""

from __future__ import annotations

import copy
import json

import pytest

from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.invoker import _combat_accel as accel
from sebbuild_poe2.invoker import builder as inv_builder
from sebbuild_poe2.invoker import items as v7it
from sebbuild_poe2.invoker import items_base as dit
from sebbuild_poe2.invoker import optimizer as opt
from sebbuild_poe2.invoker import passive_search as ps
from sebbuild_poe2.invoker import sim as v7sim
from sebbuild_poe2.invoker import sim_base as v10


def _saved_pack() -> dict:
    return json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]


# ---------------------------------------------------------------------------
# Part 1A: All 7 Selectable PoE2 1.0 Campaign Choices (ZERO Hardcoding!)
# ---------------------------------------------------------------------------


def test_all_7_campaign_choices_pob2_xml_and_guide_lines() -> None:
    cc = mech.CampaignChoices(
        clan_relic="sun",
        venom_draught="veil",
        karui_lesson="rakiata",
        tattoo_ngamahu="str",
        tattoo_tasalio="int",
        tattoo_tawhoa="dex",
        goddess_of_justice="life_flask",
    )
    inputs = dict(inv_builder.format_campaign_choices_pob2_inputs(cc))
    assert inputs["questAct 2Valley of the TitansMedallion"] == "30% increased Charm Effect Duration\n\t+1 Charm Slot"
    assert inputs["questAct 3Venom CryptsVenom Draught"] == "30% increased Elemental Ailment Threshold"
    assert "Gain Deflection Rating equal to 12% of Evasion Rating" in inputs["questAct 4Eye of HinekoraTribal Medicine"]
    assert inputs["questAct 4Halls Of The DeadNgamahu's Test"] == "+5 to Strength"
    assert inputs["questAct 4Halls Of The DeadTasalio's Test"] == "+5 to Intelligence"
    assert inputs["questAct 4Halls Of The DeadTawhoa's Test"] == "+5 to Dexterity"
    assert inputs["questAct 4Abandoned PrisonGoddess of Justice"] == "30% increased Life Recovery from Flasks"

    assert "Charm Effect Duration" in (inv_builder.format_campaign_quest_guide_line(2, cc) or "")
    assert "Elemental Ailment Threshold" in (inv_builder.format_campaign_quest_guide_line(3, cc) or "")
    a4 = inv_builder.format_campaign_quest_guide_line(4, cc) or ""
    assert "+5 Strength" in a4 and "+5 Intelligence" in a4 and "+5 Dexterity" in a4
    assert "Life Recovery from Flasks" in a4


def test_campaign_choices_stat_tattoos_and_venom_draught_in_sim() -> None:
    pack = _saved_pack()
    cc_res = mech.CampaignChoices(
        clan_relic="kabala",
        venom_draught="clarity",
        karui_lesson="kaom",
        tattoo_ngamahu="fire_res",
        tattoo_tasalio="cold_res",
        tattoo_tawhoa="light_res",
        goddess_of_justice="mana_flask",
    )
    cc_attr = mech.CampaignChoices(
        clan_relic="kabala",
        venom_draught="stone",
        karui_lesson="kaom",
        tattoo_ngamahu="str",
        tattoo_tasalio="int",
        tattoo_tawhoa="dex",
        goddess_of_justice="mana_flask",
    )
    rec_late_bal = {
        **pack["late"],
        "gear_suffix_profile": "balanced",
        "travel_map": None,
    }
    r_res = opt._eval_endgame_record_on_tmap(
        {**rec_late_bal, "campaign_choices": v7sim.campaign_choices_to_dict(cc_res)},
        "late",
        travel_map=None,
        detailed=True,
        skip_diagnostics=True,
    )
    r_attr = opt._eval_endgame_record_on_tmap(
        {**rec_late_bal, "campaign_choices": v7sim.campaign_choices_to_dict(cc_attr)},
        "late",
        travel_map=None,
        detailed=True,
        skip_diagnostics=True,
    )
    assert r_res is not None and r_attr is not None
    assert (r_attr["attrs"]["str"] + r_attr["attrs"]["dex"] + r_attr["attrs"]["int"]) >= (
        r_res["attrs"]["str"] + r_res["attrs"]["dex"] + r_res["attrs"]["int"] + 15
    )
    # Clarity Venom Draught (+25% Mana Regen) raises steady mana recovery over Stone.
    assert r_res["sustain"]["rec_norm"] > r_attr["sustain"]["rec_norm"]


# ---------------------------------------------------------------------------
# Part 1B: Decoupled Gear Attributes (Lapis/Stellar + Orthogonal +INT) & Non-Grace EE
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tier", ("early", "mid", "late", "chase"))
def test_lapis_stellar_amulets_and_decoupled_int_suffixes_legal(tier: str) -> None:
    from sebbuild_poe2.core import roll_policy as rp

    for am in ("lapis", "stellar"):
        its_base = v7it.build_v7_dagger_loadout(
            tier, amulet_mode=am, weapon_style="triple_ele", gear_suffix_profile="helm_ruin"
        )
        its_int = v7it.build_v7_dagger_loadout(
            tier, amulet_mode=am, weapon_style="triple_ele", gear_suffix_profile="helm_ruin+int_ring"
        )
        its_int2 = v7it.build_v7_dagger_loadout(
            tier, amulet_mode=am, weapon_style="triple_ele", gear_suffix_profile="helm_ruin+int_ring+int_gloves"
        )
        g_base = dit.aggregate_dagger_loadout(its_base)["global"]
        g_int = dit.aggregate_dagger_loadout(its_int)["global"]
        g_int2 = dit.aggregate_dagger_loadout(its_int2)["global"]

        am_it = next(it for it in its_int2 if it.slot == "Amulet1")
        assert am_it.base_name == ("Lapis Amulet" if am == "lapis" else "Stellar Amulet")
        if tier in rp.GENERIC_ONLY_RARE_TIERS:
            # Generic-only Early/Mid policy: amulet implicit supplies base INT, while explicit rare +INT,
            # Ele/Chaos Res suffixes, and Helm Crit mods are strictly disallowed.
            assert g_base["int"] == (14.0 if am == "lapis" else 6.0)
            assert g_int["int"] == g_base["int"]
            assert g_int2["int"] == g_base["int"]
            for it in its_int2:
                if it.rarity == "Rare" and not it.slot.startswith("Jewel"):
                    errs = rp.validate_rare_item_policy(
                        tier,
                        slot=it.slot,
                        item_name=it.name,
                        explicit_lines=[a.text for a in it.affixes],
                        affix_tiers=[a.affix_tier for a in it.affixes],
                    )
                    assert not errs, f"{tier} {am} {it.name} violated generic-only policy: {errs}"
        else:
            # Late/Chase: orthogonal +INT adds +27..+30 per suffix WITHOUT losing resistances or Helm Crit!
            assert g_int["int"] >= g_base["int"] + 27.0
            assert g_int2["int"] >= g_int["int"] + 27.0
            for res_k in ("fire_res", "cold_res", "light_res"):
                assert g_int2[res_k] >= 125.0, f"{tier} {am} dropped {res_k}={g_int2[res_k]}"
            assert g_int2["chaos_res"] >= 75.0
            helm = next(it for it in its_int2 if it.slot == "Helm1")
            assert any(a.mod_name in ("of Ruin", "of Calamity") for a in helm.affixes)


def test_non_grace_ee_with_rare_garb_spirit_and_solar_amulet_legal() -> None:
    for generic_tier in ("early", "mid"):
        with pytest.raises(ValueError, match="generic-only tier"):
            v7it.make_rare_garb_spirit(generic_tier)
    for tier in ("late", "chase"):
        it_sp = v7it.make_rare_garb_spirit(tier)
        assert it_sp.base_name == "Assassin Garb"
        assert float(it_sp.computed_global.get("spirit", 0.0)) >= 44.0

    pack = _saved_pack()
    asc_ee_ng = next(a for a in opt.ENUMERATED_ASCENDANCIES if a["key"] == "asc_ee_sunder_thunder_unbound")
    trial = copy.deepcopy(pack["chase"])
    opt.apply_ascendancy_to_record(
        trial,
        asc_ee_ng["key"],
        asc_ee_ng["asc_overrides"],
        asc_nodes=asc_ee_ng["asc_nodes"],
        ascendancy="invoker",
    )
    trial["body_mode_override"] = "rare_garb_spirit"
    trial["amulet_mode"] = "solar"
    trial["use_solar_amulet"] = True
    trial["gear_suffix_profile"] = "helm_ruin+int_ring+int_gloves"
    trial["ee_support_profile"] = "ee_focus_cc2_eff_5link"
    trial["extra_spirit_buff"] = "elemental_conflux"
    trial["use_wind_dancer"] = False
    trial["use_blink"] = False
    trial["use_blasphemy_curse"] = False
    trial["use_her_decl"] = False
    trial["use_cloak"] = False
    trial["use_mana_remnants"] = False
    trial["meta_trigger_mode"] = "none"
    trial["herald_mode"] = "ice"
    trial["clarity_tier"] = 1
    trial["precision_tier"] = 0
    res = opt._eval_endgame_record_on_tmap(trial, "chase", travel_map=None, detailed=True, skip_diagnostics=True)
    assert res is not None
    assert res["spirit"]["avail"] >= 220
    assert res["offense"]["ee_boss_dps"] > 0
    # Strictly rejected when combined with Lead me through Grace!
    trial_grace = copy.deepcopy(pack["late"])
    asc_grace = next(
        a for a in opt.get_monk_ascendancies(include_all_monk=False) if a["asc_overrides"].get("use_grace")
    )
    opt.apply_ascendancy_to_record(
        trial_grace,
        asc_grace["key"],
        asc_grace["asc_overrides"],
        asc_nodes=asc_grace["asc_nodes"],
        ascendancy="invoker",
    )
    trial_grace["herald_mode"] = "ice"
    trial_grace["body_mode_override"] = "rare_garb_spirit"
    assert (
        opt._eval_endgame_record_on_tmap(trial_grace, "late", travel_map=None, detailed=False, skip_diagnostics=True)
        is None
    )


# ---------------------------------------------------------------------------
# Part 1C: Jewel-Socket Relocation & Dead-Node Lavianga Gating
# ---------------------------------------------------------------------------


def test_jewel_socket_relocation_and_lavianga_dead_flask_gating() -> None:
    pack = _saved_pack()
    rec = copy.deepcopy(pack["chase"])
    base = {str(n) for n in rec["jewel_base_nodes"]}
    targets = {
        nid
        for nid, nd in v10.EFF_NODES.items()
        if nid not in base
        and nid in v10.VALID
        and nd.get("isNotable")
        and not nd.get("isMastery")
        and not nd.get("isKeystone")
        and not nd.get("ascendancyName")
    }
    cands = ps._generate_socket_relocation_candidates(rec, base, targets, max_socket_hops=5, max_per_socket=6)
    assert len(cands) > 0
    assert any((cand_set & v10.JEWEL_NODES) != (base & v10.JEWEL_NODES) for cand_set, _ in cands)
    for cand_set, cand_jws in cands:
        assert len(cand_set) == len(base)
        for jw in cand_jws:
            assert str(jw["socket_nid"]) in cand_set

    # 50912 Imbibed Power is dead under Lavianga's Spirits (use_lavianga=True), NOT under regular Mana Flask!
    rec_lav = {"jewel_base_nodes": ["50912"], "use_lavianga": True, "tier": "chase"}
    rec_reg = {"jewel_base_nodes": ["50912"], "use_lavianga": False, "tier": "early"}
    assert "50912" in ps.find_dead_passive_nodes(rec_lav)["dead_branches"]
    assert "50912" not in ps.find_dead_passive_nodes(rec_reg)["dead_branches"]


# ---------------------------------------------------------------------------
# Part 2: Audited Invoker Notable, Ascendancy & Keystone Fixes + C++ Parity
# ---------------------------------------------------------------------------


def test_parsed_notable_fixes_from_audit_batches() -> None:
    # 51707 Enhanced Reflexes -> dex_pct (not pct_dex; Priority-1 tree-1.0.0.json = 8%)
    assert v10.NODE_STATS["51707"].get("dex_pct", 0.0) == 8.0
    # 50062 Barrier of Venarius preserves es_pct=20.0
    assert v10.NODE_STATS["50062"].get("es_pct", 0.0) == 20.0
    # 36085 Infused Edge does NOT grant unconditional mana_on_kill_pct
    assert v10.NODE_STATS["36085"].get("mana_on_kill_pct", 0.0) == 0.0
    # 40803 Sigil of Ice & 46024 Sigil of Lightning route conditional hit damage
    assert v10.NODE_STATS["40803"].get("inc_hit_vs_chilled", 0.0) == 30.0
    assert v10.NODE_STATS["46024"].get("inc_hit_vs_shocked", 0.0) == 30.0
    # 44566 Lightning Rod -> lucky_light_hit_dmg_chance (Priority-1 PoE2 1.0 = 30%)
    assert v10.NODE_STATS["44566"].get("lucky_light_hit_dmg_chance", 0.0) == 30.0
    # 13065 small Invoker ascendancy node -> inc_triggered_spell_dmg=16.0
    assert v10.parse_node_stats(v10.RAW_NODES["13065"], "13065").get("inc_triggered_spell_dmg", 0.0) == 16.0
    # 13724 Silent Steps -> move_speed_stealth=8.0 (Priority-1 tree-1.0.0.json)
    assert v10.NODE_STATS["13724"].get("move_speed_stealth", 0.0) == 8.0
    # 10451 Teachings of the Brotherhood -> stealth_mana_regen + es_recharge_delay_flat_red_on_stealth
    assert v10.NODE_STATS["10451"].get("stealth_mana_regen", 0.0) == 40.0
    assert v10.NODE_STATS["10451"].get("es_recharge_delay_flat_red_on_stealth", 0.0) > 0.0
    # 27491 Heavy Buffer -> damage_bypasses_es_pct=5.0 (Priority-1 tree-1.0.0.json)
    assert v10.NODE_STATS["27491"].get("damage_bypasses_es_pct", 0.0) == 5.0
    # 43088 Agonising Calamity -> hob_inc_phys=40.0 (Priority-1 tree-1.0.0.json)
    assert v10.NODE_STATS["43088"].get("hob_inc_phys", 0.0) == 40.0
    # 53941 Shimmering keeps move_speed_while_has_es separate
    assert v10.NODE_STATS["53941"].get("move_speed_while_has_es", 0.0) == 3.0


def test_sim_notable_consumers_and_resolute_technique() -> None:
    pack = _saved_pack()
    base_chase = copy.deepcopy(pack["chase"])

    # 1. Resolute Technique (44017): 2x Accuracy (NOT hardcoded hit=1.0) & zero crit!
    r_rt = v7sim.eval_v7_build(
        [*base_chase["jewel_base_nodes"], "44017"],
        variant_key=base_chase["variant"],
        tier="chase",
        sup_key=base_chase["supports"],
        detailed=True,
        skip_diagnostics=True,
        disconnected_nodes=[],
        jewel_loadout=[],
        amulet_anoint=base_chase.get("amulet_anoint"),
        karui_lesson=base_chase.get("karui_lesson", "kaom"),
        asc_overrides=base_chase.get("asc_overrides"),
        amulet_mode=base_chase.get("amulet_mode", "amber"),
        gear_suffix_profile="helm_ruin+int_ring",
        weapon_style=base_chase.get("weapon_style", "triple_ele"),
        weapon_base=base_chase.get("weapon_base"),
        extra_spirit_buff="none",
        herald_mode="ice",
        sa_supports_override=base_chase.get("sa_supports_override"),
    )
    assert r_rt is not None
    assert r_rt["offense"]["crit_base_pct"] == 0.0
    assert r_rt["offense"]["crit_10cw_amb_pct"] == 0.0

    # 2. Blood Rush (39083) & Heavy Buffer (27491) strictly rejected under Chaos Inoculation (56349)!
    for bad_nid in ("39083", "27491"):
        r_ci_bad = v7sim.eval_v7_build(
            [*base_chase["jewel_base_nodes"], "56349", bad_nid],
            variant_key=base_chase["variant"],
            tier="chase",
            sup_key=base_chase["supports"],
            detailed=False,
            skip_diagnostics=True,
            disconnected_nodes=[],
            jewel_loadout=[],
            amulet_anoint=base_chase.get("amulet_anoint"),
            asc_overrides=base_chase.get("asc_overrides"),
            amulet_mode=base_chase.get("amulet_mode", "amber"),
            gear_suffix_profile="helm_ruin+int_ring",
            weapon_style=base_chase.get("weapon_style", "triple_ele"),
            weapon_base=base_chase.get("weapon_base"),
            extra_spirit_buff="none",
            herald_mode="ice",
            sa_supports_override=base_chase.get("sa_supports_override"),
        )
        assert r_ci_bad is None, f"CI + {bad_nid} must be rejected!"

    # 3. Regular Ultimate Mana Flask (use_lavianga=False) activates Altered Brain Chemistry (48974),
    # while Lavianga's Spirits (use_lavianga=True) strictly keeps its 8s used-flask recovery bonus at 0!
    early = copy.deepcopy(pack["early"])
    early_no_48974 = [n for n in early["jewel_base_nodes"] if str(n) != "48974"]
    r_e0 = opt._eval_endgame_record_on_tmap(
        {**early, "use_lavianga": False, "jewel_base_nodes": early_no_48974, "nodes": early_no_48974},
        "early",
        travel_map=None,
        detailed=True,
        skip_diagnostics=True,
    )
    r_e_abc = opt._eval_endgame_record_on_tmap(
        {
            **early,
            "use_lavianga": False,
            "jewel_base_nodes": [*early_no_48974, "48974"],
            "nodes": [*early_no_48974, "48974"],
        },
        "early",
        travel_map=None,
        detailed=True,
        skip_diagnostics=True,
    )
    assert r_e0 is not None and r_e_abc is not None
    assert r_e_abc["sustain"]["rec_norm"] > r_e0["sustain"]["rec_norm"]

    chase_no_48974 = [n for n in base_chase["jewel_base_nodes"] if str(n) != "48974"]
    r_c_abc = opt._eval_endgame_record_on_tmap(
        {
            **base_chase,
            "use_lavianga": True,
            "jewel_base_nodes": [*chase_no_48974, "48974"],
            "nodes": [*chase_no_48974, "48974", *base_chase.get("disconnected_nodes", ())],
        },
        "chase",
        travel_map=None,
        detailed=True,
        skip_diagnostics=False,
    )
    assert r_c_abc is not None
    assert r_c_abc["conditional_uptimes"]["altered_brain_used_flask_uptime"] == 0.0


def test_cpp17_python_bit_exact_parity_with_new_ailment_and_lucky_fields() -> None:
    """Verify bit-exact Python == C++17 parity when Blizzard/Thunder ground, conditional ailments & lucky hits are active."""
    assert accel._load_combat_accel() is not None, "C++17 _combat_accel must be compiled and available"
    pack = _saved_pack()
    rec = copy.deepcopy(pack["chase"])
    # Add Sigil of Ice (40803), Sigil of Lightning (46024), Lightning Rod (44566), Stormbreaker (43139)
    rec["jewel_base_nodes"] = sorted(
        set(rec.get("jewel_base_nodes") or ()) | {"40803", "46024", "44566", "43139"}, key=int
    )
    rec["nodes"] = sorted(set(rec["jewel_base_nodes"]) | set(rec.get("disconnected_nodes") or ()), key=int)
    r_cpp = opt._eval_endgame_record_on_tmap(rec, "chase", travel_map=None, detailed=True, skip_diagnostics=True)
    orig_run = accel.run_boss_loop_cpp
    try:
        accel.run_boss_loop_cpp = lambda *_a, **_kw: None  # type: ignore[assignment]
        r_py = opt._eval_endgame_record_on_tmap(rec, "chase", travel_map=None, detailed=True, skip_diagnostics=True)
    finally:
        accel.run_boss_loop_cpp = orig_run
    assert r_cpp is not None and r_py is not None
    assert r_cpp["offense"]["sustained_boss_dps"] == r_py["offense"]["sustained_boss_dps"]
    assert r_cpp["clearing"]["clear_dps"] == r_py["clearing"]["clear_dps"]
    assert abs(float(r_cpp["score"]) - float(r_py["score"])) == 0.0
