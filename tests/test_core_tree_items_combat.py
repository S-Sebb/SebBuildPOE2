"""Comprehensive tests for centralized PoE2 1.0 tree parser, whole-tree zero-value auditor, item model, and sustain/combat modules."""

from __future__ import annotations

import math

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_parser as tp

# ===========================================================================
# 1. Tree Parser & Whole-Tree Zero-Value Auditor (`tree_parser.py`, `tree_audit.py`)
# ===========================================================================


@pytest.mark.parametrize("profile", [tp.INVOKER_DAGGER_PROFILE, tp.MAA_2H_SWORD_PROFILE], ids=["invoker", "maa"])
def test_whole_tree_zero_value_audit_passes_for_both_profiles(profile: tp.BuildArchetypeProfile) -> None:
    """EVERY non-ascendancy small, travel, notable, and keystone node in tree-1.0.0.json must pass with 0 unexplained zeros."""
    report = ta.audit_tree_zero_value(profile)
    assert report.passed, (
        f"{profile.name} has {len(report.unexplained_zero_nodes)} unexplained zero-value nodes and "
        f"{len(report.unparsed_line_nodes)} unparsed-line nodes: "
        f"zero={[(r.node_id, r.name, r.stats) for r in report.unexplained_zero_nodes[:5]]}, "
        f"unparsed={[(r.node_id, r.name, r.unparsed_lines) for r in report.unparsed_line_nodes[:5]]}"
    )
    assert len(report.unexplained_zero_nodes) == 0
    assert len(report.unparsed_line_nodes) == 0
    # Verify ZERO catch-all placeholder keys exist on ANY parsed node in the entire tree
    forbidden_catchalls = {
        "sustain_stat",
        "defence_stat",
        "offence_stat",
        "utility_stat",
        "other_downside",
        "attr_stat",
        "boss_conditional_bonus",
        "on_kill_bonus",
    }
    parsed = tp.parse_tree_nodes(profile)
    for pn in parsed.values():
        if pn.kind in ("small", "travel", "notable", "keystone"):
            assert len(pn.unparsed_lines) == 0, f"{pn.node_id} ({pn.name}) has unparsed lines: {pn.unparsed_lines}"
        for key in pn.flat_stats:
            assert key not in forbidden_catchalls, f"{pn.node_id} ({pn.name}) used forbidden catch-all key {key}"
    # Verify exact PoE2 1.0.1 tree coverage across all 4 active node kinds
    assert report.by_kind["small"].total == 3012
    assert report.by_kind["travel"].total == 305
    assert report.by_kind["travel"].relevant_nonzero == 305
    assert report.by_kind["travel"].architectural_miss == 0
    assert report.by_kind["notable"].total == 1069
    assert report.by_kind["keystone"].total == 38
    for kind in ("small", "travel", "notable", "keystone"):
        st = report.by_kind[kind]
        assert st.unexplained_zero == 0
        assert st.relevant_nonzero + st.architectural_miss == st.total
    assert "Unexplained Zero" in report.summary_markdown()
    assert "Unparsed relevant line nodes" in report.summary_markdown()


def test_bossing_vs_clearing_separation_and_special_notables() -> None:
    """Boss-only notables score strictly in Bossing; clear-only notables score strictly in Clearing; downsides are explicit."""
    inv_map = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)
    maa_map = tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE)
    inv_by_name = {pn.name: pn for pn in inv_map.values() if pn.kind != "ascendancy"}
    maa_by_name = {pn.name: pn for pn in maa_map.values() if pn.kind != "ascendancy"}

    # Pure bossing notables: boss_score > 0, clear_score == 0
    for nm in (
        "Direct Approach",
        "Calculated Hunter",
        "Marked for Death",
        "Finality",
        "Dispatch Foes",
        "Finish the Job",
        "Glorious Anticipation",
    ):
        for prof, by_name in ((tp.INVOKER_DAGGER_PROFILE, inv_by_name), (tp.MAA_2H_SWORD_PROFILE, maa_by_name)):
            pn = by_name[nm]
            bd = ta.score_node_boss_clear(pn, prof)
            assert bd.boss_score > 0.0, f"{prof.name}/{nm} must have boss_score > 0"
            assert bd.clear_score == 0.0, f"{prof.name}/{nm} must not leak into clear_score"

    # Pure clearing notable: clear_score > 0, boss_score == 0
    for prof, by_name in ((tp.INVOKER_DAGGER_PROFILE, inv_by_name), (tp.MAA_2H_SWORD_PROFILE, maa_by_name)):
        bd_ar = ta.score_node_boss_clear(by_name["Adrenaline Rush"], prof)
        assert bd_ar.clear_score > 0.0
        assert bd_ar.boss_score == 0.0

    # Celestial Concoction (54425): sustain on Invoker, Blood Magic mana-miss on MAA
    cc_inv = inv_map["54425"]
    assert cc_inv.name == "Celestial Concoction"
    assert cc_inv.conditionals.get("celestial_concoction") == 1.0
    assert ta.score_node_boss_clear(cc_inv, tp.INVOKER_DAGGER_PROFILE).sustain_score > 0.0
    assert ta.classify_node_relevance(maa_map["54425"], tp.MAA_2H_SWORD_PROFILE).status == "ARCHITECTURAL_MISS"

    # Price of Freedom: Attack-scoped cost efficiency + life cost conversion
    pof = inv_by_name["Price of Freedom"]
    assert pof.sustain["attack_cost_efficiency"] == 15.0
    assert pof.sustain["mana_cost_converted_to_life"] == 18.0

    # Sand in the Eyes: +9% AS + self-Blind downside explicitly tracked
    site = inv_by_name["Sand in the Eyes"]
    assert site.offence["attack_speed"] == 9.0
    assert site.downsides["self_blind_on_blind_hit"] == 1.0

    # Chakra of Breathing & Mending Deflection: EV+ES on Invoker AND MAA (Hinekora's Sight + Deflection);
    # pure non-evasion profile still excludes EV cleanly (no EV leak)
    cob_inv = ta.score_node_boss_clear(inv_by_name["Chakra of Breathing"], tp.INVOKER_DAGGER_PROFILE)
    assert cob_inv.defence_score > 0.0 and cob_inv.sustain_score > 0.0
    cob_maa = ta.score_node_boss_clear(maa_by_name["Chakra of Breathing"], tp.MAA_2H_SWORD_PROFILE)
    assert cob_maa.defence_score > 0.0 and cob_maa.sustain_score > 0.0
    no_ev_prof = tp.BuildArchetypeProfile(name="no_ev_es_only", uses_evasion=False, uses_es=True)
    cob_no_ev = ta.score_node_boss_clear(
        tp.parse_single_node("32664", tp.load_tree_data()["nodes"]["32664"], no_ev_prof), no_ev_prof
    )
    assert cob_no_ev.defence_score == 0.0 and cob_no_ev.sustain_score > 0.0

    md_inv = ta.score_node_boss_clear(inv_by_name["Mending Deflection"], tp.INVOKER_DAGGER_PROFILE)
    assert md_inv.sustain_score > 0.0
    assert inv_by_name["Mending Deflection"].sustain["deflected_recoup_life"] == 20.0

    # Frenzy & Warcry notables: relevant on MAA, architectural miss on Invoker (except The Frenzied Bear +10 Str!)
    assert ta.score_node_boss_clear(maa_by_name["The Frenzied Bear"], tp.MAA_2H_SWORD_PROFILE).boss_score > 0.0
    assert ta.score_node_boss_clear(maa_by_name["Frenetic"], tp.MAA_2H_SWORD_PROFILE).boss_score > 0.0
    assert ta.score_node_boss_clear(maa_by_name["Deafening Cries"], tp.MAA_2H_SWORD_PROFILE).boss_score > 0.0
    assert ta.classify_node_relevance(inv_by_name["Frenetic"], tp.INVOKER_DAGGER_PROFILE).status == "ARCHITECTURAL_MISS"
    assert (
        ta.classify_node_relevance(inv_by_name["Deafening Cries"], tp.INVOKER_DAGGER_PROFILE).status
        == "ARCHITECTURAL_MISS"
    )
    assert inv_by_name["The Frenzied Bear"].attributes["str"] == 10.0

    # Mana cost increase downsides: Overzealous, Barbaric Strength, Raw Mana
    assert inv_by_name["Overzealous"].downsides["mana_cost_inc"] == 15.0
    assert ta.score_node_boss_clear(inv_by_name["Overzealous"], tp.INVOKER_DAGGER_PROFILE).total_score < 0.0
    assert maa_by_name["Barbaric Strength"].downsides["mana_cost_inc"] == 10.0
    assert maa_by_name["Barbaric Strength"].offence["crit_multi"] == 35.0
    assert maa_by_name["Raw Mana"].downsides["mana_cost_inc"] == 10.0
    assert ta.score_node_boss_clear(maa_by_name["Raw Mana"], tp.MAA_2H_SWORD_PROFILE).total_score < 0.0

    # Ascendancy nodes parsed too (e.g. Pitiless Killer, Honourbound)
    assert inv_map["61973"].name == "Pitiless Killer"
    assert inv_map["61973"].offence.get("culling_strike") == 1.0
    assert maa_map["39210"].name == "Honourbound"
    assert maa_map["39210"].has_relevant_stats


