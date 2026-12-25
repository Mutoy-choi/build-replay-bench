"""Audit the submitted tree and physical sockets against native PoB readback."""
from collections import deque
import copy
from pathlib import Path
import re
import xml.etree.ElementTree as ET


def audit_fixed_xml(reference, submitted, group_index, task, support_catalog=None):
    """Compare both XML inputs after masking exactly the participant-controlled fields."""
    def parse(value):
        if isinstance(value, ET.Element):
            return copy.deepcopy(value)
        if isinstance(value, bytes):
            return ET.fromstring(value)
        return ET.parse(Path(value)).getroot()

    def normalize(value, verify_selector=False):
        r = parse(value)
        for tag in ("Notes","Calcs","Import"):
            for el in r.findall(tag):
                r.remove(el)
        build = r.find("Build")
        build.attrib.pop("ascendClassName",None)
        for el in list(build):
            if el.tag in {"PlayerStat","MinionStat","FullDPSSkill"}:
                build.remove(el)
        tree = r.find("Tree")
        spec = tree.findall("Spec")[int(tree.get("activeSpec","1"))-1]
        for attr in ("nodes","masteryEffects","ascendClassId"):
            spec.attrib.pop(attr,None)
        if spec.get("secondaryAscendClassId","0")=="0":
            spec.attrib.pop("secondaryAscendClassId",None)
        for url in spec.findall("URL"):
            spec.remove(url)
        skills = r.find("Skills")
        sets = skills.findall("SkillSet")
        skillset = next((s for s in sets if s.get("id")==skills.get("activeSkillSet","1")),skills)
        group = skillset.findall("Skill")[group_index-1]
        # A granted secondary active skill on a support can shift actual native
        # positions. The case grader requires the correct selected variant/actor.
        if verify_selector and support_catalog is not None:
            from supports import fix_main
            selected = [group.get(attr,"1") for attr in ("mainActiveSkill","mainActiveSkillCalcs")]
            required = fix_main(copy.deepcopy(group), task["skill"][0], support_catalog)
            if selected != [str(required)]*2:
                raise ValueError("incorrect active main skill selector")
        for attr in ("mainActiveSkill","mainActiveSkillCalcs"):
            group.attrib.pop(attr,None)
        gems = group.findall("Gem")
        if len(gems)!=len(task["slots"]):
            raise ValueError("physical gem count differs")
        for g, slot in zip(gems,task["slots"]):
            if slot["fixed"] is None:
                for attr in ("level","nameSpec","skillId","gemId","variantId"):
                    g.attrib.pop(attr,None)
        def shape(el):
            return el.tag,tuple(sorted(el.attrib.items())),(el.text or "").strip(),tuple(map(shape,el))
        parts = {"root":(r.tag,tuple(sorted(r.attrib.items())))}
        for el in r:
            parts.setdefault(el.tag,[]).append(shape(el))
        return parts

    try:
        a, b = normalize(reference), normalize(submitted,True)
    except (AttributeError,ValueError,IndexError,KeyError,ET.ParseError) as exc:
        return ["invalid_xml_structure:" + str(exc)]
    return ["immutable_xml_" + tag for tag in sorted(a.keys() | b.keys()) if a.get(tag)!=b.get(tag)]


def _clean(raw):
    return "\n".join(line for line in raw.splitlines() if not line.startswith("Unique ID:"))


def _mastery_map(value):
    # PoB's Lua JSON serializer encodes an empty table as [].
    if value == []:
        return {}
    return {int(k): int(v) for k, v in value.items()}


