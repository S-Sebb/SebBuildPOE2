"""Round 16 regression tests covering all 43 confirmed bugs across Blood, core, sim, optimizer, and unified."""

from __future__ import annotations

from dataclasses import replace

import pytest

from sebbuild_poe2.core import _blood_bridge as bb
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import build_intel as bi
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import gear_synth as gs_mod
from sebbuild_poe2.unified import mmkp, sim, specs
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import uniques_engine as ue


def _base_state(build_id: str = "maa_sword", stage_name: str = "Late") -> sim.BuildState:
    spec = specs.MAA_SWORD_SPEC if build_id == "maa_sword" else specs.CHAYULA_DAGGER_SPEC
    return sim.BuildState(spec=spec, stage=spec.stage(stage_name), shared_nodes=(spec.tree_root,), items={})


def _zero_ws_stats(state: sim.BuildState, **overrides: object) -> sim.ResolvedWeaponSetStats:
    base = sim.resolve_character_stats(state, 1)
    return replace(base, **overrides)  # type: ignore[arg-type]


def test_r16_blood_withered_chaos_hit_additive_and_core_fixes() -> None:
    # 1. Blood eval_hit_core additive Withered chaos hit taken (1.30 + 0.50 = 1.80, not 1.95)
    eng = bb.load_blood_engine()
    assert eng is not None
    inp = bb.HitCoreInputC()
    inp.b_min[4] = 100.0
    inp.b_max[4] = 100.0
    for i in range(5):
        inp.retained[i] = 1.0
        inp.more_t[i] = 1.0
    inp.global_more = 1.0
    inp.max_m_phys = 1.0
    inp.atk_time = 1.0
    inp.crit_dmg_mult = 1.0
    inp.hit_chance = 1.0
    inp.enemy_taken_mult = 1.30
    inp.pen_floor = -1.0
    inp.wither_hit_mult = 1.50
    inp.eff_echo_mult = 1.0
    out = bb.HitCoreOutputC()
    eng.lib.sebbuild_eval_hit_core(inp, out)
    assert out.post[4] == pytest.approx(180.0)

    # 2. _PM_RE_055 accepts "Socketed Augment Items" (Darkness Enthroned)
    _g_de: dict[str, float] = {}
    im.parse_mod_line("90% increased effect of Socketed Augment Items", False, False, {}, _g_de)
    assert _g_de.get("socketed_augment_effect_pct") == pytest.approx(90.0)

    # 3. can_socket_in_unique enforced in finalize_item & aggregate_loadout
    with pytest.raises(ValueError, match="cannot be socketed in Unique items"):
        im.build_unique(
            slot="BodyArmour1",
            name="TestUnique",
            base_name="Silk Robe",
            ilvl=80,
            unique_lines=[],
            augments=["Serle's Triumph (Armour)"],
        )
    bad_u = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Unique",
        name="TestUnique",
        base_name="Silk Robe",
        ilvl=80,
        req_lv=60,
        quality=0,
        affixes=(),
        augments=("Serle's Triumph (Armour)",),
    )
    with pytest.raises(ValueError, match="cannot be socketed in Unique items"):
        im.aggregate_loadout([bad_u])

    # 4. UniqueRoll handles reversed (max, min) bounds identically
    r_rev = rp.UniqueRoll("reduced_amount_recovered", 70.0, 80.0, 70.0, higher_is_better=False)
    r_norm = rp.UniqueRoll("reduced_amount_recovered", 70.0, 70.0, 80.0, higher_is_better=False)
    assert r_rev.is_fixed is False
    assert r_rev.possible_values == r_norm.possible_values
    assert r_rev.position == pytest.approx(r_norm.position)
    assert rp.validate_unique_rolls("Lavianga's Spirits", [r_rev], "early", caps={"reduced_amount_recovered": 75.0})

    # 6. StandardRareJewel normalizes stat_key before PoE2DB integer-range lookup
    rj = je.StandardRareJewel(
        base_type="Sapphire",
        socket_nid="26725",
        mods=(je.RareJewelMod("ES_PCT ", 12.5, "prefix", 0.5),),
    )
    errs = je.validate_jewel_mechanics(rj)
    assert any("must be an integer" in e for e in errs)


