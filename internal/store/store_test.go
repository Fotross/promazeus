package store

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"encoding/json"
	"errors"
	"fmt"
	"reflect"
	"strings"
	"testing"

	"promazeus/internal/metrics"
)

func TestRecordScrapeBatches(t *testing.T) {
	for _, sampleCount := range []int{0, 1, 7, 1000, 1001, 2001} {
		t.Run(fmt.Sprint(sampleCount), func(t *testing.T) {
			state := &recordingDatabase{}
			store := newRecordingStore(t, state)
			samples := makeSamples(sampleCount)
			if err := store.RecordScrape(context.Background(), 42, samples, nil); err != nil {
				t.Fatal(err)
			}
			batchCount := (sampleCount + scrapeBatchSize - 1) / scrapeBatchSize
			if len(state.executions) != batchCount+1 {
				t.Fatalf("got %d statements, want %d", len(state.executions), batchCount+1)
			}
			for batchIndex, execution := range state.executions[:batchCount] {
				start := batchIndex * scrapeBatchSize
				end := start + scrapeBatchSize
				if end > sampleCount {
					end = sampleCount
				}
				assertInsertBatch(t, execution, samples[start:end])
			}
			status := state.executions[batchCount]
			if status.query != `UPDATE services SET last_scrape_at = now(), last_error = NULL WHERE id = $1` {
				t.Fatalf("unexpected status query: %s", status.query)
			}
			assertArguments(t, status.args, []any{int64(42)})
			if state.begins != 1 || state.commits != 1 || state.rollbacks != 0 {
				t.Fatalf("unexpected transaction state: %+v", state)
			}
		})
	}
}

func TestRecordScrapeRollsBack(t *testing.T) {
	for _, test := range []struct {
		name        string
		failExec    int
		sampleCount int
	}{
		{name: "first batch", failExec: 1, sampleCount: 2001},
		{name: "second batch", failExec: 2, sampleCount: 2001},
		{name: "status update", failExec: 4, sampleCount: 2001},
		{name: "empty scrape status", failExec: 1, sampleCount: 0},
	} {
		t.Run(test.name, func(t *testing.T) {
			failure := errors.New("database execution failed")
			state := &recordingDatabase{failExec: test.failExec, execErr: failure}
			store := newRecordingStore(t, state)
			err := store.RecordScrape(context.Background(), 42, makeSamples(test.sampleCount), nil)
			if !errors.Is(err, failure) {
				t.Fatalf("got %v, want wrapped execution failure", err)
			}
			if len(state.executions) != test.failExec || state.commits != 0 || state.rollbacks != 1 {
				t.Fatalf("unexpected transaction state: %+v", state)
			}
		})
	}
}

func TestRecordScrapeFailureStatus(t *testing.T) {
	for _, failUpdate := range []bool{false, true} {
		t.Run(fmt.Sprint(failUpdate), func(t *testing.T) {
			failure := errors.New("status update failed")
			state := &recordingDatabase{execErr: failure}
			if failUpdate {
				state.failExec = 1
			}
			store := newRecordingStore(t, state)
			scrapeErr := errors.New("target unavailable")
			err := store.RecordScrape(context.Background(), 42, makeSamples(7), scrapeErr)
			if failUpdate && !errors.Is(err, failure) || !failUpdate && err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			if len(state.executions) != 1 {
				t.Fatalf("got %d statements, want status update only", len(state.executions))
			}
			status := state.executions[0]
			if status.query != `UPDATE services SET last_scrape_at = now(), last_error = $2 WHERE id = $1` {
				t.Fatalf("unexpected status query: %s", status.query)
			}
			assertArguments(t, status.args, []any{int64(42), scrapeErr.Error()})
			if failUpdate {
				if state.commits != 0 || state.rollbacks != 1 {
					t.Fatalf("failed update must roll back: %+v", state)
				}
			} else if state.commits != 1 || state.rollbacks != 0 {
				t.Fatalf("successful update must commit: %+v", state)
			}
		})
	}
}

