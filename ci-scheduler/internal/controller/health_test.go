package controller

import (
	"context"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/source"
)

func (e *env) pollOK(name string) { e.c.pollOK(e.set(name)) }

func (e *env) assign(name string, ids ...string) {
	e.t.Helper()
	m := &source.Message{ID: 1}
	for _, id := range ids {
		m.Assigned = append(m.Assigned, source.RunnerJob{JobID: id})
	}
	e.c.HandleMessage(context.Background(), e.set(name), m)
}

func (e *env) advance(d time.Duration) { e.now = e.now.Add(d) }

func TestPollOKLogsOnTheFirstSuccessWithCounts(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.setup()
	e.message("a-push", 2, 1)
	e.pollOK("a-push")
	if n := e.count("poll_ok"); n != 1 {
		t.Fatalf("poll_ok = %d, want 1\n%s", n, e.logs)
	}
	if !strings.Contains(e.logs.String(), `"event":"poll_ok","scale_set":"a-push","assigned":2,"running":1`) {
		t.Fatalf("poll_ok must carry scale_set, assigned and running\n%s", e.logs)
	}
}

func TestPollOKIsRateLimitedToOncePerFiveMinutes(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.setup()
	e.pollOK("a-push")
	e.advance(pollOKInterval - time.Second)
	e.pollOK("a-push")
	if n := e.count("poll_ok"); n != 1 {
		t.Fatalf("poll_ok = %d within 5 minutes, want 1\n%s", n, e.logs)
	}
	e.advance(time.Second)
	e.pollOK("a-push")
	if n := e.count("poll_ok"); n != 2 {
		t.Fatalf("poll_ok = %d after 5 minutes, want 2\n%s", n, e.logs)
	}
}

func TestPollOKIsPerScaleSet(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.setup()
	e.pollOK("a-push")
	e.pollOK("a-pr")
	if n := e.count("poll_ok"); n != 2 {
		t.Fatalf("poll_ok = %d, want one per scale set\n%s", n, e.logs)
	}
}

func TestRunLogsPollOKForEmptyPolls(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- e.c.Run(ctx, Intervals{Demand: 10 * time.Millisecond, Usage: 10 * time.Millisecond}) }()
	eventually(t, "the session", func() bool { return e.src.Session(1) != nil })
	e.src.Session(1).Push(nil)
	eventually(t, "the empty poll to be consumed", func() bool { return len(e.src.Session(1).Capacities()) >= 2 })
	cancel()
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if n := e.count("poll_ok"); n != 1 {
		t.Fatalf("poll_ok = %d, want 1 for the empty poll\n%s", n, e.logs)
	}
	if !strings.Contains(e.logs.String(), `"event":"poll_ok","scale_set":"a-push"`) {
		t.Fatalf("poll_ok must name the scale set\n%s", e.logs)
	}
}

func TestRunLogsNoPollOKWhilePollsFail(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.src.SetGetErr(1, errors.New("boom"))
	e.src.SetGetErr(2, errors.New("boom"))
	// The env's Sleep records into e.slept, which the pollers would race on.
	e.c.deps.Sleep = func(context.Context, time.Duration) error { return nil }
	err := e.c.Run(context.Background(), Intervals{Demand: 10 * time.Millisecond, Usage: 10 * time.Millisecond})
	if err == nil {
		t.Fatal("Run must exit after consecutive poll failures")
	}
	if n := e.count("poll_ok"); n != 0 {
		t.Fatalf("poll_ok = %d while polls fail, want 0\n%s", n, e.logs)
	}
	if e.count("poll_failed") == 0 {
		t.Fatalf("want poll_failed events\n%s", e.logs)
	}
}

