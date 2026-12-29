"""Regression tests for Wave 21 Round-2 PR #130 review fixes."""

from __future__ import annotations

import copy
import dataclasses

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs


def _make_weapon(
    name: str = "Test Blade",
    base: str = "Greatsword",
    *,
    global_stats: dict[str, float] | None = None,
) -> im.LiteralItem:
    return im.LiteralItem(
        slot="Weapon1",
        name=name,
        base_name=base,
        rarity="Rare",
        ilvl=82,
        quality=0,
        computed_local={"phys_min": 100.0, "phys_max": 200.0, "crit": 8.0, "aps": 1.4},
        computed_global=dict(global_stats or {}),
    )


def _make_state(
    *,
    items: dict[str, im.LiteralItem] | None = None,
    skills: tuple[sim.EquippedSkill, ...] = (),
    tier: str = "chase",
) -> sim.BuildState:
    spec = specs.get_build_spec("maa_sword")
    stage = next(s for s in spec.stages if s.tier == tier)
    return sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id=spec.allowed_ascendancies[0],
        asc_nodes=(),
        items=dict(items if items is not None else {"Weapon1": _make_weapon()}),
        skills=skills or (sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, role="boss"),),
    )


def test_culmination_no_self_combo_and_resets_on_use() -> None:
    # Solo skill with Culmination II: must NOT generate Combo from its own hits!
    st_solo = _make_state(
        skills=(sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, supports=("Culmination II",), role="boss"),)
    )
    ws_solo = sim.resolve_character_stats(st_solo, 2)
    m = mech.monster_stats(82, "pinnacle")
    s_solo = sim._select_timeline_skills(st_solo, ws_solo, m, "boss", 10.0, None)
    assert s_solo is not None
    assert "Cyclone" in s_solo["culm_skills"]
    # Compare solo Cyclone w/ Culmination II vs plain Cyclone -> identical DPS
    st_plain = _make_state(skills=(sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, role="boss"),))
    rep_culm, _ = sim.simulate_timeline(st_solo, ws_solo, "boss")
    rep_plain, _ = sim.simulate_timeline(st_plain, sim.resolve_character_stats(st_plain, 2), "boss")
    assert rep_culm.dps == pytest.approx(rep_plain.dps, rel=1e-6)

    # Direct step check: other melee attack builds Culmination combo, using Cyclone consumes & resets to 0
    s_solo["culm_combo"]["Cyclone"] = 5
    s_solo["culm_combo_last_t"]["Cyclone"] = 1.0
    s_solo["t"] = 2.0
    cyc = st_solo.skills[0]
    meta = (
        sim.cat.load_skill_spec("Cyclone"),
        (sim.cat.get_support_effect("Culmination II"),),
        False,
        (0.0, 0.0),
        False,
        False,
        False,
        0,
        0,
        0,
        False,
        (0, 1.0),
        (0, 1.0),
        frozenset(),
        1.0,
        None,
        1.0,
        0,
        sim._build_skill_hit_template(ws_solo, cyc, context="boss"),
        0,
        0.0,
        False,
        0.0,
        0.0,
    )
    cond = (
        False,
        0.0,
        False,
        0.0,
        0.0,
        0.0,
        False,
        False,
        False,
        False,
        False,
        False,
        False,
        False,
        True,
        False,
        1.0,
        0.0,
        1.0,
        0,
        0.0,
        1.0,
        0.0,
        False,
        False,
        0.0,
    )
    bh_boosted, *_ = sim._evaluate_step_hit(s_solo, cyc, meta, cond)
    assert s_solo["culm_combo"]["Cyclone"] == 0
    bh_reset, *_ = sim._evaluate_step_hit(s_solo, cyc, meta, cond)
    assert bh_boosted.total_post_mit == pytest.approx(bh_reset.total_post_mit * 1.20, rel=1e-5)

    # Expiry after 6s without Combo generation
    s_solo["culm_combo"]["Cyclone"] = 10
    s_solo["culm_combo_last_t"]["Cyclone"] = 0.0
    s_solo["t"] = 6.5
    bh_exp, *_ = sim._evaluate_step_hit(s_solo, cyc, meta, cond)
    assert bh_exp.total_post_mit == pytest.approx(bh_reset.total_post_mit, rel=1e-6)


