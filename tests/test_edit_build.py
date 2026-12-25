"""Edits, tickets and partial builds."""
import copy
import importlib
import sys
import xml.etree.ElementTree as ET

import pytest


def ranger_draft(call):
    gems = ["Chance to Poison", "Withering Touch", "Overcharge", "Added Chaos Damage", "Elemental Proliferation"]
    return call("plan_build", ascendancy="Deadeye", supports=gems)


def test_tickets_pay_for_engine_runs(room):
    call = room("ranger")
    def evaluate(draft_id):
        return call.reply("evaluate_build", {"draft_id":draft_id})
    def nothing_measured(used, native):
        assert evaluate("d0")["result"]["status"] == "invalid"
        unknown, malformed = evaluate("unknown"), evaluate(7)
        assert not unknown["ok"] and not malformed["ok"]
        assert malformed["budget"]["evaluations_used"] == used
        assert malformed["budget"]["native_evaluations"] == native
    nothing_measured(0, 0)
    draft = ranger_draft(call)["draft_id"]
    fresh = evaluate(draft)
    assert fresh["result"]["native_call"] and fresh["budget"]["evaluations_used"] == 1
    def measured_again(used):
        cached = evaluate(draft)
        assert cached["result"]["cached"] and not cached["result"]["native_call"]
        assert cached["result"]["requirements"] == fresh["result"]["requirements"]
        assert cached["budget"]["evaluations_used"] == used and cached["budget"]["native_evaluations"] == 1
    measured_again(1)
    call.reply.__self__.used = 12  # As if the other tickets were spent.
    measured_again(12)
    nothing_measured(12, 1)
    swapped = call("edit_build", base_id=draft, gems=[{"socket": 1, "name": "Mana Leech"}])["draft_id"]
    exhausted = evaluate(swapped)
    assert not exhausted["ok"] and "evaluation_budget_exhausted" in exhausted["result"]["error"]


def test_exact_edit_prunes_isolated_branch_and_reports_deltas(room):
    call = room("ranger")
    draft = ranger_draft(call)["draft_id"]
    # Show a two-step reachable path grown from a routed base.
    page = call("list_next_passives", draft_id=draft, max_points=5, limit=40)
    entry = next(e for e in page["entries"] if e["path"] and e["type"] not in ("Mastery","Socket")
                 and all(n["type"] not in ("Mastery","Socket") for n in e["path"]))
    grown = call("edit_build", base_id=draft, add_nodes=[entry["id"]])
    old = call("get_draft", draft_id=grown["draft_id"], compact=False)
    paid = old["plan"]["nodes"]
    exact = call("plan_exact_tree", base_id=grown["draft_id"], exact_nodes=paid)
    assert exact["mode"] == "exact"
    removed = entry["path"][0]["id"]
    edit = call("edit_build", base_id=exact["draft_id"], remove_nodes=[removed])
    assert edit["mode"] == "exact" and removed in edit["lost_nodes"]
    assert removed not in edit["disconnected_nodes"]
    assert set(edit["disconnected_nodes"]) == set(edit["lost_nodes"])-{removed}
    assert entry["id"] in edit["disconnected_nodes"]
    assert not edit["gained_nodes"]
    # No pre-evaluation native fields in an edit.
    assert "raw_dps" not in edit and "defense" not in edit


def test_measured_base_delta_only_after_evaluation(room):
    call = room("ranger")
    parent = ranger_draft(call)["draft_id"]
    # A first evaluation of an unchanged child may not retroactively invent a measured parent.
    child = call("edit_build", base_id=parent)["draft_id"]
    result = call("evaluate_build", draft_id=child)
    assert result["native_call"] and "base_delta" not in result
    # The result's fingerprint is now recorded and a child has a measured base.
    next_draft = call("edit_build", base_id=child)["draft_id"]
    next_result = call("evaluate_build", draft_id=next_draft)
    assert next_result["cached"] and not next_result["native_call"]
    diff = next_result["base_delta"]
    assert diff["base_id"] == child and diff["base_candidate_id"] == result["candidate_id"]
    assert diff["raw_dps"] == 0 and all(v == 0 for v in diff["defense"].values())