func makeSamples(count int) []metrics.Sample {
	samples := make([]metrics.Sample, count)
	for index := range samples {
		samples[index] = metrics.Sample{
			Name:   fmt.Sprintf("sensor_%d'", index),
			Labels: map[string]string{"device": "sensor\"\\\n'", "index": fmt.Sprint(index)},
			Value:  float64(index) + 0.5,
		}
	}
	if count > 0 {
		samples[0].Labels = nil
	}
	return samples
}

func assertInsertBatch(t *testing.T, execution recordedExecution, samples []metrics.Sample) {
	t.Helper()
	tuples := make([]string, len(samples))
	args := make([]any, 0, len(samples)*4)
	for index, sample := range samples {
		parameter := index*4 + 1
		tuples[index] = fmt.Sprintf("(now(), $%d, $%d, $%d::jsonb, $%d)", parameter, parameter+1, parameter+2, parameter+3)
		labels, err := json.Marshal(sample.Labels)
		if err != nil {
			t.Fatal(err)
		}
		args = append(args, int64(42), sample.Name, string(labels), sample.Value)
	}
	wantQuery := `INSERT INTO metric_samples (ts, service_id, metric_name, labels, value) VALUES ` + strings.Join(tuples, ", ")
	if execution.query != wantQuery {
		t.Fatal("insert query does not match expected parameterized rows")
	}
	assertArguments(t, execution.args, args)
}

func assertArguments(t *testing.T, got []driver.NamedValue, want []any) {
	t.Helper()
	if len(got) != len(want) {
		t.Fatalf("got %d arguments, want %d", len(got), len(want))
	}
	for index, argument := range got {
		if argument.Ordinal != index+1 || !reflect.DeepEqual(argument.Value, want[index]) {
			t.Fatalf("argument %d: got %+v, want %v", index, argument, want[index])
		}
	}
}

type recordedExecution struct {
	query string
	args  []driver.NamedValue
}

type recordingDatabase struct {
	executions []recordedExecution
	begins     int
	commits    int
	rollbacks  int
	failExec   int
	execErr    error
}

func newRecordingStore(t *testing.T, state *recordingDatabase) *Store {
	t.Helper()
	db := sql.OpenDB(recordingConnector{state: state})
	t.Cleanup(func() { db.Close() })
	return &Store{db: db}
}

type recordingConnector struct{ state *recordingDatabase }

func (connector recordingConnector) Connect(context.Context) (driver.Conn, error) {
	return &recordingConnection{state: connector.state}, nil
}

func (recordingConnector) Driver() driver.Driver { return recordingDriver{} }

type recordingDriver struct{}

func (recordingDriver) Open(string) (driver.Conn, error) {
	return nil, errors.New("use recordingConnector")
}

type recordingConnection struct{ state *recordingDatabase }

func (connection *recordingConnection) Prepare(string) (driver.Stmt, error) {
	return nil, errors.New("prepared statements not supported")
}

func (*recordingConnection) Close() error { return nil }

func (connection *recordingConnection) Begin() (driver.Tx, error) {
	connection.state.begins++
	return &recordingTransaction{state: connection.state}, nil
}

func (connection *recordingConnection) ExecContext(_ context.Context, query string, args []driver.NamedValue) (driver.Result, error) {
	connection.state.executions = append(connection.state.executions, recordedExecution{
		query: query,
		args:  append([]driver.NamedValue(nil), args...),
	})
	if len(connection.state.executions) == connection.state.failExec {
		return nil, connection.state.execErr
	}
	return driver.RowsAffected(1), nil
}

type recordingTransaction struct{ state *recordingDatabase }

func (transaction *recordingTransaction) Commit() error {
	transaction.state.commits++
	return nil
}

func (transaction *recordingTransaction) Rollback() error {
	transaction.state.rollbacks++
	return nil
}
