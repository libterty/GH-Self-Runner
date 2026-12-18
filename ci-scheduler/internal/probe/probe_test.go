package probe

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/event"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/ghrest"
)

var t0 = time.Date(2026, 12, 14, 0, 0, 0, 0, time.UTC)

// fakeAPI is a scriptable API. Unset hooks behave like an empty, healthy GitHub.
type fakeAPI struct {
	calls []string

	dispatch func(repo string, n int) error
	list     func(repo string) ([]ghrest.Run, error)
	get      func(repo string, id int64) (ghrest.Run, error)
	jobs     func(repo string, id int64) ([]ghrest.Job, error)
	cancel   func(repo string, id int64) error
	since    func(repo string, since time.Time) ([]ghrest.Run, error)
	del      func(repo string, id int64) error

	dispatched []string // "repo probe_id"
	cancelled  []string // "repo run_id"
	deleted    []string // "repo run_id"
}

func (f *fakeAPI) ListRunsSince(_ context.Context, repo string, since time.Time) ([]ghrest.Run, error) {
	f.calls = append(f.calls, "since "+repo)
	if f.since != nil {
		return f.since(repo, since)
	}
	return nil, nil
}

func (f *fakeAPI) DeleteRun(_ context.Context, repo string, id int64) error {
	f.calls = append(f.calls, "delete "+repo)
	f.deleted = append(f.deleted, fmt.Sprintf("%s %d", repo, id))
	if f.del != nil {
		return f.del(repo, id)
	}
	return nil
}

func (f *fakeAPI) Dispatch(_ context.Context, repo, file, ref string, in map[string]string) error {
	f.calls = append(f.calls, "dispatch "+repo)
	if file != ghrest.ProbeWorkflowFile {
		return errors.New("test: wrong workflow file")
	}
	f.dispatched = append(f.dispatched, repo+" "+in["probe_id"])
	if f.dispatch != nil {
		return f.dispatch(repo, len(f.dispatched))
	}
	return nil
}

func (f *fakeAPI) ListProbeRuns(_ context.Context, repo string) ([]ghrest.Run, error) {
	f.calls = append(f.calls, "list "+repo)
	if f.list != nil {
		return f.list(repo)
	}
	return nil, nil
}

func (f *fakeAPI) GetRun(_ context.Context, repo string, id int64) (ghrest.Run, error) {
	f.calls = append(f.calls, "get "+repo)
	if f.get != nil {
		return f.get(repo, id)
	}
	return ghrest.Run{}, errors.New("test: get not scripted")
}

func (f *fakeAPI) ListJobs(_ context.Context, repo string, id int64) ([]ghrest.Job, error) {
	f.calls = append(f.calls, "jobs "+repo)
	if f.jobs != nil {
		return f.jobs(repo, id)
	}
	return nil, nil
}

func (f *fakeAPI) CancelRun(_ context.Context, repo string, id int64) error {
	f.calls = append(f.calls, "cancel "+repo)
	f.cancelled = append(f.cancelled, fmt.Sprintf("%s %d", repo, id))
	if f.cancel != nil {
		return f.cancel(repo, id)
	}
	return nil
}

type harness struct {
	p     *Prober
	api   *fakeAPI
	out   *bytes.Buffer
	clock *time.Time
	ids   int
}

func newHarness(repos ...string) *harness {
	h := &harness{api: &fakeAPI{}, out: &bytes.Buffer{}}
	now := t0
	h.clock = &now
	var targets []Target
	for _, r := range repos {
		targets = append(targets, Target{Repo: r, Ref: "main"})
	}
	h.p = &Prober{
		API:          h.api,
		Emit:         event.New(h.out, func() time.Time { return *h.clock }),
		Targets:      targets,
		Timeout:      15 * time.Minute,
		PollInterval: time.Minute,
		Now:          func() time.Time { return *h.clock },
		Sleep: func(_ context.Context, d time.Duration) error {
			*h.clock = h.clock.Add(d)
			return nil
		},
		NewID: func() string { h.ids++; return fmt.Sprintf("id%d", h.ids) },
	}
	return h
}

