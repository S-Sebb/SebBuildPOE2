"""Regression tests for PR #54 review fixes (mixed-base prose, clear recovery, Phase-2 ranking, guards)."""

from __future__ import annotations

import json
import types
from pathlib import Path
from unittest import mock

import pytest

from sebbuild_poe2.invoker import builder as inv_b
from sebbuild_poe2.invoker import optimizer as inv_opt
from sebbuild_poe2.invoker import passive_search as inv_ps
from sebbuild_poe2.maa_sword import optimizer as maa_opt
from sebbuild_poe2.maa_sword import passive_search as maa_ps
from sebbuild_poe2.search import invoker_search as inv_search

REPO_ROOT = Path(__file__).resolve().parents[1]
MAA_RESULTS_PATH = REPO_ROOT / "data" / "results" / "maa_sword_results.json"


def test_invoker_mixed_base_weapon_pair_formatting() -> None:
    assert inv_b._resolve_weapon_bases({"weapon_base": "Hexed Blade", "oh_weapon_base": "Crescent Dagger"}) == (
        "Hexed Blade",
        "Crescent Dagger",
    )
    assert inv_b._resolve_weapon_bases({"weapon_base": "Hexed Blade"}) == ("Hexed Blade", "Hexed Blade")

    assert inv_b._format_weapon_pair("Hexed Blade", "Hexed Blade", with_traits=True) == "Hexed Blades (17.5% base crit)"
    assert inv_b._format_weapon_pair("Hexed Blade", "Hexed Blade", dual_prefix=True) == "Dual Hexed Blades"
    assert inv_b._format_weapon_pair("Hexed Blade", "Crescent Dagger") == "Hexed Blade (MH) + Crescent Dagger (OH)"
    assert (
        inv_b._format_weapon_pair("Hexed Blade", "Crescent Dagger", dual_prefix=True)
        == "Hexed Blade (MH) + Crescent Dagger (OH)"
    )
    assert (
        inv_b._format_weapon_pair("Hexed Blade", "Crescent Dagger", with_traits=True)
        == "Hexed Blade (MH, 17.5% base crit) + Crescent Dagger (OH)"
    )


def test_invoker_chase_stage_prose_and_lunaris_freeze_note_for_offhand_crescent() -> None:
    pack = json.loads((REPO_ROOT / "data" / "results" / "invoker_results.json").read_text(encoding="utf-8"))[
        "v8_2_nested"
    ]
    # Rigwald's Ferocity binds Shadow Assault to Weapon Set II, which is when the guide names the locked pair.
    rig_links = ["Elemental Armament II", "Overabundance II", "Ice Bite II", "Concentrated Area", "Rigwald's Ferocity"]
    chase = dict(
        pack["chase"],
        weapon_base="Hexed Blade",
        oh_weapon_base="Crescent Dagger",
        weapon_style="phys",
        use_belmunds_bane=False,
        supports_list=rig_links,
        sa_supports_override=rig_links,
    )
    desc = inv_b.stage_description(
        10,
        {10: 0},
        res_stage=chase,
        asc_nodes=chase["asc_nodes"],
    )
    assert "Hexed Blade (MH) + Crescent Dagger (OH)" in desc
    assert "Dual Hexed Blades" not in desc

    chase_embitter_freeze = dict(
        chase,
        bon_supports=["Magnified Area II", "Rapid Attacks II", "Momentum", "Embitter", "Freeze"],
        clear_skill_mode="blade_of_night",
    )
    sbar = inv_b.stage_skill_bar(10, res_stage=chase_embitter_freeze)
    sa_note = next(note for sk, _sups, note in sbar if sk == "Shadow Assault")
    bon_note = next(note for sk, _sups, note in sbar if sk == "Blade of Night")
    assert "Hexed Blade (MH, 17.5% base crit) + Crescent Dagger (OH)" in sa_note
    assert "Physical + Cold Hexed Blades" not in sa_note
    assert "Ambush converts physical damage to cold" in bon_note
    assert "Crescent Dagger Lunaris implicit is global" in bon_note


