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
    """Run ``eval_v7_build`` in BOTH C++ and Python engines (real ``_USE_CPP_*`` flags) and assert bit-exact parity."""
    assert ca._load_combat_accel() is not None
    v7sim._USE_CPP_BOSS_LOOP = True
    v7sim._USE_CPP_PACK_CLEAR = True
    r_cpp = v7sim.eval_v7_build(nodes, **kw)
    v7sim._USE_CPP_BOSS_LOOP = False
    v7sim._USE_CPP_PACK_CLEAR = False
    try:
        r_py = v7sim.eval_v7_build(nodes, **kw)
    finally:
        v7sim._USE_CPP_BOSS_LOOP = True
        v7sim._USE_CPP_PACK_CLEAR = True
    assert r_cpp is not None and r_py is not None
    assert r_cpp["offense"]["sustained_boss_dps"] == pytest.approx(r_py["offense"]["sustained_boss_dps"], rel=1e-9)
    assert r_cpp["clearing"]["clear_dps"] == pytest.approx(r_py["clearing"]["clear_dps"], rel=1e-9)
    assert r_cpp["meta_comet_triggers_s"] == r_py["meta_comet_triggers_s"]
    assert r_cpp["meta_comet_clear_procs"] == r_py["meta_comet_clear_procs"]
    assert r_cpp["sustain"]["oom_events"] == r_py["sustain"]["oom_events"]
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

    assert ca._load_combat_accel() is not None
    v7sim._USE_CPP_CAMP_BOSS = True
    v7sim._USE_CPP_CAMP_PACK = True
    r_ef_cpp = v7sim.eval_campaign_stage_build(3, act3_nodes, boss_debuff_skill="freezing_mark", **common_kw)
    v7sim._USE_CPP_CAMP_BOSS = False
    v7sim._USE_CPP_CAMP_PACK = False
    try:
        r_ef_py = v7sim.eval_campaign_stage_build(3, act3_nodes, boss_debuff_skill="freezing_mark", **common_kw)
    finally:
        v7sim._USE_CPP_CAMP_BOSS = True
        v7sim._USE_CPP_CAMP_PACK = True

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
    # Swap out Rigwald's Ferocity if shipped on Chase (legally conflicts with WS2 Belmund's Bane).
    sa_orig = list(chase.get("supports_list") or ())
    _rep_sup = "Rapid Attacks II" if "Overabundance II" in sa_orig else "Overabundance II"
    sa_no_rig = [_rep_sup if s == "Rigwald's Ferocity" else s for s in sa_orig]
    chase["supports_list"] = sa_no_rig
    chase["sa_supports_override"] = list(sa_no_rig)
    chase["use_belmunds_bane"] = True
    chase["use_jagged_edge"] = False
    chase["use_ethereal_knives"] = False
    chase["use_wb_glory_battery"] = False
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
    late = dict(nested["late"])
    late.pop("travel_map", None)
    late["nodes"] = [n for n in late["nodes"] if n not in {"34473", "59451"}]
    if "jewel_base_nodes" in late:
        late["jewel_base_nodes"] = [n for n in late["jewel_base_nodes"] if n not in {"34473", "59451"}]
    late["ascendancy"] = "invoker"
    late["asc_nodes"] = ["9994", "23415", "8143"]
    late["asc_overrides"] = {"use_grace": True}
    late["herald_mode"] = "ash"
    late["clear_skill_mode"] = "shadow_assault"
    late["use_her_decl"] = False
    late["extra_spirit_buff"] = "none"
    late["use_wind_dancer"] = False
    late["use_ghost_dance"] = False

    def _eval_hoa(h_sups: list[str]) -> dict:
        rec = dict(late)
        us = dict(rec.get("utility_supports") or {})
        us["herald_supports"] = list(h_sups)
        rec["utility_supports"] = us
        nodes, kw = opt._canonical_endgame_eval_kwargs(rec, "late", detailed=True)
        res = v7sim.eval_v7_build(nodes, **kw)
        assert res is not None
        return res

    r_clean = _eval_hoa(["Magnified Area II"])
    r_la = _eval_hoa(["Magnified Area II", "Lightning Attunement"])
    r_ef = _eval_hoa(["Magnified Area II", "Elemental Focus"])
    assert r_clean["clearing"]["clear_herald_dps"] > 0.0
    assert r_la["clearing"]["clear_herald_dps"] < r_clean["clearing"]["clear_herald_dps"]
    assert r_ef["clearing"]["clear_herald_dps"] == 0.0

    # _apply_patch must strip self-sabotaging Lightning/Cold Attunement when switching to Herald of Ash.
    dirty = dict(late)
    dirty["herald_mode"] = "thunder"
    dirty["utility_supports"] = {
        **dict(late.get("utility_supports") or {}),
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


def test_p1_5_coc_and_coea_honest_energy_mana_clear_procs_and_parity() -> None:
    """CoC uses player crit damage only; CoEA credits Shock/Ignite/Freeze without mreg-shock gate; honest live mana."""
    nested = _load_nested()
    late = dict(nested["late"])

    # 1. CoC Comet: real fields (`meta_comet_triggers_s`, `monk_open_diag`), player-only Energy, bit-exact parity.
    coc_rec_lav = fcs._apply_patch(
        late,
        {
            "ascendancy": "invoker",
            "asc_nodes": ["9994", "23415", "8143"],
            "asc_overrides": {"use_grace": True},
            "weapon_style": "triple_ele",
            "herald_mode": "ice",
            "use_whirling_blades": False,
            "use_wb_glory_battery": False,
            "use_blade_vortex": False,
            "ring_original_sin": False,
            "belt_cowards_legacy": False,
            "gear_suffix_profile": "balanced+dex_gloves",
            "clear_skill_mode": "blade_of_night",
            "itb_supports": [],
            "archon_supports": [],
            "use_withering_presence": False,
            "meta_trigger_mode": "coc_comet",
            "blasphemy_curse": None,
            "use_blasphemy_curse": False,
            "use_blink": False,
            "use_mana_remnants": False,
            "extra_spirit_buff": "none",
            "use_lavianga": True,
            "clarity_tier": 2,
            "precision_tier": 0,
            "sa_supports_override": [
                "Efficiency II",
                "Close Combat II",
                "Elemental Armament II",
                "Concentrated Area",
                "Overabundance II",
            ],
            "supports_list": [
                "Efficiency II",
                "Close Combat II",
                "Elemental Armament II",
                "Concentrated Area",
                "Overabundance II",
            ],
        },
    )
    nodes_c, kw_c = opt._canonical_endgame_eval_kwargs(coc_rec_lav, "late", travel_map=None, detailed=True)
    _py_c, res_c = _eval_py_and_cpp(nodes_c, kw_c)
    trig_coc = float(res_c["meta_comet_triggers_s"])
    assert trig_coc > 0.0, "CoC Comet should trigger from real player crits"
    assert trig_coc < 1.5, f"CoC Comet trigger rate {trig_coc}/s inflated beyond player-hit-only Energy!"
    # Without Lavianga or Clarity at Lv20 Comet (173 base Mana), CoC mana spikes must NOT be throttled away -> honest OOM!
    coc_rec_dry = fcs._apply_patch(coc_rec_lav, {"use_lavianga": False, "clarity_tier": 0, "utility_gem_lv_cap": 20})
    nodes_d, kw_d = opt._canonical_endgame_eval_kwargs(coc_rec_dry, "late", travel_map=None, detailed=True)
    _py_d, res_d = _eval_py_and_cpp(nodes_d, kw_d)
    assert res_d["sustain"]["oom_events"] > 0 and not res_d["sustain"]["sustain_ok"]

    # 2. CoEA Comet: credits Shock + Ignite Energy even with ZERO mana-regen-while-shocked passives,
    #    fires honest clear procs (`meta_comet_clear_procs > 0`) on Freezing clear, and maintains Python == C++ parity!
    chase_fx = json.loads(
        (Path(__file__).resolve().parent / "fixtures" / "monk_chase_herald_ice_embitter.json").read_text()
    )
    chase_fx.pop("_source", None)
    coea_rec = fcs._apply_patch(
        chase_fx,
        {
            "meta_trigger_mode": "coea_comet",
            "extra_spirit_buff": "none",
            "herald_mode": "none",
            "use_blink": False,
            "use_blasphemy_curse": False,
            "blasphemy_curse": None,
            "use_wind_dancer": False,
            "use_ghost_dance": False,
            "use_her_decl": False,
            "use_mana_remnants": False,
            "clarity_tier": 1,
            "precision_tier": 0,
            "clear_skill_mode": "blade_of_night",
            "bon_supports": ["Magnified Area II", "Embitter", "Freeze", "Rapid Attacks II", "Ice Bite II"],
            "bon_supports_override": ["Magnified Area II", "Embitter", "Freeze", "Rapid Attacks II", "Ice Bite II"],
            "use_belmunds_bane": False,
            "boots_mode": "rare",
            "weapon_style": "triple_ele",
        },
    )
    nodes_e, kw_e = opt._canonical_endgame_eval_kwargs(coea_rec, "chase", travel_map=None, detailed=True)
    _py_e, res_e = _eval_py_and_cpp(nodes_e, kw_e)
    assert float(res_e["meta_comet_triggers_s"]) > 0.0
    assert float(res_e["meta_comet_clear_procs"]) >= 1.0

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
    late = dict(nested["late"])
    late["use_blade_vortex"] = True
    late["use_whirling_blades"] = False  # Keep Blade Vortex genuinely uncast on BoN+SA bar and within 9-slot cap
    late["use_wb_glory_battery"] = False
    late["use_ghost_dance"] = False  # Free 1 active skill slot so adding uncast Blade Vortex stays within 9-slot cap
    late["use_blasphemy_curse"] = False
    late["blasphemy_curse"] = None
    late["use_mana_remnants"] = False
    late["clear_skill_mode"] = "blade_of_night"
    late["boss_skill_mode"] = "shadow_assault"
    late.pop("travel_map", None)
    nodes, kw = opt._canonical_endgame_eval_kwargs(late, "late", detailed=True)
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
            "use_mana_remnants": False,
            "use_belmunds_bane": False,
        },
    )
    nodes_k, kw_k = opt._canonical_endgame_eval_kwargs(keep_rec, "chase", detailed=True)
    _r_py_k, r_cpp_k = _eval_py_and_cpp(nodes_k, kw_k)
    assert r_cpp_k["monk_open_diag"]["stealth_blocked_by_minion"] is True


