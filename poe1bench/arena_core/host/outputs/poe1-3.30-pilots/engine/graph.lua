-- Fixed equipment and the full public decision graph for a level-92 Shadow.
-- The input XML stays organizer-side. Nothing derived from the user's allocation
-- (or their guide notes, alternate trees and loadouts) appears in the catalog.
local json = require("dkjson")
local function read(name)
    local f = assert(io.open(PROBE_OUTPUT_DIR .. "/" .. name, "rb"))
    local s = f:read("*a")
    f:close()
    return s
end
local function save(name, value)
    local f = assert(io.open(PROBE_OUTPUT_DIR .. "/" .. name, "wb"))
    f:write(assert(json.encode(value)))
    f:close()
end
local function arrayCopy(t)
    local r = {}
    for _,v in ipairs(t or {}) do r[#r+1]=v end
    return r
end
local function cleanRaw(raw)
    local lines = {}
    for line in raw:gmatch("[^\r\n]+") do
        if not line:match("^Unique ID:") then lines[#lines+1]=line end
    end
    return table.concat(lines,"\n")
end
dofile("HeadlessWrapper.lua")
loadBuildFromXML(read("base.xml"),"public gear graph")
build.buildFlag=true;runCallback("OnFrame")
local s=build.spec
local out={class_name=s.curClassName,start_id=s.curClass.startNodeId,nodes={},jewels={},ascendancies={}}
for id,itemId in pairs(s.jewels) do
    if itemId~=0 then
        local item=assert(build.itemsTab.items[itemId])
        out.jewels[#out.jewels+1]={socket_id=id,name=item.name,raw=cleanRaw(item.raw),
            cluster=item.jewelData and item.jewelData.clusterJewelValid or false}
    end
end
table.sort(out.jewels,function(a,b)return a.socket_id<b.socket_id end)
s:ResetNodes()
s:SelectAscendClass(0)
wipeTable(s.allocExtendedNodes)
wipeTable(s.allocSubgraphNodes)
s:BuildClusterJewelGraphs()
assert(s:CountAllocNodes()==0)
-- Temporarily mount every organizer-provided cluster at its fixed socket to expand
-- all graph segments. Only actual connecting edges are exposed, never paid points.
for depth=1,3 do
    for _,j in ipairs(out.jewels) do
        local n=s.nodes[j.socket_id]
        if j.cluster and n then n.alloc=true; s.allocNodes[n.id]=n end
    end
    s:BuildClusterJewelGraphs()
end
-- For the approved Templar inventory the radius jewel is required in every
-- legal submission. Its text is predictable from the fixed socket and seed.
if PUBLISH_FIXED_TIMELESS_STATS then
    local mounted = {}
    for _,j in ipairs(out.jewels) do
        local item = build.itemsTab.items[s.jewels[j.socket_id]]
        if item.jewelData and item.jewelData.conqueredBy then
            local n = assert(s.nodes[j.socket_id])
            n.alloc = true
            s.allocNodes[n.id] = n
            mounted[#mounted+1] = n.id
        end
    end
    assert(#mounted == 1, "expected one fixed Timeless Jewel")
    s:BuildAllDependsAndPaths()
end
local ascendancyLabels={}
for id,a in pairs(s.curClass.classes) do
    if id~=0 then
        local start=assert(s.nodes[a.startNodeId])
        local native=assert(start.ascendancyName)
        assert(not ascendancyLabels[native],"Duplicate native ascendancy "..native)
        ascendancyLabels[native]=a.name
        out.ascendancies[#out.ascendancies+1]={id=id,name=a.name,start_id=a.startNodeId}
    end
end
table.sort(out.ascendancies,function(a,b)return a.id<b.id end)
assert(#out.ascendancies==3)
local reached={}
local function visit(root,asc)
    local queue={assert(s.nodes[root])}
    reached[root]=true
    for _,n in ipairs(queue) do
        if n.type~="Mastery" then
            for _,o in ipairs(n.linked) do
                if not reached[o.id] and o.type~="ClassStart" and o.type~="AscendClassStart"
                  and o.ascendancyName==asc and not o.isBlighted and not o.isProxy
                  and (o.type~="Mastery" or o.masteryEffects and #o.masteryEffects>0)
                  and not o.isMultipleChoiceOption and not (o.group and o.group.isProxy) then
                    reached[o.id]=true; queue[#queue+1]=o
                end
            end
        end
    end
    return #queue
end
visit(out.start_id,nil)
for _,a in ipairs(out.ascendancies) do
    -- PoB's Warden display name and its primary Raider lane are distinct.
    local native=s.nodes[a.start_id].ascendancyName
    assert(visit(a.start_id,native)>1,"No paid nodes in "..a.name)
end
for id in pairs(reached) do
    local n=assert(s.nodes[id])
    local label=n.ascendancyName and assert(ascendancyLabels[n.ascendancyName])
    local c={id=id,name=n.dn or n.name,type=n.type,group_id=n.g,
        stats=n.type=="Mastery" and {} or arrayCopy(n.sd), neighbors={},ascendancy=label}
    for _,o in ipairs(n.linked) do
        if reached[o.id] and o.ascendancyName==n.ascendancyName then c.neighbors[#c.neighbors+1]=o.id end
    end
    table.sort(c.neighbors)
    if n.type=="Mastery" then
        c.mastery_options={}
        for _,m in ipairs(n.masteryEffects) do
            c.mastery_options[#c.mastery_options+1]={id=m.effect,stats=arrayCopy(m.stats)}
        end
    end
    out.nodes[#out.nodes+1]=c
end
table.sort(out.nodes,function(a,b)return a.id<b.id end)
for _,j in ipairs(out.jewels) do assert(reached[j.socket_id],"Missing mounted socket "..j.socket_id) end
save("catalog.json",out)
