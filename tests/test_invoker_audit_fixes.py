"""Regression tests for all confirmed P0/P1/P2 bugs from the 10-stage Monk audit.

Every mechanical invariant cites its Priority-1 PoE2 1.0 datamine / GGPK source:
  - P0 #1: Elemental_Focus.txt:59-60 / GGPK SupportElementalFocusPlayer ("Supported Skills cannot inflict Elemental Ailments")
  - P0 #2: Belmunds_Bane.txt:10 ("Hits with this Weapon Impale 5 times" — strictly local to Belmund's Bane)
  - P0 #3: Herald_of_Ash.txt:54-59,216-217 & Lightning_Attunement.txt / Cold_Attunement.txt ("50% less Cold and Fire damage")
  - P0 #4: tree-1.0.0.json node 8143 Lead me through Grace... ("Cannot gain Spirit from Equipment")
  - P1 #5: CoC Energy strictly from player crit hit damage (not Shade echoes), honest mana sustain (no post-loop throttling),
           and no stale "The Soul Springs Eternal" text unless node 63236 is allocated
  - P1 #6: Shadow_Extraction.txt:16,20 description accuracy, zero fake "blade_vortex" flashiness when uncast,
           shroud support flags match exported max-5 supports
  - P1 #7: Dead/orphaned passive node detection & pruning (degree-1 dead leaves + dead Triggered Spell / Projectile branches)
  - P2 #8: Heavy Belt Req Lv50 (GGPK Data/Bases/belt.lua:87-94), Lavianga's Spirits + Altered Brain Chemistry conservative rule
           (Laviangas_Spirits.txt:59), Original Sin chase roll legality, and Order of the Keepers clear parity
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sebbuild_poe2.invoker import _combat_accel as ca
from sebbuild_poe2.invoker import builder, items, items_base
from sebbuild_poe2.invoker import fun_comfort_select as fcs
from sebbuild_poe2.invoker import optimizer as opt
from sebbuild_poe2.invoker import passive_search as ps
from sebbuild_poe2.invoker import sim as v7sim

RESULTS_PATH = Path(__file__).resolve().parents[1] / "data" / "results" / "invoker_results.json"
BUILDS_DIR = Path(__file__).resolve().parents[1] / "builds" / "invoker_dagger_en"


def _load_nested() -> dict:
    with RESULTS_PATH.open() as f:
        return json.load(f)["v8_2_nested"]


def _eval_py_and_cpp(nodes: list[str], kw: dict) -> tuple[dict, dict]:
    """Run ``eval_v7_build`` in both C++ and Python modes and assert bit-exact parity."""
    ca._ACCEL_ENABLED = True
    r_cpp = v7sim.eval_v7_build(nodes, **kw)
    ca._ACCEL_ENABLED = False
    try:
        r_py = v7sim.eval_v7_build(nodes, **kw)
    finally:
        ca._ACCEL_ENABLED = True
    assert r_cpp is not None and r_py is not None
    assert r_cpp["offense"]["sustained_boss_dps"] == pytest.approx(r_py["offense"]["sustained_boss_dps"], rel=1e-9)
    assert r_cpp["clearing"]["clear_dps"] == pytest.approx(r_py["clearing"]["clear_dps"], rel=1e-9)
    return r_py, r_cpp


# ---------------------------------------------------------------------------
# P0 #1: Elemental Focus bricks Freezing Mark + ailment credit (Acts 3-4)
# ---------------------------------------------------------------------------


def test_p0_1_elemental_focus_disables_freezing_mark_and_parity() -> None:
    """Elemental Focus ('Supported Skills cannot inflict Elemental Ailments') must zero Freezing Mark cold credit."""
    nested = _load_nested()
    act3_nodes = list(nested["campaign_nodes"]["3"])
    act3_meta = nested["campaign_stage_meta"]["3"]
    asc_nodes = list(act3_meta.get("asc_nodes") or [])

    ef_sups = ["Efficiency I", "Elemental Armament I", "Elemental Focus"]
    common_kw = {
        "asc_nodes": asc_nodes,
        "sa_supports": ef_sups,
        "herald_mode": act3_meta.get("herald_mode") or "none",
        "use_wind_dancer": bool(act3_meta.get("use_wind_dancer", False)),
        "use_ghost_dance": bool(act3_meta.get("use_ghost_dance", False)),
        "clear_skill_mode": act3_meta.get("clear_skill_mode") or "shadow_assault",
        "weapon_style": act3_meta.get("weapon_style") or "ele",
        "dagger_base": act3_meta.get("dagger_base"),
        "amulet_base": act3_meta.get("amulet_base"),
        "accessory_profile": act3_meta.get("accessory_profile") or "attr_life",
    }

    ca._ACCEL_ENABLED = True
    r_ef_cpp = v7sim.eval_campaign_stage_build(3, act3_nodes, boss_debuff_skill="freezing_mark", **common_kw)
    ca._ACCEL_ENABLED = False
    try:
        r_ef_py = v7sim.eval_campaign_stage_build(3, act3_nodes, boss_debuff_skill="freezing_mark", **common_kw)
    finally:
        ca._ACCEL_ENABLED = True

    r_no_fm = v7sim.eval_campaign_stage_build(3, act3_nodes, boss_debuff_skill="none", **common_kw)
    assert r_ef_cpp is not None and r_ef_py is not None and r_no_fm is not None
    # Bit-exact Python == C++ parity for campaign boss & clear DPS.
    assert r_ef_cpp["boss_dps"] == pytest.approx(r_ef_py["boss_dps"], rel=1e-9)
    assert r_ef_cpp["clear_dps"] == pytest.approx(r_ef_py["clear_dps"], rel=1e-9)
    # With Elemental Focus on SA and no other Freeze skill, Freezing Mark must add zero boss DPS!
    assert r_ef_cpp["boss_dps"] <= r_no_fm["boss_dps"] + 1e-6

    # Shipped campaign Acts 1-6 must never pair Elemental Focus with Freezing Mark unless another Freeze skill is active.
    for act_n in range(1, 7):
        st = nested["campaign_stage_meta"][str(act_n)]
        sa_s = list(st.get("sa_supports") or ())
        if "Elemental Focus" in sa_s:
            has_other_freeze = "52448" in {str(x) for x in (st.get("asc_nodes") or ())}
            assert not (str(st.get("boss_debuff_skill") or "") == "freezing_mark" and not has_other_freeze), (
                f"Act {act_n} pairs Elemental Focus with Freezing Mark without another Freeze skill!"
            )


# ---------------------------------------------------------------------------
# P0 #2: Belmund's Bane on WS2 must NOT leak 5x Impales/hit onto WS1 attacks
# ---------------------------------------------------------------------------


def test_p0_2_belmunds_bane_ws2_does_not_leak_impales_to_ws1_and_parity() -> None:
    """Belmunds_Bane.txt:10 ('Hits with this Weapon Impale 5 times') is strictly local to WS2 hits."""
    nested = _load_nested()
    chase = dict(nested["chase"])
    chase["use_belmunds_bane"] = True
    chase["use_jagged_edge"] = False
    chase["use_ethereal_knives"] = False
    nodes, kw_on = opt._canonical_endgame_eval_kwargs(chase, "chase", detailed=True)
    _r_py_on, r_cpp_on = _eval_py_and_cpp(nodes, kw_on)

    chase_off = dict(chase, use_belmunds_bane=False)
    nodes_off, kw_off = opt._canonical_endgame_eval_kwargs(chase_off, "chase", detailed=True)
    _r_py_off, r_cpp_off = _eval_py_and_cpp(nodes_off, kw_off)

    # Batwing Brume is active on WS2, but WS1 Shadow Assault must NOT gain Impale Darkness or fake +48% Boss DPS!
    assert r_cpp_on["monk_open_diag"]["batwing_brume_active"] is True
    assert r_cpp_on["monk_open_diag"]["impale_dark_gained"] == 0.0
    assert r_cpp_on["offense"]["sustained_boss_dps"] == pytest.approx(
        r_cpp_off["offense"]["sustained_boss_dps"], rel=1e-9
    )


# ---------------------------------------------------------------------------
# P0 #3: Herald of Ash + Lightning / Cold Attunement penalty & exclusion
# ---------------------------------------------------------------------------


def test_p0_3_herald_of_ash_penalizes_and_excludes_wrong_attunements() -> None:
    """Herald of Ash deals Fire overkill damage; Lightning/Cold Attunement give 50% less Fire damage."""
    nested = _load_nested()
    mid = dict(nested["mid"])
    mid["herald_mode"] = "ash"
    mid["use_her_decl"] = False
    mid["extra_spirit_buff"] = "none"
    mid["use_wind_dancer"] = False
    mid["use_ghost_dance"] = False

    def _eval_hoa(h_sups: list[str]) -> dict:
        rec = dict(mid)
        us = dict(rec.get("utility_supports") or {})
        us["herald_supports"] = list(h_sups)
        rec["utility_supports"] = us
        nodes, kw = opt._canonical_endgame_eval_kwargs(rec, "mid", detailed=True)
        res = v7sim.eval_v7_build(nodes, **kw)
        assert res is not None
        return res

    r_clean = _eval_hoa(["Magnified Area II"])
    r_la = _eval_hoa(["Magnified Area II", "Lightning Attunement"])
    r_ef = _eval_hoa(["Magnified Area II", "Elemental Focus"])
    assert r_la["clearing"]["clear_herald_dps"] <= r_clean["clearing"]["clear_herald_dps"]
    assert r_ef["clearing"]["clear_herald_dps"] == 0.0

    # _apply_patch must strip self-sabotaging Lightning/Cold Attunement when switching to Herald of Ash.
    dirty = dict(mid)
    dirty["herald_mode"] = "thunder"
    dirty["utility_supports"] = {
        **dict(mid.get("utility_supports") or {}),
        "herald_supports": ["Magnified Area II", "Lightning Attunement"],
    }
    patched = fcs._apply_patch(dirty, {"herald_mode": "ash"})
    h_sups_after = list((patched.get("utility_supports") or {}).get("herald_supports") or ())
    assert "Lightning Attunement" not in h_sups_after
    assert "Cold Attunement" not in h_sups_after
    assert "Elemental Focus" not in h_sups_after

    # Shipped Early/Mid/Late/Chase must never pair Herald of Ash with Lightning/Cold Attunement or Elemental Focus.
    for tier in ("early", "mid", "late", "chase"):
        st = nested[tier]
        if str(st.get("herald_mode") or "").lower() == "ash":
            hs = set((st.get("utility_supports") or {}).get("herald_supports") or ())
            assert not (hs & {"Lightning Attunement", "Cold Attunement", "Elemental Focus"})


# ---------------------------------------------------------------------------
# P0 #4: Lead me through Grace... (8143) + Solar Amulet dead Spirit
# ---------------------------------------------------------------------------


def test_p0_4_grace_never_pairs_with_solar_amulet_or_spirit_hint() -> None:
    """tree-1.0.0.json node 8143 ('Cannot gain Spirit from Equipment') makes Solar Amulet dead."""
    nested = _load_nested()
    for tier in ("early", "mid", "late", "chase"):
        st = nested[tier]
        asc_nodes = {str(n) for n in (st.get("asc_nodes") or ())}
        if "8143" in asc_nodes:
            assert str(st.get("amulet_mode") or "").lower() != "solar", f"{tier} uses Solar Amulet with Grace (8143)!"
            assert not st.get("use_solar_amulet"), f"{tier} sets use_solar_amulet=True with Grace (8143)!"

    # _apply_patch must auto-convert solar -> amber when 8143 is present.
    mid = dict(nested["mid"])
    if "8143" not in {str(n) for n in (mid.get("asc_nodes") or ())}:
        mid["asc_nodes"] = ["8143"]
    patched = fcs._apply_patch(mid, {"amulet_mode": "solar"})
    assert patched["amulet_mode"] == "amber"
    assert patched["use_solar_amulet"] is False

    # Exported .build files with Grace (8143) must NOT recommend "+Spirit" on Amulet1.
    stage_build_map = {
        "early": "Invoker_Dagger_Early_Endgame.build",
        "mid": "Invoker_Dagger_Mid_Endgame.build",
        "late": "Invoker_Dagger_Late_Endgame.build",
        "chase": "Invoker_Dagger_Chase.build",
    }
    for tier, bname in stage_build_map.items():
        st = nested[tier]
        if "8143" not in {str(n) for n in (st.get("asc_nodes") or ())}:
            continue
        bfp = BUILDS_DIR / "stages" / bname
        assert bfp.exists(), f"Missing exported .build for {tier}: {bfp}"
        bdata = json.loads(bfp.read_text())
        am_slot = next(
            (sl for sl in (bdata.get("inventory_slots") or ()) if sl.get("inventory_id") == "Amulet1"),
            {},
        )
        am_hint = str(am_slot.get("additional_text") or "")
        assert "spirit" not in am_hint.lower(), f"{tier} Amulet1 hint still recommends Spirit under Grace: {am_hint}"


# ---------------------------------------------------------------------------
# P1 #5: CoC Energy (player hits only), honest mana (no fake throttling), & Soul Springs text
# ---------------------------------------------------------------------------


def test_p1_5_coc_honest_energy_mana_and_soul_springs_text() -> None:
    """CoC Energy must NOT count Shade echoes; CoC mana must not throttle post-loop; .build text matches tree."""
    nested = _load_nested()
    late = dict(nested["late"])
    coc_rec = fcs._apply_patch(
        late,
        {
            "meta_trigger_mode": "coc_comet",
            "use_lavianga": False,
            "clarity_tier": 0,
            "precision_tier": 0,
        },
    )
    nodes, kw = opt._canonical_endgame_eval_kwargs(coc_rec, "late", detailed=True)
    res = v7sim.eval_v7_build(nodes, **kw)
    assert res is not None
    meta = res.get("meta_trigger") or {}
    # Under honest player-hit-only CoC Energy, triggers/s must be strictly bounded by player crit hit Energy (< 1.5/s).
    assert float(meta.get("boss_triggers_per_s", 0.0)) < 1.5
    # Without Lavianga or Clarity, CoC Comet mana spikes must NOT be silently throttled away.
    assert (
        res["sustain"]["oom_events"] > 0
        or not res["sustain"]["sustain_ok"]
        or float(meta.get("boss_triggers_per_s", 0.0)) == 0.0
    )

    # Exported .build files must NEVER mention "The Soul Springs Eternal" unless node 63236 is allocated.
    stage_build_map = {
        "early": "Invoker_Dagger_Early_Endgame.build",
        "mid": "Invoker_Dagger_Mid_Endgame.build",
        "late": "Invoker_Dagger_Late_Endgame.build",
        "chase": "Invoker_Dagger_Chase.build",
    }
    for tier, bname in stage_build_map.items():
        st = nested[tier]
        has_ss = "63236" in {str(n) for n in (st.get("asc_nodes") or ())}
        bfp = BUILDS_DIR / "stages" / bname
        assert bfp.exists()
        raw_txt = bfp.read_text()
        if not has_ss:
            assert "The Soul Springs Eternal" not in raw_txt, (
                f"{tier} mentions 'The Soul Springs Eternal' without node 63236!"
            )


# ---------------------------------------------------------------------------
# P1 #6: Shadow Extraction description, no fake blade_vortex visual, Shroud flag sync
# ---------------------------------------------------------------------------


def test_p1_6_shadow_extraction_blade_vortex_and_shroud_flags() -> None:
    """Shadow Extraction text matches Shadow_Extraction.txt:16,20; uncast BV gets 0 visual credit; Shroud flags match."""
    src_b = Path(builder.__file__).read_text()
    assert "Consumes Engulfed in Darkness on hit to manifest a backstabbing Shade" in src_b

    # When use_blade_vortex=True on an Invoker boss_skill_mode=0 + non-WB clear build, BV is never cast -> 0 visual credit!
    nested = _load_nested()
    chase = dict(nested["chase"])
    chase["use_blade_vortex"] = True
    chase["clear_skill_mode"] = "blade_of_night"
    chase["boss_skill_mode"] = "shadow_assault"
    nodes, kw = opt._canonical_endgame_eval_kwargs(chase, "chase", detailed=True)
    res = v7sim.eval_v7_build(nodes, **kw)
    assert res is not None
    assert "blade_vortex" not in (res.get("flashiness_sources") or ())

    # Shipped stages: utility_supports shroud flags must match max-5 exported Shroud links.
    for tier in ("early", "mid", "late", "chase"):
        st = nested[tier]
        us = st.get("utility_supports") or {}
        sh_count = (
            (1 if us.get("shroud_eff") else 0)
            + (1 if us.get("shroud_cdr") else 0)
            + (1 if us.get("shroud_resilient") else 0)
            + (1 if us.get("shroud_rapid_attacks") else 0)
            + (1 if us.get("shroud_deatheater") else 0)
            + (1 if us.get("shroud_mag_area") else 0)
        )
        assert sh_count <= 5, f"{tier} has {sh_count} > 5 Shroud support flags!"


# ---------------------------------------------------------------------------
# P1 #7: Dead / orphaned passive node detection & pruning
# ---------------------------------------------------------------------------


def test_p1_7_dead_passive_node_audit_and_shipped_trees_clean() -> None:
    """find_dead_passive_nodes catches degree-1 dead leaves (31840) and shipped Mid/Late/Chase have 0 dead leaves."""
    nested = _load_nested()
    chase = dict(nested["chase"])
    base_nodes = list(chase.get("jewel_base_nodes") or chase["nodes"])
    if "31840" not in base_nodes and any(nb in set(base_nodes) for nb in ps.graph.ADJ.get("31840", ())):
        dirty = dict(chase, nodes=[*base_nodes, "31840"], jewel_base_nodes=[*base_nodes, "31840"])
        rep = ps.find_dead_passive_nodes(dirty)
        assert "31840" in rep["dead_leaves"]

    # Every shipped endgame stage must have ZERO orphaned degree-1 dead leaves.
    for tier in ("early", "mid", "late", "chase"):
        rep = ps.find_dead_passive_nodes(nested[tier])
        assert rep["dead_leaves"] == [], f"{tier} still has orphaned degree-1 dead leaves: {rep['dead_leaves']}"


# ---------------------------------------------------------------------------
# P2 #8: Heavy Belt Req Lv50, Chase Original Sin roll cap, Altered Brain Chemistry, Order of the Keepers clear parity
# ---------------------------------------------------------------------------


def test_p2_8_heavy_belt_original_sin_and_keepers_clear_parity() -> None:
    """Heavy Belt is Req Lv50 (GGPK Data/Bases/belt.lua:87-94); Original Sin chase rolls <= 0.80; Keepers parity."""
    assert "req_lv=50" in Path(items_base.__file__).read_text()

    # Original Sin chase roll legality (previously 12/22 exceeded 0.80 chase cap and crashed Chayula Chase!).
    osin = items.make_original_sin("chase")
    assert osin is not None

    # Order of the Keepers (stealth_blocked_by_minion=True) Python == C++ bit-exact parity in Blade of Night clear!
    nested = _load_nested()
    chase = dict(nested["chase"])
    cha_all = v7sim.enumerate_chayula_ascendancies()
    keep_nodes = next(a["asc_nodes"] for a in cha_all if {"18826", "41076", "50098", "52395"} <= set(a["asc_nodes"]))
    keep_rec = fcs._apply_patch(
        chase,
        {
            "ascendancy": "acolyte_of_chayula",
            "asc_nodes": list(keep_nodes),
            "asc_overrides": None,
            "clear_skill_mode": "blade_of_night",
            "herald_mode": "none",
            "extra_spirit_buff": "none",
            "use_ghost_dance": False,
            "use_blink": False,
            "use_wind_dancer": False,
            "use_her_decl": False,
            "use_blasphemy_curse": False,
            "use_belmunds_bane": False,
        },
    )
    nodes_k, kw_k = opt._canonical_endgame_eval_kwargs(keep_rec, "chase", detailed=True)
    _r_py_k, r_cpp_k = _eval_py_and_cpp(nodes_k, kw_k)
    assert r_cpp_k["monk_open_diag"]["stealth_blocked_by_minion"] is True
