"""Evidence arrives in many shapes. Each test hands over one shape and asks for the facts in it."""
from datetime import datetime, timezone

from faultline.anomaly import read_signal
from faultline.evidence import load, resolve
from tests.helpers import FolderCase


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc)


class ReadingTest(FolderCase):
    def store(self):
        return load(self.root)

    def test_git_log_text_becomes_one_change_per_commit(self):
        self.put("history.txt", "commit 1111111aaaa\nAuthor: A B <a@x.example>\nDate:   Tue Oct 6 08:15:00 2026 +0200\n\n    Second\n\n"
                 "diff --git a/m.sql b/m.sql\n--- a/m.sql\n+++ b/m.sql\n@@ -1 +1 @@\n-select a\n+select b\n\n"
                 "commit 2222222bbbb\nAuthor: A B <a@x.example>\nDate:   Mon Oct 5 08:15:00 2026 +0200\n\n    First\n")
        store = self.store()
        second, first = sorted(store.of("change"), key=lambda r: r.time, reverse=True)
        self.assertEqual((second.fields["ref"], second.time, second.fields["files"]), ("1111111aaaa", utc(2026, 10, 6, 6, 15), ["m.sql"]))
        self.assertIn("+select b", second.text)
        self.assertEqual(first.fields["message"], "First")
        self.assertEqual(resolve(store, second.source, second.locator), second.text)

    def test_a_log_pasted_into_a_page_is_read_as_a_log(self):
        self.put("notes.md", "# Sync broke\n\nDetected: 2026-10-06T09:00:00Z\n\n```\n2026-10-06T08:00:00Z ERROR sync-job quota used up\n```\n")
        store = self.store()
        log = store.of("log")[0]
        self.assertEqual((log.level, log.component, log.locator), ("ERROR", "sync-job", "L6"))
        self.assertIn("quota used up", resolve(store, log.source, log.locator))

    def test_a_page_can_be_the_signal_when_there_is_no_alert(self):
        self.put("notes.md", "# Sync broke\n\nDetected: 2026-10-06T09:00:00Z\nSeverity: high\n")
        signal = read_signal(self.store())
        self.assertEqual((signal.time, signal.severity), (utc(2026, 10, 6, 9), "high"))

    def test_the_last_failure_is_the_signal_when_there_is_nothing_else(self):
        self.put("a.log", "2026-10-05T08:00:00Z INFO sync-job finished\n2026-10-06T08:00:00Z ERROR sync-job disk gone\n")
        self.assertIn("disk gone", read_signal(self.store()).text)

    def test_a_time_is_found_under_any_reasonable_key(self):
        self.put("changes.json", [{"id": "C1", "rolled_out_at": "2026-10-06T08:00:00Z", "title": "x", "files": ["a.py"], "diff": "-a\n+b"}])
        self.assertEqual(self.store().of("change")[0].time, utc(2026, 10, 6, 8))

    def test_audit_entries_are_changes_unless_they_only_read(self):
        self.put("audit.jsonl", "\n".join([
            '{"time": "2026-10-06T08:00:00Z", "actor": "x", "action": "RegisterVersion", "resource": "topic-a"}',
            '{"time": "2026-10-06T08:01:00Z", "actor": "x", "action": "ObjectOverwrite", "resource": "ref/a.csv"}',
            '{"time": "2026-10-06T08:02:00Z", "actor": "x", "action": "GetObject", "resource": "ref/a.csv"}']))
        self.assertEqual([r.fields["ref"] for r in self.store().of("change")], ["RegisterVersion", "ObjectOverwrite"])

    def test_a_policy_change_says_what_was_done_to_whom(self):
        self.put("audit.jsonl", '{"timestamp": "2026-10-06T08:00:00Z", "methodName": "UpdateGrant", "delta": [{"action": "REMOVE", '
                                '"role": "reader", "member": "svc-loader"}], "resourceName": "db/sales"}\n' * 2)
        title = self.store().of("change")[0].fields["message"]
        for word in ("UpdateGrant", "REMOVE", "reader", "svc-loader", "db/sales"):
            self.assertIn(word, title)

    def component(self, name, line):
        self.put(name, line + "\n")
        record = self.store().of("log")[0]
        return record.level, record.component

    def test_the_first_word_of_a_sentence_is_not_a_component(self):
        self.assertEqual(self.component("db-node-2/server.log", "[2026-10-06 08:00:00,001] ERROR Failure while writing segment"), ("ERROR", "db-node-2"))

    def test_lower_case_levels_in_brackets_are_levels(self):
        self.assertEqual(self.component("tool.log", "2026-10-06 08:00:00.001 [error] 2 of 9 failed"), ("ERROR", "tool"))

    def test_a_thread_name_is_not_a_component(self):
        self.assertEqual(self.component("x.log", "2026-10-06 08:00:00,001 ERROR [pool-3-thread-1] c.a.OrderSink - Failed to write"), ("ERROR", "OrderSink"))

    def test_a_cloud_entry_uses_the_named_function_not_the_resource_type(self):
        self.put("l.ndjson", '{"timestamp": "2026-10-06T08:00:00Z", "severity": "ERROR", "resource": {"type": "cloud_function", '
                             '"labels": {"function_name": "price-loader"}}, "textPayload": "boom"}\n' * 2)
        self.assertEqual(self.store().of("log")[0].component, "price-loader")

    def test_the_exception_under_a_message_is_part_of_the_failure(self):
        from faultline.anomaly import clean_message
        self.put("x.log", "2026-10-06 08:00:00,001 ERROR sink-a - Failed to write batch\njava.io.IOException: Broken pipe\n\tat a.b.C.d(C.java:10)\n")
        self.assertIn("Broken pipe", clean_message(self.store().of("log")[0]))

    def test_a_catalog_that_records_a_rename_is_read_as_a_change(self):
        """A renamed or dropped object is a record of a change, not a setting that happens to hold two values."""
        self.put("warehouse/catalog.json", {"tables": [{"name": "analytics.orders_v2"}],
                                            "renamed": [{"from": "analytics.orders", "to": "analytics.orders_v2",
                                                         "at": "2026-12-16T09:00:00Z"}]})
        store = self.store()
        changes = store.of("change")
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].time, utc(2026, 12, 16, 9, 0))
        self.assertIn("analytics.orders renamed to analytics.orders_v2", changes[0].fields["message"])
        self.assertFalse([r for r in store.of("config") if "from" in r.fields["key"] or "to" in r.fields["key"]])