def test_tree_parser_no_fabricated_fallbacks_or_defaults() -> None:
    """Round 2 review regression: ZERO fallback defaults (`ailment_chance_inc`, `inc_attack`, `10.0`) on unmatched lines.

    Verifies Priority 1 `tree-1.0.0.json` exact semantic parsing on `Light on your Feet` (55131),
    `Crystallised Immunities` (5332), `Maiming Strike` (41580), and 14+ other utility/debuff/immunity/keystone nodes,
    plus whole-tree invariants (zero negative parsed values, zero fabricated numberless defaults).
    """
    import re

    inv_map = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)
    maa_map = tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE)

    for prof, pmap in ((tp.INVOKER_DAGGER_PROFILE, inv_map), (tp.MAA_2H_SWORD_PROFILE, maa_map)):
        # 1. Light on your Feet (55131): 3% MS + Immune to Hinder + Immune to Maim -> ZERO inc_attack!
        loyf = pmap["55131"]
        assert loyf.name == "Light on your Feet"
        assert "inc_attack" not in loyf.flat_stats
        assert loyf.defence.get("hinder_immune") == 1.0
        assert loyf.defence.get("maim_immune") == 1.0
        assert loyf.utility.get("move_speed") == 3.0
        assert ta.score_node_boss_clear(loyf, prof).defence_score > 0.0

        # 2. Crystallised Immunities (5332): conditional ele ailment immunity -> ZERO ailment_chance_inc!
        ci_node = pmap["5332"]
        assert ci_node.name == "Crystallised Immunities"
        assert "ailment_chance_inc" not in ci_node.flat_stats
        assert ci_node.defence.get("conditional_ignite_immune") == 1.0
        assert ci_node.defence.get("conditional_shock_immune") == 1.0
        assert ci_node.defence.get("conditional_chill_immune") == 1.0
        assert ta.score_node_boss_clear(ci_node, prof).defence_score > 0.0

        # 3. Maiming Strike (41580): 25% Attack Damage + 25% Maim chance (NEVER doubled to 50% inc_attack!)
        ms_node = pmap["41580"]
        assert ms_node.name == "Maiming Strike"
        assert ms_node.offence.get("inc_attack") == 25.0
        assert ms_node.offence.get("maim_chance_on_hit") == 25.0

        # 4. 14+ representative previously fallback-prone utility/debuff/immunity/keystone nodes:
        #    ZERO fabricated inc_attack or ailment_chance_inc!
        no_fake_attack_nodes = (
            "11774",  # The Spring Hare (Lucky hit damage + Unlucky enemy hit damage -> ZERO inc_attack!)
            "16981",  # For Justice (Intimidate chance/effect)
            "19206",  # Deceptive Coin (Unlucky enemy hit damage)
            "59451",  # Withering Disintegration (No DoT downside)
            "750",  # Tribal Fury (Strikes deal Splash Damage -> clear)
            "51602",  # Unsight (Marked enemies no crit + nearby blind -> defence)
            "44765",  # Momentum (Ignore Armour MS penalties + slow potency red)
            "22532",  # Fearful Paralysis (Intimidate on immobilise)
            "59372",  # Crushing Impacts (more_dmg_heavy_stun -> ZERO inc_attack!)
            "55796",  # Predatory Instinct (more_dmg_open_weakness -> ZERO inc_attack!)
            "37046",  # Corrupted Lifeforce (more_dmg_blood_boils -> ZERO inc_attack!)
            "46535",  # No Mercy (more_dmg_missing_concentration -> ZERO inc_attack!)
            "55048",  # Pain Attunement (more_dmg_low_life -> ZERO inc_attack!)
            "46454",  # Traveller's Wisdom (travel_node_alt_* -> ZERO inc_attack!)
            "31925",  # Warding Fetish (inc_dmg_per_curse_on_you -> ZERO inc_attack!)
        )
        for nid in no_fake_attack_nodes:
            pn = pmap[nid]
            assert "inc_attack" not in pn.flat_stats, f"{prof.name}/{nid} ({pn.name}) fabricated inc_attack"
            assert "ailment_chance_inc" not in pn.flat_stats, (
                f"{prof.name}/{nid} ({pn.name}) fabricated ailment_chance_inc"
            )

        # Specific semantic assertions on those nodes (including Round 3 parser precision checks!)
        assert pmap["46696"].offence.get("maim_chance_on_hit") == 10.0  # Impair
        assert pmap["16981"].conditionals.get("boosted_intimidate_chance") == 50.0  # For Justice (Boosted Skills only)
        assert pmap["16981"].conditionals.get("boosted_intimidate_effect_inc") == 30.0
        # The Spring Hare (11774): 20% Lucky hit damage + 20% Unlucky enemy hit damage (NO inc_attack!)
        assert pmap["11774"].offence.get("lucky_hit_dmg_chance") == 20.0
        assert pmap["11774"].defence.get("enemy_hit_damage_unlucky_chance") == 20.0
        assert pmap["19206"].defence.get("enemy_hit_damage_unlucky_chance") == 25.0  # Deceptive Coin
        assert pmap["59451"].downsides.get("no_damage_over_time") == 1.0  # Withering Disintegration
        assert pmap["23630"].downsides.get("self_ignite_reflect") == 1.0  # Self Immolation
        assert "ailment_chance_inc" not in pmap["23630"].flat_stats
        assert pmap["14343"].defence.get("damaging_ailment_cap_immunity") == 1.0  # Deterioration
        assert "ailment_chance_inc" not in pmap["14343"].flat_stats
        assert pmap["10169"].defence.get("bleed_immune") == 1.0  # Unfettered
        assert "bleed_mag_inc" not in pmap["10169"].flat_stats
        assert pmap["58894"].defence.get("exposure_immune") == 1.0  # Dominus' Providence
        assert "exposure_effect" not in pmap["58894"].flat_stats
        assert pmap["750"].clear.get("strike_splash") == 1.0  # Tribal Fury
        assert pmap["51602"].defence.get("marked_enemies_no_crit") == 1.0  # Unsight
        assert pmap["51602"].defence.get("mark_nearby_blind") == 1.0
        assert (
            pmap["54911"].offence.get("enemy_fire_res_red_on_ailment") == 15.0
        )  # Firestarter 1.0.1 (positive, NOT -15!)
        assert "ailment_chance_inc" not in pmap["54911"].flat_stats
        assert pmap["22532"].offence.get("intimidate_on_immobilise_dur") == 4.0  # Fearful Paralysis
        # Exposure narrowing: 10423/40990/55835 MUST NOT populate exposure_effect!
        assert pmap["10423"].offence.get("ailment_dur_vs_exposed") == 15.0
        assert "exposure_effect" not in pmap["10423"].flat_stats
        assert pmap["40990"].offence.get("ailment_dur_vs_exposed") == 20.0
        assert "exposure_effect" not in pmap["40990"].flat_stats
        assert pmap["55835"].offence.get("ailment_chance_vs_exposed") == 20.0
        assert "exposure_effect" not in pmap["55835"].flat_stats
        # Combo split: Chakra of Impact (25362) -> inc_dmg_per_combo_consumed == 8.0, NO combo_generation!
        assert pmap["25362"].offence.get("inc_dmg_per_combo_consumed") == 8.0
        assert "combo_generation" not in pmap["25362"].flat_stats
        # Multiplicative "more" damage nodes -> explicit more_dmg_* keys, NEVER inc_attack!
        assert pmap["59372"].offence.get("more_dmg_heavy_stun") == 25.0  # Crushing Impacts
        assert pmap["55796"].offence.get("more_dmg_open_weakness") == 25.0  # Predatory Instinct
        assert pmap["37046"].offence.get("more_dmg_blood_boils") == 15.0  # Corrupted Lifeforce
        assert pmap["46535"].offence.get("more_dmg_missing_concentration") == 40.0  # No Mercy
        assert pmap["55048"].conditionals.get("more_dmg_hit_on_low_life_8s") == 20.0  # Pain Attunement
        # Traveller's Wisdom (46454) & Warding Fetish (31925) -> exact keys, ZERO inc_attack
        assert pmap["46454"].utility.get("travel_node_alt_damage_pct") == 5.0
        assert pmap["46454"].utility.get("travel_node_alt_defences_pct") == 5.0
        assert pmap["46454"].utility.get("travel_node_alt_cost_eff_pct") == 5.0
        assert pmap["31925"].offence.get("inc_dmg_per_curse_on_you") == 30.0
        # Split Mark keys (21279, 23305, 24226)
        assert pmap["21279"].offence.get("mark_effect_inc") == 10.0
        assert pmap["23305"].utility.get("mark_use_speed_inc") == 10.0
        assert pmap["24226"].offence.get("mark_crit_weakness_stacks") == 10.0
        # Architectural misses for unused Detonator / Stag / Electrocute mechanics
        for miss_nid in ("36364", "26356", "15590", "52001", "27773"):
            assert not pmap[miss_nid].has_relevant_stats, f"{prof.name}/{miss_nid} must be an architectural miss"
        # ZERO deprecated mixed-unit keys anywhere in the tree!
        forbidden_mixed = {
            "banner_offence",
            "warcry_offence",
            "mark_offence",
            "combo_generation",
            "stance_or_onslaught_bonus",
        }
        for nid, pn in pmap.items():
            assert not (forbidden_mixed & set(pn.flat_stats)), f"{prof.name}/{nid} used mixed-unit key"

        # 5. Whole-tree invariants across all 4,409 non-ascendancy nodes:
        #    ZERO negative parsed values, ZERO fabricated numberless defaults (only 1.0 or 5 exact keystone constants)
        exact_keystone_ids = {"32349", "44017", "45918", "57513", "14793"}
        for nid, pn in pmap.items():
            if pn.kind not in ("small", "travel", "notable", "keystone"):
                continue
            for pl in pn.parsed_lines:
                if pl.bucket is None:
                    continue
                assert pl.value >= 0.0, f"{prof.name}/{nid} ({pn.name}) negative value {pl}"
                if not re.search(r"\d", pl.raw_line) and pl.value != 1.0:
                    assert nid in exact_keystone_ids, (
                        f"{prof.name}/{nid} ({pn.name}) fabricated numeric default {pl.value} for numberless line {pl.raw_line!r}"
                    )

    # Profile-specific semantic checks: Momentum (MAA wears Armour), Brain Freeze (Invoker Freezes), Punctured Lung (MAA Armour Breaks)
    assert maa_map["44765"].utility.get("ignore_armour_ms_penalty") == 1.0
    assert inv_map["24721"].offence.get("enemy_cold_res_red_on_ailment") == 8.0
    assert inv_map["1022"].offence.get("shade_dmg_inc") == 12.0  # Shade Damage -> explicit shade_dmg_inc
    assert maa_map["13482"].offence.get("maim_on_full_armour_break") == 1.0
    assert maa_map["13482"].offence.get("broken_armour_no_enemy_regen") == 1.0
    assert maa_map["6655"].offence.get("aggravate_old_bleed") == 1.0
    # Split Banner & Warcry keys on MAA
    assert maa_map["20842"].utility.get("banner_aoe_inc") == 12.0
    assert maa_map["10835"].utility.get("banner_duration_inc") == 20.0
    assert maa_map["65439"].offence.get("banner_aura_mag_inc") == 12.0
    assert maa_map["16385"].utility.get("banner_glory_gen_inc") == 15.0
    assert maa_map["62455"].utility.get("banner_linger_s") == 2.0
    assert maa_map["46092"].utility.get("warcry_duration_inc") == 10.0
    assert maa_map["27540"].offence.get("warcry_power_inc") == 10.0
    assert maa_map["28613"].offence.get("warcry_min_power") == 10.0
    assert maa_map["46683"].offence.get("warcry_empower_chance") == 15.0
    assert maa_map["47722"].offence.get("warcry_dmg_inc") == 16.0
    # R4 precision checks: Predatory Instinct, Warcry CDR, Rallying Icon, Marked for Sickness, Lightning Rod
    assert maa_map["55796"].boss.get("reveal_weakness_rare_unique") == 1.0
    assert "dmg_vs_rare_unique" not in maa_map["55796"].boss
    assert maa_map["62200"].utility.get("warcry_cdr") == 10.0
    assert "inc_life_recovery_rate" not in maa_map["62200"].sustain
    assert maa_map["43791"].utility.get("banner_glory_refund_pct") == 15.0
    assert "inc_life_recovery_rate" not in maa_map["43791"].sustain
    assert maa_map["63830"].offence.get("marked_enemy_dmg_taken_inc") == 10.0
    assert "increased_damage_taken" not in maa_map["63830"].downsides
    assert inv_map["44566"].offence.get("lucky_light_hit_dmg_chance") == 30.0
    assert "inc_light" not in inv_map["44566"].offence


