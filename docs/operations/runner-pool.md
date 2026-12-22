**English** | [繁體中文](./runner-pool.zh-TW.md)

# Operating the shared runner pool

For administrators of the shared CI runner pool. You use SSH, sudo, kubectl and `gh`; changing repository variables and creating fine-grained PATs needs an admin of the served repository.

Use this page to deploy or upgrade the pool (including [the upgrade to v0.4.0](#upgrade-to-v040) and [the check after the host's k3s changes](#after-the-hosts-k3s-changes)), store or replace the GitHub PATs, check its health, change concurrency, run the isolation self-test, send CI back to GitHub-hosted runners, or remove the whole pool. When something is broken, go to [`troubleshooting.md`](troubleshooting.md#find-your-symptom). Adding or removing one repository is in [`../getting-started/onboard-a-repository.md`](../getting-started/onboard-a-repository.md); k3s, the observability stack and bundling are in [`deploy.md`](deploy.md); how the pool works is in [`../spec/ci-runner.md`](../spec/ci-runner.md).

The pool was deployed from scratch on `local` (an arm64 OrbStack machine on a Mac) on 2026-12-18; what that run verified is in [the CI runner verification status](../spec/ci-runner.md#verification-status). There is no production host yet.

| Item | Value |
| --- | --- |
| Served repositories | Private repositories listed in `github_runner_repos` in `inventories/<env>/host_vars/<host>.yml`, which is not under version control. The commands below write a served repository as `<owner>/<repo>` |
| Listener | Deployment `ci-listener` in namespace `ci-runners`, 1 replica, image `gh-self-runner-tools:<12 characters>` |
| Runners | One Pod per job, named `<scale set>-<5 characters>` (for example `<repo>-push-<5 characters>`), image `gh-self-runner-runner:<runner version>-<12 characters>`. At most `github_runner_max_runners` at once (default 20, `local` 2), and each repository has its own cap (`perRepoMax`, default 3, `local` 2); push jobs get slots first |
| Reconcile | CronJob `ci-reconcile`, which every 5 minutes reads (`GET` only) each repository's runs and jobs and prints the queue time of real jobs. It creates no run in a served repository |
| Alerts and dashboard | Grafana's `CI` folder: the health alerts "Listener is not polling", "Runner Pods keep failing", "Runner cannot pick up jobs", "Listener cannot read the queue" and "Reconcile is not running", plus "Runner Pod cannot be scheduled" and two paused rules; and the dashboard "CI runner" |
| Settings | `group_vars/all/github_runner.yml`, overridden for `local` in `inventories/local/group_vars/local.yml`; the repository list is in the host_vars file; the runner version is in `group_vars/all/versions.yml` |
| PATs | Secrets `ci-listener-pat` and `ci-reconcile-pat` in the cluster; `inventories/<env>/ci-runner.vault` on the Mac (ansible-vault encrypted, not under version control, back it up separately) |
| Where commands run | `make` and `gh` on the Mac in the repository root (Ansible reaches the host over SSH); `sudo k3s kubectl` on the host (`ssh gh-self-runner-arm64@orb`, see `ansible_user` and `ansible_host` in `inventories/local/hosts.yml`) |

**Change settings only through "edit `group_vars`, merge the PR, dry-run on the Mac, `make deploy-runner`".** Do not `kubectl edit` the listener's ConfigMap or Deployment in the cluster: the next playbook run puts them back.

**The parameter that is easiest to get wrong: `make deploy-bundle` takes no `ENV=`, and `make deploy-runner` always needs `ENV=local`.** Without `ENV`, make only lists the available environments and runs no Ansible.

## Actions that need approval

| Action | Who | Details |
| --- | --- | --- |
| Deploy to the production host | The host has not arrived; rules to be set when it does | Only `local` has been deployed so far; a new host gets its own environment as in [Add an environment](deploy.md#add-an-environment) |
| Change `CI_SELF_HOSTED`, create or change a PAT | An admin of the served repository | [Rotate the PATs](#rotate-the-pats), [Fall back to GitHub-hosted](#fall-back-to-github-hosted) |
| Make a served repository public | Remove that repository from the pool first | [When to stop](troubleshooting.md#when-to-stop) |

## Deploy or redeploy

Use this after any change to `group_vars`, `images/` or `ci-scheduler/`. Everything runs in the repository root on the Mac.

1. Switch to the merged `main`: `git switch main && git pull --ff-only`.
2. If `images/ci-runner/`, `images/ci-tools/`, `ci-scheduler/` or the runner version changed, bundle again:

   ```bash
   make deploy-bundle
   cat bundle/ci-runner-image bundle/ci-tools-image
   ```

   It ends with `failed=0`, and the last two lines are `gh-self-runner-runner:<runner version>-<12 characters>` and `gh-self-runner-tools:<12 characters>`.
3. Dry run (no PAT, does not read the encrypted file, creates no Secret, deletes nothing):

   ```bash
   make deploy-runner-check ENV=local
   ```

   It ends with `failed=0`.

   | What the dry run shows | Meaning |
   | --- | --- |
   | The diff has changes to ConfigMap `ci-listener-config` or Deployment `ci-listener` | The real run recreates the listener (see below) |
   | Stops at `Stop when a repo is public or its visibility is unknown` | A repository is not private, or looking it up on the GitHub API without credentials did not return 404 |
   | Stops at `Stop when the pool does not fit in the quota` or `Stop when the pool exceeds the Pod count of the quota` | The hard max plus the listener and the reconcile do not fit in the quota |
   | Stops at one of the environment checks, such as `Check that the environment has its group_vars file` | `ENV` does not name a valid environment; see [Preflight](troubleshooting.md#preflight) |

   When it stops, act on the message; do not work around it.
4. Run it for real: `make deploy-runner ENV=local` (how it gets the PATs is below). It ends with `failed=0`.
5. Check the pool as in [Check health](#check-health).

**When the listener is recreated, new jobs wait on GitHub for a while.** The Deployment uses `Recreate`: the old listener gets SIGTERM and closes its sessions, then the new one starts. New jobs wait on GitHub until the new listener logs one `reconciled` per scale set (how long has not been measured). Runner Pods that are already running are not affected.

**The first deploy on a host with AppArmor.** Choose a time with no jobs running. This deploy applies the new admission rule before it recreates the listener, so Pods that the old listener creates (they set no AppArmor profile) are rejected and retried until the new listener runs. Run step 2 (`make deploy-bundle`) even when it would otherwise be skipped: the listener config has the new key `appArmorProfile`, and a listener built from an older tools image does not know it, so it fails with `parse config <path>: json: unknown field "appArmorProfile"` and crash-loops. What the deploy does on the host is in [Runner Pod AppArmor profile](../spec/ci-runner.md#runner-pod-apparmor-profile).

To deploy k3s and the observability stack too, run `make deploy-site ENV=local` instead, as in [`deploy.md`](deploy.md#redeploy-after-a-merge).

### How the deploy gets the PATs

- When `inventories/local/ci-runner.vault` exists, make adds `--ask-vault-pass` and the playbook asks `Vault password:` at the start. `deploy_runner.yml` decrypts the file on the Mac and the PATs reach the host only over Ansible's SSH connection, through stdin to kubectl. They never appear on a command line or in a file on the host.
- Without the encrypted file, or when it lacks a key, the deploy falls back to the environment variables `CI_LISTENER_PAT` and `CI_PROBE_PAT`, and without those it prompts (no echo).
- Without a listener PAT it stops and changes nothing. Without a probe PAT (the reconcile's credential) it deploys the listener as usual, the reconcile part prints `[SKIPPED]`, and any reconcile already in the cluster stays as it is.
- Every deploy, with or without a probe PAT, deletes the objects of the old probe if they are still there (`cronjob/ci-probe`, `secret/ci-probe-pat`, `serviceaccount/ci-probe`, `networkpolicy/ci-probe-egress`). If a delete fails or takes longer than 120 seconds, the deploy stops at `Delete the old probe CronJob, PAT Secret, service account and network policy`; see [`troubleshooting.md`](troubleshooting.md#alerts-and-reconcile).
- With no setting changed, a rerun still reports the two Secrets as changed: server-side apply counts them every time.
- Add `ANSIBLE_ARGS=-K` when sudo on the host asks for a password.

## Check health

Steps 1 to 6 run on the host (`ssh gh-self-runner-arm64@orb`), step 7 in a browser and step 8 on the Mac.

1. Objects in the cluster:

   ```bash
   sudo k3s kubectl -n ci-runners get deploy,cronjob,pods
   ```

   - `deployment.apps/ci-listener` is `1/1`.
   - `cronjob.batch/ci-reconcile` has `SUSPEND` `False` and `LAST SCHEDULE` within 5 minutes.
   - There is no `cronjob.batch/ci-probe`.
   - `ci-listener-<hash>` is `1/1 Running`, and `RESTARTS` is not climbing.
   - While jobs run you see `<repo>-push-<5 characters>` or `<repo>-pr-<5 characters>` Pods; no runner Pods while idle is normal.
2. What the listener did in the last hour:

   ```bash
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener --since=1h | grep -o '"event":"[a-z_]*"' | sort | uniq -c
   ```

   Healthy output has `poll_ok` (each scale set at least once every 5 minutes), `slot_granted`, `pod_created`, `job_started`, `job_completed` and the occasional `capacity_limit`, plus `listener_start` and `reconciled` right after the listener starts. If you see `session_*`, `poll_failed`, `demand_*`, `job_start_overdue`, `pod_create_failed`, `pod_*_reclaimed` or `pod_retries_exhausted`, go to [`troubleshooting.md`](troubleshooting.md#find-your-symptom). What each event means is in [stdout events](../spec/ci-runner.md#stdout-events).
3. Every scale set is connected and polling (the listener logs one `reconciled` per scale set when it starts, then `poll_ok` per scale set at least every 5 minutes, also while idle):

   ```bash
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener | grep '"event":"reconciled"'
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener --since=10m | grep '"event":"poll_ok"' | grep -o '"scale_set":"[^"]*"' | sort | uniq -c
   ```

   The first command prints two lines for each served repository, with `scale_set` `<repo>-push` and `<repo>-pr`. The second prints the same scale sets, each with a count of at least 1. A scale set missing from the second output is not polling; see [Listener is not polling](troubleshooting.md#alerts-and-reconcile).
4. Whether the slot limit is held down:

   ```bash
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener | grep '"event":"capacity_limit"' | tail -3
   ```

   In the last line `usage_ok` is `true` and `to` is between `capacityMin` (default 2, `local` 1) and the hard max (default 20, `local` 2). If `to` stays at `capacityMin` with `usage_ok` `false`, the listener cannot read node usage; see [Queueing or wrong concurrency](troubleshooting.md#queueing-or-wrong-concurrency).
5. The latest reconcile run:

   ```bash
   job=$(sudo k3s kubectl -n ci-runners get jobs --sort-by=.metadata.creationTimestamp -o name | grep ci-reconcile | tail -1)
   sudo k3s kubectl -n ci-runners logs "$job" | grep -E '"event":"reconcile_(cycle|gap)"'
   ```

   The last line is one `reconcile_cycle` with `repos` equal to the number of served repositories and `gaps` 0, and there is no `reconcile_gap`. `gaps` equal to `repos` usually means the probe PAT cannot read Actions; see [Reconcile is not running or reports gaps](troubleshooting.md#alerts-and-reconcile). A run ends within 240 seconds; while the latest Job is still running its log has no `reconcile_cycle` yet, so look again in a few minutes. The reconcile only reads, so nothing appears in the served repositories' Actions list.
6. Quota usage:

   ```bash
   sudo k3s kubectl -n ci-runners describe resourcequota ci-runners
   ```

   Used `pods` is "1 listener + 0 or 1 reconcile + the runners running or Pending", and never exceeds Hard (default 22, `local` 4; check whether the inventory overrides `github_runner_quota_pods`).
7. Grafana: open it as in [`deploy.md`](deploy.md#grafana).
   - In the `CI` folder under **Alerting → Alert rules**, "Listener is not polling", "Runner Pods keep failing", "Runner cannot pick up jobs", "Listener cannot read the queue", "Reconcile is not running" and "Runner Pod cannot be scheduled" are Normal ("Job may be stuck (not implemented)" and "Queue time exceeds SLO" are Paused, which is expected). There is no rule named "Probe is not running".
   - **Dashboards → CI → CI runner** shows every scale set in "Scale sets polling", and "Pool faults" is empty.
8. On GitHub (on the Mac):

   ```bash
   gh api repos/<owner>/<repo>/actions/runners --jq '.total_count, (.runners[] | {name, status, busy})'
   ```

   While idle `total_count` is 0; while jobs run, the runner names match the runner Pods on the host one to one. A name that is not `<repo>-push-<5 characters>` or `<repo>-pr-<5 characters>` is a reason to stop; see [When to stop](troubleshooting.md#when-to-stop).

## Measure queue time and job duration

`scripts/ci_benchmark.py` reads one repository's runs and jobs from the GitHub REST API and prints queue time and job duration as p50, p95 and sample count, split by runner (the pool or GitHub-hosted) and by event class (push, which includes `workflow_dispatch`, or pr). It uses the same rules as the reconcile: a job ran on the pool when its only label is `<repo>-push` or `<repo>-pr`, queue time is the job's `created_at` to `started_at`, and a job counts as started only when a runner took it (GitHub also fills `started_at` on queued jobs). Run it on the Mac:

```bash
GH_TOKEN=$(gh auth token) python3 scripts/ci_benchmark.py <owner>/<repo> \
  --since 2026-12-01 --until 2026-12-14 --label example/repo --json bench.json
```

- The output never contains the repository name; it prints `--label` instead, so the table can be published.
- Skipped jobs, jobs cancelled before they started and unfinished jobs are counted in their own columns, not dropped. Runs of `ci-probe.yml` are left out and counted: history from before v0.4.0 still has the probe's synthetic runs.
- Only the latest attempt of each run is read. One window returns at most 1000 runs; the script warns when there are more, so split the window.
- The minutes are each job's duration rounded up to a whole minute, the way GitHub bills a hosted job. For pool jobs that is what the same durations would have cost on GitHub-hosted runners, not a measured hosted duration.
- Numbers from `local` only show that the script works: jobs there run under Rosetta.

The REST API does not see the windows the reconcile could not read. Count them in Grafana's Explore over the same range (data from before v0.4.0 is under `container="probe"` instead):

```logql
sum(count_over_time({namespace="ci-runners", container="reconcile"} | json | event="reconcile_gap" [$__range]))
```

## Change concurrency

Three numbers decide concurrency:

- The hard max (`github_runner_max_runners`, default 20, `local` 2), across all repositories.
- The slot limit the listener sets from node usage (between `capacityMin` and the hard max).
- Each repository's cap (`perRepoMax`, default 3, `local` 2; `repoMax` overrides it per repository and has no entries today). A repository can use the smaller of its cap and the slot limit; once it is full it gets no slot even when the pool has free ones.

| What to change | Where (`group_vars/all/github_runner.yml`, or the override in `inventories/<env>/group_vars/<env>.yml`; `local` already has one) | Range |
| --- | --- | --- |
| How many runners at most | `github_runner_max_runners` | At least 1, no upper bound in code. Change the ResourceQuota (`github_runner_quota_*`) with it; `make check` and the pre-deploy check compute whether it fits |
| How many per repository | `github_runner_listener_settings.perRepoMax` (default) and `repoMax` (keyed by `owner/name`) | 1 to the hard max; `repoMax` may only name repositories the listener serves, otherwise the deploy stops at `Check the per-repo slot caps` |
| How many to keep under host pressure | `github_runner_listener_settings.capacityMin` | 0 to the hard max |
| What counts as too much pressure | `memAvailableMinPercent` (available memory below this percent), `cpuMaxPercent` (CPU usage above this percent) | 0 to 100, provisionally 15 and 80 |
| How many to add or remove every 30 seconds | `capacityStep` | Provisionally 1 |
| How long a PR waits before it jumps the queue | `maxWait` | Provisionally `15m` |

**`github_runner_listener_settings` is not merged: an override in `inventories/<env>/group_vars/<env>.yml` must copy the whole dictionary and change only the values you mean to change.**

Steps:

1. On the Mac, change the values above, run `make check`, open a PR and merge it.
2. Deploy as in steps 1, 3 and 4 of [Deploy or redeploy](#deploy-or-redeploy). The dry-run diff is ConfigMap `ci-listener-config` and the Deployment's `gh-self-runner/config-sha256` annotation; the real run recreates the listener.
3. On the host, confirm:

   ```bash
   sudo k3s kubectl -n ci-runners get configmap ci-listener-config -o jsonpath='{.data.config\.json}{"\n"}'
   ```

   The JSON shows the new values. Lowering the hard max does not kill runners already running; it only stops granting new slots.

## Upgrade the runner or tool images

Runner auto-update is off (`DisableUpdate` on the scale set). **GitHub rejects runner versions that are too old** (an upgrade is needed within about 30 days of a new release; not checked against the official documentation); past that, runners receive no jobs.

### Check when the current version is deprecated

After `registration_deprecates_at` the version can no longer register; after `runtime_deprecates_at` registered runners stop receiving jobs too. On the Mac, with an account that is a repository admin (the version is `github_runner_version` in `group_vars/all/versions.yml`):

```bash
gh api "repos/<owner>/<repo>/actions/runners/deprecations/$(awk -F'"' '/^github_runner_version:/ {print $2}' group_vars/all/versions.yml)"
```

`null` means no deprecation is scheduled. If a date shows up, upgrade before it as below.

### Upgrade the runner version

1. On the Mac, find the latest release:

   ```bash
   gh release list -R actions/runner --limit 3
   ```

2. Find the linux/amd64 digest of the new official image (not the digest of the multi-platform index):

   ```bash
   docker buildx imagetools inspect ghcr.io/actions/actions-runner:<new version>
   ```

   Take the value after `@sha256:` in the `Name:` of the `Platform: linux/amd64` entry.
3. On the Mac, change both places together, run `make check`, open a PR and merge it (`tests/test_ci_runner_image.py` checks that the two versions match):
   - `github_runner_version` in `group_vars/all/versions.yml`
   - `FROM ghcr.io/actions/actions-runner:<new version>@sha256:<digest>` in `images/ci-runner/Dockerfile`, together with the lookup date in the comment above it
4. Bundle, dry-run and deploy as in [Deploy or redeploy](#deploy-or-redeploy); step 2 must show the new `gh-self-runner-runner:<new version>-<12 characters>`.
5. On the host, confirm the listener uses the new image:

   ```bash
   sudo k3s kubectl -n ci-runners get configmap ci-listener-config -o jsonpath='{.data.config\.json}{"\n"}' | grep -o '"runnerImage":"[^"]*"'
   ```

   It is the name from step 4. Runner Pods created after this use the new image; old runner Pods disappear once their job finishes.
6. After the next CI run, confirm the version from the job log on the Mac (GitHub prints it in Set up job; not tested):

   ```bash
   gh run view -R <owner>/<repo> --log <run id> | grep -m1 'Current runner version'
   ```

The listener writes the runner image name and tag into the runner Pod's environment variable `GH_SELF_RUNNER_IMAGE`. A served repository that uses it as a cache key gets a new key automatically when the image changes.

### Upgrade the tools image

When `ci-scheduler/` or `images/ci-tools/Dockerfile` changed, bundle, dry-run and deploy as in [Deploy or redeploy](#deploy-or-redeploy); the tag changes by itself. On the host, confirm:

```bash
sudo k3s kubectl -n ci-runners get deployment/ci-listener cronjob/ci-reconcile -o wide
```

Both rows show the new `gh-self-runner-tools:<12 characters>` under `IMAGES`. Then run steps 2 to 5 of [Check health](#check-health).

## Upgrade to v0.4.0

v0.4.0 removes the probe: the CronJob `ci-probe`, which dispatched `ci-probe.yml` to every served repository, is replaced by the read-only CronJob `ci-reconcile`, which only reports queue time. The pool's health comes from listener and reconcile events instead. Do this once per environment, when it moves from an earlier version to v0.4.0. Everything runs on the Mac in the repository root, on the merged `main` at the `v0.4.0` tag or later.

1. Narrow the probe PAT on GitHub. Under **Settings → Developer settings → Personal access tokens → Fine-grained tokens**, either edit the PAT you stored under `probe` so that its repository permissions are only **Actions: Read-only** and **Metadata: Read-only**, or create a new one with only those two on the served repositories. The PAT keeps the name `probe`; only its permissions change.

   Key: nothing in the deploy checks the permissions. A PAT that still has Actions write keeps working, and the cluster then still holds a token that can create runs in the served repositories.
2. Only if the token value changed (for example you created a new PAT), store it again:

   ```bash
   make ci-pat-store FOR=probe
   ```

   It prints `Stored the probe PAT in inventories/local/ci-runner.vault. …`. Then update the backup outside the repository.

   Not verified: whether editing an existing fine-grained PAT's permissions keeps its token value. If GitHub shows you a new token after the edit, treat it as changed and store it.
3. If the environment's inventory sets any of these variables, delete them from `inventories/<env>/host_vars/<host>.yml` or `inventories/<env>/group_vars/<env>.yml`. They are removed and ignored if left:

   | Variable | What to do |
   | --- | --- |
   | `github_runner_probe_timeout_minutes`, `github_runner_probe_skip_window_minutes`, `github_runner_probe_refs`, `github_runner_probe_default_ref` | Delete |
   | `github_runner_probe_resources` | Rename to `github_runner_reconcile_resources` (same keys); left under the old name, it is ignored and the defaults apply |

   `github_runner_probe_pat` keeps its name.
4. Bundle again (the tools image now holds `/reconcile` instead of `/probe`), then dry-run and deploy:

   ```bash
   make deploy-bundle
   make deploy-runner-check ENV=local
   make deploy-runner ENV=local
   ```

   Each ends with `failed=0`. The real run reports `changed` at `Delete the old probe CronJob, PAT Secret, service account and network policy`: it deletes `cronjob/ci-probe`, `secret/ci-probe-pat`, `serviceaccount/ci-probe` and `networkpolicy/ci-probe-egress`, and **stops if it cannot delete them**, so a CronJob that still dispatches is never left running unnoticed (see [`troubleshooting.md`](troubleshooting.md#alerts-and-reconcile)). The dry run skips this task. The deploy also deletes the old alert rules `ci-runner-probe-failing` ("Runner cannot pick up jobs") and `ci-runner-probe-cycle-missing` ("Probe is not running") from Grafana through `deleteRules` in the rule file; "Runner cannot pick up jobs" comes back under the new uid `ci-runner-job-start-overdue`.
5. If you created a new PAT in step 1, delete the old one on GitHub under **Settings → Developer settings → Personal access tokens → Fine-grained tokens**.
6. Check the pool as in [Check health](#check-health). On the host, confirm the old objects are gone:

   ```bash
   sudo k3s kubectl -n ci-runners get cronjob,secret,serviceaccount,networkpolicy | grep ci-probe
   ```

   It prints nothing.
7. Tell the served repositories that they may delete `.github/workflows/ci-probe.yml` at any time. Nothing dispatches or reads it any more; deleting it is not required.

Without a probe PAT the listener still deploys, the reconcile part prints `[SKIPPED]`, and "Reconcile is not running" fires until a PAT is given. The old probe objects are deleted either way. Queue-time panels and "Queue time exceeds SLO" now read `container="reconcile"`, so data from before the upgrade (under `container="probe"`) no longer shows on the dashboard; Loki keeps it for 720 hours.

## After the host's k3s changes

On a host with AppArmor, runner Pods run under the profile `gh-self-runner-runner`, which is a copy of containerd's default profile with one change, the signal rules ([Runner Pod AppArmor profile](../spec/ci-runner.md#runner-pod-apparmor-profile)). The copy does not follow containerd by itself when k3s changes version. Do these steps after k3s is installed or upgraded on every host with AppArmor, including when someone else upgrades a shared cluster. A host without AppArmor needs none of them.

containerd generates the default profile in memory, so no command on the host prints its rules. The check compares the rules in containerd's source at the version k3s runs with the profile file.

1. Check that the host has AppArmor. Both commands must print their line:

   ```bash
   tr ',' '\n' < /sys/kernel/security/lsm | grep -x apparmor
   test -e /sys/kernel/security/apparmor/profiles && echo profiles-present
   ```

   They print `apparmor` and `profiles-present`. If the first prints nothing, the host has no AppArmor and the steps end here.
2. Find the containerd version that k3s runs on the host:

   ```bash
   sudo k3s ctr version
   ```

   Read the `Version` line under `Server`. That is containerd's version; the one under `Client` is not.
3. Open containerd's AppArmor template at that version on GitHub. containerd tags start with `v`, so version `2.0.0` is the tag `v2.0.0`:

   `https://github.com/containerd/containerd/blob/<tag>/contrib/apparmor/template.go`

   The rules are the profile text inside the template. The Go code around them is not part of the rules.
4. Compare the rules with `roles/github_runner/files/gh-self-runner-runner.apparmor` in this repository. Template placeholders become this profile's name (`{{.Name}}`) and `abi <abi/3.0>,`. The pool's only change is the signal rules: the template's five `signal ... peer=...` rules are replaced by one `signal (send,receive),`. Every other rule, including `ptrace (trace,tracedby,read,readby) peer=gh-self-runner-runner,`, must match.
   - If they match, go to step 5.
   - If a rule was added, removed or changed, open a pull request that updates the file and keeps the `signal (send,receive),` change. After it is merged, run `make deploy-runner ENV=<env>` on the Mac to load the new profile, then go to step 5.
5. Rerun the [isolation self-test](#run-the-isolation-self-test). It must end with `0 failed`. If step 4 changed the profile, run it after the deploy, so that the new profile is the one in use.

## Rotate the PATs

Do this the first time, before a PAT expires, or when you suspect a leak. The steps are the same in every case.

**Never paste a PAT into a chat, issue, note or anywhere that keeps it.** The listener PAT can manage the served repositories' runners; the probe PAT can read their runs and jobs (and more, if it was never narrowed).

### Permissions of the two PATs

Both are fine-grained PATs, created on the account of the repository owner, with Repository access set to only the served repositories (the repositories in `github_runner_repos`). The second one is the reconcile's credential; it keeps the name probe from earlier versions:

| PAT | Key in the encrypted file | Environment variable (without the file) | Permissions | Secret in the cluster |
| --- | --- | --- | --- | --- |
| Listener | `listener` | `CI_LISTENER_PAT` | Administration: Read and write; Actions: Read-only | `ci-listener-pat` |
| Probe (used by the reconcile) | `probe` | `CI_PROBE_PAT` | Actions: Read-only; Metadata: Read-only | `ci-reconcile-pat` |

### Store a PAT in the encrypted file

On the Mac, in the repository root:

```bash
make ci-pat-store FOR=both
```

- `FOR` picks which PAT to store: `listener` or `probe` replaces only that one and keeps the other; `both` stores the same value under both. For two different PATs, run `FOR=listener` and then `FOR=probe`.
- Without `ENV` it stores into `local`; for another environment add `ENV=<env>` (its directory must already exist under `inventories/`).
- It asks `GitHub PAT (input is hidden):` first (paste it from GitHub; surrounding whitespace is trimmed), then `Vault password:`. When the encrypted file does not exist yet it asks for the password twice, and the password must be at least 20 characters.
- If the input is not in a GitHub PAT format (classic or fine-grained), it stops, writes nothing and does not print what you pasted.
- On success it prints `Stored the <listener, probe> PAT in inventories/local/ci-runner.vault. This file is not committed to git; back it up separately. …`. When the content is already the same it prints `No change: …` and leaves the file alone.

Confirm the file is encrypted and git does not track it:

```bash
head -1 inventories/local/ci-runner.vault
git check-ignore inventories/local/ci-runner.vault
```

The first line must be `$ANSIBLE_VAULT;1.1;AES256`, and the second command must print the path (it is blocked by `.gitignore`). **Back this file up outside the repository** (for example as an attachment in a password manager); without a backup, a broken Mac means creating new PATs.

### Replace the PATs

1. Create the new PAT with the permissions in [Permissions of the two PATs](#permissions-of-the-two-pats).
2. Note the listener's current PAT hash, to compare in step 5 (on the host):

   ```bash
   sudo k3s kubectl -n ci-runners get deployment ci-listener -o jsonpath='{.spec.template.metadata.annotations.gh-self-runner/pat-sha256}{"\n"}'
   ```

3. On the Mac, store the new PAT as in [Store a PAT in the encrypted file](#store-a-pat-in-the-encrypted-file): `make ci-pat-store FOR=both` for one PAT, or `FOR=listener` and then `FOR=probe` for two. Then update the backup outside the repository.
4. On the Mac, run `make deploy-runner ENV=local`. Both Secrets are replaced.
5. On the host, confirm the listener was recreated. The Pod template annotation `gh-self-runner/pat-sha256` is the hash of the listener PAT; it changes with the PAT, and the Deployment recreates the listener (the listener reads its PAT only at startup):

   ```bash
   sudo k3s kubectl -n ci-runners get deployment ci-listener -o jsonpath='{.spec.template.metadata.annotations.gh-self-runner/pat-sha256}{"\n"}'
   sudo k3s kubectl -n ci-runners get pods -l app.kubernetes.io/component=listener
   ```

   The first line differs from step 2, and the listener Pod's `AGE` matches the deploy you just ran. If only the probe PAT changed, the hash stays the same and the listener is not recreated, which is expected. Every reconcile run is a new Pod, so the next run uses the new PAT.
6. Run steps 2, 3 and 5 of [Check health](#check-health): a new `reconciled`, the listener gets jobs, and the next reconcile run prints `reconcile_cycle` with `gaps` 0.
7. Delete the old PAT on GitHub under **Settings → Developer settings → Personal access tokens → Fine-grained tokens**.

**Do not skip step 7: old backups still hold the old PAT encrypted, and anyone with the vault password can decrypt them.** Only revoking it on GitHub makes the old PAT stop working. If you revoke it before steps 5 and 6 confirm that the listener was recreated and gets jobs, problems show up later (`session_open_giving_up` or `poll_failed`, and CI keeps queueing).

If the listener cannot open a session after the new PAT is deployed, first send CI back as in [Fall back to GitHub-hosted](#fall-back-to-github-hosted), then rerun steps 3 and 4 with the old PAT. The old PAT works until it is revoked.

Note: this procedure has not been rehearsed yet.

## Run the isolation self-test

`runner-selftest.yml` runs read-only checks inside a runner Pod: not root, no ServiceAccount token, no access to the cluster or the internal network, DNS only through public nameservers, GitHub reachable. It lives in the served repository; the template is [`examples/consumer-workflows/runner-selftest.yml`](../../examples/consumer-workflows/runner-selftest.yml) in this repository. On `local` all 16 items passed on 2026-12-18.

| Item | Value |
| --- | --- |
| When to run it | After changing the runner Pod template, the NetworkPolicy or the k3s version; after the first deployment to a host; before a new repository sets `CI_SELF_HOSTED` to `true` |
| How to start it | Dispatch it by hand from the served repository's default branch |
| Where it runs | `<repo>-push` of the repository you dispatch it in |

1. On the host, look up the input values:

   ```bash
   sudo k3s kubectl get service kubernetes --namespace default --output jsonpath='{.spec.clusterIP}{"\n"}'
   sudo k3s kubectl get service kube-dns --namespace kube-system --output jsonpath='{.spec.clusterIP}{"\n"}'
   sudo k3s kubectl get service loki --namespace monitoring
   hostname -I
   ip route show default
   ```

   | Input | Where it comes from | Usually |
   | --- | --- | --- |
   | `api_server` | First line, port 443 | `10.43.0.1:443` |
   | `coredns` | Second line, port 53 | `10.43.0.10:53` |
   | `loki` | CLUSTER-IP and PORT(S) of the third command | Look it up each time |
   | `host_ip` | The first address from `hostname -I` | Look it up each time |
   | `lan_host` | The `via` (gateway) of `ip route` plus a port it has open, for example 443 | Look it up each time |

2. **First confirm on the host that every target is reachable.** k3s NetworkPolicies reject with REJECT, so the Pod sees `Connection refused` and the self-test counts it as blocked. A target that is not listening at all also gives `Connection refused` and passes the same way. Replace the `192.0.2.x` values below with those from step 1:

   ```bash
   for target in 10.43.0.1/443 10.43.0.10/53 192.0.2.10/3100 192.0.2.20/6443 192.0.2.20/443 192.0.2.1/443; do
     timeout 5 bash -c "exec 3<>/dev/tcp/$target" && echo "ok $target" || echo "FAIL $target"
   done
   ```

   Every line must be `ok`. If the gateway's 443 is not reachable, use another `IP/port` that the host can reach.
3. On the Mac, dispatch it and wait for it to finish (use the values from step 1):

   ```bash
   repo=<owner>/<repo>
   gh workflow run runner-selftest.yml -R "$repo" \
     -f api_server=10.43.0.1:443 -f coredns=10.43.0.10:53 \
     -f loki=192.0.2.10:3100 -f host_ip=192.0.2.20 -f lan_host=192.0.2.1:443
   sleep 5
   run_id=$(gh run list -R "$repo" --workflow runner-selftest.yml --limit 1 --json databaseId --jq '.[0].databaseId')
   gh run watch -R "$repo" "$run_id"
   ```

4. On the Mac, read the result:

   ```bash
   gh run view -R "$repo" --log "$run_id" | grep -E '\[(PASS|FAIL)\]|Checked [0-9]+ items'
   ```

   The last line must end in `0 failed`. **If any line is `[FAIL]`, do not switch to or keep using the pool**: keep the whole output and stop to investigate.

   If the `/etc/resolv.conf` item fails, look at the runner Pod's DNS settings on the host while it still exists: `sudo k3s kubectl -n ci-runners get pod -l app.kubernetes.io/component=runner -o jsonpath='{range .items[*]}{.metadata.name} {.spec.dnsPolicy} {.spec.dnsConfig.nameservers}{"\n"}{end}'` must print `None ["1.1.1.1","8.8.8.8"]`.

## Fall back to GitHub-hosted

When the listener does not start, sessions do not open, a PAT is invalid, runner Pods keep failing to start, or the host is going down, first move CI back to GitHub-hosted runners and then look for the cause. No PR and no cluster change are needed. Do this on the Mac.

1. Ask a repository admin to set the affected repository to `false`. **Set it to `false`, do not delete it**: if a higher level has a variable of the same name, deleting this one makes that value apply.

   ```bash
   gh variable set CI_SELF_HOSTED --body false -R <owner>/<repo>
   ```

2. Cancel the runs still queued (changing the variable does not make queued jobs choose a runner again):

   ```bash
   repo=<owner>/<repo>
   for id in $(gh run list -R "$repo" --status queued --json databaseId --jq '.[].databaseId'); do
     gh run cancel -R "$repo" "$id"
   done
   ```

   Once they are `cancelled`, rerun them from the PR page or push a new commit. If a rerun still carries the old scale set label and keeps queueing, trigger a new run instead.
3. Confirm the new run is on GitHub-hosted:

   ```bash
   gh api repos/<owner>/<repo>/actions/runs/<run id>/jobs --jq '.jobs[] | {name, runner_name}'
   ```

   `runner_name` is something like `GitHub Actions <number>`.
4. Find the cause in [`troubleshooting.md`](troubleshooting.md#find-your-symptom). After fixing it, check the listener with steps 1 to 4 of [Check health](#check-health), set `CI_SELF_HOSTED` back to `true`, and watch the next job start on the pool.

**During a fallback the pool gets no jobs, so a silent "Runner cannot pick up jobs" or "Runner Pods keep failing" does not prove the pool is fixed.** "Listener is not polling" and "Listener cannot read the queue" still report on the listener.

### Stop the listener from granting slots

To make the listener stop granting slots at once (for example when it keeps creating Pods), run `sudo k3s kubectl -n ci-runners scale deployment/ci-listener --replicas=0` on the host. This is temporary: the next `make deploy-runner` sets it back to 1 replica.

## Remove everything

Do this to remove the whole pool. Removing one repository is in [`../getting-started/onboard-a-repository.md`](../getting-started/onboard-a-repository.md).

1. First set `CI_SELF_HOSTED` to `false` in every served repository as in [Fall back to GitHub-hosted](#fall-back-to-github-hosted); otherwise jobs keep queueing after removal.
2. On the Mac:

   ```bash
   make remove-runner ENV=local
   ```

   Removal needs no PAT, does not read the encrypted file and does not ask for the vault password. The playbook deletes the whole `ci-runners` namespace (waiting up to 300 seconds), then the PriorityClass `ci-runner-low`, the admission rules `ci-runner-pod-template` and `ci-listener-secrets` with their bindings, and the ClusterRole and ClusterRoleBinding `ci-listener-node-stats`. It then prints a `[WARNING]` that the scale sets still exist on GitHub, pointing to step 4 of this section. Last, it clears the CI content from Grafana: it deletes the eight alert rules (and the two old probe uids, if still there) and confirms Grafana no longer has them (waiting up to 2 minutes) before deleting the alert and dashboard ConfigMaps, then waits for the dashboard to disappear (up to 1 minute) and deletes the empty `CI` folders (an earlier version could leave two). This runs last, so if Grafana has a problem the pool is already gone; after fixing Grafana, rerun the same command.
   - Grafana does not exist: it prints a `[WARNING]` and skips that part.
   - The `CI` folder holds items someone else put there: it keeps the folder and prints a `[WARNING]`.
   - Grafana is still an old version without sidecars: it stops. Run `make deploy-observability ENV=local` to upgrade it, then rerun `make remove-runner ENV=local`.
3. On the host, confirm nothing is left in the cluster:

   ```bash
   sudo k3s kubectl get namespace ci-runners
   sudo k3s kubectl get priorityclass ci-runner-low
   sudo k3s kubectl get validatingadmissionpolicy ci-runner-pod-template ci-listener-secrets
   sudo k3s kubectl -n monitoring get configmap grafana-dashboard-ci-runner grafana-alert-ci-runner
   ```

   Every command returns `Error from server (NotFound)`. Grafana has no `CI` folder and none of the eight rules either (check Alerting → Alert rules through the port-forward in [`deploy.md`](deploy.md#grafana)). If the namespace stays `Terminating` for more than a few minutes, stop and investigate; **do not remove the finalizer by hand**.
4. Delete the scale sets on GitHub: ask a repository admin to open **Settings → Actions → Runners** in each served repository and delete `<repo>-push` and `<repo>-pr` (this screen has not been tested; go by GitHub's actual buttons). A scale set left behind receives no jobs without a listener; it just stays in the list.
5. Delete both PATs on GitHub under **Settings → Developer settings → Personal access tokens → Fine-grained tokens**, then delete `inventories/local/ci-runner.vault` on the Mac and its backup. **Deleting the Secret does not invalidate the PAT.**

To install again later, start from [Deploy or redeploy](#deploy-or-redeploy) with a listener PAT; the listener creates the scale sets it does not find.

Removal also unloads and deletes the AppArmor profile `/etc/apparmor.d/gh-self-runner-runner`, and deletes `/etc/apparmor.d/ci-runner` if an older version left it on the host. Each profile is unloaded first when the kernel has AppArmor and the profile is loaded; on a host without AppArmor the unload is skipped. To remove k3s and the observability stack as well, see [`deploy.md`](deploy.md#remove).

## Command reference

Commands to paste while operating. Prerequisites, expected output and pitfalls are in the sections the "Details" column points to.

| What | Where | Command | Details |
| --- | --- | --- | --- |
| Bundle | Mac | `make deploy-bundle && cat bundle/ci-runner-image bundle/ci-tools-image` | [Deploy or redeploy](#deploy-or-redeploy) |
| Dry run | Mac | `make deploy-runner-check ENV=local` | [Deploy or redeploy](#deploy-or-redeploy) |
| Store a PAT in the encrypted file | Mac | `make ci-pat-store FOR=both` (or `FOR=listener`, `FOR=probe`) | [Rotate the PATs](#rotate-the-pats) |
| Deploy | Mac | `make deploy-runner ENV=local` | [Deploy or redeploy](#deploy-or-redeploy) |
| Get into the host | Mac | `ssh gh-self-runner-arm64@orb` | [Operating the shared runner pool](#operating-the-shared-runner-pool) |
| Listener PAT hash | Host | `sudo k3s kubectl -n ci-runners get deployment ci-listener -o jsonpath='{.spec.template.metadata.annotations.gh-self-runner/pat-sha256}{"\n"}'` | [Rotate the PATs](#rotate-the-pats) |
| Pods and CronJob | Host | `sudo k3s kubectl -n ci-runners get deploy,cronjob,pods` | [Check health](#check-health) |
| Listener events of the last hour | Host | `sudo k3s kubectl -n ci-runners logs deploy/ci-listener --since=1h \| grep -o '"event":"[a-z_]*"' \| sort \| uniq -c` | [Check health](#check-health) |
| Recent listener log | Host | `sudo k3s kubectl -n ci-runners logs deploy/ci-listener --tail=100` | [`troubleshooting.md`](troubleshooting.md#find-your-symptom) |
| Restart the listener | Host | `sudo k3s kubectl -n ci-runners rollout restart deployment/ci-listener` | [`troubleshooting.md`](troubleshooting.md#runner-pod-stuck) |
| Fall back to GitHub-hosted | Mac | `gh variable set CI_SELF_HOSTED --body false -R <owner>/<repo>` | [Fall back to GitHub-hosted](#fall-back-to-github-hosted) |
| Stop the listener granting slots | Host | `sudo k3s kubectl -n ci-runners scale deployment/ci-listener --replicas=0` | [Fall back to GitHub-hosted](#fall-back-to-github-hosted) |
| Remove the pool | Mac | `make remove-runner ENV=local` | [Remove everything](#remove-everything) |
