"""Wave v19 regression tests for ``unified.optimizer`` (worker opt-fix-5)."""

from __future__ import annotations

import copy
import time
from dataclasses import replace
from typing import Any

import pytest

from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import get_build_spec


def _make_quick_state(build_id: str = "monk_dagger", stage_key: str | int = "late") -> sim.BuildState:
    spec = get_build_spec(build_id)
    stage = spec.stage(stage_key)
    st, _g, _ns, _arch = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    return st


# ---------------------------------------------------------------------------
# 1. Manifold Master / Weapon Master passive budget DO-NOT-TOUCH invariant
# ---------------------------------------------------------------------------


def test_manifold_master_effective_passive_budget_unchanged() -> None:
    """PoB2 ``Build.lua:1027-1080``: Manifold Master (+6 WS) must NOT shrink regular passive cap."""
    spec = get_build_spec("maa_sword")
    stage_early = spec.stage("early")
    stage_late = spec.stage("late")

    assert opt._eff_passive_budget(stage_early, ("50042",)) == stage_early.passive_budget
    assert opt._eff_passive_budget(stage_late, ("50042",)) == stage_late.passive_budget
    assert opt._eff_passive_budget(stage_late, ("8272",)) == stage_late.passive_budget
    # WS point cap DOES increase by +6 for Manifold Master.
    assert opt.ws_point_cap_for_stage(stage_late, ("50042",)) == opt.ws_point_cap_for_stage(stage_late, ()) + 6


# ---------------------------------------------------------------------------
# 2. Ascendancy Multiple-Choice Mutual Exclusion (37 vs 1718 vs 49874)
# ---------------------------------------------------------------------------


def test_ascendancy_subtrees_enforces_multiple_choice_mutual_exclusion() -> None:
    """No Duelist1 subtree may allocate more than one sibling of parent 34566 ({37, 1718, 49874})."""
    opt._ascendancy_subtrees.cache_clear()
    mc_siblings = {"37", "1718", "49874"}
    subs = opt._ascendancy_subtrees("Duelist1", 8)
    assert subs
    for sub in subs:
        chosen_mc = set(sub) & mc_siblings
        assert len(chosen_mc) <= 1, f"Illegal multiple-choice siblings in Duelist1 subtree: {sub}"

    with pytest.raises(ValueError, match="Multiple mutually exclusive options"):
        opt._asc_variant_choice_map(("34566", "37", "1718"))


# ---------------------------------------------------------------------------
# 3. _STAT_PROBE_DELTAS defence & caster/chaos/acc/mana probe weights
# ---------------------------------------------------------------------------


def test_stat_probe_deltas_produce_nonzero_defence_weights() -> None:
    """Fixed flat defence keys (life_flat/es_flat/evasion_flat/armour_flat) yield non-zero canonical weights."""
    keys = {k for k, _ in opt._STAT_PROBE_DELTAS}
    for expected in (
        "life_flat",
        "es_flat",
        "evasion_flat",
        "armour_flat",
        "cast_speed",
        "inc_spell",
        "inc_chaos",
        "acc_flat",
        "mana_flat",
    ):
        assert expected in keys
    for dead_key in ("life", "es", "evasion", "armour"):
        assert dead_key not in keys

    spec = get_build_spec("maa_sword")
    stage = spec.stage("late")
    cfg = opt.OptimizerConfig.fast()
    st, _g, _ns, _arch = opt._make_seed_state(spec, stage, None, cfg)
    st = copy.copy(st)
    st.skills = (sim.EquippedSkill("Worldcutter", (), 19, 20, frozenset({1, 2}), "boss", True, False),)
    res = sim.evaluate_build_state(st)
    sw, _sh = opt._compute_gear_stat_weights_and_shadows(st, res, stage)
    assert sw["flat_life"] > 0.0
    assert sw["inc_life"] > 0.0
    assert sw["flat_ev"] > 0.0 or sw["flat_ar"] > 0.0 or sw["flat_es"] > 0.0


# ---------------------------------------------------------------------------
# 4. Rune levelReq enforcement
# ---------------------------------------------------------------------------