# ===========================================================================
# 2. Unified Item/Unique Model & Loadout Aggregator (`item_model.py`)
# ===========================================================================


def test_hinekoras_sight_poe2_1_0_and_roll_policy() -> None:
    """Hinekora's Sight: Req Lv 24, Inevitable Attack Critical Hits, Cannot be Blinded, Chase <= 900."""
    hk = im.make_hinekoras_sight("chase", acc=900, ev=900, all_attr=6, anoint_name="Celestial Concoction")
    assert hk.req_lv == 24
    assert hk.computed_global["inevitable_attack_crits"] == 1.0
    assert hk.computed_global["cannot_be_blinded"] == 1.0
    assert hk.computed_global["flat_acc"] == 900.0
    assert hk.computed_global["global_flat_ev"] == 900.0
    assert hk.computed_global["str"] == 6.0 and hk.computed_global["dex"] == 6.0 and hk.computed_global["int"] == 6.0

    # Roll policy rejects > 900 in Chase (position > 0.80) and rejects all-max!
    with pytest.raises(ValueError, match="roll position"):
        im.make_hinekoras_sight("chase", acc=950, ev=900, all_attr=6)
    with pytest.raises(ValueError, match="roll position"):
        im.make_hinekoras_sight("late", acc=880, ev=850, all_attr=6)


