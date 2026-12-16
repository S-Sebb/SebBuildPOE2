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

from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import pob_ehp
from sebbuild_poe2.core.pob_ehp import (
    CHASE_EHP_FLOOR,
    ENV_LUAJIT,
    ENV_POB2_SRC,
    ENV_SCRATCH_DIR,
    LATE_EHP_FLOOR,
    Pob2DependencyError,
    assert_pob_ehp,
    measure_pob_ehp,
    meets_ehp_floor,
)

_HAS_LIVE_POB2 = bool(os.environ.get(ENV_POB2_SRC, "").strip())

_STAGE_LEVELS: tuple[int, ...] = (16, 28, 44, 54, 60, 65, 75, 85, 95, 98)

_PASSING_LATE_BODY_MODS = """+2000 to maximum Life
+2500 to maximum Energy Shield
+135% to Fire Resistance
+135% to Cold Resistance
+135% to Lightning Resistance
+75% to Chaos Resistance"""

_PASSING_CHASE_BODY_MODS = """+2600 to maximum Life
+3500 to maximum Energy Shield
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


def _make_10stage_fixture(
    *,
    late_body_mods: str = _PASSING_LATE_BODY_MODS,
    chase_body_mods: str = _PASSING_CHASE_BODY_MODS,
    main_socket_group: int = 1,
    player_stat_ehp: str = "1",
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
        '  <Tree activeSpec="10">\n' + specs_xml + "\n  </Tree>\n"
        '  <Config activeConfigSet="1">\n'
        '    <ConfigSet id="1" title="Default">\n'
        '      <Input name="resistancePenalty" number="-60" />\n'
        '      <Input name="questAct 2Valley of the TitansMedallion" '
        'string="30% increased Charm Charges Gained&#10;&#09;+1 Charm Slot" />\n'
        '      <Input name="questAct 4Eye of HinekoraTribal Medicine" '
        'string="30% increased Global Armour, Evasion and Energy Shield" />\n'
        '      <Input name="questAct 4Halls Of The DeadNgamahu&apos;s Test" string="+5% to Fire Resistance" />\n'
        '      <Input name="questAct 4Halls Of The DeadTasalio&apos;s Test" string="+5% to Cold Resistance" />\n'
        '      <Input name="questAct 4Halls Of The DeadTawhoa&apos;s Test" string="+5% to Lightning Resistance" />\n'
        "    </ConfigSet>\n"
        "  </Config>\n"
        "</PathOfBuilding2>"
    )


PASSING_FIXTURE_XML = _make_10stage_fixture()
BELOW_FLOOR_FIXTURE_XML = _make_10stage_fixture(
    late_body_mods=_BELOW_FLOOR_LATE_BODY_MODS,
    chase_body_mods=_BELOW_FLOOR_CHASE_BODY_MODS,
)


def _mutate_xml(xml_text: str, fn) -> str:
    root = ET.fromstring(xml_text)
    fn(root)
    return ET.tostring(root, encoding="unicode")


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
        # early / mid: no new floor, any finite positive value passes
        ("early", 1.0, True),
        ("early", 5000.0, True),
        ("early", 11999.999, True),
        ("mid", 1.0, True),
        ("mid", 8500.5, True),
        ("mid", 14999.999, True),
        # late: unrounded >= 12000
        ("late", 11262.037648834868, False),
        ("late", 11999.5, False),
        ("late", 11999.999, False),
        ("late", 11999.999999, False),
        ("late", 12000.0, True),
        ("late", 12000, True),
        ("late", 12000.000001, True),
        ("late", 28529.856214037936, True),
        # chase: strictly > 15000, unrounded
        ("chase", 11996.954792778623, False),
        ("chase", 14999.999, False),
        ("chase", 14999.999999, False),
        ("chase", 15000.0, False),
        ("chase", 15000, False),
        ("chase", 15000.000001, True),
        ("chase", 15000.001, True),
        ("chase", 23164.601544367117, True),
        # case / whitespace normalization
        ("Early", 100.0, True),
        (" MID ", 100.0, True),
        ("Late", LATE_EHP_FLOOR, True),
        (" CHASE ", CHASE_EHP_FLOOR, False),
        (" CHASE ", math.nextafter(CHASE_EHP_FLOOR, math.inf), True),
        ("late", math.nextafter(LATE_EHP_FLOOR, 0.0), False),
    ],
)
def test_meets_ehp_floor_boundaries(tier: str, total_ehp: float, expected: bool) -> None:
    assert meets_ehp_floor(tier, total_ehp) is expected


@pytest.mark.parametrize("tier", ("early", "mid", "late", "chase"))
@pytest.mark.parametrize(
    "bad_value",
    [
        float("nan"),
        float("inf"),
        float("-inf"),
        0.0,
        -0.0,
        -1.0,
        -15000.0,
        True,
        False,
        None,
        "20000",
        object(),
    ],
)
def test_meets_ehp_floor_rejects_invalid_and_nonfinite(tier: str, bad_value: object) -> None:
    assert meets_ehp_floor(tier, bad_value) is False  # type: ignore[arg-type]


@pytest.mark.parametrize("unknown_tier", ("", "   ", "act1", "act6", "endgame", "late_endgame", "uber", None, 9))
def test_meets_ehp_floor_unknown_tier_raises(unknown_tier: object) -> None:
    with pytest.raises(ValueError, match="Unknown EHP tier"):
        meets_ehp_floor(unknown_tier, 20000.0)  # type: ignore[arg-type]
    # Unknown tier still raises even when total_ehp is nonfinite.
    with pytest.raises(ValueError, match="Unknown EHP tier"):
        meets_ehp_floor(unknown_tier, float("nan"))  # type: ignore[arg-type]


# ===========================================================================
# 2. Offline XML pre-validation, selection checks & anti-config-inflation
# ===========================================================================


def test_parse_validates_compact_10stage_fixtures_offline() -> None:
    for xml_text in (PASSING_FIXTURE_XML, BELOW_FLOOR_FIXTURE_XML):
        plan, normalized = pob_ehp._parse_and_validate_xml(xml_text)
        assert plan.expected_main_socket_group == 1
        assert [(st.tier, st.spec_index, st.item_set_id, st.skill_set_id, st.level) for st in plan.stages] == [
            ("late", 9, 9, 9, 95),
            ("chase", 10, 10, 10, 98),
        ]
        assert normalized == xml_text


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


def test_rejects_mixed_config_siblings_duplicate_sections_and_related_overrides() -> None:
    # R1 blocking regression: exact attack payload of sibling <Input> nodes after </ConfigSet>
    # (ConfigTab.lua:954 applies sibling inputs directly to set 1!).
    def _add_r1_sibling_payload(root: ET.Element) -> None:
        cfg = root.find("Config")
        assert cfg is not None
        for name, number in _R1_SIBLING_ATTACK_INPUTS:
            ET.SubElement(cfg, "Input", name=name, number=number)

    with pytest.raises(ValueError, match="Mixed <Config> form is forbidden"):
        measure_pob_ehp(_mutate_xml(BELOW_FLOOR_FIXTURE_XML, _add_r1_sibling_payload))

    # Sibling <Input> BEFORE <ConfigSet>
    def _prepend_sibling_input(root: ET.Element) -> None:
        cfg = root.find("Config")
        assert cfg is not None
        cfg.insert(0, ET.Element("Input", name="enemyPhysicalDamage", number="1"))

    with pytest.raises(ValueError, match="Mixed <Config> form is forbidden"):
        measure_pob_ehp(_mutate_xml(BELOW_FLOOR_FIXTURE_XML, _prepend_sibling_input))

    # Sibling <CustomModifierBlock> after </ConfigSet>
    def _add_sibling_custom_block(root: ET.Element) -> None:
        cfg = root.find("Config")
        assert cfg is not None
        blk = ET.SubElement(cfg, "CustomModifierBlock", enabled="true")
        blk.text = "+50000 to maximum Life"

    with pytest.raises(ValueError, match="Mixed <Config> form is forbidden"):
        measure_pob_ehp(_mutate_xml(BELOW_FLOOR_FIXTURE_XML, _add_sibling_custom_block))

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
    with pytest.raises(ValueError, match="Legacy top-level <Spec>"):
        measure_pob_ehp(legacy_spec)

    # Mixed <Items> (direct <Slot> alongside <ItemSet>) and mixed <Skills> (direct <Skill> alongside <SkillSet>)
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

    # <Party> with non-empty <ImportedBuffs>
    def _add_party_aura(root: ET.Element) -> None:
        party = ET.SubElement(root, "Party")
        buff = ET.SubElement(party, "ImportedBuffs", name="Aura")
        buff.text = "Grace 20/0"

    with pytest.raises(ValueError, match="Party/<ImportedBuffs"):
        measure_pob_ehp(_mutate_xml(BELOW_FLOOR_FIXTURE_XML, _add_party_aura))

    # <Calcs> legacy config smuggling (`ConfigTab:ImportCalcSettings`)
    def _add_legacy_calcs_override(root: ET.Element) -> None:
        calcs = ET.SubElement(root, "Calcs")
        ET.SubElement(calcs, "Input", name="effective_enemyIsBoss", string="None")

    with pytest.raises(ValueError, match="Calcs/<Input"):
        measure_pob_ehp(_mutate_xml(BELOW_FLOOR_FIXTURE_XML, _add_legacy_calcs_override))


def test_rejects_config_inflation_and_normalizes_placeholders() -> None:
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

    # Non-Pinnacle boss (including padded whitespace, matching ConfigTab.lua:919!)
    for bad_boss in ("None", "Boss", "Uber", " Pinnacle "):
        with pytest.raises(ValueError, match="enemyIsBoss"):
            measure_pob_ehp(_add_input("enemyIsBoss", string=bad_boss))

    # Case-insensitive exact "pinnacle" aligns with ConfigTab.lua:919
    for ok_boss in ("Pinnacle", "pinnacle", "PINNACLE"):
        plan, _ = pob_ehp._parse_and_validate_xml(_add_input("enemyIsBoss", string=ok_boss))
        assert plan.expected_main_socket_group == 1

    # Non-endgame resistancePenalty
    def _set_res_pen(root: ET.Element) -> None:
        for inp in root.findall("./Config/ConfigSet/Input"):
            if inp.attrib.get("name") == "resistancePenalty":
                inp.set("number", "0")

    with pytest.raises(ValueError, match="resistancePenalty"):
        measure_pob_ehp(_mutate_xml(PASSING_FIXTURE_XML, _set_res_pen))

    # Enemy stat override / custom mods / buff inflation as real <Input> remain strictly rejected
    with pytest.raises(ValueError, match="disallowed PoB2 config input"):
        measure_pob_ehp(_add_input("enemyLevel", number="1"))
    with pytest.raises(ValueError, match="disallowed PoB2 config input"):
        measure_pob_ehp(_add_input("enemyPhysicalDamage", number="1"))
    with pytest.raises(ValueError, match="disallowed PoB2 config input"):
        measure_pob_ehp(_add_input("customMods", string="+50000 to maximum Life"))
    with pytest.raises(ValueError, match="disallowed PoB2 config input"):
        measure_pob_ehp(_add_input("conditionFullLife", boolean="true"))

    # Enabled CustomModifierBlock inflation
    def _add_custom_block(root: ET.Element) -> None:
        cfg_set = root.find("./Config/ConfigSet")
        assert cfg_set is not None
        blk = ET.SubElement(cfg_set, "CustomModifierBlock", title="Cheat", enabled="true")
        blk.text = "+50000 to maximum Life"

    with pytest.raises(ValueError, match="CustomModifierBlock"):
        measure_pob_ehp(_mutate_xml(PASSING_FIXTURE_XML, _add_custom_block))

    # <Placeholder> nodes (from PoB2 SaveDB or forged) are stripped during XML normalization
    # so PoB2 always recalculates fresh defaults rather than honoring stale/forged placeholders.
    def _add_placeholders(root: ET.Element) -> None:
        cfg_set = root.find("./Config/ConfigSet")
        assert cfg_set is not None
        ET.SubElement(cfg_set, "Placeholder", name="enemyPhysicalDamage", number="1")
        ET.SubElement(cfg_set, "Placeholder", name="enemyIsBoss", string="None")

    with_placeholders = _mutate_xml(PASSING_FIXTURE_XML, _add_placeholders)
    _, normalized_xml = pob_ehp._parse_and_validate_xml(with_placeholders)
    norm_root = ET.fromstring(normalized_xml)
    assert norm_root.findall(".//Placeholder") == []
    # Real <Input> nodes remain preserved after stripping <Placeholder>.
    assert any(el.attrib.get("name") == "resistancePenalty" for el in norm_root.findall("./Config/ConfigSet/Input"))


# ===========================================================================
# 3. Missing dependency, scratch setup & assert_pob_ehp offline tests
# ===========================================================================


def test_missing_pob2_deps_fail_clearly_without_playerstat_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    inflated_xml = _make_10stage_fixture(player_stat_ehp="999999")

    monkeypatch.delenv(ENV_POB2_SRC, raising=False)
    monkeypatch.delenv(ENV_LUAJIT, raising=False)
    with pytest.raises(Pob2DependencyError, match=ENV_POB2_SRC):
        measure_pob_ehp(inflated_xml)

    # Invalid SEBBUILD_POB2_SRC directory (missing HeadlessWrapper.lua)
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

    # Reject /tmp as scratch dir with setup error (Pob2DependencyError / RuntimeError, not ValueError)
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
    # Exact boundary pass: late == 12000.0, chase strictly > 15000.0
    monkeypatch.setattr(pob_ehp, "measure_pob_ehp", lambda _xml: {"late": 12000.0, "chase": 15000.0001})
    assert assert_pob_ehp("<unused/>") == {"late": 12000.0, "chase": 15000.0001}

    # Unrounded late failure (rounds to 12000 but is < 12000)
    monkeypatch.setattr(pob_ehp, "measure_pob_ehp", lambda _xml: {"late": 11999.9999, "chase": 20000.0})
    with pytest.raises(ValueError, match="late"):
        assert_pob_ehp("<unused/>")

    # Exact chase == 15000.0 must FAIL (strictly > 15000)
    monkeypatch.setattr(pob_ehp, "measure_pob_ehp", lambda _xml: {"late": 20000.0, "chase": 15000.0})
    with pytest.raises(ValueError, match="chase"):
        assert_pob_ehp("<unused/>")

    # Below-floor values fail both floors
    monkeypatch.setattr(pob_ehp, "measure_pob_ehp", lambda _xml: {"late": 11262.038, "chase": 11996.955})
    with pytest.raises(ValueError, match="late.*chase"):
        assert_pob_ehp("<unused/>")

    # Nonfinite values fail
    monkeypatch.setattr(pob_ehp, "measure_pob_ehp", lambda _xml: {"late": float("inf"), "chase": float("nan")})
    with pytest.raises(ValueError, match="late.*chase"):
        assert_pob_ehp("<unused/>")


# ===========================================================================
# 4. Live PoB2 v0.26.0 integration tests (skipped in offline CI without PoB2)
# ===========================================================================


def _run_pob2_savedb_roundtrip(xml_text: str, scratch_root: Path) -> str:
    """Load `xml_text` into real PoB2 v0.26.0 and export via `build:SaveDB()`."""
    pob_src, luajit_path = pob_ehp._resolve_pob2_runtime()
    env = pob_ehp._build_lua_env(pob_src)
    scratch_root.mkdir(parents=True, exist_ok=True)
    lua_script = r"""
