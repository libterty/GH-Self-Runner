**English** | [繁體中文](./README.zh-TW.md)

# GH-Self-Runner

A shared pool of self-hosted GitHub Actions runners on a single Linux host. From a Mac, Ansible installs k3s on the host over SSH, deploys a listener, one-job runner Pods and an availability probe into the `ci-runners` namespace, and adds Alloy, Loki and Grafana to collect the pool's events and show its alerts and dashboard. Images are bundled on the Mac and imported into k3s airgap-style, so the host never pulls from a registry.

The listener is written in this repository (`ci-scheduler/`). It uses GitHub's official `actions/scaleset` client to register two scale sets for each served repository (`<repo>-push` and `<repo>-pr`) and hands out slots based on node usage and a cap per repository. Each job gets its own runner Pod, which runs that one job and is then deleted. The Python in this repository is tests and tooling only; there is no application.

![The CI runner dashboard in Grafana over 50 minutes: job queue time p95 around 50 seconds by event type and priority, one repository's held slots moving between 0, 1 and 2 against its cap of 2, a probe success rate of 100%, and the probe's queue seconds](docs/images/dashboard.png)

Four panels of the `CI runner` dashboard on the `local` environment, 2026-12-19 22:45 to 23:35 (UTC+8). The repository name is replaced with `example/repo`.

## Why not actions-runner-controller?