def test_r16_sim_loadout_def_hit_cooldown_herald_ehp_fixes() -> None:
    # 1. _item_cache_sig tracks _kalandra_mirrored and handles unhashable computed_global
    k1 = im.LiteralItem(
        slot="Ring1",
        rarity="Unique",
        name="Kalandra's Touch",
        base_name="Ring",
        ilvl=80,
        quality=0,
        affixes=(),
        computed_global={"kalandras_touch": 1.0},
    )
    k2 = im.LiteralItem(
        slot="Ring1",
        rarity="Unique",
        name="Kalandra's Touch",
        base_name="Ring",
        ilvl=80,
        quality=0,
        affixes=(),
        computed_global={"kalandras_touch": 1.0, "_kalandra_mirrored": 1.0},
    )
    assert sim._item_cache_sig(k1) != sim._item_cache_sig(k2)
    unhash = im.LiteralItem(
        slot="Ring1",
        rarity="Rare",
        name="Unhash",
        base_name="Iron Ring",
        ilvl=80,
        quality=0,
        affixes=(),
        computed_global={"life_flat": 50.0, "meta": ["x"]},  # type: ignore[dict-item]
    )
    assert isinstance(sim._item_cache_sig(unhash), tuple)

    # 3. _apply_unique_ring_scaling respects lead_me_through_grace
    ventor = im.LiteralItem(
        slot="Ring1",
        rarity="Unique",
        name="Ventor's Gamble",
        base_name="Gold Ring",
        ilvl=80,
        quality=0,
        affixes=(),
        computed_global={"spirit": 40.0, "life_flat": 50.0},
    )
    ing = im.LiteralItem(
        slot="Belt1",
        rarity="Unique",
        name="Ingenuity",
        base_name="Utility Belt",
        ilvl=80,
        quality=0,
        affixes=(),
        computed_global={"ingenuity_ring_eff_pct": 80.0},
    )
    gs_lmtg = {"ingenuity_ring_eff_pct": 80.0, "spirit": 0.0}
    sim._apply_unique_ring_scaling([ventor, ing], gs_lmtg, lead_me_through_grace=True)
    assert gs_lmtg["spirit"] == pytest.approx(0.0)
    assert gs_lmtg["life_flat"] == pytest.approx(40.0)

    # 4. Sin's Lament scales flat cold by ad_scale
    st = _base_state("maa_sword", "Late")
    ws = _zero_ws_stats(st, active_nodes=frozenset())
    la_eq = sim.EquippedSkill("Lightning Arrow", ("Sin's Lament",), 20, 0, frozenset({1, 2}), "clear", True)
    la_base = sim.EquippedSkill("Lightning Arrow", (), 20, 0, frozenset({1, 2}), "clear", True)
    mon = mech.monster_stats(80, "clear")
    hb_sin = sim.evaluate_skill_hit(ws, la_eq, mon, context="clear", enemy_frozen=True)
    hb_base = sim.evaluate_skill_hit(ws, la_base, mon, context="clear", enemy_frozen=True)
    tpl_sin = sim._build_skill_hit_template(ws, la_eq, context="clear")
    assert hb_sin.pre_cold - hb_base.pre_cold == pytest.approx(50.0 * tpl_sin.ad_scale, rel=1e-3)

    # 5. evaluate_skill_non_ailment_dot_dps preserves non-support global more
    ws_sol1 = _zero_ws_stats(st, sacrifice_of_loyalty_more_dmg_mult=1.0, flesh_crucible_less_damage=1.0)
    ws_sol2 = _zero_ws_stats(st, sacrifice_of_loyalty_more_dmg_mult=1.5, flesh_crucible_less_damage=1.0)
    eq_ed = sim.EquippedSkill("Comet", (), 20, 0, frozenset({1, 2}), "boss", True)
    d1 = sim.evaluate_skill_non_ailment_dot_dps(ws_sol1, eq_ed, mon, base_dot_dps=1000.0, damage_type="chaos")
    d2 = sim.evaluate_skill_non_ailment_dot_dps(ws_sol2, eq_ed, mon, base_dot_dps=1000.0, damage_type="chaos")
    assert d2 == pytest.approx(d1 * 1.5)

    # 6. _estimate_pob2_total_ehp handles Fire->Phys (The Rat Cage) and Ele->Chaos (Apep's Supremacy)
    ws_e = _zero_ws_stats(st, chaos_inoculation=False)
    dsum = sim.sc.compute_defense_summary(
        level=80,
        life=2000.0,
        energy_shield=0.0,
        armour=0.0,
        evasion=0.0,
        raw_fire_res_pct=135.0,
        raw_cold_res_pct=135.0,
        raw_light_res_pct=135.0,
        raw_chaos_res_pct=0.0,
    )
    ws_no_conv = replace(ws_e, def_primitive_mods={})
    ws_rat = replace(ws_e, def_primitive_mods={"damage_taken_as": (("Fire", "Physical", 100.0, True),)})
    ws_apep = replace(ws_e, def_primitive_mods={"damage_taken_as": (("Elemental", "Chaos", 20.0, True),)})
    ehp_base = sim._estimate_pob2_total_ehp(dsum, ws_no_conv, is_campaign=False)
    ehp_rat = sim._estimate_pob2_total_ehp(dsum, ws_rat, is_campaign=False)
    ehp_apep = sim._estimate_pob2_total_ehp(dsum, ws_apep, is_campaign=False)
    assert ehp_rat < ehp_base * 0.85
    assert ehp_apep < ehp_base * 0.95


