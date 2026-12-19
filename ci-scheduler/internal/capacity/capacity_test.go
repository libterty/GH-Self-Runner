package capacity

import (
	"errors"
	"math"
	"testing"
	"time"
)

var now = time.Date(2026, 12, 14, 10, 0, 0, 0, time.UTC)

func cfg() Config {
	return Config{Min: 2, Max: 5, MemAvailableMinPercent: 15, CPUMaxPercent: 80, Step: 1, MaxAge: time.Minute}
}

// fresh is a reading from 5 seconds ago: mem is the available-memory share, cpu is CPU usage.
func fresh(mem, cpu float64) Sample {
	return Sample{MemoryAvailablePercent: mem, CPUUsedPercent: cpu, At: now.Add(-5 * time.Second)}
}

// calmAt is a reading with no pressure, taken at time at.
func calmAt(at time.Time) Sample {
	return Sample{MemoryAvailablePercent: 90, CPUUsedPercent: 10, At: at}
}

func TestNext(t *testing.T) {
	tests := []struct {
		name    string
		current int
		s       Sample
		mod     func(*Config)
		want    int
	}{
		{"memory below threshold drops to min", 5, fresh(14.9, 0), nil, 2},
		{"no memory left drops to min", 5, fresh(0, 0), nil, 2},
		{"memory below threshold wins over cpu", 5, fresh(5, 99), nil, 2},
		{"memory exactly at threshold is not below", 3, fresh(15, 0), nil, 4},
		{"cpu over threshold steps down", 4, fresh(90, 80.1), nil, 3},
		{"cpu over threshold never below min", 2, fresh(90, 99), nil, 2},
		{"cpu over threshold from below min clamps to min", 0, fresh(90, 99), nil, 2},
		{"cpu exactly at threshold is not over", 3, fresh(90, 80), nil, 4},
		{"cpu above 100 percent still steps down", 4, fresh(90, 130), nil, 3},
		{"both fine steps up", 3, fresh(90, 10), nil, 4},
		{"both fine capped at max", 5, fresh(90, 10), nil, 5},
		{"both fine from below min goes to at least min", 0, fresh(90, 10), nil, 2},
		{"more available than capacity counts as fine", 3, fresh(110, 10), nil, 4},
		{"step larger than 1", 2, fresh(90, 10), func(c *Config) { c.Step = 2 }, 4},
		{"step overshoot clamps to max", 4, fresh(90, 10), func(c *Config) { c.Step = 3 }, 5},
		{"cpu step down overshoot clamps to min", 3, fresh(90, 99), func(c *Config) { c.Step = 5 }, 2},
		{"thresholds come from the config", 3, fresh(30, 50), func(c *Config) { c.MemAvailableMinPercent = 40 }, 2},
		{"cpu threshold comes from the config", 3, fresh(90, 50), func(c *Config) { c.CPUMaxPercent = 40 }, 2},
		{"read error forces min", 5, Sample{Err: errors.New("boom"), At: now}, nil, 2},
		{"error with otherwise calm numbers still min", 5, Sample{MemoryAvailablePercent: 90, Err: errors.New("x"), At: now}, nil, 2},
		{"stale sample forces min", 5, calmAt(now.Add(-time.Minute - time.Nanosecond)), nil, 2},
		{"sample exactly MaxAge old is still fresh", 3, calmAt(now.Add(-time.Minute)), nil, 4},
		{"zero At is stale", 5, Sample{MemoryAvailablePercent: 90}, nil, 2},
		{"future At is accepted", 3, calmAt(now.Add(time.Second)), nil, 4},
		{"NaN memory counts as unreadable", 5, fresh(math.NaN(), 10), nil, 2},
		{"infinite cpu counts as unreadable", 5, fresh(90, math.Inf(1)), nil, 2},
		{"a large configured max is not capped by the program", 29, fresh(90, 10), func(c *Config) { c.Max = 30 }, 30},
		{"current above max steps down to max on cpu", 9, fresh(90, 99), nil, 5},
		{"current above max when calm clamps", 8, fresh(90, 10), nil, 5},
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
	if c.Min != 2 || c.Max != 0 || c.MemAvailableMinPercent != 15 || c.CPUMaxPercent != 80 || c.Step != 1 {
		t.Fatalf("unexpected defaults: %+v", c)
	}
	if c.MaxAge <= 30*time.Second {
		t.Fatalf("MaxAge %v must exceed the 30s poll interval", c.MaxAge)
	}
}

// Slot invariant: whatever the reading, the result stays within [min(Min, Max), Max]; a failed or stale reading always yields the minimum.
func TestNextStaysWithinBounds(t *testing.T) {
	values := []float64{-5, 0, 14.99, 15, 15.01, 50, 79.99, 80, 80.01, 100, 150, math.NaN(), math.Inf(1)}
	ages := []time.Duration{0, time.Minute, time.Minute + 1}
	for _, mn := range []int{0, 1, 2, 7} {
		for _, mx := range []int{1, 2, 5} {
			c := cfg()
			c.Min, c.Max = mn, mx
			lo := min(mn, mx)
			for current := -1; current <= mx+2; current++ {
				for _, mem := range values {
					for _, cpu := range values {
						for _, age := range ages {
							s := Sample{MemoryAvailablePercent: mem, CPUUsedPercent: cpu, At: now.Add(-age)}
							got := Next(current, s, c, now)
							if got < lo || got > mx {
								t.Fatalf("Next(%d, %+v) = %d outside [%d, %d]", current, s, got, lo, mx)
							}
							if age > c.MaxAge && got != lo {
								t.Fatalf("stale sample gave %d, want %d", got, lo)
							}
						}
					}
				}
				if got := Next(current, Sample{Err: errors.New("x"), At: now}, c, now); got != lo {
					t.Fatalf("unreadable sample gave %d, want %d", got, lo)
				}
			}
		}
	}
}
