"""Focused regression tests for v12 unified optimizer, export, and audit fixes.

Covers all 20 root-cause fixes across:
  - `src/sebbuild_poe2/unified/optimizer.py`
  - `src/sebbuild_poe2/unified/export.py`
  - `src/sebbuild_poe2/unified/audit.py`
"""

from __future__ import annotations

import copy
import inspect
import multiprocessing
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree as ET

import pytest

from sebbuild_poe2.core import exact_polish as ep
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.unified import audit, sim, specs
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import optimizer as opt


def _make_monk_late_state() -> sim.BuildState:
    spec = specs.MONK_DAGGER_SPEC
    stage = spec.stage("Late")
    st, graph, _, _ = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    root = spec.tree_root
    nbs = list(graph.adj[root])
    st = copy.copy(st)
    st.shared_nodes = (nbs[0],)
    st.items = opt._assemble_stage_items(
        spec,
        stage,
        archetype="ev_es",
        weapon_base="Hexed Blade",
        dual_wield=True,
        weapon_style="tri_ele_crit",
        ci_es_mode=False,
    )
    st.skills = (
        sim.EquippedSkill(
            "Shadow Assault", ("Close Combat II", "Rapid Attacks II"), 16, 20, frozenset({1, 2}), "boss", True
        ),
        sim.EquippedSkill("Blade of Night", ("Elemental Armament II",), 16, 20, frozenset({1, 2}), "clear", True),
        sim.EquippedSkill("Herald of Ice", (), 16, 20, frozenset({1, 2}), "herald", True),
        sim.EquippedSkill("Wind Dancer", (), 16, 20, frozenset({1, 2}), "spirit", True),
    )
    return st


# ---------------------------------------------------------------------------
# 1. Nested pool crash (_open_fork_pool daemon guard & _eval_asc max_workers=1)
# ---------------------------------------------------------------------------


