"""Wave 18 tests for optimizer, export, and audit fixes (v17bug-09, 17, 18, 19, 20)."""

from __future__ import annotations

import copy
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import exact_polish as ep
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.unified import audit, sim
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec, get_build_spec


def _mk_stage(
    *,
    name: str = "Late",
    tier: str = "late",
    stage_num: int = 9,
    budget_cap_div: float | None = 40.0,
) -> StageSpec:
    return StageSpec(
        stage_num=stage_num,
        name=name,
        tier=tier,  # type: ignore[arg-type]
        char_lv=85 if tier in ("late", "chase") else 30,
        passive_budget=90 if tier in ("late", "chase") else 30,
        asc_pts=6 if tier in ("late", "chase") else 0,
        ilvl_cap=82 if tier in ("late", "chase") else 40,
        max_support_tier=3,
        allow_lineage=tier in ("late", "chase"),
        max_links=5 if tier in ("late", "chase") else 3,
        budget_cap_div=budget_cap_div,
        require_ele_res_cap=tier in ("late", "chase"),
        min_pob_ehp=0.0,
        max_respec_from_prev=None,
    )


def _mk_spec(locale: str = "en") -> BuildSpec:
    return BuildSpec(
        build_id="test_v18",
        display_name="Test Build",
        class_name="Duelist",
        tree_root="44683",
        allowed_ascendancies=("Duelist1",),
        allowed_weapon_classes=("One Hand Swords",),
        dual_wield_allowed=False,
        default_armour_archetypes=("str",),
        locale=locale,  # type: ignore[arg-type]
        results_path=Path("/tmp/test_v18_results.json"),
        build_dir=Path("/tmp/test_v18_build"),
    )


def _mk_item(
    slot: str,
    name: str,
    base_name: str,
    *,
    rarity: str = "Unique",
    unique_lines: tuple[str, ...] = (),
    affixes: list[im.ValidatedAffix] | None = None,
    corrupted: bool = False,
    is_corrupted: bool = False,
    is_sanctified: bool = False,
    corrupted_implicit_lines: tuple[str, ...] = (),
) -> im.LiteralItem:
    return im.LiteralItem(
        slot=slot,
        rarity=rarity,  # type: ignore[arg-type]
        name=name,
        base_name=base_name,
        ilvl=80,
        quality=0,
        affixes=list(affixes or []),
        unique_lines=list(unique_lines),
        augments=[],
        computed_local={},
        computed_global={},
        corrupted=corrupted,
        corrupted_implicit_lines=corrupted_implicit_lines,
        is_corrupted=is_corrupted,
        is_sanctified=is_sanctified,
    )


def test_deserialize_literal_item_null_corrupted_implicits() -> None:
    data = {
        "slot": "BodyArmour1",
        "rarity": "Rare",
        "name": "NullTest",
        "base_name": "Sleek Jacket",
        "ilvl": 80,
        "affixes": [],
        "corrupted_implicit_lines": None,
    }
    it = opt.deserialize_literal_item(data)
    assert it.corrupted_implicit_lines == ()


def test_item_content_key_tracks_corruption_and_affix_flags() -> None:
    aff_plain = im.ValidatedAffix("t", "m", "P", 70, ("F",), (10.0,), "+10 to maximum Life", 1)
    aff_des = im.ValidatedAffix("t", "m", "P", 70, ("F",), (10.0,), "+10 to maximum Life", 1, is_desecrated=True)
    aff_ess = im.ValidatedAffix("t", "m", "P", 70, ("F",), (10.0,), "+10 to maximum Life", 1, is_essence=True)

    base = _mk_item("BodyArmour1", "A", "Sleek Jacket", rarity="Rare", affixes=[aff_plain])
    k_base = opt._item_content_key(base)
    assert (
        opt._item_content_key(_mk_item("BodyArmour1", "A", "Sleek Jacket", rarity="Rare", affixes=[aff_des])) != k_base
    )
    assert (
        opt._item_content_key(_mk_item("BodyArmour1", "A", "Sleek Jacket", rarity="Rare", affixes=[aff_ess])) != k_base
    )
    assert (
        opt._item_content_key(
            _mk_item("BodyArmour1", "A", "Sleek Jacket", rarity="Rare", affixes=[aff_plain], is_corrupted=True)
        )
        != k_base
    )
    assert (
        opt._item_content_key(
            _mk_item("BodyArmour1", "A", "Sleek Jacket", rarity="Rare", affixes=[aff_plain], is_sanctified=True)
        )
        != k_base
    )
    assert (
        opt._item_content_key(
            _mk_item(
                "BodyArmour1",
                "A",
                "Sleek Jacket",
                rarity="Rare",
                affixes=[aff_plain],
                corrupted_implicit_lines=("+1 to Level of all Skill Gems",),
            )
        )
        != k_base
    )


