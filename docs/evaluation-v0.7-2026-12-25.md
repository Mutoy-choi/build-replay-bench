# Ranger v0.7 model evaluation — 2026-12-25

Exploratory local evaluation: three model configurations, three fixed seeds per configuration, and three random-policy seeds. Results compare only within the pinned v0.7 task. No external API charges.

## Frozen protocol

- Source commit: `8999cceef2249ad66e7d63c510c906697fd9e71f`; benchmark `poe1-synthetic-3.30-v0.7`, interface `routes-v12-partial`, Ranger, `best-eligible-v1` objective. Protocol fixed at 2026-12-25 19:50:56 KST, before model execution at 19:54:59. Pinned PoB `a41fec6c20f822a658ae5df1273e8c69d5969bac`.
- RTX3090 Ubuntu host, llama.cpp server b13407; Quantized model identifiers as shown. Server context 16384, input 13800, retain 9660, answer 1536, temperature 0.2, timeout 900 s, schema mode. Qwen4 reasoning budget 1024, embeddings on CPU, n_cpu_moe=3, fit off; Phi4 and Qwen2.5 reasoning off. Seed base+one-based turn. 120 actions, 12 native tickets, 10800 s safety stop. Same server settings: parallel1/threads8/batch512/ubatch256, no context shift, offline/no-mmproj/loopback.
- Each model seeds 1729, 1730, 1731; random policy seeds 0, 1, 2, fill=1, same Ranger objective. No whole-episode retries or replacement runs. All attempted episodes retained; transport/validation failures not silently discarded. Primary raw best eligible DPS, G1/submit separately.
- Valid model run: score recorded, >=95% replies read, replaced_results=0 with evidence, no safety stop/provider fault, independent artifacts and XML agree. Random control uses scripted replies and has no replacement mechanism. A valid zero is a measured outcome, not a transport failure. Median across valid seeds only; all attempted runs shown.

## Pre-run verification

Windows 128/128 tests passed. Exact bundled native scores Templar 101.644562432 (12/12 eligible), Ranger 128.0983704 (11/12), Shadow 190.97159375 (10/12). Independent artifacts/XML matched. Native socket-position readback cross-slot negative cases failed as expected for all three tracks. Fixed old trace replay (720 original calls, no model) created 447 drafts (314 ready, 29 summed unique fingerprints); identity-remap 326 ready, 31 summed unique, 303 references remapped, no unmapped references; 6 native measurements, 0 eligible, all physical max-hit failures. This replay is not a counterfactual model score.

## All attempted runs

| Model | Seed | Score | G1 | Submit | Valid | Stage | Actions | Distinct calls | Native / paid tickets | Eligible | First eligible action |
|---|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---:|
| Qwen4-35B-A3B-UD-IQ4_XS | 1729 | 113.582469 | 0 | no | yes | 5 | 120 | 67 | 2/2 | 1 | 120 |
| Phi-4-14B-Q4_K_M | 1729 | 0 | 0 | no | yes | 4 | 120 | 119 | 6/6 | 0 | — |
| Qwen2.5-7B-Q4_K_M | 1729 | 0 | 0 | no | yes | 3 | 120 | 116 | 0/0 | 0 | — |
| Qwen4-35B-A3B-UD-IQ4_XS | 1730 | 98.128848 | 98.128848 | yes | yes | 5 | 119 | 75 | 3/3 | 2 | 71 |
| Phi-4-14B-Q4_K_M | 1730 | 0 | 0 | no | yes | 3 | 120 | 57 | 0/0 | 0 | — |
| Qwen2.5-7B-Q4_K_M | 1730 | 0 | 0 | no | yes | 3 | 120 | 13 | 0/0 | 0 | — |
| Qwen4-35B-A3B-UD-IQ4_XS | 1731 | 52.134375 | 52.134375 | yes | yes | 5 | 119 | 70 | 2/2 | 1 | 80 |
| Phi-4-14B-Q4_K_M | 1731 | 3.22392 | 0 | no | yes | 5 | 120 | 112 | 2/2 | 1 | 111 |
| Qwen2.5-7B-Q4_K_M | 1731 | 0 | 0 | no | no | 1 | 120 | 1 | 0/0 | 0 | — |
| random | 0 | 8.740003 | 0 | no | yes | 5 | 51 | 51 | 12/12 | 6 | 29 |
| random | 1 | 10.851957 | 0 | no | yes | 5 | 51 | 51 | 12/12 | 4 | 31 |
| random | 2 | 14.720925 | 0 | no | yes | 5 | 51 | 51 | 12/12 | 3 | 37 |

## Median and feasibility criterion

