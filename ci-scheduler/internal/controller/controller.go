// Package controller is the listener's main loop. It owns every piece of
// state; the per scale set pollers only hand events over a channel.
//
// How a job gets a runner:
//
//  1. Every scale set polls GitHub with maxCapacity = what it already holds
//     plus the slots granted to it. With 0 GitHub assigns nothing and the job
//     waits in GitHub's queue.
//  2. The waiting jobs come from the REST API and go into a sched.Queue. Each
//     free slot (limit minus everything already held) is given to the job
//     the queue picks, by raising that scale set's maxCapacity by one.
//  3. When a scale set reports more assigned jobs than it has runner Pods,
//     the difference is created as JIT runner Pods. A Pod that finished stays
//     until GitHub stops counting its job, so one assignment never gets a
//     second Pod just because the first one exited. A Pod that Failed (or hung
//     in Pending) is replaced with a growing delay, and only a few times.
package controller

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"math/rand/v2"
	"slices"
	"strings"
	"time"

	corev1 "k8s.io/api/core/v1"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/capacity"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/job"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/kube"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/nodeusage"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/sched"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/source"
)

const (
	scaleSetLabel = "gh-self-runner/scale-set"
	// maxScaleSetName keeps the name usable as a label value and leaves room for
	// the "-xxxxx" Pod name suffix inside 63 characters (the Pod hostname).
	maxScaleSetName = 57

	// podRetryBackoff is the wait before replacing a scale set's first failed
	// Pod; it doubles with every further failure in a row.
	podRetryBackoff = 30 * time.Second
	// maxPodFailures is how many failed Pods in a row a scale set gets replaced
	// for. The streak ends when a runner starts a job or GitHub counts no job.
	maxPodFailures = 3
	// pendingTimeout is how long a scheduled Pod may stay Pending (for example
	// waiting for a jit Secret that was never created) before it is reclaimed.
	// A Pod the scheduler cannot place yet is not timed out: it waits for room.
	pendingTimeout = 10 * time.Minute
	// unschedulableReport is how often a Pod that still has no room is
	// reported (pod_unschedulable), so a Pod that can never be placed is seen.
	unschedulableReport = 30 * time.Minute
	// slotsReport is the longest gap between two repo_slots events of a repo,
	// so a dashboard window always has a value even when nothing changes.
	slotsReport = time.Minute
	// demandMaxAge is how long the last good REST read of a repo is trusted.
	// Past that its jobs count as gone: granting slots for jobs we can no
	// longer see would leave them reserved for nothing.
	demandMaxAge = 5 * time.Minute

	maxOpenAttempts = 3 // session opens that fail for a reason waiting will not fix
)

// Config is what the controller needs beyond its dependencies.
type Config struct {
	Repos  []string // owner/name
	Prefix string   // scale set name prefix
	Image  string   // runner image
	// AppArmorProfile is the Localhost profile set on runner Pods; "" sets none.
	AppArmorProfile string
	Owner           string // session owner id, e.g. the listener Pod name
	MaxWait         time.Duration
	Capacity        capacity.Config
	// RepoMax caps the slots one repo (both its scale sets) holds at once. A
	// repo without an entry is only bounded by the pool limit.
	RepoMax map[string]int
}

// UsageReader reads the node's memory and CPU usage.
type UsageReader interface {
	Read(ctx context.Context) nodeusage.Sample
}

// Deps are the controller's collaborators. Now, Sleep and NewName have
// defaults, so tests only set what they control.
type Deps struct {
	Source  source.Source
	Pods    kube.PodClient
	Usage   UsageReader
	Log     *slog.Logger
	Now     func() time.Time
	Sleep   func(ctx context.Context, d time.Duration) error
	NewName func(scaleSet string) string
	// Jitter spreads a retry delay; the default is +-20%.
	Jitter func(d time.Duration) time.Duration
}

type setState struct {
	ss     source.ScaleSet
	prio   job.Priority
	kind   string // "push" or "pr"
	sess   source.Session
	stats  source.Stats
	grants int

	// failures counts the Pods in a row that ended Failed or stuck Pending;
	// no replacement is created before retryAt.
	failures int
	retryAt  time.Time

	// lastPollOK is when poll_ok was last logged (zero: never).
	lastPollOK time.Time
	// pending holds the jobs assigned to this scale set that no runner has
	// started or finished yet, by job ID.
	pending map[string]*assignment
}

