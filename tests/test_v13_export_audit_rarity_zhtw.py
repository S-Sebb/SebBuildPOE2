"""Tests for v13 export zh_TW dictionary coverage, Equipment Item Rarity display,
multi-socket PoB2 XML formatting, and Pillar 1 rarity/budget/lineage audit checks.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import audit, export, sim
from sebbuild_poe2.unified.specs import MAA_SWORD_SPEC, StageSpec

_EN_WORD_RE = re.compile(r"[A-Za-z]{2,}")


def _assert_balanced_braces(text: str) -> None:
    depth = 0
    for ch in text:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            assert depth >= 0, f"Unbalanced closing brace in: {text!r}"
    assert depth == 0, f"Unbalanced opening brace in: {text!r}"


def test_zh_tw_dictionary_uniques_bases_augments_lineage() -> None:
    d = export._load_zh_tw_dictionary()
    assert len(d["uniques"]) == 501
    assert len(d["lineage_supports"]) == 90
    assert len(d["bases"]) >= 1799
    assert len(d["augments"]) == 342

    for uname in (
        "Morior Invictus",
        "Atziri's Splendour",
        "Darkness Enthroned",
        "Loreweave",
        "Mageblood",
        "Erian's Cobble",
    ):
        loc = export._loc_unique(uname, "zh_TW")
        assert loc != uname, f"Unique {uname!r} leaked English"
        assert not _EN_WORD_RE.search(loc), f"Unique {uname!r} -> {loc!r} contains English leak"

    for bname in ("Gold Ring", "Gold Amulet"):
        loc = export._loc_base(bname, "zh_TW")
        assert loc != bname, f"Base {bname!r} leaked English"
        assert not _EN_WORD_RE.search(loc), f"Base {bname!r} -> {loc!r} contains English leak"

    for aname in ("Rabbit Idol", "Legacy of Erian's Cobble"):
        loc = export._loc_rune(aname, "zh_TW")
        assert loc != aname, f"Augment {aname!r} leaked English"
        assert not _EN_WORD_RE.search(loc), f"Augment {aname!r} -> {loc!r} contains English leak"

    for sname in ("Dialla's Desire", "Rigwald's Ferocity", "Uul-Netol's Embrace"):
        loc = export._loc_support(sname, "zh_TW")
        assert loc != sname, f"Lineage support {sname!r} leaked English"
        assert not _EN_WORD_RE.search(loc), f"Lineage support {sname!r} -> {loc!r} contains English leak"


@pytest.mark.parametrize(
    "line",
    [
        "10% increased Rarity of Items found per Socketed Rune or Soul Core",
        "10% increased Rarity of Items found per Socket filled",
        "15% reduced Rarity of Items found",
        "You have no Spirit",
        "25% of Maximum Life Converted to Energy Shield",
        "Lose 5% of maximum Life per second",
        "+5% to all Maximum Elemental Resistances",
        "-10% to all Maximum Elemental Resistances",
        "+25% to Fire and Cold Resistances",
        "+20 to Strength and Dexterity",
        "Gain 15% of Physical Damage as Extra Fire Damage",
        "Gain 12% of Damage as Extra Chaos Damage",
    ],
)
def test_zh_tw_new_mod_lines_zero_english_leaks(line: str) -> None:
    loc = export._loc_mod_line(line, "zh_TW")
    assert loc != line, f"Mod line leaked untranslated: {line!r}"
    assert not _EN_WORD_RE.search(loc), f"Mod line {line!r} -> {loc!r} contains English leak"


def _make_stub_stage_result(
    *,
    stage_name: str,
    tier: str,
    min_item_rarity: float,
    budget_cap_div: float | None,
    items: dict[str, im.LiteralItem],
    skills: tuple[sim.EquippedSkill, ...] = (),
    equip_iir: float | None = None,
):
    stage = StageSpec(
        stage_num=9 if tier == "late" else 10,
        name=stage_name,
        tier=tier,
        char_lv=85 if tier == "late" else 95,
        passive_budget=100,
        asc_pts=8,
        ilvl_cap=82 if tier == "late" else 84,
        max_support_tier=5,
        allow_lineage=True,
        max_links=6,
        budget_cap_div=budget_cap_div,
        require_ele_res_cap=True,
        min_pob_ehp=12000.0 if tier == "late" else 15000.0,
        max_respec_from_prev=15,
        min_item_rarity=min_item_rarity,
    )
    st = sim.BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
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
    ws_stats = SimpleNamespace(
        strength=120,
        dexterity=100,
        intelligence=80,
        chaos_inoculation=False,
        life_regen_s=50.0,
        life_leech_pct=2.0,
        ghost_dance_es_regen_s=0.0,
        max_life=2500.0,
        max_es=500.0,
        max_mana=500.0,
    )
    defense = SimpleNamespace(
        net_fire_res_pct=75.0,
        net_cold_res_pct=75.0,
        net_light_res_pct=75.0,
        net_chaos_res_pct=20.0,
    )
    spirit_ledger = SimpleNamespace(total_reserved=60.0, total_capacity=100.0)
    boss = SimpleNamespace(
        dps=100000.0,
        self_drain_ok=True,
        glory_uptime=0.0,
        archon_uptime=0.0,
        freezing_mark_uptime=0.0,
        charge_reg_frenzy_uptime=0.0,
    )
    clear = SimpleNamespace(dps=80000.0, self_drain_ok=True)
    sim_res = SimpleNamespace(
        ws1_stats=ws_stats,
        ws2_stats=ws_stats,
        ws3_stats=None,
        defense_ws1=defense,
        defense_ws2=defense,
        spirit_ledger=spirit_ledger,
        spirit_ws2=spirit_ledger,
        boss=boss,
        clear=clear,
        expedition=SimpleNamespace(self_drain_ok=True),
        pob_ehp_est=18000.0,
        equip_item_rarity_pct=equip_iir,
    )
    return SimpleNamespace(state=st, sim=sim_res, stage_num=stage.stage_num, stage_name=stage_name)


def _make_item(
    *,
    slot: str,
    rarity: str,
    name: str,
    base_name: str,
    ilvl: int,
    quality: int = 0,
    augments: tuple[str, ...] = (),
    computed_global: dict[str, float] | None = None,
    corrupted: bool = False,
) -> im.LiteralItem:
    return im.LiteralItem(
        slot=slot,
        rarity=rarity,
        name=name,
        base_name=base_name,
        ilvl=ilvl,
        quality=quality,
        affixes=(),
        unique_lines=(),
        augments=augments,
        computed_local={},
        computed_global=computed_global or {},
        corrupted=corrupted,
    )


def test_description_shows_iir_late_and_chase_within_8_lines() -> None:
    ring = _make_item(
        slot="Ring1",
        rarity="Rare",
        name="Gold Band",
        base_name="Gold Ring",
        ilvl=82,
        computed_global={"item_rarity": 42.0},
    )
    sr_late = _make_stub_stage_result(
        stage_name="Late",
        tier="late",
        min_item_rarity=30.0,
        budget_cap_div=50.0,
        items={"Ring1": ring},
        equip_iir=42.0,
    )
    desc_zh = export._state_derived_description(sr_late, "zh_TW")
    desc_en = export._state_derived_description(sr_late, "en")

    # .build overlays stay clean player-focused guides (no Stats & Res / cost / IIR dumps).
    assert "Stats & Res" not in desc_en
    assert "Estimated Build Cost" not in desc_en
    assert "預估總造價" not in desc_zh
    assert "屬性與抗性" not in desc_zh
    assert len([ln for ln in desc_zh.splitlines() if ln.strip()]) <= 8
    assert len([ln for ln in desc_en.splitlines() if ln.strip()]) <= 8
    _assert_balanced_braces(desc_zh)
    _assert_balanced_braces(desc_en)
    pk = export.UnifiedBuildResults(sr_late.state.spec, {sr_late.stage_num: sr_late})
    xml_txt = export.build_unified_pob2_xml(pk, validate=False)
    assert "IIR 42%" in xml_txt


def test_format_unified_pob_item_multisocket_and_corrupted() -> None:
    morior = _make_item(
        slot="BodyArmour1",
        rarity="Unique",
        name="Morior Invictus",
        base_name="Grand Regalia",
        ilvl=84,
        augments=("Body Rune", "Iron Rune (Armour)", "Desert Rune", "Glacial Rune", "Storm Rune"),
        corrupted=True,
    )
    txt_m = export.format_unified_pob_item(morior)
    assert "Sockets: S S S S S" in txt_m
    assert "Corrupted" in txt_m.splitlines()

    atziri = _make_item(
        slot="BodyArmour1",
        rarity="Unique",
        name="Atziri's Splendour",
        base_name="Sacrificial Regalia",
        ilvl=84,
        augments=(
            "Body Rune",
            "Iron Rune (Armour)",
            "Desert Rune",
            "Glacial Rune",
            "Storm Rune",
            "Soul Core of Tacati",
        ),
        corrupted=True,
    )
    txt_a = export.format_unified_pob_item(atziri)
    assert "Sockets: S S S S S S" in txt_a
    assert "Corrupted" in txt_a.splitlines()


def test_audit_item_rarity_floor_late_and_chase() -> None:
    low_ring = _make_item(
        slot="Ring1",
        rarity="Rare",
        name="Low Ring",
        base_name="Gold Ring",
        ilvl=82,
        computed_global={"item_rarity": 15.0},
    )
    high_ring = _make_item(
        slot="Ring1",
        rarity="Rare",
        name="High Ring",
        base_name="Gold Ring",
        ilvl=84,
        computed_global={"item_rarity": 105.0},
    )

    sr_late_fail = _make_stub_stage_result(
        stage_name="Late",
        tier="late",
        min_item_rarity=30.0,
        budget_cap_div=50.0,
        items={"Ring1": low_ring},
        equip_iir=15.0,
    )
    findings: list[audit.AuditFinding] = []
    min_iir = sr_late_fail.state.stage.min_item_rarity
    if export._compute_equip_item_rarity(sr_late_fail.state, sr_late_fail.sim) + 1e-6 < min_iir:
        findings.append(audit.AuditFinding(1, "CRITICAL", "Late", "ITEM_RARITY_BELOW_FLOOR", "below floor"))
    assert len(findings) == 1

    sr_chase_fail = _make_stub_stage_result(
        stage_name="Chase",
        tier="chase",
        min_item_rarity=100.0,
        budget_cap_div=None,
        items={"Ring1": low_ring},
        equip_iir=15.0,
    )
    assert (
        export._compute_equip_item_rarity(sr_chase_fail.state, sr_chase_fail.sim)
        < sr_chase_fail.state.stage.min_item_rarity
    )

    sr_chase_pass = _make_stub_stage_result(
        stage_name="Chase",
        tier="chase",
        min_item_rarity=100.0,
        budget_cap_div=None,
        items={"Ring1": high_ring},
        equip_iir=105.0,
    )
    assert (
        export._compute_equip_item_rarity(sr_chase_pass.state, sr_chase_pass.sim)
        >= sr_chase_pass.state.stage.min_item_rarity
    )


def test_audit_lineage_unobtainable_and_duplicate_limit1() -> None:
    st_unob = SimpleNamespace(
        skills=(
            sim.EquippedSkill(name="Cyclone", supports=("Brutus' Brain",), enabled=True, role="clear"),
            sim.EquippedSkill(name="Earthrend", supports=("Catha's Brilliance",), enabled=True, role="boss"),
        )
    )
    findings: list[audit.AuditFinding] = []
    audit._audit_lineage_supports(st_unob, "Late", findings)
    unob = [f for f in findings if f.code == "UNOBTAINABLE_LINEAGE"]
    assert len(unob) == 2
    assert all(f.severity == "CRITICAL" for f in unob)

    st_dup = SimpleNamespace(
        skills=(
            sim.EquippedSkill(name="Cyclone", supports=("Dialla's Desire",), enabled=True, role="clear"),
            sim.EquippedSkill(name="Earthrend", supports=("Dialla's Desire",), enabled=True, role="boss"),
        )
    )
    findings_dup: list[audit.AuditFinding] = []
    audit._audit_lineage_supports(st_dup, "Chase", findings_dup)
    dup = [f for f in findings_dup if f.code == "DUPLICATE_LIMIT1_LINEAGE"]
    assert len(dup) == 1
    assert dup[0].severity == "CRITICAL"


def test_audit_unique_budget_and_5socket_vaal_morior_in_late() -> None:
    morior_5s = _make_item(
        slot="BodyArmour1",
        rarity="Unique",
        name="Morior Invictus",
        base_name="Grand Regalia",
        ilvl=82,
        augments=("Body Rune", "Iron Rune (Armour)", "Desert Rune", "Glacial Rune", "Storm Rune"),
        corrupted=True,
    )
    stage_late = StageSpec(
        stage_num=9,
        name="Late",
        tier="late",
        char_lv=85,
        passive_budget=100,
        asc_pts=8,
        ilvl_cap=82,
        max_support_tier=5,
        allow_lineage=True,
        max_links=6,
        budget_cap_div=50.0,
        require_ele_res_cap=True,
        min_pob_ehp=12000.0,
        max_respec_from_prev=15,
        min_item_rarity=30.0,
    )
    st = SimpleNamespace(items={"BodyArmour1": morior_5s})
    findings: list[audit.AuditFinding] = []
    audit._audit_unique_budget_and_variant_policy(st, stage_late, "Late", findings)
    bad = [f for f in findings if f.code == "UNIQUE_BUDGET_EXCEEDED"]
    assert bad
    assert any("Vaal +1 extra socket" in f.message for f in bad)
    assert all(f.severity == "CRITICAL" for f in bad)
