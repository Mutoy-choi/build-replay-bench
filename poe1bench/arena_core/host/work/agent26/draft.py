"""Build a contestant's explicit public draft and grade the resulting XML in native PoB."""
import hashlib
import importlib
import json
from math import floor, isfinite
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = next(p for p in HERE.parents if (p / "work/raw26_common/setup_raw.py").is_file())
sys.path.insert(0, str(ROOT / "work/raw26_common"))
from audit import audit, audit_fixed_xml
from graph import Graph
from setup_raw import CASES, REPO, episode, fixture, save
from supports import fix_main

GRADERS = {"shadow": "shadow_minimum", "templar": "min_templar", "ranger": "grade_ranger"}
ACTION_KEYS = {"ascendancy", "before_jewels", "goals", "asc_goals", "masteries", "supports", "exact_nodes"}
START_TYPES = {"ClassStart", "AscendClassStart"}


@lru_cache(maxsize=1)
def check_pob_version():
    revision = subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True).strip()
    dirty = subprocess.check_output(
        ["git", "-C", str(REPO), "diff", "HEAD", "--name-only", "--", "src", "runtime"], text=True
    ).strip()
    if dirty or revision != episode.COMMIT:
        raise RuntimeError("PoB source differs from the pinned clean 3.30 release")


def _finite(value):
    return type(value) in (int,float) and isfinite(value)


def state_hash(case, plan, names):
    payload = [case, plan["ascendancy"], sorted(plan["nodes"]), sorted(plan["masteries"].items()), names]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


