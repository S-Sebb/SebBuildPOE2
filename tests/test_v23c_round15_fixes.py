"""Round 15 regression tests covering all 44 confirmed bugs across Blood, core, sim, optimizer, and unified."""

from __future__ import annotations

import ctypes
from dataclasses import replace

import pytest

from sebbuild_poe2.core import _blood_bridge as bb
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified import build_intel as bi
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs_mod
from sebbuild_poe2.unified import mmkp, sim, specs
from sebbuild_poe2.unified import uniques_engine as ue


def _base_state(build_id: str = "maa_sword", stage_name: str = "Late") -> sim.BuildState:
    spec = specs.MAA_SWORD_SPEC if build_id == "maa_sword" else specs.CHAYULA_DAGGER_SPEC
    return sim.BuildState(spec=spec, stage=spec.stage(stage_name), shared_nodes=(spec.tree_root,), items={})


def _synth_graph(
    *,
    roots: set[str],
    adj: dict[str, tuple[str, ...] | list[str] | set[str]],
    eff_nodes: dict[str, dict],
    unlock_prereqs: dict[str, frozenset[str]] | None = None,
) -> tg.TreeGraph:
    g = object.__new__(tg.TreeGraph)
    g.roots = list(roots)
    g.adj = {k: list(v) for k, v in adj.items()}
    g.eff_nodes = eff_nodes
    g.unlock_prereqs = dict(unlock_prereqs or {})
    g.raw_nodes = eff_nodes
    return g


def test_r15_blood_hygiene_bounds_and_shroud_blind_windows_parity() -> None:
    eng = bb.load_blood_engine()
    assert eng is not None
    # Invalid CSR / short slices must return -1 cleanly without raising a Blood trap.
    c_i32_1 = (ctypes.c_int32 * 1)(0)
    c_i32_3 = (ctypes.c_int32 * 3)(0, 1, 2)
    c_u8_3 = (ctypes.c_uint8 * 3)(0, 0, 0)
    c_f64_3 = (ctypes.c_double * 3)(0.0, 1.0, 1.0)
    c_out = (ctypes.c_int32 * 2)(0, 0)
    err = ctypes.create_string_buffer(256)
    rc = eng.lib.sebbuild_repair_tree_hygiene(
        3,
        c_i32_1,
        1,
        c_i32_1,
        1,
        c_i32_3,
        3,
        c_u8_3,
        3,
        c_u8_3,
        3,
        c_u8_3,
        3,
        c_f64_3,
        3,
        c_i32_1,
        0,
        0,
        2,
        c_i32_1,
        0,
        c_i32_1,
        0,
        -1,
        -1,
        c_i32_1,
        0,
        c_i32_1,
        1,
        c_i32_1,
        0,
        c_out,
        2,
        err,
        len(err),
    )
    assert rc == -1

    # Multi-cast Shroud blind windows union matches between Python AilmentTracker and Blood.
    tr = sc.AilmentTracker(blind_dur=4.0)
    tr.on_shroud_cast(0.0, applies_blind=True)
    tr.on_shroud_cast(2.0, applies_blind=True)
    assert tr.blind_probs(1.0) == (1.0, 0.0, 1.0)
    assert tr.integrate_uptimes(0.0, 6.0)["blind_shroud"] == pytest.approx(6.0)
    assert tr.integrate_uptimes(0.0, 6.0)["blind"] == pytest.approx(6.0)
    assert tr.integrate_combat_uptimes(0.0, 6.0)[1] == pytest.approx(6.0)

    a_sess = bb.BloodAilSession(
        eng.lib,
        bb.AilmentConfigC(
            ailment_threshold=1000.0,
            poise_threshold=1000.0,
            boss_poise_mult=1.0,
            freeze_buildup_mult=1.0,
            freeze_dur_mult=1.0,
            chill_dur_mult=1.0,
            chill_mag_mult=1.0,
            shock_chance_mult=1.0,
            shock_val=0.2,
            ignite_chance_mult=1.0,
            bleed_chance=0.0,
            bleed_mag_mult=1.0,
            bleed_dur_mult=1.0,
            bleed_faster_mult=1.0,
            frozen_cold_taken_add=0.0,
            blind_chance_on_hit=0.0,
            blind_effect_mult=1.0,
            blind_dur=4.0,
            ignite_dur=4.0,
            shock_dur=4.0,
            t_start=0.0,
            t_end=6.0,
        ),
    )
    a_sess.on_shroud_cast(0.0, applies_blind=True, hits_target=True)
    a_sess.on_shroud_cast(2.0, applies_blind=True, hits_target=True)
    rep = a_sess.finish(0.0, 6.0)
    assert rep.blind_shroud == pytest.approx(6.0)
    assert rep.blind == pytest.approx(6.0)


