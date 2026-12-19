**English** | [繁體中文](./runner-pool.zh-TW.md)

# Runner pool configuration

Every variable of the shared runner pool (`roles/github_runner`, deployed by `deploy_runner.yml`), with its default. The defaults live in `group_vars/all/github_runner.yml`, except `github_runner_version`, which is in `group_vars/all/versions.yml`. To change a value for one environment, override it in `inventories/<env>/group_vars/<env>.yml` as described in [`inventory.md`](inventory.md#where-overrides-go); the values `local` overrides are listed in [Overrides in `local`](inventory.md#overrides-in-local). The repository list is the exception: it is set only in the untracked host_vars file, see [The repository list](inventory.md#the-repository-list). How the pool uses these values is in [`../spec/ci-runner.md`](../spec/ci-runner.md).

`tests/test_doc_config.py` checks every Variable and Default on this page against `group_vars`.

## Deployment and repositories

| Variable | Default | Description |
|---|---|---|
| `github_runner_state` | `present` | `present` deploys the pool; `absent` deletes the namespace and the cluster-scoped objects. `make remove-runner ENV=<env>` sets `absent` |
| `github_runner_environments` | `[local]` | The inventories `deploy_runner.yml` and the preflight of `site.yml` accept (directory names under `inventories/`). Any other environment stops |
| `github_runner_namespace` | `ci-runners` | Namespace of the listener, runner Pods and probe (Pod Security `restricted`) |
| `github_runner_repos` | `[]` | Served repositories, set in `inventories/<env>/host_vars/<host>.yml` (not under version control, see [The repository list](inventory.md#the-repository-list)); deployment stops while the list is empty. `name` is the repository name on GitHub (lowercase letters, digits and hyphens) and gives the scale set names `<name>-push` and `<name>-pr`; `url` is the repository URL (repository level, not organization level). Each repository must be private: deployment queries the GitHub API without credentials and proceeds only on a 404. The zero series of the alert `ci-runner-probe-failing` are generated from this list, so adding or removing a repository needs no other edit |

## Slots

| Variable | Default | Description |
|---|---|---|
| `github_runner_max_runners` | `20` | Hard max of runner Pods in the pool at once, across all repositories (the listener's `hardMax`). The limits of 20 runners are 40 cores and 40960Mi; the rest of the quota goes to the listener and the probe |

## Listener settings

The listener's JSON config (ConfigMap `ci-listener-config`, read by `ci-scheduler/internal/config/config.go`). The values are provisional, to be tuned from measurements in the deployment environment. Ansible does not merge dicts, so an environment that changes one key copies the whole `github_runner_listener_settings`.

| Variable | Default | Description |
|---|---|---|
| `github_runner_listener_settings.scaleSetPrefix` | `""` | Prefix in front of every scale set name |
| `github_runner_listener_settings.capacityMin` | `2` | Lowest slot limit; also the limit when the listener starts |
| `github_runner_listener_settings.memAvailableMinPercent` | `15` | When node available memory is below this percentage, the slot limit drops straight to `capacityMin` |
| `github_runner_listener_settings.cpuMaxPercent` | `80` | When node CPU usage is above this percentage, the slot limit drops by one step |
| `github_runner_listener_settings.capacityStep` | `1` | How much the slot limit moves up or down each time |
| `github_runner_listener_settings.demandInterval` | `15s` | How often queued jobs are listed |
| `github_runner_listener_settings.usageInterval` | `30s` | How often node usage is read |
| `github_runner_listener_settings.maxWait` | `15m` | A PR job that has queued longer than this gets the next free slot first |
| `github_runner_listener_settings.perRepoMax` | `3` | Most slots one repository may hold at once (push and PR scale sets combined). Strict: when used up, the repository gets no slot even if the pool has free ones |
| `github_runner_listener_settings.repoMax` | `{}` | Per-repository override of `perRepoMax`, keyed by `owner/name` |

## Resources and quota

The quota is the sum of the limits of every Pod in the namespace. The playbook computes the sum before applying and stops when it does not fit; `tests/test_github_runner.py` and `tests/test_ci_listener_templates.py` check the same sums.

| Variable | Default | Description |
|---|---|---|
| `github_runner_quota_cpu_millicores` | `40500` | ResourceQuota CPU limits total: 20 runners plus the listener and the probe |
| `github_runner_quota_memory_mib` | `41472` | ResourceQuota memory limits total, same basis |
| `github_runner_quota_pods` | `22` | Pod count limit, so the node's max pods (k3s default 110) is not used up |
| `github_runner_quota_ephemeral_storage_requests_mib` | `41040` | ephemeral-storage requests total. With this and the next entry, a Pod without ephemeral-storage is rejected |
| `github_runner_quota_ephemeral_storage_limits_mib` | `512192` | ephemeral-storage limits total |
| `github_runner_pod_resources.requests` | `{cpu_millicores: 500, memory_mib: 1024, ephemeral_storage_mib: 2048}` | Requests of each runner Pod. Memory requests sit close to the measured peak (886Mi), so under memory pressure the kubelet evicts the Pods furthest over their requests first. A runner Pod whose requests do not fit on the node stays Pending |
| `github_runner_pod_resources.limits` | `{cpu_millicores: 2000, memory_mib: 2048, ephemeral_storage_mib: 25600}` | Limits of each runner Pod. The 25Gi ephemeral-storage limit is `_work` 20Gi + cache 5Gi + `/tmp` 1Gi at most, and must match `ci-scheduler/internal/kube/pod.go` |
| `github_runner_listener_resources.requests` | `{cpu_millicores: 100, memory_mib: 128, ephemeral_storage_mib: 64}` | Requests of the listener |
| `github_runner_listener_resources.limits` | `{cpu_millicores: 200, memory_mib: 256, ephemeral_storage_mib: 128}` | Limits of the listener |
| `github_runner_probe_resources.requests` | `{cpu_millicores: 50, memory_mib: 64, ephemeral_storage_mib: 16}` | Requests of the probe Pod |
| `github_runner_probe_resources.limits` | `{cpu_millicores: 300, memory_mib: 256, ephemeral_storage_mib: 64}` | Limits of the probe Pod: what is left of the quota after 20 runners and the listener |
| `github_runner_priority_class` | `ci-runner-low` | PriorityClass of runner Pods: lower than the default and non-preempting, so runners wait when resources run short and are evicted first under memory pressure. It cannot be changed after creation. The name is also hard-coded in `ci-scheduler/internal/kube/pod.go` (`priorityClass`), and the admission policy requires this name, so changing only this variable makes every runner Pod rejected. To rename it: change both this variable and `pod.go`, run `make deploy-bundle` to rebuild the tools image, `make deploy-runner`, then delete the old PriorityClass by hand |
| `github_runner_priority_value` | `-100` | Value of that PriorityClass |

## Network

| Variable | Default | Description |
|---|---|---|
| `github_runner_nameservers` | `[1.1.1.1, 8.8.8.8]` | DNS of runner Pods (`dnsPolicy: None`, not the cluster's CoreDNS). Must be public addresses; `tests/test_github_runner.py` rejects private, local and link-local ones |
| `github_runner_denied_networks` | `[10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 127.0.0.0/8, 100.64.0.0/10]` | Ranges removed from `0.0.0.0/0` in the runner egress NetworkPolicy: the cluster, the host and internal networks, loopback, link-local and CGNAT. The cluster is IPv4 only, so IPv6 is not listed |

## Images

| Variable | Default | Description |
|---|---|---|
| `github_runner_version` | `2.338.2` | Runner version (`group_vars/all/versions.yml`). Runner auto-update is off; an upgrade changes this line and the `FROM` of `images/ci-runner/Dockerfile` together (`tests/test_ci_runner_image.py` locks the two) |
| `github_runner_image_name` | `gh-self-runner-runner` | Name of the runner image built by `bundle.yml` from `images/ci-runner/`. The tag is the runner version plus the first 12 characters of the sha256 of the Dockerfile and entrypoint script |
| `github_runner_image_dir` | `{{ playbook_dir }}/images/ci-runner` | Build directory of the runner image |
| `github_runner_image_record` | `ci-runner-image` | File under `bundle/` where `bundle.yml` writes the runner image's name and tag; `deploy_runner.yml` reads it instead of computing the tag |
| `github_runner_uid` | `1001` | uid of the runner user in the runner image. The Pod uses the number because the kubelet cannot confirm that the name `runner` is not root |
| `github_runner_tools_image_name` | `gh-self-runner-tools` | Name of the tools image built from `ci-scheduler/` (the `/listener` and `/probe` binaries) |
| `github_runner_tools_image_record` | `ci-tools-image` | File under `bundle/` that records the tools image's name and tag |
| `github_runner_listener_uid` | `65532` | uid of the tools image (distroless static nonroot) |

## Probe

| Variable | Default | Description |
|---|---|---|
| `github_runner_probe_timeout_minutes` | `15` | How long the probe waits for each repository at most (`PROBE_TIMEOUT`). The Job's `activeDeadlineSeconds` is number of repositories × (this value + 1) + 5 minutes |
| `github_runner_probe_skip_window_minutes` | `10` | A repository where a real job started on the pool within this many minutes is not probed, and the result `covered` is printed. `0` probes every round. A successful probe run is deleted once its sample is printed |
| `github_runner_probe_refs` | `{}` | Branch for the probe's `workflow_dispatch`, by repository name. If it is wrong, the probe reports `dispatch_failed` |
| `github_runner_probe_default_ref` | `main` | Branch for repositories not in `github_runner_probe_refs` |

## Grafana content

The CI dashboard and alert rules (`roles/github_runner/files/ci-runner-dashboard.json`, and `roles/github_runner/templates/ci-runner-alerts.yaml.j2` rendered with `github_runner_repos`) go into ConfigMaps in the `monitoring` namespace, and Grafana's sidecars load them. The labels the sidecars look for are in [`observability.md`](observability.md#grafana).

| Variable | Default | Description |
|---|---|---|
| `github_runner_grafana_dashboard_configmap` | `grafana-dashboard-ci-runner` | ConfigMap of the dashboard |
| `github_runner_grafana_alerts_configmap` | `grafana-alert-ci-runner` | ConfigMap of the alert rules |
| `github_runner_grafana_folder` | `CI` | Grafana folder for the dashboard and the alert rules. Removing the pool deletes it by title, only when it is empty |
| `github_runner_grafana_dashboard_key` | `ci-runner.json` | ConfigMap key of the dashboard, which is the file name the sidecar writes |
| `github_runner_grafana_alerts_key` | `ci-runner.yaml` | ConfigMap key of the alert rules. Removal replaces it with a `deleteRules`-only file under the same key, so the sidecar replaces the file instead of adding another |
| `github_runner_grafana_deployment` | `grafana` | Grafana's Deployment, checked before applying so the sidecars are known to exist |
| `github_runner_grafana_dashboard_sidecar` | `grafana-init-sc-dashboard` | Name the chart gives the dashboard sidecar (`tests/test_lgtm_charts.py` checks it against the rendered chart) |
| `github_runner_grafana_alerts_sidecar` | `grafana-init-sc-alerts` | Name the chart gives the alert sidecar |
| `github_runner_grafana_wait_delay_seconds` | `5` | On removal, seconds between checks that Grafana deleted the rules and the dashboard |
| `github_runner_grafana_alerts_wait_retries` | `24` | Checks for the alert rules before failing (about 2 minutes; a guess, not measured) |
| `github_runner_grafana_dashboard_wait_retries` | `12` | Checks for the dashboard before failing (about 1 minute; a guess, not measured) |
