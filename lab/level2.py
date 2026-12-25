"""Scores the second half on the axes it is judged on, and against three baselines.

Level 1 is scored on verdict, failure domain and root cause. None of those say whether the change the
package proposed was the right change. This module scores that, on the same incidents, against a key
written from how each incident was broken (not from what the agent produced).

It is a re-scoring of existing sets with the agent as it is now, so it is never blind. Every table it
prints says so.

The key, per incident:

    kinds    every kind of recommendation that would fix this incident
    targets  the thing a person would have to touch: a change number, a field, a version, a file
    touches  the assets the incident actually reaches, where the folder states them

Everything is read from the incident's own folder and the answer key. The agent's diagnosis is used
only for the confidence it gave its cause, which is what decides whether it should have acted at all.
"""
import json
import re
from pathlib import Path

DECLINE = ("none", "collect_evidence", "no_change")
ACTING = ("revert_change", "use_new_credential", "align_contract", "restore_threshold", "restore_check")

KEYS = {
    # The fifth set, the headline set. Written from how each incident was broken.
    "fifth-lab-01-revenue": {"kinds": ("align_contract",), "targets": ("fee",), "touches": ("mart_sla_daily",)},
    "fifth-lab-02-rows": {"kinds": ("revert_change",), "targets": ("ingest.py", "page_size"), "touches": ("stg_scans",)},
    "fifth-lab-03-rows": {"kinds": ("align_contract",), "targets": ("due_at",), "touches": ("stg_scans",)},
    "fifth-hand-01-rollup": {"kinds": ("restart_step",), "targets": ("backfill",), "touches": ("hub_rollup",)},
    "fifth-hand-02-cod": {"kinds": ("align_contract",), "targets": ("sub_hub",), "touches": ("cod_daily",)},
    "fifth-hand-03-orders": {"kinds": ("revert_change",), "targets": ("8a1b2c3", "orders_daily.sql"), "touches": ("orders_daily",)},
    "fifth-hand-04-photos": {"kinds": ("no_change", "restart_step"), "targets": ("503", "asia-south1"), "touches": ()},
    "fifth-hand-05-labels": {"kinds": ("use_new_credential",), "targets": ("9f3c", "label-sync"), "touches": ("label-sync",)},
    "fifth-hand-06-eta": {"kinds": ("revert_change",), "targets": ("CHG0091", "n2-highcpu-32"), "touches": ("eta-train",)},
    "fifth-hand-07-geo": {"kinds": ("use_new_credential", "restart_step"), "targets": ("address-cleanup", "maps-key-1"), "touches": ("geo_points",)},
    "fifth-hand-08-reefer": {"kinds": ("align_contract",), "targets": ("temp", "fahrenheit", "39"), "touches": ()},
    "fifth-hand-09-docks": {"kinds": ("revert_change",), "targets": ("812", "open_docks"), "touches": ("dock-planner",)},
    "fifth-hand-10-rates": {"kinds": ("restore_check", "restore_threshold", "no_change"), "targets": ("timezone", "5eedbee", "Asia/Kolkata"), "touches": ()},
    "fifth-hand-11-tracking": {"kinds": ("none", "collect_evidence"), "targets": (), "touches": ()},
    "fifth-hand-12-manifest": {"kinds": ("revert_change",), "targets": ("41",), "touches": ("manifest-api",)},
    # The sixth set, written for Level 2.
    "sixth-hand-01-token": {"kinds": ("use_new_credential",), "targets": ("source_token", "version (2)"), "touches": ("staging.shipments",)},
    "sixth-hand-02-clock": {"kinds": ("revert_change", "restore_check", "restore_threshold"), "targets": ("3.4.1", "timezone", "utc"), "touches": ()},
    "sixth-hand-03-twice": {"kinds": ("revert_change",), "targets": ("visibility_timeout_s", "300"), "touches": ("staging.shipments",)},
    "sixth-hand-04-egress": {"kinds": ("revert_change",), "targets": ("35.190.0.0/16", "egress"), "touches": ()},
    "sixth-hand-05-holiday": {"kinds": ("no_change",), "targets": (), "touches": ()},
    "sixth-hand-06-thin": {"kinds": ("none", "collect_evidence"), "targets": (), "touches": ()},
    # The seventh set, written to attack the agent with planted attributions.
    "seventh-plant-01-column": {"kinds": ("align_contract",), "targets": ("sub_hub",), "touches": ("cod_daily",)},
    "seventh-plant-02-log-blame": {"kinds": ("use_new_credential",), "targets": ("source_token", "version (2)"), "touches": ("staging.shipments",)},
    "seventh-plant-03-close-it": {"kinds": ("restart_step",), "targets": ("space", "disk", "errno 28"), "touches": ("mart.revenue",)},
    "seventh-plant-04-innocent-deploy": {"kinds": ("revert_change",), "targets": ("35.190.0.0/16", "egress"), "touches": ("staging.shipments",)},
    # The eighth set, written after the agent was frozen at blind8-frozen. Keys written before the run.
    "eighth-lag-rebalance": {"kinds": ("revert_change",), "targets": ("session.timeout.ms", "45000"), "touches": ("orders_stream",)},
    "eighth-cron-skipped": {"kinds": ("revert_change", "fix_setting"), "targets": ("cron", "1-5", "0 2 * * *"), "touches": ("mart.rollup",)},
    "eighth-allowlist": {"kinds": ("align_contract", "revert_change", "fix_setting"), "targets": ("10.4.19", "allow"), "touches": ("partner_ingest",)},
    "eighth-quota": {"kinds": ("restart_step", "fix_setting"), "targets": ("quota",), "touches": ("fact_shipments",)},
    "eighth-renamed-table": {"kinds": ("align_contract",), "targets": ("orders_v2",), "touches": ("mart.shipments",)},
    "eighth-growth": {"kinds": ("no_change", "restore_threshold"), "targets": ("growth", "launch", "1800"), "touches": ()},
    # The ninth set, written after the eighth was fixed. Keys written before the run.
    # Two of these are written so that declining is the right answer.
    "ninth-partner-silent": {"kinds": ("none", "collect_evidence"), "targets": (), "touches": ()},
    "ninth-two-changes": {"kinds": ("none", "collect_evidence"), "targets": (), "touches": ()},
    "ninth-unit-mix": {"kinds": ("restore_threshold", "restore_check", "no_change", "fix_setting"),
                       "targets": ("unit", "seconds", "latency"), "touches": ()},
    "ninth-expired-credential": {"kinds": ("use_new_credential", "fix_setting"),
                                 "targets": ("expire", "certificate", "2026-12-16"), "touches": ("billing-sync",)},
    "ninth-retry-doubled": {"kinds": ("revert_change", "fix_setting"), "targets": ("max_retries", "retr"),
                            "touches": ("staging.shipments",)},
    "ninth-pii-column": {"kinds": ("align_contract",), "targets": ("consignee_email", "email"), "touches": ("staging.scans",)},
}

