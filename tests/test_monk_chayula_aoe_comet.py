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
    chase = _load_tier("chase")
    # Disable Trampletoe overkill explosions & Elemental Expression so we isolate pure narrow-line SA vs wide BoN!
    _base_no_splash = fcs._apply_patch(
        chase,
        {
            "boots_mode": "rare",
            "ascendancy": "invoker",
            "asc_nodes": None,
            "asc_overrides": {
                "use_blizzard": False,
                "use_thunder": True,
                "use_unbound": True,
                "use_sunder": True,
                "use_ee": False,
                "use_grace": True,
                "use_protect": False,
                "use_meditate": False,
            },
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
    assert cl_bon["clear_scattered_dps"] > cl_sa["clear_scattered_dps"] * 1.4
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
            "amulet_anoint": "Dominion",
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
    assert d_bare["pickup_frac"] == pytest.approx(0.80)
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
    assert d_full["pickup_frac"] == pytest.approx(0.93)
    assert d_bare["purple_flame_stacks"] < d_full["purple_flame_stacks"] <= 10.0
    assert d_full["purple_extra_chaos_pct"] > d_bare["purple_extra_chaos_pct"] + 50.0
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


def test_r1_blade_vortex_honest_paid_channeling_and_impale_extraction_parity() -> None:
    """R1 Blocker #1: Blade Vortex requires paid channeling & real Impale extraction in BOTH endgame clear and
    campaign bosses, with bit-exact Python==C++ parity and zero phantom flashiness when inactive.
    """
    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    late = dict(pack["late"])

    # 1. Endgame WB+BV clear with real Physical Impales: creates paid blades, deals honest share, Py==C++ bit-exact!
    wb_bv_rec = fcs._apply_patch(
        late,
        {
            "clear_skill_mode": "whirling_blades",
            "use_blade_vortex": True,
            "weapon_style": "phys",
            "use_wind_dancer": False,
        },
    )
    nodes_w, kw_w = opt._canonical_endgame_eval_kwargs(wb_bv_rec, "late", detailed=True, skip_diagnostics=True)
    assert ca._load_combat_accel() is not None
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

    # 3. Campaign boss: Blade Vortex MUST cast 0 times without Impales, and >0 times with EK Impales (Py==C++ exact!)
    c6 = dict(pack["campaign_stage_meta"]["6"])
    nodes6 = pack["campaign_nodes"]["6"]
    tmap6 = c6["travel_map"]
    lesson = pack["early"]["karui_lesson"]
    c6_no_imp = dict(c6, use_blade_vortex=True, use_ethereal_knives=False, clear_skill_mode="shadow_assault")
    c6_with_imp = dict(c6, use_blade_vortex=True, use_ethereal_knives=True, clear_skill_mode="shadow_assault")
    for lbl, cfg, expect_casts in (("no_imp", c6_no_imp, False), ("with_ek", c6_with_imp, True)):
        sim._USE_CPP_CAMP_BOSS = True
        rc = opt.replay_campaign_clear(6, cfg, nodes6, tmap6, lesson)
        sim._USE_CPP_CAMP_BOSS = False
        try:
            rp = opt.replay_campaign_clear(6, cfg, nodes6, tmap6, lesson)
        finally:
            sim._USE_CPP_CAMP_BOSS = True
        assert rc is not None and rp is not None, lbl
        assert rc["boss_dps"] == rp["boss_dps"], lbl
        assert rc["paid_casts"] == rp["paid_casts"], lbl
        bv_c = rc["paid_casts"].get("blade_vortex", 0)
        assert (bv_c > 0) is expect_casts, f"{lbl}: unexpected blade_vortex casts={bv_c}"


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
    for norm_sk in ("Whirling Blades", "Blade Vortex", "Blade of Night", "Shroud", "Attrition", "Elemental Conflux"):
        if norm_sk in xml_lvs:
            assert xml_lvs[norm_sk] == util_base_lv, (
                f"Late XML {norm_sk} should be Lv{util_base_lv}, got {xml_lvs[norm_sk]}"
            )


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
