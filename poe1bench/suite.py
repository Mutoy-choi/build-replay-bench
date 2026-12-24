"""Run the synthetic tasks with a public JSONL agent and independent PoB replay."""

import argparse
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from secrets import randbelow
from tempfile import TemporaryDirectory
from time import monotonic

from . import arena, metrics, search_participant
from .arena_core import assets, masking, worker








def _finish_jsonl(process):
    # A Windows venv launcher can exit before its child releases the working
    # directory. After the last complete frame, signal EOF and wait for both.
    if process is not None and process.poll() is None:
        arena._close_worker_input(process)
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass  # _PolicyProcess still enforces termination on context exit.


def _play(host, command, policy_sha256=None, *, name_seed=None, record=None):
    """Run the participant behind its name view and keep exactly what crossed its pipes."""
    opening = host.read_opening()
    view = masking.View(host.names, name_seed)
    transcript = []
    replies = {"exact": 0, "repaired": 0, "refused": 0}
    if record is None:
        end = _exchange(host, view, view.opening(opening), command, policy_sha256, transcript, replies)
    else:
        record.mkdir(parents=True, exist_ok=True)
        with (record / "agent-stderr.txt").open("wb") as errors:
            end = _exchange(host, view, view.opening(opening), command, policy_sha256, transcript, replies, errors)
    text = "".join(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in transcript).encode()
    if record is not None:
        (record / "participant-view.jsonl").write_bytes(text)
        assets.write(record / "name-map.json", view.mapping())
    shown = {"names": "anonymous" if view.anonymous else "original", "name_seed": name_seed,
             "transcript_sha256": sha256(text).hexdigest()}
    return {**end, "replies": replies, "view": shown}