// Controller is not safe for concurrent use; Run is the only goroutine that
// touches it.
type Controller struct {
	cfg  Config
	deps Deps

	sets       []*setState
	byID       map[setKey]*setState
	q          *sched.Queue
	inQueue    map[sched.Key]struct{}
	queued     map[string][]source.QueuedJob // by repo, last successful REST read
	queuedAt   map[string]time.Time          // by repo, when that read happened
	pods       []corev1.Pod
	limit      int
	reconciled bool
	// quotaUntil pauses Pod creation after the API server refused one for quota.
	quotaUntil time.Time
	// capped holds the repos already reported at their cap; the next report
	// waits until the repo drops below it.
	capped map[string]bool
	// unschedReports counts the pod_unschedulable events per Pod name.
	unschedReports map[string]int
	// slots is the last repo_slots event per repo.
	slots map[string]slotsEvent
}

type slotsEvent struct {
	held, cap, limit int
	at               time.Time
}

// ScaleSetName returns the scale set name for a repo and kind ("push" or
// "pr"). It is also the runs-on label workflows use.
func ScaleSetName(prefix, repo, kind string) string {
	return job.ScaleSetName(prefix, repo, kind)
}

// New validates the config and returns a Controller.
func New(cfg Config, deps Deps) (*Controller, error) {
	if len(cfg.Repos) == 0 {
		return nil, errors.New("no repos configured")
	}
	if cfg.Capacity.Max < 1 {
		return nil, errors.New("hard max (capacity max) must be at least 1")
	}
	if deps.Log == nil {
		deps.Log = slog.New(slog.DiscardHandler)
	}
	if deps.Now == nil {
		deps.Now = time.Now
	}
	if deps.Sleep == nil {
		deps.Sleep = sleep
	}
	if deps.Jitter == nil {
		deps.Jitter = jitter
	}
	if deps.NewName == nil {
		deps.NewName = randomName
	}
	if cfg.MaxWait <= 0 {
		cfg.MaxWait = sched.DefaultMaxWait
	}
	c := &Controller{
		cfg:      cfg,
		deps:     deps,
		byID:     map[setKey]*setState{},
		q:        sched.NewQueue(cfg.MaxWait),
		inQueue:  map[sched.Key]struct{}{},
		queued:   map[string][]source.QueuedJob{},
		queuedAt: map[string]time.Time{},
		capped:   map[string]bool{},
		// pod_unschedulable reports per Pod
		unschedReports: map[string]int{},
		slots:          map[string]slotsEvent{},
		limit:          min(cfg.Capacity.Min, cfg.Capacity.Max),
	}
	seen := map[string]bool{}
	for _, repo := range cfg.Repos {
		owner, name, ok := strings.Cut(repo, "/")
		if !ok || owner == "" || name == "" {
			return nil, fmt.Errorf("repo %q is not owner/name", repo)
		}
		for _, k := range []struct {
			kind string
			prio job.Priority
		}{{"push", job.PriorityPush}, {"pr", job.PriorityPullRequest}} {
			n := ScaleSetName(cfg.Prefix, repo, k.kind)
			if len(n) > maxScaleSetName || seen[n] {
				return nil, fmt.Errorf("scale set name %q is too long or not unique", n)
			}
			seen[n] = true
			c.sets = append(c.sets, &setState{ss: source.ScaleSet{Repo: repo, Name: n}, prio: k.prio, kind: k.kind})
		}
	}
	return c, nil
}

func (c *Controller) log(event string, attrs ...any) { c.deps.Log.Info(event, attrs...) }

// Limit returns the current global slot limit.
func (c *Controller) Limit() int { return c.limit }

// held is what a scale set already occupies: one slot per runner Pod or per
// job GitHub has assigned to it, whichever is larger.
func (c *Controller) held(s *setState) int {
	return max(c.podCount(s.ss.Name), s.stats.TotalAssignedJobs)
}

func (c *Controller) podCount(name string) int {
	n := 0
	for i := range c.pods {
		if c.pods[i].Labels[scaleSetLabel] == name {
			n++
		}
	}
	return n
}

