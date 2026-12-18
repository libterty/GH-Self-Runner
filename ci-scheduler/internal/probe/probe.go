// Package probe measures whether the CI runners can pick up a job right now.
// One round goes through every configured repo, one after the other, and
// prints exactly one probe_sample per repo: a probe that never started must
// show up as a failure, not vanish from the numbers. A repo where a real job
// started on the shared pool within SkipWindow is not probed: that job already
// went the whole way, so the sample is "covered". Otherwise a tiny workflow is
// dispatched, and once it succeeded its run is deleted so the Actions list is
// not flooded with probes.
//
// See docs/spec/ci-runner.md, "量排隊時間與 runner 能不能接 job".
//
// The PAT behind this program can trigger, cancel and delete any workflow run
// in the repos, so the limits live here: only the probe workflow is
// dispatched, and only a run whose title, workflow path and event all match
// the probe ID we generated is ever cancelled or deleted.
package probe

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/event"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/ghrest"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/job"
)

const (
	// deleteWait is how long a successful probe run may take to finish
	// before it is left on GitHub instead of deleted.
	deleteWait     = time.Minute
	deletePollStep = 10 * time.Second
	// maxSkipCheckRuns caps how many recently updated runs a repo's skip
	// check lists jobs for, newest first; past it the repo is probed as usual
	// so a busy repo on GitHub-hosted runners cannot eat the rate limit.
	maxSkipCheckRuns = 20
)

// Sample results, as printed in probe_sample.result.
const (
	ResultSuccess        = "success"
	ResultTimeout        = "timeout"
	ResultDispatchFailed = "dispatch_failed"
	ResultPollFailed     = "poll_failed"
	ResultIDMismatch     = "id_mismatch"
	// ResultCovered means no probe was sent: a real job started on the shared
	// pool within SkipWindow. It counts as healthy.
	ResultCovered = "covered"
)

const (
	titlePrefix   = "ci-probe "
	probeJobName  = "probe"
	eventDispatch = "workflow_dispatch"
)

var errNotOwned = errors.New("probe: run does not match the probe ID, workflow path and event")

// API is what a round needs from GitHub; *ghrest.Client implements it.
type API interface {
	Dispatch(ctx context.Context, repo, workflowFile, ref string, inputs map[string]string) error
	ListProbeRuns(ctx context.Context, repo string) ([]ghrest.Run, error)
	GetRun(ctx context.Context, repo string, id int64) (ghrest.Run, error)
	ListJobs(ctx context.Context, repo string, runID int64) ([]ghrest.Job, error)
	CancelRun(ctx context.Context, repo string, id int64) error
	ListRunsSince(ctx context.Context, repo string, since time.Time) ([]ghrest.Run, error)
	DeleteRun(ctx context.Context, repo string, id int64) error
}

// Target is a repo to probe and the ref whose copy of ci-probe.yml is run.
type Target struct {
	Repo string // owner/name
	Ref  string
}

var (
	repoRE = regexp.MustCompile(`^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$`)
	refRE  = regexp.MustCompile(`^[A-Za-z0-9_./-]+$`)
)

// ParseTargets parses "owner/repo[@ref],..." and applies defaultRef to entries
// without a ref. Blank entries are skipped; an empty result is an error.
func ParseTargets(s, defaultRef string) ([]Target, error) {
	var out []Target
	for _, part := range strings.Split(s, ",") {
		part = strings.TrimSpace(part)
		if part == "" {
			continue
		}
		repo, ref, hasRef := strings.Cut(part, "@")
		if !repoRE.MatchString(repo) || strings.Contains(repo, "..") {
			return nil, fmt.Errorf("invalid repo %q, want owner/name", repo)
		}
		if !hasRef {
			ref = defaultRef
		}
		if !refRE.MatchString(ref) || strings.Contains(ref, "..") {
			return nil, fmt.Errorf("invalid ref %q for %s", ref, repo)
		}
		out = append(out, Target{Repo: repo, Ref: ref})
	}
	if len(out) == 0 {
		return nil, errors.New("no repos configured")
	}
	return out, nil
}

type pendingCancel struct {
	repo    string
	probeID string
	runID   int64
}

