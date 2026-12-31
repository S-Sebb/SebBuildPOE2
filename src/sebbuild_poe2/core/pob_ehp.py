"""Headless PoB2 v0.26.0 TotalEHP validation for SebBuildPOE2 10-stage build packs.

Enforces the endgame unrounded PoB2 ``TotalEHP`` floors under PoB2's default
Average luck (``EHPUnluckyWorstOf`` unset or ``1``) and Pinnacle Boss
(``enemyIsBoss == "Pinnacle"``) configuration:

* ``early`` (stage 7): ``TotalEHP >= 6000`` (unrounded).
* ``mid`` (stage 8): ``TotalEHP >= 9000`` (unrounded).
* ``late`` (stage 9): ``TotalEHP >= 15000`` (unrounded).
* ``chase`` (stage 10): ``TotalEHP > 20000`` (strictly greater, unrounded).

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

import atexit
import json
import math
import os
import re
import select
import shutil
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

EARLY_EHP_FLOOR: float = 6000.0
MID_EHP_FLOOR: float = 9000.0
LATE_EHP_FLOOR: float = 15000.0
CHASE_EHP_FLOOR: float = 20000.0
VALID_TIERS: tuple[str, ...] = ("early", "mid", "late", "chase")
POB_EHP_FLOORS: dict[str, float] = {
    "early": EARLY_EHP_FLOOR,
    "mid": MID_EHP_FLOOR,
    "late": LATE_EHP_FLOOR,
    "chase": CHASE_EHP_FLOOR,
}
POB_EHP_STRICT_TIERS: frozenset[str] = frozenset({"chase"})

ENV_POB2_SRC = "SEBBUILD_POB2_SRC"
ENV_LUAJIT = "SEBBUILD_LUAJIT"
ENV_SCRATCH_DIR = "SEBBUILD_SCRATCH_DIR"
ENV_DISABLE_DAEMON = "SEBBUILD_DISABLE_POB_DAEMON"

_DAEMON_READY_SENTINEL = "__SEBBUILD_DAEMON_READY__"
_DAEMON_RESP_PREFIX = "__SEBBUILD_RESP__ "
_DAEMON_READY_BYTES = _DAEMON_READY_SENTINEL.encode("ascii")
_DAEMON_RESP_PREFIX_BYTES = _DAEMON_RESP_PREFIX.encode("ascii")
_DAEMON_MAX_STDOUT_TAIL = 2000
_DAEMON_MAX_STDERR_TAIL = 2000
_DAEMON_MAX_STDERR_RING = 8192

_EXPECTED_STAGE_COUNT = 10
_TARGET_STAGES: tuple[tuple[str, int], ...] = (("late", 9), ("chase", 10))
_ALL_ENDGAME_STAGES: tuple[tuple[str, int], ...] = (
    ("early", 7),
    ("mid", 8),
    ("late", 9),
    ("chase", 10),
)
_LEVEL_RE = re.compile(r"\bLv\s*(\d+)\b")
_QUEST_PREFIXES: tuple[str, ...] = ("questAct ", "questInterlude ")
_LEGACY_CALCS_PREFIXES: tuple[str, ...] = ("Cond_", "CondBuff_", "CondEff_", "buff_", "effective_")
_XML_DECL_RE = re.compile(
    r"""^\ufeff?\s*<\?xml\s+version=(?:"1\.0"|'1\.0')"""
    r"""(?:\s+encoding=(?:"[^"<>?]+"|'[^'<>?]+'))?"""
    r"""(?:\s+standalone=(?:"(?:yes|no)"|'(?:yes|no)'))?\s*\?>"""
)
_XML_IDENT_RE = re.compile(r"^[A-Za-z0-9_]+$")
_ALLOWED_TOP_LEVEL_SECTIONS: frozenset[str] = frozenset(
    {"Build", "Tree", "Items", "Skills", "Config", "Notes", "Party", "Calcs", "TreeView", "Import"}
)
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
    quest_inputs: tuple[str, ...]


@dataclass(frozen=True)
class _PackPlan:
    expected_main_socket_group: int
    config_set_count: int
    expected_stage_count: int
    stages: tuple[_StagePlan, ...]


_LUA_CORE = r"""

dofile("HeadlessWrapper.lua")

local origConPrintf = ConPrintf
function ConPrintf(fmt, ...)
    if type(fmt) == "string" and fmt:match("^minionTypes:") then
        return
    end
    return origConPrintf(fmt, ...)
end

local dkjson = require("dkjson")
local xml = require("xml")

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

local function isFinitePositive(v)
    return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge and v > 0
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

local function evalOne(xmlText, plan)
    local function failValidation(msg)
        error({ kind = "validation", message = tostring(msg) }, 0)
    end

    if type(plan) ~= "table" or type(plan.stages) ~= "table" then
        error("Invalid evaluation plan JSON")
    end

    local parsedXml, xmlErr = xml.ParseXML(xmlText)
    if not parsedXml or xmlErr then
        failValidation("PoB2 xml.ParseXML failed: " .. tostring(xmlErr))
    end
    if type(parsedXml[1]) ~= "table" or parsedXml[1].elem ~= "PathOfBuilding2" then
        failValidation("PoB2 xml.ParseXML root is not PathOfBuilding2")
    end

    local allowedSections = {
        Build = true, Tree = true, Items = true, Skills = true, Config = true,
        Notes = true, Party = true, Calcs = true, TreeView = true, Import = true,
    }
    local sectionCounts = {}
    for _, sec in ipairs(parsedXml[1]) do
        if type(sec) == "table" then
            if not allowedSections[sec.elem] then
                failValidation("PoB2 xml.ParseXML saw disallowed top-level section <" .. tostring(sec.elem) .. ">")
            end
            sectionCounts[sec.elem] = (sectionCounts[sec.elem] or 0) + 1
            if sec.elem == "Config" then
                local hasCfgSet, hasNonCfgSet = false, false
                for _, ch in ipairs(sec) do
                    if type(ch) == "table" then
                        if ch.elem == "ConfigSet" then
                            hasCfgSet = true
                        else
                            hasNonCfgSet = true
                        end
                    end
                end
                if hasCfgSet and hasNonCfgSet then
                    failValidation("PoB2 xml.ParseXML saw mixed <ConfigSet> and sibling nodes in <Config>")
                end
            end
        end
    end
    for _, req in ipairs({ "Build", "Tree", "Items", "Skills" }) do
        if sectionCounts[req] ~= 1 then
            failValidation("PoB2 xml.ParseXML expected exactly 1 <" .. req .. ">, got " .. tostring(sectionCounts[req] or 0))
        end
    end
    for _, opt in ipairs({ "Config", "Party", "Calcs" }) do
        if (sectionCounts[opt] or 0) > 1 then
            failValidation("PoB2 xml.ParseXML saw duplicate <" .. opt .. "> sections (" .. tostring(sectionCounts[opt]) .. ")")
        end
    end

    __mainObject__.promptMsg = nil
    newBuild()
    local baselineConfigInputs = copyTable(build.configTab.input or {}, true)
    local baselinePlaceholders = copyTable(build.configTab.placeholder or {}, true)
    local baselineControlPlaceholders = {}
    for var, ctrl in pairs(build.configTab.varControls or {}) do
        if ctrl._className == "EditControl" or ctrl._className == "ResizableEditControl" then
            baselineControlPlaceholders[var] = ctrl.placeholder
        end
    end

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

    local expectedStageCount = tonumber(plan.expectedStageCount) or 10
    if #build.treeTab.specList ~= expectedStageCount then
        failValidation("Expected " .. tostring(expectedStageCount) .. " passive specs in PoB2, got " .. tostring(#build.treeTab.specList))
    end
    if #build.itemsTab.itemSetOrderList ~= expectedStageCount then
        failValidation("Expected " .. tostring(expectedStageCount) .. " item sets in PoB2, got " .. tostring(#build.itemsTab.itemSetOrderList))
    end
    if #build.skillsTab.skillSetOrderList ~= expectedStageCount then
        failValidation("Expected " .. tostring(expectedStageCount) .. " skill sets in PoB2, got " .. tostring(#build.skillsTab.skillSetOrderList))
    end
    local expectedCfgCount = tonumber(plan.configSetCount)
    if expectedCfgCount and #build.configTab.configSetOrderList ~= expectedCfgCount then
        failValidation(
            "Expected " .. tostring(expectedCfgCount) .. " config sets in PoB2, got "
            .. tostring(#build.configTab.configSetOrderList)
        )
    end

    local expectedMainGroup = tonumber(plan.expectedMainSocketGroup)
    if build.mainSocketGroup ~= expectedMainGroup then
        failValidation(
            "Exported mainSocketGroup=" .. tostring(expectedMainGroup)
            .. " was altered by PoB2 on load to " .. tostring(build.mainSocketGroup)
        )
    end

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

    local function resetAllConfigPlaceholders()
        for _, cfgId in ipairs(build.configTab.configSetOrderList or {}) do
            local cfgSet = build.configTab.configSets and build.configTab.configSets[cfgId]
            if cfgSet and type(cfgSet.placeholder) == "table" then
                for k in pairs(cfgSet.placeholder) do
                    cfgSet.placeholder[k] = nil
                end
                for k, v in pairs(baselinePlaceholders) do
                    cfgSet.placeholder[k] = v
                end
            end
        end
        for var, ctrl in pairs(build.configTab.varControls or {}) do
            if ctrl._className == "EditControl" or ctrl._className == "ResizableEditControl" then
                ctrl.placeholder = baselineControlPlaceholders[var]
            end
        end
        build.configTab:UpdateControls()
        build.configTab:BuildModList()
    end

    resetAllConfigPlaceholders()

    local function validateActiveConfig(tier, stageQuestInputs)
        local cfgInput = build.configTab.input or {}
        local activeCfgSet = build.configTab.configSets and build.configTab.configSets[build.configTab.activeConfigSetId]

        local allowedQuestSet = {}
        if type(stageQuestInputs) == "table" then
            for _, qname in ipairs(stageQuestInputs) do
                allowedQuestSet[qname] = true
                local ctrl = build.configTab.varControls and build.configTab.varControls[qname]
                if ctrl == nil then
                    -- PoB2 v0.27+ moved quest rewards from ConfigOptions.lua onto tree isQuestReward nodes;
                    -- ignore legacy questAct/questInterlude config keys when absent from varControls.
                    if not (qname:sub(1, 9) == "questAct " or qname:sub(1, 15) == "questInterlude ") then
                        failValidation(tier .. ": unknown PoB2 quest config input: " .. tostring(qname))
                    end
                else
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

        local specObj = build.treeTab.specList[specIdx]
        if not specObj then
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

        if #build.configTab.configSetOrderList > 1 then
            local loadout = build:GetLoadoutByName(specObj.title or "Default")
            if not loadout or loadout.configSetId ~= configSetId then
                failValidation(
                    tier .. ": PoB2 GetLoadoutByName(" .. tostring(specObj.title) .. ") configSetId="
                    .. tostring(loadout and loadout.configSetId) .. " ~= expected " .. tostring(configSetId)
                )
            end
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

        validateActiveConfig(tier, st.questInputs)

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

        local resolvedWs = tonumber(env.weaponSet) or 1
        local expectedWs = tonumber(plan.expectedWeaponSet)
        if expectedWs and resolvedWs ~= expectedWs then
            failValidation(
                tier .. ": PoB2 resolved weaponSet=" .. tostring(resolvedWs)
                .. " ~= expectedWeaponSet=" .. tostring(expectedWs)
            )
        end
        local activeItemSet = build.itemsTab.itemSets and build.itemsTab.itemSets[itemSetId]
        local useSecondWs = (activeItemSet and activeItemSet.useSecondWeaponSet == true) or false
        local populatedSlots = {}
        if build.itemsTab and build.itemsTab.slots then
            for sname, slot in pairs(build.itemsTab.slots) do
                local iid = slot and slot.selItemId
                if iid and iid > 0 and build.itemsTab.items and build.itemsTab.items[iid] and build.itemsTab.items[iid].baseName then
                    populatedSlots[sname] = tostring(build.itemsTab.items[iid].baseName)
                end
            end
        end

        results[tier] = {
            totalEHPExact = string.format("%.17g", totalEHP),
            level = build.characterLevel,
            mainSocketGroup = env.mainSocketGroup,
            weaponSet = resolvedWs,
            useSecondWeaponSet = useSecondWs,
            enemyIsBoss = envCfg.enemyIsBoss,
            ehpUnluckyWorstOf = envCfg.EHPUnluckyWorstOf or 1,
            resistancePenalty = envCfg.resistancePenalty,
            populatedSlots = populatedSlots,
            str = tonumber(out.Str) or 0,
            dex = tonumber(out.Dex) or 0,
            int = tonumber(out.Int) or 0,
            reqStr = tonumber(out.ReqStr) or 0,
            reqDex = tonumber(out.ReqDex) or 0,
            reqInt = tonumber(out.ReqInt) or 0,
            fireRes = tonumber(out.FireResist) or 0,
            coldRes = tonumber(out.ColdResist) or 0,
            lightRes = tonumber(out.LightningResist) or 0,
            chaosRes = tonumber(out.ChaosResist) or 0,
            spirit = tonumber(out.Spirit) or 0,
            spiritReserved = tonumber(out.SpiritReserved) or 0,
            life = tonumber(out.Life) or 0,
            es = tonumber(out.EnergyShield) or 0,
        }
    end

    return results
end

"""

