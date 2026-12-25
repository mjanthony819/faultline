"""The recommendation follows the kind of cause, cites evidence, and never says a change was made."""
import json
import unittest

from faultline import remediation


def report(**over):
    base = {
        "schema": "faultline.diagnosis/1", "agent_version": "0.1.0", "incident": "t",
        "signal": {"rule": "staging_row_count_low", "time": "2026-12-11T02:00:00Z", "observed": 12, "threshold": 50, "evidence": ["E1"]},
        "verdict": {"decision": "real_incident", "kind": "incident", "confidence": 0.8,
                    "reasons": [{"points": 2.0, "reason": "rows fell", "evidence": ["E1"]}]},
        "failure_domain": "application_code", "failure_domain_label": "Framework or application-code defect",
        "severity": {"level": "SEV2", "reasons": ["staging is empty"]},
        "root_cause": {"statement": "A change caused this. In parcelflow/ingest.py, `if len(items) < 3:` became `if len(items) <= 3:` (abc1234, described as 'Avoid an extra request')",
                       "ref": "abc1234", "type": "change", "time": "2026-12-10T12:00:00Z", "confidence": 0.8, "level": "high", "evidence": ["E2"]},
        "best_lead": None, "causal_chain": [], "hypotheses": [], "timeline": [],
        "dependencies": {"trouble_starts_at": ["ingest"], "affected": ["staging_shipments"], "path": [["ingest", "staging_shipments"]]},
        "prior_incidents": [], "untrusted_instructions": [], "missing_evidence": [],
        "evidence": {
            "E1": {"source": "logs.jsonl", "locator": "L1", "quote": "loaded 12 rows"},
            "E2": {"source": "git_log.txt", "locator": "L2",
                   "quote": "commit abc1234\nAuthor: Ben <ben@parcelflow.example>\n\n    Avoid an extra request\n\ndiff --git a/parcelflow/ingest.py b/parcelflow/ingest.py\n-        if len(items) < 3:\n+        if len(items) <= 3:\n"},
        },
        "usage": {"mode": "rules only, no language model", "tool_calls": 9, "model_calls": 0, "tokens_in": 0, "tokens_out": 0, "seconds": 1.0},
        "human_decision": {"state": "pending", "options": ["approve", "reject", "send_back"]},
    }
    base.update(over)
    return base


