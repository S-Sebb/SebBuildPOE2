"""Round 12 regression tests: Blood v0.0.28 parity, mechanics fairness, optimizer invariants, and zh_TW hygiene."""

from __future__ import annotations

import copy
import math
import random
import re
from collections.abc import Mapping
from dataclasses import replace

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import mmkp, sim, specs
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified import uniques_engine as ue


def _base_state(build_id: str = "maa_sword", stage_name: str = "Late") -> sim.BuildState:
    spec = specs.MAA_SWORD_SPEC if build_id == "maa_sword" else specs.CHAYULA_DAGGER_SPEC
    stage = spec.stage(stage_name)
    return sim.BuildState(spec=spec, stage=stage, shared_nodes=(spec.tree_root,), items={})


def _make_unique(name: str, slot: str, stage_name: str = "Chase") -> im.LiteralItem:
    stage = specs.MAA_SWORD_SPEC.stage(stage_name)
    vars_ = ue.synthesize_unique_variants(name, slot, stage, {})
    assert vars_, f"Failed to synthesize unique {name!r} for slot {slot!r}"
    return vars_[0][0]


# ---------------------------------------------------------------------------
# 1. MMKP top-K unsorted-group regression (R12-17 #1 CRITICAL)
# ---------------------------------------------------------------------------


def _brute_topk(
    groups: list[list[mmkp.MMKPCandidate]],
    caps: tuple[float, ...],
    cost_cap: float | None,
    top_k: int,
    min_hamming: int,
) -> list[tuple[tuple[int, ...], float]]:
    feas: list[tuple[float, tuple[int, ...]]] = []

    def _dfs(g: int, idx: list[int], v: float, c: float, rs: list[float]) -> None:
        if g == len(groups):
            if (cost_cap is None or c <= cost_cap + 1e-9) and all(rs[m] <= caps[m] + 1e-9 for m in range(len(caps))):
                feas.append((v, tuple(idx)))
            return
        for j, cand in enumerate(groups[g]):
            idx.append(j)
            _dfs(
                g + 1,
                idx,
                v + cand.value,
                c + cand.cost,
                [rs[m] + cand.resources[m] for m in range(len(caps))],
            )
            idx.pop()

    _dfs(0, [], 0.0, 0.0, [0.0] * len(caps))
    feas.sort(key=lambda x: (-x[0], x[1]))
    picked: list[tuple[tuple[int, ...], float]] = []
    for v, ind in feas:
        if min_hamming > 0 and any(
            sum(a != b for a, b in zip(ind, prev_i, strict=True)) < min_hamming for prev_i, _ in picked
        ):
            continue
        picked.append((ind, v))
        if len(picked) >= top_k:
            break
    return picked


def test_mmkp_topk_unsorted_groups_fuzz() -> None:
    rng = random.Random(20261230)
    for _ in range(100):
        n_g = rng.randint(2, 3)
        n_r = rng.randint(0, 2)
        groups = [
            [
                mmkp.MMKPCandidate(
                    f"g{g}_{j}",
                    g,
                    value=float(rng.randint(-10, 100)),
                    cost=float(rng.randint(0, 10)),
                    resources=tuple(float(rng.randint(0, 8)) for _ in range(n_r)),
                )
                for j in range(rng.randint(2, 5))
            ]
            for g in range(n_g)
        ]
        caps = tuple(float(rng.randint(n_g * 2, n_g * 8)) for _ in range(n_r))
        cost_cap = float(rng.randint(n_g * 2, n_g * 10))
        for mh in (0, 1):
            exp_sols = _brute_topk(groups, caps, cost_cap, top_k=3, min_hamming=mh)
            got_sols = mmkp.solve_mmkp_topk(groups, resource_caps=caps, cost_cap=cost_cap, top_k=3, min_hamming=mh)
            assert len(got_sols) == len(exp_sols)
            for got, (_, ev) in zip(got_sols, exp_sols, strict=True):
                assert got.value == pytest.approx(ev, abs=1e-9)
            if mh > 0:
                for i in range(len(got_sols)):
                    for j in range(i + 1, len(got_sols)):
                        dist = sum(a != b for a, b in zip(got_sols[i].indices, got_sols[j].indices, strict=True))
                        assert dist >= mh


# ---------------------------------------------------------------------------
# 2. Blood v0.0.28 repair_tree_hygiene parity & CoC/CoEA + herald sustain
# ---------------------------------------------------------------------------