// Prober runs probe rounds. Keep one Prober across rounds so cancels that
// failed can be retried; it is not safe for concurrent use.
type Prober struct {
	API          API
	Emit         *event.Emitter
	Targets      []Target
	Timeout      time.Duration
	PollInterval time.Duration
	Now          func() time.Time
	Sleep        func(ctx context.Context, d time.Duration) error
	NewID        func() string // nil: random
	// SkipWindow: a repo where a real job started on the shared pool this
	// recently is covered and not probed. 0 probes every repo every round.
	SkipWindow time.Duration
	// Lookback is how far back runs are listed to find those jobs; a job can
	// start long after its run was created. 0 means SkipWindow.
	Lookback time.Duration
	// ScaleSetPrefix is the listener's scaleSetPrefix; job labels are matched
	// against the scale set names it gives.
	ScaleSetPrefix string
	// DeleteSucceeded deletes a probe run once it succeeded.
	DeleteSucceeded bool

	pending []pendingCancel
}

type sample struct {
	result string
	runID  int64
	jobID  int64 // covered: the real job
	status int
	queue  time.Duration
}

// Run retries cancels left over from earlier rounds, then probes every target
// in order and prints probe_cycle. samples always equals repos.
func (p *Prober) Run(ctx context.Context) {
	p.retryPending(ctx)

	failed := 0
	for _, t := range p.Targets {
		probeID := p.newID()
		s, covered := p.coveredBy(ctx, t.Repo)
		if !covered {
			s = p.probeOne(ctx, t, probeID)
		}
		if s.result != ResultSuccess && s.result != ResultCovered {
			failed++
		}
		p.emitSample(t.Repo, probeID, s)
		if s.result == ResultSuccess && p.DeleteSucceeded {
			p.deleteRun(ctx, t.Repo, probeID, s.runID)
		}
	}
	p.Emit.Emit("probe_cycle", map[string]any{
		"repos": len(p.Targets), "samples": len(p.Targets), "failed": failed,
	})
}

func (p *Prober) newID() string {
	if p.NewID != nil {
		return p.NewID()
	}
	return newProbeID()
}

func newProbeID() string {
	var b [12]byte
	if _, err := rand.Read(b[:]); err != nil {
		// crypto/rand does not fail on supported platforms; a predictable ID
		// would still be unique enough via the clock, but fail loudly instead.
		panic("probe: no randomness: " + err.Error())
	}
	return "probe-" + hex.EncodeToString(b[:])
}

func (p *Prober) emitSample(repo, probeID string, s sample) {
	f := map[string]any{"repo": repo, "probe_id": probeID, "result": s.result}
	if s.result == ResultSuccess {
		f["queue_seconds"] = s.queue.Seconds()
	}
	if s.status != 0 {
		f["http_status"] = s.status
	}
	if s.runID != 0 {
		f["run_id"] = s.runID
	}
	if s.jobID != 0 {
		f["job_id"] = s.jobID
	}
	p.Emit.Emit("probe_sample", f)
}

// coveredBy looks for a real job that started on repo's scale sets within
// SkipWindow. When the history cannot be read the repo is probed as usual:
// an unreadable history never hides a broken pool.
func (p *Prober) coveredBy(ctx context.Context, repo string) (sample, bool) {
	if p.SkipWindow <= 0 {
		return sample{}, false
	}
	now := p.Now()
	from := now.Add(-p.SkipWindow)
	lookback := max(p.Lookback, p.SkipWindow)
	runs, err := p.API.ListRunsSince(ctx, repo, now.Add(-lookback))
	if err != nil {
		p.skipCheckFailed(ctx, repo, err, "")
		return sample{}, false
	}
	// Newest first, so a covering job is usually found in the first call.
	slices.SortFunc(runs, func(a, b ghrest.Run) int { return b.UpdatedAt.Compare(a.UpdatedAt) })
	checked := 0
	labels := map[string]bool{
		job.ScaleSetName(p.ScaleSetPrefix, repo, job.KindPush): true,
		job.ScaleSetName(p.ScaleSetPrefix, repo, job.KindPR):   true,
	}
	for _, run := range runs {
		// A job starting moves the run's updated_at, so older runs cannot
		// hold a job that started in the window.
		if run.IsProbe() || run.UpdatedAt.Before(from) {
			continue
		}
		if checked == maxSkipCheckRuns {
			p.skipCheckFailed(ctx, repo, nil, "too_many_runs")
			return sample{}, false
		}
		checked++
		jobs, err := p.API.ListJobs(ctx, repo, run.ID)
		if err != nil {
			p.skipCheckFailed(ctx, repo, err, "")
			return sample{}, false
		}
		for _, j := range jobs {
			if j.RunnerTook() && !j.StartedAt.Before(from) && onPool(j, labels) {
				return sample{result: ResultCovered, runID: run.ID, jobID: j.ID}, true
			}
		}
	}
	return sample{}, false
}

