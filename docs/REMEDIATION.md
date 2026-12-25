# The second half: a change for a person to approve

Level 1 ends with a diagnosis. Level 2 takes the same diagnosis and turns it into a change a person can
approve or refuse, and stops there.

The rule the whole half is built around: **the agent recommends, a person decides, a person applies.**
There is no code in this project that changes a platform, and `faultline/approval.py` has a function that
exists only to raise an error if anything tries.

## What one run produces

| File | What it holds |
|---|---|
| `remediation.json` | The recommendation for a program: the change, the alternatives, the risks, the impact, the checks, the way back |
| `remediation.md` | The same for a person |
| `approval.json` | The package a person signs: one change id, and everything the decision is bound to |
| `approval-package.md` | The same as a decision page |
| `approval-record.json` | Written only when a person has decided: approved, rejected or sent back |
| `change-ticket.md` | Written only on approval: a work order for the person who approved it |

```
python -m faultline remediate incidents/fifth-hand-12-manifest --out runs
python -m faultline remediate incidents/fifth-hand-12-manifest --out runs --decision my-decision.json
```

## The decision table

The recommendation follows the **kind of cause** the diagnosis established, never the incident. Any
incident that produces one of these kinds gets the same template.

| The diagnosis says | Kind | What is recommended |
|---|---|---|
| A change was made and caused this | `revert_change` | Put the file, image or setting back, then re-run the affected step |
| A credential was rotated or revoked | `use_new_credential` | Move the consumer to the new version. Undoing a rotation is usually wrong |
| The incoming data changed shape | `align_contract` | Decide with the sender whether the field is now part of the contract, and enforce it at the boundary |
| A step failed and the evidence does not say why | `restart_step` | Clear the step so the pipeline moves, collect the missing evidence, and change nothing else |
| The alert rule moved, not the data | `restore_threshold` | Put the limit back, or set the new one from the usual range over weeks |
| The alert is about the check itself | `restore_check` | Repair the check, not the data |
| A planned event explains it, or it is a false alarm | `no_change` | Close it with the diagnosis attached. A rule change would be a separate package |
| No cause was established | `none` | No change. The report lists what evidence to collect first |

## Where the details come from

Nothing in a recommendation is invented. Each part is read from something the agent already retrieved:

- **The exact before and after** come from the change itself: a patch's removed and added lines, a
  deployment row such as `image 41 -> 42`, or an audit record naming the previous and new version.
  When the evidence does not quote the value from before, the package says so in a note instead of
  making one up.
- **How to undo it** follows the kind of change: revert a commit, roll a deployment back, restore a
  setting, point a consumer at the new credential.
- **What it touches** comes from the dependency graph the investigation built, plus the severity and the
  day the failure started, which becomes the re-run window.
- **The checks** come from the signal: the same metric, the limit it crossed, the rule that fired.
- **Every claim carries evidence ids** that point at passages the agent read, and the same citations were
  verified against the original files before the diagnosis was written.

## Risks, impact, validation, rollback

- **Risks** are keyed on the kind of change, not on the incident: reverting can bring back the reason the
  change was made; a contract change can drop rows; a restart can hide the cause. Each one carries a
  likelihood, an impact, a mitigation and the evidence it rests on.
- **Impact** names the steps and tables in the path, the severity, the row count the evidence states (or
  says it does not state one), and the data correction the change implies.
- **Validation** is three checks a person can run: the failed step runs to the end, the number returns to
  the range it held before, and the alert stops firing. It also says how long to watch and when to abort.
- **Rollback** says exactly how to undo the change, what triggers it, how long it takes, and what happens
  to data written while the change was in place.

## The gate

A package is bound to one exact change by its change id, a hash of everything a person is approving:
the steps, the risks, the checks, the way back.

A decision is a small JSON file. It must name the change id, the person, their role, the time, and that
they read the risks. These are refused:

| Refused | Why |
|---|---|
| A change id that does not match the package | The package changed after it was approved |
| A decider whose name reads as automated (faultline, agent, bot, model, assistant, automation, script, llm, gpt) | The gate is for a person |
| `approve` without `understood_risks: true` | Approval has to say the risks were read |
| A decision dated before the package was written | It cannot have been a decision about this package |
| Any decision word other than approve, reject or send back | Nothing else means anything here |

Even an approved package changes nothing. It produces a change ticket for the person who approved it,
and the record says `"applied": false` and `"executed_by": "a person, outside this agent"`. On top of
that, `faultline/guard.py` blocks writes at the process level, so a mistake in the agent cannot reach a
platform either.

## What is deliberately not built

- No apply step, no API clients, no infrastructure code, no rollback automation.
- No recommendation when no cause was established. The honest answer is the list of evidence to collect.
- No recommendation when the cause is named below `change_at` (0.55). The package changes kind to
  `collect_evidence`: it names each missing item, and keeps the change it would have made as a lead marked
  as not proposed. The lead is inside the package hash, so editing it voids a decision like any other edit.
- No tuning of a recommendation to a known incident. The templates are about kinds of change.

## The bar between a lead and a change

A named cause is not the same as a cause worth acting on. A revert proposed on a cause named at 28% is a
guess with a change id on it, and that is the worst thing this half could ship: a person approves it because
it is specific, and the specificity is the problem.

So the package reads the confidence the diagnosis gave its cause, and above the bar it proposes a change,
and below it it does not. Below the bar the package still has to be useful, so it does three things:

1. It names every gap the report already identified, in the words the report used.
2. It adds the gaps this particular plan needed: the value the change replaced when the evidence does not
   quote it, and a second source that ties the change to the failure when only one was cited.
3. It records the change it would have proposed as a lead, with the confidence that stopped it, so the next
   person can see what the evidence is pointing at without being able to approve it.

Seven tests in `tests/test_remediation.py` cover the bar itself: below it, at it, with no confidence at all,
a false alarm still closing as no change, and the gaps naming both kinds of item.

## What it does not do well

- When the cause is not established, the recommendation is a restart and a request for evidence. That is
  safe, and it is not a fix.
- When the cause is named but weak, the package asks for evidence instead of proposing the change it can see.
  That is the right call and it costs time on incidents where the weak cause was in fact the right one.
- The templates name the right file and the right kind of change; they cannot know the exact line to
  edit when the evidence only quotes part of a diff.
- Impact is sized from what the evidence states. On incidents with no row counts in the evidence, it says
  the size is unknown rather than estimating one.
