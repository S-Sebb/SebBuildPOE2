"""Regression tests for core audit fixes (PR #41 audit report)."""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

import pytest

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import mechanics as m
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import special_variants as sv
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.core import validators as v
from sebbuild_poe2.invoker import items as inv_items
from sebbuild_poe2.invoker import items_base as ib
from sebbuild_poe2.invoker import sim_base as inv_sb
from sebbuild_poe2.maa_sword import sim_base as maa_sb

REPO_ROOT = Path(__file__).resolve().parents[1]


def _nonzero_maa(nid: str) -> dict[str, float]:
    st, _ = maa_sb.parse_passive_stats([nid], maa_sb.RAW_NODES)
    return {k: val for k, val in st.items() if abs(val) > 1e-12}


def test_maa_crashing_wave_and_conditional_notables_isolated():
    # CRITICAL-3: Crashing Wave (34168) must never leak into unconditional inc_generic_dmg
    cw = _nonzero_maa("34168")
    assert cw == {"inc_dmg_crit_8s": 35.0}
    assert "inc_generic_dmg" not in cw

    # HIGH-3: Newly parsed MAA conditional/stat notables stay strictly separated from unconditional buckets
    assert _nonzero_maa("30695") == {"inc_hit_vs_ailment": 33.0}  # Vile Wounds
    assert _nonzero_maa("51213") == {"inc_hit_vs_ailment": 30.0, "ailment_dur_inc": 15.0}  # Wasting
    assert _nonzero_maa("56453") == {"inc_atk_full_life": 40.0, "inc_atk_low_life": 60.0}  # Killer Instinct
    assert _nonzero_maa("29306") == {"mom_pct": 8.0, "as_not_low_mana": 15.0}  # Chakra of Thought
    assert _nonzero_maa("31172") == {
        "falcon_technique": 1.0,
        "falcon_as_rate": 1.0,
        "falcon_as_step": 20.0,
        "falcon_as_cap": 12.0,
    }  # Falcon Technique
    assert _nonzero_maa("4544") == {"int": 10.0, "attack_cost_eff_used_mflask_8s": 25.0}  # Distilled Power
    assert _nonzero_maa("48974") == {"flask_mana_rec_inc": 40.0, "mreg_used_mflask_8s": 10.0}  # Altered Brain Chemistry

    # Hit-recently evasion nodes map to ev_hit_recently (never static inc_evasion)
    assert _nonzero_maa("56493") == {"inc_as": 6.0, "ev_hit_recently": 30.0}  # Agile Succession
    assert _nonzero_maa("4716") == {"ev_hit_recently": 60.0, "ms_penalty_red": 5.0}  # Afterimage
    assert _nonzero_maa("47895") == {"ev_hit_recently": 20.0}  # Evasion Rating on Hit Recently