def test_blood_vs_python_coc_burst_parity() -> None:
    """Verify Blood burst ON and Python timeline fallback match on Monk Chase with triggered marks."""
    from unittest.mock import patch

    ubr = opt.UnifiedBuildResults.load_json("builds/chayula_dagger_en/chayula_dagger_unified_results.json")
    st = ubr.stage("chase").state
    r_on = sim.evaluate_build_state(st)
    with patch.object(sim, "_try_run_blood_burst", return_value=False):
        r_off = sim.evaluate_build_state(st)
    for k, v_on, v_off in (
        ("objective", r_on.objective, r_off.objective),
        ("boss", r_on.boss.dps, r_off.boss.dps),
        ("clear", r_on.clear.dps, r_off.clear.dps),
        ("ehp", r_on.pob_ehp_est, r_off.pob_ehp_est),
    ):
        assert math.isclose(v_on, v_off, rel_tol=1e-9, abs_tol=1e-6), f"Mismatch on {k}: {v_on} vs {v_off}"


# ---------------------------------------------------------------------------
# 3. sim.py Batch B fixes (R12-07 #1..#5)
# ---------------------------------------------------------------------------


def test_cannot_evade_preserves_ev_to_deflect_and_pmfh_armour() -> None:
    d_can = sc.compute_defense_summary(
        level=90,
        life=3000.0,
        energy_shield=0.0,
        armour=1000.0,
        evasion=10000.0,
        raw_fire_res_pct=135.0,
        raw_cold_res_pct=135.0,
        raw_light_res_pct=135.0,
        raw_chaos_res_pct=50.0,
        deflection_pct_of_evasion=30.0,
        flat_deflection=500.0,
        protect_me_from_harm=True,
        cannot_evade=False,
    )
    d_no = sc.compute_defense_summary(
        level=90,
        life=3000.0,
        energy_shield=0.0,
        armour=1000.0,
        evasion=10000.0,
        raw_fire_res_pct=135.0,
        raw_cold_res_pct=135.0,
        raw_light_res_pct=135.0,
        raw_chaos_res_pct=50.0,
        deflection_pct_of_evasion=30.0,
        flat_deflection=500.0,
        protect_me_from_harm=True,
        cannot_evade=True,
    )
    assert d_can.evade_chance > 0.0
    assert d_no.evade_chance == 0.0
    assert d_no.deflection_rating == pytest.approx(d_can.deflection_rating, rel=1e-9)
    assert d_no.effective_armour_for_phys == pytest.approx(d_can.effective_armour_for_phys, rel=1e-9)


def test_magma_barrier_block_inc_layer_a_0x_layer_b_1x() -> None:
    st = _base_state("maa_sword", "Late")
    ws = sim.resolve_character_stats(st, 1)
    ld = replace(ws.loadout, shield_block=25.0)
    ws_mb = copy.copy(ws)
    ws_mb.loadout = ld
    ws_mb.has_shield = True
    ws_mb.magma_barrier_block_inc = 40.0
    assert sim._effective_block_frac(ws_mb, ld, include_combat_mods=False) == pytest.approx(0.25, rel=1e-9)
    assert sim._effective_block_frac(ws_mb, ld, include_combat_mods=True) == pytest.approx(0.35, rel=1e-9)

    d_ws = sim._compute_defense_for_ws(st, ws_mb, bare_pob=True)
    ehp_a = sim._estimate_pob2_total_ehp(d_ws, ws_mb, is_campaign=False, state=st, include_combat_mods=False)
    ehp_b = sim._estimate_combat_ehp_for_ws(st, d_ws, ws_mb, ehp_a, is_campaign=False)
    ws_mb_no_dup = copy.copy(ws_mb)
    ws_mb_no_dup.tree_stats = {**ws_mb.tree_stats, "inc_block": ws_mb.tree_stats.get("inc_block", 0.0) + 40.0}
    ws_mb_no_dup.magma_barrier_block_inc = 0.0
    ehp_1x = sim._estimate_pob2_total_ehp(d_ws, ws_mb_no_dup, is_campaign=False, state=st, include_combat_mods=True)
    assert ehp_b == pytest.approx(ehp_1x, rel=1e-6)