class KindTest(unittest.TestCase):
    def test_a_change_is_reverted_and_the_commit_is_named(self):
        plan = remediation.build(report())
        self.assertEqual(plan["kind"], "revert_change")
        self.assertEqual(plan["change"]["do"][0], "Revert commit abc1234")
        self.assertIn("abc1234", plan["title"])
        self.assertEqual(plan["impact"]["steps"], ["ingest", "staging_shipments"])
        self.assertEqual(plan["impact"]["severity"], "SEV2")
        self.assertFalse(plan["applied"])

    def test_a_deployment_row_is_rolled_back_to_the_old_version(self):
        r = report(root_cause={"statement": "A change caused this. manifest-api: image tag 41 -> 42", "ref": "L2", "type": "change",
                               "time": "2026-12-10T19:58:00Z", "confidence": 0.88, "level": "high", "evidence": ["E2"]},
                   evidence={"E1": {"source": "alerts.jsonl", "locator": "L1", "quote": "no ready pods"},
                             "E2": {"source": "deployments.csv", "locator": "L2", "quote": "2026-12-10T19:58:00Z,manifest-api,image tag 41 -> 42,ci"}})
        plan = remediation.build(r)
        self.assertEqual(plan["kind"], "revert_change")
        self.assertEqual(plan["change"]["do"][0], "Roll manifest-api back to 41")

    def test_a_rotated_credential_moves_the_consumer_and_does_not_undo_the_rotation(self):
        r = report(root_cause={"statement": "A change caused this. RotateSecret on source_token", "ref": "x", "type": "change",
                               "time": "2026-12-15T18:12:00Z", "confidence": 0.64, "level": "medium", "evidence": ["E2"]},
                   evidence={"E1": {"source": "logs/ingest.log", "locator": "L3", "quote": "401 Unauthorized: token version 1 is revoked"},
                             "E2": {"source": "logs/secret_store_audit.jsonl", "locator": "L1",
                                    "quote": '{"action": "RotateSecret", "resource": "source_token", "new_version": 2, "previous_version": 1, "previous_version_state": "REVOKED"}'}})
        plan = remediation.build(r)
        self.assertEqual(plan["kind"], "use_new_credential")
        self.assertIn("version (2)", plan["change"]["do"][0])
        self.assertIn("do not undo the rotation", plan["title"])
        self.assertIn("re-issue", plan["alternatives"][0]["title"])

    def test_incoming_data_moves_the_contract_and_not_the_code(self):
        r = report(root_cause={"statement": "The incoming data changed: due_at disappeared from the partner file", "ref": "x",
                               "type": "source_change", "time": "2026-12-10T00:00:00Z", "confidence": 0.7, "level": "medium",
                               "evidence": ["E2"]},
                   evidence={"E1": {"source": "logs.jsonl", "locator": "L1", "quote": "missing required field due_at"},
                             "E2": {"source": "contracts/scan_event.json", "locator": "L3", "quote": '"required": ["due_at"]'}})
        plan = remediation.build(r)
        self.assertEqual(plan["kind"], "align_contract")
        self.assertIn("contract", " ".join(plan["change"]["do"]).lower())
        self.assertIn("quarantine", " ".join(plan["change"]["do"]).lower())

    def test_a_failure_with_no_cause_gets_a_restart_and_no_permanent_change(self):
        r = report(root_cause={"statement": "The failure began here: ingest stopped after 40 rows", "ref": "y", "type": "condition",
                               "time": "2026-12-11T01:00:00Z", "confidence": 0.55, "level": "medium", "evidence": ["E1"]})
        plan = remediation.build(r)
        self.assertEqual(plan["kind"], "restart_step")
        self.assertIn("do not change the pipeline", plan["title"])
        self.assertIn("nothing was changed", plan["rollback"]["how"])

    def test_a_false_alarm_changes_nothing(self):
        plan = remediation.build(report(verdict={"decision": "false_alarm", "kind": "incident", "confidence": 0.7,
                                                 "reasons": [{"points": -3.0, "reason": "a holiday", "evidence": ["E1"]}]},
                                        root_cause=None))
        self.assertEqual(plan["kind"], "no_change")
        self.assertIn("false alarm", plan["summary"])
        self.assertIn("nothing to undo", plan["rollback"]["time"])

    def test_a_planned_event_is_not_a_change(self):
        plan = remediation.build(report(verdict={"decision": "false_alarm", "kind": "planned", "confidence": 0.9, "reasons": []},
                                        root_cause=None))
        self.assertEqual(plan["kind"], "no_change")
        self.assertIn("planned", plan["summary"])

    def test_weak_evidence_proposes_nothing_and_says_what_is_missing(self):
        plan = remediation.build(report(root_cause=None, missing_evidence=["No commit history was handed over."]))
        self.assertEqual(plan["kind"], "none")
        self.assertEqual(plan["missing_evidence"], ["No commit history was handed over."])
        self.assertIn("guess", plan["summary"])
        self.assertIn("mitigate", plan["risks"][0]["mitigation"])

    def test_a_moved_alert_limit_is_a_rule_change(self):
        plan = remediation.build(report(verdict={"decision": "real_incident", "kind": "rule", "confidence": 0.85, "reasons": []},
                                        root_cause={"statement": "The alert rule changed, not the data.", "ref": "r", "type": "change",
                                                    "time": None, "confidence": 0.85, "level": "high", "evidence": ["E2"]}))
        self.assertEqual(plan["kind"], "restore_threshold")
        self.assertIn("limit", plan["title"].lower())

    def test_a_broken_check_is_fixed_as_a_check(self):
        plan = remediation.build(report(verdict={"decision": "real_incident", "kind": "monitor", "confidence": 0.8, "reasons": []},
                                        root_cause={"statement": "The alert is about the check, not the data.", "ref": "m", "type": "condition",
                                                    "time": None, "confidence": 0.8, "level": "high", "evidence": ["E1"]}))
        self.assertEqual(plan["kind"], "restore_check")
        self.assertIn("check", plan["title"].lower())