_LUA_RUNNER = (
    "local xmlPath = arg[1]\nlocal specPath = arg[2]\nlocal outPath = arg[3]\n"
    "if not xmlPath or not specPath or not outPath then\n"
    "    io.stderr:write('Usage: luajit runner.lua <xml_path> <spec_json> <out_json>\\n')\n"
    "    os.exit(1)\nend\n"
    + _LUA_CORE
    + r"""
local xmlText = readFile(xmlPath)
local plan = dkjson.decode(readFile(specPath))
local ok, res = pcall(evalOne, xmlText, plan)
if not ok then
    if type(res) == "table" and res.kind == "validation" then
        writeJson(outPath, { ok = false, kind = "validation", error = tostring(res.message) })
        os.exit(2)
    end
    error(res)
end
writeJson(outPath, { ok = true, stages = res })
"""
)


def meets_ehp_floor(tier: str, total_ehp: float) -> bool:
    """Return whether unrounded PoB2 ``total_ehp`` meets the EHP floor for ``tier``.

    * ``early``: requires ``total_ehp >= 6000.0`` (unrounded).
    * ``mid``: requires ``total_ehp >= 9000.0`` (unrounded).
    * ``late``: requires ``total_ehp >= 15000.0`` (unrounded).
    * ``chase``: requires ``total_ehp > 20000.0`` (strictly greater, unrounded).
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

    floor = POB_EHP_FLOORS[tier_norm]
    return value > floor if tier_norm in POB_EHP_STRICT_TIERS else value >= floor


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


def _reject_xml_parser_differentials(xml_text: str) -> None:
    """Reject raw XML constructs that Python ElementTree and PoB2 runtime/lua/xml.lua parse differently."""
    scan = _XML_DECL_RE.sub("", xml_text, count=1)
    if "<?" in scan:
        raise ValueError("Non-declaration processing instructions ('<?') are forbidden in PoB2 XML")

    idx = 0
    while True:
        pos = scan.find("<!", idx)
        if pos == -1:
            break
        if scan.startswith("<!--", pos):
            end = scan.find("-->", pos + 4)
            if end == -1:
                raise ValueError("Unterminated XML comment")
            idx = end + 3
            continue
        snippet = scan[pos : pos + 20]
        raise ValueError(f"Unsupported XML declaration/directive {snippet!r} (DOCTYPE/ENTITY/CDATA are forbidden)")


def _require_unique_section(root: ET.Element, tag: str, *, required: bool) -> ET.Element | None:
    matches = root.findall(tag)
    if len(matches) > 1:
        raise ValueError(f"PoB2 XML contains duplicate <{tag}> sections ({len(matches)} found)")
    if not matches:
        if required:
            raise ValueError(f"PoB2 XML missing <{tag}> section")
        return None
    return matches[0]


def _validate_config_container(container: ET.Element, label: str) -> set[str]:
    """Validate all `<Input>`, `<Placeholder>`, and `<CustomModifierBlock>` nodes in a config container.

    Numeric `<Placeholder>` nodes written by PoB2 ``SaveDB`` are accepted without
    rewriting the XML (Lua resets all config placeholders to PoB2's clean defaults
    before measuring). String `<Placeholder>` nodes are rejected because PoB2
    ``ConfigTab.lua:941`` writes them into ``configSet.input``.
    """
    quest_inputs: set[str] = set()

    for child in container:
        if child.tag == "CustomModifierBlock":
            enabled = (child.attrib.get("enabled") or "true").strip().lower() != "false"
            if enabled and (child.text or "").strip():
                raise ValueError(f"{label}: enabled <CustomModifierBlock> is forbidden (no config inflation)")
            continue
        if child.tag == "Placeholder":
            ph_name = child.attrib.get("name")
            if not ph_name:
                raise ValueError(f"{label}: <Placeholder> element missing name attribute")
            if "string" in child.attrib:
                raise ValueError(
                    f"{label}: string <Placeholder name={ph_name!r}> is forbidden "
                    "(ConfigTab.lua:941 writes string placeholders into ConfigTab input)"
                )
            if set(child.attrib) != {"name", "number"}:
                raise ValueError(f"{label}: <Placeholder name={ph_name!r}> must only specify 'name' and 'number'")
            _parse_strict_float(child.attrib.get("number"), f"{label}:Placeholder({ph_name})")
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
            if raw_boss != "Pinnacle":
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
            if "string" in child.attrib:
                from sebbuild_poe2.core import campaign_choices as _cc_mod

                _allowed_q: dict[str, set[str]] = {}
                # Build exact whitelist of all valid selectable campaign reward strings.
                _all_q_combos = [
                    _cc_mod.CampaignChoices(
                        clan_relic="sun",
                        venom_draught="stone",
                        karui_lesson="rakiata",
                        tattoo_ngamahu="str",
                        tattoo_tasalio="int",
                        tattoo_tawhoa="dex",
                        goddess_of_justice="life_flask",
                    ),
                    _cc_mod.CampaignChoices(
                        clan_relic="kabala",
                        venom_draught="veil",
                        karui_lesson="kaom",
                        tattoo_ngamahu="fire_res",
                        tattoo_tasalio="cold_res",
                        tattoo_tawhoa="light_res",
                        goddess_of_justice="mana_flask",
                    ),
                    _cc_mod.CampaignChoices(
                        clan_relic="sun",
                        venom_draught="clarity",
                        karui_lesson="rakiata",
                        tattoo_ngamahu="str",
                        tattoo_tasalio="int",
                        tattoo_tawhoa="dex",
                        goddess_of_justice="life_flask",
                    ),
                ]
                for _cc_s in _all_q_combos:
                    for _qn, _qv in _cc_mod.format_campaign_choices_pob2_inputs(_cc_s):
                        _allowed_q.setdefault(_qn, set()).add(" ".join(_qv.split()))
                if name in _allowed_q:
                    _raw_qv = child.attrib["string"]
                    if " ".join(_raw_qv.split()) not in _allowed_q[name]:
                        raise ValueError(f"{label}: disallowed quest reward value for {name!r}: {_raw_qv!r}")
            quest_inputs.add(name)
            continue

        raise ValueError(
            f"{label}: disallowed PoB2 config input {name!r} (no config inflation; only default Average luck "
            "Pinnacle, resistancePenalty=-60, and native campaign quest rewards are permitted)"
        )

    return quest_inputs


def _parse_and_validate_xml(
    xml_text: str, *, allow_partial_pack: bool = False, include_early_mid: bool = False
) -> _PackPlan:
    if not isinstance(xml_text, str) or not xml_text.strip():
        raise ValueError("PoB2 XML text must be a non-empty string")

    _reject_xml_parser_differentials(xml_text)

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed PoB2 XML: {exc}") from exc

    # Reject hyphenated/dotted/namespaced tag or attribute names (xml.lua:27,52 only accepts [%w]).
    seen_idents: set[str] = set()
    for el in root.iter():
        tag = el.tag
        if tag not in seen_idents:
            if not _XML_IDENT_RE.fullmatch(tag):
                raise ValueError(f"Unsupported XML tag name <{tag}> (only [A-Za-z0-9_] identifiers are allowed)")
            seen_idents.add(tag)
        for attr_name in el.attrib:
            if attr_name not in seen_idents:
                if not _XML_IDENT_RE.fullmatch(attr_name):
                    raise ValueError(
                        f"Unsupported XML attribute name {attr_name!r} on <{tag}> "
                        "(only [A-Za-z0-9_] identifiers are allowed)"
                    )
                seen_idents.add(attr_name)

    if root.tag != "PathOfBuilding2":
        raise ValueError(f"Unexpected PoB2 XML root tag <{root.tag}>; expected <PathOfBuilding2>")

    for child in root:
        if child.tag not in _ALLOWED_TOP_LEVEL_SECTIONS:
            raise ValueError(f"Unsupported top-level section <{child.tag}> in PoB2 XML")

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
    stage_count = len(specs)
    if allow_partial_pack:
        if stage_count < 1:
            raise ValueError("Expected at least 1 <Spec> stage, found 0")
        if len(item_sets) != stage_count:
            raise ValueError(f"Expected {stage_count} <ItemSet> stages, found {len(item_sets)}")
        if len(skill_sets) != stage_count:
            raise ValueError(f"Expected {stage_count} <SkillSet> stages, found {len(skill_sets)}")
    else:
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
            max_value=stage_count,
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

    # Determine target stages to measure:
    # Full 10-stage pack -> Late (9) and Chase (10) (plus Early (7) and Mid (8) when include_early_mid=True);
    # partial pack -> any stage titled Early/Mid/Late/Chase!
    if allow_partial_pack and stage_count != _EXPECTED_STAGE_COUNT:
        target_stages_list: list[tuple[str, int]] = []
        matched_tiers: dict[str, list[int]] = {"early": [], "mid": [], "late": [], "chase": []}
        tier_patterns: tuple[tuple[str, str], ...] = (
            ("early", r"\bearly\b"),
            ("mid", r"\bmid\b"),
            ("late", r"\blate\b"),
            ("chase", r"\bchase\b"),
        )
        for idx, sp_el in enumerate(specs, start=1):
            t_raw = (sp_el.attrib.get("title") or "").strip()
            t_low = t_raw.lower()
            hits = [tn for tn, pat in tier_patterns if re.search(pat, t_low)]
            if len(hits) > 1:
                if len(hits) == 2:
                    raise ValueError(
                        f"Partial pack stage {idx} title {t_raw!r} ambiguously matches both {hits[0]!r} and {hits[1]!r}"
                    )
                raise ValueError(f"Partial pack stage {idx} title {t_raw!r} ambiguously matches multiple tiers: {hits}")
            if len(hits) == 1:
                tn = hits[0]
                matched_tiers[tn].append(idx)
                target_stages_list.append((tn, idx))
        for tier_name, idxs in matched_tiers.items():
            if len(idxs) > 1:
                raise ValueError(
                    f"Partial pack tier {tier_name!r} matched multiple stages {idxs}; expected at most one"
                )
        target_stages: tuple[tuple[str, int], ...] = tuple(target_stages_list)
    else:
        target_stages = _ALL_ENDGAME_STAGES if include_early_mid else _TARGET_STAGES

    # Validate <Config> (rejecting mixed ConfigSet + sibling forms) and map target stages to ConfigSets
    # using PoB2's exact named-loadout resolution (Build.lua:936-942) for multi-ConfigSet packs.
    stage_config_ids: dict[int, int] = {}
    stage_quest_inputs: dict[int, set[str]] = {}
    config_set_count = 1
    if config_el is None:
        for _, stage_idx in target_stages:
            stage_config_ids[stage_idx] = 1
            stage_quest_inputs[stage_idx] = set()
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
            q_inputs = _validate_config_container(config_el, "Config")
            for _, stage_idx in target_stages:
                stage_config_ids[stage_idx] = 1
                stage_quest_inputs[stage_idx] = set(q_inputs)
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
            q_inputs = _validate_config_container(config_sets[0], f"ConfigSet(id={cid})")
            for _, stage_idx in target_stages:
                stage_config_ids[stage_idx] = cid
                stage_quest_inputs[stage_idx] = set(q_inputs)
        elif len(config_sets) == stage_count:
            config_set_count = stage_count
            cfg_ids: list[int] = []
            title_to_cfg: dict[str, tuple[int, set[str]]] = {}
            for idx, cset in enumerate(config_sets, start=1):
                cid = _parse_strict_int(cset.attrib.get("id"), f"ConfigSet[{idx}]/@id", min_value=1)
                if cid in cfg_ids:
                    raise ValueError(f"Duplicate <ConfigSet id={cid!r}>")
                cfg_ids.append(cid)
                ctitle = (cset.attrib.get("title") or "").strip()
                if not ctitle:
                    raise ValueError(
                        f"ConfigSet[{idx}] (id={cid}) in {stage_count}-ConfigSet pack is missing required title"
                    )
                if ctitle in title_to_cfg:
                    raise ValueError(f"Duplicate ConfigSet title {ctitle!r} in {stage_count}-ConfigSet pack")
                q_inputs = _validate_config_container(cset, f"ConfigSet(title={ctitle!r}, id={cid})")
                title_to_cfg[ctitle] = (cid, q_inputs)

            if "activeConfigSet" in config_el.attrib:
                active_cid = _parse_strict_int(
                    config_el.attrib.get("activeConfigSet"),
                    "Config/@activeConfigSet",
                    min_value=1,
                )
                if active_cid not in cfg_ids:
                    raise ValueError(f"Config/@activeConfigSet={active_cid} does not match any <ConfigSet id>")
                if active_spec_title in title_to_cfg and title_to_cfg[active_spec_title][0] != active_cid:
                    raise ValueError(
                        f"Config/@activeConfigSet={active_cid} disagrees with active stage {active_pos} "
                        f"named ConfigSet id={title_to_cfg[active_spec_title][0]} ({active_spec_title!r})"
                    )

            for tier, stage_idx in target_stages:
                spec_title = (specs[stage_idx - 1].attrib.get("title") or "").strip()
                matched = title_to_cfg.get(spec_title)
                if matched is None:
                    raise ValueError(
                        f"{stage_count}-ConfigSet pack has no <ConfigSet> matching stage {stage_idx} ({tier}) "
                        f"title {spec_title!r} (PoB2 Build.lua:936-942 matches ConfigSets by loadout name)"
                    )
                stage_config_ids[stage_idx], stage_quest_inputs[stage_idx] = matched
        else:
            raise ValueError(f"Expected 1 or {stage_count} <ConfigSet> elements, found {len(config_sets)}")

    # Validate target stages alignment, levels, and mainSocketGroup.
    stage_plans: list[_StagePlan] = []
    for tier, stage_idx in target_stages:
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
                quest_inputs=tuple(sorted(stage_quest_inputs[stage_idx])),
            )
        )

    return _PackPlan(
        expected_main_socket_group=exported_main_group,
        config_set_count=config_set_count,
        expected_stage_count=stage_count,
        stages=tuple(stage_plans),
    )


def resolve_pob2_runtime() -> tuple[Path, Path]:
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


def resolve_scratch_root() -> Path:
    raw_scratch = os.environ.get(ENV_SCRATCH_DIR, "").strip()
    if raw_scratch:
        scratch_root = Path(raw_scratch).expanduser().resolve()
    else:
        ssd2_base = Path("/media/ssd2/tony")
        if ssd2_base.is_dir() and os.access(ssd2_base, os.W_OK):
            scratch_root = (ssd2_base / "scratch" / "SebBuildPOE2" / "pob-ehp").resolve()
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


def build_lua_env(pob_src: Path) -> dict[str, str]:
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


_resolve_pob2_runtime = resolve_pob2_runtime
_resolve_scratch_root = resolve_scratch_root
_build_lua_env = build_lua_env


def _build_plan_payload(plan: _PackPlan, expected_weapon_set: int | None) -> dict[str, Any]:
    return {
        "expectedMainSocketGroup": plan.expected_main_socket_group,
        "configSetCount": plan.config_set_count,
        "expectedStageCount": plan.expected_stage_count,
        "expectedWeaponSet": int(expected_weapon_set) if expected_weapon_set is not None else None,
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


def _decode_detailed_stages(
    plan: _PackPlan,
    stages_raw: Any,
    expected_weapon_set: int | None,
) -> dict[str, dict[str, Any]]:
    if not isinstance(stages_raw, dict):
        raise Pob2DependencyError("Headless PoB2 runner returned malformed stages payload")

    detailed: dict[str, dict[str, Any]] = {}
    for st in plan.stages:
        tier = st.tier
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
        resolved_ws = int(entry.get("weaponSet") or 1)
        if expected_weapon_set is not None and resolved_ws != int(expected_weapon_set):
            raise ValueError(
                f"{tier}: PoB2 resolved weaponSet={resolved_ws} != expected_weapon_set={expected_weapon_set}"
            )
        detailed[tier] = {
            "total_ehp": ehp_val,
            "weapon_set": resolved_ws,
            "use_second_weapon_set": bool(entry.get("useSecondWeaponSet", False)),
            "level": int(entry.get("level") or st.level),
            "populated_slots": dict(entry.get("populatedSlots") or {}),
            "str": float(entry.get("str") or 0.0),
            "dex": float(entry.get("dex") or 0.0),
            "int": float(entry.get("int") or 0.0),
            "req_str": float(entry.get("reqStr") or 0.0),
            "req_dex": float(entry.get("reqDex") or 0.0),
            "req_int": float(entry.get("reqInt") or 0.0),
            "fire_res": float(entry.get("fireRes") or 0.0),
            "cold_res": float(entry.get("coldRes") or 0.0),
            "light_res": float(entry.get("lightRes") or 0.0),
            "chaos_res": float(entry.get("chaosRes") or 0.0),
            "spirit": float(entry.get("spirit") or 0.0),
            "spirit_reserved": float(entry.get("spiritReserved") or 0.0),
            "life": float(entry.get("life") or 0.0),
            "es": float(entry.get("es") or 0.0),
        }

    return detailed


_LUA_BATCH_RUNNER = (
    "local manifestPath = arg[1]\nlocal outPath = arg[2]\n"
    "if not manifestPath or not outPath then\n"
    "    io.stderr:write('Usage: luajit batch_runner.lua <manifest_json> <out_json>\\n')\n"
    "    os.exit(1)\nend\n"
    + _LUA_CORE
    + r"""
