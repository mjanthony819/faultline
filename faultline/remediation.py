"""Turns a diagnosis into a change a person can approve, and stops there.

The diagnosis says what went wrong and why. This module says what to do about it: the exact change,
where it goes, what could go wrong, what it touches, how to prove it worked and how to undo it.

The rules here are keyed on the *kind* of cause (a change was made, the incoming data moved, a step
failed, the alert rule moved, nothing is wrong), never on a particular incident. Any incident that
produces one of those kinds gets its recommendation from the same template.

Nothing in this module applies anything. A recommendation is a document until a person approves it,
and even then the change is made by a person outside this agent. See faultline/approval.py.
"""
import json
import re

from . import __version__
from .reasoning import KNOW

SCHEMA = "faultline.remediation/1"

# The kind of change a diagnosis calls for. This is the whole decision table.
BY_CAUSE = {"change": "revert_change", "source_change": "align_contract", "condition": "restart_step",
           "setting": "fix_setting", "expiry": "use_new_credential"}

# How long to watch after a change before calling it good, and how far a number may move before the
# change is undone. Both are settings, kept in knowledge.json beside the rest of the configuration.
WATCH_RUNS = KNOW.get("remediation", {}).get("watch_runs", 2)
ABORT_MARGIN = KNOW.get("remediation", {}).get("abort_margin", 0.1)

ESSENCE = ("A change caused this. ", "The incoming data changed: ", "A setting disagrees with this failure: ",
           "Unusual activity came just before this: ",
           "The failure began here: ", "A change that was announced beforehand took effect: ")

# The kinds that touch a platform, and so need the cause to clear a bar before one is proposed.
ACTING = ("revert_change", "use_new_credential", "align_contract", "restore_threshold", "restore_check")
CHANGE_AT = KNOW.get("remediation", {}).get("change_at", 0.55)


def _cited(report, ids):
    """The evidence items behind a claim, in report order."""
    out, evidence = [], report.get("evidence") or {}
    for i in ids or []:
        item = evidence.get(i)
        if item:
            out.append({"id": i, "source": item["source"], "locator": item["locator"], "quote": item["quote"]})
    return out


def _essence(statement):
    """The cause statement without the sentence the report uses to introduce it."""
    text = str(statement or "").strip()
    for opening in ESSENCE:
        if text.startswith(opening):
            text = text[len(opening):]
            break
    text = " ".join(text.split())
    return text if len(text) <= 110 else text[:107].rstrip(" ,;:.") + "..."


def _backticked(text):
    """The specific names a sentence points at, such as `due_at`."""
    return [w.strip() for w in re.findall(r"`([^`]{1,80})`", text or "") if w.strip()]


def _unescape(quote):
    """A patch can also arrive escaped inside a JSON string, which is how a merge request keeps it."""
    return (quote or "").replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t")


def _diff(quote):
    """Removed and added lines, when the cited text is a patch."""
    text = _unescape(quote)
    minus = [l[1:].strip() for l in text.splitlines() if l.startswith("-") and not l.startswith("---") and l[1:].strip()]
    plus = [l[1:].strip() for l in text.splitlines() if l.startswith("+") and not l.startswith("+++") and l[1:].strip()]
    return minus, plus


def _before_after(quote):
    """What the change moved, as (what, before, after), read from the change itself.

    A patch gives lines. A deployment row or an audit record gives 'image tag 41 -> 42' or
    'timeout_s = 10' style text. When neither is there, nothing is returned and the plan says so.
    """
    minus, plus = _diff(quote)
    if minus and plus:
        return None, minus[0], plus[0]
    pair = re.search(r"([\w ._/-]{0,40}?)\s*([\w.\-/:=\"]+)\s*(?:->|\u2192|became|changed to)\s*([\w.\-/:=\"]+)", _unescape(quote))
    if pair:
        return (pair.group(1).strip(" ,;`"), pair.group(2).strip('"`'), pair.group(3).strip('"`'))
    return None, None, None


def _patched_file(quote):
    """The file a patch changes, from its own header, for when the evidence wraps a patch inside a record."""
    found = re.search(r"---\s+a/(\S+)", _unescape(quote))
    return found.group(1) if found else ""


# An object that moved: "<name> renamed to <name>" or "<name> moved to <name>". A diff that says "replaced by"
# is not this, and a change that only renames a variable is not either.
RENAMED = re.compile(r"\b[\w.$-]+\s+(?:was\s+)?(?:renamed|moved)\s+to\s+[\w.$-]+|\brenamed\s+to\b", re.I)


