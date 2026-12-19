**English** | [繁體中文](./README.zh-TW.md)

# GH-Self-Runner

A shared pool of self-hosted GitHub Actions runners on a single Linux host. From a Mac, Ansible installs k3s on the host over SSH, deploys a listener, one-job runner Pods and an availability probe into the `ci-runners` namespace, and adds Alloy, Loki and Grafana to collect the pool's events and show its alerts and dashboard. Images are bundled on the Mac and imported into k3s airgap-style, so the host never pulls from a registry.

The listener is written in this repository (`ci-scheduler/`). It uses GitHub's official `actions/scaleset` client to register two scale sets for each served repository (`<repo>-push` and `<repo>-pr`) and hands out slots based on node usage and a cap per repository. Each job gets its own runner Pod, which runs that one job and is then deleted. Today the pool serves one repository, `libterty/floci-bedrock-cli-demo-ci`, in one environment, `local` (an arm64 OrbStack machine on a Mac); there is no production host yet. The Python in this repository is tests and tooling only; there is no application.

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
