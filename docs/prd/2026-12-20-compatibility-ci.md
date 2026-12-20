---
status: "draft"
---

# PRD: Compatibility CI that deploys to a fresh Linux host

## 1. Background and goals
- Pain: the only deployment ever run is on `local` (an arm64 OrbStack machine on a Mac, amd64 images under Rosetta). Nothing checks that a change still deploys on a native amd64 Linux host until someone deploys by hand.
- Pain: several items are blocked on a native amd64 host that does not exist yet: deploying the `server` example (#61), runner isolation with AppArmor and seccomp (#50), deploying from a Linux control machine (#49).
- Pain: `ci.yml` checks syntax, tests and lint, but never installs k3s or applies a manifest.
- Why now: GitHub-hosted runners are free for this public repository, and an `ubuntu-24.04` runner is a clean native amd64 Ubuntu machine with sudo, AppArmor and cgroup v2. A workflow can deploy to it on every relevant change.
- Goal: a new workflow `.github/workflows/compatibility.yml` deploys k3s and the observability stack from scratch on a GitHub-hosted `ubuntu-24.04` runner, with that runner as both the control machine and the host, and fails when the deployment fails or is not idempotent.
- Goal: the same workflow runs the control-machine checks on a GitHub-hosted macOS runner.
- Goal: no job of this workflow can run on the shared pool, and no job reads a secret.

## 2. Non-goals
- Not doing: deploying the shared pool for real in CI. `deploy_runner.yml` stops without a listener PAT, and this PRD adds no secret; the pool is only dry-run (`make deploy-runner-check`). A full end-to-end run with a PAT and a test repository is an open question below.
- Not doing: running `runner-selftest.yml` in CI. It needs a runner Pod created by the listener.
- Not doing: Windows or WSL2. GitHub-hosted Windows runners do not offer the nested virtualization WSL2 needs; deploying from WSL2 stays in #49.
- Not doing: an arm64 Linux job. Every environment uses `image_arch: amd64`, and an arm64 Linux runner has no Rosetta to run those images.
- Not doing: deploying from macOS. GitHub-hosted macOS runners have no docker, so `make deploy-bundle` cannot build the images there, and there is no host to reach.
- Not doing: changing `ci.yml`, the shared pool, or any served repository.
- Not doing: closing #61, #50 or #49. This workflow covers part of them; each keeps its own acceptance criteria.

## 3. Requirements

| Given | When | Then | Fallback |
| :--- | :--- | :--- | :--- |
| A pull request that is not a draft changes a path under `roles/`, `group_vars/`, `inventories/`, `images/`, `ci-scheduler/`, `*.yml` playbooks at the root, `Makefile`, `scripts/`, or `.github/workflows/compatibility.yml` | GitHub runs `pull_request` (`opened`, `synchronize`, `reopened`, `ready_for_review`) | `compatibility.yml` runs both jobs | None |
| A draft pull request, or a pull request that changes none of those paths | GitHub runs `pull_request` | No job runs | None |
| A push to `main` that changes those paths, or `workflow_dispatch` | GitHub runs the workflow | Both jobs run | None |
| A newer push to the same pull request | A run is in progress | The older run is cancelled (`concurrency` per ref, `cancel-in-progress`) | None |
| The Linux job starts on `ubuntu-24.04` | It runs `make deploy-bundle`, then `make deploy-k3s ENV=ci`, then `make deploy-observability ENV=ci` | Each ends with `failed=0`; the node is `Ready`; every Pod in `monitoring` is `Running` and `Ready`, and its `.status.qosClass` is `Guaranteed` | A step that fails ends the job and prints the last 200 lines of the failing command and `kubectl get pods -A` |
| The first deployment succeeded | The job runs `make deploy-k3s ENV=ci` and `make deploy-observability ENV=ci` again | Both report `changed=0` | The job fails and prints the tasks that changed |
| The Linux job has deployed k3s and the observability stack | It runs `make deploy-runner-check ENV=ci` with no PAT | It ends with `failed=0`, as `--check` does not require the PAT | The job fails |
| The Linux job is running | Before deploying | It writes to the job summary: the kernel version, whether AppArmor is enabled (`/sys/module/apparmor/parameters/enabled`), the cgroup version, CPU count, memory and free disk of `/` | None; these are records, not checks |
| The macOS job starts on `macos-latest` | It installs the control-machine tools it needs and runs `make test` and `make ansible-check` | Both pass | The job fails |
| Any job of `compatibility.yml` | `tests/test_ci_workflow.py` reads it | Its `runs-on` is one of the GitHub-hosted labels `ubuntu-latest`, `ubuntu-24.04` or `macos-latest`; it references no secret; it has no `write` permission; it is not triggered by `pull_request_target` or `workflow_run` | The test fails |
| A job in `ci.yml` or `release.yml` | `tests/test_ci_workflow.py` reads it | It still must be the literal `ubuntu-latest`, as today | The test fails |
| `inventories/ci/` is a tracked environment | `make check` runs | It passes the environment rules and the sizing checks like `local` and `server` | The test fails |

Values of the new environment `ci`, sized for a GitHub-hosted `ubuntu-24.04` runner of a public repository (4 vCPU, 16 GiB; the free disk is measured in the first run):

- `inventories/ci/hosts.example.yml`: one host `gh-self-runner-ci` under `all.children.ci.hosts`, `ansible_host: localhost`, `ansible_connection: local`. The workflow copies it to `hosts.yml`, and copies the host_vars example to the real file.
- `inventories/ci/group_vars/ci.yml`: `github_runner_max_runners: 2` with the quota for 2 (4500m, 4608Mi, 4 Pods, 4176Mi, 51392Mi, the same arithmetic as `local`), `github_runner_listener_settings` with `perRepoMax: 2`, smaller observability PVCs and `lgtm_min_free_gb` chosen from the measured free disk. `host_arch` stays the default `amd64`.
- `inventories/ci/host_vars/gh-self-runner-ci.example.yml`: `github_runner_repos` with one placeholder repository, so `deploy_runner.yml` gets past its repository checks under `--check`.

## 4. Scope of change
- Spec: `docs/spec/ci-runner.md` ("What the workflow tests block": the allow list of GitHub-hosted labels for `compatibility.yml`), `docs/spec/k3s-host.md` (the tracked environment `ci`; verification status once the first run passes)
- Code: `.github/workflows/compatibility.yml` (new), `inventories/ci/` (new)
- Tests: `tests/test_ci_workflow.py` (allow list per workflow, rules for `compatibility.yml`), `tests/test_inventories.py` (`EXPECTED_ENVIRONMENTS` and `MACHINES` gain `ci`)
- Docs: `docs/contributing/development.md` (what `compatibility.yml` checks and when it runs), `docs/configuration/inventory.md`, README "Supported environments" (native amd64 row cites the CI run), and their `.zh-TW.md` pairs

## 5. Acceptance criteria
- [ ] `.github/workflows/compatibility.yml` exists with the triggers, paths filter, draft guard and concurrency in Requirements; `tests/test_ci_workflow.py` checks each of them.
- [ ] `tests/test_ci_workflow.py` fails for a fake `compatibility.yml` job whose `runs-on` is an expression, a scale set name or `self-hosted`, or that references a secret or has a `write` permission; and still fails for a `ci.yml` job on `ubuntu-24.04`.
- [ ] On a pull request that touches `roles/`, the Linux job deploys k3s and the observability stack on `ubuntu-24.04` with `failed=0`, and the second run reports `changed=0`.
- [ ] The Linux job asserts every Pod in `monitoring` is `Ready` with `.status.qosClass` `Guaranteed`, and fails when one is not.
- [ ] The Linux job runs `make deploy-runner-check ENV=ci` with `failed=0`.
- [ ] The job summary of the Linux job shows the kernel version, AppArmor state, cgroup version, CPU count, memory and free disk.
- [ ] The macOS job passes `make test` and `make ansible-check` on `macos-latest`.
- [ ] A draft pull request and a pull request that only changes `docs/` start no job of `compatibility.yml`.
- [ ] `inventories/ci/` passes the environment rules and sizing checks, and `make check` passes.
- [ ] The first passing run is recorded in the verification sections of `docs/spec/k3s-host.md` (both languages) with the run URL, date and the recorded machine facts.

## 6. Open questions
- A full end-to-end run (listener registered on GitHub, a job running on a runner Pod, `runner-selftest.yml` passing) needs a fine-grained PAT stored as an Actions secret and a private test repository the pool can serve. Proposal: a follow-up PRD that runs it only on `push` to `main` and `workflow_dispatch`, from a GitHub environment that only `main` can use, never on pull requests. Decide whether to do it and who creates the PAT and the repository.
- The free disk of a GitHub-hosted `ubuntu-24.04` runner decides `lgtm_disk` and `lgtm_min_free_gb` for `ci`. The first run records it; if the bundle, k3s images and PVCs do not fit, the job removes preinstalled toolsets before deploying.
- A full run is expected to take 20 to 40 minutes (not measured). If it is much longer, decide whether pull requests run only the Linux job and `push` to `main` runs both.