def test_open_fork_pool_returns_none_in_daemon_process(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(multiprocessing, "current_process", lambda: SimpleNamespace(daemon=True))
    pool = opt._open_fork_pool(lambda x: x, 4)
    assert pool is None


def test_optimize_ascendancy_eval_asc_uses_single_worker_for_nested_spirit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = inspect.getsource(opt._optimize_ascendancy)
    assert "replace(config, max_workers=1)" in src

    st = _make_monk_late_state()
    # Force an illegal spirit reservation so _eval_asc triggers _optimize_spirit_and_persistent_supports.
    st = copy.copy(st)
    st.stage = replace(st.stage, asc_pts=2)
    st.skills = (
        *st.skills,
        sim.EquippedSkill("Herald of Thunder", (), 16, 20, frozenset({1, 2}), "herald", True),
        sim.EquippedSkill("Herald of Ash", (), 16, 20, frozenset({1, 2}), "herald", True),
        sim.EquippedSkill("Ghost Dance", (), 16, 20, frozenset({1, 2}), "spirit", True),
        sim.EquippedSkill("Combat Frenzy", (), 16, 20, frozenset({1, 2}), "spirit", True),
    )
    # Run with max_workers=2 inside a real fork pool; previously this crashed with
    # `AssertionError: daemonic processes are not allowed to have children`.
    cfg = opt.OptimizerConfig(mode="fast", max_workers=2)
    best_st, best_res = opt._optimize_ascendancy(st, cfg)
    assert best_st is not None
    assert best_res is not None


# ---------------------------------------------------------------------------
# 2. _satisfiable_attr_budget & joint feasibility
# ---------------------------------------------------------------------------


def test_satisfiable_attr_budget_does_not_union_disjoint_ws_travel_nodes() -> None:
    st = _make_monk_late_state()
    raw = tg.load_raw_tree()["nodes"]
    gen_nodes = [str(nid) for nid, nd in raw.items() if nd.get("isGenericAttribute")][:6]
    assert len(gen_nodes) == 6

    # 1 shared travel node, 2 disjoint WS1 travel nodes, 2 disjoint WS2 travel nodes.
    st_split = copy.copy(st)
    st_split.shared_nodes = (gen_nodes[0],)
    st_split.ws1_nodes = (gen_nodes[1], gen_nodes[2])
    st_split.ws2_nodes = (gen_nodes[3], gen_nodes[4])
    st_split.ws3_nodes = ()

    fs, fd, fi, tpts = opt._satisfiable_attr_budget_detail(st_split)
    # Each WS has 1 + 2 = 3 travel nodes (15 pts), NOT the union of 5 travel nodes (25 pts)!
    assert tpts == 15
    assert opt._satisfiable_attr_budget(st_split) == (fs + 15, fd + 15, fi + 15)

    # If WS2 has 0 WS-specific travel nodes, min across WS1/WS2 is only the 1 shared node (5 pts).
    st_asym = copy.copy(st_split)
    st_asym.ws2_nodes = ()
    _, _, _, tpts_asym = opt._satisfiable_attr_budget_detail(st_asym)
    assert tpts_asym == 5

    # Joint feasibility: individually 15 pts covers +10 DEX and +10 INT, but jointly 10 + 10 = 20 > 15!
    assert opt._attrs_jointly_satisfiable(fs, fd + 10, fi, fs, fd, fi, 15) is True
    assert opt._attrs_jointly_satisfiable(fs, fd, fi + 10, fs, fd, fi, 15) is True
    assert opt._attrs_jointly_satisfiable(fs, fd + 10, fi + 10, fs, fd, fi, 15) is False


def test_rank_weapon_bases_and_max_gem_lv_enforce_joint_attr_budget() -> None:
    # Construct two synthetic weapon bases: one single-stat (fits jointly), one hybrid (fails jointly).
    b_ok = im.BaseItemDef("Single Stat Blade", "Dagger", 50, 0, 100, 0, 10.0, 20.0, 1.5, 5.0)
    b_hyb = im.BaseItemDef("Hybrid Blade", "Dagger", 50, 0, 95, 95, 30.0, 60.0, 1.8, 10.0)
    # Fixed (50, 80, 80) + 20 travel pts => per-axis max (70, 100, 100) fits BOTH individually,
    # but Hybrid needs (95-80)+(95-80)=30 > 20 jointly!
    ranked = opt._rank_weapon_bases(
        [b_ok, b_hyb],
        fit_attrs=(70, 100, 100),
        joint_attr_budget=(50, 80, 80, 20),
        limit=5,
    )
    assert [b.base_name for b in ranked] == ["Single Stat Blade"]

    # Hybrid DEX/INT skill ("Shadow Assault"): test joint budget rejects levels needing sum(deficits) > tpts.
    gm = opt.gm

    stage = specs.MONK_DAGGER_SPEC.stage("Late")
    lv_per_axis = opt._max_attr_fitting_gem_lv("Shadow Assault", stage, 200, 200, 200)
    req_s, req_d, req_i = gm.calc_per_skill_support_reqs(
        [gm.SkillBarEntry("Shadow Assault", (), lv_per_axis, 20, True, False, frozenset({1, 2}))],
        stage.char_lv,
        weapon_set=1,
    )
    assert req_d > 20 and req_i > 20
    # Fixed (req_s, req_d - 20, req_i - 20) + 25 travel pts => per-axis max fits req_d and req_i individually,
    # but jointly needs 20 + 20 = 40 > 25!
    lv_joint = opt._max_attr_fitting_gem_lv(
        "Shadow Assault",
        stage,
        req_s + 25,
        req_d + 5,
        req_i + 5,
        joint_attr_budget=(req_s, req_d - 20, req_i - 20, 25),
    )
    assert lv_joint < lv_per_axis


# ---------------------------------------------------------------------------
# 3. Generic skill property replaces hardcoded "Worldcutter" guard
# ---------------------------------------------------------------------------


def test_no_hardcoded_worldcutter_guard_in_optimize_active_skills() -> None:
    src = inspect.getsource(opt._optimize_active_skills)
    assert "Worldcutter" not in src
    assert "sk_sc.resets_channel_each_cast" in src


# ---------------------------------------------------------------------------
# 4. _repair_late_resistances: WS3 stats, allow_chaos_mana_leech, es_hybrid_mode, jewellery augments
# ---------------------------------------------------------------------------


def test_repair_late_resistances_includes_ws3_and_forwards_flags_and_jewellery_augments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    st = _make_monk_late_state()
    st = copy.copy(st)
    st.asc_nodes = ("25781",)
    # Pre-evaluate baseline before attaching a synthetic jewellery augment (to test augment forwarding).
    items = dict(st.items)
    items["Weapon3"] = copy.deepcopy(items["Weapon1"])
    for sl in ("Helm1", "Gloves1", "Boots1", "BodyArmour1"):
        u = copy.deepcopy(items[sl])
        u.rarity = "Unique"
        items[sl] = u
    st.items = items
    base_eval_r = sim.evaluate_build_state(st)

    ring1 = copy.deepcopy(items["Ring1"])
    ring1.augments = ["Iron Rune"]
    st.items = {**items, "Ring1": ring1}

    calls: list[dict[str, Any]] = []
    real_build = opt._build_stage_rare_item

    def _spy_build(*args: Any, **kwargs: Any) -> im.LiteralItem:
        calls.append({"args": args, "kwargs": dict(kwargs)})
        return real_build(*args, **kwargs)

    # Make WS1/WS2 have capped res (>= 75 net), while WS3 has low fire_res_raw so ONLY WS3 triggers repair!
    def _fake_eval(s: sim.BuildState) -> sim.SimResult:
        w_high = replace(base_eval_r.ws1_stats, fire_res_raw=200.0, cold_res_raw=200.0, light_res_raw=200.0)
        w_low3 = replace(
            base_eval_r.ws3_stats or base_eval_r.ws1_stats,
            fire_res_raw=20.0 if not calls else 200.0,
            cold_res_raw=200.0,
            light_res_raw=200.0,
        )
        return replace(base_eval_r, ws1_stats=w_high, ws2_stats=w_high, ws3_stats=w_low3)

    monkeypatch.setattr(opt, "_build_stage_rare_item", _spy_build)
    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval)

    opt._repair_late_resistances(st, "ev_es", es_hybrid_mode=True)
    assert calls, "WS3 resistance gap should trigger repair even when WS1 and WS2 are capped"
    c0 = calls[0]
    assert c0["args"][0] == "Belt1"
    assert c0["kwargs"]["allow_chaos_mana_leech"] is True
    assert c0["kwargs"]["es_hybrid_mode"] is True
    # Ensure Ring1 augment forwarding is still verified when Belt1 and Ring2 are Unique.
    st.items = {
        **st.items,
        "Belt1": replace(st.items["Belt1"], rarity="Unique"),
        "Ring2": replace(st.items["Ring2"], rarity="Unique"),
    }
    calls.clear()
    opt._repair_late_resistances(st, "ev_es", es_hybrid_mode=True)
    assert calls and calls[0]["args"][0] == "Ring1"
    assert list(calls[0]["kwargs"]["augments"]) == ["Iron Rune"]