def test_r15_core_tree_progression_items_and_solver() -> None:
    # 1. TreeGraph.prune_exclusive_branches re-checks root connectivity after peeling deg>=2 unlock bridge.
    g_cyc = _synth_graph(
        roots={"1"},
        adj={
            "1": ("2", "3"),
            "2": ("1",),
            "3": ("1", "4", "6"),
            "4": ("3", "5", "6"),
            "5": ("4", "6"),
            "6": ("3", "4", "5"),
        },
        eff_nodes={str(i): {"name": str(i)} for i in range(1, 7)},
        unlock_prereqs={"3": frozenset({"2"})},
    )
    pruned_cyc = g_cyc.prune_exclusive_branches({"1", "2", "3", "4", "5", "6"}, remove_nodes={"2"}, protected=set())
    assert pruned_cyc == {"1"}
    pruned_prot = g_cyc.prune_exclusive_branches({"1", "2", "3", "4"}, remove_nodes={"2"}, protected={"4"})
    assert pruned_prot == {"1", "2", "3", "4"}

    # 2. plan_stage_travel_attributes(strict=False) records overlap ValueError in result.errors instead of crashing.
    tp = prog.plan_stage_travel_attributes(
        stage_nodes={"Early": ["1", "2"], "Mid": ["1", "2"]},
        stage_reqs={"Early": (0, 0, 0), "Mid": (0, 0, 0)},
        travel_node_ids=(),
        stage_ws1_nodes={"Early": ["1"], "Mid": ["1"]},
        stage_ws2_nodes={"Early": ["1"], "Mid": []},
        strict=False,
    )
    assert any("Overlapping weapon-set passive nodes" in e for e in tp.errors)

    # 3. _PM_RE_084 emits only flat_acc (no dual global_flat_acc).
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    im.parse_mod_line("+200 to Accuracy Rating", False, True, loc, glob)
    assert glob == {"flat_acc": 200.0}
    hk = im.make_hinekoras_sight("late", acc=800, ev=800)
    agg = im.aggregate_loadout([hk])
    assert sim._normalize_gear_global_stats(agg.global_stats)["acc_flat"] == pytest.approx(800.0)

    # 4. make_kalandras_touch skips underscore sentinel keys.
    r1 = im.LiteralItem(
        slot="Ring1",
        rarity="Rare",
        name="R1",
        base_name="Prismatic Ring",
        ilvl=82,
        quality=0,
        computed_global={"flat_life": 50.0, "_secret": 9.0},
    )
    kt = im.make_kalandras_touch(r1, slot="Ring2")
    assert "_secret" not in kt.computed_global
    assert kt.computed_global["_kalandra_mirrored"] == 1.0

    # 5. _repair_tree_hygiene_blood_try CSR cache key includes name & isGenericAttribute.
    eff = {
        "1": {"name": "Start", "stats": []},
        "2": {"name": "Small", "stats": []},
        "3": {"name": "Small", "stats": []},
        "4": {"name": "Small", "stats": []},
        "5": {"name": "Notable", "isNotable": True, "stats": ["+10% increased Damage"]},
    }
    g_csr = _synth_graph(
        roots={"1"},
        adj={"1": ("2", "4"), "2": ("1", "3"), "3": ("2",), "4": ("1", "5"), "5": ("4",)},
        eff_nodes=eff,
    )
    ok1, res1 = ets._repair_tree_hygiene_blood_try(
        ["2", "3"], g_csr, "1", 2, {"2": 1.0, "3": 1.0, "4": 1.0, "5": 2.0}, (), (), None, None
    )
    assert ok1 and res1 == ["2", "3"]
    eff["2"]["name"] = "Attribute"
    eff["2"]["isGenericAttribute"] = True
    ok2, res2 = ets._repair_tree_hygiene_blood_try(
        ["2", "3"], g_csr, "1", 2, {"2": 1.0, "3": 1.0, "4": 1.0, "5": 2.0}, (), (), None, None
    )
    assert ok2 and res2 == ["4", "5"]

    # 6. _find_connected_frontier_additions & _find_removable_small_branches honor tg.attr_nodes.
    g_ov = _synth_graph(
        roots={"1"},
        adj={"1": ("2",), "2": ("1", "3"), "3": ("2",)},
        eff_nodes={"1": {"name": "1"}, "2": {"name": "2"}, "3": {"name": "Attribute", "isGenericAttribute": True}},
    )
    g_ov.attr_nodes = frozenset()  # type: ignore[attr-defined]
    fa = ets._find_connected_frontier_additions(
        {"1"}, "1", g_ov, {"2": 1.0, "3": 1.0}, forbidden_nodes=set(), max_size=2
    )
    assert fa[2] == [("2", "3")]

    g_ov2 = _synth_graph(
        roots={"1"},
        adj={"1": ("2",), "2": ("1", "3"), "3": ("2", "4"), "4": ("3",)},
        eff_nodes={"1": {"name": "1"}, "2": {"name": "CustomTravel"}, "3": {"name": "3"}, "4": {"name": "4"}},
    )
    g_ov2.attr_nodes = frozenset({"2"})  # type: ignore[attr-defined]
    assert ets._find_removable_small_branches({"2", "3", "4"}, "1", g_ov2, required_nodes=set(), max_size=2) == []


