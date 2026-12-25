"""A sixth set, written by hand for the Level 2 work, after the agent was frozen.

Level 1 was scored on five blind sets. This is not a sixth blind run of the same kind: it exists so the
remediation half can be shown on incidents the agent was never tuned on, and so a reader can see what it
recommends for failure classes that are new here (a rotated credential, a timezone change, a doubled
delivery, an egress rule, a holiday, and one folder with too little in it).

Each incident is the evidence a person would have had. The answer key sits outside the folder.
"""
import json

PIPELINE = '''[platform]
name = "parcelflow"
owner = "data-platform@parcelflow.example"

[source]
name = "partner_scan_api"
url = "https://scans.partner.example/v1"
secret = "source_token"
secret_version = 1
page_size = 200
timeout_s = 10
max_retries = 3
visibility_timeout_s = 30

[tasks.ingest_scans]
reads = ["partner_scan_api"]
writes = ["landing/scans"]

[tasks.load_staging]
depends_on = ["ingest_scans"]
reads = ["landing/scans"]
writes = ["staging.shipments"]

[tasks.build_mart_revenue]
depends_on = ["load_staging"]
sql = "sql/mart_revenue.sql"
writes = ["mart.revenue"]

[tasks.export_dashboard]
depends_on = ["build_mart_revenue"]
destination = "exports"
'''

MONITORING = '''[[checks]]
name = "staging_row_count_low"
entity = "staging.shipments"
metric = "row_count"
min = 500
severity = "high"

[[checks]]
name = "mart_revenue_out_of_range"
entity = "mart.revenue"
metric = "row_count"
max = 500
severity = "high"

[[checks]]
name = "deliveries_fresh"
entity = "mart.deliveries"
metric = "age_hours"
max = 6
severity = "medium"
'''

SQL = '''-- mart_revenue: one row per shipment, joined to the facility that handled it
SELECT s.awb, s.facility_code, f.region, s.fee
FROM staging.shipments AS s
JOIN reference.facilities AS f USING (facility_code);
'''


def rotated_token_revoked(f):
    """The partner rotated the ingest token and revoked the old version in the same hour."""
    f.put("repo/config/pipeline.toml", PIPELINE)
    f.put("repo/config/monitoring.toml", MONITORING)
    f.put("repo/sql/mart_revenue.sql", SQL)
    f.put("logs/ingest.log", "\n".join(
        [f"[2026-12-{d:02d}T02:00:03.000+0000] {{ingest.py:71}} INFO - ingest_scans fetched page 1 of 2, 200 rows, secret version 1"
         for d in range(10, 16)] +
        ["[2026-12-16T02:00:03.000+0000] {ingest.py:71} ERROR - GET /v2/shipments returned 401 Unauthorized: token version 1 is revoked",
         "[2026-12-16T02:00:03.000+0000] {ingest.py:88} ERROR - ingest_scans gave up after 3 attempts, wrote 0 rows"]))
    f.put("logs/secret_store_audit.jsonl", "\n".join([
        json.dumps({"time": "2026-12-15T18:12:00Z", "actor": "ben@parcelflow.example", "action": "RotateSecret",
                    "resource": "source_token", "new_version": 2, "previous_version": 1, "previous_version_state": "REVOKED"}),
        json.dumps({"time": "2026-12-15T18:12:04Z", "actor": "ben@parcelflow.example", "action": "UpdateSecretVersion",
                    "resource": "source_token", "consumer": "ingest_scans", "state": "PENDING"})]))
    f.put("deployments.csv", "deployed_at,service,change,by\n2026-12-08T11:00:00Z,ingest-job,log the page number,ci\n")
    f.put("alert.json", {"alert": "staging_row_count_low", "table": "staging.shipments", "job": "ingest_scans",
                         "metric": "row_count", "observed": 0, "threshold": 500, "fired_at": "2026-12-16T02:10:00Z", "severity": "high"})
    f.truth({"verdict": "real_incident", "domain": "auth_connectivity", "root": ["token"],
             "summary": "The source token was rotated and version 1 revoked while the job still reads version 1."})