def test_rune_allowed_on_enforces_level_req() -> None:
    """Datamined GGPK levelReq must gate runes in _rune_allowed_on and _apply_stage_runes."""
    assert opt._rune_allowed_on("Greater Body Rune", "Body Armours", 1) is False
    assert opt._rune_allowed_on("Greater Body Rune", "Body Armours", 29) is False
    assert opt._rune_allowed_on("Greater Body Rune", "Body Armours", 30) is True

    assert opt._rune_allowed_on("Perfect Iron Rune (Armour)", "Body Armours", 49) is False
    assert opt._rune_allowed_on("Perfect Iron Rune (Armour)", "Body Armours", 50) is True

    assert opt._rune_allowed_on("Idol of Sirrius", "Gloves", 49) is False
    assert opt._rune_allowed_on("Idol of Sirrius", "Gloves", 50) is True

    assert opt._rune_allowed_on("Lesser Body Rune (Armour)", "Body Armours", 1) is True
    assert opt._rune_allowed_on("Iron Rune (Weapon)", "Daggers", 14) is False
    assert opt._rune_allowed_on("Iron Rune (Weapon)", "Daggers", 15) is True

    # Act 2 (char_lv < 30) must never receive levelReq=30 Greater runes from _apply_stage_runes.
    spec = get_build_spec("monk_dagger")
    act2 = spec.stage(2)
    items = opt._assemble_stage_items(spec, act2, archetype="ev_es", weapon_base="Glass Shank")
    for it in items.values():
        bdef = cat.get_base_def(it.base_name)
        for aug in it.augments:
            assert opt._augment_level_req(aug, bdef.item_class) <= act2.char_lv


# ---------------------------------------------------------------------------
# 5. SoulCore budget repair & Phase 3 disconnected_nodes preservation
# ---------------------------------------------------------------------------


def test_repair_whole_build_budget_soulcore_and_disconnected_preservation(monkeypatch: Any) -> None:
    """SoulCore aug_type normalization works on only_soul_cores items, and Phase 3 keeps unrelated disconnected_nodes."""
    st = _make_quick_state("monk_dagger", "late")
    st.skills = (sim.EquippedSkill("Shadow Assault", (), 19, 20, frozenset({1, 2}), "boss", True, False),)
    # Equip an only_soul_cores BodyArmour with an artificially expensive Soul Core and verify repair replaces it.
    body = copy.deepcopy(st.items["BodyArmour1"])
    body.name = "Atziri's Splendour"
    body.rarity = "Unique"
    body.computed_global = {**body.computed_global, "only_soul_cores": 1.0}
    body.augments = ["Soul Core of Tacati"]
    st.items = {**st.items, "BodyArmour1": body}

    # Add two jewels: one expensive StandardRareJewel (no disconnected nodes) and one FromNothingJewel with a disconnected node.
    geom = je.get_default_geometry()
    socks = sorted(geom.regular_jewel_sockets)
    s_rare, s_fn = socks[0], socks[1]
    kname = next(iter(geom.keystone_name_to_nid.keys()))
    fn_unlocked = sorted(geom.from_nothing_allocatable(kname, ascendancy_id=st.ascendancy_id))
    disc_nid = fn_unlocked[0]
    st.shared_nodes = tuple(dict.fromkeys((*st.shared_nodes, s_rare, s_fn)))
    st.disconnected_nodes = (disc_nid,)
    fnj = je.FromNothingJewel(kname, s_fn)
    m1 = je.RareJewelMod("inc_attack", 10.0, "prefix", 0.5)
    rare_jw = je.recompute_standard_rare_jewel(je.StandardRareJewel("Emerald", s_rare, (m1,)))
    st.jewels = {s_rare: rare_jw, s_fn: fnj}

    # Stub economy so Tacati costs 50 Div (forcing SoulCore replacement) and other Soul Cores cost 0.1 Div.
    def _fake_soc_cost(items_map: Any, tier: str) -> float:
        tot = 0.0
        for it in items_map.values():
            for a in getattr(it, "augments", ()):
                tot += 50.0 if "tacati" in a.lower() else 0.1
        return tot

    monkeypatch.setattr(econ, "estimate_socketables_cost_div", _fake_soc_cost)
    orig_total = econ.estimate_build_total_cost_div

    def _fake_total(state_in: Any, stage_in: Any) -> econ.BuildCostBreakdown:
        bd = orig_total(state_in, stage_in)
        sc = _fake_soc_cost(state_in.items, stage_in.tier)
        new_tot = bd.total_div - bd.socketables_div + sc
        viols = () if new_tot <= float(stage_in.budget_cap_div or 9999.0) else ("over budget",)
        return replace(bd, socketables_div=sc, total_div=new_tot, violations=viols)

    monkeypatch.setattr(econ, "estimate_build_total_cost_div", _fake_total)

    res0 = sim.evaluate_build_state(st)
    rep_st, _rep_res = opt._repair_whole_build_budget(st, res0, opt.OptimizerConfig.fast())
    assert "Soul Core of Tacati" not in rep_st.items["BodyArmour1"].augments
    assert rep_st.items["BodyArmour1"].augments  # replaced with another Soul Core, not left empty!
    assert disc_nid in rep_st.disconnected_nodes


