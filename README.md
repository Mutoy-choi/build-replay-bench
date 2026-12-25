# Build Replay Bench

A benchmark for agents that design builds under fixed action, evaluation, and time budgets. Agents plan and edit builds using a local JSONL tool interface. A pinned Path of Building Community engine checks build eligibility and measures damage; a second engine checkout replays the recorded actions.

The package version is independent of the frozen synthetic task definition. These examples describe the initial three-track suite.

## Initial compatibility suite

The initial task set uses Path of Exile 1 skill/build conventions through a separately installed, pinned Path of Building Community engine.

| Task | Main skill |
| --- | --- |
| Templar | Holy Flame Totem |
| Ranger | Ice Shot |
| Shadow | Spark of the Nova with High-Impact Mine |

The current synthetic task version is `poe1-synthetic-3.30-v0.7`. All three tracks require a PoB-measured physical maximum hit taken of at least 1,500 damage (`PhysicalMaximumHitTaken`); this is not a minimum life rule. The JSONL tool interface is `routes-v12-partial`. Compare results only within the same task version, and replay older rooms with the source that recorded them.

Each task has 120 actions and 12 evaluation tickets. A ticket pays for an engine run. An evaluation request that measures nothing (an unready draft, an already measured build or a wrong ID) costs only an action. The 10800-second wall clock is a safety stop, not a speed ranking. The score remains the highest eligible measured DPS. A run that hits the safety stop has `safety_stop: true` and must be reported separately from completed runs. The fixtures are generated locally using each operator's separately installed, pinned engine. Generated catalogues and XML stay local; do not publish them with benchmark results. The package does not include PoB, game client files, player builds, captured model responses, model credentials, or a hosted-provider adapter. You can run the included deterministic agent without a GPU or a model API.

## Reproduce from a clean environment