// occupied is every slot in use or promised, including Pods of scale sets we
// do not know (they still use quota).
func (c *Controller) occupied() int {
	total := 0
	known := 0
	for _, s := range c.sets {
		total += c.held(s) + s.grants
		known += c.podCount(s.ss.Name)
	}
	return total + len(c.pods) - known
}

// Capacity is the maxCapacity the scale set's poller must use: held plus
// grants, clamped so it never goes past what the repo cap and the hard max
// leave after every other scale set's usage. The clamp can fall below the
// jobs GitHub already assigned; that stops further assignments, so a job
// GitHub assigned beyond the capacity it was sent is not refilled when it
// ends.
func (c *Controller) Capacity(name string) int {
	if !c.reconciled {
		return 0
	}
	s := c.setByName(name)
	if s == nil {
		return 0
	}
	own := c.held(s) + s.grants
	repoLeft := c.repoCap(s.ss.Repo) - (c.repoHeld(s.ss.Repo) - own)
	poolLeft := c.cfg.Capacity.Max - (c.occupied() - own)
	return max(0, min(own, repoLeft, poolLeft))
}

// Setup ensures the scale sets exist, opens a session for each and reconciles.
// Nothing is created before it returns nil.
func (c *Controller) Setup(ctx context.Context) error {
	for _, s := range c.sets {
		ss, err := c.deps.Source.EnsureScaleSet(ctx, s.ss.Repo, s.ss.Name)
		if err != nil {
			return err
		}
		s.ss = ss
		c.byID[setKey{repo: ss.Repo, id: ss.ID}] = s
	}
	for _, s := range c.sets {
		sess, err := c.openSession(ctx, s)
		if err != nil {
			return err
		}
		s.sess = sess
		s.stats = sess.Initial()
	}
	return c.reconcile(ctx)
}

// openSession retries until it succeeds or ctx ends. A 409 means the previous
// listener's session has not expired yet, so waiting is the fix. Any other
// error (bad token, missing scale set) will not fix itself, so after
// maxOpenAttempts of them it gives up and the process exits.
func (c *Controller) openSession(ctx context.Context, s *setState) (source.Session, error) {
	delay := 5 * time.Second
	other := 0
	for attempt := 1; ; attempt++ {
		sess, err := c.deps.Source.OpenSession(ctx, s.ss, c.cfg.Owner)
		if err == nil {
			return sess, nil
		}
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		event := "session_open_failed"
		if errors.Is(err, source.ErrSessionConflict) {
			event = "session_conflict_retry"
		} else if other++; other >= maxOpenAttempts {
			c.log("session_open_giving_up", "scale_set", s.ss.Name, "attempts", other, "error", err.Error())
			return nil, fmt.Errorf("open session for %s: giving up after %d attempts: %w", s.ss.Name, other, err)
		}
		c.log(event, "scale_set", s.ss.Name, "attempt", attempt, "retry_in", delay.String(), "error", err.Error())
		if serr := c.deps.Sleep(ctx, delay); serr != nil {
			return nil, serr
		}
		delay = min(delay*2, 30*time.Second)
	}
}

// reconcile counts the Pods already running and the sessions' initial
// statistics before anything is created.
func (c *Controller) reconcile(ctx context.Context) error {
	if err := c.refreshPods(ctx); err != nil {
		return err
	}
	c.reconciled = true
	for _, s := range c.sets {
		c.log("reconciled", append([]any{"scale_set", s.ss.Name, "pods", c.podCount(s.ss.Name)}, statsAttrs(s.stats)...)...)
	}
	return nil
}

func (c *Controller) refreshPods(ctx context.Context) error {
	pods, err := c.deps.Pods.ListRunnerPods(ctx)
	if err != nil {
		return err
	}
	c.pods = pods
	return nil
}

