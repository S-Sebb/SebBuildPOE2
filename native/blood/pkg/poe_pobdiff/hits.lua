-- luajit hits.lua BUILD_XML STAGE OUT_JSON CONFIG_JSON SKILL...
-- PoB2's damage of one skill, step by step. Run from PoB2's src folder.
-- HITS_WITHOUT=id,id also gives the damage without each of these passives, their paths kept.
-- HITS_ITEMS=FILE also gives it with other items worn: [{"key","slot","text"}], no text for an
-- empty slot. "twin" says that the second weapon set holds the same weapon.
-- CONFIG_JSON holds PoB2 configuration inputs, for example {"conditionEnemyBlinded":true}.
local xmlPath, stage, outPath, config = arg[1], tonumber(arg[2]), arg[3], arg[4]
local names = {}
for i = 5, #arg do names[#names + 1] = arg[i] end
arg = {}
dofile("HeadlessWrapper.lua")
local json = require("dkjson")
local f = assert(io.open(xmlPath, "rb"))
local text = f:read("*a")
f:close()
newBuild()
loadBuildFromXML(text, "hits")
build.treeTab:SetActiveSpec(stage, true)
build.itemsTab:SetActiveItemSet(stage, true)
build.skillsTab:SetActiveSkillSet(stage, true)
build.configTab:SetActiveConfigSet(stage, false, true)
local title = build.treeTab.specList[stage].title or ""
build.characterLevel = tonumber(title:match("Lv(%d+)")) or build.characterLevel
build.characterLevelAutoMode = false
for k, v in pairs(json.decode(config)) do
    if k == "customMods" then
        -- Modifier text, as typed into the Configuration tab.
        table.insert(build.configTab.configSets[build.configTab.activeConfigSetId].customModsList, { title = "hits", enabled = true, text = v })
    else
        build.configTab.input[k] = v
    end
end
build.configTab:BuildModList()

local function flat(t)
    local r = {}
    for k, v in pairs(t or {}) do
        if type(k) == "string" and (type(v) == "number" and v == v and math.abs(v) < 1e300 or type(v) == "boolean") then r[k] = v end
    end
    return r
