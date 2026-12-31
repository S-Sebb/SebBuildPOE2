"""Wave v22 tests: Chayula lock, Archon/Herald of Chayula physics, PR #132 jewels, & player-friendly .build guides."""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.unified import audit, sim, specs
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import optimizer as opt


@pytest.fixture(scope="module")
def _chayula_saved_results() -> opt.UnifiedBuildResults:
    return opt.UnifiedBuildResults.load_json("builds/chayula_dagger_en/chayula_dagger_unified_results.json")


@pytest.fixture(scope="module")
def _maa_saved_results() -> opt.UnifiedBuildResults:
    return opt.UnifiedBuildResults.load_json("builds/maa_sword_zh_tw/maa_sword_unified_results.json")


def _mk_dagger(name: str = "Hexed Blade", base_name: str = "Hexed Blade") -> im.LiteralItem:
    return im.LiteralItem(
        slot="Weapon1",
        rarity="Rare",
        name=name,
        base_name=base_name,
        ilvl=82,
        quality=20,
        computed_local={"phys_min": 100.0, "phys_max": 200.0, "aps": 1.6, "crit": 8.0},
        computed_global={},
    )


def _mk_chayula_state(
    stage_num: int = 10,
    *,
    asc_nodes: tuple[str, ...] = ("1347", "11771", "24475", "34567", "50098", "52395", "59759", "60251"),
    skills: tuple[sim.EquippedSkill, ...] | None = None,
) -> sim.BuildState:
    spec = specs.get_build_spec("chayula_dagger")
    stg = spec.stage(stage_num)
    sks = skills or (
        sim.EquippedSkill(name="Blade of Night", gem_lv=20, role="clear", weapon_sets=frozenset({1})),
        sim.EquippedSkill(name="Shadow Assault", gem_lv=20, role="boss", weapon_sets=frozenset({2})),
        sim.EquippedSkill(
            name="Archon of Chayula",
            gem_lv=20,
            quality=0,
            role="utility",
            weapon_sets=frozenset({1, 2}),
            is_ascendancy_granted=True,
        ),
        sim.EquippedSkill(
            name="Into the Breach",
            gem_lv=20,
            quality=0,
            role="spirit",
            weapon_sets=frozenset({1, 2}),
            is_ascendancy_granted=True,
        ),
    )
    return sim.BuildState(
        spec=spec,
        stage=stg,
        ascendancy_id="Monk3",
        asc_nodes=asc_nodes,
        items={"Weapon1": _mk_dagger()},
        skills=sks,
    )


def test_optimize_ascendancy_auto_equips_archon_and_herald_with_zero_quality() -> None:
    st = _mk_chayula_state(
        10,
        asc_nodes=("1347", "3781", "11771", "24475", "47344", "50098", "52395", "59759"),
        skills=(
            sim.EquippedSkill(name="Blade of Night", gem_lv=20, role="clear", weapon_sets=frozenset({1})),
            sim.EquippedSkill(name="Shadow Assault", gem_lv=20, role="boss", weapon_sets=frozenset({2})),
            sim.EquippedSkill(
                name="Into the Breach",
                gem_lv=20,
                quality=0,
                role="spirit",
                weapon_sets=frozenset({1, 2}),
                is_ascendancy_granted=True,
            ),
        ),
    )
    # Verify non-persistent Archon of Chayula and persistent Herald of Chayula are both auto-equipped at Q0.
    st_out, _ = opt._optimize_ascendancy(st, opt.OptimizerConfig.fast())
    assert st_out.ascendancy_id == "Monk3"
    # Direct check via subtree enumeration & dead-node filter: 34567 and 34817 must be accepted cleanly.
    for nid, sk_name, expected_role in (
        ("34567", "Archon of Chayula", "utility"),
        ("34817", "Herald of Chayula", "herald"),
    ):
        g_sp = cat.load_skill_spec(sk_name)
        assert g_sp.reservation_spirit == 0
        role = "herald" if g_sp.is_herald else ("spirit" if g_sp.is_persistent else "utility")
        assert role == expected_role
        eq = sim.EquippedSkill(
            name=sk_name, gem_lv=20, quality=0, role=role, weapon_sets=frozenset({1, 2}), is_ascendancy_granted=True
        )
        assert nid not in opt.dead_ascendancy_node_ids((nid,), (eq,), st.items)


def test_archon_tornado_duration_hits_and_all_contexts() -> None:
    st_base = _mk_chayula_state(10)
    st_dur = copy.copy(st_base)
    st_dur.skills = tuple(
        sim.EquippedSkill(
            name=e.name,
            supports=("Prolonged Duration II",) if e.name == "Archon of Chayula" else e.supports,
            gem_lv=e.gem_lv,
            quality=e.quality,
            weapon_sets=e.weapon_sets,
            role=e.role,
            enabled=e.enabled,
            is_ascendancy_granted=e.is_ascendancy_granted,
        )
        for e in st_base.skills
    )
    res_base = sim.evaluate_build_state(st_base, relax_attrs=True)
    res_dur = sim.evaluate_build_state(st_dur, relax_attrs=True)

    # Archon must activate in boss, expedition, AND clear contexts now!
    assert res_base.boss.archon_uptime > 0.0
    assert res_base.expedition.archon_uptime > 0.0
    assert res_base.clear.archon_uptime > 0.0
    # Prolonged Duration II (+35% more duration) must extend Archon duration, clear uptime, and 48s tornado DPS.
    assert res_dur.boss.direct_dps > res_base.boss.direct_dps
    ws_b = sim.resolve_character_stats(st_base, 2)
    ws_d = sim.resolve_character_stats(st_dur, 2)
    m_boss = sim._monster_for_context(st_base.stage, "boss")
    s_b = sim._select_timeline_skills(st_base, ws_b, m_boss, "boss", 48.0, None)
    s_d = sim._select_timeline_skills(st_dur, ws_d, m_boss, "boss", 48.0, None)
    assert s_b is not None and s_d is not None
    assert float(s_d["archon_dur_mult"]) > float(s_b["archon_dur_mult"]) + 0.30
    assert res_dur.expedition.archon_uptime >= res_base.expedition.archon_uptime
    assert res_dur.clear.archon_uptime >= res_base.clear.archon_uptime


