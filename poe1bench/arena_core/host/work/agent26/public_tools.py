"""Participant-only catalog and scenario observations for the fixed-gear PoE arena."""
from collections import deque
from copy import deepcopy
import re

from poe1bench.arena_core import masking


MECHANICS = {
    "shadow": "Spark of the Nova via fixed High-Impact Mine. Score the one-hit Spark part; no manual charges or extra projectile hits. Fund mine throwing and reservation for ten seconds. The resource schedule may spend finite mana-flask charges.",
    "templar": "Holy Flame Totem. Score primary hit DPS across totems that can be deployed from zero and maintained for ten further seconds. Pay placement and replacement costs. No manual charges or ailments.",
    "ranger": "Normal Ice Shot, direct Arrow part at distance 40, with its fixed Faster Attacks imbue. Fund ten seconds of attacks with available resources, including finite mana-flask charges. No separate cone, return, clone or manual ailment damage is added.",
}

NODE_TYPES = ("Normal", "Notable", "Keystone", "Mastery", "Socket", "ClassStart", "AscendClassStart")


def _function(name, description, properties, required=()):
    return {"type": "function", "function": {
        "name": name,
        "description": description,
        "parameters": {"type": "object", "properties": properties, "required": list(required),
                       "additionalProperties": False},
    }}


def schemas():
    return [
        _function("observe_task", "Read the active arena's scoring rules, defense floors, point and gem-slot budgets, class start, legal ascendancies, and required jewel locations.", {
            "include_gear": {"type": "boolean", "description": "Also include full fixed item and jewel modifier text."},
        }),
        _function("search_catalog", "Search native passive-node or support-gem names and game stat text. All query words match; empty query lists entries. Pagination and node proximity use no PoB evaluation.", {
            "kind": {"type": "string", "enum": ["node", "support"]},
            "query": {"type": "string", "maxLength": 160},
            "ascendancy": {"type": "string", "description": "Nodes only. Use an offered ascendancy name or ordinary for the main tree."},
            "node_type": {"type": "string", "enum": list(NODE_TYPES)},
            "near": {"type": "integer", "description": "Nodes only. Order matches by graph hops from this public node ID."},
            "max_hops": {"type": "integer", "minimum": 0, "description": "Limit reach when near is present."},
            "selectable_only": {"type": "boolean", "description": "Supports only. Default true returns supports selectable for this task."},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
            "limit": {"type": "integer", "minimum": 1, "maximum": 40, "default": 12},
        }, ("kind",)),
        _function("inspect_entry", "Inspect a native node and its neighbors/mastery effects, or a named support's level-specific stats, mana multipliers and quality effects.", {
            "kind": {"type": "string", "enum": ["node", "support"]},
            "key": {"type": "string", "description": "Decimal node ID or full support name from search_catalog.", "maxLength": 160},
        }, ("kind", "key")),
    ]


def _text_words(text):
    # These stems unite common spellings in native modifier text and gem stat IDs.
    words = re.findall(r"[a-z0-9]+", text.casefold())
    return {re.sub(r"^(suppress|resist|reserv|projectil|crit)[a-z]*$", r"\1", w).removesuffix("s")
            for w in words}


def canonical_support_name(name, supports):
    """Accept a literal inventory suffix only for an identified catalog gem."""
    if not isinstance(name, str) or name in supports or not name.endswith(" Support"):
        return name
    short_name = name.removesuffix(" Support")
    if short_name.endswith(" Support") or short_name not in supports:
        return name
    support = supports[short_name]
    gem_id = support.get("gem_id")
    variant_id = support.get("variant_id")
    if not (isinstance(gem_id, str) and re.fullmatch(r"Metadata/Items/Gems/SupportGem[A-Za-z0-9_]+", gem_id)
            and isinstance(variant_id, str) and re.fullmatch(r"Support[A-Za-z0-9_]+", variant_id)):
        return name
    owners = sum(
        entry.get("gem_id") == gem_id or entry.get("variant_id") == variant_id
        for entry in supports.values()
    )
    return short_name if owners == 1 else name


