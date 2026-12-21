---
status: "confirmed"
---

# PRD: Remove the probe's workflow dispatch; take pool health from the pool side only

## 1. Background and goals
- Pain: the CronJob `ci-probe` dispatches `ci-probe.yml` with `workflow_dispatch` in every served repository every 5 minutes (`ci-scheduler/internal/probe/probe.go`). The skip window (`covered`) and the deletion of successful probe runs reduce the noise, but an idle repository still gets a run it did not trigger every 5 minutes, and failed probe runs stay in its Actions history.
- Pain: every served repository must carry a copy of `ci-probe.yml` (`examples/consumer-workflows/ci-probe.yml`), merged to its default branch before onboarding.
- Pain: the probe PAT has Actions write on every served repository. The only thing that limits it to probe runs is the probe program (`docs/spec/ci-runner.md#separated-permissions`).
- Why now: owners of served repositories will not accept a scheduled job that creates runs in their repositories. A less frequent or idle-only probe does not change that. Issue #66.
- Goal: no component of the pool creates, cancels, re-runs or deletes a workflow run in a served repository, and no PAT the pool needs has Actions write.
- Goal: the reconcile of real jobs' queue time (`job_queue_time`, `job_cancelled_before_start`, `reconcile_gap`) keeps its 5-minute period, its fields and its clock-aligned windows. The queue-time panels and the rule `ci-runner-queue-slo` keep returning data.
- Goal: each of the two alerts built on probe events is replaced by alerts built on listener and reconcile events, or removed with the reason in the spec.

**Accepted trade-off**: without a synthetic job there is no end-to-end signal for a served repository with no real jobs. A pool that can still poll GitHub but cannot run a job (broken runner image, JIT failure, runner cannot reach GitHub) is noticed only when the next real job queues. Operational impact:

| Situation | Today (probe) | After this change |
|---|---|---|
| Pool breaks while every repository is idle | "Runner cannot pick up jobs" fires within 15 to 20 minutes | No alert until a real job queues; the first real job after the break waits, and an alert fires 10 to 25 minutes after it is assigned (rules 2 and 3 in the health-alerts table under Requirements) |
| Listener down or cannot keep a session | Probe times out, alert in 15 to 20 minutes | "Listener is not polling" fires within 20 minutes, also when idle |
| Listener PAT loses Actions read on one repository | Probe keeps passing (it uses its own PAT); nothing alerts today | "Listener cannot read the queue" fires within 20 minutes |
| GitHub-side assignment problem for one repository while idle | Probe times out | Not detected until a real job queues |

Note: the probe also stops spending runner time and API calls on idle repositories, and the known gap where a probe round longer than 5 minutes made `concurrencyPolicy: Forbid` skip a reconcile window (`docs/spec/ci-runner.md#queue-time-and-availability-probe`) goes away, because the reconcile no longer waits behind probe rounds.

## 2. Non-goals
- Not doing: any synthetic job in a served repository, at any frequency, including idle-only variants.
- Not doing: an operator-owned canary repository served by the pool (option F of the 2026-12-18 research). It is still a synthetic job on the pool and is excluded with the rest.
- Not doing: issuing a JIT runner config without a job as a canary (option E of the same research). The runner shows up as offline in the served repository's runner list.
- Not doing: renaming the credential. The vault key `probe`, the variable `CI_PROBE_PAT`, the Ansible variable `github_runner_probe_pat` and `make ci-pat-store FOR=probe` stay as they are, and `scripts/secrets_vault.py` keeps its key handling.
- Not doing: a feature switch. The removal takes effect on deploy, because it removes a write-capable path rather than adding a behavior someone may want to keep off.
- Not doing: changes to how the listener assigns slots, the per-repository cap or the queue order.
- Not doing: implementing `job_stuck`. The rule `ci-runner-job-stuck` stays paused.
- Not doing: unpausing `ci-runner-queue-slo` or setting its threshold. It stays paused; only its query has to keep working.
- Not doing: contact points or notification policies. Alert state stays visible only on Grafana's alert page and API, as today.
- Not doing: detecting jobs whose `runs-on` names no scale set (typos). The probe did not catch them either.
- Not doing: reading GitHub's status page to label GitHub-wide outages.

