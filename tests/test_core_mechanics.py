"""Regression tests for the shared PoE2 1.0 core mechanics, campaign ledger, respec rules and roll-realism policy.

Every expected number is hand-derived from upstream PathOfBuilding-PoE2 (`dev`) Lua or PoE2DB 1.0 text.
"""

from __future__ import annotations

import inspect
import math

import pytest

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as m
from sebbuild_poe2.core import roll_policy as rp

# ---------------------------------------------------------------------------
# Lua helpers & monster tables
# ---------------------------------------------------------------------------


def test_lua_round_and_quality_trunc():
    assert m.lua_round(2.5) == 3
    assert m.lua_round(-2.5) == -2  # floor(x + 0.5), not banker's rounding
    assert m.lua_round(-59.5) == -59
    assert m.quality_stat_trunc(0.05, 19) == 0  # modf truncation toward zero
    assert m.quality_stat_trunc(-0.5, 20) == -10
    assert m.lua_floor_dec(1.23459, 4) == 1.2345


def test_monster_tables_vendored_verbatim():
    for tbl in (
        m.MONSTER_EVASION_TABLE,
        m.MONSTER_ACCURACY_TABLE,
        m.MONSTER_LIFE_TABLE,
        m.MONSTER_ARMOUR_TABLE,
        m.MONSTER_AILMENT_THRESHOLD_TABLE,
        m.MONSTER_POISE_THRESHOLD_TABLE,
        m.MONSTER_LEECH_RESISTANCE_BPS,
    ):
        assert len(tbl) == 100
    lv = 82 - 1
    assert m.MONSTER_ACCURACY_TABLE[lv] == 2114
    assert m.MONSTER_EVASION_TABLE[lv] == 941
    assert m.MONSTER_ARMOUR_TABLE[lv] == 5375
    assert m.MONSTER_LIFE_TABLE[lv] == 32956
    assert m.MONSTER_AILMENT_THRESHOLD_TABLE[lv] == 71303
    assert m.MONSTER_POISE_THRESHOLD_TABLE[lv] == 236905
    assert m.MONSTER_LEECH_RESISTANCE_BPS[lv] == 9316
    assert m.monster_leech_resistance(82) == pytest.approx(0.9316)


def test_monster_profiles():
    clear = m.monster_stats(82, "clear")
    assert (clear.accuracy, clear.evasion, clear.armour) == (2114, 941, 5375)
    assert (clear.fire_res, clear.chaos_res, clear.boss_curse_mult, clear.is_unique) == (0.0, 0.0, 1.0, False)
    assert clear.ailment_threshold == 71303 and clear.effective_poise_threshold == 236905

    std = m.monster_stats(82, "standard_boss")
    assert (std.evasion, std.armour) == (1175, 5375)  # round(941 * 1.2491) = 1175
    assert (std.cold_res, std.chaos_res) == (0.50, 0.30)
    assert std.boss_curse_mult == m.UNIQUE_DEBUFF_LESS_MULT == 0.50

    pin = m.monster_stats(82, "pinnacle")  # PoB2 "Guardian/Pinnacle Boss" exactly
    assert (pin.evasion, pin.armour) == (1175, 8063)
    assert (pin.lightning_res, pin.chaos_res) == (0.50, 0.0)
    assert pin.ailment_threshold == 71303  # PoB2 never scales boss ailment threshold
    assert m.POISE_MORE_PINNACLE == 56.28  # round(6 * 9.38, 2): MonsterUnique2 MORE 500 x Xesht MORE 838
    assert pin.effective_poise_threshold == 13_333_013

    pob_boss = m.monster_stats(82, "pob2_map_boss")
    assert (pob_boss.evasion, pob_boss.fire_res, pob_boss.chaos_res) == (941, 0.30, 0.0)
    assert pob_boss.effective_poise_threshold == math.floor(236905 * 18.78)

    exp = m.monster_stats(82, "expedition_boss")
    assert (exp.fire_res, exp.chaos_res) == (0.75, 0.50)
    assert (m.SCENARIO_HP_ARBITER_T3, m.SCENARIO_HP_UBER, m.SCENARIO_HP_JUICED_UBER) == (
        5_040_000,
        22_600_000,
        32_000_000,
    )


# ---------------------------------------------------------------------------
# Progression, base stats, respec
# ---------------------------------------------------------------------------


def test_tier_levels_and_passive_budgets():
    assert m.TIER_LEVELS == {"Early": 75, "Mid": 85, "Late": 95, "Chase": 98}
    assert m.CAMPAIGN_QUEST_PASSIVES == 24
    assert [m.stage_passive_budget(t) for t in ("Early", "Mid", "Late", "Chase")] == [98, 108, 118, 121]
    assert [m.stage_passive_budget(t, 1) for t in ("early", "mid", "late", "chase")] == [99, 109, 119, 122]


def test_base_stats():
    b = m.base_stats(90, strength=100, dexterity=50, intelligence=200)
    assert b.life == 16 + 12 * 90 + 200
    assert b.mana == 30 + 4 * 90 + 400
    assert b.accuracy == 6 * 89 + 300
    assert b.evasion == 7 and b.walk_speed_mps == 3.7
    assert (b.mana_regen_pct_per_s, b.es_recharge_pct_per_s, b.es_recharge_delay_s) == (4.0, 12.5, 4.0)
    assert m.BODY_ARMOUR_MS_PENALTY == {"ar": -5, "ar_ev": -4, "ar_es": -4, "ev": -3, "es": -3, "ev_es": -3}


