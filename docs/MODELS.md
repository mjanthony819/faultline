# Models, prompts, seeds and configuration

Everything a judge needs to reproduce a run of this submission.

## The agent

| Item | Value |
|---|---|
| Agent version | faultline 0.2.0 |
| Language model | **None.** Every result in this repository was produced without one |
| Tokens | 0 in, 0 out in every run recorded here |
| Libraries | Python standard library only. No package is installed |
| Programs | Python 3.12 (built and run on 3.12.16), git 2.51.0 |
| Network | None. The agent reads a folder and writes to one output folder |
| Randomness in the agent | None. The same folder gives the same report apart from the recorded run time |
| Randomness in the lab | Fixed seeds, `parcelflow-<incident name>`, in `lab/workbench.py` |

The one test that used a language model is described in [DECLARATION.md](DECLARATION.md#optional-model).
It did not improve any result, so it is off by default and no number in this repository depends on it.

## Prompts

There is one prompt in the project, and it is only used when `--model` is passed.

| Item | Value |
|---|---|
| File | `faultline/prompts/review.txt` |
| SHA-256 | `292ea9b913c6d094d7e4940373e17c95c551f9f3cb87226a0063a053e3527785` |
| Role | Reviews candidate causes, may ask for searches, may nominate a cause. Its quotes are checked against the evidence and its influence is capped |
| Temperature and seed | 0 and 7 |
| Thinking | Off (`reasoning_effort` is `none`) |
| Rounds | 3 at most for each incident |
| Endpoint | `FAULTLINE_MODEL_URL`, by default `http://127.0.0.1:11434/v1` (Ollama) |
| Model name | `FAULTLINE_MODEL`, by default `qwen3:4b` |
| Key | `FAULTLINE_API_KEY` if the endpoint needs one |

The diagnosis, the remediation and the approval package never call a model. They are rules.

## Configuration

All settings live in one file, [`faultline/knowledge.json`](../faultline/knowledge.json), version 1.0.

| Section | What it holds |
|---|---|
| `domains` | Words that classify a failure into a domain. No incident is named |
| `mechanisms` | Words that describe how a failure happens, such as `memory` or `duplicates` |
| `weights` | How much each test counts when causes are compared |
| `limits` | The bars a cause has to clear before it is reported |
| `instruction_patterns` | Text that looks like an instruction inside evidence, which is reported and ignored |
| `remediation` | `watch_runs` (2), `abort_margin` (0.1), `change_at` (0.55), the kinds of recommendation, and the approval rules |

The limits that decide what a report says:

| Limit | Value | Meaning |
|---|---|---|
| `report_cause_at` | 0.40 | The probability a cause needs before it can be named |
| `min_cause_score` | 1.50 | The test score a cause needs before it can be named |
| `confidence_cap` | 0.95 | No cause is ever reported as certain |
| `high` | 0.80 | The bar for "high confidence" |
| `medium` | 0.55 | The bar for "medium confidence" |
| `telling_lines` | 60 | How much of a log is read looking for a named thing |
| `remediation.change_at` | 0.55 | The confidence a named cause needs before a change to a platform is proposed |

## The approval gate

| Item | Value |
|---|---|
| Change id | `CH-` plus the first 10 hex characters of a SHA-256 over the canonical package |
| Decisions | `approve`, `reject`, `send_back` |
| Required in a decision | `change_id`, `decision`, `decided_by`, `role`, `decided_at`, `understood_risks` |
| Time format | `2026-12-25T12:00:00Z` |
| Refused deciders | names containing faultline, agent, bot, model, assistant, automation, script, llm, gpt |
| Applied by the agent | Never. `approval.apply()` raises, and the read-only guard blocks writes |

## Reproducing a number

```
python run.py                      # every lab set, scored
python run.py --set sixth --remediate   # the Level 2 set, with recommendations and the gate
python -m unittest discover -s tests -t .   # 154 tests
```

Blind sets were frozen with git tags before their incidents were written: `heldout-frozen`,
`blind2-frozen`, `blind3-frozen`, `blind4-frozen`, `blind5-frozen`. The sixth set is not a blind set; it
is described in [RESULTS.md](RESULTS.md#the-sixth-set-written-for-level-2).