def test_single_edit_combines_tree_mastery_and_socket(room):
    call = room("ranger")
    task = call("observe_task")
    parent = ranger_draft(call)["draft_id"]
    old = call("get_draft", draft_id=parent, compact=False)
    # Select a reachable mastery using its public effects, and an ordinary paid target.
    entries = call("list_next_passives", draft_id=parent, node_type="Mastery", max_points=10, limit=40)["entries"]
    site = next(e["id"] for e in entries)
    effect = call("inspect_entry", kind="node", key=str(site))["mastery_options"][0]["id"]
    normal = call("list_next_passives", draft_id=parent, node_type="Normal", max_points=1, limit=40)["entries"][0]["id"]
    socket = next(slot["index"] for slot in task["main_group_slots"] if slot["fixed"] is None)
    gem = next(e["name"] for e in call("search_supports", socket=socket, limit=40)["entries"]
               if e["name"] not in old["action"]["supports"])
    changed = call.reply("edit_build", {"base_id":parent,"add_nodes":[normal],
                                        "masteries":[{"site":site,"effect":effect}],
                                        "gems":[{"socket":socket,"name":gem}]})
    assert changed["ok"] and changed["budget"]["evaluations_used"] == 0
    draft = changed["result"]
    assert draft["ready"] and normal in draft["gained_nodes"] and site in draft["gained_nodes"]
    detail = call("get_draft", draft_id=draft["draft_id"], compact=False)
    assert {"site":site,"effect":effect} in detail["action"]["masteries"]
    assert next(row["name"] for row in draft["supports"] if row["socket"]==socket)==gem
    original = call("evaluate_build", draft_id=parent)
    measured = call("evaluate_build", draft_id=draft["draft_id"])
    assert original["native_call"] and measured["native_call"]
    delta = measured["base_delta"]
    assert delta["raw_dps"] == measured["raw_dps"]-original["raw_dps"]
    assert delta["defense"] == {k:v-original["defense"][k] for k,v in measured["defense"].items()
                                if k in original["defense"]}

def test_mixed_lanes_and_rejection_do_not_block_a_legal_plan(room):
    call = room("ranger")
    base = ranger_draft(call)
    ordinary = next(e["id"] for e in call("list_next_passives", draft_id=base["draft_id"], ascendancy="ordinary")["entries"] if e["type"] == "Normal")
    asc = next(e["id"] for e in call("list_next_passives", draft_id=base["draft_id"], ascendancy="Deadeye")["entries"] if e["type"] != "Mastery")
    correct = call("plan_build", base_id=base["draft_id"], goals=[ordinary], asc_goals=[asc])
    mixed = call("plan_build", base_id=base["draft_id"], goals=[asc, 1], asc_goals=[ordinary])
    a = call("get_draft", draft_id=correct["draft_id"], compact=False)
    b = call("get_draft", draft_id=mixed["draft_id"], compact=False)
    assert correct["ready"] and mixed["ready"] and not mixed["errors"]
    assert mixed["rejected_targets"] == [{"id":1,"reason":"unknown_or_wrong_tree"}]
    assert a["plan"] == b["plan"] and a["fingerprint"] == b["fingerprint"]
    assert b["action"]["goals"] == [ordinary] and b["action"]["asc_goals"] == [asc]
    # A requested but unbuyable node does not enter the paid tree, fingerprint,
    # or native scoring. Exact tree input must still reject that node.
    assert 1 not in b["plan"]["nodes"]
    measured = call("evaluate_build", draft_id=mixed["draft_id"])
    assert measured["native_call"]
    cached = call("evaluate_build", draft_id=correct["draft_id"])
    assert cached["cached"] and not cached["native_call"]
    exact = call("plan_exact_tree", base_id=base["draft_id"], exact_nodes=b["plan"]["nodes"] + [1])
    assert not exact["ready"] and "unknown_exact_nodes:[1]" in exact["errors"]
    invalid = call("evaluate_build", draft_id=exact["draft_id"])
    assert invalid["status"] == "invalid" and not invalid["native_call"]


def test_unbuyable_mastery_pre_jewel_and_wrong_branch_are_listed(room):
    call = room("ranger")
    base = ranger_draft(call)
    task = call("observe_task")
    branch = next(a["name"] for a in task["ascendancies"] if a["name"] != "Deadeye")
    wrong = next(e["id"] for e in call("search_passives", ascendancy=branch, node_type="Notable")["entries"])
    normal = next(e["id"] for e in call("list_next_passives", draft_id=base["draft_id"], ascendancy="ordinary")["entries"] if e["type"]=="Normal")
    rejected = call("plan_build", base_id=base["draft_id"], goals=[wrong],
                    before_jewels=[1], masteries=[{"site":normal,"effect":1}])
    assert rejected["ready"]
    assert {(row["id"],row["reason"]) for row in rejected["rejected_targets"]} == {
        (1,"invalid_pre_jewel_goal"), (wrong,"unknown_or_wrong_tree"), (normal,"not_mastery_site")}


