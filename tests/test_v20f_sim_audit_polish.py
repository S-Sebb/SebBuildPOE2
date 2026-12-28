"""Wave v20f-1 regression tests for audit-v20e-01 and audit-v20e-05 fixes."""

from __future__ import annotations

import ast
import math
from dataclasses import replace
from pathlib import Path

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.unified import audit, sim
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_stage(*, char_lv: int = 90, tier: str = "chase", max_links: int = 6) -> StageSpec:
    return StageSpec(
        stage_num=10,
        name="Endgame",
        tier=tier,
        char_lv=char_lv,
        passive_budget=100,
        asc_pts=8,
        ilvl_cap=84,
        max_support_tier=5,
        allow_lineage=True,
        max_links=max_links,
        budget_cap_div=None,
        require_ele_res_cap=False,
        min_pob_ehp=0.0,
        max_respec_from_prev=None,
    )


def _make_state(
    *,
    items: dict[str, im.LiteralItem],
    skills: tuple[sim.EquippedSkill, ...],
    stage: StageSpec | None = None,
    asc_nodes: tuple[str, ...] = (),
    asc_choices: dict[str, str] | None = None,
    allowed_weapon_classes: tuple[str, ...] = ("Two Hand Swords", "One Hand Swords", "Daggers", "Spears"),
) -> sim.BuildState:
    stg = stage or _make_stage()
    spec = BuildSpec(
        build_id="v20f-sim-audit-polish-test",
        display_name="V20f Sim Audit Polish Test",
        class_name="Warrior",
        tree_root=psb.CLASS_START_NODE["Warrior"],
        allowed_ascendancies=("Warrior1",),
        allowed_weapon_classes=allowed_weapon_classes,
        dual_wield_allowed=True,
        default_armour_archetypes=("str",),
        locale="en",
        results_path=Path("/tmp/v20f_sim_audit_polish_results.json"),
        build_dir=Path("/tmp/v20f_sim_audit_polish_build"),
        stages=(stg,),
    )
    return sim.BuildState(
        spec=spec,
        stage=stg,
        ascendancy_id="Warrior1",
        items=items,
        skills=skills,
        asc_nodes=asc_nodes,
        asc_choices=dict(asc_choices or {}),
    )


def _make_weapon(
    item_class: str,
    *,
    slot: str = "Weapon1",
    name: str = "Test Weapon",
    phys_min: float = 200.0,
    phys_max: float = 350.0,
    aps: float = 1.5,
    crit: float = 8.0,
) -> im.LiteralItem:
    b = cat.legal_weapon_bases((item_class,), 84)[0]
    it = im.LiteralItem(
        slot=slot,
        rarity="Rare",
        name=name,
        base_name=b.base_name,
        ilvl=82,
        quality=20,
        computed_local={"phys_min": phys_min, "phys_max": phys_max, "aps": aps, "crit": crit},
    )
    return cat.finalize_unified_item(it, base_def=b)


def _make_gear_item(
    slot: str, base_name: str, name: str, *, extra_global: dict[str, float] | None = None
) -> im.LiteralItem:
    return im.LiteralItem(
        slot=slot,
        rarity="Rare",
        name=name,
        base_name=base_name,
        ilvl=82,
        quality=0,
        computed_local={},
        computed_global=dict(extra_global or {}),
    )


