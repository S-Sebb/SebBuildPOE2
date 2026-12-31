"""Tests for Wave 21 Batch 2 Worker 1/2: sim.py physics, EHP/objective calibration, new skills/supports/uniques/jewels."""

from __future__ import annotations

import dataclasses
from unittest.mock import patch

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim, specs


def _make_weapon(
    name: str = "Test Blade",
    base: str = "Greatsword",
    *,
    phys_min: float = 100.0,
    phys_max: float = 200.0,
    crit: float = 8.0,
    aps: float = 1.4,
    slot: str = "Weapon1",
    rarity: str = "Rare",
    is_corrupted: bool = False,
    augments: list[str] | None = None,
    global_stats: dict[str, float] | None = None,
) -> im.LiteralItem:
    return im.LiteralItem(
        slot=slot,
        name=name,
        base_name=base,
        rarity=rarity,
        ilvl=82,
        quality=0,
        computed_local={
            "phys_min": phys_min,
            "phys_max": phys_max,
            "crit": crit,
            "aps": aps,
        },
        computed_global=dict(global_stats or {}),
        is_corrupted=is_corrupted,
        corrupted=is_corrupted,
        augments=list(augments or ()),
    )


def _make_state(
    *,
    build_id: str = "maa_sword",
    tier: str = "late",
    items: dict[str, im.LiteralItem] | None = None,
    skills: tuple[sim.EquippedSkill, ...] = (),
    shared_nodes: tuple[str, ...] = (),
    asc_nodes: tuple[str, ...] = (),
    asc_id: str = "",
    asc_choices: dict[str, object] | None = None,
    jewels: dict[str, je.Jewel] | None = None,
) -> sim.BuildState:
    spec = specs.get_build_spec(build_id)
    stage = next(st for st in spec.stages if st.tier == tier)
    return sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id=asc_id or spec.allowed_ascendancies[0],
        asc_nodes=asc_nodes,
        asc_choices=dict(asc_choices or {}),
        shared_nodes=shared_nodes,
        items=dict(items if items is not None else {"Weapon1": _make_weapon()}),
        skills=skills or (sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, role="boss"),),
        jewels=dict(jewels or {}),
    )


# ---------------------------------------------------------------------------
# 1. PoB2 EHP parity (no Karui Guard or conditional Fortified Flask MoM)
# ---------------------------------------------------------------------------


def test_pob2_ehp_excludes_karui_guard_and_fortified_flask_mom() -> None:
    mf = im.LiteralItem(
        slot="ManaFlask1",
        name="Ultimate Mana Flask",
        base_name="Ultimate Mana Flask",
        rarity="Magic",
        ilvl=82,
        quality=20,
    )
    st_base = _make_state(items={"Weapon1": _make_weapon(), "ManaFlask1": mf})
    ws_base = sim.resolve_character_stats(st_base, 2)
    ws_base = dataclasses.replace(ws_base, max_life=2000.0, max_mana=1000.0, max_es=0.0)
    dsum_base = sim._compute_defense_for_ws(st_base, ws_base)
    ehp_base = sim._estimate_pob2_total_ehp(dsum_base, ws_base, is_campaign=False, state=st_base)

    # Karui Artefacts temporary 4s guard must NOT inflate _estimate_pob2_total_ehp
    ws_guard = dataclasses.replace(ws_base, mana_flask_guard_amt=800.0)
    dsum_guard = sim._compute_defense_for_ws(st_base, ws_guard)
    ehp_guard = sim._estimate_pob2_total_ehp(dsum_guard, ws_guard, is_campaign=False, state=st_base)
    assert ws_guard.mana_flask_guard_amt == 800.0
    assert ehp_guard == pytest.approx(ehp_base, rel=1e-9)

    # Conditional fortified_flask_mom_pct must NOT inflate _estimate_pob2_total_ehp
    ts_ff = dict(ws_base.tree_stats)
    ts_ff["fortified_flask_mom_pct"] = 30.0
    ws_ff = dataclasses.replace(ws_base, tree_stats=ts_ff)
    dsum_ff = sim._compute_defense_for_ws(st_base, ws_ff)
    assert dsum_ff.mom_effective_life > dsum_base.mom_effective_life  # kept for combat defense summary
    ehp_ff = sim._estimate_pob2_total_ehp(dsum_ff, ws_ff, is_campaign=False, state=st_base)
    assert ehp_ff == pytest.approx(ehp_base, rel=1e-9)


# ---------------------------------------------------------------------------
# 2. Objective calibration: playfeel cap + chaos_res_pen slope/target
# ---------------------------------------------------------------------------


