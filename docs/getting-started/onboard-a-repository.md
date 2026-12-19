**English** | [繁體中文](./onboard-a-repository.zh-TW.md)

# Onboard a repository

Move another repository's CI onto the shared pool, or take a repository off it. This is for the pool's administrator; you need `make`, `kubectl` and `gh`, and changing the repository variable and the PATs' repository access needs an admin of that repository. Deploying, the PATs, routine checks and troubleshooting are in [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md); how the pool works is in [`../spec/ci-runner.md`](../spec/ci-runner.md); the workflow templates for served repositories are in [`../../examples/consumer-workflows/`](../../examples/consumer-workflows/README.md).

**Deploying needs approval first.** The only environment today is `local` (an OrbStack machine on the Mac); the rules for a production host will be set when it arrives.

## Before you start

The pool's capacity is shared by all repositories, not given to each one. Adding a repository does not change the ResourceQuota or start more runners; one more repository shares the same slots (`github_runner_max_runners`). A repository uses at most 3 slots at a time by default (`perRepoMax`; `local` sets 2 because it only has 2 slots); a different cap goes in `github_runner_listener_settings.repoMax` as an `owner/name` entry, see [per-repository cap](../spec/ci-runner.md#per-repository-cap). When the listener starts it creates two scale sets for the new repository, `<repo>-push` and `<repo>-pr`, and the probe starts probing it.

### Order of the steps

Onboarding touches two repositories, the GitHub PATs and a deployment. **Keep this order: CI behaves exactly as before until Step 8.**