## 3. Requirements

### Decisions taken

| # | Decision | Reason |
|---|---|---|
| D1 | The CronJob stays a CronJob, becomes read-only and is renamed: CronJob, ServiceAccount and container `ci-reconcile` / `reconcile`, binary `/reconcile`, Secret `ci-reconcile-pat`, NetworkPolicy `ci-reconcile-egress`, resource variable `github_runner_reconcile_resources`. Queue-time queries move to `container="reconcile"` | Stateless runs keep the clock-aligned windows exactly as today; folding into the listener would lose windows on every listener restart and run the reconcile with the Administration-write PAT |
| D2 | The reconcile keeps using the probe PAT, narrowed to a fine-grained PAT with only Actions: Read-only and Metadata: Read-only. It calls only `GET /repos/{owner}/{repo}/actions/runs` and `GET /repos/{owner}/{repo}/actions/runs/{id}/jobs` (`internal/ghrest`) | With it, no PAT the pool needs has Actions write, so creating runs is blocked by GitHub's permissions, not only by our code |
| D3 | The credential keeps its probe name: vault key `probe`, `CI_PROBE_PAT`, `make ci-pat-store FOR=probe`, Ansible variable `github_runner_probe_pat`. **The reconcile job reads the PAT stored under the `probe` key**; the deploy copies that value into the Secret `ci-reconcile-pat` | No migration of vault files or tooling; only the PAT's permissions change |
| D4 | Five health rules with provisional thresholds (table below), three of them on new events: `poll_ok`, `job_start_overdue`, `reconcile_cycle` | A restart-count threshold cannot tell the self-healing 2026-12-20 outage from a crash loop, and an idle healthy listener prints nothing periodically |
| D5 | "Assigned but no runner took it" is detected by the new listener event `job_start_overdue`; `assignment_reclaimed` and a `queue_progress` stall detector are not built | Small change per scale set, no LogQL join; what `JobCompleted` carries for a re-queued assignment is not verified |
| D6 | New rules get new uids; `ci-runner-probe-failing` and `ci-runner-probe-cycle-missing` go under `deleteRules` | Grafana does not delete provisioned rules when they leave the file, and a uid naming the probe would stay forever otherwise |
| D7 | Docs say served repositories may delete `ci-probe.yml` at any time after the upgrade; deleting it is not required | Nothing reads or dispatches it after the upgrade |
| D8 | The reconcile program's environment: `GITHUB_TOKEN_FILE`, `RECONCILE_REPOS` (comma-separated plain `owner/repo`; an entry with `@ref` is rejected as a configuration error), `RECONCILE_SCALE_SET_PREFIX` (same value as the listener's `scaleSetPrefix`), `RECONCILE_PERIOD` and `RECONCILE_LOOKBACK`. The CronJob template sets `RECONCILE_PERIOD=5m` and `RECONCILE_LOOKBACK=6h` explicitly. `PROBE_DEFAULT_REF`, `PROBE_TIMEOUT`, `PROBE_SKIP_WINDOW` and `PROBE_POLL_INTERVAL` are dropped. The credential names in D3 are not renamed | A read-only reconcile needs no branch, so an `@ref` can only be a leftover from the probe's format; the template states the two values the alert thresholds and the window alignment depend on instead of relying on program defaults |
| D9 | No feature switch. The release notes list the change as "Feature (no switch: removes a write-capable path)" | A switch would keep the write-capable dispatch path deployable, which is what this change removes |
| Version | Released as v0.4.0, marked Breaking | Below 1.0 the project marks breaking changes in a minor release, as v0.3.0 did |

