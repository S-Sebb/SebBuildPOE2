from __future__ import annotations

from dataclasses import fields, replace
from types import SimpleNamespace

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import build_intel as bi
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import (
    sim,
    specs,
)
from sebbuild_poe2.unified import uniques_engine as ue


def _minimal_state(
    spec: specs.BuildSpec = specs.CHAYULA_DAGGER_SPEC,
    stage_name: str = "late",
    **kw: object,
) -> sim.BuildState:
    base = {
        "spec": spec,
        "stage": spec.stage(stage_name),
        "ascendancy_id": "Monk3" if spec is specs.CHAYULA_DAGGER_SPEC else "Duelist1",
        "shared_nodes": (spec.tree_root,),
        "ws1_nodes": (),
        "ws2_nodes": (),
        "ws3_nodes": (),
        "disconnected_nodes": (),
        "asc_nodes": (),
        "items": {},
        "skills": (),
        "jewels": {},
    }
    base.update(kw)
    return sim.BuildState(**base)  # type: ignore[arg-type]


def test_r21_resolve_character_stats_spirit_primitives_use_real_ledger() -> None:
    sands_it = im.LiteralItem(
        slot="BodyArmour1",
        name="The Sands of Time",
        rarity="Unique",
        base_name="Waxed Jacket",
        ilvl=80,
        req_lv=1,
        quality=0,
        unique_lines=["10% increased Spell Damage per 10 Unreserved Spirit"],
        computed_global={"spirit": 100.0},
    )
    st_sands = _minimal_state(
        items={"BodyArmour1": sands_it},
        skills=(
            sim.EquippedSkill("Time of Need", (), gem_lv=20, quality=0, role="utility", weapon_sets=frozenset({1})),
        ),
    )
    ws_sands = sim.resolve_character_stats(st_sands, 1, extra_tree_stats={"less_spirit": 70.0})
    led_sands = sim._compute_spirit_for_ws(st_sands, ws_sands)
    assert led_sands.total_capacity == 60
    assert led_sands.unreserved_spirit == 30
    assert ws_sands.gear_stats.get("inc_spell", 0.0) == pytest.approx(30.0)

    tl_it = im.LiteralItem(
        slot="Offhand1",
        name="Threaded Light",
        rarity="Unique",
        base_name="Woven Focus",
        ilvl=80,
        req_lv=1,
        quality=0,
        unique_lines=["10% increased Spell Damage per 10 Spirit"],
        computed_global={"spirit": 100.0},
    )
    st_tl = _minimal_state(items={"Offhand1": tl_it})
    ws_tl = sim.resolve_character_stats(
        st_tl, 1, extra_tree_stats={"less_spirit": 50.0, "no_spirit_from_equipment": 1.0}
    )
    led_tl = sim._compute_spirit_for_ws(st_tl, ws_tl)
    assert led_tl.total_capacity == 50
    assert ws_tl.gear_stats.get("inc_spell", 0.0) == pytest.approx(50.0)


def test_r21_open_wound_ii_bleed_duration_not_double_counted() -> None:
    st = _minimal_state(
        spec=specs.MAA_SWORD_SPEC,
        skills=(
            sim.EquippedSkill(
                "Worldcutter", ("Open Wound II",), gem_lv=20, quality=20, role="boss", weapon_sets=frozenset({1})
            ),
        ),
    )
    ws = sim.resolve_character_stats(st, 1)
    mon = sim._monster_for_context(st.stage, "boss")
    sel = sim._select_timeline_skills(st, ws, mon, "boss", 60.0, None)
    assert sel["tracker"].bleed_dur_mult == pytest.approx(1.15)
    tpl = sim._build_skill_hit_template(ws, st.skills[0], context="boss")
    assert tpl.bleed_duration_inc == pytest.approx(0.15)


def test_r21_chaos_max_hit_es_bypass_uses_2x_es_pool() -> None:
    st = _minimal_state()
    ws = sim.resolve_character_stats(st, 1)
    ws_0 = replace(
        ws,
        chaos_inoculation=False,
        max_life=1000.0,
        max_es=8000.0,
        armour=0.0,
        evasion_base=0.0,
        evasion_pre_pmfh=0.0,
        evasion_effective=0.0,
        flat_deflection_rating=0.0,
        fire_res_raw=0.0,
        cold_res_raw=0.0,
        light_res_raw=0.0,
        chaos_res_raw=0.0,
        tree_stats={**ws.tree_stats, "damage_bypasses_es_pct": 0.0},
        gear_stats={**ws.gear_stats, "damage_bypasses_es_pct": 0.0},
        has_atziris_disdain=False,
    )
    ws_20 = replace(ws_0, tree_stats={**ws_0.tree_stats, "damage_bypasses_es_pct": 20.0})
    dsum_0 = sim._compute_defense_for_ws(st, ws_0, bare_pob=True)
    dsum_20 = sim._compute_defense_for_ws(st, ws_20, bare_pob=True)
    assert dsum_0.chaos_max_hit == pytest.approx(5000.0, rel=1e-3)
    assert dsum_20.chaos_max_hit == pytest.approx(5000.0, rel=1e-3)