def test_tree_parser_conditionals_do_not_leak_unconditionally():
    nodes = tp.load_tree_data()["nodes"]

    for nid, expected_ev in (("56493", 30.0), ("4716", 60.0), ("47895", 20.0)):
        pn = tp.parse_single_node(nid, nodes[nid], tp.INVOKER_DAGGER_PROFILE)
        assert "evasion_pct" not in pn.defence
        assert pn.conditionals["evasion_if_hit_enemy_recently"] == expected_ev
        # Compatibility: invoker/sim_base still maps to ev_hit_recently without leaking evasion_pct
        inv = inv_sb.NODE_STATS[nid]
        assert "evasion_pct" not in inv
        assert inv["ev_hit_recently"] == expected_ev

    # Waters of Life (51509)
    pn = tp.parse_single_node("51509", nodes["51509"], tp.INVOKER_DAGGER_PROFILE)
    assert "flask_mana_rec_inc" not in pn.sustain
    assert pn.conditionals["life_recover_pct_on_mana_flask"] == 3.0

    # Forager (5780)
    pn = tp.parse_single_node("5780", nodes["5780"], tp.INVOKER_DAGGER_PROFILE)
    assert "acc_pct" not in pn.offence
    assert pn.conditionals["acc_pct_if_life_flask_recent"] == 50.0

    # Flip the Script (4985)
    pn = tp.parse_single_node("4985", nodes["4985"], tp.INVOKER_DAGGER_PROFILE)
    assert "inc_life_recovery_rate" not in pn.sustain
    assert pn.conditionals["life_recover_pct_on_heavy_stun"] == 50.0

    # Tukohama's Brew (53131)
    pn = tp.parse_single_node("53131", nodes["53131"], tp.INVOKER_DAGGER_PROFILE)
    assert "mana_cost_converted_to_life" not in pn.sustain
    assert pn.conditionals["mana_cost_converted_to_life_if_life_flask_recent"] == 50.0

    # Heartstopper (34497) — both less and more DoT lines are conditional (never generic damage_taken)
    pn = tp.parse_single_node("34497", nodes["34497"], tp.INVOKER_DAGGER_PROFILE)
    assert "damage_taken_red_pct" not in pn.defence
    assert pn.conditionals["dot_taken_red_pct_recent"] == 50.0
    assert "increased_damage_taken" not in pn.downsides
    assert pn.downsides["dot_taken_inc_pct_conditional"] == 50.0

    # Stand Ground (6304)
    pn = tp.parse_single_node("6304", nodes["6304"], tp.INVOKER_DAGGER_PROFILE)
    assert "life_regen_pct" not in pn.sustain
    assert pn.conditionals["life_regen_pct_while_ailment"] == 1.0
    assert pn.conditionals["life_regen_pct_while_stationary"] == 1.0

    # Stationary / moving Life Regeneration Rate (16615, 31159, 35849, 62732)
    for nid, expected_v in (("16615", 30.0), ("31159", 15.0), ("35849", 40.0)):
        pn_lr = tp.parse_single_node(nid, nodes[nid], tp.INVOKER_DAGGER_PROFILE)
        assert "inc_life_regen_rate" not in pn_lr.sustain
        assert pn_lr.conditionals["inc_life_regen_rate_while_stationary"] == expected_v
    pn_lm = tp.parse_single_node("62732", nodes["62732"], tp.INVOKER_DAGGER_PROFILE)
    assert "inc_life_regen_rate" not in pn_lm.sustain
    assert pn_lm.conditionals["inc_life_regen_rate_while_moving"] == 20.0

    # Reinvigoration (35809)
    pn = tp.parse_single_node("35809", nodes["35809"], tp.INVOKER_DAGGER_PROFILE)
    assert "life_regen_pct" not in pn.sustain
    assert pn.conditionals["life_regen_pct_if_life_flask_recent"] == 1.0

    # Vial of Blood (6475)
    pn = tp.parse_single_node("6475", nodes["6475"], tp.INVOKER_DAGGER_PROFILE)
    assert "inc_life_leeched" not in pn.sustain
    assert pn.conditionals["inc_life_leeched_if_life_flask_recent"] == 30.0

    # Investing Energies (35369) & Ether Flow (16256) — isolated in tree_parser, 50% credit preserved in invoker/sim_base
    pn_ie = tp.parse_single_node("35369", nodes["35369"], tp.INVOKER_DAGGER_PROFILE)
    assert "mana_regen_pct" not in pn_ie.sustain
    assert pn_ie.conditionals["mana_regen_pct_while_stationary"] == 35.0
    assert inv_sb.NODE_STATS["35369"]["mana_regen_pct"] == pytest.approx(17.5)

    pn_ef = tp.parse_single_node("16256", nodes["16256"], tp.INVOKER_DAGGER_PROFILE)
    assert "mana_regen_pct" not in pn_ef.sustain
    assert pn_ef.conditionals["mana_regen_pct_while_moving"] == 50.0
    assert "reduced_mana_regeneration_rate" not in pn_ef.downsides
    assert pn_ef.downsides["reduced_mana_regeneration_rate_while_stationary"] == 25.0
    assert inv_sb.NODE_STATS["16256"]["mana_regen_pct"] == pytest.approx(12.5)

    # Mana Regeneration (1459/17282/47252) & Refocus (26447) preserve 50% stationary credit in invoker/sim_base
    for nid in ("1459", "17282", "47252"):
        assert inv_sb.NODE_STATS[nid]["mana_regen_pct"] == pytest.approx(8.0)
    assert inv_sb.NODE_STATS["26447"]["mana_regen_pct"] == pytest.approx(30.0)

    # Altered Brain Chemistry (48974) routes 10% 8s mana recovery rate to mreg_used_mflask_8s
    pn_abc = tp.parse_single_node("48974", nodes["48974"], tp.INVOKER_DAGGER_PROFILE)
    assert pn_abc.sustain["flask_mana_rec_inc"] == 40.0
    assert pn_abc.sustain["mreg_used_mflask_8s"] == 10.0
    assert inv_sb.NODE_STATS["48974"] == {"flask_mana_rec_inc": 40.0, "mreg_used_mflask_8s": 10.0}

    # Shredding Force (5284) with 1.0.0c "up to 50%" wording parses without crashing
    sf_100c = {
        "name": "Shredding Force",
        "isNotable": True,
        "stats": [
            "10% increased [CriticalDamageBonus|Critical Damage Bonus] for each Enemy you've [Pinned] in the past 8 seconds, up to 50%"
        ],
    }
    tp.parse_single_node("5284", sf_100c, tp.INVOKER_DAGGER_PROFILE)
    pin_prof = dataclasses.replace(tp.INVOKER_DAGGER_PROFILE, name="pin_test", uses_pin=True)
    pn_sf = tp.parse_single_node("5284", sf_100c, pin_prof)
    assert pn_sf.offence.get("crit_multi", 0.0) >= 10.0

    # Empty placeholder nodes (1.0.0c tree) classify cleanly as "empty"
    for empty_node in ({"name": "", "stats": []}, {"name": "   ", "stats": ["  "]}, {}):
        assert tp.classify_node_kind(empty_node) == "empty"
        pn_e = tp.parse_single_node("999999", empty_node, tp.INVOKER_DAGGER_PROFILE)
        assert pn_e.kind == "empty" and not pn_e.has_relevant_stats


