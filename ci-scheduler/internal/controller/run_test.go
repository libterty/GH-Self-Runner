package controller

import (
	"context"
	"slices"
	"testing"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/source"
)

func eventually(t *testing.T, what string, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		if cond() {
			return
		}
		time.Sleep(5 * time.Millisecond)
	}
	t.Fatalf("timed out waiting for %s", what)
}

func TestRunGrantsRestartsThePollCreatesPodAndClosesSessions(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	// The Fake numbers scale sets in creation order; reading the controller's
	// own state from here would race with Run.
	const pushID = 1
	ids := map[string]int{"a-push": 1, "a-pr": 2}
	e.src.SetQueued("o/a", []source.QueuedJob{queued("o/a", 1, "a-push", t0)})
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- e.c.Run(ctx, Intervals{Demand: 10 * time.Millisecond, Usage: 10 * time.Millisecond}) }()

	// The grant must reach a running long poll without waiting out its timeout.
	eventually(t, "a poll with capacity 1", func() bool {
		s := e.src.Session(pushID)
		return s != nil && slices.Contains(s.Capacities(), 1)
	})
	s := e.src.Session(pushID)
	s.Push(&source.Message{ID: 7, Stats: &source.Stats{TotalAssignedJobs: 1}})
	eventually(t, "the Pod and the message ack", func() bool {
		return len(e.pods()) == 1 && slices.Contains(s.Deleted(), 7)
	})

	cancel()
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	for _, set := range []string{"a-push", "a-pr"} {
		if !e.src.Session(ids[set]).Closed() {
			t.Errorf("session of %s not closed on shutdown", set)
		}
	}
}