def test_objective_playfeel_cap_and_chaos_res_pen() -> None:
    st_late = _make_state(tier="late")
    stg_late = dataclasses.replace(st_late.stage, min_fun_criteria=2, min_pob_ehp=0.0, target_pob_ehp=14000.0)
    st_late = dataclasses.replace(st_late, stage=stg_late)

    # Extra criteria above min_fun_criteria give 0.0 extra objective bonus
    with (
        patch.object(sim, "_estimate_pob2_total_ehp", return_value=14000.0),
        patch.object(sim, "_evaluate_fun_and_flashy", return_value=(50.0, 2, 0.0, (), ())),
    ):
        obj_2 = sim.evaluate_build_state(st_late, relax_attrs=True).objective
    with (
        patch.object(sim, "_estimate_pob2_total_ehp", return_value=14000.0),
        patch.object(sim, "_evaluate_fun_and_flashy", return_value=(50.0, 5, 0.0, (), ())),
    ):
        obj_5 = sim.evaluate_build_state(st_late, relax_attrs=True).objective
    assert obj_5 == pytest.approx(obj_2, abs=1e-9)

    # fun_score tie-breaker slope is 0.0005 (from 0 to 100 -> +0.05)
    with (
        patch.object(sim, "_estimate_pob2_total_ehp", return_value=14000.0),
        patch.object(sim, "_evaluate_fun_and_flashy", return_value=(0.0, 2, 0.0, (), ())),
    ):
        obj_f0 = sim.evaluate_build_state(st_late, relax_attrs=True).objective
    with (
        patch.object(sim, "_estimate_pob2_total_ehp", return_value=14000.0),
        patch.object(sim, "_evaluate_fun_and_flashy", return_value=(100.0, 2, 0.0, (), ())),
    ):
        obj_f100 = sim.evaluate_build_state(st_late, relax_attrs=True).objective
    assert (obj_f100 - obj_f0) == pytest.approx(0.05, abs=1e-6)

    # chaos_res_pen slope 0.003, target 60.0 Chase (50.0 -> 60.0 saves 0.03, 60.0 -> 75.0 saves 0.0)
    st_chase = _make_state(tier="chase")
    stg_chase = dataclasses.replace(st_chase.stage, min_pob_ehp=0.0, target_pob_ehp=17500.0)
    st_chase = dataclasses.replace(st_chase, stage=stg_chase)

    def _obj_at_chaos(ch_val: float) -> float:
        w = _make_weapon(global_stats={"chaos_res": ch_val})
        s = dataclasses.replace(st_chase, items={"Weapon1": w})
        with patch.object(sim, "_estimate_pob2_total_ehp", return_value=17500.0):
            return sim.evaluate_build_state(s, relax_attrs=True).objective

    assert (_obj_at_chaos(60.0) - _obj_at_chaos(50.0)) == pytest.approx(0.03, abs=0.002)
    assert (_obj_at_chaos(75.0) - _obj_at_chaos(60.0)) == pytest.approx(0.0, abs=0.002)


# ---------------------------------------------------------------------------
# 3. Combat inflation fixes: Herald of Ash, Defy II, Charge Regulation, Silas' Hunger
# ---------------------------------------------------------------------------


def test_herald_of_ash_single_hit_overkill_and_overlap() -> None:
    st = _make_state(
        skills=(
            sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, role="clear"),
            sim.EquippedSkill("Herald of Ash", gem_lv=20, quality=0, role="utility"),
        )
    )
    ws = sim.resolve_character_stats(st, 1)
    monster = mech.monster_stats(82, "pinnacle")
    s = sim._select_timeline_skills(st, ws, monster, "clear", 16.0, None)
    assert s is not None
    # Simulate a multi-hit combo where total dmg = 50000, single hit = 10000, mob_hp = 5000 -> overkill=45000
    s["mob_hp"] = 5000.0
    sim._step_herald_effects(s, 50000.0, 0.0, 0.2, 5, single_hit_dmg=10000.0)
    cs = s["combat_sess"]
    cs.query_at(s["t"])
    ign_dps = cs.active_ignite_dps
    # Expected: 0.35 * 0.20 * 0.49 * min(45000, 10000) * (1 - monster.fire_res) = 171.5 on pinnacle (50% Fire Res)
    assert ign_dps == pytest.approx(0.35 * 0.20 * 0.49 * 10000.0 * (1.0 - monster.fire_res), rel=1e-4)


def test_defy_ii_clear_no_free_waiver_and_partial_lucky() -> None:
    skills = (sim.EquippedSkill("Cyclone", gem_lv=20, quality=20, supports=("Defy II",), role="clear"),)
    st_no_cc = _make_state(skills=skills)
    ws_no_cc = dataclasses.replace(
        sim.resolve_character_stats(st_no_cc, 1), max_mana=40.0, mana_regen_s=1.0, mana_leech_pct=0.0
    )
    rep_clr, _ = sim.simulate_timeline(st_no_cc, ws_no_cc, "clear")
    assert rep_clr.mana_waived_while_surrounded is False

    # Lucky hit blending with use_clear_defy_lucky_prob=True is exactly 0.60 * avg + 0.40 * lucky
    monster = mech.monster_stats(82, "pinnacle")
    eq_plain = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0)
    eq_defy = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, supports=("Defy I",))
    tpl_p = sim._build_skill_hit_template(ws_no_cc, eq_plain, context="clear")
    tpl_d = sim._build_skill_hit_template(ws_no_cc, eq_defy, context="clear")
    h_avg = sim._evaluate_template_hit(tpl_p, ws_no_cc, eq_plain, monster, context="clear", surrounded=True)
    h_full = sim._evaluate_template_hit(
        tpl_d, ws_no_cc, eq_defy, monster, context="clear", surrounded=True, use_clear_defy_lucky_prob=False
    )
    h_part = sim._evaluate_template_hit(
        tpl_d, ws_no_cc, eq_defy, monster, context="clear", surrounded=True, use_clear_defy_lucky_prob=True
    )
    assert h_part.pre_phys == pytest.approx(0.60 * h_avg.pre_phys + 0.40 * h_full.pre_phys, rel=1e-6)


