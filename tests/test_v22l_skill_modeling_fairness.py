"""Regression tests for Wave 22l: declarative SkillMechanics, activation-gated fun/visual credit,
fair Attrition Presence uptime & tiered boss HP, parser fixes, and capability-driven utility search."""

from __future__ import annotations

import copy
import itertools
from pathlib import Path

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs


def _make_weapon(
    slot: str, base_name: str, *, pmin: float = 120.0, pmax: float = 180.0, aps: float = 1.4, crit: float = 7.5
) -> im.LiteralItem:
    return im.LiteralItem(
        slot=slot,
        base_name=base_name,
        name=f"Test {base_name}",
        rarity="Rare",
        req_lv=60,
        ilvl=80,
        quality=20,
        computed_local={"phys_min": pmin, "phys_max": pmax, "aps": aps, "crit": crit},
        computed_global={},
    )


def _sword_state(
    skills: tuple[sim.EquippedSkill, ...],
    *,
    stage_name: str = "Late",
    items: dict[str, im.LiteralItem] | None = None,
    tree_nodes: tuple[str, ...] = (),
) -> sim.BuildState:
    spec = specs.MAA_SWORD_SPEC
    stg = spec.stage(stage_name)
    gear = items if items is not None else {"Weapon1": _make_weapon("Weapon1", "Greatsword")}
    return sim.BuildState(
        spec=spec,
        stage=stg,
        items=gear,
        skills=skills,
        shared_nodes=tree_nodes,
        ascendancy_id="Duelist1",
    )


def _dagger_state(
    skills: tuple[sim.EquippedSkill, ...],
    *,
    stage_name: str = "Late",
    dw: bool = True,
) -> sim.BuildState:
    spec = specs.CHAYULA_DAGGER_SPEC
    stg = spec.stage(stage_name)
    gear: dict[str, im.LiteralItem] = {
        "Weapon1": _make_weapon("Weapon1", "Hexed Blade", pmin=80.0, pmax=120.0, aps=1.6, crit=9.0)
    }
    if dw:
        gear["Offhand1"] = _make_weapon("Offhand1", "Hexed Blade", pmin=80.0, pmax=120.0, aps=1.6, crit=9.0)
    return sim.BuildState(
        spec=spec,
        stage=stg,
        items=gear,
        skills=skills,
        ascendancy_id="Monk3",
    )


def test_parser_fixes_dw_frenzy_cooldown_and_primary_statset() -> None:
    se = cat.load_skill_spec("Shadow Extraction")
    assert se.dw_hits_per_swing == 2

    es = cat.load_skill_spec("Echoing Strikes")
    assert es.requires_frenzy_charges == 1
    assert es.consumes_frenzy_charges is True
    assert es.cooldown_s == pytest.approx(9.0, abs=0.05)

    sw = cat.load_skill_spec("Slicing Winds")
    assert sw.requires_frenzy_charges == 1
    assert sw.consumes_frenzy_charges is True
    assert sw.keep_charge_chance_per_q == pytest.approx(0.005, abs=1e-4)

    saa = cat.load_skill_spec("Shock and Awe")
    assert saa.cooldown_s == pytest.approx(0.0, abs=1e-6)
    assert saa.mechanics.triggered_bolt_cd_s == pytest.approx(0.10, abs=1e-6)
    assert saa.glory_cost == pytest.approx(50.0, abs=1e-6)

    bc = cat.load_skill_spec("Blade Conduit")
    assert bc.mechanics.creates_shocked_ground_dur_s == pytest.approx(4.0, abs=1e-6)
    assert bc.mechanics.quality_cdr_per_q == pytest.approx(1.0, abs=1e-6)
    assert bc.has_utility_mechanics is True

    it = cat.load_skill_spec("Intimidate")
    assert it.mechanics.inflicts_intimidate_dur_s == pytest.approx(8.0, abs=1e-6)
    assert it.mechanics.quality_warcry_speed_per_q == pytest.approx(2.0, abs=1e-6)

    wd = cat.load_skill_spec("Whispers of the Damned")
    assert wd.mechanics.does_not_break_stealth is True
    assert wd.mechanics.empower_extra_chaos_hi == pytest.approx(49.0, abs=1e-6)


