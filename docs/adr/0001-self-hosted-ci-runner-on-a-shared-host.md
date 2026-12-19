---
status: "superseded by ADR-0002"
date: 2026-12-10
outcome: "Install one repository-level self-hosted runner on the production host that runs only the seven static-check jobs of ci.yml, runs no deployment and references no secret; runner auto-update is off and Ansible upgrades it from versions.yml; the playbook downloads the runner binary and apt packages directly instead of through the bundle; the runner must be removed before the repository is made public."
notes: "Every repository admin can run a modified workflow on the host as gh-runner, jobs are not isolated from each other, and a green check on this runner is not a security review; the runner must be upgraded by hand within about 30 days of a new release or it goes offline; until tested on the host, the isolation settings are only statically checked."
---
**English** | [繁體中文](./0001-self-hosted-ci-runner-on-a-shared-host.zh-TW.md)

# Self-hosted runner on the production host, running CI only, holding no secrets, upgraded by Ansible

> Provenance: this ADR was carried over from another private repository. Its original context is that repository (a host that also runs other production services), not this one. The decision and its reasoning are kept as written; only the company, host and repository names were replaced with neutral wording, and the ADR numbers were changed to this repository's numbers. The PRDs, issues, reports, file paths and ADRs that were not carried over live in the original repository and may not exist here. For the current state of this repository, see [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md).

## Context and Problem Statement

The organization's GitHub Actions bill was too high, and this repository was picked to pilot a cost reduction. Over two days, 2026-12-08 and 12-09, about 1116 minutes were billed (an estimate). About 826 of them came from the seven static-check jobs other than `test`. Those jobs run for a few seconds to 40 seconds, so almost all of their billing came from the "every job is billed at least one minute" rule (the original repository's PRD `2026-12-10-self-hosted-ci-runner`).

Moving these seven jobs to a self-hosted runner means settling several things that are hard to change later: which machine the runner lives on, what it may do, why it is safe, and how it is installed and upgraded. The only host we manage ourselves is the production host, which is also the production environment running vLLM, LGTM and k3s.

## Decision Drivers

* The runner executes the workflows in pull requests. A repository-level runner cannot restrict which workflow may use it, so a `ci.yml` modified by a repository admin can run arbitrary code on the host.
* The host holds the k3s kubeconfig, the passwords and access keys in `/etc/<repo>/secrets`, `/dev/nvidia*` with mode 0666, and a rootful docker. A job that gets any one of them gets the whole production environment.
* The jobs being moved only need to read the repository and run static checks. They need no write permission, no secret and no root.
* What runs on the host is managed by this repository's Ansible: it must be re-runnable and removable, with versions pinned in `group_vars/all/versions.yml`.
* There is no second host that could be dedicated to CI, and no budget to rent one.

## Considered Options

Where the runner lives and what it may do:

* A repository-level runner on the production host that runs only CI, no CD, holds no secrets, and runs in a systemd sandbox as a system account without sudo
* The same host, but also hand CD (`deploy_*.yml`) to the runner
* An organization-level runner group restricted to specific repositories and workflows
* Ephemeral runners that register again for every job
* No runner: merge the seven jobs into one job to save the "at least one minute"

Upgrades:

* Register with `--disableupdate` and let Ansible upgrade from the version and sha256 in `versions.yml`
* Leave the runner's auto-update on

Downloads:

* The playbook downloads directly from GitHub and the apt sources on the host, not through `bundle/`
* Package it with `bundle.yml` like every other component, so the playbook only reads `bundle/`

## Decision Outcome

Chosen option: "a repository-level runner on the production host that runs only CI", because it is the only option that needs no new host and does not hand deployment rights to pull requests.

* **CI only, no CD**: the runner sits on the same host as the services it would deploy. Deploying needs root, so giving deployment to the runner gives every repository admin root on the host; a deployment may also restart the runner itself.
* **No secrets**: pull requests from branches of the same repository can read the repository's secrets, so storing any there hands them to every repository admin and every later job. The effective `permissions` of a job on the runner must not include `write` either.
* **Repository level**: an organization-level runner group can restrict workflows, but it needs an organization owner to set it up and maintain it, which is not worth it during the pilot. Running CD later would need its own PRD.
* **Accepted residual risk** (confirmed by the requester on 2026-12-10): any repository admin can run a modified workflow on the host as `gh-runner`. With the isolation in place, that cannot reach root, k3s, the secret files or the GPU, but it can connect out, use CPU and memory up to the resource limits, change the caches in the `gh-runner` home directory to affect later jobs, and steal the runner's credentials to impersonate the runner and take jobs.
* **The runner must be removed before the repository is made public**: a fork pull request to a public repository can run code on the host, and making a repository public gives no warning about this.

For upgrades, the choice is "auto-update off, upgraded by Ansible". Auto-update has to write to the install directory, while the binaries in the install directory must be owned by root so that a job cannot modify the runner itself; the two cannot both hold.

