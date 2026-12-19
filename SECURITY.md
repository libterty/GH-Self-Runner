# Security Policy

## Supported versions

Only the latest release tag on `main` receives security fixes. Fixes are not
backported to older tags. Until the first release is tagged, the current `main`
is the only supported version.

## Reporting a vulnerability

Do not open a public issue, pull request, or discussion for a security problem.

Report it privately through GitHub's private vulnerability reporting:
<https://github.com/libterty/GH-Self-Runner/security/advisories/new>.
The report is visible only to you and the repository maintainers
([MAINTAINERS.md](MAINTAINERS.md)).

Include what you can of the following:

- The affected file, template, or component, and the commit or tag you tested.
- Steps to reproduce, or a proof of concept.
- The impact: what an attacker gains and what access they need first.
- Redact any token, PAT, key, or password before you send logs or output.

## Response times

This project is maintained on a best-effort basis. There is no guaranteed
response or fix time. The maintainers aim to acknowledge a report, confirm or
reject it, and agree on a disclosure date with the reporter before publishing an
advisory.

## Security model

This repository deploys a shared pool of GitHub Actions self-hosted runners on
k3s with Ansible. The current behavior is described in
[`docs/spec/ci-runner.zh-TW.md`](docs/spec/ci-runner.zh-TW.md) (Traditional Chinese until the English page lands). The parts that matter for
security:

- **The pool serves private repositories only.** Every repository in the pool
  must be private. At deploy time the playbook checks each one with an
  anonymous request to the GitHub API and stops unless every repository answers
  404. This check runs only at deploy time: a repository made public later is
  not blocked, so the operator must remove it from the pool before changing its
  visibility.
- **This repository's own CI runs only on GitHub-hosted runners.** Every job in
  `.github/workflows/` uses the literal `runs-on: ubuntu-latest`, so a pull
  request from a fork never reaches the shared pool. `tests/test_ci_workflow.py`
  enforces this.
- **No privileged triggers.** No workflow in this repository, and no example
  workflow in `examples/consumer-workflows/`, uses `pull_request_target` or
  `workflow_run`. `tests/test_ci_workflow.py` enforces this too.
- **Secrets and encrypted files are never committed.** On the operator's
  machine the PATs are stored only in an ansible-vault file, and the vault
  password never leaves that machine. At deploy time the playbook copies them
  into the cluster as the Secrets `ci-listener-pat` and `ci-probe-pat`, which
  only the listener and the probe mount; rotating a PAT means updating it in
  both places. Real inventories are ignored by git. The encrypted file
  stays out of the repository as well, because a public encrypted file can be
  brute-forced offline. `make hygiene-check` rejects tracked files that contain
  a GitHub token or an ansible-vault header.
- **Each job runs in a fresh, restricted runner Pod.** The Pod runs as a
  non-root user with every capability dropped and the `RuntimeDefault` seccomp
  profile, gets no Kubernetes API token, no hostPath, and no docker socket, and
  can only reach the public internet. An admission policy rejects any Pod the
  listener creates without these settings.

## In scope

- Escaping the isolation of a runner Pod: reaching the host, the Kubernetes API,
  other Secrets, other Pods, or the local network.
- Leaking the listener or probe PAT, or a runner's JIT configuration.
- Bypassing the admission policies that enforce the runner Pod template or
  restrict the Secrets the listener may write.
- A NetworkPolicy that fails to restrict runner Pod traffic as documented.
- A workflow or example in this repository that lets untrusted code run with
  write permissions, secrets, or on the shared pool.

## Out of scope

- An operator connecting the shared pool to a public repository, or making a
  served repository public without removing it from the pool first.
- Code that a served repository's own collaborators run on the pool through
  their workflows, within the limits of the runner Pod's isolation and resource
  quota.
- Vulnerabilities in GitHub Actions, the runner image, k3s, or other upstream
  software. Report those to the upstream project. A report is in scope if this
  repository's configuration makes the problem worse.
