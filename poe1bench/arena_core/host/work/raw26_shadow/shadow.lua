local json=require("dkjson")
dofile("HeadlessWrapper.lua")
local f=assert(io.open(PROBE_OUTPUT_DIR.."/scenario.xml","rb"))
loadBuildFromXML(f:read("*a"),"Frozen Standard Spark mines");f:close()
local function calc()
  build.buildFlag=true;runCallback("OnFrame");assert(not launch.promptMsg,tostring(launch.promptMsg))
end
calc()
local main=build.calcsTab.mainEnv.player.mainSkill
local g1 = os.getenv("POE_ARENA_RULESET") == "g1"
local lifeRules = g1 and os.getenv("POE_ARENA_SHADOW_LIFE") == "1"
local function row()
 local env,out=build.calcsTab.mainEnv,build.calcsTab.mainOutput
 local db=env.player.modDB
 local flask=build.itemsTab.items[build.itemsTab.slots["Flask 2"].selItemId]
 local flaskBase=0
 for _,r in ipairs(db:Tabulate("BASE",nil,"ManaRecovery")) do if r.mod.source==flask.name then flaskBase=flaskBase+r.value end end
 return {mines=env.player.mainSkill.activeMineCount or 0,unreserved_mana=out.ManaUnreserved,
   unreserved_life=out.LifeUnreserved,energy_shield=out.EnergyShield,mana_cost=out.ManaCost or 0,
   mana_regen=db:Flag(nil,"UnaffectedByManaRegen") and 0 or (out.ManaRegen or 0), mana_degen=out.ManaDegen or 0,
   flask_recovery=flaskBase*(out.ManaRecoveryRateMod or 1), action_rate=out.MineLayingSpeed,
   life_cost=out.LifeCost or 0, es_cost=out.ESCost or 0}
end
local out=build.calcsTab.mainOutput
local r={stats={},action_kind="mine",action_rate=out.MineLayingSpeed,native_mines={rows={}},native_no_flask={rows={}}}
for _,k in ipairs({"Str","Dex","Int","ReqStr","ReqDex","ReqInt","Life","LifeUnreserved","EnergyShield","FireResist","ColdResist","LightningResist","ChaosResist","FireResistTotal","ColdResistTotal","LightningResistTotal","FireResistMax","ColdResistMax","LightningResistMax","MissingFireResist","MissingColdResist","MissingLightningResist","SpellSuppressionChance","EffectiveSpellSuppressionChance","PhysicalMaximumHitTaken","CombinedDPS","MineThrowCount","ActiveMineLimit","Mana","ManaReserved","ManaUnreserved","ManaCost","ManaRegen"}) do r.stats[k]=out[k] end
for _,k in ipairs({"TotalDPS","LifeCost","ESCost","LifeDegen","LifeRegen","ManaPerSecondCost"}) do r.stats[k]=out[k] end
local spec=build.spec
r.allocated={};r.jewels={};r.equipment={};r.sockets={};r.supports={};r.masteries={}
r.points={spec:CountAllocNodes()};r.level=build.characterLevel;r.class=spec.curClassName;r.asc=spec.curAscendClassName
r.skill=main.activeEffect.grantedEffect.id;r.is_mine=not not main.skillFlags.mine
r.skill_part=main.skillPart;r.skill_disabled=not not main.skillFlags.disable
for id,node in pairs(spec.allocNodes) do
 if node.type~="ClassStart" and node.type~="AscendClassStart" then table.insert(r.allocated,id) end
 if node.type=="Mastery" and spec.masterySelections[id] then r.masteries[tostring(id)]=spec.masterySelections[id] end
end
table.sort(r.allocated)
for id,itemId in pairs(spec.jewels) do
 if itemId>0 then r.jewels[tostring(id)]={id=itemId,raw=build.itemsTab.items[itemId].raw,active=not not spec.allocNodes[id]} end
end
for _,s in pairs(build.itemsTab.slots) do
 local item=build.itemsTab.items[s.selItemId]
 if item and not s.nodeId then r.equipment[s.slotName]=item.raw end
