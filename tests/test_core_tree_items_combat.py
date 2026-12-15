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
        f"{profile.name} has {len(report.unexplained_zero_nodes)} unexplained zero-value nodes: "
        f"{[(r.node_id, r.name, r.unmatched_lines) for r in report.unexplained_zero_nodes[:10]]}"
    )
    assert len(report.unexplained_zero_nodes) == 0
    # Verify exact PoE2 1.0 tree coverage across all 4 active node kinds
    assert report.by_kind["small"].total == 3000
    assert report.by_kind["travel"].total == 305
    assert report.by_kind["travel"].relevant_nonzero == 305
    assert report.by_kind["travel"].architectural_miss == 0
    assert report.by_kind["notable"].total == 1066
    assert report.by_kind["keystone"].total == 38
    for kind in ("small", "travel", "notable", "keystone"):
        st = report.by_kind[kind]
        assert st.unexplained_zero == 0
        assert st.relevant_nonzero + st.architectural_miss == st.total
    assert "Unexplained Zero" in report.summary_markdown()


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

    # Chakra of Breathing & Mending Deflection: EV+ES on Invoker; ES-only (no EV leak) on MAA
    cob_inv = ta.score_node_boss_clear(inv_by_name["Chakra of Breathing"], tp.INVOKER_DAGGER_PROFILE)
    assert cob_inv.defence_score > 0.0 and cob_inv.sustain_score > 0.0
    cob_maa = ta.score_node_boss_clear(maa_by_name["Chakra of Breathing"], tp.MAA_2H_SWORD_PROFILE)
    assert cob_maa.defence_score == 0.0 and cob_maa.sustain_score > 0.0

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
    assert inv_map["61973"].boss.get("culling_strike") == 1.0
    assert maa_map["39210"].name == "Honourbound"
    assert maa_map["39210"].has_relevant_stats


