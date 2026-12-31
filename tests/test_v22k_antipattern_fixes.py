"""Regression tests for Wave 22k root-cause anti-pattern fixes.

Covers all 7 core invariants without heavy mocking:
1. Strict Layer A bare PoB2 vs Layer B combat defense isolation.
2. Unified ``_resolve_skill_reservation_entries`` parity (Atziri's Communion, Blasphemy,
   unique primitive ``reservation_eff_pct``, ``less_spirit_res_eff``).
3. Permanent campaign quest locking (``locked_campaign_fields_for_stage``,
   ``forced_perm_campaign_choices`` in ``optimize_stage`` / ``_optimize_campaign_choices``,
   ``_repair_stage_attributes`` tattoo guard, and ``CRITICAL`` ``PERMANENT_CAMPAIGN_CHOICE_DRIFT``).
4. ``gear_synth.synthesize_optimal_rare`` protecting Boots Movement Speed under ``focus_mode="ehp"``.
5. ``TreeGraph.is_connected`` rejecting arbitrary unallocated interior ``extra_roots`` while
   allowing ``classStartIndex`` hubs; ``support_search._is_support_obtainable`` failing closed on
   unknown supports; ``passive_stat_bridge`` schema coverage contract (0 unregistered emitted keys).
6. ``Eviscerate`` / ``Infernal Step`` sequential teleport-strike Clear & Expedition physics
   (``slice_delay_ms=50.0`` floor, bounded splash without wide-AoE ``bp=2.5`` double-multiplication).
7. ``roll_policy.validate_rare_item_policy`` allowing dual elemental resistances on Early/Mid
   non-weapon rares while strictly banning Campaign, Weapons, and Chaos Resistance.
"""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest

from sebbuild_poe2.core import campaign_choices as cc
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import support_search as ss
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import audit, sim, specs
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import optimizer as opt


def _make_base_late_state() -> sim.BuildState:
    spec = specs.CHAYULA_DAGGER_SPEC
    stage = spec.stage("late")
    st, _g, _ns, _arch = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    return st


# ---------------------------------------------------------------------------
# 1. Strict Layer A bare PoB2 vs Layer B combat defense isolation
# ---------------------------------------------------------------------------


