package controller

import (
	"context"
	"strings"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/source"
)

func (e *env) repoGrants(name string) int {
	return e.c.Capacity(name+"-push") + e.c.Capacity(name+"-pr")
}

func (e *env) count(event string) int {
	return strings.Count(e.logs.String(), `"event":"`+event+`"`)
}

func jobs(repo, label string, from, n int64) []source.QueuedJob {
	var out []source.QueuedJob
	for i := from; i < from+n; i++ {
		out = append(out, queued(repo, i, label, t0))
	}
	return out
}

func TestRepoCapStopsGrantsToAFullRepoEvenWithFreeSlots(t *testing.T) {
	e := newEnvCaps(t, []string{"o/a", "o/b"}, 5, 5, map[string]int{"o/a": 2, "o/b": 3})
	e.setup()
	e.src.SetQueued("o/a", jobs("o/a", "a-pr", 1, 4))
	e.settle()
	if got := e.repoGrants("a"); got != 2 {
		t.Fatalf("o/a slots = %d, want its cap 2 with 3 slots left free", got)
	}
	if n := e.count("slot_repo_capped"); n != 1 {
		t.Fatalf("slot_repo_capped = %d, want 1\n%s", n, e.logs)
	}
	e.settle() // still capped: no second event for the same streak
	if n := e.count("slot_repo_capped"); n != 1 {
		t.Fatalf("slot_repo_capped = %d after another round, want 1", n)
	}
}

func TestFullRepoYieldsTheSlotToAnotherRepo(t *testing.T) {
	e := newEnvCaps(t, []string{"o/a", "o/b"}, 3, 3, map[string]int{"o/a": 2, "o/b": 3})
	e.setup()
	// o/a's push would win on priority; at its cap the slot goes to o/b's PR.
	e.src.SetQueued("o/a", jobs("o/a", "a-push", 1, 5))
	e.src.SetQueued("o/b", jobs("o/b", "b-pr", 10, 1))
	e.settle()
	if a, b := e.repoGrants("a"), e.repoGrants("b"); a != 2 || b != 1 {
		t.Fatalf("slots a=%d b=%d, want 2 and 1", a, b)
	}
}

func TestRepoCapBeatsMaxWait(t *testing.T) {
	e := newEnvCaps(t, []string{"o/a", "o/b"}, 2, 2, map[string]int{"o/a": 1, "o/b": 3})
	e.setup()
	e.src.SetQueued("o/a", []source.QueuedJob{
		queued("o/a", 1, "a-pr", t0.Add(-time.Hour)),
		queued("o/a", 2, "a-pr", t0.Add(-time.Hour)),
	})
	e.src.SetQueued("o/b", []source.QueuedJob{queued("o/b", 3, "b-pr", t0)})
	e.settle()
	if a, b := e.repoGrants("a"), e.repoGrants("b"); a != 1 || b != 1 {
		t.Fatalf("slots a=%d b=%d, want the aged PR of the full repo to wait", a, b)
	}
}

func TestRepoCapCountsHeldRunnersOfBothScaleSets(t *testing.T) {
	e := newEnvCaps(t, []string{"o/a"}, 5, 5, map[string]int{"o/a": 3})
	e.setup()
	e.message("a-push", 2, 2) // two runners already held by the push scale set
	e.src.SetQueued("o/a", jobs("o/a", "a-pr", 1, 4))
	e.settle()
	if got := e.c.Capacity("a-pr"); got != 1 {
		t.Fatalf("a-pr capacity = %d, want 1 (cap 3 minus 2 held by a-push)", got)
	}
}

func TestLowerPoolLimitBoundsTheRepoCap(t *testing.T) {
	e := newEnvCaps(t, []string{"o/a"}, 4, 4, map[string]int{"o/a": 7})
	e.setup()
	e.src.SetQueued("o/a", jobs("o/a", "a-pr", 1, 10))
	e.settle()
	if got := e.repoGrants("a"); got != 4 {
		t.Fatalf("o/a slots = %d, want the pool limit 4", got)
	}
}

