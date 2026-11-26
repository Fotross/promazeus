import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent))
from one_year_chart_test import METRICS, sample_count


class OneYearChartTestUnitTests(unittest.TestCase):
    def test_one_year_three_service_seven_metric_row_count(self):
        self.assertEqual(sample_count(365, 3, 1, len(METRICS)), 662256000)

    def test_custom_interval_reduces_expected_rows(self):
        self.assertEqual(sample_count(365, 3, 30, len(METRICS)), 22075200)

    def test_service_insert_uses_repository_schema_column(self):
        source = (Path(__file__).with_name("one_year_chart_test.py")).read_text()
        self.assertIn("scrape_interval_seconds", source)
        self.assertNotIn("INSERT INTO services (name, target_url, interval_seconds", source)
        self.assertIn("int(row.splitlines()[0].strip())", source)

    def test_benchmark_uses_range_router_and_refreshes_rollups(self):
        source = (Path(__file__).with_name("one_year_chart_test.py")).read_text()
        self.assertIn("metric_samples_range($__timeFrom(), $__timeTo(), SERVICE_ID)", source)
        self.assertIn("refresh_continuous_aggregate", source)


if __name__ == "__main__":
    unittest.main()
