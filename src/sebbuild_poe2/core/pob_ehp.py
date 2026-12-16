"""Headless PoB2 v0.26.0 TotalEHP validation for SebBuildPOE2 10-stage build packs.

Enforces the endgame unrounded PoB2 ``TotalEHP`` floors under PoB2's default
Average luck (``EHPUnluckyWorstOf`` unset or ``1``) and Pinnacle Boss
(``enemyIsBoss == "Pinnacle"``) configuration:

* ``early`` / ``mid``: no new EHP floor (must still be finite and positive).
* ``late`` (stage 9): ``TotalEHP >= 12000`` (unrounded).
* ``chase`` (stage 10): ``TotalEHP > 15000`` (strictly greater, unrounded).

Runtime dependencies for live measurement are configured exclusively via
environment variables (no hardcoded machine paths):

* ``SEBBUILD_POB2_SRC``: path to PoB2 v0.26.0 ``src/`` containing ``HeadlessWrapper.lua``.
* ``SEBBUILD_LUAJIT``: path to ``luajit`` executable (falls back to ``luajit`` on ``PATH``).
* ``LUA_PATH`` / ``LUA_CPATH``: standard Lua module search paths (PoB2's
  ``../runtime/lua`` is appended to ``LUA_PATH`` when absent).
* ``SEBBUILD_SCRATCH_DIR``: optional isolated scratch root (defaults to
  ``~/scratch/SebBuildPOE2/pob-ehp``; ``/tmp`` is never used).
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LATE_EHP_FLOOR: float = 12000.0
CHASE_EHP_FLOOR: float = 15000.0
VALID_TIERS: tuple[str, ...] = ("early", "mid", "late", "chase")

ENV_POB2_SRC = "SEBBUILD_POB2_SRC"
ENV_LUAJIT = "SEBBUILD_LUAJIT"
ENV_SCRATCH_DIR = "SEBBUILD_SCRATCH_DIR"

_EXPECTED_STAGE_COUNT = 10
_TARGET_STAGES: tuple[tuple[str, int], ...] = (("late", 9), ("chase", 10))
_LEVEL_RE = re.compile(r"\bLv\s*(\d+)\b")
_QUEST_PREFIXES: tuple[str, ...] = ("questAct ", "questInterlude ")
_LEGACY_CALCS_PREFIXES: tuple[str, ...] = ("Cond_", "CondBuff_", "CondEff_", "buff_", "effective_")
_SUBPROCESS_TIMEOUT_SECONDS = 120


class Pob2DependencyError(RuntimeError):
    """Raised when headless PoB2 v0.26.0 runtime dependencies or setup are invalid."""


@dataclass(frozen=True)
class _StagePlan:
    tier: str
    spec_index: int
    item_set_id: int
    skill_set_id: int
    config_set_id: int
    level: int
    title: str


@dataclass(frozen=True)
class _PackPlan:
    expected_main_socket_group: int
    stages: tuple[_StagePlan, ...]
    quest_inputs: tuple[str, ...]


_LUA_RUNNER = r"""
local xmlPath = arg[1]
local specPath = arg[2]
local outPath = arg[3]

if not xmlPath or not specPath or not outPath then
    io.stderr:write("Usage: luajit runner.lua <xml_path> <spec_json> <out_json>\n")
    os.exit(1)
end

dofile("HeadlessWrapper.lua")

-- Suppress upstream ConPrintf noise after headless initialization.
local origConPrintf = ConPrintf
function ConPrintf(fmt, ...)
    if type(fmt) == "string" and fmt:match("^minionTypes:") then
        return
    end
    return origConPrintf(fmt, ...)
end

local dkjson = require("dkjson")

local function readFile(path)
    local f, err = io.open(path, "rb")
    if not f then
        error("Failed to open " .. tostring(path) .. ": " .. tostring(err))
    end
    local data = f:read("*a")
    f:close()
    return data
end

local function writeJson(path, obj)
    local f, err = io.open(path, "wb")
    if not f then
        error("Failed to write " .. tostring(path) .. ": " .. tostring(err))
    end
    f:write(dkjson.encode(obj))
    f:close()
end

local function failValidation(msg)
    writeJson(outPath, { ok = false, kind = "validation", error = tostring(msg) })
    os.exit(2)
end

local function isFinitePositive(v)
    return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge and v > 0
end

local xmlText = readFile(xmlPath)
local plan = dkjson.decode(readFile(specPath))
if type(plan) ~= "table" or type(plan.stages) ~= "table" then
    error("Invalid evaluation plan JSON")
end

-- Snapshot PoB2's clean default ConfigTab inputs before loading the build XML.
newBuild()
local baselineConfigInputs = copyTable(build.configTab.input or {}, true)

loadBuildFromXML(xmlText, "PobEhpValidation")

if __mainObject__.promptMsg then
    failValidation("PoB2 failed to load XML: " .. tostring(__mainObject__.promptMsg))
end
if not __mainObject__.main or __mainObject__.main.mode ~= "BUILD" then
    failValidation("PoB2 did not enter BUILD mode (mode=" .. tostring(__mainObject__.main and __mainObject__.main.mode) .. ")")
end
if not build or not build.targetVersion then
    failValidation("PoB2 build failed to initialize targetVersion")
end

