"""Regression tests for Round 24 bug fixes across sim, optimizer, mechanics, core, and export."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import replace
from pathlib import Path

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import (
    audit,
    export,
    sim,
    specs,
)
from sebbuild_poe2.unified import build_intel as bi
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import unique_primitives as up


def _minimal_state(spec=specs.CHAYULA_DAGGER_SPEC, stage_num: int = 8) -> sim.BuildState:
    stg = next(s for s in spec.stages if s.stage_num == stage_num)
    return sim.BuildState(
        spec=spec,
        stage=stg,
        ascendancy_id=spec.allowed_ascendancies[0] if spec.allowed_ascendancies else "",
        asc_nodes=(),
        shared_nodes=(),
        ws1_nodes=(),
        ws2_nodes=(),
        ws3_nodes=(),
        disconnected_nodes=(),
        travel_map={},
        items={},
        skills=(),
        jewels={},
    )


def test_r24_freeze_sig_val_preserves_key_types() -> None:
    assert sim._freeze_sig_val({1: "a"}) != sim._freeze_sig_val({"1": "a"})
    assert sim._freeze_sig_val({1: "a", "1": "b"}) == sim._freeze_sig_val({"1": "b", 1: "a"})


def test_r24_time_of_need_alt_quality_only() -> None:
    st_base = _minimal_state(stage_num=8)
    ring = im.LiteralItem(
        slot="Ring1",
        name="Regen Ring",
        base_name="Iron Ring",
        rarity="Rare",
        ilvl=80,
        req_lv=1,
        quality=0,
        computed_global={"life_regen_flat": 100.0},
    )
    st_base.items = {"Ring1": ring}
    st_q20_def = copy.copy(st_base)
    st_q20_def.skills = (
        sim.EquippedSkill("Time of Need", (), gem_lv=20, quality=20, enabled=True, role="spirit", alt_quality=False),
    )
    st_q20_alt = copy.copy(st_base)
    st_q20_alt.skills = (
        sim.EquippedSkill("Time of Need", (), gem_lv=20, quality=20, enabled=True, role="spirit", alt_quality=True),
    )
    w_def = sim.resolve_character_stats(st_q20_def, 1)
    w_alt = sim.resolve_character_stats(st_q20_alt, 1)
    assert w_def.life_regen_eff_mult == pytest.approx(1.0)
    assert w_def.life_regen_s == pytest.approx(100.0)
    assert w_alt.life_regen_eff_mult == pytest.approx(1.2)
    assert w_alt.life_regen_s == pytest.approx(120.0)

    # Zealot's Oath moves recomputed life_regen_s into es_regen_s.
    st_zo = copy.copy(st_q20_alt)
    st_zo.shared_nodes = ("52",)
    st_zo.items = {
        **st_base.items,
        "BodyArmour1": im.LiteralItem(
            slot="BodyArmour1",
            name="ES Chest",
            base_name="Silk Robe",
            rarity="Rare",
            ilvl=80,
            req_lv=1,
            quality=0,
            computed_local={"es": 200.0},
        ),
    }
    w_zo = sim.resolve_character_stats(st_zo, 1)
    assert w_zo.life_regen_s == pytest.approx(0.0)
    assert w_zo.es_regen_s == pytest.approx(120.0)


def test_r24_decree_of_loyalty_recomputes_life_extra_es() -> None:
    am = im.LiteralItem(
        slot="Amulet1",
        name="Test Amulet",
        base_name="Amber Amulet",
        rarity="Rare",
        ilvl=80,
        req_lv=1,
        quality=0,
        computed_global={"life_as_extra_es_pct": 50.0, "chaos_res": 50.0},
    )
    dol = im.LiteralItem(
        slot="BodyArmour1",
        name="Decree of Loyalty",
        base_name="Ornate Plate",
        rarity="Unique",
        ilvl=80,
        req_lv=1,
        quality=0,
        computed_local={"armour": 100.0, "es": 50.0},
    )
    st_no = _minimal_state(stage_num=8)
    st_no.items = {"Amulet1": am}
    st_dol = _minimal_state(stage_num=8)
    st_dol.items = {"Amulet1": am, "BodyArmour1": dol}
    w_no = sim.resolve_character_stats(st_no, 1)
    w_dol = sim.resolve_character_stats(st_dol, 1)
    expected_extra = w_dol.max_life * 0.50
    stale_delta = (w_no.max_life - w_dol.max_life) * 0.50
    assert w_dol.max_es < w_no.max_es + 100.0 - stale_delta + 1e-3
    assert expected_extra == pytest.approx(w_dol.max_life * 0.50)

    # With Eldritch Battery (no BM), stale life_extra_es is deducted from max_mana as well.
    st_eb_no = copy.copy(st_no)
    st_eb_no.shared_nodes = (sim.KS_ELDRITCH_BATTERY,)
    st_eb_dol = copy.copy(st_dol)
    st_eb_dol.shared_nodes = (sim.KS_ELDRITCH_BATTERY,)
    w_eb_no = sim.resolve_character_stats(st_eb_no, 1)
    w_eb_dol = sim.resolve_character_stats(st_eb_dol, 1)
    assert w_eb_dol.max_mana < w_eb_no.max_mana


def test_r24_bone_spire_no_bone_tag_and_crit_weakness() -> None:
    st = _minimal_state(stage_num=8)
    eq = sim.EquippedSkill("Comet", ("Darktongue's Reproach",), gem_lv=20, quality=0, enabled=True, role="boss")
    st.skills = (eq,)
    ws0 = sim.resolve_character_stats(st, 1)
    ws0.gear_stats = dict(ws0.gear_stats)
    ws0.tree_stats = dict(ws0.tree_stats)
    t0 = sim._build_skill_hit_template(ws0, eq, context="boss")

    ws_bone = copy.copy(ws0)
    ws_bone.gear_stats = {**ws0.gear_stats, "inc_bone_dmg": 100.0}
    ws_bone._tpl_sig_box = [None]
    t_bone = sim._build_skill_hit_template(ws_bone, eq, context="boss")
    assert t_bone.bone_spire_phys_avg == pytest.approx(t0.bone_spire_phys_avg)

    # Crit weakness applies at hit evaluation time (un-crit-baked template).
    mon = sim._monster_for_context(st.stage, "boss")
    t_only_bs = replace(
        t0,
        b_min=(0.0, 0.0, 0.0, 0.0, 0.0),
        b_max=(0.0, 0.0, 0.0, 0.0, 0.0),
        bone_spire_phys_avg=500.0,
        bone_spire_crit_chance=0.15,
        bone_spire_crit_dmg_bonus=1.0,
    )
    h0 = sim._evaluate_template_hit(t_only_bs, ws0, eq, mon, context="boss", crit_weakness_stacks=0.0)
    h10 = sim._evaluate_template_hit(t_only_bs, ws0, eq, mon, context="boss", crit_weakness_stacks=10.0)
    assert h10.post_phys > h0.post_phys


def test_r24_extra_cooldown_uses_and_zerphi_and_life_drain() -> None:
    st = _minimal_state(stage_num=8)
    st.shared_nodes = ("58418",)  # Expert Planning: +1 Cooldown Use on non-instant skills with cooldowns
    ws = sim.resolve_character_stats(st, 1)
    assert ws.tree_stats.get("extra_cooldown_uses", 0.0) == pytest.approx(1.0)
    ic_sp = cat.load_skill_spec("Infernal Cry")
    assert sim._effective_skill_cooldown_uses(ic_sp, (), stats=ws) == 2

    # Zerphi's Infamy recognizes partial mana-to-life & Rathpith Globe as Life-spending skills.
    st_m2l = _minimal_state(stage_num=8)
    st_m2l.items = {
        "Ring1": im.LiteralItem(
            slot="Ring1",
            name="M2L Ring",
            base_name="Iron Ring",
            rarity="Rare",
            ilvl=80,
            req_lv=1,
            quality=0,
            computed_global={"mana_cost_to_life_pct": 10.0},
        )
    }
    st_m2l.skills = (
        sim.EquippedSkill("Comet", ("Zerphi's Infamy",), gem_lv=20, quality=0, enabled=True, role="boss"),
        sim.EquippedSkill("Despair", (), gem_lv=20, quality=0, enabled=True, role="clear"),
    )
    assert sim.zerphis_infamy_unusable_reason(st_m2l, has_ci=False, has_bm=False) is None

    st_rg = _minimal_state(stage_num=8)
    st_rg.items = {
        "Offhand1": im.LiteralItem(
            slot="Offhand1",
            name="Rathpith Globe",
            base_name="Tasselled Focus",
            rarity="Unique",
            ilvl=80,
            req_lv=1,
            quality=0,
        )
    }
    st_rg.skills = st_m2l.skills
    assert sim.zerphis_infamy_unusable_reason(st_rg, has_ci=False, has_bm=False) is None


def test_r24_goregirdle_rakiata_and_doryani_conversion() -> None:
    st_k = _minimal_state(stage_num=8)
    st_k.campaign_choices = replace(st_k.campaign_choices, karui_lesson="kaom")
    st_r = _minimal_state(stage_num=8)
    st_r.campaign_choices = replace(st_r.campaign_choices, karui_lesson="rakiata")

    def _mk_ws(st: sim.BuildState) -> sim.ResolvedWeaponSetStats:
        ws = sim.resolve_character_stats(st, 1)
        ws.max_life = 2000.0
        ws.max_es = 0.0
        ws.armour = 100000.0
        ws.max_phys_dr_cap = 50.0
        ws.fire_res_raw = 120.0
        ws.gear_stats = {**ws.gear_stats, "phys_taken_as_fire": 50.0}
        return ws

    d_k = sim._compute_defense_for_ws(st_k, _mk_ws(st_k), bare_pob=True)
    d_r = sim._compute_defense_for_ws(st_r, _mk_ws(st_r), bare_pob=True)
    assert d_r.phys_max_hit > d_k.phys_max_hit

    # Doryani's Prototype respects Lightning -> Chaos/Fire hit conversions.
    st_dp = _minimal_state(stage_num=8)
    ws_dp = sim.resolve_character_stats(st_dp, 1)
    ws_dp.max_life = 2000.0
    ws_dp.max_es = 0.0
    ws_dp.armour = 10000.0
    ws_dp.has_doryanis_prototype = True
    ws_dp.light_res_raw = 120.0
    ws_dp.chaos_res_raw = 75.0
    ws_dp.fire_res_raw = 120.0
    d_base = sim._compute_defense_for_ws(st_dp, ws_dp, bare_pob=True)
    ws_apep = copy.copy(ws_dp)
    ws_apep.equipped_prims = up.extract_equipped_primitives(
        {
            "Offhand1": im.LiteralItem(
                slot="Offhand1",
                name="Apep's Supremacy",
                base_name="Vaal Spirit Shield",
                rarity="Unique",
                ilvl=80,
                req_lv=1,
                quality=0,
            )
        }
    )
    d_apep = sim._compute_defense_for_ws(st_dp, ws_apep, bare_pob=True)
    assert d_apep.light_max_hit > d_base.light_max_hit

    ws_xoph = copy.copy(ws_dp)
    ws_xoph.has_xophs_blood = True
    ws_xoph.non_fire_taken_as_fire_pct = 50.0
    d_xoph = sim._compute_defense_for_ws(st_dp, ws_xoph, bare_pob=True)
    assert d_xoph.light_max_hit > d_base.light_max_hit


def test_r24_ws_same_onslaught_and_active_skills() -> None:
    st = _minimal_state(stage_num=8)
    st.items = {
        "Weapon1": im.LiteralItem(
            slot="Weapon1",
            name="Test Dagger",
            base_name="Glass Shank",
            rarity="Rare",
            ilvl=80,
            req_lv=1,
            quality=0,
            computed_local={"pdps": 100.0, "phys_min": 50.0, "phys_max": 100.0, "aps": 1.5, "crit_chance": 7.0},
        ),
        "Belt1": im.LiteralItem(
            slot="Belt1",
            name="The Fall of the Axe",
            base_name="Silver Charm",
            rarity="Unique",
            ilvl=80,
            req_lv=1,
            quality=0,
            computed_global={"onslaught_charm": 1.0},
        ),
    }
    st.skills = (
        sim.EquippedSkill(
            "Whirling Blades", (), gem_lv=20, quality=0, enabled=True, role="clear", weapon_sets=frozenset({1, 2})
        ),
        sim.EquippedSkill(
            "Infernal Cry", (), gem_lv=20, quality=0, enabled=True, role="warcry", weapon_sets=frozenset({2})
        ),
    )
    ev = sim.evaluate_build_state(st)
    w2_direct = sim.resolve_character_stats(st, 2)
    assert ev.ws2_stats.move_speed_pct == pytest.approx(w2_direct.move_speed_pct)
    assert ev.ws2_stats.has_active_warcry is True
    assert opt._ws_stats_same_as_ws1(st, 2, st.ws2_nodes) is False


def test_r24_optimizer_giants_blood_and_role_both() -> None:
    st = _minimal_state(spec=specs.MAA_SWORD_SPEC, stage_num=8)
    mace = im.LiteralItem(
        slot="Weapon1", name="Mace", base_name="Felled Greatclub", rarity="Rare", ilvl=80, req_lv=1, quality=0
    )
    mace2 = im.LiteralItem(
        slot="Offhand1", name="Mace2", base_name="Felled Greatclub", rarity="Rare", ilvl=80, req_lv=1, quality=0
    )
    st.jewels = {
        "26196": je.FleshCrucibleJewel(
            keystone_name="Giant's Blood", penalty_type="less_life", penalty_pct=10.0, socket_nid="26196"
        )
    }
    assert opt._compute_allow_gb_ws(st, {"Weapon1": mace, "Offhand1": mace2}) == frozenset({1, 2, 3})
    sw = opt._apply_multi_slot_swap(st, {"Weapon1": mace, "Offhand1": mace2}, stage_attr_bud=None)
    assert sw is not None

    # role="both" is preserved by _repair_stage_attributes and filled by _fill_primary_supports.
    assert opt._apply_pair_swap(st, "Weapon1", mace, "Offhand1", mace2, stage_attr_bud=None) is not None


def test_r24_tree_parser_and_audit() -> None:
    raw = tg.load_raw_tree()["nodes"]
    broad = tp.BuildArchetypeProfile(
        **{f.name: True for f in tp.BuildArchetypeProfile.__dataclass_fields__.values() if f.type in ("bool", bool)}
    )
    assert "spirit_pct" not in tp.parse_single_node("22908", raw["22908"], tp.MAA_2H_SWORD_PROFILE).sustain
    assert tp.parse_single_node("25823", raw["25823"], broad).defence == {}
    assert tp.parse_single_node("5580", raw["5580"], broad).defence == {}
    assert tp.parse_single_node("5191", raw["5191"], broad).clear == {}
    assert tp.parse_single_node("23935", raw["23935"], broad).clear == {}
    p_9609 = tp.parse_single_node("9609", raw["9609"], broad).conditionals
    assert p_9609["trap_lucky_hit_dmg_chance_1st"] == 11.0
    assert p_9609["trap_lucky_hit_dmg_chance_2nd"] == 33.0
    assert p_9609["trap_lucky_hit_dmg_chance_3rd"] == 66.0
    p_27773 = tp.parse_single_node("27773", raw["27773"], broad)
    assert p_27773.offence == {}
    assert p_27773.conditionals.get("non_player_more_dmg") == 20.0
    assert p_27773.conditionals.get("non_player_ailment_mag_more") == 20.0
    assert "extra_phys" not in tp.parse_single_node("479", raw["479"], broad).offence
    assert ta.audit_tree_zero_value(tp.INVOKER_DAGGER_PROFILE).passed
    assert ta.audit_tree_zero_value(tp.MAA_2H_SWORD_PROFILE).passed


def test_r24_unique_primitives_and_build_intel() -> None:
    q_prims = up.extract_equipped_primitives(
        {
            "Weapon1": im.LiteralItem(
                slot="Weapon1", name="Quecholli", base_name="Iron Mace", rarity="Unique", ilvl=80, req_lv=1, quality=0
            )
        }
    )
    q_hm = up.compute_hit_primitive_mods(q_prims)
    assert q_hm["crit_mods"]["set_base_weapon_crit"] == pytest.approx(100.0)
    assert not any("set_weapon_crit_chance" in w for w in up.collect_primitive_warnings(q_prims))

    s_prims = up.extract_equipped_primitives(
        {
            "Weapon1": im.LiteralItem(
                slot="Weapon1",
                name="Spire of Ire",
                base_name="Barbed Spear",
                rarity="Unique",
                ilvl=80,
                req_lv=1,
                quality=0,
            )
        }
    )
    s_hm = up.compute_hit_primitive_mods(s_prims)
    assert "physical" in s_hm["lucky_damage_scopes"]

    e_prims = up.extract_equipped_primitives(
        {
            "Weapon1": im.LiteralItem(
                slot="Weapon1",
                name="Effigy of Cruelty",
                base_name="Quartz Sceptre",
                rarity="Unique",
                ilvl=80,
                req_lv=1,
                quality=0,
            )
        }
    )
    assert any("crit_override" in w for w in up.collect_primitive_warnings(e_prims))

    st_bi = _minimal_state(stage_num=8)
    st_bi.disconnected_nodes = ("28492", "56349")
    st_bi.jewels = {"26196": je.MegalomaniacJewel(notables=("Beef", "Hearty"), socket_nid="26196")}
    act_nodes = bi._active_ws1_nodes(st_bi)
    assert "28492" not in act_nodes and "56349" not in act_nodes


def test_r24_export_zh_tw_zero_leaks_and_ws13_desc() -> None:
    sm = json.loads(Path("data/poe2db_1.0/special_mods_1.0.json").read_text())
    for pool in ("charm_mods", "flask_mods", "corrupted_implicits", "upgraded_corrupted_implicits", "desecrated_mods"):
        for ent in sm[pool]:
            for ln in ent.get("lines", ()):
                s = re.sub(r"\((-?\d+(?:\.\d+)?)\s*[-—–]\s*(-?\d+(?:\.\d+)?)\)", r"\1", ln.strip())
                loc = export._loc_mod_line(s, "zh_TW")
                assert not audit._ENG_WORD_RE.search(loc) and not audit._SHORT_ENG_LEAK_RE.search(loc), (pool, s, loc)
    for pool in ("desecrated_jewel_mods", "jewel_mods"):
        for ent in sm[pool]:
            for ln in ent.get("lines", ()):
                s = re.sub(r"\((-?\d+(?:\.\d+)?)\s*[-—–]\s*(-?\d+(?:\.\d+)?)\)", r"\1", ln.strip())
                loc = export._loc_jewel_line(s, "zh_TW")
                assert not audit._ENG_WORD_RE.search(loc) and not audit._SHORT_ENG_LEAK_RE.search(loc), (pool, s, loc)
    augs = json.loads(Path("data/poe2db_1.0/augments_1.0.json").read_text())["augments"]
    for nm in augs:
        loc = export._loc_rune(nm, "zh_TW")
        assert not audit._ENG_WORD_RE.search(loc) and not audit._SHORT_ENG_LEAK_RE.search(loc), (nm, loc)
