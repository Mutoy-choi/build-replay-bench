"""Compile a fixed-scenario candidate and read the native passive graph."""

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REPO = Path(os.environ["POB_REPO"])
RUN = HERE / "run_lua.py"
TEMPLATE = HERE / "graph.lua"
COMMIT = "a41fec6c20f822a658ae5df1273e8c69d5969bac"
SKILLS = {"Shadow": ("Spark of the Nova", "SparkAltX", "mine"),
          "Ranger": ("Ice Shot", "IceShot", "direct"),
          "Templar": ("Holy Flame Totem", "HolyFlameTotem", "totem")}


def save(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf-8")

def active(root,section,child):
    el=root.find(section)
    sets=el.findall(child)
    if child=="Spec": return sets[int(el.get("activeSpec","1"))-1]
    return next((s for s in sets if s.get("id")==el.get("active"+child,"1")),sets[0]) if sets else el

def standardize(xml,cls):
    root=ET.fromstring(xml)
    info=root.find("Build")
    assert info.get("className")==cls
    info.set("characterLevelAutoMode","false")
    assert active(root,"Tree","Spec").get("treeVersion") in {"3_30","3_30_ruthless"}
    skillset=active(root,"Skills","SkillSet")
    wanted=SKILLS[cls][0]
    groups=skillset.findall("Skill")
    options=[(len(g.findall("Gem")),i,g) for i,g in enumerate(groups,1)
             if g.get("enabled","true")=="true" and "Swap" not in g.get("slot","")
             and any(x.get("nameSpec")==wanted and x.get("enabled","true")=="true" for x in g.findall("Gem"))]
    _,idx,group=max(options,key=lambda t:t[:2])
    info.set("mainSocketGroup",str(idx))
    actives=[x for x in group.findall("Gem") if not (x.get("skillId") or "").startswith("Support") and x.get("enabled","true")=="true"]
    ai=next(i for i,g in enumerate(actives,1) if g.get("nameSpec")==wanted)
    group.set("mainActiveSkill",str(ai));group.set("mainActiveSkillCalcs",str(ai))
    main=next(g for g in group.findall("Gem") if g.get("nameSpec")==wanted)
    main.set("skillPart","1");main.set("skillMineCount","0");main.set("count","1")
    conf=active(root,"Config","ConfigSet")
    for x in list(conf):
        if x.get("name") not in {"bandit","pantheonMajorGod","pantheonMinorGod","buffHeartstopper","resistancePenalty","projectileDistance"}: conf.remove(x)
    ET.SubElement(conf,"Input",name="enemyIsBoss",string="Pinnacle")
    ET.SubElement(conf,"Input",name="enemyLevel",number="83")
    for charge in ("Power","Frenzy","Endurance"):
        ET.SubElement(conf,"Input",name="use"+charge+"Charges",boolean="false")
        ET.SubElement(conf,"Input",name="override"+charge+"Charges",number="0")
    ET.SubElement(conf,"Input",name="overrideInspirationCharges",number="0")
    for slot in active(root,"Items","ItemSet").findall("Slot"):
        if slot.get("name","").startswith("Flask "):slot.set("active","false")
    return root,idx

def equip_graph(base, folder, cls):
    """Read the pinned engine's equipment-specific, unallocated passive graph."""
    (folder / "base.xml").write_bytes(ET.tostring(base, encoding="utf-8"))
    run = subprocess.run([sys.executable, str(RUN), str(TEMPLATE), "--repo", str(REPO),
                          "--output-dir", str(folder)], capture_output=True, timeout=120)
    if run.returncode:
        raise RuntimeError((run.stderr or run.stdout).decode("utf-8", "replace")[-1500:])
    graph = json.loads((folder / "catalog.json").read_bytes())
    if graph["class_name"] != cls:
        raise ValueError("Native passive graph returned the wrong class")
    return graph


def apply_plan(base,idx,pos,names,plan):
    el=copy.deepcopy(base);spec=active(el,"Tree","Spec")
    spec.set("ascendClassId",str(plan["asc_id"]));spec.set("secondaryAscendClassId","0")
    spec.set("nodes",",".join(map(str,plan["nodes"])))
    spec.set("masteryEffects",",".join("{"+str(k)+","+str(v)+"}" for k,v in plan["masteries"].items()))
    for child in spec.findall("URL"):spec.remove(child)
    el.find("Build").set("ascendClassName",plan["ascendancy"])
    gems=active(el,"Skills","SkillSet").findall("Skill")[idx-1].findall("Gem")
    for i,name in zip(pos,names):
        gem=gems[i]
        for field in ("skillId","gemId","variantId"):gem.attrib.pop(field,None)
        gem.set("nameSpec",name);gem.set("enabled","true")
    return el
