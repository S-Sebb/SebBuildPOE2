"""Focused regression tests for v12 unified `sim.py` and `catalog.py` fixes."""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import scoring
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs


def _make_monk_late_state() -> sim.BuildState:
    spec = specs.MONK_DAGGER_SPEC
    stage = spec.stage("Late")
    st, graph, _, _ = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    nbs = list(graph.adj[spec.tree_root])
    st = copy.copy(st)
    st.shared_nodes = (nbs[0],)
    st.items = opt._assemble_stage_items(
        spec,
        stage,
        archetype="ev_es",
        weapon_base="Hexed Blade",
        dual_wield=True,
        weapon_style="tri_ele_crit",
        ci_es_mode=False,
    )
    st.skills = (
        sim.EquippedSkill(
            "Shadow Assault", ("Close Combat II", "Rapid Attacks II"), 16, 20, frozenset({1, 2}), "boss", True
        ),
        sim.EquippedSkill("Blade of Night", ("Elemental Armament II",), 16, 20, frozenset({1, 2}), "clear", True),
        sim.EquippedSkill("Herald of Ice", (), 16, 20, frozenset({1, 2}), "herald", True),
        sim.EquippedSkill("Wind Dancer", (), 16, 20, frozenset({1, 2}), "spirit", True),
    )
    return st


def test_item_cache_sig_includes_implicit_effects_override() -> None:
    base_kwargs = {
        "slot": "Amulet1",
        "rarity": "Rare",
        "name": "Test Amulet",
        "base_name": "Stellar Amulet",
        "ilvl": 80,
        "quality": 0,
        "req_lv": 20,
    }
    it_a = im.LiteralItem(**base_kwargs, implicit_effects_override={"str": 10.0, "dex": 10.0, "int": 10.0})
    it_b = im.LiteralItem(**base_kwargs, implicit_effects_override={"str": 45.0, "dex": 45.0, "int": 45.0})
    cat.finalize_unified_item(it_a)
    cat.finalize_unified_item(it_b)

    assert sim._item_cache_sig(it_a) != sim._item_cache_sig(it_b)
    ld_a = sim._cached_aggregate_loadout([it_a], 1, False, False, 0.0)
    ld_b = sim._cached_aggregate_loadout([it_b], 1, False, False, 0.0)
    assert ld_b.global_stats.get("str", 0.0) - ld_a.global_stats.get("str", 0.0) == pytest.approx(35.0)


def test_flask_recovery_rates_merge_gear_stats() -> None:
    st = _make_monk_late_state()
    base_ws = sim.resolve_character_stats(st, 1)
    assert base_ws.life_flask_rate_clear_s > 0.0
    assert base_ws.mana_flask_rate_clear_s > 0.0

    belt = copy.deepcopy(st.items["Belt1"])
    belt.implicit_effects_override = {
        **(belt.implicit_effects_override or {}),
        "flask_life_rec_inc": 50.0,
        "flask_mana_rec_inc": 40.0,
        "flask_charges_gained_inc": 60.0,
    }
    cat.finalize_unified_item(belt)
    st_boost = copy.copy(st)
    st_boost.items = {**st.items, "Belt1": belt}
    boost_ws = sim.resolve_character_stats(st_boost, 1)

    assert boost_ws.life_flask_rate_clear_s > base_ws.life_flask_rate_clear_s * 1.25
    assert boost_ws.mana_flask_rate_clear_s > base_ws.mana_flask_rate_clear_s * 1.25
    assert boost_ws.mana_flask_rate_boss_s > base_ws.mana_flask_rate_boss_s