def test_respec_validator():
    acts = ["Act 1 → Act 2", "Act 2 → Act 3", "Act 3 → Act 4", "Act 4 → Act 5", "Act 5 → Act 6"]
    for t in acts:
        assert m.STAGE_RESPEC_LIMITS[t] == 0
        m.assert_stage_respec_legal(t, m.measure_stage_respec({1, 2}, {1, 2, 3}))  # additions are free
        with pytest.raises(m.StageRespecError):
            m.assert_stage_respec_legal(t, m.measure_stage_respec({1, 2}, {1, 3}))
        flip = m.measure_stage_respec({1, 2}, {1, 2}, {2: "str"}, {2: "dex"})
        assert flip.travel_flip_count == 1 and flip.respec_points == 1
        with pytest.raises(m.StageRespecError):
            m.assert_stage_respec_legal(t, flip)

    prev = set(range(100))
    ten = m.measure_stage_respec(
        prev, prev - set(range(7)), {50: "int", 51: "int", 52: "int"}, {50: "str", 51: "dex", 52: "str"}
    )
    assert (ten.removed_count, ten.travel_flip_count, ten.respec_points) == (7, 3, 10)
    for t in ("Act 6 → Early", "Early -> Mid"):
        m.assert_stage_respec_legal(t, ten)
        with pytest.raises(m.StageRespecError):
            m.assert_stage_respec_legal(t, m.measure_stage_respec(prev, prev - set(range(11))))
    for t in ("Mid → Late", "Late → Chase"):
        assert m.STAGE_RESPEC_LIMITS[t] is None
        m.assert_stage_respec_legal(t, m.measure_stage_respec(prev, set()))

    # Omitting a retained travel node from next_travel or prev_travel must raise instead of silently scoring 0 flips.
    with pytest.raises(ValueError, match="next_travel"):
        m.measure_stage_respec({1, 2}, {1, 2}, {2: "str"}, {})
    with pytest.raises(ValueError, match="prev_travel"):
        m.measure_stage_respec({1, 2}, {1, 2}, {}, {2: "dex"})


# ---------------------------------------------------------------------------
# Campaign ledger
# ---------------------------------------------------------------------------


def test_campaign_default_ledger_with_res_tattoos():
    r = m.resolve_campaign_rewards()
    assert (r.passive_points, r.weapon_set_passive_points, r.spirit, r.flat_life, r.inc_life_pct, r.inc_mana_pct) == (
        24,
        0,
        100,
        20,
        5,
        5,
    )
    assert r.res_pct == {"fire": 15, "cold": 15, "lightning": 15, "chaos": 0}
    assert r.net_res_pct == {"fire": -45, "cold": -45, "lightning": -45, "chaos": 0}
    assert r.boons == m.DEFAULT_ENDGAME_BOONS == m.ExpeditionBoons()
    assert not any((r.boons.olroth, r.boons.vorana, r.boons.uhtred, r.boons.medved))


def test_campaign_choices():
    attrs = m.resolve_campaign_rewards(
        m.CampaignChoices(tattoo_ngamahu="str", tattoo_tasalio="int", tattoo_tawhoa="dex")
    )
    assert (attrs.strength, attrs.intelligence, attrs.dexterity) == (5, 5, 5)
    assert attrs.net_res_pct["fire"] == attrs.net_res_pct["cold"] == attrs.net_res_pct["lightning"] == -50

    kaom = m.resolve_campaign_rewards(m.CampaignChoices(karui_lesson="kaom"))
    assert kaom.inc_global_defences_pct == 30
    assert (kaom.armour_applies_to_ele_pct, kaom.deflection_pct_of_evasion, kaom.faster_es_recharge_start_pct) == (
        0,
        0,
        0,
    )
    rak = m.resolve_campaign_rewards(m.CampaignChoices(karui_lesson="rakiata"))
    assert rak.inc_global_defences_pct == 0
    assert (rak.armour_applies_to_ele_pct, rak.deflection_pct_of_evasion, rak.faster_es_recharge_start_pct) == (
        15,
        12,
        12,
    )

    kab = m.resolve_campaign_rewards(m.CampaignChoices(clan_relic="kabala"))
    sun = m.resolve_campaign_rewards(m.CampaignChoices(clan_relic="sun"))
    assert (kab.charm_slots, kab.inc_charm_charges_gained_pct, kab.inc_charm_duration_pct) == (1, 30, 0)
    assert (sun.charm_slots, sun.inc_charm_charges_gained_pct, sun.inc_charm_duration_pct) == (1, 0, 30)

    clar = m.resolve_campaign_rewards(m.CampaignChoices(venom_draught="clarity", goddess_of_justice="mana_flask"))
    assert (clar.inc_mana_regen_pct, clar.inc_stun_threshold_pct, clar.inc_mana_flask_recovery_pct) == (25, 0, 30)
    with pytest.raises(ValueError):
        m.CampaignChoices(karui_lesson="both")  # type: ignore[arg-type]

    boons = m.resolve_campaign_rewards(boons=m.ExpeditionBoons(True, True, True, True))
    assert (
        boons.passive_points,
        boons.weapon_set_passive_points,
        boons.spirit,
        boons.inc_life_pct,
        boons.inc_mana_pct,
    ) == (24, 1, 110, 10, 10)
    assert boons.net_res_pct["fire"] == -40


# ---------------------------------------------------------------------------
# Hit / evade / deflect / armour / max hit
# ---------------------------------------------------------------------------


def test_hit_evade_deflect():
    assert m.player_hit_chance(1000, 1175) == 0.92  # round(1250 / 1352.5 * 100)
    assert m.player_hit_chance(5000, 941) == 1.0
    assert m.player_hit_chance(5000, 941, uncapped=True) == 1.18
    assert m.enemy_hit_chance(10000, 2114) == 0.49
    assert m.player_evade_chance(10000, 2114) == pytest.approx(0.51)
    assert m.player_evade_chance(1e9, 1) == pytest.approx(0.95)  # 5% minimum hit, no phantom 0.75 discount
    assert m.deflect_chance(1200, 2114) == 0.10
    assert m.deflect_chance(0.5, 2114) == 0.0
    assert m.deflect_chance(1e9, 1) == 0.95
    assert m.BASE_DEFLECT_DR == 0.40


