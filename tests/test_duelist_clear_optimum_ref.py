"""Duelist Late/Chase `DamageOptimumRef` honesty: pure-Clear probes, Cyclone polish, and saved 75% floors."""

from __future__ import annotations

import copy
import json
from functools import cache

import pytest

from sebbuild_poe2.core import paths as P
from sebbuild_poe2.maa_sword import optimizer as opt

PURE_CLEAR_BAR = ["Close Combat II", "Rageforged II", "Momentum", "Burgeon II", "Rage III"]
# Codex R2: Deep Trance (40166) + Prism of Belief (+3 Cyclone) + PURE_CLEAR_BAR on the shipped Chase kit
# (updated for fair chronological Eviscerate/Cyclone clear + <= 9 Skill Gem Slots + honest sparse walking & no empty-air hits).
CHASE_DT_PRISM_CLEAR_DPS = 800_000.0
# Fair chronological Eviscerate/Cyclone clear + hard <= 9 Skill Gem Slots + strict WS1/WS2 mastery isolation:
LATE_R3_WS1_CLEAR_DPS = 400_000.0
CHASE_R3_WS1_CLEAR_DPS = 850_000.0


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
    row_cyc = copy.deepcopy(row)
    row_cyc["clear_skill_mode"] = "cyclone"
    row_cyc["anoint_name"] = "Honed Blade"
    row_cyc["use_slicing_winds"] = False
    row_cyc.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
        {"use_slicing_winds": False, "map_stance_mode": "blood", "map_charge_route": "rd_kill"}
    )
    row_cyc["spirit_preset"] = "hob_wb_vit2"
    prism_sock = next(j["socket_nid"] for j in row_cyc["jewel_summary"]["jewels"] if j["family"] == "prism_of_belief")
    variants = dict(opt._pure_clear_probe_variants("chase", row_cyc))
    kw = variants[f"cc2_rf2_mom_b2_r3|anoint=Deep Trance|prism_cyc@{prism_sock}"]
    assert kw["ss_override"] == {"Cyclone": PURE_CLEAR_BAR}
    assert kw["anoint_override"] == "Deep Trance"
    assert kw["prism_cyclone"] == (prism_sock, 3)

    payload = opt._make_fc_variant_payload(row_cyc, **kw, drop_travel=True)
    # Deep Trance swaps off Chase's Beef (+25 STR) anoint; give the synthetic Cyclone probe +All Attributes on amulet
    # if needed so WS1 attributes stay legal without mutating shipped Chase's passive tree.
    payload["gear_spec"] = {
        **payload["gear_spec"],
        "body_mode": "cloak_of_flame",
        "amulet_mode": "rare_melee_spirit_attr",
        "special_variants": (),
    }
    _idx, res, ledger, err = opt._worker_maa_fun_comfort_eval((0, "chase", payload))
    assert res is not None, err
    assert opt._is_maa_fc_hard_ok("chase", res, ledger, use_search_margin=False)
    assert res["anoint_node"] == "40166"
    assert any(
        j["family"] == "prism_of_belief" and j["skill_name"] == "Cyclone" and j["level_bonus"] == 3
        for j in res["jewel_summary"]["jewels"]
    )
    probe_clr = float(res["clearing"]["clear_dps"])
    assert probe_clr > 0.0

    ref = row["search_evidence"]["damage_optimum_ref"]
    assert ref["opt_clear"] >= probe_clr
    assert row["clearing"]["clear_dps"] >= 0.75 * max(ref["opt_clear"], CHASE_DT_PRISM_CLEAR_DPS)


def test_pure_clear_probes_are_category_legal_and_swap_prism_into_rare_sockets() -> None:
    row = _row("late")
    row["clear_skill_mode"] = "cyclone"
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
    row = _row("mid")
    start_bar = ["Magnified Area II", "Efficiency I", "Close Combat I", "Rage III"]
    row["searched_supports"] = {**row["searched_supports"], "Cyclone": list(start_bar)}
    row["cyc_supports"] = list(start_bar)
    out = opt.refine_cyclone_mobility_slot("mid", row)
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


