package controller

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/client-go/kubernetes/fake"
	k8stesting "k8s.io/client-go/testing"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/capacity"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/config"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/kube"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/nodeusage"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/source"
)

const ns = "ci-runners"

var t0 = time.Date(2026, 12, 14, 1, 0, 0, 0, time.UTC)

// fakeUsage is a fake node-usage reading. The zero value is a node with no pressure (100% memory available, 0% CPU).
type fakeUsage struct {
	mu   sync.Mutex
	s    nodeusage.Sample
	busy bool // set was called: return s from then on
	err  error
}

// set sets available memory and CPU usage (percent).
func (f *fakeUsage) set(memAvailable, cpuUsed float64) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.s = nodeusage.Sample{MemoryAvailablePercent: memAvailable, CPUUsedPercent: cpuUsed}
	f.busy = true
}

// fail makes later reads fail (nil restores).
func (f *fakeUsage) fail(err error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.err = err
}

func (f *fakeUsage) Read(context.Context) nodeusage.Sample {
	f.mu.Lock()
	defer f.mu.Unlock()
	s := f.s
	if !f.busy {
		s = nodeusage.Sample{MemoryAvailablePercent: 100}
	}
	s.Err = f.err
	s.At = t0 // the test clock never moves unless a test says so
	return s
}

type env struct {
	t     *testing.T
	c     *Controller
	src   *source.Fake
	cs    *fake.Clientset
	usage *fakeUsage
	logs  *bytes.Buffer
	now   time.Time
	nameN int
	slept []time.Duration
}

// newEnv builds a controller with limit bounds [lo, hi] and a calm host.
func newEnv(t *testing.T, repos []string, lo, hi int) *env {
	t.Helper()
	return newEnvCaps(t, repos, lo, hi, nil)
}

// newEnvCaps is newEnv with per-repo slot caps (nil: no cap).
func newEnvCaps(t *testing.T, repos []string, lo, hi int, caps map[string]int) *env {
	t.Helper()
	return newEnvProfile(t, repos, lo, hi, caps, "")
}

// newEnvProfile is newEnvCaps with the runner Pods' AppArmor profile.
func newEnvProfile(t *testing.T, repos []string, lo, hi int, caps map[string]int, profile string) *env {
	t.Helper()
	e := &env{t: t, src: source.NewFake(), cs: fake.NewSimpleClientset(), usage: &fakeUsage{}, logs: &bytes.Buffer{}, now: t0}
	cc := capacity.DefaultConfig()
	cc.Min, cc.Max = lo, hi
	c, err := New(Config{Repos: repos, Image: "runner:test", Owner: "listener-0", Capacity: cc, RepoMax: caps, AppArmorProfile: profile}, Deps{
		Source: e.src,
		Pods:   kube.NewPodClient(e.cs, ns),
		Usage:  e.usage,
		Log:    NewLogger(e.logs),
		Now:    func() time.Time { return e.now },
		Sleep: func(_ context.Context, d time.Duration) error {
			e.slept = append(e.slept, d)
			return nil
		},
		NewName: func(ss string) string { e.nameN++; return fmt.Sprintf("%s-n%d", ss, e.nameN) },
	})
	if err != nil {
		t.Fatal(err)
	}
	e.c = c
	return e
}

func (e *env) setup() {
	e.t.Helper()
	if err := e.c.Setup(context.Background()); err != nil {
		e.t.Fatal(err)
	}
}

// settle runs one full round: node usage, demand, settle.
func (e *env) settle() {
	ctx := context.Background()
	e.c.RefreshLimit(ctx)
	e.c.RefreshDemand(ctx)
	e.c.Settle(ctx)
}

func (e *env) set(name string) *setState {
	for _, s := range e.c.sets {
		if s.ss.Name == name {
			return s
		}
	}
	e.t.Fatalf("no scale set %q", name)
	return nil
}

func (e *env) pods() []corev1.Pod {
	e.t.Helper()
	l, err := e.cs.CoreV1().Pods(ns).List(context.Background(), metav1.ListOptions{})
	if err != nil {
		e.t.Fatal(err)
	}
	return l.Items
}