func TestJobStartOverdueLogsAfterTenMinutesAndRepeatsWhileStuck(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.setup()
	e.assign("a-push", "j42")
	e.advance(startOverdueAfter - time.Second)
	e.c.checkStartOverdue()
	if n := e.count("job_start_overdue"); n != 0 {
		t.Fatalf("job_start_overdue = %d before 10 minutes, want 0\n%s", n, e.logs)
	}
	e.advance(time.Second)
	e.c.checkStartOverdue()
	if n := e.count("job_start_overdue"); n != 1 {
		t.Fatalf("job_start_overdue = %d at 10 minutes, want 1\n%s", n, e.logs)
	}
	if !strings.Contains(e.logs.String(), `"event":"job_start_overdue","scale_set":"a-push","job_id":"j42","waited_seconds":600`) {
		t.Fatalf("job_start_overdue must carry scale_set, job_id and waited_seconds\n%s", e.logs)
	}
	// Still stuck: nothing more until startOverdueRepeat has passed, so the
	// 15-minute alert window always holds an event while the job waits.
	e.advance(startOverdueRepeat - time.Second)
	e.c.checkStartOverdue()
	e.assign("a-push", "j42") // re-queued: still the same request
	e.c.checkStartOverdue()
	if n := e.count("job_start_overdue"); n != 1 {
		t.Fatalf("job_start_overdue = %d before the repeat interval, want 1\n%s", n, e.logs)
	}
	e.advance(time.Second)
	e.c.checkStartOverdue()
	if n := e.count("job_start_overdue"); n != 2 {
		t.Fatalf("job_start_overdue = %d after the repeat interval, want 2\n%s", n, e.logs)
	}
	if !strings.Contains(e.logs.String(), `"job_id":"j42","waited_seconds":1200`) {
		t.Fatalf("the repeat must carry the time since the first assignment\n%s", e.logs)
	}
	if startOverdueRepeat >= 15*time.Minute {
		t.Fatalf("startOverdueRepeat = %v, must be shorter than the 15m window of the alert", startOverdueRepeat)
	}
}

func TestJobStartOverdueKeepsTheFirstAssignmentTimeOnRequeue(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.setup()
	e.assign("a-push", "j42")
	e.advance(startOverdueAfter - time.Minute)
	e.assign("a-push", "j42")
	e.advance(time.Minute)
	e.c.checkStartOverdue()
	if n := e.count("job_start_overdue"); n != 1 {
		t.Fatalf("job_start_overdue = %d, want 1 measured from the first assignment\n%s", n, e.logs)
	}
}

func TestJobStartOverdueIsSilentWhenStartedOrCompletedFirst(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.setup()
	e.assign("a-push", "j1", "j2")
	e.c.HandleMessage(context.Background(), e.set("a-push"), &source.Message{
		ID: 2, Started: []source.RunnerJob{{JobID: "j1", RunnerName: "r1"}},
	})
	e.c.HandleMessage(context.Background(), e.set("a-push"), &source.Message{
		ID: 3, Completed: []source.RunnerJob{{JobID: "j2", RunnerName: "r2", Result: "succeeded"}},
	})
	e.advance(startOverdueAfter + time.Minute)
	e.c.checkStartOverdue()
	if n := e.count("job_start_overdue"); n != 0 {
		t.Fatalf("job_start_overdue = %d, want 0\n%s", n, e.logs)
	}
	if n := e.count("job_completed"); n != 1 {
		t.Fatalf("job_completed = %d, want 1\n%s", n, e.logs)
	}
}

func TestJobStartOverdueForgetsEverythingWhenNothingIsAssigned(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.setup()
	e.assign("a-push", "j1", "j2")
	e.message("a-push", 0, 0)
	if n := len(e.set("a-push").pending); n != 0 {
		t.Fatalf("pending = %d after TotalAssignedJobs reached 0, want 0", n)
	}
	e.advance(startOverdueAfter + time.Minute)
	e.c.checkStartOverdue()
	if n := e.count("job_start_overdue"); n != 0 {
		t.Fatalf("job_start_overdue = %d, want 0\n%s", n, e.logs)
	}
}

// A started job keeps counting in TotalAssignedJobs while it runs, so only the
// JobStarted message can end its wait. GitHub sends runnerRequestId 0 there; a
// job that runs longer than startOverdueAfter must still not be reported.
func TestJobStartOverdueIsSilentForALongRunningJob(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.setup()
	e.c.HandleMessage(context.Background(), e.set("a-push"), &source.Message{
		ID: 1, Stats: &source.Stats{TotalAssignedJobs: 1},
		Assigned: []source.RunnerJob{{JobID: "j1"}},
	})
	e.c.HandleMessage(context.Background(), e.set("a-push"), &source.Message{
		ID: 2, Stats: &source.Stats{TotalAssignedJobs: 1, TotalRunningJobs: 1},
		Started: []source.RunnerJob{{JobID: "j1", RunnerName: "r1"}},
	})
	e.advance(startOverdueAfter + startOverdueRepeat)
	e.c.checkStartOverdue()
	if n := e.count("job_start_overdue"); n != 0 {
		t.Fatalf("job_start_overdue = %d for a job that started and is still running, want 0\n%s", n, e.logs)
	}
	if !strings.Contains(e.logs.String(), `"event":"job_started","scale_set":"a-push","runner":"r1","job_id":"j1"`) {
		t.Fatalf("job_started must carry job_id\n%s", e.logs)
	}
}

