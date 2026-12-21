---
status: "accepted"
date: 2026-12-21
outcome: "The probe's workflow dispatch is removed: no component of the pool creates, cancels, re-runs or deletes a workflow run in a served repository, pool health comes only from listener events (poll_ok, job_start_overdue, pod_retries_exhausted, demand_read_failed) and the reconcile's reconcile_cycle, and the queue-time reconcile stays a separate read-only CronJob, ci-reconcile, whose PAT has only Actions read and Metadata read."
notes: "A served repository with no real jobs has no end-to-end signal: a pool that can still poll GitHub but cannot run a job is noticed only 10 to 25 minutes after the next real job is assigned; the 'no PAT has Actions write' goal depends on operators narrowing the existing probe PAT, which nothing checks; thresholds are provisional and the reconcile's 240-second deadline is not measured yet."
---
**English** | [繁體中文](./0006-pool-health-without-synthetic-jobs.zh-TW.md)

# Pool health is taken from the pool side only, without synthetic jobs in served repositories

## Context and Problem Statement

The CronJob `ci-probe` dispatched `ci-probe.yml` with `workflow_dispatch` in every served repository every 5 minutes to check that a runner can take a job, and the same Pod then reconciled the queue time of real jobs. Skipping repositories with recent real jobs and deleting successful probe runs reduced the noise, but an idle repository still got a run it did not trigger every 5 minutes, failed probe runs stayed in its Actions history, every served repository had to carry a copy of `ci-probe.yml`, and the probe PAT had Actions write on every served repository, limited to probe runs only by the probe program. Owners of served repositories will not accept a scheduled job that creates runs in their repositories ([issue #66](https://github.com/libterty/GH-Self-Runner/issues/66)).

What has to be decided: how the pool's health is observed, and how real-job queue time keeps being reported, once nothing may create runs in a served repository.

## Decision Drivers

* No component of the pool may create, cancel, re-run or delete a workflow run in a served repository, at any frequency, and no PAT the pool needs may have Actions write, so GitHub's permissions block a write and not only our code.
* Queue-time reporting (`job_queue_time`, `job_cancelled_before_start`, `reconcile_gap`) keeps its 5-minute period, its fields and its clock-aligned windows, and `ci-runner-queue-slo` keeps working.
* Each alert built on probe events is replaced or removed with a stated reason.
* Alerts must not page on the self-healing listener outage seen on `local` on 2026-12-20 (9 restarts in two windows of about 10 minutes, DNS timeouts), and must still catch a pool that stays broken.
* No migration of the PAT vault file or its tooling.

## Considered Options

* Keep a synthetic job in served repositories, but less often or only while a repository is idle
* An operator-owned canary repository served by the pool, probed instead of the served repositories
* Issue a JIT runner config with no job as a canary
* Pool-side signals only: listener events plus a read-only reconcile

## Decision Outcome

Chosen option: "Pool-side signals only", because it is the only option that creates nothing in any repository and lets the PAT drop Actions write.

* **The reconcile stays a CronJob and becomes read-only**: CronJob, ServiceAccount and container `ci-reconcile` / `reconcile`, binary `/reconcile`, Secret `ci-reconcile-pat`, NetworkPolicy `ci-reconcile-egress`, `activeDeadlineSeconds: 240`. It sends only `GET` for runs and jobs, and a Go test fails when the scheduler's non-test code names a write endpoint or `internal/ghrest` uses another HTTP method. Stateless runs keep the clock-aligned windows exactly as before. Folding the reconcile into the listener was rejected: every listener restart would lose windows, and the reconcile would run with the listener's Administration-write PAT.
* **The credential keeps its probe name**: the vault key `probe`, `CI_PROBE_PAT`, `github_runner_probe_pat` and `make ci-pat-store FOR=probe` stay; the deploy copies that value into `ci-reconcile-pat`. Only the PAT's permissions change, to Actions: Read-only and Metadata: Read-only, so no vault file or tooling has to migrate.
* **Five health rules on listener and reconcile events**: "Listener is not polling" (no `poll_ok` per scale set in 20 minutes), "Runner Pods keep failing" (`pod_retries_exhausted`), "Runner cannot pick up jobs" (`job_start_overdue`), "Listener cannot read the queue" (`demand_read_failed` for three quarters of a repository's queue reads in 20 minutes, 60 at the default interval) and "Reconcile is not running" (no `reconcile_cycle` in 20 minutes). Three of the events are new: `poll_ok`, because a healthy idle listener printed nothing periodically; `job_start_overdue`, printed by the listener for an assignment with no start or completion after 10 minutes; and `reconcile_cycle`. Thresholds are provisional.
* **"Assigned but no runner took it" is detected inside the listener** (`job_start_overdue`), not by an `assignment_reclaimed` event or by a stall detector on queue progress: it is a small change per scale set and needs no LogQL join, and what `JobCompleted` carries for a re-queued assignment is not verified.
* **Listener events with no alert**: a restart count (`listener_start`) was rejected because any threshold that catches a crash loop also pages on the 2026-12-20 blip, and a crash loop that lasts fires "Listener is not polling" anyway. `reconciled` is printed once per start, not periodically. `session_conflict_retry` and `poll_failed` that persist stop polling and fire rule 1. `slot_granted` cannot be joined to `job_started` in LogQL. `reconcile_gap` is missing data, not a pool fault. `pod_create_failed` already feeds `pod_retries_exhausted` or is a quota rejection. They stay on the dashboard.
* **The old rule uids go under `deleteRules`**: `ci-runner-probe-failing` and `ci-runner-probe-cycle-missing` get no new meaning; new rules get new uids. Grafana does not delete provisioned rules when they leave the file, so without `deleteRules` a rule named after the probe would stay forever.
* **No feature switch**: a switch would keep the write-capable dispatch path deployable, which is what this change removes. It ships as v0.4.0, marked Breaking.

### Consequences

* Good: nothing in a served repository's Actions history comes from the pool, served repositories no longer need `ci-probe.yml`, and GitHub rejects any write from the reconcile's PAT once it is narrowed.
* Good: a listener that cannot poll, or whose PAT lost Actions read on one repository, now alerts within 20 minutes, also while idle; the second case alerted nowhere before.
* Good: the reconcile no longer waits behind probe rounds, so `concurrencyPolicy: Forbid` no longer skips a window when a probe round runs past 5 minutes; no runner time or API calls are spent on idle repositories.
* Bad: **a served repository with no real jobs has no end-to-end signal.** A pool that can still poll GitHub but cannot run a job (a broken runner image, a JIT failure, a runner that cannot reach GitHub) is noticed only 10 to 25 minutes after the next real job is assigned, and a GitHub-side assignment problem for an idle repository is not detected at all.
* Bad: an operator who upgrades without narrowing the existing PAT keeps an Actions-write token in `ci-reconcile-pat`, and nothing in the deploy detects it; the goal then rests on the upgrade notes being followed.
* Bad: the 240-second deadline was not measured for a reconcile-only run, and the thresholds of the five rules are provisional, to be revisited after two weeks on the production host.
* Bad: queue-time data before the upgrade sits under `container="probe"` and is no longer shown by the panels.

### Confirmation

The Go guard test fails on a copy of `ci-scheduler/` that re-adds `Dispatch`; a reconcile test against an HTTP test server fails on any non-`GET` request; controller tests lock `poll_ok` and `job_start_overdue`; `tests/test_ci_runner_alerts.py` expects exactly the eight uids and the two `deleteRules` entries. On `local`, after the upgrade, the acceptance criteria of [the PRD](../prd/__ARCHIVED__/2026-12-21-remove-probe-dispatch.md) are checked: the four old probe objects are gone, `reconcile_cycle` reports `gaps: 0` with a PAT that shows only the two read permissions, and "Listener is not polling" fires for a 25-minute scale-down but not a 10-minute one. The current behavior is in [`ci-runner.md`](../spec/ci-runner.md#queue-time-reconcile) and [`observability.md`](../spec/observability.md#ci-alerts-and-dashboard).

## Pros and Cons of the Options

### Keep a synthetic job, less often or only while idle

* Good: keeps an end-to-end signal for idle repositories.
* Bad: still creates runs that the repository did not trigger, which owners of served repositories do not accept at any frequency.
* Bad: keeps Actions write on the PAT and keeps `ci-probe.yml` in every served repository.

### An operator-owned canary repository

* Good: nothing is created in served repositories; one repository gives an end-to-end signal for the whole pool.
* Bad: it is still a synthetic job on the pool, takes slots from real jobs, and needs a PAT with Actions write on the canary repository.
* Bad: one more repository to own, keep private and onboard, and it says nothing about a problem specific to one served repository.

### A JIT runner config with no job

* Good: exercises JIT and runner start-up without a workflow run.
* Bad: the runner shows up as offline in the served repository's runner list, which is again something the pool leaves in a served repository.
* Bad: it does not prove that GitHub assigns a job to the scale set or that the runner can run one.

### Pool-side signals only (chosen)

* Good: see Consequences above.
* Bad: no end-to-end signal while every repository is idle; three new listener and reconcile events and five rules to maintain.

## More Information

* PRD: [`2026-12-21-remove-probe-dispatch.md`](../prd/__ARCHIVED__/2026-12-21-remove-probe-dispatch.md), with the health-alert table and the trade-off table.
* [ADR-0005](0005-grafana-sidecars-owned-by-the-runner-role.md) is how the alert rules reach Grafana and are removed; its mention of five rules and "Probe is not running" is historical.
