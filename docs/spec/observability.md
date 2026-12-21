**English** | [繁體中文](./observability.zh-TW.md)

# Observability stack

This page covers the observability stack that `deploy_observability.yml` installs through `roles/observability_fs`: Alloy collects Pod logs, Loki stores them and Grafana shows them. It covers how versions converge, when a run stops, where data lives and who can reach it. It also covers how the shared pool's alert rules and dashboard get into Grafana: `roles/github_runner` puts the content into labelled ConfigMaps, and this role only makes sure Grafana picks them up.

The shared pool itself, the JSON events it prints and how queue time is measured are in [`ci-runner.md`](ci-runner.md). k3s, bundling and airgap image import are in [`k3s-host.md`](k3s-host.md). Operating steps are in [`../operations/deploy.md`](../operations/deploy.md) and [`../operations/troubleshooting.md`](../operations/troubleshooting.md), and the reasons behind decisions are in [`../adr/`](../adr/).

## Overview

Three helm releases run in the `monitoring` namespace. Alloy reads every Pod's log on the host and sends it to Loki; Grafana queries Loki and holds the shared pool's dashboard and alert rules. Mimir, Tempo and kube-state-metrics are not installed: the shared pool's alerts and dashboard only query Loki and need no metrics or traces.

## Key terms

