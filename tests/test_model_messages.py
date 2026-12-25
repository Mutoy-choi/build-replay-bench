"""What a model reads back: the field, the reason and the way out, also when names are hidden."""
import hashlib
import json

import pytest

from poe1bench.arena_core.masking import View, without_skill_names
from poe1bench.arena_core.worker import read_reply


@pytest.fixture(scope="module")
def many():
    return list(range(100, 145))


def test_a_wrong_call_names_the_field_and_the_reason(room, many):
    call = room("ranger")
    def error(tool, **arguments):
        reply = call.reply(tool, arguments)
        assert not reply["ok"]
        return reply["result"]["error"]
    assert error("plan_build", goals=many) == "invalid arguments: goals: has 45 items, at most 24 allowed"
    assert error("search_passives", query="x" * 300).startswith("invalid arguments: query: has 300 characters, at most ")
    assert error("evaluate_build", draft_id=1) == "invalid arguments: draft_id: must be string, not 1"
    assert error("plan_build", goals=[1, "2"]) == 'invalid arguments: goals[1]: must be integer, not "2"'
    assert error("search_passives", node_type="q" * 400).startswith("invalid arguments: node_type: must be one of ")
    assert "'draft_id' is a required property" in error("evaluate_build")
    assert error("get_draft", draft_id="d9") == "unknown draft id: the latest is d0"
    assert "it was empty" in error("<malformed>", **read_reply('""')[0]["arguments"])


def test_draft_errors_say_what_to_use(room):
    call = room("ranger")
    draft = call("plan_build", supports=["Mana Leech", "Nope"])
    names = {row["name"] for row in call("observe_task")["ascendancies"]}
    choice = next(e for e in draft["errors"] if e.startswith("choose_a_public_ascendancy:"))
    assert set(choice.split(":")[1].split(",")) == names
    # Tools number sockets from 1, and so does the message.
    assert draft["gem_issues"] == [{"socket": 2, "reason": "unavailable", "name": "Nope"}]
    assert draft["errors"] == [choice]


def test_hidden_names_survive_every_reply(room):
    call = room("ranger")
    view = View(call.catalog(), 5)
    view.opening(call.reply.__self__.hello())
    hidden = lambda tool, arguments: view.reply(call.reply(tool, arguments))
    mastery = call("search_passives", node_type="Mastery", ascendancy="ordinary", limit=1)["entries"][0]
    effect = call("inspect_entry", kind="node", key=str(mastery["id"]))["mastery_options"][0]["id"]
    draft = call("plan_build", ascendancy="Deadeye", supports=["Mana Leech", "?Nope"],
                 masteries=[{"site": mastery["id"], "effect": effect}])
    shown = hidden("get_draft", {"draft_id": draft["draft_id"]})["result"]
    assert shown["masteries"] == [{"site": view.node[mastery["id"]], "effect": view.effect[effect]}]
    assert shown["gem_issues"] == [{"socket": 2, "reason": "unavailable", "name": "Nope"}]
    names = next(e for e in hidden("get_draft", {"draft_id": "d0"})["result"]["errors"] if e.startswith("choose_a"))
    assert "Deadeye" not in names and set(names.split(":")[1].split(",")) == set(view.branch.values())
    # A reply may quote an ID or a gem. The participant must read its own symbol, not the native one.
    dropped = hidden("edit_build", {"base_id": "d0", "remove_nodes": [mastery["id"]]})["result"]["rejected_targets"]
    assert dropped == [{"id": view.node[mastery["id"]], "reason": "not_allocated"}]
    twice = hidden("plan_build", {"ascendancy": "Deadeye", "supports": ["Mana Leech", "Mana Leech"]})["result"]
    assert twice["gem_issues"] == [{"socket": 2, "reason": "duplicate", "name": view.support["Mana Leech"]}]
    unknown = view.action({"name": "edit_build", "arguments": {"base_id": "d0", "add_nodes": [7]}})
    listed = view.reply(call.reply(unknown["name"], unknown["arguments"]))["result"]["rejected_targets"]
    assert listed == [{"id": 7, "reason": "unknown"}]


def test_changed_nodes_are_listed_once(room):
    call = room("ranger")
    base = call("plan_build", ascendancy="Deadeye")["draft_id"]
    entry = call("list_next_passives", draft_id=base, ascendancy="ordinary")["entries"][0]["id"]
    reply = call.reply("edit_build", {"base_id": base, "add_nodes": [entry]})
    assert reply["result"]["edit"]["gained_nodes"] == [entry]
    assert "gained_nodes" not in json.dumps(reply["state"])
    assert "gained_nodes" not in json.dumps(call.reply("observe_task", {}))


def test_plural_skill_names_are_hidden_too():
    assert without_skill_names("+2 to maximum number of Summoned Mirage Archers", "X") == "+2 to maximum number of Summoned Xs"
    assert without_skill_names("Unleashed", "X") == "Unleashed"


def test_a_shortened_error_keeps_its_count_when_names_are_hidden(room):
    call = room("ranger")
    view = View(call.catalog(), 5)
    loose = [entry["id"] for entry in call("search_passives", node_type="Notable", ascendancy="ordinary", limit=40)["entries"]]
    reply = view.reply(call.reply("plan_exact_tree", {"exact_nodes": loose, "ascendancy": "Deadeye"}))
    error, = [e for e in reply["result"]["errors"] if e.startswith("unconnected_exact_nodes:")]
    assert f"({len(loose)} total; see full get_draft)" in error and "-" not in error


PINS = {
    ("poe1-synthetic-3.30-v0.7-templar-g1", "routes-v12-partial"): "fe7c176e90e36c40",
    ("poe1-synthetic-3.30-v0.7-ranger-g1", "routes-v12-partial"): "67b96176aa7960d5",
    ("poe1-synthetic-3.30-v0.7-shadow-g1", "routes-v12-partial"): "cfa6e660d36fb26b",
}


@pytest.mark.parametrize("track", ["templar", "ranger", "shadow"])
def test_a_text_change_needs_a_new_interface_id(room, track, many):
    """Results under one id must come from one interface. If this fails, change the id first and then the pin."""
    opening, call = room(track, with_opening=True)
    wrong = [("plan_build", {"goals": many}), ("plan_build", {}), ("evaluate_build", {"draft_id": "d0"}),
             ("edit_build", {"base_id": "d0", "add_nodes": [1]}), ("nope", {}), ("<malformed>", {"problem": "several_actions"})]
    seen = [opening, *(call.reply(name, arguments) for name, arguments in wrong)]
    digest = hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()[:16]
    assert PINS.get((opening["version"], opening["interface"])) == digest, digest