// setUnschedulable marks a Pod Pending and not scheduled for lack of room.
func (e *env) setUnschedulable(name string, created time.Time) {
	e.t.Helper()
	ctx := context.Background()
	p, err := e.cs.CoreV1().Pods(ns).Get(ctx, name, metav1.GetOptions{})
	if err != nil {
		e.t.Fatal(err)
	}
	p.CreationTimestamp = metav1.NewTime(created)
	p.Status.Phase = corev1.PodPending
	p.Status.Conditions = []corev1.PodCondition{{
		Type: corev1.PodScheduled, Status: corev1.ConditionFalse, Reason: corev1.PodReasonUnschedulable,
		LastTransitionTime: metav1.NewTime(created),
	}}
	if _, err := e.cs.CoreV1().Pods(ns).Update(ctx, p, metav1.UpdateOptions{}); err != nil {
		e.t.Fatal(err)
	}
}

func TestUnschedulablePodIsKeptAndReportedEveryHalfHour(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	ctx := context.Background()
	e.message("a-pr", 1, 0)
	name := e.onlyPod()
	created := e.now
	e.setUnschedulable(name, created)

	for _, step := range []struct {
		at   time.Duration
		want int
	}{{11 * time.Minute, 0}, {29 * time.Minute, 0}, {30 * time.Minute, 1}, {45 * time.Minute, 1}, {60 * time.Minute, 2}} {
		e.now = created.Add(step.at)
		e.c.Settle(ctx)
		if e.onlyPod() != name {
			t.Fatalf("at %v: an unschedulable Pod must not be reclaimed", step.at)
		}
		if n := e.count("pod_unschedulable"); n != step.want {
			t.Fatalf("at %v: pod_unschedulable = %d, want %d\n%s", step.at, n, step.want, e.logs)
		}
	}
	if e.count("pod_pending_reclaimed") != 0 || e.set("a-pr").failures != 0 {
		t.Fatal("an unschedulable Pod must not count as a failure")
	}
}

func TestPendingTimeoutStartsWhenThePodIsScheduled(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	ctx := context.Background()
	e.message("a-pr", 1, 0)
	name := e.onlyPod()
	p, err := e.cs.CoreV1().Pods(ns).Get(ctx, name, metav1.GetOptions{})
	if err != nil {
		t.Fatal(err)
	}
	// Waited 40 minutes for room, scheduled a minute ago, still pulling.
	p.CreationTimestamp = metav1.NewTime(e.now.Add(-40 * time.Minute))
	p.Status.Phase = corev1.PodPending
	p.Status.Conditions = []corev1.PodCondition{{
		Type: corev1.PodScheduled, Status: corev1.ConditionTrue, LastTransitionTime: metav1.NewTime(e.now.Add(-time.Minute)),
	}}
	if _, err := e.cs.CoreV1().Pods(ns).Update(ctx, p, metav1.UpdateOptions{}); err != nil {
		t.Fatal(err)
	}
	e.c.Settle(ctx)
	if e.onlyPod() != name {
		t.Fatal("a Pod scheduled a minute ago must not be reclaimed")
	}
	e.now = e.now.Add(pendingTimeout)
	e.c.Settle(ctx)
	if len(e.pods()) != 0 || e.count("pod_pending_reclaimed") != 1 {
		t.Fatalf("pods = %d, want the Pod reclaimed 10 minutes after scheduling", len(e.pods()))
	}
}

func TestRepoSlotsAreReportedOnChangeAndEveryMinute(t *testing.T) {
	e := newEnvCaps(t, []string{"o/a", "o/b"}, 4, 4, map[string]int{"o/a": 2, "o/b": 3})
	e.setup()
	e.settle()
	if n := e.count("repo_slots"); n != 2 {
		t.Fatalf("repo_slots = %d after the first round, want one per repo\n%s", n, e.logs)
	}
	if !strings.Contains(e.logs.String(), `"repo":"o/a","held":0,"cap":2,"limit":4`) {
		t.Fatalf("repo_slots must carry repo, held, cap and limit\n%s", e.logs)
	}
	e.settle()
	if n := e.count("repo_slots"); n != 2 {
		t.Fatalf("repo_slots = %d, want no repeat while nothing changed", n)
	}
	e.src.SetQueued("o/a", jobs("o/a", "a-pr", 1, 1))
	e.settle()
	if n := e.count("repo_slots"); n != 3 {
		t.Fatalf("repo_slots = %d, want one more for o/a's new grant", n)
	}
	e.now = e.now.Add(time.Minute)
	e.c.Settle(context.Background())
	if n := e.count("repo_slots"); n != 5 {
		t.Fatalf("repo_slots = %d, want every repo again after a minute", n)
	}
}