local manifest = dkjson.decode(readFile(manifestPath))
if type(manifest) ~= "table" then
    error("Invalid batch manifest JSON")
end

local batchResults = {}
for idx, item in ipairs(manifest) do
    local xmlText = readFile(item.xmlPath)
    local plan = dkjson.decode(readFile(item.specPath))
    local ok, res = pcall(evalOne, xmlText, plan)
    if ok then
        batchResults[idx] = { ok = true, stages = res }
    elseif type(res) == "table" and res.kind == "validation" then
        batchResults[idx] = { ok = false, kind = "validation", error = res.message }
    else
        batchResults[idx] = { ok = false, kind = "runtime", error = tostring(res) }
    end
end

writeJson(outPath, { ok = true, results = batchResults })
"""
)

_LUA_DAEMON_RUNNER = (
    _LUA_CORE
    + r"""
io.stdout:write("\n__SEBBUILD_DAEMON_READY__\n")
io.stdout:flush()

while true do
    local line = io.stdin:read("*l")
    if not line then
        break
    end
    if line ~= "" then
        local req, decErr = dkjson.decode(line)
        if type(req) ~= "table" then
            io.stdout:write("\n__SEBBUILD_RESP__ " .. dkjson.encode({ ok = false, error = "Invalid request JSON: " .. tostring(decErr) }) .. "\n")
            io.stdout:flush()
        elseif req.op == "quit" then
            io.stdout:write("\n__SEBBUILD_RESP__ " .. dkjson.encode({ ok = true }) .. "\n")
            io.stdout:flush()
            break
        else
            local outPath = req.outPath
            local items = req.items
            if type(outPath) ~= "string" or type(items) ~= "table" then
                io.stdout:write("\n__SEBBUILD_RESP__ " .. dkjson.encode({ ok = false, error = "Request missing items or outPath" }) .. "\n")
                io.stdout:flush()
            else
                local runOk, runErr = pcall(function()
                    local batchResults = {}
                    for idx, item in ipairs(items) do
                        local xmlText = readFile(item.xmlPath)
                        local plan = dkjson.decode(readFile(item.specPath))
                        local ok, res = pcall(evalOne, xmlText, plan)
                        if ok then
                            batchResults[idx] = { ok = true, stages = res }
                        elseif type(res) == "table" and res.kind == "validation" then
                            batchResults[idx] = { ok = false, kind = "validation", error = res.message }
                        else
                            batchResults[idx] = { ok = false, kind = "runtime", error = tostring(res) }
                        end
                    end
                    writeJson(outPath, { ok = true, results = batchResults })
                end)
                if runOk then
                    io.stdout:write("\n__SEBBUILD_RESP__ " .. dkjson.encode({ ok = true }) .. "\n")
                else
                    io.stdout:write("\n__SEBBUILD_RESP__ " .. dkjson.encode({ ok = false, error = tostring(runErr) }) .. "\n")
                end
                io.stdout:flush()
            end
        end
    end
