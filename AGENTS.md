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
| Bundled, task v0.1 | 101.644562432 | 135.57864471375 | No eligible build |
| Bundled v1, task v0.2 (historical) | 101.644562432 | No eligible build | No eligible build |
| Bundled v2 keystone retry, task v0.2 | 101.644562432 (12/12) | 128.0983704 (11/12) | 190.97159375 (10/12) |
| `examples/name_free_control.py`, both name modes | 22.45814272 | 42.433719930202 | No eligible build |

Neither zero means a hard track. On Shadow the bundled agent takes a keystone (56075) that the judge cannot measure. On Ranger under v0.2 it takes one that sets life to 1. It then adds defense nodes and swaps gems for 11 more evaluations without ever dropping the keystone.

## Next work, in order

Finish one item, push it and hand it over before you start the next. Items 1 and 2 are done; see the README reruns. Items 3–7 are open and not implemented.

1. **Set a real defense floor.** Today a build passes with 1 life and a physical maximum hit of 1. The bundled Ranger agent and every top Ranger build of our searches use this: Chaos Inoculation leaves them at 1 life. Raise the `PhysicalMaximumHitTaken` floor to 1500 on all tracks under a new task version. The judge already measures this value, so no new calculator is needed. Re-judging saved builds under the new floor gives:

   | | Templar | Ranger | Shadow |
   | --- | ---: | ---: | ---: |
   | Random legal builds that pass, before | 38 of 40 | 22 of 40 | 21 of 25 |
   | Random legal builds that pass, after | 23 of 40 | 13 of 40 | 11 of 25 |
   | Best saved build, before | 201 | 603 | 213 |
   | Best saved build, after | 201 | 162 | 213 |

   A random agent with 12 evaluations would still find an eligible build in about 99% of sessions or more. Done when a build with 1 life fails on every track, the opening states the new floor, and the baselines are rerun and recorded.

2. **Let the bundled agent undo a keystone.** After a failed or inconclusive evaluation, first retry the draft without one of the keystones it chose, the latest first, using `extend_build` with `remove_goals`. The rule names no keystone and reads no score. A prototype on v0.2 reached 101.644562432 on Templar (12 of 12 eligible), 128.0983704 on Ranger (11 of 12) and 190.97159375 on Shadow (10 of 12). Give the agent a new version name and keep the old results in the README. Complete: the three results reproduced on Windows and Linux, with independent artifact and XML regrades. The existing task and interface are unchanged; only the bundled policy version changed.

3. **Score from 0 to 100.** Keep raw DPS and add a normalized score on a log scale. 0 is the median result of a random legal agent with 12 evaluations. 100 is the best build of a longer, seeded local search. No eligible build scores 0. Measure both anchors after item 1. Under its floor the first estimates for 0 are 24 (Templar), 27 (Ranger) and 23 (Shadow). For 100 they are 201 (Templar) and 213 (Shadow, not a search). Ranger needs a new search, because the old one aimed at builds that now fail. Done when one seeded command reproduces both anchors on every track, and the owner has checked that the reference builds are sound and exploit no judge gap.

4. **Easier levels.** Level 1 gives the tree and asks for gems. Level 2 leaves the last 30 points. Level 3 gives a build that lacks attributes. Level 4 is today's empty tree. Level 5 raises the physical floor to 1800, which 4 or 5 random builds per track meet. Generate each start from the engine and store no game data. Done when a random agent finds an eligible build in at least 90% of runs on levels 1 and 2, and every level replays exactly.

5. **Limit actions, not speed.** Keep 120 actions and 12 evaluations. Turn the 600-second limit into a generous safety stop, and report runs that hit it separately. Done when two agents that send the same actions at different speeds get the same score.

6. **Show attribute shortfalls before an evaluation.** A draft can be `ready` and still fail `requires_Dex`, which costs a ticket. Report required and current attributes in the draft reply. Done when the report agrees with the judge on 100 random builds per track. State the shortfall only and suggest no fix.

7. **More tasks and a held-out set.** Vary equipment, level and points from a seed. Publish a development set and keep the test seeds private.