def audit(case, task, graph, plan, expected_names, result):
    errors = []
    nodes = {n["id"]:n for n in graph["nodes"]}
    asc = next((a for a in graph["ascendancies"] if a["name"] == plan["ascendancy"]), None)
    native = result.get("native", {})
    def read(top, nested=None):
        return result.get(top, native.get(nested or top))

    if (graph["class_name"] != task["class"] or task["class"].lower() != case.lower()
            or not asc or asc["id"] != plan["asc_id"]):
        return ["case_or_ascendancy_mismatch"]
    if read("ascendancy") != asc["name"]:
        errors.append("native_ascendancy")

    raw_ids = plan["nodes"]
    paid = set(raw_ids)
    if len(paid) != len(raw_ids):
        errors.append("repeated_paid_node")
    if not paid <= nodes.keys():
        return errors + ["unknown_node"]
    if any(nodes[i]["type"] in {"ClassStart","AscendClassStart"} for i in paid):
        errors.append("free_start_submitted_as_paid")
    if any(nodes[i].get("ascendancy") not in {None,asc["name"]} for i in paid):
        errors.append("wrong_ascendancy_branch")
    if (allocated := read("allocated")) is None or len(allocated) != len(paid) or set(allocated) != paid:
        # spec.allocNodes / CountAllocNodes are the paid tree. Amulet anoints and
        # Forbidden-jewel grants live in the effect/mod database, outside this set.
        errors.append("native_paid_nodes_differ")
    starts = {graph["start_id"], asc["start_id"]}
    accessible = paid | starts
    reached = set(starts)
    queue = deque(starts)
    while queue:
        here = queue.popleft()
        node = nodes[here]
        if node["type"] == "Mastery":
            continue
        for other in node["neighbors"]:
            if (other not in reached and other in accessible
                    and nodes[other].get("ascendancy") == node.get("ascendancy")):
                reached.add(other)
                queue.append(other)
    if paid - reached:
        errors.append("disconnected_paid_nodes")
    ordinary = sum(nodes[i].get("ascendancy") is None for i in paid)
    used = [ordinary, len(paid)-ordinary]
    points = read("points")
    if (used != plan["points_used"] or points is None or list(points[:3]) != used+[0]
            or any(n>budget for n,budget in zip(used,task["points"],strict=True))):
        errors.append("paid_point_accounting")
    masteries = _mastery_map(plan["masteries"])
    sites = {i for i in paid if nodes[i]["type"] == "Mastery"}
    if (masteries.keys() != sites or len(set(masteries.values())) != len(masteries)
            or any(e not in {o["id"] for o in nodes[i].get("mastery_options",[])}
                   for i,e in masteries.items() if i in nodes)):
        errors.append("mastery_selection")
    observed_masteries = read("masteries")
    if observed_masteries is None or _mastery_map(observed_masteries) != masteries:
        errors.append("native_masteries_differ")

    jewels = read("jewels")
    fixed = {int(k): v for k,v in task["fixed_jewels"].items()}
    if (jewels is None or set(fixed) != {int(i) for i in jewels} or
            any(not val["active"] or int(i) not in paid or _clean(val["raw"]) != _clean(fixed[int(i)])
                for i,val in (jewels or {}).items() if int(i) in fixed) or plan.get("missing_jewels")):
        errors.append("fixed_jewel_contents_or_activation")
    items = read("equipment","items")
    if items is None or ({k:_clean(v) for k,v in items.items()}
                        != {k:_clean(v) for k,v in task["gear"].items()}):
        errors.append("fixed_equipment")
    links = read("supports")
    filled = [name for name in expected_names if name]  # An empty socket holds no gem.
    if (links is None or [s["name"] for s in links] != filled
            or not all(s["applied"] for s in links)):
        errors.append("physical_supports_differ_or_inactive")
    if len(set(filled)) != len(filled):
        errors.append("duplicate_physical_support")
    sockets = read("sockets","socket_gems")
    slots = task["slots"]
    main = task["skill"][0]
    expected_physical = iter(expected_names)
    physical = [main if slot["fixed"] == main else next(expected_physical, None) for slot in slots]
    # The readbacks differ in whether they list an empty socket, so compare the filled ones. Compare
    # the position too: a gem gains quality in a socket of its own colour.
    occupied = [(pos, slot, name) for pos, (slot, name) in enumerate(zip(slots, physical), 1) if name]
    if sockets is not None:
        sockets = [g for g in sockets if g["name"]]
    if (sockets is None or len(sockets) != len(occupied) or len(expected_names) != len(slots)-1
            or any(g["name"] != name or g.get("pos") != pos or slot["fixed"] not in (None,g["name"])
                   or g["level"] != (slot["level"] if slot["fixed"] else
                                     min(slot["level"],task.get("support_caps",{}).get(name,slot["level"])))
                   or g["quality"] != slot["quality"]
                   or g.get("enabled") is False
                   for g,(pos,slot,name) in zip(sockets or [], occupied))):
        errors.append("physical_socket_contents_or_gem_levels")
    groups = re.search(r"^Sockets: ([^\r\n]+)$", _clean(task["gear"]["Body Armour"]), re.M)
    if not groups or max(len(g.split("-")) for g in groups[1].split()) < len(slots):
        errors.append("insufficient_linked_sockets")
    if any("color" in slot for slot in slots):
        colors = [slot["color"] for slot in slots]
        if groups is None or colors not in [g.split("-") for g in groups[1].split()]:
            errors.append("fixed_socket_colors")
        if "matching_socket_quality_bonus" not in task and (
                sockets is None or len(sockets) != len(occupied) or any(
                    slot["color"] != "W" and {"R": 1, "G": 2, "B": 3}.get(slot["color"]) != gem.get("color")
                    for (_, slot, _), gem in zip(occupied, sockets))):
            errors.append("physical_gem_socket_color")
    return errors