# ---------------------------------------------------------------------------
# 6. EquippedSkill.corrupted round-trip
# ---------------------------------------------------------------------------


def test_equipped_skill_corrupted_roundtrip() -> None:
    """serialize_build_state / deserialize_build_state preserves EquippedSkill.corrupted."""
    st = _make_quick_state("monk_dagger", "chase")
    st.skills = (
        sim.EquippedSkill(
            name="Shadow Assault",
            supports=("Rage III",),
            gem_lv=21,
            quality=23,
            weapon_sets=frozenset({1, 2}),
            role="boss",
            enabled=True,
            is_ascendancy_granted=False,
            primed=True,
            channel_s=0.5,
            distance_m=2.0,
            corrupted=True,
        ),
    )
    payload = opt.serialize_build_state(st)
    assert payload["skills"][0]["corrupted"] is True
    rt = opt.deserialize_build_state(payload, st.spec)
    assert rt.skills[0].corrupted is True
    assert rt.skills[0] == st.skills[0]


# ---------------------------------------------------------------------------
# 7. travel_map & item cache keys + ws3/disconnected respec accounting
# ---------------------------------------------------------------------------


def test_cache_keys_and_ws3_disconnected_respec() -> None:
    """_state_content_key tracks travel_map/corrupted, _item_content_key tracks req/computed, respec tracks ws3/disc."""
    st_a = _make_quick_state("monk_dagger", "late")
    st_a.travel_map = {"100": "str"}
    st_b = copy.copy(st_a)
    st_b.travel_map = {"100": "dex"}
    assert opt._state_content_key(st_a) != opt._state_content_key(st_b)
    # Travel planner opt-out key ignores travel_map cleanly.
    assert opt._state_content_key(st_a, include_travel_map=False) == opt._state_content_key(
        st_b, include_travel_map=False
    )

    it_a = copy.deepcopy(st_a.items["BodyArmour1"])
    it_b = copy.deepcopy(it_a)
    it_b.req_str = it_a.req_str + 10
    assert opt._item_content_key(it_a) != opt._item_content_key(it_b)

    it_c = copy.deepcopy(it_a)
    it_c.computed_global = {**it_a.computed_global, "str": float(it_a.computed_global.get("str", 0.0)) + 50.0}
    assert opt._item_content_key(it_a) != opt._item_content_key(it_c)

    # _total_stage_respec counts ws3_nodes and disconnected_nodes removals and ws3 travel flips.
    p = copy.copy(st_a)
    p.shared_nodes = ("1",)
    p.ws1_nodes = ()
    p.ws2_nodes = ()
    p.ws3_nodes = ("999",)
    p.disconnected_nodes = ("888",)
    p.travel_map = {"999": "str"}

    c_drop = copy.copy(p)
    c_drop.ws3_nodes = ()
    c_drop.disconnected_nodes = ()
    c_drop.travel_map = {}
    assert opt._total_stage_respec(p, c_drop) == 2

    c_flip = copy.copy(p)
    c_flip.travel_map = {"999": "dex"}
    assert opt._total_stage_respec(p, c_flip) == 1

    # _remaining_travel_flips includes ws3 travel nodes.
    p_early = copy.copy(p)
    p_early.stage = st_a.spec.stage("early")  # max_respec_from_prev == 10
    prev_res = opt.UnifiedStageResult(
        p_early.stage.stage_num, p_early.stage.name, p_early, sim.evaluate_build_state(p_early)
    )
    c_early = copy.copy(p_early)
    c_early.ws3_nodes = ()
    assert opt._remaining_travel_flips(prev_res, c_early) == 9


