package main

import (
	"fmt"
	"log"
	"math"
	"net/http"
	"time"
)

func main() {
	mux := http.NewServeMux()
	mux.HandleFunc("/metrics", serveMetrics)
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, request *http.Request) {
		w.WriteHeader(http.StatusNoContent)
	})
	server := &http.Server{Addr: ":9100", Handler: mux, ReadHeaderTimeout: 5 * time.Second}
	log.Print("demo metrics listening on :9100; values are simulated, not hardware readings")
	log.Fatal(server.ListenAndServe())
}

func serveMetrics(w http.ResponseWriter, request *http.Request) {
	if request.Method != http.MethodGet {
		w.Header().Set("Allow", http.MethodGet)
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
	sensors := []struct {
		name      string
		base      float64
		amplitude float64
	}{
		{"cpu_usage_percent", 50, 35},
		{"memory_usage_percent", 60, 15},
		{"disk_usage_percent", 70, 5},
		{"disk_activity_percent", 40, 30},
		{"network_receive_percent", 25, 20},
		{"network_transmit_percent", 20, 15},
		{"fan_speed_percent", 65, 25},
	}
	seconds := float64(time.Now().UnixMilli()) / 1000
	for index, sensor := range sensors {
		value := sensor.base + sensor.amplitude*math.Sin(seconds/12+float64(index))
		fmt.Fprintf(w, "# HELP %s Simulated sensor percentage, not a hardware reading.\n# TYPE %s gauge\n%s{device=\"demo-server\"} %.3f\n", sensor.name, sensor.name, sensor.name, value)
	}
}