def test_gear_pct_str_dex_int_scales_attributes() -> None:
    st = _make_monk_late_state()
    base_ws = sim.resolve_character_stats(st, 1)

    amulet = copy.deepcopy(st.items["Amulet1"])
    amulet.implicit_effects_override = {
        **(amulet.implicit_effects_override or {}),
        "inc_str_pct": 25.0,
        "inc_dex_pct": 25.0,
        "inc_int_pct": 25.0,
    }
    cat.finalize_unified_item(amulet)
    st_pct = copy.copy(st)
    st_pct.items = {**st.items, "Amulet1": amulet}
    pct_ws = sim.resolve_character_stats(st_pct, 1)

    assert pct_ws.strength > base_ws.strength
    assert pct_ws.dexterity > base_ws.dexterity
    assert pct_ws.intelligence > base_ws.intelligence


def test_mind_over_matter_scales_recovery_rate_without_double_scaling_regen() -> None:
    st = _make_monk_late_state()
    st_mom = copy.copy(st)
    st_mom.shared_nodes = (*st.shared_nodes, sim.KS_MIND_OVER_MATTER)

    ws_base = sim.resolve_character_stats(st, 1)
    ws_mom = sim.resolve_character_stats(st_mom, 1)
    assert ws_mom.mana_recovery_rate_mult == pytest.approx(0.5 * ws_base.mana_recovery_rate_mult, rel=1e-6)
    assert ws_mom.mana_regen_s == pytest.approx(0.5 * ws_base.mana_regen_s, rel=1e-6)
    assert ws_mom.mana_flask_rate_clear_s == pytest.approx(0.5 * ws_base.mana_flask_rate_clear_s, rel=1e-6)

    # +40% increased Mana Recovery Rate with MoM's 50% less must multiply: 1.40 * 0.50 = 0.70 (not 0.90).
    ws_mom_inc = sim.resolve_character_stats(st_mom, 1, extra_tree_stats={"mana_recovery_inc": 40.0})
    assert ws_mom_inc.mana_recovery_rate_mult == pytest.approx(0.70, rel=1e-6)
    assert ws_mom_inc.mana_regen_s == pytest.approx(0.70 * ws_base.mana_regen_s, rel=1e-6)

    # LeechSustainLedger must NOT double-scale mana_regen_s while still scaling leech & Blue Flames by 0.5!
    monster = scoring.endgame_boss_profile()
    tl = sim._select_timeline_skills(st_mom, ws_mom, monster, "boss", 48.0, None)
    assert tl is not None
    ml = tl["mana_ledger"]
    assert ml.recovery_rate_mult == pytest.approx(ws_mom.mana_recovery_rate_mult, rel=1e-6)
    assert ml.regen_per_s == pytest.approx(ws_mom.mana_regen_s, rel=1e-6)


def test_life_recovery_rate_mult_propagates_to_life_ledgers_without_double_scaling() -> None:
    st = _make_monk_late_state()
    base_extra = {"life_regen_flat": 50.0, "life_regen_pct": 2.0}
    ws_base = sim.resolve_character_stats(st, 1, extra_tree_stats=base_extra)
    ws_rec = sim.resolve_character_stats(st, 1, extra_tree_stats={**base_extra, "inc_life_recovery_rate": 50.0})

    assert ws_rec.life_recovery_rate_mult == pytest.approx(1.5, rel=1e-6)
    assert ws_rec.life_regen_s == pytest.approx(1.5 * ws_base.life_regen_s, rel=1e-6)

    monster = scoring.endgame_boss_profile()
    tl = sim._select_timeline_skills(st, ws_rec, monster, "boss", 48.0, None)
    assert tl is not None
    assert tl["self_life_ledger"].recovery_rate_mult == pytest.approx(1.5, rel=1e-6)
    assert tl["life_ledger"].recovery_rate_mult == pytest.approx(1.5, rel=1e-6)
    assert tl["self_life_ledger"].regen_per_s == pytest.approx(ws_rec.life_regen_s, rel=1e-6)
    assert tl["life_ledger"].regen_per_s == pytest.approx(ws_rec.life_regen_s, rel=1e-6)


