"""Focused regression tests for v9 root-cause unified engine fixes.

Covers:
  1. `compute_smooth_stat_jacobian` loud key validation + real-simulator nonzero derivatives for
     `inc_phys`, `crit_chance_inc`, `crit_multi`, `attack_speed`, `life_pct`, `es_pct`, `mana_regen_pct`.
  2. `Embrace the Night` (`14793`) forces Spirit capacity = 0 in `sim.evaluate_build_state` (and Spirit
     keystone bridge handles `less_spirit_res_eff` and `passive_area_spirit`).
  3. `Overabundance III` belongs to `"Overabundance"` family and loses to `Overabundance II` due to self-curse.
  4. `Moment of Truth` (`17548`), `14958`, `Planned Departure` (`8531`), `Tenfold Attacks` (`25971`), and
     `Remorseless` (`44605`) conditional routing in `tree_parser.py`.
  5. `polish_stage_to_fixed_point` runs shared 1-for-1 and 2-node `(attr_parent + dead_leaf) -> 2 frontier`
     branch polish even when `ws1`/`ws2` are non-empty, and `StageOptimalityAudit.locked_node_count` is populated.
  6. Zero-impact leaf penalty in `score_all_nodes_from_jacobian`, grenade/bolt/crossbow exclusion in
     `dead_archetype_node_ids`, and `Original Sin` Ring2 slot canonicalization.
"""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest

from sebbuild_poe2.core import exact_polish as ep
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs


def test_compute_smooth_stat_jacobian_loud_key_validation() -> None:
    node_stats = {"1": {"inc_phys": 15.0}}

    # Missing required key on baseline (e.g. legacy mismatched `"boss_dps"` key) MUST raise KeyError loudly!
    def _bad_base(_dm):
        return {
            "boss_dps": 100.0,
            "clear_dps": 100.0,
            "expedition_clear_dps": 100.0,
            "effective_pool": 1000.0,
            "ehp": 5000.0,
            "mana_margin": 10.0,
        }

    with pytest.raises(KeyError, match="baseline metrics missing required keys"):
        ets.compute_smooth_stat_jacobian(node_stats, _bad_base)

    # Missing required key on perturbed evaluation MUST also raise KeyError loudly!
    def _bad_pert(dm):
        if not dm:
            return {"boss": 100.0, "clear": 100.0, "pool": 1000.0, "ehp": 5000.0, "mana": 1.0}
        return {"boss": 110.0, "ehp": 5000.0}

    with pytest.raises(KeyError, match="perturbed metrics"):
        ets.compute_smooth_stat_jacobian(node_stats, _bad_pert)

    # Valid dict without `"exp_clear"` defaults `"exp_clear"` to `"clear"` cleanly!
    def _good_no_exp(dm):
        mult = 1.0 + 0.01 * dm.get("inc_phys", 0.0)
        return {"boss": 100.0 * mult, "clear": 80.0 * mult, "pool": 1000.0, "ehp": 5000.0, "mana": 1.0}

    jac, base_s = ets.compute_smooth_stat_jacobian(node_stats, _good_no_exp)
    assert base_s["exp_clear"] == pytest.approx(80.0)
    assert jac["inc_phys"]["boss"] > 0.0
    assert jac["inc_phys"]["clear"] > 0.0
    assert jac["inc_phys"]["exp_clear"] == pytest.approx(jac["inc_phys"]["clear"])


