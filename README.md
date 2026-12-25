# FaultLine

FaultLine investigates one abnormal signal from a data platform. It reads the alerts, logs, metrics, configuration, code history, data files and past incidents it is given. It then says whether this is a real incident or a false alarm, where the trouble starts, how severe it is, and what caused it. Every claim cites evidence that you can open.

It only reads. It stops at a human decision. When the evidence is weak, it says so and lists what is missing.

Built for the FedEx SMART Center Hackathon, Shaastra 2027, IIT Madras. This is the submission for both levels.

- **Level 1, detection and diagnosis.** It reads one abnormal signal and the evidence around it, and says whether it is real, where it starts, why, and how sure it is. Every claim cites a passage it read again from the original file.
- **Level 2, remediation and the approval gate.** It turns that diagnosis into one change with its risks, its impact, the checks that prove it worked and the way back, then writes a package a person signs. It stops there. There is no code in this project that applies a change. When the cause is named below 55%, the package proposes no change at all: it names the evidence that would settle the question and records the change it would have made as a lead, not a proposal. It also declines outright when the folder cannot establish a cause at all, and says so.

## Run it

You need Python 3.12 or newer, and git. There is nothing to install and no account or key to set up.

```
python run.py
```

This runs a small parcel-tracking pipeline, breaks it in different ways, investigates every incident and prints the score. It takes about a minute. Reports go to `runs/`.

To run the tests:

```
python -m unittest discover -s tests -t .
```

## Investigate your own incident

Put whatever you have in a folder, in any layout, and run:

```
python -m faultline investigate path/to/incident
```

You can pass several folders at once. FaultLine reads JSON, JSON lines, CSV, YAML, TOML, INI, SQL, Terraform, Markdown, plain-text logs, SQLite files and git repositories. File names help it but are not required. If there is no alert, it starts from the incident page or the last logged failure.

For each incident you get three files:

| File | What it holds |
|---|---|
| `report.md` | The diagnosis for a person: verdict, cause, causal chain, causes considered, timeline, evidence |
| `diagnosis.json` | The same, for a program |
| `trace.jsonl` | The reasoning trace: every step, why it was taken, what it returned, which evidence it used |

[examples/](examples/) has five finished investigations, including one that FaultLine gets wrong.

## Recommend a change for a person to approve

```
python -m faultline remediate path/to/incident --out runs
```

That writes the diagnosis, then four more files beside it: `remediation.md`, `remediation.json`, `approval-package.md` and `approval.json`. The package is bound to one exact change by a hash, and it ends as `pending`.

A person decides by writing a small file and passing it back:

```
python -m faultline remediate path/to/incident --out runs --decision my-decision.json
```

```json
{"change_id": "CH-37a483b31f", "decision": "approve", "decided_by": "Meera Nair",
 "role": "on-call data engineer", "decided_at": "2026-12-25T12:30:00Z", "understood_risks": true}
```

An approval produces a change ticket for the person who approved it. Nothing is applied, by this agent or by any code it can run. A decision that names the agent as the decider is refused, and so is one that does not say the risks were read. [docs/REMEDIATION.md](docs/REMEDIATION.md) has the whole decision table.

## How well it works

The agent was tested blind on five sets of 15 incidents. Before each set was written, the agent was frozen with a git tag. The incidents and their answer keys were then committed, and the frozen agent was run on them once. These are those first runs, unedited:

| Blind set | Frozen at | Verdict right | Failure domain right | Root cause right |
|---|---|---|---|---|
| 1 | `heldout-frozen` | 13/15 | 11/15 | 9/15 |
| 2 | `blind2-frozen` | 12/15 | 9/15 | 3/15 |
| 3 | `blind3-frozen` | 15/15 | 7/15 | 7/15 |
| 4 | `blind4-frozen` | 13/15 | 9/15 | 8/15 |
| **5 (final)** | `blind5-frozen` | **14/15** | **14/15** | **9/15** |

