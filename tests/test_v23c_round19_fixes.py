"""Regression tests for Wave 23c Round 19 bug fixes."""

from __future__ import annotations

import dataclasses
import json
from dataclasses import replace

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import audit as uaudit
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified import specs as uspecs


def test_r19_trigger_meta_mults_ambiguous_fails_closed() -> None:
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
        skills=(),
    )
    ws = replace(
        sim.resolve_character_stats(st, 1),
        trigger_meta_dmg_mults={"Cast on Critical": 1.10, "Cast on Shock": 1.25},
        trigger_meta_cost_mults={"Cast on Critical": 0.90, "Cast on Shock": 0.75},
    )
    eq = sim.EquippedSkill("Comet", (), 20, 0, frozenset({1}), "triggered", True, trigger_parent=None)
    assert sim._resolve_trigger_meta_mults(ws, eq) == (1.0, 1.0)
    ws_single = replace(
        ws,
        trigger_meta_dmg_mults={"Cast on Critical": 1.10},
        trigger_meta_cost_mults={"Cast on Critical": 0.90},
    )
    assert sim._resolve_trigger_meta_mults(ws_single, eq) == (1.10, 0.90)


def test_r19_lundaras_gale_applies_dynamic_inc_dmg() -> None:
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
        skills=(),
    )
    ws = sim.resolve_character_stats(st, 1)
    eq = sim.EquippedSkill("Batwing Brume", (), 20, 0, frozenset({1}), "clear", True)
    tpl = replace(
        sim._build_skill_hit_template(ws, eq, context="boss"),
        has_lundaras_gale=True,
        lundara_avg_phys=200.0,
        base_g_inc=0.0,
        base_inc_by_type=(0.0, 0.0, 0.0, 0.0, 0.0),
        base_global_more=1.0,
        base_more_by_type=(1.0, 1.0, 1.0, 1.0, 1.0),
    )
    mon = sim._monster_for_context(stage, "boss")
    hb0 = sim._evaluate_template_hit(tpl, ws, eq, mon, context="boss", bonus_inc_dmg_pct=0.0)
    hb1 = sim._evaluate_template_hit(tpl, ws, eq, mon, context="boss", bonus_inc_dmg_pct=100.0)
    assert hb1.lundara_pre_base == pytest.approx(2.0 * hb0.lundara_pre_base)


def test_r19_tree_parser_falcon_offering_and_minion_guards() -> None:
    with open("data/reference/tree-1.0.0.json") as f:
        raw = json.load(f)["nodes"]
    prof_all = tp.BuildArchetypeProfile(
        **{f.name: True for f in dataclasses.fields(tp.BuildArchetypeProfile) if f.default in (True, False)}
    )
    p_falcon = tp.parse_single_node("31172", raw["31172"], prof_all)
    assert p_falcon.offence.get("as_per_20_dex_cap12") == 1.0
    assert "attack_speed" not in p_falcon.offence
    assert "as_per_20_dex_cap12" in psb.COMMON_OFFENCE_KEYS

    p_stigmata = tp.parse_single_node("47441", raw["47441"], prof_all)
    assert "life_pct" not in p_stigmata.defence

    for nid in ("40105", "30258"):
        p_as = tp.parse_single_node(nid, raw[nid], prof_all)
        assert p_as.offence.get("attack_speed") == 3.0
    for nid in ("1928", "56284", "65192", "33423", "27096", "63170", "33209"):
        p_m = tp.parse_single_node(nid, raw[nid], prof_all)
        assert "attack_speed" not in p_m.offence

    p_fc = tp.parse_single_node("21164", raw["21164"], prof_all)
    assert "extra_phys" not in p_fc.offence
    p_fp = tp.parse_single_node("53910", raw["53910"], prof_all)
    assert "gain_ele_as_chaos" not in p_fp.offence

    for nid in ("761", "22133", "14945", "35645"):
        p_cd = tp.parse_single_node(nid, raw[nid], prof_all)
        assert "cdr_inc" not in p_cd.utility

    for prof in (tp.INVOKER_DAGGER_PROFILE, tp.MAA_2H_SWORD_PROFILE):
        assert ta.audit_tree_zero_value(prof).passed


def test_r19_tree_audit_int_root_parity() -> None:
    adj = {"1": ["2"], "2": ["1", "3"], "3": ["2"]}
    raw = {"1": {"name": "Start"}, "2": {"name": "Attribute"}, "3": {"name": "Big", "isNotable": True}}
    assert ta.is_attribute_node_hygiene_clean({2, 3}, adj, raw, root=1) is True
    assert ta.audit_attribute_node_hygiene({2, 3}, adj, raw, root=1).is_clean is True


