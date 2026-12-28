"""Unit tests for Wave v20g Worker B optimizer fixes."""

from __future__ import annotations

import copy
import time
from collections import deque
from dataclasses import replace
from typing import Any

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs


def _shortest_path(adj: dict[str, set[str]], start: str, goal: str) -> list[str]:
    q: deque[str] = deque([start])
    prev: dict[str, str | None] = {start: None}
    while q:
        u = q.popleft()
        if u == goal:
            out: list[str] = []
            cur: str | None = u
            while cur is not None:
                out.append(cur)
                cur = prev[cur]
            return list(reversed(out))
        for nb in adj.get(u, ()):
            if nb not in prev:
                prev[nb] = u
                q.append(nb)
    raise AssertionError(f"No path from {start} to {goal}")


def _make_seed(spec: specs.BuildSpec, stage_name: str) -> tuple[sim.BuildState, Any, Any, str]:
    stage = spec.stage(stage_name)
    cfg = opt.OptimizerConfig.fast()
    return opt._make_seed_state(spec, stage, None, cfg)


def test_ci_incompatible_nodes_constant() -> None:
    """CI blocks ES bypass, Blood Magic, Eldritch Battery, Event Horizon, and mana-cost-to-life nodes."""
    expected_core = {
        "27491",  # Heavy Buffer
        "33570",  # Soulless Form
        "51749",  # Blood Magic
        "57513",  # Eldritch Battery
        "52191",  # Event Horizon
        "54297",  # Life Costs and Chaos Damage
        "24993",  # Life Costs and Chaos Damage
        "9908",  # Price of Freedom
        "39083",  # Blood Rush
        "48524",  # Blood Transfusion
    }
    assert expected_core.issubset(opt._CI_INCOMPATIBLE_NODES)


def test_enforce_clean_hygiene_blocks_unrequested_keystones_and_keeps_required_ci() -> None:
    """Filler points must never grab Embrace the Night (14793) or Eldritch Battery (57513), while keeping CI (56349)."""
    spec = specs.MONK_DAGGER_SPEC
    _st, graph, _ns, _arch = _make_seed(spec, "Late")
    root = str(spec.tree_root)
    ci_nid = sim.KS_CHAOS_INOCULATION
    path_ci = _shortest_path(graph.adj, root, ci_nid)
    seed_nodes = [n for n in path_ci if n != root]

    # Strongly bias weights toward destructive unrequested Keystones to prove hygiene blocks them.
    weights: dict[str, float] = {nid: 1.0 for nid in graph.eff_nodes}
    for bad_ks in ("14793", "57513", "51749", "18684", "44017"):
        if bad_ks in graph.eff_nodes:
            weights[bad_ks] = 1e6

    budget = len(seed_nodes) + 12
    out = opt._enforce_clean_hygiene(
        seed_nodes,
        graph,
        root,
        budget,
        weights,
        required_nodes=(ci_nid,),
        forbidden_nodes=(),
    )
    out_set = set(out)
    assert ci_nid in out_set, "Explicitly required CI keystone (56349) must be preserved"
    assert "14793" not in out_set, "Unrequested Embrace the Night (14793) must never be allocated"
    assert "57513" not in out_set, "Unrequested Eldritch Battery (57513) must never be allocated"
    assert "51749" not in out_set, "Unrequested Blood Magic (51749) must never be allocated"
    allowed_ks = {ci_nid} | {n for n in seed_nodes if graph.eff_nodes.get(n, {}).get("isKeystone")}
    allocated_ks = {n for n in out_set if graph.eff_nodes.get(n, {}).get("isKeystone")}
    assert allocated_ks <= allowed_ks, f"Unexpected unrequested keystones allocated: {allocated_ks - allowed_ks}"


