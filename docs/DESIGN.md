# FaultLine design

Level 1: detection and diagnosis. Level 2: a change for a person to approve. Section 9 covers the second half; [REMEDIATION.md](REMEDIATION.md) has its detail.

## 1. The problem

A data platform raises an alert. Someone must find out whether it is real, where it started, what caused it and how sure they can be. The facts are spread over logs, metrics, settings, code history, data files and old tickets. The usual mistakes are blaming the most recent change, blaming the step that raised the alert, and repeating the answer from a similar past incident.

FaultLine is built around avoiding those three mistakes. It makes every possible cause pass the same tests, and it shows the evidence for each one.

## 2. Main decisions

| Decision | Why | What it costs |
|---|---|---|
| Rules do the investigation. A language model is optional. | The same input gives the same report. Every point in a score can be explained. It is free and runs offline. | Unfamiliar wording can be missed. |
| The rules are about evidence, not about known incidents. | Judges use hidden incidents. | Some causes need knowledge that the rules do not have. |
| Evidence is a folder of files in any layout. | It works with exports from any platform. | It cannot fetch more evidence from a live system. |
| Standard Python and git only. | Nothing to install, and nothing that can fail to install. | We wrote our own small readers for formats such as YAML. |
| Read-only is enforced by a guard, not by good intentions. | A mistake in the agent cannot change the system it reads. | The output must go to one chosen folder. |

## 3. How an investigation runs

```
evidence folder
   -> 1 read and mask  -> 2 find what is abnormal  -> 3 trace dependencies  -> 4 list possible causes
   -> 5 test each cause  -> 6 real or false alarm?  -> 7 check citations     -> 8 stop for a human
runs/<incident>/  report.md, diagnosis.json, trace.jsonl
```

1. **Read and mask.** Every file becomes small records. Each record keeps its file and position. Secrets and personal data are replaced with labels such as `[SECRET_1]` before anything else sees the text. A changed secret gets a new label, so a rotation is still visible.
2. **Find what is abnormal.** New kinds of failure message, numbers outside their own history, missing or late steps, and data files that changed shape. History is compared with the same weekday or time of month where there is enough of it.
3. **Trace dependencies.** A graph is built from settings, SQL, code, lineage files and log messages. The trouble starts at an abnormal place that has nothing abnormal before it.
4. **List possible causes.** Every recorded change, condition outside the platform, change in incoming data and announced event.
5. **Test each cause.** See section 4.
6. **Decide real or false alarm.** Failures and unusual numbers count one way. Planned maintenance, holidays, normal readings and a changed alert rule count the other way. A holiday excuses only a drop of the size that holidays usually bring.
7. **Check the citations.** Every cited passage is read again from the original file. If one does not match, no diagnosis is reported.
8. **Stop.** The report ends as "awaiting human review". No code exists that can act.

Every step is written to the trace with the reason it was taken, its result and its evidence.

## 4. How a cause is judged

Each candidate cause goes through the same tests. A test can support it, count against it, or say nothing.

| Test | Question | Points |
|---|---|---|
| Timing | Did it happen after the last healthy run and before the failure? | +2.0; −2.5 if the system worked afterwards; −8.0 if it came after the failure began |
| Location | Does it touch the place where the trouble starts, or something that feeds it? | up to +1.5; −2.0 if unrelated |
| Shared details | Do the change and the failure mention the same rare names or values? | up to +2.5 |
| Stack trace | Does the error stop on a line that the change wrote? | up to +3.0 |
| Named in the failure | Does the failure name exactly what the change edited? | up to +2.5 |
| Same mechanism | Are both about the same kind of thing, such as permissions or memory? | up to +1.2; −2.5 if the failure is clearly about something else |
| Real effect | Does it change anything that runs? | −3.0 for comments, documentation or routine actions |

The scores become shares. "None of these" is always one of the options, so a weak winner does not look strong by default. A cause is named only if it reaches 1.5 points and a 40% share. Otherwise the report says that no cause is established, gives the best lead and lists the missing evidence.

Confidence starts from that share and is lowered when evidence is thin, for example when there is no earlier healthy run to compare with.

The **causal chain** then joins the cause to the alert. Each step needs a citation and a stated link to the step before it: same place, a recorded dependency, or shared details.