def test_armour_applies_to_ele_uses_pre_resistance_hit():
    assert m.armour_reduction(10000, 1000) == pytest.approx(0.5)
    assert m.armour_reduction(1e6, 100) == 0.90
    d = m.DefenceProfile(life=5000, armour=20000, armour_applies_to_ele_pct=15, fire_res=0.75)
    res = m.mitigate_hit(5000, "fire", d)
    # 3000 effective armour vs the 5000 PRE-res hit -> round(5.66) = 6% DR; post-res would give 19%.
    assert res.armour_dr == pytest.approx(0.06)
    assert res.taken == pytest.approx(5000 * 0.25 * 0.94)
    flat = m.DefenceProfile(
        life=5000, armour=20000, armour_applies_to_ele_pct=15, fire_res=0.75, flat_dr={"fire": 0.10}
    )
    assert m.mitigate_hit(5000, "fire", flat).taken == pytest.approx(5000 * 0.25 * 0.84)  # additive with flat DR


def test_max_hit_solvers_and_chaos_inoculation():
    d = m.DefenceProfile(life=5000, energy_shield=2000, fire_res=0.75, chaos_res=0.0)
    assert m.ele_max_hit(d, "fire") == pytest.approx(28000, rel=1e-6)
    assert m.chaos_max_hit(d) == pytest.approx(6000, rel=1e-6)  # Pool_Chaos = Life + ES/2
    arm = m.DefenceProfile(life=5000, armour=10000)
    mh = m.phys_max_hit(arm)
    assert m.mitigate_hit(mh * 0.999, "physical", arm).taken < 5000 <= m.mitigate_hit(mh * 1.001, "physical", arm).taken
    taken, mh2 = m.mitigated_damage_and_max_hit(4000, "fire", d)
    assert taken == pytest.approx(1000) and mh2 == pytest.approx(28000, rel=1e-6)
    ci = m.DefenceProfile(life=1, energy_shield=8000, chaos_inoculation=True)
    assert m.chaos_max_hit(ci) == math.inf
    assert m.mitigate_hit(1e6, "chaos", ci).taken == 0.0
    # CI forces Life = 1 even when caller passes pre-CI Life (`CalcDefence.lua:124-126`).
    ci_raw = m.DefenceProfile(life=3000, energy_shield=2000, chaos_inoculation=True)
    assert ci_raw.effective_life == 1.0
    assert m.phys_max_hit(ci_raw) == pytest.approx(2001.0, rel=1e-6)
    # ArmourDefense multiplier and flat damage taken (`CalcDefence.lua:2529,2628`).
    arm_def = m.DefenceProfile(life=5000, armour=10000, armour_defence_inc=0.50, taken_flat={"physical": -100.0})
    r_def = m.mitigate_hit(1000, "physical", arm_def)
    # Effective armour = 15000 vs 1000 -> round(15000 / 25000 * 100) = 60% DR -> 400 - 100 = 300.
    assert r_def.armour_dr == pytest.approx(0.60)
    assert r_def.taken == pytest.approx(300.0)


# ---------------------------------------------------------------------------
# Crit, lucky, leech, ailments, spirit, timing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("p", "less"), [(0.3, -59), (0.5, -37), (1.0, 0)])
def test_inevitable_crit_additive_rerolls(p, less):
    exact = m.effective_crit_expectation(p, 1.0, 1.0, inevitable=True, round_less_crit_bonus=False)
    assert exact.crit_bonus_multiplier == pytest.approx(p * (1.5 - 0.5 * p))
    assert exact.damage_multiplier == pytest.approx(1 + p * (1.5 - 0.5 * p))
    assert exact.effective_crit_chance == 1.0
    rounded = m.effective_crit_expectation(p, 1.0, 1.0, inevitable=True)
    assert rounded.less_crit_bonus_pct == less
    assert rounded.damage_multiplier == pytest.approx(1 + (1 + less / 100))


def test_inevitable_crit_two_decimal_rounding():
    # CalcOffence.lua:4190: p=0.50 -> less=-37% -> 1.33 * 0.63 = 0.8379 -> round(..., 2) = 0.84 -> 1.84.
    r = m.effective_crit_expectation(0.5, 1.0, 1.33, inevitable=True)
    assert r.less_crit_bonus_pct == -37
    assert r.damage_multiplier == pytest.approx(1.84)


def test_crit_accuracy_check_and_lucky():
    plain = m.effective_crit_expectation(0.2, 0.9, 1.0)
    assert plain.effective_crit_chance == pytest.approx(0.18)
    assert plain.damage_multiplier == pytest.approx(1.18)
    lucky = m.effective_crit_expectation(0.2, 0.9, 1.0, lucky_crit=True)
    assert lucky.effective_crit_chance == pytest.approx(1 - 0.82**2)
    assert m.effective_crit_expectation(0.2, 0.5, 1.0, accuracy_check=False).effective_crit_chance == 0.2
    assert m.lucky_range_expected(10, 40) == 25
    assert m.lucky_range_expected(10, 40, "lucky") == pytest.approx(30)
    assert m.lucky_range_expected(10, 40, "unlucky") == pytest.approx(20)
    assert m.lucky_prob(0.5) == 0.75 and m.unlucky_prob(0.5) == 0.25