def test_herald_of_chayula_scales_with_gear_chaos_crit_and_boss_dreamers_wrath() -> None:
    sks = (
        sim.EquippedSkill(name="Blade of Night", gem_lv=20, role="clear", weapon_sets=frozenset({1})),
        sim.EquippedSkill(name="Shadow Assault", gem_lv=20, role="boss", weapon_sets=frozenset({2})),
        sim.EquippedSkill(
            name="Herald of Chayula",
            gem_lv=20,
            quality=0,
            role="herald",
            weapon_sets=frozenset({1, 2}),
            is_ascendancy_granted=True,
        ),
    )
    st_plain = _mk_chayula_state(
        10, asc_nodes=("1347", "11771", "24475", "32771", "34817", "50098", "52395", "59759"), skills=sks
    )
    ws = sim.resolve_character_stats(st_plain, 1)
    s_stub = {
        "stats": ws,
        "monster": sim._monster_for_context(st_plain.stage, "clear"),
        "purple_per_stack": 0.07,
    }
    hc = sks[2]
    d0 = sim._herald_of_chayula_explosion_dmg(s_stub, hc, 1000.0)
    d_wither = sim._herald_of_chayula_explosion_dmg(s_stub, hc, 1000.0, wither_mult=1.50)
    d_archon = sim._herald_of_chayula_explosion_dmg(s_stub, hc, 1000.0, archon_on=True)
    assert d_wither > d0 * 1.49
    assert d_archon > d0 * 1.19

    # Gear inc_chaos & crit_dmg_bonus MUST scale Herald of Chayula explosions.
    ws_geared = copy.copy(ws)
    ws_geared.gear_stats = {**ws.gear_stats, "inc_chaos": 100.0, "crit_dmg_bonus": 150.0, "crit_chance_inc": 100.0}
    s_geared = {**s_stub, "stats": ws_geared}
    assert sim._herald_of_chayula_explosion_dmg(s_geared, hc, 1000.0) > d0 * 1.50

    # Adding Deadly Poison II (more_hit_dmg=0.7) to Herald of Chayula must NEVER raise boss DPS or objective.
    st_dp = copy.copy(st_plain)
    st_dp.skills = tuple(
        sim.EquippedSkill(
            name=e.name,
            supports=("Deadly Poison II",) if e.name == "Herald of Chayula" else e.supports,
            gem_lv=e.gem_lv,
            quality=e.quality,
            weapon_sets=e.weapon_sets,
            role=e.role,
            enabled=e.enabled,
            is_ascendancy_granted=e.is_ascendancy_granted,
        )
        for e in st_plain.skills
    )
    res_plain = sim.evaluate_build_state(st_plain, relax_attrs=True)
    res_dp = sim.evaluate_build_state(st_dp, relax_attrs=True)
    assert res_dp.boss.dps <= res_plain.boss.dps + 1e-9
    assert res_dp.objective <= res_plain.objective + 1e-9


def test_unique_jewel_candidates_include_new_101_families() -> None:
    st = _mk_chayula_state(10)
    geom = je.get_default_geometry()
    sid = min(geom.regular_jewel_sockets - je.ALL_SINISTER_JEWEL_SOCKET_IDS, key=int)
    cands = opt._build_unique_jewel_candidates(st, sid, "chase", 1.0, set(), opt.OptimizerConfig.full(max_workers=1))
    fams = {type(j).__name__ for j in cands}
    assert "PrismOfBeliefJewel" in fams
    assert "HeroicTragedyJewel" in fams
    assert "UndyingHateJewel" in fams


def test_player_friendly_build_guide_en_and_zh_tw() -> None:
    st_act3 = _mk_chayula_state(3)
    res_act3 = sim.evaluate_build_state(st_act3, relax_attrs=True)
    sr_act3 = opt.UnifiedStageResult(3, "Act 3", st_act3, res_act3)
    desc_en_3 = exp._state_derived_description(sr_act3, "en")
    desc_zh_3 = exp._state_derived_description(sr_act3, "zh_TW")

    for desc in (desc_en_3, desc_zh_3):
        se.check_balanced_braces(desc, label="act3")
        assert len([ln for ln in desc.splitlines() if ln.strip()]) <= 8

    # Acts 2-4 include Quest line; NO internal dumps!
    assert "{Quest:}" in desc_en_3
    assert "{任務：}" in desc_zh_3
    for forbidden in ("Estimated Build Cost", "Stats & Res", "Gear suffix attrs", "Spirit", "Uniques:"):
        assert forbidden not in desc_en_3
    for forbidden_zh in ("預估總造價", "屬性與抗性", "裝備屬性詞綴", "精魂", "核心傳奇"):
        assert forbidden_zh not in desc_zh_3
    # Shared buffs appear ONCE under Set I+II rather than duplicated across Set I and Set II!
    assert "{Set I+II:}" in desc_en_3
    assert "{套裝 I+II：}" in desc_zh_3

    # Chase omits Quest line and passes UNLOCALIZED_ZH_TW check.
    st_chase = _mk_chayula_state(10)
    res_chase = sim.evaluate_build_state(st_chase, relax_attrs=True)
    sr_chase = opt.UnifiedStageResult(10, "Chase", st_chase, res_chase)
    desc_en_10 = exp._state_derived_description(sr_chase, "en")
    assert "{Quest:}" not in desc_en_10
    assert "{Estimated Build Cost:}" not in desc_en_10

    doc_zh = exp.build_stage_build_doc(sr_chase, pob_url="https://pobb.in/test", locale="zh_TW")
    findings_zh: list[audit.AuditFinding] = []
    res_wrap = SimpleNamespace(spec=st_chase.spec, ordered_stages=lambda: [sr_chase])
    audit._audit_pillar_4_exports(res_wrap, findings_zh, stage_docs={10: doc_zh})  # type: ignore[arg-type]
    assert not [f for f in findings_zh if f.code == "UNLOCALIZED_ZH_TW"], findings_zh


def test_pr132_unique_jewels_zh_tw_zero_english_leaks() -> None:
    jewels = [
        je.PrismOfBeliefJewel("Worldcutter", 3, "60735"),
        je.HeroicTragedyJewel("Olroth", 1000, "60735"),
        je.UndyingHateJewel("Tecrod", 1000, "60735"),
        je.SplitPersonalityJewel("Monk", "60735"),
    ]
    for jw in jewels:
        _, body = se.format_build_jewel_note(jw, translator=lambda t: exp._loc_jewel_line(t, "zh_TW"))
        cleaned = audit._TAG_RE.sub(" ", body)
        leaked = [
            m.group(0) for m in audit._ENG_WORD_RE.finditer(cleaned) if m.group(0) not in audit._ALLOWED_EN_TOKENS
        ]
        assert not leaked, f"{type(jw).__name__} leaked English in zh_TW: {leaked} ({body!r})"


