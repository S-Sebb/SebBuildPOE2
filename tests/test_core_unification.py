"""Regression tests for shared core unification (`ehp_gate`, `campaign_choices`,
`passive_stat_bridge`)."""

from __future__ import annotations

from pathlib import Path

from sebbuild_poe2.core import campaign_choices as cc_core
from sebbuild_poe2.core import ehp_gate as core_ehp_gate
from sebbuild_poe2.core import passive_stat_bridge as psb


def test_core_ehp_gate_gameplay_hash_and_atomic_write(tmp_path: Path) -> None:
    """`core.ehp_gate` hashes gameplay XML sections deterministically and writes JSON atomically."""
    xml_sample = (
        '<PathOfBuilding2><Build level="95"><PlayerStat stat="TotalEHP" value="1"/></Build>'
        '<Tree><Spec nodes="1,2"/></Tree><Skills/><Items/><Config><Input name="a" string="b"/></Config>'
        "<Notes>first</Notes></PathOfBuilding2>"
    )
    xml_notes_changed = xml_sample.replace("first", "second").replace('value="1"', 'value="99999"')
    assert core_ehp_gate.compute_xml_gameplay_hash(xml_sample) == core_ehp_gate.compute_xml_gameplay_hash(
        xml_notes_changed
    )

    out_json = tmp_path / "atomic_test.json"
    core_ehp_gate.atomic_write_json(out_json, {"ok": True, "n": 42}, trailing_newline=True)
    assert out_json.read_text(encoding="utf-8").endswith("\n")


def test_core_campaign_choices_guides_and_optimizer() -> None:
    """`core.campaign_choices` handles 7-choice bonuses, localized Act 2-4 guides, and joint search."""
    cc = cc_core.CampaignChoices(
        clan_relic="sun",
        venom_draught="veil",
        karui_lesson="rakiata",
        tattoo_ngamahu="str",
        tattoo_tasalio="int",
        tattoo_tawhoa="light_res",
        goddess_of_justice="life_flask",
    )
    assert cc_core.campaign_tattoo_attribute_bonuses(cc, stage_num=3) == (0, 0, 0)
    assert cc_core.campaign_tattoo_attribute_bonuses(cc, stage_num=4) == (5, 0, 5)

    # Localized en & zh-TW Act 2-4 guides
    assert "Charm Effect Duration" in (cc_core.format_campaign_quest_guide_line(2, cc, locale="en") or "")
    assert "護符效果持續時間" in (cc_core.format_campaign_quest_guide_line(2, cc, locale="zh-TW") or "")
    assert "Elemental Ailment Threshold" in (cc_core.format_campaign_quest_guide_line(3, cc, locale="en") or "")
    assert "元素異常狀態門檻" in (cc_core.format_campaign_quest_guide_line(3, cc, locale="zh-TW") or "")
    assert "+5 Strength" in (cc_core.format_campaign_quest_guide_line(4, cc, locale="en") or "")
    assert "+5 力量" in (cc_core.format_campaign_quest_guide_line(4, cc, locale="zh-TW") or "")
    assert cc_core.format_campaign_quest_guide_line(5, cc, locale="en") is None

    # Generic joint 7-choice optimizer
    cands = cc_core.iter_campaign_choice_candidates(
        karui_lessons=("kaom", "rakiata"),
        tattoo_ngamahu=("fire_res", "str"),
        tattoo_tasalio=("cold_res",),
        tattoo_tawhoa=("light_res",),
        venom_draughts=("stone", "clarity"),
        goddess_choices=("life_flask",),
        clan_relics=("kabala",),
    )
    assert len(cands) == 8
    best_cc, best_score = cc_core.optimize_campaign_choices(
        cands,
        lambda c: (
            1 if c.karui_lesson == "rakiata" else 0,
            1 if c.tattoo_ngamahu == "str" else 0,
            1 if c.venom_draught == "clarity" else 0,
        ),
    )
    assert best_score == (1, 1, 1)
    assert best_cc.karui_lesson == "rakiata"
    assert best_cc.tattoo_ngamahu == "str"
    assert best_cc.venom_draught == "clarity"


def test_core_passive_stat_bridge_downside_projection() -> None:
    """Shared `core.passive_stat_bridge` exposes common keys and projects downsides."""
    assert "attack_speed" in psb.COMMON_OFFENCE_KEYS
    assert "reduced_attack_speed" in psb.COMMON_DOWNSIDE_RULES
    assert "minus_all_elemental_res" in psb.COMMON_DOWNSIDE_RULES

    out_inv: dict[str, float] = {}
    sample_ds = {"reduced_attack_speed": 10.0, "minus_all_elemental_res": 5.0, "ms_penalty_inc": 8.0}
    psb.apply_common_downsides(sample_ds, out_inv)
    assert out_inv == {
        "attack_speed": -10.0,
        "fire_res": -5.0,
        "cold_res": -5.0,
        "light_res": -5.0,
        "ms_penalty_inc": 8.0,
    }


def test_shared_endgame_target_profiles_synced_across_monk_and_maa() -> None:
    """Both Monk and MAA consume one shared `core.scoring` target profile (Lv82 Pinnacle 50% Ele / 0% Chaos)."""
    from sebbuild_poe2.core import fun_comfort as fc
    from sebbuild_poe2.core import scoring

    boss = scoring.endgame_boss_profile()
    assert boss.level == 82
    assert boss.fire_res == 0.50 and boss.cold_res == 0.50 and boss.lightning_res == 0.50
    assert boss.chaos_res == 0.0
    assert scoring.ENDGAME_BOSS_ELE_RES == 0.50
    assert scoring.ENDGAME_BOSS_CHAOS_RES == 0.0
    assert fc.EXPEDITION_CLEAR_HP_MULT == scoring.EXPEDITION_CLEAR_HP_MULT == 4.0
    assert fc.EXPEDITION_CLEAR_ARMOUR_MULT == scoring.EXPEDITION_CLEAR_ARMOUR_MULT == 1.75
    assert fc.EXPEDITION_CLEAR_ELE_RES == scoring.EXPEDITION_CLEAR_ELE_RES == 0.75
    assert fc.EXPEDITION_CLEAR_CHAOS_RES == scoring.EXPEDITION_CLEAR_CHAOS_RES == 0.50
