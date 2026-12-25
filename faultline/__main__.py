"""Command line.

  python -m faultline investigate FOLDER [FOLDER ...] [--out runs] [--model]
  python -m faultline remediate   FOLDER [FOLDER ...] [--out runs] [--model] [--decision FILE]

investigate stops at the diagnosis. remediate adds the recommendation, the approval package, and,
when a person has written a decision, records that decision. Neither one applies anything.
"""
import argparse
import json
import sys
import traceback
from pathlib import Path

from . import approval, guard, remediation
from .agent import empty_report, investigate
from .model import Model
from .report import VERDICTS, markdown


def parse(argv=None):
    parser = argparse.ArgumentParser(prog="faultline", description="Read-only incident investigation, and a change for a person to approve.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("investigate", "investigate one or more incident folders"),
                            ("remediate", "investigate, then recommend a change and prepare the approval package")):
        run = commands.add_parser(name, help=help_text)
        run.add_argument("folders", nargs="+", type=Path)
        run.add_argument("--out", type=Path, default=Path("runs"), help="where reports go (default: runs)")
        run.add_argument("--model", action="store_true", help="also ask the language model set in FAULTLINE_MODEL")
        if name == "remediate":
            run.add_argument("--decision", type=Path, help="a person's decision file for the package just written")
    return parser.parse_args(argv)


def check(folders, out):
    """Refuse to write into the evidence, and refuse a folder that is not there."""
    for folder in folders:
        if not folder.is_dir():
            print(f"Not a folder: {folder}", file=sys.stderr)
            return False
        if out == folder.resolve() or folder.resolve() in out.parents:
            print(f"Refusing to write inside the evidence folder. Choose another --out than {out}.", file=sys.stderr)
            return False
    return True


def diagnose(folder, model):
    """One investigation, with a failure here never costing the other folders their diagnosis."""
    try:
        return investigate(folder, model), 0
    except Exception as exc:
        where = traceback.extract_tb(exc.__traceback__)[-1]
        reason = (f"The agent itself failed on this folder: {type(exc).__name__} in "
                  f"{Path(where.filename).name}:{where.lineno}. Nothing below was concluded.")
        print(f"{folder.name}: {reason}", file=sys.stderr)
        return (empty_report(folder.resolve().name, reason), []), 1


def main(argv=None):
    args = parse(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    out = args.out.resolve()
    if not check(args.folders, out):
        return 2
    out.mkdir(parents=True, exist_ok=True)
    guard.install(out, hosts={Model().host} if args.model else ())

    broken = 0
    for folder in args.folders:
        model = Model() if args.model else None
        (report, trace), failed = diagnose(folder, model)
        broken += failed
        if model:
            report["usage"]["declaration"] = model.declaration()
        target = out / report["incident"]
        target.mkdir(exist_ok=True)
        (target / "diagnosis.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), "utf-8")
        (target / "report.md").write_text(markdown(report), "utf-8")
        (target / "trace.jsonl").write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in trace), "utf-8")
        rc = report["root_cause"]
        print(f"{report['incident']}: {VERDICTS[report['verdict']['decision']]}, {report['severity']['level']}, {report['failure_domain_label']}")
        print(f"  {rc['level']} confidence ({rc['confidence']:.0%}): {rc['statement']}" if rc else
              "  No root cause named: " + ("nothing is wrong." if report["verdict"]["decision"] == "false_alarm" else "the evidence is too weak."))
        print(f"  Report: {target / 'report.md'}")
        if args.command == "remediate" and not failed:
            broken += recommend(report, target, args.decision)
    return 1 if broken else 0


def recommend(report, target, decision_path):
    """Write the recommendation and the approval package; record a decision if there is one."""
    plan = remediation.build(report)
    pkg = approval.package(plan)
    (target / "remediation.json").write_text(remediation.dumps(plan), "utf-8")
    (target / "remediation.md").write_text(remediation.markdown(plan), "utf-8")
    (target / "approval.json").write_text(json.dumps(pkg, indent=2, ensure_ascii=False), "utf-8")
    (target / "approval-package.md").write_text(approval.markdown(pkg), "utf-8")
    print(f"  Recommendation: {plan['kind']} ({pkg['change_id']}). {plan['title']}")
    if not decision_path:
        print(f"  Gate: awaiting a person. Read {target / 'approval-package.md'}")
        return 0
    try:
        decision = approval.load_decision(decision_path, pkg)
    except approval.DecisionInvalid as exc:
        print(f"  Gate: the decision was refused. {exc}", file=sys.stderr)
        return 1
    rec = approval.record(pkg, decision)
    (target / "approval-record.json").write_text(json.dumps(rec, indent=2, ensure_ascii=False), "utf-8")
    (target / "change-ticket.md").write_text(approval.ticket(pkg, rec), "utf-8")
    (target / "approval-package.md").write_text(approval.markdown(pkg, rec), "utf-8")
    print(f"  Gate: {rec['state']} by {decision['decided_by']} at {decision['decided_at']}. "
          f"Applied: no. {rec['what_happens_next']}.")
    if rec["state"] == "approved":
        print(f"  Ticket for the person who approved: {target / 'change-ticket.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
