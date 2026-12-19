---
status: "accepted"
date: 2026-12-18
outcome: "The CI Grafana dashboard and the five alert rules become labeled ConfigMaps owned by the github_runner role (in the monitoring namespace), collected by the dashboard and alert sidecars of the Grafana chart, and observability no longer carries any CI content; the sidecars are native sidecars, and RBAC uses our own Role that only reads configmaps (rbac.useExistingRole) instead of the chart's ClusterRole that includes secrets; removal first swaps in a ConfigMap holding only deleteRules, confirms Grafana has no rules left, and only then deletes the ConfigMap, followed by the dashboard and the empty CI folder; the CI folder is set by an annotation on the dashboard ConfigMap, not hard-coded in the provider."
notes: "The Grafana Pod gains two containers (128Mi each), so local needs about 256Mi more; chart 14.7.1's init-mode alert sidecar has no reload URL or credentials, which we add with env and envValueFrom and must recheck on every chart upgrade; removal has to kubectl exec into the sidecar to call Grafana's API, and when Grafana is still an old version without sidecars, removal stops at the last step; deleteRules and the native sidecars' start order were verified on local, but the behavior after moving the folder to the annotation is not verified yet."
---
**English** | [繁體中文](./0005-grafana-sidecars-owned-by-the-runner-role.zh-TW.md)

# The github_runner role ships the CI dashboard and alert rules as ConfigMaps for Grafana's sidecars, and removal deletes the rules and confirms before deleting the ConfigMaps

## Context and Problem Statement

