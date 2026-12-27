"""Regression tests for shared core unification (`ehp_gate`, `stage_pack`, `campaign_choices`,
`gear_attributes`, `tree_opt_helpers`, `passive_stat_bridge`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from sebbuild_poe2.core import campaign_choices as cc_core
from sebbuild_poe2.core import ehp_gate as core_ehp_gate
from sebbuild_poe2.core import gear_attributes as ga
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import stage_pack
from sebbuild_poe2.core import tree_opt_helpers as toh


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


@pytest.mark.parametrize("pack_name", ["invoker", "maa"])
def test_unified_stage_pack_audits_all_10_stages(pack_name: stage_pack.PackName) -> None:
    """Unified `core.stage_pack` loads and validates all 10 stages for both Invoker and Master at Arms."""
    pv = stage_pack.load_stage_pack(pack_name)
    assert len(pv.stages) == 10
    report = stage_pack.audit_stage_pack(pv)
    assert report.ok, f"{pack_name} audit errors: {report.errors}"
    assert all(v == 0 for v in report.campaign_respecs.values()), report.campaign_respecs
    assert all(v == 0 for v in report.open_attr_bridges.values()), report.open_attr_bridges


def test_propagate_nested_stage_swap_preserves_monotonicity_and_budgets() -> None:
    """Shared `propagate_nested_stage_swap` pulls already-later nodes forward with 0 respec."""
    adj = {
        "0": ["1", "2"],
        "1": ["0", "3", "4"],
        "2": ["0", "5"],
        "3": ["1"],
        "4": ["1"],
        "5": ["2"],
    }
    cur = {
        1: {"1", "3"},
        2: {"1", "3", "4"},
        3: {"1", "2", "3", "4"},
    }
    nxt = toh.propagate_nested_stage_swap(
        cur,
        1,
        drop_nodes={"3"},
        add_nodes={"4"},
        root="0",
        adj=adj,
        stage_range=(1, 2, 3),
    )
    assert nxt is not None
    assert nxt[1] == {"1", "4"}
    assert nxt[2] == {"1", "3", "4"}
    assert nxt[3] == {"1", "2", "3", "4"}
    assert nxt[1] <= nxt[2] <= nxt[3]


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


def test_core_gear_attributes_amulets_and_suffix_specs() -> None:
    """Shared `core.gear_attributes` provides Priority-1 attribute amulets and suffix spec parsing."""
    for base_name in ga.ATTRIBUTE_AMULET_BASE_NAMES:
        assert base_name in im.BASES

    assert ga.resolve_attribute_amulet_base("lapis") == "Lapis Amulet"
    assert ga.resolve_attribute_amulet_base("Stellar Amulet") == "Stellar Amulet"
    assert ga.resolve_attribute_amulet_base("solar", allow_solar=True) == "Solar Amulet"
    assert ga.resolve_attribute_amulet_base("unknown", default="Amber Amulet") == "Amber Amulet"

    assert ga.parse_gear_attr_suffix_spec("dex,gloves:str,boots:int") == [
        ("ring1", "dex"),
        ("gloves", "str"),
        ("boots", "int"),
    ]


def test_core_tree_opt_helpers_socket_relocation_and_branch_exchange() -> None:
    """Shared `core.tree_opt_helpers` performs jewel-socket relocation, radius validation, and Attribute-snake cuts."""
    # Synthetic tree: root(0) -> 1(stat) -> 2(attr) -> 3(attr) -> 4(attr) -> 5(attr) -> 6(socket_old)
    #                 root(0) -> 10(stat) -> 11(socket_new)
    #                 10(stat) -> 12(stat) -> 13(stat) -> 14(stat) -> 15(stat)
    adj = {
        "0": ["1", "10"],
        "1": ["0", "2"],
        "2": ["1", "3"],
        "3": ["2", "4"],
        "4": ["3", "5"],
        "5": ["4", "6"],
        "6": ["5"],
        "10": ["0", "11", "12"],
        "11": ["10"],
        "12": ["10", "13"],
        "13": ["12", "14"],
        "14": ["13", "15"],
        "15": ["14"],
    }
    attr_nodes = {"2", "3", "4", "5"}
    jewel_nodes = {"6", "11"}
    nodes_meta = {
        nid: {
            "stats": ["+5 to Strength"] if nid in attr_nodes else (["+10% Damage"] if nid not in jewel_nodes else []),
            "isGenericAttribute": nid in attr_nodes,
            "isJewelSocket": nid in jewel_nodes,
            "isKeystone": False,
            "isMastery": False,
        }
        for nid in adj
    }
    base = {"1", "2", "3", "4", "5", "6", "10"}

    # 1. Attribute-snake cut detects the 5-node snake (2..6) with 4 Attribute nodes + socket 6
    snakes = toh.find_attr_snake_cuts(
        base,
        root="0",
        adj=adj,
        attr_nodes=attr_nodes,
        jewel_nodes=jewel_nodes,
        raw_nodes=nodes_meta,
    )
    assert snakes == [({"1", "10"}, ["6"])]

    # 2. Socket tail peel in travel vs branch mode
    assert toh.peel_socket_tail(
        base,
        "6",
        root="0",
        adj=adj,
        jewel_nodes=jewel_nodes,
        attr_nodes=attr_nodes,
        raw_nodes=nodes_meta,
        peel_mode="travel",
    ) == {"1", "10"}

    # 3. Socket relocation + pluggable radius validator + unlockConstraint filter
    def _pack_chain(after_sock: set[str], rem_pts: int, blocked: frozenset[str]) -> list[set[str]]:
        cur = set(after_sock)
        for cand in ("12", "13", "14", "15"):
            if len(cur) - len(after_sock) >= rem_pts:
                break
            if cand not in cur and cand not in blocked:
                cur.add(cand)
        return [cur]

    swaps = toh.generate_socket_relocation_and_branch_swaps(
        base,
        budget=len(base),
        root="0",
        adj=adj,
        nodes_meta=nodes_meta,
        attr_nodes=attr_nodes,
        jewel_nodes=jewel_nodes,
        pack_fn=_pack_chain,
        removable_sockets={"6"},
        max_socket_hops=4,
    )
    assert any(remap == {"6": "11"} and "11" in nxt and "6" not in nxt for nxt, remap, _ in swaps)

    # Pluggable radius_validator rejecting socket 11 blocks the relocation
    blocked_swaps = toh.generate_socket_relocation_and_branch_swaps(
        base,
        budget=len(base),
        root="0",
        adj=adj,
        nodes_meta=nodes_meta,
        attr_nodes=attr_nodes,
        jewel_nodes=jewel_nodes,
        pack_fn=_pack_chain,
        removable_sockets={"6"},
        max_socket_hops=4,
        radius_validator=lambda _old, new: new != "11",
    )
    assert not any(remap == {"6": "11"} for _, remap, _ in blocked_swaps)

    # Remap jewel loadout enforces radius_validator and controlled_metamorphosis lock
    jws = [{"family": "rare", "socket_nid": "6"}]
    remapped = toh.remap_jewel_loadout_sockets(jws, base, (base - {"6"}) | {"11"}, jewel_nodes=jewel_nodes)
    assert remapped is not None and remapped[0]["socket_nid"] == "11"
    assert (
        toh.remap_jewel_loadout_sockets(
            jws,
            base,
            (base - {"6"}) | {"11"},
            jewel_nodes=jewel_nodes,
            radius_validator=lambda _j, _o, _n: False,
        )
        is None
    )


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
