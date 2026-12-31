"""Read-only, matched-config PoB2 comparisons of complete single-loadout XML exports."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sebbuild_poe2.core import paths, pob_ehp

_DAGGER_SKILLS = {"Shadow Assault", "Blade of Night", "Whirling Blades"}

_RUN = """
local arg = {arg[1],arg[2],arg[3],arg[4],arg[5]}
dofile("HeadlessWrapper.lua")
local json = require("dkjson")
local f = assert(io.open(arg[1], "rb"))
loadBuildFromXML(f:read("*a"), "Benchmark")
f:close()
assert(not __mainObject__.promptMsg, tostring(__mainObject__.promptMsg))
build.configTab:BuildModList()
build.buildFlag = true
runCallback("OnFrame")
local env, out = build.calcsTab.mainEnv, build.calcsTab.mainOutput
local skill = env.player.mainSkill
assert(skill.activeEffect.grantedEffect.name == arg[3], "unexpected skill")
assert(skill.socketGroup == build.skillsTab.socketGroupList[tonumber(arg[4])], "unexpected group")
assert(env.weaponSet == tonumber(arg[5]), "unexpected weapon set")
if arg[3] == "Shadow Assault" or arg[3] == "Blade of Night" or arg[3] == "Whirling Blades" then
    assert(env.player.weaponData1.type == "Dagger", "expected a dagger in the active main hand")