def test_a_gem_that_cannot_go_in_leaves_its_socket_empty(room):
    call = room("ranger")
    base = call("plan_build", ascendancy="Deadeye", supports=["Mana Leech", "Mana Leech", "Nope"])
    assert base["ready"] and [row["name"] for row in base["supports"]] == ["Mana Leech", "", "", "", ""]
    assert base["gem_issues"] == [{"socket":2,"reason":"duplicate","name":"Mana Leech"},
                                  {"socket":3,"reason":"unavailable","name":"Nope"}]
    assert base["empty_sockets"] == [2, 3, 4, 5] and base["draft_id"] in base["gem_repair"]
    # A wrong gem in an edit leaves the old one alone. Two sockets can swap.
    edited = call("edit_build", base_id=base["draft_id"], gems=[
        {"socket":1,"name":"Nope"}, {"socket":2,"name":"Chance to Poison"}, {"socket":3,"name":"Mana Leech"}])
    assert [row["name"] for row in edited["supports"]] == ["Mana Leech", "Chance to Poison", "", "", ""]
    assert {(row["socket"],row["reason"]) for row in edited["gem_issues"]} == {(1,"unavailable"), (3,"duplicate")}
    swapped = call("edit_build", base_id=edited["draft_id"], gems=[
        {"socket":1,"name":"Chance to Poison"}, {"socket":2,"name":"Mana Leech"}])
    assert [row["name"] for row in swapped["supports"]][:2] == ["Chance to Poison", "Mana Leech"]
    assert not swapped["gem_issues"]


@pytest.mark.parametrize("track", ["templar", "ranger", "shadow"])
def test_an_empty_socket_counts_exactly_like_no_gem(room, track, tmp_path):
    """Compare with the engine's own switch: a gem that is there but disabled.

    Taking the slot out of the file is no fair control. It moves the later gems to other sockets,
    and a gem gains quality in a socket of its own colour.
    """
    call = room(track)
    task = call("observe_task")
    names = [entry["name"] for entry in call("search_supports", limit=40)["entries"] if entry["selectable"]]
    draft = call("plan_build", ascendancy=task["ascendancies"][0]["name"], supports=["", names[0]])
    assert draft["ready"] and draft["empty_sockets"][0] == task["editable_support_sockets"][0]
    measured = call("evaluate_build", draft_id=draft["draft_id"])
    assert measured["native_call"] and not [e for e in measured["errors"] if "socket" in e or "support" in e or "xml" in e]
    env = call.reply.__self__
    source, = env.folder.rglob(f"{measured['candidate_id']}/candidate.xml")
    build = ET.parse(source)
    empty = [(skill, gem) for skill in build.getroot().iter("Skill") for gem in skill.findall("Gem") if not gem.get("nameSpec")]
    assert len(empty) == len(draft["empty_sockets"])
    for skill, gem in empty:
        gem.set("nameSpec", names[1])
        gem.set("enabled", "false")
    (tmp_path / "control").mkdir()
    build.write(tmp_path / "control/candidate.xml", encoding="utf-8", xml_declaration=True)
    grader = importlib.import_module(sys.modules["draft"].GRADERS[track])
    control = grader.evaluate(tmp_path / "control/candidate.xml", env.floors)
    assert (control["raw_dps"], control["defense"]) == (measured["raw_dps"], measured["defense"])


@pytest.mark.parametrize("track", ["templar", "ranger", "shadow"])
def test_the_audit_objects_to_a_gem_in_another_socket(room, track, monkeypatch):
    """One gem in another socket can change the damage. Two tracks did not read the position back at all."""
    call = room(track)
    draft_module = sys.modules["draft"]
    seen, audit = [], draft_module.audit
    monkeypatch.setattr(draft_module, "audit", lambda *args: seen.append(copy.deepcopy(args)) or audit(*args))
    task = call("observe_task")
    name = next(entry["name"] for entry in call("search_supports", limit=40)["entries"] if entry["selectable"])
    for supports in ([name], ["", name]):
        draft = call("plan_build", ascendancy=task["ascendancies"][0]["name"], supports=supports)
        call("evaluate_build", draft_id=draft["draft_id"])
    first, second = seen
    error = "physical_socket_contents_or_gem_levels"
    assert error not in audit(*first) and error not in audit(*second)
    assert error in audit(*first[:-1], second[-1]) and error in audit(*second[:-1], first[-1])