### Behavior

Event names marked **new** are not emitted by any code today.

| Given | When | Then | Fallback |
| :--- | :--- | :--- | :--- |
| The pool is deployed after this change | Any component runs | No request is sent to `POST .../actions/workflows/{id}/dispatches`, `POST .../actions/runs/{id}/cancel`, `POST .../actions/runs/{id}/force-cancel`, `POST .../actions/runs/{id}/rerun`, `POST .../actions/runs/{id}/rerun-failed-jobs`, `POST .../actions/jobs/{id}/rerun` or `DELETE .../actions/runs/{id}` | None |
| The Go source of `ci-scheduler/` (non-test files) | `make go-check` | A test fails if any non-test file contains the path fragments `/dispatches`, `/cancel`, `/force-cancel`, `/rerun`, or calls `http.MethodPost`, `http.MethodPut`, `http.MethodPatch` or `http.MethodDelete` in `internal/ghrest` | None |
| The reconcile program runs against a test HTTP server | Any request that is not `GET` | The test server fails the test | None |
| The CronJob `ci-reconcile` | It runs on `*/5 * * * *` with `RECONCILE_PERIOD` 5m and `RECONCILE_LOOKBACK` 6h, both set explicitly in the template | It lists runs and jobs exactly as today and prints `job_queue_time`, `job_cancelled_before_start` and `reconcile_gap` with the fields in `tests/ci_events.py`, for the window `[floor(start, 5m) - 5m, floor(start, 5m))` | A failed API call for a repository prints `reconcile_gap` for it, as today |
| A reconcile run finishes, with or without gaps | End of the run | It prints one **new** `reconcile_cycle` with `repos` (repositories reconciled) and `gaps` (repositories that printed `reconcile_gap`) | A run killed before the end prints none; the rule "Reconcile is not running" covers it |
| The reconcile Job | Its spec | `concurrencyPolicy: Forbid`, `backoffLimit: 0`, `activeDeadlineSeconds: 240`, so a run ends before the next schedule and no window is skipped by `Forbid` | Hitting the deadline fails that Job without `reconcile_cycle`; the next run covers its own window only, and the missed window shows as a missing `reconcile_cycle` |
| Reconcile runs that list `ci-probe.yml` runs | Reconciling | They are reconciled like any other run (the probe-run exclusion is removed from `internal/queuetime`) | None |
| `scripts/ci_benchmark.py` reads history that contains old probe runs | Running it | It still leaves `ci-probe.yml` runs out and counts them, as today | None |
| A probe PAT is given (vault key `probe`, else `CI_PROBE_PAT`, else the prompt, in that order as today) | `make deploy-runner` | The deploy writes it into the Secret `ci-reconcile-pat` and applies the CronJob `ci-reconcile`, which mounts only that Secret | None |
| A cluster deployed before this change, with `cronjob/ci-probe`, `secret/ci-probe-pat`, `serviceaccount/ci-probe` and `networkpolicy/ci-probe-egress` in `ci-runners` | `make deploy-runner`, with or without a probe PAT | The deploy deletes those four objects (absent objects are not an error), before it applies the reconcile objects | A failed delete fails the task and stops the deploy, so a dispatching CronJob is never left running silently |
| No probe PAT (vault key, `CI_PROBE_PAT` and prompt all empty) | `make deploy-runner` | As today, the listener is deployed and the reconcile part prints one `[SKIPPED]` line; any existing `ci-reconcile` objects are left as they are. The old probe objects are still deleted | "Reconcile is not running" fires, so missing queue-time data is visible |
| The PAT stored under `probe` | Created or edited on GitHub | It is fine-grained, covers only the served repositories, and has Actions: Read-only and Metadata: Read-only, nothing else | A PAT without Actions read makes every repository print `reconcile_gap`, and `reconcile_cycle` reports `gaps` equal to `repos`. A PAT that still has Actions write keeps working: nothing in the deploy detects excess permissions (see Risks) |
| The listener has an open session for a scale set | Each `GetMessage` that returns without error, including an empty long-poll | It prints the **new** `poll_ok` (`scale_set`, `assigned`, `running`) on the first success after start, then at most once per 5 minutes per scale set | A listener that cannot poll prints none; rule 1 fires |
| GitHub assigns a job to a scale set (a `JobAssigned` message with a `request_id`) | No `JobStarted` and no `JobCompleted` for that `request_id` arrives within 10 minutes | The listener prints the **new** `job_start_overdue` (`scale_set`, `request_id`, `waited_seconds`), and again every 10 minutes while the job still waits, so rule 3 stays firing until the job starts or completes | A listener restart forgets pending assignments; no event is printed for them (a possible miss, never a false alarm) |
| A `JobCompleted` arrives for a `request_id` that was assigned and never started | Handling the message | The listener prints `job_completed` as today; no new event | None |
| The alert provisioning file after this change | `make deploy-runner` | It has no rule with uid `ci-runner-probe-failing` or `ci-runner-probe-cycle-missing`, and lists both uids under `deleteRules`; `grafana_remove.yml` also deletes them | Deleting an absent rule does not fail, as today |
| Health alerts, evaluated every 1 minute, `noDataState` and `execErrState` Alerting | The conditions in the health-alerts table hold | The rule fires per the series named in the table | Per-series rules add one zero series per scale set or repository, generated from `github_runner_repos`, as `ci-runner-probe-failing` does today |
| The listener restarted 9 times in two windows of about 10 minutes each, then recovered (seen on `local` on 2026-12-20, DNS timeouts to 1.1.1.1 and 8.8.8.8) | Same pattern replayed | None of rules 1, 3, 4 and 5 fires; rule 2 fires only if a runner Pod failed 3 times in a row during the outage | None |
| A listener scaled to 0 replicas for 25 minutes | Alert evaluation | Rule 1 fires for every scale set; it returns to Normal within 10 minutes of the listener polling again | None |
| The CI dashboard after this change | Opening it | The panels "Probe success rate", "Probe queue_seconds" and "Probe failures (by result)" are gone, the panels in the dashboard table below exist, and no query references a `probe_*` event | None |
| A served repository keeps `.github/workflows/ci-probe.yml` | After the upgrade | Nothing dispatches it, and the pool does not read it | None |