def test_blade_conduit_shocked_ground_and_shock_and_awe_activation_gate() -> None:
    fast_sw = {"Weapon1": _make_weapon("Weapon1", "Greatsword", aps=2.5)}
    prim = sim.EquippedSkill("Worldcutter", (), 20, 20, frozenset({1, 2}), "boss", True)
    bc = sim.EquippedSkill("Blade Conduit", ("Cooldown Recovery II",), 20, 20, frozenset({2}), "utility", True)
    saa = sim.EquippedSkill("Shock and Awe", (), 20, 20, frozenset({2}), "utility", True)

    r_base = sim.evaluate_build_state(_sword_state((prim,), items=fast_sw), relax_attrs=True)
    assert r_base.boss.shock_uptime == pytest.approx(0.0, abs=1e-6)

    # Without any Shock source, Shock and Awe builds 0 Glory, never activates, and earns ZERO fun credit!
    r_dead_saa = sim.evaluate_build_state(_sword_state((prim, saa), items=fast_sw), relax_attrs=True)
    assert "Shock and Awe" not in r_dead_saa.boss.activated_skills
    assert r_dead_saa.boss.dps == pytest.approx(r_base.boss.dps, rel=1e-5)
    assert "shock_and_awe" not in r_dead_saa.flashy_effects

    # Blade Conduit creates genuine Shocked Ground uptime & boosts Boss DPS net of cast time.
    r_bc = sim.evaluate_build_state(_sword_state((prim, bc), items=fast_sw), relax_attrs=True)
    assert "Blade Conduit" in r_bc.boss.activated_skills
    assert r_bc.boss.shock_uptime > 0.60
    assert r_bc.boss.dps > r_base.boss.dps * 1.10

    # Paired with fast Lightning Sword primary + Blade Conduit, Shock and Awe builds >= 50 Glory, activates, and adds DPS.
    cs = sim.EquippedSkill("Charged Slash", (), 20, 20, frozenset({1, 2}), "boss", True)
    r_cs_bc = sim.evaluate_build_state(_sword_state((cs, bc), items=fast_sw), relax_attrs=True)
    r_pair = sim.evaluate_build_state(_sword_state((cs, bc, saa), items=fast_sw), relax_attrs=True)
    assert "Shock and Awe" in r_pair.boss.activated_skills
    assert r_pair.boss.dps > r_cs_bc.boss.dps * 1.01
    assert "shock_and_awe" in r_pair.flashy_effects

    # Overamplification self-shock downside lowers Layer B combat EHP without changing bare Layer A pob_ehp_est.
    bc_oa = sim.EquippedSkill("Blade Conduit", ("Overamplification",), 20, 20, frozenset({2}), "utility", True)
    st_bc = _sword_state((prim, bc), items=fast_sw)
    st_oa = _sword_state((prim, bc_oa), items=fast_sw)
    r_oa = sim.evaluate_build_state(st_oa, relax_attrs=True)
    assert r_oa.pob_ehp_est == pytest.approx(r_bc.pob_ehp_est, rel=1e-9)
    ws_bc = sim.resolve_character_stats(st_bc, 2)
    ws_oa = sim.resolve_character_stats(st_oa, 2)
    cbt_bc = sim._estimate_combat_ehp_for_ws(
        st_bc, r_bc.defense_ws2, ws_bc, r_bc.pob_ehp_est, is_campaign=False, is_boss_ws=True
    )
    cbt_oa = sim._estimate_combat_ehp_for_ws(
        st_oa, r_oa.defense_ws2, ws_oa, r_oa.pob_ehp_est, is_campaign=False, is_boss_ws=True
    )
    assert cbt_oa < cbt_bc * 0.80


