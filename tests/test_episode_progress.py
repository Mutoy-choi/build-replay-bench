"""Ledger-only progress does not depend on a model transcript or final score."""

import pytest

from poe1bench import metrics


def call(name, result=None, *, ok=True, arguments=None):
    return {"name": name, "arguments": arguments or {}, "result": result or {}, "ok": ok}


def test_stage_milestones_and_repeated_failure_reasons():
    refused = call("<malformed>", ok=False, arguments={"problem": "json_decode_failed"})
    accepted_read = call("unknown_tool", ok=False)
    draft = call("plan_build", {"draft_id": "d1", "ready": False})
    ready = call("edit_build", {"draft_id": "d2", "ready": True})
    failed = call("evaluate_build", {"native_call": True, "status": "fail"})
    eligible = call("evaluate_build", {"native_call": True, "status": "pass"})
    calls = []
    assert metrics._ledger_progress(calls, {})["stage"] == 0
    calls.extend([refused, refused])
    assert metrics._ledger_progress(calls, {}) == {
        "stage": 0, "distinct_calls": 0, "refusal_reasons": {"json_decode_failed": 2}, "failed_rules": {},
    }
    for expected, event in enumerate((accepted_read, draft, ready, failed, eligible), 1):
        calls.append(event)
        report = metrics._ledger_progress(calls, {"requires_Dex": 1} if expected >= 4 else {})
        assert report["stage"] == expected
        assert report["refusal_reasons"] == {"json_decode_failed": 2}
        assert report["failed_rules"] == ({"requires_Dex": 1} if expected >= 4 else {})


@pytest.mark.parametrize("name", ["plan_build", "plan_exact_tree", "edit_build", "extend_build", "set_supports"])
def test_any_saved_edit_reaches_stage_two(name):
    assert metrics._ledger_progress([call(name, {"draft_id": "d1", "ready": False})], {})["stage"] == 2


def test_no_draft_or_engine_measurement_invented():
    calls = [
        call("observe_task"), call("get_draft", {"draft_id": "d0", "ready": False}),
        call("edit_build", {"draft_id": "d1", "ready": True}, ok=False),
        call("plan_build", {"draft_id": "d0", "ready": False}),
        call("evaluate_build", {"status": "invalid"}),
        call("evaluate_build", {"cached": True, "status": "pass"}),
    ]
    assert metrics._ledger_progress(calls, {})["stage"] == 1
    assert metrics._ledger_progress([call("evaluate_build", {"native_call": True, "status": "inconclusive"})],
                                    {})["stage"] == 4


def test_unrecognized_refusal_code_is_not_participant_text_in_summary():
    calls = [call("<malformed>", ok=False, arguments={"problem": "arbitrary text"}),
             call("<malformed>", ok=False, arguments={"problem": []}),
             call("<malformed>", ok=False, arguments={"problem": "several_actions"})]
    assert metrics._ledger_progress(calls, {}) == {
        "stage": 0, "distinct_calls": 0, "refusal_reasons": {"several_actions": 1, "unknown": 2}, "failed_rules": {},
    }


def test_failed_rules_count_distinct_native_candidates_excluding_unknowns():
    grades = {
        "c1": {"status": "fail", "errors": ["requires_Dex", "requires_Dex"]},
        "c2": {"status": "fail", "errors": ["requires_Dex", "requires_Str"]},
        "c3": {"status": "inconclusive", "errors": ["unmeasured"]},
    }
    natives = {cid: {} for cid in grades}
    diagnostic = metrics._validation_counts("ranger", grades, natives)
    calls = [call("evaluate_build", {"native_call": True, "status": "fail"}),
             call("evaluate_build", {"cached": True, "status": "fail"})]
    progress = metrics._ledger_progress(calls, diagnostic["rule_violations_by_candidate"])
    assert progress["failed_rules"] == {"requires_Dex": 2, "requires_Str": 1}


def test_repeating_one_call_is_visible():
    loop = [call("plan_build", {"draft_id": "d1", "ready": False}, arguments={"goals": [1], "supports": []})] * 120
    assert metrics._ledger_progress(loop, {})["distinct_calls"] == 1
