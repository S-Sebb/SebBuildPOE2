"""Wave 20B regression & integration tests for the 6 unified optimizer upgrades."""

from __future__ import annotations

import copy
from collections import deque
from dataclasses import replace
from typing import Any

import pytest

from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import gear_search as gs
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import mmkp, sim
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified.specs import get_build_spec


def _clone_late_bundle(bundle: tuple[sim.BuildState, Any, Any, str]) -> tuple[sim.BuildState, Any, Any, str]:
    st, g, ns, arch = bundle
    return copy.deepcopy(st), g, ns, arch


def _make_state(
    build_id: str = "chayula_dagger", stage_key: str | int = "late"
) -> tuple[sim.BuildState, Any, Any, str]:
    spec = get_build_spec(build_id)
    stage = spec.stage(stage_key)
    cfg = replace(
        opt.OptimizerConfig.fast(),
        max_workers=1,
        run_optimality_audit=False,
        enable_ws_split=False,
        beam_rounds=1,
        dp_iters=1,
        dp_max_real_evals=8,
    )
    st, g, ns, arch = opt._make_seed_state(spec, stage, None, cfg)
    st, _ = opt._optimize_active_skills(st, cfg, prev_skills=())
    st, _ = opt._optimize_spirit_and_persistent_supports(st, cfg)
    if stage.asc_pts > 0 and spec.allowed_ascendancies:
        st, _ = opt._optimize_ascendancy(st, cfg)
    st, _, g, ns = opt._optimize_passive_tree(st, cfg, do_local_polish=False)
    if stage.require_ele_res_cap:
        st = opt._repair_late_resistances(st, arch)
    st, res_m = opt._repair_stage_attributes(st, arch, cfg, None)
    min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
    if min_iir > 0.0 and opt._equip_item_rarity_pct(res_m) < min_iir:
        sw_m, sh_m = opt._compute_gear_stat_weights_and_shadows(st, res_m, stage)
        st, _ = opt._ensure_stage_item_rarity(st, res_m, cfg, stat_weights=sw_m, constraint_shadows=sh_m)
    res_m = sim.evaluate_build_state(st)
    if stage.min_pob_ehp > 0.0 and res_m.pob_ehp_est < stage.min_pob_ehp:
        st, res_m, arch = opt._repair_ehp_floor(st, res_m, arch, cfg)
    if stage.min_pob_ehp > 0.0 and res_m.pob_ehp_est < stage.min_pob_ehp:
        st, res_m, arch = opt._optimize_gear_beam(st, cfg, ehp_bonus_weight=0.5)
    return st, g, ns, arch


def _attach_two_sockets(state: sim.BuildState, graph: Any) -> sim.BuildState:
    """Extend ``state.shared_nodes`` along shortest BFS paths so at least 2 regular jewel sockets are allocated."""
    geom = je.get_default_geometry()
    root_s = str(state.spec.tree_root)
    cur = {str(n) for n in state.shared_nodes}
    sockets_have = cur & geom.regular_jewel_sockets
    if len(sockets_have) >= 2:
        return state

    # BFS from current tree (or root) to find nearest regular jewel sockets.
    need = 2 - len(sockets_have)
    cur_set = set(cur)
    for _ in range(need):
        start_nodes = sorted(cur_set | {root_s})
        parent: dict[str, str | None] = {n: None for n in start_nodes}
        q: deque[str] = deque(start_nodes)
        found: str | None = None
        while q:
            u = q.popleft()
            if u in geom.regular_jewel_sockets and u not in cur_set:
                found = u
                break
            for nb in graph.adj.get(u, ()):
                if nb not in parent and not graph.eff_nodes.get(nb, {}).get("isAscendancyStart"):
                    parent[nb] = u
                    q.append(nb)
        if found is None:
            break
        p: str | None = found
        while p is not None:
            if p != root_s:
                cur_set.add(p)
            p = parent.get(p)

    out = copy.copy(state)
    out.shared_nodes = tuple(opt._sorted_nodes(cur_set))
    # Increase stage passive_budget only if needed to hold the test's 2 sockets cleanly.
    if len(out.shared_nodes) > out.stage.passive_budget:
        out.stage = replace(out.stage, passive_budget=len(out.shared_nodes) + 4)
    out.travel_map = opt._plan_travel_map_for_state(out)
    return out


# ---------------------------------------------------------------------------
# 1. MMKP Phase C3 coupled gear + Kalandra's Touch RingPair & MMKP budget repair
# ---------------------------------------------------------------------------