func (h *harness) events(t *testing.T, name string) []map[string]any {
	t.Helper()
	var res []map[string]any
	for _, line := range strings.Split(strings.TrimSpace(h.out.String()), "\n") {
		if line == "" {
			continue
		}
		var m map[string]any
		if err := json.Unmarshal([]byte(line), &m); err != nil {
			t.Fatalf("bad line %q", line)
		}
		if m["event"] == name {
			res = append(res, m)
		}
	}
	return res
}

func (h *harness) sample(t *testing.T, i int) map[string]any {
	t.Helper()
	s := h.events(t, "probe_sample")
	if i >= len(s) {
		t.Fatalf("only %d samples; output:\n%s", len(s), h.out.String())
	}
	return s[i]
}

func probeRun(id int64, probeID string) ghrest.Run {
	return ghrest.Run{ID: id, DisplayTitle: "ci-probe " + probeID, Path: ".github/workflows/ci-probe.yml",
		Event: "workflow_dispatch", Status: "queued", CreatedAt: t0}
}

func startedJob(created, started time.Time) ghrest.Job {
	return ghrest.Job{ID: 1, Name: "probe", Status: "in_progress", RunnerName: "r", CreatedAt: created, StartedAt: started}
}

// scriptRun makes the run appear in listings and GetRun, and returns jobs per fn.
func (h *harness) scriptRun(id int64, probeID string, jobs func() []ghrest.Job) {
	h.api.list = func(string) ([]ghrest.Run, error) { return []ghrest.Run{probeRun(id, probeID)}, nil }
	h.api.get = func(string, int64) (ghrest.Run, error) { return probeRun(id, probeID), nil }
	h.api.jobs = func(string, int64) ([]ghrest.Job, error) { return jobs(), nil }
}

func TestSuccessRecordsQueueSecondsFromJobTimestamps(t *testing.T) {
	h := newHarness("o/a")
	h.scriptRun(42, "id1", func() []ghrest.Job { return []ghrest.Job{startedJob(t0, t0.Add(37*time.Second))} })

	h.p.Run(context.Background())

	s := h.sample(t, 0)
	if s["result"] != "success" || s["repo"] != "o/a" || s["probe_id"] != "id1" || s["queue_seconds"] != float64(37) || s["run_id"] != float64(42) {
		t.Fatalf("unexpected sample %v", s)
	}
	if len(h.api.cancelled) != 0 {
		t.Fatal("success must not cancel")
	}
	if h.api.dispatched[0] != "o/a id1" {
		t.Fatalf("dispatch carried %q", h.api.dispatched[0])
	}
}

func TestQueuedJobWhoseStartedAtEqualsCreatedAtIsNotStarted(t *testing.T) {
	// GitHub fills started_at on queued jobs; only status says it really began.
	h := newHarness("o/a")
	h.scriptRun(42, "id1", func() []ghrest.Job {
		j := startedJob(t0, t0)
		j.Status, j.RunnerName = "queued", ""
		return []ghrest.Job{j}
	})
	h.p.Run(context.Background())
	if h.sample(t, 0)["result"] != "timeout" {
		t.Fatalf("got %v", h.sample(t, 0))
	}
}

func TestSuccessAfterSeveralPollsWhenRunAppearsLate(t *testing.T) {
	h := newHarness("o/a")
	polls := 0
	h.api.list = func(string) ([]ghrest.Run, error) {
		polls++
		if polls < 3 {
			return []ghrest.Run{probeRun(1, "someone-else")}, nil
		}
		return []ghrest.Run{probeRun(1, "someone-else"), probeRun(42, "id1")}, nil
	}
	h.api.get = func(string, int64) (ghrest.Run, error) { return probeRun(42, "id1"), nil }
	h.api.jobs = func(string, int64) ([]ghrest.Job, error) {
		return []ghrest.Job{startedJob(t0, t0.Add(5*time.Second))}, nil
	}
	h.p.Run(context.Background())
	s := h.sample(t, 0)
	if s["result"] != "success" || s["run_id"] != float64(42) {
		t.Fatalf("got %v", s)
	}
}