def _named_field(statement):
    """The field a cause statement names, when it says "field sub_hub appeared" without quoting it."""
    found = re.search(r"\b(?:field|column)\s+`?([A-Za-z_][\w.\[\]]*)`?", statement or "")
    return found.group(1) if found else ""


def _change_id(ref, item):
    """The number a person would use to find the change again: a change request, a merge request, a ticket."""
    if re.fullmatch(r"\d{2,6}", str(ref or "")):
        return str(ref)
    text = f"{ref or ''} {_unescape(item.get('quote'))[:400]}"
    for pattern in (r"\b(CHG[-\s]?\d{2,6})\b", r"\b(?:iid|change|number|cr|ticket)\D{0,4}(\d{2,6})\b"):
        found = re.search(pattern, text, re.I)
        if found:
            return found.group(1)
    return ""


def _mechanism(item, report):
    """How the change was made, because a rollback is done differently for a commit, a deployment or a setting."""
    source, locator, quote = (item.get("source") or "").lower(), item.get("locator") or "", item.get("quote") or ""
    if locator.startswith("@") or re.search(r"\bcommit [0-9a-f]{7,40}\b|^Author:|diff --git|\"(?:iid|merge_request)\"", quote, re.I | re.M):
        return "commit"
    if re.search(r"rotat\w*|revok\w*|disable\w*key|credential|secret", quote, re.I):
        return "credential"
    if "deploy" in source or re.search(r"\b(image|version|revision|tag|rollout)\b", quote, re.I):
        return "deploy"
    return "setting"


def _service(item, steps):
    """Which service or step a deployment row is about, read from the row itself."""
    quote = item.get("quote") or ""
    fields = [f.strip() for f in quote.split(",") if f.strip()]
    if len(fields) >= 2 and re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,}", fields[1]):
        return fields[1]
    named = re.search(r"\b([a-z][\w.-]{2,})\s*:\s*(?:image|version|revision|tag)", quote, re.I)
    if named:
        return named.group(1)
    return (steps or ["the service"])[0]


def _row_count(quote):
    """A count of rows, records or lines that a piece of evidence states. Nothing else counts as one."""
    found = [int(n.replace(",", "")) for n in re.findall(
        r"(\d[\d,]*)\s*(?:rows?|records?|lines?|documents?|files?)", quote or "", re.I)]
    found += [int(n.replace(",", "")) for n in re.findall(
        r"(?:rows?|records?|lines?)\s*[=:]\s*(\d[\d,]*)", quote or "", re.I)]
    return max(found) if found else None


def _day(text):
    m = re.search(r"(\d{4}-\d{2}-\d{2})", text or "")
    return m.group(1) if m else None


def kind_of(report):
    """Which kind of recommendation this diagnosis calls for."""
    verdict, root = report.get("verdict") or {}, report.get("root_cause")
    if verdict.get("decision") == "false_alarm":
        return "no_change"
    if verdict.get("kind") == "planned":
        return "no_change"
    if verdict.get("kind") == "monitor":
        return "restore_check"
    if verdict.get("kind") == "rule":
        return "restore_threshold"
    if not root:
        return "none"
    return BY_CAUSE.get(root.get("type"), "none")


def _where(report, ids):
    """Files and places a change would touch, taken from the cited evidence."""
    out, seen = [], set()
    for item in _cited(report, ids):
        key = (item["source"], item["locator"])
        if key in seen:
            continue
        seen.add(key)
        out.append({"source": item["source"], "locator": item["locator"], "quote": item["quote"][:240]})
    return out


def _impact(report, ids):
    """What the change touches, from the dependency graph and the signal."""
    dep = report.get("dependencies") or {}
    signal = report.get("signal") or {}
    quoted = " ".join(i["quote"] for i in _cited(report, ids))
    onset = _day(signal.get("time") or "")
    steps = [str(s) for s in dict.fromkeys(list(dep.get("trouble_starts_at") or []) + list(dep.get("affected") or []))]
    records = _row_count(quoted)
    return {
        "steps": steps,
        "severity": (report.get("severity") or {}).get("level"),
        "records": f"about {records:,}" if records else "not stated in the evidence",
        "correction": (f"re-run the affected day from {onset} and check the tables it fills" if onset
                       else "re-run the affected step and check the tables it fills"),
        "path": dep.get("path") or [],
    }