| Term | Meaning |
|---|---|
| observability stack | Three helm releases, `loki`, `grafana` and `alloy`, all in namespace `monitoring` (`lgtm_namespace`). They install in the order of `lgtm_releases`: Loki first, so Grafana's datasource and Alloy's sink have something to point at. |
| helm release | One installation that helm records in the cluster. Release records always use helm's default Secret driver. |
| converge | Every run brings each release to the chart version pinned in `versions.yml` and the values this role renders. When they already match, nothing changes. |
| dashboard | The JSON file `roles/github_runner/files/ci-runner-dashboard.json`. `github_runner` puts it into a ConfigMap and Grafana's dashboard sidecar picks it up. There is one dashboard today, uid `ci-runner`. Edits made in the Grafana UI cannot be saved. |
| CI dashboard | The `ci-runner` dashboard. It only queries Loki: queue time of jobs in `ci-runners`, probe success rate and `queue_seconds`, the `job_cancelled_before_start` count, slots per repository, and a list of alerts. The data is the JSON events the listener and the probe print to stdout. Target behavior: the probe panels are replaced by panels on listener and reconcile events, and the data comes from the listener and the reconcile; see [CI alerts and dashboard](#ci-alerts-and-dashboard). `[planned: 2026-12-21-remove-probe-dispatch]` |
| alert rules | The Jinja template `roles/github_runner/templates/ci-runner-alerts.yaml.j2`, which renders to Grafana's file provisioning format. `github_runner` renders it with `github_runner_repos`, puts the result into a ConfigMap and Grafana's alert sidecar picks it up. |
| sidecars | The Grafana chart's two k8s-sidecar containers, one for dashboards and one for alerts. Both are native sidecars and only pick up ConfigMaps in `monitoring` that carry a given label (see [Grafana dashboard and alert sidecars](#grafana-dashboard-and-alert-sidecars)). |

## How it works

### Converging to pinned versions

`deploy_observability.yml` first checks read-only that `deploy_k3s.yml` has run (see [`k3s-host.md`](k3s-host.md#deployment-order)), imports `lgtm_images`, and then runs `observability_fs` with no conditions. The order inside `observability_fs`:

1. Disk check (see [Disk check](#disk-check))
2. Render the manifests and create namespace `monitoring`
3. Create Alloy's positions directory (see [Data location and retention](#data-location-and-retention))
4. Grafana's admin password (see [Grafana admin password](#grafana-admin-password))
5. Copy and verify the three charts
6. **Finish the downgrade check for all three releases**
7. Create the Role Grafana's sidecars use to read ConfigMaps (see [Grafana dashboard and alert sidecars](#grafana-dashboard-and-alert-sidecars))
8. Install the three releases in order
9. Apply the NetworkPolicy of `monitoring`

The downgrade checks all come first, so a run never installs the first two releases and then stops at the third.

| Release | Chart | Version |
|---|---|---|
| `loki` | `grafana/loki` | 7.7.0 |
| `grafana` | `grafana-community/grafana` | 14.7.1 |
| `alloy` | `grafana/alloy` | 1.16.0 |

What all three share:

- The chart is copied from `bundle/charts/` to `/var/lib/gh-self-runner/charts/` and checked again against the sha256 pinned in `versions.yml`. A mismatch stops the run before anything is installed.
- They use this repository's helm (`/var/lib/gh-self-runner/bin/helm`) with `KUBECONFIG` set to `/etc/rancher/k3s/k3s.yaml`.
- Values go to helm over stdin (`--values -`), never in argv.
- `helm upgrade --install --wait --timeout 15m` runs only when the release does not exist, its chart version differs, its status is not `deployed`, or `helm get values` differs from the values of this run. Otherwise nothing runs and no change is reported. `helm upgrade` adds a revision even when nothing changed, which is why the comparison comes first.
- **Upgrade only**: if an existing release's chart is newer than the target, or its version cannot be read, the run stops. Only `x.y.z` is compared; suffixes are ignored. To go down a version, change `versions.yml` first.
- Every image is pinned by tag plus digest with `pullPolicy: Never`. Alloy's image sets only `image.digest`, not a tag: the chart uses `image.tag` as the `app.kubernetes.io/version` label, and `tag@digest` is not a valid label value, so the API server would reject the whole install. The Pod therefore references `repository@sha256:…` and finds the image through the name that airgap import adds.

### Disk check

The first step measures the free space of the filesystem holding `lgtm_local_path_dir` (the local-path directory `/var/lib/rancher/k3s/storage`). It counts the space available to ordinary users, without the root reserve. Below `lgtm_min_free_gb` (default 25) the run stops before anything changes. The value is compared in GiB, although the variable name says GB. When the directory does not exist yet, the nearest existing parent is measured. The decision is in `files/disk_check.py`; it runs under `--check` too, because it writes nothing.

The preflight of `site.yml` runs the same `disk.yml` as root, with the same threshold, before it touches the host. So in a full deployment, a disk that is too small stops the run before k3s is installed.

25 is an estimate: the PVCs add up to 12Gi (Loki 10Gi, Grafana 2Gi), times 1.75 to leave room for containerd's images and the kubelet's eviction threshold, about 21, rounded up to 25. When the real space differs, override it in the inventory: `local` shrinks the PVCs to Loki 4Gi and Grafana 1Gi in `inventories/local/group_vars/local.yml`, and its threshold is 5 times 1.75, about 9, rounded up to 10.

The check exists because the data shares a disk with containerd's images. **When the disk fills up, the kubelet evicts Pods and may garbage-collect images; the images use `imagePullPolicy: Never`, so an image that was removed cannot start again, and nothing recovers on its own.**

### Data location and retention

| Component | Storage | Size (PVC value) | Retention |
|---|---|---|---|
| Loki | SingleBinary, local-path PVC, `object_store: filesystem`, `replication_factor: 1` | 10Gi | 720h |
| Grafana | local-path PVC | 2Gi | |
| Alloy positions | Host directory `lgtm_alloy_storage_dir` (`/var/lib/gh-self-runner-lgtm/alloy`), owned by root, 0700 | | |

- A local-path PVC does not actually limit usage. The sizes above are the basis for allocation and alerts only.
- Loki only limits how long data is kept and has no size cap, so ingestion rate is capped as well (`lgtm_limits.loki` in `group_vars/all/lgtm.yml`: 4MB per second with a 6MB burst, and 3MB per stream with a 15MB burst). The numbers are estimates and were not measured.
- Alloy's positions live in a host directory rather than an emptyDir, so a recreated Pod continues from where it last read. With an emptyDir, Alloy would reread every Pod's log from the start, and Loki would reject the old lines with `entry too far behind`.

### What Alloy collects

Alloy is a DaemonSet that does one thing: it reads the host's `/var/log/pods` (a read-only hostPath), finds Pods with `discovery.kubernetes`, adds three labels, `namespace`, `pod` and `container`, strips containerd's timestamp and stream marker with `stage.cri`, and sends the lines to Loki (`http://loki.monitoring.svc.cluster.local:3100/loki/api/v1/push`). JSON events printed by programs go into Loki unchanged.

- No OTLP and no metric scraping.
- Its ClusterRole only has `get`, `list` and `watch` on Pods. It cannot read Secrets.
- Alloy runs as root (to read log files owned by root) with every other privilege dropped: no capabilities, no privilege escalation, seccomp `RuntimeDefault`, a read-only root filesystem. The only writable path is the positions directory.
- The Pod Security Admission level of `monitoring` is enforce `privileged`, because Alloy mounts hostPaths.

### Grafana admin password

When the Secret `grafana-admin` (in `monitoring`, `lgtm_grafana_secret`) does not exist, Ansible creates it with user `admin` and a random 32-character alphanumeric password. When it exists, it is left alone, so a password the administrator changed is never overwritten. The password only goes to `kubectl` over stdin: it is not in argv, not written to a file on the host, not in helm values, and it never passes through the Mac.

Grafana has no ingress and sets `allow_sign_up: false`; use `kubectl port-forward` to view it. Usage reporting and update checks are turned off in `grafana.ini`.

### Grafana dashboard and alert sidecars

The dashboard and the alert rules are not in Grafana's helm values, and this role does not manage them. `github_runner` puts them into labelled ConfigMaps in the `monitoring` namespace (see [CI alerts and dashboard](#ci-alerts-and-dashboard)), and the Grafana chart's two sidecars load them into Grafana. This role carries no CI content, so changing the dashboard or a rule never triggers a `helm upgrade` of the Grafana release.

| | Dashboard sidecar | Alert sidecar |
|---|---|---|
| Container (named by chart 14.7.1) | `grafana-init-sc-dashboard` | `grafana-init-sc-alerts` |
| ConfigMaps it picks up | In `monitoring`, with `gh-self-runner/grafana-dashboard: "true"` | In `monitoring`, with `gh-self-runner/grafana-alert: "true"` |
| Where it writes | `/tmp/dashboards` (the provider reads from here) | `/etc/grafana/provisioning/alerting` |
| How it notifies Grafana | POST `/api/admin/provisioning/dashboards/reload` | POST `/api/admin/provisioning/alerting/reload` |
| Health port | 8084 | 8081 |

- **Both are native sidecars**: `initDashboards: true` and `initAlerts: true`, plus `restartPolicy: Always` and a `startupProbe` (`/healthz` on the port above). Grafana starts only after both startupProbes pass, so it comes up already carrying the dashboard and the rules. The two sidecars start one after the other, each with 5 minutes of grace (every 2 seconds, 150 times): on `local` the sidecar image runs through Rosetta, its cold start until the health server answers was measured at 1 to over 2 minutes, and the whole Pod took about 5 minutes to become Ready. In init mode the chart no longer renders a regular sidecar container, so each sidecar appears exactly once (`tests/test_lgtm_charts.py` checks there are no duplicate containers).
- **The init-mode alert sidecar of chart 14.7.1 has no reload URL or credentials** (only the regular mode has them). Without them, a rule change, and `deleteRules` during removal, would only take effect after Grafana restarts. So `grafana.yaml.j2` adds `REQ_URL` and `REQ_METHOD` through `sidecar.alerts.env`, and reads the credentials `REQ_USERNAME` and `REQ_PASSWORD` through `envValueFrom` with a `secretKeyRef` to the admin Secret (`lgtm_grafana_secret`); they are not written into values.
- **ConfigMaps only**: `resource: configmap` and `searchNamespace: [monitoring]`. Secrets and other namespaces are not watched.
- **The chart's own RBAC is not used**: the chart's ClusterRole and Role both grant `get`, `list` and `watch` on `configmaps` and `secrets`. This role creates its own Role `grafana-sidecar` (`lgtm_grafana_sidecar_role`, `grafana-sidecar-rbac.yaml.j2`) with only `get`, `list` and `watch` on `configmaps` in `monitoring`. With `rbac.namespaced: true` and `rbac.useExistingRole`, the chart creates only a RoleBinding to it, and no ClusterRole or ClusterRoleBinding. `tests/test_lgtm_charts.py` checks the whole render: no ClusterRole, the only binding points at this Role, and no RBAC object mentions `secrets`. The Role must exist before the release is installed.
- **Provider**: one file provider `gh-self-runner` (the name from the earlier values, so Grafana recognizes it as the same provider on upgrade and leaves no orphaned dashboard), **with no fixed folder**, `allowUiUpdates: false` (saving in the UI or through the API is rejected; change the JSON in the repository instead), `disableDelete: false` (when the ConfigMap is deleted and the file disappears, Grafana deletes the dashboard; removing the shared pool relies on this), and `foldersFromFilesStructure: true`. It rescans about every 30 seconds (the default `updateIntervalSeconds`). The folder a dashboard goes into comes from the ConfigMap annotation `gh-self-runner/grafana-folder` (`lgtm_grafana_folder_annotation`, the chart's `sidecar.dashboards.folderAnnotation`): the sidecar writes the file into a subdirectory with that name and Grafana turns the subdirectory into a folder with the same name. A dashboard without the annotation goes into General. **If the provider had a fixed folder, Grafana would recreate that folder on every rescan** (`storeDashboardsInFolder` in v13.3.2), so after the shared pool is removed the folder would come back after it was deleted (measured on `local` on 2026-12-18). `foldersFromFilesStructure` only creates folders for directories that really hold dashboard files.
- **Resources**: each sidecar gets one copy of `lgtm_resources.grafana_sidecar` (cpu 100m and memory 128Mi, both by default and on `local`, requests equal to limits, so the Grafana Pod stays Guaranteed). Not measured; these are estimates.
- The image `quay.io/kiwigrid/k8s-sidecar:2.14.3` is in `lgtm_images`, also pinned by tag plus digest with `imagePullPolicy: Never`.

There is one datasource: Loki, uid `loki`.

Rules for the dashboard JSON:

| Rule | When broken |
|---|---|
| The JSON's `uid` is `ci-runner` (removal reads `github_runner_dashboard_uid` from this file and looks the dashboard up by it) | Unit tests fail |
| `id: null` and `editable: false` | Unit tests fail |
| Every panel and every query sets `datasource: {"type": ..., "uid": ...}` explicitly, and the uid can only be `loki` | Unit tests fail |
| No `${DS_` string and no `__inputs` anywhere (those are import variables, which provisioning does not substitute) | Unit tests fail |
| Queries use only existing labels, `namespace`, `pod` and `container`, plus the fields of the JSON events | The query finds nothing and the panel shows No data |

Rules for the alert rules:

- The rule file uses Grafana's file provisioning format (`apiVersion: 1`, `groups`) with folder `CI` (the same title the dashboard folder uses; Grafana finds or creates the folder by title). The file only holds rule groups: no contact points and no notification policies.
- The file goes into the ConfigMap as is, without Helm's `tpl`, so it can use Grafana's Go templates (two opening braces).
- Every rule sets `noDataState` and `execErrState` to `Alerting`. A healthy state must make the query return 0 (filled in with `or vector(0)`); otherwise the healthy state is No Data.
- Edits made in the Grafana UI cannot be saved. Loki's ruler is not enabled.

### CI alerts and dashboard

Grafana evaluates the alerts on the shared pool's measurements (see [`ci-runner.md`](ci-runner.md#queue-time-and-availability-probe)). The rules are in `roles/github_runner/templates/ci-runner-alerts.yaml.j2`, and `deploy_runner.yml` renders them and puts them into Grafana:

- The rule group `ci-runner` is in the `CI` folder, evaluated every minute, with `for: 0s`.
- There is no contact point: no email and no Slack. State is only visible on Grafana's alert page and API (`/api/prometheus/grafana/api/v1/alerts`). **If nobody opens the alert page, there are no alerts.**
- The only data source is Loki (the JSON events of `{namespace="ci-runners"}`).
- No Data and query errors both go to Firing. **With No Data set to Normal, a stopped probe or logs that never reach Loki would show every alert as healthy.**
- The event names and fields the queries use are locked by `tests/ci_events.py`; see [`ci-runner.md`](ci-runner.md#stdout-events).
- Events are only read from the container that prints them: probe events are filtered to `container="probe"` and listener events to `container="listener"`. **A runner Pod's stdout is the job's output, so without the container filter a job could print one fake JSON line and fire or silence an alert.** The paused `ci-runner-job-stuck` rule has no container filter yet; its description says to add one before unpausing.
  Target behavior: reconcile events are filtered to `container="reconcile"` and listener events to `container="listener"`; no rule reads `container="probe"`. `[planned: 2026-12-21-remove-probe-dispatch]`

| uid | Title | State | Fires when |
|---|---|---|---|
| `ci-runner-probe-failing` | Runner cannot pick up jobs | Active | Judged per repository: no `probe_sample` with `result` `success` or `covered` in 15 minutes (about 3 probe rounds). A repository with no samples at all also fires, even when the others are healthy: the rule adds a series with value 0 for every repository in `github_runner_repos` instead of relying on No Data |
| `ci-runner-probe-cycle-missing` | Probe is not running | Active | No `probe_cycle` in 20 minutes: the CronJob did not run, the image was not imported, or the logs never reached Loki |
| `ci-runner-job-stuck` | Job may be stuck (not implemented) | Paused | A `job_stuck` within 10 minutes. No code prints this event |
| `ci-runner-pod-unschedulable` | Runner Pod cannot be scheduled | Active | A `pod_unschedulable` within 15 minutes: a runner Pod has been Pending for over 30 minutes because the node cannot fit it. Without events the query returns 0 |
| `ci-runner-queue-slo` | Queue time exceeds SLO | Paused | The 1-hour p95 of `job_queue_time` (by repository, event type and priority) is above the threshold. The threshold will be set after two weeks of data; the current 0 is a placeholder and MUST be changed before unpausing |

> **The repositories that `ci-runner-probe-failing` fills with 0 are generated from `github_runner_repos` at deployment, so adding or removing a served repository needs no edit to the rule.** A repository missing from the zero series would lose its series when it has no samples, so its alert would never fire and nothing would report an error. `tests/test_ci_runner_alerts.py` renders the template for sample repository lists and checks that every repository gets its zero series.

The 15 minutes of "Runner cannot pick up jobs" and the 20 minutes of "Probe is not running" are provisional.

The `ci-runner` dashboard (`roles/github_runner/files/ci-runner-dashboard.json`) only queries Loki. It shows: the p95 and p50 of job queue time (by repository, event type and priority); the p95 and job count over the selected time range; the probe success rate (`success` plus `covered` over all samples; the numerator is filled with all of the same repository's samples times 0, so all failures show 0%, and only a period with no probe samples at all shows no data); the probe's `queue_seconds` (only for `success`); probe failures by result (excluding `success` and `covered`); the `job_cancelled_before_start` count; each repository's slots (`repo_slots` held and cap) and the number of times a repository got no slot because of its cap (`slot_repo_capped`); and a list of alerts.

**Target behavior: health alerts without the probe** `[planned: 2026-12-21-remove-probe-dispatch]`

The rule group keeps its folder, interval, `for: 0s`, `noDataState` and `execErrState` as above. It holds eight rules, five of them health rules built on listener and reconcile events. `[planned: 2026-12-21-remove-probe-dispatch]`

| uid | Title | State | Fires when |
|---|---|---|---|
| `ci-runner-listener-not-polling` | Listener is not polling | Active | Per scale set: fewer than 1 `poll_ok` from `container="listener"` in 20 minutes. `poll_ok` arrives at least every 5 minutes on a healthy listener, also when idle. Covers a listener that crashes or is scaled down, sessions that never open, a scale set that never reconciled, and logs that never reach Loki |
| `ci-runner-pod-retries-exhausted` | Runner Pods keep failing | Active | Per scale set: at least one `pod_retries_exhausted` in 15 minutes, which means 3 runner Pod failures in a row; the listener then creates no Pods for that scale set until a runner starts a job |
| `ci-runner-job-start-overdue` | Runner cannot pick up jobs | Active | Per scale set: at least one `job_start_overdue` in 15 minutes, which means a job assigned 10 minutes earlier that no runner started |
| `ci-runner-demand-read-failing` | Listener cannot read the queue | Active | Per repository: `demand_read_failed` in 20 minutes reaches three quarters of the queue reads in that window, which the template derives from `demandInterval` (15 seconds by default: 80 reads, fires at 60; `30s`: 30; `1m`: 15). That is about 15 minutes of near-continuous failure at any interval. `demandInterval` must be whole seconds or minutes up to `5m`, or the deploy stops before changing anything. `demand_rate_limited` does not count |
| `ci-runner-reconcile-missing` | Reconcile is not running | Active | Fewer than 1 `reconcile_cycle` from `container="reconcile"` in 20 minutes (4 missed runs in a row): the CronJob did not run, its runs hit the deadline, the image was not imported, or the logs never reached Loki |
| `ci-runner-job-stuck` | Job may be stuck (not implemented) | Paused | Unchanged |
| `ci-runner-pod-unschedulable` | Runner Pod cannot be scheduled | Active | Unchanged |
| `ci-runner-queue-slo` | Queue time exceeds SLO | Paused | Unchanged, with its query on `container="reconcile"` |

- Rules 1 and 4 add one zero series per scale set or per repository, generated from `github_runner_repos` at deployment: rule 1 per scale set name (`<scaleSetPrefix><repo name>-push` and `<scaleSetPrefix><repo name>-pr`), rule 4 per `owner/name` taken from each `url`. **A scale set or repository missing from the zero series loses its series when it prints nothing, so its alert never fires and nothing reports an error.** `tests/test_ci_runner_alerts.py` renders the template for a sample list of 2 repositories and expects 4 zero series in rule 1 and 2 in rule 4. Rules 2 and 3 return 0 when healthy, as every rule must. `[planned: 2026-12-21-remove-probe-dispatch]`
- Every threshold in the table is provisional and is revisited after two weeks on the production host. `[planned: 2026-12-21-remove-probe-dispatch]`
- A listener outage of about 10 minutes that recovers by itself (the 9 restarts in two windows of about 10 minutes seen on `local` on 2026-12-20) fires none of rules 1, 3, 4 and 5; rule 2 fires only if a runner Pod failed 3 times in a row during it. A listener scaled to 0 for 25 minutes fires rule 1 for every scale set, and the rule returns to Normal within 10 minutes of the listener polling again. Not verified (see [Verification status](#verification-status)). `[planned: 2026-12-21-remove-probe-dispatch]`
- The listener events `reconciled`, `listener_start`, `session_conflict_retry`, `poll_failed`, `slot_granted`, `reconcile_gap` and `pod_create_failed` raise no alert; they are on the dashboard only. The reasons are in [ADR-0006](../adr/0006-pool-health-without-synthetic-jobs.md). `[planned: 2026-12-21-remove-probe-dispatch]`

Rules and panels that used probe events, and what replaces them: `[planned: 2026-12-21-remove-probe-dispatch]`

| Before | Used | After |
|---|---|---|
| Rule `ci-runner-probe-failing`, "Runner cannot pick up jobs" | `probe_sample` | Removed. Replaced by rules 1, 2 and 3; its title moves to rule 3 |
| Rule `ci-runner-probe-cycle-missing`, "Probe is not running" | `probe_cycle` | Removed. Replaced by rule 5, which is also the reconcile's only liveness signal |
| Panel "Probe success rate" | `probe_sample` | Removed. New panel "Scale sets polling": `poll_ok` count per scale set |
| Panel "Probe queue_seconds" | `probe_sample` | Removed with no replacement: it measured dispatch to start of a synthetic job; real-job queue time is in the queue-time panels |
| Panel "Probe failures (by result)" | `probe_sample` | Removed. New panel "Pool faults": counts per scale set of `job_start_overdue`, `pod_retries_exhausted`, `pod_create_failed`, `pod_failed_reclaimed` and `pod_pending_reclaimed` |
| Panel "How to read this" | Text naming `probe_sample` | Rewritten without the probe |
| The three queue-time panels, the two `job_cancelled_before_start` panels and rule `ci-runner-queue-slo` | `job_queue_time`, `job_cancelled_before_start` with `container="probe"` | Same queries with `container="reconcile"`. Older data under `container="probe"` is not shown; Loki keeps it for 720 hours |
| (none) | | New panel "Listener restarts and reconcile gaps": `listener_start` count, and `reconcile_gap` count per repository |

- The two old uids are listed under `deleteRules` in the rule file, so the deploy deletes them from Grafana; **Grafana does not delete a provisioned rule just because it left the file**, and a rule named after the probe would otherwise stay forever. Deleting an absent rule does not fail. `[planned: 2026-12-21-remove-probe-dispatch]`
- No dashboard query references a `probe_*` event. `[planned: 2026-12-21-remove-probe-dispatch]`

**Accepted trade-off: without a synthetic job there is no end-to-end signal for a served repository with no real jobs.** `[planned: 2026-12-21-remove-probe-dispatch]`

| Situation | With the probe | After this change |
|---|---|---|
| The pool breaks while every repository is idle | "Runner cannot pick up jobs" fired within 15 to 20 minutes | No alert until a real job queues; the first real job after the break waits, and rules 2 or 3 fire 10 to 25 minutes after it is assigned |
| The listener is down or cannot keep a session | The probe timed out; alert in 15 to 20 minutes | "Listener is not polling" fires within 20 minutes, also when idle |
| The listener PAT loses Actions read on one repository | Nothing alerted (the probe used its own PAT) | "Listener cannot read the queue" fires within 20 minutes |
| A GitHub-side assignment problem for one repository while idle | The probe timed out | Not detected until a real job queues |

### Deploying and removing CI content

The lifecycle of the dashboard and the alert rules belongs to `roles/github_runner`, and they are deployed and removed together with the shared pool (`deploy_runner.yml`). Why the work is split this way is in [ADR-0005](../adr/0005-grafana-sidecars-owned-by-the-runner-role.md).

**Deploy (`github_runner_state: present`)**

1. Before changing anything, check read-only that the Grafana Deployment in `monitoring` (`github_runner_grafana_deployment`) has both `grafana-init-sc-dashboard` and `grafana-init-sc-alerts` as init containers. If not, stop and ask to run `make deploy-observability ENV=<env>` first: a Grafana without the sidecars never loads the ConfigMaps, so there would be no dashboard and no alerts, and no error either. Under `--check` it only warns.
2. After the whole shared pool is deployed, apply two ConfigMaps (`ci-grafana.yaml.j2`) through `kube`'s `apply.yml`: `grafana-dashboard-ci-runner` (data key `ci-runner.json`, label `gh-self-runner/grafana-dashboard: "true"`, annotation `gh-self-runner/grafana-folder: CI`) and `grafana-alert-ci-runner` (data key `ci-runner.yaml`, label `gh-self-runner/grafana-alert: "true"`). Both carry `gh-self-runner/managed-by`. Unchanged content is left alone.

**Upgrading an existing installation**: run observability first (after `helm upgrade` the values no longer carry `dashboardsConfigMaps` or `alerting`). The sidecar adopts the dashboard ConfigMap with the same name and label, so no second copy appears. Rules created by the old values stay in Grafana's database; the rules that `deploy_runner.yml` applies afterwards use the same uids and update them in place, without duplicates.

**Remove (`github_runner_state: absent`)**: this runs only after every object of the shared pool is deleted, so a Grafana problem never blocks removing the pool. Every step can be rerun. The order is "delete the rules, confirm, and only then delete the ConfigMaps":

1. Ask Grafana, from inside the alert sidecar, whether the five rules still exist (read-only, also under `--check`). If they are all gone (for example on a rerun), skip steps 2 and 3, so the deleteRules-only ConfigMap is not created and deleted again and a second run reports `changed=0`.
2. Replace the alert ConfigMap with one that only has `deleteRules` (`apiVersion: 1`, the five uids, `orgId: 1`). Name, label and data key stay the same, so the sidecar replaces the same file and reloads, and Grafana deletes the rules. **Grafana does not delete provisioned rules when the file disappears; only `deleteRules` does.** Deleting a rule that does not exist does not fail. The uids are read from the rule file, not written a second time.

Target behavior: removal reads the uids from the rule groups and from the top-level `deleteRules` of the rule file, so steps 1 to 3 cover the eight rules and the two old probe uids; the old uids are already gone after a deploy and count as deleted. `[planned: 2026-12-21-remove-probe-dispatch]`
3. Call Grafana's API from inside the alert sidecar and confirm `GET /api/v1/provisioning/alert-rules/<uid>` returns 404 for every rule. While any rule remains, retry every 5 seconds, up to 24 times (2 minutes), then fail.
4. Only after that, delete the alert ConfigMap, then the dashboard ConfigMap. A ConfigMap that is already gone does not count as a change.
5. Wait for the provider to delete the dashboard (`GET /api/dashboards/uid/ci-runner` returns 404; every 5 seconds, up to 12 times).
6. Find the folder by its title `CI` (`github_runner_grafana_folder`) and **delete it only if it is empty** (dashboards, subfolders, alert rules and library panels all count). A folder that cannot be found counts as done. If any listing query fails (404, wrong format), stop with an error instead of treating it as "there are none". If the folder still holds something someone else put there, keep it and only print a `[WARNING]`, which is not an error.

Why the API is called from the sidecar container: the `monitoring` NetworkPolicy only accepts connections from the same namespace, the Grafana image is distroless (no shell, no curl), and the k8s-sidecar image has Python. `kubectl exec --stdin` runs `python3 -` in the alert sidecar and sends `roles/github_runner/files/grafana_api.py` over stdin. The credentials are the container's own environment variables and never pass through Ansible, so no task output ever contains the password.

Special cases:

- The `monitoring` namespace or the Grafana Deployment does not exist: print a `[WARNING]`; there is nothing in Grafana to clean up. The two ConfigMaps are still deleted if they remain (`--ignore-not-found`); otherwise a later observability install would load them into Grafana again.
- The Deployment exists but lacks the two sidecars (an old release, with the CI content still in Grafana's database): stop and ask to run `make deploy-observability ENV=<env>` and then `make remove-runner ENV=<env>` again. The shared pool is already deleted at that point.
- `--check` when the cluster cannot be read: the whole part is skipped with a warning. `--check` when the cluster can be read: `command` tasks do not run, so nothing is deleted. Only the read-only rule check in step 1 runs inside the container.

### Who can reach monitoring

The NetworkPolicy `same-namespace-only` makes every Pod in `monitoring` accept connections only from the same namespace.

The shared pool's listener and probe never connect to `monitoring`: they only print JSON events to stdout, and Alloy collects the Pod logs and sends them to Loki. So `monitoring` has no rule that allows `ci-runners`. The runner Pods' egress rules also block the whole cluster range, so they cannot reach Loki (see [`ci-runner.md`](ci-runner.md#runner-pod-network)). Target behavior: the same holds for the reconcile, which replaces the probe. `[planned: 2026-12-21-remove-probe-dispatch]`

`kubectl port-forward` does not go through NetworkPolicy. Grafana has a single account, admin, which sees the logs of every namespace. Before adding more accounts, review the permissions again.

## Contracts

### Versions and hashes

| Value | File |
|---|---|
| Repository, name, version and sha256 of the three charts | `lgtm_charts` in `group_vars/all/versions.yml` |
| Image tags and digests | `lgtm_images` in `group_vars/all/images.yml` |
| Retention, sizes, resources, ingestion limits, disk threshold, positions directory | `group_vars/all/lgtm.yml` |
| Sidecar image | `lgtm_images` in `group_vars/all/images.yml` (`k8s-sidecar`) |
| Sidecar labels, folder annotation, Role name and resources | `group_vars/all/lgtm.yml` (`lgtm_grafana_*`, `lgtm_resources.grafana_sidecar`) |
| Dashboard JSON | `roles/github_runner/files/ci-runner-dashboard.json` |
| Alert rules | `roles/github_runner/templates/ci-runner-alerts.yaml.j2` |
| ConfigMap and Grafana container names, wait counts during removal | `group_vars/all/github_runner.yml` (`github_runner_grafana_*`) |

> **When you change a chart version or the values, check `lgtm_images` again: the image list is what the chart renders with these values, and if the chart switches images while the list stays the same, bundling reports no error and the Pod stays in `ErrImageNeverPull`.** `tests/test_lgtm_charts.py` renders the charts and compares (it needs helm and internet access; without helm it is skipped locally, and CI must have helm).

### Hard-coded names

The values below are hard-coded in several places that do not read each other. When you change one, change every place that uses it; otherwise mounts or queries break silently:

| Purpose | Value | Written by, read by |
|---|---|---|
| Loki address | `http://loki.monitoring.svc.cluster.local:3100` | Sent to by `alloy.yaml.j2`; read by the datasource in `grafana.yaml.j2` |
| Datasource uid | `loki` | `grafana.yaml.j2`; every dashboard query; the alert rules |
| Dashboard ConfigMap | `grafana-dashboard-ci-runner` in `monitoring`, data key `ci-runner.json`, labels `gh-self-runner/grafana-dashboard: "true"` and `gh-self-runner/managed-by: gh-self-runner` | Created and deleted by `github_runner`; read by Grafana's dashboard sidecar (`sidecar.dashboards.label` in `grafana.yaml.j2`) |
| Alert ConfigMap | `grafana-alert-ci-runner` in `monitoring`, data key `ci-runner.yaml`, labels `gh-self-runner/grafana-alert: "true"` and `gh-self-runner/managed-by: gh-self-runner`. During removal its content is replaced with `deleteRules` only, and the name, label and data key must stay the same | Created, replaced and deleted by `github_runner`; read by Grafana's alert sidecar |
| Grafana provider | One file provider `gh-self-runner`, no fixed folder, `foldersFromFilesStructure: true`, `allowUiUpdates: false`, `disableDelete: false`; the folder comes from the ConfigMap annotation `gh-self-runner/grafana-folder` | `grafana.yaml.j2` |
| CI folder title | `CI` | `github_runner_grafana_folder`: the dashboard ConfigMap's annotation; `folder` in the alert rule file; `github_runner` deletes the folder by this title during removal |
| Grafana Deployment and sidecar names | `grafana`, `grafana-init-sc-dashboard`, `grafana-init-sc-alerts` | Named by chart 14.7.1; `github_runner` checks them before applying and runs `kubectl exec` into them during removal; `tests/test_lgtm_charts.py` compares them with the render |
| Sidecar Role | `grafana-sidecar` (`lgtm_grafana_sidecar_role`), only `get`, `list` and `watch` on `configmaps` | Created by `observability_fs`; referenced by the chart's RoleBinding (`rbac.useExistingRole`) |
| Log labels | `namespace`, `pod`, `container` | Added by `alloy.yaml.j2`; queried by the alert rules and the dashboard |
| Event names and fields | See [`ci-runner.md`](ci-runner.md#stdout-events) | Printed by the listener and the probe; queried by the alert rules and the dashboard; locked by `tests/ci_events.py`. Target behavior: printed by the listener and the reconcile. `[planned: 2026-12-21-remove-probe-dispatch]` |

## Limitations

### What dry-run can verify

Under `--check` when the cluster cannot be read (see [`k3s-host.md`](k3s-host.md#what-dry-run-can-verify)), `observability_fs` prints `[WARNING] --check: …` and skips:

| Not verified |
|---|
| The current state of the three releases. They are treated as not installed, so the downgrade check is not really exercised |
| Whether Grafana's admin Secret exists |
| The sidecar Role's and the NetworkPolicy's differences from the cluster |

The disk check runs under `--check` too, because it writes nothing.

When the cluster can be read, `helm upgrade --install` is still a command task that `--check` skips. Instead, for each release that would be installed or upgraded, the dry-run prints `--check: helm release <name> will install` (or `will upgrade`) and counts it as changed. It prints only the release name, not the values. The upgrade itself, and whether the new values work, only show up in a real run.

## Verification status

- **Locked by tests**: the dashboard JSON's format, uid and datasource, and Grafana's provider settings (`tests/test_grafana_dashboards.py`); what the Grafana, Loki and Alloy values render to under the three charts, including the two native sidecars without duplicate containers, the startupProbe ports, picking up only labelled ConfigMaps, reload credentials on the alert sidecar, no CI content in values, **no `secrets` permission for Grafana's ServiceAccount anywhere in the render**, Alloy's ClusterRole and read-only mounts, and `alloy validate` on the config syntax (`tests/test_lgtm_charts.py`, which needs helm, docker and internet access); the alert rules' queries, container filters and repository list (`tests/test_ci_runner_alerts.py`); the ConfigMap templates, the order and conditions of removal, and `grafana_api.py` against a fake local Grafana (`tests/test_ci_grafana.py`); the observability stack being Guaranteed (`tests/test_guaranteed_qos.py`); the disk check's decision (`tests/test_observability_fs.py`); a dry-run finishing without a cluster (`tests/test_check_mode.py`).
- **Verified on `local` (2026-12-18)**: the three releases deployed; both native sidecars synced before Grafana started (on a cold start the alert sidecar took 1 to over 2 minutes and the whole Pod about 5 minutes to become Ready, which is why the startupProbe allows 5 minutes); the Role from `rbac.useExistingRole` is enough for the sidecars to read ConfigMaps, Grafana's ServiceAccount cannot read Secrets in `ci-runners`, `monitoring`, `kube-system` or `default`, and the chart's old ClusterRole is gone; when upgrading from the old version the sidecar adopted the existing dashboard ConfigMap and there was a single dashboard; the five alert rules loaded with health `ok`, and the two that were firing resolved on their own once the probe recovered; Alloy received the events from `ci-runners` and the dashboard had data; `make remove-runner` ran `grafana_api.py` inside the native sidecar, `deleteRules` removed the five rules (404 for each), and the dashboard disappeared after its ConfigMap was deleted. The folder could be deleted through the API, but at that time the provider had a fixed folder and recreated it within 30 seconds, so the folder now comes from the annotation. After that change and a redeploy: a single dashboard in the `CI` folder, in the same folder as the five alert rules; after removal the folder, dashboard and rules were all 0, and 40 seconds later (longer than the provider's rescan interval) nothing had come back; a second `make remove-runner` reported `changed=0`. The full `make deploy-site ENV=local` and its second run are recorded in [`k3s-host.md`](k3s-host.md#verification-status).
- **Verified on `local` (2026-12-19)**: removal when Grafana does not exist or is still the old version without sidecars. With Grafana uninstalled (`helm uninstall grafana`), `make remove-runner ENV=local` printed the warning that there is no Grafana to clean, deleted the shared pool and the two leftover ConfigMaps, and finished with `failed=0`; a second run reported `changed=0`. The old version was simulated with `helm upgrade --reuse-values --set sidecar.alerts.enabled=false --set sidecar.dashboards.enabled=false`: `make remove-runner` stopped with "Run make deploy-observability ENV=<env> to upgrade Grafana first, then rerun make remove-runner"; `make deploy-observability` upgraded the release (`changed=1`) and both sidecars came back; `make remove-runner` then passed with `changed=0`, and a second run was `changed=0` again. Sidecars removed from the live Deployment by hand, without changing the release, are a different case: `make deploy-observability` decides whether to upgrade by comparing the release's values, not the live Deployment, so it reports `changed=0` and does not restore them, and `make remove-runner` keeps stopping (fix in [`troubleshooting.md`](../operations/troubleshooting.md#observability)).
- **Not yet verified**: `changed=0` on a redeploy after the folder annotation change; positions continuing from the last position after a Pod is recreated; `lgtm_resources` was measured while Alloy still collected metrics and traces, and usage with logs only needs to be measured again (`local` already cut Loki and Alloy to 512Mi); the sidecars' 100m and 128Mi and the wait counts are estimates; `lgtm_limits` and `lgtm_min_free_gb` have no measurement behind them.
- **Not yet verified (target behavior)**: on `local` after the upgrade, Grafana's API returning no rule with uid `ci-runner-probe-failing` or `ci-runner-probe-cycle-missing`; every new rule with health `ok` and the five health rules Normal after 30 minutes with no real jobs; "Listener is not polling" firing for both scale sets of the validation repository with the listener scaled to 0 for 25 minutes and returning to Normal within 10 minutes of scaling back to 1, and not firing for a 10-minute scale-down; the dashboard's queries returning no error, including the three new panels. `[planned: 2026-12-21-remove-probe-dispatch]`
