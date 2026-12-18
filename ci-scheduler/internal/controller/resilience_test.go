package controller

import (
	"context"
	"errors"
	"strings"
	"sync"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/source"
)

// setPhase moves a Pod to a phase and stamps its creation time.
func (e *env) setPhase(name string, phase corev1.PodPhase, created time.Time) {
	e.t.Helper()
	ctx := context.Background()
	p, err := e.cs.CoreV1().Pods(ns).Get(ctx, name, metav1.GetOptions{})
	if err != nil {
		e.t.Fatal(err)
	}
	p.Status.Phase = phase
	p.CreationTimestamp = metav1.NewTime(created)
	if _, err := e.cs.CoreV1().Pods(ns).Update(ctx, p, metav1.UpdateOptions{}); err != nil {
		e.t.Fatal(err)
	}
}

func (e *env) onlyPod() string {
	e.t.Helper()
	ps := e.pods()
	if len(ps) != 1 {
		e.t.Fatalf("pods = %d, want exactly 1", len(ps))
	}
	return ps[0].Name
}

func TestSucceededPodIsKeptWhileGitHubStillCountsItsJob(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	e.message("a-pr", 1, 0)
	name := e.onlyPod()
	e.setPhase(name, corev1.PodSucceeded, t0)

	e.c.Settle(context.Background())
	e.c.Settle(context.Background())
	if got := e.onlyPod(); got != name {
		t.Fatalf("pod = %s, want the finished %s kept", got, name)
	}
	if n := len(e.src.JITNames); n != 1 {
		t.Fatalf("JIT configs = %d, want 1: one assignment gets one Pod", n)
	}

	e.message("a-pr", 0, 0) // the stats drop: now the finished Pod can go
	if n := len(e.pods()); n != 0 {
		t.Fatalf("pods = %d, want 0 once the job no longer counts", n)
	}
}

func TestFailedPodIsRetriedWithBackoffThenGivesUp(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	ctx := context.Background()
	e.message("a-pr", 1, 0)

	fail := func() { e.setPhase(e.onlyPod(), corev1.PodFailed, e.now); e.c.Settle(ctx) }

	fail()
	if n := len(e.pods()); n != 0 || len(e.src.JITNames) != 1 {
		t.Fatalf("right after a failure: pods=%d JIT=%d, want 0 and 1 (backoff)", n, len(e.src.JITNames))
	}
	e.now = e.now.Add(podRetryBackoff - time.Second)
	e.c.Settle(ctx)
	if len(e.pods()) != 0 {
		t.Fatal("recreated before the backoff ended")
	}
	e.now = e.now.Add(2 * time.Second)
	e.c.Settle(ctx)
	if len(e.pods()) != 1 || len(e.src.JITNames) != 2 {
		t.Fatalf("after backoff: pods=%d JIT=%d, want 1 and 2", len(e.pods()), len(e.src.JITNames))
	}

	fail() // second failure: the wait doubles
	e.now = e.now.Add(podRetryBackoff + time.Second)
	e.c.Settle(ctx)
	if len(e.pods()) != 0 {
		t.Fatal("second backoff must be longer than the first")
	}
	e.now = e.now.Add(podRetryBackoff)
	e.c.Settle(ctx)
	if len(e.pods()) != 1 {
		t.Fatalf("pods = %d, want the third attempt", len(e.pods()))
	}

	fail() // third failure: the cap
	e.now = e.now.Add(48 * time.Hour)
	e.c.Settle(ctx)
	if len(e.pods()) != 0 || len(e.src.JITNames) != maxPodFailures {
		t.Fatalf("after the cap: pods=%d JIT=%d, want 0 and %d", len(e.pods()), len(e.src.JITNames), maxPodFailures)
	}
	if !strings.Contains(e.logs.String(), `"event":"pod_retries_exhausted"`) {
		t.Fatalf("giving up must be logged\n%s", e.logs)
	}

	// The streak ends when GitHub no longer counts a job for the scale set.
	e.message("a-pr", 0, 0)
	e.message("a-pr", 1, 0)
	if len(e.pods()) != 1 {
		t.Fatalf("pods = %d, want a fresh Pod for a new assignment", len(e.pods()))
	}
}

func TestStartedJobEndsTheFailureStreak(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	ctx := context.Background()
	e.message("a-pr", 2, 0)
	for _, p := range e.pods() {
		e.setPhase(p.Name, corev1.PodFailed, e.now)
	}
	e.c.Settle(ctx)
	e.c.HandleMessage(ctx, e.set("a-pr"), &source.Message{
		ID: 2, Stats: &source.Stats{TotalAssignedJobs: 2, TotalRunningJobs: 1},
		Started: []source.RunnerJob{{RunnerRequestID: 1, RunnerName: "x"}},
	})
	if got := e.set("a-pr").failures; got != 0 {
		t.Fatalf("failures = %d, want 0 after a runner really started a job", got)
	}
}