func queued(repo string, id int64, label string, at time.Time) source.QueuedJob {
	return source.QueuedJob{Repo: repo, JobID: id, RunID: id, Labels: []string{label}, CreatedAt: at}
}

func (e *env) message(name string, assigned, running int, completed ...string) {
	e.t.Helper()
	m := &source.Message{ID: 1, Stats: &source.Stats{TotalAssignedJobs: assigned, TotalRunningJobs: running}}
	for _, r := range completed {
		m.Completed = append(m.Completed, source.RunnerJob{RunnerName: r, Result: "succeeded"})
	}
	e.c.HandleMessage(context.Background(), e.set(name), m)
}

// GitHub numbers repo-level scale sets per repo, so a-pr and b-pr can share an
// ID. A grant for b's job must still go to b-pr (seen in production on
// 2026-12-16: one repo's job raised another repo's pr capacity).
func TestScaleSetIDsThatRepeatAcrossReposKeepGrantsInTheirRepo(t *testing.T) {
	e := newEnv(t, []string{"o/a", "o/b"}, 2, 2)
	e.src.PerRepoIDs = true
	e.setup()
	if e.set("a-pr").ss.ID != e.set("b-pr").ss.ID {
		t.Fatalf("test setup: want a-pr and b-pr to share an ID, got %d and %d", e.set("a-pr").ss.ID, e.set("b-pr").ss.ID)
	}
	// o/a's job: its ID is also b-pr's, and b-pr was set up last
	e.src.SetQueued("o/a", []source.QueuedJob{queued("o/a", 3, "a-pr", t0)})
	e.settle()
	if a, b := e.c.Capacity("a-pr"), e.c.Capacity("b-pr"); a != 1 || b != 0 {
		t.Fatalf("capacity a-pr=%d b-pr=%d, want 1 and 0", a, b)
	}
}

func TestPushGetsTheSlotBeforeAnOlderPullRequest(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 1, 1)
	e.setup()
	e.src.SetQueued("o/a", []source.QueuedJob{
		queued("o/a", 1, "a-pr", t0.Add(-time.Minute)),
		queued("o/a", 2, "a-push", t0),
	})
	e.settle()
	if got := e.c.Capacity("a-push"); got != 1 {
		t.Errorf("a-push capacity = %d, want 1", got)
	}
	if got := e.c.Capacity("a-pr"); got != 0 {
		t.Errorf("a-pr capacity = %d, want 0 (held back)", got)
	}
}

func TestPullRequestsOfDifferentReposTakeTurns(t *testing.T) {
	e := newEnv(t, []string{"o/a", "o/b"}, 2, 2)
	e.setup()
	e.src.SetQueued("o/a", []source.QueuedJob{queued("o/a", 1, "a-pr", t0), queued("o/a", 2, "a-pr", t0)})
	e.src.SetQueued("o/b", []source.QueuedJob{queued("o/b", 3, "b-pr", t0)})
	e.settle()
	if a, b := e.c.Capacity("a-pr"), e.c.Capacity("b-pr"); a != 1 || b != 1 {
		t.Fatalf("capacity a-pr=%d b-pr=%d, want 1 and 1", a, b)
	}
}

func TestPullRequestPastMaxWaitGoesBeforePush(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 1, 1)
	e.setup()
	e.src.SetQueued("o/a", []source.QueuedJob{
		queued("o/a", 1, "a-pr", t0.Add(-16*time.Minute)),
		queued("o/a", 2, "a-push", t0),
	})
	e.settle()
	if e.c.Capacity("a-pr") != 1 || e.c.Capacity("a-push") != 0 {
		t.Fatalf("pr=%d push=%d, want the aged PR first", e.c.Capacity("a-pr"), e.c.Capacity("a-push"))
	}
}

func TestPullRequestJustUnderMaxWaitStaysBehindPush(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 1, 1)
	e.setup()
	e.src.SetQueued("o/a", []source.QueuedJob{
		queued("o/a", 1, "a-pr", t0.Add(-14*time.Minute)),
		queued("o/a", 2, "a-push", t0),
	})
	e.settle()
	if e.c.Capacity("a-push") != 1 {
		t.Fatal("push should still win before MaxWait")
	}
}

