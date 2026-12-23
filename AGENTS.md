# Working on this repository

The owner, Mutoy-choi, sets the scope and alone merges to `main`, tags, releases and contacts people. Codex implements. Claude specifies the work, reviews it and fixes small defects.

## Hand-offs

- Work on `codex/<topic>` or `claude/<topic>`. Never commit to `main` or move an existing tag.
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
| Bundled | 101.644562432 | 135.57864471375 | No eligible build |
| `examples/name_free_control.py`, both name modes | 22.45814272 | 42.433719930202 | No eligible build |

Shadow is not hard to satisfy: 21 of 25 random legal builds were eligible. The bundled agent takes one keystone (56075) that the judge cannot measure.

## Next work, in order

Finish one item, push it and hand it over before you start the next. Items 1 to 5 were specified against v1.0.0 and are not implemented.

1. **Score from 0 to 100.** Keep raw DPS and add a normalized score on a log scale. 0 is the median result of a random legal agent with 12 evaluations. 100 is the best build of a longer, seeded local search. No eligible build scores 0. First estimates, from 25 to 40 random builds and at most two searches of 150 evaluations:

   | | Templar | Ranger | Shadow |
   | --- | ---: | ---: | ---: |
   | 0 | 24 | 38 | 31 |
   | 100 | 201 | 603 (a second seed gave 437) | 213 (not a search) |

   Done when one seeded command reproduces both anchors on every track, and the owner has checked that the reference builds are sound and exploit no judge gap.

2. **Easier levels.** Level 1 gives the tree and asks for gems. Level 2 leaves the last 30 points. Level 3 gives a build that lacks attributes. Level 4 is today's empty tree. Level 5 raises the defense floors, which are close to zero on Ranger today. Generate each start from the engine and store no game data. Done when a random agent finds an eligible build in at least 90% of runs on levels 1 and 2, and every level replays exactly.

3. **Limit actions, not speed.** Keep 120 actions and 12 evaluations. Turn the 600-second limit into a generous safety stop, and report runs that hit it separately. Done when two agents that send the same actions at different speeds get the same score.

4. **Show attribute shortfalls before an evaluation.** A draft can be `ready` and still fail `requires_Dex`, which costs a ticket. Report required and current attributes in the draft reply. Done when the report agrees with the judge on 100 random builds per track. State the shortfall only and suggest no fix.

5. **More tasks and a held-out set.** Vary equipment, level and points from a seed. Publish a development set and keep the test seeds private.
