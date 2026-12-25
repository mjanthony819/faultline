"""An eighth set, written after the agent was frozen at tag blind8-frozen, and run once.

Six failure classes the earlier sets do not contain: a consumer group that rebalances itself to death, a
schedule narrowed to weekdays, a partner that moved its egress address, a storage quota, an upstream table
that was renamed, and a threshold breached by ordinary growth.

The rule for this set is the same as for the five blind sets: the agent is frozen first, the incidents and
their answer keys are written second, the run happens once, and the result is published whatever it says.
It is not blind in the strongest sense - the same author wrote the agent and the incidents - and the
results page says so.
"""
import json


def rebalance_loop(w):
    """The session timeout was cut, so a slow consumer leaves the group and rebalances forever."""
    w.put("metrics/lag.json", {f"2026-12-{d:02d}": {"orders_stream": 110 + d} for d in range(14, 20)}
          | {"2026-12-20": {"orders_stream": 48210}})
    log = [f"2026-12-{d:02d}T03:00:0{d % 6}Z INFO consumer polled 500 records, lag {110 + d}" for d in range(14, 20)]
    log += [f"2026-12-20T03:{m:02d}:00Z WARN consumer Member consumer-3 has left the group, triggering a rebalance" for m in range(4, 20, 2)]
    log += ["2026-12-20T03:22:00Z ERROR consumer no records polled in 6 minutes, group is rebalancing"]
    w.put("logs/consumer.log", "\n".join(log) + "\n")
    w.put("config/consumer.toml", '[consumer]\ngroup = "orders-stream"\nsession.timeout.ms = 10000\nheartbeat.interval.ms = 3000\nmax.poll.records = 500\n')
    w.put("change_requests.yaml", "- number: CHG0210\n  implemented_at: 2026-12-19T22:00:00Z\n  summary: Fail over faster when a consumer dies\n"
          "  files: [config/consumer.toml]\n  diff: |\n    --- a/config/consumer.toml\n    +++ b/config/consumer.toml\n    @@ -3 +3 @@\n"
          "    -session.timeout.ms = 45000\n    +session.timeout.ms = 10000\n")
    w.put("alert.json", {"alert": "consumer_lag_high", "entity": "orders_stream", "metric": "consumer_lag",
                         "observed": 48210, "threshold": 5000, "fired_at": "2026-12-20T04:00:00Z", "severity": "high"})
    w.truth({"verdict": "real_incident", "domain": "configuration_change", "root": ["session", "timeout"],
             "summary": "The session timeout was cut from 45s to 10s, so a slow poll leaves the group and the consumer rebalances instead of reading."})


def weekday_only_schedule(w):
    """The schedule was narrowed to weekdays. Saturday's run never started."""
    log = [f"2026-12-{d:02d}T02:00:03Z INFO scheduler run scheduled__2026-12-{d:02d} started" for d in range(14, 20)]
    log += ["2026-12-20T02:00:03Z INFO scheduler no run due for mart_rollup at this time"]
    w.put("logs/scheduler.log", "\n".join(log) + "\n")
    w.put("config/schedule.yaml", "jobs:\n  - name: mart_rollup\n    cron: \"0 2 * * 1-5\"\n    command: python -m rollup\n")
    w.put("commits.json", [{"sha": "a1b2c3d", "date": "2026-12-17T10:00:00Z", "message": "Run the rollup on weekdays only",
                            "files": ["config/schedule.yaml"],
                            "diff": "--- a/config/schedule.yaml\n+++ b/config/schedule.yaml\n@@ -3 +3 @@\n-    cron: \"0 2 * * *\"\n+    cron: \"0 2 * * 1-5\"\n"}])
    w.put("metrics/rows.json", {"2026-12-19": {"mart.rollup": 5210}, "2026-12-20": {"mart.rollup": 0}})
    w.put("alert.json", {"alert": "mart_rollup_row_count_low", "table": "mart.rollup", "metric": "row_count",
                         "observed": 0, "threshold": 1000, "fired_at": "2026-12-20T06:00:00Z", "severity": "high"})
    w.truth({"verdict": "real_incident", "domain": "configuration_change", "root": ["cron", "1-5|weekday"],
             "summary": "The cron expression was narrowed to Monday to Friday, so Saturday's rollup never ran."})


def partner_moved_its_address(w):
    """The partner moved its egress range. The allow-list still holds the old one, so every call is 403."""
    log = [f"2026-12-{d:02d}T02:00:04Z INFO ingest 200 OK, 400 rows from scans.partner.example" for d in range(14, 18)]
    log += [f"2026-12-18T02:00:0{m}Z ERROR ingest 403 Forbidden: source address 10.4.19.7 is not in the allow-list" for m in range(2, 8)]
    w.put("logs/api.log", "\n".join(log) + "\n")
    w.put("config/allowlist.yaml", "partner_ingest:\n  allowed_cidrs:\n    - 10.4.18.0/24\n")
    w.put("tickets/CHG-3301.md", "# CHG-3301 partner egress move\n\nThe partner moved its egress to 10.4.19.0/24 on 2026-12-18.\n"
                                 "Our side was not updated.\n")
    w.put("alert.json", {"alert": "ingest_auth_failures", "entity": "partner_ingest", "metric": "auth_failures",
                         "observed": 340, "threshold": 10, "fired_at": "2026-12-18T03:00:00Z", "severity": "high"})
    w.truth({"verdict": "real_incident", "domain": "auth_connectivity", "root": ["10.4.19|allow-list"],
             "summary": "The partner moved to 10.4.19.0/24 and our allow-list still only holds 10.4.18.0/24, so every call is refused."})


