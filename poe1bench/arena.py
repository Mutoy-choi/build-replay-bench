"""Open a blank native PoB arena and independently replay one selected submission."""

import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from .arena_core import assets
from .arena_core.worker import ARTIFACTS, BEST_ELIGIBLE, PipeCalls, PipeDeadline, closed_host_pipe, session_objective

BUDGET = {"actions": 120, "evaluation_tickets": 12, "seconds": assets.SAFETY_SECONDS}
# Production startup can contain two native operations bounded at 120 s each.
# An admitted action can contain a native operation bounded at 120 s.
_WORKER_START_SECONDS = 270
_WORKER_REPLY_SECONDS = 180
_WORKER_EXIT_SECONDS = 5
_WORKER_CANCEL_SECONDS = 2


def _same_json(left, right):
    # Dict equality aliases JSON booleans and numbers in Python.
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(right, sort_keys=True, allow_nan=False)


def _finite_dps(value, label):
    if type(value) not in (int, float) or (type(value) is float and not isfinite(value)) or value < 0:
        raise ValueError(f"{label} must be a finite nonnegative number")
    return value


def _terminal_score(summary):
    status, selected = summary["status"], summary.get("candidate_id")
    score = _finite_dps(summary.get("score"), "Host terminal score")
    if status in ("no_submission", "action_limit"):
        if selected is not None or score != 0:
            raise ValueError("Unsubmitted room has a selected candidate or score")
    elif status == "submitted":
        if type(selected) is not str or not selected:
            raise ValueError("Submitted room has no candidate identifier")
    else:
        raise ValueError(f"Unscored host error or unknown termination: {status}")
    return score


def _candidate_outcome(chosen, score, *, public=False):
    status = chosen.get("status")
    if status == "pass":
        if score == 0:
            raise ValueError("Passing submission requires positive eligible DPS")
        # Older public ledgers can omit eligible DPS. Independent grading still
        # requires it from the candidate grade produced by the new replay.
        if not public or "eligible_dps" in chosen:
            eligible = _finite_dps(chosen.get("eligible_dps"), "Submitted candidate eligible DPS")
            if score != eligible:
                raise ValueError("Host score disagrees with the submitted candidate")
        return "valid_submission"
    if status not in ("fail", "inconclusive"):
        raise ValueError("Submitted candidate does not have a measured eligibility verdict")
    if score != 0:
        raise ValueError("Host score disagrees with the submitted candidate")
    return "invalid_submission" if status == "fail" else "inconclusive_submission"


def verdict(summary, candidates, transport_stop=None):
    score = _terminal_score(summary)
    selected = summary.get("candidate_id")
    outcome = "ended_without_submission"
    if summary["status"] == "submitted":
        if selected not in candidates:
            raise ValueError("Submitted candidate was not measured")
        outcome = _candidate_outcome(candidates[selected], score)
    if transport_stop in ("provider_fault", "participant_disconnected"):
        if selected is not None:
            raise ValueError("Transport faults cannot replace a committed submission")
        outcome = "provider_fault" if transport_stop == "provider_fault" else "transport_fault"
    unscored = {"inconclusive_submission", "provider_fault", "transport_fault"}
    return {"outcome": outcome, "candidate_id": selected, "host_score": score,
            "submitted_eligible_dps": score if outcome == "valid_submission" else None,
            "comparable_score": None if outcome in unscored else score,
            "first_pass_ticket": summary["first_pass_ticket"],
            "best_measured_eligible_dps": summary["best_observed_eligible_dps"],
            "budget": summary["budget"]}