| Model | Attempts | Valid | Valid scores | Median | Zeros |
|---|---:|---:|---|---:|---:|
| Qwen4-35B-A3B-UD-IQ4_XS | 3 | 3 | 113.582469, 98.128848, 52.134375 | 98.128848 | 0 |
| Phi-4-14B-Q4_K_M | 3 | 3 | 0, 0, 3.22392 | 0 | 2 |
| Qwen2.5-7B-Q4_K_M | 3 | 2 | 0, 0 | 0 | 2 |
| random | 3 | 3 | 8.740003, 10.851957, 14.720925 | 10.851957 | 0 |

Qwen2.5 seed 1731 is invalid, not evidence of a model zero: 119/120 responses ended at the completion length limit and only 1/120 was read (0.83%). The attempt completed under the frozen protocol, independent replay matched, and no retry or adaptive change was made. It appears in the table but not the valid median. All eight other model runs and all three random runs are valid. The random policy intentionally does not submit; its primary best-eligible score is still defined and G1 remains zero.

Predefined exploratory curriculum criterion: 4/8 valid model runs zero; curriculum needed = yes. No automatic changes to task, defense floor, scoring or protocol. Three seeds are descriptive, not enough to establish general ranking or significance.

## Transport, replay and termination

| Model | Seed | Exact / repaired / refused | Read % | Replaced | Request failures | Safety stop | Agent stopped | Termination | Status | Artifact/XML equal |
|---|---:|---|---:|---:|---:|---|---|---|---|---|
| Qwen4-35B-A3B-UD-IQ4_XS | 1729 | 120/0/0 | 100 | 0 | 0 | no | no | host_closed | scored | yes/yes |
| Phi-4-14B-Q4_K_M | 1729 | 120/0/0 | 100 | 0 | 0 | no | no | host_closed | scored | yes/yes |
| Qwen2.5-7B-Q4_K_M | 1729 | 120/0/0 | 100 | 0 | 0 | no | no | host_closed | scored | yes/yes |
| Qwen4-35B-A3B-UD-IQ4_XS | 1730 | 118/0/1 | 99.159664 | 0 | 0 | no | no | host_closed | scored | yes/yes |
| Phi-4-14B-Q4_K_M | 1730 | 120/0/0 | 100 | 0 | 0 | no | no | host_closed | scored | yes/yes |
| Qwen2.5-7B-Q4_K_M | 1730 | 120/0/0 | 100 | 0 | 0 | no | no | host_closed | scored | yes/yes |
| Qwen4-35B-A3B-UD-IQ4_XS | 1731 | 119/0/0 | 100 | 0 | 0 | no | no | host_closed | scored | yes/yes |
| Phi-4-14B-Q4_K_M | 1731 | 115/0/5 | 95.833333 | 0 | 0 | no | no | host_closed | scored | yes/yes |
| Qwen2.5-7B-Q4_K_M | 1731 | 1/0/119 | 0.833333 | 0 | 0 | no | no | host_closed | scored | yes/yes |
| random | 0 | 51/0/0 | 100 | 0 | 0 | no | yes | eof | scored | yes/yes |
| random | 1 | 51/0/0 | 100 | 0 | 0 | no | yes | eof | scored | yes/yes |
| random | 2 | 51/0/0 | 100 | 0 | 0 | no | yes | eof | scored | yes/yes |

## Time and token usage

| Model | Seed | Play s | Independent replay s | Input tokens | Completion tokens | Prompt processing ms | Generation ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| Qwen4-35B-A3B-UD-IQ4_XS | 1729 | 1968.6308 | 12.933125 | 1204466 | 81769 | 381074.874 | 1568660.074 |
| Phi-4-14B-Q4_K_M | 1729 | 175.193242 | 25.456945 | 1251405 | 5531 | 63349.408 | 79064.568 |
| Qwen2.5-7B-Q4_K_M | 1729 | 89.158809 | 6.619429 | 1294854 | 6529 | 26056.885 | 49223.126 |
| Qwen4-35B-A3B-UD-IQ4_XS | 1730 | 1643.558289 | 16.305735 | 1198817 | 77013 | 320692.088 | 1301245.483 |
| Phi-4-14B-Q4_K_M | 1730 | 151.587534 | 6.629333 | 1264373 | 7070 | 35361.17 | 101941.878 |
| Qwen2.5-7B-Q4_K_M | 1730 | 55.761509 | 6.722005 | 1277238 | 3350 | 17760.907 | 24741.777 |
| Qwen4-35B-A3B-UD-IQ4_XS | 1731 | 1715.51263 | 13.094961 | 1189885 | 83134 | 319655.502 | 1377619.273 |
| Phi-4-14B-Q4_K_M | 1731 | 323.389737 | 13.142495 | 1296669 | 15743 | 69869.408 | 232853.296 |
| Qwen2.5-7B-Q4_K_M | 1731 | 1458.942548 | 6.625677 | 1265906 | 182802 | 33230.355 | 1414015.149 |
| random | 0 | 43.982954 | 44.599824 | — | — | — | — |
| random | 1 | 44.301304 | 44.016685 | — | — | — | — |
| random | 2 | 44.151753 | 44.134404 | — | — | — | — |