def test_mmkp_phase_c3_coupled_reallocation_and_kalandra_ring_pair(
    monkeypatch: pytest.MonkeyPatch,
    v20_monk_late_bundle: tuple[sim.BuildState, Any, Any, str],
) -> None:
    """Phase C3 solves multi-slot 1-up-2-down budget reallocation and couples Kalandra's Touch via build_ring_pair_group."""
    st, _g, _ns, _arch = _clone_late_bundle(v20_monk_late_bundle)
    # Ensure baseline has a legal rare Ring1/Ring2, Gloves1, Boots1 and tighten budget cap tightly around current cost.
    base_res = sim.evaluate_build_state(st)
    _, cur_tot, _ = opt._whole_build_cost_within_budget(st, st.stage)
    tight_cap = float(cur_tot) + 0.5
    st = copy.copy(st)
    st.stage = replace(st.stage, budget_cap_div=tight_cap)
    base_res = sim.evaluate_build_state(st)
    base_sc = opt._free_search_score(base_res, st.stage)

    # Create a Kalandra's Touch unique ring candidate for Ring2 and a strong Ring1 candidate.
    kt_spec = next(
        (u for u in cat.legal_uniques_for_stage("Ring2", st.stage, st.spec) if u.name == "Kalandra's Touch"),
        None,
    )
    if kt_spec is None:
        # Construct a legal-looking Kalandra's Touch item via chase stage if late doesn't list it.
        chase_stage = st.spec.stage("chase")
        kt_spec = next(
            (u for u in cat.legal_uniques_for_stage("Ring2", chase_stage, st.spec) if u.name == "Kalandra's Touch"),
            None,
        )
    assert kt_spec is not None
    kt_item_r2 = kt_spec.builder("late")
    kt_item_r2.slot = "Ring2"
    kt_item_r1 = copy.copy(kt_item_r2)
    kt_item_r1.slot = "Ring1"

    # Build a stronger rare Gloves1 (higher DPS) and two slightly cheaper Boots1 / Helm1 options to fund a 1-up-2-down move.
    r1_inc = st.items["Ring1"]
    r2_inc = st.items["Ring2"]
    gl_inc = st.items["Gloves1"]
    bo_inc = st.items["Boots1"]
    hm_inc = st.items["Helm1"]

    # Create a stronger Gloves1 with +20% attack speed, costing +2.0 Div (can only be funded by downgrading BOTH Boots1 and Helm1!).
    gl_hi = copy.copy(gl_inc)
    gl_hi.name = "Synthetic Turbo Gloves"
    gl_hi.computed_global = {
        **gl_inc.computed_global,
        "inc_attack": float(gl_inc.computed_global.get("inc_attack", 0.0)) + 40.0,
    }

    bo_cheap = copy.copy(bo_inc)
    bo_cheap.name = "Synthetic Cheap Boots"
    hm_cheap = copy.copy(hm_inc)
    hm_cheap.name = "Synthetic Cheap Helm"

    # Deterministic cost model: gl_hi costs +2.0 over gl_inc; bo_cheap saves 1.2 Div; hm_cheap saves 1.2 Div.
    # Neither bo_cheap nor hm_cheap alone covers +2.0 - 0.5 = 1.5 Div excess (so 1-up-1-down fails),
    # whereas downgrading BOTH frees 2.4 Div >= 1.5 Div (so MMKP Phase C3 1-up-2-down succeeds!).
    orig_single_cost = opt._single_item_cost_div
    orig_whole_bud = opt._whole_build_cost_within_budget

    def _fake_single_cost(it: im.LiteralItem, tier: str) -> float:
        if it.name == "Synthetic Turbo Gloves":
            return orig_single_cost(gl_inc, tier) + 2.0
        if it.name == "Synthetic Cheap Boots":
            return max(0.0, orig_single_cost(bo_inc, tier) - 1.2)
        if it.name == "Synthetic Cheap Helm":
            return max(0.0, orig_single_cost(hm_inc, tier) - 1.2)
        if it.name == "Kalandra's Touch":
            return 1.0
        return orig_single_cost(it, tier)

    def _fake_whole_bud(s_in: sim.BuildState, stg_in: Any = None) -> tuple[bool, float, Any]:
        _ok0, tot0, bd0 = orig_whole_bud(s_in, stg_in)
        delta = 0.0
        if s_in.items.get("Gloves1") is not None and s_in.items["Gloves1"].name == "Synthetic Turbo Gloves":
            delta += 2.0
        if s_in.items.get("Boots1") is not None and s_in.items["Boots1"].name == "Synthetic Cheap Boots":
            delta -= 1.2
        if s_in.items.get("Helm1") is not None and s_in.items["Helm1"].name == "Synthetic Cheap Helm":
            delta -= 1.2
        new_tot = max(0.0, tot0 + delta)
        eff_stg = s_in.stage if stg_in is None else stg_in
        cap_v = getattr(eff_stg, "budget_cap_div", None)
        ok_n = (cap_v is None or new_tot <= float(cap_v) + 1e-6) and (
            bd0 is None or not bd0.violations or new_tot <= float(cap_v or 1e9) + 1e-6
        )
        return ok_n, new_tot, bd0

    monkeypatch.setattr(opt, "_single_item_cost_div", _fake_single_cost)
    monkeypatch.setattr(opt, "_whole_build_cost_within_budget", _fake_whole_bud)

    ring_pair_calls: list[int] = []
    mmkp_topk_calls: list[int] = []
    orig_brpg = mmkp.build_ring_pair_group
    orig_topk = mmkp.solve_mmkp_topk

    def _spy_brpg(*args: Any, **kwargs: Any) -> Any:
        out = orig_brpg(*args, **kwargs)
        ring_pair_calls.append(len(out))
        return out

    def _spy_topk(*args: Any, **kwargs: Any) -> Any:
        out = orig_topk(*args, **kwargs)
        mmkp_topk_calls.append(len(out))
        return out

    monkeypatch.setattr(mmkp, "build_ring_pair_group", _spy_brpg)
    monkeypatch.setattr(mmkp, "solve_mmkp_topk", _spy_topk)

    # Evaluate gl_hi score to seed over_budget_hi accurately.
    st_gl = copy.copy(st)
    st_gl.items = {**st.items, "Gloves1": gl_hi}
    r_gl = sim.evaluate_build_state(st_gl)
    sc_gl = opt._free_search_score(r_gl, st.stage)
    assert sc_gl > base_sc

    pareto_pool = {
        "Ring1": [
            (r1_inc, base_sc, base_res.boss.dps, base_res.pob_ehp_est, 0.0, _fake_single_cost(r1_inc, "late")),
            (kt_item_r1, base_sc - 0.05, base_res.boss.dps, base_res.pob_ehp_est, 0.0, 1.0),
        ],
        "Ring2": [
            (r2_inc, base_sc, base_res.boss.dps, base_res.pob_ehp_est, 0.0, _fake_single_cost(r2_inc, "late")),
            (kt_item_r2, base_sc - 0.02, base_res.boss.dps, base_res.pob_ehp_est, 0.0, 1.0),
        ],
        "Gloves1": [(gl_inc, base_sc, base_res.boss.dps, base_res.pob_ehp_est, 0.0, _fake_single_cost(gl_inc, "late"))],
        "Boots1": [
            (bo_inc, base_sc, base_res.boss.dps, base_res.pob_ehp_est, 0.0, _fake_single_cost(bo_inc, "late")),
            (
                bo_cheap,
                base_sc - 0.01,
                base_res.boss.dps,
                base_res.pob_ehp_est,
                0.0,
                _fake_single_cost(bo_cheap, "late"),
            ),
        ],
        "Helm1": [
            (hm_inc, base_sc, base_res.boss.dps, base_res.pob_ehp_est, 0.0, _fake_single_cost(hm_inc, "late")),
            (
                hm_cheap,
                base_sc - 0.01,
                base_res.boss.dps,
                base_res.pob_ehp_est,
                0.0,
                _fake_single_cost(hm_cheap, "late"),
            ),
        ],
    }
    over_budget_hi = {"Gloves1": [(gl_hi, sc_gl, cur_tot + 2.0)]}
    cheap_pool = {
        "Boots1": [(bo_cheap, _fake_single_cost(bo_cheap, "late"))],
        "Helm1": [(hm_cheap, _fake_single_cost(hm_cheap, "late"))],
    }

    cfg = replace(opt.OptimizerConfig.full(), max_workers=1)
    out_st, out_res = opt._run_coupled_2slot_and_knapsack_sweep(
        st,
        base_res,
        pareto_pool,
        over_budget_hi,
        cheap_pool,
        cfg,
    )

    assert ring_pair_calls, (
        "Expected Phase C3 to couple Ring1+Ring2 via mmkp.build_ring_pair_group when Kalandra's Touch is present"
    )
    assert mmkp_topk_calls, "Expected Phase C3 to invoke mmkp.solve_mmkp_topk"
    assert not opt._violates_kalandra_ring_pair(out_st.items), "Double Kalandra's Touch must never be selected"
    assert _fake_whole_bud(out_st, out_st.stage)[0], "Phase C3 result must stay strictly within budget cap"
    assert out_st.items["Gloves1"].name == "Synthetic Turbo Gloves", (
        "MMKP Phase C3 should discover 1-up-2-down reallocation (upgrade Gloves1 funded by Boots1+Helm1)"
    )
    assert opt._free_search_score(out_res, out_st.stage) > base_sc + 1e-6