func TestTimeoutRecordsSampleAndCancelsMatchedRun(t *testing.T) {
	h := newHarness("o/a")
	h.scriptRun(42, "id1", func() []ghrest.Job { return nil })

	h.p.Run(context.Background())

	s := h.sample(t, 0)
	if s["result"] != "timeout" || s["run_id"] != float64(42) {
		t.Fatalf("got %v", s)
	}
	if got := h.clock.Sub(t0); got != 15*time.Minute {
		t.Fatalf("gave up after %v, want exactly the timeout", got)
	}
	if len(h.api.cancelled) != 1 || h.api.cancelled[0] != "o/a 42" {
		t.Fatalf("cancelled %v", h.api.cancelled)
	}
}

func TestTimeoutWithoutAnyMatchingRunCancelsNothing(t *testing.T) {
	h := newHarness("o/a")
	h.api.list = func(string) ([]ghrest.Run, error) { return []ghrest.Run{probeRun(5, "other")}, nil }

	h.p.Run(context.Background())

	s := h.sample(t, 0)
	if s["result"] != "timeout" {
		t.Fatalf("got %v", s)
	}
	if _, has := s["run_id"]; has {
		t.Fatalf("no run was matched, run_id must be absent: %v", s)
	}
	if len(h.api.cancelled) != 0 {
		t.Fatal("must not cancel a run it never matched")
	}
}

func TestDispatchFailureIsASampleWithStatusAndNeverCancelsOrPolls(t *testing.T) {
	h := newHarness("o/a")
	h.api.dispatch = func(string, int) error { return &ghrest.APIError{Method: "POST", Path: "/x", Status: 403} }

	h.p.Run(context.Background())

	s := h.sample(t, 0)
	if s["result"] != "dispatch_failed" || s["http_status"] != float64(403) {
		t.Fatalf("got %v", s)
	}
	if len(h.api.cancelled) != 0 {
		t.Fatal("must not cancel")
	}
	// The sweep lists before the dispatch; nothing may be polled after it.
	after := h.api.calls[slices.Index(h.api.calls, "dispatch o/a")+1:]
	for _, c := range after {
		if strings.HasPrefix(c, "list") || strings.HasPrefix(c, "get") {
			t.Fatalf("must not poll after failed dispatch: %v", h.api.calls)
		}
	}
}

func TestDispatchTransportErrorHasNoHTTPStatus(t *testing.T) {
	h := newHarness("o/a")
	h.api.dispatch = func(string, int) error { return errors.New("connection refused") }
	h.p.Run(context.Background())
	s := h.sample(t, 0)
	if s["result"] != "dispatch_failed" {
		t.Fatalf("got %v", s)
	}
	if _, has := s["http_status"]; has {
		t.Fatalf("no HTTP status exists: %v", s)
	}
}

func TestPollServerErrorIsPollFailedWithoutCancel(t *testing.T) {
	h := newHarness("o/a")
	h.api.list = func(string) ([]ghrest.Run, error) {
		return nil, &ghrest.APIError{Method: "GET", Path: "/x", Status: 502}
	}
	h.p.Run(context.Background())
	s := h.sample(t, 0)
	if s["result"] != "poll_failed" || s["http_status"] != float64(502) {
		t.Fatalf("got %v", s)
	}
	if len(h.api.cancelled) != 0 {
		t.Fatal("must not cancel")
	}
}

