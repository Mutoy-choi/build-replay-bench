# v0.6 legal partial plans: fixed-call replay (2026-12-25)

Implementation baseline: `52dfcbda0016f7a101fbe71badcd3a9282c53bf1` (dev). Implementation: `26457c913e39ad0230153780e2fcd256f88a716d`.
Task: `poe1-synthetic-3.30-v0.6`; interface: `routes-v11-plan`; the PoB pin, objective, budgets, defense floors and native graders are unchanged.
The older six zero-score Ranger traces were recorded under `8237ac0`, task v0.5, interface `routes-v9-replies`. This document is a diagnostic of those fixed calls, **not** a fresh model comparison.

## Native regression gates

All engine tests were run on the exact source (the source directory was available on PYTHONPATH for subprocess examples). No skipped engine tests.

| Platform | Tests | Wall time | Templar | Ranger | Shadow |
| --- | ---: | ---: | ---: | ---: | ---: |
| Windows | 114 passed | 375.57 s | 101.644562432 | 128.0983704 | 190.97159375 |
| Linux | 114 passed | 384.97 s | 101.644562432 | 128.0983704 | 190.97159375 |

Both native suites used separate play and replay checkouts at pinned PoB revision `a41fec6c20f822a658ae5df1273e8c69d5969bac`. All six platform/track rooms matched their independent artifact and XML replays. Each bundled run measured 12 distinct candidates; Templar, Ranger, Shadow retained 12, 11, 10 eligible candidates respectively. The three expected scores were preserved exactly. These are deterministic bundled-agent checks, not newly sampled LLM results.

## Fixed-call replay

Replayed all 120 stored host tool calls in each of six rooms (720 total) on the new interface using `examples/check_plan_replay.py`. The script starts fresh task state, reads the stored calls locally, and runs native PoB only if an original evaluation call now names a ready, unmeasured build. No inference, no invented edit, no extra evaluation of a ready draft, no source-room modifications. No draft IDs or references drifted; no remapping or reference substitution was needed. Original and new saved-draft counts are identical. A saved draft ID is not necessarily a unique build.

| Model | Seed | Old saved | New saved | Old ready | New ready | Unique ready fingerprints | Actual native calls | Eligible measurements | Old routed rejection entries | New routed rejection entries |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Phi-4 14B | 1729 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 8 | 7 |
| Phi-4 14B | 1730 | 93 | 93 | 0 | 0 | 0 | 0 | 0 | 13 | 0 |
| Phi-4 14B | 1731 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| Qwen2.5 7B | 1729 | 56 | 56 | 0 | 0 | 0 | 0 | 0 | 110 | 110 |
| Qwen2.5 7B | 1730 | 25 | 25 | 0 | 0 | 0 | 0 | 0 | 21 | 21 |
| Qwen2.5 7B | 1731 | 30 | 30 | 0 | 0 | 0 | 0 | 0 | 20 | 20 |
| Total | | 206 | 206 | 0 | 0 | 0 | 0 | 0 | 172 | 158 |

The 172 old routed rejection entries occurred in 101 saved draft IDs. There are 14 fewer rejection entries after the change; the 158 surviving entries are now nonblocking and may repeat across drafts, so this is neither a distinct target-ID count nor a count of new legal full builds. Every replayed draft still has at least one empty unlocked gem slot. The old Qwen2.5 evaluation calls (53, 21, and 0 by seed) therefore remain free, invalid evaluations. No actual native measurement occurred during these six trace replays.

### Remaining blocking errors

Counts below are per saved draft id, not counts of individual gem slots; a draft may contribute to multiple rows.

| Model / seed | Missing support slot | Support count | Unavailable support slot | Invalid ascendancy | Exact point budget | Exact disconnected |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Phi-4 / 1729 | 1 | 1 | 0 | 0 | 0 | 0 |
| Phi-4 / 1730 | 93 | 93 | 0 | 0 | 70 | 1 |
| Phi-4 / 1731 | 1 | 1 | 0 | 1 | 0 | 0 |
| Qwen2.5 / 1729 | 56 | 55 | 52 | 0 | 0 | 0 |
| Qwen2.5 / 1730 | 25 | 6 | 0 | 3 | 0 | 0 |
| Qwen2.5 / 1731 | 30 | 30 | 0 | 10 | 0 | 0 |

Original Phi-4 edit failures: seed 1729 had 107 rejected `edit_build` calls, all with the exact same error text `invalid mastery site`; seed 1731 had 95, all with that same text. These were not weakened to allow bad exact trees or invalid edits. The new per-socket guidance is a changed reply, and a fixed replay cannot model whether an LLM would follow it. Likewise, per-turn seeds are verified by scripted connector tests, not by changing old model responses. Run new model comparisons only after the owner reviews this implementation, under the new task/interface; do not pool these diagnostic numbers with either the old v0.5 results or future v0.6 model results.

No raw logs, model replies, game catalogs, build XML, engine files, name maps, keys, or individual build records are included.