end
local group=build.skillsTab.socketGroupList[build.mainSocketGroup]
for pos,g in ipairs(group.gemList) do
 local effect=g.gemData and g.gemData.grantedEffect
 if g.enabled and effect then
  local color=({[1]="R",[2]="G",[3]="B",[4]="W"})[effect.color]
  table.insert(r.sockets,{name=g.nameSpec,color=color,level=g.level,quality=g.quality,enabled=g.enabled,pos=pos})
  if effect.support then
   local applied=false
   for _,e in ipairs(main.effectList) do if e.srcInstance==g and e.grantedEffect.support then applied=true end end
   table.insert(r.supports,{name=g.nameSpec,applied=applied})
  end
 end
end
r.max_level_req=0
for _,item in ipairs(build.calcsTab.mainEnv.requirementsTable or {}) do
 local v=(item.sourceGem and item.sourceGem.reqLevel) or (item.sourceItem and item.sourceItem.requirements and item.sourceItem.requirements.level) or 0
 r.max_level_req=math.max(r.max_level_req,v)
end
r.boss=build.configTab.input.enemyIsBoss;r.enemy_level=build.calcsTab.mainEnv.enemyLevel
local function save()
 local h=assert(io.open(PROBE_OUTPUT_DIR.."/native.json","wb"));h:write(assert(json.encode(r)));h:close()
end
if not r.is_mine or r.skill~="SparkAltX" or r.skill_part~=1 or r.skill_disabled then save();return end
local sum,known=0,true
for _,entry in ipairs(main.skillModList:Tabulate("BASE",main.skillCfg,"MineThrowCount")) do
 local source=entry.mod.source
 sum=sum+entry.value
 if (source~="Base" and source~="Skill:SupportMinefield") or entry.value~=math.floor(entry.value) then known=false end
end
if known and sum==out.MineThrowCount and sum>=1 and not build.calcsTab.mainEnv.modDB:Override(nil,"MineThrowCount") then
 r.stats.MineMaximumThrowCount=sum
end
-- The pinned Swift gem has three rolls that add one, two or three mines. GGG's
-- introduction documents up to six extras. Use seven only when the base mine and
-- this applied support are the complete set of count sources in the native state.
local function standalone_swift_maximum()
 local env, output = build.calcsTab.mainEnv, build.calcsTab.mainOutput
 local skill = env.player.mainSkill
 local mods, cfg = skill.skillModList, skill.skillCfg
 if env.modDB:Override(nil,"MineThrowCount") or mods:Override(cfg,"MineThrowCount")
   or #mods:Tabulate("INC",cfg,"MineThrowCount") > 0 or #mods:Tabulate("MORE",cfg,"MineThrowCount") > 0 then
  return nil
 end
 local applied = 0
 for _, effect in ipairs(skill.effectList) do
  if effect.grantedEffect.id == "SupportSwiftAssembly" then applied = applied + 1 end
 end
 if applied ~= 1 then return nil end
 local base, swift, total = 0, 0, 0
 for _, entry in ipairs(mods:Tabulate("BASE",cfg,"MineThrowCount")) do
  local source, value = entry.mod.source, entry.value
  if source == "Base" and value == 1 then
   base = base + 1
  elseif source == "Skill:SupportSwiftAssembly" and value > 0 and value < 1 then
   swift = swift + 1
  else
   return nil
  end
  total = total + value
 end
 if base == 1 and swift == 3 and math.abs(total-output.MineThrowCount) < 1e-12
   and output.ActiveMineLimit >= 7 then
  return 7
 end
 return nil
end

local swiftMaximum
if g1 then
 local activeFlasks = 0
 for _, itemSlot in pairs(build.itemsTab.slots) do
  if itemSlot.slotName and itemSlot.slotName:match("^Flask ") and itemSlot.active then
   activeFlasks = activeFlasks + 1
  end
 end
 r.score_state = {active_mines=main.activeMineCount or 0, active_flasks=activeFlasks}
 if not r.stats.MineMaximumThrowCount then
  swiftMaximum = standalone_swift_maximum()
 end
end
local charges=build.calcsTab.mainEnv.player.modDB
r.eldritch_battery=not not charges:Flag(nil,"EnergyShieldProtectsMana")
r.aura_conditions={}
for _,key in ipairs({"AffectedByGrace","AffectedByClarity","AffectedBySummonSkitterbots","AffectedByWrath","AffectedByVaalClarity","AffectedByVaalGrace"}) do
 r.aura_conditions[key]=not not (charges.conditions[key] or charges:Flag(nil,"Condition:"..key))