func TestPollFailureAfterRunWasFoundKeepsRunID(t *testing.T) {
	h := newHarness("o/a")
	h.api.list = func(string) ([]ghrest.Run, error) { return []ghrest.Run{probeRun(42, "id1")}, nil }
	h.api.get = func(string, int64) (ghrest.Run, error) { return ghrest.Run{}, &ghrest.APIError{Status: 500} }
	h.p.Run(context.Background())
	s := h.sample(t, 0)
	if s["result"] != "poll_failed" || s["run_id"] != float64(42) {
		t.Fatalf("got %v", s)
	}
}

func TestMatchingTitleWithWrongPathOrEventIsIDMismatchAndNeverCancelled(t *testing.T) {
	cases := map[string]func(*ghrest.Run){
		"path":      func(r *ghrest.Run) { r.Path = ".github/workflows/release.yml" },
		"event":     func(r *ghrest.Run) { r.Event = "push" },
		"path-ref":  func(r *ghrest.Run) { r.Path = ".github/workflows/ci-probe.yml.evil" },
		"empty-evt": func(r *ghrest.Run) { r.Event = "" },
	}
	for name, mutate := range cases {
		t.Run(name, func(t *testing.T) {
			h := newHarness("o/a")
			run := probeRun(42, "id1")
			mutate(&run)
			h.api.list = func(string) ([]ghrest.Run, error) { return []ghrest.Run{run}, nil }
			h.p.Run(context.Background())
			s := h.sample(t, 0)
			if s["result"] != "id_mismatch" {
				t.Fatalf("got %v", s)
			}
			if len(h.api.cancelled) != 0 {
				t.Fatal("must never cancel a mismatched run")
			}
		})
	}
}

func TestRunWhoseTitleChangesBetweenPollsIsIDMismatch(t *testing.T) {
	h := newHarness("o/a")
	h.api.list = func(string) ([]ghrest.Run, error) { return []ghrest.Run{probeRun(42, "id1")}, nil }
	h.api.get = func(string, int64) (ghrest.Run, error) { return probeRun(42, "different"), nil }
	h.p.Run(context.Background())
	if h.sample(t, 0)["result"] != "id_mismatch" || len(h.api.cancelled) != 0 {
		t.Fatalf("got %v cancelled=%v", h.sample(t, 0), h.api.cancelled)
	}
}

func TestPathWithRefSuffixIsStillTheProbeWorkflow(t *testing.T) {
	run := probeRun(1, "id1")
	run.Path = ".github/workflows/ci-probe.yml@refs/heads/main"
	if !owned(run, "id1") {
		t.Fatal("a @ref suffix on the path must be tolerated")
	}
}

func TestCancelIfOwnedRefusesMismatchedRunsWithoutSendingCancel(t *testing.T) {
	good := probeRun(1, "id1")
	wrongTitle := good
	wrongTitle.DisplayTitle = "ci-probe other"
	wrongTitle2 := good
	wrongTitle2.DisplayTitle = "Release v1.0"
	wrongPath := good
	wrongPath.Path = ".github/workflows/ci.yml"
	wrongEvent := good
	wrongEvent.Event = "schedule"

	for name, run := range map[string]ghrest.Run{"title": wrongTitle, "release-title": wrongTitle2, "path": wrongPath, "event": wrongEvent} {
		h := newHarness("o/a")
		err := h.p.cancelIfOwned(context.Background(), "o/a", "id1", run)
		if !errors.Is(err, errNotOwned) {
			t.Errorf("%s: got %v", name, err)
		}
		if len(h.api.cancelled) != 0 {
			t.Errorf("%s: cancel request was sent", name)
		}
	}
	h := newHarness("o/a")
	if err := h.p.cancelIfOwned(context.Background(), "o/a", "id1", good); err != nil || len(h.api.cancelled) != 1 {
		t.Fatalf("owned run must be cancelled: %v %v", err, h.api.cancelled)
	}
}

