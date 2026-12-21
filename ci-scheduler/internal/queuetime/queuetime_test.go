package queuetime

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/event"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/ghrest"
)

var (
	t0  = time.Date(2026, 12, 14, 0, 0, 0, 0, time.UTC)
	now = t0.Add(time.Hour)
)

type fakeAPI struct {
	runs    map[string][]ghrest.Run
	runsErr map[string]error
	jobs    map[int64][]ghrest.Job
	jobsErr map[int64]error
	listed  []int64 // run IDs whose jobs were listed
	since   time.Time
}

func (f *fakeAPI) ListRunsSince(_ context.Context, repo string, since time.Time) ([]ghrest.Run, error) {
	f.since = since
	return f.runs[repo], f.runsErr[repo]
}

func (f *fakeAPI) ListJobs(_ context.Context, _ string, runID int64) ([]ghrest.Job, error) {
	f.listed = append(f.listed, runID)
	return f.jobs[runID], f.jobsErr[runID]
}

func run(id int64, ev, branch string) ghrest.Run {
	return ghrest.Run{ID: id, Event: ev, HeadBranch: branch, Path: ".github/workflows/ci.yml", RunAttempt: 1}
}

func started(id, runID int64, name string, queued time.Duration) ghrest.Job {
	return ghrest.Job{ID: id, RunID: runID, RunAttempt: 1, Name: name, Status: "completed", Conclusion: "success",
		RunnerID: 5, RunnerName: "r", Labels: []string{"ci-a-push"}, CreatedAt: t0, StartedAt: t0.Add(queued), CompletedAt: t0.Add(queued + time.Minute)}
}

func setup(repos ...string) (*Reconciler, *fakeAPI, *bytes.Buffer) {
	api := &fakeAPI{runs: map[string][]ghrest.Run{}, runsErr: map[string]error{}, jobs: map[int64][]ghrest.Job{}, jobsErr: map[int64]error{}}
	out := &bytes.Buffer{}
	return &Reconciler{API: api, Repos: repos, ScaleSetPrefix: "ci-", Emit: event.New(out, func() time.Time { return now }), Now: func() time.Time { return now }}, api, out
}

func events(t *testing.T, out *bytes.Buffer, name string) []map[string]any {
	t.Helper()
	var res []map[string]any
	for _, line := range strings.Split(strings.TrimSpace(out.String()), "\n") {
		if line == "" {
			continue
		}
		var m map[string]any
		if err := json.Unmarshal([]byte(line), &m); err != nil {
			t.Fatal(err)
		}
		if m["event"] == name {
			res = append(res, m)
		}
	}
	return res
}

// requireOnlyCycle fails unless the run printed nothing but its closing
// reconcile_cycle.
func requireOnlyCycle(t *testing.T, out *bytes.Buffer) {
	t.Helper()
	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	if len(lines) != 1 || !strings.Contains(lines[0], `"event":"reconcile_cycle"`) {
		t.Fatalf("expected only reconcile_cycle, got %s", out.String())
	}
}

func TestStartedJobEmitsQueueTimeWithPriorityAndIdentity(t *testing.T) {
	cases := []struct {
		name, event, branch string
		priority            float64
	}{
		// Two tiers: push and manual runs first, other events (PR, the daily full run) after; the branch does not matter
		{"push main", "push", "main", 0},
		{"push release", "push", "release/1.2", 0},
		{"push feature", "push", "feat/x", 0},
		{"pull request", "pull_request", "feat/x", 1},
		{"workflow_dispatch", "workflow_dispatch", "main", 0},
		{"schedule", "schedule", "main", 1},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			r, api, out := setup("o/a")
			api.runs["o/a"] = []ghrest.Run{run(10, c.event, c.branch)}
			api.jobs[10] = []ghrest.Job{started(99, 10, "lint", 95*time.Second)}

			r.Reconcile(context.Background(), Window{Since: t0})

			ev := events(t, out, "job_queue_time")
			if len(ev) != 1 {
				t.Fatalf("want 1 event, got %d: %s", len(ev), out.String())
			}
			e := ev[0]
			if e["repo"] != "o/a" || e["event_type"] != c.event || e["priority"] != c.priority ||
				e["queue_seconds"] != float64(95) || e["run_id"] != float64(10) || e["run_attempt"] != float64(1) || e["job_id"] != float64(99) {
				t.Fatalf("unexpected %v", e)
			}
		})
	}
}

