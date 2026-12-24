"""Serve one staged room. This process holds no inference credential."""

import errno
import json
from math import isfinite
import os
from pathlib import Path
from queue import Empty, Queue
import sys
from threading import Thread
from time import monotonic

from .assets import CATALOG_ROUTES, SAFETY_SECONDS, g1_enabled, suite_identity

ARTIFACTS = ("candidate.xml", "native.json", "grade.json")
WALL = SAFETY_SECONDS
BEST_ELIGIBLE = "best-eligible-v1"


def session_objective(opening):
    # Preserve the public field set. The version marker is part of the sealed start event.
    if opening.get("instructions", "").startswith(f"[{BEST_ELIGIBLE}] "):
        if not g1_enabled(opening["version"]) or opening.get("interface") != CATALOG_ROUTES:
            raise ValueError("The session objective requires G1 catalog routes")
        return BEST_ELIGIBLE
    return None


class PipeDeadline(TimeoutError):
    """A local process pipe operation did not complete by its deadline."""


class PipeCalls:
    """Serialize blocking Windows/Unix pipe I/O outside the controller thread."""
    def __init__(self, name):
        self.requests, self.results = Queue(), Queue()
        self.expired = False
        self.thread = Thread(target=self._serve, name=name, daemon=True)
        self.thread.start()

    def _serve(self):
        while (job := self.requests.get()) is not None:
            deadline, operation = job
            try:
                if monotonic() >= deadline:
                    raise PipeDeadline()
                value = operation()
            except Exception as exc:
                self.results.put((None, exc))
            else:
                self.results.put((value, None))

    def call(self, deadline, operation):
        # A timeout is terminal for this channel. A late frame must never be
        # mistaken for the response to a subsequent request.
        if self.expired or monotonic() >= deadline:
            self.expired = True
            raise PipeDeadline()
        self.requests.put((deadline, operation))
        try:
            value, error = self.results.get(timeout=max(0, deadline - monotonic()))
        except Empty as exc:
            self.expired = True
            raise PipeDeadline() from exc
        if monotonic() >= deadline or isinstance(error, PipeDeadline):
            self.expired = True
            raise PipeDeadline()
        if error is not None:
            raise error
        return value

    def close(self, timeout):
        # Caller first stops an owned child if it can still block a pipe.
        self.requests.put(None)
        self.thread.join(timeout=timeout)
        if self.thread.is_alive():
            raise PipeDeadline("Local process pipe cleanup did not complete")


def closed_host_pipe(exc):
    # Windows can report a disconnected standard pipe as EINVAL.
    return isinstance(exc, BrokenPipeError) or (sys.platform == "win32" and exc.errno == errno.EINVAL)


def emit(value):
    try:
        print(json.dumps(value, ensure_ascii=True, allow_nan=False), flush=True)
    except OSError as exc:
        if not closed_host_pipe(exc):
            raise
        raise BrokenPipeError("Arena output pipe closed") from exc


def stdin_lines(out, fd):
    with os.fdopen(fd, "rb", buffering=0) as source:
        pending = bytearray()
        while block := source.read(65536):
            pending.extend(block)
            while b"\n" in pending:
                line, _, rest = pending.partition(b"\n")
                out.put(bytes(line))
                pending = bytearray(rest)
        if pending:
            out.put(bytes(pending))
        out.put(None)


def separate_participant_stdin():
    fd = os.dup(sys.stdin.fileno())
    with open(os.devnull, "rb") as silent:
        os.dup2(silent.fileno(), sys.stdin.fileno())
    if sys.platform == "win32":
        import ctypes
        import msvcrt
        from ctypes import wintypes

        setter = ctypes.windll.kernel32.SetStdHandle
        setter.argtypes = [wintypes.DWORD, wintypes.HANDLE]
        setter.restype = wintypes.BOOL
        if not setter(-10, msvcrt.get_osfhandle(sys.stdin.fileno())):
            raise ctypes.WinError()
    return fd


