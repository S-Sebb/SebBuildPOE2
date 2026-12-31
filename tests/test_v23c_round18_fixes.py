"""Regression tests for Wave 23c Round 18 bug fixes."""

from __future__ import annotations

import json
import math
from dataclasses import replace

import pytest

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs_u
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified import specs as uspecs
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified import uniques_engine as ue


def _make_item(
    slot: str,
    name: str,
    base_name: str,
    rarity: str = "Rare",
    **kw,
) -> im.LiteralItem:
    return im.LiteralItem(slot=slot, rarity=rarity, name=name, base_name=base_name, ilvl=82, quality=0, **kw)


def test_r18_zerphis_infamy_ignores_zero_mana_lifetap() -> None:
    spec = uspecs.get_build_spec("maa_sword")
    stage = uspecs.DEFAULT_STAGES[7]
    st = sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id="",
        asc_nodes=(),
        shared_nodes=(),
        ws1_nodes=(),
        ws2_nodes=(),
        items={},
        skills=(
            sim.EquippedSkill("Worldcutter", ("Zerphi's Infamy",), 20, 0, frozenset({2}), "boss", True),
            sim.EquippedSkill("Herald of Ice", ("Lifetap",), 20, 0, frozenset({1, 2}), "herald", True),
        ),
    )
    err = sim.zerphis_infamy_unusable_reason(st, has_ci=False, has_bm=False)
    assert err is not None
    assert err[0] == "ZERPHIS_INFAMY_UNUSABLE"


def test_r18_prim_mana_regen_delta_initialized_without_prims(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = uspecs.get_build_spec("chayula_dagger")
    stage = uspecs.DEFAULT_STAGES[7]
    bases = cat.all_base_items()
    helm_base = next(b.base_name for b in bases.values() if b.item_class == "Helmets")
    adonia = _make_item(
        "Helm1",
        "Adonia's Ego",
        helm_base,
        rarity="Unique",
        computed_global={"uncapped_cold_res_to_es": 1.0},
    )
    st = sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id="",
        asc_nodes=(),
        shared_nodes=(sim.KS_ELDRITCH_BATTERY,),
        ws1_nodes=(),
        ws2_nodes=(),
        items={"Helm1": adonia},
        skills=(),
    )
    monkeypatch.setattr(up, "extract_equipped_primitives", lambda *a, **kw: ())
    res = sim.resolve_character_stats(st, weapon_set=1)
    assert math.isfinite(res.mana_regen_s)


def test_r18_xophs_blood_applies_in_compute_defense_for_ws() -> None:
    spec = uspecs.get_build_spec("maa_sword")
    stage = uspecs.DEFAULT_STAGES[7]
    st = sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id="",
        asc_nodes=(),
        shared_nodes=(),
        ws1_nodes=(),
        ws2_nodes=(),
        items={},
        skills=(),
    )
    base_ws = sim.resolve_character_stats(st, weapon_set=1)
    base_ws = replace(
        base_ws,
        max_life=2000.0,
        max_es=0.0,
        armour=0.0,
        evasion_base=0.0,
        evasion_pre_pmfh=0.0,
        evasion_effective=0.0,
        fire_res_raw=145.0,
        cold_res_raw=105.0,
        light_res_raw=105.0,
        chaos_res_raw=0.0,
        max_fire_res=85.0,
        max_cold_res=75.0,
        max_light_res=75.0,
        max_chaos_res=75.0,
        has_xophs_blood=False,
        non_fire_taken_as_fire_pct=0.0,
    )
    xb_ws = replace(base_ws, has_xophs_blood=True, non_fire_taken_as_fire_pct=20.0)
    d_base = sim._compute_defense_for_ws(st, base_ws, self_cursed=False, bare_pob=True)
    d_xb = sim._compute_defense_for_ws(st, xb_ws, self_cursed=False, bare_pob=True)
    assert d_xb.phys_max_hit > d_base.phys_max_hit
    assert d_xb.chaos_max_hit > d_base.chaos_max_hit


def test_r18_cached_skill_bar_legality_uses_keyword_weapon_sets() -> None:
    # PoB2 0.28.1 CalcSetup.lua counts enabled gem attribute requirements globally across both Weapon Sets.
    sig = (("Lightning Arrow", (), 20, 0, True, False, frozenset({1})),)
    _errs, _slots, ws_reqs = sim._cached_skill_bar_legality(sig, 90, 5, 10)
    assert ws_reqs[1] == ws_reqs[2] == (0, 157, 0)