def test_whole_build_cost_fast_paths_uncapped_chase(monkeypatch: Any) -> None:
    def _boom(*_a: Any, **_kw: Any) -> None:
        raise AssertionError("estimate_build_total_cost_div must not be called for uncapped Chase")

    monkeypatch.setattr(econ, "estimate_build_total_cost_div", _boom)
    st = SimpleNamespace(stage=_mk_stage(name="Chase", tier="chase", stage_num=10, budget_cap_div=None))
    ok, tot, bd = opt._whole_build_cost_within_budget(st)  # type: ignore[arg-type]
    assert (ok, tot, bd) == (True, 0.0, None)


def test_lineage_price_within_budget_fail_closed_and_remaining_cap(monkeypatch: Any) -> None:
    st = _mk_stage(tier="late", budget_cap_div=40.0)

    def _raise(*_a: Any, **_kw: Any) -> float:
        raise ValueError("bad lineage price")

    monkeypatch.setattr(econ, "estimate_lineage_supports_cost_div", _raise)
    assert opt._lineage_price_within_budget("Fake Lineage", st) is False

    monkeypatch.setattr(econ, "estimate_lineage_supports_cost_div", lambda *_a, **_kw: 10.0)
    assert opt._lineage_price_within_budget("Mid Lineage", st, remaining_budget_div=15.0) is True
    assert opt._lineage_price_within_budget("Mid Lineage", st, remaining_budget_div=5.0) is False


def test_is_illegal_pair_items_slot_restrictions_and_bow_quiver() -> None:
    # 1) The Bringer of Rain + BodyArmour1
    bor = _mk_item("Helm1", "The Bringer of Rain", "Imperial Greathelm", unique_lines=("Can't use Body Armour",))
    body = _mk_item("BodyArmour1", "Rare Chest", "Sleek Jacket", rarity="Rare")
    assert opt._is_illegal_pair_items({"Helm1": bor, "BodyArmour1": body}) is True
    assert opt._is_illegal_pair_items({"Helm1": bor}) is False

    # 2) Thief's Torment + Ring2
    tt = _mk_item("Ring1", "Thief's Torment", "Prismatic Ring", unique_lines=("Can't use other Rings",))
    r2 = _mk_item("Ring2", "Other Ring", "Prismatic Ring", rarity="Rare")
    assert opt._is_illegal_pair_items({"Ring1": tt, "Ring2": r2}) is True
    assert opt._is_illegal_pair_items({"Ring1": tt}) is False

    # 3) Bow/non-Bow + Quiver pairing (WS1 & WS2)
    bow_base = next(b.base_name for b in cat.all_base_items().values() if b.item_class == "Bows")
    quiver_base = next(b.base_name for b in cat.all_base_items().values() if b.item_class == "Quivers")
    sword_base = next(b.base_name for b in cat.all_base_items().values() if b.item_class == "One Hand Swords")
    shield_base = next(b.base_name for b in cat.all_base_items().values() if b.item_class == "Shields")

    bow = _mk_item("Weapon1", "Bow", bow_base, rarity="Rare")
    quiver = _mk_item("Offhand1", "Quiver", quiver_base, rarity="Rare")
    sword = _mk_item("Weapon1", "Sword", sword_base, rarity="Rare")
    shield = _mk_item("Offhand1", "Shield", shield_base, rarity="Rare")

    assert opt._is_illegal_pair_items({"Weapon1": bow, "Offhand1": quiver}) is False
    assert opt._is_illegal_pair_items({"Weapon1": bow, "Offhand1": shield}) is True
    assert opt._is_illegal_pair_items({"Weapon1": sword, "Offhand1": quiver}) is True
    assert opt._is_illegal_pair_items({"Offhand1": quiver}) is True
    assert opt._is_illegal_pair_items({"Weapon2": sword, "Offhand2": quiver}) is True
    assert opt._is_illegal_pair_items({"Weapon2": bow, "Offhand2": shield}) is True


