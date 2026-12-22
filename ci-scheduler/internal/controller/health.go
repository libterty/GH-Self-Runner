package controller

import (
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/source"
)

const (
	// pollOKInterval is the longest gap between two poll_ok events of a scale
	// set while its polls keep succeeding.
	pollOKInterval = 5 * time.Minute
	// startOverdueAfter is how long an assigned job may wait for its runner to
	// start before job_start_overdue is logged. It matches pendingTimeout.
	startOverdueAfter = 10 * time.Minute
	// startOverdueRepeat is how often job_start_overdue is logged again while
	// the job still waits. It must stay below the 15-minute window of the
	// "Runner cannot pick up jobs" rule, or the alert clears while stuck.
	startOverdueRepeat = 10 * time.Minute
)

// assignment is a job GitHub assigned to a scale set that has not started yet.
type assignment struct {
	at       time.Time // first assignment; a re-queue does not reset it
	reported time.Time // last job_start_overdue; zero until the first one
}

// pollOK records one successful GetMessage (an empty long-poll included) and
// logs poll_ok for the first one and then at most once per pollOKInterval.
func (c *Controller) pollOK(s *setState) {
	now := c.deps.Now()
	if !s.lastPollOK.IsZero() && now.Sub(s.lastPollOK) < pollOKInterval {
		return
	}
	s.lastPollOK = now
	c.log("poll_ok", append([]any{"scale_set", s.ss.Name}, statsAttrs(s.stats)...)...)
}

// statsAttrs is every scale set statistic as event fields, for poll_ok and
// reconciled.
func statsAttrs(st source.Stats) []any {
	return []any{
		"assigned", st.TotalAssignedJobs,
		"running", st.TotalRunningJobs,
		"available", st.TotalAvailableJobs,
		"acquired", st.TotalAcquiredJobs,
		"registered_runners", st.TotalRegisteredRunners,
		"busy_runners", st.TotalBusyRunners,
		"idle_runners", st.TotalIdleRunners,
	}
}

// trackAssigned remembers when each job was first assigned. A job without an
// ID could never be matched to its start, so it is not tracked: a possible
// missed job_start_overdue, never a false one.
func (c *Controller) trackAssigned(s *setState, id string) {
	if id == "" {
		return
	}
	if s.pending == nil {
		s.pending = map[string]*assignment{}
	}
	if _, ok := s.pending[id]; !ok {
		s.pending[id] = &assignment{at: c.deps.Now()}
	}
}

// checkStartOverdue logs job_start_overdue for each job that was
// assigned at least startOverdueAfter ago and neither started nor completed,
// and again every startOverdueRepeat while it keeps waiting.
func (c *Controller) checkStartOverdue() {
	now := c.deps.Now()
	for _, s := range c.sets {
		for id, a := range s.pending {
			if now.Sub(a.at) < startOverdueAfter {
				continue
			}
			if !a.reported.IsZero() && now.Sub(a.reported) < startOverdueRepeat {
				continue
			}
			a.reported = now
			c.log("job_start_overdue", "scale_set", s.ss.Name, "job_id", id, "waited_seconds", int(now.Sub(a.at).Seconds()))
		}
	}
}