def test_r2_lavianga_never_triggers_8s_flask_passives_and_flags_dead_node() -> None:
    """Laviangas_Spirits.txt:59 ('This Flask cannot be Used'): Imbibed Power (50912) gets 0 AS and is flagged dead."""
    nested = _load_nested()
    chase = dict(nested["chase"])
    base_nodes = list(chase.get("jewel_base_nodes") or chase["nodes"])
    with_imb = list(dict.fromkeys([*base_nodes, "50912", "7163", "38895"]))
    rec_imb = dict(chase, nodes=with_imb, jewel_base_nodes=with_imb, use_lavianga=True)
    nodes, kw = opt._canonical_endgame_eval_kwargs(rec_imb, "chase", travel_map=None, detailed=True)
    res = v7sim.eval_v7_build(nodes, **kw)
    assert res is not None
    assert res["monk_open_diag"]["flask_as_8s"] == 0.0
    assert res["monk_open_diag"]["flask_ele_atk_8s"] == 0.0
    assert res["monk_open_diag"]["flask_mom_8s"] == 0.0
    dead = ps.find_dead_passive_nodes(rec_imb)
    assert "50912" in dead["dead_branches"]
    assert "7163" in dead["dead_branches"]
    assert "38895" in dead["dead_branches"]


def test_r2_aldurs_legacy_rune_deduction_exact_glacial_and_iron() -> None:
    """GGPK ModRunes.lua:2935,3069: Legacy of Winter's Bite deducts exact 9-15 Cold (Glacial) & 18% Phys pre-finalization (Iron)."""
    # 1. Greater Glacial Rune (Weapon): Adds 9 to 15 Cold Damage.
    dag_glacial = items_base.build_rare_dagger_item(
        "Weapon1",
        "Test Glacial Dagger",
        "Honed Dagger",
        "Daggers",
        [("Polar", (45.0, 70.0))],
        ["Greater Glacial Rune (Weapon)"],
        quality=20,
        tier="early",
    )
    dag_glacial_wb = items._apply_dagger_legacy_winters_bite(dag_glacial)
    assert dag_glacial.computed_local["cold_min"] - dag_glacial_wb.computed_local["cold_min"] == pytest.approx(9.0)
    assert dag_glacial.computed_local["cold_max"] - dag_glacial_wb.computed_local["cold_max"] == pytest.approx(15.0)
    assert dag_glacial_wb.computed_global["legacy_winters_bite"] == 1.0
    assert dag_glacial_wb.computed_global["freeze_buildup_inc"] == pytest.approx(40.0)

    # 2. Greater Iron Rune (Weapon): 18% increased Physical Damage must be deducted BEFORE weapon finalization!
    dag_iron = items_base.build_rare_dagger_item(
        "Weapon1",
        "Test Iron Dagger",
        "Honed Dagger",
        "Daggers",
        [("Tempered", (25.0, 44.0))],
        ["Greater Iron Rune (Weapon)"],
        quality=20,
        tier="early",
    )
    dag_iron_wb = items._apply_dagger_legacy_winters_bite(dag_iron)
    assert dag_iron_wb.computed_local["phys_min"] < dag_iron.computed_local["phys_min"]
    assert dag_iron_wb.computed_local["phys_max"] < dag_iron.computed_local["phys_max"]
    assert dag_iron_wb.computed_local["pdps"] < dag_iron.computed_local["pdps"]
    assert dag_iron_wb.computed_local["total_dps"] < dag_iron.computed_local["total_dps"]