def test_blades_of_the_blackguard_strictly_slam_gated() -> None:
    botb = sim.EquippedSkill("Blades of the Blackguard", (), 20, 0, frozenset({1, 2}), "utility", True)
    wc = sim.EquippedSkill("Worldcutter", (), 20, 0, frozenset({1, 2}), "boss", True)
    foa = sim.EquippedSkill("Fangs of Agnar", (), 20, 0, frozenset({1, 2}), "boss", True)

    r_wc = sim.evaluate_build_state(_sword_state((wc, botb)), relax_attrs=True)
    assert "Blades of the Blackguard" not in r_wc.boss.activated_skills

    r_foa = sim.evaluate_build_state(_sword_state((foa, botb)), relax_attrs=True)
    assert "Blades of the Blackguard" in r_foa.boss.activated_skills


def test_intimidate_additive_with_shock_and_non_stacking_with_her_declaration() -> None:
    prim = sim.EquippedSkill("Worldcutter", (), 20, 0, frozenset({1, 2}), "boss", True)
    intim = sim.EquippedSkill("Intimidate", (), 20, 20, frozenset({2}), "warcry", True)
    wd = sim.EquippedSkill("Whispers of the Damned", (), 20, 20, frozenset({2}), "warcry", True)

    # Direct hit formula: Shock (+20%) + Intimidate (+10%) = 1.30x (additive, NOT 1.32x!).
    st_hit = _sword_state((prim,))
    ws = sim.resolve_character_stats(st_hit, 2)
    mon = mech.monster_stats(82, "pinnacle")
    h0 = sim.evaluate_skill_hit(ws, prim, mon)
    h_sh_in = sim.evaluate_skill_hit(ws, prim, mon, enemy_shocked_mult=1.20, enemy_intimidated=True)
    assert h_sh_in.total_post_mit == pytest.approx(h0.total_post_mit * 1.30, rel=1e-4)

    # Timeline Intimidate activates & boosts DPS; Whispers of the Damned activates & boosts DPS.
    r_base = sim.evaluate_build_state(st_hit, relax_attrs=True)
    r_intim = sim.evaluate_build_state(_sword_state((prim, intim)), relax_attrs=True)
    r_wd = sim.evaluate_build_state(_sword_state((prim, wd)), relax_attrs=True)
    intim_alt = sim.EquippedSkill("Intimidate", (), 20, 20, frozenset({2}), "warcry", True, alt_quality=True)
    r_intim_alt = sim.evaluate_build_state(_sword_state((prim, intim_alt)), relax_attrs=True)
    assert "Intimidate" in r_intim.boss.activated_skills
    assert r_intim.boss.dps > r_base.boss.dps * 1.02
    assert r_intim_alt.boss.dps > r_intim.boss.dps
    assert "Whispers of the Damned" in r_wd.boss.activated_skills
    assert r_wd.boss.dps > r_base.boss.dps * 1.05