def test_architectural_miss_classification_and_aggregation() -> None:
    """Architectural misses report explicit reasons; aggregate_allocated_nodes respects travel_map, Hulking Form, and jewel deltas."""
    inv_map = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)
    # Find a pure Minion notable and a pure Bow notable
    bow_node = next(
        pn
        for pn in inv_map.values()
        if pn.kind == "notable" and any("bow" in r for _, r in pn.missed_lines) and not pn.has_relevant_stats
    )
    rel = ta.classify_node_relevance(bow_node, tp.INVOKER_DAGGER_PROFILE)
    assert rel.status == "ARCHITECTURAL_MISS"
    assert ta.score_node_boss_clear(bow_node, tp.INVOKER_DAGGER_PROFILE).total_score == 0.0

    # Travel node + small node + notable aggregation with Hulking Form (1.5x small ONLY, never travel or notable!)
    travel_nid = next(nid for nid, pn in inv_map.items() if pn.kind == "travel")
    small_crit_nid = next(
        nid for nid, pn in inv_map.items() if pn.kind == "small" and pn.offence.get("crit_multi", 0.0) > 0.0
    )
    notable_nid = "24483"  # Direct Approach (+40% CDB vs Unique)

    agg_base = tp.aggregate_allocated_nodes(
        [travel_nid, small_crit_nid, notable_nid],
        {travel_nid: "dex"},
        tp.INVOKER_DAGGER_PROFILE,
        jewel_deltas={"str": 12.0, "crit_multi": 15.0},
    )
    agg_hulk = tp.aggregate_allocated_nodes(
        [travel_nid, small_crit_nid, notable_nid],
        {travel_nid: "dex"},
        tp.INVOKER_DAGGER_PROFILE,
        hulking_form=True,
    )
    assert agg_base.attributes["dex"] == 5.0
    assert agg_base.attributes["str"] == 12.0
    assert agg_base.boss["cm_boss"] == 40.0
    assert agg_hulk.attributes["dex"] == 5.0  # Travel nodes NEVER scaled by Hulking Form!
    assert agg_hulk.boss["cm_boss"] == 40.0  # Notables NEVER scaled by Hulking Form!
    assert agg_hulk.offence["crit_multi"] == pytest.approx(inv_map[small_crit_nid].offence["crit_multi"] * 1.5)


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
        tier="late",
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
    """Verify Lv82 93.16% leech res, instant leech BEFORE Hale Heart, flat+pct regen BEFORE regen-rate,
    full-pool clearing, Celestial Concoction gating Lavianga's Spirits, and unrounded float gates."""
    # 1. Instant leech split BEFORE Hale Heart (recovery_rate_mult = 1.50)!
    ledger = sc.LeechSustainLedger(
        pool_max=2000.0,
        flat_regen_s=40.0,
        pct_regen_per_s=2.0,  # 40/s -> combined base = 80/s
        regen_rate_mult=1.25,  # 80 * 1.25 = 100/s
        recovery_rate_mult=1.50,  # Hale Heart 1.50x -> regen = 150/s
        leech_pct=0.10,
        instant_leech_frac=0.20,
        monster_level=82,
        start_pool=1000.0,
    )
    # Flat + pct combined BEFORE regen_rate_mult & recovery_rate_mult: (40 + 40) * 1.25 * 1.50 = 150.0
    assert ledger.regen_per_s == pytest.approx(150.0)

    # Raw Lv82 leech on 40,000 hit: 40,000 * 0.10 * (1 - 0.9316) = 273.6
    expected_raw = mech.leech_hit_amount(40_000.0, 40_000.0, 0.10, monster_level=82)
    assert expected_raw == pytest.approx(273.6)
    inst, ot_rate = ledger.on_hit(0.0, total_hit=40_000.0, eligible_hit=40_000.0)
    # Instant leech is NOT scaled by Hale Heart 1.50x: 273.6 * 0.20 = 54.72!
    assert inst == pytest.approx(expected_raw * 0.20)
    # Over-time leech IS scaled by Hale Heart 1.50x: 273.6 * 0.80 * 1.50 = 328.32/s!
    assert ot_rate == pytest.approx(expected_raw * 0.80 * 1.50)

    # Advance 1.0s (leech expires at t=1.0s) and verify exact energy conservation
    ledger.advance_to(1.5)
    rep = ledger.report(min_pool_pct_gate=40.0)
    assert abs(rep.energy_residual) < 1e-6
    assert rep.is_sustainable is True

    # 2. Full-pool clearing wipes active non-Vaal-Pact leech
    l2 = sc.LeechSustainLedger(pool_max=1000.0, leech_pct=0.20, monster_level=82, start_pool=990.0)
    l2.on_hit(0.0, total_hit=40_000.0, eligible_hit=40_000.0)  # 547.2/s leech for 1.0s -> fills 10 pool in ~0.018s!
    l2.advance_to(0.1)
    assert l2.cur == pytest.approx(1000.0)
    l2.spend(0.2, 100.0)  # Now at 900; old leech was cleared on full pool at ~0.018s!
    l2.advance_to(0.5)
    assert l2.cur == pytest.approx(900.0)

    # 3. Celestial Concoction (54425) strictly gates Lavianga's Spirits `tot_mreg_pct`!
    rate_without_cc = sc.compute_laviangas_spirits_rate(
        27.75, flask_recovery_inc_pct=30.0, mana_regen_inc_pct=200.0, has_celestial_concoction=False
    )
    rate_with_cc = sc.compute_laviangas_spirits_rate(
        27.75, flask_recovery_inc_pct=30.0, mana_regen_inc_pct=200.0, has_celestial_concoction=True
    )
    assert rate_without_cc == pytest.approx(27.75 * 1.30)
    assert rate_with_cc == pytest.approx(27.75 * 3.30)

    # 4. Unrounded float sustain gate: 9.96% fails 10.0% gate (never rounded up to 10.0%!)
    l_gate = sc.LeechSustainLedger(pool_max=1000.0, start_pool=1000.0)
    l_gate.spend(0.0, 900.4)  # 99.6 left = 9.96%
    rep_gate = l_gate.report(min_pool_pct_gate=10.0)
    assert rep_gate.min_pct_exact == pytest.approx(9.96)
    assert rep_gate.is_sustainable is False


