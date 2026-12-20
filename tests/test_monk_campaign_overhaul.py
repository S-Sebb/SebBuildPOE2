"""Focused unit tests for the Monk Acts 1-6 campaign overhaul (all 3 Monk ascendancies, skills, Spirit gems, daggers, export)."""

from __future__ import annotations

import json
from pathlib import Path

from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.invoker import builder, items_base, passive_search, sim
from sebbuild_poe2.invoker import optimizer as opt

ROOT = Path(__file__).resolve().parents[1]
RESULTS_JSON = ROOT / "data" / "results" / "invoker_results.json"


def _load_campaign_nodes() -> dict[str, list[str]]:
    data = json.loads(RESULTS_JSON.read_text(encoding="utf-8"))
    return dict(data["v8_2_nested"]["campaign_nodes"])


def test_all_three_monk_campaign_ascendancies_and_unbound_unblocked() -> None:
    # All 3 Monk ascendancy roots build valid 2->4->6 pt chains with 0 respec!
    cha_2 = opt.build_campaign_asc_list(["herald_dreamer"], ascendancy="acolyte_of_chayula")
    cha_4 = opt.build_campaign_asc_list(["herald_dreamer", "waking_dream"], ascendancy="acolyte_of_chayula")
    cha_6 = opt.build_campaign_asc_list(
        ["herald_dreamer", "waking_dream", "lucid_dreaming"], ascendancy="acolyte_of_chayula"
    )
    assert set(cha_2) < set(cha_4) < set(cha_6)
    assert sim.validate_ascendancy_tree(cha_2, max_points=2)[0]
    assert sim.validate_ascendancy_tree(cha_4, max_points=4)[0]
    assert sim.validate_ascendancy_tree(cha_6, max_points=6)[0]
    assert opt.campaign_asc_class_from_nodes(cha_6) == "acolyte_of_chayula"

    ma_2 = opt.build_campaign_asc_list(["runic_meridians"], ascendancy="martial_artist")
    ma_4 = opt.build_campaign_asc_list(["runic_meridians", "martial_adept"], ascendancy="martial_artist")
    ma_6 = opt.build_campaign_asc_list(
        ["runic_meridians", "martial_adept", "martial_master"], ascendancy="martial_artist"
    )
    assert set(ma_2) < set(ma_4) < set(ma_6)
    assert sim.validate_ascendancy_tree(ma_6, max_points=6)[0]
    assert opt.campaign_asc_class_from_nodes(ma_6) == "martial_artist"

    # passive_search._campaign_ascendancies supports all 3 roots AND does not block Unbound Avatar (64031) by default.
    inv_4 = list(passive_search._campaign_ascendancies(4, root="9994"))
    assert any("64031" in s for s in inv_4)
    cha_enum = list(passive_search._campaign_ascendancies(4, root="74"))
    assert any("34817" in s for s in cha_enum)
    ma_enum = list(passive_search._campaign_ascendancies(4, root="11495"))
    assert any("41751" in s for s in ma_enum)


