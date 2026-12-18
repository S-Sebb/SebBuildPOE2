"""Regression tests for core audit fixes (PR #41 audit report)."""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

import pytest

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
    assert _nonzero_maa("4716") == {"ev_hit_recently": 60.0}  # Afterimage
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