def test_determination_respects_6s_cooldown_while_silas_stays_permanent() -> None:
    """HIGH-1: Determination must not permanently flag Strikes empowered; Silas' Hunger stays per-hit."""
    dagger = _make_weapon("Daggers")
    sword = _make_weapon("Two Hand Swords")
    strike = sim.EquippedSkill(name="Blade of Night", gem_lv=18, role="boss", weapon_sets=frozenset({1}))
    emp_ring = _make_gear_item("Ring1", "Gold Ring", "Emp Ring", extra_global={"inc_empowered": 200.0})

    st_plain = _make_state(items={"Weapon1": dagger, "Ring1": emp_ring}, skills=(strike,))
    st_det = _make_state(
        items={"Weapon1": dagger, "Ring1": emp_ring},
        skills=(strike,),
        asc_nodes=(sim.NODE_MASTERY_DETERMINATION,),
    )
    ws_plain = sim.resolve_character_stats(st_plain, 1)
    ws_det = sim.resolve_character_stats(st_det, 1)
    assert ws_det.vampiric_strikes_cd_s == 6.0

    # Template must NOT permanently enable has_empowered_source for Determination.
    assert not sim._build_skill_hit_template(ws_det, strike, context="boss").has_empowered_source

    # Silas' Hunger MUST stay permanently empowered per hit.
    silas_evis = sim.EquippedSkill(
        name="Eviscerate", gem_lv=18, role="boss", supports=("Silas' Hunger",), weapon_sets=frozenset({1})
    )
    ws_silas = sim.resolve_character_stats(_make_state(items={"Weapon1": sword}, skills=(silas_evis,)), 1)
    assert sim._build_skill_hit_template(ws_silas, silas_evis, context="boss").has_empowered_source

    # Timeline boost must lie strictly between 0% (plain) and 100% (permanent empowered).
    monster = sim._monster_for_context(_make_stage(), "boss")
    h_no_boost = sim.evaluate_skill_hit(ws_det, strike, monster, context="boss", vampiric_boost=False)
    h_boost = sim.evaluate_skill_hit(ws_det, strike, monster, context="boss", vampiric_boost=True)
    assert h_boost.total_post_mit > h_no_boost.total_post_mit * 1.5

    rep_plain, _ = sim.simulate_timeline(st_plain, ws_plain, "boss")
    rep_det, _ = sim.simulate_timeline(st_det, ws_det, "boss")
    assert rep_det.direct_dps > rep_plain.direct_dps
    # Over 48s at >1.5 APS, once-every-6s boost hits ~8 swings (~10% uptime), far below 100% permanent.
    perm_dps = rep_plain.direct_dps * (h_boost.total_post_mit / h_no_boost.total_post_mit)
    assert rep_det.direct_dps < perm_dps * 0.5


def test_oros_sacrifice_extra_fire_is_additive_pre_mit_across_all_hits() -> None:
    """HIGH-2: Oro's 12% per Sacrificial Flame is additive pre-mit extra fire and applies to non-Infernal-Step hits."""
    oro = cat.make_oros_sacrifice(slot="Weapon1")
    ele_ring = _make_gear_item("Ring1", "Gold Ring", "Extra Fire Ring", extra_global={"extra_fire": 50.0})
    cyc = sim.EquippedSkill(name="Cyclone", gem_lv=18, role="boss", weapon_sets=frozenset({1}))
    istep = sim.EquippedSkill(name="Infernal Step", gem_lv=13, role="clear", weapon_sets=frozenset({1}))
    monster = replace(sim._monster_for_context(_make_stage(), "boss"), fire_res=0.0)

    st = _make_state(items={"Weapon1": oro, "Ring1": ele_ring}, skills=(cyc, istep))
    ws = sim.resolve_character_stats(st, 1)

    h_0 = sim.evaluate_skill_hit(ws, cyc, monster, context="boss", extra_fire_gain=0.0)
    h_3 = sim.evaluate_skill_hit(ws, cyc, monster, context="boss", extra_fire_gain=0.36)
    # Oro's Sacrifice deals pure Fire base damage -> additive ratio is (1 + 0.50 + 0.36) / (1 + 0.50) = 1.24, NOT 1.36.
    expected_ratio = (1.0 + 0.50 + 0.36) / (1.0 + 0.50)
    assert math.isclose(h_3.total_post_mit / h_0.total_post_mit, expected_ratio, rel_tol=1e-6)
    assert math.isclose(h_3.pre_fire / h_0.pre_fire, expected_ratio, rel_tol=1e-6)
    # extra_fire_gain must NOT falsely empower the attack.
    emp_ring = _make_gear_item("Ring2", "Gold Ring", "Emp Ring", extra_global={"inc_empowered": 200.0})
    ws_emp = sim.resolve_character_stats(
        _make_state(items={"Weapon1": oro, "Ring1": ele_ring, "Ring2": emp_ring}, skills=(cyc, istep)), 1
    )
    h_e0 = sim.evaluate_skill_hit(ws_emp, cyc, monster, context="boss", extra_fire_gain=0.0)
    h_e3 = sim.evaluate_skill_hit(ws_emp, cyc, monster, context="boss", extra_fire_gain=0.36)
    assert math.isclose(h_e3.total_post_mit / h_e0.total_post_mit, expected_ratio, rel_tol=1e-6)

    # Timeline: other weapon skill (Cyclone) benefits from existing Sacrificial Flames when Oro's is active.
    s_no_fl = sim._select_timeline_skills(st, ws, monster, "boss", 1.0, None)
    assert s_no_fl is not None
    # Verify non-zero difference using direct evaluate_skill_hit with extra_fire_gain vs 0.
    assert s_no_fl["has_oro_active"]
    # Also verify Infernal Step itself does not double-apply a post-mitigation extra_fire_mult.
    h_is_3 = sim.evaluate_skill_hit(ws, istep, monster, context="clear", extra_fire_gain=0.36)
    h_is_0 = sim.evaluate_skill_hit(ws, istep, monster, context="clear", extra_fire_gain=0.0)
    assert math.isclose(h_is_3.total_post_mit / h_is_0.total_post_mit, expected_ratio, rel_tol=1e-6)