def test_fork_batch_restores_global_eval_fn() -> None:
    sentinel = lambda x: x + 1
    opt._FORK_EVAL_FN = sentinel
    with opt._ForkBatch(lambda x: x * 2, max_workers=2, min_batch=1) as fb:
        out = fb.map([(3,), (4,)])
        assert out == [6, 8]
    assert opt._FORK_EVAL_FN is sentinel


def test_full_mode_universal_free_gear_search_no_nameerror_and_parallel() -> None:
    spec = get_build_spec("monk_dagger")
    stage = spec.stage("late")
    cfg = opt.OptimizerConfig(mode="full", max_workers=2, stage_time_budget_s=15.0)
    st, _graph, _ns, _arch = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    res = sim.evaluate_build_state(st)
    # Must execute full-mode Phase A/B/C1/C2 (including _eval_slot_item_parallel returning tot_div) without NameError.
    out_st, out_res = opt._run_universal_free_gear_search(st, res, cfg)
    assert out_st is not None
    assert out_res is not None


def test_optimize_jewels_and_anoint_do_not_worsen_over_budget(monkeypatch: Any) -> None:
    spec = get_build_spec("monk_dagger")
    stage = spec.stage("late")
    st, _graph, ns, _arch = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())

    # Fake _whole_build_cost_within_budget: baseline costs 100 Div (over cap), any modified state costs 120 Div.
    base_anoint = st.anoint_node
    base_jewels = dict(st.jewels)

    def _fake_budget(cand_st: sim.BuildState, _stage: Any = None) -> tuple[bool, float, Any]:
        if cand_st.anoint_node != base_anoint or dict(cand_st.jewels) != base_jewels:
            return (False, 120.0, None)
        return (False, 100.0, None)

    monkeypatch.setattr(opt, "_whole_build_cost_within_budget", _fake_budget)

    # Force sim.evaluate_build_state to report higher objective for altered states so only the budget guard blocks them.
    orig_eval = sim.evaluate_build_state

    def _fake_eval(cand_st: sim.BuildState, *a: Any, **kw: Any) -> sim.SimResult:
        r = orig_eval(cand_st, *a, **kw)
        if cand_st.anoint_node != base_anoint or dict(cand_st.jewels) != base_jewels:
            r = copy.copy(r)
            r.objective = r.objective + 100.0
            r.legal = True
            r.violations = ()
        return r

    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval)

    cfg = opt.OptimizerConfig(mode="fast", max_workers=1)
    st_an, _ = opt._optimize_anoint(st, cfg, ns)
    assert st_an.anoint_node == base_anoint

    if st.jewels:
        st_jw, _ = opt._optimize_jewels(st, cfg)
        assert dict(st_jw.jewels) == base_jewels