func TestJobsOfOtherLabelsAreIgnored(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.setup()
	e.src.SetQueued("o/a", []source.QueuedJob{queued("o/a", 1, "ubuntu-latest", t0)})
	e.settle()
	if e.c.Capacity("a-push")+e.c.Capacity("a-pr") != 0 {
		t.Fatal("a job for another runner label got a slot")
	}
}

func TestLowMemoryLowersTheLimitWithoutDeletingPodsOrGranting(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	for i := 0; i < 5; i++ { // calm host: limit climbs to 5
		e.settle()
	}
	if e.c.Limit() != 5 {
		t.Fatalf("limit = %d, want 5", e.c.Limit())
	}
	e.message("a-push", 3, 3) // three assigned, three Pods
	if n := len(e.pods()); n != 3 {
		t.Fatalf("pods = %d, want 3", n)
	}

	e.usage.set(5, 0) // 5% memory available: limit drops straight to Min = 2
	e.src.SetQueued("o/a", []source.QueuedJob{queued("o/a", 9, "a-pr", t0)})
	e.settle()
	if e.c.Limit() != 2 {
		t.Fatalf("limit = %d, want 2", e.c.Limit())
	}
	if n := len(e.pods()); n != 3 {
		t.Errorf("pods = %d, want 3: lowering the limit must not delete Pods", n)
	}
	if e.c.Capacity("a-pr") != 0 {
		t.Errorf("a-pr capacity = %d, want 0: no new grants above the limit", e.c.Capacity("a-pr"))
	}
}

func TestStaleUsageFallsBackToMin(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	e.now = t0.Add(time.Hour) // the sample is now far older than MaxAge
	e.c.RefreshLimit(context.Background())
	if e.c.Limit() != 2 {
		t.Fatalf("limit = %d, want Min", e.c.Limit())
	}
}

func TestBusyCPUStepsTheLimitDownOneAtATime(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	for i := 0; i < 5; i++ {
		e.settle()
	}
	e.usage.set(50, 95) // enough memory, CPU 95%: minus 1 per reading
	e.c.RefreshLimit(context.Background())
	if e.c.Limit() != 4 {
		t.Fatalf("limit = %d, want 4", e.c.Limit())
	}
	e.c.RefreshLimit(context.Background())
	if e.c.Limit() != 3 {
		t.Fatalf("limit = %d, want 3", e.c.Limit())
	}
	e.usage.set(50, 10) // recovered: plus 1 per reading
	e.c.RefreshLimit(context.Background())
	if e.c.Limit() != 4 {
		t.Fatalf("limit = %d, want 4", e.c.Limit())
	}
}

func TestUnreadableUsageFallsBackToMinAndIsLogged(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	for i := 0; i < 5; i++ {
		e.settle()
	}
	if !strings.Contains(e.logs.String(), `"event":"capacity_limit","from":4,"to":5,"usage_ok":true`) {
		t.Fatalf("the climb must log capacity_limit with usage_ok\n%s", e.logs)
	}
	e.usage.fail(errors.New("kubelet returned status 403 Forbidden"))
	e.c.RefreshLimit(context.Background())
	if e.c.Limit() != 2 {
		t.Fatalf("limit = %d, want Min", e.c.Limit())
	}
	if !strings.Contains(e.logs.String(), `"event":"capacity_limit","from":5,"to":2,"usage_ok":false`) {
		t.Fatalf("the drop must log usage_ok false\n%s", e.logs)
	}
	if strings.Contains(e.logs.String(), "psi") {
		t.Fatalf("no event may still say psi\n%s", e.logs)
	}
}