def test_conditional_supports_no_unconditional_inflation() -> None:
    st = _make_state(items={"Weapon1": _make_weapon(global_stats={"extra_fire": 100.0})})
    ws = sim.resolve_character_stats(st, 2)
    m = mech.monster_stats(82, "pinnacle")
    eq_plain = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0)
    tpl_p = sim._build_skill_hit_template(ws, eq_plain, context="clear")
    h_p = sim._evaluate_template_hit(tpl_p, ws, eq_plain, m, context="clear")

    # Rising Tempest: 0x with 0 recent elemental skill types, 1.12x with 1, 1.24x with 2
    eq_rt = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, supports=("Rising Tempest",))
    tpl_rt = sim._build_skill_hit_template(ws, eq_rt, context="clear")
    h_rt0 = sim._evaluate_template_hit(tpl_rt, ws, eq_rt, m, context="clear", recent_ele_skill_types=0)
    h_rt1 = sim._evaluate_template_hit(tpl_rt, ws, eq_rt, m, context="clear", recent_ele_skill_types=1)
    h_rt2 = sim._evaluate_template_hit(tpl_rt, ws, eq_rt, m, context="clear", recent_ele_skill_types=2)
    assert h_rt0.post_fire == pytest.approx(h_p.post_fire, rel=1e-6)
    assert h_rt1.post_fire == pytest.approx(h_p.post_fire * 1.12, rel=1e-5)
    assert h_rt2.post_fire == pytest.approx(h_p.post_fire * 1.24, rel=1e-5)

    # Dismember I, Window of Opportunity II, Behead II, Armour Explosion (no break source) give NO free damage boost
    for sname in ("Dismember I", "Window of Opportunity II", "Behead II", "Armour Explosion"):
        eq_s = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, supports=(sname,))
        tpl_s = sim._build_skill_hit_template(ws, eq_s, context="clear")
        h_s = sim._evaluate_template_hit(tpl_s, ws, eq_s, m, context="clear")
        assert h_s.total_post_mit == pytest.approx(h_p.total_post_mit, rel=1e-6), f"{sname} inflated damage"

    # Upheaval on non-fissure skill keeps its -20% dmg / -20% speed penalty without free +25% bonus
    eq_up = sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, supports=("Upheaval",))
    tpl_up = sim._build_skill_hit_template(ws, eq_up, context="clear")
    assert tpl_up.base_global_more == pytest.approx(tpl_p.base_global_more * 0.80, rel=1e-5)


def test_special_affix_empty_values_and_tampered_text_fail_closed() -> None:
    base_it = im.LiteralItem(
        slot="Weapon2",
        name="Test Blade",
        base_name="Greatsword",
        rarity="Rare",
        ilvl=82,
        quality=20,
    )
    # Ranged Essence mod with empty values -> MUST fail closed
    empty_vals = copy.copy(base_it)
    empty_vals.affixes = [
        im.ValidatedAffix(
            table="Two Hand Swords",
            mod_name="EssenceDamageasExtraPhysical2H",
            gen="P",
            level=72,
            families=("EssenceExtraPhys",),
            values=(),
            text="Gain 29% of Damage as Extra Physical Damage",
            affix_tier=1,
            is_essence=True,
        )
    ]
    assert sim.validate_rare_affix_integrity(empty_vals, "Weapon2")

    # Tampered text value contradicting range / values -> MUST fail closed
    tampered = copy.copy(base_it)
    tampered.affixes = [
        im.ValidatedAffix(
            table="Two Hand Swords",
            mod_name="EssenceDamageasExtraPhysical2H",
            gen="P",
            level=72,
            families=("EssenceExtraPhys",),
            values=(29.0,),
            text="Gain 99% of Damage as Extra Physical Damage",
            affix_tier=1,
            is_essence=True,
        )
    ]
    assert sim.validate_rare_affix_integrity(tampered, "Weapon2")

    # Valid non-ranged Desecrated mod (`+1 to Level of all Skills`, values=()) -> MUST pass
    valid_fixed = im.LiteralItem(
        slot="Amulet1", name="Test Amu", base_name="Solar Amulet", rarity="Rare", ilvl=82, quality=0
    )
    valid_fixed.affixes = [
        im.ValidatedAffix(
            table="Amulets",
            mod_name="AbyssModAmuletUlamanSuffixGlobalLevelOfSkillGems",
            gen="S",
            level=65,
            families=("AllSkills",),
            values=(),
            text="+1 to Level of all Skills",
            affix_tier=1,
            is_desecrated=True,
        )
    ]
    assert sim.validate_rare_affix_integrity(valid_fixed, "Amulet1") == []


