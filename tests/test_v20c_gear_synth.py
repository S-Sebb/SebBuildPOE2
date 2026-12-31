"""Focused unit tests for v20c gear_synth weight isolation, EHP scaling, and special-mod speedup."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim


def test_inc_attack_no_cross_type_phys_ele_contamination() -> None:
    """Pure-Phys weights must not leak positive edps, inc_ele_attack_dmg, or w_flat_ele_fb (and vice versa)."""
    assert gs._PROBE_TO_CANONICAL_WEIGHTS["inc_attack"] == (
        "inc_attack_dmg",
        "inc_atk_dmg",
        "inc_melee_dmg",
        "melee_gem_lv",
        "projectile_gem_lv",
    )

    pure_phys = {
        "inc_phys": 0.002,
        "inc_attack": 0.002,
        "inc_ele": 0.0,
        "pdps": 0.002,
        "edps": 0.0,
    }
    proj_phys = gs._project_stat_weights(pure_phys)
    assert proj_phys.get("edps", 0.0) == 0.0
    assert proj_phys.get("inc_ele_attack_dmg", 0.0) == 0.0
    assert proj_phys["pdps"] == pytest.approx(0.002)
    assert proj_phys["inc_attack_dmg"] == pytest.approx(0.002)

    ctx_phys = gs._build_scorer_ctx(proj_phys)
    assert ctx_phys.w_flat_phys_fb == pytest.approx(0.5 * 0.002)
    assert ctx_phys.w_flat_ele_fb == 0.0

    # Symmetric check: pure-Ele weights must not leak w_flat_phys_fb through w_dps.
    pure_ele = {
        "inc_phys": 0.0,
        "inc_attack": 0.002,
        "inc_ele": 0.002,
        "pdps": 0.0,
        "edps": 0.002,
    }
    proj_ele = gs._project_stat_weights(pure_ele)
    ctx_ele = gs._build_scorer_ctx(proj_ele)
    assert ctx_ele.w_flat_ele_fb == pytest.approx(0.5 * 0.002)
    assert ctx_ele.w_flat_phys_fb == 0.0


def test_ehp_shadow_unit_normalization_and_dps_attenuation() -> None:
    """constraint_shadows['ehp'] applies unit-aware scales and is attenuated in focus_mode='dps'."""
    ehp_val = 0.5
    bal = gs._effective_weights({}, {"ehp": ehp_val}, "balanced")
    for k in ("flat_life", "flat_es", "global_flat_es"):
        assert bal[k] == pytest.approx(ehp_val * 0.002)
    for k in ("flat_ev", "global_flat_ev", "flat_ar", "global_flat_ar"):
        assert bal[k] == pytest.approx(ehp_val * 0.0005)
    for k in ("inc_life", "inc_es", "inc_evasion", "inc_armour"):
        assert bal[k] == pytest.approx(ehp_val * 0.008)

    # In focus_mode="dps", ehp shadow is attenuated by 0.10 before projection.
    dps_w = gs._effective_weights({"pdps": 0.005}, {"ehp": ehp_val}, "dps")
    assert "ehp" in gs._DPS_SHADOW_ATTENUATE_KEYS
    assert dps_w["flat_life"] == pytest.approx(ehp_val * 0.10 * 0.002)
    assert dps_w["flat_ev"] == pytest.approx(ehp_val * 0.10 * 0.0005)
    assert dps_w["inc_life"] == pytest.approx(ehp_val * 0.10 * 0.008)
    assert dps_w["pdps"] > dps_w["flat_life"] * 5.0

    # In focus_mode="rarity", normalized ehp shadow must not swamp item_rarity scoring.
    rar_w = gs._effective_weights({}, {"ehp": ehp_val}, "rarity")
    assert rar_w["item_rarity"] == pytest.approx(0.06 * 2.5)
    # Typical T1 rarity roll (~25%) vs T1 flat life roll (~100).
    assert 25.0 * rar_w["item_rarity"] > 100.0 * rar_w["flat_life"]


def test_pareto_rares_with_special_mods_chayula_dagger_chase_speed() -> None:
    """synthesize_pareto_rares_for_slot(..., include_special_mods=True) on 10 Amulet bases is fast and valid."""
    repo_root = Path(__file__).resolve().parents[1]
    res_path = repo_root / "builds" / "chayula_dagger_en" / "chayula_dagger_unified_results.json"
    ubr = opt.UnifiedBuildResults.load_json(res_path)
    st = ubr.stage("chase").state
    res = sim.evaluate_build_state(st)
    sw, sh = opt._compute_gear_stat_weights_and_shadows(st, res, st.stage)

    bases = [b for b in cat.all_base_items().values() if b.item_class == "Amulets" and b.req_lv <= st.stage.char_lv][
        :10
    ]
    assert len(bases) == 10

    t0 = time.perf_counter()
    out = gs.synthesize_pareto_rares_for_slot(
        "Amulet1",
        bases,
        st.stage,
        sw,
        constraint_shadows=sh,
        include_special_mods=True,
    )
    elapsed = time.perf_counter() - t0
    print(f"synthesize_pareto_rares_for_slot (10 Amulet bases, include_special_mods=True): {elapsed:.3f}s")

    assert elapsed < 2.5, f"Expected < 2.5s, got {elapsed:.3f}s"
    assert len(out) > 0
    for item, cost_div in out:
        assert item.slot == "Amulet1"
        assert item.rarity == "Rare"
        assert cost_div >= 0.0