def test_audit_special_affix_indices_slot_pairing_unsupported_base_and_lineage(monkeypatch: Any) -> None:
    spec = _mk_spec()
    stage = _mk_stage(tier="early", stage_num=7, budget_cap_div=5.0)
    captured_special_idxs: list[list[int]] = []
    orig_validate_rare = rp.validate_rare_item_policy

    def _spy_validate_rare(*a: Any, **kw: Any) -> list[str]:
        captured_special_idxs.append(list(kw.get("special_affix_indices", ())))
        return orig_validate_rare(*a, **kw)

    monkeypatch.setattr(rp, "validate_rare_item_policy", _spy_validate_rare)

    aff0 = im.ValidatedAffix("t", "m0", "P", 40, ("F0",), (20.0,), "+20 to maximum Life", 1, is_desecrated=False)
    aff1 = im.ValidatedAffix("t", "m1", "S", 40, ("F1",), (10.0,), "+10% to Fire Resistance", 1, is_desecrated=True)
    aff2 = im.ValidatedAffix("t", "m2", "S", 40, ("F2",), (10.0,), "+10% to Cold Resistance", 1, is_essence=True)
    rare_body = _mk_item("BodyArmour1", "Rare Chest", "Sleek Jacket", rarity="Rare", affixes=[aff0, aff1, aff2])
    bor = _mk_item("Helm1", "The Bringer of Rain", "Imperial Greathelm", unique_lines=("Can't use Body Armour",))
    tt = _mk_item("Ring1", "Thief's Torment", "Prismatic Ring", unique_lines=("Can't use other Rings",))
    r2 = _mk_item("Ring2", "Plain Ring", "Prismatic Ring", rarity="Rare")
    bad_base_name = next(iter(cat.POB2_UNSUPPORTED_BASES))
    unsup_am = _mk_item("Amulet1", "Bad Base", bad_base_name, rarity="Rare")

    st = sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id="",
        asc_nodes=(),
        shared_nodes=(),
        ws1_nodes=(),
        ws2_nodes=(),
        travel_map={},
        anoint_node=None,
        jewels={},
        items={
            "BodyArmour1": rare_body,
            "Helm1": bor,
            "Ring1": tt,
            "Ring2": r2,
            "Amulet1": unsup_am,
        },
        skills=(),
    )
    findings: list[audit.AuditFinding] = []
    stub_sim = SimpleNamespace(
        legal=True,
        violations=(),
        skill_slots_used=0,
        skill_slots_max=10,
        spirit_ledger=SimpleNamespace(is_legal=True, unreserved_spirit=0.0, total_reserved=0.0, total_capacity=0.0),
        spirit_ws2=SimpleNamespace(is_legal=True, unreserved_spirit=0.0, total_reserved=0.0, total_capacity=0.0),
        boss=SimpleNamespace(dps=100.0, mana_ok=True, life_ok=True, self_drain_ok=True),
        clear=SimpleNamespace(dps=100.0, mana_ok=True, life_ok=True, self_drain_ok=True),
        expedition=SimpleNamespace(dps=100.0, mana_ok=True, life_ok=True, self_drain_ok=True),
        ws1_stats=SimpleNamespace(strength=100, dexterity=100, intelligence=100),
        ws2_stats=SimpleNamespace(strength=100, dexterity=100, intelligence=100),
    )
    sr = opt.UnifiedStageResult(stage.stage_num, stage.name, st, stub_sim)  # type: ignore[arg-type]
    audit._audit_pillar_1_legality(sr, stub_sim, findings)  # type: ignore[arg-type]

    assert [1, 2] in captured_special_idxs
    codes = [f.code for f in findings]
    assert "ILLEGAL_UNIQUE_SLOT_PAIRING" in codes
    assert sum(1 for f in findings if f.code == "ILLEGAL_UNIQUE_SLOT_PAIRING") >= 2
    assert "POB2_UNSUPPORTED_BASE" in codes

    # Unmodeled Lineage support must still run tier/duplicate/family checks (no early continue!)
    orig_get_sup = cat.get_support_effect

    def _raise_for_unmodeled(sn: str) -> Any:
        if sn == "Ahn's Citadel":
            raise ValueError("unmodeled in test")
        return orig_get_sup(sn)

    monkeypatch.setattr(cat, "get_support_effect", _raise_for_unmodeled)
    st_lin = copy.copy(st)
    st_lin.skills = (
        sim.EquippedSkill(
            "SkillA", ("Ahn's Citadel", "Vorana's Siege", "Concentrated Area"), 10, 0, frozenset({1}), "boss", True
        ),
        sim.EquippedSkill("SkillB", ("Ahn's Citadel",), 10, 0, frozenset({2}), "clear", True),
    )
    lin_findings: list[audit.AuditFinding] = []
    audit._audit_lineage_supports(st_lin, stage.name, lin_findings, stage=stage)
    lin_codes = {f.code for f in lin_findings}
    assert "UNMODELED_LINEAGE_SUPPORT" in lin_codes
    assert "LINEAGE_TIER_VIOLATION" in lin_codes
    assert "DUPLICATE_LIMIT1_LINEAGE" in lin_codes
    assert "LINEAGE_FAMILY_CONFLICT" in lin_codes