func TestCancelFailureIsReportedAndTheSampleStaysATimeout(t *testing.T) {
	h := newHarness("o/a")
	h.scriptRun(42, "id1", func() []ghrest.Job { return nil })
	h.api.cancel = func(string, int64) error { return &ghrest.APIError{Status: 500} }

	h.p.Run(context.Background())

	ev := h.events(t, "probe_cancel_failed")
	if len(ev) != 1 || ev[0]["repo"] != "o/a" || ev[0]["run_id"] != float64(42) || ev[0]["http_status"] != float64(500) {
		t.Fatalf("cancel_failed events: %v", ev)
	}
	if h.sample(t, 0)["result"] != "timeout" {
		t.Fatal("the sample is still a timeout")
	}
}

// staleRun is a probe run a previous round left queued, old enough that no
// running round can still own it.
func staleRun(id int64, probeID string) ghrest.Run {
	r := probeRun(id, probeID)
	r.CreatedAt = t0.Add(-time.Hour)
	return r
}

func (h *harness) listRuns(runs ...ghrest.Run) {
	h.api.list = func(string) ([]ghrest.Run, error) { return runs, nil }
}

func TestSweepCancelsAnUnfinishedProbeRunFromAnEarlierProcessBeforeDispatching(t *testing.T) {
	h := newHarness("o/a")
	h.listRuns(staleRun(7, "probe-aaaa"))
	h.api.dispatch = func(string, int) error { return &ghrest.APIError{Status: 403} }

	h.p.Run(context.Background()) // a brand new Prober: no memory of probe-aaaa

	if len(h.api.cancelled) != 1 || h.api.cancelled[0] != "o/a 7" {
		t.Fatalf("cancelled: %v", h.api.cancelled)
	}
	if idx := slices.Index(h.api.calls, "cancel o/a"); idx < 0 || idx > slices.Index(h.api.calls, "dispatch o/a") {
		t.Fatalf("sweep must run before the dispatch: %v", h.api.calls)
	}
	ev := h.events(t, "probe_stale_cancelled")
	if len(ev) != 1 || ev[0]["repo"] != "o/a" || ev[0]["run_id"] != float64(7) {
		t.Fatalf("probe_stale_cancelled events: %v", ev)
	}
}

func TestSweepNeverCancelsRunsThatAreNotStaleProbeRuns(t *testing.T) {
	inProgress := staleRun(2, "probe-b")
	inProgress.Status = "in_progress"
	completed := staleRun(3, "probe-c")
	completed.Status = "completed"
	otherWorkflow := staleRun(4, "probe-d")
	otherWorkflow.Path = ".github/workflows/ci.yml"
	otherEvent := staleRun(5, "probe-e")
	otherEvent.Event = "push"
	handTyped := staleRun(6, "manual-test") // title does not carry a generated probe ID
	young := probeRun(8, "probe-f")
	young.CreatedAt = t0.Add(-14 * time.Minute) // inside Timeout: a running round may own it

	h := newHarness("o/a")
	h.listRuns(inProgress, completed, otherWorkflow, otherEvent, handTyped, young)
	h.api.dispatch = func(string, int) error { return &ghrest.APIError{Status: 403} }

	h.p.Run(context.Background())

	if len(h.api.cancelled) != 0 {
		t.Fatalf("cancelled runs that are not stale probe runs: %v", h.api.cancelled)
	}
}

func TestSweepAcceptsPathWithRefSuffixAndAnyUnfinishedStatus(t *testing.T) {
	h := newHarness("o/a")
	a, b := staleRun(1, "probe-a"), staleRun(2, "probe-b")
	a.Path += "@refs/heads/main"
	b.Status = "waiting"
	h.listRuns(a, b)
	h.api.dispatch = func(string, int) error { return &ghrest.APIError{Status: 403} }

	h.p.Run(context.Background())

	if len(h.api.cancelled) != 2 {
		t.Fatalf("cancelled: %v", h.api.cancelled)
	}
}