def test_leech_cap_and_monster_leech_resistance():
    assert m.LEECH_HIT_DAMAGE_CAP == 40_000.0
    # min(40k, 100k) * 50% eligible share * 10% leech * (1 - 0.9316)
    assert m.leech_hit_amount(100_000, 50_000, 0.10) == pytest.approx(40_000 * 0.5 * 0.10 * 0.0684)
    assert m.leech_hit_amount(10_000, 10_000, 0.10, monster_level=20) == pytest.approx(1000.0)


def test_ailments():
    t = 71303
    assert m.chill_magnitude(0.29 * t, t) == 0.0  # Chills under 30% are ignored
    assert m.chill_magnitude(0.40 * t, t) == pytest.approx(0.40)  # linear, not ^0.4
    assert m.chill_magnitude(0.25 * t, t, effect_mult=1.5) == pytest.approx(0.375)
    assert m.chill_magnitude(5 * t, t) == 0.50
    assert m.shock_chance(0.5 * t, t) == pytest.approx(0.125)
    assert m.shock_chance(10 * t, t) == 1.0
    assert m.flammability_gain(2 * t, t) == pytest.approx(0.40)
    # CalcOffence.lua:5996-6010: 8s Flammability accumulation across hits, capped at 100% Ignite chance.
    ign_hit, ign_crit = m.ignite_chance_from_flammability(0.05, 0.15, crit_chance=0.5, hit_rate_per_s=1.0)
    # avg=0.10, other=0.10 * (8 - 1) = 0.70 -> hit=0.75, crit=0.85
    assert (ign_hit, ign_crit) == (pytest.approx(0.75), pytest.approx(0.85))
    assert m.ignite_chance_from_flammability(0.2, 0.4, crit_chance=0.5, hit_rate_per_s=2.0) == (1.0, 1.0)
    pin = m.monster_stats(82, "pinnacle")
    frac = m.freeze_buildup_fraction(1_000_000, pin.poise_threshold, boss_threshold_mult=pin.poise_threshold_mult)
    assert frac == pytest.approx(2.1 * 1_000_000 / 13_333_013)
    assert m.freeze_buildup_fraction(1000, 236905) == pytest.approx(2.1 * 1000 / 236905)


def test_spirit_reservation_ignores_mana_cost_multipliers():
    params = set(inspect.signature(m.host_spirit_reservation).parameters)
    assert not any("mana" in p or "cost" in p for p in params)
    assert m.host_spirit_reservation(30) == 30
    assert m.host_spirit_reservation(30, inc_eff=20) == 25
    assert m.host_spirit_reservation(60, res_mult=1.5) == 90
    assert m.host_spirit_reservation(30, extra=10, inc_res=-25) == 30


def test_attack_times():
    assert m.attack_time_s(1.5) == pytest.approx(1 / 1.5)
    bb = m.SKILL_QUALITY_SPECS["Bloodied Blade"]
    assert (bb.additional_attack_time_s, bb.attack_speed_multiplier_pct) == (0.5, -10.0)
    assert m.skill_base_attack_time_s("Bloodied Blade", 1.5) == pytest.approx((1 / 1.5 + 0.5) / 0.9)
    assert m.skill_base_attack_time_s("Sand Scour", 1.5) == pytest.approx(1 / 1.5 + 0.25)
    assert m.skill_base_attack_time_s("Worldcutter", 1.5) == pytest.approx(2.666)
    assert m.skill_base_attack_time_s("Cyclone", 1.5) == pytest.approx((1 / 1.5) / 3.3)


# ---------------------------------------------------------------------------
# Immunities, floors, keystones
# ---------------------------------------------------------------------------


def test_resistance_floors_and_keystones():
    floors = {"fire": 0.75, "cold": 0.75, "lightning": 0.75, "chaos": 0.20}
    ci = m.resolve_resistance_floors(floors, chaos_immune=True)
    assert ci["chaos"] is None and ci["fire"] == 0.75
    cloak = m.resolve_resistance_floors(floors, hit_conversions={"physical": {"fire": 0.5}})
    assert cloak == floors
    # Fire hits fully re-routed but fire DoTs still land -> floor retained; both routed -> waived.
    assert m.resolve_resistance_floors(floors, hit_conversions={"fire": {"cold": 1.0}})["fire"] == 0.75
    both = m.resolve_resistance_floors(
        floors, hit_conversions={"fire": {"cold": 1.0}}, dot_conversions={"fire": {"cold": 1.0}}
    )
    assert both["fire"] is None
    # Single-pass conversion: Phys->Fire + Fire->Chaos must NOT chain Phys->Chaos, regardless of dict order.
    fwd = {"physical": {"fire": 1.0}, "fire": {"chaos": 1.0}}
    rev = {"fire": {"chaos": 1.0}, "physical": {"fire": 1.0}}
    r_fwd = m.resolve_resistance_floors(floors, chaos_immune=True, hit_conversions=fwd, dot_conversions=fwd)
    r_rev = m.resolve_resistance_floors(floors, chaos_immune=True, hit_conversions=rev, dot_conversions=rev)
    assert r_fwd == r_rev
    assert r_fwd["fire"] == 0.75 and r_fwd["chaos"] is None
    assert m.validate_keystone_combination({"Chaos Inoculation", "Blood Magic"})
    assert m.validate_keystone_combination({"Chaos Inoculation", "Resolute Technique"}) == []


# ---------------------------------------------------------------------------
# Ordinary vs Gemling quality
# ---------------------------------------------------------------------------

INVOKER_SKILLS = (
    "Shadow Assault",
    "Shade Dash",
    "Grim Bargain",
    "Eclipse",
    "Shroud",
    "Whispers of the Damned",
    "Unbound Avatar",
    "Sniper's Mark",
)
MAA_SKILLS = (
    "Worldcutter",
    "Cyclone",
    "Bloodied Blade",
    "Sand Scour",
    "Sandblast",
    "War Banner",
    "Infernal Cry",
    "Berserk",
    "Herald of Blood",
    "Rending Dash",
)