func TestARunOfAnyWorkflowPathIsReconciled(t *testing.T) {
	paths := []string{
		".github/workflows/ci.yml",
		".github/workflows/nightly.yml@refs/heads/main",
		".github/workflows/some-other-name.yaml",
	}
	r, api, out := setup("o/a")
	for i, p := range paths {
		id := int64(10 + i)
		rn := run(id, "push", "main")
		rn.Path = p
		api.runs["o/a"] = append(api.runs["o/a"], rn)
		api.jobs[id] = []ghrest.Job{started(id*10, id, "build", time.Second)}
	}

	r.Reconcile(context.Background(), Window{Since: t0})

	if n := len(events(t, out, "job_queue_time")); n != len(paths) {
		t.Fatalf("want %d queue times, got %d: %s", len(paths), n, out.String())
	}
	if len(api.listed) != len(paths) {
		t.Fatalf("listed jobs of runs %v, want all %d", api.listed, len(paths))
	}
}

func TestReconcileCyclePrintsReposAndGaps(t *testing.T) {
	r, api, out := setup("o/a", "o/b")
	api.runs["o/a"] = []ghrest.Run{run(10, "push", "main")}
	api.jobs[10] = []ghrest.Job{started(1, 10, "lint", time.Second)}
	api.runsErr["o/b"] = errors.New("HTTP 500")

	r.Reconcile(context.Background(), Window{Since: t0})

	ev := events(t, out, "reconcile_cycle")
	if len(ev) != 1 {
		t.Fatalf("want exactly 1 reconcile_cycle, got %d: %s", len(ev), out.String())
	}
	if ev[0]["repos"] != float64(2) || ev[0]["gaps"] != float64(1) {
		t.Fatalf("reconcile_cycle fields: %v, want repos=2 gaps=1", ev[0])
	}
	// It is the last line of the run, after every repo has been handled.
	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	if !strings.Contains(lines[len(lines)-1], `"event":"reconcile_cycle"`) {
		t.Fatalf("reconcile_cycle is not the last event:\n%s", out.String())
	}
}

func TestReconcileCycleCountsOneGapPerRepoEvenWhenManyJobListsFail(t *testing.T) {
	r, api, out := setup("o/a")
	api.runs["o/a"] = []ghrest.Run{run(10, "push", "main"), run(11, "push", "main")}
	api.jobsErr[10] = errors.New("HTTP 500")
	api.jobsErr[11] = errors.New("HTTP 500")

	r.Reconcile(context.Background(), Window{Since: t0})

	ev := events(t, out, "reconcile_cycle")
	if len(ev) != 1 || ev[0]["repos"] != float64(1) || ev[0]["gaps"] != float64(1) {
		t.Fatalf("got %v", ev)
	}
}

func TestNoReconcileCycleWhenCancelled(t *testing.T) {
	r, api, out := setup("o/a")
	api.runs["o/a"] = []ghrest.Run{run(10, "push", "main")}
	api.jobs[10] = []ghrest.Job{started(1, 10, "lint", time.Second)}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	r.Reconcile(ctx, Window{Since: t0})

	if ev := events(t, out, "reconcile_cycle"); len(ev) != 0 {
		t.Fatalf("a cancelled run must not claim it finished: %s", out.String())
	}
}