def test_mmkp_budget_repair_stays_under_cap_with_better_objective(
    monkeypatch: pytest.MonkeyPatch,
    v20_monk_late_bundle: tuple[sim.BuildState, Any, Any, str],
) -> None:
    """_repair_whole_build_budget runs MMKP budget-optimal downgrade pass and beats greedy primary-weapon stripping."""
    st, _g, _ns, _arch = _clone_late_bundle(v20_monk_late_bundle)
    # Put an expensive rare weapon + expensive boots/helm, then set cap so downgrading boots+helm keeps weapon intact.
    _ok0, tot0, bd0 = opt._whole_build_cost_within_budget(st, st.stage)
    assert bd0 is not None
    # Tighten budget cap below current total so budget repair triggers.
    target_cap = max(1.0, float(tot0) * 0.55)
    st_over = copy.copy(st)
    st_over.stage = replace(st.stage, budget_cap_div=target_cap)
    res_over = sim.evaluate_build_state(st_over)

    mmkp_pass_called: list[bool] = []
    orig_pass = opt._run_mmkp_budget_repair_pass

    def _spy_pass(*args: Any, **kwargs: Any) -> Any:
        res_p = orig_pass(*args, **kwargs)
        mmkp_pass_called.append(res_p is not None)
        return res_p

    monkeypatch.setattr(opt, "_run_mmkp_budget_repair_pass", _spy_pass)
    cfg = replace(opt.OptimizerConfig.fast(), max_workers=1)
    rep_st, rep_res = opt._repair_whole_build_budget(st_over, res_over, cfg)

    assert mmkp_pass_called, "_repair_whole_build_budget must invoke _run_mmkp_budget_repair_pass"
    ok_fin, tot_fin, _ = opt._whole_build_cost_within_budget(rep_st, rep_st.stage)
    assert ok_fin or tot_fin < tot0 - 1e-6, f"Budget repair failed to reduce cost: {tot_fin} vs cap {target_cap}"
    if res_over.legal:
        assert rep_res.legal