end
"""
)


class _DaemonTimeoutError(TimeoutError):
    """Raised when waiting for a response line from the persistent LuaJIT daemon times out."""


@dataclass
class _PobDaemon:
    key: tuple[str, str]
    owner_pid: int
    proc: subprocess.Popen[bytes]
    read_buf: bytearray = field(default_factory=bytearray)
    stdout_tail: bytearray = field(default_factory=bytearray)
    stderr_lock: threading.Lock = field(default_factory=threading.Lock)
    stderr_buf: bytearray = field(default_factory=bytearray)
    stderr_total: int = 0
    stderr_thread: threading.Thread | None = None
    closed: bool = False


_DAEMONS_LOCK = threading.Lock()
_KEY_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_POB_DAEMONS: dict[tuple[str, str], _PobDaemon] = {}


def _daemon_disabled() -> bool:
    return os.environ.get(ENV_DISABLE_DAEMON, "").strip().lower() in {"1", "true", "yes", "on"}


def _get_key_lock(key: tuple[str, str]) -> threading.Lock:
    with _DAEMONS_LOCK:
        lock = _KEY_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _KEY_LOCKS[key] = lock
        return lock


def _append_tail(buf: bytearray, data: bytes, limit: int = _DAEMON_MAX_STDOUT_TAIL) -> None:
    if not data:
        return
    buf.extend(data)
    if len(buf) > limit:
        del buf[: len(buf) - limit]


def _drain_stderr_worker(daemon: _PobDaemon) -> None:
    stderr = daemon.proc.stderr
    if stderr is None:
        return
    try:
        fd = stderr.fileno()
    except (OSError, ValueError):
        return
    while True:
        try:
            chunk = os.read(fd, 8192)
        except InterruptedError:
            continue
        except OSError:
            break
        if not chunk:
            break
        with daemon.stderr_lock:
            _append_tail(daemon.stderr_buf, chunk, _DAEMON_MAX_STDERR_RING)
            daemon.stderr_total += len(chunk)


def _stderr_pos(daemon: _PobDaemon) -> int:
    with daemon.stderr_lock:
        return daemon.stderr_total


def _read_stderr_tail(daemon: _PobDaemon, start_offset: int = 0) -> str:
    if (
        daemon.owner_pid == os.getpid()
        and daemon.proc.poll() is not None
        and daemon.stderr_thread is not None
        and daemon.stderr_thread.is_alive()
        and threading.current_thread() is not daemon.stderr_thread
    ):
        daemon.stderr_thread.join(timeout=0.5)
    with daemon.stderr_lock:
        delta = daemon.stderr_total - start_offset
        if 0 < delta <= len(daemon.stderr_buf):
            data = bytes(daemon.stderr_buf[-min(delta, _DAEMON_MAX_STDERR_TAIL) :])
        else:
            data = bytes(daemon.stderr_buf[-_DAEMON_MAX_STDERR_TAIL:])
    return data.decode("utf-8", errors="replace").strip()


def _read_line_with_timeout(daemon: _PobDaemon, deadline: float) -> bytes | None:
    """Read one newline-delimited line from daemon stdout without buffering past select()."""
    stdout = daemon.proc.stdout
    if stdout is None:
        return None
    fd = stdout.fileno()
    buf = daemon.read_buf

    while True:
        nl = buf.find(b"\n")
        if nl != -1:
            line = bytes(buf[:nl])
            del buf[: nl + 1]
            return line.rstrip(b"\r")

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _DaemonTimeoutError()

        try:
            readable, _, _ = select.select([fd], [], [], remaining)
        except InterruptedError:
            continue
        except (OSError, ValueError):
            return None

        if not readable:
            raise _DaemonTimeoutError()

        try:
            chunk = os.read(fd, 65536)
        except InterruptedError:
            continue
        except OSError:
            return None

        if not chunk:
            if buf:
                line = bytes(buf)
                buf.clear()
                return line.rstrip(b"\r")
            return None
        buf.extend(chunk)


def _write_all(stream: IO[bytes], data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if not written:
            raise BrokenPipeError("Short write returned 0 bytes to daemon stdin")
        view = view[written:]
    stream.flush()


def _close_daemon(daemon: _PobDaemon, *, graceful: bool = False) -> None:
    if daemon.closed:
        return
    daemon.closed = True
    is_owner = daemon.owner_pid == os.getpid()

    if is_owner and graceful and daemon.proc.poll() is None:
        stdin = daemon.proc.stdin
        if stdin is not None:
            try:
                _write_all(stdin, b'{"op":"quit"}\n')
            except OSError:
                pass
        try:
            daemon.proc.wait(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            pass

    for pipe in (daemon.proc.stdin, daemon.proc.stdout):
        if pipe is not None:
            try:
                pipe.close()
            except OSError:
                pass

    if is_owner and daemon.proc.poll() is None:
        try:
            daemon.proc.terminate()
        except OSError:
            pass
        try:
            daemon.proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            try:
                daemon.proc.kill()
            except OSError:
                pass
            try:
                daemon.proc.wait(timeout=1.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
        except OSError:
            pass

    if (
        is_owner
        and daemon.stderr_thread is not None
        and daemon.stderr_thread.is_alive()
        and threading.current_thread() is not daemon.stderr_thread
    ):
        daemon.stderr_thread.join(timeout=0.5)

    if daemon.proc.stderr is not None:
        try:
            daemon.proc.stderr.close()
        except OSError:
            pass


def _reset_daemons_after_fork() -> None:
    global _DAEMONS_LOCK, _KEY_LOCKS, _POB_DAEMONS
    old_daemons = list(_POB_DAEMONS.values())
    _DAEMONS_LOCK = threading.Lock()
    _KEY_LOCKS = {}
    _POB_DAEMONS = {}
    for daemon in old_daemons:
        # owner_pid belongs to the parent process, so this closes inherited fds without killing it.
        _close_daemon(daemon, graceful=False)


def _shutdown_all_daemons() -> None:
    with _DAEMONS_LOCK:
        daemons = list(_POB_DAEMONS.values())
        _POB_DAEMONS.clear()
    for daemon in daemons:
        _close_daemon(daemon, graceful=True)


atexit.register(_shutdown_all_daemons)
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_daemons_after_fork)


def _wait_daemon_exit_rc(daemon: _PobDaemon) -> int | None:
    rc = daemon.proc.poll()
    if rc is None:
        try:
            rc = daemon.proc.wait(timeout=0.5)
        except (OSError, subprocess.TimeoutExpired):
            rc = daemon.proc.poll()
    return rc


def _start_daemon(
    key: tuple[str, str],
    pob_src: Path,
    luajit_path: Path,
    env: dict[str, str],
    scratch_root: Path,
) -> _PobDaemon:
    with tempfile.TemporaryDirectory(prefix="pob-ehp-daemon-", dir=str(scratch_root)) as boot_dir_str:
        runner_path = Path(boot_dir_str) / "daemon_runner.lua"
        runner_path.write_text(_LUA_DAEMON_RUNNER, encoding="utf-8")

        try:
            proc = subprocess.Popen(
                [str(luajit_path), str(runner_path)],
                cwd=str(pob_src),
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except OSError as exc:
            raise Pob2DependencyError(f"Failed to launch luajit ({luajit_path}): {exc}") from exc

        daemon = _PobDaemon(
            key=key,
            owner_pid=os.getpid(),
            proc=proc,
        )
        stderr_thread = threading.Thread(
            target=_drain_stderr_worker,
            args=(daemon,),
            name="pob-ehp-daemon-stderr",
            daemon=True,
        )
        daemon.stderr_thread = stderr_thread
        stderr_thread.start()

        deadline = time.monotonic() + _SUBPROCESS_TIMEOUT_SECONDS
        while True:
            try:
                line = _read_line_with_timeout(daemon, deadline)
            except _DaemonTimeoutError as exc:
                _close_daemon(daemon, graceful=False)
                raise Pob2DependencyError(
                    f"Headless PoB2 EHP evaluation timed out after {_SUBPROCESS_TIMEOUT_SECONDS}s (daemon boot)"
                ) from exc

            if line is None:
                rc = _wait_daemon_exit_rc(daemon)
                stderr_tail = _read_stderr_tail(daemon)
                stdout_tail = daemon.stdout_tail.decode("utf-8", errors="replace").strip()
                _close_daemon(daemon, graceful=False)
                hint = (
                    " (check LUA_CPATH for lua-utf8.so)"
                    if ("lua-utf8" in stderr_tail or "lua-utf8" in stdout_tail)
                    else ""
                )
                raise Pob2DependencyError(
                    f"Headless PoB2 daemon exited during boot (rc={rc}){hint}.\n"
                    f"STDERR: {stderr_tail}\nSTDOUT: {stdout_tail}"
                )

            if line == _DAEMON_READY_BYTES:
                daemon.stdout_tail.clear()
                return daemon
            if line:
                _append_tail(daemon.stdout_tail, line + b"\n")


def _send_daemon_request(
    pob_src: Path,
    luajit_path: Path,
    env: dict[str, str],
    scratch_root: Path,
    manifest: list[dict[str, str]],
    out_path: Path,
    *,
    timeout_seconds: float,
    timeout_message: str,
    fail_prefix: str,
) -> dict[str, Any]:
    key = (str(pob_src), str(luajit_path))
    key_lock = _get_key_lock(key)
    req_bytes = (json.dumps({"items": manifest, "outPath": str(out_path)}, ensure_ascii=True) + "\n").encode("ascii")

    with key_lock:
        for attempt in range(2):
            daemon = _POB_DAEMONS.get(key)
            if daemon is not None and (
                daemon.closed or daemon.owner_pid != os.getpid() or daemon.proc.poll() is not None
            ):
                _POB_DAEMONS.pop(key, None)
                _close_daemon(daemon, graceful=False)
                daemon = None

            if daemon is None:
                daemon = _start_daemon(key, pob_src, luajit_path, env, scratch_root)
                _POB_DAEMONS[key] = daemon

            stderr_start = _stderr_pos(daemon)
            daemon.stdout_tail.clear()

            try:
                out_path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass

            write_failed = False
            stdin = daemon.proc.stdin
            if stdin is None:
                write_failed = True
            else:
                try:
                    _write_all(stdin, req_bytes)
                except OSError:
                    write_failed = True

            if write_failed:
                rc = _wait_daemon_exit_rc(daemon)
                stderr_tail = _read_stderr_tail(daemon, stderr_start)
                _POB_DAEMONS.pop(key, None)
                _close_daemon(daemon, graceful=False)
                if attempt == 0:
                    continue
                hint = " (check LUA_CPATH for lua-utf8.so)" if "lua-utf8" in stderr_tail else ""
                raise Pob2DependencyError(f"{fail_prefix} (rc={rc}){hint}.\nSTDERR: {stderr_tail}\nSTDOUT: ")

            deadline = time.monotonic() + timeout_seconds
            resp_json_bytes: bytes | None = None
            eof_hit = False

            while True:
                try:
                    line = _read_line_with_timeout(daemon, deadline)
                except _DaemonTimeoutError as exc:
                    _POB_DAEMONS.pop(key, None)
                    _close_daemon(daemon, graceful=False)
                    raise Pob2DependencyError(timeout_message) from exc

                if line is None:
                    eof_hit = True
                    break
                if line.startswith(_DAEMON_RESP_PREFIX_BYTES):
                    resp_json_bytes = line[len(_DAEMON_RESP_PREFIX_BYTES) :]
                    break
                if line:
                    _append_tail(daemon.stdout_tail, line + b"\n")

            if eof_hit or resp_json_bytes is None:
                rc = _wait_daemon_exit_rc(daemon)
                stderr_tail = _read_stderr_tail(daemon, stderr_start)
                stdout_tail = daemon.stdout_tail.decode("utf-8", errors="replace").strip()
                _POB_DAEMONS.pop(key, None)
                _close_daemon(daemon, graceful=False)
                if attempt == 0:
                    continue
                hint = (
                    " (check LUA_CPATH for lua-utf8.so)"
                    if ("lua-utf8" in stderr_tail or "lua-utf8" in stdout_tail)
                    else ""
                )
                raise Pob2DependencyError(
                    f"{fail_prefix} (rc={rc}){hint}.\nSTDERR: {stderr_tail}\nSTDOUT: {stdout_tail}"
                )

            try:
                ack = json.loads(resp_json_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                stderr_tail = _read_stderr_tail(daemon, stderr_start)
                stdout_tail = daemon.stdout_tail.decode("utf-8", errors="replace").strip()
                _POB_DAEMONS.pop(key, None)
                _close_daemon(daemon, graceful=False)
                if attempt == 0:
                    continue
                raise Pob2DependencyError(
                    f"{fail_prefix}: malformed daemon response JSON ({exc}).\n"
                    f"STDERR: {stderr_tail}\nSTDOUT: {stdout_tail}"
                ) from exc

            if not isinstance(ack, dict) or ack.get("ok") is not True:
                err_msg = ack.get("error", "unknown daemon error") if isinstance(ack, dict) else repr(ack)
                stderr_tail = _read_stderr_tail(daemon, stderr_start)
                stdout_tail = daemon.stdout_tail.decode("utf-8", errors="replace").strip()
                hint = (
                    " (check LUA_CPATH for lua-utf8.so)"
                    if ("lua-utf8" in stderr_tail or "lua-utf8" in str(err_msg))
                    else ""
                )
                raise Pob2DependencyError(
                    f"{fail_prefix}{hint}.\nSTDERR: {stderr_tail}\nSTDOUT: {stdout_tail or err_msg}"
                )

            if not out_path.is_file():
                stderr_tail = _read_stderr_tail(daemon, stderr_start)
                stdout_tail = daemon.stdout_tail.decode("utf-8", errors="replace").strip()
                raise Pob2DependencyError(
                    f"{fail_prefix}: daemon acked ok but output JSON is missing.\n"
                    f"STDERR: {stderr_tail}\nSTDOUT: {stdout_tail}"
                )

            try:
                decoded = json.loads(out_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                stderr_tail = _read_stderr_tail(daemon, stderr_start)
                stdout_tail = daemon.stdout_tail.decode("utf-8", errors="replace").strip()
                raise Pob2DependencyError(
                    f"{fail_prefix}.\nJSON_ERR: {exc}\nSTDERR: {stderr_tail}\nSTDOUT: {stdout_tail}"
                ) from exc

            if not isinstance(decoded, dict) or decoded.get("ok") is not True:
                stderr_tail = _read_stderr_tail(daemon, stderr_start)
                stdout_tail = daemon.stdout_tail.decode("utf-8", errors="replace").strip()
                raise Pob2DependencyError(f"{fail_prefix}.\nSTDERR: {stderr_tail}\nSTDOUT: {stdout_tail}")

            return decoded

        raise Pob2DependencyError(f"{fail_prefix}: exhausted daemon retries")


def measure_pob_ehp_batch(
    items: Sequence[tuple[str, int | None, bool]],
    *,
    include_early_mid: bool = False,
) -> list[dict[str, dict[str, Any]]]:
    """Measure multiple XML packs in a single persistent LuaJIT process.

    Each element of ``items`` is ``(xml_text, expected_weapon_set, allow_partial_pack)``.
    Loads ``HeadlessWrapper.lua`` once and isolates every pack with ``newBuild()`` and
    ``resetAllConfigPlaceholders()``, matching ``measure_pob_ehp_detailed`` bit-for-bit.
    """
    if not items:
        return []
    if measure_pob_ehp_detailed is not _ORIG_MEASURE_POB_EHP_DETAILED:
        extra_kw = {"include_early_mid": include_early_mid} if include_early_mid else {}
        return [
            measure_pob_ehp_detailed(
                xml_text,
                expected_weapon_set=expected_ws,
                allow_partial_pack=allow_partial,
                **extra_kw,
            )
            for xml_text, expected_ws, allow_partial in items
        ]

    plans: list[_PackPlan | None] = []
    non_empty_indices: list[int] = []
    for idx, (xml_text, _expected_ws, allow_partial) in enumerate(items):
        plan = _parse_and_validate_xml(xml_text, allow_partial_pack=allow_partial, include_early_mid=include_early_mid)
        plans.append(plan)
        if plan.stages:
            non_empty_indices.append(idx)

    outputs: list[dict[str, dict[str, Any]]] = [{} for _ in items]
    if not non_empty_indices:
        return outputs

    pob_src, luajit_path = _resolve_pob2_runtime()
    scratch_root = _resolve_scratch_root()
    env = _build_lua_env(pob_src)

    with tempfile.TemporaryDirectory(prefix="pob-ehp-batch-", dir=str(scratch_root)) as run_dir_str:
        run_dir = Path(run_dir_str)
        manifest: list[dict[str, str]] = []
        for pos, idx in enumerate(non_empty_indices):
            xml_text, expected_ws, _allow_partial = items[idx]
            plan = plans[idx]
            assert plan is not None
            xml_path = run_dir / f"build_{pos}.xml"
            spec_path = run_dir / f"plan_{pos}.json"
            xml_path.write_text(xml_text, encoding="utf-8")
            spec_path.write_text(json.dumps(_build_plan_payload(plan, expected_ws)), encoding="utf-8")
            manifest.append({"xmlPath": str(xml_path), "specPath": str(spec_path)})

        out_path = run_dir / "result.json"
        timeout_s = _SUBPROCESS_TIMEOUT_SECONDS * max(1, len(non_empty_indices))

        if _daemon_disabled():
            manifest_path = run_dir / "manifest.json"
            runner_path = run_dir / "batch_runner.lua"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            runner_path.write_text(_LUA_BATCH_RUNNER, encoding="utf-8")

            try:
                proc = subprocess.run(
                    [str(luajit_path), str(runner_path), str(manifest_path), str(out_path)],
                    cwd=str(pob_src),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise Pob2DependencyError(
                    f"Headless PoB2 batch EHP evaluation timed out for {len(non_empty_indices)} packs"
                ) from exc
            except OSError as exc:
                raise Pob2DependencyError(f"Failed to launch luajit ({luajit_path}): {exc}") from exc

            payload: dict[str, Any] | None = None
            json_err: str | None = None
            if out_path.is_file():
                try:
                    decoded = json.loads(out_path.read_text(encoding="utf-8"))
                    if isinstance(decoded, dict):
                        payload = decoded
                except json.JSONDecodeError as exc:
                    json_err = str(exc)
                    payload = None

            if proc.returncode != 0 or payload is None or payload.get("ok") is not True:
                stderr_tail = (proc.stderr or "")[-2000:].strip()
                stdout_tail = (proc.stdout or "")[-2000:].strip()
                hint = ""
                if "lua-utf8" in stderr_tail or "lua-utf8" in stdout_tail:
                    hint = " (check LUA_CPATH for lua-utf8.so)"
                detail = (
                    f"JSON_ERR: {json_err}\nSTDERR: {stderr_tail}\nSTDOUT: {stdout_tail}"
                    if json_err
                    else f"STDERR: {stderr_tail}\nSTDOUT: {stdout_tail}"
                )
                raise Pob2DependencyError(
                    f"Headless PoB2 batch evaluation failed (rc={proc.returncode}){hint}.\n{detail}"
                )
        else:
            payload = _send_daemon_request(
                pob_src,
                luajit_path,
                env,
                scratch_root,
                manifest,
                out_path,
                timeout_seconds=timeout_s,
                timeout_message=f"Headless PoB2 batch EHP evaluation timed out for {len(non_empty_indices)} packs",
                fail_prefix="Headless PoB2 batch evaluation failed",
            )

        raw_results = payload.get("results")
        if not isinstance(raw_results, list) or len(raw_results) != len(non_empty_indices):
            raise Pob2DependencyError("Headless PoB2 batch runner returned malformed results list")

        for pos, idx in enumerate(non_empty_indices):
            entry = raw_results[pos]
            if not isinstance(entry, dict):
                raise Pob2DependencyError(f"Headless PoB2 batch runner malformed entry at index {idx}")
            if entry.get("ok") is not True:
                if entry.get("kind") == "validation":
                    raise ValueError(f"PoB2 validation rejected build XML: {entry.get('error', 'unknown error')}")
                raise Pob2DependencyError(f"Headless PoB2 batch item {idx} failed: {entry.get('error', 'unknown')}")
            plan = plans[idx]
            assert plan is not None
            _, expected_ws, _ = items[idx]
            outputs[idx] = _decode_detailed_stages(plan, entry.get("stages"), expected_ws)

    return outputs


def measure_pob_ehp_detailed(
    xml_text: str,
    *,
    expected_weapon_set: int | None = None,
    allow_partial_pack: bool = False,
    include_early_mid: bool = False,
) -> dict[str, dict[str, Any]]:
    """Measure unrounded PoB2 v0.26.0 ``TotalEHP`` + resolved ``weaponSet`` per target stage."""
    plan = _parse_and_validate_xml(xml_text, allow_partial_pack=allow_partial_pack, include_early_mid=include_early_mid)
    if not plan.stages:
        return {}
    pob_src, luajit_path = _resolve_pob2_runtime()
    scratch_root = _resolve_scratch_root()
    env = _build_lua_env(pob_src)

    plan_payload = _build_plan_payload(plan, expected_weapon_set)

    with tempfile.TemporaryDirectory(prefix="pob-ehp-", dir=str(scratch_root)) as run_dir_str:
        run_dir = Path(run_dir_str)
        xml_path = run_dir / "build.xml"
        spec_path = run_dir / "plan.json"
        runner_path = run_dir / "runner.lua"
        out_path = run_dir / "result.json"

        # Write the original XML verbatim (no ET.tostring round-trip) so literal multiline
        # quest reward attributes (`\n\t`) are preserved for PoB2's runtime/lua/xml.lua.
        xml_path.write_text(xml_text, encoding="utf-8")
        spec_path.write_text(json.dumps(plan_payload), encoding="utf-8")

        if not _daemon_disabled():
            payload = _send_daemon_request(
                pob_src,
                luajit_path,
                env,
                scratch_root,
                [{"xmlPath": str(xml_path), "specPath": str(spec_path)}],
                out_path,
                timeout_seconds=_SUBPROCESS_TIMEOUT_SECONDS,
                timeout_message=f"Headless PoB2 EHP evaluation timed out after {_SUBPROCESS_TIMEOUT_SECONDS}s",
                fail_prefix="Headless PoB2 evaluation failed",
            )
            raw_results = payload.get("results")
            if not isinstance(raw_results, list) or len(raw_results) != 1 or not isinstance(raw_results[0], dict):
                raise Pob2DependencyError("Headless PoB2 runner returned malformed results list")
            entry = raw_results[0]
            if entry.get("ok") is not True:
                if entry.get("kind") == "validation":
                    raise ValueError(f"PoB2 validation rejected build XML: {entry.get('error', 'unknown error')}")
                err_msg = str(entry.get("error", "unknown"))
                hint = " (check LUA_CPATH for lua-utf8.so)" if "lua-utf8" in err_msg else ""
                raise Pob2DependencyError(f"Headless PoB2 evaluation failed{hint}.\n{err_msg}")
            return _decode_detailed_stages(plan, entry.get("stages"), expected_weapon_set)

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
        json_err: str | None = None
        if out_path.is_file():
            try:
                decoded = json.loads(out_path.read_text(encoding="utf-8"))
                if isinstance(decoded, dict):
                    payload = decoded
            except json.JSONDecodeError as exc:
                json_err = str(exc)
                payload = None

        if payload is not None and payload.get("ok") is False and payload.get("kind") == "validation":
            raise ValueError(f"PoB2 validation rejected build XML: {payload.get('error', 'unknown error')}")

        if proc.returncode != 0 or payload is None or payload.get("ok") is not True:
            stderr_tail = (proc.stderr or "")[-2000:].strip()
            stdout_tail = (proc.stdout or "")[-2000:].strip()
            hint = ""
            if "lua-utf8" in stderr_tail or "lua-utf8" in stdout_tail:
                hint = " (check LUA_CPATH for lua-utf8.so)"
            detail = (
                f"JSON_ERR: {json_err}\nSTDERR: {stderr_tail}\nSTDOUT: {stdout_tail}"
                if json_err
                else f"STDERR: {stderr_tail}\nSTDOUT: {stdout_tail}"
            )
            raise Pob2DependencyError(f"Headless PoB2 evaluation failed (rc={proc.returncode}){hint}.\n{detail}")

        return _decode_detailed_stages(plan, payload.get("stages"), expected_weapon_set)


_ORIG_MEASURE_POB_EHP_DETAILED = measure_pob_ehp_detailed


def measure_pob_ehp(
    xml_text: str,
    *,
    expected_weapon_set: int | None = None,
    allow_partial_pack: bool = False,
    include_early_mid: bool = False,
) -> dict[str, float]:
    """Measure unrounded PoB2 v0.26.0 ``TotalEHP`` for target stages (default: ``late`` and ``chase``)."""
    detailed = measure_pob_ehp_detailed(
        xml_text,
        expected_weapon_set=expected_weapon_set,
        allow_partial_pack=allow_partial_pack,
        include_early_mid=include_early_mid,
    )
    return {tier: float(info["total_ehp"]) for tier, info in detailed.items()}


def assert_pob_ehp(
    xml_text: str,
    *,
    expected_weapon_set: int | None = None,
    allow_partial_pack: bool = False,
    include_early_mid: bool = False,
) -> dict[str, float]:
    """Measure unrounded PoB2 ``TotalEHP`` for target stages and raise ``ValueError`` if floors fail."""
    if expected_weapon_set is None and not allow_partial_pack and not include_early_mid:
        ehp = measure_pob_ehp(xml_text)
    else:
        ehp = measure_pob_ehp(
            xml_text,
            expected_weapon_set=expected_weapon_set,
            allow_partial_pack=allow_partial_pack,
            include_early_mid=include_early_mid,
        )

    def _floor_desc(t: str) -> str:
        op = ">" if t in POB_EHP_STRICT_TIERS else ">="
        return f"{op} {POB_EHP_FLOORS[t]:g}"

    failures: list[str] = []
    req_tiers = (
        tuple(ehp)
        if allow_partial_pack
        else (("early", "mid", "late", "chase") if include_early_mid else ("late", "chase"))
    )
    tiers_to_check = tuple((t, _floor_desc(t)) for t in req_tiers)
    for tier, req_desc in tiers_to_check:
        if tier not in ehp:
            failures.append(f"{tier}: missing measured TotalEHP (required {req_desc})")
            continue
        val = ehp[tier]
        if not meets_ehp_floor(tier, val):
            failures.append(f"{tier}: TotalEHP={val!r} failed required floor ({req_desc}, unrounded)")

    if failures:
        raise ValueError("PoB2 TotalEHP floor check failed under default Average luck Pinnacle: " + "; ".join(failures))
    return ehp


_LUA_COMBAT_PROBE_RUNNER = r"""
local xmlPath = arg[1]
local cfgPath = arg[2]
local outPath = arg[3]