# ---------------------------------------------------------------------------
# 5 & 6. _build_carry_forward_state & _restore_gem_levels a2 forwarding
# ---------------------------------------------------------------------------


def test_carry_forward_and_restore_gem_levels_forward_flags() -> None:
    src_cf = inspect.getsource(opt._build_carry_forward_state)
    assert "weapon_style=_wstyle_cf" in src_cf
    assert "ci_es_mode=_ci_cf" in src_cf
    assert "allow_chaos_mana_leech=_cml_cf" in src_cf
    assert "_cml_cf = _has_chaos_mana_leech(cand)" in src_cf

    src_rg = inspect.getsource(opt._restore_gem_levels)
    assert "allow_chaos_mana_leech=_has_chaos_mana_leech(cand)" in src_rg


# ---------------------------------------------------------------------------
# 7. _apply_stage_runes: pre-seed limited from non-Rare & deepcopy before mutating
# ---------------------------------------------------------------------------


def test_apply_stage_runes_preseeds_limited_from_uniques_and_does_not_mutate_in_place() -> None:
    spec = specs.MONK_DAGGER_SPEC
    stage = spec.stage("Chase")
    items = opt._assemble_stage_items(
        spec,
        stage,
        archetype="ev_es",
        weapon_base="Hexed Blade",
        dual_wield=False,
        weapon_style="phys_crit",
    )
    # Find a Limit-1 augment that _apply_stage_runes would normally socket on Gloves1 (e.g. Saqawal's or Iron/etc.)
    limited_reg = val.load_limited_augments()
    lim_gloves = opt._IS  # Saqawal's / Gloves limited rune if present, else pick any limited rune from preset
    # Put a Limited-1 augment onto a Unique Helm1 so _apply_stage_runes must pre-seed it!
    lim_entry = limited_reg.get(opt._canonical_aug_key(lim_gloves))
    assert lim_entry is not None
    u_helm = copy.deepcopy(items["Helm1"])
    u_helm.rarity = "Unique"
    u_helm.augments = [lim_gloves]
    items["Helm1"] = u_helm

    # Clear Gloves1 augments and keep a reference to the original LiteralItem object.
    orig_gloves = copy.deepcopy(items["Gloves1"])
    orig_gloves.augments = []
    items["Gloves1"] = orig_gloves

    opt._apply_stage_runes(
        items,
        stage,
        spec,
        archetype="ev_es",
        rune_profile="balanced",
        weapon_style="phys_crit",
        ci_es_mode=False,
    )
    # 1) Original LiteralItem object must NOT have been mutated in place.
    assert items["Gloves1"] is not orig_gloves
    assert orig_gloves.augments == []
    # 2) Limited-1 rune already used on Unique Helm1 must NOT be duplicated onto Gloves1!
    assert lim_gloves not in items["Gloves1"].augments


# ---------------------------------------------------------------------------
# 8. _remaining_travel_flips returns 0 when cap <= 0
# ---------------------------------------------------------------------------


def test_remaining_travel_flips_zero_vs_none() -> None:
    st = _make_monk_late_state()
    prev_res = opt.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, sim.evaluate_build_state(st))

    st_none = copy.copy(st)
    st_none.stage = replace(st.stage, max_respec_from_prev=None)
    assert opt._remaining_travel_flips(prev_res, st_none) is None
    assert opt._remaining_travel_flips(None, st_none) is None

    st_zero = copy.copy(st)
    st_zero.stage = replace(st.stage, max_respec_from_prev=0)
    assert opt._remaining_travel_flips(prev_res, st_zero) == 0

    st_neg = copy.copy(st)
    st_neg.stage = replace(st.stage, max_respec_from_prev=-2)
    assert opt._remaining_travel_flips(prev_res, st_neg) == 0


# ---------------------------------------------------------------------------
# 9. Dead branches removed & screen_meta/p1_jobs annotations fixed
# ---------------------------------------------------------------------------


def test_dead_branches_removed_and_annotations_fixed() -> None:
    src_gear = inspect.getsource(opt._optimize_gear_beam)
    assert "if len(cfgs) == 1 and deadline is not None" not in src_gear

    src_tl = inspect.getsource(opt._build_time_lost_candidates)
    assert "if is_full and sel_des and (gspec.affix_type ==" not in src_tl

    src_act = inspect.getsource(opt._optimize_active_skills)
    assert (
        "screen_meta: list[tuple[cat.SkillSpec, tuple[str, ...], set[str], list[str], int, int, list[str]]] = []"
        in src_act
    )
    assert "p1_jobs: list[tuple[cat.SkillSpec, str, sim.EquippedSkill, int, int]] = []" in src_act


