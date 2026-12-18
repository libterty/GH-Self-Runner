package sched

import (
	"testing"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/job"
)

const maxWait = 15 * time.Minute

var t0 = time.Date(2026, 12, 14, 10, 0, 0, 0, time.UTC)

func mk(repo string, id int64, p job.Priority, queuedAt time.Time) Job {
	return Job{
		Key:      Key{Repo: repo, ScaleSetID: 1, RunnerRequestID: id},
		Repo:     repo,
		Priority: p,
		QueuedAt: queuedAt,
	}
}

// drain picks and commits until the queue is empty, returning the order as
// "repo#id".
func drain(t *testing.T, q *Queue, now time.Time) []Key {
	t.Helper()
	var out []Key
	for q.Len() > 0 {
		j, ok := q.Pick(now)
		if !ok {
			t.Fatalf("Pick returned false with Len=%d", q.Len())
		}
		out = append(out, j.Key)
		q.Commit(j.Key)
	}
	return out
}

func repos(keys []Key) []string {
	out := make([]string, len(keys))
	for i, k := range keys {
		out[i] = k.Repo
	}
	return out
}

func equal(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

func TestPickEmpty(t *testing.T) {
	q := NewQueue(maxWait)
	if _, ok := q.Pick(t0); ok {
		t.Fatal("empty queue must not pick")
	}
}

func TestPickScenarios(t *testing.T) {
	tests := []struct {
		name string
		jobs []Job
		now  time.Time
		want []string
	}{
		{
			name: "push beats three repos with three PRs each",
			jobs: []Job{
				mk("a", 1, job.PriorityPullRequest, t0), mk("a", 2, job.PriorityPullRequest, t0.Add(1*time.Second)), mk("a", 3, job.PriorityPullRequest, t0.Add(2*time.Second)),
				mk("b", 4, job.PriorityPullRequest, t0), mk("b", 5, job.PriorityPullRequest, t0.Add(1*time.Second)), mk("b", 6, job.PriorityPullRequest, t0.Add(2*time.Second)),
				mk("c", 7, job.PriorityPullRequest, t0), mk("c", 8, job.PriorityPullRequest, t0.Add(1*time.Second)), mk("c", 9, job.PriorityPullRequest, t0.Add(2*time.Second)),
				mk("main-repo", 10, job.PriorityPush, t0.Add(3*time.Second)),
			},
			now:  t0.Add(time.Minute),
			want: []string{"main-repo", "a", "b", "c", "a", "b", "c", "a", "b", "c"},
		},
		{
			name: "round robin with A having three and B one",
			jobs: []Job{
				mk("a", 1, job.PriorityPullRequest, t0), mk("a", 2, job.PriorityPullRequest, t0.Add(time.Second)), mk("a", 3, job.PriorityPullRequest, t0.Add(2*time.Second)),
				mk("b", 4, job.PriorityPullRequest, t0),
			},
			now:  t0.Add(time.Minute),
			want: []string{"a", "b", "a", "a"},
		},
		{
			name: "same repo orders by QueuedAt then RunnerRequestID",
			jobs: []Job{
				mk("a", 3, job.PriorityPush, t0.Add(time.Second)),
				mk("a", 2, job.PriorityPush, t0),
				mk("a", 1, job.PriorityPush, t0),
			},
			now:  t0.Add(time.Minute),
			want: []string{"a", "a", "a"},
		},
		{
			name: "lower priority number wins across repos",
			jobs: []Job{
				mk("a", 1, job.PriorityPullRequest, t0),
				mk("b", 2, job.PriorityPush, t0.Add(time.Second)),
			},
			now:  t0.Add(time.Minute),
			want: []string{"b", "a"},
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			q := NewQueue(maxWait)
			for _, j := range tt.jobs {
				q.Add(j)
			}
			got := repos(drain(t, q, tt.now))
			if !equal(got, tt.want) {
				t.Fatalf("order = %v, want %v", got, tt.want)
			}
		})
	}
}

func TestSameRepoOrderByQueuedAtThenID(t *testing.T) {
	q := NewQueue(maxWait)
	q.Add(mk("a", 3, job.PriorityPush, t0.Add(time.Second)))
	q.Add(mk("a", 2, job.PriorityPush, t0))
	q.Add(mk("a", 1, job.PriorityPush, t0))
	got := drain(t, q, t0.Add(time.Minute))
	want := []int64{1, 2, 3}
	for i, k := range got {
		if k.RunnerRequestID != want[i] {
			t.Fatalf("order = %v, want ids %v", got, want)
		}
	}
}

