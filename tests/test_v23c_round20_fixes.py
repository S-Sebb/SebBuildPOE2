"""Regression tests for Wave 23c Round 20 bug fixes."""

from __future__ import annotations

import dataclasses
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import audit as uaudit
from sebbuild_poe2.unified import build_intel as bi
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs_u
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified import specs as uspecs
from sebbuild_poe2.unified import uniques_engine as ue


def _base_state(build_id: str = "chayula_dagger", stage_idx: int = 7) -> sim.BuildState:
    spec = uspecs.get_build_spec(build_id)
    stage = uspecs.DEFAULT_STAGES[stage_idx]
    return sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id="",
        asc_nodes=(),
        shared_nodes=(spec.tree_root,),
        ws1_nodes=(),
        ws2_nodes=(),
        items={},
        skills=(),
    )


def test_r20_sim_phys_taken_as_and_chayula_no_double_count_and_goregirdle() -> None:
    st = _base_state()
    ws0 = sim.resolve_character_stats(st, 1)
    ws_base = replace(
        ws0,
        chaos_inoculation=False,
        max_life=3000.0,
        unreserved_max_life=3000.0,
        max_es=0.0,
        armour=0.0,
        evasion_effective=0.0,
        flat_deflection_rating=0.0,
        fire_res_raw=120.0,
        cold_res_raw=120.0,
        light_res_raw=120.0,
        chaos_res_raw=0.0,
        gear_stats={},
        tree_stats={},
    )
    d_none = sim._compute_defense_for_ws(st, ws_base)
    d_light = sim._compute_defense_for_ws(st, replace(ws_base, gear_stats={"phys_taken_as_light": 50.0}))
    d_cold = sim._compute_defense_for_ws(st, replace(ws_base, gear_stats={"phys_taken_as_cold": 50.0}))
    d_chaos = sim._compute_defense_for_ws(
        st,
        replace(ws_base, chaos_res_raw=75.0, gear_stats={"phys_taken_as_chaos": 50.0}),
    )
    assert d_light.phys_max_hit > d_none.phys_max_hit
    assert d_cold.phys_max_hit > d_none.phys_max_hit
    assert d_chaos.phys_max_hit > d_none.phys_max_hit

    # Chayula's Gift (59759) already puts phys_taken_as_chaos=20.0 in tree_stats; must not double-count to 40%.
    ws_cg = replace(ws_base, chayulas_gift=True, tree_stats={"phys_taken_as_chaos": 20.0})
    assert sim._phys_taken_as_chaos_frac(ws_cg) == pytest.approx(0.20)

    # Goregirdle (50% max PDR) applies only to unconverted Physical fraction.
    ws_gore = replace(ws_base, armour=100000.0, max_phys_dr_cap=50.0)
    assert sim._compute_defense_for_ws(st, ws_gore).phys_max_hit == pytest.approx(6000.0, rel=1e-4)
    ws_gore_f = replace(ws_gore, gear_stats={**ws_gore.gear_stats, "phys_taken_as_fire": 50.0})
    assert sim._compute_defense_for_ws(st, ws_gore_f).phys_max_hit == pytest.approx(8000.0, rel=1e-4)
    ws_gore_ci_cg = replace(
        ws_gore,
        chaos_inoculation=True,
        max_life=1.0,
        unreserved_max_life=1.0,
        max_es=3000.0,
        chayulas_gift=True,
        tree_stats={"phys_taken_as_chaos": 20.0},
    )
    assert sim._compute_defense_for_ws(st, ws_gore_ci_cg).phys_max_hit == pytest.approx(7502.5, rel=1e-4)


def test_r20_sim_es_bypass_chaos_2x_and_ws3_ci_skip() -> None:
    st = _base_state()
    ws0 = sim.resolve_character_stats(st, 1)
    ws_b = replace(
        ws0,
        chaos_inoculation=False,
        max_es=8000.0,
        max_life=1000.0,
        unreserved_max_life=1000.0,
        armour=0.0,
        evasion_effective=0.0,
        flat_deflection_rating=0.0,
        has_brass_dome=True,
        fire_res_raw=45.0,
        cold_res_raw=45.0,
        light_res_raw=45.0,
        chaos_res_raw=0.0,
        gear_stats={"damage_bypasses_es_pct": 10.0},
        tree_stats={},
    )
    dsum_b = sim._compute_defense_for_ws(st, ws_b)
    ehp = sim._estimate_pob2_total_ehp(dsum_b, ws_b, is_campaign=False, include_combat_mods=True)
    assert ehp == pytest.approx(8333.33, rel=1e-3)

    # ws3_stats is None: WS3-only skill with Lifetap must not falsely trip WS1 CI fatal life cost.
    st_ci = replace(
        st,
        shared_nodes=(st.spec.tree_root, sim.KS_CHAOS_INOCULATION),
        ws3_nodes=(),
        skills=(
            sim.EquippedSkill("Whirling Blades", (), 20, 0, frozenset({1, 2}), "clear", True),
            sim.EquippedSkill("Shadow Assault", ("Lifetap",), 20, 0, frozenset({3}), "utility", True),
        ),
    )
    res_ci = sim.evaluate_build_state(st_ci)
    assert res_ci.ws3_stats is None
    assert not any("fatal 1-Life cost" in v for v in res_ci.violations)