class WordingTest(FolderCase):
    def statement(self, extra):
        from faultline.agent import investigate
        self.put("app.log", "".join(f"2026-10-{d:02d}T04:00:09Z INFO loader - done\n" for d in range(1, 6)) + "2026-10-06T04:00:05Z ERROR loader - bucket does not exist: cold-store-b\n")
        self.put("signal.json", {"alert": "loader failed", "fired_at": "2026-10-06T04:10:00Z", "component": "loader"})
        for path, content in extra.items():
            self.put(path, content)
        return investigate(self.root)[0]["root_cause"]["statement"]

    def test_a_diff_without_a_header_keeps_its_first_line(self):
        said = self.statement({"changes.json": [{"id": "R7", "time": "2026-10-05T12:00:00Z", "service": "loader", "description": "Release 7",
                                                 "diff": "- BUCKET: cold-store-a\n+ BUCKET: cold-store-b"}]})
        self.assertIn("In loader, `BUCKET: cold-store-a` became `BUCKET: cold-store-b`", said)

    def test_a_notice_is_not_called_a_change_of_ours(self):
        said = self.statement({"mail.md": "Date: 2026-09-01\n\nThe bucket cold-store-b will be switched off on 2026-10-06.\n"})
        self.assertIn("announced", said)


class AwfulFolderTest(FolderCase):
    def test_odd_files_do_not_stop_the_investigation(self):
        from faultline.agent import investigate
        self.put("signal.json", {"alert": "loader failed", "fired_at": "2026-10-06T04:10:00Z"})
        self.put("broken.json", '{"a": [1, 2')
        self.put("deep.json", "[" * 5000 + "]" * 5000)
        self.put("mixed.csv", "a,b\n1\n1,2,3\n")
        self.put("empty.log", "")
        self.put("odd.yaml", "a: [1, {b: }\n\t- x: y: z\n")
        self.put("dates.json", [{"time": "9999-99-99T99:99:99Z", "message": None}, {"time": True, "level": 7}])
        self.put("list.json", [1, "two", None, [3]])
        (self.root / "blob.bin").write_bytes(bytes(range(256)) * 20)
        (self.root / "latin.txt").write_bytes("caf\xe9 2026-10-06T04:00:00Z ERROR x\n".encode("latin-1"))
        (self.root / "bad.db").write_bytes(b"SQLite format 3\0" + b"\1" * 300)
        report, _ = investigate(self.root)
        self.assertEqual(report["status"], "awaiting_human_review")
        self.assertTrue(any("could not be read" in g for g in report["missing_evidence"]))


class ChangeLabelTest(FolderCase):
    def changes(self, content, name="changes.json"):
        self.put(name, content)
        return [(r.fields["ref"], r.fields["message"]) for r in load(self.root).of("change")]

    def test_the_number_people_use_for_a_change_is_kept(self):
        when, diff = "2026-10-05T12:00:00Z", "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b"
        for key in ("number", "iid", "pr_number"):
            self.assertEqual(self.changes([{key: 77, "merged_at": when, "title": "Tidy", "diff": diff}])[0][0], "77", key)

    def test_a_commit_hash_still_comes_first(self):
        self.assertEqual(self.changes([{"number": 77, "sha": "abc1234", "date": "2026-10-05T12:00:00Z", "message": "Tidy"}])[0][0], "abc1234")

    def test_a_change_column_says_what_was_done(self):
        said = self.changes("deployed_at,service,change\n2026-10-05T12:00:00Z,sorter,image tag 3 -> 4\n", "deployments.csv")[0][1]
        self.assertIn("image tag 3 -> 4", said)

