"""OpenAI-compatible loopback chat connector for the public JSONL suite.

No benchmark logic, model credentials or data files are used. The caller selects
the server capability explicitly. Start a reasoning-capable llama-server with
--reasoning-format deepseek --reasoning-budget N and set --thinking-tokens N
here. For servers without reasoning use zero. All requests, including failures,
are accounted for; the connector never retries a completion.
"""
import argparse
import json
from pathlib import Path
import sys
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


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
    """One branch per public tool with that tool's own arguments, plus null to stop.

    With free-form arguments the server lets a model repeat list items until the token limit cuts the JSON.
    The host still validates every call.
    """
    return {"anyOf": [
        {"type": "object",
         "properties": {"name": {"type": "string", "enum": [tool["function"]["name"]]},
                        "arguments": bounded(tool["function"]["parameters"])},
         "required": ["name", "arguments"], "additionalProperties": False}
        for tool in tools] + [{"type": "null"}]}


def split_thought(message):
    """Never put reasoning in the participant pipe or back into its chat history."""
    answer = message.get("content") or ""
    thought = message.get("reasoning_content") or message.get("reasoning") or ""
    if not isinstance(answer, str) or not isinstance(thought, str):
        raise ValueError("Unexpected response content type")
    if "<think>" in answer:
        before, _, rest = answer.partition("<think>")
        inside, seal, after = rest.partition("</think>")
        if not seal:
            return "", thought + inside, "unterminated_thought"
        thought += inside
        answer = before + after
    elif "</think>" in answer:
        before, _, answer = answer.partition("</think>")
        thought += before
    return answer, thought, None


def reply_frame(message):
    answer, thought, problem = split_thought(message)
    calls = message.get("tool_calls")
    if calls:
        # Keep the whole API envelope. The shared host parser, not the
        # connector, decides whether exactly one complete call was supplied.
        return encode({"tool_calls": calls}), thought, problem
    return answer, thought, problem


def frame_text(raw):
    """Deliberate wire null stops the run; every other answer is one JSON string."""
    return "null" if raw.strip() == "null" else encode(raw)


class Connector:
    def __init__(self, args):
        self.args = args
        self.history = []
        self.turn = 0
        self.log = Path(args.log)
        self.log.parent.mkdir(parents=True, exist_ok=True)
        # A repeated run must use a fresh log.
        with self.log.open("x", encoding="utf-8"):
            pass

    def record(self, row):
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(encode(row) + "\n")

    def post(self, endpoint, data):
        request = Request(self.args.server.rstrip("/") + endpoint,
                          data=encode(data).encode("utf-8"),
                          headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(request, timeout=self.args.request_timeout) as response:
            return json.load(response)

    def count_tokens(self, text):
        if not text:
            return 0
        return len(self.post("/tokenize", {"content": text, "add_special": False})["tokens"])

    def opening(self, opening):
        self.tools = opening["tools"]
        instruction = (
            "You are a participant in a local build-design benchmark. Use only the public tools. "
            "Make exactly one tool call per reply; each tool argument belongs inside arguments. "
            "Use a JSON object with name and arguments, or JSON null to terminate when not using "
            "native tool calls. Native tool-calling mode should produce exactly one tool call. "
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
                     "temperature": self.args.temperature, "seed": self.args.seed,
                     "server_contract": "llama-server reasoning-budget must match thinking_tokens"})

    def body(self):
        result = {"model": self.args.model,
                  "messages": self.base + [item for group in self.history for item in group],
                  "temperature": self.args.temperature, "seed": self.args.seed,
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
        dropped = 0
        row = {"event": "turn", "turn": self.turn, "mode": self.args.mode}
        try:
            # Public history is dropped in complete turns, never by removing a
            # tool result alone. This is context counting, not a model retry.
            # A full window is cut to context_keep in one go: every cut makes the
            # server read all later turns again, so cutting each turn is slow.
            target = self.args.context_input_limit
            while True:
                body = self.body()
                count = self.post("/v1/chat/completions/input_tokens", body)["input_tokens"]
                if count <= target or (not self.history and count <= self.args.context_input_limit):
                    break
                if not self.history:
                    raise ValueError("context_limit_pre_send")
                target = self.args.context_keep
                self.history.pop(0)
                dropped += 1
            row.update(counted_input=count, dropped_turns=dropped)
            response = self.post("/v1/chat/completions", body)
            choice = response["choices"][0]
            message = choice["message"]
            # llama-server's own split: tokens reused, read and written, with milliseconds.
            row.update(usage=response.get("usage"), finish_reason=choice.get("finish_reason"),
                       timings=response.get("timings"))
            raw, thought, problem = reply_frame(message)
            row["raw_answer"] = raw
            # Retokenized counts are separate diagnostics, not necessarily the
            # server's exact accounting (template tokens may also be charged).
            row["reasoning_tokens_retokenized"] = self.count_tokens(thought)
            row["answer_tokens_retokenized"] = self.count_tokens(raw)
            if choice.get("finish_reason") == "length":
                problem = problem or "cut_at_token_limit"
            if row["reasoning_tokens_retokenized"] > self.args.thinking_tokens + 8:
                # A small tolerated re-tokenization discrepancy accounts for
                # template end tokens. The actual server budget is independent.
                row["reasoning_budget_warning"] = True
            if row["answer_tokens_retokenized"] > self.args.answer_tokens:
                # A total max_tokens limit alone permits unused thought budget
                # to spill into the answer. Send an empty reply, which the host
                # refuses: a long answer costs one action, not the whole run.
                problem, raw = "answer_token_limit", ""
            if problem:
                row["problem"] = problem
            row["elapsed_seconds"] = round(monotonic() - started, 6)
            self.record(row)
            return raw, message
        except Exception as exc:
            row.update(error=type(exc).__name__, error_detail=str(exc)[:300],
                       elapsed_seconds=round(monotonic() - started, 6), dropped_turns=dropped)
            self.record(row)
            raise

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
    parser.add_argument("--log", required=True, help="Fresh local JSONL file; never commit")
    parser.add_argument("--mode", choices=("tools", "schema", "raw"), required=True,
                        help="Choose the server's documented capability; no automatic fallback")
    parser.add_argument("--thinking-tokens", type=int, default=0)
    parser.add_argument("--answer-tokens", type=int, default=1024)
    parser.add_argument("--context-input-limit", type=int, default=14000)
    parser.add_argument("--context-keep", type=int,
                        help="Input tokens left after a full window is cut (default: 70%% of the limit)")
    parser.add_argument("--request-timeout", type=float, default=180)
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
    if args.context_keep is None:
        args.context_keep = args.context_input_limit * 7 // 10
    if not 1 <= args.context_keep <= args.context_input_limit:
        parser.error("--context-keep must be between 1 and --context-input-limit")
    return args


def main(argv=None):
    args = parse_args(argv)
    connector = Connector(args)
    opening = json.loads(sys.stdin.readline())
    connector.opening(opening)
    while True:
        raw, message = connector.next_reply()
        print(frame_text(raw), flush=True)
        if raw.strip() == "null":
            break
        line = sys.stdin.readline()
        if not line:
            break
        event = json.loads(line)
        if event.get("done"):
            break
        connector.feedback(raw, message, event)


if __name__ == "__main__":
    main()