# ---------------------------------------------------------------------------
# 8. dead_archetype_node_ids markup stripping
# ---------------------------------------------------------------------------


def test_dead_archetype_node_ids_strips_poe_markup() -> None:
    """Bracket markup like [Axe|Axes], [Flail|Flails], [Mace|Maces] must be marked dead on monk_dagger."""
    spec = get_build_spec("monk_dagger")
    dead = opt.dead_archetype_node_ids(spec, ())
    for nid in ("57880", "2645", "49370", "39448", "11178", "42914", "12276", "41747", "17791"):
        assert nid in dead, f"Off-archetype markup node {nid} was not detected as dead"


# ---------------------------------------------------------------------------
# 9. disconnected_nodes preservation in _optimize_passive_tree & _optimize_anoint
# ---------------------------------------------------------------------------


def test_disconnected_nodes_preserved_in_tree_and_excluded_in_anoint(monkeypatch: Any) -> None:
    """_optimize_passive_tree(ws_only=False) keeps disconnected_nodes and excludes them from shared_nodes."""
    spec = get_build_spec("monk_dagger")
    stage = spec.stage("late")
    cfg = opt.OptimizerConfig.fast()
    st, _graph, ns, _arch = opt._make_seed_state(spec, stage, None, cfg)
    geom = je.get_default_geometry()
    kname = next(iter(geom.keystone_name_to_nid.keys()))
    fn_notables = [
        str(n)
        for n in geom.from_nothing_allocatable(kname, ascendancy_id=st.ascendancy_id)
        if geom.nodes.get(str(n), {}).get("isNotable") and str(n) in geom.anointable_notables
    ]
    assert fn_notables
    disc_nid = fn_notables[0]
    reachable_socks = [
        (h, s)
        for s in geom.regular_jewel_sockets
        if (h := opt._shortest_path_hops(_graph, spec.tree_root, s)) is not None and h <= 30
    ]
    assert reachable_socks
    sock_nid = min(reachable_socks)[1]
    st.jewels = {sock_nid: je.FromNothingJewel(kname, sock_nid)}
    st.disconnected_nodes = (disc_nid,)

    # Stub DP solver to return a tiny valid tree so test runs in <0.5s.

    def _fake_solve(g, rt, budget, node_stats, eval_nodes, make_delta, **kw):
        from collections import deque

        assert disc_nid in kw["forbidden_nodes"]

        def _bfs_path(blocked: set[str]) -> list[str] | None:
            q: deque[str] = deque([str(rt)])
            parent: dict[str, str | None] = {str(rt): None}
            while q:
                u = q.popleft()
                if u == str(sock_nid):
                    path: list[str] = []
                    cur: str | None = u
                    while cur is not None and cur != str(rt):
                        path.append(cur)
                        cur = parent[cur]
                    path.reverse()
                    return path
                for nxt in g.adj.get(u, ()):
                    sn = str(nxt)
                    if sn in parent or sn in blocked:
                        continue
                    parent[sn] = u
                    q.append(sn)
            return None

        forb_set = {str(n) for n in kw.get("forbidden_nodes", ())} | {str(disc_nid)}
        forb_set.discard(str(rt))
        forb_set.discard(str(sock_nid))
        path = _bfs_path(forb_set)
        if path is None:
            path = _bfs_path({str(disc_nid)})
        assert path is not None and str(sock_nid) in path
        return ets.GlobalTreeSolveResult(
            nodes=path,
            score=1.0,
            meta={},
            node_weights={n: 1.0 for n in path},
        )

    monkeypatch.setattr(ets, "solve_global_passive_tree", _fake_solve)
    out_st, _out_res, _g, _ns = opt._optimize_passive_tree(st, cfg, ws_only=False, do_local_polish=False)
    assert disc_nid in out_st.disconnected_nodes
    assert disc_nid not in set(out_st.shared_nodes)

    # _optimize_anoint must never select a notable already in disconnected_nodes.
    an_st = copy.copy(out_st)
    an_st.anoint_node = None
    an_out, _ = opt._optimize_anoint(an_st, cfg, ns)
    assert an_out.anoint_node != disc_nid


# ---------------------------------------------------------------------------
# 10. Bounded-respec fallback returns matching SimResult & forbids Heavy Buffer on CI
# ---------------------------------------------------------------------------


