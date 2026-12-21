**English** | [繁體中文](./ci-runner.zh-TW.md)

# Shared pool of self-hosted CI runners

This page covers the shared pool itself: the listener in the k3s namespace `ci-runners`, the runner Pods it creates on demand, and the probe CronJob. It describes how they are deployed, how jobs are scheduled and counted against slots, permissions, isolation, scaling, upgrades, fallback and removal; how a served repository switches between the shared pool and GitHub-hosted runners; and how the listener and probe PATs are encrypted on the administrator's Mac and handed to a deployment. Today the pool serves one private validation repository, in one environment, `local`. The repository also ships the example environment `server`, which has not been deployed ([valid environments](k3s-host.md#what-makes-an-environment-valid)). Target behavior: the probe CronJob is replaced by the read-only reconcile CronJob `ci-reconcile`, and no component of the pool creates, cancels, re-runs or deletes a workflow run in a served repository. `[planned: 2026-12-21-remove-probe-dispatch]`

The host, k3s, kubelet Memory QoS, bundling and the airgap image import are in [`k3s-host.md`](k3s-host.md). Alloy, Loki, Grafana, and the CI alert rules and dashboard (deployed and removed by the `github_runner` role) are in [`observability.md`](observability.md#ci-alerts-and-dashboard), together with [how the CI content is deployed and removed](observability.md#deploying-and-removing-ci-content). Operating steps are in [`../operations/runner-pool.md`](../operations/runner-pool.md) and [`../getting-started/onboard-a-repository.md`](../getting-started/onboard-a-repository.md); the reasons behind the design are in [`../adr/`](../adr/). Workflow templates for served repositories are in [`examples/consumer-workflows/`](../../examples/consumer-workflows/README.md).

## Overview

A served repository opts in with one repository variable, `CI_SELF_HOSTED`. Its jobs then target one of two runner scale sets that the listener registers for it on GitHub: one for `push` and `workflow_dispatch`, one for everything else. The listener is a single Deployment that holds a session with every scale set, reads the queue through the GitHub REST API, and decides which scale set gets the next free slot: push before pull request, with an aging rule so pull requests do not wait forever, and a cap per repository. When GitHub assigns a job, the listener creates a one-job runner Pod from a fixed template and deletes it when the job ends. The number of slots follows node usage between a minimum and a hard max.

Runner Pods run as non-root with no capabilities, no Kubernetes credentials and no access to the cluster, the host or the LAN; an admission policy locks the Pod template the listener may create. A probe CronJob checks every 5 minutes that each repository can still get a job onto a runner and reports the real queue time of jobs on the pool. All numbers are JSON events on stdout, which Grafana reads from Loki.

Target behavior: there is no probe and no synthetic job in any served repository. The reconcile CronJob `ci-reconcile` reports the real queue time of jobs every 5 minutes with read-only GitHub requests, and the pool's health alerts come from listener and reconcile events only. `[planned: 2026-12-21-remove-probe-dispatch]`

## Key terms

| Term | Meaning |
|---|---|
| Served repository | A repository that runs its CI on the shared pool and is listed in the repository list. It must be private. Today the only one is a validation repository; its name is kept out of this repository. |
| Scale set | A set of repository-level runners registered on GitHub (runner scale set). Its name is also the only label a workflow's `runs-on` uses. Each repository has two: `<repo>-push` and `<repo>-pr`, for example `example-repo-push` and `example-repo-pr`. No organization-level permission is needed. |
| Listener | The Deployment `ci-listener` in `ci-runners` (1 replica); the program is `ci-scheduler/cmd/listener`. It connects to every scale set with GitHub's official `actions/scaleset` Go client, reads queued jobs through REST, decides which scale set gets a free slot, and creates and deletes runner Pods. |
| Runner | A runner Pod that takes exactly one job (a JIT runner). After GitHub assigns a job to a scale set, the listener asks that scale set for a JIT config and creates a Pod; the runner deregisters from GitHub after its one job, and the listener deletes the Pod when it ends. The Pod name is `<scale set name>-<5 hex characters>`, which is also the runner name on GitHub. |
| JIT config | The one-time config the listener requests from GitHub for each runner Pod. It is stored in the Secret `jit-<Pod name>` and reaches the runner only through the environment variable `ACTIONS_RUNNER_INPUT_JITCONFIG`, never through the entrypoint's argv. A JIT config is not tied to a particular job: the runner takes a job already assigned to its scale set. |
| Shared pool | The runner capacity that all served repositories share. The listener counts it for the whole pool, not per repository. |
| Hard max | The most runner Pods the pool may have at once: `github_runner_max_runners`, default 20, passed to the listener as `hardMax` in its ConfigMap. The program sets no other limit: `hardMax` is required and at least 1, and the listener fails to start without it. Whether it fits in the ResourceQuota is checked by `validate.yml` before deployment. |
| Per-repository cap | The most slots one repository may hold at once (its push and PR scale sets combined): `perRepoMax` (default 3), overridden per repository by `repoMax` (empty today). See [Per-repository cap](#per-repository-cap). |
| Slot limit | The number of runners the listener currently allows. It moves between the minimum and the hard max with node usage; see [Capacity follows node usage](#capacity-follows-node-usage). |
| Slot | One runner place in the pool. It is taken the moment the listener grants it to a scale set and released only after the runner Pod is gone from the API server. |
| Priority class (of a job) | The two classes the listener uses to hand out slots: push before PR. The class is decided by which scale set the workflow's `runs-on` picks: `push` and `workflow_dispatch` go to `<repo>-push`, every other event (`pull_request`, `schedule`) goes to `<repo>-pr`. Unrelated to the Kubernetes PriorityClass. |
| Repository list | `github_runner_repos`, set per environment in the untracked `inventories/<env>/host_vars/<host>.yml`; the default in `group_vars/all/github_runner.yml` is an empty list. Each entry has `name` (the repository name on GitHub, lowercase) and `url`. There is no Pod count: how many runners run at once is decided by the hard max and the slot limit. |
| Valid environment | An inventory directory `inventories/<env>/` that passes the rules in [What makes an environment valid](k3s-host.md#what-makes-an-environment-valid). There is no list of allowed environments. For any other inventory, both `deploy_runner.yml` and the preflight of `site.yml` stop. |
| Switch | `CI_SELF_HOSTED`, a repository variable of the served repository. When it is `true`, that repository's jobs run on the shared pool; with any other value, or unset, they all run on `ubuntu-latest`. |
| Repository admin | Someone with admin permission on a repository on GitHub: they can change repository variables and manage scale sets. Not the same as the administrator (the person who runs playbooks on the Mac and has sudo on the host). |
| Listener PAT | The GitHub credential the listener uses, in the Secret `ci-listener-pat`. A fine-grained PAT covering only the served repositories: Administration write (create scale sets, open sessions, issue JIT configs) and Actions read (query queued jobs through REST). |
| Probe PAT | The GitHub credential the probe CronJob uses, in the Secret `ci-probe-pat`. A separate fine-grained PAT covering only the served repositories: Actions write and Metadata read. Target behavior: it becomes the reconcile's credential, in the Secret `ci-reconcile-pat`, with read-only permissions; see [Where the PATs come from](#where-the-pats-come-from). `[planned: 2026-12-21-remove-probe-dispatch]` |
| PAT vault file | `inventories/<env>/ci-runner.vault`: the listener and probe PATs, encrypted as a whole file with ansible-vault, with only the keys `listener` and `probe`. **Not under version control** (`.gitignore` blocks it); it lives only on the administrator's Mac and must be backed up separately. The vault password is only on the Mac too. |
| Probe | The CronJob `ci-probe`, one round every 5 minutes: for each repository in turn it dispatches `ci-probe.yml` (`workflow_dispatch`) to measure whether a runner can take a job, and the same Pod then reconciles the queue time of real jobs. The program is `ci-scheduler/cmd/probe`. Target behavior: replaced by the reconcile. `[planned: 2026-12-21-remove-probe-dispatch]` |
| Reconcile | The CronJob `ci-reconcile`, one run every 5 minutes: it lists the runs and jobs of every served repository with `GET` requests only and prints the queue time of real jobs for the previous clock-aligned 5-minute window. It dispatches nothing. The program is `ci-scheduler/cmd/reconcile`. `[planned: 2026-12-21-remove-probe-dispatch]` |
| Runner image | `gh-self-runner-runner:<runner version>-<12-character hash>`. Built on the official `ghcr.io/actions/actions-runner` (pinned by the digest of its linux/amd64 manifest), with `git`, `make`, `python3`, `perl`, `libxml2-utils` (`xmllint`), `jq` and shellcheck 0.11.0 from the official release added, and sudo removed. The Dockerfile is in `images/ci-runner/`, built by `bundle.yml`. |
| Tools image | `gh-self-runner-tools:<12-character hash>`, distroless static nonroot, holding the two binaries `/listener` and `/probe`. The Dockerfile is in `images/ci-tools/`, built by `bundle.yml`. Target behavior: the two binaries are `/listener` and `/reconcile`. `[planned: 2026-12-21-remove-probe-dispatch]` |

## How it works

### Which jobs run where

Every job of this repository's own CI (`.github/workflows/ci.yml` and `release.yml`) runs on GitHub-hosted `ubuntu-latest`. `runs-on` may only be that literal value and never reads a switch. This repository will be public and fork pull requests trigger its CI, so **once one of its jobs can run on the shared pool, anyone can run code in a runner Pod by opening a fork pull request**. Keeping it off the pool also means this repository's CI still works when the pool is broken, which is when it is needed to fix the pool. The CI runs every item of `make check`, including pytest and ruff format.

A served repository switches with `CI_SELF_HOSTED`:

| Job | `CI_SELF_HOSTED` is `true` | Otherwise |
|---|---|---|
| Pool-eligible jobs triggered by `push` and `workflow_dispatch` | `<repo>-push` | `ubuntu-latest` |
| Pool-eligible jobs triggered by any other event (`pull_request`, `schedule`) | `<repo>-pr` | `ubuntu-latest` |
| `probe` in `ci-probe.yml` | Same as above (`workflow_dispatch`, so `<repo>-push`) | `ubuntu-latest` |
| `selftest` in `runner-selftest.yml` | `<repo>-push` (ignores the switch) | `<repo>-push` |

Target behavior: the `probe` row goes away. Nothing dispatches or reads `ci-probe.yml`, and a served repository may delete its copy at any time after the upgrade; deleting it is not required. `[planned: 2026-12-21-remove-probe-dispatch]`

- How to write `runs-on` (from `examples/consumer-workflows/ci-probe.yml`, with the placeholder repository `example-repo`; a real repository only changes the scale set names):

  ```yaml
  runs-on: >-
    ${{ vars.CI_SELF_HOSTED != 'true' && 'ubuntu-latest' ||
    (contains(fromJSON('["push","workflow_dispatch"]'), github.event_name) && 'example-repo-push' || 'example-repo-pr') }}
  ```

  **The mapping from event to scale set lives in the served repository's workflow, and the listener cannot check it: if it is wrong, the job still runs, only in the other class, and nothing reports an error.**

  Target behavior: `examples/consumer-workflows/ci-probe.yml` is removed; the expression above is the pattern a served repository writes in its own workflows. `[planned: 2026-12-21-remove-probe-dispatch]`
- **CI only**: jobs on a runner **MUST NOT** deploy or use `sudo`. Runners share the cluster with the pool; once a deployment step can run on a runner, the runner needs cluster admin rights and the isolation is gone.
- Jobs on a runner reference no secrets, and their effective `permissions` contain no `write`. A secret used there would be available to pull requests from branches of the same repository, which hands it to every repository admin.
- No workflow is triggered by `pull_request_target` or `workflow_run`. Both run with the base branch's permissions; combined with self-hosted runners, they give pull request code more permission than the pull request itself has.
- There is no docker in a runner Pod: jobs that need `docker run` stay on `ubuntu-latest`.

When the listener creates a runner Pod, it puts the runner image name and tag into the environment variable `GH_SELF_RUNNER_IMAGE` (for example `gh-self-runner-runner:2.338.2-<12-character hash>`). A served repository that wants its cache to be invalidated when the image changes can add it to the cache key: the tag is derived from the Dockerfile and entrypoint contents, so the same tag means the same image content. The variable does not exist on GitHub-hosted runners. Workflows must not set it themselves, or the key no longer stands for the actual image.

### Deployment and registration

The pool is deployed by `deploy_runner.yml` (`roles/github_runner`), which the last part of `site.yml` also imports. The entry points run on the administrator's Mac: `make deploy-runner ENV=local`, `make deploy-runner-check ENV=local`, or the whole stack with `make deploy-site ENV=local`; Ansible connects from the Mac to the host over SSH. If the inventory is not a [valid environment](k3s-host.md#what-makes-an-environment-valid), the run stops. Actions Runner Controller (ARC) is not installed in the cluster.

GIVEN `bundle/` holds the runner image and the tools image, WHEN the administrator runs `make deploy-runner ENV=local`, THEN in order:

1. The PAT vault file is read on the Mac (see [Where the PATs come from](#where-the-pats-come-from)).
2. The repository list (not empty, name format, no duplicates, name equal to the repository in the URL) and the resource totals (see [Resource limits](#resource-limits)) are checked. If they do not fit, the run stops before anything is changed.
3. `https://api.github.com/repos/<owner>/<repo>` is requested without credentials. A repository counts as private only if it answers 404. A 200 means public; any other status (including a 403 rate limit) or no connection also stops the run, and nothing is deployed.
4. The listener PAT is taken from the vault file, the environment variable `CI_LISTENER_PAT`, or a prompt without echo, in that order. If there is none, the run stops; neither the cluster nor the host has been changed.
5. Grafana is checked for the dashboard and alert sidecars (read-only). If they are missing, the run stops and asks for `make deploy-observability`.
6. The two images are imported from the records in `bundle/ci-runner-image` and `bundle/ci-tools-image` (`roles/airgap_images`; see [the airgap image import](k3s-host.md#airgap-image-import)). If a record does not match the `<name>:<tag>` format, the run stops and tells you to rerun `make deploy-bundle`.
7. The namespace `ci-runners` is applied (Pod Security enforce, warn and audit all `restricted`), then the ResourceQuota, the ServiceAccount `ci-runner`, the runner NetworkPolicy and the PriorityClass.
8. The node's IPv4 InternalIP is read, and the listener and probe NetworkPolicies are applied.
9. The two admission rules are applied (ValidatingAdmissionPolicy `ci-runner-pod-template` and `ci-listener-secrets`, each with a Binding of the same name). They must be in force before the listener starts.
10. The Secret `ci-listener-pat` is created with server-side apply over stdin.
11. The listener's ServiceAccount, Role, ClusterRole, ConfigMap `ci-listener-config` and Deployment `ci-listener` are applied. The sha256 of the config and the sha256 of the listener PAT each go into a Pod template annotation (`gh-self-runner/config-sha256`, `gh-self-runner/pat-sha256`; the PAT hash is computed in a `no_log` task), so a change to either makes the Deployment recreate the listener. The listener reads the PAT only once at startup, so changing the PAT always needs a recreate.
12. The probe: its PAT is looked up the same way (vault file, `CI_PROBE_PAT`, prompt). If there is none, a `[SKIPPED]` line is printed, the probe is not deployed, and any probe already in the cluster is left as it is. Otherwise the Secret `ci-probe-pat` and the CronJob `ci-probe` are created.
13. The alert rules are rendered from `roles/github_runner/templates/ci-runner-alerts.yaml.j2` with the repository list, and they and the CI dashboard are applied as ConfigMaps in `monitoring` for Grafana's sidecars to load.

- PATs reach `kubectl apply --server-side` only over stdin: never on a command line, never as a file on the host. `deploy_runner.yml` turns on pipelining, so module arguments do not land in a temporary file either. Every task that touches a PAT is `no_log`.
- A rerun with no config change reports `changed=0`, except the two PAT Secrets (server-side apply always counts as changed).
- `make deploy-runner-check` and `make deploy-site-check` run `--check --diff`: they do not read the vault file, do not prompt for PATs, do not create Secrets, and only list the objects that would be created or changed. Without a PAT, `gh-self-runner/pat-sha256` keeps the value of the listener running in the cluster, so the diff does not show a listener recreate for that reason.
- There is no registration token: the listener creates runners on demand with JIT configs.

Target behavior: `[planned: 2026-12-21-remove-probe-dispatch]`

- Right after step 7, the deploy deletes the probe objects of earlier versions from `ci-runners`: `cronjob/ci-probe`, `secret/ci-probe-pat`, `serviceaccount/ci-probe` and `networkpolicy/ci-probe-egress` (`roles/github_runner/tasks/remove_probe.yml`, one `kubectl delete --ignore-not-found --cascade=foreground --wait --timeout=120s`). It runs with or without a probe PAT. Objects already absent are not an error and do not count as a change, so a rerun still reports `changed=0`. **A failed delete, including hitting the 120-second timeout, fails the task and stops the deploy, so a CronJob that still dispatches `ci-probe.yml` is never left running without anyone noticing.** Under `--check`, or when the cluster cannot be read, the task is skipped and nothing is deleted. `[planned: 2026-12-21-remove-probe-dispatch]`
- Step 8 applies the listener and reconcile NetworkPolicies (`ci-listener-egress`, `ci-reconcile-egress`). `[planned: 2026-12-21-remove-probe-dispatch]`
- Step 12 deploys the reconcile instead of the probe. Its PAT is looked up the same way (vault key `probe`, `CI_PROBE_PAT`, prompt). If there is none, a `[SKIPPED]` line is printed, the reconcile is not deployed, and any `ci-reconcile` objects already in the cluster are left as they are; the old probe objects are still deleted. Otherwise the Secret `ci-reconcile-pat` and the ServiceAccount and CronJob `ci-reconcile` are applied. `[planned: 2026-12-21-remove-probe-dispatch]`

### Shared pool and listener

The listener connects to every scale set at once, and they all share one slot limit. A runner is one Pod per job: the listener creates the runner Pod only after GitHub assigns a job to a scale set, and deletes it when the job ends.

- At startup it looks up each scale set by name (runner group 1) and creates any that is missing, with a single label equal to its name and `DisableUpdate` set. A scale set is identified by repository plus ID: GitHub numbers repository-level scale sets per repository, so IDs repeat across repositories. The listener never deletes a scale set.
- It talks to GitHub through `actions/scaleset` (create scale sets, one message session per scale set, long-poll, generate JIT configs), and reads queued jobs through the GitHub REST API.
- Its config is `config.json` in the ConfigMap `ci-listener-config`, built from `github_runner_repos` and `group_vars/all/github_runner.yml`: `repos` (`owner/name`), `hardMax`, `runnerImage`, `namespace`, `kubeletUrl`, plus `scaleSetPrefix` (empty string), `capacityMin`, `memAvailableMinPercent`, `cpuMaxPercent`, `capacityStep`, `demandInterval`, `usageInterval`, `maxWait`, `perRepoMax` and `repoMax` from `github_runner_listener_settings`. A key the program does not know makes the listener fail to start.
- The listener creates Pods from one fixed runner template (`ci-scheduler/internal/kube/pod.go`). The repository, scale set name and event kind only reach environment variables, labels and annotations, never a security field of the Pod.
- On SIGTERM the listener closes every session (waiting at most 10 seconds). **If it exits without closing its sessions (OOM kill, node reboot), GitHub refuses a new session for the same scale set for about 75 seconds (409 `RunnerScaleSetSessionConflictException`, measured once in the original deployment environment).** The listener logs `session_conflict_retry` and retries until it succeeds, backing off from 5 seconds, doubling up to 30 seconds; meanwhile new jobs stay queued on GitHub.
- Errors other than 409 (invalid token, missing scale set) do not go away by waiting: after 3 failures on the same scale set the listener logs `session_open_giving_up` and exits, and the Deployment restarts it.
- When a session's long-poll fails 6 times in a row (the delay starts at 5 seconds and doubles up to 60 seconds, with ±20% jitter), the listener logs `poll_failed` with `fatal: true` and exits; after the restart it opens the session again.
- Target behavior: for each scale set the listener prints `poll_ok` (`scale_set`, `assigned`, `running`: the latest `TotalAssignedJobs` and `TotalRunningJobs` the listener holds for the scale set; an empty long-poll carries no statistics, and a message is applied after the event, so the values can lag by one message) on the first long-poll that returns without error after start, then at most once per 5 minutes. An empty long-poll counts as a success. A listener that cannot poll prints none, which is what the alert "Listener is not polling" counts. `[planned: 2026-12-21-remove-probe-dispatch]`

### Who decides which job runs first

| Decision | Made by | How |
|---|---|---|
| Which scale set gets a free slot | Listener | Picks one queued job with the rules below and adds the slot to that job's scale set |
| Which job in a scale set runs first | GitHub | When a scale set has free capacity, GitHub picks a queued job itself and assigns it; the listener cannot choose |
| Which node a Pod runs on | kube-scheduler | There is only one node, so it just places the Pod, applying the ResourceQuota and the PriorityClass |

For repository-level scale sets GitHub does not let the listener pick jobs one by one: while capacity is above 0, it assigns jobs straight to the scale set (`JobAssigned`); while capacity is 0 it sends nothing, and jobs stay queued on GitHub (measured with a spike in the original deployment environment). Order can only be decided by which scale set gets capacity first, which is why push and PR are separate scale sets.

Every 15 seconds (`demandInterval`) the listener reads each repository's queued jobs through REST: `GET /repos/{owner}/{repo}/actions/runs?status=queued` and `status=in_progress` (at most 5 pages of 100 each), then lists each run's jobs (`filter=latest`), keeps those whose `status` is `queued`, and maps them to a scale set by the job's `labels`. GitHub still lists an assigned job as queued until its runner starts, so for each scale set the oldest jobs that are "assigned but not started" plus "granted but not yet assigned" are not counted as queued. This assumes GitHub assigns the oldest job of a scale set first, which is not verified.

Selection rules (applied once per free slot):

1. Repositories that have used up their cap are excluded first ([Per-repository cap](#per-repository-cap)): a capped repository gets nothing, not even a PR that has waited longer than `maxWait`.
2. If a PR job has been queued longer than `maxWait` (15 minutes, provisional), it goes first, so PRs do not wait forever while pushes keep arriving.
3. Otherwise the highest priority class wins: push first, then PR.
4. Within a class, repositories take turns by name; within a repository, first come first served.
5. The picked job only decides which scale set gets the slot; GitHub may actually assign another job of the same scale set.
6. The probe uses `workflow_dispatch`, so it is in the push class. Target behavior: there are no probe runs, so this rule goes away. `[planned: 2026-12-21-remove-probe-dispatch]`

When a REST query fails, the listener keeps using that repository's last queue for at most 5 minutes. After that it logs `demand_snapshot_expired` and treats the repository as having nothing queued, so it no longer holds slots for jobs it cannot see. On a 429, a 403 that signals a rate limit, or fewer than 100 requests remaining, the listener pauses REST queries until the reset time GitHub gives (1 minute if none is given, 1 hour at most) and logs `demand_rate_limited` meanwhile. The quota is counted per account that owns the PAT and is shared with that account's other API calls.

### Per-repository cap

A repository's usage is the held plus granted slots of its two scale sets (push and PR); runner Pods that belong to no known scale set only count toward the global usage. The slots a repository may use are the smaller of its cap and the current slot limit, so they drop when the slot limit drops.

| Setting | Value | Where |
|---|---|---|
| `perRepoMax` | 3 | `github_runner_listener_settings` |
| `repoMax` | empty (`{}`) | Same; keyed by `owner/name`, only for repositories in `repos` |

- The cap is strict: when a repository is at its cap, its slot stays empty even if the pool has free slots and no other repository has anything queued. Jobs already running are never taken back.
- When one round grants several slots, each grant adds 1 to that repository's usage at once, so a single round cannot go over the cap.
- When the pool still has free slots and a repository at its cap still has jobs queued, the listener logs `slot_repo_capped` (`repo`, `held`, `cap`). One stretch at the cap logs it once; the next one is logged only after usage has dropped below the cap and reached it again.
- When a repository's numbers change, the listener logs `repo_slots` (`repo`, `held`, `cap`, `limit`; `cap` is the configured cap, not the smaller value), and at least once a minute even without a change. The CI dashboard draws each repository's usage from it.
- After a listener restart, repository usage is recomputed from runner Pods and `TotalAssignedJobs`. Pods already over the cap are not deleted; the repository just gets nothing more.
- If `perRepoMax` or a `repoMax` value is not between 1 and `hardMax`, or `repoMax` names a repository that is not in `repos`, `validate.yml` stops the deployment first, and the listener also prints an error and exits at startup.

### Job states and slots

Slots are counted per scale set, not per job:

| Number | Where it comes from |
|---|---|
| Held | The larger of this scale set's runner Pod count and the `TotalAssignedJobs` GitHub reports |
| Grants | Slots the listener has granted to this scale set that GitHub has not assigned yet. Each increase of `TotalAssignedJobs` takes one off; they are taken back when the scale set's queue gets shorter |
| Capacity | Held plus grants, sent to GitHub with every long-poll. When capacity changes, the running long-poll is cancelled and restarted instead of waiting out its roughly 50 seconds |
| Global usage | The sum of held plus grants over all scale sets, plus runner Pods that belong to no known scale set |

Free slots are the slot limit minus global usage. For each free slot the listener picks a job with the rules in [Who decides which job runs first](#who-decides-which-job-runs-first) and logs `slot_granted`. The states of a job as the listener sees it:

```mermaid
stateDiagram-v2
  [*] --> queued: seen as queued through REST
  queued --> granted: free slot and its turn, scale set capacity +1
  granted --> assigned: GitHub assigns it (TotalAssignedJobs goes up)
  assigned --> provisioning: JIT runner Pod created
  provisioning --> running: runner starts the job
  running --> terminal: JobCompleted
  queued --> [*]: cancelled on GitHub
  granted --> [*]: cancelled on GitHub, grant taken back on the next query
  assigned --> terminal: cancelled on GitHub
  provisioning --> terminal: cancelled on GitHub
  terminal --> [*]: Pod gone, slot released
```

- For every job by which `TotalAssignedJobs` exceeds the scale set's runner Pods, one runner Pod is created (logged as `pod_created`). Once the total Pod count reaches the hard max, no more are created (`pod_create_blocked`).
- On `JobCompleted` the Pod matching that runner name is deleted, and only a Pod carrying this scale set's label: the runner name comes from GitHub and must not be usable to delete other Pods.
- A Succeeded Pod is deleted only once GitHub's assigned count is lower than the Pod count. Until then it is the record that "this assignment already has a runner"; deleting it early would create a second Pod for the same assignment.
- Failed Pods, and Pods that stay Pending for more than 10 minutes after being placed on a node (for example because the `jit-<Pod>` Secret was not created), are deleted and logged as `pod_failed_reclaimed` or `pod_pending_reclaimed`, each counting as one failure of that scale set. The 10 minutes start when `PodScheduled` turned `True`, or at creation if that time is missing. A replacement waits 30 seconds, doubling with each further consecutive failure; after 3 in a row the listener logs `pod_retries_exhausted` and creates no more Pods for that scale set until a runner actually starts a job or GitHub reports no assignment for it.
- A Pod the node cannot fit (`PodScheduled` is `False` with reason `Unschedulable`) is not reclaimed for waiting too long and is not a failure; it keeps its slot, and kube-scheduler places it when it fits. The exception is when GitHub no longer counts its job (cancelled before it was placed): when the scale set has more Pods than `TotalAssignedJobs`, the extra unschedulable Pods are deleted and logged as `pod_unschedulable_released`, not as failures. After 30 minutes of waiting the listener logs `pod_unschedulable` (`scale_set`, `pod`, `pending_seconds`), and again every 30 minutes; a listener restart resets the count, so a Pod that has already waited more than 30 minutes is logged again right away. **Such a Pod is never reclaimed for waiting, so when a wrong Pod template means it can never be placed, this event and its alert are the only signal.**
- **`JobStarted` is not used to tell that a runner is working: the spike saw `JobStarted` arrive in the same message as `JobCompleted`, 25 seconds after the runner had actually started.** Slots depend only on runner Pods and `TotalAssignedJobs`.
- Target behavior: the listener records each `JobAssigned` message per scale set by its `request_id`, keeping the time of the first assignment when GitHub assigns the same request again. A `JobStarted` or `JobCompleted` for that `request_id` removes it, and the whole record of a scale set is cleared when its `TotalAssignedJobs` is 0. On every demand tick (15 seconds, `demandInterval`), an assignment older than 10 minutes (`pendingTimeout`) prints `job_start_overdue` (`scale_set`, `request_id`, `waited_seconds`, counted from the first assignment), and prints it again every 10 minutes while the job still waits, so the 15-minute window of "Runner cannot pick up jobs" keeps an event until the job starts, completes or is cleared. Each event can come up to 15 seconds late. A `JobCompleted` for an assignment that never started prints `job_completed` as today and no new event. A listener restart forgets pending assignments and prints nothing for them: a possible missed alert, never a false one. Slots still depend only on runner Pods and `TotalAssignedJobs`. `[planned: 2026-12-21-remove-probe-dispatch]`
- A slot is released only after its Pod is gone from the API server. **A Terminating Pod still counts as used: counting only the listener's in-memory numbers and treating Terminating as free would create Pods before the quota is released, and those Pods would fail to start while holding a job.** Pods stuck in Terminating are not force-deleted today, so a stuck Pod holds its slot indefinitely.
- When the ResourceQuota rejects a Pod, the listener logs `pod_create_failed` with `quota_rejected: true`, creates no Pods for 30 seconds, and leaves the job assigned for the next attempt.
- A runner Pod is created first, then its Secret `jit-<Pod name>` (with an ownerReference to the Pod, so the Secret is garbage-collected with the Pod). If the Secret cannot be created, the Pod is deleted so a failed creation does not hold a slot. The JIT config is treated as a secret and never logged.

GIVEN the listener crashes in any state, WHEN the Deployment restarts it, THEN:

- It looks up every scale set and opens sessions again (backing off on 409 as in [Shared pool and listener](#shared-pool-and-listener)), takes each scale set's `TotalAssignedJobs` from the session's initial statistics, lists the existing runner Pods, recomputes usage as in the table above, and logs one `reconciled` per scale set. Grants are not persisted: they restart at 0 and are granted again from the next REST query.
- Until reconciliation is done, every scale set's capacity is 0 and no new Pods are created.
- Existing runner Pods count toward their original scale set and are not created twice.

If the listener cannot come up at all, CI keeps queueing; handle it with [Fall back to GitHub-hosted](#fall-back-to-github-hosted).

### Capacity follows node usage

Every 30 seconds (`usageInterval`) the listener reads node usage and moves the slot limit between the minimum and the hard max:

- Usage: `node.memory.availableBytes` and `node.cpu.usageNanoCores` from the kubelet's `/stats/summary` (`https://<node IP>:10250`, with the listener's own ServiceAccount token).
- Capacity: `status.capacity` (`cpu`, `memory`) of the Node object named by the summary's `node.nodeName`. Capacity is used instead of allocatable because both usage numbers cover the whole machine (the kubelet's `availableBytes` is the whole machine's memory minus workingSet, and `usageNanoCores` includes system processes), so the denominator must cover the same scope. Allocatable would overstate the ratios, CPU even above 100%.
- Available memory percent = `availableBytes` ÷ memory capacity × 100; CPU usage percent = `usageNanoCores` ÷ (CPU cores × 10⁹) × 100.

| Condition | What happens to the limit |
|---|---|
| Available memory below `memAvailableMinPercent` (15%) | Drops straight to the minimum `capacityMin` (2) |
| CPU usage above `cpuMaxPercent` (80%) | Goes down by `capacityStep` (1) |
| Neither threshold exceeded (exactly at a threshold does not count as exceeded) | Goes up by `capacityStep`, at most to the hard max |
| No reading, or the last good reading is older than 90 seconds (three polls) | Drops to the minimum until a reading succeeds |

"No reading" includes: the kubelet or the Node object cannot be reached or answers with something other than 200; the summary lacks `nodeName`, `availableBytes` or `usageNanoCores`; the Node's capacity lacks `cpu` or `memory`; or a capacity is 0. A capacity of 0 is never divided by; it counts as no reading.

- When the limit changes, the listener logs `capacity_limit` (`from`, `to`, `usage_ok`; `usage_ok` says whether this reading succeeded). The listener starts at the minimum and, with no pressure on the node, adds 1 every 30 seconds.
- Lowering the limit only stops new grants; it never deletes running runners. Jobs already running use resources until they finish or time out, so usage only affects later jobs.
- The ResourceQuota is sized for the limits of hard-max runners ([Resource limits](#resource-limits)); whatever the node's requests cannot fit waits in Pending instead of being blocked by the quota.
- The thresholds, step and poll intervals are provisional (`github_runner_listener_settings` in `group_vars/all/github_runner.yml`) and will be tuned from measurements in the deployment environment. Thresholds must be between 0 and 100, or the listener fails to start.
- Usage is coarser than pressure stall information (PSI): it shows how much is used, not whether anything is waiting for resources. A CPU that is always busy with nobody waiting still lowers the slots; reclaimable page cache counts as available memory (the kubelet's workingSet already excludes inactive file pages), so it does not pull the slots down. PSI is not used because not every kernel has it, and on a kernel without PSI the kubelet still returns a `psi` field full of zeros, which looks exactly like "no pressure at all".

### Queue time and availability probe

Two separate sets of numbers are measured. They only raise alerts; nothing is cancelled or rerun automatically. No GitHub webhook is used: the network only allows outbound connections, so a webhook cannot reach in. All numbers are JSON events on stdout; Alloy collects the stdout of Pods in `ci-runners` and sends it to Loki, and Grafana's alerts and dashboard query Loki directly (see [`observability.md`](observability.md)).

**Can a runner take a job (the probe)**

- CronJob `ci-probe`: schedule `*/5 * * * *`, `concurrencyPolicy: Forbid` (a round is skipped if the previous one has not finished), `backoffLimit: 0`, and `activeDeadlineSeconds` of "number of repositories × (15 minutes + 1 minute waiting to delete) + 5 minutes".
- A round handles each repository of `PROBE_REPOS` in turn (`owner/repo@branch`; the branch defaults to `main` (`github_runner_probe_default_ref`) and can be set per repository in `github_runner_probe_refs`). It first checks whether the repository had a real job recently (see skipping below) and does not probe if so. Otherwise it dispatches `ci-probe.yml` with a unique `probe_id` (the run title is `ci-probe <probe_id>`), polls every 15 seconds, and waits at most 15 minutes (`github_runner_probe_timeout_minutes`).
- **Every round prints one `probe_sample` per repository.** `result` is one of `success` (with `queue_seconds`), `covered` (not probed; with the `run_id` and `job_id` of that real job), `timeout` (the run is also cancelled), `dispatch_failed`, `poll_failed` and `id_mismatch`, with `http_status` on failures. If probes that never started dropped out of the statistics, the graph would be empty when every runner is down, which looks like everything is fine.
- At the end of a round it prints `probe_cycle` (`repos`, `samples`, `failed`; `failed` excludes `success` and `covered`). A failed cancel after a timeout prints `probe_cancel_failed` (`repo`, `run_id`, plus `http_status`). It does not affect the sample and is not retried in the process: every CronJob round is a new process, so a retry kept in memory would disappear with it.
- **Each round starts by sweeping leftover probe runs**: for each repository it lists the latest 30 `workflow_dispatch` runs of `ci-probe.yml`, cancels probe runs that have not started, and prints `probe_stale_cancelled` (`repo`, `run_id`). A run whose cancel failed in the previous round (or an earlier process) is therefore cancelled by the next round at the latest, instead of staying queued and competing with real jobs for runners. A failed cancel prints `probe_cancel_failed`; a list that cannot be read prints `probe_stale_sweep_failed` (`repo`, plus `http_status`). Neither affects this round's probes, and neither is printed when the round itself is cancelled. The sweep needs no new permission: listing runs uses Actions read and cancelling uses Actions write, which the probe PAT already has. Only the latest 30 runs are looked at, so a leftover run pushed out of that range is not found.
- What may be cancelled: only the probe run this round just dispatched, when its title, workflow path and event all match the `probe_id` (otherwise nothing is cancelled and the result is `id_mismatch`); and leftover runs found by the sweep. A leftover run must be a `workflow_dispatch` run of `ci-probe.yml`, have a title starting with `ci-probe probe-` (the form of the `probe_id` the probe generates), have a status other than `in_progress` or `completed` (runs a runner took or that already ended are left alone), and be older than the probe timeout (15 minutes, `github_runner_probe_timeout_minutes`; newer ones may be a probe still in progress). Runs that are not probes are never touched.
- GitHub's `schedule` trigger is not used: it is delayed or dropped under load.

**Skipping the probe while real CI runs, and deleting successful probe runs**

GitHub cannot hide one workflow's runs from the Actions list, and a probe every 5 minutes would flood it. So:

- **Skip**: if a real job started in a repository within the skip window (`PROBE_SKIP_WINDOW`, `github_runner_probe_skip_window_minutes`, default 10 minutes; 0 probes every round), this round dispatches nothing and prints `result: covered`. A real job is a job that: is not in a `ci-probe.yml` run; has `labels` containing one of this repository's scale set names (`<repo>-push` or `<repo>-pr`, with the same prefix as the listener's `scaleSetPrefix`); was taken by a runner and is `in_progress` or `completed`; and has `started_at` inside the window. **A job on `ubuntu-latest` does not count: it says nothing about whether the pool works.**
- How it checks: it lists the repository's runs created in the last 6 hours (`RECONCILE_LOOKBACK`), and lists jobs, newest first, only for runs whose `updated_at` is inside the window, for at most 20 runs. "A run's `updated_at` changes when one of its jobs starts" is an inference with no GitHub documentation behind it; if it is wrong, the only cost is one extra probe, never a false `covered`. If the query fails (including a rate limit) or there are more than 20 runs, the repository is probed as usual and `probe_skip_check_failed` is printed (`repo`, plus `http_status` or `reason: too_many_runs`): not being able to check must not count as healthy. It is not printed when the round itself is cancelled.
- **Delete**: a `success` probe run is deleted after its sample is printed, and `probe_run_deleted` (`repo`, `run_id`) is printed. Before deleting, the run is read again: if its title, workflow path or event does not match the `probe_id`, it is not deleted; if it is not `completed` yet, it is checked again every 10 seconds for at most 1 minute, and if it still has not ended it is not deleted; if it ended with a `conclusion` other than `success`, it is not deleted either, so its log stays. Not deleting, or a failed delete, prints `probe_delete_failed` (`repo`, `run_id`, plus `reason`: `not_owned`, `not_completed` or `not_success`, or `http_status`; a 404 on delete means the run is already gone and is also only logged). The sample stays `success`, and nothing is retried.
- Runs with `timeout`, `dispatch_failed`, `poll_failed` or `id_mismatch` are not deleted; they stay on GitHub for their logs.
- When a probe is actually dispatched, its run still shows in the list for the few tens of seconds between its start and its deletion.
- **Detection delay**: if runners break right after a real job, it takes up to 10 more minutes before the probe runs again, and the probe then waits 15 minutes before it times out, so "Runner cannot pick up jobs" fires about 25 minutes late at worst. In periods without real jobs it is 15 to 20 minutes.
- Each served repository has its own `ci-probe.yml` (template in `examples/consumer-workflows/ci-probe.yml`) with `permissions: {}`; the job only prints the `probe_id`, with `timeout-minutes: 2`. The file name, `run-name` and the `probe_id` input are a contract the probe program relies on.

**Queue time of real jobs (reconciliation)**

- After the probe part of a round ends, the same Pod uses the GitHub API to list, for each repository, the runs created in the 6 hours (`RECONCILE_LOOKBACK`, not shorter than `RECONCILE_PERIOD`) before the end of the window, and their jobs. The lookback counts back from the aligned end of the window, not from the Pod's start, so it never starts later than the window. Only jobs that ran on that repository's part of the pool are reported: the job's `labels` must contain the repository's push or pr scale set name (`<scaleSetPrefix><repo name>-push`, `<scaleSetPrefix><repo name>-pr`, the same rule the probe uses). Jobs that only name `ubuntu-latest` or other labels (GitHub-hosted runners or other runners) are not reported; a `runs-on` that lists both `ubuntu-latest` and a pool label still counts. Jobs that started inside the reconcile window (or were cancelled before they started) are reported.
- **The window is aligned to clock boundaries, not to the time the Pod actually started**: it is `[floor(start, 5 minutes) - 5 minutes, floor(start, 5 minutes))`. Adjacent rounds therefore have windows that touch end to end without overlapping, and as long as the start delay is under one period, every job falls into exactly one window and is reported once (for example, rounds started at 10:00:10 and 10:05:40 have the windows `[09:55, 10:00)` and `[10:00, 10:05)`). The window length is `RECONCILE_PERIOD` (default 5 minutes) and **must equal the schedule interval of the CronJob `ci-probe`** (`*/5 * * * *`; the two are not generated from one variable today, so changing one means changing the other). What is reported is the previous full period, so data shows up at most one period plus the start delay late. The program keeps no state between rounds.
- **When a round takes longer than 5 minutes (any probe timeout does that), `concurrencyPolicy: Forbid` skips the next scheduled run, and the jobs of the skipped window are never reported, with no `reconcile_gap` either**: the missing data falls exactly when runners are slow (static review only). A start delay longer than one period drops a window in the same way.
- A started job prints `job_queue_time`: `repo`, `event_type` (the run's event), `priority` (0 for `push` and `workflow_dispatch`, 1 for everything else), `queue_seconds` (`created_at` to `started_at`), `run_id`, `run_attempt` and `job_id`. Waiting on `needs` and concurrency is not included. Probe runs do not count, nor do jobs that did not run on the pool, so the p95 reflects only the pool.
- A job cancelled before it started whose `labels` belong to the repository's part of the pool prints `job_cancelled_before_start`, with `reason` always `cancelled` (the API does not say who cancelled it), so it does not silently drop out of the denominator.
- When the API fails for a repository, the probe prints `reconcile_gap` (`repo`, `from`, `to`): that period is missing data, not "no queueing".
- The p95 target is computed only from `job_queue_time`, never from the probe.

**Target behavior: queue time from a read-only reconcile** `[planned: 2026-12-21-remove-probe-dispatch]`

- The probe part is removed. The CronJob `ci-reconcile` (ServiceAccount `ci-reconcile`, container `reconcile`, binary `/reconcile`) runs on `*/5 * * * *` with `concurrencyPolicy: Forbid`, `backoffLimit: 0` and `activeDeadlineSeconds: 240`. A run ends before the next schedule, so `Forbid` no longer skips a window because a probe round ran longer than 5 minutes. `[planned: 2026-12-21-remove-probe-dispatch]`
- Environment: `GITHUB_TOKEN_FILE` (`/run/ci-reconcile-pat/token`), `RECONCILE_REPOS` (comma-separated plain `owner/repo`, built from `github_runner_repos`; an entry with `@ref` is a configuration error), `RECONCILE_SCALE_SET_PREFIX` (the listener's `scaleSetPrefix`), and `RECONCILE_PERIOD=5m` and `RECONCILE_LOOKBACK=6h`, both set explicitly in the template. On a configuration error the program exits before sending any request and prints no event, so the Job fails and no `reconcile_cycle` appears. `PROBE_DEFAULT_REF`, `PROBE_TIMEOUT`, `PROBE_SKIP_WINDOW` and `PROBE_POLL_INTERVAL` no longer exist. `[planned: 2026-12-21-remove-probe-dispatch]`
- It sends only `GET /repos/{owner}/{repo}/actions/runs` and `GET /repos/{owner}/{repo}/actions/runs/{id}/jobs`. The window, the lookback, the pool-label filter and the events `job_queue_time`, `job_cancelled_before_start` and `reconcile_gap` stay as described above; `RECONCILE_PERIOD` must equal the schedule interval of `ci-reconcile`. `[planned: 2026-12-21-remove-probe-dispatch]`
- Runs of `ci-probe.yml` are reconciled like any other run: the probe-run exclusion is removed. Only `scripts/ci_benchmark.py` still leaves `ci-probe.yml` runs out of history by default, and counts them. `[planned: 2026-12-21-remove-probe-dispatch]`
- At the end of a run that was not cancelled, it prints one `reconcile_cycle` with `repos` (repositories reconciled) and `gaps` (repositories that printed `reconcile_gap`), also when there were gaps. A PAT without Actions read makes `gaps` equal `repos`. A run stopped by the deadline or a signal prints no `reconcile_cycle`, and the next run covers only its own window, so the missed window shows only as a missing `reconcile_cycle`; the alert "Reconcile is not running" counts those. `[planned: 2026-12-21-remove-probe-dispatch]`
- **To be confirmed: the 240-second deadline was set without measuring a reconcile-only run.** A run that keeps hitting it prints neither queue time nor `reconcile_cycle`. Measure the run time on `local` after the upgrade. `[planned: 2026-12-21-remove-probe-dispatch]`
- Nothing measures whether a runner can take a job in a repository with no real jobs. A pool that can still poll GitHub but cannot run a job is noticed only when the next real job is assigned and does not start (`job_start_overdue`). The alerts that replace the probe's are in [CI alerts and dashboard](observability.md#ci-alerts-and-dashboard). `[planned: 2026-12-21-remove-probe-dispatch]`

The listener prints its actions in the same JSON format (`event`, `ts`); the names and meanings are in [stdout events](#stdout-events). The runner's own log (`Running job`, `Job ... completed`) is not turned into events, so there is no "stuck job" detection.

## Security model

### Separated permissions

| Identity | Can | Cannot |
|---|---|---|
| Listener (ServiceAccount `ci-listener`, token mounted) | Read its own PAT; with the PAT, create scale sets, open sessions, issue JIT configs and read Actions runs and jobs; in `ci-runners`, `get`, `list`, `watch`, `create` and `delete` pods, only `create` and `delete` secrets (admission further limits them to names starting with `jit-` and type `Opaque`), and `create` events; at cluster level, only `get` on nodes and `nodes/stats` | Read any Secret (no `get`, `list` or `watch` on secrets), use any pods subresource (exec, attach, log, ephemeralcontainers), `nodes/proxy`, other namespaces, or create Pods outside the template |
| Runner (ServiceAccount `ci-runner`, no token mounted) | Run a job, reach the public internet | Read any Secret, reach the kube API |
| Probe (ServiceAccount `ci-probe`, no token mounted) | Read its own PAT; dispatch `ci-probe.yml`, read run and job status, cancel probe runs it created, delete successful probe runs it created | Reach the kube API, read the listener PAT |
| Reconcile (ServiceAccount `ci-reconcile`, no token mounted) | Read its own PAT; with it, only list runs and their jobs (`GET`) | Reach the kube API, read the listener PAT, create, cancel, re-run or delete any workflow run. Target behavior: replaces the probe row. `[planned: 2026-12-21-remove-probe-dispatch]` |

- **A listener that can create Pods can make a Pod mount any Secret in the same namespace**, so the ValidatingAdmissionPolicy `ci-runner-pod-template` locks the Pods it creates (it applies only to Pods created by `system:serviceaccount:ci-runners:ci-listener`, with `failurePolicy: Fail`). Pods created by the listener may only: have emptyDir volumes only; mount no hostPath and no Secret volume; use the ServiceAccount `ci-runner` with `automountServiceAccountToken: false` stated explicitly; use the runner image of the current deployment in every container; request no extended resources such as `nvidia.com/gpu`; set no `runtimeClassName`; use `priorityClassName` `ci-runner-low`; have no `imagePullSecrets`; not be privileged; not `allowPrivilegeEscalation`; state `seccompProfile.type: RuntimeDefault` at Pod level, and if a container sets `seccompProfile`, only `RuntimeDefault` (not `Unconfined` or `Localhost`); have no `envFrom`; point `secretKeyRef` only at `jit-<Pod name>`; have no hostNetwork, hostPID or hostIPC; and carry the labels `app.kubernetes.io/name: ci-runner` and `app.kubernetes.io/component: runner`. These two labels are exactly what the runner NetworkPolicy selects Pods by (see [Runner Pod network](#runner-pod-network)); with one of them unlocked, the listener could create a Pod the NetworkPolicy does not select, with unrestricted network access.
- The listener's Role has `create` and `delete` on secrets (JIT config Secret names are dynamic, so `resourceNames` cannot limit them), so the ValidatingAdmissionPolicy `ci-listener-secrets` only lets it create, update and delete Secrets whose name starts with `jit-` and whose type is `Opaque`. **Without this rule, the listener could delete `ci-listener-pat` or `ci-probe-pat` and recreate them with its own content, or create a `kubernetes.io/service-account-token` Secret to have the cluster sign a token for another ServiceAccount, and nothing would report an error.** Target behavior: the reconcile's Secret `ci-reconcile-pat` takes the place of `ci-probe-pat` here. `[planned: 2026-12-21-remove-probe-dispatch]`
- No `nodes/proxy`: it leads to the kubelet interface that runs commands in containers. Reading node usage only needs `get` on `nodes/stats` (the kubelet summary) and `get` on nodes (the Node's capacity).
- The two PATs are in separate Secrets, mounted as files into their own Pods (`defaultMode: 0440`), never as environment variables.
- The listener PAT needs Administration write and Actions read. Without Actions read the sessions still open, but REST cannot see queued jobs, so the listener grants no slots at all: **CI keeps queueing and the listener does not stop**; the only expected log is `demand_read_failed` (static review only, not yet measured).
- **The probe PAT itself can dispatch, cancel and delete any workflow run of the served repositories; the limits in the table exist only in the probe program, and a bug there would not be reported by anything.** So the probe program only dispatches `ci-probe.yml`, only cancels and deletes runs whose title, workflow path and event all match a probe ID it generated, and reads a run again to check it right before deleting it.
- Target behavior: the reconcile's PAT has only the read permissions given in [Where the PATs come from](#where-the-pats-come-from), so dispatching, cancelling, re-running and deleting runs are refused by GitHub, not only left out of the program. `internal/ghrest` sends only `GET`, and a Go test fails when a non-test file of `ci-scheduler/` contains `/dispatches`, `/cancel`, `/force-cancel` or `/rerun`, or when `internal/ghrest` uses another HTTP method. **Nothing in the deploy checks a PAT's permissions: an operator who upgrades without narrowing the PAT keeps an Actions-write token in `ci-reconcile-pat`, and nothing warns.** To be confirmed: that each of GitHub's dispatch, cancel, re-run and delete endpoints requires Actions write for a fine-grained PAT, checked in GitHub's REST reference and never by sending a write request to a served repository. `[planned: 2026-12-21-remove-probe-dispatch]`

### Runner Pod isolation

Settings of every runner Pod (`ci-scheduler/internal/kube/pod.go`, locked by `pod_test.go` and `testdata/runner-pod.golden.json`):

| Item | Setting | What it blocks |
|---|---|---|
| User | `runAsNonRoot: true`, `runAsUser` and `runAsGroup` 1001 (the official image's `runner` user; the image's `USER` is not numeric, and without a number the kubelet cannot confirm it is not root) | A job changing container or mounted files as root |
| Privilege escalation | `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`; sudo is removed from the runner image | `sudo`, setuid programs, capabilities |
| System calls | `seccompProfile: RuntimeDefault` (containerd's default profile) stated on both Pod and container; admission only allows this value. No AppArmor | Kernel interfaces such as `mount`, `kexec_load` and `keyctl`; a process without capabilities cannot use them anyway, so seccomp is a second layer |
| Cluster API | ServiceAccount `ci-runner`, `automountServiceAccountToken: false`, bound to no Role | A job reading or writing the cluster with a ServiceAccount token |
| Extended resources | No `nvidia.com/gpu` request, no `runtimeClassName` | Reaching special devices on the host; setting them is also rejected by admission |
| Docker | No `docker.sock` mount, no docker-in-docker | The host's container runtime |
| Host paths | No hostPath of any kind | `/etc/rancher/k3s/k3s.yaml`, the administrator's home directory |
| Working directories | emptyDir: `_work` 20Gi, cache (`/home/runner/.cache`) 5Gi, `/tmp` 1Gi | Files left by an earlier job: every job gets a new Pod, so `_work` is always empty |
| JIT config | Secret `jit-<Pod name>`, reaching the runner container only through `secretKeyRef` as the environment variable `ACTIONS_RUNNER_INPUT_JITCONFIG` | The Pod cannot mount other Secrets; the JIT config does not appear in a process's argv |
| Restarts | `restartPolicy: Never` | A runner taking a second job in the same Pod |

Pod Security `restricted` only enforces the user, privilege escalation and system call rows and "no hostPath"; a Pod missing them is rejected at creation. Its system call rule also accepts `Localhost`; allowing only `RuntimeDefault` is an admission rule. **`automountServiceAccountToken: false`, no extended resources and the resource limits are outside what PSA checks: if one is missing, the Pod still runs and nothing reports an error.** The admission rules, the template tests in `tests/` and the [Isolation self-test](#isolation-self-test) guard them.

AppArmor is not used because not every kernel has it (the LSMs of the `local` OrbStack machine are only `capability,landlock,yama,bpf`), while every kernel has seccomp. Without AppArmor, the only thing lost is the write restriction on sensitive `/proc` and `/sys` paths, which non-root, dropping all capabilities and containerd's default masked paths cover.

**Note: on a host whose kernel has AppArmor, containerd applies its default profile even when the Pod sets no `appArmorProfile`.** On Ubuntu 26.04 container labels stack, and that default profile stops a program in the container from killing even its own child processes, so a test that kills a child process fails. When deploying to such a host, run the [Isolation self-test](#isolation-self-test); if the item about killing a child process fails, this needs to be dealt with.

### Resource limits

The ResourceQuota `ci-runners` in `ci-runners` covers every Pod in the namespace:

| Item | Total | Setting |
|---|---|---|
| `limits.cpu` | 40500m | `github_runner_quota_cpu_millicores` |
| `limits.memory` | 41472Mi | `github_runner_quota_memory_mib` |
| `requests.ephemeral-storage` | 41040Mi | `github_runner_quota_ephemeral_storage_requests_mib` |
| `limits.ephemeral-storage` | 512192Mi | `github_runner_quota_ephemeral_storage_limits_mib` |
| `pods` | 22 | `github_runner_quota_pods` |

Requests and limits of each Pod:

| Pod | CPU requests / limits | Memory requests / limits | ephemeral-storage requests / limits |
|---|---|---|---|
| Runner (up to 20) | 500m / 2000m | 1024Mi / 2048Mi | 2Gi / 25Gi |
| Listener | 100m / 200m | 128Mi / 256Mi | 64Mi / 128Mi |
| Probe | 50m / 300m | 64Mi / 256Mi | 16Mi / 64Mi |

The limits of 20 runners, the listener and the probe add up to exactly 40500m and 41472Mi, with 22 Pods. These are the defaults in `group_vars/all/`; each environment overrides the hard max and the quota in `inventories/<env>/group_vars/<env>.yml`. **The memory limits usually add up to more than the node's physical memory, and the quota does not stop overcommit**: other Pods on the node are protected by Guaranteed QoS, the PriorityClass, Memory QoS and the node-usage throttling, and runner Pods that do not fit wait in Pending ([Job states and slots](#job-states-and-slots)). The runner's requests and limits are constants in `pod.go` and are also in `github_runner_pod_resources` in `group_vars/all/github_runner.yml` for the totals; the two must change together. The runner's memory request sits close to the measured peak of 886Mi: under memory pressure the kubelet evicts the Pods that exceed their requests the most first.

Target behavior: the probe row becomes the reconcile (`github_runner_reconcile_resources`, same values), so every total on this page stays the same; where this section names the probe, it means the reconcile. `[planned: 2026-12-21-remove-probe-dispatch]`

`local` (an OrbStack machine with 8 cores, about 8 GiB of memory and about 17 GiB of free disk) overrides these in `inventories/local/group_vars/local.yml`:

| Value | `local` | Why |
|---|---|---|
| Hard max `github_runner_max_runners` | 2 | Each runner has a 2048Mi memory limit, so two already take 4 GiB |
| Quota | cpu 4500m, memory 4608Mi, ephemeral-storage requests 4176Mi, limits 51392Mi, 4 Pods | Exactly the totals of 2 runners plus the listener and the probe |
| `perRepoMax` | 2 | Must not exceed the hard max |
| `capacityMin` | 1 | If the minimum equaled the hard max the slots would never move, and node-usage throttling could not be seen locally |

The ephemeral-storage limits add up to more than the disk: the 25Gi of each runner is in `pod.go` and cannot be changed for `local` alone. When a job fills the disk, the kubelet's eviction handles it.

- Before applying, the playbook adds up the CPU, memory, ephemeral-storage and Pod count of "hard max runners plus the listener plus the probe", and stops if they exceed the totals. **The ResourceQuota only blocks new Pods: if the totals are exceeded, the extra runner Pods simply fail to be created, the listener logs `pod_create_failed`, and nothing stops.**
- The listener Deployment uses `Recreate`: with 20 runners, the listener and the probe present, the Pod count is full, and the extra Pod of a RollingUpdate would be blocked by the quota.
- Runners, the listener and the probe all use the PriorityClass `ci-runner-low`: value `-100`, lower than Pods without a PriorityClass (0), with `preemptionPolicy: Never`. When the node runs short, runner Pods wait in Pending and preempt nothing; when the kubelet must evict Pods for memory pressure, CI goes first among Pods equally over their requests. The kernel OOM killer ignores the PriorityClass and looks at QoS; see [resource protection](k3s-host.md#resource-protection).
- Runner Pods are Burstable. The kubelet's Memory QoS sets `memory.high = request + 0.9 x (limit - request)` for them: near the limit they are slowed down first, and past `memory.max` they are still OOM-killed and that job fails.
- When a job writes more than its ephemeral-storage limit or an emptyDir's `sizeLimit`, the kubelet evicts the Pod. The limits are provisional and have not been revisited for whether nodefs and the data directory are on the same disk.

### Runner Pod network

The NetworkPolicy `ci-runner-public-egress-only` selects every runner Pod (labels `app.kubernetes.io/name: ci-runner` and `app.kubernetes.io/component: runner`). `ci-runners` has no default-deny NetworkPolicy, and a Pod that is not selected has unrestricted network access, so the admission rule `ci-runner-pod-template` requires Pods created by the listener to carry both labels, and `tests/test_runner_admission.py` checks that the labels admission enforces cover every key and value of the podSelector:

- No ingress is accepted.
- Egress only allows public addresses: `0.0.0.0/0` minus `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `127.0.0.0/8` and `100.64.0.0/10` (`github_runner_denied_networks`). This blocks the cluster (Pod CIDR `10.42.0.0/16`, Service CIDR `10.43.0.0/16`, including CoreDNS, the k3s API ClusterIP and Loki), the host's own private IPs and the LAN. The cluster is IPv4 only, and Pods have no IPv6 address.
- Ports are not limited; jobs actually use only 443 (GitHub, package sources, setup action downloads) and 53 (public nameservers).

DNS does not go through the cluster's CoreDNS: runner Pods use `dnsPolicy: None` with only the nameservers `1.1.1.1` and `8.8.8.8` (`github_runner_nameservers`, also written in `pod.go`) and no search domain. Nameservers must be public addresses; a private one would be blocked by the egress rule above and jobs could not resolve any name. The cost is that jobs cannot resolve cluster Service names or LAN host names.

The listener and the probe each have their own NetworkPolicy, unaffected by the one above:

| NetworkPolicy | Selects | Egress |
|---|---|---|
| `ci-listener-egress` | Listener | TCP 6443 (kube API) and 10250 (kubelet) to `<node IP>/32`; 53 to the two public nameservers; TCP 443 to the public internet (the same private ranges excluded) |
| `ci-probe-egress` | Probe | 53 to the two public nameservers; TCP 443 to the public internet |

Target behavior: `ci-probe-egress` is replaced by `ci-reconcile-egress`, which selects the reconcile and allows the same egress. `[planned: 2026-12-21-remove-probe-dispatch]`

Neither accepts ingress, and DNS is also `dnsPolicy: None` with public nameservers. The node IP is read at deployment; after the host changes IP, rerun `make deploy-runner`, or the listener cannot reach the kube API and the kubelet.

### Remaining risks between jobs

Every job gets a new Pod, so `_work`, the cache and the container file system are never shared with earlier jobs, and a runner's JIT config can take only one job and deregisters after it. What remains:

- Any admin of a served repository can open a pull request that runs a workflow they changed on the same pool of runners. With isolation in place they cannot reach the cluster API, Secrets, docker or the LAN, but they can reach the internet, use CPU and memory up to the Pod limits, and take slots of the shared pool.
- A green check on a runner only means "it ran on this Pod"; it is no basis for a security review.
- A repository-level scale set cannot restrict which workflows use it.

### What the workflow tests block

`tests/test_ci_workflow.py` reads the YAML in this repository's `.github/workflows/` and `examples/consumer-workflows/`. Whether a job may run self-hosted is decided with an allow list: only a job whose `runs-on` is the literal `ubuntu-latest` counts as GitHub-hosted; anything else (expressions, `vars.`, matrix, a bare scale set name, `[ubuntu-latest]`, `ubuntu-24.04`) is treated as possibly self-hosted. The test fails if any of these holds:

- A job in `.github/workflows/` has a `runs-on` other than the literal `ubuntu-latest`, or calls a reusable workflow with `uses:`; any workflow mentions `CI_SELF_HOSTED` or a scale set name. The exception is `compatibility.yml`: its jobs may also use the literals `ubuntu-24.04` and `macos-latest`, and it must reference no secret and have no `write` permission at any level. `ci.yml` and `release.yml` stay on `ubuntu-latest` only.
- A possibly self-hosted job in `examples/consumer-workflows/`:
  - has any `write` in its effective `permissions` (the workflow level when the job sets none; neither level set also counts, since the repository default applies then), or a string other than `read-all`;
  - references a secret, including `secrets.X`, `secrets['X']` and `toJSON(secrets)`, also through workflow-level `env`;
  - calls a reusable workflow with `uses:`;
  - has `sudo` in `run`, in a step's `shell` or in job or workflow `defaults`; or has `deploy-`, or `ansible-playbook` without `--syntax-check`, in `run`.
- Any workflow or template is triggered by `pull_request_target` or `workflow_run`.
- In `ci.yml`, `pull_request.types` is not `opened`, `synchronize`, `reopened`, `ready_for_review`, or `push` is not `main` only; any job's `if` does not start with the draft check (for `ci-ok`, `always() &&` followed by the draft check); a `make check` target is not run by any job; or a job is missing from the `needs` of `ci-ok`.
- A job in `release.yml` is not on `ubuntu-latest`, does not check out `main`, or mentions the `dev` branch.
- A third-party action is not pinned to a 40-character commit SHA.

`ci-ok` is the only required check, decided in `scripts/ci_ok.py`: `changes` must succeed, and every job must be success, or skipped on a pull request because its path filter saw no change (only `ansible`, `docs`, `agent-config`, `shell` and `go` have path filters; `test` and `hygiene` always run). **GitHub treats a skipped required check as passed, so `ci-ok` itself uses `always()` and must never be skipped outside a draft; if it were skipped, upstream failures would get through.**

This test is a guard against mistakes, not an isolation boundary: it only reads the literal workflow text, so a command hidden in a `Makefile` or `scripts/` is invisible to it, and once a template is copied into a served repository, changes made there are invisible here. Malicious pull requests are stopped by [Runner Pod isolation](#runner-pod-isolation) and [Runner Pod network](#runner-pod-network).

### Isolation self-test

A served repository keeps a copy of `runner-selftest.yml` (template in `examples/consumer-workflows/runner-selftest.yml`). It can only be triggered manually (`workflow_dispatch`), always runs on `<repo>-push`, and runs read-only checks inside a runner Pod. It prints how many items it checked, each item passes or fails explicitly, and any mismatch fails the whole job:

- `id -u` is not 0; `NoNewPrivs` in `/proc/self/status` is 1. It never calls `sudo`, so it does not break [What the workflow tests block](#what-the-workflow-tests-block).
- `/var/run/secrets/kubernetes.io/serviceaccount/token` does not exist; `/var/run/docker.sock` cannot be reached; `/dev/nvidia0` does not exist.
- It can kill its own child process (on a host whose kernel has AppArmor, containerd's default profile may prevent this; see [Runner Pod isolation](#runner-pod-isolation)).
- Connections to the k3s API ClusterIP, CoreDNS, the Loki ClusterIP, ports 6443 and 443 on the host IP, and another host on the same network all fail; `kubernetes.default.svc.cluster.local` does not resolve. k3s's NetworkPolicy (kube-router) blocks with `REJECT --reject-with icmp-port-unreachable`, which shows up in the Pod as `Connection refused` (measured in the original deployment environment), so a timeout, `Connection refused` and errors from the packet not being sent all count as blocked. A target that is not listening also gives `Connection refused`, so every target must first be confirmed reachable from the host.
- The nameservers in `/etc/resolv.conf` are exactly `1.1.1.1 8.8.8.8`, with no search domain.
- `getent hosts api.github.com` succeeds, and a connection to `api.github.com:443` succeeds.

What to enter as inputs is in [running the isolation self-test](../operations/runner-pool.md#run-the-isolation-self-test).

## Credentials

### Where the PATs come from

`deploy_runner.yml` reads `inventories/<env>/ci-runner.vault` on the Mac with `include_vars` (a control-node action, `no_log`); the values reach the host only over Ansible's SSH connection. Each PAT is looked up in this order:

| Order | Source | When it is used |
|---|---|---|
| 1 | The `listener` and `probe` keys of the PAT vault file | The vault file exists, the run is not `--check`, and it is not a removal (`github_runner_state: absent`). `make deploy-runner` and `make deploy-site` add `--ask-vault-pass` when the vault file exists, so the vault password is asked for at the start of the playbook |
| 2 | Environment variables `CI_LISTENER_PAT` and `CI_PROBE_PAT` | The vault file does not exist, or it lacks that key |
| 3 | A prompt without echo | Neither of the above. Without the listener PAT the run stops; without the probe PAT the probe is skipped |

Target behavior: the reconcile job reads the PAT stored under the `probe` key (else `CI_PROBE_PAT`, else the prompt, in the order above); the deploy copies it, through the Ansible variable `github_runner_probe_pat`, into the Secret `ci-reconcile-pat`, and without it the reconcile is skipped. That PAT is fine-grained, covers only the served repositories, and has only Actions: Read-only and Metadata: Read-only. The key, the environment variable, the Ansible variable and `make ci-pat-store FOR=probe` keep their names. `[planned: 2026-12-21-remove-probe-dispatch]`

`make ci-pat-store FOR=<listener|probe|both> [ENV=local]` writes the vault file on the Mac (`scripts/secrets_vault.py pat-store`):

- It asks for the PAT first and then the vault password, both through terminal prompts without echo. If no terminal can be opened it stops; it never falls back to reading stdin. The PAT and the vault password never go into argv or environment variables, are never written to a plaintext file, and are never printed.
- `listener` and `probe` replace only that key and keep the other; `both` stores the same value under both.
- Whitespace around the PAT is trimmed. If it is then empty, does not match the format of a classic or fine-grained PAT (the rule is `PAT_RE` in `scripts/secrets_vault.py`; whitespace inside also fails), the vault password is wrong, the existing vault file cannot be decrypted, or the existing vault file has keys other than `listener` and `probe`, it stops, leaves the vault file unchanged, and prints nothing of what was entered.
- When the vault file does not exist yet, the vault password must be entered twice and be at least 20 characters. The write goes to a temporary file that is then renamed, so a failure or an interruption never leaves a half-written file.
- It does not touch git: the vault file is not under version control, and no branch or commit is made.
- It encrypts and decrypts in-process with Ansible's `VaultLib`, the same approach as [ADR-0004](../adr/0004-encrypted-secrets-in-repo-with-ansible-vault.md); it never runs the `ansible-vault` CLI and never reads `ANSIBLE_VAULT_PASSWORD_FILE` or `ansible.cfg`.

**The vault file never goes into the repository, not even encrypted: this repository will be public, and a public encrypted file can be brute-forced offline.** The vault file exists only on the administrator's Mac and is lost with it, so it must be backed up separately; without a backup the only way out is to create new PATs on GitHub and store them again.

### Rotating PATs

Before a PAT expires, when its permissions change, or when a leak is suspected, rotate it as in [rotating the PATs](../operations/runner-pool.md#replace-the-pats):

1. Create a new PAT on GitHub and store it in the vault file with `make ci-pat-store`.
2. Run `make deploy-runner ENV=<env>`. The PAT hash changes, so the Pod template annotation `gh-self-runner/pat-sha256` changes and the listener is recreated.
3. Confirm the listener can open sessions and gets jobs, and the probe succeeds.
4. Revoke the old PAT on GitHub.

If the listener cannot open a session after the new PAT is deployed, put the old PAT back into the vault file and redeploy; the old PAT keeps working until it is revoked. If the vault password leaks, change the vault password and also rotate the PATs as above, revoking the old ones.

Target behavior: in step 3 the check for the reconcile is a `reconcile_cycle` with `gaps: 0`. `[planned: 2026-12-21-remove-probe-dispatch]`

### Where GitHub credentials live

| Credential | Where | Who can read it | What someone holding it can do |
|---|---|---|---|
| Listener PAT | Secret `ci-listener-pat` | The listener Pod; anyone with sudo on the host who can read k3s data | Act on the served repositories with that token's permissions (Administration write and Actions read) |
| Probe PAT | Secret `ci-probe-pat` | The probe Pod; same as above | Dispatch, cancel and delete workflow runs of the served repositories (Actions write) |
| JIT config | Secret `jit-<Pod name>`, and the environment variable of that runner container | The job in that runner Pod | Impersonate that runner to take one job |
| Listener and probe PATs | `inventories/<env>/ci-runner.vault` on the administrator's Mac (ansible-vault encrypted, not under version control) and its backup | The administrator with the vault password; neither the host nor CI has the vault password | Same as the two rows above |

Target behavior: the probe PAT row becomes the reconcile's PAT in the Secret `ci-reconcile-pat`, readable by the reconcile Pod and anyone with sudo on the host who can read k3s data; once narrowed, someone holding it can only read the runs and jobs of the served repositories. `[planned: 2026-12-21-remove-probe-dispatch]`

Outside the cluster, the PATs exist only in the PAT vault file; no plaintext file is needed on the Mac. `make hygiene-check` blocks GitHub tokens (classic and fine-grained, rules in `scripts/hygiene-check.sh`) and ansible-vault encrypted files in files tracked by git; on failure it lists only file names and line numbers, never the token. A PAT that has been pushed anywhere counts as leaked: rotate it and revoke the old one as in [Rotating PATs](#rotating-pats).

## Lifecycle

### Runner version and upgrades

Runner auto-update is off (`DisableUpdate` on the scale set): an auto-update would replace the binaries inside the container and no longer match the version in the image.

GIVEN `github_runner_version` in `group_vars/all/versions.yml` and the base image in `images/ci-runner/Dockerfile` are raised together, WHEN the administrator runs `make deploy-bundle` to rebuild the runner image and then `make deploy-runner`, THEN the listener config (`runnerImage`) and the admission rule switch to the new image and the listener is recreated; runner Pods created after that use the new image, and runner Pods already running finish on the old one. The tools image (`images/ci-tools/`, `ci-scheduler/`) is upgraded the same way, and the listener and probe move to the new tag. Target behavior: the listener and the reconcile move to the new tag. `[planned: 2026-12-21-remove-probe-dispatch]`

GitHub rejects runner versions that are too old (an upgrade is needed within about 30 days of a new release; not checked against the official documentation). If the deadline passes without an upgrade, runners can no longer receive jobs; handle it as in [When runners cannot take jobs](#when-runners-cannot-take-jobs).

### When runners cannot take jobs

GIVEN a served repository has `CI_SELF_HOSTED` set to `true`, WHEN the listener cannot start, sessions cannot open, the PAT is invalid, runner Pods cannot be created, or the host or k3s is down, THEN:

- That repository's pool jobs stay queued.
- That repository's required checks get no result until GitHub's queue timeout (24 hours; not checked against the official documentation) cancels the jobs.
- The probe times out, and the "Runner cannot pick up jobs" alert fires within 15 minutes (see [CI alerts and dashboard](observability.md#ci-alerts-and-dashboard)).
- Target behavior: there is no probe. "Listener is not polling" fires within 20 minutes when the listener is down, its sessions cannot open or its PAT is invalid, also while every repository is idle. "Runner cannot pick up jobs" (`job_start_overdue`) and "Runner Pods keep failing" (`pod_retries_exhausted`) fire 10 to 25 minutes after a real job is assigned and no runner starts it. **While every served repository is idle, a pool that can still poll GitHub but cannot run a job (a broken runner image, a JIT failure, a runner that cannot reach GitHub) raises no alert until the next real job is assigned.** The rules are in [CI alerts and dashboard](observability.md#ci-alerts-and-dashboard). `[planned: 2026-12-21-remove-probe-dispatch]`

When a PAT expires, is revoked, or its creator loses repository admin, the listener cannot open sessions, cannot issue JIT configs and cannot read the queue through REST, and CI keeps queueing.

### Fall back to GitHub-hosted

GIVEN the pool has a problem, WHEN a repository admin sets that repository's `CI_SELF_HOSTED` to `false`, THEN every run triggered after that uses `ubuntu-latest` and carries no scale set label. No pull request is needed, and the cluster is not touched:

```bash
gh variable set CI_SELF_HOSTED --body false --repo <owner>/<repo>
```

- Set it to `false` rather than deleting it: if the organization has a variable of the same name, deleting the repository's variable makes the organization's value apply.
- Switching is a manual variable change; jobs never overflow to GitHub-hosted automatically. Changing the variable does not make queued jobs choose a runner again: cancel the queued runs and trigger them again on the right commit. A rerun keeps the original event's SHA and ref; if a rerun still carries the old scale set label, trigger a new run instead.
- The `runs-on` of `runner-selftest.yml` ignores the switch, so do not trigger it during a fallback.
- `ci-probe.yml` follows the switch to `ubuntu-latest`: **during a fallback the probe measures GitHub-hosted runners, so "Runner cannot pick up jobs" stays silent even if the pool is broken**, and every round spends GitHub-hosted minutes.
  Target behavior: nothing dispatches `ci-probe.yml`, so this case goes away. `[planned: 2026-12-21-remove-probe-dispatch]`

### Removing the pool

| Task | How | What the system does |
|---|---|---|
| Remove one repository | Take it out of the repository list and run `make deploy-runner` | The listener config no longer has that repository; after the listener is recreated it no longer connects to the repository's two scale sets. The two scale sets on GitHub are not deleted automatically |
| Remove everything | `make remove-runner ENV=<env>` (`deploy_runner.yml -e github_runner_state=absent`) | Deletes the whole `ci-runners` namespace (the listener, probe, runner Pods, Secrets and ConfigMaps are all in it; waits up to 300 seconds), then the PriorityClass `ci-runner-low`, the ValidatingAdmissionPolicies and Bindings `ci-runner-pod-template` and `ci-listener-secrets`, and the ClusterRole and ClusterRoleBinding `ci-listener-node-stats`. If the host still has the AppArmor profile `/etc/apparmor.d/ci-runner` from an old version, it is deleted (unloaded first if the kernel has AppArmor and the profile was loaded; skipped otherwise). It prints the scale sets to delete by hand on GitHub. Last, it cleans the CI content out of Grafana: it deletes the five alert rules and confirms Grafana no longer has them before deleting the alert and dashboard ConfigMaps, then waits for the dashboard to disappear and deletes the empty `CI` folder (details in [how the CI content is deployed and removed](observability.md#deploying-and-removing-ci-content); if Grafana does not exist it only warns, and if Grafana is still an old version without sidecars it stops and asks for `make deploy-observability` first). It needs no PAT, does not read the PAT vault file and does not ask for the vault password, so removal still works when the vault file is lost or the vault password forgotten |

Scale sets on GitHub can only be deleted with a token that has Administration write. Removal does not touch GitHub; a repository admin deletes them on the web as in [removing everything](../operations/runner-pool.md#remove-everything). A scale set left behind receives no jobs without a listener; it just stays on the repository's Runners page.

Target behavior: removal deletes the reconcile with the namespace, and the Grafana cleanup deletes the eight alert rules plus the two old uids listed under `deleteRules` (`ci-runner-probe-failing`, `ci-runner-probe-cycle-missing`). `[planned: 2026-12-21-remove-probe-dispatch]`

**Before a repository is made public, it MUST be removed from the pool first.** Fork pull requests of a public repository can run code in runner Pods, and making a repository public gives no warning. The private check at deployment only holds at the moment `make deploy-runner` runs; a repository made public afterwards is not stopped.

## Configuration

The values that shape the pool live in `group_vars/all/github_runner.yml` (defaults) and `group_vars/all/versions.yml` (runner version); each environment overrides them in `inventories/<env>/group_vars/<env>.yml`, and sets the repository list in its untracked `inventories/<env>/host_vars/<host>.yml`. Every variable and its default is listed in [`../configuration/runner-pool.md`](../configuration/runner-pool.md). The main ones:

| Variable | Default | What it controls |
|---|---|---|
| `github_runner_repos` | `[]` | Served repositories (`name`, `url`); deployment stops while empty |
| `github_runner_max_runners` | `20` | Hard max (`hardMax`) |
| `github_runner_listener_settings` | see [Shared pool and listener](#shared-pool-and-listener) | `capacityMin` 2, `memAvailableMinPercent` 15, `cpuMaxPercent` 80, `capacityStep` 1, `demandInterval` 15s, `usageInterval` 30s, `maxWait` 15m, `perRepoMax` 3, `repoMax` `{}`, `scaleSetPrefix` `""` |
| `github_runner_quota_*` | see [Resource limits](#resource-limits) | ResourceQuota totals of `ci-runners` |
| `github_runner_pod_resources` | requests 500m, 1024Mi, 2048Mi; limits 2000m, 2048Mi, 25600Mi | Runner requests and limits used for the totals (must match `pod.go`) |
| `github_runner_nameservers` | `1.1.1.1`, `8.8.8.8` | DNS of runner Pods |
| `github_runner_denied_networks` | private, loopback, link-local and CGNAT ranges | What runner egress excludes |
| `github_runner_probe_timeout_minutes` | `15` | How long the probe waits per repository |
| `github_runner_probe_skip_window_minutes` | `10` | Skip window for repositories with real jobs (0 probes every round) |
| `github_runner_probe_refs`, `github_runner_probe_default_ref` | `{}`, `main` | Branch the probe dispatches on |
| `github_runner_version` | `2.338.2` | Runner version (must match the `FROM` of `images/ci-runner/Dockerfile`) |

Target behavior: `github_runner_probe_timeout_minutes`, `github_runner_probe_skip_window_minutes`, `github_runner_probe_refs` and `github_runner_probe_default_ref` are removed, and values still set in an inventory are ignored. `github_runner_probe_resources` becomes `github_runner_reconcile_resources` with the same defaults. `github_runner_probe_pat` keeps its name. `[planned: 2026-12-21-remove-probe-dispatch]`

## Contracts

### Prerequisites

| Item | Status |
|---|---|
| The repository is private, cannot be forked, and fork pull requests do not trigger workflows | Must hold for every served repository; deployment only checks private automatically |
| No Actions secret at repository or environment level is available to these repositories | Must hold for every served repository; deployment does not check it |
| Changing repository variables, deleting scale sets | Repository admin |
| Running `deploy_runner.yml` on the Mac | An administrator who can SSH into the host and has sudo, with the vault file and the vault password on that Mac |
| k3s is installed and `bundle/` has the runner and tools images | `deploy_k3s.yml` and `make deploy-bundle` have run |
| Credentials that can manage repository runners may be stored in the cluster | Accepted; the reasons are in ADR-0003 under [`../adr/`](../adr/) |
| `actions/scaleset` accepts fine-grained PATs for the listener and the probe | Verified on `local` (see [Verified on `local`](#verified-on-local)) |

If `actions/scaleset` did not accept fine-grained PATs, the fallback is to drop scale sets: each job's `runs-on` carries its own label made from a hard-coded job key, `github.run_id`, `github.run_attempt` and every matrix value (**not `github.job`: it is null when `runs-on` is evaluated, so every job of a run would get the same label**), and the listener polls queued jobs and uses `POST /repos/{owner}/{repo}/actions/runners/generate-jitconfig` to create a runner with only that label. ARC is not an option.

### Cluster objects

Objects in the namespace `ci-runners` carry `gh-self-runner/managed-by: gh-self-runner` (see [labels](k3s-host.md#labels)):

| Object | Kind | Owner | Details |
|---|---|---|---|
| `ci-runners` | Namespace | `github_runner` role | Pod Security enforce, warn and audit all `restricted` |
| `ci-runners` | ResourceQuota | `github_runner` role | See [Resource limits](#resource-limits) |
| `ci-runner`, `ci-listener`, `ci-probe` | ServiceAccount | `github_runner` role | `ci-runner` and `ci-probe` mount no token |
| `ci-listener` | Role, RoleBinding | `github_runner` role | See [Separated permissions](#separated-permissions) |
| `ci-runner-public-egress-only`, `ci-listener-egress`, `ci-probe-egress` | NetworkPolicy | `github_runner` role | See [Runner Pod network](#runner-pod-network) |
| `ci-listener-config` | ConfigMap | `github_runner` role | The listener's `config.json` |
| `ci-listener-pat`, `ci-probe-pat` | Secret | `github_runner` role | Key `token`; mounted only as files into their own Pods |
| `jit-<runner Pod name>` | Secret | Listener | Key `jitconfig`; ownerReference to that runner Pod, garbage-collected with it |
| `ci-listener` | Deployment | `github_runner` role | 1 replica, `Recreate`, tools image, `imagePullPolicy: Never` |
| `ci-probe` | CronJob | `github_runner` role | See [Queue time and availability probe](#queue-time-and-availability-probe) |
| Runner, one per job | Pod | Listener | Labels `app.kubernetes.io/name: ci-runner`, `app.kubernetes.io/component: runner`, `gh-self-runner/managed-by`, `gh-self-runner/scale-set: <scale set name>`, `gh-self-runner/job-repo`, `gh-self-runner/job-ref` (the listener does not pass it, so it is empty) and `gh-self-runner/job-event` (`push` or `pr`), plus annotations of the same names; environment variables `GH_SELF_RUNNER_IMAGE` (runner image name and tag), `GH_SELF_RUNNER_JOB_REPO`, `GH_SELF_RUNNER_JOB_REF` and `GH_SELF_RUNNER_JOB_EVENT`; runner image, `imagePullPolicy: Never` |

Target behavior: the ServiceAccount and CronJob `ci-probe`, the NetworkPolicy `ci-probe-egress` and the Secret `ci-probe-pat` are replaced by the ServiceAccount and CronJob `ci-reconcile` (label `app.kubernetes.io/component: reconcile`, no token mounted; see [Queue time and availability probe](#queue-time-and-availability-probe)), the NetworkPolicy `ci-reconcile-egress` and the Secret `ci-reconcile-pat`. The deploy deletes the four old objects ([Deployment and registration](#deployment-and-registration)). `[planned: 2026-12-21-remove-probe-dispatch]`

The `monitoring` namespace holds two ConfigMaps placed by `github_runner`: `grafana-dashboard-ci-runner` (the CI dashboard) and `grafana-alert-ci-runner` (the five alert rules). They carry `gh-self-runner/managed-by`, and Grafana's sidecars load them (see [how the CI content is deployed and removed](observability.md#deploying-and-removing-ci-content)). Deployment first confirms that Grafana has the sidecars that load them and stops if not.

Target behavior: `grafana-alert-ci-runner` holds eight alert rules and lists `ci-runner-probe-failing` and `ci-runner-probe-cycle-missing` under `deleteRules`. `[planned: 2026-12-21-remove-probe-dispatch]`

Cluster-scoped objects: the PriorityClass `ci-runner-low`; the ClusterRole and ClusterRoleBinding `ci-listener-node-stats`; the ValidatingAdmissionPolicies and ValidatingAdmissionPolicyBindings `ci-runner-pod-template` and `ci-listener-secrets`. The pool keeps no files on the host.

Objects on GitHub: two repository-level scale sets per repository (`<repo>-push`, `<repo>-pr`). A runner appears in the repository's Runners list only while it runs a job; when idle, `total_count` of `gh api repos/<owner>/<repo>/actions/runners` is 0.

**Served repositories read the scale set names and the runner Pod's environment variables**: if the `<repo>-push` and `<repo>-pr` naming, `scaleSetPrefix`, or the `GH_SELF_RUNNER_*` names change, the served repositories' `runs-on` and cache keys must change with them. A `runs-on` that does not match makes jobs queue forever; a cache key whose variable is missing just misses, with no error.

### stdout events

The listener and the probe print one JSON object per line, each with `event` and `ts` (RFC 3339, UTC). The event names and fields that Grafana's alerts and dashboard query are locked by `tests/ci_events.py` (all probe events plus `capacity_limit`, `slot_repo_capped`, `repo_slots`, `pod_unschedulable` and `pod_unschedulable_released` from the listener). If an event name or field changes, `roles/github_runner/templates/ci-runner-alerts.yaml.j2` and `roles/github_runner/files/ci-runner-dashboard.json` must change with it, or an alert either fires forever because it finds no data, or stays quiet forever because it reads the wrong field.

Target behavior: `tests/ci_events.py` lists no `probe_*` event and adds, with their fields, `poll_ok`, `job_start_overdue`, `reconcile_cycle`, `pod_retries_exhausted`, `demand_read_failed`, `pod_create_failed`, `pod_failed_reclaimed`, `pod_pending_reclaimed` and `listener_start`, which the new alerts and panels query. `[planned: 2026-12-21-remove-probe-dispatch]`

| Event | Emitted by | Fields | Meaning |
|---|---|---|---|
| `listener_start`, `listener_stop` | Listener | `repos`, `namespace` (start only) | Start and exit |
| `reconciled` | Listener | `scale_set`, `pods`, `assigned`, `running` | Startup reconciliation done, one per scale set |
| `session_conflict_retry` | Listener | `scale_set`, `attempt`, `retry_in`, `error` | Opening a session got a 409; retrying after a back-off |
| `session_open_failed`, `session_open_giving_up` | Listener | `scale_set`, `attempt` or `attempts`, `error` | Opening a session failed; after 3 failures on the same scale set the listener gives up and exits |
| `session_close_failed` | Listener | `scale_set`, `error` | Closing a session at exit failed |
| `poll_failed` | Listener | `scale_set`, `error`, `fatal` | A long-poll failed; `fatal: true` means 6 in a row and the process exits |
| `demand_read_failed`, `demand_rate_limited`, `demand_snapshot_expired` | Listener | `repo`, `error` (`age_seconds` for expired) | Reading the queue through REST failed, was paused by a rate limit, or the last queue was dropped after 5 minutes |
| `capacity_limit` | Listener | `from`, `to`, `usage_ok` | The slot limit changed |
| `slot_granted` | Listener | `repo`, `scale_set`, `job_id`, `priority`, `queue_seconds` | A slot was granted |
| `slot_repo_capped`, `repo_slots` | Listener | `repo`, `held`, `cap` (plus `limit` for `repo_slots`) | A repository at its cap got no slot; each repository's usage, cap and slot limit ([Per-repository cap](#per-repository-cap)) |
| `pod_created`, `pod_create_blocked`, `pod_create_failed` | Listener | `scale_set`, `pod` (plus `reason` and `pods` when blocked, `quota_rejected` and `error` when failed) | A runner Pod was created, not created because the hard max was reached, or failed to be created |
| `pod_failed_reclaimed`, `pod_pending_reclaimed`, `pod_retries_exhausted` | Listener | `scale_set`, plus `pod` (reclaimed) or `failures` and `hint` (exhausted) | A Failed or stuck Pending Pod was reclaimed; Pod creation stopped after 3 failures in a row |
| `pod_unschedulable`, `pod_unschedulable_released` | Listener | `scale_set`, `pod` (plus `pending_seconds`) | A Pod the node cannot fit has waited 30 minutes, then one every 30 minutes; an unschedulable Pod was deleted because its job was cancelled |
| `pod_delete_failed` | Listener | `pod`, `error` | Deleting a Pod failed |
| `pod_list_failed` | Listener | `error` | Listing Pods failed |
| `job_started`, `job_completed` | Listener | `scale_set`, `runner`, `request_id` (plus `result` on completion) | GitHub reported a job start or end |
| `probe_sample`, `probe_cycle`, `probe_cancel_failed`, `probe_stale_cancelled`, `probe_stale_sweep_failed`, `probe_skip_check_failed`, `probe_run_deleted`, `probe_delete_failed` | Probe | See `tests/ci_events.py` | See [Queue time and availability probe](#queue-time-and-availability-probe). Target behavior: no longer printed. `[planned: 2026-12-21-remove-probe-dispatch]` |
| `job_queue_time`, `job_cancelled_before_start`, `reconcile_gap` | Probe | See `tests/ci_events.py` | Same as above. Target behavior: printed by the reconcile. `[planned: 2026-12-21-remove-probe-dispatch]` |
| `poll_ok` | Listener | `scale_set`, `assigned`, `running` | A long-poll returned without error; the first after start, then at most once per 5 minutes per scale set `[planned: 2026-12-21-remove-probe-dispatch]` |
| `job_start_overdue` | Listener | `scale_set`, `request_id`, `waited_seconds` | A job assigned to the scale set had no `JobStarted` or `JobCompleted` within 10 minutes; repeated every 10 minutes while it still waits `[planned: 2026-12-21-remove-probe-dispatch]` |
| `reconcile_cycle` | Reconcile | `repos`, `gaps` | A reconcile run finished; not printed when the run was stopped `[planned: 2026-12-21-remove-probe-dispatch]` |

JIT configs and PATs never appear in any event: the listener never puts them in event fields and replaces a JIT config in an error message with `[redacted]`; in the probe's events, any string containing the token is replaced entirely with `[redacted]`. Target behavior: the same replacement applies to the reconcile's events. `[planned: 2026-12-21-remove-probe-dispatch]`

## Verification status

The pool was deployed once from scratch on `local` (an arm64 OrbStack machine on a Mac, running amd64 images through Rosetta) on 2026-12-18. The validation repository is one private repository, the only one served. No production host has been deployed yet.

### Locked by tests

- The Go tests of `ci-scheduler` lock the listener's selection, slots, per-repository cap, Pending handling, reconciliation, events and the runner Pod template (including a property test that no repository is assigned more jobs than its cap under random events, and `runner-pod.golden.json`), plus the probe's skipping, deleting, sweeping and cancelling of leftover runs, and reconciliation.
- `tests/` renders the templates with jinja2 and evaluates conditions, locking the quota and the `validate.yml` sums (`tests/test_github_runner.py`), the CEL of the admission rules (`tests/test_runner_admission.py`, `tests/test_listener_secret_admission.py`), the listener and probe templates, how PATs are read and `make ci-pat-store` (`tests/test_ci_pat_vault.py`), and the workflow guard rails (`tests/test_ci_workflow.py`).
- Target behavior: a Go test fails when a non-test file of `ci-scheduler/` contains `/dispatches`, `/cancel`, `/force-cancel` or `/rerun`, or when `internal/ghrest` uses a method other than `GET`; a reconcile test against an HTTP test server fails on any non-`GET` request during a full run over 2 repositories; a reconcile test shows `reconcile_cycle` with `repos` and `gaps` after a run with one failing repository, and a config test that an `@ref` in `RECONCILE_REPOS` is rejected; controller tests lock `poll_ok` and `job_start_overdue`; template tests lock the CronJob `ci-reconcile`, the deletion of the old probe objects, and that `ci-reconcile-pat` is filled from `github_runner_probe_pat`. `[planned: 2026-12-21-remove-probe-dispatch]`
- `make ansible-check` runs syntax-check and ansible-lint (production profile) against the example inventory of every environment (`local` and `server`).

### Verified on `local`

- `make deploy-site ENV=local` finished with `failed=0` on a clean machine; on the second run only the two PAT Secrets were changed.
- `actions/scaleset` accepted the fine-grained PATs, the listener was Running, and both scale sets of the validation repository logged `reconciled`.
- The listener read node usage with its own identity: `capacity_limit` went from 1 to 2 with `usage_ok` `true`.
- With `CI_SELF_HOSTED` set to `true`, the push `lint` ran and succeeded on a `<repo>-push-*` runner, and `setup-python` and `setup-terraform` both worked in the runner image; the PR `lint` was dispatched to a `<repo>-pr-*` runner (not waited for). After switching to `false`, all push jobs ran on `ubuntu-latest`.
- The probe: `covered` while real jobs ran; otherwise `probe_sample` was `success`, followed by `probe_run_deleted`, and looking the run up on GitHub returned 404. The leftover-run sweep at the start of each round could list runs with the probe PAT, and three rounds had no `probe_stale_sweep_failed`.
- Queue-time reconciliation (2026-12-18): in one push, `smoke` (`ubuntu-latest`, started 14:41:14) was not reported; `lint` (`<repo>-push`, started 14:41:33) was reported by the 14:45 round (window `[14:40, 14:45)`); the 14:50 round did not report `lint` again and only reported `ci-ok`, which started at 14:48:19. The job `labels` returned by the real API are exactly the scale set names.
- All 16 items of `runner-selftest.yml` passed (non-root, NoNewPrivs, no ServiceAccount token, no docker.sock, can kill its child process, no access to the cluster or the host, DNS only through public nameservers).
- Grafana's `CI` folder had the dashboard "CI runner" and 5 alert rules, all with health `ok`; none of the dashboard's 12 queries returned an error. Queue time, probe and slot panels had data; the failure, cancellation and per-repository-cap counts had no events at the time and showed 0.
- `make remove-runner ENV=local` deleted `ci-runners`, the PriorityClass `ci-runner-low`, both admission rules and bindings, and the ClusterRole and ClusterRoleBinding `ci-listener-node-stats`, and also cleared the five CI alert rules, the dashboard and both ConfigMaps from Grafana (how far the Grafana part was verified on `local` is in [observability verification](observability.md#verification-status)).

### Not yet verified

- The sweep actually cancelling a leftover probe run and printing `probe_stale_cancelled`: that needs a round whose cancel failed, which has not happened yet.
- seccomp actually blocking calls: system calls that Rosetta emulates itself on `local` (such as `uname`) never reach the kernel, so seccomp cannot block them, and only the profile being applied can be checked. This needs a native amd64 host.
- A kernel with AppArmor (for example Ubuntu 26.04): containerd's default AppArmor profile may stop jobs from killing child processes, and PSS restricted does not allow `Unconfined`. The `local` kernel has no AppArmor, so this cannot come up there.
- Whether the dashboard counts are drawn correctly when failure, cancellation and per-repository-cap events happen.
- The listener logging `demand_read_failed` when Actions read is removed.
- Attempts to exceed permissions with the runner, listener and probe identities (reading other Secrets, exec, attach, `nodes/proxy`, other namespaces, creating Pods outside the template, cancelling ordinary CI runs) all being rejected. `runner-selftest.yml` only checks from inside a runner and does not cover the listener and probe identities.
- Deleting the scale sets on GitHub after removal: a manual step, not tested.
- Crashing the listener after a slot is granted, after GitHub assigns, when the quota rejects a Pod, while a Pod is Pending, and when a job is cancelled before its runner starts: after the restart no runner is created twice, no slot is held twice, no job is silently lost and no slot leaks forever.
- GitHub assigning the oldest job first when one scale set has several jobs queued and capacity goes up by 1.
- A job writing past its ephemeral-storage limit being evicted without the node entering DiskPressure.
- Queue time and performance under Rosetta: `local` only checks that things work.
- Target behavior, to verify on `local` after the upgrade: `job_queue_time` for a real job within 10 minutes of its start, in the window that contains its `started_at`; `reconcile_cycle` every 5 minutes for 30 minutes with `gaps: 0`, using a PAT whose GitHub settings page shows only Actions: Read-only and Metadata: Read-only; a deploy over a cluster that has `cronjob/ci-probe` leaving none of the four probe objects, with and without a probe PAT (without one: the `[SKIPPED]` line and `failed=0`); and how long a reconcile-only run takes against the 240-second deadline. `[planned: 2026-12-21-remove-probe-dispatch]`