func TestAging(t *testing.T) {
	t.Run("aged PR beats mainline", func(t *testing.T) {
		q := NewQueue(maxWait)
		q.Add(mk("a", 1, job.PriorityPullRequest, t0))
		q.Add(mk("b", 2, job.PriorityPush, t0.Add(maxWait)))
		j, _ := q.Pick(t0.Add(maxWait)) // waited exactly MaxWait
		if j.Key.RunnerRequestID != 1 {
			t.Fatalf("picked %v, want the aged PR", j.Key)
		}
	})
	t.Run("PR just under MaxWait does not jump", func(t *testing.T) {
		q := NewQueue(maxWait)
		q.Add(mk("a", 1, job.PriorityPullRequest, t0))
		q.Add(mk("b", 2, job.PriorityPush, t0.Add(maxWait)))
		j, _ := q.Pick(t0.Add(maxWait - time.Nanosecond))
		if j.Key.RunnerRequestID != 2 {
			t.Fatalf("picked %v, want mainline", j.Key)
		}
	})
	t.Run("main keeps arriving while PR has aged", func(t *testing.T) {
		q := NewQueue(maxWait)
		q.Add(mk("a", 1, job.PriorityPullRequest, t0))
		now := t0
		for i := 0; i < 3; i++ {
			now = now.Add(4 * time.Minute)
			q.Add(mk("m", int64(100+i), job.PriorityPush, now))
			j, _ := q.Pick(now)
			if j.Key.RunnerRequestID == 1 {
				t.Fatalf("PR picked too early at %v", now.Sub(t0))
			}
			q.Commit(j.Key)
		}
		now = now.Add(4 * time.Minute) // 16 minutes
		q.Add(mk("m", 200, job.PriorityPush, now))
		j, _ := q.Pick(now)
		if j.Key.RunnerRequestID != 1 {
			t.Fatalf("picked %v, want the aged PR", j.Key)
		}
	})
	t.Run("two aged PRs pick the longest waiting", func(t *testing.T) {
		q := NewQueue(maxWait)
		q.Add(mk("a", 1, job.PriorityPullRequest, t0.Add(time.Minute)))
		q.Add(mk("b", 2, job.PriorityPullRequest, t0))
		q.Add(mk("m", 3, job.PriorityPush, t0))
		j, _ := q.Pick(t0.Add(30 * time.Minute))
		if j.Key.RunnerRequestID != 2 {
			t.Fatalf("picked %v, want the longest waiting PR (b)", j.Key)
		}
	})
	t.Run("push jobs never age: repo order decides, not wait", func(t *testing.T) {
		q := NewQueue(maxWait)
		q.Add(mk("b", 1, job.PriorityPush, t0))
		q.Add(mk("a", 2, job.PriorityPush, t0.Add(time.Hour)))
		j, _ := q.Pick(t0.Add(2 * time.Hour))
		if j.Key.RunnerRequestID != 2 {
			t.Fatalf("picked %v, want repo a", j.Key)
		}
	})
}

func TestAddDedupKeepsFirstQueuedAt(t *testing.T) {
	q := NewQueue(maxWait)
	first := mk("a", 1, job.PriorityPullRequest, t0)
	q.Add(first)
	resend := first
	resend.QueuedAt = t0.Add(10 * time.Minute)
	q.Add(resend)
	if q.Len() != 1 {
		t.Fatalf("Len = %d, want 1", q.Len())
	}
	j, _ := q.Pick(t0.Add(time.Hour))
	if !j.QueuedAt.Equal(t0) {
		t.Fatalf("QueuedAt = %v, want %v", j.QueuedAt, t0)
	}
}

func TestPickDoesNotMoveCursor(t *testing.T) {
	q := NewQueue(maxWait)
	q.Add(mk("a", 1, job.PriorityPullRequest, t0))
	q.Add(mk("a", 2, job.PriorityPullRequest, t0.Add(time.Second)))
	q.Add(mk("b", 3, job.PriorityPullRequest, t0))
	now := t0.Add(time.Minute)
	for i := 0; i < 3; i++ {
		j, _ := q.Pick(now)
		if j.Repo != "a" {
			t.Fatalf("pick %d = %s, want a (no Commit, cursor must not move)", i, j.Repo)
		}
	}
	if q.Len() != 3 {
		t.Fatalf("Pick must not remove, Len = %d", q.Len())
	}
	j, _ := q.Pick(now)
	q.Commit(j.Key)
	if j, _ = q.Pick(now); j.Repo != "b" {
		t.Fatalf("after commit of a, next = %s, want b", j.Repo)
	}
}

