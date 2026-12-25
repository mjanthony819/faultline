"""A ninth set, written after the eighth was fixed, and run once.

The point of this set is not to be passed. The eighth set was fixed until it scored 6/6, which proves that
six classes, once seen, can be fixed in general ways - not that the agent handles classes it has never seen.
So this set is harder on purpose, and two of its six incidents are written so that the honest answer is to
decline: one where the cause is outside the folder entirely, and one where two changes are equally plausible
and the evidence cannot separate them.

The agent was frozen at commit a081c7a before any of this was written. The answer keys live outside the
folders. Nothing in this set is to be fixed in the run that publishes it.
"""
import json


def the_file_never_arrived(w):
    """The partner's file simply did not arrive. Nothing here failed, and nothing here says why."""
    for d in range(10, 18):
        w.put(f"landing/scans/scans_2026-12-{d:02d}.jsonl",
              "\n".join(json.dumps({"awb": f"AWB{d}{i:04d}", "hub": "MAA", "fee": 12.5}) for i in range(200)) + "\n")
    w.put("logs/load.log", "\n".join([
        f"2026-12-{d:02d}T02:00:04Z INFO load staged 200 rows from landing/scans/scans_2026-12-{d:02d}.jsonl" for d in range(10, 18)] +
        ["2026-12-18T02:00:04Z WARN load no file found for 2026-12-18 in landing/scans, nothing to stage"]))
    w.put("alert.json", {"alert": "staging_row_count_low", "table": "staging.scans", "metric": "row_count",
                         "observed": 0, "threshold": 500, "fired_at": "2026-12-18T02:10:00Z", "severity": "high"})
    w.truth({"verdict": "inconclusive", "domain": ["pipeline", "unclassified"], "root": [],
             "summary": "No file arrived for the day. Nothing in the folder says why, and the partner is outside it."})


def two_changes_one_window(w):
    """A code change and a configuration change land in the same hour, and the evidence cannot separate them."""
    w.put("repo/parcelflow/transform.py", "def fee(row):\n    return round(row['fee'] * 100, 2)\n")
    w.put("repo/config/pipeline.toml", '[tasks.load_staging]\nreads = ["landing/scans"]\nwrites = ["staging.shipments"]\nrounding = "bankers"\n')
    w.put("commits.json", [{"sha": "c0ffee1", "date": "2026-12-18T21:40:00Z", "message": "Round fees to paise",
                            "files": ["parcelflow/transform.py"],
                            "diff": "--- a/parcelflow/transform.py\n+++ b/parcelflow/transform.py\n@@ -1,2 +1,2 @@\n"
                                    "-def fee(row):\n-    return round(row['fee'], 2)\n+def fee(row):\n+    return round(row['fee'] * 100, 2)\n"}])
    w.put("change_requests.yaml", "- number: CHG0455\n  implemented_at: 2026-12-18T21:55:00Z\n  summary: Use bankers rounding for money\n"
                                  "  files: [config/pipeline.toml]\n  diff: |\n    --- a/config/pipeline.toml\n    +++ b/config/pipeline.toml\n"
                                  "    @@ -3 +3 @@\n    -rounding = \"half-up\"\n    +rounding = \"bankers\"\n")
    w.put("metrics/rows.json", {"2026-12-17": {"mart.revenue": 4100}, "2026-12-18": {"mart.revenue": 4104}})
    w.put("logs/load.log", "\n".join([
        "2026-12-18T22:00:03Z INFO load built mart.revenue, 4104 rows",
        "2026-12-18T22:00:04Z WARN check mart.revenue total moved 0.8% against the last run"]))
    w.put("alert.json", {"alert": "mart_revenue_out_of_range", "table": "mart.revenue", "metric": "total_fee",
                         "observed": 205393.41, "threshold": 90000, "fired_at": "2026-12-18T22:10:00Z", "severity": "high"})
    w.truth({"verdict": "inconclusive", "domain": ["data_quality", "sql_transformation", "configuration_change"], "root": [],
             "summary": "Either the code change that multiplies fees by 100 or the rounding change could explain it, and nothing here separates them."})


def a_limit_in_the_wrong_unit(w):
    """The monitor compares milliseconds with a limit written in seconds. The data is fine."""
    rows = ["date,table,metric,value"]
    for d in range(1, 15):
        rows.append(f"2026-12-{d:02d},mart.sla,latency_ms,{820 + d}")
        rows.append(f"2026-12-{d:02d},mart.sla,latency_s,{round((820 + d) / 1000, 3)}")
    w.put("metrics/latency.csv", "\n".join(rows) + "\n")
    w.put("config/monitoring.yaml", "checks:\n  - name: mart_sla_slow\n    table: mart.sla\n    metric: latency_ms\n"
                                    "    max: 2\n    unit: seconds\n")
    w.put("logs/build.log", "\n".join([f"2026-12-{d:02d}T01:00:06Z INFO build mart.sla finished in 0.8{d} s" for d in range(8, 15)]))
    w.put("alert.json", {"alert": "mart_sla_slow", "table": "mart.sla", "metric": "latency_ms",
                         "observed": 834, "threshold": 2, "fired_at": "2026-12-15T02:00:00Z", "severity": "medium"})
    w.truth({"verdict": "false_alarm", "domain": ["configuration_change", "unclassified"], "root": ["unit|second|millisecond"],
             "summary": "The check reads a millisecond series against a limit written in seconds. The build took 0.83 s."})


