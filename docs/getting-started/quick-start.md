**English** | [繁體中文](./quick-start.zh-TW.md)

# Quick start

Deploy k3s, the observability stack (Loki, Grafana, Alloy) and the shared runner pool from the Mac to the `local` environment, an arm64 OrbStack machine on the Mac. Every command runs on the Mac from the root of this repository unless a step says otherwise. This flow ran end to end on a clean `local` machine on 2026-12-18 ([what was verified](../spec/ci-runner.md#verified-on-local)). Rerunning one part, kubelet Memory QoS, removal and moving to another host are in [`../operations/deploy.md`](../operations/deploy.md).

```text
Mac (clone of this repository)                         Host (local: the OrbStack machine)
-----------------------------------------------------   ----------------------------------
make deploy-bundle             (Step 2, into bundle/)
make ci-pat-store FOR=both     (Step 3, once)
make deploy-site-check ENV=local (Step 4)    --SSH-->  read-only comparison
make deploy-site ENV=local     (Step 5)      --SSH-->  preflight -> k3s -> observability -> shared pool
                                                        verify (Step 6)
```

## Prerequisites

Everything in [`requirements.md`](requirements.md), then:

1. Check the tools and install the dependencies (this also enables the pre-commit hook):

   ```bash
   make doctor
   make install
   ```

   `make doctor` ends with `All required tools are installed.`
2. Create the OrbStack machine. The name must match `ansible_user` in `inventories/local/hosts.example.yml`:

   ```bash
   orb create --arch arm64 ubuntu:noble gh-self-runner-arm64
   ssh gh-self-runner-arm64@orb 'uname -m && sudo -n true && echo sudo-ok'
   ```

   It prints `aarch64` and `sudo-ok`. Without `sudo-ok`, sudo asks for a password and every `make deploy-*` below needs `ANSIBLE_ARGS=-K`.

## Step 1 — Prepare the inventory

1. Copy the examples. The real files are not committed to git:

   ```bash
   cp inventories/local/hosts.example.yml inventories/local/hosts.yml
   cp inventories/local/host_vars/gh-self-runner-local.example.yml inventories/local/host_vars/gh-self-runner-local.yml
   ```

   In `gh-self-runner-local.yml`, replace the example entry of `github_runner_repos` with the private repositories the pool should serve, as in [the repository list](../configuration/inventory.md#the-repository-list); deploying the pool stops while the list is empty. If your machine is not named `gh-self-runner-arm64`, change `ansible_user` in `hosts.yml`. Keep the host under `all.children.local.hosts`: the `local` settings in `inventories/local/group_vars/local.yml` only apply to hosts in that group, and preflight stops otherwise. **Put overrides in `host_vars/gh-self-runner-local.yml`, never in `all.vars` of `hosts.yml` or in `inventories/local/group_vars/all.yml`: both rank below the defaults in `group_vars/all/` and are silently overridden** ([where inventory values go](../spec/k3s-host.md#where-inventory-values-go)).
2. Confirm that Ansible can connect:

   ```bash
   uvx --from ansible-core==2.22.1 ansible -i inventories/local/hosts.yml all -m ping
   ```

   It prints `"ping": "pong"`.

## Step 2 — Build the bundle

Switch to the commit you want to deploy (normally the merged `main`) and bundle. Docker Desktop must be running.

```bash
git switch main && git pull --ff-only
make deploy-bundle
cat bundle/ci-runner-image bundle/ci-tools-image
```

The `PLAY RECAP` shows `failed=0`, and the last two lines are `gh-self-runner-runner:<runner version>-<12 characters>` and `gh-self-runner-tools:<12 characters>`.

- `make deploy-bundle` takes no `ENV=`: it runs only on the Mac, bundles k3s and helm for both amd64 and arm64, and the deployment picks the one matching `host_arch`. The runner, tools and observability images are always amd64.
- There is no dry-run for bundling: `--check` skips every command, so nothing would be bundled.
- The first run downloads k3s, the charts and the images; how long it takes has not been measured. Files already downloaded are not fetched again.

What goes into `bundle/` is described in [`../spec/k3s-host.md`](../spec/k3s-host.md#bundling).

## Step 3 — Store the PATs

The listener and the reconcile job each need a fine-grained PAT ([which permissions](requirements.md#github)); the reconcile's is stored under the name `probe`. Store them once in an encrypted file; every later deployment reads them from there:

```bash
make ci-pat-store FOR=both
```

It asks for the PAT (input is hidden), then for a vault password; the first time it asks for the password twice, and it must be at least 20 characters. On success it prints `Stored the listener, probe PAT in inventories/local/ci-runner.vault. …`. `FOR=both` stores the same value for both; to store two different PATs, run `FOR=listener` and then `FOR=probe`.

Confirm that the file is encrypted and ignored by git:

```bash
head -1 inventories/local/ci-runner.vault
git check-ignore inventories/local/ci-runner.vault
```

The first line is `$ANSIBLE_VAULT;1.1;AES256` and the second command prints the path. **Back the file up outside the repository; the vault password exists only on your side, and without either you have to create new PATs.**

You can skip the encrypted file: set `CI_LISTENER_PAT` and `CI_PROBE_PAT` before deploying, or wait for the prompt when the deployment reaches the shared pool. Details are in [`../operations/runner-pool.md`](../operations/runner-pool.md#how-the-deploy-gets-the-pats).

## Step 4 — Dry run

```bash
make deploy-site-check ENV=local
```

It ends with `failed=0`. The dry run does not read the encrypted file, asks for no PAT and creates no Secret.

**A passing dry run does not mean every step was checked.** On a machine without k3s, only preflight and the k3s file comparison run; every part that needs the cluster is skipped with a `[WARNING] --check: …` line. Helm installs and upgrades are always skipped by `--check`. What each host state can verify is in [`../spec/k3s-host.md`](../spec/k3s-host.md#what-dry-run-can-verify).

## Step 5 — Deploy

```bash
make deploy-site ENV=local
```

- When `inventories/local/ci-runner.vault` exists, it asks `Vault password:` right at the start.
- The order is preflight → `deploy_k3s.yml` → `deploy_observability.yml` → `deploy_runner.yml`. Preflight only checks: the environment, the host's group, the real architecture against `host_arch`, and the free disk. It stops before anything on the host changes. Always use `make deploy-site` for a first deployment; `make deploy-k3s` alone skips preflight.
- Without a listener PAT the run stops at the shared pool. k3s and the observability stack stay installed; provide the PAT and run `make deploy-runner ENV=local`.

It ends with `failed=0`. Run it a second time right away:

```bash
make deploy-site ENV=local
```

**The second run must show `changed=0` apart from the two PAT Secrets (server-side apply always reports them as changed).** Anything else changing means a task is not idempotent: stop and check which one, using [`../operations/troubleshooting.md`](../operations/troubleshooting.md#find-your-symptom).

## Step 6 — Verify

1. On the host (`ssh gh-self-runner-arm64@orb`):

   ```bash
   sudo k3s kubectl get nodes -o wide
   sudo k3s kubectl get pods -A
   sudo /var/lib/gh-self-runner/bin/helm --kubeconfig /etc/rancher/k3s/k3s.yaml list -A
   sudo k3s kubectl -n ci-runners get deploy,cronjob,pods
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener | grep '"event":"reconciled"'
   ```

   | Command | Healthy |
   |---|---|
   | `get nodes` | One node, `Ready`, at `k3s_version` from `group_vars/all/versions.yml` |
   | `get pods -A` | Pods in `kube-system`, `monitoring` and `ci-runners` are `Running` (`helm-install-*` are `Completed`) |
   | `helm list -A` | `loki`, `grafana` and `alloy` are `deployed` |
   | `ci-runners` | `ci-listener` is `1/1`; the `ci-reconcile` CronJob exists (it is missing when no probe PAT was given) |
   | `reconciled` | One line per scale set: `<repo>-push` and `<repo>-pr` for each repository in `github_runner_repos` |

2. Open Grafana. It has no ingress: start a port-forward on the host, and tunnel to it from a second terminal on the Mac:

   ```bash
   sudo k3s kubectl -n monitoring port-forward svc/grafana 3000:80
   ```

   ```bash
   ssh -N -L 3000:127.0.0.1:3000 gh-self-runner-arm64@orb
   ```

   Open `http://127.0.0.1:3000` and log in as `admin`. The password is generated in the cluster on the first deployment; read it on the host:

   ```bash
   sudo k3s kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d; echo
   ```

   | Where | Healthy |
   |---|---|
   | **Dashboards → CI** | One dashboard, "CI runner", marked as provisioned |
   | **Alerting → Alert rules**, folder `CI` | "Listener is not polling", "Runner Pods keep failing", "Runner cannot pick up jobs", "Listener cannot read the queue", "Reconcile is not running" and "Runner Pod cannot be scheduled" are Normal; "Job may be stuck (not implemented)" and "Queue time exceeds SLO" are Paused |
   | **Explore**, Loki, `{namespace="ci-runners"}` | JSON events from the listener and the reconcile |

The full health check of the pool (events, slots, reconcile runs, quota) is in [`../operations/runner-pool.md`](../operations/runner-pool.md#check-health).

## Next steps

- [`onboard-a-repository.md`](onboard-a-repository.md): move a repository's CI onto the pool. Until a repository sets `CI_SELF_HOSTED` to `true`, its jobs keep running on `ubuntu-latest`.
- [`../operations/deploy.md`](../operations/deploy.md): rerun one part, kubelet Memory QoS, removal, moving to another host, and fixing a failed deployment.
- [`../operations/runner-pool.md`](../operations/runner-pool.md): day-to-day operation of the pool: concurrency, upgrades, rotating PATs, falling back to GitHub-hosted.
- [`../concepts/architecture.md`](../concepts/architecture.md): how the pool works.