def test_cloak_of_flame_soul_tether_mageblood_kalandra_lavianga() -> None:
    """All Priority-1 shared unique builders obey PoE2DB stats and roll_policy caps."""
    cof = im.make_cloak_of_flame("chase")
    assert cof.req_lv == 22
    assert cof.computed_global["phys_taken_as_fire"] == 50.0
    assert cof.computed_global["fire_res"] == 46.0
    # 64 base ES + 46 local ES = 110 * 1.20 (20Q) = 132.0 ES
    assert cof.computed_local["es"] == pytest.approx(132.0)
    assert cof.computed_global["flat_life"] == 150.0  # 2x Greater Body Rune
    with pytest.raises(ValueError, match="roll position"):
        im.make_cloak_of_flame("chase", es=48, fire_res=48)

    st = im.make_soul_tether("late")
    assert st.req_lv == 20
    assert st.computed_global["soul_tether"] == 1.0
    assert st.computed_global["global_flat_es"] == 54.0

    mb = im.make_mageblood("chase", duplicate_effect=40, charm_slots=2, preset="crit_res")
    assert mb.req_lv == 55
    assert mb.computed_global["inc_crit"] == 105.0  # 75 * 1.4
    assert mb.computed_global["inc_ms"] == 42.0  # 30 * 1.4
    assert mb.computed_global["fire_res"] == 63.0  # 45 * 1.4
    # Priority 1 Mageblood.txt + Data/Bases/belt.lua completeness:
    # 20% instant flask recovery is a Utility Belt IMPLICIT ONLY (never duplicated in explicits or PoB text!)
    assert im.BASES["Utility Belt"].implicit_lines == (
        "20% of Flask Recovery applied Instantly",
        "Has 1 Charm Slot",
    )
    assert im.BASES["Utility Belt"].implicit_effects == {
        "instant_flask_recovery_pct": 20.0,
        "charm_slots": 1.0,
    }
    assert mb.computed_global["instant_flask_recovery_pct"] == 20.0
    assert "20% of Flask Recovery applied Instantly" not in mb.all_explicit_lines()
    from sebbuild_poe2.core import export_helpers as eh

    mb_pob_txt = eh.item_summary_to_pob_text(
        {
            "rarity": mb.rarity,
            "name": mb.name,
            "base": mb.base_name,
            "ilvl": mb.ilvl,
            "quality": mb.quality,
            "lines": mb.all_explicit_lines(),
            "augments": mb.augments,
        }
    )
    assert mb_pob_txt.count("20% of Flask Recovery applied Instantly") == 1
    rare_ub = im.build_rare("Belt1", "Test Belt", "Utility Belt", "Belts", [("Virile", (130.0,))], quality=0)
    assert rare_ub.computed_global["instant_flask_recovery_pct"] == 20.0
    mb_sul = im.make_mageblood(
        "chase", duplicate_effect=40, charm_slots=2, legacies=("Diamond", "Diamond", "Quicksilver", "Sulphur")
    )
    assert mb_sul.computed_global["instant_flask_recovery_pct"] == 20.0
    assert "20% of Flask Recovery applied Instantly" not in mb_sul.all_explicit_lines()
    assert mb_sul.computed_global["sulphur_consecrated_ground"] == 1.0
    assert mb_sul.computed_global["inc_generic_dmg"] == pytest.approx(84.0)  # 60 * 1.4
    with pytest.raises(ValueError, match="exceeds the chase cap"):
        im.make_mageblood("chase", duplicate_effect=45, charm_slots=2)
    with pytest.raises(ValueError, match="exceeds the chase cap"):
        im.make_mageblood("chase", duplicate_effect=40, charm_slots=3)

    # Kalandra's Touch mirrors opposite ring and rejects mirroring itself
    r1 = im.build_rare(
        "Ring1",
        "Bloodband",
        "Prismatic Ring",
        "Rings",
        [("Tempered", (13.0, 22.0)), ("Virile", (130.0,)), ("of Magma", (38.0,))],
        quality=0,
        tier="chase",
    )
    kt = im.make_kalandras_touch(slot="Ring2")
    agg = im.aggregate_loadout([r1, kt])
    assert agg.global_stats["flat_life"] == pytest.approx(260.0)
    assert agg.global_stats["fire_res"] == pytest.approx(2.0 * (9.0 + 38.0))
    assert agg.glob_phys == (26.0, 44.0)
    with pytest.raises(ValueError, match="cannot reflect another Kalandra's Touch"):
        im.make_kalandras_touch(opposite_ring=kt)

    # Lavianga's Spirits 75% median roll at 20Q: 185 * 0.25 * 1.20 / 2.0 = 27.75 Mana/s
    lav = im.make_laviangas_spirits("late")
    assert lav.req_lv == 49
    assert lav.computed_global["laviangas_base_mps"] == pytest.approx(27.75)