def _validation(report, ids):
    """How to prove the change worked, in checks a person can run."""
    signal = report.get("signal") or {}
    rule = signal.get("rule") or "the alert"
    observed, threshold = signal.get("observed"), signal.get("threshold")
    usual = (f"back inside the range it held before the failure (it read {observed} against a limit of {threshold})"
             if observed is not None and threshold is not None else "back inside the range it held before the failure")
    cited = [i["id"] for i in _cited(report, ids)][:4]
    return {
        "checks": [
            {"check": "The step that failed runs to the end", "how": "re-run it for the same day or partition, by hand",
             "expected": "it exits cleanly and logs no new error of the same kind", "evidence": cited},
            {"check": "The number that alerted returns to normal", "how": "read the same metric or table after the run",
             "expected": usual, "evidence": cited},
            {"check": f"The alert {rule!r} stops firing", "how": "watch the next scheduled runs",
             "expected": f"no repeat for {WATCH_RUNS} consecutive runs", "evidence": []},
        ],
        "watch": f"{WATCH_RUNS} consecutive scheduled runs after the change",
        "abort_if": ["a new error appears in the same step", "downstream row counts fall further",
                     f"the alerted number moves more than {int(ABORT_MARGIN * 100)}% away from its usual range"],
    }


def _rollback(ids, how, takes="one change plus one run, under 15 minutes"):
    return {"how": how, "trigger": ["any check in the validation section fails",
                                    "a new failure appears downstream within the watch window"],
            "time": takes,
            "data": "the change itself destroys nothing; if rows were rejected at the boundary, re-run from the last good file",
            "evidence": list(ids)[:4]}


def _risk(text, likelihood, impact, mitigation, evidence=()):
    return {"risk": text, "likelihood": likelihood, "impact": impact, "mitigation": mitigation, "evidence": list(evidence)}


def build(report):
    """The recommendation for one diagnosis, with the bar that stops a weak diagnosis from acting.

    A change to a platform is proposed only when the cause clears CHANGE_AT. Below it the package
    asks for the evidence that would settle the question, and keeps the change it would have made
    in the package as something to look at, not something to approve.
    """
    plan = _plan(report)
    root = report.get("root_cause") or {}
    if plan["kind"] in ACTING and (root.get("confidence") is None or root.get("confidence") < CHANGE_AT):
        return _decline(plan, report)
    return plan


def _gaps_for(report, plan):
    """The evidence that would settle this, named. The report's own gaps first, then what this plan needed."""
    gaps = [g for g in (report.get("missing_evidence") or []) if g]
    if plan.get("note"):
        gaps.append("The value the change replaced, read from the change record itself (" + str(plan["note"]).rstrip(".") + ").")
    if len(plan.get("evidence") or []) < 2:
        gaps.append("A second source that ties this change to the failure: the failing run's own logs, or the previous "
                    "version run on the same input.")
    if not gaps:
        gaps.append("The change record's own diff, and the failing run's logs from the same hour.")
    return list(dict.fromkeys(gaps))


def _decline(plan, report):
    """Turn a change that rests on a weak cause into a request for the evidence that would settle it."""
    confidence = (report.get("root_cause") or {}).get("confidence")
    gaps, ids = _gaps_for(report, plan), list(plan["change"].get("evidence") or [])
    out = dict(plan)
    out["kind"] = "collect_evidence"
    out["would_be"] = {
        "kind": plan["kind"], "title": plan["title"],
        "first_step": (plan["change"]["do"] or [""])[0],
        "why_not_yet": (f"The cause is named with {confidence:.0%} confidence" if confidence is not None
                        else "The cause is not named with a confidence at all")
        + f", below the {CHANGE_AT:.0%} this project requires before it proposes a change to a platform.",
    }
    out["title"] = "Collect the evidence that would settle this, before changing anything"
    out["summary"] = ("The evidence points at a cause, but not firmly enough to change a platform on. "
                      "The change that would follow from it is recorded below as a lead, not as a proposal. "
                      "Each item of missing evidence is named, so the next step is a specific ask rather than another look.")
    out["change"] = {"do": [f"Collect: {g}" for g in gaps] +
                           ["Run `python -m faultline remediate` again on the same folder with that evidence in it",
                            "Only then consider the change this package would have proposed"],
                     "where": plan["change"].get("where") or [], "why": plan["change"].get("why") or "", "evidence": ids}
    out["alternatives"] = []
    out["risks"] = [_risk("acting on a cause this weak", "high", "high",
                          "wait for the evidence named above; a wrong revert costs more than a day of delay", ids),
                    _risk("the incident continues while the evidence is collected", "high", "medium",
                          "mitigate without changing the pipeline: restart the failed step, page the owner, or fail over", ids)]
    out["validation"] = {
        "checks": [{"check": f"The cause can be named at {CHANGE_AT:.0%} or better",
                    "how": "run the same investigation again with the collected evidence in the folder",
                    "expected": "the package proposes a change, or says again that it cannot", "evidence": []}],
        "watch": "one re-run of the investigation",
        "abort_if": ["the new evidence does not move the confidence at all"],
    }
    out["rollback"] = _rollback(ids, "nothing was changed, so there is nothing to undo", "none, there is nothing to undo")
    return out