func TestJobCancelledBeforeAnyRunnerIsCountedSeparately(t *testing.T) {
	r, api, out := setup("o/a")
	api.runs["o/a"] = []ghrest.Run{run(10, "pull_request", "feat/x")}
	j := ghrest.Job{ID: 7, RunID: 10, RunAttempt: 2, Name: "docs", Status: "completed", Conclusion: "cancelled", Labels: []string{"ci-a-pr"}, CreatedAt: t0, StartedAt: t0, CompletedAt: t0.Add(time.Minute)}
	api.jobs[10] = []ghrest.Job{j}

	r.Reconcile(context.Background(), Window{Since: t0})

	if n := len(events(t, out, "job_queue_time")); n != 0 {
		t.Fatalf("never started, must not produce a queue time (%d)", n)
	}
	ev := events(t, out, "job_cancelled_before_start")
	if len(ev) != 1 {
		t.Fatalf("got %s", out.String())
	}
	e := ev[0]
	if e["repo"] != "o/a" || e["event_type"] != "pull_request" || e["run_id"] != float64(10) || e["run_attempt"] != float64(2) || e["job_id"] != float64(7) || e["reason"] == "" || e["reason"] == nil {
		t.Fatalf("unexpected %v", e)
	}
}

func TestJobCancelledAfterItStartedStillHasItsQueueTime(t *testing.T) {
	r, api, out := setup("o/a")
	api.runs["o/a"] = []ghrest.Run{run(10, "push", "main")}
	j := started(7, 10, "x", 10*time.Second)
	j.Conclusion = "cancelled"
	api.jobs[10] = []ghrest.Job{j}
	r.Reconcile(context.Background(), Window{Since: t0})
	if len(events(t, out, "job_queue_time")) != 1 || len(events(t, out, "job_cancelled_before_start")) != 0 {
		t.Fatal(out.String())
	}
}

func TestStillQueuedAndSkippedJobsEmitNothing(t *testing.T) {
	r, api, out := setup("o/a")
	api.runs["o/a"] = []ghrest.Run{run(10, "push", "main")}
	queued := ghrest.Job{ID: 1, RunID: 10, Status: "queued", CreatedAt: t0, StartedAt: t0}
	waiting := ghrest.Job{ID: 2, RunID: 10, Status: "waiting", CreatedAt: t0}
	skipped := ghrest.Job{ID: 3, RunID: 10, Status: "completed", Conclusion: "skipped", CreatedAt: t0, StartedAt: t0, CompletedAt: t0}
	api.jobs[10] = []ghrest.Job{queued, waiting, skipped}
	r.Reconcile(context.Background(), Window{Since: t0})
	requireOnlyCycle(t, out)
}

func TestSameJobNameInDifferentRunsOrAttemptsIsNeverMerged(t *testing.T) {
	r, api, out := setup("o/a")
	api.runs["o/a"] = []ghrest.Run{run(10, "push", "main"), run(11, "push", "main")}
	a1 := started(100, 10, "lint", 10*time.Second)
	a2 := started(101, 10, "lint", 20*time.Second)
	a2.RunAttempt = 2
	b := started(102, 11, "lint", 30*time.Second)
	api.jobs[10] = []ghrest.Job{a1, a2}
	api.jobs[11] = []ghrest.Job{b}

	r.Reconcile(context.Background(), Window{Since: t0})

	ev := events(t, out, "job_queue_time")
	if len(ev) != 3 {
		t.Fatalf("want 3 distinct events, got %d", len(ev))
	}
	got := map[float64]bool{}
	for _, e := range ev {
		got[e["queue_seconds"].(float64)] = true
	}
	if !got[10] || !got[20] || !got[30] {
		t.Fatalf("values merged: %v", got)
	}
}

func TestSameKeySeenTwiceIsReportedOnceAcrossReconciles(t *testing.T) {
	r, api, out := setup("o/a")
	api.runs["o/a"] = []ghrest.Run{run(10, "push", "main"), run(10, "push", "main")}
	api.jobs[10] = []ghrest.Job{started(1, 10, "lint", time.Second), started(1, 10, "lint", time.Second)}
	r.Reconcile(context.Background(), Window{Since: t0})
	r.Reconcile(context.Background(), Window{Since: t0})
	if n := len(events(t, out, "job_queue_time")); n != 1 {
		t.Fatalf("want 1, got %d", n)
	}
}

