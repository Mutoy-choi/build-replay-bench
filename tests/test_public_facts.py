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