def room_events(room, *, content=None):
    calls_bytes = (room / "calls.jsonl").read_bytes()
    rows = [json.loads(line) for line in calls_bytes.splitlines()]
    if not rows or rows[0]["event"] != "start":
        raise ValueError("Expected the opening of a public room")
    opening = rows[0]["data"]
    if any(row["event"] not in ("tool", "end") for row in rows[1:]):
        raise ValueError("Room contains an infrastructure failure or unknown event")
    ends = [i for i, row in enumerate(rows) if row["event"] == "end"]
    if len(ends) != 1 or ends[0] < len(rows) - 2:
        raise ValueError("Expected one final room seal")
    summary_bytes = (room / "summary.json").read_bytes()
    summary = json.loads(summary_bytes)
    if content is not None:
        content.update({"calls.jsonl": calls_bytes, "summary.json": summary_bytes})
    score = _terminal_score(summary)
    end = rows[ends[0]]["data"]
    _finite_dps(end.get("score"), "Ledger terminal score")
    if not _same_json(end, summary):
        raise ValueError("Host summary differs from its ledger")
    # The host logs end inside a successful submit before it logs that call.
    # Other tools cannot appear after end, and no tools can follow a commit.
    after_end = rows[ends[0] + 1:]
    if after_end and (after_end[0]["data"]["name"] != "submit_build" or after_end[0]["data"].get("ok") is not True):
        raise ValueError("Unexpected action after the terminal ledger record")
    calls = [row["data"] for row in rows if row["event"] == "tool"]
    if len(calls) != summary["budget"]["actions_used"] or len(calls) > BUDGET["actions"]:
        raise ValueError("Action count differs from the host budget")
    spent = 0
    measured = {}
    first = submission = None
    for i, call in enumerate(calls, 1):
        if call["budget"]["actions_used"] != i:
            raise ValueError(f"Nonconsecutive action number at {i}")
        if call["name"] == "submit_build" and call.get("ok") is True:
            if i != len(calls):
                raise ValueError("Unexpected action after committed submission")
            submission = call
        now = call["budget"]["evaluations_used"]
        if now == spent:
            continue
        if call["name"] != "evaluate_build" or now != spent + 1 or now > BUDGET["evaluation_tickets"]:
            raise ValueError(f"Invalid evaluation debit at {i}")
        spent = now
        current = call["result"]
        if current.get("native_call"):
            candidate = "c" + str(len(measured) + 1)
            if current.get("candidate_id") != candidate:
                raise ValueError(f"Invalid native candidate identifier at {i}")
            measured[candidate] = current
            if current["status"] == "pass" and first is None:
                first = spent
    if (spent != summary["budget"]["evaluations_used"] or first != summary["first_pass_ticket"]
            or len(measured) != summary["budget"]["native_evaluations"]):
        raise ValueError("Evaluation count or first passing ticket differs from the host budget")
    present = {p.name for p in room.iterdir() if p.is_dir() and p.name.startswith("c") and p.name[1:].isdigit()}
    if measured.keys() != present:
        raise ValueError("Room is missing an evaluated candidate or includes an extra one")
    if summary["status"] == "submitted":
        selected = summary["candidate_id"]
        arguments = submission["arguments"] if submission is not None else None
        if not isinstance(arguments, dict) or arguments.get("candidate_id") != selected:
            raise ValueError("Terminal candidate disagrees with the public submit_build action")
        if selected not in measured:
            raise ValueError("Public submission selects a candidate that was not measured")
        reply = submission["result"]
        if "candidate_id" in reply and reply["candidate_id"] != selected:
            raise ValueError("Terminal candidate disagrees with the public submission reply")
        if _finite_dps(reply.get("score"), "Public submission score") != score:
            raise ValueError("Terminal score disagrees with the public submission reply")
        chosen = measured[selected]
        if "status" in reply and reply["status"] != chosen["status"]:
            raise ValueError("Public submission reply disagrees with the measured eligibility verdict")
        _candidate_outcome(chosen, score, public=True)
    elif submission is not None:
        raise ValueError("Terminal record omits a committed public submission")
    if session_objective(opening):
        _worker_completions(room, calls, content)
    commands = [{"name": call["name"], "arguments": call["arguments"]} for call in calls]
    return opening, summary, commands, list(measured), rows


def _worker_completions(room, calls, content):
    """Validate the source worker clock against the exact native ticket sequence."""
    prior = BUDGET["seconds"]
    native = 0
    for call in calls:
        result, budget = call["result"], call["budget"]
        if result.get("native_call") is not True:
            continue
        native += 1
        cid = f"c{native}"
        if call["name"] != "evaluate_build" or not call["ok"] or result.get("candidate_id") != cid:
            raise ValueError("Invalid worker measurement identity")
        key = f"{cid}/pob-timing.json"
        raw = (room / key).read_bytes()
        timing = json.loads(raw)
        stamp = timing.get(BEST_ELIGIBLE) if isinstance(timing, dict) else None
        remaining = stamp.get("remaining_seconds") if isinstance(stamp, dict) else None
        if (type(remaining) not in (int, float) or not isfinite(remaining) or remaining > prior
                or (remaining <= 0 and budget["actions_used"] < len(calls))
                or not _same_json(stamp, {"candidate_id": cid, "action": budget["actions_used"],
                                          "ticket": budget["evaluations_used"], "limit_seconds": BUDGET["seconds"],
                                          "remaining_seconds": remaining})):
            raise ValueError("Invalid worker completion evidence")
        prior = remaining
        if content is not None:
            content[key] = raw


def room_hashes(room, measured, *, g1=False, content=None, opening=None):
    names = ["calls.jsonl", "summary.json", *(f"{cid}/{name}" for cid in measured for name in ARTIFACTS)]
    if g1:
        if opening and session_objective(opening):
            names.extend(f"{cid}/pob-timing.json" for cid in measured)
        names.append("transport-stop.txt")
        if (room / "participant-end.json").is_file():
            names.append("participant-end.json")
    return {name: sha256(content[name]).hexdigest() if content is not None and name in content
            else assets.digest(room / name) for name in names}