func TestRestartCountsExistingPodsAndCreatesNothingBeforeReconcile(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5) // slot limit starts at 2, hard max 5
	for _, n := range []string{"a-push-old1", "a-push-old2"} {
		if err := kube.NewPodClient(e.cs, ns).CreateRunner(context.Background(), kube.RunnerParams{
			PodName: n, ScaleSetName: "a-push", Image: "runner:test", JITConfig: "x", Repo: "o/a",
		}); err != nil {
			t.Fatal(err)
		}
	}
	e.src.SetInitial(1, source.Stats{TotalAssignedJobs: 3, TotalRunningJobs: 2})

	// Before Setup nothing may be created, even though stats are known.
	e.c.Settle(context.Background())
	if n := len(e.pods()); n != 2 {
		t.Fatalf("pods before reconcile = %d, want the 2 old ones", n)
	}

	e.setup()
	e.src.SetQueued("o/a", []source.QueuedJob{queued("o/a", 1, "a-pr", t0)})
	e.settle()
	if e.c.Capacity("a-pr") != 0 {
		t.Error("the three assigned jobs must use up the slot limit")
	}
	// The slot limit gates new grants, not Pods for jobs GitHub already
	// assigned, so the third assigned job still gets its Pod (below the hard max).
	if n := len(e.pods()); n != 3 {
		t.Errorf("pods after reconcile = %d, want 3 (one per assigned job)", n)
	}
}

func TestSessionConflictBacksOffAndRetriesWithAnEventEachTime(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	conflict := fmt.Errorf("%w: boom", source.ErrSessionConflict)
	e.src.SessionErrs = []error{conflict, conflict, conflict}
	e.setup()
	if got := strings.Count(e.logs.String(), `"event":"session_conflict_retry"`); got != 3 {
		t.Fatalf("retry events = %d, want 3\n%s", got, e.logs)
	}
	if len(e.slept) != 3 || e.slept[0] != 5*time.Second || e.slept[1] != 10*time.Second || e.slept[2] != 20*time.Second {
		t.Fatalf("backoff = %v, want 5s 10s 20s", e.slept)
	}
	if e.src.Session(1) == nil || e.src.Session(2) == nil {
		t.Fatal("sessions should be open after the retries")
	}
}

func TestSessionOpenStopsWhenContextEnds(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 2)
	e.src.SessionErrs = []error{errors.New("x")}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if err := e.c.Setup(ctx); err == nil {
		t.Fatal("Setup must fail when the context is already done")
	}
}

func TestPodCreatedOnlyForTheAssignedJobsWithoutOne(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	e.message("a-pr", 2, 0)
	e.message("a-pr", 2, 0) // the same assignment seen again
	e.c.Settle(context.Background())
	if n := len(e.pods()); n != 2 {
		t.Fatalf("pods = %d, want 2", n)
	}
	if n := len(e.src.JITNames); n != 2 {
		t.Fatalf("JIT configs generated = %d, want 2", n)
	}
	for _, p := range e.pods() {
		if p.Labels["gh-self-runner/scale-set"] != "a-pr" {
			t.Errorf("pod %s label = %v", p.Name, p.Labels)
		}
	}
	e.message("a-pr", 1, 0) // fewer assigned than Pods creates nothing
	if n := len(e.pods()); n != 2 {
		t.Fatalf("pods = %d after assigned dropped, want 2", n)
	}
}

func TestPodsCarryTheConfiguredAppArmorProfile(t *testing.T) {
	for _, profile := range []string{"", config.RunnerAppArmorProfile} {
		e := newEnvProfile(t, []string{"o/a"}, 2, 5, nil, profile)
		e.setup()
		e.message("a-pr", 1, 0)
		e.c.Settle(context.Background())
		pods := e.pods()
		if len(pods) != 1 {
			t.Fatalf("profile %q: pods = %d, want 1", profile, len(pods))
		}
		aa := pods[0].Spec.SecurityContext.AppArmorProfile
		if profile == "" {
			if aa != nil {
				t.Errorf("no profile configured, pod has %+v", aa)
			}
			continue
		}
		if aa == nil || aa.Type != corev1.AppArmorProfileTypeLocalhost || aa.LocalhostProfile == nil || *aa.LocalhostProfile != profile {
			t.Errorf("pod appArmorProfile = %+v, want Localhost %q", aa, profile)
		}
		if csc := pods[0].Spec.Containers[0].SecurityContext; csc.AppArmorProfile != nil {
			t.Errorf("container appArmorProfile = %+v, want nil", csc.AppArmorProfile)
		}
	}
}

