// Package source is the listener's view of GitHub: scale sets, message
// sessions, JIT runner configs and the queue of waiting jobs. The controller
// depends only on these interfaces, so it can be tested with Fake.
package source

import (
	"context"
	"errors"
	"time"
)

// ErrSessionConflict means GitHub still holds a message session for the scale
// set (typically the previous listener was killed without closing it). It
// clears by itself after about 75 seconds, so callers retry.
var ErrSessionConflict = errors.New("message session conflict")

// ErrRateLimited means GitHub's API quota is used up (or about to be) and the
// client is holding back requests until it resets. It is expected, not a bug.
var ErrRateLimited = errors.New("github rate limited")

// ScaleSet is one repo-level runner scale set.
type ScaleSet struct {
	ID   int
	Repo string // owner/name
	Name string
}

// Stats is the scale set's statistics as GitHub reports them. Slots use only
// TotalAssignedJobs and TotalRunningJobs; the rest is logged for diagnosis.
type Stats struct {
	TotalAvailableJobs     int
	TotalAcquiredJobs      int
	TotalAssignedJobs      int
	TotalRunningJobs       int
	TotalRegisteredRunners int
	TotalBusyRunners       int
	TotalIdleRunners       int
}

// RunnerJob is the part of a job message the listener uses.
type RunnerJob struct {
	// JobID ties the assigned, started and completed messages of one job
	// together. The runner request ID cannot: GitHub sends it as 0 on started
	// and completed messages.
	JobID      string
	RunnerName string // set on started and completed messages
	Result     string // set on completed messages
}

// Message is one batch of events from a session.
type Message struct {
	ID        int
	Stats     *Stats
	Assigned  []RunnerJob
	Started   []RunnerJob
	Completed []RunnerJob
}

// Session is an open message session for one scale set.
type Session interface {
	// Initial returns the statistics the session was created with.
	Initial() Stats
	// GetMessage long-polls. maxCapacity is the number of jobs GitHub may
	// assign to this scale set in total; 0 means none. It returns (nil, nil)
	// when the poll times out with nothing to say.
	GetMessage(ctx context.Context, lastMessageID, maxCapacity int) (*Message, error)
	DeleteMessage(ctx context.Context, messageID int) error
	// Close ends the session. It must always be called on shutdown.
	Close(ctx context.Context) error
}

// QueuedJob is a job GitHub is holding in the queue.
type QueuedJob struct {
	Repo      string
	JobID     int64
	RunID     int64
	Labels    []string
	CreatedAt time.Time
}

// Source is everything the controller needs from GitHub.
type Source interface {
	// EnsureScaleSet returns the scale set with that name, creating it when
	// it does not exist. It never deletes one.
	EnsureScaleSet(ctx context.Context, repo, name string) (ScaleSet, error)
	OpenSession(ctx context.Context, ss ScaleSet, owner string) (Session, error)
	// GenerateJIT returns the encoded JIT config for a runner of that name.
	// The result is a secret.
	GenerateJIT(ctx context.Context, ss ScaleSet, runnerName string) (string, error)
	// ListQueuedJobs returns the jobs of the repo that are waiting for a runner.
	ListQueuedJobs(ctx context.Context, repo string) ([]QueuedJob, error)
}
