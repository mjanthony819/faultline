"""The gate: one change, one person, one decision, and no way to apply it."""
import json
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone

from faultline import approval, remediation
from tests.helpers import FolderCase
from tests.test_remediation import report

NOW = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone.utc)


def package(**over):
    plan = remediation.build(report(**over))
    return approval.package(plan, now=NOW)


def decision(**over):
    said = {"change_id": "", "decision": "approve", "decided_by": "Meera Nair", "role": "on-call data engineer",
            "decided_at": "2026-12-25T12:30:00Z", "understood_risks": True, "note": "read it twice"}
    said.update(over)
    return said


class ChangeIdTest(unittest.TestCase):
    def test_the_same_change_gets_the_same_id(self):
        self.assertEqual(approval.change_id(remediation.build(report())), approval.change_id(remediation.build(report())))

    def test_a_different_change_gets_a_different_id(self):
        one = remediation.build(report())
        two = remediation.build(report(root_cause={"statement": "A change caused this. Something else", "ref": "zzz",
                                                   "type": "change", "time": None, "confidence": 0.8, "level": "high", "evidence": ["E2"]}))
        self.assertNotEqual(approval.change_id(one), approval.change_id(two))

    def test_editing_the_plan_after_the_decision_breaks_the_link(self):
        pkg = package()
        plan = remediation.build(report())
        plan["change"]["do"].append("and something nobody approved")
        self.assertNotEqual(approval.change_id(plan), pkg["change_id"])


class DecisionTest(FolderCase):
    def write(self, said):
        path = self.root / "decision.json"
        path.write_text(json.dumps(said), "utf-8")
        return path

    def test_a_decision_must_name_the_change_it_is_for(self):
        pkg = package()
        with self.assertRaises(approval.DecisionInvalid):
            approval.load_decision(self.write(decision(change_id="CH-0000000000")), pkg)

    def test_an_agent_cannot_approve_its_own_change(self):
        pkg = package()
        for name in ("faultline", "FaultLine agent", "the bot", "GPT-4", "automation"):
            with self.assertRaises(approval.DecisionInvalid):
                approval.load_decision(self.write(decision(change_id=pkg["change_id"], decided_by=name)), pkg)

    def test_approval_must_say_the_risks_were_read(self):
        pkg = package()
        with self.assertRaises(approval.DecisionInvalid):
            approval.load_decision(self.write(decision(change_id=pkg["change_id"], understood_risks=False)), pkg)

    def test_a_decision_before_the_package_is_refused(self):
        pkg = package()
        with self.assertRaises(approval.DecisionInvalid):
            approval.load_decision(self.write(decision(change_id=pkg["change_id"], decided_at="2026-12-25T11:00:00Z")), pkg)

    def test_the_words_must_be_one_of_the_three(self):
        pkg = package()
        with self.assertRaises(approval.DecisionInvalid):
            approval.load_decision(self.write(decision(change_id=pkg["change_id"], decision="lgtm")), pkg)

    def test_a_missing_field_is_named(self):
        pkg = package()
        said = decision(change_id=pkg["change_id"])
        del said["role"]
        with self.assertRaises(approval.DecisionInvalid) as caught:
            approval.load_decision(self.write(said), pkg)
        self.assertIn("role", str(caught.exception))

    def test_a_persons_approval_is_recorded_and_nothing_is_applied(self):
        pkg = package()
        rec = approval.record(pkg, approval.load_decision(self.write(decision(change_id=pkg["change_id"])), pkg))
        self.assertEqual(rec["state"], "approved")
        self.assertFalse(rec["applied"])
        self.assertIn("a person", rec["executed_by"])
        self.assertIn("Revert commit abc1234", approval.ticket(pkg, rec))

    def test_a_rejection_changes_nothing(self):
        pkg = package()
        rec = approval.record(pkg, approval.load_decision(self.write(decision(change_id=pkg["change_id"], decision="reject")), pkg))
        self.assertEqual(rec["state"], "rejected")
        self.assertFalse(rec["applied"])
        self.assertIn("not made", rec["what_happens_next"])
        self.assertIn("No change is made", approval.ticket(pkg, rec))

    def test_there_is_no_apply_path(self):
        with self.assertRaises(approval.GateClosed):
            approval.apply(package(), {"state": "approved"})
        with self.assertRaises(approval.GateClosed):
            approval.apply()


