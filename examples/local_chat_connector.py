"""OpenAI-compatible loopback chat connector for the public JSONL suite.

No benchmark logic, model credentials or data files are used. The caller selects
the server capability explicitly. Start a reasoning-capable llama-server with
--reasoning-format deepseek --reasoning-budget N and set --thinking-tokens N
here. For servers without reasoning use zero. All requests, including failures,
are logged. A request that brought no answer is sent again unchanged; an answer
is never asked for twice.
"""
import argparse
import json
from pathlib import Path
import sys
from http.client import HTTPException
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

RETRY_SECONDS = (2, 10, 60, 180, 300)  # Waits after a request that brought no answer: a restart can take minutes.
OPENER = build_opener(ProxyHandler({}))  # The server is on this machine: never use a system proxy.


class NoAnswer(Exception):
    """The server failed on one completion while it still answers other requests."""


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def clean(value):
    """Replace lone surrogates, which no later JSON or UTF-8 step accepts."""
    return json.loads(encode(value).encode("utf-8", "replace"))


def bounded(schema):
    """Copy a public schema and cap strings that have no length limit, so that a constrained reply can end."""
    result = dict(schema)
    if result.get("type") == "string" and not {"enum", "const", "maxLength"} & result.keys():
        result["maxLength"] = 160  # the longest string the public tools accept
    if "items" in result:
        result["items"] = bounded(result["items"])
    if "properties" in result:
        result["properties"] = {key: bounded(value) for key, value in result["properties"].items()}
    return result


def action_schema(tools):
    """One branch per public tool with that tool's own arguments.

    With free-form arguments the server lets a model repeat list items until the token limit cuts the JSON.
    There is no null branch: a single token could end the run by accident. submit_build ends it on purpose.
    The host still validates every call.
    """
    return {"anyOf": [
        {"type": "object",
         "properties": {"name": {"type": "string", "enum": [tool["function"]["name"]]},
                        "arguments": bounded(tool["function"]["parameters"])},
         "required": ["name", "arguments"], "additionalProperties": False}
        for tool in tools]}


def split_thought(message):
    """Keep reasoning out of the participant pipe and the chat history. A tag inside a JSON value is only text."""
    answer = message.get("content") or ""
    thought = message.get("reasoning_content") or message.get("reasoning") or ""
    if not isinstance(answer, str) or not isinstance(thought, str):
        raise ValueError("Unexpected response content type")
    try:
        json.loads(answer)
        return answer, thought, None
    except (ValueError, RecursionError):
        pass
    head, seal, rest = answer.partition("</think>")
    if seal and "<think>" not in head:  # The chat template had already opened the thought.
        thought, answer = thought + head, rest
    kept, at = [], 0
    while (start := answer.find("<think>", at)) >= 0:
        brace = answer.find("{", at)
        if 0 <= brace < start:
            try:
                end = json.JSONDecoder().raw_decode(answer, brace)[1]
            except (ValueError, RecursionError):
                end = brace + 1
            kept.append(answer[at:end])
            at = end
            continue
        kept.append(answer[at:start])
        end = answer.find("</think>", start)
        if end < 0:
            return "".join(kept), thought + answer[start + len("<think>"):], "unterminated_thought"
        thought += answer[start + len("<think>"):end]
        at = end + len("</think>")
    return "".join([*kept, answer[at:]]), thought, None


def reply_frame(message):
    answer, thought, problem = split_thought(message)
    calls = message.get("tool_calls")
    if calls:
        # Keep the whole API envelope. The shared host parser, not the
        # connector, decides whether exactly one complete call was supplied.
        return encode({"tool_calls": calls}), thought, problem
    return answer, thought, problem


def frame_text(raw):
    """Deliberate wire null stops the run; every other answer is one ASCII JSON string."""
    return "null" if raw.strip() == "null" else json.dumps(raw)