def test_a_blocked_draft_and_a_kept_node_are_explained(room):
    """A model repeated one edit 95 times on a draft without an ascendancy."""
    call = room("ranger")
    env = call.reply.__self__
    entry = call("list_next_passives", draft_id=call("plan_build", ascendancy="Deadeye")["draft_id"],
                 ascendancy="ordinary", max_points=3)["entries"][-1]
    path = [node["id"] for node in entry["path"]]
    blank = call("edit_build", base_id="d0", add_nodes=[path[-1]])
    assert not blank["ready"] and f"plan_build with base_id {blank['draft_id']}" in blank["error_help"]
    chosen = call("plan_build", base_id=blank["draft_id"], ascendancy="Deadeye")
    assert chosen["ready"] and "error_help" not in chosen and path[-1] in env.drafts[chosen["draft_id"]]["plan"]["nodes"]
    both = call("plan_build", base_id=chosen["draft_id"], goals=[path[0], path[-1]])
    kept = call("edit_build", base_id=both["draft_id"], remove_nodes=[path[0]])
    assert [(row["id"], row["reason"].split(":")[0]) for row in kept["rejected_targets"]] == [(path[0], "still_on_a_path")]
    env.drafter.task["points"] = [1, 0]
    full = call("plan_exact_tree", ascendancy="Deadeye", exact_nodes=path)
    assert not full["ready"] and f"{len(path) - 1} ordinary" in full["error_help"]


def test_a_gem_that_disqualifies_a_build_is_explained(room):
    call = room("ranger")
    plan = lambda *gems: call("plan_build", ascendancy="Deadeye", supports=list(gems))["draft_id"]
    totem, clash, plain = (call("evaluate_build", draft_id=plan(*gems)) for gems in (
        ["Ballista Totem"], ["Living Lightning", "Barrage Support"], ["Mana Leech"]))
    assert "main_skill_or_scenario" in totem["errors"] and "Replace that gem" in totem["error_help"]
    assert clash["inactive_supports"] and "inactive_supports" in clash["error_help"]
    assert totem["eligible_dps"] is None and clash["eligible_dps"] is None
    assert not {"error_help", "inactive_supports"} & plain.keys()


def test_one_wrong_part_does_not_undo_an_edit(room):
    """A model repeated one edit 84 times because an invented mastery refused all of it."""
    call = room("ranger")
    base = call("plan_build", ascendancy="Deadeye")["draft_id"]
    entry = call("list_next_passives", draft_id=base, ascendancy="ordinary")["entries"][0]["id"]
    edited = call("edit_build", base_id=base, add_nodes=[entry, 7], remove_nodes=[8],
                  masteries=[{"site":1,"effect":1}], gems=[{"socket":1,"name":"Mana Leech"}])
    assert edited["ready"] and edited["gained_nodes"] == [entry] and edited["supports"][0]["name"] == "Mana Leech"
    assert [(row["id"], row["reason"].split(":")[0]) for row in edited["rejected_targets"]] == [
        (8, "not_allocated"), (7, "unknown"), (1, "not_a_mastery_node")]


@pytest.mark.parametrize("track", ["templar", "ranger", "shadow"])
def test_a_rejected_request_does_not_return_in_a_later_edit(room, track):
    """A wrong mastery stayed in the saved draft. The next edit crashed on it, or bought it as a plain node."""
    call = room(track)
    env = call.reply.__self__
    graph = env.drafter.graph
    ascendancy = min(graph.asc)
    ordinary = lambda i: graph.nodes[i].get("ascendancy") is None
    mastery, notable = next((i, j) for i, node in sorted(graph.nodes.items()) if node["type"] == "Mastery"
                            for j in graph.edges[i] if graph.nodes[j]["type"] == "Notable" and ordinary(j))
    clean = env.drafts[call("plan_build", ascendancy=ascendancy, goals=[notable])["draft_id"]]
    bought = clean["plan"]["nodes"]
    plain = [j for i in bought for j in graph.edges[i]
             if j not in bought and graph.nodes[j]["type"] == "Normal" and ordinary(j)]
    connector = clean["routing"]["connector_nodes"][0]
    wrong = [{"site": site, "effect": 1} for site in (999999, mastery, connector, *dict.fromkeys(plain))]
    base = call("plan_build", ascendancy=ascendancy, goals=[notable, 999998], masteries=wrong[:24])
    assert base["ready"] and {row["id"] for row in base["rejected_targets"]} == {999998, *(m["site"] for m in wrong[:24])}
    saved = env.drafts[base["draft_id"]]
    assert (saved["action"], saved["routing"]) == (clean["action"], clean["routing"])
    gem = [{"socket": env.editable_sockets[0], "name": min(env.drafter.selectable)}]
    for connector in clean["routing"]["connector_nodes"]:
        cut = call("edit_build", base_id=base["draft_id"], remove_nodes=[connector], gems=gem)
        assert cut["ready"] and cut["rejected_targets"] == [] and set(env.drafts[cut["draft_id"]]["plan"]["nodes"]) < set(bought)