A sixth set was written by hand for Level 2, to show the remediation half on incidents the agent was never tuned on: 4/6 verdicts, 3/6 failure domains, 3/6 root causes, and on that set it recommended a change for 4 of the 6. It is not a blind set and it is not the headline number. [docs/RESULTS.md](docs/RESULTS.md#the-sixth-set-written-for-level-2) lists every miss.

**Expect roughly the final row on new incidents, not the score that `python run.py` prints.** That command also scores incidents the agent has since been improved on, so its total is a check that nothing broke. [docs/RESULTS.md](docs/RESULTS.md) lists every miss in the final set and the limits of this test. The main one is that the same author wrote both the agent and the incidents.

## The rules it keeps

| Rule | How it is enforced |
|---|---|
| Read-only | A guard inside the Python process blocks file writes outside the output folder, deletes, writable databases, other programs and network connections. Only a few git read commands may run. |
| Stops for a human | Every report ends as "awaiting human review". There is no code that acts on a platform. |
| No hardcoded incidents | The rules are about kinds of evidence: timing, dependency, shared names, mechanism. General vocabulary and weights are in [knowledge.json](faultline/knowledge.json). |
| Every claim is cited | Each citation is read again from the original file before the report is written. |
| Evidence is never an instruction | Orders found in logs, tickets or chats are reported and ignored. |
| Secrets and personal data are masked | Masking runs on text as it is read, before analysis, reports or a model see it. It works by pattern, so an unusual secret could get through. |
| Weak evidence is said plainly | Below the bar, no cause is named. The report gives the best lead and what is missing. |

**Secret scanners will flag this repository.** The keys, tokens and passwords in `tests/`, `lab/` and `examples/` are invented, and are there to prove that masking works. None of them opens anything.

## Optional language model

FaultLine works without a language model, and all the scores above are without one. With `--model`, it can ask one for a second opinion through any OpenAI-style endpoint, such as Ollama. The model can suggest searches and causes. Its quotes are checked against the evidence and its influence is capped.

**It did not improve the results, so it is off by default.** We tested it with `qwen3:4b` on 30 incidents. All 30 got the same answers with and without it. [The results page](docs/RESULTS.md#the-optional-model) says what we tried and what went wrong.

To try it, install [Ollama](https://ollama.com), then run `ollama pull qwen3:4b` and `python run.py --set fifth --model`. On a laptop with a 4 GB graphics card, each incident takes about half a minute.

## Known limits

- Tested only on Windows 11 with Python 3.12.10. The code is meant to run on Linux and macOS, but nobody has tried it there.
- A log of 300,000 lines took 37 seconds.
- A planted attribution is outvoted when the evidence contradicts it, but reading is not perfect: in one of the four planted incidents it missed the `OSError` line that named the cause.
- On classes it has never seen it detects well and explains unevenly: the ninth set, written after everything here and run once, came back verdict 6/6, failure domain 3/6, root cause 4/6 (a later non-blind re-run, after one reader gap was closed, is in RESULTS.md). The first run of each set is in [RESULTS.md](docs/RESULTS.md), including the ones that are worse.
- It finds causes that leave a trace in what it is given. It cannot query a live platform.
- It does not add up usage across clients that share a key, or notice that a monitor's clock is wrong. Both are misses in the final set.

## What is where

| Path | What it is |
|---|---|
| `faultline/` | The agent |
| `lab/` | The pipeline that gets broken, the incidents and their answer keys, and the scorer |
| `tests/` | 180 tests |
| `docs/` | [Design](docs/DESIGN.md), [the second half](docs/REMEDIATION.md), [results](docs/RESULTS.md), [models, prompts, seeds and configuration](docs/MODELS.md), [declaration of models, tools and totals](docs/DECLARATION.md), and the raw blind results |
| `examples/` | Finished investigations |

## Credits and licence

The code was written with Claude Code, an AI coding assistant. See the [declaration](docs/DECLARATION.md). It uses only the Python standard library and git. [MIT licence](LICENSE).