func TestRunsAPIFailureEmitsGapForThatRepoOnlyAndOthersContinue(t *testing.T) {
	r, api, out := setup("o/a", "o/b")
	api.runsErr["o/a"] = &ghrest.APIError{Status: 502}
	api.runs["o/b"] = []ghrest.Run{run(20, "push", "main")}
	onB := started(1, 20, "lint", time.Second)
	onB.Labels = []string{"ci-b-pr"}
	api.jobs[20] = []ghrest.Job{onB}

	r.Reconcile(context.Background(), Window{Since: t0})

	gaps := events(t, out, "reconcile_gap")
	if len(gaps) != 1 || gaps[0]["repo"] != "o/a" || gaps[0]["from"] != "2026-12-14T00:00:00Z" || gaps[0]["to"] != "2026-12-14T01:00:00Z" {
		t.Fatalf("gaps %v", gaps)
	}
	if len(events(t, out, "job_queue_time")) != 1 {
		t.Fatal("o/b must still be reconciled")
	}
}

func TestJobsAPIFailureEmitsOneGapPerRepoAndOtherRunsContinue(t *testing.T) {
	r, api, out := setup("o/a")
	api.runs["o/a"] = []ghrest.Run{run(10, "push", "main"), run(11, "push", "main"), run(12, "push", "main")}
	api.jobsErr[10] = errors.New("boom")
	api.jobsErr[11] = errors.New("boom")
	api.jobs[12] = []ghrest.Job{started(1, 12, "lint", time.Second)}

	r.Reconcile(context.Background(), Window{Since: t0})

	if n := len(events(t, out, "reconcile_gap")); n != 1 {
		t.Fatalf("want 1 gap, got %d", n)
	}
	if len(events(t, out, "job_queue_time")) != 1 {
		t.Fatal("run 12 must still be reported")
	}
}

func TestWindowFromLimitsEmissionAndGapReportsThatWindow(t *testing.T) {
	r, api, out := setup("o/a")
	api.runs["o/a"] = []ghrest.Run{run(10, "push", "main")}
	old := started(1, 10, "old", time.Second)        // started t0+1s
	fresh := started(2, 10, "fresh", 50*time.Minute) // started t0+50m
	cancelledOld := ghrest.Job{ID: 3, RunID: 10, Labels: []string{"ci-a-pr"}, Status: "completed", Conclusion: "cancelled", CreatedAt: t0, StartedAt: t0, CompletedAt: t0.Add(time.Minute)}
	api.jobs[10] = []ghrest.Job{old, fresh, cancelledOld}

	from := t0.Add(30 * time.Minute)
	r.Reconcile(context.Background(), Window{Since: t0, From: from})

	ev := events(t, out, "job_queue_time")
	if len(ev) != 1 || ev[0]["job_id"] != float64(2) {
		t.Fatalf("got %v", ev)
	}
	if len(events(t, out, "job_cancelled_before_start")) != 0 {
		t.Fatal("old cancellation is outside the window")
	}

	api.runsErr["o/a"] = errors.New("x")
	r.Reconcile(context.Background(), Window{Since: t0, From: from})
	gaps := events(t, out, "reconcile_gap")
	if len(gaps) != 1 || gaps[0]["from"] != "2026-12-14T00:30:00Z" {
		t.Fatalf("gap should describe the emission window: %v", gaps)
	}
	if !api.since.Equal(t0) {
		t.Fatalf("runs must be listed from Since, got %v", api.since)
	}
}

func TestNoReposStillSucceeds(t *testing.T) {
	r, _, out := setup()
	r.Reconcile(context.Background(), Window{Since: t0})
	requireOnlyCycle(t, out)
}

