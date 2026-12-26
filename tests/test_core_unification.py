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
from sebbuild_poe2.invoker import builder as inv_builder
from sebbuild_poe2.invoker import ehp_gate as inv_ehp_gate
from sebbuild_poe2.invoker import items as inv_items
from sebbuild_poe2.invoker import items_base as inv_items_base
from sebbuild_poe2.invoker import passive_search as inv_ps
from sebbuild_poe2.invoker import sim as inv_sim
from sebbuild_poe2.invoker import sim_base as inv_sb
from sebbuild_poe2.maa_sword import builder as maa_builder
from sebbuild_poe2.maa_sword import engine as maa_engine
from sebbuild_poe2.maa_sword import items_base as maa_items_base
from sebbuild_poe2.maa_sword import items_v4 as maa_items_v4
from sebbuild_poe2.maa_sword import sim_base as maa_sb


def test_core_ehp_gate_shared_by_invoker_and_maa(tmp_path: Path) -> None:
    """Both Invoker compatibility shim and MAA builder delegate cleanly to `core.ehp_gate`."""
    assert inv_ehp_gate.compute_xml_gameplay_hash is core_ehp_gate.compute_xml_gameplay_hash
    assert inv_ehp_gate.verify_export_pob_ehp_gate is core_ehp_gate.verify_export_pob_ehp_gate
    assert inv_ehp_gate.meets_ehp_floor is core_ehp_gate.meets_ehp_floor

    xml_sample = (
        '<PathOfBuilding2><Build level="95"><PlayerStat stat="TotalEHP" value="1"/></Build>'
        '<Tree><Spec nodes="1,2"/></Tree><Skills/><Items/><Config><Input name="a" string="b"/></Config>'
        "<Notes>first</Notes></PathOfBuilding2>"
    )
    xml_notes_changed = xml_sample.replace("first", "second").replace('value="1"', 'value="99999"')
    assert core_ehp_gate.compute_xml_gameplay_hash(xml_sample) == core_ehp_gate.compute_xml_gameplay_hash(
        xml_notes_changed
    )
    assert maa_builder.canonical_pob_gameplay_sha256(xml_sample) == core_ehp_gate.compute_raw_section_gameplay_hash(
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


def test_core_campaign_choices_unification_invoker_and_maa() -> None:
    """Both Invoker and MAA delegate 7-choice normalization, PoB2 XML emission, guides, and search to `core.campaign_choices`."""
    assert inv_sim.campaign_choices_to_dict is cc_core.campaign_choices_to_dict
    assert maa_engine.campaign_choices_to_dict is cc_core.campaign_choices_to_dict
    assert inv_builder.format_campaign_choices_pob2_inputs is cc_core.format_campaign_choices_pob2_inputs
    assert inv_builder._restore_pob2_quest_multiline_entities is cc_core.restore_pob2_quest_multiline_entities

    # Build-specific defaults preserved via `defaults=...`
    inv_def = inv_sim.normalize_campaign_choices(None)
    maa_def = maa_engine.resolve_campaign_choices(None)
    assert (inv_def.venom_draught, inv_def.goddess_of_justice) == ("clarity", "mana_flask")
    assert (maa_def.venom_draught, maa_def.goddess_of_justice) == ("stone", "life_flask")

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

    # PoB2 XML injection emits all 7 quest inputs with literal \n\t multiline restoration
    xml_in = '<PathOfBuilding2><Config><ConfigSet id="1"><Input name="resistancePenalty" number="-60"/></ConfigSet></Config></PathOfBuilding2>'
    xml_out = maa_builder._inject_pob2_campaign_config(xml_in, campaign_choices=cc)
    assert "\n\t+1 Charm Slot" in xml_out
    assert "\n\tGain Deflection Rating equal to 12% of Evasion Rating" in xml_out
    assert "&#10;" not in xml_out
    assert "&#09;" not in xml_out
    assert 'name="questAct 4Halls Of The DeadNgamahu\'s Test" string="+5 to Strength"' in xml_out

    # Localized en & zh-TW Act 2-4 guides
    assert "Charm Effect Duration" in (cc_core.format_campaign_quest_guide_line(2, cc, locale="en") or "")
    assert "護符效果持續時間" in (cc_core.format_campaign_quest_guide_line(2, cc, locale="zh-TW") or "")
    assert "Elemental Ailment Threshold" in (cc_core.format_campaign_quest_guide_line(3, cc, locale="en") or "")
    assert "元素異常狀態門檻" in (cc_core.format_campaign_quest_guide_line(3, cc, locale="zh-TW") or "")
    assert "+5 Strength" in (cc_core.format_campaign_quest_guide_line(4, cc, locale="en") or "")
    assert "+5 力量" in (cc_core.format_campaign_quest_guide_line(4, cc, locale="zh-TW") or "")
    assert cc_core.format_campaign_quest_guide_line(5, cc, locale="en") is None
    assert inv_builder.format_campaign_quest_guide_line(4, cc) == cc_core.format_campaign_quest_guide_line(
        4, cc, locale="en"
    )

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


def test_core_gear_attributes_unification_invoker_and_maa() -> None:
    """Shared `core.gear_attributes` provides Priority-1 attribute amulets, suffix specs, and resist rebalancing."""
    assert inv_items_base.VALID_GEAR_ATTR_SUFFIX_TAGS is ga.VALID_GEAR_ATTR_SUFFIX_TAGS
    for base_name in ga.ATTRIBUTE_AMULET_BASE_NAMES:
        assert base_name in im.BASES
        assert base_name in maa_items_base.BASES

    assert ga.resolve_attribute_amulet_base("lapis") == "Lapis Amulet"
    assert ga.resolve_attribute_amulet_base("Stellar Amulet") == "Stellar Amulet"
    assert ga.resolve_attribute_amulet_base("solar", allow_solar=True) == "Solar Amulet"
    assert ga.resolve_attribute_amulet_base("unknown", default="Amber Amulet") == "Amber Amulet"

    base_p, ring_p, attr_p = inv_items_base.split_gear_profile("helm_ruin+regen+int_gloves+int_amulet")
    assert (base_p, ring_p, attr_p) == ("helm_ruin", "regen", frozenset({"int_gloves", "int_amulet"}))
    assert ga.parse_gear_attr_suffix_spec("dex,gloves:str,boots:int") == [
        ("ring1", "dex"),
        ("gloves", "str"),
        ("boots", "int"),
    ]

    # MAA decoupled amulet base & suffix application wired to core.gear_attributes
    spec = maa_items_v4.MaaGearSpec(
        amulet_mode="rare_melee_crit",
        amulet_base="Lapis Amulet",
        gear_attr_suffix="gloves:dex,ring1:int",
    )
    items_maa = maa_items_v4.build_maa_architecture_items("late", spec)
    by_slot = {it.slot: it for it in items_maa}
    assert by_slot["Amulet1"].base_name == "Lapis Amulet"
    assert by_slot["Amulet1"].computed_global.get("int", 0.0) >= 13.0
    assert by_slot["Gloves1"].computed_global.get("dex", 0.0) >= 30.0

    # Invoker resist rebalancing delegates to core.gear_attributes.rebalance_rare_resists
    inv_loadout = inv_items_base.build_dagger_loadout("late", amulet_mode="lapis")
    rebal = inv_items._rebalance_rare_resists_for_uniques(inv_loadout, tier="late", is_ci=False)
    agg = inv_items_base.aggregate_dagger_loadout(rebal, lead_me_through_grace=False)["global"]
    assert agg["fire_res"] >= 120.0 and agg["cold_res"] >= 120.0 and agg["light_res"] >= 120.0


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
    # Invoker wrapper delegates cleanly to core
    assert inv_ps._remap_jewel_loadout_sockets([], set(), set()) == []


def test_core_passive_stat_bridge_shared_by_invoker_and_maa() -> None:
    """Shared `core.passive_stat_bridge` drives both `invoker.sim_base` and `maa_sword.sim_base`."""
    assert maa_sb.CLASS_START_NODE is psb.CLASS_START_NODE
    assert "attack_speed" in psb.COMMON_OFFENCE_KEYS
    assert "reduced_attack_speed" in psb.COMMON_DOWNSIDE_RULES
    assert "minus_all_elemental_res" in psb.COMMON_DOWNSIDE_RULES

    # Verify downside projection through custom key_renames
    out_inv: dict[str, float] = {}
    out_maa: dict[str, float] = {}
    sample_ds = {"reduced_attack_speed": 10.0, "minus_all_elemental_res": 5.0, "ms_penalty_inc": 8.0}
    psb.apply_common_downsides(sample_ds, out_inv)
    psb.apply_common_downsides(
        sample_ds,
        out_maa,
        key_renames=maa_sb._MAA_KEY_RENAMES,
        rule_overrides=maa_sb._MAA_DOWNSIDE_OVERRIDES,
    )
    assert out_inv == {
        "attack_speed": -10.0,
        "fire_res": -5.0,
        "cold_res": -5.0,
        "light_res": -5.0,
        "ms_penalty_inc": 8.0,
    }
    assert out_maa == {"inc_as": -10.0, "fire_res": -5.0, "cold_res": -5.0, "light_res": -5.0, "ms_penalty_red": -8.0}

    # Verify real tree parsing on both Invoker and MAA produces expected stats
    assert len(inv_sb.NODE_STATS) > 4000
    st_maa, tr_maa = maa_sb.parse_passive_stats(["47316"], maa_sb.RAW_NODES)
    assert isinstance(st_maa, dict) and isinstance(tr_maa, list)
    assert st_maa["pct_life"] > 0.0 and st_maa["inc_life_leeched"] > 0.0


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