| Order | Where | What | CI afterwards | Step |
| --- | --- | --- | --- | --- |
| 1 | New repository | Every item in [Check the repository](#check-the-repository) holds, and each job is checked | Unchanged | Before you start, 1 |
| 2 | Pull request in the new repository | `runs-on` follows `CI_SELF_HOSTED`; add `ci-probe.yml` and `runner-selftest.yml`; handle sudo and preinstalled tools | Unchanged: `CI_SELF_HOSTED` is not set, so everything runs on `ubuntu-latest` | 2, 3 |
| 3 | GitHub | The listener and probe PATs cover the new repository | Unchanged | 4 |
| 4 | Pull request in this repository | Add the repository to `github_runner_repos` and to the alert's repository list; change `images/ci-runner/Dockerfile` if needed | Unchanged | 5 |
| 5 | Mac | `make deploy-runner ENV=<env>`: the listener creates the two scale sets, the probe starts probing, and the alert rule (the repository list of `ci-runner-probe-failing`) is updated in the same run | Unchanged (`CI_SELF_HOSTED` is not set, so the probe's job also runs on `ubuntu-latest`) | 6 |
| 6 | New repository | Run the self-test | Unchanged | 7 |
| 7 | New repository | `CI_SELF_HOSTED=true` | The moved jobs run on the pool | 8 |

**The pull request of order 2 MUST be merged into the new repository's default branch before the deployment of order 5.** The probe dispatches each repository's `ci-probe.yml`, and `workflow_dispatch` only finds files on the default branch; deploying first makes every probe round of the new repository end in `dispatch_failed`, and the "Runner cannot pick up jobs" alert keeps firing.

You can [roll back](#roll-back) at any time by setting `CI_SELF_HOSTED` to `false`, without a pull request.

### Set the repository name

The commands below assume these two shell variables on the Mac, so each block can be pasted as is:

```bash
owner=<owner>   # the new repository's owner
repo=<repo>     # the new repository's name
```

The repository name is the prefix of the scale set names (`<repo>-push`, `<repo>-pr`). It must be the repository name on GitHub in lowercase, 1 to 42 lowercase letters, digits and hyphens, not starting or ending with a hyphen, and not already in the list; `roles/github_runner/tasks/validate.yml` stops the deployment otherwise.

The repository already in the list, `libterty/floci-bedrock-cli-demo-ci`, was onboarded with this page; its workflows are a working example.

### Check the repository

**Every item must hold. If one does not, do not onboard the repository.** Run these on the Mac.

| Item | How to check | Expected |
| --- | --- | --- |
| Private and not forkable | `gh api repos/$owner/$repo --jq '{visibility, allow_forking}'` | `"visibility": "private"`, `"allow_forking": false` |
| No Actions secret reaches the repository | `gh secret list -R $owner/$repo`; `gh api repos/$owner/$repo/environments --jq '.environments[].name'`; when the owner is an organization, also `gh api orgs/$owner/actions/secrets --jq '.secrets[] \| {name, visibility}'` (needs organization admin) | The first two print nothing; no organization secret has `visibility` `all` or `private`, or selects this repository |
| The jobs to move only run CI | Read the workflow, see [Step 1](#step-1--check-each-job-can-move) | No job to move uses `sudo`, docker, `services:`, secrets or `write` permissions, or deploys |
| The jobs to move run on Linux | Look at `runs-on` | Currently `ubuntu-*`. Runners are Linux; `macos-*` jobs cannot move |
| Default branch | `gh api repos/$owner/$repo --jq .default_branch` | `main`. Otherwise add `<repo>: <branch>` to `github_runner_probe_refs` in `group_vars/all/github_runner.yml` |
| The pool can take the load | In Grafana's CI dashboard, look at the queue time of the existing repositories at peak | If jobs already queue often, one more repository makes it longer; agree with the administrator first |

The repository must be private: a fork pull request on a public repository could run any code in a runner Pod. Before deploying, the playbook queries the GitHub API without credentials and stops when it can read the repository (public), see [deployment and registration](../spec/ci-runner.md#deployment-and-registration).

## Step 1 — Check each job can move

Find the keywords first, then read the context of each matching line:

```bash
gh api "repos/$owner/$repo/contents/.github/workflows/ci.yml" --jq .content | base64 -d \
  | grep -nE 'runs-on|sudo|docker|services:|secrets\.|permissions|write|pull_request_target|workflow_run|deploy'
```

Workflows other than `ci.yml` (for example `release.yml`) never move; their `runs-on` stays `ubuntu-latest`.

| What you see | What it means |
| --- | --- |
| `runs-on: macos-*` | Cannot move; leave it |
| A step with `sudo apt-get install ...` | The job can move, but that step needs [Step 2](#jobs-with-a-sudo-step) |
| `deploy` in a job name or command | Check what it really does. Rendering or linting without connecting to a cluster can move; connecting to a cluster or host cannot |
| `docker`, `services:` | Cannot move; hard-code `runs-on: ubuntu-latest`. There is no docker in a runner Pod |
| `secrets.`, or `write` under `permissions` | Cannot move |
| A `pull_request_target` or `workflow_run` trigger | The repository cannot be onboarded until the trigger is changed |

**`grep` only sees what the workflow says literally.** The external commands called from `make` targets and tests have to be read separately, see [Step 2](#tools-preinstalled-on-ubuntu-latest-but-missing-from-the-image).

## Step 2 — Tools missing from the runner image

The runner image only has what `images/ci-runner/Dockerfile` installs (`git`, `make`, `python3`, `perl`, `libxml2-utils`, `jq` and shellcheck 0.11.0) plus what the official actions-runner image ships. The many tools preinstalled on `ubuntu-latest` are not there.

- The image has no `sudo`, so a job cannot install packages.
- The image is shared by every repository.
- Do not add a tool to the image when a setup action can provide it: the more the image holds, the harder it is to upgrade.

### Jobs with a sudo step

Example: a job installs `xmllint` with `sudo apt-get install libxml2-utils`.

1. In this repository, add the package to the `apt-get install` line of `images/ci-runner/Dockerfile`, in the same pull request as the repository list. Changing the Dockerfile changes the image tag.
2. In the new repository's workflow, make that step run only on GitHub-hosted runners:

   ```yaml
   - if: vars.CI_SELF_HOSTED != 'true'
     run: sudo apt-get update && sudo apt-get install -y --no-install-recommends libxml2-utils
   ```

3. When deploying, bundle again as in [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#4-部署或重新部署). Runner Pods created afterwards (for every repository) use the new image.

### Tools preinstalled on ubuntu-latest but missing from the image

Example: the tests render a chart with `helm`. `ubuntu-latest` has `helm` preinstalled, so the workflow never installed it and nobody noticed the dependency; on the pool the command is not found.

Fix: add a setup action to the job, pinned to a commit SHA, at the version used elsewhere in that repository.

**Read which external commands the tests call before switching**, not after CI turns red.

1. In a clone of the new repository, find the external commands called by tests and code:

   ```bash
   git grep -nE 'subprocess|shutil\.which|check_output|check_call|os\.system' -- tests/ src/ scripts/
   ```

2. Read the `Makefile` targets that CI runs (`run: make ...` in `ci.yml`) and the commands each one calls, and check each against `images/ci-runner/Dockerfile` and the official image.
3. To check for real, open a temporary pull request in the new repository with a step `command -v helm kubectl node uv docker xmllint || true` and run it once on the pool after switching. A runner Pod only exists while it runs a job; there is no standing Pod to `exec` into.
4. Install whatever is missing with a setup action in the job (`astral-sh/setup-uv` for `uv`, `actions/setup-node` for `node`), or add it to the image as in the previous section.

## Step 3 — Update the workflows

Open one pull request in the new repository. **Merging it does not change CI behavior:** without `CI_SELF_HOSTED`, everything runs on `ubuntu-latest`.

1. Change `runs-on` of every job that can move to this (replace `<repo>` with the new repository's name):

   ```yaml
   runs-on: >-
     ${{ vars.CI_SELF_HOSTED != 'true' && 'ubuntu-latest' ||
     (contains(fromJSON('["push","workflow_dispatch"]'), github.event_name) && '<repo>-push' || '<repo>-pr') }}
   ```

   - `push` and `workflow_dispatch` go to `<repo>-push` (which gets slots first); every other event goes to `<repo>-pr`.
   - **A misspelled scale set name leaves the job queued forever, and the listener reports nothing.** Swapping the two events still runs the job, only with the wrong priority.
   - Move summary jobs such as `ci-ok` too; otherwise they wait on GitHub-hosted runners while the pool is offline.
   - Leave the jobs that cannot move (macOS, docker, `release.yml`) as they are.
2. Handle sudo steps and preinstalled tools as in [Step 2](#step-2--tools-missing-from-the-runner-image).
3. Copy the two templates from [`examples/consumer-workflows/`](../../examples/consumer-workflows/README.md) into the new repository's `.github/workflows/`, replacing the validation repository's name with the new one. Run this from the root of a clone of the new repository (replace `<path to GH-Self-Runner>` with where this repository is on your Mac):

   ```bash
   src=<path to GH-Self-Runner>/examples/consumer-workflows
   for f in ci-probe.yml runner-selftest.yml; do
     sed "s/floci-bedrock-cli-demo-ci-push/$repo-push/; s/floci-bedrock-cli-demo-ci-pr/$repo-pr/" \
       "$src/$f" > ".github/workflows/$f"
   done
   grep -n "$repo-p" .github/workflows/ci-probe.yml .github/workflows/runner-selftest.yml
   ```

   For `ci-probe.yml` it prints the line with `'<repo>-push'` and `'<repo>-pr'`; for `runner-selftest.yml` it prints `runs-on: <repo>-push`. The probe recognizes its own runs by these three things, and a mismatch is logged as `id_mismatch` and the run is not cancelled, so change nothing but the scale set names:

   - The file name is `ci-probe.yml`.
   - The input is called `probe_id`.
   - The run name is `ci-probe ${{ inputs.probe_id }}`.
4. Consider adding a guard-rail test to the new repository, modeled on the part of this repository's `tests/test_ci_workflow.py` that checks the templates: it rejects secrets, `write` permissions, `sudo` and dangerous triggers in jobs that may run on the pool; the rules are in [what the workflow tests block](../spec/ci-runner.md#what-the-workflow-tests-block). Note: it treats `deploy-` in `run` as a deployment, so adjust the rule if the new repository has render-only targets such as `make deploy-check`.
5. Run that repository's checks and open the pull request. Say in the description that merging does not change CI behavior, and what happens after the merge. Merge it into the default branch.

## Step 4 — Extend the PAT

The listener creates scale sets and reads queued jobs in the new repository, and the probe dispatches workflows there, so both PATs must cover it. Both are fine-grained PATs:

| PAT | Permissions |
| --- | --- |
| Listener | Administration: Read and write; Actions: Read-only |
| Probe | Actions: Read and write; Metadata: Read-only |

1. Ask whoever created the PATs to add the new repository to the Repository access of both, under **Settings → Developer settings → Personal access tokens → Fine-grained tokens**. That account must be admin of the new repository (the listener creates scale sets).
2. When the new repository belongs to an organization, the organization may require approval for PAT access; look for a pending request under the organization's **Settings → Personal access tokens**. A personal account has no such step.
3. When only the repository access changed and the PAT value did not, `inventories/<env>/ci-runner.vault` stays as it is and the listener needs no restart. For a new PAT, store it again with `make ci-pat-store` as in [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#8-換-token).

## Step 5 — Add the repository to the list

1. On the Mac, branch from `main` and add an entry to `github_runner_repos` in `group_vars/all/github_runner.yml`:

   ```yaml
     - name: <repo>
       url: https://github.com/<owner>/<repo>
   ```

   There is no Pod count and the quota does not change. If the default branch is not `main`, add the `github_runner_probe_refs` entry in the same change.
2. Edit `ci-runner-probe-failing` in `roles/github_runner/files/ci-runner-alerts.yaml`: the query ends with one `or label_replace(vector(0), "repo", "<owner>/<repo>", "", "")` per repository; add one for the new repository. Without it, the alert does not fire when the new repository has no probe samples at all. `tests/test_ci_runner_alerts.py` compares the two repository lists.
3. Change the Dockerfile too if needed ([jobs with a sudo step](#jobs-with-a-sudo-step)).
4. Run `make check`, open a pull request and merge it into `main`.

## Step 6 — Deploy

**All three must hold first:**

- The pull request of [Step 3](#step-3--update-the-workflows) is merged into the new repository's default branch.
- The pull request of [Step 5](#step-5--add-the-repository-to-the-list) is merged into `main`.
- Both PATs cover the new repository.

1. On the Mac, follow [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#4-部署或重新部署) (run `make deploy-bundle` first if the Dockerfile changed) and dry-run:

   ```bash
   make deploy-runner-check ENV=local
   ```

   The diff must show:
   - `<owner>/<repo>` added to `repos` in the ConfigMap `ci-listener-config`;
   - `<owner>/<repo>@main` added to `PROBE_REPOS` of the CronJob `ci-probe`, and `activeDeadlineSeconds` grown by one repository's time (`(github_runner_probe_timeout_minutes + 1) × 60` seconds).

   Stopping at the private check means the new repository is not private or cannot be found.
2. Run it for real. **Give both the listener and the probe PAT:** without the probe PAT the playbook skips the probe and the CronJob keeps the old repository list.

   ```bash
   make deploy-runner ENV=local
   ```

   When `inventories/local/ci-runner.vault` exists it asks for the vault password, and the file must hold both `listener` and `probe` (without the file, `CI_LISTENER_PAT` and `CI_PROBE_PAT` are read, or you are prompted). It ends with `failed=0`. How the PATs reach the playbook is in [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#把-token-交給-playbook).

   The alert rule is updated in this step too: `make deploy-runner` puts `roles/github_runner/files/ci-runner-alerts.yaml` (with the repository list from [Step 5](#step-5--add-the-repository-to-the-list)) into a ConfigMap in `monitoring`, and Grafana's sidecar loads it. No separate `make deploy-observability` is needed.
3. Confirm that the listener connected the two new scale sets (on the Mac with a kubectl that reaches the cluster, or on the host with `sudo k3s kubectl` over SSH):

   ```bash
   kubectl -n ci-runners logs deploy/ci-listener | grep '"event":"reconciled"'
   ```

   There are two new lines, `<repo>-push` and `<repo>-pr`. If the listener does not come up, see the troubleshooting in [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#12-常見故障); the most common cause is a PAT without Administration write on the new repository (`session_open_giving_up`, or a failure creating the scale set).
4. Wait for the next probe round (the CronJob runs every 5 minutes, plus the time a round takes) and check as in [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#5-確認健康): the new repository has a `probe_sample` with `result` `success`. `dispatch_failed` means going back to item 3 of [Step 3](#step-3--update-the-workflows).

   **This `success` only proves that `ci-probe.yml` can be dispatched:** `CI_SELF_HOSTED` is not set yet, so the probe ran on `ubuntu-latest`. Whether the pool can take the new repository's jobs is only known after [Step 7](#step-7--run-the-self-test).

## Step 7 — Run the self-test

Follow [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#9-跑隔離的自我檢查) with `-R` set to `$owner/$repo`. The last line must be `Checked <N> items, 0 failed`. **If any line says `[FAIL]`, do not switch;** give the whole output to the administrator.

**`workflow_dispatch` only finds workflow files on the default branch.** If the pull request of [Step 3](#step-3--update-the-workflows) is not merged yet, `gh workflow run` says the workflow cannot be found.

## Step 8 — Switch

Prerequisite: [Step 7](#step-7--run-the-self-test) reported `0 failed`. Do the following on the Mac.

1. Ask an admin of that repository to set the repository variable:

   ```bash
   gh variable set CI_SELF_HOSTED --body true -R "$owner/$repo"
   ```

2. Run CI once by hand:

   ```bash
   gh workflow run ci.yml -R "$owner/$repo" --ref main
   sleep 5
   run_id=$(gh run list -R "$owner/$repo" --workflow ci.yml --limit 1 --json databaseId --jq '.[0].databaseId')
   gh run watch -R "$owner/$repo" "$run_id"
   ```

   The whole run is green. If the default branch is not `main`, pass that branch to `--ref`.
3. Check where each job ran:

   ```bash
   gh api "repos/$owner/$repo/actions/runs/$run_id/jobs" --jq '.jobs[]|"\(.name) \(.runner_name)"'
   ```

   | Job | `runner_name` |
   | --- | --- |
   | A moved job, triggered by hand (`workflow_dispatch`) | `<repo>-push-<5 characters>` |
   | A moved job, on a pull request | `<repo>-pr-<5 characters>` |
   | A job that did not move (for example one that uses docker) | A name such as `GitHub Actions <number>` |
   | A job skipped by `if` | Empty |

### If a moved job fails

A job that is red on the pool and green on GitHub-hosted is usually missing a tool: look for `command not found` in the log, [roll back](#roll-back), then add the tool as in [Step 2](#step-2--tools-missing-from-the-runner-image). These problems came up before and are fixed; check the table when the new repository's CI fails after switching:

| Symptom | Cause | Fix |
| --- | --- | --- |
| A test gets `PermissionError: [Errno 13]` when killing a child process, or a cancelled or timed-out test fails only after the full timeout | On Ubuntu 26.04 the container AppArmor label is stacked (`cri-containerd.apparmor.d//&unconfined`), and containerd's default profile forbids signals between processes in the container | Only on hosts whose kernel has AppArmor: the runner Pod sets no AppArmor profile, so containerd applies its default. The `local` OrbStack machine has no AppArmor and never hits this; on a new host, run the self-test's "can kill its child process" check first, and if it fails, revisit the Pod's AppArmor setting (see [runner Pod isolation](../spec/ci-runner.md#runner-pod-isolation)) |
| shellcheck prints `commitBuffer: invalid argument (invalid character)` and fails | The Pod had no UTF-8 locale, and shellcheck crashed printing non-ASCII messages | The runner container sets `LANG` and `LC_ALL` to `C.UTF-8` |
| shellcheck reports warnings on the pool that `ubuntu-latest` did not (for example SC2015) | Different versions | The image uses the official 0.11.0 release. When `ubuntu-latest` upgrades shellcheck, update `images/ci-runner/Dockerfile` to match |
| A job is green on `ubuntu-latest` but a command is not found on the pool | `ubuntu-latest` preinstalls the tool and the runner image does not | Add a setup action to the job, or add the tool to the image as in [Step 2](#step-2--tools-missing-from-the-runner-image) |
| `sudo apt-get install` fails in a job | The runner has no sudo | Add the tool to the image and give that step `if: vars.CI_SELF_HOSTED != 'true'` |

## Roll back

When the pool has a problem or CI turns red after switching, no pull request is needed. On the Mac:

```bash
gh variable set CI_SELF_HOSTED --body false -R "$owner/$repo"
```

**Set it to `false`; do not delete it:** if the organization has a variable with the same name, deleting the repository variable makes the organization's value apply. Cancel and rerun runs that are still queued as in [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#10-回退到-github-hosted). New runs all go to `ubuntu-latest`.

## Remove a repository

To remove the last repository, follow [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#11-全部移除) instead.

1. [Roll back](#roll-back) first: set `CI_SELF_HOSTED` to `false` and cancel queued runs.
2. On the Mac, remove the entry from `github_runner_repos` (and from `github_runner_probe_refs` if it is there), remove that repository's `label_replace` part from the `ci-runner-probe-failing` alert, run `make check`, open a pull request and merge it into `main`. The new repository's `runs-on`, `ci-probe.yml` and `runner-selftest.yml` can stay: with `CI_SELF_HOSTED` at `false` they are unused, and the probe no longer dispatches there.
3. Follow [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#4-部署或重新部署): run `make deploy-runner-check ENV=local` (the diff removes the repository from `repos` in `ci-listener-config` and from `PROBE_REPOS` of `ci-probe`), then `make deploy-runner ENV=local` with **both** PATs; it ends with `failed=0`. The alert rule (without the removed `label_replace` part) is updated in the same deployment. **Deploying without the change from item 2 merged leaves the removed repository without probe samples, and `ci-runner-probe-failing` keeps firing.**
4. Confirm:

   ```bash
   kubectl -n ci-runners logs deploy/ci-listener | grep '"event":"reconciled"'
   ```

   `<repo>-push` and `<repo>-pr` are gone.
5. Delete the repository's two scale sets on GitHub: ask a repository admin to delete `<repo>-push` and `<repo>-pr` under the repository's **Settings → Actions → Runners** (this screen has not been tried in this repository; follow GitHub's actual buttons). The listener never deletes scale sets; one left behind takes no jobs and only stays in the list.
6. Remove the repository from the Repository access of both fine-grained PATs.

## When to stop

- An item in [Check the repository](#check-the-repository) does not hold, or someone wants jobs on the pool to use secrets, `write` permissions, docker or deployments.
- Someone wants to make a served repository public. [Remove it](#remove-a-repository) first, then change it. The private check at deployment only holds at the moment `make deploy-runner` runs.
- The self-test has a `[FAIL]`, and someone wants to set `CI_SELF_HOSTED` to `true` anyway.
- Someone asks to raise `github_runner_max_runners` or the quota to make room for a new repository without looking at the host's resources, or before the administrator agrees.
- The new repository's scale set names collide with existing ones, or GitHub shows a scale set or runner you do not recognize.
- A PAT was pasted into a chat, an issue or anywhere else that keeps it. Handle it as in [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#8-換-token).

When you stop, give the administrator the command, its full output and `git log --oneline -1`.