def test_charge_regulation_q20_drain_interval() -> None:
    st_q0 = _make_state(
        skills=(
            sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, role="boss"),
            sim.EquippedSkill("Charge Regulation", gem_lv=20, quality=0, role="utility"),
        )
    )
    st_q20 = _make_state(
        skills=(
            sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, role="boss"),
            sim.EquippedSkill("Charge Regulation", gem_lv=20, quality=20, role="utility"),
        )
    )
    m = mech.monster_stats(82, "pinnacle")
    s0 = sim._select_timeline_skills(st_q0, sim.resolve_character_stats(st_q0, 2), m, "boss", 48.0, None)
    s20 = sim._select_timeline_skills(st_q20, sim.resolve_character_stats(st_q20, 2), m, "boss", 48.0, None)
    assert s0 is not None and s20 is not None
    assert s0["cr_interval_s"] == pytest.approx(10.0, abs=1e-6)
    assert s20["cr_interval_s"] == pytest.approx(12.4, abs=1e-6)
    assert s20["next_cr_t"] == pytest.approx(12.4, abs=1e-6)


def test_determination_does_not_double_dip_silas_hunger() -> None:
    # Build with Weapon Mastery: Determination (46444) and a Strike skill with Silas' Hunger
    st_silas = _make_state(
        asc_nodes=(sim.NODE_MASTERY_DETERMINATION,),
        skills=(sim.EquippedSkill("Haemorrhage", gem_lv=20, quality=0, supports=("Silas' Hunger",), role="boss"),),
    )
    st_plain = _make_state(
        asc_nodes=(),
        skills=(sim.EquippedSkill("Haemorrhage", gem_lv=20, quality=0, supports=("Silas' Hunger",), role="boss"),),
    )
    ws_det = sim.resolve_character_stats(st_silas, 2)
    ws_no = sim.resolve_character_stats(st_plain, 2)
    assert ws_det.vampiric_strikes_cd_s == pytest.approx(6.0)
    rep_det, hit_det = sim.simulate_timeline(st_silas, ws_det, "boss")
    rep_no, hit_no = sim.simulate_timeline(st_plain, ws_no, "boss")
    assert hit_det is not None and hit_no is not None
    # Because Silas' Hunger already Vampirically Boosts the skill, Determination must NOT stack a second 1.30x!
    assert rep_det.dps == pytest.approx(rep_no.dps, rel=1e-4)


# ---------------------------------------------------------------------------
# 4. New Stat Keys, Corrupted/Rune/Idol Scaling, Jewels, Runic Meridians
# ---------------------------------------------------------------------------


