"""Round 10 Batch A regression tests covering Priority-1 mechanics, Blood parity, caches, and optimizer invariants."""

from __future__ import annotations

import math
from dataclasses import replace
from unittest.mock import patch

import pytest

from sebbuild_poe2.core import exact_polish as ep
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified import uniques_engine as ue


def _base_state(build_id: str = "maa_sword", stage_name: str = "Late") -> sim.BuildState:
    spec = specs.MAA_SWORD_SPEC if build_id == "maa_sword" else specs.CHAYULA_DAGGER_SPEC
    stage = spec.stage(stage_name)
    return sim.BuildState(spec=spec, stage=stage, shared_nodes=(spec.tree_root,), items={})


def _make_unique(name: str, slot: str, stage_name: str = "Chase") -> im.LiteralItem:
    stage = specs.MAA_SWORD_SPEC.stage(stage_name)
    vars_ = ue.synthesize_unique_variants(name, slot, stage, {})
    assert vars_, f"Failed to synthesize unique {name!r} for slot {slot!r}"
    return vars_[0][0]


def test_widowhail_scales_non_attr_quiver_stats() -> None:
    st = _base_state("maa_sword", "Chase")
    bow = _make_unique("Widowhail", "Weapon1", "Chase")
    quiv = im.LiteralItem(
        slot="Offhand1",
        rarity="Rare",
        name="Test Quiver",
        base_name="Broadhead Quiver",
        ilvl=82,
        quality=0,
        computed_global={"dex": 20.0, "inc_bow": 30.0, "attack_speed": 10.0},
    )
    st.items = {"Weapon1": bow, "Offhand1": quiv}
    ws = sim.resolve_character_stats(st, 1)
    wh_pct = float(bow.computed_global.get("widowhail_quiver_eff_pct", 200.0) or 200.0)
    mult = 1.0 + wh_pct / 100.0
    assert ws.gear_stats["inc_bow"] == pytest.approx(30.0 * mult, rel=1e-6)
    assert ws.gear_stats["attack_speed"] == pytest.approx(10.0 * mult, rel=1e-6)


def test_atziris_acuity_grants_vaal_pact() -> None:
    st = _base_state("maa_sword", "Late")
    st.items = {"Gloves1": _make_unique("Atziri's Acuity", "Gloves1", "Chase")}
    ws = sim.resolve_character_stats(st, 1)
    assert "Vaal Pact" in ws.granted_keystones
    assert ws.vaal_pact is True
    assert ws.leech_only_life_recovery is True


def test_cache_isolation_loadout_prims_and_tpl_sig_box() -> None:
    st = _base_state("maa_sword", "Late")
    st.items = {"Gloves1": _make_unique("Atziri's Acuity", "Gloves1", "Chase")}
    ws_a = sim.resolve_character_stats(st, 1)
    ws_b = sim.resolve_character_stats(st, 1)
    assert ws_a._tpl_sig_box is not ws_b._tpl_sig_box
    ws_a.loadout.global_stats["POISONED"] = 999.0
    if ws_a.equipped_prims:
        first_entry = ws_a.equipped_prims[0][1]
        assert isinstance(first_entry, dict)
        first_entry["POISONED"] = 1
    ws_c = sim.resolve_character_stats(st, 1)
    assert "POISONED" not in ws_c.loadout.global_stats
    if ws_c.equipped_prims:
        assert "POISONED" not in ws_c.equipped_prims[0][1]


def test_flask_recovery_normalizes_aliases_and_respects_no_life_recovery() -> None:
    crw = mech.resolve_campaign_rewards()
    mf_alias = im.LiteralItem(
        slot="ManaFlask1",
        rarity="Magic",
        name="Mana Flask",
        base_name="Ultimate Mana Flask",
        ilvl=82,
        quality=0,
        computed_global={"flask_duration": 40.0, "mana_flask_charges_gained_inc": 50.0},
    )
    mf_canon = im.LiteralItem(
        slot="ManaFlask1",
        rarity="Magic",
        name="Mana Flask",
        base_name="Ultimate Mana Flask",
        ilvl=82,
        quality=0,
        computed_global={"flask_duration_inc": 40.0, "mana_flask_charges_gained": 50.0},
    )
    r_alias = sim._compute_flask_recovery_rates(
        {"ManaFlask1": mf_alias},
        {},
        crw,
        {},
        gs=mf_alias.computed_global,
        mana_rec_mult=1.0,
        life_rec_mult=1.0,
        boss_dur_s=20.0,
    )
    r_canon = sim._compute_flask_recovery_rates(
        {"ManaFlask1": mf_canon},
        {},
        crw,
        {},
        gs=mf_canon.computed_global,
        mana_rec_mult=1.0,
        life_rec_mult=1.0,
        boss_dur_s=20.0,
    )
    assert r_alias == pytest.approx(r_canon, rel=1e-9)

    lf_blocked = im.LiteralItem(
        slot="LifeFlask1",
        rarity="Magic",
        name="Life Flask",
        base_name="Ultimate Life Flask",
        ilvl=82,
        quality=0,
        computed_global={"no_life_recovery": 1.0},
    )
    r_lf = sim._compute_flask_recovery_rates(
        {"LifeFlask1": lf_blocked},
        {},
        crw,
        {},
        mana_rec_mult=1.0,
        life_rec_mult=1.0,
        boss_dur_s=20.0,
    )
    assert r_lf[2] == 0.0 and r_lf[3] == 0.0


