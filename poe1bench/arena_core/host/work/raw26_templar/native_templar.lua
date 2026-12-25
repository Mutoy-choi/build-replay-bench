local json = require("dkjson")
dofile("HeadlessWrapper.lua")
local function calc()
    build.buildFlag = true
    runCallback("OnFrame")
    assert(not launch.promptMsg, tostring(launch.promptMsg))
end
local input = assert(io.open(PROBE_OUTPUT_DIR .. "/build.xml", "rb"))
loadBuildFromXML(input:read("*a"), "3.30 Holy Flame Totem")
input:close()
calc()
local env = build.calcsTab.mainEnv
local skill = env.player.mainSkill
local group = build.skillsTab.socketGroupList[build.mainSocketGroup]
local spec = build.spec
local limit = build.calcsTab.mainOutput.ActiveTotemLimit or 0
local paid, asc, blood = spec:CountAllocNodes()
local result = {
  commit=PROBE_SOURCE_COMMIT, skill=skill.activeEffect.grantedEffect.id, part=skill.skillPart or 1,
  base_class=spec.curClassName, ascendancy=spec.curAscendClassName, level=build.characterLevel,
  tree_version=spec.treeVersion, points={paid,asc,blood}, boss=build.configTab.input.enemyIsBoss,
  enemy_level=env.enemyLevel, actor=skill.skillFlags.totem and not skill.skillFlags.mine
       and not skill.skillFlags.trap and not skill.skillFlags.triggered and not skill.skillFlags.disable,
  supports={}, disabled_supports={}, eb=not not env.player.modDB:Flag(nil,"EnergyShieldProtectsMana"),
  batch=1, limit=limit, states={}, level_req=0, allocated={}, masteries={}, jewels={}, equipment={},
  socket_gems={}, physical_supports={}
}
for id,n in pairs(spec.allocNodes) do
    if n.type~="ClassStart" and n.type~="AscendClassStart" then table.insert(result.allocated,id) end
end
table.sort(result.allocated)
for id,effect in pairs(spec.masterySelections) do result.masteries[tostring(id)]=effect end
for id,item in pairs(spec.jewels) do
    if item>0 then result.jewels[tostring(id)]={id=item,raw=build.itemsTab.items[item].raw,
                                               active=not not spec.allocNodes[id]} end
end
for _,slot in pairs(build.itemsTab.slots) do
    local item=build.itemsTab.items[slot.selItemId]
    if item and not slot.nodeId then result.equipment[slot.slotName]=item.raw end
end
for _,req in ipairs(env.requirementsTable or {}) do
  result.level_req=math.max(result.level_req,(req.sourceGem and req.sourceGem.reqLevel)
      or (req.sourceItem and req.sourceItem.requirements and req.sourceItem.requirements.level) or 0)
end
for _,eff in ipairs(skill.effectList) do
    if eff.grantedEffect.support then
        table.insert(result.supports,eff.grantedEffect.name)
        if eff.grantedEffect.id=="SupportMultipleTotems" then result.batch=2 end
    end
end
for i,gem in ipairs(group.gemList) do
    local granted=gem.gemData and gem.gemData.grantedEffect
    local applied=false
    for _,eff in ipairs(skill.effectList) do if eff.srcInstance==gem then applied=true end end
    result.socket_gems[i]={name=gem.nameSpec,color=granted and granted.color,enabled=not not gem.enabled,
            level=gem.level,quality=gem.quality,support=not not (granted and granted.support),applied=applied,pos=i}
    if gem.enabled and granted and granted.support then
        result.physical_supports[#result.physical_supports+1]={name=gem.nameSpec,applied=applied}
        if not applied then table.insert(result.disabled_supports,gem.nameSpec) end
    end
end
local fields=[[LifeUnreserved EnergyShield FireResist ColdResist LightningResist ChaosResist
PhysicalMaximumHitTaken SpellSuppressionChance EffectiveSpellSuppressionChance ManaUnreserved
LifeRegenRecovery ManaRegenRecovery EnergyShieldRegenRecovery LifeDegen ManaDegen EnergyShieldDegen
ManaCost LifeCost ESCost TotemPlacementTime TotemDuration ActiveTotemLimit TotemsSummoned TotalDPS
Str Dex Int ReqStr ReqDex ReqInt]]
assert(limit < 30,"unexpected totem limit")
for n=0,limit do
    build.configTab.input.TotemsSummoned=n>0 and n or nil
    build.configTab:BuildModList()
    if n==0 then
        build.configTab.modList:NewMod("TotemsSummoned","OVERRIDE",0,"Config",{type="Condition",var="Combat"})
    end
    calc()
    local o=build.calcsTab.mainOutput
    local state={}
    for k in fields:gmatch("%S+") do state[k]=o[k] end
    state.SpellSuppressionChance=o.SpellSuppressionChance or 0
    state.EffectiveSpellSuppressionChance=o.EffectiveSpellSuppressionChance or 0
    assert(o.TotemsSummoned==n,"incorrect native totem count")
    result.states[n+1]=state
end
local fout=assert(io.open(PROBE_OUTPUT_DIR.."/native.json","wb"))
fout:write(assert(json.encode(result)))
fout:close()
