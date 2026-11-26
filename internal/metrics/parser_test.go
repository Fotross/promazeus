package metrics

import (
	"strings"
	"testing"
)

func TestParse(t *testing.T) {
	samples, err := Parse(strings.NewReader(`# HELP http_requests_total Total requests.
# TYPE http_requests_total counter
http_requests_total{method="GET",code="200"} 42
# TYPE temperature gauge
temperature 21.5
`))
	if err != nil {
		t.Fatal(err)
	}
	if len(samples) != 2 {
		t.Fatalf("got %d samples, want 2", len(samples))
	}
	if samples[0].Name != "http_requests_total" && samples[1].Name != "http_requests_total" {
		t.Fatalf("parsed samples do not contain expected metric: %#v", samples)
	}
}
