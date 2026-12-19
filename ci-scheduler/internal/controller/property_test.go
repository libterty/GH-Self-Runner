package controller

import (
	"context"
	"errors"
	"math/rand/v2"
	"testing"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/source"
)

type simJob struct {
	id    int64
	set   string
	at    time.Time
	state int // 0 waiting, 1 assigned, 2 running
}

// TestGlobalCapNeverExceededUnderRandomEvents plays a GitHub that assigns jobs
// up to whatever capacity the controller asks for, and checks after every
// step that no more jobs are assigned, and no more Pods exist, than the
// configured hard max. Even seeds also set per-repo caps and check that GitHub
// never gets to assign a repo more jobs than its cap.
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
		// github assigns waiting jobs, oldest first, up to the set's capacity.
		githubAssign := func(set string) {
			room := e.c.Capacity(set) - count(set, 1) - count(set, 2)
			for _, j := range jobs {
				if room <= 0 {
					break
				}
				if j.set == set && j.state == 0 {
					j.state = 1
					room--
				}
			}
		}

		for step := 0; step < 400; step++ {
			e.now = e.now.Add(time.Duration(rng.IntN(120)) * time.Second)
			switch op := rng.IntN(10); {
			case op < 3: // a job is queued
				nextID++
				jobs = append(jobs, &simJob{id: nextID, set: names[rng.IntN(len(names))], at: e.now})
			case op < 5: // demand refresh
				publish()
				e.c.RefreshDemand(ctx)
				e.c.Settle(ctx)
			case op < 7: // GitHub reacts to the current capacity
				set := names[rng.IntN(len(names))]
				githubAssign(set)
				deliver(set)
			case op < 8: // a runner starts
				for _, j := range jobs {
					if j.state == 1 {
						j.state = 2
						break
					}
				}
			case op < 9: // a job completes and its Pod is deleted
				for i, j := range jobs {
					if j.state != 2 {
						continue
					}
					var pod string
					for _, p := range e.pods() {
						if p.Labels[scaleSetLabel] == j.set {
							pod = p.Name
							break
						}
					}
					jobs = append(jobs[:i], jobs[i+1:]...)
					deliver(j.set, pod)
					break
				}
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

			assigned := 0
			for _, j := range jobs {
				if j.state > 0 {
					assigned++
				}
			}
			perRepo := map[string]int{}
			for _, j := range jobs {
				if j.state > 0 {
					perRepo[repoOf(j.set)]++
				}
			}
			for repo, limit := range caps {
				if perRepo[repo] > limit {
					t.Fatalf("seed %d step %d: %s has %d jobs assigned, its cap is %d", seed, step, repo, perRepo[repo], limit)
				}
			}
			if assigned > hardMax {
				t.Fatalf("seed %d step %d: %d jobs assigned, cap is %d", seed, step, assigned, hardMax)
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