if not xmlPath or not cfgPath or not outPath then
    io.stderr:write("Usage: luajit combat_probe.lua <xml_path> <cfg_json> <out_json>\n")
    os.exit(1)
end

dofile("HeadlessWrapper.lua")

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

local function failProbe(msg)
    writeJson(outPath, { ok = false, error = tostring(msg) })
    os.exit(2)
end

local function numOrZero(v)
    if type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge then
        return v
    end
    return 0
end

local xmlText = readFile(xmlPath)
local cfg = dkjson.decode(readFile(cfgPath))
if type(cfg) ~= "table" then
    failProbe("Invalid probe configuration JSON")
end

loadBuildFromXML(xmlText, "PobCombatProbe")
if __mainObject__.promptMsg then
    failProbe("PoB2 failed to load XML: " .. tostring(__mainObject__.promptMsg))
end
if not build or not build.calcsTab then
    failProbe("PoB2 build failed to initialize calcsTab")
end

-- Optionally switch stage before applying read-only diagnostic combat toggles.
local stageIndex = tonumber(cfg.stageIndex)
if stageIndex and build.treeTab and build.treeTab.specList and build.treeTab.specList[stageIndex] then
    build.treeTab:SetActiveSpec(stageIndex, true)
    local itemSetId = build.itemsTab.itemSetOrderList and build.itemsTab.itemSetOrderList[stageIndex]
    local skillSetId = build.skillsTab.skillSetOrderList and build.skillsTab.skillSetOrderList[stageIndex]
    local configSetId = build.configTab and build.configTab.configSetOrderList and build.configTab.configSetOrderList[stageIndex]
    if itemSetId then build.itemsTab:SetActiveItemSet(itemSetId, true) end
    if skillSetId then build.skillsTab:SetActiveSkillSet(skillSetId, true) end
    if configSetId then build.configTab:SetActiveConfigSet(configSetId, true) end
    local specTitle = build.treeTab.specList[stageIndex].title
    local lv = specTitle and tonumber(specTitle:match("Lv%s*(%d+)"))
    if lv then
        build.characterLevel = lv
        build.characterLevelAutoMode = false
        if build.controls and build.controls.characterLevel then
            build.controls.characterLevel:SetText(tostring(lv))
        end
    end
