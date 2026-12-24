import argparse
import importlib.util
import io
import json
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

from poe1bench.arena_core.worker import read_reply

PATH = Path(__file__).parents[1] / "examples" / "local_chat_connector.py"
SPEC = importlib.util.spec_from_file_location("local_chat_connector", PATH)
connector = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(connector)
CALL = {"name": "observe_task", "arguments": {}}
RAW = json.dumps(CALL)
TOOLS = [{"type": "function", "function": {"name": "observe_task", "parameters": {}}}]
EVENT = {"name": "observe_task", "ok": True, "result": {"a": 1}, "budget": {"actions_used": 1}, "done": False}
CHAT, COUNT = "/v1/chat/completions", "/v1/chat/completions/input_tokens"


def answer(content=RAW, finish="stop", **message):
    return {"choices": [{"message": {"content": content, **message}, "finish_reason": finish}]}


def http_error(code, body=b"{}"):
    return HTTPError("http://127.0.0.1", code, "scripted", {}, io.BytesIO(body))


class Server:
    """Scripted answers for one connector. An exception in the script is raised."""
    def __init__(self, script, *, tokens=lambda body: 50, props=None):
        self.script, self.tokens, self.props, self.seen = list(script), tokens, props or {}, []

    def __call__(self, endpoint, body=None):
        self.seen.append((endpoint, body))
        if endpoint == "/props":
            result = self.props
        elif endpoint == COUNT:
            result = {"input_tokens": self.tokens(body)}
        elif endpoint == "/tokenize":
            result = {"tokens": [1, 2]}
        else:
            result = self.script.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def asked(self):
        return [endpoint for endpoint, _ in self.seen].count(CHAT)


@pytest.fixture
def start(tmp_path, monkeypatch):
    monkeypatch.setattr(connector, "sleep", lambda seconds: None)

    def begin(server, **changes):
        args = {"server": "http://127.0.0.1:1", "log": str(tmp_path / "usage.jsonl"), "model": "dummy", "mode": "schema",
                "thinking_tokens": 0, "answer_tokens": 32, "context_input_limit": 100, "context_keep": 70,
                "temperature": 0.2, "seed": 1729, **changes}
        c = connector.Connector(argparse.Namespace(**args))
        c.post = server
        c.opening({"tools": TOOLS})
        return c
    return begin


def last(c):
    return json.loads(c.log.read_text(encoding="utf-8").splitlines()[-1])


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
def test_modes_log_the_answer_and_ask_once(start, mode):
    server = Server([{**answer(reasoning_content="thought"), "usage": {"prompt_tokens": 50}, "timings": {"cache_n": 1}}])
    c = start(server, mode=mode, thinking_tokens=12)
    assert c.next_reply()[0] == RAW and server.asked() == 1
    body = next(body for endpoint, body in server.seen if endpoint == CHAT)
    assert body["max_tokens"] == 44
    assert ("response_format" in body) == (mode == "schema") and ("tools" in body) == (mode == "tools")
    row = last(c)
    assert row["raw_answer"] == RAW and row["usage"]["prompt_tokens"] == 50 and row["timings"] == {"cache_n": 1}
    assert "thought" not in json.dumps(c.history) and "problem" not in row and "request_failures" not in row


def test_request_without_an_answer_is_sent_again_and_logged(start):
    server = Server([URLError("refused"), http_error(503, b"loading"), answer()])
    c = start(server)
    assert c.next_reply()[0] == RAW and server.asked() == 3
    assert [f["code"] for f in last(c)["request_failures"]] == [None, 503]
    chats = [body for endpoint, body in server.seen if endpoint == CHAT]
    assert chats[0] == chats[1] == chats[2]


def test_answer_the_server_cannot_return_costs_one_action(start):
    server = Server([http_error(500), http_error(500), answer()])
    c = start(server)
    raw, message = c.next_reply()
    assert read_reply(connector.frame_text(raw))[0]["arguments"] == {"problem": "empty_reply"}
    assert last(c)["problem"] == "server_error"
    c.feedback(raw, message, EVENT)
    assert c.next_reply()[0] == RAW


