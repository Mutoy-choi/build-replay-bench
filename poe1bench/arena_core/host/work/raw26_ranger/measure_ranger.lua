local json = require("dkjson")
assert(PROBE_SOURCE_COMMIT == "a41fec6c20f822a658ae5df1273e8c69d5969bac", "Unexpected PoB commit")
dofile("HeadlessWrapper.lua")

local function recalc()
    build.buildFlag = true
    runCallback("OnFrame")
    assert(not launch.promptMsg, tostring(launch.promptMsg))
end

local file = assert(io.open(PROBE_OUTPUT_DIR .. "/build.xml","rb"))
local source = file:read("*a")
file:close()
loadBuildFromXML(source, "Ranger direct Ice Shot")
recalc()

local spec, env = build.spec, build.calcsTab.mainEnv
local main = env.player.mainSkill
local group = build.skillsTab.socketGroupList[build.mainSocketGroup]
local out = build.calcsTab.mainOutput
local ordinary_points, ascendancy_points, secondary_points = spec:CountAllocNodes()
local r = {
    class = spec.curClassName, ascendancy = spec.curAscendClassName, level = build.characterLevel,
    tree = spec.treeVersion, points = {ordinary_points,ascendancy_points,secondary_points}, allocated = {}, masteries = {},
    jewels = {}, items = {}, supports = {}, socket_gems = {}, direct_flags = {}, main_slot = group.slot,
    main_skill = main.activeEffect.grantedEffect.id, part = main.skillPart or 1,
    boss = build.configTab.input.enemyIsBoss, enemy_level = env.enemyLevel,
    distance = build.configTab.input.projectileDistance,
    stats = {}, extra_effects = {}, enabled_flasks = {}, max_level_req = 0,
    eb = not not env.player.modDB:Flag(nil, "EnergyShieldProtectsMana"), input = {}
}
for _,k in ipairs({"usePowerCharges","overridePowerCharges","useFrenzyCharges","overrideFrenzyCharges",
                   "useEnduranceCharges","overrideEnduranceCharges","overrideInspirationCharges"}) do
    r.input[k] = build.configTab.input[k]
end
for _,k in ipairs({"attack","hit","projectile","mine","trap","totem","triggered","minion","brand","disable"}) do
    r.direct_flags[k] = not not main.skillFlags[k]
end
local keys = [[LifeUnreserved EnergyShield FireResist ColdResist LightningResist ChaosResist
    SpellSuppressionChance EffectiveSpellSuppressionChance PhysicalMaximumHitTaken
    TotalDPS HitChance Speed ManaUnreserved ManaCost LifeCost ESCost ManaRegen ManaDegen
    LifeRegen LifeDegen EnergyShieldRegen EnergyShieldDegen ManaLeechRate ManaLeechInstant
    ManaLeechInstanceRate ManaLeechDuration ManaLeechPerHit MaxManaLeechRate ManaOnHit
    Str Dex Int ReqStr ReqDex ReqInt ManaPerSecondCost ManaPercentCost]]
for k in keys:gmatch("%S+") do r.stats[k] = out[k] end
-- PoB writes ReqX only when something requires X, but always writes ReqXString. 0 there means "measured, none needed".
for _,attr in ipairs({"Str","Dex","Int"}) do
    if out["Req"..attr] == nil and out["Req"..attr.."String"] == 0 then r.stats["Req"..attr] = 0 end
end
if os.getenv("POE_ARENA_RULESET") == "g1" then
    if os.getenv("POE_RANGER_SELECTOR_PROBE") == "1" then
        -- Preserve native absence separately from the historical part fallback.
        r.native_selector = {
            part = main.skillPart == nil and json.null or main.skillPart,
            name = main.skillPartName == nil and json.null or main.skillPartName,
            has_parts = main.activeEffect.grantedEffect.parts ~= nil,
        }
        -- An empty fixed jewel map must remain an object for the inventory check.
        setmetatable(r.jewels, { __jsontype = "object" })
    end
    for _,key in ipairs({"LifePercentCost", "SoulCost", "RageCost", "ManaPercentPerSecondCost",
                         "LifePercentPerSecondCost", "ESPercentPerSecondCost"}) do
        r.stats[key] = out[key]
    end