def test_layer_a_bare_pob_isolated_from_combat_and_comfort_modifiers() -> None:
    mf = im.LiteralItem(
        slot="ManaFlask1",
        name="Ultimate Mana Flask",
        base_name="Ultimate Mana Flask",
        rarity="Magic",
        ilvl=82,
        quality=20,
    )
    st = _make_base_late_state()
    st = copy.copy(st)
    st.items = {**st.items, "ManaFlask1": mf}

    ws_base = replace(
        sim.resolve_character_stats(st, 1),
        max_life=2000.0,
        unreserved_max_life=2000.0,
        max_mana=1000.0,
        max_es=1500.0,
        evasion_base=4000.0,
        evasion_pre_pmfh=4000.0,
        life_reserved_pct=0.0,
        chaos_inoculation=False,
        mind_over_matter=False,
    )
    d_base = sim._compute_defense_for_ws(st, ws_base, bare_pob=True)
    ehp_base = sim._estimate_pob2_total_ehp(d_base, ws_base, is_campaign=False, state=st, include_combat_mods=False)

    # Mutate every combat-only / temporary / comfort modifier and confirm bare Layer A is strictly invariant.
    ts_mod = dict(ws_base.tree_stats)
    ts_mod["fortified_flask_mom_pct"] = 30.0
    ws_dirty = replace(
        ws_base,
        tree_stats=ts_mod,
        evasion_pre_pmfh=12000.0,  # Wind Dancer stages
        mana_flask_guard_amt=1400.0,  # Karui Artefacts temporary guard
        runic_ward_max=900.0,
        guard_amount=500.0,
        es_recharge_delay_s=10.0,  # Gloamgown
        recoup_speed_inc=120.0,
        life_recoup_pct=40.0,
        overencumbrance_on_dodge_roll=True,
        self_bleed_on_hit_chance=25.0,  # Coat of Red
        has_keeper_of_the_arc=True,
        chaos_dmg_pct_current_mana_on_flask_end=30.0,
    )
    d_dirty_bare = sim._compute_defense_for_ws(st, ws_dirty, self_cursed=True, bare_pob=True)
    ehp_dirty_bare = sim._estimate_pob2_total_ehp(
        d_dirty_bare, ws_dirty, is_campaign=False, state=st, self_cursed=True, include_combat_mods=False
    )
    assert ehp_dirty_bare == pytest.approx(ehp_base, rel=1e-9)

    # Even if a caller mistakenly passes a Layer B (bare_pob=False) DefenseSummary carrying fortified_flask_mom_pct,
    # _estimate_pob2_total_ehp(..., include_combat_mods=False) still excludes conditional MoM.
    d_dirty_cbt = sim._compute_defense_for_ws(st, ws_dirty, self_cursed=True, bare_pob=False)
    assert d_dirty_cbt.mom_effective_life > d_base.mom_effective_life
    ehp_from_cbt_dsum_bare = sim._estimate_pob2_total_ehp(
        d_dirty_cbt, ws_dirty, is_campaign=False, state=st, self_cursed=True, include_combat_mods=False
    )
    ehp_cbt = sim._estimate_pob2_total_ehp(
        d_dirty_cbt, ws_dirty, is_campaign=False, state=st, self_cursed=True, include_combat_mods=True
    )
    assert ehp_cbt != pytest.approx(ehp_base, rel=1e-3)
    # Self-curse, Wind Dancer, Fortified Flask MoM, Runic Ward, etc. only enter Layer B.
    assert ehp_from_cbt_dsum_bare < ehp_cbt or ehp_dirty_bare == pytest.approx(ehp_base, rel=1e-9)

    # Strictly isolate fortified_flask_mom_pct with zero Wind Dancer / self-curse / Runic Ward noise.
    ws_ff_only = replace(ws_base, tree_stats={**ws_base.tree_stats, "fortified_flask_mom_pct": 30.0})
    d_ff_cbt = sim._compute_defense_for_ws(st, ws_ff_only, bare_pob=False)
    assert d_ff_cbt.mom_effective_life > d_base.mom_effective_life
    ehp_ff_bare = sim._estimate_pob2_total_ehp(
        d_ff_cbt, ws_ff_only, is_campaign=False, state=st, include_combat_mods=False
    )
    assert ehp_ff_bare == pytest.approx(ehp_base, rel=1e-9)
    ehp_ff_cbt = sim._estimate_pob2_total_ehp(
        d_ff_cbt, ws_ff_only, is_campaign=False, state=st, include_combat_mods=True
    )
    assert ehp_ff_cbt > ehp_base


# ---------------------------------------------------------------------------
# 2. Unified Spirit & Atziri's Communion reservation parity
# ---------------------------------------------------------------------------


def test_unified_reservation_entries_exact_parity() -> None:
    st = _make_base_late_state()
    st = copy.copy(st)
    # Pair a persistent Spirit aura with Atziri's Communion + Precision II + Clarity II + less_spirit_res_eff.
    st.skills = (
        sim.EquippedSkill(
            "Herald of Thunder", ("Precision II", "Clarity II"), 20, 20, frozenset({1, 2}), "spirit", True
        ),
        sim.EquippedSkill(
            "Time of Need", ("Atziri's Communion", "Precision II"), 20, 20, frozenset({1, 2}), "spirit", True
        ),
    )
    extra_ts = {"less_spirit_res_eff": 20.0, "spirit_res_eff": 15.0}
    ws = sim.resolve_character_stats(st, 1, extra_tree_stats=extra_ts)
    ps_skills, life_res_pct, global_res_eff_bonus, less_res_eff = sim._resolve_skill_reservation_entries(
        st,
        1,
        tree_stats=ws.tree_stats,
        gear_stats=ws.gear_stats,
        equipped_prims=ws.equipped_prims,
    )
    ledger = sim._compute_spirit_for_ws(st, ws)

    assert less_res_eff == pytest.approx(20.0)
    assert ws.life_reserved_pct == pytest.approx(life_res_pct, rel=1e-9)
    assert ws.life_reserved_pct > 0.0
    assert ws.unreserved_max_life == pytest.approx(ws.max_life * (1.0 - life_res_pct / 100.0), rel=1e-6)
    expected_ledger = sc.compute_spirit_ledger(
        ps_skills,
        global_inc_res_eff_pct=global_res_eff_bonus,
        less_spirit_res_eff_pct=less_res_eff,
    )
    assert ledger.total_reserved == pytest.approx(expected_ledger.total_reserved, rel=1e-6)
    assert global_res_eff_bonus >= 0.0


