package metrics

import (
	"fmt"
	"io"

	dto "github.com/prometheus/client_model/go"
	"github.com/prometheus/common/expfmt"
	"github.com/prometheus/common/model"
)

type Sample struct {
	Name   string
	Labels map[string]string
	Value  float64
}

func Parse(r io.Reader) ([]Sample, error) {
	parser := expfmt.NewTextParser(model.LegacyValidation)
	families, err := parser.TextToMetricFamilies(r)
	if err != nil {
		return nil, fmt.Errorf("parse promazeus metrics: %w", err)
	}

	var samples []Sample
	for name, family := range families {
		for _, metric := range family.Metric {
			labels := make(map[string]string, len(metric.Label))
			for _, label := range metric.Label {
				labels[string(*label.Name)] = string(*label.Value)
			}
			value, err := metricValue(metric, family.GetType())
			if err != nil {
				return nil, fmt.Errorf("metric %q: %w", name, err)
			}
			samples = append(samples, Sample{Name: name, Labels: labels, Value: value})
		}
	}
	return samples, nil
}

func metricValue(metric *dto.Metric, typ dto.MetricType) (float64, error) {
	switch typ {
	case dto.MetricType_COUNTER, dto.MetricType_GAUGE, dto.MetricType_UNTYPED:
		if metric.Gauge != nil {
			return metric.Gauge.GetValue(), nil
		}
		if metric.Counter != nil {
			return metric.Counter.GetValue(), nil
		}
		if metric.Untyped != nil {
			return metric.Untyped.GetValue(), nil
		}
	}
	return 0, fmt.Errorf("unsupported metric type %s", typ)
}