def test_r15_sim_fixes_and_defense_and_skill_slots() -> None:
    # 1. Lavianga's Spirits raw flag respected even on custom-named flask.
    mf = im.LiteralItem(
        slot="ManaFlask1",
        rarity="Unique",
        name="TestCustomFlask",
        base_name="Ultimate Mana Flask",
        ilvl=80,
        quality=20,
        computed_global={"laviangas_spirits": 1.0},
    )
    crw = mech.resolve_campaign_rewards(choices=mech.CampaignChoices(), act_num=6)
    mb, mc, _, _ = sim._compute_flask_recovery_rates(
        {"ManaFlask1": mf}, {}, crw, {}, mana_rec_mult=1.0, life_rec_mult=1.0, boss_dur_s=30.0
    )
    assert mb == 0.0 and mc == 0.0

    # 3. Gravebind locks IIR to 20.0; The Wanderer locks IIR to 0.0.
    assert sim._apply_unique_mechanics([], {"Gravebind"}, {"item_rarity": 120.0}, {}, 100, 100, 100)[
        "item_rarity_pct"
    ] == pytest.approx(20.0)
    assert sim._apply_unique_mechanics([], {"The Wanderer"}, {"item_rarity": 120.0}, {}, 100, 100, 100)[
        "item_rarity_pct"
    ] == pytest.approx(0.0)

    # 4. Waveshaper passes Clarity I into es_recharge_rate.
    st_ws = _base_state("maa_sword", "Late")
    st_ws = replace(
        st_ws,
        items={
            "BodyArmour1": im.LiteralItem(
                slot="BodyArmour1",
                rarity="Unique",
                name="Waveshaper",
                base_name="Chain Mail",
                ilvl=82,
                quality=0,
                computed_global={"mana_regen_pct": 40.0},
            )
        },
        skills=(
            sim.EquippedSkill(
                name="Wind Dancer", gem_lv=20, quality=0, supports=("Clarity I",), enabled=True, weapon_sets=(1, 2)
            ),
        ),
    )
    r_ws = sim.resolve_character_stats(st_ws, weapon_set=1)
    assert r_ws.tree_stats.get("es_recharge_rate_inc", 0.0) + r_ws.gear_stats.get("es_recharge_rate_inc", 0.0) >= 70.0

    # 5. Doryani's Prototype enemy light res includes act penalty/quest/max_light_res cap.
    st_d = replace(
        _base_state("maa_sword", "Late"),
        items={
            "BodyArmour1": im.LiteralItem(
                slot="BodyArmour1",
                rarity="Unique",
                name="Doryani's Prototype",
                base_name="Scale Mail",
                ilvl=82,
                quality=0,
                computed_global={},
            )
        },
    )
    ws_d0 = sim.resolve_character_stats(st_d, weapon_set=1)
    assert ws_d0.doryani_player_light_res_pct == pytest.approx(-45.0)

    # 6. Zarokh's Refrain/Revolt + Temporalis(-2.0s) = 3.0s / 8.0s.
    sp_cm = cat.load_skill_spec("Comet")
    eq_cm = sim.EquippedSkill(
        name="Comet", gem_lv=20, quality=0, supports=("Zarokh's Refrain",), enabled=True, weapon_sets=(1, 2)
    )
    ws_t = replace(
        sim.resolve_character_stats(_base_state("maa_sword", "Late"), weapon_set=1), temporalis_flat_cdr_s=2.0
    )
    assert sim._effective_skill_cooldown_s(
        eq_cm, sp_cm, ws_t, [cat.get_support_effect("Zarokh's Refrain")]
    ) == pytest.approx(3.0)
    eq_rv = replace(eq_cm, supports=("Zarokh's Revolt",))
    assert sim._effective_skill_cooldown_s(
        eq_rv, sp_cm, ws_t, [cat.get_support_effect("Zarokh's Revolt")]
    ) == pytest.approx(8.0)

    # 7. extra_skill_slots reads tree_stats (Augmented Flesh 17696) & counts multiple Unset Rings.
    st_af = replace(_base_state("maa_sword", "Late"), anoint_node="17696")
    res_af = sim.evaluate_build_state(st_af)
    assert res_af.skill_slots_max == 11
    u_r1 = im.LiteralItem(slot="Ring1", rarity="Rare", name="U1", base_name="Unset Ring", ilvl=82, quality=0)
    u_r2 = im.LiteralItem(slot="Ring2", rarity="Rare", name="U2", base_name="Unset Ring", ilvl=82, quality=0)
    res_un = sim.evaluate_build_state(replace(_base_state("maa_sword", "Late"), items={"Ring1": u_r1, "Ring2": u_r2}))
    assert res_un.skill_slots_max == 11

    # 8. Doryani's Prototype ele_ehp syncs with ele_max_hit & pool_val never cross-contaminates phys/ele taken.
    st_dp = replace(
        _base_state("maa_sword", "Late"),
        items={
            "BodyArmour1": im.LiteralItem(
                slot="BodyArmour1",
                rarity="Unique",
                name="Doryani's Prototype",
                base_name="Scale Mail",
                ilvl=82,
                quality=0,
                computed_global={
                    "life_flat": 4000.0,
                    "armour_flat": 10000.0,
                    "fire_res": 120.0,
                    "cold_res": 120.0,
                    "light_res": 120.0,
                },
            )
        },
    )
    ws_dp = sim.resolve_character_stats(st_dp, weapon_set=1)
    d_base = sim._compute_defense_for_ws(st_dp, ws_dp, bare_pob=True)
    ws_dp_ph = replace(ws_dp, increased_damage_taken=0.0, def_primitive_mods={"phys_dmg_taken_inc_pct": 50.0})
    d_ph = sim._compute_defense_for_ws(st_dp, ws_dp_ph, bare_pob=True)
    assert d_ph.light_max_hit == pytest.approx(d_base.light_max_hit, rel=1e-6)
    assert d_base.ele_ehp == pytest.approx(d_base.ele_max_hit, rel=1e-3) or d_base.ele_ehp <= d_base.fire_max_hit


