**English** | [繁體中文](./onboard-a-repository-checklist.zh-TW.md)

# Onboard a repository: checklist

The commands for adding one repository to the shared pool on `local`, in order, with what you see when each step worked. It is for the pool's administrator who has read [`onboard-a-repository.md`](./onboard-a-repository.md) once; that page has the reasons, the job-by-job checks and removing a repository. It was followed end to end on `local` on 2026-12-21 for one private repository; the steps took about 25 minutes, not counting review of the repository's pull request.

Set the repository once per shell; every command below uses these two variables:

```bash
owner=<owner>   # the GitHub account or organization
repo=<repo>     # the repository name, lowercase; it becomes the scale set prefix
```

| Step | Where | Who |
| --- | --- | --- |
| 1 | Mac | Administrator |
| 2 | Pull request in the repository | Administrator writes it, a repository admin merges it |
| 3 | GitHub settings page of both PATs | Whoever created the PATs |
| 4, 5 | Mac (`~/workspace/me/GH-Self-Runner` or wherever the inventory lives) | Administrator; step 5 needs the vault password |
| 6, 7 | Mac | Administrator; step 7 needs a repository admin |

**CI of the repository behaves exactly as before until step 7.**

## Step 1 — Check the repository is private and its jobs can move

```bash
gh api "repos/$owner/$repo" --jq '{visibility, allow_forking, default_branch}'
curl -s -o /dev/null -w '%{http_code}\n' "https://api.github.com/repos/$owner/$repo"
gh secret list -R "$owner/$repo"
gh api "repos/$owner/$repo/environments" --jq '.environments[].name'
branch=$(gh api "repos/$owner/$repo" --jq .default_branch)
gh api "repos/$owner/$repo/contents/.github/workflows" --jq '.[].name'
gh api "repos/$owner/$repo/contents/.github/workflows/ci.yml" --jq .content | base64 -d \
  | grep -nE 'runs-on|matrix|sudo|docker|services:|secrets\.|permissions|write|pull_request_target|workflow_run|deploy'
```

**Every item must hold. If one does not, stop: do not onboard the repository.** The deployment only checks that the repository is private; it does not read the workflows or the repository settings.

