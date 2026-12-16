"""Focused tests for shared PoB2 TotalEHP floor validation (`sebbuild_poe2.core.pob_ehp`)."""

from __future__ import annotations

import math
import os
import shutil
import xml.etree.ElementTree as ET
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

INVOKER_XML_PATH = P.INVOKER_POB_DIR / "invoker.xml"
MAA_XML_PATH = P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml"

_HAS_LIVE_POB2 = bool(os.environ.get(ENV_POB2_SRC, "").strip())


def _load_invoker_xml() -> str:
    return INVOKER_XML_PATH.read_text(encoding="utf-8")


def _load_maa_xml() -> str:
    return MAA_XML_PATH.read_text(encoding="utf-8")


def _mutate_xml(xml_text: str, fn) -> str:
    root = ET.fromstring(xml_text)
    fn(root)
    return ET.tostring(root, encoding="unicode")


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


def test_parse_validates_both_shipped_xmls_offline() -> None:
    inv_plan = pob_ehp._parse_and_validate_xml(_load_invoker_xml())
    assert inv_plan.expected_main_socket_group == 1
    assert [(st.tier, st.spec_index, st.item_set_id, st.skill_set_id, st.level) for st in inv_plan.stages] == [
        ("late", 9, 9, 9, 95),
        ("chase", 10, 10, 10, 98),
    ]

    maa_plan = pob_ehp._parse_and_validate_xml(_load_maa_xml())
    assert maa_plan.expected_main_socket_group == 1
    assert [(st.tier, st.spec_index, st.item_set_id, st.skill_set_id, st.level) for st in maa_plan.stages] == [
        ("late", 9, 9, 9, 95),
        ("chase", 10, 10, 10, 98),
    ]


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
    base = _load_invoker_xml()

    # Fewer than 10 specs
    fewer_specs = _mutate_xml(base, lambda r: r.find("Tree").remove(r.findall("./Tree/Spec")[0]))
    with pytest.raises(ValueError, match="Expected 10 <Spec>"):
        measure_pob_ehp(fewer_specs)

    # Mismatched active stage across Tree/Items/Skills
    mismatched_active = _mutate_xml(base, lambda r: r.find("Items").set("activeItemSet", "9"))
    with pytest.raises(ValueError, match="Mismatched active stage"):
        measure_pob_ehp(mismatched_active)

    # Out-of-range activeSpec
    bad_active_spec = _mutate_xml(base, lambda r: r.find("Tree").set("activeSpec", "11"))
    with pytest.raises(ValueError, match="activeSpec"):
        measure_pob_ehp(bad_active_spec)

    # Build/@level disagrees with active stage title Lv98
    wrong_build_lv = _mutate_xml(base, lambda r: r.find("Build").set("level", "95"))
    with pytest.raises(ValueError, match="disagrees with Build/@level"):
        measure_pob_ehp(wrong_build_lv)

    # Stage 9 Spec title disagrees with ItemSet 9 title (swapped sets)
    swapped_title = _mutate_xml(base, lambda r: r.findall("./Items/ItemSet")[8].set("title", "Wrong Stage (Lv95)"))
    with pytest.raises(ValueError, match="title mismatch"):
        measure_pob_ehp(swapped_title)

    # Stage 9 title missing explicit Lv<N>
    def _strip_lv9(root: ET.Element) -> None:
        for xp in ("./Tree/Spec", "./Items/ItemSet", "./Skills/SkillSet"):
            root.findall(xp)[8].set("title", "Invoker Dagger Late Endgame")

    with pytest.raises(ValueError, match="missing explicit stage level"):
        measure_pob_ehp(_mutate_xml(base, _strip_lv9))

    # Out-of-range mainSocketGroup
    bad_group = _mutate_xml(base, lambda r: r.find("Build").set("mainSocketGroup", "99"))
    with pytest.raises(ValueError, match="mainSocketGroup=99"):
        measure_pob_ehp(bad_group)

    # Disabled exported mainSocketGroup on stage 9
    def _disable_stage9_main(root: ET.Element) -> None:
        root.findall("./Skills/SkillSet")[8].findall("Skill")[0].set("enabled", "false")

    with pytest.raises(ValueError, match="mainSocketGroup=1 is disabled"):
        measure_pob_ehp(_mutate_xml(base, _disable_stage9_main))