class Draft:
    """Stateless previews; the host owns draft persistence, PoB quota and duplicate accounting."""

    def __init__(self, case, task, graph, supports, floors, *, g2=False, resource_feedback=False):
        if case not in CASES:
            raise ValueError("Unknown case")
        self.case = case
        self.g2 = g2
        self.resource_feedback = resource_feedback
        self.floors = dict(floors)
        self.task = dict(task, floors=self.floors, support_caps={n:v["max_level"] for n,v in supports.items()})
        self.tree = graph
        self.graph = Graph(graph, self.task)
        self.supports = supports
        self.slots = [s for s in task["slots"] if s["fixed"] is None]
        fixed = {s["fixed"] for s in task["slots"] if s["fixed"]}
        if case == "ranger":
            fixed.add("Faster Attacks")
        self.selectable = {n for n,v in supports.items() if v["compatible"] and n not in fixed}

    def attributes(self, state):
        """Static attribute preview for the pinned, fixed-gear synthetic tasks.

        The unallocated fixture supplies base and fixed gem/item requirements.
        Paid tree and chosen mastery text provide unconditional flat and increased
        attributes (including the one per-allocated-mastery modifier). No candidate
        calculation, defensive statistic, or damage estimate is performed.
        An unmet requirement also lists every chosen gem that needs more than the
        draft has.
        """
        keys = ("Str", "Dex", "Int")
        flat = dict(self.task["base_attributes"])
        increased = dict.fromkeys(keys, 0)
        required = dict(self.task["fixed_attribute_requirements"])
        plan = state["plan"]
        nodes = self.graph.nodes
        selected = {int(site): effect for site, effect in plan["masteries"].items()
                    if int(site) in plan["nodes"] and any(
                        option["id"] == effect for option in nodes[int(site)].get("mastery_options", ()))}
        stats = []
        for node_id in plan["nodes"]:
            node = nodes[node_id]
            stats.extend(node.get("stats", ()))
            for option in node.get("mastery_options", ()):
                if selected.get(node_id) == option["id"]:
                    stats.extend(option["stats"])
        for line in stats:
            bonus = re.fullmatch(r"([+-]\d+) to (.+?)( per Allocated Mastery Passive Skill)?", line)
            percent = re.fullmatch(r"(\d+)% increased (?:all )?(.+)", line)
            if bonus:
                amount = int(bonus[1]) * (len(selected) if bonus[3] else 1)
                targets, increments = bonus[2], flat
            elif percent:
                amount, targets, increments = int(percent[1]), percent[2], increased
            else:
                continue
            targets = targets.removeprefix("all ")
            names = targets.replace(" and ", ", ").split(", ")
            attrs = {"Strength": "Str", "Dexterity": "Dex", "Intelligence": "Int"}
            for key in keys if targets == "Attributes" else [attrs[n] for n in names if n in attrs]:
                increments[key] += amount
        needs = {key: [] for key in keys}
        for slot, name in zip(self.slots, state["action"]["supports"]):
            if not isinstance(name, str) or name not in self.supports:
                continue
            support = self.supports[name]
            level = min(slot["level"], support["max_level"])
            for key, amount in support["attribute_requirements_by_base_level"][str(level)].items():
                required[key] = max(required[key], amount)
                needs[key].append((name, amount))
        result = {}
        for key in keys:
            value = max(0, floor(flat[key] * (1 + increased[key] / 100) + 0.5))
            result[key] = {"value": value, "required": required[key]}
            if value < required[key]:
                result[key]["gems"] = [name for name, amount in needs[key] if amount > value]
        return result

    def blank(self):
        return self.plan({})

    def _empty_plan(self):
        return {"ascendancy":None, "asc_id":0, "nodes":[], "masteries":{},
                "points_used":[0,0], "missing_jewels":list(self.graph.jewels)}

    def _exact_plan(self, ascendancy, paid, masteries, errors):
        nodes = self.graph.nodes
        branch = self.graph.asc[ascendancy]
        if len(set(paid)) != len(paid):
            errors.append("duplicate_exact_node")
        unknown = sorted(set(paid) - nodes.keys())
        if unknown:
            errors.append(f"unknown_exact_nodes:{unknown}")
        known = set(paid) & nodes.keys()
        for i in sorted(known):
            if nodes[i]["type"] in START_TYPES or nodes[i].get("ascendancy") not in (None,ascendancy):
                errors.append(f"wrong_branch_or_free_start:{i}")
        starts = {self.graph.start, branch["start_id"]}
        reached = set(starts)
        stack = list(starts)
        while stack:
            i = stack.pop()
            if nodes[i]["type"] != "Mastery":
                for j in self.graph.edges[i]:
                    if j in known and j not in reached and nodes[j].get("ascendancy") == nodes[i].get("ascendancy"):
                        reached.add(j)
                        stack.append(j)
        disconnected = sorted(known - reached)
        if disconnected:
            errors.append(f"unconnected_exact_nodes:{disconnected}")
        normal = sum(nodes[i].get("ascendancy") is None for i in known)
        costs = [normal, len(known)-normal]
        if any(n>b for n,b in zip(costs, self.task["points"])):
            errors.append(f"point_budget_exceeded:{costs}")
        sites = {i for i in known if nodes[i]["type"]=="Mastery"}
        if sites != masteries.keys():
            errors.append(f"mastery_site_mismatch:{sorted(sites.symmetric_difference(masteries))}")
        if len(set(masteries.values())) != len(masteries):
            errors.append("duplicate_mastery_effect")
        for i in sorted(sites & masteries.keys()):
            if masteries[i] not in {o["id"] for o in nodes[i].get("mastery_options",[])}:
                errors.append(f"invalid_mastery_effect:{i}:{masteries[i]}")
        return {"ascendancy":ascendancy,"asc_id":branch["id"],"nodes":sorted(known),
                "masteries":{str(i):e for i,e in masteries.items()},"points_used":costs,
                "missing_jewels":sorted(set(self.graph.jewels)-known)}

    def plan(self, args):
        """Full replacement inputs. Goal mode automatically connects targets. Exact mode buys only named nodes."""
        errors = []
        if not isinstance(args,dict):
            errors.append("draft_must_be_an_object")
            args = {}
        extra = sorted(set(args)-ACTION_KEYS)
        if extra:
            errors.append(f"unknown_draft_fields:{extra}")
        action = {"ascendancy":args.get("ascendancy")}
        for key in ("before_jewels","goals","asc_goals","masteries","supports","exact_nodes"):
            if key=="exact_nodes" and key not in args:
                continue
            value = args.get(key,[])
            if not isinstance(value,list):
                errors.append(f"expected_list:{key}")
                value = []
            if key in ("before_jewels","goals","asc_goals","exact_nodes") and any(type(i) is not int for i in value):
                errors.append(f"expected_integer_ids:{key}")
                value = [i for i in value if type(i) is int]
            action[key] = value
        plan = self._empty_plan()
        rejected_targets = []
        # Preserve each lane's ordering for already-correct calls. Requests
        # made in either lane can name a paid node from the other lane.
        # before_jewels is a separate routing phase, not another lane.
        if "exact_nodes" not in action:
            goals, asc_goals = [], []
            for node_id in action["goals"] + action["asc_goals"]:
                node = self.graph.nodes.get(node_id)
                (asc_goals if node and node.get("ascendancy") else goals).append(node_id)
            action["goals"] = list(dict.fromkeys(goals))
            action["asc_goals"] = list(dict.fromkeys(asc_goals))
        masteries = {}
        for m in action["masteries"]:
            if not (isinstance(m,dict) and set(m)=={"site","effect"} and
                    type(m["site"]) is int and type(m["effect"]) is int):
                errors.append("mastery_requires_integer_site_and_effect")
                continue
            if m["site"] in masteries:
                if "exact_nodes" in action:
                    errors.append(f"repeated_mastery_site:{m['site']}")
                else:
                    rejected_targets.append({"id":m["site"],"reason":"repeated_mastery_site"})
                continue
            masteries[m["site"]] = m["effect"]
        asc = action["ascendancy"]
        if not isinstance(asc,str) or asc not in self.graph.asc:
            errors.append("choose_a_public_ascendancy:" + ",".join(sorted(self.graph.asc)))
        elif "exact_nodes" in action:
            if any(action[s] for s in ("before_jewels","goals","asc_goals")):
                errors.append("use_exact_nodes_or_goal_routing")
            plan = self._exact_plan(asc,action["exact_nodes"],masteries,errors)
        else:
            routed = self.graph.build(asc,action["goals"],action["asc_goals"],masteries,action["before_jewels"])
            plan = {k:routed[k] for k in plan}
            # A target that cannot be bought is reported once. The saved action holds only what was
            # bought, so a rejected request cannot return in a later edit.
            bought = set(plan["nodes"])
            rejected_targets += [{"id":i,"reason":why} for i,why in routed["rejected"]
                                 if why != "unreachable_or_over_budget" or i not in bought]
            action["before_jewels"] = routed["accepted_before_jewels"]
            for key in ("goals","asc_goals"):
                action[key] = [i for i in action[key] if i in bought]
            action["masteries"] = [{"site":int(i),"effect":e} for i,e in plan["masteries"].items()]
        if asc and plan["missing_jewels"]:
            errors.append(f"missing_required_jewel_sockets:{plan['missing_jewels']}")
        # An empty socket is legal. A name that cannot go in leaves its socket empty and is reported.
        requested, names, gem_issues = action["supports"], [], []
        for i,slot in enumerate(self.slots):
            name = requested[i] if i < len(requested) else ""
            color = slot.get("color")
            if name == "":
                reason = "empty"
            elif not isinstance(name,str) or name not in self.selectable:
                reason = "unavailable"
            elif name in names:
                reason = "duplicate"
            elif ("matching_socket_quality_bonus" not in self.task and color not in (None, "W")
                    and color != self.supports[name]["color"]):
                reason = "wrong_color"
            else:
                reason = None
            names.append("" if reason else name)
            if reason not in (None, "empty"):
                gem_issues.append({"socket":slot["index"],"reason":reason,"name":str(name)})
        gem_issues.extend({"socket":"extra","reason":"no_such_socket","name":name}
                          for name in requested[len(self.slots):] if isinstance(name,str))
        action["supports"] = names
        ordinary_targets = set(action["before_jewels"] + action["goals"] + action["asc_goals"]) | masteries.keys()
        connector_nodes = [] if "exact_nodes" in action else sorted(set(plan["nodes"]) - ordinary_targets)
        return {"action":action,"plan":plan,"errors":errors,"ready":not errors,
                "rejected_targets":rejected_targets,"gem_issues":gem_issues,
                "fingerprint":state_hash(self.case,plan,names) if not errors else None,
                "routing":{"mode":"exact" if "exact_nodes" in action else "shortest_paths",
                           "required_jewel_sockets":self.graph.jewels,"connector_nodes":connector_nodes}}

    def _compile_xml(self, plan, names):
        # The organizer fixture supplies fixed items, auxiliary skills and settings only.
        # Every mutable gem and every paid tree/mastery/ascendancy field is overwritten.
        base, idx = fixture(self.case)
        root = episode.apply_plan(base,idx,[s["index"] for s in self.slots],names,plan)
        group = episode.active(root,"Skills","SkillSet").findall("Skill")[idx-1]
        gems = group.findall("Gem")
        for s,name in zip(self.slots,names,strict=True):
            if name:
                gems[s["index"]].set("level",str(min(s["level"],self.supports[name]["max_level"])))
        fix_main(group,self.task["skill"][0],self.supports)
        expected = [g.get("nameSpec") for g in gems if g.get("nameSpec")!=self.task["skill"][0]]
        for tag in ("Notes","Calcs","Import"):
            for el in root.findall(tag):
                root.remove(el)
        build = root.find("Build")
        for el in list(build):
            if el.tag in ("PlayerStat","MinionStat","FullDPSSkill"):
                build.remove(el)
        return base,idx,ET.tostring(root,encoding="utf-8",xml_declaration=True),expected

    def resource_view(self, native):
        mana = native["mana"]
        if self.case == "ranger":
            view = {"mana_unreserved":mana.get("initial"), "mana_cost_per_attack":mana.get("cost"),
                    "paid_attacks":mana.get("paid"), "planned_attacks":mana.get("planned")}
            if self.resource_feedback:
                window = mana.get("window", {})
                timeline = window.get("timeline", ())
                if mana.get("passed") is False and timeline and not timeline[-1]["paid"]:
                    row = timeline[-1]
                    view["blocked_attack"] = {"sequence":row["n"],"time":row["t"],"available":row["before"],
                                              "base_cost":{pool:window[pool+"_cost"] for pool in ("mana","life","es")},
                                              "energy_shield_can_pay_mana":bool(native["native"].get("eb"))}
                if "error" in window:
                    view["unresolved_reason"] = window["error"]
            return view
        if self.case == "templar":
            opening = (native.get("native_states") or [{}])[0]
            fields = ("ManaUnreserved","ManaCost","LifeCost","ESCost","TotemPlacementTime","TotemDuration")
            view = {"opening":{key:opening[key] for key in fields if key in opening},
                    "paid_placements":mana.get("placements")}
            if self.resource_feedback:
                view["tested_totem_counts"] = [
                    {key:row[key] for key in ("count","rotation_pass","reason","below","unresolved") if key in row}
                    for row in native.get("tested_counts", ())
                ]
            return view
        without_flask = mana.get("bounds",{}).get("off",{})
        fields = ("native_zero_mine_pool","pool","cost","net_regen")
        return {"no_flask":{key:without_flask[key] for key in fields if key in without_flask},
                "held_mines":mana.get("held_live_mines"), "paid_throws":mana.get("actions_paid"),
                "planned_throws":mana.get("actions_planned")}

    def evaluate(self, state, directory):
        """Recompile the stored action; XML and full native records stay in the organizer directory."""
        # Re-run the compiler rather than accepting mutable XML, a plan or a hash from a participant.
        args = state.get("action") if isinstance(state,dict) else None
        compiled = self.plan(args)
        invalid_preview = isinstance(state,dict) and state.get("ready") is False
        if not compiled["ready"] or invalid_preview:
            errors = compiled["errors"] or state.get("errors",[]) or ["draft_not_ready"]
            return {"status":"invalid","eligible_dps":None,"raw_dps":None,"defense":{},"mana":{},
                    "errors":errors,"fingerprint":None,"native_call":False}
        check_pob_version()
        plan = compiled["plan"]
        base,idx,blob,expected = self._compile_xml(plan,compiled["action"]["supports"])
        dest = Path(directory)
        dest.mkdir(parents=True,exist_ok=True)
        xml_path = dest / "candidate.xml"
        xml_path.write_bytes(blob)
        sys.path.insert(0,str(ROOT / ("work/min26_"+self.case)))
        grader = importlib.import_module(GRADERS[self.case])
        timing_variable = "POE_ARENA_POB_TIMING"
        previous = os.environ.get(timing_variable)
        if self.g2:
            os.environ[timing_variable] = str((dest/"pob-timing.json").resolve())
        try:
            native = grader.evaluate(xml_path,self.floors)
        finally:
            if self.g2:
                if previous is None:
                    os.environ.pop(timing_variable, None)
                else:
                    os.environ[timing_variable] = previous
        save(dest/"native.json",native)
        issues = audit(self.case,self.task,self.tree,plan,expected,native)
        issues.extend(audit_fixed_xml(base,xml_path,idx,self.task,self.supports))
        status = "fail" if issues else native["status"]
        errors = [*native["failures"],*native.get("unresolved",[]),*issues]
        non_summary = {"events","actions","window","bounds","mana_only_diagnostic"}
        result = {"status":status,"eligible_dps":native["raw_dps"] if status=="pass" else None,
                  "raw_dps":native["raw_dps"],"defense":native["defense"],
                  "deficits":{k:round(v-native["defense"][k],6) for k,v in self.floors.items() if k in native["defense"] and v>native["defense"][k]+1e-7},
                  "mana":{k:v for k,v in native["mana"].items() if k not in non_summary},
                  "errors":errors,"fingerprint":compiled["fingerprint"],"native_call":True}
        if os.environ.get("POE_ARENA_RULESET") == "g1":
            attributes=native.get("attributes")
            if attributes is None:
                stats=native.get("native",{}).get("stats",{})
                if self.case=="templar":
                    states=native.get("native_states",[])
                    stats=states[0] if states else {}
                attributes={key:{"value":stats.get(key),"required":stats.get("Req"+key)}
                            for key in ("Str","Dex","Int") if _finite(stats.get(key))}
            result["requirements"]={key:{field:number for field,number in attributes[key].items() if _finite(number)}
                                    for key in ("Str","Dex","Int") if key in attributes}
        result["inactive_supports"] = [gem["name"] for gem in native.get("supports") or [] if not gem["applied"]]
        if "life" in native:
            result["life"] = {k:v for k,v in native["life"].items() if k not in non_summary | {"native_states"}}
        if self.g2:
            result["resource"] = self.resource_view(native)
        if self.resource_feedback:
            result["unresolved"] = native.get("unresolved", [])
        save(dest/"grade.json",result)
        return result