def test_an_edit_repairs_an_illegal_exact_tree(room):
    call = room("ranger")
    env = call.reply.__self__
    graph = env.drafter.graph
    mastery, notable = next((i, j) for i, node in sorted(graph.nodes.items()) if node["type"] == "Mastery"
                            for j in graph.edges[i] if graph.nodes[j]["type"] == "Notable")
    path = env.drafts[call("plan_build", ascendancy="Deadeye", goals=[notable])["draft_id"]]["plan"]["nodes"]
    effect = graph.nodes[mastery]["mastery_options"][0]["id"]
    tree = lambda nodes, masteries: call("plan_exact_tree", ascendancy="Deadeye", exact_nodes=nodes, masteries=masteries)
    gem = [{"socket": 1, "name": "Mana Leech"}]
    for illegal, left in ((tree([*path, mastery], [{"site": mastery, "effect": 1}]), [mastery]),
                          (tree([*path, mastery], []), [mastery]),
                          (tree(path, [{"site": 999999, "effect": 1}]), [999999]),
                          (tree([*path, mastery], [{"site": mastery, "effect": 1}] * 2), [mastery]),
                          (tree([graph.start, *path], []), [graph.start])):
        assert not illegal["ready"]  # plan_exact_tree itself stays strict.
        edited = call("edit_build", base_id=illegal["draft_id"], gems=gem)
        assert edited["ready"] and [row["id"] for row in edited["rejected_targets"]] == left
        assert env.drafts[edited["draft_id"]]["plan"]["nodes"] == sorted(path)
    wrong = tree([*path, mastery], [{"site": mastery, "effect": 1}])
    fixed = call("edit_build", base_id=wrong["draft_id"], masteries=[{"site": mastery, "effect": effect}])
    assert fixed["ready"] and fixed["rejected_targets"] == []


def test_an_exact_edit_buys_what_connects_and_fits(room):
    call = room("ranger")
    env = call.reply.__self__
    base = call("plan_build", ascendancy="Deadeye")["draft_id"]
    first, second = [call("list_next_passives", draft_id=base, ascendancy="ordinary", max_points=2)["entries"][k] for k in (0, -1)]
    exact = call("plan_exact_tree", ascendancy="Deadeye", exact_nodes=[first["id"]])
    far = next(i for i, node in env.drafter.graph.nodes.items() if node["type"] == "Keystone" and not node.get("ascendancy"))
    path = [node["id"] for node in second["path"]]
    edited = call("edit_build", base_id=exact["draft_id"], add_nodes=[far, *reversed(path)])
    assert edited["ready"] and set(path) <= {*edited["gained_nodes"], first["id"]}
    assert [(row["id"], row["reason"].split(":")[0]) for row in edited["rejected_targets"]] == [(far, "not_connected")]
    env.drafter.task["points"] = [len(path) + 1, 0]  # As if every point were spent.
    more = [e["id"] for e in call("list_next_passives", draft_id=edited["draft_id"], ascendancy="ordinary", max_points=1)["entries"]]
    if more:
        full = call("edit_build", base_id=edited["draft_id"], add_nodes=more[:3])
        assert full["ready"] and {row["reason"] for row in full["rejected_targets"]} <= {"over_budget", "missing_mastery_effect"}


def test_rejected_target_anonymous_id_is_not_leaked(room):
    from poe1bench.arena_core.masking import View
    call = room("ranger")
    view = View(call.catalog(), 5)
    view.opening(call.reply.__self__.hello())
    base = ranger_draft(call)
    action = view.action({"name":"plan_build","arguments":{"base_id":base["draft_id"],"goals":[7]}})
    result = view.reply(call.reply(action["name"],action["arguments"]))["result"]
    assert result["ready"] and result["rejected_targets"] == [{"id":7,"reason":"unknown_or_wrong_tree"}]
