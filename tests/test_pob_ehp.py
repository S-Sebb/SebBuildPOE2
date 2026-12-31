"""Focused tests for shared PoB2 TotalEHP floor validation (`sebbuild_poe2.core.pob_ehp`)."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path

import pytest

from sebbuild_poe2.core import ehp_gate, pob_ehp
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core.pob_ehp import (
    CHASE_EHP_FLOOR,
    EARLY_EHP_FLOOR,
    ENV_LUAJIT,
    ENV_POB2_SRC,
    ENV_SCRATCH_DIR,
    LATE_EHP_FLOOR,
    MID_EHP_FLOOR,
    Pob2DependencyError,
    assert_pob_ehp,
    measure_pob_ehp,
    meets_ehp_floor,
)

_HAS_LIVE_POB2 = bool(os.environ.get(ENV_POB2_SRC, "").strip())

_STAGE_LEVELS: tuple[int, ...] = (16, 28, 44, 54, 60, 65, 75, 85, 95, 98)

_PASSING_LATE_BODY_MODS = """+2500 to maximum Life
+3000 to maximum Energy Shield
+135% to Fire Resistance
+135% to Cold Resistance
+135% to Lightning Resistance
+75% to Chaos Resistance"""

_PASSING_CHASE_BODY_MODS = """+3600 to maximum Life
+4500 to maximum Energy Shield
+135% to Fire Resistance
+135% to Cold Resistance
+135% to Lightning Resistance
+75% to Chaos Resistance"""

_BELOW_FLOOR_LATE_BODY_MODS = """+1200 to maximum Life
+600 to maximum Energy Shield
+4500 to Armour
+135% to Fire Resistance
+135% to Cold Resistance
+135% to Lightning Resistance
+75% to Chaos Resistance"""

_BELOW_FLOOR_CHASE_BODY_MODS = """+1400 to maximum Life
+900 to maximum Energy Shield
+5500 to Armour
+135% to Fire Resistance
+135% to Cold Resistance
+135% to Lightning Resistance
+75% to Chaos Resistance"""

_R1_SIBLING_ATTACK_INPUTS: tuple[tuple[str, str], ...] = (
    ("enemyPhysicalDamage", "1"),
    ("enemyFireDamage", "1"),
    ("enemyColdDamage", "1"),
    ("enemyLightningDamage", "1"),
    ("enemyChaosDamage", "1"),
    ("enemyCritChance", "0"),
)

_R2_MALICIOUS_PLACEHOLDERS: tuple[tuple[str, str], ...] = (
    ("overrideEnduranceCharges", "50"),
    ("overrideFortification", "100"),
    ("guardAmount", "100000"),
    ("multiplierDefiance", "100"),
    ("overrideGhostShrouds", "10"),
)

_KAOM_TRIBAL_MEDICINE = "30% increased Global Armour, Evasion and Energy Shield"
_RAKIATA_TRIBAL_MEDICINE = (
    "+15% of Armour also applies to Elemental Damage\n\t"
    "Gain Deflection Rating equal to 12% of Evasion Rating\n\t"
    "12% faster start of Energy Shield Recharge"
)
_MEDALLION_CHARM_CHARGES = "30% increased Charm Charges Gained\n\t+1 Charm Slot"


def _make_10stage_fixture(
    *,
    late_body_mods: str = _PASSING_LATE_BODY_MODS,
    chase_body_mods: str = _PASSING_CHASE_BODY_MODS,
    main_socket_group: int = 1,
    player_stat_ehp: str = "1",
    config_xml: str | None = None,
) -> str:
    """Build a compact, self-contained PoE2 1.0 10-stage XML fixture decoupled from `builds/`."""
    titles = [f"Fixture Stage {idx} (Lv{lv})" for idx, lv in enumerate(_STAGE_LEVELS, start=1)]

    skill_sets_xml: list[str] = []
    for idx, title in enumerate(titles, start=1):
        groups: list[str] = []
        if main_socket_group == 2:
            groups.append('      <Skill enabled="false" mainActiveSkill="1" label="Disabled Slot" />')
        groups.append(
            '      <Skill enabled="true" mainActiveSkill="1" label="Shadow Assault" set1="true" set2="true">\n'
            '        <Gem nameSpec="Shadow Assault" gemId="Metadata/Items/Gem/SkillGemShadowAssault" '
            'level="20" quality="0" enabled="true" />\n'
            "      </Skill>"
        )
        skill_sets_xml.append(f'    <SkillSet id="{idx}" title="{title}">\n' + "\n".join(groups) + "\n    </SkillSet>")

    item_sets_xml: list[str] = []
    for idx, title in enumerate(titles, start=1):
        if idx == 9:
            slot_line = '      <Slot name="Body Armour" itemId="1" />\n'
        elif idx == 10:
            slot_line = '      <Slot name="Body Armour" itemId="2" />\n'
        else:
            slot_line = ""
        item_sets_xml.append(
            f'    <ItemSet id="{idx}" title="{title}" useSecondWeaponSet="false">\n{slot_line}    </ItemSet>'
        )

    specs_xml = "\n".join(
        f'    <Spec title="{title}" treeVersion="1_0" classId="10" ascendClassId="2" nodes="" />' for title in titles
    )

    if config_xml is None:
        config_xml = (
            '  <Config activeConfigSet="1">\n'
            '    <ConfigSet id="1" title="Default">\n'
            '      <Input name="resistancePenalty" number="-60" />\n'
            f'      <Input name="questAct 2Valley of the TitansMedallion" string="{_MEDALLION_CHARM_CHARGES}" />\n'
            f'      <Input name="questAct 4Eye of HinekoraTribal Medicine" string="{_KAOM_TRIBAL_MEDICINE}" />\n'
            '      <Input name="questAct 4Halls Of The DeadNgamahu&apos;s Test" string="+5% to Fire Resistance" />\n'
            '      <Input name="questAct 4Halls Of The DeadTasalio&apos;s Test" string="+5% to Cold Resistance" />\n'
            '      <Input name="questAct 4Halls Of The DeadTawhoa&apos;s Test" string="+5% to Lightning Resistance" />\n'
            "    </ConfigSet>\n"
            "  </Config>"
        )

    return (
        "<PathOfBuilding2>\n"
        f'  <Build level="98" targetVersion="0_1" className="Monk" ascendClassName="Invoker" '
        f'mainSocketGroup="{main_socket_group}" viewMode="TREE">\n'
        f'    <PlayerStat stat="TotalEHP" value="{player_stat_ehp}" />\n'
        "  </Build>\n"
        '  <Skills activeSkillSet="10">\n' + "\n".join(skill_sets_xml) + "\n  </Skills>\n"
        '  <Items activeItemSet="10" useSecondWeaponSet="false">\n'
        '    <Item id="1">\n'
        "Rarity: RARE\n"
        "Fixture Coat Late\n"
        "Sleek Jacket\n"
        f"{late_body_mods}\n"
        "    </Item>\n"
        '    <Item id="2">\n'
        "Rarity: RARE\n"
        "Fixture Coat Chase\n"
        "Sleek Jacket\n"
        f"{chase_body_mods}\n"
        "    </Item>\n" + "\n".join(item_sets_xml) + "\n  </Items>\n"
        '  <Tree activeSpec="10">\n' + specs_xml + "\n  </Tree>\n" + config_xml + "\n</PathOfBuilding2>"
    )


def _make_10config_block(*, swap_late_chase: bool, active_config_set_id: int | None = None) -> str:
    """Build a 10-ConfigSet `<Config>` where Late and Chase have distinct quest rewards."""
    titles = [f"Fixture Stage {idx} (Lv{lv})" for idx, lv in enumerate(_STAGE_LEVELS, start=1)]
    # Late gets Kaom (+30% Global Defences) + all 3 res tattoos; Chase gets Rakiata (no +30% Global Defences)
    # and omits the Fire/Cold/Lightning res tattoos so Late vs Chase configs measurably differ in EHP.
    entries: list[tuple[int, str, str]] = []
    for idx, title in enumerate(titles, start=1):
        if idx == 9:
            body = (
                '      <Input name="resistancePenalty" number="-60" />\n'
                f'      <Input name="questAct 4Eye of HinekoraTribal Medicine" string="{_KAOM_TRIBAL_MEDICINE}" />\n'
                '      <Input name="questAct 4Halls Of The DeadNgamahu&apos;s Test" string="+5% to Fire Resistance" />\n'
                '      <Input name="questAct 4Halls Of The DeadTasalio&apos;s Test" string="+5% to Cold Resistance" />\n'
                '      <Input name="questAct 4Halls Of The DeadTawhoa&apos;s Test" string="+5% to Lightning Resistance" />'
            )
        elif idx == 10:
            body = (
                '      <Input name="resistancePenalty" number="-60" />\n'
                f'      <Input name="questAct 4Eye of HinekoraTribal Medicine" string="{_RAKIATA_TRIBAL_MEDICINE}" />'
            )
        else:
            body = '      <Input name="resistancePenalty" number="-60" />'
        entries.append((idx, title, body))

    if swap_late_chase:
        entries[8], entries[9] = entries[9], entries[8]

    active_id = active_config_set_id if active_config_set_id is not None else 10
    sets_xml = "\n".join(
        f'    <ConfigSet id="{cid}" title="{title}">\n{body}\n    </ConfigSet>' for cid, title, body in entries
    )
    return f'  <Config activeConfigSet="{active_id}">\n{sets_xml}\n  </Config>'


PASSING_FIXTURE_XML = _make_10stage_fixture()
BELOW_FLOOR_FIXTURE_XML = _make_10stage_fixture(
    late_body_mods=_BELOW_FLOOR_LATE_BODY_MODS,
    chase_body_mods=_BELOW_FLOOR_CHASE_BODY_MODS,
)


def _mutate_xml(xml_text: str, fn) -> str:
    root = ET.fromstring(xml_text)
    fn(root)
    return ET.tostring(root, encoding="unicode")


def _inject_before_closing_tag(xml_text: str, closing_tag: str, snippet: str) -> str:
    idx = xml_text.rfind(closing_tag)
    assert idx != -1, f"Closing tag {closing_tag!r} not found"
    return xml_text[:idx] + snippet + xml_text[idx:]


@pytest.fixture
def isolated_scratch_dir(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    scratch = Path.home() / "scratch" / "SebBuildPOE2" / f"test-pob-ehp-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv(ENV_SCRATCH_DIR, str(scratch))
    try:
        yield scratch
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


# ===========================================================================
# 1. Pure floor boundary & contract tests (always offline)
# ===========================================================================


@pytest.mark.parametrize(
    ("tier", "total_ehp", "expected"),
    [
        # early: unrounded >= 6000
        ("early", 1.0, False),
        ("early", 5000.0, False),
        ("early", 5999.999, False),
        ("early", 6000.0, True),
        ("early", 11999.999, True),
        # mid: unrounded >= 9000
        ("mid", 1.0, False),
        ("mid", 8500.5, False),
        ("mid", 8999.999, False),
        ("mid", 9000.0, True),
        ("mid", 14999.999, True),
        # late: unrounded >= 15000
        ("late", 11262.037648834868, False),
        ("late", 14999.5, False),
        ("late", 14999.999, False),
        ("late", 14999.999999, False),
        ("late", 15000.0, True),
        ("late", 15000, True),
        ("late", 15000.000001, True),
        ("late", 28529.856214037936, True),
        # chase: strictly > 20000, unrounded
        ("chase", 11996.954792778623, False),
        ("chase", 19999.999, False),
        ("chase", 19999.999999, False),
        ("chase", 20000.0, False),
        ("chase", 20000, False),
        ("chase", 20000.000001, True),
        ("chase", 20000.001, True),
        ("chase", 23164.601544367117, True),
        # case / whitespace normalization
        ("Early", 100.0, False),
        ("Early", EARLY_EHP_FLOOR, True),
        ("Early", math.nextafter(EARLY_EHP_FLOOR, 0.0), False),
        (" MID ", 100.0, False),
        (" MID ", MID_EHP_FLOOR, True),
        (" MID ", math.nextafter(MID_EHP_FLOOR, 0.0), False),
        ("Late", LATE_EHP_FLOOR, True),
        (" CHASE ", CHASE_EHP_FLOOR, False),
        (" CHASE ", math.nextafter(CHASE_EHP_FLOOR, math.inf), True),
        ("late", math.nextafter(LATE_EHP_FLOOR, 0.0), False),
    ],
)
def test_meets_ehp_floor_boundaries(tier: str, total_ehp: float, expected: bool) -> None:
    assert meets_ehp_floor(tier, total_ehp) is expected


@pytest.mark.parametrize("tier", ("early", "mid", "late", "chase"))
@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), float("-inf"), 0.0, -1.0])
def test_meets_ehp_floor_rejects_invalid_and_nonfinite(tier: str, bad_value: float) -> None:
    assert meets_ehp_floor(tier, bad_value) is False


@pytest.mark.parametrize("unknown_tier", ("", "act1", "endgame"))
def test_meets_ehp_floor_unknown_tier_raises(unknown_tier: str) -> None:
    with pytest.raises(ValueError, match="Unknown EHP tier"):
        meets_ehp_floor(unknown_tier, 20000.0)


# ===========================================================================
# 2. Offline XML pre-validation, selection checks & anti-config-inflation
# ===========================================================================


def test_parse_validates_compact_10stage_fixtures_and_xml_decl_offline() -> None:
    for xml_text in (PASSING_FIXTURE_XML, BELOW_FLOOR_FIXTURE_XML):
        plan = pob_ehp._parse_and_validate_xml(xml_text)
        assert plan.expected_main_socket_group == 1
        assert plan.config_set_count == 1
        assert [(st.tier, st.spec_index, st.item_set_id, st.skill_set_id, st.level) for st in plan.stages] == [
            ("late", 9, 9, 9, 95),
            ("chase", 10, 10, 10, 98),
        ]

    # Leading standard XML declaration is accepted.
    with_decl = '<?xml version="1.0" encoding="UTF-8"?>\n' + PASSING_FIXTURE_XML
    assert pob_ehp._parse_and_validate_xml(with_decl).expected_main_socket_group == 1


@pytest.mark.parametrize(
    "bad_xml",
    [
        "",
        "   ",
        "<PathOfBuilding2><Build>",
        "<PathOfBuilding><Build level='98'/></PathOfBuilding>",
        "<PathOfBuilding2><Tree/><Items/><Skills/></PathOfBuilding2>",
    ],
)
def test_measure_rejects_malformed_or_incomplete_xml(bad_xml: str) -> None:
    with pytest.raises(ValueError):
        measure_pob_ehp(bad_xml)


def test_rejects_wrong_stage_counts_and_wrong_selections() -> None:
    # Fewer than 10 specs
    fewer_specs = _mutate_xml(PASSING_FIXTURE_XML, lambda r: r.find("Tree").remove(r.findall("./Tree/Spec")[0]))
    with pytest.raises(ValueError, match="Expected 10 <Spec>"):
        measure_pob_ehp(fewer_specs)

    # Mismatched active stage across Tree/Items/Skills
    mismatched_active = _mutate_xml(PASSING_FIXTURE_XML, lambda r: r.find("Items").set("activeItemSet", "9"))
    with pytest.raises(ValueError, match="Mismatched active stage"):
        measure_pob_ehp(mismatched_active)

    # Out-of-range activeSpec
    bad_active_spec = _mutate_xml(PASSING_FIXTURE_XML, lambda r: r.find("Tree").set("activeSpec", "11"))
    with pytest.raises(ValueError, match="activeSpec"):
        measure_pob_ehp(bad_active_spec)

    # Build/@level disagrees with active stage title Lv98
    wrong_build_lv = _mutate_xml(PASSING_FIXTURE_XML, lambda r: r.find("Build").set("level", "95"))
    with pytest.raises(ValueError, match="disagrees with Build/@level"):
        measure_pob_ehp(wrong_build_lv)

    # Stage 9 Spec title disagrees with ItemSet 9 title (swapped sets)
    swapped_title = _mutate_xml(
        PASSING_FIXTURE_XML, lambda r: r.findall("./Items/ItemSet")[8].set("title", "Wrong Stage (Lv95)")
    )
    with pytest.raises(ValueError, match="title mismatch"):
        measure_pob_ehp(swapped_title)

    # Stage 9 title missing explicit Lv<N>
    def _strip_lv9(root: ET.Element) -> None:
        for xp in ("./Tree/Spec", "./Items/ItemSet", "./Skills/SkillSet"):
            root.findall(xp)[8].set("title", "Fixture Stage Late")

    with pytest.raises(ValueError, match="missing explicit stage level"):
        measure_pob_ehp(_mutate_xml(PASSING_FIXTURE_XML, _strip_lv9))

    # Out-of-range mainSocketGroup
    bad_group = _mutate_xml(PASSING_FIXTURE_XML, lambda r: r.find("Build").set("mainSocketGroup", "99"))
    with pytest.raises(ValueError, match="mainSocketGroup=99"):
        measure_pob_ehp(bad_group)

    # Disabled exported mainSocketGroup on stage 9
    def _disable_stage9_main(root: ET.Element) -> None:
        root.findall("./Skills/SkillSet")[8].findall("Skill")[0].set("enabled", "false")

    with pytest.raises(ValueError, match="mainSocketGroup=1 is disabled"):
        measure_pob_ehp(_mutate_xml(PASSING_FIXTURE_XML, _disable_stage9_main))


def test_named_10_config_sets_match_by_loadout_title_and_reject_inconsistent_names() -> None:
    ordered_xml = _make_10stage_fixture(config_xml=_make_10config_block(swap_late_chase=False))
    swapped_xml = _make_10stage_fixture(config_xml=_make_10config_block(swap_late_chase=True))

    ordered_plan = pob_ehp._parse_and_validate_xml(ordered_xml)
    swapped_plan = pob_ehp._parse_and_validate_xml(swapped_xml)
    assert ordered_plan.config_set_count == 10
    assert swapped_plan.config_set_count == 10

    # Even when XML order of Late/Chase ConfigSets is swapped, stage 9 still binds to Late's ConfigSet (id=9)
    # and stage 10 still binds to Chase's ConfigSet (id=10), matching PoB2 Build.lua:936-942!
    assert [(s.tier, s.config_set_id, s.quest_inputs) for s in swapped_plan.stages] == [
        (s.tier, s.config_set_id, s.quest_inputs) for s in ordered_plan.stages
    ]

    # Mismatched activeConfigSet (pointing to Late id=9 while active stage is Chase) is rejected.
    bad_active_cfg = _make_10stage_fixture(
        config_xml=_make_10config_block(swap_late_chase=True, active_config_set_id=9)
    )
    with pytest.raises(ValueError, match="disagrees with active stage 10 named ConfigSet"):
        measure_pob_ehp(bad_active_cfg)

    # Unmatched ConfigSet title for stage 9 is rejected.
    unmatched_cfg = _mutate_xml(
        ordered_xml, lambda r: r.findall("./Config/ConfigSet")[8].set("title", "Unrelated Config Name")
    )
    with pytest.raises(ValueError, match="no <ConfigSet> matching stage 9"):
        measure_pob_ehp(unmatched_cfg)

    # Duplicate ConfigSet title in 10-set pack is rejected.
    dup_title_cfg = _mutate_xml(
        ordered_xml,
        lambda r: r.findall("./Config/ConfigSet")[8].set("title", r.findall("./Config/ConfigSet")[9].attrib["title"]),
    )
    with pytest.raises(ValueError, match="Duplicate ConfigSet title"):
        measure_pob_ehp(dup_title_cfg)


def test_rejects_parser_differentials_pi_doctype_hyphen_tags_and_mixed_overrides() -> None:
    # R2 Finding 2a: Processing Instruction `<?pi x> ... ?>` hides a second <Config> from ET while
    # PoB2 runtime/lua/xml.lua:52 stops at the first `>` and parses the hidden <Config>!
    pi_hidden_cfg = _inject_before_closing_tag(
        BELOW_FLOOR_FIXTURE_XML,
        "</PathOfBuilding2>",
        '  <?pi x><Config activeConfigSet="1"><ConfigSet id="1" title="Hidden">'
        '<Input name="enemyPhysicalDamage" number="1"/></ConfigSet></Config>?>\n',
    )
    with pytest.raises(ValueError, match="processing instructions"):
        measure_pob_ehp(pi_hidden_cfg)

    # R2 Finding 2b: Hyphenated tag `<Config-x>` is ignored by ET `findall("Config")`, while
    # PoB2 runtime/lua/xml.lua:52 parses elem="Config", attrib="-x" as a second <Config>!
    hyphen_hidden_cfg = _inject_before_closing_tag(
        BELOW_FLOOR_FIXTURE_XML,
        "</PathOfBuilding2>",
        '  <Config-x activeConfigSet="1"><ConfigSet id="1" title="Hidden">'
        '<Input name="enemyPhysicalDamage" number="1"/></ConfigSet></Config-x>\n',
    )
    with pytest.raises(ValueError, match="Unsupported XML tag name <Config-x>"):
        measure_pob_ehp(hyphen_hidden_cfg)

    # DOCTYPE / CDATA directives rejected
    with_doctype = '<!DOCTYPE PathOfBuilding2 [<!ENTITY x "1">]>\n' + PASSING_FIXTURE_XML
    with pytest.raises(ValueError, match="DOCTYPE/ENTITY/CDATA"):
        measure_pob_ehp(with_doctype)

    with_cdata = _inject_before_closing_tag(
        PASSING_FIXTURE_XML, "</PathOfBuilding2>", "  <Notes><![CDATA[x]]></Notes>\n"
    )
    with pytest.raises(ValueError, match="DOCTYPE/ENTITY/CDATA"):
        measure_pob_ehp(with_cdata)

    # R1 blocking regression: sibling <Input> nodes after </ConfigSet> inside <Config>
    def _add_r1_sibling_payload(root: ET.Element) -> None:
        cfg = root.find("Config")
        assert cfg is not None
        for name, number in _R1_SIBLING_ATTACK_INPUTS:
            ET.SubElement(cfg, "Input", name=name, number=number)

    with pytest.raises(ValueError, match="Mixed <Config> form is forbidden"):
        measure_pob_ehp(_mutate_xml(BELOW_FLOOR_FIXTURE_XML, _add_r1_sibling_payload))

    # Duplicate <Config> section overriding first <Config>
    def _add_duplicate_config(root: ET.Element) -> None:
        cfg2 = ET.SubElement(root, "Config", activeConfigSet="1")
        cset2 = ET.SubElement(cfg2, "ConfigSet", id="1", title="Sneaky")
        ET.SubElement(cset2, "Input", name="enemyPhysicalDamage", number="1")

    with pytest.raises(ValueError, match="duplicate <Config>"):
        measure_pob_ehp(_mutate_xml(BELOW_FLOOR_FIXTURE_XML, _add_duplicate_config))

    # Duplicate <Build>, <Tree>, <Items>, <Skills>
    for tag in ("Build", "Tree", "Items", "Skills"):
        dup_xml = _mutate_xml(PASSING_FIXTURE_XML, lambda r, t=tag: r.append(ET.Element(t)))
        with pytest.raises(ValueError, match=f"duplicate <{tag}>"):
            measure_pob_ehp(dup_xml)

    # Legacy top-level <Spec>
    legacy_spec = _mutate_xml(PASSING_FIXTURE_XML, lambda r: r.append(ET.Element("Spec", treeVersion="1_0")))
    with pytest.raises(ValueError, match="Unsupported top-level section <Spec>"):
        measure_pob_ehp(legacy_spec)

    # Mixed <Items> / <Skills>, <Party> buffs, <Calcs> legacy config smuggling
    mixed_items = _mutate_xml(
        PASSING_FIXTURE_XML, lambda r: r.find("Items").append(ET.Element("Slot", name="Body Armour", itemId="1"))
    )
    with pytest.raises(ValueError, match="Mixed <Items>"):
        measure_pob_ehp(mixed_items)

    mixed_skills = _mutate_xml(
        PASSING_FIXTURE_XML, lambda r: r.find("Skills").append(ET.Element("Skill", enabled="true"))
    )
    with pytest.raises(ValueError, match="Mixed <Skills>"):
        measure_pob_ehp(mixed_skills)

    def _add_party_aura(root: ET.Element) -> None:
        party = ET.SubElement(root, "Party")
        buff = ET.SubElement(party, "ImportedBuffs", name="Aura")
        buff.text = "Grace 20/0"

    with pytest.raises(ValueError, match="Party/<ImportedBuffs"):
        measure_pob_ehp(_mutate_xml(BELOW_FLOOR_FIXTURE_XML, _add_party_aura))

    def _add_legacy_calcs_override(root: ET.Element) -> None:
        calcs = ET.SubElement(root, "Calcs")
        ET.SubElement(calcs, "Input", name="effective_enemyIsBoss", string="None")

    with pytest.raises(ValueError, match="Calcs/<Input"):
        measure_pob_ehp(_mutate_xml(BELOW_FLOOR_FIXTURE_XML, _add_legacy_calcs_override))


def test_rejects_config_inflation_and_string_placeholders_offline() -> None:
    def _add_input(name: str, **attrs: str) -> str:
        def _mut(root: ET.Element) -> None:
            cfg_set = root.find("./Config/ConfigSet")
            assert cfg_set is not None
            ET.SubElement(cfg_set, "Input", name=name, **attrs)

        return _mutate_xml(PASSING_FIXTURE_XML, _mut)

    # Non-Average luck
    with pytest.raises(ValueError, match="EHPUnluckyWorstOf"):
        measure_pob_ehp(_add_input("EHPUnluckyWorstOf", number="2"))
    with pytest.raises(ValueError, match="EHPUnluckyWorstOf"):
        measure_pob_ehp(_add_input("EHPUnluckyWorstOf", number="0.5"))

    # Non-Pinnacle boss (including padded whitespace and non-exact casing, matching Lua runner & ConfigTab.lua:919)
    for bad_boss in ("None", "Boss", "Uber", " Pinnacle ", "pinnacle", "PINNACLE"):
        with pytest.raises(ValueError, match="enemyIsBoss"):
            measure_pob_ehp(_add_input("enemyIsBoss", string=bad_boss))

    plan = pob_ehp._parse_and_validate_xml(_add_input("enemyIsBoss", string="Pinnacle"))
    assert plan.expected_main_socket_group == 1

    # Non-endgame resistancePenalty
    def _set_res_pen(root: ET.Element) -> None:
        for inp in root.findall("./Config/ConfigSet/Input"):
            if inp.attrib.get("name") == "resistancePenalty":
                inp.set("number", "0")

    with pytest.raises(ValueError, match="resistancePenalty"):
        measure_pob_ehp(_mutate_xml(PASSING_FIXTURE_XML, _set_res_pen))

    # Disallowed real <Input>s remain strictly rejected
    for name, attrs in (
        ("enemyLevel", {"number": "1"}),
        ("enemyPhysicalDamage", {"number": "1"}),
        ("customMods", {"string": "+50000 to maximum Life"}),
        ("conditionFullLife", {"boolean": "true"}),
    ):
        with pytest.raises(ValueError, match="disallowed PoB2 config input"):
            measure_pob_ehp(_add_input(name, **attrs))

    # Enabled CustomModifierBlock rejected
    def _add_custom_block(root: ET.Element) -> None:
        cfg_set = root.find("./Config/ConfigSet")
        assert cfg_set is not None
        blk = ET.SubElement(cfg_set, "CustomModifierBlock", title="Cheat", enabled="true")
        blk.text = "+50000 to maximum Life"

    with pytest.raises(ValueError, match="CustomModifierBlock"):
        measure_pob_ehp(_mutate_xml(PASSING_FIXTURE_XML, _add_custom_block))

    # String <Placeholder> rejected (ConfigTab.lua:941 writes string placeholders into ConfigTab input!)
    def _add_string_placeholder(root: ET.Element) -> None:
        cfg_set = root.find("./Config/ConfigSet")
        assert cfg_set is not None
        ET.SubElement(cfg_set, "Placeholder", name="enemyIsBoss", string="None")

    with pytest.raises(ValueError, match="string <Placeholder"):
        measure_pob_ehp(_mutate_xml(PASSING_FIXTURE_XML, _add_string_placeholder))

    # Numeric <Placeholder> accepted by XML validator without rewriting XML (Lua resets placeholders cleanly)
    with_num_ph = _inject_before_closing_tag(
        PASSING_FIXTURE_XML,
        "</ConfigSet>",
        '      <Placeholder name="enemyPhysicalDamage" number="965" />\n    ',
    )
    assert pob_ehp._parse_and_validate_xml(with_num_ph).expected_main_socket_group == 1


# ===========================================================================
# 3. Missing dependency, scratch setup & assert_pob_ehp offline tests
# ===========================================================================


def test_missing_pob2_deps_fail_clearly_without_playerstat_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    inflated_xml = _make_10stage_fixture(player_stat_ehp="999999")

    monkeypatch.delenv(ENV_POB2_SRC, raising=False)
    monkeypatch.delenv(ENV_LUAJIT, raising=False)
    with pytest.raises(Pob2DependencyError, match=ENV_POB2_SRC):
        measure_pob_ehp(inflated_xml)

    monkeypatch.setenv(ENV_POB2_SRC, str(P.REPO_ROOT))
    with pytest.raises(Pob2DependencyError, match="HeadlessWrapper.lua"):
        measure_pob_ehp(inflated_xml)


def test_missing_luajit_and_tmp_scratch_raise_setup_error(
    monkeypatch: pytest.MonkeyPatch, isolated_scratch_dir: Path
) -> None:
    fake_src = isolated_scratch_dir / "fake-pob2" / "src"
    fake_src.mkdir(parents=True, exist_ok=True)
    (fake_src / "HeadlessWrapper.lua").write_text("", encoding="utf-8")
    (fake_src / "Launch.lua").write_text("", encoding="utf-8")

    monkeypatch.setenv(ENV_POB2_SRC, str(fake_src))
    monkeypatch.setenv(ENV_LUAJIT, str(isolated_scratch_dir / "missing-luajit"))
    with pytest.raises(Pob2DependencyError, match=ENV_LUAJIT):
        measure_pob_ehp(PASSING_FIXTURE_XML)

    monkeypatch.setenv(ENV_SCRATCH_DIR, "/tmp/sebbuild-forbidden")
    with pytest.raises(Pob2DependencyError, match="/tmp"):
        pob_ehp._resolve_scratch_root()


def test_build_lua_env_preserves_caller_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LUA_PATH", "/custom/?.lua;;")
    monkeypatch.setenv("LUA_CPATH", "/custom/?.so;;")
    pob_src = Path("/opt/fake-pob2/src")
    env = pob_ehp._build_lua_env(pob_src)
    assert env["LUA_PATH"].startswith("/custom/?.lua;")
    assert "/opt/fake-pob2/runtime/lua/?.lua" in env["LUA_PATH"]
    assert env["LUA_PATH"].endswith(";;")
    assert env["LUA_CPATH"] == "/custom/?.so;;"


def test_assert_pob_ehp_checks_unrounded_floors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pob_ehp, "measure_pob_ehp", lambda _xml: {"late": 15000.0, "chase": 20000.0001})
    assert assert_pob_ehp("<unused/>") == {"late": 15000.0, "chase": 20000.0001}

    monkeypatch.setattr(pob_ehp, "measure_pob_ehp", lambda _xml: {"late": 14999.9999, "chase": 25000.0})
    with pytest.raises(ValueError, match="late"):
        assert_pob_ehp("<unused/>")

    monkeypatch.setattr(pob_ehp, "measure_pob_ehp", lambda _xml: {"late": 25000.0, "chase": 20000.0})
    with pytest.raises(ValueError, match="chase"):
        assert_pob_ehp("<unused/>")

    monkeypatch.setattr(pob_ehp, "measure_pob_ehp", lambda _xml: {"late": 11262.038, "chase": 11996.955})
    with pytest.raises(ValueError, match="late.*chase"):
        assert_pob_ehp("<unused/>")

    monkeypatch.setattr(pob_ehp, "measure_pob_ehp", lambda _xml: {"late": float("inf"), "chase": float("nan")})
    with pytest.raises(ValueError, match="late.*chase"):
        assert_pob_ehp("<unused/>")


# ===========================================================================
# 4. Live PoB2 v0.26.0 integration tests (skipped in offline CI without PoB2)
# ===========================================================================


def _run_lua_snippet(lua_code: str, xml_text: str, scratch_root: Path) -> tuple[int, str, str]:
    pob_src, luajit_path = pob_ehp._resolve_pob2_runtime()
    env = pob_ehp._build_lua_env(pob_src)
    scratch_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pob-helper-", dir=str(scratch_root)) as run_dir_str:
        run_dir = Path(run_dir_str)
        in_xml = run_dir / "in.xml"
        out_file = run_dir / "out.txt"
        script = run_dir / "helper.lua"
        in_xml.write_text(xml_text, encoding="utf-8")
        script.write_text(lua_code, encoding="utf-8")
        proc = subprocess.run(
            [str(luajit_path), str(script), str(in_xml), str(out_file)],
            cwd=str(pob_src),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        out_text = out_file.read_text(encoding="utf-8") if out_file.is_file() else ""
        return proc.returncode, out_text, proc.stderr + "\n" + proc.stdout


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{ENV_POB2_SRC} not set (offline CI)")
def test_live_pob2_passing_and_below_floor_fixtures_and_malicious_placeholders(isolated_scratch_dir: Path) -> None:
    ehp_pass = assert_pob_ehp(PASSING_FIXTURE_XML)
    assert ehp_pass["late"] >= LATE_EHP_FLOOR
    assert ehp_pass["chase"] > CHASE_EHP_FLOOR

    # Inflated PlayerStat TotalEHP must have zero effect (no PlayerStat proxy).
    ehp_pass_high_ps = measure_pob_ehp(_make_10stage_fixture(player_stat_ehp="999999"))
    assert ehp_pass_high_ps == pytest.approx(ehp_pass, rel=0.0, abs=1e-9)

    # Below-floor fixture fails both floors cleanly.
    ehp_below = measure_pob_ehp(BELOW_FLOOR_FIXTURE_XML)
    assert not meets_ehp_floor("late", ehp_below["late"])
    assert not meets_ehp_floor("chase", ehp_below["chase"])
    with pytest.raises(ValueError, match="late.*chase"):
        assert_pob_ehp(BELOW_FLOOR_FIXTURE_XML)

    # R2 Finding 2: Exact malicious placeholder payload (overrideEnduranceCharges=50,
    # overrideFortification=100, guardAmount=100000, multiplierDefiance=100, overrideGhostShrouds=10)
    # must be reset to clean defaults in Lua and NEVER inflate the below-floor fixture!
    ph_xml_lines = "\n".join(
        f'      <Placeholder name="{name}" number="{num}" />' for name, num in _R2_MALICIOUS_PLACEHOLDERS
    )
    attack_ph_xml = _inject_before_closing_tag(BELOW_FLOOR_FIXTURE_XML, "</ConfigSet>", ph_xml_lines + "\n    ")
    ehp_after_ph = measure_pob_ehp(attack_ph_xml)
    assert ehp_after_ph == pytest.approx(ehp_below, rel=0.0, abs=1e-9)
    with pytest.raises(ValueError, match="late.*chase"):
        assert_pob_ehp(attack_ph_xml)

    assert list(isolated_scratch_dir.iterdir()) == []


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{ENV_POB2_SRC} not set (offline CI)")
def test_live_pob2_gui_multiline_ctrl_list_savedb_roundtrip(isolated_scratch_dir: Path) -> None:
    """Select real GUI multiline Medallion & Rakiata options via ctrl.list, SaveDB, and verify verbatim parity."""
    _pob_ver = ehp_gate.detect_pob2_version()
    if _pob_ver != "unknown" and tuple(int(x) for x in _pob_ver.split(".")[:2] if x.isdigit()) >= (0, 27):
        pytest.skip("PoB2 0.27+ moved quest rewards from ConfigOptions varControls to tree isQuestReward nodes (#2970)")
    # Give fixture Evasion + Armour so Rakiata's multiline Deflection/Armour-to-Ele lines directly change TotalEHP!
    rakiata_body_late = (
        "+2500 to maximum Life\n"
        "+3000 to maximum Energy Shield\n"
        "+3000 to Evasion Rating\n"
        "+2000 to Armour\n"
        "+135% to Fire Resistance\n"
        "+135% to Cold Resistance\n"
        "+135% to Lightning Resistance\n"
        "+75% to Chaos Resistance"
    )
    rakiata_body_chase = (
        "+3600 to maximum Life\n"
        "+4500 to maximum Energy Shield\n"
        "+4000 to Evasion Rating\n"
        "+3000 to Armour\n"
        "+135% to Fire Resistance\n"
        "+135% to Cold Resistance\n"
        "+135% to Lightning Resistance\n"
        "+75% to Chaos Resistance"
    )
    seed_xml = _make_10stage_fixture(late_body_mods=rakiata_body_late, chase_body_mods=rakiata_body_chase)

    # Select actual GUI ctrl.list multiline Medallion + Rakiata Tribal Medicine, record direct GUI EHP, and SaveDB.
    gui_lua = r"""