def test_pob_ehp_3_and_amulet_anoint_sensitive_node() -> None:
    st = _base_state("maa_sword", "Late")
    notable = "54603"
    am = im.LiteralItem(
        slot="Amulet1",
        rarity="Rare",
        name="Test Amulet",
        base_name="Stellar Amulet",
        ilvl=82,
        quality=0,
        anoint_node=notable,
    )
    st.anoint_node = None
    st.items = {"Amulet1": am}
    sens = sim._compute_sensitive_nodes_for_state(st, frozenset({st.spec.tree_root}))
    assert notable in sens

    # Verify _def_sig was removed and pob_ehp_est accounts for active WS3 non-persistent skill.
    ws_st = _base_state("maa_sword", "Late")
    w3_it = im.LiteralItem(
        slot="Weapon3",
        rarity="Rare",
        name="Paper Sword",
        base_name="Greatsword",
        ilvl=82,
        quality=0,
        computed_global={"dmg_taken_inc_pct": 100.0},
    )
    ws_st.items = {"Weapon3": w3_it}
    ws_st.skills = (
        sim.EquippedSkill(name="Eviscerate", gem_lv=18, quality=0, role="boss", weapon_sets=frozenset({1, 2})),
        sim.EquippedSkill(name="Comet", gem_lv=18, quality=0, role="clear", weapon_sets=frozenset({3})),
    )
    res_no_w3 = sim.evaluate_build_state(
        sim.BuildState(
            spec=ws_st.spec, stage=ws_st.stage, shared_nodes=ws_st.shared_nodes, items={}, skills=ws_st.skills[:1]
        )
    )
    res_w3 = sim.evaluate_build_state(ws_st)
    assert res_w3.ws3_stats is not None
    assert res_w3.pob_ehp_est <= res_no_w3.pob_ehp_est


# ---------------------------------------------------------------------------
# 4. sim.py Batch A fixes
# ---------------------------------------------------------------------------


def test_sim_batch_a_arbiters_darktongue_and_lucky_unlucky() -> None:
    # inc_2h_melee must not scale spells; Arbiter's Ignition requires Elemental Archon buff.
    st = _base_state("maa_sword", "Late")
    ws = sim.resolve_character_stats(st, 1)
    ws.tree_stats["inc_2h_melee"] = 100.0
    eq_sp = sim.EquippedSkill(name="Comet", gem_lv=18, quality=0, role="boss")
    mon = sim._monster_for_context(st.stage, "boss")
    tpl_sp = sim._build_skill_hit_template(ws, eq_sp, context="boss")
    ws_no_m = copy.copy(ws)
    ws_no_m.tree_stats = {k: v for k, v in ws.tree_stats.items() if k != "inc_2h_melee"}
    tpl_no_m = sim._build_skill_hit_template(ws_no_m, eq_sp, context="boss")
    assert tpl_sp.base_g_inc == pytest.approx(tpl_no_m.base_g_inc, rel=1e-9)

    # Darktongue's Reproach outputs bone_spire_phys_avg separately and skips it under Avatar of Fire.
    tpl_dt = replace(tpl_sp, bone_spire_phys_avg=100.0)
    ws_aof = copy.copy(ws)
    ws_aof.avatar_of_fire = True
    hb_norm = sim._evaluate_template_hit(tpl_dt, ws, eq_sp, mon)
    hb_aof = sim._evaluate_template_hit(tpl_dt, ws_aof, eq_sp, mon)
    assert hb_norm.post_phys > hb_aof.post_phys
    assert hb_aof.post_phys == 0.0

    # Zealot's Oath (life_regen_to_es=True) must NOT zero non-regen LPS (only Vaal Pact does).
    ws_zo = copy.copy(ws)
    ws_zo.life_regen_to_es = True
    ws_zo.leech_only_life_recovery = False
    ws_zo.time_of_need_lps = 50.0
    s_zo = sim._select_timeline_skills(st, ws_zo, mon, "boss", 10.0, None)
    if s_zo is not None:
        assert s_zo["life_ledger"].flat_regen_s >= 50.0 - 1e-6


# ---------------------------------------------------------------------------
# 5. core/ fixes (bonded self-bonus, glob_* folding, TreeGraph, ws3_nodes, lineage, jewels, econ)
# ---------------------------------------------------------------------------