def test_export_negative_roll_templates_and_tooltip_dedup() -> None:
    loc_direct = exp._loc_mod_line("-20 to maximum Life", "zh_TW")
    assert "+-" not in loc_direct
    assert "maximum Life" not in loc_direct
    assert "-20" in loc_direct

    loc_range = exp._loc_mod_line("(-20-20) to maximum Life", "zh_TW")
    assert "+-" not in loc_range
    assert "maximum Life" not in loc_range
    assert "(-20-20)" in loc_range

    loc_em_range = exp._loc_mod_line("(-20—-10) to maximum Life", "zh_TW")
    assert "+-" not in loc_em_range
    assert "maximum Life" not in loc_em_range
    assert "(-20—-10)" in loc_em_range

    aff_des = im.ValidatedAffix("des", "m", "P", 75, ("F",), (25.0,), "+25 to maximum Life", 1, is_desecrated=True)
    it = _mk_item(
        "BodyArmour1",
        "Corrupted Chest",
        "Sleek Jacket",
        rarity="Rare",
        affixes=[aff_des],
        unique_lines=("Corrupted", "Corrupted"),
        corrupted=True,
        is_corrupted=True,
        is_sanctified=True,
        corrupted_implicit_lines=("+1 to Level of all Skill Gems",),
    )
    tip_zh = exp._item_slot_tooltip(it, "zh_TW")
    assert tip_zh.count("已汙染") == 1
    assert tip_zh.count("已聖化") == 1
    assert "{瀆神}" in tip_zh
    assert "{desecrated}" not in tip_zh
    assert "技能寶石" in tip_zh or "+1" in tip_zh

    tip_en = exp._item_slot_tooltip(it, "en")
    assert tip_en.splitlines().count("Corrupted") == 1
    assert tip_en.splitlines().count("Sanctified") == 1
    assert "{desecrated}+25 to maximum Life" in tip_en
    assert "+1 to Level of all Skill Gems" in tip_en


def test_secondary_skill_supports_blocks_diallas_desire_on_late_40_div(monkeypatch: Any) -> None:
    spec = get_build_spec("monk_dagger")
    stage = spec.stage("late")
    assert stage.budget_cap_div == 40.0
    st, _graph, _ns, _arch = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    elig = opt._eligible_stage_skills(spec, stage, st.ascendancy_id, st.asc_nodes)
    herald = next(s for s in elig if s.is_herald)
    st = copy.copy(st)
    st.skills = (sim.EquippedSkill(herald.name, (), 18, 0, frozenset({1, 2}), "herald", True),)

    orig_legal = opt.sks.datamined_legal_supports

    def _with_dialla(*a: Any, **kw: Any) -> list[str]:
        pool = kw.get("candidate_pool")
        out = list(orig_legal(*a, **kw))
        if pool is not None and "Dialla's Desire" in pool and "Dialla's Desire" not in out:
            out.append("Dialla's Desire")
        return out

    orig_eval = sim.evaluate_build_state

    def _favor_dialla(cand_st: sim.BuildState, *a: Any, **kw: Any) -> sim.SimResult:
        r = orig_eval(cand_st, *a, **kw)
        if any("Dialla's Desire" in eq.supports for eq in cand_st.skills):
            r = copy.copy(r)
            r.objective = float(r.objective) + 500.0
            r.legal = True
            r.violations = ()
        return r

    monkeypatch.setattr(opt.sks, "datamined_legal_supports", _with_dialla)
    monkeypatch.setattr(sim, "evaluate_build_state", _favor_dialla)

    out_st, _out_res = opt._optimize_secondary_skill_supports(st, opt.OptimizerConfig.fast())
    assert all("Dialla's Desire" not in eq.supports for eq in out_st.skills)