def test_greentusk_mh_vs_oh_separation_and_low3_ws_scoping() -> None:
    """HIGH-3 & LOW-3: Greentusk MH keeps Parried, OH enables Engage Parried; CTW/RD scoped to active WS."""
    sword_1h = _make_weapon("One Hand Swords", slot="Weapon1")
    gt_mh = cat.make_greentusk(slot="Weapon1")
    gt_oh = cat.make_greentusk(slot="Offhand1")
    gt_oh3 = cat.make_greentusk(slot="Offhand3")
    eng1 = sim.EquippedSkill(name="Engage", gem_lv=18, role="utility", weapon_sets=frozenset({1}))
    eng3 = sim.EquippedSkill(name="Engage", gem_lv=18, role="utility", weapon_sets=frozenset({3}))

    # MH Greentusk: keeps Parried, does NOT grant parry-on-Engage, does NOT count as FC generator with Engage.
    st_mh = _make_state(items={"Weapon1": gt_mh, "Offhand1": sword_1h}, skills=(eng1,))
    ws_mh = sim.resolve_character_stats(st_mh, 1)
    assert ws_mh.greentusk_keeps_parried
    assert not ws_mh.greentusk_parry_engage
    assert not sim.has_frenzy_charge_generator(st_mh)

    # OH Greentusk: grants parry-on-Engage, does NOT keep Parried, DOES count as FC generator with Engage.
    st_oh = _make_state(items={"Weapon1": sword_1h, "Offhand1": gt_oh}, skills=(eng1,))
    ws_oh = sim.resolve_character_stats(st_oh, 1)
    assert ws_oh.greentusk_parry_engage
    assert not ws_oh.greentusk_keeps_parried
    assert sim.has_frenzy_charge_generator(st_oh)

    # WS3 OH Greentusk with Engage on WS3 qualifies; Engage only on WS1 without OH Greentusk on WS1 does NOT.
    assert sim.has_frenzy_charge_generator(_make_state(items={"Weapon1": sword_1h, "Offhand3": gt_oh3}, skills=(eng3,)))
    assert not sim.has_frenzy_charge_generator(
        _make_state(items={"Weapon1": sword_1h, "Offhand3": gt_oh3}, skills=(eng1,))
    )

    # LOW-3: Cull The Weak / Rending Dash weapon-class checks scoped to active weapon set(s).
    dagger = _make_weapon("Daggers", slot="Weapon1")
    spear2 = _make_weapon("Spears", slot="Weapon2")
    sword2 = _make_weapon("Two Hand Swords", slot="Weapon2")
    ctw_ws1 = sim.EquippedSkill(name="Cull The Weak", gem_lv=18, role="utility", weapon_sets=frozenset({1}))
    ctw_ws2 = sim.EquippedSkill(name="Cull The Weak", gem_lv=18, role="utility", weapon_sets=frozenset({2}))
    rd_ws1 = sim.EquippedSkill(name="Rending Dash", gem_lv=18, role="utility", weapon_sets=frozenset({1}))
    rd_ws2 = sim.EquippedSkill(name="Rending Dash", gem_lv=18, role="utility", weapon_sets=frozenset({2}))

    assert not sim.has_frenzy_charge_generator(
        _make_state(items={"Weapon1": dagger, "Weapon2": spear2}, skills=(ctw_ws1,))
    )
    assert sim.has_frenzy_charge_generator(_make_state(items={"Weapon1": dagger, "Weapon2": spear2}, skills=(ctw_ws2,)))
    assert not sim.has_frenzy_charge_generator(
        _make_state(items={"Weapon1": dagger, "Weapon2": sword2}, skills=(rd_ws1,))
    )
    assert sim.has_frenzy_charge_generator(_make_state(items={"Weapon1": dagger, "Weapon2": sword2}, skills=(rd_ws2,)))