end
assert(env.configInput.enemyIsBoss == "Pinnacle" and env.configInput.resistancePenalty == -60)
assert((env.configInput.EHPUnluckyWorstOf or 1) == 1)
local missing = {}
for slot, data in pairs(build.itemsTab.activeItemSet) do
    local item = type(data) == "table" and build.itemsTab.items[data.selItemId]
    if item then
        for _, field in ipairs({"explicitModLines","implicitModLines","enchantModLines","runeModLines"}) do
            for _, mod in ipairs(item[field] or {}) do
                if (mod.extra and mod.extra ~= "") or (mod.modList and #mod.modList == 0) then
                    table.insert(missing, slot .. ": " .. tostring(mod.line))
                end
            end
        end
    end
end
table.sort(missing)
local result = { AverageDamage=out.AverageDamage, Speed=out.Speed, AreaOfEffectMod=out.AreaOfEffectMod,
    AreaOfEffectRadiusMetres=out.AreaOfEffectRadiusMetres, level=build.characterLevel, weaponSet=env.weaponSet, possibleUnparsedMods=missing,
    TotalDPS=out.TotalDPS, TotalEHP=out.TotalEHP, SpiritUnreserved=out.SpiritUnreserved,
    minAttributeMargin=math.min(out.Str-out.ReqStr, out.Dex-out.ReqDex, out.Int-out.ReqInt) }
if arg[3] == "Cyclone" then
    result.walkSpeedPct = (out.MovementSpeedMod - 1) * 100
    if out.MovementSpeedWhileUsingSkill then
        result.spinSpeedPct = (out.MovementSpeedWhileUsingSkill - 1) * 100
    end
    -- CalcOffence.lua calcAreaOfEffect and CalcTools.lua mods. No base radius assumed.
    local list, cfg = skill.skillModList, skill.skillCfg
    result.areaIncreasedPct = list:Sum("INC", cfg, "AreaOfEffect", "AreaOfEffectPrimary")
    result.areaMoreMultiplier = list:More(cfg, "AreaOfEffect", "AreaOfEffectPrimary")
end
if arg[3] == "Shadow Assault" then
    local group = skill.socketGroup
    group.mainActiveSkill = 2
    build.buildFlag = true
    runCallback("OnFrame")
    local dash = build.calcsTab.mainEnv.player.mainSkill
    if dash.socketGroup == group and dash.activeEffect.grantedEffect.name == "Shade Dash" then
        result.shadeDashAverageDamage = build.calcsTab.mainOutput.AverageDamage
    end
end
local dest = assert(io.open(arg[2], "wb"))
dest:write(json.encode(result))
dest:close()
"""


def _read(path: Path) -> ET.Element:
    text = path.read_text(encoding="utf-8")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("Unsupported XML declarations")
    return ET.fromstring(text.replace("\n\t", "&#10;&#9;"))


def _prepare(root: ET.Element, skill: str, config: ET.Element, stage: int | None):
    # Only local packs have known aligned stage ordering. Reject ambiguous external inputs.
    for tag, child, active in (
        ("Tree", "Spec", "activeSpec"),
        ("Items", "ItemSet", "activeItemSet"),
        ("Skills", "SkillSet", "activeSkillSet"),
    ):
        parent = root.find(tag)
        if parent is None:
            raise ValueError(f"Missing required XML section <{tag}>")
        entries = parent.findall(child)
        if len(entries) != (10 if stage else 1):
            raise ValueError(f"Unexpected {child} count. Supply a single-loadout public XML.")
        selected = entries[stage - 1 if stage else 0]
        for entry in entries:
            if entry is not selected:
                parent.remove(entry)
        parent.set(active, "1")
        if child != "Spec":
            selected.set("id", "1")
    build = root.find("Build")
    if build is None:
        raise ValueError("Missing required XML section <Build>")
    if stage:
        build.set("level", str({9: 95, 10: 98}[stage]))
    for child in list(build):
        build.remove(child)
    for child in list(root):
        if child.tag not in {"Build", "Items", "Skills", "Tree"}:
            root.remove(child)
    root.append(copy.deepcopy(config))
    groups = root.findall("Skills/SkillSet/Skill")
    matches = [
        (i, s)
        for i, s in enumerate(groups, 1)
        if s.get("enabled") != "false" and any(g.get("nameSpec") == skill for g in s.findall("Gem"))
    ]
    if len(matches) != 1:
        raise ValueError(f"Expected one enabled {skill} group, found {len(matches)}")
    index, group = matches[0]
    group.set("mainActiveSkill", "1")
    build.attrib.pop("mainSkillIndex", None)
    build.set("mainSocketGroup", str(index))
    build.set("characterLevelAutoMode", "false")
    items = root.find("Items/ItemSet")
    raw_ws = items.get("weaponSet", "2" if items.get("useSecondWeaponSet") == "true" else "1")
    try:
        weapon = int(raw_ws)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid weaponSet value {raw_ws!r}") from exc
    if weapon not in (1, 2, 3):
        raise ValueError(f"Invalid weaponSet {weapon}; expected 1, 2, or 3")
    if stage and skill in ("Cyclone", "Eviscerate", "Infernal Step", "Rending Dash", "Worldcutter", *_DAGGER_SKILLS):
        # Resolve dynamically from the skill's exported XML weapon-set flags:
        # Early/Mid Cyclone is BOTH (prefer Set I mapping); Late/Chase Cyclone is Set II only (prevents Combo wipes);
        # Eviscerate / Infernal Step / Rending Dash are Set I only;
        # Monk WS-split stages bind Whirling Blades / Blade of Night to Set I and Shadow Assault to Set II.
        if group.get("set1") == "true":
            weapon = 1
        elif group.get("set2") == "true":
            weapon = 2
        elif group.get("set3") == "true":
            weapon = 3
    ids = {entry.get("id") for entry in root.findall("Items/Item")} - {None, "0"}
    suffix = {1: "", 2: " Swap", 3: " Set 3"}

    def equipped(number, hand):
        slot = items.find(f"Slot[@name='Weapon {hand}{suffix[number]}']")
        return slot is not None and slot.get("itemId") in ids

    # Ladder exports can open on a utility set with the attack disabled.
    # Preserve an enabled selection and never guess between multiple alternatives.
    if not stage and group.get(f"set{weapon}") == "false":
        choices = [n for n in suffix if group.get(f"set{n}") == "true" and equipped(n, 1)]
        if len(choices) != 1:
            raise ValueError(f"No unambiguous enabled weapon set for {skill}")
        weapon = choices[0]
    if stage:
        for hand in (1, 2) if skill in _DAGGER_SKILLS else (1,):
            if not equipped(weapon, hand):
                raise ValueError(f"{skill} has no equipped Weapon {hand}{suffix[weapon]} at stage {stage}")
    if group.get(f"set{weapon}") == "false":
        raise ValueError("Skill disabled on selected weapon set")
    for section in (items, root.find("Items")):
        section.set("weaponSet", str(weapon))
        section.set("useSecondWeaponSet", str(weapon == 2).lower())
    from sebbuild_poe2.core import campaign_choices as _cc

    xml_s = _cc.restore_pob2_quest_multiline_entities(ET.tostring(root, encoding="unicode"))
    return xml_s.encode("utf-8"), index, weapon


def compare(skill: str, tier: str, public: list[Path]) -> dict:
    own = (
        paths.CHAYULA_POB_DIR / "chayula_dagger_1.0.xml"
        if skill in _DAGGER_SKILLS
        else paths.MAA_POB_DIR / "maa_sword_1.0.xml"
    )
    config = _read(own).find("Config")
    settings = config.find("ConfigSet")
    for node in list(settings):
        if node.get("name") == "enemyIsBoss":
            settings.remove(node)
    ET.SubElement(settings, "Input", name="enemyIsBoss", string="Pinnacle")
    src, luajit = pob_ehp.resolve_pob2_runtime()

    def measure(job):
        path, stage = job
        xml, idx, weapon = _prepare(_read(path), skill, config, stage)
        with tempfile.TemporaryDirectory(dir=pob_ehp.resolve_scratch_root()) as folder:
            script, source, result = [Path(folder) / n for n in ("run.lua", "build.xml", "out.json")]
            script.write_text(_RUN)
            source.write_bytes(xml)
            try:
                proc = subprocess.run(
                    [luajit, script, source, result, skill, str(idx), str(weapon)],
                    cwd=src,
                    env=pob_ehp.build_lua_env(src),
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(f"{path.name} timed out during PoB2 replay after 90s") from exc
            if proc.returncode or not result.exists():
                raise RuntimeError(f"{path.name} failed PoB2 replay: {(proc.stderr or proc.stdout)[-1000:]}")
            try:
                row = json.loads(result.read_text())
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"{path.name} produced invalid JSON from PoB2 replay: {exc}") from exc
            for key in ("TotalDPS", "TotalEHP", "minAttributeMargin", "SpiritUnreserved"):
                if key not in row or row[key] is None:
                    raise ValueError(f"Missing metric {key!r} for {path.name}")
            if not all(math.isfinite(row[key]) and row[key] > 0 for key in ("TotalDPS", "TotalEHP")):
                raise ValueError(f"Invalid measurements for {path.name}")
            row["requirementsMet"] = row["minAttributeMargin"] >= 0 and row["SpiritUnreserved"] >= 0
            if skill == "Worldcutter":
                row.pop("TotalDPS")
            return dict(row, source=path.name, normalized_sha256=hashlib.sha256(xml).hexdigest())

    with ThreadPoolExecutor(max_workers=4) as pool:
        local, *others = pool.map(measure, [(own, {"late": 9, "chase": 10}[tier]), *((path, None) for path in public)])
    return {
        "skill": skill,
        "tier": tier,
        "configuration": "Pinnacle, Average luck, local quest settings, original levels",
        "published": local,
        "references": others,
    }