def test_skin_of_the_loyal_negative_res_and_time_of_need_lv25() -> None:
    st_skin = _base_state("maa_sword", "Late")
    st_skin.items = {"BodyArmour1": _make_unique("Skin of the Loyal", "BodyArmour1", "Chase")}
    ws_pos = sim.resolve_character_stats(st_skin, 1, extra_tree_stats={"es_flat": 100.0, "cold_res": 100.0})
    ws_neg = sim.resolve_character_stats(st_skin, 1, extra_tree_stats={"es_flat": 100.0, "cold_res": 10.0})
    assert ws_neg.max_es < ws_pos.max_es

    st_ton = _base_state("maa_sword", "Late")
    st_ton.skills = (sim.EquippedSkill("Time of Need", (), 25, 20, frozenset({1}), "spirit", True),)
    ws_ton = sim.resolve_character_stats(st_ton, 1)
    # Priority-1 Time_of_Need.txt Lv25: 1027 heal + 2*20 quality = 1067 over 7.6s.
    assert ws_ton.time_of_need_lps == pytest.approx(1067.0 / 7.6, rel=1e-4)


def test_geofri_zealots_oath_no_double_regen_and_effective_block_formula() -> None:
    st = _base_state("maa_sword", "Late")
    st.items = {"BodyArmour1": _make_unique("Geofri's Sanctuary", "BodyArmour1", "Chase")}
    ws = sim.resolve_character_stats(st, 1)
    assert ws.life_regen_to_es is True
    assert ws.life_regen_s == 0.0
    assert ws.prim_life_regen_delta == 0.0

    ld_no_shield = replace(ws.loadout, shield_block=0.0)
    ws_flat = replace(
        ws,
        has_shield=False,
        cannot_block=False,
        loadout=ld_no_shield,
        tree_stats={"block_pct": 15.0, "inc_block": 50.0},
        gear_stats={},
    )
    assert sim._effective_block_frac(ws_flat, ld_no_shield) == 0.0

    ld_shield = replace(ws.loadout, shield_block=20.0)
    ws_blk = replace(
        ws,
        has_shield=True,
        cannot_block=False,
        loadout=ld_shield,
        tree_stats={"block_pct": 10.0, "inc_block": 50.0},
        gear_stats={},
    )
    assert sim._effective_block_frac(ws_blk, ld_shield) == pytest.approx(0.45, rel=1e-9)

    ws_cap = replace(
        ws,
        has_shield=True,
        cannot_block=False,
        loadout=replace(ws.loadout, shield_block=26.0),
        tree_stats={"inc_block": 300.0, "max_block_pct": 30.0},
        gear_stats={},
    )
    assert sim._effective_block_frac(ws_cap, ws_cap.loadout) == pytest.approx(0.80, rel=1e-9)


def test_tpl_sig_box_mutation_does_not_poison_lru_cache() -> None:
    st = _base_state("maa_sword", "Late")
    ws1 = sim.resolve_character_stats(st, 1)
    eq = sim.EquippedSkill("Cyclone", (), 20, 0, frozenset({1}), "clear", True)
    t1 = sim._build_skill_hit_template(ws1, eq, context="boss")
    ws1.tree_stats["inc_generic_dmg"] = 200.0
    t2 = sim._build_skill_hit_template(ws1, eq, context="boss")
    ws_clean = sim.resolve_character_stats(st, 1)
    t3 = sim._build_skill_hit_template(ws_clean, eq, context="boss")
    assert t2.base_g_inc > t1.base_g_inc + 1.5
    assert t3.base_g_inc == pytest.approx(t1.base_g_inc, rel=1e-9)