def test_crit_8s_uptime_does_not_double_penalize_hit_chance() -> None:
    st = _make_monk_late_state()
    ws0 = sim.resolve_character_stats(st, 1)
    eq = sim.EquippedSkill("Blade of Night", (), 16, 0, frozenset({1, 2}), "boss", True)
    monster = scoring.endgame_boss_profile()

    # Low accuracy -> hit_ch < 1.0, slow single-hand attack -> crit_8s_uptime strictly sensitive to hit_ch duplication.
    slow_ld = replace(ws0.loadout, weapon_aps=0.5, weapon_crit=8.0, is_dual_wield=False)
    clean_ts = {
        k: v
        for k, v in ws0.tree_stats.items()
        if k not in ("crit_chance_inc", "inc_dmg_recent_crit_8s", "attack_speed")
    }
    clean_gs = {
        k: v
        for k, v in ws0.gear_stats.items()
        if k not in ("crit_chance_inc", "inc_dmg_recent_crit_8s", "attack_speed")
    }
    s_base = replace(ws0, accuracy=monster.evasion * 0.4, loadout=slow_ld, tree_stats=clean_ts, gear_stats=clean_gs)
    s_crit8 = replace(s_base, tree_stats={**clean_ts, "inc_dmg_recent_crit_8s": 100.0})
    s_full = replace(s_base, tree_stats={**clean_ts, "inc_generic_dmg": clean_ts.get("inc_generic_dmg", 0.0) + 100.0})

    h0 = sim.evaluate_skill_hit(s_base, eq, monster, context="boss")
    h_c8 = sim.evaluate_skill_hit(s_crit8, eq, monster, context="boss")
    h_full = sim.evaluate_skill_hit(s_full, eq, monster, context="boss")

    assert 0.25 < h0.hit_chance < 0.85
    # Exact expected uptime without duplicate `* hit_ch`:
    swings_8s = 8.0 / max(0.05, h0.attack_time_s)
    expected_u = 1.0 - (1.0 - h0.crit_chance) ** swings_8s
    buggy_u = 1.0 - (1.0 - h0.crit_chance) ** (swings_8s * h0.hit_chance)
    actual_u = (h_c8.total_post_mit - h0.total_post_mit) / (h_full.total_post_mit - h0.total_post_mit)

    assert actual_u == pytest.approx(expected_u, rel=1e-4)
    assert actual_u > buggy_u + 0.02


def test_effective_gem_lv_propagates_to_all_seven_timeline_lookups() -> None:
    st = _make_monk_late_state()
    st_sk = copy.copy(st)
    st_sk.skills = (
        sim.EquippedSkill("Shadow Assault", ("Impaling Blade III",), 16, 0, frozenset({1, 2}), "boss", True),
        sim.EquippedSkill("Sandblast", (), 16, 0, frozenset({1, 2}), "utility", True),
        sim.EquippedSkill("Shroud", (), 16, 0, frozenset({1, 2}), "utility", True),
        sim.EquippedSkill("Eclipse", (), 16, 0, frozenset({1, 2}), "utility", True),
        sim.EquippedSkill("Infernal Cry", (), 16, 0, frozenset({1, 2}), "warcry", True),
        sim.EquippedSkill("Freezing Mark", (), 16, 0, frozenset({1, 2}), "mark", True),
    )
    ws_base = sim.resolve_character_stats(st_sk, 2)
    ws_plus = replace(ws_base, gear_stats={**ws_base.gear_stats, "all_gem_lv": 4.0})
    monster = scoring.endgame_boss_profile()

    tl0 = sim._select_timeline_skills(st_sk, ws_base, monster, "boss", 48.0, None)
    tl4 = sim._select_timeline_skills(st_sk, ws_plus, monster, "boss", 48.0, None)
    assert tl0 is not None and tl4 is not None

    # 1) _extra_field (Infernal Cry empower_extra_fire_pct)
    assert tl4["ic_fire"] > tl0["ic_fire"]
    # 2) Sandblast sb_hit
    assert tl4["sb_hit"].total_post_mit > tl0["sb_hit"].total_post_mit
    # 3) Impaling Blade ib_hit
    assert tl4["ib_hit"].total_post_mit > tl0["ib_hit"].total_post_mit
    # 4) Shroud mana
    assert tl4["shroud_mana"] > tl0["shroud_mana"]
    # 5) Eclipse drain/s (decreases with higher effective gem level)
    assert tl4["ecl_base_drain_s"] < tl0["ecl_base_drain_s"]
    # 6) Eclipse mana
    assert tl4["ecl_mana"] > tl0["ecl_mana"]
    # 7) Infernal Cry mana
    assert tl4["ic_mana"] > tl0["ic_mana"]