def test_rakiata_3_part_vs_kaom_and_rare_tier_density() -> None:
    """Rakiata's Lesson grants all 3 parts; Kaom grants 30% global def; 3 Res Tattoos + 0 Boons = -45% net Ele Res."""
    rak = im.resolve_campaign_gear_ledger(karui_lesson="rakiata")
    kaom = im.resolve_campaign_gear_ledger(karui_lesson="kaom")
    assert rak.armour_applies_to_ele_pct == 15
    assert rak.deflection_pct_of_evasion == 12
    assert rak.faster_es_recharge_start_pct == 12
    assert rak.inc_global_defences_pct == 0
    assert rak.net_res_pct == {"fire": -45, "cold": -45, "lightning": -45, "chaos": 0}
    assert kaom.inc_global_defences_pct == 30
    assert kaom.armour_applies_to_ele_pct == 0

    # Rare tier density: Early forbids any T1 affix (Merciless is T1 in Two_Hand_Swords)
    with pytest.raises(ValueError, match="T1 affixes exceeds early max 0"):
        im.build_rare(
            "Weapon1",
            "Illegal Early Sword",
            "Greatsword",
            "Two_Hand_Swords",
            [("Merciless", (172.0,))],
            tier="early",
        )

    # Item-class & defence-tag mod-table validation (review item #5):
    # Cannot put Two_Hand_Swords Merciless onto a Ring!
    with pytest.raises(ValueError, match="requires item_class"):
        im.build_rare(
            "Ring1",
            "Illegal Sword Ring",
            "Prismatic Ring",
            "Two_Hand_Swords",
            [("Merciless", (172.0,))],
            tier="chase",
        )
    # Cannot put pure-STR body armour mods onto an EV/ES Assassin Garb!
    with pytest.raises(ValueError, match="defence tag"):
        im.build_rare(
            "Body",
            "Illegal Str Garb",
            "Assassin Garb",
            "Body_Armours_str",
            [("Virile", (130.0,))],
            tier="late",
        )
    # Cannot put Ruby jewel mods onto a Sapphire jewel!
    with pytest.raises(ValueError, match="requires base"):
        im.build_rare(
            "Jewel1",
            "Illegal Cross Jewel",
            "Sapphire",
            "Ruby",
            [("of the Warrior", (10.0,))],
            tier="late",
        )
    # Direct finalize_item call with mismatched ValidatedAffix also rejected!
    bad_aff = im.make_affix("Two_Hand_Swords", "Merciless", (172.0,))
    with pytest.raises(ValueError, match="requires item_class"):
        im.finalize_item(
            im.LiteralItem(
                slot="Ring1",
                name="Direct Mismatch",
                rarity="Rare",
                base_name="Prismatic Ring",
                ilvl=82,
                quality=0,
                affixes=[bad_aff],
            )
        )


def test_aggregate_loadout_5_types_and_lead_me_through_grace_spirit_stripping() -> None:
    """aggregate_loadout handles all 5 weapon/global damage types and strips ALL item Spirit (incl. jewels) under Grace."""
    wep = im.build_unique(
        "Weapon1",
        "Prismatic Fang",
        "Honed Dagger",
        80,
        [
            "Adds 10 to 20 Cold Damage",
            "Adds 15 to 25 Fire Damage",
            "Adds 5 to 35 Lightning Damage",
            "Adds 8 to 12 Chaos Damage",
        ],
        quality=20,
    )
    am = im.build_unique(
        "Amulet1", "Solar Test", "Solar Amulet", 80, ["+30 to Spirit", "Adds 3 to 7 Chaos Damage to Attacks"], quality=0
    )
    jwl = im.build_unique("Jewel1", "Spirit Diamond", "Diamond", 80, ["+15 to Spirit"], quality=0)
    hk = im.make_hinekoras_sight("late", slot="Amulet2")

    agg_no_grace = im.aggregate_loadout([wep, am, jwl, hk], weapon_set=1, lead_me_through_grace=False)
    agg_grace = im.aggregate_loadout([wep, am, jwl, hk], weapon_set=1, lead_me_through_grace=True)

    assert agg_no_grace.weapon_cold_min == 10.0 and agg_no_grace.weapon_cold_max == 20.0
    assert agg_no_grace.weapon_fire_min == 15.0 and agg_no_grace.weapon_fire_max == 25.0
    assert agg_no_grace.weapon_light_min == 5.0 and agg_no_grace.weapon_light_max == 35.0
    assert agg_no_grace.weapon_chaos_min == 8.0 and agg_no_grace.weapon_chaos_max == 12.0
    assert agg_no_grace.weapon_cdps == pytest.approx(0.5 * (8.0 + 12.0) * 1.90, abs=0.2)
    assert agg_no_grace.glob_chaos == (3.0, 7.0)
    assert agg_no_grace.cannot_be_blinded is True
    assert agg_no_grace.inevitable_attack_crits is True

    # Lead me through Grace strips Solar Amulet (13+30) + Jewel1 (15) = 58 flat Spirit!
    assert agg_no_grace.equipment_spirit == 58.0
    assert agg_grace.equipment_spirit == 0.0
    assert agg_grace.stripped_equipment_spirit == 58.0

    # Duplicate Limited-to-1 augment rejected across loadout
    g1 = im.build_unique("Weapon1", "W1", "Honed Dagger", 80, [], augments=["Saqawal's Rune of the Sky"])
    g2 = im.build_unique("Offhand1", "W2", "Honed Dagger", 80, [], augments=["Saqawal's Rune of the Sky"])
    with pytest.raises(ValueError, match="Limited to 1"):
        im.aggregate_loadout([g1, g2], weapon_set=1)


# ===========================================================================
# 3. Shared Combat, Defence, Sustain, Ailment, Glory & Spirit (`sustain_combat.py`)
# ===========================================================================


def test_leech_sustain_ledger_ordering_and_celestial_concoction_gating() -> None:
    """Verify Python-only Celestial Concoction gating of Lavianga's Spirits and unrounded float sustain gates.

    Core leech/regen/full-pool-clearing/drain-depletion ledger checks are ported to native Blood tests
    (`combat_sim_tests.blood`) and fuzzed against Python in `test_blood_ledger_parity_200`.
    """
    # Celestial Concoction (54425) strictly gates Lavianga's Spirits `tot_mreg_pct`!
    rate_without_cc = sc.compute_laviangas_spirits_rate(
        27.75, flask_recovery_inc_pct=30.0, mana_regen_inc_pct=200.0, has_celestial_concoction=False
    )
    rate_with_cc = sc.compute_laviangas_spirits_rate(
        27.75, flask_recovery_inc_pct=30.0, mana_regen_inc_pct=200.0, has_celestial_concoction=True
    )
    assert rate_without_cc == pytest.approx(27.75 * 1.30)
    assert rate_with_cc == pytest.approx(27.75 * 3.30)

    # Unrounded float sustain gate: 9.96% fails 10.0% gate (never rounded up to 10.0%!)
    l_gate = sc.LeechSustainLedger(pool_max=1000.0, start_pool=1000.0)
    l_gate.spend(0.0, 900.4)  # 99.6 left = 9.96%
    rep_gate = l_gate.report(min_pool_pct_gate=10.0)
    assert rep_gate.min_pct_exact == pytest.approx(9.96)
    assert rep_gate.is_sustainable is False