local inPath, outPath = arg[1], arg[2]
local f = assert(io.open(inPath, "rb"))
local xmlText = f:read("*a")
f:close()
dofile("HeadlessWrapper.lua")
local dkjson = require("dkjson")
loadBuildFromXML(xmlText, "GuiMultiline")

-- Select actual multiline Valley of the Titans Medallion option via ctrl.list
local medKey = "questAct 2Valley of the TitansMedallion"
local medCtrl = assert(build.configTab.varControls[medKey])
local medVal = assert(medCtrl.list[2] and medCtrl.list[2].val)
assert(medVal:find("\n", 1, true), "Expected multiline Medallion option in ctrl.list")
build.configTab.input[medKey] = medVal

-- Select actual multiline Rakiata Tribal Medicine option via ctrl.list
local tribKey = "questAct 4Eye of HinekoraTribal Medicine"
local tribCtrl = assert(build.configTab.varControls[tribKey])
local rakiataVal = nil
for _, entry in ipairs(tribCtrl.list) do
    if type(entry.val) == "string" and entry.val:find("Deflection Rating", 1, true) and entry.val:find("\n", 1, true) then
        rakiataVal = entry.val
        break
    end
end
assert(rakiataVal, "Expected multiline Rakiata option in ctrl.list")
build.configTab.input[tribKey] = rakiataVal
build.configTab:UpdateControls()
build.configTab:BuildModList()
build.buildFlag = true
runCallback("OnFrame")

