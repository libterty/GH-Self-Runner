**English** | [繁體中文](./deploy.zh-TW.md)

# Deploying and maintaining the host

For administrators who deploy, update or remove GH-Self-Runner from a Mac. You use a terminal, SSH, sudo and kubectl, and you have a clone of this repository on the Mac.

This page covers redeploying after a merge, rerunning one part, checking that a deployment took effect, kubelet Memory QoS, removal, and moving to another environment. The first deployment of a new host (tools, the OrbStack machine, the inventory, storing the PATs) is in the [quick start](../getting-started/quick-start.md). Day-to-day work on the shared pool (PATs, concurrency, fallback) is in [`runner-pool.md`](runner-pool.md), and symptoms and fixes are in [`troubleshooting.md`](troubleshooting.md). How the system works is in [`../spec/k3s-host.md`](../spec/k3s-host.md), [`../spec/observability.md`](../spec/observability.md) and [`../spec/ci-runner.md`](../spec/ci-runner.md).

**There is only the `local` environment (an arm64 OrbStack machine on a Mac).** On 2026-12-18 `make deploy-site ENV=local` ran on a clean machine to `failed=0`, and a second run changed only the two PAT Secrets (see [the k3s host verification status](../spec/k3s-host.md#verification-status)). Not verified yet: any deployment on a native amd64 host. The production host has not arrived; its environment will be added when it does.

## Before you start

Bundling and deploying both run on the Mac: Ansible reaches the host over SSH, copies the files in `bundle/` across and imports them into k3s. The host does not pull from any external registry and does not hold this repository.

```text
Mac (clone of the repository)                              Host (local: the OrbStack machine)
--------------------------------------------------------   ----------------------------------
make deploy-bundle (packs into bundle/)
make deploy-site-check ENV=local (dry run)            --SSH-->  read-only comparison
make deploy-site ENV=local                             --SSH-->  k3s -> observability -> shared pool
                                                                verify the deployment
```

| Rule | Why |
| --- | --- |
| `make deploy-bundle` takes no `ENV=` | It runs only on the Mac and reads no inventory |
| Every other `make deploy-*` and `make remove-runner` needs `ENV=local` | Without `ENV`, make prints `Specify an environment: …` with the available environments and runs no Ansible |
| Add `ANSIBLE_ARGS=-K` when sudo on the host asks for a password | `ssh gh-self-runner-arm64@orb 'sudo -n true && echo sudo-ok'` prints `sudo-ok` when it does not |
| Get into the host with `ssh gh-self-runner-arm64@orb` | The machine name is `ansible_user` in `inventories/local/hosts.yml` |

## Redeploy after a merge

Run these in the repository root on the Mac. Skip the PAT step: the PATs stored in `inventories/local/ci-runner.vault` are read on every deploy (to store or replace them, see [`runner-pool.md`](runner-pool.md#rotate-the-pats)).

### Step 1 — Build the bundle

Switch to the commit you are deploying (normally the merged `main`) and bundle:

```bash
git switch main && git pull --ff-only
make deploy-bundle
cat bundle/ci-runner-image bundle/ci-tools-image
```

The last `PLAY RECAP` shows `failed=0`, and the last two lines are `gh-self-runner-runner:<runner version>-<12 characters>` and `gh-self-runner-tools:<12 characters>`.

- The bundle holds k3s and helm, the Loki, Grafana and Alloy charts and images (saved by digest with skopeo), the runner and tools images (built from `images/` with docker buildx), and a `SHA256SUMS` file.
- k3s and helm are bundled for both amd64 and arm64 (`bundle/k3s/<arch>/`, `bundle/helm/<version>/linux-<arch>/`); the deploy picks the one matching the inventory's `host_arch`. The runner, tools and observability images are always amd64 (`image_arch`).
- Do not bundle with `--check`: `--check` skips every command, so nothing would be bundled.
- Docker Desktop must be running (for `docker buildx`). Files already downloaded are not fetched again; how long a first bundle takes has not been measured.

### Step 2 — Dry run

```bash
make deploy-site-check ENV=local
```

It ends with `failed=0`. A dry run does not read the encrypted PAT file, does not ask for PATs and creates no Secret. Read the next section before trusting it.

### Step 3 — Deploy

```bash
make deploy-site ENV=local
```

- When `inventories/local/ci-runner.vault` exists, make adds `--ask-vault-pass`, so the playbook asks `Vault password:` at the start, not after k3s and the observability stack are installed.
- Without the encrypted file, the shared pool part reads `CI_LISTENER_PAT` and `CI_PROBE_PAT` or prompts. Without a listener PAT it stops there; k3s and the observability stack installed before it are not affected. Add the PAT and run `make deploy-runner ENV=local`.
- The order is preflight, `deploy_k3s.yml`, `deploy_observability.yml`, `deploy_runner.yml`. Preflight only checks, and stops before touching the host when the inventory is not in `github_runner_environments`, the host is not in its environment's group, `host_arch` does not match the host's real architecture, `lgtm_min_free_gb` is not a number, or the data disk has less than `lgtm_min_free_gb` free. `make deploy-k3s` on its own has no preflight and does not check the architecture, so a first deployment always uses `make deploy-site`.

It ends with `failed=0`.

### Step 4 — Run it again

```bash
make deploy-site ENV=local
```

**The second run must report `changed=0` apart from the two PAT Secrets (server-side apply counts them as changed every time).** If anything else changed, stop and find the task that changed it (see [Host and k3s](troubleshooting.md#host-and-k3s)). Then check the result as in [Verify the deployment](#verify-the-deployment).

### What a dry run can verify

**A dry run that passes does not mean every step was checked.** How much it checks depends on the host:

| Host state | What the dry run checks |
| --- | --- |
| k3s not installed | Preflight (environment, the host in its environment's group, `host_arch` against the host's architecture, `lgtm_min_free_gb`, the data disk) and the k3s file comparison. Everything that needs the cluster is skipped with one `[WARNING] --check: …` line each: manifest differences, the images in containerd, the helm downgrade check, whether Grafana's admin password exists |
| Already deployed | Every manifest is compared with the cluster; with no setting changed, `changed=0`. A Loki, Grafana or Alloy release that would be installed or upgraded prints `--check: helm release <name> will install` (or `will upgrade`) and counts as changed |
| Any state | The helm install or upgrade itself is a command that `--check` skips. Whether new values work only shows in a real run |

When k3s is installed but its API does not answer, the dry run treats the cluster as missing and only warns, so a passing dry run does not mean the cluster is healthy. Details: [k3s host](../spec/k3s-host.md#what-dry-run-can-verify) and [observability](../spec/observability.md#what-dry-run-can-verify).

## Rerun one part

Each target needs `ENV=` and has a matching `-check` target for a dry run:

| Command | What it does | Requires |
| --- | --- | --- |
| `make deploy-k3s ENV=local` | Install or upgrade k3s and this repository's helm | A bundle |
| `make deploy-observability ENV=local` | Install or upgrade Loki, Grafana and Alloy | `deploy-k3s` has run: it first checks read-only that k3s is Ready and helm and the deploy directories exist, and stops otherwise |
| `make deploy-runner ENV=local` | Deploy or upgrade the shared pool and put the CI dashboard and alert rules into Grafana | `deploy-observability` has run (Grafana must have the dashboard and alert sidecars, or it stops before changing anything); PATs are read as in [Step 3 — Deploy](#step-3--deploy) |

## Verify the deployment

### Cluster objects

On the host (`ssh gh-self-runner-arm64@orb`):

```bash
sudo k3s kubectl get nodes -o wide
sudo k3s kubectl get pods -A
sudo /var/lib/gh-self-runner/bin/helm --kubeconfig /etc/rancher/k3s/k3s.yaml list -A
sudo k3s kubectl -n monitoring get configmap -l 'gh-self-runner/grafana-dashboard=true'
sudo k3s kubectl -n monitoring get configmap -l 'gh-self-runner/grafana-alert=true'
sudo k3s kubectl -n ci-runners get deploy,cronjob,pods
```

| Command | Healthy |
| --- | --- |
| `get nodes` | One node, `Ready`, version `k3s_version` from `group_vars/all/versions.yml` |
| `get pods -A` | The Pods in `kube-system`, `monitoring` and `ci-runners` are `Running` (`helm-install-*` are `Completed`). On `local` the Grafana Pod took about 5 minutes to become Ready on a cold start |
| `helm list -A` | `loki`, `grafana` and `alloy` are `deployed` |
| `get configmap -l …` | One `grafana-dashboard-ci-runner` for the dashboard label and one `grafana-alert-ci-runner` for the alert label (only after `deploy-runner` has run) |
| `ci-runners` | `ci-listener` is `1/1`; the `ci-probe` CronJob exists (not when no probe PAT was given) |

More detailed checks of the shared pool are in [`runner-pool.md`](runner-pool.md#check-health).

### Grafana

Grafana has no ingress; reach it from the Mac through SSH. On the host, start a port-forward:

```bash
sudo k3s kubectl -n monitoring port-forward svc/grafana 3000:80
```

In another terminal on the Mac:

```bash
ssh -N -L 3000:127.0.0.1:3000 gh-self-runner-arm64@orb
```

Open `http://127.0.0.1:3000` and sign in as `admin`. The password is in the Secret `grafana-admin` in `monitoring`; read it on the host:

```bash
sudo k3s kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d; echo
```

| Where | Healthy |
| --- | --- |
| **Dashboards → CI** | One "CI runner", marked provisioned |
| The `CI` folder under **Alerting → Alert rules** | "Runner cannot pick up jobs", "Probe is not running" and "Runner Pod cannot be scheduled" are Normal; "Job may be stuck (not implemented)" and "Queue time exceeds SLO" are Paused |
| **Explore**, Loki, query `{namespace="ci-runners"}` | The JSON events of the listener and the probe are listed |

The playbook generates Grafana's admin password inside the cluster on the first deploy; it never passes through the Mac or enters the repository. If the Secret is deleted, the next deploy generates a new one.

## Turn kubelet Memory QoS on or off

`k3s_memory_qos_enabled` (`group_vars/all/k3s.yml`, default `true`) makes `roles/k3s` write `/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/20-memory-qos.conf`, and the deploy restarts k3s. With it on:

- Every Burstable Pod gets `memory.high = request + 0.9 x (limit - request)` (the node's allocatable memory stands in when there is no limit). A Pod close to it is slowed down, but past `memory.max` it is still OOM-killed. A runner Pod (requests 1Gi, limits 2Gi) starts slowing at about 1.9Gi.
- Guaranteed Pods (Loki, Grafana, Alloy, the listener) are not affected.
- The host must use cgroup v2.

After deploying, check:

1. The kubelet picked up the setting. On the host, run `sudo k3s kubectl get --raw /api/v1/nodes/$(hostname)/proxy/configz`; `memoryThrottlingFactor` is 0.9.
2. Pick a Burstable Pod **created after the restart** and confirm its container cgroup has `memory.high`, lower than `memory.max`. `memory.high` is set on the container cgroup, not the pod cgroup, which keeps `memory.high=max`. A runner Pod lives only a few seconds, so the probe Pod is easier to catch; it gets the same formula. Containers that were running before the restart are not changed.

If the kubelet does not start or the node stays NotReady, turn it off as below. **Deploy nothing else until this is done.**

1. Add `k3s_memory_qos_enabled: false` to `inventories/local/host_vars/gh-self-runner-local.yml`.
2. Run `make deploy-k3s ENV=local`. It backs up `20-memory-qos.conf` as `20-memory-qos.conf.bak-<time>` (no `.conf` suffix, so the kubelet ignores it), deletes the original and restarts k3s.
3. On the host, confirm the kubelet is up:

   ```bash
   sudo systemctl is-active k3s
   sudo k3s kubectl get nodes
   ls /var/lib/rancher/k3s/agent/etc/kubelet.conf.d/
   ```

   It is done when `is-active` prints `active`, the node is `Ready` and the directory has no `20-memory-qos.conf`.

If Ansible itself cannot run (for example `Wait until the node is Ready` times out because k3s does not start), delete that file by hand on the host and run `sudo systemctl restart k3s`. Then still set the variable to `false` and rerun as above, or the next deploy writes the file back.

## Remove

Pick one by how much you want to remove.

### Remove only the shared pool

Follow [`runner-pool.md`](runner-pool.md#remove-everything). The core of it:

```bash
make remove-runner ENV=local
```

k3s and the observability stack are not affected.

### Remove the observability stack

There is no playbook for this; do it by hand on the host (not tested). Remove the shared pool first: `make remove-runner` also clears the CI dashboard, alert rules and `CI` folder from Grafana and must run while Grafana still exists, otherwise those alerts and the dashboard lose their target.

```bash
for release in alloy grafana loki; do
  sudo /var/lib/gh-self-runner/bin/helm --kubeconfig /etc/rancher/k3s/k3s.yaml uninstall "$release" -n monitoring
done
sudo k3s kubectl delete namespace monitoring --wait --timeout 300s
sudo rm -rf /var/lib/gh-self-runner-lgtm
```

Each `uninstall` prints `release "<name>" uninstalled`, and afterwards `sudo k3s kubectl get namespace monitoring` returns `NotFound`. The Loki and Grafana data are in PVCs and go with the namespace. The next `make deploy-observability ENV=local` installs from scratch, with a new Grafana admin password.

### Remove everything from the host

On `local`, the simplest way is to delete the OrbStack machine; k3s, the data and the PAT Secrets go with it:

```bash
orb delete gh-self-runner-arm64
```

Before that, do the GitHub steps of [removing the shared pool](runner-pool.md#remove-everything) (set `CI_SELF_HOSTED` to `false` in each served repository and delete the scale sets), or the scale sets stay on GitHub. `bundle/`, `inventories/local/hosts.yml`, `host_vars` and `ci-runner.vault` on the Mac are not affected and can be reused to rebuild the machine.

On a host you cannot delete (such as a future production host), the k3s install left `/usr/local/bin/k3s-uninstall.sh`, which stops k3s and deletes `/var/lib/rancher/k3s` (not tested in this repository). Then delete `/var/lib/gh-self-runner` and `/var/lib/gh-self-runner-lgtm`.

## Move to another environment

The production host has not arrived. When it does, add:

| Value | `local` | Production host |
| --- | --- | --- |
| `ENV=` | `local` | The new environment name (the directory name under `inventories/<env>/`) |
| Inventory | `inventories/local/hosts.yml`, `ansible_host: orb` | A new directory copied from the `local` examples, with `ansible_host` set to the host name or IP |
| Allowed environments | `github_runner_environments` in `group_vars/all/github_runner.yml` lists `local` | Add the new environment, or preflight and `deploy_runner.yml` stop |
| Host architecture | `host_arch: arm64` in `inventories/local/group_vars/local.yml` (amd64 images run through Rosetta) | Expected amd64, which is the default; otherwise override it in the new environment's `group_vars/<env>.yml` |
| Resources and quota | `inventories/local/group_vars/local.yml`: 2 runners, the quota recalculated for 2, smaller observability memory and PVCs, `lgtm_min_free_gb: 10` | Recalculate `github_runner_max_runners` and `github_runner_quota_*` from the host's CPU and memory, in the new environment's `group_vars/<env>.yml` |
| Encrypted PAT file | `inventories/local/ci-runner.vault` | Store a separate one with `make ci-pat-store FOR=both ENV=<env>` |
| Approval before deploying | Not needed | Rules to be set when the host arrives |

## Command reference

Details are in the sections above. Everything runs in the repository root on the Mac unless marked "host".

```bash
setopt interactive_comments 2>/dev/null || true
# Bundle (Redeploy after a merge)
make deploy-bundle
# Dry run
make deploy-site-check ENV=local
# Deploy; asks for the vault password when the encrypted file exists
make deploy-site ENV=local
# Rerun one part
make deploy-k3s ENV=local
make deploy-observability ENV=local
make deploy-runner ENV=local
# Get into the host
ssh gh-self-runner-arm64@orb
# Host: list every Pod (Verify the deployment)
sudo k3s kubectl get pods -A
# Host: port-forward Grafana; in another Mac terminal run ssh -N -L 3000:127.0.0.1:3000 gh-self-runner-arm64@orb
sudo k3s kubectl -n monitoring port-forward svc/grafana 3000:80
# Remove the shared pool (Remove)
make remove-runner ENV=local
# Remove the whole local machine (Remove)
orb delete gh-self-runner-arm64
```
