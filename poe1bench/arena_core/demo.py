"""Build the self-contained synthetic tasks from the operator's pinned PoB."""

from pathlib import Path
import json
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

from .assets import EFFECTS, ENGINE, MINIMUM, PILOTS, RAW, read, write

ARMOUR = "Rarity: MAGIC\nSimple Robe of the Student\nSimple Robe\nItem Level: 40\nQuality: 0\nSockets: R-B-R\nImplicits: 0\n+20 to Intelligence"
FLOORS = {
    "LifeUnreserved": 1, "EnergyShield": 0, "FireResist": -60, "ColdResist": -60,
    "LightningResist": -60, "ChaosResist": -60, "SpellSuppressionChance": 0,
    "EffectiveSpellSuppressionChance": 0, "PhysicalMaximumHitTaken": 1500,
}
XML = f'''<PathOfBuilding>
<Build className="Templar" level="92" characterLevelAutoMode="false" mainSocketGroup="1" targetVersion="3_0"/>
<Tree activeSpec="1"><Spec treeVersion="3_30" classId="5" ascendClassId="0" secondaryAscendClassId="0" nodes="" masteryEffects=""><Sockets/></Spec></Tree>
<Items activeItemSet="1"><Item id="1">{ARMOUR}</Item><ItemSet id="1"><Slot name="Body Armour" itemId="1"/></ItemSet></Items>
<Skills activeSkillSet="1"><SkillSet id="1"><Skill slot="Body Armour" enabled="true" mainActiveSkill="1" mainActiveSkillCalcs="1">
<Gem nameSpec="Holy Flame Totem" skillId="HolyFlameTotem" enabled="true" level="1" quality="0" skillPart="1" count="1"/>
<Gem nameSpec="" enabled="true" level="1" quality="0"/>
<Gem nameSpec="" enabled="true" level="1" quality="0"/>
</Skill></SkillSet></Skills>
<Config activeConfigSet="1"><ConfigSet id="1">
<Input name="enemyIsBoss" string="Pinnacle"/><Input name="enemyLevel" number="83"/><Input name="resistancePenalty" number="-60"/>
</ConfigSet></Config></PathOfBuilding>'''


# Newly authored synthetic inventory. Keep the original Templar XML byte-for-byte.
BOW = "Rarity: NORMAL\nCrude Bow\nItem Level: 65\nQuality: 0\nSockets: G\nImplicits: 0"
AMULET = ("Rarity: MAGIC\nOnyx Amulet of the Bear\nOnyx Amulet\nItem Level: 65\n"
          "Implicits: 1\n+16 to all Attributes\n+20 to Strength")
def _local_flask(pob):
    """Resolve fixture wording using the operator's separately installed pinned engine."""
    data = pob / "src" / "Data" / "ModFlask.lua"
    pattern = re.compile(
        r'^\s*\["FlaskEffectNotRemovedOnFullMana1"\]\s*=\s*\{\s*type\s*=\s*"Prefix"\s*,'
        r'\s*affix\s*=\s*("(?:[^"\\]|\\.)*")\s*,'
        r'\s*("(?:[^"\\]|\\.)*")\s*,\s*("(?:[^"\\]|\\.)*")\s*,'
        r'\s*("(?:[^"\\]|\\.)*")\s*,\s*statOrder\s*='
    )
    with data.open(encoding="utf-8-sig") as source:
        rows = [m.groups() for line in source if (m := pattern.match(line))]
    if len(rows) != 1:
        raise ValueError("The installed, pinned PoB does not expose the expected local fixture")
    affix, *descriptions = (json.loads(value) for value in rows[0])
    base_name = "Divine Mana Flask"
    return "\n".join(["Rarity: MAGIC", f"{affix} {base_name}", base_name,
                      "Item Level: 65", "Quality: 0", "Implicits: 0", *descriptions])