For downloads, the choice is "the playbook downloads directly", as an exception to "the playbook only reads `bundle/`". The runner has to connect out to GitHub to receive jobs anyway, so the premise that the host does not connect out does not hold for it; routing through the bundle only adds a step and no protection. The runner tarball is still verified against the sha256 pinned in `versions.yml`, and the run stops on a mismatch.

The runner's DNS uses dedicated public nameservers (`1.1.1.1`, `8.8.8.8`) and does not allow the host's DNS stub `127.0.0.53`. `IPAddressAllow` can only allow by address, not by port, so allowing the stub would let jobs reach the local k3s API, kubelet, 443 and NodePorts (tested on the production host on 2026-12-10: they were reachable). The cost is that jobs cannot resolve internal host names and DNS queries bypass the internal DNS; the requester confirmed on 2026-12-10 that this is acceptable.

### Consequences

* Good: the seven jobs are no longer billed (minutes that a private repository runs on a self-hosted runner are free), and the waste of the one-minute minimum per job is gone.
* Good: `deploy_runner.yml` installs and removes the runner, it can be re-run, and the version is pinned in `versions.yml`. Switching back to GitHub-hosted only needs the repository variable `CI_SELF_HOSTED` set to `false`, without a pull request.
* Bad: jobs are not isolated from each other. All jobs share the `gh-runner` account and home directory, so one pull request's job can affect the CI results of later pull requests and of `dev`, including `ci-ok`. A green check on this runner only means "it ran on this runner"; it cannot be taken as a security review.
* Bad: GitHub rejects runners that are too old (it must be upgraded within about 30 days of a new release; not checked against the official documentation). With auto-update off, someone must regularly change `versions.yml` and run `make deploy-runner`; without an upgrade the runner goes offline and CI queues forever.
* Bad: the host gains a GitHub credential (the runner's `.credentials` and private key) and an outbound path, so the statements "there is no GitHub credential on the host" and "the playbook only reads `bundle/`" no longer hold once the runner is live.
* Bad: CI competes with vLLM and LGTM for the same host's resources, held back by systemd resource limits. The limits are starting values to be adjusted from measurements during the pilot.
* Bad: `test` needs docker, and the host's docker is rootful and has the GPU attached, so `test` stays on GitHub-hosted and its minutes are not saved this time.

### Confirmation

* `tests/test_ci_workflow.py` blocks jobs that may run on self-hosted from having `write` permissions, referencing secrets, calling reusable workflows, or having `sudo`, `deploy-`, or an `ansible-playbook` without `--syntax-check` in `run`; it also blocks any workflow triggered by `pull_request_target` or `workflow_run`. This is a guard against mistakes, not an isolation boundary.
* `tests/test_github_runner.py` locks the systemd unit's isolation settings, `--disableupdate`, `no_log` on the registration token, and installation on the production host only.
* After installation, trigger `.github/workflows/runner-selftest.yml` by hand on the host to confirm that, as `gh-runner`, it cannot reach root, k3s, the secret files, the GPU or the cluster network. The spec is [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md).

## Pros and Cons of the Options

### A repository-level runner on the production host, running only CI

* Good: no new host is needed, and this repository's Ansible manages installation and removal.
* Good: jobs only get a `GITHUB_TOKEN` with `contents: read`, and there is no secret on the host to steal.
* Bad: repository admins can run code on the production host as `gh-runner`; security rests entirely on the systemd sandbox settings and the account's permissions.
* Bad: jobs share an account and home directory, so a previous job can affect the results.

### Also hand CD to the runner

* Good: deploying does not need a person to log in to the host.
* Bad: deploying needs root and the kubeconfig. Handing them to the runner hands them to every repository admin and every pull request; a deployment may also restart the runner itself and cut off the deployment in progress.

### An organization-level runner group

* Good: it can restrict the runner to specific repositories and specific workflows.
* Bad: it needs an organization owner to set it up and maintain it, which is not worth it during the pilot; evaluate it when CD is to run on a runner.

### Ephemeral runners

* Good: every job gets a fresh runner, so jobs do not affect each other.
* Bad: the host must keep a credential that can issue registration tokens (a PAT or a GitHub App private key), and leaking it does far more damage than leaking the runner's own credentials.

### Merging the seven jobs into one

* Good: the host is untouched, and part of the "at least one minute" minutes is still saved.
* Bad: it is not the self-hosted pilot this work is about, and after merging, one failing check hides the results of the others.

### Leaving auto-update on

* Good: nobody has to track versions, and the runner never goes offline for being too old.
* Bad: auto-update has to write to the install directory, so the binaries cannot be owned by root; a job can modify the runner itself, and the next job runs on the modified runner.

### Packaging through the bundle

* Good: the rule "the playbook only reads `bundle/`" keeps no exceptions.
* Bad: the runner has to connect out anyway, so packaging adds no protection, only a step; the apt packages would also need separate offline installation.

## More Information

* PRD: the original repository's `2026-12-10-self-hosted-ci-runner` (not carried over)
* Spec: [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)
* Packaging and "the host does not connect to a registry": the original repository's airgap packaging decision (pinned by digest; not carried over)
* Source of "there is no GitHub credential on the host": the original repository's decision to include the service repositories as submodules (not carried over)
