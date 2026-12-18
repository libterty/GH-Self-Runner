package probe

import (
	"context"
	"strings"
	"testing"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/ghrest"
)

// realRun is a CI run (not the probe) that GitHub last updated at updated.
func realRun(id int64, updated time.Time) ghrest.Run {
	return ghrest.Run{ID: id, DisplayTitle: "fix: something", Path: ".github/workflows/ci.yml",
		Event: "push", Status: "in_progress", CreatedAt: updated.Add(-time.Minute), UpdatedAt: updated}
}

// realJob is a job a runner of the given label took at started.
func realJob(id int64, label string, started time.Time) ghrest.Job {
	return ghrest.Job{ID: id, Name: "lint", Status: "in_progress", RunnerName: label + "-abcde",
		Labels: []string{label}, CreatedAt: started.Add(-30 * time.Second), StartedAt: started}
}

func (h *harness) withRealJob(run ghrest.Run, jobs ...ghrest.Job) {
	h.p.SkipWindow = 10 * time.Minute
	h.api.since = func(string, time.Time) ([]ghrest.Run, error) { return []ghrest.Run{run}, nil }
	h.api.jobs = func(_ string, id int64) ([]ghrest.Job, error) {
		if id == run.ID {
			return jobs, nil
		}
		return nil, nil
	}
}

func TestARealJobOnThePoolInTheWindowCoversTheRepo(t *testing.T) {
	h := newHarness("o/a")
	started := t0.Add(-2 * time.Minute)
	h.withRealJob(realRun(7, started), realJob(70, "a-push", started))

	h.p.Run(context.Background())

	if len(h.api.dispatched) != 0 {
		t.Fatalf("dispatched %v, want no probe when a real job covers the repo", h.api.dispatched)
	}
	s := h.sample(t, 0)
	if s["result"] != "covered" || s["run_id"] != float64(7) || s["job_id"] != float64(70) {
		t.Fatalf("sample = %v, want covered with the real job's run_id and job_id", s)
	}
	if _, ok := s["queue_seconds"]; ok {
		t.Fatal("a covered sample has no queue_seconds")
	}
	if c := h.events(t, "probe_cycle")[0]; c["samples"] != float64(1) || c["failed"] != float64(0) {
		t.Fatalf("cycle = %v, want one sample and covered not counted as failed", c)
	}
}

func TestRealJobsThatDoNotProveThePoolStillProbe(t *testing.T) {
	for name, tc := range map[string]struct {
		run ghrest.Run
		job ghrest.Job
	}{
		"started 10m1s ago": {
			realRun(7, t0.Add(-10*time.Minute-time.Second)), realJob(70, "a-push", t0.Add(-10*time.Minute-time.Second)),
		},
		"ran on ubuntu-latest": {realRun(7, t0.Add(-time.Minute)), realJob(70, "ubuntu-latest", t0.Add(-time.Minute))},
		"another repo's label": {realRun(7, t0.Add(-time.Minute)), realJob(70, "b-pr", t0.Add(-time.Minute))},
		"no runner took it": {realRun(7, t0.Add(-time.Minute)), func() ghrest.Job {
			j := realJob(70, "a-pr", t0.Add(-time.Minute))
			j.RunnerName, j.Status = "", "queued"
			return j
		}()},
		"the probe run itself": {func() ghrest.Run {
			r := probeRun(7, "old")
			r.UpdatedAt = t0.Add(-time.Minute)
			return r
		}(), realJob(70, "a-push", t0.Add(-time.Minute))},
	} {
		t.Run(name, func(t *testing.T) {
			h := newHarness("o/a")
			h.withRealJob(tc.run, tc.job)
			h.p.Run(context.Background())
			if len(h.api.dispatched) != 1 {
				t.Fatalf("dispatched %v, want the probe to run", h.api.dispatched)
			}
			if r := h.sample(t, 0)["result"]; r == "covered" {
				t.Fatal("not a real job on the pool: must not be covered")
			}
		})
	}
}