def test_optimize_ascendancy_preserves_legal_incumbent_and_interleaves_round_robin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Legal Monk3 incumbent must not be replaced by illegal Monk2 candidate, and cand_aids must interleave."""
    spec = specs.MONK_DAGGER_SPEC
    st, _g, _ns, _arch = _make_seed(spec, "Late")
    st = copy.copy(st)
    st.ascendancy_id = "Monk3"
    subs_m3 = list(opt._ascendancy_subtrees("Monk3", int(st.stage.asc_pts)))
    assert subs_m3
    st.asc_nodes = subs_m3[0]

    base_res = sim.evaluate_build_state(st)
    eval_order: list[str] = []

    def _fake_eval(cand: sim.BuildState) -> sim.SimResult:
        eval_order.append(cand.ascendancy_id)
        if cand is st or (cand.ascendancy_id == "Monk3" and cand.asc_nodes == st.asc_nodes):
            return replace(base_res, legal=True, violations=(), objective=10.0)
        return replace(base_res, legal=False, violations=("mock illegal partial",), objective=999.0)

    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval)
    monkeypatch.setattr(opt, "dead_ascendancy_node_ids", lambda *_a, **_kw: set())
    monkeypatch.setattr(opt, "_optimize_spirit_and_persistent_supports", lambda s, _c: (s, _fake_eval(s)))

    # 1) Expired deadline: must retain legal Monk3 incumbent.
    cfg = replace(opt.OptimizerConfig.full(), max_workers=1)
    out_st, out_res = opt._optimize_ascendancy(st, cfg, deadline=time.perf_counter() - 1.0)
    assert out_st.ascendancy_id == "Monk3"
    assert out_res.legal is True
    assert out_res.objective == pytest.approx(10.0)

    # 2) Round-robin interleaving: Monk3 first, then distinct ascendancies before repeating.
    eval_order.clear()
    opt._optimize_ascendancy(st, cfg, deadline=time.perf_counter() + 60.0)
    # First call is init_res for Monk3; subsequent calls are round-robin cand_states.
    cand_aids_seen = eval_order[1:]
    assert len(cand_aids_seen) >= 3
    assert cand_aids_seen[0] == "Monk3"
    assert len(set(cand_aids_seen[:3])) == 3, (
        f"Expected round-robin across all 3 Monk ascendancies in first 3 candidates, got {cand_aids_seen[:6]}"
    )


def test_run_universal_free_gear_search_pins_excludes_and_fills_rare_augments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """pinned_slots & exclude_weapon1_uniques are honored, and synthesized rares keep full runes from Unique cur_it."""
    spec = specs.MAA_SWORD_SPEC
    st, _g, _ns, _arch = _make_seed(spec, "Late")
    st = copy.copy(st)
    oro = cat.make_oros_sacrifice(st.stage.tier, slot="Weapon1")
    st.items = {**st.items, "Weapon1": oro}
    st.items.pop("Offhand1", None)
    base_res = sim.evaluate_build_state(st)

    # Subtest A: pinned Weapon1 must stay Oro's Sacrifice and never be replaced.
    class _FakeUE:
        @staticmethod
        def all_legal_uniques_for_slot(
            slot: str, *_a: Any, **_kw: Any
        ) -> list[tuple[im.LiteralItem, float, dict[str, Any]]]:
            if slot == "Weapon1":
                return [(oro, 100.0, {})]
            return []

        @staticmethod
        def prescreen_uniques_for_slot(
            slot: str, *_a: Any, **_kw: Any
        ) -> list[tuple[im.LiteralItem, float, dict[str, Any]]]:
            if slot == "Weapon1":
                return [(oro, 100.0, {})]
            return []

    seen_aug_counts: dict[str, list[int]] = {}
    orig_gs = opt._load_gear_synth()
    assert orig_gs is not None

    def _spy_pareto(
        slot: str,
        bases: Any,
        stage: Any,
        sw: Any,
        **kw: Any,
    ) -> list[tuple[im.LiteralItem, float]]:
        augs_cb = kw.get("augments_for_base")
        if callable(augs_cb):
            for bd in bases:
                seen_aug_counts.setdefault(slot, []).append(len(augs_cb(bd)))
        else:
            seen_aug_counts.setdefault(slot, []).append(len(kw.get("augments") or ()))
        return []

    class _FakeGS:
        all_legal_bases_for_slot = staticmethod(orig_gs.all_legal_bases_for_slot)
        synthesize_pareto_rares_for_slot = staticmethod(_spy_pareto)
        synthesize_optimal_rare = staticmethod(orig_gs.synthesize_optimal_rare)

        @staticmethod
        def optimize_socketables_global(cur_st: Any, *_a: Any, **_kw: Any) -> tuple[Any, Any]:
            return cur_st, sim.evaluate_build_state(cur_st)

        @staticmethod
        def polish_rare_affixes_exact(cur_st: Any, *_a: Any, **_kw: Any) -> tuple[Any, Any]:
            return cur_st, sim.evaluate_build_state(cur_st)

    monkeypatch.setattr(opt, "_load_uniques_engine", lambda: _FakeUE)
    monkeypatch.setattr(opt, "_load_gear_synth", lambda: _FakeGS)

    cfg_full = replace(opt.OptimizerConfig.full(), max_workers=1)
    pinned_st, _ = opt._run_universal_free_gear_search(
        st,
        base_res,
        cfg_full,
        pinned_slots=frozenset({"Weapon1"}),
    )
    assert pinned_st.items["Weapon1"].name == "Oro's Sacrifice"
    assert "Weapon1" not in seen_aug_counts

    # Subtest B: unpinned Weapon1 with exclude_weapon1_uniques rejects Oro's Sacrifice and gives non-empty runes
    # to synthesized rares even when cur_it ("Weapon1") is Unique!
    rare_w1 = opt._build_stage_rare_item(
        "Weapon1",
        cat.legal_weapon_bases(spec.allowed_weapon_classes, st.stage.char_lv, stage=st.stage)[0].base_name,
        st.stage,
        spec.default_armour_archetypes[0],
        weapon_style="phys_crit",
    )
    st_rare_ok = copy.copy(st)
    st_rare_ok.items = {**st.items, "Weapon1": rare_w1}
    seen_aug_counts.clear()

    def _spy_eval(cand: sim.BuildState) -> sim.SimResult:
        # Score Oro artificially huge to prove exclude_weapon1_uniques blocks it anyway.
        if cand.items.get("Weapon1") is not None and cand.items["Weapon1"].name == "Oro's Sacrifice":
            return replace(base_res, legal=True, violations=(), objective=1e9)
        return base_res

    monkeypatch.setattr(sim, "evaluate_build_state", _spy_eval)
    excl_st, _ = opt._run_universal_free_gear_search(
        st,
        base_res,
        cfg_full,
        exclude_weapon1_uniques=frozenset({"Oro's Sacrifice"}),
    )
    assert "Weapon1" in seen_aug_counts
    assert all(cnt > 0 for cnt in seen_aug_counts["Weapon1"]), (
        f"Expected full runes on synthesized Weapon1 rares when cur_it is Unique, got counts={seen_aug_counts['Weapon1']}"
    )
    # Verify _FakeUE offering Oro's Sacrifice never lets fast path switch a rare Weapon1 into Oro's Sacrifice.
    st_alt = copy.copy(st)
    st_alt.items = {**st.items, "Weapon1": rare_w1}
    excl_st2, _ = opt._run_universal_free_gear_search(
        st_alt,
        base_res,
        replace(opt.OptimizerConfig.fast(), max_workers=1),
        exclude_weapon1_uniques=frozenset({"Oro's Sacrifice"}),
    )
    assert excl_st2.items["Weapon1"].name != "Oro's Sacrifice"
    # In full path where cur_it started as Oro, Weapon1 must not accept a candidate swap to Oro either.
    assert excl_st.items["Weapon1"].name == "Oro's Sacrifice" or excl_st.items["Weapon1"].rarity == "Rare"


def test_fill_empty_item_sockets_fills_corrupted_2sock_weapon_without_touching_others() -> None:
    """Under-filled 0/2 corrupted rare Weapon1 is filled to 2/2 while leaving all other slots' runes intact."""
    spec = specs.MAA_SWORD_SPEC
    st, _g, _ns, arch = _make_seed(spec, "Late")
    st = copy.copy(st)
    w_base = cat.legal_weapon_bases(spec.allowed_weapon_classes, st.stage.char_lv, stage=st.stage)[0].base_name
    corrupted_w1 = opt._build_stage_rare_item(
        "Weapon1",
        w_base,
        st.stage,
        arch,
        augments=(),
        weapon_style="phys_crit",
    )
    corrupted_w1 = copy.copy(corrupted_w1)
    corrupted_w1.corrupted = True
    corrupted_w1.augments = []
    cat.finalize_unified_item(corrupted_w1)

    st.items = dict(st.items)
    st.items["Weapon1"] = corrupted_w1
    st.items.pop("Offhand1", None)
    # Record a sentinel rune configuration on BodyArmour1 to confirm other slots are untouched.
    other_augs_before = {sl: list(it.augments) for sl, it in st.items.items() if sl != "Weapon1"}

    res_before = sim.evaluate_build_state(st)
    out_st, out_res, changed = opt._fill_empty_item_sockets(st, res_before)

    assert changed is True
    assert len(out_st.items["Weapon1"].augments) == 2, (
        f"Expected 0/2 corrupted rare Weapon1 filled to 2/2, got {out_st.items['Weapon1'].augments}"
    )
    assert out_res.legal or not res_before.legal
    other_augs_after = {sl: list(it.augments) for sl, it in out_st.items.items() if sl != "Weapon1"}
    assert other_augs_after == other_augs_before


