import json

from sebbuild_poe2.core import paths


def test_final_sword_benchmarks_use_exported_winners():
    data = json.loads(paths.MAA_RESULTS_JSON.read_text())
    for tier in ("early", "mid", "late", "chase"):
        stage = data[tier]
        evidence = stage["search_evidence"]
        ladder = evidence["ladder_support_benchmark"]
        assert ladder["winner_wc_supports"] == stage["searched_supports"]["Worldcutter"]
        assert ladder["winner_summary"]["std_ttk"] == round(stage["bossing"]["std_eff_dps_32m"])
        assert ladder["winner_summary"]["clear_dps"] == round(stage["clearing"]["clear_dps"])
        for row in ladder["alternatives"]:
            if row["legal"]:
                assert row["within_known_budget_gate"]
                assert row["obj"] <= ladder["winner_summary"]["obj"] + 1e-5


def test_price_extra_cyclone_socket_before_promoting_mid_candidate():
    data = json.loads(paths.MAA_RESULTS_JSON.read_text())
    ev = data["mid"]["search_evidence"]
    wider = ev["cyclone_aoe_dps_frontier"]["widest_max_aoe_ruby_blasting"]
    # The extra sockets are priced even when the probe also fails another gate (Set I Dash-only mapping can
    # leave the wider kit a hair short on clear sustain), so it can never be promoted on DPS alone.
    assert wider["known_subtotal_div"] > wider["known_subtotal_cap_div"]
    assert not wider["legal"]
    if wider["simulation_passed"]:
        assert wider["rejected_reason"] == "known_subtotal_exceeds_reserved_budget"
    else:
        assert wider["rejected_reason"].startswith("clear_sustain_fail")


def test_release_spacing_excludes_initial_setup_and_skipped_cycles():
    from sebbuild_poe2.maa_sword.engine import _release_summary

    assert _release_summary([]) == {"count": 0}
    first = (4.0, 1.25, 900)
    assert _release_summary([first])["mean_interval_s"] is None
    burst = _release_summary([first, (7.0, 1.2, 300), (14.0, 1.2, 600)])
    assert burst["first_setup_s"] == 2.75
    assert burst["mean_interval_s"] == 5.0
    assert burst["first_expected_damage"] == 900
    assert burst["mean_expected_damage"] == 600