class PublicTools:
    schemas = staticmethod(schemas)

    def __init__(self, case, task, graph, supports, effects):
        self.case = case
        self.g1 = False
        self.g2 = False
        self.routes = False
        self.attribute_facts = False
        if case not in MECHANICS or not task.get("defense_floors"):
            raise ValueError("Provide an arena and its explicit public defense_floors.")
        self.task = task
        self.nodes = {n["id"]: n for n in graph["nodes"]}
        self.start = graph["start_id"]
        self.asc = graph["ascendancies"]
        self.supports = supports
        self.effects = effects
        self.support_names = {name.casefold(): name for name in supports}
        self.fixed = {slot["fixed"] for slot in task["slots"] if slot["fixed"]}
        if case == "ranger":
            self.fixed.add("Faster Attacks")
        self.node_index = {}
        for i, n in self.nodes.items():
            lines = [n["name"], n["type"], *n.get("stats", ())]
            for o in n.get("mastery_options", ()):
                lines.extend(o["stats"])
            self.node_index[i] = _text_words(" ".join(lines))
        self.support_index = {name: _text_words(" ".join([name, s["tags"], s["description"], *s.get("stat_names", ())]))
                              for name, s in supports.items()}
        effect_text = [line for n in self.nodes.values() for line in
                       (*n.get("stats", ()), *(line for o in n.get("mastery_options", ()) for line in o["stats"]))]
        effect_text += [text for s in supports.values() for text in (s["tags"], s["description"])]
        effect_text += [n["name"] for n in self.nodes.values() if n["type"] not in masking.UNIQUE_TYPES]
        unique = {n["name"] for n in self.nodes.values() if n["type"] in masking.UNIQUE_TYPES}
        self.proper = masking.proper_words(
            {*unique, *supports, *(a["name"] for a in self.asc), *masking.SKILL_NAMES, task["skill"][0], task["class"]},
            [text for text in effect_text if text not in unique])
        # Search terms for a participant whose names are hidden: exactly the text that participant can read.
        self.nameless_nodes = {
            i: _text_words(masking.without_skill_names(" ".join(
                ([] if n["type"] in masking.UNIQUE_TYPES else [n["name"]]) + [n["type"], *n.get("stats", ()),
                 *(line for o in n.get("mastery_options", ()) for line in o["stats"])])))
            for i, n in self.nodes.items()}
        self.nameless_supports = {
            name: _text_words(masking.without_skill_names(" ".join(
                [s["tags"], s["description"], *(masking.neutral_stat_id(x, self.proper) for x in s.get("stat_names", ()))])))
            for name, s in supports.items()}

    def name_catalog(self):
        """Names and IDs for the private controller. Never part of a public reply."""
        return {"nodes": [[i, n["type"], n["name"], n.get("ascendancy")] for i, n in sorted(self.nodes.items())],
                "effects": sorted({o["id"] for n in self.nodes.values() for o in n.get("mastery_options", ())}),
                "supports": sorted(self.supports), "ascendancies": [a["name"] for a in self.asc],
                "active_effects": sorted({e["id"] for s in self.supports.values() for e in s.get("active_effects", ())}),
                "fixed_supports": sorted(self.fixed - {self.task["skill"][0]}), "class": self.task["class"],
                "skill": self.task["skill"][0], "proper_words": sorted(self.proper)}

    def observe(self, include_gear=False):
        t = self.task
        out = {"case": self.case, "patch": "3.30", "class": t["class"], "level": t["level"],
               "main_skill": t["skill"][0], "delivery": t["skill"][2],
               "encounter": "level 83 Pinnacle boss", "objective": "Maximize eligible main-skill hit DPS.",
               "scoring_mechanics": MECHANICS[self.case], "defense_floors": t["defense_floors"],
               "class_start_id": self.start, "ascendancies": self.asc,
               "point_budget": {"regular": t["points"][0], "ascendancy": t["points"][1]},
               "main_group_slots": t["slots"], "slot_indices": "Zero-based physical sockets in order. A null fixed field is an editable support slot, at its listed base level and quality.",
               "required_jewel_socket_ids": sorted(map(int, t["fixed_jewels"])),
               "fixed_auxiliary": [{"slot": g["slot"], "gems": g["gems"]} for g in t["active_auxiliary"] if g["gems"]],
               "gear_slots": list(t["gear"])}
        if "main_skill_facts" in t:
            out["main_skill_facts"] = t["main_skill_facts"]
        if self.g1:
            out["editable_support_sockets"] = [s["index"] for s in t["slots"] if s["fixed"] is None]
        if "matching_socket_quality_bonus" in t:
            bonus = t["matching_socket_quality_bonus"]
            out["socket_color_rule"] = (
                "Any linked socket accepts a compatible gem. "
                f"Matching red, green or blue adds +{bonus} gem quality. "
                "White sockets and off-colour gems use base quality before other modifiers."
            )
        if "fixed_passive_context" in t:
            out["fixed_passive_context"] = t["fixed_passive_context"]
        if include_gear:
            out["gear"] = dict(t["gear"])
            out["jewels_by_socket"] = dict(t["fixed_jewels"])
        return deepcopy(out)

    def _node_card(self, n):
        card = {"id": n["id"], "name": n["name"], "type": n["type"],
                "ascendancy": n.get("ascendancy"), "stats": list(n.get("stats", ()))}
        if self.g2:
            field = {"ClassStart": None, "AscendClassStart": None, "Mastery": "masteries"}
            card["target_field"] = field.get(n["type"], "asc_goals" if n.get("ascendancy") else "goals")
        return card

    def _selectable(self, name):
        return self.supports[name]["compatible"] and name not in self.fixed

    def _support_card(self, name):
        s = self.supports[name]
        result = {"name": name, "color": s["color"], "tags": s["tags"], "description": s["description"],
                  "selectable": self._selectable(name)}
        if "matching_socket_quality_bonus" in self.task:
            result["quality_bonus_sockets"] = [
                slot["index"] for slot in self.task["slots"]
                if slot["fixed"] is None and slot["color"] == s["color"]
            ] if result["selectable"] and s["color"] in ("R", "G", "B") else []
        elif "color" in self.task["slots"][0]:
            result["matching_editable_sockets"] = [
                slot["index"] for slot in self.task["slots"]
                if slot["fixed"] is None and slot["color"] in ("W", s["color"])
            ] if result["selectable"] else []
        if self.attribute_facts:
            result["attribute_requirements_by_base_level"] = deepcopy(
                s["attribute_requirements_by_base_level"])
        if self.routes:
            levels = self.effects.get(name,{}).get("levels",{})
            legal_levels = {min(slot["level"],s["max_level"]) for slot in self.task["slots"]
                            if slot["fixed"] is None and "level" in slot}
            multipliers = {str(level):levels[str(level)]["mana_multiplier_percent"]
                           for level in sorted(legal_levels) if str(level) in levels
                           and "mana_multiplier_percent" in levels[str(level)]}
            if multipliers:
                result["listed_mana_multiplier_percent_by_base_level"] = multipliers
            # Many descriptions only say what a gem supports. State the effect so its name is not the only clue.
            result["effects_by_base_level"] = {str(level):deepcopy(levels[str(level)]["stats"])
                                               for level in sorted(legal_levels) if str(level) in levels}
        return result

    def _distances(self, start, bound):
        found = {start: 0}
        queue = deque([start])
        while queue:
            i = queue.popleft()
            n = self.nodes[i]
            if found[i] >= bound or (n["type"] == "Mastery" and i != start):
                continue
            for j in n["neighbors"]:
                if j in self.nodes and j not in found and self.nodes[j].get("ascendancy") == n.get("ascendancy"):
                    found[j] = found[i] + 1
                    queue.append(j)
        return found

    def search(self, a, *, paid_distances=None, max_added_points=None, support_socket=None, match_names=True):
        kind = a["kind"]
        support_index = self.support_index if match_names else self.nameless_supports
        node_index = self.node_index if match_names else self.nameless_nodes
        if support_socket is not None and kind != "support":
            raise ValueError("Physical socket filtering applies only to support gems")
        query = a.get("query", "").strip()
        terms = _text_words(query)
        offset, limit = a.get("offset", 0), a.get("limit", 12)
        if kind == "support":
            if any(k in a for k in ("ascendancy", "node_type", "near", "max_hops")):
                raise ValueError("Node filters apply only to kind=node.")
            found = [n for n in self.supports if (not a.get("selectable_only", True) or self._selectable(n))
                     and terms <= support_index[n]]
            if support_socket is not None:
                slot = next((slot for slot in self.task["slots"]
                             if slot["index"] == support_socket and slot["fixed"] is None),None)
                if slot is None:
                    raise ValueError("Use an editable physical support socket ID from observe_task")
                found = [name for name in found if self._selectable(name)]
                color = slot.get("color")
                if color not in (None,"W") and "matching_socket_quality_bonus" not in self.task:
                    found = [name for name in found if self.supports[name]["color"] == color]
            found.sort(key=lambda name: (name.casefold() != query.casefold(), name.casefold()))
            page = [self._support_card(n) for n in found[offset:offset+limit]]
        else:
            if "selectable_only" in a:
                raise ValueError("selectable_only applies only to kind=support.")
            lane = a.get("ascendancy")
            if lane is not None and lane not in {"ordinary", *(item["name"] for item in self.asc)}:
                raise ValueError("Unknown ascendancy. See observe_task for available names.")
            if "max_hops" in a and "near" not in a:
                raise ValueError("max_hops requires a near node ID.")
            distances = paid_distances
            if max_added_points is not None:
                distances = {node:cost for node,cost in distances.items() if cost <= max_added_points}
            if "near" in a:
                if a["near"] not in self.nodes:
                    raise ValueError("Unknown near node ID.")
                distances = self._distances(a["near"], a.get("max_hops", len(self.nodes)))
            found = [i for i,n in self.nodes.items() if terms <= node_index[i]
                     and (lane is None or lane == (n.get("ascendancy") or "ordinary"))
                     and ("node_type" not in a or a["node_type"] == n["type"])
                     and (not self.g2 or "node_type" in a or n["type"] not in {"ClassStart","AscendClassStart"})
                     and (distances is None or i in distances)]
            found.sort(key=lambda i: (distances[i] if distances is not None else 0,
                                      self.nodes[i]["name"].casefold() != query.casefold(),
                                      self.nodes[i]["name"].casefold(), i))
            page = [self._node_card(self.nodes[i]) for i in found[offset:offset+limit]]
            if distances is not None:
                for item in page:
                    distance_key = "additional_paid_points" if paid_distances is not None else "graph_hops"
                    item[distance_key] = distances[item["id"]]
        result = {"kind": kind, "total": len(found), "offset": offset,
                  "next_offset": offset+len(page) if offset+len(page) < len(found) else None, "entries": page}
        if support_socket is not None:
            result["socket"] = support_socket
            result["socket_color"] = slot.get("color")
        return result

    def inspect(self, kind, key):
        if kind == "node":
            if not key.isascii() or not key.isdecimal() or int(key) not in self.nodes:
                raise ValueError("Unknown node ID.")
            n = self.nodes[int(key)]
            out = self._node_card(n)
            out["neighbors"] = [self._node_card(self.nodes[j]) for j in sorted(n["neighbors"]) if j in self.nodes]
            if "mastery_options" in n:
                out["mastery_options"] = deepcopy(n["mastery_options"])
            return out
        name = self.support_names.get(key.casefold())
        if name is None:
            raise ValueError("Unknown support name.")
        s = self.supports[name]
        out = self._support_card(name)
        out.update({"type_compatible_with_main": s["compatible"], "fixed_in_scenario": name in self.fixed,
                    "max_natural_level": s["max_level"], "active_effects": deepcopy(s.get("active_effects", [])),
                    "stat_names": list(s["stat_names"])})
        gem = self.effects[name]
        out.update({"levels_by_slot_base_level": deepcopy(gem["levels"]),
                    "quality_stats_per_percent": deepcopy(gem["quality_stats_per_percent"])})
        return out

    def call(self, name, args):
        definitions = {s["function"]["name"]: s["function"]["parameters"] for s in schemas()}
        if name not in definitions:
            raise ValueError("Unknown public tool.")
        spec = definitions[name]
        if not isinstance(args, dict) or set(args)-spec["properties"].keys() or set(spec["required"])-args.keys():
            raise ValueError("Arguments do not match the public tool schema.")
        for k,v in args.items():
            field = spec["properties"][k]
            typ = {"integer": int, "boolean": bool, "string": str}[field["type"]]
            if type(v) is not typ or ("enum" in field and v not in field["enum"]):
                raise ValueError(f"Invalid {k}.")
            if ("minimum" in field and v < field["minimum"]) or ("maximum" in field and v > field["maximum"]):
                raise ValueError(f"{k} outside the allowed range.")
            if typ is str and len(v) > field.get("maxLength", 160):
                raise ValueError(f"{k} too long.")
        if name == "observe_task":
            return self.observe(**args)
        if name == "inspect_entry":
            return self.inspect(**args)
        return self.search(args)