def test_real_simulator_jacobian_nonzero_derivatives() -> None:
    spec = specs.CHAYULA_DAGGER_SPEC
    stage = spec.stages[8]  # Late Endgame (has EV/ES gear + crit daggers)
    st, graph, node_stats, _ = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    st, _ = opt._optimize_active_skills(st, opt.OptimizerConfig.fast())
    # Ensure EV/ES gear is equipped so both life_pct and es_pct have positive base pools
    w1 = st.items["Weapon1"]
    st = copy.copy(st)
    st.items = opt._assemble_stage_items(
        spec,
        stage,
        archetype="ev_es",
        weapon_base=w1.base_name,
        dual_wield=True,
        weapon_style="phys_crit",
    )

    accessed: set[str] = set()
    br = sim.evaluate_build_state(st, relax_attrs=True, _accessed_tree_keys=accessed)

    def _metrics(r: sim.SimResult) -> dict[str, float]:
        pool = max(1.0, float(min(r.defense_ws1.total_hit_pool, r.defense_ws2.total_hit_pool)))
        regen = max(1.0, float(min(r.ws1_stats.mana_regen_s, r.ws2_stats.mana_regen_s)))
        m_val = 0.25 * float(__import__("math").log(regen))
        for rep in (r.boss, r.clear):
            mr = rep.mana_report
            if mr is not None:
                m_val += 0.50 * (float(mr.min_pct_exact) / 100.0)
        return {
            "boss": max(1.0, float(r.boss.dps)),
            "clear": max(1.0, float(r.clear.dps)),
            "exp_clear": max(1.0, float(r.expedition.dps)),
            "pool": pool,
            "ehp": max(1.0, float(r.pob_ehp_est)),
            "mana": m_val,
        }

    base_m = _metrics(br)
    probe = ["inc_phys", "crit_chance_inc", "crit_multi", "attack_speed", "life_pct", "es_pct", "mana_regen_pct"]

    def _delta(dm):
        if not dm:
            return base_m
        r_p = sim.evaluate_build_state(st, extra_tree_stats=dm, relax_attrs=True)
        return _metrics(r_p)

    jac, _ = ets.compute_smooth_stat_jacobian(
        node_stats,
        _delta,
        reachable_nids=graph.eff_nodes.keys(),
        probe_keys=probe,
    )
    assert jac["inc_phys"]["boss"] > 0.0
    assert jac["crit_chance_inc"]["boss"] > 0.0
    assert jac["crit_multi"]["boss"] > 0.0
    assert jac["attack_speed"]["boss"] > 0.0
    assert jac["life_pct"]["pool"] > 0.0
    assert jac["es_pct"]["pool"] > 0.0
    assert jac["mana_regen_pct"]["mana"] > 0.0

    # Zero-impact node must receive negative bloat penalty in `score_all_nodes_from_jacobian`
    idx_g = ets.IndexedTreeGraph.from_tree_graph(graph, spec.tree_root)
    fake_ns = {nid: ({"totally_unused_stat": 15.0} if i == 1 else {}) for i, nid in enumerate(idx_g.idx_to_nid)}
    w_vec = ets.score_all_nodes_from_jacobian(idx_g, fake_ns, jac)
    if not idx_g.is_attr[1] and not idx_g.is_socket[1]:
        assert w_vec[1] < 0.0


def test_embrace_the_night_forces_zero_spirit_capacity() -> None:
    spec = specs.CHAYULA_DAGGER_SPEC
    stage = spec.stages[8]
    st, _, _, _ = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    st_with_etn = copy.copy(st)
    # Allocate Embrace the Night (14793) via disconnected_nodes to test Spirit resolution directly
    st_with_etn.disconnected_nodes = ("14793",)
    res = sim.evaluate_build_state(st_with_etn, relax_attrs=True)
    assert res.spirit_ledger.total_capacity == 0
    assert res.spirit_ws2.total_capacity == 0

    # Also verify `compute_spirit_ledger` handles `less_spirit_res_eff_pct` (Lord of the Wilds 50% less)
    # and preserves `passive_area_spirit` under Lead Me Through Grace.
    sk = sc.PersistentSpiritSkill("Wind Dancer", 30.0)
    led_base = sc.compute_spirit_ledger([sk], campaign_spirit=100, equipment_flat_spirit=50.0, passive_area_spirit=12.0)
    led_lotw = sc.compute_spirit_ledger([sk], campaign_spirit=100, less_spirit_res_eff_pct=50.0)
    led_lmtg = sc.compute_spirit_ledger(
        [sk],
        campaign_spirit=100,
        equipment_flat_spirit=50.0,
        passive_area_spirit=12.0,
        lead_me_through_grace=True,
        body_local_evasion=200.0,
        body_local_es=80.0,
    )
    assert led_base.reservations["Wind Dancer"] == 30
    assert led_lotw.reservations["Wind Dancer"] == 60
    assert led_lmtg.passive_area_spirit == 12
    assert led_lmtg.equipment_spirit_effective == 0
    assert led_lmtg.total_capacity == 100 + 12 + 10 + 10


