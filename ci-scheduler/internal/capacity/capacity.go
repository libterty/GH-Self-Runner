// Package capacity decides how many runners may run at once from node usage. It does no I/O.
package capacity

import (
	"math"
	"time"
)

// Sample is one reading of node usage, in percent.
type Sample struct {
	// MemoryAvailablePercent is available memory as a share of node memory capacity.
	MemoryAvailablePercent float64
	// CPUUsedPercent is CPU usage as a share of node CPU capacity.
	CPUUsedPercent float64
	// A non-nil Err means the reading failed; ignore the other fields.
	Err error
	At  time.Time
}

// Config holds the tunable values. The defaults are provisional; adjust them from measurements
// (docs/spec/ci-runner.md#capacity-follows-node-usage).
type Config struct {
	Min int
	// Max is the hard cap: the most runners that may run at once. It comes from the listener config
	// (github_runner_max_runners); the ci-runners ResourceQuota is computed from it and validate.yml checks that it fits.
	Max int
	// MemAvailableMinPercent: when available memory drops below this share, go straight to Min.
	MemAvailableMinPercent float64
	// CPUMaxPercent: when CPU usage rises above this share, reduce the limit by one Step.
	CPUMaxPercent float64
	Step          int
	// MaxAge is how old a reading may be before it counts as failed.
	MaxAge time.Duration
}

// DefaultConfig returns the provisional defaults.
func DefaultConfig() Config {
	return Config{
		Min:                    2,
		MemAvailableMinPercent: 15,
		CPUMaxPercent:          80,
		Step:                   1,
		MaxAge:                 90 * time.Second, // three 30-second polls
	}
}

// Next computes the new limit from the current limit, the latest reading and the current time. The result is always within [min(Min, Max), Max].
func Next(current int, s Sample, cfg Config, now time.Time) int {
	hi := cfg.Max
	lo := min(cfg.Min, hi)
	clamp := func(n int) int { return max(lo, min(n, hi)) }

	if s.Err != nil || now.Sub(s.At) > cfg.MaxAge || !finite(s.MemoryAvailablePercent) || !finite(s.CPUUsedPercent) {
		return lo
	}
	switch {
	case s.MemoryAvailablePercent < cfg.MemAvailableMinPercent:
		return lo
	case s.CPUUsedPercent > cfg.CPUMaxPercent:
		return clamp(current - cfg.Step)
	default:
		return clamp(current + cfg.Step)
	}
}

func finite(f float64) bool { return !math.IsNaN(f) && !math.IsInf(f, 0) }
