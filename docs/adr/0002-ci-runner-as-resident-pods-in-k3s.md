---
status: "superseded by ADR-0003"
date: 2026-12-10
outcome: "The self-hosted runner becomes resident Pods in the ci-runners namespace of k3s, one StatefulSet per repository, registered with a one-time registration token and keeping the registration on its own PVC; no ARC, and no PAT or GitHub App private key in the cluster; the runner image is built from the official actions-runner image (by digest) and goes into the bundle; the daily restart CronJob uses a separate kubectl image pinned by digest; CI only, no secrets, repository level, removed before the repository is made public, public DNS, and auto-update off with upgrades by version are all carried over from ADR-0001."
notes: "Repository admins can still run a modified workflow in a runner Pod, and jobs in the same Pod share caches until the daily restart; concurrency and resource limits are settings adjusted by hand; NetworkPolicy is enforced by the kube-router built into k3s, and whether it blocks the private ranges and the host IP must be tested on the host with the self-check."
---
**English** | [繁體中文](./0002-ci-runner-as-resident-pods-in-k3s.zh-TW.md)

# Self-hosted runner becomes resident Pods in k3s, without ARC, with an image we build into the bundle

> Provenance: this ADR was carried over from another private repository. Its original context is that repository (a host that also runs other production services), not this one. The decision and its reasoning are kept as written; only the company, host and repository names were replaced with neutral wording, and the ADR numbers were changed to this repository's numbers. The PRDs, issues, reports, file paths and ADRs that were not carried over live in the original repository and may not exist here. For the current state of this repository, see [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md).

## Context and Problem Statement