def test_wither_duration_uses_skill_dur_only_divided_by_100() -> None:
    st = _make_monk_late_state()
    ws0 = sim.resolve_character_stats(st, 2)
    monster = scoring.endgame_boss_profile()

    # Check separation of skill_dur_only_inc vs shade_dur_inc in _select_timeline_skills
    ws_dur = replace(
        ws0,
        tree_stats={**ws0.tree_stats, "skill_dur_inc": 50.0, "shade_dur_inc": 100.0},
    )
    tl = sim._select_timeline_skills(st, ws_dur, monster, "boss", 48.0, None)
    assert tl is not None
    assert tl["skill_dur_only_inc"] == pytest.approx(50.0)
    assert tl["shade_dur_inc"] == pytest.approx(150.0)

    # Verify Withered stack expiry in simulate_timeline uses `/ 100.0` (NOT 51x!) and ignores shade_dur_inc:
    # Slow chaos attack with 100% wither_on_hit_chance: at 0.25 APS (4.0s interval), a 4.0s Wither expires every hit,
    # whereas +100% skill_dur_inc (8.0s) doubles stacks (2 stacks), and +100% shade_dur_inc must NOT change DPS!
    chaos_ld = replace(
        ws0.loadout,
        weapon_aps=0.25,
        weapon_phys_min=0.0,
        weapon_phys_max=0.0,
        weapon_cold_min=0.0,
        weapon_cold_max=0.0,
        weapon_fire_min=0.0,
        weapon_fire_max=0.0,
        weapon_light_min=0.0,
        weapon_light_max=0.0,
        weapon_chaos_min=500.0,
        weapon_chaos_max=500.0,
        glob_phys=(0.0, 0.0),
        glob_cold=(0.0, 0.0),
        glob_fire=(0.0, 0.0),
        glob_light=(0.0, 0.0),
        glob_chaos=(0.0, 0.0),
        is_dual_wield=False,
    )
    st_w = copy.copy(st)
    st_w.skills = (sim.EquippedSkill("Blade of Night", (), 16, 0, frozenset({1, 2}), "boss", True),)
    base_ts = {
        k: v
        for k, v in ws0.tree_stats.items()
        if k not in ("skill_dur_inc", "shade_dur_inc", "attack_speed", "wither_on_hit_chance")
    }
    base_ts.update({"wither_on_hit_chance": 100.0, "wither_chaos_hit_taken": 1.0})
    base_gs = {k: v for k, v in ws0.gear_stats.items() if k not in ("skill_dur_inc", "shade_dur_inc", "attack_speed")}

    s_0 = replace(ws0, loadout=chaos_ld, tree_stats=base_ts, gear_stats=base_gs)
    s_shade_only = replace(s_0, tree_stats={**base_ts, "shade_dur_inc": 100.0})
    s_skill_10 = replace(s_0, tree_stats={**base_ts, "skill_dur_inc": 10.0})
    s_skill_200 = replace(s_0, tree_stats={**base_ts, "skill_dur_inc": 200.0})

    r_0, _ = sim.simulate_timeline(st_w, s_0, "boss")
    r_shade, _ = sim.simulate_timeline(st_w, s_shade_only, "boss")
    r_10, _ = sim.simulate_timeline(st_w, s_skill_10, "boss")
    r_200, _ = sim.simulate_timeline(st_w, s_skill_200, "boss")

    # shade_dur_inc must have ZERO effect on Wither duration/DPS!
    assert r_shade.dps == pytest.approx(r_0.dps, rel=1e-9)
    # Under the old 100x bug, +10% skill_dur_inc gave 4*(1+10)=44s (instantly capping 10 stacks just like +200%!).
    # With `/ 100.0`, +10% gives 4.4s (<=2 stacks) while +200% gives 12.0s (~3 stacks), so r_200 > r_10!
    assert r_200.dps > r_10.dps