| Item | Expected |
| --- | --- |
| Visibility and forking | `"visibility": "private"`, `"allow_forking": false` |
| Anonymous API request | `404`. Any other code also stops the deployment in step 5 |
| Secrets and environments | Both commands print nothing. When the owner is an organization, also check its secrets as in [Check the repository](./onboard-a-repository.md#check-the-repository) |
| Triggers | No `pull_request_target` and no `workflow_run` in any workflow. **Stop if there is one**: it runs pull request code with the base branch's permissions |
| Default branch | `$branch` holds it; steps 6 and 7 dispatch from it |

Then decide for each job of `ci.yml` (other workflows, such as `release.yml`, never move):

| A job that | Does |
| --- | --- |
| Only runs `make`, shell tools, `git`, Python from `setup-python` or `pip`, and only checks the code (lint, test, render) | Moves |
| Deploys, releases or publishes, or connects to a cluster or host, even through a `make` target | Stays on `ubuntu-latest` |
| Uses `docker`, `services:`, `sudo`, a secret or a `write` permission | Stays on `ubuntu-latest`; details in [Step 1 of the full page](./onboard-a-repository.md#step-1--check-each-job-can-move) |
| Has `runs-on: ${{ matrix.os }}` | Moves only the matrix entries that are `ubuntu-latest`; see the matrix form in step 2 |
| Runs on `macos-*` or a pinned image such as `ubuntu-24.04` | Stays |

`grep` only sees what the workflow says. Read the `make` targets and scripts the moving jobs call before deciding.

## Step 2 — Open the pull request in the repository

1. In a clone of the repository, on a new branch, change `runs-on` of every job that moves to:

   ```yaml
   runs-on: >-
     ${{ vars.CI_SELF_HOSTED != 'true' && 'ubuntu-latest' ||
     (contains(fromJSON('["push","workflow_dispatch"]'), github.event_name) && '<repo>-push' || '<repo>-pr') }}
   ```

   For a matrix job, keep the entries that cannot move on their own image:

   ```yaml
   runs-on: >-
     ${{ matrix.os != 'ubuntu-latest' && matrix.os ||
     (vars.CI_SELF_HOSTED != 'true' && 'ubuntu-latest' ||
     (contains(fromJSON('["push","workflow_dispatch"]'), github.event_name) && '<repo>-push' || '<repo>-pr')) }}
   ```

   Replace `<repo>` with the repository name. **A misspelled name leaves the job queued forever, and nothing reports it.** The matrix form with `setup-python` on the pool is Not verified.
2. Copy the self-test, changing only the scale set name:

   ```bash
   sed "s/example-repo-push/$repo-push/" <path to GH-Self-Runner>/examples/consumer-workflows/runner-selftest.yml \
     > .github/workflows/runner-selftest.yml
   grep -n "runs-on" .github/workflows/runner-selftest.yml
   ```

   It prints `runs-on: <repo>-push`.
3. Run the repository's own checks, commit, push and open the pull request. Its CI still runs on GitHub-hosted runners:

   ```bash
   run_id=$(gh run list -R "$owner/$repo" --limit 1 --json databaseId --jq '.[0].databaseId')
   gh api "repos/$owner/$repo/actions/runs/$run_id/jobs" --jq '.jobs[]|"\(.name) \(.runner_name)"'
   ```

   Every line ends in `GitHub Actions <number>`.
4. Merge it. The self-test in step 6 can only be dispatched from the default branch.

## Step 3 — Add the repository to both PATs

For each of the two tokens (the listener's and the probe's, which the reconcile uses):

1. Open `https://github.com/settings/personal-access-tokens` and click the token's name.
2. Click **Edit** next to **Access on `<owner>`**. (There is no `/edit` URL; it returns 404.)
3. **Select repositories** → search the repository → tick it → click outside the list → **Update**.

What you see: the banner "Your personal access token has been updated", and the token page lists the repository under **Repository access**. The probe token still shows "Read access to actions and metadata". The token value does not change, so `inventories/local/ci-runner.vault` stays as it is.

## Step 4 — Add the repository to the inventory and dry-run

1. In `inventories/local/host_vars/gh-self-runner-local.yml`, add an entry under `github_runner_repos`:

   ```yaml
     - name: <repo>
       url: https://github.com/<owner>/<repo>
   ```

2. Dry-run:

   ```bash
   make deploy-runner-check ENV=local
   ```

   What you see: `failed=0`; `changed` on "Write the manifest file for ci-listener" and "Write the manifest file for ci-grafana"; the diff adds `<owner>/<repo>` to `repos` in `ci-listener-config` and zero series for `<repo>-push`, `<repo>-pr` and `<owner>/<repo>` to the alert rules; "Look up each repo on the GitHub API without credentials" lists the repository. `RECONCILE_REPOS` shows no change: the dry run does not read the encrypted file, so the reconcile is not rendered.

## Step 5 — Deploy

1. In the same checkout as step 4:

   ```bash
   make deploy-runner ENV=local
   ```

   Give the vault password. It ends with `failed=0`.
2. On the host, check the cluster took it:

   ```bash
   sudo k3s kubectl -n ci-runners get configmap ci-listener-config -o jsonpath='{.data.config\.json}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["repos"])'
   sudo k3s kubectl -n ci-runners get cronjob ci-reconcile -o jsonpath='{.spec.jobTemplate.spec.template.spec.containers[0].env[?(@.name=="RECONCILE_REPOS")].value}{"\n"}'
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener --since=5m | grep -E 'listener_start|poll_ok'
   ```

   What you see: both lists include the repository; `listener_start` with the new list, and within about a minute `poll_ok` for `<repo>-push` and `<repo>-pr`.

Note: "Listener is not polling" fires for the two new scale sets until their first `poll_ok`, about one minute ([#73](https://github.com/libterty/GH-Self-Runner/issues/73)).

## Step 6 — Run the self-test

1. On the host, look up the inputs and confirm each target is reachable from the host:

   ```bash
   api=$(sudo k3s kubectl get service kubernetes -n default -o jsonpath='{.spec.clusterIP}')
   dns=$(sudo k3s kubectl get service kube-dns -n kube-system -o jsonpath='{.spec.clusterIP}')
   loki=$(sudo k3s kubectl get service loki -n monitoring -o jsonpath='{.spec.clusterIP}')
   host=$(hostname -I | cut -d' ' -f1)
   gw=$(ip route show default | awk '{print $3; exit}')
   echo "-f api_server=$api:443 -f coredns=$dns:53 -f loki=$loki:3100 -f host_ip=$host -f lan_host=$gw:443"
   for t in $api/443 $dns/53 $loki/3100 $host/6443 $host/443 $gw/443; do
     timeout 5 bash -c "exec 3<>/dev/tcp/$t" 2>/dev/null && echo "ok $t" || echo "FAIL $t"
   done
   ```

   Every line is `ok`. On `local` on 2026-12-21 the inputs were `10.43.0.1:443`, `10.43.0.10:53`, `10.43.45.60:3100`, `192.168.139.96` and `192.168.139.1:443`.
2. On the Mac, dispatch it with the `-f` arguments printed above, and read the result:

   ```bash
   gh workflow run runner-selftest.yml -R "$owner/$repo" <the -f arguments>
   sleep 6
   run_id=$(gh run list -R "$owner/$repo" --workflow runner-selftest.yml --limit 1 --json databaseId --jq '.[0].databaseId')
   gh run watch -R "$owner/$repo" "$run_id"
   gh run view -R "$owner/$repo" --log "$run_id" | grep -E 'Z \[(PASS|FAIL)\]|Checked [0-9]+ items'
   ```

   The last line is `Checked 16 items, 0 failed`. **If any line is `[FAIL]`, stop here** and keep the whole log.

## Step 7 — Switch

```bash
gh variable set CI_SELF_HOSTED --body true -R "$owner/$repo"
gh workflow run ci.yml -R "$owner/$repo" --ref "$branch"
sleep 6
run_id=$(gh run list -R "$owner/$repo" --workflow ci.yml --limit 1 --json databaseId --jq '.[0].databaseId')
gh run watch -R "$owner/$repo" "$run_id"
gh api "repos/$owner/$repo/actions/runs/$run_id/jobs" --jq '.jobs[]|"\(.name) \(.conclusion) \(.runner_name)"'
```

What you see: the run succeeds, and every moved job ran on `<repo>-push-<5 characters>`. Jobs that stayed show `GitHub Actions <number>`. Within 5 minutes the reconcile counts the repository (on the host):

```bash
sudo k3s kubectl -n ci-runners logs -l app.kubernetes.io/component=reconcile --tail=50 | grep reconcile_cycle
```

`repos` is one more than before and `gaps` is 0. To go back at any time: `gh variable set CI_SELF_HOSTED --body false -R "$owner/$repo"`.

## Known pitfalls

| Symptom | Cause | Fix |
| --- | --- | --- |
| `make deploy-runner` finished, but `ci-listener-config` still lacks the repository and there is no new `listener_start` | It ran in a checkout whose `host_vars` does not have the repository (another worktree, for example), or `deploy-runner-check` ran instead | Run `make deploy-runner ENV=local` in the checkout edited in step 4, then repeat the checks of step 5 |
| The listener restarts but logs `session_open_giving_up`, or scale set creation fails | The listener PAT does not cover the repository, or lost Administration write | Repeat step 3 for the listener token |
| `reconcile_gap` for the new repository | The probe PAT does not cover it | Repeat step 3 for the probe token |
| `gh workflow run runner-selftest.yml` says the workflow cannot be found | The pull request of step 2 is not merged | Merge it, then dispatch again |
| Pushing a workflow file with `gh api .../contents/...` returns `404 Not Found` | The `gh` token has no `workflow` scope; the message does not mention scopes | Commit and push with `git` over SSH instead |
| A moved job stays queued and the listener logs nothing for it | The scale set name in `runs-on` is misspelled | Compare `runs-on` with `<repo>-push` / `<repo>-pr` |