[actions-runner-controller](https://github.com/actions/actions-runner-controller) (ARC) is GitHub's general-purpose way to run self-hosted runners on Kubernetes, and the one GitHub supports. GH-Self-Runner is narrower: one Linux host with no registry access, and several repositories that share a small set of slots with an order between them.

| | ARC (runner scale sets) | GH-Self-Runner |
|---|---|---|
| Where it runs | A Kubernetes cluster you run; installed with Helm | One Linux host (amd64 or arm64); Ansible installs k3s on it from a Mac over SSH |
| Images | Charts and images from `ghcr.io`; images can be copied to a private registry | k3s, helm, charts and images bundled and checksummed on the Mac and imported; every Pod uses `imagePullPolicy: Never` |
| Scope | Repository, organization or enterprise scale sets; runner groups | Repository only; two scale sets per repository (`<repo>-push`, `<repo>-pr`) |
| Concurrency limits | `minRunners` and `maxRunners` per scale set; no limit across scale sets is described | One hard max for the whole pool (default 20) plus a cap per repository (`perRepoMax`, default 3) |
| Order between jobs | No priority between scale sets is described | Push and `workflow_dispatch` jobs before pull request jobs; a pull request job queued longer than `maxWait` (15 minutes) goes first |
| What drives capacity | Queued jobs | Queued jobs, within a slot limit that moves every 30 seconds with the node's memory and CPU usage |
| Runner Pod | Ephemeral; `dind` (privileged) or `kubernetes` mode for `container:` and `services:` jobs | One job per Pod; non-root, no capabilities, no Kubernetes credentials, public internet only; **no docker**, so `container:` and `services:` jobs stay on GitHub-hosted runners |
| GitHub credentials | GitHub App, classic PAT or fine-grained PAT, in a Kubernetes Secret | Two fine-grained PATs, encrypted with ansible-vault on the administrator's Mac and sent over SSH at deploy time |
| Monitoring | Prometheus metrics from the controller and listeners; dashboards and alerts are yours to build | A probe every 5 minutes, JSON events in Loki, and a Grafana dashboard and alert rules deployed with the pool |
| Falling back to GitHub-hosted | Not part of ARC | Set the repository variable `CI_SELF_HOSTED`; no pull request, no cluster change |
| Support and license | GitHub supports the latest runner scale set release; Apache-2.0 | Community project; MIT |

Use ARC instead if you already run a Kubernetes cluster, need organization or enterprise scale sets, need docker, `container:` or `services:` jobs, or want a setup that GitHub Support covers. The ARC column follows GitHub's docs as of 2026-12-20: [Actions Runner Controller](https://docs.github.com/en/actions/concepts/runners/actions-runner-controller), [Deploying runner scale sets](https://docs.github.com/en/actions/tutorials/use-actions-runner-controller/deploy-runner-scale-sets), [Authenticating ARC to the GitHub API](https://docs.github.com/en/actions/tutorials/use-actions-runner-controller/authenticate-to-the-api) and [Support for ARC](https://docs.github.com/en/actions/concepts/runners/support-for-arc). Why this project has its own listener instead is in [`docs/adr/0003-own-listener-with-two-repo-level-scale-sets.md`](docs/adr/0003-own-listener-with-two-repo-level-scale-sets.md).

## Features

- **One pool for several repositories.** All served repositories share one set of slots. Push jobs come before pull request jobs, pull requests do not wait forever, and no repository can take more than its cap.
- **Capacity follows the host.** The listener reads node usage from the kubelet every 30 seconds and moves the slot limit between a minimum and a hard max.
- **One job per runner Pod.** Runner Pods run as non-root with no capabilities and no Kubernetes credentials, and can reach only the public internet: not the cluster, the host or the LAN. An admission policy locks the Pod template the listener may create.
- **Opt in with one switch.** A served repository moves between the pool and GitHub-hosted runners by setting its `CI_SELF_HOSTED` repository variable. Falling back needs no pull request and does not touch the cluster.
- **Airgapped host.** k3s, helm, charts and images are bundled and checksummed on the Mac. Every Pod uses `imagePullPolicy: Never`.
- **Alerts and dashboard.** A probe checks every 5 minutes that each repository can still get a job onto a runner, and skips repositories where real jobs just ran. Queue time, probe results and slots are JSON events on stdout that Grafana reads from Loki.
- **PATs stay out of the repository.** The two fine-grained PATs are encrypted with ansible-vault in a file that lives only on the administrator's Mac. At deploy time they are decrypted on the Mac and sent over SSH; they are never written to a file on the host.

## Architecture

![Architecture: bundled on the Mac and deployed over SSH to k3s on the host; the listener, runner Pods and probe all connect out to GitHub; Pod logs go through Alloy into Loki, and Grafana queries Loki](docs/images/architecture.svg)

The source is [`docs/images/architecture.excalidraw`](docs/images/architecture.excalidraw).

Every connection from the cluster is outbound; GitHub never connects into it. How the pool works is explained in [`docs/concepts/architecture.md`](docs/concepts/architecture.md), and the current behavior is specified in [`docs/spec/ci-runner.md`](docs/spec/ci-runner.md).

## Requirements

**Host**: one Linux machine, amd64 or arm64, that the Mac can reach over SSH, with `python3`, sudo, cgroup v2 and outbound access to `api.github.com`. The full list is in [`docs/spec/k3s-host.md`](docs/spec/k3s-host.md#host-prerequisites).

**Served repositories** must be private: in a public repository, a pull request from a fork could run any code in a runner Pod. Each served repository needs the workflow templates in [`examples/consumer-workflows/`](examples/consumer-workflows/).

**GitHub credentials**: two fine-grained PATs that cover only the served repositories, one for the listener and one for the probe. Their permissions are in [`docs/spec/ci-runner.md`](docs/spec/ci-runner.md#where-the-pats-come-from).

**Tools on the Mac**: `make doctor` checks them and prints the install command for anything missing. It installs nothing.

| Used for | Tools |
|---|---|
| Development and `make check` | git, uv, helm, shellcheck, Go, Node.js (rulesync runs through npx), docker with buildx |
| Bundling and deploying | skopeo, python3, OrbStack (for the `local` environment) |

Ansible runs at the version pinned in the Makefile through `uvx`; do not install it yourself. The full checklist, including the PAT permissions and how to create the PATs, is in [`docs/getting-started/requirements.md`](docs/getting-started/requirements.md).

## Supported environments

| Environment | Status |
|---|---|
| Linux host, arm64, cgroup v2: the `local` environment, an OrbStack machine on a Mac running amd64 images through Rosetta | Verified end to end on 2026-12-18: deploy from scratch, jobs on the pool, the probe, dashboard and alerts, the isolation self-test, and removal. Details are in [Verification status](docs/spec/ci-runner.md#verification-status) |
| Linux host, amd64, native | The playbooks default to amd64 and the example environment `server` is sized for such a host, but no amd64 host has been deployed yet |
| `server`: example environment for a native amd64 host with 8 vCPU, 16 GiB and 100 GB of disk | Example provided, not deployed yet. Copy it for your own host as in [Add an environment](docs/operations/deploy.md#add-an-environment) |
| Kernel with AppArmor, for example recent Ubuntu | Not yet verified: containerd's default profile may stop jobs from killing child processes ([#50](https://github.com/libterty/GH-Self-Runner/issues/50)) |
| Deploying from Linux or WSL2 instead of a Mac | Not yet verified ([#49](https://github.com/libterty/GH-Self-Runner/issues/49)) |
| Served repositories | Private repositories only, see Requirements |

What a new host needs is listed in [Add an environment](docs/operations/deploy.md#add-an-environment).

## Roadmap

No dates; each item has an issue.

- The `server` example deployed on a clean native amd64 VM ([#61](https://github.com/libterty/GH-Self-Runner/issues/61))
- Deploying from Linux or WSL2 ([#49](https://github.com/libterty/GH-Self-Runner/issues/49))
- Runner isolation verified on a native amd64 host with AppArmor, including seccomp ([#50](https://github.com/libterty/GH-Self-Runner/issues/50))
- A quick start a newcomer can finish on a clean VM, with measured time ([#51](https://github.com/libterty/GH-Self-Runner/issues/51))
- Measured queue time and job duration against GitHub-hosted runners ([#47](https://github.com/libterty/GH-Self-Runner/issues/47))

## Quick start

This deploys the `local` environment. It assumes the arm64 OrbStack machine already exists and `ssh <machine>@orb` works. The step-by-step version, with creating the machine and the expected output of each step, is [`docs/getting-started/quick-start.md`](docs/getting-started/quick-start.md).

```bash
cp inventories/local/hosts.example.yml inventories/local/hosts.yml
cp inventories/local/host_vars/gh-self-runner-local.example.yml inventories/local/host_vars/gh-self-runner-local.yml
make deploy-bundle                 # bundle everything the airgapped host needs, on the Mac
make ci-pat-store FOR=both         # encrypt the listener and probe PATs into inventories/local/ci-runner.vault (once)
make deploy-site-check ENV=local   # dry-run
make deploy-site ENV=local         # preflight, k3s, observability stack, shared pool; asks for the vault password
```

Rerunning one part and removing everything are in [`docs/operations/deploy.md`](docs/operations/deploy.md). Day-to-day operation of the pool (concurrency, upgrades, rotating PATs, falling back) is in [`docs/operations/runner-pool.md`](docs/operations/runner-pool.md), and symptoms and fixes are in [`docs/operations/troubleshooting.md`](docs/operations/troubleshooting.md).

## Use the pool from a repository

The workflow templates for a served repository (`ci-probe.yml` for the probe, `runner-selftest.yml` for the isolation self-test) and how to use the `CI_SELF_HOSTED` switch are in [`examples/consumer-workflows/`](examples/consumer-workflows/). The full steps are in [`docs/getting-started/onboard-a-repository.md`](docs/getting-started/onboard-a-repository.md).

## Development

How to ask questions, report issues and open pull requests is in [`CONTRIBUTING.md`](CONTRIBUTING.md).

```bash
make install   # uv sync, and enable the pre-commit hook in .githooks/ (docs governance)
make check     # every check to run before committing
make help      # all targets
```

- `make check` runs ruff, pytest, hygiene-check, shellcheck, gofmt, go vet and go test, rulesync-check, docs-check and ansible-check.
- CI (`.github/workflows/ci.yml`) runs the same checks, always on GitHub-hosted `ubuntu-latest` and never on the pool: this repository is public, and pull requests from forks must not reach the pool.
- There is one branch, `main`. Feature branches start from `main` and come back as squash-merged pull requests; releases are tags on `main` ([`docs/contributing/release.md`](docs/contributing/release.md)).
- Commit messages follow Conventional Commits, in English and the imperative mood.
- Secrets never enter version control, not even encrypted.

## Documentation

Start at [`docs/README.md`](docs/README.md), which finds pages by task. English is the source; every page has a Traditional Chinese translation next to it (`*.zh-TW.md`).

| What you need | Where |
|---|---|
| Requirements and the first deployment | [`docs/getting-started/`](docs/getting-started/quick-start.md) |
| Domain terms, and the English and Chinese name of each | [`docs/concepts/glossary.md`](docs/concepts/glossary.md) |
| How the system behaves today | [`docs/spec/`](docs/spec/README.md) |
| Why it was built this way | [`docs/adr/`](docs/adr/README.md) |
| Requirements in progress | [`docs/prd/`](docs/prd/README.md) |
| Variables, defaults and secrets | [`docs/configuration/`](docs/configuration/inventory.md) |
| Deploy, operate and troubleshoot | [`docs/operations/`](docs/operations/README.md) |
| Development, docs, releases and issues | [`docs/contributing/`](docs/contributing/development.md) |
| Workflow templates for served repositories | [`examples/consumer-workflows/`](examples/consumer-workflows/) |
| Project rules for coding agents | [`CLAUDE.md`](CLAUDE.md) and [`AGENTS.md`](AGENTS.md), generated from `.rulesync/` |

## Security

Do not report security problems in public issues. See [`SECURITY.md`](SECURITY.md) for how to report privately and what is in scope.

## License

[MIT](LICENSE)