end

-- Apply ONLY verified build-generated PoB2 v0.26.0 ConfigOptions.lua inputs.
local input = build.configTab.input
local applied = {}
local rage = tonumber(cfg.rage) or 0
if rage > 0 then
    input.multiplierRage = rage
    applied.multiplierRage = rage
end
local frenzy = tonumber(cfg.frenzy) or 0
if frenzy > 0 then
    input.useFrenzyCharges = true
    input.overrideFrenzyCharges = frenzy
    applied.useFrenzyCharges = true
    applied.overrideFrenzyCharges = frenzy
end
local power = tonumber(cfg.power) or 0
if power > 0 then
    input.usePowerCharges = true
    input.overridePowerCharges = power
    applied.usePowerCharges = true
    applied.overridePowerCharges = power
end
if cfg.surrounded == true then
    input.conditionSurrounded = true
    applied.conditionSurrounded = true
end
local shockEffect = tonumber(cfg.shockEffect) or 0
if shockEffect > 0 then
    input.conditionEnemyShocked = true
    input.conditionShockEffect = shockEffect
    applied.conditionEnemyShocked = true
    applied.conditionShockEffect = shockEffect
end
local witherStacks = tonumber(cfg.witherStacks) or 0
if witherStacks > 0 then
    input.multiplierWitheredStackCount = witherStacks
    applied.multiplierWitheredStackCount = witherStacks