// RefreshLimit reads node usage and adjusts the pool-wide slot limit. Lowering the limit does not delete Pods; it only stops handing out new slots.
func (c *Controller) RefreshLimit(ctx context.Context) {
	s := c.deps.Usage.Read(ctx)
	next := capacity.Next(c.limit, capacity.Sample{
		MemoryAvailablePercent: s.MemoryAvailablePercent, CPUUsedPercent: s.CPUUsedPercent, Err: s.Err, At: s.At,
	}, c.cfg.Capacity, c.deps.Now())
	if next != c.limit {
		c.log("capacity_limit", "from", c.limit, "to", next, "usage_ok", s.Err == nil)
	}
	c.limit = next
}

// RefreshDemand reads the waiting jobs of every repo and rebuilds the queue.
// A failed read keeps the previous snapshot for that repo, but only for
// demandMaxAge; after that the repo counts as having no waiting jobs.
func (c *Controller) RefreshDemand(ctx context.Context) {
	now := c.deps.Now()
	for _, repo := range c.cfg.Repos {
		jobs, err := c.deps.Source.ListQueuedJobs(ctx, repo)
		if err != nil {
			event := "demand_read_failed"
			if errors.Is(err, source.ErrRateLimited) {
				event = "demand_rate_limited"
			}
			c.log(event, "repo", repo, "error", err.Error())
			if _, ok := c.queued[repo]; ok && now.Sub(c.queuedAt[repo]) > demandMaxAge {
				c.log("demand_snapshot_expired", "repo", repo, "age_seconds", int(now.Sub(c.queuedAt[repo]).Seconds()))
				delete(c.queued, repo)
				delete(c.queuedAt, repo)
			}
			continue
		}
		c.queued[repo] = jobs
		c.queuedAt[repo] = now
	}
	c.rebuildQueue()
}

// rebuildQueue puts into the queue the jobs that are waiting for a grant.
// GitHub still lists an assigned job as queued until its runner starts, and
// assigns oldest first, so the oldest (assigned but not started) plus (granted
// but not yet assigned) jobs of a scale set are not candidates.
func (c *Controller) rebuildQueue() {
	want := map[sched.Key]sched.Job{}
	for _, s := range c.sets {
		var mine []source.QueuedJob
		for _, j := range c.queued[s.ss.Repo] {
			if slices.Contains(j.Labels, s.ss.Name) {
				mine = append(mine, j)
			}
		}
		slices.SortFunc(mine, func(a, b source.QueuedJob) int {
			if d := a.CreatedAt.Compare(b.CreatedAt); d != 0 {
				return d
			}
			return int(a.JobID - b.JobID)
		})
		unstarted := max(0, s.stats.TotalAssignedJobs-s.stats.TotalRunningJobs)
		mine = mine[min(unstarted, len(mine)):]
		s.grants = min(s.grants, len(mine))
		for _, j := range mine[s.grants:] {
			k := sched.Key{Repo: s.ss.Repo, ScaleSetID: s.ss.ID, RunnerRequestID: j.JobID}
			want[k] = sched.Job{Key: k, Repo: s.ss.Repo, Priority: s.prio, QueuedAt: j.CreatedAt}
		}
	}
	for k := range c.inQueue {
		if _, ok := want[k]; !ok {
			c.q.Remove(k)
			delete(c.inQueue, k)
		}
	}
	for k, j := range want {
		c.q.Add(j)
		c.inQueue[k] = struct{}{}
	}
}

// HandleMessage applies one batch of events from a scale set, then settles.
func (c *Controller) HandleMessage(ctx context.Context, s *setState, m *source.Message) {
	for _, j := range m.Assigned {
		c.trackAssigned(s, j.JobID)
	}
	if m.Stats != nil {
		// The ADR-0003 spike saw repository-level scale sets report no
		// waiting job at all, so an available job means GitHub changed.
		if m.Stats.TotalAvailableJobs > 0 && s.stats.TotalAvailableJobs == 0 {
			c.log("jobs_available", "scale_set", s.ss.Name, "available", m.Stats.TotalAvailableJobs)
		}
		if d := m.Stats.TotalAssignedJobs - s.stats.TotalAssignedJobs; d > 0 {
			s.grants = max(0, s.grants-d)
		}
		s.stats = *m.Stats
		if s.stats.TotalAssignedJobs == 0 {
			s.pending = nil
			s.endFailureStreak()
		}
	}
	if len(m.Started) > 0 {
		s.endFailureStreak() // a runner really took a job: Pods work
	}
	for _, j := range m.Started {
		delete(s.pending, j.JobID)
		c.log("job_started", "scale_set", s.ss.Name, "runner", j.RunnerName, "job_id", j.JobID)
	}
	for _, j := range m.Completed {
		delete(s.pending, j.JobID)
		c.log("job_completed", "scale_set", s.ss.Name, "runner", j.RunnerName, "job_id", j.JobID, "result", j.Result)
		c.deleteRunnerPod(ctx, s, j.RunnerName)
	}
	c.Settle(ctx)
}