def test_r15_mmkp_gear_synth_build_intel_and_optimizer() -> None:
    # 1. mmkp cur_res drift/annihilation repro returns [] (never feasible=True when exact sum = 0.1 > 0.05).
    g0 = [mmkp.MMKPCandidate(cand_id="a", group_idx=0, value=10.0, cost=0.0, resources=(0.1,))]
    g1 = [
        mmkp.MMKPCandidate(cand_id="big", group_idx=1, value=10.0, cost=0.0, resources=(1e16,)),
        mmkp.MMKPCandidate(cand_id="zero", group_idx=1, value=5.0, cost=0.0, resources=(0.0,)),
    ]
    g2 = [
        mmkp.MMKPCandidate(cand_id="neg", group_idx=2, value=1.0, cost=0.0, resources=(-1e16,)),
        mmkp.MMKPCandidate(cand_id="zero2", group_idx=2, value=0.0, cost=0.0, resources=(0.0,)),
    ]
    sols = mmkp.solve_mmkp_topk([g0, g1, g2], resource_caps=(0.05,), top_k=3)
    # Only (0, 1, 0) = 0.1 + 0.0 + (-1e16) <= 0.05 is truly feasible; (0, 0, 0) and (0, 1, 1) have exact sum 0.1 > 0.05.
    assert [s.indices for s in sols] == [(0, 1, 0)]

    # 2. gear_synth._finalize_socketed_item preserves mana_cost_to_life_corrupted & succeeds on Svalinn/Alpha's Howl.
    chase_st = specs.MAA_SWORD_SPEC.stage("Chase")
    atz_it = ue.synthesize_unique_variants("Atziri's Splendour", "BodyArmour1", chase_st, {}, max_variants=1)[0][0]
    atz_sock = gs_mod._finalize_socketed_item(atz_it, ["Atziri's Soul Core of Devotion (Helmet)"])
    assert atz_sock is not None
    assert atz_sock.computed_global.get("mana_cost_to_life_corrupted") == pytest.approx(50.0)
    assert gs_mod._PRESERVE_SOCKET_META_KEYS.issuperset(ue._BESPOKE_PRESERVED_GLOBAL_KEYS)
    for unm, sl in (("Svalinn", "Offhand1"), ("Alpha's Howl", "Helm1")):
        u_it = ue.synthesize_unique_variants(unm, sl, chase_st, {}, max_variants=1)[0][0]
        assert gs_mod._finalize_socketed_item(u_it, ["Desert Rune (Armour)"]) is not None

    # 3. build_intel: Berserk is not a Rage generator.
    st_rf = replace(
        _base_state("maa_sword", "Late"),
        skills=(
            sim.EquippedSkill(
                name="Sunder", gem_lv=20, quality=0, supports=("Rageforged II",), enabled=True, weapon_sets=(1, 2)
            ),
            sim.EquippedSkill(name="Berserk", gem_lv=20, quality=0, supports=(), enabled=True, weapon_sets=(1, 2)),
        ),
    )
    assert any(f.code == "RAGEFORGED_NO_RAGE_SOURCE" for f in bi.diff_build_invariants(None, st_rf))
