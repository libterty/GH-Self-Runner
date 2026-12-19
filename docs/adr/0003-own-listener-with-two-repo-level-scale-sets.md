---
status: "accepted"
date: 2026-12-14
outcome: "The CI runner moves to our own listener (built on actions/scaleset, no ARC) that manages two repository-level scale sets per repository (<repo>-push, <repo>-pr), orders work through each scale set's capacity (push before PR), reads queued demand over REST, and runs ephemeral JIT runners, one Pod per job; the listener uses a fine-grained PAT created by a repository admin and kept in the cluster, which reverses ADR-0002's 'no PAT in the cluster'."
notes: "The PAT needs Administration write and Actions read and is tied to its creator's personal account, so CI stops when that person leaves or the PAT expires; a listener restarted without closing its session cannot open a session for about 75 seconds; reading the queue over REST uses the PAT's rate limit; which job in a scale set runs first is GitHub's choice and out of the listener's control."
---
**English** | [繁體中文](./0003-own-listener-with-two-repo-level-scale-sets.zh-TW.md)

# The CI runner is managed by our own listener with two repository-level scale sets per repository, ordered by capacity, with the PAT in the cluster

> Provenance: this ADR was carried over from another private repository. Its original context is that repository (a host that also runs other production services), not this one. The decision and its reasoning are kept as written; only the company, host and repository names were replaced with neutral wording, and the ADR numbers were changed to this repository's numbers. The PRDs, issues, reports, file paths and ADRs that were not carried over live in the original repository and may not exist here. For the current state of this repository, see [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md).

## Context and Problem Statement

[ADR-0002](0002-ci-runner-as-resident-pods-in-k3s.md) gave every repository a set of resident runner Pods and kept every credential that can manage the repository out of the cluster. On 2026-12-10, 4 pull requests of one served repository queued behind 1 runner and CI went from about 6 minutes to 21–26 minutes, while the other repositories' runners sat idle; jobs on resident runners were not isolated from each other either. The original repository's PRD `2026-12-12-ci-runner-scheduler` asked for three repositories to share at most 5 runners, for main's jobs to run first, and for runners to be thrown away after use.

The PRD's original design assumed that, after receiving `JobAvailable`, the listener could pick a job and then acquire it. The 2026-12-14 spike (not committed) disproved that assumption: when a repository-level scale set has a capacity above 0, GitHub assigns jobs to the scale set directly and sends no `JobAvailable`; when the capacity is 0, it sends nothing at all, and not even the session statistics show that a job is waiting.

What has to be decided: who asks GitHub for runners, how push can come before PR, where the queued demand is learned from, and whether the cluster may hold a credential that can manage the repositories' runners.

## Decision Drivers