def test_slicing_winds_echoing_strikes_blood_rage_nightmare_batwing_and_viper_strike() -> None:
    # Slicing Winds & Echoing Strikes require Frenzy Charges (0 activation without FC gen, >0 with FC gen).
    prim_sw = sim.EquippedSkill("Worldcutter", (), 20, 0, frozenset({1, 2}), "boss", True)
    sw = sim.EquippedSkill("Slicing Winds", (), 20, 20, frozenset({2}), "utility", True)
    echo = sim.EquippedSkill("Echoing Strikes", (), 20, 20, frozenset({2}), "utility", True)
    r_no_fc = sim.evaluate_build_state(_sword_state((prim_sw, sw, echo)), relax_attrs=True)
    assert "Slicing Winds" not in r_no_fc.boss.activated_skills
    assert "Echoing Strikes" not in r_no_fc.boss.activated_skills

    # Blood Rage converts Rage (>=20) into Frenzy Charges -> activates when Rage gen is active.
    br = sim.EquippedSkill("Blood Rage", (), 20, 20, frozenset({2}), "utility", True)
    er = sim.EquippedSkill("Eternal Rage", (), 20, 0, frozenset({1, 2}), "spirit", True)
    r_br_no_rage = sim.evaluate_build_state(_sword_state((prim_sw, br)), relax_attrs=True)
    assert "Blood Rage" not in r_br_no_rage.boss.activated_skills
    r_br = sim.evaluate_build_state(_sword_state((prim_sw, er, br, sw)), relax_attrs=True)
    assert "Blood Rage" in r_br.boss.activated_skills
    assert "Slicing Winds" in r_br.boss.activated_skills

    # Batwing Brume boosts Layer B combat EHP via Storm Evasion without inflating bare Layer A pob_ehp_est!
    sa = sim.EquippedSkill("Shadow Assault", (), 20, 0, frozenset({1, 2}), "boss", True)
    bw = sim.EquippedSkill("Batwing Brume", (), 20, 20, frozenset({1, 2}), "travel", True)
    nm = sim.EquippedSkill("Nightmare", (), 20, 0, frozenset({2}), "utility", True)
    r_dg_0 = sim.evaluate_build_state(_dagger_state((sa,)), relax_attrs=True)
    r_dg_bw = sim.evaluate_build_state(_dagger_state((sa, bw)), relax_attrs=True)
    assert "Batwing Brume" in r_dg_bw.boss.activated_skills
    assert r_dg_bw.boss.batwing_ev_mult > 1.25
    assert r_dg_bw.pob_ehp_est == pytest.approx(r_dg_0.pob_ehp_est, rel=1e-9)

    # Nightmare activates when Shadow Assault creates enough Shades to reach 100 Glory.
    r_dg_nm = sim.evaluate_build_state(_dagger_state((sa, nm)), relax_attrs=True)
    assert "Nightmare" in r_dg_nm.boss.activated_skills

    # Viper Strike inflicts inherent Poison scaling without any external poison gear.
    vs = sim.EquippedSkill("Viper Strike", (), 20, 20, frozenset({1, 2}), "boss", True)
    r_vs = sim.evaluate_build_state(_dagger_state((vs,)), relax_attrs=True)
    assert r_vs.boss.poison_dps > 0.0


def test_tiered_boss_hp_and_spirit_micro_gain_threshold() -> None:
    st_early = _sword_state(
        (sim.EquippedSkill("Worldcutter", (), 17, 0, frozenset({1, 2}), "boss", True),), stage_name="Early"
    )
    st_mid = _sword_state(
        (sim.EquippedSkill("Worldcutter", (), 19, 0, frozenset({1, 2}), "boss", True),), stage_name="Mid"
    )
    st_late = _sword_state(
        (sim.EquippedSkill("Worldcutter", (), 20, 0, frozenset({1, 2}), "boss", True),), stage_name="Late"
    )
    r_e = sim.evaluate_build_state(st_early, relax_attrs=True)
    r_m = sim.evaluate_build_state(st_mid, relax_attrs=True)
    r_l = sim.evaluate_build_state(st_late, relax_attrs=True)
    assert r_e.boss.duration_s == pytest.approx(25.0)
    assert r_m.boss.duration_s == pytest.approx(35.0)
    assert r_l.boss.duration_s == pytest.approx(48.0)

    # On Monk Late (saved Wave 22k pack), Attrition yielded only +0.0017 obj (< 0.003 threshold).
    monk_json = Path("builds/chayula_dagger_en/chayula_dagger_unified_results.json")
    if monk_json.exists():
        res_all = opt.UnifiedBuildResults.load_json(monk_json)
        st_ml = copy.deepcopy(res_all.stage("Late").state)
        st_ml.skills = tuple(eq for eq in st_ml.skills if eq.name != "Attrition")
        r_no = sim.evaluate_build_state(st_ml)
        st_with = copy.copy(st_ml)
        st_with.skills = (
            *st_ml.skills,
            sim.EquippedSkill("Attrition", (), 14, 0, frozenset({2}), "spirit", True),
        )
        r_yes = sim.evaluate_build_state(st_with)
        assert (r_yes.objective - r_no.objective) < 0.003


