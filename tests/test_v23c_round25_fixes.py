"""Regression tests for all 37 Round 25 fixes."""

from __future__ import annotations

import math
from dataclasses import fields, replace
from pathlib import Path

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import (
    audit,
    sim,
    specs,
)
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import unique_primitives as up


def _minimal_state(
    archetype: str = "chayula_dagger",
    stage_num: int = 8,
    *,
    shared_nodes: tuple[str, ...] = (),
    extra_items: dict[str, im.LiteralItem] | None = None,
    skills: tuple[sim.EquippedSkill, ...] = (),
) -> sim.BuildState:
    spec = specs.MAA_SWORD_SPEC if archetype == "maa_sword" else specs.CHAYULA_DAGGER_SPEC
    stage = next(s for s in spec.stages if s.stage_num == stage_num)
    base_items: dict[str, im.LiteralItem] = {
        "Weapon1": im.LiteralItem(
            slot="Weapon1",
            name="Test Weapon",
            base_name="Glass Shank",
            rarity="Rare",
            ilvl=82,
            quality=20,
            affixes=(),
        )
    }
    if extra_items:
        base_items.update(extra_items)
    return sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id=spec.allowed_ascendancies[0] if spec.allowed_ascendancies else "",
        asc_nodes=(),
        shared_nodes=shared_nodes,
        ws1_nodes=(),
        ws2_nodes=(),
        ws3_nodes=(),
        disconnected_nodes=(),
        travel_map={},
        items=base_items,
        skills=skills,
        jewels={},
    )


def test_time_of_need_alt_quality_under_ci_and_zo() -> None:
    st = _minimal_state(
        shared_nodes=(sim.KS_CHAOS_INOCULATION,),
        extra_items={
            "BodyArmour1": im.LiteralItem(
                slot="BodyArmour1",
                name="ES Body",
                base_name="Silk Robe",
                rarity="Rare",
                ilvl=82,
                quality=20,
                affixes=(),
                computed_local={"es": 500.0},
            ),
            "Ring1": im.LiteralItem(
                slot="Ring1",
                name="Regen Ring",
                base_name="Iron Ring",
                rarity="Rare",
                ilvl=82,
                quality=0,
                affixes=(),
                computed_global={"life_regen_flat": 100.0},
            ),
            "Ring2": im.LiteralItem(
                slot="Ring2",
                name="ZO Ring",
                base_name="Iron Ring",
                rarity="Rare",
                ilvl=82,
                quality=0,
                affixes=(),
                computed_global={"life_regen_to_es": 1.0},
            ),
        },
        skills=(sim.EquippedSkill("Time of Need", (), 20, 20, frozenset({1, 2}), "utility", True, alt_quality=True),),
    )
    ws = sim.resolve_character_stats(st, 1)
    assert ws.chaos_inoculation is True
    assert ws.life_regen_eff_mult == pytest.approx(1.20)
    assert ws.es_regen_s == pytest.approx(120.0)
    assert ws.life_regen_s == pytest.approx(0.0)


def test_spirit_and_warcry_gemling_alt_quality_gating() -> None:
    coea_sp = cat.load_skill_spec("Cast on Elemental Ailment")
    coc_sp = cat.load_skill_spec("Cast on Critical")
    assert coea_sp.quality_res_eff_per_q == pytest.approx(0.0)
    assert coea_sp.alt_quality_res_eff_per_q == pytest.approx(0.02)
    assert coc_sp.quality_res_eff_per_q == pytest.approx(0.005)
    assert "alt_quality_crit_inc_per_q" in coc_sp.special_flags

    def _spirit_used(eq: sim.EquippedSkill) -> float:
        st = _minimal_state(skills=(eq,))
        ps, _lr, _ge, _le = sim._resolve_skill_reservation_entries(
            st, 1, tree_stats={}, gear_stats={}, equipped_prims=()
        )
        return math.ceil(ps[0].base_spirit / (1.0 + ps[0].inc_eff / 100.0))

    assert (
        _spirit_used(sim.EquippedSkill("Cast on Elemental Ailment", (), 20, 20, frozenset({1, 2}), "utility", True))
        == 100
    )
    assert (
        _spirit_used(
            sim.EquippedSkill(
                "Cast on Elemental Ailment", (), 20, 20, frozenset({1, 2}), "utility", True, alt_quality=True
            )
        )
        == 72
    )
    assert _spirit_used(sim.EquippedSkill("Cast on Critical", (), 20, 20, frozenset({1, 2}), "utility", True)) == 91

    # Intimidate alt_quality gates warcry speed (+40% at Q20 only when alt_quality=True)
    intimidate_sp = cat.load_skill_spec("Intimidate")
    assert intimidate_sp.mechanics.quality_warcry_speed_per_q == pytest.approx(2.0)
    prim = sim.EquippedSkill("Worldcutter", (), 20, 0, frozenset({1, 2}), "boss", True)
    st_def = _minimal_state(
        archetype="maa_sword",
        extra_items={
            "Weapon1": im.LiteralItem(
                slot="Weapon1", name="Sword", base_name="Greatsword", rarity="Rare", ilvl=82, quality=20, affixes=()
            )
        },
        skills=(
            prim,
            sim.EquippedSkill("Intimidate", (), 20, 20, frozenset({1, 2}), "utility", True, alt_quality=False),
        ),
    )
    st_alt = _minimal_state(
        archetype="maa_sword",
        extra_items={
            "Weapon1": im.LiteralItem(
                slot="Weapon1", name="Sword", base_name="Greatsword", rarity="Rare", ilvl=82, quality=20, affixes=()
            )
        },
        skills=(
            prim,
            sim.EquippedSkill("Intimidate", (), 20, 20, frozenset({1, 2}), "utility", True, alt_quality=True),
        ),
    )
    mon = sim._monster_for_context(st_def.stage, "boss")
    tl_def = sim._select_timeline_skills(st_def, sim.resolve_character_stats(st_def, 1), mon, "boss", 10.0, None)
    tl_alt = sim._select_timeline_skills(st_alt, sim.resolve_character_stats(st_alt, 1), mon, "boss", 10.0, None)
    assert tl_def is not None and tl_alt is not None
    assert tl_def["warcry_entries"][0]["use_s"] == pytest.approx(0.80)
    assert tl_alt["warcry_entries"][0]["use_s"] == pytest.approx(0.80 / 1.40)