func TestASkipCheckThatFailsStillProbesAndSaysSo(t *testing.T) {
	h := newHarness("o/a")
	h.p.SkipWindow = 10 * time.Minute
	h.api.since = func(string, time.Time) ([]ghrest.Run, error) {
		return nil, &ghrest.APIError{Status: 403}
	}
	h.p.Run(context.Background())
	if len(h.api.dispatched) != 1 {
		t.Fatal("an unreadable history must not skip the probe")
	}
	f := h.events(t, "probe_skip_check_failed")
	if len(f) != 1 || f[0]["repo"] != "o/a" || f[0]["http_status"] != float64(403) {
		t.Fatalf("probe_skip_check_failed = %v", f)
	}
}

func TestNoSkipWindowMeansNoHistoryLookup(t *testing.T) {
	h := newHarness("o/a")
	h.p.Run(context.Background())
	for _, c := range h.api.calls {
		if c == "since o/a" {
			t.Fatal("SkipWindow 0 must not read the run history")
		}
	}
}

// succeed scripts a probe run that a runner takes at once and that is
// completed whenever it is read again.
func (h *harness) succeed(id int64, probeID string, status func() string) {
	h.p.DeleteSucceeded = true
	h.api.list = func(string) ([]ghrest.Run, error) { return []ghrest.Run{probeRun(id, probeID)}, nil }
	h.api.get = func(string, int64) (ghrest.Run, error) {
		r := probeRun(id, probeID)
		r.Status = status()
		if r.Status == "completed" {
			r.Conclusion = "success"
		}
		return r, nil
	}
	h.api.jobs = func(string, int64) ([]ghrest.Job, error) {
		return []ghrest.Job{startedJob(t0, t0.Add(5*time.Second))}, nil
	}
}

func TestASuccessfulProbeRunIsDeletedAfterItsSample(t *testing.T) {
	h := newHarness("o/a")
	h.succeed(42, "id1", func() string { return "completed" })
	h.p.Run(context.Background())

	if len(h.api.deleted) != 1 || h.api.deleted[0] != "o/a 42" {
		t.Fatalf("deleted %v, want run 42", h.api.deleted)
	}
	if h.sample(t, 0)["result"] != "success" {
		t.Fatal("the sample stays a success")
	}
	d := h.events(t, "probe_run_deleted")
	if len(d) != 1 || d[0]["repo"] != "o/a" || d[0]["run_id"] != float64(42) {
		t.Fatalf("probe_run_deleted = %v", d)
	}
	// The sample comes first: a crash while deleting must not lose it.
	if sample, deleted := indexOf(h, "probe_sample"), indexOf(h, "probe_run_deleted"); sample > deleted {
		t.Fatal("probe_sample must be printed before the run is deleted")
	}
}

func TestARunThatDoesNotFinishWithinAMinuteIsNotDeleted(t *testing.T) {
	h := newHarness("o/a")
	h.succeed(42, "id1", func() string { return "in_progress" })
	h.p.Run(context.Background())
	if len(h.api.deleted) != 0 {
		t.Fatal("a run that is still going must not be deleted")
	}
	f := h.events(t, "probe_delete_failed")
	if len(f) != 1 || f[0]["reason"] != "not_completed" || f[0]["run_id"] != float64(42) {
		t.Fatalf("probe_delete_failed = %v", f)
	}
}

func TestARunThatNoLongerMatchesItsProbeIDIsNotDeleted(t *testing.T) {
	h := newHarness("o/a")
	h.succeed(42, "id1", func() string { return "completed" })
	get := h.api.get
	h.api.get = func(repo string, id int64) (ghrest.Run, error) {
		r, err := get(repo, id)
		if strings.Contains(h.out.String(), `"event":"probe_sample"`) { // the read before deleting
			r.Path = ".github/workflows/release.yml"
		}
		return r, err
	}
	h.p.Run(context.Background())
	if len(h.api.deleted) != 0 {
		t.Fatal("never delete a run that does not match the probe ID")
	}
	if f := h.events(t, "probe_delete_failed"); len(f) != 1 || f[0]["reason"] != "not_owned" {
		t.Fatalf("probe_delete_failed = %v", f)
	}
}

func TestADeleteThatFailsKeepsTheSuccess(t *testing.T) {
	h := newHarness("o/a")
	h.succeed(42, "id1", func() string { return "completed" })
	h.api.del = func(string, int64) error { return &ghrest.APIError{Status: 500} }
	h.p.Run(context.Background())
	if h.sample(t, 0)["result"] != "success" {
		t.Fatal("a failed delete must not change the sample")
	}
	if f := h.events(t, "probe_delete_failed"); len(f) != 1 || f[0]["http_status"] != float64(500) {
		t.Fatalf("probe_delete_failed = %v", f)
	}
	if c := h.events(t, "probe_cycle")[0]; c["failed"] != float64(0) {
		t.Fatal("a failed delete is not a failed sample")
	}
}

