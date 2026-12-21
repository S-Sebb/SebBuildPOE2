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
    bon_rec = fcs._apply_patch(
        chase,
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
        chase,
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

    itb_sups = ["Abundant Remnants II", "Harmonic Remnants II", "Remnant Resonance"]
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