_EVALUATION_FIELDS = ("status", "eligible_dps", "raw_dps", "fingerprint", "defense", "mana", "errors",
                      "deficits", "requirements", "life", "resource", "unresolved")


def _compare_evaluation(left, right, fields, description):
    for field in fields:
        if field in left and field in right and not _same_json(left[field], right[field]):
            raise ValueError(f"{description}: {field}")


def _check_dps(record, label):
    if record.get("raw_dps") is not None:
        _finite_dps(record["raw_dps"], f"{label} raw DPS")
    if record["status"] == "pass" and record.get("errors"):
        raise ValueError(f"{label} passes with recorded errors")
    if "eligible_dps" not in record:
        return
    if record["status"] == "pass":
        eligible = _finite_dps(record["eligible_dps"], f"{label} eligible DPS")
        if eligible == 0 or ("raw_dps" in record and record["raw_dps"] != eligible):
            raise ValueError(f"{label} passing eligible DPS disagrees with raw DPS or is zero")
    elif record["eligible_dps"] is not None:
        raise ValueError(f"{label} ineligible candidate has eligible DPS")


def _check_native_grade(grade, native, label):
    native_status = native.get("status")
    # The fixed-input audit can turn any native result into a failed grade.
    if "status" in native and (native_status not in ("pass", "fail", "inconclusive")
                               or grade["status"] not in (native_status, "fail")):
        raise ValueError(f"{label} grade status contradicts the recorded native status")
    errors = grade.get("errors")
    if "errors" in grade and not isinstance(errors, list):
        raise ValueError(f"{label} recorded grade errors must be an array")
    native_errors = []
    for field in ("failures", "unresolved"):
        if field not in native:
            continue
        entries = native[field]
        if not isinstance(entries, list):
            raise ValueError(f"{label} recorded native {field} must be an array")
        if errors is not None and any(error not in errors for error in entries):
            raise ValueError(f"{label} recorded grade omits native {field}")
        native_errors.extend(entries)
    if native_errors and (native_status == "pass" or grade["status"] == "pass"):
        raise ValueError(f"{label} passes with recorded native failures or unresolved evidence")
    if (grade["status"] == "fail" and native_status in ("pass", "inconclusive") and "failures" in native
            and errors is not None and len(errors) <= len(native_errors)):
        raise ValueError(f"{label} failed grade lacks an audit failure beyond the native result")