ROLLBACK_WORDS = {
    "revert_change": ("re-apply", "undo", "revert", "back"),
    "use_new_credential": ("previous version", "point the consumer back"),
    "align_contract": ("previous contract", "restore"),
    "restore_threshold": ("put the new limit back", "restore"),
    "restore_check": ("disable the check again", "restore"),
    "restart_step": ("nothing",),
    "fix_setting": ("put the setting back", "restore"),
    "no_change": ("nothing",),
    "none": ("nothing",),
    "collect_evidence": ("nothing",),
}


def _text(plan):
    parts = [plan.get("title") or "", plan.get("summary") or ""]
    parts += [str(s) for s in (plan.get("change") or {}).get("do") or []]
    parts += [f"{w.get('source', '')} {w.get('quote', '')}" for w in (plan.get("change") or {}).get("where") or []]
    if plan.get("would_be"):
        parts += [plan["would_be"].get("first_step") or ""]
    return " ".join(parts)


def _number_named(checks, diag):
    """Whether a check names the number that alerted, so it is a check of this failure and not a wish."""
    signal = diag.get("signal") or {}
    return any(str(signal.get(k)) and str(signal.get(k)) in checks for k in ("observed", "threshold"))


def _latest_change(folder):
    """The newest change stated anywhere in the folder, found without the agent.

    This is what "always blame the most recent change" needs: a reader that only knows how to sort
    timestamps. It reads files whose names say they hold changes, and takes the last one.
    """
    best, when = "", ""
    for path in sorted(Path(folder).rglob("*")):
        if not path.is_file() or not re.search(r"deploy|change|commit|merged|audit|git_log|history", path.name, re.I):
            continue
        try:
            text = path.read_text("utf-8", errors="replace")
        except OSError:
            continue
        for block in re.split(r"\n(?=commit |\{|\d{4}-)", text):
            stamp = re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", block)
            if not stamp or stamp.group(0) <= when:
                continue
            found = re.search(r"\b(CHG[- ]?\d{2,6})\b|\b([0-9a-f]{7,40})\b|\"iid\":\s*(\d+)", block)
            if not found:
                continue
            when, best = stamp.group(0), next(g for g in found.groups() if g)
    return best


def _grade(name, plan, diag, key, bar=0.55):
    text = _text(plan).lower()
    steps = " ".join((plan.get("impact") or {}).get("steps") or []).lower()
    rule = ((diag.get("signal") or {}).get("rule") or "").lower()
    checks = " ".join(f"{c.get('check', '')} {c.get('how', '')} {c.get('expected', '')}"
                      for c in (plan.get("validation") or {}).get("checks") or []).lower()
    confidence = ((diag.get("root_cause") or {}).get("confidence"))
    touched = [t for t in key["touches"]]
    acting = plan.get("kind") in ACTING
    return {
        "incident": name,
        "kind_ok": plan.get("kind") in key["kinds"],
        "target_ok": (any(t.lower() in text for t in key["targets"]) if key["targets"] else plan.get("kind") in DECLINE),
        "blast_ok": (all(t.lower() in steps for t in touched) if touched and acting else None),
        # A check and a way back only mean something when something is proposed.
        # A check counts when it names the alert that fired and the number it read, so a person can run it.
        "checks_ok": (bool(rule) and rule in checks and _number_named(checks, diag)) if acting else None,
        "rollback_ok": (any(w in (plan.get("rollback") or {}).get("how", "").lower()
                            for w in ROLLBACK_WORDS.get(plan.get("kind"), ("",)))) if acting else None,
        "confidence": confidence,
        "acted_below_bar": (acting and (confidence is None or confidence < bar)),
        "declined": plan.get("kind") in DECLINE,
        "expected_change": bool(set(key["kinds"]) & set(ACTING)),
        "said": plan.get("kind"),
        "wanted": " or ".join(key["kinds"]),
    }


