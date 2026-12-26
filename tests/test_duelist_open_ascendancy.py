"""Regression tests for Duelist open-ascendancy (Knight), Giant's Blood Dual 2H, and MAA quick unlocks."""

from __future__ import annotations

import dataclasses
import json
import math
from collections import deque
from pathlib import Path
from unittest import mock

import pytest

from sebbuild_poe2.core.tree_graph import TreeGraph
from sebbuild_poe2.maa_sword import builder as B
from sebbuild_poe2.maa_sword import engine as eng
from sebbuild_poe2.maa_sword import items as v3it
from sebbuild_poe2.maa_sword import items_base as ib
from sebbuild_poe2.maa_sword import items_v4 as iv4
from sebbuild_poe2.maa_sword import optimizer as opt
from sebbuild_poe2.maa_sword import sim_base as v2sim
from sebbuild_poe2.search import maa_search as ms

RESULTS_PATH = Path(__file__).resolve().parents[1] / "data" / "results" / "maa_sword_results.json"


@pytest.fixture(scope="module")
def saved_maa_results() -> dict:
    return json.loads(RESULTS_PATH.read_text(encoding="utf-8"))


def _make_base_late_payload(saved_maa_results: dict) -> dict:
    return json.loads(json.dumps(saved_maa_results["late"]))


def _replay_quick(tier: str, payload: dict, **overrides):
    p = dict(payload)
    p.update(overrides)
    return opt._replay_tier(tier, p, impale_max_states=16)


def _prune_leaves(
    alloc: set[str],
    drop_count: int,
    root: str,
    tg: TreeGraph,
    keep: set[str],
) -> list[str]:
    """Iteratively drop `drop_count` non-protected leaf nodes while keeping the tree connected to `root`."""
    cur = set(alloc)
    for _ in range(drop_count):
        leaves = [
            n
            for n in sorted(cur, key=int)
            if n not in keep and n != root and sum(1 for nb in tg.adj.get(n, ()) if nb in cur or nb == root) <= 1
        ]
        # Prefer travel/non-socket/non-keystone nodes first
        leaves.sort(
            key=lambda n: (
                1 if tg.eff_nodes.get(n, {}).get("isJewelSocket") else 0,
                1 if tg.eff_nodes.get(n, {}).get("isKeystone") else 0,
                1 if tg.eff_nodes.get(n, {}).get("isNotable") else 0,
                int(n),
            )
        )
        assert leaves, f"Could not find leaf to prune (remaining {len(cur)})"
        cur.remove(leaves[0])
    return sorted(cur, key=int)


def _make_tree_with_giants_blood(payload: dict, *, budget_cap: int | None = None) -> list[str]:
    """Return a connected tree derived from `payload['alloc_nodes']` that allocates Giant's Blood (`32349`)."""
    root = v2sim.CLASS_START_NODE["Duelist"]
    tg = TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=payload["asc_nodes"], roots=[root])
    alloc = {str(n) for n in payload["alloc_nodes"]}
    disc = {str(n) for n in (payload.get("disconnected_nodes") or ())}
    q: deque[tuple[str, list[str]]] = deque((n, [n]) for n in alloc)
    seen = set(alloc)
    path: list[str] | None = None
    while q:
        u, p = q.popleft()
        for v in tg.adj.get(u, ()):
            if v in seen or v not in tg.eff_nodes:
                continue
            seen.add(v)
            if v == eng.GIANTS_BLOOD_NODE:
                path = p[1:] + [v]
                break
            q.append((v, p + [v]))
        if path is not None:
            break
    assert path is not None, "No path found to Giant's Blood (32349)"
    new_alloc = alloc | set(path)
    keep = set(path) | {str(n) for n in (payload.get("weapon_set_2_nodes") or ())}
    for n in list(new_alloc):
        if tg.eff_nodes.get(n, {}).get("isJewelSocket"):
            keep.add(n)
    cap = budget_cap if budget_cap is not None else len(alloc) + len(disc)
    target_conn = cap - len(disc)
    excess = len(new_alloc) - target_conn
    if excess > 0:
        return _prune_leaves(new_alloc, excess, root, tg, keep)
    return sorted(new_alloc, key=int)


def test_giants_blood_attr_reqs_and_dual_2h_stacking() -> None:
    """Giant's Blood triples 2H sword attr reqs, reduced additively by Manifold Master (-20%) and Vaal (-30%)."""
    gs_single = iv4.MaaGearSpec(sword_base="Greatsword")
    its_single = iv4.build_maa_architecture_items("chase", gs_single)
    agg_single = ib.aggregate_gear(its_single, giants_blood=False, weapon_attr_red_pct=0.0)

    gs_dw = iv4.MaaGearSpec(sword_base="Greatsword", giants_blood=True, offhand_mode="same_2h")
    its_dw = iv4.build_maa_architecture_items("chase", gs_dw)
    agg_gb_0 = ib.aggregate_gear(its_dw, giants_blood=True, weapon_attr_red_pct=0.0)
    agg_gb_20 = ib.aggregate_gear(its_dw, giants_blood=True, weapon_attr_red_pct=20.0)
    agg_gb_50 = ib.aggregate_gear(its_dw, giants_blood=True, weapon_attr_red_pct=50.0)

    assert agg_gb_0["is_dw"] is True
    assert agg_gb_0["req_str"] == 342
    assert agg_gb_0["req_dex"] >= 123
    assert agg_gb_20["req_str"] == math.floor(114 * 3.0 * 0.80)
    assert agg_gb_50["req_str"] == math.floor(114 * 3.0 * 0.50)
    assert agg_gb_0["global"]["melee_gem_lv"] == agg_single["global"]["melee_gem_lv"] + 5.0