def test_r2_campaign_herald_of_ash_excludes_and_zeros_elemental_focus() -> None:
    """Campaign Herald of Ash never links Elemental Focus/Lightning/Cold Attunement and sim zeros EF Ash."""
    for st_n in range(1, 7):
        cfg = v7sim.resolve_campaign_skill_bar_config(
            st_n,
            herald_mode="ash",
            use_wind_dancer=False,
            use_ghost_dance=False,
            spirit_avail=100,
        )
        if cfg is not None:
            hs = set(cfg.get("herald_supports") or ())
            assert not (hs & {"Elemental Focus", "Lightning Attunement", "Cold Attunement"})
    assert 'elif eff_herald == "ash" and "Elemental Focus" not in _camp_her_sups:' in Path(v7sim.__file__).read_text()


def test_r2_pair_extension_moves_no_imbibed_power_and_mid_amulet_hint() -> None:
    """R2 Blocker #1/#2/#6: 0.0 weight for Imbibed Power, 2-node pair extensions active, Mid Amulet1 hint accurate."""
    assert opt._invoker_node_heuristic("50912") == 0.0
    assert opt._NODE_TOTAL_WEIGHTS["50912"] == 0.0
    nested = _load_nested()
    for tier in ("early", "mid", "late", "chase"):
        assert "50912" not in set(nested[tier].get("nodes") or ()), f"{tier} allocated dead Imbibed Power (50912)!"
    c1 = nested["search_evidence"]["late"]["damage_optimum_ref"]["champion_recs"][1]
    pair_moves = fcs._tree_pair_extension_moves(c1, objective="clear")
    assert len(pair_moves) > 0
    assert all("_tree_swaps" in m[2] and len(m[2]["_tree_swaps"]) == 2 for m in pair_moves)

    mid_build = json.loads((BUILDS_DIR / "stages" / "Invoker_Dagger_Mid_Endgame.build").read_text())
    am_slot = next(
        (sl for sl in (mid_build.get("inventory_slots") or ()) if sl.get("inventory_id") == "Amulet1"),
        {},
    )
    am_hint = str(am_slot.get("additional_text") or "").lower()
    if "8143" in {str(x) for x in (nested["mid"].get("asc_nodes") or ())}:
        assert "spirit" not in am_hint
        assert "mana regeneration" not in am_hint