def test_overabundance_iii_family_and_loses_to_overabundance_ii() -> None:
    assert gm.SUPPORT_GEM_FAMILIES["overabundance iii"] == ("Overabundance",)
    assert cat.get_support_effect("Overabundance III").self_curse_on_use is True
    assert cat.get_support_effect("Overabundance II").self_curse_on_use is False

    spec = specs.CHAYULA_DAGGER_SPEC
    stage = spec.stages[8]
    st, _, _, _ = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    base_sa = sim.EquippedSkill(
        name="Shadow Assault",
        supports=("Close Combat II", "Rapid Attacks II"),
        gem_lv=20,
        quality=20,
        weapon_sets=frozenset({1, 2}),
        role="boss",
        enabled=True,
    )
    st_ii = copy.copy(st)
    st_ii.skills = (replace(base_sa, supports=(*base_sa.supports, "Overabundance II")),)
    st_iii = copy.copy(st)
    st_iii.skills = (replace(base_sa, supports=(*base_sa.supports, "Overabundance III")),)

    r_ii = sim.evaluate_build_state(st_ii, relax_attrs=True)
    r_iii = sim.evaluate_build_state(st_iii, relax_attrs=True)
    assert cat.get_support_effect("Overabundance III").limit_mult == pytest.approx(2.0)
    assert r_iii.boss.dps > r_ii.boss.dps
    # Bare PoB2 Layer A stays uncursed; Layer B combat defense & objective penalize self-curse.
    assert r_iii.pob_ehp_est == pytest.approx(r_ii.pob_ehp_est, rel=1e-6)
    cbt_ii = sim._estimate_combat_ehp_for_ws(
        st_ii, r_ii.defense_ws2, r_ii.ws2_stats, r_ii.pob_ehp_est, is_campaign=False, is_boss_ws=True
    )
    cbt_iii = sim._estimate_combat_ehp_for_ws(
        st_iii, r_iii.defense_ws2, r_iii.ws2_stats, r_iii.pob_ehp_est, is_campaign=False, is_boss_ws=True
    )
    assert cbt_ii > cbt_iii
    assert r_iii.defense_ws2.phys_ehp < r_ii.defense_ws2.phys_ehp
    assert r_iii.defense_ws2.ele_ehp < r_ii.defense_ws2.ele_ehp
    # Self-curse on Overabundance III applies the 0.92x damage multiplier and Layer-B defence penalty.
    assert r_iii.boss.dps < r_ii.boss.dps * 2.0


def test_conditional_uptime_passive_stat_routing() -> None:
    raw_nodes = tg.load_raw_tree()["nodes"]
    prof = tp.BuildArchetypeProfile(uses_stun=True)

    # 17548 Moment of Truth & 14958: "if you haven't dealt a Critical Hit Recently" -> conditionals, NOT offence.crit_multi
    pn_mot = tp.parse_single_node("17548", raw_nodes["17548"], prof)
    assert "crit_multi" not in pn_mot.offence
    assert pn_mot.conditionals.get("crit_multi_no_recent_crit") == pytest.approx(40.0)

    pn_cd = tp.parse_single_node("14958", raw_nodes["14958"], prof)
    assert "crit_multi" not in pn_cd.offence
    assert pn_cd.conditionals.get("crit_multi_no_recent_crit") == pytest.approx(20.0)

    # 8531 Planned Departure: "exited your Presence Recently" -> conditionals, NOT offence.crit_multi
    pn_pd = tp.parse_single_node("8531", raw_nodes["8531"], prof)
    assert "crit_multi" not in pn_pd.offence
    assert pn_pd.conditionals.get("crit_multi_enemy_exited_presence_recently") == pytest.approx(35.0)

    # 25971 Tenfold Attacks: ONLY unconditional 4% -> offence.attack_speed; conditional 6% -> conditionals.as_if_hit_recently
    pn_ta = tp.parse_single_node("25971", raw_nodes["25971"], prof)
    assert pn_ta.offence.get("attack_speed") == pytest.approx(4.0)
    assert pn_ta.conditionals.get("as_if_hit_recently") == pytest.approx(6.0)

    # 44605 Remorseless: "within 2 metres" stun buildup -> conditionals.stun_buildup_close_range_inc
    pn_rem = tp.parse_single_node("44605", raw_nodes["44605"], prof)
    assert "stun_buildup_inc" not in pn_rem.offence
    assert pn_rem.conditionals.get("stun_buildup_close_range_inc") == pytest.approx(30.0)


