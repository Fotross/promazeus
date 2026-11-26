package main

import (
	"context"
	"embed"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"math/rand"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"promazeus/internal/metrics"
	"promazeus/internal/store"
)

//go:embed web/index.html
var ui embed.FS

type app struct {
	store   *store.Store
	client  *http.Client
	mu      sync.Mutex
	running map[int64]context.CancelFunc
}

type serviceRequest struct {
	Name            string `json:"name"`
	TargetURL       string `json:"target_url"`
	IntervalSeconds int    `json:"interval_seconds"`
}

func main() {
	databaseURL := env("DATABASE_URL", "postgres://promazeus:promazeus@timescaledb:5432/promazeus?sslmode=disable")
	db, err := store.Open(databaseURL)
	if err != nil {
		log.Fatal(err)
	}
	defer db.Close()
	ctx := context.Background()
	for i := 0; i < 30; i++ {
		if err = db.Ping(ctx); err == nil {
			break
		}
		time.Sleep(time.Second)
	}
	if err != nil {
		log.Fatal("database unavailable: ", err)
	}
	a := &app{store: db, client: &http.Client{Timeout: 10 * time.Second}, running: make(map[int64]context.CancelFunc)}
	go a.reconcile(context.Background())
	if config, enabled := compactionConfigFromEnv(); enabled {
		go a.compact(context.Background(), config)
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", a.health)
	mux.HandleFunc("/api/services", a.services)
	mux.HandleFunc("/api/services/", a.serviceByID)
	mux.HandleFunc("/", a.index)
	addr := env("HTTP_ADDR", ":8080")
	log.Printf("promazeus listening on %s", addr)
	log.Fatal(http.ListenAndServe(addr, mux))
}

func (a *app) compact(ctx context.Context, config store.CompactionConfig) {
	interval := envDuration("COMPACTION_INTERVAL", 5*time.Minute)
	if interval <= 0 {
		log.Printf("metric compaction disabled: invalid COMPACTION_INTERVAL")
		return
	}
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-ticker.C:
			deleted, err := a.store.CompactOldSamples(ctx, config)
			if err != nil {
				log.Printf("metric compaction failed: %v", err)
			} else if deleted > 0 {
				log.Printf("metric compaction collapsed %d raw samples", deleted)
			}
		case <-ctx.Done():
			return
		}
	}
}

func compactionConfigFromEnv() (store.CompactionConfig, bool) {
	if strings.EqualFold(env("COMPACTION_ENABLED", "true"), "false") {
		return store.CompactionConfig{}, false
	}
	after := envDuration("COMPACTION_AFTER", 12*time.Hour)
	bucket := envDuration("COMPACTION_BUCKET", 30*time.Second)
	if after <= 0 || bucket <= 0 || after < bucket {
		log.Printf("metric compaction disabled: COMPACTION_AFTER must be >= COMPACTION_BUCKET and both positive")
		return store.CompactionConfig{}, false
	}
	return store.CompactionConfig{After: after, Bucket: bucket, LockTimeout: 5 * time.Second}, true
}

func envDuration(name string, fallback time.Duration) time.Duration {
	value := strings.TrimSpace(os.Getenv(name))
	if value == "" {
		return fallback
	}
	parsed, err := time.ParseDuration(value)
	if err != nil {
		log.Printf("invalid %s=%q: %v", name, value, err)
		return 0
	}
	return parsed
}

func (a *app) reconcile(ctx context.Context) {
	for {
		services, err := a.store.ListServices(ctx)
		if err == nil {
			for _, service := range services {
				if service.Enabled {
					a.ensureScraper(service)
				} else {
					a.stopScraper(service.ID)
				}
			}
		}
		time.Sleep(5 * time.Second)
	}
}

