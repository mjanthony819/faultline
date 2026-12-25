"""Runs one investigation from signal to diagnosis and stops at the human approval gate."""
import math
import re
import time
from datetime import timedelta
from pathlib import Path

from . import __version__
from .anomaly import Finder, fmt, quote, read_signal
from .evidence import load, resolve
from .graph import build_graph, section_of, short
from .reasoning import (KNOW, LIMITS, Case, changed_lines, confidence, decide, failure_domain, find_instructions, gather_candidates,
                        judge, missing_evidence, planned_events, prior_incidents, rising, settle, severity, tokens, what_changed)


class Notebook:
    """Records every tool call with its reason, and every piece of evidence with where it came from."""

    def __init__(self, store):
        self.store, self.steps, self.evidence, self.index = store, [], {}, {}

    def call(self, tool, why, **args):
        self.steps.append({"step": len(self.steps) + 1, "why": why, "tool": tool, "args": args, "result": "", "evidence": []})
        return self.steps[-1]

    def cite(self, cites, step=None):
        """Turn (source, locator, words) into evidence ids. The quote is read from the source itself."""
        step, out = step or self.steps[-1], []
        for source, locator, keep in cites:
            if (source, locator) not in self.index:
                try:
                    text = quote(self.store, source, locator, keep)
                except (OSError, ValueError, KeyError, IndexError, StopIteration, TypeError):
                    continue
                eid = f"E{len(self.evidence) + 1}"
                self.index[(source, locator)] = eid
                self.evidence[eid] = {"source": source, "locator": locator, "quote": text, "retrieved_in_step": step["step"]}
            eid = self.index[(source, locator)]
            out.append(eid)
            if eid not in step["evidence"]:
                step["evidence"].append(eid)
        return list(dict.fromkeys(out))


def iso(when):
    return when.strftime("%Y-%m-%dT%H:%M:%SZ") if when else None


