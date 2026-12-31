"""Tests for Wave 17b whole-build economy audit gates & itemized .build export summary."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import audit, sim
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec


def _mk_stage(
    *,
    name: str = "Late",
    tier: str = "late",
    stage_num: int = 9,
    budget_cap_div: float | None = 40.0,
) -> StageSpec:
    return StageSpec(
        stage_num=stage_num,
        name=name,
        tier=tier,  # type: ignore[arg-type]
        char_lv=85 if tier in ("late", "chase") else 30,
        passive_budget=90 if tier in ("late", "chase") else 30,
        asc_pts=6 if tier in ("late", "chase") else 0,
        ilvl_cap=82 if tier in ("late", "chase") else 40,
        max_support_tier=3,
        allow_lineage=tier in ("late", "chase"),
        max_links=5 if tier in ("late", "chase") else 3,
        budget_cap_div=budget_cap_div,
        require_ele_res_cap=tier in ("late", "chase"),
        min_pob_ehp=0.0,
        max_respec_from_prev=None,
    )


def _mk_spec(locale: str = "en") -> BuildSpec:
    return BuildSpec(
        build_id="test_v17b",
        display_name="Master at Arms Sword",
        class_name="Duelist",
        tree_root="44683",
        allowed_ascendancies=("Duelist1",),
        allowed_weapon_classes=("One Hand Swords",),
        dual_wield_allowed=False,
        default_armour_archetypes=("str",),
        locale=locale,  # type: ignore[arg-type]
        results_path=Path("/tmp/test_v17b_results.json"),
        build_dir=Path("/tmp/test_v17b_build"),
    )


def _mk_stub_sim() -> SimpleNamespace:
    ws = SimpleNamespace(
        strength=120,
        dexterity=100,
        intelligence=100,
        life_leech_pct=5.0,
        life_regen_s=50.0,
        ghost_dance_es_regen_s=0.0,
        chaos_inoculation=False,
        max_life=2500.0,
        max_es=500.0,
        max_mana=500.0,
        move_speed_pct=25.0,
    )
    def_s = SimpleNamespace(
        net_fire_res_pct=75.0,
        net_cold_res_pct=75.0,
        net_light_res_pct=75.0,
        net_chaos_res_pct=0.0,
    )
    rep = SimpleNamespace(
        dps=5000.0,
        self_drain_ok=True,
        mana_ok=True,
        life_ok=True,
        mana_report=None,
        glory_uptime=0.0,
        archon_uptime=0.0,
        freezing_mark_uptime=0.0,
        charge_reg_frenzy_uptime=0.0,
    )
    spirit = SimpleNamespace(total_reserved=0.0, total_capacity=100.0, unreserved_spirit=100.0)
    return SimpleNamespace(
        legal=True,
        violations=[],
        ws1_stats=ws,
        ws2_stats=ws,
        ws3_stats=None,
        defense_ws1=def_s,
        defense_ws2=def_s,
        expedition=rep,
        boss=rep,
        clear=rep,
        spirit_ledger=spirit,
        spirit_ws2=spirit,
        pob_ehp_est=12000.0,
        objective=1.0,
    )


def _mk_expensive_rare(slot: str, base_name: str) -> im.LiteralItem:
    return im.LiteralItem(
        slot=slot,
        rarity="Rare",
        name=f"Expensive {slot}",
        base_name=base_name,
        ilvl=82,
        req_lv=65,
        req_str=0,
        req_dex=0,
        req_int=0,
        quality=20,
        affixes=(
            im.ValidatedAffix(
                table="amulets",
                mod_name="of Skill",
                gen="S",
                level=81,
                families=("AllSkillGems",),
                values=(3.0,),
                affix_tier=1,
                text="+3 to Level of all Melee Skills",
            ),
            im.ValidatedAffix(
                table="amulets",
                mod_name="Spiritual",
                gen="P",
                level=81,
                families=("Spirit",),
                values=(50.0,),
                affix_tier=1,
                text="+50 to Spirit",
            ),
            im.ValidatedAffix(
                table="amulets",
                mod_name="of Destruction",
                gen="S",
                level=81,
                families=("CriticalStrikeMultiplier",),
                values=(35.0,),
                affix_tier=1,
                text="+35% to Critical Damage Bonus",
            ),
            im.ValidatedAffix(
                table="amulets",
                mod_name="of Precision",
                gen="S",
                level=81,
                families=("CriticalStrikeChance",),
                values=(30.0,),
                affix_tier=1,
                text="30% increased Critical Hit Chance",
            ),
            im.ValidatedAffix(
                table="amulets",
                mod_name="Healthy",
                gen="P",
                level=81,
                families=("IncreasedLife",),
                values=(100.0,),
                affix_tier=1,
                text="+100 to maximum Life",
            ),
        ),
    )


def _mk_cheap_rare(slot: str, base_name: str) -> im.LiteralItem:
    return im.LiteralItem(
        slot=slot,
        rarity="Rare",
        name=f"Cheap {slot}",
        base_name=base_name,
        ilvl=82,
        req_lv=60,
        req_str=0,
        req_dex=0,
        req_int=0,
        quality=0,
        affixes=(
            im.ValidatedAffix(
                table="rings",
                mod_name="of the Salamander",
                gen="S",
                level=60,
                families=("FireResistance",),
                values=(25.0,),
                affix_tier=3,
                text="+25% to Fire Resistance",
            ),
        ),
    )


def _mk_stub_sr(
    items: dict[str, im.LiteralItem],
    *,
    skills: tuple[sim.EquippedSkill, ...] = (),
    stage: StageSpec | None = None,
    locale: str = "en",
) -> SimpleNamespace:
    stg = stage or _mk_stage()
    spec = _mk_spec(locale=locale)
    st = sim.BuildState(
        spec=spec,
        stage=stg,
        ascendancy_id="Duelist1",
        asc_nodes=(),
        asc_choices={},
        shared_nodes=(),
        ws1_nodes=(),
        ws2_nodes=(),
        travel_map={},
        items=items,
        skills=skills,
        jewels={},
    )
    return SimpleNamespace(state=st, sim=_mk_stub_sim(), stage_num=stg.stage_num, stage_name=stg.name)


def test_whole_build_budget_exceeded_without_uniques(monkeypatch: pytest.MonkeyPatch) -> None:
    """Uniques cost 0.0 Div, but rares + Atziri's Communion Lineage support push Late > 40.0 Div."""
    stage = _mk_stage(name="Late", tier="late", budget_cap_div=40.0)
    items = {
        "Ring1": _mk_cheap_rare("Ring1", "Ruby Ring"),
        "Ring2": _mk_cheap_rare("Ring2", "Sapphire Ring"),
        "Amulet1": _mk_cheap_rare("Amulet1", "Amber Amulet"),
        "Helm1": _mk_cheap_rare("Helm1", "Imperial Greathelm"),
    }
    skills = (
        sim.EquippedSkill(
            name="Sword Slash",
            role="boss",
            supports=("Atziri's Communion",),
            weapon_sets=(1, 2),
        ),
    )
    st = _mk_stub_sr(items, skills=skills, stage=stage).state

    # Verify Atziri's Communion has a meaningful Lineage price and patch rares to push total > 40.0 Div
    # while keeping each individual rare slot <= 20.0 Div.
    monkeypatch.setattr(econ, "estimate_rare_item_cost_div", lambda _it, _t: (9.5, 0.0))
    bd = econ.estimate_build_total_cost_div(st, stage)
    assert bd.uniques_div == 0.0
    assert bd.lineage_div > 0.0
    assert bd.total_div > 40.0

    findings: list[audit.AuditFinding] = []
    audit._audit_unique_budget_and_variant_policy(st, stage, "Late", findings)

    whole = [f for f in findings if f.code == "WHOLE_BUILD_BUDGET_EXCEEDED"]
    assert len(whole) == 1
    assert whole[0].pillar == 1
    assert whole[0].severity == "CRITICAL"
    details = whole[0].details
    expected_keys = {
        "rares_div",
        "uniques_div",
        "special_mods_div",
        "socketables_div",
        "lineage_div",
        "jewels_div",
        "anoint_div",
        "total_div",
        "budget_cap_div",
        "per_slot_cap_div",
        "snapshot_date",
    }
    assert expected_keys.issubset(details.keys())
    assert details["uniques_div"] == 0.0
    assert details["lineage_div"] == bd.lineage_div
    assert details["total_div"] == bd.total_div
    assert details["budget_cap_div"] == 40.0
    assert details["per_slot_cap_div"] == 20.0
    assert details["snapshot_date"] == econ.MARKET_SNAPSHOT_DATE
    assert not [f for f in findings if f.code == "PER_SLOT_BUDGET_EXCEEDED"]