def validate_room_candidates(calls, summary, grades, natives, *, g1, hashes=None):
    """Compare recorded judgments and native facts, retaining missing evidence by candidate."""
    confirmed, fingerprints, missing, draft_views = {}, set(), {}, {}
    passing_dps, incomplete_passing, previous_tickets = [], False, 0
    for call in calls:
        observed = call["result"]
        if call["name"] != "evaluate_build":
            if observed.get("native_call") or observed.get("cached"):
                raise ValueError("Candidate evidence on an action other than evaluate_build")
            if (call.get("ok") is True and call["name"] in (
                    "plan_build", "plan_exact_tree", "edit_build", "extend_build", "set_supports", "get_draft")
                    and isinstance(observed.get("draft_id"), str)):
                draft_views.setdefault(observed["draft_id"], {}).update(
                    (field, observed[field]) for field in ("fingerprint", "ready") if field in observed)
            continue
        tickets = call["budget"]["evaluations_used"]
        if type(tickets) is not int:
            raise ValueError("Invalid evaluation ticket count")
        charged = tickets == previous_tickets + 1
        previous_tickets = tickets
        cid = observed.get("candidate_id")
        native_call, cached = observed.get("native_call", False), observed.get("cached", False)
        if (type(native_call) is not bool or type(cached) is not bool or (native_call and cached)
                or (not native_call and not cached and cid is not None)):
            raise ValueError("Invalid native or cached evaluation marker")
        if not (native_call or cached):
            if (observed.get("status") in ("pass", "fail", "inconclusive")
                    or observed.get("eligible_dps") is not None or observed.get("raw_dps") is not None):
                raise ValueError("Unmeasured evaluation claims a measured verdict or DPS")
            continue
        label = f"Candidate {cid}"
        if (type(cid) is not str or call.get("ok") is not True or not (charged or cached)
                or not isinstance(call["arguments"], dict)):
            raise ValueError(f"{label} has no successful public evaluation")
        if (native_call or g1) and "draft_id" in observed and observed["draft_id"] != call["arguments"].get("draft_id"):
            raise ValueError(f"{label} evaluation draft differs from its public request")
        requested = call["arguments"].get("draft_id")
        if not isinstance(requested, str):
            raise ValueError(f"{label} evaluation has no requested draft identifier")
        draft = draft_views.get(requested, {})
        if draft.get("ready") is False:
            raise ValueError(f"{label} evaluation refers to a publicly unready draft")
        _compare_evaluation(draft, observed, ("fingerprint",), f"{label} differs from its public draft")
        if cached:
            if cid not in confirmed:
                raise ValueError(f"{label} cache has no earlier native evaluation")
            original, grade = confirmed[cid], grades[cid]
            if ("first_draft_id" in observed and "draft_id" in original
                    and observed["first_draft_id"] != original["draft_id"]):
                raise ValueError(f"{label} cached origin draft differs from its native evaluation")
            description = f"{label} cached result differs from its native evaluation"
            _compare_evaluation(observed, original, _EVALUATION_FIELDS, description)
            _compare_evaluation(observed, grade, _EVALUATION_FIELDS, description)
            _compare_evaluation(draft, original, ("fingerprint",), f"{label} cache differs from its public draft")
            _compare_evaluation(draft, grade, ("fingerprint",), f"{label} cache differs from its public draft")
            missing[cid].update(f"cache.{field}" for field in ("status", "fingerprint", "eligible_dps")
                                if field not in observed)
            continue
        if cid in confirmed or cid not in grades:
            raise ValueError(f"{label} does not identify a distinct recorded grade")
        confirmed[cid] = observed
        grade, native = grades[cid], natives.get(cid, {})
        if (not isinstance(grade, dict) or not isinstance(native, dict)
                or grade.get("status") not in ("pass", "fail", "inconclusive")):
            raise ValueError(f"{label} grade lacks a measured eligibility verdict")
        if observed.get("status") != grade["status"]:
            raise ValueError(f"{label} public status differs from the recorded grade")
        if (("native_call" in grade and grade["native_call"] is not True)
                or ("candidate_id" in grade and grade["candidate_id"] != cid)):
            raise ValueError(f"{label} recorded grade has a different candidate identity")
        _check_dps(grade, f"{label} grade")
        _check_dps(observed, f"{label} public result")
        _compare_evaluation(observed, grade, (*_EVALUATION_FIELDS, "draft_id"),
                            f"{label} public result differs from the recorded grade")
        _compare_evaluation(grade, native, ("raw_dps", "defense"),
                            f"{label} grade differs from recorded native data")
        _compare_evaluation(observed, native, ("raw_dps", "defense"),
                            f"{label} public result differs from recorded native data")
        _check_native_grade(grade, native, label)
        native_xml = [native[key] for key in ("xml_sha256", "character_xml_sha256") if key in native]
        if any(not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
               or (hashes is not None and hashes[f"{cid}/candidate.xml"] != digest) for digest in native_xml):
            raise ValueError(f"{label} native XML digest differs from the recorded candidate XML")
        fingerprint = grade.get("fingerprint", observed.get("fingerprint"))
        if "fingerprint" in grade or "fingerprint" in observed:
            if not isinstance(fingerprint, str) or not fingerprint or fingerprint in fingerprints:
                raise ValueError(f"{label} does not identify a distinct measured fingerprint")
            _compare_evaluation(draft, {"fingerprint": fingerprint}, ("fingerprint",),
                                f"{label} differs from its public draft")
            fingerprints.add(fingerprint)
        if grade["status"] == "pass":
            dps = grade.get("eligible_dps", observed.get("eligible_dps"))
            if dps is None:
                incomplete_passing = True
            else:
                if "raw_dps" in native and not _same_json(dps, native["raw_dps"]):
                    raise ValueError(f"{label} eligible DPS differs from recorded native raw DPS")
                passing_dps.append(dps)
        missing[cid] = {f"{source}.{field}" for source, record, fields in (
            ("public", observed, ("draft_id", "fingerprint", "eligible_dps", "raw_dps", "defense", "errors")),
            ("grade", grade, ("fingerprint", "eligible_dps", "raw_dps", "native_call", "defense", "errors")),
            ("native", native, ("status", "raw_dps", "defense", "failures")),
        ) for field in fields if field not in record}
        if not native_xml:
            missing[cid].add("native.candidate_xml_sha256")
    if confirmed.keys() != grades.keys():
        raise ValueError("Recorded candidate grades differ from the measured public candidates")
    reported_best = summary["best_observed_eligible_dps"]
    known_best = max(passing_dps, default=None)
    if reported_best is not None:
        _finite_dps(reported_best, "Host best eligible DPS")
    if ((not incomplete_passing and reported_best != known_best)
            or (incomplete_passing and (reported_best is None or reported_best == 0
                                       or (known_best is not None and reported_best < known_best)))):
        raise ValueError("Host best eligible DPS disagrees with measured candidate grades")
    return {cid: sorted(fields) for cid, fields in missing.items()}