def test_free_utility_search_discovers_modeled_skills_without_hardcoding() -> None:
    # Fill 9/9 slots with weak filler skills and verify `_optimize_active_skills` swaps in a higher-value
    # modeled 0-Spirit utility skill (`Blade Conduit` / `Intimidate` / `Whispers of the Damned`) automatically!
    prim = sim.EquippedSkill(
        "Worldcutter", ("Concentrated Area", "Heavy Swing"), 20, 20, frozenset({1, 2}), "boss", True
    )
    clr = sim.EquippedSkill("Eviscerate", (), 20, 20, frozenset({1}), "clear", True)
    # 7 inert/weak 0-Spirit fillers to hit 9/9 slots (Ascendancy=False so they're swappable).
    fillers = tuple(
        sim.EquippedSkill(nm, (), 20, 0, frozenset({2}), "utility", True)
        for nm in (
            "Rain of Steel",
            "Shock and Awe",
            "Slicing Winds",
            "Echoing Strikes",
            "Skewer",
            "Blood Rage",
            "Seismic Cry",
        )
    )
    attr_amulet = im.LiteralItem(
        slot="Amulet1",
        base_name="Amber Amulet",
        name="Attr Fixture",
        rarity="Rare",
        req_lv=60,
        ilvl=80,
        quality=0,
        computed_local={},
        computed_global={
            "str": 160.0,
            "dex": 160.0,
            "int": 160.0,
            "mana_regen_flat": 250.0,
            "mana_flat": 600.0,
            "all_ele_res": 130.0,
            "item_rarity": 35.0,
            "life_regen_flat": 100.0,
            "flat_life": 7000.0,
        },
    )
    st = _sword_state(
        (prim, clr, *fillers),
        stage_name="Late",
        items={"Weapon1": _make_weapon("Weapon1", "Greatsword"), "Amulet1": attr_amulet},
    )
    cfg = opt.OptimizerConfig(mode="fast", max_workers=1)
    best_st, best_res = opt._optimize_active_skills(st, cfg)
    names = {eq.name for eq in best_st.skills if eq.enabled}
    assert bool(names & {"Blade Conduit", "Intimidate", "Whispers of the Damned"}), (
        f"Expected free utility search to discover a high-value modeled utility skill, got {sorted(names)}"
    )
    assert best_res.boss.dps > sim.evaluate_build_state(st, relax_attrs=True).boss.dps * 1.15


