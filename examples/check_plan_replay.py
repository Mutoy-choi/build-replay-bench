"""Diagnostic fixed-call replay from v0.5 zero-score Ranger traces into the current version.
Not a new model run or an estimate of how a model would adapt to changed replies.
"""

import argparse
from collections import Counter
import json
import os
from pathlib import Path

from poe1bench import arena_core
from poe1bench.arena_core import assets, worker

BUILDERS = {"plan_build", "plan_exact_tree", "edit_build"}


def replay(env, path, remap=False):
    """Replay host records, never sending prompts or fetching model outputs."""
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    start = records[0]["data"]
    assert records[0]["event"] == "start" and start["case"] == "ranger"
    assert start["version"] == "poe1-synthetic-3.30-v0.5-ranger-g1"
    assert start["interface"] == "routes-v9-replies"
    calls = [row["data"] for row in records if row["event"] == "tool"]
    assert len(calls) == 120
    assert not any(r["result"].get("native_call") for r in calls)
    old_known = {"d0"}
    mapping = {"d0": "d0"}
    old_ready = set()
    ready = set()
    reference_drift = 0
    unmapped_refs = 0
    changed_refs = 0
    draft_id_changes = 0
    newly_saved = 0
    native = 0
    rejected_targets = 0
    blockers = Counter()
    outcomes = Counter()
    for call in calls:
        name = call["name"]
        args = dict(call["arguments"])
        for key in ("base_id", "draft_id"):
            if key not in args:
                continue
            old = args[key]
            if old not in old_known:
                if old in env.drafts:
                    reference_drift += 1
                    if remap:
                        args[key] = "unallocated-original-draft"
                        changed_refs += 1
                continue
            if old not in mapping:
                unmapped_refs += 1
                if remap:
                    args[key] = "unmapped-original-draft"
                    changed_refs += 1
            elif mapping[old] != old:
                reference_drift += 1
                if remap:
                    args[key] = mapping[old]
                    changed_refs += 1
        new = env.call(name,args)
        result = new["result"]
        if result.get("error") == "organizer_engine_error":
            raise RuntimeError("native engine failed during replay")
        if name in BUILDERS:
            old_id = call["result"].get("draft_id") if call["ok"] else None
            new_id = result.get("draft_id") if new["ok"] else None
            if old_id:
                old_known.add(old_id)
                if call["result"]["ready"]:
                    old_ready.add(old_id)
                if new_id:
                    mapping[old_id] = new_id
                    draft_id_changes += int(old_id != new_id)
            elif new_id:
                newly_saved += 1
            if new_id:
                if result["ready"]:
                    ready.add(new_id)
                else:
                    blockers.update(set(e.split(":",1)[0] for e in result["errors"]))
                rejected_targets += len(result.get("rejected_targets",()))
        if name == "evaluate_build":
            native += bool(result.get("native_call"))
            outcomes[result.get("status","call_rejected")] += 1
    assert native == env.native
    return {
        "old_saved_drafts":len(old_known)-1,
        "old_ready_drafts":len(old_ready),
        "new_saved_drafts":len(env.drafts)-1,
        "new_ready_drafts":len(ready),
        "new_ready_unique_fingerprints":len({env.drafts[k]["fingerprint"] for k in ready}),
        "new_native_measurements":native,
        "new_eligible_measurements":sum(r["status"]=="pass" for r in env.candidates.values()),
        "evaluation_outcomes":dict(outcomes),
        "new_saved_after_old_rejection":newly_saved,
        "draft_id_changes":draft_id_changes,
        "reference_drift":reference_drift,
        "unmapped_references":unmapped_refs,
        "remapped_references":changed_refs,
        "rejected_target_entries":rejected_targets,
        "remaining_blocker_draft_counts":dict(blockers.most_common()),
        "actions":env.actions,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pob", type=Path,required=True)
    p.add_argument("--runtime",type=Path)
    p.add_argument("--out",type=Path,required=True,help="Fresh local output root; never commit generated rooms")
    p.add_argument("traces",nargs="+",type=Path,help="Original v0.5 Ranger host calls.jsonl files")
    args = p.parse_args()
    assets.verify_engine(args.pob,args.runtime)
    args.out.mkdir(parents=True,exist_ok=False)
    os.environ["POB_REPO"] = str(args.pob.resolve())
    if args.runtime:
        os.environ["POE_LINUX_RUNTIME"] = str(args.runtime.resolve())
        os.environ["POE_LINUX_BOOTSTRAP"] = str(Path(arena_core.__file__).with_name("launch.lua"))
    identity=assets.suite_identity("ranger")
    stage=args.out/"host"
    assets.stage_host(stage,identity,"ranger",None,args.runtime)
    worker.game(stage,args.out/"setup","ranger",identity["version"],None,identity["interface"],objective=worker.BEST_ELIGIBLE)
    import environment
    def fresh(folder):
        return environment.Environment("ranger",folder,g1=True,g2=True,routes=True,
            interface=identity["interface"],objective=worker.BEST_ELIGIBLE)
    rows=[]
    for index,path in enumerate(args.traces,1):
        row={"trace_index":index,"literal":replay(fresh(args.out/f"literal-{index}"),path)}
        if row["literal"]["reference_drift"] or row["literal"]["unmapped_references"]:
            row["identity_remapped"]=replay(fresh(args.out/f"remapped-{index}"),path,True)
        rows.append(row)
        print(json.dumps(row),flush=True)
    assets.write(args.out/"aggregate.json",rows)


if __name__ == "__main__":
    main()