def test_giants_blood_requires_allocated_keystone_halves_str_life_and_exports(saved_maa_results: dict) -> None:
    """Giant's Blood MUST reject trees without node 32349, halve Str Life when allocated, and export node 32349."""
    p_late = _make_base_late_payload(saved_maa_results)
    _, bp_1h, _, jwls, disc = opt._replay_tier("late", p_late, impale_max_states=16)

    gs_1 = iv4.MaaGearSpec.from_dict(p_late["gear_spec"])
    gs_1 = dataclasses.replace(gs_1, sword_base="Agnar", giants_blood=False, offhand_mode="none")
    its_1 = iv4.build_maa_architecture_items("late", gs_1, anoint_name=str(p_late.get("anoint_name") or ""))

    gs_dw = dataclasses.replace(gs_1, giants_blood=True, offhand_mode="same_2h")
    its_dw = iv4.build_maa_architecture_items("late", gs_dw, anoint_name=str(p_late.get("anoint_name") or ""))

    base_alloc = list(p_late["alloc_nodes"])
    assert eng.GIANTS_BLOOD_NODE not in base_alloc

    # Fixed tree without 32349 must be rejected when giants_blood=True, crit_dw_2h, OR holding 2H + offhand
    for bad_bp, bad_items in (
        (dataclasses.replace(bp_1h, giants_blood=True, weapon_mode="crit_2h"), its_1),
        (dataclasses.replace(bp_1h, giants_blood=False, weapon_mode="crit_dw_2h"), its_1),
        (dataclasses.replace(bp_1h, giants_blood=False, weapon_mode="crit_2h"), its_dw),
    ):
        with pytest.raises(ValueError, match="32349"):
            eng.simulate_v3_build_tier(
                bad_bp,
                "late",
                fixed_alloc_nodes=base_alloc,
                ws2_nodes_override=list(p_late["weapon_set_2_nodes"]),
                ws1_nodes_override=list(p_late["weapon_set_1_nodes"]),
                items_override=bad_items,
                jewel_loadout=jwls,
                disconnected_nodes=disc,
                impale_max_states=16,
                amulet_anoint=str(p_late.get("anoint_name") or ""),
                enforce_price_cap=False,
                travel_allocs_override=p_late.get("travel_allocs"),
            )

    # Legal tree WITH Giant's Blood (32349) allocated
    gb_alloc = _make_tree_with_giants_blood(p_late)
    assert eng.GIANTS_BLOOD_NODE in gb_alloc
    gb_alloc_no_ks = [n for n in gb_alloc if n != eng.GIANTS_BLOOD_NODE]

    tmap = dict(p_late.get("travel_allocs") or {})
    r_no_gb = eng.simulate_v3_build_tier(
        dataclasses.replace(bp_1h, giants_blood=False, weapon_mode="crit_2h"),
        "late",
        fixed_alloc_nodes=gb_alloc_no_ks,
        ws2_nodes_override=[],
        ws1_nodes_override=[],
        items_override=its_1,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=None,
    )
    r_gb = eng.simulate_v3_build_tier(
        dataclasses.replace(bp_1h, giants_blood=True, weapon_mode="crit_2h"),
        "late",
        fixed_alloc_nodes=gb_alloc,
        ws2_nodes_override=[],
        ws1_nodes_override=[],
        items_override=its_1,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=None,
    )
    assert r_no_gb["attributes"]["str"] == r_gb["attributes"]["str"]
    assert r_gb["defenses"]["life"] < r_no_gb["defenses"]["life"]
    assert r_no_gb["defenses"]["life"] - r_gb["defenses"]["life"] >= r_gb["attributes"]["str"] * 0.9

    r_dw = eng.simulate_v3_build_tier(
        dataclasses.replace(bp_1h, giants_blood=True, weapon_mode="crit_dw_2h"),
        "late",
        fixed_alloc_nodes=gb_alloc,
        ws2_nodes_override=[],
        ws1_nodes_override=[],
        items_override=its_dw,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=None,
    )
    assert r_dw["duelist_mechanics"]["cyc_dw_as_mult"] == pytest.approx(0.65)
    assert r_dw["duelist_mechanics"]["cyc_dw_hit_mult"] == pytest.approx(2.0)

    # Export includes 32349 when allocated, and rejects giants_blood=True without 32349
    _, xml_gb = B.export_endgame_stage_with_jewels(9, r_dw, its_dw, jewel_loadout=jwls, disconnected_nodes=disc)
    assert (
        f",{eng.GIANTS_BLOOD_NODE}," in xml_gb
        or f'"{eng.GIANTS_BLOOD_NODE},' in xml_gb
        or f',{eng.GIANTS_BLOOD_NODE}"' in xml_gb
    )
    with pytest.raises(ValueError, match="32349"):
        B._make_pob_stage_spec(
            snum=9,
            sname="Bad GB",
            clv=95,
            pts=len(base_alloc),
            alloc_nodes=base_alloc,
            disc_list=[],
            ws1_nodes=[],
            ws2_nodes=[],
            asc_nodes=list(r_dw["asc_nodes"]),
            ws1_tmap=tmap,
            sbar=[("Worldcutter", [], "")],
            attrs=(300, 150, 100),
            gear_list=None,
            jewels=(),
            include_flasks=False,
            end_result={**r_dw, "giants_blood": True},
        )


def test_echo_of_kalandra_unobtainable_and_general_rule(saved_maa_results: dict) -> None:
    """Echo of Kalandra is removed/unselectable; uniques with no market price & no verified drop source are rejected."""
    assert not hasattr(iv4, "make_echo_of_kalandra")
    assert "Primordial Blade" not in ib.BASES
    assert "Echo of Kalandra" not in opt._MAA_SWORD_BASE_POOL
    assert not ib.is_unique_obtainable("Echo of Kalandra")
    assert not ib.is_unique_obtainable("Nonexistent Mythic Sword")
    assert ib.is_unique_obtainable("Nonexistent Mythic Sword", verified_drop_sources={"Nonexistent Mythic Sword"})
    assert ib.is_unique_obtainable("Agnar")

    with pytest.raises(ValueError, match="unobtainable"):
        iv4.make_2h_sword_for_spec("chase", "Echo of Kalandra", "infamy_ruin", "iron_iron")
    with pytest.raises(ValueError, match="unobtainable"):
        iv4.build_maa_architecture_items("chase", iv4.MaaGearSpec(sword_base="Echo of Kalandra"))
    with pytest.raises(ValueError, match="unobtainable"):
        iv4.build_maa_architecture_items(
            "chase",
            iv4.MaaGearSpec(
                sword_base="Greatsword",
                giants_blood=True,
                offhand_mode="rare_2h",
                offhand_sword_base="Echo of Kalandra",
            ),
        )

    for tier in ("early", "mid", "late", "chase"):
        cands = opt._generate_diverse_arch_candidates(tier, ("11753", "42961"))
        for c in cands:
            assert c.gear_spec.sword_base != "Echo of Kalandra"
            assert c.gear_spec.offhand_sword_base != "Echo of Kalandra"
            assert "kalandra" not in c.arch_id.lower()
        row = saved_maa_results[tier]
        for g in row.get("gear_summary") or ():
            assert g.get("name") != "Echo of Kalandra"

    # Exporter rejects Echo of Kalandra
    fake_echo = {
        "slot": "Weapon2",
        "rarity": "Unique",
        "name": "Echo of Kalandra",
        "base": "Greatsword",
        "ilvl": 90,
        "quality": 20,
        "lines": [],
        "augments": [],
    }
    with pytest.raises(ValueError, match="unobtainable"):
        B.stage_gear_notes(10, [fake_echo])
    with pytest.raises(ValueError, match="unobtainable"):
        B._make_pob_stage_spec(
            snum=10,
            sname="Echo",
            clv=98,
            pts=100,
            alloc_nodes=[],
            disc_list=[],
            ws1_nodes=[],
            ws2_nodes=[],
            asc_nodes=[],
            ws1_tmap={},
            sbar=[],
            attrs=(100, 100, 100),
            gear_list=[fake_echo],
            jewels=(),
        )

    # Cost ledger flags unpriced uniques as unobtainable and fails budget gate
    fake_item = ib.LiteralItem(
        slot="Weapon2", rarity="Unique", name="Nonexistent Mythic Sword", base_name="Greatsword", ilvl=82, quality=20
    )
    led = opt.build_maa_whole_build_cost_ledger("chase", saved_maa_results["chase"], [fake_item])
    assert led["within_known_budget_gate"] is False
    assert "Nonexistent Mythic Sword" in led["unobtainable_uniques"]


def test_oros_bejewelled_no_augments_and_redblade_banner_rolls() -> None:
    """Oro's Sacrifice is Bejewelled (0 augment sockets in MH and OH); Redblade Banner uses live poe2db 20-30% block / 80-120% AR."""
    oro_mh = v3it.make_oros_sacrifice("late", slot="Weapon2")
    oro_oh = v3it.make_oros_sacrifice("late", slot="Offhand2")
    assert oro_mh.augments == []
    assert oro_oh.augments == []
    with pytest.raises(ValueError, match="Bejewelled"):
        v3it.make_oros_sacrifice("late", slot="Weapon2", augments=["Perfect Iron Rune (Weapon)"])

    gs_oro_dw = iv4.MaaGearSpec(sword_base="Oro's Sacrifice", giants_blood=True, offhand_mode="same_2h")
    its_oro = {it.slot: it for it in iv4.build_maa_architecture_items("late", gs_oro_dw)}
    assert its_oro["Weapon2"].augments == []
    assert its_oro["Offhand2"].augments == []

    # Redblade Banner & Heraldric Tower Shield (live poe2db.tw/us/Redblade_Banner)
    assert ib.BASES["Heraldric Tower Shield"].base_armour == pytest.approx(111.0)
    rb = iv4.make_redblade_banner("late")
    assert "25% increased Block chance" in rb.unique_lines
    assert "105% increased Armour" in rb.unique_lines
    assert rb.computed_local["block"] == pytest.approx(26.0 * 1.25, abs=0.1)


