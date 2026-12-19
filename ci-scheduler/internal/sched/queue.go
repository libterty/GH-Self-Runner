// Package sched decides which queued job gets the next free slot. It does no
// I/O: callers feed it jobs and the current time, and tell it when a slot was
// really granted.
package sched

import (
	"sync"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/job"
)

// DefaultMaxWait is how long a pull request job may wait before it jumps ahead
// of higher priority work. Provisional until the owner decides it
// (docs/spec/ci-runner.md#who-decides-which-job-runs-first).
const DefaultMaxWait = 15 * time.Minute

// Key identifies one runner request. It is comparable, so it can be a map key.
type Key struct {
	Repo            string
	ScaleSetID      int
	RunnerRequestID int64
}

// Job is one queued runner request.
type Job struct {
	Key      Key
	Repo     string
	Priority job.Priority
	QueuedAt time.Time
}

// Queue holds waiting jobs and picks the next one. It is safe for concurrent
// use.
type Queue struct {
	maxWait time.Duration

	mu   sync.Mutex
	jobs map[Key]Job
	// last is the repo that most recently got a slot, per priority class. The
	// next pick in that class is the first repo after it in name order.
	last map[job.Priority]string
}

// NewQueue returns an empty queue. maxWait is the aging threshold for pull
// request jobs.
func NewQueue(maxWait time.Duration) *Queue {
	return &Queue{
		maxWait: maxWait,
		jobs:    make(map[Key]Job),
		last:    make(map[job.Priority]string),
	}
}

// Add queues a job. Adding a key that is already queued changes nothing, so
// the first QueuedAt is kept when the same request is seen again.
func (q *Queue) Add(j Job) {
	q.mu.Lock()
	defer q.mu.Unlock()
	if _, ok := q.jobs[j.Key]; ok {
		return
	}
	q.jobs[j.Key] = j
}

// Remove drops a job that is no longer waiting (for example it was cancelled).
// It does not count as a grant, so the round-robin cursor stays put.
func (q *Queue) Remove(k Key) {
	q.mu.Lock()
	defer q.mu.Unlock()
	delete(q.jobs, k)
}

// Len returns the number of queued jobs.
func (q *Queue) Len() int {
	q.mu.Lock()
	defer q.mu.Unlock()
	return len(q.jobs)
}

// Commit records that the job really got a slot: it removes the job and moves
// the round-robin cursor of its priority class. Unknown keys are ignored.
func (q *Queue) Commit(k Key) {
	q.mu.Lock()
	defer q.mu.Unlock()
	j, ok := q.jobs[k]
	if !ok {
		return
	}
	delete(q.jobs, k)
	q.last[j.Priority] = j.Repo
}

// Pick returns the job that should get the next slot, without removing it or
// moving the cursor. Call Commit once the slot is really granted.
func (q *Queue) Pick(now time.Time) (Job, bool) {
	return q.PickAllowed(now, nil)
}

// PickAllowed is Pick limited to the repos allowed reports true for; nil
// allows every repo. A repo that is not allowed is left out before any other
// rule, so even its pull requests past maxWait wait
// (docs/spec/ci-runner.md#who-decides-which-job-runs-first).
func (q *Queue) PickAllowed(now time.Time, allowed func(repo string) bool) (Job, bool) {
	q.mu.Lock()
	defer q.mu.Unlock()
	candidates := make([]Job, 0, len(q.jobs))
	for _, j := range q.jobs {
		if allowed == nil || allowed(j.Repo) {
			candidates = append(candidates, j)
		}
	}
	if len(candidates) == 0 {
		return Job{}, false
	}

	// Rule 1: a pull request that waited long enough goes first, longest wait
	// first.
	var aged Job
	haveAged := false
	for _, j := range candidates {
		if j.Priority != job.PriorityPullRequest || now.Sub(j.QueuedAt) < q.maxWait {
			continue
		}
		if !haveAged || before(j, aged) {
			aged, haveAged = j, true
		}
	}
	if haveAged {
		return aged, true
	}

	// Rule 2: the best priority class present.
	best := job.Priority(0)
	haveBest := false
	for _, j := range candidates {
		if !haveBest || j.Priority < best {
			best, haveBest = j.Priority, true
		}
	}

	// Rule 3: round robin between repos of that class. Choose the first repo
	// after the cursor in name order, wrapping to the first repo overall.
	last, hasLast := q.last[best]
	var next, first string
	haveNext, haveFirst := false, false
	for _, j := range candidates {
		if j.Priority != best {
			continue
		}
		if !haveFirst || j.Repo < first {
			first, haveFirst = j.Repo, true
		}
		if hasLast && j.Repo > last && (!haveNext || j.Repo < next) {
			next, haveNext = j.Repo, true
		}
	}
	repo := first
	if haveNext {
		repo = next
	}

	// Rule 4: inside that repo, oldest first, then by request ID.
	var pick Job
	havePick := false
	for _, j := range candidates {
		if j.Priority != best || j.Repo != repo {
			continue
		}
		if !havePick || before(j, pick) {
			pick, havePick = j, true
		}
	}
	return pick, true
}

// before is the total order "waited longer first"; ties fall back to the key
// so the result never depends on map iteration order.
func before(a, b Job) bool {
	if !a.QueuedAt.Equal(b.QueuedAt) {
		return a.QueuedAt.Before(b.QueuedAt)
	}
	if a.Key.RunnerRequestID != b.Key.RunnerRequestID {
		return a.Key.RunnerRequestID < b.Key.RunnerRequestID
	}
	if a.Key.Repo != b.Key.Repo {
		return a.Key.Repo < b.Key.Repo
	}
	return a.Key.ScaleSetID < b.Key.ScaleSetID
}