def test_broken_server_still_ends_the_run(start):
    c = start(Server([http_error(500)] * 6))
    for _ in range(2):
        c.feedback(*c.next_reply(), EVENT)
    with pytest.raises(connector.NoAnswer):
        c.next_reply()
    c = start(Server([http_error(400, b"exceeds the available context size")]))
    with pytest.raises(ValueError, match="exceeds the available context size"):
        c.next_reply()


def test_token_count_failure_does_not_cost_an_answer(start):
    server = Server([answer()])
    c = start(server)
    c.post = lambda endpoint, body=None: (_ for _ in ()).throw(OSError()) if endpoint == "/tokenize" else server(endpoint, body)
    assert c.next_reply()[0] == RAW and last(c)["answer_tokens_retokenized"] is None


def test_long_complete_answer_is_used(start):
    c = start(Server([answer()]), answer_tokens=1, thinking_tokens=4)
    assert c.next_reply()[0] == RAW and last(c)["answer_budget_warning"] is True


@pytest.mark.parametrize(("content", "finish", "problem"), [
    ('{"name":"extend_build","arguments":{"goals":[1,1,', "length", "cut_at_token_limit"), ("", "stop", "empty_answer")])
def test_unusable_answer_is_labelled(start, content, finish, problem):
    c = start(Server([answer(content, finish)]))
    assert read_reply(connector.frame_text(c.next_reply()[0]))[1] == "refused" and last(c)["problem"] == problem


@pytest.mark.parametrize(("text", "kept", "thought"), [
    (f"<think>a</think><think>b {{x}}</think>{RAW}", RAW, "ab {x}"),
    (f"plan {{x}}</think>{RAW}", RAW, "plan {x}"),
    (f"{RAW}<think>next</think>{RAW}", RAW + RAW, "next"),
    ('{"query":"<think>a</think>b"}', '{"query":"<think>a</think>b"}', ""),
    ('<think>a</think>{"query":"<think>b</think>"}', '{"query":"<think>b</think>"}', "a"),
])
def test_thoughts_stay_out_and_values_stay_whole(text, kept, thought):
    assert connector.split_thought({"content": text}) == (kept, thought, None)


def test_a_large_newest_result_survives_the_cut(start):
    """It fits in the window but not in context_keep. It used to be dropped with the old turns."""
    size = {"small": 30, "large": 60}
    c = start(Server([answer()] * 3, tokens=lambda body: 20 + sum(size[json.loads(m["content"])["result"]]
                                                                for m in body["messages"][3::2])))
    for result in ("small", "large"):
        c.feedback(RAW, {"content": RAW}, {**EVENT, "result": result})
    c.next_reply()
    assert [json.loads(group[-1]["content"])["result"] for group in c.history] == ["large"]
    assert last(c)["dropped_turns"] == 1 and last(c)["replaced_results"] == 0


def test_any_text_survives_the_pipe(start):
    for text in ("확인 " + RAW, "\u2728" + RAW, "\ud83d" + RAW):  # Korean, an emoji and half an emoji.
        c = start(Server([answer(text)]))
        raw, message = c.next_reply()
        frame = connector.frame_text(raw)
        assert frame.isascii() and read_reply(frame) == (CALL, "repaired")
        c.feedback(raw, message, EVENT)
        connector.encode(c.body()).encode("utf-8")


def test_full_window_is_cut_in_one_block(start):
    """The kept turns stay an unchanged prefix for several turns, so the server can reuse what it has read."""
    # The opening counts 20 tokens and each stored turn 10.
    c = start(Server([answer()] * 14, tokens=lambda body: 20 + 5 * (len(body["messages"]) - 2)))
    dropped = []
    for _ in range(14):
        c.feedback(*c.next_reply(), EVENT)
        assert last(c)["counted_input"] <= 100
        dropped.append(last(c)["dropped_turns"])
    assert dropped == [0] * 9 + [4, 0, 0, 0, 4]