def test_integer_jewel_rolls_and_adorned_export_roundtrip() -> None:
    assert opt._roll_value_in_range(2.0, 3.0, 0.75) == 2.0
    assert opt._roll_value_in_range(13.0, 127.0, 0.5) == 70.0
    assert opt._roll_value_in_range(3.0, 29.0, 0.8) == 23.0
    # Non-integer range (1.0, 1.5) stays fractional
    assert opt._roll_value_in_range(1.0, 1.5, 0.5) == pytest.approx(1.25)

    geom = je.get_default_geometry()
    s0 = min(geom.regular_jewel_sockets)
    atd_frac = je.AgainstTheDarknessJewel(
        socket_nid=s0,
        mods=(
            je.AgainstTheDarknessModRoll("small_chaos_res", 2.75),
            je.AgainstTheDarknessModRoll("small_cold_res", 3.0),
        ),
    )
    assert any("must be an integer" in e for e in je.validate_jewel_mechanics(atd_frac, geom))

    adj = je.TheAdornedJewel(effect_pct=100.0, socket_nid=s0)
    assert je.deserialize_jewel_dict(je.serialize_jewel_dict(adj)) == adj
    assert se.deserialize_jewel(se.serialize_jewel(adj)) == adj
    pob_txt = se.format_pob2_jewel(adj)
    assert "100% increased Effect of Jewel Socket Passive Skills containing Corrupted Magic Jewels" in pob_txt
    assert "Corrupted Rare Jewels" not in pob_txt

    adj_cult = je.TheAdornedJewel(
        effect_pct=100.0,
        rare_effect_pct=23.0,
        is_cultivated=True,
        cultivated_penalty_key="reduced_fire_dmg",
        cultivated_penalty_value=12.0,
        socket_nid=s0,
    )
    assert je.deserialize_jewel_dict(je.serialize_jewel_dict(adj_cult)) == adj_cult
    assert se.deserialize_jewel(se.serialize_jewel(adj_cult)) == adj_cult
    pob_cult = se.format_pob2_jewel(adj_cult)
    assert "23% increased Effect of Jewel Socket Passive Skills containing Corrupted Rare Jewels" in pob_cult
    assert "12% reduced Fire Damage" in pob_cult
    assert "Corrupted Magic Jewels" not in pob_cult


def test_make_seed_state_preserves_ele_to_chaos_capability_unique() -> None:
    spec = specs.get_build_spec("monk_dagger")
    late_stage = next(s for s in spec.stages if s.tier == "late")
    chase_stage = next(s for s in spec.stages if s.tier == "chase")
    osin_ring = im.LiteralItem(
        slot="Ring2",
        name="Original Sin",
        base_name="Amethyst Ring",
        rarity="Unique",
        ilvl=82,
        quality=0,
        computed_global={"ele_to_chaos_100": 1.0},
    )
    tri_dagger = im.LiteralItem(
        slot="Weapon1",
        name="Late Hexed Blade",
        base_name="Hexed Blade",
        rarity="Rare",
        ilvl=82,
        quality=20,
        computed_local={"phys_min": 20.0, "phys_max": 40.0, "edps": 500.0, "pdps": 60.0, "crit": 15.0, "aps": 1.8},
    )
    prev_state = sim.BuildState(
        spec=spec,
        stage=late_stage,
        ascendancy_id=spec.allowed_ascendancies[0],
        asc_nodes=(),
        items={"Weapon1": tri_dagger, "Ring2": osin_ring},
        skills=(sim.EquippedSkill("Blade of Night", gem_lv=20, quality=20, role="clear"),),
    )
    prev_res = opt.UnifiedStageResult(
        stage_num=late_stage.stage_num,
        stage_name=late_stage.name,
        state=prev_state,
        sim=sim.evaluate_build_state(prev_state),
        search_metadata={"selected_armour_archetype": spec.default_armour_archetypes[0]},
    )
    seed_st, _, _, _ = opt._make_seed_state(spec, chase_stage, prev_res, opt.OptimizerConfig(mode="full"))
    r2 = seed_st.items.get("Ring2")
    assert r2 is not None and r2.rarity == "Unique" and r2.name == "Original Sin"
    assert float((r2.computed_global or {}).get("ele_to_chaos_100", 0.0) or 0.0) >= 1.0


