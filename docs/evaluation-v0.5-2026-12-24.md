# Ranger model evaluation - task v0.5 (2026-12-24)

## Scope and configuration

This is an aggregate record of nine completed episodes, not a leaderboard release. All were run against evaluation commit [`8237ac09e6a44873e709b674e1cc4be35f2d8c51`](https://github.com/Mutoy-choi/build-replay-bench/commit/8237ac09e6a44873e709b674e1cc4be35f2d8c51), task `poe1-synthetic-3.30-v0.5-ranger-g1`, interface `routes-v9-replies`, and pinned PoB commit `a41fec6c20f822a658ae5df1273e8c69d5969bac`. The objective is highest eligible measured Ice Shot hit DPS, subject to the fixed build constraints (including physical maximum hit taken >= 1,500 and ten-second resource check). Do not pool these scores with older interfaces or the interrupted v0.4 run.

- Hardware: one NVIDIA GeForce RTX 3090, 24 GiB VRAM, Linux, local `llama-server` build `b13407-26c4f74c7`; Windows used for the separate deterministic controls.
- Model identifiers are the local GGUF checkpoint labels: `Qwen4-35B-A3B-UD-IQ4_XS`, `Phi-4-14B-Q4_K_M`, and `Qwen2.5-7B-Q4_K_M`. These record the actual quantization variants used; public checkpoint revisions were not independently verified here.
- Common settings frozen before execution: schema mode, connector temperature 0.2, **actual** server slot 16,384 tokens (one slot), input cap 13,800, context keep 9,660, answer allowance 1,536, request timeout 900 seconds, 120 actions, 12 evaluation tickets, 10,800-second wall safety stop. Each model used connector seeds 1729, 1730, 1731 once.
- Qwen4 used thinking budget 1,024, server reasoning enabled in DeepSeek format with the same budget, `per_layer_token_embd=CPU`, three CPU MoE layers and fit disabled. Phi-4 and Qwen2.5 used thinking budget zero and reasoning disabled. Qwen4's configured input cap plus completion allowance was 16,360 tokens, within the actual 16,384-slot limit. The same context was used for every run.
- Server ran offline, one parallel slot, eight threads, batch 512, microbatch 256, GPU layers all (subject to the stated Qwen4 offload), no context shift, Jinja template, no RAM prompt cache. The pinned connector could retry requests that returned no answer, with logged waits of 2/10/60/180/300 seconds; no episode was retried.
- First seed 1729 was a gate: all three models had to finish with at least 95% of emitted replies read, no safety stop, no declared agent stop, and valid independent replay before seeds 1730 and 1731. All passed. Runs were sequential on the same GPU; no settings changed between runs.

## Deterministic verification before model runs

Windows: **91/91 tests passed, no skips** (335.93 s). All three controls used task v0.5, the fixed budget and an independent replay, with exactly the expected score and XML/artifact agreement.

| Bundled control track | Eligible DPS | Eligible / native evaluations | Actions | Distinct accepted calls | Stage |
|---|---:|---:|---:|---:|---:|
| Templar | 101.644562432 | 12/12 | 92 | 85 | 5 |
| Ranger | 128.0983704 | 11/12 | 98 | 92 | 5 |
| Shadow | 190.97159375 | 10/12 | 91 | 87 | 5 |

## Model results: all seeds

| Model | Seed 1729 | Seed 1730 | Seed 1731 | Median (all three) | Eligible runs |
|---|---:|---:|---:|---:|---:|
| Qwen4 35B A3B UD-IQ4_XS | 183.3220914084 | 557.24350427178 | 26.5753670028 | **183.3220914084** | 3/3 |
| Phi-4 14B Q4_K_M | 0 | 0 | 0 | **0** | 0/3 |
| Qwen2.5 7B Q4_K_M | 0 | 0 | 0 | **0** | 0/3 |

The Qwen4 best-to-worst ratio is about 20.97x; the median, rather than the best run alone, is the primary summary. Zero is no eligible candidate, not a measurement of zero raw DPS. A stage-2 run has accepted at least one draft but has never produced a ready draft.

| Model | Seed | Stage | Actions | Distinct accepted calls | Exact / emitted | Repaired | Refused | Tickets spent | Native measurements | Eligible | First eligible action | Failed measured rules |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| Qwen4 | 1729 | 5 | 120 | 74 | 120/120 | 0 | 0 | 2 | 2 | 1 | 113 | FireResist: 1 |
| Qwen4 | 1730 | 5 | 119 | 69 | 119/119 | 0 | 0 | 4 | 4 | 3 | 105 | PhysicalMaximumHitTaken: 1 |
| Qwen4 | 1731 | 5 | 119 | 56 | 119/119 | 0 | 0 | 2 | 2 | 1 | 116 | PhysicalMaximumHitTaken: 1 |
| Phi-4 | 1729 | 2 | 120 | 13 | 120/120 | 0 | 0 | 0 | 0 | 0 | - | - |
| Phi-4 | 1730 | 2 | 120 | 118 | 120/120 | 0 | 0 | 0 | 0 | 0 | - | - |
| Phi-4 | 1731 | 2 | 120 | 25 | 120/120 | 0 | 0 | 0 | 0 | 0 | - | - |
| Qwen2.5 | 1729 | 2 | 120 | 113 | 120/120 | 0 | 0 | 0 | 0 | 0 | - | - |
| Qwen2.5 | 1730 | 2 | 120 | 75 | 120/120 | 0 | 0 | 0 | 0 | 0 | - | - |
| Qwen2.5 | 1731 | 2 | 120 | 36 | 120/120 | 0 | 0 | 0 | 0 | 0 | - | - |

Across all 9 runs: **1,078/1,078 exact replies (100%)**, no repaired/refused replies, **8 native measurements / 8 tickets / 5 eligible measurements**. Refusal reason dictionaries were empty in every run. All runs were scored, had `termination=host_closed`, `agent_stopped=false`, `safety_stop=false`, and independent replay artifacts/XML matched. The six small-model runs ended at the action limit with 120 actions. Qwen4 submitted a candidate at actions 120, 119 and 119, respectively. The six small-model runs had `failure_type=no_eligible`; no provider or engine fault occurred. Format success does not imply a tool call was accepted or a build was legal.

## Timing and usage

Wall time is play including process startup; independent regrade time is separate. Server prompt/prediction milliseconds are sums over successful timing-bearing turns, not wall time or connector overhead. Coverage is timing-bearing turns / recorded turns for **each** of these two timing fields; token usage was also present on all recorded turns. Failed requests include HTTP/transport or input-count attempts, not tool actions. There were zero failed requests and zero affected turns for every run.

| Model | Seed | Play (s) | Regrade (s) | Prompt tokens | Completion tokens | Prompt ms | Predicted ms | Timing coverage | Failed requests | Max counted input |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Qwen4 | 1729 | 1698.082 | 12.954 | 1196603 | 68339 | 351958.837 | 1327671.846 | 120/120 | 0 | 13634 |
| Qwen4 | 1730 | 1542.694 | 19.634 | 1167834 | 65625 | 379153.206 | 1138862.169 | 119/119 | 0 | 13668 |
| Qwen4 | 1731 | 1739.611 | 13.070 | 1149976 | 78862 | 364332.857 | 1356961.823 | 119/119 | 0 | 13799 |
| Phi-4 | 1729 | 782.972 | 6.860 | 1310544 | 48191 | 51474.607 | 717321.860 | 120/120 | 0 | 13600 |
| Phi-4 | 1730 | 136.676 | 6.687 | 1306998 | 4768 | 53822.050 | 68234.676 | 120/120 | 0 | 13796 |
| Phi-4 | 1731 | 408.096 | 6.788 | 1335248 | 23517 | 44348.364 | 349465.413 | 120/120 | 0 | 13797 |
| Qwen2.5 | 1729 | 74.570 | 6.745 | 1291517 | 5082 | 23941.098 | 37943.870 | 120/120 | 0 | 13760 |
| Qwen2.5 | 1730 | 59.995 | 6.839 | 1286790 | 3078 | 23837.883 | 22757.885 | 120/120 | 0 | 13796 |
| Qwen2.5 | 1731 | 65.320 | 6.777 | 1270316 | 4586 | 18087.279 | 34251.337 | 120/120 | 0 | 13726 |

Every emitted completion had `finish_reason=stop`, no empty reply or exhausted request retry. These usage totals include input history counted by the server; they are not the unique input tokens.

## Why the six small-model runs scored zero

Post-hoc diagnosis from saved call ledgers, not a new model experiment. Counts are **saved draft IDs** with each normalized blocker, not unique build fingerprints; a draft can have several blockers. Wrong-tree, mastery, ascendancy, connectivity, and point-budget blockers belong to the tree side; support counts or unavailable support/socket choices belong to the gem side. All 206 saved draft IDs across the six runs were incomplete. There were no native measurements, so the failed **measured** rule column above is empty; this does not mean no validation failures.

| Model | Seed | Incomplete / saved draft IDs | Tree blockers (draft counts) | Gem blockers (draft counts) | Rejected tool actions | Free unready evaluations | Observed loop |
|---|---:|---:|---|---|---:|---:|---|
| Phi-4 | 1729 | 1/1 | wrong tree 1; invalid mastery site 1 | support count 1 | 107 | 0 | 107 rejected edits, one identical signature repeated 84 times |
| Phi-4 | 1730 | 93/93 | point budget 70; wrong tree 3; unconnected exact tree 1 | support count 93 | 1 | 0 | 90 edits, never evaluated |
| Phi-4 | 1731 | 1/1 | choose public ascendancy 1 | support count 1 | 95 | 0 | 95 rejected edits; no evaluation |
| Qwen2.5 | 1729 | 56/56 | wrong tree 56 | support count 55; unavailable support/socket 53 | 6 | 53 | 55 plans; 53 invalid evaluations on 53 draft IDs |
| Qwen2.5 | 1730 | 25/25 | wrong tree 21; choose public ascendancy 3 | unavailable support/socket 19; support count 6 | 44 | 21 | 21 invalid evaluations on 21 draft IDs |
| Qwen2.5 | 1731 | 30/30 | wrong tree 20; choose public ascendancy 10 | support count 30 | 30 | 0 | 29 identical support searches; no evaluation |

Free unready requests consume actions rather than tickets. This explains why 120 actions can be used with zero measurements and zero tickets spent.

## Limits and interpretation

The evaluation isolates one fixed synthetic Ranger task on one engine revision, hardware, three local quantized model variants, bounded context and three connector seeds. It measures task completion under this specific interface and budget, not overall model intelligence or full in-game survival. Small-model draft construction deficits and Qwen4 seed variance motivate further work on easier controlled task levels, but this report neither implements nor tests them. The read gate confirms that the connector carried valid reply envelopes; it cannot certify semantic correctness. No across-version score comparison, significance claim, or general model ranking follows from this small sample. This report exposes aggregate measurements only; raw model replies, run logs, build XML and generated game data are not included.