def test_avatar_of_fire_gates_trinity_and_lucky_unlucky_cancels() -> None:
    st = _base_state("maa_sword", "Late")
    ws = sim.resolve_character_stats(st, 1)
    ws_aof_no_tr = replace(ws, avatar_of_fire=True, trinity_more_per_30=0.0)
    ws_aof_tr = replace(ws, avatar_of_fire=True, trinity_more_per_30=0.06, trinity_q_speed_inc=0.25)
    eq = sim.EquippedSkill("Cyclone", (), 20, 0, frozenset({1}), "clear", True)
    mon = sim._monster_for_context(st.stage, "boss")
    tpl_a = sim._build_skill_hit_template(ws_aof_no_tr, eq, context="boss")
    tpl_b = sim._build_skill_hit_template(ws_aof_tr, eq, context="boss")
    h_a = sim._evaluate_template_hit(tpl_a, ws_aof_no_tr, eq, mon, context="boss")
    h_b = sim._evaluate_template_hit(tpl_b, ws_aof_tr, eq, mon, context="boss")
    assert h_b.pre_fire == pytest.approx(h_a.pre_fire, rel=1e-9)
    assert h_b.attack_time_s == pytest.approx(h_a.attack_time_s, rel=1e-9)

    # Cross-layer Lucky + Unlucky cancel to plain average
    tpl_base = replace(
        tpl_a,
        b_min=(100.0, 0.0, 0.0, 0.0, 0.0),
        b_max=(200.0, 0.0, 0.0, 0.0, 0.0),
        gain_all=(0.0, 0.0, 0.0, 0.0, 0.0),
        gain_from_type={},
        has_gft=False,
        base_g_inc=0.0,
        base_inc_by_type=(0.0, 0.0, 0.0, 0.0, 0.0),
        base_global_more=1.0,
        base_more_by_type=(1.0, 1.0, 1.0, 1.0, 1.0),
        max_m_phys=1.0,
        prim_hit_mods=None,
    )
    ws_plain = replace(ws, avatar_of_fire=False, phys_hits_lucky=False, trinity_more_per_30=0.0)
    ws_lk = replace(ws_plain, phys_hits_lucky=True)
    tpl_both = replace(tpl_base, prim_hit_mods={"unlucky_damage_scopes": ("physical",)})
    h_plain = sim._evaluate_template_hit(tpl_base, ws_plain, eq, mon, context="boss")
    h_both = sim._evaluate_template_hit(tpl_both, ws_lk, eq, mon, context="boss")
    assert h_both.pre_phys == pytest.approx(h_plain.pre_phys, rel=1e-9)


def test_timeline_freezing_mark_quality_blasphemy_and_amark_scoping() -> None:
    st = _base_state("maa_sword", "Late")
    st.skills = (
        sim.EquippedSkill("Cyclone", (), 20, 0, frozenset({1}), "clear", True),
        sim.EquippedSkill("Freezing Mark", (), 20, 20, frozenset({1}), "utility", True),
        sim.EquippedSkill("Blasphemy", (), 20, 0, frozenset({1}), "spirit", True),
        sim.EquippedSkill("Vulnerability", (), 20, 0, frozenset({1}), "utility", True, trigger_parent="Blasphemy"),
        sim.EquippedSkill("Despair", (), 20, 0, frozenset({1}), "utility", True),
        sim.EquippedSkill("Assassin's Mark", ("Prolonged Duration II",), 20, 0, frozenset({1}), "utility", True),
    )
    ws = sim.resolve_character_stats(st, 1, extra_tree_stats={"skill_dur_inc": 40.0, "extra_curse_limit": 1.0})
    mon = sim._monster_for_context(st.stage, "boss")
    s = sim._select_timeline_skills(st, ws, mon, "boss", 20.0, None)
    assert s is not None
    assert s["tracker"].freeze_buildup_mult == pytest.approx(1.55, rel=1e-6)
    by_c = {ce["name"]: ce for ce in s["curse_entries"]}
    assert by_c["Vulnerability"]["is_aura"] is True
    assert by_c["Despair"]["is_aura"] is False
    assert by_c["Despair"]["mana"] > 0.0
    assert by_c["Despair"]["dur_s"] == pytest.approx(9.0 * 1.40, rel=1e-6)
    assert s["am_dur_s"] == pytest.approx(4.0 * 1.40 * 1.35, rel=1e-6)
    assert s["am_cd_s"] == pytest.approx(1.0, rel=1e-6)


