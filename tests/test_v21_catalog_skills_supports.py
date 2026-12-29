"""Tests for Wave 21 Batch 1: Eclipse, Curses, Meta triggers, Engage, Assassin's Mark, Eye of Winter, 28 supports, and eHP targets."""

from __future__ import annotations

import pytest

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import specs


def test_calibrated_target_pob_ehp() -> None:
    by_name = {st.name: st for st in specs.DEFAULT_STAGES}
    assert by_name["Late"].target_pob_ehp == 14000.0
    assert by_name["Chase"].target_pob_ehp == 17500.0
    assert by_name["Late"].min_pob_ehp == 12000.0
    assert by_name["Chase"].min_pob_ehp == 15000.0


def test_new_skills_priority1_fields() -> None:
    eclipse = cat.load_skill_spec("Eclipse")
    assert eclipse.is_eclipse_ambush_buff is True
    assert eclipse.glory_cost == 100.0
    assert eclipse.cast_time_s == pytest.approx(0.75)
    assert eclipse.base_deals_no_damage is True

    vuln = cat.load_skill_spec("Vulnerability")
    assert vuln.is_curse is True
    assert vuln.curse_armour_reduction_lv20 == pytest.approx(19210.0)
    assert vuln.duration_s == pytest.approx(9.0)

    despair = cat.load_skill_spec("Despair")
    assert despair.is_curse is True
    assert despair.curse_chaos_res_delta_lv20 == pytest.approx(-49.0)

    ew = cat.load_skill_spec("Elemental Weakness")
    assert ew.is_curse is True
    assert ew.curse_ele_res_delta_lv20 == pytest.approx(-59.0)

    am = cat.load_skill_spec("Assassin's Mark")
    assert am.is_mark is True
    assert am.is_curse is False
    assert am.grants_critical_weakness_stacks == 10
    assert am.special_flags["critical_weakness_mag_lv20_pct"] == pytest.approx(44.0)

    eow = cat.load_skill_spec("Eye of Winter")
    assert eow.is_spell is True
    assert eow.is_projectile is True
    assert eow.tier == 13
    assert eow.cast_time_s == pytest.approx(2.0)
    assert eow.base_crit_pct == pytest.approx(12.0)
    # Verified against PoB2 act_int.lua:7478 (eye_of_winter_new): PoE2 1.0 EoW has no Critical Weakness.
    assert eow.grants_critical_weakness_stacks == 0
    r13 = eow.row_at(13)
    r20 = eow.row_at(20)
    assert (r13.mana, r13.extra_fields["min_cold"], r13.extra_fields["max_cold"]) == (94.0, 9.0, 13.0)
    assert (r20.mana, r20.extra_fields["min_cold"], r20.extra_fields["max_cold"]) == (195.0, 22.0, 32.0)

    engage = cat.load_skill_spec("Engage")
    assert engage.is_parry_engage is True
    assert engage.is_parry_opener is True
    assert engage.dw_damage_mult == pytest.approx(0.65)
    assert engage.dw_hits_per_swing == 2
    assert engage.row_at(20).ad_pct == pytest.approx(187.0)

    blasphemy = cat.load_skill_spec("Blasphemy")
    assert blasphemy.is_meta is True
    assert blasphemy.is_curse is False
    assert blasphemy.is_persistent is True
    assert blasphemy.reservation_spirit == 60
    assert blasphemy.special_flags["spirit_per_curse"] == 60
    assert blasphemy.special_flags["blasphemy_less_mag_lv20_pct"] == pytest.approx(41.0)
    # GemMeta leaves Blasphemy reservation_spirit=0 because gem_meta multiplies 60 * socketed curse count.
    assert gm.get_gem_meta("Blasphemy").reservation_spirit == 0

    coc = cat.load_skill_spec("Cast on Critical")
    assert coc.is_meta is True
    assert coc.reservation_spirit == 100
    assert coc.special_flags["socketed_less_dmg_pct"] == pytest.approx(20.0)

    coea = cat.load_skill_spec("Cast on Elemental Ailment")
    assert coea.is_meta is True
    assert coea.reservation_spirit == 100
    assert coea.special_flags["energy_gain_inc_lv20_pct"] == pytest.approx(57.0)