def game(stage, room, track, version, assets, interface="classic", *, objective=None):
    if (suite_identity(track) != {"version": version, "interface": interface}
            or assets is not None or objective != BEST_ELIGIBLE):
        raise ValueError("Synthetic task, interface or objective mismatch")
    os.environ["POE_ARENA_RULESET"] = "g1"
    os.environ["POE_ARENA_SHADOW_LIFE"] = "0"
    os.environ["POE_ARENA_STRUCTURED_SHADOW_FAILURES"] = "1"
    from .demo import build
    build(stage, Path(os.environ["POB_REPO"]), track)
    sys.path.insert(0, str(stage / "work/agent26"))
    import environment as host
    host.RELEASE = version
    return host.Environment(track, room, g1=True, g2=True, routes=True, interface=interface, objective=objective)


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate JSON key")
    return result


def _finite(value):
    number = float(value)
    if not isfinite(number):
        raise ValueError("Nonfinite JSON number")
    return number


_JSON = json.JSONDecoder(object_pairs_hook=_unique, parse_constant=_finite, parse_float=_finite)


def decode_action_with_failure(line):
    """Decode the existing action envelope with a fixed, nonidentifying failure code."""
    malformed = {"name": "<malformed>", "arguments": {}}
    try:
        action = json.loads(line, object_pairs_hook=_unique, parse_constant=_finite, parse_float=_finite)
    except (ValueError, TypeError, RecursionError):
        return malformed, "json_decode_failed"
    if not isinstance(action, dict):
        return malformed, "action_not_object"
    required = {"name", "arguments"}
    if not required <= action.keys():
        return malformed, "action_fields_missing"
    if set(action) != required:
        return malformed, "action_fields_unexpected"
    if not isinstance(action["name"], str):
        return malformed, "action_name_not_string"
    try:
        json.dumps(action, ensure_ascii=False).encode("utf-8")
    except (ValueError, TypeError, RecursionError):
        return malformed, "json_decode_failed"
    return action, None


def decode_action(line):
    return decode_action_with_failure(line)[0]


def _objects(text):
    """Every JSON object outside the thought blocks of a reply. A tag inside a JSON value is only text."""
    head, seal, rest = text.partition("</think>")
    if seal and "<think>" not in head:
        text = rest  # The chat template had already opened the thought.
    found, at = [], 0
    while (brace := text.find("{", at)) >= 0:
        thought = text.find("<think>", at)
        if 0 <= thought < brace:
            end = text.find("</think>", thought)
            if end < 0:
                break
            at = end + len("</think>")
            continue
        try:
            value, at = _JSON.raw_decode(text, brace)
        except (ValueError, RecursionError):
            raise ValueError("json_decode_failed") from None
        found.append(value)
    return found


def _single_call(text):
    """The one call in a reply. Raises ValueError with a failure code when there is none or more than one."""
    found = _objects(text)
    if not found:
        raise ValueError("json_decode_failed")
    if len(found) != 1:
        raise ValueError("several_actions")
    call = found[0]
    if isinstance(call.get("tool_calls"), list) and len(call) == 1:
        found = call["tool_calls"]
        if len(found) != 1:
            raise ValueError("several_actions" if found else "action_name_missing")
        call = found[0]
    call = {key: value for key, value in call.items() if key not in ("type", "id", "index")}
    if isinstance(call.get("function"), dict) and len(call) == 1:
        call = call["function"]
    name = next((call.pop(key) for key in ("name", "tool", "tool_name", "function") if key in call), None)
    if not isinstance(name, str):
        raise ValueError("action_name_missing")
    arguments = next((call.pop(key) for key in ("arguments", "parameters", "args", "input") if key in call), None)
    if call:
        raise ValueError("action_fields_unexpected")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments, object_pairs_hook=_unique, parse_constant=_finite, parse_float=_finite)
        except (ValueError, RecursionError):
            raise ValueError("arguments_not_object") from None
    if arguments is not None and not isinstance(arguments, dict):
        raise ValueError("arguments_not_object")
    return {"name": name, "arguments": arguments or {}}