def test_herald_of_chayula_decay_ignores_zero_dmg_or_spell() -> None:
    st = _base_state("chayula_dagger", "Late")
    st.skills = (
        sim.EquippedSkill("Viper Strike", (), 20, 0, frozenset({1}), "clear", True),
        sim.EquippedSkill("Herald of Chayula", (), 20, 0, frozenset({1}), "herald", True),
    )
    ws = sim.resolve_character_stats(st, 1)
    mon = sim._monster_for_context(st.stage, "clear")
    s = sim._select_timeline_skills(st, ws, mon, "clear", 10.0, None)
    assert s is not None
    sim._step_herald_effects(s, 0.0, 0.0, 0.5, 3, can_inflict_decay=False)
    assert s["mob_decay"] == 0.0


def test_zerphis_infamy_per_ws_blood_magic() -> None:
    st = _base_state("maa_sword", "Late")
    st.skills = (
        sim.EquippedSkill("Cyclone", ("Zerphi's Infamy",), 20, 0, frozenset({2}), "boss", True),
        sim.EquippedSkill("Worldcutter", (), 18, 0, frozenset({2}), "clear", True),
    )
    err = sim.zerphis_infamy_unusable_reason(
        st,
        has_ci=False,
        has_bm=True,
        bm_by_ws={1: True, 2: False},
        ci_by_ws={1: False, 2: False},
    )
    assert err is not None and err[0] == "ZERPHIS_INFAMY_UNUSABLE"


def test_optimizer_ws3_hygiene_mmkp_pinned_slots_and_audit_roundtrip() -> None:
    spec = specs.MAA_SWORD_SPEC
    stage = spec.stage("Chase")
    graph = tg.TreeGraph(spec.class_name, roots=(spec.tree_root,))
    root = spec.tree_root
    near = next(iter(graph.adj[root]))
    far = next(n for n in graph.eff_nodes if n not in graph.adj[root] and n != root and len(graph.adj.get(n, ())) > 0)
    st_bad = sim.BuildState(
        spec=spec,
        stage=stage,
        shared_nodes=(root, near),
        ws3_nodes=(far,),
        items={},
    )
    assert opt._is_tree_split_hygiene_valid(st_bad, graph) is False

    # Deserializing optimality audit preserves support_2swap_audit_complete=False & ws3_node_count
    oa = ep.StageOptimalityAudit("Act 1", 1.23, 10, 10, 0, 0, support_2swap_audit_complete=False, ws3_node_count=7)
    oa_rt = opt._deserialize_optimality_audit(opt._serialize_optimality_audit(oa))
    assert oa_rt is not None
    assert oa_rt.support_2swap_audit_complete is False
    assert oa_rt.ws3_node_count == 7
    assert oa_rt.is_provably_local_optimum is False

    # Phase C2 pair/multi swap must refuse to pop a pinned offhand slot
    w_2h = im.LiteralItem(slot="Weapon1", rarity="Rare", name="Big Sword", base_name="Greatsword", ilvl=82, quality=0)
    h_it = im.LiteralItem(slot="Helm1", rarity="Rare", name="Helm", base_name="Iron Crown", ilvl=82, quality=0)
    oh_1h = im.LiteralItem(slot="Offhand1", rarity="Rare", name="Offhand", base_name="Hexed Blade", ilvl=82, quality=0)
    st_pin = sim.BuildState(spec=spec, stage=stage, shared_nodes=(root,), items={"Offhand1": oh_1h})
    assert (
        opt._apply_pair_swap(st_pin, "Weapon1", w_2h, "Helm1", h_it, None, pinned_slots=frozenset({"Offhand1"})) is None
    )
    assert opt._apply_multi_slot_swap(st_pin, {"Weapon1": w_2h}, None, pinned_slots=frozenset({"Offhand1"})) is None