def test_r21_j_toks_covers_all_standard_rare_jewel_keys() -> None:
    pool = je.load_standard_rare_jewel_pool()
    excl = [
        (bt, k)
        for bt in ("Ruby", "Emerald", "Sapphire")
        for k in pool.get(bt, {})
        if not any(t in k for t in opt._J_TOKS)
    ]
    assert excl == []
    assert {"mom", "flask", "cost", "inc_as", "inc_ms", "inc_proj", "inc_empowered"} <= set(opt._J_TOKS)


def test_r21_fill_unspent_passives_and_sockets_respect_min_fun(monkeypatch: pytest.MonkeyPatch) -> None:
    # _fill_empty_item_sockets must not pick a higher-obj rune that fails min_fun.
    stg = replace(specs.CHAYULA_DAGGER_SPEC.stage("late"), min_fun_criteria=2)
    body = im.LiteralItem(
        slot="BodyArmour1",
        name="Test Body",
        rarity="Rare",
        base_name="Waxed Jacket",
        ilvl=80,
        req_lv=1,
        quality=0,
        augments=[],
        computed_global={"socket_count": 2.0},
    )
    st = _minimal_state(stage_name="late", items={"BodyArmour1": body})
    st.stage = stg
    base_res = SimpleNamespace(legal=True, violations=(), objective=10.0, fun_criteria_met=2)

    def _fake_eval(cand_st: sim.BuildState) -> SimpleNamespace:
        augs = cand_st.items["BodyArmour1"].augments
        if not augs:
            return base_res
        if any("Body" in a for a in augs):
            return SimpleNamespace(legal=True, violations=(), objective=11.0, fun_criteria_met=1)
        return SimpleNamespace(legal=True, violations=(), objective=10.5, fun_criteria_met=2)

    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval)
    monkeypatch.setattr(opt, "_whole_build_cost_within_budget", lambda *_a, **_k: (True, 0.0, None))
    out_st, out_res, _ = opt._fill_empty_item_sockets(st, base_res)  # type: ignore[arg-type]
    assert out_res.fun_criteria_met >= 2
    assert not any("Body" in a for a in out_st.items["BodyArmour1"].augments)


def test_r21_tree_parser_and_bridge_fixes() -> None:
    bool_kwargs = {f.name: True for f in fields(tp.BuildArchetypeProfile) if f.type is bool or f.type == "bool"}
    broad = tp.BuildArchetypeProfile(**bool_kwargs)
    parsed = tp.parse_tree_nodes(broad)

    assert "reduced_magnitude_of_poison_you_inflict" in psb.COMMON_DOWNSIDE_RULES
    assert "life_pct" not in parsed["57002"].defence
    assert "impale_effect_inc" not in parsed["41601"].offence
    assert "impale_effect_inc" not in parsed["57538"].offence
    for nid in ("15809", "18160", "26945", "34199", "43557", "31175", "57785", "27417", "65256"):
        assert "crit_multi" not in parsed[nid].offence, nid
    for nid in ("17394", "45530"):
        assert "stun_buildup_inc" not in parsed[nid].offence, nid
    for nid in ("42660", "52348"):
        assert "rage_effect_or_gain" not in parsed[nid].offence, nid
    assert "inc_dmg_per_red_support" not in parsed["57819"].offence
    assert parsed["57819"].conditionals.get("inc_dmg_per_red_support") == 20.0

    for prof in (tp.INVOKER_DAGGER_PROFILE, tp.MAA_2H_SWORD_PROFILE):
        rep = ta.audit_tree_zero_value(prof)
        assert rep.passed and not rep.unexplained_zero_nodes and not rep.unparsed_line_nodes


def test_r21_catalog_primary_card_and_gear_synth_unique_corrupt_and_build_intel_ir() -> None:
    # Slice 17: primary_card excludes secondary stat-set base_crit_pct & duration_s
    ap = cat.load_skill_spec("Arcane Parry")
    assert ap.base_crit_pct is None or ap.base_crit_pct == 0.0
    assert ap.duration_s == 0.0

    # Slice 18: gear_synth updates _unique_price_div, _unique_price_includes_corrupt, _unique_has_vaal_extra_socket
    chase = specs.CHAYULA_DAGGER_SPEC.stage("chase")
    u_cands, _ = ue.synthesize_unique_variants("Morior Invictus", "BodyArmour1", chase, stat_weights={})
    base_u = next(it for it in u_cands if not it.is_corrupted)
    corrupted = gs.synthesize_corrupted_implicit_upgrade("BodyArmour1", base_u, chase, {"life": 1.0}, top_k=5)
    assert corrupted
    for cu in corrupted:
        assert cu.computed_global.get("_unique_price_includes_corrupt") == 1.0
        assert float(cu.computed_global.get("_unique_price_div", 0.0)) > float(
            base_u.computed_global.get("_unique_price_div", 0.0)
        )
        if cu.computed_global.get("corrupted_extra_socket", 0.0) > 0.0:
            assert cu.computed_global.get("_unique_has_vaal_extra_socket") == 1.0

    # Slice 19: build_intel detects FleshCrucibleJewel("Iron Reflexes")
    fc_ir = je.FleshCrucibleJewel(
        socket_nid="2491",
        keystone_name="Iron Reflexes",
        penalty_type="less_defences",
        penalty_pct=15.0,
    )
    st_ir = _minimal_state(jewels={"2491": fc_ir})
    codes = {f.code for f in bi.diff_build_invariants(None, st_ir)}
    assert "IRON_REFLEXES_NO_EVADE_DEFLECT" in codes