// A message without a job ID cannot be matched to its start, so it is not
// tracked: a possible missed alert, never a false one.
func TestJobStartOverdueIgnoresAssignmentsWithoutAJobID(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.setup()
	e.c.HandleMessage(context.Background(), e.set("a-push"), &source.Message{
		ID: 1, Stats: &source.Stats{TotalAssignedJobs: 1}, Assigned: []source.RunnerJob{{}},
	})
	e.advance(startOverdueAfter)
	e.c.checkStartOverdue()
	if n := e.count("job_start_overdue"); n != 0 {
		t.Fatalf("job_start_overdue = %d for an assignment without a job ID, want 0\n%s", n, e.logs)
	}
}

// fullStats has a different value in every field, so a field logged under the
// wrong name shows up.
var fullStats = source.Stats{
	TotalAvailableJobs: 1, TotalAcquiredJobs: 2, TotalAssignedJobs: 3, TotalRunningJobs: 4,
	TotalRegisteredRunners: 5, TotalBusyRunners: 6, TotalIdleRunners: 7,
}

const fullStatsJSON = `"assigned":3,"running":4,"available":1,"acquired":2,"registered_runners":5,"busy_runners":6,"idle_runners":7`

func TestPollOKCarriesEveryStatistic(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 8, 8)
	e.setup()
	st := fullStats
	e.c.HandleMessage(context.Background(), e.set("a-push"), &source.Message{ID: 1, Stats: &st})
	e.pollOK("a-push")
	if !strings.Contains(e.logs.String(), `"event":"poll_ok","scale_set":"a-push",`+fullStatsJSON) {
		t.Fatalf("poll_ok must carry every statistic\n%s", e.logs)
	}
}

func TestReconciledCarriesEveryStatistic(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 8, 8)
	e.src.SetInitial(1, fullStats)
	e.setup()
	if !strings.Contains(e.logs.String(), `"event":"reconciled","scale_set":"a-push","pods":0,`+fullStatsJSON) {
		t.Fatalf("reconciled must carry every statistic\n%s", e.logs)
	}
}

func TestJobsAvailableIsLoggedWhenGitHubStartsReportingAvailableJobs(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.setup()
	send := func(available int) {
		e.c.HandleMessage(context.Background(), e.set("a-push"), &source.Message{
			ID: 1, Stats: &source.Stats{TotalAvailableJobs: available},
		})
	}
	send(0)
	if n := e.count("jobs_available"); n != 0 {
		t.Fatalf("jobs_available = %d with none available, want 0\n%s", n, e.logs)
	}
	send(2)
	send(3) // still above 0: no second event
	if n := e.count("jobs_available"); n != 1 {
		t.Fatalf("jobs_available = %d, want 1 when the count leaves 0\n%s", n, e.logs)
	}
	if !strings.Contains(e.logs.String(), `"event":"jobs_available","scale_set":"a-push","available":2`) {
		t.Fatalf("jobs_available must carry scale_set and available\n%s", e.logs)
	}
	send(0)
	send(1)
	if n := e.count("jobs_available"); n != 2 {
		t.Fatalf("jobs_available = %d, want a new event after dropping to 0 and rising again\n%s", n, e.logs)
	}
}

// capacity_sent must name only values a GetMessage really carried: the main
// loop can change the capacity several times while the poller waits, and
// only the last value reaches GitHub.
func TestCapacitySentLogsOnlyTheValuePassedToGetMessage(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.setup()
	p := &poller{set: e.set("a-push"), log: e.c.log}
	poll := func() int {
		_, cancel, n := p.begin(context.Background())
		cancel()
		return n
	}
	if n := poll(); n != 0 {
		t.Fatalf("first poll capacity = %d, want 0", n)
	}
	if n := e.count("capacity_sent"); n != 0 {
		t.Fatalf("capacity_sent = %d for an unchanged capacity, want 0\n%s", n, e.logs)
	}
	p.setCapacity(1)
	p.setCapacity(2) // both changes happen between two polls
	if n := poll(); n != 2 {
		t.Fatalf("poll capacity = %d, want 2", n)
	}
	poll() // unchanged
	if n := e.count("capacity_sent"); n != 1 {
		t.Fatalf("capacity_sent = %d, want 1 for the value GitHub received\n%s", n, e.logs)
	}
	if !strings.Contains(e.logs.String(), `"event":"capacity_sent","scale_set":"a-push","from":0,"to":2`) {
		t.Fatalf("capacity_sent must carry scale_set, from and the value sent\n%s", e.logs)
	}
}
