import json

import pytest

from poe1bench.arena_core.worker import read_reply

CALL = {"name": "search_passives", "arguments": {"queries": ["maximum life"]}}
TEXT = json.dumps(CALL)
ARGUMENTS = json.dumps(CALL["arguments"])


def test_the_documented_form_is_read_as_is():
    assert read_reply(TEXT) == (CALL, "exact")


def test_a_connector_can_forward_raw_text_as_one_json_string():
    assert read_reply(json.dumps(TEXT + "\n")) == (CALL, "exact")
    assert read_reply(json.dumps(f"```json\n{TEXT}\n```")) == (CALL, "repaired")
    assert read_reply(json.dumps("I am done."))[1] == "refused"


@pytest.mark.parametrize("text", [
    f"```json\n{TEXT}\n```",
    f"I will look for life first.\n{TEXT}",
    f'<think>Maybe {{"name": "observe_task"}}?</think>{TEXT}',
    f"<think>First.</think><think>Second {{x}}.</think>{TEXT}",
    f"{TEXT}<think>Submit next?</think>",
    f"[{TEXT}]",
    f'{{"type": "function", "id": "call_1", "function": {TEXT}}}',
    f'{{"tool_calls": [{{"function": {TEXT}}}]}}',
    f'{{"name": "search_passives", "arguments": {json.dumps(ARGUMENTS)}}}',
    f'{{"name": "search_passives", "parameters": {ARGUMENTS}}}',
    f'{{"tool": "search_passives", "args": {ARGUMENTS}}}',
])
def test_one_wrapped_call_keeps_its_meaning(text):
    assert read_reply(text) == (CALL, "repaired")


def test_a_call_without_arguments_has_none():
    assert read_reply('{"name": "observe_task"}') == ({"name": "observe_task", "arguments": {}}, "repaired")


@pytest.mark.parametrize("text, problem", [
    ("", "empty_reply"),
    ("observe_task", "json_decode_failed"),
    (TEXT[:-4], "json_decode_failed"),
    ('{"name": "observe_task", "name": "submit_build"}', "json_decode_failed"),
    (TEXT + TEXT, "several_actions"),
    (f'{{"tool_calls": [{TEXT}, {TEXT}]}}', "several_actions"),
    (f'{{"tool_calls": [{TEXT}]}}{{"tool_calls": [{TEXT}]}}', "several_actions"),
    (f'{{"tool_calls": [{TEXT}]}}{TEXT}', "several_actions"),
    (f"{TEXT}<think>Next.</think>{TEXT}", "several_actions"),
    (f"<think>a</think>{TEXT}<think>b</think>{TEXT}", "several_actions"),
    ('{"tool_calls": []}', "action_name_missing"),
    ('{"arguments": {}}', "action_name_missing"),
    ('{"name": "search_passives", "queries": ["maximum life"]}', "action_fields_unexpected"),
    ('{"name": "observe_task", "arguments": [1]}', "arguments_not_object"),
    ('{"name": "observe_task", "arguments": "life"}', "arguments_not_object"),
])
def test_an_unclear_reply_is_refused_with_its_reason(text, problem):
    assert read_reply(text) == ({"name": "<malformed>", "arguments": {"problem": problem}}, "refused")


def test_a_thought_tag_inside_a_value_is_only_text():
    call = {"name": "search_passives", "arguments": {"query": "<think>a</think>b"}}
    assert read_reply(json.dumps(call)) == (call, "exact")
    assert read_reply("<think>x</think>" + json.dumps(call)) == (call, "repaired")


def test_the_agent_learns_the_format_and_why_a_reply_failed(room):
    opening, call = room("ranger", with_opening=True)
    form = '{"name": "observe_task", "arguments": {}}'
    assert form in opening["instructions"]
    for problem, reason in {"several_actions": "more than one", "action_fields_unexpected": "outside",
                            "json_decode_failed": "no complete"}.items():
        error = call("<malformed>", problem=problem)["error"]
        assert reason in error and form in error
    assert "observe_task" in call("read_task")["error"]