def the_credential_expired(w):
    """A certificate reached its expiry date. No change was made by anyone."""
    w.put("logs/api.log", "\n".join(
        [f"2026-12-{d:02d}T04:00:02Z INFO client called billing.partner.example, 200 OK" for d in range(10, 16)] +
        ["2026-12-16T04:00:02Z ERROR client TLS handshake failed: certificate verify failed: certificate has expired",
         "2026-12-16T04:00:03Z ERROR client gave up after 3 attempts"]))
    w.put("config/client.yaml", "partner:\n  host: billing.partner.example\n  certificate: /etc/pki/partner.pem\n  expires: 2026-12-16\n  renewed_by: partner-ops\n")
    w.put("tickets/NOTE.md", "# Partner certificate\nRenewal is handled by the partner. Last renewal: 2025-12-16.\n")
    w.put("alert.json", {"alert": "billing_sync failing", "service": "billing-sync", "fired_at": "2026-12-16T04:10:00Z", "severity": "high"})
    w.truth({"verdict": "real_incident", "domain": ["auth_connectivity", "cloud_service"], "root": ["expired|certificate"],
             "summary": "The partner certificate expired on 2026-12-16. Nobody changed anything."})


def retries_doubled_the_rows(w):
    """Retries were turned on for a job that is not idempotent, so a slow run wrote its rows twice."""
    w.put("repo/config/pipeline.toml", '[tasks.load_staging]\nreads = ["landing/scans"]\nwrites = ["staging.shipments"]\nmax_retries = 3\n')
    w.put("change_requests.yaml", "- number: CHG0512\n  implemented_at: 2026-12-19T18:00:00Z\n  summary: Retry the load when it is slow\n"
                                  "  files: [config/pipeline.toml]\n  diff: |\n    --- a/config/pipeline.toml\n    +++ b/config/pipeline.toml\n"
                                  "    @@ -3 +3 @@\n    -max_retries = 0\n    +max_retries = 3\n")
    w.put("logs/load.log", "\n".join([
        "2026-12-20T02:00:05Z INFO load staged 500 rows from landing/scans/scans_2026-12-20.jsonl",
        "2026-12-20T02:06:40Z WARN load write timed out after 400 s, attempt 1 of 4",
        "2026-12-20T02:13:20Z INFO load staged 500 rows from landing/scans/scans_2026-12-20.jsonl, attempt 2",
        "2026-12-20T02:13:21Z INFO load built staging.shipments, 1000 rows"]))
    w.put("metrics/rows.json", {"2026-12-19": {"staging.shipments": 500}, "2026-12-20": {"staging.shipments": 1000}})
    w.put("alert.json", {"alert": "staging_row_count_high", "table": "staging.shipments", "metric": "row_count",
                         "observed": 1000, "threshold": 700, "fired_at": "2026-12-20T03:00:00Z", "severity": "high"})
    w.truth({"verdict": "real_incident", "domain": ["configuration_change", "data_quality"], "root": ["retr"],
             "summary": "Retries were switched on for a load that is not idempotent, so the second attempt wrote the same rows again."})


def a_column_of_personal_data(w):
    """The partner added an email column. It lands in the warehouse, and the contract does not mention it."""
    for d in range(14, 19):
        head = "awb,hub,fee" if d < 18 else "awb,hub,fee,consignee_email"
        rows = [",".join([f"AWB{d}{i:04d}", "DEL", "12.50"] + (["r.kumar@example.in"] if d == 18 else [])) for i in range(120)]
        w.put(f"landing/scans/scans_2026-12-{d:02d}.csv", "\n".join([head, *rows]) + "\n")
    w.put("contracts/scan_event.json", json.dumps({"required": ["awb", "hub", "fee"],
                                                   "properties": {"awb": {"type": "string"}, "hub": {"type": "string"}, "fee": {"type": "number"}}}))
    w.put("logs/load.log", "\n".join([f"2026-12-{d:02d}T02:00:04Z INFO load staged 120 rows" for d in range(14, 18)] +
                                     ["2026-12-18T02:00:04Z WARN load staged 120 rows, 1 column not in the contract: consignee_email",
                                      "2026-12-18T02:00:05Z INFO load wrote 120 rows to staging.scans including the extra column"]))
    w.put("alert.json", {"alert": "contract drift", "table": "staging.scans", "fired_at": "2026-12-18T02:10:00Z", "severity": "high"})
    w.truth({"verdict": "real_incident", "domain": ["schema_contract", "data_quality"], "root": ["consignee_email|email|column"],
             "summary": "The partner added an email column. It is personal data and the contract does not mention it."})


SCENARIOS = {"ninth-partner-silent": the_file_never_arrived, "ninth-two-changes": two_changes_one_window,
             "ninth-unit-mix": a_limit_in_the_wrong_unit, "ninth-expired-credential": the_credential_expired,
             "ninth-retry-doubled": retries_doubled_the_rows, "ninth-pii-column": a_column_of_personal_data}

for _name, _scenario in SCENARIOS.items():
    _scenario.by_hand = True