def _exchange(host, view, event, command, policy_sha256, transcript, replies, errors=subprocess.DEVNULL):
    """Start a fresh trusted child. Only public JSONL crosses its pipes."""
    keep = {"SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR"}
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    env["PYTHONUTF8"] = "1"
    applied = 0
    transcript.append({"to_agent": event})
    with TemporaryDirectory(prefix="poe-jsonl-") as cwd, search_participant._PolicyProcess(
            command, cwd=cwd, env=env, policy_sha256=policy_sha256, stderr=errors) as agent:
        while not event.get("done"):
            evidence = {}
            packet = (json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n").encode()
            response = agent.exchange(applied + 1, packet, host.deadline, evidence)
            if response is None:
                if evidence.get("local_finish") == "declared":
                    _finish_jsonl(agent.process)
                    return {"stop": "host_closed", "applied_actions": applied, "participant_finish": "declared"}
                fault = "unexpected_eof" if evidence.get("participant_finished") else evidence["fault"]["kind"]
                return {"stop": "wall_limit" if fault == "policy_timeout" else "provider_fault",
                        "applied_actions": applied, "agent_fault": fault}
            text = response["message"]["content"]
            action, reading = worker.read_reply(text)
            replies[reading] += 1
            transcript.append({"from_agent": action, **({} if reading == "exact" else {reading: text[:4000]})})
            action = view.action(action)
            raw = host.dispatch(json.dumps(action, allow_nan=False).encode() + b"\n")
            event = json.loads(raw) if raw.endswith(b"\n") else host.recover_reply(action, applied)
            if event is None:
                break
            event = view.reply(event)
            transcript.append({"to_agent": event})
            applied += 1
        _finish_jsonl(agent.process)
    return {"stop": "wall_limit" if event is None else "host_closed", "applied_actions": applied}


def _domain_limit(track, reason):
    # Only known, fully observed limits can exclude an inconclusive candidate.
    # Unknown diagnostics (including malformed mine rows) invalidate the comparison.
    if track == "shadow":
        return reason in {"mana:candidate_uses_energy_shield_to_pay_for_skills",
                          "mana:opening_cadence_not_guaranteed_across_live_states"}
    return track == "ranger" and (reason == "additional_recovery_requires_contact_or_timing_evidence"
                                  or reason.startswith("unsupported_resource:"))


def _record(row, episode, receipt, end):
    """Apply the existing objective only to verified tasks, retaining G1 diagnostics."""
    evidence = episode["candidate_evidence"]
    stop = episode["termination_reason"]
    row.update(termination=stop, safety_stop=stop == "wall_limit", outcome=episode["outcome"],
               evaluation_statuses=episode["evaluation_statuses"],
               stage=episode["stage"], distinct_calls=episode["distinct_calls"],
               refusal_reasons=episode["refusal_reasons"],
               failed_rules=episode["failed_rules"],
               violations=episode["rule_violations_by_candidate"], unresolved=episode["unresolved_by_candidate"],
               regrade_sha256=evidence["replay_receipt_sha256"],
               artifacts_matched=receipt["all_artifacts_matched"],
               xml_matched=receipt["candidate_xml_byte_identical"],
               replayed_actions=receipt["replayed_public_actions"],
               submitted_candidate_id=episode["candidate_id"],
               submitted_eligible_dps=episode["submitted_eligible_dps"],
               submitted_raw_dps=episode["submitted_raw_dps"],
               native_seconds=episode["timing"]["pob_seconds"]["total"])
    # Shadow's native record lacks a redundant XML digest. Require the original
    # file hash in the verified receipt and exact replay bytes in its place.
    gaps = {cid: fields for cid, fields in evidence["missing"].items() if fields}
    row["evidence_gaps"] = gaps
    if (evidence["level"] != "archived_independent_replay"
            or receipt.get("source_terminal_evidence_missing") or not row["artifacts_matched"]
            or not row["xml_matched"] or any(
                episode["track"] != "shadow" or fields != ["native.candidate_xml_sha256"]
                or not evidence["xml_sha256"].get(cid)
                or evidence["xml_sha256"][cid] != receipt["source_sha256"].get(f"{cid}/candidate.xml")
                for cid, fields in gaps.items())):
        row.update(status="unverified", failure_type="incomplete_replay_evidence")
        return
    # Only an explicit JSON null distinguishes voluntary withdrawal from a broken agent.
    if stop not in ("host_closed", "wall_limit") and not (stop == "eof" and end.get("participant_finish") == "declared"):
        row.update(status="unverified", failure_type=end.get("agent_fault", stop))
        return
    row["g1_score"] = episode["comparable_score"]
    best = metrics._session_best(episode)
    if best.get("status") != "scored":
        row.update(status="unverified", failure_type=best["reason"])
        return
    margins = evidence["worker_remaining_seconds"]
    # A replay can reproduce a missing readback. Never convert that gap to a zero.
    for candidate in episode["candidate_diagnostics"]:
        if candidate["status"] != "inconclusive" or margins[candidate["candidate_id"]] <= 0:
            continue
        if not all(_domain_limit(episode["track"], reason) for reason in candidate["unresolved_reasons"]):
            row.update(status="unverified", failure_type="incomplete_native_evidence")
            return
    first = best["first_eligible"] or {}

    def elapsed(cid):
        return None if cid is None else arena.BUDGET["seconds"] - margins[cid]

    row.update(status="scored", score=best["score"], score_reason=best["reason"],
               failure_type=None if best["candidate_id"] else "no_eligible",
               first_eligible_id=first.get("candidate_id"), first_eligible_dps=first.get("eligible_dps"),
               first_eligible_action=first.get("action"), first_eligible_ticket=first.get("ticket"),
               first_eligible_seconds=elapsed(first.get("candidate_id")),
               best_eligible_id=best["candidate_id"], best_eligible_dps=best["score"] if best["candidate_id"] else None,
               best_action=best["winning_action"], best_ticket=best["winning_ticket"], best_seconds=elapsed(best["candidate_id"]),
               eligible_count=best["eligible_candidates"], late_count=sum(t <= 0 for t in margins.values()))


def _run(args, row, command):
    track = row["track"]
    root = args.out / track
    room, grade = args.regrade or root / "room", root / "grade"
    identity = assets.suite_identity(track)
    options = argparse.Namespace(pob=args.pob, runtime=args.runtime, room=room, out=grade,
                                 kit=None, assets=None, objective=arena.BEST_ELIGIBLE)
    phase = "source" if args.regrade else "play"
    started = monotonic()
    try:
        seal = room / "arena-seal.json"
        if args.regrade:
            recorded = assets.read(seal)
            engine = assets.verify_engine(args.pob, args.runtime)
            if (not isinstance(recorded, dict) or recorded.get("track") != track
                    or recorded.get("objective") != arena.BEST_ELIGIBLE
                    or any(recorded.get(k) != v for k, v in identity.items())
                    or "kit_sha256" in recorded or "assets" in recorded
                    or engine != recorded.get("engine") or engine != assets.verify_engine(args.replay_pob, args.runtime)):
                raise ValueError("Synthetic task, objective or engine differs from the sealed room")
            end = assets.read(room / "participant-end.json")
            row["play_seconds"] = None
            shown = end.get("view") or {}
            row.update(names=shown.get("names"), name_seed=shown.get("name_seed"))
        else:
            end = arena.run_host(options, identity, track, room,
                                 participant=lambda host: _play(
                                     host, command, row["baseline_sha256"], name_seed=row["name_seed"], record=root))
            row["play_seconds"] = monotonic() - started
        row.update(seal_sha256=assets.digest(seal), runtime_sha256=assets.read(seal)["engine"]["lua_sha256"])
        row.update({"replies_" + key: count for key, count in (end.get("replies") or {}).items()})
        row["agent_stopped"] = end.get("participant_finish") == "declared"
        if end.get("agent_fault") not in (None, "policy_timeout") and not args.regrade:
            print(f"{track}: the agent ended early ({end['agent_fault']}). See {root / 'agent-stderr.txt'}", file=sys.stderr)
        used = assets.read(room / "summary.json")["budget"]
        row.update(actions=used["actions_used"], evaluations=used["evaluations_used"],
                   native_evaluations=used["native_evaluations"])
        phase = "grade"
        options.pob = args.replay_pob
        started = monotonic()
        receipt = arena.grade(options, identity)
        row["regrade_seconds"] = monotonic() - started
        phase = "report"
        episode = metrics.episode_metrics(room, None, demo=True, replay_receipt=grade / "verdict.json")
        _record(row, episode, receipt, end)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        row.update(status="unverified", failure_type=phase + "_error", error_type=type(exc).__name__)
        print(f"{track} {phase} failed ({type(exc).__name__}): {exc}", file=sys.stderr)


def _save(out, summary):
    assets.write(out / "summary.json", summary)
    tasks = summary["tasks"]
    fields = dict.fromkeys(key for row in tasks for key in row)
    with (out / "summary.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(fields))
        writer.writeheader()
        writer.writerows(tasks)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="build-replay-bench suite", description=__doc__)
    parser.add_argument("--pob", type=Path, required=True)
    parser.add_argument("--replay-pob", type=Path, required=True, help="Second checkout of the pinned engine")
    parser.add_argument("--runtime", type=Path, help="Pinned Linux runtime")
    parser.add_argument("--out", type=Path, required=True, help="Fresh directory for rooms, receipts and summaries")
    parser.add_argument("--track", action="append", choices=assets.SUITE_TRACKS, help="Repeat to select tasks (default all)")
    parser.add_argument("--agent-id", help="Public model/configuration label for this external agent")
    parser.add_argument("--names", choices=("original", "anonymous"), default="original",
                        help="anonymous replaces unique passive, gem, item, class and skill names and all IDs with symbols")
    parser.add_argument("--name-seed", type=int, help="Symbol assignment for --names anonymous (default random, recorded)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--regrade", type=Path, metavar="ROOM",
                      help="Replay one sealed suite room with --track and an external fresh --out")
    mode.add_argument("--agent", nargs=argparse.REMAINDER, metavar="COMMAND",
                      help="Last option. Trusted JSONL executable and arguments, with absolute file paths")
    args = parser.parse_args(argv)
    tracks = args.track or assets.SUITE_TRACKS
    if args.name_seed is not None and args.names != "anonymous":
        parser.error("--name-seed requires --names anonymous")
    if args.regrade and args.names != "original":
        parser.error("A regrade reads the name view from the sealed room")
    name_seed = args.name_seed
    if args.names == "anonymous" and name_seed is None:
        name_seed = randbelow(2**32)
    if len(set(tracks)) != len(tracks):
        parser.error("Select each track once")
    args.pob, args.replay_pob, args.out = args.pob.resolve(), args.replay_pob.resolve(), args.out.resolve()
    if args.runtime:
        args.runtime = args.runtime.resolve()
    if args.regrade:
        if len(tracks) != 1:
            parser.error("--regrade requires exactly one --track")
        args.regrade = args.regrade.resolve()
        boundary = args.regrade
        if boundary.name == "room" and boundary.parent.name in assets.SUITE_TRACKS:
            boundary = boundary.parent.parent
        if args.out.is_relative_to(boundary):
            parser.error("Keep regrade output outside the original suite")
    if args.pob == args.replay_pob or (args.pob.is_dir() and args.replay_pob.is_dir()
                                      and args.pob.samefile(args.replay_pob)):
        parser.error("Use a different pinned PoB checkout for independent replay")
    source = Path(search_participant.__file__).resolve()
    if args.agent_id is not None and args.agent is None:
        parser.error("--agent-id requires --agent")
    if args.regrade:
        profile = "regrade/unknown-participant"
        command = None
    elif args.agent is None:
        profile = search_participant.MODEL
        command = [sys.executable, "-I", "-S", "-B", str(source)]
    else:
        if not args.agent:
            parser.error("--agent requires a command")
        profile = "external-jsonl"
        if args.agent_id is not None:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", args.agent_id):
                parser.error("Use a short public identifier with letters, digits, periods, underscores or hyphens")
            profile += "/" + args.agent_id
        command = [shutil.which(args.agent[0]) or args.agent[0], *args.agent[1:]]
    if args.out.exists():
        parser.error("Choose a fresh output directory")
    args.out.mkdir(parents=True)
    policy_digest = assets.digest(source) if profile == search_participant.MODEL else None
    summary = {"suite": assets.PUBLIC_SUITE, "ruleset": "g1", "interface": assets.CATALOG_ROUTES,
               "objective": arena.BEST_ELIGIBLE, "budget": arena.BUDGET, "pob_commit": assets.PIN,
               "profile": profile, "baseline_sha256": policy_digest,
               "timing": "monotonic wall seconds including process startup, replay separate; safety_stop rows are reported separately",
               "tasks": [{"track": track, "skill": assets.TRACKS[track], "profile": profile,
                          "baseline_sha256": policy_digest, "objective": arena.BEST_ELIGIBLE,
                          "python": sys.version.split()[0], "platform": sys.platform, "pob_commit": assets.PIN,
                          "version": assets.suite_identity(track)["version"],
                          "names": args.names, "name_seed": name_seed,
                          "status": "not_started", "failure_type": None, "score": None,
                          "seal_sha256": None, "regrade_sha256": None} for track in tracks]}
    for row in summary["tasks"]:
        row["status"] = "running"
        _save(args.out, summary)
        _run(args, row, command)
        _save(args.out, summary)
    print(json.dumps(summary, allow_nan=False))
    return int(any(row["status"] != "scored" for row in summary["tasks"]))


if __name__ == "__main__":
    sys.exit(main())
