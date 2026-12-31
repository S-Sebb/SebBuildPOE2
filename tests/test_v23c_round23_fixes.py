from __future__ import annotations

import copy
import json
import math
from dataclasses import fields, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified import uniques_engine as ue

REPO_ROOT = Path(__file__).resolve().parents[1]


def _minimal_state(
    spec: specs.BuildSpec = specs.CHAYULA_DAGGER_SPEC,
    stage_name: str = "chase",
    **kw: object,
) -> sim.BuildState:
    base: dict[str, Any] = {
        "spec": spec,
        "stage": spec.stage(stage_name),
        "ascendancy_id": "Monk3" if spec is specs.CHAYULA_DAGGER_SPEC else "Duelist1",
        "shared_nodes": (spec.tree_root,),
        "ws1_nodes": (),
        "ws2_nodes": (),
        "ws3_nodes": (),
        "disconnected_nodes": (),
        "asc_nodes": (),
        "items": {},
        "skills": (),
        "jewels": {},
    }
    base.update(kw)
    return sim.BuildState(**base)


def test_r23_lundaras_gale_uses_spell_bucket_on_attack_storm() -> None:
    st = _minimal_state()
    base_stats = sim.resolve_character_stats(st, 1)
    eq = sim.EquippedSkill(
        "Batwing Brume",
        ("Lundara's Gale",),
        20,
        0,
        frozenset({1}),
        "clear",
        True,
        True,
    )
    mon = replace(
        sim._monster_for_context(st.stage, "boss"),
        armour=0.0,
        evasion=0.0,
        fire_res=0.0,
        cold_res=0.0,
        lightning_res=0.0,
        chaos_res=0.0,
    )

    def _run(extra_gs: dict[str, float], *, rage: float = 0.0, wb: bool = False) -> tuple[float, float]:
        s = copy.copy(base_stats)
        s.gear_stats = {**base_stats.gear_stats, **extra_gs}
        s.tree_stats = {}
        s.resolute_technique = False
        s.has_maligaros_virtuosity = False
        s.avatar_of_fire = False
        s.has_goldshaper = False
        s._tpl_cache = {}
        tpl = sim._build_skill_hit_template(s, eq, context="boss")
        tpl = replace(
            tpl, b_min=(0.0, 0.0, 0.0, 0.0, 0.0), b_max=(0.0, 0.0, 0.0, 0.0, 0.0), gain_all=(0.0, 0.0, 0.0, 0.0, 0.0)
        )
        hb = sim._evaluate_template_hit(
            tpl, s, eq, mon, context="boss", rage=rage, war_banner_active=wb, cannot_be_evaded=True
        )
        return hb.post_phys, hb.post_phys / max(0.05, hb.attack_time_s)

    base_p, base_dps = _run({})
    atk_p, _ = _run({"inc_attack": 100.0})
    spl_p, _ = _run({"inc_spell": 100.0})
    rage_p, _ = _run({}, rage=50.0)
    _, wb_dps = _run({}, wb=True)

    assert base_p > 0.0
    assert atk_p / base_p == pytest.approx(1.0, rel=1e-9)
    assert spl_p / base_p == pytest.approx(2.0, rel=1e-9)
    assert rage_p / base_p == pytest.approx(1.0, rel=1e-9)
    assert wb_dps / base_dps == pytest.approx(1.0, rel=1e-9)


def test_r23_batwing_brume_clears_ambush_pending() -> None:
    def _make_s(*, eclipse: bool, ambush: bool) -> dict[str, Any]:
        bw_eq = sim.EquippedSkill("Batwing Brume", (), 20, 0, frozenset({1}), "clear", True, True)
        bw_h = sim.HitBreakdown(
            "Batwing Brume", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 0.5, 0, 0, False, False, False
        )
        return {
            "has_utilities": True,
            "by_name": {},
            "t": 6.0,
            "dur_s": 60.0,
            "context": "boss",
            "stats": SimpleNamespace(),
            "monster": SimpleNamespace(),
            "spend": lambda *_a, **_kw: None,
            "advance_dark_shades": lambda _dt: None,
            "advance": lambda: None,
            "engage_ws3": None,
            "ws3_stats": None,
            "curse_entries": [],
            "amark_eq": None,
            "ecl_eq": None,
            "shroud_eq": None,
            "warcry_entries": [],
            "sg_eq": None,
            "sw_eq": None,
            "echo_eq": None,
            "saa_eq": None,
            "br_eq": None,
            "nm_eq": None,
            "bw_eq": bw_eq,
            "bw_storm_hit": bw_h,
            "bw_storms": [],
            "bw_dur_s": 12.0,
            "bw_cd_s": 4.0,
            "bw_next_tick_t": 1e9,
            "next_bw_t": 0.0,
            "eclipse_active": eclipse,
            "ambush_pending": ambush,
            "activated_skills": set(),
        }

    s_amb = _make_s(eclipse=False, ambush=True)
    assert sim._step_utility_casts(s_amb, 0) is True
    assert s_amb["ambush_pending"] is False
    assert s_amb["bw_storms"][0] - s_amb["t"] == pytest.approx(18.0, rel=1e-9)

    s_ecl = _make_s(eclipse=True, ambush=True)
    assert sim._step_utility_casts(s_ecl, 0) is True
    assert s_ecl["ambush_pending"] is True


