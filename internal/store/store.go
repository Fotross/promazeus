package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	_ "github.com/jackc/pgx/v4/stdlib"
	"promazeus/internal/metrics"
)

type Service struct {
	ID              int64      `json:"id"`
	Name            string     `json:"name"`
	TargetURL       string     `json:"target_url"`
	IntervalSeconds int        `json:"interval_seconds"`
	Enabled         bool       `json:"enabled"`
	LastScrapeAt    *time.Time `json:"last_scrape_at,omitempty"`
	LastError       string     `json:"last_error,omitempty"`
}

type Store struct{ db *sql.DB }

const scrapeBatchSize = 1000

type CompactionConfig struct {
	After       time.Duration
	Bucket      time.Duration
	LockTimeout time.Duration
}

func Open(databaseURL string) (*Store, error) {
	db, err := sql.Open("pgx", databaseURL)
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(10)
	db.SetMaxIdleConns(5)
	return &Store{db: db}, nil
}

func (s *Store) Close() error { return s.db.Close() }

func (s *Store) Ping(ctx context.Context) error { return s.db.PingContext(ctx) }

func (s *Store) ListServices(ctx context.Context) ([]Service, error) {
	rows, err := s.db.QueryContext(ctx, `SELECT id, name, target_url, scrape_interval_seconds, enabled, last_scrape_at, COALESCE(last_error, '') FROM services ORDER BY name`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	services := make([]Service, 0)
	for rows.Next() {
		var service Service
		if err := rows.Scan(&service.ID, &service.Name, &service.TargetURL, &service.IntervalSeconds, &service.Enabled, &service.LastScrapeAt, &service.LastError); err != nil {
			return nil, err
		}
		services = append(services, service)
	}
	return services, rows.Err()
}

func (s *Store) GetService(ctx context.Context, id int64) (Service, error) {
	var service Service
	err := s.db.QueryRowContext(ctx, `SELECT id, name, target_url, scrape_interval_seconds, enabled, last_scrape_at, COALESCE(last_error, '') FROM services WHERE id = $1`, id).Scan(&service.ID, &service.Name, &service.TargetURL, &service.IntervalSeconds, &service.Enabled, &service.LastScrapeAt, &service.LastError)
	return service, err
}

func (s *Store) CreateService(ctx context.Context, service Service) (Service, error) {
	err := s.db.QueryRowContext(ctx, `INSERT INTO services (name, target_url, scrape_interval_seconds) VALUES ($1, $2, $3) RETURNING id, name, target_url, scrape_interval_seconds, enabled, last_scrape_at, COALESCE(last_error, '')`, service.Name, service.TargetURL, service.IntervalSeconds).Scan(&service.ID, &service.Name, &service.TargetURL, &service.IntervalSeconds, &service.Enabled, &service.LastScrapeAt, &service.LastError)
	return service, err
}

func (s *Store) DeleteService(ctx context.Context, id int64) error {
	_, err := s.db.ExecContext(ctx, `DELETE FROM services WHERE id = $1`, id)
	return err
}

func (s *Store) RecordScrape(ctx context.Context, id int64, samples []metrics.Sample, scrapeErr error) error {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	if scrapeErr == nil {
		for start := 0; start < len(samples); start += scrapeBatchSize {
			end := start + scrapeBatchSize
			if end > len(samples) {
				end = len(samples)
			}
			if err := insertSampleBatch(ctx, tx, id, samples[start:end]); err != nil {
				return fmt.Errorf("record scrape: %w", err)
			}
		}
		_, err = tx.ExecContext(ctx, `UPDATE services SET last_scrape_at = now(), last_error = NULL WHERE id = $1`, id)
	} else {
		_, err = tx.ExecContext(ctx, `UPDATE services SET last_scrape_at = now(), last_error = $2 WHERE id = $1`, id, scrapeErr.Error())
	}
	if err != nil {
		return fmt.Errorf("record scrape: %w", err)
	}
	return tx.Commit()
}

func insertSampleBatch(ctx context.Context, tx *sql.Tx, id int64, samples []metrics.Sample) error {
	var query strings.Builder
	query.WriteString(`INSERT INTO metric_samples (ts, service_id, metric_name, labels, value) VALUES `)
	args := make([]any, 0, len(samples)*4)
	for index, sample := range samples {
		labels, err := json.Marshal(sample.Labels)
		if err != nil {
			return err
		}
		if index > 0 {
			query.WriteString(", ")
		}
		parameter := index*4 + 1
		fmt.Fprintf(&query, "(now(), $%d, $%d, $%d::jsonb, $%d)", parameter, parameter+1, parameter+2, parameter+3)
		args = append(args, id, sample.Name, string(labels), sample.Value)
	}
	_, err := tx.ExecContext(ctx, query.String(), args...)
	return err
}

func (s *Store) CompactOldSamples(ctx context.Context, config CompactionConfig) (int64, error) {
	if config.After <= 0 || config.Bucket <= 0 || config.After < config.Bucket {
		return 0, fmt.Errorf("invalid compaction configuration")
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return 0, err
	}
	defer tx.Rollback()
	if config.LockTimeout > 0 {
		if _, err = tx.ExecContext(ctx, `SELECT set_config('lock_timeout', $1, true)`, config.LockTimeout.String()); err != nil {
			return 0, fmt.Errorf("set compaction lock timeout: %w", err)
		}
	}
	var acquired bool
	if err = tx.QueryRowContext(ctx, `SELECT pg_try_advisory_xact_lock(hashtext('promazeus:metric-compaction'))`).Scan(&acquired); err != nil {
		return 0, fmt.Errorf("acquire compaction lock: %w", err)
	}
	if !acquired {
		return 0, nil
	}
	var cutover time.Time
	if err = tx.QueryRowContext(ctx,
		`SELECT time_bucket($1::interval, now() - $2::interval)`, durationLiteral(config.Bucket), durationLiteral(config.After),
	).Scan(&cutover); err != nil {
		return 0, fmt.Errorf("calculate compaction cutover: %w", err)
	}
	if _, err = tx.ExecContext(ctx, `
		CREATE TEMP TABLE metric_compaction_batch ON COMMIT DROP AS
		SELECT time_bucket($1::interval, ts) AS bucket_start, service_id, metric_name, labels,
			min(value) AS min_value, max(value) AS max_value, avg(value) AS avg_value, count(*) AS sample_count
		FROM metric_samples
		WHERE sample_kind = 'raw' AND ts < $2
		GROUP BY 1, service_id, metric_name, labels`, durationLiteral(config.Bucket), cutover); err != nil {
		return 0, fmt.Errorf("build metric compaction batch: %w", err)
	}
	if _, err = tx.ExecContext(ctx, `
		INSERT INTO metric_samples_rollup
			(bucket_start, service_id, metric_name, labels, min_value, max_value, avg_value, sample_count)
		SELECT bucket_start, service_id, metric_name, labels,
			min_value, max_value, avg_value, sample_count
		FROM metric_compaction_batch
		ON CONFLICT (bucket_start, service_id, metric_name, labels) DO UPDATE SET
			min_value = EXCLUDED.min_value,
			max_value = EXCLUDED.max_value,
			avg_value = EXCLUDED.avg_value,
			sample_count = EXCLUDED.sample_count`); err != nil {
		return 0, fmt.Errorf("write metric rollups: %w", err)
	}
	if _, err = tx.ExecContext(ctx, `
		INSERT INTO metric_samples
			(ts, service_id, metric_name, labels, value, sample_kind, resolution_seconds, sample_count)
		SELECT bucket_start, service_id, metric_name, labels, avg_value,
			'aggregate', EXTRACT(EPOCH FROM $1::interval)::INTEGER, sample_count
		FROM metric_compaction_batch
		ON CONFLICT (ts, service_id, metric_name, labels) WHERE sample_kind = 'aggregate' DO UPDATE SET
			value = EXCLUDED.value,
			resolution_seconds = EXCLUDED.resolution_seconds,
			sample_count = EXCLUDED.sample_count`, durationLiteral(config.Bucket)); err != nil {
		return 0, fmt.Errorf("write aggregate metric samples: %w", err)
	}
	result, err := tx.ExecContext(ctx, `DELETE FROM metric_samples WHERE sample_kind = 'raw' AND ts < $1`, cutover)
	if err != nil {
		return 0, fmt.Errorf("delete compacted samples: %w", err)
	}
	if err = tx.Commit(); err != nil {
		return 0, fmt.Errorf("commit compaction: %w", err)
	}
	deleted, err := result.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("read compaction count: %w", err)
	}
	return deleted, nil
}

func durationLiteral(duration time.Duration) string {
	return fmt.Sprintf("%d microseconds", duration.Microseconds())
}