func TestNoAssignmentNoPod(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	e.message("a-pr", 0, 0)
	if n := len(e.pods()); n != 0 {
		t.Fatalf("pods = %d, want 0", n)
	}
}

func TestPodCreateFailureIsRetriedNextRoundWithoutDuplicates(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	e.src.JITErr = errors.New("jit down")
	e.message("a-pr", 1, 0)
	if len(e.pods()) != 0 || !strings.Contains(e.logs.String(), "pod_create_failed") {
		t.Fatalf("expected a logged failure and no Pod\n%s", e.logs)
	}
	e.src.JITErr = nil
	e.c.Settle(context.Background())
	e.c.Settle(context.Background())
	if n := len(e.pods()); n != 1 {
		t.Fatalf("pods = %d, want exactly 1", n)
	}
}

func TestCompletedJobDeletesItsPod(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	e.message("a-pr", 1, 0)
	name := e.pods()[0].Name
	e.message("a-pr", 0, 0, name)
	if n := len(e.pods()); n != 0 {
		t.Fatalf("pods = %d, want 0 after JobCompleted", n)
	}
}

func TestCompletedForAnUnknownRunnerDeletesNothing(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	e.message("a-pr", 1, 0)
	e.message("a-push", 0, 0, e.pods()[0].Name) // right name, wrong scale set
	e.message("a-pr", 1, 0, "someone-elses-runner")
	if n := len(e.pods()); n != 1 {
		t.Fatalf("pods = %d, want 1", n)
	}
}

func TestFinishedPodsAreCleanedUp(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	e.message("a-pr", 1, 0)
	p := e.pods()[0]
	p.Status.Phase = corev1.PodSucceeded
	if _, err := e.cs.CoreV1().Pods(ns).UpdateStatus(context.Background(), &p, metav1.UpdateOptions{}); err != nil {
		t.Fatal(err)
	}
	e.message("a-pr", 0, 0) // the completion message was lost; stats say nothing is assigned
	if n := len(e.pods()); n != 0 {
		t.Fatalf("pods = %d, want the finished Pod removed", n)
	}
}

func TestAssignedButNotStartedJobIsNotQueuedAgain(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 3, 3)
	e.setup()
	e.message("a-pr", 1, 0) // job 1 assigned, runner not started: REST still says queued
	e.src.SetQueued("o/a", []source.QueuedJob{queued("o/a", 1, "a-pr", t0)})
	e.settle()
	if got := e.c.Capacity("a-pr"); got != 1 {
		t.Fatalf("capacity = %d, want 1 (no extra grant for the assigned job)", got)
	}
}

func TestGrantIsKeptUntilAssignedAndNotDoubled(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 3, 3)
	e.setup()
	e.src.SetQueued("o/a", []source.QueuedJob{queued("o/a", 1, "a-pr", t0)})
	e.settle()
	e.settle() // GitHub has not reacted yet
	if got := e.c.Capacity("a-pr"); got != 1 {
		t.Fatalf("capacity = %d after two rounds, want 1", got)
	}
	e.message("a-pr", 1, 0) // assigned now: held=1, grant consumed
	if got := e.c.Capacity("a-pr"); got != 1 {
		t.Fatalf("capacity = %d after assignment, want 1", got)
	}
}

func TestGrantIsDroppedWhenTheJobLeavesTheQueue(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 3, 3)
	e.setup()
	e.src.SetQueued("o/a", []source.QueuedJob{queued("o/a", 1, "a-pr", t0)})
	e.settle()
	e.src.SetQueued("o/a", nil) // cancelled
	e.settle()
	if got := e.c.Capacity("a-pr"); got != 0 {
		t.Fatalf("capacity = %d, want 0 after the job was cancelled", got)
	}
}