def test_ailment_tracker_mechanics_and_no_herald_self_chaining() -> None:
    """Verify Chill <30% cutoff, 8s Flammability -> 5s Ignite, Bleed, Blind, Unbound Avatar, and NO Herald self-chaining."""
    monster = mech.monster_stats(82, "pinnacle")
    tr = sc.AilmentTracker.for_monster(
        monster,
        use_unbound=True,
        bleed_chance=1.0,
        bleed_aggravated=True,
        blind_chance_on_hit=1.0,
    )

    # 1. Chill < 30% of ailment threshold (71,303) is IGNORED; >= 30% applies!
    tr.on_hit_group(0.0, n_hits=1, total_dmg=20_000.0, cold_dmg=20_000.0)  # 20000/71303 = 28.05% < 30%
    assert tr.chill_until_t < 0.0
    assert tr.unb_fury == 0.0
    tr.on_hit_group(0.5, n_hits=1, total_dmg=25_000.0, cold_dmg=25_000.0)  # 35.06% >= 30%
    assert tr.chill_until_t == pytest.approx(8.5)
    assert tr.unb_fury == pytest.approx(1.0)  # +1 Unbound Fury for player Chill

    # 2. Flammability (8s) -> Ignite (5s) + Bleed (30%/s, 8s, x2 Aggravated) + Blind (-20% EV)
    tr.on_hit_group(1.0, n_hits=1, total_dmg=100_000.0, fire_dmg=50_000.0, phys_pre_mit_dmg=50_000.0)
    _p_sh, p_ig = tr.ailment_probs(1.5)
    assert p_ig > 0.0
    assert tr.bleed_prob(1.5) == pytest.approx(1.0)
    # 50,000 * 0.30 * 2.0 (Aggravated) = 30,000 Bleed DPS for 8.0s
    assert tr.active_bleed_dps(1.5) == pytest.approx(30_000.0)
    assert tr.bleed_prob(9.5) == 0.0  # expired after 8s (1.0 + 8.0 = 9.0)
    assert tr.blind_evasion_mult(1.5) == pytest.approx(0.80)  # -20% enemy EV while Blinded
    assert tr.blind_evasion_mult(5.5) == pytest.approx(1.00)  # 4s Blind expired at t=5.0

    # 3. PoE2 1.0 Unbound Avatar: 50% more Ele, ZERO ailment chance/buildup bonus!
    assert sc.UNBOUND_AVATAR_MORE_ELE == 1.50
    assert sc.UNBOUND_AVATAR_AILMENT_BONUS == 0.0

    # 4. Strict NO Herald self-chaining!
    tr_h = sc.AilmentTracker(ailment_threshold=1000.0, poise_threshold=1000.0, boss_poise_mult=1.0, bleed_chance=1.0)
    tr_h.on_herald_hit(0.0, "ice", total_dmg=50_000.0, cold_dmg=50_000.0)
    assert tr_h.freeze_buildup == 0.0 and tr_h.freeze_until_t < 0.0  # Herald of Ice CANNOT Freeze!
    tr_h.on_herald_hit(0.0, "thunder", total_dmg=50_000.0, light_dmg=50_000.0)
    assert tr_h.ailment_probs(0.5)[0] == 0.0  # Herald of Thunder CANNOT Shock!
    tr_h.on_herald_hit(0.0, "blood", total_dmg=50_000.0, phys_pre_mit_dmg=50_000.0)
    assert tr_h.bleed_prob(0.5) == 0.0  # Herald of Blood CANNOT Bleed!

    # 5. Elemental Expression feeds ailments cleanly & integrate_uptimes matches exact duration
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
    assert d_no_cloak.campaign_net_ele_res_pct == -45  # Zero Expedition Boons + 3 Res Tattoos!
    assert d_no_cloak.net_fire_res_pct == 75.0  # 120 - 45 = 75
    assert d_no_cloak.armour_applies_to_ele_pct == 15.0
    assert d_no_cloak.deflection_rating == pytest.approx(4_000.0 * 0.12)
    assert d_no_cloak.faster_es_recharge_start_pct == 12.0
    # Cloak of Flame dramatically raises Phys Max Hit via pre-Armour Phys->Fire shift + pre-res Armour->Ele!
    assert d_cloak.phys_max_hit > d_no_cloak.phys_max_hit * 1.40

    # 2. Chaos Inoculation: effective_life=1, chaos_max_hit=math.inf
    d_ci = sc.compute_defense_summary(level=98, life=2500.0, energy_shield=5000.0, chaos_inoculation=True)
    assert d_ci.effective_life == 1.0
    assert math.isinf(d_ci.chaos_max_hit)
    assert math.isinf(d_ci.chaos_ehp)

    # 3. ...and Protect me from Harm: 25% less EV (0.75x) + combined Armour+EV for Phys DR!
    d_pmfh = sc.compute_defense_summary(
        level=95, life=2000.0, energy_shield=2000.0, armour=0.0, evasion=10_000.0, protect_me_from_harm=True
    )
    assert d_pmfh.evasion == pytest.approx(7_500.0)
    assert d_pmfh.effective_armour_for_phys == pytest.approx(7_500.0)
    assert d_pmfh.phys_max_hit > 4_000.0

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
