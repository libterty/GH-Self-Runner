**English** | [繁體中文](./inventory.zh-TW.md)

# Inventory and host configuration

How an environment's inventory is laid out, where overrides go, and the host, k3s and version variables with their defaults. The defaults live in `group_vars/all/main.yml`, `k3s.yml` and `versions.yml`. Variables of the runner pool are in [`runner-pool.md`](runner-pool.md), those of the observability stack in [`observability.md`](observability.md), and credentials in [`secrets.md`](secrets.md). How the host and k3s use these values is in [`../spec/k3s-host.md`](../spec/k3s-host.md).

`tests/test_doc_config.py` checks every Variable, Default and `local` value on this page against `group_vars` and `inventories/local/group_vars/local.yml`.

## Files of an environment

Each environment is a directory under `inventories/`; its name is the `ENV` that every `make deploy-*` needs. Any directory that passes the [validity rules](../spec/k3s-host.md#what-makes-an-environment-valid) is an environment: its name matches `^[a-z][a-z0-9_]*$`, it has `group_vars/<env>.yml`, and the host is in the group `<env>`. The repository ships `local` (an arm64 OrbStack machine on a Mac, the only one deployed so far) and `server` (an example for a native amd64 host, not deployed yet). The steps to add one are in [Add an environment](../operations/deploy.md#add-an-environment).

| File | Under version control | What |
|---|---|---|
| `inventories/<env>/hosts.example.yml` | Yes | Example inventory. Copy it to `hosts.yml` and fill in the connection |
| `inventories/<env>/hosts.yml` | No | The real inventory: host name, `ansible_host`, `ansible_user`. The host must sit under the `<env>` group, or `group_vars/<env>.yml` does not apply; the preflight of `site.yml` and `deploy_runner.yml` stop when it is not |
| `inventories/<env>/host_vars/<host>.example.yml` | Yes | Example host_vars. Copy it to `<host>.yml`. Its name differs from the host name on purpose, so Ansible never loads it as real host_vars |
| `inventories/<env>/host_vars/<host>.yml` | No | Values for that host alone that should not be public, including the repository list (`github_runner_repos`) |
| `inventories/<env>/group_vars/<env>.yml` | Yes | Settings shared by the environment (host architecture, resources). No host addresses or user names |
| `inventories/<env>/ci-runner.vault` | No | The encrypted PATs, see [`secrets.md`](secrets.md) |

When `ENV` is missing, the environment does not exist, or `hosts.yml` or a filled-in host_vars file is missing, `make deploy-*` stops before calling Ansible and says what is missing.

## The repository list

The repositories the pool serves are private, so their names stay out of version control. `github_runner_repos` defaults to an empty list in `group_vars/all/github_runner.yml`, and each environment sets the real list in its host_vars file. For `local`, copy `inventories/local/host_vars/gh-self-runner-local.example.yml` to `gh-self-runner-local.yml` and replace the example entry:

```yaml
github_runner_repos:
  - name: <repo>                            # the repository name on GitHub, lowercase
    url: https://github.com/<owner>/<repo>  # repository level, not organization level
```

`roles/github_runner/tasks/validate.yml` stops `deploy_runner.yml` while the list is empty or an entry is invalid. Settings that name a repository go in the same file: a `repoMax` entry (copy the whole `github_runner_listener_settings` there, because Ansible does not merge dicts). The zero series of the alerts `ci-runner-listener-not-polling` and `ci-runner-demand-read-failing` are generated from this list at deployment, so adding a repository is this edit plus `make deploy-runner`; the full procedure is in [`../getting-started/onboard-a-repository.md`](../getting-started/onboard-a-repository.md#step-5--add-the-repository-to-the-list).

## Where overrides go

**Overrides of the defaults go in `inventories/<env>/group_vars/<env>.yml` or `inventories/<env>/host_vars/<host>.yml`, never in `all.vars` of `hosts.yml` or in `inventories/<env>/group_vars/all.yml`.** Both of those rank below `group_vars/all/` next to the playbook, so a value there is silently overridden by the default. `tests/test_inventories.py` runs a real ansible-core to confirm that the `local` values win over the defaults. Ansible does not merge dicts: to change one key of a dict, copy the whole dict. Details: [Where inventory values go](../spec/k3s-host.md#where-inventory-values-go).

## Host and directories

| Variable | Default | Description |
|---|---|---|
| `infra_deploy_dir` | `/var/lib/gh-self-runner` | Deploy directory on the host, owned by root: k3s `install.sh`, manifests, airgap tarballs, charts and helm |
| `infra_helm_path` | `{{ infra_deploy_dir }}/bin/helm` | This repository's own helm, kept off the host's shared `PATH` |
| `bundle_dir` | `{{ playbook_dir }}/bundle` | Where `bundle.yml` puts k3s, helm and the images on the Mac; `deploy_*.yml` copy them to the host from here |
| `infra_managed_by` | `gh-self-runner` | Value of the label `gh-self-runner/managed-by` on every object this repository installs |

## Architecture and versions

Every version is pinned. To upgrade one, change it, rebuild the bundle with `bundle.yml`, and rerun the matching `deploy_*.yml`.

| Variable | Default | Description |
|---|---|---|
| `host_arch` | `amd64` | CPU architecture of the host: decides which k3s, k3s airgap images and helm are installed. The preflight compares it with the host's real architecture and stops on a mismatch |
| `image_arch` | `amd64` | Platform the runner and tools images are built for, and the platform of the third-party digests in `images.yml`. Every environment stays on amd64; an arm64 host runs them through Rosetta. Changing it means re-pinning the digests and the Dockerfiles together |
| `bundle_host_archs` | `[amd64, arm64]` | Host architectures `bundle.yml` downloads k3s and helm for (it does not read the inventory). The preflight only accepts a `host_arch` from this list |
| `k3s_version` | `v1.37.3+k3s1` | k3s version. Upgrade only: `roles/k3s/tasks/check_version.yml` blocks a downgrade |
| `k3s_install_script_sha256` | `ed01f89fd977bf20ac1516bbebf8370bf3ddbaa55dac8aba610956a4c78cc00b` | sha256 of `install.sh` from the same k3s tag (it is not in the release checksum file). Recompute it when `k3s_version` changes |
| `k3s_binary_names` | `{amd64: k3s, arm64: k3s-arm64}` | k3s binary file name in the release, per architecture |
| `k3s_binary_name` | `{{ k3s_binary_names[host_arch] }}` | The binary name for this host |
| `helm_version` | `v4.3.2` | Version of this repository's helm (`infra_helm_path`) |

The chart versions of the observability stack are in [`observability.md`](observability.md#charts-and-images), and the runner version in [`runner-pool.md`](runner-pool.md#images).

## k3s

| Variable | Default | Description |
|---|---|---|
| `k3s_cluster_cidr` | `10.42.0.0/16` | Pod range. Must stay inside `10.0.0.0/8`, which runner egress blocks (`tests/test_github_runner.py`) |
| `k3s_service_cidr` | `10.43.0.0/16` | Service range, same rule |
| `k3s_memory_qos_enabled` | `true` | Turns on kubelet Memory QoS through a drop-in in `kubelet.conf.d`: memory near the limit is first slowed by cgroup v2 `memory.high` before `memory.max` OOM-kills it. Needs cgroup v2 on the host |
| `k3s_memory_throttling_factor` | `0.9` | `memory.high` = request + factor × (limit − request). Smaller slows a Pod earlier. A runner Pod (1Gi, 2Gi) gets about 1.9Gi |
| `k3s_memory_reservation_policy` | `None` | `None` writes no `memory.min` or `memory.low` and locks no memory |

## Overrides in `local`

`inventories/local/group_vars/local.yml` sizes everything for an 8-core machine with about 8 GiB of memory and about 17 GiB of free disk. When the machine size changes, recalculate these values.

| Variable | Value in `local` | Why |
|---|---|---|
| `host_arch` | `arm64` | The OrbStack machine is arm64; the images stay amd64 and run through Rosetta |
| `github_runner_max_runners` | `2` | Two runners at 2048Mi each take 4 GiB; there is no room for more |
| `github_runner_quota_cpu_millicores` | `4500` | 2 × 2000 + 200 + 300 |
| `github_runner_quota_memory_mib` | `4608` | 2 × 2048 + 256 + 256 |
| `github_runner_quota_pods` | `4` | 2 runners + listener + reconcile |
| `github_runner_quota_ephemeral_storage_requests_mib` | `4176` | 2 × 2048 + 64 + 16 |
| `github_runner_quota_ephemeral_storage_limits_mib` | `51392` | 2 × 25600 + 128 + 64. Larger than the disk: the 25Gi per-runner cap is in `pod.go`; when a job fills the disk, kubelet eviction handles it |
| `github_runner_listener_settings.capacityMin` | `1` | With a hard max of 2, a minimum of 2 would never move; starting at 1 shows `capacity_limit` going up |
| `github_runner_listener_settings.perRepoMax` | `2` | Only 2 slots exist; the default 3 would exceed the hard max and `validate.yml` would stop |
| `lgtm_resources.loki` | `{requests: {cpu: 500m, memory: 512Mi}, limits: {cpu: 500m, memory: 512Mi}}` | Alloy now only collects the pool's logs; cut to fit 8 GiB |
| `lgtm_resources.grafana` | `{requests: {cpu: 1000m, memory: 1536Mi}, limits: {cpu: 1000m, memory: 1536Mi}}` | 768Mi was OOMKilled on the first deploy: under Rosetta, loading the built-in plugins takes more memory. A guess, to adjust from real usage |
| `lgtm_resources.alloy` | `{requests: {cpu: 300m, memory: 512Mi}, limits: {cpu: 300m, memory: 512Mi}}` | Same as Loki |
| `lgtm_disk.loki` | `4Gi` | One repository's logs for 30 days are far below 4Gi |
| `lgtm_disk.grafana` | `1Gi` | Together with Loki, 5Gi of PVCs |
| `lgtm_min_free_gb` | `10` | 5Gi × 1.75, rounded up. The machine has about 17 GiB free |

Because Ansible does not merge dicts, `local.yml` repeats the whole of both dicts. `tests/test_inventories.py` confirms that the other keys of `github_runner_listener_settings` equal the defaults, and that `lgtm_resources` has every key of the defaults; the config reloader and the Grafana sidecars keep the default values.