def free_path(path):
    """A suite of several tracks starts this command once per track. Never overwrite an earlier log."""
    path, number = Path(path), 1
    candidate = path
    while candidate.exists():
        number += 1
        candidate = path.with_name(f"{path.stem}-{number}{path.suffix}")
    return candidate


class Connector:
    def __init__(self, args):
        self.args = args
        self.history = []
        self.turn = 0
        self.failed_turns = 0
        self.replaced_results = 0
        self.log = free_path(args.log)
        self.log.parent.mkdir(parents=True, exist_ok=True)
        with self.log.open("x", encoding="utf-8"):
            pass

    def record(self, row):
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(encode(row) + "\n")

    def post(self, endpoint, data=None):
        request = Request(self.args.server.rstrip("/") + endpoint,
                          data=None if data is None else encode(data).encode("utf-8"),
                          headers={"Content-Type": "application/json"}, method="GET" if data is None else "POST")
        with OPENER.open(request, timeout=self.args.request_timeout) as response:
            return json.load(response)

    def ask(self, endpoint, data, failures):
        """Send a request again only while it has brought no answer. Every failure is logged."""
        for wait in (*RETRY_SECONDS, None):
            try:
                return self.post(endpoint, data)
            except (OSError, HTTPException, ValueError) as exc:  # HTTPError and timeouts are OSErrors.
                code = exc.code if isinstance(exc, HTTPError) else None
                failures.append({"error": type(exc).__name__, "code": code, "detail": self.detail(exc)})
                if code is not None and code < 500 and code != 429:
                    raise ValueError(f"The server refused the request: {failures[-1]['detail']}") from exc
                if code == 500 and len(failures) > 1:
                    # The same request fails again: the server cannot parse this answer.
                    raise NoAnswer(failures[-1]["detail"]) from exc
                if wait is None:
                    raise
                sleep(wait)

    @staticmethod
    def detail(exc):
        try:
            return (exc.read().decode("utf-8", "replace") if isinstance(exc, HTTPError) else str(exc))[:300]
        except OSError:
            return str(exc)[:300]

    def count_tokens(self, text):
        """A diagnostic. It must never cost an answer that has already arrived."""
        try:
            return len(self.post("/tokenize", {"content": text, "add_special": False})["tokens"]) if text else 0
        except (OSError, HTTPException, ValueError):
            return None

    def opening(self, opening):
        self.tools = opening["tools"]
        server = self.server_facts()
        instruction = (
            "You are a participant in a local build-design benchmark. Use only the public tools. "
            "Make exactly one tool call per reply; each tool argument belongs inside arguments. "
            + {"schema": "Use a JSON object with name and arguments. ",
               "raw": "Use a JSON object with name and arguments, or JSON null to end the run. ",
               "tools": "Use one native tool call. "}[self.args.mode] +
            "Read every result; do not guess IDs. Maximize the best eligible DPS within the rules. "
            "No explanation outside the single call."
        )
        self.base = [{"role": "system", "content": instruction},
                     {"role": "user", "content": encode(opening)}]
        self.record({"event": "setup", "mode": self.args.mode,
                     "model": self.args.model,
                     "thinking_tokens": self.args.thinking_tokens,
                     "answer_tokens": self.args.answer_tokens,
                     "max_completion_tokens": self.args.thinking_tokens + self.args.answer_tokens,
                     "context_input_limit": self.args.context_input_limit,
                     "context_keep": self.args.context_keep,
                     "temperature": self.args.temperature, "seed": self.args.seed, "server": server,
                     "server_contract": "llama-server reasoning-budget must match thinking_tokens"})

    def server_facts(self):
        """Fail before the first action if the server's window cannot hold a full turn."""
        try:
            facts = self.post("/props")
        except (HTTPError, ValueError):
            return None  # This server does not describe itself.
        except (OSError, HTTPException) as exc:
            raise SystemExit(f"No server answers at {self.args.server}: {exc}") from None
        window = (facts.get("default_generation_settings") or {}).get("n_ctx")
        needed = self.args.context_input_limit + self.args.thinking_tokens + self.args.answer_tokens
        if type(window) is int and window < needed:
            raise SystemExit(f"The server gives each slot {window} tokens, but a turn needs {needed}: "
                             "--context-input-limit + --thinking-tokens + --answer-tokens.")
        return {"n_ctx": window, "slots": facts.get("total_slots"), "build": facts.get("build_info"),
                "model": Path(str(facts.get("model_path") or "")).name}

    def fit(self, failures):
        """Drop whole old turns until the request fits. The newest result always stays visible."""
        limit, target, dropped = self.args.context_input_limit, self.args.context_input_limit, 0
        while True:
            body = self.body()
            count = self.ask("/v1/chat/completions/input_tokens", body, failures)["input_tokens"]
            if count <= target or (len(self.history) <= 1 and count <= limit):
                return body, count, dropped
            if len(self.history) > 1:
                # A full window is cut to context_keep in one go: every cut makes the
                # server read all later turns again, so cutting each turn is slow.
                target = self.args.context_keep
                self.history.pop(0)
                dropped += 1
            elif self.history and self.shorten(self.history[0], count):
                self.replaced_results += 1
            else:
                raise ValueError("context_limit_pre_send")

    @staticmethod
    def shorten(group, count):
        """Replace a result that cannot fit by a note, so that the model does not wait for it in vain."""
        event = json.loads(group[-1]["content"])
        if "note" in event or "result" not in event:
            return False
        event = {key: value for key, value in event.items() if key != "result"}
        event["note"] = (f"The result does not fit in your context ({count} tokens with it). "
                         "Ask for less, for example with a smaller limit.")
        for message in group[1:]:
            message["content"] = encode(event)
        return True

    def body(self):
        result = {"model": self.args.model,
                  "messages": self.base + [item for group in self.history for item in group],
                  "temperature": self.args.temperature, "seed": self.args.seed + self.turn,
                  "max_tokens": self.args.thinking_tokens + self.args.answer_tokens, "stream": False}
        if self.args.mode == "schema":
            result["response_format"] = {
                "type": "json_schema", "json_schema": {"name": "public_action",
                    "strict": True, "schema": action_schema(self.tools)},
            }
        elif self.args.mode == "tools":
            result.update(tools=self.tools, tool_choice="auto", parallel_tool_calls=False)
        return result

    def next_reply(self):
        self.turn += 1
        started = monotonic()
        failures = []
        row = {"event": "turn", "turn": self.turn, "mode": self.args.mode,
               "seed": self.args.seed + self.turn}
        try:
            body, count, dropped = self.fit(failures)
            # replaced_results counts newest results that the model could not see. It should stay 0.
            row.update(counted_input=count, dropped_turns=dropped, replaced_results=self.replaced_results)
            try:
                response = clean(self.ask("/v1/chat/completions", body, failures))
                self.failed_turns = 0
            except NoAnswer:
                # One answer that the server cannot return costs one action, not the run.
                self.failed_turns += 1
                if self.failed_turns >= 3:
                    raise
                response = {"choices": [{"message": {"content": ""}, "finish_reason": "server_error"}]}
            choice = response["choices"][0]
            message = choice["message"]
            finish = choice.get("finish_reason")
            # llama-server's own split: tokens reused, read and written, with milliseconds.
            row.update(usage=response.get("usage"), finish_reason=finish, timings=response.get("timings"))
            raw, thought, problem = reply_frame(message)
            row["raw_answer"] = raw
            # Retokenized counts are separate diagnostics, not necessarily the
            # server's exact accounting (template tokens may also be charged).
            row["reasoning_tokens_retokenized"] = self.count_tokens(thought)
            row["answer_tokens_retokenized"] = self.count_tokens(raw)
            problem = {"server_error": "server_error", "length": "cut_at_token_limit"}.get(finish, problem)
            if not problem and not raw.strip():
                problem = "empty_answer"
            if (row["reasoning_tokens_retokenized"] or 0) > self.args.thinking_tokens + 8:
                # A small tolerated re-tokenization discrepancy accounts for
                # template end tokens. The actual server budget is independent.
                row["reasoning_budget_warning"] = True
            if (row["answer_tokens_retokenized"] or 0) > self.args.answer_tokens:
                # Unused thought budget can spill into the answer. A complete call is still a call.
                row["answer_budget_warning"] = True
            if problem:
                row["problem"] = problem
            return raw, message
        except Exception as exc:
            row.update(error=type(exc).__name__, error_detail=str(exc)[:300])
            raise
        finally:
            if failures:
                row["request_failures"] = failures
            row["elapsed_seconds"] = round(monotonic() - started, 6)
            self.record(row)

    def feedback(self, raw, message, event):
        calls = message.get("tool_calls")
        # Preserve actual native calls and tool feedback (including rejection)
        # for models with a native tool template. Hidden reasoning stays out.
        if (self.args.mode == "tools" and isinstance(calls, list) and calls and
                all(isinstance(call, dict) and isinstance(call.get("id"), str) for call in calls)):
            assistant = {"role": "assistant", "content": "", "tool_calls": calls}
            group = [assistant] + [{"role": "tool", "tool_call_id": call["id"],
                                     "content": encode(event)} for call in calls]
        else:
            group = [{"role": "assistant", "content": raw},
                     {"role": "user", "content": encode(event)}]
        self.history.append(group)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", required=True, help="Loopback http://127.0.0.1:PORT")
    parser.add_argument("--model", required=True)
    parser.add_argument("--log", required=True, help="Absolute path of a local JSONL file; an existing file gets a numbered neighbour. Never commit it")
    parser.add_argument("--mode", choices=("tools", "schema", "raw"), required=True,
                        help="Choose the server's documented capability; no automatic fallback")
    parser.add_argument("--thinking-tokens", type=int, default=0)
    parser.add_argument("--answer-tokens", type=int, default=1536)
    parser.add_argument("--context-input-limit", type=int, default=13800)
    parser.add_argument("--context-keep", type=int,
                        help="Input tokens left after a full window is cut (default: 70%% of the limit)")
    parser.add_argument("--request-timeout", type=float, default=900)
    parser.add_argument("--temperature", type=float, default=0.2)
    parser.add_argument("--seed", type=int, default=1729)
    args = parser.parse_args(argv)
    url = urlsplit(args.server)
    if (url.scheme != "http" or url.hostname not in ("127.0.0.1", "::1", "localhost")
            or url.username or url.password or url.path not in ("", "/")
            or url.query or url.fragment or not url.port):
        parser.error("Use a local loopback server URL without credentials or path")
    if (args.thinking_tokens < 0 or args.answer_tokens < 1
            or args.context_input_limit < 1 or args.request_timeout <= 0):
        parser.error("Token limits and timeout must be positive (thinking may be zero)")
    if not Path(args.log).is_absolute():
        parser.error("--log must be an absolute path: the suite runs agents in a temporary folder")
    if args.context_keep is None:
        args.context_keep = args.context_input_limit * 7 // 10
    if not 1 <= args.context_keep <= args.context_input_limit:
        parser.error("--context-keep must be between 1 and --context-input-limit")
    return args


def main(argv=None):
    args = parse_args(argv)
    connector = Connector(args)
    # Bytes, because the text encoding of the standard pipes depends on the system.
    receive, send = sys.stdin.buffer, sys.stdout.buffer
    connector.opening(json.loads(receive.readline()))
    while True:
        raw, message = connector.next_reply()
        frame = frame_text(raw)
        send.write(frame.encode("ascii") + b"\n")
        send.flush()
        if frame == "null":
            break
        line = receive.readline()
        if not line:
            break
        event = json.loads(line)
        if event.get("done"):
            break
        connector.feedback(raw, message, event)


if __name__ == "__main__":
    main()