def test_apply_and_require_clear_setup_accept_shadow_assault_and_report_accurately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_rec = {"supports_list": ["Close Combat II"], "utility_supports": {}}
    sa_row = {
        "clear_skill_mode": "shadow_assault",
        "sa_supports": ["Close Combat II", "Concentrated Area"],
        "adapted_suffix": "default",
    }
    applied = inv_opt._apply_clear_candidate(base_rec, "late", sa_row)
    assert applied["clear_skill_mode"] == "shadow_assault"
    assert applied["sa_supports_override"] == ["Close Combat II", "Concentrated Area"]

    with pytest.raises(ValueError, match="unsupported clear skill mode"):
        inv_opt._apply_clear_candidate(base_rec, "late", {**sa_row, "clear_skill_mode": "invalid_skill"})

    with pytest.raises(ValueError, match="expected supported Blade of Night"):
        inv_opt._apply_clear_candidate(base_rec, "late", {**sa_row, "clear_skill_mode": "blade_of_night"})

    monkeypatch.setattr(
        inv_opt,
        "evaluate_stage_clear_architecture_comparison",
        lambda *_a, **_kw: {"best_eligible_overall": sa_row},
    )
    res = inv_opt._require_clear_setup(base_rec, "late", {})
    assert res["clear_skill_mode"] == "shadow_assault"

    monkeypatch.setattr(
        inv_opt,
        "evaluate_stage_clear_architecture_comparison",
        lambda *_a, **_kw: {"best_eligible_overall": None},
    )
    with pytest.raises(ValueError, match=r"Blade of Night or Shadow Assault"):
        inv_opt._require_clear_setup(base_rec, "late", {})