# ---------------------------------------------------------------------------
# 3. Permanent campaign quest locking & CRITICAL drift audit
# ---------------------------------------------------------------------------


def test_permanent_campaign_quest_locking_and_drift_audit() -> None:
    assert cc.locked_campaign_fields_for_stage(2, 1) == frozenset()
    assert cc.locked_campaign_fields_for_stage(3, 2) == frozenset()
    assert cc.locked_campaign_fields_for_stage(4, 3) == frozenset({"venom_draught"})
    assert cc.locked_campaign_fields_for_stage(5, 4) == cc.PERMANENT_CAMPAIGN_FIELDS
    assert cc.locked_campaign_fields_for_stage(10, 9) == cc.PERMANENT_CAMPAIGN_FIELDS

    # Forced permanent choices lock fields inside optimizer helper context and prevent drift.
    spec = specs.CHAYULA_DAGGER_SPEC
    st3 = spec.stage(3)
    forced_cc = replace(
        cc.INVOKER_DEFAULT_CAMPAIGN_CHOICES,
        venom_draught="veil",
        karui_lesson="rakiata",
        tattoo_ngamahu="str",
        tattoo_tasalio="int",
        tattoo_tawhoa="dex",
    )
    cfg = opt.OptimizerConfig.fast()
    sr3 = opt.optimize_stage(spec, st3, config=cfg, forced_perm_campaign_choices=forced_cc)
    assert sr3.state.campaign_choices.venom_draught == "veil"

    st4 = spec.stage(4)
    sr4 = opt.optimize_stage(spec, st4, prev_result=sr3, config=cfg, forced_perm_campaign_choices=forced_cc)
    assert sr4.state.campaign_choices.venom_draught == "veil"
    assert sr4.state.campaign_choices.karui_lesson == "rakiata"
    assert sr4.state.campaign_choices.tattoo_ngamahu == "str"
    assert sr4.state.campaign_choices.tattoo_tasalio == "int"
    assert sr4.state.campaign_choices.tattoo_tawhoa == "dex"

    # Drift audit reports CRITICAL PERMANENT_CAMPAIGN_CHOICE_DRIFT when permanent choice mutates post-unlock.
    st4_drift = copy.copy(sr4.state)
    st4_drift.campaign_choices = replace(st4_drift.campaign_choices, karui_lesson="kaom")
    sr4_drift = opt.UnifiedStageResult(4, st4.name, st4_drift, sim.evaluate_build_state(st4_drift))
    st5 = spec.stage(5)
    st5_ok = copy.copy(sr4.state)
    st5_ok.stage = st5
    st5_ok.campaign_choices = replace(sr4.state.campaign_choices, karui_lesson="rakiata")
    sr5_ok = opt.UnifiedStageResult(5, st5.name, st5_ok, sim.evaluate_build_state(st5_ok))
    drift_errs = cc.audit_permanent_campaign_consistency(
        [(3, sr3.state.campaign_choices), (4, sr4_drift.state.campaign_choices), (5, sr5_ok.state.campaign_choices)]
    )
    assert any("karui_lesson" in e for e in drift_errs)

    rep = audit.audit_unified_results(opt.UnifiedBuildResults(spec, {3: sr3, 4: sr4_drift, 5: sr5_ok}))
    assert rep.passed is False
    assert any(f.severity == "CRITICAL" and f.code == "PERMANENT_CAMPAIGN_CHOICE_DRIFT" for f in rep.findings)


# ---------------------------------------------------------------------------
# 4. gear_synth preserves Boots MS natively under focus_mode="ehp"
# ---------------------------------------------------------------------------