### Health alerts

All thresholds are provisional, written into `docs/spec/observability.md` as such, and revisited after two weeks on the production host.

| # | uid and title | Query, per series | Fires when | Why this threshold |
|---|---|---|---|---|
| 1 | `ci-runner-listener-not-polling`, "Listener is not polling" | Count of `poll_ok` per `scale_set` in 20 minutes, `container="listener"` | Count < 1 for any scale set | `poll_ok` arrives at least every 5 minutes on a healthy listener. A 10-minute outage leaves a gap of at most about 15 minutes, so it does not fire; a pool that stays broken fires within 20 minutes. Covers listener crash loops, sessions that never open (repeated `session_conflict_retry`, `session_open_failed`), a scale set that never logged `reconciled`, and logs not reaching Loki |
| 2 | `ci-runner-pod-retries-exhausted`, "Runner Pods keep failing" | Count of `pod_retries_exhausted` per `scale_set` in 15 minutes | Count > 0 | The event already means 3 Pod failures in a row with back-off (`maxPodFailures`); the listener then creates no Pods for that scale set until a runner starts a job |
| 3 | `ci-runner-job-start-overdue`, "Runner cannot pick up jobs" | Count of `job_start_overdue` per `scale_set` in 15 minutes | Count > 0 | 10 minutes matches `pendingTimeout`. GitHub re-queues a job that no runner took within 60 seconds, up to 3 times; 10 minutes leaves room for that and for a Pod cold start |
| 4 | `ci-runner-demand-read-failing`, "Listener cannot read the queue" | Count of `demand_read_failed` per `repo` in 20 minutes | Count >= three quarters of the reads in 20 minutes (60 at the default 15-second `demandInterval`) | At 15 seconds, 20 minutes is 80 reads; 60 failures is at least 15 minutes of near-continuous failure. The threshold scales with `demandInterval` (`30s`: 30, `1m`: 15), because the event is printed once per read; `demandInterval` is limited to whole seconds or minutes up to `5m`. A 10-minute outage gives at most 40. Rate limiting prints `demand_rate_limited` and does not count |
| 5 | `ci-runner-reconcile-missing`, "Reconcile is not running" | Count of `reconcile_cycle` in 20 minutes, `container="reconcile"` | Count < 1 | 4 missed runs in a row. Replaces "Probe is not running", which today is also the only liveness signal of the reconcile |

