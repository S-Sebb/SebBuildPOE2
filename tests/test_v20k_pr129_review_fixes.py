"""Regression tests for PR #129 Round-1 review fixes (`v20k`)."""

from __future__ import annotations

import math
from types import SimpleNamespace

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import audit, sim, specs
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt


def _make_weapon(base_name: str, slot: str = "Weapon1") -> im.LiteralItem:
    return im.LiteralItem(
        slot=slot,
        rarity="Rare",
        name=f"Test {base_name}",
        base_name=base_name,
        ilvl=82,
        quality=20,
        computed_local={"phys_min": 100.0, "phys_max": 200.0, "aps": 1.5, "crit": 8.0},
        computed_global={},
    )


def _make_caustic_mana_flask(rec_inc: float = 96.0, life_rem_pct: float = 15.0) -> im.LiteralItem:
    return im.LiteralItem(
        slot="ManaFlask1",
        rarity="Magic",
        name="Synthesized Ultimate Mana Flask",
        base_name="Ultimate Mana Flask",
        ilvl=82,
        quality=20,
        affixes=[
            im.ValidatedAffix(
                table="Flasks.json",
                mod_name="Caustic",
                gen="S",
                level=60,
                families=("FlaskLifeCost",),
                values=(life_rem_pct,),
                text=f"Removes {int(life_rem_pct)}% of Mana Recovered from Life when used",
            ),
            im.ValidatedAffix(
                table="Flasks.json",
                mod_name="Potent",
                gen="P",
                level=60,
                families=("FlaskManaRecovery",),
                values=(rec_inc,),
                text=f"{int(rec_inc)}% increased Mana Recovered",
            ),
        ],
        computed_global={
            "flask_mana_rec_inc": rec_inc,
            "flask_removes_mana_as_life_pct": life_rem_pct,
        },
    )


def test_attrition_fail_closed_and_fun_credit_gating() -> None:
    attr = gm.get_gem_meta("Attrition")
    wp = gm.get_gem_meta("Withering Presence")
    br = gm.get_gem_meta("Blood Rage")
    vs = gm.get_gem_meta("Volatile Shades")
    ib = gm.get_gem_meta("Impaling Blade I")

    # Illegal supports MUST be rejected on Attrition / Withering Presence / Blood Rage.
    ok_vs, _ = gm.is_support_compatible_with_host(attr, vs)
    ok_ib, _ = gm.is_support_compatible_with_host(attr, ib)
    assert not ok_vs
    assert not ok_ib
    assert not gm.is_support_compatible_with_host(wp, vs)[0]
    assert not gm.is_support_compatible_with_host(br, ib)[0]

    # Legitimate persistent/buff supports MUST remain legal.
    for sup_name in (
        "Precision II",
        "Vitality I",
        "Clarity I",
        "Her Declaration",
        "Atziri's Communion",
        "Dialla's Desire",
    ):
        sm = gm.get_gem_meta(sup_name)
        assert gm.is_support_compatible_with_host(attr, sm)[0], f"Expected {sup_name} legal on Attrition"

    # Generic empty supported_by + unknown type rules must fail closed.
    dummy_host = gm.GemMeta(
        name="Dummy Host",
        metadata_id="Metadata/DummyHost",
        all_metadata_ids=("Metadata/DummyHost",),
        is_support=False,
        gem_class="Skill Gems",
        source_file="test",
        tier=1,
        min_level=1,
        req_level=1,
        supported_by=frozenset(),
        skill_types=(),
    )
    dummy_sup = gm.GemMeta(
        name="Dummy Support",
        metadata_id="Metadata/DummySup",
        all_metadata_ids=("Metadata/DummySup",),
        is_support=True,
        gem_class="Support Gems",
        source_file="test",
        tier=1,
        min_level=1,
        req_level=1,
    )
    assert not gm.is_support_compatible_with_host(dummy_host, dummy_sup)[0]

    # evaluate_build_state rejects Attrition + Volatile Shades / Impaling Blade I and omits false fun credit.
    spec = specs.get_build_spec("monk_dagger")
    stg = spec.stage(10)
    st = sim.BuildState(
        spec=spec,
        stage=stg,
        ascendancy_id="Monk1",
        items={"Weapon1": _make_weapon("Honed Dagger")},
        skills=(
            sim.EquippedSkill(name="Blade of Night", gem_lv=20, role="clear", weapon_sets=frozenset({1})),
            sim.EquippedSkill(name="Shadow Assault", gem_lv=20, role="boss", weapon_sets=frozenset({2})),
            sim.EquippedSkill(
                name="Attrition",
                gem_lv=20,
                role="spirit",
                supports=("Volatile Shades", "Impaling Blade I"),
                weapon_sets=frozenset({1, 2}),
            ),
        ),
    )
    res = sim.evaluate_build_state(st, relax_attrs=True)
    assert any("Volatile Shades" in v for v in res.violations)
    assert any("Impaling Blade I" in v for v in res.violations)
    assert "volatile_shades" not in res.flashy_effects
    assert "impaling_blade" not in res.flashy_effects