def test_sim_enforces_ws1_movement_speed_floor_when_boots_equipped() -> None:
    """Late/Chase states with Boots1 equipped fail legality below +20% WS1 MS and pass at >= +20%."""
    spec = specs.MONK_DAGGER_SPEC
    st, _g, _ns, arch = _make_seed(spec, "Chase")
    st = copy.copy(st)
    # Build a clean Dagger + Boots1 state using a real low-MS boot (no MS affix) vs normal 35% MS boot.
    boots_base = cat.get_base_def("Daggerfoot Shoes")
    low_ms_boots = im.LiteralItem(
        slot="Boots1",
        rarity="Rare",
        name="Slow Boots",
        base_name=boots_base.base_name,
        ilvl=st.stage.ilvl_cap,
        quality=20,
        affixes=[],
        augments=[],
    )
    cat.finalize_unified_item(low_ms_boots, base_def=boots_base)
    st_slow = copy.copy(st)
    st_slow.items = {**st.items, "Boots1": low_ms_boots}
    r_slow = sim.evaluate_build_state(st_slow)
    assert r_slow.ws1_stats.move_speed_pct < 20.0
    assert any("movement speed" in v.lower() and "+20% floor" in v for v in r_slow.violations)
    assert not r_slow.legal

    fast_boots = opt._build_stage_rare_item("Boots1", boots_base.base_name, st.stage, arch)
    st_fast = copy.copy(st)
    st_fast.items = {**st.items, "Boots1": fast_boots}
    r_fast = sim.evaluate_build_state(st_fast)
    assert r_fast.ws1_stats.move_speed_pct >= 20.0
    assert not any("movement speed" in v.lower() for v in r_fast.violations)


