"""Regression tests for Wave 22j: Duelist1 lock, 6k/9k Early/Mid floors, forced 0% res ban,
Eviscerate multi-strike clear overkill cap, and complete Priority-1 Spirit skill modeling."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import audit, sim, specs
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import uniques_engine as ue


def _load_stage_state(rel_json: str, stage_name: str) -> sim.BuildState:
    res = opt.UnifiedBuildResults.load_json(Path(rel_json))
    return copy.deepcopy(res.stage(stage_name).state)


def _load_chase_state(build_id: str, rel_json: str) -> sim.BuildState:
    return _load_stage_state(rel_json, "Chase")


def test_duelist_locked_to_maa_and_early_mid_ehp_floors() -> None:
    maa = specs.get_build_spec("maa_sword")
    assert maa.allowed_ascendancies == ("Duelist1",)
    assert maa.stage("Early").min_pob_ehp == 6000.0
    assert maa.stage("Mid").min_pob_ehp == 9000.0
    assert maa.stage("Early").require_ele_res_cap is False
    assert maa.stage("Mid").require_ele_res_cap is False
    assert maa.stage("Late").min_pob_ehp == 15000.0
    assert maa.stage("Chase").min_pob_ehp == 20000.0
    assert maa.stage("Late").require_ele_res_cap is True
    assert maa.stage("Chase").require_ele_res_cap is True


def test_forced_zero_ele_res_banned_in_sim_and_audit() -> None:
    st = _load_chase_state("chayula_dagger", "builds/chayula_dagger_en/chayula_dagger_unified_results.json")
    votn = ue.synthesize_unique_item("Veil of the Night")
    st_bad = copy.copy(st)
    st_bad.items = {**st.items, "Helm1": votn}
    res = sim.evaluate_build_state(st_bad)
    assert not res.legal
    assert any("forces 0% Elemental Resistance" in v for v in res.violations)
    findings: list[audit.AuditFinding] = []
    sr = opt.UnifiedStageResult(stage_num=st_bad.stage.stage_num, stage_name=st_bad.stage.name, state=st_bad, sim=res)
    audit._audit_pillar_1_legality(sr, res, findings)
    assert any(f.code == "FORCED_ZERO_ELE_RES" and f.severity == "HIGH" for f in findings)


def test_blink_and_eternal_rage_must_be_both_weapon_sets() -> None:
    st = _load_chase_state("chayula_dagger", "builds/chayula_dagger_en/chayula_dagger_unified_results.json")
    for sk_nm, lv in (("Blink", 15), ("Eternal Rage", 18)):
        sp = cat.load_skill_spec(sk_nm)
        assert sp.must_be_both_weapon_sets is True
        st_bad = copy.copy(st)
        st_bad.skills = (
            *st.skills,
            sim.EquippedSkill(sk_nm, (), lv, 0, frozenset({2}), "spirit", True),
        )
        res = sim.evaluate_build_state(st_bad)
        assert not res.legal
        assert any(f"{sk_nm} must be active in both Weapon Sets" in v for v in res.violations)
        findings: list[audit.AuditFinding] = []
        sr = opt.UnifiedStageResult(
            stage_num=st_bad.stage.stage_num, stage_name=st_bad.stage.name, state=st_bad, sim=res
        )
        audit._audit_pillar_1_legality(sr, res, findings)
        assert any(f.code == "MUST_BE_BOTH_WEAPON_SETS" and f.severity == "HIGH" for f in findings)


def test_spirit_quality_reservation_efficiency() -> None:
    st = _load_chase_state("chayula_dagger", "builds/chayula_dagger_en/chayula_dagger_unified_results.json")
    # Remove all spirit skills to isolate exact single-skill reservation with Q0 vs Q20.
    non_sp = tuple(
        eq
        for eq in st.skills
        if not cat.load_skill_spec(eq.name).is_persistent and not cat.load_skill_spec(eq.name).is_curse
    )
    ws1_base = sim.resolve_character_stats(st, 1)
    sre = float(ws1_base.gear_stats.get("spirit_res_eff", 0.0) or 0.0) + float(
        ws1_base.tree_stats.get("spirit_res_eff", 0.0) or 0.0
    )
    for nm, base_res, q_eff in (
        ("Ghost Dance", 30.0, 0.20),
        ("Defiance Banner", 30.0, 0.10),
        ("Dread Banner", 30.0, 0.10),
        ("Blasphemy", 60.0, 0.10),
    ):
        st_q0 = copy.copy(st)
        st_q0.skills = (*non_sp, sim.EquippedSkill(nm, (), 20, 0, frozenset({1, 2}), "spirit", True))
        led_q0 = sim._compute_spirit_for_ws(st_q0, sim.resolve_character_stats(st_q0, 1))
        st_q20 = copy.copy(st)
        st_q20.skills = (*non_sp, sim.EquippedSkill(nm, (), 20, 20, frozenset({1, 2}), "spirit", True))
        led_q20 = sim._compute_spirit_for_ws(st_q20, sim.resolve_character_stats(st_q20, 1))
        exp_q20 = round(base_res / (1.0 + sre / 100.0 + q_eff))
        assert led_q20.total_reserved < led_q0.total_reserved, (
            f"{nm}: Q20 {led_q20.total_reserved} not < Q0 {led_q0.total_reserved}"
        )
        assert abs(led_q20.total_reserved - exp_q20) <= 1, (
            f"{nm}: Q20 reserved {led_q20.total_reserved}, expected ~{exp_q20} (sre={sre})"
        )


def test_wind_dancer_and_ghost_dance_credit_without_inflating_pob_ehp() -> None:
    # Hybrid EV/ES non-CI Monk Late: Wind Dancer and Ghost Dance both improve objective, NEVER pob_ehp_est.
    monk_st = _load_stage_state("builds/chayula_dagger_en/chayula_dagger_unified_results.json", "Late")
    base_sk = tuple(
        eq
        for eq in monk_st.skills
        if eq.role not in ("spirit", "banner", "herald") or eq.name in ("Into the Breach", "Herald of Chayula")
    )
    st_base = copy.copy(monk_st)
    st_base.skills = base_sk
    r_base = sim.evaluate_build_state(st_base)
    assert r_base.legal, r_base.violations

    st_wd = copy.copy(monk_st)
    st_wd.skills = (*base_sk, sim.EquippedSkill("Wind Dancer", (), 14, 20, frozenset({2}), "spirit", True))
    r_wd = sim.evaluate_build_state(st_wd)
    assert r_wd.legal, r_wd.violations
    assert r_wd.pob_ehp_est == pytest.approx(r_base.pob_ehp_est, rel=1e-9)
    assert r_wd.objective > r_base.objective + 0.0015

    st_gd = copy.copy(monk_st)
    st_gd.skills = (*base_sk, sim.EquippedSkill("Ghost Dance", (), 20, 20, frozenset({2}), "spirit", True))
    r_gd = sim.evaluate_build_state(st_gd)
    assert r_gd.legal, r_gd.violations
    assert r_gd.pob_ehp_est == pytest.approx(r_base.pob_ehp_est, rel=1e-9)
    assert r_gd.ws2_stats.max_es > 0.0
    assert r_gd.objective > r_base.objective + 0.003

    # Pure-Life ES==0 MAA Late (strip Caged Mammoth flat ES copy): Ghost Dance gives 0.0 credit!
    maa_res = opt.UnifiedBuildResults.load_json(Path("builds/maa_sword_zh_tw/maa_sword_unified_results.json"))
    maa_st = copy.deepcopy(maa_res.stage("Late").state)
    if "Gloves1" in maa_st.items:
        _gl = copy.copy(maa_st.items["Gloves1"])
        _gl.computed_global = {k: v for k, v in _gl.computed_global.items() if k != "global_flat_es"}
        maa_st.items = {**maa_st.items, "Gloves1": _gl}
    _life_cost_sups = {"Atalui's Bloodletting", "Silas' Hunger", "Lifetap"}
    maa_base_sk = tuple(
        copy.copy(eq)
        if not any(s in _life_cost_sups for s in eq.supports)
        else sim.EquippedSkill(
            eq.name,
            tuple(s for s in eq.supports if s not in _life_cost_sups),
            eq.gem_lv,
            eq.quality,
            eq.weapon_sets,
            eq.role,
            eq.enabled,
            eq.is_ascendancy_granted,
        )
        for eq in maa_st.skills
        if eq.role not in ("spirit", "banner", "herald") and eq.name != "Blood Rage"
    )
    st_maa_base = copy.copy(maa_st)
    st_maa_base.skills = maa_base_sk
    r_maa_base = sim.evaluate_build_state(st_maa_base, extra_tree_stats={"life_regen_pct": 5.0, "int": 10.0})
    assert r_maa_base.legal, r_maa_base.violations
    assert r_maa_base.ws2_stats.max_es == 0.0
    st_maa_gd = copy.copy(maa_st)
    st_maa_gd.skills = (*maa_base_sk, sim.EquippedSkill("Ghost Dance", (), 14, 20, frozenset({2}), "spirit", True))
    r_maa_gd = sim.evaluate_build_state(st_maa_gd, extra_tree_stats={"life_regen_pct": 5.0, "int": 10.0})
    assert r_maa_gd.legal, r_maa_gd.violations
    assert r_maa_gd.objective == pytest.approx(r_maa_base.objective, abs=1e-9)


def test_newly_modeled_spirit_gems_non_zero_effects() -> None:
    monk_st = _load_stage_state("builds/chayula_dagger_en/chayula_dagger_unified_results.json", "Late")
    # Keep Into the Breach & Herald of Chayula (legal baseline) and strip all other persistent buffs.
    base_sk = tuple(
        eq
        for eq in monk_st.skills
        if eq.role not in ("spirit", "banner", "herald") or eq.name in ("Into the Breach", "Herald of Chayula")
    )
    st0 = copy.copy(monk_st)
    st0.skills = base_sk
    ws0 = sim.resolve_character_stats(st0, 1)
    r0 = sim.evaluate_build_state(st0)
    assert r0.legal, r0.violations

    def _with(nm: str, lv: int = 20, q: int = 20, ws: frozenset[int] = frozenset({1, 2})) -> sim.BuildState:
        c = copy.copy(monk_st)
        c.skills = (*base_sk, sim.EquippedSkill(nm, (), lv, q, ws, "spirit", True))
        return c

    # Alchemist's Boon -> adds flask charges/s
    ws_ab = sim.resolve_character_stats(_with("Alchemist's Boon"), 1)
    assert ws_ab.alchemists_boon_cps == pytest.approx(40.0 / 60.0 + 0.10, abs=0.01)
    assert ws_ab.mana_flask_rate_boss_s >= ws0.mana_flask_rate_boss_s

    # Overwhelming Presence -> reduces enemy ailment & stun thresholds
    ws_op = sim.resolve_character_stats(_with("Overwhelming Presence"), 1)
    assert ws_op.overwhelming_less_ailment_frac > 0.20
    assert ws_op.overwhelming_less_stun_frac > 0.20

    # Elemental Conflux -> adds 1/3 expected more ele damage
    ws_ec = sim.resolve_character_stats(_with("Elemental Conflux"), 1)
    assert ws_ec.elemental_conflux_more_frac == pytest.approx((59.0 + 10.0) / 300.0, abs=0.01)

    # Trinity -> 0 on Original Sin Chaos-converted Monk; positive on ele weapon!
    ws_tr = sim.resolve_character_stats(_with("Trinity"), 1)
    assert ws_tr.trinity_more_per_30 == pytest.approx(0.06, abs=0.005)
    assert ws_tr.trinity_q_speed_inc == pytest.approx(0.15, abs=0.005)

    # Defiance Banner & Dread Banner -> combat EHP boost over Layer B baseline, bare PoB EHP unchanged
    cehp_base = sim._estimate_combat_ehp_for_ws(
        st0,
        r0.defense_ws2,
        r0.ws2_stats,
        r0.pob_ehp_est,
        is_campaign=False,
        is_boss_ws=True,
    )
    r_db = sim.evaluate_build_state(_with("Defiance Banner"))
    assert r_db.pob_ehp_est == pytest.approx(r0.pob_ehp_est, rel=1e-9)
    assert (
        sim._estimate_combat_ehp_for_ws(
            _with("Defiance Banner"),
            r_db.defense_ws2,
            r_db.ws2_stats,
            r_db.pob_ehp_est,
            is_campaign=False,
            is_boss_ws=True,
        )
        > cehp_base
    )
    r_drb = sim.evaluate_build_state(_with("Dread Banner"))
    assert r_drb.pob_ehp_est == pytest.approx(r0.pob_ehp_est, rel=1e-9)
    assert (
        sim._estimate_combat_ehp_for_ws(
            _with("Dread Banner"),
            r_drb.defense_ws2,
            r_drb.ws2_stats,
            r_drb.pob_ehp_est,
            is_campaign=False,
            is_boss_ws=True,
        )
        > cehp_base
    )
    assert r_drb.ws1_stats.mana_flask_rate_boss_s >= ws0.mana_flask_rate_boss_s

    # Time of Need -> exact Priority-1 Lv14 Q20 (`(301 + 40) / 8.7 = 39.1954` Life/s), helps baseline, below Ghost Dance
    _str_pad = {"str": 20.0}
    ws_ton = sim.resolve_character_stats(_with("Time of Need", lv=14), 1, extra_tree_stats=_str_pad)
    assert ws_ton.time_of_need_lps == pytest.approx(341.0 / 8.7, rel=1e-4)
    r0_s = sim.evaluate_build_state(st0, extra_tree_stats=_str_pad)
    r_ton = sim.evaluate_build_state(_with("Time of Need", lv=14), extra_tree_stats=_str_pad)
    r_gd = sim.evaluate_build_state(_with("Ghost Dance"), extra_tree_stats=_str_pad)
    assert r_ton.legal, r_ton.violations
    assert r_gd.legal, r_gd.violations
    assert r_ton.objective > r0_s.objective
    assert r_ton.objective < r_gd.objective

    # Barkskin -> positive ES-lost-as-Armour when max_es > 0
    ws_bs = sim.resolve_character_stats(_with("Barkskin"), 1)
    assert ws_bs.barkskin_es_lost_frac == pytest.approx(0.77, abs=0.01)

    # Scavenged Plating -> nonzero per-stack Armour bonus
    ws_sp = sim.resolve_character_stats(_with("Scavenged Plating"), 1)
    assert ws_sp.scavenged_plating_more_ar_per_stack == pytest.approx(0.04, abs=1e-6)

    # Cloak of Darkness -> nonzero Guard per Darkness
    ws_cod = sim.resolve_character_stats(_with("Cloak of Darkness"), 1)
    assert ws_cod.cloak_of_darkness_guard_per_darkness == pytest.approx(22.0, abs=0.5)

    # Eternal Rage -> 5.5 Rage/s at Lv20 Q20
    ws_er = sim.resolve_character_stats(_with("Eternal Rage"), 1)
    assert ws_er.eternal_rage_per_s == pytest.approx(5.5, abs=0.05)

    # Magma Barrier -> fails without shield; passes & adds block inc with shield!
    st_nosh = _with("Magma Barrier")
    st_nosh.items = {k: v for k, v in st_nosh.items.items() if k != "Offhand1"}
    r_mb_noshield = sim.evaluate_build_state(st_nosh)
    assert any("requires a Shield" in v for v in r_mb_noshield.violations)
    st_sh = _with("Magma Barrier")
    sh_bdef = cat.get_base_def("Venerable Defender")
    sh_it = im.LiteralItem(
        slot="Offhand1", name="Test Shield", base_name=sh_bdef.base_name, rarity="Rare", ilvl=82, quality=0, req_lv=65
    )
    st_sh.items = {**st_sh.items, "Offhand1": cat.finalize_unified_item(sh_it, base_def=sh_bdef)}
    ws_mb_sh = sim.resolve_character_stats(st_sh, 1)
    assert ws_mb_sh.magma_barrier_block_inc == pytest.approx(30.0, abs=0.1)


def test_blood_rage_not_persistent_and_eviscerate_clear_overkill_fixed() -> None:
    assert cat.load_skill_spec("Blood Rage").is_persistent is False

    # Verify Eviscerate/Infernal Step use first-principles sequential_chain delivery (no uncited base_pack_mult=1.25).
    ev_sp = cat.load_skill_spec("Eviscerate")
    inf_sp = cat.load_skill_spec("Infernal Step")
    assert ev_sp.base_pack_mult is None
    assert inf_sp.base_pack_mult is None
    assert ev_sp.clear_delivery == "sequential_chain"
    assert inf_sp.clear_delivery == "sequential_chain"
    assert ev_sp.slice_delay_ms == pytest.approx(50.0)
    assert ev_sp.chain_splash_mult == pytest.approx(1.25)
    assert inf_sp.chain_splash_mult == pytest.approx(1.35)
    maa_res = opt.UnifiedBuildResults.load_json(Path("builds/maa_sword_zh_tw/maa_sword_unified_results.json"))
    for sname in ("Late", "Chase"):
        st = maa_res.stage(sname).state
        r = sim.evaluate_build_state(st)
        assert r.clear.dps > 400_000.0, f"MAA {sname} clear dps too low: {r.clear.dps:,.0f}"
        if sname == "Late":
            assert r.clear.direct_dps > 400_000.0, f"MAA Late clear direct_dps too low: {r.clear.direct_dps:,.0f}"


def test_atziris_communion_includes_supports_and_reduces_ehp() -> None:
    st = _load_stage_state("builds/chayula_dagger_en/chayula_dagger_unified_results.json", "Late")
    # 1) Eternal Rage (100) + Precision II (20) + Her Declaration (30) + Seraph's Heart (45) + Clarity II (20) = 215 Spirit
    #    -> 0.66 * 215 / (1 + res_eff) > 99% Life reserved -> MUST be illegal!
    st_over = copy.copy(st)
    st_over.skills = (
        *st.skills,
        sim.EquippedSkill(
            "Eternal Rage",
            ("Precision II", "Atziri's Communion", "Her Declaration", "Seraph's Heart", "Clarity II"),
            20,
            20,
            frozenset({1, 2}),
            "spirit",
            True,
        ),
    )
    r_over = sim.evaluate_build_state(st_over)
    assert not r_over.legal
    assert any("Life reserved" in v and ">= 99%" in v for v in r_over.violations)

    # 2) Partial Life reservation via Atziri's Communion on a 30-Spirit skill MUST strictly reduce bare pob_ehp_est!
    base_no_gd = tuple(eq for eq in st.skills if eq.name != "Ghost Dance")
    st_plain = copy.copy(st)
    st_plain.skills = (*base_no_gd, sim.EquippedSkill("Time of Need", (), 20, 0, frozenset({1, 2}), "spirit", True))
    st_atz = copy.copy(st)
    st_atz.skills = (
        *base_no_gd,
        sim.EquippedSkill("Time of Need", ("Atziri's Communion",), 20, 0, frozenset({1, 2}), "spirit", True),
    )
    ws_plain = sim.resolve_character_stats(st_plain, 1)
    ws_atz = sim.resolve_character_stats(st_atz, 1)
    assert ws_atz.life_reserved_pct > 15.0
    assert ws_atz.unreserved_max_life < ws_plain.unreserved_max_life * 0.85
    r_plain = sim.evaluate_build_state(st_plain)
    r_atz = sim.evaluate_build_state(st_atz)
    assert r_atz.pob_ehp_est < r_plain.pob_ehp_est * 0.97


def test_keeper_of_the_arc_credit_only_in_combat_ehp() -> None:
    st = _load_stage_state("builds/chayula_dagger_en/chayula_dagger_unified_results.json", "Late")
    kota = ue.synthesize_unique_item("Keeper of the Arc")
    st_kota = copy.copy(st)
    st_kota.items = {**st.items, "Helm1": kota}
    r_kota = sim.evaluate_build_state(st_kota)
    # Strip Runic Influx from bare pob_ehp_est; grant 1/0.75x inside _estimate_combat_ehp_for_ws!
    cbt_ehp = sim._estimate_combat_ehp_for_ws(
        st_kota,
        r_kota.defense_ws1,
        r_kota.ws1_stats,
        r_kota.pob_ehp_est,
        is_campaign=False,
        is_boss_ws=False,
    )
    assert cbt_ehp > r_kota.pob_ehp_est * 1.30
    # Verify plain Rare helm of same base & no Runic Influx does NOT get the 1/0.75x combat multiplier.
    plain_bdef = cat.get_base_def(kota.base_name)
    plain_h = cat.finalize_unified_item(
        im.LiteralItem(
            slot="Helm1",
            name="Plain Helm",
            base_name=plain_bdef.base_name,
            rarity="Rare",
            ilvl=82,
            quality=0,
            req_lv=65,
        ),
        base_def=plain_bdef,
    )
    st_plain = copy.copy(st)
    st_plain.items = {**st.items, "Helm1": plain_h}
    r_plain = sim.evaluate_build_state(st_plain)
    assert r_kota.pob_ehp_est < r_plain.pob_ehp_est * 1.25


def test_single_configset_xml_validates() -> None:
    import xml.etree.ElementTree as ET

    from sebbuild_poe2.core import pob_ehp
    from sebbuild_poe2.unified import export as exp

    ubr = opt.UnifiedBuildResults.load_json(Path("builds/chayula_dagger_en/chayula_dagger_unified_results.json"))
    xml = exp.build_unified_pob2_xml(ubr, force_ws=1, validate=True)
    root = ET.fromstring(xml)
    cfg_sets = root.findall("./Config/ConfigSet")
    assert len(cfg_sets) == 1
    plan = pob_ehp._parse_and_validate_xml(xml, include_early_mid=True)
    assert len(plan.stages) == 4