def test_r20_optimizer_state_has_ci_ws_scoped() -> None:
    st = _base_state()
    for field_name in ("ws1_nodes", "ws2_nodes", "ws3_nodes"):
        st_ci = replace(st, **{field_name: (sim.KS_CHAOS_INOCULATION,)})
        assert opt._state_has_ci(st_ci) is True
    assert opt._state_has_ci(st) is False


def test_r20_tree_parser_all_12_fixes_and_zero_value_audits() -> None:
    with open("data/reference/tree-1.0.0.json") as f:
        raw = json.load(f)["nodes"]
    prof_all = tp.BuildArchetypeProfile(
        **{f.name: True for f in dataclasses.fields(tp.BuildArchetypeProfile) if f.default in (True, False)}
    )
    for nid in ("35048", "43650", "21070", "64321"):
        p = tp.parse_single_node(nid, raw[nid], prof_all)
        expected_uncond = 10.0 if nid == "43650" else None
        assert p.offence.get("crit_multi") == expected_uncond
        assert "crit_multi_vs_stunned" in p.conditionals

    p_ie = tp.parse_single_node("57819", raw["57819"], prof_all)
    assert "skill_speed" not in p_ie.offence and "crit_chance_inc" not in p_ie.offence
    assert p_ie.conditionals["skill_speed_per_green_support"] == 6.0
    assert p_ie.conditionals["crit_chance_per_blue_support"] == 20.0

    p_kill = tp.parse_single_node("35187", raw["35187"], prof_all)
    assert "skill_speed" not in p_kill.offence
    assert p_kill.conditionals["skill_speed_open_weakness_presence"] == 40.0

    p_idol = tp.parse_single_node("56489", raw["56489"], prof_all)
    assert "spirit_res_eff" not in p_idol.sustain
    assert "minus_all_elemental_res" not in p_idol.downsides
    assert p_idol.conditionals["spirit_res_eff_per_idol"] == 2.0
    assert p_idol.downsides["minus_all_elemental_res_per_non_idol_augment"] == 4.0

    p_pf = tp.parse_single_node("28153", raw["28153"], prof_all)
    assert "damage_taken_red_pct" not in p_pf.defence
    assert p_pf.conditionals["phased_form_initial_less_dmg_pct"] == 30.0
    assert p_pf.downsides["delayed_hit_damage_taken_pct"] == 30.0
    assert p_pf.unparsed_lines == ()

    for nid in ("13108", "49543"):
        assert "attack_speed" not in tp.parse_single_node(nid, raw[nid], prof_all).offence
    assert "glory_gen_inc" not in tp.parse_single_node("40687", raw["40687"], prof_all).utility

    assert tp.parse_single_node("37778", raw["37778"], prof_all).sustain["spirit_res_eff"] == 20.0
    for nid in ("41861", "44699", "10315"):
        assert "spirit_res_eff" not in tp.parse_single_node(nid, raw[nid], prof_all).sustain
    assert tp.parse_single_node("41861", raw["41861"], prof_all).downsides["less_spirit_res_eff"] == 20.0

    for nid in ("52374", "31964", "27049", "50522"):
        p_t = tp.parse_single_node(nid, raw[nid], prof_all)
        assert "cost_efficiency" not in p_t.sustain and "mana_cost_eff" not in p_t.sustain

    p_cr = tp.parse_single_node("42660", raw["42660"], prof_all)
    assert "attack_speed" not in p_cr.offence
    assert p_cr.conditionals["minion_as_per_rage"] == 2.0

    for nid in ("58848", "58644", "10576"):
        p_bl = tp.parse_single_node(nid, raw[nid], prof_all)
        assert "bleed_mag_inc" not in p_bl.offence
        assert p_bl.conditionals["attack_dmg_vs_bleeding"] == 12.0

    assert "extra_phys_cold" not in tp.parse_single_node("64415", raw["64415"], prof_all).offence
    assert "extra_phys_light" not in tp.parse_single_node("56767", raw["56767"], prof_all).offence

    p_rts = tp.parse_single_node("23352", raw["23352"], prof_all)
    assert "inc_chaos" not in p_rts.offence
    assert p_rts.clear["on_kill_explode_chance"] == 33.0

    for prof in (tp.INVOKER_DAGGER_PROFILE, tp.MAA_2H_SWORD_PROFILE):
        assert ta.audit_tree_zero_value(prof).passed