def test_repair_whole_build_budget_strips_diallas_desire_past_deadline() -> None:
    spec = get_build_spec("monk_dagger")
    stage = spec.stage("late")
    assert stage.budget_cap_div == 40.0
    st, _graph, _ns, _arch = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    elig = opt._eligible_stage_skills(spec, stage, st.ascendancy_id, st.asc_nodes)
    prim = next(s for s in elig if s.is_attack and not s.is_persistent and not s.is_warcry)
    st_over = copy.copy(st)
    st_over.skills = (sim.EquippedSkill(prim.name, ("Dialla's Desire",), 18, 0, frozenset({1, 2}), "boss", True),)
    ok_before, tot_before, _ = opt._whole_build_cost_within_budget(st_over, stage)
    assert ok_before is False

    res_over = sim.evaluate_build_state(st_over)
    rep_st, _rep_res = opt._repair_whole_build_budget(
        st_over,
        res_over,
        opt.OptimizerConfig.fast(),
        deadline=time.perf_counter() - 10.0,
    )
    assert all("Dialla's Desire" not in eq.supports for eq in rep_st.skills)
    _, tot_after, _ = opt._whole_build_cost_within_budget(rep_st, stage)
    assert tot_after < tot_before


def test_shortest_path_hops_duelist_and_monk_to_ci() -> None:
    maa_spec = get_build_spec("maa_sword")
    monk_spec = get_build_spec("monk_dagger")
    _, maa_graph, _, _ = opt._make_seed_state(maa_spec, maa_spec.stage("late"), None, opt.OptimizerConfig.fast())
    _, monk_graph, _, _ = opt._make_seed_state(monk_spec, monk_spec.stage("late"), None, opt.OptimizerConfig.fast())

    assert opt._shortest_path_hops(maa_graph, "50986", "56349") == 30
    assert opt._shortest_path_hops(monk_graph, "44683", "56349") == 16
    assert opt._shortest_path_hops(monk_graph, "44683", "44683") == 0


def test_fill_unspent_passives_fills_budget_minus_one_cleanly() -> None:
    spec = get_build_spec("monk_dagger")
    stage = spec.stage("late")
    st, graph, ns, _arch = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    eff_budget = max(0, opt._eff_passive_budget(stage, st.asc_nodes, graph))
    # Build a full-budget connected tree first (seed state starts empty), then drop one leaf node to hit budget - 1.
    forb = (
        set(opt.scoring.BANNED_PLAYFEEL_KEYSTONES)
        | set(opt.dead_archetype_node_ids(spec, st.skills, items=st.items))
        | set(st.ws1_nodes)
        | set(st.ws2_nodes)
        | set(st.ws3_nodes)
        | {str(n) for n in st.disconnected_nodes}
    )
    ws_max = max(len(st.ws1_nodes), len(st.ws2_nodes), len(st.ws3_nodes))
    full_sh = tuple(
        opt._enforce_clean_hygiene(
            list(st.shared_nodes),
            graph,
            spec.tree_root,
            max(0, eff_budget - len(st.disconnected_nodes) - ws_max),
            opt._node_weights_fallback(ns),
            forbidden_nodes=forb,
        )
    )
    assert len(full_sh) + len(st.disconnected_nodes) + ws_max == eff_budget
    req_s = {str(s) for s in st.jewels} | {str(spec.tree_root)}
    removable = [
        n
        for n in full_sh
        if n not in req_s and opt.prog.verify_connected(set(full_sh) - {n}, spec.tree_root, graph.adj)
    ]
    assert removable
    under = copy.copy(st)
    under.shared_nodes = tuple(n for n in full_sh if n != removable[-1])
    under.jewels = opt._sync_socket_jewels(under)
    under.travel_map = opt._plan_travel_map_for_state(
        under, attr_safety_margin=opt.OptimizerConfig.fast().attr_safety_margin
    )
    ws_max_under = max(len(under.ws1_nodes), len(under.ws2_nodes), len(under.ws3_nodes))
    assert len(under.shared_nodes) + len(under.disconnected_nodes) + ws_max_under == eff_budget - 1
    under_res = sim.evaluate_build_state(under)

    filled_st, filled_res, changed = opt._fill_unspent_passives(
        under, under_res, graph, ns, opt.OptimizerConfig.fast(), prev_result=None
    )
    assert changed is True
    ws_max_after = max(len(filled_st.ws1_nodes), len(filled_st.ws2_nodes), len(filled_st.ws3_nodes))
    assert len(filled_st.shared_nodes) + len(filled_st.disconnected_nodes) + ws_max_after == eff_budget
    assert filled_res.legal or not under_res.legal
    assert opt.prog.verify_connected(set(filled_st.shared_nodes), spec.tree_root, graph.adj)