def test_snipers_mark_and_skewer_cooldowns_respect_cdr() -> None:
    # 1) Sniper's Mark: base CD = 6.0s; +100% CDR must drop cooldown to 3.0s (previously clamped at 6.0s!).
    st_sm = _make_monk_late_state()
    st_sm = copy.copy(st_sm)
    st_sm.skills = (
        sim.EquippedSkill("Shadow Assault", (), 16, 0, frozenset({1, 2}), "boss", True),
        sim.EquippedSkill("Sniper's Mark", ("Cooldown Recovery II",), 16, 0, frozenset({1, 2}), "mark", True),
    )
    ws_sm = sim.resolve_character_stats(st_sm, 2)
    ws_sm_cdr = replace(ws_sm, gear_stats={**ws_sm.gear_stats, "cdr_inc": 60.0})
    monster = scoring.endgame_boss_profile()
    tl_sm = sim._select_timeline_skills(st_sm, ws_sm_cdr, monster, "boss", 48.0, None)
    assert tl_sm is not None
    assert sim._step_utility_casts(tl_sm, 3) is True
    # Total CDR = 40% (Cooldown Recovery II) + 60% (gear cdr_inc) = 100% -> 6.0 / 2.0 = 3.0s (+ cast_time_s)
    sm_cast_t = tl_sm["t"]
    assert tl_sm["next_smark_t"] - sm_cast_t == pytest.approx(3.0, rel=1e-4)

    # 2) Skewer: 15.0s internal cooldown must respect gear `cdr_inc`!
    spec_m = specs.MAA_SWORD_SPEC
    stage_m = spec_m.stage("Late")
    st_sk, _, _, _ = opt._make_seed_state(spec_m, stage_m, None, opt.OptimizerConfig.fast())
    st_sk = copy.copy(st_sk)
    st_sk.skills = (
        sim.EquippedSkill("Cyclone", (), 16, 0, frozenset({1, 2}), "boss", True),
        sim.EquippedSkill("Skewer", (), 16, 0, frozenset({1, 2}), "utility", True),
    )
    ws_sk = sim.resolve_character_stats(st_sk, 2)
    ws_sk_cdr = replace(ws_sk, gear_stats={**ws_sk.gear_stats, "cdr_inc": 100.0})
    tl_sk = sim._select_timeline_skills(st_sk, ws_sk_cdr, monster, "boss", 48.0, None)
    assert tl_sk is not None
    assert sim._step_utility_casts(tl_sk, 3) is True
    sk_cast_t = tl_sk["t"]
    assert tl_sk["next_skewer_t"] - sk_cast_t == pytest.approx(7.5, rel=1e-4)


