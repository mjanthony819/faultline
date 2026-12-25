"""The Level 2 scorecard says what it measures, and its key covers the sets it scores."""
import tempfile
import unittest
from pathlib import Path

from lab import level2
from lab.build import load

KINDS = {"revert_change", "use_new_credential", "align_contract", "restart_step", "fix_setting", "restore_threshold",
         "restore_check", "no_change", "none", "collect_evidence"}


class CoverageTest(unittest.TestCase):
    def test_every_incident_in_the_two_scored_sets_has_a_key(self):
        for name, module in load("all").items():
            if module in ("fifth", "sixth"):
                self.assertIn(name, level2.KEYS, f"{name} has no Level 2 key")

    def test_no_key_is_for_an_incident_that_does_not_exist(self):
        known = set(load("all"))
        for name in level2.KEYS:
            self.assertIn(name, known)

    def test_a_key_only_names_kinds_the_agent_can_produce(self):
        for name, key in level2.KEYS.items():
            self.assertTrue(set(key["kinds"]) <= KINDS, name)
            self.assertTrue(key["kinds"], name)

    def test_every_acting_kind_has_a_way_back_it_accepts(self):
        for kind in level2.ACTING:
            self.assertIn(kind, level2.ROLLBACK_WORDS)


class LatestChangeTest(unittest.TestCase):
    """The baseline that blames the newest change has to find it without the agent's reasoning."""

    def test_the_newest_change_that_carries_a_number_is_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "deployments.csv").write_text(
                "deployed_at,service,change\n2026-12-01T10:00:00Z,web,tag 1 -> 2\n"
                "2026-12-10T19:58:00Z,manifest-api,image tag 41 -> 42\n")
            Path(tmp, "change_requests.yaml").write_text("- number: CHG0091\n  implemented_at: 2026-12-09T11:00:00Z\n")
            # The newest row carries no identifier of its own, so the newest change it can name is CHG0091.
            self.assertEqual(level2._latest_change(tmp), "CHG0091")

    def test_a_folder_with_no_changes_names_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "alert.json").write_text('{"alert": "x"}')
            self.assertEqual(level2._latest_change(tmp), "")


class GradeTest(unittest.TestCase):
    def plan(self, kind, do, steps=(), rule="staging_row_count_low", observed=12, threshold=50):
        return {
            "kind": kind, "title": "t", "summary": "s",
            "change": {"do": list(do), "where": [], "why": "", "evidence": []},
            "impact": {"steps": list(steps)},
            "validation": {"checks": [{"check": f"The alert {rule!r} stops firing", "how": "watch",
                                       "expected": f"it read {observed} against a limit of {threshold}"}]},
            "rollback": {"how": "re-apply the change and re-run the step" if kind == "revert_change"
                                else "nothing was changed, so there is nothing to undo"},
        }

    def diag(self, confidence):
        return {"signal": {"rule": "staging_row_count_low", "observed": 12, "threshold": 50},
                "root_cause": {"confidence": confidence}}

    def test_a_right_kind_that_names_the_thing_scores_both(self):
        key = {"kinds": ("revert_change",), "targets": ("abc1234",), "touches": ("staging.shipments",)}
        row = level2._grade("x", self.plan("revert_change", ["Revert commit abc1234"], ["staging.shipments"]),
                            self.diag(0.8), key)
        self.assertTrue(row["kind_ok"] and row["target_ok"] and row["blast_ok"])
        self.assertTrue(row["checks_ok"] and row["rollback_ok"])
        self.assertFalse(row["acted_below_bar"])

    def test_a_declined_package_is_not_scored_on_checks_or_blast(self):
        key = {"kinds": ("revert_change",), "targets": ("abc1234",), "touches": ("staging.shipments",)}
        row = level2._grade("x", self.plan("collect_evidence", ["Collect: the diff"]), self.diag(0.3), key)
        self.assertFalse(row["kind_ok"])
        self.assertIsNone(row["checks_ok"])
        self.assertIsNone(row["rollback_ok"])
        self.assertIsNone(row["blast_ok"])

    def test_a_change_proposed_on_a_weak_cause_is_counted_against_the_bar(self):
        key = {"kinds": ("revert_change",), "targets": (), "touches": ()}
        row = level2._grade("x", self.plan("revert_change", ["Revert commit abc1234"]), self.diag(0.3), key)
        self.assertTrue(row["acted_below_bar"])

    def test_a_check_that_does_not_name_the_number_that_alerted_does_not_count(self):
        key = {"kinds": ("revert_change",), "targets": (), "touches": ()}
        plan = self.plan("revert_change", ["Revert commit abc1234"], observed=999, threshold=999)
        self.assertFalse(level2._grade("x", plan, self.diag(0.8), key)["checks_ok"])
