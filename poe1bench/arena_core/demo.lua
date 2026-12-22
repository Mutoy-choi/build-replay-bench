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
        }
        local stats = {}
        for i, key in ipairs(effect.stats or {}) do
            if level[i] ~= nil then stats[key] = level[i] end
        end
        effects[gem.name] = {levels={["1"]={level=1, character_level_requirement=level.levelRequirement or 1,
                             mana_multiplier_percent=100+(level.manaMultiplier or 0), stats=stats}},
                             quality_stats_per_percent=effect.qualityStats or {}}
    end
end
local output = assert(io.open(PROBE_OUTPUT_DIR .. "/catalogue.json", "wb"))
output:write(assert(json.encode({armour=armour, gear=gear, supports=supports, effects=effects})))
output:close()