def test_ws2_only_self_curse_not_skipped_and_penalizes_pob_ehp_and_doubles_limit() -> None:
    st = _make_monk_late_state()
    # Overcap all resistances heavily so -12% res does NOT dip below 75% cap (isolates 1/1.10 EHP penalty!).
    overcap = {"fire_res": 160.0, "cold_res": 160.0, "light_res": 160.0, "chaos_res": 160.0}

    st_clean = copy.copy(st)
    st_clean.ws1_nodes = ()
    st_clean.ws2_nodes = ()
    st_clean.skills = (
        sim.EquippedSkill("Blade of Night", ("Elemental Armament II",), 16, 20, frozenset({1}), "clear", True),
        sim.EquippedSkill("Shadow Assault", ("Close Combat II",), 16, 20, frozenset({2}), "boss", True),
    )
    st_ws2_curse = copy.copy(st_clean)
    st_ws2_curse.skills = (
        st_clean.skills[0],
        sim.EquippedSkill(
            "Shadow Assault", ("Close Combat II", "Overabundance III"), 16, 20, frozenset({2}), "boss", True
        ),
    )

    r_clean = sim.evaluate_build_state(st_clean, extra_tree_stats=overcap, relax_attrs=True)
    r_curse = sim.evaluate_build_state(st_ws2_curse, extra_tree_stats=overcap, relax_attrs=True)

    # WS1 is unaffected; WS2 self-curse is NOT skipped by _ws_same!
    assert r_curse.defense_ws1.phys_ehp == pytest.approx(r_clean.defense_ws1.phys_ehp, rel=1e-6)
    assert r_curse.defense_ws2.phys_ehp == pytest.approx(r_clean.defense_ws2.phys_ehp / 1.10, rel=1e-6)
    # _estimate_pob2_total_ehp applies 1/1.10 even when resistances remain overcapped!
    assert r_curse.pob_ehp_est == pytest.approx(r_clean.pob_ehp_est / 1.10, rel=1e-6)

    # Overabundance III doubles Shade Limit (3 -> 6; 4 -> 8 with +1 shade_limit_bonus)
    sa_o3 = st_ws2_curse.skills[1]
    ws2_b = replace(r_curse.ws2_stats, shade_limit_bonus=0)
    ws2_p1 = replace(r_curse.ws2_stats, shade_limit_bonus=1)
    m0 = sim._build_skill_meta(sa_o3, ws2_b, "boss", 0.0, False, True, False, 0.0, False)
    m1 = sim._build_skill_meta(sa_o3, ws2_p1, "boss", 0.0, False, True, False, 0.0, False)
    assert int(m0[19]) == 6
    assert int(m1[19]) == 8
    assert "shade_swarm_6plus" in r_curse.flashy_effects


def test_disconnected_nodes_checked_for_banned_playfeel_keystones() -> None:
    st = _make_monk_late_state()
    banned_id = next(iter(scoring.BANNED_PLAYFEEL_KEYSTONES))
    st_bad = copy.copy(st)
    st_bad.disconnected_nodes = (str(banned_id),)
    res = sim.evaluate_build_state(st_bad, relax_attrs=True)
    assert any("Banned play-feel keystones" in v for v in res.violations)


def test_catalog_skill_weapon_requirements_ok_generic_and_dw() -> None:
    base_sk = cat.load_skill_spec("Blade of Night")
    generic_martial = replace(base_sk, name="Test Martial", weapon_classes_required=("Any Martial Weapon",))
    generic_melee = replace(base_sk, name="Test Melee", weapon_classes_required=("Any Melee Martial Weapon",))
    assert cat.skill_weapon_requirements_ok(generic_martial, ("Daggers",), weapon_class="Daggers") is True
    assert cat.skill_weapon_requirements_ok(generic_melee, ("Daggers",), weapon_class="Daggers") is True
    assert cat.skill_weapon_requirements_ok(generic_melee, ("Bows",), weapon_class="Bows") is False

    cyclone = cat.load_skill_spec("Cyclone")
    assert (
        cat.skill_weapon_requirements_ok(
            cyclone, ("One Hand Swords",), is_dual_wield=False, weapon_class="One Hand Swords"
        )
        is False
    )
    assert (
        cat.skill_weapon_requirements_ok(
            cyclone, ("One Hand Swords",), is_dual_wield=True, weapon_class="One Hand Swords"
        )
        is True
    )
    assert (
        cat.skill_weapon_requirements_ok(
            cyclone, ("Two Hand Swords",), is_dual_wield=False, weapon_class="Two Hand Swords"
        )
        is True
    )


