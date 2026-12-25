"""The human approval gate.

The agent prepares a package. A person reads it and decides. Nothing else happens: there is no code
in this project that changes a platform, and apply() below exists only to refuse.

A decision is bound to one exact change by its change id, which is a hash of everything a person is
approving. If the package is edited after the decision, the id no longer matches and the decision is
refused. A decision that names the agent itself as the decider is refused too.
"""
import hashlib
import json
from datetime import datetime, timezone

SCHEMA = "faultline.approval/1"
DECISIONS = ("approve", "reject", "send_back")
REQUIRED = ("change_id", "decision", "decided_by", "role", "decided_at", "understood_risks")
# A decision has to come from a person. These words in the decider's name mean it did not.
AUTOMATED = ("faultline", "agent", "bot", "model", "assistant", "automation", "script", "llm", "gpt", "ai ")


class GateClosed(RuntimeError):
    """Something tried to apply a change. FaultLine never does."""


class DecisionInvalid(ValueError):
    """A decision file that cannot be honoured."""


def _canonical(plan):
    """Everything a person is approving, in one stable string."""
    body = {k: plan.get(k) for k in ("kind", "change", "alternatives", "risks", "impact", "validation", "rollback", "incident", "would_be")}
    return json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def change_id(plan):
    return "CH-" + hashlib.sha256(_canonical(plan).encode("utf-8")).hexdigest()[:10]


def package(plan, now=None):
    """The thing a person signs: one change, its risks, its checks and its way back."""
    created = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "schema": SCHEMA,
        "change_id": change_id(plan),
        "incident": plan.get("incident"),
        "created_at": created,
        "agent_version": plan.get("agent_version"),
        "kind": plan.get("kind"),
        "title": plan.get("title"),
        "summary": plan.get("summary"),
        "would_be": plan.get("would_be"),
        "change": plan.get("change"),
        "alternatives": plan.get("alternatives") or [],
        "risks": plan.get("risks") or [],
        "impact": plan.get("impact"),
        "validation": plan.get("validation"),
        "rollback": plan.get("rollback"),
        "missing_evidence": plan.get("missing_evidence") or [],
        "decision": {"state": "pending", "options": list(DECISIONS)},
        "applied": False,
        "how_to_decide": ("Write a decision file and pass it to `python -m faultline remediate --decision FILE`. "
                          "It must name this change id, the person deciding, their role, the time, and that they read the risks. "
                          "Approving records a ticket for a person to carry out. It does not apply anything."),
    }


def _read(path):
    try:
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        raise DecisionInvalid(f"no decision file at {path}")
    except json.JSONDecodeError as exc:
        raise DecisionInvalid(f"the decision file is not valid JSON: {exc}")