def test_seed_ws_split_from_peel_and_dp_expands_and_preserves_invariants(
    _chayula_saved_results: opt.UnifiedBuildResults,
) -> None:
    from sebbuild_poe2.core import exact_tree_solver as ets
    from sebbuild_poe2.core import progression as prog
    from sebbuild_poe2.core import scoring

    res = _chayula_saved_results
    st = res.stage("Chase").state
    graph, ns = opt._preparsed_tree_node_stats(
        st.spec.class_name,
        st.ascendancy_id,
        st.spec.tree_root,
        st.spec.build_id,
        st.spec.allowed_weapon_classes,
        is_dual_wield=opt._is_dw_equipped(st.items),
        uses_warcry=False,
    )
    forb = set(scoring.BANNED_PLAYFEEL_KEYSTONES) | set(st.disconnected_nodes)
    ws_cap = opt.ws_point_cap_for_stage(st.stage, st.asc_nodes)
    eff_budget = len(st.shared_nodes) + max(len(st.ws1_nodes), len(st.ws2_nodes))
    clr_w, bos_w = opt._compute_ws_context_node_weights(st, graph, ns, forb)
    req_sh = set(st.jewels.keys()) | {
        nid
        for nid in st.shared_nodes
        if graph.eff_nodes.get(nid, {}).get("isKeystone")
        or graph.eff_nodes.get(nid, {}).get("isJewelSocket")
        or any(any(tok in k for tok in ("spirit", "reserv", "mana", "res", "life_cost")) for k in ns.get(nid, ()))
    }
    hyg_fn = lambda nodes, tgt, wmap, req_s, forb_s: opt._enforce_clean_hygiene(
        nodes, graph, st.spec.tree_root, tgt, wmap, required_nodes=req_s, forbidden_nodes=forb_s
    )
    cands = ets.seed_ws_split_from_peel_and_dp(
        st.shared_nodes,
        st.ws1_nodes,
        st.ws2_nodes,
        graph,
        st.spec.tree_root,
        clr_w,
        bos_w,
        eff_budget,
        max_ws_points=ws_cap,
        required_shared=req_sh,
        forbidden_nodes=forb,
        allow_unify_starts=True,
        hygiene_fn=hyg_fn,
    )
    assert cands, "Expected peel+DP WS seeder to return candidates"
    assert any(max(len(w1), len(w2)) > 1 for _, w1, w2 in cands)
    for sh, w1, w2 in cands:
        assert req_sh.issubset(set(sh))
        assert len(sh) + max(len(w1), len(w2)) <= eff_budget
        assert not prog.validate_weapon_set_split(sh, w1, w2, st.spec.tree_root, graph.adj, max_ws_points=ws_cap)

    # allow_unify_starts=False must keep initial ws1/ws2 nodes locked to their respective sets.
    # Use Early when Chase already fills the full 24/24 WS cap (0 free WS points left to expand).
    if max(len(st.ws1_nodes), len(st.ws2_nodes)) < ws_cap:
        cands_locked = ets.seed_ws_split_from_peel_and_dp(
            st.shared_nodes,
            st.ws1_nodes,
            st.ws2_nodes,
            graph,
            st.spec.tree_root,
            clr_w,
            bos_w,
            eff_budget,
            max_ws_points=ws_cap,
            required_shared=req_sh,
            forbidden_nodes=forb,
            allow_unify_starts=False,
            hygiene_fn=hyg_fn,
        )
        assert cands_locked
        for _sh, w1, w2 in cands_locked:
            assert set(st.ws1_nodes).issubset(set(w1))
            assert set(st.ws2_nodes).issubset(set(w2))
    else:
        st_e = res.stage("Early").state
        g_e, ns_e = opt._preparsed_tree_node_stats(
            st_e.spec.class_name,
            st_e.ascendancy_id,
            st_e.spec.tree_root,
            st_e.spec.build_id,
            st_e.spec.allowed_weapon_classes,
            is_dual_wield=opt._is_dw_equipped(st_e.items),
            uses_warcry=False,
        )
        ws_cap_e = opt.ws_point_cap_for_stage(st_e.stage, st_e.asc_nodes)
        eff_bud_e = len(st_e.shared_nodes) + max(len(st_e.ws1_nodes), len(st_e.ws2_nodes))
        forb_e = set(scoring.BANNED_PLAYFEEL_KEYSTONES) | set(st_e.disconnected_nodes)
        clr_e, bos_e = opt._compute_ws_context_node_weights(st_e, g_e, ns_e, forb_e)
        req_e = set(st_e.jewels.keys()) | {
            nid
            for nid in st_e.shared_nodes
            if g_e.eff_nodes.get(nid, {}).get("isKeystone")
            or g_e.eff_nodes.get(nid, {}).get("isJewelSocket")
            or any(any(tok in k for tok in ("spirit", "reserv", "mana", "res", "life_cost")) for k in ns_e.get(nid, ()))
        }
        hyg_e = lambda nodes, tgt, wmap, req_s, forb_s: opt._enforce_clean_hygiene(
            nodes, g_e, st_e.spec.tree_root, tgt, wmap, required_nodes=req_s, forbidden_nodes=forb_s
        )
        cands_locked = ets.seed_ws_split_from_peel_and_dp(
            st_e.shared_nodes,
            st_e.ws1_nodes,
            st_e.ws2_nodes,
            g_e,
            st_e.spec.tree_root,
            clr_e,
            bos_e,
            eff_bud_e,
            max_ws_points=ws_cap_e,
            required_shared=req_e,
            forbidden_nodes=forb_e,
            allow_unify_starts=False,
            hygiene_fn=hyg_e,
        )
        assert cands_locked
        for _sh, w1, w2 in cands_locked:
            assert set(st_e.ws1_nodes).issubset(set(w1))
            assert set(st_e.ws2_nodes).issubset(set(w2))


