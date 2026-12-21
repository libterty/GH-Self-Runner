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

func (e *env) assign(name string, ids ...int64) {
	e.t.Helper()
	m := &source.Message{ID: 1}
	for _, id := range ids {
		m.Assigned = append(m.Assigned, source.RunnerJob{RunnerRequestID: id})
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
	e.assign("a-push", 42)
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
	if !strings.Contains(e.logs.String(), `"event":"job_start_overdue","scale_set":"a-push","request_id":42,"waited_seconds":600`) {
		t.Fatalf("job_start_overdue must carry scale_set, request_id and waited_seconds\n%s", e.logs)
	}
	// Still stuck: nothing more until startOverdueRepeat has passed, so the
	// 15-minute alert window always holds an event while the job waits.
	e.advance(startOverdueRepeat - time.Second)
	e.c.checkStartOverdue()
	e.assign("a-push", 42) // re-queued: still the same request
	e.c.checkStartOverdue()
	if n := e.count("job_start_overdue"); n != 1 {
		t.Fatalf("job_start_overdue = %d before the repeat interval, want 1\n%s", n, e.logs)
	}
	e.advance(time.Second)
	e.c.checkStartOverdue()
	if n := e.count("job_start_overdue"); n != 2 {
		t.Fatalf("job_start_overdue = %d after the repeat interval, want 2\n%s", n, e.logs)
	}
	if !strings.Contains(e.logs.String(), `"request_id":42,"waited_seconds":1200`) {
		t.Fatalf("the repeat must carry the time since the first assignment\n%s", e.logs)
	}
	if startOverdueRepeat >= 15*time.Minute {
		t.Fatalf("startOverdueRepeat = %v, must be shorter than the 15m window of the alert", startOverdueRepeat)
	}
}

func TestJobStartOverdueKeepsTheFirstAssignmentTimeOnRequeue(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.setup()
	e.assign("a-push", 42)
	e.advance(startOverdueAfter - time.Minute)
	e.assign("a-push", 42)
	e.advance(time.Minute)
	e.c.checkStartOverdue()
	if n := e.count("job_start_overdue"); n != 1 {
		t.Fatalf("job_start_overdue = %d, want 1 measured from the first assignment\n%s", n, e.logs)
	}
}

func TestJobStartOverdueIsSilentWhenStartedOrCompletedFirst(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.setup()
	e.assign("a-push", 1, 2)
	e.c.HandleMessage(context.Background(), e.set("a-push"), &source.Message{
		ID: 2, Started: []source.RunnerJob{{RunnerRequestID: 1, RunnerName: "r1"}},
	})
	e.c.HandleMessage(context.Background(), e.set("a-push"), &source.Message{
		ID: 3, Completed: []source.RunnerJob{{RunnerRequestID: 2, RunnerName: "r2", Result: "succeeded"}},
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
	e.assign("a-push", 1, 2)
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
