**English** | [繁體中文](./ci-runner.zh-TW.md)

# Shared pool of self-hosted CI runners

This page covers the shared pool itself: the listener in the k3s namespace `ci-runners`, the runner Pods it creates on demand, and the reconcile CronJob. It describes how they are deployed, how jobs are scheduled and counted against slots, permissions, isolation, scaling, upgrades, fallback and removal; how a served repository switches between the shared pool and GitHub-hosted runners; and how the listener and probe PATs are encrypted on the administrator's Mac and handed to a deployment. Today the pool serves one private validation repository, in one environment, `local`. The repository also ships the example environment `server`, which has not been deployed ([valid environments](k3s-host.md#what-makes-an-environment-valid)). No component of the pool creates, cancels, re-runs or deletes a workflow run in a served repository.

The host, k3s, kubelet Memory QoS, bundling and the airgap image import are in [`k3s-host.md`](k3s-host.md). Alloy, Loki, Grafana, and the CI alert rules and dashboard (deployed and removed by the `github_runner` role) are in [`observability.md`](observability.md#ci-alerts-and-dashboard), together with [how the CI content is deployed and removed](observability.md#deploying-and-removing-ci-content). Operating steps are in [`../operations/runner-pool.md`](../operations/runner-pool.md) and [`../getting-started/onboard-a-repository.md`](../getting-started/onboard-a-repository.md); the reasons behind the design are in [`../adr/`](../adr/). Workflow templates for served repositories are in [`examples/consumer-workflows/`](../../examples/consumer-workflows/README.md).

## Overview

A served repository opts in with one repository variable, `CI_SELF_HOSTED`. Its jobs then target one of two runner scale sets that the listener registers for it on GitHub: one for `push` and `workflow_dispatch`, one for everything else. The listener is a single Deployment that holds a session with every scale set, reads the queue through the GitHub REST API, and decides which scale set gets the next free slot: push before pull request, with an aging rule so pull requests do not wait forever, and a cap per repository. When GitHub assigns a job, the listener creates a one-job runner Pod from a fixed template and deletes it when the job ends. The number of slots follows node usage between a minimum and a hard max.

Runner Pods run as non-root with no capabilities, no Kubernetes credentials and no access to the cluster, the host or the LAN; an admission policy locks the Pod template the listener may create. The reconcile CronJob `ci-reconcile` reports the real queue time of jobs on the pool every 5 minutes with read-only GitHub requests. Nothing runs a synthetic job in a served repository: the pool's health alerts come from listener and reconcile events only. All numbers are JSON events on stdout, which Grafana reads from Loki.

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
| Probe PAT | The GitHub credential the reconcile uses, in the Secret `ci-reconcile-pat`. A separate fine-grained PAT covering only the served repositories: Actions read and Metadata read. It keeps the name of the probe that versions before v0.4.0 ran; see [Where the PATs come from](#where-the-pats-come-from). |
| PAT vault file | `inventories/<env>/ci-runner.vault`: the listener and probe PATs, encrypted as a whole file with ansible-vault, with only the keys `listener` and `probe`. **Not under version control** (`.gitignore` blocks it); it lives only on the administrator's Mac and must be backed up separately. The vault password is only on the Mac too. |
| Reconcile | The CronJob `ci-reconcile`, one run every 5 minutes: it lists the runs and jobs of every served repository with `GET` requests only and prints the queue time of real jobs for the previous clock-aligned 5-minute window. It dispatches nothing. The program is `ci-scheduler/cmd/reconcile`. Versions before v0.4.0 ran a probe CronJob `ci-probe` instead, which dispatched `ci-probe.yml` in every served repository; the deploy deletes what it left ([Deployment and registration](#deployment-and-registration)). |
| Runner image | `gh-self-runner-runner:<runner version>-<12-character hash>`. Built on the official `ghcr.io/actions/actions-runner` (pinned by the digest of its linux/amd64 manifest), with `git`, `make`, `python3`, `perl`, `libxml2-utils` (`xmllint`), `jq` and shellcheck 0.11.0 from the official release added, and sudo removed. The Dockerfile is in `images/ci-runner/`, built by `bundle.yml`. |
| Tools image | `gh-self-runner-tools:<12-character hash>`, distroless static nonroot, holding the two binaries `/listener` and `/reconcile`. The Dockerfile is in `images/ci-tools/`, built by `bundle.yml`. |

## How it works

### Which jobs run where

Every job of this repository's own CI (`.github/workflows/ci.yml` and `release.yml`) runs on GitHub-hosted `ubuntu-latest`. `runs-on` may only be that literal value and never reads a switch. This repository will be public and fork pull requests trigger its CI, so **once one of its jobs can run on the shared pool, anyone can run code in a runner Pod by opening a fork pull request**. Keeping it off the pool also means this repository's CI still works when the pool is broken, which is when it is needed to fix the pool. The CI runs every item of `make check`, including pytest and ruff format.

A served repository switches with `CI_SELF_HOSTED`:

| Job | `CI_SELF_HOSTED` is `true` | Otherwise |
|---|---|---|
| Pool-eligible jobs triggered by `push` and `workflow_dispatch` | `<repo>-push` | `ubuntu-latest` |
| Pool-eligible jobs triggered by any other event (`pull_request`, `schedule`) | `<repo>-pr` | `ubuntu-latest` |
| `selftest` in `runner-selftest.yml` | `<repo>-push` (ignores the switch) | `<repo>-push` |

Nothing dispatches or reads `ci-probe.yml` any more. A served repository that still has a copy from before v0.4.0 may delete it at any time; deleting it is not required.

- How to write `runs-on` in a served repository's own workflows (the same expression as in [`examples/consumer-workflows/README.md`](../../examples/consumer-workflows/README.md), with the placeholder repository `example-repo`; a real repository only changes the scale set names):

  ```yaml
  runs-on: >-
    ${{ vars.CI_SELF_HOSTED != 'true' && 'ubuntu-latest' ||
    (contains(fromJSON('["push","workflow_dispatch"]'), github.event_name) && 'example-repo-push' || 'example-repo-pr') }}
  ```

  **The mapping from event to scale set lives in the served repository's workflow, and the listener cannot check it: if it is wrong, the job still runs, only in the other class, and nothing reports an error.**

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
6. The two images are imported from the records in `bundle/ci-runner-image` and `bundle/ci-tools-image` (`roles/airgap_images`; see [the airgap image import](k3s-host.md#airgap-image-import)). If a record does not match the `<name>:<tag>` format, the run stops and tells you to rerun `make deploy-bundle`. Just before the import, the role creates the deploy directories it writes to (`infra_deploy_dir`, `manifests`, `airgap` and `airgap/images`, root, mode 0700), so a host where `deploy_k3s.yml` never ran works too; this is after every stop above, so a stopped run still changes nothing.
7. The namespace `ci-runners` is applied (Pod Security enforce, warn and audit all `restricted`), then the ResourceQuota, the ServiceAccount `ci-runner`, the runner NetworkPolicy and the PriorityClass.
8. The node's IPv4 InternalIP is read, the probe objects of earlier versions are deleted from `ci-runners` (see below), and the listener and reconcile NetworkPolicies (`ci-listener-egress`, `ci-reconcile-egress`) are applied.
9. The two admission rules are applied (ValidatingAdmissionPolicy `ci-runner-pod-template` and `ci-listener-secrets`, each with a Binding of the same name). They must be in force before the listener starts.
10. The Secret `ci-listener-pat` is created with server-side apply over stdin.
11. The listener's ServiceAccount, Role, ClusterRole, ConfigMap `ci-listener-config` and Deployment `ci-listener` are applied. The sha256 of the config and the sha256 of the listener PAT each go into a Pod template annotation (`gh-self-runner/config-sha256`, `gh-self-runner/pat-sha256`; the PAT hash is computed in a `no_log` task), so a change to either makes the Deployment recreate the listener. The listener reads the PAT only once at startup, so changing the PAT always needs a recreate.
12. The reconcile: its PAT is looked up the same way (vault key `probe`, `CI_PROBE_PAT`, prompt). If there is none, a `[SKIPPED]` line is printed, the reconcile is not deployed, and any `ci-reconcile` objects already in the cluster are left as they are; the old probe objects are still deleted in step 8. Otherwise the Secret `ci-reconcile-pat` and the ServiceAccount and CronJob `ci-reconcile` are applied.
13. The alert rules are rendered from `roles/github_runner/templates/ci-runner-alerts.yaml.j2` with the repository list, and they and the CI dashboard are applied as ConfigMaps in `monitoring` for Grafana's sidecars to load.

Right after step 2, before anything on the host changes, the host is checked for AppArmor: it has AppArmor when `/sys/kernel/security/lsm` lists `apparmor` and `/sys/kernel/security/apparmor/profiles` exists; a host with AppArmor but without `apparmor_parser` stops the run there. Between steps 8 and 9 the profile is installed and loaded, and the result decides the admission rule of step 9 and `appArmorProfile` in the listener config of step 11 (see [Runner Pod AppArmor profile](#runner-pod-apparmor-profile)).

Two deploys against the same host at once are not supported, and the profile tasks get no extra handling for it.

- PATs reach `kubectl apply --server-side` only over stdin: never on a command line, never as a file on the host. `deploy_runner.yml` turns on pipelining, so module arguments do not land in a temporary file either. Every task that touches a PAT is `no_log`.
- A rerun with no config change reports `changed=0`, except the two PAT Secrets (server-side apply always counts as changed).
- `make deploy-runner-check` and `make deploy-site-check` run `--check --diff`: they do not read the vault file, do not prompt for PATs, do not create Secrets, and only list the objects that would be created or changed. Without a PAT, `gh-self-runner/pat-sha256` keeps the value of the listener running in the cluster, so the diff does not show a listener recreate for that reason.
- There is no registration token: the listener creates runners on demand with JIT configs.

Deleting the probe objects of earlier versions (step 8): the deploy deletes `cronjob/ci-probe`, `secret/ci-probe-pat`, `serviceaccount/ci-probe` and `networkpolicy/ci-probe-egress` from `ci-runners` (`roles/github_runner/tasks/remove_probe.yml`, one `kubectl delete --ignore-not-found --cascade=foreground --wait --timeout=120s`). It runs with or without a probe PAT. Objects already absent are not an error and do not count as a change, so a rerun still reports `changed=0`. **A failed delete, including hitting the 120-second timeout, fails the task and stops the deploy, so a CronJob that still dispatches `ci-probe.yml` is never left running without anyone noticing.** Under `--check`, or when the cluster cannot be read, the task is skipped and nothing is deleted.

### Shared pool and listener

The listener connects to every scale set at once, and they all share one slot limit. A runner is one Pod per job: the listener creates the runner Pod only after GitHub assigns a job to a scale set, and deletes it when the job ends.

- At startup it looks up each scale set by name (runner group 1) and creates any that is missing, with a single label equal to its name and `DisableUpdate` set. A scale set is identified by repository plus ID: GitHub numbers repository-level scale sets per repository, so IDs repeat across repositories. The listener never deletes a scale set.
- It talks to GitHub through `actions/scaleset` (create scale sets, one message session per scale set, long-poll, generate JIT configs), and reads queued jobs through the GitHub REST API.
- Its config is `config.json` in the ConfigMap `ci-listener-config`, built from `github_runner_repos` and `group_vars/all/github_runner.yml`: `repos` (`owner/name`), `hardMax`, `runnerImage`, `namespace`, `kubeletUrl`, plus `scaleSetPrefix` (empty string), `capacityMin`, `memAvailableMinPercent`, `cpuMaxPercent`, `capacityStep`, `demandInterval`, `usageInterval`, `maxWait`, `perRepoMax` and `repoMax` from `github_runner_listener_settings`. A key the program does not know makes the listener fail to start. The config also has `appArmorProfile`, set by the deploy from the host's AppArmor check: `gh-self-runner-runner` on a host with AppArmor, an empty string otherwise; it is not an inventory value.
- The listener creates Pods from one fixed runner template (`ci-scheduler/internal/kube/pod.go`). The repository, scale set name and event kind only reach environment variables, labels and annotations, never a security field of the Pod.
- On SIGTERM the listener closes every session (waiting at most 10 seconds). **If it exits without closing its sessions (OOM kill, node reboot), GitHub refuses a new session for the same scale set for about 75 seconds (409 `RunnerScaleSetSessionConflictException`, measured once in the original deployment environment).** The listener logs `session_conflict_retry` and retries until it succeeds, backing off from 5 seconds, doubling up to 30 seconds; meanwhile new jobs stay queued on GitHub.
- Errors other than 409 (invalid token, missing scale set) do not go away by waiting: after 3 failures on the same scale set the listener logs `session_open_giving_up` and exits, and the Deployment restarts it.
- When a session's long-poll fails 6 times in a row (the delay starts at 5 seconds and doubles up to 60 seconds, with ±20% jitter), the listener logs `poll_failed` with `fatal: true` and exits; after the restart it opens the session again.
- For each scale set the listener prints `poll_ok` (`scale_set` plus the statistics fields below) on the first long-poll that returns without error after start, then at most once per 5 minutes. An empty long-poll counts as a success. A listener that cannot poll prints none, which is what the alert "Listener is not polling" counts.
- `poll_ok` and `reconciled` carry every statistic GitHub sends for the scale set, as the listener last holds it: `assigned` (`TotalAssignedJobs`), `running` (`TotalRunningJobs`), `available` (`TotalAvailableJobs`), `acquired` (`TotalAcquiredJobs`), `registered_runners` (`TotalRegisteredRunners`), `busy_runners` (`TotalBusyRunners`) and `idle_runners` (`TotalIdleRunners`). An empty long-poll carries no statistics, and `poll_ok` is printed before a message is applied, so its values can lag by one message. Slots use only `assigned` and `running`.
- When a message raises a scale set's `TotalAvailableJobs` from 0 to above 0, the listener logs `jobs_available` (`scale_set`, `available`), once until the number drops back to 0. The spike in [ADR-0003](../adr/0003-own-listener-with-two-repo-level-scale-sets.md) saw repository-level scale sets report no waiting job at all, so this event means GitHub's behavior changed. Slots do not use the number.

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

When a REST query fails, the listener keeps using that repository's last queue for at most 5 minutes. After that it logs `demand_snapshot_expired` and treats the repository as having nothing queued, so it no longer holds slots for jobs it cannot see. On a 429, a 403 that signals a rate limit, or fewer than 100 requests remaining, the listener pauses REST queries until the reset time GitHub gives (1 minute if none is given, 1 hour at most) and logs `demand_rate_limited` meanwhile. The quota is counted per account that owns the PAT and is shared with that account's other API calls.

### Per-repository cap

A repository's usage is the held plus granted slots of its two scale sets (push and PR); runner Pods that belong to no known scale set only count toward the global usage. The slots a repository may use are the smaller of its cap and the current slot limit, so they drop when the slot limit drops.

| Setting | Value | Where |
|---|---|---|
| `perRepoMax` | 3 | `github_runner_listener_settings` |
| `repoMax` | empty (`{}`) | Same; keyed by `owner/name`, only for repositories in `repos` |

- The cap is strict: when a repository is at its cap, its slot stays empty even if the pool has free slots and no other repository has anything queued. Jobs already running are never taken back.
- The capacity sent for a scale set is clamped to the repository's cap minus the other scale set's usage ([Job states and slots](#job-states-and-slots)), so the two scale sets of a repository never offer GitHub more than the cap together. **GitHub has been seen holding more jobs on a scale set than the cap ([issue #76](https://github.com/libterty/GH-Self-Runner/issues/76), cause not confirmed); the clamp does not take such a job back, it only keeps it from being replaced when it ends, and the job waits for a Pod until the hard max has room.**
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
| Capacity | Held plus grants, sent to GitHub with every long-poll, but never more than the repository's cap minus the usage of the repository's other scale set, nor more than the hard max minus the global usage of every other scale set and of unknown runner Pods, and never below 0. The clamp can be below the jobs GitHub already assigned. When capacity changes, the running long-poll is cancelled and restarted instead of waiting out its roughly 50 seconds. Right before a long-poll carries a capacity different from the previous long-poll's, the listener logs `capacity_sent` (`scale_set`, `from`, `to`); when the capacity changes several times between two long-polls, only the value actually sent is logged |
| Global usage | The sum of held plus grants over all scale sets, plus runner Pods that belong to no known scale set |

A capacity below the jobs already assigned is meant to stop GitHub from assigning more until enough of them end; that GitHub then only stops assigning and does not withdraw a job it already assigned is not verified (the listener in `actions/scaleset` always sends its fixed `MaxRunners`, so it gives no example of a lower value). Free slots are the slot limit minus global usage. For each free slot the listener picks a job with the rules in [Who decides which job runs first](#who-decides-which-job-runs-first) and logs `slot_granted`. The states of a job as the listener sees it:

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
- The listener records each `JobAssigned` message per scale set by its job ID (`jobId` in the message), keeping the time of the first assignment when GitHub assigns the same job again. A `JobStarted` or `JobCompleted` for that job ID removes it. The runner request ID cannot be used: GitHub sends it as 0 on `JobStarted` and `JobCompleted`, and since `TotalAssignedJobs` counts running jobs, a record keyed by it would report every job running longer than 10 minutes. An assignment without a job ID is not recorded. The whole record of a scale set is cleared when its `TotalAssignedJobs` is 0. On every demand tick (15 seconds, `demandInterval`), an assignment older than 10 minutes (`pendingTimeout`) prints `job_start_overdue` (`scale_set`, `job_id`, `waited_seconds`, counted from the first assignment), and prints it again every 10 minutes while the job still waits, so the 15-minute window of "Runner cannot pick up jobs" keeps an event until the job starts, completes or is cleared. Each event can come up to 15 seconds late. A `JobCompleted` for an assignment that never started prints only `job_completed`. A listener restart forgets pending assignments and prints nothing for them: a possible missed alert, never a false one. This record does not affect slots, which depend only on runner Pods and `TotalAssignedJobs`.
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

### Queue-time reconcile

The reconcile measures how long real jobs on the pool waited for a runner. Its numbers only raise alerts; nothing is cancelled or rerun automatically. No GitHub webhook is used: the network only allows outbound connections, so a webhook cannot reach in. All numbers are JSON events on stdout; Alloy collects the stdout of Pods in `ci-runners` and sends it to Loki, and Grafana's alerts and dashboard query Loki directly (see [`observability.md`](observability.md)).

- CronJob `ci-reconcile` (ServiceAccount `ci-reconcile`, container `reconcile`, binary `/reconcile`): schedule `*/5 * * * *`, `concurrencyPolicy: Forbid` (a run is skipped if the previous one has not finished), `backoffLimit: 0` (a rerun would print the same samples twice) and `activeDeadlineSeconds: 240`, so a run is stopped before the next schedule and `Forbid` does not skip a window.
- Environment: `GITHUB_TOKEN_FILE` (`/run/ci-reconcile-pat/token`), `RECONCILE_REPOS` (comma-separated plain `owner/repo`, built from `github_runner_repos`; an entry with `@ref` is a configuration error), `RECONCILE_SCALE_SET_PREFIX` (the listener's `scaleSetPrefix`), and `RECONCILE_PERIOD=5m` and `RECONCILE_LOOKBACK=6h`, both set explicitly in the template. On a configuration error the program exits before sending any request and prints no event, so the Job fails and no `reconcile_cycle` appears.
- It sends only `GET /repos/{owner}/{repo}/actions/runs` and `GET /repos/{owner}/{repo}/actions/runs/{id}/jobs`. It dispatches, cancels, re-runs and deletes nothing.
- For each repository it lists the runs created in the 6 hours (`RECONCILE_LOOKBACK`, not shorter than `RECONCILE_PERIOD`) before the end of the window, and their jobs. The lookback counts back from the aligned end of the window, not from the Pod's start, so it never starts later than the window. Only jobs that ran on that repository's part of the pool are reported: the job's `labels` must contain the repository's push or pr scale set name (`<scaleSetPrefix><repo name>-push`, `<scaleSetPrefix><repo name>-pr`). Jobs that only name `ubuntu-latest` or other labels (GitHub-hosted runners or other runners) are not reported; a `runs-on` that lists both `ubuntu-latest` and a pool label still counts. Jobs that started inside the reconcile window (or were cancelled before they started) are reported.
- **The window is aligned to clock boundaries, not to the time the Pod actually started**: it is `[floor(start, 5 minutes) - 5 minutes, floor(start, 5 minutes))`. Adjacent runs therefore have windows that touch end to end without overlapping, and as long as the start delay is under one period, every job falls into exactly one window and is reported once (for example, runs started at 10:00:10 and 10:05:40 have the windows `[09:55, 10:00)` and `[10:00, 10:05)`). The window length is `RECONCILE_PERIOD` (default 5 minutes) and **must equal the schedule interval of the CronJob `ci-reconcile`** (`*/5 * * * *`; the two are not generated from one variable, so changing one means changing the other). What is reported is the previous full period, so data shows up at most one period plus the start delay late. The program keeps no state between runs.
- A run stopped by the deadline or a signal prints no `reconcile_cycle`, and the next run covers only its own window, so the jobs of the missed window are never reported and the gap shows only as a missing `reconcile_cycle`; the alert "Reconcile is not running" counts those. A start delay longer than one period drops a window in the same way (static review only).
- A started job prints `job_queue_time`: `repo`, `event_type` (the run's event), `priority` (0 for `push` and `workflow_dispatch`, 1 for everything else), `queue_seconds` (`created_at` to `started_at`), `run_id`, `run_attempt` and `job_id`. Waiting on `needs` and concurrency is not included. Jobs that did not run on the pool do not count, so the p95 reflects only the pool.
- Runs of `ci-probe.yml` left in a repository's history from before v0.4.0 are reconciled like any other run. Only `scripts/ci_benchmark.py` still leaves `ci-probe.yml` runs out of history by default, and counts them.
- A job cancelled before it started whose `labels` belong to the repository's part of the pool prints `job_cancelled_before_start`, with `reason` always `cancelled` (the API does not say who cancelled it), so it does not silently drop out of the denominator.
- When the API fails for a repository, the reconcile prints `reconcile_gap` (`repo`, `from`, `to`): that period is missing data, not "no queueing".
- At the end of a run that was not cancelled, it prints one `reconcile_cycle` with `repos` (repositories reconciled) and `gaps` (repositories that printed `reconcile_gap`), also when there were gaps. A PAT without Actions read makes `gaps` equal `repos`.
- The p95 target is computed only from `job_queue_time`.
- The run time was measured once on `local` against the 240-second deadline: a run over one repository took 5 seconds ([Verified on `local`](#verified-on-local)). A run that keeps hitting the deadline prints neither queue time nor `reconcile_cycle`, and "Reconcile is not running" fires.
- Nothing measures whether a runner can take a job in a repository with no real jobs. A pool that can still poll GitHub but cannot run a job is noticed only when the next real job is assigned and does not start (`job_start_overdue`); see [When runners cannot take jobs](#when-runners-cannot-take-jobs). The alert rules are in [CI alerts and dashboard](observability.md#ci-alerts-and-dashboard).

The listener prints its actions in the same JSON format (`event`, `ts`); the names and meanings are in [stdout events](#stdout-events). The runner's own log (`Running job`, `Job ... completed`) is not turned into events, so there is no "stuck job" detection.

## Security model

### Separated permissions

| Identity | Can | Cannot |
|---|---|---|
| Listener (ServiceAccount `ci-listener`, token mounted) | Read its own PAT; with the PAT, create scale sets, open sessions, issue JIT configs and read Actions runs and jobs; in `ci-runners`, `get`, `list`, `watch`, `create` and `delete` pods, only `create` and `delete` secrets (admission further limits them to names starting with `jit-` and type `Opaque`), and `create` events; at cluster level, only `get` on nodes and `nodes/stats` | Read any Secret (no `get`, `list` or `watch` on secrets), use any pods subresource (exec, attach, log, ephemeralcontainers), `nodes/proxy`, other namespaces, or create Pods outside the template |
| Runner (ServiceAccount `ci-runner`, no token mounted) | Run a job, reach the public internet | Read any Secret, reach the kube API |
| Reconcile (ServiceAccount `ci-reconcile`, no token mounted) | Read its own PAT; with it, only list runs and their jobs (`GET`) | Reach the kube API, read the listener PAT, create, cancel, re-run or delete any workflow run |

- **A listener that can create Pods can make a Pod mount any Secret in the same namespace**, so the ValidatingAdmissionPolicy `ci-runner-pod-template` locks the Pods it creates (it applies only to Pods created by `system:serviceaccount:ci-runners:ci-listener`, with `failurePolicy: Fail`). Pods created by the listener may only: have emptyDir volumes only; mount no hostPath and no Secret volume; use the ServiceAccount `ci-runner` with `automountServiceAccountToken: false` stated explicitly; use the runner image of the current deployment in every container; request no extended resources such as `nvidia.com/gpu`; set no `runtimeClassName`; use `priorityClassName` `ci-runner-low`; have no `imagePullSecrets`; not be privileged; not `allowPrivilegeEscalation`; state `seccompProfile.type: RuntimeDefault` at Pod level, and if a container sets `seccompProfile`, only `RuntimeDefault` (not `Unconfined` or `Localhost`); have no `envFrom`; point `secretKeyRef` only at `jit-<Pod name>`; have no hostNetwork, hostPID or hostIPC; and carry the labels `app.kubernetes.io/name: ci-runner` and `app.kubernetes.io/component: runner`. These two labels are exactly what the runner NetworkPolicy selects Pods by (see [Runner Pod network](#runner-pod-network)); with one of them unlocked, the listener could create a Pod the NetworkPolicy does not select, with unrestricted network access.
- The same rule locks `appArmorProfile`. On a host with AppArmor, a Pod created by the listener must set `appArmorProfile: {type: Localhost, localhostProfile: gh-self-runner-runner}` at Pod level and no container may set `appArmorProfile`; `Unconfined`, `RuntimeDefault`, another `Localhost` profile and a missing value are rejected. On a host without AppArmor, any `appArmorProfile` on the Pod or a container is rejected. A rejection message names the rule that failed. Pods created by the listener may not carry annotations starting with `container.apparmor.security.beta.kubernetes.io/`, on either kind of host.
- The listener's Role has `create` and `delete` on secrets (JIT config Secret names are dynamic, so `resourceNames` cannot limit them), so the ValidatingAdmissionPolicy `ci-listener-secrets` only lets it create, update and delete Secrets whose name starts with `jit-` and whose type is `Opaque`. **Without this rule, the listener could delete `ci-listener-pat` or `ci-reconcile-pat` and recreate them with its own content, or create a `kubernetes.io/service-account-token` Secret to have the cluster sign a token for another ServiceAccount, and nothing would report an error.**
- No `nodes/proxy`: it leads to the kubelet interface that runs commands in containers. Reading node usage only needs `get` on `nodes/stats` (the kubelet summary) and `get` on nodes (the Node's capacity).
- The two PATs are in separate Secrets, mounted as files into their own Pods (`defaultMode: 0440`), never as environment variables.
- The listener PAT needs Administration write and Actions read. Without Actions read the sessions still open, but REST cannot see queued jobs, so the listener grants no slots at all: **CI keeps queueing and the listener does not stop**; the only expected log is `demand_read_failed` (static review only, not yet measured).
- The reconcile's PAT has only the read permissions given in [Where the PATs come from](#where-the-pats-come-from), so dispatching, cancelling, re-running and deleting runs are refused by GitHub, not only left out of the program. `internal/ghrest` sends only `GET`, and a Go test fails when a non-test file of `ci-scheduler/` contains `/dispatches`, `/cancel`, `/force-cancel` or `/rerun`, or when `internal/ghrest` uses another HTTP method. **Nothing in the deploy checks a PAT's permissions: an operator who upgrades without narrowing the PAT keeps an Actions-write token in `ci-reconcile-pat`, and nothing warns.** Cancel was checked on `local`: cancelling an already completed run with the narrowed PAT returned 403. To be confirmed: that GitHub's dispatch, re-run and delete endpoints also require Actions write for a fine-grained PAT, checked in GitHub's REST reference and never by sending a write request that could change a served repository.

### Runner Pod isolation

Settings of every runner Pod (`ci-scheduler/internal/kube/pod.go`, locked by `pod_test.go` and `testdata/runner-pod.golden.json`):

| Item | Setting | What it blocks |
|---|---|---|
| User | `runAsNonRoot: true`, `runAsUser` and `runAsGroup` 1001 (the official image's `runner` user; the image's `USER` is not numeric, and without a number the kubelet cannot confirm it is not root) | A job changing container or mounted files as root |
| Privilege escalation | `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`; sudo is removed from the runner image | `sudo`, setuid programs, capabilities |
| System calls | `seccompProfile: RuntimeDefault` (containerd's default profile) stated on both Pod and container; admission only allows this value. For AppArmor, see the AppArmor row | Kernel interfaces such as `mount`, `kexec_load` and `keyctl`; a process without capabilities cannot use them anyway, so seccomp is a second layer |
| AppArmor | On a host with AppArmor, `appArmorProfile: {type: Localhost, localhostProfile: gh-self-runner-runner}` at Pod level and none on the container; admission allows only that. On a host without AppArmor, no `appArmorProfile`, and admission rejects one. | Writes to sensitive `/proc` and `/sys` paths, `mount`, and `ptrace` of processes outside the profile; replaces containerd's default profile, which on Ubuntu 26.04 stops a job from killing its own child process |
| Cluster API | ServiceAccount `ci-runner`, `automountServiceAccountToken: false`, bound to no Role | A job reading or writing the cluster with a ServiceAccount token |
| Extended resources | No `nvidia.com/gpu` request, no `runtimeClassName` | Reaching special devices on the host; setting them is also rejected by admission |
| Docker | No `docker.sock` mount, no docker-in-docker | The host's container runtime |
| Host paths | No hostPath of any kind | `/etc/rancher/k3s/k3s.yaml`, the administrator's home directory |
| Working directories | emptyDir: `_work` 20Gi, cache (`/home/runner/.cache`) 5Gi, `/tmp` 1Gi | Files left by an earlier job: every job gets a new Pod, so `_work` is always empty |
| JIT config | Secret `jit-<Pod name>`, reaching the runner container only through `secretKeyRef` as the environment variable `ACTIONS_RUNNER_INPUT_JITCONFIG` | The Pod cannot mount other Secrets; the JIT config does not appear in a process's argv |
| Restarts | `restartPolicy: Never` | A runner taking a second job in the same Pod |

Pod Security `restricted` only enforces the user, privilege escalation and system call rows and "no hostPath"; a Pod missing them is rejected at creation. Its system call rule also accepts `Localhost`; allowing only `RuntimeDefault` is an admission rule. **`automountServiceAccountToken: false`, no extended resources and the resource limits are outside what PSA checks: if one is missing, the Pod still runs and nothing reports an error.** The admission rules, the template tests in `tests/` and the [Isolation self-test](#isolation-self-test) guard them.

On a host with AppArmor, runner Pods use the profile this repository ships ([Runner Pod AppArmor profile](#runner-pod-apparmor-profile)). On a host without AppArmor (the LSMs of the `local` OrbStack machine are only `capability,landlock,yama,bpf`), runner Pods set no `appArmorProfile`. There the only thing lost is the write restriction on sensitive `/proc` and `/sys` paths, which non-root, dropping all capabilities and containerd's default masked paths cover.

**On a host whose kernel has AppArmor, containerd applies its default profile to any container that sets no `appArmorProfile`, and on Ubuntu 26.04 that profile stops a job from killing even its own child processes.** On such a host runner Pods run under the shipped profile. If the [Isolation self-test](#isolation-self-test) item about killing a child process fails on such a host, it usually means `gh-self-runner-runner` is not loaded; see [`troubleshooting.md`](../operations/troubleshooting.md#job-fails-on-the-runner).

### Runner Pod AppArmor profile

On a host with AppArmor, runner Pods run under the profile `gh-self-runner-runner`, which this repository ships as `roles/github_runner/files/gh-self-runner-runner.apparmor` and installs as `/etc/apparmor.d/gh-self-runner-runner` (root, `0644`). Its rules are containerd's default profile (`cri-containerd.apparmor.d`, from `contrib/apparmor/template.go` of the containerd version k3s ships; v2.3.7 on the host measured on 2026-12-22) rendered with the name `gh-self-runner-runner` and `abi <abi/3.0>,`, with one change: the five peer-restricted `signal` rules become

```text
signal (send,receive),
```

The `ptrace (trace,tracedby,read,readby) peer=gh-self-runner-runner,` rule is containerd's own, with this profile's name.

A runner Pod has its own PID namespace, so a signal reaches only processes in that Pod. `/sys/kernel/security/apparmor/profiles` lists the profile as `gh-self-runner-runner (enforce)`. Ubuntu 26.04 stacks the container label, so in a runner job `/proc/self/attr/current` prints `gh-self-runner-runner//&unconfined (enforce)`. The listener and the reconcile Pod keep containerd's default profile: neither kills child processes.

GIVEN the host has AppArmor and `apparmor_parser`, WHEN `make deploy-runner` runs, THEN the profile file is installed, and it is loaded with `apparmor_parser --replace --write-cache` when the file changed or the profile is not listed in `/sys/kernel/security/apparmor/profiles`; then the admission rule and the listener config are applied with the profile. If loading fails, the run stops before the admission rule, the listener config or any Pod changes, and prints the `apparmor_parser` output.

GIVEN the host has AppArmor but no `apparmor_parser`, WHEN `make deploy-runner` runs, THEN it stops before changing the host and says to install the `apparmor` package.

GIVEN the host has no AppArmor, WHEN `make deploy-runner` runs, THEN no file is installed, nothing is loaded, and `appArmorProfile` in the listener config is empty; runner Pods are the same as before.

- A rerun with the file unchanged and the profile loaded reports the profile tasks as `ok` and does not recreate the listener for them.
- After a reboot the host's AppArmor service loads the profile again from `/etc/apparmor.d/`. If it is not loaded (for example someone unloaded it), runner Pods fail to start and go through the existing retries and `pod_retries_exhausted`; rerunning `make deploy-runner` loads it again.
- The rules are a copy of containerd's default at one point in time. **Whenever k3s on a host with AppArmor changes version, including when someone else upgrades a shared cluster, the administrator MUST compare the rules containerd generates with `gh-self-runner-runner` and rerun the [Isolation self-test](#isolation-self-test)** (steps are in [After the host's k3s changes](../operations/runner-pool.md#after-the-hosts-k3s-changes)); otherwise a restriction containerd adds later is missing from runner Pods, and the self-test does not catch it.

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
| Reconcile | 50m / 300m | 64Mi / 256Mi | 16Mi / 64Mi |

The limits of 20 runners, the listener and the reconcile add up to exactly 40500m and 41472Mi, with 22 Pods. These are the defaults in `group_vars/all/`; each environment overrides the hard max and the quota in `inventories/<env>/group_vars/<env>.yml`. **The memory limits usually add up to more than the node's physical memory, and the quota does not stop overcommit**: other Pods on the node are protected by Guaranteed QoS, the PriorityClass, Memory QoS and the node-usage throttling, and runner Pods that do not fit wait in Pending ([Job states and slots](#job-states-and-slots)). The runner's requests and limits are constants in `pod.go` and are also in `github_runner_pod_resources` in `group_vars/all/github_runner.yml` for the totals; the two must change together. The runner's memory request sits close to the measured peak of 886Mi: under memory pressure the kubelet evicts the Pods that exceed their requests the most first.

`local` (an OrbStack machine with 8 cores, about 8 GiB of memory and about 17 GiB of free disk) overrides these in `inventories/local/group_vars/local.yml`:

| Value | `local` | Why |
|---|---|---|
| Hard max `github_runner_max_runners` | 2 | Each runner has a 2048Mi memory limit, so two already take 4 GiB |
| Quota | cpu 4500m, memory 4608Mi, ephemeral-storage requests 4176Mi, limits 51392Mi, 4 Pods | Exactly the totals of 2 runners plus the listener and the reconcile |
| `perRepoMax` | 2 | Must not exceed the hard max |
| `capacityMin` | 1 | If the minimum equaled the hard max the slots would never move, and node-usage throttling could not be seen locally |

The ephemeral-storage limits add up to more than the disk: the 25Gi of each runner is in `pod.go` and cannot be changed for `local` alone. When a job fills the disk, the kubelet's eviction handles it.

- Before applying, the playbook adds up the CPU, memory, ephemeral-storage and Pod count of "hard max runners plus the listener plus the reconcile", and stops if they exceed the totals. **The ResourceQuota only blocks new Pods: if the totals are exceeded, the extra runner Pods simply fail to be created, the listener logs `pod_create_failed`, and nothing stops.**
- The listener Deployment uses `Recreate`: with 20 runners, the listener and the reconcile present, the Pod count is full, and the extra Pod of a RollingUpdate would be blocked by the quota.
- Runners, the listener and the reconcile all use the PriorityClass `ci-runner-low`: value `-100`, lower than Pods without a PriorityClass (0), with `preemptionPolicy: Never`. When the node runs short, runner Pods wait in Pending and preempt nothing; when the kubelet must evict Pods for memory pressure, CI goes first among Pods equally over their requests. The kernel OOM killer ignores the PriorityClass and looks at QoS; see [resource protection](k3s-host.md#resource-protection).
- Runner Pods are Burstable. The kubelet's Memory QoS sets `memory.high = request + 0.9 x (limit - request)` for them: near the limit they are slowed down first, and past `memory.max` they are still OOM-killed and that job fails.
- When a job writes more than its ephemeral-storage limit or an emptyDir's `sizeLimit`, the kubelet evicts the Pod. The limits are provisional and have not been revisited for whether nodefs and the data directory are on the same disk.

### Runner Pod network

The NetworkPolicy `ci-runner-public-egress-only` selects every runner Pod (labels `app.kubernetes.io/name: ci-runner` and `app.kubernetes.io/component: runner`). `ci-runners` has no default-deny NetworkPolicy, and a Pod that is not selected has unrestricted network access, so the admission rule `ci-runner-pod-template` requires Pods created by the listener to carry both labels, and `tests/test_runner_admission.py` checks that the labels admission enforces cover every key and value of the podSelector:

- No ingress is accepted.
- Egress only allows public addresses: `0.0.0.0/0` minus `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `127.0.0.0/8` and `100.64.0.0/10` (`github_runner_denied_networks`). This blocks the cluster (Pod CIDR `10.42.0.0/16`, Service CIDR `10.43.0.0/16`, including CoreDNS, the k3s API ClusterIP and Loki), the host's own private IPs and the LAN. The cluster is IPv4 only, and Pods have no IPv6 address.
- Ports are not limited; jobs actually use only 443 (GitHub, package sources, setup action downloads) and 53 (public nameservers).

DNS does not go through the cluster's CoreDNS: runner Pods use `dnsPolicy: None` with only the nameservers `1.1.1.1` and `8.8.8.8` (`github_runner_nameservers`, also written in `pod.go`) and no search domain. Nameservers must be public addresses; a private one would be blocked by the egress rule above and jobs could not resolve any name. The cost is that jobs cannot resolve cluster Service names or LAN host names.

The listener and the reconcile each have their own NetworkPolicy, unaffected by the one above:

| NetworkPolicy | Selects | Egress |
|---|---|---|
| `ci-listener-egress` | Listener | TCP 6443 (kube API) and 10250 (kubelet) to `<node IP>/32`; 53 to the two public nameservers; TCP 443 to the public internet (the same private ranges excluded) |
| `ci-reconcile-egress` | Reconcile | 53 to the two public nameservers; TCP 443 to the public internet |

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
- A job in `release.yml` is not on `ubuntu-latest`, does not check out `main`, or mentions the `dev` branch; a job that creates the tag or Release (or has a write permission) does not use the `release` environment or is not skipped on a dry run; a job that runs on a dry run references an environment.
- A third-party action is not pinned to a 40-character commit SHA.

`ci-ok` is the only required check, decided in `scripts/ci_ok.py`: `changes` must succeed, and every job must be success, or skipped on a pull request because its path filter saw no change (only `ansible`, `docs`, `agent-config`, `shell` and `go` have path filters; `test` and `hygiene` always run). **GitHub treats a skipped required check as passed, so `ci-ok` itself uses `always()` and must never be skipped outside a draft; if it were skipped, upstream failures would get through.**

This test is a guard against mistakes, not an isolation boundary: it only reads the literal workflow text, so a command hidden in a `Makefile` or `scripts/` is invisible to it, and once a template is copied into a served repository, changes made there are invisible here. Malicious pull requests are stopped by [Runner Pod isolation](#runner-pod-isolation) and [Runner Pod network](#runner-pod-network).

### Isolation self-test

A served repository keeps a copy of `runner-selftest.yml` (template in `examples/consumer-workflows/runner-selftest.yml`). It can only be triggered manually (`workflow_dispatch`), always runs on `<repo>-push`, and runs read-only checks inside a runner Pod. It prints how many items it checked, each item passes or fails explicitly, and any mismatch fails the whole job:

- `id -u` is not 0; `NoNewPrivs` in `/proc/self/status` is 1. It never calls `sudo`, so it does not break [What the workflow tests block](#what-the-workflow-tests-block).
- `/var/run/secrets/kubernetes.io/serviceaccount/token` does not exist; `/var/run/docker.sock` cannot be reached; `/dev/nvidia0` does not exist.
- It can kill its own child process. On a host with AppArmor this passes only when runner Pods use `gh-self-runner-runner` ([Runner Pod AppArmor profile](#runner-pod-apparmor-profile)); under containerd's default profile on Ubuntu 26.04 it fails.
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
| 3 | A prompt without echo | Neither of the above. Without the listener PAT the run stops; without the probe PAT the reconcile is skipped |

The reconcile job reads the PAT stored under the `probe` key (else `CI_PROBE_PAT`, else the prompt, in the order above); the deploy copies it, through the Ansible variable `github_runner_probe_pat`, into the Secret `ci-reconcile-pat`, and without it the reconcile is skipped. That PAT is fine-grained, covers only the served repositories, and has only Actions: Read-only and Metadata: Read-only. The key, the environment variable, the Ansible variable and `make ci-pat-store FOR=probe` keep the probe's name from before v0.4.0.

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
3. Confirm the listener can open sessions and gets jobs, and the next `reconcile_cycle` has `gaps: 0`.
4. Revoke the old PAT on GitHub.

If the listener cannot open a session after the new PAT is deployed, put the old PAT back into the vault file and redeploy; the old PAT keeps working until it is revoked. If the vault password leaks, change the vault password and also rotate the PATs as above, revoking the old ones.

### Where GitHub credentials live

| Credential | Where | Who can read it | What someone holding it can do |
|---|---|---|---|
| Listener PAT | Secret `ci-listener-pat` | The listener Pod; anyone with sudo on the host who can read k3s data | Act on the served repositories with that token's permissions (Administration write and Actions read) |
| Probe PAT | Secret `ci-reconcile-pat` | The reconcile Pod; same as above | Read the runs and jobs of the served repositories (Actions read, Metadata read); with a PAT that was never narrowed, whatever extra permissions it still has |
| JIT config | Secret `jit-<Pod name>`, and the environment variable of that runner container | The job in that runner Pod | Impersonate that runner to take one job |
| Listener and probe PATs | `inventories/<env>/ci-runner.vault` on the administrator's Mac (ansible-vault encrypted, not under version control) and its backup | The administrator with the vault password; neither the host nor CI has the vault password | Same as the two rows above |

Outside the cluster, the PATs exist only in the PAT vault file; no plaintext file is needed on the Mac. `make hygiene-check` blocks GitHub tokens (classic and fine-grained, rules in `scripts/hygiene-check.sh`) and ansible-vault encrypted files in files tracked by git; on failure it lists only file names and line numbers, never the token. A PAT that has been pushed anywhere counts as leaked: rotate it and revoke the old one as in [Rotating PATs](#rotating-pats).

## Lifecycle

### Runner version and upgrades

Runner auto-update is off (`DisableUpdate` on the scale set): an auto-update would replace the binaries inside the container and no longer match the version in the image.

GIVEN `github_runner_version` in `group_vars/all/versions.yml` and the base image in `images/ci-runner/Dockerfile` are raised together, WHEN the administrator runs `make deploy-bundle` to rebuild the runner image and then `make deploy-runner`, THEN the listener config (`runnerImage`) and the admission rule switch to the new image and the listener is recreated; runner Pods created after that use the new image, and runner Pods already running finish on the old one. The tools image (`images/ci-tools/`, `ci-scheduler/`) is upgraded the same way, and the listener and the reconcile move to the new tag.

GitHub rejects runner versions that are too old (an upgrade is needed within about 30 days of a new release; not checked against the official documentation). If the deadline passes without an upgrade, runners can no longer receive jobs; handle it as in [When runners cannot take jobs](#when-runners-cannot-take-jobs).

### When runners cannot take jobs

GIVEN a served repository has `CI_SELF_HOSTED` set to `true`, WHEN the listener cannot start, sessions cannot open, the PAT is invalid, runner Pods cannot be created, or the host or k3s is down, THEN:

- That repository's pool jobs stay queued.
- That repository's required checks get no result until GitHub's queue timeout (24 hours; not checked against the official documentation) cancels the jobs.
- "Listener is not polling" fires within 20 minutes when the listener is down, its sessions cannot open or its PAT is invalid, also while every repository is idle. "Runner cannot pick up jobs" (`job_start_overdue`) and "Runner Pods keep failing" (`pod_retries_exhausted`) fire 10 to 25 minutes after a real job is assigned and no runner starts it. **While every served repository is idle, a pool that can still poll GitHub but cannot run a job (a broken runner image, a JIT failure, a runner that cannot reach GitHub) raises no alert until the next real job is assigned.** The rules are in [CI alerts and dashboard](observability.md#ci-alerts-and-dashboard).

When a PAT expires, is revoked, or its creator loses repository admin, the listener cannot open sessions, cannot issue JIT configs and cannot read the queue through REST, and CI keeps queueing.

### Fall back to GitHub-hosted

GIVEN the pool has a problem, WHEN a repository admin sets that repository's `CI_SELF_HOSTED` to `false`, THEN every run triggered after that uses `ubuntu-latest` and carries no scale set label. No pull request is needed, and the cluster is not touched:

```bash
gh variable set CI_SELF_HOSTED --body false --repo <owner>/<repo>
```

- Set it to `false` rather than deleting it: if the organization has a variable of the same name, deleting the repository's variable makes the organization's value apply.
- Switching is a manual variable change; jobs never overflow to GitHub-hosted automatically. Changing the variable does not make queued jobs choose a runner again: cancel the queued runs and trigger them again on the right commit. A rerun keeps the original event's SHA and ref; if a rerun still carries the old scale set label, trigger a new run instead.
- The `runs-on` of `runner-selftest.yml` ignores the switch, so do not trigger it during a fallback.

### Removing the pool

| Task | How | What the system does |
|---|---|---|
| Remove one repository | Take it out of the repository list and run `make deploy-runner` | The listener config no longer has that repository; after the listener is recreated it no longer connects to the repository's two scale sets. The two scale sets on GitHub are not deleted automatically |
| Remove everything | `make remove-runner ENV=<env>` (`deploy_runner.yml -e github_runner_state=absent`) | Deletes the whole `ci-runners` namespace (the listener, the reconcile, runner Pods, Secrets and ConfigMaps are all in it; waits up to 300 seconds), then the PriorityClass `ci-runner-low`, the ValidatingAdmissionPolicies and Bindings `ci-runner-pod-template` and `ci-listener-secrets`, and the ClusterRole and ClusterRoleBinding `ci-listener-node-stats`. If the host still has the AppArmor profile `/etc/apparmor.d/ci-runner` from an old version, it is deleted (unloaded first if the kernel has AppArmor and the profile was loaded; skipped otherwise). `/etc/apparmor.d/gh-self-runner-runner` is unloaded with `apparmor_parser --remove` when loaded and then deleted, the same way. It prints the scale sets to delete by hand on GitHub. Last, it cleans the CI content out of Grafana: it deletes the eight alert rules plus the two old uids listed under `deleteRules` (`ci-runner-probe-failing`, `ci-runner-probe-cycle-missing`) and confirms Grafana no longer has them before deleting the alert and dashboard ConfigMaps, then waits for the dashboard to disappear and deletes the empty `CI` folders (details in [how the CI content is deployed and removed](observability.md#deploying-and-removing-ci-content); if Grafana does not exist it only warns, and if Grafana is still an old version without sidecars it stops and asks for `make deploy-observability` first). It needs no PAT, does not read the PAT vault file and does not ask for the vault password, so removal still works when the vault file is lost or the vault password forgotten |

Scale sets on GitHub can only be deleted with a token that has Administration write. Removal does not touch GitHub; a repository admin deletes them on the web as in [removing everything](../operations/runner-pool.md#remove-everything). A scale set left behind receives no jobs without a listener; it just stays on the repository's Runners page.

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
| `github_runner_reconcile_resources` | requests 50m, 64Mi, 16Mi; limits 300m, 256Mi, 64Mi | Reconcile Pod requests and limits ([Resource limits](#resource-limits)) |
| `github_runner_version` | `2.338.2` | Runner version (must match the `FROM` of `images/ci-runner/Dockerfile`) |

`github_runner_probe_timeout_minutes`, `github_runner_probe_skip_window_minutes`, `github_runner_probe_refs` and `github_runner_probe_default_ref` were removed in v0.4.0, and values still set in an inventory are ignored. `github_runner_probe_pat` keeps its name.

## Contracts

### Prerequisites

| Item | Status |
|---|---|
| The repository is private, cannot be forked, and fork pull requests do not trigger workflows | Must hold for every served repository; deployment only checks private automatically |
| No Actions secret at repository or environment level is available to these repositories | Must hold for every served repository; deployment does not check it |
| Changing repository variables, deleting scale sets | Repository admin |
| Running `deploy_runner.yml` on the Mac | An administrator who can SSH into the host and has sudo, with the vault file and the vault password on that Mac |
| k3s is installed and `bundle/` has the runner and tools images | `deploy_k3s.yml` and `make deploy-bundle` have run. The pool can also go onto an existing cluster where k3s is installed (with Grafana and its two sidecars) by running only `deploy_runner.yml`; it creates its own deploy directories |
| Credentials that can manage repository runners may be stored in the cluster | Accepted; the reasons are in ADR-0003 under [`../adr/`](../adr/) |
| `actions/scaleset` accepts fine-grained PATs for the listener | Verified on `local` (see [Verified on `local`](#verified-on-local)) |

If `actions/scaleset` did not accept fine-grained PATs, the fallback is to drop scale sets: each job's `runs-on` carries its own label made from a hard-coded job key, `github.run_id`, `github.run_attempt` and every matrix value (**not `github.job`: it is null when `runs-on` is evaluated, so every job of a run would get the same label**), and the listener polls queued jobs and uses `POST /repos/{owner}/{repo}/actions/runners/generate-jitconfig` to create a runner with only that label. ARC is not an option.

### Cluster objects

Objects in the namespace `ci-runners` carry `gh-self-runner/managed-by: gh-self-runner` (see [labels](k3s-host.md#labels)):

| Object | Kind | Owner | Details |
|---|---|---|---|
| `ci-runners` | Namespace | `github_runner` role | Pod Security enforce, warn and audit all `restricted` |
| `ci-runners` | ResourceQuota | `github_runner` role | See [Resource limits](#resource-limits) |
| `ci-runner`, `ci-listener`, `ci-reconcile` | ServiceAccount | `github_runner` role | `ci-runner` and `ci-reconcile` mount no token |
| `ci-listener` | Role, RoleBinding | `github_runner` role | See [Separated permissions](#separated-permissions) |
| `ci-runner-public-egress-only`, `ci-listener-egress`, `ci-reconcile-egress` | NetworkPolicy | `github_runner` role | See [Runner Pod network](#runner-pod-network) |
| `ci-listener-config` | ConfigMap | `github_runner` role | The listener's `config.json` |
| `ci-listener-pat`, `ci-reconcile-pat` | Secret | `github_runner` role | Key `token`; mounted only as files into their own Pods |
| `jit-<runner Pod name>` | Secret | Listener | Key `jitconfig`; ownerReference to that runner Pod, garbage-collected with it |
| `ci-listener` | Deployment | `github_runner` role | 1 replica, `Recreate`, tools image, `imagePullPolicy: Never` |
| `ci-reconcile` | CronJob | `github_runner` role | Label `app.kubernetes.io/component: reconcile`; see [Queue-time reconcile](#queue-time-reconcile) |
| Runner, one per job | Pod | Listener | Labels `app.kubernetes.io/name: ci-runner`, `app.kubernetes.io/component: runner`, `gh-self-runner/managed-by`, `gh-self-runner/scale-set: <scale set name>`, `gh-self-runner/job-repo`, `gh-self-runner/job-ref` (the listener does not pass it, so it is empty) and `gh-self-runner/job-event` (`push` or `pr`), plus annotations of the same names; environment variables `GH_SELF_RUNNER_IMAGE` (runner image name and tag), `GH_SELF_RUNNER_JOB_REPO`, `GH_SELF_RUNNER_JOB_REF` and `GH_SELF_RUNNER_JOB_EVENT`; runner image, `imagePullPolicy: Never` |

The deploy deletes the probe objects of earlier versions (`cronjob/ci-probe`, `secret/ci-probe-pat`, `serviceaccount/ci-probe`, `networkpolicy/ci-probe-egress`); see [Deployment and registration](#deployment-and-registration).

The `monitoring` namespace holds two ConfigMaps placed by `github_runner`: `grafana-dashboard-ci-runner` (the CI dashboard) and `grafana-alert-ci-runner` (the eight alert rules, plus `ci-runner-probe-failing` and `ci-runner-probe-cycle-missing` under `deleteRules`). They carry `gh-self-runner/managed-by`, and Grafana's sidecars load them (see [how the CI content is deployed and removed](observability.md#deploying-and-removing-ci-content)). Deployment first confirms that Grafana has the sidecars that load them and stops if not.

Cluster-scoped objects: the PriorityClass `ci-runner-low`; the ClusterRole and ClusterRoleBinding `ci-listener-node-stats`; the ValidatingAdmissionPolicies and ValidatingAdmissionPolicyBindings `ci-runner-pod-template` and `ci-listener-secrets`. The pool keeps no files on the host, except on a host with AppArmor: `/etc/apparmor.d/gh-self-runner-runner` (root, `0644`), loaded into the kernel.

Objects on GitHub: two repository-level scale sets per repository (`<repo>-push`, `<repo>-pr`). A runner appears in the repository's Runners list only while it runs a job; when idle, `total_count` of `gh api repos/<owner>/<repo>/actions/runners` is 0.

**Served repositories read the scale set names and the runner Pod's environment variables**: if the `<repo>-push` and `<repo>-pr` naming, `scaleSetPrefix`, or the `GH_SELF_RUNNER_*` names change, the served repositories' `runs-on` and cache keys must change with them. A `runs-on` that does not match makes jobs queue forever; a cache key whose variable is missing just misses, with no error.

### stdout events

The listener and the reconcile print one JSON object per line, each with `event` and `ts` (RFC 3339, UTC). The event names and fields that Grafana's alerts and dashboard query are locked by `tests/ci_events.py`: every reconcile event; from the listener `capacity_limit`, `slot_repo_capped`, `repo_slots`, `pod_unschedulable`, `pod_unschedulable_released`, `listener_start`, `poll_ok`, `job_start_overdue`, `pod_retries_exhausted`, `demand_read_failed`, `pod_create_failed`, `pod_failed_reclaimed` and `pod_pending_reclaimed`; and `job_stuck`, which no code prints yet. If an event name or field changes, `roles/github_runner/templates/ci-runner-alerts.yaml.j2` and `roles/github_runner/files/ci-runner-dashboard.json` must change with it, or an alert either fires forever because it finds no data, or stays quiet forever because it reads the wrong field.

| Event | Emitted by | Fields | Meaning |
|---|---|---|---|
| `listener_start`, `listener_stop` | Listener | `repos`, `namespace` (start only) | Start and exit |
| `reconciled` | Listener | `scale_set`, `pods`, `assigned`, `running`, `available`, `acquired`, `registered_runners`, `busy_runners`, `idle_runners` | Startup reconciliation done, one per scale set, with the session's initial statistics |
| `session_conflict_retry` | Listener | `scale_set`, `attempt`, `retry_in`, `error` | Opening a session got a 409; retrying after a back-off |
| `session_open_failed`, `session_open_giving_up` | Listener | `scale_set`, `attempt` or `attempts`, `error` | Opening a session failed; after 3 failures on the same scale set the listener gives up and exits |
| `session_close_failed` | Listener | `scale_set`, `error` | Closing a session at exit failed |
| `poll_failed` | Listener | `scale_set`, `error`, `fatal` | A long-poll failed; `fatal: true` means 6 in a row and the process exits |
| `demand_read_failed`, `demand_rate_limited`, `demand_snapshot_expired` | Listener | `repo`, `error` (`age_seconds` for expired) | Reading the queue through REST failed, was paused by a rate limit, or the last queue was dropped after 5 minutes |
| `capacity_limit` | Listener | `from`, `to`, `usage_ok` | The slot limit changed |
| `capacity_sent` | Listener | `scale_set`, `from`, `to` | A long-poll for the scale set carries a different capacity than the previous one; `to` is the value sent to GitHub ([Job states and slots](#job-states-and-slots)) |
| `jobs_available` | Listener | `scale_set`, `available` | GitHub reported available jobs for the scale set, which repository-level scale sets did not do when measured |
| `slot_granted` | Listener | `repo`, `scale_set`, `job_id`, `priority`, `queue_seconds` | A slot was granted |
| `slot_repo_capped`, `repo_slots` | Listener | `repo`, `held`, `cap` (plus `limit` for `repo_slots`) | A repository at its cap got no slot; each repository's usage, cap and slot limit ([Per-repository cap](#per-repository-cap)) |
| `pod_created`, `pod_create_blocked`, `pod_create_failed` | Listener | `scale_set`, `pod` (plus `reason` and `pods` when blocked, `quota_rejected` and `error` when failed) | A runner Pod was created, not created because the hard max was reached, or failed to be created |
| `pod_failed_reclaimed`, `pod_pending_reclaimed`, `pod_retries_exhausted` | Listener | `scale_set`, plus `pod` (reclaimed) or `failures` and `hint` (exhausted) | A Failed or stuck Pending Pod was reclaimed; Pod creation stopped after 3 failures in a row |
| `pod_unschedulable`, `pod_unschedulable_released` | Listener | `scale_set`, `pod` (plus `pending_seconds`) | A Pod the node cannot fit has waited 30 minutes, then one every 30 minutes; an unschedulable Pod was deleted because its job was cancelled |
| `pod_delete_failed` | Listener | `pod`, `error` | Deleting a Pod failed |
| `pod_list_failed` | Listener | `error` | Listing Pods failed |
| `job_started`, `job_completed` | Listener | `scale_set`, `runner`, `job_id` (plus `result` on completion) | GitHub reported a job start or end |
| `job_queue_time`, `job_cancelled_before_start`, `reconcile_gap` | Reconcile | See `tests/ci_events.py` | See [Queue-time reconcile](#queue-time-reconcile) |
| `poll_ok` | Listener | `scale_set`, `assigned`, `running`, `available`, `acquired`, `registered_runners`, `busy_runners`, `idle_runners` | A long-poll returned without error; the first after start, then at most once per 5 minutes per scale set |
| `job_start_overdue` | Listener | `scale_set`, `job_id`, `waited_seconds` | A job assigned to the scale set had no `JobStarted` or `JobCompleted` within 10 minutes; repeated every 10 minutes while it still waits |
| `reconcile_cycle` | Reconcile | `repos`, `gaps` | A reconcile run finished; not printed when the run was stopped |

JIT configs and PATs never appear in any event: the listener never puts them in event fields and replaces a JIT config in an error message with `[redacted]`; in the reconcile's events, any string containing the token is replaced entirely with `[redacted]`.

## Verification status

The pool was deployed once from scratch on `local` (an arm64 OrbStack machine on a Mac, running amd64 images through Rosetta) on 2026-12-18, and upgraded on 2026-12-21 to v0.4.0 (`make deploy-runner ENV=local` of `main` at 952fb6f, tools image `gh-self-runner-tools:3e09895c3a53`), which replaced the probe with the reconcile, and the same day to `main` at b2ecd87 (tools image `gh-self-runner-tools:22055b1a569d`), which matches job starts to assignments by job ID. The validation repository is one private repository, the only one served. On 2026-12-22 `v0.4.1` was deployed once on a native amd64 host for the isolation self-test and removed again the same day (see [Verified on a native amd64 host](#verified-on-a-native-amd64-host)); no host serves other repositories yet. Records below that name the probe were taken before the upgrade.

### Locked by tests

- The Go tests of `ci-scheduler` lock the listener's selection, slots, per-repository cap, Pending handling, reconciliation, events and the runner Pod template (including a property test that, under random events, the capacity sent never exceeds a repository's cap or the hard max, and that jobs over a cap come only from GitHub assigning beyond the capacity it was sent, also when a completion and the next assignment arrive in one message and when deleted Pods stay Terminating; and `runner-pod.golden.json`), and the reconcile (window alignment, de-duplication, pool-label filtering, `reconcile_gap`, `reconcile_cycle`).
- `tests/` renders the templates with jinja2 and evaluates conditions, locking the quota and the `validate.yml` sums (`tests/test_github_runner.py`), the CEL of the admission rules (`tests/test_runner_admission.py`, `tests/test_listener_secret_admission.py`), the listener and reconcile templates, how PATs are read and `make ci-pat-store` (`tests/test_ci_pat_vault.py`), and the workflow guard rails (`tests/test_ci_workflow.py`).
- A Go test (`ci-scheduler/internal/ghrest/readonly_guard_test.go`) fails when a non-test file of `ci-scheduler/` contains `/dispatches`, `/cancel`, `/force-cancel` or `/rerun`, or when `internal/ghrest` uses a method other than `GET`; a reconcile test against an HTTP test server fails on any non-`GET` request during a full run over 2 repositories; the same test shows `reconcile_cycle` with `repos` and `gaps` after a run with one failing repository, and a config test that an `@ref` in `RECONCILE_REPOS` is rejected (`ci-scheduler/cmd/reconcile/main_test.go`); controller tests lock `poll_ok` and `job_start_overdue` (`ci-scheduler/internal/controller/health_test.go`); template tests lock the CronJob `ci-reconcile`, the deletion of the old probe objects, and that `ci-reconcile-pat` is filled from `github_runner_probe_pat` (`tests/test_ci_reconcile.py`, `tests/test_ci_pool_wiring.py`).
- `make ansible-check` runs syntax-check and ansible-lint (production profile) against the example inventory of every environment (`local` and `server`).

### Verified on `local`

- `make deploy-site ENV=local` finished with `failed=0` on a clean machine; on the second run only the two PAT Secrets were changed.
- `actions/scaleset` accepted the fine-grained PATs, the listener was Running, and both scale sets of the validation repository logged `reconciled`.
- The listener read node usage with its own identity: `capacity_limit` went from 1 to 2 with `usage_ok` `true`.
- With `CI_SELF_HOSTED` set to `true`, the push `lint` ran and succeeded on a `<repo>-push-*` runner, and `setup-python` and `setup-terraform` both worked in the runner image; the PR `lint` was dispatched to a `<repo>-pr-*` runner (not waited for). After switching to `false`, all push jobs ran on `ubuntu-latest`.
- The probe, before the v0.4.0 upgrade: `covered` while real jobs ran; otherwise `probe_sample` was `success`, followed by `probe_run_deleted`, and looking the run up on GitHub returned 404. The leftover-run sweep at the start of each round could list runs with the probe PAT, and three rounds had no `probe_stale_sweep_failed`.
- Queue-time reconciliation (2026-12-18): in one push, `smoke` (`ubuntu-latest`, started 14:41:14) was not reported; `lint` (`<repo>-push`, started 14:41:33) was reported by the 14:45 round (window `[14:40, 14:45)`); the 14:50 round did not report `lint` again and only reported `ci-ok`, which started at 14:48:19. The job `labels` returned by the real API are exactly the scale set names.
- All 16 items of `runner-selftest.yml` passed (non-root, NoNewPrivs, no ServiceAccount token, no docker.sock, can kill its child process, no access to the cluster or the host, DNS only through public nameservers).
- Before the v0.4.0 upgrade, Grafana's `CI` folder had the dashboard "CI runner" and 5 alert rules, all with health `ok`; none of the dashboard's 12 queries returned an error. Queue time, probe and slot panels had data; the failure, cancellation and per-repository-cap counts had no events at the time and showed 0.
- `make remove-runner ENV=local` deleted `ci-runners`, the PriorityClass `ci-runner-low`, both admission rules and bindings, and the ClusterRole and ClusterRoleBinding `ci-listener-node-stats`, and also cleared the five CI alert rules of that version, the dashboard and both ConfigMaps from Grafana (how far the Grafana part was verified on `local` is in [observability verification](observability.md#verification-status)).
- The v0.4.0 upgrade (2026-12-21): afterwards `cronjob/ci-probe`, `secret/ci-probe-pat`, `serviceaccount/ci-probe` and `networkpolicy/ci-probe-egress` were all NotFound, and the CronJob and ServiceAccount `ci-reconcile`, the Secret `ci-reconcile-pat` and the NetworkPolicy `ci-reconcile-egress` were present.
- The reconcile Job `ci-reconcile-29963835` completed in 5 seconds (start 05:15:00Z, completion 05:15:05Z) against the 240-second `activeDeadlineSeconds`, and printed `{"event":"reconcile_cycle","gaps":0,"repos":1}`. The probe PAT had been narrowed on GitHub to Actions: Read-only and Metadata: Read-only before the upgrade, so this run used the narrowed token. With the token from `ci-reconcile-pat`, reading a run returned 200 and cancelling an already completed run of the validation repository returned 403 (`Resource not accessible by personal access token`).
- The listener printed `poll_ok` for both scale sets of the validation repository at 05:11:08Z and 05:16:10Z (5 minutes apart), with `assigned` 0 and `running` 0.
- No `workflow_dispatch` run was created in the validation repository after the upgrade; the last one (01:45:03Z) came from the probe before the upgrade.
- After the upgrade, Grafana's provisioning API listed the eight CI alert rules, all inactive with health `ok`, and returned 404 for `ci-runner-probe-failing` and `ci-runner-probe-cycle-missing` (details in [observability verification](observability.md#verification-status)).
- After the upgrade, the reconcile printed `reconcile_cycle` with `gaps` 0 every 5 minutes from 05:15 to 08:10 (36 rounds, no round missing), and `job_queue_time` for five real jobs of the validation repository between 05:25 and 05:35, with `queue_seconds` from 17 to 39.
- A deploy without a probe PAT (`-e github_runner_probe_pat=` and an empty prompt), over stand-ins for the four probe objects created at 08:28: afterwards all four were NotFound, and `ci-reconcile` and `ci-reconcile-pat` were unchanged (created 05:10, same image, the 08:30 round scheduled as usual).
- "Listener is not polling" with the listener scaled to 0: for 10 minutes (08:13:54 to 08:24:04) it stayed Normal; for 25 minutes (08:36:15 to 09:01:15) it fired for both scale sets at 08:56:00, 20 minutes after the last `poll_ok` (08:35:05), and was Normal again at 09:03:00, a minute after the first `poll_ok` (09:02:16).
- After the b2ecd87 upgrade, a job that slept 12 minutes on `<repo>-push` (started 07:41, completed 07:53) printed `job_started` and `job_completed` with the same `job_id` (a GUID); at 07:51:11, more than 10 minutes after the assignment, `poll_ok` showed `assigned` 1 and `running` 1, and no `job_start_overdue` was printed. All eight CI alert rules stayed inactive with health `ok`. Before this fix every `job_started` and `job_completed` printed a runner request ID of 0.

### Verified on a native amd64 host

On 2026-12-22, `v0.4.1` on a native amd64 host: Ubuntu 26.04.1, kernel `7.0.0-43-generic`, LSMs `lockdown,capability,landlock,yama,apparmor,bpf,ima,evm`, `kernel.apparmor_restrict_unprivileged_userns=1`, k3s `v1.37.3+k3s1`. The cluster and Grafana were installed by another repository, and only `deploy_runner.yml` ran; the validation repository was the only one served.

- `make deploy-runner` first stopped at the image import because `/var/lib/gh-self-runner/airgap` did not exist (those directories come from `deploy_k3s.yml`, [#93](https://github.com/libterty/GH-Self-Runner/issues/93)); with the same directories created by hand (root, `0700`) it finished with `failed=0`. The listener logged `reconciled` and `poll_ok` for both scale sets with no `session_conflict_retry`; Grafana got the `gh-self-runner-ci` folder with the dashboard and the eight rules, and rules of the same uids that another provisioning file had left in a different folder moved into it.
- seccomp `RuntimeDefault` blocks calls: in a runner Pod `/proc/self/status` showed `Seccomp: 2`, and `keyctl(KEYCTL_GET_KEYRING_ID, KEY_SPEC_SESSION_KEYRING, 0)` returned `-1 EPERM` (keyctl needs no capability and AppArmor does not mediate it).
- The isolation self-test: 16 items, 1 failed, twice: "Can kill its own child process". The runner container's AppArmor label was `cri-containerd.apparmor.d//&unconfined (enforce)`, containerd's default profile. Every other item passed.
- `make remove-runner` deleted the pool, and the CI folder, rules and dashboard from that Grafana.

On the same day, the same host with `main` at `0f3e4ba` (containerd `v2.3.7-k3s1`), after the [Runner Pod AppArmor profile](#runner-pod-apparmor-profile) and the deploy directory fix ([#93](https://github.com/libterty/GH-Self-Runner/issues/93)) were merged ([#50 comment](https://github.com/libterty/GH-Self-Runner/issues/50#issuecomment-7941378078)):

- `make deploy-runner` detected AppArmor, installed `/etc/apparmor.d/gh-self-runner-runner` (root, `0644`) and loaded it (`gh-self-runner-runner (enforce)` in `/sys/kernel/security/apparmor/profiles`). The listener config had `appArmorProfile: gh-self-runner-runner`; the runner Pod had `appArmorProfile: {type: Localhost, localhostProfile: gh-self-runner-runner}` at Pod level and none on the container.
- The isolation self-test: `Checked 16 items, 0 failed`, including "Can kill its own child process". The runner container's label was `gh-self-runner-runner//&unconfined (enforce)`. seccomp still blocked `keyctl` with `EPERM`.
- Admission on the real apiserver (`kubectl create --dry-run=server --as=system:serviceaccount:ci-runners:ci-listener`): the legal Pod passed; no profile, `RuntimeDefault`, another `Localhost` profile, a container-level profile and a `container.apparmor.security.beta.kubernetes.io/` annotation were each rejected by `ci-runner-pod-template` with the rule's message.
- A second `make deploy-runner`: the install task `ok`, the load task skipped; only the two PAT Secrets changed.
- `make remove-runner`: the profile was unloaded with `apparmor_parser --remove` and the file deleted; the namespace and admission policies were gone.
- On `local` (no AppArmor): no profile installed, `appArmorProfile: ""` in the listener config, no `appArmorProfile` on the runner Pod, self-test `0 failed`.

### Not yet verified

- AppArmor releases other than Ubuntu 26.04, such as Ubuntu 24.04: not tried.
- A host with AppArmor but without `apparmor_parser` stopping before any change: Static review only (`tests/test_runner_apparmor.py`); not run on a real host.
- `apparmor_parser` failing to load the profile, which stops the run before the admission rule: Static review only (`tests/test_runner_apparmor.py`); not run on a real host.
- Whether the dashboard counts are drawn correctly when failure, cancellation and per-repository-cap events happen.
- The listener logging `demand_read_failed` when Actions read is removed.
- Attempts to exceed permissions with the runner, listener and reconcile identities (reading other Secrets, exec, attach, `nodes/proxy`, other namespaces, creating Pods outside the template, cancelling ordinary CI runs) all being rejected. `runner-selftest.yml` only checks from inside a runner and does not cover the listener and reconcile identities.
- Deleting the scale sets on GitHub after removal: a manual step, not tested.
- Crashing the listener after a slot is granted, after GitHub assigns, when the quota rejects a Pod, while a Pod is Pending, and when a job is cancelled before its runner starts: after the restart no runner is created twice, no slot is held twice, no job is silently lost and no slot leaks forever.
- GitHub assigning the oldest job first when one scale set has several jobs queued and capacity goes up by 1.
- A job writing past its ephemeral-storage limit being evicted without the node entering DiskPressure.
- Queue time and performance under Rosetta: `local` only checks that things work.
- The alerts "Runner cannot pick up jobs" (`job_start_overdue`), "Runner Pods keep failing" (`pod_retries_exhausted`), "Listener cannot read the queue" and "Reconcile is not running" actually firing: no fault was injected on `local`. The events are covered by the controller and reconcile tests, and the rules by `tests/test_ci_runner_alerts.py` ([observability verification](observability.md#verification-status)).
- Whether GitHub's dispatch, re-run and delete endpoints refuse a PAT with only Actions read; cancel was checked (To be confirmed, see [Separated permissions](#separated-permissions)).