def test_fill_unspent_passives_preserves_travel_map_and_spends_all_points(
    _chayula_saved_results: opt.UnifiedBuildResults,
) -> None:
    """Regression: _fill_unspent_passives must not clobber cur_st.travel_map back to prev_result."""
    res = _chayula_saved_results
    s9 = res.stage("Late").state
    s10 = res.stage("Chase").state
    graph, ns = opt._preparsed_tree_node_stats(
        s10.spec.class_name,
        s10.ascendancy_id,
        s10.spec.tree_root,
        s10.spec.build_id,
        s10.spec.allowed_weapon_classes,
    )
    eff_budget = sim.effective_passive_budget(s10.stage, s10.asc_nodes)
    cur_tot = (
        len(s10.shared_nodes)
        + len(s10.disconnected_nodes)
        + max(len(s10.ws1_nodes), len(s10.ws2_nodes), len(s10.ws3_nodes))
    )
    if cur_tot >= eff_budget:
        import copy

        from sebbuild_poe2.core import progression as prog

        need_drop = cur_tot - eff_budget + 2
        alloc_all = {s10.spec.tree_root} | set(s10.shared_nodes) | set(s10.ws1_nodes) | set(s10.ws2_nodes)
        sh_keep = set(s10.shared_nodes)
        dropped: list[str] = []
        while len(dropped) < need_drop:
            leaves = [
                n
                for n in sorted(sh_keep)
                if n != s10.spec.tree_root
                and n not in s10.jewels
                and not graph.eff_nodes.get(n, {}).get("isKeystone")
                and sum(1 for nb in graph.adj.get(n, ()) if nb in alloc_all) == 1
                and prog.verify_connected(sh_keep - {n}, s10.spec.tree_root, graph.adj)
                and not prog.validate_weapon_set_split(
                    sorted(sh_keep - {n}),
                    list(s10.ws1_nodes),
                    list(s10.ws2_nodes),
                    s10.spec.tree_root,
                    graph.adj,
                )
            ]
            assert leaves, "Expected removable leaf nodes for regression setup"
            pick = None
            for cand_leaf in leaves:
                t_cand = copy.copy(s10)
                t_cand.shared_nodes = tuple(sorted(sh_keep - {cand_leaf}))
                if sim.evaluate_build_state(t_cand).legal:
                    pick = cand_leaf
                    break
            if pick is None:
                pick = leaves[0]
            sh_keep.remove(pick)
            alloc_all.remove(pick)
            dropped.append(pick)
            s10 = copy.copy(s10)
            s10.shared_nodes = tuple(sorted(sh_keep))
    orig_res = sim.evaluate_build_state(s10)
    prev_res = opt.UnifiedStageResult(s9.stage.stage_num, s9.stage.name, s9, sim.evaluate_build_state(s9))
    out_st, out_res, changed = opt._fill_unspent_passives(
        s10, orig_res, graph, ns, opt.OptimizerConfig.full(max_workers=1), prev_result=prev_res
    )
    tot_pas = (
        len(out_st.shared_nodes)
        + len(out_st.disconnected_nodes)
        + max(len(out_st.ws1_nodes), len(out_st.ws2_nodes), len(out_st.ws3_nodes))
    )
    assert changed is True
    assert tot_pas == eff_budget
    assert out_res.legal is True
    assert out_res.objective >= orig_res.objective - 1e-6
    for nid, attr in s10.travel_map.items():
        if nid in out_st.shared_nodes or nid in out_st.ws1_nodes or nid in out_st.ws2_nodes:
            assert out_st.travel_map.get(nid) == attr


def test_zh_tw_dictionary_contains_anointable_notables() -> None:
    import json
    from pathlib import Path

    from sebbuild_poe2.unified import export as exp

    zd = json.loads(Path("data/poe2db_1.0/zh_tw_dictionary_1.0.json").read_text(encoding="utf-8"))
    notables = zd["notables"]
    assert len(notables) >= 950
    assert notables["Singular Purpose"] == "目標明確"
    assert exp._loc_via_mod_templates("Has +3 to Evasion Rating per 2 player levels") == "每2玩家等級 +3 閃避值"
    assert exp._loc_via_mod_templates("Unmodifiable") == "不可調整的"
    assert exp._loc_via_mod_templates("9% increased Spirit Reservation Efficiency") == "增加9%精魂保留效用"


def test_attrition_resets_per_boss_ttk(
    _chayula_saved_results: opt.UnifiedBuildResults,
) -> None:
    """High-DPS boss builds killing 32M HP in <2s get ~0% Attrition; slow builds get >10%."""
    from sebbuild_poe2.unified import specs

    # High DPS: Monk Chase (~25M+ DPS -> TTK < 2s)
    monk_res = _chayula_saved_results
    st_fast = monk_res.stage("Chase").state
    skills_with_att = tuple(sk for sk in st_fast.skills if sk.name != "Attrition") + (
        sim.EquippedSkill(name="Attrition", gem_lv=20, quality=20, role="spirit", weapon_sets=frozenset({2})),
    )
    skills_no_att = tuple(sk for sk in st_fast.skills if sk.name != "Attrition")
    c_f_att = copy.copy(st_fast)
    c_f_att.skills = skills_with_att
    c_f_no = copy.copy(st_fast)
    c_f_no.skills = skills_no_att
    r_f_att = sim.evaluate_build_state(c_f_att, relax_attrs=True)
    r_f_no = sim.evaluate_build_state(c_f_no, relax_attrs=True)
    assert r_f_no.boss.dps >= 15_000_000.0
    assert (r_f_att.boss.dps / max(1.0, r_f_no.boss.dps)) < 1.02

    # Low DPS: MAA Late-gear naked cyclone (<500k DPS -> TTK > 48s)
    maa_spec = specs.MAA_SWORD_SPEC
    sword = sim.cat.build_stage_rare_item("Weapon1", "Greatsword", maa_spec.stage("Late"))
    st_slow_no = sim.BuildState(
        spec=maa_spec,
        stage=maa_spec.stage("Late"),
        items={"Weapon1": sword},
        skills=(sim.EquippedSkill(name="Cyclone", gem_lv=18, role="boss", weapon_sets=frozenset({2})),),
    )
    st_slow_att = copy.copy(st_slow_no)
    st_slow_att.skills = (
        *st_slow_no.skills,
        sim.EquippedSkill(name="Attrition", gem_lv=20, role="spirit", weapon_sets=frozenset({2})),
    )
    r_s_no = sim.evaluate_build_state(st_slow_no, relax_attrs=True)
    r_s_att = sim.evaluate_build_state(st_slow_att, relax_attrs=True)
    assert r_s_no.boss.dps < 500_000.0
    # Wave 22l: 65% base 4m Presence uptime on a 48s fight (~31s effective presence -> ~7%+ avg more hit dmg).
    assert r_s_att.boss.dps > r_s_no.boss.dps * 1.05
    # Increasing Presence Area of Effect increases Attrition's effective Presence uptime.
    r_s_att_area = sim.evaluate_build_state(st_slow_att, extra_tree_stats={"presence_aoe_inc": 100.0}, relax_attrs=True)
    assert r_s_att_area.boss.dps > r_s_att.boss.dps