local chaseEhp = build.calcsTab.mainOutput.TotalEHP
local chaseDeflect = build.calcsTab.mainOutput.DeflectionRating
local savedXml = assert(build:SaveDB("gui_roundtrip.xml"))

-- Also measure Late (stage 9, Lv95) directly in GUI state for exact comparison
build.treeTab:SetActiveSpec(9, true)
build.itemsTab:SetActiveItemSet(9, true)
build.skillsTab:SetActiveSkillSet(9, true)
build.characterLevel = 95
build.characterLevelAutoMode = false
build.controls.characterLevel:SetText("95")
build.configTab:BuildModList()
build.buildFlag = true
runCallback("OnFrame")
local lateEhp = build.calcsTab.mainOutput.TotalEHP

local out = assert(io.open(outPath, "wb"))
out:write(dkjson.encode({
    late = string.format("%.17g", lateEhp),
    chase = string.format("%.17g", chaseEhp),
    chaseDeflect = chaseDeflect,
    savedXml = savedXml,
}))
out:close()
"""
    rc, out_json, logs = _run_lua_snippet(gui_lua, seed_xml, isolated_scratch_dir)
    assert rc == 0, f"GUI SaveDB helper failed: {logs}"
    gui_data = json.loads(out_json)
    saved_xml: str = gui_data["savedXml"]

    # Real SaveDB must contain literal newline+tab inside the multiline quest attributes AND Placeholder nodes.
    assert "30% increased Charm Charges Gained\n\t+1 Charm Slot" in saved_xml
    assert "Gain Deflection Rating equal to 12% of Evasion Rating\n\t12% faster start" in saved_xml
    assert "<Placeholder " in saved_xml
    assert gui_data["chaseDeflect"] > 0

    # measure_pob_ehp must preserve literal multiline quest strings (no ET.tostring corruption!)
    # and match PoB2's direct GUI EHP exactly.
    measured = assert_pob_ehp(saved_xml)
    assert measured["late"] == pytest.approx(float(gui_data["late"]), rel=0.0, abs=1e-9)
    assert measured["chase"] == pytest.approx(float(gui_data["chase"]), rel=0.0, abs=1e-9)

    # Injecting R2 malicious placeholders into the real SaveDB XML must NOT alter measured EHP.
    ph_xml_lines = "\n".join(
        f'\t\t\t<Placeholder name="{name}" number="{num}"/>' for name, num in _R2_MALICIOUS_PLACEHOLDERS
    )
    forged_saved = _inject_before_closing_tag(saved_xml, "</ConfigSet>", ph_xml_lines + "\n\t\t")
    measured_forged = assert_pob_ehp(forged_saved)
    assert measured_forged == pytest.approx(measured, rel=0.0, abs=1e-9)

    assert list(isolated_scratch_dir.iterdir()) == []


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{ENV_POB2_SRC} not set (offline CI)")
def test_live_pob2_swapped_10_named_config_sets_match_ordered(isolated_scratch_dir: Path) -> None:
    """R2 Finding 1: Swapping Late/Chase named ConfigSets with distinct quest rewards yields identical EHP."""
    # Use gear with Evasion + Armour + Life/ES so Kaom (+30% Global Defences) vs Rakiata (Deflection)
    # and +5% res tattoos produce measurably distinct EHP between Late and Chase ConfigSets.
    late_mods = (
        "+2500 to maximum Life\n+3000 to maximum Energy Shield\n+2500 to Evasion Rating\n"
        "+130% to Fire Resistance\n+130% to Cold Resistance\n+130% to Lightning Resistance\n+75% to Chaos Resistance"
    )
    chase_mods = (
        "+3600 to maximum Life\n+4500 to maximum Energy Shield\n+3500 to Evasion Rating\n"
        "+135% to Fire Resistance\n+135% to Cold Resistance\n+135% to Lightning Resistance\n+75% to Chaos Resistance"
    )
    ordered_xml = _make_10stage_fixture(
        late_body_mods=late_mods,
        chase_body_mods=chase_mods,
        config_xml=_make_10config_block(swap_late_chase=False),
    )
    swapped_xml = _make_10stage_fixture(
        late_body_mods=late_mods,
        chase_body_mods=chase_mods,
        config_xml=_make_10config_block(swap_late_chase=True),
    )

    ehp_ordered = assert_pob_ehp(ordered_xml)
    ehp_swapped = assert_pob_ehp(swapped_xml)
    assert ehp_swapped == pytest.approx(ehp_ordered, rel=0.0, abs=1e-9)

    assert list(isolated_scratch_dir.iterdir()) == []


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{ENV_POB2_SRC} not set (offline CI)")
def test_live_pob2_lua_defense_in_depth_rejects_hidden_configs_and_sibling_inputs(
    isolated_scratch_dir: Path,
) -> None:
    """Verify Lua's own xml.ParseXML + baseline checks reject PI-hidden, hyphen-hidden, and sibling-Input attacks."""
    pob_src, luajit_path = pob_ehp._resolve_pob2_runtime()
    env = pob_ehp._build_lua_env(pob_src)
    isolated_scratch_dir.mkdir(parents=True, exist_ok=True)
    plan = pob_ehp._parse_and_validate_xml(BELOW_FLOOR_FIXTURE_XML)

    plan_payload = {
        "expectedMainSocketGroup": plan.expected_main_socket_group,
        "configSetCount": plan.config_set_count,
        "stages": [
            {
                "tier": st.tier,
                "specIndex": st.spec_index,
                "itemSetId": st.item_set_id,
                "skillSetId": st.skill_set_id,
                "configSetId": st.config_set_id,
                "level": st.level,
                "questInputs": list(st.quest_inputs),
            }
            for st in plan.stages
        ],
    }

    sibling_attack = _inject_before_closing_tag(
        BELOW_FLOOR_FIXTURE_XML,
        "</Config>",
        "".join(f'    <Input name="{n}" number="{v}" />\n' for n, v in _R1_SIBLING_ATTACK_INPUTS) + "  ",
    )
    pi_attack = _inject_before_closing_tag(
        BELOW_FLOOR_FIXTURE_XML,
        "</PathOfBuilding2>",
        '  <?pi x><Config activeConfigSet="1"><ConfigSet id="1" title="Hidden">'
        '<Input name="enemyPhysicalDamage" number="1"/></ConfigSet></Config>?>\n',
    )
    hyphen_attack = _inject_before_closing_tag(
        BELOW_FLOOR_FIXTURE_XML,
        "</PathOfBuilding2>",
        '  <Config-x activeConfigSet="1"><ConfigSet id="1" title="Hidden">'
        '<Input name="enemyPhysicalDamage" number="1"/></ConfigSet></Config-x>\n',
    )

    for attack_xml, expected_lua_substr in (
        (sibling_attack, "mixed <ConfigSet>"),
        (pi_attack, "duplicate <Config>"),
        (hyphen_attack, "duplicate <Config>"),
    ):
        with pytest.raises(ValueError):
            assert_pob_ehp(attack_xml)

        with tempfile.TemporaryDirectory(prefix="pob-lua-defense-", dir=str(isolated_scratch_dir)) as run_dir_str:
            run_dir = Path(run_dir_str)
            xml_path = run_dir / "attack.xml"
            spec_path = run_dir / "plan.json"
            runner_path = run_dir / "runner.lua"
            out_path = run_dir / "result.json"
            xml_path.write_text(attack_xml, encoding="utf-8")
            spec_path.write_text(json.dumps(plan_payload), encoding="utf-8")
            runner_path.write_text(pob_ehp._LUA_RUNNER, encoding="utf-8")

            proc = subprocess.run(
                [str(luajit_path), str(runner_path), str(xml_path), str(spec_path), str(out_path)],
                cwd=str(pob_src),
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            assert proc.returncode == 2, f"Expected Lua validation exit 2, got rc={proc.returncode}"
            res = json.loads(out_path.read_text(encoding="utf-8"))
            assert res["ok"] is False and res["kind"] == "validation"
            assert expected_lua_substr in res["error"], f"Unexpected Lua error: {res['error']}"

    assert list(isolated_scratch_dir.iterdir()) == []


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{ENV_POB2_SRC} not set (offline CI)")
def test_live_pob2_honors_non_default_main_socket_group_and_rejects_forged_quest(
    isolated_scratch_dir: Path,
) -> None:
    baseline = assert_pob_ehp(PASSING_FIXTURE_XML)

    shifted_xml = _make_10stage_fixture(main_socket_group=2)
    shifted_ehp = assert_pob_ehp(shifted_xml)
    assert shifted_ehp == pytest.approx(baseline, rel=0.0, abs=1e-9)

    def _forge_quest_mod(root: ET.Element) -> None:
        for inp in root.findall("./Config/ConfigSet/Input"):
            if inp.attrib.get("name") == "questAct 4Eye of HinekoraTribal Medicine":
                inp.set("string", "+50000 to maximum Life")

    with pytest.raises(ValueError, match="disallowed quest reward value"):
        measure_pob_ehp(_mutate_xml(PASSING_FIXTURE_XML, _forge_quest_mod))

    assert list(isolated_scratch_dir.iterdir()) == []


# ===========================================================================
# 5. Persistent LuaJIT worker daemon tests
# ===========================================================================


def _make_fake_pob_env(scratch: Path, script_body: str) -> tuple[Path, Path]:
    fake_src = scratch / "fake-pob2" / "src"
    fake_src.mkdir(parents=True, exist_ok=True)
    (fake_src / "HeadlessWrapper.lua").write_text("", encoding="utf-8")
    (fake_src / "Launch.lua").write_text("", encoding="utf-8")
    fake_luajit = scratch / "fake_luajit.py"
    fake_luajit.write_text("#!/usr/bin/env python3\n" + script_body, encoding="utf-8")
    fake_luajit.chmod(0o755)
    return fake_src, fake_luajit


def _fake_stage_payload(ehp: float = 21000.0) -> dict[str, object]:
    return {
        "totalEHPExact": repr(ehp),
        "level": 95,
        "mainSocketGroup": 1,
        "weaponSet": 1,
        "useSecondWeaponSet": False,
        "populatedSlots": {},
        "str": 100,
        "dex": 100,
        "int": 100,
        "reqStr": 50,
        "reqDex": 50,
        "reqInt": 50,
        "fireRes": 75,
        "coldRes": 75,
        "lightRes": 75,
        "chaosRes": 75,
        "spirit": 100,
        "spiritReserved": 0,
        "life": 3000,
        "es": 4000,
    }


def _cleanup_fake_daemon(fake_src: Path, fake_luajit: Path) -> None:
    key = (str(fake_src.resolve()), str(fake_luajit.resolve()))
    with pob_ehp._DAEMONS_LOCK:
        daemon = pob_ehp._POB_DAEMONS.pop(key, None)
    if daemon is not None:
        pob_ehp._close_daemon(daemon, graceful=True)


def test_daemon_reuses_process_filters_stray_stdout_and_honors_disable_env(
    monkeypatch: pytest.MonkeyPatch, isolated_scratch_dir: Path
) -> None:
    pid_log = isolated_scratch_dir / "pids.log"
    stage_json = json.dumps(_fake_stage_payload(21234.5))
    body = f"""
import json, os, sys
stage = json.loads({stage_json!r})
script = sys.argv[1]
if script.endswith("daemon_runner.lua"):
    with open({str(pid_log)!r}, "a") as f:
        f.write(f"daemon:{{os.getpid()}}\\n")
    sys.stdout.write("stray boot line\\n")
    sys.stdout.write("partial-no-newline")
    sys.stdout.write("\\n__SEBBUILD_DAEMON_READY__\\n")
    sys.stdout.flush()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        if req.get("op") == "quit":
            sys.stdout.write("\\n__SEBBUILD_RESP__ " + json.dumps({{"ok": True}}) + "\\n")
            sys.stdout.flush()
            break
        results = []
        for item in req["items"]:
            plan = json.loads(open(item["specPath"]).read())
            stages = {{st["tier"]: dict(stage, level=st["level"]) for st in plan["stages"]}}
            results.append({{"ok": True, "stages": stages}})
        open(req["outPath"], "w").write(json.dumps({{"ok": True, "results": results}}))
        sys.stdout.write("stray req noise\\n")
        sys.stdout.write("no-nl-noise")
        sys.stdout.write("\\n__SEBBUILD_RESP__ " + json.dumps({{"ok": True}}) + "\\n")
        sys.stdout.flush()
else:
    with open({str(pid_log)!r}, "a") as f:
        f.write(f"oneshot:{{os.getpid()}}\\n")
    manifest = json.loads(open(sys.argv[2]).read())
    results = []
    for item in manifest:
        plan = json.loads(open(item["specPath"]).read())
        stages = {{st["tier"]: dict(stage, level=st["level"]) for st in plan["stages"]}}
        results.append({{"ok": True, "stages": stages}})
    open(sys.argv[3], "w").write(json.dumps({{"ok": True, "results": results}}))
"""
    fake_src, fake_luajit = _make_fake_pob_env(isolated_scratch_dir, body)
    monkeypatch.setenv(ENV_POB2_SRC, str(fake_src))
    monkeypatch.setenv(ENV_LUAJIT, str(fake_luajit))
    monkeypatch.delenv(pob_ehp.ENV_DISABLE_DAEMON, raising=False)
    try:
        r1 = pob_ehp.measure_pob_ehp_batch([(PASSING_FIXTURE_XML, None, False)])
        r2 = pob_ehp.measure_pob_ehp_batch([(PASSING_FIXTURE_XML, None, False)])
        r3 = pob_ehp.measure_pob_ehp_detailed(PASSING_FIXTURE_XML)
        assert r1[0]["late"]["total_ehp"] == pytest.approx(21234.5)
        assert r2[0] == r1[0]
        assert r3 == r1[0]

        monkeypatch.setenv(pob_ehp.ENV_DISABLE_DAEMON, "1")
        r4 = pob_ehp.measure_pob_ehp_batch([(PASSING_FIXTURE_XML, None, False)])
        assert r4[0] == r1[0]

        lines = pid_log.read_text(encoding="utf-8").strip().splitlines()
        assert len([ln for ln in lines if ln.startswith("daemon:")]) == 1
        assert len([ln for ln in lines if ln.startswith("oneshot:")]) == 1
        assert not list(isolated_scratch_dir.glob("pob-ehp-*"))
    finally:
        _cleanup_fake_daemon(fake_src, fake_luajit)


def test_daemon_timeout_kills_and_discards_daemon(monkeypatch: pytest.MonkeyPatch, isolated_scratch_dir: Path) -> None:
    isolated_scratch_dir.mkdir(parents=True, exist_ok=True)
    mode_file = isolated_scratch_dir / "mode.txt"
    mode_file.write_text("hang", encoding="utf-8")
    stage_json = json.dumps(_fake_stage_payload(18000.0))
    body = f"""
import json, sys, time
stage = json.loads({stage_json!r})
sys.stdout.write("\\n__SEBBUILD_DAEMON_READY__\\n")
sys.stdout.flush()
for line in sys.stdin:
    req = json.loads(line)
    if req.get("op") == "quit":
        sys.stdout.write("\\n__SEBBUILD_RESP__ " + json.dumps({{"ok": True}}) + "\\n")
        sys.stdout.flush()
        break
    if open({str(mode_file)!r}).read().strip() == "hang":
        time.sleep(30)
    results = []
    for item in req["items"]:
        plan = json.loads(open(item["specPath"]).read())
        stages = {{st["tier"]: dict(stage, level=st["level"]) for st in plan["stages"]}}
        results.append({{"ok": True, "stages": stages}})
    open(req["outPath"], "w").write(json.dumps({{"ok": True, "results": results}}))
    sys.stdout.write("\\n__SEBBUILD_RESP__ " + json.dumps({{"ok": True}}) + "\\n")
    sys.stdout.flush()
"""
    fake_src, fake_luajit = _make_fake_pob_env(isolated_scratch_dir, body)
    key = (str(fake_src.resolve()), str(fake_luajit.resolve()))
    monkeypatch.setenv(ENV_POB2_SRC, str(fake_src))
    monkeypatch.setenv(ENV_LUAJIT, str(fake_luajit))
    monkeypatch.setattr(pob_ehp, "_SUBPROCESS_TIMEOUT_SECONDS", 0.3)
    try:
        with pytest.raises(Pob2DependencyError, match="timed out after"):
            pob_ehp.measure_pob_ehp_detailed(PASSING_FIXTURE_XML)
        assert key not in pob_ehp._POB_DAEMONS

        monkeypatch.setattr(pob_ehp, "_SUBPROCESS_TIMEOUT_SECONDS", 5.0)
        mode_file.write_text("ok", encoding="utf-8")
        res = pob_ehp.measure_pob_ehp_detailed(PASSING_FIXTURE_XML)
        assert res["late"]["total_ehp"] == pytest.approx(18000.0)
    finally:
        _cleanup_fake_daemon(fake_src, fake_luajit)


def test_daemon_crash_mid_request_retries_once_and_reports_stderr_tail(
    monkeypatch: pytest.MonkeyPatch, isolated_scratch_dir: Path
) -> None:
    isolated_scratch_dir.mkdir(parents=True, exist_ok=True)
    count_file = isolated_scratch_dir / "count.txt"
    count_file.write_text("0", encoding="utf-8")
    stage_json = json.dumps(_fake_stage_payload(19500.0))
    body = f"""
import json, os, sys
stage = json.loads({stage_json!r})
sys.stdout.write("\\n__SEBBUILD_DAEMON_READY__\\n")
sys.stdout.flush()
for line in sys.stdin:
    req = json.loads(line)
    if req.get("op") == "quit":
        sys.stdout.write("\\n__SEBBUILD_RESP__ " + json.dumps({{"ok": True}}) + "\\n")
        sys.stdout.flush()
        break
    n = int(open({str(count_file)!r}).read().strip()) + 1
    open({str(count_file)!r}, "w").write(str(n))
    if n == 1:
        sys.stderr.write("transient-boom-marker\\n")
        sys.stderr.flush()
        os._exit(42)
    if n >= 3:
        sys.stderr.write("permanent-fatal-marker\\n")
        sys.stderr.flush()
        os._exit(99)
    results = []
    for item in req["items"]:
        plan = json.loads(open(item["specPath"]).read())
        stages = {{st["tier"]: dict(stage, level=st["level"]) for st in plan["stages"]}}
        results.append({{"ok": True, "stages": stages}})
    open(req["outPath"], "w").write(json.dumps({{"ok": True, "results": results}}))
    sys.stdout.write("\\n__SEBBUILD_RESP__ " + json.dumps({{"ok": True}}) + "\\n")
    sys.stdout.flush()
"""
    fake_src, fake_luajit = _make_fake_pob_env(isolated_scratch_dir, body)
    monkeypatch.setenv(ENV_POB2_SRC, str(fake_src))
    monkeypatch.setenv(ENV_LUAJIT, str(fake_luajit))
    try:
        # Attempt 1 crashes, retry succeeds cleanly.
        res = pob_ehp.measure_pob_ehp_batch([(PASSING_FIXTURE_XML, None, False)])
        assert res[0]["late"]["total_ehp"] == pytest.approx(19500.0)
        assert count_file.read_text(encoding="utf-8").strip() == "2"

        # Both attempt 1 and retry crash -> Pob2DependencyError includes stderr tail.
        with pytest.raises(Pob2DependencyError, match="permanent-fatal-marker"):
            pob_ehp.measure_pob_ehp_batch([(PASSING_FIXTURE_XML, None, False)])
    finally:
        _cleanup_fake_daemon(fake_src, fake_luajit)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="os.fork unavailable")