end
local TYPES = { "Physical", "Lightning", "Cold", "Fire", "Chaos" }
local function rows(list, kind, cfg, ...)
    local r = {}
    for _, name in ipairs({ ... }) do
        for _, e in ipairs(list:Tabulate(kind, cfg, name)) do
            if type(e.value) == "number" then r[#r + 1] = { name = name, value = e.value, source = e.mod.source } end
        end
    end
    return r
end
local without = {}
for id in (os.getenv("HITS_WITHOUT") or ""):gmatch("%d+") do without[#without + 1] = tonumber(id) end
local worn = {}
if os.getenv("HITS_ITEMS") then
    local h = assert(io.open(os.getenv("HITS_ITEMS"), "rb"))
    worn = json.decode(h:read("*a"))
    h:close()
    for _, w in ipairs(worn) do
        if w.text then
            w.item = new("Item"):Item(w.text)
            w.item:BuildModList()
        end
    end
end
local function calculate()
    build.buildFlag = true
    runCallback("OnFrame")
    build.buildFlag = true
    runCallback("OnFrame")
    return build.calcsTab.mainEnv
end
-- Keywords.txt, Weapon Sets: "Persistent Skills that are active in specific Weapon Sets".
-- PoB2 0.28 keeps the buffs of every set at once. Turn off those that are not in `set`.
local function rest(set)
    local off = {}
    for _, group in ipairs(build.skillsTab.socketGroupList) do
        local effect = group.gemList[1] and group.gemList[1].gemData and group.gemList[1].gemData.grantedEffect
        if group.enabled and group["set" .. set] == false and effect and effect.skillTypes and effect.skillTypes[SkillType.Persistent] then
            group.enabled = false
            off[#off + 1] = group
        end
    end
    return off
end
local result = {}
local function dump(name, flags)
    local env = calculate()
    local off = rest(env.weaponSet)
    if #off > 0 then env = calculate() end
    local s, out = env.player.mainSkill, env.player.output
    local cfg = s.skillCfg
    local hand = s.weapon1Cfg or cfg
    local list = s.skillModList
    local r = {
        skill = s.activeEffect.grantedEffect.name, level = s.activeEffect.level, quality = s.activeEffect.quality,
        weaponSet = env.weaponSet, output = flat(out), main = flat(out.MainHand), off = flat(out.OffHand),
        enemy = {}, mods = {}, supports = {},
    }
    for _, e in ipairs(s.effectList) do r.supports[#r.supports + 1] = e.grantedEffect.name end
    local damage = { "Damage" }
    for _, t in ipairs(TYPES) do damage[#damage + 1] = t .. "Damage" end
    damage[#damage + 1] = "ElementalDamage"
    r.mods.incDamage = rows(list, "INC", hand, unpack(damage))
    r.mods.moreDamage = rows(list, "MORE", hand, unpack(damage))
    r.mods.baseMulti = rows(list, "BASE", hand, "DamageGainAsPhysical", "DamageGainAsFire", "DamageGainAsCold", "DamageGainAsLightning", "DamageGainAsChaos",
        "ElementalDamageGainAsFire", "PhysicalDamageGainAsFire", "PhysicalDamageGainAsCold", "PhysicalDamageGainAsLightning", "PhysicalDamageGainAsChaos",
        "PhysicalDamageConvertToFire", "PhysicalDamageConvertToCold", "PhysicalDamageConvertToLightning", "SkillPhysicalDamageConvertToLightning")
    r.mods.speedInc = rows(list, "INC", hand, "Speed")
    r.mods.speedMore = rows(list, "MORE", hand, "Speed")
    r.mods.critInc = rows(list, "INC", hand, "CritChance")
    r.mods.critMore = rows(list, "MORE", hand, "CritChance")
    r.mods.critBase = rows(list, "BASE", hand, "CritChance")
    r.mods.critBonus = rows(list, "BASE", hand, "CritMultiplier")
    r.mods.critBonusInc = rows(list, "INC", hand, "CritMultiplier")
    r.mods.critBonusMore = rows(list, "MORE", hand, "CritMultiplier")
    r.mods.added = rows(list, "BASE", hand, "PhysicalMin", "PhysicalMax", "LightningMin", "LightningMax", "ColdMin", "ColdMax", "FireMin", "FireMax", "ChaosMin", "ChaosMax")
    r.mods.levels = rows(list, "BASE", cfg, "SupportedGemProperty", "GemProperty")
    local enemy = env.enemyDB
    for _, t in ipairs({ "Damage", "PhysicalDamage", "ElementalDamage" }) do
        r.mods["taken" .. t] = rows(enemy, "INC", hand, t .. "Taken")
    end
    r.enemy = flat(env.enemy.output)
    r.enemyArmour = enemy:Sum("BASE", nil, "Armour")
    r.conditions = flat(env.modDB.conditions)
    r.multipliers = flat(env.modDB.multipliers)
    r.without = {}
    if #without + #worn > 0 then
        local calc = build.calcsTab:GetMiscCalculator(build)
        for _, id in ipairs(without) do
            local node = build.spec.allocNodes[id]
            if node then
                local o = calc({ removeNodes = { [node] = true } }, false)
                r.without[tostring(id)] = { output = flat(o), main = flat(o.MainHand), off = flat(o.OffHand) }
            end
        end
        -- The linked supports, one at a time, as "support:NAME".
        for _, gem in ipairs(os.getenv("HITS_ITEMS") and build.skillsTab.socketGroupList[build.mainSocketGroup].gemList or {}) do
            if gem.enabled and gem.gemData and gem.gemData.grantedEffect.support then
                gem.enabled = false
                local o = build.calcsTab:GetMiscCalculator(build)({}, false)
                gem.enabled = true
                r.without["support:" .. gem.nameSpec] = { output = flat(o), main = flat(o.MainHand), off = flat(o.OffHand) }
            end
        end
        for _, w in ipairs(worn) do
            local slot = w.slot
            if w.twin and env.weaponSet == 2 then slot = slot .. " Swap" end
            local o = calc({ repSlotName = slot, repItem = w.item }, false)
            r.without[w.key] = { output = flat(o), main = flat(o.MainHand), off = flat(o.OffHand) }
        end
    end
    r.resting = {}
    for _, group in ipairs(off) do
        group.enabled = true
        r.resting[#r.resting + 1] = group.gemList[1].nameSpec
    end
    r.bothHit = s.skillData.doubleHitsWhenDualWielding or false
    result[#result + 1] = r
end
for _, name in ipairs(names) do
    local found
    for i, g in ipairs(build.skillsTab.socketGroupList) do
        for k, gem in ipairs(g.gemList) do
            if not found and gem.nameSpec == name and gem.gemData and not gem.gemData.grantedEffect.support then found = i end
        end
    end
    if found then
        build.mainSocketGroup = found
        local effect = build.skillsTab.socketGroupList[found]
        local sets = effect.gemList[1].gemData.grantedEffect.statSets or {}
        for set = 1, math.max(1, #sets) do
            effect.mainActiveSkill = 1
            effect.gemList[1].statSet = effect.gemList[1].statSet or {}
            effect.gemList[1].statSet[effect.gemList[1].gemData.grantedEffect.id] = set
            dump(name)
            result[#result].statSet = set
            result[#result].statSetLabel = sets[set] and sets[set].label
        end
    else
        result[#result + 1] = { skill = name, missing = true }
    end
end
local o = assert(io.open(outPath, "wb"))
o:write(json.encode(result))
o:close()