def test_polish_stage_runs_shared_and_branch_polish_on_split_tree_and_tracks_locked() -> None:
    # Build a synthetic split graph where shared tree has an attribute node `10` holding a dead leaf `11`
    # hostage (cannot drop `11` alone because `10` becomes a dead-end attr; cannot drop `10` alone because
    # `11` disconnects!), while two positive frontier notables `20` and `21` sit adjacent to shared node `2`,
    # AND ws1=["30"] / ws2=["31"] are non-empty off shared node `2`!
    g = tg.TreeGraph.__new__(tg.TreeGraph)
    g.adj = {
        "0": ("1", "2"),
        "1": ("0", "2"),
        "2": ("0", "1", "10", "20", "21", "30", "31"),
        "10": ("2", "11"),
        "11": ("10",),
        "20": ("2",),
        "21": ("2",),
        "30": ("2",),
        "31": ("2",),
    }
    g.eff_nodes = {
        "0": {"name": "Root"},
        "1": {"name": "SharedLow", "isNotable": True},
        "2": {"name": "SharedHub", "isNotable": True},
        "10": {"name": "Attribute", "isGenericAttribute": True, "stats": ["+5 to any Attribute"]},
        "11": {"name": "DeadLeaf", "isNotable": True},
        "20": {"name": "GoodFrontierA", "isNotable": True},
        "21": {"name": "GoodFrontierB", "isNotable": True},
        "30": {"name": "WS1Clear", "isNotable": True},
        "31": {"name": "WS2Boss", "isNotable": True},
    }
    g.unlock_prereqs = {}
    g.satisfies_unlock_constraints = lambda _s: True  # type: ignore[method-assign]
    g.is_legal_allocation = lambda _s: True  # type: ignore[method-assign]

    w = {"1": 1.0, "2": 10.0, "10": 0.0, "11": -1.0, "20": 15.0, "21": 14.0, "30": 8.0, "31": 8.0}

    def _eval(sh, w1, w2, _bars, _disc):
        s1 = set(sh) | set(w1)
        s2 = set(sh) | set(w2)
        return sum(w[n] for n in s1) + sum(w[n] for n in s2), {}

    # Shared starts as ["2", "10", "11"] with ws1=["30"], ws2=["31"] non-empty!
    # Must prune `(10, 11)` together and replace with `(20, 21)` -> shared = {"2", "20", "21"}!
    res = ep.polish_stage_to_fixed_point(
        ["2", "10", "11"],
        {},
        g,
        "0",
        _eval,
        initial_ws1=["30"],
        initial_ws2=["31"],
        node_weights=w,
    )
    assert set(res.nodes) == {"2", "20", "21"}
    assert set(res.ws1_nodes) == {"30"}
    assert set(res.ws2_nodes) == {"31"}
    assert res.converged is True

    aud = ep.audit_stage_optimality(
        "split_locked_test",
        res.nodes,
        {},
        g,
        "0",
        _eval,
        ws1_nodes=res.ws1_nodes,
        ws2_nodes=res.ws2_nodes,
        required_nodes=["2"],
    )
    assert aud.is_provably_local_optimum is True
    assert aud.locked_node_count == 1


def test_dead_archetype_grenade_bolt_crossbow_and_original_sin_canonicalization() -> None:
    dead_maa = opt.dead_archetype_node_ids(specs.MAA_SWORD_SPEC, ())
    for nid in ("33420", "29514", "36169", "3109", "21077", "14602", "54985", "60191"):
        assert nid in dead_maa, f"Expected off-archetype grenade/bolt/crossbow node {nid} in dead_archetype_node_ids"
    # On Monk (where 41210 is Ricochet rather than Duelist's class-start Armed to the Teeth), 41210 is dead!
    dead_monk = opt.dead_archetype_node_ids(specs.CHAYULA_DAGGER_SPEC, ())
    assert "41210" in dead_monk
    assert "41210" not in dead_maa

    # Canonicalize Original Sin to Ring2 even when passed on Ring1 (or duplicated on Ring1+Ring2)
    stage = specs.CHAYULA_DAGGER_SPEC.stages[8]
    wb = cat.legal_weapon_bases(specs.CHAYULA_DAGGER_SPEC.allowed_weapon_classes, stage.ilvl_cap, stage=stage)[
        0
    ].base_name
    items = opt._assemble_stage_items(
        specs.CHAYULA_DAGGER_SPEC,
        stage,
        archetype="ev_es",
        weapon_base=wb,
        unique_overrides={"Ring1": "Original Sin"},
        ci_es_mode=True,
    )
    assert items["Ring2"].name == "Original Sin"
    assert items["Ring1"].name != "Original Sin"