def test_culmination_timeline_requires_landed_other_melee_attack(monkeypatch: pytest.MonkeyPatch) -> None:
    st_culm = _make_state(
        skills=(
            sim.EquippedSkill("Rending Dash", gem_lv=20, quality=0, supports=("Culmination II",), role="boss"),
            sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, role="utility"),
        )
    )
    st_plain = _make_state(
        skills=(
            sim.EquippedSkill("Rending Dash", gem_lv=20, quality=0, role="boss"),
            sim.EquippedSkill("Cyclone", gem_lv=20, quality=0, role="utility"),
        )
    )
    ws_culm = sim.resolve_character_stats(st_culm, 2)
    ws_plain = sim.resolve_character_stats(st_plain, 2)
    # Normal accuracy: Cyclone lands strikes while Rending Dash is on CD, boosting Rending Dash via Culmination II.
    rep_hit_culm, _ = sim.simulate_timeline(st_culm, ws_culm, "boss")
    rep_hit_plain, _ = sim.simulate_timeline(st_plain, ws_plain, "boss")
    assert rep_hit_culm.dps > rep_hit_plain.dps

    # Zero hit chance on feeder Cyclone: must generate 0 Combo so Culmination II gives 0 extra DPS.
    orig_step = sim._evaluate_step_hit

    def _miss_cyclone(s, active_eq, meta, cond):  # type: ignore[no-untyped-def]
        bh, g_sc, h_pre_p, h_pp, h_pc, h_pf, h_pl, h_pch, h_tot = orig_step(s, active_eq, meta, cond)
        if active_eq.name == "Cyclone":
            bh = dataclasses.replace(bh, hit_chance=0.0)
            return bh, g_sc, h_pre_p, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
        return bh, g_sc, h_pre_p, h_pp, h_pc, h_pf, h_pl, h_pch, h_tot

    monkeypatch.setattr(sim, "_evaluate_step_hit", _miss_cyclone)
    rep_miss_culm, _ = sim.simulate_timeline(st_culm, ws_culm, "boss")
    rep_miss_plain, _ = sim.simulate_timeline(st_plain, ws_plain, "boss")
    assert rep_miss_culm.dps == pytest.approx(rep_miss_plain.dps, rel=1e-6)


def test_rising_tempest_timeline_uses_gem_tags_at_use_time() -> None:
    assert sim._skill_ele_types("Comet") == ("cold",)
    cold_w = _make_weapon(global_stats={"extra_cold": 100.0})
    st_rt = _make_state(
        items={"Weapon1": cold_w},
        skills=(sim.EquippedSkill("Comet", gem_lv=20, quality=0, supports=("Rising Tempest",), role="boss"),),
    )
    st_plain = _make_state(
        items={"Weapon1": cold_w},
        skills=(sim.EquippedSkill("Comet", gem_lv=20, quality=0, role="boss"),),
    )
    ws_rt = dataclasses.replace(sim.resolve_character_stats(st_rt, 2), max_mana=10000.0, mana_regen_s=5000.0)
    ws_plain = dataclasses.replace(sim.resolve_character_stats(st_plain, 2), max_mana=10000.0, mana_regen_s=5000.0)
    rep_rt, hit_rt = sim.simulate_timeline(st_rt, ws_rt, "boss")
    rep_plain, hit_plain = sim.simulate_timeline(st_plain, ws_plain, "boss")
    assert hit_rt is not None and hit_plain is not None
    assert hit_plain.post_cold > 0.0
    # Recorded at use time before initial hit -> Comet itself immediately gets 1.12x cold damage.
    assert hit_rt.post_cold == pytest.approx(hit_plain.post_cold * 1.12, rel=1e-5)
    assert rep_rt.dps > rep_plain.dps


def test_special_affix_non_finite_values_fail_closed() -> None:
    sp_cands = sim._special_mod_entries_index()[1]["EssenceDamageasExtraPhysical2H"]
    _, rngs, lines_t = sp_cands[0]
    text = "Gain 29% of Damage as Extra Physical Damage"
    base_it = im.LiteralItem(
        slot="Weapon2",
        name="Test Blade",
        base_name="Greatsword",
        rarity="Rare",
        ilvl=82,
        quality=20,
    )
    for bad_v in (float("nan"), float("inf"), float("-inf")):
        assert sim._validate_special_affix_text(text, lines_t, rngs, (bad_v,)) is False
        bad_it = copy.copy(base_it)
        bad_it.affixes = [
            im.ValidatedAffix(
                table="Two Hand Swords",
                mod_name="EssenceDamageasExtraPhysical2H",
                gen="P",
                level=72,
                families=("EssenceExtraPhys",),
                values=(bad_v,),
                text=text,
                affix_tier=1,
                is_essence=True,
            )
        ]
        assert sim.validate_rare_affix_integrity(bad_it, "Weapon2")
