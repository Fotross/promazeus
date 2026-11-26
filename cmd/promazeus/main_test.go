package main

import (
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"
)

func TestServicesRejectsInvalidInterval(t *testing.T) {
	for _, interval := range []string{"-1", "3601"} {
		t.Run(interval, func(t *testing.T) {
			body := `{"name":"test","target_url":"http://example.com/metrics","interval_seconds":` + interval + `}`
			recorder := httptest.NewRecorder()
			request := httptest.NewRequest(http.MethodPost, "/api/services", strings.NewReader(body))
			application := &app{}
			application.services(recorder, request)
			if recorder.Code != http.StatusBadRequest {
				t.Fatalf("status = %d, want %d", recorder.Code, http.StatusBadRequest)
			}
			if !strings.Contains(recorder.Body.String(), "between 1 and 3600") {
				t.Fatalf("unexpected error: %s", recorder.Body.String())
			}
		})
	}
}

func TestScrapeStartupJitter(t *testing.T) {
	interval := time.Second
	for range 100 {
		jitter := scrapeStartupJitter(interval)
		if jitter < 0 || jitter >= interval {
			t.Fatalf("jitter = %s, want [0, %s)", jitter, interval)
		}
	}
	if scrapeStartupJitter(0) != 0 {
		t.Fatal("non-positive intervals should not have jitter")
	}
}

func TestCompactionConfigFromEnv(t *testing.T) {
	t.Setenv("COMPACTION_ENABLED", "true")
	t.Setenv("COMPACTION_AFTER", "12h")
	t.Setenv("COMPACTION_BUCKET", "30s")
	config, enabled := compactionConfigFromEnv()
	if !enabled || config.After != 12*time.Hour || config.Bucket != 30*time.Second {
		t.Fatalf("unexpected compaction config: %+v, enabled=%v", config, enabled)
	}

	t.Setenv("COMPACTION_ENABLED", "false")
	if _, enabled = compactionConfigFromEnv(); enabled {
		t.Fatal("expected compaction to be disabled")
	}

	_ = os.Unsetenv("COMPACTION_ENABLED")
	t.Setenv("COMPACTION_AFTER", "30s")
	t.Setenv("COMPACTION_BUCKET", "1m")
	if _, enabled = compactionConfigFromEnv(); enabled {
		t.Fatal("expected invalid compaction window to be disabled")
	}
}