func TestCappedIsLoggedWhenTheLastFreeSlotGoesToAnotherRepo(t *testing.T) {
	e := newEnvCaps(t, []string{"o/a", "o/b"}, 3, 3, map[string]int{"o/a": 2, "o/b": 3})
	e.setup()
	e.src.SetQueued("o/a", jobs("o/a", "a-push", 1, 5))
	e.src.SetQueued("o/b", jobs("o/b", "b-pr", 10, 1))
	e.settle()
	if a, b := e.repoGrants("a"), e.repoGrants("b"); a != 2 || b != 1 {
		t.Fatalf("slots a=%d b=%d, want 2 and 1", a, b)
	}
	if n := e.count("slot_repo_capped"); n != 1 {
		t.Fatalf("slot_repo_capped = %d, want 1: o/a was skipped for the last slot\n%s", n, e.logs)
	}
}

func TestUnschedulablePodWhoseJobIsGoneIsDeletedWithoutAFailure(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	ctx := context.Background()
	e.message("a-pr", 1, 0)
	name := e.onlyPod()
	e.setUnschedulable(name, e.now)
	e.c.Settle(ctx)
	if e.onlyPod() != name {
		t.Fatal("an unschedulable Pod of an assigned job must stay")
	}
	e.message("a-pr", 0, 0) // the job was cancelled before a runner started
	if n := len(e.pods()); n != 0 {
		t.Fatalf("pods = %d, want the Pod of the cancelled job deleted", n)
	}
	if e.set("a-pr").failures != 0 || e.count("pod_pending_reclaimed") != 0 {
		t.Fatal("deleting a Pod nobody needs is not a failure")
	}
	if e.count("pod_unschedulable_released") != 1 {
		t.Fatalf("want one pod_unschedulable_released\n%s", e.logs)
	}
}

// Issue #76: GitHub had 3 jobs assigned to a scale set of a repo capped at 2.
// Capacity used to follow held (max of Pods and assigned jobs), so it told
// GitHub 3 and every completion was refilled up to 3.
func TestCapacityNeverExceedsTheRepoCapWhenGitHubAssignsTooMany(t *testing.T) {
	e := newEnvCaps(t, []string{"o/a"}, 4, 4, map[string]int{"o/a": 2})
	e.setup()
	e.message("a-push", 3, 0)
	if got := e.c.Capacity("a-push"); got != 2 {
		t.Fatalf("a-push capacity = %d with 3 assigned, want the cap 2", got)
	}
	e.message("a-pr", 1, 0)
	if got := e.c.Capacity("a-push"); got != 1 {
		t.Fatalf("a-push capacity = %d with a-pr holding 1, want 2-1 = 1", got)
	}
	if got := e.c.Capacity("a-pr"); got != 0 {
		t.Fatalf("a-pr capacity = %d with a-push holding 3, want 0", got)
	}
}

func TestCapacityNeverExceedsTheHardMaxLeftByOtherScaleSets(t *testing.T) {
	e := newEnv(t, []string{"o/a", "o/b"}, 2, 2)
	e.setup()
	e.message("b-push", 1, 0)
	e.message("a-push", 2, 0)
	if got := e.c.Capacity("a-push"); got != 1 {
		t.Fatalf("a-push capacity = %d with b-push holding 1 of the hard max 2, want 1", got)
	}
	e.message("b-pr", 2, 0)
	if got := e.c.Capacity("a-push"); got != 0 {
		t.Fatalf("a-push capacity = %d with the others holding 3, want 0, never negative", got)
	}
}