def test_dw_uniques_no_double_count_local_stats_and_oro_sacrificial_flame(saved_maa_results: dict) -> None:
    """Agnar cold is weapon-local, weapon leech does not double-sum, and Oro's Sacrificial Flame is 0 unless generated."""
    ag1 = v3it.make_agnar("late", 95, slot="Weapon2")
    assert ag1.computed_local["cold_min"] == pytest.approx(3.0 * 95)
    assert ag1.computed_local["cold_max"] == pytest.approx(6.0 * 95)
    assert "flat_cold_min" not in ag1.computed_global
    assert "glob_cold_min" not in ag1.computed_global
    assert "cold_life_leech" not in ag1.computed_global
    assert ag1.computed_global["cold_leech_enabled"] == 1.0

    gs_1 = iv4.MaaGearSpec(sword_base="Agnar")
    gs_2 = iv4.MaaGearSpec(sword_base="Agnar", giants_blood=True, offhand_mode="same_2h")
    agg1 = ib.aggregate_gear(iv4.build_maa_architecture_items("late", gs_1), giants_blood=False)
    agg2 = ib.aggregate_gear(iv4.build_maa_architecture_items("late", gs_2), giants_blood=True)
    assert agg2["weapon_cold_min"] == pytest.approx(agg1["weapon_cold_min"])
    assert agg2["global"]["phys_life_leech"] == pytest.approx(agg1["global"]["phys_life_leech"])
    assert agg2["global"]["cold_leech_enabled"] == 1.0

    # Oro's Sacrifice: dual-wield does not sum oro_extra_fire_per_flame (stays 12.0), and 0 stacks gives 0 extra fire
    gs_oro2 = iv4.MaaGearSpec(sword_base="Oro's Sacrifice", giants_blood=True, offhand_mode="same_2h")
    agg_oro2 = ib.aggregate_gear(iv4.build_maa_architecture_items("late", gs_oro2), giants_blood=True)
    assert agg_oro2["global"]["oro_extra_fire_per_flame"] == pytest.approx(12.0)
    assert "sacrificial_flame_extra_fire" not in agg_oro2["global"]

    p_late = _make_base_late_payload(saved_maa_results)
    _, bp_base, _, jwls, disc = opt._replay_tier("late", p_late, impale_max_states=16)
    gs_oro1 = dataclasses.replace(iv4.MaaGearSpec.from_dict(p_late["gear_spec"]), sword_base="Oro's Sacrifice")
    its_oro1 = iv4.build_maa_architecture_items("late", gs_oro1, anoint_name=str(p_late.get("anoint_name") or ""))
    r_oro_0 = eng.simulate_v3_build_tier(
        dataclasses.replace(bp_base, sacrificial_flame_stacks=0.0),
        "late",
        fixed_alloc_nodes=list(p_late["alloc_nodes"]),
        ws2_nodes_override=list(p_late["weapon_set_2_nodes"]),
        ws1_nodes_override=list(p_late["weapon_set_1_nodes"]),
        items_override=its_oro1,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=p_late.get("travel_allocs"),
    )
    r_oro_3 = eng.simulate_v3_build_tier(
        dataclasses.replace(bp_base, sacrificial_flame_stacks=3.0),
        "late",
        fixed_alloc_nodes=list(p_late["alloc_nodes"]),
        ws2_nodes_override=list(p_late["weapon_set_2_nodes"]),
        ws1_nodes_override=list(p_late["weapon_set_1_nodes"]),
        items_override=its_oro1,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=p_late.get("travel_allocs"),
    )
    assert r_oro_3["offense"]["std"]["steady_state_dps"] > r_oro_0["offense"]["std"]["steady_state_dps"] * 1.10


