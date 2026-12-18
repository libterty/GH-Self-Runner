package capacity

import (
	"errors"
	"testing"
	"time"
)

var now = time.Date(2026, 12, 14, 10, 0, 0, 0, time.UTC)

func cfg() Config {
	return Config{Min: 2, Max: 5, MemThreshold: 10, CPUThreshold: 60, Step: 1, MaxAge: time.Minute}
}

func fresh(mem, cpu float64) Sample {
	return Sample{MemorySomeAvg10: mem, CPUSomeAvg10: cpu, At: now.Add(-5 * time.Second)}
}

func TestNext(t *testing.T) {
	tests := []struct {
		name    string
		current int
		s       Sample
		mod     func(*Config)
		want    int
	}{
		{"memory over threshold drops to min", 5, fresh(10.1, 0), nil, 2},
		{"memory over threshold wins over cpu", 5, fresh(50, 90), nil, 2},
		{"memory exactly at threshold is not over", 3, fresh(10, 0), nil, 4},
		{"cpu over threshold steps down", 4, fresh(0, 61), nil, 3},
		{"cpu over threshold never below min", 2, fresh(0, 99), nil, 2},
		{"cpu over threshold from below min clamps to min", 0, fresh(0, 99), nil, 2},
		{"cpu exactly at threshold is not over", 3, fresh(0, 60), nil, 4},
		{"both low steps up", 3, fresh(1, 1), nil, 4},
		{"both low capped at max", 5, fresh(1, 1), nil, 5},
		{"both low from below min goes to at least min", 0, fresh(1, 1), nil, 2},
		{"step larger than 1", 2, fresh(1, 1), func(c *Config) { c.Step = 2 }, 4},
		{"step overshoot clamps to max", 4, fresh(1, 1), func(c *Config) { c.Step = 3 }, 5},
		{"cpu step down overshoot clamps to min", 3, fresh(0, 99), func(c *Config) { c.Step = 5 }, 2},
		{"read error forces min", 5, Sample{Err: errors.New("boom"), At: now}, nil, 2},
		{"error with otherwise low numbers still min", 5, Sample{Err: errors.New("x"), At: now}, nil, 2},
		{"stale sample forces min", 5, Sample{At: now.Add(-time.Minute - time.Nanosecond)}, nil, 2},
		{"sample exactly MaxAge old is still fresh", 3, Sample{At: now.Add(-time.Minute)}, nil, 4},
		{"zero At is stale", 5, Sample{}, nil, 2},
		{"future At is accepted", 3, Sample{At: now.Add(time.Second)}, nil, 4},
		{"a large configured max is not capped by the program", 29, fresh(1, 1), func(c *Config) { c.Max = 30 }, 30},
		{"current above max steps down to max on cpu", 9, fresh(0, 99), nil, 5},
		{"current above max with low pressure clamps", 8, fresh(1, 1), nil, 5},
		{"min above max clamps to max on error", 5, Sample{Err: errors.New("x")}, func(c *Config) { c.Min = 8; c.Max = 6 }, 6},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			c := cfg()
			if tt.mod != nil {
				tt.mod(&c)
			}
			if got := Next(tt.current, tt.s, c, now); got != tt.want {
				t.Fatalf("Next(%d) = %d, want %d", tt.current, got, tt.want)
			}
		})
	}
}

func TestDefaultConfigIsValid(t *testing.T) {
	c := DefaultConfig()
	if c.Min != 2 || c.Max != 0 || c.MemThreshold != 10 || c.CPUThreshold != 60 || c.Step != 1 {
		t.Fatalf("unexpected defaults: %+v", c)
	}
	if c.MaxAge <= 30*time.Second {
		t.Fatalf("MaxAge %v must exceed the 30s poll interval", c.MaxAge)
	}
}
