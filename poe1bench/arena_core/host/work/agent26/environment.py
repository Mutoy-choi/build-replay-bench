"""A JSON Lines tool server for one blank-start Path of Exile optimization episode."""
import copy
import json
import math
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft7Validator
from poe1bench.arena_core.assets import CATALOG_ROUTES, LEGACY_CATALOG_ROUTES, SAFETY_SECONDS, STATEFUL_ROUTES
from poe1bench.arena_core.public_request import IntegerToolValidator
from draft import Draft
from public_tools import PublicTools, canonical_support_name, schemas as public_schemas

HERE=Path(__file__).resolve().parent
ROOT=next(p for p in HERE.parents if (p/"outputs/poe1-raw-defense").is_dir())
RELEASE="poe1-agent-3.30-v0.1"
PIN="a41fec6c20f822a658ae5df1273e8c69d5969bac"
CASES=("shadow","templar","ranger")
EVAL_LIMIT=12
ACTION_LIMIT=120
SCENARIO_CODES = {"main_skill_or_scenario", "wrong_scenario_or_damage_actor", "scenario", "skill_role"}
SCENARIO_HELP = ("A gem changed who or what uses the main skill, for example a totem, trap, mine or trigger. "
                 "The plan no longer matches scoring_mechanics. Replace that gem with edit_build.")
INACTIVE_HELP = ("A gem in inactive_supports does not work with the main skill or with another gem in this group. "
                 "Replace one of them with edit_build.")
PROMPT="""Design an endgame build from an empty passive tree for the assigned class, fixed main skill, equipment, jewels and level. Choose the ascendancy, passive tree, mastery effects and all unlocked supports yourself. The goal is the highest single-target main-skill hit DPS you can submit while meeting every defense minimum and the 10-second resource check. Use only the provided tools. You choose what to look up, what to try next, whether to branch, and which measured candidate to submit. You have 12 evaluation tickets and 120 total tool calls including submission. Read and draft calls cost no evaluation tickets. Any evaluate request, including an invalid or duplicate request, costs a ticket while one remains. A pass is required for positive score. Finish with submit_build for a measured candidate. The game schema, not the model's own estimate, determines DPS."""
def read(path): return json.loads(path.read_bytes())
def write(path,data): path.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf-8")
REPLY_FORMAT = ('Answer with exactly one JSON object and nothing else, for example '
                '{"name": "observe_task", "arguments": {}}. A tool\'s own fields go inside "arguments".')
REPLY_PROBLEMS = {
    "empty_reply": "it was empty",
    "json_decode_failed": "it holds no complete JSON object",
    "several_actions": "it holds more than one JSON object",
    "action_name_missing": "it names no tool",
    "action_fields_unexpected": 'it has fields outside "arguments"',
    "arguments_not_object": '"arguments" is not a JSON object',
}
def argument_problem(problem):
    """Say which field is wrong and why. The quoted value is cut, never the reason."""
    where = "".join(f"[{part}]" if isinstance(part,int) else f".{part}" for part in problem.absolute_path).lstrip(".")
    kind, limit, value = problem.validator, problem.validator_value, problem.instance
    if kind in ("maxItems","minItems"):
        reason = f"has {len(value)} items, {'at most' if kind == 'maxItems' else 'at least'} {limit} allowed"
    elif kind in ("maxLength","minLength"):
        reason = f"has {len(value)} characters, {'at most' if kind == 'maxLength' else 'at least'} {limit} allowed"
    elif kind in ("type","enum"):
        allowed = limit if kind == "type" else "one of " + ", ".join(map(str,limit))
        reason = f"must be {allowed}, not {json.dumps(value)[:60]}"
    else:
        reason = problem.message
        if len(reason) > 300:  # jsonschema puts the value first and the reason last.
            reason = f"{reason[:60]} ... {reason[-200:]}"
    return f"invalid arguments: {where + ': ' if where else ''}{reason}"


def obj(props,required=()):
    return {"type":"object","properties":props,"required":list(required),"additionalProperties":False}
def text_field(description): return {"type":"string","description":description}
def ints(description):
    return {"type":"array","items":{"type":"integer","minimum":0},"maxItems":180,"description":description}
def fn(name,description,parameters):
    return {"type":"function","function":{"name":name,"description":description,"parameters":parameters}}

def toolspec():
    id_field=text_field("A draft id from this episode, initially d0.")
    masteries={"type":"array","items":obj({"site":{"type":"integer"},"effect":{"type":"integer"}},["site","effect"]),"maxItems":125}
    return public_schemas()+[
        fn("plan_build","Create a numbered draft without running PoB. Set real node IDs and ordered supports directly. To revise, supply base_id and only the fields to replace. Goal mode connects requested targets and fixed jewel sockets by shortest paths. Alternatively exact_nodes supplies the complete paid tree. You may leave a draft incomplete.",obj({
          "base_id":id_field,"ascendancy":text_field("One of the class ascendancies from observe_task."),
          "before_jewels":ints("Optional ordinary waypoints to allocate before routing to fixed jewel sockets."),
          "goals":ints("Ordered ordinary passive target IDs after jewel routing."),"asc_goals":ints("Ordered ascendancy targets."),
          "exact_nodes":ints("Alternative to routing: all paid node IDs including ascendancy and allocated mastery sites, excluding free starts."),
          "masteries":masteries,"supports":{"type":"array","items":{"type":"string"},"maxItems":5,"description":"Support names in unlocked physical socket order; fixed supports are already in place."}})),
        fn("get_draft","Read any of your own drafts including chosen inputs, allocated nodes and validation messages.",obj({"draft_id":id_field},["draft_id"])),
        fn("evaluate_build","Spend one evaluation ticket. Native PoB returns hit DPS, defensive deficits, legality and ten-second resource results. Every measured candidate receives an id even if it fails.",obj({"draft_id":id_field},["draft_id"])),
        fn("submit_build","End the episode with one previously measured candidate. Passing candidates score native hit DPS. A failing candidate or no submission scores zero.",obj({"candidate_id":text_field("A measured candidate id from this episode.")},["candidate_id"]))]

