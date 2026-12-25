# Declaration

Everything used to build and run this submission, both levels.

## At run time

| Item | Value |
|---|---|
| Agent version | faultline 0.2.0 |
| Language model | **None** in every headline result. A separate test used one; see below. |
| Tokens | 0 in, 0 out |
| Tool calls | 1,299 across all 81 Level 1 lab incidents, 13 to 17 for each. Each report states its own totals |
| External services | None. No network access is needed or used. |
| Paid services | None |
| Libraries | Python standard library only |
| Programs | Python 3.12.10, git 2.51.0 |
| Computer | Windows 11 laptop, 16 GB memory for the Level 1 numbers; this Level 2 build was run on Linux. The agent does not need a graphics card. |
| Randomness | The agent uses none. The same folder gives the same report, apart from the recorded run time. The lab that makes the incidents uses fixed seeds, written in `lab/`. |

The tool calls are the agent's own steps, such as `search_logs` and `test_hypothesis`. Each one is in the incident's `trace.jsonl`, and each report states its own totals.

## Configuration

All vocabulary, weights, limits and the Level 2 settings are in [`faultline/knowledge.json`](../faultline/knowledge.json), version 1.0. There are no other settings. [MODELS.md](MODELS.md) lists every one of them, with the prompts, the seeds and the approval rules.

## What Level 2 added

| Item | Value |
|---|---|
| New code | `faultline/remediation.py`, `faultline/approval.py`, the `remediate` command |
| New tests | 31, making 154 in total at submission |
| Tests added after submission | 7, covering the bar that stops a weak cause becoming a change, and the change number being named when the evidence only quotes part of the diff |
| Tests added after submission (2) | 10, covering the Level 2 scorecard: its key covers every incident it scores, and it grades kind, naming, blast radius, checks, rollback and the bar |
| Model use in Level 2 | None. The recommendation and the package are rules |
| Anything applied | Nothing, ever. `approval.apply()` raises and the read-only guard is still on |
| New lab set | `lab/scenarios_sixth.py`, six incidents written by hand, with their answer keys outside the folders |
| New lab set (2) | `lab/scenarios_seventh.py`, four incidents that plant a false attribution in a ticket, a log line, a chat and an unrelated deploy |
| New lab set (3) | `lab/scenarios_eighth.py`, six classes the earlier sets do not contain, frozen at `a081c7a`'s predecessor and run once |
| New lab set (4) | `lab/scenarios_ninth.py`, six harder classes including two where declining is the right answer, frozen at `a081c7a` and run once |
| Scorer for the second half | `lab/level2.py`, with a key written from how each incident was broken and three baselines |
| New scorer | `lab/level2.py`: scores the kind of change, the thing to touch, blast radius, checks, rollback and refusal, against a key written from how each incident was broken, with three baselines |

## Optional model

This is off by default. We tested it with one real model, and it did not improve the results. See [RESULTS.md](RESULTS.md#the-optional-model).

| Item | Value |
|---|---|
| Turned on by | `--model` |
| Address | `FAULTLINE_MODEL_URL`, by default Ollama on the same computer |
| Model name | `FAULTLINE_MODEL`, by default `qwen3:4b` |
| Key, if needed | `FAULTLINE_API_KEY`, read from the environment and never written down |
| Temperature and seed | 0 and 7 |
| Thinking | Off (`reasoning_effort` is `none`) |
| Rounds | 3 at most for each incident |
| Prompt | [`faultline/prompts/review.txt`](../faultline/prompts/review.txt) |
| Prompt SHA-256 | `292ea9b913c6d094d7e4940373e17c95c551f9f3cb87226a0063a053e3527785` |

The test used:

| Item | Value |
|---|---|
| Model | `qwen3:4b`, ID `359d7dd4bcda`, Q4_K_M, Apache 2.0 licence |
| Server | Ollama 0.40.25, on the same laptop |
| Graphics card | NVIDIA RTX 3050 Laptop, 4 GB |
| Runs | 75 incident runs in three rounds, plus a few short trials |
| Model calls | 179 in the three rounds |
| Tokens | 309,784 in and 51,401 out in the three rounds |
| Cost | None. No data left the laptop. |

When it is on, each report records the model, address, seed, prompt hash and token totals.

## How it was built

The code, tests, lab incidents, answer keys and documents were written with **Claude Code** (Anthropic, model Claude Opus 5.6), an AI coding assistant, working from the team's brief. It is a development tool here. FaultLine does not contact it. Token use during development was not measured.

Work started from an empty folder during the hackathon. No existing project was copied, and no other team's work was read.

## Data

All incidents are made up. The names, keys and personal details in them are invented to test masking.