end

build.configTab:UpdateControls()
build.configTab:BuildModList()
build.buildFlag = true
runCallback("OnFrame")

local env = build.calcsTab.mainEnv
local out = build.calcsTab.mainOutput
if not env or not out then
    failProbe("PoB2 mainEnv/mainOutput missing after OnFrame")
end

local requestedSet = {}
local hasFilter = false
if type(cfg.activeSkillNames) == "table" then
    for _, nm in ipairs(cfg.activeSkillNames) do
        if type(nm) == "string" and nm:match("%S") then
            requestedSet[nm:lower()] = true
            hasFilter = true
        end
    end
end

local function skillDisplayName(sk)
    local ae = sk and sk.activeEffect
    local ge = ae and ae.grantedEffect
    if ge and type(ge.name) == "string" and ge.name ~= "" then
        return ge.name
    end
    local sg = sk and sk.socketGroup
    if sg and type(sg.label) == "string" and sg.label ~= "" then
        return sg.label
    end
    return "Unknown"
end

local function hasEmptyBaseFlags(sk)
    local ae = sk and sk.activeEffect
    local ge = ae and ae.grantedEffect
    if not ge or type(ge.statSets) ~= "table" then
        return false
    end
    local idx = (ae.statSet and ae.statSet.index) or 1
    local ss = ge.statSets[idx] or ge.statSets[1]
    if not ss or type(ss.baseFlags) ~= "table" then
        return true
    end
    return next(ss.baseFlags) == nil
