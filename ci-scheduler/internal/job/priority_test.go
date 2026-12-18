package job

import "testing"

func TestPriorityOf(t *testing.T) {
	cases := []struct {
		name  string
		event string
		want  Priority
	}{
		{"push", "push", PriorityPush},
		{"manual dispatch", "workflow_dispatch", PriorityPush},
		{"pull request", "pull_request", PriorityPullRequest},
		{"daily full run", "schedule", PriorityPullRequest},
		{"unknown event", "merge_group", PriorityPullRequest},
		{"empty event", "", PriorityPullRequest},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := PriorityOf(tc.event); got != tc.want {
				t.Fatalf("PriorityOf(%q) = %d, want %d", tc.event, got, tc.want)
			}
		})
	}
}