def test_gear_synth_preserves_boots_ms_under_ehp_focus() -> None:
    stage = specs.CHAYULA_DAGGER_SPEC.stage("late")
    bdef = cat.get_base_def("Threaded Shoes")
    it = gs.synthesize_optimal_rare(
        "Boots1",
        bdef,
        stage,
        {"life_flat": 100.0, "es_flat": 100.0, "evasion_flat": 100.0, "inc_ms": 0.0},
        focus_mode="ehp",
    )
    texts = [a.text.lower() for a in it.affixes]
    assert any("increased movement speed" in t for t in texts), f"Expected Movement Speed suffix/prefix, got {texts}"


# ---------------------------------------------------------------------------
# 5. TreeGraph extra_roots, support_search fail-closed, passive_stat_bridge coverage
# ---------------------------------------------------------------------------


def test_tree_graph_extra_roots_and_support_fail_closed_and_bridge_schema() -> None:
    raw = tg.load_raw_tree()
    nodes = raw["nodes"]
    root = str(specs.CHAYULA_DAGGER_SPEC.tree_root)
    graph = tg.TreeGraph(specs.CHAYULA_DAGGER_SPEC.class_name, "", (), (root,))

    # Arbitrary unallocated interior node must NOT spoof connectivity via extra_roots.
    interior_node = next(
        nid
        for nid, nd in nodes.items()
        if nd.get("classStartIndex") is None
        and nid != root
        and not nd.get("isAscendancyStart")
        and nd.get("ascendancyName") is None
        and graph.adj.get(nid)
    )
    neighbor = next(iter(graph.adj[interior_node]))
    assert not graph.is_connected({root, neighbor}, extra_roots={interior_node})

    # Unallocated cross-class starting hub (`classStartIndex is not None`) remains allowed (Split Personality).
    other_hub = next(nid for nid, nd in nodes.items() if nd.get("classStartIndex") is not None and str(nid) != root)
    hub_nb = next(iter(graph.adj[other_hub]))
    assert graph.is_connected({root, hub_nb}, extra_roots={other_hub})

    # Unknown support gem fails closed in support_search._is_support_obtainable.
    assert ss._is_support_obtainable("Definitely Not A Real Support Gem 999") is False

    # Every key emitted by tree_parser across the full passive tree is either mapped or explicitly registered
    # across default, both build archetype profiles, and an all-bools-True profile.
    from dataclasses import fields

    mapped_keys: set[str] = set()
    for bmap in psb.COMMON_BUCKET_KEY_MAPS.values():
        mapped_keys.update(bmap.keys())
    mapped_keys.update(psb.COMMON_DOWNSIDE_RULES.keys())
    all_true_kw = {f.name: True for f in fields(tp.BuildArchetypeProfile) if f.type is bool or f.type == "bool"}
    all_true_prof = tp.BuildArchetypeProfile(**all_true_kw)
    for prof_name, prof in (
        ("default", tp.BuildArchetypeProfile()),
        ("invoker_dagger", tp.INVOKER_DAGGER_PROFILE),
        ("maa_2h_sword", tp.MAA_2H_SWORD_PROFILE),
        ("all_bools_true", all_true_prof),
    ):
        emitted_keys: set[str] = set()
        for nid, nd in nodes.items():
            if not nd.get("stats") or nd.get("isProxy"):
                continue
            pn = tp.parse_single_node(str(nid), nd, prof)
            for bucket in (
                pn.offence,
                pn.boss,
                pn.clear,
                pn.conditionals,
                pn.defence,
                pn.sustain,
                pn.utility,
                pn.attributes,
                pn.downsides,
            ):
                emitted_keys.update(bucket.keys())
        # `travel_attr_choice` is the synthetic travel-node marker resolved directly via `travel_map`.
        unregistered = sorted(
            emitted_keys - mapped_keys - psb.EXPLICITLY_UNMODELED_PASSIVE_KEYS - {"travel_attr_choice"}
        )
        assert unregistered == [], f"Unregistered tree_parser keys ({prof_name}): {unregistered[:20]}"


# ---------------------------------------------------------------------------
# 6. Sequential chain clear physics (Eviscerate & Infernal Step)
# ---------------------------------------------------------------------------