def test_r23_compute_defense_mm_bypass_and_goregirdle_ordering() -> None:
    st = _minimal_state()
    base = sim.resolve_character_stats(st, 1)

    # Repro 1: Melting Maelstrom (400 self-dmg) + bypass=80%
    s1 = copy.copy(base)
    s1.max_life = 1000.0
    s1.unreserved_max_life = 1000.0
    s1.life_reserved_pct = 0.0
    s1.max_es = 1000.0
    s1.max_mana = 1600.0
    s1.armour = 10000.0
    s1.evasion_base = 0.0
    s1.evasion_pre_pmfh = 0.0
    s1.fire_res_raw = 135.0
    s1.cold_res_raw = 135.0
    s1.light_res_raw = 135.0
    s1.chaos_res_raw = 0.0
    s1.chaos_dmg_pct_current_mana_on_flask_end = 25.0
    s1.damage_bypasses_es_pct = 80.0
    s1.chaos_inoculation = False
    s1.has_sacrifice_of_flesh = False
    s1.runic_ward_max = 0.0
    s1.guard_amount = 0.0
    s1.max_phys_dr_cap = 90.0
    s1.tree_stats = {}
    s1.gear_stats = {}
    d1 = sim._compute_defense_for_ws(st, s1, self_cursed=False, bare_pob=False)
    assert d1.total_hit_pool == pytest.approx(1200.0, abs=1e-2)
    assert d1.fire_max_hit == pytest.approx(4800.0, abs=1e-1)
    assert d1.chaos_max_hit == pytest.approx(1100.0, abs=1e-1)

    # Repro 2: SoF(0.25) + MM(400) + RW(500) + Gore(50%) + p2ch=20%
    s2 = copy.copy(s1)
    s2.armour = 100000.0
    s2.chaos_dmg_pct_current_mana_on_flask_end = 25.0
    s2.damage_bypasses_es_pct = 0.0
    s2.has_sacrifice_of_flesh = True
    s2.hit_life_loss_prevented_frac = 0.25
    s2.runic_ward_max = 500.0
    s2.max_phys_dr_cap = 50.0
    s2.gear_stats = {"phys_taken_as_chaos": 20.0}
    d2 = sim._compute_defense_for_ws(st, s2, self_cursed=False, bare_pob=False)
    assert d2.phys_max_hit == pytest.approx(3331.45, abs=0.2)