@pytest.mark.parametrize("skill", INVOKER_SKILLS + MAA_SKILLS)
def test_gemling_alt_quality_never_leaks_into_ordinary(skill):
    spec = m.SKILL_QUALITY_SPECS[skill]
    ordinary = m.get_skill_quality_effects(skill, 20)
    gemling = m.get_skill_quality_effects(skill, 20, gemling_quality=True)
    assert set(ordinary) == {s for s, _ in spec.quality_stats}
    alt_only = {s for s, _ in spec.alt_quality_stats} - {s for s, _ in spec.quality_stats}
    assert not (alt_only & set(ordinary))
    assert alt_only <= set(gemling)
    assert m.get_skill_quality_effects(skill, 0, gemling_quality=True) == {}


def test_quality_values_from_pob2_gem_data():
    stage = "world_cutter_damage_+%_final_per_additional_stage"
    extra_stages = m.WORLDCUTTER_MAX_STAGES - 1
    ordinary = 1 + m.WORLDCUTTER_DAMAGE_PER_ADDITIONAL_STAGE_PCT / 100 * extra_stages
    gem = m.get_skill_quality_effects("Worldcutter", 20, gemling_quality=True)[stage]
    gemling = 1 + (m.WORLDCUTTER_DAMAGE_PER_ADDITIONAL_STAGE_PCT + gem) / 100 * extra_stages
    assert (ordinary, gemling) == (4.0, 5.0)

    assert m.get_skill_quality_effects("Berserk", 20) == {"skill_base_rage_effect_+%_to_apply": 10}
    assert m.get_skill_quality_effects("Berserk", 20, gemling_quality=True)["berserk_maximum_rage_granted_+"] == 5

    drain = "eclipse_duration_until_darkness_drain_starts_ms"
    assert drain not in m.get_skill_quality_effects("Eclipse", 20)
    assert (
        m.ECLIPSE_BASE_DRAIN_DELAY_MS + m.get_skill_quality_effects("Eclipse", 20, gemling_quality=True)[drain] == 5000
    )

    assert (
        m.get_skill_quality_effects("Shade Dash", 20, gemling_quality=True)[
            "apply_X_stacks_of_critical_weakness_on_hit"
        ]
        == 1
    )
    assert (
        m.get_skill_quality_effects("Sand Scour", 20, gemling_quality=True)["sand_disk_base_number_of_disks_to_create"]
        == 1
    )
    assert (
        m.get_skill_quality_effects("Sniper's Mark", 20, gemling_quality=True)[
            "gem_quality_marked_enemy_damage_dealt_+%_final"
        ]
        == -10
    )
    assert m.get_skill_quality_effects("Grim Bargain", 20) == {
        "skill_buff_grants_skills_count_as_consuming_darkness_amount_+%": 5
    }
    assert m.SKILL_QUALITY_SPECS["Grim Bargain"].spirit_reservation_flat == 60


# ---------------------------------------------------------------------------
# Roll-realism policy
# ---------------------------------------------------------------------------


def _hotw(cold, light, cdb, aspd):
    return je.HeartOfTheWellJewel(
        "1",
        prefixes=(je.HeartOfTheWellModRoll("extra_cold", cold), je.HeartOfTheWellModRoll("extra_lightning", light)),
        suffixes=(je.HeartOfTheWellModRoll("crit_damage_bonus", cdb), je.HeartOfTheWellModRoll("attack_speed", aspd)),
    )


def test_unique_and_jewel_roll_realism():
    assert rp.validate_jewel_roll_realism(_hotw(15, 15, 12, 3), "chase")
    assert rp.validate_jewel_roll_realism(_hotw(13, 13, 10, 3), "chase") == []  # discrete 2-3% AS may hit 3
    assert rp.validate_jewel_roll_realism(_hotw(13, 13, 10, 3), "early")  # 0.67 > 0.55

    atd = je.AgainstTheDarknessJewel(
        "1",
        mods=(je.AgainstTheDarknessModRoll("small_cold_res", 4), je.AgainstTheDarknessModRoll("notable_extra_cold", 4)),
    )
    assert rp.validate_jewel_roll_realism(atd, "chase")
    atd_ok = je.AgainstTheDarknessJewel(
        "1",
        mods=(je.AgainstTheDarknessModRoll("small_cold_res", 3), je.AgainstTheDarknessModRoll("notable_extra_cold", 3)),
    )
    assert rp.validate_jewel_roll_realism(atd_ok, "chase") == []

    assert rp.validate_named_unique("Cloak of Flame", {"energy_shield": 50, "fire_res": 50}, "chase")
    assert rp.validate_named_unique("Cloak of Flame", {"energy_shield": 46, "fire_res": 44}, "chase") == []
    assert rp.validate_named_unique("Mageblood", {"duplicate_effect": 45, "charm_slots": 2}, "chase")
    assert rp.validate_named_unique("Mageblood", {"duplicate_effect": 40, "charm_slots": 2}, "chase") == []
    assert rp.validate_named_unique("Mageblood", {"duplicate_effect": 40, "charm_slots": 3}, "chase")
    assert (
        rp.validate_named_unique(
            "Mageblood", {"duplicate_effect": 40, "charm_slots": 3}, "chase", justified={"charm_slots"}
        )
        == []
    )


