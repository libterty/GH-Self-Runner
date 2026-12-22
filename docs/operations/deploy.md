**English** | [繁體中文](./deploy.zh-TW.md)

# Deploying and maintaining the host

For administrators who deploy, update or remove GH-Self-Runner from a Mac. You use a terminal, SSH, sudo and kubectl, and you have a clone of this repository on the Mac.

This page covers redeploying after a merge, rerunning one part, checking that a deployment took effect, kubelet Memory QoS, removal, and adding an environment. The first deployment of a new host (tools, the OrbStack machine, the inventory, storing the PATs) is in the [quick start](../getting-started/quick-start.md). Day-to-day work on the shared pool (PATs, concurrency, fallback) is in [`runner-pool.md`](runner-pool.md), and symptoms and fixes are in [`troubleshooting.md`](troubleshooting.md). How the system works is in [`../spec/k3s-host.md`](../spec/k3s-host.md), [`../spec/observability.md`](../spec/observability.md) and [`../spec/ci-runner.md`](../spec/ci-runner.md).

**Of the environments this repository ships, only `local` (an arm64 OrbStack machine on a Mac) has been deployed; the commands below use it.** On 2026-12-18 `make deploy-site ENV=local` ran on a clean machine to `failed=0`, and a second run changed only the two PAT Secrets (see [the k3s host verification status](../spec/k3s-host.md#verification-status)). On a native amd64 host, only the shared pool has been deployed so far: on 2026-12-22 `make deploy-runner` onto an existing k3s cluster on Ubuntu 26.04 (see [the shared pool verification status](../spec/ci-runner.md#verified-on-a-native-amd64-host)). Not verified yet: `make deploy-site` on a native amd64 host. The repository also ships the example environment `server` for such a host, which has not been deployed; how to add an environment for your own host is in [Add an environment](#add-an-environment).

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

Run these in the repository root on the Mac. Skip the PAT step: the PATs stored in `inventories/local/ci-runner.vault` are read on every deploy (to store or replace them, see [`runner-pool.md`](runner-pool.md#rotate-the-pats)). When an environment moves from a version before v0.4.0, first follow [Upgrade to v0.4.0](runner-pool.md#upgrade-to-v040): the probe PAT has to be narrowed, and some variables are removed.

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
- The order is preflight, `deploy_k3s.yml`, `deploy_observability.yml`, `deploy_runner.yml`. Preflight only checks, and stops before touching the host when the inventory is not a [valid environment](#add-an-environment), the host is not in its environment's group, `host_arch` does not match the host's real architecture, `lgtm_min_free_gb` is not a number, or the data disk has less than `lgtm_min_free_gb` free. `make deploy-k3s` on its own has no preflight and does not check the architecture, so a first deployment always uses `make deploy-site`.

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
| `make deploy-runner ENV=local` | Deploy or upgrade the shared pool and put the CI dashboard and alert rules into Grafana | A reachable k3s and Grafana with the dashboard and alert sidecars (for example after `deploy-observability`; otherwise it stops before changing anything). It creates its own deploy directories, so `deploy-k3s` is not required; PATs are read as in [Step 3 — Deploy](#step-3--deploy) |

When `make deploy-k3s` installs or upgrades k3s on a host with AppArmor, also do the steps in [After the host's k3s changes](runner-pool.md#after-the-hosts-k3s-changes). A k3s upgrade that someone else makes on a shared cluster needs the same steps.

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
| `ci-runners` | `ci-listener` is `1/1`; the `ci-reconcile` CronJob exists (not when no probe PAT was given); there is no `ci-probe` CronJob |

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
| The `CI` folder under **Alerting → Alert rules** | "Listener is not polling", "Runner Pods keep failing", "Runner cannot pick up jobs", "Listener cannot read the queue", "Reconcile is not running" and "Runner Pod cannot be scheduled" are Normal; "Job may be stuck (not implemented)" and "Queue time exceeds SLO" are Paused |
| **Explore**, Loki, query `{namespace="ci-runners"}` | The JSON events of the listener and the reconcile are listed |

The playbook generates Grafana's admin password inside the cluster on the first deploy; it never passes through the Mac or enters the repository. If the Secret is deleted, the next deploy generates a new one.

## Turn kubelet Memory QoS on or off

`k3s_memory_qos_enabled` (`group_vars/all/k3s.yml`, default `true`) makes `roles/k3s` write `/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/20-memory-qos.conf`, and the deploy restarts k3s. With it on:

- Every Burstable Pod gets `memory.high = request + 0.9 x (limit - request)` (the node's allocatable memory stands in when there is no limit). A Pod close to it is slowed down, but past `memory.max` it is still OOM-killed. A runner Pod (requests 1Gi, limits 2Gi) starts slowing at about 1.9Gi.
- Guaranteed Pods (Loki, Grafana, Alloy, the listener) are not affected.
- The host must use cgroup v2.

After deploying, check:

1. The kubelet picked up the setting. On the host, run `sudo k3s kubectl get --raw /api/v1/nodes/$(hostname)/proxy/configz`; `memoryThrottlingFactor` is 0.9.
2. Pick a Burstable Pod **created after the restart** and confirm its container cgroup has `memory.high`, lower than `memory.max`. `memory.high` is set on the container cgroup, not the pod cgroup, which keeps `memory.high=max`. A runner Pod lives only as long as its job; the reconcile Pod, created every 5 minutes, is another candidate and gets the same formula. Containers that were running before the restart are not changed.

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

On a host you cannot delete (such as a future production host), use the `/usr/local/bin/k3s-uninstall.sh` that the k3s install left, with the steps below around it. Not verified: the steps come from reading the k3s `install.sh` pinned in `group_vars/all/versions.yml` (v1.37.3+k3s1) and have not been run in this repository.

The script stops k3s and deletes the k3s binary, its systemd unit, `/etc/rancher/k3s`, `/var/lib/rancher/k3s`, `/var/lib/kubelet` and `/run/k3s`. It differs from what you might expect in two ways:

- It deletes `/usr/local/bin/kubectl`, `crictl` and `ctr` whenever they are symlinks, wherever they point. The install created them only where the command did not exist yet, so on a machine where `kubectl` was already a symlink to another tool (for example Docker Desktop's), the uninstall breaks that tool. Setting `INSTALL_K3S_SYMLINK=skip` at install time does not help: it only stops the install from creating the links, and the uninstall still deletes any symlink at those paths.
- It leaves `/etc/rancher/node` (the k3s node password) and the empty directories `/etc/rancher` and `/var/lib/rancher`.

1. Remove the shared pool first as in [`runner-pool.md`](runner-pool.md#remove-everything), including `make remove-runner ENV=<env>` and the GitHub steps. Besides warning about the scale sets, `make remove-runner` unloads and deletes the AppArmor profile `/etc/apparmor.d/gh-self-runner-runner`, and deletes `/etc/apparmor.d/ci-runner` that an older version left on the host. The k3s uninstall touches neither.
2. On the host, check where the three commands point:

   ```bash
   for cmd in kubectl crictl ctr; do printf '%s -> %s\n' "/usr/local/bin/$cmd" "$(readlink "/usr/local/bin/$cmd")"; done
   ```

   A link the k3s install created prints `-> k3s`. Nothing after `->` means the path is not a symlink (a regular file, or missing), and the uninstall leaves it alone.
3. Move aside every symlink that does not point to `k3s`. First make sure no `.keep` file is in the way:

   ```bash
   for f in /usr/local/bin/kubectl.keep /usr/local/bin/crictl.keep /usr/local/bin/ctr.keep; do
     if [ -e "$f" ] || [ -L "$f" ]; then echo "stop: $f already exists"; fi
   done
   ```

   If this prints any `stop:` line, a `.keep` file from an earlier attempt or another tool is there, and moving would overwrite it. Do not go on: look at it with `ls -la`, put it back under its original name or move it somewhere else, and run the check again until it prints nothing. Then move the links; the second block writes the paths it moved to `/var/tmp/k3s-moved-links`:

   ```bash
   : > /var/tmp/k3s-moved-links
   for cmd in kubectl crictl ctr; do
     f="/usr/local/bin/$cmd"
     if [ -L "$f" ] && [ "$(readlink "$f")" != k3s ]; then sudo mv "$f" "$f.keep" && echo "$f" >> /var/tmp/k3s-moved-links && echo "moved $f"; fi
   done
   ```

   It prints `moved <path>` for each link it moved, and nothing when all three belong to k3s (the list file is then empty).
4. Run the uninstall:

   ```bash
   sudo /usr/local/bin/k3s-uninstall.sh
   ```

   It prints every command it runs and exits 0; afterwards `ls /usr/local/bin/k3s /usr/local/bin/k3s-uninstall.sh` reports `No such file or directory` for both. If it prints `Additional k3s services installed, skipping uninstall of k3s`, the host runs another k3s service; stop and find out what it is before you go on.
5. Put back only the links step 3 moved, from the list it wrote:

   ```bash
   while read -r f; do sudo mv "$f.keep" "$f" && echo "restored $f"; done < /var/tmp/k3s-moved-links
   rm /var/tmp/k3s-moved-links
   ```

   It prints `restored <path>` for each link in the list (nothing when the list was empty), and `ls -la /usr/local/bin/kubectl` shows the original target again.
6. Delete what the uninstall leaves and the deployment's own directories:

   ```bash
   sudo rm -rf /etc/rancher/node /var/lib/gh-self-runner /var/lib/gh-self-runner-lgtm
   sudo rmdir /etc/rancher /var/lib/rancher
   ```

   `rmdir` prints nothing when both were empty. If it says `Directory not empty`, something other than k3s uses that directory; leave it.

## Add an environment

An environment is a directory `inventories/<env>/` of this repository. There is no list to add it to: preflight of `make deploy-site` and the start of `make deploy-runner` accept the directory when its name matches `^[a-z][a-z0-9_]*$`, `inventories/<env>/group_vars/<env>.yml` exists, and the host is in the group `<env>` (see [What makes an environment valid](../spec/k3s-host.md#what-makes-an-environment-valid)). Adding one changes no tracked file outside `inventories/<env>/`.

The repository ships two environments:

| Environment | Machine | Deployed |
| --- | --- | --- |
| `local` | arm64 OrbStack machine on a Mac, 2 runners | Yes, the only environment verified on a real machine |
| `server` | Example for a native amd64 host with 8 vCPU, 16 GiB of memory and 100 GB of disk, 4 runners | No, not deployed to any host yet |

Start from `server` for a Linux host. The steps below use `NEW_ENV` for the new environment's name; set it first, for example `NEW_ENV=build1`. The name starts with a lowercase letter, then lowercase letters, digits or `_`; a hyphen is not allowed.

Note: deploying to a production host needs the maintainer's approval first; the rules will be set when that host arrives. A test machine of your own does not need it.

### Step 1 — Copy the example environment

```bash
cp -R inventories/server "inventories/$NEW_ENV"
mv "inventories/$NEW_ENV/group_vars/server.yml" "inventories/$NEW_ENV/group_vars/$NEW_ENV.yml"
ls -R "inventories/$NEW_ENV"
```

The listing shows `hosts.example.yml`, `group_vars/<env>.yml` and `host_vars/gh-self-runner-server.example.yml`. If your own `inventories/server/` had a `hosts.yml`, `host_vars/*.yml` or `ci-runner.vault`, they were copied too; delete them from the new directory and keep only the example files and `group_vars/<env>.yml`.

### Step 2 — Fill in the host

1. In `inventories/<env>/hosts.example.yml`, rename the group `server:` under `children:` to `<env>:`. When you rename the host `gh-self-runner-server`, rename the `host_vars/` example file to match.
2. Copy the examples to the files Ansible reads (neither is tracked by git). The commands keep the host name `gh-self-runner-server`; if you renamed the host, use the new name in both `host_vars/` file names:

   ```bash
   cp "inventories/$NEW_ENV/hosts.example.yml" "inventories/$NEW_ENV/hosts.yml"
   cp "inventories/$NEW_ENV/host_vars/gh-self-runner-server.example.yml" "inventories/$NEW_ENV/host_vars/gh-self-runner-server.yml"
   ```

3. In `hosts.yml`, set `ansible_host` to the host name or IP and `ansible_user` to an admin user with sudo. Give the host a stable IPv4 address (a static address or a DHCP reservation): the deploy writes the node's IPv4 address into the listener's NetworkPolicy and `kubeletUrl`, so after the address changes you have to rerun `make deploy-runner ENV="$NEW_ENV"`. See [Host prerequisites](../spec/k3s-host.md#host-prerequisites).
4. In `host_vars/<host>.yml`, list the repositories the pool serves in `github_runner_repos` (see [the repository list](../configuration/inventory.md#the-repository-list)).

### Step 3 — Size the pool for the machine

`group_vars/<env>.yml` copied from `server` is sized for 8 vCPU, 16 GiB and 100 GB. For any other size, choose the runner count `N` and recalculate every value below. Each runner has limits of 2 CPU and 2048 MiB.

| Value in `group_vars/<env>.yml` | Formula | `server` (N = 4) |
| --- | --- | --- |
| `github_runner_max_runners` | N | 4 |
| `github_runner_quota_cpu_millicores` | N x 2000 + 200 + 300 | 8500 |
| `github_runner_quota_memory_mib` | N x 2048 + 256 + 256 | 8704 |
| `github_runner_quota_pods` | N + 2 | 6 |
| `github_runner_quota_ephemeral_storage_requests_mib` | N x 2048 + 64 + 16 | 8272 |
| `github_runner_quota_ephemeral_storage_limits_mib` | N x 25600 + 128 + 64 | 102592 |

- Memory: about 1536 MiB for the system and k3s, plus 2432 MiB for the observability stack at the defaults, plus 512 MiB for the listener and the reconcile, plus N x 2048 MiB must fit in the host's memory with some headroom. `server` totals about 12672 MiB of 16384.
- `perRepoMax` (default 3) must be at most N. When N is smaller, copy the whole `github_runner_listener_settings` from `group_vars/all/github_runner.yml` into `group_vars/<env>.yml` and lower `perRepoMax` there (Ansible does not merge dicts; `inventories/local/group_vars/local.yml` does this).
- An arm64 host needs `host_arch: arm64`; amd64 is the default.
- Update the sizing comments at the top of the file so they describe this machine.

`validate.yml` checks the same sums before it changes anything, and stops at `Stop when the pool does not fit in the quota`, `Stop when the pool exceeds the Pod count of the quota` or `Check the per-repo slot caps` when a value does not fit.

### Step 4 — Store the PATs

```bash
make ci-pat-store FOR=both ENV="$NEW_ENV"
```

It asks for each PAT and the vault password without echo, and writes `inventories/<env>/ci-runner.vault`. The file is not tracked by git; back it up separately. The permissions each PAT needs are in [Permissions of the two PATs](runner-pool.md#permissions-of-the-two-pats).

### Step 5 — Dry run, then deploy

```bash
make deploy-site-check ENV="$NEW_ENV"
make deploy-site ENV="$NEW_ENV"
```

Both end with `failed=0`. When preflight stops at one of the environment checks, the message ends with `Valid environments here:` and the environments it found; the fixes are in [`troubleshooting.md`](troubleshooting.md#preflight). Then [verify the deployment](#verify-the-deployment).

### Step 6 — Decide whether to commit it

`hosts.yml`, `host_vars/<host>.yml` and `ci-runner.vault` are never committed. Committing `group_vars/<env>.yml` and the example files is your choice. The environment tests of `make check` only consider environments tracked by git, so an untracked environment is not sized or compared with `EXPECTED_ENVIRONMENTS`. `make check` still parses every YAML file under `inventories/` and runs `ansible-check` on every `hosts.example.yml` it finds, so a broken file in an untracked environment can still fail it. To commit one, also add its name to `EXPECTED_ENVIRONMENTS` and its machine size to `MACHINES` in `tests/test_inventories.py`; the tests then check its quota sums, Pod count, `perRepoMax`, memory and disk, and fail until both are added.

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