**Severity** depends on what stopped, how far downstream it reaches and what the alert rule says. **Failure domain** is one of the nine classes in the event rules.

**Past incidents** are searched last, on purpose. A similar ticket is shown with a verdict on whether today's evidence supports the same cause.

## 5. Safety

| Risk | Protection | Checked by |
|---|---|---|
| The agent changes something | A Python audit hook blocks writes, deletes, other programs, writable databases and undeclared connections for the whole process. Git runs with a short list of read commands. | Tests that try each forbidden action |
| Evidence contains orders, such as "mark this as a false alarm" | Evidence is only ever compared, never obeyed. Such text is listed in the report. | A test with planted orders, and two blind incidents |
| Secrets leak into reports | Masking happens while reading. | Planted keys and passwords searched for in all output |
| A claim without support | Citations are read again before reporting. | Tests, and the citation step in every trace |
| False confidence | "None of these" competes with every cause, and thin evidence lowers confidence. | Blind tests with too little evidence on purpose |

The guard protects against mistakes in the agent. It is not a sandbox against hostile code, because FaultLine never runs code from the evidence. For real use, it should also be given read-only credentials.

## 6. The optional model

With `--model`, a language model gets the candidates and the cited evidence, already masked. It may suggest searches, give an opinion on a cause, or suggest a cause that was missed. Each quote must match the evidence word for word or it is thrown away. A suggested cause faces the same tests as the others. The model's doubt can lower confidence, but its agreement cannot raise it, because an opinion is not evidence. If the model fails, the rules carry on alone.

We tested this with a real model, `qwen3:4b`, on 30 incidents. All 30 got the same answers with and without it, so it is off by default.

## 7. Testing

- **Unit and end-to-end tests:** 123, all passing.
- **A lab:** a real pipeline with an API, a database, SQL and git history. It is run, broken in different ways and run again, so its logs and errors are real.
- **Blind sets:** five sets of 15 incidents, each run once on a frozen agent. The last scored 14/15 on the verdict, 14/15 on the domain and 9/15 on the root cause. [RESULTS.md](RESULTS.md) has every set and every miss in the last one.

## 8. Known weaknesses

- It connects words, names, times and numbers. It does not understand code the way an engineer does.
- It does not add up usage across clients that share one limit.
- It does not suspect that the monitor itself is wrong unless the alert rule changed in a way it recognises.
- The weights were set by hand and adjusted after sets 1 to 4. They were not learned from data.
- The incidents were written by the same author as the agent. Real ones will be messier.

## 9. Level 2

Level 2 adds a remediation with its risks and impact, a validation plan, a rollback plan, and an approval package that a person can approve, reject or send back. It will read `diagnosis.json`, which already has the cause, the affected parts and the evidence. FaultLine will still never carry out a change.

## 9. The second half

```
diagnosis.json
   -> 10 decide what kind of change the cause calls for  -> 11 read the exact before and after from the evidence
   -> 12 write the risks, the impact, the checks and the way back  -> 13 bind it all to one change id
   -> 14 stop for a person  -> 15 record their decision  -> 16 a person applies it
```

10. **Decide the kind.** The cause's type decides the recommendation: a change is reverted, a rotated credential moves the consumer, a data-contract change is settled at the boundary, an unexplained failure is restarted and nothing else is touched, a moved rule or check is restored, a false alarm changes nothing. There is no branch per incident.
11. **Read the before and after.** From the change itself: a patch's removed and added lines, a deployment row, or an audit record. If the evidence does not quote the old value, the package says so rather than inventing one.
12. **Write the four things a person needs.** Risks with likelihood, impact and mitigation. Impact from the dependency graph, the severity and the day the failure started. Checks that use the same metric and limit the alert used. A rollback with its trigger and its time.
13. **Bind it.** The change id is a hash of the steps, risks, checks and way back. Edit the package after a decision and the decision no longer matches it.
14. **Stop.** The package ends as pending, and `approval.apply()` exists only to raise.
15. **Record a decision.** A person writes one file. The gate refuses a mismatched change id, an automated decider, an approval that does not say the risks were read, and a decision dated before the package.
16. **A person applies it.** An approval produces a change ticket. The guard that makes the agent read-only is still on, so no code path in the project can reach a platform.