func TestSweepCoversEveryTargetEvenWhenARepoIsCovered(t *testing.T) {
	h := newHarness("o/a", "o/b")
	h.p.SkipWindow = 10 * time.Minute
	h.listRuns(staleRun(7, "probe-aaaa"))
	h.api.dispatch = func(string, int) error { return &ghrest.APIError{Status: 403} }

	h.p.Run(context.Background())

	if !slices.Equal(h.api.cancelled, []string{"o/a 7", "o/b 7"}) {
		t.Fatalf("cancelled: %v", h.api.cancelled)
	}
}

func TestSweepCancelFailureIsReportedAndDoesNotChangeTheRound(t *testing.T) {
	h := newHarness("o/a")
	h.listRuns(staleRun(7, "probe-aaaa"))
	h.api.cancel = func(string, int64) error { return &ghrest.APIError{Status: 500} }
	h.api.dispatch = func(string, int) error { return &ghrest.APIError{Status: 403} }

	h.p.Run(context.Background())

	ev := h.events(t, "probe_cancel_failed")
	if len(ev) != 1 || ev[0]["run_id"] != float64(7) || ev[0]["http_status"] != float64(500) {
		t.Fatalf("cancel_failed events: %v", ev)
	}
	if len(h.events(t, "probe_stale_cancelled")) != 0 {
		t.Fatal("a failed cancel must not be reported as cancelled")
	}
	if h.sample(t, 0)["result"] != "dispatch_failed" || len(h.events(t, "probe_cycle")) != 1 {
		t.Fatalf("the round must carry on: %s", h.out.String())
	}
}

func TestSweepListFailureIsReportedAndTheRoundCarriesOn(t *testing.T) {
	h := newHarness("o/a")
	h.api.list = func(string) ([]ghrest.Run, error) { return nil, &ghrest.APIError{Status: 502} }

	h.p.Run(context.Background())

	ev := h.events(t, "probe_stale_sweep_failed")
	if len(ev) != 1 || ev[0]["repo"] != "o/a" || ev[0]["http_status"] != float64(502) {
		t.Fatalf("probe_stale_sweep_failed events: %v", ev)
	}
	if len(h.api.dispatched) != 1 {
		t.Fatal("a failed sweep must not stop the probe")
	}
}

func TestCancelFailedInOneProcessIsRetriedByTheNextProcess(t *testing.T) {
	// Round 1 times out and its cancel fails; the process then exits.
	h1 := newHarness("o/a")
	h1.p.NewID = func() string { return "probe-1" }
	h1.scriptRun(42, "probe-1", func() []ghrest.Job { return nil })
	h1.api.cancel = func(string, int64) error { return &ghrest.APIError{Status: 500} }
	h1.p.Run(context.Background())
	if len(h1.events(t, "probe_cancel_failed")) != 1 {
		t.Fatal("round 1 must report the failed cancel")
	}

	// Round 2 is a new Prober, as in the CronJob; the run is old by then.
	h2 := newHarness("o/a")
	h2.listRuns(staleRun(42, "probe-1"))
	h2.api.dispatch = func(string, int) error { return &ghrest.APIError{Status: 403} }
	h2.p.Run(context.Background())
	if len(h2.api.cancelled) != 1 || h2.api.cancelled[0] != "o/a 42" {
		t.Fatalf("round 2 cancelled: %v", h2.api.cancelled)
	}
}

func TestSweepStaysQuietWhenTheRoundIsCancelled(t *testing.T) {
	h := newHarness("o/a")
	h.api.list = func(string) ([]ghrest.Run, error) { return nil, context.Canceled }
	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	h.p.Run(ctx)

	if len(h.events(t, "probe_stale_sweep_failed")) != 0 {
		t.Fatal("a cancelled round is not a sweep failure")
	}
}