After `make remove-runner ENV=local`, the CI dashboard and the five alert rules were still in Grafana: the observability role had put them into Grafana's helm values (`dashboardsConfigMaps`, `dashboardProviders`, `alerting`), which `github_runner`'s `absent` cannot touch. Without the shared pool, alerts such as "Probe is not running" kept being evaluated and stayed Firing ([issue #14](https://github.com/libterty/GH-Self-Runner/issues/14)).

What has to be decided: who owns the CI content in Grafana and how it gets into Grafana, so that removing the shared pool removes it cleanly.

## Decision Drivers

* The content's owner must match its lifecycle: it is deployed and removed together with the shared pool.
* This must not give Grafana permission to read Secrets: the ClusterRole and Role the chart creates by default both grant `get`, `list` and `watch` on `configmaps` and `secrets`.
* Grafana does not delete the alert rules it created when the provisioning files disappear; only `deleteRules` deletes them, so removal cannot just delete files.
* Removal must be re-runnable, and a problem in Grafana must not block removing the shared pool itself.
* Grafana keeps the Guaranteed QoS; every image is airgapped, with tag plus digest.

## Considered Options

* On removal, render the values again "without the CI content" and upgrade Grafana's release
* Let `github_runner` own the dashboard and alert rules as labeled ConfigMaps collected by the Grafana chart's sidecars
* Only write it in the runbook, and ask a person to delete them by hand in Grafana on removal

## Decision Outcome

Chosen option: "`github_runner` owns the ConfigMaps and Grafana's sidecars collect them", because it is the only option that keeps both deploying and removing the content in one place, `deploy_runner.yml`, without `github_runner` changing observability's release.

* **Grafana's sidecars replace the content in the values**: one ConfigMap each for the dashboard and the alert rules (`grafana-dashboard-ci-runner`, `grafana-alert-ci-runner`, in the `monitoring` namespace, labeled `gh-self-runner/grafana-dashboard` and `gh-self-runner/grafana-alert`, both with the value `true`). The dashboard keeps its earlier name and label, so on an existing installation the sidecar claims it directly on upgrade. observability's Grafana values no longer contain CI content, and changing a rule no longer upgrades Grafana's release. Rules created by the old values are still in Grafana's database; the rules `github_runner` applies use the same uids, so they are updated in place, not duplicated.
* **RBAC uses our own Role, not the chart's** (`rbac.namespaced: true`, `rbac.useExistingRole`): observability creates a Role with only `get`, `list` and `watch` on `configmaps` in `monitoring`, and the chart only creates a RoleBinding pointing to it, with no ClusterRole or ClusterRoleBinding; both sidecars use `resource: configmap`. A unit test checks the whole rendered RBAC: no ClusterRole, the only binding points to that Role, and no `secrets` or wildcards anywhere.
* **Both are native sidecars** (`initDashboards`, `initAlerts`, `restartPolicy: Always`, a `startupProbe` on `/healthz`): Grafana starts only after both sidecars have synced, so it comes up with the dashboard and rules. In init mode the chart does not render the regular sidecar containers, so nothing is duplicated. The two sidecars start one after the other, each with a 5-minute startupProbe: on `local` the sidecar image runs under Rosetta, and its cold start was measured at over 2 minutes; at 120 seconds the kubelet killed it before it had synced.
* **Add the reload settings the chart does not give the init-mode alert sidecar**: chart 14.7.1's init-mode alert sidecar has no `REQ_URL` or credentials (only the regular one does). Without them, rule changes and `deleteRules` would only take effect after Grafana restarts. They are added with `sidecar.alerts.env` and `envValueFrom`, with the credentials read from the admin Secret and not written into the values.
* **Removal is "delete the rules, confirm, then delete the ConfigMap"**: first a read-only check of whether Grafana still has the five rules. If they are all gone (a rerun of removal), the next two steps are skipped and a rerun reports `changed=0`. Otherwise the alert ConfigMap is replaced with one holding only `deleteRules` (the five uids, `orgId: 1`), keeping its name, label and data key, and the sidecar writes the file and reloads. Next, confirm that `GET /api/v1/provisioning/alert-rules/<uid>` returns 404 for every rule (with a timeout, not an endless wait). Only then is the alert ConfigMap deleted. Deleting a rule that does not exist does not fail, so reruns are safe. **Deleting only the ConfigMap is not enough: Grafana v13.3.2 does not delete provisioned rules when their file disappears.**
* **Dashboard and folder**: delete the dashboard ConfigMap and wait for the provider (`disableDelete: false`) to delete the dashboard, then look up the folder by its title `CI` and delete it only if it is empty; if it is not found, treat it as done. If it still holds something, only warn, without deleting it and without treating it as an error. Any failed list query stops the run instead of being treated as empty.
* **The folder is set by the ConfigMap, not hard-coded in the provider**: the dashboard ConfigMap carries the annotation `gh-self-runner/grafana-folder: CI`, the sidecar writes the file into a subdirectory of that name, and the provider uses `foldersFromFilesStructure: true` to turn subdirectories into folders. With `folder: CI` hard-coded in the provider, Grafana creates that folder on every rescan (`storeDashboardsInFolder` in v13.3.2); on 2026-12-18 on `local`, it was recreated within 30 seconds of being deleted. `foldersFromFilesStructure` only creates folders for directories that hold dashboard files. As a result, observability's values do not contain the CI name either.
* **The API is called from inside the alert sidecar container**: the NetworkPolicy of `monitoring` only accepts connections from the same namespace, and the Grafana image is distroless, so we `kubectl exec` into k8s-sidecar (which has Python) and run `grafana_api.py`. The credentials are the container's own environment variables and do not pass through Ansible.
* **Grafana cleanup comes last in removal**: it runs only after the shared pool has been fully deleted, so a problem in Grafana does not block removing the shared pool. When Grafana or the namespace does not exist, it warns and only deletes the ConfigMaps still left; when Grafana is still the old version without sidecars, it stops and asks for observability to be upgraded first. Deployment is the reverse: before changing anything, a read-only check confirms that Grafana has both sidecars, and stops if it does not.

### Consequences

* Good: deploying, upgrading and removing the dashboard and alert rules all happen in `deploy_runner.yml`; after `make remove-runner`, nothing CI-related remains in Grafana; changing a rule no longer upgrades Grafana's release; Grafana's ServiceAccount has no permission to read Secrets.
* Good: the alert rule files no longer pass through Helm's `tpl`, so they can use Grafana's Go templates (two opening braces).
* Bad: the Grafana Pod gains two containers (`lgtm_resources.grafana_sidecar`, each cpu 100m and memory 128Mi, an estimate), and one more image goes into the bundle; the memory budget of `local` grows by about 256Mi.
* Bad: the reload settings of the init-mode alert sidecar are our own addition, and must be rechecked against `_pod.tpl` on every chart upgrade.
* Bad: deploying `github_runner` depends on observability having been upgraded: when Grafana has no sidecars, deployment stops at the very start. Existing installations must run `make deploy-observability` first, then `make deploy-runner`.
* Bad: removal gains a step that enters a container to call the API. Native sidecars syncing before start, `kubectl exec` into a native sidecar, `deleteRules` deleting the rules, and the dashboard disappearing with its ConfigMap were all verified on `local`; the behavior after the folder moved to the annotation is not verified yet (see [Verification status](../spec/observability.md#verification-status) in the spec).

### Confirmation

`tests/test_lgtm_charts.py` renders the real chart: two native sidecars, no duplicate containers, the startupProbe's port, only labeled ConfigMaps collected, a startupProbe of at least 5 minutes, and no `secrets` anywhere in the RBAC. `tests/test_ci_grafana.py` verifies the ConfigMap templates and the folder annotation, the present-side precheck, the order and conditions of absent (including skipping `deleteRules` when the rules are already gone), and actually runs `grafana_api.py` against a local fake Grafana (including not deleting the folder when a list query fails). On 2026-12-18 it was deployed and removed once on `local`; the results are in [Verification status](../spec/observability.md#verification-status).

## Pros and Cons of the Options

### Render Grafana's values again on removal

* Good: no sidecars and no extra image.
* Bad: the CI content still belongs to observability, so `remove-runner` has to upgrade observability's release, tangling the lifecycles of the two roles.
* Bad: removing the alert rules from the values does not make Grafana delete the rules already in its database, so the problem is not solved.

### `github_runner` owns the ConfigMaps and the sidecars collect them (chosen)

* Good: see Consequences above.
* Bad: one more image and two more containers; the chart's missing settings have to be added; removal has to enter a container to call the API.

### Only write it in the runbook and delete by hand

* Good: no code changes.
* Bad: `make remove-runner` still leaves things behind and relies on a person remembering; the leftover alerts in Grafana stay Firing while the shared pool does not exist.