def test_repair_item_rarity_reaches_chase_100_pct_floor() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    res_path = repo_root / "builds" / "unified_maa_sword_zh_tw" / "maa_sword_unified_results.json"
    ubr = opt.UnifiedBuildResults.load_json(res_path)
    st = copy.deepcopy(ubr.stage("chase").state)
    r0 = sim.evaluate_build_state(st)
    # If a later rebuild already pushed Chase >= 100% IIR, strip excess rarity affixes/augs down below 100%
    # so this remains a genuine low-IIR -> >=100% repair regression test.
    if r0.equip_item_rarity_pct >= 100.0:
        for slot in ("Amulet1", "Ring1", "Ring2", "Helm1", "Gloves1"):
            it = st.items.get(slot)
            if it is None or it.rarity != "Rare":
                continue
            c_it = copy.copy(it)
            c_it.affixes = [a for a in it.affixes if "rarity" not in a.text.lower()]
            cat.finalize_unified_item(c_it)
            st.items[slot] = c_it
        r0 = sim.evaluate_build_state(st)
    assert r0.equip_item_rarity_pct < 100.0
    assert all("item rarity" in v.lower() for v in r0.violations)

    cfg = opt.OptimizerConfig.full(max_workers=2, use_live_pob_feedback=False)
    rep_st, rep_res = opt._repair_item_rarity(st, r0, cfg)
    assert rep_res.equip_item_rarity_pct >= 100.0
    assert rep_res.legal is True
    assert rep_st.stage.name == "Chase"


def test_campaign_act1_full_mode_certifies_audit_complete() -> None:
    spec = get_build_spec("maa_sword")
    cfg = opt.OptimizerConfig.full(max_workers=2, stage_time_budget_s=90.0, use_live_pob_feedback=False)
    sr = opt.optimize_stage(spec, spec.stage(1), config=cfg)
    assert sr.optimality_audit is not None
    assert sr.optimality_audit.passive_audit_complete is True
    assert sr.optimality_audit.support_audit_complete is True


