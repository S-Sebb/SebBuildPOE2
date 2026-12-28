"""Focused regression tests for v12 core mechanics, gem, gear, jewel, special-variant, and export fixes."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

import pytest

from sebbuild_poe2 import pob_compare
from sebbuild_poe2.core import campaign_choices as cc
from sebbuild_poe2.core import ehp_gate, pob_ehp, scoring, skill_search, stage_export
from sebbuild_poe2.core import export_helpers as eh
from sebbuild_poe2.core import fun_comfort as fc
from sebbuild_poe2.core import gear_attributes as ga
from sebbuild_poe2.core import gear_search as gs
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import special_variants as sv
from sebbuild_poe2.core import support_families as sf
from sebbuild_poe2.core import support_search as ss
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_opt_helpers as toh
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
# 2. scoring.py
# ---------------------------------------------------------------------------


def test_scoring_capped_defense_tiebreak_handles_pos_inf_nan_and_neg_inf() -> None:
    assert scoring.capped_defense_tiebreak([math.inf]) == pytest.approx(scoring.MAX_DEFENSE_TIEBREAK_LOG)
    assert scoring.capped_defense_tiebreak([math.inf, 1.0]) == pytest.approx(scoring.MAX_DEFENSE_TIEBREAK_LOG / 2.0)
    assert scoring.capped_defense_tiebreak([float("nan"), -math.inf]) == pytest.approx(0.0)
    assert scoring.capped_defense_tiebreak([math.inf, float("nan")]) == pytest.approx(
        scoring.MAX_DEFENSE_TIEBREAK_LOG / 2.0
    )


# ---------------------------------------------------------------------------
# 3. ehp_gate.py
# ---------------------------------------------------------------------------


def test_ehp_gate_rejects_none_required_tiers_and_hashes_build_attributes() -> None:
    with pytest.raises(ValueError, match="Missing required PoB2 TotalEHP"):
        ehp_gate.assert_pob_ehp_values({"late": None, "chase": 20000.0})  # type: ignore[dict-item]
    with pytest.raises(ValueError, match="Missing required PoB2 TotalEHP"):
        ehp_gate.assert_pob_ehp_values({"late": 15000.0, "chase": None})  # type: ignore[dict-item]

    xml_a = (
        '<PathOfBuilding2><Build level="95" className="Monk"><PlayerStat stat="Life" value="2000"/></Build>'
        "<Tree/><Skills/><Items/><Config/><Notes>hello</Notes></PathOfBuilding2>"
    )
    xml_b = (
        '<PathOfBuilding2><Build level="98" className="Monk"><PlayerStat stat="Life" value="2000"/></Build>'
        "<Tree/><Skills/><Items/><Config/><Notes>hello</Notes></PathOfBuilding2>"
    )
    xml_c = (
        '<PathOfBuilding2><Build level="95" className="Monk"><PlayerStat stat="Life" value="9999"/></Build>'
        "<Tree/><Skills/><Items/><Config/><Notes>changed</Notes></PathOfBuilding2>"
    )
    assert ehp_gate.compute_raw_section_gameplay_hash(xml_a) != ehp_gate.compute_raw_section_gameplay_hash(xml_b)
    assert ehp_gate.compute_raw_section_gameplay_hash(xml_a) == ehp_gate.compute_raw_section_gameplay_hash(xml_c)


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
    active: list[tuple[float, float]] = [(5.0, 0.0)]
    assert sc.advance_mana_leech(active, 0.0, 5.0, 100.0, regen=0.0, flask_end=0.0, flask_rate=0.0) == 0.0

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
# 7. item_model.py, gear_attributes.py, gear_search.py
# ---------------------------------------------------------------------------


def test_item_model_gear_attributes_and_gear_search_fixes() -> None:
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    im.parse_mod_line("Regenerate 2.5% of maximum Life per second", False, False, loc, glob)
    im.parse_mod_line("+5 to Maximum Rage", False, False, loc, glob)
    assert glob["life_regen_pct"] == pytest.approx(2.5)
    assert glob["max_rage"] == pytest.approx(5.0)

    # Late rare attribute suffixes must be T2 (_tier >= 2)
    ring_tbl = im.load_mod_table("Rings")
    for k in ("str", "dex", "int"):
        af_name, _ = ga.RARE_ATTR_SUFFIX_BY_TIER["late"][k]
        assert int(ring_tbl[af_name]["_tier"]) >= 2

    # Gloves alias defaults to table=None and derives from item's own table/base (DEX/INT gloves).
    assert ga.DEFAULT_SLOT_ALIAS_MAP["gloves"] == ("Gloves1", None)
    dex_int_gloves = im.build_rare(
        "Gloves1",
        "Test Wraps",
        "Secured Wraps",
        "Gloves_dex_int",
        [("Virile", (120.0,)), ("of Magma", (38.0,))],
        tier="late",
    )
    by_slot = {"Gloves1": dex_int_gloves}
    ga.apply_decoupled_gear_attr_suffixes(
        by_slot,
        "gloves:int",
        tier="late",
        load_mod_table_fn=im.load_mod_table,
        build_rare_fn=im.build_rare,
        res_totals_fn=lambda: (130.0, 130.0, 130.0, 75.0),
    )
    assert any(a.mod_name == "of the Savant" for a in by_slot["Gloves1"].affixes)

    # rebalance_rare_resists: late Ele Res <= 38.0 (roll_policy compliant), Kalandra's Touch 2x delta!
    ring1 = im.build_rare(
        "Ring1",
        "Mirror Band",
        "Amethyst Ring",
        "Rings",
        [("Rotund", (108.0,)), ("of the Leviathan", (29.0,)), ("of the Jaguar", (29.0,))],
        tier="late",
    )
    kalandra = im.make_kalandras_touch(slot="Ring2")
    boots = im.build_rare(
        "Boots1",
        "Backup Boots",
        "Tasalian Greaves",
        "Boots_str",
        [("Virile", (125.0,)), ("of the Leviathan", (29.0,))],
        tier="late",
    )
    # Only cold_res is short by 70% (Ring1 opposite Kalandra's Touch gets +38% * 2 = +76% >= 70%!).
    rebalanced = ga.rebalance_rare_resists(
        [ring1, kalandra, boots],
        tier="late",
        is_ci=True,
        aggregate_fn=lambda _its: {"global": {"fire_res": 70.0, "cold_res": 0.0, "light_res": 70.0, "chaos_res": 75.0}},
        ele_target=70.0,
        candidate_slots=("Ring1", "Boots1"),
    )
    rb_ring1 = next(it for it in rebalanced if it.slot == "Ring1")
    rb_boots = next(it for it in rebalanced if it.slot == "Boots1")
    cold_affs = [a for a in rb_ring1.affixes if "ColdResistance" in a.families]
    assert cold_affs and cold_affs[0].values[0] == pytest.approx(38.0)
    # Because Kalandra's Touch mirrors Ring1 2x (2 * 38 = 76 >= 70), Boots1 should NOT be touched!
    assert not any("ColdResistance" in a.families for a in rb_boots.affixes)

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
# 9. special_variants.py
# ---------------------------------------------------------------------------


def test_special_variants_all_v12_fixes() -> None:
    # 1. Vaal Arcanist's Infuser registered in SPECIAL_CURRENCY_RULES
    assert "Vaal Arcanist's Infuser" in sv.SPECIAL_CURRENCY_RULES
    assert set(sv.SPECIAL_CURRENCY_RULES["Vaal Arcanist's Infuser"].allowed_item_classes) == {
        "Sceptres",
        "Staves",
        "Wands",
    }

    # 2. Sanctification regex handles signed negative affix values
    base_item = im.build_rare("Ring1", "Neg Test", "Amethyst Ring", "Rings", [], tier="chase")
    base_item.affixes.append(
        im.ValidatedAffix(
            table="Rings",
            mod_name="NegTest",
            gen="S",
            level=70,
            families=("MaximumRage",),
            values=(-15.0,),
            text="-15 to Maximum Rage",
            affix_tier=2,
        )
    )
    sanct_var = sv.SpecialVariantCandidate(
        variant_id="test_neg_sanct",
        display_name="Test Sanct",
        archetypes=("maa_sword",),
        slot="Ring1",
        item_name="Neg Test",
        base_name="Amethyst Ring",
        item_class="Rings",
        rarity="Rare",
        mechanism="sanctification",
        currency_used=("Omen of Sanctification", "Divine Orb"),
        min_tier="chase",
        added_lines=(),
        stat_deltas={"sanctify_multiplier": 1.08},
        is_corrupted=False,
        is_sanctified=True,
        pricing=sv._deferred_pricing(),
    )
    sanct_out = sv.apply_special_variant(base_item, sanct_var, tier="chase")
    assert sanct_out.affixes[0].values == (-16.0,)
    assert sanct_out.affixes[0].text == "-16 to Maximum Rage"
    assert sanct_out.computed_global["max_rage"] == pytest.approx(-16.0)

    # 3. Negative / NaN / inf prices rejected in validate_market_evidence_record & _price_from_snapshot
    bad_rec = {
        "query_filters": {"q": 1},
        "price_div": -5.0,
        "full_prices_div": [-5.0, -5.0, -5.0],
        "anonymized_listings": [{"price_div": -5.0, "corrupted": True}] * 3,
    }
    errs_bad = sv.validate_market_evidence_record(bad_rec)
    assert any("negative or non-finite" in e for e in errs_bad)

    fake_snap = {
        "league": "test",
        "snapshot_date": "2026-12-16",
        "base_uniques": {},
        "variants": {
            "bad_price_var": {
                "query_filters": {"q": 1},
                "listing_count": 3,
                "anonymized_listings": [
                    {"price_div": -1.0, "corrupted": True},
                    {"price_div": float("nan"), "corrupted": True},
                    {"price_div": float("inf"), "corrupted": True},
                ],
            }
        },
    }
    with patch.object(sv, "load_market_snapshot", return_value=fake_snap):
        ev = sv._price_from_snapshot("bad_price_var")
        assert ev.status == "unpriced_what_if"
        assert ev.price_div is None

    # 4. match_mod_line_to_templates per-index reduced/slower inversion at index 1
    tmpl = "+(10—20) to Strength, (-15—15)% reduced Cooldown Recovery Rate"
    matched, errs_m = sv.match_mod_line_to_templates("+15 to Strength, 10% increased Cooldown Recovery Rate", [tmpl])
    assert matched == tmpl
    assert errs_m == []

    # 5. Mageblood 4 Legacy of ... validation rejects bogus Legacy lines
    mb_bad = {
        "corrupted": True,
        "enchant_mods": ["+1 to Maximum Endurance Charges"],
        "explicit_mods": [
            "All Mage's Legacies have 40% increased effect per duplicate Mage's Legacy you have",
            "Legacy of Diamond",
            "Legacy of Quicksilver",
            "Legacy of Bismuth",
            "Legacy of FakeBogus",
        ],
    }
    assert (
        sv.verify_listing_template_multiset(
            mb_bad,
            mechanism="ordinary_vaal_enchant",
            item_name="Mageblood",
            item_class="Belts",
            base_name="Utility Belt",
            added_lines=("+1 to Maximum Endurance Charges",),
        )
        != []
    )
    mb_good = {
        "corrupted": True,
        "enchant_mods": ["+1 to Maximum Endurance Charges"],
        "explicit_mods": [
            "All Mage's Legacies have 40% increased effect per duplicate Mage's Legacy you have",
            "Legacy of Diamond",
            "Legacy of Diamond",
            "Legacy of Quicksilver",
            "Legacy of Bismuth",
        ],
    }
    assert (
        sv.verify_listing_template_multiset(
            mb_good,
            mechanism="ordinary_vaal_enchant",
            item_name="Mageblood",
            item_class="Belts",
            base_name="Utility Belt",
            added_lines=("+1 to Maximum Endurance Charges",),
        )
        == []
    )

    # 6. audit_variant_sim_support builds baselines for Fidelio/Blood Price/Sorrowshroud and fails closed on Agnar & unparseable lines
    catalog = sv.get_all_special_variants()
    aud_fid = sv.audit_variant_sim_support(catalog["fidelio_vaal_spirit_26"], {"spirit"})
    assert aud_fid.audited_from_finalized_item is True
    assert "fidelio_curtain_call" in aud_fid.retained_effects
    assert aud_fid.is_fully_supported is False

    aud_bp = sv.audit_variant_sim_support(catalog["blood_price_vaal_spirit_26"], {"spirit"})
    assert aud_bp.audited_from_finalized_item is True
    assert "blood_magic" in aud_bp.retained_effects
    assert "blood_price_pct" in aud_bp.retained_effects
    assert aud_bp.is_fully_supported is False

    aud_ss = sv.audit_variant_sim_support(catalog["sorrowshroud_vaal_max_ele_res_1pct"], {"max_fire_res"})
    assert aud_ss.audited_from_finalized_item is True
    assert "infinite_shades" in aud_ss.retained_effects
    assert aud_ss.is_fully_supported is False

    aud_ag = sv.audit_variant_sim_support(catalog["agnar_vaal_as_7pct"], {"local_aps_pct"})
    assert aud_ag.is_fully_supported is False

    unparseable_rare = sv.SpecialVariantCandidate(
        variant_id="test_unparseable",
        display_name="Test Unparseable",
        archetypes=("maa_sword",),
        slot="Ring1",
        item_name="Rare Ring",
        base_name="Amethyst Ring",
        item_class="Rings",
        rarity="Rare",
        mechanism="ordinary_vaal_enchant",
        currency_used=("Vaal Orb",),
        min_tier="chase",
        added_lines=("Grants totally unmodeled mystery aura",),
        stat_deltas={"spirit": 10.0},
        pricing=sv._deferred_pricing(),
    )
    aud_unp = sv.audit_variant_sim_support(unparseable_rare, {"spirit"})
    assert aud_unp.is_fully_supported is False
    assert any(k.startswith("unparsed_mod:") for k in aud_unp.unsupported_effects)

    # 7. get_all_special_variants calls _price_from_snapshot once per variant (no double calls)
    sv.get_all_special_variants.cache_clear()
    real_fn = sv._price_from_snapshot
    call_count = 0

    def spy_price(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return real_fn(*args, **kwargs)

    with patch.object(sv, "_price_from_snapshot", side_effect=spy_price):
        cat2 = sv.get_all_special_variants()
    assert call_count == len(cat2)

    # 8. validate_special_variant calls validate_ordinary_corruption unconditionally for architect_double_corrupt
    arch_bad = sv.SpecialVariantCandidate(
        variant_id="test_arch_amulet_socket",
        display_name="Bad Architect Amulet Socket",
        archetypes=("maa_sword",),
        slot="Amulet1",
        item_name="Hinekora's Sight",
        base_name="Stellar Amulet",
        item_class="Amulets",
        rarity="Unique",
        mechanism="architect_double_corrupt",
        currency_used=("Architect's Orb",),
        min_tier="chase",
        added_lines=(),
        extra_sockets=1,
        is_corrupted=True,
        pricing=sv._deferred_pricing(),
    )
    assert sv.validate_special_variant(arch_bad) != []

    # 9. ordinary_vaal_socket caps at min(hard_cap, corrupted_cap) (Dagger corrupted_cap=2, hard_cap=3)
    dagger_2sock = im.build_rare(
        "Weapon1",
        "Two Sock Dagger",
        "Honed Dagger",
        "Daggers",
        [("Merciless", (175.0,))],
        augments=["Perfect Iron Rune (Weapon)", "Greater Iron Rune (Weapon)"],
    )
    with pytest.raises(ValueError, match="hard socket cap"):
        sv.apply_special_variant(
            dagger_2sock,
            catalog["rare_dagger_vaal_extra_socket"],
            tier="chase",
            extra_augment="Iron Rune (Weapon)",
        )


# ---------------------------------------------------------------------------
# 10. fun_comfort.py, campaign_choices.py, validators.py, tree_opt_helpers.py
# ---------------------------------------------------------------------------


def test_fun_comfort_campaign_choices_validators_and_tree_opt_fixes() -> None:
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

    # build_feasible_damage_ref must NOT fabricate expedition_clear_dps = clear_dps for None entries
    ref_out, used_unified, _ = fc.build_feasible_damage_ref(
        "late",
        [(100.0, 500.0, None), (90.0, 100.0, 100.0)],
        boss_metric="boss",
        clear_metric="clear",
        expedition_clear_metric="exp",
    )
    assert used_unified is True
    assert ref_out.expedition_clear_dps == pytest.approx(100.0)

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

    # tree_opt_helpers: asymmetric backfill in _build_realistic_standard_rare (1P + 2S -> 3 mods in late)
    jw = toh._build_realistic_standard_rare(
        "Emerald",
        "1000",
        prefix_keys=("inc_attack",),
        suffix_keys=("inc_as", "inc_crit_dmg"),
        tier="late",
    )
    assert jw is not None
    assert len(jw.mods) == 3
    assert sum(1 for m in jw.mods if m.affix_type == "prefix") == 1
    assert sum(1 for m in jw.mods if m.affix_type == "suffix") == 2

    # Non-numeric node IDs sort safely without ValueError
    nn_adj = {"root_a": ["n_b", "10"], "n_b": ["root_a", "n_c"], "10": ["root_a"], "n_c": ["n_b"]}
    nn_meta = {k: {} for k in nn_adj}
    nn_paths = toh.bfs_shortest_paths_to_targets(
        {"root_a"}, {"n_c"}, root="root_a", adj=nn_adj, nodes_meta=nn_meta, max_hops=5
    )
    assert nn_paths["n_c"] == ["n_b", "n_c"]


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
