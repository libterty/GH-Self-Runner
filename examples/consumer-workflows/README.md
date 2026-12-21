**English** | [繁體中文](./README.zh-TW.md)

# Workflow templates for served repositories

The workflow here does not run in this repository. Copy it into `.github/workflows/` of a **repository served by the shared pool**. This repository's own CI always runs on `ubuntu-latest` and never uses the pool.

| File | What it does | When it runs |
|---|---|---|
| `runner-selftest.yml` | Checks isolation from inside a runner Pod: not root, no privilege escalation, no ServiceAccount token, no docker socket, can kill its own child process, cannot reach the cluster, the host or the LAN, DNS only through public nameservers, GitHub reachable | Run it by hand once after each deployment or upgrade |

The full onboarding steps are in [`../../docs/getting-started/onboard-a-repository.md`](../../docs/getting-started/onboard-a-repository.md). What to enter as the self-test's inputs is in [`../../docs/operations/runner-pool.md`](../../docs/operations/runner-pool.md#run-the-isolation-self-test).

## What to change after copying

1. **The scale set name.** The template and the `runs-on` example below use the placeholder repository `example-repo`: `example-repo-push` and `example-repo-pr`. Replace them with `<your repository name>-push` and `<your repository name>-pr`; the name must equal the `name` of that repository's entry in `github_runner_repos`, which is set in the untracked `inventories/<env>/host_vars/<host>.yml` of GH-Self-Runner.
2. Nothing else.

## If your repository has `ci-probe.yml`

GH-Self-Runner before v0.4.0 dispatched `.github/workflows/ci-probe.yml` in every served repository every 5 minutes. Since v0.4.0 nothing dispatches or reads it, and the pool creates no run in your repository. You may delete your copy at any time; deleting it is not required.

## Switch between self-hosted and GitHub-hosted

Your CI picks its runner with the repository variable `CI_SELF_HOSTED`. Write `runs-on` of every job that may run on the pool like this:

```yaml
jobs:
  test:
    runs-on: >-
      ${{ vars.CI_SELF_HOSTED != 'true' && 'ubuntu-latest' ||
      (contains(fromJSON('["push","workflow_dispatch"]'), github.event_name) && 'example-repo-push' || 'example-repo-pr') }}
```


- `true`: `push` and `workflow_dispatch` go to `<repo>-push`, every other event to `<repo>-pr`.
- Any other value, or unset: everything runs on `ubuntu-latest`.

Switching only changes the repository variable; no pull request is needed:

```bash
gh variable set CI_SELF_HOSTED --body true --repo <owner>/<repo>
```

When the pool is down, set it to `false`; do not delete the variable.

`runner-selftest.yml` ignores the switch and always runs on `<repo>-push`.

## Limits for CI that runs on the pool

A job that may run on the pool (any job whose `runs-on` is not the literal `ubuntu-latest`) must follow these rules. GH-Self-Runner's `tests/test_ci_workflow.py` checks the template with the same rules.

- Reference no secret, and set no Actions secret at repository or environment level.
- Grant no `write` in `permissions`.
- Do not use `sudo`: the runner Pod is not root and has `allowPrivilegeEscalation: false`.
- Do not deploy or run a real `ansible-playbook`.
- Do not use `pull_request_target` or `workflow_run`.
- There is no docker in a runner Pod: keep jobs that need `docker run` on `ubuntu-latest`.

The repository must be **private**: a fork pull request on a public repository could run any code in a runner Pod, and deployment stops when it finds the repository is public.

## Use the runner image in a cache key

The listener puts the runner image name and tag into the runner Pod's environment variable `GH_SELF_RUNNER_IMAGE`. To invalidate a cache when the image changes, add it to the cache key; GitHub-hosted runners do not have the variable, so their key differs anyway.