Use Git and Python 3.11 or newer. Linux x86-64 also needs `make` and a C compiler for the pinned LuaJIT and Lua UTF-8 module. The setup downloads upstream dependencies; the included baseline does not call a model API. From the root of the released source checkout (or extracted GitHub source archive), use fresh directories for the environment, engine checkouts and run output.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
build-replay-bench engine checkout ./pob-play
build-replay-bench engine checkout ./pob-replay
build-replay-bench engine linux-runtime ./pob-runtime
build-replay-bench suite --pob ./pob-play --replay-pob ./pob-replay --runtime ./pob-runtime --out ./run-linux
```

On Windows (PowerShell):

```powershell
py -3 -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install .
& .\.venv\Scripts\build-replay-bench.exe engine checkout .\pob-play
& .\.venv\Scripts\build-replay-bench.exe engine checkout .\pob-replay
& .\.venv\Scripts\build-replay-bench.exe suite --pob .\pob-play --replay-pob .\pob-replay --out .\run-windows
```

Use two distinct checkouts; do not open the PoB GUI in either one before the run.

To independently regrade an existing room, pass `--track TRACK --regrade RUN/TRACK/room --out FRESH_DIRECTORY` with the same engine flags. The output must be outside the original run. A custom agent uses `--agent-id PUBLIC_LABEL --agent ABSOLUTE_COMMAND ...` as the last option; use a trusted executable and do not include secrets in its arguments. It communicates over newline-delimited JSON on stdin/stdout. See the example below for the tested protocol.

## Explore from the current tree

`list_next_passives` lists what a saved draft can reach next, nearest first, with the points each passive costs and the connecting nodes that the planner would buy. It spends no evaluation ticket. `edit_build` adds and removes nodes, sets mastery effects and swaps gems in one call. Its reply lists the nodes gained, lost and cut off. Removing a connecting node turns a routed draft into an exact one, where new nodes must touch the tree. Every draft reply shows current and required attributes, and names each gem that the draft cannot use yet. DPS and defense appear only after an evaluation. Rooms recorded under another interface or task version are not comparable.

## Hide names to separate recall from search

`--names anonymous` replaces unique passive, gem, item, class and skill names and every native ID with session symbols. Effect text, numbers, ordering, rules and scoring stay the same. Only the participant pipe is translated. The room keeps original names, so it regrades as usual. The suite records `names` and `name_seed`, and saves what the agent saw to `TRACK/participant-view.jsonl` with its symbol map in `TRACK/name-map.json`. Both files contain game-derived text. Keep them local.

- Common words such as Frenzy, Endurance or Melee remain, because effects are defined with them. Terms such as "ascendancy" and "keystone" also remain. An agent may still guess the game, so the comparison measures reliance on names, not all prior knowledge.
- Support cards state their effects and `observe_task` states the main skill's facts in both modes. Otherwise a hidden name would also hide what a gem does.
- The bundled agent ranks gems partly by name, so its anonymous score says nothing about recall. Use `examples/name_free_control.py` as the control: its actions and scores must be identical in both modes, and `tests/test_name_free_control.py` checks that for 20 name seeds per track.
- Run `examples/check_name_view.py` after any change to the public text. It exits 1 on any leaked name or ID.

## Read the results correctly

A completed run may have no eligible build. In `summary.json`, review `outcome`, `g1_score`, `score_reason`, and the replay evidence together. A missing `g1_score` with `inconclusive_submission` is not a measured zero-DPS build. Do not substitute raw damage for the eligible score. Compare agents only under the same task, engine, scoring objective, and budgets. The bundled deterministic runs are reproducibility baselines, not a model leaderboard.

This project is not affiliated with or endorsed by Grinding Gear Games or Path of Building Community. See [third-party and scope notes](THIRD_PARTY_NOTICE.md).


### What an agent sends back

Each reply is one line with one JSON object, for example `{"name": "observe_task", "arguments": {}}`. The opening states this form. A model often wraps its call in a code fence, a sentence, a `</think>` block or an API envelope such as `{"function": {...}}`. If the reply holds exactly one call, the suite unwraps it. It does not guess a tool field or value. Any other reply costs one action, and the error names the reason and repeats the form.

To forward a model's text unchanged, print it as one JSON string per line. Raw text with line breaks would count as several replies. The summary reports `replies_exact`, `replies_repaired` and `replies_refused`, and `participant-view.jsonl` keeps the text of every reply that was not exact.

### Common local chat connector

`examples/local_chat_connector.py` is an optional standard-library participant
for a loopback llama-server with the OpenAI-compatible chat and tokenization
endpoints. It uses the opening's public tool schemas. Choose `--mode tools`
for native tool calling, `--mode schema` for server JSON-schema constrained
answers, or `--mode raw` only when neither is offered. There is no mode fallback.
In schema mode the server limits each reply to one public tool and that tool's own
arguments, so list lengths are capped and the JSON can close. The connector never
corrects or invents tool fields. Every answer goes to the host as one JSON string per
line, and the shared parser classifies it as exact, repaired or refused. Only raw and
tools mode can end a run with JSON null. In schema mode `submit_build` ends it.

For reasoning models, start llama-server with `--reasoning-format deepseek
--reasoning-budget 1024` and pass `--thinking-tokens 1024`. For nonreasoning models
use `--reasoning off --thinking-tokens 0`. One turn needs `--context-input-limit` +
`--thinking-tokens` + `--answer-tokens` tokens in a server slot. The defaults fit a
slot of 16384 tokens, and the connector stops before the first action if the server
reports a smaller one.

- Long conversations: past `--context-input-limit`, the connector drops the oldest
  complete turns until `--context-keep` tokens remain (70% of the limit by default).
  Cutting a little on every turn would make the server read the kept turns again each
  time. The newest result is never dropped. If it cannot fit, the model is told so.
- Server trouble: a request that brought no answer (connection lost, timeout, HTTP
  503) is sent again unchanged after 2, 10, 60, 180 and 300 seconds. An answer that
  the server fails to return twice (HTTP 500) costs one action. Three such turns in a
  row, or a refused request, end the run. Each failure is in the log under
  `request_failures`.

No API key, private endpoint, model weights or remote service is needed.

```bash
build-replay-bench suite --pob ./pob-play --replay-pob ./pob-replay --runtime ./pob-runtime --track ranger --out ./local-run --agent-id local-model --agent /absolute/path/to/python -I -S -B /absolute/path/to/examples/local_chat_connector.py --server http://127.0.0.1:58741 --model local-model --mode schema --thinking-tokens 1024 --log /absolute/private/path/local-usage.jsonl
```

The fresh connector log is local only. It contains mode, bounded turn settings,
answer text, server finish reason, server token usage and timings, separately retokenized
thought/answer counts, elapsed time, and any failure. A second track gets its own
numbered log. What the agent printed to stderr is in `TRACK/agent-stderr.txt`. Keep
these files and the room transcript off GitHub. The server's separate reasoning field and recognised thought blocks are neither forwarded nor stored by the connector.

### Local JSONL smoke example

The runner starts a trusted child with a temporary working directory and a filtered environment. Use an absolute executable path and an absolute path for any script or model file it needs. It is not an operating-system sandbox for untrusted executables. Log to stderr; stdout is reserved for protocol messages.

The first input line is a JSON opening event containing `tools`. For each nonterminal input event, respond with exactly one JSON line. For example, `{"name":"observe_task","arguments":{}}` requests the public task. Use the opening's schemas for other actions. The next line from the host is the reply. A JSON line containing `null` is deliberate termination; bare EOF is not. Once the host says `done`, emit no further actions.

```bash
build-replay-bench suite --pob ./pob-play --replay-pob ./pob-replay --runtime ./pob-runtime --track templar --out ./wire-smoke --agent-id observe-then-stop --agent /absolute/path/to/python -I -S -B /absolute/path/to/observe_then_stop.py
```

On Windows, omit `--runtime` and use the full Windows paths to Python and the example script. This example deliberately does not submit a build. It checks only the protocol and replay of the observe action.

### Every partial build is measured (task v0.7, `routes-v12-partial`)

The replay of the zero-score runs under v0.6 made none of 206 drafts measurable. Every draft had an empty gem socket,
and one wrong mastery refused a whole edit. Two rules changed.

- A draft with an ascendancy is ready. An empty socket counts as no gem, and unspent points stay unspent. Three judge
  checks that needed a gem in every socket now check the gems that are there. The empty slot stays in the build file,
  because the engine ties a gem's colour bonus to its position. A test compares it with a disabled gem in that slot.
- `edit_build` and `plan_build` apply every legal part and list the rest in `rejected_targets` and `gem_issues`, with
  the reason. A wrong gem in an edit leaves the old gem in place. An exact edit buys what connects and what the
  budget allows. `plan_exact_tree` still needs a legal tree.
- A saved draft holds only what was bought. A rejected request is reported once and cannot return in a later edit.
- A node that you remove but another target still needs is listed as `still_on_a_path`. A draft that cannot be measured
  says which call repairs it in `error_help`.
- Each track reads back the socket of every gem, and the audit compares it. One gem in another socket can change damage.

Damage now rises step by step. This takes the last build of each bundled run apart and measures the parts:

| Build | Templar | Ranger | Shadow |
| --- | ---: | ---: | ---: |
| Ascendancy only (all below the defense floor) | 5.92 | 2.51 | 12.02 |
| Tree, no gems | 15.62 | 30.08 | 58.27 |
| Tree and first gem | 80.97 | 38.86 | 172.47 |
| Tree and every gem | 101.64 | 102.97 | 190.97 |

A gem that hands the main skill to a totem, trap, mine or trigger still disqualifies a build. So does a gem that the
engine does not apply, for example because it clashes with another one. The result now says so in `error_help` and
names the gem in `inactive_supports`. `examples/random_agent.py` plays random legal builds. Use it as the floor when you compare models.
The bundled scores did not change.

### Legal partial plans (task v0.6, `routes-v11-plan`)

Routed goals can mix ordinary and ascendancy node IDs; the planner sorts both lanes while preserving the order of already-correct requests. An unbuyable target appears in `rejected_targets` with a reason. It is not allocated and does not prevent measurement of the remaining legal tree. Exact trees are still strictly validated. Every editable socket must contain a valid, distinct support; incomplete plans now report `gem_issues` by physical socket and explain how to repair them with `edit_build`. The local connector uses the configured seed plus the one-based turn number, including identical retries within a turn.

### Stricter reply reading (task v0.5, `routes-v10-parser`)

A second review found replies with two calls that were read as one: two API envelopes, or a thought block between
two calls. They are now refused as `several_actions`. Several thought blocks are removed, and a thought tag inside a
JSON value stays as text. With hidden names, an error that shortened a list showed a wrong count. All replies in the
nine v0.5 model runs were exact JSON under `routes-v9-replies`, so these faults did not touch them. A test now fails
when the opening or an error text changes under an unchanged interface id. The connector log counts results that the
model could not see as `replaced_results`.

### Clear replies (task v0.5, `routes-v9-replies`)

An audit of the path between model and judge changed what a model reads back. The judge, engine, budgets and
floors stay the same, and so do the bundled scores.

- A wrong call names the field and the reason. Long lists used to push the reason out of the message.
- Gem errors give the socket number that the tools use and the rejected name. They used to count from 0.
- An unknown draft, node or ascendancy error says what is wrong or which names are valid.
- Changed nodes appear once, in the edit reply, and no longer in the state of every later reply.
- The summary adds `agent_stopped`: true when the agent ended the run itself.
- With hidden names, reading a draft that has masteries used to stop the run, and plural skill names were visible.

### Editing and attribute facts (task v0.4, `routes-v8-edit`)

`edit_build` replaces `extend_build` and `set_supports`. The summary adds `stage` (0 to 5: reply read, draft
accepted, draft ready, build measured, build eligible), `distinct_calls`, `refusal_reasons` and `failed_rules`.
The bundled agent keeps its scores: Templar 101.644562432 (12/12), Ranger 128.0983704 (11/12) and Shadow
190.97159375 (10/12). `examples/check_attribute_preview.py` compares the attribute preview with the engine on
seeded random builds.

### Action-budget verification (task v0.3)

The 600-second scoring deadline and bundled policy's 560-second early exit were
replaced by a 3600-second safety stop. There are still 120 actions and 12
evaluation tickets; the pinned PoB engine and physical-hit floor are unchanged.
Windows and Linux both passed 55 tests without skips and reproduced the
bundled reference scores exactly, including independent replay artifacts and
candidate XML. These are deterministic controls, not model leaderboard results.

| Track | Best eligible DPS | Eligible / evaluated | Actions |
| --- | ---: | ---: | ---: |
| Templar | 101.644562432 | 12/12 | 92 |
| Ranger | 128.0983704 | 11/12 | 98 |
| Shadow | 190.97159375 | 10/12 | 91 |

A separate Windows participant replayed the same 98 Ranger calls, adding 0.25 s
per action. Fast and delayed runs took 40.500 s and 64.641 s (play, before
independent replay), respectively. Both produced 128.0983704 DPS and 11/12
eligible, with identical ordered tool names/arguments and all 12 candidate
XML SHA-256 values equal. Neither hit the safety stop. This verifies the
action-based score for that fixed trace; it does not establish model skill.

### Windows defense-floor rerun

These runs used the interface `routes-v4-next`. The table reports best eligible DPS (eligible evaluations out of 12). Zero means no eligible
candidate was found under that version's rules. It is not zero raw damage. Both versions
used the same pinned engine revision and budgets, and each room was replayed with its own
version using a second engine checkout. All 18 room/replay pairs matched the recorded
artifacts and candidate XML. These are deterministic controls, not a model leaderboard or
cross-version ranking.

| Task version | Control | Templar | Ranger | Shadow |
| --- | --- | ---: | ---: | ---: |
| v0.1 | Bundled (original names) | 101.644562432 (12/12) | 135.57864471375 (12/12) | 0 (0/12) |
| v0.1 | Name-free control (original names) | 22.45814272 (10/12) | 42.433719930202 (2/12) | 0 (0/12) |
| v0.1 | Name-free control before its fix (anonymous, seed 731) | 33.68088 (10/12) | 42.433719930202 (2/12) | 0 (0/12) |
| v0.2 | Bundled (original names) | 101.644562432 (12/12) | 0 (0/12) | 0 (0/12) |
| v0.2 | Name-free control (original names) | 22.45814272 (10/12) | 42.433719930202 (2/12) | 0 (0/12) |
| v0.2 | Name-free control before its fix (anonymous, seed 731) | 33.68088 (10/12) | 42.433719930202 (2/12) | 0 (0/12) |

The v0.2 bundled Ranger failed the physical-hit floor on all 12 evaluations. Both bundled
Shadow runs remained inconclusive because the candidate paid skill costs from energy shield;
their session score is zero but their G1 submission diagnostic is unscored.

The two Templar rows that differ at seed 731 came from a fault in the control, not from the name
view. It broke a tie between ascendancies by their names. The control now takes the first one
listed. On Linux with v0.2 it scores 22.45814272 (10/12) on Templar with original names and with
name seeds 5 and 731, and 42.433719930202 (2/12) on Ranger with original names and seed 731.

### Bundled keystone-retry baseline (task v0.2)

`deterministic-public-v2-keystone-retry` records the Keystone type of the public
ordinary targets it encounters. After a failed or inconclusive evaluation it first
tries dropping one previously chosen keystone, newest remaining goal first, via
`extend_build(remove_goals=[...])`. It does not use a node name or a score for this
repair rule. Repeated attempts and already measured candidates are skipped. The
legacy name-free control still uses the original `Policy` default.
The evaluator, task v0.2, interface `routes-v5-remove`, engine and budgets are unchanged.

| Run | Templar | Ranger | Shadow |
| --- | ---: | ---: | ---: |
| v1 bundled, Windows, before retry | 101.644562432 (12/12) | 0 (0/12) | 0 (0/12) |
| v2 bundled, Windows | 101.644562432 (12/12) | 128.0983704 (11/12) | 190.97159375 (10/12) |
| v2 bundled, Linux | 101.644562432 (12/12) | 128.0983704 (11/12) | 190.97159375 (10/12) |
| v1 name-free control, Windows, original / anonymous seed 731 | 22.45814272 (10/12) | 42.433719930202 (2/12) | 0 (0/12) |

Windows: 20 tests before the change, 23 after, no skips. Linux: 20 tests
passed and three example subprocess imports initially failed because the package
was not installed in that interpreter; all three passed on a source-path rerun.
The new baseline amounts reproduced exactly across the two platforms. Each of
these fifteen room/replay pairs matched its artifacts and candidate XML bytes.
The earlier name-free runs and v1 baseline are retained as historical controls.
A zero means no eligible candidate, not zero measured raw DPS. These are
one-run deterministic controls, not an LLM ranking.

### Earlier compatibility baselines

| Run | Templar | Ranger | Shadow |
| --- | ---: | ---: | --- |
| Included deterministic agent, Windows | 101.64 | 135.58 | No eligible submission |
| Included deterministic agent, Linux | 101.64 | 135.58 | No eligible submission |
| Separate external reference, Windows | Not run | Not run | 213.06 (12/12 eligible) |

The compatibility results above refer to the frozen evaluator before the public-facing rename. Both platform baselines matched all recorded artifacts and build XML in independent replay. The reference scores come from the pre-rename evaluator. After the rename and the local fixture-text change, the external Shadow reference was rerun via the new console command and retained 213.05872 with an identical independent replay. The renamed package was tested on Windows; its exact Linux wheel was not rerun. The external Shadow reference is a separate post-hoc positive control, not a replacement for the included baseline or a result from an LLM.


See [the minimal JSONL example](examples/observe_then_stop.py) and [reproducibility aggregate](docs/reproducibility.json).

## License

The original benchmark code and documentation are licensed under [PolyForm Noncommercial 1.0.0](LICENSE). See [NOTICE](NOTICE) and the separate third-party scope above. This license is limited to its permitted purposes; it is not a grant of rights in the game, marks, or upstream engine.