def test_time_lost_potency_and_prism_caps():
    def tl(pct):
        return je.TimeLostJewel(base_type="Emerald", socket_nid="1", small_effect_pct=pct)

    assert rp.validate_jewel_roll_realism(tl(24), "chase")
    assert rp.validate_jewel_roll_realism(tl(22), "chase") == []
    assert rp.validate_jewel_roll_realism(tl(22), "late")
    assert rp.validate_jewel_roll_realism(tl(20), "mid") == []

    def prism(lv):
        return je.PrismOfBeliefJewel(skill_name="Cyclone", level_bonus=lv, socket_nid="1")

    assert rp.validate_jewel_roll_realism(prism(3), "late")
    assert rp.validate_jewel_roll_realism(prism(3), "chase") == []
    assert rp.validate_jewel_roll_realism(prism(2), "early") == []


def test_rare_tier_density():
    assert rp.validate_rare_tier_density([1] * 6, "chase")
    assert rp.validate_rare_tier_density([1, 1, 2, 2, 2, 2], "chase") == []
    assert rp.validate_rare_tier_density([1, 2, 3], "mid")
    assert rp.validate_rare_tier_density([2, 2, 3], "mid") == []
    assert rp.validate_rare_tier_density([1, 2, 2, 3], "late")
    assert rp.validate_rare_item_policy(
        "late", slot="Ring1", item_name="Ring", explicit_lines=["+1"] * 6, affix_tiers=[2] * 6
    )
    assert rp.validate_rare_tier_density([2, 2, 2, 2, 2], "late") == []
    assert rp.validate_rare_tier_density([2, 2, 3], "early")
    assert rp.validate_rare_tier_density([2, 3, 3], "early") == []


def test_standard_rare_jewel_publishability_and_recomputed_roll_quality():
    four = je.StandardRareJewel(
        base_type="Sapphire",
        socket_nid="1",
        mods=(
            je.RareJewelMod("inc_es", 15.0, "prefix", 0.5),
            je.RareJewelMod("inc_ele", 10.0, "prefix", 0.5),
            je.RareJewelMod("inc_crit_dmg", 15.0, "suffix", 0.5),
            je.RareJewelMod("mana_regen_pct", 10.0, "suffix", 0.5),
        ),
    )
    errs = je.validate_standard_rare_jewel_publishability(four)
    assert any("ideal mods" in e for e in errs)

    wrong = je.StandardRareJewel(
        base_type="Sapphire", socket_nid="1", mods=(je.RareJewelMod("es_pct", 15.0, "prefix", 0.65),)
    )
    assert any("roll_quality" in e for e in rp.validate_jewel_roll_realism(wrong, "chase"))
    fixed = je.recompute_standard_rare_jewel(wrong)
    assert fixed.mods[0].roll_quality == pytest.approx(0.5)  # Shimmering (12-18)%
    assert rp.validate_jewel_roll_realism(fixed, "chase") == []
    assert je.compute_rare_mod_roll_quality("Ruby", "inc_sword", 12.0) == 1.0
    bogus = je.StandardRareJewel(
        base_type="Sapphire", socket_nid="1", mods=(je.RareJewelMod("crit_chance", 10.0, "suffix"),)
    )
    assert any("not in PoE2DB" in e for e in je.validate_standard_rare_jewel_poe2db(bogus))

    # StandardRareJewel must enforce tier roll-position caps, all-max rejection, and prefix/suffix split rules.
    maxed_sapphire = je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid="1",
            mods=(
                je.RareJewelMod("inc_es", 18.0, "prefix"),
                je.RareJewelMod("inc_crit_dmg", 18.0, "suffix"),
            ),
        )
    )
    errs_early = rp.validate_jewel_roll_realism(maxed_sapphire, "early")
    assert any("roll position" in e for e in errs_early)
    assert any("all-max" in e for e in errs_early)
    assert rp.validate_jewel_roll_realism(maxed_sapphire, "chase")  # all-max still rejected in Chase

    three_prefixes = je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid="1",
            mods=(
                je.RareJewelMod("inc_es", 15.0, "prefix"),
                je.RareJewelMod("inc_ele", 10.0, "prefix"),
                je.RareJewelMod("inc_cold", 10.0, "prefix"),
            ),
        )
    )
    assert any("illegal split 3P/0S" in e for e in je.validate_standard_rare_jewel_publishability(three_prefixes))
    assert any("illegal split 3P/0S" in e for e in rp.validate_jewel_roll_realism(three_prefixes, "chase"))
    fractured_3p = je.StandardRareJewel(
        base_type="Sapphire", socket_nid="1", mods=three_prefixes.mods, has_liquid_contempt_fracture=True
    )
    assert rp.validate_jewel_roll_realism(fractured_3p, "chase") == []

    # Decimal ranges must not be misclassified as 2-value rolls.
    dec_roll = rp.UniqueRoll("life_regen_after_flask", 1.5, 1.0, 1.5)
    assert dec_roll.possible_values == 6 and not dec_roll.is_two_value
    assert rp.validate_unique_rolls("Heart of the Well", [dec_roll], "chase")


# ---------------------------------------------------------------------------
# Shifted hit mitigation, enemy armour, cooldowns, pen, bleed/rage, pipeline
# ---------------------------------------------------------------------------