end
if env.player.modDB:Flag(nil,"UnaffectedByManaRegen") then r.stats.ManaRegen = 0 end
for _,v in ipairs(env.requirementsTable or {}) do
    local l = (v.sourceGem and v.sourceGem.reqLevel)
        or (v.sourceItem and v.sourceItem.requirements and v.sourceItem.requirements.level) or 0
    r.max_level_req = math.max(r.max_level_req,l)
end
for _,effect in ipairs(main.effectList) do
    local name = effect.grantedEffect.name
    r.extra_effects[#r.extra_effects + 1] = {name=name,id=effect.grantedEffect.id,level=effect.level}
end
for i,g in ipairs(group.gemList) do
    local data = g.gemData
    local granted = data and data.grantedEffect
    local present = false
    for _,e in ipairs(main.effectList) do if e.srcInstance == g then present = true end end
    r.socket_gems[i] = {name=g.nameSpec, color=granted and granted.color, enabled=not not g.enabled,
                        id=granted and granted.id, support=not not (granted and granted.support),
                        applied=present, level=g.level, quality=g.quality, pos=i,
                        is_main=main.activeEffect.srcInstance==g}
    if r.native_selector and r.socket_gems[i].is_main and data then
        r.socket_gems[i].game_id = data.gameId
        r.socket_gems[i].variant_id = data.variantId
    end
    if granted and granted.support then
        r.supports[#r.supports+1] = {name=g.nameSpec,applied=present}
    end
end
for _,slot in pairs(build.itemsTab.slots) do
    local item = build.itemsTab.items[slot.selItemId]
    if item and not slot.nodeId then
        r.items[slot.slotName] = item.raw
        if slot.slotName:match("^Flask ") and slot.active then
            r.enabled_flasks[#r.enabled_flasks+1] = slot.slotName
        end
    end
end
for id,itemId in pairs(spec.jewels) do
    if itemId>0 then
        r.jewels[tostring(id)]={id=itemId,raw=build.itemsTab.items[itemId].raw,active=not not spec.allocNodes[id]}
    end
end
for id,node in pairs(spec.allocNodes) do
    if node.type~="ClassStart" and node.type~="AscendClassStart" then r.allocated[#r.allocated+1]=id end
end
table.sort(r.allocated)
for id,effect in pairs(spec.masterySelections) do r.masteries[tostring(id)]=effect end

-- Read the expensive flask action on the same character. Only recovery enters the budget.
-- Neither DPS nor defensive floors receive any credit from activating it.
local slot = build.itemsTab.slots["Flask 5"]
local flask = build.itemsTab.items[slot.selItemId]
if flask and flask.baseName=="Divine Mana Flask" then
    slot.active = true
    build.itemsTab.activeItemSet["Flask 5"].active = true
    if slot.controls and slot.controls.activate then slot.controls.activate.state=true end
    recalc()
    local db = build.calcsTab.mainEnv.player.modDB
    local fo = build.calcsTab.mainOutput
    local recovery = 0
    for _,v in ipairs(db:Tabulate("BASE",nil,"ManaRecovery")) do
        if v.mod.source == flask.name then recovery = recovery + v.value end
    end
    local fd = flask.flaskData
    local duration = fd.duration * (1 + db:Sum("INC",nil,"FlaskDuration")/100)
        / (1+db:Sum("INC",nil,"FlaskRecoveryRate")/100)
        / (1+db:Sum("INC",nil,"FlaskManaRecoveryRate")/100) / db:More(nil,"FlaskManaRecoveryRate")
    r.flask = {rate=recovery*(fo.ManaRecoveryRateMod or 1),duration=duration,
        charges=fd.chargesMax, per_use=math.floor(fd.chargesUsed*(1+db:Sum("INC",nil,"FlaskChargesUsed")/100)),
        enduring=not not fd.manaEffectNotRemoved}
end
local f = assert(io.open(PROBE_OUTPUT_DIR.."/measurement.json","wb"))
f:write(assert(json.encode(r)))
f:close()