def test_per_slot_budget_exceeded_when_total_under_cap() -> None:
    """Single expensive rare > 20.0 Div triggers PER_SLOT_BUDGET_EXCEEDED even if total <= 40.0 Div."""
    stage = _mk_stage(name="Late", tier="late", budget_cap_div=40.0)
    amu = _mk_expensive_rare("Amulet1", "Amber Amulet")
    # Ensure our single rare actually exceeds 20.0 Div and total stays <= 40.0 Div
    amu_cost, _ = econ.estimate_rare_item_cost_div(amu, "late")
    assert amu_cost > 20.0, f"Expected expensive amulet > 20.0 Div, got {amu_cost}"

    if amu_cost > 40.0:
        stage = _mk_stage(name="Late", tier="late", budget_cap_div=amu_cost + 10.0)

    st = _mk_stub_sr({"Amulet1": amu}, stage=stage).state
    findings: list[audit.AuditFinding] = []
    audit._audit_unique_budget_and_variant_policy(st, stage, "Late", findings)

    slot_hits = [f for f in findings if f.code == "PER_SLOT_BUDGET_EXCEEDED"]
    assert len(slot_hits) == 1
    assert slot_hits[0].pillar == 1
    assert slot_hits[0].severity == "CRITICAL"
    assert "Amulet1" in slot_hits[0].message
    assert not [f for f in findings if f.code == "WHOLE_BUILD_BUDGET_EXCEEDED"]