def test_catalog_runemastered_bases_no_vaal_orb_leak() -> None:
    bases = cat.all_base_items()
    for nm in (
        "Runemastered Primal Markings",
        "Runemastered Death Mask",
        "Runemastered Grand Manchettes",
        "Runemastered Grand Cuisses",
    ):
        assert nm in bases
        assert not any("Vaal Orb Corrupted Enchantment" in ln for ln in bases[nm].implicit_lines)
    for b in bases.values():
        assert not any("Vaal Orb Corrupted Enchantment" in ln for ln in b.implicit_lines)


def test_catalog_low_level_flasks_and_charms_legal_at_low_char_lv() -> None:
    act1 = specs.MONK_DAGGER_SPEC.stage("Act 1")

    fc_lv1 = cat.build_stage_flasks_and_charms(act1, char_lv=1, charm_slots=2)
    assert fc_lv1["LifeFlask1"].base_name == "Lesser Life Flask"
    assert fc_lv1["ManaFlask1"].base_name == "Lesser Mana Flask"
    assert "Charm1" not in fc_lv1 and "Charm2" not in fc_lv1
    assert all(it.req_lv <= 1 for it in fc_lv1.values())

    fc_lv5 = cat.build_stage_flasks_and_charms(act1, char_lv=5, charm_slots=2)
    assert fc_lv5["LifeFlask1"].base_name == "Medium Life Flask"
    assert fc_lv5["ManaFlask1"].base_name == "Medium Mana Flask"
    assert "Charm1" not in fc_lv5 and "Charm2" not in fc_lv5
    assert all(it.req_lv <= 5 for it in fc_lv5.values())

    fc_lv9 = cat.build_stage_flasks_and_charms(act1, char_lv=9, charm_slots=2)
    assert fc_lv9["Charm1"].base_name == "Stone Charm"
    assert "Charm2" not in fc_lv9
    assert all(it.req_lv <= 9 for it in fc_lv9.values())

    fc_lv15 = cat.build_stage_flasks_and_charms(act1, char_lv=15, charm_slots=2)
    assert fc_lv15["LifeFlask1"].base_name == "Greater Life Flask"
    assert fc_lv15["Charm1"].base_name == "Thawing Charm"
    assert fc_lv15["Charm2"].base_name == "Stone Charm"
    assert all(it.req_lv <= 15 for it in fc_lv15.values())

    # Lesser & Medium flasks also produce positive recovery rates in sim._compute_flask_recovery_rates
    crw = mech.resolve_campaign_rewards(act_num=1)
    for fc_low in (fc_lv1, fc_lv5):
        mb, mc, lb, lc = sim._compute_flask_recovery_rates(
            fc_low, {}, crw, {}, gs={}, mana_rec_mult=1.0, life_rec_mult=1.0, boss_dur_s=25.0
        )
        assert mb > 0.0 and mc > 0.0 and lb > 0.0 and lc > 0.0


def test_catalog_legal_uniques_ring_slot_and_support_reconciliation() -> None:
    spec = specs.MONK_DAGGER_SPEC
    chase = spec.stage("Chase")

    for ring_slot in ("Ring1", "Ring2"):
        by_nm = {e.name: e for e in cat.legal_uniques_for_stage(ring_slot, chase, spec)}
        assert by_nm["Original Sin"].slot == ring_slot
        assert by_nm["Original Sin"].builder("chase").slot == ring_slot
        assert by_nm["Kalandra's Touch"].slot == ring_slot
        assert by_nm["Kalandra's Touch"].builder("chase").slot == ring_slot

    ib1 = cat.get_support_effect("Ice Bite I")
    assert ib1.tier == 1
    assert ib1.ice_bite_extra_cold == pytest.approx(0.25)

    oa1 = cat.get_support_effect("Overabundance I")
    assert oa1.tier == 1
    assert oa1.extra_limit == 1
    assert oa1.more_duration == pytest.approx(0.50)

    oa3 = cat.get_support_effect("Overabundance III")
    assert oa3.limit_mult == pytest.approx(2.0)
    assert oa3.extra_limit == 0
    assert oa3.self_curse_on_use is True