# ---------------------------------------------------------------------------
# 10. Live PoB2 EHP rollback never fabricates complete audit flags
# ---------------------------------------------------------------------------


def test_live_pob_ehp_rollback_sets_audit_incomplete() -> None:
    src = inspect.getsource(opt.optimize_stage)
    # Locate the ValueError rollback block after verify_dual_weapon_set_pob_ehp
    idx = src.index("verify_dual_weapon_set_pob_ehp(")
    block = src[idx : idx + 1200]
    assert "except ValueError:" in block
    assert "passive_audit_complete=False" in block
    assert "support_audit_complete=False" in block
    assert "passive_audit_complete=True" not in block
    assert "support_audit_complete=True" not in block


# ---------------------------------------------------------------------------
# 11. FromNothingJewel budget-aware disconnected notable allocation
# ---------------------------------------------------------------------------


def test_from_nothing_jewel_allocates_disconnected_notables_and_preserves_budget_and_hygiene() -> None:
    spec = specs.MONK_DAGGER_SPEC
    stage = spec.stage("Chase")
    geom = je.get_default_geometry()
    graph = tg.TreeGraph(class_name=spec.class_name, ascendancy_id="", roots=[spec.tree_root])

    # Build a small connected, hygiene-clean tree rooted at Monk start that reaches a regular jewel socket
    # AND has extra non-required connected leaves so trimming 1-2 leaves works cleanly!
    root = spec.tree_root
    # BFS to find the nearest regular jewel socket
    parent: dict[str, str | None] = {root: None}
    q = [root]
    target_sock: str | None = None
    while q and target_sock is None:
        u = q.pop(0)
        for nb in graph.adj.get(u, ()):
            if nb not in parent:
                parent[nb] = u
                if nb in geom.regular_jewel_sockets:
                    target_sock = nb
                    break
                q.append(nb)
    assert target_sock is not None

    # Path from root to target_sock
    path_nodes: list[str] = []
    cur: str | None = target_sock
    while cur is not None and cur != root:
        path_nodes.append(cur)
        cur = parent[cur]

    # Expand with extra connected non-attribute nodes (notables/smalls) so we have clean trimmable leaves.
    sh_set = set(path_nodes)
    for _ in range(12):
        fr = [
            nb
            for u in (sh_set | {root})
            for nb in graph.adj.get(u, ())
            if nb != root
            and nb not in sh_set
            and not ta.is_attribute_node(nb, graph.eff_nodes)
            and not graph.eff_nodes.get(nb, {}).get("isJewelSocket")
            and not graph.eff_nodes.get(nb, {}).get("isKeystone")
        ]
        if not fr:
            break
        sh_set.add(fr[0])

    # Set stage passive_budget == len(sh_set) so tree is at exact budget (100% spent).
    tight_stage = replace(stage, passive_budget=len(sh_set))
    st = _make_monk_late_state()
    st = copy.copy(st)
    st.stage = tight_stage
    st.shared_nodes = tuple(sorted(sh_set, key=int))
    st.ws1_nodes = ()
    st.ws2_nodes = ()
    st.ws3_nodes = ()
    st.disconnected_nodes = ()
    st.jewels = {}

    cfg = opt.OptimizerConfig.fast()
    plans: dict[tuple[str, str], list[tuple[str, ...]]] = {}
    unique_cands = opt._build_unique_jewel_candidates(
        st, target_sock, tight_stage.tier, 0.85, set(), cfg, from_nothing_plans=plans
    )
    fn_cands = [j for j in unique_cands if isinstance(j, je.FromNothingJewel)]
    assert fn_cands, "Expected at least one legal FromNothingJewel candidate"
    fnj = fn_cands[0]
    planned_lists = plans.get((target_sock, fnj.keystone_name))
    assert planned_lists and planned_lists[0], "Expected paired disconnected notable plan for FromNothingJewel"
    disc_choice = planned_lists[0]

    ev = opt._eval_jewel_for_socket(fnj, st, target_sock, set(st.shared_nodes), geom, disconnected_nodes=disc_choice)
    assert ev is not None
    _, _, tr = ev
    assert tr.jewels[target_sock] == fnj
    assert set(tr.disconnected_nodes) == set(disc_choice)
    # Exact passive budget preserved (shared + disconnected == budget)!
    assert len(tr.shared_nodes) + len(tr.disconnected_nodes) == tight_stage.passive_budget
    # Tree remains connected and socket remains allocated!
    assert target_sock in tr.shared_nodes
    assert prog.verify_connected(set(tr.shared_nodes), root, graph.adj)
    # Disconnected nodes are legally unlocked by fnj!
    rep = geom.validate_disconnected_allocations(set(tr.shared_nodes), tr.disconnected_nodes, list(tr.jewels.values()))
    assert rep.valid, f"Disconnected allocation invalid: {rep.errors}"
    # Attribute hygiene did not regress!
    h_before = ta.audit_attribute_node_hygiene(set(st.shared_nodes), graph.adj, graph.eff_nodes, root=root)
    h_after = ta.audit_attribute_node_hygiene(set(tr.shared_nodes), graph.adj, graph.eff_nodes, root=root)
    def_before = len(h_before.dead_end_attrs) + len(h_before.redundant_attrs) + len(h_before.zero_notable_sub_attrs)
    def_after = len(h_after.dead_end_attrs) + len(h_after.redundant_attrs) + len(h_after.zero_notable_sub_attrs)
    assert def_after <= def_before