class PackageTest(unittest.TestCase):
    def test_the_package_carries_everything_a_person_needs(self):
        pkg = package()
        for key in ("change_id", "created_at", "change", "risks", "impact", "validation", "rollback", "decision"):
            self.assertIn(key, pkg)
        self.assertEqual(pkg["decision"]["state"], "pending")
        self.assertFalse(pkg["applied"])
        self.assertIn("does not apply anything", pkg["how_to_decide"])

    def test_the_package_reads_as_a_decision_page(self):
        text = approval.markdown(package())
        for heading in ("What you are approving", "What could go wrong", "How we will know it worked", "How to undo it", "Decision"):
            self.assertIn(heading, text)
        self.assertIn("Pending", text)

    def test_the_ticket_is_instructions_for_a_person(self):
        pkg = package()
        rec = {"state": "approved", "decision": {"decided_by": "Meera Nair", "role": "on-call", "decided_at": "2026-12-25T12:30:00Z", "note": ""},
               "applied": False, "executed_by": "a person", "what_happens_next": "a person carries out the change"}
        text = approval.ticket(pkg, rec)
        self.assertIn("Change ticket", text)
        self.assertIn("Revert commit abc1234", text)
        self.assertIn("FaultLine applied nothing", text)


class CliTest(FolderCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-m", "faultline", *map(str, args)], capture_output=True, text=True,
                              timeout=90, encoding="utf-8")

    def incident(self):
        self.put("logs.jsonl", "\n".join([
            '{"timestamp": "2026-12-10T02:00:00Z", "severity": "INFO", "job": "load", "message": "loaded 60 rows"}',
            '{"timestamp": "2026-12-11T02:00:00Z", "severity": "ERROR", "job": "load", "message": "Too many values in line: found 5 columns, expected 4"}']))
        self.put("alert.json", {"alert": "staging_row_count_low", "table": "staging.cod", "fired_at": "2026-12-11T02:10:00Z", "severity": "high"})

    def test_the_cli_writes_the_package_and_records_a_persons_decision(self):
        self.incident()
        out = self.root.parent / "out"
        done = self.run_cli("remediate", self.root, "--out", out)
        self.assertEqual(done.returncode, 0, done.stderr)
        folder = out / "incident"
        for name in ("diagnosis.json", "remediation.json", "remediation.md", "approval.json", "approval-package.md"):
            self.assertTrue((folder / name).exists(), name)
        pkg = json.loads((folder / "approval.json").read_text("utf-8"))
        self.assertEqual(pkg["decision"]["state"], "pending")

        said = self.root.parent / "decision.json"
        # Relative to now, because the package is written with the real clock: a fixed date here turns
        # into "the decision is dated before the package" the moment the calendar passes it.
        later = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        said.write_text(json.dumps(decision(change_id=pkg["change_id"], decided_at=later)), "utf-8")
        done = self.run_cli("remediate", self.root, "--out", out, "--decision", said)
        self.assertEqual(done.returncode, 0, done.stderr)
        rec = json.loads((folder / "approval-record.json").read_text("utf-8"))
        self.assertEqual(rec["state"], "approved")
        self.assertFalse(rec["applied"])
        self.assertIn("applied nothing", (folder / "change-ticket.md").read_text("utf-8").lower())

    def test_a_decision_for_the_wrong_change_is_refused_and_nothing_is_recorded(self):
        self.incident()
        out = self.root.parent / "out"
        self.run_cli("remediate", self.root, "--out", out)
        said = self.root.parent / "decision.json"
        said.write_text(json.dumps(decision(change_id="CH-0000000000")), "utf-8")
        done = self.run_cli("remediate", self.root, "--out", out, "--decision", said)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("refused", done.stderr)
        self.assertFalse((out / "incident" / "approval-record.json").exists())
