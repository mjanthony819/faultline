"""Dependency tracing and anomaly detection on small folders."""
import json
import unittest

from faultline.anomaly import Signal, find_anomalies
from faultline.evidence import load
from faultline.graph import build_graph
from tests.helpers import FolderCase


class GraphTest(FolderCase):
    def test_dependencies_come_from_config_sql_and_dag_code(self):
        self.put("dag.yaml", "tasks:\n  - id: pull\n    writes: [raw.orders]\n  - id: clean\n    depends_on: [pull]\n"
                             "    sql: models/orders_clean.sql\n")
        self.put("models/orders_clean.sql", "CREATE OR REPLACE TABLE orders_clean AS\nWITH x AS (SELECT 1)\n"
                                            "SELECT * FROM raw.orders JOIN x ON true")
        self.put("dags/report.py", "clean >> publish_report\n")
        g = build_graph(load(self.root))
        self.assertTrue({"pull", "models/orders_clean.sql"} <= set(g.upstream("clean")))
        self.assertTrue({"clean", "pull"} <= set(g.upstream("publish_report")))
        self.assertIn("raw.orders", g.upstream("orders_clean"))
        self.assertNotIn("x", g.upstream("orders_clean"))
        self.assertIn("publish_report", g.downstream("pull"))

    def test_edge_list_form(self):
        self.put("lineage.json", {"edges": [{"from": "topic_a", "to": "job_b"}, {"from": "job_b", "to": "table_c"}]})
        self.assertEqual(set(build_graph(load(self.root)).upstream("table_c")), {"job_b", "topic_a"})

    def test_a_cycle_does_not_hang(self):
        self.put("deps.yaml", "dependencies:\n  aaaa: [bbbb]\n  bbbb: [aaaa]\n")
        self.assertIn("bbbb", build_graph(load(self.root)).upstream("aaaa"))