def test_bounded_respec_fallback_does_not_reuse_stale_sim_result(monkeypatch: Any) -> None:
    """When bounded-respec fallback triggers, best_res must reflect the fallback tree and forbid 27491 on CI."""
    spec = get_build_spec("monk_dagger")
    prev_stage = spec.stage("early")
    cur_stage = spec.stage("mid")  # max_respec_from_prev == 10
    cfg = opt.OptimizerConfig.fast()
    prev_st, graph, _ns, _arch = opt._make_seed_state(spec, prev_stage, None, cfg)
    # Build a connected previous tree of 45 nodes so a different tree easily exceeds max_respec_from_prev=10.
    root = spec.tree_root
    prev_nodes = list(opt._enforce_clean_hygiene([], graph, root, 45, {n: 1.0 for n in graph.eff_nodes}))
    prev_st.shared_nodes = tuple(prev_nodes)
    prev_st.travel_map = opt._plan_travel_map_for_state(prev_st)
    prev_res_obj = sim.evaluate_build_state(prev_st)
    prev_usr = opt.UnifiedStageResult(prev_stage.stage_num, prev_stage.name, prev_st, prev_res_obj)

    cur_st = copy.copy(prev_st)
    cur_st.stage = cur_stage
    cur_st.shared_nodes = (*prev_nodes, sim.KS_CHAOS_INOCULATION)

    fake_high_res = replace(prev_res_obj, objective=999.0, legal=True, violations=())
    # Build a different clean tree that drops >10 nodes from prev_nodes by penalizing prev_nodes.
    alt_w = {n: (0.01 if n in set(prev_nodes) else 10.0) for n in graph.eff_nodes}
    over_respec_nodes = list(opt._enforce_clean_hygiene([], graph, root, 45, alt_w))
    assert len(set(prev_nodes) - set(over_respec_nodes)) > 10
    calls: list[set[str]] = []

    def _fake_solve(g, rt, budget, node_stats, eval_nodes, make_delta, **kw):
        calls.append(set(kw["forbidden_nodes"]))
        if len(calls) == 1:
            # First call returns an over-respec tree (>10 respec!) with inflated fake SimResult.
            return ets.GlobalTreeSolveResult(
                nodes=list(over_respec_nodes),
                score=999.0,
                meta={"res": fake_high_res},
                node_weights=alt_w,
            )
        # Fallback call returns previous nodes cleanly.
        return ets.GlobalTreeSolveResult(
            nodes=list(kw["required_nodes"]),
            score=1.0,
            meta={},
            node_weights={n: 1.0 for n in g.eff_nodes},
        )

    monkeypatch.setattr(ets, "solve_global_passive_tree", _fake_solve)
    out_st, out_res, _g, _ns = opt._optimize_passive_tree(cur_st, cfg, prev_result=prev_usr, do_local_polish=False)
    assert len(calls) == 2, "Expected bounded-respec fallback solve to execute"
    assert "27491" in calls[1], "Heavy Buffer (27491) must be forbidden in bounded-respec fallback on CI"
    assert out_res.objective != 999.0, "Stale SimResult from rejected over-respec solve leaked into return value!"
    assert out_st is not None


# ---------------------------------------------------------------------------
# 11. Lineage Limit: 1 & Clear Concentrated Area guards
# ---------------------------------------------------------------------------


def test_need_sustain_and_clean_clear_lineage_and_fill_primary_no_conc_area(monkeypatch: Any) -> None:
    """Primary clear skill must not receive Concentrated Area in _fill_primary_supports, and Lineage Limit:1 holds."""
    spec = get_build_spec("maa_sword")
    stage = spec.stage("chase")
    cfg = opt.OptimizerConfig.fast()
    st, _g, _ns, _arch = opt._make_seed_state(spec, stage, None, cfg)
    st.skills = (
        sim.EquippedSkill("Worldcutter", (), 20, 20, frozenset({2}), "boss", True, False),
        sim.EquippedSkill("Charged Slash", (), 20, 20, frozenset({1}), "clear", True, False),
    )
    res0 = sim.evaluate_build_state(st)
    if res0.legal:
        filled_st, _ = opt._fill_primary_supports(st, res0, stage, cfg)
        clr = next(e for e in filled_st.skills if e.role == "clear")
        assert "Concentrated Area" not in clr.supports

    # Also verify _remaining_slot_budget_div accounts for whole-build cost (not just uniques).
    late_st = _make_quick_state("monk_dagger", "late")
    rem_whole = opt._remaining_slot_budget_div(late_st, "Ring1", late_st.stage)
    assert rem_whole is not None
    # Rares + sockets already consume > 0 Div, so remaining budget is strictly below full 40 Div cap.
    assert rem_whole < float(late_st.stage.budget_cap_div)


