**English** | [繁體中文](./requirements.zh-TW.md)

# Requirements

What you need before the first deployment: tools on the Mac, a Linux host that the Mac reaches over SSH, and on GitHub a private repository to serve plus two fine-grained PATs. Everything is bundled and deployed from the Mac; the host never pulls from a registry and never holds a clone of this repository. When everything below is in place, continue with [`quick-start.md`](quick-start.md).

## Tools on the Mac

`make doctor` checks these tools and prints an install command for anything missing. It installs nothing itself.

```bash
make doctor
```

The last line is `All required tools are installed.`; the command exits with 1 when a tool in the first group is missing.

| Group | Tools | Used for |
|---|---|---|
| Development (required) | git, uv, helm, shellcheck, go, node (rulesync runs through `npx`), docker with buildx | `make check`; helm and docker buildx are also needed for bundling |
| Deployment | skopeo, python3, orb (OrbStack) | Bundling and deploying. A missing tool here is reported as `[missing]` but does not change the exit code |

- Ansible is not installed by hand: every `make deploy-*` runs ansible-core 2.22.1 through `uvx`, pinned in the `Makefile`.
- `make ci-pat-store` runs ansible-core's VaultLib in a temporary uv environment with Python 3.13 or later; uv fetches that Python when the Mac does not have it.
- Docker Desktop must be running while you bundle: the runner and tools images are built with `docker buildx`. `make doctor` prints a `[warn]` line when docker is installed but the daemon is not running.
- OrbStack is only needed for the `local` environment.

## The host

Of the environments this repository ships, only `local` has been deployed: an arm64 OrbStack machine on the Mac running Ubuntu 24.04 (`ubuntu:noble`). It runs the amd64 runner, tools and observability images through Rosetta. The repository also ships `server`, an example environment for a native amd64 host with 8 vCPU, 16 GiB of memory and 100 GB of disk, which has not been deployed. On a native amd64 Ubuntu 26.04 host, only the shared pool has been deployed, onto a k3s cluster another tool installed ([verification](../spec/ci-runner.md#verified-on-a-native-amd64-host)); how to add an environment for a new host is in [`../operations/deploy.md`](../operations/deploy.md#add-an-environment).

| Item | Why | When it is missing |
|---|---|---|
| An account that the Mac can log in to over SSH | Every playbook connects over SSH | Cannot connect |
| sudo | Every `deploy_*.yml` uses `become` | Add `ANSIBLE_ARGS=-K` when sudo asks for a password |
| `python3` | Ansible modules and the disk check before the observability stack is installed | Stops at the first task that needs Python |
| cgroup v2 | kubelet Memory QoS | `memory.high` is not written |
| Outbound access to `api.github.com` | The private-repository check in `deploy_runner.yml`; the listener and the reconcile only open outbound connections to GitHub | Stops at that check |
| A stable IPv4 address (a static address or a DHCP reservation), or rerun `make deploy-runner` after it changes | The deploy writes the node's IPv4 address into the listener's NetworkPolicy and `kubeletUrl` | Nothing reports the change. The listener cannot read node usage and starts only `capacityMin` runners; runner Pods may not be created at all (Not verified). See [`troubleshooting.md`](../operations/troubleshooting.md#queueing-or-wrong-concurrency) |
| Architecture matching `host_arch` | Preflight compares the real architecture with `host_arch` (default `amd64`; `local` sets `arm64`) | Preflight stops and prints both values |
| Free disk for the observability data | The filesystem holding the local-path directory needs at least `lgtm_min_free_gb` GB free (default 25; `local` sets 10) | Stops before Loki and Grafana are installed |

The `local` machine gets its address from OrbStack by DHCP (`ip -4 addr show eth0` on it marks the address `dynamic`), so the stable-address row applies there too.

The `local` numbers in `inventories/local/group_vars/local.yml` assume the machine measured in Phase 0: 8 cores, about 8 GiB of memory and about 17 GiB of free disk, which fits 2 runners. A smaller machine needs those numbers recalculated. The full host contract is in [`../spec/k3s-host.md`](../spec/k3s-host.md#host-prerequisites).

## GitHub

| Item | Requirement |
|---|---|
| Served repository | **Private and not forkable.** A fork pull request on a public repository could run any code in a runner Pod. Deployment stops when it can read the repository without credentials, which means it is public |
| Actions secrets | None at repository or environment level for a served repository; deployment does not check this |
| Repository admin | Needed to create the PATs with access to the repository, to set the `CI_SELF_HOSTED` variable and to delete scale sets |
| Two fine-grained PATs | One for the listener and one for the reconcile (stored as the probe PAT), see below |

| PAT | Permissions | Repository access |
|---|---|---|
| Listener | Administration: Read and write; Actions: Read-only | Only the served repositories |
| Probe (used by the reconcile) | Actions: Read-only; Metadata: Read-only | Only the served repositories |

Create both under **Settings → Developer settings → Personal access tokens → Fine-grained tokens** on an account that is admin of the served repositories. How they are stored and handed to a deployment is in [`../operations/runner-pool.md`](../operations/runner-pool.md#store-a-pat-in-the-encrypted-file); the security model behind them is in [`../spec/ci-runner.md`](../spec/ci-runner.md#where-the-pats-come-from).

## Next steps

- [`quick-start.md`](quick-start.md): deploy k3s, the observability stack and the shared pool to the `local` machine.
- [`onboard-a-repository.md`](onboard-a-repository.md): move a repository's CI onto the shared pool.
