local json = require("dkjson")
dofile("HeadlessWrapper.lua")

local input = assert(io.open(PROBE_OUTPUT_DIR .. "/base.xml", "rb"))
local xml = input:read("*a")
loadBuildFromXML(xml, "Synthetic arena")
input:close()
build.buildFlag = true
runCallback("OnFrame")
assert(not launch.promptMsg)
local main = build.calcsTab.mainEnv.player.mainSkill
assert(build.spec:CountAllocNodes() == 0)
local skill = main.activeEffect.grantedEffect.id
local gear
if skill == "IceShot" or skill == "SparkAltX" then
    if skill == "IceShot" then
        assert(build.spec.curClassName == "Ranger" and main.skillFlags.attack and main.skillPartName == "Arrow")
    else
        assert(build.spec.curClassName == "Shadow" and main.skillFlags.mine and main.skillPart == 1)
    end
    gear = {}
    for _, slot in pairs(build.itemsTab.slots) do
        local item = build.itemsTab.items[slot.selItemId]
        if item and not slot.nodeId then gear[slot.slotName] = item.raw end
    end
elseif skill == "LightningArrow" then
    assert(build.spec.curClassName == "Ranger" and main.activeEffect.grantedEffect.id == "LightningArrow")
    assert(main.skillFlags.attack and main.skillFlags.projectile and main.skillPart == nil)
else
    assert(main.activeEffect.grantedEffect.id == "HolyFlameTotem" and main.skillFlags.totem)
end
local armour = assert(build.itemsTab.items[build.itemsTab.slots["Body Armour"].selItemId]).raw
local colours = {"R", "G", "B"}
-- Capture only the locked fixture's attribute values and requirements. The
-- tree is unallocated and the editable physical gem slots are empty here.
local native = build.calcsTab.mainOutput
local base_attributes, fixed_requirements = {}, {}
for _, attr in ipairs({"Str", "Dex", "Int"}) do
    base_attributes[attr] = assert(native[attr])
    fixed_requirements[attr] = native["Req" .. attr] or 0
end

local function base_level_requirements(gem, effect, level)
    local level_requirement = effect.levels[level].levelRequirement or 1
    return {
        Str=calcLib.getGemStatRequirement(level_requirement, effect.support, gem.reqStr),
        Dex=calcLib.getGemStatRequirement(level_requirement, effect.support, gem.reqDex),
        Int=calcLib.getGemStatRequirement(level_requirement, effect.support, gem.reqInt),
    }
end

local supports, effects = {}, {}
for id, gem in pairs(build.data.gems) do
    local effect = gem.grantedEffect
    if effect.support and not effect.hideFromGemList and not effect.legacy then
        local err, resolved = build.skillsTab:FindSkillGem(gem.name)
        assert(not err and resolved and resolved.id == id, "Ambiguous support: " .. gem.name)
        local level = effect.levels[1]
        local granted_actives = {}
        for index, granted in ipairs(gem.grantedEffectList) do
            if not granted.support and not granted.unsupported then
                granted_actives[#granted_actives + 1] = {
                    index=index, id=granted.id, global=not not granted.hasGlobalEffect
                }
            end
        end
        supports[gem.name] = {
            gem_id=gem.gameId, variant_id=gem.variantId, skill_id=effect.id, description=effect.description or "",
            tags=gem.tagString, color=colours[effect.color] or "W", max_level=gem.naturalMaxLevel,
            compatible=not not calcLib.canGrantedEffectSupportActiveSkill(effect, main),
            stat_names=effect.stats or {}, active_effects=granted_actives,
            attribute_requirements_by_base_level={["1"]=base_level_requirements(gem, effect, 1)},
        }
        local stats = {}
        for i, key in ipairs(effect.stats or {}) do
            stats[key] = level[i] == nil or level[i]  -- A stat without a value is a flag.
        end
        for _, stat in ipairs(effect.constantStats or {}) do stats[stat[1]] = stat[2] end
        effects[gem.name] = {levels={["1"]={level=1, character_level_requirement=level.levelRequirement or 1,
                             mana_multiplier_percent=100+(level.manaMultiplier or 0), stats=stats}},
                             quality_stats_per_percent=effect.qualityStats or {}}
    end
end
-- The fixed skill's own facts, so an agent need not know the skill by name.
local active = main.activeEffect
local granted, first = active.grantedEffect, active.grantedEffect.levels[1]
local facts = {tags=active.gemData.tagString, description=granted.description, gem_level=1,
               base_cast_time=granted.castTime, mana_cost=first.cost and first.cost.Mana,
               base_damage_multiplier=first.baseMultiplier, added_damage_effectiveness=first.damageEffectiveness,
               base_critical_strike_chance=first.critChance, weapon_types={}, stats={}}
for weapon in pairs(granted.weaponTypes or {}) do facts.weapon_types[#facts.weapon_types + 1] = weapon end
table.sort(facts.weapon_types)
for _, stat in ipairs(granted.constantStats or {}) do facts.stats[#facts.stats + 1] = {stat[1], stat[2]} end
for i, stat in ipairs(granted.stats or {}) do
    facts.stats[#facts.stats + 1] = {stat, active.grantedEffectLevel[i] or first[i] or true}
end
local output = assert(io.open(PROBE_OUTPUT_DIR .. "/catalogue.json", "wb"))
output:write(assert(json.encode({armour=armour, gear=gear, supports=supports, effects=effects, main_skill=facts,
    base_attributes=base_attributes, fixed_attribute_requirements=fixed_requirements})))
output:close()