def test_new_stat_keys_and_corrupted_rune_idol_scaling() -> None:
    w_corr = _make_weapon(
        is_corrupted=True,
        augments=["Iron Rune (Weapon)", "Desert Rune (Weapon)", "Idol of Thruldana (Weapon)"],
        global_stats={
            "inc_attack_dmg_vs_rare_unique": 40.0,
            "ele_pen_all": 15.0,
            "fire_pen": 10.0,
            "cold_pen": 12.0,
            "light_pen": 8.0,
            "strike_gem_lv": 3.0,
            "inc_skill_speed_per_corrupted": 4.0,
            "inc_spirit_per_corrupted": 5.0,
            "chaos_res_per_corrupted": 6.0,
            "extra_random_ele_per_rune": 6.0,
            "spirit_per_idol": 15.0,
            "cursed_enemies_inc_dmg_taken": 20.0,
        },
    )
    helm_corr = im.LiteralItem(
        slot="Helm1",
        name="Test Helm",
        base_name="Imperial Greathelm",
        rarity="Rare",
        ilvl=82,
        quality=0,
        is_corrupted=True,
        corrupted=True,
        augments=["Iron Rune (Armour)"],
    )
    st = _make_state(
        items={"Weapon1": w_corr, "Helm1": helm_corr},
        asc_nodes=(sim.NODE_RUNIC_MERIDIANS,),
        skills=(
            sim.EquippedSkill("Haemorrhage", gem_lv=18, quality=0, role="boss"),
            sim.EquippedSkill("Vulnerability", gem_lv=18, quality=0, role="utility"),
        ),
    )
    ws = sim.resolve_character_stats(st, 2)
    assert ws.corrupted_item_count == 2
    assert ws.socketed_rune_count == 3
    assert ws.socketed_idol_count == 1
    assert ws.extra_rune_sockets == 5
    assert ws.gear_stats["skill_speed"] == pytest.approx(8.0)
    assert ws.gear_stats["spirit_pct"] == pytest.approx(10.0)
    assert ws.gear_stats["chaos_res"] == pytest.approx(12.0)
    # 3 runes * 6% = 18% total split 1/3 each = 6% fire/cold/light
    assert ws.gear_stats["extra_fire"] == pytest.approx(6.0)
    assert ws.gear_stats["extra_cold"] == pytest.approx(6.0)
    assert ws.gear_stats["extra_light"] == pytest.approx(6.0)
    # Spirit ledger receives +15 spirit_per_idol
    sp_ledger = sim._compute_spirit_for_ws(st, ws)
    assert sp_ledger.equipment_spirit_effective >= 15.0
    # strike_gem_lv applies to Strike (Haemorrhage), NOT non-Strike (Vulnerability)
    assert sim._effective_gem_lv(st.skills[0], cat.load_skill_spec("Haemorrhage"), ws) == 21
    assert sim._effective_gem_lv(st.skills[1], cat.load_skill_spec("Vulnerability"), ws) == 18
    # Pen + inc_attack_dmg_vs_rare_unique + cursed_enemies_inc_dmg_taken
    tpl_b = sim._build_skill_hit_template(ws, st.skills[0], context="boss")
    tpl_e = sim._build_skill_hit_template(ws, st.skills[0], context="expedition")
    tpl_c = sim._build_skill_hit_template(ws, st.skills[0], context="clear")
    assert tpl_b.pen_e == pytest.approx(0.15)
    assert tpl_b.pen_fire == pytest.approx(0.10)
    assert tpl_b.pen_cold == pytest.approx(0.12)
    assert tpl_b.pen_light == pytest.approx(0.08)
    assert tpl_b.base_g_inc == pytest.approx(tpl_c.base_g_inc + 0.40, abs=1e-6)
    assert tpl_e.base_g_inc == pytest.approx(tpl_c.base_g_inc + 0.40, abs=1e-6)
    # Cursed bonus applies only when enemy_cursed=True
    m = mech.monster_stats(82, "pinnacle")
    h_nc = sim._evaluate_template_hit(tpl_b, ws, st.skills[0], m, context="boss", enemy_cursed=False)
    h_c = sim._evaluate_template_hit(tpl_b, ws, st.skills[0], m, context="boss", enemy_cursed=True)
    assert h_c.total_post_mit == pytest.approx(h_nc.total_post_mit * 1.20, rel=1e-5)


def test_grand_spectrum_and_the_adorned_in_sim() -> None:
    gs1 = je.GrandSpectrumJewel(variant="ruby", socket_nid="s1")
    gs2 = je.GrandSpectrumJewel(variant="sapphire", socket_nid="s2")
    adorned_magic = je.TheAdornedJewel(effect_pct=100.0, socket_nid="s3")  # 2.0x magic only
    adorned_cult = je.TheAdornedJewel(
        effect_pct=100.0,
        rare_effect_pct=20.0,
        is_cultivated=True,
        cultivated_penalty_key="reduced_global_phys_dmg",
        cultivated_penalty_value=10.0,
        socket_nid="s3",
    )  # 1.2x rare only + -10% inc_phys
    cmagic = je.StandardRareJewel(
        base_type="Ruby",
        mods=(je.RareJewelMod("inc_attack", 10.0, "prefix"),),
        socket_nid="s4",
        is_corrupted=True,
        corrupt_implicit=je.CorruptImplicit("fire_res", 5.0),
    )
    rare3 = je.StandardRareJewel(
        base_type="Ruby",
        mods=(
            je.RareJewelMod("inc_attack", 10.0, "prefix"),
            je.RareJewelMod("inc_phys", 10.0, "prefix"),
            je.RareJewelMod("attack_speed", 4.0, "suffix"),
        ),
        socket_nid="s5",
        is_corrupted=True,
    )
    st_m = _make_state(jewels={"s1": gs1, "s2": gs2, "s3": adorned_magic, "s4": cmagic, "s5": rare3})
    ws_m = sim.resolve_character_stats(st_m, 1)
    # 2 Grand Spectrums: ruby = 2%*2 = 4% life_pct, sapphire = 6%*2 = 12% all_ele_res
    assert ws_m.tree_stats.get("life_pct", 0.0) == pytest.approx(4.0)
    assert ws_m.tree_stats.get("all_ele_res", 0.0) == pytest.approx(12.0)
    # Base Adorned doubles Corrupted Magic (10*2=20 inc_attack, 5*2=10 fire_res) and does NOT boost Corrupted Rare (10*1=10)
    assert ws_m.tree_stats.get("inc_attack", 0.0) == pytest.approx(30.0)
    assert ws_m.tree_stats.get("fire_res", 0.0) == pytest.approx(10.0)

    # Cultivated Adorned boosts Corrupted Rare (10*1.2=12 inc_attack, 10*1.2=12 inc_phys) + penalty (-10 inc_phys), NOT Magic
    st_c = _make_state(jewels={"s1": gs1, "s2": gs2, "s3": adorned_cult, "s4": cmagic, "s5": rare3})
    ws_c = sim.resolve_character_stats(st_c, 1)
    assert ws_c.tree_stats.get("inc_attack", 0.0) == pytest.approx(22.0)  # 10 (magic) + 12 (rare)
    assert ws_c.tree_stats.get("fire_res", 0.0) == pytest.approx(5.0)  # 5 * 1.0 (magic unboosted)
    assert ws_c.tree_stats.get("inc_phys", 0.0) == pytest.approx(2.0)  # 12 (rare) - 10 (cultivated penalty)


