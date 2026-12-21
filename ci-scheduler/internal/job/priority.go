// Package job holds the facts about a CI job that both the listener and the
// reconcile need, such as which priority class it belongs to.
package job

// Priority is the listener's scheduling class. Lower values run first. It is
// unrelated to the Kubernetes PriorityClass, which only orders evictions.
type Priority int

const (
	// PriorityPush is a push, and manually dispatched runs.
	PriorityPush Priority = 0
	// PriorityPullRequest is a pull request, the daily full run, and any
	// other event.
	PriorityPullRequest Priority = 1
)

// PriorityOf returns the priority class for a GitHub event name. Every repo
// has one scale set per class, so the class is decided by the event alone.
//
// Unknown events fall into the lowest class so they never jump ahead of real
// work. Which class workflow_dispatch and schedule belong to is provisional
// until the owner decides it (docs/spec/ci-runner.md#who-decides-which-job-runs-first).
func PriorityOf(event string) Priority {
	switch event {
	case "push", "workflow_dispatch":
		return PriorityPush
	default:
		return PriorityPullRequest
	}
}
