import argparse
import importlib.util
import json
from pathlib import Path

import pytest

from poe1bench.arena_core.worker import read_reply

PATH = Path(__file__).parents[1] / "examples" / "local_chat_connector.py"
SPEC = importlib.util.spec_from_file_location("local_chat_connector", PATH)
connector = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(connector)
CALL = {"name": "observe_task", "arguments": {}}
TOOLS = [{"type": "function", "function": {"name": "observe_task", "parameters": {}}}]


def test_raw_response_preserved_and_host_reads_wrapped_action():
    raw = 'Please inspect:\n' + json.dumps(CALL)
    assert json.loads(connector.frame_text(raw)) == raw
    assert read_reply(connector.frame_text(raw)) == (CALL, "repaired")
    assert connector.frame_text("null") == "null"


def test_thought_excluded_and_multiple_api_calls_not_collapsed():
    calls = [{"id": "x", "type": "function", "function": {"name": "observe_task", "arguments": "{}"}}]
    raw, thought, problem = connector.reply_frame({"content": "", "reasoning_content": "private thought", "tool_calls": calls})
    assert "private thought" not in raw
    assert thought == "private thought" and problem is None
    assert read_reply(connector.frame_text(raw)) == (CALL, "repaired")
    raw, _, _ = connector.reply_frame({"tool_calls": calls * 2})
    assert read_reply(connector.frame_text(raw))[1] == "refused"
    assert connector.reply_frame({"content": "<think>hidden"}) == ("", "hidden", "unterminated_thought")


@pytest.mark.parametrize("mode", ["schema", "tools", "raw"])
def test_modes_log_raw_and_usage_without_silent_retry(tmp_path, mode):
    args = argparse.Namespace(log=str(tmp_path / "usage.jsonl"), model="dummy",
                              mode=mode, thinking_tokens=12, answer_tokens=32,
                              context_input_limit=100, context_keep=70, temperature=0.2, seed=1729)
    c = connector.Connector(args)
    c.opening({"tools": TOOLS})
    seen = []
    raw = json.dumps(CALL)
    def post(endpoint, body):
        seen.append((endpoint, body))
        if endpoint.endswith("/input_tokens"):
            return {"input_tokens": 50}
        if endpoint == "/tokenize":
            return {"tokens": [1, 2]}
        return {"choices": [{"message": {"content": raw, "reasoning_content": "thought"},
                             "finish_reason": "stop"}], "usage": {"prompt_tokens": 50, "completion_tokens": 7}}
    c.post = post
    answer, _ = c.next_reply()
    assert answer == raw
    body = seen[1][1]
    assert body["max_tokens"] == 44
    assert ("response_format" in body) == (mode == "schema")
    assert ("tools" in body) == (mode == "tools")
    assert sum(endpoint == "/v1/chat/completions" for endpoint, _ in seen) == 1
    setup, row = [json.loads(line) for line in (tmp_path / "usage.jsonl").read_text().splitlines()]
    assert setup["mode"] == mode
    assert row["raw_answer"] == raw and row["reasoning_tokens_retokenized"] == 2
    assert row["finish_reason"] == "stop"
    assert row["usage"]["completion_tokens"] == 7
    assert not any("reasoning_content" in msg for msg in c.body()["messages"])


def test_provider_error_is_recorded_not_retried(tmp_path):
    args = argparse.Namespace(log=str(tmp_path / "usage.jsonl"), model="dummy",
                              mode="raw", thinking_tokens=0, answer_tokens=8,
                              context_input_limit=100, context_keep=70, temperature=0.2, seed=1729)
    c = connector.Connector(args)
    c.opening({"tools": TOOLS})
    calls = []
    def post(endpoint, body):
        calls.append(endpoint)
        if endpoint.endswith("/input_tokens"):
            return {"input_tokens": 50}
        raise OSError("server unavailable")
    c.post = post
    with pytest.raises(OSError):
        c.next_reply()
    assert calls == ["/v1/chat/completions/input_tokens", "/v1/chat/completions"]
    row = json.loads((tmp_path / "usage.jsonl").read_text().splitlines()[-1])
    assert row["error"] == "OSError"


