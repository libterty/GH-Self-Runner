package controller

import (
	"context"
	"errors"
	"math/rand/v2"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	k8stesting "k8s.io/client-go/testing"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/source"
)

type simJob struct {
	id    int64
	set   string
	at    time.Time
	state int // 0 waiting, 1 assigned, 2 running
	// over marks a job GitHub assigned beyond the capacity it was sent.
	over bool
}

// terminatingDeletes makes Pod deletion leave the Pod Terminating (with a
// DeletionTimestamp) until finishTermination removes it, as the kubelet does.
func (e *env) terminatingDeletes() {
	e.cs.PrependReactor("delete", "pods", func(a k8stesting.Action) (bool, runtime.Object, error) {
		name := a.(k8stesting.DeleteAction).GetName()
		obj, err := e.cs.Tracker().Get(corev1.SchemeGroupVersion.WithResource("pods"), ns, name)
		if err != nil {
			return true, nil, err
		}
		p := obj.(*corev1.Pod).DeepCopy()
		if p.DeletionTimestamp == nil {
			ts := metav1.NewTime(e.now)
			p.DeletionTimestamp = &ts
		}
		return true, nil, e.cs.Tracker().Update(corev1.SchemeGroupVersion.WithResource("pods"), p, ns)
	})
}

// finishTermination removes every Terminating Pod.
func (e *env) finishTermination() {
	e.t.Helper()
	for _, p := range e.pods() {
		if p.DeletionTimestamp != nil {
			if err := e.cs.Tracker().Delete(corev1.SchemeGroupVersion.WithResource("pods"), ns, p.Name); err != nil {
				e.t.Fatal(err)
			}
		}
	}
}

