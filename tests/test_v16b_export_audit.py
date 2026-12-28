"""Tests for Wave 16b export & audit additions."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import paths
from sebbuild_poe2.unified import audit, sim
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec


def _mk_stage(*, name: str = "Late", tier: str = "late", stage_num: int = 9) -> StageSpec:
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
        budget_cap_div=None,
        require_ele_res_cap=tier in ("late", "chase"),
        min_pob_ehp=0.0,
        max_respec_from_prev=None,
    )


def _mk_spec(locale: str = "en") -> BuildSpec:
    return BuildSpec(
        build_id="test_v16b",
        display_name="Test V16b",
        class_name="Duelist",
        tree_root="44683",
        allowed_ascendancies=("Duelist1",),
        allowed_weapon_classes=("One Hand Swords",),
        dual_wield_allowed=False,
        default_armour_archetypes=("str",),
        locale=locale,  # type: ignore[arg-type]
        results_path=Path("/tmp/test_v16b_results.json"),
        build_dir=Path("/tmp/test_v16b_build"),
    )


def _mk_stub_sim() -> SimpleNamespace:
    ws = SimpleNamespace(
        strength=100,
        dexterity=100,
        intelligence=100,
        life_leech_pct=5.0,
        life_regen_s=50.0,
        ghost_dance_es_regen_s=0.0,
        chaos_inoculation=False,
        max_life=2000.0,
        max_es=500.0,
        max_mana=500.0,
        move_speed_pct=25.0,
    )
    def_s = SimpleNamespace(net_fire_res_pct=75.0, net_cold_res_pct=75.0, net_light_res_pct=75.0, net_chaos_res_pct=0.0)
    rep = SimpleNamespace(
        dps=1000.0,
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
        pob_ehp_est=10000.0,
        objective=1.0,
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


# ---------------------------------------------------------------------------
# 1. format_unified_pob_item: {desecrated}, corrupted_implicit_lines, footers
# ---------------------------------------------------------------------------


def test_format_unified_pob_item_desecrated_corrupted_sanctified_and_implicits() -> None:
    des_affix = im.ValidatedAffix(
        table="rings",
        mod_name="of Abyssal Power",
        gen="S",
        level=70,
        families=("FireResistance",),
        values=(35.0,),
        affix_tier=1,
        text="+35% to Fire Resistance",
        is_desecrated=True,
    )
    norm_affix = im.ValidatedAffix(
        table="rings",
        mod_name="Stalwart",
        gen="P",
        level=70,
        families=("IncreasedLife",),
        values=(70.0,),
        affix_tier=1,
        text="+70 to maximum Life",
    )
    item = im.LiteralItem(
        slot="Ring1",
        rarity="Rare",
        name="Vortex Loop",
        base_name="Ruby Ring",
        ilvl=80,
        req_lv=60,
        req_str=0,
        req_dex=0,
        req_int=0,
        quality=0,
        affixes=(norm_affix, des_affix),
        unique_lines=("Corrupted", "Sanctified"),
        implicit_lines_override=("+25% to Fire Resistance",),
        is_corrupted=True,
        corrupted=True,
        is_sanctified=True,
        corrupted_implicit_lines=("+10% to Cold Resistance", "+25% to Fire Resistance"),
    )
    txt = exp.format_unified_pob_item(item)
    lines = txt.splitlines()

    assert "Implicits: 2" in lines
    imp_idx = lines.index("Implicits: 2")
    assert lines[imp_idx + 1] == "+25% to Fire Resistance"
    assert lines[imp_idx + 2] == "+10% to Cold Resistance"
    assert "{desecrated}+35% to Fire Resistance" in lines
    assert "+70 to maximum Life" in lines
    assert lines.count("Corrupted") == 1
    assert lines.count("Sanctified") == 1


def test_flask_and_charm_pob_slot_names_match_pob2_source() -> None:
    assert exp._SLOT_TO_POB_NAME["LifeFlask1"] == "Flask 1"
    assert exp._SLOT_TO_POB_NAME["ManaFlask1"] == "Flask 2"
    assert exp._SLOT_TO_POB_NAME["Charm1"] == "Charm 1"
    assert exp._SLOT_TO_POB_NAME["Charm2"] == "Charm 2"
    assert exp._SLOT_TO_POB_NAME["Charm3"] == "Charm 3"

    life_flask = im.LiteralItem(
        slot="LifeFlask1",
        rarity="Magic",
        name="Ultimate Life Flask",
        base_name="Ultimate Life Flask",
        ilvl=80,
        req_lv=60,
        req_str=0,
        req_dex=0,
        req_int=0,
        quality=20,
    )
    mana_flask = im.LiteralItem(
        slot="ManaFlask1",
        rarity="Magic",
        name="Ultimate Mana Flask",
        base_name="Ultimate Mana Flask",
        ilvl=80,
        req_lv=60,
        req_str=0,
        req_dex=0,
        req_int=0,
        quality=20,
    )
    charm = im.LiteralItem(
        slot="Charm1",
        rarity="Magic",
        name="Thawing Charm",
        base_name="Thawing Charm",
        ilvl=80,
        req_lv=40,
        req_str=0,
        req_dex=0,
        req_int=0,
        quality=0,
    )
    sr = _mk_stub_sr({"LifeFlask1": life_flask, "ManaFlask1": mana_flask, "Charm1": charm})
    pob_stage = exp._build_pob_stage_spec(sr)  # type: ignore[arg-type]
    assert "Flask 1" in pob_stage.items_by_slot
    assert "Flask 2" in pob_stage.items_by_slot
    assert "Charm 1" in pob_stage.items_by_slot

    # Verify emitted XML <Slot name="..."> matches PoB2
    results = SimpleNamespace(
        spec=_mk_spec(),
        ordered_stages=lambda: [sr],
    )
    xml_txt = exp.build_unified_pob2_xml(results, validate=False)  # type: ignore[arg-type]
    root = ET.fromstring(xml_txt)
    slot_names = {sl.attrib.get("name") for sl in root.findall("./Items/ItemSet/Slot")}
    assert {"Flask 1", "Flask 2", "Charm 1"}.issubset(slot_names)


# ---------------------------------------------------------------------------
# 2. zh_TW localization sanity on new mod patterns & Lineage supports
# ---------------------------------------------------------------------------


def test_zh_tw_localization_new_patterns_and_lineage_supports() -> None:
    cases = {
        "35% increased Flammability Magnitude": "易燃幅度提高 35%",
        "20% increased Freeze Buildup": "冰凍累積提高 20%",
        "25% increased Stun Buildup": "暈眩累積提高 25%",
        "15% increased Elemental Ailment Magnitude": "元素異常狀態幅度提高 15%",
        "10% increased Flask Effect Duration": "藥劑效果持續時間提高 10%",
        "20% increased Charm Charges gained": "護符充能獲取提高 20%",
        "Desecrated": "已褻瀆",
        "Corrupted": "已汙染",
        "Sanctified": "已聖化",
    }
    for en, expected_zh in cases.items():
        assert exp._loc_mod_line(en, "zh_TW") == expected_zh

    ls_data = json.loads((paths.POE2DB_DIR / "lineage_supports_1.0.json").read_text(encoding="utf-8"))
    for ls_name in ls_data.get("lineage_supports", {}):
        zh_name = exp._loc_support(ls_name, "zh_TW")
        assert zh_name and zh_name != ls_name, f"Missing zh_TW translation for lineage support {ls_name!r}"


# ---------------------------------------------------------------------------
# 3. Pillar 1 audit gates
# ---------------------------------------------------------------------------


def test_pillar_1_desecrated_corruption_flask_charm_and_unmodeled_unique(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(audit.opt, "_calc_required_attrs", lambda _st: (0, 0, 0))
    monkeypatch.setattr(audit.opt, "dead_archetype_node_ids", lambda *a, **k: set())

    # Desecrated item in Early (disallowed)
    des_item = im.LiteralItem(
        slot="Ring1",
        rarity="Rare",
        name="Abyss Ring",
        base_name="Ruby Ring",
        ilvl=55,
        req_lv=40,
        req_str=0,
        req_dex=0,
        req_int=0,
        quality=0,
        affixes=(
            im.ValidatedAffix(
                table="rings",
                mod_name="Abyssal",
                gen="S",
                level=50,
                families=("FireResistance",),
                values=(30.0,),
                affix_tier=1,
                text="+30% to Fire Resistance",
                is_desecrated=True,
            ),
        ),
    )
    findings_des: list[audit.AuditFinding] = []
    audit._audit_pillar_1_legality(
        _mk_stub_sr({"Ring1": des_item}, stage=_mk_stage(name="Early", tier="early", stage_num=7)),  # type: ignore[arg-type]
        _mk_stub_sim(),  # type: ignore[arg-type]
        findings_des,
    )
    assert any(f.code == "DESECRATED_POLICY_VIOLATION" and f.severity == "CRITICAL" for f in findings_des)

    # Corrupted + Sanctified conflict & Charm with non-zero quality
    bad_ring = im.LiteralItem(
        slot="Ring1",
        rarity="Rare",
        name="Bad Ring",
        base_name="Ruby Ring",
        ilvl=80,
        req_lv=40,
        req_str=0,
        req_dex=0,
        req_int=0,
        quality=0,
        is_corrupted=True,
        is_sanctified=True,
    )
    bad_charm = im.LiteralItem(
        slot="Charm1",
        rarity="Magic",
        name="Bad Charm",
        base_name="Thawing Charm",
        ilvl=80,
        req_lv=40,
        req_str=0,
        req_dex=0,
        req_int=0,
        quality=20,
    )
    unmodeled_unique = im.LiteralItem(
        slot="Amulet1",
        rarity="Unique",
        name="Totally Fake Unmodeled Unique",
        base_name="Amber Amulet",
        ilvl=80,
        req_lv=40,
        req_str=0,
        req_dex=0,
        req_int=0,
        quality=0,
    )
    findings_all: list[audit.AuditFinding] = []
    audit._audit_pillar_1_legality(
        _mk_stub_sr({"Ring1": bad_ring, "Charm1": bad_charm, "Amulet1": unmodeled_unique}),  # type: ignore[arg-type]
        _mk_stub_sim(),  # type: ignore[arg-type]
        findings_all,
    )
    assert any(f.code == "CORRUPTION_POLICY_VIOLATION" and f.severity == "CRITICAL" for f in findings_all)
    assert any(f.code == "FLASK_CHARM_POLICY_VIOLATION" and f.severity == "CRITICAL" for f in findings_all)
    assert any(
        f.code == "UNMODELED_UNIQUE_EQUIPPED" and f.severity == "HIGH" and "Totally Fake Unmodeled Unique" in f.message
        for f in findings_all
    )


def test_pillar_1_unmodeled_lineage_support(monkeypatch: pytest.MonkeyPatch) -> None:
    real_get = cat.get_support_effect

    def _patched_get(name: str):
        if name == "Rakiata's Flow":
            raise ValueError(f"Unknown or unmodeled support gem: {name!r}")
        return real_get(name)

    monkeypatch.setattr(cat, "get_support_effect", _patched_get)
    skills = (sim.EquippedSkill(name="Worldcutter", role="boss", supports=("Rakiata's Flow",), weapon_sets=(2,)),)
    st = _mk_stub_sr({}, skills=skills).state
    findings: list[audit.AuditFinding] = []
    audit._audit_lineage_supports(st, "Late", findings, stage=st.stage)
    assert any(
        f.code == "UNMODELED_LINEAGE_SUPPORT" and f.severity == "HIGH" and "Rakiata's Flow" in f.message
        for f in findings
    )