Listener events considered and not alerted on (dashboard only):

| Event | Reason |
|---|---|
| `reconciled` | Printed once per scale set per listener start, not periodically; "no `reconciled` in N minutes" would fire on every healthy long-running listener. A scale set that never reconciles prints no `poll_ok` and fires rule 1 |
| `listener_start` (restart count) | The 2026-12-20 blip produced 9 restarts that recovered by themselves; a restart-count threshold that catches a crash loop also pages on that blip. Rule 1 catches a crash loop that lasts |
| `session_conflict_retry` | A 409 normally clears in about 75 seconds; one that persists stops polling and fires rule 1 |
| `poll_failed` | After 6 in a row the listener exits and restarts; persistent failure fires rule 1 |
| `slot_granted` without `job_started` | `slot_granted.job_id` and `job_started.request_id` carry the same runner request ID, but LogQL cannot join events by ID; rule 3 does the join inside the listener |
| `reconcile_gap` | Missing queue-time data, not a pool fault |
| `pod_create_failed` | Each failure already feeds `pod_retries_exhausted` (rule 2) or is a quota rejection covered by the existing slot panels |

### Alerts and panels that use probe events

Enumerated from `roles/github_runner/templates/ci-runner-alerts.yaml.j2` and `roles/github_runner/files/ci-runner-dashboard.json`:

| Today | Uses | After |
|---|---|---|
| Rule `ci-runner-probe-failing`, "Runner cannot pick up jobs" | `probe_sample` | Removed. Replaced by rules 1, 2 and 3; the title moves to rule 3 |
| Rule `ci-runner-probe-cycle-missing`, "Probe is not running" | `probe_cycle` | Removed. Replaced by rule 5 |
| Panel 5 "Probe success rate" | `probe_sample` | Removed. New panel "Scale sets polling": `poll_ok` count per scale set |
| Panel 6 "Probe queue_seconds" | `probe_sample` | Removed with no replacement: it measured dispatch-to-start of a synthetic job; real-job queue time is in panels 2 to 4 |
| Panel 7 "Probe failures (by result)" | `probe_sample` | Removed. New panel "Pool faults": counts per scale set of `job_start_overdue`, `pod_retries_exhausted`, `pod_create_failed`, `pod_failed_reclaimed`, `pod_pending_reclaimed` |
| Panel 1 "How to read this" | Text naming `probe_sample` | Rewritten without the probe |
| Panels 2, 3, 4, 8, 9 and rule `ci-runner-queue-slo` | `job_queue_time`, `job_cancelled_before_start` with `container="probe"` | Same queries with `container="reconcile"`. Older data under `container="probe"` is not shown; Loki keeps it for 720 hours |
| (none) | | New panel "Listener restarts and reconcile gaps": `listener_start` count and `reconcile_gap` count per repository |

### Upgrade notes for v0.4.0 (Breaking)

The release notes list this change as "Feature (no switch: removes a write-capable path)" (D9).

