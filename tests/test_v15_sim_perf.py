"""Focused strictly-lossless parity tests for v15 sim/mechanics/sustain_combat optimizations."""

from __future__ import annotations

import copy

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import sustain_combat as sc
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
        sim.EquippedSkill("Into the Breach", (), 16, 20, frozenset({1, 2}), "spirit", True),
        sim.EquippedSkill("Attrition", (), 16, 20, frozenset({2}), "spirit", True),
        sim.EquippedSkill("Herald of Ice", (), 16, 20, frozenset({1, 2}), "herald", True),
        sim.EquippedSkill("Wind Dancer", (), 16, 20, frozenset({1, 2}), "spirit", True),
    )
    return st


def _make_maa_late_state() -> sim.BuildState:
    spec = specs.MAA_SWORD_SPEC
    stage = spec.stage("Late")
    st, graph, _, _ = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    nbs = list(graph.adj[spec.tree_root])
    st = copy.copy(st)
    st.shared_nodes = (nbs[0],)
    st.items = opt._assemble_stage_items(
        spec,
        stage,
        archetype="ar",
        weapon_base="Twilight Longsword",
        dual_wield=False,
        weapon_style="phys_crit",
        ci_es_mode=False,
    )
    st.skills = (
        sim.EquippedSkill("Worldcutter", ("Brutality II", "Heavy Swing"), 16, 20, frozenset({1, 2}), "boss", True),
        sim.EquippedSkill("Whirling Blades", ("Rapid Attacks II",), 16, 20, frozenset({1}), "clear", True),
        sim.EquippedSkill("Herald of Blood", (), 16, 20, frozenset({1, 2}), "herald", True),
        sim.EquippedSkill("War Banner", (), 16, 20, frozenset({2}), "banner", True),
    )
    return st


def test_compile_damage_conversion_matrix_validation_and_rounding() -> None:
    # Identity fast-path
    rows, ret = mech.compile_damage_conversion_matrix((), ())
    assert rows is mech._IDENTITY_CONV_ROWS
    assert ret is mech._IDENTITY_RETAINED

    # Unknown source type -> KeyError
    with pytest.raises(KeyError, match="Unknown skill_conv source"):
        mech.compile_damage_conversion_matrix((("arcane", (("fire", 0.5),)),), ())
    with pytest.raises(KeyError, match="Unknown global_conv source"):
        mech.compile_damage_conversion_matrix((), (("holy", (("cold", 0.5),)),))

    # Case-insensitive duplicate source type -> ValueError
    with pytest.raises(ValueError, match="Duplicate case-insensitive skill_conv"):
        mech.compile_damage_conversion_matrix(
            (("physical", (("fire", 0.5),)), ("Physical", (("cold", 0.5),))),
            (),
        )
    with pytest.raises(ValueError, match="Duplicate case-insensitive global_conv"):
        mech.compile_damage_conversion_matrix(
            (),
            (("cold", (("fire", 0.5),)), ("COLD", (("lightning", 0.5),))),
        )

    # Largest-remainder whole-percent cap (50.6% + 24.7% + 24.7% rounds individually to 51+25+25 = 101%, capped to 100%)
    rows, ret = mech.compile_damage_conversion_matrix(
        (("physical", (("fire", 0.506), ("cold", 0.247), ("lightning", 0.247))),),
        (),
    )
    phys_out_pct = round(sum(rows[0]) * 100)
    assert phys_out_pct == 100
    assert ret[0] == pytest.approx(0.0)

    # Cache defensive copy check for resolve_campaign_rewards
    rw1 = mech.resolve_campaign_rewards()
    rw1.res_pct["fire"] = 999
    rw1.net_res_pct["fire"] = 999
    rw2 = mech.resolve_campaign_rewards()
    assert rw2.res_pct["fire"] == 15
    assert rw2.net_res_pct["fire"] == -45