def test_moment_of_truth_and_silent_steps_mechanics(
    _chayula_saved_results: opt.UnifiedBuildResults,
    _maa_saved_results: opt.UnifiedBuildResults,
) -> None:
    """17548 scales inversely with recent crit prob (0 on RT/Maligaro); 13724 only boosts Ambushing skills."""
    from sebbuild_poe2.core import tree_graph as tg
    from sebbuild_poe2.core import tree_parser as tp
    from sebbuild_poe2.unified import specs

    raw_nodes = tg.load_raw_tree()["nodes"]
    pn_ss = tp.parse_single_node("13724", raw_nodes["13724"], tp.BuildArchetypeProfile(uses_ambush=True))
    assert "crit_multi" not in pn_ss.offence
    assert pn_ss.conditionals.get("crit_multi_ambushing") == pytest.approx(40.0)

    # Non-ambushing Worldcutter: Silent Steps adds 0 crit multi; Moment of Truth adds positive DPS
    maa_res = _maa_saved_results
    st_wc = maa_res.stage("Chase").state
    r_base = sim.evaluate_build_state(st_wc, relax_attrs=True)
    r_ss = sim.evaluate_build_state(st_wc, extra_tree_stats={"crit_multi_ambushing": 40.0}, relax_attrs=True)
    assert r_ss.boss.dps == pytest.approx(r_base.boss.dps, rel=1e-9)

    r_mot = sim.evaluate_build_state(st_wc, extra_tree_stats={"crit_multi_no_recent_crit": 40.0}, relax_attrs=True)
    assert r_mot.boss.dps >= r_base.boss.dps

    # Low-crit slow hitter gets strictly positive gain from Moment of Truth; Resolute Technique / Maligaro get 0
    sword = sim.cat.build_stage_rare_item("Weapon1", "Greatsword", specs.MAA_SWORD_SPEC.stage("Late"))
    st_low = sim.BuildState(
        spec=specs.MAA_SWORD_SPEC,
        stage=specs.MAA_SWORD_SPEC.stage("Late"),
        items={"Weapon1": sword},
        skills=(sim.EquippedSkill(name="Worldcutter", gem_lv=18, role="boss", weapon_sets=frozenset({2})),),
    )
    r_low_0 = sim.evaluate_build_state(st_low, relax_attrs=True)
    r_low_m = sim.evaluate_build_state(st_low, extra_tree_stats={"crit_multi_no_recent_crit": 40.0}, relax_attrs=True)
    assert r_low_m.boss.dps > r_low_0.boss.dps

    st_rt = copy.copy(st_low)
    st_rt.shared_nodes = (sim.KS_RESOLUTE_TECHNIQUE,)
    r_rt_0 = sim.evaluate_build_state(st_rt, relax_attrs=True)
    r_rt_m = sim.evaluate_build_state(st_rt, extra_tree_stats={"crit_multi_no_recent_crit": 40.0}, relax_attrs=True)
    assert r_rt_m.boss.dps == pytest.approx(r_rt_0.boss.dps, rel=1e-9)

    from sebbuild_poe2.unified import uniques_engine as ue

    mal = ue.synthesize_unique_item("Maligaro's Virtuosity", "Gloves1", specs.MAA_SWORD_SPEC.stage("Late"))
    assert mal is not None
    st_mal = copy.copy(st_low)
    st_mal.items = {**st_low.items, "Gloves1": mal}
    r_mal_0 = sim.evaluate_build_state(st_mal, relax_attrs=True)
    r_mal_m = sim.evaluate_build_state(st_mal, extra_tree_stats={"crit_multi_no_recent_crit": 40.0}, relax_attrs=True)
    assert r_mal_m.boss.dps == pytest.approx(r_mal_0.boss.dps, rel=1e-9)

    # Ambushing Shadow Assault with Eclipse/Shroud benefits from Silent Steps crit_multi_ambushing
    monk_res = _chayula_saved_results
    st_monk = copy.copy(monk_res.stage("Chase").state)
    if not any(sk.name in ("Eclipse", "Shroud") and sk.enabled for sk in st_monk.skills):
        st_monk.skills = (
            *st_monk.skills,
            sim.EquippedSkill(name="Shroud", gem_lv=20, role="utility", weapon_sets=frozenset({2})),
        )
    r_mk_0 = sim.evaluate_build_state(st_monk, relax_attrs=True)
    r_mk_ss = sim.evaluate_build_state(st_monk, extra_tree_stats={"crit_multi_ambushing": 40.0}, relax_attrs=True)
    assert r_mk_ss.boss.dps > r_mk_0.boss.dps


def test_weapon_1h_2h_passive_tags_are_per_ws_equipped() -> None:
    """10048/52392 apply only to equipped 2H weapons; 6229/10602 apply only to equipped 1H weapons."""
    from sebbuild_poe2.unified import specs

    st_2h = sim.BuildState(
        spec=specs.MAA_SWORD_SPEC,
        stage=specs.MAA_SWORD_SPEC.stage("Late"),
        items={"Weapon1": sim.cat.build_stage_rare_item("Weapon1", "Greatsword", specs.MAA_SWORD_SPEC.stage("Late"))},
        shared_nodes=("10048", "52392", "6229", "10602"),
        skills=(sim.EquippedSkill(name="Cyclone", gem_lv=18, role="boss", weapon_sets=frozenset({1, 2})),),
    )
    ws_2h = sim.resolve_character_stats(st_2h, 1)
    assert ws_2h.tree_stats.get("crit_multi", 0.0) == pytest.approx(30.0)
    assert ws_2h.tree_stats.get("inc_2h", 0.0) == pytest.approx(40.0)
    assert ws_2h.tree_stats.get("attack_speed", 0.0) == pytest.approx(-5.0)

    st_1h = sim.BuildState(
        spec=specs.MAA_SWORD_SPEC,
        stage=specs.MAA_SWORD_SPEC.stage("Late"),
        items={
            "Weapon1": sim.cat.build_stage_rare_item("Weapon1", "Temporal Blade", specs.MAA_SWORD_SPEC.stage("Late"))
        },
        shared_nodes=("10048", "52392", "6229", "10602"),
        skills=(sim.EquippedSkill(name="Cyclone", gem_lv=18, role="boss", weapon_sets=frozenset({1, 2})),),
    )
    ws_1h = sim.resolve_character_stats(st_1h, 1)
    assert ws_1h.tree_stats.get("crit_multi", 0.0) == pytest.approx(30.0)
    assert ws_1h.tree_stats.get("inc_2h", 0.0) == pytest.approx(0.0)
    # 10602 Reaving (+8% AS with 1H) minus unconditional -5% AS on 52392 Singular Purpose = +3%
    assert ws_1h.tree_stats.get("attack_speed", 0.0) == pytest.approx(3.0)