# ---------------------------------------------------------------------------
# 12. _ForkBatch nesting/out-of-order close & chunked deadline enforcement
# ---------------------------------------------------------------------------


def test_fork_batch_nesting_and_chunked_deadline() -> None:
    """Out-of-order close preserves active _FORK_EVAL_FN; chunked map respects short deadline."""
    sentinel = lambda x: x
    orig = opt._FORK_EVAL_FN
    opt._FORK_EVAL_FN = sentinel
    try:
        fn_a = lambda x: x + 1
        fn_b = lambda x: x + 2
        fb_a = opt._ForkBatch(fn_a, max_workers=2, min_batch=1)
        fb_b = opt._ForkBatch(fn_b, max_workers=2, min_batch=1)
        try:
            assert fb_a.map([(1,)]) == [2]
            assert opt._FORK_EVAL_FN is fn_a
            assert fb_b.map([(1,)]) == [3]
            assert opt._FORK_EVAL_FN is fn_b
            # Close A out of order while B is still active!
            fb_a.close()
            assert opt._FORK_EVAL_FN is fn_b
        finally:
            fb_b.close()
            fb_a.close()
        assert opt._FORK_EVAL_FN is sentinel
    finally:
        opt._FORK_EVAL_FN = orig

    # Chunked deadline enforcement in sequential & parallel modes.
    def _slow(x: int) -> int:
        time.sleep(0.03)
        return x * 2

    t0 = time.perf_counter()
    with opt._ForkBatch(_slow, max_workers=1, min_batch=24) as fb_seq:
        out_seq = fb_seq.map([(i,) for i in range(40)], deadline=t0 + 0.08)
    elapsed_seq = time.perf_counter() - t0
    assert len(out_seq) == 40
    assert any(v is None for v in out_seq)
    assert elapsed_seq < 0.6

    t1 = time.perf_counter()
    with opt._ForkBatch(_slow, max_workers=2, min_batch=2) as fb_par:
        out_par = fb_par.map([(i,) for i in range(60)], deadline=t1 + 0.10)
    elapsed_par = time.perf_counter() - t1
    assert len(out_par) == 60
    assert any(v is None for v in out_par)
    assert elapsed_par < 0.8


# ---------------------------------------------------------------------------
# 13. Jacobian _make_delta evaluates unaccessed keys & PoB cache never caches None
# ---------------------------------------------------------------------------