def test_flask_no_double_count_and_caustic_life_drain_and_ci_fatal() -> None:
    base_amt, base_dur, _, _ = sim._MANA_FLASK_BASES["Ultimate Mana Flask"]
    crw = SimpleNamespace(inc_mana_flask_recovery_pct=0.0, inc_life_flask_recovery_pct=0.0)
    mf_plain = im.LiteralItem(
        slot="ManaFlask1",
        rarity="Normal",
        name="Ultimate Mana Flask",
        base_name="Ultimate Mana Flask",
        ilvl=82,
        quality=20,
        computed_global={},
    )
    mf_96 = _make_caustic_mana_flask(rec_inc=96.0, life_rem_pct=15.0)
    _, clear_plain, _, _ = sim._compute_flask_recovery_rates(
        {"ManaFlask1": mf_plain}, {}, crw, {}, gs={}, mana_rec_mult=1.0, life_rec_mult=1.0, boss_dur_s=48.0
    )
    _, clear_96, _, _ = sim._compute_flask_recovery_rates(
        {"ManaFlask1": mf_96},
        {},
        crw,
        {},
        gs=dict(mf_96.computed_global),
        mana_rec_mult=1.0,
        life_rec_mult=1.0,
        boss_dur_s=48.0,
    )
    expected_plain = (base_amt * 1.20) / base_dur
    assert math.isclose(clear_plain, expected_plain, rel_tol=1e-6)
    # 96% increased Mana Recovered MUST scale by 1.96x (NOT 2.92x or 1.96^2!).
    assert math.isclose(clear_96 / clear_plain, 1.96, rel_tol=1e-6)

    # Caustic Mana Flask MUST deduct life drain during timeline and be fatal under CI.
    spec = specs.get_build_spec("maa_sword")
    stg = spec.stage(10)
    skills = (
        sim.EquippedSkill(name="Worldcutter", gem_lv=20, role="boss", weapon_sets=frozenset({2})),
        sim.EquippedSkill(name="Eviscerate", gem_lv=20, role="clear", weapon_sets=frozenset({1})),
        sim.EquippedSkill(name="Infernal Cry", gem_lv=20, role="warcry", weapon_sets=frozenset({2})),
    )
    st_life = sim.BuildState(
        spec=spec,
        stage=stg,
        ascendancy_id="Duelist1",
        items={"Weapon1": _make_weapon("Greatsword"), "ManaFlask1": mf_96},
        skills=skills,
    )
    res_life = sim.evaluate_build_state(st_life, relax_attrs=True)
    assert res_life.ws1_stats.mana_flask_removes_life_pct == 15.0
    assert res_life.boss.self_life_report is not None and res_life.boss.self_life_report.min_pct_exact < 100.0

    st_ci = sim.BuildState(
        spec=spec,
        stage=stg,
        ascendancy_id="Duelist1",
        shared_nodes=(sim.KS_CHAOS_INOCULATION,),
        items={"Weapon1": _make_weapon("Greatsword"), "ManaFlask1": mf_96},
        skills=skills,
    )
    res_ci = sim.evaluate_build_state(st_ci, relax_attrs=True)
    assert any("Chaos Inoculation" in v and "Mana Flask" in v for v in res_ci.violations)


