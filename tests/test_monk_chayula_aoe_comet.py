"""Focused regression tests for PR #72: Shadow Assault Shade Dash lock + wide-scattered pack geometry,
CoC/CoEA Comet real DPS/clear share gate, and Priority-1 Acolyte of Chayula Remnant/Wither/Archon mechanics.
"""

from __future__ import annotations

import copy
import json
import struct
from typing import Any

import pytest

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.invoker import _combat_accel as ca
from sebbuild_poe2.invoker import budget, builder, sim
from sebbuild_poe2.invoker import fun_comfort_select as fcs
from sebbuild_poe2.invoker import optimizer as opt

RESULTS_PATH = P.INVOKER_RESULTS_JSON


def _load_tier(tier: str) -> dict[str, Any]:
    doc = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    return copy.deepcopy(doc["v8_2_nested"][tier])


def _assert_bit_exact(a: Any, b: Any, path: str = "") -> None:
    if isinstance(a, float) and isinstance(b, float):
        assert struct.pack("!d", a) == struct.pack("!d", b), f"{path}: py={a!r} vs cpp={b!r}"
    elif isinstance(a, dict) and isinstance(b, dict):
        assert set(a.keys()) == set(b.keys()), f"{path}: key diff {set(a.keys()) ^ set(b.keys())}"
        for k in a:
            _assert_bit_exact(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        assert len(a) == len(b), f"{path}: len {len(a)} vs {len(b)}"
        for i, (xa, xb) in enumerate(zip(a, b, strict=True)):
            _assert_bit_exact(xa, xb, f"{path}[{i}]")
    else:
        assert a == b, f"{path}: {a!r} vs {b!r}"


def test_ggpk_supplemental_chayula_remnant_wither_volatility_metadata() -> None:
    """Priority-1 GGPK supplemental entries exist, enforce family exclusivity, and validate legally."""
    meta = gm.load_all_gem_meta()
    expected = {
        "Abundant Remnants I": (True, 2, 0, 0, 5),
        "Abundant Remnants II": (True, 4, 0, 0, 5),
        "Harmonic Remnants I": (True, 2, 0, 0, 5),
        "Harmonic Remnants II": (True, 3, 0, 0, 5),
        "Remnant Potency": (True, 3, 5, 0, 0),
        "Remnant Resonance": (True, 5, 5, 0, 0),
        "Withering Presence": (False, 4, 0, 0, 0),
        "Withering Touch": (True, 1, 0, 0, 5),
        "Volatility": (True, None, 0, 0, 5),
    }
    for name, (is_sup, tier, rs, rd, ri) in expected.items():
        g = meta[name]
        assert g.is_support is is_sup
        assert g.tier == tier
        assert (g.support_req_str, g.support_req_dex, g.support_req_int) == (rs, rd, ri)

    wp = meta["Withering Presence"]
    assert wp.reservation_spirit == 30
    assert wp.min_level == 4
    assert wp.req_at_level(20).req_int == gm.GEM_SINGLE_ATTR[20]

    # Mutual exclusion enforced on Remnant support families
    with pytest.raises(ValueError, match="Mutually exclusive"):
        sim.resolve_endgame_skill_bar_config(
            "late",
            sa_supports=["Efficiency II", "Close Combat II", "Concentrated Area"],
            use_unbound=False,
            use_ee=False,
            ee_supports=(),
            chayula_skills=["Into the Breach"],
            itb_supports=["Remnant Potency", "Remnant Resonance"],
        )
    with pytest.raises(ValueError, match="Mutually exclusive"):
        sim.resolve_endgame_skill_bar_config(
            "late",
            sa_supports=["Efficiency II", "Close Combat II", "Concentrated Area"],
            use_unbound=False,
            use_ee=False,
            ee_supports=(),
            chayula_skills=["Into the Breach"],
            itb_supports=["Abundant Remnants I", "Abundant Remnants II"],
        )

    # Legal skill bar with supported Into the Breach, supported Archon of Chayula, and Withering Presence
    errs = gm.validate_skill_bar_legality(
        [
            gm.SkillBarEntry(
                "Into the Breach",
                ("Abundant Remnants II", "Harmonic Remnants II", "Remnant Resonance"),
                level=20,
                quality=0,
                is_ascendancy_granted=True,
            ),
            gm.SkillBarEntry(
                "Archon of Chayula",
                (
                    "Prolonged Duration II",
                    "Concentrated Area",
                    "Chaos Attunement",
                    "Close Combat II",
                    "Withering Touch",
                ),
                level=20,
                quality=0,
                is_ascendancy_granted=True,
            ),
            gm.SkillBarEntry("Withering Presence", ("Prolonged Duration II",), level=20, quality=20),
        ],
        char_lv=95,
        attrs=(120, 150, 220),
        total_spirit=100,
    )
    assert errs == []


def test_fix1_shadow_assault_locked_shade_dash_and_wide_scattered_honest_penalty() -> None:
    """Fix 1: Shadow Assault Shades lock to the Final Strike dash line (no heat-seeking stragglers),
    Concentrated Area pays honest narrow-line penalty vs Blade of Night wide AoE on wide-scattered packs,
    and Python/C++ match bit-for-bit.
    """
    from pathlib import Path

    _fx = json.loads((Path(__file__).resolve().parent / "fixtures" / "monk_chase_herald_ice_embitter.json").read_text())
    _fx.pop("_source", None)
    # Disable Trampletoe overkill explosions & Elemental Expression so we isolate pure narrow-line SA vs wide BoN!
    _base_no_splash = fcs._apply_patch(
        _fx,
        {
            "boots_mode": "rare",
            "herald_mode": "none",
            "use_whirling_blades": False,
            "use_wb_glory_battery": False,
            "use_blade_vortex": False,
            "use_withering_presence": False,
            "ring_original_sin": False,
            "belt_cowards_legacy": False,
        },
    )
    bon_rec = fcs._apply_patch(
        _base_no_splash,
        {
            "clear_skill_mode": "blade_of_night",
            "bon_supports_override": [
                "Magnified Area II",
                "Efficiency II",
                "Close Combat II",
                "Execute II",
                "Momentum",
            ],
            "bon_supports": [
                "Magnified Area II",
                "Efficiency II",
                "Close Combat II",
                "Execute II",
                "Momentum",
            ],
        },
    )
    sa_conc_rec = fcs._apply_patch(
        _base_no_splash,
        {
            "clear_skill_mode": "shadow_assault",
            "sa_supports_override": [
                "Efficiency II",
                "Concentrated Area",
                "Close Combat II",
                "Overabundance II",
                "Execute II",
            ],
            "supports_list": [
                "Efficiency II",
                "Concentrated Area",
                "Close Combat II",
                "Overabundance II",
                "Execute II",
            ],
        },
    )

    r_bon = opt._eval_endgame_record_on_tmap(bon_rec, "chase", detailed=True, skip_diagnostics=False)
    r_sa = opt._eval_endgame_record_on_tmap(sa_conc_rec, "chase", detailed=True, skip_diagnostics=False)
    assert r_bon is not None and r_sa is not None

    cl_bon = r_bon["clearing"]
    cl_sa = r_sa["clearing"]
    assert "wide_scattered" in cl_bon["pack_geometry_sensitivity"]
    assert "wide_scattered" in cl_sa["pack_geometry_sensitivity"]
    # Narrow-line SA with Concentrated Area MUST take far more swings & clear much slower than wide BoN!
    assert cl_sa["clear_swings_per_pack"] >= 7.0
    assert cl_bon["clear_dps"] > cl_sa["clear_dps"] * 2.0
    assert cl_bon["clear_scattered_dps"] > cl_sa["clear_scattered_dps"] * 1.15
    assert r_bon["clear_effective_radius_m"] > r_sa["clear_effective_radius_m"]

    # Bit-exact Python vs C++ parity on locked Shade Dash SA & wide-scattered BoN
    if ca._load_combat_accel() is not None:
        for lbl, rec_p in (("sa_conc", sa_conc_rec), ("bon_wide", bon_rec)):
            nodes_p, kw_p = opt._canonical_endgame_eval_kwargs(rec_p, "chase", detailed=True, skip_diagnostics=False)
            sim._USE_CPP_PACK_CLEAR = False
            sim._USE_CPP_BOSS_LOOP = False
            try:
                r_py = sim.eval_v7_build(nodes_p, **kw_p)
            finally:
                sim._USE_CPP_PACK_CLEAR = True
                sim._USE_CPP_BOSS_LOOP = True
            r_cpp = sim.eval_v7_build(nodes_p, **kw_p)
            assert r_py is not None and r_cpp is not None
            _assert_bit_exact(r_py, r_cpp, f"fix1_{lbl}")


def test_fix2_coc_coea_comet_real_contribution_gate() -> None:
    """Fix 2: Unscaled 0.004%-DPS CoC/CoEA Comet gets ZERO visual/auto/other-fun/chain credit;
    boss-scaled Comet (>=5% boss share, 0 clear procs) gets B/C/E credit ONLY (no screen-clear chain);
    clear-verified Comet (>=4 clear procs and >=5% clear share) gets full credit + screen-clear chain.
    """
    base = {
        "tier": "late",
        "herald_mode": "none",
        "clear_skill_mode": "shadow_assault",
        "clear_avg_swings_per_pack": 9.0,
        "clear_active_buttons": 2,
        "boss_active_buttons": 4,
        "offense": {"sustained_boss_dps": 3_600_000, "move_speed_pct": 30.0, "shades_total": 5},
        "clearing": {"clear_dps": 500_000, "clear_earned_grasp_explosions_per_pack": 0.0},
        "defenses": {"pool": 6900, "phys_mh_static": 7200, "pob_default_total_ehp_est": 20000.0},
        "sustain": {"rec_ecl": 220.0, "mana_cost_ecl": 200.0, "rec_norm": 220.0, "mana_cost_norm": 190.0},
    }

    # Case 1: Gimmick CoC Comet Lv11 (135.7 DPS = 0.0038%, 0 clear procs) -> ZERO credit everywhere!
    gimmick = {
        **base,
        "flashiness_sources": ["coc_comet"],
        "monk_open_diag": {
            "meta_trigger_mode": "coc_comet",
            "meta_comet_triggers_s": 0.464,
            "meta_comet_boss_dps": 135.7,
            "meta_comet_boss_share_pct": 0.004,
            "meta_comet_clear_procs": 0.0,
            "meta_comet_clear_share_pct": 0.0,
        },
    }
    m_gim = fcs.extract_fun_comfort_metrics(gimmick, "late")
    assert "coc_comet" not in m_gim.verified_flashy_visual_sources
    assert "coc_comet" not in m_gim.verified_auto_trigger_sources
    assert "coc_comet" not in m_gim.verified_other_fun_sources
    assert m_gim.has_screen_clear_chain is False

    # Case 2: Genuine Boss-scaled CoC Comet (>=5% boss share, 0 clear procs) -> B/C/E credit, NO screen-clear chain!
    boss_scaled = {
        **base,
        "monk_open_diag": {
            "meta_trigger_mode": "coc_comet",
            "meta_comet_triggers_s": 0.8,
            "meta_comet_boss_dps": 250_000.0,
            "meta_comet_boss_share_pct": 6.94,
            "meta_comet_clear_procs": 0.0,
            "meta_comet_clear_share_pct": 0.0,
        },
    }
    m_boss = fcs.extract_fun_comfort_metrics(boss_scaled, "late")
    assert "coc_comet" in m_boss.verified_flashy_visual_sources
    assert "coc_comet" in m_boss.verified_auto_trigger_sources
    assert "coc_comet" in m_boss.verified_other_fun_sources
    assert m_boss.has_screen_clear_chain is False

    # Case 3: Genuine Clear-verified CoEA Comet (>=4 clear procs AND >=5% clear share) -> full credit + chain!
    clear_scaled = {
        **base,
        "monk_open_diag": {
            "meta_trigger_mode": "coea_comet",
            "meta_comet_triggers_s": 0.6,
            "meta_comet_boss_dps": 10_000.0,
            "meta_comet_boss_share_pct": 0.28,
            "meta_comet_clear_procs": 5.0,
            "meta_comet_clear_share_pct": 12.5,
        },
    }
    m_clr = fcs.extract_fun_comfort_metrics(clear_scaled, "late")
    assert "coea_comet" in m_clr.verified_flashy_visual_sources
    assert "coea_comet" in m_clr.verified_auto_trigger_sources
    assert "coea_comet" in m_clr.verified_other_fun_sources
    assert m_clr.has_screen_clear_chain is True


def test_fix3_chayula_itb_remnants_wither_archon_osin_parity_and_export() -> None:
    """Fix 3: Into the Breach Remnant supports, Withering Presence + Withering Touch + Withering Disintegration (59451)
    including DoT zeroing, Original Sin never paired with Despair, supported Archon of Chayula, XML export, and Py/C++ parity.
    """
    late = _load_tier("late")
    all_ascs = opt.get_monk_ascendancies(include_all_monk=True)
    cha_asc = next(
        a
        for a in all_ascs
        if a.get("ascendancy") == "acolyte_of_chayula" and {"34817", "50098", "52395", "34567"} <= set(a["asc_nodes"])
    )
    chaos_tree = fcs._build_chayula_chaos_tree(late, hybrid_ele=False)
    assert chaos_tree is not None and "59451" in chaos_tree

    # 1. Original Sin + Despair anti-synergy prevented in _apply_patch
    patched_osin = fcs._apply_patch(
        late,
        {
            "ring_original_sin": True,
            "use_despair": True,
            "use_blasphemy_curse": True,
            "blasphemy_curse": "despair",
        },
    )
    assert patched_osin["ring_original_sin"] is True
    assert patched_osin["use_despair"] is False
    assert patched_osin["use_blasphemy_curse"] is False

    chaos_tree = [n for n in chaos_tree if str(n) != "20677"]
    base_cha = fcs._apply_patch(
        late,
        {
            "nodes": chaos_tree,
            "jewel_base_nodes": chaos_tree,
            "ascendancy": "acolyte_of_chayula",
            "ascendancy_key": cha_asc["key"],
            "asc_nodes": list(cha_asc["asc_nodes"]),
            "asc_overrides": dict(cha_asc["asc_overrides"]),
            "amulet_mode": "solar",
            # Compensate for Spaghettification (34473) -7% Chaos Res now properly enforced
            "amulet_anoint": "Spiral into Mania",
            "weapon_set_1_nodes": [],
            "weapon_set_2_nodes": [],
            "ring_original_sin": True,
            "ring_polcirkeln": False,
            "use_despair": False,
            "herald_mode": "none",
            "extra_spirit_buff": "none",
            "use_wind_dancer": False,
            "use_ghost_dance": False,
            "use_her_decl": False,
            "use_blink": False,
            "use_blasphemy_curse": False,
            "meta_trigger_mode": "none",
            "use_whirling_blades": False,
            "use_wb_glory_battery": False,
            "use_blade_vortex": False,
            "use_mana_remnants": False,
            "belt_cowards_legacy": False,
            "clarity_tier": 2,
            "precision_tier": 0,
            "use_lavianga": True,
            "itb_supports": [],
            "archon_supports": [],
            "use_withering_presence": False,
            "withering_presence_prolonged": False,
            "clear_skill_mode": "blade_of_night",
            "sa_supports_override": [
                "Efficiency II",
                "Close Combat II",
                "Concentrated Area",
                "Overabundance II",
                "Chaos Attunement",
            ],
            "supports_list": [
                "Efficiency II",
                "Close Combat II",
                "Concentrated Area",
                "Overabundance II",
                "Chaos Attunement",
            ],
            "bon_supports_override": [
                "Magnified Area II",
                "Efficiency II",
                "Close Combat II",
                "Rapid Attacks II",
                "Chaos Attunement",
            ],
            "bon_supports": [
                "Magnified Area II",
                "Efficiency II",
                "Close Combat II",
                "Rapid Attacks II",
                "Chaos Attunement",
            ],
        },
    )

    # 2. Unsupported ITB/Archon baseline vs fully supported ITB + Archon + Withering Presence
    r_bare = opt._eval_endgame_record_on_tmap(base_cha, "late", detailed=True, skip_diagnostics=True)
    assert r_bare is not None
    d_bare = r_bare["monk_open_diag"]
    assert d_bare["itb_supports"] == []
    assert d_bare["archon_supports"] == []
    # Lucid Dreaming (52395) gives +50% Remnant pickup range (+0.05 -> 0.60..0.75 conservative melee pickup).
    assert 0.55 <= d_bare["pickup_frac"] <= 0.75
    assert d_bare["withering_disintegration"] is True
    assert d_bare["dot_dps"] == 0.0

    itb_sups = ["Abundant Remnants II", "Harmonic Remnants II", "Remnant Potency"]
    arch_sups = ["Prolonged Duration II", "Concentrated Area", "Chaos Attunement", "Close Combat II", "Withering Touch"]
    full_cha = fcs._apply_patch(
        base_cha,
        {
            "itb_supports": itb_sups,
            "archon_supports": arch_sups,
            "use_withering_presence": True,
            "withering_presence_prolonged": True,
        },
    )
    r_full = opt._eval_endgame_record_on_tmap(full_cha, "late", detailed=True, skip_diagnostics=True)
    assert r_full is not None
    d_full = r_full["monk_open_diag"]
    assert d_full["itb_supports"] == itb_sups
    assert d_full["archon_supports"] == arch_sups
    # Harmonic Remnants II (0.68) + Lucid Dreaming 50% pickup range (+0.05 -> 0.73, capped at 0.75 with extra tree range).
    assert 0.73 - 1e-6 <= d_full["pickup_frac"] <= 0.75 + 1e-6
    assert d_full["pickup_frac"] > d_bare["pickup_frac"]
    assert d_bare["purple_flame_stacks"] < d_full["purple_flame_stacks"] <= 10.0
    assert d_full["purple_extra_chaos_pct"] > d_bare["purple_extra_chaos_pct"] + 40.0
    assert d_full["use_withering_presence"] is True
    assert d_full["wp_wither_stacks"] > 5.0
    assert d_full["wither_stacks"] == pytest.approx(10.0)
    assert d_full["wither_chaos_taken_mult"] == pytest.approx(1.50)
    assert d_full["chayula_tornado_dps"] > d_bare["chayula_tornado_dps"] * 2.0
    assert r_full["offense"]["sustained_boss_dps"] > r_bare["offense"]["sustained_boss_dps"] * 1.25
    # Withering Presence reserves 30 Spirit (scaled by global reservation efficiency)
    assert r_full["spirit"]["used"] > r_bare["spirit"]["used"]

    # 3. Export legality: stage_skill_bar + assert_stage_legal + budget audit
    sbar = builder.stage_skill_bar(9, r_full)
    bar_map = {sk: sups for sk, sups, _ in sbar}
    assert bar_map["Into the Breach"] == itb_sups
    assert bar_map["Archon of Chayula"] == arch_sups
    assert bar_map["Withering Presence"] == ["Prolonged Duration II"]
    row9 = list(builder.STAGE_META[9])
    row9[5] = int(r_full["spirit"]["avail"])
    st_meta = {**builder.STAGE_META, 9: tuple(row9)}
    builder.assert_stage_legal(
        9,
        sbar,
        int(r_full["attrs"]["str"]),
        int(r_full["attrs"]["dex"]),
        int(r_full["attrs"]["int"]),
        stage_meta=st_meta,
        global_inc_res_eff_pct=float(r_full["spirit"].get("global_inc_res_eff_pct", 0.0)),
    )
    aud = builder.audit_stage_budget_from_record("late", full_cha, res_stage=r_full)
    assert any("Withering Presence" in x["name"] for x in aud["verified_items"])
    assert "Withering Presence" in budget._SPIRIT_RESERVATION_SKILLS

    # 4. Withering Disintegration (59451) zeroes Herald of Blood DoT/Blood Loss in BOTH Python & C++!
    blood_cha = fcs._apply_patch(full_cha, {"herald_mode": "blood", "use_withering_presence": False})
    if ca._load_combat_accel() is not None:
        for lbl, rec_p in (("full_chayula", full_cha), ("blood_wither_zero", blood_cha)):
            nodes_p, kw_p = opt._canonical_endgame_eval_kwargs(rec_p, "late", detailed=True, skip_diagnostics=True)
            sim._USE_CPP_PACK_CLEAR = False
            sim._USE_CPP_BOSS_LOOP = False
            try:
                r_py = sim.eval_v7_build(nodes_p, **kw_p)
            finally:
                sim._USE_CPP_PACK_CLEAR = True
                sim._USE_CPP_BOSS_LOOP = True
            r_cpp = sim.eval_v7_build(nodes_p, **kw_p)
            assert r_py is not None and r_cpp is not None
            _assert_bit_exact(r_py, r_cpp, f"fix3_{lbl}")
            if lbl == "blood_wither_zero":
                assert r_py["clear_blood_explosions"] == 0
                assert r_cpp["clear_blood_explosions"] == 0


def test_blink_not_double_counted_in_fast_travel_skill() -> None:
    """Blink MUST be scored cleanly once via `has_blink`/`blink_cd_s`, never double-counted as `has_fast_travel_skill`."""
    fake_blink_only = {
        "offense": {"sustained_boss_dps": 5_000_000, "move_speed_pct": 30.0},
        "clearing": {"clear_dps": 500_000, "clear_swings_per_pack": 2.0, "move_speed_pct": 30.0},
        "defenses": {"pool": 7000, "phys_mh_static": 7000, "pob_default_total_ehp_est": 22000.0},
        "sustain": {"min_mana_pct": 60.0},
        "use_blink": True,
        "blink_cd_s": 3.5,
        "blink_distance_m": 8.0,
        "clear_active_buttons": 2,
        "boss_active_buttons": 4,
        "clear_effective_radius_m": 5.0,
        "flashiness_sources": ["grasp_of_darkness"],
    }
    m = fcs.extract_fun_comfort_metrics(fake_blink_only, "late")
    assert m.has_blink is True
    assert m.blink_cd_s == pytest.approx(3.5)
    assert m.has_fast_travel_skill is False
    assert m.travel_skill_cd_s == pytest.approx(99.0)
    assert m.travel_skill_distance_m == pytest.approx(0.0)


def test_r1_blade_vortex_honest_paid_channeling_and_impale_extraction_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    """R1 Blocker #1: Blade Vortex requires paid channeling & real Impale extraction in BOTH endgame clear and
    campaign bosses, with bit-exact Python==C++ parity and zero phantom flashiness when inactive.
    """
    from sebbuild_poe2.core import mechanics as _mech

    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    late = dict(pack["late"])

    # 1. Endgame WB+BV clear with real Physical Impales: creates paid blades, deals honest share, Py==C++ bit-exact!
    # Scale pack HP 2x so the stronger Late clear still takes multi-swing combat and re-channels BV during measured packs.
    wb_bv_rec = fcs._apply_patch(
        late,
        {
            "clear_skill_mode": "whirling_blades",
            "use_blade_vortex": True,
            "weapon_style": "phys",
            "use_wind_dancer": False,
            "wb_supports_override": ["Rapid Attacks II", "Efficiency II"],
            "wb_supports": ["Rapid Attacks II", "Efficiency II"],
        },
    )
    nodes_w, kw_w = opt._canonical_endgame_eval_kwargs(wb_bv_rec, "late", detailed=True, skip_diagnostics=True)
    assert ca._load_combat_accel() is not None
    with monkeypatch.context() as mp_bv:
        mp_bv.setattr(_mech, "MONSTER_LIFE_TABLE", tuple(x * 2 for x in _mech.MONSTER_LIFE_TABLE))
        sim._USE_CPP_PACK_CLEAR = False
        sim._USE_CPP_BOSS_LOOP = False
        try:
            r_py = sim.eval_v7_build(nodes_w, **kw_w)
        finally:
            sim._USE_CPP_PACK_CLEAR = True
            sim._USE_CPP_BOSS_LOOP = True
        r_cpp = sim.eval_v7_build(nodes_w, **kw_w)
    assert r_py is not None and r_cpp is not None
    _assert_bit_exact(r_py, r_cpp, "r1_wb_bv_clear")
    assert r_cpp["monk_open_diag"]["bv_clear_blades_created"] == r_py["monk_open_diag"]["bv_clear_blades_created"]
    assert r_cpp["monk_open_diag"]["bv_clear_blades_created"] > 0
    assert r_cpp["monk_open_diag"]["bv_clear_share_pct"] == r_py["monk_open_diag"]["bv_clear_share_pct"]
    assert 0.0 < r_cpp["monk_open_diag"]["bv_clear_share_pct"] < 80.0

    # 2. Direct PackClearInput with wb_impales_per_hit=0 -> ZERO blades created, ZERO BV clear damage!
    pt_arr, pt_n = ca.pack_enemy_template(
        (
            ("rare", 12.0, 4.0, 0.0, 0.0),
            ("magic", 2.5, 2.0, -0.95, 0.55),
            ("white", 1.0, 1.0, 0.0, -1.05),
        )
    )
    inp_no_imp = ca.PackClearInput(
        n_tmpl=pt_n,
        tmpl_cap=len(pt_arr),
        max_pack_swings=20,
        clear_mode=2,
        herald_mode=0,
        reset_mode=0,
        record_shared_ledgers=0,
        ho_chayula_active=0,
        ring_polcirkeln=0,
        has_wither_disint=0,
        compensated_sum=1,
        coord_scale=1.0,
        entry_dist_m=2.6,
        hp_scale=1.0,
        freeze_threshold_scale=1.0,
        pack_total_hp=15.5 * 30000.0,
        cl_mon_life=30000.0,
        cl_ail_th=30000.0,
        cl_poise_th=30000.0,
        melee_reach_m=1.4,
        player_base_move_mps=5.0,
        shade_echo_delay_s=0.06,
        remnant_max_collect=2.0,
        remnant_pickup_rate=0.5,
        clear_travel_dt=0.3,
        clear_shroud_dt=0.3,
        freeze_dmg_scale=1.0,
        chill_eff_frac=0.5,
        chill_min_mag=0.05,
        shock_chance_mult_c=1.0,
        leech_hit_cap=1e9,
        leech_res_mod=0.5,
        base_mana_regen_pct_per_s=0.04,
        chill_mag_mult=1.0,
        shock_chance_mult=1.0,
        cl_frz_mult_base=1.0,
        conflux_ele_more=1.0,
        fire_res_mult_clear=1.0,
        clear_hit_chance=1.0,
        mana_max=1000.0,
        mreg_not_low_extra=0.0,
        regen_mult_high=1.0,
        regen_mult_low=1.0,
        flask_rate_high=50.0,
        flask_rate_low=50.0,
        lav_base_mps=50.0,
        flask_rec_inc_tot=0.0,
        tot_mreg_pct=0.0,
        keystone_mana_rec_mult=1.0,
        leech_frac=0.0,
        leech_amount_mult=1.0,
        instant_leech_frac=0.0,
        has_celestial=0,
        max_dark=30.0,
        dark_eff_factor=1.0,
        dark_more=1.6,
        dark_tort_dmg_scale=1.0,
        shades_total=0,
        shade_dur=6.0,
        shroud_shade_dur=6.0,
        shroud_max_uses_cl=1,
        shroud_cd=4.0,
        shroud_cost=20.0,
        wb_clear_cost=20.0,
        wb_clear_dt=0.5,
        wb_clear_n_proj_norm=20,
        wb_clear_n_proj_amb=30,
        wb_clear_hit_1=5000.0,
        r_wb_m=4.5,
        use_blade_vortex=1,
        bv_clear_hit_1=20000.0,
        r_bv_m=2.5,
        bv_extract_dt=0.12,
        bv_mana_per_s=40.0,
        bv_max_hits=8.0,
        r_bv_ext_m=6.0,
        bv_impales_per_blade=1,
        wb_impales_per_hit=0,
        tmpl=pt_arr,
    )
    res_no_imp = ca.run_pack_clear_cpp(
        inp_no_imp,
        ho_chayula_active=False,
        pack_total_hp=15.5 * 30000.0,
        hp_scale=1.0,
        cl_mana=None,
        paid_casts=None,
        failed_casts=None,
        mana_spend_by_skill=None,
        tmpl_arr=pt_arr,
    )
    assert res_no_imp is not None
    assert res_no_imp["bv_blades_created"] == 0
    assert res_no_imp["cap_bv_clear"] == 0.0

    # 3. Campaign boss: Blade Vortex MUST cast 0 times without Impales (Py==C++ exact!)
    c6 = dict(pack["campaign_stage_meta"]["6"])
    nodes6 = pack["campaign_nodes"]["6"]
    lesson = pack["early"]["karui_lesson"]
    c6_no_imp = dict(
        c6,
        use_blade_vortex=True,
        use_ethereal_knives=False,
        use_elemental_conflux=False,
        clear_skill_mode="shadow_assault",
    )
    sim._USE_CPP_CAMP_BOSS = True
    rc = opt.replay_campaign_clear(6, c6_no_imp, nodes6, None, lesson)
    sim._USE_CPP_CAMP_BOSS = False
    try:
        rp = opt.replay_campaign_clear(6, c6_no_imp, nodes6, None, lesson)
    finally:
        sim._USE_CPP_CAMP_BOSS = True
    assert rc is not None and rp is not None
    assert rc["boss_dps"] == rp["boss_dps"]
    assert rc["paid_casts"] == rp["paid_casts"]
    assert rc["paid_casts"].get("blade_vortex", 0) == 0


def test_r1_late_sim_vs_xml_gem_level_parity() -> None:
    """R1 Blocker #2: Exported Late XML skill levels match sim.py integer gem levels 100% identically
    (utility gems respect `utility_gem_lv_cap`; ascendancy-granted skills use exact GGPK character-level breakpoints).
    """
    import xml.etree.ElementTree as ET

    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    late = pack["late"]
    util_cap = late.get("utility_gem_lv_cap")
    util_base_lv = min(20, int(util_cap)) if util_cap is not None else 20

    # Ascendancy-granted skills MUST NOT be capped by `utility_gem_lv_cap` at Lv95 (GGPK fromTree -> Lv20)!
    for asc_sk in (
        "Into the Breach",
        "Herald of Chayula",
        "Archon of Chayula",
        "Elemental Expression",
        "Unbound Avatar",
    ):
        assert builder.skill_level_cap(9, asc_sk, utility_gem_lv_cap=19) == 20
    # Normal uncut utility gems MUST honor `utility_gem_lv_cap=19`!
    for norm_sk in ("Whirling Blades", "Blade Vortex", "Blade of Night", "Shroud", "Elemental Conflux", "Attrition"):
        assert builder.skill_level_cap(9, norm_sk, utility_gem_lv_cap=19) == 19
    assert builder.skill_level_cap(9, "Shadow Assault", utility_gem_lv_cap=19) == 20

    # Verify exported Late XML SkillSet matches exact expected integer levels
    root_x = ET.fromstring((P.INVOKER_POB_DIR / "invoker.xml").read_text(encoding="utf-8"))
    late_ss = root_x.findall("./Skills/SkillSet")[8]
    xml_lvs = {
        g.attrib["nameSpec"]: int(g.attrib["level"])
        for g in late_ss.findall(".//Gem")
        if g.attrib.get("nameSpec") and not g.attrib.get("skillId", "").startswith("Support")
    }
    assert xml_lvs.get("Shadow Assault") == 20
    for asc_sk in (
        "Into the Breach",
        "Herald of Chayula",
        "Archon of Chayula",
        "Unbound Avatar",
        "Elemental Expression",
    ):
        if asc_sk in xml_lvs:
            assert xml_lvs[asc_sk] == 20, f"Late XML {asc_sk} should be Lv20, got {xml_lvs[asc_sk]}"
    sh_cap_l = late.get("shroud_gem_lv_cap")
    for norm_sk in ("Whirling Blades", "Blade Vortex", "Blade of Night", "Shroud", "Attrition", "Elemental Conflux"):
        if norm_sk in xml_lvs:
            exp_lv = (
                min(util_base_lv, int(sh_cap_l)) if (norm_sk == "Shroud" and sh_cap_l is not None) else util_base_lv
            )
            assert xml_lvs[norm_sk] == exp_lv, f"Late XML {norm_sk} should be Lv{exp_lv}, got {xml_lvs[norm_sk]}"


def test_r1_remnant_resonance_5s_delay_and_ggpk_support_mana_multipliers() -> None:
    """R1 Polishes #4 & #5: Remnant Resonance's 5s pickup delay discounts boss & clear Purple Flames vs zero-delay
    Remnant Potency; Whirling Blades & Blade Vortex support mana multipliers match exact GGPK values.
    """
    late = _load_tier("late")
    all_ascs = opt.get_monk_ascendancies(include_all_monk=True)
    cha_asc = next(
        a
        for a in all_ascs
        if a.get("ascendancy") == "acolyte_of_chayula" and {"34817", "50098", "52395"} <= set(a["asc_nodes"])
    )
    base_cha = fcs._apply_patch(
        late,
        {
            "ascendancy": "acolyte_of_chayula",
            "ascendancy_key": cha_asc["key"],
            "asc_nodes": list(cha_asc["asc_nodes"]),
            "asc_overrides": dict(cha_asc["asc_overrides"]),
            "amulet_mode": "solar",
            "extra_spirit_buff": "none",
            "herald_mode": "none",
            "use_wind_dancer": False,
            "use_ghost_dance": False,
            "use_her_decl": False,
            "use_blink": False,
            "use_blasphemy_curse": False,
            "meta_trigger_mode": "none",
            "use_lavianga": True,
        },
    )
    r_pot = opt._eval_endgame_record_on_tmap(
        fcs._apply_patch(
            base_cha, {"itb_supports": ["Abundant Remnants II", "Harmonic Remnants II", "Remnant Potency"]}
        ),
        "late",
        detailed=True,
        skip_diagnostics=True,
    )
    r_res = opt._eval_endgame_record_on_tmap(
        fcs._apply_patch(
            base_cha, {"itb_supports": ["Abundant Remnants II", "Harmonic Remnants II", "Remnant Resonance"]}
        ),
        "late",
        detailed=True,
        skip_diagnostics=True,
    )
    assert r_pot is not None and r_res is not None
    d_pot, d_res = r_pot["monk_open_diag"], r_res["monk_open_diag"]
    # 5s delay reduces effective Remnant Resonance uptime (boss 0.80x, clear 0.25x) below 0ms-delay Remnant Potency!
    assert d_pot["purple_extra_chaos_pct"] > d_res["purple_extra_chaos_pct"]
    assert d_pot["purple_extra_chaos_clear_pct"] > d_res["purple_extra_chaos_clear_pct"] * 2.5
    assert d_res["purple_extra_chaos_clear_pct"] < d_res["purple_extra_chaos_pct"] * 0.40

    # Verify exact GGPK mana multipliers in sim.py source (Ice Bite II 1.0x, Conc Area 1.0x, Excision 1.10x, Chaos Att 1.20x)
    from pathlib import Path

    sim_src = Path(sim.__file__).read_text(encoding="utf-8")
    assert '(1.20 if "Ice Bite II" in _wb_sups_set else 1.0)' not in sim_src
    assert '(1.20 if "Concentrated Area" in _bv_sups_set else 1.0)' not in sim_src
    assert (
        '(1.20 if "Chaos Attunement" in _bv_sups_set else 1.0) * (1.10 if "Excision" in _bv_sups_set else 1.0)'
        in sim_src
    )


def test_r1_zero_travel_flips_act1_to_mid() -> None:
    """R1 Blocker #3: Zero attribute travel flips across Act 1->6, Act 6->Early, and Early->Mid."""
    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    audit = pack.get("_transition_respec_audit") or {}
    assert audit["act6_to_early"]["travel_flips"] == 0
    assert audit["early_to_mid"]["travel_flips"] == 0

    maps = builder.plan_10stage_travel_maps_for_results(pack)
    for st in range(2, 9):
        old, new = maps[st - 1], maps[st]
        shared = old.keys() & new.keys()
        flips = sum(1 for n in shared if old[n] != new[n])
        assert flips == 0, f"Stage {st - 1}->{st} had {flips} travel flips"


def test_r1_late_guide_and_mapping_loop_accuracy() -> None:
    """R1 Polish #6: Late .build guide never claims Blade Vortex on bosses when bv_boss_dps == 0,
    and rotation_summary.mapping_loop matches the actual shipped clear skill (never stale Shadow Assault).
    """
    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    late = pack["late"]
    r_late = opt._eval_endgame_record_on_tmap(late, "late", travel_map=late.get("travel_map"), detailed=True)
    assert r_late is not None
    csm = str(r_late["clear_skill_mode"])
    mloop = str(r_late["rotation_summary"]["mapping_loop"])
    if csm == "whirling_blades":
        assert "Whirling Blades" in mloop and "Shadow Assault" not in mloop
    elif csm == "blade_of_night":
        assert "Blade of Night" in mloop and "Shadow Assault" not in mloop

    late_doc = json.loads((P.INVOKER_STAGES_DIR / "Invoker_Dagger_Late_Endgame.build").read_text(encoding="utf-8"))
    desc = late_doc["description"]
    boss_line = next(ln for ln in desc.splitlines() if "{Boss:}" in ln)
    clear_line = next(ln for ln in desc.splitlines() if "{Clear:}" in ln)
    if float((r_late.get("monk_open_diag") or {}).get("bv_boss_dps", 0.0) or 0.0) <= 0.0:
        assert "Blade Vortex" not in boss_line, (
            f"Late Boss guide must not claim Blade Vortex when bv_boss_dps==0: {boss_line}"
        )
    if csm == "whirling_blades":
        assert "Whirling Blades" in clear_line
    elif csm == "blade_of_night":
        assert "Blade of Night" in clear_line


def test_r2_campaign_bv_no_reuse_consumed_impales_and_excision_requirement() -> None:
    """R2 #1: Campaign Blade Vortex cannot reuse Impales already consumed by Shadow Assault / Shades,
    and Excision requires >=2 Impales per blade (bit-exact Python==C++ parity).
    """
    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    c6 = dict(pack["campaign_stage_meta"]["6"])
    nodes6 = pack["campaign_nodes"]["6"]
    lesson = pack["early"]["karui_lesson"]

    # 1. With SA extracting EK Impales on Ambush before BV can channel, BV cannot reuse spent Impales (Py==C++ exact)
    c6_ek_sa = dict(
        c6,
        use_blade_vortex=True,
        use_ethereal_knives=True,
        use_elemental_conflux=False,
        use_wind_dancer=False,
        clear_skill_mode="shadow_assault",
    )
    sim._USE_CPP_CAMP_BOSS = True
    rc = opt.replay_campaign_clear(6, c6_ek_sa, nodes6, None, lesson)
    sim._USE_CPP_CAMP_BOSS = False
    try:
        rp = opt.replay_campaign_clear(6, c6_ek_sa, nodes6, None, lesson)
    finally:
        sim._USE_CPP_CAMP_BOSS = True
    assert rc is not None and rp is not None
    assert rc["boss_dps"] == rp["boss_dps"]
    assert rc["paid_casts"] == rp["paid_casts"]

    # 2. Direct CampBossInput check:
    #    (a) SA consumes all 4 EK Impales (sa_ext_per_hit=4) -> BV casts 0 times!
    #    (b) SA cannot consume Impales (sa_ext_per_hit=0, shade_ext_per_hit=0), EK applies 1 Impale,
    #        Excision requires 2 Impales/blade -> BV casts 0 times!
    #    (c) Same with EK applying 6 Impales -> BV casts > 0 times!
    slots = ca.CAMP_HIT_SLOT_ARRAY()
    for i in range(16):
        slots[i].valid = 1
        slots[i].has_dt[0] = 1
        slots[i].d_nc_pre_dark[0] = 100.0
        slots[i].rm_nc[0] = 1.0
        slots[i].rm_cr[0] = 1.0
        slots[i].hit_ch = 1.0
        slots[i].nc_w = 1.0
        slots[i].cr_w = 0.0
        slots[i].cr_m = 2.0
        slots[i].ce_dmg_mult = 1.0
        slots[i].chaos_mit = 1.0
        slots[i].target_ar = 0.0

    def _mk_cb(ek_imp: int, sa_ext: int, sh_ext: int, bv_imp_per_bl: int) -> dict[str, Any]:
        inp = ca.CampBossInput(
            ac=ca._DEFAULT_AIL_CONSTS,
            leech_hit_cap=1e9,
            leech_res_mod=0.5,
            ail_thresh=1e6,
            poise_thresh=1e6,
            boss_poise_mult=1.0,
            camp_frz_mult=1.0,
            use_unbound=0,
            has_ib2=0,
            has_ele_focus=1,
            mana=500.0,
            mreg_full_s=100.0,
            mreg_low_s=100.0,
            flask_dur_s=4.0,
            flask_mps=50.0,
            flask_cap=5,
            leech_frac=0.0,
            leech_amt_m=1.0,
            window_s=15.0,
            burst_T=10.0,
            boss_T_bench=15.0,
            prebuilt_opener=0,
            max_dark=30,
            shades_lim=1,
            shade_dur_sa_s=4.0,
            shade_dur_shroud_s=4.0,
            shroud_max_uses=1,
            shroud_cd_s=30.0,
            shroud_cost=10.0,
            shroud_dt_boss=0.3,
            has_eclipse=0,
            ecl_cost=20.0,
            t_ecl_cast_s=0.75,
            ecl_drain_base_s=5.0,
            has_whispers=0,
            whisp_cost=10.0,
            whisp_emp_per_cast=0.0,
            t_whisp_cast_s=0.8,
            whisp_cd_s=6.0,
            unb_dur_s=10.0,
            unb_cd_s=10.0,
            has_cresc_any=0,
            has_cresc2=0,
            has_lunaris=0,
            sa_cost=10.0,
            dt_boss_final=0.5,
            dt_boss_nonfinal=0.5,
            shade_dash_dt_boss=0.5,
            hit_ch_boss=1.0,
            ce_boss_eff_crit=0.0,
            use_ee=0,
            ee_cost=10.0,
            ee_cd_s=0.25,
            p_slots=slots,
            has_ek=1,
            ek_cost=10.0,
            ek_dt_boss=0.4,
            ek_impales_per_cast=ek_imp,
            ek_spec_impale_extract_dmg=50.0,
            sa_ext_per_hit=sa_ext,
            shade_ext_per_hit=sh_ext,
            je_max_shards=0,
            je_sa_dmg_per_shard=0.0,
            je_sh_dmg_per_shard=0.0,
            has_gb=0,
            gb_dark_pot=1.0,
            ambush_cb_frac=0.0,
            debuff_idx=-1,
            debuff_cast_cost=0.0,
            debuff_cast_dt=0.5,
            debuff_recast_s=10.0,
            fm_frz_more=1.0,
            ho_chayula_active=0,
            hoc_decay_per_hit=0.0,
            camp_hoc_dmg_per_decay_boss=0.0,
            wrath_dt_s=0.5,
            eff_leech_chaos_frac=0.0,
            has_bv=1,
            bv_cost_s_c=20.0,
            bv_blades_per_s=4.0,
            bv_max_hits_boss=6.0,
            bv_hit_boss_c=200.0,
            extra_impale_extract=0,
            bv_impales_per_blade=bv_imp_per_bl,
        )
        res = ca.run_camp_boss_cpp(inp)
        assert res is not None
        return res

    # (a) SA consumes all 4 EK Impales -> BV cannot reuse them!
    r_consumed = _mk_cb(ek_imp=4, sa_ext=4, sh_ext=1, bv_imp_per_bl=1)
    assert r_consumed["paid"].get("blade_vortex", 0) == 0
    # (b) Only 1 Impale present, Excision needs 2 per blade -> 0 BV casts!
    r_short_exc = _mk_cb(ek_imp=1, sa_ext=0, sh_ext=0, bv_imp_per_bl=2)
    assert r_short_exc["paid"].get("blade_vortex", 0) == 0
    # (c) 6 Impales preserved, Excision needs 2 per blade -> BV channels and deals extra DPS!
    r_ok_exc = _mk_cb(ek_imp=6, sa_ext=0, sh_ext=0, bv_imp_per_bl=2)
    assert r_ok_exc["paid"].get("blade_vortex", 0) > 0
    assert r_ok_exc["boss_dps"] > r_short_exc["boss_dps"]


def test_r2_endgame_bv_per_target_excision_impale_extraction() -> None:
    """R2 #2: Endgame Blade Vortex extracts Impales per individual enemy/corpse; two targets with 1 Impale each
    MUST produce 0 Excision (2-Impale) blades, while 2 Impales on a single target produces >=1 blade!
    """
    pt_arr, pt_n = ca.pack_enemy_template(
        (
            ("rare", 100.0, 4.0, 0.0, 0.0),
            ("magic", 100.0, 2.0, 0.5, 0.0),
        )
    )

    def _run_one_swing(wb_imp: int, bv_imp_per_bl: int) -> dict[str, Any]:
        inp = ca.PackClearInput(
            n_tmpl=pt_n,
            tmpl_cap=len(pt_arr),
            max_pack_swings=1,
            clear_mode=2,
            herald_mode=0,
            reset_mode=0,
            record_shared_ledgers=0,
            ho_chayula_active=0,
            ring_polcirkeln=0,
            has_wither_disint=0,
            compensated_sum=1,
            coord_scale=1.0,
            entry_dist_m=1.0,
            hp_scale=1.0,
            freeze_threshold_scale=1.0,
            pack_total_hp=200.0 * 30000.0,
            cl_mon_life=30000.0,
            cl_ail_th=30000.0,
            cl_poise_th=30000.0,
            melee_reach_m=1.4,
            player_base_move_mps=5.0,
            shade_echo_delay_s=0.06,
            remnant_max_collect=2.0,
            remnant_pickup_rate=0.5,
            clear_travel_dt=0.3,
            clear_shroud_dt=0.3,
            freeze_dmg_scale=1.0,
            chill_eff_frac=0.5,
            chill_min_mag=0.05,
            shock_chance_mult_c=1.0,
            leech_hit_cap=1e9,
            leech_res_mod=0.5,
            base_mana_regen_pct_per_s=0.04,
            chill_mag_mult=1.0,
            shock_chance_mult=1.0,
            cl_frz_mult_base=1.0,
            conflux_ele_more=1.0,
            fire_res_mult_clear=1.0,
            clear_hit_chance=1.0,
            mana_max=1000.0,
            mreg_not_low_extra=0.0,
            regen_mult_high=1.0,
            regen_mult_low=1.0,
            flask_rate_high=50.0,
            flask_rate_low=50.0,
            lav_base_mps=50.0,
            flask_rec_inc_tot=0.0,
            tot_mreg_pct=0.0,
            keystone_mana_rec_mult=1.0,
            leech_frac=0.0,
            leech_amount_mult=1.0,
            instant_leech_frac=0.0,
            has_celestial=0,
            max_dark=30.0,
            dark_eff_factor=1.0,
            dark_more=1.6,
            dark_tort_dmg_scale=1.0,
            shades_total=0,
            shade_dur=6.0,
            shroud_shade_dur=6.0,
            shroud_max_uses_cl=0,
            shroud_cd=4.0,
            shroud_cost=20.0,
            wb_clear_cost=10.0,
            wb_clear_dt=0.5,
            wb_clear_n_proj_norm=1,
            wb_clear_n_proj_amb=1,
            wb_clear_hit_1=100.0,
            r_wb_m=5.0,
            use_blade_vortex=1,
            bv_clear_hit_1=5000.0,
            r_bv_m=3.0,
            bv_extract_dt=0.10,
            bv_mana_per_s=20.0,
            bv_max_hits=8.0,
            r_bv_ext_m=6.0,
            bv_impales_per_blade=bv_imp_per_bl,
            wb_impales_per_hit=wb_imp,
            tmpl=pt_arr,
        )
        res = ca.run_pack_clear_cpp(
            inp,
            ho_chayula_active=False,
            pack_total_hp=200.0 * 30000.0,
            hp_scale=1.0,
            cl_mana=None,
            paid_casts=None,
            failed_casts=None,
            mana_spend_by_skill=None,
            tmpl_arr=pt_arr,
        )
        assert res is not None
        return res

    # Two targets with 1 Impale each (total 2 pooled) MUST produce 0 Excision blades (2 required per single target)!
    r_split = _run_one_swing(wb_imp=1, bv_imp_per_bl=2)
    assert r_split["bv_blades_created"] == 0
    assert r_split["cap_bv_clear"] == 0.0
    # Same setup with 2 Impales per target produces 2 blades/pack x 4 packs = 8 blades!
    r_per_tgt = _run_one_swing(wb_imp=2, bv_imp_per_bl=2)
    assert r_per_tgt["bv_blades_created"] == 8


def test_r2_blade_vortex_channel_mana_scales_with_attack_speed() -> None:
    """R2 #3: Per GGPK `act_int.lua:24498` (`attack_speed_modifiers_apply_to_over_time_cost`),
    Blade Vortex channel mana/sec scales with Attack Speed modifiers in both endgame and campaign.
    """
    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    late = dict(pack["late"])
    base_bv = fcs._apply_patch(
        late,
        {
            "clear_skill_mode": "whirling_blades",
            "use_blade_vortex": True,
            "extra_spirit_buff": "none",
            "use_wind_dancer": False,
            "use_blasphemy_curse": False,
            "blasphemy_curse": None,
            "amulet_anoint": "Crushing Verdict",  # -5% Attack Speed
        },
    )
    fast_bv = fcs._apply_patch(
        base_bv,
        {
            "amulet_anoint": "Blurred Motion",  # +5% Attack Speed (+10% net swing)
        },
    )
    r_base = opt._eval_endgame_record_on_tmap(base_bv, "late", travel_map=None, detailed=True)
    r_fast = opt._eval_endgame_record_on_tmap(fast_bv, "late", travel_map=None, detailed=True)
    assert r_base is not None and r_fast is not None
    m_base = float(r_base["monk_open_diag"]["bv_mana_per_s"])
    m_fast = float(r_fast["monk_open_diag"]["bv_mana_per_s"])
    assert m_base > 10.0
    assert m_fast > m_base * 1.05, f"Rapid Attacks II must raise BV Mana/s: base={m_base}, fast={m_fast}"

    # Campaign Act 6: higher Attack Speed (Emerald:inc_as jewel mod vs none) increases bv_cost_s
    c6 = dict(pack["campaign_stage_meta"]["6"])
    nodes6 = pack["campaign_nodes"]["6"]
    lesson = pack["early"]["karui_lesson"]
    rc_slow = opt.evaluate_campaign_links(
        6,
        dict(
            c6, use_blade_vortex=True, use_elemental_conflux=False, clear_skill_mode="shadow_assault", jewel_mod="none"
        ),
        nodes6,
        None,
        lesson,
        enforce_sustain=False,
    )
    rc_fast = opt.evaluate_campaign_links(
        6,
        dict(
            c6,
            use_blade_vortex=True,
            use_elemental_conflux=False,
            clear_skill_mode="shadow_assault",
            jewel_mod="Emerald:inc_as",
        ),
        nodes6,
        None,
        lesson,
        enforce_sustain=False,
    )
    assert rc_slow is not None and rc_fast is not None
    # Campaign 1-mod Emerald:inc_as grants +3% AS (`core.roll_policy` early cap) -> ~+1.86% BV Mana/s over ~60% inc AS.
    assert rc_fast["bv_cost_s"] > rc_slow["bv_cost_s"] * 1.015


def test_r2_coherent_single_ascendancy_all_stages_zero_flips() -> None:
    """R2 Blocker #1: Campaign Acts 2-6, Early, and Mid share one coherent winning ascendancy with
    zero travel flips Act 6->Early and Early->Mid, while Late/Chase legally optimize ascendancy on
    unlimited-respec tiers.
    """
    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    early_cls = sim.infer_ascendancy_from_nodes(pack["early"].get("asc_nodes"), pack["early"].get("asc_overrides"))
    mid_cls = sim.infer_ascendancy_from_nodes(pack["mid"].get("asc_nodes"), pack["mid"].get("asc_overrides"))
    assert early_cls == mid_cls in sim.MONK_ASCENDANCIES, (
        f"Early ({early_cls}) and Mid ({mid_cls}) must share one coherent ascendancy"
    )
    for act in range(2, 7):
        cm = pack["campaign_stage_meta"][str(act)]
        cls = sim.infer_ascendancy_from_nodes(cm.get("asc_nodes"), cm.get("asc_overrides"))
        assert cls == early_cls, f"Act {act} ascendancy={cls}, expected coherent {early_cls}"
    for tier in ("late", "chase"):
        rec = pack[tier]
        cls = sim.infer_ascendancy_from_nodes(rec.get("asc_nodes"), rec.get("asc_overrides"))
        assert cls in sim.MONK_ASCENDANCIES, f"{tier} invalid ascendancy={cls}"

    audit = pack.get("_transition_respec_audit") or {}
    assert audit["act6_to_early"]["travel_flips"] == 0
    assert audit["early_to_mid"]["travel_flips"] == 0


def test_pr76_mid_endgame_bon_at_least_3_links_within_budget_and_zero_oom() -> None:
    """PR #76: Monk Mid Endgame ships >=3 supports on its active clear skill with 0 OOM inside Mid's 6.0D cap."""
    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    mid = pack["mid"]
    clear_mode = str(mid.get("clear_skill_mode") or "blade_of_night")
    assert clear_mode in ("blade_of_night", "shadow_assault", "whirling_blades")
    if clear_mode == "blade_of_night":
        clear_sups = list(mid.get("bon_supports") or ())
        clear_skill_name = "Blade of Night"
        assert "Magnified Area II" in clear_sups
    elif clear_mode == "whirling_blades":
        clear_sups = list(mid.get("wb_supports") or ())
        clear_skill_name = "Whirling Blades"
    else:
        clear_sups = list(mid.get("supports_list") or ())
        clear_skill_name = "Shadow Assault"
    assert len(clear_sups) >= 3, f"Mid {clear_skill_name} must have >=3 supports, got {clear_sups}"

    r_mid = opt._eval_endgame_record_on_tmap(mid, "mid", travel_map=mid.get("travel_map"), detailed=True)
    assert r_mid is not None
    assert opt.passes_endgame_acceptance(r_mid, "mid")
    assert int(r_mid["sustain"]["oom_events"]) == 0
    assert float(r_mid["clearing"]["clear_dps"]) >= 100_000.0

    aud = builder.audit_stage_budget_from_record("mid", mid, travel_map=mid.get("travel_map"), res_stage=r_mid)
    assert aud["passes_whole_build_budget_gate"] is True
    assert float(aud["provisional_whole_build_ceiling_div"]) <= 6.0

    # Exported Mid .build skill bar must carry the exact same >=3 supports on the active clear skill (matching sim!)
    sbar_mid = builder.stage_skill_bar(8, r_mid)
    exported_clear_sups = next(sups for sk, sups, _ in sbar_mid if sk == clear_skill_name)
    assert len(exported_clear_sups) >= 3
    assert exported_clear_sups == clear_sups


def test_pr76_campaign_wide_scattered_clear_parity_and_consistent_bon() -> None:
    """PR #76: Campaign Acts 1-6 apply honest wide-scattered pack geometry (0.50 std / 0.25 spread / 0.25 scattered)
    with stepped non-Ambush strike positioning, bit-exact Python==C++ parity, and wide clear (BoN / Whirling Blades).
    """
    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    lesson = pack["early"]["karui_lesson"]
    cc = builder.resolve_pack_campaign_choices(pack)

    for act in range(1, 7):
        cm = pack["campaign_stage_meta"][str(act)]
        clear_mode = str(cm.get("clear_skill_mode") or "")
        assert clear_mode in ("blade_of_night", "whirling_blades"), (
            f"Act {act} flip-flopped off wide clear (BoN/WB) onto {clear_mode!r}"
        )
        assert int(cm.get("oom_events", 0)) == 0
        assert int(cm.get("clear_scattered_dps", 0)) > 0
        if clear_mode == "blade_of_night":
            bon_sups = list(cm.get("bon_supports") or ())
            assert len(bon_sups) >= 2, f"Act {act} Blade of Night missing clear supports: {bon_sups}"

    # Verify bit-exact Python == C++ parity on Act 4 & Act 6 for BOTH shipped wide clear and non-Conc-Area Shadow Assault,
    # and confirm wide clear (Whirling Blades / Blade of Night) beats narrow Shadow Assault on wide-scattered campaign clear!
    assert ca._load_combat_accel() is not None
    for act in (4, 6):
        cm = dict(pack["campaign_stage_meta"][str(act)])
        nodes = pack["campaign_nodes"][str(act)]
        tmap = cm["travel_map"]
        sa_wide = next(
            s
            for s in sim.CAMPAIGN_SA_SUPPORT_OPTIONS[act]
            if "Concentrated Area" not in s
            and opt.replay_campaign_clear(
                act,
                dict(cm, clear_skill_mode="shadow_assault", sa_supports=list(s)),
                nodes,
                None,
                lesson,
                campaign_choices=cc,
            )
            is not None
        )
        for lbl, rec_m, tm_use in (
            ("wide", cm, tmap),
            ("sa", dict(cm, clear_skill_mode="shadow_assault", sa_supports=list(sa_wide)), None),
        ):
            sim._USE_CPP_CAMP_PACK = False
            sim._USE_CPP_CAMP_BOSS = False
            try:
                r_py = opt.replay_campaign_clear(act, rec_m, nodes, tm_use, lesson, campaign_choices=cc)
            finally:
                sim._USE_CPP_CAMP_PACK = True
                sim._USE_CPP_CAMP_BOSS = True
            r_cpp = opt.replay_campaign_clear(act, rec_m, nodes, tm_use, lesson, campaign_choices=cc)
            assert r_py is not None and r_cpp is not None
            _assert_bit_exact(r_py, r_cpp, f"pr76_act{act}_{lbl}")
            if lbl == "wide":
                r_wide_act = r_cpp
            else:
                r_sa_act = r_cpp
        assert r_wide_act["clear_dps"] > r_sa_act["clear_dps"]
        assert r_wide_act["clear_scattered_dps"] > r_sa_act["clear_scattered_dps"]


def test_pr76_campaign_concentrated_area_rejected_for_sa_clear_allowed_for_bon_clear() -> None:
    """PR #76 R1 guard: Campaign support search/repair rejects Concentrated Area whenever
    clear_skill_mode == 'shadow_assault', and allows it when clear_skill_mode == 'blade_of_night'.
    """
    from sebbuild_poe2.invoker import passive_search

    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    a3_bon = {
        **pack["campaign_stage_meta"]["3"],
        "clear_skill_mode": "blade_of_night",
        "bon_supports": list(
            pack["campaign_stage_meta"]["3"].get("bon_supports")
            or ("Magnified Area II", "Cold Attunement", "Rapid Attacks I")
        ),
    }
    sa_wide_a3 = list(next(s for s in sim.CAMPAIGN_SA_SUPPORT_OPTIONS[3] if "Concentrated Area" not in s))
    a3_sa = {**a3_bon, "clear_skill_mode": "shadow_assault", "sa_supports": sa_wide_a3, "bon_supports": []}

    # 1. passive_search._campaign_groups & _mana_pairs
    groups_sa = passive_search._campaign_groups(3, a3_sa, "sa_supports")
    all_links_sa = [lnk for grp in groups_sa.values() for lnk in grp]
    assert all_links_sa and all("Concentrated Area" not in lnk for lnk in all_links_sa)
    mana_sa = [sa_l for sa_l, _ in passive_search._mana_pairs(3, a3_sa)]
    assert mana_sa and all("Concentrated Area" not in lnk for lnk in mana_sa)

    groups_bon = passive_search._campaign_groups(3, a3_bon, "sa_supports")
    all_links_bon = [lnk for grp in groups_bon.values() for lnk in grp]
    assert any("Concentrated Area" in lnk for lnk in all_links_bon)
    mana_bon = [sa_l for sa_l, _ in passive_search._mana_pairs(3, a3_bon)]
    assert any("Concentrated Area" in lnk for lnk in mana_bon)

    # 2. optimizer._finalize_and_select_campaign_paths Step C single-support polish
    # On clear_skill_mode == "shadow_assault", Step C must NOT swap in Concentrated Area even if it raises score;
    # on clear_skill_mode == "blade_of_night", Step C DOES allow Concentrated Area.
    base_nodes = copy.deepcopy(pack["campaign_nodes"])
    base_jws = copy.deepcopy(pack["campaign_jewels"])
    early_nodes = list(pack["early"].get("jewel_base_nodes", pack["early"]["nodes"]))
    early_asc = list(pack["early"].get("asc_nodes") or ())
    lesson = str(pack["early"].get("karui_lesson") or "kaom")
    a3_sa_meta = copy.deepcopy(pack["campaign_stage_meta"])
    a3_sa_meta["3"] = dict(a3_sa)
    sa_cand = {
        "campaign_nodes": copy.deepcopy(base_nodes),
        "campaign_jewels": copy.deepcopy(base_jws),
        "campaign_stage_meta": a3_sa_meta,
        "campaign_evidence": {},
    }
    fin_sa = opt._finalize_and_select_campaign_paths(
        [("sa_guard_probe", sa_cand)],
        sa_cand,
        early_set_only=set(early_nodes),
        early_asc_set=set(early_asc),
        karui_lesson=lesson,
        endgame_nested=pack,
        early_travel_map=pack["early"].get("travel_map"),
        max_act6_to_early_respec=10,
    )
    assert "Concentrated Area" not in fin_sa["campaign_stage_meta"]["3"]["sa_supports"]

    a3_bon_meta = copy.deepcopy(pack["campaign_stage_meta"])
    a3_bon_meta["3"] = {**a3_bon, "sa_supports": list(sa_wide_a3)}
    bon_cand = {
        "campaign_nodes": copy.deepcopy(base_nodes),
        "campaign_jewels": copy.deepcopy(base_jws),
        "campaign_stage_meta": a3_bon_meta,
        "campaign_evidence": {},
    }
    fin_bon = opt._finalize_and_select_campaign_paths(
        [("bon_allow_probe", bon_cand)],
        bon_cand,
        early_set_only=set(early_nodes),
        early_asc_set=set(early_asc),
        karui_lesson=lesson,
        endgame_nested=pack,
        early_travel_map=pack["early"].get("travel_map"),
        max_act6_to_early_respec=10,
    )
    assert "Concentrated Area" in fin_bon["campaign_stage_meta"]["3"]["sa_supports"]