def test_score_weights_presets_and_lavianga_sustain_weights():
    assert ta.DEFAULT_SCORE_WEIGHTS == ta.ScoreWeights()
    assert ta.CAMPAIGN_SCORE_WEIGHTS.defence_weight < ta.DEFAULT_SCORE_WEIGHTS.defence_weight
    assert ta.CAMPAIGN_SCORE_WEIGHTS.clear_weight == pytest.approx(0.85)
    assert ta.ENDGAME_ABOVE_FLOOR_WEIGHTS.defence_weight == pytest.approx(0.05)
    assert ta.ENDGAME_BELOW_FLOOR_WEIGHTS.defence_weight == pytest.approx(1.2)

    nodes = tp.load_tree_data()["nodes"]
    dp = tp.parse_single_node("4544", nodes["4544"], tp.INVOKER_DAGGER_PROFILE)
    abc = tp.parse_single_node("48974", nodes["48974"], tp.INVOKER_DAGGER_PROFILE)

    dp_off = ta.score_node_boss_clear(dp, tp.INVOKER_DAGGER_PROFILE)
    dp_on = ta.score_node_boss_clear(dp, tp.INVOKER_DAGGER_PROFILE, lavianga_active=True)
    dp_w = ta.score_node_boss_clear(dp, tp.INVOKER_DAGGER_PROFILE, ta.ScoreWeights(lavianga_active=True))
    assert dp_off.sustain_score > 0.0
    assert dp_on.sustain_score > dp_off.sustain_score
    assert dp_w == dp_on

    abc_off = ta.score_node_boss_clear(abc, tp.INVOKER_DAGGER_PROFILE)
    abc_on = ta.score_node_boss_clear(abc, tp.INVOKER_DAGGER_PROFILE, lavianga_active=True)
    assert abc_on.sustain_score > abc_off.sustain_score