# ---------------------------------------------------------------------------
# 5. New Uniques: Fall of the Axe, Bursting Decay, Svalinn, Chernobog, Agnar, Sable, Makoto, Sine Aequo, Greentusk
# ---------------------------------------------------------------------------


def test_wave21_uniques_in_sim() -> None:
    # The Fall of the Axe (onslaught_charm)
    st_axe = _make_state(items={"Weapon1": _make_weapon(global_stats={"onslaught_charm": 1.0})})
    st_plain = _make_state()
    ws_axe_1 = sim.resolve_character_stats(st_axe, 1)
    ws_plain_1 = sim.resolve_character_stats(st_plain, 1)
    assert ws_axe_1.onslaught_charm_active is True
    assert ws_axe_1.move_speed_pct == pytest.approx(ws_plain_1.move_speed_pct + 8.0, abs=1e-4)
    tpl_axe_b = sim._build_skill_hit_template(ws_axe_1, st_axe.skills[0], context="boss")
    tpl_plain_b = sim._build_skill_hit_template(ws_plain_1, st_plain.skills[0], context="boss")
    # Conservatively gated to 0% boss uptime (Slow-triggered charm); clear keeps 0.80 uptime (+16% speed).
    assert tpl_axe_b.base_inc_spd == pytest.approx(tpl_plain_b.base_inc_spd, abs=1e-6)
    tpl_axe_c = sim._build_skill_hit_template(ws_axe_1, st_axe.skills[0], context="clear")
    tpl_plain_c = sim._build_skill_hit_template(ws_plain_1, st_plain.skills[0], context="clear")
    assert tpl_axe_c.base_inc_spd == pytest.approx(tpl_plain_c.base_inc_spd + 0.16, abs=1e-6)

    # Bursting Decay (added_phys_pct_max_life)
    st_bd = _make_state(items={"Weapon1": _make_weapon(global_stats={"added_phys_pct_max_life": 3.0})})
    ws_bd = sim.resolve_character_stats(st_bd, 2)
    tpl_bd = sim._build_skill_hit_template(ws_bd, st_bd.skills[0], context="boss")
    tpl_pl = sim._build_skill_hit_template(ws_plain_1, st_plain.skills[0], context="boss")
    assert tpl_bd.b_min[0] > tpl_pl.b_min[0]

    # Svalinn (lucky_block & block_dmg_taken_pct) vs normal shield
    sh_plain = im.LiteralItem(
        slot="Offhand1",
        name="Plain Shield",
        base_name="Blacksteel Tower Shield",
        rarity="Rare",
        ilvl=82,
        quality=0,
        computed_local={"block": 40.0},
    )
    sh_sv = im.LiteralItem(
        slot="Offhand1",
        name="Svalinn",
        base_name="Blacksteel Tower Shield",
        rarity="Unique",
        ilvl=82,
        quality=0,
        computed_local={"block": 40.0},
        computed_global={"lucky_block": 1.0, "block_dmg_taken_pct": 10.0},
    )
    st_sh = _make_state(items={"Weapon1": _make_weapon(base="Temporal Blade"), "Offhand1": sh_plain})
    st_sv = _make_state(items={"Weapon1": _make_weapon(base="Temporal Blade"), "Offhand1": sh_sv})
    ws_sh, ws_sv = sim.resolve_character_stats(st_sh, 1), sim.resolve_character_stats(st_sv, 1)
    ehp_sh = sim._estimate_pob2_total_ehp(sim._compute_defense_for_ws(st_sh, ws_sh), ws_sh, is_campaign=False)
    ehp_sv = sim._estimate_pob2_total_ehp(sim._compute_defense_for_ws(st_sv, ws_sv), ws_sv, is_campaign=False)
    # Lucky 40% = 64% block * 0.90 prevented = 57.6% DR vs plain 40% DR -> strictly higher EHP
    assert ehp_sv > ehp_sh

    # Chernobog's Pillar (fire_extra_per_block_pct)
    sh_ch = im.LiteralItem(
        slot="Offhand1",
        name="Chernobog's Pillar",
        base_name="Blacksteel Tower Shield",
        rarity="Unique",
        ilvl=82,
        quality=0,
        computed_local={"block": 50.0},
        computed_global={"fire_extra_per_block_pct": 1.0},
    )
    st_ch = _make_state(items={"Weapon1": _make_weapon(base="Temporal Blade"), "Offhand1": sh_ch})
    ws_ch = sim.resolve_character_stats(st_ch, 1)
    tpl_ch = sim._build_skill_hit_template(ws_ch, st_ch.skills[0], context="boss")
    assert tpl_ch.gain_all[2] == pytest.approx(0.50, abs=1e-4)

    # Agnar (cold_pen_vs_frozen)
    st_ag = _make_state(items={"Weapon1": _make_weapon(global_stats={"cold_pen_vs_frozen": 50.0, "extra_cold": 100.0})})
    ws_ag = sim.resolve_character_stats(st_ag, 2)
    tpl_ag = sim._build_skill_hit_template(ws_ag, st_ag.skills[0], context="boss")
    m = mech.monster_stats(82, "pinnacle")
    h_nf = sim._evaluate_template_hit(tpl_ag, ws_ag, st_ag.skills[0], m, context="boss", enemy_frozen=False)
    h_fr = sim._evaluate_template_hit(tpl_ag, ws_ag, st_ag.skills[0], m, context="boss", enemy_frozen=True)
    assert h_fr.post_cold > h_nf.post_cold

    # Sable Edge (bleed_faster_pct + inc_as_while_leeching)
    st_se = _make_state(
        items={
            "Weapon1": _make_weapon(
                global_stats={"bleed_faster_pct": 100.0, "inc_as_while_leeching": 25.0, "phys_life_leech": 2.0}
            )
        }
    )
    ws_se = sim.resolve_character_stats(st_se, 2)
    assert ws_se.bleed_faster_pct == pytest.approx(100.0)
    tpl_se = sim._build_skill_hit_template(ws_se, st_se.skills[0], context="boss")
    assert tpl_se.base_inc_spd > tpl_plain_b.base_inc_spd

    # Makoto (phys_to_chaos_pct: 73% Phys->Chaos)
    st_mk = _make_state(items={"Weapon1": _make_weapon(global_stats={"phys_to_chaos_pct": 73.0})})
    ws_mk = sim.resolve_character_stats(st_mk, 2)
    h_mk = sim.evaluate_skill_hit(ws_mk, st_mk.skills[0], m, context="boss")
    assert h_mk.pre_chaos > 0.0 and h_mk.pre_phys > 0.0
    assert h_mk.pre_chaos / (h_mk.pre_chaos + h_mk.pre_phys) == pytest.approx(0.73, abs=0.02)

    # Sine Aequo (inc_dmg_vs_immobilised)
    st_sa = _make_state(items={"Weapon1": _make_weapon(global_stats={"inc_dmg_vs_immobilised": 40.0})})
    ws_sa = sim.resolve_character_stats(st_sa, 2)
    tpl_sa = sim._build_skill_hit_template(ws_sa, st_sa.skills[0], context="boss")
    h_no_im = sim._evaluate_template_hit(tpl_sa, ws_sa, st_sa.skills[0], m, context="boss", enemy_frozen=False)
    h_im = sim._evaluate_template_hit(tpl_sa, ws_sa, st_sa.skills[0], m, context="boss", enemy_frozen=True)
    assert h_im.pre_phys > h_no_im.pre_phys