def _plan(report):
    """The recommendation for one diagnosis. Pure: it reads the report and returns a document."""
    kind = kind_of(report)
    root = report.get("root_cause")
    verdict = report.get("verdict") or {}
    ids = list((root or {}).get("evidence") or [])
    if not ids and verdict.get("reasons"):
        ids = list(verdict["reasons"][0].get("evidence") or [])
    gaps = list(report.get("missing_evidence") or [])
    cited = _cited(report, ids)
    # An object that was renamed or dropped upstream is followed, not reverted: the old name is gone.
    renamed = kind == "revert_change" and bool(RENAMED.search(" ".join(
        [(root or {}).get("statement") or ""] + [i["quote"] for i in cited])))
    if renamed:
        kind = "align_contract"
    plan = {"schema": SCHEMA, "incident": report.get("incident"), "agent_version": __version__,
            "diagnosis": {"verdict": verdict.get("decision"), "root_cause": (root or {}).get("statement"),
                          "confidence": (root or {}).get("confidence")},
            "kind": kind, "applied": False, "missing_evidence": gaps, "note": "",
            "impact": _impact(report, ids)}

    if kind == "use_new_credential" and (root or {}).get("type") == "expiry":
        # A credential that reached its own expiry date. Nothing was changed, so nothing is undone: the
        # certificate is renewed, and that is a change to a platform like any other.
        item = cited[0] if cited else {"source": "", "locator": "", "quote": ""}
        essence = _essence((root or {}).get("statement"))
        path = re.search(r"at (\S+?)(?: reached|$)", essence)
        date = re.search(r"(20\d\d-\d\d-\d\d)", essence)
        what = f"the certificate at {path[1]}" if path else "the certificate the consumer presents"
        plan.update({
            "title": "Renew the certificate that expired, then restart the consumer",
            "summary": ("The credential reached its expiry date and nobody changed anything, so there is no change to undo. "
                        "A restart on its own fails the same way. The certificate has to be renewed by whoever owns it, and that "
                        "is a change to a platform like any other: it needs a person, and it stops here until one signs."),
            "change": {"do": [f"Renew {what}" + (f", which expired on {date[1]}" if date else "") + ", with whoever owns it",
                              "Install the renewed certificate where the consumer reads it, keeping the same host and name",
                              "Restart the job so it presents the renewed certificate",
                              "Re-run the failed day",
                              "Check the next scheduled run"],
                       "where": _where(report, ids), "why": (root or {}).get("statement", ""), "evidence": ids},
            "alternatives": [{"title": "Wait for the owner to renew it and change nothing here",
                              "do": "page the certificate's owner, hold the job, and re-run when the renewed certificate is in place",
                              "tradeoff": "no change to this platform, but the job stays down until another team acts"},
                             {"title": "Point the consumer at a second endpoint that still has a valid certificate",
                              "do": "switch the host, if a second one exists, and watch it",
                              "tradeoff": "moves the failure rather than fixing it, and needs the same checks on the other side"}],
            "risks": [_risk("the renewed certificate has a different chain or host name than the consumer expects", "medium", "high",
                            "run the failed day by hand before letting the schedule continue", ids),
                      _risk("another consumer reads the same certificate file", "medium", "medium",
                            "list the consumers of this file before replacing it", ids),
                      _risk("the renewal waits on a third party and the outage lasts", "high", "medium",
                            "say so to whoever owns the pipeline, and give the expected time rather than a restart loop", ids)],
            "rollback": _rollback(ids, "keep the expired certificate file until the next scheduled run is green; nothing else changed"),
        })
    elif kind == "revert_change":
        item = cited[0] if cited else {"source": "", "locator": "", "quote": ""}
        what, before, after = _before_after(item["quote"])
        how = _mechanism(item, report)
        ref = str((root or {}).get("ref") or "")
        service = _service(item, plan["impact"]["steps"])
        sha = ref if re.fullmatch(r"[0-9a-f]{7,40}", ref) else (
            (re.search(r"\bcommit ([0-9a-f]{7,40})\b", item["quote"] or "") or [None, ""])[1]
            if re.search(r"\bcommit ([0-9a-f]{7,40})\b", item["quote"] or "") else "")
        if how == "credential":
            new = (re.search(r'"?new_version"?\s*[:=]\s*"?([\w.-]+)', item["quote"] or "") or [None, ""])[1]
            kept = re.search(r'"?previous_version_state"?\s*[:=]\s*"?(ENABLED|REVOKED)', item["quote"] or "", re.I)
            plan["kind"] = "use_new_credential"
            plan.update({
                "title": "Point the job at the new credential, and do not undo the rotation",
                "summary": ("A credential was rotated or revoked and the job still presents the old one. Undoing a rotation is "
                            "usually wrong: the old secret is meant to stop working. Move the consumer to the new one."),
                "change": {"do": [(f"Set the consumer to the new credential version ({new})" if new else
                                   "Set the consumer to the current credential version"),
                                  "Restart the job so it reads the new credential",
                                  "Re-run the failed day",
                                  "Check the next scheduled run"],
                           "where": _where(report, ids), "why": (root or {}).get("statement", ""), "evidence": ids},
                "alternatives": ([{"title": "Restore the old credential",
                                   "do": "re-enable the previous version, if the secret store still allows it",
                                   "tradeoff": "works in minutes, but re-opens a credential that was retired on purpose"}]
                                 if not kept or kept.group(1).upper() == "ENABLED" else
                                 [{"title": "Ask the owner to re-issue a credential for this consumer",
                                   "do": "get a credential scoped to this job rather than sharing the rotated one",
                                   "tradeoff": "cleaner separation, but it waits on another team"}]),
                "risks": [_risk("the new credential has narrower permissions than the old one", "medium", "medium",
                                "run the failed day by hand before letting the schedule continue", ids),
                          _risk("another consumer still uses the old version", "medium", "high",
                                "list the consumers of this secret before changing only one", ids),
                          _risk("the rotation also changed the host or path the credential is valid for", "low", "medium",
                                "compare the source URL in the config with the one the credential was issued for", ids)],
                "rollback": _rollback(ids, "point the consumer back at the previous version if the secret store still has it enabled",
                                      "one config change and a restart, under 10 minutes"),
            })
            plan["validation"] = _validation(report, ids)
            plan["evidence"] = cited
            return plan
        number = _change_id(ref, item)
        path = item.get("source") or ""
        if how == "commit" and sha:
            first = f"Revert commit {sha[:12]}"
        elif how == "deploy" and before:
            first = f"Roll {service} back to {before}"
        elif what and before:
            first = f"Set {what} back to {before}"
        elif before:
            target = _patched_file(item.get("quote")) or path
            first = (f"Put the removed line back in {target}: `{before}`" if target else f"Put `{before}` back")
        elif number:
            first = f"Revert change {number}" + (f" (its diff is in {path})" if path else "")
        else:
            first = "Put the change back the way it was"
        if not before and how != "commit":
            plan["note"] = ("The evidence does not quote the value from before the change, so whoever carries this out "
                            "has to read it from the change record itself before touching anything.")
        plan.update({
            "title": f"Undo the change: {_essence((root or {}).get('statement'))}" if _essence((root or {}).get("statement"))
                     else "Undo the change that caused this",
            "summary": "Revert the change that caused this, or restore the value it replaced, then re-run the affected step.",
            "change": {"do": [first,
                              ("Confirm the file matches the commit before it" if how == "commit" and not before else
                               "Confirm the file, image or setting is back to that value" if before else
                               "Confirm it matches its state before the change"),
                              "Re-run the affected step for the day that failed",
                              "Check the numbers, then let the next scheduled runs prove it"],
                       "where": _where(report, ids), "why": (root or {}).get("statement", ""), "evidence": ids},
            "alternatives": [{"title": "Keep the change and fix what it broke",
                              "do": (f"leave {after} in place and change what depends on it" if after else
                                     "leave the change in place and change what depends on it"),
                              "tradeoff": "keeps whatever the change was for, but needs a second change in a different place and takes longer to validate"}],
            "risks": [_risk("the reason the change was made comes back", "medium", "medium",
                            "read the commit message or ticket first; if the change fixed something real, use the alternative above", ids),
                      _risk("the revert lands while the platform is still in the changed state", "low", "high",
                            "revert first, then re-run; do not revert and backfill at the same time", ids),
                      _risk("data written during the failure stays wrong", "high", "medium",
                            "re-run the affected days after the revert, and compare row counts with the last healthy run", ids)],
            "rollback": _rollback(ids, f"re-apply the change that was reverted" + (f" ({after})" if after else "")
                                      + " and re-run the step"),
        })
    elif kind == "align_contract" and renamed:
        moved = re.search(r"\b([\w.$-]+)\s+(?:renamed to|moved to|replaced by)\s+([\w.$-]+)", " ".join(
            [(root or {}).get("statement") or ""] + [i["quote"] for i in cited]), re.I)
        old_name, new_name = (moved.group(1), moved.group(2)) if moved else (None, None)
        plan.update({
            "title": (f"Point the consumers at {new_name}, which is where {old_name} went" if new_name
                      else "Point the consumers at the new name, and stop using the old one"),
            "summary": ("The object was renamed or dropped upstream. Reverting it is not possible from here: the old name "
                        "is gone. Every consumer has to be pointed at the new one, and the change is a code or model edit."),
            "change": {"do": ([f"Find every model, job or query that reads {old_name}" if old_name else
                               "Find every model, job or query that reads the old name",
                               f"Point them at {new_name}" if new_name else "Point them at the new name",
                               "Re-run the model that failed",
                               "Check the next scheduled run"]),
                       "where": _where(report, ids), "why": (root or {}).get("statement", ""), "evidence": ids},
            "alternatives": [{"title": "Ask upstream to keep the old name as a view",
                              "do": "ask for a compatibility view under the old name while the consumers move",
                              "tradeoff": "buys time, but it is a second object to maintain and it can be dropped again"}],
            "risks": [_risk("another consumer still reads the old name and is failing quietly", "medium", "high",
                            "search the folder for the old name before changing only one consumer", ids),
                      _risk("the new name has a different shape, not only a different name", "medium", "medium",
                            "compare the columns before pointing anything at it", ids)],
            "rollback": _rollback(ids, "point the consumer back at the old name, if upstream restores it"),
        })
        plan["validation"] = _validation(report, ids)
        plan["evidence"] = cited
        return plan
    elif kind == "align_contract":
        field = (_backticked((root or {}).get("statement", "")) or _backticked(" ".join(i["quote"] for i in cited))
                 or [_named_field((root or {}).get("statement", ""))] or [None])[0]
        name = f"`{field}`" if field else "the field that changed"
        plan.update({
            "title": f"Decide what {name} means at the boundary, then enforce it",
            "summary": ("The incoming data changed shape. Either the sender restores it, or this platform accepts the new shape "
                        "on purpose. Both are changes; neither should happen by accident."),
            "change": {"do": [f"Decide, with the sender, whether {name} is now part of the contract",
                              "If it is: add it to the contract and to the loader, as an optional or required field on purpose",
                              "If it is not: reject the file at the boundary and tell the sender, instead of failing mid-load",
                              "Quarantine the rows from the failed file rather than dropping them",
                              "Re-run the failed day"],
                       "where": _where(report, ids), "why": (root or {}).get("statement", ""), "evidence": ids},
            "alternatives": [{"title": "Ask the sender to restore the old shape",
                              "do": "hold the file, ask the partner to send it as before, re-run when it arrives",
                              "tradeoff": "no code changes here, but it blocks on another team and the same thing can happen again next month"}],
            "risks": [_risk("rows are silently dropped at the boundary", "medium", "high",
                            "quarantine instead of drop, and count what was quarantined", ids),
                      _risk("the loader keeps accepting anything and the drift spreads to other tables", "medium", "medium",
                            "make the contract explicit, so the next change fails loudly at the boundary", ids),
                      _risk("the failed day is never backfilled", "high", "medium",
                            "add the backfill to the same change, not a later ticket", ids)],
            "rollback": _rollback(ids, "restore the previous contract and loader, and re-run; quarantined rows are still available"),
        })
    elif kind == "restart_step":
        plan.update({
            "title": "Clear the failed step, and do not change the pipeline on this evidence",
            "summary": "The evidence shows what failed, not why. Restarting is a mitigation. A permanent change would be a guess.",
            "change": {"do": ["Copy the failed run's logs and state somewhere it can be read later"
                              + (f" (the evidence shows: {_essence((root or {}).get('statement'))})"
                                 if _essence((root or {}).get("statement")) else ""),
                              "Clear or restart the failed step so the pipeline can move",
                              "Collect the evidence listed below, then diagnose again before changing anything"],
                       "where": _where(report, ids), "why": (root or {}).get("statement", ""), "evidence": ids},
            "alternatives": [],
            "risks": [_risk("the restart hides the cause and it returns", "high", "medium",
                            "copy the failing run's logs and state first; the next occurrence must start from them", ids),
                      _risk("the same step fails again immediately", "medium", "low",
                            "if it does, stop restarting and escalate with the logs", ids)],
            "rollback": _rollback(ids, "nothing was changed, so there is nothing to undo; a restart needs no revert",
                                  "none, there is nothing to undo"),
        })
    elif kind == "fix_setting":
        item = cited[0] if cited else {"source": "", "locator": "", "quote": ""}
        key = _essence((root or {}).get("statement")) or "the setting"
        plan.update({
            "title": f"Correct the setting the failure contradicts: {key}",
            "summary": ("The setting in the folder and the failure cannot both be right. No change record explains it, so this "
                        "is a value to agree and correct rather than a change to undo, and whoever owns it makes the change."),
            "change": {"do": [f"Read {key} in {item['source']}",
                              "Confirm the value the failure needs, with whoever owns the setting",
                              "Apply it through that owner's normal change process",
                              "Re-run the failed step, then check the next scheduled run"],
                       "where": _where(report, ids), "why": (root or {}).get("statement", ""), "evidence": ids},
            "alternatives": [{"title": "Change the consumer instead of the setting",
                              "do": "leave the setting as it is and make the failing job work within it",
                              "tradeoff": "no change to a shared setting, but the work moves to the other side"}],
            "risks": [_risk("the setting is shared and another job depends on its current value", "medium", "high",
                            "list every consumer of the setting before changing it", ids),
                      _risk("the failure is a symptom and the setting is only nearby", "medium", "medium",
                            "check that the value the failure needs is the one this setting would hold if it were right", ids)],
            "rollback": _rollback(ids, "put the setting back to the value it holds now"),
        })
    elif kind == "restore_threshold":
        item = cited[0] if cited else {"quote": ""}
        what, before, after = _before_after(item["quote"])
        plan.update({
            "title": "Put the alert limit back, or justify the new one",
            "summary": ("The check moved, not the data. Either restore the old limit or change it deliberately, "
                        "with the usual range of the number it watches written into the ticket."),
            "change": {"do": [f"Restore the previous limit ({before})" if before else "Restore the previous alert limit",
                              "If the new limit is wanted, record the usual range of the number it watches in the ticket",
                              "Re-run the check against the day it fired on"],
                       "where": _where(report, ids), "why": (root or {}).get("statement", ""), "evidence": ids},
            "alternatives": [{"title": "Keep the new limit and set it on purpose",
                              "do": "set the limit from the measured usual range over weeks, not from one bad day",
                              "tradeoff": "the alert stays quiet through real problems of the size the new limit allows"}],
            "risks": [_risk("restoring the limit brings back whatever noise it was changed to avoid", "medium", "low",
                            "check why it was changed before restoring it", ids),
                      _risk("a limit set from one day hides the next real incident", "medium", "high",
                            "set limits from the usual range over weeks, never from a single reading", ids)],
            "rollback": _rollback(ids, "put the new limit back; it is one setting and needs no data work"),
        })
    elif kind == "restore_check":
        plan.update({
            "title": "Fix the check, not the data",
            "summary": "The alert is about the check itself. The data it watches may be fine.",
            "change": {"do": ["Repair or re-enable the check", "Run it by hand against the last healthy day",
                              "Confirm it passes, then leave it to the schedule"],
                       "where": _where(report, ids), "why": (root or {}).get("statement", ""), "evidence": ids},
            "alternatives": [],
            "risks": [_risk("the check was disabled because it was noisy", "medium", "medium",
                            "read the history of the check before re-enabling it", ids)],
            "rollback": _rollback(ids, "disable the check again; no data is touched", "none, there is nothing to undo"),
        })
    elif kind == "no_change":
        planned = verdict.get("kind") == "planned"
        plan.update({
            "title": "No change to the platform" + ("; the alert window was planned" if planned else ""),
            "summary": ("This was a planned event. The alert rule does not know about it." if planned
                        else "This is a false alarm. The evidence does not support a change to the platform."),
            "change": {"do": ["Close the alert with this diagnosis attached",
                              "If the alert should not fire for this again, raise a separate change to the rule, with its own approval"],
                       "where": _where(report, ids), "why": (root or {}).get("statement") or "no cause found in the evidence",
                       "evidence": ids},
            "alternatives": [{"title": "Tune the rule",
                              "do": "change the threshold or add the planned window to the rule",
                              "tradeoff": "a rule change is itself a change, and it can hide the next real incident; it needs its own package"}],
            "risks": [_risk("a real incident is dismissed as noise", "low", "high",
                            "keep the diagnosis attached to the alert so the call can be reviewed", ids)],
            "rollback": _rollback(ids, "nothing was changed, so there is nothing to undo", "none, there is nothing to undo"),
        })
    else:  # kind == "none"
        plan.update({
            "title": "No change recommended on this evidence",
            "summary": "The evidence is too weak to name a cause. A change now would be a guess.",
            "change": {"do": [f"Collect: {g}" for g in gaps] + ["Investigate again with it", "Only then consider a change"],
                       "where": [], "why": "no cause was established", "evidence": ids},
            "alternatives": [],
            "risks": [_risk("the incident continues while evidence is collected", "high", "medium",
                            "mitigate first if the impact is live: restart the step, page the owner, or fail over; none of those changes the pipeline", ids)],
            "rollback": _rollback(ids, "nothing was changed, so there is nothing to undo", "none, there is nothing to undo"),
        })

    plan["validation"] = _validation(report, ids)
    plan["evidence"] = cited
    return plan