def test_r23_optimizer_fixes_res_gb_pins_shapeshift_fun_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. _repair_late_resistances stops instead of destructively rebuilding 6x when capped.
    st = _minimal_state(spec=specs.MAA_SWORD_SPEC, stage_name="chase")
    helm = opt._build_stage_rare_item("Helm1", "Imperial Greathelm", st.stage, "ar")
    st.items = {"Helm1": helm}
    rebuilds = 0
    orig_build = opt._build_stage_rare_item

    def _spy_build(*a: Any, **kw: Any) -> im.LiteralItem:
        nonlocal rebuilds
        rebuilds += 1
        return orig_build(*a, **kw)

    monkeypatch.setattr(opt, "_build_stage_rare_item", _spy_build)
    monkeypatch.setattr(
        sim,
        "_compute_defense_for_ws",
        lambda *_a, **_kw: sc.DefenseSummary(
            level=82,
            effective_life=2000.0,
            energy_shield=0.0,
            mom_effective_life=2000.0,
            total_hit_pool=2000.0,
            armour=0.0,
            effective_armour_for_phys=0.0,
            evasion=0.0,
            deflection_rating=0.0,
            evade_chance=0.0,
            deflect_chance=0.0,
            net_fire_res_pct=75.0,
            net_cold_res_pct=75.0,
            net_light_res_pct=75.0,
            net_chaos_res_pct=0.0,
            phys_max_hit=2000.0,
            fire_max_hit=8000.0,
            cold_max_hit=8000.0,
            light_max_hit=8000.0,
            ele_max_hit=8000.0,
            chaos_max_hit=2000.0,
            phys_ehp=2000.0,
            ele_ehp=8000.0,
            chaos_ehp=2000.0,
            campaign_net_ele_res_pct=0.0,
            armour_applies_to_ele_pct=0.0,
            faster_es_recharge_start_pct=0.0,
            enemy_accuracy_eff=1.0,
        ),
    )
    opt._repair_late_resistances(st, "ar", extra_target_res={"fire": 8.0})
    assert rebuilds <= 1  # stops after first non-improving rebuild instead of 6 destructive rebuilds
    monkeypatch.undo()

    # 2. _apply_multi_slot_swap honors Giant's Blood.
    sw_2h = opt._build_stage_rare_item("Weapon1", "Flamberge", st.stage, "ar")
    gb_st = _minimal_state(
        spec=specs.MAA_SWORD_SPEC,
        stage_name="chase",
        shared_nodes=(specs.MAA_SWORD_SPEC.tree_root, sim.KS_GIANTS_BLOOD),
        items={"Weapon1": sw_2h},
    )
    oh_2h = opt._build_stage_rare_item("Weapon1", "Flamberge", st.stage, "ar")
    assert opt._apply_multi_slot_swap(gb_st, {"Offhand1": oh_2h}, None) is not None
    non_gb_st = _minimal_state(spec=specs.MAA_SWORD_SPEC, stage_name="chase", items={"Weapon1": sw_2h})
    assert opt._apply_multi_slot_swap(non_gb_st, {"Offhand1": oh_2h}, None) is None

    # 3. dead_archetype_node_ids excludes all 79 Shapeshift regular tree nodes (incl. 36100 Molten Claw).
    raw_nodes = json.loads((REPO_ROOT / "data/reference/tree-1.0.0.json").read_text(encoding="utf-8"))["nodes"]
    ss_nids = {
        str(nid)
        for nid, nd in raw_nodes.items()
        if isinstance(nd, dict)
        and not nd.get("ascendancyId")
        and nd.get("classStartIndex") is None
        and not nd.get("isGenericAttribute")
        and not nd.get("isJewelSocket")
        and (stats := [str(s) for s in (nd.get("stats") or ()) if str(s).strip()])
        and all("shapeshift" in s.lower() for s in stats)
    }
    assert "36100" in ss_nids
    dead_monk = opt.dead_archetype_node_ids(specs.CHAYULA_DAGGER_SPEC, ())
    dead_maa = opt.dead_archetype_node_ids(specs.MAA_SWORD_SPEC, ())
    eff_monk = set(
        sim._cached_tree_graph(specs.CHAYULA_DAGGER_SPEC.class_name, "", specs.CHAYULA_DAGGER_SPEC.tree_root).eff_nodes
    )
    eff_maa = set(sim._cached_tree_graph(specs.MAA_SWORD_SPEC.class_name, "", specs.MAA_SWORD_SPEC.tree_root).eff_nodes)
    assert (ss_nids & eff_monk).issubset(dead_monk)
    assert (ss_nids & eff_maa).issubset(dead_maa)