@pytest.mark.parametrize(
    ("tier", "min_opt_clear"),
    [
        ("late", LATE_R3_WS1_CLEAR_DPS),
        ("chase", CHASE_R3_WS1_CLEAR_DPS),
    ],
)
def test_saved_late_chase_refs_and_floors_cover_r3_ws1_emerald_clear_builds(tier: str, min_opt_clear: float) -> None:
    row = _row(tier)
    se = row["search_evidence"]
    ref = se["damage_optimum_ref"]
    thr = float(ref["threshold_frac"])
    assert thr == pytest.approx(0.75)
    assert float(ref["opt_clear"]) >= min_opt_clear
    assert float(row["clearing"]["clear_dps"]) >= thr * max(float(ref["opt_clear"]), min_opt_clear)
    assert float(row["offense"]["std"]["eff_dps_32m"]) >= thr * float(ref["opt_boss_std"])
    assert float(row["offense"]["exp"]["eff_dps_32m"]) >= thr * float(ref["opt_boss_exp"])
    assert se["fun_comfort_breakdown"]["criteria_met_count"] >= 5
    assert se["whole_build_cost_ledger"]["within_known_budget_gate"]
    ascent = se["ws1_clear_ascent"]
    assert ascent["rounds"] >= 0
    assert max(float(ascent["trajectory"][-1]["clear_dps"]), float(ref["opt_clear"])) >= min_opt_clear


def test_clear_gear_variants_and_drop_travel_ws1_ehp_estimate() -> None:
    late_row = _row("late")
    # Explicitly verify the `no_sa` drop-Shock-and-Awe variant when Shock and Awe is enabled on Late.
    late_row_sa = copy.deepcopy(late_row)
    late_row_sa.setdefault("manual_actions", {}).setdefault("rotation_flags", {})["use_shock_and_awe"] = True
    if isinstance(late_row_sa.get("gear_spec"), dict):
        late_row_sa["gear_spec"]["weapon_runes"] = "iron_iron"
    late_vars = dict(opt._clear_gear_variants("late", late_row_sa))
    assert "rune=saqawal_iron|no_sa|em_as_cd" in late_vars
    em_late = late_vars["rune=saqawal_iron|no_sa|em_as_cd"]["jewel_override"]
    assert all(j["base_type"] == "Emerald" for j in em_late.values())
    assert all(
        {(m["stat_key"], m["value"]) for m in j["mods"]} == {("inc_as", 3.0), ("inc_crit_dmg", 16.0)}
        for j in em_late.values()
    )

    chase_row = _row("chase")
    # Ensure a standard_rare socket exists when testing offensive Emerald generation (winner may use 2 unique jewels).
    if not any(j.get("family") == "standard_rare" for j in (chase_row.get("jewel_summary") or {}).get("jewels", ())):
        chase_row = copy.deepcopy(chase_row)
        chase_row.setdefault("jewel_summary", {}).setdefault("jewels", []).append(
            {"family": "standard_rare", "socket_nid": "19598", "base_type": "Ruby", "mods": []}
        )
    chase_vars = dict(opt._clear_gear_variants("chase", chase_row))
    assert "em_atk_as_cd" in chase_vars
    em_chase = chase_vars["em_atk_as_cd"]["jewel_override"]
    assert all(
        {(m["stat_key"], m["value"]) for m in j["mods"]}
        == {("inc_attack", 11.0), ("inc_as", 3.0), ("inc_crit_dmg", 16.0)}
        for j in em_chase.values()
    )

    # Regression: drop_travel=True variants (e.g. Late War Banner boss reference) must not fail Set I mirror EHP.
    wb_payload = opt._make_fc_variant_payload(
        late_row,
        clear_skill_mode="cyclone",
        sp_pre="hob_wb_vit1",
        opt_override={"use_slicing_winds": False},
        ss_override={"War Banner": ["Daresso's Passion", "Prolonged Duration II"]},
        drop_travel=True,
    )
    _idx, res, ledger, err = opt._worker_maa_fun_comfort_eval((0, "late", wb_payload))
    assert res is not None, err
    ws1_sel, ws1_ref = res.pop("_ws1_ehp_search_est")
    assert opt.meets_pob_ehp_threshold("late", ws1_ref)
    assert opt.meets_pob_ehp_threshold("late", ws1_sel)
    assert opt._is_maa_fc_hard_ok("late", res, ledger, use_search_margin=False)