def test_cyclone_dw_mitigates_hands_independently_and_ezomyte_curse_and_cold_leech(saved_maa_results: dict) -> None:
    """Cyclone DW mitigates each hand independently; Ezomyte lowers deferred boss armour; cold leech uses actual cold damage."""
    p_late = _make_base_late_payload(saved_maa_results)
    _, bp_base, its_base, jwls, disc = opt._replay_tier("late", p_late, impale_max_states=16)
    root = v2sim.CLASS_START_NODE["Duelist"]
    tg = TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=p_late["asc_nodes"], roots=[root])
    keep = {n for n in p_late["alloc_nodes"] if tg.eff_nodes.get(n, {}).get("isJewelSocket")}
    alloc_118 = _prune_leaves(set(p_late["alloc_nodes"]), 1, root, tg, keep)
    tmap_118 = {k: v for k, v in (p_late.get("travel_allocs") or {}).items() if k in set(alloc_118)}

    # Ezomyte Standard physical curse must strictly increase boss DPS vs Karui Standard on a physical Knight
    kp_ez = opt.get_duelist_asc_presets()["knight_banner_chariot_crusade_squire_ezomyte"]
    kp_ka = opt.get_duelist_asc_presets()["knight_banner_chariot_crusade_squire_karui"]
    r_ez, _, _, _, _ = _replay_quick(
        "late",
        p_late,
        alloc_nodes=alloc_118,
        travel_allocs=tmap_118,
        weapon_set_1_nodes=[],
        weapon_set_2_nodes=[],
        asc_id="Duelist2",
        asc_name="Knight",
        asc_nodes=list(kp_ez["nodes"]),
        asc_preset="knight_banner_chariot_crusade_squire_ezomyte",
        knight_standard="ezomyte",
        defensive_style="none",
        spirit_preset="wb_berserk_vit2",
        heralds=[],
    )
    r_ka, _, _, _, _ = _replay_quick(
        "late",
        p_late,
        alloc_nodes=alloc_118,
        travel_allocs=tmap_118,
        weapon_set_1_nodes=[],
        weapon_set_2_nodes=[],
        asc_id="Duelist2",
        asc_name="Knight",
        asc_nodes=list(kp_ka["nodes"]),
        asc_preset="knight_banner_chariot_crusade_squire_karui",
        knight_standard="karui",
        defensive_style="none",
        spirit_preset="wb_berserk_vit2",
        heralds=[],
        manual_actions={
            "rotation_flags": {**(p_late.get("manual_actions") or {}).get("rotation_flags", {}), "use_icry": True}
        },
    )
    assert r_ez["offense"]["std"]["steady_state_dps"] > r_ka["offense"]["std"]["steady_state_dps"]

    # Squire automation removes Infernal Cry cast time & manual count when socketed, and keeps them when not socketed
    r_sq_off, _, _, _, _ = _replay_quick(
        "late",
        p_late,
        alloc_nodes=alloc_118,
        travel_allocs=tmap_118,
        weapon_set_1_nodes=[],
        weapon_set_2_nodes=[],
        asc_id="Duelist2",
        asc_name="Knight",
        asc_nodes=list(kp_ka["nodes"]),
        asc_preset="knight_banner_chariot_crusade_squire_karui",
        knight_standard="karui",
        defensive_style="none",
        spirit_preset="wb_berserk_vit2",
        heralds=[],
        squire_skills=[],
        manual_actions={
            "rotation_flags": {**(p_late.get("manual_actions") or {}).get("rotation_flags", {}), "use_icry": True}
        },
    )
    assert r_ka["duelist_mechanics"]["squire_auto_warcry_mark"] is True
    assert r_sq_off["duelist_mechanics"]["squire_auto_warcry_mark"] is False
    assert r_ka["offense"]["sustain_detail"]["icry_casts_48cyc"] == 0
    assert r_sq_off["offense"]["sustain_detail"]["icry_casts_48cyc"] > 0
    assert r_ka["duelist_mechanics"]["squire_icry_casts_48cyc"] > 0
    assert (
        r_ka["manual_actions"]["bossing"]["timeline_s_48cyc"]
        < r_sq_off["manual_actions"]["bossing"]["timeline_s_48cyc"]
    )

    with pytest.raises(ValueError, match="Summon Squire"):
        _replay_quick(
            "late",
            p_late,
            alloc_nodes=alloc_118,
            travel_allocs=tmap_118,
            weapon_set_1_nodes=[],
            weapon_set_2_nodes=[],
            asc_id="Duelist2",
            asc_name="Knight",
            asc_nodes=list(kp_ka["nodes"]),
            defensive_style="none",
            spirit_preset="wb_berserk_vit2",
            heralds=[],
            squire_skills=["War Banner"],
        )

    # Cold leech: enabling cold_leech_enabled on a 0-cold build does NOT inflate leech by 1.30x
    its_no_cold = [
        dataclasses.replace(
            it,
            computed_global={
                k: v for k, v in it.computed_global.items() if k in ("cold_res", "max_cold_res") or "cold" not in k
            },
            computed_local={k: v for k, v in it.computed_local.items() if "cold" not in k},
        )
        for it in its_base
    ]
    its_no_cold_flag = list(its_no_cold)
    its_no_cold_flag[0] = dataclasses.replace(
        its_no_cold_flag[0], computed_global={**its_no_cold_flag[0].computed_global, "cold_leech_enabled": 1.0}
    )
    r_ll_0 = eng.simulate_v3_build_tier(
        bp_base,
        "late",
        fixed_alloc_nodes=list(p_late["alloc_nodes"]),
        ws2_nodes_override=list(p_late["weapon_set_2_nodes"]),
        ws1_nodes_override=list(p_late["weapon_set_1_nodes"]),
        items_override=its_no_cold,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=p_late.get("travel_allocs"),
    )
    r_ll_flag = eng.simulate_v3_build_tier(
        bp_base,
        "late",
        fixed_alloc_nodes=list(p_late["alloc_nodes"]),
        ws2_nodes_override=list(p_late["weapon_set_2_nodes"]),
        ws1_nodes_override=list(p_late["weapon_set_1_nodes"]),
        items_override=its_no_cold_flag,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=p_late.get("travel_allocs"),
    )
    assert r_ll_flag["offense"]["sustain_detail"]["avg_eff_leech_s"] == pytest.approx(
        r_ll_0["offense"]["sustain_detail"]["avg_eff_leech_s"], rel=5e-3
    )

    # On Agnar (heavy cold, low phys), cold_leech_enabled strictly increases life leech when below the 10% cap
    gs_ag = dataclasses.replace(iv4.MaaGearSpec.from_dict(p_late["gear_spec"]), sword_base="Agnar")
    its_ag = [
        dataclasses.replace(
            it,
            computed_global={
                **it.computed_global,
                **(
                    {"phys_life_leech": float(it.computed_global["phys_life_leech"]) * 0.2}
                    if "phys_life_leech" in it.computed_global
                    else {}
                ),
            },
        )
        for it in iv4.build_maa_architecture_items("late", gs_ag, anoint_name=str(p_late.get("anoint_name") or ""))
    ]
    its_ag_nocl = [
        dataclasses.replace(
            it,
            computed_global={k: v for k, v in it.computed_global.items() if k != "cold_leech_enabled"},
            unique_lines=[ln for ln in it.unique_lines if "Cold damage as well as Physical" not in ln],
        )
        for it in its_ag
    ]
    r_ag_cl = eng.simulate_v3_build_tier(
        bp_base,
        "late",
        fixed_alloc_nodes=list(p_late["alloc_nodes"]),
        ws2_nodes_override=[],
        ws1_nodes_override=[],
        items_override=its_ag,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=p_late.get("travel_allocs"),
    )
    r_ag_nocl = eng.simulate_v3_build_tier(
        bp_base,
        "late",
        fixed_alloc_nodes=list(p_late["alloc_nodes"]),
        ws2_nodes_override=[],
        ws1_nodes_override=[],
        items_override=its_ag_nocl,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=p_late.get("travel_allocs"),
    )
    assert (
        r_ag_cl["offense"]["sustain_detail"]["avg_eff_leech_s"]
        > r_ag_nocl["offense"]["sustain_detail"]["avg_eff_leech_s"]
    )

    # Cyclone DW mitigates each hand independently before nonlinear armour:
    # With two identical pure-phys swords (no +gem levels), per-hit clear Cyclone damage is 2 * mit(D), NOT mit(2*D).
    gb_alloc = _make_tree_with_giants_blood(p_late)
    its_1h_plain = [
        dataclasses.replace(
            it,
            computed_local={
                "phys_min": 50.0,
                "phys_max": 50.0,
                "aps": 1.25,
                "crit_chance": 5.0,
                "pdps": 62.5,
                "edps": 0.0,
                "cdps": 0.0,
                "total_dps": 62.5,
            },
            computed_global={},
            augments=[],
        )
        if it.slot == "Weapon2"
        else it
        for it in its_base
    ]
    mh_plain = next(it for it in its_1h_plain if it.slot == "Weapon2")
    oh_plain = dataclasses.replace(mh_plain, slot="Offhand2", name="Plain OH")
    # Empty WS1 means Set II clearing, where the Set II-only Sniper's Mark route is legal. Pin it so this check
    # does not depend on the saved Late route (Late clears on Set I with Dash kills only).
    bp_dw = dataclasses.replace(
        bp_base,
        giants_blood=True,
        use_smark=True,
        use_blade_conduit=False,
        map_charge_route="smark_rd",
    )
    its_1h_attr = [
        dataclasses.replace(
            it,
            computed_global={
                **it.computed_global,
                "dex": it.computed_global.get("dex", 0.0) + 70.0,
                "int": it.computed_global.get("int", 0.0) + 30.0,
            },
        )
        if it.slot == "Amulet1"
        else it
        for it in its_1h_plain
    ]
    r_c1 = eng.simulate_v3_build_tier(
        dataclasses.replace(bp_dw, weapon_mode="crit_2h"),
        "late",
        fixed_alloc_nodes=gb_alloc,
        ws2_nodes_override=[],
        ws1_nodes_override=[],
        items_override=its_1h_attr,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=None,
    )
    r_c2 = eng.simulate_v3_build_tier(
        dataclasses.replace(bp_dw, weapon_mode="crit_dw_2h"),
        "late",
        fixed_alloc_nodes=gb_alloc,
        ws2_nodes_override=[],
        ws1_nodes_override=[],
        items_override=[*its_1h_attr, oh_plain],
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=None,
    )
    # 0.65x AS * 2 separate hits = 1.30x (would exceed 1.30x if hands were summed before armour mitigation!)
    assert r_c1["clearing"]["map_charge_route"] == r_c2["clearing"]["map_charge_route"] == "smark_rd"
    assert r_c2["offense"]["clear_dps"] <= r_c1["offense"]["clear_dps"] * 1.32