// deleteRunnerPod deletes the Pod of a finished runner, but only if it is a
// runner Pod of this scale set; runner names come from GitHub.
func (c *Controller) deleteRunnerPod(ctx context.Context, s *setState, name string) {
	if name == "" {
		return
	}
	for i := range c.pods {
		if c.pods[i].Name == name && c.pods[i].Labels[scaleSetLabel] == s.ss.Name {
			if err := c.deps.Pods.DeletePod(ctx, name); err != nil {
				c.log("pod_delete_failed", "pod", name, "error", err.Error())
			}
			return
		}
	}
}

// Settle brings Pods and grants in line with the current state: reclaim
// finished and stuck Pods, create Pods for assigned jobs, then hand out free
// slots.
func (c *Controller) Settle(ctx context.Context) {
	if !c.reconciled {
		return
	}
	if err := c.refreshPods(ctx); err != nil {
		c.log("pod_list_failed", "error", err.Error())
		return
	}
	c.reclaimPods(ctx)
	c.createMissingPods(ctx)
	c.allocate()
}

func (s *setState) endFailureStreak() {
	s.failures, s.retryAt = 0, time.Time{}
}

func (c *Controller) recordFailure(s *setState) {
	s.failures++
	s.retryAt = c.deps.Now().Add(podRetryBackoff << (s.failures - 1))
	if s.failures == maxPodFailures {
		c.log("pod_retries_exhausted", "scale_set", s.ss.Name, "failures", s.failures,
			"hint", "no more Pods until a runner starts a job or GitHub counts no job for this scale set")
	}
}

func (c *Controller) setByName(name string) *setState {
	for _, s := range c.sets {
		if s.ss.Name == name {
			return s
		}
	}
	return nil
}

// reclaimPods deletes Pods that no longer do anything useful:
//
//   - Failed Pods, which count as a failure of their scale set (backoff);
//   - Pending Pods older than pendingTimeout, same, because a Pod whose jit
//     Secret never got created waits forever and holds a slot;
//   - Succeeded Pods, but only once GitHub counts fewer jobs than the scale
//     set has Pods. Until then the Pod is the record that this assignment
//     already had its runner, and deleting it would start a second one.
func (c *Controller) reclaimPods(ctx context.Context) {
	now := c.deps.Now()
	left := map[string]int{}
	changed := false
	for i := range c.pods {
		p := &c.pods[i]
		if p.DeletionTimestamp != nil {
			continue
		}
		name := p.Labels[scaleSetLabel]
		s := c.setByName(name)
		failure := false
		switch p.Status.Phase {
		case corev1.PodFailed:
			failure = true
		case corev1.PodPending:
			if unschedulable(p) {
				// Still waiting for room. Only a Pod GitHub no longer has a job
				// for goes (the job was cancelled); that is not a failure.
				if s != nil {
					if _, ok := left[name]; !ok {
						left[name] = c.podCount(name)
					}
					if left[name] > s.stats.TotalAssignedJobs {
						if err := c.deps.Pods.DeletePod(ctx, p.Name); err != nil {
							c.log("pod_delete_failed", "pod", p.Name, "error", err.Error())
							continue
						}
						changed = true
						left[name]--
						c.log("pod_unschedulable_released", "scale_set", name, "pod", p.Name)
						continue
					}
				}
				c.reportUnschedulable(p, name, now)
				continue
			}
			since := pendingSince(p)
			if since.IsZero() || now.Sub(since) < pendingTimeout {
				continue
			}
			failure = true
		case corev1.PodSucceeded:
			if s != nil {
				if _, ok := left[name]; !ok {
					left[name] = c.podCount(name)
				}
				if left[name] <= s.stats.TotalAssignedJobs {
					continue
				}
			}
		default:
			continue
		}
		if err := c.deps.Pods.DeletePod(ctx, p.Name); err != nil {
			c.log("pod_delete_failed", "pod", p.Name, "error", err.Error())
			continue
		}
		changed = true
		if s != nil {
			left[name]--
		}
		if failure {
			event := "pod_failed_reclaimed"
			if p.Status.Phase == corev1.PodPending {
				event = "pod_pending_reclaimed"
			}
			c.log(event, "scale_set", name, "pod", p.Name)
			if s != nil {
				c.recordFailure(s)
			}
		}
	}
	for name := range c.unschedReports {
		if !slices.ContainsFunc(c.pods, func(p corev1.Pod) bool { return p.Name == name }) {
			delete(c.unschedReports, name)
		}
	}
	if changed {
		if err := c.refreshPods(ctx); err != nil {
			c.log("pod_list_failed", "error", err.Error())
		}
	}
}

