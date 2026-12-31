"""Focused regression tests for v12 core mechanics, gem, gear, jewel, and export fixes."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

import pytest

from sebbuild_poe2 import pob_compare
from sebbuild_poe2.core import campaign_choices as cc
from sebbuild_poe2.core import export_helpers as eh
from sebbuild_poe2.core import fun_comfort as fc
from sebbuild_poe2.core import gear_search as gs
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import pob_ehp, skill_search, stage_export
from sebbuild_poe2.core import support_families as sf
from sebbuild_poe2.core import support_search as ss
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import validators as val

# ---------------------------------------------------------------------------
# 1. mechanics.py
# ---------------------------------------------------------------------------


def test_mechanics_hit_chance_zero_div_and_damage_pipeline_validation_and_cap() -> None:
    assert mech.player_hit_chance(0.0, 0.0) == pytest.approx(0.05)
    assert mech.player_hit_chance(100.0, -500.0) == pytest.approx(1.0)
    assert mech.enemy_hit_chance(0.0, 0.0) == pytest.approx(1.0)
    assert mech.enemy_hit_chance(100.0, 0.0) == pytest.approx(0.05)

    with pytest.raises(KeyError, match="skill_conv"):
        mech.resolve_damage_pipeline(
            {"physical": 100.0},
            {"physical": 100.0},
            skill_conv={"arcane": {"fire": 0.5}},
        )
    with pytest.raises(KeyError, match="global_conv"):
        mech.resolve_damage_pipeline(
            {"physical": 100.0},
            {"physical": 100.0},
            global_conv={"holy": {"fire": 0.5}},
        )
    with pytest.raises(ValueError, match="Duplicate case-insensitive"):
        mech.resolve_damage_pipeline(
            {"physical": 100.0},
            {"physical": 100.0},
            skill_conv={"Physical": {"fire": 0.5}, "physical": {"cold": 0.5}},
        )

    # 33.6% + 33.6% + 32.8% -> independent lua_round gives 34 + 34 + 33 = 101%; largest-remainder caps at 100%.
    res = mech.resolve_damage_pipeline(
        {"physical": 100.0},
        {"physical": 100.0},
        skill_conv={"physical": {"fire": 0.336, "cold": 0.336, "lightning": 0.328}},
        round_endpoints=False,
    )
    assert sum(res.post_conversion_min.values()) == pytest.approx(100.0)
    assert res.post_conversion_min["physical"] == pytest.approx(0.0)
    assert res.post_conversion_min["lightning"] == pytest.approx(33.0)
    assert sorted([res.post_conversion_min["fire"], res.post_conversion_min["cold"]]) == pytest.approx([33.0, 34.0])


# ---------------------------------------------------------------------------
# 4. sustain_combat.py
# ---------------------------------------------------------------------------


def test_sustain_combat_leech_ledger_tiny_t_fill_and_zero_div_guards() -> None:
    # Fast path: cur just below pool_max_m so t_fill <= 1e-12; remaining segment must still accrue spent/regen.
    fast = sc.LeechSustainLedger(pool_max=1000.0, flat_regen_s=200.0, drain_s=50.0, start_pool=1000.0 - 1e-8)
    fast.advance_to(10.0)
    assert fast.total_spent == pytest.approx(500.0, rel=1e-6)
    assert fast.total_regen_effective == pytest.approx(500.0, rel=1e-6)
    assert fast.cur == pytest.approx(1000.0)

    # Slow path: active non-VP leech fills tiny deficit in t_fill <= 1e-12, clears leech, then drains over rem_after!
    slow = sc.LeechSustainLedger(pool_max=1000.0, flat_regen_s=20.0, drain_s=80.0, start_pool=1000.0 - 1e-8)
    slow._active_leeches.append((5.0, 2000.0))
    slow.advance_to(5.0)
    assert slow.total_spent == pytest.approx(400.0, rel=1e-6)
    assert slow.cur == pytest.approx(1000.0 - 60.0 * 5.0, abs=1e-3)

    # Zero-division guards
    glory = sc.sim_glory_uptime(mode="war_banner", duration_s=0.0, cast_time_s=0.0, max_glory=0.0, fight_dur_s=10.0)
    assert glory.cycle_period_s == 0.0
    assert glory.uptime == 0.0


# ---------------------------------------------------------------------------
# 5. pob_ehp.py
# ---------------------------------------------------------------------------


def _minimal_partial_pack_xml(spec_titles: list[str]) -> str:
    specs = "\n".join(f'<Spec title="{t}" nodes="1"/>' for t in spec_titles)
    isets = "\n".join(f'<ItemSet id="{i}"/>' for i in range(1, len(spec_titles) + 1))
    ssets = "\n".join(
        f'<SkillSet id="{i}"><Skill enabled="true"><Gem nameSpec="Cyclone"/></Skill></SkillSet>'
        for i in range(1, len(spec_titles) + 1)
    )
    return (
        '<PathOfBuilding2><Build level="85" mainSocketGroup="1"/>'
        f'<Tree activeSpec="1">{specs}</Tree>'
        f'<Items activeItemSet="1">{isets}</Items>'
        f'<Skills activeSkillSet="1">{ssets}</Skills>'
        "<Config/></PathOfBuilding2>"
    )


def test_pob_ehp_partial_pack_word_boundaries_and_duplicate_tier_rejection() -> None:
    meta_plate = pob_ehp._parse_and_validate_xml(
        _minimal_partial_pack_xml(["Plate Armour Lv85", "Isolated Setup Lv85"]),
        allow_partial_pack=True,
    )
    assert meta_plate.stages == ()

    meta_ok = pob_ehp._parse_and_validate_xml(
        _minimal_partial_pack_xml(["Late Endgame Lv85", "Chase Endgame Lv85"]),
        allow_partial_pack=True,
    )
    assert tuple((s.tier, s.spec_index) for s in meta_ok.stages) == (("late", 1), ("chase", 2))

    with pytest.raises(ValueError, match="matched multiple stages"):
        pob_ehp._parse_and_validate_xml(
            _minimal_partial_pack_xml(["Late A Lv85", "Late B Lv85"]),
            allow_partial_pack=True,
        )

    with pytest.raises(ValueError, match="ambiguously matches both"):
        pob_ehp._parse_and_validate_xml(
            _minimal_partial_pack_xml(["Late Chase Lv85"]),
            allow_partial_pack=True,
        )


# ---------------------------------------------------------------------------
# 6. gem_meta.py, support_families.py, support_search.py, skill_search.py
# ---------------------------------------------------------------------------


def test_gem_meta_banners_order_independence_and_support_families() -> None:
    defiance = gm.get_gem_meta("Defiance Banner")
    dread = gm.get_gem_meta("Dread Banner")
    assert defiance.min_level == 8
    assert defiance.req_at_level(8) == gm.GemLevelReq(8, 26, 28, 28, 0)
    assert defiance.req_at_level(20) == gm.GemLevelReq(20, 90, 86, 86, 0)
    assert dread.min_level == 14
    assert dread.req_at_level(14) == gm.GemLevelReq(14, 58, 57, 57, 0)
    assert dread.req_at_level(20) == gm.GemLevelReq(20, 90, 86, 86, 0)

    # Order-independent support_add_skill_types: Zerphi's Infamy adds CanGainGlory which excludes Meginord's Pride.
    errs_ab = gm.validate_skill_bar_legality(
        [("Batwing Brume", ["Zerphi's Infamy", "Meginord's Pride"])],
        check_poe2db_compatibility=True,
    )
    errs_ba = gm.validate_skill_bar_legality(
        [("Batwing Brume", ["Meginord's Pride", "Zerphi's Infamy"])],
        check_poe2db_compatibility=True,
    )
    assert errs_ab != []
    assert errs_ab == errs_ba

    # Missing support families added & verified against PoE2DB / PoB2 dev.
    assert sf.SUPPORT_GEM_FAMILIES["break posture"] == ("BreakPosture",)
    assert sf.SUPPORT_GEM_FAMILIES["decay"] == ("Decay",)
    assert sf.SUPPORT_GEM_FAMILIES["scattered fragments"] == ("ScatteredFragments",)
    assert sf.SUPPORT_GEM_FAMILIES["styrn's anthem"] == ("BreachLineage",)
    assert sf.SUPPORT_GEM_FAMILIES["toxic residue"] == ("ToxicResidue",)


def test_support_search_special_supports_phase2_and_skill_search_fixes() -> None:
    # Shared GGPK+PoE2DB check preserves GGPK-unrestricted & diacritic supports.
    assert ss._is_support_legal_for_skill("Cyclone", "Uruk's Smelting") is True
    assert ss._is_support_legal_for_skill("Cyclone", "Dialla's Desire") is True
    assert ss._is_support_legal_for_skill("Cyclone", "Breachlord's Rift") is True
    assert ss._is_support_legal_for_skill("Cyclone", "Mórrigan's Insight") is True
    assert ss._is_support_legal_for_skill("Blade of Night", "Magnetic Remnants") is True

    # Phase 2 runs 2-add when starting from 0 supports and 2 free sockets (synergy pair beats all 1-adds).
    def eval_pair_synergy(sups: tuple[str, ...]) -> tuple[float, dict[str, object]]:
        s = set(sups)
        if {"Heft", "Momentum"} <= s:
            return 100.0, {}
        return 10.0 - float(len(s)), {}

    res_2add = ss.optimize_skill_supports_2swap(
        "Cyclone",
        initial_supports=(),
        candidate_pool=("Heft", "Momentum", "Burgeon II"),
        eval_fn=eval_pair_synergy,
        max_sockets=2,
        check_ggpk_legality=False,
        enable_2swap=True,
    )
    assert set(res_2add.supports) == {"Heft", "Momentum"}
    assert res_2add.swaps_2 >= 1

    # Phase 2 runs 1-drop+2-add when starting from 1 mutable support and 1 free socket (max_sockets=2).
    res_1d2a = ss.optimize_skill_supports_2swap(
        "Cyclone",
        initial_supports=("Burgeon II",),
        candidate_pool=("Burgeon II", "Heft", "Momentum"),
        eval_fn=eval_pair_synergy,
        max_sockets=2,
        check_ggpk_legality=False,
        enable_2swap=True,
    )
    assert set(res_1d2a.supports) == {"Heft", "Momentum"}
    assert res_1d2a.swaps_2 >= 1

    # skill_search.datamined_legal_supports enforces req_level > char_lv in both loops.
    low_lv_pool = skill_search.datamined_legal_supports(
        "Cyclone",
        char_lv=50,
        allow_lineage=True,
        candidate_pool=["Rakiata's Flow", "Heft"],
    )
    assert "Rakiata's Flow" not in low_lv_pool  # Requires Level 65
    assert "Heft" in low_lv_pool

    # prune_skill_bar_by_value drops by index, never removing duplicate occurrences together.
    pruned, _, _ = skill_search.prune_skill_bar_by_value(
        ["Cyclone", "Cyclone", "Worldcutter"],
        lambda skills: (float(len(skills)) + (10.0 if "Worldcutter" in skills else 0.0), {}),
        max_slots=2,
        locked_skills=("Worldcutter",),
    )
    assert pruned == ["Cyclone", "Worldcutter"]


# ---------------------------------------------------------------------------
# 7. item_model.py, gear_search.py
# ---------------------------------------------------------------------------


def test_item_model_gear_attributes_and_gear_search_fixes() -> None:
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    im.parse_mod_line("Regenerate 2.5% of maximum Life per second", False, False, loc, glob)
    im.parse_mod_line("+5 to Maximum Rage", False, False, loc, glob)
    assert glob["life_regen_pct"] == pytest.approx(2.5)
    assert glob["max_rage"] == pytest.approx(5.0)

    # gear_search: don't prematurely converge on all-None batch while unexpanded Pareto seeds remain,
    # and don't count already-visited coupled states against max_coupled_per_pair.
    seed_a = {"s1": "a0", "s2": "b0"}
    seed_b = {"s1": "a1", "s2": "b0"}
    seen_states: list[tuple[str, str]] = []

    def eval_batch(batch: list[dict[str, object]]) -> list[gs.EvaluatedState | None]:
        out: list[gs.EvaluatedState | None] = []
        for st in batch:
            pair = (str(st["s1"]), str(st["s2"]))
            seen_states.append(pair)
            if pair == ("a0", "b0"):
                out.append(gs.EvaluatedState(st, 10.0, 100.0, 100.0, 100.0, True))
            elif pair == ("a1", "b0"):
                out.append(gs.EvaluatedState(st, 5.0, 50.0, 50.0, 50.0, True))
            elif pair == ("a1", "b2"):
                out.append(gs.EvaluatedState(st, 25.0, 200.0, 200.0, 200.0, True))
            else:
                out.append(None)
        return out

    cfg = gs.GearBeamConfig(
        max_rounds=5,
        top_overall_seeds=1,
        top_per_axis_seeds=0,
        top_fun_seeds=0,
        top_near_fun_seeds=0,
        top_headroom_seeds=0,
        top_diverse_buckets=0,
        max_coupled_per_pair=1,
    )
    res_gs = gs.search_orthogonal_beam(
        [seed_a, seed_b],
        {"s1": ["a0", "a1", "a2"], "s2": ["b0", "b1", "b2"]},
        eval_batch,
        coupled_pairs=[("s1", "s2")],
        config=cfg,
    )
    assert res_gs.best_overall is not None
    assert res_gs.best_overall.state == {"s1": "a1", "s2": "b2"}
    assert res_gs.rounds >= 2


# ---------------------------------------------------------------------------
# 8. jewel_engine.py
# ---------------------------------------------------------------------------


def test_jewel_engine_nan_guard_implicit_range_bfs_and_cache_path() -> None:
    geom = je.get_default_geometry()
    sid = next(iter(sorted(geom.regular_jewel_sockets, key=int)))

    nan_jw = je.StandardRareJewel(
        base_type="Emerald",
        socket_nid=sid,
        mods=(je.RareJewelMod("inc_as", 3.0, "suffix", float("nan")),),
    )
    assert je.validate_standard_rare_jewel_poe2db(nan_jw) != []
    assert je.validate_jewel_mechanics(nan_jw, geom) != []
    with pytest.raises(ValueError, match="non-finite roll_quality"):
        je.estimate_jewel_price_div(nan_jw, geom=geom)

    dup_jw = je.StandardRareJewel(
        base_type="Emerald",
        socket_nid=sid,
        mods=(
            je.RareJewelMod("inc_as", 3.0, "suffix", 0.5),
            je.RareJewelMod("inc_as", 3.0, "suffix", 0.5),
        ),
    )
    assert any("duplicate stat_key" in e for e in je.validate_jewel_mechanics(dup_jw, geom))

    oob_rq_jw = je.StandardRareJewel(
        base_type="Emerald",
        socket_nid=sid,
        mods=(je.RareJewelMod("inc_as", 3.0, "suffix", 1.5),),
    )
    assert any("invalid roll_quality" in e for e in je.validate_jewel_mechanics(oob_rq_jw, geom))

    # Attribute corrupt implicit range is (4.0, 6.0), NOT (5.0, 10.0)
    assert je._corrupt_implicit_premium(je.CorruptImplicit("strength", 4.0)) == pytest.approx(0.5)
    assert je._corrupt_implicit_premium(je.CorruptImplicit("strength", 5.0)) == pytest.approx(0.75)
    assert je._corrupt_implicit_premium(je.CorruptImplicit("strength", 6.0)) == pytest.approx(1.0)

    # validate_disconnected_allocations restricts BFS to illegal_disc - overlap - unknown_disc
    fn_jw = je.FromNothingJewel(keystone_name="Oasis", socket_nid=sid)
    unlocked = geom.from_nothing_allocatable("Oasis")
    legal_node, adj_outside = next(
        (u, nb) for u in sorted(unlocked) for nb in sorted(geom.adj[u]) if nb not in unlocked
    )
    rep = geom.validate_disconnected_allocations(
        base_tree_nodes={sid, adj_outside},
        disconnected_nodes={legal_node, adj_outside},
        equipped_jewels=[fn_jw],
    )
    assert not rep.valid
    assert adj_outside not in rep.chained_nodes

    # get_time_lost_mod_specs resolves mods_dir before caching
    mods_dir = je._P.MODS_DIR
    s1 = je.get_time_lost_mod_specs("Ruby", mods_dir=mods_dir)
    s2 = je.get_time_lost_mod_specs("Ruby", mods_dir=mods_dir / ".")
    assert s1 is s2


# ---------------------------------------------------------------------------
# 10. fun_comfort.py, campaign_choices.py, validators.py
# ---------------------------------------------------------------------------


def test_fun_comfort_campaign_choices_validators_fixes() -> None:
    # fun_comfort: intra-bucket duplicates must NOT double/triple-count!
    ref = fc.DamageOptimumRef("late", 100.0, 100.0, "boss", "clear", expedition_clear_metric=None)
    assert ref.expedition_clear_metric is None
    m_single = fc.FunComfortMetrics(
        boss_dps=100.0,
        clear_dps=100.0,
        clear_active_buttons=1,
        boss_active_buttons=2,
        clear_coverage_score=1.0,
        herald_active_and_verified=True,
        flashy_trigger_count=0,
        verified_other_fun_sources=("blink",),
    )
    m_dup = fc.FunComfortMetrics(
        boss_dps=100.0,
        clear_dps=100.0,
        clear_active_buttons=1,
        boss_active_buttons=2,
        clear_coverage_score=1.0,
        herald_active_and_verified=True,
        flashy_trigger_count=0,
        verified_other_fun_sources=("blink", "blink", "blink"),
    )
    sc_single = fc.compute_fun_comfort_score(m_single, ref)
    sc_dup = fc.compute_fun_comfort_score(m_dup, ref)
    assert sc_dup["other_fun"] == pytest.approx(sc_single["other_fun"])
    assert sc_dup["total"] == pytest.approx(sc_single["total"])

    # campaign_choices: normalize karui_lesson before CampaignChoices branch & evaluate initial_best
    norm = cc.normalize_campaign_choices(
        cc.CampaignChoices(karui_lesson="rakiata"),
        karui_lesson=" KAOM ",
        override_karui_on_instance=True,
    )
    assert norm.karui_lesson == "kaom"

    init_cc = cc.CampaignChoices(karui_lesson="kaom")
    cand_cc = cc.CampaignChoices(karui_lesson="rakiata")
    best_cc, best_k = cc.optimize_campaign_choices(
        [cand_cc],
        lambda c: 100.0 if c.karui_lesson == "kaom" else 10.0,
        initial_best=init_cc,
    )
    assert best_cc == init_cc
    assert best_k == 100.0

    # validators: WS2 unlockConstraint checked symmetrically with WS1
    g = val.TreeGraph("Monk", ascendancy_id="Monk2", roots=["44683"])
    root = "44683"
    n1 = g.adj[root][0]
    n2 = next(x for x in g.adj[n1] if x != root)
    # Inject a deterministic unlockConstraint requiring n1 to unlock n2; put n1 in WS1-only so WS2 misses n1!
    with patch.object(
        g,
        "unmet_unlock_constraints",
        side_effect=lambda nodes: {n2: {n1}} if (n2 in nodes and n1 not in nodes) else {},
    ):
        snap = val.StageTreeSnapshot(
            stage="late",
            allocated_nodes={n1, n2},
            ws1_nodes={n1},
            ws2_nodes=set(),
        )
        errs_ws2 = val.validate_stage_progression([snap], tree_graph=g)
        assert any("(Set II): unmet passive unlockConstraint" in e for e in errs_ws2)


# ---------------------------------------------------------------------------
# 11. export_helpers.py, stage_export.py, pob_compare.py
# ---------------------------------------------------------------------------


def _sample_export_stage(armor_mode: str, asc_nodes: list[str], res_str: str = "75/75/75/0") -> dict:
    return {
        "key": "master_at_arms_blood_sand_sword",
        "archetype": "worldcutter",
        "tier": "late",
        "char_lv": 95,
        "class_name": "Duelist",
        "asc_name": "Master at Arms",
        "asc_id": "Duelist1",
        "armor_mode": armor_mode,
        "active_spirit_gems": ["Herald of Blood"],
        "heralds": ["Herald of Blood"],
        "flashy_score": 8,
        "flashy_effects": ["Blood Waves"],
        "boss_lockdown": "Stun",
        "points_spent": 100,
        "point_budget": 100,
        "alloc_nodes": ["1000"],
        "asc_nodes": asc_nodes,
        "asc_choices": {},
        "travel_allocs": {},
        "alloc_jewel_sockets": [],
        "gear_summary": [],
        "spirit": {"used": 30, "total": 100},
        "offense": {
            "std": {"eff_dps_32m": 1e6, "ttk_s": 10.0},
            "exp": {"eff_dps_32m": 1e6, "ttk_s": 10.0},
            "clear_dps": 1e6,
            "cyc_radius_m": 4.0,
            "cyc_inc_aoe": 50.0,
            "sustain_type": "Blood Magic",
            "cost_per_s": 50.0,
            "recovery_s": 100.0,
        },
        "defenses": {
            "life": 2000,
            "es": 2000,
            "armour": 5000,
            "evasion": 0,
            "ehp_norm": 15000,
            "static_phys_mh": 5000,
            "static_ele_mh": 16000,
            "res": res_str,
        },
        "mobility": {"walk_ms_pct": 25.0, "cyclone_ms_pct": 10.0},
    }


def test_export_helpers_stage_export_and_pob_compare_fixes(tmp_path: Path) -> None:
    # export_helpers: ChaosMaximumHitTaken != static_ele_mh, support level=1/quality=0, per-stage is_bm_cur, asc union
    asc_keys = [k for k in eh.HASH_TO_ID if k.isdigit()][:2]
    late_r = _sample_export_stage("ev_es", [asc_keys[0]], res_str="75/75/75/0")
    chase_r = _sample_export_stage("armour_bp", [asc_keys[1]], res_str="75/75/75/75")

    xml_str = eh.build_pob2_xml(late_r, chase_r, "Test MAA")
    root = ET.fromstring(xml_str)
    chaos_stat = root.find("./Build/PlayerStat[@stat='ChaosMaximumHitTaken']")
    assert chaos_stat is not None
    # life=2000, es=2000, chaos_res=0 -> pool = 2000 + 2000/2 = 3000 (NOT static_ele_mh=16000!)
    assert int(float(chaos_stat.attrib["value"])) == 3000

    # Support gems emitted at level="1" quality="0"
    skill_el = root.find("./Skills/SkillSet[@id='1']/Skill")
    assert skill_el is not None
    gems = skill_el.findall("Gem")
    assert len(gems) >= 2
    assert all(g.attrib["level"] == "1" and g.attrib["quality"] == "0" for g in gems[1:])

    # Per-stage is_bm_cur: Late (ev_es) has Lavianga's Spirits, Chase (armour_bp) has Unused Mana Flask (Blood Magic)
    items_text = "\n".join(el.text or "" for el in root.findall("./Items/Item"))
    assert "Lavianga's Spirits" in items_text
    assert "Unused Mana Flask (Blood Magic)" in items_text

    # Union of L["asc_nodes"] | C["asc_nodes"] in build_solved_exile_json
    doc = eh.build_solved_exile_json(late_r, chase_r, "Test MAA", "https://poe.ninja/poe2/pob/test")
    passive_ids = {p["id"] for p in doc["passives"]}
    assert eh.HASH_TO_ID[asc_keys[0]] in passive_ids
    assert eh.HASH_TO_ID[asc_keys[1]] in passive_ids

    # stage_export.sync_pob_export: upload failure must NOT write xml_path or code_path to disk!
    def boom_upload(_code: str) -> str:
        raise RuntimeError("poe.ninja down")

    with (
        patch.object(stage_export._V, "validate_pob_xml_export", return_value=[]),
        pytest.raises(RuntimeError, match="poe.ninja down"),
    ):
        stage_export.sync_pob_links_and_manifest(
            xml_str,
            pob_dir=tmp_path,
            stem="should_not_exist",
            link_key="test_key",
            upload=True,
            upload_fn=boom_upload,
        )
    assert not (tmp_path / "should_not_exist.xml").exists()
    assert not (tmp_path / "should_not_exist.pob2.txt").exists()
    assert not (tmp_path / "pob_links.json").exists()

    # pob_compare._prepare: matches non-first <Gem> child & deep-copies config
    sample_xml = ET.fromstring(
        '<PathOfBuilding2><Build level="95"/>'
        '<Tree activeSpec="1"><Spec title="Test" nodes="1"/></Tree>'
        '<Items activeItemSet="1"><Item id="1">Rarity: RARE\nTest\nGreatsword</Item>'
        '<ItemSet id="1" weaponSet="1"><Slot name="Weapon 1" itemId="1"/></ItemSet></Items>'
        '<Skills activeSkillSet="1"><SkillSet id="1">'
        '<Skill enabled="true" set1="true"><Gem nameSpec="Heft"/><Gem nameSpec="Cyclone"/></Skill>'
        "</SkillSet></Skills></PathOfBuilding2>"
    )
    cfg_el = ET.fromstring('<Config><ConfigSet id="1"><Input name="foo" boolean="true"/></ConfigSet></Config>')
    out_bytes, idx, weapon = pob_compare._prepare(sample_xml, "Cyclone", cfg_el, stage=None)
    assert idx == 1
    assert weapon == 1
    assert b'nameSpec="Cyclone"' in out_bytes
    # Mutating appended config in sample_xml must NOT mutate original cfg_el
    appended_cfg = sample_xml.find("Config")
    assert appended_cfg is not None
    assert appended_cfg is not cfg_el