def test_daemon_fork_drops_inherited_handle_without_killing_parent(
    monkeypatch: pytest.MonkeyPatch, isolated_scratch_dir: Path
) -> None:
    stage_json = json.dumps(_fake_stage_payload(22000.0))
    body = f"""
import json, os, sys
stage = json.loads({stage_json!r})
sys.stdout.write("\\n__SEBBUILD_DAEMON_READY__\\n")
sys.stdout.flush()
for line in sys.stdin:
    req = json.loads(line)
    if req.get("op") == "quit":
        sys.stdout.write("\\n__SEBBUILD_RESP__ " + json.dumps({{"ok": True}}) + "\\n")
        sys.stdout.flush()
        break
    results = []
    for item in req["items"]:
        plan = json.loads(open(item["specPath"]).read())
        stages = {{st["tier"]: dict(stage, level=st["level"], str=os.getpid()) for st in plan["stages"]}}
        results.append({{"ok": True, "stages": stages}})
    open(req["outPath"], "w").write(json.dumps({{"ok": True, "results": results}}))
    sys.stdout.write("\\n__SEBBUILD_RESP__ " + json.dumps({{"ok": True}}) + "\\n")
    sys.stdout.flush()
"""
    fake_src, fake_luajit = _make_fake_pob_env(isolated_scratch_dir, body)
    key = (str(fake_src.resolve()), str(fake_luajit.resolve()))
    monkeypatch.setenv(ENV_POB2_SRC, str(fake_src))
    monkeypatch.setenv(ENV_LUAJIT, str(fake_luajit))
    try:
        parent_res_1 = pob_ehp.measure_pob_ehp_detailed(PASSING_FIXTURE_XML)
        parent_daemon_pid = int(parent_res_1["late"]["str"])

        read_fd, write_fd = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(read_fd)
            try:
                assert key not in pob_ehp._POB_DAEMONS
                child_res = pob_ehp.measure_pob_ehp_detailed(PASSING_FIXTURE_XML)
                child_daemon_pid = int(child_res["late"]["str"])
                os.write(write_fd, f"{child_daemon_pid}".encode("ascii"))
                _cleanup_fake_daemon(fake_src, fake_luajit)
                os.close(write_fd)
                os._exit(0)
            except BaseException:  # noqa: BLE001
                os.close(write_fd)
                os._exit(1)
        os.close(write_fd)
        child_payload = os.read(read_fd, 64).decode("ascii")
        os.close(read_fd)
        _, status = os.waitpid(pid, 0)
        assert os.waitstatus_to_exitcode(status) == 0
        assert int(child_payload) != parent_daemon_pid

        # Parent's daemon must still be alive and handle the next request on the exact same PID.
        parent_res_2 = pob_ehp.measure_pob_ehp_detailed(PASSING_FIXTURE_XML)
        assert int(parent_res_2["late"]["str"]) == parent_daemon_pid
    finally:
        _cleanup_fake_daemon(fake_src, fake_luajit)


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{ENV_POB2_SRC} not set (offline CI)")
def test_live_pob2_daemon_matches_oneshot_exact(monkeypatch: pytest.MonkeyPatch, isolated_scratch_dir: Path) -> None:
    items = [(PASSING_FIXTURE_XML, None, False), (BELOW_FLOOR_FIXTURE_XML, None, False)]

    monkeypatch.setenv(pob_ehp.ENV_DISABLE_DAEMON, "1")
    oneshot_batch = pob_ehp.measure_pob_ehp_batch(items)
    oneshot_single = pob_ehp.measure_pob_ehp_detailed(PASSING_FIXTURE_XML)

    monkeypatch.delenv(pob_ehp.ENV_DISABLE_DAEMON, raising=False)
    daemon_batch = pob_ehp.measure_pob_ehp_batch(items)
    daemon_single = pob_ehp.measure_pob_ehp_detailed(PASSING_FIXTURE_XML)

    assert daemon_batch == oneshot_batch
    assert daemon_single == oneshot_single
    assert list(isolated_scratch_dir.iterdir()) == []