def load_decision(path, pkg):
    """Read and check a person's decision against the package it names."""
    said = _read(path)
    missing = [k for k in REQUIRED if k not in said]
    if missing:
        raise DecisionInvalid("the decision is missing: " + ", ".join(missing))
    if said["change_id"] != pkg["change_id"]:
        raise DecisionInvalid(f"this decision is for {said['change_id']}, but the package is {pkg['change_id']}. "
                              "The package may have changed since it was approved; read it again.")
    if said["decision"] not in DECISIONS:
        raise DecisionInvalid(f"decision must be one of {', '.join(DECISIONS)}")
    name = str(said["decided_by"]).strip()
    if not name:
        raise DecisionInvalid("the decision does not name the person who made it")
    if any(word in name.lower() for word in AUTOMATED):
        raise DecisionInvalid(f"{name!r} reads as an automated decider. The approval gate is for a person.")
    if said["decision"] == "approve" and said["understood_risks"] is not True:
        raise DecisionInvalid("approval must state that the risks were read: understood_risks must be true")
    try:
        decided = datetime.strptime(str(said["decided_at"]), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        created = datetime.strptime(pkg["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise DecisionInvalid("times must look like 2026-12-25T12:00:00Z")
    if decided < created:
        raise DecisionInvalid("the decision is dated before the package was written")
    return {"change_id": said["change_id"], "decision": said["decision"], "decided_by": name,
            "role": str(said.get("role", "")).strip(), "decided_at": said["decided_at"],
            "understood_risks": bool(said["understood_risks"]), "note": str(said.get("note", "")).strip()}


def record(pkg, decision):
    """Write the decision into the package. It records a state; it does not execute anything."""
    state = {"approve": "approved", "reject": "rejected", "send_back": "sent_back"}[decision["decision"]]
    return {"schema": SCHEMA, "change_id": pkg["change_id"], "incident": pkg["incident"], "state": state,
            "decision": decision, "applied": False,
            "executed_by": "a person, outside this agent" if state == "approved" else "nobody",
            "what_happens_next": ("a person carries out the change in the ticket below, and only they can"
                                  if state == "approved" else
                                  "the change is not made; the diagnosis stands" if state == "rejected" else
                                  "more evidence is collected, then the incident is diagnosed again")}


def apply(*_args, **_kwargs):
    """There is no apply path in FaultLine, by design. This exists so that trying is loud."""
    raise GateClosed("FaultLine does not apply changes. An approved package is a ticket for a person; "
                     "the read-only guard in faultline/guard.py also blocks writes at the process level.")


def ticket(pkg, rec):
    """The work order for the person who approved. It is instructions for a human, not for this agent."""
    if rec["state"] != "approved":
        return f"# {pkg['incident']}: {rec['state'].replace('_', ' ')}\n\nNo change is made. Decided by {rec['decision']['decided_by']} at {rec['decision']['decided_at']}.\n"
    out = []
    say = out.append
    say(f"# Change ticket: {pkg['title']}\n")
    say(f"**{pkg['change_id']}**, approved by {rec['decision']['decided_by']} ({rec['decision']['role']}) at {rec['decision']['decided_at']}.\n")
    say(f"Incident: {pkg['incident']}. Diagnosis: {pkg['summary']}\n")
    say("## Do this\n")
    for n, step in enumerate(pkg["change"]["do"], 1):
        say(f"{n}. {step}")
    say("\n## Then check\n")
    for c in pkg["validation"]["checks"]:
        say(f"- {c['check']}: {c['how']}. Expected: {c['expected']}")
    say(f"\nWatch for {pkg['validation']['watch']}.\n")
    say("## If it goes wrong\n")
    say(f"{pkg['rollback']['how']}. Undo it if: " + "; ".join(pkg["rollback"]["trigger"]) + ".\n")
    say("---\nThis ticket was written by FaultLine and carried out by a person. FaultLine applied nothing.")
    return "\n".join(out) + "\n"


def markdown(pkg, rec=None):
    """The package as a person reads it."""
    out = []
    say = out.append
    say(f"# Approval needed: {pkg['incident']}\n")
    say(f"**Change {pkg['change_id']}** · written {pkg['created_at']} · "
        f"state: **{(rec or pkg['decision'])['state']}**\n")
    say(f"### {pkg['title']}\n")
    say(f"{pkg['summary']}\n")
    if pkg.get("would_be"):
        lead = pkg["would_be"]
        say(f"> **The change this would have proposed, and does not:** {lead['kind']}, first step "
            f"\"{lead['first_step']}\". {lead['why_not_yet']}\n")
    say("## What you are approving\n")
    for n, step in enumerate(pkg["change"]["do"], 1):
        say(f"{n}. {step}")
    if pkg["change"]["why"]:
        say(f"\nBecause: {pkg['change']['why']}" + (" " + " ".join(f"[{i}]" for i in pkg["change"]["evidence"])
                                                    if pkg["change"].get("evidence") else ""))
    if pkg["change"]["where"]:
        say("\nIn:\n")
        for w in pkg["change"]["where"]:
            say(f"- `{w['source']}` {w['locator']}: `{w['quote'][:200].replace(chr(10), ' ')}`")

    say("\n## What could go wrong\n\n| Risk | Likelihood | Impact | Mitigation |\n|---|---|---|---|")
    for r in pkg["risks"]:
        say(f"| {r['risk']} | {r['likelihood']} | {r['impact']} | {r['mitigation']} |")

    i = pkg["impact"] or {}
    say("\n## What it touches\n")
    say(f"- In the path: {', '.join(i.get('steps') or []) or 'unknown'}")
    say(f"- Incident severity: {i.get('severity') or 'unknown'}")
    say(f"- Rows named in the evidence: {i.get('records')}")
    say(f"- Data correction: {i.get('correction')}")

    say("\n## How we will know it worked\n")
    for c in pkg["validation"]["checks"]:
        say(f"- **{c['check']}.** {c['how']}. Expected: {c['expected']}")
    say(f"\nWatch for {pkg['validation']['watch']}. Abort if: " + "; ".join(pkg["validation"]["abort_if"]) + ".")

    say("\n## How to undo it\n")
    say(f"{pkg['rollback']['how']}. Takes {pkg['rollback']['time']}.")

    if pkg["missing_evidence"]:
        say("\n## Still missing\n")
        for g in pkg["missing_evidence"]:
            say(f"- {g}")

    say("\n## Decision\n")
    if rec:
        d = rec["decision"]
        say(f"**{rec['state'].replace('_', ' ')}** by {d['decided_by']} ({d['role']}) at {d['decided_at']}."
            + (f" Note: {d['note']}" if d["note"] else ""))
        say(f"\n{rec['what_happens_next'].capitalize()}. FaultLine applied nothing.")
    else:
        say("**Pending.** Approve, reject, or send back for more evidence.\n")
        say(pkg["how_to_decide"])
    return "\n".join(out) + "\n"