func TestPendingPodIsReclaimedAfterTheThreshold(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	ctx := context.Background()
	e.message("a-pr", 1, 0)
	name := e.onlyPod()

	e.setPhase(name, corev1.PodPending, e.now.Add(-pendingTimeout+time.Minute))
	e.c.Settle(ctx)
	if e.onlyPod() != name {
		t.Fatal("a Pod pending for less than the threshold must stay")
	}

	e.setPhase(name, corev1.PodPending, e.now.Add(-pendingTimeout-time.Second))
	e.c.Settle(ctx)
	if n := len(e.pods()); n != 0 {
		t.Fatalf("pods = %d, want the stuck Pod reclaimed", n)
	}
	if !strings.Contains(e.logs.String(), `"event":"pod_pending_reclaimed"`) {
		t.Fatalf("reclaim must be logged\n%s", e.logs)
	}
	e.now = e.now.Add(podRetryBackoff + time.Second)
	e.c.Settle(ctx)
	if len(e.pods()) != 1 {
		t.Fatalf("pods = %d, want a replacement after the backoff", len(e.pods()))
	}
}

func TestDemandSnapshotExpires(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 3, 3)
	e.setup()
	e.src.SetQueued("o/a", []source.QueuedJob{queued("o/a", 1, "a-pr", t0)})
	e.settle()
	e.src.QueueErr = errors.New("down")

	e.now = t0.Add(demandMaxAge - time.Second)
	e.settle()
	if got := e.c.Capacity("a-pr"); got != 1 {
		t.Fatalf("capacity = %d, want 1: the snapshot is still fresh enough", got)
	}
	e.now = t0.Add(demandMaxAge + time.Second)
	e.settle()
	if got := e.c.Capacity("a-pr"); got != 0 {
		t.Fatalf("capacity = %d, want 0: stale demand counts as none", got)
	}
	if !strings.Contains(e.logs.String(), `"event":"demand_snapshot_expired"`) {
		t.Fatalf("expiry must be logged\n%s", e.logs)
	}
}

func TestRateLimitedDemandReadIsLoggedAsSuch(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 3, 3)
	e.setup()
	e.src.QueueErr = errors.Join(source.ErrRateLimited, errors.New("until later"))
	e.settle()
	if !strings.Contains(e.logs.String(), `"event":"demand_rate_limited"`) {
		t.Fatalf("want demand_rate_limited\n%s", e.logs)
	}
}

type sleepLog struct {
	mu sync.Mutex
	ds []time.Duration
}

func (s *sleepLog) sleep(_ context.Context, d time.Duration) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.ds = append(s.ds, d)
	return nil
}

func (s *sleepLog) all() []time.Duration {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]time.Duration(nil), s.ds...)
}

func TestRunExitsWhenPollingKeepsFailing(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	sl := &sleepLog{}
	e.c.deps.Sleep = sl.sleep
	e.c.deps.Jitter = func(d time.Duration) time.Duration { return d }
	e.src.SetGetErr(1, errors.New("session expired")) // scale set 1 = a-push

	err := e.c.Run(context.Background(), Intervals{Demand: time.Hour, Usage: time.Hour})
	if err == nil || !strings.Contains(err.Error(), "session expired") {
		t.Fatalf("Run err = %v, want the poll error so Kubernetes restarts the listener", err)
	}
	ds := sl.all()
	if len(ds) != maxPollFailures-1 {
		t.Fatalf("sleeps = %v, want %d backoffs between %d failures", ds, maxPollFailures-1, maxPollFailures)
	}
	for i := 1; i < len(ds); i++ {
		if ds[i] < ds[i-1] {
			t.Errorf("backoff shrank: %v", ds)
		}
	}
	if ds[0] != pollRetryBase || ds[len(ds)-1] > pollRetryMax {
		t.Errorf("backoff = %v, want it to start at %v and stay within %v", ds, pollRetryBase, pollRetryMax)
	}
}

func TestSessionOpenGivesUpOnErrorsThatWaitingDoesNotFix(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	bad := errors.New("401 unauthorized")
	e.src.SessionErrs = []error{bad, bad, bad, bad, bad, bad}
	err := e.c.Setup(context.Background())
	if err == nil || !errors.Is(err, bad) {
		t.Fatalf("Setup err = %v, want the 401 after a few attempts", err)
	}
	if e.src.Opens != maxOpenAttempts {
		t.Fatalf("open attempts = %d, want %d", e.src.Opens, maxOpenAttempts)
	}
	if !strings.Contains(e.logs.String(), `"event":"session_open_giving_up"`) {
		t.Fatalf("giving up must be logged\n%s", e.logs)
	}
}

func TestSessionConflictsAreNotCountedTowardsGivingUp(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	c := errors.Join(source.ErrSessionConflict, errors.New("409"))
	errs := make([]error, 3*maxOpenAttempts)
	for i := range errs {
		errs[i] = c
	}
	e.src.SessionErrs = errs
	e.setup() // must still succeed once the conflicts clear
}