* Three repositories share one global limit (at most 5 runners), not 5 each.
* Push jobs must get a freed runner before PR jobs; within one level, repositories take turns.
* One runner Pod per job, deleted after the job, so jobs do not share `_work`.
* No organization-level permissions and no GitHub App, only repository admin permissions (the spike confirmed that a repository admin's token can create repository-level scale sets).
* The host does not connect to a registry, so the fewer components in the cluster the better; ARC's controller, CRDs and images would all have to be packaged, upgraded and monitored.
* GitHub decides which job inside a scale set gets assigned; the listener can only control each scale set's capacity.

## Considered Options

* Our own listener with two repository-level scale sets per repository (`<repo>-push`, `<repo>-pr`), ordered by capacity, with queued demand read over REST
* Our own listener with one scale set per repository, picking a job from `JobAvailable` and then acquiring it (the PRD's original design)
* No scale sets: every job's `runs-on` carries a dedicated label, and the listener polls the queued jobs and uses `generate-jitconfig` to create a runner carrying only that label (the PRD's fallback)
* ARC (Actions Runner Controller), one runner scale set per repository
* Keep ADR-0002's resident StatefulSets and only adjust the number of Pods

## Decision Outcome

Chosen option: "our own listener with two repository-level scale sets per repository, ordered by capacity, with queued demand read over REST", because under the assignment behavior measured in the spike it is the only option that achieves the global limit, push priority and turn-taking between repositories without changing every job's `runs-on`.

* **Our own listener, not ARC**: talking to GitHub (creating scale sets, the message session, long polling, JIT configs) uses the official `actions/scaleset` Go client; the listener itself only does slot allocation, Pod creation and deletion, and reconciliation. ARC counts the limit separately for each scale set, so it cannot do a global 5 across repositories or an order between them.
* **Two scale sets per repository**: a workflow's `runs-on` picks `<repo>-push` or `<repo>-pr` from `github.event_name`. GitHub decides which job in a scale set runs first, so the only way to put push before PR is to put them in different scale sets and let the listener decide which one's capacity a free slot goes to. There are only two priority levels, with no separate level for releases: each repository's release process is different (decided on 2026-12-14).
* **Order through capacity**: a scale set's capacity is the number it already occupies plus the slots the listener just gave it; when it gives no slots, the jobs stay queued on GitHub. After GitHub assigns jobs, the listener creates as many JIT runner Pods as `TotalAssignedJobs` exceeds the existing runner Pods.
* **Read demand over REST**: a scale set with capacity 0 does not tell the listener that jobs are waiting, so the listener regularly reads each repository's queued jobs through the REST API, matches them to scale sets by label, and then decides who gets the slots.
* **Ephemeral JIT runners**: each Pod carries one JIT config, deregisters from GitHub after one job, and the listener deletes the Pod.
* **PAT in the cluster**: the listener uses a fine-grained PAT created by a repository admin (covering only the three repositories, with Administration write and Actions read), stored in a Secret mounted only into the listener. This reverses ADR-0002's "no PAT or GitHub App private key in the cluster": without a credential that can manage runners, there is no way to register a new runner for every job.

Decisions carried over from ADR-0002: the runner runs only CI, holds no secrets, is repository level, is removed before the repository is made public, uses public DNS, uses a runner image we build into the bundle, and keeps the runner Pod's isolation settings.

ADR-0002 decisions that no longer hold: one resident StatefulSet and PVC per repository, the one-time registration token, no PAT in the cluster, and the daily restart CronJob (already removed in the original repository's #70).

### Consequences

* Good: three repositories share at most 5 runners, so a busy repository can use the idle capacity of the others; adding a repository only adds two scale sets and widens the PAT's scope, without changing the ResourceQuota.
* Good: a push job gets the next free runner first; one runner Pod per job, so jobs do not share a work directory or runner credentials.
* Bad: the cluster holds a fine-grained PAT that can register and delete runners in the three repositories and read Actions data. Whoever gets it can register their own machine as a runner and take CI jobs. The listener can create Pods, so admission must lock down the Pods it creates so that they cannot mount this Secret.
* Bad: the PAT is tied to its creator's personal account. When that person leaves, loses repository admin, or the PAT expires, the listener cannot open a session or issue JIT configs, and CI queues forever. Who creates it, how long it lasts and who renews it must be settled separately.
* Bad: when the listener exits without closing its session (OOM kill, node reboot), it cannot open a session for about 75 seconds after restarting (409 `RunnerScaleSetSessionConflictException`). It must back off and retry, and new jobs queue longer during that time.
* Bad: reading the queue over REST uses the PAT's rate limit (5000 requests per hour for a fine-grained PAT). Each round first lists the queued and running runs and then lists each run's jobs, so the number of requests grows with the number of runs when all three repositories are busy. The polling interval must be set together with the rate limit; when a read fails, the slots stay as they were and no extra runners are opened.
* Bad: which job in a scale set runs first is GitHub's choice and out of the listener's control; the spike did not measure which of two pull requests in the same repository runs first, or the assignment order when several jobs queue at once.
* Bad: every repository's workflows must change how `runs-on` is written. The mapping from event to scale set lives in each repository's workflow, and a mistake raises no error; the job just lands in the other level.

### Confirmation

* The unit tests in `ci-scheduler/` lock the slot allocation: the global limit, push before PR, turn-taking between repositories of the same level, the longest wait for PRs, and backoff and retry on 409.
* The template tests in `tests/` lock the listener's RBAC, the admission rules, NetworkPolicy, and that the PAT's Secret is mounted only into the listener.
* On the staging VM, test against the verification checklist in [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md): open pull requests in all three repositories at once and then push once, and the push job starts first; the listener recovers after being killed.

## Pros and Cons of the Options

### Two scale sets per repository, ordered by capacity, demand read over REST

* Good: it matches the assignment behavior measured in the spike and needs neither `JobAvailable` nor acquire.
* Good: a workflow changes only one `runs-on` line, without composing a dedicated label for each job.
* Bad: the order inside a scale set is left to GitHub; the number of priority levels is the number of scale sets per repository, so adding a level needs another scale set and workflow changes.
* Bad: demand comes from REST polling, which has latency (the interval between rounds) and a rate limit.

### One scale set per repository, picking a job from `JobAvailable` and then acquiring it

* Good: the listener could pick jobs one by one and split priorities any way it likes.
* Bad: the spike measured that repository-level scale sets do not send `JobAvailable` at all, so this design cannot be built.

### Dedicated labels plus `generate-jitconfig` (the PRD's fallback)

* Good: the listener really can assign a runner to each job without depending on the scale set assignment protocol.
* Bad: every job's `runs-on` in all three repositories has to compose a label from the job key, `run_id`, `run_attempt` and the matrix values. `github.job` is not available when `runs-on` is evaluated, and a mistake makes several jobs collide on one label; reruns, matrices and jobs with the same name all need separate verification.
* Bad: with one label per job, GitHub accumulates many single-use runners and labels, and the listener has to clean them up itself on cancellation.

### ARC

* Good: officially maintained, a new Pod for every job, autoscaling on the queue.
* Bad: each scale set counts its own limit, so three repositories cannot share 5, and there is no order across scale sets.
* Bad: it also needs a PAT or a GitHub App private key in the cluster, plus a controller, CRDs and images to package and upgrade.

### Keep the resident StatefulSets

* Good: the cluster holds no credential that can manage the repository.
* Bad: each repository's number of Pods is fixed and not shared, jobs are not isolated, and adding a repository or a Pod means retuning the quota. The 2026-12-10 queueing incident came from exactly this shape.

## More Information

* Superseded decision: [ADR-0002](0002-ci-runner-as-resident-pods-in-k3s.md)
* Spike report: `../reports/2026-12-14-scaleset-repo-level-spike/README.md` (not committed)
* Research report: `../reports/2026-12-12-ci-runner-scheduling-research/README.md` (not committed)
* PRD: the original repository's `2026-12-12-ci-runner-scheduler` (not carried over)
* Spec: [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)
