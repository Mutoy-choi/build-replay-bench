"""Read-only metrics for sealed public arena episodes without connector traces."""

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from math import ceil, isfinite
from os.path import commonprefix
from pathlib import Path
from statistics import mean, median
import json
import re

from .arena import (
    BEST_ELIGIBLE, _same_json, room_events, room_hashes, session_objective, terminal_transport,
    validate_room_candidates, verdict, verify_replay_receipt, verify_room_seal,
)
from .arena_core import assets


_EDIT_TOOLS = ("plan_build", "plan_exact_tree", "edit_build", "extend_build", "set_supports")
_SEARCH_TOOLS = ("search_catalog", "search_passives", "search_supports", "list_next_passives")
_INSPECT_TOOLS = ("observe_task", "inspect_entry", "get_draft", "list_candidates")


def _observed(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


def _error_kind(message):
    # Node IDs, budgets and validator descriptions vary across actions.
    code, _, context = message.partition(":")
    if code == "target_rejected" and ":" in context:
        return code + ":" + context.rsplit(":", 1)[-1]
    if code in ("mana", "life") and context:
        return code + ":" + context.split(":", 1)[0]
    return code


# Fixed parser codes only: never expose arbitrary participant text in summaries.
_REFUSAL_CODES = frozenset(("empty_reply", "json_decode_failed", "several_actions", "action_name_missing",
                            "action_fields_unexpected", "arguments_not_object"))


def _ledger_progress(calls, failed_rules):
    """Highest milestone witnessed by a public ledger, regardless of final score.

    A parsed but invalid tool call reaches stage 1. The default d0 does not
    count as a draft. An engine verdict can be ineligible or inconclusive and
    still reach stage 4. An eligible measured verdict reaches stage 5 even
    when the final session score is zero or unavailable (e.g. a safety stop).
    Failed rules count distinct measured candidates, not repeated cache hits.
    distinct_calls counts different accepted calls: a loop that repeats one
    well-formed call has every reply read but a count of one.
    """
    stage = 0
    refusals = Counter()
    distinct = set()
    for call in calls:
        name, result = call["name"], call["result"]
        if name == "<malformed>":
            args = call.get("arguments")
            problem = args.get("problem") if isinstance(args, dict) else None
            code = problem if isinstance(problem, str) and problem in _REFUSAL_CODES else "unknown"
            refusals[code] += 1
            continue
        stage = max(stage, 1)
        if not call["ok"]:
            continue
        distinct.add((name, json.dumps(call.get("arguments"), sort_keys=True)))
        if name in _EDIT_TOOLS and isinstance(result.get("draft_id"), str) and result["draft_id"] != "d0":
            stage = max(stage, 3 if result.get("ready") is True else 2)
        if name == "evaluate_build" and result.get("native_call") is True:
            stage = max(stage, 5 if result.get("status") == "pass" else 4)
    return {"stage": stage, "distinct_calls": len(distinct), "refusal_reasons": dict(sorted(refusals.items())),
            "failed_rules": dict(sorted(failed_rules.items()))}


def _exploration(calls, grades=None):
    calls_by_tool = Counter()
    repeats = Counter()
    edit_errors = Counter()
    tool_errors = Counter()
    action_outcomes = Counter()
    evaluation_statuses = Counter()
    seen = set()
    used = 0
    best = None
    missing_passing_dps = False
    first = None
    timeline = []
    for call in calls:
        name = call["name"]
        result = call["result"]
        budget = call["budget"]
        calls_by_tool[name] += 1
        signature = (name, json.dumps(call["arguments"], sort_keys=True, ensure_ascii=False))
        if signature in seen:
            repeats[name] += 1
        seen.add(signature)
        if name == "<malformed>":
            action_outcomes["malformed_action"] += 1
        elif not call["ok"]:
            kind = "host_error" if result["error"] == "organizer_engine_error" else "rejected_tool"
            action_outcomes[kind] += 1
        elif name in _EDIT_TOOLS and result.get("errors"):
            action_outcomes["edit_rule_feedback"] += 1
        elif name == "evaluate_build":
            kind = ("native_evaluation" if result.get("native_call") else
                    "cached_evaluation" if result.get("cached") else "unevaluated_draft")
            action_outcomes[kind] += 1
        else:
            action_outcomes["other_accepted"] += 1
        if not call["ok"]:
            error = "malformed_action" if name == "<malformed>" else _error_kind(result["error"])
            tool_errors[f"{name}:{error}"] += 1
        if name in _EDIT_TOOLS and call["ok"]:
            edit_errors.update(sorted({_error_kind(error) for error in result.get("errors", ())}))
        if budget["evaluations_used"] == used:
            continue
        used = budget["evaluations_used"]
        status = result.get("status", "tool_error")
        evaluation_statuses[status] += 1
        dps = result.get("eligible_dps", (grades or {}).get(result.get("candidate_id"), {}).get("eligible_dps"))
        cached = result.get("cached", False)
        entry = {"ticket": used, "action": budget["actions_used"], "status": status,
                 "candidate_id": result.get("candidate_id"), "cached": cached,
                 "native_call": result.get("native_call", False), "eligible_dps": dps}
        if status == "pass":
            if dps is None and "eligible_dps" not in result and grades is not None:
                missing_passing_dps = True
            elif not _observed(dps) or dps <= 0:
                raise ValueError("Passing evaluation lacks positive eligible DPS")
            if dps is not None:
                best = dps if best is None else max(best, dps)
            if first is None:
                first = {key: entry[key] for key in ("ticket", "action", "candidate_id", "eligible_dps")}
        if status == "invalid":
            edit_errors.update(sorted({_error_kind(error) for error in result.get("errors", ())}))
        timeline.append({**entry, "best_eligible_dps": None if missing_passing_dps else best})
    return {"calls_by_tool": dict(calls_by_tool), "duplicate_actions_by_tool": dict(repeats),
            "action_outcomes": dict(action_outcomes),
            "duplicate_actions": repeats.total(), "edit_errors": dict(edit_errors), "tool_errors": dict(tool_errors),
            "evaluation_statuses": dict(evaluation_statuses),
            "duplicate_evaluations": action_outcomes["cached_evaluation"],
            "first_eligible": first, "evaluation_timeline": timeline,
            "best_eligible_dps": None if missing_passing_dps else best}


def _shadow_legacy_unknowns(native, recorded):
    # Historical Shadow writers combined definite failures and measurement gaps.
    tags = {"missing_score_state", "unmeasured_life_cost_capacity", "ten_second_life_cost",
            "missing_hit_dps"}
    for pool in ("mana", "life"):
        evidence = native.get(pool, {})
        if evidence.get("status") == "inconclusive":
            tags.update(f"{pool}:{issue}" for issue in evidence.get("issues", ()))
    return {reason for reason in recorded if reason in tags or reason.startswith("missing_defense:")}


def _totem_attempts(native):
    attempts = native.get("tested_counts")
    if attempts is None:
        return None
    result = []
    for attempt in attempts:
        dps = attempt["dps"]
        unsupported = set(attempt.get("unresolved", ()))
        failed = {f"defense_{key}" for key in attempt["below"]}
        rotation_pass = attempt["rotation_pass"]
        reason = attempt["reason"]
        if not rotation_pass and reason and reason not in unsupported:
            failed.add(reason)
        if dps is None:
            if not any(issue.startswith("missing_native_dps") for issue in unsupported):
                unsupported.add("missing_native_dps")
        elif dps <= 0:
            failed.add("zero_hit_dps")
        if not rotation_pass and not reason and not unsupported:
            unsupported.add("missing_rotation_reason")
        resource_status = ("pass" if rotation_pass else
                           "fail" if reason and reason not in unsupported else "inconclusive")
        result.append({"count": attempt["count"], "dps": dps, "rotation_pass": rotation_pass,
                       "resource_status": resource_status, "rotation_reason": reason,
                       "status": "fail" if failed else "inconclusive" if unsupported else "pass",
                       "hard_reasons": sorted(failed), "unresolved_reasons": sorted(unsupported)})
    limit = native.get("limit")
    complete = (type(limit) is int and 0 < limit == len(result)
                and sorted(r["count"] for r in result) == list(range(1, limit + 1)))
    resource_states = {row["resource_status"] for row in result}
    resource_status = ("pass" if "pass" in resource_states else
                       "fail" if complete and resource_states == {"fail"} else "inconclusive")
    return {"limit": limit, "complete": complete, "resource_status": resource_status, "attempts": result}


def _validation_counts(track, grades, natives):
    hard, unresolved = Counter(), Counter()
    candidates = []
    for cid, grade in grades.items():
        native = natives[cid]
        unsupported = set(native.get("unresolved", ()))
        failed = set(native.get("failures", ()))
        errors = set(grade.get("errors", ()))
        if track == "shadow":
            unsupported.update(_shadow_legacy_unknowns(native, failed))
        if native.get("status") == "inconclusive":
            unsupported.update(failed)
        if grade["status"] == "inconclusive":
            unsupported.update(errors)
        elif grade["status"] == "fail":
            failed.update(errors)
        failed.difference_update(unsupported)
        totems = _totem_attempts(native) if track == "templar" else None
        if totems is not None and (fallback := native.get("mana", {}).get("reason")):
            # A failed diagnostic count can have a different outcome from another count.
            if totems["resource_status"] != "fail":
                failed.discard(fallback)
        hard.update(sorted({_error_kind(reason) for reason in failed}))
        unresolved.update(sorted({_error_kind(reason) for reason in unsupported}))
        detail = {"candidate_id": cid, "status": grade["status"], "hard_reasons": sorted(failed),
                  "unresolved_reasons": sorted(unsupported),
                  "defense_values": grade.get("defense", {}), "defense_floors": native.get("floors", {}),
                  "defense_shortfalls": grade.get("deficits", {}), "attribute_requirements": grade.get("requirements", {}),
                  "resource_details": grade.get("mana", {})}
        if track == "templar":
            detail["tested_totem_counts"] = totems
        candidates.append(detail)
    return {"rule_violations_by_candidate": dict(hard), "unresolved_by_candidate": dict(unresolved),
            "candidate_diagnostics": candidates}


def _samples(values, expected, scale=1):
    measured = [x for x in values if _observed(x)]
    total = sum(measured) if measured else None
    return {"total": total / scale if total is not None and scale != 1 else total,
            "observations": len(measured), "expected": expected}


PROVIDER_TIMINGS = {"provider_total_seconds": "total_duration",
                    "provider_generation_seconds": "eval_duration",
                    "provider_prefill_seconds": "prompt_eval_duration",
                    "provider_load_seconds": "load_duration"}


def _percentiles(values, expected):
    """Use a sample median for p50 and the nearest rank for p95."""
    measured = sorted(value for value in values if _observed(value))
    count = len(measured)
    return {"p50": median(measured) if count else None, "p95": measured[ceil(.95 * count)-1] if count else None,
            "observations": count, "expected": expected}


def _seconds(report):
    return {name: value / 1e9 if _observed(value := report.get(source)) else None
            for name, source in PROVIDER_TIMINGS.items()}


def _token_count(value):
    return value if type(value) is int and value >= 0 else None






def _throughput(pairs, expected):
    measured = [(count, seconds) for count, seconds in pairs
                if _observed(count) and _observed(seconds) and seconds > 0]
    rate = sum(count for count, _ in measured) / sum(seconds for _, seconds in measured) if measured else None
    return {"tokens_per_second": rate, "observations": len(measured), "expected": expected}


def request_metrics(turns, *, local_policy=False):
    """Summarize an ordered compact trace or a fixed-action request sample.

    The optional reply provides evidence for applied history. Prefix bytes are
    measured on the compact UTF-8 JSON messages array before provider rendering.
    """
    requests, responses, prefixes, retained_history, omitted_history, mtime_http = [], [], [], [], [], []
    local_exchange, local_legacy_wait, local_delivery, local_delivered_sizes = [], [], Counter(), []
    local_request_bytes = local_responses = 0
    elapsed_seconds = None
    previous = None
    prior_replies = 0
    if turns or local_policy:
        raise ValueError("Provider traces are not part of the synthetic suite")

    response_count, request_count = len(responses), len(requests)
    prompt = [r.get("prompt_eval_count") for r in responses]
    generated = [r.get("eval_count") for r in responses]
    cached = [_token_count(r.get("prompt_eval_cached_count")) for r in responses]
    token_pairs = [(total, hit) for raw, hit in zip(prompt, cached, strict=True)
                   if (total := _token_count(raw)) is not None and hit is not None and hit <= total]
    paired_total = sum(total for total, _ in token_pairs)
    phases = [_seconds(r) for r in responses]
    http = [r["http_seconds"] for r in requests]
    timing = {name: _samples((r.get(source) for r in responses), response_count, 1e9)
              for name, source in PROVIDER_TIMINGS.items()}
    timing.update(http_seconds=_samples(http, request_count),
                  approximate_http_file_mtime_seconds=_samples(mtime_http, len(mtime_http)),
                  observed_elapsed_seconds=elapsed_seconds)
    first = None
    if requests:
        first = {"http_seconds": http[0], **_seconds(requests[0]["response"] or {})}
    subsequent = requests[1:]
    subsequent_phases = [_seconds(r["response"] or {}) for r in subsequent]
    request_intervals = max(0, request_count - 1)
    performance = {
        "request_size_bytes": _percentiles((r["bytes"] for r in requests), request_count),
        "latency_percentiles_seconds": {
            "http": _percentiles(http, request_count),
            **{name: _percentiles((phase[name] for phase in phases), response_count) for name in PROVIDER_TIMINGS},
        },
        "first_request": first,
        "subsequent_requests": {
            "requests": len(subsequent),
            "http_seconds": _samples(http[1:], len(subsequent)),
            **{name: _samples((p[name] for p in subsequent_phases), len(subsequent)) for name in PROVIDER_TIMINGS},
        },
        "generation_throughput": {
            "provider": _throughput(zip(generated, (p["provider_generation_seconds"] for p in phases)), response_count),
            "http": _throughput((((r["response"] or {}).get("eval_count"), r["http_seconds"]) for r in requests),
                                request_count),
        },
        "adjacent_message_prefix": {
            "identical_leading_messages": _percentiles((n for n, _ in prefixes), request_intervals),
            "compact_utf8_bytes": _percentiles((n for _, n in prefixes), request_intervals),
            "at_most_one_shared_message": _samples((int(n <= 1) for n, _ in prefixes), request_intervals),
        },
        "history": {
            "prior_tool_replies_visible": _percentiles(retained_history, request_count),
            "prior_tool_replies_omitted": _samples(omitted_history, request_count),
            "requests_with_omitted_tool_replies": _samples((int(n > 0) for n in omitted_history), request_count),
        },
    }
    if local_policy:
        timing.update(local_exchange_seconds=_samples(local_exchange, len(local_exchange)),
                      legacy_policy_read_wait_seconds=_samples(local_legacy_wait, len(local_legacy_wait)))
    result = {"inference_requests": request_count, "inference_responses": response_count,
            "request_file_bytes": sum(r["bytes"] for r in requests) + local_request_bytes,
            "tokens": {"prompt": _samples(prompt, response_count), "generated": _samples(generated, response_count),
                       "prompt_cached": _samples(cached, response_count),
                       "prompt_reported_fresh": _samples((total - hit for total, hit in token_pairs), response_count),
                       "prompt_cache_fraction": {
                           "fraction": sum(hit for _, hit in token_pairs) / paired_total if paired_total else None,
                           "observations": len(token_pairs), "expected": response_count}},
            "timing": timing, "performance": performance}
    if local_policy:
        result["local_participant"] = {"turns": len(local_exchange), "responses": local_responses,
                                       "input_writes": dict(local_delivery),
                                       "turns_without_input_evidence": len(local_exchange) - local_delivery.total(),
                                       "completed_write_bytes": _samples(local_delivered_sizes, local_delivery["completed"])}
    return result


def _maybe_read(path):
    return assets.read(path) if path.is_file() else {}









_EXTERNAL_TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens")
_EXTERNAL_COST_FIELDS = ("maximum_cost_usd", "estimated_cost_usd", "confirmed_cost_usd")
_VERTEX_REPORTED_TOKENS = {
    "input_tokens", "cached_input_tokens", "candidate_tokens", "reasoning_tokens", "tool_use_prompt_tokens", "total_tokens",
}














def _usage_total(known, observations, expected):
    if isinstance(known, Decimal):
        known = format(known, "f")
    return {"total": known if observations == expected else None,
            "known_total": known, "observations": observations, "expected": expected}










def _gain(new, first):
    amount = new - first if new is not None and first is not None else None
    return {"dps": amount, "fraction": amount / first if amount is not None and first > 0 else None}


def _canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _feedback_action(call, event):
    name = call["name"]
    if name in _EDIT_TOOLS:
        if event is None:
            return "rejected_edit"
        return "edit_latest" if event["base_id"] == event["previous_draft_id"] else "branch"
    if name == "evaluate_build":
        if event["native_call"]:
            return "native_evaluation"
        return "cached_evaluation" if event["cached"] else "invalid_evaluation"
    if name in _SEARCH_TOOLS:
        return "search" if call["ok"] else "rejected_search"
    if name in _INSPECT_TOOLS:
        return "inspection" if call["ok"] else "rejected_inspection"
    if name == "submit_build":
        return "submission" if call["ok"] else "rejected_submission"
    return "other"


def _search_timeline(calls, events):
    """Measure realized designs and evaluation order within one room."""
    indexed = {event["action"]: event for event in events}
    designs, saved, layouts, signatures = {}, {}, {}, {}
    edits, evaluations, cycle = [], [], []
    regenerated_before = regenerated_after = 0
    for number, call in enumerate(calls, 1):
        event = indexed.get(number)
        category = _feedback_action(call, event)
        cycle.append(category)
        if category in ("edit_latest", "branch", "rejected_edit"):
            edit = {**event} if event is not None else {
                "action": number, "tool": call["name"], "arguments": call["arguments"],
                "ready": False, "fingerprint": None, "error": call["result"]["error"],
            }
            signature = _canonical((call["name"], call["arguments"]))
            edit.update(accepted=event is not None, category=category, same_call_as=signatures.get(signature))
            signatures.setdefault(signature, number)
            if event is not None:
                allocation_key = _canonical(event["allocation"])
                prior = layouts.get(allocation_key)
                edit["same_allocation_as_action"] = prior["action"] if prior else None
                edit["same_allocation_changed_readiness"] = bool(prior and prior["ready"] != edit["ready"])
                edit["same_allocation_changed_errors"] = bool(prior and prior["errors"] != edit["errors"])
                layouts[allocation_key] = edit
                saved[event["draft_id"]] = number
            if edit["ready"]:
                fingerprint = edit["fingerprint"]
                if not fingerprint:
                    raise ValueError(f"Ready draft lacks a fingerprint at action {number}")
                if fingerprint not in designs:
                    designs[fingerprint] = {"fingerprint": fingerprint, "first_created_action": number,
                                            "first_draft_id": edit["draft_id"], "regenerations": [],
                                            "first_evaluation": None}
                    edit["design_event"] = "first_created"
                else:
                    design = designs[fingerprint]
                    measured = design["first_evaluation"] is not None
                    edit["design_event"] = "regenerated_after_evaluation" if measured else "regenerated_before_evaluation"
                    design["regenerations"].append({"action": number, "draft_id": edit["draft_id"],
                                                    "after_first_evaluation": measured})
                    regenerated_after += measured
                    regenerated_before += not measured
                edit["first_created_action"] = designs[fingerprint]["first_created_action"]
            edits.append(edit)
        elif category.endswith("_evaluation"):
            evaluation = {**event, "category": category, "draft_saved_action": saved.get(event["draft_id"]),
                          "public_result": call["result"]}
            if fingerprint := event["fingerprint"]:
                design = designs.get(fingerprint)
                if design is None:
                    raise ValueError(f"Evaluation refers to an unknown design at action {number}")
                evaluation["first_created_action"] = design["first_created_action"]
                if event["native_call"]:
                    if design["first_evaluation"] is not None:
                        raise ValueError(f"Design has more than one native evaluation at action {number}")
                    design["first_evaluation"] = {"action": number, "draft_id": event["draft_id"],
                                                  "candidate_id": event["candidate_id"],
                                                  "draft_saved_action": evaluation["draft_saved_action"],
                                                  "action_gap": number - design["first_created_action"]}
            evaluations.append(evaluation)

    native = [e for e in evaluations if e["native_call"]]
    periods = []
    for i, start in enumerate(native):
        following = native[i+1] if i+1 < len(native) else None
        end = following["action"] if following else len(calls)
        start_action = start["action"]
        new_actions = [d["first_created_action"] for d in designs.values()
                       if start_action < d["first_created_action"] <= end]
        counts = dict(Counter(cycle[start_action:end]))
        if following is not None:
            origin = ("created_after_prior_evaluation" if following["first_created_action"] > start_action
                      else "previously_created_design")
        else:
            origin = "ended_with_new_design" if new_actions else "ended_without_new_design"
        periods.append({"evaluation_action": start_action, "candidate_id": start["candidate_id"],
                        "through_action": end, "action_counts": counts,
                        "new_design_actions": new_actions, "next_evaluation_origin": origin,
                        "next_native_evaluation": following,
                        "cached_evaluation_actions": [e["action"] for e in evaluations if e["cached"]
                                                      and start_action < e["action"] <= end]})

    first_appearances = [d["first_created_action"] for d in designs.values()]
    return {
        "metrics": {"actions": len(calls), "edit_requests": len(edits),
                    "accepted_edits": sum(e["accepted"] for e in edits),
                    "ready_drafts": sum(e["ready"] for e in edits), "distinct_designs": len(designs),
                    "distinct_native_evaluations": len(native),
                    "regenerated_before_evaluation": regenerated_before,
                    "regenerated_after_evaluation": regenerated_after,
                    "unevaluated_designs": len(designs) - len(native),
                    "actions_after_last_new_design": len(calls) - first_appearances[-1] if first_appearances else None,
                    "repeated_edit_requests": sum(e["same_call_as"] is not None for e in edits)},
        "discovery_curve": [{"action": a, "distinct_designs": n} for n, a in enumerate(first_appearances, 1)],
        "designs": list(designs.values()),
        "edits": edits, "evaluations": evaluations, "feedback_periods": periods,
    }




def _public_demo_search(calls, opening, grades):
    """Use the draft evidence published by the synthetic host."""
    stateful = opening.get("interface") in assets.STATEFUL_ROUTES
    initial = ((opening.get("state") or {}).get("draft") or {}) if stateful else {
        "draft_id": opening.get("draft_id"), "ready": False,
    }
    if initial.get("draft_id") != "d0" or initial.get("ready") is not False:
        raise ValueError("Synthetic opening lacks the expected unready d0")
    drafts, evaluated = {"d0": initial}, {}
    edits, evaluations = [], []
    for call in calls:
        name, result = call["name"], call["result"]
        action = call["budget"]["actions_used"]
        if name in _EDIT_TOOLS and call["ok"]:
            draft = result.get("draft_id")
            base = result.get("base_id", call["arguments"].get("base_id", "d0"))
            latest = next(reversed(drafts))
            if (draft != f"d{len(drafts)}" or base not in drafts or type(result.get("ready")) is not bool
                    or (stateful and (result.get("edit") or {}).get("previous_latest_id") != latest)):
                raise ValueError(f"Inconsistent public edit at action {action}")
            matched = result.get("matched_candidate_id")
            if matched is not None and (not result["ready"] or matched not in evaluated):
                raise ValueError(f"Unknown public candidate match at action {action}")
            saved = {**result, "action": action, "tool": name, "accepted": True, "base_id": base,
                     "category": "edit_latest" if base == latest else "branch",
                     "fingerprint": result.get("fingerprint", evaluated.get(matched))}
            drafts[draft] = saved
            edits.append(saved)
        elif name in _EDIT_TOOLS:
            edits.append({"action": action, "tool": name, "accepted": False, "ready": False,
                          "error": result["error"], "category": "rejected_edit"})
        elif name == "evaluate_build" and not call["ok"]:
            arguments = call["arguments"]
            evaluations.append({"action": action, "draft_id": arguments.get("draft_id") if isinstance(arguments, dict) else None,
                                "candidate_id": None, "native_call": False, "cached": False,
                                "status": "tool_error", "error": result["error"]})
        elif name in ("get_draft", "evaluate_build") and call["ok"]:
            draft = call["arguments"].get("draft_id")
            if draft not in drafts:
                raise ValueError(f"Unknown public draft at action {action}")
            saved = drafts[draft]
            native, cached = result.get("native_call", False), result.get("cached", False)
            if "fingerprint" in result or native or cached:
                fallback = grades.get(result.get("candidate_id"), {}).get("fingerprint")
                fingerprint = result.get("fingerprint", fallback if fallback is not None else saved.get("fingerprint"))
                if (result.get("draft_id", draft) != draft
                        or (saved["ready"] and fingerprint is not None and (not isinstance(fingerprint, str)
                                                                         or not re.fullmatch(r"[a-f0-9]{64}", fingerprint)))
                        or (not saved["ready"] and (fingerprint is not None or native or cached))
                        or saved.get("fingerprint") not in (None, fingerprint)):
                    raise ValueError(f"Inconsistent public draft fingerprint at action {action}")
                if saved["ready"]:
                    saved["fingerprint"] = fingerprint
            elif name == "get_draft" and (matched := result.get("matched_candidate_id")) is not None:
                fingerprint = evaluated.get(matched)
                if (result.get("draft_id") != draft or not saved["ready"] or matched not in evaluated
                        or saved.get("fingerprint") not in (None, fingerprint)):
                    raise ValueError(f"Inconsistent public candidate match at action {action}")
                saved["fingerprint"] = fingerprint
            if name == "evaluate_build":
                cid = result.get("candidate_id")
                if native:
                    observed = saved["fingerprint"]
                    if (cached or cid in evaluated or (observed is not None and observed in evaluated.values())
                            or grades.get(cid, {}).get("fingerprint") not in (None, observed)):
                        raise ValueError(f"Inconsistent public native candidate at action {action}")
                    evaluated[cid] = saved["fingerprint"]
                if cached and (cid not in evaluated or evaluated[cid] != saved["fingerprint"]):
                    raise ValueError(f"Inconsistent public cached candidate at action {action}")
                evaluations.append({"action": action, "draft_id": draft, "candidate_id": cid,
                                    "native_call": native, "cached": cached, "status": result.get("status")})
    ready = [edit for edit in edits if edit["ready"]]
    designs = {}
    for edit in ready:
        if fingerprint := edit["fingerprint"]:
            designs.setdefault(fingerprint, []).append(edit["draft_id"])
    unknown = sum(edit["fingerprint"] is None for edit in ready)
    return {"draft_evidence": "sealed-public-observations", "edits": edits, "evaluations": evaluations,
            "designs": [{"fingerprint": fp, "draft_ids": ids} for fp, ids in designs.items()],
            "metrics": {"first_ready_action": ready[0]["action"] if ready else None, "ready_drafts": len(ready),
                        "distinct_designs": None if unknown else len(designs),
                        "distinct_designs_lower_bound": max(len(designs), int(bool(ready))),
                        "ready_drafts_without_fingerprint": unknown,
                        "distinct_native_evaluations": len(evaluated)}}


def _constraint_progress(opening, calls, grades, natives, diagnostics, evaluations, *, saved_edits=None):
    """Compare only measured candidates, with optional draft lineage for detailed reports."""
    from .arena_core.constraints import candidate_constraints, compare_constraints

    diagnosed_candidates = {item["candidate_id"]: item for item in diagnostics}
    snapshots, transitions = [], []
    for evaluation in evaluations:
        if not evaluation["native_call"]:
            continue
        cid = evaluation["candidate_id"]
        native = natives[cid]
        public = calls[evaluation["action"]-1]["result"]
        snapshot = candidate_constraints(opening["case"], grades[cid], native, public.get("floors"),
                                         diagnosed=diagnosed_candidates[cid])
        snapshot.update(candidate_id=cid, action=evaluation["action"])
        if saved_edits is not None:
            edited = saved_edits[evaluation["draft_id"]]
            snapshot.update(points_used=edited.get("points_used"), points_remaining=edited.get("points_remaining"))
        if snapshots:
            previous = snapshots[-1]
            transitions.append({"from": previous["candidate_id"], "to": cid,
                                **compare_constraints(previous, snapshot)})
        snapshots.append(snapshot)
    return {"constraint_snapshots": snapshots, "constraint_transitions": transitions}


def _search_details(opening, calls, grades, natives, diagnostics, seal, observations, *, events=None):
    if events is None:
        out = _public_demo_search(calls, opening, grades)
    else:
        out = _search_timeline(calls, events)
    out["observations"] = observations
    saved_edits = {edit["draft_id"]: edit for edit in out["edits"] if edit["accepted"]}
    out.update(_constraint_progress(opening, calls, grades, natives, diagnostics, out["evaluations"],
                                    saved_edits=saved_edits))
    path = {"version": opening["version"], "track": opening["case"], "interface": opening.get("interface", "classic"),
            "kit_sha256": seal.get("kit_sha256"), "assets": seal.get("assets"),
            "actions": [(c["name"], c["arguments"]) for c in calls]}
    out["action_path_sha256"] = sha256(_canonical(path).encode()).hexdigest()
    return out




def _scripted_metrics(room, measured):
    fields = request_metrics(())
    native_times = [_maybe_read(room / cid / "pob-timing.json").get("wall_seconds_including_initialization")
                    for cid in measured]
    fields["timing"]["pob_seconds"] = _samples(native_times, len(measured))
    fields["performance"]["latency_percentiles_seconds"]["pob"] = _percentiles(native_times, len(measured))
    return {"model": None, "model_configuration": {"provider": "scripted"}, "model_digest_source": None,
            "seed": None, "prompt_layout": "scripted", "request_provenance": {"status": "no_connector_trace"}, **fields}


def episode_metrics(room, trace, *, kit=None, assets_dir=None, demo=False, verify_requests=False, replay_receipt=None,
                    constraint_progress=False):
    if trace is not None or kit is not None or assets_dir is not None or not demo or verify_requests:
        raise ValueError("This build reports trace-free synthetic rooms only")
    detailed = True
    room = room.resolve()
    failure = _maybe_read(room / "arena-failure.json")
    if failure.get("outcome") == "infrastructure_error":
        raise ValueError(f"Arena infrastructure error has no reportable score: {room}")
    engine_error = failure.get("outcome") == "engine_error"
    if (detailed or replay_receipt is not None) and engine_error:
        raise ValueError(f"Search details and replay receipts require a sealed room: {room}")
    content = {}
    if engine_error:
        rows = [json.loads(line) for line in (room / "calls.jsonl").read_bytes().splitlines()]
        opening = rows[0]["data"]
        summary = assets.read(room / "summary.json")
        if summary["status"] != "system_error" or failure.get("comparable_score") is not None:
            raise ValueError(f"Host failure receipt disagrees with the room: {room}")
        measured = [row["data"]["result"]["candidate_id"] for row in rows if row["event"] == "tool"
                    and row["data"]["result"].get("native_call")]
        stop = "engine_error"
    else:
        opening, summary, _, measured, rows = room_events(room, content=content)
        seal = assets.read(room / "arena-seal.json")
        g1 = assets.g1_enabled(opening["version"])
        stop = terminal_transport(room, summary) if g1 else seal["transport_stop"]

    def candidate_file(cid, name):
        key = f"{cid}/{name}"
        content[key] = (room / key).read_bytes()
        return json.loads(content[key])

    grades = {cid: candidate_file(cid, "grade.json") for cid in measured}
    natives = {cid: candidate_file(cid, "native.json") for cid in measured}
    calls = [row["data"] for row in rows if row["event"] == "tool"]
    if not engine_error:
        hashes = room_hashes(room, measured, g1=g1, content=content, opening=opening)
        if seal.get("objective") != session_objective(opening):
            raise ValueError("Room objective differs from its seal")
        if opening["version"].startswith(assets.PUBLIC_SUITE + "-"):
            identity = assets.suite_identity(opening["case"])
            if (opening["version"] != identity["version"] or session_objective(opening) != BEST_ELIGIBLE
                    or seal.get("kit_sha256") is not None or seal.get("assets") is not None):
                raise ValueError("Unexpected synthetic suite identity or objective")
            verify_room_seal(seal, identity, opening["case"], hashes, stop)
        else:
            raise ValueError("Only synthetic suite rooms are supported")
        gaps = validate_room_candidates(calls, summary, grades, natives, g1=g1, hashes=hashes)
    explore = _exploration(calls, grades)
    incomplete_dps = any(item["status"] == "pass" and item["eligible_dps"] is None
                         for item in explore["evaluation_timeline"])
    if not incomplete_dps and explore["best_eligible_dps"] != summary["best_observed_eligible_dps"]:
        raise ValueError(f"Room ledger disagrees with its reported best eligible DPS: {room}")
    official = ({"outcome": "engine_error", "candidate_id": None, "comparable_score": None,
                 "submitted_eligible_dps": None, "budget": summary["budget"]} if engine_error
                else verdict(summary, grades, stop))
    selected = official["submitted_eligible_dps"]
    selected_grade = grades.get(official["candidate_id"], {})
    first = (explore["first_eligible"] or {}).get("eligible_dps")
    best = explore["best_eligible_dps"]
    observations = [] if detailed else None
    research_turns = None
    trace_data = _scripted_metrics(room, measured)
    validation = _validation_counts(opening["case"], grades, natives)
    progress = _ledger_progress(calls, validation["rule_violations_by_candidate"])
    result = {"room": str(room), "trace": str(trace) if trace is not None else None,
            "track": opening["case"], "version": opening["version"],
            "interface": opening.get("interface", "classic"),
            **official, **explore, **validation, **progress, **trace_data,
            "termination_reason": stop, "valid_final_submission": official["outcome"] == "valid_submission",
            "submitted_raw_dps": selected_grade.get("raw_dps"),
            "first_to_final": _gain(selected, first), "first_to_best": _gain(best, first),
            "selection_loss_dps": best - selected if best is not None and selected is not None else None,
            "official_score_opportunity_loss_dps": (
                best - official["comparable_score"]
                if best is not None and official["comparable_score"] is not None else None
            )}
    if engine_error:
        result["candidate_evidence"] = {"level": "unsealed_engine_error", "native_measurements_this_report": 0}
    else:
        result["candidate_evidence"] = {"level": "same_room_consistency", "missing": gaps,
                                        "native_measurements_this_report": 0,
                                        "xml_sha256": {cid: hashes[f"{cid}/candidate.xml"] for cid in measured}}
        if objective := session_objective(opening):
            result["model_configuration"]["objective"] = objective
            result["candidate_evidence"]["worker_remaining_seconds"] = _worker_margins(measured, content)
        if replay_receipt is not None:
            receipt_bytes = Path(replay_receipt).read_bytes()
            receipt = json.loads(receipt_bytes)
            verify_replay_receipt(receipt, seal, opening, summary, grades, hashes, stop,
                                  progress=progress)
            result["candidate_evidence"].update(level="archived_independent_replay",
                                                replay_receipt_sha256=sha256(receipt_bytes).hexdigest())
    if constraint_progress:
        result.update(_constraint_progress(opening, calls, grades, natives, result["candidate_diagnostics"],
                                           explore["evaluation_timeline"]))
    if detailed:
        events = None
        result["search_details"] = _search_details(opening, calls, grades, natives, result["candidate_diagnostics"],
                                                    seal, observations, events=events)
    result["research"] = _research_metrics(calls, explore, official, result.get("search_details"),
                                           research_turns, opening=opening, grades=grades)
    if demo:
        eligible = explore["first_eligible"]
        result["first_eligible_elapsed_seconds"] = (
            observations[eligible["action"] - 1].get("action_end_elapsed_seconds") if eligible and observations else None)
        result["evaluation_checkpoints"] = [
            {"ticket": entry["ticket"], "best_eligible_dps": entry["best_eligible_dps"]}
            for entry in explore["evaluation_timeline"] if entry["ticket"] in (1, 3, 6, 9, 12)
        ]
    return result


def _checkpoint_prefix(windows, second):
    """Return the exact prefix only when completion bounds settle it."""
    confirmed = 0
    possible = len(windows)
    for index, (earliest, latest) in enumerate(windows):
        if latest is not None and latest <= second:
            confirmed = index + 1
        if earliest > second:
            possible = index
            break
    return confirmed if confirmed == possible else None


def _research_turns(turns, action_count):
    # Use observed response and action completion times. Throughput, summed HTTP
    # durations and file mtimes cannot place a result on the episode clock.
    fields = ("input", "generated", "cached_input")
    totals, observed = Counter(), Counter()
    requests = 0
    action_evidence = {}
    action_windows, token_windows = [(0, None)] * action_count, []
    token_prefix = [dict.fromkeys(fields, _usage_total(0, 0, 0))]
    elapsed = 0
    for turn in turns or ():
        response, finished = (turn.get(key) for key in ("elapsed_seconds", "action_end_elapsed_seconds"))
        prior = elapsed
        for value in (response, finished):
            if value is not None:
                if not _observed(value) or value < elapsed:
                    raise ValueError("Research trace has invalid or nonchronological elapsed time")
                elapsed = value
        if turn.get("token_request") is not False:
            requests += 1
            values = turn.get("tokens") or {}
            for field in fields:
                value = values.get(field)
                if value is not None:
                    if _token_count(value) is None:
                        raise ValueError(f"Invalid archived {field} token count")
                    totals[field] += value
                    observed[field] += 1
            token_windows.append((response, response) if response is not None else (prior, finished))
            token_prefix.append({field: _usage_total(totals[field] if observed[field] else None,
                                                     observed[field], requests) for field in fields})
        action = turn.get("action")
        if action is not None:
            if action != len(action_evidence) + 1 or action > action_count:
                raise ValueError("Research trace action sequence differs from the room")
            lower = response if response is not None else prior
            action_windows[action - 1] = (finished, finished) if finished is not None else (lower, None)
            action_evidence[action] = {"elapsed_seconds": finished, "tokens": token_prefix[-1]}
    # No trace can also mean a scripted room. In that case model metering is
    # unavailable unless the caller supplied trace records of non-model turns.
    return action_evidence, action_windows, token_windows, token_prefix, elapsed


def _research_fingerprint(result, grades):
    return result.get("fingerprint") or grades.get(result.get("candidate_id"), {}).get("fingerprint")


def _research_ready(calls, opening, search_details, grades):
    initial = ((opening or {}).get("state") or {}).get("draft") or {}
    edits = {edit["action"]: edit for edit in (search_details or {}).get("edits", []) if edit["accepted"]}
    fingerprints, readiness = {}, {}
    for call in calls:
        if not call["ok"] or call["name"] not in (*_EDIT_TOOLS, "get_draft", "evaluate_build"):
            continue
        result = call["result"]
        draft = result.get("draft_id", call["arguments"].get("draft_id"))
        if draft is None:
            continue
        if type(result.get("ready")) is bool:
            readiness[draft] = result["ready"]
        elif call["name"] == "evaluate_build" and result.get("status") == "invalid":
            readiness[draft] = False
        elif result.get("native_call") or result.get("cached"):
            readiness[draft] = True
        if fingerprint := _research_fingerprint(result, grades):
            fingerprints[draft] = fingerprint
    initial_ready = initial.get("ready", readiness.get("d0"))
    ready = [(0, initial.get("fingerprint") or fingerprints.get("d0"))] if initial_ready is True else []
    incomplete = [0] if type(initial_ready) is not bool else []
    for index, call in enumerate(calls, 1):
        if not call["ok"] or call["name"] not in _EDIT_TOOLS:
            continue
        edit = edits.get(index, call["result"])
        draft = edit.get("draft_id")
        status = edit.get("ready", readiness.get(draft))
        if status is True:
            ready.append((index, edit.get("fingerprint") or fingerprints.get(draft)))
        elif status is None:
            incomplete.append(index)
    return ready, incomplete


def _research_metrics(calls, exploration, official, search_details, turns=None, *, opening=None, terminal_elapsed=None,
                      grades=None):
    """Derive measurements and observability from validated room and trace evidence."""
    from .arena import BUDGET

    budget = official["budget"]
    timeline, first = exploration["evaluation_timeline"], exploration["first_eligible"]
    selected = official["submitted_eligible_dps"]
    grades = grades if grades is not None else {}
    evidence, action_windows, token_windows, tokens, latest = _research_turns(turns, len(calls))
    ready, incomplete = _research_ready(calls, opening, search_details, grades)
    native = [row for row in timeline if row["native_call"]]
    valid = [row for row in native if row["status"] == "pass"]
    quality_values = {candidate["eligible_dps"] for candidate in valid}
    unknown_quality = None in quality_values
    known_quality = quality_values - {None}
    known_best = max(known_quality, default=None)
    best = None if unknown_quality else known_best
    direct = official["outcome"] == "valid_submission"
    after = [row for row in native if first and row["action"] > first["action"]]
    gave_feedback = bool(after) if first else None
    high_count = sum(candidate["eligible_dps"] == best for candidate in valid) if not unknown_quality else None
    fingerprints = {_research_fingerprint(calls[row["action"] - 1]["result"], grades) for row in valid}
    known_designs = len(fingerprints - {None})
    multiple = True if known_designs > 1 else None if len(valid) > 1 and None in fingerprints else False

    def at_action(index):
        return {"action": index, "evaluation_tickets": calls[index-1]["budget"]["evaluations_used"] if index else 0,
                **evidence.get(index, {"elapsed_seconds": 0 if index == 0 else None,
                                       "tokens": tokens[0] if index == 0 and turns is not None else None})}

    first_ready = min((index for index, _ in ready), default=None)
    if native and (first_ready is None or native[0]["action"] < first_ready):
        first_ready = native[0]["action"]
    discovery = {"evaluation_ready_reached": True if first_ready is not None else None if incomplete else False,
                 "first_ready_observation": at_action(first_ready) if first_ready is not None else None,
                 "first_native_reached": bool(native),
                 "first_native": {**native[0], **at_action(native[0]["action"])} if native else None,
                 "first_eligible_found": first is not None,
                 "first_eligible": {**first, **at_action(first["action"])} if first else None,
                 "direct_valid_submission": direct}

    first_dps = first["eligible_dps"] if first else None
    gain = _gain(best, first_dps)
    improved = None
    if gave_feedback and first_dps is not None:
        rival_scores = {row["eligible_dps"] for row in after if row["status"] == "pass"}
        if any(value > first_dps for value in rival_scores - {None}):
            improved = True
        elif None not in rival_scores:
            improved = False
    improvement = {"gain": gain, "observed": gave_feedback,
                   "improved": improved,
                   "remaining_at_first_eligible": None, "after_first_eligible": None}
    if first:
        index = first["action"]
        remaining = {"actions": BUDGET["actions"] - index, "evaluation_tickets": BUDGET["evaluation_tickets"] - first["ticket"]}
        prior = {fingerprint for action, fingerprint in ready if action <= index and fingerprint is not None}
        following = {fingerprint for action, fingerprint in ready if action > index and fingerprint is not None}
        uncertain_before = sum(action <= index for action in incomplete) + sum(action <= index and fp is None for action, fp in ready)
        uncertain_after = any(action > index for action in incomplete) or any(action > index and fp is None for action, fp in ready)
        new_designs = len(following - prior)
        tools = Counter(call["name"] for call in calls[index:])
        spent = {"actions": budget["actions_used"] - index,
                 "evaluation_tickets": budget["evaluations_used"] - first["ticket"],
                 "search_actions": sum(tools[name] for name in _SEARCH_TOOLS),
                 "edit_requests": sum(tools[name] for name in _EDIT_TOOLS),
                 "unique_ready_designs": None if uncertain_after or (new_designs and uncertain_before) else new_designs,
                 "unique_ready_designs_lower_bound": max(new_designs - uncertain_before, 0),
                 "native_evaluations": len(after), "additional_valid_candidates": sum(row["status"] == "pass" for row in after)}
        improvement.update(remaining_at_first_eligible=remaining, after_first_eligible=spent)

    loss = best - selected if best is not None and selected is not None else None
    public_scores = {row["candidate_id"]: score for row in timeline if row["status"] == "pass"
                     and (score := calls[row["action"] - 1]["result"].get("eligible_dps")) is not None}
    if len(set(public_scores.values())) > 1:
        quality_opportunity = True
    else:
        quality_opportunity = None if len(valid) > 1 and len(public_scores) < len(valid) else False
    selection = {"best_eligible_dps": best, "best_eligible_dps_lower_bound": known_best, "submitted_eligible_dps": selected,
                 "loss": {"dps": loss, "fraction": loss / best if loss is not None else None},
                 "selected_highest_valid": selected == best if direct and best is not None and selected is not None else None,
                 "eligible_candidates": len(valid), "multiple_valid_designs": multiple,
                 "distinct_dps_opportunity": quality_opportunity, "eligible_scores_in_public_feedback": len(public_scores),
                 "best_dps_tied": high_count > 1 if valid and high_count is not None else None,
                 "top_candidate_count": high_count, "outcome": official["outcome"],
                 "eligible_found_without_valid_submission": first is not None and not direct}

    evaluated = {point["action"]: point for point in timeline}
    state = {"action": 0, "evaluation_tickets": 0, "native_evaluations": 0, "duplicate_evaluations": 0,
             "eligible_found": False, "best_eligible_dps": None, "best_eligible_dps_lower_bound": None}
    snapshots = [state.copy()]
    incomplete_quality = False
    for index in range(1, len(calls) + 1):
        state["action"] = index
        state["duplicate_evaluations"] += calls[index - 1]["result"].get("cached") is True
        if point := evaluated.get(index):
            state["evaluation_tickets"] = point["ticket"]
            if point["status"] == "pass":
                state["eligible_found"] = True
                score = point["eligible_dps"]
                if score is None:
                    incomplete_quality = True
                elif state["best_eligible_dps_lower_bound"] is None or score > state["best_eligible_dps_lower_bound"]:
                    state["best_eligible_dps_lower_bound"] = score
                state["best_eligible_dps"] = None if incomplete_quality else state["best_eligible_dps_lower_bound"]
            state["native_evaluations"] += point["native_call"]
        snapshots.append(state.copy())

    def checkpoint(point, index, *, reached, token_usage=None):
        return {"point": point, "reached": reached,
                **(snapshots[index] if index is not None else dict.fromkeys(state)), "tokens": token_usage}

    def action_checkpoint(point, index):
        return checkpoint(point, index, reached=index is not None, token_usage=evidence.get(index, {}).get("tokens"))

    tickets = {row["ticket"]: row["action"] for row in timeline}
    closed_by_action = bool(calls and (len(calls) == BUDGET["actions"] or
                                     (calls[-1]["name"] == "submit_build" and calls[-1]["ok"])))
    if terminal_elapsed is None and closed_by_action:
        terminal_elapsed = evidence.get(len(calls), {}).get("elapsed_seconds")
    if terminal_elapsed is not None and (not _observed(terminal_elapsed) or terminal_elapsed < latest):
        raise ValueError("Terminal elapsed time precedes observed room activity")
    if terminal_elapsed is not None:
        # Even an action with no individual stamp has completed by the terminal.
        action_windows = [(start, end if end is not None else terminal_elapsed) for start, end in action_windows]
        token_windows = [(start, end if end is not None else terminal_elapsed) for start, end in token_windows]
    observed_through = terminal_elapsed if terminal_elapsed is not None else latest
    checkpoints = {"evaluation_tickets": [action_checkpoint(ticket, tickets.get(ticket)) for ticket in (1, 3, 6, 9, 12)],
                   "actions": [action_checkpoint(action, action if action <= len(calls) else None)
                               for action in (10, 30, 60, 90, 120)],
                   "elapsed_seconds": []}
    for second in (60, 180, 300, 600, BUDGET["seconds"]):
        reached = True if observed_through >= second else False if terminal_elapsed is not None else None
        index = _checkpoint_prefix(action_windows, second) if reached else None
        request_index = _checkpoint_prefix(token_windows, second) if reached and turns is not None else None
        checkpoints["elapsed_seconds"].append(checkpoint(second, index, reached=reached,
                                                        token_usage=tokens[request_index] if request_index is not None else None))
    return {"discovery": discovery, "improvement": improvement, "selection": selection, "checkpoints": checkpoints}






def _worker_margins(measured, content):
    # Use only bytes from the original validated room, never the replay's clock.
    return {cid: json.loads(content[f"{cid}/pob-timing.json"])[BEST_ELIGIBLE]["remaining_seconds"]
            for cid in measured}


# Only verdict-level readback gaps can leave a competing Templar measurement unknown.
# The judge already omits non-contending totem modes from the candidate's reasons.
_REQUIRED_NATIVE_GAPS = frozenset({
    "missing_native_dps", "missing_native_defense", "missing_native_resource_state",
    "missing_native_attribute_Str", "missing_native_attribute_Dex", "missing_native_attribute_Int",
})


def _session_best(episode):
    """Select from the validated native ticket sequence. Never issue a submission."""
    budget = episode["budget"]
    native = [row for row in episode["evaluation_timeline"] if row["native_call"] is True]
    if (len(native) != budget["native_evaluations"]
            or len({row["candidate_id"] for row in native}) != len(native)
            or any(row["cached"] or row["status"] not in ("pass", "fail", "inconclusive") for row in native)):
        return {"reason": "incomplete_native_evidence"}
    # A completed domain verdict can have unresolved constraints. Require its
    # recorded reasons, and never award any DPS from a non-passing measurement.
    unresolved = {d["candidate_id"]: {_error_kind(reason) for reason in d["unresolved_reasons"]}
                  for d in episode.get("candidate_diagnostics", ())
                  if d["status"] == "inconclusive" and d["unresolved_reasons"]}
    if any((r["status"] == "inconclusive" and r["candidate_id"] not in unresolved)
           or (r["status"] != "pass" and r["eligible_dps"] is not None) for r in native):
        return {"reason": "incomplete_native_evidence"}
    eligible = [row for row in native if row["status"] == "pass"]
    for row in eligible:
        dps = row["eligible_dps"]
        if not _observed(dps) or dps <= 0:
            return {"reason": "invalid_eligible_dps"}
    # G1 includes calls admitted on time even when they return late.
    if episode["best_measured_eligible_dps"] != max((row["eligible_dps"] for row in eligible), default=None):
        return {"reason": "best_measurement_mismatch"}
    missing = {row["candidate_id"] for row in native if row["status"] == "inconclusive"
               and unresolved[row["candidate_id"]] & _REQUIRED_NATIVE_GAPS}
    margins = episode.get("candidate_evidence", {}).get("worker_remaining_seconds")
    if episode.get("model_configuration", {}).get("objective") == BEST_ELIGIBLE:
        if (not isinstance(margins, dict) or margins.keys() != {row["candidate_id"] for row in native}
                or any(type(m) not in (float, int) or not isfinite(m) for m in margins.values())):
            return {"reason": "incomplete_worker_clock"}
        eligible = [row for row in eligible if margins[row["candidate_id"]] > 0]
        missing = {cid for cid in missing if margins[cid] > 0}
    elif eligible and eligible[-1]["action"] == budget["actions_used"]:
        # Older archives can prove timely completion only by a later admission.
        prior = max(eligible[:-1], key=lambda row: row["eligible_dps"], default=None)
        return {"reason": "completion_before_deadline_unverified",
                "lower_bound_dps": prior["eligible_dps"] if prior else 0}
    # max retains the earliest native ticket on a tie.
    best = max(eligible, key=lambda row: row["eligible_dps"], default=None)
    if missing:
        result = {"reason": "incomplete_native_evidence"}
        if best:
            result["lower_bound_dps"] = best["eligible_dps"]
        return result
    return {"status": "scored", "reason": "eligible" if best else "no_eligible",
            "score": best["eligible_dps"] if best else 0, "candidate_id": best and best["candidate_id"],
            "winning_ticket": best and best["ticket"], "winning_action": best and best["action"],
            "first_eligible": episode["first_eligible"] if eligible else None, "eligible_candidates": len(eligible)}