@pytest.mark.parametrize("tier", ["late", "chase"])
def test_clear_ref_covers_9slot_ws3_greentusk_no_icry_eviscerate_challenger(tier: str) -> None:
    """PR #83 R2: Clear ref must include 9-slot ws3_greentusk + use_icry=False (keeping Rending Dash!) + EV 5L + em_as_cd."""
    row = _row(tier)
    ev_pc_bar = ["Heavy Swing", "Close Combat II", "Brutality II", "Perpetual Charge", "Rage III"]
    jewel_ov = None
    if tier == "late":
        em_vars = dict(opt._clear_gear_variants("late", row))
        jewel_ov = em_vars.get("em_as_cd", {}).get("jewel_override")
    p_chal = opt._make_fc_variant_payload(
        row,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        sp_pre="hob_berserk_vit2",
        anoint_override="Stylebender" if tier == "chase" else None,
        gs_override={"use_ws3_greentusk": True, "ring2_mode": "rare"},
        rot_override={"use_icry": False, "use_rending_dash": True, "map_charge_route": "rd_kill"},
        opt_override={"use_blood_rage": False},
        ss_override={"Eviscerate": ev_pc_bar},
        jewel_override=jewel_ov,
        clear_benchmark=True,
        fit_skill_slots=True,
        drop_travel=True,
    )
    _idx, res, ledger, err = opt._worker_maa_fun_comfort_eval((0, tier, p_chal))
    assert res is not None, err
    assert opt._is_maa_fc_hard_ok(tier, res, ledger, use_search_margin=False), (
        f"{tier} 9-slot ws3_greentusk+no_icry Clear challenger failed hard_ok"
    )
    assert res["skill_gem_slots"]["used"] <= 9 and res["skill_gem_slots"]["legal"] is True
    assert "Rending Dash" in res["skill_gem_slots"]["socketed"]
    chal_clr = float(res["clearing"]["clear_dps"])
    ref = row["search_evidence"]["damage_optimum_ref"]
    assert float(ref["opt_clear"]) >= chal_clr - 1.0, (
        f"{tier} opt_clear ({ref['opt_clear']:,.0f}) missed 9-slot ws3_gt+no_icry challenger ({chal_clr:,.0f})"
    )
    assert float(row["clearing"]["clear_dps"]) >= 0.75 * max(float(ref["opt_clear"]), chal_clr), (
        f"{tier} winner clear ({row['clearing']['clear_dps']:,.0f}) < 75% of 9-slot challenger ({chal_clr:,.0f})"
    )