def test_r20_core_roll_policy_and_solver() -> None:
    # roll_policy: whitespace normalization on unobtainable augments
    assert rp.is_unobtainable_augment_1_0("vision  rune") is True

    # exact_tree_solver: unlock_prereqs containing root_s
    g = tg.TreeGraph.__new__(tg.TreeGraph)
    g.eff_nodes = {"1": {"name": "Start"}, "2": {"name": "SmallA"}, "3": {"name": "SmallB"}}
    g.adj = {"1": ["2", "3"], "2": ["1"], "3": ["1"]}
    g.unlock_prereqs = {"3": frozenset({"1"})}
    g.roots = ("1",)
    g.attr_nodes = frozenset()
    g.important_nodes = frozenset({"2", "3"})
    g.satisfies_unlock_constraints = lambda s: all(r <= set(s) for k, r in g.unlock_prereqs.items() if k in s)
    assert ets.enumerate_all_legal_1for1_swaps(["2"], "1", g) == [("2", "3")]


def test_r20_catalog_gear_synth_build_intel_and_audit() -> None:
    convs = {
        nm: sp.skill_conversions
        for nm, g in sorted(cat.gm.load_all_gem_meta().items())
        if not g.is_support and (sp := cat.load_skill_spec(nm)).skill_conversions
    }
    assert convs == {
        "Blade Conduit": {"physical": {"lightning": 1.0}},
        "Charged Slash": {"physical": {"lightning": 0.75}},
        "Fangs of Agnar": {"physical": {"cold": 0.7}},
        "Hand of Chayula": {"physical": {"chaos": 0.73}},
        "Lightning Arrow": {"physical": {"lightning": 0.8}},
    }
    km = cat.get_support_effect("Kaom's Madness")
    assert km.more_damage == pytest.approx(1.0)
    assert km.more_hit_dmg == pytest.approx(0.8)

    # gear_synth.synthesize_corrupted_implicit_upgrade preserves unique metadata & defers unparsed unique_lines
    stg = uspecs.DEFAULT_STAGES[-1]
    for slot, uname in (
        ("BodyArmour1", "Morior Invictus"),
        ("Offhand1", "Svalinn"),
        ("Ring1", "Original Sin"),
        ("Helm1", "Alpha's Howl"),
    ):
        u_it = next(
            it_u
            for it_u, _c_u, _m_u in ue.synthesize_unique_variants(uname, slot, stg, stat_weights={})
            if not it_u.is_corrupted
        )
        upgs = gs_u.synthesize_corrupted_implicit_upgrade(
            slot,
            u_it,
            stg,
            stat_weights={
                "life_flat": 1.0,
                "es_flat": 1.0,
                "fire_res": 1.0,
                "cold_res": 1.0,
                "light_res": 1.0,
                "chaos_res": 1.0,
                "str": 1.0,
                "dex": 1.0,
                "int": 1.0,
            },
            top_k=3,
        )
        assert upgs, f"Expected corrupted upgrades for {uname}"
        if uname == "Morior Invictus":
            assert all("socket_count" in u.computed_global and "_unique_price_div" in u.computed_global for u in upgs)

    # build_intel orphaned disconnected_nodes
    st_disc_ir = replace(_base_state(stage_idx=-1), disconnected_nodes=("28492",))
    assert not any(f.code == "IRON_REFLEXES_NO_EVADE_DEFLECT" for f in bi.diff_build_invariants(None, st_disc_ir))

    # audit FORCED_ZERO_ELE_RES checks WS3
    st_au = _base_state()
    base_ev = sim.evaluate_build_state(st_au)
    ws3_a = replace(
        base_ev.ws1_stats,
        weapon_set=3,
        equipped_prims=(
            ("FakeZeroRes", {"type": "res_override_or_cap", "params": {"element": "fire", "set_value": 0.0}}),
        ),
    )
    fake_sim = replace(base_ev, ws3_stats=ws3_a)
    fake_sr = SimpleNamespace(state=st_au, pob_ehp_ws1=None, pob_ehp_ws2=None)
    au_findings: list[uaudit.AuditFinding] = []
    uaudit._audit_pillar_1_legality(fake_sr, fake_sim, au_findings)  # type: ignore[arg-type]
    assert any(f.code == "FORCED_ZERO_ELE_RES" and "WS3" in f.message for f in au_findings)