- The probe is removed. The deploy deletes `cronjob/ci-probe`, `secret/ci-probe-pat`, `serviceaccount/ci-probe` and `networkpolicy/ci-probe-egress`, and stops if a delete fails.
- A new CronJob `ci-reconcile` reports queue time. It reads the PAT stored under the existing `probe` key (or `CI_PROBE_PAT`), now copied into the Secret `ci-reconcile-pat`.
- Before deploying, cut the probe PAT down to Actions: Read-only and Metadata: Read-only on the served repositories:
  1. On GitHub, edit the existing fine-grained PAT's permissions, or create a new one with only those two.
  2. If the token value changed, store it again with `make ci-pat-store FOR=probe`.
  3. Run `make deploy-runner`.
  4. If you created a new PAT, revoke the old one.
- Without a probe PAT the listener still deploys, the reconcile is skipped and "Reconcile is not running" fires.
- `github_runner_probe_timeout_minutes`, `github_runner_probe_skip_window_minutes`, `github_runner_probe_refs` and `github_runner_probe_default_ref` are removed; values set in an inventory are ignored. `github_runner_probe_resources` becomes `github_runner_reconcile_resources`.
- Served repositories may delete `.github/workflows/ci-probe.yml` at any time after the upgrade. Nothing reads it.
- The alert "Runner cannot pick up jobs" now has a new uid and new logic, and "Probe is not running" is replaced by "Reconcile is not running"; the deploy deletes the old uids from Grafana.