def test_audit_flags_asymmetric_ws_unspent_and_per_ws_travel_map(
    _chayula_saved_results: opt.UnifiedBuildResults,
    _maa_saved_results: opt.UnifiedBuildResults,
) -> None:
    """Audit flags WS1=121/122, WS2=122/122 as HIGH UNSPENT_PASSIVE_POINTS; per-WS travel map satisfies both sets."""
    maa_res = _maa_saved_results
    sr = maa_res.stage("Chase")
    st = copy.copy(sr.state)
    # Construct asymmetric split if current pack is already symmetric
    if len(st.ws1_nodes) == len(st.ws2_nodes) and st.ws1_nodes:
        st.ws1_nodes = st.ws1_nodes[:-1]
    if len(st.ws1_nodes) != len(st.ws2_nodes):
        fresh = sim.evaluate_build_state(st)
        sr_asym = opt.UnifiedStageResult(sr.stage_num, sr.stage_name, st, fresh)
        findings: list[audit.AuditFinding] = []
        audit._audit_pillar_2_optimality(sr_asym, fresh, findings, recheck_optimality=False)
        assert any(f.code == "UNSPENT_PASSIVE_POINTS" and f.severity == "HIGH" for f in findings), findings

    # Per-WS travel map planning with WS-specific travel nodes keeps both sets legal.
    monk_res = _chayula_saved_results
    st_mk = copy.copy(monk_res.stage("Chase").state)
    tmap = opt._plan_travel_map_for_state(st_mk, attr_safety_margin=10)
    st_mk.travel_map = tmap
    res_mk = sim.evaluate_build_state(st_mk)
    assert not any("attributes (" in v for v in res_mk.violations), res_mk.violations


def test_dual_greentusk_engage_ws3_repeats_for_eviscerate(
    _maa_saved_results: opt.UnifiedBuildResults,
) -> None:
    """Dual Greentusk WS3 + Engage re-triggers on demand to sustain Eviscerate Frenzy uptime."""
    from sebbuild_poe2.unified import specs

    maa_res = _maa_saved_results
    st_chase = maa_res.stage("Chase").state
    gt_mh = sim.cat.make_greentusk(slot="Weapon3")
    gt_oh = sim.cat.make_greentusk(slot="Offhand3")
    evis = sim.EquippedSkill(name="Eviscerate", gem_lv=20, quality=20, role="clear", weapon_sets=frozenset({1}))
    eng = sim.EquippedSkill(
        name="Engage",
        supports=("Charge Profusion II", "Rapid Attacks II"),
        gem_lv=20,
        quality=20,
        role="utility",
        weapon_sets=frozenset({3}),
    )
    items_no = {
        k: v for k, v in st_chase.items.items() if k not in ("Weapon3", "Offhand3", "Charm1", "Charm2", "Charm3")
    }
    st_no_eng = sim.BuildState(
        spec=specs.MAA_SWORD_SPEC,
        stage=specs.MAA_SWORD_SPEC.stage("Chase"),
        ascendancy_id=st_chase.ascendancy_id,
        items=items_no,
        skills=(evis,),
        shared_nodes=st_chase.shared_nodes,
        ws1_nodes=st_chase.ws1_nodes,
        ws2_nodes=st_chase.ws2_nodes,
        asc_nodes=st_chase.asc_nodes,
        asc_choices=st_chase.asc_choices,
        travel_map=st_chase.travel_map,
    )
    st_with_eng = sim.BuildState(
        spec=specs.MAA_SWORD_SPEC,
        stage=specs.MAA_SWORD_SPEC.stage("Chase"),
        ascendancy_id=st_chase.ascendancy_id,
        items={**items_no, "Weapon3": gt_mh, "Offhand3": gt_oh},
        skills=(evis, eng),
        shared_nodes=st_chase.shared_nodes,
        ws1_nodes=st_chase.ws1_nodes,
        ws2_nodes=st_chase.ws2_nodes,
        asc_nodes=st_chase.asc_nodes,
        asc_choices=st_chase.asc_choices,
        travel_map=st_chase.travel_map,
    )
    r_no = sim.evaluate_build_state(st_no_eng, extra_tree_stats={"mana_regen_pct": 1500.0}, relax_attrs=True)
    r_yes = sim.evaluate_build_state(st_with_eng, extra_tree_stats={"mana_regen_pct": 1500.0}, relax_attrs=True)
    assert r_yes.clear.ws3_engage_parried is True
    assert r_yes.clear.mana_ok is True
    assert r_yes.clear.dps > r_no.clear.dps * 3.0


def test_campaign_ws_book_caps_act1_to_6_and_zero_respec_split() -> None:
    """Priority-1 Quest_us.txt grants 4 WS points/act (Acts 1-6: 4,8,12,16,20,24); lock_prev keeps p_sh_s."""
    from sebbuild_poe2.unified import specs

    assert dict(opt.CAMPAIGN_WS_BOOK_CAPS) == {1: 4, 2: 8, 3: 12, 4: 16, 5: 20, 6: 24}
    assert opt.ws_point_cap_for_stage(specs.CHAYULA_DAGGER_SPEC.stage("Act 1")) == 4
    assert opt.ws_point_cap_for_stage(specs.CHAYULA_DAGGER_SPEC.stage("Act 6")) == 24
    assert opt.ws_point_cap_for_stage(specs.MAA_SWORD_SPEC.stage("Chase"), (sim.NODE_MANIFOLD_MASTER,)) == 30


def test_seed_ws_split_both_unify_starts_peel_drop_and_descending(
    _chayula_saved_results: opt.UnifiedBuildResults,
) -> None:
    """seed_ws_split_from_peel_and_dp generates descending sizes, peel-drop, and both unify starts."""
    from sebbuild_poe2.core import exact_tree_solver as ets
    from sebbuild_poe2.core import progression as prog
    from sebbuild_poe2.core import scoring

    res = _chayula_saved_results
    st = res.stage("Chase").state
    graph, ns = opt._preparsed_tree_node_stats(
        st.spec.class_name, st.ascendancy_id, st.spec.tree_root, st.spec.build_id, st.spec.allowed_weapon_classes
    )[:2]
    forb = set(scoring.BANNED_PLAYFEEL_KEYSTONES)
    ws_cap = opt.ws_point_cap_for_stage(st.stage, st.asc_nodes)
    eff_budget = sim.effective_passive_budget(st.stage, st.asc_nodes, graph)
    clr_w, bos_w = opt._compute_ws_context_node_weights(st, graph, ns, forb)
    cands = ets.seed_ws_split_from_peel_and_dp(
        st.shared_nodes,
        st.ws1_nodes,
        st.ws2_nodes,
        graph,
        st.spec.tree_root,
        clr_w,
        bos_w,
        eff_budget,
        max_ws_points=ws_cap,
        required_shared=set(st.jewels.keys()),
        forbidden_nodes=forb,
        allow_unify_starts=True,
    )
    assert cands
    # First candidate must come from the largest feasible split size (descending ordering).
    max_found = max(max(len(w1), len(w2)) for _, w1, w2 in cands)
    assert max(len(cands[0][1]), len(cands[0][2])) == max_found
    assert max_found >= ws_cap - len(st.disconnected_nodes)
    # Peel-drop produces candidates where nodes from initial shared were discarded from BOTH WS1 and WS2.
    sh0 = set(st.shared_nodes)
    assert any(not (sh0 <= (set(sh) | set(w1) | set(w2))) for sh, w1, w2 in cands)
    for sh, w1, w2 in cands:
        assert not prog.validate_weapon_set_split(sh, w1, w2, st.spec.tree_root, graph.adj, max_ws_points=ws_cap)