def test_shifted_hit_mitigation_and_max_hit():
    # 10,000 Phys with 50% Cloak of Flame shift -> 5,000 Phys + 5,000 Fire (pre-resistance).
    # 20,000 Armour + Rakiata 15% Armour->Ele (3,000 effective Fire Armour) + 75% Fire Res:
    #   Phys: 20,000 / (20,000 + 50,000) = 28.57% -> round = 29% DR -> 5,000 * 0.71 = 3,550
    #   Fire:  3,000 / (3,000 + 50,000)  =  5.66% -> round =  6% DR -> 5,000 * 0.25 * 0.94 = 1,175
    d = m.DefenceProfile(life=5000, armour=20000, armour_applies_to_ele_pct=15, fire_res=0.75)
    cloak = {"physical": {"fire": 0.50}}
    res = m.mitigate_shifted_hit(10_000, "physical", d, hit_conversions=cloak)
    assert res.routed == {"physical": pytest.approx(5000.0), "fire": pytest.approx(5000.0)}
    assert res.components["physical"].armour_dr == pytest.approx(0.29)
    assert res.components["fire"].armour_dr == pytest.approx(0.06)
    assert res.taken == pytest.approx(3550.0 + 1175.0)

    # Single-pass shift: Phys->Fire + Fire->Cold must NOT chain Phys into Cold.
    no_chain = m.mitigate_shifted_hit(
        10_000, "physical", d, hit_conversions={"physical": {"fire": 0.50}, "fire": {"cold": 1.0}}
    )
    assert "cold" not in no_chain.routed
    assert no_chain.taken == pytest.approx(res.taken)

    # No conversions matches `mitigate_hit` & `max_hit_taken`.
    assert m.mitigate_shifted_hit(5000, "fire", d).taken == pytest.approx(m.mitigate_hit(5000, "fire", d).taken)
    assert m.shifted_max_hit("fire", d) == pytest.approx(m.ele_max_hit(d, "fire"), rel=1e-6)

    # Shifted max hit brackets the exact pool boundary.
    mh = m.shifted_max_hit("physical", d, hit_conversions=cloak)
    assert m.mitigate_shifted_hit(mh * 0.999, "physical", d, hit_conversions=cloak).taken < 5000.0
    assert m.mitigate_shifted_hit(mh * 1.001, "physical", d, hit_conversions=cloak).taken >= 5000.0

    # Mixed Phys + Chaos with ES: Chaos consumes ES at 2x first (`CalcDefence.lua:585-620`).
    es_def = m.DefenceProfile(life=2000, energy_shield=2000, chaos_res=0.0)
    # 50% Phys + 50% Chaos of raw hit H: Chaos = 0.5H consumes 1.0H ES (max 2000 -> H=2000 exhausts all ES, 0 life).
    # For H=3000: Chaos=1500 uses 2000 ES (=1000 dmg absorbed) + 500 Life; Phys=1500 hits Life -> 2000 Life lost!
    assert m.shifted_max_hit("physical", es_def, hit_conversions={"physical": {"chaos": 0.50}}) == pytest.approx(
        3000.0, rel=1e-5
    )

    # 100% Phys->Chaos with CI -> immune -> math.inf.
    ci = m.DefenceProfile(life=1, energy_shield=5000, chaos_inoculation=True)
    assert m.shifted_max_hit("physical", ci, hit_conversions={"physical": {"chaos": 1.0}}) == math.inf


def test_server_tick_cooldown():
    assert m.SERVER_TICK_RATE == pytest.approx(1.0 / 0.033)
    assert m.server_tick_cooldown(0.0) == 0.0
    assert m.server_tick_cooldown(0.2) == pytest.approx(7 * 0.033)  # 0.231s (Data.lua:249 1/0.033 Hz)
    assert m.server_tick_cooldown(0.5) == pytest.approx(16 * 0.033)  # 0.528s
    assert m.server_tick_cooldown(1.0) == pytest.approx(31 * 0.033)  # 1.023s
    assert m.server_tick_cooldown(0.5, stored_uses=2) == pytest.approx(0.5)  # raw when stored_uses > 1
    with pytest.raises(ValueError):
        m.server_tick_cooldown(-0.1)
    with pytest.raises(ValueError):
        m.server_tick_cooldown(1.0, tick_rate=0.0)


def test_penetration_floor():
    assert m.effective_penetration_res(0.50, 0.20) == pytest.approx(0.30)
    assert m.effective_penetration_res(0.50, 0.75) == 0.0  # floored at 0
    assert m.effective_penetration_res(0.0, 0.30) == 0.0
    assert m.effective_penetration_res(-0.50, 0.30) == pytest.approx(-0.50)  # negative res untouched
    assert m.effective_penetration_res(0.50, -0.10) == pytest.approx(0.50)


def test_enemy_armour_reduction_and_fully_broken():
    assert m.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC == 0.25
    assert m.FULLY_BROKEN_ARMOUR_DURATION_S == 15.0
    assert m.enemy_armour_reduction(8063, 1000) == pytest.approx(8063 / (8063 + 10_000))
    assert m.enemy_armour_reduction(100_000, 100) == 0.75  # monster cap 0.75
    assert m.enemy_armour_reduction(8063, 1000, fully_broken=True) == 0.0
    assert m.enemy_armour_reduction(0, 1000, fully_broken=True) == 0.0
    # Negative armour (broken below 0) still yields negative DR (more damage taken) even with fully_broken=True.
    assert m.enemy_armour_reduction(-5000, 500, fully_broken=True) == pytest.approx(-0.50)
    assert m.enemy_armour_reduction(8063, 1000, rounded=True) == pytest.approx(0.45)


def test_bleed_and_rage_constants_and_effective_rage():
    assert m.BLEED_BASE_DPS_FRAC == 0.30
    assert m.BLEED_DURATION_MONSTER_S == 8.0
    assert m.BLEED_DURATION_PLAYER_S == 5.0
    assert m.BLEED_AGGRAVATED_MULT == 2.0
    assert (m.RAGE_BASE_MAX, m.RAGE_GAIN_ICD_S, m.RAGE_DECAY_DELAY_S, m.RAGE_DECAY_PER_S) == (30, 0.5, 4.0, 5.0)
    assert m.effective_rage(30, 1.0) == 30
    assert m.effective_rage(30, 1.15) == 34  # floor(34.5) = 34
    assert m.effective_rage(-5, 1.2) == 0


