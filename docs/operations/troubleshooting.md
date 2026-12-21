**English** | [繁體中文](./troubleshooting.zh-TW.md)

# Troubleshooting

For administrators whose deployment stopped, whose result looks wrong, or whose shared pool is misbehaving. Each table row is a symptom, its real cause, and how to confirm and fix it.

The steps these fixes point to are in [`deploy.md`](deploy.md) and [`runner-pool.md`](runner-pool.md). If CI is blocked while you investigate, first move it back to GitHub-hosted runners as in [`runner-pool.md`](runner-pool.md#fall-back-to-github-hosted). If you hit anything in [When to stop](#when-to-stop), stop first.

## Find your symptom

For problems with the shared pool, first look at the listener's log and the Pods on the host (`ssh gh-self-runner-arm64@orb`):

```bash
sudo k3s kubectl -n ci-runners logs deploy/ci-listener --tail=100
sudo k3s kubectl -n ci-runners logs deploy/ci-listener --previous --tail=50
sudo k3s kubectl -n ci-runners get events --sort-by=.lastTimestamp | tail -20
```

The second command shows why the previous listener ended, when it has restarted. Then find your symptom:

| Symptom | Section |
| --- | --- |
| `make deploy-site` stops before touching the host | [Preflight](#preflight) |
| `make deploy-bundle` stops, image import stops, or a Pod shows `ErrImageNeverPull` | [Bundle and import](#bundle-and-import) |
| k3s does not start, refuses to downgrade, or a second deploy still reports changes | [Host and k3s](#host-and-k3s) |
| `deploy-observability` refuses a chart, the CI dashboard shows No data, or `make remove-runner` keeps asking to upgrade Grafana | [Observability](#observability) |
| The listener is in `CrashLoopBackOff`, keeps restarting, or takes no jobs after a restart | [Listener crash-loops](#listener-crash-loops) |
| CI queues longer than usual, one repository keeps queueing, or fewer runners start than expected | [Queueing or wrong concurrency](#queueing-or-wrong-concurrency) |
| A runner Pod is `Pending`, `Terminating` or `ErrImageNeverPull`, or the log has `pod_create_failed` | [Runner Pod stuck](#runner-pod-stuck) |
| A Grafana alert fires, the reconcile reports gaps, or `make deploy-runner` stops deleting the old probe | [Alerts and reconcile](#alerts-and-reconcile) |
| A job fails on the runner but passes on GitHub-hosted | [Job fails on the runner](#job-fails-on-the-runner) |

## Preflight

| Symptom | Cause | How to confirm and fix |
| --- | --- | --- |
| Stops at `Check that the inventory is inventories/<env>/ of this repository` | The inventory file is not directly under `inventories/<env>/` of this clone: `ansible-playbook -i` pointed at a copy elsewhere, or `inventories/<env>` is a symlink to another directory | Run through `make deploy-* ENV=<env>`, which uses `inventories/<env>/hosts.yml`. The message ends with `Valid environments here:` and the environments it found |
| Stops at `Check that the environment name can be a group name` | The directory name does not match `^[a-z][a-z0-9_]*$`, for example it has a hyphen or a capital letter | Rename the directory and its `group_vars/<env>.yml` to a name of lowercase letters, digits and `_` that starts with a letter, and rename the group in `hosts.yml` to match |
| Stops at `Check that the environment has its group_vars file` | `inventories/<env>/group_vars/<env>.yml` is missing: the file in a copied environment still has the old name (such as `server.yml`), or `ansible-playbook -i` named a directory without it. A misspelled `ENV=` stops earlier, in the Makefile | Compare the directory with `Valid environments here:` in the message. For a new environment, follow [Add an environment](deploy.md#add-an-environment) |
| Stops at `Check that the host is in the group named after its environment` | The host in `hosts.yml` sits directly under `all.hosts` or in another group (for example still `server` in a copied environment), so `group_vars/<env>.yml` is not loaded | Move the host under `all.children.<env>.hosts`, as in `hosts.example.yml` |
| `deploy_runner.yml` stops at `Check each repo in the list` | `github_runner_repos` is empty (the default in `group_vars/all/github_runner.yml` is `[]`), or an entry has a bad `name` or `url`. The list is only set in the untracked `inventories/<env>/host_vars/<host>.yml` | Add the served repositories to that file as in [the repository list](../configuration/inventory.md#the-repository-list) |
| Stops at `Check the values every host must set` | `host_arch` is not in `bundle_host_archs`, `image_arch` is not `amd64` or `arm64`, or `lgtm_min_free_gb` is not a number | Look at `group_vars/<env>.yml`, `host_vars` and any value passed with `-e` |
| Stops at `Check that the host has the CPU architecture host_arch says` | The host's real architecture does not match `host_arch`: `group_vars/<env>.yml` is wrong, or you connected to another host | Run `uname -m` on the host (`aarch64` is arm64, `x86_64` is amd64) and compare it with `host_arch` in the message |
| Stops at `Stop when there is not enough free disk space for the observability stack` | The file system of the local-path directory `/var/lib/rancher/k3s/storage` has less than `lgtm_min_free_gb` free (default 25 GB). Nothing has been changed yet | Run `df -h /var/lib/rancher/k3s` on the host. Free up space, or after confirming there is enough, lower `lgtm_min_free_gb` in `group_vars/<env>.yml` (`local` uses 10) |

## Bundle and import

| Symptom | Cause | How to confirm and fix |
| --- | --- | --- |
| `make deploy-bundle` stops at `Check that the tools the bundle needs are installed` | skopeo, docker (with buildx) or helm is missing on the Mac | Run `make doctor` and install what it prints |
| Import stops with "`<bundle_dir>` or the SHA256SUMS in it does not exist, or is writable by group or other" | No bundle was built, someone changed the permissions of `bundle/`, or bundling failed halfway | Make sure nobody else touched `bundle/`, run `chmod -R go-w bundle`, then rerun `make deploy-bundle` |
| Stops with "The digest of `<image>` in containerd is "…", but images.yml pins …" | The image in containerd is not the pinned one. The message says it has already been removed | Rerunning the same playbook imports it again. If it still does not match, the digest in `images.yml` is a multi-platform index; pin the amd64 manifest instead |
| A Pod stays in `ErrImageNeverPull` | The image was not imported (for example a version changed without bundling again), or containerd lacks the `repository@digest` name | Run `sudo k3s crictl images --digests` and check the image is there and its DIGEST is not `<none>`. Rerun `make deploy-bundle` and the matching `make deploy-*` |

## Host and k3s

| Symptom | Cause | How to confirm and fix |
| --- | --- | --- |
| After `deploy-k3s`, k3s does not start, or system Pods stay in `CreateContainerError` with `seccomp is not supported` | The amd64 k3s was installed and runs under Rosetta on an arm64 machine. Usually `make deploy-k3s` ran on its own (no preflight) while the host was not in the `local` group, so `host_arch` stayed at the default `amd64` | Run `file /usr/local/bin/k3s` on the host; x86-64 means this is the cause. Put the host in the `local` group as in `hosts.example.yml`, then run `make deploy-site ENV=local` so preflight checks the architecture first |
| Stops at `Stop when the installed k3s is newer than the target` | The k3s on the host is newer than `k3s_version`: k3s is only upgraded, never downgraded | Check the version in `versions.yml`. To really downgrade, first remove k3s as in [`deploy.md`](deploy.md#remove) |
| `deploy-observability` stops with "k3s is not Ready yet, or … is missing" | `deploy-k3s` has not run, or did not finish | Run `make deploy-k3s ENV=local` first, or `make deploy-site ENV=local` to run everything in order |
| A second `deploy-site` reports `changed` for more than the two PAT Secrets | A task changes something every time, or someone changed the host by hand | Look at which tasks are `changed`. Manifests applied by `kube` go through `kubectl diff` first and are applied only when they differ, so a change there means the object in the cluster really differs from the rendered one |

**Caution: do not `kubectl apply -f` the whole `/var/lib/gh-self-runner/manifests` directory.** Besides the current files it holds stale ones from earlier runs (for example a manifest with only `deleteRules` for alerts, and an old dashboard file). Applying them overwrites or deletes live objects. To apply by hand, apply one current file with `sudo k3s kubectl apply --server-side --force-conflicts --field-manager=gh-self-runner -f <file>`, using the same flags as the role.

A first `deploy-site` or `deploy-observability` after the server-side apply change reports `changed` once per manifest whose objects were still client-side applied; that is the one-time migration, and the next run reports no change.

## Observability

| Symptom | Cause | How to confirm and fix |
| --- | --- | --- |
| Stops with "The existing `<release>` is …, which is newer than the target …; no downgrade" | The chart in the cluster is newer than `lgtm_charts` in `versions.yml` | Check `versions.yml`. There is no downgrade: either set the version back to the newer one, or remove the observability stack as in [`deploy.md`](deploy.md#remove-the-observability-stack) and install again |
| Stops with "Cannot read the version of the existing chart for `<release>`" | The chart name `helm list` reports is not `<name>-<x.y.z>`; it may be a release of the same name installed by someone else | On the host, run `sudo /var/lib/gh-self-runner/bin/helm --kubeconfig /etc/rancher/k3s/k3s.yaml list -n monitoring` and find out who installed it |
| Every panel of the CI dashboard shows No data | The listener and reconcile logs are not reaching Loki: Alloy is not running, or the shared pool is not deployed yet | `sudo k3s kubectl -n monitoring get pods`; in Explore, query Loki for `{namespace="ci-runners"}` |
| `make remove-runner` keeps stopping with "Run make deploy-observability ENV=<env> to upgrade Grafana first", but `make deploy-observability` reports `changed=0` | Someone removed the sidecars from the live Grafana Deployment by hand (for example with `kubectl patch`) without changing the helm release. The role decides whether to upgrade by comparing the release's values, not the live Deployment, so it does not restore them | Re-apply the **current** release revision (a plain `helm rollback grafana` goes back to the previous revision, which may be the old release without sidecars). On the host: `REV=$(sudo /var/lib/gh-self-runner/bin/helm --kubeconfig /etc/rancher/k3s/k3s.yaml status grafana -n monitoring -o json \| python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])') && sudo /var/lib/gh-self-runner/bin/helm --kubeconfig /etc/rancher/k3s/k3s.yaml rollback grafana "$REV" -n monitoring --wait --timeout 15m`. Rolling back to the current revision rewrites the Deployment from that revision's manifest, so the sidecars come back (verified on `local`, 2026-12-19). Then rerun `make remove-runner ENV=<env>` |

## Listener crash-loops

| Symptom | Cause | How to confirm and fix |
| --- | --- | --- |
| After a restart the listener takes no jobs for a minute or two, and the log has `session_conflict_retry` | The previous listener ended without closing its session (OOM kill, node reboot, forced Pod delete), and GitHub rejects a new session on the same scale set for about 75 seconds (409) | Wait. The listener retries from 5 seconds, doubling up to 30 seconds, and `reconciled` usually appears after about 75 seconds. If it is still at `session_conflict_retry` after 5 minutes, fall back as in [`runner-pool.md`](runner-pool.md#fall-back-to-github-hosted) and keep the log |
| `CrashLoopBackOff`, and the `--previous` log has `session_open_giving_up` or ends with `listener: open session for ...` | Opening the session failed with something other than 409: the PAT is invalid, expired or revoked, or lacks Administration write | The error carries GitHub's status code. 401 means the PAT is no longer valid, 403 means missing permissions: replace it with a correct one as in [`runner-pool.md`](runner-pool.md#rotate-the-pats) |
| `CrashLoopBackOff`, and the `--previous` log ends with `listener: get scale set ...` or `listener: create scale set ...` | Finding or creating a scale set failed at startup, most often because the PAT lacks Administration write on one repository (for example one just added). This failure does not print `session_open_giving_up` | Read the scale set name and status code in the error, fix the permissions or repository access as in [`runner-pool.md`](runner-pool.md#permissions-of-the-two-pats), then replace the PAT |
| `CrashLoopBackOff`, and the `--previous` log ends with `listener: token file /run/ci-listener-pat/token is empty`, `listener: read token: ...` or `listener: parse config ...` | The Secret `ci-listener-pat` is empty or not mounted, or the ConfigMap has a key the program does not know | PAT: rerun `make deploy-runner ENV=local` as in [`runner-pool.md`](runner-pool.md#how-the-deploy-gets-the-pats). ConfigMap: make sure `github_runner_listener_settings` has only the keys the spec lists |
| The log keeps showing `poll_failed`, the last one with `fatal: true`, and the listener restarts | The long-poll of one session failed 6 times in a row (GitHub or network trouble, or GitHub dropped the session) | The restart is the fix. If it keeps happening, run `curl -sS -o /dev/null -w '%{http_code}\n' https://api.github.com` on the host to confirm GitHub is reachable, then check [GitHub Status](https://www.githubstatus.com/) |

## Queueing or wrong concurrency

| Symptom | Cause | How to confirm and fix |
| --- | --- | --- |
| Jobs queue longer than usual and the log has `demand_rate_limited` | Fewer than 100 REST requests remain, or GitHub returned 429 or a 403 with a rate limit signal; the listener stops querying until the reset time (at most 1 hour). A fine-grained PAT counts against its creator's 5000 requests per hour, shared with that person's own API calls | On the Mac, with the same account, run `gh api rate_limit --jq .resources.core`; a low `remaining` confirms it, and `reset` is the Unix time it recovers. After a pause of more than 5 minutes, even slots already granted but not yet assigned by GitHub are taken back (`demand_snapshot_expired`). A separate quota needs a GitHub App |
| The log keeps showing `demand_read_failed`, CI keeps queueing, the listener does not stop | The PAT lacks Actions read, or its Repository access does not include that repository (REST returns 403 or 404) | Read the status code in `error` and the `repo`. Fix the permissions or repository as in [`runner-pool.md`](runner-pool.md#permissions-of-the-two-pats), then replace the PAT |
| `capacity_limit` stays at `to` equal to `capacityMin` (default 2, `local` 1) with `usage_ok: false`, and only that many runners start | The listener cannot read node usage: the host changed IP (the NetworkPolicy and `kubeletUrl` still have the old one), the kubelet's port 10250 is unreachable, or the Node object cannot be read (the ClusterRole `ci-listener-node-stats` lacks `get` on nodes) | Compare `kubeletUrl` in `sudo k3s kubectl -n ci-runners get configmap ci-listener-config -o jsonpath='{.data.config\.json}'` with the first address of `hostname -I`. If they differ, rerun `make deploy-runner ENV=local` |
| `capacity_limit` moves between `capacityMin` and higher values with `usage_ok: true` | The node's available memory is below 15% or its CPU usage above 80%, and the listener backs off by design | Not a fault. To change the thresholds, see [`runner-pool.md`](runner-pool.md#change-concurrency) |
| The listener is healthy and `slot_granted` appears, but one repository's jobs keep queueing | That repository's workflow has a wrong `runs-on` (not `<repo>-push` or `<repo>-pr`), or the repository is not in the listener's settings | Look at the queued job's `labels`: `gh api repos/libterty/<repo>/actions/runs/<run id>/jobs --jq '.jobs[] \| {name, status, labels}'`, and compare with `scale_set` in `reconciled` |
| PR jobs wait much longer than push jobs | The listener serves push first by design; a PR jumps the queue only after waiting longer than `maxWait` (15 minutes) | Not a fault. In `slot_granted`, `priority` 0 is push and 1 is PR |
| One repository's jobs keep queueing while the pool has free slots, and the log has `slot_repo_capped` | That repository has used its own cap (`perRepoMax`, default 3, `local` 2), and by design gets no more | Not a fault. The CI dashboard panel "Slots per repo (held and cap)" shows held slots and the cap. To change the cap, see [`runner-pool.md`](runner-pool.md#change-concurrency) |

## Runner Pod stuck

| Symptom | Cause | How to confirm and fix |
| --- | --- | --- |
| A runner Pod stays `Pending`, is deleted after 10 minutes, and the log has `pod_pending_reclaimed` | The Pod was scheduled onto the node but cannot start: usually the `jit-<Pod>` Secret was not created, or the image is missing | Events of `sudo k3s kubectl -n ci-runners describe pod <Pod>` |
| A runner Pod stays `Pending` and is not deleted, with Events `FailedScheduling`, `Insufficient memory` or `Insufficient cpu`; after 30 minutes the log has `pod_unschedulable` and the alert "Runner Pod cannot be scheduled" fires | The node's requests cannot fit it. The listener does not reclaim such a Pod; it waits until there is room and then gets scheduled | An occasional one needs no action. If the same Pod never gets scheduled, or the node clearly has room, read the `FailedScheduling` reason in `describe pod`: if it is not a resource shortage the template is wrong, so stop and investigate. To make it go away now, delete the Pod; the job on GitHub waits for the next runner |
| The log has `pod_retries_exhausted`, and that scale set creates no more Pods | Three Pods of that scale set in a row were Failed or stuck in Pending | First find and fix why the Pods failed, using this table. Then restart the listener to reset the count: `sudo k3s kubectl -n ci-runners rollout restart deployment/ci-listener` |
| The log has `pod_create_failed` with an `error` of `create secret jit-...` plus an admission message (`The listener may only ...`) | The Secret the listener tried to write does not satisfy `ci-listener-secrets` (the name does not start with `jit-`, or the type is not `Opaque`). A normal listener never does this | Stop and investigate: either `ci-scheduler/internal/kube/pod.go` and the admission rule disagree, or something is writing Secrets with the listener's identity |
| The log has `pod_create_failed` with an admission message as `error` (`Pods created by the listener ...` or `The ... of Pods created by the listener ...`) | The Pod the listener tried to create does not satisfy the admission rule. Most common is `The image of Pods created by the listener must be the runner image ...`: after bundling only half was deployed, and the listener's `runnerImage` differs from the image in the admission rule | Rerun `make deploy-runner ENV=local`; both switch to the value in `bundle/ci-runner-image`. Any other message means the template in `pod.go` and the admission rule disagree: stop and investigate |
| The log has `pod_create_failed` with `quota_rejected: true` | The ResourceQuota is full. Normally the hard max plus the listener and the reconcile fit exactly, so a full quota means extra Pods in the namespace (for example runners stuck in Terminating) | `sudo k3s kubectl -n ci-runners describe resourcequota ci-runners` and `get pods`. For Pods stuck in `Terminating`, see the next row |
| A runner Pod is stuck in `Terminating` for a long time and holds a slot | The listener never force-deletes a Terminating Pod; it keeps counting it as held | First confirm that job has finished on GitHub (`gh run view`). Only then run `sudo k3s kubectl -n ci-runners delete pod <Pod> --grace-period=0 --force` on the host |
| A runner Pod is in `ErrImageNeverPull` | The runner image is not in containerd: after bundling, `make deploy-runner` was not run to import it | Check whether `sudo k3s crictl images \| grep gh-self-runner-runner` has the tag in `bundle/ci-runner-image`. Rerun `make deploy-runner ENV=local` |

## Alerts and reconcile

The alert rules and their thresholds are in [CI alerts and dashboard](../spec/observability.md#ci-alerts-and-dashboard). Every threshold is provisional. Grafana sends no notification: you see these only on **Alerting → Alert rules** in the `CI` folder.

| Symptom | Cause | How to confirm and fix |
| --- | --- | --- |
| The alert "Listener is not polling" fires for one or more scale sets | No `poll_ok` from that scale set for 20 minutes. A healthy listener prints one per scale set at least every 5 minutes, also while idle. So the listener is down, crash-looping or scaled to 0, a session cannot open (repeated `session_conflict_retry`, or `session_open_giving_up`), the scale set never logged `reconciled`, or the listener's logs do not reach Loki | On the host, `sudo k3s kubectl -n ci-runners get deploy,pods` and `sudo k3s kubectl -n ci-runners logs deploy/ci-listener --since=30m \| grep -o '"event":"[a-z_]*"' \| sort \| uniq -c`. If the listener is not running or restarts, see [Listener crash-loops](#listener-crash-loops); if it was scaled to 0 on purpose, `make deploy-runner ENV=local` sets it back to 1. If the log does have `poll_ok` for that scale set, the logs are not reaching Loki; see [Observability](#observability). The rule should return to Normal within about 10 minutes of the listener polling again (not verified) |
| The alert "Runner cannot pick up jobs" fires | The listener printed `job_start_overdue`: GitHub assigned a job to that scale set more than 10 minutes ago and no runner started it. The listener prints it again every 10 minutes while the job waits, so the alert stays firing until the job starts, completes or is cancelled. Usual causes: the runner Pod cannot be created or does not start (image, JIT config, admission, quota), or the runner cannot reach GitHub | On the host, `sudo k3s kubectl -n ci-runners logs deploy/ci-listener --since=30m \| grep -E '"event":"(job_start_overdue\|slot_granted\|pod_created\|pod_create_failed\|pod_failed_reclaimed\|pod_pending_reclaimed)"'` and `sudo k3s kubectl -n ci-runners get pods`. Fix the Pod problem as in [Runner Pod stuck](#runner-pod-stuck). While it lasts, move CI back as in [`runner-pool.md`](runner-pool.md#fall-back-to-github-hosted). A listener restart forgets waiting jobs, so the alert can clear without the job having started; check the job on GitHub |
| The alert "Runner Pods keep failing" fires | The listener printed `pod_retries_exhausted`: three runner Pods of that scale set in a row failed or stayed Pending, and the listener creates no more Pods for it until a runner starts a job | Find why the Pods failed as in [Runner Pod stuck](#runner-pod-stuck), fix it, then restart the listener to reset the count: `sudo k3s kubectl -n ci-runners rollout restart deployment/ci-listener` |
| The alert "Listener cannot read the queue" fires for a repository | `demand_read_failed` for three quarters of that repository's queue reads in 20 minutes (60 at the default `demandInterval` of 15s): the listener PAT lacks Actions read on it, or its Repository access does not include it (REST returns 403 or 404). `demand_rate_limited` does not count | Read the status code in `error` of `demand_read_failed`, then fix the permissions as in the `demand_read_failed` row of [Queueing or wrong concurrency](#queueing-or-wrong-concurrency) |
| The alert "Reconcile is not running" fires | No `reconcile_cycle` for 20 minutes (4 runs in a row): the CronJob does not exist (no probe PAT was given at deploy and the playbook printed `[SKIPPED]`), its Pod does not start, its runs hit the 240-second deadline, the program stopped on a configuration error before sending any request, or the logs do not reach Loki | On the host, `sudo k3s kubectl -n ci-runners get cronjob/ci-reconcile`, `sudo k3s kubectl -n ci-runners get jobs,pods -l app.kubernetes.io/component=reconcile` and the log of the latest Job (as in step 5 of [Check health](runner-pool.md#check-health)). Without the CronJob, make sure the encrypted file has the probe PAT (otherwise `make ci-pat-store FOR=probe`), then rerun `make deploy-runner ENV=local`. A Job that failed with `DeadlineExceeded` means a run took longer than 240 seconds, which was never measured: keep the Job's log and open a Bug issue. If the Pods complete and print `reconcile_cycle`, look at Alloy |
| `reconcile_cycle` has `gaps` above 0, or the log has `reconcile_gap` | The GitHub API failed for those repositories, so that window has no queue-time data (it does not mean no queueing). `gaps` equal to `repos` usually means the probe PAT is no longer valid, lacks Actions read, or its Repository access does not cover the served repositories | Read the `repo` of each `reconcile_gap` and the log lines around it. Fix the PAT as in [Permissions of the two PATs](runner-pool.md#permissions-of-the-two-pats) and replace it as in [`runner-pool.md`](runner-pool.md#rotate-the-pats); the reconcile needs no restart, the next run uses the new PAT. A missing window is not filled in later |
| `make deploy-runner` stops at `Delete the old probe CronJob, PAT Secret, service account and network policy` | Deleting the objects of the old probe (`cronjob/ci-probe`, `secret/ci-probe-pat`, `serviceaccount/ci-probe`, `networkpolicy/ci-probe-egress`) failed or took longer than 120 seconds, for example while a probe Job's Pod was still running. The deploy stops on purpose so a CronJob that still dispatches `ci-probe.yml` is not left running | On the host, `sudo k3s kubectl -n ci-runners get cronjob,jobs,pods,secret,serviceaccount,networkpolicy \| grep ci-probe`. Wait for a running probe Pod to finish, then rerun `make deploy-runner ENV=local`. If it keeps failing, keep the output and stop to investigate; do not remove the task to get the deploy through |

## Job fails on the runner

| Symptom | Cause | How to confirm and fix |
| --- | --- | --- |
| A job fails on the runner and passes on GitHub-hosted | The runner image lacks a tool that `ubuntu-latest` preinstalls, or has a different version; runner Pods also have no docker | Look for `command not found` in the log. Add a setup action to the job, or add the tool to the image as in [`../getting-started/onboard-a-repository.md`](../getting-started/onboard-a-repository.md#step-2--tools-missing-from-the-runner-image); jobs that need `docker run` stay on `ubuntu-latest` |
| `sudo apt-get install` fails in a job | The runner has no sudo | Add the tool to the image and give that step `if: vars.CI_SELF_HOSTED != 'true'` |
| A test gets `PermissionError: [Errno 13]` when killing a child process, or a cancelled or timed-out test fails only after the full timeout | On Ubuntu 26.04 the container AppArmor label is stacked (`cri-containerd.apparmor.d//&unconfined`), and containerd's default profile forbids signals between processes in the container | Only on hosts whose kernel has AppArmor: the runner Pod sets no AppArmor profile, so containerd applies its default. The `local` OrbStack machine has no AppArmor and never hits this; on a new host, run the self-test's "can kill its child process" check first, and if it fails, revisit the Pod's AppArmor setting (see [runner Pod isolation](../spec/ci-runner.md#runner-pod-isolation)) |
| shellcheck prints `commitBuffer: invalid argument (invalid character)` and fails | The Pod had no UTF-8 locale, and shellcheck crashed printing non-ASCII messages | Fixed: the runner container sets `LANG` and `LC_ALL` to `C.UTF-8`. If it comes back, check those two variables in the Pod template |
| shellcheck reports warnings on the pool that `ubuntu-latest` did not (for example SC2015) | Different versions | The image uses the official 0.11.0 release. When `ubuntu-latest` upgrades shellcheck, update `images/ci-runner/Dockerfile` to match |
| A job fails from an OOM kill | The job used more than 2Gi. Memory QoS slows it from about 1.9Gi, but past `memory.max` it is still killed | Rerun it. If it happens often, consider raising the per-Pod limit; `pod.go` and `github_runner_pod_resources` must change together, and the quota total still applies |
| A job on the runner cannot resolve DNS | Runner Pods use only `1.1.1.1` and `8.8.8.8`, and the host cannot reach port 53 on either | On the host, run `dig @1.1.1.1 github.com` and `dig @8.8.8.8 github.com`. If both fail, the network blocks outbound DNS |
| A job cannot resolve internal host names or cluster Services | Runners use public DNS and the NetworkPolicy blocks every private range, by design | Nothing to fix. CI jobs must not reach the internal network or services in the cluster |

## When to stop

Stop and do not work around it when:

- Someone wants to skip preflight or its environment checks, or to deploy to a production host without the maintainer's approval.
- `inventories/*/ci-runner.vault`, `hosts.yml` or `host_vars/<host>.yml` shows up as staged in `git status`, or someone wants to `git add -f` the vault file.
- A second `make deploy-site` reports unexpected `changed`, and you cannot tell who changed what.
- Someone wants to remove a namespace finalizer by hand, edit the admission rules by hand, or delete a Secret in the cluster just to get a deploy through.
- k3s does not start and the node stays NotReady, and turning Memory QoS off as in [`deploy.md`](deploy.md#turn-kubelet-memory-qos-on-or-off) does not help.
- Someone wants to make a repository the pool serves public. Remove it from the pool first as in [`../getting-started/onboard-a-repository.md`](../getting-started/onboard-a-repository.md), then change it. The private check only holds at the moment `make deploy-runner` runs; a repository made public afterwards is not stopped.
- The isolation self-test has any `[FAIL]`, and someone wants to keep using the pool or set `CI_SELF_HOSTED` to `true`.
- Someone wants jobs on the runner to use secrets, `write` permissions, docker, or to deploy.
- A PAT was pasted into a chat, issue or anywhere that keeps it. Revoke it on GitHub at once, replace it as in [`runner-pool.md`](runner-pool.md#rotate-the-pats), and ask a repository admin to check **Settings → Actions → Runners** for unknown runners or scale sets.
- GitHub shows a runner whose name is not `<repo>-push-<5 characters>` or `<repo>-pr-<5 characters>`, or a runner that is `online` with no matching Pod on the host.
- `ci-runners` has a Secret other than `ci-listener-pat`, `ci-reconcile-pat` and `jit-<runner Pod>` (`ci-probe-pat` can still be there on a cluster not yet upgraded to v0.4.0; the next deploy deletes it).

After stopping, keep the commands, their full output and `git log --oneline -1`, and open a Bug issue.