def test_ws_split_hygiene_detection_and_minimal_repair() -> None:
    """When shared nodes alone are clean but shared|ws1 closes a cycle over an attr node, detect & repair cleanly."""
    from sebbuild_poe2.core import progression as prog
    from sebbuild_poe2.core import tree_audit as ta
    from sebbuild_poe2.core import tree_graph as tg

    spec = specs.get_build_spec("chayula_dagger")
    asc = getattr(spec, "default_ascendancy_id", None) or getattr(spec, "locked_ascendancy_id", None) or "Monk2"
    graph = tg.TreeGraph(class_name=spec.class_name, ascendancy_id=asc, roots=[spec.tree_root])
    root = spec.tree_root
    sh = (
        "517",
        "2254",
        "4203",
        "9642",
        "10364",
        "14666",
        "17248",
        "17973",
        "22691",
        "30555",
        "39037",
        "42736",
        "53960",
        "55342",
        "60685",
    )
    w1, w2 = ("61027",), ("42857",)
    assert opt._hyg_clean(set(sh), graph, root)
    assert not opt._hyg_clean(set(sh) | set(w1), graph, root)
    assert (
        "39037"
        in ta.audit_attribute_node_hygiene(set(sh) | set(w1), graph.adj, graph.eff_nodes, root=root).redundant_attrs
    )

    st = sim.BuildState(
        spec=spec,
        stage=next(s for s in spec.stages if s.name == "Mid"),
        ascendancy_id=asc,
        asc_nodes=(),
        shared_nodes=sh,
        ws1_nodes=w1,
        ws2_nodes=w2,
        travel_map={},
        jewels={},
        items={},
        skills=(),
    )
    assert not opt._is_tree_split_hygiene_valid(st, graph)

    eff_budget = len(sh) + max(len(w1), len(w2))
    rep = opt._repair_ws_split_hygiene(sh, w1, w2, graph, root, eff_budget, 24, {})
    assert rep is not None
    rsh, rw1, rw2 = rep
    assert len(rw1) == len(rw2) == 1
    assert len(rsh) + max(len(rw1), len(rw2)) == eff_budget
    assert prog.verify_connected(set(rsh), root, graph.adj)
    assert not prog.validate_weapon_set_split(rsh, rw1, rw2, root, graph.adj, max_ws_points=24)
    assert opt._hyg_clean(set(rsh) | set(rw1), graph, root)
    assert opt._hyg_clean(set(rsh) | set(rw2), graph, root)
    # Minimal repair: <= 2 node swaps across (shared, ws1, ws2).
    total_sym_diff = len(set(sh) ^ set(rsh)) + len(set(w1) ^ set(rw1)) + len(set(w2) ^ set(rw2))
    assert total_sym_diff <= 4
    repaired_st = copy.copy(st)
    repaired_st.shared_nodes, repaired_st.ws1_nodes, repaired_st.ws2_nodes = tuple(rsh), tuple(rw1), tuple(rw2)
    assert opt._is_tree_split_hygiene_valid(repaired_st, graph)


def test_effective_clear_strike_damage_multi_rarity_curve() -> None:
    """Endgame clear scales smoothly across Normal (1x), Magic (3x), and Rare (12x) pack HP; expedition stays capped."""
    base = 32_956.0
    # Below 1x base_life: linear 1:1
    assert sim._effective_clear_strike_damage(15_000.0, base, context="clear", is_campaign=False) == pytest.approx(
        15_000.0
    )
    assert sim._effective_clear_strike_damage(base, base, context="clear", is_campaign=False) == pytest.approx(base)
    # Above old 20.6k cliff: strictly monotonic, sublinear, meaningfully rewards Magic/Rare pack damage.
    vals = [
        sim._effective_clear_strike_damage(x, base, context="clear", is_campaign=False)
        for x in (base, 60_000.0, 3.0 * base, 180_000.0, 12.0 * base, 1_000_000.0)
    ]
    assert all(a < b for a, b in itertools.pairwise(vals))
    assert vals[3] > 60_000.0  # 180k Eviscerate strike retains ~65.8k vs 20.6k old clamp
    eff_477k = sim._effective_clear_strike_damage(477_069.0, base, context="clear", is_campaign=False)
    assert 90_000.0 < eff_477k < 98_000.0  # ~93.7k realistic T15 pack survival at 477k raw
    assert (vals[-1] - vals[-2]) < (1_000_000.0 - 12.0 * base) * 0.10  # logarithmic tail stays bounded
    # Expedition stays capped at 2.25 * base_life.
    assert sim._effective_clear_strike_damage(
        1_000_000.0, 131_824.0, context="expedition", is_campaign=False
    ) == pytest.approx(131_824.0 * 2.25)