# ---------------------------------------------------------------------------
# 12. _conv_fast passes min_fun to _is_strictly_better in passive-swap branch
# ---------------------------------------------------------------------------


def test_conv_fast_passes_min_fun_in_passive_swap_branch() -> None:
    src = inspect.getsource(opt._polish_and_certify_stage)
    idx = src.index("def _conv_fast()")
    end = src.index("_conv_fast()", idx + 20)
    body = src[idx:end]
    # Both passive-swap and support-swap branches must pass min_fun=min_fun.
    assert body.count("min_fun=min_fun") >= 2


# ---------------------------------------------------------------------------
# 13. _apply_live_pob_ehp_feedback requires non-regression on (res_ok, attrs_ok, spirit_ok)
# ---------------------------------------------------------------------------


def test_live_pob_ehp_feedback_rejects_regressing_live_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    from sebbuild_poe2.core import ehp_gate, pob_ehp

    st = _make_monk_late_state()
    base_res = sim.evaluate_build_state(st)
    cfg = opt.OptimizerConfig(mode="fast", use_live_pob_feedback=True)

    # Create two candidate gear states with different helmets so content signatures differ.
    cand_bad = copy.copy(st)
    bad_helm = copy.deepcopy(st.items["Helm1"])
    bad_helm.name = "Regressing Helm"
    cand_bad.items = {**st.items, "Helm1": bad_helm}
    res_bad = replace(base_res, legal=True, violations=(), pob_ehp_est=13000.0, objective=base_res.objective + 0.5)

    cand_good = copy.copy(st)
    good_helm = copy.deepcopy(st.items["Helm1"])
    good_helm.name = "Safe Helm"
    cand_good.items = {**st.items, "Helm1": good_helm}
    res_good = replace(base_res, legal=True, violations=(), pob_ehp_est=12500.0, objective=base_res.objective + 0.2)

    monkeypatch.setattr(ehp_gate, "has_live_pob_ehp_env", lambda: True)
    monkeypatch.setattr(opt, "_POB_WS_MEASURE_CACHE", {})
    monkeypatch.setattr(
        exp,
        "build_unified_pob2_xml",
        lambda pk, force_ws=1, validate=True: pk.ordered_stages()[0].state.items["Helm1"].name,
    )
    monkeypatch.setattr(opt, "_repair_late_resistances", lambda s, a, **kw: s)
    monkeypatch.setattr(opt, "_plan_travel_map_for_state", lambda s, **kw: dict(s.travel_map))
    monkeypatch.setattr(opt, "_optimize_gear_beam", lambda s, c, **kw: (s, base_res, "ev_es", []))
    monkeypatch.setattr(cat, "legal_uniques_for_stage", lambda *a, **kw: [])

    def _fake_eval(s: sim.BuildState) -> sim.SimResult:
        nm = s.items["Helm1"].name
        if nm == "Regressing Helm":
            return res_bad
        if nm == "Safe Helm":
            return res_good
        return replace(base_res, legal=True, violations=(), pob_ehp_est=10000.0)

    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval)

    def _fake_measure(
        xml_txt: str, expected_weapon_set: int = 1, allow_partial_pack: bool = True
    ) -> dict[str, dict[str, Any]]:
        if xml_txt == "Regressing Helm":
            # +1000 EHP (still < 12000 floor), but REGRESSES attrs_ok (100 < 120)!
            return {
                "late": {
                    "total_ehp": 11000.0,
                    "fire_res": 75.0,
                    "cold_res": 75.0,
                    "light_res": 75.0,
                    "str": 100.0,
                    "req_str": 120.0,
                    "dex": 150.0,
                    "req_dex": 100.0,
                    "int": 150.0,
                    "req_int": 100.0,
                    "spirit_reserved": 60.0,
                    "spirit": 100.0,
                }
            }
        if xml_txt == "Safe Helm":
            # +400 EHP (still < 12000 floor), keeps res_ok, attrs_ok, spirit_ok all True!
            return {
                "late": {
                    "total_ehp": 10400.0,
                    "fire_res": 75.0,
                    "cold_res": 75.0,
                    "light_res": 75.0,
                    "str": 150.0,
                    "req_str": 100.0,
                    "dex": 150.0,
                    "req_dex": 100.0,
                    "int": 150.0,
                    "req_int": 100.0,
                    "spirit_reserved": 60.0,
                    "spirit": 100.0,
                }
            }
        # Baseline: 10000 EHP (< 12000), all live checks OK.
        return {
            "late": {
                "total_ehp": 10000.0,
                "fire_res": 75.0,
                "cold_res": 75.0,
                "light_res": 75.0,
                "str": 150.0,
                "req_str": 100.0,
                "dex": 150.0,
                "req_dex": 100.0,
                "int": 150.0,
                "req_int": 100.0,
                "spirit_reserved": 60.0,
                "spirit": 100.0,
            }
        }

    monkeypatch.setattr(pob_ehp, "measure_pob_ehp_detailed", _fake_measure)

    out_st, _, _, w1, w2, _, changed = opt._apply_live_pob_ehp_feedback(
        st,
        replace(base_res, legal=True, violations=(), pob_ehp_est=10000.0),
        "ev_es",
        [(cand_bad, res_bad, "ev_es"), (cand_good, res_good, "ev_es")],
        cfg,
        None,
    )
    assert changed is True
    assert out_st.items["Helm1"].name == "Safe Helm"
    assert w1 == 10400.0 and w2 == 10400.0