def test_budget_passes_cleanly_within_caps() -> None:
    """Whole build <= 40.0 Div and every slot <= 20.0 Div emits zero budget violations."""
    stage = _mk_stage(name="Late", tier="late", budget_cap_div=40.0)
    items = {
        "Ring1": _mk_cheap_rare("Ring1", "Ruby Ring"),
        "Helm1": _mk_cheap_rare("Helm1", "Imperial Greathelm"),
    }
    st = _mk_stub_sr(items, stage=stage).state
    findings: list[audit.AuditFinding] = []
    audit._audit_unique_budget_and_variant_policy(st, stage, "Late", findings)
    assert not [
        f
        for f in findings
        if f.code in ("WHOLE_BUILD_BUDGET_EXCEEDED", "PER_SLOT_BUDGET_EXCEEDED", "UNIQUE_BUDGET_EXCEEDED")
    ]


def test_export_build_doc_cost_breakdown_en_and_zh_tw_zero_leaks() -> None:
    """In-game .build descriptions stay player-focused (no cost/Stats&Res/Spirit dumps); PoB2 XML <Notes> keeps cost breakdown."""
    stage_capped = _mk_stage(name="Late", tier="late", budget_cap_div=40.0)
    stage_uncapped = _mk_stage(name="Chase", tier="chase", stage_num=10, budget_cap_div=None)
    items = {"Weapon1": _mk_cheap_rare("Weapon1", "Balanced Longsword")}
    skills = (
        sim.EquippedSkill(
            name="Sword Slash",
            role="both",
            supports=("Brutality I",),
            weapon_sets=(1, 2),
        ),
    )

    # EN capped: .build overlay omits internal cost/stat dumps; PoB2 XML <Notes> keeps itemized cost.
    sr_en = _mk_stub_sr(items, skills=skills, stage=stage_capped, locale="en")
    doc_en = exp.build_stage_build_doc(sr_en, pob_url="https://pobb.in/test", locale="en")  # type: ignore[arg-type]
    desc_en = str(doc_en["description"])
    assert "Estimated Build Cost:" not in desc_en
    assert "Stats & Res:" not in desc_en
    assert "Gear suffix attrs:" not in desc_en
    assert "Spirit" not in desc_en
    xml_en = exp.build_unified_pob2_xml(
        exp.UnifiedBuildResults(sr_en.state.spec, {sr_en.stage_num: sr_en}), validate=False
    )
    assert "Estimated Build Cost:" in xml_en
    assert "/ 40.0 div" in xml_en
    assert "Rares " in xml_en
    assert "Uniques " in xml_en
    assert "Special Mods " in xml_en
    assert "Socketables " in xml_en
    assert "Lineage " in xml_en
    assert "Jewels " in xml_en
    assert "Anoint " in xml_en
    if econ.MARKET_SNAPSHOT_DATE:
        assert f"[Snapshot: {econ.MARKET_SNAPSHOT_DATE}]" in xml_en

    # EN uncapped
    sr_en_u = _mk_stub_sr(items, skills=skills, stage=stage_uncapped, locale="en")
    doc_en_u = exp.build_stage_build_doc(sr_en_u, pob_url="https://pobb.in/test", locale="en")  # type: ignore[arg-type]
    assert "Estimated Build Cost:" not in str(doc_en_u["description"])
    xml_en_u = exp.build_unified_pob2_xml(
        exp.UnifiedBuildResults(sr_en_u.state.spec, {sr_en_u.stage_num: sr_en_u}), validate=False
    )
    assert "Uncapped" in xml_en_u

    # zh_TW capped — clean overlay + zero UNLOCALIZED_ZH_TW findings
    sr_zh = _mk_stub_sr(items, skills=skills, stage=stage_capped, locale="zh_TW")
    doc_zh = exp.build_stage_build_doc(sr_zh, pob_url="https://pobb.in/test", locale="zh_TW")  # type: ignore[arg-type]
    desc_zh = str(doc_zh["description"])
    assert "預估總造價：" not in desc_zh
    assert "屬性與抗性：" not in desc_zh
    assert "精魂" not in desc_zh

    findings_zh: list[audit.AuditFinding] = []
    res_zh = SimpleNamespace(spec=sr_zh.state.spec, ordered_stages=lambda: [sr_zh])
    audit._audit_pillar_4_exports(res_zh, findings_zh, stage_docs={sr_zh.stage_num: doc_zh})  # type: ignore[arg-type]
    assert not [f for f in findings_zh if f.code == "UNLOCALIZED_ZH_TW"], findings_zh

    # zh_TW uncapped
    sr_zh_u = _mk_stub_sr(items, skills=skills, stage=stage_uncapped, locale="zh_TW")
    doc_zh_u = exp.build_stage_build_doc(sr_zh_u, pob_url="https://pobb.in/test", locale="zh_TW")  # type: ignore[arg-type]
    assert "預估總造價：" not in str(doc_zh_u["description"])
    findings_zh_u: list[audit.AuditFinding] = []
    res_zh_u = SimpleNamespace(spec=sr_zh_u.state.spec, ordered_stages=lambda: [sr_zh_u])
    audit._audit_pillar_4_exports(res_zh_u, findings_zh_u, stage_docs={sr_zh_u.stage_num: doc_zh_u})  # type: ignore[arg-type]
    assert not [f for f in findings_zh_u if f.code == "UNLOCALIZED_ZH_TW"], findings_zh_u