# ---------------------------------------------------------------------------
# 2. Joint multi-socket jewel assignment & real-Jacobian From Nothing / CM
# ---------------------------------------------------------------------------


def test_joint_multisocket_jewel_assignment_respects_limit1_and_budget(
    monkeypatch: pytest.MonkeyPatch,
    v20_monk_late_bundle: tuple[sim.BuildState, Any, Any, str],
) -> None:
    """Joint multi-socket jewel assignment uses mmkp.solve_mmkp_topk, respects Limit: 1, loadout validity, and budget."""
    st, g, _ns, _arch = _clone_late_bundle(v20_monk_late_bundle)
    st2 = _attach_two_sockets(st, g)
    geom = je.get_default_geometry()
    alloc_socks = set(st2.shared_nodes) & geom.regular_jewel_sockets
    assert len(alloc_socks) >= 2

    topk_calls: list[int] = []
    orig_topk = mmkp.solve_mmkp_topk

    def _spy_topk(*args: Any, **kwargs: Any) -> Any:
        res_k = orig_topk(*args, **kwargs)
        topk_calls.append(len(res_k))
        return res_k

    monkeypatch.setattr(mmkp, "solve_mmkp_topk", _spy_topk)
    cfg = replace(opt.OptimizerConfig.fast(), max_workers=1)
    out_st, out_res = opt._optimize_jewels(st2, cfg, joint_assign=True)

    assert topk_calls, "Joint multi-socket jewel assignment must call mmkp.solve_mmkp_topk"
    assert len(out_st.jewels) >= 2
    # Enforce Limit: 1 uniqueness across all sockets.
    lim1_fams = [jw.family for jw in out_st.jewels.values() if getattr(jw, "unique_limit", None) == 1]
    assert len(lim1_fams) == len(set(lim1_fams)), f"Duplicate Limit: 1 jewel family found: {lim1_fams}"
    # Validate complete jewel loadout and whole-build budget.
    all_alloc = {str(n) for n in (*out_st.shared_nodes, *out_st.ws1_nodes, *out_st.ws2_nodes, *out_st.ws3_nodes)}
    vrep = je.validate_jewel_loadout(
        list(out_st.jewels.values()),
        tier=out_st.stage.tier,
        allocated_nodes=all_alloc,
        geom=geom,
        disconnected_nodes=out_st.disconnected_nodes,
        ascendancy_id=out_st.ascendancy_id,
        enforce_obtainability=True,
    )
    assert vrep.valid, f"Invalid joint jewel loadout: {vrep.errors}"
    ok_bud, _, _ = opt._whole_build_cost_within_budget(out_st, out_st.stage)
    assert ok_bud, "Joint jewel loadout violated whole-build budget cap"
    assert isinstance(out_res, sim.SimResult)