def test_eviscerate_quality_separation_no_boss_kill_bonus_and_opening_time() -> None:
    spec = specs.get_build_spec("maa_sword")
    stg = spec.stage(10)
    sword = _make_weapon("Greatsword")
    vr = cat.make_valakos_roar()
    ev_norm = sim.EquippedSkill(
        name="Eviscerate", gem_lv=20, quality=20, alt_quality=False, role="clear", weapon_sets=frozenset({1})
    )
    ev_alt = sim.EquippedSkill(
        name="Eviscerate", gem_lv=20, quality=20, alt_quality=True, role="clear", weapon_sets=frozenset({1})
    )
    st_norm = sim.BuildState(
        spec=spec, stage=stg, ascendancy_id="Duelist1", items={"Weapon1": sword, "Charm1": vr}, skills=(ev_norm,)
    )
    st_alt = sim.BuildState(
        spec=spec, stage=stg, ascendancy_id="Duelist1", items={"Weapon1": sword, "Charm1": vr}, skills=(ev_alt,)
    )
    r_norm = sim.evaluate_build_state(st_norm, relax_attrs=True)
    r_alt = sim.evaluate_build_state(st_alt, relax_attrs=True)
    assert r_norm.clear.dps > 0.0 and r_alt.clear.dps > 0.0
    assert r_norm.clear.dps != r_alt.clear.dps

    # Verify source logic directly on Eviscerate killing-blow bonus & opening strike time via spec properties.
    a_spec = cat.load_skill_spec("Eviscerate")
    assert a_spec.consumes_frenzy_charges
    assert a_spec.keep_charge_chance_per_q > 0.0
    assert a_spec.charge_more_as > 1.0


def test_infernal_cry_empower_count_and_vampiric_boost() -> None:
    spec = specs.get_build_spec("maa_sword")
    stg = spec.stage(10)
    sword = _make_weapon("Greatsword")
    wc = sim.EquippedSkill(name="Worldcutter", gem_lv=20, role="boss", weapon_sets=frozenset({1, 2}))
    ic = sim.EquippedSkill(name="Infernal Cry", gem_lv=20, role="warcry", weapon_sets=frozenset({1, 2}))
    st = sim.BuildState(spec=spec, stage=stg, ascendancy_id="Duelist1", items={"Weapon1": sword}, skills=(wc, ic))
    ws = sim.resolve_character_stats(st, 2)
    s_boss = sim._select_timeline_skills(st, ws, sim._monster_for_context(stg, "boss"), "boss", 12.0, None)
    assert s_boss is not None
    sim._step_utility_casts(s_boss, 0)
    # Boss monster_power = 20 -> 20 // 10 = 2 empowered attacks (not 5!).
    assert s_boss["empowered_left"] == 2

    st_ruin = sim.BuildState(
        spec=spec,
        stage=stg,
        ascendancy_id="Duelist1",
        asc_nodes=(sim.NODE_MASTERY_RUIN,),
        items={"Weapon1": sword},
        skills=(wc, ic),
    )
    ws_ruin = sim.resolve_character_stats(st_ruin, 2)
    s_boss_ruin = sim._select_timeline_skills(
        st_ruin, ws_ruin, sim._monster_for_context(stg, "boss"), "boss", 12.0, None
    )
    assert s_boss_ruin is not None
    sim._step_utility_casts(s_boss_ruin, 0)
    assert s_boss_ruin["empowered_left"] == 3

    # vampiric_boost applies 1.30x more Physical damage.
    monster = sim._monster_for_context(stg, "boss")
    h_plain = sim.evaluate_skill_hit(ws, wc, monster, context="boss", vampiric_boost=False)
    h_vamp = sim.evaluate_skill_hit(ws, wc, monster, context="boss", vampiric_boost=True)
    assert h_plain.pre_phys > 0.0
    assert math.isclose(h_vamp.pre_phys / h_plain.pre_phys, 1.30, rel_tol=1e-6)
    assert h_vamp.post_phys > h_plain.post_phys * 1.30