@pytest.mark.parametrize("mode", ["schema", "tools"])
def test_result_that_cannot_fit_is_announced(start, mode):
    c = start(Server([answer()] * 3, tokens=lambda body: len(json.dumps(body["messages"])) // 40), mode=mode)
    calls = [{"id": "x", "type": "function", "function": {"name": "observe_task", "arguments": "{}"}}]
    message = {"content": "", "tool_calls": calls} if mode == "tools" else {"content": RAW}
    c.feedback(RAW, message, EVENT)
    c.feedback(RAW, message, {**EVENT, "result": {"entries": "x " * 9000}})
    c.next_reply()
    (group,) = c.history
    shown = json.loads(group[-1]["content"])
    assert "result" not in shown and "smaller limit" in shown["note"] and shown["budget"] == EVENT["budget"]
    assert last(c)["replaced_results"] == 1


def test_schema_lets_every_tool_call_end():
    """Each tool keeps its own limits: a free-form argument object let one model repeat IDs up to the token limit."""
    goals = {"type": "object", "additionalProperties": False, "required": ["base_id"], "properties": {
        "base_id": {"type": "string"}, "kind": {"type": "string", "enum": ["node"]},
        "goals": {"type": "array", "items": {"type": "integer"}, "maxItems": 24},
        "names": {"type": "array", "items": {"type": "string"}, "maxItems": 5}}}
    tools = TOOLS + [{"type": "function", "function": {"name": "extend_build", "parameters": goals}}]
    first, second = connector.action_schema(tools)["anyOf"]  # No null branch: one token must not end a run.
    assert first["properties"]["name"]["enum"] == ["observe_task"]
    arguments = second["properties"]["arguments"]
    assert arguments["additionalProperties"] is False and arguments["required"] == ["base_id"]
    assert arguments["properties"]["goals"] == goals["properties"]["goals"]
    assert arguments["properties"]["kind"] == goals["properties"]["kind"]
    assert arguments["properties"]["base_id"]["maxLength"] == 160
    assert arguments["properties"]["names"]["items"]["maxLength"] == 160
    assert "maxLength" not in goals["properties"]["base_id"]  # the public schema itself is untouched


def test_server_window_is_checked_before_the_first_action(start):
    facts = {"default_generation_settings": {"n_ctx": 131}, "model_path": "/private/folder/model.gguf"}
    with pytest.raises(SystemExit, match="131 tokens, but a turn needs 132"):
        start(Server([], props=facts))
    facts["default_generation_settings"]["n_ctx"] = 132
    assert last(start(Server([], props=facts)))["server"]["model"] == "model.gguf"
    with pytest.raises(SystemExit, match="No server answers"):
        start(Server([], props=URLError("refused")))


def test_each_track_gets_its_own_log(start):
    logs = [start(Server([])).log.name for _ in range(3)]
    assert logs == ["usage.jsonl", "usage-2.jsonl", "usage-3.jsonl"]


def test_arguments(tmp_path):
    base = ["--server", "http://127.0.0.1:1", "--model", "m", "--mode", "schema", "--log"]
    args = connector.parse_args(base + [str(tmp_path / "x")])
    assert args.context_keep == args.context_input_limit * 7 // 10
    assert args.context_input_limit + args.answer_tokens + 1024 <= 16384
    for wrong in (["relative.jsonl"], [str(tmp_path / "x"), "--context-keep", "20000"]):
        with pytest.raises(SystemExit):
            connector.parse_args(base + wrong)

def test_seed_changes_each_turn_but_not_each_retry(start):
    server = Server([URLError("refused"), answer(), answer()])
    c = start(server, seed=1729)
    for _ in range(2):
        c.feedback(*c.next_reply(), EVENT)
    chats = [body["seed"] for endpoint, body in server.seen if endpoint == CHAT]
    counts = [body["seed"] for endpoint, body in server.seen if endpoint == COUNT]
    assert chats == [1730,1730,1731]
    assert counts == [1730,1731]
    assert last(c)["seed"] == 1731
