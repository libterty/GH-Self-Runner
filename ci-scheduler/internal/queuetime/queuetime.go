// Package queuetime reconciles real CI jobs against the GitHub API and prints
// how long each one waited for a runner. It is the only source for the p95
// queue-time target. It only reads: every request it makes is a GET. Jobs that
// did not run on the repo's shared pool scale sets (GitHub-hosted runners,
// other labels) are excluded because their wait says nothing about the pool.
package queuetime

import (
	"context"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/event"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/ghrest"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/job"
)

// API is what the reconciler needs from GitHub; *ghrest.Client implements it.
type API interface {
	ListRunsSince(ctx context.Context, repo string, since time.Time) ([]ghrest.Run, error)
	ListJobs(ctx context.Context, repo string, runID int64) ([]ghrest.Job, error)
}

// Window says what one reconcile covers.
//
// Since is the cursor: runs created at or after it are listed. From, when set,
// and To, when set, limit which jobs are reported to those that started (or,
// for jobs cancelled before starting, finished) in [From, To). A one-shot
// process has no memory between runs, so consecutive windows that share a
// boundary are what keep two runs from reporting the same job twice, while
// Since stays far enough back to see jobs whose run was created long before
// the job began.
type Window struct {
	Since time.Time
	From  time.Time
	To    time.Time
}

type jobKey struct {
	repo       string
	runID      int64
	runAttempt int
	jobID      int64
}

// Reconciler prints job_queue_time, job_cancelled_before_start,
// reconcile_gap and reconcile_cycle events. Keep one across calls to keep its de-duplication.
type Reconciler struct {
	API   API
	Repos []string
	// ScaleSetPrefix is the listener's scaleSetPrefix. Only jobs whose labels
	// name the repo's push or pr scale set are reported.
	ScaleSetPrefix string
	Emit           *event.Emitter
	Now            func() time.Time

	seen map[jobKey]struct{}
}

// Reconcile processes every repo. A failing API call never stops the other
// repos; it prints one reconcile_gap for the repo instead, so the missing time
// is visible rather than looking like an empty queue.
//
// When the run ends with ctx still live it prints one reconcile_cycle with the
// number of repos and of repos that had a gap, which is the evidence that the
// CronJob ran to the end. A cancelled run prints none, so a run that was cut
// short never counts as a finished one.
func (r *Reconciler) Reconcile(ctx context.Context, w Window) {
	if r.seen == nil {
		r.seen = make(map[jobKey]struct{})
	}
	gaps := 0
	for _, repo := range r.Repos {
		if r.reconcileRepo(ctx, repo, w) {
			gaps++
		}
	}
	if ctx.Err() != nil {
		return
	}
	r.Emit.Emit("reconcile_cycle", map[string]any{"repos": len(r.Repos), "gaps": gaps})
}

func (r *Reconciler) gap(repo string, w Window) {
	from := w.From
	if from.IsZero() {
		from = w.Since
	}
	to := w.To
	if to.IsZero() {
		to = r.Now()
	}
	r.Emit.Emit("reconcile_gap", map[string]any{
		"repo": repo,
		"from": from.UTC().Format(time.RFC3339),
		"to":   to.UTC().Format(time.RFC3339),
	})
}

// reconcileRepo reports whether the repo had a gap (printed once per repo).
func (r *Reconciler) reconcileRepo(ctx context.Context, repo string, w Window) bool {
	runs, err := r.API.ListRunsSince(ctx, repo, w.Since)
	if err != nil {
		r.gap(repo, w)
		return true
	}
	gapReported := false
	poolLabels := map[string]bool{
		job.ScaleSetName(r.ScaleSetPrefix, repo, job.KindPush): true,
		job.ScaleSetName(r.ScaleSetPrefix, repo, job.KindPR):   true,
	}
	for _, run := range runs {
		jobs, err := r.API.ListJobs(ctx, repo, run.ID)
		if err != nil {
			if !gapReported {
				r.gap(repo, w)
				gapReported = true
			}
			continue
		}
		for _, j := range jobs {
			if !onPool(j, poolLabels) {
				continue
			}
			r.report(repo, run, j, w)
		}
	}
	return gapReported
}

// onPool reports whether the job asked for one of the repo's pool scale sets.
// The scale set name is the runs-on label, so a job that mixes it with
// ubuntu-latest still counts: it did wait for the pool.
func onPool(j ghrest.Job, poolLabels map[string]bool) bool {
	for _, l := range j.Labels {
		if poolLabels[l] {
			return true
		}
	}
	return false
}

func (r *Reconciler) report(repo string, run ghrest.Run, j ghrest.Job, w Window) {
	var (
		name string
		at   time.Time // the moment that decides whether it is in the window
	)
	switch {
	case didStart(j):
		name, at = "job_queue_time", j.StartedAt
	case j.Conclusion == "cancelled" && !j.CompletedAt.IsZero():
		name, at = "job_cancelled_before_start", j.CompletedAt
	default:
		return // still waiting, skipped, or not enough data yet
	}
	if (!w.From.IsZero() && at.Before(w.From)) || (!w.To.IsZero() && !at.Before(w.To)) {
		return
	}

	key := jobKey{repo: repo, runID: run.ID, runAttempt: j.RunAttempt, jobID: j.ID}
	if _, dup := r.seen[key]; dup {
		return
	}
	r.seen[key] = struct{}{}

	f := map[string]any{
		"repo": repo, "event_type": run.Event,
		"run_id": run.ID, "run_attempt": j.RunAttempt, "job_id": j.ID,
	}
	if name == "job_queue_time" {
		f["priority"] = int(job.PriorityOf(run.Event))
		f["queue_seconds"] = j.StartedAt.Sub(j.CreatedAt).Seconds()
	} else {
		// The API does not say why a job was cancelled (user, concurrency
		// group, or a failed needs), only that it was.
		f["reason"] = "cancelled"
	}
	r.Emit.Emit(name, f)
}

// didStart reports whether a runner took the job.
func didStart(j ghrest.Job) bool { return j.RunnerTook() }