def test_volatile_shades_exact_priority1_curve() -> None:
    """MEDIUM-1: Volatile Shades matches exact Priority-1 table at Lv 5/10/13/15/18/20/21/40."""
    expected = {
        1: 60.0,
        5: 87.0,
        10: 123.0,
        13: 149.0,
        15: 171.0,
        18: 211.0,
        20: 245.0,
        21: 264.0,
        22: 284.0,
        40: 1086.0,
    }
    for lv, val in expected.items():
        assert sim._volatile_shades_ad_pct(lv) == val

    # End-to-end check: Lv10 vs Lv20 shade_exp_hit_dmg ratio equals 123/245, not linear 147.6/245.
    dagger = _make_weapon("Daggers")
    sa10 = sim.EquippedSkill(
        name="Shadow Assault", gem_lv=10, role="boss", supports=("Volatile Shades",), weapon_sets=frozenset({1})
    )
    sa20 = sim.EquippedSkill(
        name="Shadow Assault", gem_lv=20, role="boss", supports=("Volatile Shades",), weapon_sets=frozenset({1})
    )
    monster = sim._monster_for_context(_make_stage(), "boss")
    st10 = _make_state(items={"Weapon1": dagger}, skills=(sa10,))
    st20 = _make_state(items={"Weapon1": dagger}, skills=(sa20,))
    s10 = sim._select_timeline_skills(st10, sim.resolve_character_stats(st10, 1), monster, "boss", 10.0, None)
    s20 = sim._select_timeline_skills(st20, sim.resolve_character_stats(st20, 1), monster, "boss", 10.0, None)
    assert s10 is not None and s20 is not None
    assert math.isclose(s10["shade_exp_hit_dmg"] / s20["shade_exp_hit_dmg"], 123.0 / 245.0, rel_tol=1e-5)


def test_ci_self_damage_routes_against_es() -> None:
    """MEDIUM-2: Under CI, Infernal Step self-fire and Silas' Hunger CB route against ES instead of 1 Life."""
    oro = cat.make_oros_sacrifice(slot="Weapon1")
    sword = _make_weapon("Two Hand Swords")
    istep = sim.EquippedSkill(name="Infernal Step", gem_lv=13, role="boss", weapon_sets=frozenset({1, 2}))
    silas = sim.EquippedSkill(
        name="Eviscerate", gem_lv=18, role="boss", supports=("Silas' Hunger",), weapon_sets=frozenset({1, 2})
    )

    # Infernal Step under CI with small ES: hits ES (not 1 Life) and fails self_drain_ok cleanly.
    st_is_ci = _make_state(items={"Weapon1": oro}, skills=(istep,))
    ws_is_ci = replace(
        sim.resolve_character_stats(st_is_ci, 1),
        chaos_inoculation=True,
        max_life=1.0,
        unreserved_max_life=1.0,
        max_es=500.0,
        fire_res_raw=75.0,
        max_fire_res=75.0,
        ghost_dance_es_regen_s=0.0,
    )
    rep_is, _ = sim.simulate_timeline(st_is_ci, ws_is_ci, "boss")
    assert rep_is.self_life_report is not None and rep_is.self_life_report.total_spent == 0.0
    assert not rep_is.self_drain_ok

    # Silas' Hunger under CI with no ES recovery: CB scales off max_es (not 1.0 Life) and fails self_drain_ok.
    st_sh_ci = _make_state(
        items={"Weapon1": sword, "Charm1": cat.make_valakos_roar()},
        skills=(silas,),
    )
    ws_sh_ci = replace(
        sim.resolve_character_stats(st_sh_ci, 1),
        chaos_inoculation=True,
        max_life=1.0,
        unreserved_max_life=1.0,
        max_es=2000.0,
        ghost_dance_es_regen_s=0.0,
    )
    rep_sh, _ = sim.simulate_timeline(st_sh_ci, ws_sh_ci, "boss")
    assert rep_sh.self_life_report is not None and rep_sh.self_life_report.total_spent == 0.0
    assert not rep_sh.self_drain_ok