def test_unified_damage_pipeline():
    # 1. 100% Phys->Fire leaves 0 Phys for Phys-as-Extra-Lightning, while gain_from_all still gains from Fire.
    r1 = m.resolve_damage_pipeline(
        {"physical": 100.0},
        {"physical": 200.0},
        skill_conv={"physical": {"fire": 1.0}},
        gain_from_type={"physical": {"lightning": 0.50}},
        gain_from_all={"fire": 0.20},
        inc_by_type={"physical": 2.0, "fire": 1.0},  # +200% Phys must NOT scale Fire!
    )
    assert r1.post_conversion_min["physical"] == 0.0
    assert r1.post_conversion_min["fire"] == pytest.approx(100.0)
    assert r1.gained_min["lightning"] == 0.0  # 0 post-conv Phys -> 0 Phys-as-Extra-Lightning
    assert r1.gained_min["fire"] == pytest.approx(20.0)
    assert r1.min_by_type["fire"] == pytest.approx(120.0 * 2.0)  # only +100% Fire inc applies
    assert r1.max_by_type["fire"] == pytest.approx(240.0 * 2.0)

    # 2. Simultaneous global conversion applies to skill-converted damage, but never global->global chains.
    r2 = m.resolve_damage_pipeline(
        {"physical": 100.0},
        {"physical": 100.0},
        skill_conv={"physical": {"fire": 0.60}},
        global_conv={"physical": {"lightning": 0.50}, "fire": {"cold": 0.50}, "cold": {"chaos": 1.0}},
    )
    # 40% unconverted Phys -> 20% Phys + 20% Light; 60% skill Fire -> 30% Fire + 30% Cold (NO Cold->Chaos chain!)
    assert r2.post_conversion_min == {
        "physical": pytest.approx(20.0),
        "fire": pytest.approx(30.0),
        "cold": pytest.approx(30.0),
        "lightning": pytest.approx(20.0),
        "chaos": pytest.approx(0.0),
    }

    # 3. Heft `max_more_by_type={"physical": 1.30}` scales ONLY final max Physical, never leaking into gained Fire.
    r3 = m.resolve_damage_pipeline(
        {"physical": 100.0},
        {"physical": 200.0},
        gain_from_all={"fire": 0.50},
        max_more_by_type={"physical": 1.30},
    )
    assert r3.min_by_type["physical"] == pytest.approx(100.0)
    assert r3.max_by_type["physical"] == pytest.approx(260.0)  # 200 * 1.30
    assert r3.min_by_type["fire"] == pytest.approx(50.0)
    assert r3.max_by_type["fire"] == pytest.approx(100.0)  # untouched by Heft!

    # 4. Default `round_endpoints=True` matches `CalcOffence.lua:225-226` (`5 * 1.10 = 5.5 -> 6`), opt-out preserves float.
    r4_rounded = m.resolve_damage_pipeline({"physical": 5.0}, {"physical": 5.0}, global_inc=0.10)
    assert r4_rounded.min_by_type["physical"] == 6.0
    assert r4_rounded.max_by_type["physical"] == 6.0
    r4_raw = m.resolve_damage_pipeline({"physical": 5.0}, {"physical": 5.0}, global_inc=0.10, round_endpoints=False)
    assert r4_raw.min_by_type["physical"] == pytest.approx(5.5)
    assert r4_raw.max_by_type["physical"] == pytest.approx(5.5)


def test_effective_crit_expectation_enemy_self_crit_bonus():
    # Sniper's Mark (+0.92) added AFTER Inevitable lessCritBonus degradation (`CalcOffence.lua:4187-4202`).
    # p=0.50 -> less=-37% -> 1.33 * 0.63 = 0.8379; + 0.92 = 1.7579 -> round(..., 2) = 1.76 -> mult = 2.76.
    r = m.effective_crit_expectation(0.5, 1.0, 1.33, inevitable=True, enemy_self_crit_bonus=0.92)
    assert r.less_crit_bonus_pct == -37
    assert r.damage_multiplier == pytest.approx(2.76)

    # Non-inevitable: c=0.5, cdb=1.0, enemy_self_crit_bonus=0.50 -> crit_mult=2.50 -> 0.5 + 0.5*2.50 = 1.75.
    r_std = m.effective_crit_expectation(0.5, 1.0, 1.0, enemy_self_crit_bonus=0.50)
    assert r_std.damage_multiplier == pytest.approx(1.75)


def test_host_spirit_reservation_invalid_input_guards():
    with pytest.raises(ValueError, match="inc_eff"):
        m.host_spirit_reservation(30, inc_eff=-100.0)
    with pytest.raises(ValueError, match="inc_eff"):
        m.host_spirit_reservation(30, inc_eff=-120.0)
    with pytest.raises(ValueError, match="more_eff"):
        m.host_spirit_reservation(30, more_eff=0.0)
    with pytest.raises(ValueError, match="more_eff"):
        m.host_spirit_reservation(30, more_eff=-1.0)


def test_hinekoras_sight_roll_ranges_match_poe2db_1_0():
    # `data/poe2db_1.0/Hinekoras_Sight.txt:52-77`: (5-7) all attributes, (500-1000) accuracy, (500-1000) evasion.
    assert rp.UNIQUE_ROLL_RANGES["Hinekora's Sight"] == {
        "all_attributes": (5.0, 7.0),
        "accuracy": (500.0, 1000.0),
        "evasion": (500.0, 1000.0),
    }
    assert (
        rp.validate_named_unique("Hinekora's Sight", {"all_attributes": 6, "accuracy": 850, "evasion": 800}, "late")
        == []
    )
    assert rp.validate_named_unique(
        "Hinekora's Sight", {"all_attributes": 7, "accuracy": 1000, "evasion": 1000}, "chase"
    )