func TestWindowToIsExclusiveAndConsecutiveWindowsReportEachJobOnce(t *testing.T) {
	api := &fakeAPI{runs: map[string][]ghrest.Run{"o/a": {run(10, "push", "main")}}, runsErr: map[string]error{}, jobs: map[int64][]ghrest.Job{}, jobsErr: map[int64]error{}}
	api.jobs[10] = []ghrest.Job{
		started(1, 10, "a", 10*time.Minute), // started t0+10m
		started(2, 10, "b", 20*time.Minute), // started exactly on the boundary
		started(3, 10, "c", 25*time.Minute),
	}
	mid := t0.Add(20 * time.Minute)
	var total []map[string]any
	for _, w := range []Window{{Since: t0, From: t0, To: mid}, {Since: t0, From: mid, To: t0.Add(40 * time.Minute)}} {
		out := &bytes.Buffer{}
		r := &Reconciler{API: api, Repos: []string{"o/a"}, ScaleSetPrefix: "ci-", Emit: event.New(out, func() time.Time { return now }), Now: func() time.Time { return now }}
		r.Reconcile(context.Background(), w)
		total = append(total, events(t, out, "job_queue_time")...)
	}
	if len(total) != 3 {
		t.Fatalf("each job exactly once across both windows, got %d", len(total))
	}
}

func TestOnlyJobsOnTheReposPoolScaleSetsAreReported(t *testing.T) {
	r, api, out := setup("o/a")
	api.runs["o/a"] = []ghrest.Run{run(10, "push", "main")}
	with := func(id int64, labels ...string) ghrest.Job {
		j := started(id, 10, "j", 10*time.Second)
		j.Labels = labels
		return j
	}
	api.jobs[10] = []ghrest.Job{
		with(1, "ci-a-push"),                // shared pool's push scale set
		with(2, "ci-a-pr"),                  // shared pool's pr scale set
		with(3, "ubuntu-latest"),            // GitHub-hosted
		with(4, "self-hosted", "linux"),     // not the shared pool
		with(5, "ci-b-push"),                // another repo's scale set
		with(6, "a-push"),                   // a name without the prefix is not this pool
		with(7),                             // no label
		with(8, "ubuntu-latest", "ci-a-pr"), // mixed labels count as long as one is a pool label
	}

	r.Reconcile(context.Background(), Window{Since: t0})

	got := map[float64]bool{}
	for _, e := range events(t, out, "job_queue_time") {
		got[e["job_id"].(float64)] = true
	}
	want := map[float64]bool{1: true, 2: true, 8: true}
	if len(got) != len(want) {
		t.Fatalf("want jobs %v, got %v", want, got)
	}
	for id := range want {
		if !got[id] {
			t.Fatalf("want jobs %v, got %v", want, got)
		}
	}
}

func TestPoolNameFollowsRepoNameAndPrefix(t *testing.T) {
	r, api, out := setup("o/My_Repo.CI")
	r.ScaleSetPrefix = "pool-"
	api.runs["o/My_Repo.CI"] = []ghrest.Run{run(10, "pull_request", "x")}
	ok := started(1, 10, "j", time.Second)
	ok.Labels = []string{"pool-my-repo-ci-pr"}
	other := started(2, 10, "j", time.Second) // default label is ci-a-push
	api.jobs[10] = []ghrest.Job{ok, other}

	r.Reconcile(context.Background(), Window{Since: t0})

	ev := events(t, out, "job_queue_time")
	if len(ev) != 1 || ev[0]["job_id"] != float64(1) {
		t.Fatalf("got %v", ev)
	}
}

func TestCancelledBeforeStartOnHostedRunnerIsNotReported(t *testing.T) {
	r, api, out := setup("o/a")
	api.runs["o/a"] = []ghrest.Run{run(10, "pull_request", "x")}
	api.jobs[10] = []ghrest.Job{{ID: 7, RunID: 10, RunAttempt: 1, Status: "completed", Conclusion: "cancelled",
		Labels: []string{"ubuntu-latest"}, CreatedAt: t0, StartedAt: t0, CompletedAt: t0.Add(time.Minute)}}

	r.Reconcile(context.Background(), Window{Since: t0})

	requireOnlyCycle(t, out)
}