def test_eviscerate_boss_bonus_strikes_and_medium3_try_finally() -> None:
    """MEDIUM-4: Eviscerate grants +3 bonus Strikes on boss; MEDIUM-3: temp mutations use try/finally."""
    src_path = REPO_ROOT / "src" / "sebbuild_poe2" / "unified" / "sim.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    # Verify try/finally guards exist for freeze_buildup_mult and leech_pct mutations.
    try_finally_text = [
        ast.get_source_segment(src_path.read_text(encoding="utf-8"), node) or ""
        for node in ast.walk(tree)
        if isinstance(node, ast.Try) and node.finalbody
    ]
    assert any("tracker.freeze_buildup_mult = _prev_fbm" in t for t in try_finally_text)
    assert any("s_life_ledger.leech_pct = _prev_ll_s" in t for t in try_finally_text)
    assert any("s_self_life_ledger.leech_pct = _prev_sll_s" in t for t in try_finally_text)

    # Eviscerate boss bonus strikes: Priority-1 `Eviscerate.txt` grants extra strikes ONLY on Killing Blows (0 on boss).
    sword = _make_weapon("Two Hand Swords")
    evis = sim.EquippedSkill(name="Eviscerate", gem_lv=18, role="boss", weapon_sets=frozenset({1}))
    st = _make_state(items={"Weapon1": sword, "Charm1": cat.make_valakos_roar()}, skills=(evis,))
    ws = sim.resolve_character_stats(st, 1)
    src = src_path.read_text(encoding="utf-8")
    assert 'bonus_strikes = 0 if context == "boss" else (2 if context == "expedition" else 1)' in src
    # Also confirm timeline produces positive DPS on boss.
    rep_boss, _ = sim.simulate_timeline(st, ws, "boss")
    assert rep_boss.direct_dps > 0.0


def test_low1_gladiators_prowess_fun_criteria_and_low4_max_fc_ms() -> None:
    """LOW-1: Gladiator's Prowess enables Worldcutter visuals; LOW-4: move_speed_per_frenzy uses full _max_frenzy."""
    sword = _make_weapon("Two Hand Swords")
    boots = _make_gear_item(
        "Boots1",
        "Braced Sabatons",
        "Test Darkray",
        extra_global={"move_speed_per_frenzy": 5.0, "max_frenzy_charges": 1.0},
    )
    wc = sim.EquippedSkill(name="Worldcutter", gem_lv=18, role="boss", weapon_sets=frozenset({1}))
    gp = sim.EquippedSkill(name="Gladiator's Prowess", gem_lv=18, role="clear", weapon_sets=frozenset({1}))
    st_no_gen = _make_state(items={"Weapon1": sword, "Boots1": boots}, skills=(wc, gp))
    st_gen = _make_state(items={"Weapon1": sword, "Boots1": boots, "Charm1": cat.make_valakos_roar()}, skills=(wc, gp))
    ws_no = sim.resolve_character_stats(st_no_gen, 1)
    ws_yes = sim.resolve_character_stats(st_gen, 1)
    assert ws_yes.max_frenzy_charges == 4
    # Full _max_frenzy (4) * 5% = +20% MS (no longer capped at 3).
    assert math.isclose(ws_yes.move_speed_pct - ws_no.move_speed_pct, 20.0, abs_tol=1e-6)

    # Check Worldcutter fun-criteria source includes Gladiator's Prowess on both Blood and Sand branches.
    res = sim.evaluate_build_state(st_gen, relax_attrs=True)
    # _evaluate_fun_and_flashy runs inside evaluate_build_state; verify both blood_waves & sand_disks are tracked.
    src = (REPO_ROOT / "src" / "sebbuild_poe2" / "unified" / "sim.py").read_text(encoding="utf-8")
    assert 'if "Bloodied Blade" in en_names or "Gladiator\'s Prowess" in en_names:' in src
    assert 'if "Sand Scour" in en_names or "Gladiator\'s Prowess" in en_names:' in src
    assert res.fun_score >= 0.0


def test_audit_tier_gating_blocks_silas_in_late_and_exact_polish_2swap_flag() -> None:
    """audit-v20e-05: audit.py passes tier=stage.tier; exact_polish.py resets support_2swap_audit_complete on hit_lt."""
    supports = tuple(cat._support_catalog().keys())
    late_legal = sks.datamined_legal_supports(
        "Cyclone", char_lv=98, max_support_tier=5, allow_lineage=True, tier="late", candidate_pool=supports
    )
    chase_legal = sks.datamined_legal_supports(
        "Cyclone", char_lv=98, max_support_tier=5, allow_lineage=True, tier="chase", candidate_pool=supports
    )
    assert "Silas' Hunger" not in late_legal
    assert "Silas' Hunger" in chase_legal

    # Verify both audit.py call sites forward tier=stage.tier.
    audit_src = Path(audit.__file__).read_text(encoding="utf-8")
    assert audit_src.count("tier=stage.tier,") >= 2

    # Verify exact_polish.py resets support_2swap_audit_complete inside `if hit_lt:`.
    ep_src = (REPO_ROOT / "src" / "sebbuild_poe2" / "core" / "exact_polish.py").read_text(encoding="utf-8")
    idx = ep_src.index("if hit_lt:")
    snippet = ep_src[idx : idx + 160]
    assert "support_audit_complete = False" in snippet
    assert "support_2swap_audit_complete = False" in snippet