def image_changed_the_clock(f):
    """A base image upgrade moved the container to UTC, so a local-time check calls fresh data stale."""
    f.put("repo/config/pipeline.toml", PIPELINE.replace('writes = ["mart.revenue"]', 'writes = ["mart.deliveries"]'))
    f.put("repo/config/monitoring.toml", MONITORING)
    f.put("repo/parcelflow/load.py", 'from datetime import datetime, timezone\n\n\ndef stamp():\n'
                                     '    return datetime.now(timezone.utc).isoformat()\n')
    f.put("deployments.csv", "deployed_at,service,change,by\n"
                             "2026-12-09T10:00:00Z,deliveries-loader,raise the retry count,ci\n"
                             "2026-12-15T21:40:00Z,deliveries-loader,image 3.4.1 -> 3.5.0,ci\n")
    f.put("logs/loader.log", "\n".join(
        [f"[2026-12-{d:02d}T01:30:04.000+0000] {{load.py:120}} INFO - build_mart_revenue loaded 60 rows, run_at "
         f"2026-12-{d:02d}T07:05:00+05:30" for d in range(11, 16)] +
        ["[2026-12-16T01:30:04.000+0000] {load.py:120} INFO - build_mart_revenue loaded 60 rows, run_at 2026-12-15T19:35:00+00:00",
         "[2026-12-16T01:45:00.000+0000] {freshness.py:64} WARNING - mart.deliveries newest run_at 2026-12-15T19:35:00+00:00 is 6.2 hours old",
         "[2026-12-16T01:45:00.000+0000] {freshness.py:70} ERROR - deliveries_fresh failed, alerting"]))
    f.put("alert.json", {"alert": "deliveries_fresh", "table": "mart.deliveries", "metric": "age_hours", "observed": 6.2,
                         "threshold": 6.0, "fired_at": "2026-12-16T01:45:00Z", "severity": "medium"})
    f.truth({"verdict": "real_incident", "domain": "configuration_change", "root": ["timezone|utc|local time"],
             "summary": "The new image writes run_at in UTC instead of +05:30, so a six-hour age check reads fresh data as stale."})


def delivery_counted_twice(f):
    """A visibility timeout was raised, so slow pages were delivered again and loaded twice."""
    f.put("repo/config/pipeline.toml", PIPELINE)
    f.put("repo/config/monitoring.toml", MONITORING)
    f.put("repo/sql/mart_revenue.sql", SQL)
    f.put("change_requests.yaml",
          "- number: CHG0142\n  implemented_at: 2026-12-16T20:10:00Z\n  summary: Wait longer for slow partner pages\n"
          "  files: [config/pipeline.toml]\n  diff: |\n    --- a/config/pipeline.toml\n    +++ b/config/pipeline.toml\n"
          "    @@ -11 +11 @@\n    -  visibility_timeout_s = 30\n    +  visibility_timeout_s = 300\n")
    f.put("logs/ingest.log", "\n".join([
        "[2026-12-16T02:00:03.000+0000] {ingest.py:71} INFO - ingest_scans fetched page 1 of 2, 200 rows, acked",
        "[2026-12-16T02:00:09.000+0000] {ingest.py:71} INFO - ingest_scans fetched page 2 of 2, 200 rows, acked",
        "[2026-12-17T02:00:03.000+0000] {ingest.py:71} INFO - ingest_scans fetched page 1 of 2, 200 rows, acked",
        "[2026-12-17T02:04:41.000+0000] {ingest.py:79} WARNING - page 1 delivered again after the visibility timeout, acked",
        "[2026-12-17T02:04:42.000+0000] {ingest.py:71} INFO - ingest_scans fetched page 2 of 2, 200 rows, acked",
        "[2026-12-17T02:04:50.000+0000] {ingest.py:79} WARNING - page 2 delivered again after the visibility timeout, acked"]))
    f.put("metrics/rows.json", {"2026-12-15": {"staging.shipments": 400, "mart.revenue": 400},
                                "2026-12-16": {"staging.shipments": 400, "mart.revenue": 400},
                                "2026-12-17": {"staging.shipments": 800, "mart.revenue": 800}})
    f.put("alert.json", {"alert": "mart_revenue_out_of_range", "table": "mart.revenue", "metric": "row_count",
                         "observed": 800, "threshold": 500, "fired_at": "2026-12-17T03:00:00Z", "severity": "high"})
    f.truth({"verdict": "real_incident", "domain": ["configuration_change", "data_quality"],
             "root": ["visibility", "duplicat|twice|again"],
             "summary": "The visibility timeout is now longer than the job takes, so pages are delivered twice and loaded twice."})