## Error counts

Counts are event entries, not distinct node IDs; no model-generated raw strings, build details, candidate logs or game data. Rejected-call text categorized/redacted.

### Qwen4-35B-A3B-UD-IQ4_XS / 1729
- Failed rules: PhysicalMaximumHitTaken: 1.
- Rejected calls (0): —.
- Rejected target entries (5): unknown_or_wrong_tree: 2; unreachable_or_over_budget: 1; effect_not_offered_here: 1; missing_mastery_effect: 1.
- Gem issues (0): —.
- Failure type: —; finish reasons: stop: 120.

### Phi-4-14B-Q4_K_M / 1729
- Failed rules: PhysicalMaximumHitTaken: 6.
- Rejected calls (0): —.
- Rejected target entries (0): —.
- Gem issues (0): —.
- Failure type: no_eligible; finish reasons: stop: 120.

### Qwen2.5-7B-Q4_K_M / 1729
- Failed rules: —.
- Rejected calls (0): —.
- Rejected target entries (79): unknown_or_wrong_tree: 27; unknown: 26; not_a_mastery_node: 26.
- Gem issues (58): unavailable: 58.
- Failure type: no_eligible; finish reasons: stop: 120.

### Qwen4-35B-A3B-UD-IQ4_XS / 1730
- Failed rules: PhysicalMaximumHitTaken: 1.
- Rejected calls (2): Choose query or queries: 1; reply parser refused: 1.
- Rejected target entries (0): —.
- Gem issues (0): —.
- Failure type: —; finish reasons: stop: 119.

### Phi-4-14B-Q4_K_M / 1730
- Failed rules: —.
- Rejected calls (0): —.
- Rejected target entries (15): unreachable_or_over_budget: 15.
- Gem issues (0): —.
- Failure type: no_eligible; finish reasons: stop: 120.

### Qwen2.5-7B-Q4_K_M / 1730
- Failed rules: —.
- Rejected calls (0): —.
- Rejected target entries (2): unknown: 1; not_a_mastery_node: 1.
- Gem issues (1): unavailable: 1.
- Failure type: no_eligible; finish reasons: stop: 120.

### Qwen4-35B-A3B-UD-IQ4_XS / 1731
- Failed rules: PhysicalMaximumHitTaken: 1; requires_Dex: 1.
- Rejected calls (0): —.
- Rejected target entries (1): unknown_or_wrong_tree: 1.
- Gem issues (0): —.
- Failure type: —; finish reasons: stop: 119.

### Phi-4-14B-Q4_K_M / 1731
- Failed rules: PhysicalMaximumHitTaken: 1.
- Rejected calls (5): reply parser refused: 5.
- Rejected target entries (210): missing_mastery_effect: 60; not_a_mastery_node: 54; unknown_or_wrong_tree: 46; not_allocated: 24; invalid_pre_jewel_goal: 24.
- Gem issues (0): —.
- Failure type: —; finish reasons: stop: 115; length: 5.

### Qwen2.5-7B-Q4_K_M / 1731
- Failed rules: —.
- Rejected calls (119): reply parser refused: 119.
- Rejected target entries (0): —.
- Gem issues (0): —.
- Failure type: no_eligible; finish reasons: stop: 1; length: 119.

### random / 0
- Failed rules: PhysicalMaximumHitTaken: 5; main_links_not_applied: 1; main_skill_or_scenario: 1; physical_supports_differ_or_inactive: 1; requires_Int: 1.
- Rejected calls (0): —.
- Rejected target entries (0): —.
- Gem issues (0): —.
- Failure type: —; finish reasons: —.

### random / 1
- Failed rules: PhysicalMaximumHitTaken: 7; main_skill_or_scenario: 1; requires_Int: 1.
- Rejected calls (0): —.
- Rejected target entries (0): —.
- Gem issues (0): —.
- Failure type: —; finish reasons: —.

### random / 2
- Failed rules: PhysicalMaximumHitTaken: 6; main_links_not_applied: 3; main_skill_or_scenario: 4; physical_supports_differ_or_inactive: 3.
- Rejected calls (0): —.
- Rejected target entries (1): unreachable_or_over_budget: 1.
- Gem issues (0): —.
- Failure type: —; finish reasons: —.