// skipCheckFailed reports why the repo is probed although it may have been
// covered. A cancelled round is not a failure of the check and stays quiet.
func (p *Prober) skipCheckFailed(ctx context.Context, repo string, err error, reason string) {
	if ctx.Err() != nil {
		return
	}
	f := map[string]any{"repo": repo}
	if st := statusOf(err); st != 0 {
		f["http_status"] = st
	}
	if reason != "" {
		f["reason"] = reason
	}
	p.Emit.Emit("probe_skip_check_failed", f)
}

func onPool(j ghrest.Job, scaleSets map[string]bool) bool {
	for _, l := range j.Labels {
		if scaleSets[l] {
			return true
		}
	}
	return false
}

// deleteRun removes a successful probe run once it finished. It re-reads the
// run and deletes nothing that does not match probeID; any problem is only
// reported, the sample is already printed and stays a success.
func (p *Prober) deleteRun(ctx context.Context, repo, probeID string, runID int64) {
	failed := func(f map[string]any) {
		f["repo"], f["run_id"] = repo, runID
		p.Emit.Emit("probe_delete_failed", f)
	}
	failedWith := func(err error) {
		f := map[string]any{}
		if st := statusOf(err); st != 0 {
			f["http_status"] = st
		}
		failed(f)
	}
	deadline := p.Now().Add(deleteWait)
	for {
		run, err := p.API.GetRun(ctx, repo, runID)
		if err != nil {
			failedWith(err)
			return
		}
		if !owned(run, probeID) {
			failed(map[string]any{"reason": "not_owned"})
			return
		}
		if run.Status == "completed" {
			// success only says a runner took the job; a run that then
			// failed keeps its log on GitHub.
			if run.Conclusion != "success" {
				failed(map[string]any{"reason": "not_success"})
				return
			}
			break
		}
		remaining := deadline.Sub(p.Now())
		if remaining <= 0 {
			failed(map[string]any{"reason": "not_completed"})
			return
		}
		if err := p.Sleep(ctx, min(deletePollStep, remaining)); err != nil {
			failed(map[string]any{"reason": "not_completed"})
			return
		}
	}
	if err := p.API.DeleteRun(ctx, repo, runID); err != nil {
		failedWith(err)
		return
	}
	p.Emit.Emit("probe_run_deleted", map[string]any{"repo": repo, "run_id": runID})
}

func statusOf(err error) int {
	var ae *ghrest.APIError
	if errors.As(err, &ae) {
		return ae.Status
	}
	return 0
}

func (p *Prober) probeOne(ctx context.Context, t Target, probeID string) sample {
	if err := p.API.Dispatch(ctx, t.Repo, ghrest.ProbeWorkflowFile, t.Ref, map[string]string{"probe_id": probeID}); err != nil {
		return sample{result: ResultDispatchFailed, status: statusOf(err)}
	}
	deadline := p.Now().Add(p.Timeout)

	var run ghrest.Run // zero until matched
	for {
		remaining := deadline.Sub(p.Now())
		if remaining <= 0 {
			return p.timedOut(ctx, t.Repo, probeID, run)
		}
		if err := p.Sleep(ctx, min(p.PollInterval, remaining)); err != nil {
			return sample{result: ResultPollFailed, runID: run.ID}
		}

		if run.ID == 0 {
			runs, err := p.API.ListProbeRuns(ctx, t.Repo)
			if err != nil {
				return sample{result: ResultPollFailed, status: statusOf(err)}
			}
			found, ok := findByTitle(runs, probeID)
			if !ok {
				continue
			}
			if !owned(found, probeID) {
				return sample{result: ResultIDMismatch, runID: found.ID}
			}
			run = found
		} else {
			cur, err := p.API.GetRun(ctx, t.Repo, run.ID)
			if err != nil {
				return sample{result: ResultPollFailed, runID: run.ID, status: statusOf(err)}
			}
			if !owned(cur, probeID) {
				return sample{result: ResultIDMismatch, runID: run.ID}
			}
			run = cur
		}

		jobs, err := p.API.ListJobs(ctx, t.Repo, run.ID)
		if err != nil {
			return sample{result: ResultPollFailed, runID: run.ID, status: statusOf(err)}
		}
		if j, ok := startedProbeJob(jobs); ok {
			return sample{result: ResultSuccess, runID: run.ID, queue: j.StartedAt.Sub(j.CreatedAt)}
		}
	}
}

