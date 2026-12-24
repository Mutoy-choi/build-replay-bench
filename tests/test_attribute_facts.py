"""Attribute cards and pre-evaluation previews agree with the pinned engine."""
import pytest

from poe1bench.arena_core.masking import View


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
    assert {key: {field: draft["attributes"][key][field] for field in ("value", "required")} for key in keys} == native


@pytest.mark.parametrize("seed", [None, 5])
def test_unmet_requirement_names_every_gem_behind_it(room, seed):
    call = room("ranger")
    names = ["Eclipse", "Awakened Empower", "Mana Leech", "Life Leech", "Added Fire Damage"]
    draft = call.reply("plan_build", {"ascendancy": "Deadeye", "supports": names})
    unmet = draft["result"]["attributes"]["Str"]
    needs = {name: call("inspect_entry", kind="support", key=name)["attribute_requirements_by_base_level"]["1"]["Str"]
             for name in names}
    behind = [name for name in names if needs[name] > unmet["value"]]
    assert unmet["required"] == max(needs.values()) and unmet["gems"] == behind and 1 < len(behind) < len(names)
    assert all(("gems" in row) == (row["value"] < row["required"]) for row in draft["result"]["attributes"].values())
    if seed is not None:  # The gem's name must not leak where names are hidden.
        view = View(call.catalog(), seed)
        shown = view.reply(draft)["result"]["attributes"]["Str"]["gems"]
        assert shown == [view.support[name] for name in behind]
