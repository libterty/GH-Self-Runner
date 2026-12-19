**English** | [繁體中文](./observability.zh-TW.md)

# Observability configuration

Every variable of the observability stack (Loki, Grafana and Alloy, installed by `roles/observability_fs` through `deploy_observability.yml`), with its default. The defaults live in `group_vars/all/lgtm.yml`; the chart versions are in `versions.yml` and the images in `images.yml`. Mimir and Tempo are not installed: the pool's alerts and dashboard only query Loki. To change a value for one environment, override it as described in [`inventory.md`](inventory.md#where-overrides-go). How the stack uses these values is in [`../spec/observability.md`](../spec/observability.md).

`tests/test_doc_config.py` checks every Variable and Default on this page against `group_vars`.

## Namespace and releases

| Variable | Default | Description |
|---|---|---|
| `lgtm_namespace` | `monitoring` | Namespace of the stack, created by `observability_fs` |
| `lgtm_releases` | `[loki, grafana, alloy]` | Install order: Loki comes up first so Grafana's datasource and Alloy's sink have something to point at |

## Charts and images

Upgrade only, never downgrade. `bundle.yml` checks each chart's sha256 after `helm pull`, and the deploy checks it again before import. To upgrade a chart, change its version, recompute the sha256 (`shasum -a 256 <tgz>`), and regenerate `lgtm_images`.

| Variable | Default | Description |
|---|---|---|
| `lgtm_charts.loki.version` | `7.7.0` | Loki chart from `https://grafana.github.io/helm-charts` |
| `lgtm_charts.grafana.version` | `14.7.1` | Grafana chart from `https://grafana-community.github.io/helm-charts` |
| `lgtm_charts.alloy.version` | `1.16.0` | Alloy chart from `https://grafana.github.io/helm-charts` |
| `lgtm_images` | Loki, Grafana, Alloy, the config reloader and k8s-sidecar, each with tag and digest | The third-party images imported into k3s (`images.yml`). Each digest is the linux/amd64 single-platform manifest, not the multi-platform index: skopeo without `--all` saves only one platform, and the import check would delete the image and stop. The list follows what the charts render with these values (`tests/test_lgtm_charts.py`), so a chart or values change means re-rendering and re-pinning |

## Storage and retention

| Variable | Default | Description |
|---|---|---|
| `lgtm_retention.loki` | `720h` | How long Loki keeps logs |
| `lgtm_disk.loki` | `10Gi` | Loki PVC size. A local-path PVC does not enforce it; the size is the basis for allocation and the disk check |
| `lgtm_disk.grafana` | `2Gi` | Grafana PVC size, same caveat |
| `lgtm_min_free_gb` | `25` | Free GB the filesystem holding the local-path directory needs before install, or the run stops: PVCs 12Gi × 1.75 for containerd images and the kubelet eviction threshold, rounded up. A guess |
| `lgtm_local_path_dir` | `/var/lib/rancher/k3s/storage` | Where k3s's local-path-provisioner puts PVCs (its default) |
| `lgtm_alloy_storage_dir` | `/var/lib/gh-self-runner-lgtm/alloy` | Alloy's `--storage.path` on the host, owned by root, so a recreated Pod resumes where it last read instead of resending old logs |

## Resources

Every component is Guaranteed: requests equal limits for both CPU and memory. The rule, from a measurement on 2026-12-14 while Alloy still collected metrics and traces: memory = max(peak × 3, 128Mi) rounded up to 64Mi; CPU = max(peak × 4, 100m) rounded to 50m. Exceptions: Go GC and Loki's WAL replay on restart are bursty, and 100m gets CFS-throttled until probes fail, so CPU is 300m to 500m; Grafana already sat close to 512Mi, so it gets 768Mi. The rule is provisional and has to be re-measured now that Alloy only collects logs.

| Variable | Default | Description |
|---|---|---|
| `lgtm_resources.loki` | `{requests: {cpu: 500m, memory: 640Mi}, limits: {cpu: 500m, memory: 640Mi}}` | Loki |
| `lgtm_resources.grafana` | `{requests: {cpu: 500m, memory: 768Mi}, limits: {cpu: 500m, memory: 768Mi}}` | Grafana |
| `lgtm_resources.alloy` | `{requests: {cpu: 300m, memory: 640Mi}, limits: {cpu: 300m, memory: 640Mi}}` | Alloy |
| `lgtm_resources.alloy_config_reloader` | `{requests: {cpu: 100m, memory: 128Mi}, limits: {cpu: 100m, memory: 128Mi}}` | The config reloader sidecar the Alloy chart injects; peak 12Mi, so it gets the floor |
| `lgtm_resources.grafana_sidecar` | `{requests: {cpu: 100m, memory: 128Mi}, limits: {cpu: 100m, memory: 128Mi}}` | Applied to each of Grafana's two sidecars (dashboards and alerts). Not measured; adjust after deployment |

## Ingestion limits

Loki only limits how long data is kept, not how much. The data shares a disk with containerd's images, and a full disk triggers DiskPressure and evictions, so ingestion is capped to stop a runaway source. Every number is a guess, more conservative than Loki's defaults; measure the real volume after deployment and adjust.

| Variable | Default | Description |
|---|---|---|
| `lgtm_limits.loki.ingestion_rate_mb` | `4` | Ingestion rate per second, in MB |
| `lgtm_limits.loki.ingestion_burst_size_mb` | `6` | Ingestion burst, in MB |
| `lgtm_limits.loki.per_stream_rate_limit` | `3MB` | Rate per stream, per second |
| `lgtm_limits.loki.per_stream_rate_limit_burst` | `15MB` | Burst per stream |

## Grafana

| Variable | Default | Description |
|---|---|---|
| `lgtm_grafana_secret` | `grafana-admin` | Secret with the Grafana admin user and password. Created with a random password only when it does not exist, see [`secrets.md`](secrets.md#grafana-admin-password) |
| `lgtm_grafana_dashboard_label` | `gh-self-runner/grafana-dashboard` | Label (value `"true"`) the dashboard sidecar picks ConfigMaps up by |
| `lgtm_grafana_alert_label` | `gh-self-runner/grafana-alert` | Label (value `"true"`) the alert sidecar picks ConfigMaps up by |
| `lgtm_grafana_folder_annotation` | `gh-self-runner/grafana-folder` | Annotation on a dashboard ConfigMap whose value is the Grafana folder title. The provider hard-codes no folder; otherwise Grafana would recreate it on every rescan and it could never be deleted |
| `lgtm_grafana_sidecar_role` | `grafana-sidecar` | Role the sidecars use to read ConfigMaps (get, list, watch on configmaps only, no secrets). `observability_fs` creates it; the chart only creates the RoleBinding |

The ConfigMaps and folder of the CI content itself are set in [`runner-pool.md`](runner-pool.md#grafana-content).