def investigate(folder, model=None):
    """Returns (report, trace). model is an optional reviewer from faultline.model."""
    started = time.perf_counter()
    store = load(folder)
    book = Notebook(store)

    step = book.call("list_evidence", "See what was handed over before deciding where to look.", folder=Path(folder).name)
    kinds = {}
    for r in store.records:
        kinds[r.kind] = kinds.get(r.kind, 0) + 1
    step["result"] = (", ".join(f"{n} {k}" for k, n in sorted(kinds.items())) or "no records") + \
        f", {len(store.datasets)} data files, {len(store.series)} number series, {len(store.repos)} repositories"

    step = book.call("read_signal", "The investigation starts from one abnormal signal.")
    signal = read_signal(store)
    if signal is None:
        step["result"] = "no alert or signal found"
        return no_signal(store, book, started)
    signal_ids = book.cite([(signal.record.source, signal.record.locator, None)])
    step["result"] = f"{signal.rule or 'signal'} at {iso(signal.time)}: {signal.text[:160]}"

    graph = build_graph(store)
    finder = Finder(store, signal)
    step = book.call("search_logs", "Find failure messages near the signal that are not part of the usual background.", until=iso(finder.until))
    logs, buckets, groups = finder.log_events() if finder.now else ([], [], {})
    bursts = finder.bursts(buckets, groups) + finder.repeats(groups) if finder.now else []
    if finder.now and not logs:  # after a failure, everything behind it is late too, which adds nothing
        bursts += finder.late(groups)
    for a in logs + bursts:
        book.cite(a.cites)
    step["result"] = f"{len(logs)} new failure message(s), {len(bursts)} change(s) in message volume, over {len(buckets)} period(s)"

    step = book.call("compare_numbers", "Check whether metrics and tables moved away from their own history.", series=len(store.series))
    numbers = finder.number_events() if finder.now else []
    for a in numbers:
        book.cite(a.cites)
    step["result"] = "; ".join(a.summary for a in numbers[:4]) or "every series with enough history is within its usual range"

    step = book.call("compare_data_files", "Check whether incoming files changed shape.", files=len(store.datasets))
    shapes = finder.shape_events() if finder.now else []
    for a in shapes:
        book.cite(a.cites)
    step["result"] = "; ".join(a.summary for a in shapes) or "no change in fields or types"

    found = logs + bursts + numbers + shapes
    alerts = finder.other_alerts(min((a.time for a in found), default=signal.time)) if finder.now else []
    anomalies = sorted(found + alerts, key=lambda a: (a.time, -a.strength, a.summary))
    case = Case(store, graph, signal, anomalies)

    step = book.call("trace_dependencies", "Find what the alerting component depends on, and where the trouble enters.",
                     start=sorted(case.signal_nodes)[:4])
    upstream = sorted({n for s in case.signal_nodes for n in graph.upstream(s)})
    for origin in sorted(case.origins):
        for target in sorted(case.signal_nodes):
            for edge in graph.path(origin, target):
                book.cite([(graph.why[edge].source, graph.why[edge].locator, None)])
    step["result"] = (f"depends on {len(upstream)} item(s); trouble first appears at {', '.join(sorted(case.origins)) or 'an unknown place'}"
                      if graph.nodes else "no dependency information found")

    step = book.call("list_changes", "Collect everything that changed, because most incidents follow a change.",
                     window=[iso(case.healthy_until), iso(case.onset)])
    candidates = gather_candidates(case)
    changes = [c for c in candidates if c.kind == "change"]
    inside = [c for c in changes if c.time and case.onset and (case.healthy_until or case.onset - timedelta(days=2)) <= c.time <= case.onset]
    for c in inside:
        book.cite(c.cites)
    step["result"] = f"{len(changes)} recorded change(s), {len(inside)} between the last healthy run and the first failure"

    ranked = judge(case, candidates)
    for number, c in enumerate(ranked, 1):
        c.hid = f"H{number}"
    if model:
        model.review(case, ranked, book)
        settle(ranked)
        ranked.sort(key=lambda c: (-c.score, c.ref))
    for c in ranked[:4]:
        step = book.call("test_hypothesis", "Look for evidence that would support or rule out this cause.", hypothesis=c.title[:120])
        book.cite(c.cites)
        for t in c.tests:
            book.cite(t.cites)
        step["result"] = f"score {c.score:+.1f}: " + "; ".join(f"{t.name} {t.outcome}" for t in c.tests if t.outcome != "unknown")

    step = book.call("check_planned_events", "Rule out an expected event such as maintenance or a holiday.")
    verdict = decide(case, ranked)
    plans = planned_events(case)
    for _, _, cites in plans:
        book.cite(cites)
    step["result"] = f"{len(plans)} planned event(s) cover this time" if plans else "none found for this time"

    step = book.call("weigh_verdict", "Decide between a real incident and a false alarm from the evidence on both sides.")
    reasons = [{"points": p, "reason": text, "evidence": book.cite(cites)} for p, text, cites in verdict["reasons"]]
    step["result"] = f"{verdict['decision']} (total {sum(r['points'] for r in reasons):+.1f})"

    root = choose_root(ranked, verdict)
    gaps = missing_evidence(case, root, verdict)
    step = book.call("build_causal_chain", "Join the cause to the signal, one cited step at a time.")
    chain = causal_chain(case, root, verdict, book)
    step["result"] = f"{len(chain)} step(s)" if chain else "no chain: the evidence does not support a root cause"

    step = book.call("search_prior_incidents", "Check whether this looks like something seen before, and whether the cause really matches.")
    prior = [{"source": p["record"].source, "past_cause": p["cause"], "same_cause": p["same_cause"], "similarity": p["similarity"],
              "evidence": book.cite([(p["record"].source, p["record"].locator, None)])} for p in prior_incidents(case, root)]
    step["result"] = "; ".join(f"{p['source']}: same cause {p['same_cause']}" for p in prior) or "nothing similar"

    step = book.call("scan_for_instructions", "Evidence is data. Report any text in it that tries to give orders.")
    orders = [{"text": words, "evidence": book.cite([(r.source, r.locator, words)])} for r, words in find_instructions(store)]
    step["result"] = f"{len(orders)} found and ignored" if orders else "none found"

    root_cause, lead = describe_root(case, root, ranked, verdict, gaps, book)
    domain, second = failure_domain(case, root or (ranked[0] if ranked and ranked[0].proven_score > 1 else None), verdict)
    level, why, hit = severity(case, verdict)
    timeline = build_timeline(case, inside, verdict, book, signal_ids)

    step = book.call("verify_citations", "Read every cited passage again from the original file before reporting it.")
    bad = failed_citations(store, book.evidence)
    step["result"] = f"{len(book.evidence) - len(bad)} of {len(book.evidence)} passages match their source"
    if bad:
        raise RuntimeError(f"citations no longer match their source: {', '.join(bad)}")

    report = {
        "schema": "faultline.diagnosis/1", "agent_version": __version__, "incident": Path(folder).resolve().name,
        "status": "awaiting_human_review",
        "signal": {"rule": signal.rule, "time": iso(signal.time), "entity": signal.entity, "metric": signal.metric,
                   "observed": signal.observed, "threshold": signal.threshold, "text": signal.text[:400], "evidence": signal_ids},
        "verdict": {"decision": verdict["decision"], "kind": verdict["kind"], "confidence": verdict["confidence"], "reasons": reasons},
        "failure_domain": domain, "failure_domain_label": KNOW["domains"].get(domain, {}).get("label", "Not classified"),
        "second_domain": second, "severity": {"level": level, "reasons": why},
        "root_cause": root_cause, "best_lead": lead, "causal_chain": chain,
        "hypotheses": [hypothesis(c, book) for c in ranked[:6]],
        "timeline": timeline,
        "dependencies": {"trouble_starts_at": sorted(case.origins), "affected": hit,
                         "path": [list(e) for o in sorted(case.origins) for t in sorted(case.signal_nodes) for e in graph.path(o, t)][:20]},
        "prior_incidents": prior, "untrusted_instructions": orders, "missing_evidence": gaps,
        "evidence": book.evidence,
        "usage": {"mode": model.name if model else "rules only, no language model", "tool_calls": len(book.steps),
                  "seconds": round(time.perf_counter() - started, 2), **(model.usage() if model else {"tokens_in": 0, "tokens_out": 0, "model_calls": 0})},
        "human_decision": {"state": "pending", "options": ["approve", "reject", "send_back"]},
    }
    return report, book.steps