def test_28_regular_supports_registered_with_ggpk_stats() -> None:
    expected_names = (
        "Ferocity",
        "Dismember I",
        "Dismember II",
        "Fist of War I",
        "Fist of War II",
        "Fist of War III",
        "Aftershock I",
        "Aftershock II",
        "Elemental Focus",
        "Pinpoint Critical",
        "Window of Opportunity I",
        "Window of Opportunity II",
        "Rising Tempest",
        "Culmination I",
        "Culmination II",
        "Bloodlust",
        "Deep Cuts I",
        "Deep Cuts II",
        "Armour Break",
        "Armour Break II",
        "Armour Break III",
        "Armour Explosion",
        "Behead I",
        "Behead II",
        "Upheaval",
        "Charge Profusion II",
        "Biting Frost I",
        "Open Wound II",
    )
    meta = gm.load_all_gem_meta()
    sup_cat = cat._support_catalog()
    for name in expected_names:
        assert name in meta, f"{name!r} missing from gem_meta"
        assert meta[name].is_support is True
        assert name in sup_cat, f"{name!r} missing from catalog._support_catalog"

    assert sup_cat["Ferocity"].consume_frenzy_more_speed == pytest.approx(0.40)
    assert sup_cat["Dismember I"].dismember_chunk_ad_pct == pytest.approx(168.0)
    assert sup_cat["Dismember II"].dismember_chunk_ad_pct == pytest.approx(168.0)
    assert (sup_cat["Fist of War I"].ancestral_boost_cd_s, sup_cat["Fist of War I"].ancestral_boost_more_dmg) == (
        6.0,
        0.30,
    )
    assert (sup_cat["Fist of War II"].ancestral_boost_cd_s, sup_cat["Fist of War II"].ancestral_boost_more_dmg) == (
        4.0,
        0.30,
    )
    assert (sup_cat["Fist of War III"].ancestral_boost_cd_s, sup_cat["Fist of War III"].ancestral_boost_more_dmg) == (
        10.0,
        0.60,
    )
    assert sup_cat["Aftershock I"].aftershock_chance == pytest.approx(0.25)
    assert sup_cat["Aftershock II"].aftershock_chance == pytest.approx(0.35)
    assert sup_cat["Elemental Focus"].more_ele_no_ailments == pytest.approx(0.25)
    assert sup_cat["Pinpoint Critical"].more_crit_chance == pytest.approx(1.60)
    assert sup_cat["Pinpoint Critical"].less_crit_dmg == pytest.approx(0.30)
    assert sup_cat["Window of Opportunity I"].perfect_timing_more_dmg == pytest.approx(0.35)
    assert sup_cat["Window of Opportunity II"].perfect_timing_more_dmg == pytest.approx(0.45)
    assert sup_cat["Culmination I"].combo_builder_more_per_combo == pytest.approx(0.03)
    assert sup_cat["Culmination II"].combo_builder_more_per_combo == pytest.approx(0.04)
    assert sup_cat["Bloodlust"].more_vs_bleeding == pytest.approx(0.30)
    assert (sup_cat["Deep Cuts I"].more_hit_dmg, sup_cat["Deep Cuts I"].more_bleed_magnitude) == (0.75, 0.75)
    assert (sup_cat["Deep Cuts II"].more_hit_dmg, sup_cat["Deep Cuts II"].more_bleed_magnitude) == (0.70, 1.00)
    assert sup_cat["Deep Cuts I"].more_damage == pytest.approx(1.0)
    assert sup_cat["Deep Cuts II"].more_damage == pytest.approx(1.0)
    assert sup_cat["Armour Break"].armour_break_pct == pytest.approx(0.0)
    assert sup_cat["Armour Break II"].armour_break_pct == pytest.approx(0.0)
    assert sup_cat["Armour Break III"].armour_break_pct == pytest.approx(0.0)
    assert (sup_cat["Upheaval"].more_damage, sup_cat["Upheaval"].more_as) == (0.80, 0.80)
    assert sup_cat["Charge Profusion II"].extra_charge_chance == pytest.approx(0.30)
    assert sup_cat["Biting Frost I"].biting_frost_consume_more == pytest.approx(1.40)
    assert sup_cat["Biting Frost I"].cannot_freeze is True
    assert sup_cat["Open Wound II"].open_wound_phys_taken_inc == pytest.approx(0.15)


def test_supported_by_fail_closed_legality() -> None:
    meta = gm.load_all_gem_meta()
    eow = meta["Eye of Winter"]
    assert gm.is_triggerable_spell_gem(eow) is True
    assert gm.is_support_compatible_with_host(eow, meta["Pinpoint Critical"])[0] is True
    assert gm.is_support_compatible_with_host(eow, meta["Elemental Focus"])[0] is True
    assert gm.is_support_compatible_with_host(eow, meta["Rapid Casting II"])[0] is True
    assert gm.is_support_compatible_with_host(eow, meta["Close Combat II"])[0] is False
    assert gm.is_support_compatible_with_host(eow, meta["Spell Cascade"])[0] is False
    assert gm.is_support_compatible_with_host(eow, meta["Fist of War I"])[0] is False

    engage = meta["Engage"]
    assert gm.is_support_compatible_with_host(engage, meta["Ferocity"])[0] is True
    assert gm.is_support_compatible_with_host(engage, meta["Charge Profusion II"])[0] is True
    assert gm.is_support_compatible_with_host(engage, meta["Dismember I"])[0] is True
    assert gm.is_support_compatible_with_host(engage, meta["Fist of War I"])[0] is False

    assert gm.is_support_compatible_with_host(meta["Vulnerability"], meta["Close Combat II"])[0] is False
    assert gm.is_support_compatible_with_host(meta["Eclipse"], meta["Close Combat II"])[0] is False
    assert gm.is_support_compatible_with_host(meta["Cast on Critical"], meta["Ferocity"])[0] is False
    assert gm.is_support_compatible_with_host(meta["Assassin's Mark"], meta["Eternal Mark"])[0] is True
    assert gm.is_support_compatible_with_host(meta["Assassin's Mark"], meta["Close Combat II"])[0] is False
