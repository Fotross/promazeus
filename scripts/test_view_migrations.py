import os
from pathlib import Path
import shlex
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.environ.get("RUN_POSTGRES_TESTS") == "1", "requires PostgreSQL; set RUN_POSTGRES_TESTS=1 and optionally PSQL")
class ViewMigrationTests(unittest.TestCase):
    def test_preserves_column_type_and_dependents_on_repeated_migrations(self):
        migrations = [
            (ROOT / "migrations/004_metric_samples_view.sql").read_text(),
            (ROOT / "migrations/006_integrated_view_raw_filter.sql").read_text(),
        ]
        for source_type, existing_type in [
            ("text", None),
            ("varchar(70)", None),
            ("varchar(70)", "varchar"),
            ("varchar(70)", "varchar(70)"),
            ("text", "text"),
        ]:
            with self.subTest(source_type=source_type, existing_type=existing_type):
                setup = f"""
                    BEGIN;
                    CREATE SCHEMA view_migration_regression;
                    SET LOCAL search_path TO view_migration_regression, pg_catalog;
                    CREATE TABLE metric_samples (
                        ts timestamptz, service_id bigint, metric_name {source_type},
                        labels jsonb, value double precision, sample_kind text,
                        sample_count bigint
                    );
                    CREATE TABLE metric_samples_rollup (
                        bucket_start timestamptz, service_id bigint, metric_name text,
                        labels jsonb, avg_value double precision, min_value double precision,
                        max_value double precision, sample_count bigint
                    );
                    INSERT INTO metric_samples VALUES
                        (now(), 1, 'sensor', '{{}}', 2, 'raw', 1);
                """
                if existing_type:
                    setup += f"""
                        CREATE VIEW metric_samples_integrated AS
                        SELECT ts, service_id, CAST(metric_name AS {existing_type}) AS metric_name,
                            labels, value, value AS min_value, value AS max_value,
                            sample_count, false AS is_rollup
                        FROM metric_samples;
                    """
                else:
                    setup += migrations[0]
                setup += """
                    CREATE VIEW dependent_metrics AS SELECT * FROM metric_samples_integrated;
                    CREATE TEMP TABLE original_view_column AS
                    SELECT atttypid, atttypmod FROM pg_attribute
                    WHERE attrelid = 'metric_samples_integrated'::regclass AND attname = 'metric_name';
                """
                assertions = """
                    DO $assert$
                    BEGIN
                        IF NOT EXISTS (
                            SELECT 1 FROM pg_attribute current_column, original_view_column original
                            WHERE current_column.attrelid = 'metric_samples_integrated'::regclass
                              AND current_column.attname = 'metric_name'
                              AND current_column.atttypid = original.atttypid
                              AND current_column.atttypmod = original.atttypmod
                        ) THEN
                            RAISE EXCEPTION 'view column type changed';
                        END IF;
                        IF (SELECT count(*) FROM dependent_metrics WHERE metric_name = 'sensor') <> 1 THEN
                            RAISE EXCEPTION 'dependent view no longer returns expected data';
                        END IF;
                    END;
                    $assert$;
                """
                statement = setup + (migrations[0] + assertions + migrations[1] + assertions) * 2 + "ROLLBACK;"
                command = shlex.split(os.environ.get("PSQL", "psql"))
                result = subprocess.run(
                    command + ["-X", "-v", "ON_ERROR_STOP=1"],
                    input=statement, text=True, capture_output=True,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