# ---------------------------------------------------------------------------
# 14. pairs_u assigns frozenset({3}) for is_parry_opener
# ---------------------------------------------------------------------------


def test_pairs_u_assigns_ws3_for_parry_opener() -> None:
    src = inspect.getsource(opt._optimize_active_skills)
    idx = src.index("pairs_u = []")
    block = " ".join(src[idx : idx + 1400].split())
    assert "frozenset({3}) if a.is_parry_opener else (frozenset({1, 2}) if a.is_travel else frozenset({2}))" in block
    assert "frozenset({3}) if b.is_parry_opener else (frozenset({1, 2}) if b.is_travel else frozenset({2}))" in block


# ---------------------------------------------------------------------------
# 15. _fill_primary_supports passes other_skills_supports excluding skill i
# ---------------------------------------------------------------------------


def test_fill_primary_supports_passes_other_skills_supports_excluding_current(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    st = _make_monk_late_state()
    base_res = replace(sim.evaluate_build_state(st), legal=True, violations=())
    recorded: list[tuple[str, list[tuple[str, ...]]]] = []

    def _spy_legal_sups(skill_name: str, **kwargs: Any) -> list[str]:
        recorded.append((skill_name, list(kwargs.get("other_skills_supports") or ())))
        return []

    monkeypatch.setattr(sks, "datamined_legal_supports", _spy_legal_sups)
    opt._fill_primary_supports(st, base_res, st.stage, opt.OptimizerConfig.fast())

    assert len(recorded) == 2
    # Skill 0 ("Shadow Assault") should see skills 1,2,3 supports (excluding skill 0's own supports).
    assert recorded[0][0] == "Shadow Assault"
    assert recorded[0][1] == [st.skills[1].supports, st.skills[2].supports, st.skills[3].supports]
    # Skill 1 ("Blade of Night") should see skills 0,2,3 supports (excluding skill 1's own supports).
    assert recorded[1][0] == "Blade of Night"
    assert recorded[1][1] == [st.skills[0].supports, st.skills[2].supports, st.skills[3].supports]


# ---------------------------------------------------------------------------
# 16. _fill_persistent_spirit_supports ranks fun gate/criteria ahead of objective when min_fun > 0
# ---------------------------------------------------------------------------


def test_fill_persistent_spirit_supports_prefers_fun_gate_over_raw_objective(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    st = _make_monk_late_state()
    st = copy.copy(st)
    st.stage = replace(st.stage, min_fun_criteria=5)
    base_res = sim.evaluate_build_state(st)
    base_res = replace(
        base_res,
        legal=True,
        violations=(),
        objective=5.0,
        fun_criteria_met=4,
        spirit_ledger=replace(base_res.spirit_ledger, is_legal=True, unreserved_spirit=40.0),
        spirit_ws2=replace(base_res.spirit_ws2, is_legal=True, unreserved_spirit=40.0),
    )

    # Candidate A ("Clarity I"): higher objective (5.5), still fails fun gate (criteria_met=4 < 5).
    # Candidate B ("Precision I"): slightly lower objective (5.2), PASSES fun gate (criteria_met=5 >= 5).
    monkeypatch.setattr(sks, "datamined_legal_supports", lambda *a, **kw: ["Clarity I", "Precision I"])

    def _fake_eval(cand: sim.BuildState) -> sim.SimResult:
        all_sups = {sn for eq in cand.skills for sn in eq.supports}
        if "Precision I" in all_sups and "Clarity I" not in all_sups:
            return replace(
                base_res,
                objective=5.2,
                fun_criteria_met=5,
                spirit_ledger=replace(base_res.spirit_ledger, unreserved_spirit=0.0),
                spirit_ws2=replace(base_res.spirit_ws2, unreserved_spirit=0.0),
            )
        if "Clarity I" in all_sups and "Precision I" not in all_sups:
            return replace(
                base_res,
                objective=5.5,
                fun_criteria_met=4,
                spirit_ledger=replace(base_res.spirit_ledger, unreserved_spirit=0.0),
                spirit_ws2=replace(base_res.spirit_ws2, unreserved_spirit=0.0),
            )
        return base_res

    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval)
    out_st, out_res = opt._fill_persistent_spirit_supports(st, base_res, opt.OptimizerConfig.fast())
    chosen_sups = {sn for eq in out_st.skills for sn in eq.supports}
    assert "Precision I" in chosen_sups
    assert opt._fun_criteria_met(out_res) == 5


# ---------------------------------------------------------------------------
# 17. export.py: WS3 excluded from 2-set PoB2 XML & parity, preserved in .build JSON & XML <Notes>
# ---------------------------------------------------------------------------


def test_export_excludes_ws3_from_pob2_xml_and_parity_but_preserves_in_notes_and_build_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sebbuild_poe2.core import pob_ehp

    st = _make_monk_late_state()
    st = copy.copy(st)
    w3 = copy.deepcopy(st.items["Weapon1"])
    w3.slot = "Weapon3"
    w3.name = "WS3 Parry Sword"
    oh3 = copy.deepcopy(st.items["Offhand1"])
    oh3.slot = "Offhand3"
    oh3.name = "WS3 Buckler"
    st.items = {**st.items, "Weapon3": w3, "Offhand3": oh3}
    sr = opt.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, sim.evaluate_build_state(st))
    pk = opt.UnifiedBuildResults(st.spec, {st.stage.stage_num: sr})

    # 1) PoB2 XML must validate cleanly without Weapon 1 Set 3 / Weapon 2 Set 3 slots,
    #    while preserving WS3 gear in <Notes>.
    xml_txt = exp.build_unified_pob2_xml(pk, validate=True)
    root = ET.fromstring(xml_txt)
    slot_names = {sl.attrib.get("name") for sl in root.findall("./Items/ItemSet/Slot")}
    assert "Weapon 1 Set 3" not in slot_names
    assert "Weapon 2 Set 3" not in slot_names
    notes_txt = root.findtext("./Notes") or ""
    assert "Weapon3=WS3 Parry Sword" in notes_txt
    assert "Offhand3=WS3 Buckler" in notes_txt

    # 2) `.build` JSON inventory preserves WS3 gear tooltips!
    inv = exp.build_stage_inventory_slots(st.items, locale="en")
    inv_blob = "\n".join(str(x.get("additional_text") or "") for x in inv)
    assert "Weapon Set III (Main Hand):" in inv_blob
    assert "Weapon Set III (Off Hand):" in inv_blob

    # 3) verify_dual_weapon_set_pob_ehp must NOT complain about Weapon3/Offhand3 missing from PoB2 populated_slots.
    pob_2set_slots = {exp._SLOT_TO_POB_NAME[k]: True for k in st.items if k in exp._SLOT_TO_POB_NAME}
    monkeypatch.setattr(
        pob_ehp,
        "measure_pob_ehp_detailed",
        lambda *a, **kw: {
            "late": {
                "total_ehp": 14000.0,
                "populated_slots": pob_2set_slots,
                "str": 200.0,
                "req_str": 100.0,
                "dex": 200.0,
                "req_dex": 100.0,
                "int": 200.0,
                "req_int": 100.0,
                "fire_res": 75.0,
                "cold_res": 75.0,
                "light_res": 75.0,
                "spirit_reserved": 60.0,
                "spirit": 100.0,
            }
        },
    )
    out = exp.verify_dual_weapon_set_pob_ehp(pk, enforce_floors=True)
    assert out["ws1"]["late"] == 14000.0
    assert out["ws2"]["late"] == 14000.0


