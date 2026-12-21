**English** | [繁體中文](./glossary.zh-TW.md)

# Glossary

GH-Self-Runner is a shared pool of self-hosted GitHub Actions runners: from a Mac, Ansible installs k3s on one Linux host over SSH, deploys a listener, runner Pods and a reconcile CronJob into the `ci-runners` namespace, and adds Alloy, Loki and Grafana to collect the pool's events.

This page lists only the terms that get misused or are ambiguous. Each term has a definition, its Traditional Chinese name, and an _Avoid_ line with the words not to use and why. The [translation table](#translation-table) at the end collects every term with its Chinese name; translators of the `.zh-TW.md` pages use those names.

## Terms

### Host

One Linux machine managed by Ansible, with an entry in `inventories/<env>/hosts.yml`. Each environment is a directory under `inventories/`: the repository ships `local` (an arm64 OrbStack machine on a Mac) and the example `server` (a native amd64 host, not deployed yet), and [Add an environment](../operations/deploy.md#add-an-environment) adds more. k3s and the shared pool run on the host.

zh-TW: 主機

_Avoid_: "server" (unclear scope); "node" (that is k3s's word, and the cluster has a single node, so say host)

### Deploy machine

The machine that runs Ansible: the administrator's Mac. `bundle.yml` runs locally on the Mac, and `deploy_*.yml` runs from the Mac against the host over SSH. The repository is not kept on the host, and Ansible never runs on the host.

zh-TW: 部署機

_Avoid_: "control node", "jump host" (readers assume there is another machine in between)

### Cluster

The single-node k3s on the host. The shared pool is in the `ci-runners` namespace, and the observability stack in its own namespace. This repository installs the cluster; nothing else installs it first.

zh-TW: 叢集

_Avoid_: mixing "cluster" and "k8s" (in prose write cluster; when naming the software, write k3s)

### Shared pool

The listener, runner Pods and reconcile CronJob in the `ci-runners` namespace, deployed by `deploy_runner.yml`. All served repositories share one set of slots. It serves private repositories only: a pull request from a fork of a public repository could run any code in a runner Pod.

zh-TW: 共用池

_Avoid_: "runner cluster", "CI cluster" (the shared pool is only one namespace in the cluster)

### Served repository

A GitHub repository whose CI runs on the shared pool. The list is `github_runner_repos`, set per environment in the untracked `inventories/<env>/host_vars/<host>.yml` so that the private repository names stay out of this repository; today it holds one validation repository. Its workflows switch between the shared pool and GitHub-hosted runners with the repository variable `CI_SELF_HOSTED`.

zh-TW: 被服務的 repo

_Avoid_: "user repository", "customer repository" (unclear whose it is)

### Runner

A GitHub Actions self-hosted runner. In this repository it means one JIT runner Pod in `ci-runners` (for example `example-repo-push-d5703`): the listener creates it after GitHub assigns a job, it takes exactly one job, and it is deleted when the job ends. It only runs CI: no deployments and no secrets.

zh-TW: runner (kept in English)

_Avoid_: "CI machine", "build server" (a runner is a Pod in the cluster, not a machine); "agent" (GitHub's old name, easily confused with an LLM agent)

### Scale set

A repository-level runner scale set on GitHub; a workflow's `runs-on` names it. Each served repository has two: `<repo>-push` (`push`, `workflow_dispatch`) and `<repo>-pr` (every other event). The listener creates and manages the scale sets; ARC is not installed.

zh-TW: scale set (kept in English)

_Avoid_: "runner group", "label" (`runs-on` picks a scale set by name, not a runner label)

### Listener

The Deployment `ci-listener` in `ci-runners`, written in this repository. It holds a session with both scale sets of every repository, decides which scale set gets a free slot, and creates and deletes JIT runner Pods.

zh-TW: listener (kept in English)

_Avoid_: "scheduler" on its own (easily confused with kube-scheduler, which decides which node a Pod runs on)

### Slot

One runner place in the shared pool. The whole pool has a hard max and each repository has its own cap, and the listener counts both. The numbers are settings that each environment can override in its inventory.

zh-TW: 名額

_Avoid_: "runner count" (easily read as the number of Pods that exist at a given moment)

### Node usage

The signal the listener uses to move the slot limit: available memory as a share of the node's memory capacity, and CPU usage as a share of the node's CPU capacity. Usage comes from the kubelet's `/stats/summary`, and capacity from the Node object's `status.capacity`.

zh-TW: 節點使用率

_Avoid_: "PSI", "host pressure" for this signal (the listener does not read PSI; usage shows how much is used, not whether anything is waiting for resources)

### Priority class

The two classes the listener uses to hand out slots: push before pull request. A job's class is decided by which scale set the workflow's `runs-on` picks; within one scale set, GitHub decides the order.

zh-TW: 優先級

_Avoid_: "PriorityClass" (that is the Kubernetes setting for eviction order, unrelated to the order of jobs)

### Reconcile

The CronJob `ci-reconcile` in `ci-runners`, which runs every 5 minutes. With `GET` requests only, it lists the runs and jobs of each served repository and prints the queue time of the real jobs that ran on the pool in the previous clock-aligned 5-minute window. It dispatches nothing and creates no run in a served repository. Its credential is the probe PAT (see [PAT](#pat)). Versions before v0.4.0 had a probe CronJob `ci-probe` that dispatched a synthetic workflow to every served repository; it is gone, and the deploy deletes its objects.

zh-TW: 對帳

_Avoid_: "probe" for the reconcile (the probe dispatched jobs; the reconcile only reads); "health check" (it reports queue time of real jobs; the pool's health comes from the alerts on listener and reconcile events)

### PAT

A GitHub fine-grained personal access token. The shared pool uses two: the listener's (Administration write, Actions read) and the probe PAT (Actions read, Metadata read), which is the reconcile's credential. The probe PAT keeps its name from the removed probe: the vault key `probe`, `CI_PROBE_PAT` and `make ci-pat-store FOR=probe`; the deploy puts it into the Secret `ci-reconcile-pat`. Each covers only the served repositories and has its own Secret in the cluster, mounted only into its own Pod.

zh-TW: PAT (kept in English)

_Avoid_: "token" on its own (GitHub also has registration tokens and JIT configs, and it is unclear which one is meant)

### PAT vault file

`inventories/<env>/ci-runner.vault`: the two PATs, encrypted as a whole file with ansible-vault, under the keys `listener` and `probe`. Not under version control (`.gitignore` blocks it); it lives only on the administrator's Mac and must be backed up separately. At deploy time Ansible decrypts it on the Mac and sends the PATs to the host over the SSH connection.

zh-TW: PAT 加密檔

_Avoid_: "token file"; "vault" on its own (vault is also part of the password's name)

### Vault password

The password that decrypts the PAT vault file. It exists only on the administrator's Mac and is typed at a terminal prompt on every run; the host, CI and `make check` never have it. Change it with `ansible-vault rekey`.

zh-TW: vault 密碼

_Avoid_: "vault password file" as the way it is kept (it is never written to any file); "master password", "master key" (unclear which system it belongs to)

### Bundle

Running `make deploy-bundle` on the Mac, which puts the k3s install files, helm, the charts, third-party images saved by digest, and the runner and tools images built from `images/` into `bundle/` at the repository root, then writes `SHA256SUMS`. Later playbooks only read `bundle/`, and the host never connects to a registry. `bundle/` is not under version control.

zh-TW: 打包 (bundle)

_Avoid_: "build" (bundling both downloads and builds images; build on its own means only building images)

### Import

`airgap_images` copies the image tarballs in the bundle to the host, checks their sha256, runs `k3s ctr images import`, and then checks the digests. Every Pod uses `imagePullPolicy: Never` and only runs imported images.

zh-TW: 匯入

_Avoid_: "pull" (the host never pulls from a registry)

### Dry-run

`make deploy-*-check`, that is `ansible-playbook --check --diff`. On a host where k3s is not installed yet, the steps that need the cluster only print a warning and are skipped, so "the dry-run passed" does not mean those steps were verified.

zh-TW: dry-run (kept in English)

_Avoid_: "test deployment", "trial run" (readers assume something was actually installed)

### Repository admin

Someone with admin permission on a repository on GitHub: they can change repository variables (such as `CI_SELF_HOSTED`) and manage the repository's scale sets. Any of them can get a workflow they changed in a pull request to run in a runner Pod.

zh-TW: repo admin

_Avoid_: "administrator" (that is the person who runs playbooks, and the two are not always the same person); "admin" on its own

### Administrator and root

The administrator is the person who has the vault password, runs playbooks from the Mac and has sudo on the host. root is the identity Ansible gets through `become`, used only for steps that change the host (installing k3s, importing images, writing Secrets).

zh-TW: 管理者; root (kept in English)

_Avoid_: "admin" on its own (unclear whether it means the administrator or the Kubernetes cluster-admin)

## Translation table

The Chinese name to use for each term in `.zh-TW.md` pages. Terms marked "kept in English" stay in English in Chinese text too. Identifiers, commands, paths and field names are never translated.

| English | zh-TW | Note |
|---|---|---|
| host | 主機 | [Host](#host) |
| deploy machine | 部署機 | [Deploy machine](#deploy-machine) |
| cluster | 叢集 | [Cluster](#cluster) |
| shared pool | 共用池 | [Shared pool](#shared-pool) |
| served repository | 被服務的 repo | [Served repository](#served-repository) |
| runner | runner | Kept in English. [Runner](#runner) |
| scale set | scale set | Kept in English. [Scale set](#scale-set) |
| listener | listener | Kept in English. [Listener](#listener) |
| slot | 名額 | [Slot](#slot) |
| slot limit | 名額上限 | The number of runners the listener currently allows |
| hard max | 硬上限 | `github_runner_max_runners` |
| per-repository cap | repo 上限 | `perRepoMax`, `repoMax` |
| node usage | 節點使用率 | [Node usage](#node-usage) |
| priority class (of a job) | 優先級 | [Priority class](#priority-class) |
| reconcile | 對帳 | [Reconcile](#reconcile), the CronJob `ci-reconcile` |
| probe | 探測 | The CronJob `ci-probe` of versions before v0.4.0 |
| switch | 切換開關 | `CI_SELF_HOSTED` |
| repository list | repo 清單 | `github_runner_repos` |
| valid environment | 合法的環境 | `roles/preflight/tasks/environment.yml` |
| JIT config | JIT 設定 | |
| PAT | PAT | Kept in English. [PAT](#pat) |
| listener PAT, probe PAT | listener 的 PAT、探測的 PAT | The probe PAT is the reconcile's credential |
| PAT vault file | PAT 加密檔 | [PAT vault file](#pat-vault-file) |
| vault password | vault 密碼 | [Vault password](#vault-password) |
| bundle (noun and verb) | 打包 | [Bundle](#bundle) |
| import | 匯入 | [Import](#import) |
| image list | 映像清單 | `lgtm_images` |
| runner image, tools image | runner 映像、工具映像 | |
| deploy directory | 部署目錄 | `infra_deploy_dir` |
| host architecture, image architecture | 主機架構、映像架構 | `host_arch`, `image_arch` |
| dry-run | dry-run | Kept in English. [Dry-run](#dry-run) |
| observability stack | 觀測元件 | Loki, Grafana and Alloy |
| converge | 收斂 | |
| alert rules | 告警規則 | |
| repository admin | repo admin | [Repository admin](#repository-admin) |
| administrator | 管理者 | [Administrator and root](#administrator-and-root) |
| environment | 環境 | `local`, `server`, `<env>` |