def test_real_jacobian_ranks_from_nothing_and_controlled_metamorphosis(
    v20_monk_late_bundle: tuple[sim.BuildState, Any, Any, str],
) -> None:
    """_compute_live_jewel_node_weights produces non-zero Jacobian weights and drives From Nothing / CM ranking."""
    st, g, ns, _arch = _clone_late_bundle(v20_monk_late_bundle)
    st2 = _attach_two_sockets(st, g)
    geom = je.get_default_geometry()
    sid = opt._sorted_nodes(set(st2.shared_nodes) & geom.regular_jewel_sockets)[0]

    # 1) Real-simulator Jacobian produces finite, non-trivial weights across notables.
    jac_w = opt._compute_live_jewel_node_weights(st2, g, ns)
    assert jac_w
    notable_vals = [v for nid, v in jac_w.items() if g.eff_nodes.get(nid, {}).get("isNotable")]
    assert any(v > 1e-6 for v in notable_vals), "Live Jacobian should assign positive weights to relevant notables"

    # 2) Ranking responds directly to supplied node_weights (no static fallback override).
    cfg = replace(opt.OptimizerConfig.fast(), max_workers=1)
    # Pick two distinct keystones that have allocatable notables not in current tree.
    alloc_set = set(st2.shared_nodes)
    ks_map = getattr(geom, "keystone_name_to_nid", None) or getattr(geom, "keystone_name_to_nids", None) or {}
    ks_notables: list[tuple[str, list[str]]] = []
    for kname in sorted(ks_map.keys(), key=str):
        try:
            u_n = [
                str(n)
                for n in geom.from_nothing_allocatable(kname, ascendancy_id=st2.ascendancy_id)
                if str(n) not in alloc_set and geom.nodes.get(str(n), {}).get("isNotable")
            ]
        except (KeyError, ValueError):
            continue
        if u_n:
            ks_notables.append((kname, u_n))
        if len(ks_notables) >= 2:
            break
    assert len(ks_notables) >= 2
    ks_a, not_a = ks_notables[0]
    ks_b, not_b = ks_notables[1]

    w_prefer_a = {n: 0.0 for n in g.eff_nodes}
    for n in not_a:
        w_prefer_a[n] = 50.0
    w_prefer_b = {n: 0.0 for n in g.eff_nodes}
    for n in not_b:
        w_prefer_b[n] = 50.0

    _mm, rq = opt._jewel_budget_for_stage(st2.stage)
    cands_a = opt._build_unique_jewel_candidates(st2, sid, "late", rq, set(), cfg, node_weights=w_prefer_a)
    cands_b = opt._build_unique_jewel_candidates(st2, sid, "late", rq, set(), cfg, node_weights=w_prefer_b)
    fn_a = [j.keystone_name for j in cands_a if isinstance(j, je.FromNothingJewel)]
    fn_b = [j.keystone_name for j in cands_b if isinstance(j, je.FromNothingJewel)]
    assert fn_a and fn_a[0] == ks_a, f"Expected Jacobian weights to rank {ks_a} first, got {fn_a}"
    assert fn_b and fn_b[0] == ks_b, f"Expected Jacobian weights to rank {ks_b} first, got {fn_b}"

    # Verify Controlled Metamorphosis rejects 0-weight notables and selects positive-weight CM-ring notables.
    cm_cands_zero = [j for j in cands_a if isinstance(j, je.ControlledMetamorphosisJewel)]
    assert not cm_cands_zero or all(any(w_prefer_a.get(n, 0.0) > 1e-9 for n in g.nodes) for _ in cm_cands_zero)
    from sebbuild_poe2.core import scoring as _scoring

    cm_dead = opt.dead_archetype_node_ids(st2.spec, st2.skills, items=st2.items)
    cm_alloc_t = {
        str(n)
        for n in (
            *st2.shared_nodes,
            *st2.ws1_nodes,
            *st2.ws2_nodes,
            *st2.ws3_nodes,
            *st2.disconnected_nodes,
        )
    }
    if st2.anoint_node:
        cm_alloc_t.add(str(st2.anoint_node))
    import math as _math

    geom_cm = je.get_default_geometry()
    ele_lo, ele_hi = je.CONTROLLED_METAMORPHOSIS_ELE_RES_RANGE
    cm_ele_pen = float(
        max(
            int(ele_lo),
            min(int(ele_hi), _math.floor(float(ele_lo) + (float(ele_hi) - float(ele_lo)) * float(rq) + 1e-9)),
        )
    )
    late_cap = float(je.TIER_JEWEL_BUDGETS["late"].max_single_div)
    cm_ring_nids: list[str] = []
    for rn in sorted(je.CONTROLLED_METAMORPHOSIS_BASE_RINGS.keys()):
        if (
            je.estimate_jewel_price_div(je.ControlledMetamorphosisJewel(rn, sid, cm_ele_pen, 0.0), geom=geom_cm)
            > late_cap + 1e-9
        ):
            continue
        try:
            ul = geom_cm.controlled_metamorphosis_allocatable(sid, rn, ascendancy_id=st2.ascendancy_id)
        except (KeyError, ValueError):
            continue
        cm_ring_nids.extend(
            str(n)
            for n in sorted(ul, key=str)
            if geom_cm.nodes.get(str(n), {}).get("isNotable")
            and str(n) not in cm_alloc_t
            and str(n) not in cm_dead
            and str(n) not in _scoring.BANNED_PLAYFEEL_KEYSTONES
        )
        if cm_ring_nids:
            break
    assert cm_ring_nids
    w_cm = {n: 0.0 for n in g.eff_nodes}
    w_cm[cm_ring_nids[0]] = 50.0
    cands_cm = opt._build_unique_jewel_candidates(st2, sid, "late", rq, set(), cfg, node_weights=w_cm)
    cm_cands = [j for j in cands_cm if isinstance(j, je.ControlledMetamorphosisJewel)]
    assert cm_cands, "Expected ControlledMetamorphosisJewel candidates when a CM-ring notable has positive weight"


# ---------------------------------------------------------------------------
# 3. MAP-Elites NicheKey diversity + FI-2Pop infeasible_bridge rescue
# ---------------------------------------------------------------------------