def test_optimize_gear_beam_mana_support_corepair(monkeypatch: pytest.MonkeyPatch) -> None:
    """_optimize_gear_beam co-repairs Clear/Expedition mana unsustainable with Efficiency II/I/Inspiration."""
    spec = specs.MAA_SWORD_SPEC
    st, _g, _ns, _arch = _make_seed(spec, "Chase")
    st = copy.copy(st)
    st.skills = (
        sim.EquippedSkill("Worldcutter", ("Close Combat II", "Heft"), 20, 20, frozenset({2}), "boss", True, False),
        sim.EquippedSkill(
            "Eviscerate",
            ("Heavy Swing", "Heft", "Close Combat II", "Brutality II", "Impale"),
            20,
            20,
            frozenset({1}),
            "clear",
            True,
            False,
        ),
    )
    real_eval = sim.evaluate_build_state
    base_res = real_eval(st)
    saw_mana_support = {"ok": False}

    def _fake_eval(cand: sim.BuildState, **_kw: Any) -> sim.SimResult:
        clr = sim._select_primary_skill(cand, "clear", 1)
        if clr is not None and any(s in clr.supports for s in ("Efficiency II", "Efficiency I", "Inspiration")):
            saw_mana_support["ok"] = True
            return replace(base_res, legal=True, violations=(), objective=14.5)
        return replace(
            base_res,
            legal=False,
            violations=("Clear mana unsustainable", "Expedition mana unsustainable"),
            objective=10.0,
        )

    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval)
    monkeypatch.setattr(opt, "_run_universal_free_gear_search", lambda s, r, *_a, **_kw: (s, r))
    cfg = replace(opt.OptimizerConfig.fast(), max_workers=1, beam_rounds=1)
    out_st, out_res, _out_arch = opt._optimize_gear_beam(st, cfg)
    assert saw_mana_support["ok"] is True
    assert out_res.legal is True
    clr_out = sim._select_primary_skill(out_st, "clear", 1)
    assert clr_out is not None
    assert any(s in clr_out.supports for s in ("Efficiency II", "Efficiency I", "Inspiration"))
