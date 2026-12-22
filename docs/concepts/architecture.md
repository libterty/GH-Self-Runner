**English** | [繁體中文](./architecture.zh-TW.md)

# Architecture of the shared CI runner pool

For engineers who change the workflows of a served repository, add a repository, or want to know what is going on when CI is stuck. After reading it you can answer: where a job runs, how slots are shared, why jobs queue, and where to look when something breaks. The current behavior is defined by [`../spec/ci-runner.md`](../spec/ci-runner.md); when this page and the spec disagree, follow the spec.

## Overview

![Overview: jobs run in k3s on the host, and every connection to GitHub starts from the cluster](../images/ci-runner-architecture/ci-runner-overview.svg)

Figure: the listener, the runner Pods and the reconcile each connect out to GitHub. The two PATs are mounted as files into the listener and the reconcile; the `jit-` Secret reaches the runner as an environment variable. JSON events go through Alloy into Loki, and Grafana only queries Loki.

- **The listener, the runners and the reconcile all connect out to GitHub; GitHub never connects into the cluster.** There is no webhook, and the network only allows outbound connections.
- Each repository has two scale sets, and each scale set name is also the only `runs-on` label. Push and `workflow_dispatch` go to `<repo>-push`; every other event goes to `<repo>-pr`. This mapping lives in the served repository's workflows (templates in [`examples/consumer-workflows/`](../../examples/consumer-workflows/)). If it is wrong, the listener cannot tell: the job still runs, just in the other priority.
- Today the pool serves a few private repositories (the list is in the untracked host_vars, see [the repository list](../configuration/inventory.md#the-repository-list)), and the only environment deployed with the whole stack is `local` (an arm64 OrbStack machine on a Mac). On a native amd64 host only the shared pool has been deployed, onto an existing k3s cluster ([verification](../spec/ci-runner.md#verified-on-a-native-amd64-host)); the example environment `server` for such a host has not been deployed. The cluster has a single node, so "the node IP" in the spec and in the NetworkPolicies is this host's IP. The pool is deployed by `deploy_runner.yml`, which `site.yml` also runs last.
- The listener and the reconcile each use their own GitHub PAT; the reconcile's is still stored under the name `probe`. `make ci-pat-store` encrypts both into `inventories/<env>/ci-runner.vault` on the administrator's Mac (never in the repository). At deploy time they are decrypted on the Mac, sent to the host over Ansible's SSH connection, and stored in the Secrets `ci-listener-pat` and `ci-reconcile-pat`. See [`../configuration/secrets.md`](../configuration/secrets.md).
- The listener and the reconcile print every action as one line of JSON, which Alloy ships to Loki; the `ci-runner` dashboard and the alerts only query Loki. Alerts send no email and no Slack message; they only show on Grafana's alerting page. `deploy_runner.yml` puts the dashboard and alert rules into Grafana together with the pool (labelled ConfigMaps in `monitoring` that Grafana's sidecars pick up), and `make remove-runner` deletes them along with the `CI` folder.

Details: [Shared pool and listener](../spec/ci-runner.md#shared-pool-and-listener) and [`../spec/observability.md`](../spec/observability.md#ci-alerts-and-dashboard).

## The life of a job

![The life of a job: from queued until the runner Pod is deleted](../images/ci-runner-architecture/ci-runner-job-lifecycle.svg)

Figure: each step sits under the party that does it. The states are queued, granted, assigned, provisioning, running and terminal, in that order; the slot is freed only after the Pod is gone from the API server.

- The listener only decides which scale set gets a slot. Within one scale set, GitHub decides which job runs first. While capacity is 0, GitHub sends nothing and the job keeps queuing on GitHub.
- The runner Pod's name is the runner name you see on GitHub (for example `example-repo-push-d5703`). A runner only shows up in the repository's Runners list while it runs a job; when idle, the list is empty.
- When `runs-on` names a scale set that does not exist, no listener is attached to it, so the job is expected to queue until GitHub's queue timeout (not tested).
- A slot is freed only after the Pod is gone from the API server. A Pod stuck in Terminating is not force-deleted today and keeps holding its slot.

Details: [Shared pool and listener](../spec/ci-runner.md#shared-pool-and-listener).

## How slots are shared

![How slots are shared: at most 20 in the pool, at most 3 per repository](../images/ci-runner-architecture/ci-runner-slots.svg)

Figure: on the left, how the slot limit follows node usage every 30 seconds; on the right, how the next job is picked each time a slot frees up. The numbers are defaults; the `local` environment overrides the hard max, `capacityMin` and `perRepoMax` to 2, 1 and 2 (`inventories/local/group_vars/local.yml`).

- **20 is the pool-wide hard max (`github_runner_max_runners`), across all repositories.** Each repository also has its own cap, `perRepoMax` (default 3, overridable per repository with `repoMax`). A repository that has used up its cap gets no more slots, even when the pool has free ones. Only one repository is served today, so at most 3 runners run at once.
- What is actually usable is the slot limit, which the listener moves between `capacityMin` (2) and 20 based on node usage; it starts at 2. Every 30 seconds it reads usage: available memory below 15% drops it straight to 2, CPU usage above 80% subtracts 1, and when neither is exceeded it adds 1. When usage cannot be read, it drops to 2. Usage comes from the kubelet's `/stats/summary`, divided by the capacity in the Node object.
- Common reasons for queuing: all slots are taken, the repository has used up its own cap, node usage has pushed the limit down, pushes keep arriving and PRs wait, or a Terminating Pod still holds a slot. Once a PR job has queued longer than `maxWait` (15 minutes), the next slot that frees up goes to it first; if no slot frees up, it keeps waiting.
- Lowering the limit only stops granting new slots; it does not delete runners that are running.
- The thresholds, step, `perRepoMax` and `maxWait` are provisional values, set in `github_runner_listener_settings` in `group_vars/all/github_runner.yml`. Every value is listed in [`../configuration/runner-pool.md`](../configuration/runner-pool.md#listener-settings).

Details: [Shared pool and listener](../spec/ci-runner.md#shared-pool-and-listener), [Per-repository cap](../spec/ci-runner.md#per-repository-cap) and [Resource limits](../spec/ci-runner.md#resource-limits).

## Permissions and isolation

![Permissions and isolation: what each identity can do, and what stops it](../images/ci-runner-architecture/ci-runner-permissions.svg)

Figure: the top half shows what the listener, the runner and the reconcile can and cannot do; the bottom half shows the admission rules, Pod settings and NetworkPolicies that stop them.

- A job that may run on the shared pool **must not** deploy, run `sudo`, reference secrets, or have `write` in its effective `permissions`. In this repository, `tests/test_ci_workflow.py` checks the templates in [`examples/consumer-workflows/`](../../examples/consumer-workflows/) against these rules. Served repositories have to enforce them on their own; the rules are a guard against mistakes, not an isolation boundary.
- A listener that can create Pods could let a Pod mount any Secret in the same namespace, so `ci-runner-pod-template` locks the Pods it creates to a fixed template. Pod Security `restricted` does not check `automountServiceAccountToken` or resource limits, and a Pod missing them would still start; the admission rules, the template tests in `tests/`, and the isolation self-test (`runner-selftest.yml`) cover that gap.
- On a host whose kernel has AppArmor, runner Pods run under the profile `gh-self-runner-runner`, which this repository ships and the deploy loads. The profile is containerd's default with one change, broader signal rules, so a job can signal its own child processes. On a host without AppArmor (not every kernel has it; OrbStack does not), runner Pods have no AppArmor profile. System calls are limited by seccomp `RuntimeDefault` in both cases, the only value admission allows. The details, and what to do after a k3s upgrade, are in [Runner Pod AppArmor profile](../spec/ci-runner.md#runner-pod-apparmor-profile). On a new host, run the self-test to confirm that child processes can be killed.
- Any repository admin of a served repository can get a workflow they changed to run on this pool through a PR. Before a repository is made public, it must be removed from the pool; deployment also queries the GitHub API without credentials and stops if the repository is public.
- The reconcile's PAT has only Actions: Read-only and Metadata: Read-only, so GitHub refuses any attempt with it to dispatch, cancel, re-run or delete a workflow run. Nothing in the deploy checks this: a PAT that still has Actions write keeps working, so narrowing it is up to the administrator ([Replace the PATs](../operations/runner-pool.md#replace-the-pats)).

### Network: who can reach what

Three NetworkPolicies decide where Pods can connect. None of the three kinds of Pods **accept any inbound connection**, and all of them use only the public DNS servers `1.1.1.1` and `8.8.8.8`, not the cluster's CoreDNS.

The listener (`ci-listener-egress`) can reach only four destinations:

| Destination | Port | What for |
|---|---|---|
| The k3s API on the host IP | 6443 | Create and delete runner Pods and `jit-` Secrets, watch Pod status, read the Node's capacity. The k3s API server is a process on the host, not a Pod, so the destination is the host IP |
| The kubelet on the host IP | 10250 | Read the node's memory and CPU usage from `/stats/summary` to set the slot limit |
| Public internet | 443 | Reach GitHub: create scale sets, open sessions, get JIT configs, list queued jobs over REST |
| `1.1.1.1`, `8.8.8.8` | 53 | Resolve GitHub's domain names |

The host IP is read at deploy time. If the host's IP changes, redeploy; otherwise the listener cannot reach the k3s API or the kubelet.

The reconcile (`ci-reconcile-egress`) can reach only public port 443 (read runs and jobs) and port 53 on the two DNS servers.

The runner (`ci-runner-public-egress-only`) can reach only the public internet, on any port; jobs actually use 443 (GitHub, package sources, setup action downloads) and 53 (DNS). "Public internet" means all of IPv4 minus these 6 ranges (`github_runner_denied_networks` in `group_vars/all/github_runner.yml`):

| Blocked range | What is in it |
|---|---|
| `10.0.0.0/8` | Inside the cluster: the Pod range `10.42.0.0/16` and the Service range `10.43.0.0/16`, including CoreDNS, the ClusterIP of the k3s API, Loki and Grafana |
| `172.16.0.0/12` | A private range; the host's own IP is often here |
| `192.168.0.0/16` | A private range; home and office LANs are often here |
| `169.254.0.0/16` | Link-local, including the metadata address common on cloud hosts |
| `127.0.0.0/8` | Loopback |
| `100.64.0.0/10` | CGNAT (carrier-grade shared addresses) |

Why block them: runners run the code in PRs, and any repository admin of a served repository can get a workflow they changed to run on a runner. With these ranges blocked, jobs cannot reach Loki, Grafana or other services on the same host, nor the LAN; and since DNS is public, jobs cannot resolve cluster Service names or LAN host names either. The cluster is IPv4 only and Pods have no IPv6 address, so IPv6 needs no blocking. Whether the blocks actually hold is checked inside a runner Pod by `runner-selftest.yml`; the steps are in [running the isolation self-test](../operations/runner-pool.md#run-the-isolation-self-test).

Details: [Separated permissions](../spec/ci-runner.md#separated-permissions), [Runner Pod isolation](../spec/ci-runner.md#runner-pod-isolation) and [Runner Pod network](../spec/ci-runner.md#runner-pod-network).

## The switch

- When the served repository's repository variable `CI_SELF_HOSTED` is `true`, the jobs in that repository that use the switch expression run on the shared pool; with any other value, or when it is unset, everything runs on `ubuntu-latest`. How to write it is in [`examples/consumer-workflows/README.md`](../../examples/consumer-workflows/README.md).
- When the pool has problems, a repository admin sets `CI_SELF_HOSTED` to `false` (do not delete it). Runs triggered after that go back to GitHub-hosted runners, with no PR and no change to the cluster. Runs already queued do not pick a runner again; cancel them and trigger them again.
- Jobs that use `docker run` always stay on `ubuntu-latest`: runner Pods have no docker. `runner-selftest.yml` is the opposite: it ignores the switch and always runs on that repository's `<repo>-push`.
- This repository's own CI (GH-Self-Runner) always runs on `ubuntu-latest`, never on the shared pool: the repository will be public, and PRs from forks must not reach the pool; and when the pool is broken, this repository's CI still runs.

Details: [Fall back to GitHub-hosted](../spec/ci-runner.md#fall-back-to-github-hosted) and [What the workflow tests block](../spec/ci-runner.md#what-the-workflow-tests-block).

## FAQ

| Symptom | Cause | Where to look |
|---|---|---|
| A job stays Queued while the Runners list shows runners running | All slots are taken, the repository has used up `perRepoMax`, node usage has pushed the limit down, or a Terminating Pod still holds a slot | In Grafana Explore, choose Loki and namespace `ci-runners`, and look at the listener's `capacity_limit` and `slot_granted`; queue time on the `ci-runner` dashboard |
| A job stays Queued and the Runners list is empty | The listener does not start, cannot open a session, or cannot create runner Pods; the PAT lacks permissions; the `runs-on` label is wrong | The listener's `session_open_giving_up`, `demand_read_failed` and `pod_create_failed`; "Runner cannot pick up jobs" on the alerting page; [runner Pod does not start or is stuck](../operations/troubleshooting.md#runner-pod-stuck) |
| After the listener restarts, new jobs do not move for over a minute | When the listener exits without closing its session (OOM kill, host reboot), GitHub refuses a new session for the same scale set for about 75 seconds (measured once); the listener retries with backoff, at most 30 seconds apart | The listener's `session_conflict_retry`; [Shared pool and listener](../spec/ci-runner.md#shared-pool-and-listener) |
| A job is green on `ubuntu-latest` but on the runner a command is missing or `sudo` fails | The runner image has only a few tools and no sudo | [`../getting-started/onboard-a-repository.md`](../getting-started/onboard-a-repository.md) |
| The pool is broken and CI has to get through first | Switching is a manual variable change; jobs do not overflow to GitHub-hosted runners on their own | Set `CI_SELF_HOSTED` to `false`; steps in [falling back to GitHub-hosted](../operations/runner-pool.md#fall-back-to-github-hosted) |

## Editing the diagrams

The diagram sources are the `.excalidraw` files under [`ci-runner-architecture/`](../images/ci-runner-architecture/), and this page uses the `.svg` files of the same name. Both languages share the same images, and the text in them is English. To change a diagram, open the `.excalidraw` file on [excalidraw.com](https://excalidraw.com), save it back to the same file, then use Export image to export an SVG (Background on, Dark mode off) over the file of the same name, and commit both files together. The README's architecture diagram is in `docs/images/` and works the same way. The README's dashboard screenshot, `docs/images/dashboard.png`, is not drawn: it is a capture of four panels of the `CI runner` dashboard (job queue time p95, slots per repository, scale sets polling, pool faults) in Grafana's light theme on `local`, with the repository name replaced in the page before capturing and the time picker cropped off. Keep it under 300 KB and capture it again when those panels change. Names and numbers in the diagrams follow the spec; when the spec changes, change the diagrams too.

## Further reading

- [`../spec/ci-runner.md`](../spec/ci-runner.md): the current spec of the shared pool
- [`../spec/observability.md`](../spec/observability.md#ci-alerts-and-dashboard): alert rules and dashboard
- [`../configuration/runner-pool.md`](../configuration/runner-pool.md): every variable of the shared pool and its default
- [`../operations/runner-pool.md`](../operations/runner-pool.md): deployment, routine checks, fallback, common failures
- [`../getting-started/onboard-a-repository.md`](../getting-started/onboard-a-repository.md): adding a repository to the pool or removing it
- [`../adr/`](../adr/): why the listener is custom, why each repository has two scale sets, why runners are Pods in k3s