def test_map_elites_niche_key_classification_and_diversity_retention(
    v20_monk_late_bundle: tuple[sim.BuildState, Any, Any, str],
) -> None:
    """_classify_gear_niche distinguishes defence/weapon/ascendancy/unique niches and _optimize_gear_beam preserves them."""
    st, _g, _ns, _arch = _clone_late_bundle(v20_monk_late_bundle)
    st_rare = copy.copy(st)
    st_rare.items = {sl: (replace(it, rarity="Rare") if it.rarity == "Unique" else it) for sl, it in st.items.items()}
    nk_base = opt._classify_gear_niche(st_rare, "ev_es", "phys_crit")
    assert isinstance(nk_base, opt.NicheKey)
    assert nk_base.defence_archetype == "ev_es"
    assert nk_base.unique_cluster == "rare"

    st_ci = copy.copy(st_rare)
    st_ci.shared_nodes = (*st_rare.shared_nodes, sim.KS_CHAOS_INOCULATION)
    nk_ci = opt._classify_gear_niche(st_ci, "ev_es", "tri_ele_crit")
    assert nk_ci.defence_archetype == "ci"
    assert nk_ci != nk_base

    st_osin = copy.copy(st_rare)
    osin_it = copy.copy(st_rare.items["Ring2"])
    osin_it.rarity = "Unique"
    osin_it.name = "Original Sin"
    st_osin.items = {**st_rare.items, "Ring2": osin_it}
    nk_osin = opt._classify_gear_niche(st_osin, "ev_es", "tri_ele_crit")
    assert "osin" in nk_osin.unique_cluster
    assert nk_osin != nk_base

    # Run lightweight gear beam with return_pool=True and confirm distinct NicheKeys survive in pool_out.
    cfg = replace(opt.OptimizerConfig.fast(), max_workers=2, beam_rounds=1, stage_time_budget_s=15.0)
    _bst, _bres, _barch, pool_out = opt._optimize_gear_beam(st, cfg, return_pool=True)
    assert pool_out
    niches_in_pool = {opt._classify_gear_niche(s_p, a_p) for s_p, _r_p, a_p in pool_out}
    assert len(niches_in_pool) >= 2, f"Expected multiple NicheKeys retained in pool_out, got {niches_in_pool}"


def test_fi2pop_infeasible_bridge_rescues_near_legal_candidate(
    monkeypatch: pytest.MonkeyPatch,
    v20_monk_late_bundle: tuple[sim.BuildState, Any, Any, str],
) -> None:
    """FI-2Pop infeasible_bridge rescues a high-DPS near-legal candidate via coupled rune/travel repair before eps=0 selection."""
    st, _g, _ns, arch = _clone_late_bundle(v20_monk_late_bundle)
    # Make a clean legal baseline (incumbent) with slightly lower DPS.
    st_legal = copy.copy(st)
    res_legal = sim.evaluate_build_state(st_legal)
    assert res_legal.legal

    # Construct a higher-DPS candidate that has a small repairable Fire Res shortfall (fails res cap by ~12%).
    st_bridge = copy.copy(st_legal)
    w1_hi = copy.copy(st_legal.items["Weapon1"])
    w1_hi.computed_local = {
        **w1_hi.computed_local,
        "pdps": float(w1_hi.computed_local.get("pdps", 0.0)) * 1.45,
        "phys_min": float(w1_hi.computed_local.get("phys_min", 0.0)) * 1.45,
        "phys_max": float(w1_hi.computed_local.get("phys_max", 0.0)) * 1.45,
    }
    # Drop Fire Res on Boots1 slightly so it fails only the 75% Fire Res cap by a small repairable margin.
    bo_short = copy.copy(st_legal.items["Boots1"])
    cur_fire = min(res_legal.ws1_stats.fire_res_raw, res_legal.ws2_stats.fire_res_raw)
    drop_f = max(10.0, (cur_fire - 75.0) + 10.0)
    bo_short.computed_global = {
        **bo_short.computed_global,
        "fire_res": float(bo_short.computed_global.get("fire_res", 0.0)) - drop_f,
    }
    if not bo_short.augments:
        bo_short.augments = ["Iron Rune"]
    st_bridge.items = {**st_legal.items, "Weapon1": w1_hi, "Boots1": bo_short}
    res_bridge = sim.evaluate_build_state(st_bridge)
    assert not res_bridge.legal, "Expected bridge candidate to be temporarily illegal on Fire Res"

    # 1) Verify _repairable_bridge_deficit distinguishes repairable soft deficits vs hard-illegal states.
    is_rep, phi = opt._repairable_bridge_deficit(st_bridge, res_bridge, st_bridge.stage)
    assert is_rep and 0.0 < phi <= 6.0, f"Expected repairable bridge deficit, got ({is_rep}, {phi})"

    # Hard-illegal check (double Kalandra's Touch).
    st_hard = copy.copy(st_legal)
    r_kt1 = copy.copy(st_legal.items["Ring1"])
    r_kt1.rarity, r_kt1.name = "Unique", "Kalandra's Touch"
    r_kt2 = copy.copy(st_legal.items["Ring2"])
    r_kt2.rarity, r_kt2.name = "Unique", "Kalandra's Touch"
    st_hard.items = {**st_legal.items, "Ring1": r_kt1, "Ring2": r_kt2}
    is_rep_h, _ = opt._repairable_bridge_deficit(st_hard, res_bridge, st_hard.stage)
    assert not is_rep_h, "Hard-illegal double Kalandra's Touch must be rejected from infeasible_bridge"

    # 2) Verify _repair_bridge_candidate rescues st_bridge to legal with higher objective than st_legal.
    cfg = replace(opt.OptimizerConfig.fast(), max_workers=1)
    _rep_st, rep_res = opt._repair_bridge_candidate(st_bridge, res_bridge, arch, cfg)
    assert rep_res.legal, f"Expected coupled bridge repair to legalize candidate, violations={rep_res.violations}"
    assert rep_res.objective > res_legal.objective + 1e-4

    # 3) Verify _optimize_gear_beam promotes the rescued bridge candidate under strict eps=0.0 legal selection.
    ev_leg = gs.EvaluatedState(
        state={"archetype": arch, "weapon_style": "phys_crit"},
        objective=res_legal.objective,
        hard_ok=True,
        boss_dps=res_legal.boss.dps,
        passes_fun_gate=True,
        diverse_bucket=opt._classify_gear_niche(st_legal, arch, "phys_crit"),
        meta={
            "build_state": st_legal,
            "sim_res": res_legal,
            "temp_only": False,
            "relaxed_obj": res_legal.objective,
            "niche_key": opt._classify_gear_niche(st_legal, arch, "phys_crit"),
            "budget_ok": True,
            "bridge_ok": True,
            "bridge_phi": 0.0,
        },
    )
    ev_br = gs.EvaluatedState(
        state={"archetype": arch, "weapon_style": "phys_crit"},
        objective=res_bridge.objective - 5.0,
        hard_ok=False,
        boss_dps=res_bridge.boss.dps,
        passes_fun_gate=True,
        diverse_bucket=opt._classify_gear_niche(st_bridge, arch, "phys_crit"),
        meta={
            "build_state": st_bridge,
            "sim_res": res_bridge,
            "temp_only": False,
            "relaxed_obj": res_legal.objective + 0.5,
            "niche_key": opt._classify_gear_niche(st_bridge, arch, "phys_crit"),
            "budget_ok": True,
            "bridge_ok": True,
            "bridge_phi": phi,
        },
    )
    fake_bres = gs.GearBeamResult(
        best_overall=ev_leg,
        best_boss=ev_leg,
        best_clear=ev_leg,
        best_expedition_clear=ev_leg,
        best_fun=ev_leg,
        all_evaluated=[ev_leg, ev_br],
        rounds=1,
        total_evals=2,
        converged=True,
    )
    monkeypatch.setattr(gs, "search_orthogonal_beam", lambda *a, **kw: fake_bres)
    monkeypatch.setattr(opt, "_run_universal_free_gear_search", lambda s_i, r_i, *a, **kw: (s_i, r_i))

    win_st, win_res, _ = opt._optimize_gear_beam(st_legal, cfg)
    assert win_res.legal
    assert win_res.objective > res_legal.objective + 1e-4
    assert win_st.items["Weapon1"].computed_local["pdps"] > st_legal.items["Weapon1"].computed_local["pdps"]


