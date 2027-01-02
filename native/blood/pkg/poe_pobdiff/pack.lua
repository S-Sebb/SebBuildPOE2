-- luajit pack.lua BUILD_XML OUT_JSON
-- What PoB2 makes of every stage of an exported pack: items with the modifiers it understood,
-- Runes, gems, passives, configuration and results. Run from PoB2's src folder.
local xmlPath, outPath = arg[1], arg[2]
arg = {}
dofile("HeadlessWrapper.lua")
local json = require("dkjson")
local f = assert(io.open(xmlPath, "rb"))
local text = f:read("*a")
f:close()
newBuild()
loadBuildFromXML(text, "pack")

local function plain(t)
    local r = {}
    for k, v in pairs(t or {}) do
        if type(k) == "string" and (type(v) == "number" and v == v and math.abs(v) < 1e300 or type(v) == "boolean" or type(v) == "string") then r[k] = v end
    end
    return r
end
local LISTS = { "enchantModLines", "runeModLines", "classRequirementModLines", "implicitModLines", "explicitModLines" }
local function item(it)
    local r = { name = it.title or it.name, base = it.baseName, rarity = it.rarity, quality = it.quality,
        corrupted = it.corrupted or false, sockets = it.itemSocketCount, runes = it.runes, lines = {} }
    for _, list in ipairs(LISTS) do
        for _, m in ipairs(it[list] or {}) do
            r.lines[#r.lines + 1] = { list = list, line = m.line, extra = m.extra, bonded = m.bonded, tags = m.modTags, mods = #(m.modList or {}) }
        end
    end
    return r
end

local result = {}
for stage = 1, #build.treeTab.specList do
    build.treeTab:SetActiveSpec(stage, true)
    build.itemsTab:SetActiveItemSet(stage, true)
    build.skillsTab:SetActiveSkillSet(stage, true)
    build.configTab:SetActiveConfigSet(stage, false, true)
    local spec = build.spec
    build.characterLevel = tonumber((spec.title or ""):match("Lv(%d+)")) or build.characterLevel
    build.characterLevelAutoMode = false
    build.configTab:BuildModList()
    for _ = 1, 2 do
        build.buildFlag = true
        runCallback("OnFrame")
    end
    local env = build.calcsTab.mainEnv
    local r = { title = spec.title, level = build.characterLevel, class = spec.curClassName, ascendancy = spec.curAscendClassName,
        weaponSet = env.weaponSet, items = {}, groups = {}, nodes = {}, config = plain(build.configTab.input),
        output = plain(env.player.output), multipliers = plain(env.itemModDB.multipliers),
        main = env.player.mainSkill and env.player.mainSkill.activeEffect.grantedEffect.name }
    for name, slot in pairs(build.itemsTab.slots) do
        local it = build.itemsTab.items[slot.selItemId]
        if it then r.items[name] = item(it) end
    end
    for id, itemId in pairs(spec.jewels) do
        local it = build.itemsTab.items[itemId]
        if it and spec.allocNodes[id] then r.items["Jewel " .. id] = item(it) end
    end
    for _, g in ipairs(build.skillsTab.socketGroupList) do
        local group = { enabled = g.enabled, set1 = g.set1, set2 = g.set2, slot = g.slot, source = g.source, gems = {} }
        for _, gem in ipairs(g.gemList) do
            group.gems[#group.gems + 1] = { name = gem.nameSpec, level = gem.level, quality = gem.quality, enabled = gem.enabled,
                known = gem.gemData ~= nil or gem.grantedEffect ~= nil, support = gem.gemData and gem.gemData.grantedEffect.support or false, err = gem.errMsg }
        end
        r.groups[#r.groups + 1] = group
    end
    for id, node in pairs(spec.allocNodes) do
        r.nodes[tostring(id)] = { name = node.dn, type = node.type, set = node.allocMode, ascendancy = node.ascendancyName, stats = node.sd, free = node.isFreeAllocate }
    end
    local unread = {}
    for id, node in pairs(spec.allocNodes) do
        for i, line in ipairs(node.sd or {}) do
            local m = node.mods and node.mods[i]
            if m and (m.extra or not m.list) then unread[#unread + 1] = { id = id, name = node.dn, line = line, extra = m.extra } end
        end
    end
    r.unreadPassives = unread
    r.warnings = {}
    for k, v in pairs(env.itemWarnings or {}) do r.warnings[k] = plain(v) end
    result[stage] = r
end
local o = assert(io.open(outPath, "wb"))
o:write(json.encode(result))
o:close()
