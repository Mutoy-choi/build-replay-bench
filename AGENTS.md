# Working on this repository

The owner, Mutoy-choi, sets the scope and alone merges to `main`, tags, releases and contacts people. Codex implements. Claude specifies the work, reviews it and fixes small defects.

## Hand-offs

- `dev` holds all accepted work. Start `codex/<topic>` or `claude/<topic>` from it and keep one open branch each. After a review, the reviewer moves `dev` forward to the accepted commit without a merge commit. Never commit to `main` or move an existing tag.
- Push before you hand over. The other agent sees only what is on GitHub.
- Do not force-push or rewrite the other agent's branch. Build on it from a branch of your own.
- Make one change per commit. Say what changes for a user, why, and what you ran, with the numbers. If a check did not run, say so.
- Say "not verified" instead of guessing. A reviewer reruns the checks and does not rely on the message.

## Rules that protect results

- Never commit engine files, game data, generated catalogues, build XML, rooms, logs, name maps, model replies or keys.
- If a tool, its text or its reply format changes, change the interface id. If a verdict or score can change, change the task version too. `test_a_text_change_needs_a_new_interface_id` checks the first rule. Update its pin only together with the id.
- Compare scores only under the same interface, task, engine and budgets. Regrade a room with the release that recorded it.
- When an agent scores zero, find out why first: judge, time limit, reply format or a weak build.
- Extend an existing module, command or test before adding a file.

## Checks before a push

Set up the engine as the README describes. The tests skip engine checks when `POB_REPO` is missing, so a run with skips is not a pass.

```bash
python -m pip install ".[dev]"
POB_REPO=$PWD/pob-play POE_LINUX_RUNTIME=$PWD/pob-runtime python -m pytest   # omit the runtime on Windows
build-replay-bench suite --pob ./pob-play --replay-pob ./pob-replay --runtime ./pob-runtime --out ./run-check
```

| Agent | Templar | Ranger | Shadow |
| --- | ---: | ---: | --- |
| Bundled, task v0.1 | 101.644562432 | 135.57864471375 | No eligible build |
| Bundled v1, task v0.2 (historical) | 101.644562432 | No eligible build | No eligible build |
| Bundled v2 keystone retry, task v0.2 | 101.644562432 (12/12) | 128.0983704 (11/12) | 190.97159375 (10/12) |
| Bundled v2, task v0.3 safety-stop control | 101.644562432 (12/12) | 128.0983704 (11/12) | 190.97159375 (10/12) |
| Bundled v2, tasks v0.4 to v0.7 | 101.644562432 (12/12) | 128.0983704 (11/12) | 190.97159375 (10/12) |
| `examples/random_agent.py`, seeds 0, 1 and 2, task v0.7 | 23.46, 18.72, 10.30 | 8.74, 10.85, 14.72 | 23.99, 37.61, 14.34 |
| `examples/name_free_control.py`, both name modes | 22.45814272 | 42.433719930202 | No eligible build |

Neither zero means a hard track. On Shadow the bundled agent takes a keystone (56075) that the judge cannot measure. On Ranger under v0.2 it takes one that sets life to 1. It then adds defense nodes and swaps gems for 11 more evaluations without ever dropping the keystone.

## Next work, in order

Finish one item, push it and hand it over before you start the next. Done so far: the physical floor of 1500 (task v0.2), target removal, the bundled agent's keystone retry, and the reply format (`routes-v6-reply`). The README records their reruns. The common local chat connector, the action-based budget (task v0.3), and the edit tool, attribute facts and progress columns (task v0.4, `routes-v8-edit`), and clear replies with a connector that survives server trouble (task v0.5, `routes-v9-replies`) are in. All nine Ranger runs under v0.5 had every reply read, so the reply gate is closed. Their results are in `docs/evaluation-v0.5-2026-12-24.md`.

1. **Check task v0.7 (`routes-v12-partial`) on `claude/measure-partial`.** Task v0.6 sorts the two lanes, lists targets that cannot be bought and gives the connector one seed per turn. Codex replayed the 720 calls of the six zero-score runs on it: 0 of 206 drafts became ready. Every draft had an empty gem socket, and `invalid mastery site` refused all 202 of Phi-4's edits in two runs. So v0.7 measures a draft with empty sockets, and an edit applies its legal parts.
   - Codex found that `1d248df` kept rejected masteries in the saved draft, so the next edit failed with `KeyError`. A saved draft now holds only what was bought. An edit also repairs an exact draft that was not ready.
   - Codex reviewed `a1b64e7`: 124 tests and the three bundled scores pass on Windows. The 720 recorded calls give 6 measured builds (v0.6: 0), all below the defense floor. It found two more faults: a wrong mastery request hid a connector in the reply, and the audit missed a gem in another socket. Both are fixed on all tracks, and Templar and Shadow now read the position back too.
   - One zero-score run made 95 edits on a draft without an ascendancy. The reply now names the call that sets it.
   - Task v0.7 is frozen after this. Before the model runs, stop only for a fault that changes a score, refuses a legal part or drops a part without a reason. Log every other fault here for the next version.
   - It changes three judge checks, so Codex reviews it: `raw26_common/supports.py`, `raw26_common/audit.py` and the link check in `judge_ranger.py`. Try to get a build past them that the engine would not accept.
   - Run the tests and the three bundled suites on Windows.
   - Replay the same 720 calls with `examples/check_plan_replay.py`. Report the drafts that become ready, the builds measured and the builds eligible. Edits that used to fail now save a draft, so later draft IDs shift. Report the remapped row too.

2. **Run the three models again.** Same three seeds, settings and rules as the v0.5 report. A run counts only with at least 95% of replies read and `replaced_results` 0. Report every score, the median, `stage`, `distinct_calls`, the native evaluations, `safety_stop`, the most frequent error text of rejected calls and the most frequent reasons in `rejected_targets` and `gem_issues`. Add `examples/random_agent.py` with seeds 0, 1 and 2 as a fourth row. Never report the best run alone: one model scored between 27 and 557 on three seeds.

3. **Easier levels, if item 2 still leaves zeros.** Level 1 gives the tree and asks for gems. Level 2 leaves the last 30 points. Level 3 gives a build that lacks attributes. Level 4 is today's empty tree. Level 5 raises the physical floor to 1800, which 4 or 5 random builds per track meet. Generate each start from the engine and store no game data. Done when a random agent finds an eligible build in at least 90% of runs on levels 1 and 2, and every level replays exactly.

4. **Score from 0 to 100.** Keep raw DPS and add a normalized score on a log scale. 0 is the median result of a random legal agent with 12 evaluations. 100 is the best build of a longer, seeded local search. No eligible build scores 0. Measure both anchors under the task version of item 2. Use `examples/random_agent.py` with at least 20 seeds for 0. Its first three seeds gave medians of 19 (Templar), 11 (Ranger) and 24 (Shadow). For 100 they are 201 (Templar) and 213 (Shadow, not a search). For Ranger, a search of 231 more evaluations rose from 395 to 770 with Barrage Support and was still rising. Search every gem in every socket before you fix this anchor. Done when one seeded command reproduces both anchors on every track, and the owner has checked that the reference builds are sound and exploit no judge gap.

5. **More tasks and a held-out set.** Vary equipment, level and points from a seed. Publish a development set and keep the test seeds private.