def test_mmkp_caps_ingenuity_and_inc_ele_res_scaling() -> None:
    st = _base_state("maa_sword", "Late")
    st.items = {
        "Ring1": im.LiteralItem(
            slot="Ring1",
            rarity="Rare",
            name="R1",
            base_name="Ruby Ring",
            ilvl=82,
            quality=0,
            computed_global={"fire_res": 40.0},
        ),
        "Belt1": _make_unique("Ingenuity", "Belt1", "Chase"),
    }
    res = sim.evaluate_build_state(st, extra_tree_stats={"fire_res": 100.0, "inc_ele_res_pct": 50.0})
    caps_r1, _ = opt._build_mmkp_resource_caps(st, res, ("Ring1",), st.stage)
    caps_belt, _ = opt._build_mmkp_resource_caps(st, res, ("Belt1",), st.stage)
    ing_pct = float(st.items["Belt1"].computed_global.get("ingenuity_ring_eff_pct", 0.0) or 0.0)
    ing_d = ing_pct / 100.0
    # Uncapped fire res = trunc((100 + 40*(1+ing_d) - 45) * 1.5) = trunc((55 + 40*(1+ing_d)) * 1.5).
    net_uncap = math.trunc((100.0 + 40.0 * (1.0 + ing_d) + mech.act_ele_res_penalty_pct(st.stage.act_num) + 15.0) * 1.5)
    # Wait: resolve exact campaign fire res reward dynamically.
    _rw = mech.resolve_campaign_rewards(choices=st.campaign_choices, act_num=st.stage.act_num)
    net_uncap = math.trunc(
        (100.0 + 40.0 * (1.0 + ing_d) + mech.act_ele_res_penalty_pct(st.stage.act_num) + _rw.res_pct["fire"]) * 1.5
    )
    raw_slack = (net_uncap - 75.0) / 1.5
    assert caps_r1[0] == pytest.approx(raw_slack - 40.0 * (1.0 + ing_d), abs=1e-6)
    assert caps_belt[0] == pytest.approx(raw_slack - 40.0 * ing_d, abs=1e-6)


def test_dedup_limited_augments_and_export_and_cultivated_prims() -> None:
    spec = specs.MAA_SWORD_SPEC
    stage = spec.stage("Late")
    lim = "Saqawal's Rune of the Sky"
    m1 = im.LiteralItem(
        slot="Weapon1", rarity="Magic", name="M1", base_name="Hexed Blade", ilvl=82, quality=0, augments=[lim]
    )
    m2 = im.LiteralItem(
        slot="Offhand1", rarity="Magic", name="M2", base_name="Hexed Blade", ilvl=82, quality=0, augments=[lim]
    )
    items = {"Weapon1": m1, "Offhand1": m2}
    opt._dedup_limited_augments(items, stage)
    assert sum(it.augments.count(lim) for it in items.values()) <= 1

    # zh_TW Flesh Crucible penalty localization
    assert "Global Defences" not in exp._loc_jewel_line("15% less Global Defences", "zh_TW")
    assert "Maximum" not in exp._loc_jewel_line("15% less Maximum Spirit", "zh_TW")

    # Cultivated Mask of the Stitched Demon removes life_regen primitive when line is absent
    mask = im.LiteralItem(
        slot="Helm1",
        rarity="Unique",
        name="Mask of the Stitched Demon",
        base_name="Feathered Tiara",
        ilvl=82,
        quality=0,
        unique_lines=("Cannot have Energy Shield", "100% increased Evasion Rating"),
        computed_global={"_unique_is_cultivated": 1.0},
    )
    prims = up.extract_equipped_primitives({"Helm1": mask})
    assert not any(
        p.get("type") == "stat_per_stat" and p.get("params", {}).get("target_stat") == "life_regen" for _, p in prims
    )


def test_blood_vs_python_eval_parity_with_stoicism_and_new_fixes() -> None:
    st = _base_state("maa_sword", "Late")
    st.skills = (
        sim.EquippedSkill("Cyclone", ("Stoicism I",), 20, 0, frozenset({1}), "clear", True),
        sim.EquippedSkill("Cyclone", ("Stoicism I",), 20, 0, frozenset({2}), "boss", True),
    )
    r_blood = sim.evaluate_build_state(st)
    with patch.object(sim, "_try_run_blood_burst", return_value=False):
        r_py = sim.evaluate_build_state(st)
    assert math.isclose(r_blood.objective, r_py.objective, rel_tol=1e-9, abs_tol=1e-6)
    assert math.isclose(r_blood.boss.dps, r_py.boss.dps, rel_tol=1e-9, abs_tol=1e-6)
    assert math.isclose(r_blood.clear.dps, r_py.clear.dps, rel_tol=1e-9, abs_tol=1e-6)
    assert math.isclose(r_blood.expedition.dps, r_py.expedition.dps, rel_tol=1e-9, abs_tol=1e-6)
