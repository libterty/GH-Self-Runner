---
status: "implemented"
---

# PRD: Environments beyond local, with an amd64 server example

## 1. Background and goals
- Pain: the playbooks accept only `local` (an arm64 OrbStack machine on a Mac). Adding any other host means editing the tracked list `github_runner_environments: [local]` in `group_vars/all/github_runner.yml`, working out the runner count and quota by hand, and changing tests that hard-code `local` as the only environment.
- Pain: the only example inventory is OrbStack-specific (`ansible_host: orb`, `host_arch: arm64`, sizing for an 8 GiB machine running amd64 images through Rosetta). An outside user has no example for a plain Linux server.
- Why now: issue #48. It blocks #51 (a measured quick start on a clean VM) and the "Supported environments" roadmap in the README.
- Goal: a user adds an environment by creating files under `inventories/<env>/` only, with no edit to any tracked file outside that directory.
- Goal: the repository ships one tracked example environment, `server`, sized for a native amd64 Linux host with 8 vCPU, 16 GiB memory and 100 GB disk.
- Goal: the deploy still stops before touching a host when the inventory is not a valid environment.

## 2. Non-goals
- Not doing: an actual deployment of `server` on a native amd64 VM. It is tracked in a separate issue; this PRD covers playbooks, examples, tests and docs only.
- Not doing: multi-node clusters. The pool stays a single-node k3s.
- Not doing: verifying arm64 Linux hosts other than `local`.
- Not doing: running Ansible from Linux or WSL2 instead of a Mac (#49).
- Not doing: changing how runner Pods handle AppArmor or seccomp (#50).
- Not doing: changing `local`'s values in `inventories/local/group_vars/local.yml`.
- Not doing: changing the default of `make ci-pat-store`, which stays `ENV=local` when `ENV` is empty.

## 3. Requirements

An environment name `<env>` is the directory name of the inventory file. It is **valid** when all of these hold:

1. The inventory file is directly under `<repository root>/inventories/<env>/` (compared as resolved paths against `playbook_dir`).
2. `<env>` matches `^[a-z][a-z0-9_]*$`, so it is also a valid Ansible group name.
3. `inventories/<env>/group_vars/<env>.yml` exists.

The tracked list `github_runner_environments` is removed. Both checks that used it (`roles/preflight/tasks/main.yml` and the pre_tasks of `deploy_runner.yml`) use the rule above instead. The existing check that the host is in the group named `<env>` stays.

| Given | When | Then | Fallback |
| :--- | :--- | :--- | :--- |
| `inventories/server/` with `hosts.yml`, `group_vars/server.yml` and the host under `all.children.server.hosts` | `make deploy-site ENV=server` | Preflight passes the environment checks and continues | None |
| `inventories/prod/` created by the user by copying `inventories/server/`, renaming `group_vars/server.yml` to `prod.yml` and the group to `prod` | `make deploy-site ENV=prod` | Preflight passes; no tracked file outside `inventories/prod/` was changed | None |
| `inventories/prod/hosts.yml` exists but `inventories/prod/group_vars/prod.yml` does not | `make deploy-site ENV=prod` or `make deploy-runner ENV=prod` | Stops in preflight, and `deploy_runner.yml` alone stops in its pre_tasks, before any task touches the host | The message names the missing file and lists the valid environments found under `inventories/` |
| An inventory file outside `inventories/`, for example `/tmp/x/hosts.yml`, passed with `ansible-playbook -i` | Running `site.yml` or `deploy_runner.yml` | Stops before touching the host | The message says the inventory must be `inventories/<env>/hosts.yml` in this repository |
| `inventories/Prod-1/` (the name breaks the pattern) | Any deploy | Stops before touching the host | The message gives the allowed pattern |
| The host in `inventories/server/hosts.yml` is not under the group `server` | Any deploy | Stops in preflight, as today | The message says to put the host under `all.children.server.hosts` |
| `ENV=` names a directory that does not exist under `inventories/` | `make deploy-*` | The Makefile stops before calling Ansible, as today | It lists the directories under `inventories/` |
| The user has an untracked environment directory, for example `inventories/prod/` | `make check` | Tests that check environments iterate over tracked environments only (`git ls-files inventories/`), so the untracked directory neither fails nor changes any test | None |
| The tracked environments are `local` and `server` | `make check` | The sizing checks run for each tracked environment: the `validate.yml` quota sums, `github_runner_max_runners + 2 <= github_runner_quota_pods`, and `perRepoMax <= github_runner_max_runners` | A failure names the environment and the value that does not fit |
| `server` is sized for 8 vCPU, 16384 MiB memory and 100 GB disk, native amd64 | Reading `inventories/server/group_vars/server.yml` | The comments show the arithmetic: about 1536 MiB for the system and k3s, 2432 MiB for the observability stack at the defaults, 512 MiB for the listener and the probe, 4 runners at 2048 MiB (8192 MiB), leaving about 3712 MiB of headroom | None |

Values of `inventories/server/group_vars/server.yml`:

- `github_runner_max_runners: 4`
- `github_runner_quota_cpu_millicores: 8500` (4 × 2000 + 200 + 300)
- `github_runner_quota_memory_mib: 8704` (4 × 2048 + 256 + 256)
- `github_runner_quota_pods: 6` (4 + 2)
- `github_runner_quota_ephemeral_storage_requests_mib: 8272` (4 × 2048 + 64 + 16)
- `github_runner_quota_ephemeral_storage_limits_mib: 102592` (4 × 25600 + 128 + 64)
- `host_arch` is not set; the default `amd64` applies.
- `github_runner_listener_settings`, `lgtm_resources`, `lgtm_disk` and `lgtm_min_free_gb` are not set; the defaults apply (`perRepoMax` 3, `capacityMin` 2, PVCs 12 GiB, 25 GB free disk).

Files of the `server` example:

- `inventories/server/hosts.example.yml`: one host `gh-self-runner-server` under `all.children.server.hosts`, `ansible_host` from `192.0.2.0/24`, a placeholder `ansible_user`.
- `inventories/server/host_vars/gh-self-runner-server.example.yml`: the same structure as the `local` example (`github_runner_repos` with a placeholder repository).
- `inventories/server/group_vars/server.yml`: the values above.

## 4. Scope of change
- Spec: `docs/spec/k3s-host.md` (what an environment is, the validity rule, the preflight checks), `docs/spec/ci-runner.md` (the `deploy_runner.yml` environment check, the configuration table entry for `github_runner_environments`)
- Code: `group_vars/all/github_runner.yml` (remove `github_runner_environments`), `roles/preflight/tasks/main.yml`, `deploy_runner.yml`
- Inventory: new `inventories/server/` (three files listed above)
- Tests: `tests/test_inventories.py` (environments from tracked files; sizing checks for every environment), `tests/test_github_runner.py`, `tests/test_ansible_config.py`
- Docs: `docs/operations/deploy.md` ("Move to another environment" becomes the steps to add an environment), `docs/configuration/inventory.md`, `docs/configuration/runner-pool.md`, `docs/getting-started/requirements.md`, `docs/concepts/glossary.md`, `docs/operations/runner-pool.md`, `docs/operations/troubleshooting.md`, and their `.zh-TW.md` pairs; README "Supported environments" lists `server` as "example provided, not yet deployed"

## 5. Acceptance criteria
- [ ] `grep -rn github_runner_environments` over tracked files outside `docs/prd/` returns nothing.
- [ ] A test runs real ansible-core against a copy of `inventories/server/` and the playbook's preflight environment checks pass with no edit to any tracked file outside `inventories/server/`.
- [ ] A test copies `inventories/server/` to a new name in a temp directory tree that mirrors the repository layout, and the environment checks pass for the new name.
- [ ] Tests show the environment checks fail, before any task that touches the host, for each case: missing `group_vars/<env>.yml`, an inventory outside `inventories/`, a name that breaks `^[a-z][a-z0-9_]*$`, and a host outside the `<env>` group; each failure message contains the text named in the Requirements table.
- [ ] Both `roles/preflight/tasks/main.yml` and the pre_tasks of `deploy_runner.yml` enforce the rule (a test checks each).
- [ ] `inventories/server/hosts.example.yml` uses an address in `192.0.2.0/24`, and `inventories/server/group_vars/server.yml` has the six values listed in Requirements.
- [ ] `tests/test_inventories.py` runs the quota-sum, Pod-count and `perRepoMax` checks for both `local` and `server`, and no test asserts that `local` is the only environment.
- [ ] With an untracked `inventories/prod/` directory present, `make check` passes.
- [ ] `make ansible-check` runs syntax-check and ansible-lint against `inventories/server/hosts.example.yml` and passes.
- [ ] `make check` passes.
- [ ] `docs/operations/deploy.md` has numbered steps to add an environment, including how to size it, and none of the pages listed in Scope of change say that `local` is the only environment.

## 6. Open questions
- None