def test_r23_tree_parser_slice13_no_unconditional_leaks() -> None:
    bool_kw = {f.name: True for f in fields(tp.BuildArchetypeProfile) if f.type is bool or f.type == "bool"}
    broad = tp.BuildArchetypeProfile(**bool_kw)
    raw_nodes = json.loads((REPO_ROOT / "data/reference/tree-1.0.0.json").read_text(encoding="utf-8"))["nodes"]

    def _flat(nid: str) -> dict[str, float]:
        pn = tp.parse_single_node(nid, raw_nodes[nid], broad)
        out: dict[str, float] = {}
        psb.project_parsed_node_flat_stats(pn, out)
        return out

    assert not ({"armour_pct", "evasion_pct", "es_pct"} & _flat("64601").keys())
    assert _flat("58418").get("cdr_inc") == pytest.approx(30.0)
    assert "cdr_inc" not in _flat("58714")
    assert "cdr_inc" not in _flat("53287")
    assert "move_speed" not in _flat("39887")
    assert "lucky_hit_dmg_chance" not in _flat("9609")
    assert "skill_speed" not in _flat("37523")
    assert "flask_mana_rec_inc" not in _flat("33420")
    for nid in ("27834", "17026"):
        assert "cdr_inc" not in _flat(nid)
    for nid in ("37890", "3109"):
        assert "inc_aoe" not in _flat(nid)
    assert "skill_dur_inc" not in _flat("39608")
    for nid in (
        "25823",
        "5660",
        "62609",
        "24259",
        "18419",
        "43396",
        "19249",
        "24438",
        "53607",
        "32799",
        "57089",
        "30197",
    ):
        f = _flat(nid)
        assert not (
            {
                "reduced_crit_dmg_taken",
                "armour_to_ele",
                "chaos_res",
                "fire_res",
                "cold_res",
                "light_res",
                "life_regen_pct",
                "extra_cold",
                "extra_fire",
                "extra_light",
                "attack_speed",
                "armour_pct",
                "evasion_pct",
                "es_pct",
            }
            & f.keys()
        )


def test_r23_catalog_uniques_flux_and_lucky_crit_fixes() -> None:
    # Liberator's Chariot constant 7.2 Mana/s backfill.
    lc = cat.load_skill_spec("Liberator's Chariot")
    assert lc.levels[1].mana == pytest.approx(7.2)
    assert lc.levels[20].mana == pytest.approx(7.2)

    # Echo of Kalandra keeps Bejewelled -> 0 sockets / 0 legal rune augments.
    chase_st = specs.DEFAULT_STAGES[9]
    ek_vars = ue.synthesize_unique_variants("Echo of Kalandra", "Weapon1", chase_st, {})
    assert ek_vars
    ek_it = ek_vars[0][0]
    assert ek_it.computed_global.get("bejewelled") == 1.0
    assert gs._item_socket_count(ek_it, tier="chase") == 0
    assert gs.all_legal_augments_for_item("Weapon1", ek_it, chase_st) == []

    # synthesize_flux_res_swap updates level and refuses missing target tier match.
    silk = cat.get_base_def("Silk Robe")
    _, suffs = gs._all_legal_affixes_for_base_ro("BodyArmour1", silk, chase_st)
    fire_aff = next(a for a in suffs if "FireResistance" in (a.get("family") or ()))
    fake_rare = opt._build_stage_rare_item(
        "BodyArmour1", "Silk Robe", chase_st, "es", suffix_tags=("fire_res", "mana_regen", "intelligence")
    )
    swapped = gs.synthesize_flux_res_swap("BodyArmour1", fake_rare, chase_st, "cold")
    if swapped is not None:
        cold_affs = [a for a in swapped.affixes if "ColdResistance" in im.canonicalize_mod_families(a.families)]
        assert cold_affs and cold_affs[0].mod_name != fire_aff["mod_name"]

    # lucky_crit + unlucky_crit cancel to None independent of order.
    p_lk = ("A", {"type": "crit_override", "params": {"kind": "lucky_crit"}})
    p_uk = ("B", {"type": "crit_override", "params": {"kind": "unlucky_crit"}})
    assert up.compute_hit_primitive_mods([p_lk, p_uk], skill_tags={"attack"})["crit_mods"]["lucky_crit"] is None
    assert up.compute_hit_primitive_mods([p_uk, p_lk], skill_tags={"attack"})["crit_mods"]["lucky_crit"] is None