def test_effective_skill_cooldown_uses_expert_planning() -> None:
    st_ep = _minimal_state(shared_nodes=("58418",))
    ws_ep = sim.resolve_character_stats(st_ep, 1)
    for sk in (
        "Rending Dash",
        "Shroud",
        "Batwing Brume",
        "Blade Conduit",
        "Assassin's Mark",
        "Bloodhound's Mark",
        "Infernal Cry",
        "Blood Rage",
    ):
        assert sim._effective_skill_cooldown_uses(cat.load_skill_spec(sk), (), ws_ep) == 2, sk
    assert sim._effective_skill_cooldown_uses(cat.load_skill_spec("Unbound Avatar"), (), ws_ep) == 1
    assert (
        sim._effective_skill_cooldown_uses(cat.load_skill_spec("Comet"), (cat.get_support_effect("Hourglass"),), ws_ep)
        == 2
    )
    assert (
        sim._effective_skill_cooldown_uses(
            cat.load_skill_spec("Comet"), (cat.get_support_effect("Zarokh's Refrain"),), ws_ep
        )
        == 2
    )
    assert cat.load_skill_spec("Assassin's Mark").cast_time_s == pytest.approx(0.50)
    assert cat.load_skill_spec("Bloodhound's Mark").cast_time_s == pytest.approx(0.50)