// timedOut cancels the run if one was matched, after the sample is decided.
// The cancel outcome never changes the sample: it is a timeout either way.
func (p *Prober) timedOut(ctx context.Context, repo, probeID string, run ghrest.Run) sample {
	s := sample{result: ResultTimeout, runID: run.ID}
	if run.ID != 0 {
		p.cancelAndTrack(ctx, repo, probeID, run)
	}
	return s
}

func (p *Prober) cancelAndTrack(ctx context.Context, repo, probeID string, run ghrest.Run) {
	err := p.cancelIfOwned(ctx, repo, probeID, run)
	if err == nil {
		return
	}
	if !errors.Is(err, errNotOwned) {
		p.Emit.Emit("probe_cancel_failed", cancelFailedFields(repo, run.ID, err))
		p.pending = append(p.pending, pendingCancel{repo: repo, probeID: probeID, runID: run.ID})
	}
}

func cancelFailedFields(repo string, runID int64, err error) map[string]any {
	f := map[string]any{"repo": repo, "run_id": runID}
	if st := statusOf(err); st != 0 {
		f["http_status"] = st
	}
	return f
}

// cancelIfOwned is the only place a cancel request is built. It refuses
// anything that is not the probe run we dispatched, before any request.
func (p *Prober) cancelIfOwned(ctx context.Context, repo, probeID string, run ghrest.Run) error {
	if !owned(run, probeID) {
		return errNotOwned
	}
	return p.API.CancelRun(ctx, repo, run.ID)
}

// retryPending retries cancels that failed earlier. Each is re-verified first:
// a run that no longer matches its probe ID is dropped, never cancelled.
func (p *Prober) retryPending(ctx context.Context) {
	still := p.pending[:0:0]
	for _, pc := range p.pending {
		run, err := p.API.GetRun(ctx, pc.repo, pc.runID)
		if err != nil {
			if statusOf(err) == 404 {
				continue
			}
			p.Emit.Emit("probe_cancel_failed", cancelFailedFields(pc.repo, pc.runID, err))
			still = append(still, pc)
			continue
		}
		if run.Status == "completed" || !owned(run, pc.probeID) {
			continue
		}
		if err := p.cancelIfOwned(ctx, pc.repo, pc.probeID, run); err != nil {
			p.Emit.Emit("probe_cancel_failed", cancelFailedFields(pc.repo, pc.runID, err))
			still = append(still, pc)
		}
	}
	p.pending = still
}

func findByTitle(runs []ghrest.Run, probeID string) (ghrest.Run, bool) {
	want := titlePrefix + probeID
	for _, r := range runs {
		if r.DisplayTitle == want {
			return r, true
		}
	}
	return ghrest.Run{}, false
}

// owned reports whether run is the probe run for probeID: title, workflow path
// and event must all match. GitHub may append "@ref" to the path.
func owned(run ghrest.Run, probeID string) bool {
	path, _, _ := strings.Cut(run.Path, "@")
	return run.DisplayTitle == titlePrefix+probeID &&
		path == ghrest.ProbeWorkflowPath &&
		run.Event == eventDispatch
}

// startedProbeJob finds the probe job once a runner actually took it. GitHub
// fills started_at on queued jobs, so the status has to say it began.
func startedProbeJob(jobs []ghrest.Job) (ghrest.Job, bool) {
	for _, j := range jobs {
		if j.Name != probeJobName || j.StartedAt.IsZero() || j.CreatedAt.IsZero() {
			continue
		}
		if j.RunnerID == 0 && j.RunnerName == "" {
			continue // cancelled or skipped before any runner took it
		}
		if j.Status == "in_progress" || j.Status == "completed" {
			return j, true
		}
	}
	return ghrest.Job{}, false
}