local inPath, outPath = arg[1], arg[2]
local f = assert(io.open(inPath, "rb"))
local xmlText = f:read("*a")
f:close()
dofile("HeadlessWrapper.lua")
loadBuildFromXML(xmlText, "SaveDBRoundTrip")
local saved = assert(build:SaveDB("roundtrip.xml"))
local out = assert(io.open(outPath, "wb"))
out:write(saved)
out:close()
"""
    with tempfile.TemporaryDirectory(prefix="pob-savedb-", dir=str(scratch_root)) as run_dir_str:
        run_dir = Path(run_dir_str)
        in_xml = run_dir / "in.xml"
        out_xml = run_dir / "out.xml"
        script = run_dir / "savedb.lua"
        in_xml.write_text(xml_text, encoding="utf-8")
        script.write_text(lua_script, encoding="utf-8")
        proc = subprocess.run(
            [str(luajit_path), str(script), str(in_xml), str(out_xml)],
            cwd=str(pob_src),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert proc.returncode == 0, f"SaveDB failed: {proc.stderr}\n{proc.stdout}"
        return out_xml.read_text(encoding="utf-8")


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{ENV_POB2_SRC} not set (offline CI)")
def test_live_pob2_passing_and_below_floor_fixtures_and_playerstat_ignored(isolated_scratch_dir: Path) -> None:
    ehp_pass = assert_pob_ehp(PASSING_FIXTURE_XML)
    assert meets_ehp_floor("late", ehp_pass["late"])
    assert meets_ehp_floor("chase", ehp_pass["chase"])
    assert ehp_pass["late"] >= LATE_EHP_FLOOR
    assert ehp_pass["chase"] > CHASE_EHP_FLOOR

    # Inflated PlayerStat TotalEHP must have zero effect (no PlayerStat proxy).
    ehp_pass_high_ps = measure_pob_ehp(_make_10stage_fixture(player_stat_ehp="999999"))
    assert ehp_pass_high_ps == pytest.approx(ehp_pass, rel=0.0, abs=1e-9)

    # Below-floor fixture fails both floors cleanly, even if PlayerStat claims 999999.
    below_high_ps = _make_10stage_fixture(
        late_body_mods=_BELOW_FLOOR_LATE_BODY_MODS,
        chase_body_mods=_BELOW_FLOOR_CHASE_BODY_MODS,
        player_stat_ehp="999999",
    )
    ehp_below = measure_pob_ehp(below_high_ps)
    assert not meets_ehp_floor("late", ehp_below["late"])
    assert not meets_ehp_floor("chase", ehp_below["chase"])
    with pytest.raises(ValueError, match="late.*chase"):
        assert_pob_ehp(below_high_ps)

    assert list(isolated_scratch_dir.iterdir()) == []


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{ENV_POB2_SRC} not set (offline CI)")
def test_live_pob2_savedb_roundtrip_and_forged_placeholder_immunity(isolated_scratch_dir: Path) -> None:
    baseline = assert_pob_ehp(PASSING_FIXTURE_XML)
    saved_xml = _run_pob2_savedb_roundtrip(PASSING_FIXTURE_XML, isolated_scratch_dir)

    # Confirm real PoB2 SaveDB emitted Placeholder nodes.
    saved_root = ET.fromstring(saved_xml)
    assert len(saved_root.findall("./Config/ConfigSet/Placeholder")) > 0

    # Round-tripped SaveDB XML passes with identical TotalEHP.
    roundtrip = assert_pob_ehp(saved_xml)
    assert roundtrip == pytest.approx(baseline, rel=0.0, abs=1e-9)

    # Forging Placeholder values in SaveDB XML (including string Placeholder -> ConfigTab.lua:941)
    # must NOT inflate actual PoB2 measurements because placeholders are normalized out before PoB2 runs.
    def _forge_placeholders(root: ET.Element) -> None:
        cfg_set = root.find("./Config/ConfigSet")
        assert cfg_set is not None
        for ph in cfg_set.findall("Placeholder"):
            if ph.attrib.get("name") in {n for n, _ in _R1_SIBLING_ATTACK_INPUTS}:
                ph.set("number", "0" if ph.attrib["name"] == "enemyCritChance" else "1")
        ET.SubElement(cfg_set, "Placeholder", name="enemyIsBoss", string="None")

    forged_saved = _mutate_xml(saved_xml, _forge_placeholders)
    after_forged = assert_pob_ehp(forged_saved)
    assert after_forged == pytest.approx(baseline, rel=0.0, abs=1e-9)

    assert list(isolated_scratch_dir.iterdir()) == []


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{ENV_POB2_SRC} not set (offline CI)")
def test_live_pob2_lua_defense_in_depth_rejects_r1_sibling_payload(isolated_scratch_dir: Path) -> None:
    """Verify Lua's own baselineConfigInputs check rejects the exact R1 sibling-Input attack even if XML check were skipped."""
    pob_src, luajit_path = pob_ehp._resolve_pob2_runtime()
    env = pob_ehp._build_lua_env(pob_src)
    isolated_scratch_dir.mkdir(parents=True, exist_ok=True)

    plan, _ = pob_ehp._parse_and_validate_xml(BELOW_FLOOR_FIXTURE_XML)

    def _inject_r1_sibling_attack(root: ET.Element) -> None:
        cfg = root.find("Config")
        assert cfg is not None
        for name, number in _R1_SIBLING_ATTACK_INPUTS:
            ET.SubElement(cfg, "Input", name=name, number=number)

    attack_xml = _mutate_xml(BELOW_FLOOR_FIXTURE_XML, _inject_r1_sibling_attack)

    # 1. Public API rejects at XML validation layer.
    with pytest.raises(ValueError, match="Mixed <Config> form is forbidden"):
        assert_pob_ehp(attack_xml)

    # 2. Directly invoking the Lua runner with the same attack XML is ALSO rejected by Lua's config baseline check.
    plan_payload = {
        "expectedMainSocketGroup": plan.expected_main_socket_group,
        "questInputs": list(plan.quest_inputs),
        "stages": [
            {
                "tier": st.tier,
                "specIndex": st.spec_index,
                "itemSetId": st.item_set_id,
                "skillSetId": st.skill_set_id,
                "configSetId": st.config_set_id,
                "level": st.level,
            }
            for st in plan.stages
        ],
    }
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
        assert proc.returncode == 2
        res = json.loads(out_path.read_text(encoding="utf-8"))
        assert res["ok"] is False and res["kind"] == "validation"
        assert "non-default PoB2 config input" in res["error"]

    assert list(isolated_scratch_dir.iterdir()) == []


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{ENV_POB2_SRC} not set (offline CI)")
def test_live_pob2_honors_non_default_main_socket_group_and_rejects_forged_quest(
    isolated_scratch_dir: Path,
) -> None:
    baseline = assert_pob_ehp(PASSING_FIXTURE_XML)

    # Non-1 mainSocketGroup="2" with disabled group 1 must honor group 2 and match baseline.
    shifted_xml = _make_10stage_fixture(main_socket_group=2)
    shifted_ehp = assert_pob_ehp(shifted_xml)
    assert shifted_ehp == pytest.approx(baseline, rel=0.0, abs=1e-9)

    # Forged quest reward string trying to inject +50000 maximum Life must be rejected by Lua.
    def _forge_quest_mod(root: ET.Element) -> None:
        for inp in root.findall("./Config/ConfigSet/Input"):
            if inp.attrib.get("name") == "questAct 4Eye of HinekoraTribal Medicine":
                inp.set("string", "+50000 to maximum Life")

    with pytest.raises(ValueError, match="disallowed quest reward value"):
        measure_pob_ehp(_mutate_xml(PASSING_FIXTURE_XML, _forge_quest_mod))

    # Isolated temp subdirectories must be cleaned up after both passing and failing runs.
    assert list(isolated_scratch_dir.iterdir()) == []
