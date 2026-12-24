"""Attribute cards and pre-evaluation previews agree with the pinned engine."""
import pytest


@pytest.mark.parametrize("track", ["templar", "ranger", "shadow"])
def test_static_attribute_preview(room, track):
    call = room(track)
    task = call("observe_task")
    keys = {"Str", "Dex", "Int"}
    blank = call("get_draft", draft_id="d0")
    assert set(blank["attributes"]) == keys
    slots = [slot for slot in task["main_group_slots"] if slot["fixed"] is None]
    gems = call("search_supports", limit=40)["entries"]
    names = [entry["name"] for entry in gems][:len(slots)]
    for name in names:
        card = next(entry for entry in gems if entry["name"] == name)
        details = call("inspect_entry", kind="support", key=name)
        requirements = card["attribute_requirements_by_base_level"]["1"]
        assert set(requirements) == keys
        assert all(isinstance(n, int) and n >= 0 for n in requirements.values())
        assert requirements == details["attribute_requirements_by_base_level"]["1"]
    nodes = call("search_passives", query="Strength", node_type="Normal",
                 ascendancy="ordinary", limit=40)["entries"]
    goal = next(n["id"] for n in nodes if n["stats"] == ["+10 to Strength"])
    draft = call("plan_build", ascendancy=task["ascendancies"][0]["name"],
                 goals=[goal], supports=names)
    assert draft["ready"]
    assert draft["attributes"]["Str"]["value"] > blank["attributes"]["Str"]["value"]
    assert call("get_draft", draft_id=draft["draft_id"])["attributes"] == draft["attributes"]
    assert "defense" not in draft and "raw_dps" not in draft
    measured = call("evaluate_build", draft_id=draft["draft_id"])
    assert measured["native_call"]
    native = {key: {"value": measured["requirements"][key]["value"],
                    "required": measured["requirements"][key].get("required", 0)}
              for key in keys}
    assert draft["attributes"] == native
