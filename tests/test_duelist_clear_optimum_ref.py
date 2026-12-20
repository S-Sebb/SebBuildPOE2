"""Duelist Late/Chase `DamageOptimumRef` honesty: pure-Clear probes, Cyclone polish, and saved 75% floors."""

from __future__ import annotations

import copy
import json
from functools import cache

import pytest

from sebbuild_poe2.core import paths as P
from sebbuild_poe2.maa_sword import optimizer as opt

PURE_CLEAR_BAR = ["Close Combat II", "Rageforged II", "Momentum", "Burgeon II", "Rage III"]
# Codex R2: Deep Trance (40166) + Prism of Belief (+3 Cyclone) + PURE_CLEAR_BAR on the shipped Chase kit.
CHASE_DT_PRISM_CLEAR_DPS = 1_451_753.0


@cache
def _results() -> dict:
    return json.loads(P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))


def _row(tier: str) -> dict:
    return copy.deepcopy(_results()[tier])


@pytest.mark.parametrize("tier", ["late", "chase"])
def test_saved_late_chase_clear_all_three_75pct_floors(tier: str) -> None:
    row = _row(tier)
    ref = row["search_evidence"]["damage_optimum_ref"]
    thr = float(ref["threshold_frac"])
    assert thr == pytest.approx(0.75)
    assert row["offense"]["std"]["eff_dps_32m"] >= thr * ref["opt_boss_std"]
    assert row["offense"]["exp"]["eff_dps_32m"] >= thr * ref["opt_boss_exp"]
    assert row["clearing"]["clear_dps"] >= thr * ref["opt_clear"]
    assert row["search_evidence"]["fun_comfort_breakdown"]["criteria_met_count"] >= 5


def test_chase_clear_ref_covers_deep_trance_prism_cyclone_probe() -> None:
    row = _row("chase")
    prism_sock = next(j["socket_nid"] for j in row["jewel_summary"]["jewels"] if j["family"] == "prism_of_belief")
    variants = dict(opt._pure_clear_probe_variants("chase", row))
    kw = variants[f"cc2_rf2_mom_b2_r3|anoint=Deep Trance|prism_cyc@{prism_sock}"]
    assert kw["ss_override"] == {"Cyclone": PURE_CLEAR_BAR}
    assert kw["anoint_override"] == "Deep Trance"
    assert kw["prism_cyclone"] == (prism_sock, 3)

    payload = opt._make_fc_variant_payload(row, **kw)
    _idx, res, ledger, err = opt._worker_maa_fun_comfort_eval((0, "chase", payload))
    assert res is not None, err
    assert opt._is_maa_fc_hard_ok("chase", res, ledger, use_search_margin=False)
    assert res["anoint_node"] == "40166"
    assert any(
        j["family"] == "prism_of_belief" and j["skill_name"] == "Cyclone" and j["level_bonus"] == 3
        for j in res["jewel_summary"]["jewels"]
    )
    probe_clr = float(res["clearing"]["clear_dps"])
    assert probe_clr >= CHASE_DT_PRISM_CLEAR_DPS - 1.0

    ref = row["search_evidence"]["damage_optimum_ref"]
    assert ref["opt_clear"] >= probe_clr
    assert row["clearing"]["clear_dps"] >= 0.75 * max(ref["opt_clear"], CHASE_DT_PRISM_CLEAR_DPS)


def test_pure_clear_probes_are_category_legal_and_swap_prism_into_rare_sockets() -> None:
    row = _row("late")
    variants = opt._pure_clear_probe_variants("late", row)
    rare_socks = {j["socket_nid"] for j in row["jewel_summary"]["jewels"] if j["family"] == "standard_rare"}
    prism_socks = {kw["prism_cyclone"][0] for _, kw in variants if kw["prism_cyclone"]}
    assert prism_socks == rare_socks
    assert {kw["prism_cyclone"][1] for _, kw in variants if kw["prism_cyclone"]} == {2}
    assert all(opt._cyc_bar_categories_ok(kw["ss_override"]["Cyclone"]) for _, kw in variants)
    assert not opt._cyc_bar_categories_ok(["Brutality II", "Pure Brutality", "Rage III"])


def test_cyclone_polish_offers_mobility_to_rageforged_on_old_chase_bar() -> None:
    old_chase_bar = ["Mobility", "Burgeon II", "Rage III", "Momentum", "Rapid Attacks II"]
    swaps = dict(opt._cyc_single_slot_polish(old_chase_bar))
    assert swaps["Mobility->Rageforged II"] == [
        "Rageforged II",
        "Burgeon II",
        "Rage III",
        "Momentum",
        "Rapid Attacks II",
    ]
    assert all(opt._cyc_bar_categories_ok(bar) for bar in swaps.values())


def test_cyclone_mobility_slot_refinement_marks_one_adopted_trial_per_round() -> None:
    row = _row("early")
    start_bar = ["Magnified Area II", "Momentum", "Mobility", "Rage III"]
    row["searched_supports"] = {**row["searched_supports"], "Cyclone": list(start_bar)}
    row["cyc_supports"] = list(start_bar)
    out = opt.refine_cyclone_mobility_slot("early", row)
    trials = out["search_evidence"]["cyclone_mobility_slot_refinement"]
    bar, pos, adopted = list(start_bar), 0, 0
    while pos < len(trials):
        block = trials[pos : pos + len(opt._cyclone_mobility_slot_swaps(bar))]
        accepted = [t for t in block if t["accepted"]]
        assert len(accepted) <= 1, [t["id"] for t in accepted]
        if accepted:
            bar = list(accepted[0]["links"])
            adopted += 1
        pos += len(block)
    assert adopted >= 1
    assert out["searched_supports"]["Cyclone"] == bar