def read_reply(text):
    """Read a participant's reply. Returns the action and "exact", "repaired" or "refused".

    Chat templates and model APIs wrap a call in fences, prose or their own envelope. A reply that holds
    exactly one call has one meaning, so it is unwrapped. Tool fields and values are never guessed.
    A connector may send the model's raw text, line breaks included, as one JSON string.
    """
    if text.startswith('"'):
        try:
            text = json.loads(text).strip()
        except ValueError:
            pass
    if not text.strip():
        return {"name": "<malformed>", "arguments": {"problem": "empty_reply"}}, "refused"
    action, failure = decode_action_with_failure(text)
    if failure is None and isinstance(action["arguments"], dict):
        return action, "exact"
    try:
        action = _single_call(text)
        json.dumps(action, ensure_ascii=False).encode("utf-8")
        return action, "repaired"
    except (ValueError, AttributeError) as exc:
        code = str(exc) if type(exc) is ValueError else "json_decode_failed"
        return {"name": "<malformed>", "arguments": {"problem": code}}, "refused"


def serve(env, limit, *, managed_transport=False):
    queue = Queue(maxsize=2)
    timed = getattr(env, "objective", None) == BEST_ELIGIBLE
    completions = {}
    deadline = monotonic() + limit
    reason = "eof"
    try:
        if managed_transport:
            emit({"type": "arena_clock", "deadline": deadline, "names": env.public.name_catalog()})
        emit(env.hello())
        fd = separate_participant_stdin()
        Thread(target=stdin_lines, args=(queue, fd), daemon=True).start()
        while not env.done:
            try:
                line = queue.get(timeout=max(0, deadline - monotonic()))
            except Empty:
                reason = "wall_limit"
                break
            if monotonic() >= deadline:
                reason = "wall_limit"
                break
            if line is None:
                break
            if env.g1:
                action = decode_action(line)
            else:
                try:
                    action = json.loads(line)
                    if not isinstance(action, dict):
                        raise ValueError("Expected an action object")
                except (ValueError, UnicodeError):
                    action = {"name": "<malformed>", "arguments": {}}
            if monotonic() >= deadline:
                reason = "wall_limit"
                break
            reply = env.call(action.get("name"), action.get("arguments", {}))
            if timed and action.get("name") == "evaluate_build":
                remaining = deadline - monotonic()
                result = reply["result"]
                if result.get("native_call") is True:
                    cid = result["candidate_id"]
                    completions[cid] = {"candidate_id": cid, "action": reply["budget"]["actions_used"],
                                        "ticket": reply["budget"]["evaluations_used"],
                                        "limit_seconds": limit, "remaining_seconds": remaining}
            if env.done:
                reason = "host_closed"
            emit(reply)
    except BrokenPipeError:
        # A committed terminal action stands even if its reply cannot be sent.
        if reason != "host_closed":
            reason = "participant_disconnected"
    finally:
        env.finish("no_submission")
        (env.folder / "transport-stop.txt").write_text(reason, encoding="utf-8")
        # Write after play. Native runtime and worker deadline are different clocks.
        for cid, evidence in completions.items():
            path = env.folder / cid / "pob-timing.json"
            timing = json.loads(path.read_bytes())
            timing[BEST_ELIGIBLE] = evidence
            path.write_text(json.dumps(timing, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    stage, room, track, version, asset_path, interface, *options = sys.argv[1:]
    objective = BEST_ELIGIBLE if options[:1] == [BEST_ELIGIBLE] else None
    if objective:
        options = options[1:]
    if options not in ([], ["--managed-transport"]):
        raise ValueError("Unknown worker transport options")
    stage = Path(stage)
    env = game(stage, Path(room), track, version, Path(asset_path) if asset_path else None, interface, objective=objective)
    serve(env, WALL, managed_transport=bool(options))