func TestOnlySuccessfulRunsAreDeleted(t *testing.T) {
	h := newHarness("o/a")
	h.p.DeleteSucceeded = true
	h.scriptRun(42, "id1", func() []ghrest.Job { return nil }) // never starts: timeout
	h.p.Run(context.Background())
	if h.sample(t, 0)["result"] != "timeout" {
		t.Fatal("test setup: want a timeout")
	}
	if len(h.api.deleted) != 0 {
		t.Fatal("a timed-out probe run stays on GitHub")
	}
}

// indexOf is the line number of the first event with this name, or -1.
func indexOf(h *harness, event string) int {
	for i, line := range strings.Split(h.out.String(), "\n") {
		if strings.Contains(line, `"event":"`+event+`"`) {
			return i
		}
	}
	return -1
}

func TestARunThatTheRunnerTookButThatFailedIsKept(t *testing.T) {
	h := newHarness("o/a")
	h.succeed(42, "id1", func() string { return "completed" })
	get := h.api.get
	h.api.get = func(repo string, id int64) (ghrest.Run, error) {
		r, err := get(repo, id)
		r.Conclusion = "failure"
		return r, err
	}
	h.p.Run(context.Background())
	if len(h.api.deleted) != 0 {
		t.Fatal("a probe run that did not succeed stays on GitHub for its log")
	}
	if f := h.events(t, "probe_delete_failed"); len(f) != 1 || f[0]["reason"] != "not_success" {
		t.Fatalf("probe_delete_failed = %v", f)
	}
}

func TestTheSkipCheckLooksAtTheNewestRunsAndStopsAtTheLimit(t *testing.T) {
	h := newHarness("o/a")
	h.p.SkipWindow = 10 * time.Minute
	var runs []ghrest.Run
	for i := int64(1); i <= maxSkipCheckRuns+5; i++ {
		runs = append(runs, realRun(i, t0.Add(-time.Duration(i)*time.Second)))
	}
	h.api.since = func(string, time.Time) ([]ghrest.Run, error) { return runs, nil }
	jobCalls := 0
	h.api.jobs = func(_ string, id int64) ([]ghrest.Job, error) {
		jobCalls++
		return []ghrest.Job{realJob(id*10, "ubuntu-latest", t0.Add(-time.Minute))}, nil
	}
	h.p.Run(context.Background())
	if jobCalls != maxSkipCheckRuns {
		t.Fatalf("listed jobs of %d runs, want at most %d", jobCalls, maxSkipCheckRuns)
	}
	if len(h.api.dispatched) != 1 {
		t.Fatal("past the limit the repo is probed as usual")
	}
	if f := h.events(t, "probe_skip_check_failed"); len(f) != 1 || f[0]["reason"] != "too_many_runs" {
		t.Fatalf("probe_skip_check_failed = %v", f)
	}
}

func TestADeleteErrorWithoutAnHTTPStatusHasNoStatusField(t *testing.T) {
	h := newHarness("o/a")
	h.succeed(42, "id1", func() string { return "completed" })
	h.api.del = func(string, int64) error { return context.DeadlineExceeded }
	h.p.Run(context.Background())
	f := h.events(t, "probe_delete_failed")
	if len(f) != 1 {
		t.Fatalf("probe_delete_failed = %v", f)
	}
	if _, ok := f[0]["http_status"]; ok {
		t.Fatal("no HTTP response, no http_status")
	}
}

func TestACancelledRoundDoesNotReportASkipCheckFailure(t *testing.T) {
	h := newHarness("o/a")
	h.p.SkipWindow = 10 * time.Minute
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	h.api.since = func(string, time.Time) ([]ghrest.Run, error) { return nil, ctx.Err() }
	h.p.Run(ctx)
	if f := h.events(t, "probe_skip_check_failed"); len(f) != 0 {
		t.Fatalf("a cancelled round is not a skip-check failure: %v", f)
	}
	if len(h.events(t, "probe_sample")) != 1 {
		t.Fatal("still one sample per repo")
	}
}