func (a *app) ensureScraper(service store.Service) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if _, ok := a.running[service.ID]; ok {
		return
	}
	ctx, cancel := context.WithCancel(context.Background())
	a.running[service.ID] = cancel
	go func() {
		defer func() { a.mu.Lock(); delete(a.running, service.ID); a.mu.Unlock() }()
		interval := time.Duration(service.IntervalSeconds) * time.Second
		jitter := time.NewTimer(scrapeStartupJitter(interval))
		defer jitter.Stop()
		select {
		case <-jitter.C:
			a.scrape(ctx, service)
		case <-ctx.Done():
			return
		}
		ticker := time.NewTicker(interval)
		defer ticker.Stop()
		for {
			select {
			case <-ticker.C:
				a.scrape(ctx, service)
			case <-ctx.Done():
				return
			}
		}
	}()
}

func scrapeStartupJitter(interval time.Duration) time.Duration {
	if interval <= 0 {
		return 0
	}
	return time.Duration(rand.Int63n(int64(interval)))
}

func (a *app) scrape(ctx context.Context, service store.Service) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, service.TargetURL, nil)
	if err != nil {
		_ = a.store.RecordScrape(ctx, service.ID, nil, err)
		return
	}
	req.Header.Set("Accept", "text/plain; version=0.0.4")
	resp, err := a.client.Do(req)
	if err != nil {
		_ = a.store.RecordScrape(ctx, service.ID, nil, err)
		return
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		_ = a.store.RecordScrape(ctx, service.ID, nil, fmt.Errorf("scrape returned HTTP %d", resp.StatusCode))
		return
	}
	samples, err := metrics.Parse(io.LimitReader(resp.Body, 10<<20))
	_ = a.store.RecordScrape(ctx, service.ID, samples, err)
}

func (a *app) health(w http.ResponseWriter, r *http.Request) {
	if err := a.store.Ping(r.Context()); err != nil {
		http.Error(w, "database unavailable", 503)
		return
	}
	w.WriteHeader(http.StatusNoContent)
}

func (a *app) services(w http.ResponseWriter, r *http.Request) {
	if r.Method == http.MethodGet {
		writeJSON(w, http.StatusOK, mustServices(a.store.ListServices(r.Context())))
		return
	}
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", 405)
		return
	}
	var input serviceRequest
	if json.NewDecoder(r.Body).Decode(&input) != nil || strings.TrimSpace(input.Name) == "" || validURL(input.TargetURL) == false {
		http.Error(w, "name and a valid target_url are required", 400)
		return
	}
	if input.IntervalSeconds == 0 {
		input.IntervalSeconds = 15
	}
	if input.IntervalSeconds < 1 || input.IntervalSeconds > 3600 {
		http.Error(w, "interval_seconds must be between 1 and 3600", http.StatusBadRequest)
		return
	}
	service, err := a.store.CreateService(r.Context(), store.Service{Name: strings.TrimSpace(input.Name), TargetURL: input.TargetURL, IntervalSeconds: input.IntervalSeconds})
	if err != nil {
		http.Error(w, err.Error(), 400)
		return
	}
	a.ensureScraper(service)
	writeJSON(w, 201, service)
}

func (a *app) serviceByID(w http.ResponseWriter, r *http.Request) {
	id, err := strconv.ParseInt(strings.TrimPrefix(r.URL.Path, "/api/services/"), 10, 64)
	if err != nil {
		http.Error(w, "invalid service id", 400)
		return
	}
	if r.Method == http.MethodDelete {
		if err := a.store.DeleteService(r.Context(), id); err != nil {
			http.Error(w, err.Error(), 500)
			return
		}
		a.stopScraper(id)
		w.WriteHeader(204)
		return
	}
	http.Error(w, "method not allowed", 405)
}

func (a *app) stopScraper(id int64) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if cancel, ok := a.running[id]; ok {
		cancel()
		delete(a.running, id)
	}
}

func (a *app) index(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path != "/" {
		http.NotFound(w, r)
		return
	}
	data, _ := ui.ReadFile("web/index.html")
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	_, _ = w.Write(data)
}
func validURL(raw string) bool {
	parsed, err := url.ParseRequestURI(raw)
	return err == nil && (parsed.Scheme == "http" || parsed.Scheme == "https") && parsed.Host != ""
}
func mustServices(services []store.Service, err error) []store.Service {
	if err != nil {
		return []store.Service{}
	}
	return services
}
func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}
func env(key, fallback string) string {
	if value := os.Getenv(key); value != "" {
		return value
	}
	return fallback
}