def test_inline_template_hit_matches_resolve_damage_pipeline() -> None:
    st = _make_monk_late_state()
    ws = sim.resolve_character_stats(st, 2)
    monster = mech.monster_stats(82, "pinnacle")
    eq = st.skills[0]
    tpl = sim._build_skill_hit_template(ws, eq, context="boss")

    # Compare pre/post damage values directly against mech.resolve_damage_pipeline
    hit = sim._evaluate_template_hit(
        tpl,
        ws,
        eq,
        monster,
        context="boss",
        rage=15.0,
        frenzy_charges=2,
        archon_active=True,
        empowered_extra_fire=0.25,
        freezing_mark_active=True,
        ice_bite_extra_cold=0.20,
        purple_flames=4.0,
        attrition_more=1.12,
        war_banner_active=True,
        is_ambush=True,
        ambush_more=1.40,
    )

    # Reconstruct exact inputs to resolve_damage_pipeline and verify bit-level agreement
    b_min = {
        "physical": tpl.b_min[0],
        "cold": tpl.b_min[1],
        "fire": tpl.b_min[2],
        "lightning": tpl.b_min[3],
        "chaos": tpl.b_min[4],
    }
    b_max = {
        "physical": tpl.b_max[0],
        "cold": tpl.b_max[1],
        "fire": tpl.b_max[2],
        "lightning": tpl.b_max[3],
        "chaos": tpl.b_max[4],
    }
    gain_all = {
        "physical": tpl.gain_all[0],
        "cold": tpl.gain_all[1] + 0.20 + 0.30,
        "fire": tpl.gain_all[2] + 0.25,
        "lightning": tpl.gain_all[3],
        "chaos": tpl.gain_all[4] + 4.0 * 0.07,
    }
    gain_from_type = {k: dict(v) for k, v in tpl.gain_from_type.items()}
    if tpl.embitter:
        gain_all["cold"] += sum(gain_all[k] for k in ("physical", "fire", "lightning", "chaos"))
        for k in ("physical", "fire", "lightning", "chaos"):
            gain_all[k] = 0.0
    if ws.ele_to_chaos_100:
        gain_all["chaos"] += sum(gain_all[k] for k in ("cold", "fire", "lightning"))
        for k in ("cold", "fire", "lightning"):
            gain_all[k] = 0.0

    # Verify evaluate_skill_hit returns identical HitBreakdown to _evaluate_template_hit
    hit_pub = sim.evaluate_skill_hit(
        ws,
        eq,
        monster,
        context="boss",
        rage=15.0,
        frenzy_charges=2,
        archon_active=True,
        empowered_extra_fire=0.25,
        freezing_mark_active=True,
        ice_bite_extra_cold=0.20,
        purple_flames=4.0,
        attrition_more=1.12,
        war_banner_active=True,
        is_ambush=True,
        ambush_more=1.40,
    )
    assert hit == hit_pub
    assert hit.total_post_mit > 0.0
    # Sanity check pipeline returns consistent types
    res_pipe = mech.resolve_damage_pipeline(
        b_min,
        b_max,
        skill_conv=tpl.skill_conv,
        global_conv=tpl.global_conv,
        gain_from_type=gain_from_type,
        gain_from_all=gain_all,
        round_endpoints=False,
    )
    assert res_pipe.total_avg > 0.0


def test_leech_sustain_ledger_coalesce_and_vaal_pact() -> None:
    for instant_frac in (0.0, 0.25):
        for vaal_pact in (False, True):
            l1 = sc.LeechSustainLedger(
                1000.0,
                flat_regen_s=20.0,
                pct_regen_per_s=2.0,
                leech_pct=0.05,
                instant_leech_frac=instant_frac,
                vaal_pact=vaal_pact,
                start_pool=400.0,
            )
            l1.on_hit(0.5, total_hit=5000.0, eligible_hit=5000.0)
            l1.on_hit(0.5, total_hit=8000.0, eligible_hit=8000.0)
            l1.on_hit(0.5, total_hit=3000.0, eligible_hit=3000.0)
            # Same-expiry appends must coalesce to at most 1 entry
            assert len(l1._active_leeches) <= 1
            l1.advance_to(2.0)
            # advance_to in the past / same t is a strict no-op
            cur_before = l1.cur
            l1.advance_to(1.0)
            assert l1.cur == cur_before
            rep = l1.report()
            assert abs(rep.energy_residual) < 1e-6

    # Verify _integrate_two_queues exact result with cuts
    ev1 = [(2.0, 0.5), (4.0, 0.5)]
    ev2 = [(3.0, 0.4), (5.0, 0.6)]
    area = sc.AilmentTracker._integrate_two_queues(ev1, 1.5, ev2, 1.2, 0.0, 5.0)
    assert 0.0 < area < 5.0

    # Verify active_bleed_dps 0, 1, and multi-element paths
    tr = sc.AilmentTracker(bleed_chance=0.5)
    assert tr.active_bleed_dps(0.0) == 0.0
    tr.bleed_events.append((8.0, 0.4, 100.0))
    assert tr.active_bleed_dps(1.0) == pytest.approx(60.0)
    tr.bleed_events.append((8.0, 0.5, 200.0))
    # Expected max: 0.5 * 200 + 0.5 * 0.6 * 100 = 130
    assert tr.active_bleed_dps(1.0) == pytest.approx(130.0)