if #build.treeTab.specList ~= 10 then
    failValidation("Expected 10 passive specs in PoB2, got " .. tostring(#build.treeTab.specList))
end
if #build.itemsTab.itemSetOrderList ~= 10 then
    failValidation("Expected 10 item sets in PoB2, got " .. tostring(#build.itemsTab.itemSetOrderList))
end
if #build.skillsTab.skillSetOrderList ~= 10 then
    failValidation("Expected 10 skill sets in PoB2, got " .. tostring(#build.skillsTab.skillSetOrderList))
end

local expectedMainGroup = tonumber(plan.expectedMainSocketGroup)
if build.mainSocketGroup ~= expectedMainGroup then
    failValidation(
        "Exported mainSocketGroup=" .. tostring(expectedMainGroup)
        .. " was altered by PoB2 on load to " .. tostring(build.mainSocketGroup)
    )
end

-- Reject any imported PartyTab buffs/curses/auras/enemy mods.
if build.partyTab and build.partyTab.controls then
    local partyFields = {
        "editPartyMemberStats",
        "editAuras",
        "editCurses",
        "editWarcries",
        "editLinks",
        "enemyCond",
        "enemyMods",
    }
    for _, field in ipairs(partyFields) do
        local ctrl = build.partyTab.controls[field]
        if ctrl and type(ctrl.buf) == "string" and ctrl.buf:match("%S") then
            failValidation("Non-empty PartyTab " .. field .. " is forbidden (no config inflation)")
        end
    end
end

local allowedQuestSet = {}
if type(plan.questInputs) == "table" then
    for _, qname in ipairs(plan.questInputs) do
        if not build.configTab.varControls or build.configTab.varControls[qname] == nil then
            failValidation("Unknown PoB2 quest config input: " .. tostring(qname))
        end
        allowedQuestSet[qname] = true
    end
end

local function normalizeQuestValue(s)
    return tostring(s):gsub("[\r\n\t]", "")
end

local function isPermittedDefaultOverride(k, v)
    if k == "EHPUnluckyWorstOf" and v == 1 then return true end
    if k == "enemyIsBoss" and v == "Pinnacle" then return true end
    if k == "resistancePenalty" and v == -60 then return true end
    if k == "enemyDamageType" and v == "Average" then return true end
    if k == "presetBossSkills" and v == "None" then return true end
    return false
end

local function validateActiveConfig(tier)
    local cfgInput = build.configTab.input or {}
    local activeCfgSet = build.configTab.configSets and build.configTab.configSets[build.configTab.activeConfigSetId]

    if type(plan.questInputs) == "table" then
        for _, qname in ipairs(plan.questInputs) do
            local ctrl = build.configTab.varControls and build.configTab.varControls[qname]
            if ctrl == nil then
                failValidation(tier .. ": unknown PoB2 quest config input: " .. tostring(qname))
            end
            local qval = cfgInput[qname]
            if qval ~= nil then
                if type(ctrl.list) == "table" then
                    local normVal = normalizeQuestValue(qval)
                    local matched = false
                    for _, entry in ipairs(ctrl.list) do
                        if type(entry) == "table" and entry.val ~= nil and normalizeQuestValue(entry.val) == normVal then
                            matched = true
                            break
                        end
                    end
                    if not matched then
                        failValidation(
                            tier .. ": disallowed quest reward value for " .. tostring(qname)
                            .. ": " .. tostring(qval)
                        )
                    end
                elseif type(qval) ~= "boolean" then
                    failValidation(
                        tier .. ": quest checkbox " .. tostring(qname) .. " must be boolean, got " .. tostring(qval)
                    )
                end
            end
        end
    end

    for k, v in pairs(cfgInput) do
        if v ~= baselineConfigInputs[k] and not allowedQuestSet[k] and not isPermittedDefaultOverride(k, v) then
            failValidation(tier .. ": non-default PoB2 config input " .. tostring(k) .. "=" .. tostring(v))
        end
    end

    if cfgInput.EHPUnluckyWorstOf ~= nil and cfgInput.EHPUnluckyWorstOf ~= 1 then
        failValidation(tier .. ": non-default EHPUnluckyWorstOf=" .. tostring(cfgInput.EHPUnluckyWorstOf) .. " (expected Average / 1)")
    end
    if cfgInput.enemyIsBoss ~= "Pinnacle" then
        failValidation(tier .. ": non-default enemyIsBoss=" .. tostring(cfgInput.enemyIsBoss) .. " (expected Pinnacle)")
    end
    if cfgInput.resistancePenalty ~= -60 then
        failValidation(tier .. ": non-endgame resistancePenalty=" .. tostring(cfgInput.resistancePenalty) .. " (expected -60)")
    end
    if cfgInput.enemyDamageType ~= nil and cfgInput.enemyDamageType ~= "Average" then
        failValidation(tier .. ": non-default enemyDamageType=" .. tostring(cfgInput.enemyDamageType) .. " (expected Average)")
    end
    if cfgInput.presetBossSkills ~= nil and cfgInput.presetBossSkills ~= "None" then
        failValidation(tier .. ": non-default presetBossSkills=" .. tostring(cfgInput.presetBossSkills) .. " (expected None)")
    end
    if cfgInput.enemyLevel ~= nil then
        failValidation(tier .. ": overridden enemyLevel=" .. tostring(cfgInput.enemyLevel))
    end
    if cfgInput.customMods ~= nil and tostring(cfgInput.customMods):match("%S") then
        failValidation(tier .. ": non-empty customMods config inflation is forbidden")
    end
    if activeCfgSet and type(activeCfgSet.customModsList) == "table" then
        for _, blk in ipairs(activeCfgSet.customModsList) do
            if type(blk) == "table" and blk.enabled ~= false and type(blk.text) == "string" and blk.text:match("%S") then
                failValidation(tier .. ": enabled CustomModifierBlock is forbidden")
            end
        end
    end
end

local results = {}

for _, st in ipairs(plan.stages) do
    local tier = st.tier
    local specIdx = tonumber(st.specIndex)
    local itemSetId = tonumber(st.itemSetId)
    local skillSetId = tonumber(st.skillSetId)
    local configSetId = tonumber(st.configSetId)
    local stageLv = tonumber(st.level)

    if not build.treeTab.specList[specIdx] then
        failValidation(tier .. ": missing spec index " .. tostring(specIdx))
    end
    if build.itemsTab.itemSetOrderList[specIdx] ~= itemSetId then
        failValidation(
            tier .. ": itemSet order mismatch at stage " .. tostring(specIdx)
            .. " (got " .. tostring(build.itemsTab.itemSetOrderList[specIdx]) .. ", expected " .. tostring(itemSetId) .. ")"
        )
    end
    if build.skillsTab.skillSetOrderList[specIdx] ~= skillSetId then
        failValidation(
            tier .. ": skillSet order mismatch at stage " .. tostring(specIdx)
            .. " (got " .. tostring(build.skillsTab.skillSetOrderList[specIdx]) .. ", expected " .. tostring(skillSetId) .. ")"
        )
    end
    if not build.itemsTab.itemSets[itemSetId] then
        failValidation(tier .. ": missing itemSet id " .. tostring(itemSetId))
    end
    if not build.skillsTab.skillSets[skillSetId] then
        failValidation(tier .. ": missing skillSet id " .. tostring(skillSetId))
    end
    if not build.configTab.configSets[configSetId] then
        failValidation(tier .. ": missing configSet id " .. tostring(configSetId))
    end

    build.treeTab:SetActiveSpec(specIdx, true)
    build.itemsTab:SetActiveItemSet(itemSetId, true)
    build.skillsTab:SetActiveSkillSet(skillSetId, true)
    if build.configTab.activeConfigSetId ~= configSetId then
        build.configTab:SetActiveConfigSet(configSetId, false, true)
    end

    build.characterLevel = stageLv
    build.characterLevelAutoMode = false
    if build.controls and build.controls.characterLevel then
        build.controls.characterLevel:SetText(tostring(stageLv))
    end
    build.mainSocketGroup = expectedMainGroup

    validateActiveConfig(tier)

    build.configTab:BuildModList()
    build.buildFlag = true
    runCallback("OnFrame")

    if build.treeTab.activeSpec ~= specIdx then
        failValidation(tier .. ": activeSpec mismatch (" .. tostring(build.treeTab.activeSpec) .. " ~= " .. tostring(specIdx) .. ")")
    end
    if build.itemsTab.activeItemSetId ~= itemSetId then
        failValidation(tier .. ": activeItemSetId mismatch (" .. tostring(build.itemsTab.activeItemSetId) .. " ~= " .. tostring(itemSetId) .. ")")
    end
    if build.skillsTab.activeSkillSetId ~= skillSetId then
        failValidation(tier .. ": activeSkillSetId mismatch (" .. tostring(build.skillsTab.activeSkillSetId) .. " ~= " .. tostring(skillSetId) .. ")")
    end
    if build.configTab.activeConfigSetId ~= configSetId then
        failValidation(tier .. ": activeConfigSetId mismatch (" .. tostring(build.configTab.activeConfigSetId) .. " ~= " .. tostring(configSetId) .. ")")
    end
    if build.characterLevel ~= stageLv then
        failValidation(tier .. ": characterLevel mismatch (" .. tostring(build.characterLevel) .. " ~= " .. tostring(stageLv) .. ")")
    end

    local env = build.calcsTab and build.calcsTab.mainEnv
    local out = build.calcsTab and build.calcsTab.mainOutput
    if not env or not out then
        failValidation(tier .. ": PoB2 mainEnv/mainOutput missing after OnFrame")
    end

    if build.mainSocketGroup ~= expectedMainGroup or env.mainSocketGroup ~= expectedMainGroup then
        failValidation(
            tier .. ": mainSocketGroup mismatch (build=" .. tostring(build.mainSocketGroup)
            .. ", env=" .. tostring(env.mainSocketGroup) .. ", expected=" .. tostring(expectedMainGroup) .. ")"
        )
    end

    local sg = build.skillsTab.socketGroupList and build.skillsTab.socketGroupList[expectedMainGroup]
    if not sg or sg.enabled == false then
        failValidation(tier .. ": exported mainSocketGroup=" .. tostring(expectedMainGroup) .. " is missing or disabled")
    end
    local mainSkill = env.player and env.player.mainSkill
    if not mainSkill or mainSkill.socketGroup ~= sg then
        failValidation(tier .. ": exported mainSocketGroup=" .. tostring(expectedMainGroup) .. " did not resolve to an active main skill")
    end

    local envCfg = env.configInput or {}
    if envCfg.EHPUnluckyWorstOf ~= nil and envCfg.EHPUnluckyWorstOf ~= 1 then
        failValidation(tier .. ": runtime env EHPUnluckyWorstOf=" .. tostring(envCfg.EHPUnluckyWorstOf))
    end
    if envCfg.enemyIsBoss ~= "Pinnacle" then
        failValidation(tier .. ": runtime env enemyIsBoss=" .. tostring(envCfg.enemyIsBoss))
    end
    if envCfg.resistancePenalty ~= -60 then
        failValidation(tier .. ": runtime env resistancePenalty=" .. tostring(envCfg.resistancePenalty))
    end
    if envCfg.enemyLevel ~= nil then
        failValidation(tier .. ": runtime env enemyLevel=" .. tostring(envCfg.enemyLevel))
    end

    local totalEHP = out.TotalEHP
    if not isFinitePositive(totalEHP) then
        failValidation(tier .. ": PoB2 returned invalid/nonfinite TotalEHP=" .. tostring(totalEHP))
    end

    results[tier] = {
        totalEHPExact = string.format("%.17g", totalEHP),
        level = build.characterLevel,
        mainSocketGroup = env.mainSocketGroup,
        enemyIsBoss = envCfg.enemyIsBoss,
        ehpUnluckyWorstOf = envCfg.EHPUnluckyWorstOf or 1,
        resistancePenalty = envCfg.resistancePenalty,
    }
end

writeJson(outPath, { ok = true, stages = results })
"""


def meets_ehp_floor(tier: str, total_ehp: float) -> bool:
    """Return whether unrounded PoB2 ``total_ehp`` meets the EHP floor for ``tier``.

    * ``early`` / ``mid``: no new floor; any finite positive value returns ``True``.
    * ``late``: requires ``total_ehp >= 12000.0`` (unrounded).
    * ``chase``: requires ``total_ehp > 15000.0`` (strictly greater, unrounded).
    * Invalid types (including ``bool``), non-positive values, and nonfinite values
      (``NaN``, ``+inf``, ``-inf``) return ``False``.
    * Unknown or non-string ``tier`` raises ``ValueError``.
    """
    tier_norm = tier.strip().lower() if isinstance(tier, str) else ""
    if tier_norm not in VALID_TIERS:
        raise ValueError(f"Unknown EHP tier {tier!r}; expected one of {VALID_TIERS}")

    if isinstance(total_ehp, bool) or not isinstance(total_ehp, (int, float)):
        return False
    value = float(total_ehp)
    if not math.isfinite(value) or value <= 0.0:
        return False

    if tier_norm in ("early", "mid"):
        return True
    if tier_norm == "late":
        return value >= LATE_EHP_FLOOR
    return value > CHASE_EHP_FLOOR


def _parse_strict_int(
    raw: str | None, field_name: str, *, min_value: int | None = None, max_value: int | None = None
) -> int:
    if raw is None or not raw.strip():
        raise ValueError(f"Missing required integer attribute {field_name}")
    try:
        val = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid integer attribute {field_name}={raw!r}") from exc
    if min_value is not None and val < min_value:
        raise ValueError(f"Attribute {field_name}={val} must be >= {min_value}")
    if max_value is not None and val > max_value:
        raise ValueError(f"Attribute {field_name}={val} must be <= {max_value}")
    return val


def _parse_strict_float(raw: str | None, field_name: str) -> float:
    if raw is None or not raw.strip():
        raise ValueError(f"Missing numeric attribute for {field_name}")
    try:
        val = float(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid numeric attribute for {field_name}={raw!r}") from exc
    if not math.isfinite(val):
        raise ValueError(f"Nonfinite numeric attribute for {field_name}={raw!r}")
    return val


def _require_unique_section(root: ET.Element, tag: str, *, required: bool) -> ET.Element | None:
    matches = root.findall(tag)
    if len(matches) > 1:
        raise ValueError(f"PoB2 XML contains duplicate <{tag}> sections ({len(matches)} found)")
    if not matches:
        if required:
            raise ValueError(f"PoB2 XML missing <{tag}> section")
        return None
    return matches[0]


def _validate_and_normalize_config_container(container: ET.Element, label: str, quest_inputs: set[str]) -> bool:
    """Validate all `<Input>`/`<CustomModifierBlock>` nodes and strip `<Placeholder>` nodes.

    Returns ``True`` if any `<Placeholder>` element was stripped so PoB2 recalculates
    fresh defaults (allowing real PoB2 ``SaveDB`` XMLs while ensuring forged
    placeholders can never override enemy stats or config inputs).
    """
    placeholders_to_strip: list[ET.Element] = []

    for child in list(container):
        if child.tag == "CustomModifierBlock":
            enabled = (child.attrib.get("enabled") or "true").strip().lower() != "false"
            if enabled and (child.text or "").strip():
                raise ValueError(f"{label}: enabled <CustomModifierBlock> is forbidden (no config inflation)")
            continue
        if child.tag == "Placeholder":
            placeholders_to_strip.append(child)
            continue
        if child.tag != "Input":
            raise ValueError(f"{label}: unexpected child element <{child.tag}> inside config container")

        name = child.attrib.get("name")
        if not name:
            raise ValueError(f"{label}: <Input> element missing name attribute")

        if name == "resistancePenalty":
            if set(child.attrib) != {"name", "number"}:
                raise ValueError(f"{label}: resistancePenalty must only specify 'number'")
            val = _parse_strict_float(child.attrib.get("number"), f"{label}:resistancePenalty")
            if val != -60.0:
                raise ValueError(f"{label}: resistancePenalty={val:g} is invalid; expected Endgame -60")
            continue

        if name == "enemyIsBoss":
            if set(child.attrib) != {"name", "string"}:
                raise ValueError(f"{label}: enemyIsBoss must only specify 'string'")
            raw_boss = child.attrib.get("string")
            if raw_boss is None or raw_boss.lower() != "pinnacle":
                raise ValueError(f"{label}: enemyIsBoss={raw_boss!r} is invalid; expected 'Pinnacle'")
            continue

        if name == "EHPUnluckyWorstOf":
            if set(child.attrib) != {"name", "number"}:
                raise ValueError(f"{label}: EHPUnluckyWorstOf must only specify 'number'")
            val = _parse_strict_float(child.attrib.get("number"), f"{label}:EHPUnluckyWorstOf")
            if val != 1.0:
                raise ValueError(f"{label}: EHPUnluckyWorstOf={val:g} is invalid; expected Average luck (1)")
            continue

        if name == "enemyDamageType":
            if set(child.attrib) != {"name", "string"}:
                raise ValueError(f"{label}: enemyDamageType must only specify 'string'")
            raw_dt = child.attrib.get("string")
            if raw_dt != "Average":
                raise ValueError(f"{label}: enemyDamageType={raw_dt!r} is invalid; expected 'Average'")
            continue

        if name == "presetBossSkills":
            if set(child.attrib) != {"name", "string"}:
                raise ValueError(f"{label}: presetBossSkills must only specify 'string'")
            raw_bs = child.attrib.get("string")
            if raw_bs != "None":
                raise ValueError(f"{label}: presetBossSkills={raw_bs!r} is invalid; expected 'None'")
            continue

        if name.startswith(_QUEST_PREFIXES):
            if "string" not in child.attrib and "boolean" not in child.attrib:
                raise ValueError(f"{label}: quest input {name!r} must specify 'string' or 'boolean'")
            if "number" in child.attrib:
                raise ValueError(f"{label}: quest input {name!r} must not specify 'number'")
            quest_inputs.add(name)
            continue

        raise ValueError(
            f"{label}: disallowed PoB2 config input {name!r} (no config inflation; only default Average luck "
            "Pinnacle, resistancePenalty=-60, and native campaign quest rewards are permitted)"
        )

    for ph in placeholders_to_strip:
        container.remove(ph)
    return bool(placeholders_to_strip)


def _parse_and_validate_xml(xml_text: str) -> tuple[_PackPlan, str]:
    if not isinstance(xml_text, str) or not xml_text.strip():
        raise ValueError("PoB2 XML text must be a non-empty string")

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed PoB2 XML: {exc}") from exc

    if root.tag != "PathOfBuilding2":
        raise ValueError(f"Unexpected PoB2 XML root tag <{root.tag}>; expected <PathOfBuilding2>")

    if root.findall("Spec"):
        raise ValueError("Legacy top-level <Spec> section is forbidden; use a single <Tree> with 10 <Spec> stages")

    build_el = _require_unique_section(root, "Build", required=True)
    tree_el = _require_unique_section(root, "Tree", required=True)
    items_el = _require_unique_section(root, "Items", required=True)
    skills_el = _require_unique_section(root, "Skills", required=True)
    config_el = _require_unique_section(root, "Config", required=False)
    party_el = _require_unique_section(root, "Party", required=False)
    calcs_el = _require_unique_section(root, "Calcs", required=False)
    assert build_el is not None and tree_el is not None and items_el is not None and skills_el is not None

    if party_el is not None:
        for child in party_el:
            if child.tag == "ImportedBuffs" and (child.text or "").strip():
                raise ValueError(
                    f"Party/<ImportedBuffs name={child.attrib.get('name')!r}> is forbidden (no config inflation)"
                )

    if calcs_el is not None:
        for child in calcs_el.findall("Input"):
            cname = child.attrib.get("name") or ""
            if cname.startswith(_LEGACY_CALCS_PREFIXES):
                raise ValueError(f"Calcs/<Input name={cname!r}> legacy config override is forbidden")

    build_level = _parse_strict_int(build_el.attrib.get("level"), "Build/@level", min_value=1, max_value=100)

    raw_skill_idx = build_el.attrib.get("mainSkillIndex")
    raw_main_group = build_el.attrib.get("mainSocketGroup")
    if raw_skill_idx is not None:
        exported_main_group = _parse_strict_int(raw_skill_idx, "Build/@mainSkillIndex", min_value=1)
        if raw_main_group is not None:
            alt_group = _parse_strict_int(raw_main_group, "Build/@mainSocketGroup", min_value=1)
            if alt_group != exported_main_group:
                raise ValueError(
                    f"Conflicting Build/@mainSkillIndex={exported_main_group} and Build/@mainSocketGroup={alt_group}"
                )
    elif raw_main_group is not None:
        exported_main_group = _parse_strict_int(raw_main_group, "Build/@mainSocketGroup", min_value=1)
    else:
        exported_main_group = 1

    specs = tree_el.findall("Spec")
    item_sets = items_el.findall("ItemSet")
    skill_sets = skills_el.findall("SkillSet")
    if len(specs) != _EXPECTED_STAGE_COUNT:
        raise ValueError(f"Expected {_EXPECTED_STAGE_COUNT} <Spec> stages, found {len(specs)}")
    if len(item_sets) != _EXPECTED_STAGE_COUNT:
        raise ValueError(f"Expected {_EXPECTED_STAGE_COUNT} <ItemSet> stages, found {len(item_sets)}")
    if len(skill_sets) != _EXPECTED_STAGE_COUNT:
        raise ValueError(f"Expected {_EXPECTED_STAGE_COUNT} <SkillSet> stages, found {len(skill_sets)}")

    if items_el.findall("Slot"):
        raise ValueError("Mixed <Items> form is forbidden: direct <Slot> siblings alongside <ItemSet>")
    if skills_el.findall("Skill"):
        raise ValueError("Mixed <Skills> form is forbidden: direct <Skill> siblings alongside <SkillSet>")

    item_set_ids: list[int] = []
    for idx, iset in enumerate(item_sets, start=1):
        iid = _parse_strict_int(iset.attrib.get("id"), f"ItemSet[{idx}]/@id", min_value=1)
        if iid in item_set_ids:
            raise ValueError(f"Duplicate <ItemSet id={iid!r}>")
        item_set_ids.append(iid)

    skill_set_ids: list[int] = []
    for idx, sset in enumerate(skill_sets, start=1):
        sid = _parse_strict_int(sset.attrib.get("id"), f"SkillSet[{idx}]/@id", min_value=1)
        if sid in skill_set_ids:
            raise ValueError(f"Duplicate <SkillSet id={sid!r}>")
        skill_set_ids.append(sid)

    # Validate active selections on Tree/Items/Skills if present.
    active_spec: int | None = None
    if "activeSpec" in tree_el.attrib:
        active_spec = _parse_strict_int(
            tree_el.attrib.get("activeSpec"),
            "Tree/@activeSpec",
            min_value=1,
            max_value=_EXPECTED_STAGE_COUNT,
        )

    active_item_pos: int | None = None
    if "activeItemSet" in items_el.attrib:
        active_item_id = _parse_strict_int(items_el.attrib.get("activeItemSet"), "Items/@activeItemSet", min_value=1)
        if active_item_id not in item_set_ids:
            raise ValueError(f"Items/@activeItemSet={active_item_id} does not match any <ItemSet id>")
        active_item_pos = item_set_ids.index(active_item_id) + 1

    active_skill_pos: int | None = None
    if "activeSkillSet" in skills_el.attrib:
        active_skill_id = _parse_strict_int(
            skills_el.attrib.get("activeSkillSet"),
            "Skills/@activeSkillSet",
            min_value=1,
        )
        if active_skill_id not in skill_set_ids:
            raise ValueError(f"Skills/@activeSkillSet={active_skill_id} does not match any <SkillSet id>")
        active_skill_pos = skill_set_ids.index(active_skill_id) + 1

    active_positions = {p for p in (active_spec, active_item_pos, active_skill_pos) if p is not None}
    if len(active_positions) > 1:
        raise ValueError(
            "Mismatched active stage selections across <Tree>, <Items>, and <Skills>: "
            f"activeSpec={active_spec}, activeItemSetPos={active_item_pos}, activeSkillSetPos={active_skill_pos}"
        )

    # Validate active stage's Build/@level consistency when the active spec title encodes Lv<N>.
    active_pos = active_spec or active_item_pos or active_skill_pos or 1
    active_spec_title = (specs[active_pos - 1].attrib.get("title") or "").strip()
    active_lv_match = _LEVEL_RE.search(active_spec_title)
    if active_lv_match is not None:
        active_title_lv = int(active_lv_match.group(1))
        if active_title_lv != build_level:
            raise ValueError(
                f"Active stage {active_pos} title specifies Lv{active_title_lv}, "
                f"which disagrees with Build/@level={build_level}"
            )

    active_skill_groups = skill_sets[active_pos - 1].findall("Skill")
    if exported_main_group > len(active_skill_groups):
        raise ValueError(
            f"Active stage {active_pos} has only {len(active_skill_groups)} <Skill> group(s), "
            f"cannot honor exported mainSocketGroup={exported_main_group}"
        )

    # Validate <Config> (rejecting mixed ConfigSet + sibling forms), normalize out <Placeholder> nodes,
    # and determine ConfigSet ID per target stage.
    quest_inputs: set[str] = set()
    normalized_placeholders = False
    stage_config_ids: dict[int, int] = {}
    if config_el is None:
        for _, stage_idx in _TARGET_STAGES:
            stage_config_ids[stage_idx] = 1
    else:
        config_children = list(config_el)
        config_sets = [c for c in config_children if c.tag == "ConfigSet"]
        non_config_sets = [c for c in config_children if c.tag != "ConfigSet"]

        if config_sets and non_config_sets:
            bad_tags = sorted({c.tag for c in non_config_sets})
            raise ValueError(
                f"Mixed <Config> form is forbidden: found non-<ConfigSet> sibling element(s) {bad_tags} "
                "alongside <ConfigSet> (ConfigTab.lua applies sibling nodes to set 1)"
            )

        if not config_sets:
            normalized_placeholders = _validate_and_normalize_config_container(config_el, "Config", quest_inputs)
            for _, stage_idx in _TARGET_STAGES:
                stage_config_ids[stage_idx] = 1
        elif len(config_sets) == 1:
            cid = _parse_strict_int(config_sets[0].attrib.get("id") or "1", "ConfigSet[1]/@id", min_value=1)
            if "activeConfigSet" in config_el.attrib:
                active_cid = _parse_strict_int(
                    config_el.attrib.get("activeConfigSet"),
                    "Config/@activeConfigSet",
                    min_value=1,
                )
                if active_cid != cid:
                    raise ValueError(f"Config/@activeConfigSet={active_cid} does not match ConfigSet/@id={cid}")
            normalized_placeholders = _validate_and_normalize_config_container(
                config_sets[0], f"ConfigSet(id={cid})", quest_inputs
            )
            for _, stage_idx in _TARGET_STAGES:
                stage_config_ids[stage_idx] = cid
        elif len(config_sets) == _EXPECTED_STAGE_COUNT:
            cfg_ids: list[int] = []
            for idx, cset in enumerate(config_sets, start=1):
                cid = _parse_strict_int(cset.attrib.get("id"), f"ConfigSet[{idx}]/@id", min_value=1)
                if cid in cfg_ids:
                    raise ValueError(f"Duplicate <ConfigSet id={cid!r}>")
                cfg_ids.append(cid)
            if "activeConfigSet" in config_el.attrib:
                active_cid = _parse_strict_int(
                    config_el.attrib.get("activeConfigSet"),
                    "Config/@activeConfigSet",
                    min_value=1,
                )
                if active_cid not in cfg_ids:
                    raise ValueError(f"Config/@activeConfigSet={active_cid} does not match any <ConfigSet id>")
            for idx, cset in enumerate(config_sets, start=1):
                # Normalize placeholders out across all config sets so no stale/forged placeholders remain.
                stripped = _validate_and_normalize_config_container(
                    cset, f"ConfigSet(stage={idx}, id={cfg_ids[idx - 1]})", quest_inputs
                )
                normalized_placeholders = normalized_placeholders or stripped
            for _, stage_idx in _TARGET_STAGES:
                stage_config_ids[stage_idx] = cfg_ids[stage_idx - 1]
        else:
            raise ValueError(f"Expected 1 or {_EXPECTED_STAGE_COUNT} <ConfigSet> elements, found {len(config_sets)}")

    # Validate stage 9 (late) and stage 10 (chase) alignment, levels, and mainSocketGroup.
    stage_plans: list[_StagePlan] = []
    for tier, stage_idx in _TARGET_STAGES:
        spec_el = specs[stage_idx - 1]
        iset_el = item_sets[stage_idx - 1]
        sset_el = skill_sets[stage_idx - 1]

        spec_title = (spec_el.attrib.get("title") or "").strip()
        iset_title = (iset_el.attrib.get("title") or "").strip()
        sset_title = (sset_el.attrib.get("title") or "").strip()

        non_empty_titles = {t for t in (spec_title, iset_title, sset_title) if t}
        if not spec_title:
            raise ValueError(f"Stage {stage_idx} ({tier}) <Spec> is missing required title with stage level")
        if len(non_empty_titles) > 1:
            raise ValueError(
                f"Stage {stage_idx} ({tier}) title mismatch across Spec/ItemSet/SkillSet: "
                f"Spec={spec_title!r}, ItemSet={iset_title!r}, SkillSet={sset_title!r}"
            )

        lv_match = _LEVEL_RE.search(spec_title)
        if lv_match is None:
            raise ValueError(
                f"Stage {stage_idx} ({tier}) title {spec_title!r} is missing explicit stage level (e.g. 'Lv95')"
            )
        stage_level = int(lv_match.group(1))
        if not (1 <= stage_level <= 100):
            raise ValueError(f"Stage {stage_idx} ({tier}) level Lv{stage_level} out of range 1..100")

        skill_groups = sset_el.findall("Skill")
        if exported_main_group > len(skill_groups):
            raise ValueError(
                f"Stage {stage_idx} ({tier}) has only {len(skill_groups)} <Skill> group(s), "
                f"cannot honor exported mainSocketGroup={exported_main_group}"
            )
        main_skill_el = skill_groups[exported_main_group - 1]
        if (main_skill_el.attrib.get("enabled") or "true").strip().lower() == "false":
            raise ValueError(f"Stage {stage_idx} ({tier}) exported mainSocketGroup={exported_main_group} is disabled")

        stage_plans.append(
            _StagePlan(
                tier=tier,
                spec_index=stage_idx,
                item_set_id=item_set_ids[stage_idx - 1],
                skill_set_id=skill_set_ids[stage_idx - 1],
                config_set_id=stage_config_ids[stage_idx],
                level=stage_level,
                title=spec_title,
            )
        )

    normalized_xml = ET.tostring(root, encoding="unicode") if normalized_placeholders else xml_text
    plan = _PackPlan(
        expected_main_socket_group=exported_main_group,
        stages=tuple(stage_plans),
        quest_inputs=tuple(sorted(quest_inputs)),
    )
    return plan, normalized_xml


def _resolve_pob2_runtime() -> tuple[Path, Path]:
    raw_pob_src = os.environ.get(ENV_POB2_SRC, "").strip()
    if not raw_pob_src:
        raise Pob2DependencyError(
            f"Headless PoB2 v0.26.0 is not configured: set {ENV_POB2_SRC} to PoB2's src/ directory "
            "(containing HeadlessWrapper.lua)."
        )
    pob_src = Path(raw_pob_src).expanduser().resolve()
    wrapper = pob_src / "HeadlessWrapper.lua"
    launch = pob_src / "Launch.lua"
    if not pob_src.is_dir() or not wrapper.is_file() or not launch.is_file():
        raise Pob2DependencyError(
            f"{ENV_POB2_SRC}={str(pob_src)!r} is invalid: expected directory containing "
            "HeadlessWrapper.lua and Launch.lua."
        )

    raw_luajit = os.environ.get(ENV_LUAJIT, "").strip()
    if raw_luajit:
        luajit_path = Path(raw_luajit).expanduser().resolve()
        if not luajit_path.is_file() or not os.access(luajit_path, os.X_OK):
            raise Pob2DependencyError(
                f"{ENV_LUAJIT}={str(luajit_path)!r} does not point to an executable luajit binary."
            )
    else:
        found = shutil.which("luajit")
        if not found:
            raise Pob2DependencyError(
                f"luajit executable not found on PATH; set {ENV_LUAJIT} to a working luajit binary."
            )
        luajit_path = Path(found).resolve()

    return pob_src, luajit_path


def _resolve_scratch_root() -> Path:
    raw_scratch = os.environ.get(ENV_SCRATCH_DIR, "").strip()
    if raw_scratch:
        scratch_root = Path(raw_scratch).expanduser().resolve()
    else:
        scratch_root = (Path.home() / "scratch" / "SebBuildPOE2" / "pob-ehp").resolve()

    tmp_root = Path("/tmp").resolve()
    if scratch_root == tmp_root or tmp_root in scratch_root.parents:
        raise Pob2DependencyError(
            f"Scratch directory {str(scratch_root)!r} must not reside in /tmp; "
            f"configure {ENV_SCRATCH_DIR} to a persistent scratch directory."
        )
    try:
        scratch_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise Pob2DependencyError(f"Failed to prepare scratch directory {str(scratch_root)!r}: {exc}") from exc
    return scratch_root


def _build_lua_env(pob_src: Path) -> dict[str, str]:
    env = os.environ.copy()
    pob_runtime_lua = pob_src.parent / "runtime" / "lua"
    required_entries = [
        str(pob_runtime_lua / "?.lua"),
        str(pob_runtime_lua / "?" / "init.lua"),
        str(pob_src / "?.lua"),
    ]
    existing_lua_path = env.get("LUA_PATH", "")
    if existing_lua_path:
        # Preserve caller's LUA_PATH first, appending PoB2's runtime Lua entries if absent.
        has_default_marker = existing_lua_path.endswith(";;")
        trimmed = existing_lua_path[:-2] if has_default_marker else existing_lua_path
        parts = [p for p in trimmed.split(";") if p]
        for entry in required_entries:
            if entry not in parts:
                parts.append(entry)
        env["LUA_PATH"] = ";".join(parts) + ";;"
    else:
        env["LUA_PATH"] = ";".join(required_entries) + ";;"
    # Keep caller's LUA_CPATH untouched (normal Lua C module resolution).
    return env


def measure_pob_ehp(xml_text: str) -> dict[str, float]:
    """Measure unrounded PoB2 v0.26.0 ``TotalEHP`` for ``late`` (stage 9) and ``chase`` (stage 10).

    Validates the 10-stage XML pack structure, active selections, exported
    ``mainSocketGroup``, stage levels, and default Average luck Pinnacle settings
    without mutating or inflating configuration and without reading ``<PlayerStat>``.
    """
    plan, normalized_xml = _parse_and_validate_xml(xml_text)
    pob_src, luajit_path = _resolve_pob2_runtime()
    scratch_root = _resolve_scratch_root()
    env = _build_lua_env(pob_src)

    plan_payload: dict[str, Any] = {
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

    with tempfile.TemporaryDirectory(prefix="pob-ehp-", dir=str(scratch_root)) as run_dir_str:
        run_dir = Path(run_dir_str)
        xml_path = run_dir / "build.xml"
        spec_path = run_dir / "plan.json"
        runner_path = run_dir / "runner.lua"
        out_path = run_dir / "result.json"

        xml_path.write_text(normalized_xml, encoding="utf-8")
        spec_path.write_text(json.dumps(plan_payload), encoding="utf-8")
        runner_path.write_text(_LUA_RUNNER, encoding="utf-8")

        try:
            proc = subprocess.run(
                [str(luajit_path), str(runner_path), str(xml_path), str(spec_path), str(out_path)],
                cwd=str(pob_src),
                env=env,
                capture_output=True,
                text=True,
                timeout=_SUBPROCESS_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise Pob2DependencyError(
                f"Headless PoB2 EHP evaluation timed out after {_SUBPROCESS_TIMEOUT_SECONDS}s"
            ) from exc
        except OSError as exc:
            raise Pob2DependencyError(f"Failed to launch luajit ({luajit_path}): {exc}") from exc

        payload: dict[str, Any] | None = None
        if out_path.is_file():
            try:
                decoded = json.loads(out_path.read_text(encoding="utf-8"))
                if isinstance(decoded, dict):
                    payload = decoded
            except json.JSONDecodeError:
                payload = None

        if payload is not None and payload.get("ok") is False and payload.get("kind") == "validation":
            raise ValueError(f"PoB2 validation rejected build XML: {payload.get('error', 'unknown error')}")

        if proc.returncode != 0 or payload is None or payload.get("ok") is not True:
            stderr_tail = (proc.stderr or "")[-2000:].strip()
            stdout_tail = (proc.stdout or "")[-2000:].strip()
            hint = ""
            if "lua-utf8" in stderr_tail or "lua-utf8" in stdout_tail:
                hint = " (check LUA_CPATH for lua-utf8.so)"
            raise Pob2DependencyError(
                f"Headless PoB2 evaluation failed (rc={proc.returncode}){hint}.\n"
                f"STDERR: {stderr_tail}\nSTDOUT: {stdout_tail}"
            )

        stages_raw = payload.get("stages")
        if not isinstance(stages_raw, dict):
            raise Pob2DependencyError("Headless PoB2 runner returned malformed stages payload")

        measured: dict[str, float] = {}
        for tier, _ in _TARGET_STAGES:
            entry = stages_raw.get(tier)
            if not isinstance(entry, dict):
                raise Pob2DependencyError(f"Headless PoB2 runner output missing stage {tier!r}")
            raw_exact = entry.get("totalEHPExact")
            if not isinstance(raw_exact, str):
                raise Pob2DependencyError(f"Headless PoB2 runner missing totalEHPExact for {tier!r}")
            try:
                ehp_val = _parse_strict_float(raw_exact, f"stages.{tier}.totalEHPExact")
            except ValueError as exc:
                raise Pob2DependencyError(f"Headless PoB2 runner emitted invalid totalEHPExact for {tier!r}") from exc
            if not math.isfinite(ehp_val) or ehp_val <= 0.0:
                raise ValueError(f"PoB2 returned invalid TotalEHP for {tier!r}: {ehp_val!r}")
            measured[tier] = ehp_val

        return measured


def assert_pob_ehp(xml_text: str) -> dict[str, float]:
    """Measure unrounded PoB2 ``TotalEHP`` for ``late`` and ``chase`` and raise ``ValueError`` if floors fail."""
    ehp = measure_pob_ehp(xml_text)

    failures: list[str] = []
    for tier, req_desc in (("late", f">= {LATE_EHP_FLOOR:g}"), ("chase", f"> {CHASE_EHP_FLOOR:g}")):
        if tier not in ehp:
            failures.append(f"{tier}: missing measured TotalEHP (required {req_desc})")
            continue
        val = ehp[tier]
        if not meets_ehp_floor(tier, val):
            failures.append(f"{tier}: TotalEHP={val!r} failed required floor ({req_desc}, unrounded)")

    if failures:
        raise ValueError("PoB2 TotalEHP floor check failed under default Average luck Pinnacle: " + "; ".join(failures))
    return ehp