def test_doryanis_prototype_armour_to_ele_pmfh_and_per_dest_taken() -> None:
    def _dsum_dp(
        *,
        extra_ts: dict[str, float] | None = None,
        extra_items: dict[str, im.LiteralItem] | None = None,
        karui_lesson: str = "kaom",
    ) -> mech.DefenseSummary:
        ts_e = dict(extra_ts or {})
        it_e = dict(extra_items or {})
        it_e["BodyArmour1"] = im.LiteralItem(
            slot="BodyArmour1",
            name="Doryani's Prototype",
            base_name="Iron Cuirass",
            rarity="Unique",
            ilvl=82,
            quality=20,
            affixes=(),
            computed_local={"armour": 20000.0},
            computed_global={
                "flat_life": 3000.0,
                "es": 1000.0,
                "fire_res": 120.0,
                "cold_res": 120.0,
                "light_res": 120.0,
                "chaos_res": 50.0,
            },
        )
        st = _minimal_state(extra_items=it_e)
        st.campaign_choices = replace(st.campaign_choices, karui_lesson=karui_lesson)
        ws = sim.resolve_character_stats(st, 1)
        if ts_e:
            ws = replace(ws, tree_stats={**ws.tree_stats, **ts_e})
        return sim._compute_defense_for_ws(st, ws, bare_pob=True)

    dp_rak = _dsum_dp(karui_lesson="rakiata")
    dp_rak_ts15 = _dsum_dp(karui_lesson="rakiata", extra_ts={"armour_to_ele": 15.0})
    _p_dp = dp_rak.total_hit_pool
    _ar_100 = dp_rak.armour
    _ar_115 = dp_rak.armour * 1.15
    _exp_100 = min(10.0 * _p_dp, _p_dp + 0.5 * (math.sqrt(_p_dp * _p_dp + 0.4 * _p_dp * _ar_100) - _p_dp))
    _exp_115 = min(10.0 * _p_dp, _p_dp + 0.5 * (math.sqrt(_p_dp * _p_dp + 0.4 * _p_dp * _ar_115) - _p_dp))
    assert dp_rak.light_max_hit > _exp_100 + 100.0
    assert dp_rak.light_max_hit == pytest.approx(_exp_115, rel=1e-6)
    assert dp_rak_ts15.light_max_hit > dp_rak.light_max_hit + 100.0

    # Shifted L->P with PMFH + phys_dmg_taken_inc_pct via equipped unique primitive mock
    st_lp = _minimal_state(
        extra_items={
            "BodyArmour1": im.LiteralItem(
                slot="BodyArmour1",
                name="Doryani's Prototype",
                base_name="Iron Cuirass",
                rarity="Unique",
                ilvl=82,
                quality=20,
                affixes=(),
                computed_local={"armour": 20000.0, "evasion": 40000.0},
                computed_global={"flat_life": 3000.0, "es": 1000.0},
            ),
        }
    )
    _ws_lp0 = sim.resolve_character_stats(st_lp, 1)
    _lp_pm = {**(_ws_lp0.def_primitive_mods or {}), "damage_taken_as": (("lightning", "physical", 50.0, False),)}
    ws_lp = replace(_ws_lp0, def_primitive_mods=_lp_pm)
    ws_pmfh = replace(ws_lp, protect_me_from_harm=True)
    ws_pinc = replace(ws_lp, def_primitive_mods={**_lp_pm, "phys_dmg_taken_inc_pct": 50.0})
    d_lp = sim._compute_defense_for_ws(st_lp, ws_lp, bare_pob=True)
    d_pmfh = sim._compute_defense_for_ws(st_lp, ws_pmfh, bare_pob=True)
    d_pinc = sim._compute_defense_for_ws(st_lp, ws_pinc, bare_pob=True)
    assert d_pmfh.light_max_hit > d_lp.light_max_hit + 500.0
    assert d_pinc.light_max_hit < d_lp.light_max_hit - 500.0


def test_edyrns_tusks_no_double_count_and_additive_dmg_taken_red() -> None:
    prims = up.extract_equipped_primitives(
        {
            "BodyArmour1": im.LiteralItem(
                slot="BodyArmour1",
                name="Edyrn's Tusks",
                base_name="Iron Cuirass",
                rarity="Unique",
                ilvl=82,
                quality=0,
                affixes=(),
            )
        }
    )
    dm = up.compute_defense_primitive_mods(prims, context="boss")
    assert dm["dmg_taken_red_pct"] == pytest.approx(8.0)

    st = _minimal_state()
    ws0 = sim.resolve_character_stats(st, 1)
    ws_inc = replace(ws0, increased_damage_taken=20.0, dmg_taken_red_pct=0.0)
    ws_add = replace(ws0, increased_damage_taken=20.0, dmg_taken_red_pct=8.0)
    ehp_inc = sim._estimate_pob2_total_ehp(
        sim._compute_defense_for_ws(st, ws_inc, bare_pob=True), ws_inc, is_campaign=False
    )
    ehp_add = sim._estimate_pob2_total_ehp(
        sim._compute_defense_for_ws(st, ws_add, bare_pob=True), ws_add, is_campaign=False
    )
    assert ehp_add / ehp_inc == pytest.approx(1.20 / 1.12, rel=1e-6)


def test_collect_primitive_warnings_includes_skill_cost_and_spirit() -> None:
    matsya_w = up.collect_primitive_warnings(
        up.extract_equipped_primitives(
            {
                "Weapon1": im.LiteralItem(
                    slot="Weapon1",
                    name="Matsya",
                    base_name="Iron Quarterstaff",
                    rarity="Unique",
                    ilvl=80,
                    quality=0,
                    affixes=(),
                )
            }
        )
    )
    assert any("skill_cost_and_spirit:spirit_reservation_mult" in w for w in matsya_w)

    motc_w = up.collect_primitive_warnings(
        up.extract_equipped_primitives(
            {
                "Helmet1": im.LiteralItem(
                    slot="Helmet1",
                    name="Mind of the Council",
                    base_name="Iron Circlet",
                    rarity="Unique",
                    ilvl=80,
                    quality=0,
                    affixes=(),
                )
            }
        )
    )
    assert any("skill_cost_and_spirit:extra_max_mana_cost_pct" in w for w in motc_w)