func TestEveryRepoGetsExactlyOneSampleInOrderAndCycleCountsFailures(t *testing.T) {
	h := newHarness("o/a", "o/b", "o/c")
	h.api.dispatch = func(repo string, n int) error {
		if repo == "o/b" {
			return &ghrest.APIError{Status: 403}
		}
		return nil
	}
	h.api.list = func(repo string) ([]ghrest.Run, error) {
		id := map[string]string{"o/a": "id1", "o/c": "id3"}[repo]
		return []ghrest.Run{probeRun(1, id)}, nil
	}
	h.api.get = func(repo string, _ int64) (ghrest.Run, error) {
		return probeRun(1, map[string]string{"o/a": "id1", "o/c": "id3"}[repo]), nil
	}
	h.api.jobs = func(repo string, _ int64) ([]ghrest.Job, error) {
		return []ghrest.Job{startedJob(t0, t0.Add(time.Second))}, nil
	}

	h.p.Run(context.Background())

	samples := h.events(t, "probe_sample")
	if len(samples) != 3 {
		t.Fatalf("want 3 samples, got %d", len(samples))
	}
	wantRepos := []string{"o/a", "o/b", "o/c"}
	wantRes := []string{"success", "dispatch_failed", "success"}
	ids := map[any]bool{}
	for i, s := range samples {
		if s["repo"] != wantRepos[i] || s["result"] != wantRes[i] {
			t.Errorf("sample %d: %v", i, s)
		}
		ids[s["probe_id"]] = true
	}
	if len(ids) != 3 {
		t.Errorf("probe IDs must be unique: %v", ids)
	}
	cycle := h.events(t, "probe_cycle")
	if len(cycle) != 1 || cycle[0]["repos"] != float64(3) || cycle[0]["samples"] != float64(3) || cycle[0]["failed"] != float64(1) {
		t.Fatalf("cycle %v", cycle)
	}
}

func TestEmptyTargetListStillPrintsCycle(t *testing.T) {
	h := newHarness()
	h.p.Run(context.Background())
	c := h.events(t, "probe_cycle")
	if len(c) != 1 || c[0]["repos"] != float64(0) || c[0]["samples"] != float64(0) || c[0]["failed"] != float64(0) {
		t.Fatalf("cycle %v", c)
	}
}

func TestCancelledContextStillYieldsOneSamplePerRepo(t *testing.T) {
	h := newHarness("o/a", "o/b")
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	h.api.dispatch = func(string, int) error { return ctx.Err() }
	h.p.Run(ctx)
	c := h.events(t, "probe_cycle")
	if c[0]["samples"] != float64(2) || c[0]["failed"] != float64(2) {
		t.Fatalf("cycle %v", c)
	}
}

func TestDefaultNewIDIsUniqueAndSafeForATitle(t *testing.T) {
	seen := map[string]bool{}
	for i := 0; i < 1000; i++ {
		id := newProbeID()
		if seen[id] || len(id) < 16 || strings.ContainsAny(id, " \n\"$`") {
			t.Fatalf("bad id %q", id)
		}
		seen[id] = true
	}
}

func TestParseTargets(t *testing.T) {
	got, err := ParseTargets(" o/a , o/b@dev ,", "main")
	if err != nil || len(got) != 2 || got[0] != (Target{"o/a", "main"}) || got[1] != (Target{"o/b", "dev"}) {
		t.Fatalf("got %v %v", got, err)
	}
	for _, bad := range []string{"", " , ", "o", "o/a/b", "../x", "o/a@", "o/a@x y"} {
		if _, err := ParseTargets(bad, "main"); err == nil {
			t.Errorf("%q: want error", bad)
		}
	}
}

func TestCompletedJobThatNeverGotARunnerIsNotASuccess(t *testing.T) {
	h := newHarness("o/a")
	h.scriptRun(42, "id1", func() []ghrest.Job {
		j := startedJob(t0, t0.Add(time.Second))
		j.Status, j.Conclusion, j.RunnerName, j.RunnerID = "completed", "cancelled", "", 0
		return []ghrest.Job{j}
	})
	h.p.Run(context.Background())
	if h.sample(t, 0)["result"] != "timeout" {
		t.Fatalf("got %v", h.sample(t, 0))
	}
}
