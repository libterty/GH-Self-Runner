package controller

import "time"

const (
	// pollOKInterval is the longest gap between two poll_ok events of a scale
	// set while its polls keep succeeding.
	pollOKInterval = 5 * time.Minute
	// startOverdueAfter is how long an assigned job may wait for its runner to
	// start before job_start_overdue is logged. It matches pendingTimeout.
	startOverdueAfter = 10 * time.Minute
)

// assignment is a job GitHub assigned to a scale set that has not started yet.
type assignment struct {
	at       time.Time // first assignment; a re-queue does not reset it
	reported bool      // job_start_overdue was already logged
}

// pollOK records one successful GetMessage (an empty long-poll included) and
// logs poll_ok for the first one and then at most once per pollOKInterval.
func (c *Controller) pollOK(s *setState) {
	now := c.deps.Now()
	if !s.lastPollOK.IsZero() && now.Sub(s.lastPollOK) < pollOKInterval {
		return
	}
	s.lastPollOK = now
	c.log("poll_ok", "scale_set", s.ss.Name, "assigned", s.stats.TotalAssignedJobs, "running", s.stats.TotalRunningJobs)
}

// trackAssigned remembers when each job was first assigned.
func (c *Controller) trackAssigned(s *setState, id int64) {
	if s.pending == nil {
		s.pending = map[int64]*assignment{}
	}
	if _, ok := s.pending[id]; !ok {
		s.pending[id] = &assignment{at: c.deps.Now()}
	}
}

// checkStartOverdue logs job_start_overdue once per runner request that was
// assigned at least startOverdueAfter ago and neither started nor completed.
func (c *Controller) checkStartOverdue() {
	now := c.deps.Now()
	for _, s := range c.sets {
		for id, a := range s.pending {
			if a.reported || now.Sub(a.at) < startOverdueAfter {
				continue
			}
			a.reported = true
			c.log("job_start_overdue", "scale_set", s.ss.Name, "request_id", id, "waited_seconds", int(now.Sub(a.at).Seconds()))
		}
	}
}