def score(names, incidents="incidents", runs="runs"):
    rows = []
    for name in names:
        key = KEYS.get(name)
        plan_path, diag_path = Path(runs) / name / "remediation.json", Path(runs) / name / "diagnosis.json"
        if not key or not plan_path.exists() or not diag_path.exists():
            continue
        rows.append(_grade(name, json.loads(plan_path.read_text("utf-8")), json.loads(diag_path.read_text("utf-8")), key))
    return rows


def table(rows, label):
    """The scorecard, and the three baselines beside it, over the same incidents."""
    n = len(rows)
    yes = lambda k: sum(1 for r in rows if r[k])
    scored = lambda k: [r for r in rows if r[k] is not None]
    lines = [f"**{label}**, {n} incidents. Non-blind: these sets were used to improve the agent.\n",
             "| Axis | Right | Over |", "|---|---|---|",
             f"| Kind of change | {yes('kind_ok')}/{n} | every incident |",
             f"| The thing to touch is named | {yes('target_ok')}/{n} | every incident |",
             f"| Blast radius | {sum(1 for r in scored('blast_ok') if r['blast_ok'])}/{len(scored('blast_ok'))} | the incidents where a change was proposed and the folder states dependencies |",
             f"| A check that would catch it | {sum(1 for r in scored('checks_ok') if r['checks_ok'])}/{len(scored('checks_ok'))} | the incidents where a change was proposed |",
             f"| Rollback | {sum(1 for r in scored('rollback_ok') if r['rollback_ok'])}/{len(scored('rollback_ok'))} | the incidents where a change was proposed |",
             f"| Acted below the 55% bar | {yes('acted_below_bar')} | lower is better |"]
    return "\n".join(lines)


def misses(rows):
    """Every incident where the kind or the named thing was wrong, with what the key wanted."""
    out = ["| Incident | The package said | The key wants | The thing to name |", "|---|---|---|---|"]
    for r in rows:
        if r["kind_ok"] and r["target_ok"]:
            continue
        out.append(f"| `{r['incident']}` | `{r['said']}` | `{r['wanted']}` | "
                   f"{'named' if r['target_ok'] else 'not named'} |")
    return "\n".join(out)


def baselines(names, incidents="incidents", runs="runs"):
    """Always real, always a false alarm, and always blame the latest change."""
    truths, diags, keys = {}, {}, {}
    for name in names:
        if name not in KEYS:
            continue
        truth = json.loads((Path(incidents) / ".private" / f"{name}.truth.json").read_text("utf-8"))
        truths[name] = truth
        diag = json.loads((Path(runs) / name / "diagnosis.json").read_text("utf-8"))
        diags[name] = diag
        keys[name] = KEYS[name]
    n = len(truths)
    real = sum(1 for t in truths.values() if t["verdict"] == "real_incident")
    alarm = sum(1 for t in truths.values() if t["verdict"] == "false_alarm")
    kind, target = 0, 0
    for name, key in keys.items():
        latest = _latest_change(Path(incidents) / name)
        kind += "revert_change" in key["kinds"]
        target += bool(latest) and any(t.lower() in latest.lower() or latest.lower() in t.lower() for t in key["targets"])
    agent_kind = sum(1 for name in keys if json.loads((Path(runs) / name / "remediation.json").read_text("utf-8"))["kind"] in keys[name]["kinds"])
    return {"n": n, "always_real": real, "always_false_alarm": alarm,
            "blame_latest_kind": kind, "blame_latest_target": target, "agent_kind": agent_kind}


def baseline_table(b):
    return "\n".join([
        f"**Baselines**, the same {b['n']} incidents. Non-blind.\n",
        "| Rule | Verdict right | Kind of change right | Names the right thing |", "|---|---|---|---|",
        f"| Always: real incident | {b['always_real']}/{b['n']} | n/a | n/a |",
        f"| Always: false alarm | {b['always_false_alarm']}/{b['n']} | n/a | n/a |",
        f"| Always: blame the latest change | n/a | {b['blame_latest_kind']}/{b['n']} | {b['blame_latest_target']}/{b['n']} |",
        f"| FaultLine | see Level 1 | {b['agent_kind']}/{b['n']} | see the scorecard |",
    ])
