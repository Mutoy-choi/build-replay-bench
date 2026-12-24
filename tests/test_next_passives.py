import random

import pytest


@pytest.mark.parametrize("track", ["templar", "ranger", "shadow"])
def test_listed_routes_are_what_the_planner_buys(room, track):
    call, rng = room(track), random.Random(1)
    task = call("observe_task")
    free = sum(slot["fixed"] is None for slot in task["main_group_slots"])
    gems = [entry["name"] for entry in call("search_supports", limit=40)["entries"]][:free]
    draft = call("plan_build", ascendancy=task["ascendancies"][0]["name"], supports=gems)["draft_id"]

    def owned(draft_id):
        return set(call("get_draft", draft_id=draft_id, compact=False)["plan"]["nodes"])

    for _ in range(3):
        before, direct = owned(draft), call("list_next_passives", draft_id=draft, limit=40)
        assert {entry["additional_paid_points"] for entry in direct["entries"]} == {1}
        page = call("list_next_passives", draft_id=draft, max_points=4, limit=40)
        assert not before & {entry["id"] for entry in page["entries"]}
        routes = [entry for entry in page["entries"] if entry["type"] != "Mastery"]
        for entry in rng.sample(routes, 4):
            after = call("edit_build", base_id=draft, add_nodes=[entry["id"]])
            bought = owned(after["draft_id"]) - before
            assert bought == {step["id"] for step in entry["path"]} | {entry["id"]}
            assert len(bought) == entry["additional_paid_points"]
            assert set(after["gained_nodes"]) == bought
            assert after["lost_nodes"] == after["disconnected_nodes"] == []
        draft = after["draft_id"]


def test_unknown_draft_or_other_ascendancy_is_refused(room):
    call = room("ranger")
    assert "error" in call("list_next_passives", draft_id="d99")
    assert "error" in call("list_next_passives", draft_id="d0", ascendancy="Juggernaut")
