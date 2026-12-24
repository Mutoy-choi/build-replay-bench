"""v8 edit, ticket and prior measurement contract."""
import pytest


def ranger_draft(call):
    gems = ["Chance to Poison", "Withering Touch", "Overcharge", "Added Chaos Damage", "Elemental Proliferation"]
    return call("plan_build", ascendancy="Deadeye", supports=gems)


def test_tickets_pay_for_engine_runs(room):
    call = room("ranger")
    def evaluate(draft_id):
        return call.reply("evaluate_build", {"draft_id":draft_id})
    blank = evaluate("d0")
    assert blank["result"]["status"] == "invalid"
    assert blank["budget"]["actions_used"] == 1
    assert blank["budget"]["evaluations_used"] == 0
    assert blank["budget"]["native_evaluations"] == 0
    unknown = evaluate("unknown")
    assert not unknown["ok"] and unknown["budget"]["evaluations_used"] == 1
    invalid = call.reply("evaluate_build", {"draft_id":7})
    assert not invalid["ok"] and invalid["budget"]["evaluations_used"] == 2
    draft = ranger_draft(call)["draft_id"]
    fresh = evaluate(draft)
    assert fresh["result"]["native_call"]
    assert fresh["budget"]["native_evaluations"] == 1
    assert fresh["budget"]["evaluations_used"] == 3
    def measured_again(used):
        cached = evaluate(draft)
        assert cached["result"]["cached"] and not cached["result"]["native_call"]
        assert cached["result"]["requirements"] == fresh["result"]["requirements"]
        assert cached["budget"]["evaluations_used"] == used
        assert cached["budget"]["native_evaluations"] == 1
    measured_again(3)
    for _ in range(9):
        evaluate("unknown")
    measured_again(12)
    still_free = evaluate("d0")
    assert still_free["ok"] and still_free["result"]["status"] == "invalid"
    assert still_free["budget"]["evaluations_used"] == 12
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