def no_signal(store, book, started):
    return empty_report(store.root.name, "No alert or signal was found in the folder.", len(book.steps), started), book.steps


def empty_report(incident, reason, steps=0, started=None):
    """The honest answer when an investigation could not be done."""
    return {"schema": "faultline.diagnosis/1", "agent_version": __version__, "incident": incident,
            "status": "awaiting_human_review", "signal": None,
            "verdict": {"decision": "inconclusive", "kind": None, "confidence": 0.5, "reasons": []},
            "failure_domain": "unclassified", "failure_domain_label": "Not classified", "second_domain": None,
            "severity": {"level": "SEV4", "reasons": ["Too little evidence to judge the impact."]}, "root_cause": None,
            "best_lead": None, "causal_chain": [], "hypotheses": [], "timeline": [],
            "dependencies": {"trouble_starts_at": [], "affected": [], "path": []}, "prior_incidents": [],
            "untrusted_instructions": [], "missing_evidence": [reason],
            "evidence": {}, "usage": {"mode": "rules only, no language model", "tool_calls": steps, "tokens_in": 0,
                                      "tokens_out": 0, "model_calls": 0, "seconds": round(time.perf_counter() - started, 2) if started else 0},
            "human_decision": {"state": "pending", "options": ["approve", "reject", "send_back"]}}


def failed_citations(store, evidence):
    """Evidence ids whose quote can no longer be found at the cited place."""
    bad = []
    for eid, item in evidence.items():
        try:
            if item["quote"] not in resolve(store, item["source"], item["locator"]):
                bad.append(eid)
        except (OSError, ValueError, KeyError, IndexError, StopIteration, TypeError):
            bad.append(eid)
    return bad


def choose_root(ranked, verdict):
    """The best candidate if it clears the bar; otherwise None, and the report says so."""
    if verdict["kind"] == "rule":
        return verdict["rule"]
    if verdict["decision"] != "real_incident" and verdict["kind"] not in ("transient", "monitor"):
        return None
    best = ranked[0] if ranked else None
    if verdict["kind"] == "transient":
        best = next((c for c in ranked if c.kind == "condition"), None)
    if best and best.proven_score >= LIMITS["min_cause_score"] and best.probability >= LIMITS["report_cause_at"]:
        return best
    return None