def test_greentusk_engage_ws3_parry_grants_3_frenzy_at_lv16() -> None:
    gt_mh = im.LiteralItem(
        slot="Weapon3",
        name="Greentusk",
        base_name="Temporal Blade",
        rarity="Unique",
        ilvl=82,
        quality=0,
        computed_global={"greentusk_keeps_parried": 1.0},
    )
    gt_oh = im.LiteralItem(
        slot="Offhand3",
        name="Greentusk",
        base_name="Temporal Blade",
        rarity="Unique",
        ilvl=82,
        quality=0,
        computed_global={"greentusk_parry_engage": 1.0},
    )
    st = _make_state(
        items={
            "Weapon1": _make_weapon(base="Temporal Blade"),
            "Weapon3": gt_mh,
            "Offhand3": gt_oh,
        },
        skills=(
            sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, role="boss", weapon_sets=frozenset({1, 2})),
            sim.EquippedSkill("Engage", gem_lv=20, quality=0, role="utility", weapon_sets=frozenset({3})),
        ),
    )
    ws2 = sim.resolve_character_stats(st, 2)
    ws3 = sim.resolve_character_stats(st, 3)
    assert ws3.greentusk_parry_engage is True
    m = mech.monster_stats(82, "pinnacle")
    s = sim._select_timeline_skills(st, ws2, m, "boss", 48.0, ws3)
    assert s is not None
    sim._step_utility_casts(s, 0)
    assert s["ws3_engage_parried"] is True
    assert s["frenzy"] == 3
    assert s["parried_until"] > 0.0


# ---------------------------------------------------------------------------
# 6. Curses, Blasphemy, CoC/CoEA, Assassin's Mark, Eclipse, Archon of Chayula
# ---------------------------------------------------------------------------


