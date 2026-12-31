"""Bit-exact parity and speedup tests for ``skills_ws_resolution_sig`` and ``evaluate_support_swap_delta``."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim

REPO_ROOT = Path(__file__).resolve().parents[1]
MAA_JSON = REPO_ROOT / "builds" / "maa_sword_zh_tw" / "maa_sword_unified_results.json"
CHAYULA_JSON = REPO_ROOT / "builds" / "chayula_dagger_en" / "chayula_dagger_unified_results.json"


def _assert_parity(r_delta: sim.SimResult, r_full: sim.SimResult, label: str) -> None:
    assert r_delta.legal == r_full.legal, f"{label}: legal {r_delta.legal} != {r_full.legal}"
    assert r_delta.violations == r_full.violations, (
        f"{label}: violations mismatch:\n  delta={r_delta.violations}\n  full ={r_full.violations}"
    )
    assert abs(r_delta.objective - r_full.objective) <= 1e-12, (
        f"{label}: objective {r_delta.objective:.15f} != {r_full.objective:.15f} "
        f"(diff={abs(r_delta.objective - r_full.objective):.3e})"
    )
    assert abs(r_delta.boss.dps - r_full.boss.dps) <= 1e-9, f"{label}: boss.dps {r_delta.boss.dps} != {r_full.boss.dps}"
    assert abs(r_delta.clear.dps - r_full.clear.dps) <= 1e-9, (
        f"{label}: clear.dps {r_delta.clear.dps} != {r_full.clear.dps}"
    )
    assert abs(r_delta.expedition.dps - r_full.expedition.dps) <= 1e-9, (
        f"{label}: expedition.dps {r_delta.expedition.dps} != {r_full.expedition.dps}"
    )


def _swap_skill_supports(
    skills: tuple[sim.EquippedSkill, ...], idx: int, new_sups: tuple[str, ...]
) -> tuple[sim.EquippedSkill, ...]:
    lst = list(skills)
    lst[idx] = replace(lst[idx], supports=new_sups)
    return tuple(lst)


def _replace_ordinary_support(supports: tuple[str, ...], replacement: str) -> tuple[str, ...]:
    idx = next((i for i, sn in enumerate(supports) if not sim._support_affects_ws_resolution(sn)), len(supports) - 1)
    return (*supports[:idx], replacement, *supports[idx + 1 :])


def _pick_support_pool(max_count: int = 80) -> list[str]:
    all_sups = cat._support_catalog()
    ordinary = [
        k for k, v in sorted(all_sups.items()) if not sim._support_affects_ws_resolution(k) and not v.is_lineage
    ]
    lineage = [k for k, v in sorted(all_sups.items()) if not sim._support_affects_ws_resolution(k) and v.is_lineage]
    # Interleave ordinary supports with representative lineage supports.
    out = ordinary[: max_count - 15] + lineage[:15]
    return out


def test_support_affects_ws_resolution_and_sig() -> None:
    if not MAA_JSON.is_file():
        pytest.skip("maa_sword_unified_results.json not found")
    st = opt.UnifiedBuildResults.load_json(MAA_JSON).stages[9].state
    base_sig = sim.skills_ws_resolution_sig(st.skills)

    # Unknown support must fail closed to True.
    assert sim._support_affects_ws_resolution("__NonexistentSupport__") is True

    # Sensitive supports must return True.
    for sn in (
        "Power Charge On Crit",
        "Charge Profusion I",
        "Charge Profusion II",
        "Atziri's Allure",
        "Seraph's Heart",
        "Zerphi's Infamy",
        "Rageforged I",
        "Overabundance III",
        "Electrocute",
        "Pin",
        "Meginord's Pride",
        "Overamplification",
        "Her Declaration",
        "Oisin's Oath",
        "Innocence's Ambition",
        "Darktongue's Reproach",
        "Ixchel's Torment",
        "Rage I",
    ):
        assert sim._support_affects_ws_resolution(sn) is True, f"Expected sensitive: {sn}"

    # Ordinary supports on WS-isolated active skill leave signature unchanged.
    wc_idx = next(i for i, eq in enumerate(st.skills) if eq.name == "Worldcutter")
    for ord_sn in ("Heavy Swing", "Brutality II", "Heft", "Martial Tempo"):
        if ord_sn in cat._support_catalog() and not sim._support_affects_ws_resolution(ord_sn):
            new_sups = _replace_ordinary_support(st.skills[wc_idx].supports, ord_sn)
            assert sim.skills_ws_resolution_sig(_swap_skill_supports(st.skills, wc_idx, new_sups)) == base_sig

    # Adding a sensitive support on an active skill changes signature.
    for sens_sn in ("Overabundance III", "Rageforged I", "Power Charge On Crit", "Atziri's Allure"):
        new_sups = (*st.skills[wc_idx].supports[:-1], sens_sn)
        assert sim.skills_ws_resolution_sig(_swap_skill_supports(st.skills, wc_idx, new_sups)) != base_sig

    # Changing supports on a banner/warcry/travel-with-ChargeProfusion changes signature.
    wb_idx = next(i for i, eq in enumerate(st.skills) if eq.name == "War Banner")
    wb_new = _swap_skill_supports(st.skills, wb_idx, (*st.skills[wb_idx].supports[:-1], "Heavy Swing"))
    assert sim.skills_ws_resolution_sig(wb_new) != base_sig


def test_support_swap_delta_fast_path_skips_unaffected_work() -> None:
    if not MAA_JSON.is_file():
        pytest.skip("maa_sword_unified_results.json not found")
    st = opt.UnifiedBuildResults.load_json(MAA_JSON).stages[9].state
    ctx = sim.prepare_passive_eval_context(st)
    assert ctx.base_result.legal

    wc_idx = next(i for i, eq in enumerate(st.skills) if eq.name == "Worldcutter")
    ev_idx = next(i for i, eq in enumerate(st.skills) if eq.name == "Eviscerate")

    ws2_swap = _swap_skill_supports(
        st.skills, wc_idx, _replace_ordinary_support(st.skills[wc_idx].supports, "Heavy Swing")
    )
    ws1_swap = _swap_skill_supports(
        st.skills, ev_idx, _replace_ordinary_support(st.skills[ev_idx].supports, "Execute II")
    )

    orig_tl = sim.simulate_timeline
    orig_rws = sim.resolve_character_stats
    seen_tl: list[str] = []
    rws_calls = 0

    def _spy_tl(state, stats, context, *, ws3_stats=None):
        seen_tl.append(context)
        return orig_tl(state, stats, context, ws3_stats=ws3_stats)

    def _spy_rws(*args, **kwargs):
        nonlocal rws_calls
        rws_calls += 1
        return orig_rws(*args, **kwargs)

    with (
        patch.object(sim, "simulate_timeline", side_effect=_spy_tl),
        patch.object(sim, "resolve_character_stats", side_effect=_spy_rws),
    ):
        r_ws2 = sim.evaluate_support_swap_delta(ctx, ws2_swap)
        assert seen_tl == ["boss"], f"WS2-only swap should only simulate boss, got {seen_tl}"
        assert rws_calls == 0

        seen_tl.clear()
        r_ws1 = sim.evaluate_support_swap_delta(ctx, ws1_swap)
        assert seen_tl == ["clear", "expedition"], f"WS1-only swap should only simulate clear+expedition, got {seen_tl}"
        assert rws_calls == 0

    _assert_parity(r_ws2, sim.evaluate_build_state(replace(st, skills=ws2_swap)), "spy_ws2")
    _assert_parity(r_ws1, sim.evaluate_build_state(replace(st, skills=ws1_swap)), "spy_ws1")


def test_support_swap_delta_parity_150_plus_and_speedup() -> None:
    if not MAA_JSON.is_file() or not CHAYULA_JSON.is_file():
        pytest.skip("Saved build JSONs not found")

    sup_pool = _pick_support_pool(80)
    all_sups = cat._support_catalog()
    # Special edge-case supports: lineage conflicts, tier mismatch, mana-tight, attr-heavy, fallback triggers.
    combo_sups = [k for k, v in sorted(all_sups.items()) if v.combo_cost > 0][:3]
    limit_sups = [k for k, v in sorted(all_sups.items()) if v.requires_limit_skill][:3]
    lineage_sups = [k for k, v in sorted(all_sups.items()) if v.is_lineage and v.limit_global][:6]
    high_attr_sups = [
        k
        for k, v in sorted(all_sups.items())
        if not sim._support_affects_ws_resolution(k) and (v.cost_mult or 1.0) >= 1.3
    ][:8]
    fallback_sups = [
        "Overabundance III",
        "Rageforged I",
        "Power Charge On Crit",
        "Atziri's Allure",
        "Seraph's Heart",
        "Zerphi's Infamy",
        "Electrocute",
        "Pin",
        *combo_sups,
        *limit_sups,
    ]
    fallback_sups = [s for s in fallback_sups if s in all_sups]

    # Build test suite: MAA S9, Chayula S9 (with Jagged Edge -> fallback), and Chayula S9 without Jagged Edge (fast path).
    maa_st = opt.UnifiedBuildResults.load_json(MAA_JSON).stages[9].state
    chay_st_raw = opt.UnifiedBuildResults.load_json(CHAYULA_JSON).stages[9].state
    chay_skills_no_je = tuple(
        replace(eq, enabled=False) if eq.name == "Jagged Edge" else eq for eq in chay_st_raw.skills
    )
    chay_st_no_je = replace(chay_st_raw, skills=chay_skills_no_je)

    total_tested = 0
    max_obj_err = 0.0
    max_dps_err = 0.0
    ws_isolated_pairs: list[tuple[sim.EvalBaseContext, tuple[sim.EquippedSkill, ...]]] = []

    def _check(
        ctx: sim.EvalBaseContext, new_skills: tuple[sim.EquippedSkill, ...], label: str, timed: bool = False
    ) -> None:
        nonlocal total_tested, max_obj_err, max_dps_err
        r_d = sim.evaluate_support_swap_delta(ctx, new_skills)
        r_f = sim.evaluate_build_state(replace(ctx.base_state, skills=new_skills))
        _assert_parity(r_d, r_f, label)
        max_obj_err = max(max_obj_err, abs(r_d.objective - r_f.objective))
        max_dps_err = max(
            max_dps_err,
            abs(r_d.boss.dps - r_f.boss.dps),
            abs(r_d.clear.dps - r_f.clear.dps),
            abs(r_d.expedition.dps - r_f.expedition.dps),
        )
        total_tested += 1
        if timed:
            ws_isolated_pairs.append((ctx, new_skills))

    # --- 1. MAA S9 ---
    maa_ctx = sim.prepare_passive_eval_context(maa_st)
    assert maa_ctx.base_result.legal
    wc_idx = next(i for i, eq in enumerate(maa_st.skills) if eq.name == "Worldcutter")
    ev_idx = next(i for i, eq in enumerate(maa_st.skills) if eq.name == "Eviscerate")
    rd_idx = next(i for i, eq in enumerate(maa_st.skills) if eq.name == "Rending Dash")

    # No-op check
    _check(maa_ctx, maa_st.skills, "maa_noop")

    # Single swaps on WS2 (Worldcutter) across ordinary + lineage + high-cost + fallback supports
    for k, sn in enumerate(sup_pool[:35] + high_attr_sups + lineage_sups + fallback_sups):
        new_sups = (*maa_st.skills[wc_idx].supports[:-1], sn)
        _check(maa_ctx, _swap_skill_supports(maa_st.skills, wc_idx, new_sups), f"maa_wc_{sn}", timed=(k < 18))

    # Single swaps on WS1 (Eviscerate)
    for k, sn in enumerate(sup_pool[20:45] + high_attr_sups[:4] + lineage_sups[:3]):
        new_sups = (*maa_st.skills[ev_idx].supports[:-1], sn)
        _check(maa_ctx, _swap_skill_supports(maa_st.skills, ev_idx, new_sups), f"maa_ev_{sn}", timed=(k < 12))

    # Duplicate Limit-1 Lineage conflict across WS1 & WS2
    if lineage_sups:
        lin_sn = lineage_sups[0]
        dup_sk = _swap_skill_supports(maa_st.skills, wc_idx, (*maa_st.skills[wc_idx].supports[:-1], lin_sn))
        dup_sk = _swap_skill_supports(dup_sk, ev_idx, (*dup_sk[ev_idx].supports[:-1], lin_sn))
        _check(maa_ctx, dup_sk, f"maa_dup_lineage_{lin_sn}")

    # Cross-skill 2-swaps (WS1 + WS2 changed together)
    for sn1, sn2 in zip(sup_pool[:12], sup_pool[12:24]):
        sk2 = _swap_skill_supports(maa_st.skills, wc_idx, (*maa_st.skills[wc_idx].supports[:-1], sn1))
        sk2 = _swap_skill_supports(sk2, ev_idx, (*sk2[ev_idx].supports[:-1], sn2))
        _check(maa_ctx, sk2, f"maa_2swap_{sn1}_{sn2}")

    # Shared WS[1,2] skill swap (Rending Dash)
    for sn in sup_pool[:8]:
        new_sups = (*maa_st.skills[rd_idx].supports[:-1], sn)
        _check(maa_ctx, _swap_skill_supports(maa_st.skills, rd_idx, new_sups), f"maa_rd_{sn}")

    # Non-support change (gem_lv) must fall back cleanly
    lv_sk = list(maa_st.skills)
    lv_sk[wc_idx] = replace(lv_sk[wc_idx], gem_lv=19)
    _check(maa_ctx, tuple(lv_sk), "maa_gem_lv_fallback")

    # Early-tier MAA stage checks lineage tier mismatch
    maa_early_st = opt.UnifiedBuildResults.load_json(MAA_JSON).stages[7].state
    maa_early_ctx = sim.prepare_passive_eval_context(maa_early_st)
    if maa_early_ctx.base_result.legal and lineage_sups:
        ewc_idx = next(i for i, eq in enumerate(maa_early_st.skills) if eq.weapon_sets == frozenset({2}))
        for lin_sn in lineage_sups[:3]:
            new_sups = (*maa_early_st.skills[ewc_idx].supports[:-1], lin_sn)
            _check(maa_early_ctx, _swap_skill_supports(maa_early_st.skills, ewc_idx, new_sups), f"maa_s7_lin_{lin_sn}")

    # --- 2. Chayula S9 (with Jagged Edge -> fast path MUST engage on other skills!) ---
    chay_ctx_raw = sim.prepare_passive_eval_context(chay_st_raw)
    assert chay_ctx_raw.base_result.legal
    sa_idx = next(i for i, eq in enumerate(chay_st_raw.skills) if eq.name == "Shadow Assault")
    bn_idx = next(i for i, eq in enumerate(chay_st_raw.skills) if eq.name == "Blade of Night")
    je_ord_swap = _swap_skill_supports(
        chay_st_raw.skills, sa_idx, _replace_ordinary_support(chay_st_raw.skills[sa_idx].supports, "Heavy Swing")
    )
    with patch.object(sim, "resolve_character_stats", wraps=sim.resolve_character_stats) as rws_spy:
        r_je_d = sim.evaluate_support_swap_delta(chay_ctx_raw, je_ord_swap)
        assert rws_spy.call_count == 0, (
            f"Expected fast path with Jagged Edge enabled on bar, got {rws_spy.call_count} resolve_character_stats calls"
        )
    _assert_parity(r_je_d, sim.evaluate_build_state(replace(chay_st_raw, skills=je_ord_swap)), "chay_je_fast_spy")
    # Remove any Impale support if present on Shadow Assault / Blade of Night to test Jagged Edge legality check.
    impale_removed = tuple(
        replace(
            eq,
            supports=tuple(
                s
                for s in eq.supports
                if cat.get_support_effect(s).impales_on_hit == 0
                and cat.get_support_effect(s).impaling_blade_impales == 0
            ),
        )
        if eq.name in ("Shadow Assault", "Blade of Night")
        else eq
        for eq in chay_st_raw.skills
    )
    if impale_removed != chay_st_raw.skills:
        _check(chay_ctx_raw, impale_removed, "chay_je_impale_removed")
    for sn in sup_pool[:10]:
        _check(
            chay_ctx_raw,
            _swap_skill_supports(chay_st_raw.skills, sa_idx, (*chay_st_raw.skills[sa_idx].supports[:-1], sn)),
            f"chay_je_sa_{sn}",
        )

    # --- 3. Chayula S9 without Jagged Edge (fast path active on Chayula!) ---
    chay_ctx = sim.prepare_passive_eval_context(chay_st_no_je)
    assert chay_ctx.base_result.legal
    for k, sn in enumerate(sup_pool[:25] + high_attr_sups[:4] + lineage_sups[:4] + fallback_sups[:6]):
        _check(
            chay_ctx,
            _swap_skill_supports(
                chay_st_no_je.skills, sa_idx, _replace_ordinary_support(chay_st_no_je.skills[sa_idx].supports, sn)
            ),
            f"chay_fast_sa_{sn}",
            timed=(k < 15),
        )
    for k, sn in enumerate(sup_pool[15:35] + high_attr_sups[:4]):
        _check(
            chay_ctx,
            _swap_skill_supports(
                chay_st_no_je.skills, bn_idx, _replace_ordinary_support(chay_st_no_je.skills[bn_idx].supports, sn)
            ),
            f"chay_fast_bn_{sn}",
            timed=(k < 10),
        )
    # Remove self-curse Overabundance III from Shadow Assault (must fall back!)
    sa_no_sc = tuple(s for s in chay_st_no_je.skills[sa_idx].supports if s != "Overabundance III") + ("Heavy Swing",)
    _check(
        chay_ctx,
        _swap_skill_supports(chay_st_no_je.skills, sa_idx, sa_no_sc),
        "chay_remove_self_curse",
    )

    assert total_tested >= 150, f"Expected >=150 tested swaps, got {total_tested}"

    # Measure wall-time speedup on WS-isolated swaps.
    t0 = time.perf_counter()
    for ctx_t, sk_t in ws_isolated_pairs:
        sim.evaluate_build_state(replace(ctx_t.base_state, skills=sk_t))
    t_full = time.perf_counter() - t0

    t0 = time.perf_counter()
    for ctx_t, sk_t in ws_isolated_pairs:
        sim.evaluate_support_swap_delta(ctx_t, sk_t)
    t_delta = time.perf_counter() - t0

    speedup = t_full / max(1e-9, t_delta)
    print(
        f"\n[v23c_support_delta] tested={total_tested} "
        f"max_obj_err={max_obj_err:.3e} max_dps_err={max_dps_err:.3e} "
        f"timed_n={len(ws_isolated_pairs)} full={t_full:.3f}s delta={t_delta:.3f}s speedup={speedup:.2f}x"
    )
    assert speedup > 1.2, f"Expected measurable speedup on WS-isolated swaps, got {speedup:.2f}x"