def test_ailment_tracker_mechanics_and_no_herald_self_chaining() -> None:
    """Verify Python-only Blind EV mult, Unbound Avatar constants, and Elemental Expression feeding.

    Core chill cutoff, Flammability/Ignite/Bleed, no Herald chaining, non-retroactive windows, and joint union
    checks are ported to native Blood tests (`combat_sim_tests.blood`) and fuzzed in `test_blood_ailment_parity_200`.
    """
    monster = mech.monster_stats(82, "pinnacle")
    tr = sc.AilmentTracker.for_monster(monster, blind_chance_on_hit=1.0)
    tr.on_hit_group(1.0, n_hits=1, total_dmg=100_000.0, fire_dmg=50_000.0, phys_pre_mit_dmg=50_000.0)
    assert tr.blind_evasion_mult(1.5) == pytest.approx(0.80)  # -20% enemy EV while Blinded
    assert tr.blind_evasion_mult(5.5) == pytest.approx(1.00)  # 4s Blind expired at t=5.0

    # PoE2 1.0 Unbound Avatar: 50% more Ele, ZERO ailment chance/buildup bonus!
    assert sc.UNBOUND_AVATAR_MORE_ELE == 1.50
    assert sc.UNBOUND_AVATAR_AILMENT_BONUS == 0.0

    # Elemental Expression feeds ailments cleanly & integrate_uptimes matches exact duration
    tr_ee = sc.AilmentTracker(ailment_threshold=10_000.0, poise_threshold=10_000.0, boss_poise_mult=1.0)
    tr_ee.on_elemental_expression_hit(1.0, cold_dmg=5_000.0, light_dmg=40_000.0, p_hit_crit=1.0)
    up = tr_ee.integrate_uptimes(1.0, 5.0)
    assert up["echoing_frost"] == pytest.approx(4.0)
    assert up["echoing_thunder"] == pytest.approx(4.0)
    assert up["crashing_wave"] == pytest.approx(4.0)
    assert up["agile_rec"] == pytest.approx(4.0)
    assert up["vile_wounds"] == pytest.approx(4.0)


def test_glory_uptime_eclipse_stepped_drain_and_glorious_anticipation() -> None:
    """Verify Eclipse ordinary 20Q 25% retain 40% Glory, 3.0s grace, stepped 1000ms drain, War Banner & Glorious Anticipation."""
    # Ordinary 20Q Eclipse: 3.0s grace, 7.3/s base drain at Lv20, stepped 1000ms drain (7.3, 14.6, 21.9, ...)
    # Verify exact analytical stepped duration vs hand calculation:
    # start=100, regen=3/s -> during 3.0s grace: +0.6/s * 3 = +1.8 -> 101.8 Darkness (uncapped)
    # step 0 [3,4): net drain = 7.3 - 0.6 = 6.7 -> rem 95.1
    # step 1 [4,5): net drain = 14.6 - 0.6 = 14.0 -> rem 81.1
    # step 2 [5,6): net drain = 21.9 - 0.6 = 21.3 -> rem 59.8
    # step 3 [6,7): net drain = 29.2 - 0.6 = 28.6 -> rem 31.2
    # step 4 [7,8): net drain = 36.5 - 0.6 = 35.9 -> drains 31.2 in 31.2/35.9 = 0.86908s -> total 7.86908s!
    dur_ord = sc.eclipse_duration_stepped(100.0, 3.0, skill_level=20, quality=20, gemling_quality=False)
    assert dur_ord == pytest.approx(7.0 + 31.2 / 35.9, rel=1e-6)

    # Gemling 20Q adds +2.0s grace & +2.0/s base drain (altQualityStats)
    dur_gem = sc.eclipse_duration_stepped(100.0, 3.0, skill_level=20, quality=20, gemling_quality=True)
    assert dur_gem != pytest.approx(dur_ord)

    # Eclipse Glory uptime with vs without Glorious Anticipation (+1 Glory / 2s vs Rare/Unique)
    ec_base = sc.sim_glory_uptime(
        mode="eclipse", start_darkness=100.0, darkness_regen_per_s=3.0, has_glorious_anticipation=False
    )
    ec_ga = sc.sim_glory_uptime(
        mode="eclipse", start_darkness=100.0, darkness_regen_per_s=3.0, has_glorious_anticipation=True
    )
    assert ec_base.expected_glory_retained == pytest.approx(10.0)  # 25% of 40 Glory
    assert ec_ga.effective_glory_per_s == pytest.approx(3.5)
    assert ec_ga.uptime > ec_base.uptime

    # War Banner with Glorious Anticipation
    wb_base = sc.sim_glory_uptime(mode="war_banner", hits_per_s=4.0, duration_s=13.5, has_glorious_anticipation=False)
    wb_ga = sc.sim_glory_uptime(mode="war_banner", hits_per_s=4.0, duration_s=13.5, has_glorious_anticipation=True)
    assert wb_base.uptime > 0.85
    assert wb_ga.effective_glory_per_s > wb_base.effective_glory_per_s

    # Regression (review item #9a): War Banner discrete hit timestamps respect Glory ICD!
    # At 0.1 hits/s and 10 Glory/hit (0.5s ICD), hits occur at t=0, 10, 20, ..., 90 -> 10th hit reaches 100 Glory at t=90.0s!
    wb_slow = sc.sim_glory_uptime(
        mode="war_banner",
        hits_per_s=0.1,
        glory_per_hit=10.0,
        icd_s=0.5,
        max_glory=100.0,
        duration_s=10.0,
        fight_dur_s=100.0,
    )
    assert wb_slow.charge_time_s == pytest.approx(90.0)

    # Regression (review item #9b): Eclipse exact probabilistic branching for ordinary 20Q 25% retain 40% Glory!
    # 10 Glory/s, 5s dur, 0 cast, 23s fight:
    #   Cycle 1: charge 10s [0,10], active 5s [10,15] -> 5.0s guaranteed.
    #   At t=15: 75% retain 0 -> next charge 10s -> t=25 > 23 (0.0s extra);
    #            25% retain 40 -> next charge 6s -> active [21, 23] = 2.0s extra!
    #   Exact expected active time = 5.0 + 0.25 * 2.0 = 5.5s!
    ec_branch = sc.sim_glory_uptime(
        mode="eclipse",
        darkness_regen_per_s=10.0,
        duration_s=5.0,
        cast_time_s=0.0,
        fight_dur_s=23.0,
        quality=20,
        gemling_quality=False,
    )
    assert ec_branch.uptime * 23.0 == pytest.approx(5.5, rel=1e-6)