def test_local_comparisons_resolve_equipped_stage_weapons():
    from sebbuild_poe2.pob_compare import _prepare, _read

    monk = json.loads(paths.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    maa = json.loads(paths.MAA_RESULTS_JSON.read_text())
    # Late Monk binds Shadow Assault to Weapon Set II when WS1/WS2 passive splitting is active.
    late_sa_set = 2 if (monk["late"].get("weapon_set_1_nodes") and monk["late"].get("weapon_set_2_nodes")) else 1
    # Chase opens on Weapon Set II only when its Shadow Assault is the Set-II-only Rigwald link.
    chase_set = 2 if "Rigwald's Ferocity" in (monk["chase"].get("supports_list") or ()) else 1
    # Late/Chase MAA bind Cyclone exclusively to Set II when clearing with Eviscerate (prevents Combo wipes).
    maa_late_cyc_set = 2 if str(maa["late"].get("clear_skill_mode") or "cyclone") != "cyclone" else 1
    maa_chase_cyc_set = 2 if str(maa["chase"].get("clear_skill_mode") or "cyclone") != "cyclone" else 1
    cases = [
        ("Shadow Assault", 9, late_sa_set),
        ("Shadow Assault", 10, chase_set),
        (monk["late"]["clearing"]["clear_skill"], 9, 1),
        (monk["chase"]["clearing"]["clear_skill"], 10, chase_set),
        ("Worldcutter", 9, 2),
        ("Cyclone", 9, maa_late_cyc_set),
        ("Cyclone", 10, maa_chase_cyc_set),
    ]
    if str(maa["late"].get("clear_skill_mode") or "") == "eviscerate":
        cases.append(("Eviscerate", 9, 1))
    if str(maa["chase"].get("clear_skill_mode") or "") == "eviscerate":
        cases.append(("Eviscerate", 10, 1))
    for skill, stage, expected_set in cases:
        path = (
            paths.INVOKER_POB_DIR / "invoker.xml"
            if skill in ("Shadow Assault", "Blade of Night", "Whirling Blades")
            else paths.MAA_POB_DIR / "master_at_arms_sword_10stage.xml"
        )
        root = _read(path)
        _, _, weapon = _prepare(root, skill, root.find("Config"), stage)
        assert weapon == expected_set


def test_cli_compare_accepts_eviscerate(monkeypatch, capsys):
    from pathlib import Path

    from sebbuild_poe2 import cli, pob_compare

    seen: list[tuple[str, str, list[Path]]] = []
    monkeypatch.setattr(
        pob_compare,
        "compare",
        lambda skill, tier, xmls: seen.append((skill, tier, list(xmls))) or {"ok": True},
    )
    assert cli.main(["compare", "Eviscerate", "late", "dummy.xml"]) == 0
    assert seen == [("Eviscerate", "late", [Path("dummy.xml")])]
    assert json.loads(capsys.readouterr().out) == {"ok": True}


def test_public_dagger_export_opens_on_disabled_utility_set():
    import xml.etree.ElementTree as ET

    import pytest

    from sebbuild_poe2.pob_compare import _prepare, _read

    root = _read(paths.INVOKER_POB_DIR / "invoker.xml")
    xml, index, _ = _prepare(root, "Shadow Assault", root.find("Config"), 9)
    public = ET.fromstring(xml)
    items = public.find("Items/ItemSet")
    items.set("weaponSet", "2")
    group = public.findall("Skills/SkillSet/Skill")[index - 1]
    group.attrib.update(set1="true", set2="false", set3="true")
    assert _prepare(public, "Shadow Assault", public.find("Config"), None)[2] == 1
    items.set("weaponSet", "2")
    main = items.find("Slot[@name='Weapon 1']")
    ET.SubElement(items, "Slot", name="Weapon 1 Set 3", itemId=main.get("itemId"))
    with pytest.raises(ValueError, match="unambiguous"):
        _prepare(public, "Shadow Assault", public.find("Config"), None)


def test_affordable_early_fifth_link_is_eligible_when_mid_keeps_it(monkeypatch):
    from sebbuild_poe2.invoker import optimizer

    pack = json.loads(paths.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    early = pack["early"]
    orig_sets = optimizer._benchmark_sa_support_sets
    monkeypatch.setattr(
        optimizer,
        "_benchmark_sa_support_sets",
        lambda t: [row for row in orig_sets(t) if row[0] == "cov_eff2_over2_cresc2"],
    )
    replay = optimizer.evaluate_stage_ladder_support_benchmark(
        "early", early, travel_map=early["travel_map"], mid_support_count=5
    )
    candidate = next(row for row in replay["candidates"] if row["name"] == "cov_eff2_over2_cresc2")
    assert candidate["progression_exclusion"] is None
    assert candidate["eligible_for_selection"] == (
        bool(candidate["within_budget_gate"]) and bool(candidate["passes_hard_acceptance"])
    )


def test_invoker_benchmark_enforces_clear_architecture_dominance(monkeypatch):
    import pytest

    from sebbuild_poe2 import benchmark
    from sebbuild_poe2.invoker import optimizer as inv

    pack = json.loads(paths.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    late = dict(pack["late"])
    monkeypatch.setattr(
        inv,
        "evaluate_stage_ladder_support_benchmark",
        lambda tier, rec, *, travel_map=None, mid_support_count=None: {
            "winner_score": rec["score"],
            "candidates": [],
        },
    )
    monkeypatch.setattr(
        inv,
        "evaluate_stage_clear_architecture_comparison",
        lambda tier, rec, *, travel_map=None: {
            "winner_score": rec["score"],
            "best_eligible_overall": {
                "architecture": "blade_of_night_clear_plus_sa_concentrated_area",
                "eligible_for_selection": True,
                "score_delta": 2.5,
                "bon_supports": ["Magnified Area II", "Close Combat II"],
                "bon_quality": 0,
                "sa_supports": list(rec.get("supports_list") or ()),
            },
        },
    )
    with pytest.raises(ValueError, match="eligible clear architecture"):
        benchmark._refresh(("invoker", "late", late, len(pack["mid"]["supports_list"])))