def test_r18_infernal_step_ws_inheritance() -> None:
    spec = uspecs.get_build_spec("maa_sword")
    stage = uspecs.DEFAULT_STAGES[7]
    bases = cat.all_base_items()
    sword_base = next(b.base_name for b in bases.values() if b.item_class == "Two Hand Swords")
    shield_base = next(b.base_name for b in bases.values() if b.item_class in im.SHIELD_CLASSES)
    oro = _make_item("Weapon1", "Oro's Sacrifice", sword_base, rarity="Unique")
    sh = _make_item("Offhand2", "Plain Shield", shield_base, rarity="Rare")

    st_ws2 = sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id="",
        asc_nodes=(),
        shared_nodes=(),
        ws1_nodes=(),
        ws2_nodes=(),
        items={"Weapon1": oro, "Offhand2": sh},
        skills=(sim.EquippedSkill("Infernal Step", (), 13, 0, frozenset({2}), "boss", True),),
    )
    res_ws2 = sim.evaluate_build_state(st_ws2, relax_attrs=True)
    assert any("Infernal Step requires Oro's Sacrifice" in v for v in res_ws2.violations)

    st_ws3 = sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id="",
        asc_nodes=(),
        shared_nodes=(),
        ws1_nodes=(),
        ws2_nodes=(),
        items={"Weapon1": oro},
        skills=(sim.EquippedSkill("Infernal Step", (), 13, 0, frozenset({3}), "boss", True),),
    )
    res_ws3 = sim.evaluate_build_state(st_ws3, relax_attrs=True)
    assert not any("Infernal Step requires Oro's Sacrifice" in v for v in res_ws3.violations)


def test_r18_fit_gem_levels_per_ws_attrs() -> None:
    spec = uspecs.get_build_spec("chayula_dagger")
    stage = uspecs.DEFAULT_STAGES[7]
    st = sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id="",
        asc_nodes=(),
        shared_nodes=(),
        ws1_nodes=(),
        ws2_nodes=(),
        items={},
        skills=(sim.EquippedSkill("Lightning Arrow", (), 20, 0, frozenset({1}), "clear", True),),
    )
    # Enabled gems enforce requirements globally across both Weapon Sets (WS2 Dex=15 caps Lv20 -> Lv3).
    out = opt._fit_gem_levels_to_attrs(
        st,
        cur_s=7,
        cur_d=15,
        cur_i=7,
        margin=1,
        ws_attrs={1: (50, 220, 50), 2: (7, 15, 7)},
    )
    assert out.skills[0].gem_lv == 3
    out_ok = opt._fit_gem_levels_to_attrs(
        st,
        cur_s=50,
        cur_d=220,
        cur_i=50,
        margin=1,
        ws_attrs={1: (50, 220, 50), 2: (50, 220, 50)},
    )
    assert out_ok.skills[0].gem_lv == 20


def test_r18_tree_parser_and_bridge_no_conditional_leaks() -> None:
    prof = tp.BuildArchetypeProfile(
        **{
            f.name: True
            for f in __import__("dataclasses").fields(tp.BuildArchetypeProfile)
            if f.default in (True, False)
        }
    )
    with open("data/reference/tree-1.0.0.json") as f:
        raw = json.load(f)["nodes"]
    check_nodes = (
        ("53367", "life_recover_pct_on_banner"),
        ("53367", "mana_recover_pct_on_banner"),
        ("46499", "life_recover_pct_on_endurance_consume"),
        ("28408", "life_recover_pct_cond"),
        ("47441", "life_recover_pct_cond"),
        ("41905", "life_recover_pct_cond"),
        ("1865", "fire_dmg_cond"),
        ("2995", "es_pct_cond"),
        ("41620", "stun_buildup_cond"),
        ("14996", "stun_buildup_cond"),
        ("53187", "allies_rage_regen_cond"),
        ("1403", "inc_life_regen_rate_per_hazard_8s"),
        ("1403", "mana_regen_pct_per_hazard_8s"),
    )
    for nid, exp_key in check_nodes:
        parsed = tp.parse_single_node(nid, raw[nid], prof)
        assert exp_key in parsed.conditionals, f"{nid} missing {exp_key}: {parsed}"
    for key in (
        "as_cond",
        "bleed_mag_cond",
        "life_recover_pct_on_banner",
        "mana_recover_pct_on_banner",
        "fire_dmg_cond",
        "es_pct_cond",
        "stun_buildup_cond",
        "allies_rage_regen_cond",
        "inc_life_regen_rate_per_hazard_8s",
        "mana_regen_pct_per_hazard_8s",
    ):
        assert key in psb.EXPLICITLY_UNMODELED_PASSIVE_KEYS