def test_curses_blasphemy_original_sin_and_assassins_mark() -> None:
    # Vulnerability lowers monster armour
    st_vuln = _make_state(
        skills=(
            sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, role="boss"),
            sim.EquippedSkill("Vulnerability", gem_lv=20, quality=0, role="utility"),
            sim.EquippedSkill("Blasphemy", gem_lv=20, quality=0, role="utility"),
        )
    )
    ws_v = sim.resolve_character_stats(st_vuln, 2)
    sp_v = sim._compute_spirit_for_ws(st_vuln, ws_v)
    assert sp_v.total_reserved == 60
    rep_v, _ = sim.simulate_timeline(st_vuln, ws_v, "boss")

    st_base = _make_state()
    rep_b, _ = sim.simulate_timeline(st_base, sim.resolve_character_stats(st_base, 2), "boss")
    assert rep_v.dps > rep_b.dps

    # Whispers of Doom grants +1 curse limit
    st_wod = _make_state(asc_nodes=(), shared_nodes=(sim.NODE_WHISPERS_OF_DOOM,))
    ws_wod = sim.resolve_character_stats(st_wod, 2)
    assert ws_wod.extra_curse_limit == 1

    # Despair under Original Sin (ele_to_chaos_100) still has enemy chaos_res == 0.0
    st_os = _make_state(items={"Weapon1": _make_weapon(global_stats={"ele_to_chaos_100": 1.0, "extra_fire": 100.0})})
    ws_os = sim.resolve_character_stats(st_os, 2)
    tpl_os = sim._build_skill_hit_template(ws_os, st_os.skills[0], context="boss")
    m = mech.monster_stats(82, "pinnacle")
    h_os_no_d = sim._evaluate_template_hit(tpl_os, ws_os, st_os.skills[0], m, context="boss", enemy_chaos_res_delta=0.0)
    h_os_d = sim._evaluate_template_hit(tpl_os, ws_os, st_os.skills[0], m, context="boss", enemy_chaos_res_delta=-24.5)
    assert h_os_d.post_chaos == pytest.approx(h_os_no_d.post_chaos, rel=1e-9)

    # Assassin's Mark grants 10 Critical Weakness stacks (+flat crit); Eye of Winter grants 0
    assert cat.load_skill_spec("Eye of Winter").grants_critical_weakness_stacks == 0
    assert cat.load_skill_spec("Assassin's Mark").grants_critical_weakness_stacks == 10
    tpl_b = sim._build_skill_hit_template(sim.resolve_character_stats(st_base, 2), st_base.skills[0], context="boss")
    h_no_cw = sim._evaluate_template_hit(
        tpl_b, sim.resolve_character_stats(st_base, 2), st_base.skills[0], m, context="boss", crit_weakness_stacks=0.0
    )
    h_cw = sim._evaluate_template_hit(
        tpl_b,
        sim.resolve_character_stats(st_base, 2),
        st_base.skills[0],
        m,
        context="boss",
        crit_weakness_stacks=10.0,
        crit_weakness_mag_mult=1.44,
    )
    assert h_cw.crit_chance > h_no_cw.crit_chance

    # CoC removes manual cast time and reserves 100 Spirit
    st_coc = _make_state(
        skills=(
            sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, role="boss"),
            sim.EquippedSkill("Vulnerability", gem_lv=20, quality=0, role="utility"),
            sim.EquippedSkill("Cast on Critical", gem_lv=20, quality=0, role="utility"),
        )
    )
    ws_coc = sim.resolve_character_stats(st_coc, 2)
    assert sim._compute_spirit_for_ws(st_coc, ws_coc).total_reserved == 100
    s_coc = sim._select_timeline_skills(st_coc, ws_coc, m, "boss", 48.0, None)
    assert s_coc is not None and s_coc["curse_entries"][0]["is_triggered"] is True
    assert s_coc["curse_entries"][0]["cast_s"] == 0.0


def test_archon_of_chayula_wither_and_chayulas_will() -> None:
    st = _make_state(
        build_id="chayula_dagger",
        asc_id="Monk3",
        asc_nodes=(sim.NODE_ARCHON_OF_CHAYULA,),
        items={"Weapon1": _make_weapon(base="Gothic Quarterstaff", global_stats={"extra_chaos": 50.0})},
        skills=(
            sim.EquippedSkill("Shadow Assault", gem_lv=20, quality=0, role="boss"),
            sim.EquippedSkill("Archon of Chayula", gem_lv=20, quality=0, role="utility"),
        ),
    )
    ws = sim.resolve_character_stats(st, 2)
    m = mech.monster_stats(82, "pinnacle")
    s = sim._select_timeline_skills(st, ws, m, "boss", 48.0, None)
    assert s is not None and s["archon_cw_hit"] is not None
    assert s["archon_cw_hit"].pre_chaos > 0.0
    rep, _ = sim.simulate_timeline(st, ws, "boss")
    assert rep.dps > 0.0