def test_chase_clear_ref_covers_10slot_unset_ring_ws3_greentusk_stylebender_challenger() -> None:
    """PR #83 R3: Chase Clear ref must include 10-slot Unset Ring + Blood Rage + ws3_greentusk + Stylebender + RF2."""
    row = _row("chase")
    ev_rfbr_bar = ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Rage III"]
    p_chal = opt._make_fc_variant_payload(
        row,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        sp_pre="hob_berserk_vit2",
        gs_override={
            "body_mode": "cloak_of_flame",
            "ring2_mode": "unset_ring",
            "use_ws3_greentusk": True,
            "gloves_rune": "Perfect Body Rune",
        },
        rot_override={"use_icry": False, "use_rending_dash": True, "map_charge_route": "rd_kill"},
        opt_override={"use_blood_rage": True},
        ss_override={"Eviscerate": ev_rfbr_bar, "Blood Rage": []},
        anoint_override="Stylebender",
        clear_benchmark=True,
        fit_skill_slots=True,
        drop_travel=True,
    )
    _idx, res, ledger, err = opt._worker_maa_fun_comfort_eval((0, "chase", p_chal))
    assert res is not None, err
    assert opt._is_maa_fc_hard_ok("chase", res, ledger, use_search_margin=False), (
        "chase 10-slot Unset Ring + ws3_greentusk + Stylebender Clear challenger failed hard_ok"
    )
    assert 9 <= res["skill_gem_slots"]["used"] <= 10 and res["skill_gem_slots"]["max"] == 10
    assert res["skill_gem_slots"]["legal"] is True
    assert "Rending Dash" in res["skill_gem_slots"]["socketed"]
    assert "Blood Rage" in res["skill_gem_slots"]["socketed"]
    chal_clr = float(res["clearing"]["clear_dps"])
    ref = row["search_evidence"]["damage_optimum_ref"]
    assert float(ref["opt_clear"]) >= chal_clr - 1.0, (
        f"chase opt_clear ({ref['opt_clear']:,.0f}) missed 10-slot Unset Ring + Stylebender challenger ({chal_clr:,.0f})"
    )
    assert float(row["clearing"]["clear_dps"]) >= 0.75 * max(float(ref["opt_clear"]), chal_clr), (
        f"chase winner clear ({row['clearing']['clear_dps']:,.0f}) < 75% of 10-slot challenger ({chal_clr:,.0f})"
    )


def test_chase_clear_ref_covers_10slot_greentusk_heft_rd_rage3_shatter_palm_challenger() -> None:
    """PR #87 R3: Chase Clear ref must cover 10-slot Greentusk + Shatter Palm + Eviscerate(Heft) + RD(Rage III)."""
    row = _row("chase")
    p_chal = opt._make_fc_variant_payload(
        row,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        sp_pre="hob_berserk_vit2",
        gs_override={
            "body_mode": "cloak_of_flame",
            "ring2_mode": "unset_ring",
            "use_ws3_greentusk": True,
            "gloves_rune": "Perfect Body Rune",
        },
        rot_override={"use_icry": False, "use_rending_dash": True, "map_charge_route": "rd_kill"},
        opt_override={"use_blood_rage": True},
        ss_override={
            "Eviscerate": ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Heft"],
            "Rending Dash": ["Rapid Attacks II", "Momentum", "Rage III", "Heft", "Close Combat II"],
            "Blood Rage": [],
        },
        anoint_override="Shatter Palm",
        clear_benchmark=True,
        fit_skill_slots=True,
        drop_travel=True,
    )
    _idx, res, ledger, err = opt._worker_maa_fun_comfort_eval((0, "chase", p_chal))
    assert res is not None, err
    assert opt._is_maa_fc_hard_ok("chase", res, ledger, use_search_margin=False), (
        "chase 10-slot Greentusk + Shatter Palm + Heft/RD-Rage3 Clear challenger failed hard_ok"
    )
    assert 9 <= res["skill_gem_slots"]["used"] <= 10 and res["skill_gem_slots"]["legal"] is True
    chal_clr = float(res["clearing"]["clear_dps"])
    ref = row["search_evidence"]["damage_optimum_ref"]
    assert float(ref["opt_clear"]) >= chal_clr - 1.0, (
        f"chase opt_clear ({ref['opt_clear']:,.0f}) missed 10-slot Heft+RD-Rage3 challenger ({chal_clr:,.0f})"
    )
    assert float(row["clearing"]["clear_dps"]) >= 0.75 * max(float(ref["opt_clear"]), chal_clr), (
        f"chase winner clear ({row['clearing']['clear_dps']:,.0f}) < 75% of 10-slot Heft+RD-Rage3 challenger ({chal_clr:,.0f})"
    )