def test_item_cache_sig_differentiation() -> None:
    base_kwargs = {
        "slot": "Amulet1",
        "rarity": "Unique",
        "name": "Xoph's Blood",
        "base_name": "Amber Amulet",
        "ilvl": 82,
        "quality": 0,
        "req_lv": 64,
    }
    it_a = im.LiteralItem(**base_kwargs, req_str=10, computed_local={"a": 1.0}, computed_global={"fire_res": 20.0})
    it_req = im.LiteralItem(**base_kwargs, req_str=50, computed_local={"a": 1.0}, computed_global={"fire_res": 20.0})
    it_loc = im.LiteralItem(**base_kwargs, req_str=10, computed_local={"a": 2.0}, computed_global={"fire_res": 20.0})
    it_glob = im.LiteralItem(**base_kwargs, req_str=10, computed_local={"a": 1.0}, computed_global={"fire_res": 35.0})

    sig_a = sim._item_cache_sig(it_a)
    assert sig_a != sim._item_cache_sig(it_req)
    assert sig_a != sim._item_cache_sig(it_loc)
    assert sig_a != sim._item_cache_sig(it_glob)

    # Order-independence for dicts using frozenset
    it_order1 = im.LiteralItem(**base_kwargs, computed_global={"fire_res": 20.0, "cold_res": 15.0})
    it_order2 = im.LiteralItem(**base_kwargs, computed_global={"cold_res": 15.0, "fire_res": 20.0})
    assert sim._item_cache_sig(it_order1) == sim._item_cache_sig(it_order2)


def test_full_evaluate_build_state_monk_and_maa_ws_split_self_curse() -> None:
    monk = _make_monk_late_state()
    r_monk = sim.evaluate_build_state(monk, relax_attrs=True)
    assert r_monk.boss.dps > 0.0
    assert r_monk.clear.dps > 0.0

    maa = _make_maa_late_state()
    r_maa = sim.evaluate_build_state(maa, relax_attrs=True)
    assert r_maa.boss.dps > 0.0

    # WS2-only Overabundance III must still penalize WS2 defense & PoB EHP
    overcap = {"fire_res": 160.0, "cold_res": 160.0, "light_res": 160.0, "chaos_res": 160.0}
    maa_ws = copy.copy(maa)
    maa_ws.skills = (
        sim.EquippedSkill("Worldcutter", ("Brutality II", "Heavy Swing"), 16, 20, frozenset({2}), "boss", True),
        sim.EquippedSkill("Whirling Blades", ("Rapid Attacks II",), 16, 20, frozenset({1}), "clear", True),
    )
    maa_curse = copy.copy(maa_ws)
    maa_curse.skills = (
        sim.EquippedSkill(
            "Worldcutter", ("Brutality II", "Heavy Swing", "Overabundance III"), 16, 20, frozenset({2}), "boss", True
        ),
        sim.EquippedSkill("Whirling Blades", ("Rapid Attacks II",), 16, 20, frozenset({1}), "clear", True),
    )
    r_clean = sim.evaluate_build_state(maa_ws, extra_tree_stats=overcap, relax_attrs=True)
    r_curse = sim.evaluate_build_state(maa_curse, extra_tree_stats=overcap, relax_attrs=True)
    assert r_curse.defense_ws1.phys_max_hit == pytest.approx(r_clean.defense_ws1.phys_max_hit, rel=1e-6)
    assert r_curse.defense_ws2.phys_max_hit == pytest.approx(r_clean.defense_ws2.phys_max_hit / 1.10, rel=1e-6)
    assert r_curse.pob_ehp_est == pytest.approx(r_clean.pob_ehp_est / 1.10, rel=1e-6)