def test_r18_item_model_finalize_and_nan_guard() -> None:
    bases = cat.all_base_items()
    ring_base = next(b.base_name for b in bases.values() if b.item_class == "Rings")
    a1 = im.ValidatedAffix(
        table="Rings",
        mod_name="A",
        gen="P",
        level=1,
        families=("Fam1",),
        values=(10.0,),
        text="+10 to maximum Life",
    )
    a2 = im.ValidatedAffix(
        table="Rings",
        mod_name="B",
        gen="P",
        level=1,
        families=("Fam2",),
        values=(12.0,),
        text="+12 to maximum Life",
    )
    it = im.LiteralItem(
        slot="Ring1",
        rarity="Rare",
        name="DupTest",
        base_name=ring_base,
        ilvl=82,
        quality=0,
        affixes=(a1, a2),
    )
    with pytest.raises(ValueError, match="duplicate normalized affix mod"):
        im.finalize_item(it, bases=bases)


def test_r18_jewel_poe2db_integer_roll_and_tree_audit_int_set() -> None:
    j_float = je.StandardRareJewel("Ruby", "2491", (je.RareJewelMod("inc_aoe", 5.5, "prefix", 0.75),))
    errs = je.validate_standard_rare_jewel_poe2db(j_float)
    assert any("must be an integer" in e for e in errs)

    adj = {"1": ["2"], "2": ["1", "3"], "3": ["2"]}
    raw = {"1": {"name": "Start"}, "2": {"name": "Attribute"}, "3": {"name": "Big", "isNotable": True}}
    assert ta.is_attribute_node_hygiene_clean({2, 3}, adj, raw, root="1") is True
    assert ta.is_attribute_node_hygiene_clean({2, 3}, adj, raw, root=1) is True


def test_r18_corrupted_unique_preserves_socket_count_and_luck_scopes() -> None:
    chase = uspecs.DEFAULT_STAGES[-1]
    tab_vars = ue.synthesize_unique_variants("Tabula Rasa", slot="BodyArmour1", stage=chase, stat_weights={})
    assert tab_vars
    for it, _p, meta in tab_vars:
        assert it.computed_global.get("socket_count") == 0.0, meta
        assert gs_u._item_socket_count(it) == 0, meta
    gm_vars = ue.synthesize_unique_variants("Greymake", slot="BodyArmour1", stage=chase, stat_weights={})
    for it, _p, meta in gm_vars:
        assert it.computed_global.get("socket_count") == 4.0, meta

    res = up.compute_hit_primitive_mods(
        (
            ("EleLuck", {"type": "damage_luck_roll", "params": {"scope": "elemental", "lucky": True}}),
            ("PhysLuck", {"type": "damage_luck_roll", "params": {"scope": "physical", "lucky": True}}),
            ("ChaosLuck", {"type": "damage_luck_roll", "params": {"scope": "chaos", "lucky": True}}),
        ),
        context="boss",
    )
    assert res["lucky_damage"] is True
    assert set(res["lucky_damage_scopes"]) == {"elemental", "physical", "chaos"}

    res_partial = up.compute_hit_primitive_mods(
        (
            ("PhysLuck", {"type": "damage_luck_roll", "params": {"scope": "physical", "lucky": True}}),
            ("ChaosLuck", {"type": "damage_luck_roll", "params": {"scope": "chaos", "lucky": True}}),
        ),
        context="boss",
    )
    assert res_partial["lucky_damage"] is None
    assert set(res_partial["lucky_damage_scopes"]) == {"physical", "chaos"}
    assert gm.SkillBarEntry(
        "Lightning Arrow", (), 20, 0, True, False, weapon_sets=frozenset({1})
    ).weapon_sets == frozenset({1})