def test_dual_greentusk_engage_not_blocked_by_placeholder_offhand3() -> None:
    """A non-Greentusk shield sitting in Offhand3 must not lock out dual-Greentusk + Engage WS3 seeding."""
    prim = sim.EquippedSkill("Worldcutter", ("Concentrated Area", "Heavy Swing"), 20, 20, frozenset({2}), "boss", True)
    clr = sim.EquippedSkill(
        "Eviscerate", ("Perpetual Charge", "Heightened Charges"), 20, 20, frozenset({1}), "clear", True
    )
    attr_amulet = im.LiteralItem(
        slot="Amulet1",
        base_name="Amber Amulet",
        name="Attr Fixture",
        rarity="Rare",
        req_lv=60,
        ilvl=80,
        quality=0,
        computed_local={},
        computed_global={
            "str": 160.0,
            "dex": 160.0,
            "int": 160.0,
            "mana_regen_flat": 600.0,
            "mana_flat": 1200.0,
            "all_ele_res": 130.0,
            "item_rarity": 35.0,
            "life_regen_flat": 100.0,
            "flat_life": 7000.0,
        },
    )
    placeholder_oh3 = im.LiteralItem(
        slot="Offhand3",
        base_name="Splintered Tower Shield",
        name="Dionadair",
        rarity="Unique",
        req_lv=0,
        ilvl=82,
        quality=20,
        computed_local={"armour": 37.6, "block": 26.0, "ms_pen": -3.0},
        computed_global={"str": 13.0, "flat_life": 90.0},
    )
    st = _sword_state(
        (prim, clr),
        stage_name="Late",
        items={
            "Weapon1": _make_weapon("Weapon1", "Greatsword", pmin=220.0, pmax=340.0),
            "Amulet1": attr_amulet,
            "Offhand3": placeholder_oh3,
        },
    )
    st.asc_nodes = (sim.NODE_MANIFOLD_MASTER,)
    cfg = opt.OptimizerConfig(mode="fast", max_workers=1)
    best_st, best_res = opt._optimize_active_skills(st, cfg)
    assert best_st.items.get("Weapon3") is not None and best_st.items["Weapon3"].name == "Greentusk"
    assert best_st.items.get("Offhand3") is not None and best_st.items["Offhand3"].name == "Greentusk"
    assert any(eq.enabled and eq.name == "Engage" and 3 in eq.weapon_sets for eq in best_st.skills)
    assert best_res.clear.ws3_engage_parried