end

local function inspectSupports(sk)
    local appliedSupports = {}
    local appliedMap = {}
    if sk and type(sk.effectList) == "table" then
        for i = 2, #sk.effectList do
            local eff = sk.effectList[i]
            local ge = eff and eff.grantedEffect
            local nm = ge and ge.name
            if nm then
                appliedSupports[#appliedSupports + 1] = nm
                appliedMap[nm] = true
            end
        end
    end
    local droppedSupports = {}
    local sg = sk and sk.socketGroup
    if sg and type(sg.gemList) == "table" then
        for _, gem in ipairs(sg.gemList) do
            local gd = gem and gem.gemData
            local ge = (gem and gem.grantedEffect) or (gd and gd.grantedEffect)
            if gem and gem.enabled ~= false and ge and ge.support then
                local nm = ge.name or gem.nameSpec
                if nm and not appliedMap[nm] then
                    droppedSupports[#droppedSupports + 1] = nm
                end
            end
        end
    end
    return appliedSupports, droppedSupports
end

local function findSkillSlotIndices(targetSk)
    local targetSg = targetSk and targetSk.socketGroup
    if not targetSg or not build.skillsTab or type(build.skillsTab.socketGroupList) ~= "table" then
        return nil, nil
    end
    local sgIdx = nil
    for i, sg in ipairs(build.skillsTab.socketGroupList) do
        if sg == targetSg then
            sgIdx = i
            break
        end
    end
    if not sgIdx then
        return nil, nil
    end
    local targetName = skillDisplayName(targetSk)
    local targetId = targetSk.activeEffect and targetSk.activeEffect.grantedEffect and targetSk.activeEffect.grantedEffect.id
    local dsIdx = 1
    if type(targetSg.displaySkillList) == "table" then
        for j, dsk in ipairs(targetSg.displaySkillList) do
            local dId = dsk.activeEffect and dsk.activeEffect.grantedEffect and dsk.activeEffect.grantedEffect.id
            if (targetId and dId == targetId) or skillDisplayName(dsk) == targetName then
                dsIdx = j
                break
            end
        end
    end
    return sgIdx, dsIdx
end

local mainSocketGroupRef = nil

local function measureSkillRecord(sk, isMain)
    local name = skillDisplayName(sk)
    local sg = sk and sk.socketGroup
    local sgLabel = (sg and sg.label) or ""
    local outSk = out
    local skForInspect = sk
    if not isMain then
        local sgIdx, dsIdx = findSkillSlotIndices(sk)
        if sgIdx then
            local prevMainSg = build.mainSocketGroup
            local prevMainAs = sg.mainActiveSkill
            local prevAsCalcs = sg.mainActiveSkillCalcs
            build.mainSocketGroup = sgIdx
            sg.mainActiveSkill = dsIdx
            sg.mainActiveSkillCalcs = dsIdx
            build.buildFlag = true
            runCallback("OnFrame")
            if build.calcsTab and build.calcsTab.mainOutput then
                outSk = build.calcsTab.mainOutput
            end
            if build.calcsTab and build.calcsTab.mainEnv and build.calcsTab.mainEnv.player and build.calcsTab.mainEnv.player.mainSkill then
                skForInspect = build.calcsTab.mainEnv.player.mainSkill
            end
            build.mainSocketGroup = prevMainSg
            sg.mainActiveSkill = prevMainAs
            sg.mainActiveSkillCalcs = prevAsCalcs
        elseif build.calcsTab and build.calcsTab.calcs and type(build.calcsTab.calcs.buildActiveSkill) == "function" then
            local res = build.calcsTab.calcs.buildActiveSkill(env, "MAIN", sk)
            if res and res.Env and res.Env.player and res.Env.player.output then
                outSk = res.Env.player.output
            end
        end
    end
    local emptyFlags = hasEmptyBaseFlags(skForInspect)
    local appliedSups, droppedSups = inspectSupports(skForInspect)
    local combDps = numOrZero(outSk.CombinedDPS)
    local totalDps = numOrZero(outSk.TotalDPS)
    local avgDmg = numOrZero(outSk.AverageDamage)
    local speed = numOrZero(outSk.Speed)
    local dps = combDps > 0 and combDps or totalDps
    if dps <= 0 and avgDmg > 0 and speed > 0 then
        dps = avgDmg * speed
    end
    return {
        name = name,
        socketGroupLabel = sgLabel,
        isMain = isMain == true,
        isSubSkill = (not isMain) and (mainSocketGroupRef ~= nil and sk.socketGroup == mainSocketGroupRef) or false,
        dps = dps,
        combinedDPS = combDps,
        totalDPS = totalDps,
        averageDamage = avgDmg,
        speed = speed,
        emptyBaseFlags = emptyFlags,
        appliedSupports = appliedSups,
        droppedSupports = droppedSups,
    }
end

local mainSk = env.player and env.player.mainSkill
mainSocketGroupRef = mainSk and mainSk.socketGroup or nil
local mainRec = mainSk and measureSkillRecord(mainSk, true) or nil

local skills = {}
local subSkills = {}
local emptyBaseFlagsSkills = {}
local droppedBySkill = {}
local seenEmpty = {}

local activeList = (env.player and env.player.activeSkillList) or {}
local targets = {}
for _, sk in ipairs(activeList) do
    local isMain = (sk == mainSk)
    local name = skillDisplayName(sk)
    local sg = sk and sk.socketGroup
    local sgLabel = (sg and sg.label) or ""
    local sameGroup = (mainSocketGroupRef ~= nil and sg == mainSocketGroupRef) or false
    local matchesFilter = requestedSet[name:lower()] or requestedSet[sgLabel:lower()]
    if isMain or sameGroup or matchesFilter or (not hasFilter) then
        targets[#targets + 1] = { sk = sk, isMain = isMain, isSub = (not isMain) and (sameGroup or matchesFilter) }
    end
end

for _, item in ipairs(targets) do
    local rec = item.isMain and mainRec or measureSkillRecord(item.sk, false)
    if rec then
        skills[#skills + 1] = rec
        if item.isSub then
            subSkills[#subSkills + 1] = rec
        end
        if rec.emptyBaseFlags and not seenEmpty[rec.name] then
            seenEmpty[rec.name] = true
            emptyBaseFlagsSkills[#emptyBaseFlagsSkills + 1] = rec.name
        end
        if #rec.droppedSupports > 0 then
            droppedBySkill[rec.name] = rec.droppedSupports
        end
    end
end

writeJson(outPath, {
    ok = true,
    configApplied = applied,
    weaponSet = tonumber(env.weaponSet) or 1,
    totalEHP = numOrZero(out.TotalEHP),
    mainSkill = mainRec,
    skills = skills,
    subSkills = subSkills,
    emptyBaseFlagsSkills = emptyBaseFlagsSkills,
    droppedSupportsBySkill = droppedBySkill,
})
"""
