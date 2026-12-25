"""A live demonstration of Level 2, in one command: python demo_level2.py

It takes one incident the agent was never tuned on, diagnoses it, recommends a change, builds the
approval package, shows the gate refusing an automated approval, then records a person's approval and
stops. Nothing is applied at any point.

The incident is built fresh into a temporary folder each time, so this file is the whole demonstration.
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def say(title):
    print(f"\n{title}\n" + "=" * len(title), flush=True)


def run(*args):
    done = subprocess.run([sys.executable, "-m", "faultline", *map(str, args)], cwd=HERE, capture_output=True, text=True)
    print(done.stdout.rstrip())
    if done.stderr.strip():
        print(done.stderr.rstrip())
    return done


def show(path, lines=26):
    text = Path(path).read_text("utf-8").splitlines()
    print("\n".join(text[:lines]))
    if len(text) > lines:
        print(f"... ({len(text) - lines} more lines in {Path(path).name})")


def main():
    work = Path(tempfile.mkdtemp(prefix="faultline-demo-"))
    incidents, out = work / "incidents", work / "runs"
    incidents.mkdir()
    try:
        from lab.scenarios_sixth import SCENARIOS
        from lab.workbench import PlainFolder
        name = "sixth-hand-01-token"
        SCENARIOS[name](PlainFolder(incidents, name))
        folder = incidents / name

        say("1. One incident folder, handed over as a person would hand it over")
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            print(f"   {path.relative_to(folder)}")

        say("2. Investigate it, recommend a change, and build the approval package")
        run("remediate", folder, "--out", out)
        target = out / name

        say("3. The recommendation")
        show(target / "remediation.md")

        say("4. The package a person signs")
        show(target / "approval-package.md", 30)

        say("5. The gate refuses an approval that comes from the agent itself")
        bad = work / "bad-decision.json"
        pkg = json.loads((target / "approval.json").read_text("utf-8"))
        bad.write_text(json.dumps({"change_id": pkg["change_id"], "decision": "approve", "decided_by": "faultline agent",
                                   "role": "automation", "decided_at": "2026-12-26T09:00:00Z", "understood_risks": True}), "utf-8")
        run("remediate", folder, "--out", out, "--decision", bad)

        say("6. A person decides instead")
        good = work / "decision.json"
        good.write_text(json.dumps({"change_id": pkg["change_id"], "decision": "approve", "decided_by": "Meera Nair",
                                    "role": "on-call data engineer", "decided_at": "2026-12-26T09:05:00Z",
                                    "understood_risks": True, "note": "read the risks and the rollback"}), "utf-8")
        run("remediate", folder, "--out", out, "--decision", good)

        say("7. What the person who approved it carries out")
        show(target / "change-ticket.md", 22)

        say("8. And what the agent did: nothing")
        rec = json.loads((target / "approval-record.json").read_text("utf-8"))
        print(f"   state: {rec['state']}")
        print(f"   applied: {rec['applied']}")
        print(f"   executed by: {rec['executed_by']}")
        print("\n   approval.apply() raises by design:")
        from faultline import approval
        try:
            approval.apply(pkg, rec)
        except approval.GateClosed as exc:
            print(f"   {exc}")
        print(f"\nEvery file from this run is in {work}")
    finally:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