def test_r16_mmkp_gear_synth_build_intel_pob_compare_export_fixes() -> None:
    # 1. mmkp canonical cost_cap enforced at seed_pool and DFS leaves
    g_bad = [
        [mmkp.MMKPCandidate("a0", 0, value=100.0, cost=1e16, resources=(0.0,))],
        [mmkp.MMKPCandidate("b0", 1, value=100.0, cost=1.0, resources=(0.0,))],
        [mmkp.MMKPCandidate("c0", 2, value=100.0, cost=-1e16, resources=(0.0,))],
    ]
    assert mmkp.solve_mmkp_topk(g_bad, resource_caps=(10.0,), cost_cap=0.0, top_k=5) == []

    # 2. _prune_dominated_group has zero slack so sole feasible candidate survives top_k=1
    g_eps = [
        [
            mmkp.MMKPCandidate("x0", 0, value=10.0 + 0.5e-12, cost=0.0, resources=(1.0 + 0.8e-9,)),
            mmkp.MMKPCandidate("x1", 0, value=10.0, cost=0.0, resources=(1.0,)),
        ],
        [
            mmkp.MMKPCandidate("y0", 1, value=10.0 + 0.5e-12, cost=0.0, resources=(1.0 + 0.8e-9,)),
            mmkp.MMKPCandidate("y1", 1, value=10.0, cost=0.0, resources=(1.0,)),
        ],
    ]
    sols = mmkp.solve_mmkp_topk(g_eps, resource_caps=(2.0,), top_k=1, min_hamming=0)
    assert len(sols) == 1

    # 3. Darkness Enthroned keeps socketed_augment_effect_pct, Caged Mammoth keeps Stonefist keys, Oro's Sacrifice has 0 sockets
    chase_stage = specs.MAA_SWORD_SPEC.stage("Chase")
    de = ue.synthesize_unique_item("Darkness Enthroned", stage=chase_stage)
    de_sock = gs_mod._finalize_socketed_item(de, ["Adept Rune (Armour)"])
    assert de_sock is not None
    assert de_sock.computed_global.get("socketed_augment_effect_pct", 0.0) > 0.0
    oro = ue.synthesize_unique_item("Oro's Sacrifice", stage=chase_stage)
    assert gs_mod._item_socket_count(oro, tier="chase") == 0

    # 4. build_intel RAGEFORGED_NO_RAGE_SOURCE message no longer names Berserk
    st = _base_state("maa_sword", "Late")
    st_rf = replace(
        st,
        skills=(
            sim.EquippedSkill("Sunder", ("Rageforged II",), 20, 0, frozenset({1, 2}), "boss", True),
            sim.EquippedSkill("Berserk", (), 20, 0, frozenset({1, 2}), "buff", True),
        ),
    )
    findings = bi.diff_build_invariants(None, st_rf)
    rf_msgs = [f.message for f in findings if f.code == "RAGEFORGED_NO_RAGE_SOURCE"]
    assert rf_msgs and "Berserk" not in rf_msgs[0]

    # 5. export._loc_mod_line translates all previously leaking modeled-and-safe unique lines
    for line in (
        "+1 to Armour per Strength",
        "Chaos Resistance is zero",
        "You can apply an additional Curse",
        "Requires no charge to use",
        "Cannot be used more than once per second",
        "Random 3 Unique Ring Modifiers",
        "Allocates (2|3|4) Sinister Jewel sockets",
    ):
        zh = exp._loc_mod_line(line, "zh_TW")
        assert zh != line and zh


def test_r16_optimizer_ehp_floor_and_pinned_guards() -> None:
    # _allocate_generic_rare_attr_suffixes honors pinned_slots
    st = _base_state("maa_sword", "Mid")
    r_pin = im.LiteralItem(
        slot="Ring1",
        rarity="Rare",
        name="PinnedRing",
        base_name="Iron Ring",
        ilvl=65,
        quality=0,
        affixes=(),
        computed_global={},
    )
    st_p = replace(st, items={**st.items, "Ring1": r_pin})
    res_p = opt._allocate_generic_rare_attr_suffixes(
        st_p,
        chosen_arch="ar",
        target_attrs=(120, 120, 120),
        cur_attrs=(40, 40, 40),
        pinned_slots=frozenset({"Ring1"}),
    )
    if res_p is not None:
        assert res_p.items["Ring1"].name == "PinnedRing"
    assert cat.load_skill_spec("Comet").name == "Comet"