def test_respec_counts_asc_and_ws_without_double_counting():
    # Node "2" is BOTH travel-flipped AND transferred shared -> WS1 (must count ONCE, not twice!)
    rep = m.measure_stage_respec(
        prev_nodes=["1", "2", "3", "4"],
        next_nodes=["2", "3", "4", "5"],  # "1" removed
        prev_travel={"2": "str", "3": "dex"},
        next_travel={"2": "int", "3": "dex"},  # "2" flipped
        prev_asc_nodes=["100", "101"],
        next_asc_nodes=["101", "102"],  # "100" asc removed
        prev_ws1_nodes=[],
        next_ws1_nodes=["2", "4"],  # "2" and "4" transferred shared -> WS1
    )
    assert rep.removed_nodes == frozenset({"1"})
    assert rep.travel_flips == frozenset({"2"})
    assert rep.asc_removed_nodes == frozenset({"100"})
    assert rep.ws_transfer_nodes == frozenset({"2", "4"})
    assert rep.combined_changed_nodes == frozenset({"1", "2", "4", "100"})
    assert rep.combined_changed_nodes_count == 4
    assert rep.respec_points == 4

    # validate_stage_progression propagates asc_nodes / ws1_nodes / ws2_nodes
    snaps = [
        v.StageTreeSnapshot(
            stage="Act 6",
            allocated_nodes=frozenset({"1", "2", "3"}),
            asc_nodes=frozenset({f"a{i}" for i in range(8)}),
            ws1_nodes=frozenset(),
        ),
        v.StageTreeSnapshot(
            stage="Early",
            allocated_nodes=frozenset({"2", "3", "4"}),  # 1 regular removed
            asc_nodes=frozenset({"a0", "a1"}),  # 6 asc removed -> 7
            ws1_nodes=frozenset({"2", "3"}),  # 2 WS transfers -> 9 (<= 10)
        ),
    ]
    assert v.validate_stage_progression(snaps) == []

    # Exceeding 10 via asc_nodes triggers StageRespecError
    snaps_over = [
        snaps[0],
        dataclasses.replace(snaps[1], asc_nodes=frozenset()),  # 1 + 8 + 2 = 11 > 10
    ]
    errs = v.validate_stage_progression(snaps_over)
    assert any("exceeds limit 10" in e and "ascendancy removed" in e for e in errs)

    # plan_stage_travel_attributes reserves asc_removed + ws_transfers when computing max_flips
    res = prog.plan_stage_travel_attributes(
        stage_nodes={"Act 6": ["1", "2", "3", "4"], "Early": ["1", "2", "3", "4"]},
        stage_reqs={"Act 6": (20, 0, 0), "Early": (0, 0, 20)},  # wants 4 flips str -> int
        travel_node_ids=["1", "2", "3", "4"],
        default_attr="str",
        stage_asc_nodes={"Act 6": [f"a{i}" for i in range(8)], "Early": []},  # 8 asc removed -> only 2 flips left
    )
    rep_ae = res.respec_reports["Act 6 → Early"]
    assert rep_ae.travel_flip_count <= 2
    assert rep_ae.respec_points <= 10

    # One-sided None WS data does NOT fabricate WS transfers
    rep_one_sided = m.measure_stage_respec(
        prev_nodes=["1", "2"],
        next_nodes=["1", "2"],
        prev_ws1_nodes=None,
        next_ws1_nodes=["1"],
    )
    assert rep_one_sided.ws_transfer_nodes == frozenset()
    assert rep_one_sided.ws_swap_nodes == frozenset()
    assert rep_one_sided.respec_points == 0

    # Direct WS1 <-> WS2 swap is tracked in ws_swap_nodes (separate from shared <-> WS ws_transfer_nodes)
    rep_swap = m.measure_stage_respec(
        prev_nodes=["1", "2"],
        next_nodes=["1", "2"],
        prev_ws1_nodes=["1"],
        prev_ws2_nodes=[],
        next_ws1_nodes=[],
        next_ws2_nodes=["1"],
    )
    assert rep_swap.ws_swap_nodes == frozenset({"1"})
    assert rep_swap.ws_transfer_nodes == frozenset()
    assert rep_swap.respec_points == 1

    # One-shot iterators are materialized once and cannot bypass validation
    res_iter = prog.plan_stage_travel_attributes(
        stage_nodes={"Act 6": ["1", "2", "3"], "Early": ["1", "2", "3"]},
        stage_reqs={"Act 6": (0, 0, 0), "Early": (0, 0, 0)},
        travel_node_ids=["1", "2", "3"],
        stage_asc_nodes={"Act 6": iter(f"a{i}" for i in range(11)), "Early": iter(())},
    )
    assert res_iter.respec_reports["Act 6 → Early"].asc_removed_count == 11
    assert any("exceeds limit 10" in e for e in res_iter.errors)

    # Free flip at max_flips == 0: already-reserved (WS-transferred) travel node flips with 0 extra cost
    res_free = prog.plan_stage_travel_attributes(
        stage_nodes={"Act 6": ["1", "2"], "Early": ["1", "2"]},
        stage_reqs={"Act 6": (10, 0, 0), "Early": (5, 0, 5)},  # wants 1 flip str -> int
        travel_node_ids=["1", "2"],
        default_attr="str",
        stage_asc_nodes={"Act 6": [f"a{i}" for i in range(9)], "Early": []},  # 9 asc removed
        stage_ws1_nodes={"Act 6": [], "Early": ["2"]},  # 1 WS transfer -> 10 reserved (max_flips == 0)
    )
    assert res_free.travel_by_stage["Early"]["2"] == "int"
    assert res_free.respec_reports["Act 6 → Early"].respec_points == 10
    assert res_free.errors == []

    # Separately supplied WS1-only / WS2-only nodes count toward removals, additions, and travel flips
    rep_ws_union = m.measure_stage_respec(
        prev_nodes=[f"r{i}" for i in range(10)],
        next_nodes=[],
        prev_travel={"w1_keep": "str"},
        next_travel={"w1_keep": "int"},
        prev_ws1_nodes=["w1_drop", "w1_keep"],
        next_ws1_nodes=["w1_keep", "w1_add"],
    )
    assert rep_ws_union.removed_count == 11  # 10 regular + 1 WS1-only
    assert "w1_drop" in rep_ws_union.removed_nodes
    assert rep_ws_union.added_nodes == frozenset({"w1_add"})
    assert rep_ws_union.travel_flips == frozenset({"w1_keep"})
    assert rep_ws_union.combined_changed_nodes_count == 12