func TestDemandReadFailureKeepsThePreviousSnapshot(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 3, 3)
	e.setup()
	e.src.SetQueued("o/a", []source.QueuedJob{queued("o/a", 1, "a-pr", t0)})
	e.settle()
	e.src.QueueErr = errors.New("rate limited")
	e.settle()
	if got := e.c.Capacity("a-pr"); got != 1 {
		t.Fatalf("capacity = %d, want 1 kept", got)
	}
	if !strings.Contains(e.logs.String(), "demand_read_failed") {
		t.Fatal("a failed read must be logged")
	}
}

func TestHardMaxStopsPodCreationWhateverGitHubAssigns(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 7, 7)
	e.setup()
	e.message("a-pr", 11, 0)
	if n := len(e.pods()); n != 7 {
		t.Fatalf("pods = %d, want the configured hard max 7", n)
	}
}

func TestNothingSecretReachesTheLogs(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.src.JIT = "SECRET-JIT-CONFIG-VALUE"
	e.setup()
	e.message("a-pr", 1, 0) // happy path
	// A Secret create that fails with the JIT in its text, like a webhook might echo.
	e.cs.PrependReactor("create", "secrets", func(k8stesting.Action) (bool, runtime.Object, error) {
		return true, nil, errors.New("denied: SECRET-JIT-CONFIG-VALUE")
	})
	e.message("a-pr", 2, 0)
	out := e.logs.String()
	if !strings.Contains(out, "pod_create_failed") {
		t.Fatalf("expected the failure path to run\n%s", out)
	}
	if strings.Contains(out, "SECRET-JIT-CONFIG-VALUE") {
		t.Fatalf("JIT config leaked into the logs:\n%s", out)
	}
	for _, line := range strings.Split(strings.TrimSpace(out), "\n") {
		if !strings.Contains(line, `"event":`) || !strings.Contains(line, `"ts":`) {
			t.Errorf("log line without event and ts: %s", line)
		}
	}
}

func TestNewRejectsBadConfig(t *testing.T) {
	cc := capacity.DefaultConfig()
	for name, cfg := range map[string]Config{
		"no repos":        {Capacity: cc},
		"bad repo":        {Repos: []string{"noslash"}, Capacity: cc},
		"duplicate names": {Repos: []string{"o/a", "p/a"}, Capacity: cc},
		"name too long":   {Repos: []string{"o/" + strings.Repeat("x", 60)}, Capacity: cc},
		"no hard max":     {Repos: []string{"o/a"}, Capacity: capacity.Config{Min: 2}},
	} {
		if _, err := New(cfg, Deps{}); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

func TestScaleSetName(t *testing.T) {
	for _, tc := range []struct{ prefix, repo, kind, want string }{
		{"", "example-org/example-repo", "push", "example-repo-push"},
		{"x-", "o/Demo_Repo.Cli", "pr", "x-demo-repo-cli-pr"},
	} {
		if got := ScaleSetName(tc.prefix, tc.repo, tc.kind); got != tc.want {
			t.Errorf("ScaleSetName(%q,%q,%q) = %q, want %q", tc.prefix, tc.repo, tc.kind, got, tc.want)
		}
	}
}

func TestQuotaRejectionPausesCreationThenResumes(t *testing.T) {
	e := newEnv(t, []string{"o/a"}, 2, 5)
	e.setup()
	e.cs.PrependReactor("create", "pods", func(k8stesting.Action) (bool, runtime.Object, error) {
		return true, nil, apierrors.NewForbidden(schema.GroupResource{Resource: "pods"}, "x", errors.New("exceeded quota: ci"))
	})
	e.message("a-pr", 1, 0)
	e.c.Settle(context.Background())
	if n := len(e.src.JITNames); n != 1 {
		t.Fatalf("JIT calls = %d, want 1 (paused after the quota rejection)", n)
	}
	e.cs.ReactionChain = e.cs.ReactionChain[1:] // quota frees up
	e.now = e.now.Add(quotaBackoff + time.Second)
	e.c.Settle(context.Background())
	if n := len(e.pods()); n != 1 {
		t.Fatalf("pods = %d, want 1 after the pause", n)
	}
}