class CitationTest(unittest.TestCase):
    def test_every_evidence_id_in_a_plan_exists_in_the_report(self):
        r = report()
        plan = remediation.build(r)
        for eid in plan["change"]["evidence"]:
            self.assertIn(eid, r["evidence"])
        for item in plan["evidence"]:
            self.assertIn(item["id"], r["evidence"])

    def test_the_marks_down_says_nothing_was_applied(self):
        text = remediation.markdown(remediation.build(report()))
        self.assertIn("Nothing here has been applied", text)
        self.assertIn("Applied | **No.**", text)
        self.assertIn("How to undo it", text)
        self.assertIn("How we will know it worked", text)

    def test_no_plan_claims_a_change_was_made(self):
        for kind_report in (report(), report(root_cause=None), report(verdict={"decision": "false_alarm", "kind": "incident", "confidence": 0.6, "reasons": []}, root_cause=None)):
            self.assertFalse(remediation.build(kind_report)["applied"])

    def test_the_plan_is_json_serialisable(self):
        json.dumps(remediation.build(report()))


class BarTest(unittest.TestCase):
    """A weak cause does not get a change to a platform. It gets a list of what to collect."""

    def weak(self, confidence):
        return report(root_cause={"statement": "A change caused this. In parcelflow/ingest.py, `if len(items) < 3:` became `if len(items) <= 3:` (abc1234)",
                                  "ref": "abc1234", "type": "change", "time": "2026-12-10T12:00:00Z",
                                  "confidence": confidence, "level": "low", "evidence": ["E2"]},
                      missing_evidence=["No commit history was handed over."])

    def test_a_cause_below_the_bar_collects_evidence_instead_of_acting(self):
        plan = remediation.build(self.weak(0.31))
        self.assertEqual(plan["kind"], "collect_evidence")
        self.assertEqual(plan["would_be"]["kind"], "revert_change")
        self.assertIn("abc1234", plan["would_be"]["first_step"])
        self.assertIn("31%", plan["would_be"]["why_not_yet"])
        self.assertTrue(all(step.startswith("Collect: ") for step in plan["change"]["do"][:2]))
        self.assertIn("nothing to undo", plan["rollback"]["time"])
        self.assertFalse(plan["applied"])

    def test_the_bar_is_a_setting_and_a_cause_at_or_above_it_still_acts(self):
        self.assertEqual(remediation.CHANGE_AT, 0.55)
        self.assertEqual(remediation.build(self.weak(0.55))["kind"], "revert_change")
        self.assertEqual(remediation.build(self.weak(0.86))["kind"], "revert_change")

    def test_the_gaps_it_names_include_the_report_s_own_and_what_this_plan_needed(self):
        r = self.weak(0.2)
        r["evidence"]["E2"] = {"source": "change_requests.yaml", "locator": "L1", "quote": "- number: CHG0091\n  summary: Save cost"}
        r["root_cause"]["ref"] = "CHG0091"
        plan = remediation.build(r)
        collected = " ".join(plan["change"]["do"])
        self.assertIn("No commit history was handed over", collected)
        self.assertIn("value the change replaced", collected)
        self.assertIn("second source", collected)

    def test_a_change_with_no_confidence_at_all_is_not_acted_on(self):
        r = self.weak(0.9)
        r["root_cause"]["confidence"] = None
        self.assertEqual(remediation.build(r)["kind"], "collect_evidence")

    def test_a_false_alarm_is_still_no_change_even_at_low_confidence(self):
        plan = remediation.build(report(verdict={"decision": "false_alarm", "kind": "incident", "confidence": 0.5, "reasons": []},
                                       root_cause=None))
        self.assertEqual(plan["kind"], "no_change")