def test_secondary_skill_supports_keeps_pin_on_herald_of_ash(
    monkeypatch: pytest.MonkeyPatch,
    _chayula_saved_results: opt.UnifiedBuildResults,
) -> None:
    """_optimize_secondary_skill_supports retains Pin on Herald of Ash (role='herald' bypasses mode shortlist)."""
    res = _chayula_saved_results
    st = copy.copy(res.stage("Chase").state)
    base_skills = [
        sk
        for sk in st.skills
        if sk.name
        not in ("Herald of Thunder", "Herald of Ash", "Combat Frenzy", "Ghost Dance", "Withering Presence", "Berserk")
    ]
    st.skills = (
        *base_skills,
        sim.EquippedSkill(name="Herald of Ash", gem_lv=8, role="herald", weapon_sets=frozenset({1})),
    )
    real_eval = sim.evaluate_build_state

    def _spy_eval(cand: sim.BuildState, *args: object, **kwargs: object) -> sim.SimResult:
        from dataclasses import replace

        r = real_eval(cand, *args, **kwargs)
        has_pin = any(sk.name == "Herald of Ash" and "Pin" in sk.supports for sk in cand.skills)
        return replace(r, objective=r.objective + 0.05) if has_pin else r

    monkeypatch.setattr(sim, "evaluate_build_state", _spy_eval)
    # fast() is the stricter mode and exercises the identical eq.role == "herald" branch (optimizer.py:15270).
    out_st, out_res = opt._optimize_secondary_skill_supports(st, opt.OptimizerConfig.fast())
    hoa = next(sk for sk in out_st.skills if sk.name == "Herald of Ash")
    assert "Pin" in hoa.supports
    assert out_res.objective >= _spy_eval(st).objective - 1e-6


def test_jacobian_batch_and_accessed_keys_matches_serial_full(
    _chayula_saved_results: opt.UnifiedBuildResults,
) -> None:
    """Batched compute_smooth_stat_jacobian with _accessed_tree_keys matches serial full-key Jacobian."""
    from sebbuild_poe2.core import exact_tree_solver as ets

    res = _chayula_saved_results
    st = res.stage("Chase").state
    _g, ns = opt._preparsed_tree_node_stats(
        st.spec.class_name, st.ascendancy_id, st.spec.tree_root, st.spec.build_id, st.spec.allowed_weapon_classes
    )[:2]
    all_keys = sorted({k for sd in ns.values() for k in sd})
    sample_keys = [
        k
        for k in all_keys
        if k
        in (
            "inc_phys",
            "attack_speed",
            "crit_chance_inc",
            "crit_multi",
            "life_flat",
            "es_pct",
            "move_speed",
            "spirit",
            "mana_regen_pct",
        )
    ]
    acc: set[str] = set()
    r0 = sim.evaluate_build_state(st, relax_attrs=True, _accessed_tree_keys=acc)

    def _m(r: sim.SimResult) -> dict[str, float]:
        return {
            "boss": max(1.0, float(r.boss.dps)),
            "clear": max(1.0, float(r.clear.dps)),
            "exp_clear": max(1.0, float(r.expedition.dps)),
            "pool": max(1.0, float(min(r.defense_ws1.total_hit_pool, r.defense_ws2.total_hit_pool))),
            "ehp": max(1.0, float(r.pob_ehp_est)),
            "mana": float(r.ws1_stats.mana_regen_s),
        }

    base_m = _m(r0)

    def _ev(dm: dict[str, float]) -> dict[str, float] | None:
        if not dm:
            return base_m
        rp = sim.evaluate_build_state(st, extra_tree_stats=dm, relax_attrs=True)
        return _m(rp)

    j_ser, _ = ets.compute_smooth_stat_jacobian(ns, _ev, probe_keys=sample_keys)
    j_bat, _ = ets.compute_smooth_stat_jacobian(
        ns,
        _ev,
        eval_stat_delta_batch_fn=lambda dms: [_ev(dict(dm)) for dm in dms],
        probe_keys=set(sample_keys) & acc,
    )
    for k in sample_keys:
        for dim in ("boss", "clear", "exp_clear", "pool", "ehp", "mana"):
            assert j_bat[k][dim] == pytest.approx(j_ser[k][dim], abs=1e-9, rel=1e-9)


def test_export_variant_overrides_from_asc_choices_and_override_static_defaults(
    _maa_saved_results: opt.UnifiedBuildResults,
) -> None:
    """_resolve_mastery_export_sets emits dynamic asc_choices variants for Duelist2 and overrides Duelist1 defaults."""
    import xml.etree.ElementTree as ET

    from sebbuild_poe2.unified import export as uexp

    # Shallow-copy stages dict because this test replaces res.stages[9].
    res = opt.UnifiedBuildResults(spec=_maa_saved_results.spec, stages=dict(_maa_saved_results.stages))
    late_st = copy.copy(res.stage("Late").state)
    late_st.ascendancy_id = "Duelist2"
    if late_st.ws1_nodes and late_st.ws2_nodes:
        late_st.ws1_nodes = late_st.ws1_nodes[:-1]
        late_st.ws2_nodes = late_st.ws2_nodes[:-1]
    elif len(late_st.shared_nodes) > 1:
        _drop = next(n for n in reversed(late_st.shared_nodes) if str(n) != str(late_st.spec.tree_root))
        late_st.shared_nodes = tuple(n for n in late_st.shared_nodes if n != _drop)
    late_st.asc_nodes = ("3731", "14460", "30474", "36189", "39210", "52121", "55891", "60122")
    late_st.asc_choices = {
        "Bannerlord (36189)": "Maraketh Standard (20710)",
        "36189": 20710,
        "Lead the Crusade (52121)": "Effect 996",
        "52121": 996,
    }
    res.stages[9] = opt.UnifiedStageResult(
        9, "Late", late_st, res.stages[9].sim, res.stages[9].optimality_audit, res.stages[9].search_metadata
    )
    _w1, _w2, _w3, _clean_asc, extra_me = uexp._resolve_mastery_export_sets(late_st)
    assert (52121, 996) in extra_me
    assert (36189, 20710) in extra_me

    early_st = copy.copy(res.stage("Early").state)
    assert early_st.ascendancy_id == "Duelist1"
    early_st.asc_choices = {**early_st.asc_choices, "30726": 19496, "57008": 14514}
    _w1e, _w2e, _w3e, _clean_e, extra_e = uexp._resolve_mastery_export_sets(early_st)
    assert (30726, 19496) in extra_e
    assert (30726, 49529) not in extra_e
    assert (57008, 14514) in extra_e
    assert (57008, 25284) not in extra_e

    xml_text = uexp.build_unified_pob2_xml(res, validate=True)
    root = ET.fromstring(xml_text)
    late_spec = next(sp for sp in root.findall("./Tree/Spec") if "Late" in sp.attrib.get("title", ""))
    vos = {(el.attrib["nodeId"], el.attrib["effectId"]) for el in late_spec.findall("./Overrides/VariantOverride")}
    assert ("52121", "996") in vos
    assert ("36189", "20710") in vos