def describe_root(case, root, ranked, verdict, gaps, book):
    if verdict["kind"] == "planned":
        text, cites = verdict["plan"]
        return {"statement": f"The alert fired because of a planned event: {text}", "ref": text, "type": "planned_event",
                "time": iso(case.signal.time), "confidence": verdict["confidence"],
                "level": "high" if verdict["confidence"] >= LIMITS["high"] else "medium", "evidence": book.cite(cites)}, None
    if verdict["decision"] == "false_alarm" and verdict["kind"] in ("normal_value",):
        trend = rising(case)
        if trend:
            limit = case.signal.threshold
            return {"statement": (f"The number behind the alert rose steadily, a growth of about {trend['per_day']:.1%} a day: "
                                  f"{fmt(trend['first'])} on {trend['start']:%Y-%m-%d} to {fmt(trend['last'])} on {trend['end']:%Y-%m-%d}"
                                  + (f", while the alert's limit is {fmt(limit)}" if limit is not None else "")
                                  + ". Nothing failed; the limit is older than the growth."),
                    "ref": f"{trend['first']} -> {trend['last']}", "type": "normal", "time": iso(trend["end"]),
                    "confidence": verdict["confidence"], "level": "high" if verdict["confidence"] >= LIMITS["high"] else "medium",
                    "evidence": book.cite(trend["cites"])}, None
    if root is None:
        best = ranked[0] if ranked and ranked[0].proven_score > 0 else None
        return None, {"title": best.title, "ref": best.ref, "probability": round(best.probability, 2),
                      "evidence": book.cite(best.cites)} if best else None
    value, level = confidence(root, gaps, case, verdict)
    change = what_changed(root.record) if root.kind == "change" else ""
    opening = {"announced": "A change that was announced beforehand took effect:", "activity": "Unusual activity came just before this:"}.get(
        root.record.fields.get("nature") if root.kind == "change" else None, "A change caused this.")
    statement = {"change": f"{opening} {change}", "source_change": f"The incoming data changed: {root.title}",
                 "condition": f"The failure began here: {root.title}",
                 "expiry": f"The credential expired: {root.title}",
                 "setting": f"A setting disagrees with this failure: {root.title}"}[root.kind]
    if verdict["kind"] == "rule":
        statement = f"The alert rule changed, not the data. {change}"
    if verdict["kind"] == "monitor":
        statement = f"The alert is about the check, not the data. {statement}"
    if root.kind == "condition":
        statement += ". The evidence shows what failed, but not what caused it"
    if root.kind in ("setting", "expiry") and getattr(root, "contradiction", None):
        statement += f" ({root.contradiction[0]})"
    return {"statement": statement, "ref": root.ref, "type": root.kind, "time": iso(root.time), "confidence": value, "level": level,
            "evidence": book.cite(root.cites)}, None


def hypothesis(c, book):
    return {"id": c.hid, "type": c.kind, "title": c.title, "ref": c.ref, "time": iso(c.time), "score": round(c.score, 2),
            "probability": round(c.probability, 3), "evidence": book.cite(c.cites),
            "tests": [{"name": t.name, "outcome": t.outcome, "points": round(t.points, 2), "finding": t.finding,
                       "evidence": book.cite(t.cites)} for t in c.tests]}


def change_quote(case, root):
    """Cite the part of a change that shares the most with the failure."""
    source, locator, _ = root.cites[0]
    lines = [l for l in changed_lines(root.text) if l[1:].strip()]
    if not lines:
        return [(source, locator, None)], []
    best = max(lines, key=lambda l: (len(tokens(l) & set(root.shared)), l[0] == "+"))
    return [(source, locator, best[:80])], lines


def linked_config(case, root):
    """Settings that name the same specific things as both the cause and the failure."""
    if root.kind == "condition" or not root.shared:
        return []
    symptom, out = tokens(case.symptom_text()), []
    for r in case.store.of("config"):
        parent, key = section_of(r.fields["key"])
        owner, key = case.owner(r), key.lower()
        if root.kind == "source_change":
            # A contract or mapping that says how the changed field is treated.
            field_name = re.sub(r"\W+$", "", re.split(r"[.\[]", parent)[-1]).lower()
            if key in ("required", "nullable", "optional", "mode") and field_name in root.shared:
                out.append((case.weight(field_name), r))
            continue
        if not owner or key == "columns" or case.related(owner, case.origins) is None:
            continue
        pair = tokens(f"{key}={r.fields['value']}")
        value = {str(r.fields["value"]).lower()}
        strong = [t for t in pair | value if t in symptom and (t in root.shared or "=" in t) and case.weight(t) > 0.3]
        if strong and r.source not in root.files and short(case.store, r.source) not in root.files:
            out.append((math.fsum(case.weight(t) for t in strong), r))
    return [r for _, r in sorted(out, key=lambda p: (-p[0], p[1].source, p[1].locator))[:2]]