def test_knight_ascendancy_budget_choices_and_real_export(saved_maa_results: dict) -> None:
    """Knight gets 118 pts (not 119), reports Knight choices only, detects node 52121, and exports via real path."""
    presets = opt.get_duelist_asc_presets()
    knight_presets = {k: v for k, v in presets.items() if v.get("asc_id") == "Duelist2"}
    assert len(knight_presets) >= 4
    for k_name, pr in knight_presets.items():
        nodes = set(pr["nodes"])
        if "honourbound" in k_name:
            assert "39210" in nodes
            if "oathsworn" in k_name:
                assert "14460" in nodes
            else:
                assert "14460" not in nodes
        else:
            assert "39210" not in nodes
            assert "14460" not in nodes

    assert eng.resolve_duelist_asc_meta(["52121"]) == ("Duelist2", "Knight", 2, "39383")
    assert eng.compute_asc_extra_passive_pts(["34463"], "Duelist1") == 1
    assert eng.compute_asc_extra_passive_pts(["50042"], "Duelist1") == 0
    kp = knight_presets["knight_banner_chariot_crusade_squire_kalguuran"]
    assert eng.compute_asc_extra_passive_pts(kp["nodes"], "Duelist2") == 0

    p_late = _make_base_late_payload(saved_maa_results)
    # 119 points MUST be rejected for Knight (legal cap is 118)
    with pytest.raises(ValueError, match="budget exceeded"):
        _replay_quick(
            "late",
            p_late,
            asc_id="Duelist2",
            asc_name="Knight",
            asc_nodes=list(kp["nodes"]),
            asc_preset="knight_banner_chariot_crusade_squire_kalguuran",
            knight_standard="kalguuran",
            defensive_style="none",
            spirit_preset="wb_berserk_vit2",
            heralds=[],
            weapon_set_1_nodes=[],
            weapon_set_2_nodes=[],
        )

    # Prune 1 leaf -> 118 points accepted
    root = v2sim.CLASS_START_NODE["Duelist"]
    tg = TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=p_late["asc_nodes"], roots=[root])
    keep = {n for n in p_late["alloc_nodes"] if tg.eff_nodes.get(n, {}).get("isJewelSocket")}
    alloc_118 = _prune_leaves(set(p_late["alloc_nodes"]), 1, root, tg, keep)
    tmap_118 = {k: v for k, v in (p_late.get("travel_allocs") or {}).items() if k in set(alloc_118)}
    r_k, bp_k, its_k, jwls_k, disc_k = _replay_quick(
        "late",
        p_late,
        alloc_nodes=alloc_118,
        travel_allocs=tmap_118,
        asc_id="Duelist2",
        asc_name="Knight",
        asc_nodes=list(kp["nodes"]),
        asc_preset="knight_banner_chariot_crusade_squire_kalguuran",
        knight_standard="kalguuran",
        knight_crusade_mode="boss_dmg",
        defensive_style="none",
        spirit_preset="wb_berserk_vit2",
        heralds=[],
        weapon_set_1_nodes=[],
        weapon_set_2_nodes=[],
    )
    assert bp_k.extra_passive_pts == 0
    assert r_k["point_budget"] == 118
    assert r_k["asc_id"] == "Duelist2"
    assert r_k["offense"]["max_rage"] >= 30
    assert "Bannerlord (36189)" in r_k["asc_choices"]
    assert "Manifold Master (50042)" not in r_k["asc_choices"]
    assert "Formative Years (30726)" not in r_k["asc_choices"]

    # Full progression exporter helpers preserve Knight identity and root 39383
    maa_v6 = next(b for b in eng.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    bp_exp = B._build_endgame_blueprint_from_raw(
        {
            **p_late,
            "asc_id": "Duelist2",
            "asc_nodes": list(kp["nodes"]),
            "asc_preset": "knight_banner_chariot_crusade_squire_kalguuran",
            "heralds": [],
            "knight_standard": "kalguuran",
        },
        maa_v6=maa_v6,
        is_v7=True,
        eff_karui="kaom",
    )
    assert bp_exp.asc_id == "Duelist2"
    assert bp_exp.asc_start == "39383"
    assert bp_exp.extra_passive_pts == 0
    assert bp_exp.heralds == ()
    assert B._resolve_stage_asc_nodes(r_k, B.ASC_STAGES[8])[0] == "39383"
    assert "62386" not in B._resolve_stage_asc_nodes(r_k, B.ASC_STAGES[8])

    # Real export_endgame_stage_with_jewels path
    doc_k, xml_k = B.export_endgame_stage_with_jewels(9, r_k, its_k, jewel_loadout=jwls_k, disconnected_nodes=disc_k)
    assert doc_k["ascendancy"] == "Duelist2"
    assert 'ascendClassName="Knight"' in xml_k
    assert 'ascendClassId="2"' in xml_k
    assert "{36189,4106}" in xml_k

    # Honourbound strips Rage
    honour_nodes = ["55891", "39210", "60122", "14460", "60949", "7040", "15395", "52006"]
    r_hb, _, _, _, _ = _replay_quick(
        "late",
        p_late,
        alloc_nodes=alloc_118,
        travel_allocs=tmap_118,
        asc_id="Duelist2",
        asc_name="Knight",
        asc_nodes=honour_nodes,
        defensive_style="none",
        spirit_preset="wb_berserk_vit2",
        heralds=[],
        weapon_set_1_nodes=[],
        weapon_set_2_nodes=[],
    )
    assert r_hb["offense"]["max_rage"] == 0


def test_exporter_preserves_offhand2_laviangas_and_abundance(saved_maa_results: dict) -> None:
    """Exporter emits Offhand2 in Solved Exile, Lavianga's Spirits in Flask 2, and Abundance (14514) / Restraint (60964)."""
    gs_dw = iv4.MaaGearSpec(sword_base="Greatsword", giants_blood=True, offhand_mode="same_2h")
    its_dw = iv4.build_maa_architecture_items("late", gs_dw)
    gear_sum = [
        {
            "slot": it.slot,
            "rarity": it.rarity,
            "name": it.name,
            "base": it.base_name,
            "ilvl": it.ilvl,
            "quality": it.quality,
            "lines": it.all_explicit_lines(),
            "augments": it.augments,
            "notes": it.notes,
        }
        for it in its_dw
    ]
    se_slots = B.stage_gear_notes(9, gear_sum, use_laviangas=True, has_blood_magic=False)
    assert any(s["inventory_id"] == "Weapon2" and s.get("slot_x", 0) == 1 for s in se_slots)
    assert any(s.get("unique_name") == "Lavianga's Spirits" for s in se_slots)

    p_late = _make_base_late_payload(saved_maa_results)
    spec_ab = B._make_pob_stage_spec(
        snum=7,
        sname="Abundance Lav",
        clv=75,
        pts=99,
        alloc_nodes=list(p_late["alloc_nodes"]),
        disc_list=[],
        ws1_nodes=[],
        ws2_nodes=[],
        asc_nodes=list(p_late["asc_nodes"]),
        ws1_tmap=dict(p_late["travel_allocs"]),
        sbar=[],
        attrs=(200, 150, 100),
        gear_list=None,
        jewels=(),
        include_flasks=True,
        has_blood_magic=False,
        end_result={**p_late, "use_laviangas": True, "defensive_style": "abundance"},
    )
    assert "Lavianga's Spirits" in spec_ab.items_by_slot["Flask 2"]
    assert (57008, 14514) in spec_ab.extra_mastery_effects

    spec_re = B._make_pob_stage_spec(
        snum=7,
        sname="Restraint",
        clv=75,
        pts=99,
        alloc_nodes=list(p_late["alloc_nodes"]),
        disc_list=[],
        ws1_nodes=[],
        ws2_nodes=[],
        asc_nodes=list(p_late["asc_nodes"]),
        ws1_tmap=dict(p_late["travel_allocs"]),
        sbar=[],
        attrs=(200, 150, 100),
        gear_list=None,
        jewels=(),
        include_flasks=False,
        end_result={**p_late, "defensive_style": "restraint"},
    )
    assert (57008, 60964) in spec_re.extra_mastery_effects


def test_dread_banner_overcap_only_and_wind_dancer_stages(saved_maa_results: dict) -> None:
    """Dread Banner raises current res only when overcapped; Wind Dancer averages strictly < 3 stages when hit."""
    p_late = _make_base_late_payload(saved_maa_results)
    r_db, _, _, _, _ = _replay_quick("late", p_late, spirit_preset="db_wb_berserk", heralds=[])
    assert r_db["combat_defenses"]["dread_banner_active"] is True
    raw_f = float(r_db["defenses"]["raw_res"]["fire"])
    assert r_db["combat_defenses"]["combat_fire_res_pct"] <= min(79.0, raw_f) + 1e-6

    r_wd, _, _, _, _ = _replay_quick("late", p_late, spirit_preset="wd_wb_berserk_prec1", heralds=[])
    assert r_wd["combat_defenses"]["wind_dancer_active"] is True
    assert 0.0 < r_wd["combat_defenses"]["wind_dancer_avg_stages"] < 3.0


def test_maa_search_sig_heralds_and_52121_and_check_budget(saved_maa_results: dict) -> None:
    """_maa_sig normalizes absent/None heralds to Herald of Blood (distinct from []), detects 52121, and handles missing jewel_summary."""
    base = _make_base_late_payload(saved_maa_results)
    no_hr = {k: v for k, v in base.items() if k != "heralds"}
    s_absent = ms._maa_sig("late", no_hr, 160)
    s_none = ms._maa_sig("late", {**no_hr, "heralds": None}, 160)
    s_hob = ms._maa_sig("late", {**no_hr, "heralds": ["Herald of Blood"]}, 160)
    s_empty = ms._maa_sig("late", {**no_hr, "heralds": []}, 160)
    assert s_absent == s_none == s_hob
    assert s_empty != s_absent

    # 52121 alone triggers Duelist2 detection
    k_no_id = {k: v for k, v in base.items() if k != "asc_id"}
    s_52121 = ms._maa_sig("late", {**k_no_id, "asc_nodes": ["52121"]}, 160)
    s_52121_id = ms._maa_sig("late", {**k_no_id, "asc_nodes": ["52121"], "asc_id": "Duelist2"}, 160)
    assert s_52121 == s_52121_id

    fake_res = {
        "attributes": {"str": 200, "dex": 150, "int": 100, "req_str": 100, "req_dex": 100, "req_int": 50},
        "spirit": {"used": 90, "total": 100},
    }
    with (
        mock.patch.object(ms.maa_opt, "_replay_tier", return_value=(fake_res, None, [], None, [])),
        mock.patch.object(
            ms.maa_opt, "build_maa_whole_build_cost_ledger", return_value={"within_known_budget_gate": True}
        ) as m_led,
    ):
        assert ms._check_budget("late", base, impale_states=16) is True
        passed_row = m_led.call_args[0][1]
        assert passed_row["jewel_summary"] == {"total_price_div": 0.0, "jewels": []}


def test_r2_agnar_default_runes_restored() -> None:
    """Agnar (Vampiric Longsword) is not Bejewelled: default runes are restored and custom runes are accepted."""
    ag_late = v3it.make_agnar("late", 95, slot="Weapon2")
    assert ag_late.augments == ["Saqawal's Rune of the Sky", "Perfect Iron Rune (Weapon)"]
    ag_early = v3it.make_agnar("early", 75, slot="Weapon2")
    assert ag_early.augments == ["Greater Iron Rune (Weapon)", "Greater Iron Rune (Weapon)"]
    ag_oh = v3it.make_agnar("late", 95, slot="Offhand2")
    assert len(ag_oh.augments) == 2
    ag_custom = v3it.make_agnar("late", 95, slot="Weapon2", augments=["Perfect Iron Rune (Weapon)"])
    assert ag_custom.augments == ["Perfect Iron Rune (Weapon)"]


def test_r2_squire_icry_no_player_empowerment_and_sig(saved_maa_results: dict) -> None:
    """Squire-cast Infernal Cry saves cast time/cost without empowering player; only modeled skills allowed; _maa_sig distinguishes."""
    presets = opt.get_duelist_asc_presets()
    kp = presets["knight_banner_chariot_crusade_squire_kalguuran"]
    p_late = _make_base_late_payload(saved_maa_results)
    root = v2sim.CLASS_START_NODE["Duelist"]
    tg = TreeGraph("Duelist", ascendancy_id="Duelist2", asc_nodes=list(kp["nodes"]), roots=[root])
    disc = {str(n) for n in (p_late.get("disconnected_nodes") or ())}
    keep = {str(n) for n in p_late["alloc_nodes"] if tg.eff_nodes.get(str(n), {}).get("isJewelSocket")}
    k_alloc = _prune_leaves({str(n) for n in p_late["alloc_nodes"]}, 1, root, tg, keep)

    common = {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_nodes": list(kp["nodes"]),
        "asc_preset": "knight_banner_chariot_crusade_squire_kalguuran",
        "knight_standard": "kalguuran",
        "defensive_style": "none",
        "spirit_preset": "wb_berserk_vit2",
        "heralds": [],
        "alloc_nodes": k_alloc,
        "disconnected_nodes": sorted(disc, key=int),
        "weapon_set_1_nodes": [],
        "weapon_set_2_nodes": [],
        "manual_actions": {
            "rotation_flags": {**(p_late.get("manual_actions") or {}).get("rotation_flags", {}), "use_icry": True}
        },
    }
    with pytest.raises(ValueError, match="not supported for Summon Squire"):
        _replay_quick("late", p_late, **common, squire_skills=["Worldcutter"])

    r_sq, _, _, _, _ = _replay_quick("late", p_late, **common, squire_skills=["Infernal Cry", "Sniper's Mark"])
    assert r_sq["duelist_mechanics"]["squire_icry_casts_48cyc"] > 0
    assert not any(a["skill"] == "Infernal Cry" for a in r_sq["manual_actions"]["bossing"]["setup_actions"])
    assert float(r_sq["offense"]["exp"]["emp_diag"]["wc_emp_avg"]) == pytest.approx(0.0)

    r_man, _, _, _, _ = _replay_quick("late", p_late, **common, squire_skills=[])
    assert r_man["duelist_mechanics"]["squire_icry_casts_48cyc"] == 0
    assert float(r_man["offense"]["exp"]["emp_diag"]["wc_emp_avg"]) > 0.0

    # _maa_sig distinguishes squire_skills and normalizes absent -> preset default
    k_row = {**p_late, **common}
    k_row.pop("squire_skills", None)
    s_abs = ms._maa_sig("late", k_row, 160)
    s_def = ms._maa_sig("late", {**k_row, "squire_skills": ["Sniper's Mark", "Infernal Cry"]}, 160)
    s_empty = ms._maa_sig("late", {**k_row, "squire_skills": []}, 160)
    s_one = ms._maa_sig("late", {**k_row, "squire_skills": ["Sniper's Mark"]}, 160)
    assert s_abs == s_def
    assert len({s_def, s_empty, s_one}) == 3
    # Non-Knight ignores squire_skills
    assert ms._maa_sig("late", {**p_late, "squire_skills": ["Infernal Cry"]}, 160) == ms._maa_sig(
        "late", {**p_late, "squire_skills": []}, 160
    )


def test_r2_giants_blood_set1_validated_independently(saved_maa_results: dict) -> None:
    """Giant's Blood allocated only in Set II (ws2_nodes) without Set I is rejected in both sim and export."""
    p_late = _make_base_late_payload(saved_maa_results)
    gb_alloc = _make_tree_with_giants_blood({**p_late, "weapon_set_1_nodes": [], "weapon_set_2_nodes": []})
    bp_base = next(b for b in eng.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    jwls, disc = B._deserialize_stage_jewels(p_late)
    items = iv4.build_maa_architecture_items(
        "late",
        iv4.MaaGearSpec(sword_base="Greatsword", giants_blood=True, offhand_mode="same_2h"),
        anoint_name=str(p_late.get("anoint_name") or ""),
    )
    # Put 32349 exclusively in ws2_nodes so Set II has it but Set I does not
    with pytest.raises(ValueError, match="Set I"):
        eng.simulate_v3_build_tier(
            dataclasses.replace(
                bp_base,
                asc_nodes=list(p_late["asc_nodes"]),
                giants_blood=True,
                weapon_mode="crit_dw_2h",
            ),
            "late",
            fixed_alloc_nodes=gb_alloc,
            ws2_nodes_override=[eng.GIANTS_BLOOD_NODE],
            ws1_nodes_override=[],
            items_override=items,
            jewel_loadout=jwls,
            disconnected_nodes=disc,
            impale_max_states=16,
            amulet_anoint=str(p_late.get("anoint_name") or ""),
            enforce_price_cap=False,
            travel_allocs_override=None,
        )

    fake_sim = {
        **p_late,
        "giants_blood": True,
        "alloc_nodes": gb_alloc,
        "weapon_set_2_nodes": [eng.GIANTS_BLOOD_NODE],
        "weapon_set_1_nodes": [],
    }
    with pytest.raises(ValueError, match="Set I"):
        B.export_endgame_stage_with_jewels(9, fake_sim, items, jewel_loadout=jwls, disconnected_nodes=disc)


def test_r2_dw_requires_two_equipped_weapons(saved_maa_results: dict) -> None:
    """Blueprint weapon_mode='crit_dw_2h' without an equipped offhand weapon must NOT apply dual-wield bonuses."""
    p_late = _make_base_late_payload(saved_maa_results)
    gb_alloc = _make_tree_with_giants_blood({**p_late, "weapon_set_1_nodes": [], "weapon_set_2_nodes": []})
    jwls, disc = B._deserialize_stage_jewels(p_late)
    items_1w = iv4.build_maa_architecture_items(
        "late",
        iv4.MaaGearSpec(sword_base="Agnar", giants_blood=False, offhand_mode="none"),
        anoint_name=str(p_late.get("anoint_name") or ""),
    )
    bp_base = next(b for b in eng.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    kw = {
        "fixed_alloc_nodes": gb_alloc,
        "ws2_nodes_override": [],
        "ws1_nodes_override": [],
        "items_override": items_1w,
        "jewel_loadout": jwls,
        "disconnected_nodes": disc,
        "impale_max_states": 16,
        "amulet_anoint": str(p_late.get("anoint_name") or ""),
        "enforce_price_cap": False,
        "travel_allocs_override": None,
    }
    r_2h = eng.simulate_v3_build_tier(
        dataclasses.replace(bp_base, asc_nodes=list(p_late["asc_nodes"]), giants_blood=True, weapon_mode="crit_2h"),
        "late",
        **kw,
    )
    r_dw_flag = eng.simulate_v3_build_tier(
        dataclasses.replace(bp_base, asc_nodes=list(p_late["asc_nodes"]), giants_blood=True, weapon_mode="crit_dw_2h"),
        "late",
        **kw,
    )
    assert r_dw_flag["duelist_mechanics"]["cyc_dw_as_mult"] == pytest.approx(1.0)
    assert r_dw_flag["duelist_mechanics"]["cyc_dw_hit_mult"] == pytest.approx(1.0)
    assert r_dw_flag["offense"]["clear_dps"] == r_2h["offense"]["clear_dps"]


def test_r2_mixed_dw_local_no_phys_and_per_hand_leech(saved_maa_results: dict) -> None:
    """Oro's 'No Physical Damage' stays local to Oro's hand, and weapon-local leech is resolved per hand (not averaged)."""
    oro = v3it.make_oros_sacrifice("late", slot="Weapon2")
    assert "no_phys_dmg" not in oro.computed_global
    assert oro.computed_local.get("no_phys_dmg") == pytest.approx(1.0)

    base_items = [
        it
        for it in iv4.build_maa_architecture_items("late", iv4.MaaGearSpec(sword_base="Greatsword"))
        if it.slot != "Weapon2"
    ]
    # Strip any non-weapon phys_life_leech so only weapon-local leech contributes
    base_no_ll = [
        dataclasses.replace(it, computed_global={k: v for k, v in it.computed_global.items() if k != "phys_life_leech"})
        for it in base_items
    ]
    gs_oh = next(
        it
        for it in iv4.build_maa_architecture_items("late", iv4.MaaGearSpec(sword_base="Greatsword"))
        if it.slot == "Weapon2"
    )
    gs_oh_noll = dataclasses.replace(
        gs_oh,
        slot="Offhand2",
        name="Zero Leech Greatsword",
        computed_global={k: v for k, v in gs_oh.computed_global.items() if k != "phys_life_leech"},
    )
    agg_mix = ib.aggregate_gear([*base_no_ll, oro, gs_oh_noll], giants_blood=True)
    assert "no_phys_dmg" not in agg_mix["global"]
    assert agg_mix["mh_local"].get("no_phys_dmg") == pytest.approx(1.0)
    assert not agg_mix["oh_local"].get("no_phys_dmg")
    assert agg_mix["weapon_phys_max"] > 100.0
    assert agg_mix["non_wep_phys_life_leech"] == pytest.approx(0.0)

    # Give Oro's (0 phys) a huge local 20% phys_life_leech while the phys OH has 0% leech:
    # Under naive averaging (10% * OH phys), effective life leech is large; per-hand, it must be strictly 0!
    oro_ll = dataclasses.replace(oro, computed_global={**oro.computed_global, "phys_life_leech": 20.0})
    agg_ll = ib.aggregate_gear([*base_no_ll, oro_ll, gs_oh_noll], giants_blood=True)
    assert agg_ll["mh_phys_life_leech"] == pytest.approx(20.0)
    assert agg_ll["oh_phys_life_leech"] == pytest.approx(0.0)

    p_late = _make_base_late_payload(saved_maa_results)
    gb_alloc = _make_tree_with_giants_blood({**p_late, "weapon_set_1_nodes": [], "weapon_set_2_nodes": []})
    jwls, disc = B._deserialize_stage_jewels(p_late)
    bp_base = next(b for b in eng.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    attr_items = [
        it
        for it in iv4.build_maa_architecture_items(
            "late",
            iv4.MaaGearSpec(amulet_mode="rare_melee_spirit_attr"),
            anoint_name=str(p_late.get("anoint_name") or ""),
        )
        if it.slot == "Amulet1"
    ]
    base_no_ll_attr = [
        *(it for it in base_no_ll if it.slot != "Amulet1"),
        *(
            dataclasses.replace(
                it,
                computed_global={
                    **{k: v for k, v in it.computed_global.items() if k != "phys_life_leech"},
                    "dex": it.computed_global.get("dex", 0.0) + 55.0,
                    "int": it.computed_global.get("int", 0.0) + 20.0,
                },
            )
            for it in attr_items
        ),
    ]
    r_mix = eng.simulate_v3_build_tier(
        dataclasses.replace(bp_base, asc_nodes=list(p_late["asc_nodes"]), giants_blood=True, weapon_mode="crit_dw_2h"),
        "late",
        fixed_alloc_nodes=gb_alloc,
        ws2_nodes_override=[],
        ws1_nodes_override=[],
        items_override=[*base_no_ll_attr, oro_ll, gs_oh_noll],
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=16,
        amulet_anoint=str(p_late.get("anoint_name") or ""),
        enforce_price_cap=False,
        travel_allocs_override=None,
    )
    assert float(r_mix.get("sustain", {}).get("avg_eff_leech_s", 0.0)) == pytest.approx(0.0)


def test_r2_knight_search_budget_and_refinement_blueprint(saved_maa_results: dict) -> None:
    """maa_search._asc_budget gives Knight 118/24 (late) and 121/24 (chase); refinement blueprint builder preserves Knight."""
    assert ms._asc_budget("late", "knight_banner_chariot_crusade_squire_kalguuran") == (118, 24)
    assert ms._asc_budget("chase", "knight_banner_chariot_crusade_squire_kalguuran") == (121, 24)
    maa_key = next(k for k, v in opt._MAA_ASC_PRESETS.items() if v.get("asc_id", "Duelist1") == "Duelist1")
    assert ms._asc_budget("late", maa_key) == (119, 30)

    p_late = _make_base_late_payload(saved_maa_results)
    kp = opt._MAA_ASC_PRESETS["knight_banner_chariot_crusade_squire_ezomyte"]
    k_seed = {
        **p_late,
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_nodes": list(kp["nodes"]),
        "asc_preset": "knight_banner_chariot_crusade_squire_ezomyte",
        "knight_standard": "ezomyte",
        "heralds": [],
        "spirit_preset": "db_wb_berserk",
        "squire_skills": ["Sniper's Mark"],
    }
    bp0 = next(b for b in eng.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    bp_built = B._build_endgame_blueprint_from_raw(k_seed, maa_v6=bp0, is_v7=True, eff_karui="kaom")
    assert bp_built.asc_id == "Duelist2"
    assert bp_built.asc_start == "39383"
    assert bp_built.extra_passive_pts == 0
    assert bp_built.heralds == ()
    assert bp_built.knight_standard == "ezomyte"
    assert bp_built.squire_skills == ("Sniper's Mark",)


def test_r2_exporter_parity_spirit_knight_flasks_defensive_style(saved_maa_results: dict) -> None:
    """Exporter includes Dread Banner/Wind Dancer/HoI/HoT, Knight root 39383 + Squire + Vulnerability, Lavianga's, and 57008 text."""
    p_late = _make_base_late_payload(saved_maa_results)
    # 1. Dread Banner + War Banner + Berserk (84/100 Spirit, empty Berserk supports) must pass legality (<= 9 slots)
    r_db, _, _, _, _ = _replay_quick(
        "late", p_late, spirit_preset="db_wb_berserk", heralds=[], clear_skill_mode="cyclone"
    )
    sbar_db = B.stage_skill_bar(9, r_db)
    assert "Dread Banner" in {sk for sk, _, _ in sbar_db}
    unset_db = sum(1 for it in (r_db.get("gear_summary") or ()) if str(it.get("base") or "") == "Unset Ring")
    sp_used, _ = B.assert_stage_legal(9, sbar_db, 95, 400, 300, 200, 99, 100, extra_skill_slots=unset_db)
    assert sp_used <= 100

    # Wind Dancer, Herald of Ice, Herald of Thunder are emitted when active
    fake_sp = {**p_late, "active_spirit_gems": ["Wind Dancer", "Herald of Ice", "Herald of Thunder"]}
    sbar_names = {sk for sk, _, _ in B.stage_skill_bar(9, fake_sp)}
    assert {"Wind Dancer", "Herald of Ice", "Herald of Thunder"} <= sbar_names

    # 2. Standalone Knight export includes 39383, Summon Squire, and Vulnerability (Ezomyte)
    kp = opt._MAA_ASC_PRESETS["knight_banner_chariot_crusade_squire_ezomyte"]
    root = v2sim.CLASS_START_NODE["Duelist"]
    tg_k = TreeGraph("Duelist", ascendancy_id="Duelist2", asc_nodes=list(kp["nodes"]), roots=[root])
    keep_k = {str(n) for n in p_late["alloc_nodes"] if tg_k.eff_nodes.get(str(n), {}).get("isJewelSocket")}
    k_alloc = _prune_leaves({str(n) for n in p_late["alloc_nodes"]}, 1, root, tg_k, keep_k)
    r_k, _, k_items, k_jwls, k_disc = _replay_quick(
        "late",
        {
            **p_late,
            "manual_actions": {
                **(p_late.get("manual_actions") or {}),
                "rotation_flags": {
                    **((p_late.get("manual_actions") or {}).get("rotation_flags") or {}),
                    "use_sand_scour": False,
                },
            },
        },
        asc_id="Duelist2",
        asc_name="Knight",
        asc_nodes=[n for n in kp["nodes"] if str(n) != "39383"],
        asc_preset="knight_banner_chariot_crusade_squire_ezomyte",
        knight_standard="ezomyte",
        defensive_style="none",
        spirit_preset="db_wb_berserk",
        heralds=[],
        clear_skill_mode="cyclone",
        alloc_nodes=k_alloc,
        weapon_set_1_nodes=[],
        weapon_set_2_nodes=[],
    )
    doc_k, xml_txt = B.export_endgame_stage_with_jewels(
        9, r_k, k_items, jewel_loadout=k_jwls, disconnected_nodes=k_disc
    )
    assert "39383" in xml_txt
    assert "Summon Squire" in xml_txt
    assert "Vulnerability" in xml_txt
    assert "Dread Banner" in xml_txt
    assert B.RAW_NODES["39383"]["id"] in {p["id"] for p in doc_k["passives"]}

    # 3. Standalone Early mana export includes Lavianga's Spirits in PoB XML
    p_early = json.loads(json.dumps(saved_maa_results["early"]))
    gs_e = {**(p_early.get("gear_spec") or {}), "sustain_mode": "mana", "use_laviangas": True}
    if gs_e.get("helm_mode") == "blood_price":
        gs_e["helm_mode"] = "rare_crit"
    r_e, _, e_items, e_jwls, e_disc = _replay_quick("early", p_early, gear_spec=gs_e, use_laviangas=True)
    _, xml_e = B.export_endgame_stage_with_jewels(7, r_e, e_items, jewel_loadout=e_jwls, disconnected_nodes=e_disc)
    assert "Lavianga's Spirits" in xml_e

    # 4. Solved Exile Defensive Styles (57008) text adapts to abundance / restraint / bait_and_switch
    sbar_e = B.stage_skill_bar(9, p_late)

    def _note_57008(style: str) -> str:
        d = B._build_stage_build_doc(
            snum=9,
            sname="Test",
            slug="test",
            alloc_nodes=list(p_late["alloc_nodes"]),
            disc_list=[],
            ws1_nodes=[],
            ws2_nodes=[],
            asc_nodes=list(p_late["asc_nodes"]),
            tmap=dict(p_late["travel_allocs"]),
            sbar=sbar_e,
            guide_txt="測試",
            gear_list=list(p_late["gear_summary"]),
            pob_url="https://poe.ninja/poe2/pob/local-dry-run",
            end_result={**p_late, "defensive_style": style},
        )
        return next(p["additional_text"] for p in d["passives"] if p["id"] == B.RAW_NODES["57008"]["id"])

    assert "豐饒" in _note_57008("abundance")
    assert "克制" in _note_57008("restraint")
    assert _note_57008("bait_and_switch") == B._MAA_ASC_CHOICE_NOTES_ZH["57008"]


def test_r2_redblade_banner_double_power_and_datamine_file(saved_maa_results: dict) -> None:
    """Redblade Banner doubles Unique Power (20 -> 40 -> 4 base Infernal Cry charges, 5 with Ruin); local card is refreshed."""
    rb_path = Path(__file__).resolve().parents[1] / "data" / "poe2db_1.0" / "Redblade_Banner.txt"
    rb_txt = rb_path.read_text(encoding="utf-8")
    assert "Block chance:" in rb_txt and "26%" in rb_txt
    assert "double Power" in rb_txt
    assert "(20" in rb_txt and "30)" in rb_txt
    assert "(80" in rb_txt and "120)" in rb_txt

    p_late = _make_base_late_payload(saved_maa_results)
    gb_alloc = _make_tree_with_giants_blood({**p_late, "weapon_set_1_nodes": [], "weapon_set_2_nodes": []})
    jwls, disc = B._deserialize_stage_jewels(p_late)
    items_plain = [
        dataclasses.replace(
            it,
            computed_global={
                **it.computed_global,
                "dex": it.computed_global.get("dex", 0.0) + 40.0,
                "int": it.computed_global.get("int", 0.0) + 20.0,
            },
        )
        if it.slot == "Amulet1"
        else it
        for it in iv4.build_maa_architecture_items(
            "late",
            iv4.MaaGearSpec(sword_base="Greatsword", amulet_mode="rare_melee_spirit_attr"),
            anoint_name=str(p_late.get("anoint_name") or ""),
        )
    ]
    items_rb = [
        dataclasses.replace(
            it,
            computed_global={
                **it.computed_global,
                "dex": it.computed_global.get("dex", 0.0) + 40.0,
                "int": it.computed_global.get("int", 0.0) + 20.0,
            },
        )
        if it.slot == "Amulet1"
        else it
        for it in iv4.build_maa_architecture_items(
            "late",
            iv4.MaaGearSpec(
                sword_base="Greatsword",
                giants_blood=True,
                offhand_mode="redblade_banner",
                amulet_mode="rare_melee_spirit_attr",
            ),
            anoint_name=str(p_late.get("anoint_name") or ""),
        )
    ]
    bp_base = next(b for b in eng.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    asc_no_ruin = [n for n in p_late["asc_nodes"] if str(n) != "32805"]
    if "49122" not in {str(n) for n in asc_no_ruin}:
        asc_no_ruin.append("49122")
    asc_ruin = [n for n in asc_no_ruin if str(n) != "49122"] + ["32805"]

    def _run(its, asc_n, gb):
        return eng.simulate_v3_build_tier(
            dataclasses.replace(bp_base, asc_nodes=asc_n, giants_blood=gb, weapon_mode="crit_2h"),
            "late",
            fixed_alloc_nodes=gb_alloc,
            ws2_nodes_override=[],
            ws1_nodes_override=[],
            items_override=its,
            jewel_loadout=jwls,
            disconnected_nodes=disc,
            impale_max_states=16,
            amulet_anoint=str(p_late.get("anoint_name") or ""),
            enforce_price_cap=False,
            travel_allocs_override=None,
        )

    # Strict Weapon-Set Mastery Isolation (`Master_at_Arms.txt:49`):
    # - `asc_ruin` keeps Malice (`8478`) on Set II and Ruin (`32805`) on Set I -> ZERO Ruin leak into Set II bossing (4 charges)!
    # - Replacing Set II Malice (`8478`) with Ruin (`32805`) puts Ruin on Set II -> 5 empowered attacks!
    asc_ws2_ruin = [n for n in asc_ruin if str(n) != "8478"]
    assert _run(items_plain, asc_no_ruin, False)["duelist_mechanics"]["icry_max_emp_charges"] == 2
    assert _run(items_rb, asc_no_ruin, True)["duelist_mechanics"]["icry_max_emp_charges"] == 4
    assert _run(items_rb, asc_ruin, True)["duelist_mechanics"]["icry_max_emp_charges"] == 4
    assert _run(items_rb, asc_ws2_ruin, True)["duelist_mechanics"]["icry_max_emp_charges"] == 5