def _scenario(track, skill, pob):
    if track == "templar":
        return XML.encode()
    ranger = track == "ranger"
    root = ET.fromstring(XML)
    root.find("Build").set("className", track.capitalize())
    root.find("Tree/Spec").set("classId", "2" if ranger else "6")
    sockets = "G-G-G-R-R-B" if ranger else "B-B-B-G"
    items = root.find("Items")
    items.find("Item").text = ("Rarity: MAGIC\nSimple Robe of the Prodigy\nSimple Robe\nItem Level: 65\n"
                               f"Quality: 0\nSockets: {sockets}\nImplicits: 0\n+20 to Intelligence")
    gear = {"Amulet": AMULET, "Flask 5" if ranger else "Flask 2": _local_flask(pob)}
    if ranger:
        gear["Weapon 1"] = BOW
    for i, (name, raw) in enumerate(gear.items(), 2):
        items.insert(i - 1, ET.Element("Item", id=str(i)))
        items[i - 1].text = raw
        ET.SubElement(items.find("ItemSet"), "Slot", name=name, itemId=str(i))

    group = root.find("Skills/SkillSet/Skill")
    group[0].attrib.update(nameSpec=skill[0], skillId=skill[1])
    if ranger:
        group.set("imbuedSupport", "Faster Attacks")
        ET.SubElement(root.find("Config/ConfigSet"), "Input", name="projectileDistance", number="40")
    else:
        group[1].attrib.update(nameSpec="High-Impact Mine", skillId="SupportHighImpactMine")
    while len(group) < len(sockets.split("-")):
        ET.SubElement(group, "Gem", **group[2].attrib)
    return ET.tostring(root, encoding="utf-8")


def build(stage, pob, track="templar"):
    sys.path.insert(0, str(stage / "work/raw26_common"))
    from setup_raw import CASES, episode
    character, slug = CASES[track]
    skill = episode.SKILLS[character]
    directory = stage / PILOTS / slug
    directory.mkdir(parents=True, exist_ok=True)
    xml = _scenario(track, skill, pob)
    (directory / "scenario.xml").write_bytes(xml)
    write(stage / MINIMUM / track / "criteria.json", {"floors": FLOORS})
    base, index = episode.standardize(xml, character)
    generated = stage / "generated"
    generated.mkdir()
    graph = episode.equip_graph(base, generated, character)
    script = Path(__file__).with_name("demo.lua")
    run = subprocess.run([sys.executable, "-B", stage / ENGINE / "run_lua.py", script, "--repo", pob,
                          "--output-dir", generated], capture_output=True, timeout=120)
    if run.returncode:
        raise ValueError(run.stderr.decode(errors="replace")[-2000:])
    catalog = read(generated / "catalogue.json")
    group = episode.active(base, "Skills", "SkillSet").findall("Skill")[index - 1]
    slots = [{"index": i, "level": int(gem.get("level")), "quality": int(gem.get("quality")),
              "fixed": gem.get("nameSpec") or None} for i, gem in enumerate(group.findall("Gem"))]
    gear = {"Body Armour": catalog["armour"]}
    rules = {"stats": FLOORS}
    points = [115, 8]
    if track != "templar":
        # Lua tables are unordered. Keep the XML slot order stable in observe_task and replay.
        gear = {slot.get("name"): catalog["gear"][slot.get("name")] for slot in base.findall("Items/ItemSet/Slot")}
        rules.update(equipment=gear, jewels={}, points=[*points, 0])
    if track == "ranger":
        rules["ranger_contract"] = {"level": 92, "gem_position": 1, "gem_level": 1, "gem_quality": 0,
                                    "_development_main": "ice_shot_arrow"}
    write(directory / "runs/human-common-rules.json", {"measurement": rules})
    public = stage / RAW / track / "public"
    write(public / "task.json", {
        "class": character, "skill": skill, "level": 92, "points": points, "gear": gear,
        "fixed_jewels": {}, "active_auxiliary": [], "slots": slots, "floors": FLOORS,
        "main_skill_facts": catalog["main_skill"],
        "base_attributes": catalog["base_attributes"],
        "fixed_attribute_requirements": catalog["fixed_attribute_requirements"],
    })
    write(public / "graph.json", graph)
    write(public / "supports.json", catalog["supports"])
    write(stage / EFFECTS, catalog["effects"])
    shutil.rmtree(generated)