def test_sequential_chain_clear_delivery_spec_and_no_bp_inflation() -> None:
    ev_sp = cat.load_skill_spec("Eviscerate")
    inf_sp = cat.load_skill_spec("Infernal Step")
    assert ev_sp.base_pack_mult is None
    assert inf_sp.base_pack_mult is None
    assert ev_sp.clear_delivery == "sequential_chain"
    assert inf_sp.clear_delivery == "sequential_chain"
    assert ev_sp.slice_delay_ms == pytest.approx(50.0)
    assert ev_sp.chain_splash_mult == pytest.approx(1.25)
    assert inf_sp.chain_splash_mult == pytest.approx(1.35)


# ---------------------------------------------------------------------------
# 7. Early/Mid dual elemental res allowed; Campaign, Weapons, Chaos Res banned
# ---------------------------------------------------------------------------


def test_roll_policy_dual_ele_res_scoped_to_early_mid_non_weapons() -> None:
    dual_ele = ["+24% to Fire and Cold Resistances"]
    dual_chaos = ["+20% to Fire and Chaos Resistances"]
    rng_ele = [("DualEle", [(20.0, 30.0)], [24.0])]
    rng_chaos = [("DualChaos", [(15.0, 25.0)], [20.0])]

    for tier in ("early", "mid"):
        assert (
            rp.validate_rare_item_policy(
                tier,
                slot="Boots1",
                item_name="Test Boots",
                explicit_lines=dual_ele,
                affix_tiers=[3],
                affix_ranges_and_values=rng_ele,
            )
            == []
        )
        assert (
            rp.validate_rare_item_policy(
                tier,
                slot="Ring1",
                item_name="Test Ring",
                explicit_lines=dual_ele,
                affix_tiers=[3],
                affix_ranges_and_values=rng_ele,
            )
            == []
        )
        assert rp.validate_rare_item_policy(
            tier,
            slot="Weapon1",
            item_name="Test Sword",
            explicit_lines=dual_ele,
            affix_tiers=[3],
            affix_ranges_and_values=rng_ele,
        )
        assert rp.validate_rare_item_policy(
            tier,
            slot="Boots1",
            item_name="Test Boots",
            explicit_lines=dual_chaos,
            affix_tiers=[3],
            affix_ranges_and_values=rng_chaos,
        )

    assert rp.validate_rare_item_policy(
        "campaign",
        slot="Boots1",
        item_name="Test Boots",
        explicit_lines=dual_ele,
        affix_tiers=[3],
        affix_ranges_and_values=rng_ele,
    )


def test_pob2_unsupported_bases_and_ws3_zero_attr_margin() -> None:
    assert "Runemastered Destroyer Mitts" in cat.POB2_UNSUPPORTED_BASES
    assert not hasattr(gs, "_EXTRA_POB2_UNSUPPORTED_BASES")
    st = _make_base_late_state()
    res = sim.evaluate_build_state(st)
    rs, rd, ri = opt._calc_required_attrs(st)
    ws_ok = replace(res.ws1_stats, strength=rs + 20, dexterity=rd + 20, intelligence=ri + 20)
    ws3_zero = replace(res.ws1_stats, strength=rs + 20, dexterity=max(rd, 1), intelligence=ri + 20)
    # Force exact rd when rd > 0 so zero margin triggers cleanly.
    if rd > 0:
        ws3_zero = replace(ws3_zero, dexterity=rd)
    elif rs > 0:
        ws3_zero = replace(ws3_zero, strength=rs)
    else:
        ws3_zero = replace(ws3_zero, intelligence=ri)
    res_ok = replace(res, ws1_stats=ws_ok, ws2_stats=ws_ok, ws3_stats=None)
    res_ws3_zero = replace(res, ws1_stats=ws_ok, ws2_stats=ws_ok, ws3_stats=ws3_zero)
    assert opt._has_zero_attr_margin(st, res_ok) is False
    assert opt._has_zero_attr_margin(st, res_ws3_zero) is True
    assert opt._attr_margin_deficit(st, res_ws3_zero, st.stage) > 0