def test_rejects_config_inflation_and_non_default_ehp_settings() -> None:
    base = _load_invoker_xml()

    def _add_input(name: str, **attrs: str) -> str:
        def _mut(root: ET.Element) -> None:
            cfg_set = root.find("./Config/ConfigSet")
            assert cfg_set is not None
            ET.SubElement(cfg_set, "Input", name=name, **attrs)

        return _mutate_xml(base, _mut)

    # Non-Average luck
    with pytest.raises(ValueError, match="EHPUnluckyWorstOf"):
        measure_pob_ehp(_add_input("EHPUnluckyWorstOf", number="2"))
    with pytest.raises(ValueError, match="EHPUnluckyWorstOf"):
        measure_pob_ehp(_add_input("EHPUnluckyWorstOf", number="0.5"))

    # Non-Pinnacle boss
    with pytest.raises(ValueError, match="enemyIsBoss"):
        measure_pob_ehp(_add_input("enemyIsBoss", string="None"))
    with pytest.raises(ValueError, match="enemyIsBoss"):
        measure_pob_ehp(_add_input("enemyIsBoss", string="Boss"))

    # Non-endgame resistancePenalty
    def _set_res_pen(root: ET.Element) -> None:
        for inp in root.findall("./Config/ConfigSet/Input"):
            if inp.attrib.get("name") == "resistancePenalty":
                inp.set("number", "0")

    with pytest.raises(ValueError, match="resistancePenalty"):
        measure_pob_ehp(_mutate_xml(base, _set_res_pen))

    # Enemy stat override / custom mods / buff inflation
    with pytest.raises(ValueError, match="disallowed PoB2 config input"):
        measure_pob_ehp(_add_input("enemyLevel", number="1"))
    with pytest.raises(ValueError, match="disallowed PoB2 config input"):
        measure_pob_ehp(_add_input("enemyPhysicalDamage", number="1"))
    with pytest.raises(ValueError, match="disallowed PoB2 config input"):
        measure_pob_ehp(_add_input("customMods", string="+50000 to maximum Life"))
    with pytest.raises(ValueError, match="disallowed PoB2 config input"):
        measure_pob_ehp(_add_input("conditionFullLife", boolean="true"))

    # CustomModifierBlock inflation
    def _add_custom_block(root: ET.Element) -> None:
        cfg_set = root.find("./Config/ConfigSet")
        assert cfg_set is not None
        blk = ET.SubElement(cfg_set, "CustomModifierBlock", title="Cheat", enabled="true")
        blk.text = "+50000 to maximum Life"

    with pytest.raises(ValueError, match="CustomModifierBlock"):
        measure_pob_ehp(_mutate_xml(base, _add_custom_block))

    # Placeholder override inflation
    def _add_placeholder(root: ET.Element) -> None:
        cfg_set = root.find("./Config/ConfigSet")
        assert cfg_set is not None
        ET.SubElement(cfg_set, "Placeholder", name="enemyPhysicalDamage", number="1")

    with pytest.raises(ValueError, match="Placeholder"):
        measure_pob_ehp(_mutate_xml(base, _add_placeholder))

    # Explicit default Pinnacle + Average luck inputs are accepted by XML pre-check
    explicit_defaults = _add_input("enemyIsBoss", string="Pinnacle")
    explicit_defaults = _mutate_xml(
        explicit_defaults,
        lambda r: ET.SubElement(r.find("./Config/ConfigSet"), "Input", name="EHPUnluckyWorstOf", number="1"),
    )
    plan = pob_ehp._parse_and_validate_xml(explicit_defaults)
    assert plan.expected_main_socket_group == 1


# ===========================================================================
# 3. Missing dependency, scratch isolation & assert_pob_ehp offline tests
# ===========================================================================


def test_missing_pob2_deps_fail_clearly_without_playerstat_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    # Even if XML advertises inflated PlayerStat TotalEHP, measure_pob_ehp must never use it as proxy.
    def _inflate_playerstat(root: ET.Element) -> None:
        for ps in root.findall("./Build/PlayerStat"):
            if ps.attrib.get("stat") == "TotalEHP":
                ps.set("value", "999999")

    inflated_xml = _mutate_xml(_load_invoker_xml(), _inflate_playerstat)

    monkeypatch.delenv(ENV_POB2_SRC, raising=False)
    monkeypatch.delenv(ENV_LUAJIT, raising=False)
    with pytest.raises(Pob2DependencyError, match=ENV_POB2_SRC):
        measure_pob_ehp(inflated_xml)

    # Invalid SEBBUILD_POB2_SRC directory (missing HeadlessWrapper.lua)
    monkeypatch.setenv(ENV_POB2_SRC, str(P.REPO_ROOT))
    with pytest.raises(Pob2DependencyError, match="HeadlessWrapper.lua"):
        measure_pob_ehp(inflated_xml)