# ---------------------------------------------------------------------------
# 18. export.py: WS2 offhand mirror only when Weapon 1 Swap not explicitly set
# ---------------------------------------------------------------------------


def test_export_ws2_offhand_not_mirrored_when_explicit_weapon2_present() -> None:
    st = _make_monk_late_state()
    assert "Weapon1" in st.items and "Offhand1" in st.items and "Weapon2" not in st.items

    # Case A: No explicit Weapon2 -> both Weapon 1 Swap and Weapon 2 Swap are mirrored.
    sr_a = opt.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, sim.evaluate_build_state(st))
    spec_a = exp._build_pob_stage_spec(sr_a)
    assert "Weapon 1 Swap" in spec_a.items_by_slot
    assert "Weapon 2 Swap" in spec_a.items_by_slot

    # Case B: Explicit Weapon2 (without Offhand2) -> Weapon 2 Swap must NOT mirror Offhand1!
    st_b = copy.copy(st)
    w2 = copy.deepcopy(st.items["Weapon1"])
    w2.slot = "Weapon2"
    w2.name = "Explicit WS2 Weapon"
    st_b.items = {k: v for k, v in st.items.items() if k != "Offhand2"}
    st_b.items["Weapon2"] = w2
    sr_b = opt.UnifiedStageResult(st_b.stage.stage_num, st_b.stage.name, st_b, sim.evaluate_build_state(st_b))
    spec_b = exp._build_pob_stage_spec(sr_b)
    assert "Weapon 1 Swap" in spec_b.items_by_slot
    assert "Explicit WS2 Weapon" in spec_b.items_by_slot["Weapon 1 Swap"]
    assert "Weapon 2 Swap" not in spec_b.items_by_slot


# ---------------------------------------------------------------------------
# 19. export.py: _state_derived_description handles role="both"
# ---------------------------------------------------------------------------