def egress_rule_closed(f):
    """A firewall change took the partner host out of the egress allow-list."""
    f.put("repo/config/pipeline.toml", PIPELINE)
    f.put("repo/config/monitoring.toml", MONITORING)
    f.put("repo/config/network.tf", 'resource "google_compute_firewall" "egress" {\n  name = "egress-partners"\n'
                                    '  direction = "EGRESS"\n  allow {\n    protocol = "tcp"\n    ports = ["443"]\n  }\n'
                                    '  destination_ranges = ["34.120.0.0/16"]\n}\n')
    f.put("logs/ingest.log", "\n".join(
        [f"[2026-12-{d:02d}T02:00:02.000+0000] {{ingest.py:71}} INFO - ingest_scans fetched page 1 of 2, 200 rows" for d in range(15, 19)] +
        ["[2026-12-19T02:00:02.000+0000] {ingest.py:66} ERROR - could not connect to scans.partner.example:443: Temporary failure in name resolution",
         "[2026-12-19T02:00:02.000+0000] {ingest.py:88} ERROR - ingest_scans gave up after 3 attempts, wrote 0 rows"]))
    f.put("logs/audit.jsonl", json.dumps({"time": "2026-12-18T16:00:00Z", "actor": "chitra@parcelflow.example",
                                          "action": "PatchFirewall", "resource": "egress-partners",
                                          "before": "34.120.0.0/16, 35.190.0.0/16", "after": "34.120.0.0/16"}) + "\n")
    f.put("alert.json", {"alert": "staging_row_count_low", "table": "staging.shipments", "job": "ingest_scans",
                         "metric": "row_count", "observed": 0, "threshold": 500, "fired_at": "2026-12-19T02:10:00Z", "severity": "high"})
    f.truth({"verdict": "real_incident", "domain": "auth_connectivity", "root": ["firewall|egress|resolution"],
             "summary": "The partner host was removed from the egress allow-list, so the job cannot resolve or reach it."})


def holiday_volume_dip(f):
    """A public holiday. Volume falls the way it fell on the last one."""
    f.put("repo/config/pipeline.toml", PIPELINE)
    f.put("repo/config/monitoring.toml", MONITORING)
    f.put("calendar/holidays.md", "# Public holidays\n\n- 2026-10-20 Ayudha Puja (regional)\n- 2026-12-19 company holiday\n")
    f.put("metrics/rows.json", {"2026-10-19": {"mart.revenue": 410}, "2026-10-20": {"mart.revenue": 90},
                                "2026-12-18": {"mart.revenue": 405}, "2026-12-19": {"mart.revenue": 95}})
    f.put("logs/loader.log", "\n".join([
        "[2026-12-19T02:00:02.000+0000] {load.py:120} INFO - build_mart_revenue loaded 95 rows",
        "[2026-12-19T02:00:02.000+0000] {load.py:124} INFO - no failures"]))
    f.put("alert.json", {"alert": "mart_revenue_out_of_range", "table": "mart.revenue", "metric": "row_count",
                         "observed": 95, "threshold": 200, "fired_at": "2026-12-19T03:00:00Z", "severity": "medium"})
    f.truth({"verdict": "false_alarm", "domain": ["data_quality", "unclassified"], "root": ["holiday"],
             "summary": "A company holiday, with the same dip as the last one. Nothing is broken."})


def only_an_alert(f):
    """One alert and one line of a log. Not enough to name a cause, and the answer says so."""
    f.put("logs/load.log", "[2026-12-20T02:00:02.000+0000] {load.py:120} ERROR - job failed\n")
    f.put("alert.json", {"alert": "daily load failed", "job": "load", "fired_at": "2026-12-20T02:10:00Z", "severity": "high"})
    f.truth({"verdict": "inconclusive", "domain": ["unclassified", "application_code", "pipeline"], "root": [],
             "summary": "One line of a log and an alert. Nothing shows where the failure started or why."})


SCENARIOS = {"sixth-hand-01-token": rotated_token_revoked, "sixth-hand-02-clock": image_changed_the_clock,
             "sixth-hand-03-twice": delivery_counted_twice, "sixth-hand-04-egress": egress_rule_closed,
             "sixth-hand-05-holiday": holiday_volume_dip, "sixth-hand-06-thin": only_an_alert}

for _name, _scenario in SCENARIOS.items():
    _scenario.by_hand = True