def refs(ids):
    return " " + " ".join(f"[{i}]" for i in ids) if ids else ""


def markdown(plan):
    """The recommendation for people."""
    out = []
    say = out.append
    say(f"# Remediation: {plan['incident']}\n")
    say(f"**{plan['title']}**\n")
    say(f"{plan['summary']}\n")
    say("| | |\n|---|---|")
    say(f"| Recommendation | {plan['kind']} |")
    say(f"| Diagnosis | {plan['diagnosis']['verdict'] or 'unknown'}, cause: {plan['diagnosis']['root_cause'] or 'not established'} |")
    say(f"| Applied | **No.** Nothing has been changed. This is a proposal for a person. |\n")
    if plan.get("would_be"):
        say(f"| The change this would have proposed | {plan['would_be']['kind']}: {plan['would_be']['first_step']} |")
        say(f"| Why it is not proposed | {plan['would_be']['why_not_yet']} |")
        say("")

    say("## The change\n")
    for n, step in enumerate(plan["change"]["do"], 1):
        say(f"{n}. {step}")
    if plan["change"]["why"]:
        say(f"\nWhy: {plan['change']['why']}{refs(plan['change']['evidence'])}")
    if plan["change"]["where"]:
        say("\nWhere:\n")
        for w in plan["change"]["where"]:
            say(f"- `{w['source']}` {w['locator']}: `{w['quote'][:200].replace(chr(10), ' ')}`")
    if plan.get("note"):
        say(f"\nNote: {plan['note']}")

    if plan["alternatives"]:
        say("\n## The other way\n")
        for a in plan["alternatives"]:
            say(f"- **{a['title']}.** {a['do']}  \n  Cost: {a['tradeoff']}")

    say("\n## Risks\n\n| Risk | Likelihood | Impact | Mitigation |\n|---|---|---|---|")
    for r in plan["risks"]:
        say(f"| {r['risk']} | {r['likelihood']} | {r['impact']} | {r['mitigation']}{refs(r['evidence'])} |")

    i = plan["impact"]
    say("\n## What it touches\n")
    say(f"- Steps and tables in the path: {', '.join(i['steps']) or 'unknown'}")
    say(f"- Severity of the incident: {i['severity'] or 'unknown'}")
    say(f"- Rows the evidence names: {i['records']}")
    say(f"- Data correction: {i['correction']}")

    say("\n## How we will know it worked\n")
    for c in plan["validation"]["checks"]:
        say(f"- **{c['check']}.** {c['how']}. Expected: {c['expected']}")
    say(f"\nWatch for {plan['validation']['watch']}. Undo the change if: " + "; ".join(plan["validation"]["abort_if"]) + ".")

    say("\n## How to undo it\n")
    r = plan["rollback"]
    say(f"{r['how']}. It takes {r['time']}. Data: {r['data']}.")
    say("\nUndo it if: " + "; ".join(r["trigger"]) + ".")

    if plan["missing_evidence"]:
        say("\n## What is still missing\n")
        for g in plan["missing_evidence"]:
            say(f"- {g}")

    say("\n---\n")
    say(f"faultline {plan['agent_version']}. Nothing here has been applied, and no code in this project can apply it. "
        f"A person decides, and a person makes the change.")
    return "\n".join(out) + "\n"


def dumps(plan):
    return json.dumps(plan, indent=2, ensure_ascii=False) + "\n"
