import json
from pathlib import Path
import re
import sqlite3
import unittest


ROOT = Path(__file__).resolve().parents[1]


class DashboardQueryTests(unittest.TestCase):
    def setUp(self):
        self.overview = json.loads((ROOT / "grafana/dashboards/metrics-overview.json").read_text())
        self.statistics = json.loads((ROOT / "grafana/dashboards/metrics-statistics.json").read_text())
        self.database = sqlite3.connect(":memory:")
        self.addCleanup(self.database.close)
        self.database.executescript("""
            CREATE TABLE metric_samples (
                ts INTEGER, service_id INTEGER, metric_name TEXT, labels TEXT, value REAL,
                sample_kind TEXT DEFAULT 'raw', resolution_seconds INTEGER DEFAULT 0,
                sample_count INTEGER DEFAULT 1
            );
            CREATE TABLE metric_samples_rollup (
                bucket_start INTEGER, service_id INTEGER, metric_name TEXT, labels TEXT,
                min_value REAL, max_value REAL, avg_value REAL, sample_count INTEGER
            );
            INSERT INTO metric_samples_rollup VALUES
                (0, 1, 'sensor', '{"device":"a"}', 10, 30, 20, 3),
                (30, 1, 'sensor', '{"device":"a"}', 90, 90, 90, 1),
                (0, 1, 'sensor', '{"device":"b"}', -5, -5, -5, 1),
                (30, 1, 'sensor', '{"device":"b"}', 5, 15, 10, 2),
                (-60, 1, 'sensor', '{"device":"a"}', 9999, 9999, 9999, 100),
                (120, 1, 'sensor', '{"device":"a"}', 9999, 9999, 9999, 100),
                (0, 2, 'sensor', '{"device":"a"}', 9999, 9999, 9999, 100);
            INSERT INTO metric_samples
                (ts, service_id, metric_name, labels, value, sample_kind, resolution_seconds, sample_count)
            SELECT bucket_start, service_id, metric_name, labels, avg_value, 'aggregate', 30, sample_count
            FROM metric_samples_rollup;
            INSERT INTO metric_samples (ts, service_id, metric_name, labels, value) VALUES
                (60, 1, 'sensor', '{"device":"a"}', 10),
                (61, 1, 'sensor', '{"device":"a"}', 20);
        """)

    def execute_target(self, target, service_id=1, interval_seconds=60):
        statement = target["rawSql"].replace("${service_id}", str(service_id))
        statement = re.sub(
            r"\$__timeGroupAlias\((\w+), '\$\{bucket_interval\}'\)",
            lambda match: f"CAST({match[1]} / {interval_seconds} AS INTEGER) * {interval_seconds} AS time",
            statement,
        )
        statement = re.sub(r"\$__timeFilter\((\w+)\)", lambda match: f"{match[1]} >= 0 AND {match[1]} < 120", statement)
        statement = statement.replace("::text", "").replace("::double precision", " * 1.0")
        statement = statement.replace("run_id ~ '${run_id:regex}'", "run_id LIKE '%'")
        statement = re.sub(
            r"metric_samples_range\(\$__timeFrom\(\), \$__timeTo\(\), (\d+)\)",
            r"(SELECT * FROM metric_samples WHERE service_id = \1)", statement,
        )
        statement = re.sub(
            r"metric_samples_statistics_range\(\$__timeFrom\(\), \$__timeTo\(\), (\d+)\)",
            r"(SELECT * FROM metric_samples_rollup WHERE service_id = \1)", statement,
        )
        return self.database.execute(statement).fetchall()

    def test_overview_reads_main_table_with_weighted_averages(self):
        target = self.overview["panels"][0]["targets"][0]
        self.assertNotIn("metric_samples_integrated", target["rawSql"])
        self.assertNotIn("metric_samples_rollup", target["rawSql"])
        self.assertEqual(self.execute_target(target), [
            (0, 'sensor {"device":"a"}', 37.5),
            (0, 'sensor {"device":"b"}', 5),
            (60, 'sensor {"device":"a"}', 15),
        ])

    def test_raw_and_aggregate_rows_in_one_display_bucket(self):
        self.database.execute("INSERT INTO metric_samples (ts, service_id, metric_name, labels, value) VALUES (10, 1, 'sensor', '{\"device\":\"a\"}', 50)")
        result = self.execute_target(self.overview["panels"][0]["targets"][0])
        self.assertEqual(result[0], (0, 'sensor {"device":"a"}', 40))

    def test_rollup_extrema_and_weighted_average(self):
        panel = self.statistics["panels"][0]
        for target, expected in zip(panel["targets"], [
            [(0, 'sensor {"device":"a"} avg', 37.5), (0, 'sensor {"device":"b"} avg', 5)],
            [(0, 'sensor {"device":"a"} min', 10), (0, 'sensor {"device":"b"} min', -5)],
            [(0, 'sensor {"device":"a"} max', 90), (0, 'sensor {"device":"b"} max', 15)],
        ]):
            with self.subTest(target=target["refId"]):
                self.assertEqual(self.execute_target(target), expected)

    def test_original_counts_and_row_reduction(self):
        counts = self.execute_target(self.statistics["panels"][1]["targets"][0])
        reduction = self.execute_target(self.statistics["panels"][2]["targets"][0])
        self.assertEqual(counts, [(0, 'sensor {"device":"a"}', 4), (0, 'sensor {"device":"b"}', 3)])
        self.assertEqual(reduction, [(0, 'sensor {"device":"a"}', 2), (0, 'sensor {"device":"b"}', 1.5)])

    def test_summary_preserves_labels_and_ignores_raw_rows(self):
        result = self.execute_target(self.statistics["panels"][3]["targets"][0])
        self.assertEqual(result, [
            ('sensor', '{"device":"a"}', 10, 37.5, 90, 4, 2),
            ('sensor', '{"device":"b"}', -5, 5, 15, 3, 2),
        ])

    def test_empty_service_and_time_range(self):
        for dashboard in (self.overview, self.statistics):
            for panel in dashboard["panels"]:
                for target in panel["targets"]:
                    with self.subTest(dashboard=dashboard["uid"], panel=panel["id"], target=target["refId"]):
                        self.assertEqual(self.execute_target(target, service_id=99), [])
        self.database.execute("DELETE FROM metric_samples_rollup")
        for panel in self.statistics["panels"]:
            for target in panel["targets"]:
                self.assertEqual(self.execute_target(target), [])

    def test_dashboard_configuration(self):
        for dashboard in (self.overview, self.statistics):
            variables = {variable["name"]: variable for variable in dashboard["templating"]["list"]}
            self.assertIn("service_id", variables)
            self.assertTrue(dashboard["links"][0]["includeVars"])
            self.assertTrue(dashboard["links"][0]["keepTime"])
            for panel in dashboard["panels"]:
                if panel["type"] == "timeseries":
                    self.assertEqual(panel["interval"], "30s")
                    self.assertEqual(panel["maxDataPoints"], 1000)
                    for target in panel["targets"]:
                        self.assertIn("'${bucket_interval}'", target["rawSql"])

    def test_query_interval_variable_in_every_dashboard(self):
        load = json.loads((ROOT / "grafana/dashboards/load-test.json").read_text())
        for dashboard in (self.overview, self.statistics, load):
            interval = next(variable for variable in dashboard["templating"]["list"] if variable["name"] == "bucket_interval")
            self.assertEqual(interval["type"], "interval")
            self.assertTrue(interval["auto"])
            self.assertEqual(interval["auto_min"], "1s")
            self.assertEqual(interval["current"]["value"], "30s")
            self.assertIn("1s", interval["query"].split(","))
            self.assertIn("1d", interval["query"].split(","))
            for panel in dashboard["panels"]:
                if panel["type"] == "timeseries":
                    for target in panel["targets"]:
                        self.assertIn("'${bucket_interval}'", target["rawSql"])

    def test_metric_dashboards_use_range_router(self):
        for dashboard in (self.overview, self.statistics):
            for panel in dashboard["panels"]:
                for target in panel["targets"]:
                    self.assertIn("$__timeFrom()", target["rawSql"])
                    self.assertIn("$__timeTo()", target["rawSql"])
        migration = (ROOT / "migrations/009_hierarchical_metric_rollups.sql").read_text()
        self.assertIn("metric_samples_5m", migration)
        self.assertIn("metric_samples_1h", migration)
        self.assertIn("metric_samples_1d", migration)
        self.assertIn("range_end - range_start <= INTERVAL '6 hours'", migration)
        self.assertIn("range_end - range_start <= INTERVAL '90 days'", migration)

    def test_smoke_resolves_dashboard_interval_variable(self):
        smoke = (ROOT / "scripts/smoke.py").read_text()
        self.assertIn('.replace("${bucket_interval}", "1s")', smoke)

    def test_metric_name_limit_migration_is_non_rewriting(self):
        migration = (ROOT / "migrations/010_metric_name_limit.sql").read_text()
        self.assertIn("char_length(metric_name) <= 70", migration)
        self.assertIn("NOT VALID", migration)
        self.assertNotIn("ALTER COLUMN metric_name TYPE", migration)

    def test_resolution_dashboard_exposes_all_rollup_layers(self):
        dashboard = json.loads((ROOT / "grafana/dashboards/metrics-resolution.json").read_text())
        self.assertEqual(dashboard["uid"], "promazeus-resolution")
        self.assertEqual({variable["name"] for variable in dashboard["templating"]["list"]}, {"service_id", "bucket_interval"})
        sql = " ".join(target["rawSql"] for panel in dashboard["panels"] for target in panel["targets"])
        for relation in ("metric_samples_5m", "metric_samples_1h", "metric_samples_1d", "metric_samples_rollup"):
            self.assertIn(relation, sql)

    def test_custom_interval_changes_weighted_chart_buckets(self):
        target = self.overview["panels"][0]["targets"][0]
        rows = self.execute_target(target, interval_seconds=30)
        self.assertIn((0, 'sensor {"device":"a"}', 20), rows)
        self.assertIn((30, 'sensor {"device":"a"}', 90), rows)
        self.assertIn((0, 'sensor {"device":"a"}', 37.5), self.execute_target(target))
        self.assertIn((60, 'sensor {"device":"a"}', 10), self.execute_target(target, interval_seconds=1))
        self.assertIn((61, 'sensor {"device":"a"}', 20), self.execute_target(target, interval_seconds=1))
        self.assertIn((0, 'sensor {"device":"a"}', 30), self.execute_target(target, interval_seconds=120))

    def test_load_dashboard_groups_snapshots_by_interval_and_run(self):
        self.database.executescript("""
            CREATE TABLE load_test_observations (
                ts INTEGER, run_id TEXT, write_rate REAL, query_p95_ms REAL,
                cpu_percent REAL, memory_percent REAL, services INTEGER,
                scrape_errors INTEGER, query_errors INTEGER
            );
            INSERT INTO load_test_observations VALUES
                (0, 'first', 10, 20, 30, 40, 2, 1, 0),
                (30, 'first', 30, 40, 50, 60, 4, 3, 2),
                (0, 'second', 100, 200, 300, 400, 20, 10, 10);
        """)
        load = json.loads((ROOT / "grafana/dashboards/load-test.json").read_text())
        for panel, expected in zip(load["panels"][:5], (20, 30, 40, 50, 3)):
            rows = self.execute_target(panel["targets"][0])
            self.assertEqual(rows[0], (0, expected, 'first'))
            self.assertEqual(len(rows), 2)
        self.assertEqual(self.execute_target(load["panels"][5]["targets"][0])[0], (0, 3, 2, 'first'))

    def test_load_dashboard_persists_stage_summary_query(self):
        load = json.loads((ROOT / "grafana/dashboards/load-test.json").read_text())
        summary_query = load["panels"][6]["targets"][0]["rawSql"]
        self.assertIn("load_test_stage_results", summary_query)
        self.assertIn("run_id", summary_query)
        self.assertIn("chart_p95_ms", summary_query)

    def test_compatibility_view_returns_statistics_without_duplicate_samples(self):
        migration = (ROOT / "migrations/006_integrated_view_raw_filter.sql").read_text()
        statement = migration.split("$view$")[1].replace("%1$s", "TEXT")
        self.database.executescript(statement.replace("CREATE OR REPLACE VIEW", "CREATE VIEW"))
        self.assertEqual(
            self.database.execute("SELECT count(*) FROM metric_samples_integrated").fetchone(),
            self.database.execute("SELECT count(*) FROM metric_samples").fetchone(),
        )
        self.assertEqual(self.database.execute(
            "SELECT value, min_value, max_value, sample_count, is_rollup "
            "FROM metric_samples_integrated WHERE service_id = 1 AND ts = 0 AND labels = '{\"device\":\"a\"}'"
        ).fetchone(), (20, 10, 30, 3, 1))
        self.assertEqual(self.database.execute(
            "SELECT value, min_value, max_value, sample_count, is_rollup "
            "FROM metric_samples_integrated WHERE service_id = 1 AND ts = 60"
        ).fetchone(), (10, 10, 10, 1, 0))

    def test_compatibility_view_keeps_aggregate_without_statistics(self):
        migration = (ROOT / "migrations/006_integrated_view_raw_filter.sql").read_text()
        statement = migration.split("$view$")[1].replace("%1$s", "TEXT")
        self.database.executescript(statement.replace("CREATE OR REPLACE VIEW", "CREATE VIEW"))
        self.database.execute("DELETE FROM metric_samples_rollup")
        self.assertEqual(self.database.execute(
            "SELECT value, min_value, max_value FROM metric_samples_integrated "
            "WHERE service_id = 1 AND ts = 0 AND labels = '{\"device\":\"a\"}'"
        ).fetchone(), (20, 20, 20))


if __name__ == "__main__":
    unittest.main()