// unschedulable reports a Pod the scheduler has no room for yet.
func unschedulable(p *corev1.Pod) bool {
	for _, cond := range p.Status.Conditions {
		if cond.Type == corev1.PodScheduled {
			return cond.Status == corev1.ConditionFalse && cond.Reason == corev1.PodReasonUnschedulable
		}
	}
	return false
}

// pendingSince is when a Pending Pod started waiting on something other than
// room: when it was scheduled, or its creation if that is unknown.
func pendingSince(p *corev1.Pod) time.Time {
	for _, cond := range p.Status.Conditions {
		if cond.Type == corev1.PodScheduled && cond.Status == corev1.ConditionTrue && !cond.LastTransitionTime.IsZero() {
			return cond.LastTransitionTime.Time
		}
	}
	return p.CreationTimestamp.Time
}

// reportUnschedulable logs pod_unschedulable once per unschedulableReport the
// Pod has waited. The Pod keeps its slot and is never reclaimed for this.
func (c *Controller) reportUnschedulable(p *corev1.Pod, scaleSet string, now time.Time) {
	created := p.CreationTimestamp.Time
	if created.IsZero() {
		return
	}
	waited := now.Sub(created)
	if n := int(waited / unschedulableReport); n > c.unschedReports[p.Name] {
		c.unschedReports[p.Name] = n
		c.log("pod_unschedulable", "scale_set", scaleSet, "pod", p.Name, "pending_seconds", int(waited.Seconds()))
	}
}

// quotaBackoff is how long creation pauses after a quota rejection.
const quotaBackoff = 30 * time.Second

func (c *Controller) createMissingPods(ctx context.Context) {
	now := c.deps.Now()
	if now.Before(c.quotaUntil) {
		return
	}
	created := false
	for _, s := range c.sets {
		if s.failures >= maxPodFailures || now.Before(s.retryAt) {
			continue
		}
		for need := s.stats.TotalAssignedJobs - c.podCount(s.ss.Name); need > 0; need-- {
			if len(c.pods) >= c.cfg.Capacity.Max {
				c.log("pod_create_blocked", "scale_set", s.ss.Name, "reason", "hard max reached", "pods", len(c.pods))
				break
			}
			name := c.deps.NewName(s.ss.Name)
			if err := c.createPod(ctx, s, name); err != nil {
				quota := kube.IsQuotaRejected(err)
				c.log("pod_create_failed", "scale_set", s.ss.Name, "pod", name, "quota_rejected", quota, "error", err.Error())
				if quota {
					c.quotaUntil = c.deps.Now().Add(quotaBackoff)
					if created {
						_ = c.refreshPods(ctx)
					}
					return
				}
				break
			}
			c.log("pod_created", "scale_set", s.ss.Name, "pod", name)
			created = true
			c.pods = append(c.pods, corev1.Pod{})
			c.pods[len(c.pods)-1].Name = name
			c.pods[len(c.pods)-1].Labels = map[string]string{scaleSetLabel: s.ss.Name}
		}
	}
	if created {
		// Replace the placeholders with what the API server really has.
		if err := c.refreshPods(ctx); err != nil {
			c.log("pod_list_failed", "error", err.Error())
		}
	}
}