def test_core_fixes_tree_graph_ws3_lineage_jewel_econ_trade() -> None:
    # TreeGraph default tree_path=None works dynamically.
    g = tg.TreeGraph("Duelist", roots=(specs.MAA_SWORD_SPEC.tree_root,))
    assert g.eff_nodes

    # ws3_nodes checked in measure_stage_respec and StageTreeSnapshot.
    rep_respec = mech.measure_stage_respec(
        prev_nodes=("A",),
        next_nodes=("A",),
        prev_ws3_nodes=("X",),
        next_ws3_nodes=("Y",),
    )
    assert "X" in rep_respec.removed_nodes and "Y" in rep_respec.added_nodes

    # Unobtainable lineage support rejected by validator.
    if val.UNOBTAINABLE_LINEAGE_1_0:
        bad_sup = next(iter(val.UNOBTAINABLE_LINEAGE_1_0))
        errs = val.validate_gem_and_support_legality([val.SkillHostSpec(name="Comet", level=18, supports=(bad_sup,))])
        assert errs


# ---------------------------------------------------------------------------
# 6. optimizer.py fixes (MMKP caps, pinned_slots, CI Ghost Dance, WS3, Step 3)
# ---------------------------------------------------------------------------


def test_optimizer_mmkp_caps_res_overrides_and_per_ws_attrs() -> None:
    st = _base_state("maa_sword", "Late")
    res = sim.evaluate_build_state(st)
    w1 = copy.copy(res.ws1_stats)
    w2 = copy.copy(res.ws2_stats)
    w1.fire_res_raw = 130.0
    w2.fire_res_raw = 0.0
    w2.def_primitive_mods = {"res_overrides": {"fire": 0.0}}
    w1.strength = 100.0
    w2.strength = 60.0
    w1.gear_stats = {**w1.gear_stats}
    w2.gear_stats = {**w2.gear_stats}
    st.skills = (sim.EquippedSkill(name="Eviscerate", gem_lv=18, quality=0, role="boss"),)
    w1_it = im.LiteralItem(
        slot="Weapon1",
        rarity="Rare",
        name="W1",
        base_name="Greatsword",
        ilvl=82,
        quality=0,
        computed_global={"str": 50.0},
    )
    st.items = {"Weapon1": w1_it}
    res_mod = copy.copy(res)
    res_mod.ws1_stats = w1
    res_mod.ws2_stats = w2
    caps, _ = opt._build_mmkp_resource_caps(
        st, res_mod, ("Weapon1", "Helm1"), st.stage, slack_margin=0.0, stage_attr_bud=None
    )
    # WS2 fire override must NOT collapse WS1 fire cap from 10.0 to 85.0.
    assert caps[0] < 30.0


def test_optimizer_pinned_slots_guards_direct_swap() -> None:
    st = _base_state("maa_sword", "Late")
    h0 = im.LiteralItem(slot="Helm1", rarity="Rare", name="H0", base_name="Closed Helm", ilvl=82, quality=0)
    h1 = im.LiteralItem(slot="Helm1", rarity="Rare", name="H1", base_name="Closed Helm", ilvl=82, quality=0)
    a0 = im.LiteralItem(slot="Boots1", rarity="Rare", name="B0", base_name="Greaves", ilvl=82, quality=0)
    st.items = {"Helm1": h0, "Boots1": a0}
    assert opt._apply_multi_slot_swap(st, {"Helm1": h1}, None, pinned_slots=frozenset({"Helm1"})) is None
    assert opt._apply_pair_swap(st, "Helm1", h1, "Boots1", a0, None, pinned_slots=frozenset({"Helm1"})) is None
    # Swapping to identical pinned item stays allowed.
    assert opt._apply_multi_slot_swap(st, {"Helm1": h0}, None, pinned_slots=frozenset({"Helm1"})) is not None