def test_recover_clear_elemental_focus_gating_and_shadow_assault(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_pack = {
        "early": {
            "clear_skill_mode": "blade_of_night",
            "bon_supports": ["Magnified Area II", "Close Combat II", "Elemental Armament II", "Elemental Focus"],
            "herald_mode": "ash",
            "utility_supports": {},
        }
    }
    fake_maps = {7: {}}
    seen_jobs: list[tuple[str, str, tuple[str, ...]]] = []

    monkeypatch.setattr(inv_b, "plan_10stage_travel_maps_for_results", lambda _p: fake_maps)
    monkeypatch.setattr(inv_opt, "_eval_endgame_record_on_tmap", lambda *_a, **_kw: None)
    monkeypatch.setattr(inv_opt, "passes_endgame_acceptance", lambda *_a, **_kw: False)

    def _capture_screen(job):
        _tier, trial, _tmap = job
        seen_jobs.append((trial["clear_skill_mode"], trial["herald_mode"], tuple(trial.get("bon_supports") or ())))

    monkeypatch.setattr(inv_ps, "_screen_links", _capture_screen)

    with pytest.raises(ValueError, match="clear skill and Herald setup"):
        inv_ps.recover_clear(fake_pack, "early", workers=1)

    ef_modes = {mode for csm, mode, sups in seen_jobs if csm == "blade_of_night" and "Elemental Focus" in sups}
    assert ef_modes == {"ash", "blood", "none"}

    sa_modes = {mode for csm, mode, _sups in seen_jobs if csm == "shadow_assault"}
    assert sa_modes == {"ice", "ash", "thunder", "blood", "none"}

    # Incumbent Shadow Assault passing acceptance is retained without screening.
    monkeypatch.setattr(
        inv_opt,
        "_eval_endgame_record_on_tmap",
        lambda *_a, **_kw: {"clear_skill_mode": "shadow_assault", "score": 300.0},
    )
    monkeypatch.setattr(inv_opt, "passes_endgame_acceptance", lambda *_a, **_kw: True)
    retained = inv_ps.recover_clear(fake_pack, "early", workers=1)
    assert retained == {"screened": 0, "retained": True}


def test_maa_phase2_rank_key_matches_phase3_feasibility_before_budget() -> None:
    def _entry(arch: str, rk: tuple[int, int, float], budget_ok: int) -> dict:
        return {"cand": types.SimpleNamespace(arch_id=arch), "rk": rk, "p2_budget_ok": budget_ok}

    infeasible_cheap = _entry("infeasible_cheap", (0, 0, 999.0), 1)
    feasible_over = _entry("feasible_over", (1, 1, 50.0), 0)
    feasible_cheap_low_floor = _entry("feasible_cheap_low_floor", (1, 0, 10.0), 1)
    feasible_cheap_high = _entry("feasible_cheap_high", (1, 1, 20.0), 1)

    ordered = sorted(
        [infeasible_cheap, feasible_over, feasible_cheap_low_floor, feasible_cheap_high],
        key=maa_opt._phase2_rank_key,
        reverse=True,
    )
    assert [e["cand"].arch_id for e in ordered] == [
        "feasible_cheap_high",
        "feasible_cheap_low_floor",
        "feasible_over",
        "infeasible_cheap",
    ]


def test_optimize_maa_jewels_empty_socket_raises_value_error(monkeypatch: pytest.MonkeyPatch) -> None:
    saved = json.loads(MAA_RESULTS_PATH.read_text(encoding="utf-8"))
    late = saved["late"]
    bp = maa_opt._build_maa_base_blueprint(late["karui_lesson"], is_v7=True)
    monkeypatch.setattr(maa_opt, "_generate_maa_socket_candidates", lambda *_a, **_kw: [])
    with pytest.raises(ValueError, match="No legal jewel candidates fit budget"):
        maa_opt.optimize_maa_jewels(
            "late",
            bp,
            late["alloc_nodes"],
            ws2_nodes=late["weapon_set_2_nodes"],
            ws1_nodes=late["weapon_set_1_nodes"],
            max_total_jewel_price_div=0.0,
        )


def test_maa_refine_anoints_skips_early_and_records_skipped_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    pack = {
        "early": {
            "anoint_name": "",
            "alloc_nodes": [],
            "weapon_set_1_nodes": [],
            "search_evidence": {"final_anoints": {"checked": 286, "selected": "Direct Approach"}},
        },
        "mid": {"anoint_name": "Concussive Attack", "search_evidence": {}},
        "late": {"anoint_name": "Honed Blade", "search_evidence": {}},
        "chase": {"anoint_name": "Burning Strikes", "search_evidence": {}},
    }
    monkeypatch.setattr(maa_ps, "TIERS", ("early",))
    with mock.patch.object(maa_ps, "_score_endgame_job", side_effect=AssertionError("must not score early")):
        maa_ps.refine_anoints(pack, workers=1)

    ev = pack["early"]["search_evidence"]["final_anoints"]
    assert pack["early"]["anoint_name"] == ""
    assert ev["skipped"] is True
    assert ev["selected"] == ""
    assert ev["checked"] == 0


def test_invoker_search_screen_camp_narrows_assertion_error_to_travel(monkeypatch: pytest.MonkeyPatch) -> None:
    dummy_stages = [[str(i + 1) for i in range(b)] for b in inv_search.INV_CAMP_BUDGETS]
    fake_ctx = {
        "pack": {"campaign_stage_meta": {str(s): {} for s in range(1, 7)}},
        "lesson": "kaom",
    }
    monkeypatch.setattr(inv_search, "_init_context", lambda _p: fake_ctx)
    monkeypatch.setattr(inv_opt, "audit_attribute_node_bloat", lambda _s: [])
    monkeypatch.setattr(inv_search.V10, "JEWEL_NODES", frozenset())

    # AssertionError from _plan_campaign_travel -> returns None.
    monkeypatch.setattr(inv_b, "compute_campaign_stage_reqs_and_gear", lambda _m: ({}, {}))
    monkeypatch.setattr(
        inv_b,
        "_plan_campaign_travel",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("no route")),
    )
    assert inv_search._screen_camp_worker((0, "t", dummy_stages, 0, None)) is None

    # AssertionError from compute_campaign_stage_reqs_and_gear -> must NOT be swallowed.
    monkeypatch.setattr(
        inv_b,
        "compute_campaign_stage_reqs_and_gear",
        lambda _m: (_ for _ in ()).throw(AssertionError("unexpected bug")),
    )
    with pytest.raises(AssertionError, match="unexpected bug"):
        inv_search._screen_camp_worker((0, "t", dummy_stages, 0, None))


def test_maa_saved_non_knight_rows_omit_knight_fields() -> None:
    saved = json.loads(MAA_RESULTS_PATH.read_text(encoding="utf-8"))
    for tier in ("early", "mid", "late", "chase"):
        row = saved[tier]
        if row.get("asc_id") != "Duelist2":
            for key in ("squire_skills", "knight_standard", "knight_crusade_mode", "knight_summary"):
                assert key not in row, f"{tier}: unexpected non-Knight key {key!r}"