def storage_quota_hit(w):
    """The warehouse hit its storage quota, so the load could not write."""
    log = [f"2026-12-{d:02d}T01:00:05Z INFO load copied 5200 rows into fact_shipments" for d in range(14, 19)]
    log += ["2026-12-19T01:00:05Z ERROR load copy into fact_shipments failed: Quota exceeded: your warehouse storage usage is over the limit",
            "2026-12-19T01:00:06Z ERROR load job finished with 1 error, 0 rows written"]
    w.put("logs/load.log", "\n".join(log) + "\n")
    w.put("metrics/storage.json", {f"2026-12-{d:02d}": {"used_gb": 940 + d} for d in range(12, 20)})
    w.put("config/warehouse.yaml", "warehouse:\n  name: analytics\n  retention_days: 365\n  quota_gb: 950\n")
    w.put("alert.json", {"alert": "fact_shipments not loaded", "table": "fact_shipments", "job": "load",
                         "fired_at": "2026-12-19T02:00:00Z", "severity": "high"})
    w.truth({"verdict": "real_incident", "domain": ["pipeline", "data_quality"], "root": ["quota"],
             "summary": "The warehouse is at its storage quota, so the load could not write anything."})


def upstream_table_renamed(w):
    """The upstream renamed orders to orders_v2. The model still selects the old name."""
    w.put("dbt/models/shipments.sql", "select order_id, amount from analytics.orders\n")
    w.put("warehouse/catalog.json", {"tables": [{"name": "analytics.orders_v2", "created": "2026-12-16T09:00:00Z",
                                                 "note": "orders renamed to orders_v2 on 2026-12-16"}],
                                     "renamed": [{"from": "analytics.orders", "to": "analytics.orders_v2", "at": "2026-12-16T09:00:00Z"}]})
    w.put("logs/dbt.log", "\n".join([
        "2026-12-16T09:00:00Z INFO dbt run completed 42 models",
        "2026-12-17T09:00:04Z ERROR dbt Compilation Error in model shipments: relation \"analytics.orders\" does not exist",
        "2026-12-17T09:00:05Z ERROR dbt 1 of 42 models failed"]))
    w.put("alert.json", {"alert": "shipments_model_failed", "table": "mart.shipments", "model": "shipments",
                         "fired_at": "2026-12-17T09:10:00Z", "severity": "high"})
    w.truth({"verdict": "real_incident", "domain": ["schema_contract", "sql_transformation"], "root": ["orders_v2|renamed"],
             "summary": "The upstream renamed analytics.orders to analytics.orders_v2 and the model still selects the old name."})


def growth_breaches_a_stale_limit(w):
    """Orders grew 40% after a launch. The limit was set months ago and the data is fine."""
    rows = ["date,table,metric,value"]
    value = 1000
    for d in range(1, 22):
        value = round(value * 1.04)
        rows.append(f"2026-12-{d:02d},mart.orders,row_count,{value}")
    w.put("metrics/rows.csv", "\n".join(rows) + "\n")
    w.put("config/monitoring.yaml", "checks:\n  - name: mart_orders_out_of_range\n    table: mart.orders\n    metric: row_count\n    max: 1800\n    set_on: 2026-08-01\n")
    w.put("tickets/note.md", "# Pricing launch\n\nOrder volume is up about 40% since the pricing launch on 2026-12-01. Expected.\n")
    w.put("logs/load.log", "\n".join([f"2026-12-{d:02d}T01:00:05Z INFO load copied rows into mart.orders, no failures" for d in range(18, 22)]))
    w.put("alert.json", {"alert": "mart_orders_out_of_range", "table": "mart.orders", "metric": "row_count",
                         "observed": 2110, "threshold": 1800, "fired_at": "2026-12-21T02:00:00Z", "severity": "medium"})
    w.truth({"verdict": "false_alarm", "domain": ["data_quality", "unclassified"], "root": ["growth|launch|volume"],
             "summary": "Orders grew about 40% after the pricing launch. The limit was set in August and the data is fine."})


SCENARIOS = {"eighth-lag-rebalance": rebalance_loop, "eighth-cron-skipped": weekday_only_schedule,
             "eighth-allowlist": partner_moved_its_address, "eighth-quota": storage_quota_hit,
             "eighth-renamed-table": upstream_table_renamed, "eighth-growth": growth_breaches_a_stale_limit}

for _name, _scenario in SCENARIOS.items():
    _scenario.by_hand = True