def test_ws3_zero_notable_hygiene_detection_and_repair() -> None:
    """When WS1 and WS2 are clean but WS3 (shared | ws3) leaves a zero_notable attribute node, detect & repair."""
    from sebbuild_poe2.core import progression as prog
    from sebbuild_poe2.core import tree_audit as ta
    from sebbuild_poe2.core import tree_graph as tg

    spec = specs.get_build_spec("maa_sword")
    graph = tg.TreeGraph(class_name=spec.class_name, ascendancy_id="Duelist1", roots=[spec.tree_root])
    root = spec.tree_root
    sh = (
        "1221",
        "2200",
        "2455",
        "3999",
        "6626",
        "7526",
        "7628",
        "8092",
        "8697",
        "9164",
        "11311",
        "13081",
        "13562",
        "14254",
        "14340",
        "14997",
        "15182",
        "16484",
        "17118",
        "17686",
        "18882",
        "18923",
        "19223",
        "21755",
        "23650",
        "24009",
        "25513",
        "26319",
        "26786",
        "28268",
        "28370",
        "28693",
        "29941",
        "30990",
        "32354",
        "32561",
        "33613",
        "34061",
        "34433",
        "35689",
        "35739",
        "35743",
        "36170",
        "36630",
        "37665",
        "38057",
        "38678",
        "40632",
        "41210",
        "41512",
        "42250",
        "42410",
        "43044",
        "43575",
        "43578",
        "44605",
        "46402",
        "46475",
        "47363",
        "47856",
        "48588",
        "48635",
        "49280",
        "49473",
        "49657",
        "49993",
        "50342",
        "51825",
        "52442",
        "53853",
        "53996",
        "54818",
        "56608",
        "56818",
        "56910",
        "58109",
        "59028",
        "59281",
        "59480",
        "59779",
        "59915",
        "60464",
        "60735",
        "61104",
        "61976",
        "62237",
        "62510",
        "63526",
        "64434",
    )
    w1 = (
        "4364",
        "4577",
        "8810",
        "9737",
        "11410",
        "12322",
        "12451",
        "14394",
        "17077",
        "19442",
        "20397",
        "23360",
        "23736",
        "24813",
        "24922",
        "25170",
        "30820",
        "32135",
        "33751",
        "36114",
        "36522",
        "39570",
        "43423",
        "44836",
        "47150",
        "51463",
        "53566",
        "56330",
        "56616",
        "61487",
    )
    w2 = (
        "97",
        "2864",
        "3985",
        "7668",
        "10048",
        "10423",
        "13279",
        "16347",
        "21495",
        "21982",
        "28101",
        "28304",
        "29997",
        "30636",
        "30905",
        "31433",
        "31903",
        "37084",
        "37258",
        "37276",
        "37612",
        "43867",
        "47371",
        "48889",
        "51336",
        "52373",
        "52556",
        "57292",
        "58815",
        "64140",
    )
    assert opt._hyg_clean(set(sh) | set(w1), graph, root)
    assert opt._hyg_clean(set(sh) | set(w2), graph, root)
    assert (
        "17118"
        in ta.audit_attribute_node_hygiene(set(sh), graph.adj, graph.eff_nodes, root=root).zero_notable_sub_attrs
    )

    st = sim.BuildState(
        spec=spec,
        stage=next(s for s in spec.stages if s.name == "Late"),
        ascendancy_id="Duelist1",
        asc_nodes=("1276", "27144", "30726", "34463", "34566", "45394", "49874", "50042", "57008"),
        shared_nodes=sh,
        ws1_nodes=w1,
        ws2_nodes=w2,
        travel_map={},
        jewels={},
        items={},
        skills=(),
    )
    assert not opt._is_tree_split_hygiene_valid(st, graph)
    eff_budget = len(sh) + max(len(w1), len(w2))
    rep = opt._repair_ws_split_hygiene(sh, w1, w2, graph, root, eff_budget, 30, {}, w3=(), check_ws3=True)
    assert rep is not None
    rsh, rw1, rw2 = rep
    assert prog.verify_connected(set(rsh), root, graph.adj)
    assert not prog.validate_weapon_set_split(rsh, rw1, rw2, root, graph.adj, max_ws_points=30)
    assert opt._hyg_clean(set(rsh) | set(rw1), graph, root)
    assert opt._hyg_clean(set(rsh) | set(rw2), graph, root)
    assert opt._hyg_clean(set(rsh), graph, root)
    repaired_st = copy.copy(st)
    repaired_st.shared_nodes, repaired_st.ws1_nodes, repaired_st.ws2_nodes = tuple(rsh), tuple(rw1), tuple(rw2)
    assert opt._is_tree_split_hygiene_valid(repaired_st, graph)


def test_more_as_mult_standalone_line_only_and_viper_strike_pack_mult() -> None:
    """Conditional/wrapped more Attack Speed lines must not double-apply, and Viper Strike uses single-target pack mult."""
    ev = cat.load_skill_spec("Eviscerate")
    assert ev.more_as_mult == pytest.approx(1.0)
    assert ev.charge_more_as == pytest.approx(5.8)

    inf_step = cat.load_skill_spec("Infernal Step")
    assert inf_step.more_as_mult == pytest.approx(1.0)

    nm = cat.load_skill_spec("Nightmare")
    assert nm.more_as_mult == pytest.approx(1.0)

    cs = cat.load_skill_spec("Charged Slash")
    assert cs.more_as_mult == pytest.approx(1.15)

    er = cat.load_skill_spec("Earthrend")
    assert er.more_as_mult == pytest.approx(1.10)

    vs = cat.load_skill_spec("Viper Strike")
    assert vs.base_pack_mult == pytest.approx(1.15)
