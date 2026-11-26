package main

import (
	"net/http"
	"net/http/httptest"
	"testing"

	"promazeus/internal/metrics"
)

func TestServeMetrics(t *testing.T) {
	recorder := httptest.NewRecorder()
	serveMetrics(recorder, httptest.NewRequest(http.MethodGet, "/metrics", nil))
	samples, err := metrics.Parse(recorder.Body)
	if err != nil {
		t.Fatal(err)
	}
	if len(samples) != 7 {
		t.Fatalf("got %d sensors, want 7", len(samples))
	}
	for _, sample := range samples {
		if sample.Value < 0 || sample.Value > 100 || sample.Labels["device"] != "demo-server" {
			t.Fatalf("invalid demo sample: %+v", sample)
		}
	}
}

func TestServeMetricsRejectsPost(t *testing.T) {
	recorder := httptest.NewRecorder()
	serveMetrics(recorder, httptest.NewRequest(http.MethodPost, "/metrics", nil))
	if recorder.Code != http.StatusMethodNotAllowed {
		t.Fatalf("got status %d, want 405", recorder.Code)
	}
}