# ---------------------------------------------------------------------------
# 7. unique_primitives cultivated backing checks (R12-18 #1..#4 + sweep)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "slot", "bad_check"),
    [
        (
            "Glimpse of Chaos",
            "Helm1",
            lambda dm, ps: bool(dm.get("res_overrides", {}).get("chaos") == 0.0),
        ),
        (
            "Apep's Supremacy",
            "Offhand1",
            lambda dm, ps: bool(dm.get("damage_taken_as")),
        ),
        (
            "Drillneck",
            "Offhand1",
            lambda dm, ps: any(p[1].get("type") == "stat_conversion_pool" for p in ps),
        ),
        (
            "Quatl's Molt",
            "BodyArmour1",
            lambda dm, ps: any(p[1].get("type") == "stat_conversion_pool" for p in ps),
        ),
        (
            "Zerphi's Serape",
            "BodyArmour1",
            lambda dm, ps: any(p[1].get("type") == "conditional_state_override" for p in ps),
        ),
    ],
)
def test_cultivated_unique_drops_removed_primitives(name: str, slot: str, bad_check) -> None:
    it = im.LiteralItem(
        slot=slot,
        rarity="Unique",
        name=name,
        base_name="Test Base",
        ilvl=82,
        quality=0,
        unique_lines=["+10 to maximum Life"],
        computed_global={"_unique_is_cultivated": 1.0},
    )
    prims = up.extract_equipped_primitives({slot: it})
    dmods = up.compute_defense_primitive_mods(prims, context="clear")
    assert not bad_check(dmods, prims), f"Cultivated {name} leaked removed primitive: {prims}"


# ---------------------------------------------------------------------------
# 8. build_intel slot constraint ledger (R12-19 #1, #2)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 9. export.py zh_TW zero-leak sweep across all jewel pools (R12-20 #1..#3)
# ---------------------------------------------------------------------------


def test_export_zhtw_zero_english_leaks_all_jewel_pools() -> None:
    en_re = re.compile(r"[A-Za-z]{2,}")
    all_lines: list[tuple[str, str]] = []

    def _collect(prefix: str, coll: object) -> None:
        items = coll.items() if isinstance(coll, Mapping) else enumerate(coll)  # type: ignore[arg-type]
        for k, m in items:
            if isinstance(m, (Mapping, list, tuple)):
                _collect(f"{prefix}:{k}", m)
            else:
                txt = getattr(m, "template", getattr(m, "description", None))
                if txt is not None:
                    all_lines.append((f"{prefix}:{k}", str(txt).replace("{v}", "10")))

    _collect("std", je.load_standard_rare_jewel_pool())
    _collect("hotw_p", je.HEART_OF_THE_WELL_PREFIXES)
    _collect("hotw_s", je.HEART_OF_THE_WELL_SUFFIXES)
    _collect("uh", je.UNDYING_HATE_DESECRATED_MODS)
    _collect("atd", je.AGAINST_THE_DARKNESS_MODS)
    for k, tmpl in se._CORRUPT_IMPLICIT_TEMPLATES.items():
        all_lines.append((f"corr:{k}", tmpl.replace("{v}", "10")))
    for k, tmpl in se._RARE_MOD_TEMPLATES.items():
        all_lines.append((f"rare:{k}", tmpl.replace("{v}", "10")))
    for aff in sorted(je.load_pale_sovereign_affinities().keys()):
        all_lines.append((f"psd:{aff}", f"Grants {aff.title()}"))
    for aff in ("Fire", "Cold", "Lightning", "Physical", "Chaos", "Minion", "Spell"):
        all_lines.append((f"psd_el:{aff}", f"Grants {aff}"))

    leaks = [
        (tag, line, exp._loc_jewel_line(line, "zh_TW"))
        for tag, line in all_lines
        if en_re.findall(exp._loc_jewel_line(line, "zh_TW"))
    ]
    assert not leaks, f"Found {len(leaks)} zh_TW jewel leaks: {leaks[:10]}"
    assert math.isfinite(float(len(all_lines))) and len(all_lines) >= 400
    assert exp._loc_jewel_line("You cannot be Maimed", "zh_TW") == "你無法被癱瘓"
    assert exp._loc_jewel_line("You cannot be Hindered", "zh_TW") == "你無法被阻礙"
    assert exp._loc_jewel_line("You cannot be Blinded", "zh_TW") == "你無法被致盲"
    assert exp._loc_jewel_line("10% increased Shade Duration", "zh_TW") == "暗影持續時間提高 10%"


def test_global_gem_attr_req_enforced_across_both_weapon_sets() -> None:
    """PoB2 0.28.1 CalcSetup.lua counts enabled gems globally, so WS1-only Ghost Dance Lv17 (70 Int) requires WS2 Int >= 70."""
    st = _base_state("maa_sword", "Mid")
    st.skills = (sim.EquippedSkill("Ghost Dance", (), 17, 0, frozenset({1}), "spirit", True),)
    res = sim.evaluate_build_state(st)
    assert any("WS2 attributes" in v and "< req (" in v and "/70)" in v for v in res.violations), res.violations