def terminal_transport(room, summary, *, content=None):
    stop = ((room / "transport-stop.txt").read_text(encoding="utf-8") if content is None
            else content["transport-stop.txt"].decode("utf-8"))
    if stop not in ("host_closed", "eof", "wall_limit", "participant_disconnected"):
        raise ValueError("Unknown arena termination reason")
    if summary["status"] == "submitted" and stop != "host_closed":
        raise ValueError("Host termination disagrees with the committed submission")
    if content is None:
        path = room / "participant-end.json"
        if not path.is_file():
            return stop
        result = assets.read(path)
    else:
        if "participant-end.json" not in content:
            return stop
        result = json.loads(content["participant-end.json"])
    if (not isinstance(result, dict) or result.get("stop") not in ("host_closed", "wall_limit", "action_limit", "provider_fault")
            or not _same_json(result.get("applied_actions"), summary["budget"]["actions_used"])
            or (summary["status"] == "submitted" and result["stop"] != "host_closed")):
        raise ValueError("Participant termination disagrees with the public ledger")
    if summary["status"] == "no_submission" and result["stop"] in ("provider_fault","wall_limit"):
        return result["stop"]
    return stop


def _replay_receipt(identity, opening, summary, grades, hashes, transport, *, progress):
    receipt = {**identity, "track": opening["case"], **verdict(summary, grades, transport),
               "replayed_public_actions": summary["budget"]["actions_used"], "native_candidates": len(grades),
               "all_artifacts_matched": True, "source_sha256": hashes, **progress}
    if assets.g1_enabled(identity["version"]):
        receipt.update(transport_stop=transport, candidate_xml_byte_identical=True)
    if objective := session_objective(opening):
        receipt["objective"] = objective
    return receipt


def verify_replay_receipt(receipt, seal, opening, summary, grades, hashes, transport, *, progress):
    """Bind an already produced replay receipt to all source evidence of this room."""
    identity = {key: seal[key] for key in ("version", "interface", "kit_sha256", "assets") if key in seal}
    if (identity.get("version"), identity.get("interface")) != (opening["version"], opening.get("interface")):
        raise ValueError("Replay receipt source seal identifies a different room edition or interface")
    verify_room_seal(seal, identity, opening["case"], hashes, transport)
    if seal.get("objective") != session_objective(opening):
        raise ValueError("Replay objective differs from the source opening")
    expected = _replay_receipt(identity, opening, summary, grades, hashes, transport, progress=progress)
    if not isinstance(receipt, dict) or any(receipt.get(key) != expected.get(key) for key in (
            "version", "interface", "kit_sha256", "assets", "track", "source_sha256")):
        raise ValueError("Replay receipt identifies a different room or candidate evidence")
    for key, value in expected.items():
        if key not in receipt or not _same_json(receipt[key], value):
            raise ValueError(f"Replay receipt disagrees with checked source evidence: {key}")


def verify_room_seal(recorded, identity, track, hashes, transport):
    """Check a registered recording without requiring the replay OS to match."""
    if (not isinstance(recorded, dict) or track not in assets.SUITE_TRACKS or identity != assets.suite_identity(track)
            or recorded.get("kit_sha256") is not None or recorded.get("assets") is not None
            or recorded.get("track") != track
            or any(recorded.get(key) != value for key, value in identity.items())
            or recorded.get("interface") != identity.get("interface")
            or recorded.get("sha256") != hashes
            or (transport is not None and recorded.get("transport_stop") != transport)):
        raise ValueError("The source room or its grading inputs differ from the seal")
    engine = recorded.get("engine")
    if not isinstance(engine, dict) or engine.get("pob_commit") != assets.PIN:
        raise ValueError("The source room engine differs from the pinned PoB release")
    if assets.g1_enabled(identity["version"]):
        if "luajit_commit" in engine or "utf8_sha256" in engine:
            valid_runtime = engine.get("luajit_commit") == assets.LINUX_LUA and all(
                isinstance(engine.get(key), str) and re.fullmatch(r"[a-f0-9]{64}", engine[key])
                for key in ("lua_sha256", "utf8_sha256")
            )
        else:
            valid_runtime = engine.get("lua_sha256") == assets.WINDOWS_LUA
        if not valid_runtime:
            raise ValueError("The source room runtime identity is invalid")


class _WorkerUnresponsive(subprocess.SubprocessError):
    def __init__(self, phase, seconds):
        self.phase, self.seconds = phase, seconds
        super().__init__(f"Arena infrastructure error: worker exceeded the {seconds:g}s {phase} limit")


def _wait_for_host(process, *, phase="exit", seconds=None):
    seconds = _WORKER_EXIT_SECONDS if seconds is None else seconds
    try:
        process.wait(timeout=seconds)
    except subprocess.TimeoutExpired as exc:
        raise _WorkerUnresponsive(phase, seconds) from exc
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, process.args)