def test_polish_and_certify_blocks_zero_notable_attr_with_empty_ws(monkeypatch: Any) -> None:
    spec = get_build_spec("monk_dagger")
    stage = spec.stage("late")
    st, graph, ns, _ = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    root = spec.tree_root
    forb = set(opt.scoring.BANNED_PLAYFEEL_KEYSTONES)
    sh = opt._enforce_clean_hygiene([], graph, root, 35, opt._node_weights_fallback(ns), forbidden_nodes=forb)
    sh_set = set(sh)
    assert ta.audit_attribute_node_hygiene(sh_set, graph.adj, graph.eff_nodes, root=root).is_clean

    rem = [u for u in sh if prog.verify_connected(sh_set - {u}, root, graph.adj)]
    adds = sorted(
        {
            nb
            for x in sh_set | {root}
            for nb in graph.adj.get(x, ())
            if nb not in sh_set and nb != root and nb not in forb and not ta.is_attribute_node(nb, graph.eff_nodes)
        }
    )
    pair: tuple[str, str, str, str] | None = None
    for i, u1 in enumerate(rem):
        for u2 in rem[i + 1 :]:
            if not prog.verify_connected(sh_set - {u1, u2}, root, graph.adj):
                continue
            base_rem = (sh_set - {u1, u2}) | {root}
            vs = [v for v in adds if any(nb in base_rem for nb in graph.adj.get(v, ()))]
            for v1 in vs[:5]:
                if not ta.audit_attribute_node_hygiene(
                    (sh_set - {u1}) | {v1}, graph.adj, graph.eff_nodes, root=root
                ).is_clean:
                    continue
                for v2 in vs[:5]:
                    if v2 == v1:
                        continue
                    if not ta.audit_attribute_node_hygiene(
                        (sh_set - {u2}) | {v2}, graph.adj, graph.eff_nodes, root=root
                    ).is_clean:
                        continue
                    hb = ta.audit_attribute_node_hygiene(
                        (sh_set - {u1, u2}) | {v1, v2}, graph.adj, graph.eff_nodes, root=root
                    )
                    if not hb.is_clean and hb.zero_notable_sub_attrs:
                        pair = (u1, v1, u2, v2)
                        break
                if pair is not None:
                    break
            if pair is not None:
                break
        if pair is not None:
            break
    assert pair is not None
    u1, v1, u2, v2 = pair

    st_test = copy.copy(st)
    st_test.shared_nodes = tuple(sh)
    st_test.ws1_nodes = ()
    st_test.ws2_nodes = ()
    st_test.jewels = opt._sync_socket_jewels(st_test)
    st_test.travel_map = opt._plan_travel_map_for_state(
        st_test, attr_safety_margin=opt.OptimizerConfig.fast().attr_safety_margin
    )

    orig_eval = sim.evaluate_build_state

    def _favor_swaps(cand_st: sim.BuildState, *a: Any, **kw: Any) -> sim.SimResult:
        r = orig_eval(cand_st, *a, **kw)
        r = copy.copy(r)
        bonus = (10.0 if v1 in cand_st.shared_nodes else 0.0) + (10.0 if v2 in cand_st.shared_nodes else 0.0)
        r.objective = float(r.objective) + bonus
        r.legal = True
        r.violations = ()
        return r

    def _noop_polish(
        nodes: list[str],
        bars: dict[str, tuple[str, ...]],
        _g: Any,
        _r: str,
        eval_fn: Any,
        **_kw: Any,
    ) -> ep.StagePolishResult:
        out = eval_fn(list(nodes), [], [], dict(bars), {})
        assert out is not None
        return ep.StagePolishResult(
            nodes=list(nodes),
            ws1_nodes=[],
            ws2_nodes=[],
            skill_bars=dict(bars),
            discrete_choices={},
            score=float(out[0]),
            meta=out[1],
            cycles=0,
            converged=True,
        )

    audit_calls = [0]

    def _fake_audit(stage_name: str, _nodes: Any, _bars: Any, *_a: Any, **_kw: Any) -> ep.StageOptimalityAudit:
        audit_calls[0] += 1
        # Trigger the batch disjoint swap loop (_conv_fast): each swap is individually clean,
        # but applying both creates a zero_notable_sub_attrs node when ws1/ws2 are empty.
        swaps = [(u1, v1, 10.0), (u2, v2, 10.0)] if audit_calls[0] == 1 else []
        return ep.StageOptimalityAudit(
            stage_name,
            0.0,
            0,
            0,
            0,
            0,
            passive_audit_complete=True,
            support_audit_complete=True,
            improving_passive_swaps=swaps,
        )

    monkeypatch.setattr(sim, "evaluate_build_state", _favor_swaps)
    monkeypatch.setattr(ep, "polish_stage_to_fixed_point", _noop_polish)
    monkeypatch.setattr(ep, "audit_stage_optimality", _fake_audit)

    cfg = opt.OptimizerConfig.full(max_workers=1, use_live_pob_feedback=False)
    out_st, _out_res, _out_aud = opt._polish_and_certify_stage(st_test, graph, ns, cfg)

    assert out_st.ws1_nodes == ()
    assert out_st.ws2_nodes == ()
    assert v1 in out_st.shared_nodes
    assert v2 not in out_st.shared_nodes
    hyg_out = ta.audit_attribute_node_hygiene(set(out_st.shared_nodes), graph.adj, graph.eff_nodes, root=root)
    assert hyg_out.is_clean is True
    assert hyg_out.zero_notable_sub_attrs == ()