[ADR-0001](0001-self-hosted-ci-runner-on-a-shared-host.md) made the runner a systemd service on the production host. On 2026-12-10, after it was installed on the host and passed every isolation self-check, the requester confirmed that the deployment form was wrong: the runner should run inside k3s, be visible in k9s, and let other repositories join later under the same rules (the original repository's PRD `2026-12-10-k3s-ci-runner`). The runner on the host has been removed and deregistered from GitHub.

What has to be decided: how the runner runs in the cluster, who holds the credential that can register runners with GitHub, where the image comes from, and which ADR-0001 decisions carry over.

## Decision Drivers

* The runner must be in the cluster, visible and restartable with k9s and kubectl like every other workload, instead of being another kind of service on the host.
* The runner executes the workflows in pull requests, and a repository-level runner cannot restrict which workflow may use it. Any credential in the cluster that can manage the repository is handed to every repository admin.
* The host does not connect to a registry: every image in the cluster is packaged by `bundle.yml` and uses `imagePullPolicy: Never` (the original repository's airgap packaging decision, pinned by digest; not carried over).
* Jobs need `git`, `make`, `shellcheck`, `python3` and `perl`, and the official image lacks some of them.
* CI shares one host with vLLM and LGTM, so its resources must be capped.
* Other repositories must be addable later: adding a repository only changes the settings list, creates that repository's token, and runs `make deploy-runner` once.

## Considered Options

How the runner runs in the cluster:

* One resident StatefulSet per repository; on first start a Pod registers with a one-time registration token and keeps the registration on a PVC
* Actions Runner Controller (ARC), a new Pod for every job
* Stay on the host as a systemd service (ADR-0001)

Where the image comes from:

* Built on the official `ghcr.io/actions/actions-runner` by digest, plus the tools jobs need, built and packaged by `bundle.yml`
* Use the official image as is, and let jobs install their own tools

## Decision Outcome

Chosen options: "one resident StatefulSet per repository" and "build on the official image and put it in the bundle".

* **No ARC**: ARC needs a PAT or a GitHub App private key in the cluster so that it can register a new runner for every job. That credential can manage every runner of the repository, and leaking it does far more damage than leaking one runner's own credentials, while what runs in the cluster are exactly the workflows repository admins can change. Resident Pods use a registration token only once, at first registration (it expires in about an hour). The playbook puts it in a temporary Secret and deletes it once every Pod has registered; after that the cluster only holds each runner's own credentials.
* **StatefulSet plus PVC**: Pod names are fixed (`<repo>-0`, `<repo>-1`) and are the runner names on GitHub. The registration is kept on each Pod's PVC, so a restarted or recreated Pod needs no new token. Concurrency is the number of Pods; to change it, register or deregister following the runbook. Registration happens in an initContainer, and only the initContainer mounts the temporary token Secret, so the main container that runs jobs cannot read the token.
* **Ask for a token only when needed**: the playbook first reads the cluster's state and prompts (or reads the environment variable `GITHUB_RUNNER_TOKEN`) only when a Pod needs to register or deregister. When the settings have not changed, it asks nothing and reports `changed=0`.
* **Not on the host**: the systemd version's isolation (account, sandbox, `IPAddressDeny`) was verified on the host, but it is not in the cluster, so it cannot be seen or managed the way the cluster is. In Pods, isolation is handled by Pod Security `restricted`, no mounted ServiceAccount token, NetworkPolicy and `dnsPolicy: None`.
* **Build the image ourselves and put it in the bundle**: the official image runs as the non-root `runner` (uid 1001). We add the tools jobs need and remove `sudo` and `runner`'s membership in the `sudo` and `docker` groups. The base image is pinned by the digest of its linux/amd64 manifest. Like the gateway layer, the built image is packaged by the bundle as a tarball; its tag is the runner version plus a hash of the Dockerfile and the entrypoint script, written to `bundle/ci-runner-image` in the same way as `bundle/gateway-image`, and `deploy_runner.yml` only imports from `bundle/`.
* **A separate kubectl image for the daily restart**: the CronJob runs `kubectl rollout restart` with `registry.k8s.io/kubectl` (its tag follows k3s's Kubernetes version, pinned in `images.yml` by the digest of its linux/amd64 manifest), and it goes through the bundle and airgap import like every other third-party image. kubectl is not added to the runner image: jobs do not need it, and one tool fewer is one path fewer for probing the cluster. `rancher/kubectl` has no v1.37 tag, so the upstream image is used.

Decisions carried over from ADR-0001:

* **CI only, no CD**: no secret on the runner, and a job's effective `permissions` must not include `write`; `tests/test_ci_workflow.py` still blocks this.
* **Repository level**, no organization-level runner group.
* **The repository's runners must be removed before the repository is made public**. Before deploying, `deploy_runner.yml` queries the GitHub API without credentials and stops if the repository is found (that is, public).
* **DNS uses public nameservers** (`1.1.1.1`, `8.8.8.8`), not the cluster's CoreDNS, and no private address is allowed.
* **The runner's auto-update is off** (`--disableupdate`). Upgrading means changing the version in `versions.yml` and the base image digest, then rebuilding the bundle and deploying.

ADR-0001 decisions that no longer hold: the playbook no longer downloads the runner binary and apt packages on the host; the bundle builds them. "The playbook only reads `bundle/`" holds again for the runner image.

### Consequences

* Good: the runner is in the cluster and visible with `k3s kubectl get pods -n ci-runners` and k9s; restarting, changing concurrency and removing are cluster operations.
* Good: the cluster holds no credential that can manage the repository; a registration token exists only for the few minutes of registration.
* Good: every day at 04:00 a CronJob restarts each StatefulSet in turn; `_work` and the caches live in an emptyDir, so a restart clears them.
* Bad: jobs in the same Pod share the work directory, caches and runner credentials until the next restart. One pull request's job can affect later jobs in the same Pod, and can steal the runner's credentials to impersonate the runner and take that repository's jobs (accepted by the requester on 2026-12-10, carried over from ADR-0001).
* Bad: concurrency and resource limits are settings, with no autoscaling. The ResourceQuota of `ci-runners` caps the total limits of all Pods at 4 cores and 6Gi; each runner Pod starts at 1 core and 1536Mi, so with the CronJob's Pod there are at most 3 runner Pods.
* Bad: adding a Pod needs a new registration token, and removing a Pod or the runner needs a removal token; when no removal token can be had, the runner must be deleted by hand on GitHub.
* Bad: the daily restart needs a ServiceAccount that can restart StatefulSets. Its RBAC only grants `get` and `patch` on the StatefulSets named in `ci-runners`.
* Bad: the apt packages in the image are installed from Ubuntu's sources at build time without pinning each version. The base image is pinned by digest, but the same Dockerfile built on different days is not guaranteed to produce identical images.
* Bad: NetworkPolicy is enforced by the kube-router built into k3s. Whether `ipBlock` with `except` blocks every private range, whether connections to the host's own IP are blocked, and what a blocked connection looks like must all be tested on the host with the self-check. The cluster is IPv4 only, so NetworkPolicy lists no IPv6.
* Bad: one more third-party image (kubectl) has to be upgraded along with k3s.

### Confirmation

* `tests/test_github_runner.py` renders and parses every manifest: the namespace's Pod Security, the StatefulSet's securityContext and resource limits, `automountServiceAccountToken: false`, `dnsPolicy: None`, the ranges NetworkPolicy blocks, the scope of the CronJob's RBAC, and `no_log` on every token.
* `tests/test_ci_workflow.py` still blocks jobs that may run on self-hosted from carrying secrets, `write`, `sudo` or deployments.
* After deploying, trigger `.github/workflows/runner-selftest.yml` by hand to confirm, inside a runner Pod, that it is not root, has no ServiceAccount token, cannot reach the cluster API, CoreDNS, Loki, Mimir, the host IP or the internal network, has no GPU, and has only the public nameservers for DNS. The spec is [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md).

## Pros and Cons of the Options

### One resident StatefulSet per repository

* Good: the cluster holds no credential that can manage the repository, and the registration token is deleted after use.
* Good: it uses only objects built into the cluster (StatefulSet, NetworkPolicy, CronJob), without installing a controller and its CRDs.
* Bad: jobs are not isolated; a Pod's caches and work directory are only cleared by the daily restart.
* Bad: concurrency is changed by hand, and changing it needs a token.

### Actions Runner Controller

* Good: every job gets a new Pod, so jobs do not affect each other; it can autoscale on queued jobs.
* Bad: the cluster must permanently hold a PAT or a GitHub App private key whose holder can manage the repository's runners, while what runs in the cluster are the workflows repository admins can change.
* Bad: one more controller, with its CRDs and images, to package, upgrade and monitor.

### Stay on the host as a systemd service

* Good: it is already installed, passed every self-check, and its isolation was verified on the host.
* Bad: it is not in the cluster, k9s cannot see it, and it is managed differently from every other workload; the requester confirmed this is not the wanted deployment form.

### Build on the official image and put it in the bundle

* Good: the tools jobs need are in the image, so jobs do not install them every time; `sudo` can be removed.
* Good: it follows "the host does not connect to a registry, and Pods only use imported images".
* Bad: one more image to package and upgrade, and the apt package versions are not pinned one by one.

### Use the official image as is

* Good: no Dockerfile to maintain.
* Bad: the official image has no `make`, `shellcheck` or `python3`, and jobs cannot install them because they are not root and have no sudo; the host would have to pull images from a registry, which breaks the original repository's airgap packaging decision.

## More Information

* Superseded decision: [ADR-0001](0001-self-hosted-ci-runner-on-a-shared-host.md)
* PRD: the original repository's `2026-12-10-k3s-ci-runner` (not carried over)
* Spec: [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)
* Packaging and "the host does not connect to a registry": the original repository's airgap packaging decision (pinned by digest; not carried over)