def test_answer_above_the_cap_costs_one_action(tmp_path):
    args = argparse.Namespace(log=str(tmp_path / "usage.jsonl"), model="dummy",
                              mode="schema", thinking_tokens=4, answer_tokens=1,
                              context_input_limit=100, context_keep=70, temperature=0.2, seed=1729)
    c = connector.Connector(args)
    c.opening({"tools": TOOLS})
    raw = json.dumps(CALL)
    def post(endpoint, body):
        if endpoint.endswith("/input_tokens"):
            return {"input_tokens": 50}
        if endpoint == "/tokenize":
            return {"tokens": [1, 2]}
        return {"choices": [{"message": {"content": raw}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 2}}
    c.post = post
    assert read_reply(connector.frame_text(c.next_reply()[0]))[1] == "refused"
    row = json.loads((tmp_path / "usage.jsonl").read_text().splitlines()[-1])
    assert row["raw_answer"] == raw and row["problem"] == "answer_token_limit" and "error" not in row


def test_context_drops_complete_turns_without_retry(tmp_path):
    args = argparse.Namespace(log=str(tmp_path / "usage.jsonl"), model="dummy",
                              mode="raw", thinking_tokens=0, answer_tokens=16,
                              context_input_limit=100, context_keep=70, temperature=0.2, seed=1729)
    c = connector.Connector(args)
    c.opening({"tools": TOOLS})
    c.feedback("first", {}, {"ok": True})
    c.feedback("second", {}, {"ok": True})
    counts = iter([150, 60])
    calls = []
    raw = json.dumps(CALL)
    def post(endpoint, body):
        calls.append(endpoint)
        if endpoint.endswith("/input_tokens"):
            return {"input_tokens": next(counts)}
        if endpoint == "/tokenize":
            return {"tokens": [1]}
        assert len(body["messages"]) == 4
        assert body["messages"][-2]["content"] == "second"
        return {"choices": [{"message": {"content": raw}, "finish_reason": "stop"}]}
    c.post = post
    assert c.next_reply()[0] == raw
    assert calls.count("/v1/chat/completions") == 1


def test_schema_lets_every_tool_call_end():
    """Each tool keeps its own limits: a free-form argument object let one model repeat IDs up to the token limit."""
    goals = {"type": "object", "additionalProperties": False, "required": ["base_id"], "properties": {
        "base_id": {"type": "string"}, "kind": {"type": "string", "enum": ["node"]},
        "goals": {"type": "array", "items": {"type": "integer"}, "maxItems": 24},
        "names": {"type": "array", "items": {"type": "string"}, "maxItems": 5}}}
    tools = TOOLS + [{"type": "function", "function": {"name": "extend_build", "parameters": goals}}]
    first, second, stop = connector.action_schema(tools)["anyOf"]
    assert first["properties"]["name"]["enum"] == ["observe_task"] and stop == {"type": "null"}
    arguments = second["properties"]["arguments"]
    assert arguments["additionalProperties"] is False and arguments["required"] == ["base_id"]
    assert arguments["properties"]["goals"] == goals["properties"]["goals"]
    assert arguments["properties"]["kind"] == goals["properties"]["kind"]
    assert arguments["properties"]["base_id"]["maxLength"] == 160
    assert arguments["properties"]["names"]["items"]["maxLength"] == 160
    assert "maxLength" not in goals["properties"]["base_id"]  # the public schema itself is untouched


def test_reply_cut_at_the_token_limit_is_labelled(tmp_path):
    args = argparse.Namespace(log=str(tmp_path / "usage.jsonl"), model="dummy",
                              mode="schema", thinking_tokens=0, answer_tokens=8,
                              context_input_limit=100, context_keep=70, temperature=0.2, seed=1729)
    c = connector.Connector(args)
    c.opening({"tools": TOOLS})
    raw = '{"name":"extend_build","arguments":{"goals":[1,1,1,'
    c.post = lambda endpoint, body: (
        {"input_tokens": 50} if endpoint.endswith("/input_tokens") else
        {"tokens": [1] * 8} if endpoint == "/tokenize" else
        {"choices": [{"message": {"content": raw}, "finish_reason": "length"}]})
    assert c.next_reply()[0] == raw  # sent on unchanged; the host refuses it
    assert read_reply(connector.frame_text(raw))[1] == "refused"
    row = json.loads((tmp_path / "usage.jsonl").read_text().splitlines()[-1])
    assert row["problem"] == "cut_at_token_limit"


def test_full_window_is_cut_in_one_block(tmp_path):
    """The kept turns stay an unchanged prefix for several turns, so the server can reuse what it has read."""
    args = argparse.Namespace(log=str(tmp_path / "usage.jsonl"), model="dummy",
                              mode="schema", thinking_tokens=0, answer_tokens=8,
                              context_input_limit=100, context_keep=70, temperature=0.2, seed=1729)
    c = connector.Connector(args)
    c.opening({"tools": TOOLS})
    timings = {"cache_n": 60, "prompt_n": 10, "prompt_ms": 5.0, "predicted_n": 4, "predicted_ms": 8.0}
    # The opening counts 20 tokens and each stored turn 10.
    c.post = lambda endpoint, body: (
        {"input_tokens": 20 + 5 * (len(body["messages"]) - 2)} if endpoint.endswith("/input_tokens") else
        {"tokens": [1]} if endpoint == "/tokenize" else
        {"choices": [{"message": {"content": json.dumps(CALL)}, "finish_reason": "stop"}], "timings": timings})
    dropped = []
    for _ in range(14):
        raw, message = c.next_reply()
        c.feedback(raw, message, {"ok": True})
        row = json.loads((tmp_path / "usage.jsonl").read_text().splitlines()[-1])
        assert row["counted_input"] <= 100 and row["timings"] == timings
        dropped.append(row["dropped_turns"])
    assert dropped == [0] * 9 + [4, 0, 0, 0, 4]


def test_context_keep_defaults_below_the_limit():
    base = ["--server", "http://127.0.0.1:1", "--model", "m", "--log", "x", "--mode", "schema"]
    assert connector.parse_args(base).context_keep == 9800
    with pytest.raises(SystemExit):
        connector.parse_args(base + ["--context-keep", "20000"])