def test_giants_blood_optimizer_sites() -> None:
    mace = im.LiteralItem(
        slot="Weapon1", name="Mace", base_name="Felled Greatclub", rarity="Rare", ilvl=82, quality=20, affixes=()
    )
    shield = im.LiteralItem(
        slot="Offhand1",
        name="Shield",
        base_name="Blacksteel Tower Shield",
        rarity="Rare",
        ilvl=82,
        quality=20,
        affixes=(),
    )
    st_gb = _minimal_state(
        archetype="maa_sword",
        shared_nodes=(sim.KS_GIANTS_BLOOD,),
        extra_items={
            "Weapon1": mace,
            "Offhand1": shield,
            "Weapon2": mace.model_copy(update={"slot": "Weapon2"})
            if hasattr(mace, "model_copy")
            else im.LiteralItem(
                slot="Weapon2",
                name="Mace2",
                base_name="Felled Greatclub",
                rarity="Rare",
                ilvl=82,
                quality=20,
                affixes=(),
            ),
            "Offhand2": im.LiteralItem(
                slot="Offhand2",
                name="Shield2",
                base_name="Blacksteel Tower Shield",
                rarity="Rare",
                ilvl=82,
                quality=20,
                affixes=(),
            ),
        },
    )
    assert 1 in opt._compute_allow_gb_ws(st_gb, st_gb.items)
    assert 2 in opt._compute_allow_gb_ws(st_gb, st_gb.items)


def test_tree_parser_trap_hazard_conditionals() -> None:
    import json

    all_true_kw = {f.name: True for f in fields(tp.BuildArchetypeProfile) if f.type is bool or f.type == "bool"}
    all_true = tp.BuildArchetypeProfile(**all_true_kw)
    raw_nodes = json.loads(Path("data/reference/tree-1.0.0.json").read_text(encoding="utf-8"))["nodes"]

    p47994 = tp.parse_single_node("47994", raw_nodes["47994"], all_true)
    assert "ailment_mag_inc" not in p47994.offence
    assert "stealth_or_darkness_utility" not in p47994.utility
    assert "trap_ailment_mag_cond" in p47994.conditionals
    assert "trap_trigger_dmg_cond" in p47994.conditionals

    p37688 = tp.parse_single_node("37688", raw_nodes["37688"], all_true)
    assert "stealth_or_darkness_utility" not in p37688.utility
    assert p37688.conditionals["trap_rearm_chance_cond"] == pytest.approx(70.0)

    p29726 = tp.parse_single_node("29726", raw_nodes["29726"], all_true)
    assert "on_kill_utility" not in p29726.clear
    assert p29726.conditionals["trap_cooldown_use_on_kill"] == pytest.approx(10.0)

    p60273 = tp.parse_single_node("60273", raw_nodes["60273"], all_true)
    assert "slow_magnitude_inc" not in p60273.utility
    assert p60273.conditionals["hazard_slow_magnitude_inc"] == pytest.approx(30.0)


def test_zh_tw_templates_from_nothing_and_desecrated_mods() -> None:
    rath = exp._loc_mod_line(
        "Non-Channelling Skills have 1% increased Spell Critical Hit Chance per 100 maximum Life", "zh_TW"
    )
    assert "每100最大生命" in rath and "1%" in rath
    howa = exp._loc_mod_line("1% increased Attack Speed per 20 Dexterity", "zh_TW")
    assert "每20點敏捷" in howa and "1%" in howa
    howa_dmg = exp._loc_mod_line("Adds 1 to 10 Lightning Damage to Attacks per 20 Intelligence", "zh_TW")
    assert "每20點智慧" in howa_dmg and "1至10" in howa_dmg
    qotf = exp._loc_mod_line(
        "Increases Movement Speed by 25%, plus 1% per 600 Evasion Rating, up to a maximum of 75%", "zh_TW"
    )
    assert "每600點閃避值" in qotf and "額外增加1%" in qotf
    pg = exp._loc_mod_line("1% increased Spirit Reservation Efficiency of Buff Skills per 100 Maximum Life", "zh_TW")
    assert "每100最大生命" in pg and "1%" in pg

    fn = exp._loc_jewel_line(
        "Passives in Radius of Passive Skill can be Allocated without being connected to your tree", "zh_TW"
    )
    assert audit._ENG_WORD_RE.findall(fn) == []

    for line in (
        "Projectile Attacks have a 8% chance to fire two additional Projectiles while moving",
        "15% increased Attack Damage while on Low Life",
        "15% increased Spell Damage while on Full Energy Shield",
        "26% increased Cast Speed while on Full Mana",
        "60% increased Damage while at least 5 Buried Blades are in your Presence",
    ):
        zh = exp._loc_mod_line(line, "zh_TW")
        assert "於 於" not in zh, zh
        assert "two" not in zh.lower(), zh
        assert "火焰 two" not in zh, zh
        assert audit._ENG_WORD_RE.findall(zh) == [], zh