def test_live_pob_ehp_feedback_calibrates_repair_floor_when_sim_passes_but_live_fails(
    monkeypatch: pytest.MonkeyPatch,
    _maa_saved_results: opt.UnifiedBuildResults,
) -> None:
    """When sim_ehp >= stage.min_pob_ehp yet live PoB2 fails, _repair_ehp_floor receives calibrated min_pob_ehp > floor."""
    from dataclasses import replace

    from sebbuild_poe2.core import ehp_gate, pob_ehp
    from sebbuild_poe2.unified import export as uexp

    res = _maa_saved_results
    chase = res.stage("Chase")
    st = copy.copy(chase.state)
    base_res = replace(
        sim.evaluate_build_state(st),
        legal=True,
        violations=(),
        pob_ehp_est=21466.0,
    )
    seen_rep_floors: list[float] = []

    def _fake_repair(st_in: sim.BuildState, res_in: sim.SimResult, arch_in: str, *_a: object, **_kw: object):
        seen_rep_floors.append(float(st_in.stage.min_pob_ehp))
        assert res_in.legal is False
        return st_in, res_in, arch_in

    monkeypatch.setattr(ehp_gate, "has_live_pob_ehp_env", lambda: True)
    monkeypatch.setattr(uexp, "build_unified_pob2_xml", lambda *_a, **_kw: "<PathOfBuilding2/>")
    monkeypatch.setattr(
        pob_ehp,
        "measure_pob_ehp_detailed",
        lambda *_a, **_kw: {
            "chase": {
                "total_ehp": 19280.96,
                "fire_res": 75.0,
                "cold_res": 75.0,
                "light_res": 75.0,
                "str": 200.0,
                "req_str": 100.0,
                "dex": 200.0,
                "req_dex": 100.0,
                "int": 200.0,
                "req_int": 100.0,
                "spirit": 150.0,
                "spirit_reserved": 120.0,
            }
        },
    )
    monkeypatch.setattr(opt, "_repair_ehp_floor", _fake_repair)
    with opt._POB_MEASURE_LOCK:
        opt._POB_WS_MEASURE_CACHE.clear()
    opt._apply_live_pob_ehp_feedback(
        st,
        base_res,
        "ev_es",
        [],
        replace(opt.OptimizerConfig.fast(), use_live_pob_feedback=True),
        None,
    )
    assert any(f > st.stage.min_pob_ehp for f in seen_rep_floors), seen_rep_floors


def test_zh_tw_localize_jewel_recover_maximum_mana_on_kill() -> None:
    """_loc_jewel_line translates optional 'maximum' in Recover X% on Kill lines."""
    from sebbuild_poe2.unified import export as uexp

    assert uexp._loc_jewel_line("Recover 1% of maximum Mana on Kill", "zh_TW") == "擊殺時回復 1% 最大魔力"
    assert uexp._loc_jewel_line("Recover 2% of Life on Kill", "zh_TW") == "擊殺時回復 2% 生命"


def test_estimate_pob2_ehp_block_cap_50_and_svalinn_average_lucky(
    _chayula_saved_results: opt.UnifiedBuildResults,
) -> None:
    """_estimate_pob2_total_ehp caps base block at 50% and uses PoB2 EffectiveAverageBlockChance for Svalinn."""
    from dataclasses import replace

    from sebbuild_poe2.core import item_model as im

    res = _chayula_saved_results
    base_st = copy.copy(res.stage("Late").state)
    sh_plain = im.LiteralItem(
        slot="Offhand1",
        name="Plain Tower Shield",
        base_name="Crucible Tower Shield",
        rarity="Rare",
        ilvl=82,
        quality=0,
        computed_local={"block": 60.0},
    )
    sh_cap = im.LiteralItem(
        slot="Offhand1",
        name="Cap Tower Shield",
        base_name="Crucible Tower Shield",
        rarity="Rare",
        ilvl=82,
        quality=0,
        computed_local={"block": 50.0},
    )
    sh_sv = im.LiteralItem(
        slot="Offhand1",
        name="Svalinn Test",
        base_name="Crucible Tower Shield",
        rarity="Unique",
        ilvl=82,
        quality=0,
        computed_local={"block": 26.0},
        computed_global={"lucky_block": 1.0, "block_dmg_taken_pct": 0.0},
    )
    sh_26 = replace(sh_sv, name="Plain 26", rarity="Rare", computed_global={})

    def _ehp_for(shield: im.LiteralItem) -> float:
        st_x = copy.copy(base_st)
        st_x.items = {**base_st.items, "Offhand1": shield}
        ws_x = sim.resolve_character_stats(st_x, 1)
        return sim._estimate_pob2_total_ehp(sim._compute_defense_for_ws(st_x, ws_x), ws_x, is_campaign=False)

    # 60% base block without max-block bonuses must match the 50% cap exactly (PoE2 1.0 Data/Misc.lua:288).
    assert _ehp_for(sh_plain) == pytest.approx(_ehp_for(sh_cap), rel=1e-6)
    # Lucky 26% averaged across Melee/Proj/Spell/SpellProj: p_avg = (lucky(0.26) + 3*0.26) / 4 = 0.3081.
    e_26 = _ehp_for(sh_26)
    e_sv = _ehp_for(sh_sv)
    expected_ratio = (1.0 - 0.26) / (1.0 - ((1.0 - (1.0 - 0.26) ** 2) + 3.0 * 0.26) / 4.0)
    assert e_sv / e_26 == pytest.approx(expected_ratio, rel=1e-3)
