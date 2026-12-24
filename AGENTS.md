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
- If a tool, its text or its reply format changes, change the interface id. If a verdict or score can change, change the task version too.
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
| Bundled v2, tasks v0.4 and v0.5 | 101.644562432 (12/12) | 128.0983704 (11/12) | 190.97159375 (10/12) |
| `examples/name_free_control.py`, both name modes | 22.45814272 | 42.433719930202 | No eligible build |

Neither zero means a hard track. On Shadow the bundled agent takes a keystone (56075) that the judge cannot measure. On Ranger under v0.2 it takes one that sets life to 1. It then adds defense nodes and swaps gems for 11 more evaluations without ever dropping the keystone.

## Next work, in order

Finish one item, push it and hand it over before you start the next. Done so far: the physical floor of 1500 (task v0.2), target removal, the bundled agent's keystone retry, and the reply format (`routes-v6-reply`). The README records their reruns. The common local chat connector, the action-based budget (task v0.3), and the edit tool, attribute facts and progress columns (task v0.4, `routes-v8-edit`), and clear replies with a connector that survives server trouble (task v0.5, `routes-v9-replies`) are in. The 95% reply-read gate of item 1 is still open under v0.5.

1. **Give every model the same connector.** Put one connector for local chat models in `examples/`. It uses the server's tool calling or a JSON schema where the server offers one, and records which. Otherwise it forwards the raw model text as one JSON string per line. It keeps thinking out of the reply and gives it a limit of its own. It records the stop reason, tokens and seconds of each turn, and logs every request that it sends again. Done when models of three sizes each finish a Ranger session with at least 95% of replies read (exact or repaired). If one does not, hand over its raw replies and the cause. The gate covers format only: an agent that sent the same useless `plan_build` 120 times had every reply read, so report the number of different accepted calls next to it. Look at `finish_reason` first: a reply marked `cut_at_token_limit` in the connector log ran out of tokens, which says nothing about whether the model knows the format. The first schema left `arguments` free-form and allowed such loops. It now carries each tool's own limits. Runs from before `routes-v9-replies` cannot share a table with runs after it.

2. **Compare the three models.** After the gate, run each model with three connector seeds on Ranger under one commit and one set of settings. Report every score, the median, `stage`, `distinct_calls`, the native evaluations and `safety_stop`. Never report the best run alone: single runs of one model have differed several-fold. A run that the safety stop ends does not enter the table.

3. **Easier levels.** Level 1 gives the tree and asks for gems. Level 2 leaves the last 30 points. Level 3 gives a build that lacks attributes. Level 4 is today's empty tree. Level 5 raises the physical floor to 1800, which 4 or 5 random builds per track meet. Generate each start from the engine and store no game data. Done when a random agent finds an eligible build in at least 90% of runs on levels 1 and 2, and every level replays exactly.

4. **Score from 0 to 100.** Keep raw DPS and add a normalized score on a log scale. 0 is the median result of a random legal agent with 12 evaluations. 100 is the best build of a longer, seeded local search. No eligible build scores 0. Measure both anchors under task v0.5. The first estimates for 0 are 24 (Templar), 27 (Ranger) and 23 (Shadow). For 100 they are 201 (Templar) and 213 (Shadow, not a search). For Ranger, two seeded searches of 150 evaluations from the bundled build reached 395 and 375 under the 1500 floor, so its 100 is at least 395. Done when one seeded command reproduces both anchors on every track, and the owner has checked that the reference builds are sound and exploit no judge gap.

5. **More tasks and a held-out set.** Vary equipment, level and points from a seed. Publish a development set and keep the test seeds private.