def test_r23_post_pytest_regressions() -> None:
    from sebbuild_poe2.unified import export as uexp

    # 1. tree_parser node 52971 (The Soul Meridian) non-minion Reservation Efficiency -> sustain.spirit_res_eff.
    raw_nodes = json.loads((REPO_ROOT / "data/reference/tree-1.0.0.json").read_text(encoding="utf-8"))["nodes"]
    pn_52971 = tp.parse_single_node("52971", raw_nodes["52971"], tp.INVOKER_DAGGER_PROFILE)
    assert pn_52971.sustain.get("spirit_res_eff") == pytest.approx(10.0)
    assert "minion_res_eff" not in pn_52971.conditionals

    # 2. export._loc_mod_line translates Charm Guard lines to official PoE2DB zh_TW ("守護").
    assert uexp._loc_mod_line("Also grants 55 Guard", "zh_TW") == "同時賦予 55 層守護"
    assert uexp._loc_mod_line("Grants 120 Guard", "zh_TW") == "賦予 120 層守護"

    # 3. gear_synth.synthesize_flux_res_swap falls back to best legal target tier on Late Iron Ring (T1 Fire -> T2 Light).
    late_st = specs.MAA_SWORD_SPEC.stage("late")
    iron = cat.get_base_def("Iron Ring")
    _, suffs = gs._all_legal_affixes_for_base_ro("Ring1", iron, late_st)
    t1_fire = im.ValidatedAffix(
        table="Rings",
        mod_name="FireResist7",
        gen="S",
        level=70,
        families=("FireResistance",),
        values=(35.0,),
        text="+35% to Fire Resistance",
        affix_tier=1,
    )
    ring_raw = im.LiteralItem(
        slot="Ring1", name="Test Ring", base_name="Iron Ring", rarity="Rare", ilvl=82, quality=0, affixes=[t1_fire]
    )
    ring = cat.finalize_unified_item(ring_raw, base_def=iron)
    swapped = gs.synthesize_flux_res_swap("Ring1", ring, late_st, "light", source_res="fire")
    assert swapped is not None
    l_affs = [a for a in swapped.affixes if "LightningResistance" in im.canonicalize_mod_families(a.families)]
    assert len(l_affs) == 1
    l_aff = l_affs[0]
    legal_light = {
        a["mod_name"]: a
        for a in suffs
        if "LightningResistance" in im.canonicalize_mod_families(tuple(a.get("family") or ()))
    }
    assert l_aff.mod_name in legal_light
    ref = legal_light[l_aff.mod_name]
    assert l_aff.affix_tier == int(ref["affix_tier"])
    assert l_aff.level == int(ref["level"])
    assert len(l_aff.values) == len(ref["ranges"])
    for (lo, hi), v in zip(ref["ranges"], l_aff.values, strict=True):
        assert min(float(lo), float(hi)) - 1e-6 <= float(v) <= max(float(lo), float(hi)) + 1e-6
    assert "Lightning Resistance" in l_aff.text

    # 5. _plan_travel_map_for_state accounts for % increased Strength when flipping a donor STR travel node to DEX.
    from sebbuild_poe2.core import tree_graph as tg

    raw_nodes_tm = tg.load_raw_tree()["nodes"]
    tr_ids = [
        nid
        for nid in sorted(raw_nodes_tm, key=lambda x: int(x) if str(x).isdigit() else 0)
        if raw_nodes_tm[nid].get("isGenericAttribute")
    ][:2]
    assert len(tr_ids) == 2
    st_pct = _minimal_state(
        spec=specs.MAA_SWORD_SPEC,
        stage_name="mid",
        shared_nodes=(specs.MAA_SWORD_SPEC.tree_root, *tr_ids),
    )
    b_s, b_d, _ = sim._cached_class_base_attrs()[st_pct.spec.class_name]
    one_str = math.floor((b_s + 55.0) * 1.25)
    req_item = im.LiteralItem(
        slot="Helm1",
        name="Req Test",
        base_name="Gladiatorial Helm",
        rarity="Unique",
        ilvl=82,
        quality=0,
        req_str=one_str - 1,
        req_dex=b_d + 10,
        computed_global={"str": 50.0, "pct_str": 25.0, "dex": 10.0},
    )
    st_pct.items = {"Helm1": req_item}
    prev_tm = {tr_ids[0]: "str", tr_ids[1]: "str"}
    # Confirm unscaled arithmetic (empty_st.strength + 10 - 5) < req_str + 1 while scaled 1.25x allows flipping.
    empty_st_chk = copy.copy(st_pct)
    empty_st_chk.travel_map = dict.fromkeys(tr_ids, "none")
    w0 = sim.resolve_character_stats(empty_st_chk, 1)
    assert (w0.strength + 10) - 5 < req_item.req_str + 1
    new_tm = opt._plan_travel_map_for_state(
        st_pct,
        prev_travel_map=prev_tm,
        lock_prev_travel=False,
        max_travel_flips=2,
        attr_safety_margin=10,
    )
    assert "dex" in new_tm.values() and "str" in new_tm.values()