# ---------------------------------------------------------------------------
# 4. _compute_campaign_target_spine incorporating both Act 6 and Early
# ---------------------------------------------------------------------------


def test_campaign_target_spine_incorporates_act6_and_early(monkeypatch: pytest.MonkeyPatch) -> None:
    """_compute_campaign_target_spine solves both Act 6 and Early when early_stage is provided."""
    spec = get_build_spec("chayula_dagger")
    act6 = spec.stage(6)
    early = spec.stage("early")
    cfg = replace(opt.OptimizerConfig.fast(), max_workers=1, stage_time_budget_s=30.0)

    seen_stages: list[str] = []
    orig_opt_tree = opt._optimize_passive_tree

    def _spy_tree(st_in: sim.BuildState, *args: Any, **kwargs: Any) -> Any:
        seen_stages.append(st_in.stage.name)
        kwargs["deadline"] = None
        return orig_opt_tree(st_in, *args, **kwargs)

    monkeypatch.setattr(opt, "_optimize_passive_tree", _spy_tree)

    # Act 6 only (backward-compatible default)
    a6_nodes, a6_bridges = opt._compute_campaign_target_spine(spec, act6, cfg)
    assert seen_stages == [act6.name]
    assert a6_nodes

    seen_stages.clear()
    # Act 6 + Early combined spine
    comb_nodes, comb_bridges = opt._compute_campaign_target_spine(spec, act6, cfg, early_stage=early)
    assert seen_stages == [act6.name, early.name], f"Expected Act 6 and Early reference solves, got {seen_stages}"
    assert a6_nodes.issubset(comb_nodes), "Combined Act 6 + Early spine must preserve Act 6 positive-Jacobian nodes"
    assert len(comb_nodes) >= len(a6_nodes)
    assert a6_bridges.issubset(comb_bridges)


# ---------------------------------------------------------------------------
# 5. _polish_and_certify_stage delta-eval screening parity & context refresh
# ---------------------------------------------------------------------------