def test_special_variants_fidelio_and_sorrowshroud_native_explicits():
    fidelio = inv_items.make_fidelio()
    st_f = sv.inspect_item_special_state(fidelio)
    assert not st_f.is_corrupted
    assert st_f.corrupted_enchants == ()

    sorrow = inv_items.make_sorrowshroud("late")
    st_s = sv.inspect_item_special_state(sorrow)
    assert not st_s.is_corrupted
    assert st_s.corrupted_enchants == ()

    # A genuine out-of-native-range corrupted enchant (15-25% EV/ES) is still detected
    fidelio_ench = dataclasses.replace(
        fidelio,
        unique_lines=[*fidelio.unique_lines, "20% increased Evasion and Energy Shield", "Corrupted"],
    )
    st_fe = sv.inspect_item_special_state(fidelio_ench)
    assert st_fe.is_corrupted
    assert st_fe.corrupted_enchants == ("20% increased Evasion and Energy Shield",)

    # Sanctified tag does NOT bypass native range checks (Sanctification is Rare-only)
    fidelio_sanc = dataclasses.replace(
        fidelio,
        unique_lines=[*fidelio.unique_lines, "20% increased Evasion and Energy Shield", "Sanctified"],
    )
    st_fs = sv.inspect_item_special_state(fidelio_sanc)
    assert st_fs.corrupted_enchants == ("20% increased Evasion and Energy Shield",)


def test_unique_roll_ranges_populated():
    for name in (
        "Lavianga's Spirits",
        "Sorrowshroud",
        "Fidelio",
        "Berek's Respite",
        "Berek's Pass",
        "Polcirkeln",
        "Oro's Sacrifice",
    ):
        assert name in rp.UNIQUE_ROLL_RANGES
    assert rp.UNIQUE_ROLL_RANGES["Oro's Sacrifice"]["inc_attack_speed"] == (14.0, 22.0)
    assert rp.UNIQUE_ROLL_RANGES["Lavianga's Spirits"]["reduced_amount_recovered"] == (70.0, 80.0)
    assert ("Lavianga's Spirits", "reduced_amount_recovered") in rp.LOWER_IS_BETTER_ROLLS

    # Lavianga's Spirits is lower-is-better: 80% reduced (worst) passes Early, 70% reduced (best) fails Early
    assert rp.validate_named_unique("Lavianga's Spirits", {"reduced_amount_recovered": 80.0}, "early") == []
    assert rp.validate_named_unique("Lavianga's Spirits", {"reduced_amount_recovered": 75.0}, "early") == []
    assert rp.validate_named_unique("Lavianga's Spirits", {"reduced_amount_recovered": 70.0}, "early") != []


def test_ci_loadout_and_asymmetric_dw():
    for tier in ("early", "mid", "late", "chase"):
        for gprof in ib.VALID_GEAR_SUFFIX_PROFILES:
            for am in ("amber", "solar", "hinekora"):
                its = ib.build_dagger_loadout(tier, gear_suffix_profile=gprof, amulet_mode=am, is_ci=True)
                for it in its:
                    assert it.base_name != "Amethyst Ring"
                    for aff in it.affixes:
                        low = aff.text.lower()
                        assert "maximum life" not in low, f"{tier}/{gprof}/{am} {it.slot}: {aff.text}"
                        assert "chaos resistance" not in low, f"{tier}/{gprof}/{am} {it.slot}: {aff.text}"
                    for aug in it.augments:
                        assert "Body Rune" not in aug

    its_asym = ib.build_dagger_loadout("late", weapon_base="Hexed Blade", oh_weapon_base="Spectral Kris")
    agg = ib.aggregate_dagger_loadout(its_asym)
    assert agg["weapon_base"] == "Hexed Blade"
    assert agg["oh_weapon_base"] == "Spectral Kris"
    assert agg["mh_local"] != agg["oh_local"]

    # Unknown or non-dagger oh_weapon_base raises ValueError instead of falling back to Honed Dagger
    with pytest.raises(ValueError, match="Unknown dagger base"):
        ib.build_dagger_loadout("late", oh_weapon_base="Nonexistent Blade")
    with pytest.raises(ValueError, match="Unknown dagger base"):
        ib.build_dagger_loadout("late", oh_weapon_base="Assassin Garb")


def test_export_helpers_parses_under_python_311():
    src = (REPO_ROOT / "src" / "sebbuild_poe2" / "core" / "export_helpers.py").read_text(encoding="utf-8")
    ast.parse(src, filename="export_helpers.py", feature_version=(3, 11))