def test_wave21_regular_supports_runtime() -> None:
    st = _make_state(items={"Weapon1": _make_weapon(global_stats={"extra_fire": 100.0, "extra_cold": 50.0})})
    ws = sim.resolve_character_stats(st, 2)
    m = mech.monster_stats(82, "pinnacle")

    eq_plain = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0)
    tpl_p = sim._build_skill_hit_template(ws, eq_plain, context="boss")
    h_p = sim._evaluate_template_hit(tpl_p, ws, eq_plain, m, context="boss")

    # Bloodlust (+30% more vs bleeding)
    eq_bl = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, supports=("Bloodlust",))
    tpl_bl = sim._build_skill_hit_template(ws, eq_bl, context="boss")
    assert tpl_bl.cannot_inflict_bleeding is True
    h_bl_on = sim._evaluate_template_hit(tpl_bl, ws, eq_bl, m, context="boss", enemy_bleeding=True)
    h_bl_off = sim._evaluate_template_hit(tpl_bl, ws, eq_bl, m, context="boss", enemy_bleeding=False)
    assert h_bl_on.total_post_mit == pytest.approx(h_bl_off.total_post_mit * 1.30, rel=1e-5)

    # Pinpoint Critical (+60% more crit chance, -30% less crit dmg bonus)
    eq_pc = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, supports=("Pinpoint Critical",))
    tpl_pc = sim._build_skill_hit_template(ws, eq_pc, context="boss")
    assert tpl_pc.base_crit_raw == pytest.approx(tpl_p.base_crit_raw * 1.60, rel=1e-6)
    assert tpl_pc.base_crit_dmg_bonus == pytest.approx(tpl_p.base_crit_dmg_bonus * 0.70, rel=1e-6)

    # Elemental Focus (+25% more ele, no ailments)
    eq_ef = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, supports=("Elemental Focus",))
    tpl_ef = sim._build_skill_hit_template(ws, eq_ef, context="boss")
    assert tpl_ef.cannot_inflict_ele_ailments is True
    h_ef = sim._evaluate_template_hit(tpl_ef, ws, eq_ef, m, context="boss")
    assert h_ef.post_fire == pytest.approx(h_p.post_fire * 1.25, rel=1e-5)

    # Ferocity (+40% more speed with Frenzy Charge, cannot generate Frenzy)
    eq_fr = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, supports=("Ferocity",))
    tpl_fr = sim._build_skill_hit_template(ws, eq_fr, context="boss")
    assert tpl_fr.cannot_generate_frenzy is True
    h_fr0 = sim._evaluate_template_hit(tpl_fr, ws, eq_fr, m, context="boss", frenzy_charges=0)
    h_fr1 = sim._evaluate_template_hit(tpl_fr, ws, eq_fr, m, context="boss", frenzy_charges=1)
    assert h_fr1.attack_time_s == pytest.approx(h_fr0.attack_time_s / 1.40, rel=1e-5)

    # Culmination II (+4% more per combo stack, cap 10 -> +40%)
    eq_cm = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, supports=("Culmination II",))
    tpl_cm = sim._build_skill_hit_template(ws, eq_cm, context="boss")
    h_cm0 = sim._evaluate_template_hit(tpl_cm, ws, eq_cm, m, context="boss", combo_stacks=0)
    h_cm10 = sim._evaluate_template_hit(tpl_cm, ws, eq_cm, m, context="boss", combo_stacks=10)
    assert h_cm10.total_post_mit == pytest.approx(h_cm0.total_post_mit * 1.40, rel=1e-5)

    # Aftershock II (+35% on area/slam)
    eq_af = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, supports=("Aftershock II",))
    tpl_af = sim._build_skill_hit_template(ws, eq_af, context="boss")
    assert tpl_af.aftershock_chance == pytest.approx(0.35)

    # Fist of War III (10s cd, +60% more on ancestral boost)
    eq_fw = sim.EquippedSkill("Worldcutter", gem_lv=20, quality=0, supports=("Fist of War III",))
    tpl_fw = sim._build_skill_hit_template(ws, eq_fw, context="boss")
    assert tpl_fw.ancestral_boost_cd_s == pytest.approx(10.0)
    h_fw0 = sim._evaluate_template_hit(tpl_fw, ws, eq_fw, m, context="boss", ancestral_boost=False)
    h_fw1 = sim._evaluate_template_hit(tpl_fw, ws, eq_fw, m, context="boss", ancestral_boost=True)
    assert h_fw1.pre_phys == pytest.approx(h_fw0.pre_phys * 1.60, rel=1e-5)
    assert h_fw1.post_fire == pytest.approx(h_fw0.post_fire * 1.60, rel=1e-5)

    # Deep Cuts II (-30% hit, +100% more bleed magnitude)
    eq_dc = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, supports=("Deep Cuts II",))
    tpl_dc = sim._build_skill_hit_template(ws, eq_dc, context="boss")
    assert tpl_dc.more_bleed_magnitude == pytest.approx(1.00)
    assert tpl_dc.base_global_more == pytest.approx(tpl_p.base_global_more * 0.70, rel=1e-5)

    # Window of Opportunity II, Rising Tempest, Dismember I, Upheaval
    for sname in (
        "Window of Opportunity II",
        "Rising Tempest",
        "Dismember I",
        "Upheaval",
        "Behead II",
        "Armour Explosion",
    ):
        eq_s = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, supports=(sname,))
        tpl_s = sim._build_skill_hit_template(ws, eq_s, context="clear")
        assert tpl_s is not None