def test_defense_summary_and_spirit_ledger() -> None:
    """Verify -45% Ele Res (0 Boons), CI math.inf, Cloak of Flame pre-Armour shift + pre-res Armour-to-Ele,
    Protect me from Harm 25% less EV, Rakiata 3-part, and Lead me through Grace / Flesh Crucible Spirit ledger."""
    # 1. Cloak of Flame (50% Phys->Fire) + Rakiata's Lesson (15% Armour->Ele, 12% EV->Defl, 12% ES start)
    rakiata_choices = mech.CampaignChoices(karui_lesson="rakiata")
    d_no_cloak = sc.compute_defense_summary(
        level=95,
        life=3000.0,
        energy_shield=500.0,
        armour=10_000.0,
        evasion=4_000.0,
        raw_fire_res_pct=120.0,
        raw_cold_res_pct=120.0,
        raw_light_res_pct=120.0,
        raw_chaos_res_pct=75.0,
        campaign_choices=rakiata_choices,
    )
    d_cloak = sc.compute_defense_summary(
        level=95,
        life=3000.0,
        energy_shield=500.0,
        armour=10_000.0,
        evasion=4_000.0,
        raw_fire_res_pct=120.0,
        raw_cold_res_pct=120.0,
        raw_light_res_pct=120.0,
        raw_chaos_res_pct=75.0,
        phys_taken_as_fire_pct=50.0,
        campaign_choices=rakiata_choices,
    )
    assert d_no_cloak.campaign_net_ele_res_pct == {
        "fire": -45,
        "cold": -45,
        "lightning": -45,
    }  # Zero Expedition Boons + 3 Res Tattoos!
    assert d_no_cloak.net_fire_res_pct == 75.0  # 120 - 45 = 75
    assert d_no_cloak.armour_applies_to_ele_pct == 15.0
    assert d_no_cloak.deflection_rating == pytest.approx(4_000.0 * 0.12)
    assert d_no_cloak.faster_es_recharge_start_pct == 12.0
    # Cloak of Flame dramatically raises Phys Max Hit via pre-Armour Phys->Fire shift + pre-res Armour->Ele!
    assert d_cloak.phys_max_hit > d_no_cloak.phys_max_hit * 1.40

    # 1b. Regression (review item #11b): Per-element campaign_net_ele_res_pct with differing Tattoos
    asym_choices = mech.CampaignChoices(
        tattoo_ngamahu="fire_res",
        tattoo_tasalio="int",
        tattoo_tawhoa="light_res",
        karui_lesson="rakiata",
    )
    d_asym = sc.compute_defense_summary(level=95, life=3000.0, campaign_choices=asym_choices)
    assert d_asym.campaign_net_ele_res_pct == {"fire": -45, "cold": -50, "lightning": -45}

    # 2. Chaos Inoculation: effective_life=1, chaos_max_hit=math.inf
    d_ci = sc.compute_defense_summary(level=98, life=2500.0, energy_shield=5000.0, chaos_inoculation=True)
    assert d_ci.effective_life == 1.0
    assert math.isinf(d_ci.chaos_max_hit)
    assert math.isinf(d_ci.chaos_ehp)

    # 3. ...and Protect me from Harm: 25% less EV (0.75x) + combined Armour+EV for ALL routed Phys (incl. Ele->Phys shift!)
    d_pmfh = sc.compute_defense_summary(
        level=95, life=2000.0, energy_shield=2000.0, armour=0.0, evasion=10_000.0, protect_me_from_harm=True
    )
    assert d_pmfh.evasion == pytest.approx(7_500.0)
    assert d_pmfh.effective_armour_for_phys == pytest.approx(7_500.0)
    assert d_pmfh.phys_max_hit > 4_000.0

    # Regression (review item #11a): Fire hit shifted 50% to Physical under Protect me from Harm gets combined Armour+EV!
    d_ele_shift_no_pmfh = sc.compute_defense_summary(
        level=95,
        life=2000.0,
        energy_shield=2000.0,
        armour=0.0,
        evasion=10_000.0,
        raw_fire_res_pct=120.0,
        hit_conversions={"fire": {"physical": 0.50}},
        protect_me_from_harm=False,
    )
    d_ele_shift_pmfh = sc.compute_defense_summary(
        level=95,
        life=2000.0,
        energy_shield=2000.0,
        armour=0.0,
        evasion=10_000.0,
        raw_fire_res_pct=120.0,
        hit_conversions={"fire": {"physical": 0.50}},
        protect_me_from_harm=True,
    )
    assert d_ele_shift_pmfh.fire_max_hit > d_ele_shift_no_pmfh.fire_max_hit * 1.15

    # 4. Blind reduces enemy accuracy by 20% -> higher evade chance
    d_unbl = sc.compute_defense_summary(level=95, life=2000.0, evasion=8_000.0, enemy_blinded=False)
    d_bl = sc.compute_defense_summary(level=95, life=2000.0, evasion=8_000.0, enemy_blinded=True)
    assert d_bl.enemy_accuracy_eff == pytest.approx(d_unbl.enemy_accuracy_eff * 0.80)
    assert d_bl.evade_chance > d_unbl.evade_chance

    # 5. Spirit ledger: Lead me through Grace strips equipment + jewel-item Spirit, keeps passive-area Spirit,
    #    and Flesh Crucible `less_spirit_pct` scales capacity!
    skills = [
        sc.PersistentSpiritSkill("Herald of Ice", base_spirit=30),
        sc.PersistentSpiritSkill("War Banner", base_spirit=30, inc_eff=10.0),  # 20Q -> 27
        sc.PersistentSpiritSkill("Grim Bargain", base_spirit=60),
    ]
    sp = sc.compute_spirit_ledger(
        skills,
        campaign_spirit=100,
        equipment_flat_spirit=63.0,
        jewel_item_flat_spirit=20.0,
        passive_area_spirit=24.0,  # e.g. Against the Darkness on passive nodes -> KEPT!
        lead_me_through_grace=True,
        body_local_evasion=1460.0,  # floor(1460/20) = 73
        body_local_es=452.0,  # floor(452/8) = 56
        less_spirit_pct=10.0,  # Flesh Crucible 10% less Spirit
    )
    assert sp.equipment_spirit_effective == 0
    assert sp.jewel_item_spirit_effective == 0
    assert sp.stripped_item_spirit == 83
    assert sp.passive_area_spirit == 24
    assert sp.grace_body_spirit == 73 + 56
    # Raw cap = 100 + 24 + 129 = 253; * 0.90 = floor(227.7) = 227
    assert sp.total_capacity == 227
    assert sp.reservations["War Banner"] == 27
    assert sp.total_reserved == 30 + 27 + 60
    assert sp.is_legal is True

    # 6. Regression (review item #10): Duplicate reservation skill names rejected & float-flooring fixed!
    with pytest.raises(ValueError, match="Duplicate persistent Spirit skill reservation name"):
        sc.compute_spirit_ledger(
            [
                sc.PersistentSpiritSkill("Cast on Crit", base_spirit=60),
                sc.PersistentSpiritSkill("Cast on Crit", base_spirit=60),
            ],
            campaign_spirit=100,
        )
    # 100 * (1 - 0.34) = 65.99999999999999 in IEEE 754; must floor to 66, NOT 65!
    sp_round = sc.compute_spirit_ledger([], campaign_spirit=100, less_spirit_pct=34.0)
    assert sp_round.total_capacity == 66


# ===========================================================================
# 5. Fast-Sim Cache Immutability & Exact-Parity Regressions
# ===========================================================================