class Environment:
    def __init__(self,case,folder,*,g1=False,g2=False,routes=False,interface="classic",objective=None):
        if case not in CASES: raise ValueError("unknown case")
        self.g1=g1
        self.objective=objective
        self.g2=g2
        self.routes=routes
        self.interface=interface
        self.routes_v2=interface in ("routes-v2", *STATEFUL_ROUTES)
        self.stateful_routes=interface in STATEFUL_ROUTES
        self.edit_routes=interface==CATALOG_ROUTES
        self.catalog_routes=interface in (CATALOG_ROUTES, LEGACY_CATALOG_ROUTES)
        self.case=case; self.folder=Path(folder); self.folder.mkdir(parents=True,exist_ok=True)
        if any(self.folder.iterdir()): raise ValueError("A fresh session directory is required")
        pub=ROOT/"outputs/poe1-raw-defense"/case/"public"
        task=read(pub/"task.json"); self.floors=read(ROOT/"outputs/poe1-minimum-330"/case/"criteria.json")["floors"]
        task["defense_floors"]=task["floors"]=self.floors
        graph=read(pub/"graph.json"); supports=read(pub/"supports.json")
        self.public=PublicTools(case,task,graph,supports,read(ROOT/"work/min26_templar/gem_effects.json"))
        self.drafter=Draft(case,task,graph,supports,self.floors,g2=g2,resource_feedback=self.catalog_routes)
        self.drafts={"d0":self.drafter.blank()}; self.candidates={}; self.cache={}
        self.draft_edits = {}
        self.tool_definitions=toolspec()
        self.editable_sockets=[slot["index"] for slot in task["slots"] if slot["fixed"] is None]
        self.public.attribute_facts = self.edit_routes
        self.public.g1=g1
        self.public.g2=g2
        self.public.routes=routes
        if g1:
            fields=next(tool["function"]["parameters"]["properties"] for tool in self.tool_definitions
                        if tool["function"]["name"]=="plan_build")
            positions=", ".join(map(str,self.editable_sockets))
            fields["supports"].update(maxItems=len(self.editable_sockets),description=(
                f"Up to {len(self.editable_sockets)} different support names for sockets {positions}, in that order. "
                'An empty string or a shorter list leaves sockets empty. The fixed gems are already present.'))
            next(tool["function"] for tool in self.tool_definitions if tool["function"]["name"]=="submit_build")[
                "description"]=("Close the episode by selecting one measured candidate. An eligible candidate scores its "
                    "PoB DPS, a definite failure scores zero, and an inconclusive result has no comparison score.")
        if objective:
            next(tool["function"] for tool in self.tool_definitions if tool["function"]["name"]=="submit_build")[
                "description"]=("Optional. End the session with a measured candidate ID for the G1 diagnostic. "
                                "This selection does not change the best eligible session DPS.")
        if g2:
            self.configure_g2_tools()
        if routes:
            self.configure_route_tools()
        validator=IntegerToolValidator if g1 else Draft7Validator
        self.validators={s["function"]["name"]:validator(s["function"]["parameters"]) for s in self.tool_definitions}
        self.actions=self.used=self.native=0
        self.done=False; self.status="open"; self.submitted=None; self.score=0
        self.first_pass=None
        self.log("start",self.hello())

    def configure_g2_tools(self):
        definitions = {tool["function"]["name"]: tool["function"] for tool in self.tool_definitions}
        fields = definitions["plan_build"]["parameters"]["properties"]
        fields["goals"]["description"] = "Replace ordinary paid targets. Use add_goals to keep the base targets."
        fields["asc_goals"]["description"] = "Replace paid targets of the selected ascendancy. Free starts are anchors only."
        fields["add_goals"] = ints("Append only these ordinary target IDs to a goal-mode base_id draft.")
        fields["add_asc_goals"] = ints("Append only these paid ascendancy target IDs to a goal-mode base_id draft.")
        search = definitions["search_catalog"]["parameters"]["properties"]
        search["draft_id"] = text_field("Nodes only. Rank by additional paid points from this saved draft.")
        search["max_added_points"] = {"type":"integer", "minimum":0, "description":"Nodes only. Requires draft_id."}
        search["query"]["description"] = "Search by name or stat words. Use one stat phrase at a time; all words must match."
        search["near"]["description"] = "Rank by raw graph hops from this node instead of draft_id. Increasing max_hops keeps the nearest rows first."
        search["offset"]["description"] = "Use next_offset in the preceding reply to view the next page."
        definitions["search_catalog"]["description"] = "Find passive nodes or supports. Use a short name or stat query; obtain effect details with inspect_entry."
        definitions["get_draft"]["parameters"]["properties"]["compact"] = {
            "type":"boolean","description":"Return point counts, target IDs and slotted supports without the full allocated tree."
        }
        self.tool_definitions += [fn("list_candidates", "Compare your measured candidates and the drafts used to create them.",obj({}))]

    def configure_route_tools(self):
        functions = {tool["function"]["name"]: tool["function"] for tool in self.tool_definitions}
        plan = functions["plan_build"]
        fields = plan["parameters"]["properties"]
        exact = fields.pop("exact_nodes")
        plan["description"] = (
            "Save a routed tree. Supply chosen target IDs and PoB's public graph connects them. "
            "Use base_id to preserve supports and other fields; goal arrays replace, add arrays append."
        )
        exact_fields = {key:fields[key] for key in ("base_id","ascendancy","masteries","supports")}
        exact_fields["exact_nodes"] = exact
        self.tool_definitions += [fn(
            "plan_exact_tree", "Advanced: save the full explicitly connected paid tree. "
            "For selected targets with automatic path connections, use plan_build.",
            obj(exact_fields, ["exact_nodes"]),
        )]
        search = functions["search_catalog"]
        properties = search["parameters"]["properties"]
        node_fields = {key:properties[key] for key in ("query","offset","limit","ascendancy","node_type",
                                                       "draft_id","max_added_points")}
        node_fields["queries"] = {"type":"array", "minItems":1,"maxItems":6,
                                  "items":{"type":"string","minLength":1,"maxLength":100},
                                  "description":"Optional batch of separate stat or name searches. Omit query when using queries."}
        support_fields = {key:properties[key] for key in ("query","offset","limit","selectable_only")}
        if self.routes_v2:
            support_fields["socket"] = {"type":"integer","enum":self.editable_sockets,
                                        "description":"Return gems accepted in this editable physical socket."}
            fields.pop("add_goals")
            fields.pop("add_asc_goals")
            fields["goals"]["description"] = "Replace ordinary targets with this short list. Use extend_build to append."
            plan["description"] = (
                "Save chosen routed targets, replacing the supplied goal arrays. Use extend_build to add targets "
                "to an existing routed build, and set_supports to edit one or more named sockets."
            )
            extensions = {"base_id":fields["base_id"]}
            for key in ("goals","asc_goals","before_jewels"):
                fields[key]["maxItems"] = 24
                if key != "before_jewels":
                    extensions[key] = {**fields[key], "description":"Append this short list of paid target IDs."}
                    extensions["remove_"+key] = {**fields[key], "description":
                        "Drop these current targets first. Connecting nodes that nothing else needs are refunded."}
            gem = obj({"socket":{"type":"integer","enum":self.editable_sockets},
                       "name":{"type":"string","minLength":1,"maxLength":160}},["socket","name"])
            self.tool_definitions += [
                fn("extend_build", "Append chosen IDs to a saved goal-mode build, or drop targets with remove_goals or "
                   "remove_asc_goals. The other targets and gems stay.",
                   obj(extensions,["base_id"])),
                fn("set_supports", "Select exact support names by physical socket ID on a saved draft. "
                   "Use search_supports with socket to inspect compatible choices. Other slots and the tree stay.",
                   obj({"base_id":fields["base_id"],"gems":{"type":"array","items":gem,
                                                           "minItems":1,"maxItems":len(self.editable_sockets)}},
                       ["base_id","gems"])),
            ]
        if self.edit_routes:
            self.tool_definitions = [tool for tool in self.tool_definitions
                                     if tool["function"]["name"] not in ("extend_build", "set_supports")]
            fields["goals"]["description"] = "Replace targets, ordinary or ascendancy. Use edit_build to add or remove."
            fields["asc_goals"]["description"] = "Same as goals; the host sorts both lists."
            plan["description"] = ("Save routed targets. base_id preserves omitted fields; goal arrays replace. "
                "Targets that cannot be bought are listed in rejected_targets.")
            edit_nodes = {**ints("Paid node IDs, ordinary or ascendancy."), "maxItems":24}
            mastery_edits = {**fields["masteries"], "maxItems":24,
                             "description":"Update effects by site. Remove mastery sites with remove_nodes."}
            self.tool_definitions += [fn(
                "edit_build", "Edit a saved routed or exact draft whose ascendancy plan_build or plan_exact_tree has set. Add/remove nodes, update masteries, and assign gems by socket. "
                "Routed targets reconnect; removing a routed connector switches to exact mode. Legal parts apply even if another part is rejected. A rejected gem leaves the old one in place.",
                obj({"base_id":fields["base_id"],"add_nodes":edit_nodes,"remove_nodes":edit_nodes,
                     "masteries":mastery_edits,"gems":{"type":"array","items":gem,"maxItems":len(self.editable_sockets)}},
                    ["base_id"]))]
            functions["evaluate_build"]["description"] = (
                "Ready draft: spend a ticket and return measured DPS, defense and legality. Any request that runs no "
                "measurement costs only an action. If its base was measured, report differences.")
        if self.stateful_routes:
            fields["base_id"] = text_field(
                "Use current or earlier draft ID to edit it. Omitting base_id starts a separate draft from d0.")
            exact_fields["base_id"] = fields["base_id"]
            listing = functions["list_candidates"]
            listing["description"] = (
                "List measured candidates or reread one candidate's public eligibility evidence. "
                "This does not use an evaluation ticket.")
            listing["parameters"]["properties"]["candidate_id"] = text_field("A previously measured candidate ID.")
        if self.catalog_routes and not self.edit_routes:
            support_tool = next(tool["function"] for tool in self.tool_definitions
                                if tool["function"]["name"] == "set_supports")
            support_tool["description"] += " Unique inventory names with the Support suffix are accepted."
        match_names = {"type":"boolean", "description":"Host only. False searches effect text without unique names."}
        node_fields["match_names"] = support_fields["match_names"] = match_names
        self.tool_definitions = [tool for tool in self.tool_definitions if tool["function"]["name"] != "search_catalog"]
        self.tool_definitions += [
            fn("search_passives", "Find facts about paid passives. Use stat/name phrases or an ascendancy and node_type. "
               "By default order by the added point cost from d0; set draft_id to count from a saved tree. "
               "Use queries to look up multiple independent phrases in one action.", obj(node_fields)),
            fn("search_supports", "Look up support names, tags and gem effects using short query phrases. "
               "Use next_offset for a new page.", obj(support_fields)),
            fn("list_next_passives", "List the unallocated passives a saved draft can reach next, nearest first, with the "
               f"points each costs and the connecting nodes that plan_build or {'edit_build' if self.edit_routes else 'extend_build'} would buy on the way. "
               "Covers the main tree and the draft's chosen ascendancy. Spends no evaluation ticket.",
               obj({"draft_id":text_field("A draft id from this episode, initially d0."),
                    "max_points":{"type":"integer","minimum":1,"maximum":10,"default":1,
                                  "description":"Greatest total cost including connecting nodes. 1 lists direct neighbors."},
                    "ascendancy":text_field("Use ordinary for the main tree or the draft's chosen ascendancy. Omit for both."),
                    "node_type":{"type":"string","enum":["Normal","Notable","Keystone","Mastery","Socket"]},
                    "offset":{"type":"integer","minimum":0,"default":0},
                    "limit":{"type":"integer","minimum":1,"maximum":40,"default":20}},["draft_id"])),
        ]

    @lru_cache(maxsize=8)
    def draft_distances(self, draft_id):
        return self.drafter.graph.draft_distances(self.drafts[draft_id]["plan"],
                                                 include_unselected=self.routes)

    def search_passives(self, args):
        options = {"kind":"node", **args}
        query_list = options.pop("queries",None)
        if query_list is None:
            options.setdefault("draft_id","d0")
            return self.dispatch("search_catalog",options)
        if "query" in options:
            raise ValueError("Choose query or queries")
        options.setdefault("draft_id","d0")
        options["limit"] = min(8,options.get("limit",8))
        return {"pages":[{"query":query, **self.dispatch("search_catalog", {**options, "query":query})}
                         for query in dict.fromkeys(query_list)]}

    def list_next(self, args):
        """The routing frontier of one draft. Paths are the ones the target planner itself would attach."""
        key = args["draft_id"]
        if key not in self.drafts:
            raise ValueError(self.unknown_draft())
        plan, graph, nodes = self.drafts[key]["plan"], self.drafter.graph, self.public.nodes
        chosen, lane = plan["ascendancy"], args.get("ascendancy")
        if lane not in (None, "ordinary", chosen):
            raise ValueError("Use ordinary or the ascendancy chosen in this draft")
        remaining = [cap-used for cap,used in zip(self.drafter.task["points"], plan["points_used"])]
        sides = [(None,remaining[0])] if lane in (None,"ordinary") else []
        if chosen and lane in (None,chosen):
            sides.append((chosen,remaining[1]))
        found = {}
        for side,left in sides:
            picked = graph.owned(plan, side)
            parent,cost = graph._reach(picked, side)
            for i,points in cost.items():
                if 0 < points <= min(left, args.get("max_points",1)):
                    path, step = [], parent[i]
                    while step not in picked:
                        path.append(step)
                        step = parent[step]
                    found[i] = (points, path[::-1])
        kind = args.get("node_type")
        ordered = sorted((i for i in found if kind in (None,nodes[i]["type"])),
                         key=lambda i:(found[i][0], nodes[i]["name"].casefold(), i))
        counts = {}
        for i in ordered:
            counts[str(found[i][0])] = counts.get(str(found[i][0]),0)+1
        offset,limit = args.get("offset",0),args.get("limit",20)
        return {"draft_id":key, "points_remaining":remaining, "total":len(ordered), "count_by_points":counts, "offset":offset,
                "next_offset":offset+limit if offset+limit < len(ordered) else None,
                "entries":[{**self.public._node_card(nodes[i]), "additional_paid_points":found[i][0],
                            "path":[{"id":j,"name":nodes[j]["name"],"type":nodes[j]["type"]} for j in found[i][1]]}
                           for i in ordered[offset:offset+limit]]}

    def draft_view(self, key):
        draft = self.drafts[key]
        plan = draft["plan"]
        used = plan["points_used"]
        action = draft["action"]
        mode = {"mode":"exact" if "exact_nodes" in action else "goals"} if self.routes else {}
        view = {**mode, "draft_id":key, "ready":draft["ready"], "ascendancy":plan["ascendancy"],
                "points_used":used, "points_remaining":[cap-n for cap,n in zip(self.drafter.task["points"],used)],
                "supports":[{"socket":slot, "name":name} for slot,name in zip(self.editable_sockets,action["supports"])],
                "matched_candidate_id":self.cache.get(draft.get("fingerprint"))}
        if self.edit_routes:
            view["attributes"] = self.drafter.attributes(draft)
        if self.stateful_routes:
            view["edit"] = self.draft_edits.get(key)
        return view

    def plan_feedback(self, key):
        """Only on direct draft/evaluation replies, not the repeated live state."""
        draft = self.drafts[key]
        feedback = {"rejected_targets":draft["rejected_targets"], "gem_issues":draft["gem_issues"]}
        empty = [socket for socket,name in zip(self.editable_sockets,draft["action"]["supports"]) if not name]
        if empty:
            feedback["empty_sockets"] = empty
            feedback["gem_repair"] = (f"Empty sockets add no damage. Fill them with edit_build, base_id {key}, "
                                      "and names from search_supports.")
        if draft["plan"]["ascendancy"] is None:
            feedback["error_help"] = (f"This draft has no valid ascendancy, so it cannot be measured. Call plan_build with "
                                      f"base_id {key} and an ascendancy from the error. edit_build cannot set it.")
        elif any(error.startswith("point_budget_exceeded") for error in draft["errors"]):
            over = [max(0, used - cap) for cap,used in zip(self.drafter.task["points"], draft["plan"]["points_used"])]
            feedback["error_help"] = (f"The tree costs {over[0]} ordinary and {over[1]} ascendancy points too many. "
                                      f"Remove that many nodes with edit_build, base_id {key}.")
        return feedback

    def candidate_view(self, candidate):
        return {key:candidate[key] for key in ("candidate_id","draft_id","status","eligible_dps")}

    def candidate_evidence(self, candidate):
        defense = candidate["defense"]
        return {
            **self.candidate_view(candidate), "raw_dps":candidate["raw_dps"],
            "below_defense_floors":{
                key:{"actual":defense[key],"required":self.floors[key],"shortfall":shortfall}
                for key,shortfall in candidate["deficits"].items()
            },
            "missing_defense":candidate["missing_defense"],
            "below_attribute_requirements":{
                key:{"actual":row["value"],"required":row["required"],"shortfall":row["required"]-row["value"]}
                for key,row in candidate["requirements"].items()
                if "value" in row and "required" in row and row["value"] < row["required"]
            },
            "resource":candidate.get("resource", {}),
            "mana":candidate["mana"], "errors":list(dict.fromkeys(candidate["errors"])),
            **({"unresolved":candidate["unresolved"]} if "unresolved" in candidate else {}),
            **({"life":candidate["life"]} if "life" in candidate else {}),
            **{key:candidate[key] for key in ("inactive_supports","error_help") if key in candidate},
        }

    def live_state(self):
        latest_draft = next(reversed(self.drafts))
        draft = self.draft_view(latest_draft)
        if self.edit_routes and draft["edit"]:
            # The edit reply lists changed nodes once. Repeating them in every later reply fills the window.
            draft["edit"] = {key:value for key,value in draft["edit"].items()
                             if key not in ("gained_nodes","lost_nodes","disconnected_nodes")}
        return {"draft":draft,
                "candidates":[self.candidate_view(candidate) for candidate in self.candidates.values()]}

    @staticmethod
    def compact_edit_errors(errors):
        preview = []
        for error in errors:
            code, _, payload = error.partition(":")
            if code in ("unknown_exact_nodes","unconnected_exact_nodes","mastery_site_mismatch") and len(payload) > 100:
                identifiers = json.loads(payload)
                error = f"{code}:{identifiers[:8]} ({len(identifiers)} total; see full get_draft)"
            preview.append(error)
        return preview

    def goal_feedback(self, errors):
        answer = []
        for error in errors:
            parts = error.split(":")
            if len(parts) != 3 or parts[0] != "target_rejected" or not parts[1].isdigit():
                continue
            node_id = int(parts[1])
            node = self.public.nodes.get(node_id)
            if node is None:
                answer.append({"id":node_id,"problem":"unknown_node"})
            elif node["type"] in ("ClassStart","AscendClassStart"):
                answer.append({"id":node_id,"problem":"free_start_search_anchor"})
            elif parts[2] == "unknown_or_wrong_tree":
                lane = node.get("ascendancy")
                answer.append({"id":node_id,"problem":"wrong_target_lane",
                               "field":"asc_goals" if lane else "goals","ascendancy":lane})
        return answer

    def log(self,event,data):
        with (self.folder/"calls.jsonl").open("a",encoding="utf-8") as f:
            f.write(json.dumps({"event":event,"data":data},ensure_ascii=False,allow_nan=False)+"\n")
    def budget(self):
        return {"evaluations_used":self.used,"evaluations_remaining":EVAL_LIMIT-self.used,"native_evaluations":self.native,
                "actions_used":self.actions,"actions_remaining":ACTION_LIMIT-self.actions}
    def hello(self):
        opening={"type":"ready","version":RELEASE,"case":self.case,"draft_id":"d0","budget":self.budget(),
                 "instructions":PROMPT,"tools":self.tool_definitions}
        if self.g1:
            opening["editable_support_sockets"]=self.editable_sockets
            opening["instructions"]+=(f" A {SAFETY_SECONDS}-second safety stop applies. Read observe_task for the locked scenario. "
                "Ordinary node goals and ascendancy goals belong to their respective lists. Use get_draft "
                "to confirm saved nodes and the support order. System or provider errors and inconclusive "
                "submissions have no comparison score.")
        if self.g2 and not self.objective:
            opening["instructions"] += (
                " Use stat queries rather than repeating the same catalog page. Search node results label goals, "
                "asc_goals, mastery sites and free starts. Choose goals yourself; search only reports facts and "
                "routing costs. Build readiness validates edits; only evaluation tests eligibility. "
                "A saved draft shows how many points you have left and whether it is already measured. "
                "To add targets to a saved goal-mode draft use base_id and add_goals or add_asc_goals. "
                "Use the measured draft ID when comparing or revising results. If you find a passing build, "
                "compare improvements within the remaining budget and explicitly submit the candidate you choose."
            )
            if self.routes_v2:
                opening["instructions"] = opening["instructions"].replace(
                    "use base_id and add_goals or add_asc_goals", "use extend_build with its base_id"
                )
                opening["instructions"] += (
                    " Goals are short lists of distinct targets. Use extend_build to continue in another action. "
                    "Use search_supports with the physical socket number, then set_supports to edit by socket. "
                    "Read saved ready status before evaluating. A candidate ID exists only after native evaluation."
                )
            if self.routes:
                opening["instructions"] += (
                    " Start with search_passives and plan_build target mode. Paid goals do not need their connecting "
                    "nodes listed. plan_exact_tree is for writing the complete connected tree. In search_passives, "
                    "use one independent stat phrase per queries entry and use a saved draft to see added point costs. "
                    "To leave exact mode, replace goals on the same base_id; this keeps the existing supports."
                )
            if self.stateful_routes:
                opening["instructions"] += (
                    " The current draft and its edit base are shown together. Omitting base_id in plan_build "
                    "or plan_exact_tree starts from the blank d0. list_candidates can reread the public results "
                    "for any measured candidate. A matched candidate can be read again without evaluating the draft."
                )
        if self.g2:
            opening["state"] = self.live_state()
        if self.objective:
            opening["instructions"]=(
                f"[{self.objective}] Design an endgame build from the empty passive tree with the assigned class, "
                "level, main skill, equipment and jewels. Choose the ascendancy, passives, masteries and unlocked supports. "
                "Your session score is the highest eligible single-target main-skill hit DPS measured by PoB "
                f"within the action and evaluation budgets. The {SAFETY_SECONDS}-second safety stop is not a target "
                "for optimization; runs that hit it are reported separately. Meet every defense minimum and the 10-second resource check. "
                f"PhysicalMaximumHitTaken must be at least {self.floors['PhysicalMaximumHitTaken']}. "
                "If no build qualifies, your score is zero. Ties keep the first measurement. Submission is optional. "
                "submit_build ends the session and records a separate G1 diagnostic. "
                f"Use only the provided tools. {REPLY_FORMAT} You choose the actions and when to evaluate. "
                "You have 120 total calls including any submission and 12 evaluation tickets. "
                "Every evaluation request, including an invalid or duplicate one, spends a ticket while one remains. "
                "Reads and edits spend no tickets. Readiness checks edits. Only native evaluation establishes eligibility "
                "and creates a candidate ID. observe_task shows the locked scenario. "
                "search_passives accepts independent stat phrases in queries and reports routing costs from a saved draft. "
                "plan_build uses short lists of distinct ordinary and ascendancy targets in separate fields. "
                "Free starts and connecting nodes need no paid target entries. extend_build appends targets. "
                "plan_exact_tree takes a complete connected tree. Omitting base_id starts either plan from d0. "
                "Replacing goals on an exact base keeps its supports. search_supports accepts physical socket numbers. "
                "set_supports edits by socket. get_draft shows saved nodes, points, readiness and support order. "
                "list_candidates rereads measured results without another evaluation."
            )
        if self.edit_routes:
            opening["instructions"] = (
                f"[{self.objective}] Maximize eligible native hit DPS within 120 actions and 12 tickets. "
                f"PhysicalMaximumHitTaken must be at least {self.floors['PhysicalMaximumHitTaken']}. Meet all defense floors and 10-second resource check. "
                f"{SAFETY_SECONDS}-second safety stop. No eligible build scores zero; ties keep first. "
                f"Submission is optional. {REPLY_FORMAT} Use only provided tools. "
                "observe_task shows the fixed scenario. plan_build routes to ordinary and ascendancy targets. plan_exact_tree strictly validates a connected tree. "
                "Omitted base_id starts at d0. edit_build adds/removes nodes and edits mastery effects and gems together. "
                "A ticket is spent only when a ready, unmeasured build is measured. "
                "Every legal part of a call is applied. rejected_targets and gem_issues list the rest once, and the draft does not keep it. "
                "A draft with an ascendancy is ready: empty sockets and unspent points are measured as they are. "
                "A draft's attributes list the gems it cannot use yet. "
                "Only native evaluation measures DPS and defense. get_draft and list_candidates reread saved facts.")
        if self.interface != "classic":
            opening["interface"] = self.interface
        return opening
    def summary(self):
        passing=[(v["eligible_dps"],k) for k,v in self.candidates.items() if v["status"]=="pass"]
        return {"case":self.case,"version":RELEASE,"status":self.status,"candidate_id":self.submitted,
                "score":self.score,"best_observed_eligible_dps":max((d for d,_ in passing),default=None),
                "first_pass_ticket":self.first_pass,"unique_evaluated_builds":len(self.cache),"budget":self.budget()}
    def finish(self,status):
        if not self.done:
            self.done=True;self.status=status
            write(self.folder/"summary.json",self.summary())
            self.log("end",self.summary())
    def call(self,name,args):
        if self.done:
            return {"name":name,"ok":False,"result":{"error":"episode_closed"},"budget":self.budget(),"done":True}
        self.actions+=1; ok=True
        try:
            if name == "<malformed>":
                reason = REPLY_PROBLEMS.get(args.get("problem") if isinstance(args,dict) else None, "it could not be read")
                raise ValueError(f"The reply was not used: {reason}. {REPLY_FORMAT}")
            if not isinstance(name,str) or name not in self.validators:
                raise ValueError("unknown tool: use one of " + ", ".join(self.validators))
            if name=="evaluate_build":
                # A ticket pays for an engine run: a known, ready draft that has not been measured.
                saved = (self.drafts.get(args["draft_id"]) if isinstance(args,dict)
                         and next(self.validators[name].iter_errors(args),None) is None else None)
                runs = (saved is not None and saved["ready"] and saved["fingerprint"] not in self.cache
                        if self.edit_routes else True)
                if runs and self.used>=EVAL_LIMIT: raise ValueError("evaluation_budget_exhausted")
                if runs: self.used+=1
            problem=next(self.validators[name].iter_errors(args),None)
            if problem: raise ValueError(argument_problem(problem))
            result=self.dispatch(name,args)
        except (ValueError,KeyError,TypeError) as exc:
            ok=False; result={"error":str(exc)[:450]}
        except Exception as exc:
            self.log("engine_exception",{"type":type(exc).__name__,"message":str(exc)})
            ok=False; result={"error":"organizer_engine_error"}; self.finish("system_error")
        record = {"name":name,"arguments":args,"ok":ok,"result":result,"budget":self.budget()}
        if self.g2:
            record["state"] = self.live_state()
        self.log("tool",record)
        if not self.done and self.actions>=ACTION_LIMIT: self.finish("action_limit")
        reply = {key:value for key,value in record.items() if key != "arguments"}
        return {**reply, "done":self.done}

    def _connected(self, plan, paid):
        """Return only nodes connected to the free class/ascendancy starts."""
        graph = self.drafter.graph
        starts = {graph.start}
        if plan["ascendancy"] in graph.asc:
            starts.add(graph.asc[plan["ascendancy"]]["start_id"])
        reachable = set(starts)
        pending = list(starts)
        while pending:
            node = pending.pop()
            if graph.nodes[node]["type"] == "Mastery":
                continue
            for other in graph.edges[node]:
                if (other in paid and other not in reachable and
                        graph.nodes[other].get("ascendancy") == graph.nodes[node].get("ascendancy")):
                    reachable.add(other)
                    pending.append(other)
        return paid & reachable

    def unknown_draft(self):
        return f"unknown draft id: the latest is {next(reversed(self.drafts))}"

    def edit_build(self, args):
        parent = args["base_id"]
        if parent not in self.drafts:
            raise ValueError(self.unknown_draft())
        old = self.drafts[parent]
        action = old["action"]
        graph = self.drafter.graph
        bought = set(old["plan"]["nodes"])
        add = args.get("add_nodes", [])
        remove = set(args.get("remove_nodes", []))
        mastery_edits = args.get("masteries", [])
        if set(add) & remove:
            raise ValueError("nodes cannot be added and removed in one edit")
        if len({m["site"] for m in mastery_edits}) != len(mastery_edits):
            raise ValueError("repeated mastery site in edit")
        if remove & {m["site"] for m in mastery_edits}:
            raise ValueError("mastery site cannot be edited and removed together")
        # Apply every part that is legal. List the others instead of refusing the whole edit.
        rejected = []
        def reject(node, reason):
            rejected.append({"id":node,"reason":reason})
        branch = old["plan"]["ascendancy"]
        targets = set(action["goals"] + action["asc_goals"] + action["before_jewels"])
        for i in sorted(remove - bought - targets):
            reject(i, "not_allocated")
            remove.discard(i)
        legal = []
        for i in dict.fromkeys(add):
            if i not in graph.nodes:
                reject(i, "unknown")
            elif graph.nodes[i]["type"] in ("ClassStart", "AscendClassStart") or graph.nodes[i].get("ascendancy") not in (None, branch):
                reject(i, "free_start_or_wrong_ascendancy")
            else:
                legal.append(i)
        add = legal
        # An exact draft that is not ready can hold illegal masteries, so check the saved ones too.
        masteries = {}
        saved = {m["site"]:m for m in action["masteries"] if m["site"] not in remove}.values()
        replaced = {m["site"] for m in mastery_edits}
        for is_saved, m in [(True, m) for m in saved] + [(False, m) for m in mastery_edits]:
            node = graph.nodes.get(m["site"], {})
            if node.get("type") != "Mastery":
                problem = "not_a_mastery_node: find one with search_passives node_type Mastery"
            elif m["effect"] not in {option["id"] for option in node.get("mastery_options", [])}:
                problem = "effect_not_offered_here: read mastery_options with inspect_entry"
            elif m["effect"] in {effect for site,effect in masteries.items() if site != m["site"]}:
                problem = "duplicate_mastery_effect"
            else:
                masteries[m["site"]] = m["effect"]
                continue
            if not is_saved or m["site"] not in replaced:
                reject(m["site"], problem)
        targets |= {m["site"] for m in action["masteries"]}
        connector_drop = bool((remove & bought) - targets)
        patch = {"base_id":parent}
        if "exact_nodes" in action or connector_drop:
            # A removed connector or node may cut off old nodes and mastery sites.
            paid = set()
            for i in sorted(bought - remove):
                if graph.nodes[i]["type"] in ("ClassStart", "AscendClassStart"):
                    reject(i, "free_start_or_wrong_ascendancy")
                elif graph.nodes[i]["type"] != "Mastery" or i in masteries:
                    paid.add(i)
                elif i not in {entry["id"] for entry in rejected}:
                    reject(i, "missing_mastery_effect")
            paid = self._connected(old["plan"], paid)
            waiting = [i for i in dict.fromkeys([*add, *masteries]) if i not in paid]
            for i in self._attach(paid, branch, waiting, masteries):
                reject(*i)
            patch["exact_nodes"] = sorted(paid)
            masteries = {i:e for i,e in masteries.items() if i in paid}
        else:
            ordinary = [i for i in add if graph.nodes[i].get("ascendancy") is None]
            asc = [i for i in add if graph.nodes[i].get("ascendancy") is not None]
            for field, additional in (("goals",ordinary),("asc_goals",asc),("before_jewels",[])):
                if additional or remove.intersection(action[field]):
                    patch[field] = list(dict.fromkeys([i for i in action[field] if i not in remove] + additional))
        kept = [{"site":i,"effect":e} for i,e in masteries.items()]
        if mastery_edits or kept != action["masteries"]:
            patch["masteries"] = kept
        gem_issues = []  # A gem that cannot go in leaves the old one in place.
        if "gems" in args:
            edits = {gem["socket"]:gem["name"] for gem in args["gems"]}
            if len(edits) != len(args["gems"]):
                raise ValueError("A physical socket can be assigned only once")
            supports = list(action["supports"])
            for socket,name in edits.items():
                name = canonical_support_name(name, self.public.supports)
                if name and name not in self.drafter.selectable:
                    gem_issues.append({"socket":socket,"reason":"unavailable","name":name})
                    continue
                supports[self.editable_sockets.index(socket)] = name
            for socket in reversed(edits):  # Two sockets can swap their gems, but no gem can be in both.
                slot = self.editable_sockets.index(socket)
                if supports[slot] and supports.count(supports[slot]) > 1:
                    gem_issues.append({"socket":socket,"reason":"duplicate","name":supports[slot]})
                    supports[slot] = action["supports"][slot] if action["supports"][slot] not in supports else ""
            patch["supports"] = supports
        result = self.dispatch("plan_build", patch)
        for i in sorted(remove.intersection(bought, self.drafts[result["draft_id"]]["plan"]["nodes"])):
            reject(i, "still_on_a_path: another target needs this node")
        record = self.draft_edits[result["draft_id"]]
        record["disconnected_nodes"] = sorted(set(record["lost_nodes"])-remove)
        result["disconnected_nodes"] = record["disconnected_nodes"]
        result["rejected_targets"] = rejected + result["rejected_targets"]
        result["gem_issues"] = gem_issues + result["gem_issues"]
        return result

    def _attach(self, paid, branch, waiting, masteries):
        """Buy the waiting nodes that touch the paid tree, in the given order. Return the others with a reason."""
        graph = self.drafter.graph
        starts = {graph.start, graph.asc[branch]["start_id"]} if branch in graph.asc else {graph.start}
        limits = dict(zip((False, True), self.task_points()))
        reasons = {}
        progress = True
        while progress:
            progress = False
            for i in list(waiting):
                node = graph.nodes[i]
                side = node.get("ascendancy")
                if not any(j in paid | starts and graph.nodes[j]["type"] != "Mastery" and
                           graph.nodes[j].get("ascendancy") == side for j in graph.edges[i]):
                    reasons[i] = "not_connected: add the path nodes from list_next_passives too"
                elif node["type"] == "Mastery" and i not in masteries:
                    reasons[i] = "missing_mastery_effect"
                elif node["type"] == "Mastery" and masteries[i] in {e for j,e in masteries.items() if j in paid}:
                    reasons[i] = "duplicate_mastery_effect"
                elif sum((graph.nodes[j].get("ascendancy") is not None) == (side is not None) for j in paid) >= limits[side is not None]:
                    reasons[i] = "over_budget"
                else:
                    paid.add(i)
                    waiting.remove(i)
                    progress = True
        return [(i, reasons[i]) for i in waiting]

    def task_points(self):
        return self.drafter.task["points"]

    def _measured_base_delta(self, key, result):
        """Only compare two recorded measurements; never estimate pre-evaluation DPS."""
        base = (self.draft_edits.get(key) or {}).get("base_id")
        cid = self.cache.get(self.drafts[base]["fingerprint"]) if base in self.drafts else None
        if cid is None:
            return result
        measured = self.candidates[cid]
        a,b = result.get("raw_dps"), measured.get("raw_dps")
        def finite(x): return type(x) in (int,float) and math.isfinite(x)
        result["base_delta"] = {"base_id":base,"base_candidate_id":cid,
            "raw_dps":a-b if finite(a) and finite(b) else None,
            "defense":{k:v-measured["defense"][k] for k,v in result["defense"].items()
                       if finite(v) and finite(measured["defense"].get(k))}}
        return result

    def dispatch(self,name,args):
        if name == "search_passives":
            return self.search_passives(args)
        if name == "list_next_passives":
            return self.list_next(args)
        if name == "search_supports":
            filters = {"kind":"support",**args}
            socket = filters.pop("socket",None)
            match_names = filters.pop("match_names",True)
            if socket is not None or not match_names:
                return self.public.search(filters, support_socket=socket, match_names=match_names)
            return self.dispatch("search_catalog",filters)
        if name == "edit_build":
            return self.edit_build(args)
        if name == "extend_build":
            patch = {"base_id":args["base_id"]}
            patch.update({"add_"+key:args[key] for key in ("goals","asc_goals") if key in args})
            patch.update({key:args[key] for key in ("remove_goals","remove_asc_goals") if key in args})
            return self.dispatch("plan_build",patch)
        if name == "set_supports":
            parent = args["base_id"]
            old = self.drafts.get(parent)
            if old is None:
                raise ValueError(self.unknown_draft())
            edits = {gem["socket"]:gem["name"] for gem in args["gems"]}
            if len(edits) != len(args["gems"]):
                raise ValueError("A physical socket can be assigned only once")
            supports = old["action"]["supports"]
            supports = (supports + [""]*len(self.editable_sockets))[:len(self.editable_sockets)]
            for socket,name_at_socket in edits.items():
                supports[self.editable_sockets.index(socket)] = name_at_socket
            return self.dispatch("plan_build", {"base_id":parent, "supports":supports})
        if name == "plan_exact_tree":
            name = "plan_build"
        if self.g2 and name == "search_catalog":
            filters = dict(args)
            parent = filters.pop("draft_id", None)
            max_points = filters.pop("max_added_points", None)
            if parent is None and max_points is not None:
                raise ValueError("max_added_points requires a saved draft_id")
            if parent is not None:
                if filters["kind"] != "node" or "near" in filters or "max_hops" in filters:
                    raise ValueError("draft_id is a node search origin and replaces near and max_hops")
                if parent not in self.drafts:
                    raise ValueError(self.unknown_draft())
                distances = self.draft_distances(parent)
                match_names = filters.pop("match_names",True)
                return self.public.search(filters, paid_distances=distances, max_added_points=max_points,
                                          match_names=match_names)
            return self.public.call(name,filters)
        if name in ("observe_task","search_catalog","inspect_entry"): return self.public.call(name,args)
        if name == "list_candidates":
            if "candidate_id" in args:
                candidate = self.candidates.get(args["candidate_id"])
                if candidate is None:
                    raise ValueError("unknown measured candidate id")
                return self.candidate_evidence(candidate)
            return {"candidates":[self.candidate_view(candidate) for candidate in self.candidates.values()]}
        if name=="plan_build":
            parent=args.get("base_id","d0")
            if parent not in self.drafts: raise ValueError(self.unknown_draft())
            patch={k:v for k,v in args.items() if k!="base_id"}
            action=copy.deepcopy(self.drafts[parent]["action"]) if parent!="d0" else {}
            for field in ("goals","asc_goals"):
                append, remove = "add_"+field, "remove_"+field
                if append not in patch and remove not in patch:
                    continue
                if self.routes and "exact_nodes" in action:
                    raise ValueError(f"The base draft {parent} is exact. Use {field} to replace it with goal mode, "
                                     "or use add_* from a goal-mode draft. Replacing the mode keeps supports.")
                if "base_id" not in args or field in patch or "exact_nodes" in (action.keys() | patch.keys()):
                    raise ValueError(f"{append} requires a goal-mode base_id and cannot replace {field}")
                dropped, current = set(patch.pop(remove,())), action.get(field,[])
                if dropped - set(current):
                    raise ValueError(f"{remove} accepts only the current {field} of {args['base_id']}. "
                                     "get_draft lists them. A connecting node is not a target")
                patch[field] = list(dict.fromkeys([i for i in current if i not in dropped] + patch.pop(append,[])))
            if "exact_nodes" in patch:
                for key in ("before_jewels","goals","asc_goals"): action.pop(key,None)
            elif any(key in patch for key in ("before_jewels","goals","asc_goals")): action.pop("exact_nodes",None)
            normalized = []
            if self.catalog_routes and "supports" in patch:
                names = patch["supports"]
                canonical = [canonical_support_name(name,self.public.supports) for name in names]
                normalized = [{"socket":socket,"input":name,"name":resolved}
                              for socket,name,resolved in zip(self.editable_sockets,names,canonical)
                              if name != resolved]
                patch["supports"] = canonical
            action.update(patch)
            state=self.drafter.plan(action) if action else self.drafter.blank()
            previous_latest = next(reversed(self.drafts))
            key=f"d{len(self.drafts)}"; self.drafts[key]=state
            if self.stateful_routes:
                base = self.drafts[parent]["action"]
                saved = state["action"]
                self.draft_edits[key] = {
                    "base_id":parent, "base_omitted":"base_id" not in args,
                    "previous_latest_id":previous_latest,
                    "changed_fields":sorted(field for field in base.keys() | saved.keys()
                                            if base.get(field) != saved.get(field)),
                }
            if self.edit_routes:
                before = set(self.drafts[parent]["plan"]["nodes"])
                after = set(state["plan"]["nodes"])
                removed_targets = set(self.drafts[parent]["action"]["goals"] + self.drafts[parent]["action"]["asc_goals"] +
                                      self.drafts[parent]["action"]["before_jewels"])
                removed_targets -= set(state["action"]["goals"] + state["action"]["asc_goals"] + state["action"]["before_jewels"])
                if "exact_nodes" in state["action"]:
                    removed_targets |= set(self.drafts[parent]["action"].get("exact_nodes", ())) - set(state["action"]["exact_nodes"])
                self.draft_edits[key].update(gained_nodes=sorted(after-before), lost_nodes=sorted(before-after),
                                             disconnected_nodes=sorted((before-after)-removed_targets))
            if self.g2:
                summary = self.draft_view(key)
                errors = self.compact_edit_errors(state["errors"]) if self.routes else state["errors"]
                summary.update(base_id=parent, errors=errors, goal_feedback=self.goal_feedback(state["errors"]),
                               unchanged_from_base=state["action"] == self.drafts[parent]["action"])
                if self.edit_routes:
                    summary.update(self.plan_feedback(key))
                if self.edit_routes:
                    summary.update({k:self.draft_edits[key][k] for k in ("gained_nodes","lost_nodes","disconnected_nodes")})
                if normalized:
                    summary["normalized_supports"] = normalized
                return summary
            return {"draft_id":key,"ready":state["ready"],"errors":state["errors"],"points_used":state["plan"].get("points_used",[0,0]),
                    "routing":state.get("routing",{}),"fingerprint":state.get("fingerprint")}
        if name=="get_draft":
            key=args["draft_id"]
            if key not in self.drafts: raise ValueError(self.unknown_draft())
            if self.g2 and args.get("compact",self.routes):
                draft = self.drafts[key]
                return {**self.draft_view(key), "errors":self.compact_edit_errors(draft["errors"]) if self.routes else draft["errors"],
                        "goals":draft["action"]["goals"],"asc_goals":draft["action"]["asc_goals"],
                        "masteries":draft["action"]["masteries"],
                        **(self.plan_feedback(key) if self.edit_routes else {})}
            return {"draft_id":key,**self.drafts[key], **({"attributes":self.drafter.attributes(self.drafts[key]),
                        **self.plan_feedback(key)} if self.edit_routes else {})}
        if name=="evaluate_build":
            key=args["draft_id"]
            if key not in self.drafts: raise ValueError(self.unknown_draft())
            state=self.drafts[key]
            if not state["ready"]:
                return {"status":"invalid","candidate_id":None,"errors":state["errors"],"native_call":False,
                        **(self.plan_feedback(key) if self.edit_routes else {})}
            fp=state["fingerprint"]
            if fp in self.cache:
                cid=self.cache[fp]
                cached={**self.candidates[cid],"cached":True,"native_call":False}
                if self.g1:
                    cached.update(first_draft_id=cached["draft_id"],draft_id=key)
                return self._measured_base_delta(key,cached) if self.edit_routes else cached
            cid=f"c{len(self.candidates)+1}"
            try:
                measured=self.drafter.evaluate(state,self.folder/cid)
            except Exception as exc:
                raise RuntimeError("Native scoring failed: "+str(exc)) from exc
            if not measured.get("native_call",False): raise RuntimeError("ready draft did not yield a native measurement")
            self.native+=1
            if measured.get("status") not in ("pass","fail","inconclusive"):
                raise RuntimeError("invalid engine status")
            result={k:measured.get(k) for k in ("status","eligible_dps","raw_dps","defense","mana","errors")}
            if self.g1:
                result["requirements"]=measured["requirements"]
                if "life" in measured:
                    result["life"]=measured["life"]
                result["missing_defense"]=sorted(self.floors.keys()-result["defense"].keys())
            if self.g2:
                result["floors"] = self.floors
                if "resource" in measured:
                    result["resource"] = measured["resource"]
            if self.catalog_routes:
                result["unresolved"] = measured.get("unresolved", [])
            result["deficits"]={k:round(max(0.,n-result["defense"][k]),6) for k,n in self.floors.items()
                                if k in result["defense"] and result["defense"][k]<n-1e-7}
            if self.edit_routes:
                advice=[SCENARIO_HELP] if SCENARIO_CODES.intersection(result["errors"]) else []
                if measured.get("inactive_supports"):
                    result["inactive_supports"]=measured["inactive_supports"]
                    advice.append(INACTIVE_HELP)
                if advice: result["error_help"]=" ".join(advice)
            result.update(candidate_id=cid,draft_id=key,fingerprint=fp,native_call=True,cached=False)
            if result["status"]=="pass":
                if not result["eligible_dps"] or not math.isfinite(result["eligible_dps"]): raise RuntimeError("invalid eligible score")
                if self.first_pass is None: self.first_pass=self.used
            reply = self._measured_base_delta(key,copy.deepcopy(result)) if self.edit_routes else result
            self.candidates[cid]=result; self.cache[fp]=cid
            return reply
        cid=args["candidate_id"]
        if cid not in self.candidates: raise ValueError("unknown measured candidate id")
        c=self.candidates[cid]; self.submitted=cid
        self.score=c["eligible_dps"] if c["status"]=="pass" else 0
        self.finish("submitted")
        return {"candidate_id":cid,"status":c["status"],"score":self.score,"best_observed_eligible_dps":self.summary()["best_observed_eligible_dps"]}