end
r.auras={}
for _,sk in ipairs(build.calcsTab.mainEnv.player.activeSkillList) do
  r.auras[#r.auras+1]={skill=sk.activeEffect.grantedEffect.id,disabled=not not sk.skillFlags.disable}
end
local gem=main.activeEffect.srcInstance
local slot=build.itemsTab.slots["Flask 2"]
local maximum = r.stats.MineMaximumThrowCount or swiftMaximum or 0
local stableSwiftMaximum = swiftMaximum
if not g1 or (slot and build.itemsTab.items[slot.selItemId]) then
 for _,state in ipairs({false,true}) do
  slot.active=state;build.itemsTab.activeItemSet["Flask 2"].active=state
  if slot.controls and slot.controls.activate then slot.controls.activate.state=state end
  for i=0,math.min(maximum,out.ActiveMineLimit) do
   gem.skillMineCount=i;calc()
   local a=row();assert(a.mines==i); table.insert(state and r.native_mines.rows or r.native_no_flask.rows,a)
   if swiftMaximum and (standalone_swift_maximum() ~= swiftMaximum or a.life_cost ~= 0 or a.es_cost ~= 0) then
    stableSwiftMaximum = nil
   end
  end
 end
else
 save();return
end
if stableSwiftMaximum then
 r.stats.MineMaximumThrowCount = stableSwiftMaximum
 r.maximum_throw_source = "standalone_swift_assembly"
end
local db=build.calcsTab.mainEnv.player.modDB
local fd=build.itemsTab.items[slot.selItemId].flaskData
local duration=fd.duration*(1+db:Sum("INC",nil,"FlaskDuration")/100)/(1+db:Sum("INC",nil,"FlaskRecoveryRate")/100)/(1+db:Sum("INC",nil,"FlaskManaRecoveryRate")/100)/db:More(nil,"FlaskManaRecoveryRate")
r.flask={duration_seconds=duration,charges_per_use=math.floor(fd.chargesUsed*(1+db:Sum("INC",nil,"FlaskChargesUsed")/100)),starting_charges=fd.chargesMax,enduring_at_full_mana=not not fd.manaEffectNotRemoved}
if lifeRules then
 local function lifeCostModifier(name)
  return name:find("LifeCost",1,true) and name ~= "LifeCostGainAsReservation"
     or name:find("LifeInsteadOfMana",1,true) or name == "HybridManaAndLifeCost_Life"
 end
 local relevant = (out.LifeCost or 0) > 0
 local chargeSupport = false
 for _,mod in ipairs(main.skillModList) do
  relevant = relevant or lifeCostModifier(mod.name)
 end
 for _,effect in ipairs(main.effectList) do
  local id=effect.grantedEffect.id
  chargeSupport=chargeSupport or id=="SupportChargedMines" or id=="SupportPowerChargeOnCritical"
 end
 if relevant then
  local evidence={rows={},version=1}
  r.life_profile=evidence
  if not r.stats.MineMaximumThrowCount or swiftMaximum or maximum > out.ActiveMineLimit then
   evidence.unsupported="life_count_not_deterministic"
  elseif (r.score_state.active_flasks ~= 0) or not fd or (fd.lifeBase or 0) ~= 0 then
   evidence.unsupported="life_flask_state"
  elseif chargeSupport then
   evidence.unsupported="life_charge_generation_outside_opening"
  else
   -- Life funding only uses the registered zero-charge opening, the scheduled
   -- skill and passive recovery. Scan life and Lifetap states at every held count.
   slot.active=false;build.itemsTab.activeItemSet["Flask 2"].active=false
   if slot.controls and slot.controls.activate then slot.controls.activate.state=false end
   local input=build.configTab.input
   local zeroFields={
    "LifeDegen","LifeRecovery","LifeRecharge","LifeOnHit","LifeOnBlock","LifeOnSuppress",
    "LifeLeechRate","LifeLeechInstant","LifeLeechGainRate","LifeRecoup","LifePerMinuteCost",
    "LifePercentCost","LifePercentPerMinuteCost","ManaCost","ManaPercentCost","ManaPerMinuteCost",
    "ManaPercentPerMinuteCost","ESCost","ESPerMinuteCost","ESPercentPerMinuteCost","SoulCost","RageCost",
    "EnduranceCharges","PowerCharges","FrenzyCharges","preventedLifeLossTotal","SelfHitDamage",
   }
   for _,state in ipairs({"ordinary","full","low"}) do
    for _,buff in ipairs({false,true}) do
     input.conditionFullLife=state=="full" or nil
     input.conditionLowLife=state=="low" or nil
     input.buffLifetap=buff or nil
     build.configTab:BuildModList()
     for i=0,maximum do
      gem.skillMineCount=i;calc()
      local env, stats = build.calcsTab.mainEnv, build.calcsTab.mainOutput
      local mods=env.player.modDB
      local p={state=state,buff=buff,mines=i,capacity=stats.LifeRecoverable,
       unreserved=stats.LifeUnreserved,cost=stats.LifeCost or 0,rate=stats.MineLayingSpeed,
       recovery=stats.LifeRegenRecovery,flat_recovery=0,unsupported={},
       actual_mines=env.player.mainSkill.activeMineCount or 0,
       actual_full=not not mods:GetCondition("FullLife"),actual_low=not not mods:GetCondition("LowLife"),
       actual_buff=not not mods:GetCondition("Lifetap")}
      for _,k in ipairs(zeroFields) do
       if (stats[k] or 0) ~= 0 then table.insert(p.unsupported,k) end
      end
      if stats.MineThrowCount ~= maximum or stats.ActiveMineLimit < maximum then
       table.insert(p.unsupported,"variable_mine_occupancy")
      end
      if mods:GetCondition("AffectedByPetrifiedBlood") or mods:Flag(nil,"DamageInsteadReservesLife") then
       table.insert(p.unsupported,"nonstandard_life_recovery_ceiling")
      end
      -- Flat native healing is the whole model. Reject other life-related
      -- modifiers even when their tags make them inactive in these samples.
      -- The registered window supplies no kills, hits taken or charge gain.
      local function audit(mod)
       local name,source=mod.name,mod.source or "unknown"
       if name=="LifeRegen" and mod.type=="BASE" and source:match("^Item:") then
        if not mod[1] then
         p.flat_recovery=p.flat_recovery+mod.value
        elseif mod[1].type=="Multiplier" and mod[1].var=="EnduranceCharge" and not mod[2] then
         -- Fixed gear may grant regeneration per charge. The window begins at
         -- zero and supplies no charge gain or secondary skill activations.
        else
         table.insert(p.unsupported,name..":"..source)
        end
       elseif name=="LifeDegenPercentTincture" and source=="Base" then
        -- Native base entry. Tincture activation is outside the window.
       elseif name=="LifeRecoveryRate" and source=="10 Wasting Touch Stacks" then
        -- Native default debuff entry. The window has no incoming hits/debuffs.
       elseif name=="FlaskLifeRecovery" and source=="Lifetap" then
        -- No life flask is used by this resource contract.
       elseif name:find("LifeRegen",1,true) or name:find("LifeRecovery",1,true)
          or name:find("LifeDegen",1,true) or name:find("LifeRecoup",1,true)
          or name=="EnergyShieldRechargeAppliesToLife"
          or name=="CannotRecoverLifeOutsideLeech" or name=="CannotGainLife"
          or name:find("DamageLifeLeech",1,true) or name:find("LifeLoss",1,true)
          or (lifeCostModifier(name) and mod[1]) then
        table.insert(p.unsupported,name..":"..source)
       end
       if mod.type=="LIST" and type(mod.value)=="table" and mod.value.mod then
        audit(mod.value.mod)
       end
      end
      while mods do
       for _,bucket in pairs(mods.mods) do
        for _,mod in ipairs(bucket) do audit(mod) end
       end
       mods=mods.parent
      end
      for _,mod in ipairs(env.player.mainSkill.skillModList) do
       if lifeCostModifier(mod.name) and mod[1] then audit(mod) end
      end
      table.sort(p.unsupported)
      table.insert(evidence.rows,p)
     end
    end
   end
  end
 end
end
save()