def test_tree_parser_interaction_audit_16_passive_leak_fixes():
    """Priority-1 verified regression tests for all 16 passive parsing leak fixes + duration consistency."""
    inv_map = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)
    maa_map = tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE)

    # 1. Ancestrally Boosted Attacks & Ground Surface AoE must NOT leak into unconditional inc_aoe
    for pmap in (inv_map, maa_map):
        ch = pmap["5410"]  # Channelled Heritage
        assert ch.name == "Channelled Heritage"
        assert "inc_aoe" not in ch.utility and "inc_aoe" not in ch.flat_stats
        assert ch.utility["boosted_aoe_inc"] == 30.0
        assert ch.unparsed_lines == ()

        for nid in ("18207", "30780", "53261"):  # Ancestral Boosted Area and Damage
            ab = pmap[nid]
            assert "inc_aoe" not in ab.utility and "inc_aoe" not in ab.flat_stats
            assert ab.utility["boosted_aoe_inc"] == 4.0
            assert ab.offence["inc_dmg_boosted"] == 8.0
            assert ab.unparsed_lines == ()

        coag = pmap["9290"]  # Coagulation
        assert coag.name == "Coagulation"
        assert "inc_aoe" not in coag.utility and "inc_aoe" not in coag.flat_stats
        assert coag.utility["ground_surface_aoe_more"] == 20.0
        assert coag.unparsed_lines == ()

    # 2. Growing Peril (13844): Chaos DoT per Capped Chaos Res must NOT leak into chaos_res or inc_chaos
    for pmap in (inv_map, maa_map):
        gp = pmap["13844"]
        assert gp.name == "Growing Peril"
        assert "chaos_res" not in gp.defence and "chaos_res" not in gp.flat_stats
        assert "inc_chaos" not in gp.offence
        assert gp.offence["chaos_dot_per_capped_chaos_res"] == 1.0
        assert gp.unparsed_lines == ()

    # 3. Crystalline Resistance (32151): 5R/5G/5B support-gated Max Ele Res must NOT leak into unconditional max res
    for pmap in (inv_map, maa_map):
        cr = pmap["32151"]
        assert cr.name == "Crystalline Resistance"
        for k in ("max_fire_res", "max_cold_res", "max_light_res"):
            assert k not in cr.defence and k not in cr.flat_stats
        assert cr.conditionals["max_fire_res_if_supports"] == 1.0
        assert cr.conditionals["max_cold_res_if_supports"] == 1.0
        assert cr.conditionals["max_light_res_if_supports"] == 1.0
        assert cr.unparsed_lines == ()

    # 4. Conditional Gain-as-Extra: Overheating Blow (42390) & Chakra of Elements (63400)
    for pmap in (inv_map, maa_map):
        ob = pmap["42390"]
        assert ob.name == "Overheating Blow"
        assert "extra_phys_fire" not in ob.offence and "extra_phys_fire" not in ob.flat_stats
        assert ob.offence["extra_phys_fire_vs_heavy_stun"] == 25.0
        assert ob.unparsed_lines == ()

    ce_inv = inv_map["63400"]
    assert ce_inv.name == "Chakra of Elements"
    assert "extra_phys_light" not in ce_inv.offence and "extra_phys_cold" not in ce_inv.offence
    assert ce_inv.offence["extra_phys_light_vs_chilled"] == 8.0
    assert ce_inv.offence["extra_phys_cold_vs_shocked"] == 8.0
    assert ce_inv.unparsed_lines == ()
    assert "extra_phys_light" not in maa_map["63400"].offence
    assert "extra_phys_cold" not in maa_map["63400"].offence

    # 5. The Noble Wolf (2745): against Marked Enemies must NOT leak into unconditional ailment_mag_inc
    for pmap in (inv_map, maa_map):
        nw = pmap["2745"]
        assert nw.name == "The Noble Wolf"
        assert "ailment_mag_inc" not in nw.offence and "ailment_mag_inc" not in nw.flat_stats
        assert nw.offence["ailment_mag_vs_marked"] == 25.0
        assert nw.sustain["spirit_res_eff"] == 5.0
        assert nw.attributes["dex"] == 10.0

    # 6. Blessing of the Moon (48925): Skill Effect Duration per Frozen enemy must NOT leak into ailment_dur_inc or skill_dur_inc
    bom_inv = inv_map["48925"]
    assert bom_inv.name == "Blessing of the Moon"
    assert "ailment_dur_inc" not in bom_inv.offence and "ailment_dur_inc" not in bom_inv.flat_stats
    assert "skill_dur_inc" not in bom_inv.utility
    assert bom_inv.utility["skill_dur_per_frozen_recent"] == 8.0
    assert bom_inv.unparsed_lines == ()
    assert "ailment_dur_inc" not in maa_map["48925"].offence

    # 7. Shadow Dancing (13457): Stunned Recently ES recharge start must NOT leak into unconditional faster_es_recharge_start
    for pmap in (inv_map, maa_map):
        sd = pmap["13457"]
        assert sd.name == "Shadow Dancing"
        assert "faster_es_recharge_start" not in sd.sustain and "faster_es_recharge_start" not in sd.flat_stats
        assert sd.conditionals["faster_es_recharge_if_stunned_recently"] == 40.0
        assert sd.conditionals["evasion_if_hit_recently"] == 40.0

    # 8. Fuel the Fight (14383): Leech Mana 10% faster must NOT sum into inc_mana_leeched (30.0, not 40.0)
    ftf = inv_map["14383"]
    assert ftf.name == "Fuel the Fight"
    assert ftf.sustain["inc_mana_leeched"] == 30.0
    assert ftf.sustain["mana_leech_speed_pct"] == 10.0
    assert inv_sb.NODE_STATS["14383"]["inc_mana_leeched"] == 30.0

    # 9. Conditional life_regen_pct leaks: In the Thick of It (35028), Desperate Times (56616), Heart Tissue (35966)
    for pmap in (inv_map, maa_map):
        iti = pmap["35028"]
        assert iti.name == "In the Thick of It"
        assert "life_regen_pct" not in iti.sustain and "life_regen_pct" not in iti.flat_stats
        assert iti.sustain["life_regen_pct_while_surrounded"] == 2.5

        dt = pmap["56616"]
        assert dt.name == "Desperate Times"
        assert "life_regen_pct" not in dt.sustain and "life_regen_pct" not in dt.flat_stats
        assert dt.sustain["life_regen_pct_while_low_life"] == 1.5

        ht = pmap["35966"]
        assert ht.name == "Heart Tissue"
        assert "life_regen_pct" not in ht.sustain and "life_regen_pct" not in ht.flat_stats
        assert ht.sustain["life_regen_pct_if_hit_recently"] == 0.5
        assert ht.sustain["life_recoup_pct"] == 10.0

    # 10. Frantic Fighter (59208): reduced Accuracy while Surrounded must NOT leak into unconditional acc_pct or reduced_accuracy_rating
    for pmap in (inv_map, maa_map):
        ff = pmap["59208"]
        assert ff.name == "Frantic Fighter"
        assert "acc_pct" not in ff.offence and "acc_pct" not in ff.flat_stats
        assert "reduced_accuracy_rating" not in ff.downsides
        assert ff.downsides["reduced_accuracy_rating_while_surrounded"] == 30.0
        assert ff.offence["inc_atk_while_surrounded"] == 100.0
    assert "inc_acc" not in _nonzero_maa("59208")

    # 11. Karui Artefacts (49874): life-cost added Phys must NOT leak into unconditional inc_phys (keep life_flat: 200.0)
    for pmap in (inv_map, maa_map):
        ka = pmap["49874"]
        assert ka.name == "Karui Artefacts"
        assert "inc_phys" not in ka.offence and "inc_phys" not in ka.flat_stats
        assert ka.offence["added_phys_pct_of_life_cost"] == 15.0
        assert ka.defence["life_flat"] == 200.0
    assert _nonzero_maa("49874") == {"flat_life": 200.0}

    # 12. Generic Skill Effect Duration consistency (Forthcoming 55568, Reduced Duration 14127/44690, Multitasking 8810)
    for pmap in (inv_map, maa_map):
        assert pmap["55568"].downsides["reduced_skill_effect_duration"] == 16.0
        assert pmap["55568"].utility["cdr_inc"] == 10.0
        assert "skill_dur_inc" not in pmap["55568"].utility
        for nid in ("14127", "44690"):
            assert pmap[nid].downsides["reduced_skill_effect_duration"] == 8.0
            assert "skill_dur_inc" not in pmap[nid].utility
        assert pmap["8810"].utility["skill_dur_inc"] == 15.0
        assert pmap["8810"].utility["cdr_inc"] == 12.0
        assert "reduced_skill_effect_duration" not in pmap["8810"].downsides
        # Thrown-weapon "gain added ... equal to" passives preserve element-specific keys without leaking inc_ele
        for nid, expected_key, forbidden_key in (
            ("15234", "added_fire_equal_to_ratio", "inc_fire"),
            ("38214", "added_cold_equal_to_ratio", "inc_cold"),
            ("62321", "added_light_equal_to_ratio", "inc_light"),
        ):
            assert pmap[nid].offence.get(expected_key) == 30.0, f"Node {nid} missing {expected_key}: {pmap[nid]}"
            assert forbidden_key not in pmap[nid].offence, f"Node {nid} leaked {forbidden_key}: {pmap[nid]}"

    # Whole-tree audit remains 100% clean (zero unexplained zero-value nodes, zero unparsed lines)
    for prof in (tp.INVOKER_DAGGER_PROFILE, tp.MAA_2H_SWORD_PROFILE):
        rep = ta.audit_tree_zero_value(prof)
        assert rep.passed, (
            f"Whole-tree audit failed for {prof.name}: zeros={rep.unexplained_zero_nodes}, unparsed={rep.unparsed_line_nodes}"
        )