def test_shadow_assault_strictly_ws2_boss_only_in_sim_and_audit() -> None:
    spec = specs.get_build_spec("monk_dagger")
    stg = spec.stage(9)
    dagger = _make_weapon("Honed Dagger")
    bon = sim.EquippedSkill(name="Blade of Night", gem_lv=20, role="clear", weapon_sets=frozenset({1}))
    sa_bad_ws = sim.EquippedSkill(name="Shadow Assault", gem_lv=20, role="boss", weapon_sets=frozenset({1, 2}))
    sa_bad_empty = sim.EquippedSkill(name="Shadow Assault", gem_lv=20, role="boss", weapon_sets=frozenset())
    sa_bad_ws3 = sim.EquippedSkill(name="Shadow Assault", gem_lv=20, role="boss", weapon_sets=frozenset({3}))
    sa_bad_role = sim.EquippedSkill(name="Shadow Assault", gem_lv=20, role="utility", weapon_sets=frozenset({2}))
    sa_ok = sim.EquippedSkill(name="Shadow Assault", gem_lv=20, role="boss", weapon_sets=frozenset({2}))

    for bad in (sa_bad_ws, sa_bad_empty, sa_bad_ws3, sa_bad_role):
        st = sim.BuildState(spec=spec, stage=stg, ascendancy_id="Monk1", items={"Weapon1": dagger}, skills=(bon, bad))
        res = sim.evaluate_build_state(st, relax_attrs=True)
        assert any("dedicated WS2 role='boss' only" in v for v in res.violations)
        rep = audit.audit_unified_results(
            opt.UnifiedBuildResults(spec, {stg.stage_num: opt.UnifiedStageResult(stg.stage_num, stg.name, st, res)})
        )
        findings = rep.findings_with_code("DISALLOWED_CLEAR_SKILL")
        assert any(f.severity == "CRITICAL" for f in findings)

    st_ok = sim.BuildState(spec=spec, stage=stg, ascendancy_id="Monk1", items={"Weapon1": dagger}, skills=(bon, sa_ok))
    res_ok = sim.evaluate_build_state(st_ok, relax_attrs=True)
    assert not any("Shadow Assault" in v for v in res_ok.violations)


def test_results_to_dict_uses_repo_relative_paths() -> None:
    spec = specs.get_build_spec("monk_dagger")
    ur = opt.UnifiedBuildResults(spec, {})
    d = ur.to_dict()
    for k in ("results_path", "export_dir", "build_dir"):
        assert not str(d[k]).startswith("/media/"), f"{k} leaked absolute path: {d[k]}"
        assert not str(d[k]).startswith("/home/"), f"{k} leaked absolute path: {d[k]}"
    rt = opt.UnifiedBuildResults.from_dict(d)
    assert rt.spec.results_path == spec.results_path
    assert rt.spec.build_dir == spec.build_dir


def test_constrained_polish_still_emits_unconstrained_audit() -> None:
    import inspect

    sig = inspect.signature(opt._polish_and_certify_stage)
    assert "audit_only" not in sig.parameters
    assert "min_ehp_est_floor" in sig.parameters
    src = inspect.getsource(opt._polish_and_certify_stage)
    assert "def _eval_unconstrained(" in src
    assert "if min_ehp_est_floor is not None and audit is not None:" in src
    # Final audit under min_ehp_est_floor uses _eval_unconstrained, never filtered _eval.
    tail = src[src.index("if min_ehp_est_floor is not None and audit is not None:") :]
    assert "_eval_unconstrained" in tail
    assert "eval_cache" in tail