func TestRemoveDoesNotMoveCursor(t *testing.T) {
	q := NewQueue(maxWait)
	q.Add(mk("a", 1, job.PriorityPullRequest, t0))
	q.Add(mk("a", 2, job.PriorityPullRequest, t0.Add(time.Second)))
	q.Add(mk("b", 3, job.PriorityPullRequest, t0))
	q.Remove(Key{Repo: "a", ScaleSetID: 1, RunnerRequestID: 1})
	if q.Len() != 2 {
		t.Fatalf("Len = %d, want 2", q.Len())
	}
	if j, _ := q.Pick(t0.Add(time.Minute)); j.Repo != "a" {
		t.Fatalf("next = %s, want a (Remove is not a grant)", j.Repo)
	}
	q.Remove(Key{Repo: "zzz"}) // unknown key is a no-op
	if q.Len() != 2 {
		t.Fatalf("Len = %d after unknown Remove", q.Len())
	}
}

func TestCommitUnknownKeyIsNoop(t *testing.T) {
	q := NewQueue(maxWait)
	q.Add(mk("a", 1, job.PriorityPullRequest, t0))
	q.Add(mk("b", 2, job.PriorityPullRequest, t0))
	q.Commit(Key{Repo: "a", ScaleSetID: 1, RunnerRequestID: 99})
	if q.Len() != 2 {
		t.Fatalf("Len = %d, want 2", q.Len())
	}
	if j, _ := q.Pick(t0.Add(time.Minute)); j.Repo != "a" {
		t.Fatalf("cursor moved on unknown Commit, next = %s", j.Repo)
	}
}

func TestRoundRobinWrapsWhenCursorRepoGone(t *testing.T) {
	q := NewQueue(maxWait)
	q.Add(mk("b", 1, job.PriorityPullRequest, t0))
	q.Add(mk("a", 2, job.PriorityPullRequest, t0))
	q.Add(mk("c", 3, job.PriorityPullRequest, t0))
	now := t0.Add(time.Minute)
	j, _ := q.Pick(now)
	q.Commit(j.Key) // a
	j, _ = q.Pick(now)
	q.Commit(j.Key) // b
	q.Add(mk("b", 4, job.PriorityPullRequest, t0))
	q.Remove(Key{Repo: "c", ScaleSetID: 1, RunnerRequestID: 3})
	// cursor at b, only a and b remain: wraps to a.
	if j, _ = q.Pick(now); j.Repo != "b" && j.Repo != "a" {
		t.Fatalf("unexpected %s", j.Repo)
	}
	if j, _ = q.Pick(now); j.Repo != "b" {
		// after b, only b remains with nothing greater than b: wraps to smallest, which is b.
		t.Fatalf("got %s, want b", j.Repo)
	}
}

func TestCursorIsPerPriority(t *testing.T) {
	q := NewQueue(maxWait)
	q.Add(mk("a", 1, job.PriorityPush, t0))
	q.Add(mk("b", 2, job.PriorityPullRequest, t0))
	q.Add(mk("c", 3, job.PriorityPullRequest, t0))
	now := t0.Add(time.Minute)
	j, _ := q.Pick(now)
	q.Commit(j.Key) // mainline a; must not disturb PR rotation
	if j, _ = q.Pick(now); j.Repo != "b" {
		t.Fatalf("next PR = %s, want b", j.Repo)
	}
}

func TestPickAllowedSkipsReposThatAreFull(t *testing.T) {
	notA := func(repo string) bool { return repo != "a" }
	for name, tc := range map[string]struct {
		jobs []Job
		want string
		ok   bool
	}{
		"push of a full repo loses to a pull request of another": {
			jobs: []Job{mk("a", 1, job.PriorityPush, t0), mk("b", 2, job.PriorityPullRequest, t0.Add(time.Minute))},
			want: "b", ok: true,
		},
		"an aged pull request of a full repo does not jump ahead": {
			jobs: []Job{mk("a", 1, job.PriorityPullRequest, t0), mk("b", 2, job.PriorityPullRequest, t0.Add(20*time.Minute))},
			want: "b", ok: true,
		},
		"only the full repo waits: nothing is picked": {
			jobs: []Job{mk("a", 1, job.PriorityPush, t0), mk("a", 2, job.PriorityPullRequest, t0)},
			ok:   false,
		},
	} {
		t.Run(name, func(t *testing.T) {
			q := NewQueue(maxWait)
			for _, j := range tc.jobs {
				q.Add(j)
			}
			j, ok := q.PickAllowed(t0.Add(30*time.Minute), notA)
			if ok != tc.ok || (ok && j.Repo != tc.want) {
				t.Fatalf("PickAllowed = %q, %v; want %q, %v", j.Repo, ok, tc.want, tc.ok)
			}
		})
	}
}

func TestPickAllowedNilAllowsEveryRepo(t *testing.T) {
	q := NewQueue(maxWait)
	q.Add(mk("a", 1, job.PriorityPush, t0))
	if j, ok := q.PickAllowed(t0, nil); !ok || j.Repo != "a" {
		t.Fatalf("PickAllowed(nil) = %q, %v", j.Repo, ok)
	}
}