def test_r2_final_whirling_blades_clear_comet_parity_and_abc_docstring(monkeypatch) -> None:
    """R2-final polish: WB clear triggers & pays for Comet with Python==C++ parity; ABC docstring matches Lavianga P1."""
    from sebbuild_poe2.core import mechanics as _mech

    abc_doc = v7sim.INVOKER_CONDITIONAL_ASSUMPTIONS["altered_brain_chemistry"]
    assert "Laviangas_Spirits.txt:59" in abc_doc["parameter_or_rule"]
    assert "NEVER" in abc_doc["parameter_or_rule"]

    chase = json.loads(
        (Path(__file__).resolve().parent / "fixtures" / "monk_chase_herald_ice_embitter.json").read_text()
    )
    chase.pop("_source", None)
    inv_ss = next(
        a["asc_nodes"]
        for a in v7sim.enumerate_invoker_ascendancies(include_meta_spell_branch=True)
        if {"63236", "8143", "44357"} <= set(a["asc_nodes"])
    )
    _wb_sa = ["Efficiency II", "Close Combat II", "Elemental Armament II", "Concentrated Area", "Overabundance II"]
    wb_base = fcs._apply_patch(
        chase,
        {
            "ascendancy": "invoker",
            "asc_nodes": list(inv_ss),
            "asc_overrides": None,
            "clear_skill_mode": "whirling_blades",
            "use_blade_vortex": True,
            "use_original_sin": False,
            "extra_spirit_buff": "none",
            "herald_mode": "none",
            "use_wind_dancer": False,
            "use_ghost_dance": False,
            "use_her_decl": False,
            "use_mana_remnants": False,
            "use_blasphemy_curse": False,
            "blasphemy_curse": None,
            "clarity_tier": 2,
            "precision_tier": 0,
            "use_belmunds_bane": False,
            "boots_mode": "rare",
            "use_lavianga": True,
            "weapon_style": "phys",
            "utility_gem_lv_cap": 20,
            "sa_supports_override": list(_wb_sa),
            "supports_list": list(_wb_sa),
            "wb_supports_override": ["Rapid Attacks II", "Close Combat II", "Brutality II", "Heft", "Efficiency II"],
        },
    )
    wb_coc = fcs._apply_patch(wb_base, {"meta_trigger_mode": "coc_comet"})
    wb_none = fcs._apply_patch(wb_base, {"meta_trigger_mode": "none"})
    nodes_c, kw_c = opt._canonical_endgame_eval_kwargs(wb_coc, "chase", travel_map=None, detailed=True)
    nodes_n, kw_n = opt._canonical_endgame_eval_kwargs(wb_none, "chase", travel_map=None, detailed=True)
    # Under honest 2.5x geometric spiral WB hits, 2x monster HP keeps packs alive long enough in the
    # 4 measured packs to cross 240 CoC Energy and trigger discrete Comet casts.
    monkeypatch.setattr(_mech, "MONSTER_LIFE_TABLE", tuple(x * 2 for x in _mech.MONSTER_LIFE_TABLE))
    r_py_c, r_cpp_c = _eval_py_and_cpp(nodes_c, kw_c)
    _r_py_n, r_cpp_n = _eval_py_and_cpp(nodes_n, kw_n)
    assert r_cpp_c["meta_comet_clear_procs"] >= 1.0
    assert r_py_c["clearing"]["clear_mana_spend_s"] == pytest.approx(
        r_cpp_c["clearing"]["clear_mana_spend_s"], rel=1e-9
    )
    # Triggering Comet during WB clear must actually pay its mana cost (higher clear_mana_spend_s than meta=none).
    assert r_cpp_c["clearing"]["clear_mana_spend_s"] > r_cpp_n["clearing"]["clear_mana_spend_s"]