func (c *Controller) createPod(ctx context.Context, s *setState, name string) error {
	jit, err := c.deps.Source.GenerateJIT(ctx, s.ss, name)
	if err != nil {
		return err
	}
	return c.deps.Pods.CreateRunner(ctx, kube.RunnerParams{
		PodName:         name,
		ScaleSetName:    s.ss.Name,
		Image:           c.cfg.Image,
		AppArmorProfile: c.cfg.AppArmorProfile,
		JITConfig:       jit,
		Repo:            s.ss.Repo,
		Event:           s.kind,
	})
}

// repoHeld is what a repo uses: held plus granted slots of its scale sets.
func (c *Controller) repoHeld(repo string) int {
	n := 0
	for _, s := range c.sets {
		if s.ss.Repo == repo {
			n += c.held(s) + s.grants
		}
	}
	return n
}

// repoFull reports a repo that holds its RepoMax slots or more.
func (c *Controller) repoFull(repo string) bool {
	limit, ok := c.cfg.RepoMax[repo]
	return ok && c.repoHeld(repo) >= limit
}

// allocate gives every free slot to the job the queue picks, skipping repos
// at their cap. A free slot no other repo wants stays empty.
func (c *Controller) allocate() {
	notFull := func(repo string) bool { return !c.repoFull(repo) }
	free := c.limit - c.occupied()
	hadFree := free > 0
	for ; free > 0; free-- {
		j, ok := c.q.PickAllowed(c.deps.Now(), notFull)
		if !ok {
			break
		}
		c.q.Commit(j.Key)
		delete(c.inQueue, j.Key)
		s := c.byID[setKey{repo: j.Key.Repo, id: j.Key.ScaleSetID}]
		s.grants++
		c.log("slot_granted", "repo", j.Repo, "scale_set", s.ss.Name, "job_id", j.Key.RunnerRequestID,
			"priority", int(j.Priority), "queue_seconds", int(c.deps.Now().Sub(j.QueuedAt).Seconds()))
	}
	c.reportCapped(hadFree)
	c.reportSlots()
}

// repoCap is a repo's RepoMax, or the hard max when it has none.
func (c *Controller) repoCap(repo string) int {
	if limit, ok := c.cfg.RepoMax[repo]; ok {
		return limit
	}
	return c.cfg.Capacity.Max
}

// reportSlots logs repo_slots for every repo whose numbers changed, and at
// least once per slotsReport, for the per-repo panel of the CI dashboard.
func (c *Controller) reportSlots() {
	now := c.deps.Now()
	for _, repo := range c.cfg.Repos {
		ev := slotsEvent{held: c.repoHeld(repo), cap: c.repoCap(repo), limit: c.limit, at: now}
		last, ok := c.slots[repo]
		if ok && last.held == ev.held && last.cap == ev.cap && last.limit == ev.limit && now.Sub(last.at) < slotsReport {
			continue
		}
		c.slots[repo] = ev
		c.log("repo_slots", "repo", repo, "held", ev.held, "cap", ev.cap, "limit", ev.limit)
	}
}

// reportCapped logs slot_repo_capped once each time a repo with waiting jobs
// is at its cap in a round that had a free slot to hand out.
func (c *Controller) reportCapped(hadFree bool) {
	waiting := map[string]bool{}
	for k := range c.inQueue {
		waiting[k.Repo] = true
	}
	for _, repo := range c.cfg.Repos {
		if !c.repoFull(repo) {
			delete(c.capped, repo)
			continue
		}
		if !hadFree || !waiting[repo] || c.capped[repo] {
			continue
		}
		c.capped[repo] = true
		c.log("slot_repo_capped", "repo", repo, "held", c.repoHeld(repo), "cap", c.cfg.RepoMax[repo])
	}
}

// setKey identifies a scale set. GitHub numbers repo-level scale sets per
// repo, so the ID alone repeats across repos.
type setKey struct {
	repo string
	id   int
}

// jitter returns d spread by +-20% so restarts of many listeners do not line up.
func jitter(d time.Duration) time.Duration {
	if d <= 0 {
		return d
	}
	return d*8/10 + rand.N(d*4/10+1)
}

func sleep(ctx context.Context, d time.Duration) error {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-t.C:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}