def test_missing_luajit_and_tmp_scratch_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_root = Path.home() / "scratch" / "SebBuildPOE2" / f"test-pob-ehp-unit-{os.getpid()}"
    fake_src = fake_root / "src"
    try:
        fake_src.mkdir(parents=True, exist_ok=True)
        (fake_src / "HeadlessWrapper.lua").write_text("", encoding="utf-8")
        (fake_src / "Launch.lua").write_text("", encoding="utf-8")

        monkeypatch.setenv(ENV_POB2_SRC, str(fake_src))
        monkeypatch.setenv(ENV_LUAJIT, str(fake_root / "missing-luajit"))
        with pytest.raises(Pob2DependencyError, match=ENV_LUAJIT):
            measure_pob_ehp(_load_invoker_xml())

        # Reject /tmp as scratch dir
        monkeypatch.setenv(ENV_SCRATCH_DIR, "/tmp/sebbuild-forbidden")
        with pytest.raises(ValueError, match="/tmp"):
            pob_ehp._resolve_scratch_root()
    finally:
        shutil.rmtree(fake_root, ignore_errors=True)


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

    # Old MAA values fail both floors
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


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{ENV_POB2_SRC} not set (offline CI)")
def test_live_pob2_invoker_passes_and_ignores_playerstat() -> None:
    inv_xml = _load_invoker_xml()
    ehp = assert_pob_ehp(inv_xml)
    assert ehp["late"] == pytest.approx(28529.856, abs=1e-3)
    assert ehp["chase"] == pytest.approx(23164.602, abs=1e-3)

    # Mutating PlayerStat TotalEHP to 1 must have zero effect (no PlayerStat proxy).
    def _corrupt_playerstat(root: ET.Element) -> None:
        for ps in root.findall("./Build/PlayerStat"):
            if ps.attrib.get("stat") == "TotalEHP":
                ps.set("value", "1")

    ehp_tampered = measure_pob_ehp(_mutate_xml(inv_xml, _corrupt_playerstat))
    assert ehp_tampered == pytest.approx(ehp, rel=0.0, abs=1e-9)


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{ENV_POB2_SRC} not set (offline CI)")
def test_live_pob2_old_maa_measures_and_fails_assert() -> None:
    maa_xml = _load_maa_xml()
    ehp = measure_pob_ehp(maa_xml)
    assert ehp["late"] == pytest.approx(11262.038, abs=1e-3)
    assert ehp["chase"] == pytest.approx(11996.955, abs=1e-3)
    assert not meets_ehp_floor("late", ehp["late"])
    assert not meets_ehp_floor("chase", ehp["chase"])

    with pytest.raises(ValueError, match="late.*chase"):
        assert_pob_ehp(maa_xml)


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{ENV_POB2_SRC} not set (offline CI)")
def test_live_pob2_honors_non_default_main_socket_group_and_rejects_forged_quest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inv_xml = _load_invoker_xml()

    # Move Shadow Assault from group 1 to group 2 on stages 9 & 10, disable group 1, set mainSocketGroup="2".
    def _shift_main_group_to_2(root: ET.Element) -> None:
        root.find("Build").set("mainSocketGroup", "2")
        for idx in (8, 9):
            ss = root.findall("./Skills/SkillSet")[idx]
            skills = list(ss.findall("Skill"))
            first_disabled = ET.Element("Skill", enabled="false", mainActiveSkill="1", label="Disabled Dummy")
            ss.insert(0, first_disabled)
            assert len(ss.findall("Skill")) == len(skills) + 1

    scratch_dir = Path.home() / "scratch" / "SebBuildPOE2" / f"test-pob-ehp-live-{os.getpid()}"
    try:
        monkeypatch.setenv(ENV_SCRATCH_DIR, str(scratch_dir))
        shifted_ehp = assert_pob_ehp(_mutate_xml(inv_xml, _shift_main_group_to_2))
        assert shifted_ehp["late"] == pytest.approx(28529.856, abs=1e-3)
        assert shifted_ehp["chase"] == pytest.approx(23164.602, abs=1e-3)
        # Isolated temp directory must be cleaned up automatically after invocation.
        assert list(scratch_dir.iterdir()) == []
    finally:
        shutil.rmtree(scratch_dir, ignore_errors=True)

    # Forged quest reward string trying to inject +50000 maximum Life must be rejected by Lua.
    def _forge_quest_mod(root: ET.Element) -> None:
        for inp in root.findall("./Config/ConfigSet/Input"):
            if inp.attrib.get("name") == "questAct 4Eye of HinekoraTribal Medicine":
                inp.set("string", "+50000 to maximum Life")

    with pytest.raises(ValueError, match="disallowed quest reward value"):
        measure_pob_ehp(_mutate_xml(inv_xml, _forge_quest_mod))