class AnomalyTest(FolderCase):
    def find(self, fired="2026-11-16T02:10:00Z"):
        store = load(self.root)
        signal = Signal(time=__import__("faultline.evidence", fromlist=["x"]).parse_time(fired), text="orders alert")
        return find_anomalies(store, signal)

    def test_errors_seen_every_day_are_background(self):
        lines = []
        for day in range(10, 17):
            lines.append(f"2026-11-{day}T02:00:00Z ERROR cleaner - temp file {day}77 already gone")
            lines.append(f"2026-11-{day}T02:01:00Z INFO loader - loaded rows={day}")
        lines.append("2026-11-16T02:02:00Z ERROR loader - no such column: amount_usd")
        self.put("app.log", "\n".join(lines) + "\n")
        found = self.find()
        errors = [a.text for a in found if a.kind == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIn("amount_usd", errors[0])

    def metrics(self, values, first_day=1):
        rows = [f"2026-11-{first_day + i:02d}T02:00:00Z,orders,row_count,{v}" for i, v in enumerate(values)]
        self.put("m.csv", "time,entity,metric,value\n" + "\n".join(rows) + "\n")

    def test_a_drop_is_found_with_its_first_bad_point(self):
        self.metrics([100, 103, 98, 101, 99, 102, 100, 97, 103, 101, 100, 99, 102, 100, 40, 41])
        drop = [a for a in self.find() if a.kind == "metric"][0]
        self.assertEqual((drop.time.day, drop.before, drop.after), (15, 100, 41))

    def test_a_weekly_dip_is_not_an_anomaly(self):
        # 2026-11-15 is a Sunday. Sundays are always low.
        self.metrics([60, 100, 101, 99, 100, 102, 98, 61, 100, 99, 101, 100, 98, 102, 60])
        self.assertEqual([a.summary for a in self.find("2026-11-15T02:10:00Z") if a.kind == "metric"], [])

    def test_a_field_that_disappears_from_a_feed_is_found(self):
        for day in (13, 14, 15):
            row = {"id": 1, "amount": 2} if day < 15 else {"id": 1, "amount_minor": 200}
            self.put(f"feed/2026-11-{day}.jsonl", (json.dumps(row) + "\n") * 3)
        shape = [a for a in self.find() if a.kind == "shape"][0]
        self.assertIn("amount_minor", shape.summary)
        self.assertEqual(shape.time.day, 16)  # the data day ends at midnight

    def test_a_burst_of_ordinary_messages_is_found(self):
        lines = [f"2026-11-{d}T02:00:{i:02d}Z INFO puller - fetched page={i} size=9" for d in range(10, 16) for i in range(3)]
        lines += [f"2026-11-16T02:00:{i:02d}Z INFO puller - fetched page={i} size=1" for i in range(40)]
        self.put("app.log", "\n".join(lines) + "\n")
        burst = [a for a in self.find() if a.kind == "burst"][0]
        self.assertEqual((burst.before, burst.after), (3, 40))


class ScheduleTest(unittest.TestCase):
    """The second contradiction the reader checks by shape: a cron field with no run on the day it never ran."""

    def test_a_weekday_schedule_does_not_cover_a_sunday(self):
        from datetime import datetime, timezone
        from faultline.reasoning import cron_covers
        sunday = datetime(2026, 12, 20, tzinfo=timezone.utc)
        self.assertEqual(sunday.strftime("%A"), "Sunday")
        self.assertFalse(cron_covers("0 2 * * 1-5", sunday))
        self.assertTrue(cron_covers("0 2 * * *", sunday))
        self.assertTrue(cron_covers("0 2 * * 0", sunday))
        self.assertTrue(cron_covers("0 2 * * 0,6", sunday))
        self.assertIsNone(cron_covers("not a cron", sunday))


class RetryCountTest(unittest.TestCase):
    """The third contradiction the reader checks by shape: the attempt count in the log against the retry
    number a change set. Four attempts is three retries."""

    def test_the_count_in_the_failure_is_the_number_the_change_set(self):
        from faultline.reasoning import Candidate, retry_count
        c = Candidate("change", "CHG0512", "Retry the load when it is slow", None,
                      "change_requests.yaml\n  diff: |\n    --- a/config/pipeline.toml\n    +++ b/config/pipeline.toml\n"
                      "    @@ -3 +3 @@\n    -max_retries = 0\n    +max_retries = 3\n",
                      set(), [("change_requests.yaml", "CHG0512", None)])

        class Case:
            attempts = 4

        found = retry_count(Case(), c)
        self.assertIsNotNone(found)
        self.assertEqual(found.outcome, "supports")
        self.assertIn("max_retries = 3", found.finding)

        Case.attempts = 3  # two retries: this change set three, so it does not explain the count
        self.assertIsNone(retry_count(Case(), c))

    def test_attempts_are_read_from_the_failure_and_bounded(self):
        from faultline.reasoning import attempts_in
        self.assertEqual(attempts_in("write timed out after 400 s, attempt 1 of 4"), 4)
        self.assertIsNone(attempts_in("client gave up after 3 attempts"))
        self.assertIsNone(attempts_in("attempt 1 of 99"))
        self.assertIsNone(attempts_in(""))


class ExpiredCertificateTest(unittest.TestCase):
    """The fifth contradiction: the failure says a certificate expired, and the setting beside it says when."""

    def _case(self, said, records, onset):
        from datetime import datetime, timezone

        class Store:
            def __init__(self, rs):
                self.rs = rs

            def of(self, kind):
                return self.rs if kind == "config" else []

        class Signal:
            time = onset

        class Case:
            signal = Signal()

            def __init__(self):
                self.onset = onset
                self.store = Store(records)
                self.said = said

            def symptom_text(self):
                return self.said

            def owner(self, r):
                return None

            def node_of(self, name):
                return name

        return Case()

    def _record(self, key, value):
        from faultline.evidence import Record
        return Record("config", "config/client.yaml", "L4", f"  {key}: {value}",
                      fields={"key": f"partner.{key}", "value": value})

    def test_an_expiry_on_or_before_the_failure_is_the_cause(self):
        from datetime import datetime, timezone
        from faultline.reasoning import expired_certificate
        onset = datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc)
        case = self._case("client TLS handshake failed: certificate verify failed: certificate has expired",
                          [self._record("certificate", "/etc/pki/partner.pem"), self._record("expires", "2026-12-16")], onset)
        found = expired_certificate(case)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].kind, "expiry")
        self.assertIn("/etc/pki/partner.pem", found[0].title)
        self.assertIn("2026-12-16", found[0].title)

    def test_an_expiry_ahead_of_the_failure_is_not_the_cause(self):
        from datetime import datetime, timezone
        from faultline.reasoning import expired_certificate
        onset = datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc)
        case = self._case("client TLS handshake failed: certificate verify failed: certificate has expired",
                          [self._record("expires", "2027-01-16")], onset)
        self.assertEqual(expired_certificate(case), [])

    def test_no_expiry_word_no_candidate(self):
        from datetime import datetime, timezone
        from faultline.reasoning import expired_certificate, expiry_date, expiry_stated
        onset = datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc)
        self.assertTrue(expiry_stated("certificate has expired"))
        self.assertFalse(expiry_stated("connection refused"))
        self.assertIsNone(expiry_date("renewed_by: partner-ops"))
        case = self._case("connection refused", [self._record("expires", "2026-12-16")], onset)
        self.assertEqual(expired_certificate(case), [])


class AddressRangeTest(unittest.TestCase):
    """The one contradiction the reader checks by shape: an address outside the configured range."""

    def test_an_address_inside_and_outside_a_range(self):
        from faultline.reasoning import in_range
        self.assertTrue(in_range("10.4.18.7", "10.4.18.0/24"))
        self.assertFalse(in_range("10.4.19.7", "10.4.18.0/24"))
        self.assertFalse(in_range("not-an-address", "10.4.18.0/24"))
