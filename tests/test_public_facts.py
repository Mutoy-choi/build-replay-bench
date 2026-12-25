import pytest


@pytest.mark.parametrize("track", ["templar", "ranger", "shadow"])
def test_an_agent_need_not_know_a_gem_by_name(room, track):
    call = room(track)
    assert call("observe_task")["main_skill_facts"]["stats"]
    cards, offset = [], 0
    while offset is not None:
        page = call("search_supports", offset=offset, limit=40)
        cards += page["entries"]
        offset = page["next_offset"]
    # Level 1 Enlighten really does nothing, and its description says so.
    silent = {card["name"] for card in cards if not any(card["effects_by_base_level"].values())}
    assert cards and silent <= {"Enlighten", "Awakened Enlighten"}


@pytest.mark.parametrize("track", ["templar", "ranger", "shadow"])
def test_new_task_exposes_and_enforces_the_physical_floor(room, track):
    opening, call = room(track, with_opening=True)
    task = call("observe_task")
    field = "PhysicalMaximumHitTaken"

    assert opening["version"] == f"poe1-synthetic-3.30-v0.7-{track}-g1"
    assert opening["interface"] == "routes-v12-partial"
    assert f"{field} must be at least 1500." in opening["instructions"]
    assert "10800-second safety stop" in opening["instructions"]
    assert task["defense_floors"][field] == 1500

    # A low-defense CI candidate could satisfy the old floor. Use the local
    # graph and actual native readback, rather than a fabricated life result.
    passives = call("search_passives", query="Chaos Inoculation", node_type="Keystone")
    ci, = [entry["id"] for entry in passives["entries"] if entry["name"] == "Chaos Inoculation"]
    free = sum(slot["fixed"] is None for slot in task["main_group_slots"])
    gems = [entry["name"] for entry in call("search_supports", limit=40)["entries"]][:free]
    draft = call("plan_build", ascendancy=task["ascendancies"][0]["name"], goals=[ci], supports=gems)
    verdict = call("evaluate_build", draft_id=draft["draft_id"])

    assert verdict["native_call"]
    assert verdict["defense"]["LifeUnreserved"] == 1
    assert 1 <= verdict["defense"][field] < 1500
    assert verdict["floors"][field] == 1500
    assert verdict["status"] == "fail"
    assert verdict["eligible_dps"] is None
    assert verdict["deficits"][field] > 0
    assert field in verdict["errors"] or f"defense_{field}" in verdict["errors"]