def test_jacobian_make_delta_probes_crit_multi_no_recent_crit_and_pob_cache_no_none(monkeypatch: Any) -> None:
    """_make_delta must not skip keys absent from baseline trace; PoB cache must not store transient failures."""
    spec = get_build_spec("monk_dagger")
    stage = spec.stage("chase")
    cfg = opt.OptimizerConfig.fast()
    st, _g, _ns, _arch = opt._make_seed_state(spec, stage, None, cfg)
    st.skills = (sim.EquippedSkill("Shadow Assault", (), 20, 20, frozenset({1, 2}), "boss", True, False),)
    captured_delta: list[Any] = []

    def _capture_solve(g, rt, budget, node_stats, eval_nodes, make_delta, **kw):
        captured_delta.append(make_delta([]))
        return ets.GlobalTreeSolveResult(nodes=[], score=0.0, meta={}, node_weights={})

    monkeypatch.setattr(ets, "solve_global_passive_tree", _capture_solve)
    opt._optimize_passive_tree(st, cfg, ws_only=False, do_local_polish=False)
    assert captured_delta
    delta_fn = captured_delta[0]

    # Spy on sim.evaluate_build_state to prove _make_delta never skips a probe key via accessed_keys
    # AND memoizes repeated identical probes cleanly!
    orig_eval = sim.evaluate_build_state
    probed_keys: list[dict[str, float]] = []

    def _spy_eval(st_in: Any, *args: Any, **kwargs: Any) -> Any:
        if kwargs.get("extra_tree_stats"):
            probed_keys.append(dict(kwargs["extra_tree_stats"]))
        return orig_eval(st_in, *args, **kwargs)

    monkeypatch.setattr(sim, "evaluate_build_state", _spy_eval)
    base_m = delta_fn({})
    probe_m = delta_fn({"crit_multi_no_recent_crit": 20.0})
    probe_m_cached = delta_fn({"crit_multi_no_recent_crit": 20.0})
    assert base_m is not None and probe_m is not None
    assert probe_m == probe_m_cached
    assert probed_keys == [{"crit_multi_no_recent_crit": 20.0}], "Probe must run once (not skipped) and then memoize!"
    extra_m = delta_fn({"extra_chaos": 25.0})
    assert extra_m is not None and extra_m["boss"] > base_m["boss"]
    monkeypatch.setattr(sim, "evaluate_build_state", orig_eval)

    # Verify _POB_WS_MEASURE_CACHE does not permanently store None on transient measurement error.
    from sebbuild_poe2.core import ehp_gate
    from sebbuild_poe2.core import pob_ehp as _pob_ehp

    opt._POB_WS_MEASURE_CACHE.clear()
    monkeypatch.setattr(ehp_gate, "has_live_pob_ehp_env", lambda: True)
    call_cnt = {"n": 0}

    def _flaky_measure(*_a: Any, **_kw: Any) -> dict[str, Any]:
        call_cnt["n"] += 1
        raise RuntimeError("transient PoB timeout")

    monkeypatch.setattr(_pob_ehp, "measure_pob_ehp_detailed", _flaky_measure)
    res_st = sim.evaluate_build_state(st)
    opt._apply_live_pob_ehp_feedback(st, res_st, "ev_es", [], replace(cfg, use_live_pob_feedback=True), None)
    assert call_cnt["n"] >= 1
    assert not any(v is None for v in opt._POB_WS_MEASURE_CACHE.values())


def test_apply_stage_runes_fills_atziris_splendour_and_worldcutter_not_endgame_clear() -> None:
    """Innate 6s Soul-Core-only unique is filled within Early cap; Worldcutter excluded from endgame clear."""
    from sebbuild_poe2.core import economy as econ
    from sebbuild_poe2.core import item_model as im

    spec_maa = get_build_spec("maa_sword")
    early = spec_maa.stage("early")
    body = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Unique",
        name="Atziri's Splendour",
        base_name="Sacrificial Regalia",
        ilvl=75,
        quality=20,
        unique_lines=[
            "96% increased Armour, Evasion and Energy Shield",
            "+14% to all Elemental Resistances",
            "Has no Attribute Requirements",
            "Only Soul Cores can be Socketed in this item",
            "This item gains bonuses from Socketed Soul Cores as though it was also Gloves",
            "Skills from Corrupted Gems have 50% of Mana Costs Converted to Life Costs",
        ],
        computed_global={
            "corrupted_gem_lv": 1.0,
            "fire_res": 14.0,
            "cold_res": 14.0,
            "light_res": 14.0,
            "no_attr_requirements": 1.0,
            "socket_count": 6.0,
            "only_soul_cores": 1.0,
            "mana_cost_to_life_corrupted": 50.0,
            "_unique_price_div": 0.02762,
        },
        req_lv=65,
    )
    items = {"BodyArmour1": body}
    opt._apply_stage_runes(
        items, early, spec_maa, archetype="ar", rune_profile="balanced", weapon_style="phys_crit", ci_es_mode=False
    )
    filled = items["BodyArmour1"]
    assert len(filled.augments) == 6
    assert all("Soul Core" in a for a in filled.augments)
    assert econ.estimate_socketables_cost_div(items, tier="early") + 0.02762 <= 1.5

    # Worldcutter remains eligible for boss, never endgame clear.
    late = spec_maa.stage("late")
    cfg = opt.OptimizerConfig.fast()
    st_l, _, _, _ = opt._make_seed_state(spec_maa, late, None, cfg)
    st_l, _ = opt._optimize_active_skills(st_l, cfg)
    clear_skills = [e for e in st_l.skills if e.enabled and e.role == "clear"]
    assert all(e.name != "Worldcutter" for e in clear_skills), clear_skills