class NamingTest(unittest.TestCase):
    """When the evidence does not quote the old value, the plan still names the change a person would look up."""

    def test_a_change_request_number_is_named_when_its_diff_was_not_cited(self):
        r = report(root_cause={"statement": "A change caused this. In infra/eta_train.tf, `machine_type` became `e2-standard-4` (CHG0091)",
                               "ref": "CHG0091", "type": "change", "time": "2026-12-09T18:00:00Z", "confidence": 0.86,
                               "level": "high", "evidence": ["E2"]},
                   evidence={"E1": {"source": "alerts.jsonl", "locator": "L1", "quote": "eta-train took too long"},
                             "E2": {"source": "change_requests.yaml", "locator": "L1", "quote": "- number: CHG0091"}})
        plan = remediation.build(r)
        self.assertEqual(plan["kind"], "revert_change")
        self.assertIn("CHG0091", plan["change"]["do"][0])
        self.assertIn("change_requests.yaml", plan["change"]["do"][0])

    def test_a_patch_escaped_inside_json_is_read_as_a_patch(self):
        quote = ('{"iid": 812, "title": "Simplify plan()", "diff": "--- a/dock_planner/plan.py\\n'
                 '+++ b/dock_planner/plan.py\\n@@ -29,5 +29,3 @@\\n-    docks = open_docks(hub)\\n-    if not docks:\\n'
                 '+    return []\\n"}')
        r = report(root_cause={"statement": "A change caused this. In dock_planner/plan.py, 4 lines became 2 (812)",
                               "ref": "812", "type": "change", "time": "2026-12-08T06:30:00Z", "confidence": 0.95,
                               "level": "high", "evidence": ["E2"]},
                   evidence={"E1": {"source": "alerts.jsonl", "locator": "L1", "quote": "planning failed"},
                             "E2": {"source": "merged.json", "locator": "#/merge_requests/0", "quote": quote}})
        plan = remediation.build(r)
        self.assertIn("docks = open_docks(hub)", plan["change"]["do"][0])
        self.assertIn("plan.py", plan["change"]["do"][0])


class RenameTest(unittest.TestCase):
    """An object that moved upstream is followed, not reverted."""

    def report(self):
        return report(root_cause={"statement": "A change caused this. analytics.orders renamed to analytics.orders_v2",
                                  "ref": "#/renamed/0", "type": "change", "time": "2026-12-16T09:00:00Z",
                                  "confidence": 0.95, "level": "high", "evidence": ["E2"]},
                      evidence={"E1": {"source": "logs/dbt.log", "locator": "L2",
                                       "quote": 'Compilation Error: relation "analytics.orders" does not exist'},
                                "E2": {"source": "warehouse/catalog.json", "locator": "#/renamed/0",
                                       "quote": "analytics.orders renamed to analytics.orders_v2"}})

    def test_a_rename_is_followed_and_the_new_name_is_named(self):
        plan = remediation.build(self.report())
        self.assertEqual(plan["kind"], "align_contract")
        self.assertIn("analytics.orders_v2", plan["title"])
        self.assertIn("analytics.orders_v2", plan["change"]["do"][1])
        self.assertIn("Find every model", plan["change"]["do"][0])

    def test_a_diff_that_says_replaced_by_is_not_a_rename(self):
        r = self.report()
        r["root_cause"]["statement"] = "A change caused this. In dock_planner/plan.py, 4 line(s) were replaced by 2"
        r["evidence"]["E2"]["quote"] = "-    docks = open_docks(hub)\n+    return []"
        self.assertEqual(remediation.build(r)["kind"], "revert_change")


class SettingTest(unittest.TestCase):
    """A setting the failure contradicts is corrected by its owner, not reverted."""

    def test_a_contradicted_setting_gets_a_setting_plan(self):
        r = report(root_cause={"statement": "A setting disagrees with this failure: partner_ingest.allowed_cidrs[0] = 10.4.18.0/24",
                               "ref": "config/allowlist.yaml:partner_ingest.allowed_cidrs[0]", "type": "setting",
                               "time": None, "confidence": 0.71, "level": "medium", "evidence": ["E2"]},
                   evidence={"E1": {"source": "logs/api.log", "locator": "L2",
                                    "quote": "403 Forbidden: source address 10.4.19.7 is not in the allow-list"},
                             "E2": {"source": "config/allowlist.yaml", "locator": "#/partner_ingest/allowed_cidrs/0",
                                    "quote": "partner_ingest.allowed_cidrs[0] = 10.4.18.0/24"}})
        plan = remediation.build(r)
        self.assertEqual(plan["kind"], "fix_setting")
        self.assertIn("10.4.18.0/24", plan["title"])
        self.assertIn("owner", " ".join(plan["change"]["do"]).lower())
        self.assertIn("put the setting back", plan["rollback"]["how"])
        self.assertFalse(plan["applied"])