## 4. Scope of change
- Spec: `docs/spec/ci-runner.md` (overview, separated permissions, resource limits, "Queue time and availability probe" rewritten as reconcile only, credentials, configuration, cluster objects, stdout events, verification status), `docs/spec/observability.md` (CI dashboard term, CI alerts table), `docs/spec/k3s-host.md` (tools image binaries), and their `.zh-TW.md` pairs
- ADR: a new ADR (next free number, 0006 today) recording why pool health is taken without synthetic jobs and which alternatives were rejected
- Code: `ci-scheduler/cmd/probe/` (replaced by `ci-scheduler/cmd/reconcile/`), `ci-scheduler/internal/probe/` (removed), `ci-scheduler/internal/ghrest/` (remove `Dispatch`, `ListProbeRuns`, `GetRun` if unused, `CancelRun`, `DeleteRun`, the probe workflow constants), `ci-scheduler/internal/queuetime/` (remove the probe-run exclusion; add `reconcile_cycle`), `ci-scheduler/internal/controller/` (`poll_ok`, `job_start_overdue`), `images/ci-tools/Dockerfile`
- Ansible: `roles/github_runner/tasks/probe.yml` (replaced by `reconcile.yml`, plus deletion of the old objects; still reads `github_runner_probe_pat`), `roles/github_runner/tasks/present.yml`, `roles/github_runner/tasks/validate.yml`, `roles/github_runner/tasks/grafana_remove.yml`, `roles/github_runner/templates/ci-probe.yaml.j2` (replaced by `ci-reconcile.yaml.j2`), `ci-runner-netpol.yaml.j2`, `ci-runner-admission.yaml.j2` (Secret name in the message and comments), `ci-runner-alerts.yaml.j2`, `ci-grafana-alert-delete.yaml.j2`, `roles/github_runner/files/ci-runner-dashboard.json`, `group_vars/all/github_runner.yml`, comments in `deploy_runner.yml` (the PAT lookup itself is unchanged), inventory comments in `inventories/{local,server,ci}/group_vars/`
- Tools: `scripts/ci_benchmark.py` (comment only). `scripts/secrets_vault.py` and the `ci-pat-store` target in `Makefile` keep their behavior; only help text and comments that describe the probe change
- Examples: `examples/consumer-workflows/ci-probe.yml` (removed), `examples/consumer-workflows/README.md` and its pair
- Tests: `tests/ci_events.py`, `tests/test_ci_probe.py` (replaced), `tests/test_ci_runner_alerts.py`, `tests/test_grafana_dashboards.py`, `tests/test_ci_grafana.py`, `tests/test_ci_workflow.py`, `tests/test_github_runner.py`, `tests/test_ci_listener_templates.py`, `tests/test_ci_pool_wiring.py`, `tests/test_listener_secret_admission.py`, `tests/test_inventories.py`, `tests/test_bundle.py`, and any other test that names the probe objects
- Docs: `README.md`, `docs/concepts/glossary.md` (remove "Probe job", add "reconcile", and say the probe PAT is the reconcile's credential), `docs/concepts/architecture.md`, `docs/getting-started/onboard-a-repository.md` (remove the `ci-probe.yml` steps and the default-branch check for the probe; the probe PAT row becomes read-only), `docs/getting-started/requirements.md`, `docs/getting-started/quick-start.md`, `docs/configuration/secrets.md`, `docs/configuration/runner-pool.md`, `docs/configuration/inventory.md`, `docs/configuration/observability.md`, `docs/operations/runner-pool.md`, `docs/operations/deploy.md`, `docs/operations/troubleshooting.md`, `docs/contributing/development.md`, and their `.zh-TW.md` pairs; the diagrams under `docs/images/` that draw the probe; `docs/images/dashboard.png` retaken

## 5. Acceptance criteria
- [ ] A Go test fails when a non-test file of `ci-scheduler/` contains `/dispatches`, `/cancel`, `/force-cancel` or `/rerun`, or when `internal/ghrest` uses a method other than `GET`; it passes on the changed code and fails on a copy that re-adds `Dispatch`.
- [ ] A reconcile test against an HTTP test server fails on any non-`GET` request, and passes for a full run over 2 repositories.
- [ ] Active code and configuration no longer name the probe: `grep -rn "probe_sample\|probe_cycle\|ci-probe-pat\|ci-probe-egress\|ci-probe.yml" ci-scheduler/ roles/ group_vars/ examples/ inventories/ *.yml` returns only the task that deletes the old objects and `examples/consumer-workflows/README*.md`, which may name `ci-probe.yml` to tell served repositories they may delete it.
- [ ] Elsewhere, `ci-probe.yml` is named only where it is still needed: the upgrade notes and docs that tell served repositories they may delete it, `scripts/ci_benchmark.py` and its tests (which keep excluding old probe runs from history), `docs/spec/` where it says old probe runs are reconciled like any other run, and `docs/prd/`, `docs/adr/`.
- [ ] `examples/consumer-workflows/ci-probe.yml` does not exist, and `docs/getting-started/onboard-a-repository.md` has no step that adds it; `examples/consumer-workflows/README.md` says a served repository may delete its copy.
- [ ] The rendered CronJob `ci-reconcile` has schedule `*/5 * * * *`, `RECONCILE_PERIOD` `5m`, `RECONCILE_LOOKBACK` `6h`, `RECONCILE_REPOS` as plain `owner/repo` entries, `concurrencyPolicy: Forbid` and `activeDeadlineSeconds: 240`, and mounts only `ci-reconcile-pat`.
- [ ] A template test shows the Secret `ci-reconcile-pat` gets its value from `github_runner_probe_pat`, which `deploy_runner.yml` still takes from the vault key `probe`, then `CI_PROBE_PAT`; `tests/test_ci_pat_vault.py` passes unchanged.
- [ ] The existing reconcile tests for window alignment, de-duplication, pool-label filtering and `reconcile_gap` pass unchanged except for names; a new test shows `reconcile_cycle` with `repos` and `gaps` after a run with one failing repository; a config test shows that an `@ref` in `RECONCILE_REPOS` is rejected.
- [ ] On `local`, after the upgrade, `job_queue_time` appears for a real job within 10 minutes of its start, in the window that contains its `started_at`, and `reconcile_cycle` appears every 5 minutes for 30 minutes.
- [ ] On `local`, the reconcile runs with a probe PAT whose GitHub settings page shows only Actions: Read-only and Metadata: Read-only, and `reconcile_cycle` reports `gaps: 0`.
- [ ] On `local`, a deploy over a cluster that has `cronjob/ci-probe` leaves no `ci-probe` CronJob, Secret, ServiceAccount or NetworkPolicy in `ci-runners`, both with and without a probe PAT; without a probe PAT the deploy prints the `[SKIPPED]` line and ends with `failed=0`.
- [ ] Controller tests show: `poll_ok` on the first successful poll and then at most once per 5 minutes per scale set, including empty polls; `job_start_overdue` for an assigned job with no start or completion after 10 minutes and again every 10 minutes while it waits, and none when `JobStarted` or `JobCompleted` arrives first.
- [ ] `tests/ci_events.py` lists `poll_ok`, `job_start_overdue`, `reconcile_cycle`, `pod_retries_exhausted` and `demand_read_failed` with their fields, and no `probe_*` event.
- [ ] `tests/test_ci_runner_alerts.py` expects exactly the uids `ci-runner-listener-not-polling`, `ci-runner-pod-retries-exhausted`, `ci-runner-job-start-overdue`, `ci-runner-demand-read-failing`, `ci-runner-reconcile-missing`, `ci-runner-job-stuck`, `ci-runner-queue-slo` and `ci-runner-pod-unschedulable`; rules 1 and 4 carry one zero series per scale set or repository for a sample `github_runner_repos` of 2 repositories; `deleteRules` lists `ci-runner-probe-failing` and `ci-runner-probe-cycle-missing`.
- [ ] On `local`, after deploy, Grafana's API returns no rule with uid `ci-runner-probe-failing` or `ci-runner-probe-cycle-missing`, every new rule has health `ok`, and the five health rules are Normal after 30 minutes with no real jobs.
- [ ] On `local`, with the listener scaled to 0 for 25 minutes, "Listener is not polling" fires for both scale sets of the validation repository, and returns to Normal within 10 minutes after scaling back to 1; with the listener scaled to 0 for 10 minutes, it does not fire.
- [ ] The dashboard has no panel whose query references a `probe_*` event, has the three new panels in the panel table, and none of its queries returns an error on `local`.
- [ ] `docs/spec/observability.md` lists each removed rule and removed panel with its replacement or the reason for removal, and states the idle-repository trade-off from section 1.
- [ ] `docs/spec/ci-runner.md` and `docs/configuration/secrets.md` state once that the reconcile job reads the PAT stored under the `probe` key, and give its permissions as Actions: Read-only and Metadata: Read-only.
- [ ] `make check` passes.

## 6. Open questions
- None. The decisions are in section 3, "Decisions taken".

Risks and unverified assumptions (confirm during implementation):
- An operator who upgrades without narrowing the PAT keeps an Actions-write token in `ci-reconcile-pat`, and nothing warns. The pool's code no longer calls a write endpoint, but the "no PAT has Actions write" goal then rests on the upgrade notes being followed.
- That GitHub's dispatch, cancel, re-run and delete endpoints all require Actions write for a fine-grained PAT. Confirm with GitHub's REST reference for each endpoint; do not test it by sending a write request to a served repository.
- That editing a fine-grained PAT's permissions on GitHub keeps its token value, so step 2 of the upgrade notes is skipped in that case. Confirm on GitHub's PAT settings page before writing the runbook.
- That `demand_read_failed` is printed once per repository per `demandInterval` while failing (read from `RefreshDemand`, not measured). Rule 4's count assumes it.
- That every successful `GetMessage`, including an empty long-poll, returns within about 50 seconds, so `poll_ok` every 5 minutes is reachable on an idle scale set (from the `actions/scaleset` behavior described in the 2026-12-18 research, not measured here).
- Which event the listener printed during the 2026-12-20 restarts (`poll_failed` with `fatal`, or `session_open_giving_up`). The thresholds do not depend on it, but the troubleshooting page should name it.