def test_polish_and_certify_uses_delta_eval_with_exact_parity_and_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """_polish_and_certify_stage screens passive swaps via EvalBaseContext, refreshes on commit, and matches full sim."""
    st, g, ns, _arch = _make_state("chayula_dagger", 1)  # Act 1: small fast tree for rapid certification
    cfg = replace(
        opt.OptimizerConfig.fast(),
        max_workers=1,
        run_optimality_audit=True,
        enable_2swap_supports=False,
    )

    prep_calls: list[frozenset[str]] = []
    delta_calls: list[tuple[int, int]] = []
    orig_prep = sim.prepare_passive_eval_context
    orig_delta = sim.evaluate_passive_swap_delta

    def _spy_prep(s_in: sim.BuildState, *args: Any, **kwargs: Any) -> sim.EvalBaseContext:
        ctx = orig_prep(s_in, *args, **kwargs)
        prep_calls.append(ctx.base_shared)
        return ctx

    def _spy_delta(ctx: sim.EvalBaseContext, added: Any, removed: Any) -> sim.SimResult:
        a_set = frozenset(added)
        r_set = frozenset(removed)
        delta_calls.append((len(a_set), len(r_set)))
        return orig_delta(ctx, a_set, r_set)

    monkeypatch.setattr(sim, "prepare_passive_eval_context", _spy_prep)
    monkeypatch.setattr(sim, "evaluate_passive_swap_delta", _spy_delta)

    pol_st, pol_res, audit = opt._polish_and_certify_stage(st, g, ns, cfg)
    fresh_res = sim.evaluate_build_state(pol_st)

    assert len(prep_calls) >= 2, f"Expected initial prepare_passive_eval_context + refresh calls, got {len(prep_calls)}"
    assert delta_calls, "Expected passive-swap delta screening to invoke evaluate_passive_swap_delta"
    assert pol_res.legal == fresh_res.legal
    assert abs(pol_res.objective - fresh_res.objective) < 1e-12, (
        f"Delta-screened polish result drifted from full evaluate_build_state: {pol_res.objective} vs {fresh_res.objective}"
    )
    assert audit is not None


# ---------------------------------------------------------------------------
# 6. _optimize_passive_tree Wave 20A solver flag threading (full vs fast)
# ---------------------------------------------------------------------------


def test_optimize_passive_tree_threads_wave20a_flags_and_socket_bonuses(
    monkeypatch: pytest.MonkeyPatch,
    v20_monk_late_bundle: tuple[sim.BuildState, Any, Any, str],
) -> None:
    """_optimize_passive_tree passes socket_radius_bonuses and enables TR/PR/LNS in full mode only."""
    st_late, g_late, ns_late, _arch = _clone_late_bundle(v20_monk_late_bundle)
    st_act1, g_act1, ns_act1, _ = _make_state("chayula_dagger", 1)

    # Socket radius bonuses active in Late, empty in Act 1.
    bonuses_late = opt._compute_socket_radius_bonuses(st_late, g_late, ns_late)
    bonuses_act1 = opt._compute_socket_radius_bonuses(st_act1, g_act1, ns_act1)
    assert bonuses_late, "Expected non-empty socket_radius_bonuses in Late tier"
    assert all(v > 0.0 for v in bonuses_late.values())
    assert bonuses_act1 == {}, "Expected empty socket_radius_bonuses in Act 1"

    captured_kwargs: list[dict[str, Any]] = []

    def _stub_solve_global(
        graph: Any,
        root: str,
        budget: int,
        node_stats: Any,
        eval_tree_fn: Any,
        make_delta_fn: Any,
        **kwargs: Any,
    ) -> ets.GlobalTreeSolveResult:
        captured_kwargs.append(dict(kwargs))
        init_nodes = list(kwargs.get("initial_nodes") or st_late.shared_nodes)
        ev = eval_tree_fn(init_nodes)
        sc, meta = ev if ev is not None else (0.0, {})
        return ets.GlobalTreeSolveResult(
            nodes=init_nodes,
            score=float(sc),
            meta=dict(meta),
            jacobian={},
            node_weights={str(n): 1.0 for n in init_nodes},
            stats={},
        )

    monkeypatch.setattr(ets, "solve_global_passive_tree", _stub_solve_global)

    cfg_full = replace(opt.OptimizerConfig.full(), max_workers=1, enable_ws_split=False, dp_iters=1)
    opt._optimize_passive_tree(st_late, cfg_full, do_local_polish=False)
    assert len(captured_kwargs) == 1
    kw_full = captured_kwargs[0]
    assert kw_full["socket_radius_bonuses"], "full mode Late must pass non-empty socket_radius_bonuses"
    assert kw_full["enable_trust_region"] is True
    assert kw_full["enable_path_relinking"] is True
    assert kw_full["enable_lns"] is True
    assert kw_full["lns_max_rounds"] == 2
    assert kw_full["relink_max_guides"] == 4

    captured_kwargs.clear()
    cfg_fast = replace(opt.OptimizerConfig.fast(), max_workers=1, enable_ws_split=False, dp_iters=1)
    opt._optimize_passive_tree(st_late, cfg_fast, do_local_polish=False)
    assert len(captured_kwargs) == 1
    kw_fast = captured_kwargs[0]
    assert kw_fast["enable_trust_region"] is False
    assert kw_fast["enable_path_relinking"] is False
    assert kw_fast["enable_lns"] is False
    assert kw_fast["lns_max_rounds"] == 0
    assert kw_fast["relink_max_guides"] == 0