def test_state_derived_description_recognizes_role_both() -> None:
    st = _make_monk_late_state()
    st = copy.copy(st)
    st.skills = (
        sim.EquippedSkill("Shadow Assault", ("Close Combat II",), 16, 20, frozenset({1, 2}), "both", True),
        sim.EquippedSkill("Wind Dancer", (), 16, 20, frozenset({1, 2}), "spirit", True),
    )
    sr = opt.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, sim.evaluate_build_state(st))
    desc_en = exp._state_derived_description(sr, "en")
    assert "Shadow Assault" in desc_en
    assert "Boss" in desc_en or "Clear" in desc_en


# ---------------------------------------------------------------------------
# 20. audit.py: XML WeaponSet1/WeaponSet2 tags, partial recheck completeness, XML skill matching
# ---------------------------------------------------------------------------


def test_audit_xml_reads_weaponset1_and_weaponset2_tags() -> None:
    st = _make_monk_late_state()
    graph = tg.TreeGraph(class_name=st.spec.class_name, ascendancy_id="", roots=[st.spec.tree_root])
    n0 = st.shared_nodes[0]
    nbs = [nb for nb in graph.adj.get(n0, ()) if nb != st.spec.tree_root]
    assert len(nbs) >= 2
    st = copy.copy(st)
    st.ws1_nodes = (nbs[0],)
    st.ws2_nodes = (nbs[1],)

    sr = opt.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, sim.evaluate_build_state(st))
    pk = opt.UnifiedBuildResults(st.spec, {st.stage.stage_num: sr})
    xml_txt = exp.build_unified_pob2_xml(pk, validate=True)

    # Strip ws1/ws2 nodes from Spec[@nodes] so they ONLY exist in <WeaponSet1> and <WeaponSet2> tags!
    root = ET.fromstring(xml_txt)
    spec_el = root.find("./Tree/Spec")
    assert spec_el is not None
    assert spec_el.find("./WeaponSet1") is not None
    assert spec_el.find("./WeaponSet2") is not None
    base_only = [n for n in (spec_el.attrib.get("nodes") or "").split(",") if n and n not in {nbs[0], nbs[1]}]
    spec_el.attrib["nodes"] = ",".join(base_only)
    modified_xml = ET.tostring(root, encoding="unicode")

    findings: list[audit.AuditFinding] = []
    audit._audit_pillar_4_exports(pk, findings, pob_xml_text=modified_xml)
    codes = {f.code for f in findings}
    assert "XML_PASSIVES_MISMATCH" not in codes
    assert "XML_EXTRA_PASSIVE" not in codes


def test_audit_partial_recheck_marks_support_audit_incomplete_on_full_mode_4link_plus(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    st = _make_monk_late_state()
    assert st.stage.max_links >= 4
    fresh = sim.evaluate_build_state(st)
    sr = opt.UnifiedStageResult(
        st.stage.stage_num,
        st.stage.name,
        st,
        fresh,
        optimality_audit=None,  # Missing audit forces partial recheck
        search_metadata={"mode": "full"},
    )
    # Stub ep.audit_stage_optimality so test runs instantaneously and returns support_audit_complete=True
    # when audit_2swap_supports=False (reproducing the exact bug condition!).
    monkeypatch.setattr(
        ep,
        "audit_stage_optimality",
        lambda *a, **kw: ep.StageOptimalityAudit(
            st.stage.name,
            float(fresh.objective),
            1,
            1,
            0,
            0,
            passive_audit_complete=True,
            support_audit_complete=True,
        ),
    )

    findings: list[audit.AuditFinding] = []
    audit._audit_pillar_2_optimality(sr, fresh, findings, recheck_optimality=True)
    codes = {f.code for f in findings}
    assert "INCOMPLETE_SUPPORT_AUDIT" in codes


def test_audit_xml_skill_matching_prefers_exact_sets_before_fallback() -> None:
    st = _make_monk_late_state()
    st = copy.copy(st)
    # Two skills with identical name and identical supports, one on WS1 and one on WS2!
    st.skills = (
        sim.EquippedSkill("Shadow Assault", ("Close Combat II",), 16, 20, frozenset({1}), "clear", True),
        sim.EquippedSkill("Shadow Assault", ("Close Combat II",), 16, 20, frozenset({2}), "boss", True),
    )
    sr = opt.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, sim.evaluate_build_state(st))
    pk = opt.UnifiedBuildResults(st.spec, {st.stage.stage_num: sr})
    xml_txt = exp.build_unified_pob2_xml(pk, validate=True)

    # Reverse the order of the two <Skill> entries in XML so WS2 appears before WS1!
    root = ET.fromstring(xml_txt)
    ss_el = root.find("./Skills/SkillSet")
    assert ss_el is not None
    sk_els = list(ss_el.findall("Skill"))
    assert len(sk_els) == 2
    for el in sk_els:
        ss_el.remove(el)
    for el in reversed(sk_els):
        ss_el.append(el)
    reordered_xml = ET.tostring(root, encoding="unicode")

    findings: list[audit.AuditFinding] = []
    audit._audit_pillar_4_exports(pk, findings, pob_xml_text=reordered_xml)
    codes = {f.code for f in findings}
    assert "XML_WEAPON_SET_MISMATCH" not in codes
    assert "XML_SKILLS_MISMATCH" not in codes
    assert "XML_SUPPORTS_MISMATCH" not in codes
