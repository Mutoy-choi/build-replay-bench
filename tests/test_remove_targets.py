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

    # plan_build takes 24 targets, so a longer list could only grow before remove_goals.
    while len(details(draft)[0]["goals"]) <= 24:
        page = call("list_next_passives", draft_id=draft, node_type="Normal", limit=40)
        steps = [entry["id"] for entry in page["entries"] if not entry["ascendancy"]][:9]
        draft = call("extend_build", base_id=draft, goals=steps)["draft_id"]
    before = details(draft)
    page = call("list_next_passives", draft_id=draft, node_type="Notable", max_points=6, limit=40)
    added = [entry["id"] for entry in page["entries"] if not entry["ascendancy"]][:2]
    grown = call("extend_build", base_id=draft, goals=added)
    dropped = call("extend_build", base_id=grown["draft_id"], remove_goals=added)
    after = details(dropped["draft_id"])

    assert details(grown["draft_id"]) != before
    assert after == before

    goals = before[0]["goals"]
    swapped = call("extend_build", base_id=draft, goals=added, remove_goals=goals[-1:])
    assert details(swapped["draft_id"])[0]["goals"] == goals[:-1] + added

    refused = call("extend_build", base_id=draft, remove_goals=added)
    assert "error" in refused and not any(str(node) in str(refused) for node in added)
