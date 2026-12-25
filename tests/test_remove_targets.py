import pytest


@pytest.mark.parametrize("track", ["templar", "ranger", "shadow"])
def test_dropping_targets_undoes_adding_them(room, track):
    call = room(track)
    task = call("observe_task")
    free = sum(slot["fixed"] is None for slot in task["main_group_slots"])
    gems = [entry["name"] for entry in call("search_supports", limit=40)["entries"]][:free]
    draft = call("plan_build", ascendancy=task["ascendancies"][0]["name"], supports=gems)["draft_id"]

    def details(draft_id):
        draft = call("get_draft", draft_id=draft_id, compact=False)
        return draft["action"], draft["plan"]

    # plan_build takes 24 targets, so a longer list could only grow before edit_build.
    while len(details(draft)[0]["goals"]) <= 24:
        page = call("list_next_passives", draft_id=draft, node_type="Normal", limit=40)
        steps = [entry["id"] for entry in page["entries"] if not entry["ascendancy"]][:9]
        draft = call("edit_build", base_id=draft, add_nodes=steps)["draft_id"]
    before = details(draft)
    page = call("list_next_passives", draft_id=draft, node_type="Notable", max_points=6, limit=40)
    added = [entry["id"] for entry in page["entries"] if not entry["ascendancy"]][:2]
    grown = call("edit_build", base_id=draft, add_nodes=added)
    dropped = call("edit_build", base_id=grown["draft_id"], remove_nodes=added)
    after = details(dropped["draft_id"])

    assert details(grown["draft_id"]) != before
    assert after == before
    assert set(grown["gained_nodes"]) == set(details(grown["draft_id"])[1]["nodes"]) - set(before[1]["nodes"])
    assert set(dropped["lost_nodes"]) == set(grown["gained_nodes"])
    assert set(dropped["disconnected_nodes"]) <= set(dropped["lost_nodes"])

    goals = before[0]["goals"]
    swapped = call("edit_build", base_id=draft, add_nodes=added, remove_nodes=goals[-1:])
    assert details(swapped["draft_id"])[0]["goals"] == goals[:-1] + added

    refused = call("edit_build", base_id=draft, remove_nodes=added)
    # Nothing was there to remove: the edit says so and changes nothing.
    assert refused["unchanged_from_base"]
    assert refused["rejected_targets"] == [{"id": node, "reason": "not_allocated"} for node in sorted(added)]


@pytest.mark.parametrize("verdict", ["fail", "inconclusive"])
def test_bundled_keystone_retry_uses_latest_public_target(verdict):
    from poe1bench import search_participant as search

    opening = {"interface": "routes-v12-partial", "draft_id": "d0",
               "budget": {"actions_remaining": 100, "evaluations_remaining": 12}}
    policy = search.Policy(opening, variant="keystone-retry")
    # IDs are synthetic. Search results are public evidence of node type.
    policy.steps = (lambda: (yield))()
    next(policy.steps)
    policy.observe(search.tool("search_passives"), {
        "budget": opening["budget"], "done": True, "ok": True,
        "result": {"pages": [{"entries": [
            {"id": 17, "type": "Keystone", "target_field": "goals"},
            {"id": 23, "type": "Notable", "target_field": "goals"},
            {"id": 42, "type": "Keystone", "target_field": "goals"},
        ]}]},
    })
    candidate = {"draft_id": "d9", "status": verdict}
    draft = {"goals": [17, 42, 23]}
    attempted = set()
    edit = policy.repair(candidate, {}, attempted)
    assert next(edit) == search.tool("get_draft", draft_id="d9")
    assert edit.send(draft) == search.tool("edit_build", base_id="d9", remove_nodes=[42])
    assert edit.send({"ready": True, "matched_candidate_id": "c1"}) == search.tool(
        "edit_build", base_id="d9", remove_nodes=[17])
    with pytest.raises(StopIteration) as done:
        edit.send({"ready": True, "draft_id": "d10"})
    assert done.value.value == {"ready": True, "draft_id": "d10"}
    assert attempted == {("d9", "remove_keystone", 42), ("d9", "remove_keystone", 17)}


def test_keystone_retry_does_not_remove_on_pass():
    from poe1bench import search_participant as search
    opening = {"interface": "routes-v12-partial", "draft_id": "d0",
               "budget": {"actions_remaining": 100, "evaluations_remaining": 12}}
    policy = search.Policy(opening, variant="keystone-retry")
    policy.keystone_targets = {42}
    edit = policy.repair({"draft_id": "d9", "status": "pass"}, {}, set())
    assert next(edit)["name"] == "get_draft"
    action = edit.send({"goals": [42], "points_remaining": [10]})
    assert action["name"] == "search_passives"


def test_bundled_policy_is_action_limited_not_elapsed_time():
    from poe1bench import search_participant as search
    from poe1bench import arena
    from poe1bench.arena_core import worker

    class Clock:
        now = 0
        def __call__(self):
            return self.now

    clock = Clock()
    opening = {"interface": "routes-v12-partial", "draft_id": "d0",
               "budget": {"actions_remaining": 120, "evaluations_remaining": 12}}
    policy = search.Policy(opening, clock=clock, variant="keystone-retry")
    first = policy.choose()
    clock.now = 1200  # beyond the historical timer, within the safety stop
    assert policy.choose() == first
    assert arena.BUDGET == {"actions": 120, "evaluation_tickets": 12, "seconds": 10800}
    assert worker.WALL == 10800