def _windows_worker_job(process):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateJobObjectW
    create.argtypes, create.restype = (wintypes.LPVOID, wintypes.LPCWSTR), wintypes.HANDLE
    assign = kernel.AssignProcessToJobObject
    assign.argtypes, assign.restype = (wintypes.HANDLE, wintypes.HANDLE), wintypes.BOOL
    terminate = kernel.TerminateJobObject
    terminate.argtypes, terminate.restype = (wintypes.HANDLE, wintypes.UINT), wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes, close.restype = (wintypes.HANDLE,), wintypes.BOOL
    job = create(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    # Use the exact new process handle. The job then owns native descendants.
    if not assign(job, int(process._handle)):
        error = ctypes.WinError(ctypes.get_last_error())
        close(job)
        raise error

    cancelled = False

    def cancel():
        nonlocal cancelled
        if not cancelled and not terminate(job, 1):
            raise ctypes.WinError(ctypes.get_last_error())
        cancelled = True

    return cancel, lambda: close(job)


def _close_worker_input(process):
    if process.stdin is not None:
        try:
            process.stdin.close()
        except OSError as exc:
            if not closed_host_pipe(exc):
                raise


@contextmanager
def _owned_worker(command, **kwargs):
    process = subprocess.Popen(command, **kwargs)
    release = None
    pipe_busy = False

    def cancel():
        if process.poll() is None:
            process.kill()

    try:
        if sys.platform == "win32":
            cancel, release = _windows_worker_job(process)
        yield process, cancel
    except PipeDeadline as exc:
        # The operation still owns a file-object lock. Don't block the caller
        # by closing that file object here after a failed bounded join.
        pipe_busy = True
        raise _WorkerUnresponsive("pipe cleanup", _WORKER_CANCEL_SECONDS) from exc
    finally:
        try:
            cancel()
            process.wait(timeout=_WORKER_CANCEL_SECONDS)
        finally:
            if release is not None:
                release()
            if not pipe_busy:
                try:
                    _close_worker_input(process)
                finally:
                    if process.stdout is not None:
                        process.stdout.close()


class ArenaTransport:
    """Private process metadata and authenticated terminal recovery for a connector."""
    def __init__(self, process, room):
        self.process, self.room = process, room
        self.stdin, self.stdout = process.stdin, process.stdout
        self.io = PipeCalls("poe-arena-worker")
        self.opening_proof = self.names = None

    def _call(self, phase, seconds, operation):
        try:
            return self.io.call(monotonic() + seconds, operation)
        except PipeDeadline as exc:
            raise _WorkerUnresponsive(phase, seconds) from exc

    def read_opening(self):
        def read():
            preamble = json.loads(self.process.stdout.readline())
            deadline = preamble.get("deadline") if isinstance(preamble, dict) else None
            if (type(deadline) not in (int, float) or not isfinite(deadline) or deadline <= 0
                    or preamble.get("type") != "arena_clock"):
                raise ValueError("Missing or invalid arena worker clock")
            proof = preamble.get("opening_proof")
            if "opening_proof" in preamble and not isinstance(proof, dict):
                raise ValueError("Invalid arena worker opening proof")
            opening = self.stdout.readline()
            if not opening.endswith(b"\n"):
                raise ValueError("Arena worker closed without a complete public opening")
            return deadline, proof, preamble.get("names"), json.loads(opening)

        self.deadline, self.opening_proof, self.names, opening = self._call("opening", _WORKER_START_SECONDS, read)
        return opening

    def dispatch(self, packet):
        def exchange():
            try:
                self.stdin.write(packet)
                self.stdin.flush()
                return self.stdout.readline()
            except OSError as exc:
                if not closed_host_pipe(exc):
                    raise
                return b""

        return self._call("action reply", _WORKER_REPLY_SECONDS, exchange)

    def recover_reply(self, action, completed):
        """Recover only an official timeout or an already committed terminal action."""
        _wait_for_host(self.process, phase="terminal exit")
        _, summary, commands, _, rows = room_events(self.room)
        terminal = terminal_transport(self.room, summary)
        if terminal == "wall_limit" and summary["status"] == "no_submission" and len(commands) == completed:
            return None
        if (terminal == "host_closed" and summary["status"] in ("submitted", "action_limit")
                and len(commands) == completed + 1 and _same_json(commands[-1], action)):
            last = next(row["data"] for row in reversed(rows) if row["event"] == "tool")
            if summary["status"] == "submitted" and (last["name"] != "submit_build" or not last["ok"]
                    or last["result"].get("candidate_id") != summary["candidate_id"]
                    or not _same_json(last["result"].get("score"), summary["score"])):
                raise ValueError("Terminal reply disagrees with the committed arena submission")
            return {**{key: value for key, value in last.items() if key != "arguments"}, "done": True}
        raise ValueError("Host pipe closed without a matching terminal arena record")


def run_host(args, identity, track, room, wire=None, participant=None):
    objective = getattr(args, "objective", None)
    if objective is not None and (objective != BEST_ELIGIBLE or not assets.g1_enabled(identity["version"])
                                  or identity.get("interface") != assets.CATALOG_ROUTES):
        raise ValueError("The session objective requires G1 catalog routes")
    engine = assets.verify_engine(args.pob, args.runtime)
    if room.exists():
        raise FileExistsError("Choose a fresh room directory")
    if identity != assets.suite_identity(track) or args.assets is not None:
        raise ValueError("Only the synthetic suite identity is supported")
    room.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="poe-arena-") as temporary, _worker_failure_receipt(room):
        stage = Path(temporary) / "host"
        assets.stage_host(stage, identity, track, args.kit, args.runtime)
        safe_env = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
                    "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "LANG", "LC_ALL"}
        env = {key: value for key, value in os.environ.items() if key.upper() in safe_env}
        env.update(POB_REPO=str(args.pob), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
        if args.runtime is not None:
            env.update(POE_LINUX_RUNTIME=str(args.runtime), POE_LINUX_BOOTSTRAP=str(assets.HERE / "launch.lua"))
        command = [sys.executable, "-B", "-u", "-m", "poe1bench.arena_core.worker",
                   str(stage), str(room), track, identity["version"], str(args.assets or ""), identity.get("interface","classic")]
        if objective:
            command.append(objective)
        if participant is not None:
            command.append("--managed-transport")
            with _owned_worker(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as (host, cancel):
                channel = ArenaTransport(host, room)
                try:
                    transport = participant(channel)
                except BaseException:
                    cancel()
                    raise
                finally:
                    channel.io.close(_WORKER_CANCEL_SECONDS)
                _close_worker_input(host)
                _wait_for_host(host)
        else:
            streams = ({"stdin": sys.stdin.buffer, "stdout": sys.stdout.buffer, "stderr": sys.stderr.buffer}
                       if wire is None else {"stdin": subprocess.PIPE, "stdout": subprocess.DEVNULL})
            with _owned_worker(command, env=env, **streams) as (host, cancel):
                _run_worker_standalone(host, wire, cancel)
            transport = None
        g1 = assets.g1_enabled(identity["version"])
        if g1 and assets.read(room / "summary.json")["status"] == "system_error":
            assets.write(room / "arena-failure.json", {"outcome": "engine_error", "comparable_score": None})
            raise ValueError("The arena stopped on an engine error")
        content = {} if objective else None
        opening, summary, _, measured, _ = room_events(room, content=content)
        if session_objective(opening) != objective:
            raise ValueError("Host returned a different session objective")
        if (opening["case"], opening["version"], opening.get("interface")) != (
                track, identity["version"], identity.get("interface")):
            raise ValueError("Host returned a different track, version or interface")
        if g1 and transport is not None:
            if terminal_transport(room, summary) == "wall_limit" and summary["status"] == "no_submission":
                transport["stop"] = "wall_limit"
            assets.write(room / "participant-end.json", transport)
        stop = terminal_transport(room, summary) if g1 else (room / "transport-stop.txt").read_text(encoding="utf-8")
        hashes = room_hashes(room, measured, g1=g1, content=content, opening=opening)
        seal = {**identity, "track": track, "engine": engine, "sha256": hashes, "transport_stop": stop}
        if objective:
            seal["objective"] = objective
        assets.write(room / "arena-seal.json", seal)
    return transport


@contextmanager
def _worker_failure_receipt(room):
    try:
        yield
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        path = room / "arena-failure.json"
        if not path.exists() and not (room / "arena-seal.json").is_file():
            room.mkdir(parents=True, exist_ok=True)
            failure = {"outcome": "infrastructure_error", "comparable_score": None}
            if isinstance(exc, _WorkerUnresponsive):
                failure.update(phase=exc.phase, limit_seconds=exc.seconds)
            assets.write(path, failure)
        if isinstance(exc, (KeyError, TypeError)):
            raise ValueError("Arena worker evidence is incomplete or malformed") from exc
        raise


def _run_worker_standalone(host, wire, cancel):
    # A direct pipe or replay has no per-action controller on the host side.
    # Its watchdog admits startup, the official room clock, and a final reply.
    seconds = _WORKER_START_SECONDS + BUDGET["seconds"] + _WORKER_REPLY_SECONDS + _WORKER_EXIT_SECONDS
    if wire is None:
        _wait_for_host(host, phase="standalone run", seconds=seconds)
        return
    deadline = monotonic() + seconds
    io = PipeCalls("poe-arena-replay")

    def write():
        try:
            host.stdin.write(wire)
        except OSError as exc:
            if not closed_host_pipe(exc):
                raise
        _close_worker_input(host)

    try:
        io.call(deadline, write)
    except PipeDeadline as exc:
        cancel()
        raise _WorkerUnresponsive("replay input", seconds) from exc
    finally:
        io.close(_WORKER_CANCEL_SECONDS)
    _wait_for_host(host, phase="replay exit", seconds=max(0, deadline - monotonic()))


def grade(args, identity):
    source, out = args.room, args.out
    if out.exists() or out.is_relative_to(source):
        raise ValueError("Write the independent replay to a fresh directory outside the room")
    if (source / "arena-failure.json").is_file():
        raise ValueError("Failed arena room has no independent grade")
    content = {}
    opening, summary, commands, measured, before = room_events(source, content=content)
    g1 = assets.g1_enabled(identity["version"])
    for cid in measured:
        for name in ARTIFACTS:
            path = f"{cid}/{name}"
            content[path] = (source / path).read_bytes()
    hashes = room_hashes(source, measured, g1=g1, content=content, opening=opening)
    transport = terminal_transport(source, summary) if g1 else None
    if (opening["version"], opening.get("interface")) != (identity["version"], identity.get("interface")):
        raise ValueError("Source room and requested ruleset or interface differ")
    seal = source / "arena-seal.json"
    if seal.is_file():
        recorded = assets.read(seal)
        verify_room_seal(recorded, identity, opening["case"], hashes, transport)
        if recorded.get("objective") != session_objective(opening):
            raise ValueError("Sealed objective differs from the source opening")
    elif g1:
        raise ValueError("G1 regrading requires a current arena seal")
    elif (source / "seal.json").is_file() and assets.read(source / "seal.json")["sha256"] != hashes:
        raise ValueError("The archived source room differs from its original seal")
    source_grades = {cid: json.loads(content[f"{cid}/grade.json"]) for cid in measured}
    source_native = {cid: json.loads(content[f"{cid}/native.json"]) for cid in measured}
    validate_room_candidates((row["data"] for row in before if row["event"] == "tool"),
                             summary, source_grades, source_native, g1=g1, hashes=hashes)
    out.parent.mkdir(parents=True, exist_ok=True)
    wire = b"".join(json.dumps(c, allow_nan=False).encode() + b"\n" for c in commands)
    with TemporaryDirectory(dir=out.parent, prefix="poe-regrade-") as temporary:
        stage = Path(temporary) / "result"
        repeat = stage / "room"
        if objective := session_objective(opening):
            args = argparse.Namespace(**{**vars(args), "objective": objective})
        run_host(args, identity, opening["case"], repeat, wire)
        _, new_summary, _, new_candidates, after = room_events(repeat)
        if not _same_json(summary, new_summary) or len(before) != len(after):
            raise ValueError("Independent PoB replay changed the room outcome or ledger length")
        source_evidence_gaps = set()
        for index, (original, current) in enumerate(zip(before, after, strict=True), 1):
            if not _same_json(original, current):
                raise ValueError(f"Independent PoB replay changed public event {index}")
            if original["event"] == "tool":
                call = original["data"]
                observed = call["result"]
                if call["name"] == "evaluate_build" and observed.get("native_call"):
                    fields = ("eligible_dps", "fingerprint") if observed["status"] == "pass" else ("fingerprint",)
                    source_evidence_gaps.update(f"evaluate_build.{name}" for name in fields if name not in observed)
                elif call["name"] == "submit_build" and call["ok"]:
                    source_evidence_gaps.update(f"submit_build.{name}" for name in ("candidate_id", "status")
                                                if name not in observed)
        candidates = {}
        for cid in new_candidates:
            for name in ARTIFACTS:
                original, current = content[f"{cid}/{name}"], (repeat / cid / name).read_bytes()
                if not (g1 and name == "candidate.xml"):
                    original = original.replace(b"\r\n", b"\n")
                    current = current.replace(b"\r\n", b"\n")
                if original != current:
                    raise ValueError(f"Independent PoB replay changed {cid}/{name}")
                if name == "grade.json":
                    candidates[cid] = json.loads(current)
        # Compute the progress diagnostics from the independently replayed
        # ledger and candidate artifacts, not the participant's report.
        from . import metrics
        replay_calls = [row["data"] for row in after if row["event"] == "tool"]
        replay_natives = {cid: assets.read(repeat / cid / "native.json") for cid in new_candidates}
        validation = metrics._validation_counts(opening["case"], candidates, replay_natives)
        progress = metrics._ledger_progress(replay_calls, validation["rule_violations_by_candidate"])
        report = _replay_receipt(identity, opening, new_summary, candidates, hashes, transport,
                                 progress=progress)
        if source_evidence_gaps:
            report["source_terminal_evidence_missing"] = sorted(source_evidence_gaps)
        assets.write(stage / "verdict.json", report)
        stage.rename(out)
    return report