def test_r19_item_model_bonded_non_finite_and_gem_meta_spirit_inc_eff(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    bases = cat.all_base_items()
    helm_base = next(b.base_name for b in bases.values() if b.item_class == "Helmets")

    def _fake_resolve(_aug_key: str) -> SimpleNamespace:
        return SimpleNamespace(
            name="FakeIdol",
            aug_type="Idol",
            slot_type="armour",
            bonded_lines=("fake",),
            effects={},
            can_socket_in_unique=True,
            req_lv=0,
        )

    def _fake_apply(
        _aug_lines: object,
        *,
        is_weapon: bool,
        is_armour: bool,
        eff_mult: float,
        glob_ops_out: list[tuple[int, str, float]] | None = None,
        **_kwargs: object,
    ) -> bool:
        del is_weapon, is_armour, eff_mult
        if glob_ops_out is not None:
            glob_ops_out.extend(
                [
                    (0, "dmg_taken_from_mana_before_life_pct", 20.0),
                    (0, "fire_res", float("nan")),
                    (0, "cold_res", float("inf")),
                    (0, "light_res", True),  # type: ignore[list-item]
                ]
            )
        return False

    monkeypatch.setattr(im, "_resolve_augment", _fake_resolve)
    monkeypatch.setattr(im, "_apply_bonded_augments", _fake_apply)
    it = im.LiteralItem(
        slot="Helm1",
        rarity="Rare",
        name="BondedNan",
        base_name=helm_base,
        ilvl=82,
        quality=0,
        augments=["FakeIdol"],
        computed_global={"mom_pct": 10.0},
    )
    ld = im.aggregate_loadout(
        [it],
        weapon_set=1,
        bases=bases,
        can_use_bonded=True,
        enforce_limited_augments=False,
    )
    assert ld.global_stats.get("mom_pct") == pytest.approx(10.0)
    assert "dmg_taken_from_mana_before_life_pct" not in ld.global_stats
    assert "fire_res" not in ld.global_stats
    assert "cold_res" not in ld.global_stats
    assert "light_res" not in ld.global_stats


def test_r19_hit_recently_uses_windows() -> None:
    at = sc.AilmentTracker(ailment_threshold=1000.0)
    at.hit_rec_windows.append((0.0, 4.0))
    at.hit_rec_windows.append((10.0, 14.0))
    at.last_hit_t = 10.0
    assert at.hit_recently(2.0) is True
    assert at.hit_recently(6.0) is False
    assert at.hit_recently(12.0) is True


def test_r19_upheaval_hit_only_and_elemental_expression_conv() -> None:
    up_se = cat.get_support_effect("Upheaval")
    su_se = cat.get_support_effect("Seismic Upheaval")
    assert up_se.more_damage == pytest.approx(1.0)
    assert up_se.more_hit_dmg == pytest.approx(0.80)
    assert up_se.more_skill_speed == pytest.approx(0.80)
    assert su_se.more_damage == pytest.approx(1.0)
    assert su_se.more_hit_dmg == pytest.approx(0.60)
    ee_sp = cat.load_skill_spec("Elemental Expression")
    assert sum(sum(v.values()) for v in (ee_sp.skill_conversions or {}).values()) <= 1.0


def test_r19_audit_lineage_supports_zerphi_ws_scoped() -> None:
    spec = uspecs.get_build_spec("maa_sword")
    stage = uspecs.DEFAULT_STAGES[7]
    st = sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id="",
        asc_nodes=(),
        shared_nodes=(spec.tree_root,),
        ws1_nodes=(sim.KS_BLOOD_MAGIC,),
        ws2_nodes=(),
        items={},
        skills=(
            sim.EquippedSkill("Worldcutter", ("Zerphi's Infamy",), 20, 0, frozenset({2}), "boss", True),
            sim.EquippedSkill("Cyclone", (), 20, 0, frozenset({2}), "clear", True),
        ),
    )
    findings: list[uaudit.AuditFinding] = []
    uaudit._audit_lineage_supports(st, stage.name, findings, stage=stage, fresh_sim=None)
    assert any(f.code == "ZERPHIS_INFAMY_UNUSABLE" for f in findings)


def test_r19_strip_special_mod_flags_trims_corrupted_augs() -> None:
    bases = cat.all_base_items()
    helm_base = next(b.base_name for b in bases.values() if b.item_class == "Helmets")
    it = im.LiteralItem(
        slot="Helm1",
        rarity="Rare",
        name="CorrHelm",
        base_name=helm_base,
        ilvl=82,
        quality=20,
        corrupted=True,
        is_corrupted=True,
        augments=["Desert Rune (Armour)", "Glacial Rune (Armour)"],
    )
    stripped = opt._strip_special_mod_flags(it)
    assert stripped is not None
    assert len(stripped.augments) <= 1
    cat.finalize_unified_item(stripped)