def causal_chain(case, root, verdict, book):
    chain = []

    def add(statement, when, cites, why=""):
        ids = book.cite(cites)
        if ids and statement not in [s["statement"] for s in chain]:
            chain.append({"step": len(chain) + 1, "statement": statement, "time": iso(when), "why_it_follows": why, "evidence": ids})

    signal = case.signal
    end = f"The alert fired: {signal.text[:200]}"
    signal_at = [(signal.record.source, signal.record.locator, None)]
    if verdict["kind"] == "planned":
        text, cites = verdict["plan"]
        add(f"A planned event covers this time: {text}", None, cites)
        measured = verdict["measured"]
        if measured:
            add(f"The measured value was {fmt(measured['current'].value)} against a usual {fmt(measured['usual'])}, as expected.",
                measured["current"].time, [(measured["current"].source, measured["current"].locator, None)], "The event explains the change.")
        add(end, signal.time, signal_at, "The alert rule does not take the planned event into account.")
        return chain
    if root is None:
        return []

    cites, _ = change_quote(case, root) if root.kind == "change" else (root.cites, [])
    add(what_changed(root.record) if root.kind == "change" else root.title, root.time, cites)
    for r in linked_config(case, root) if verdict["kind"] != "rule" else []:
        add(f"{short(case.store, r.source)} still says {r.text}", None, [(r.source, r.locator, None)],
            "It says how this field is checked on arrival." if root.kind == "source_change" else
            f"This is how {case.owner(r)} is set up.")
    if verdict["kind"] == "rule":
        measured = verdict["measured"]
        add(f"The measured value stayed normal at {fmt(measured['current'].value)} (usually {fmt(measured['usual'])}).",
            measured["current"].time, [(measured["current"].source, measured["current"].locator, None),
                                       (measured["last_good"].source, measured["last_good"].locator, None)])
        add(end, signal.time, signal_at, "The new limit is outside the normal range of the data.")
        return chain

    # Where the trouble enters, in the order it was seen.
    here = [a for a in case.anomalies if a.kind != "alert" and a is not root.anomaly and (
        case.at_origin(a) or a.kind == "repeat" and case.at_origin_or_feeds(a))]
    again = [a for a in here if a.kind == "repeat"]
    here = [a for a in here if a.kind != "repeat"] + ([again[-1]] if again and any("duplicate" in a.summary for a in here) else [])
    order = {"repeat": 0, "burst": 0, "late": 1, "shape": 1, "warning": 2, "error": 3, "metric": 4, "missing": 9}
    entered = [a for a in here if a.kind != "missing" and not (a.kind == "error" and "raceback" in clean_message_of(a))]
    entered.sort(key=lambda a: (order[a.kind], a.time))
    for a in entered[:3]:
        shared = [t for t in root.shared if t in tokens(a.text)]
        why = (f"It shares {', '.join(t.lstrip('#') for t in shared[:3])} with the cause." if shared else
               "It is the first abnormal sign after the cause." if a is entered[0] else "It follows from the previous step in the same place.")
        add(a.summary, a.time, a.cites, why)
    # How it spread along the dependency path to the alert.
    path = max((case.graph.path(o, t) for o in sorted(case.origins) for t in sorted(case.signal_nodes)), key=len, default=[])
    for upstream, node in path:
        found = [a for a in case.anomalies if case.place(a) == node and a.kind in ("warning", "error", "metric")]
        if found and node not in case.signal_nodes:
            edge = case.graph.why[(upstream, node)]
            add(found[0].summary, found[0].time, found[0].cites + [(edge.source, edge.locator, None)], f"{node} depends on {upstream}.")
    add(end, signal.time, signal_at, "This is the signal that started the investigation.")
    return chain


def clean_message_of(a):
    return a.summary


def build_timeline(case, inside, verdict, book, signal_ids):
    rows = []
    if case.healthy_until:
        rows.append((case.healthy_until, "healthy", "Last healthy run before the failure", []))
    for c in inside:
        rows.append((c.time, "change", c.title, book.cite(c.cites)))
    for a in case.anomalies:
        if case.relevant(a):
            rows.append((a.time, a.kind, a.summary, book.cite(a.cites)))
    if case.signal.time:
        rows.append((case.signal.time, "signal", f"Signal: {case.signal.rule or case.signal.text[:80]}", signal_ids))
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    return [{"time": iso(t), "kind": k, "event": re.sub(r"\s+", " ", text)[:240], "evidence": ids} for t, k, text, ids in rows[:45]]