// TestGlobalCapNeverExceededUnderRandomEvents plays a GitHub that assigns jobs
// up to whatever capacity the controller asks for, and checks after every
// step that the capacity sent never exceeds the hard max, and that no more
// Pods exist. Even seeds also set per-repo caps and check that the capacity
// sent for a repo never exceeds its cap.
//
// GitHub also misbehaves the ways that could have caused issue #76: it
// sometimes assigns one job more than the capacity it was sent, and it
// completes a job and assigns the next one in the same message, against the
// capacity it held before the listener saw the completion. Every third seed
// keeps deleted Pods Terminating for a while. The checks then allow jobs over
// a cap only for the extra assignments GitHub made on its own, so an
// overshoot can never sustain or grow itself.
func TestGlobalCapNeverExceededUnderRandomEvents(t *testing.T) {
	repos := []string{"o/a", "o/b", "o/c"}
	for seed := uint64(1); seed <= 25; seed++ {
		rng := rand.New(rand.NewPCG(seed, seed*7919))
		var caps map[string]int
		if seed%2 == 0 {
			caps = map[string]int{"o/a": 2, "o/b": 3, "o/c": 1}
		}
		const hardMax = 8
		e := newEnvCaps(t, repos, 2, hardMax, caps)
		if seed%3 == 0 {
			e.terminatingDeletes()
		}
		e.setup()
		ctx := context.Background()

		var jobs []*simJob
		var nextID int64
		names := func() []string {
			var out []string
			for _, s := range e.c.sets {
				out = append(out, s.ss.Name)
			}
			return out
		}()
		repoOf := func(set string) string {
			for _, s := range e.c.sets {
				if s.ss.Name == set {
					return s.ss.Repo
				}
			}
			return ""
		}
		count := func(set string, state int) int {
			n := 0
			for _, j := range jobs {
				if j.set == set && j.state == state {
					n++
				}
			}
			return n
		}
		publish := func() {
			byRepo := map[string][]source.QueuedJob{}
			for _, j := range jobs {
				if j.state <= 1 { // GitHub lists assigned jobs as queued until they start
					r := repoOf(j.set)
					byRepo[r] = append(byRepo[r], queued(r, j.id, j.set, j.at))
				}
			}
			for _, r := range repos {
				e.src.SetQueued(r, byRepo[r])
			}
		}
		stats := func(set string) *source.Stats {
			return &source.Stats{TotalAssignedJobs: count(set, 1) + count(set, 2), TotalRunningJobs: count(set, 2)}
		}
		deliver := func(set string, completed ...string) {
			m := &source.Message{ID: 1, Stats: stats(set)}
			for _, c := range completed {
				m.Completed = append(m.Completed, source.RunnerJob{RunnerName: c})
			}
			e.c.HandleMessage(ctx, e.set(set), m)
		}
		// github assigns waiting jobs, oldest first, up to capacity plus extra;
		// a job beyond capacity is marked over.
		githubAssign := func(set string, capacity, extra int) {
			held := count(set, 1) + count(set, 2)
			for _, j := range jobs {
				if held >= capacity+extra {
					break
				}
				if j.set == set && j.state == 0 {
					j.state = 1
					j.over = held >= capacity
					held++
				}
			}
		}
		// runnerPod picks a Pod of the set that is not Terminating.
		runnerPod := func(set string) string {
			for _, p := range e.pods() {
				if p.Labels[scaleSetLabel] == set && p.DeletionTimestamp == nil {
					return p.Name
				}
			}
			return ""
		}
		// complete removes the first running job, if any, and returns its set
		// and the Pod its runner ran in.
		complete := func() (set, pod string, ok bool) {
			for i, j := range jobs {
				if j.state != 2 {
					continue
				}
				jobs = append(jobs[:i], jobs[i+1:]...)
				return j.set, runnerPod(j.set), true
			}
			return "", "", false
		}

		for step := 0; step < 400; step++ {
			e.now = e.now.Add(time.Duration(rng.IntN(120)) * time.Second)
			switch op := rng.IntN(14); {
			case op < 3: // a job is queued
				nextID++
				jobs = append(jobs, &simJob{id: nextID, set: names[rng.IntN(len(names))], at: e.now})
			case op < 5: // demand refresh
				publish()
				e.c.RefreshDemand(ctx)
				e.c.Settle(ctx)
			case op < 7: // GitHub reacts to the current capacity
				set := names[rng.IntN(len(names))]
				githubAssign(set, e.c.Capacity(set), 0)
				deliver(set)
			case op < 8: // a runner starts
				for _, j := range jobs {
					if j.state == 1 {
						j.state = 2
						break
					}
				}
			case op < 9: // a job completes and its Pod is deleted
				if set, pod, ok := complete(); ok {
					deliver(set, pod)
				}
			case op < 10: // GitHub assigns one job more than the capacity
				set := names[rng.IntN(len(names))]
				githubAssign(set, e.c.Capacity(set), 1)
				deliver(set)
			case op < 11: // a completion and the next assignment in one message
				if set, pod, ok := complete(); ok {
					githubAssign(set, e.c.Capacity(set), 0) // the capacity GitHub held
					deliver(set, pod)
				}
			case op < 12: // Terminating Pods finish
				e.finishTermination()
				e.c.Settle(ctx)
			case op < 13: // a delete arrives late: the Pod is still Terminating
				e.c.Settle(ctx)
			default: // node usage changed, occasionally unreadable
				unreadable := rng.IntN(5) == 0
				if unreadable {
					e.usage.fail(errors.New("kubelet unreachable"))
				} else {
					e.usage.fail(nil)
				}
				e.usage.set(float64(rng.IntN(101)), float64(rng.IntN(101)))
				e.c.RefreshLimit(ctx)
				if unreadable && e.c.Limit() != 2 {
					t.Fatalf("seed %d step %d: unreadable usage left the limit at %d, want the min 2", seed, step, e.c.Limit())
				}
				e.c.Settle(ctx)
			}

			assigned, over := 0, 0
			perRepo, perRepoOver, perRepoCap := map[string]int{}, map[string]int{}, map[string]int{}
			for _, j := range jobs {
				if j.state > 0 {
					assigned++
					perRepo[repoOf(j.set)]++
					if j.over {
						over++
						perRepoOver[repoOf(j.set)]++
					}
				}
			}
			sent := 0
			for _, name := range names {
				sent += e.c.Capacity(name)
				perRepoCap[repoOf(name)] += e.c.Capacity(name)
			}
			for repo, limit := range caps {
				if perRepoCap[repo] > limit {
					t.Fatalf("seed %d step %d: capacity sent for %s is %d, its cap is %d", seed, step, repo, perRepoCap[repo], limit)
				}
				if perRepo[repo] > limit+perRepoOver[repo] {
					t.Fatalf("seed %d step %d: %s has %d jobs assigned, its cap is %d and GitHub assigned %d over capacity",
						seed, step, repo, perRepo[repo], limit, perRepoOver[repo])
				}
			}
			if sent > hardMax {
				t.Fatalf("seed %d step %d: capacity sent is %d in total, the hard max is %d", seed, step, sent, hardMax)
			}
			if assigned > hardMax+over {
				t.Fatalf("seed %d step %d: %d jobs assigned, cap is %d and GitHub assigned %d over capacity", seed, step, assigned, hardMax, over)
			}
			if n := len(e.pods()); n > hardMax {
				t.Fatalf("seed %d step %d: %d Pods, cap is %d", seed, step, n, hardMax)
			}
			grants := 0
			for _, s := range e.c.sets {
				if s.grants < 0 {
					t.Fatalf("seed %d step %d: negative grants", seed, step)
				}
				grants += s.grants
			}
			if e.c.Limit() > hardMax {
				t.Fatalf("seed %d step %d: limit %d above the hard max", seed, step, e.c.Limit())
			}
		}
	}
}