def test_gem_meta_interaction_audit_fixes():
    """Priority-1 verified regression tests for all 4 gem_meta.py fixes."""
    all_meta = gm.load_all_gem_meta()

    # 1. Blasphemy attrs unpacking: AttributeTriple, Mapping[int, AttributeTriple], and tuple all work without TypeError/ValueError
    blasphemy_bar = [
        gm.SkillBarEntry("Blasphemy", ("Despair",), level=14, support_level_overrides={"Despair": 14}),
    ]
    assert (
        gm.validate_skill_bar_legality(
            blasphemy_bar,
            char_lv=70,
            attrs=v.AttributeTriple(20, 20, 150),
            total_spirit=100,
        )
        == []
    )
    assert (
        gm.validate_skill_bar_legality(
            blasphemy_bar,
            char_lv=70,
            attrs={1: v.AttributeTriple(20, 20, 150), 2: v.AttributeTriple(20, 20, 150)},
            total_spirit=100,
        )
        == []
    )
    assert (
        gm.validate_skill_bar_legality(
            blasphemy_bar,
            char_lv=70,
            attrs=(20, 20, 150),
            total_spirit=100,
        )
        == []
    )
    # Insufficient Int on AttributeTriple or WS2 Mapping reports unmet Despair active gem requirement cleanly
    low_triple_errs = gm.validate_skill_bar_legality(
        blasphemy_bar,
        char_lv=70,
        attrs=v.AttributeTriple(20, 20, 10),
        total_spirit=100,
    )
    assert any("Despair" in e and "unmet requirement" in e for e in low_triple_errs)

    low_ws2_errs = gm.validate_skill_bar_legality(
        blasphemy_bar,
        char_lv=70,
        attrs={1: v.AttributeTriple(20, 20, 150), 2: v.AttributeTriple(20, 20, 10)},
        total_spirit=100,
    )
    assert any("Weapon Set 2" in e and "Despair" in e for e in low_ws2_errs)
    assert not any("Weapon Set 1" in e for e in low_ws2_errs)

    # 2. Reaper's Invocation supplemental ID uses singular `Metadata/Items/Gem/SkillGemReapersInvocation`
    reaper_sup = next(g for g in gm._GGPK_SUPPLEMENTAL_GEMS if g.name == "Reaper's Invocation")
    assert reaper_sup.metadata_id == "Metadata/Items/Gem/SkillGemReapersInvocation"
    assert reaper_sup.all_metadata_ids == ("Metadata/Items/Gem/SkillGemReapersInvocation",)
    assert all_meta["Reaper's Invocation"].metadata_id == "Metadata/Items/Gem/SkillGemReapersInvocation"

    # 3. Inner Rage GGPK metadata fallback fills missing fields from truncated Inner_Rage.txt
    inner_rage = all_meta["Inner Rage"]
    assert inner_rage.is_support
    assert inner_rage.support_req_str == 5
    assert inner_rage.support_req_dex == 0
    assert inner_rage.support_req_int == 0
    assert inner_rage.cost_multiplier_pct == 110
    assert inner_rage.tier == 5
    assert gm.calc_global_support_reqs([gm.SkillBarEntry("Whirling Blades", ("Inner Rage",))]) == (5, 0, 0)

    # 4. BLASPHEMY_SOCKETABLE_CURSES includes only droppable socketable Curse gems (not granted Dominate/Repulsion)
    assert "Dominate" not in gm.BLASPHEMY_SOCKETABLE_CURSES
    assert "Repulsion" not in gm.BLASPHEMY_SOCKETABLE_CURSES
    assert gm.BLASPHEMY_SOCKETABLE_CURSES == frozenset(
        {
            "Despair",
            "Elemental Weakness",
            "Enfeeble",
            "Inevitable Agony",
            "Temporal Chains",
            "Vulnerability",
        }
    )
    present_curses = sorted(gm.BLASPHEMY_SOCKETABLE_CURSES & set(all_meta))
    assert {"Despair", "Elemental Weakness", "Vulnerability"}.issubset(present_curses)
    for curse_name in present_curses:
        errs = gm.validate_skill_bar_legality(
            [gm.SkillBarEntry("Blasphemy", (curse_name,), level=14, support_level_overrides={curse_name: 14})],
            char_lv=90,
            attrs=v.AttributeTriple(200, 200, 200),
            total_spirit=100,
        )
        assert errs == [], f"Socketable Blasphemy curse {curse_name!r} failed validation: {errs}"