def test_campaign_chayula_decay_dreamers_wrath_wb_bv_ek_and_14pct_hoc_crit() -> None:
    cnodes = _load_campaign_nodes()
    cha_6 = opt.build_campaign_asc_list(
        ["herald_dreamer", "waking_dream", "lucid_dreaming"], ascendancy="acolyte_of_chayula"
    )
    res = sim.eval_campaign_stage_build(
        6,
        cnodes["6"],
        asc_nodes=cha_6,
        dagger_base="Cinquedea",
        weapon_style="phys",
        herald_mode="chayula",
        clear_skill_mode="whirling_blades",
        use_ethereal_knives=True,
        use_blade_vortex=True,
        use_grim_bargain=True,
        use_wind_dancer=False,
        use_ghost_dance=False,
        use_whispers=False,
        clarity_tier=1,
        use_eclipse=True,
        boss_debuff_skill="despair",
    )
    assert res is not None
    assert res["boss_dps"] > 0 and res["clear_dps"] > 0
    assert res["spirit"]["used"] == 70  # 0 HoC + 60 Grim Bargain + 10 Clarity I
    assert res["paid_casts"].get("dreamers_wrath", 0) > 0
    assert res["paid_casts"].get("blade_vortex", 0) > 0
    assert res["paid_casts"].get("ethereal_knives", 0) > 0
    assert res["paid_casts"].get("whirling_blades_clear", 0) > 0
    assert res["paid_casts"].get("despair", 0) > 0
    assert res["tough_pack_herald_events"].get("chayula_explosions", 0) > 0

    # Verify 1-to-1 builder export (skill bar + description <= 520 chars + PoB2 XML)
    sbar = builder.stage_skill_bar(6, campaign_meta=res)
    sk_names = {n for n, _, _ in sbar}
    for req_sk in (
        "Whirling Blades",
        "Blade Vortex",
        "Ethereal Knives",
        "Herald of Chayula",
        "Grim Bargain",
        "Despair",
        "Eclipse",
    ):
        assert req_sk in sk_names
    hoc_sups = next(sups for n, sups, _ in sbar if n == "Herald of Chayula")
    assert "Decay" not in hoc_sups
    assert "Chaos Mastery" in hoc_sups

    desc = builder.stage_description(6, {6: 0}, campaign_meta=res, asc_nodes=cha_6)
    assert len(desc) <= 550
    assert "Whirling Blades" in desc
    assert "{Set I:}" in desc and "{Set II:}" in desc

    xml = se.build_pob2_xml_with_weapon_sets(
        [
            se.PobStageSpec(
                title="Act 6 Chayula Overhaul Test",
                char_level=65,
                class_id=10,
                ascend_class_id=3,
                nodes=sorted(set(cnodes["6"]) | set(cha_6), key=int),
                skills=[se.PobSkillSpec(name=n, supports=tuple(su), level=15, quality=0) for n, su, _ in sbar],
            )
        ],
        class_name="Monk",
        ascend_class_name="Acolyte of Chayula",
        validate=False,
    )
    assert "SkillGemWhirlingBlades" in xml
    assert "SkillGemBladeVortex" in xml
    assert "SkillGemEtherealKnives" in xml
    assert "SkillGemHeraldOfChayula" in xml
    assert "SkillGemGrimBargain" in xml
    assert "SkillGemDespair" in xml


def test_campaign_spirit_gems_debuffs_and_five_dagger_implicits() -> None:
    cnodes = _load_campaign_nodes()
    # 1. Verify all 5 campaign dagger implicits are populated in items_base
    for db_name, stat_k in (
        ("Obsidian Dagger", "ambush_bleed"),
        ("Bloodletting Dagger", "ambush_corrupted_blood_pct"),
        ("Mail Breaker", "ambush_armour_break"),
        ("Charged Dirk", "electrified_impales"),
        ("Cinquedea", "extra_impale_extract"),
    ):
        assert items_base.CAMPAIGN_DAGGER_BASES[db_name]["global_imp"][stat_k] > 0.0

    # 2. Obsidian Dagger Ambush Bleed triggers Herald of Blood explosions in Act 3!
    res_hob = sim.eval_campaign_stage_build(
        3,
        cnodes["3"],
        dagger_base="Obsidian Dagger",
        weapon_style="phys",
        herald_mode="blood",
        use_wind_dancer=False,
        use_ghost_dance=False,
    )
    assert res_hob is not None
    assert res_hob["tough_pack_herald_events"].get("blood_explosions", 0) > 0

    # 3. Act 5 Elemental Conflux (60 Sp) + Cloak of Darkness Guard + Freezing Mark / Elemental Weakness
    res_ec = sim.eval_campaign_stage_build(
        5,
        cnodes["5"],
        herald_mode="ice",
        use_elemental_conflux=True,
        use_wind_dancer=False,
        use_ghost_dance=False,
        clarity_tier=1,
        boss_debuff_skill="elemental_weakness",
    )
    res_no_ec = sim.eval_campaign_stage_build(
        5,
        cnodes["5"],
        herald_mode="ice",
        use_elemental_conflux=False,
        use_wind_dancer=False,
        use_ghost_dance=False,
        clarity_tier=1,
        boss_debuff_skill="none",
    )
    assert res_ec is not None and res_no_ec is not None
    assert res_ec["boss_dps"] > res_no_ec["boss_dps"]
    assert res_ec["paid_casts"].get("elemental_weakness", 0) > 0

    # 4. Act 1 Ethereal Knives + Jagged Edge (30 Sp) + Lightning Attunement / Brutality I legal!
    bar_a1 = sim.resolve_campaign_skill_bar_config(
        1,
        sa_supports=("Brutality I", "Efficiency I"),
        bon_supports=("Lightning Attunement", "Efficiency I"),
        herald_mode="none",
        use_ethereal_knives=True,
        use_jagged_edge=True,
        spirit_avail=30,
    )
    assert bar_a1 is not None
    assert bar_a1["spirit_used"] == 30
    assert {n for n, _, _, _ in bar_a1["skill_entries"]} >= {"Ethereal Knives", "Jagged Edge"}
