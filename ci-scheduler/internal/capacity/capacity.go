// Package capacity decides how many runners may be started, based on the
// host's PSI (Pressure Stall Information) readings. It does no I/O.
package capacity

import "time"

// Sample is one PSI reading. The values are the "some avg10" percentages.
type Sample struct {
	MemorySomeAvg10 float64
	CPUSomeAvg10    float64
	// Err is set when the reading failed; the other fields are then ignored.
	Err error
	At  time.Time
}

// Config holds the tunables. Defaults are provisional until the queue
// baseline exists (docs/spec/ci-runner.md, "容量跟著主機壓力伸縮").
type Config struct {
	Min int
	// Max is the hard max: the most runners that ever run at once. It comes
	// from the listener config (github_runner_max_runners); the ci-runners
	// ResourceQuota is sized for it, and validate.yml checks that it fits.
	Max          int
	MemThreshold float64
	CPUThreshold float64
	Step         int
	// MaxAge is how old a sample may be before it counts as unreadable.
	MaxAge time.Duration
}

// DefaultConfig returns the provisional defaults.
func DefaultConfig() Config {
	return Config{
		Min:          2,
		MemThreshold: 10,
		CPUThreshold: 60,
		Step:         1,
		MaxAge:       90 * time.Second, // three missed 30s polls
	}
}

// Next returns the new slot limit given the current one, the latest sample and
// the current time. The result is always within [min(Min, Max), Max].
func Next(current int, s Sample, cfg Config, now time.Time) int {
	hi := cfg.Max
	lo := min(cfg.Min, hi)
	clamp := func(n int) int { return max(lo, min(n, hi)) }

	if s.Err != nil || now.Sub(s.At) > cfg.MaxAge {
		return lo
	}
	switch {
	case s.MemorySomeAvg10 > cfg.MemThreshold:
		return lo
	case s.CPUSomeAvg10 > cfg.CPUThreshold:
		return clamp(current - cfg.Step)
	default:
		return clamp(current + cfg.Step)
	}
}