def test_fast_sim_cache_immutability_and_exact_parity() -> None:
    """Verify memoized tree parsing cannot leak mutations and fast-path sim primitives match exact baselines."""
    from types import MappingProxyType

    # 1. Cached `parse_single_node` returns read-only MappingProxyType buckets (no cross-caller dict mutation leaks).
    nodes = tp.load_tree_data()["nodes"]
    sample_nid = "54425"  # Celestial Concoction
    pn1 = tp.parse_single_node(sample_nid, nodes[sample_nid], tp.INVOKER_DAGGER_PROFILE)
    pn2 = tp.parse_single_node(sample_nid, nodes[sample_nid], tp.INVOKER_DAGGER_PROFILE)
    assert pn1 == pn2
    assert isinstance(pn1.sustain, MappingProxyType)
    assert isinstance(pn1.flat_stats, MappingProxyType)
    with pytest.raises(TypeError):
        pn1.sustain["leaked"] = 999.0  # type: ignore[index]

    # 2. `shifted_max_hit` scalar fast path matches full `mitigate_shifted_hit` survival bisection across all 5 types.
    prof_plain = mech.DefenceProfile(
        life=2400.0,
        energy_shield=1800.0,
        armour=12_500.0,
        armour_defence_inc=0.20,
        fire_res=0.78,
        cold_res=0.75,
        lightning_res=0.76,
        chaos_res=0.45,
        flat_dr={"physical": 0.08, "fire": 0.05},
        taken_mult={"physical": 0.92, "chaos": 1.0},
    )
    for dt in ("physical", "fire", "cold", "lightning", "chaos"):
        mh = mech.shifted_max_hit(dt, prof_plain)
        assert mech._survives_shifted_hit(mech.mitigate_shifted_hit(mh * (1.0 - 1e-5), dt, prof_plain), prof_plain)
        assert not mech._survives_shifted_hit(mech.mitigate_shifted_hit(mh * (1.0 + 1e-5), dt, prof_plain), prof_plain)

    # 3. `AilmentTracker` positional fast path (`_on_hit_group_pos`) & window merging match public `on_hit_group`.
    t_pub = sc.AilmentTracker(ailment_threshold=5000.0)
    t_pos = sc.AilmentTracker(ailment_threshold=5000.0)
    flags = sc.HitSourceFlags()
    for step in range(12):
        t_now = step * 0.25
        t_pub.on_hit_group(
            t_now,
            n_hits=2,
            total_dmg=1370.0,
            cold_dmg=420.0,
            fire_dmg=350.0,
            light_dmg=600.0,
            phys_pre_mit_dmg=0.0,
            flags=flags,
            unb_on=False,
            in_steady=(step >= 4),
            p_hit_crit=0.45,
        )
        t_pos._on_hit_group_pos(
            t_now,
            2,
            1370.0,
            420.0,
            350.0,
            600.0,
            0.0,
            flags,
            False,
            step >= 4,
            0.45,
            None,
            False,
        )
        assert t_pub.ailment_probs(t_now) == pytest.approx(t_pos.ailment_probs(t_now), abs=1e-12)
        assert t_pub.p_any_ailment(t_now) == pytest.approx(t_pos.p_any_ailment(t_now), abs=1e-12)
        assert t_pub.p_crit_8s(t_now) == pytest.approx(t_pos.p_crit_8s(t_now), abs=1e-12)
    assert t_pub.integrate_uptimes(0.0, 4.0) == pytest.approx(t_pos.integrate_uptimes(0.0, 4.0), abs=1e-12)


def test_fast_path_edge_case_regressions() -> None:
    """PR #22 Codex R1 regressions: external queue mutation, multi-case hit conversions,
    strict campaign tier parsing, and replace/pickle cache consistency.

    Exact division and non-monotonic shock event checks are ported to native Blood (`combat_sim_tests.blood`).
    """
    from sebbuild_poe2.core import jewel_engine as je
    from sebbuild_poe2.core import roll_policy as rp

    # Same-length external queue replacement (both attribute rebind & in-place index mutation) invalidates caches!
    tr_mut = sc.AilmentTracker(ailment_threshold=100.0, poise_threshold=1e9, boss_poise_mult=1.0)
    tr_mut.on_hit_group(0.0, n_hits=1, total_dmg=100.0, light_dmg=100.0, fire_dmg=100.0)
    assert tr_mut.ailment_probs(0.5)[0] == pytest.approx(0.25)
    # 3a. In-place element replacement (same length!)
    tr_mut.shock_events[0] = (8.0, 0.1)
    tr_mut.flam_events[0] = (8.0, 0.9)
    tr_mut.ignite_events.clear()
    assert tr_mut.ailment_probs(0.5)[0] == pytest.approx(0.9)
    tr_mut.on_hit_group(0.5, n_hits=1, total_dmg=1e-6, fire_dmg=1e-6)
    assert tr_mut.ailment_probs(0.6)[1] == pytest.approx(0.9, abs=1e-4)
    # 3b. Plain list rebind (same length!)
    tr_mut.shock_events = [(8.0, 0.05)]
    assert tr_mut.ailment_probs(0.5)[0] == pytest.approx(0.95)
    tr_mut.flam_events = [(8.0, 0.85)]
    tr_mut.ignite_events.clear()
    tr_mut.on_hit_group(0.6, n_hits=1, total_dmg=1e-6, fire_dmg=1e-6)
    assert tr_mut.ailment_probs(0.7)[1] == pytest.approx(0.85, abs=1e-4)

    # 4. shifted_max_hit inspects ALL case-insensitive matching source keys & validates unknown dest types
    prof = mech.DefenceProfile(life=1000.0, energy_shield=0.0, fire_res=0.75)
    mh = mech.shifted_max_hit("physical", prof, hit_conversions={"physical": {}, "Physical": {"fire": 1.0}})
    assert mh == pytest.approx(4000.0, rel=1e-3)
    with pytest.raises(KeyError):
        mech.shifted_max_hit("physical", prof, hit_conversions={"physical": {"not_a_type": 0.0}})

    # 6. Strict campaign tier parsing in roll_policy rejects malformed 'act--2' and 'a-c-t-2'
    jw_1mod = je.StandardRareJewel(
        base_type="Ruby",
        socket_nid="31683",
        mods=(je.RareJewelMod("inc_armour", 15.0, "prefix", roll_quality=0.5),),
    )
    assert rp.validate_jewel_roll_realism(jw_1mod, "act2") == []
    assert rp.validate_jewel_roll_realism(jw_1mod, "Act 2") == []
    for bad_tier in ("act--2", "a-c-t-2", "act__3"):
        with pytest.raises(KeyError):
            rp.validate_jewel_roll_realism(jw_1mod, bad_tier)

    # 7. dataclasses.replace() and pickle roundtrip on populated AilmentTracker keep caches consistent (Codex R2)
    import dataclasses
    import pickle

    tr_pop = sc.AilmentTracker(ailment_threshold=100.0, poise_threshold=1e9, boss_poise_mult=1.0)
    tr_pop.on_hit_group(0.0, n_hits=1, total_dmg=100.0, light_dmg=100.0, fire_dmg=100.0)
    tr_unp = pickle.loads(pickle.dumps(tr_pop))
    assert tr_unp.ailment_probs(0.5)[0] == pytest.approx(0.25)
    tr_unp.on_hit_group(0.0, n_hits=1, total_dmg=100.0, light_dmg=100.0)
    assert tr_unp.ailment_probs(0.5)[0] == pytest.approx(1.0 - 0.75 * 0.75)

    tr_rep = dataclasses.replace(tr_pop)
    assert tr_rep.ailment_probs(0.5)[0] == pytest.approx(0.25)
    tr_rep.on_hit_group(0.0, n_hits=1, total_dmg=100.0, light_dmg=100.0)
    assert tr_rep.ailment_probs(0.5)[0] == pytest.approx(1.0 - 0.75 * 0.75)
    # Shared list mutated via tr_rep also stays consistent on tr_pop via _ver check!
    assert tr_pop.ailment_probs(0.5)[0] == pytest.approx(1.0 - 0.75 * 0.75)
